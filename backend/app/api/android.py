"""Workspace-scoped APK publishing and revocable, anonymous QR downloads."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, datetime

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.api.private import PrivateValidationRoute
from app.db import get_session
from app.models import AndroidRelease, utcnow
from app.security import CurrentAdmin, CurrentUser, new_token
from app.services.apk import ApkVerifierUnavailable, InvalidApk, inspect_apk
from app.services.events import record_audit_event

router = APIRouter(prefix="/android", tags=["android"], route_class=PrivateValidationRoute)
APK_TYPE = "application/vnd.android.package-archive"
MAX_APK_SIZE = 20 * 1024 * 1024


class ReleaseRead(BaseModel):
    version_name: str
    version_code: int
    size_bytes: int
    sha256: str
    published_at: datetime
    download_path: str


@router.get("/release")
async def current_release(
    context: CurrentUser,
    db: AsyncSession = Depends(get_session),
) -> ReleaseRead | None:
    release = await db.get(AndroidRelease, context.workspace_id)
    if release is None or release.download_token is None:
        return None
    return ReleaseRead(
        version_name=release.version_name,
        version_code=release.version_code,
        size_bytes=release.size_bytes,
        sha256=release.sha256,
        published_at=release.published_at.replace(tzinfo=UTC),
        download_path=f"/api/v1/android/download/{release.download_token}/Pulse-CRM.apk",
    )


async def _read_apk(request: Request) -> bytes:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != APK_TYPE:
        raise HTTPException(415, "Выберите файл APK.")
    length = request.headers.get("content-length")
    if length is not None:
        if not re.fullmatch(r"[0-9]{1,20}", length):
            raise HTTPException(400, "Некорректный размер файла.")
        if int(length) > MAX_APK_SIZE:
            raise HTTPException(413, "Размер APK не должен превышать 20 МБ.")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > MAX_APK_SIZE:
            raise HTTPException(413, "Размер APK не должен превышать 20 МБ.")
        data.extend(chunk)
    if not data:
        raise HTTPException(422, "Файл APK пуст.")
    return bytes(data)


@router.put("/release")
async def publish_release(
    request: Request,
    context: CurrentAdmin,
    db: AsyncSession = Depends(get_session),
) -> ReleaseRead:
    data = await _read_apk(request)
    try:
        info = await run_in_threadpool(inspect_apk, data)
    except InvalidApk as exc:
        raise HTTPException(422, str(exc)) from exc
    except ApkVerifierUnavailable as exc:
        raise HTTPException(503, "Проверка APK временно недоступна.") from exc

    sha256 = hashlib.sha256(data).hexdigest()
    values = {
        "version_name": info.version_name,
        "version_code": info.version_code,
        "size_bytes": len(data),
        "sha256": sha256,
        "published_at": utcnow(),
        "download_token": new_token(),
        "apk": data,
    }
    # Check the pinned signer and monotonic version in the write itself, including
    # concurrent first uploads. Never change the pin, even after unpublishing.
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(AndroidRelease).values(
        workspace_id=context.workspace_id, signer_sha256=info.signer_sha256, **values
    )
    published = await db.scalar(
        statement.on_conflict_do_update(
            index_elements=[AndroidRelease.workspace_id],
            set_={key: statement.excluded[key] for key in values},
            where=sa.and_(
                AndroidRelease.signer_sha256 == info.signer_sha256,
                sa.or_(
                    AndroidRelease.version_code < info.version_code,
                    AndroidRelease.sha256 == sha256,
                ),
            ),
        ).returning(AndroidRelease.workspace_id)
    )
    if published is None:
        signer = await db.scalar(
            sa.select(AndroidRelease.signer_sha256).where(
                AndroidRelease.workspace_id == context.workspace_id
            )
        )
        if signer != info.signer_sha256:
            raise HTTPException(409, "APK подписан другим сертификатом.")
        raise HTTPException(409, "Загрузите APK с более высоким номером сборки.")

    record_audit_event(
        db,
        workspace_id=context.workspace_id,
        event_type="android_release.published",
        entity_type="android_release",
        entity_id=context.workspace_id,
        actor_id=context.user_id,
        payload={"version_code": info.version_code, "sha256": sha256},
    )
    release = await current_release(context, db)
    assert release is not None
    await db.commit()
    return release


@router.delete("/release", status_code=204)
async def unpublish_release(
    context: CurrentAdmin,
    db: AsyncSession = Depends(get_session),
) -> None:
    removed = await db.scalar(
        sa.update(AndroidRelease)
        .where(
            AndroidRelease.workspace_id == context.workspace_id,
            AndroidRelease.download_token.is_not(None),
        )
        .values(download_token=None, apk=None)
        .returning(AndroidRelease.workspace_id)
    )
    if removed is not None:
        record_audit_event(
            db,
            workspace_id=context.workspace_id,
            event_type="android_release.unpublished",
            entity_type="android_release",
            entity_id=context.workspace_id,
            actor_id=context.user_id,
        )
    await db.commit()


@router.get("/download/{token}/Pulse-CRM.apk", response_class=Response)
async def download_release(token: str, db: AsyncSession = Depends(get_session)) -> Response:
    data = None
    if re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        data = await db.scalar(
            sa.select(AndroidRelease.apk).where(AndroidRelease.download_token == token)
        )
    if data is None:
        raise HTTPException(404, "Ссылка недействительна. Откройте новый QR-код в CRM.")
    return Response(
        content=data,
        media_type=APK_TYPE,
        headers={
            "Content-Disposition": 'attachment; filename="Pulse-CRM.apk"',
            "X-Content-Type-Options": "nosniff",
        },
    )
