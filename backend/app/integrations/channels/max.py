"""MAX direct messages, control events and encrypted update envelopes."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, Protocol

from app.integrations.channels.base import (
    AdapterHealth,
    AttachmentReference,
    ChannelPayloadError,
    ChannelVerificationError,
    NormalizedInboundMessage,
    OutboundAttachment,
    OutboundMessage,
    SendResult,
)
from app.integrations.secrets import SecretCipher, SecretCipherError

MAX_UPDATES = (
    "message_created",
    "message_edited",
    "message_removed",
    "message_callback",
    "bot_started",
    "bot_stopped",
    "dialog_cleared",
    "dialog_removed",
)


class MaxAttachmentBlocked(ValueError):
    """The attachment violates the local size or network policy."""


class MaxAttachmentExpired(RuntimeError):
    """A signed MAX media link must be refreshed from its original message."""


class MaxIgnoredUpdate(ChannelPayloadError):
    """Valid but outside the direct customer channel."""


@dataclass(frozen=True, slots=True)
class MaxBotInfo:
    bot_id: str
    username: str | None
    subscribed: bool
    other_subscription: bool


class MaxTransport(Protocol):
    async def send_message(
        self,
        *,
        chat_id: str,
        text: str,
        reply_to_message_id: str | None,
        attachments: tuple[OutboundAttachment, ...] = (),
        user_id: str | None = None,
        buttons: list[list[dict[str, Any]]] | None = None,
        callback_id: str | None = None,
        upload_receipt: str | None = None,
    ) -> tuple[str, datetime]: ...

    async def inspect_bot(self, url: str, secret: str | None) -> MaxBotInfo: ...

    async def download_file(self, file_id: str) -> bytes: ...

    async def get_message_body(self, mid: str) -> Mapping[str, Any]: ...

    async def healthcheck(self) -> AdapterHealth: ...


def seal_max_update(cipher: SecretCipher, connection_id: uuid.UUID, raw: bytes) -> dict[str, str]:
    encrypted = cipher.encrypt(raw, associated_data=f"max:update:{connection_id}".encode())
    return {
        "max_encrypted": base64.b64encode(encrypted).decode("ascii"),
        "key_id": cipher.key_id,
    }


def max_update_digest(update: NormalizedInboundMessage) -> str:
    """Dedupe signed-link refreshes without equating two different customer actions."""
    stable = (
        update.event_id,
        update.thread_id,
        update.sender_id,
        update.text,
        update.reply_to_message_id,
        update.metadata.get("payload"),
        [(a.provider_type, a.filename, a.size_bytes) for a in update.attachments],
    )
    return hashlib.sha256(json.dumps(stable, separators=(",", ":")).encode()).hexdigest()


class MaxAdapter:
    provider = "max"

    def __init__(
        self,
        webhook_secret: str,
        transport: MaxTransport,
        *,
        connection_id: uuid.UUID | None = None,
        cipher: SecretCipher | None = None,
    ) -> None:
        if not webhook_secret:
            raise ValueError("MAX webhook secret must not be empty")
        self._webhook_secret = webhook_secret
        self._transport = transport
        self._connection_id = connection_id
        self._cipher = cipher

    async def verify(self, headers: Mapping[str, str], body: bytes) -> None:
        del body
        supplied = next(
            (value for key, value in headers.items() if key.lower() == "x-max-bot-api-secret"),
            "",
        )
        if not hmac.compare_digest(supplied.encode(), self._webhook_secret.encode()):
            raise ChannelVerificationError("invalid MAX webhook secret")

    def _open_update(self, payload: Mapping[str, Any]) -> Mapping[str, Any]:
        if "max_encrypted" not in payload:
            # Existing installations may have unprocessed updates in the old format.
            return payload
        if (
            not self._cipher
            or not self._connection_id
            or payload.get("key_id") != self._cipher.key_id
        ):
            raise ChannelPayloadError("MAX update key unavailable")
        try:
            raw = self._cipher.decrypt(
                base64.b64decode(payload["max_encrypted"], validate=True),
                associated_data=f"max:update:{self._connection_id}".encode(),
            )
            decoded = json.loads(raw)
        except (SecretCipherError, ValueError, TypeError):
            raise ChannelPayloadError("MAX update cannot be decrypted") from None
        if not isinstance(decoded, dict):
            raise ChannelPayloadError("invalid MAX update")
        return decoded

    def normalize_inbound(self, payload: Mapping[str, Any]) -> NormalizedInboundMessage:
        update = self._open_update(payload)
        kind = update.get("update_type")
        if not isinstance(kind, str):
            raise ChannelPayloadError("missing MAX update type")
        if kind not in MAX_UPDATES:
            raise MaxIgnoredUpdate("unsupported MAX update")
        message = _mapping(update.get("message"))
        body = _mapping(message.get("body"))
        recipient = _mapping(message.get("recipient"))
        if recipient.get("chat_type", "dialog") != "dialog" or update.get("post_id"):
            raise MaxIgnoredUpdate("not a direct dialog")

        thread_id = _id(recipient, "chat_id") or _id(update, "chat_id")
        timestamp = _id(update, "timestamp") or _id(message, "timestamp")
        try:
            occurred_at = datetime.fromtimestamp(int(timestamp) / 1000, UTC)
        except (ValueError, OverflowError, OSError):
            raise ChannelPayloadError("invalid MAX timestamp") from None

        metadata: dict[str, Any] = {"update_type": kind}
        sender = _mapping(update.get("user"))
        text = ""
        reply_to = None
        attachments: tuple[AttachmentReference, ...] = ()
        mid = _id(body, "mid") or _id(message, "mid", "message_id", "id")
        if kind in {"message_created", "message_edited"}:
            sender = _mapping(message.get("sender"))
            metadata["recipient_id"] = _id(recipient, "user_id")
            metadata["seq"] = _id(body, "seq")
            link = _mapping(message.get("link"))
            if link.get("type", "reply") == "reply":
                reply_to = _id(_mapping(link.get("message")), "mid") or _id(link, "mid") or None
            text = body["text"] if isinstance(body.get("text"), str) else ""
            attachments = _max_attachments(body, mid)
            if not text and not attachments and body.get("attachments"):
                text = "[Неподдерживаемое вложение MAX]"
            # The edit timestamp belongs to the Update. Message.timestamp refers to creation.
            event_id = f"{kind}:{mid}" + (f":{timestamp}" if kind == "message_edited" else "")
        elif kind == "message_removed":
            mid = _id(update, "message_id", "mid")
            event_id = f"{kind}:{mid}"
        elif kind == "message_callback":
            if not message:
                raise MaxIgnoredUpdate("keyboard was deleted")
            callback = _mapping(update.get("callback"))
            sender = _mapping(callback.get("user"))
            metadata["recipient_id"] = _id(_mapping(message.get("sender")), "user_id")
            reply_to = mid or None
            mid = _id(callback, "callback_id")
            metadata.update(callback_id=mid, payload=callback.get("payload") or "")
            event_id = f"{kind}:{mid}"
        else:
            event_id = mid = f"{kind}:{thread_id}:{timestamp}"
            if kind == "bot_started" and isinstance(update.get("payload"), str):
                metadata["payload"] = update["payload"]
        if sender.get("is_bot"):
            raise MaxIgnoredUpdate("bot message")
        sender_id = _id(sender, "user_id", "id") or _id(update, "user_id")
        if (
            not thread_id
            and sender_id
            and kind
            in {
                "message_created",
                "message_edited",
                "message_callback",
                "message_removed",
            }
        ):
            thread_id = f"user:{sender_id}"
        if (
            not mid
            or not thread_id
            or (not sender_id and kind != "message_removed")
            or max(map(len, (sender_id, thread_id, event_id))) > 512
        ):
            raise ChannelPayloadError("incomplete MAX identifiers")
        display_name = " ".join(
            str(sender[k]) for k in ("first_name", "last_name") if sender.get(k)
        ) or str(sender.get("name") or "")
        return NormalizedInboundMessage(
            provider=self.provider,
            event_id=event_id,
            message_id=mid,
            thread_id=thread_id,
            sender_id=sender_id,
            sender_display_name=display_name[:255] or None,
            text=text,
            occurred_at=occurred_at,
            attachments=attachments,
            reply_to_message_id=reply_to,
            metadata=metadata,
        )

    async def send_message(self, message: OutboundMessage) -> SendResult:
        provider_id, sent_at = await self._transport.send_message(
            chat_id=message.thread_id,
            text=message.text,
            reply_to_message_id=message.reply_to_message_id,
            attachments=message.attachments,
            user_id=message.recipient_id,
            buttons=message.buttons,
            callback_id=message.callback_id,
            upload_receipt=message.upload_receipt,
        )
        return SendResult(provider_message_id=provider_id, sent_at=sent_at)

    async def download_attachment(self, reference: AttachmentReference) -> bytes:
        if reference.download_url:
            if not reference.download_url.lower().startswith("https://"):
                raise MaxAttachmentBlocked("MAX attachment URL is not HTTPS")
            try:
                return await self._transport.download_file(reference.download_url)
            except MaxAttachmentExpired:
                if reference.video_token:
                    return await self._transport.download_file(reference.video_token)
                if not reference.provider_message_id:
                    raise
                # Never substitute an attachment from a later edit at the same position.
                mid = reference.provider_message_id
                body = await self._transport.get_message_body(mid)
                for item in _max_attachments(body, mid):
                    if (
                        item.provider_file_id == reference.provider_file_id
                        and item.provider_type == reference.provider_type
                        and item.download_url
                    ):
                        return await self._transport.download_file(item.download_url)
                raise MaxAttachmentBlocked("MAX attachment no longer available") from None
        if reference.video_token:
            return await self._transport.download_file(reference.video_token)
        raise MaxAttachmentBlocked("missing MAX attachment URL")

    async def healthcheck(self) -> AdapterHealth:
        return await self._transport.healthcheck()

    async def diagnostics(self, url: str, *, subscribe: bool) -> MaxBotInfo:
        return await self._transport.inspect_bot(url, self._webhook_secret if subscribe else None)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _id(mapping: Mapping[str, Any], *keys: str) -> str:
    for key in keys:
        value = mapping.get(key)
        if isinstance(value, (str, int)) and not isinstance(value, bool):
            return str(value)
    return ""


def _max_attachments(body: Mapping[str, Any], mid: str) -> tuple[AttachmentReference, ...]:
    raw = body.get("attachments")
    if not isinstance(raw, list):
        return ()
    result: list[AttachmentReference] = []
    for index, item in enumerate(raw):
        if not isinstance(item, Mapping):
            continue
        kind = item.get("type")
        if kind not in ("audio", "image", "video", "file", "sticker"):
            continue
        payload = _mapping(item.get("payload"))
        token = _id(payload, "token", "file_id", "photo_id", "id")
        url = _id(payload, "url")
        size = item.get("size", payload.get("size"))
        name = _id(item, "filename", "name") or _id(payload, "filename", "name")
        mime = _id(item, "mime_type") or _id(payload, "mime_type")
        result.append(
            AttachmentReference(
                provider_type=kind,
                provider_message_id=mid,
                provider_file_id=hashlib.sha256((token or url).encode()).hexdigest(),
                download_url=url or None,
                video_token=token if kind == "video" and token else None,
                filename=name[:255] or f"max-{kind}-{index + 1}",
                content_type=mime or None,
                size_bytes=size if type(size) is int and size >= 0 else None,
            )
        )
    return tuple(result)
