"""Offline Russian speech recognition. No remote fallback, token or provider URL."""

from __future__ import annotations

import asyncio
import json
import math
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, BinaryIO

from app.config import get_settings
from app.integrations.s3 import AttachmentValidationError

# Explicit demuxers only. Never let ffmpeg probe an arbitrary playlist/document.
DEMUXERS = {
    "audio/ogg": "ogg",
    "audio/wav": "wav",
    "audio/mpeg": "mp3",
    "audio/mp4": "mov",
    "audio/aac": "aac",
    "audio/flac": "flac",
    "audio/webm": "matroska",
    "audio/amr": "amr",
    "video/mp4": "mov",
    "video/webm": "matroska",
    "image/jpeg": "jpeg_pipe",
    "image/png": "png_pipe",
    "image/gif": "gif",
    "image/webp": "webp_pipe",
}
PCM_BYTES_PER_SECOND = 16_000 * 4
_preview_slots = asyncio.Semaphore(2)


@dataclass(frozen=True)
class Recognition:
    status: str
    seconds: float | None
    words: list[dict[str, Any]]
    model: str | None


async def _execute(
    *command: str,
    stdin: BinaryIO | int = asyncio.subprocess.DEVNULL,
    stdout: BinaryIO | int = asyncio.subprocess.PIPE,
) -> bytes:
    # Only pass the executable search path. No inherited CRM, cloud or proxy credentials.
    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        str(Path(__file__).with_name("max_media_sandbox.py")),
        *command,
        stdin=stdin,
        stdout=stdout,
        stderr=asyncio.subprocess.DEVNULL,
        env={"PATH": os.environ.get("PATH", os.defpath), "OPENBLAS_NUM_THREADS": "1"},
    )
    try:
        data, _ = await proc.communicate()
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()
    if proc.returncode:
        raise RuntimeError("local audio processing failed")
    return data or b""


async def tinyasr_available() -> bool:
    """Explicit admin probe. Load the local weights without using a customer recording."""
    root = get_settings().tinyasr_dir
    if (
        not shutil.which("ffmpeg")
        or not shutil.which("ffprobe")
        or not (root / "revision").is_file()
    ):
        return False
    try:
        async with asyncio.timeout(5):
            await _execute(str(root / "tinyasr-worker"))
    except (OSError, RuntimeError, TimeoutError):
        return False
    return True


def _input(source: Path, mime: str) -> list[str]:
    demuxer = DEMUXERS[mime]
    return [
        "-v",
        "error",
        "-max_alloc",
        "67108864",
        "-threads",
        "1",
        "-protocol_whitelist",
        "file",
        "-f",
        demuxer,
        *(["-enable_drefs", "0", "-use_absolute_path", "0"] if demuxer == "mov" else []),
        "-i",
        str(source),
    ]


async def inspect_media(content: bytes, mime: str) -> float | None:
    """Quarantine malformed containers and excessive dimensions before exposing an object."""
    if mime not in DEMUXERS:
        return None
    try:
        async with asyncio.timeout(8):
            with tempfile.TemporaryDirectory(prefix="pulse-probe-") as tempdir:
                source = Path(tempdir, "input")
                await asyncio.to_thread(source.write_bytes, content)
                audio = mime.startswith("audio/")
                stream = "a:0" if audio else "v:0"
                raw = await _execute(
                    "ffprobe",
                    "-select_streams",
                    stream,
                    "-show_entries",
                    "stream=width,height,codec_name,channels,sample_rate:format=duration",
                    "-of",
                    "json",
                    *_input(source, mime),
                )
                info = json.loads(raw)
                track = info["streams"][0]
                if audio:
                    if (
                        not 0 < int(track["channels"]) <= 8
                        or not 0 < int(track["sample_rate"]) <= 192000
                    ):
                        raise ValueError("invalid audio")
                else:
                    width, height = int(track["width"]), int(track["height"])
                    if (
                        not 0 < width <= 16384
                        or not 0 < height <= 16384
                        or width * height > 32000000
                    ):
                        raise ValueError("invalid dimensions")
                # Decode the first frame, not just an attacker-controlled header.
                await _execute(
                    "ffmpeg",
                    "-nostdin",
                    "-xerror",
                    "-filter_threads",
                    "1",
                    *_input(source, mime),
                    "-map",
                    f"0:{stream}",
                    "-frames:a" if audio else "-frames:v",
                    "1",
                    "-threads",
                    "1",
                    "-f",
                    "null",
                    "-",
                )
                duration = float(info.get("format", {}).get("duration", 0))
                return duration if math.isfinite(duration) and duration > 0 else None
    except (ValueError, KeyError, IndexError, TypeError, RuntimeError, TimeoutError):
        raise AttachmentValidationError("invalid media stream") from None


