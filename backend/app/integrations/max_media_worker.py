"""Durable download, local transcription and removal for MAX media."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import SessionLocal
from app.integrations.channels.base import ChannelAdapter
from app.integrations.channels.max import MaxAttachmentBlocked
from app.integrations.max_media import (
    DELETE,
    DOWNLOAD,
    EXPIRE,
    MAX_MESSAGE_BYTES,
    TRANSCRIBE,
    asr_enabled,
    asr_minutes,
    queue_media,
)
from app.integrations.max_media_audio import Recognition, inspect_media, recognize
from app.integrations.max_media_models import MaxMedia
from app.integrations.max_media_validation import validate_media
from app.integrations.models import (
    ChannelConnection,
    ChannelKind,
    ConnectionStatus,
    Conversation,
    InboundEvent,
    Message,
)
from app.integrations.s3 import AttachmentStorage, AttachmentValidationError, StoredObject
from app.integrations.topics import notify_topic
from app.services.jobs import ClaimedJob, JobHandler, LongRunningJob, RetryJob

type AdapterFactory = Callable[[ChannelConnection], ChannelAdapter]


@dataclass(frozen=True)
class _Task:
    media: MaxMedia
    message: Message
    connection: ChannelConnection
    event: InboundEvent | None


async def _lock(db: AsyncSession, job: ClaimedJob) -> _Task | None:
    """Fence old retries and outstanding work after the customer edited/deleted a message."""

    query = (
        sa.select(MaxMedia, Message, ChannelConnection, InboundEvent)
        .join(Message, Message.id == MaxMedia.message_id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .join(ChannelConnection, ChannelConnection.id == Conversation.channel_connection_id)
        .outerjoin(
            InboundEvent,
            sa.and_(
                InboundEvent.id == MaxMedia.event_id,
                InboundEvent.workspace_id == job.workspace_id,
                InboundEvent.channel_connection_id == ChannelConnection.id,
            ),
        )
        .where(
            MaxMedia.workspace_id == job.workspace_id,
            Message.workspace_id == job.workspace_id,
            Conversation.workspace_id == job.workspace_id,
            ChannelConnection.workspace_id == job.workspace_id,
            ChannelConnection.kind == ChannelKind.max,
            MaxMedia.id == uuid.UUID(job.payload["media_id"]),
            MaxMedia.version == job.payload["version"],
        )
        .with_for_update(of=MaxMedia)
    )
    row = (await db.execute(query)).one_or_none()
    if row is None:
        return None
    media, message, connection, event = row
    if job.job_type == DELETE:
        if media.status != "deleting":
            return None
    elif message.metadata_json.get("removed"):
        return None
    elif job.job_type == DOWNLOAD:
        if media.status != "pending":
            return None
    elif media.status != "ready" or media.asr_status not in {"pending", "processing"}:
        return None
    return _Task(media, message, connection, event)


async def _reserve(job: ClaimedJob, size: int, duration: float | None) -> datetime:
    """Serialize per-event accounting, including overlapping transfers of different parts."""
    async with SessionLocal.begin() as db:
        current = await _lock(db, job)
        if not current or not current.event:
            raise MaxAttachmentBlocked("MAX media no longer available")
        media = current.media
        await db.scalar(
            sa.select(InboundEvent.id).where(InboundEvent.id == media.event_id).with_for_update()
        )
        used = await db.scalar(
            sa.select(sa.func.sum(MaxMedia.size_bytes)).where(
                MaxMedia.event_id == media.event_id,
                MaxMedia.id != media.id,
                MaxMedia.status.in_(["ready", "pending"]),
            )
        )
        if (used or 0) + size > MAX_MESSAGE_BYTES:
            raise MaxAttachmentBlocked("MAX message limit")
        at = media.created_at
        at = at.astimezone(UTC) if at.tzinfo else at.replace(tzinfo=UTC)
        media.object_key = AttachmentStorage.media_key(media.workspace_id, media.id, at)
        media.size_bytes, media.duration_seconds = size, duration
        return at


async def _forget_source(db: AsyncSession, media: MaxMedia) -> None:
    """Keep the event digest for deduplication. Wipe all temporary URLs once done."""
    if media.event_id is None:
        return
    await db.flush()
    event = await db.scalar(
        sa.select(InboundEvent)
        .where(
            InboundEvent.id == media.event_id,
            InboundEvent.workspace_id == media.workspace_id,
        )
        .with_for_update()
    )
    if event and not await db.scalar(
        sa.select(MaxMedia.id)
        .where(
            MaxMedia.event_id == media.event_id,
            MaxMedia.status.in_(["pending", "failed"]),
        )
        .limit(1)
    ):
        event.payload = {}


async def _expire(job: ClaimedJob, storage: AttachmentStorage | None) -> None:
    event_id = uuid.UUID(job.payload["event_id"])
    stale: list[tuple[uuid.UUID, str]] = []
    async with SessionLocal.begin() as db:
        rows = await db.execute(
            sa.select(MaxMedia, Message.topic_id)
            .join(Message, Message.id == MaxMedia.message_id)
            .where(
                MaxMedia.workspace_id == job.workspace_id,
                MaxMedia.event_id == event_id,
                MaxMedia.status != "ready",
            )
            .with_for_update(of=MaxMedia)
        )
        for media, topic_id in rows:
            if media.status in {"pending", "failed"}:
                media.status = "blocked"
                media.error = "Ссылка истекла. Попросите клиента прислать файл ещё раз."
                media.version += 1
                await notify_topic(db, topic_id)
            if media.object_key:
                stale.append((media.workspace_id, media.object_key))
        await db.execute(
            sa.update(InboundEvent)
            .where(
                InboundEvent.id == event_id,
                InboundEvent.workspace_id == job.workspace_id,
            )
            .values(payload={})
        )
    if storage:
        for workspace_id, key in stale:
            await storage.delete(workspace_id=workspace_id, object_key=key)


async def _process(
    job: ClaimedJob,
    task: _Task,
    storage: AttachmentStorage,
    factory: AdapterFactory,
) -> StoredObject | Recognition | None:
    media, connection = task.media, task.connection
    if job.job_type == DOWNLOAD:
        if connection.status == ConnectionStatus.disabled or not task.event:
            raise RuntimeError("MAX connection or update unavailable")
        adapter = factory(connection)
        update = adapter.normalize_inbound(task.event.payload)
        if update.message_id != task.message.provider_message_id:
            raise MaxAttachmentBlocked("MAX attachment message mismatch")
        reference = update.attachments[media.position]
        if reference.provider_type != media.kind:
            raise MaxAttachmentBlocked("MAX attachment type mismatch")
        content = await adapter.download_attachment(reference)
        validated = validate_media(media.kind, media.filename, content)
        duration = await inspect_media(content, validated.content_type)
        timestamp = await _reserve(job, validated.size_bytes, duration)
        return await storage.store_validated(
            workspace_id=media.workspace_id,
            validated=validated,
            content=content,
            media_id=media.id,
            now=timestamp,
        )

    if not media.object_key:
        raise RuntimeError("missing private media")
    if job.job_type == DELETE:
        await storage.delete(workspace_id=media.workspace_id, object_key=media.object_key)
        return None
    if not asr_enabled(connection):
        return Recognition("disabled", None, [], None)
    if not media.sha256 or not media.size_bytes or not media.content_type:
        raise RuntimeError("missing audio metadata")
    content = await storage.read_verified(
        workspace_id=media.workspace_id,
        object_key=media.object_key,
        expected_size_bytes=media.size_bytes,
        expected_sha256=media.sha256,
    )
    return await recognize(content, media.content_type, asr_minutes(connection))


async def _save(
    db: AsyncSession,
    task: _Task,
    result: StoredObject | Recognition | None,
) -> None:
    media = task.media
    if result is None:
        await db.delete(media)
        return
    media.version += 1
    if isinstance(result, StoredObject):
        attachment = result.attachment
        media.status = "ready"
        media.object_key = result.object_key
        media.content_type = attachment.content_type
        media.filename = attachment.filename
        media.size_bytes = attachment.size_bytes
        media.sha256 = attachment.sha256
        if media.kind == "audio" and asr_enabled(task.connection):
            media.asr_status = "pending"
            await queue_media(db, media, TRANSCRIBE)
        await _forget_source(db, media)
    elif not asr_enabled(task.connection):
        media.asr_status = "disabled"
    else:
        if media.transcript:
            media.revisions = [
                *media.revisions,
                {
                    "type": "asr",
                    "text": media.transcript,
                    "words": media.words,
                    "model": media.model_version,
                    "version": media.version - 1,
                },
            ]
        media.duration_seconds = result.seconds or media.duration_seconds
        media.asr_status = result.status
        media.model_version = result.model
        media.words = result.words
        media.transcript = " ".join(word["text"] for word in result.words) or None
    await notify_topic(db, task.message.topic_id)


async def _failure(job: ClaimedJob, *, blocked: bool) -> None:
    # A provider, SDK or decoder exception may contain a URL, client filename or token.
    # Persist only fixed messages and rethrow only a sanitized reason to the supervisor.
    if not blocked and job.attempts < job.max_attempts:
        raise RetryJob("MAX media temporarily unavailable", delay_seconds=2**job.attempts)
    if job.job_type == DELETE:
        raise RetryJob("MAX media removal unavailable", delay_seconds=30)
    async with SessionLocal.begin() as db:
        if task := await _lock(db, job):
            media = task.media
            if job.job_type == TRANSCRIBE:
                media.asr_status = "failed"
                media.asr_error = "Не удалось распознать запись на сервере CRM."
            elif blocked:
                media.status, media.error = "blocked", "Вложение не прошло проверку."
                await _forget_source(db, media)
            else:
                media.status, media.error = "failed", "Не удалось загрузить вложение."
            media.version += 1
            await notify_topic(db, task.message.topic_id)


def max_media_registry(
    *, storage: AttachmentStorage | None, adapter_factory: AdapterFactory
) -> dict[str, JobHandler]:
    async def handle(job: ClaimedJob) -> None:
        if job.job_type == EXPIRE:
            await _expire(job, storage)
            return
        async with SessionLocal.begin() as db:
            task = await _lock(db, job)
            if task is None:
                return
            if job.job_type == TRANSCRIBE:
                task.media.asr_status = "processing"
                await notify_topic(db, task.message.topic_id)
        # No open transaction during downloads, S3 operations, decoding or inference.
        try:
            if not storage:
                raise RuntimeError("storage unavailable")
            async with asyncio.timeout(175 if job.job_type == TRANSCRIBE else 25):
                result = await _process(job, task, storage, adapter_factory)
        except (MaxAttachmentBlocked, AttachmentValidationError):
            await _failure(job, blocked=job.job_type == DOWNLOAD)
            return
        except Exception:
            await _failure(job, blocked=False)
            return

        async with SessionLocal.begin() as db:
            current = await _lock(db, job)
            if current is not None:
                await _save(db, current, result)
                return
        # Deletion or replacement won the race with downloading the old blob.
        if isinstance(result, StoredObject):
            async with SessionLocal() as db:
                live = await db.scalar(
                    sa.select(MaxMedia.id).where(
                        MaxMedia.id == task.media.id,
                        MaxMedia.status.in_(["pending", "ready"]),
                        MaxMedia.object_key == result.object_key,
                    )
                )
            if not live:
                await storage.delete(
                    workspace_id=task.media.workspace_id, object_key=result.object_key
                )

    return {
        DOWNLOAD: handle,
        TRANSCRIBE: LongRunningJob(handle, timeout_seconds=180),
        DELETE: handle,
        EXPIRE: handle,
    }
