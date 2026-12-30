from typing import Any

import httpx
import pytest
import sqlalchemy as sa

from app.db import SessionLocal
from app.integrations.secrets import SecretCipher
from app.mail.models import MailFolder, MailMessage
from app.mail.transport import FolderSnapshot, MailTransport, RemoteFolder, RemoteMessage
from app.mail.worker import JOB_MAIL_SYNC, MailRuntime
from app.main import app
from app.models import BackgroundJob, JobStatus
from app.services.jobs import ClaimedJob


class PagedMailbox(MailTransport):
    async def folders(self, *args: Any, **kwargs: Any) -> tuple[RemoteFolder, ...]:
        return (RemoteFolder("Sent", "Sent", "sent"),)

    async def sync_folder(self, *args: Any, **kwargs: Any) -> FolderSnapshot:
        uid = kwargs["last_uid"] + 1
        message = RemoteMessage(uid, b"Subject: Test\r\n\r\nBody", frozenset())
        return FolderSnapshot(1, uid, uid < 3, (message,), frozenset({1, 2, 3}), {})


async def take_only_sync() -> ClaimedJob:
    async with SessionLocal() as db, db.begin():
        jobs = await db.scalars(
            sa.select(BackgroundJob).where(
                BackgroundJob.job_type == JOB_MAIL_SYNC, BackgroundJob.status == JobStatus.queued
            )
        )
        row = jobs.one()
        row.lease_owner = "test-worker"
        row.status = JobStatus.succeeded
        return ClaimedJob.from_model(row)


async def test_manual_refresh_revisits_completed_folders_and_retries_failed_pages(
    client: httpx.AsyncClient, owner_auth: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    cipher = SecretCipher(b"m" * 32, key_id="test")
    monkeypatch.setattr(app.state, "integration_secret_cipher", cipher, raising=False)
    worker = MailRuntime(cipher=cipher, transport=PagedMailbox())
    headers = {"X-CSRF-Token": str(owner_auth["csrf_token"])}
    created = await client.post(
        "/api/v1/mail/accounts",
        headers=headers,
        json={
            "email": "test@example.com",
            "password": "test-only",
            "imap_host": "imap.example.com",
            "smtp_host": "smtp.example.com",
        },
    )
    assert created.status_code == 201
    await worker.sync(await take_only_sync())
    automatic = await take_only_sync()
    folder_id = automatic.payload["folder_id"]
    # The normal scan and its continuation keys are already consumed this minute.
    async with SessionLocal() as db, db.begin():
        for cursor in (1, 2):
            db.add(
                BackgroundJob(
                    workspace_id=automatic.workspace_id,
                    job_type=JOB_MAIL_SYNC,
                    status=JobStatus.failed,
                    payload=dict(automatic.payload),
                    dedupe_key=f"mail-page:{folder_id}:1:{cursor}",
                )
            )

    refresh = await client.post(
        f"/api/v1/mail/accounts/{created.json()['id']}/sync", headers=headers
    )
    assert refresh.status_code == 202
    request = await take_only_sync()
    await worker.sync(request)
    await worker.sync(request)  # A retry of the same request cannot fork the page chain.
    for _ in range(3):
        step = await take_only_sync()
        assert step.payload["folder_id"] == folder_id
        assert step.payload["manual_job_id"] == str(request.id)
        await worker.sync(step)

    async with SessionLocal() as db:
        folder = await db.scalar(sa.select(MailFolder).where(MailFolder.kind == "sent"))
        assert folder and folder.last_uid == 3 and not folder.sync_state["has_more"]
        assert await db.scalar(sa.select(sa.func.count()).select_from(MailMessage)) == 3
        assert not await db.scalar(
            sa.select(BackgroundJob.id).where(BackgroundJob.status == JobStatus.queued)
        )
