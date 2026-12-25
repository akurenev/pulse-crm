from __future__ import annotations

import json
import secrets
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import sqlalchemy as sa
from fastapi import HTTPException

from app.db import SessionLocal
from app.integrations.dadata import FIND_PARTY_URL, get_api_key, lookup_parties
from app.integrations.models import DaDataConnection
from app.integrations.secrets import SecretCipher
from app.main import app
from app.models import ActivityEvent, Company, Membership, Role, Workspace, utcnow

STATUS = "/api/v1/integrations/dadata"
LOOKUP = STATUS + "/lookup"
SAVE = "/api/v1/admin/integrations/dadata"
DISCONNECT = SAVE + "/disconnect"
TEST_INN = "0000000001"
TEST_IP = "000000000002"


@pytest.fixture
async def provider(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[list[httpx.Request]]:
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url == FIND_PARTY_URL
        calls.append(request)
        if request.headers["Authorization"] == "Token test-refused":
            return httpx.Response(403, json={"message": "test-refused"})
        query = json.loads(request.content)["query"]
        if query != TEST_INN:
            return httpx.Response(200, json={"suggestions": []})
        return httpx.Response(
            200,
            json={
                "suggestions": [
                    None,
                    {"data": {"inn": TEST_INN}},
                    {"value": "Other", "data": {"inn": "0000000009"}},
                    {
                        "value": "Test",
                        "data": {
                            "inn": TEST_INN,
                            "branch_type": "MAIN",
                            "name": {
                                "full_with_opf": "ООО Тестовое предприятие",
                                "short_with_opf": "ООО Тест",
                            },
                            "kpp": "000000001",
                            "ogrn": "0000000000001",
                            "okved": "62.01",
                            "address": {
                                "value": "Тестовый город",
                                "data": {"source": "Тестовый город, улица Примерная"},
                            },
                            "state": {"status": "LIQUIDATED"},
                            "phones": [{"source": "must-not-return"}],
                        },
                    },
                    {
                        "value": "Филиал Тест",
                        "data": {"inn": TEST_INN, "branch_type": "BRANCH", "kpp": "000000002"},
                    },
                ]
            },
        )

    cipher = SecretCipher(secrets.token_bytes(32), "test")
    monkeypatch.setattr(app.state, "integration_secret_cipher", cipher, raising=False)
    async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as mock:
        monkeypatch.setattr(app.state, "dadata_http_client", mock, raising=False)
        yield calls


async def test_connection_key_is_private_versioned_and_bound_to_workspace(
    client: httpx.AsyncClient,
    owner_auth: dict[str, Any],
    provider: list[httpx.Request],
) -> None:
    workspace_id = uuid.UUID(owner_auth["workspace"]["id"])
    assert (await client.get(STATUS)).json() == {"configured": False, "version": 0}
    payload = {"expected_version": 0, "api_key": "test-key"}
    assert (await client.post(SAVE, json=payload)).status_code == 403
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    for invalid in [
        {"api_key": "test-key"},
        {**payload, "api_key": ["test-key"]},
        {**payload, "api_key": "test-key\nInjected: value"},
    ]:
        response = await client.post(SAVE, json=invalid)
        assert response.status_code == 422 and "test-key" not in response.text
    assert not provider

    saved = await client.post(SAVE, json=payload)
    assert saved.json() == {"configured": True, "version": 1}
    assert (await client.get(STATUS)).json() == saved.json()
    assert len(provider) == 1
    assert json.loads(provider[0].content)["query"] == "0000000000"
    assert provider[0].headers["Authorization"] == "Token test-key"
    assert (await client.post(SAVE, json=payload)).status_code == 409
    denied = await client.post(SAVE, json={"expected_version": 1, "api_key": "test-refused"})
    assert denied.status_code == 422 and denied.json()["detail"] == "dadata_invalid_key"
    assert "test-refused" not in denied.text
    cipher = app.state.integration_secret_cipher
    async with SessionLocal() as db:
        connection = await db.get(DaDataConnection, workspace_id)
        assert connection is not None and b"test-key" not in connection.encrypted_api_key
        assert await get_api_key(db, workspace_id, cipher) == "test-key"
        other = Workspace(name="Another", slug="another")
        db.add(other)
        await db.flush()
        db.add(
            DaDataConnection(workspace_id=other.id, encrypted_api_key=connection.encrypted_api_key)
        )
        await db.flush()
        with pytest.raises(HTTPException, match="dadata_unavailable"):
            await get_api_key(db, other.id, cipher)

    rotated = await client.post(SAVE, json={"expected_version": 1, "api_key": "test-new"})
    assert rotated.json() == {"configured": True, "version": 2}
    stale = await client.post(DISCONNECT, json={"expected_version": 1})
    assert stale.status_code == 409 and stale.json()["detail"] == "version_conflict"
    disabled = await client.post(DISCONNECT, json={"expected_version": 2})
    assert disabled.json() == {"configured": False, "version": 3}
    before = len(provider)
    response = await client.post(LOOKUP, json={"inn": TEST_INN})
    assert response.json()["detail"] == "dadata_not_configured"
    assert len(provider) == before
    async with SessionLocal() as db:
        connection = await db.get(DaDataConnection, workspace_id)
        assert connection.encrypted_api_key is None and connection.credentials_key_id is None
        events = await db.scalars(
            sa.select(ActivityEvent).where(ActivityEvent.entity_type == "dadata_connection")
        )
        assert [event.payload for event in events] == [{}, {}, {}]


async def test_lookup_exact_inn_and_duplicates_only_in_current_workspace(
    client: httpx.AsyncClient,
    owner_auth: dict[str, Any],
    provider: list[httpx.Request],
) -> None:
    workspace_id = uuid.UUID(owner_auth["workspace"]["id"])
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    saved = await client.post(SAVE, json={"expected_version": 0, "api_key": "test-key"})
    assert saved.status_code == 200
    async with SessionLocal() as db:
        other = Workspace(name="Another", slug="another")
        db.add(other)
        await db.flush()
        own = Company(workspace_id=workspace_id, name="Свой клиент", inn=TEST_INN)
        foreign = Company(workspace_id=other.id, name="Другой клиент", inn=TEST_INN)
        deleted = Company(
            workspace_id=workspace_id, name="Удалён", inn=TEST_INN, deleted_at=utcnow()
        )
        db.add_all([own, foreign, deleted])
        await db.commit()
    for inn in ("123", "12345678901", "123456789а", "", None):
        assert (await client.post(LOOKUP, json={"inn": inn})).status_code == 422
    wrong = await client.post(LOOKUP, json={"inn": TEST_INN, "company_id": str(foreign.id)})
    assert wrong.status_code == 404
    assert len(provider) == 1

    response = await client.post(LOOKUP, json={"inn": "0000-00 0001", "company_id": str(own.id)})
    assert response.status_code == 200 and not response.json()["duplicate"]
    assert json.loads(provider[-1].content) == {"query": TEST_INN, "count": 300}
    main, branch = response.json()["suggestions"]
    assert main == {
        "name": "ООО Тест",
        "full_name": "ООО Тестовое предприятие",
        "inn": TEST_INN,
        "kpp": "000000001",
        "ogrn": "0000000000001",
        "okved": "62.01",
        "legal_address": "Тестовый город, улица Примерная",
        "status": "LIQUIDATED",
        "branch_type": "MAIN",
    }
    assert branch["branch_type"] == "BRANCH" and branch["name"] == "Филиал Тест"
    assert (await client.post(LOOKUP, json={"inn": TEST_INN})).json()["duplicate"]
    no_results = await client.post(LOOKUP, json={"inn": TEST_IP})
    assert no_results.json() == {"suggestions": [], "duplicate": False}
    async with SessionLocal() as db:
        assert (await db.get(Company, own.id)).custom_fields == {}


async def test_only_admins_manage_key_and_only_company_writers_lookup(
    client: httpx.AsyncClient,
    owner_auth: dict[str, Any],
    provider: list[httpx.Request],
) -> None:
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    payload = {"expected_version": 0, "api_key": "test-key"}
    for role in (Role.admin, Role.manager, Role.employee):
        async with SessionLocal() as db:
            await db.execute(sa.update(Membership).values(role=role))
            await db.commit()
        if role is Role.admin:
            assert (await client.post(SAVE, json=payload)).status_code == 200
        else:
            assert (await client.post(SAVE, json=payload)).status_code == 403
            assert (await client.post(DISCONNECT, json={"expected_version": 1})).status_code == 403
        expected = 403 if role is Role.employee else 200
        assert (await client.get(STATUS)).status_code == expected
        assert (await client.post(LOOKUP, json={"inn": TEST_INN})).status_code == expected
    assert len(provider) == 3


async def test_ip_and_upstream_failures_are_normalized() -> None:
    def reply(request: httpx.Request) -> httpx.Response:
        answers = {
            "ip": httpx.Response(
                200,
                json={
                    "suggestions": [
                        {
                            "value": "ИП Тест",
                            "data": {"inn": TEST_IP, "address": {"value": "Тестовый город"}},
                        }
                    ]
                },
            ),
            "quota": httpx.Response(429),
            "redirect": httpx.Response(307, headers={"Location": "https://example.org"}),
            "bad-json": httpx.Response(200, content=b"not json"),
            "bad-shape": httpx.Response(200, json={"suggestions": {}}),
        }
        case = request.headers["Authorization"].split()[-1]
        if case == "timeout":
            raise httpx.ReadTimeout("test")
        return answers[case]

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(reply), follow_redirects=True
    ) as mock:
        [ip] = await lookup_parties(mock, "ip", TEST_IP)
        assert ip.inn == TEST_IP and ip.kpp is None and ip.legal_address == "Тестовый город"
        for case in ("quota", "redirect", "bad-json", "bad-shape", "timeout"):
            code = "dadata_limit" if case == "quota" else "dadata_unavailable"
            with pytest.raises(HTTPException, match=code):
                await lookup_parties(mock, case, TEST_IP)


async def test_inn_only_patch_clears_only_marked_registry_fields(
    client: httpx.AsyncClient,
    owner_auth: dict[str, Any],
) -> None:
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    created = await client.post(
        "/api/v1/companies",
        json={
            "inn": TEST_INN,
            "name": "Тестовая компания",
            "custom_fields": {
                "registration_status": "ACTIVE",
                "other": 2,
                "full_name": "Моё название",
                "dadata_fields": ["registration_status", "other"],
            },
        },
    )
    assert created.status_code == 201
    path = f"/api/v1/companies/{created.json()['id']}"
    edited = await client.patch(path, json={"inn": TEST_IP, "expected_version": 1})
    assert edited.status_code == 200
    assert edited.json()["custom_fields"] == {"other": 2, "full_name": "Моё название"}