async def preview_media(content: bytes, mime: str, *, audio: bool) -> bytes:
    """No new storage. An inert first frame, or bounded MP3 for incompatible browsers."""
    options = (
        [
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            "16000",
            "-b:a",
            "32k",
            "-c:a",
            "libmp3lame",
            "-f",
            "mp3",
            "-fs",
            "20971520",
        ]
        if audio
        else [
            "-map",
            "0:v:0",
            "-vf",
            "scale=w='min(1000,iw)':h='min(1000,ih)':force_original_aspect_ratio=decrease",
            "-frames:v",
            "1",
            "-c:v",
            "mjpeg",
            "-f",
            "image2pipe",
        ]
    )
    async with asyncio.timeout(20 if audio else 8), _preview_slots:
        with tempfile.TemporaryDirectory(prefix="pulse-preview-") as tempdir:
            source = Path(tempdir, "input")
            await asyncio.to_thread(source.write_bytes, content)
            result = await _execute(
                "ffmpeg",
                "-nostdin",
                "-xerror",
                "-filter_threads",
                "1",
                *_input(source, mime),
                "-map_metadata",
                "-1",
                "-threads",
                "1",
                *options,
                "pipe:1",
            )
            if not result or len(result) >= 20 * 1024 * 1024:
                raise RuntimeError("media preview unavailable")
            return result


def _words(raw: bytes) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for line in raw.decode().splitlines():
        start_str, end_str, text = line.split("\t", 2)
        start, end = float(start_str), float(end_str)
        if not 0 <= start <= end or not math.isfinite(end):
            raise ValueError("invalid tinyasr timestamp")
        result.append({"text": text, "start": start, "end": end})
    return result


async def recognize(content: bytes, mime: str, minutes: int) -> Recognition:
    """Bound decoded size even on compressed files with forged duration metadata."""

    if not 1 <= minutes <= 30:
        raise ValueError("invalid audio duration limit")
    limit = minutes * 60
    root = get_settings().tinyasr_dir.resolve()
    # A private seekable input is needed for non-fragmented MP4 with the index at EOF.
    # PCM is anonymous, bounded by -t and unlinked even on cancellation.
    with (
        tempfile.TemporaryDirectory(prefix="pulse-asr-") as tempdir,
        tempfile.TemporaryFile() as pcm,
    ):
        source = Path(tempdir, "audio")
        await asyncio.to_thread(source.write_bytes, content)
        async with asyncio.timeout(10):
            await _execute(
                "ffmpeg",
                "-nostdin",
                "-xerror",
                *_input(source, mime),
                "-map",
                "0:a:0",
                "-vn",
                "-sn",
                "-dn",
                "-t",
                str(limit + 1),
                "-ac",
                "1",
                "-ar",
                "16000",
                "-threads",
                "1",
                "-f",
                "f32le",
                "pipe:1",
                stdout=pcm,
            )
        seconds = pcm.tell() / PCM_BYTES_PER_SECOND
        if seconds > limit:
            return Recognition("too_long", None, [], None)
        if not seconds:
            raise ValueError("empty audio")
        pcm.seek(0)
        revision = (root / "revision").read_text(encoding="ascii").strip()
        raw = await _execute(str(root / "tinyasr-worker"), stdin=pcm)
        words = _words(raw)
    return Recognition("ready" if words else "no_speech", seconds, words, f"tinyasr:{revision}:ru")
