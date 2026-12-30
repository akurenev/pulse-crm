"""Binary allowlist for MAX, separate from interactive CRM uploads."""

from __future__ import annotations

import hashlib
from pathlib import PurePath

from app.integrations.s3 import (
    ALLOWED_TYPES_BY_EXTENSION,
    BLOCKED_EXTENSIONS,
    MAX_ATTACHMENT_BYTES,
    AttachmentValidationError,
    ValidatedAttachment,
    sanitize_filename,
    validate_attachment,
)


def _detect(data: bytes, kind: str) -> tuple[str, str] | None:
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if data.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif"
    if data.startswith(b"RIFF"):
        if data[8:12] == b"WEBP":
            return "image/webp", ".webp"
        if data[8:12] == b"WAVE":
            return "audio/wav", ".wav"
    if data.startswith(b"OggS") and (b"OpusHead" in data[:512] or b"vorbis" in data[:512]):
        return "audio/ogg", ".ogg"
    if data.startswith(b"fLaC"):
        return "audio/flac", ".flac"
    if data.startswith(b"#!AMR"):
        return "audio/amr", ".amr"
    if data.startswith(b"ID3") or (len(data) > 2 and data[0] == 255 and data[1] & 224 == 224):
        if data[0] == 255 and data[1] & 246 == 240:
            return "audio/aac", ".aac"
        return "audio/mpeg", ".mp3"
    if data[4:8] == b"ftyp" and len(data) >= 16:
        if kind == "audio" or data[8:12] == b"M4A ":
            return "audio/mp4", ".m4a"
        return "video/mp4", ".mp4"
    if data.startswith(b"\x1a\x45\xdf\xa3") and b"webm" in data[:256]:
        header = data[:8192]
        audio = kind == "audio" or (
            kind == "file"
            and (b"A_OPUS" in header or b"A_VORBIS" in header)
            and b"V_VP" not in header
            and b"V_AV1" not in header
        )
        return ("audio/webm" if audio else "video/webm"), ".webm"
    return None


def validate_media(kind: str, filename: str, data: bytes) -> ValidatedAttachment:
    name = sanitize_filename(filename)
    ext = PurePath(name).suffix.casefold()
    if not 0 < len(data) <= MAX_ATTACHMENT_BYTES or ext in BLOCKED_EXTENSIONS:
        raise AttachmentValidationError("invalid attachment size or extension")
    detected = _detect(data, kind)
    if detected:
        mime, suffix = detected
        expected = "image" if kind == "sticker" else kind
        if kind != "file" and not mime.startswith(f"{expected}/"):
            raise AttachmentValidationError("MAX media type mismatch")
        # Serve using a canonical extension, never the untrusted provider's extension.
        if ext != suffix and (ext, suffix) not in {(".jpeg", ".jpg"), (".opus", ".ogg")}:
            name = f"{PurePath(name).stem[:230]}{suffix}"
        return ValidatedAttachment(name, mime, len(data), hashlib.sha256(data).hexdigest())
    if kind != "file" or ext not in ALLOWED_TYPES_BY_EXTENSION:
        raise AttachmentValidationError("unsupported MAX attachment")
    if ext in {".jpg", ".jpeg", ".png", ".gif", ".webp"}:
        raise AttachmentValidationError("invalid MAX image signature")
    if ext in {".doc", ".xls", ".ppt"} and not data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
        raise AttachmentValidationError("invalid office signature")
    if ext == ".rtf" and not data.startswith(b"{\\rtf"):
        raise AttachmentValidationError("invalid RTF signature")
    if ext in {".txt", ".csv"}:
        try:
            data.decode("utf-8")
        except UnicodeError:
            raise AttachmentValidationError("invalid UTF-8") from None
        if b"\x00" in data:
            raise AttachmentValidationError("binary file")
    mime = sorted(ALLOWED_TYPES_BY_EXTENSION[ext] - {"application/octet-stream"})[0]
    return validate_attachment(name, mime, data)
