"""Integration tests for the LeadGen outbox against a real PostgreSQL."""

from __future__ import annotations

import datetime
import json
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from telethon.errors import ChatWriteForbiddenError, FloodWaitError

from mie.db.models import OutboundEvent
from mie.db.repositories import (
    DraftRepository,
    GroupRepository,
    KeywordRepository,
    MessageRepository,
    OutboundEventRepository,
)
from mie.tasks.outbox import _deliver_outbound_events, sign

_URL = "https://leadgen.test/api/v1/integrations/mie/events"
_SECRET = "s3cret"
_CHAT_ID = -1005001001

SessionCM = Callable[[], object]


@pytest.fixture(autouse=True)
def leadgen_enabled(leadgen_disabled: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "mie.outbox.emit.get_settings", lambda: SimpleNamespace(leadgen_events_url=_URL)
    )


@pytest.fixture
async def engine(postgres_url: str, session: AsyncSession) -> AsyncIterator[AsyncEngine]:
    # Depends on ``session`` so tables are cleaned after the test.
    eng = create_async_engine(postgres_url)
    yield eng
    await eng.dispose()


@pytest.fixture
def get_session(engine: AsyncEngine) -> SessionCM:
    """A replacement for ``mie.db.engine.get_session`` with the same commit semantics."""
    factory = async_sessionmaker(engine, expire_on_commit=False)

    @asynccontextmanager
    async def _get_session() -> AsyncIterator[AsyncSession]:
        async with factory() as s:
            try:
                yield s
                await s.commit()
            except Exception:
                await s.rollback()
                raise

    return _get_session


@pytest.fixture
async def message_id(session: AsyncSession) -> int:
    group = await GroupRepository(session).create(telegram_chat_id=_CHAT_ID, title="G")
    await KeywordRepository(session).add("маркетплейс")
    msg = await MessageRepository(session).create(
        group_id=group.id,
        telegram_message_id=11,
        user_id=99,
        username="seller",
        text="Как увеличить продажи на маркетплейсе? Подскажите стратегию.",
    )
    await session.commit()
    return msg.id


@pytest.fixture
async def draft_id(session: AsyncSession, message_id: int) -> int:
    draft = await DraftRepository(session).create(message_id=message_id, generated_text="Ответ")
    await session.commit()
    return draft.id


async def _events(session: AsyncSession) -> list[OutboundEvent]:
    await session.rollback()
    stmt = sa.select(OutboundEvent).order_by(OutboundEvent.id)
    return list((await session.execute(stmt.execution_options(populate_existing=True))).scalars())


def _pipeline_settings() -> MagicMock:
    s = MagicMock()
    s.default_relevance_threshold = 0.5
    s.default_max_thread_replies = 10
    s.default_max_message_age_hours = 2
    s.default_min_message_length = 20
    s.bot_token = "fake:token"
    s.owner_telegram_id = 1
    s.bedrock_model_id = "gen-model"
    return s


async def _run_pipeline(get_session: SessionCM, message_id: int) -> None:
    llm = AsyncMock()
    llm.invoke_classifier.return_value = json.dumps(
        {"relevance_score": 0.9, "category": "conversion", "is_question": True}
    )
    llm.invoke_generator.return_value = json.dumps(
        {"draft_answer": "Ответ", "confidence_score": 0.85, "risk_flag": None}
    )
    with (
        patch("mie.processing.pipeline.get_settings", return_value=_pipeline_settings()),
        patch("mie.processing.pipeline.BedrockLLM") as llm_cls,
        patch("mie.processing.pipeline.BedrockEmbedder"),
        patch("mie.processing.pipeline.get_session", get_session),
        patch("mie.processing.pipeline._notify_owner", new_callable=AsyncMock, return_value=1),
    ):
        llm_cls.return_value = llm
        llm_cls.parse_json.side_effect = lambda raw, model: model.model_validate_json(raw)

        from mie.processing.pipeline import process_message

        await process_message(message_id)


