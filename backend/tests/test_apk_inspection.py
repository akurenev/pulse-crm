import subprocess
from pathlib import Path

import pytest

from app.services.apk import ApkInfo, ApkVerifierUnavailable, InvalidApk, inspect_apk

APK = b"PK\x03\x04test"
SIGNATURE = (
    "Verified using v2 scheme (APK Signature Scheme v2): true\n"
    f"Signer #1 certificate SHA-256 digest: {'A' * 64}\n"
)
MANIFEST = "package: name='org.pulsecrm.mobile' versionCode='7' versionName='2.0-beta'\n"


def test_inspection_uses_private_file_and_only_verified_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    files = []

    def run(command, *, cwd, env, timeout, **kwargs):
        assert "PULSE_SECRET_KEY" not in env
        assert 0 < timeout <= 30
        path = Path(cwd, command[-1])
        assert path.read_bytes() == APK
        if not files:
            assert command[:-1] == ["apksigner", "verify", "--verbose", "--print-certs"]
            output = SIGNATURE
        else:
            assert command[:-1] == ["aapt", "dump", "badging"]
            output = MANIFEST
        files.append(path)
        return subprocess.CompletedProcess(command, 0, output.encode())

    monkeypatch.setenv("PULSE_SECRET_KEY", "test")
    monkeypatch.setattr(subprocess, "run", run)
    assert inspect_apk(APK) == ApkInfo("2.0-beta", 7, "a" * 64)
    assert len(files) == 2 and not any(path.exists() for path in files)


@pytest.mark.parametrize(
    ("signature", "manifest"),
    [
        ("", MANIFEST),
        (SIGNATURE.replace(": true", ": false"), MANIFEST),
        (SIGNATURE + SIGNATURE.replace("#1", "#2"), MANIFEST),
        (SIGNATURE, MANIFEST.replace("mobile", "mobile.debug")),
        (SIGNATURE, MANIFEST.rstrip() + " split='config.en'"),
        (SIGNATURE, MANIFEST + "application-debuggable\n"),
        (SIGNATURE, MANIFEST.replace("'7'", "'0'")),
        (SIGNATURE, MANIFEST.replace("'7'", "'9999999999'")),
        (SIGNATURE, MANIFEST.replace("2.0-beta", "2\nmalformed")),
    ],
)
def test_reject_invalid_release(
    monkeypatch: pytest.MonkeyPatch, signature: str, manifest: str
) -> None:
    outputs = iter([signature, manifest])
    monkeypatch.setattr("app.services.apk._run", lambda *args: next(outputs))
    with pytest.raises(InvalidApk):
        inspect_apk(APK)


def test_reject_failed_verification_and_missing_tool(monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(InvalidApk):
        inspect_apk(b"not-an-archive")
    monkeypatch.setattr(
        subprocess, "run", lambda *a, **kw: subprocess.CompletedProcess(a, 1, b"private")
    )
    with pytest.raises(InvalidApk) as error:
        inspect_apk(APK)
    assert "private" not in str(error.value)

    def unavailable(*args, **kwargs):
        raise FileNotFoundError

    monkeypatch.setattr(subprocess, "run", unavailable)
    with pytest.raises(ApkVerifierUnavailable):
        inspect_apk(APK)
