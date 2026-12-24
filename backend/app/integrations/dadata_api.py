"""Manage the workspace DaData key and preview company details without saving."""

from __future__ import annotations

import uuid

import httpx
import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field, SecretStr, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.private import PrivateValidationRoute
from app.db import get_session
from app.integrations.dadata import DaDataParty, get_api_key, key_aad, lookup_parties
from app.integrations.models import DaDataConnection
from app.integrations.secrets import SecretCipher
from app.models import Company
from app.schemas import VersionedUpdate
from app.security import AuthContext, CurrentAdmin, CurrentMutationUser, CurrentUser
from app.services.access import ensure_company_access, forbid_employee
from app.services.events import record_domain_event

router = APIRouter(tags=["dadata-integration"], route_class=PrivateValidationRoute)


class ConnectionRead(BaseModel):
    configured: bool
    version: int


class ConnectionWrite(BaseModel):
    expected_version: int = Field(ge=0)
    api_key: SecretStr = Field(min_length=1, max_length=256)


class LookupRequest(BaseModel):
    inn: str = Field(pattern=r"^(?:[0-9]{10}|[0-9]{12})$")
    company_id: uuid.UUID | None = None

    @field_validator("inn", mode="before")
    @classmethod
    def normalize_inn(cls, value: object) -> object:
        return "".join(value.split()).replace("-", "") if isinstance(value, str) else value


class LookupResult(BaseModel):
    suggestions: list[DaDataParty]
    duplicate: bool


def _cipher(request: Request) -> SecretCipher:
    cipher = getattr(request.app.state, "integration_secret_cipher", None)
    if not isinstance(cipher, SecretCipher):
        raise HTTPException(503, "dadata_unavailable")
    return cipher


def _client(request: Request) -> httpx.AsyncClient:
    client = getattr(request.app.state, "dadata_http_client", None)
    if not isinstance(client, httpx.AsyncClient):
        raise HTTPException(503, "dadata_unavailable")
    return client


@router.get("/integrations/dadata")
async def connection_status(
    context: CurrentUser, db: AsyncSession = Depends(get_session)
) -> ConnectionRead:
    forbid_employee(context)
    connection = await db.get(DaDataConnection, context.workspace_id)
    if connection is None:
        return ConnectionRead(configured=False, version=0)
    return ConnectionRead(
        configured=connection.encrypted_api_key is not None, version=connection.version
    )


async def _store_connection(
    db: AsyncSession,
    context: AuthContext,
    expected_version: int,
    *,
    encrypted_key: bytes | None,
    key_id: str | None,
) -> ConnectionRead:
    workspace_id = context.workspace_id
    version = expected_version + 1
    if expected_version == 0:
        db.add(
            DaDataConnection(
                workspace_id=workspace_id,
                encrypted_api_key=encrypted_key,
                credentials_key_id=key_id,
                version=version,
            )
        )
        try:
            await db.flush()
        except IntegrityError:
            await db.rollback()
            raise HTTPException(409, "version_conflict") from None
    else:
        updated = await db.scalar(
            sa.update(DaDataConnection)
            .where(
                DaDataConnection.workspace_id == workspace_id,
                DaDataConnection.version == expected_version,
            )
            .values(encrypted_api_key=encrypted_key, credentials_key_id=key_id, version=version)
            .returning(DaDataConnection.version)
        )
        if updated is None:
            raise HTTPException(409, "version_conflict")
    configured = encrypted_key is not None
    record_domain_event(
        db,
        workspace_id=workspace_id,
        event_type="dadata.connected" if configured else "dadata.disconnected",
        entity_type="dadata_connection",
        entity_id=workspace_id,
        actor_id=context.user_id,
    )
    await db.commit()
    return ConnectionRead(configured=configured, version=version)


@router.post("/admin/integrations/dadata")
async def save_connection(
    payload: ConnectionWrite,
    request: Request,
    context: CurrentAdmin,
    db: AsyncSession = Depends(get_session),
) -> ConnectionRead:
    cipher = _cipher(request)
    api_key = payload.api_key.get_secret_value().strip()
    if not api_key or not all("!" <= char <= "~" for char in api_key):
        raise HTTPException(422, "dadata_invalid_key")
    # Verify access without sending any customer data or holding a database lock.
    await lookup_parties(_client(request), api_key, "0000000000")
    return await _store_connection(
        db,
        context,
        payload.expected_version,
        encrypted_key=cipher.encrypt(api_key, associated_data=key_aad(context.workspace_id)),
        key_id=cipher.key_id,
    )


@router.post("/admin/integrations/dadata/disconnect")
async def disconnect(
    payload: VersionedUpdate, context: CurrentAdmin, db: AsyncSession = Depends(get_session)
) -> ConnectionRead:
    return await _store_connection(
        db, context, payload.expected_version, encrypted_key=None, key_id=None
    )


@router.post("/integrations/dadata/lookup")
async def lookup(
    payload: LookupRequest,
    request: Request,
    context: CurrentMutationUser,
    db: AsyncSession = Depends(get_session),
) -> LookupResult:
    forbid_employee(context)
    api_key = await get_api_key(db, context.workspace_id, _cipher(request))
    matching = sa.select(Company.id).where(
        Company.workspace_id == context.workspace_id,
        Company.inn == payload.inn,
        Company.deleted_at.is_(None),
    )
    if payload.company_id is not None:
        await ensure_company_access(db, context, payload.company_id)
        matching = matching.where(Company.id != payload.company_id)
    duplicate = await db.scalar(sa.select(matching.exists()))
    await db.commit()  # Release the database connection before waiting for DaData.
    suggestions = await lookup_parties(_client(request), api_key, payload.inn)
    return LookupResult(suggestions=suggestions, duplicate=bool(duplicate))
