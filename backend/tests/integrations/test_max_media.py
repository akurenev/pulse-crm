"""MAX media from a sealed webhook through the queue to a scoped browser request."""

from __future__ import annotations

import asyncio
import io
import json
import secrets
import shutil
import uuid
import wave
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import SessionLocal
from app.integrations import max_media_worker
from app.integrations.channels.max import MaxAdapter, seal_max_update
from app.integrations.max_media import (
    DELETE,
    DOWNLOAD,
    TRANSCRIBE,
    clear_media,
    media_by_message,
    register_media,
)
from app.integrations.max_media_audio import (
    Recognition,
    inspect_media,
    preview_media,
    recognize,
    tinyasr_available,
)
from app.integrations.max_media_models import MaxMedia
from app.integrations.max_media_validation import validate_media
from app.integrations.max_media_worker import max_media_registry
from app.integrations.models import (
    ChannelConnection,
    ChannelKind,
    ConnectionStatus,
    Conversation,
    InboundEvent,
    Message,
    MessageDirection,
    MessageStatus,
)
from app.integrations.s3 import AttachmentStorage, AttachmentValidationError
from app.integrations.secrets import SecretCipher
from app.integrations.topic_models import ConversationTopic
from app.main import app
from app.models import BackgroundJob, JobStatus
from app.services.jobs import (
    ClaimedJob,
    JobSupervisor,
    LongRunningJob,
    RetryJob,
    enqueue_job,
)

from .test_s3 import FakeS3


def wav(seconds: int) -> bytes:
    with io.BytesIO() as buf:
        with wave.open(buf, "wb") as output:
            output.setnchannels(1)
            output.setsampwidth(2)
            output.setframerate(16_000)
            output.writeframes(bytes(32_000 * seconds))
        return buf.getvalue()


def test_media_allowlist() -> None:
    assert validate_media("audio", "voice", wav(1)).filename == "voice.wav"
    assert validate_media("image", "image", b"\xff\xd8\xffdata").content_type == "image/jpeg"
    assert validate_media("file", "../Заказ.pdf", b"%PDF-1.7").filename == "Заказ.pdf"
    for kind, name, payload in [
        ("audio", "voice", b"not audio"),
        ("audio", "a", b"#EXTM3U\nhttps://example.org/music"),
        ("image", "x.svg", b"<svg/>"),
        ("file", "unsafe.exe", wav(1)),
        ("file", "photo.png", b"not PNG"),
        ("file", "report.pdf", b"not PDF"),
        ("file", "report.txt", b"MZ"),
        ("video", "clip", wav(1)),
    ]:
        with pytest.raises(AttachmentValidationError):
            validate_media(kind, name, payload)


async def seed(db: AsyncSession, workspace: uuid.UUID, adapter: MaxAdapter) -> MaxMedia:
    channel = ChannelConnection(
        id=adapter._connection_id,
        workspace_id=workspace,
        name="Тест",
        kind=ChannelKind.max,
        status=ConnectionStatus.active,
        settings={"max_asr_enabled": True, "max_asr_minutes": 10},
    )
    db.add(channel)
    await db.flush()
    chat = Conversation(
        workspace_id=workspace, channel_connection_id=channel.id, external_thread_id="7"
    )
    db.add(chat)
    await db.flush()
    topic = ConversationTopic(workspace_id=workspace, conversation_id=chat.id, kind="review")
    db.add(topic)
    await db.flush()
    message = Message(
        workspace_id=workspace,
        conversation_id=chat.id,
        topic_id=topic.id,
        provider_message_id="in.1",
        direction=MessageDirection.inbound,
        status=MessageStatus.received,
    )
    update = {
        "update_type": "message_created",
        "timestamp": 1_000_000,
        "message": {
            "sender": {"user_id": 8},
            "recipient": {"chat_id": 7},
            "body": {
                "mid": "in.1",
                "attachments": [
                    {
                        "type": "audio",
                        "payload": {"url": "https://cdn.example.org/test?private=test-only"},
                    }
                ],
            },
        },
    }
    assert adapter._cipher
    event = InboundEvent(
        workspace_id=workspace,
        channel_connection_id=channel.id,
        source_key="max:test",
        request_digest="test-hash",
        payload=seal_max_update(adapter._cipher, channel.id, json.dumps(update).encode()),
    )
    db.add_all([event, message])
    await register_media(
        db, message, adapter.normalize_inbound(event.payload), channel, event=event
    )
    await db.commit()
    media = await db.scalar(sa.select(MaxMedia))
    assert media is not None
    return media


