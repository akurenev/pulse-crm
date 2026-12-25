"""Workspace-scoped, resumable backfill of missing company details."""

from __future__ import annotations

import asyncio
import re
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import SessionLocal, get_session
from app.integrations.dadata import (
    COMMON_FIELDS,
    COMPANY_FIELDS,
    DaDataParty,
    get_api_key,
    lookup_parties,
)
from app.integrations.models import DaDataBulkItem, DaDataConnection, ImportJob, ImportStatus
from app.integrations.secrets import SecretCipher
from app.models import BackgroundJob, Company, Membership, Role, User
from app.security import CurrentAdmin
from app.services.events import record_domain_event
from app.services.jobs import ClaimedJob, JobHandler

router = APIRouter(prefix="/admin/integrations/dadata/bulk", tags=["admin"])
DADATA_JOB_TYPE = "dadata.fill_companies"
BATCH_SIZE = 20


class Preview(BaseModel):
    total: int = 0
    no_inn: int = 0
    duplicates: int = 0
    complete: int = 0
    eligible: int = 0


class BulkRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    status: ImportStatus
    counts: dict[str, int]
    last_error: str | None
    updated_at: datetime


class Start(BaseModel):
    expected_version: int = Field(ge=1)


class Action(BaseModel):
    job_id: uuid.UUID


def _blank(value: object) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _required(inn: str) -> tuple[str, ...]:
    return COMPANY_FIELDS if len(inn) == 10 else COMMON_FIELDS


async def _scan(
    db: AsyncSession, workspace_id: uuid.UUID, *, job_id: uuid.UUID | None = None
) -> Preview:
    """A local preview costs no API requests. Persist only ids and versions on start."""
    stats = Preview()
    rows = await db.stream(
        sa.select(
            Company.id,
            Company.version,
            Company.inn,
            Company.custom_fields,
            sa.func.count().over(partition_by=Company.inn).label("occurrences"),
        )
        .where(Company.workspace_id == workspace_id, Company.deleted_at.is_(None))
        .execution_options(yield_per=500)
    )
    async for chunk in rows.partitions(500):
        items = []
        for row in chunk:
            inn = row.inn
            stats.total += 1
            if not inn or not re.fullmatch(r"[0-9]{10}(?:[0-9]{2})?", inn):
                stats.no_inn += 1
            elif row.occurrences > 1:
                stats.duplicates += 1
            elif all(not _blank(row.custom_fields.get(key)) for key in _required(inn)):
                stats.complete += 1
            else:
                stats.eligible += 1
                if job_id:
                    items.append(
                        {"job_id": job_id, "company_id": row.id, "company_version": row.version}
                    )
        if items:
            await db.execute(sa.insert(DaDataBulkItem), items)
    return stats


async def _latest(
    db: AsyncSession, workspace_id: uuid.UUID, *, lock: bool = False
) -> ImportJob | None:
    query = (
        sa.select(ImportJob)
        .where(ImportJob.workspace_id == workspace_id, ImportJob.provider == "dadata")
        .order_by(ImportJob.created_at.desc(), ImportJob.id.desc())
        .limit(1)
    )
    return await db.scalar(query.with_for_update() if lock else query)


async def _connection(db: AsyncSession, workspace_id: uuid.UUID) -> DaDataConnection:
    if not get_settings().job_runner_enabled:
        raise HTTPException(503, "dadata_runner_disabled")
    # Serialize administrative starts and resumes, including the first run.
    connection = await db.get(DaDataConnection, workspace_id, with_for_update=True)
    if connection is None or not connection.encrypted_api_key:
        raise HTTPException(409, "dadata_not_configured")
    return connection


def _enqueue(db: AsyncSession, job: ImportJob) -> None:
    db.add(
        BackgroundJob(
            workspace_id=job.workspace_id,
            job_type=DADATA_JOB_TYPE,
            payload={"job_id": str(job.id), "version": job.version},
            dedupe_key=f"dadata:{job.id}:{job.version}",
        )
    )


async def _save_action(
    db: AsyncSession, job: ImportJob, actor_id: uuid.UUID, action: str
) -> ImportJob:
    if job.status == ImportStatus.running:
        _enqueue(db, job)
    record_domain_event(
        db,
        workspace_id=job.workspace_id,
        event_type=f"dadata.bulk_{action}",
        entity_type="import_job",
        entity_id=job.id,
        actor_id=actor_id,
        payload={"eligible": job.counts["eligible"]},
    )
    await db.commit()
    return job


