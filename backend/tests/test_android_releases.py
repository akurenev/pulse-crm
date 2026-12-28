"""Publishing rights, signer continuity and phone downloads without a CRM cookie."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
from collections.abc import AsyncIterator

import httpx
import pytest
import sqlalchemy as sa

from app.api import android
from app.db import SessionLocal
from app.models import ActivityEvent, AndroidRelease, Membership, Role, Session, Workspace
from app.services.apk import ApkInfo, ApkVerifierUnavailable, InvalidApk

ENDPOINT = "/api/v1/android/release"


@pytest.fixture
def headers(owner_auth: dict[str, object], monkeypatch: pytest.MonkeyPatch) -> dict[str, str]:
    def fake_verifier(data: bytes) -> ApkInfo:
        if data == b"invalid":
            raise InvalidApk("Неверная подпись.")
        if data == b"unavailable":
            raise ApkVerifierUnavailable("private tool error")
        version = int(data[:1])
        signer = "other" if data.endswith(b"-other") else "first"
        return ApkInfo(f"1.{version}", version, hashlib.sha256(signer.encode()).hexdigest())

    monkeypatch.setattr(android, "inspect_apk", fake_verifier)
    return {"X-CSRF-Token": str(owner_auth["csrf_token"]), "Content-Type": android.APK_TYPE}


async def test_publish_and_download_without_crm_session(
    client: httpx.AsyncClient, headers: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    assert (await client.get(ENDPOINT)).json() is None
    upload = await client.put(ENDPOINT, headers=headers, content=b"1")
    assert upload.status_code == 200
    release = upload.json()
    path = release["download_path"]
    assert re.fullmatch(r"/api/v1/android/download/[A-Za-z0-9_-]{43}/Pulse-CRM\.apk", path)
    assert release == {
        "version_name": "1.1",
        "version_code": 1,
        "size_bytes": 1,
        "sha256": hashlib.sha256(b"1").hexdigest(),
        "published_at": release["published_at"],
        "download_path": path,
    }
    assert (await client.get(ENDPOINT)).json() == release
    client.cookies.clear()
    assert (await client.get(ENDPOINT)).status_code == 401
    assert (await client.put(ENDPOINT, headers=headers, content=b"2")).status_code == 401
    assert (await client.delete(ENDPOINT, headers=headers)).status_code == 401

    logger = logging.getLogger("pulse.requests")
    logger.addHandler(caplog.handler)
    try:
        response = await client.get(path)
        assert (await client.get(path + "invalid")).status_code == 404
    finally:
        logger.removeHandler(caplog.handler)
    log_paths = [record.path for record in caplog.records if record.name == logger.name]
    assert log_paths == ["/api/v1/android/download/[redacted]"] * 2
    assert response.status_code == 200 and response.content == b"1"
    assert response.headers["content-type"] == android.APK_TYPE
    assert response.headers["content-disposition"] == 'attachment; filename="Pulse-CRM.apk"'
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["cache-control"] == "private, no-store"

    async with SessionLocal() as db:
        stored = await db.scalar(sa.select(AndroidRelease))
        assert "apk" in sa.inspect(stored).unloaded
        event = await db.scalar(
            sa.select(ActivityEvent).where(ActivityEvent.event_type == "android_release.published")
        )
        assert event and event.payload == {"version_code": 1, "sha256": release["sha256"]}


async def test_workspace_isolation_and_admin_rights(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    assert (await client.put(ENDPOINT, content=b"1")).status_code == 403
    assert (await client.delete(ENDPOINT)).status_code == 403
    async with SessionLocal() as db:
        await db.execute(sa.update(Membership).values(role=Role.admin))
        await db.commit()
    upload = await client.put(ENDPOINT, headers=headers, content=b"1")
    assert upload.status_code == 200
    for role in (Role.manager, Role.employee):
        async with SessionLocal() as db:
            await db.execute(sa.update(Membership).values(role=role))
            await db.commit()
        assert (await client.get(ENDPOINT)).json() == upload.json()
        assert (await client.put(ENDPOINT, headers=headers, content=b"2")).status_code == 403
        assert (await client.delete(ENDPOINT, headers=headers)).status_code == 403

    async with SessionLocal() as db:
        other = Workspace(name="Other", slug="other")
        db.add(other)
        await db.flush()
        login = await db.scalar(sa.select(Session))
        assert login
        login.workspace_id = other.id
        db.add(Membership(user_id=login.user_id, workspace_id=other.id, role=Role.admin))
        await db.commit()
    assert (await client.get(ENDPOINT)).json() is None
    assert (await client.put(ENDPOINT, headers=headers, content=b"2-other")).status_code == 200
    assert (await client.delete(ENDPOINT, headers=headers)).status_code == 204
    assert (await client.get(upload.json()["download_path"])).content == b"1"


async def test_release_replacement_and_unpublication(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    first = (await client.put(ENDPOINT, headers=headers, content=b"1")).json()["download_path"]
    next_link = (await client.put(ENDPOINT, headers=headers, content=b"2")).json()["download_path"]
    assert (await client.get(first)).status_code == 404
    for apk in (b"1", b"2-rebuilt", b"3-other"):
        assert (await client.put(ENDPOINT, headers=headers, content=apk)).status_code == 409
    assert (await client.get(next_link)).content == b"2"
    assert (await client.delete(ENDPOINT, headers=headers)).status_code == 204
    assert (await client.get(next_link)).status_code == 404
    assert (await client.get(ENDPOINT)).json() is None
    async with SessionLocal() as db:
        assert await db.scalar(sa.select(AndroidRelease.apk)) is None
    for apk in (b"1", b"3-other"):
        assert (await client.put(ENDPOINT, headers=headers, content=apk)).status_code == 409
    again = await client.put(ENDPOINT, headers=headers, content=b"2")
    assert again.status_code == 200 and again.json()["download_path"] != next_link


async def test_invalid_upload_keeps_current_release(
    client: httpx.AsyncClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    first = await client.put(ENDPOINT, headers=headers, content=b"1")
    for content, expected in [(b"", 422), (b"invalid", 422), (b"unavailable", 503)]:
        result = await client.put(ENDPOINT, headers=headers, content=content)
        assert result.status_code == expected
        assert "private tool error" not in result.text
    wrong_type = {**headers, "Content-Type": "text/plain"}
    assert (await client.put(ENDPOINT, headers=wrong_type, content=b"2")).status_code == 415
    monkeypatch.setattr(android, "MAX_APK_SIZE", 2)

    async def chunks() -> AsyncIterator[bytes]:
        yield b"22"
        yield b"2"

    for data in (b"222", chunks()):
        assert (await client.put(ENDPOINT, headers=headers, content=data)).status_code == 413
    assert (await client.get(ENDPOINT)).json() == first.json()


async def test_concurrent_first_signers_cannot_both_publish(
    client: httpx.AsyncClient, headers: dict[str, str]
) -> None:
    attempts = await asyncio.gather(
        client.put(ENDPOINT, headers=headers, content=b"1"),
        client.put(ENDPOINT, headers=headers, content=b"2-other"),
    )
    accepted, rejected = sorted(attempts, key=lambda item: item.status_code)
    assert accepted.status_code == 200 and rejected.status_code == 409
    assert (await client.get(ENDPOINT)).json() == accepted.json()
