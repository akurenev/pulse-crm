#!/bin/sh
# Offline test of a locally built image, including Docker's configured runtime user.
# Use synthetic speech only. Example with macOS Milena and ffmpeg:
#   tmp=$(mktemp -d)
#   say -v Milena -o "$tmp/ru.aiff" 'Сегодня день хорошей погоды. Прошу оформить заявку на ремонт.'
#   ffmpeg -nostdin -v error -i "$tmp/ru.aiff" -c:a libopus "$tmp/ru.ogg"
#   scripts/smoke_tinyasr.sh pulse:test "$tmp/ru.ogg"
set -eu

if [ "$#" -ne 2 ] || [ -z "$1" ] || [ "${1#-}" != "$1" ]; then
    echo "Usage: $0 IMAGE {--self-test|SYNTHETIC_RUSSIAN.ogg}" >&2
    exit 2
fi
mode=speech
input=$2
if [ "$2" = --self-test ]; then
    mode=silence
    input=/dev/null
elif [ ! -f "$2" ] || [ ! -r "$2" ] || [ ! -s "$2" ] || [ "$(wc -c < "$2")" -gt 20971520 ]; then
    echo "Expected a readable, non-empty Ogg file up to 20 MiB." >&2
    exit 2
fi

# Send audio on stdin, so the Docker daemon can run in a VM without host bind mounts.
probe=$(cat <<'PY'
import asyncio
import io
import json
import os
import pwd
import re
import sys
import wave
from pathlib import Path

from app.integrations import max_media_audio as audio
from app.integrations.max_media_validation import validate_media
from app.integrations.s3 import AttachmentValidationError


def check(condition, reason):
    if not condition:
        raise SystemExit("FAIL: " + reason)


# This probe is executed by the same isolated launcher as ffprobe, ffmpeg and tinyasr.
# Creating an unconnected socket never contacts a network endpoint.
CHILD = """
import errno, json, resource, socket
try:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM):
        denied = False
except OSError as exc:
    denied = exc.errno == errno.EPERM
print(json.dumps({
    'socket_denied': denied,
    'limits': {name: resource.getrlimit(getattr(resource, 'RLIMIT_' + name))
               for name in ('CORE', 'CPU', 'FSIZE', 'AS')},
}))
"""


def silence(seconds):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(16000)
        writer.writeframes(bytes(seconds * 32000))
    return buffer.getvalue()


def verify_words(result):
    check(result.status == "ready" and result.words, "no Russian transcription")
    previous = 0
    for word in result.words:
        check(previous <= word["start"] <= word["end"] <= result.seconds + 0.25,
              "invalid word timestamps")
        previous = word["start"]
    actual = set(re.findall("[а-яё]+", " ".join(w["text"] for w in result.words).casefold()))
    expected = set("сегодня день хорошей погоды прошу оформить заявку на ремонт".split())
    matched = len(expected & actual)
    check(matched >= 7 and {"заявку", "ремонт"} <= actual,
          f"synthetic phrase mismatch ({matched}/{len(expected)} words)")
    return {"matched_words": matched, "expected_words": len(expected), "timestamps": len(result.words)}


async def main():
    check(sys.platform == "linux", "expected Linux")
    check(os.geteuid() != 0 and pwd.getpwuid(os.geteuid()).pw_name == "pulse",
          "the image must run as the non-root pulse user by default")
    interfaces = {line.split(":")[0].strip()
                  for line in Path("/proc/net/dev").read_text().splitlines()[2:]}
    check(interfaces == {"lo"}, "unexpected network interface")
    try:
        child = json.loads(await audio._execute(sys.executable, "-I", "-c", CHILD))
    except (OSError, RuntimeError, ValueError):
        raise SystemExit("FAIL: Linux media sandbox could not run the probe") from None
    check(child["socket_denied"], "the media sandbox permitted an Internet socket")
    limits = child["limits"]
    check(limits["CORE"] == [0, 0], "core dumps are enabled")
    for key, ceiling in (("CPU", 165), ("FSIZE", 128 << 20), ("AS", 1536 << 20)):
        soft, hard = limits[key]
        check(0 < soft <= hard <= ceiling, "invalid child " + key + " limit")

    check(await audio.tinyasr_available(), "tinyasr, its weights or media tools are unavailable")
    speech = sys.argv[1] == "speech"
    if speech:
        data = sys.stdin.buffer.read(20971521)
    else:
        # CI can run offline without shipping recordings or a text-to-speech engine.
        data = await audio._execute(
            "ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i",
            "anullsrc=channel_layout=mono:sample_rate=16000", "-t", "2",
            "-c:a", "libopus", "-f", "ogg", "pipe:1",
        )
    try:
        file = validate_media("audio", "synthetic.ogg", data)
        check(file.content_type == "audio/ogg", "expected an Ogg audio fixture")
        duration = await audio.inspect_media(data, file.content_type)
    except AttachmentValidationError:
        raise SystemExit("FAIL: synthetic audio did not pass media validation") from None
    check(duration is not None and 1 <= duration <= 30, "unexpected fixture duration")
    result = await audio.recognize(data, file.content_type, minutes=1)
    check(result.model and result.model.startswith("tinyasr:") and result.model.endswith(":ru"),
          "unexpected recognition model or language")
    check(result.seconds and abs(duration - result.seconds) < 0.5, "audio duration mismatch")
    details = verify_words(result) if speech else {}
    quiet = await audio.recognize(silence(1), "audio/wav", minutes=1) if speech else result
    check(quiet.status == "no_speech" and not quiet.words, "silence produced words")
    long = await audio.recognize(silence(62), "audio/wav", minutes=1)
    check(long.status == "too_long" and not long.words, "duration limit was ignored")
    print(json.dumps({
        "status": "ok", "user": "pulse", "network": "none", "model": result.model,
        "duration_seconds": round(result.seconds, 3), "fixture": sys.argv[1], **details,
        "silence": quiet.status, "duration_limit": long.status, **child,
    }, sort_keys=True))


try:
    asyncio.run(asyncio.wait_for(main(), timeout=60))
except TimeoutError:
    raise SystemExit("FAIL: offline media test timed out") from None
PY
)
exec docker run --rm --pull=never -i --network=none --no-healthcheck \
    --read-only --tmpfs /tmp:rw,nosuid,nodev,noexec,size=64m,mode=1777 \
    --cap-drop=ALL --security-opt=no-new-privileges --entrypoint python \
    "$1" -I -c "$probe" "$mode" < "$input"
