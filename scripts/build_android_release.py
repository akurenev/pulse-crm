"""Create the Pulse CRM Android signing key once, then build and verify APK and AAB."""

from __future__ import annotations

import argparse
import hashlib
import os
import secrets
import stat
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SIGNING = Path.home() / ".config" / "pulse-crm" / "android-signing"
STORE = SIGNING / "release.p12"
PASSWORD = SIGNING / "release.pass"
ALIAS = "pulse-crm"


def key_options(directory: Path = SIGNING) -> list[str | Path]:
    return [
        "-keystore",
        directory / STORE.name,
        "-storetype",
        "PKCS12",
        "-storepass:file",
        directory / PASSWORD.name,
    ]


def check_private(path: Path, mode: int) -> None:
    info = path.lstat()
    if info.st_uid != os.getuid() or info.st_mode != mode:
        raise SystemExit(f"Unsafe owner, type or permissions for {path.name}.")


def create_key() -> None:
    # Publish the pair together. A failed keytool run leaves no half-created key.
    SIGNING.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=SIGNING.parent) as temporary:
        directory = Path(temporary)
        with (directory / PASSWORD.name).open("x", encoding="ascii") as output:
            output.write(secrets.token_hex(32) + "\n")
        subprocess.run(
            [
                "keytool",
                "-genkeypair",
                *key_options(directory),
                "-alias",
                ALIAS,
                "-keyalg",
                "RSA",
                "-keysize",
                "4096",
                "-validity",
                "10950",
                "-dname",
                "CN=Pulse CRM Release",
                "-noprompt",
            ],
            check=True,
        )
        directory.rename(SIGNING)


def signing_certificate(init: bool) -> str:
    if SIGNING.resolve().is_relative_to(ROOT):
        raise SystemExit("The signing directory must be outside the repository.")
    if init and not SIGNING.exists():
        create_key()
    if not (STORE.exists() and PASSWORD.exists()):
        raise SystemExit(
            "Missing signing files. Restore the original directory from backup. "
            "Use --init-key only before the first release."
        )
    check_private(SIGNING, stat.S_IFDIR | 0o700)
    check_private(STORE, stat.S_IFREG | 0o600)
    check_private(PASSWORD, stat.S_IFREG | 0o600)
    certificate = subprocess.check_output(
        [
            "keytool",
            "-exportcert",
            *key_options(),
            "-alias",
            ALIAS,
        ]
    )
    return hashlib.sha256(certificate).hexdigest()


def build_release(certificate: str, offline: bool) -> None:
    sdk = os.environ.get("ANDROID_HOME")
    if not sdk:
        raise SystemExit("Set ANDROID_HOME to the Android SDK directory.")
    tools = sorted(
        (
            path
            for path in (Path(sdk) / "build-tools").glob("*")
            if (path / "apksigner").is_file()
        ),
        key=lambda path: path.name,
    )
    if not tools:
        raise SystemExit("Install Android SDK Build Tools.")
    subprocess.run(
        [
            "gradle",
            "--no-daemon",
            "--no-configuration-cache",
            *(["--offline"] if offline else []),
            ":app:testReleaseUnitTest",
            ":app:assembleRelease",
            ":app:bundleRelease",
        ],
        cwd=ROOT / "android",
        env={**os.environ, "PULSE_ANDROID_SIGNING_DIR": str(SIGNING)},
        check=True,
    )
    outputs = ROOT / "android" / "app" / "build" / "outputs"
    apk = outputs / "apk" / "release" / "app-release.apk"
    bundle = outputs / "bundle" / "release" / "app-release.aab"
    signatures = subprocess.check_output(
        [
            tools[-1] / "apksigner",
            "verify",
            "--print-certs",
            apk,
        ],
        text=True,
    )
    if (
        f"Signer #1 certificate SHA-256 digest: {certificate}"
        not in signatures.splitlines()
    ):
        raise SystemExit("The APK signing certificate does not match the release key.")
    subprocess.run(
        [
            "jarsigner",
            "-verify",
            "-strict",
            *key_options(),
            bundle,
            ALIAS,
        ],
        check=True,
    )
    print(f"Verified {apk.relative_to(ROOT)} and {bundle.relative_to(ROOT)}.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--init-key", action="store_true", help="Create or check the key and exit."
    )
    parser.add_argument(
        "--offline", action="store_true", help="Use only cached Gradle dependencies."
    )
    args = parser.parse_args()
    os.umask(0o077)
    certificate = signing_certificate(args.init_key)
    print(f"Signing certificate SHA-256: {certificate}", flush=True)
    if not args.init_key:
        build_release(certificate, args.offline)


if __name__ == "__main__":
    try:
        main()
    except OSError as error:
        name = Path(error.filename).name if error.filename else "Android build"
        raise SystemExit(f"{name}: {error.strerror}") from error
    except subprocess.CalledProcessError as error:
        raise SystemExit(
            f"{Path(error.cmd[0]).name} failed with status {error.returncode}."
        ) from error
