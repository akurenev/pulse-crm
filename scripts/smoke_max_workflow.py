"""Exercise MAX inside one isolated process. No production database, MAX or push access.

Use --speech - for a synthetic Ogg/Opus fixture on stdin (see smoke_tinyasr.sh).
Only --s3 enables external storage. Writes are conditional and scoped to the test workspace.
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import os
import re
import secrets
import sys
import time
import wave
from contextlib import ExitStack, chdir
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID, uuid4

import httpx
import sqlalchemy as sa

DATABASE = "sqlite+aiosqlite:///:memory:"
API = "/api/v1"
CDN = "cdn.example.org"


class ProbeError(Exception):
    """Fixed error descriptions only, safe for a shared console."""


def check(value: object, reason: str) -> None:
    if not value:
        raise ProbeError(reason)


class TestObjects:
    """Only read or delete objects created by this process, even on partial failures."""

    def __init__(self, workspace: str, live: bool, cleanup: ExitStack) -> None:
        self.prefix = f"attachments/{UUID(workspace)}/"
        self.bucket = "test"
        self.client: Any = None
        self.marker = secrets.token_hex(16)
        self.cleanup = cleanup
        self.objects: dict[str, bytes] = {}
        if live:
            import boto3  # type: ignore[import-untyped]
            from botocore.config import Config  # type: ignore[import-untyped]

            self.bucket = os.environ["PULSE_S3_BUCKET"]
            self.client = boto3.client(
                "s3",
                endpoint_url=os.environ.get("PULSE_S3_ENDPOINT_URL"),
                region_name=os.environ.get("PULSE_S3_REGION", "ru-1"),
                aws_access_key_id=os.environ["PULSE_S3_ACCESS_KEY_ID"],
                aws_secret_access_key=os.environ["PULSE_S3_SECRET_ACCESS_KEY"],
                config=Config(
                    connect_timeout=3, read_timeout=5, retries={"max_attempts": 1}
                ),
            )
            cleanup.callback(self.client.close)

    def _owned_object(self, key: str) -> dict[str, str] | None:
        from botocore.exceptions import ClientError  # type: ignore[import-untyped]

        try:
            meta = self.client.head_object(Bucket=self.bucket, Key=key)
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] == 404:
                return None
            raise
        check(meta["Metadata"].get("probe") == self.marker, "foreign object")
        # Remove the exact version rather than leaving a delete marker over test data.
        return {"VersionId": meta["VersionId"]} if meta.get("VersionId") else {}

    def _cleanup(self, key: str) -> bool:
        if key not in self.objects or (version := self._owned_object(key)) is None:
            return False
        self.client.delete_object(Bucket=self.bucket, Key=key, **version)
        check(self._owned_object(key) is None, "storage cleanup")
        return True

    def put_object(self, **kwargs: Any) -> None:
        key = kwargs["Key"]
        check(
            kwargs["Bucket"] == self.bucket
            and key.startswith(self.prefix)
            and ".." not in key
            and key not in self.objects,
            "unexpected upload",
        )
        self.objects[key] = kwargs["Body"]
        if self.client:
            self.cleanup.callback(self._cleanup, key)
            kwargs["Metadata"]["probe"] = self.marker
            self.client.put_object(**kwargs, IfNoneMatch="*")

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        key = kwargs["Key"]
        check(
            kwargs["Bucket"] == self.bucket and key in self.objects, "unexpected read"
        )
        if self.client:
            obj: dict[str, Any] = self.client.get_object(**kwargs)
            return obj
        return {"Body": self.objects[key]}

    def generate_presigned_url(self, client_method: str, **kwargs: Any) -> str:
        raise ProbeError("unexpected public link")

    def delete_object(self, **kwargs: Any) -> None:
        key = kwargs["Key"]
        check(
            kwargs["Bucket"] == self.bucket and key in self.objects, "unexpected delete"
        )
        if self.client:
            check(self._cleanup(key), "missing test object")
        del self.objects[key]


def fixtures(path: str | None) -> dict[str, bytes]:
    audio = io.BytesIO()
    with wave.open(audio, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(bytes(32000))
    files = {"test.txt": "Тест MAX".encode(), "silence.wav": audio.getvalue()}
    if path:
        with ExitStack() as stack:
            stream = (
                sys.stdin.buffer
                if path == "-"
                else stack.enter_context(Path(path).open("rb"))
            )
            data = stream.read(1_048_577)
        check(
            len(data) <= 1_048_576 and data.startswith(b"OggS"),
            "expected Ogg up to 1 MiB",
        )
        files["speech.ogg"] = data
    return files


def verify_speech(item: dict[str, Any]) -> dict[str, int]:
    check(item["asr_status"] == "ready" and item["words"], "missing transcription")
    previous = 0
    for word in item["words"]:
        check(
            previous <= word["start"] <= word["end"] <= item["duration_seconds"] + 0.25,
            "word timestamps",
        )
        previous = word["start"]
    actual = set(re.findall("[а-яё]+", item["transcript"].casefold()))
    expected = {
        "сегодня",
        "день",
        "хорошей",
        "погоды",
        "прошу",
        "оформить",
        "заявку",
        "на",
        "ремонт",
    }
    matched = len(expected & actual)
    check(
        matched >= 7 and {"заявку", "ремонт"} <= actual,
        "unexpected synthetic transcription",
    )
    return {
        "matched_words": matched,
        "expected_words": len(expected),
        "timestamps": len(item["words"]),
    }


async def workflow(
    client: httpx.AsyncClient, files: dict[str, bytes], live: bool, cleanup: ExitStack
) -> dict[str, Any]:
    from app.db import SessionLocal
    from app.integrations.max_media import DELETE, DOWNLOAD, TRANSCRIBE
    from app.integrations.max_media_models import MaxMedia
    from app.integrations.max_media_worker import max_media_registry
    from app.integrations.runtime import JOB_INBOUND_PROCESS, RuntimeHandlers
    from app.integrations.s3 import AttachmentStorage
    from app.main import app
    from app.models import BackgroundJob
    from app.services.jobs import ClaimedJob

    async def api(
        path: str, payload: dict[str, Any] | None = None, **kwargs: Any
    ) -> Any:
        if payload is None:
            response = await client.get(API + path, **kwargs)
        else:
            response = await client.post(API + path, json=payload, **kwargs)
        return response.raise_for_status().json()

    auth = await api(
        "/auth/bootstrap",
        {
            "workspace_name": "Test",
            "workspace_slug": "max-test",
            "email": "test@example.org",
            "full_name": "Тест MAX",
            "password": secrets.token_urlsafe(),
        },
        headers={"X-Bootstrap-Token": os.environ["PULSE_BOOTSTRAP_TOKEN"]},
    )
    client.headers["X-CSRF-Token"] = auth["csrf_token"]
    workspace = auth["workspace"]["id"]
    owner = auth["user"]["id"]
    objects = TestObjects(workspace, live, cleanup)
    storage = AttachmentStorage(objects, bucket=objects.bucket)
    app.state.attachment_storage = storage
    factory = app.state.channel_adapter_factory.build
    handlers = RuntimeHandlers(adapter_factory=factory)
    media = max_media_registry(storage=storage, adapter_factory=factory)

    pipeline = (await api("/pipelines"))[0]
    stage = next(s for s in pipeline["stages"] if s["stage_type"] == "open")
    deal = await api(
        "/deals",
        {
            "title": "Тест MAX",
            "pipeline_id": pipeline["id"],
            "stage_id": stage["id"],
            "assignee_id": owner,
        },
    )
    queue = await api(
        "/admin/support/queues",
        {
            "name": "Тест",
            "members": [{"role": "dispatcher", "user_id": owner}],
            "sla_minutes": {"urgent": 10, "normal": 120, "low": 480, "high": 30},
            "close_hours": 48,
        },
    )
    secret = secrets.token_urlsafe()
    channel = await api(
        "/admin/integrations/channels",
        {
            "name": "Тест MAX",
            "kind": "max",
            "status": "active",
            "default_pipeline_id": pipeline["id"],
            "default_stage_id": stage["id"],
            "default_assignee_id": owner,
            "settings": {
                "max_mode": "mixed",
                "max_queue_id": queue["id"],
                "max_asr_enabled": True,
                "max_asr_minutes": 1,
            },
            "credentials": {
                "access_token": secrets.token_urlsafe(),
                "webhook_secret": secret,
            },
        },
    )
    diag = await api(f"/admin/integrations/channels/{channel['id']}/max/check", {})
    check(
        diag["healthy"] and diag["tinyasr_available"], "channel or tinyasr unavailable"
    )

    async def deliver(update: dict[str, Any]) -> None:
        update["timestamp"] = time.time_ns() // 1_000_000
        for duplicate in (False, True):
            result = await client.post(
                f"/hooks/v1/max/{channel['id']}",
                json=update,
                headers={"X-Max-Bot-Api-Secret": secret},
            )
            event = result.raise_for_status().json()
            check(
                event["accepted"] and event["duplicate"] == duplicate,
                "webhook deduplication",
            )
        await handlers.process_inbound(
            ClaimedJob(
                uuid4(),
                JOB_INBOUND_PROCESS,
                {"inbound_event_id": event["event_id"]},
                1,
                3,
                "probe",
                UUID(workspace),
            )
        )

    async def process(kind: str, count: int) -> None:
        # Execute only queued media jobs. Never run the scheduler or outbound handlers.
        async with SessionLocal() as db:
            jobs = list(
                await db.scalars(
                    sa.select(BackgroundJob).where(BackgroundJob.job_type == kind)
                )
            )
        check(len(jobs) == count, "missing or duplicate " + kind)
        for job in jobs:
            await media[kind](
                ClaimedJob(job.id, kind, job.payload, 1, 3, "probe", job.workspace_id)
            )

    async def receive(mid: str, text: str, attachments: list[dict[str, Any]]) -> None:
        await deliver(
            {
                "update_type": "message_created",
                "message": {
                    "sender": {"user_id": 31, "first_name": "Тест"},
                    "recipient": {"chat_id": 52, "chat_type": "dialog", "user_id": 27},
                    "body": {"mid": mid, "text": text, "attachments": attachments},
                },
            }
        )

    await receive("test.sale", "Вопрос по продаже", [])
    (review,) = (await api("/topics?kind=review"))["items"]
    path = f"/topics/{review['id']}"
    await api(
        path + "/resolve",
        {
            "expected_version": review["version"],
            "deal_id": deal["id"],
            "new_contact_name": "Тестовый контакт",
        },
    )
    await receive(
        "test.support",
        "Вопрос в поддержку",
        [
            {
                "type": "file" if name.endswith(".txt") else "audio",
                "filename": name,
                "size": len(data),
                "payload": {"url": f"https://{CDN}/{name}"},
            }
            for name, data in files.items()
        ],
    )
    (sale,) = (await api(f"/topics?deal_id={deal['id']}"))["items"]
    check(sale["id"] == review["id"] and sale["kind"] == "sale", "deal binding")
    messages = (await api(path + "/messages"))["items"]
    original, request = [m for m in messages if m["direction"] == "inbound"]
    check(len(request["media"]) == len(files), "missing attachments")
    split = await api(
        path + "/split-to-ticket",
        {
            "expected_version": sale["version"],
            "queue_id": queue["id"],
            "link_deal": True,
            "message_ids": [request["id"]],
            "ticket_title": "Тестовая заявка",
        },
    )
    (ticket,) = (await api(f"/tickets?deal_id={deal['id']}"))["items"]
    check(
        ticket["id"] == split["ticket_id"]
        and ticket["topic_id"] != sale["id"]
        and ticket["queue_id"] == queue["id"]
        and ticket["deal_id"] == deal["id"],
        "ticket link",
    )
    remaining = (await api(path + "/messages"))["items"]
    check(
        [m["id"] for m in remaining if m["direction"] == "inbound"] == [original["id"]],
        "sale history isolation",
    )
    await process(DOWNLOAD, len(files))
    await process(TRANSCRIBE, len(files) - 1)
    history = (await api(f"/topics/{ticket['topic_id']}/messages"))["items"]
    (moved,) = [m for m in history if m["direction"] == "inbound"]
    check(moved["id"] == request["id"], "ticket history")
    items = {item["filename"]: item for item in moved["media"]}
    check(items.keys() == files.keys(), "attachment names")
    for name, item in items.items():
        check(item["status"] == "ready", "attachment not ready")
        response = await client.get(
            f"{API}/max/media/{item['id']}/content?download=true"
        )
        check(
            response.status_code == 200 and response.content == files[name],
            "attachment bytes",
        )
    quiet = items["silence.wav"]
    check(
        quiet["asr_status"] == "no_speech" and not quiet["words"],
        "silence produced words",
    )
    details = verify_speech(items["speech.ogg"]) if "speech.ogg" in items else {}
    async with SessionLocal() as db:
        versions = list(
            await db.scalars(
                sa.select(MaxMedia.model_version).where(MaxMedia.kind == "audio")
            )
        )
        check(
            len(versions) == len(files) - 1
            and all(
                v and v.startswith("tinyasr:") and v.endswith(":ru") for v in versions
            ),
            "ASR model",
        )
    await deliver(
        {
            "update_type": "message_removed",
            "chat_id": 52,
            "message_id": "test.support",
            "user_id": 31,
        }
    )
    await process(DELETE, len(files))
    check(not objects.objects, "test objects remain")
    for item in items.values():
        check(
            (await client.get(f"{API}/max/media/{item['id']}/content")).status_code
            == 404,
            "deleted attachment still available",
        )
    return {
        "status": "ok",
        "max": "mock",
        "database": "memory",
        "deal": "linked",
        "ticket": "separate",
        "deduplication": "ok",
        "storage": "s3" if live else "memory",
        "attachments": len(files),
        "deleted": len(files),
        "model": "tinyasr:ru",
        "silence": "no_speech",
        **details,
    }


async def run(files: dict[str, bytes], live: bool) -> dict[str, Any]:
    from app.db import Base, engine
    from app.integrations.secrets import SecretCipher
    from app.integrations.transports import ChannelAdapterFactory
    from app.main import app

    def respond(request: httpx.Request) -> httpx.Response:
        check(request.method == "GET", "outbound message blocked")
        if request.url.host == CDN:
            check("Authorization" not in request.headers, "authorization on CDN")
            return httpx.Response(200, content=files[request.url.path[1:]])
        if request.url.path == "/me":
            return httpx.Response(200, json={"user_id": 27, "username": "test_bot"})
        check(request.url.path == "/subscriptions", "unexpected MAX request")
        return httpx.Response(200, json={"subscriptions": []})

    # SQLAlchemy 2.1 percent-encodes the colons in :memory: when rendering a URL.
    check(engine.url == sa.engine.make_url(DATABASE), "refusing external database")
    async with engine.begin() as db:
        await db.run_sync(Base.metadata.create_all)
    try:
        # ASGITransport does not start lifespan, background workers or external services.
        async with (
            httpx.AsyncClient(
                transport=httpx.MockTransport(respond), trust_env=False
            ) as mock,
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url="https://testserver",
                trust_env=False,
            ) as client,
        ):
            cipher = SecretCipher(secrets.token_bytes(32))
            app.state.integration_secret_cipher = cipher
            app.state.channel_adapter_factory = ChannelAdapterFactory(
                cipher, http_client=mock
            )
            with ExitStack() as cleanup:
                return await workflow(client, files, live, cleanup)
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--speech", metavar="FILE", help="synthetic Russian Ogg file or - for stdin"
    )
    parser.add_argument(
        "--s3", action="store_true", help="use configured private S3 for test files"
    )
    args = parser.parse_args()
    logging.disable(logging.CRITICAL)
    # Configure this standalone process before importing app.db. Do not load a local .env.
    for name in list(os.environ):
        if (
            name.startswith("PULSE_")
            and name != "PULSE_TINYASR_DIR"
            and not (args.s3 and name.startswith("PULSE_S3_"))
        ):
            del os.environ[name]
    os.environ.update(
        PULSE_ENVIRONMENT="test",
        PULSE_DATABASE_URL=DATABASE,
        PULSE_JOB_RUNNER_ENABLED="false",
        PULSE_BOOTSTRAP_TOKEN=secrets.token_urlsafe(),
        PULSE_SECRET_KEY=secrets.token_urlsafe(),
        PULSE_MAX_MEDIA_HOSTS=json.dumps([CDN]),
    )
    try:
        files = fixtures(args.speech)
        with TemporaryDirectory() as tmp, chdir(tmp):
            report = asyncio.run(run(files, args.s3))
        print(json.dumps(report, sort_keys=True))
    except ProbeError as exc:
        raise SystemExit(f"FAIL: {exc}") from None
    except Exception as exc:  # noqa: BLE001
        # Provider errors can carry signed URLs, keys, object names and credentials.
        raise SystemExit(f"FAIL: {type(exc).__name__}") from None


if __name__ == "__main__":
    main()
