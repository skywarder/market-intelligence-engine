"""Pure payload builders for the MIE -> LeadGen event contract v1.

Field names and nullability mirror the receiver's Pydantic schemas. All values are
JSON-serialisable (datetimes are ISO-8601 strings with a timezone).
"""

from __future__ import annotations

import datetime
import uuid
from typing import Any, Literal

from mie.db.models import Draft, Group, Message

MESSAGE_SCORED = "message.scored"
DRAFT_CREATED = "draft.created"
DRAFT_DECIDED = "draft.decided"
DRAFT_PUBLISHED = "draft.published"
DRAFT_FAILED = "draft.failed"
LISTENER_HEALTH = "listener.health"

SessionStatus = Literal["ok", "unauthorized", "flood_wait", "error"]
ApprovalAction = Literal["publish", "edit", "ignore"]

_LANGUAGE = "ru"  # MIE content is Russian
_SUPERGROUP_PREFIX = "-100"
_NAMESPACE = uuid.uuid5(uuid.NAMESPACE_URL, "market-intelligence-engine/outbound-events")


def message_scored_event_id(message_id: int) -> uuid.UUID:
    """Deterministic, so Celery retries do not produce a second event."""
    return uuid.uuid5(_NAMESPACE, f"{MESSAGE_SCORED}:{message_id}")


def draft_failed_event_id(draft_id: int, error: str) -> uuid.UUID:
    """Deterministic: the queue drainer re-hits the same failure every cycle."""
    return uuid.uuid5(_NAMESPACE, f"{DRAFT_FAILED}:{draft_id}:{error}")


def message_url(chat_id: int, telegram_message_id: int) -> str | None:
    """``t.me/c`` link for supergroups/channels (chat ids ``-100<N>``), else None."""
    raw = str(chat_id)
    if not raw.startswith(_SUPERGROUP_PREFIX):
        return None
    return f"https://t.me/c/{raw.removeprefix(_SUPERGROUP_PREFIX)}/{telegram_message_id}"


def message_scored(
    message: Message,
    group: Group,
    *,
    relevance_score: float,
    category: str,
    is_question: bool,
    thread_context: list[str],
) -> dict[str, Any]:
    return {
        "message_id": message.id,
        "group": {
            "telegram_chat_id": group.telegram_chat_id,
            "title": group.title or "",
            "username": None,
        },
        "telegram_message_id": message.telegram_message_id,
        "message_url": message_url(group.telegram_chat_id, message.telegram_message_id),
        "author": {"user_id": message.user_id, "username": message.username},
        "text": message.text,
        "thread_context": list(thread_context),
        "relevance_score": relevance_score,
        "category": category,
        "is_question": is_question,
        "language": _LANGUAGE,
    }


def draft_created(draft: Draft, *, model: str | None) -> dict[str, Any]:
    return {
        "draft_id": draft.id,
        "message_id": draft.message_id,
        "generated_text": draft.generated_text,
        "confidence_score": draft.confidence_score,
        "risk_flag": draft.risk_flag,
        "model": model,
        "prompt_version": None,  # not tracked in MIE
    }


def draft_decided(
    draft: Draft,
    *,
    approval_action: ApprovalAction,
    decided_at: datetime.datetime,
    edited_text: str | None = None,
) -> dict[str, Any]:
    return {
        "draft_id": draft.id,
        "message_id": draft.message_id,
        "approval_action": approval_action,
        "edited_text": edited_text,
        "decided_at": decided_at.isoformat(),
    }


def draft_published(
    draft: Draft,
    *,
    published_text: str,
    published_at: datetime.datetime,
    reply_message_url: str | None,
) -> dict[str, Any]:
    return {
        "draft_id": draft.id,
        "message_id": draft.message_id,
        "published_text": published_text,
        "published_at": published_at.isoformat(),
        "reply_message_url": reply_message_url,
    }


def draft_failed(draft: Draft, *, error: str) -> dict[str, Any]:
    return {"draft_id": draft.id, "message_id": draft.message_id, "error": error}


def listener_health(
    session_status: SessionStatus, last_message_at: datetime.datetime | None
) -> dict[str, Any]:
    return {
        "session_status": session_status,
        "last_message_at": last_message_at.isoformat() if last_message_at else None,
    }