def claim(media: MaxMedia, operation: str, *, attempt: int = 1) -> ClaimedJob:
    return ClaimedJob(
        uuid.uuid4(),
        operation,
        {"media_id": str(media.id), "version": media.version},
        attempt,
        3,
        "test",
        media.workspace_id,
    )


async def test_download_transcript_acl_replay_delete(
    db: AsyncSession,
    client: httpx.AsyncClient,
    owner_auth: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    transport = AsyncMock()
    transport.download_file.return_value = wav(1)
    if not shutil.which("ffmpeg") or not shutil.which("ffprobe"):
        monkeypatch.setattr(max_media_worker, "inspect_media", AsyncMock(return_value=1.0))
    adapter = MaxAdapter(
        "test-secret",
        transport,
        connection_id=uuid.uuid4(),
        cipher=SecretCipher(secrets.token_bytes(32)),
    )
    s3 = FakeS3()
    storage = AttachmentStorage(s3, bucket="test")
    monkeypatch.setattr(app.state, "attachment_storage", storage, raising=False)
    handlers = max_media_registry(storage=storage, adapter_factory=lambda _: adapter)
    workspace = uuid.UUID(owner_auth["workspace"]["id"])
    media = await seed(db, workspace, adapter)
    job = await db.scalar(sa.select(BackgroundJob).where(BackgroundJob.job_type == DOWNLOAD))
    assert job and job.payload == {"media_id": str(media.id), "version": 1}
    first = claim(media, DOWNLOAD)
    await handlers[DOWNLOAD](first)
    await handlers[DOWNLOAD](first)
    await db.refresh(media)
    assert media.status == "ready" and media.asr_status == "pending"
    assert (await db.scalar(sa.select(InboundEvent.payload))) == {}
    assert len(s3.puts) == 1 and "ACL" not in s3.puts[0]
    assert await db.scalar(sa.select(BackgroundJob.id).where(BackgroundJob.job_type == TRANSCRIBE))
    words = [{"text": "Заявка.", "start": 0.05, "end": 0.7}]
    recognize_mock = AsyncMock(return_value=Recognition("ready", 1.0, words, "test-model"))
    monkeypatch.setattr(max_media_worker, "recognize", recognize_mock)
    recognition = claim(media, TRANSCRIBE)
    await handlers[TRANSCRIBE](recognition)
    await handlers[TRANSCRIBE](recognition)
    recognize_mock.assert_awaited_once_with(wav(1), "audio/wav", 10)
    await db.refresh(media)
    assert media.transcript == "Заявка." and media.words == words
    visible = (await media_by_message(db, [media.message_id]))[media.message_id][0]
    assert "private" not in str(visible) and "object_key" not in visible and "sha256" not in visible
    url = f"/api/v1/max/media/{media.id}"
    part = await client.get(url + "/content", headers={"Range": "bytes=0-3"})
    assert part.status_code == 206 and part.content == b"RIFF", part.text
    assert part.headers["content-range"] == f"bytes 0-3/{len(wav(1))}"
    assert "no-store" in part.headers["cache-control"]
    assert part.headers["content-disposition"].startswith("inline")
    full = await client.get(url + "/content?download=true")
    assert full.content == wav(1) and full.headers["content-disposition"].startswith("attachment")
    assert (await client.get(url + "/content", headers={"Range": "bytes=-4"})).content == bytes(4)
    assert (await client.get(url + "/content", headers={"Range": "bytes=5-3"})).status_code == 416
    change = {"version": media.version, "text": "Заявка на ремонт."}
    assert (await client.patch(url + "/transcript", json=change)).status_code == 403
    client.headers["X-CSRF-Token"] = owner_auth["csrf_token"]
    corrected = await client.patch(url + "/transcript", json=change)
    assert corrected.status_code == 200
    assert corrected.json()["corrected_text"] == change["text"]
    assert corrected.json()["transcript"] == visible["transcript"]
    assert (await client.patch(url + "/transcript", json=change)).status_code == 409
    queued = await client.post(url + "/retry")
    assert queued.status_code == 200 and queued.json()["asr_status"] == "pending"
    assert (await client.post(url + "/retry")).status_code == 409
    await db.refresh(media)
    rerun = claim(media, TRANSCRIBE)
    await handlers[TRANSCRIBE](rerun)
    await db.refresh(media)
    assert media.corrected_text == change["text"]
    assert [entry["type"] for entry in media.revisions] == ["correction", "asr"]
    message = await db.get(Message, media.message_id)
    assert message
    topic = await db.get(ConversationTopic, message.topic_id)
    assert topic
    topic.archived = True
    await db.commit()
    assert (await client.get(url + "/content")).status_code == 404
    assert (await client.patch(url + "/transcript", json=change)).status_code == 404
    assert (await client.post(url + "/retry")).status_code == 404
    topic.archived = False
    await clear_media(db, message)
    await db.commit()
    assert media.transcript is media.corrected_text is None and not media.words
    assert media.revisions == []
    assert not await media_by_message(db, [message.id])
    assert (await client.get(url + "/content")).status_code == 404
    await handlers[TRANSCRIBE](rerun)
    await handlers[DELETE](claim(media, DELETE))
    assert len(s3.deletes) == 1 and s3.deletes[0]["Key"] == s3.puts[0]["Key"]
    assert not await db.scalar(sa.select(MaxMedia.id))


async def test_failure_does_not_disclose_url_or_speech(
    db: AsyncSession,
    owner_auth: dict[str, Any],
) -> None:
    transport = AsyncMock()
    transport.download_file.side_effect = RuntimeError("https://example.org/private")
    adapter = MaxAdapter(
        "test-secret",
        transport,
        connection_id=uuid.uuid4(),
        cipher=SecretCipher(secrets.token_bytes(32)),
    )
    media = await seed(db, uuid.UUID(owner_auth["workspace"]["id"]), adapter)
    handlers = max_media_registry(
        storage=AttachmentStorage(FakeS3(), bucket="test"),
        adapter_factory=lambda _: adapter,
    )
    with pytest.raises(RetryJob) as exc:
        await handlers[DOWNLOAD](claim(media, DOWNLOAD))
    assert "example.org" not in str(exc.value)
    await handlers[DOWNLOAD](claim(media, DOWNLOAD, attempt=3))
    await db.refresh(media)
    assert media.status == "failed" and media.error and "example.org" not in media.error


async def test_long_job_lease_heartbeat_and_single_slot() -> None:
    async with SessionLocal.begin() as db:
        slow = await enqueue_job(db, "slow")
        second = await enqueue_job(db, "slow")
        await enqueue_job(db, "ordinary")
    started = asyncio.Event()
    ordinary = asyncio.Event()
    release = asyncio.Event()

    async def slow_job(job: ClaimedJob) -> None:
        started.set()
        await release.wait()

    async def ordinary_job(job: ClaimedJob) -> None:
        ordinary.set()

    supervisor = JobSupervisor(
        {"slow": LongRunningJob(slow_job, 5), "ordinary": ordinary_job},
        job_timeout_seconds=0.3,
        lease_seconds=1.0,
        poll_interval_seconds=0.01,
        heartbeat_interval_seconds=0.02,
        concurrency=2,
    )
    await supervisor.start()
    try:
        await asyncio.wait_for(started.wait(), 2)
        await asyncio.wait_for(ordinary.wait(), 2)
        await asyncio.sleep(0.35)
        async with SessionLocal() as db:
            one = await db.get(BackgroundJob, slow.id)
            two = await db.get(BackgroundJob, second.id)
            assert one and one.status == JobStatus.running and one.lease_until
            assert (one.lease_until - one.created_at).total_seconds() >= 5
            assert two and two.status == JobStatus.queued
            assert supervisor.is_healthy(max_age_seconds=0.5)
    finally:
        release.set()
        await supervisor.stop()


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="requires local ffmpeg")
async def test_real_decode_limits_and_local_tinyasr_when_installed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    over_limit = await recognize(wav(62), "audio/wav", 1)
    assert over_limit.status == "too_long" and not over_limit.words
    if shutil.which("ffprobe"):
        assert await inspect_media(wav(1), "audio/wav") == 1
        with pytest.raises(AttachmentValidationError):
            await inspect_media(b"invalid", "audio/wav")
    assert await preview_media(wav(1), "audio/wav", audio=True)
    settings = get_settings()
    if (settings.tinyasr_dir / "tinyasr-worker").exists():
        assert await tinyasr_available()
        silence = await recognize(wav(1), "audio/wav", 1)
        assert silence.status == "no_speech" and not silence.words
    monkeypatch.setattr(settings, "tinyasr_dir", tmp_path)
    assert not await tinyasr_available()
    with pytest.raises(FileNotFoundError):
        await recognize(wav(1), "audio/wav", 1)
