"""Shared text snippets for MAX. Using one never sends a message."""

from typing import Any
from uuid import UUID

import sqlalchemy as sa
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import get_session
from app.integrations.inbound import _insert_for
from app.integrations.topic_api import topic_item, topic_query
from app.integrations.topic_models import ConversationTopic, MaxQuickReplies
from app.models import Role
from app.security import CurrentAdmin, CurrentUser
from app.services.events import record_audit_event

router = APIRouter(prefix="/max/quick-replies", tags=["max-dialogs"])

# No writes on first read. Once customized, even an empty library overrides the defaults.
DEFAULT_REPLIES = [
    {"title": "Приветствие", "body": "Здравствуйте! Чем могу помочь?"},
    {"title": "Номер заказа", "body": "Подскажите, пожалуйста, номер заказа. Проверю его статус."},
    {"title": "Заявка принята", "body": "Заявку приняли в работу. О результатах напишем здесь."},
    {
        "title": "Уточнить ошибку",
        "body": "Пришлите, пожалуйста, текст ошибки или снимок экрана без личных данных.",
    },
]


class Reply(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    title: str = Field(min_length=1, max_length=80)
    body: str = Field(min_length=1, max_length=3900)

    @field_validator("title", "body")
    @classmethod
    def valid_text(cls, value: str) -> str:
        if "\x00" in value:
            raise ValueError("Недопустимый символ в тексте")
        return value


class LibraryUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=0, le=2_147_483_646)
    items: list[Reply] = Field(max_length=100)

    @field_validator("items")
    @classmethod
    def unique_titles(cls, items: list[Reply]) -> list[Reply]:
        if len({item.title.casefold() for item in items}) != len(items):
            raise ValueError("Названия быстрых ответов должны различаться")
        return items


@router.get("")
async def library(
    context: CurrentUser,
    topic_id: UUID | None = None,
    db: AsyncSession = Depends(get_session),
) -> dict[str, Any]:
    can_manage = context.role in (Role.owner, Role.admin)
    if not can_manage:
        if not topic_id:
            raise HTTPException(403, "Выберите диалог")
        stmt = topic_query(context).where(
            ConversationTopic.id == topic_id, ConversationTopic.kind.in_(("sale", "support"))
        )
        row = (await db.execute(stmt)).one_or_none()
        if not row or not topic_item(row, context)["can_reply"]:
            raise HTTPException(404, "Диалог недоступен для ответа")
    saved = await db.get(MaxQuickReplies, context.workspace_id)
    return {
        "version": saved.version if saved else 0,
        "items": saved.items if saved else DEFAULT_REPLIES,
        "can_manage": can_manage,
    }


@router.put("")
async def save_library(
    payload: LibraryUpdate, context: CurrentAdmin, db: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    ws = context.workspace_id
    expected = payload.expected_version
    items = [item.model_dump() for item in payload.items]
    if expected == 0:
        stmt = (
            _insert_for(db, MaxQuickReplies)
            .values(workspace_id=ws, items=items, version=1)
            .on_conflict_do_nothing(index_elements=["workspace_id"])
        )
    else:
        stmt = (
            sa.update(MaxQuickReplies)
            .where(MaxQuickReplies.workspace_id == ws, MaxQuickReplies.version == expected)
            .values(items=items, version=expected + 1)
        )
    version = await db.scalar(stmt.returning(MaxQuickReplies.version))
    if version is None:
        raise HTTPException(409, "Быстрые ответы изменились. Обновите список и повторите правку.")
    record_audit_event(
        db,
        workspace_id=ws,
        actor_id=context.user_id,
        event_type="max.quick_replies.saved",
        entity_type="max_quick_replies",
        entity_id=ws,
        payload={"version": version, "count": len(items)},
    )
    await db.commit()
    return {"version": version, "items": items, "can_manage": True}
