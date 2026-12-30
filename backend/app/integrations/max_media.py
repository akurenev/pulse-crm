"""Tenant-scoped MAX media registration, playback and transcript controls."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.integrations.channels.base import NormalizedInboundMessage
from app.integrations.max_media_audio import preview_media
from app.integrations.max_media_models import MaxMedia
from app.integrations.models import (
    Attachment,
    ChannelConnection,
    Conversation,
    InboundEvent,
    Message,
)
from app.integrations.s3 import (
    MAX_ATTACHMENT_BYTES,
    AttachmentStorage,
    AttachmentValidationError,
    sanitize_filename,
)
from app.security import AuthContext, CurrentMutationUser, CurrentUser
from app.services.events import record_audit_event
from app.services.jobs import enqueue_job

router = APIRouter(prefix="/max/media", tags=["max-media"])

DOWNLOAD = "max.media.download"
TRANSCRIBE = "max.media.transcribe"
DELETE = "max.media.delete"
EXPIRE = "max.media.expire"
MAX_PARTS = 12
MAX_MESSAGE_BYTES = 50 * 1024 * 1024
KINDS = frozenset({"image", "video", "audio", "file", "sticker"})


def asr_minutes(connection: ChannelConnection) -> int:
    minutes = connection.settings.get("max_asr_minutes", 10)
    return minutes if type(minutes) is int and 1 <= minutes <= 30 else 10


def asr_enabled(connection: ChannelConnection) -> bool:
    return connection.settings.get("max_asr_enabled", True) is True


async def queue_media(db: AsyncSession, media: MaxMedia, operation: str) -> None:
    await enqueue_job(
        db,
        operation,
        {"media_id": str(media.id), "version": media.version},
        workspace_id=media.workspace_id,
        dedupe_key=f"{operation}:{media.id}:{media.version}",
        max_attempts=3,
    )


async def register_media(
    db: AsyncSession,
    message: Message,
    normalized: NormalizedInboundMessage,
    connection: ChannelConnection,
    *,
    event: InboundEvent,
) -> None:
    """Register only a reference to the encrypted inbound event, in the same transaction."""

    if normalized.provider != "max" or not normalized.attachments:
        return
    if (
        event.workspace_id != message.workspace_id
        or connection.workspace_id != message.workspace_id
        or event.channel_connection_id != connection.id
    ):
        raise ValueError("invalid MAX event scope")
    await db.flush()
    pending = False
    for position, item in enumerate(normalized.attachments[:MAX_PARTS]):
        kind = item.provider_type if item.provider_type in KINDS else "unsupported"
        try:
            filename = sanitize_filename(item.filename)
        except AttachmentValidationError:
            filename = f"max-{kind}-{position + 1}"
        media = MaxMedia(
            workspace_id=message.workspace_id,
            message_id=message.id,
            event_id=event.id,
            position=position,
            kind=kind,
            filename=filename,
        )
        if kind == "unsupported":
            media.status, media.error = "blocked", "Тип вложения не поддерживается."
        elif item.size_bytes is not None and item.size_bytes > MAX_ATTACHMENT_BYTES:
            media.status, media.error = "blocked", "Файл превышает 20 МБ."
            media.size_bytes = min(item.size_bytes, 2**63 - 1)
        db.add(media)
        await db.flush()
        if media.status == "pending":
            pending = True
            await queue_media(db, media, DOWNLOAD)
    if len(normalized.attachments) > MAX_PARTS:
        db.add(
            MaxMedia(
                workspace_id=message.workspace_id,
                message_id=message.id,
                event_id=event.id,
                position=MAX_PARTS,
                kind="unsupported",
                filename="Другие вложения",
                status="blocked",
                error="Можно обработать до 12 вложений в сообщении.",
            )
        )
    if pending:
        # In particular, unsuccessful downloads cannot retain a signed URL indefinitely.
        await enqueue_job(
            db,
            EXPIRE,
            {"event_id": str(event.id)},
            workspace_id=message.workspace_id,
            run_at=datetime.now(UTC) + timedelta(hours=24),
            dedupe_key=f"{EXPIRE}:{event.id}",
        )
    else:
        event.payload = {}


async def register_outbound(db: AsyncSession, message: Message, attachment: Attachment) -> None:
    """Outbound uploads already have a verified private object. Never copy it."""

    if attachment.workspace_id != message.workspace_id or attachment.message_id != message.id:
        raise ValueError("invalid MAX upload scope")
    media_type = attachment.content_type.partition("/")[0]
    db.add(
        MaxMedia(
            workspace_id=message.workspace_id,
            message_id=message.id,
            kind=media_type if media_type in {"image", "audio", "video"} else "file",
            filename=attachment.original_filename,
            object_key=attachment.object_key,
            content_type=attachment.content_type,
            size_bytes=attachment.size_bytes,
            sha256=attachment.sha256,
            status="ready",
        )
    )
    await db.flush()


async def clear_media(db: AsyncSession, message: Message) -> None:
    """Cancel pending work, purge transcripts and retain only deletion tombstones."""

    rows = await db.scalars(
        sa.select(MaxMedia)
        .where(
            MaxMedia.workspace_id == message.workspace_id,
            MaxMedia.message_id == message.id,
            MaxMedia.status != "deleting",
        )
        .with_for_update()
    )
    sources: set[uuid.UUID] = set()
    for media in rows:
        if media.event_id:
            sources.add(media.event_id)
        if not media.object_key:
            await db.delete(media)
            continue
        media.status, media.filename, media.event_id = "deleting", "deleted", None
        media.transcript, media.corrected_text, media.words = None, None, []
        media.revisions = []
        media.corrected_at, media.corrected_by = None, None
        media.version += 1
        await queue_media(db, media, DELETE)
    if sources:
        await db.execute(
            sa.update(InboundEvent)
            .where(InboundEvent.workspace_id == message.workspace_id, InboundEvent.id.in_(sources))
            .values(payload={})
        )
    await db.flush()


def media_read(media: MaxMedia) -> dict[str, Any]:
    return {
        "id": str(media.id),
        "kind": media.kind,
        "filename": media.filename,
        "status": media.status,
        "error": media.error,
        "content_type": media.content_type,
        "size_bytes": media.size_bytes,
        "duration_seconds": media.duration_seconds,
        "asr_status": media.asr_status,
        "asr_error": media.asr_error,
        "transcript": media.transcript,
        "corrected_text": media.corrected_text,
        "words": media.words,
        "version": media.version,
    }


async def media_by_message(
    db: AsyncSession, message_ids: list[uuid.UUID]
) -> dict[uuid.UUID, list[dict[str, Any]]]:
    """Only pass IDs of messages already authorized by the topic reader."""

    result: dict[uuid.UUID, list[dict[str, Any]]] = {}
    if message_ids:
        rows = await db.scalars(
            sa.select(MaxMedia)
            .where(MaxMedia.message_id.in_(message_ids), MaxMedia.status != "deleting")
            .order_by(MaxMedia.position, MaxMedia.created_at)
        )
        for media in rows:
            result.setdefault(media.message_id, []).append(media_read(media))
    return result


async def _authorized(
    db: AsyncSession, context: AuthContext, media_id: uuid.UUID, *, write: bool = False
) -> tuple[MaxMedia, uuid.UUID, ChannelConnection]:
    from app.integrations.topics import require_topic

    missing = HTTPException(404, "Вложение не найдено.")
    query = (
        sa.select(MaxMedia, Message, ChannelConnection)
        .join(Message, Message.id == MaxMedia.message_id)
        .join(Conversation, Conversation.id == Message.conversation_id)
        .join(ChannelConnection, ChannelConnection.id == Conversation.channel_connection_id)
        .where(
            MaxMedia.id == media_id,
            MaxMedia.status != "deleting",
            MaxMedia.workspace_id == context.workspace_id,
            Message.workspace_id == context.workspace_id,
            Conversation.workspace_id == context.workspace_id,
            ChannelConnection.workspace_id == context.workspace_id,
        )
    )
    topic_id = await db.scalar(query.with_only_columns(Message.topic_id))
    if topic_id is None:
        raise missing
    await require_topic(db, context, topic_id, write=write, lock=write)
    query = query.where(Message.topic_id == topic_id)
    if write:
        query = query.with_for_update(of=MaxMedia)
    row = (await db.execute(query)).one_or_none()
    if row is None or row[1].metadata_json.get("removed"):
        raise missing
    return row[0], topic_id, row[2]


def _range(value: str, size: int) -> tuple[int, int]:
    """One byte-range, including suffix requests used by native players."""

    unit, _, bounds = value.partition("=")
    first, dash, last = bounds.partition("-")
    if unit == "bytes" and dash and (first or last) and len(bounds) < 48:
        if (not first or first.isdecimal()) and (not last or last.isdecimal()):
            start = int(first) if first else max(0, size - int(last))
            end = min(int(last), size - 1) if last and first else size - 1
            if start <= end:
                return start, end
    raise HTTPException(416, "Invalid range", headers={"Content-Range": f"bytes */{size}"})


@router.get("/{media_id}/content")
async def get_content(
    media_id: uuid.UUID,
    request: Request,
    context: CurrentUser,
    download: bool = False,
    preview: bool = False,
    compatible: bool = False,
    db: AsyncSession = Depends(get_session),
) -> Response:
    media, _, _ = await _authorized(db, context, media_id)
    if media.status != "ready" or not media.object_key or not media.size_bytes or not media.sha256:
        raise HTTPException(404, "Вложение недоступно.")
    storage = getattr(request.app.state, "attachment_storage", None)
    if not isinstance(storage, AttachmentStorage):
        raise HTTPException(503, "Хранилище недоступно.")
    size = media.size_bytes
    inline = not download and media.kind in {"audio", "video", "image", "sticker"}
    disposition = "inline" if inline else "attachment"
    headers = {
        "Cache-Control": "private, no-store",
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Content-Disposition": f"{disposition}; filename*=UTF-8''{quote(media.filename)}",
        "Accept-Ranges": "bytes",
    }
    bounds = request.headers.get("range")
    record_audit_event(
        db,
        workspace_id=context.workspace_id,
        event_type="max.media.opened",
        entity_type="message",
        entity_id=media.message_id,
        actor_id=context.user_id,
    )
    await db.commit()
    try:
        content = await storage.read_verified(
            workspace_id=media.workspace_id,
            object_key=media.object_key,
            expected_size_bytes=size,
            expected_sha256=media.sha256,
        )
    except (AttachmentValidationError, PermissionError):
        raise HTTPException(503, "Не удалось прочитать вложение.") from None
    mime = media.content_type
    if inline and ((preview and media.kind == "image") or (compatible and media.kind == "audio")):
        try:
            audio = media.kind == "audio"
            content = await preview_media(content, mime or "", audio=audio)
            size = len(content)
            mime = "audio/mpeg" if audio else "image/jpeg"
            headers["Content-Disposition"] = "inline"
        except (OSError, KeyError, RuntimeError, TimeoutError):
            raise HTTPException(422, "Не удалось подготовить предпросмотр.") from None
    start, end = _range(bounds, size) if bounds else (0, size - 1)
    if bounds:
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    return Response(
        content[start : end + 1],
        media_type=mime,
        status_code=206 if bounds else 200,
        headers=headers,
    )


async def _commit(
    db: AsyncSession, context: AuthContext, media: MaxMedia, topic_id: uuid.UUID, event_type: str
) -> dict[str, Any]:
    from app.integrations.topics import notify_topic

    record_audit_event(
        db,
        workspace_id=context.workspace_id,
        event_type=event_type,
        entity_type="message",
        entity_id=media.message_id,
        actor_id=context.user_id,
        payload={"media_id": str(media.id), "version": media.version},
    )
    await notify_topic(db, topic_id)
    await db.commit()
    return media_read(media)


@router.post("/{media_id}/retry")
async def retry(
    media_id: uuid.UUID,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    media, topic_id, connection = await _authorized(db, context, media_id, write=True)
    if media.status == "failed" and media.event_id:
        media.status, media.error = "pending", None
        operation = DOWNLOAD
    elif (
        media.status == "ready"
        and media.kind == "file"
        and media.content_type
        and media.content_type.startswith("audio/")
        and asr_enabled(connection)
    ):
        media.kind, media.asr_status = "audio", "pending"
        operation = TRANSCRIBE
    elif (
        media.status == "ready"
        and media.kind == "audio"
        and media.asr_status in {"ready", "no_speech", "failed", "too_long"}
        and asr_enabled(connection)
    ):
        media.asr_status, media.asr_error = "pending", None
        operation = TRANSCRIBE
    else:
        raise HTTPException(409, "Повторная обработка этого вложения недоступна.")
    media.version += 1
    await queue_media(db, media, operation)
    return await _commit(db, context, media, topic_id, "max.media.retried")


class Correction(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1)
    text: str | None = Field(max_length=50_000)

    @field_validator("text")
    @classmethod
    def validate_text(cls, value: str | None) -> str | None:
        if value is not None and (not value.strip() or "\x00" in value):
            raise ValueError("Введите текст или сбросьте исправление.")
        return value.strip() if value is not None else None


@router.patch("/{media_id}/transcript")
async def correct(
    media_id: uuid.UUID,
    correction: Correction,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    media, topic_id, _ = await _authorized(db, context, media_id, write=True)
    if media.version != correction.version:
        raise HTTPException(409, "Расшифровка уже изменена. Обновите диалог.")
    if (
        media.status != "ready"
        or media.kind != "audio"
        or media.asr_status not in {"ready", "failed", "no_speech", "too_long"}
    ):
        raise HTTPException(409, "Исправление расшифровки сейчас недоступно.")
    media.corrected_text = correction.text
    media.corrected_by, media.corrected_at = context.user_id, datetime.now(UTC)
    media.revisions = [
        *media.revisions,
        {
            "type": "correction",
            "text": correction.text,
            "author_id": str(context.user_id),
            "at": media.corrected_at.isoformat(),
            "version": media.version + 1,
        },
    ]
    media.version += 1
    return await _commit(db, context, media, topic_id, "max.media.transcript_corrected")