class TestPipelineEmits:
    async def test_scored_and_created(
        self, session: AsyncSession, get_session: SessionCM, message_id: int
    ) -> None:
        await _run_pipeline(get_session, message_id)

        scored, created = await _events(session)
        assert scored.event_type == "message.scored"
        assert scored.status == "pending"
        assert scored.payload["message_id"] == message_id
        assert scored.payload["message_url"] == "https://t.me/c/5001001/11"
        assert created.event_type == "draft.created"
        assert created.payload["model"] == "gen-model"
        assert created.payload["message_id"] == message_id

    async def test_failure_after_draft_insert_leaves_no_events(
        self, session: AsyncSession, get_session: SessionCM, message_id: int
    ) -> None:
        with (
            patch.object(
                MessageRepository, "update_status", AsyncMock(side_effect=RuntimeError("x"))
            ),
            pytest.raises(RuntimeError),
        ):
            await _run_pipeline(get_session, message_id)

        assert await _events(session) == []
        assert await DraftRepository(session).get_by_message_id(message_id) is None

    async def test_rerun_does_not_duplicate_scored(
        self, session: AsyncSession, get_session: SessionCM, message_id: int
    ) -> None:
        await _run_pipeline(get_session, message_id)
        # The draft is unique per message: remove it so the second run completes
        await session.execute(sa.text("DELETE FROM drafts"))
        await session.commit()
        await _run_pipeline(get_session, message_id)

        types = [e.event_type for e in await _events(session)]
        assert types.count("message.scored") == 1


def _callback(data: str) -> AsyncMock:
    cb = AsyncMock()
    cb.data = data
    return cb


class TestApprovalEmits:
    @pytest.mark.parametrize("action", ["publish", "ignore"])
    async def test_publish_and_ignore(
        self, session: AsyncSession, get_session: SessionCM, draft_id: int, action: str
    ) -> None:
        from mie.bot.handlers.approval import on_ignore, on_publish

        with patch("mie.bot.handlers.approval.get_session", get_session):
            if action == "publish":
                await on_publish(_callback(f"publish:{draft_id}"), AsyncMock())
            else:
                await on_ignore(_callback(f"ignore:{draft_id}"))

        (event,) = await _events(session)
        assert event.event_type == "draft.decided"
        assert event.payload["approval_action"] == action
        assert event.payload["draft_id"] == draft_id

    async def test_edit_emits_only_after_text(
        self, session: AsyncSession, get_session: SessionCM, draft_id: int
    ) -> None:
        from mie.bot.handlers.approval import on_edit, on_edit_text

        state = AsyncMock()
        state.get_data.return_value = {"draft_id": draft_id}
        message = AsyncMock()
        message.text = "Новый текст"

        with (
            patch("mie.bot.handlers.approval.get_session", get_session),
            patch("mie.tasks.publishing.edit_timeout"),
        ):
            await on_edit(_callback(f"edit:{draft_id}"), state)
            assert await _events(session) == []
            await on_edit_text(message, state, AsyncMock())

        (event,) = await _events(session)
        assert event.payload["approval_action"] == "edit"
        assert event.payload["edited_text"] == "Новый текст"


async def _send(get_session: SessionCM, draft_id: int, listener: MagicMock) -> bool:
    settings = MagicMock(default_publish_delay_min=0, default_publish_delay_max=0)
    with patch("mie.listener.publisher.get_session", get_session):
        from mie.listener.publisher import send_draft

        return await send_draft(listener=listener, draft_id=draft_id, settings=settings)


def _listener(result: object = None, error: Exception | None = None) -> MagicMock:
    listener = MagicMock()
    listener.get_chat_id.return_value = _CHAT_ID
    listener.client.send_message = AsyncMock(return_value=result, side_effect=error)
    listener.alert_owner = AsyncMock()
    listener.flood_wait_until = None
    return listener


