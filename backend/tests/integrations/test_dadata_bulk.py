from __future__ import annotations

import json
import secrets
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from app.config import get_settings
from app.db import SessionLocal
from app.integrations import dadata_bulk
from app.integrations.dadata import key_aad
from app.integrations.dadata_bulk import DADATA_JOB_TYPE, make_dadata_handler
from app.integrations.models import DaDataBulkItem, DaDataConnection
from app.integrations.secrets import SecretCipher
from app.models import ActivityEvent, Company, Membership, Role, Workspace, utcnow
from app.services.jobs import ClaimedJob, JobHandler, claim_jobs, complete_job

PATH = "/api/v1/admin/integrations/dadata/bulk"
START = {"expected_version": 1}
INN = "0000000001"
IP = "000000000002"
COMPLETE = {
    "full_name": "Тестовое полное название",
    "ogrn": "0000000000001",
    "legal_address": "Тестовый город",
    "registration_status": "ACTIVE",
    "okved": "62.01",
}


@pytest.fixture
async def workspace(
    client: httpx.AsyncClient, owner_auth: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> uuid.UUID:
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    monkeypatch.setattr(get_settings(), "job_runner_enabled", True)
    return uuid.UUID(owner_auth["workspace"]["id"])


class Provider:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.limit: int | None = None
        self.handler: JobHandler

    def respond(self, request: httpx.Request) -> httpx.Response:
        inn = json.loads(request.content)["query"]
        self.calls.append(inn)
        if self.limit is not None and len(self.calls) > self.limit:
            return httpx.Response(429, json={"message": "private upstream failure"})
        data = {
            "inn": inn,
            "name": {"full_with_opf": "Полное название", "short_with_opf": "Новое имя"},
            "kpp": "000000001",
            "ogrn": COMPLETE["ogrn"],
            "okved": "62.01",
            "state": {"status": "ACTIVE"},
            "address": {"value": "Тестовый адрес"},
        }
        choices = [{"data": data}]
        if inn.endswith("3"):
            choices = []
        if inn.endswith(("4", "5")):
            choices.append({"data": {**data, "kpp": "000000002", "okved": "62.02"}})
        if inn.endswith("6"):
            choices = [{"data": {"inn": inn}, "value": "Только название"}]
        return httpx.Response(200, json={"suggestions": choices})

    async def process(self) -> ClaimedJob:
        async with SessionLocal.begin() as db:
            [job] = await claim_jobs(db, "test-worker")
            claim = ClaimedJob.from_model(job)
            assert claim.job_type == DADATA_JOB_TYPE
            assert set(claim.payload) == {"job_id", "version"}
        await self.handler(claim)
        async with SessionLocal.begin() as db:
            await complete_job(db, claim.id, lease_owner=claim.lease_owner)
        return claim


@pytest.fixture
async def provider(workspace: uuid.UUID) -> AsyncIterator[Provider]:
    cipher = SecretCipher(secrets.token_bytes(32))
    async with SessionLocal.begin() as db:
        db.add(
            DaDataConnection(
                workspace_id=workspace,
                encrypted_api_key=cipher.encrypt("test-only", associated_data=key_aad(workspace)),
            )
        )
    fake = Provider()
    async with httpx.AsyncClient(transport=httpx.MockTransport(fake.respond)) as client:
        fake.handler = make_dadata_handler(cipher, client)
        yield fake


async def test_preview_selection_and_idempotent_fill(
    client: httpx.AsyncClient,
    workspace: uuid.UUID,
    provider: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(dadata_bulk, "BATCH_SIZE", 3)
    async with SessionLocal.begin() as db:
        other = Workspace(name="Other", slug="other")
        db.add(other)
        await db.flush()
        target = Company(
            workspace_id=workspace,
            name="Локальное имя",
            inn=INN,
            emails=["demo@example.com"],
            custom_fields={"extra": False, "okved": "01.01", "legal_address": " ", "status": 7},
        )
        branch = Company(
            workspace_id=workspace,
            name="Филиал",
            inn="0000000005",
            custom_fields={"kpp": "000000002"},
        )
        db.add_all(
            [
                target,
                branch,
                Company(workspace_id=other.id, name="Чужая", inn=INN),
                Company(workspace_id=workspace, name="Удалена", inn=INN, deleted_at=utcnow()),
                Company(workspace_id=workspace, name="Нет ИНН"),
                Company(workspace_id=workspace, name="ИП", inn=IP, custom_fields=COMPLETE),
                Company(workspace_id=workspace, name="Нет ответа", inn="0000000003"),
                Company(workspace_id=workspace, name="Неоднозначная", inn="0000000004"),
                Company(workspace_id=workspace, name="Нет данных", inn="0000000006"),
                Company(workspace_id=workspace, name="Дубль А", inn="0000000007"),
                Company(workspace_id=workspace, name="Дубль Б", inn="0000000007"),
            ]
        )

    assert (await client.get(PATH)).json() is None
    preview = (await client.post(PATH + "/preview")).json()
    assert preview == {"total": 9, "eligible": 5, "duplicates": 2, "no_inn": 1, "complete": 1}
    assert not provider.calls
    assert (await client.get(PATH)).json() is None
    assert (await client.post(PATH + "/start", json={"expected_version": 2})).status_code == 409
    started = (await client.post(PATH + "/start", json=START)).json()
    assert started["status"] == "running"
    assert (await client.post(PATH + "/start", json=START)).status_code == 409
    # This job must not be visible or controllable through the amoCRM endpoints.
    imports = "/api/v1/admin/integrations/imports"
    assert (await client.get(imports)).json() == []
    assert (await client.get(f"{imports}/{started['id']}")).status_code == 404

    first = await provider.process()
    assert (await client.get(PATH)).json()["counts"]["processed"] == 3
    await provider.handler(first)  # Delivery of the previous page after lease recovery.
    await provider.process()
    assert len(provider.calls) == 5
    result = (await client.get(PATH)).json()
    assert result["status"] == "succeeded"
    assert result["counts"] == {
        **preview,
        "processed": 5,
        "updated": 2,
        "changed": 0,
        "not_found": 1,
        "ambiguous": 1,
        "unchanged": 1,
    }
    async with SessionLocal() as db:
        saved = await db.get(Company, target.id)
        assert saved.name == target.name and saved.emails == target.emails and saved.version == 2
        assert saved.custom_fields["okved"] == "01.01" and saved.custom_fields["status"] == 7
        assert saved.custom_fields["extra"] is False
        assert saved.custom_fields["legal_address"] == "Тестовый адрес"
        assert set(saved.custom_fields["dadata_fields"]) == {
            "full_name",
            "kpp",
            "ogrn",
            "legal_address",
            "registration_status",
        }
        saved_branch = await db.get(Company, branch.id)
        assert saved_branch.custom_fields["okved"] == "62.02"
        assert "kpp" not in saved_branch.custom_fields["dadata_fields"]
        assert await db.scalar(sa.select(sa.func.count()).select_from(DaDataBulkItem)) == 0
        events = (
            await db.scalars(
                sa.select(ActivityEvent).where(ActivityEvent.event_type == "company.updated")
            )
        ).all()
        assert {event.entity_id for event in events} == {target.id, branch.id}
        assert all(event.workspace_id == workspace for event in events)
    assert (await client.post(PATH + "/preview")).json()["eligible"] == 3


async def test_pause_quota_resume_and_skip_modified(
    client: httpx.AsyncClient, workspace: uuid.UUID, provider: Provider
) -> None:
    async with SessionLocal.begin() as db:
        edited = Company(workspace_id=workspace, name="Изменена", inn="0000000008")
        db.add_all(
            [
                edited,
                Company(workspace_id=workspace, name="ИП", inn=IP),
                Company(workspace_id=workspace, name="ООО", inn=INN),
            ]
        )
    run = (await client.post(PATH + "/start", json=START)).json()
    ref = {"job_id": run["id"]}
    paused = (await client.post(PATH + "/stop", json=ref)).json()
    assert paused["status"] == "paused"
    await provider.process()
    assert not provider.calls
    async with SessionLocal.begin() as db:
        await db.execute(sa.update(Company).where(Company.id == edited.id).values(version=2))
    assert (await client.post(PATH + "/resume", json=ref)).json()["status"] == "running"
    provider.limit = 1
    await provider.process()
    failed = (await client.get(PATH)).json()
    assert failed["status"] == "failed" and failed["last_error"] == "dadata_limit"
    assert failed["counts"]["updated"] == 1
    provider.limit = None
    assert (await client.post(PATH + "/resume", json=ref)).status_code == 200
    await provider.process()
    done = (await client.get(PATH)).json()
    assert done["status"] == "succeeded" and done["counts"]["changed"] == 1
    assert done["counts"]["updated"] == 2 and done["last_error"] is None
    assert len(provider.calls) == 3 and provider.calls[1] == provider.calls[2]
    assert set(provider.calls) == {IP, INN}
    assert (await client.post(PATH + "/resume", json=ref)).status_code == 409
    async with SessionLocal() as db:
        ip = await db.scalar(sa.select(Company).where(Company.inn == IP))
        assert ip.custom_fields["registration_status"] == "ACTIVE"
        assert "kpp" not in ip.custom_fields
        assert (await db.get(Company, edited.id)).custom_fields == {}


async def test_key_rotation_role_revocation_and_obsolete_run(
    client: httpx.AsyncClient,
    workspace: uuid.UUID,
    provider: Provider,
) -> None:
    async with SessionLocal.begin() as db:
        db.add(Company(workspace_id=workspace, name="Пример", inn=INN))
    run = (await client.post(PATH + "/start", json=START)).json()
    async with SessionLocal.begin() as db:
        await db.execute(sa.update(DaDataConnection).values(version=2))
    await provider.process()
    assert (await client.get(PATH)).json()["last_error"] == "version_conflict"
    await client.post(PATH + "/start", json={"expected_version": 2})
    assert (await client.post(PATH + "/resume", json={"job_id": run["id"]})).status_code == 409
    async with SessionLocal.begin() as db:
        await db.execute(sa.update(Membership).values(role=Role.manager))
    await provider.process()
    assert not provider.calls
    assert (await client.get(PATH)).status_code == 403
    assert (await client.post(PATH + "/preview")).status_code == 403
    assert (await client.post(PATH + "/start", json=START)).status_code == 403
    async with SessionLocal.begin() as db:
        await db.execute(sa.update(Membership).values(role=Role.admin))
    assert (await client.get(PATH)).json()["last_error"] == "dadata_access_revoked"


async def test_during_lookup_a_concurrent_edit_wins(
    client: httpx.AsyncClient,
    workspace: uuid.UUID,
    provider: Provider,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async with SessionLocal.begin() as db:
        company = Company(workspace_id=workspace, name="Пример", inn=INN)
        db.add(company)

    original = dadata_bulk.lookup_parties

    async def concurrent_edit(*args):
        parties = await original(*args)
        edited = await client.patch(
            f"/api/v1/companies/{company.id}",
            json={"expected_version": 1, "custom_fields": {"legal_address": "Свой адрес"}},
        )
        assert edited.status_code == 200
        return parties

    monkeypatch.setattr(dadata_bulk, "lookup_parties", concurrent_edit)
    assert (await client.post(PATH + "/start", json=START)).status_code == 200
    await provider.process()
    result = (await client.get(PATH)).json()
    assert result["status"] == "succeeded" and result["counts"]["changed"] == 1
    assert result["counts"]["updated"] == 0
    async with SessionLocal() as db:
        saved = await db.get(Company, company.id)
        assert saved.version == 2 and saved.custom_fields == {"legal_address": "Свой адрес"}