@router.get("", response_model=BulkRead | None)
async def latest(
    context: CurrentAdmin, db: AsyncSession = Depends(get_session)
) -> ImportJob | None:
    return await _latest(db, context.workspace_id)


@router.post("/preview")
async def preview(context: CurrentAdmin, db: AsyncSession = Depends(get_session)) -> Preview:
    return await _scan(db, context.workspace_id)


@router.post("/start", response_model=BulkRead)
async def start(
    payload: Start, context: CurrentAdmin, db: AsyncSession = Depends(get_session)
) -> ImportJob:
    connection = await _connection(db, context.workspace_id)
    if connection.version != payload.expected_version:
        raise HTTPException(409, "version_conflict")
    previous = await _latest(db, context.workspace_id, lock=True)
    if previous:
        if previous.status == ImportStatus.running:
            raise HTTPException(409, "dadata_in_progress")
        # A fresh run supersedes a paused snapshot. Older runs cannot be resumed.
        await db.execute(sa.delete(DaDataBulkItem).where(DaDataBulkItem.job_id == previous.id))
    job = ImportJob(
        workspace_id=context.workspace_id,
        provider="dadata",
        entity_type="companies",
        status=ImportStatus.running,
        dry_run=False,
        cursor={"actor_id": str(context.user_id), "connection_version": connection.version},
        started_at=datetime.now(UTC),
    )
    db.add(job)
    await db.flush()
    stats = await _scan(db, context.workspace_id, job_id=job.id)
    job.counts = dict(
        stats.model_dump(), processed=0, updated=0, not_found=0, ambiguous=0, unchanged=0, changed=0
    )
    if not stats.eligible:
        job.status = ImportStatus.succeeded
        job.completed_at = datetime.now(UTC)
    return await _save_action(db, job, context.user_id, "started")


@router.post("/stop", response_model=BulkRead)
async def stop(
    payload: Action, context: CurrentAdmin, db: AsyncSession = Depends(get_session)
) -> ImportJob:
    job = await _latest(db, context.workspace_id, lock=True)
    if job is None or job.id != payload.job_id or job.status != ImportStatus.running:
        raise HTTPException(409, "dadata_job_changed")
    job.status = ImportStatus.paused
    job.version += 1
    return await _save_action(db, job, context.user_id, "paused")


@router.post("/resume", response_model=BulkRead)
async def resume(
    payload: Action, context: CurrentAdmin, db: AsyncSession = Depends(get_session)
) -> ImportJob:
    connection = await _connection(db, context.workspace_id)
    job = await _latest(db, context.workspace_id, lock=True)
    if (
        job is None
        or job.id != payload.job_id
        or job.status not in {ImportStatus.failed, ImportStatus.paused}
    ):
        raise HTTPException(409, "dadata_job_changed")
    job.status = ImportStatus.running
    job.cursor = {"actor_id": str(context.user_id), "connection_version": connection.version}
    job.version += 1
    job.last_error = None
    job.completed_at = None
    return await _save_action(db, job, context.user_id, "resumed")


def _fill(
    db: AsyncSession, company: Company, parties: list[DaDataParty], actor_id: uuid.UUID
) -> str:
    if not parties:
        return "not_found"
    fields = company.custom_fields
    # Never infer a branch or an individual entrepreneur's registration from ordering.
    matches = [
        party
        for party in parties
        if party.inn == company.inn
        and all(
            _blank(fields.get(key)) or str(fields[key]).strip() == getattr(party, key)
            for key in ("kpp", "ogrn")
        )
    ]
    if len(matches) != 1:
        return "ambiguous"
    party = matches[0]
    values = party.model_dump()
    values["registration_status"] = party.status
    additions = {
        key: values[key]
        for key in _required(party.inn)
        if _blank(fields.get(key)) and not _blank(values[key])
    }
    if not additions:
        return "unchanged"
    merged: dict[str, Any] = {**fields, **additions}
    provenance = fields.get("dadata_fields", [])
    if isinstance(provenance, list) and all(isinstance(k, str) for k in provenance):
        merged["dadata_fields"] = list(dict.fromkeys([*provenance, *additions]))
    company.custom_fields = merged
    company.version += 1
    record_domain_event(
        db,
        workspace_id=company.workspace_id,
        event_type="company.updated",
        entity_type="company",
        entity_id=company.id,
        actor_id=actor_id,
        payload={"fields": ["custom_fields"], "source": "dadata", "added": sorted(additions)},
    )
    return "updated"