class TestSendDraftEmits:
    async def test_published(
        self, session: AsyncSession, get_session: SessionCM, draft_id: int
    ) -> None:
        assert await _send(get_session, draft_id, _listener(SimpleNamespace(id=77)))

        (event,) = await _events(session)
        assert event.event_type == "draft.published"
        assert event.payload["reply_message_url"] == "https://t.me/c/5001001/77"
        assert event.payload["published_text"] == "Ответ"

    async def test_outbox_failure_keeps_draft_published(
        self, session: AsyncSession, get_session: SessionCM, draft_id: int
    ) -> None:
        async def broken(self: OutboundEventRepository, *args: object, **kwargs: object) -> None:
            await self.session.execute(sa.text("SELECT * FROM no_such_table"))

        with patch.object(OutboundEventRepository, "enqueue", broken):
            assert await _send(get_session, draft_id, _listener(SimpleNamespace(id=77)))

        assert await _events(session) == []
        draft = await DraftRepository(session).get(draft_id)
        assert draft is not None
        assert draft.status == "published"

    async def test_forbidden_is_emitted_once(
        self, session: AsyncSession, get_session: SessionCM, draft_id: int
    ) -> None:
        listener = _listener(error=ChatWriteForbiddenError(None))
        assert not await _send(get_session, draft_id, listener)
        assert not await _send(get_session, draft_id, listener)

        (event,) = await _events(session)
        assert event.event_type == "draft.failed"
        assert "ChatWriteForbiddenError" in event.payload["error"]

    async def test_failed_outbox_error_does_not_raise(
        self, session: AsyncSession, get_session: SessionCM, draft_id: int
    ) -> None:
        async def broken(self: OutboundEventRepository, *args: object, **kwargs: object) -> None:
            await self.session.execute(sa.text("SELECT * FROM no_such_table"))

        listener = _listener(error=ChatWriteForbiddenError(None))
        with patch.object(OutboundEventRepository, "enqueue", broken):
            assert not await _send(get_session, draft_id, listener)

        assert await _events(session) == []

    async def test_no_chat_id(
        self, session: AsyncSession, get_session: SessionCM, draft_id: int
    ) -> None:
        listener = _listener()
        listener.get_chat_id.return_value = None
        assert not await _send(get_session, draft_id, listener)

        (event,) = await _events(session)
        assert event.event_type == "draft.failed"

    async def test_flood_wait_emits_nothing(
        self, session: AsyncSession, get_session: SessionCM, draft_id: int
    ) -> None:
        listener = _listener(error=FloodWaitError(None, capture=30))
        assert not await _send(get_session, draft_id, listener)

        assert await _events(session) == []
        assert listener.flood_wait_until > datetime.datetime.now(datetime.UTC)


async def _enqueue(session: AsyncSession, **kwargs: object) -> None:
    await OutboundEventRepository(session).enqueue(
        "listener.health",
        {"session_status": "ok", "last_message_at": None},
        datetime.datetime.now(datetime.UTC),
        **kwargs,  # type: ignore[arg-type]
    )
    await session.commit()


async def _deliver(
    get_session: SessionCM,
    handler: Callable[[httpx.Request], httpx.Response],
    max_attempts: int = 20,
) -> AsyncMock:
    settings = SimpleNamespace(
        leadgen_events_url=_URL,
        leadgen_events_secret=_SECRET,
        leadgen_events_batch_size=50,
        leadgen_events_max_attempts=max_attempts,
        bot_token="fake:token",
        owner_telegram_id=1,
        redis_url="redis://unused",
    )
    alert = AsyncMock()
    with (
        patch("mie.tasks.outbox.get_settings", return_value=settings),
        patch("mie.tasks.outbox.get_session", get_session),
        patch("mie.tasks.outbox._alert_rejected", alert),
    ):
        await _deliver_outbound_events(transport=httpx.MockTransport(handler))
    return alert


