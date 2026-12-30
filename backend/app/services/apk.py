"""Inspect an Android release without installing it or trusting client metadata."""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory


class InvalidApk(ValueError):
    """Only user-safe validation errors may be returned to the client."""


class ApkVerifierUnavailable(RuntimeError):
    """The host could not run the Android build tools."""


@dataclass(frozen=True)
class ApkInfo:
    version_name: str
    version_code: int
    signer_sha256: str


def _run(directory: str, *command: str) -> str:
    # Keep the server's database, signing and integration secrets out of child processes.
    env = {key: os.environ[key] for key in ("PATH", "JAVA_HOME") if key in os.environ}
    env.update(LC_ALL="C", JAVA_TOOL_OPTIONS="-Xmx128m -Djava.awt.headless=true")
    try:
        result = subprocess.run(
            [*command, "release.apk"],
            cwd=directory,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ApkVerifierUnavailable from exc
    if result.returncode:
        raise InvalidApk("Не удалось проверить APK. Выберите подписанную сборку Pulse CRM.")
    return result.stdout.decode("utf-8", errors="replace")


def inspect_apk(data: bytes) -> ApkInfo:
    if not data.startswith(b"PK\x03\x04"):
        raise InvalidApk("Выберите файл APK.")
    with TemporaryDirectory(prefix="pulse-apk-") as directory:
        Path(directory, "release.apk").write_bytes(data)
        verified = _run(directory, "apksigner", "verify", "--verbose", "--print-certs")
        fingerprints = re.findall(
            r"^Signer #\d+ certificate SHA-256 digest: ([0-9A-Fa-f]{64})$",
            verified,
            re.MULTILINE,
        )
        if len(fingerprints) != 1 or not re.search(
            r"^Verified using v(?:2|3|3\.1) scheme \([^)]+\): true$", verified, re.MULTILINE
        ):
            raise InvalidApk("Нужен APK с одной действительной подписью версии v2 или v3.")
        badging = _run(directory, "aapt", "dump", "badging")

    package = re.match(
        r"package: name='org\.pulsecrm\.mobile' versionCode='([0-9]{1,10})' "
        r"versionName='([0-9][0-9a-zA-Z._+-]{0,63})'",
        badging,
    )
    if (
        not package
        or not 1 <= int(package[1]) <= 2_100_000_000
        or " split=" in badging.split("\n", 1)[0]
        or "application-debuggable" in badging.splitlines()
    ):
        raise InvalidApk("Нужен релизный APK приложения Pulse CRM с номером версии.")
    return ApkInfo(package[2], int(package[1]), fingerprints[0].lower())
