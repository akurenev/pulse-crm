"""MAX API trust is scoped to the API host. Other providers retain standard TLS."""

import hashlib
import ssl
from pathlib import Path

import httpx
import pytest

from app.integrations.secrets import SecretCipher
from app.integrations.transports import (
    MAX_API_ROOT,
    ChannelAdapterFactory,
    MaxAuthorizationError,
    MaxCertificateError,
    MaxHTTPTransport,
    max_api_tls_context,
)


def test_max_tls_identity_and_verification() -> None:
    context = max_api_tls_context()
    assert context.check_hostname
    assert context.verify_mode == ssl.CERT_REQUIRED
    assert "d26d2d0231b7c39f92cc738512ba54103519e4405d68b5bd703e9788ca8ecf31" in {
        hashlib.sha256(der).hexdigest() for der in context.get_ca_certs(binary_form=True)
    }


def test_rejects_replaced_ca(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: ssl.DER_cert_to_PEM_cert(b"invalid"))
    with pytest.raises(ValueError, match="fingerprint"):
        max_api_tls_context()


@pytest.mark.asyncio
async def test_only_max_api_uses_the_extra_ca(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
    ):
        monkeypatch.delenv(name, raising=False)
    factory = ChannelAdapterFactory(SecretCipher(bytes(32)))
    try:
        client = factory._http_client
        api = client._transport_for_url(httpx.URL(MAX_API_ROOT + "/me"))
        for url in (
            "https://api.telegram.org",
            MAX_API_ROOT + ".example.org",
            "https://cdn.okcdn.ru",
        ):
            assert client._transport_for_url(httpx.URL(url)) is not api
    finally:
        await factory.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("fail_tls", [False, True])
async def test_max_diagnostics_classify_failures_without_leaking_details(fail_tls: bool) -> None:
    def fail(request: httpx.Request) -> httpx.Response:
        if fail_tls:
            raise httpx.ConnectError("CERTIFICATE_VERIFY_FAILED private test error")
        return httpx.Response(401, text="private test error")

    async with httpx.AsyncClient(transport=httpx.MockTransport(fail)) as http:
        transport = MaxHTTPTransport("demo-only", http)
        expected = MaxCertificateError if fail_tls else MaxAuthorizationError
        with pytest.raises(expected) as err:
            await transport.inspect_bot("https://crm.example.org/hooks/test", None)
        assert "private" not in str(err.value) and "demo-only" not in str(err.value)
