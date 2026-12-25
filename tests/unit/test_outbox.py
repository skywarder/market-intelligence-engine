"""Unit tests for the LeadGen outbox: payload builders, signature, backoff, emit, settings."""

from __future__ import annotations

import datetime
import hashlib
import hmac
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from pydantic import ValidationError

from mie.db.models import Draft, Group, Message
from mie.listener.__main__ import _session_status
from mie.outbox import events
from mie.outbox.emit import emit
from mie.settings import Settings
from mie.tasks.outbox import _alert_rejected, backoff_delay, build_body, sign

_NOW = datetime.datetime(2026, 12, 24, 10, 0, tzinfo=datetime.UTC)


def _group() -> Group:
    return Group(id=1, telegram_chat_id=-1001234567890, title=None)


def _message() -> Message:
    return Message(id=7, group_id=1, telegram_message_id=42, user_id=None, text="Вопрос")


def _draft() -> Draft:
    return Draft(id=3, message_id=7, generated_text="Ответ", confidence_score=0.8)


class TestPayloadBuilders:
    def test_message_scored(self) -> None:
        payload = events.message_scored(
            _message(),
            _group(),
            relevance_score=0.9,
            category="pricing",
            is_question=True,
            thread_context=["раньше"],
        )
        assert payload == {
            "message_id": 7,
            "group": {"telegram_chat_id": -1001234567890, "title": "", "username": None},
            "telegram_message_id": 42,
            "message_url": "https://t.me/c/1234567890/42",
            "author": {"user_id": None, "username": None},
            "text": "Вопрос",
            "thread_context": ["раньше"],
            "relevance_score": 0.9,
            "category": "pricing",
            "is_question": True,
            "language": "ru",
        }

    def test_draft_created(self) -> None:
        assert events.draft_created(_draft(), model="m") == {
            "draft_id": 3,
            "message_id": 7,
            "generated_text": "Ответ",
            "confidence_score": 0.8,
            "risk_flag": None,
            "model": "m",
            "prompt_version": None,
        }

    def test_draft_decided(self) -> None:
        assert events.draft_decided(_draft(), approval_action="ignore", decided_at=_NOW) == {
            "draft_id": 3,
            "message_id": 7,
            "approval_action": "ignore",
            "edited_text": None,
            "decided_at": "2026-12-24T10:00:00+00:00",
        }

    def test_draft_published(self) -> None:
        payload = events.draft_published(
            _draft(), published_text="t", published_at=_NOW, reply_message_url=None
        )
        assert payload == {
            "draft_id": 3,
            "message_id": 7,
            "published_text": "t",
            "published_at": "2026-12-24T10:00:00+00:00",
            "reply_message_url": None,
        }

    def test_draft_failed(self) -> None:
        assert events.draft_failed(_draft(), error="boom") == {
            "draft_id": 3,
            "message_id": 7,
            "error": "boom",
        }

    def test_listener_health(self) -> None:
        assert events.listener_health("ok", None) == {
            "session_status": "ok",
            "last_message_at": None,
        }
        assert events.listener_health("error", _NOW)["last_message_at"] == _NOW.isoformat()

    @pytest.mark.parametrize("chat_id", [-4001, 12345])
    def test_message_url_only_for_supergroups(self, chat_id: int) -> None:
        assert events.message_url(chat_id, 1) is None

    def test_event_ids_are_deterministic(self) -> None:
        assert events.message_scored_event_id(1) == events.message_scored_event_id(1)
        assert events.message_scored_event_id(1) != events.message_scored_event_id(2)
        assert events.draft_failed_event_id(1, "a") == events.draft_failed_event_id(1, "a")


