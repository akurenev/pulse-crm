"""DaData company lookup and workspace credentials."""

from __future__ import annotations

import uuid
from typing import Any

import httpx
from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.models import DaDataConnection
from app.integrations.secrets import SecretCipher, SecretCipherError

FIND_PARTY_URL = "https://suggestions.dadata.ru/suggestions/api/4_1/rs/findById/party"
COMMON_FIELDS = ("full_name", "ogrn", "legal_address", "okved", "registration_status")
COMPANY_FIELDS = (*COMMON_FIELDS, "kpp")


def marked_details(fields: dict[str, Any]) -> dict[str, Any]:
    """Only known registry fields may be carried over or cleared with the INN."""
    marked = fields.get("dadata_fields")
    if not isinstance(marked, list):
        return {}
    return {
        key: fields[key]
        for key in marked
        if isinstance(key, str) and key in COMPANY_FIELDS and key in fields
    }


class DaDataParty(BaseModel):
    inn: str
    name: str
    full_name: str | None = None
    kpp: str | None = None
    ogrn: str | None = None
    legal_address: str | None = None
    okved: str | None = None
    status: str | None = None
    branch_type: str | None = None


def key_aad(workspace_id: uuid.UUID) -> bytes:
    return f"dadata:{workspace_id}:api-key".encode()


async def get_api_key(
    db: AsyncSession, workspace_id: uuid.UUID, cipher: SecretCipher, *, version: int | None = None
) -> str:
    connection = await db.get(DaDataConnection, workspace_id)
    if connection is None or connection.encrypted_api_key is None:
        raise HTTPException(409, "dadata_not_configured")
    if version is not None and connection.version != version:
        raise HTTPException(409, "version_conflict")
    try:
        return cipher.decrypt(
            connection.encrypted_api_key, associated_data=key_aad(workspace_id)
        ).decode()
    except SecretCipherError:
        raise HTTPException(503, "dadata_unavailable") from None


def _text(record: Any, key: str) -> str | None:
    value = record.get(key) if isinstance(record, dict) else None
    if not isinstance(value, str) or "\x00" in value:
        return None
    return value.strip() or None


def _party(item: Any, inn: str) -> DaDataParty | None:
    data = item.get("data") if isinstance(item, dict) else None
    if not isinstance(data, dict) or data.get("inn") != inn:
        return None
    names = data.get("name")
    full_name = _text(names, "full_with_opf")
    name = _text(names, "short_with_opf") or _text(item, "value") or full_name
    if not name:
        return None
    address = data.get("address")
    original = address.get("data") if isinstance(address, dict) else None
    return DaDataParty(
        inn=inn,
        name=name[:240],
        full_name=full_name,
        kpp=_text(data, "kpp") if len(inn) == 10 else None,
        ogrn=_text(data, "ogrn"),
        legal_address=(
            _text(original, "source")
            or _text(address, "unrestricted_value")
            or _text(address, "value")
        ),
        okved=_text(data, "okved"),
        status=_text(data.get("state"), "status"),
        branch_type=_text(data, "branch_type"),
    )


async def lookup_parties(client: httpx.AsyncClient, api_key: str, inn: str) -> list[DaDataParty]:
    """Only expose the fields used by Pulse. Provider errors can echo the API key."""
    try:
        response = await client.post(
            FIND_PARTY_URL,
            headers={"Authorization": f"Token {api_key}", "Accept": "application/json"},
            json={"query": inn, "count": 300},
            follow_redirects=False,
            timeout=6.0,
        )
        if response.status_code in {401, 403}:
            # A 403 may also mean unconfirmed email or exhausted daily quota.
            raise HTTPException(422, "dadata_invalid_key")
        if response.status_code == 429:
            raise HTTPException(429, "dadata_limit")
        if response.status_code != 200:
            raise HTTPException(502, "dadata_unavailable")
        body = response.json()
    except (httpx.HTTPError, ValueError):
        raise HTTPException(502, "dadata_unavailable") from None
    if not isinstance(body, dict) or not isinstance(body.get("suggestions"), list):
        raise HTTPException(502, "dadata_unavailable")
    return [party for item in body["suggestions"] if (party := _party(item, inn)) is not None]
