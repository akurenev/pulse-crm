"""Encrypted Android device bindings. The owning session is the authorization boundary."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from typing import Any, cast

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.integrations.models import AndroidPushSubscription as Device
from app.integrations.secrets import SecretCipher
from app.models import Membership, Session, User


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _aad(session: Session, digest: str) -> bytes:
    return f"android:{session.workspace_id}:{session.user_id}:{session.id}:{digest}".encode()


def active_devices(workspace_id: uuid.UUID, user_id: uuid.UUID, now: datetime) -> sa.Select[Any]:
    # SQLAlchemy 2.0 and 2.1 use different generics for multi-entity selects.
    return cast(
        sa.Select[Any],
        sa.select(Device, Session)
        .join(Session, Session.id == Device.session_id)
        .join(User, User.id == Session.user_id)
        .join(
            Membership,
            sa.and_(
                Membership.workspace_id == Session.workspace_id,
                Membership.user_id == Session.user_id,
            ),
        )
        .where(
            User.is_active.is_(True),
            Session.workspace_id == workspace_id,
            Session.user_id == user_id,
            Session.revoked_at.is_(None),
            Session.expires_at > now,
        ),
    )


async def register_android_device(
    db: AsyncSession,
    session: Session,
    cipher: SecretCipher,
    *,
    token: str,
    binding: str,
    limit: int,
) -> None:
    # Serialize device replacement and the per-user cap like browser registration.
    await db.scalar(sa.select(User.id).where(User.id == session.user_id).with_for_update())
    now = datetime.now(UTC)
    current = await db.scalar(
        sa.select(Session.id)
        .where(
            Session.id == session.id,
            Session.user_id == session.user_id,
            Session.workspace_id == session.workspace_id,
            Session.revoked_at.is_(None),
            Session.expires_at > now,
        )
        .with_for_update()
    )
    if current is None:
        raise ValueError("session expired")
    digest = _digest(token)
    binding_hash = _digest(binding)
    encrypted = cipher.encrypt(
        json.dumps({"token": token, "binding": binding}), associated_data=_aad(session, digest)
    )
    # A new FCM token replaces the old one for this login. A reused token can
    # belong to only one login across all tenants, even after a user switch.
    await db.execute(
        sa.delete(Device).where(Device.session_id == current, Device.token_hash != digest)
    )
    values = dict(
        session_id=current,
        binding_hash=binding_hash,
        encrypted_subscription=encrypted,
        encryption_key_id=cipher.key_id,
        updated_at=now,
    )
    insert = pg_insert if db.get_bind().dialect.name == "postgresql" else sqlite_insert
    statement = insert(Device).values(token_hash=digest, **values)
    await db.execute(
        statement.on_conflict_do_update(
            index_elements=[Device.token_hash],
            set_={
                **values,
                # Preserve consent only on an unchanged, still-active registration.
                "show_mail_subject": sa.and_(
                    Device.session_id == current,
                    Device.binding_hash == binding_hash,
                    Device.show_mail_subject,
                ),
            },
        )
    )
    stale = (
        sa.select(Session.id)
        .join(Device, Device.session_id == Session.id)
        .where(
            Session.workspace_id == session.workspace_id,
            Session.user_id == session.user_id,
            Session.id != current,
        )
        .order_by(
            Session.revoked_at.is_(None).desc(),
            (Session.expires_at > now).desc(),
            Device.updated_at.desc(),
            Session.id.desc(),
        )
        .offset(limit - 1)
    )
    await db.execute(sa.delete(Device).where(Device.session_id.in_(stale)))


async def remove_android_device(
    db: AsyncSession,
    session: Session,
    binding: str | None = None,
) -> None:
    delete = sa.delete(Device).where(Device.session_id == session.id)
    if binding is not None:
        delete = delete.where(Device.binding_hash == _digest(binding))
    await db.execute(delete)


def decrypt_device(device: Device, session: Session, cipher: SecretCipher) -> tuple[str, str]:
    payload = json.loads(
        cipher.decrypt(
            device.encrypted_subscription, associated_data=_aad(session, device.token_hash)
        )
    )
    token, binding = payload["token"], payload["binding"]
    if (
        not isinstance(token, str)
        or not isinstance(binding, str)
        or _digest(token) != device.token_hash
        or _digest(binding) != device.binding_hash
    ):
        raise ValueError("invalid Android registration")
    return token, binding