class TestSignature:
    def test_matches_independent_hmac(self) -> None:
        # Vector of LeadGen tests/unit/test_mie.py::test_signature_valid
        body = b'{"a": 1}'
        expected = hmac.new(b"s3cret", b"1800000000." + body, hashlib.sha256).hexdigest()
        assert sign("s3cret", "1800000000", body) == f"sha256={expected}"

    def test_body_is_compact_utf8_envelope(self) -> None:
        event = SimpleNamespace(
            event_id=events.message_scored_event_id(1),
            event_type="draft.failed",
            occurred_at=_NOW,
            payload={"error": "ошибка"},
        )
        body = build_body(event)  # type: ignore[arg-type]
        assert "ошибка".encode() in body
        assert b": " not in body
        envelope = json.loads(body)
        assert envelope["schema_version"] == 1
        assert envelope["occurred_at"] == "2026-12-24T10:00:00+00:00"


class TestBackoff:
    def test_monotonic_and_capped(self) -> None:
        delays = [backoff_delay(n).total_seconds() for n in range(30)]
        assert delays[0] == 15
        assert delays == sorted(delays)
        assert delays[-1] == 3600
        assert backoff_delay(10_000).total_seconds() == 3600


class TestEmit:
    async def test_noop_when_url_empty(self) -> None:
        session = AsyncMock()
        await emit(session, events.DRAFT_FAILED, {})
        session.execute.assert_not_awaited()

    async def test_enqueues_when_url_set(self) -> None:
        session = AsyncMock()
        with patch(
            "mie.outbox.emit.get_settings",
            return_value=SimpleNamespace(leadgen_events_url="https://leadgen.test"),
        ):
            await emit(session, events.DRAFT_FAILED, {})
        session.execute.assert_awaited_once()


class TestSettingsValidator:
    def _build(self, **kwargs: str) -> Settings:
        return Settings(
            _env_file=None,  # type: ignore[call-arg]
            telegram_api_id=1,
            telegram_api_hash="h",
            bot_token="t",
            owner_telegram_id=1,
            database_url="postgresql+asyncpg://x",
            **kwargs,  # type: ignore[arg-type]
        )

    def test_url_without_secret_fails(self) -> None:
        with pytest.raises(ValidationError, match="LEADGEN_EVENTS_SECRET"):
            self._build(leadgen_events_url="https://leadgen.test", leadgen_events_secret="")

    def test_url_with_secret_ok(self) -> None:
        s = self._build(leadgen_events_url="https://leadgen.test", leadgen_events_secret="x")
        assert s.leadgen_events_max_attempts == 20


class TestSessionStatus:
    def _listener(self, *, connected: bool = True, authorized: bool = True) -> MagicMock:
        listener = MagicMock()
        listener.client.is_connected.return_value = connected
        listener.client.is_user_authorized = AsyncMock(return_value=authorized)
        listener.flood_wait_until = None
        return listener

    async def test_statuses(self) -> None:
        assert await _session_status(self._listener()) == "ok"
        assert await _session_status(self._listener(authorized=False)) == "unauthorized"
        assert await _session_status(self._listener(connected=False)) == "error"
        flooded = self._listener()
        flooded.flood_wait_until = datetime.datetime.now(datetime.UTC) + datetime.timedelta(60)
        assert await _session_status(flooded) == "flood_wait"


class TestAlertThrottle:
    async def _alert(self, redis: AsyncMock) -> AsyncMock:
        bot = AsyncMock()
        settings = SimpleNamespace(redis_url="redis://x", bot_token="t", owner_telegram_id=1)
        with (
            patch("mie.tasks.outbox.aioredis.from_url", return_value=redis),
            patch("mie.tasks.outbox.Bot", return_value=bot),
        ):
            await _alert_rejected(settings, ["draft.failed x: HTTP 401"])  # type: ignore[arg-type]
        return bot

    async def test_sends_when_slot_free(self) -> None:
        redis = AsyncMock()
        redis.set.return_value = True

        bot = await self._alert(redis)

        redis.set.assert_awaited_once_with("mie:leadgen_alert", "1", nx=True, ex=3600)
        assert "LEADGEN_EVENTS_SECRET" in bot.send_message.call_args[0][1]

    async def test_skips_when_key_exists(self) -> None:
        redis = AsyncMock()
        redis.set.return_value = None

        bot = await self._alert(redis)

        bot.send_message.assert_not_awaited()