class TestDelivery:
    async def test_200_marks_sent_with_valid_signature(
        self, session: AsyncSession, get_session: SessionCM
    ) -> None:
        await _enqueue(session)
        requests: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            requests.append(request)
            return httpx.Response(200, json={"status": "processed"})

        await _deliver(get_session, handler)

        (request,) = requests
        timestamp = request.headers["X-MIE-Timestamp"]
        assert request.headers["X-MIE-Signature"] == sign(_SECRET, timestamp, request.content)
        assert request.headers["Content-Type"] == "application/json"
        (event,) = await _events(session)
        assert (event.status, event.attempts) == ("sent", 1)
        assert event.sent_at is not None

    async def test_500_retries_later_then_dies(
        self, session: AsyncSession, get_session: SessionCM
    ) -> None:
        await _enqueue(session)
        before = datetime.datetime.now(datetime.UTC)

        await _deliver(get_session, lambda _: httpx.Response(500), max_attempts=2)
        (event,) = await _events(session)
        assert (event.status, event.attempts) == ("pending", 1)
        assert event.next_attempt_at > before

        await session.execute(sa.update(OutboundEvent).values(next_attempt_at=sa.func.now()))
        await session.commit()
        await _deliver(get_session, lambda _: httpx.Response(500), max_attempts=2)
        (event,) = await _events(session)
        assert (event.status, event.attempts) == ("dead", 2)

    async def test_network_error_retries(
        self, session: AsyncSession, get_session: SessionCM
    ) -> None:
        await _enqueue(session)

        def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.ConnectError("down", request=request)

        await _deliver(get_session, handler)

        (event,) = await _events(session)
        assert event.status == "pending"
        assert event.last_error is not None and "ConnectError" in event.last_error

    async def test_4xx_is_dead_at_once_and_alerts(
        self, session: AsyncSession, get_session: SessionCM
    ) -> None:
        await _enqueue(session)

        alert = await _deliver(get_session, lambda _: httpx.Response(401))

        (event,) = await _events(session)
        assert (event.status, event.attempts) == ("dead", 1)
        alert.assert_awaited_once()

    async def test_transport_error_stops_the_batch(
        self, session: AsyncSession, get_session: SessionCM
    ) -> None:
        await _enqueue(session)
        await _enqueue(session)
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            raise httpx.ReadTimeout("slow", request=request)

        await _deliver(get_session, handler)

        assert calls == 1
        first, second = await _events(session)
        assert (first.status, first.attempts) == ("pending", 1)
        assert (second.status, second.attempts) == ("pending", 0)

    @pytest.mark.parametrize("status", [408, 429, 503])
    async def test_retryable_statuses_continue_the_batch(
        self, session: AsyncSession, get_session: SessionCM, status: int
    ) -> None:
        await _enqueue(session)
        await _enqueue(session)

        alert = await _deliver(get_session, lambda _: httpx.Response(status))

        assert [(e.status, e.attempts) for e in await _events(session)] == [("pending", 1)] * 2
        alert.assert_not_awaited()

    async def test_outcomes_survive_a_crash_mid_run(
        self, session: AsyncSession, get_session: SessionCM
    ) -> None:
        await _enqueue(session)
        await _enqueue(session)
        calls = 0

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("crash")
            return httpx.Response(200)

        with pytest.raises(RuntimeError):
            await _deliver(get_session, handler)

        assert [e.status for e in await _events(session)] == ["sent", "pending"]

    async def test_concurrent_run_skips_the_in_flight_row(
        self, session: AsyncSession, get_session: SessionCM
    ) -> None:
        await _enqueue(session)
        await _enqueue(session)
        claimed_elsewhere: list[int] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            if not claimed_elsewhere:
                async with get_session() as other:  # type: ignore[attr-defined]
                    rows = await OutboundEventRepository(other).claim_due(limit=10)
                    claimed_elsewhere.extend(r.id for r in rows)
            return httpx.Response(200)

        await _deliver(get_session, handler)  # type: ignore[arg-type]

        first, second = await _events(session)
        assert claimed_elsewhere == [second.id]
        assert (first.status, second.status) == ("sent", "sent")

    async def test_old_sent_rows_are_purged(
        self, session: AsyncSession, get_session: SessionCM
    ) -> None:
        await _enqueue(session)
        await session.execute(
            sa.update(OutboundEvent).values(
                status="sent",
                sent_at=datetime.datetime.now(datetime.UTC) - datetime.timedelta(days=8),
            )
        )
        await session.commit()

        await _deliver(get_session, lambda _: httpx.Response(200))

        assert await _events(session) == []


class TestRepository:
    async def test_enqueue_is_idempotent(self, session: AsyncSession) -> None:
        event_id = uuid.uuid4()
        await _enqueue(session, event_id=event_id)
        await _enqueue(session, event_id=event_id)

        assert len(await _events(session)) == 1

    async def test_claim_due_skips_locked_rows(
        self, session: AsyncSession, get_session: SessionCM
    ) -> None:
        await _enqueue(session)
        await _enqueue(session)

        async with get_session() as first, get_session() as second:  # type: ignore[attr-defined]
            locked = await OutboundEventRepository(first).claim_due(limit=1)
            other = await OutboundEventRepository(second).claim_due(limit=10)

            assert len(locked) == 1
            assert [e.id for e in other] != [locked[0].id]
            assert len(other) == 1