async def _authorized(db: AsyncSession, job: ImportJob) -> None:
    if not await db.scalar(
        sa.select(Membership.id)
        .join(User, User.id == Membership.user_id)
        .where(
            Membership.workspace_id == job.workspace_id,
            Membership.user_id == uuid.UUID(job.cursor["actor_id"]),
            Membership.role.in_((Role.owner, Role.admin)),
            User.is_active.is_(True),
        )
    ):
        raise HTTPException(403, "dadata_access_revoked")


async def _company(
    db: AsyncSession, job: ImportJob, item: DaDataBulkItem, *, lock: bool = False
) -> Company | None:
    query = sa.select(Company).where(
        Company.workspace_id == job.workspace_id,
        Company.id == item.company_id,
        Company.version == item.company_version,
        Company.deleted_at.is_(None),
    )
    company = await db.scalar(query.with_for_update() if lock else query)
    if not company or not company.inn:
        return None
    duplicate = await db.scalar(
        sa.select(Company.id)
        .where(
            Company.workspace_id == job.workspace_id,
            Company.inn == company.inn,
            Company.deleted_at.is_(None),
            Company.id != item.company_id,
        )
        .limit(1)
    )
    return None if duplicate else company


async def _running_job(
    db: AsyncSession, claim: ClaimedJob, *, lock: bool = False
) -> ImportJob | None:
    query = sa.select(ImportJob).where(
        ImportJob.workspace_id == claim.workspace_id,
        ImportJob.id == uuid.UUID(claim.payload["job_id"]),
        ImportJob.provider == "dadata",
        ImportJob.status == ImportStatus.running,
        ImportJob.version == claim.payload["version"],
    )
    return await db.scalar(query.with_for_update() if lock else query)


async def _process_one(
    claim: ClaimedJob, cipher: SecretCipher, client: httpx.AsyncClient
) -> bool:
    async with SessionLocal() as db:
        job = await _running_job(db, claim)
        if job is None:
            return False
        await _authorized(db, job)
        item = await db.scalar(
            sa.select(DaDataBulkItem)
            .where(DaDataBulkItem.job_id == job.id)
            .order_by(DaDataBulkItem.company_id)
            .limit(1)
        )
        if not item:
            raise RuntimeError("missing DaData work item")
        company = await _company(db, job, item)
        inn = company.inn if company else None
        version = job.cursor["connection_version"]
        api_key = await get_api_key(db, job.workspace_id, cipher, version=version)

    # No open database transaction while waiting on the provider.
    parties = await lookup_parties(client, api_key, inn) if inn else []
    async with SessionLocal.begin() as db:
        job = await _running_job(db, claim, lock=True)
        if job is None:
            return False
        await _authorized(db, job)
        if version != await db.scalar(
            sa.select(DaDataConnection.version).where(
                DaDataConnection.workspace_id == job.workspace_id
            )
        ):
            raise HTTPException(409, "version_conflict")
        current = await db.get(DaDataBulkItem, (job.id, item.company_id))
        if current is None:
            return False  # A reclaimed worker has already consumed this entry.
        company = await _company(db, job, current, lock=True)
        outcome = "changed"
        if company and inn and company.inn == inn:
            outcome = _fill(db, company, parties, uuid.UUID(job.cursor["actor_id"]))
        await db.delete(current)
        counts = dict(job.counts)
        counts[outcome] += 1
        counts["processed"] += 1
        job.counts = counts
        if counts["processed"] == counts["eligible"]:
            job.status = ImportStatus.succeeded
            job.completed_at = datetime.now(UTC)
            job.version += 1
            return False
    return True


def make_dadata_handler(cipher: SecretCipher, client: httpx.AsyncClient) -> JobHandler:
    async def handle(claim: ClaimedJob) -> None:
        # Rotate the queue job before the supervisor's 30s timeout. Every consumed
        # entry commits independently, so quota errors and restarts keep progress.
        deadline = asyncio.get_running_loop().time() + 12
        error = None
        try:
            async with asyncio.timeout(24):
                for _ in range(BATCH_SIZE):
                    if not await _process_one(claim, cipher, client):
                        return
                    if asyncio.get_running_loop().time() >= deadline:
                        break
                    await asyncio.sleep(0.1)
        except HTTPException as exc:
            error = str(exc.detail)
        except TimeoutError:
            error = "dadata_unavailable"
        except Exception:
            # Do not pass database exceptions or provider payloads to queue logs.
            error = "dadata_job_failed"

        async with SessionLocal.begin() as db:
            job = await _running_job(db, claim, lock=True)
            if job is None:
                return
            job.version += 1
            if error:
                job.status = ImportStatus.failed
                job.last_error = error
                job.completed_at = datetime.now(UTC)
            else:
                _enqueue(db, job)

    return handle
