from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ============================================================
# Helpers
# ============================================================

OWNER_ID = 999
REDIS_URL = "redis://localhost:6379/0"


def _fake_settings(**overrides: Any) -> SimpleNamespace:
    defaults = {
        "redis_url": REDIS_URL,
        "bot_token": "fake:token",
        "owner_telegram_id": OWNER_ID,
        "leadgen_events_url": "",
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


@asynccontextmanager
async def _fake_session_ctx(
    session: AsyncMock | None = None,
) -> AsyncIterator[AsyncMock]:
    yield session or AsyncMock()


def _make_draft(
    draft_id: int = 1,
    status: str = "pending",
) -> SimpleNamespace:
    return SimpleNamespace(id=draft_id, status=status)


# ============================================================
# TestProcessMessageTask
# ============================================================


class TestProcessMessageTask:
    @pytest.mark.asyncio
    async def test_happy_path(self) -> None:
        with patch(
            "mie.processing.pipeline.process_message",
            new_callable=AsyncMock,
        ) as mock_pipeline:
            from mie.tasks.processing import _process_message

            await _process_message(42)
            mock_pipeline.assert_awaited_once_with(42)

    @pytest.mark.asyncio
    async def test_process_message_wraps_async(self) -> None:
        """process_message task calls run_async(_process_message(...))."""
        with patch("mie.tasks.processing.run_async") as mock_run:
            from mie.tasks.processing import process_message

            process_message.run(42)  # type: ignore[union-attr]
            mock_run.assert_called_once()

    @pytest.mark.asyncio
    async def test_retry_on_exception(self) -> None:
        with patch(
            "mie.tasks.processing.run_async",
            side_effect=RuntimeError("boom"),
        ):
            from mie.tasks.processing import process_message

            with pytest.raises(RuntimeError, match="boom"):
                process_message.run(42)  # type: ignore[union-attr]


# ============================================================
# TestPublishDraftTask
# ============================================================


class TestPublishDraftTask:
    @pytest.mark.asyncio
    async def test_publish_draft_calls_redis(self) -> None:
        mock_redis = AsyncMock()
        with (
            patch(
                "mie.settings.get_settings",
                return_value=_fake_settings(),
            ),
            patch("redis.asyncio.from_url", return_value=mock_redis),
        ):
            from mie.tasks.publishing import _publish_draft

            await _publish_draft(42)
            mock_redis.publish.assert_awaited_once_with("mie:publish", "42")
            mock_redis.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_publish_draft_retry_on_exception(self) -> None:
        with patch(
            "mie.tasks.publishing.asyncio.run",
            side_effect=RuntimeError("boom"),
        ):
            from mie.tasks.publishing import publish_draft

            with pytest.raises(RuntimeError, match="boom"):
                publish_draft.run(42)  # type: ignore[union-attr]


# ============================================================
# TestEditTimeoutTask
# ============================================================


class TestEditTimeoutTask:
    @pytest.mark.asyncio
    async def test_draft_still_editing_reverts(self) -> None:
        draft = _make_draft(draft_id=5, status="editing")
        mock_repo = AsyncMock()
        mock_repo.get = AsyncMock(return_value=draft)
        mock_repo.update_status = AsyncMock()

        mock_bot = AsyncMock()
        mock_bot.session = AsyncMock()

        with (
            patch(
                "mie.db.engine.get_session",
                return_value=_fake_session_ctx(AsyncMock()),
            ),
            patch(
                "mie.settings.get_settings",
                return_value=_fake_settings(),
            ),
            patch("aiogram.Bot", return_value=mock_bot),
            patch(
                "mie.db.repositories.drafts.DraftRepository",
                return_value=mock_repo,
            ),
        ):
            from mie.tasks.publishing import _edit_timeout

            await _edit_timeout(5)

            mock_repo.update_status.assert_awaited_once_with(5, "pending")
            mock_bot.send_message.assert_awaited_once()
            mock_bot.session.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_draft_no_longer_editing_noop(self) -> None:
        draft = _make_draft(draft_id=5, status="queued")
        mock_repo = AsyncMock()
        mock_repo.get = AsyncMock(return_value=draft)
        mock_repo.update_status = AsyncMock()

        with (
            patch(
                "mie.db.engine.get_session",
                return_value=_fake_session_ctx(AsyncMock()),
            ),
            patch(
                "mie.db.repositories.drafts.DraftRepository",
                return_value=mock_repo,
            ),
        ):
            from mie.tasks.publishing import _edit_timeout

            await _edit_timeout(5)
            mock_repo.update_status.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_draft_not_found_noop(self) -> None:
        mock_repo = AsyncMock()
        mock_repo.get = AsyncMock(return_value=None)
        mock_repo.update_status = AsyncMock()

        with (
            patch(
                "mie.db.engine.get_session",
                return_value=_fake_session_ctx(AsyncMock()),
            ),
            patch(
                "mie.db.repositories.drafts.DraftRepository",
                return_value=mock_repo,
            ),
        ):
            from mie.tasks.publishing import _edit_timeout

            await _edit_timeout(99)
            mock_repo.update_status.assert_not_awaited()


# ============================================================
# TestAnalyzeChannelTask
# ============================================================


class TestAnalyzeChannelTask:
    @pytest.mark.asyncio
    async def test_analyze_channel_delegates(self) -> None:
        with patch(
            "mie.analyzer.orchestrator.analyze_channel",
            new_callable=AsyncMock,
        ) as mock_orch:
            from mie.tasks.analysis import _analyze_channel

            await _analyze_channel(10, skip_backfill=True)
            mock_orch.assert_awaited_once_with(10, skip_backfill=True)

    @pytest.mark.asyncio
    async def test_reanalyze_all_dispatches_per_group(self) -> None:
        groups = [
            SimpleNamespace(id=1),
            SimpleNamespace(id=2),
            SimpleNamespace(id=3),
        ]
        mock_repo = AsyncMock()
        mock_repo.get_active = AsyncMock(return_value=groups)

        with (
            patch(
                "mie.db.engine.get_session",
                return_value=_fake_session_ctx(AsyncMock()),
            ),
            patch(
                "mie.db.repositories.groups.GroupRepository",
                return_value=mock_repo,
            ),
            patch("mie.tasks.analysis.analyze_channel") as mock_task,
        ):
            from mie.tasks.analysis import _reanalyze_all

            await _reanalyze_all()

            assert mock_task.apply_async.call_count == 3
            calls = mock_task.apply_async.call_args_list
            assert calls[0].kwargs["countdown"] == 0
            assert calls[1].kwargs["countdown"] == 120
            assert calls[2].kwargs["countdown"] == 240


# ============================================================
# TestPeriodicTasks
# ============================================================


class TestPeriodicTasks:
    @pytest.mark.asyncio
    async def test_report_dlq_size_empty_no_notification(self) -> None:
        mock_redis = AsyncMock()
        mock_redis.llen = AsyncMock(return_value=0)

        with (
            patch(
                "mie.settings.get_settings",
                return_value=_fake_settings(),
            ),
            patch("redis.asyncio.from_url", return_value=mock_redis),
        ):
            from mie.tasks.periodic import _report_dlq_size

            await _report_dlq_size()
            mock_redis.close.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_report_dlq_size_nonempty_sends(self) -> None:
        mock_redis = AsyncMock()
        mock_redis.llen = AsyncMock(return_value=3)

        mock_bot = AsyncMock()
        mock_bot.session = AsyncMock()

        with (
            patch(
                "mie.settings.get_settings",
                return_value=_fake_settings(),
            ),
            patch("redis.asyncio.from_url", return_value=mock_redis),
            patch("aiogram.Bot", return_value=mock_bot),
        ):
            from mie.tasks.periodic import _report_dlq_size

            await _report_dlq_size()

            mock_bot.send_message.assert_awaited_once()
            call_args = mock_bot.send_message.call_args
            positional = call_args[0]
            msg_text = call_args[1].get(
                "text",
                positional[1] if len(positional) > 1 else "",
            )
            assert "3" in str(msg_text)

    async def test_report_includes_dead_leadgen_events(self) -> None:
        mock_redis = AsyncMock()
        mock_redis.llen = AsyncMock(return_value=0)
        mock_bot = AsyncMock()
        settings = _fake_settings(leadgen_events_url="https://leadgen.test")

        with (
            patch("mie.settings.get_settings", return_value=settings),
            patch("redis.asyncio.from_url", return_value=mock_redis),
            patch("aiogram.Bot", return_value=mock_bot),
            patch("mie.tasks.periodic._count_dead_events", AsyncMock(return_value=2)),
        ):
            from mie.tasks.periodic import _report_dlq_size

            await _report_dlq_size()

        assert "2 LeadGen event(s) are dead" in mock_bot.send_message.call_args[0][1]

    @pytest.mark.asyncio
    async def test_daily_stats_summary_sends_formatted(self) -> None:
        mock_repo = AsyncMock()
        mock_repo.get_active = AsyncMock(return_value=[SimpleNamespace(id=1)])

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one = MagicMock(return_value=10)
        mock_session.execute = AsyncMock(return_value=mock_result)

        mock_bot = AsyncMock()
        mock_bot.session = AsyncMock()

        with (
            patch(
                "mie.db.engine.get_session",
                return_value=_fake_session_ctx(mock_session),
            ),
            patch(
                "mie.db.repositories.groups.GroupRepository",
                return_value=mock_repo,
            ),
            patch(
                "mie.settings.get_settings",
                return_value=_fake_settings(),
            ),
            patch("aiogram.Bot", return_value=mock_bot),
        ):
            from mie.tasks.periodic import _daily_stats_summary

            await _daily_stats_summary()

            mock_bot.send_message.assert_awaited_once()
            call_args = mock_bot.send_message.call_args
            positional = call_args[0]
            text = positional[1] if len(positional) > 1 else call_args[1].get("text", "")
            assert "Daily summary" in str(text)
            assert "Active groups: 1" in str(text)


# ============================================================
# TestBeatSchedule
# ============================================================


class TestBeatSchedule:
    def test_beat_schedule_has_expected_entries(self) -> None:
        from mie.tasks import celery_app

        schedule = celery_app.conf.beat_schedule
        assert "weekly-reanalysis" in schedule
        assert "daily-dlq-report" in schedule
        assert "daily-stats-summary" in schedule
        assert schedule["deliver-outbound-events"]["schedule"] == 15.0

    def test_weekly_reanalysis_targets_correct_task(self) -> None:
        from mie.tasks import celery_app

        entry = celery_app.conf.beat_schedule["weekly-reanalysis"]
        assert entry["task"] == "mie.tasks.analysis.reanalyze_all_channels"


# ============================================================
# TestHealthEndpoint
# ============================================================


class TestHealthEndpoint:
    def test_all_checks_pass(self) -> None:
        from fastapi.testclient import TestClient

        from mie.api.app import create_app

        app = create_app()

        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.get = AsyncMock(return_value=b"1")
        mock_redis.close = AsyncMock()

        mock_session = AsyncMock()
        mock_session.execute = AsyncMock()

        mock_inspect = MagicMock()
        mock_inspect.ping = MagicMock(return_value={"worker1": {"ok": "pong"}})

        with (
            patch(
                "mie.api.routes.get_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "mie.api.routes.get_session",
                return_value=_fake_session_ctx(mock_session),
            ),
            patch("redis.asyncio.from_url", return_value=mock_redis),
            patch(
                "mie.tasks.celery_app",
            ) as mock_celery,
        ):
            mock_celery.control.inspect.return_value = mock_inspect

            client = TestClient(app)
            resp = client.get("/health")

        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "healthy"
        assert "database" in body["checks"]
        assert "redis" in body["checks"]
        assert "listener" in body["checks"]
        assert "celery_worker" in body["checks"]

    def test_db_fails_returns_503(self) -> None:
        from fastapi.testclient import TestClient

        from mie.api.app import create_app

        app = create_app()

        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock()
        mock_redis.get = AsyncMock(return_value=b"1")
        mock_redis.close = AsyncMock()

        mock_inspect = MagicMock()
        mock_inspect.ping = MagicMock(return_value={"worker1": {"ok": "pong"}})

        @asynccontextmanager
        async def _failing_session() -> AsyncIterator[AsyncMock]:
            raise ConnectionError("db down")
            yield AsyncMock()  # type: ignore[misc]

        with (
            patch(
                "mie.api.routes.get_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "mie.api.routes.get_session",
                return_value=_failing_session(),
            ),
            patch("redis.asyncio.from_url", return_value=mock_redis),
            patch(
                "mie.tasks.celery_app",
            ) as mock_celery,
        ):
            mock_celery.control.inspect.return_value = mock_inspect

            client = TestClient(app)
            resp = client.get("/health")

        assert resp.status_code == 503
        body = resp.json()
        assert body["status"] == "degraded"
        assert body["checks"]["database"] == "error"

    def test_health_check_keys_present(self) -> None:
        from fastapi.testclient import TestClient

        from mie.api.app import create_app

        app = create_app()

        mock_redis = AsyncMock()
        mock_redis.ping = AsyncMock(side_effect=ConnectionError)
        mock_redis.get = AsyncMock(side_effect=ConnectionError)
        mock_redis.close = AsyncMock()

        @asynccontextmanager
        async def _failing_session() -> AsyncIterator[AsyncMock]:
            raise ConnectionError("db down")
            yield AsyncMock()  # type: ignore[misc]

        with (
            patch(
                "mie.api.routes.get_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "mie.api.routes.get_session",
                return_value=_failing_session(),
            ),
            patch("redis.asyncio.from_url", return_value=mock_redis),
            patch("mie.tasks.celery_app") as mock_celery,
        ):
            mock_celery.control.inspect.return_value.ping.return_value = None

            client = TestClient(app)
            resp = client.get("/health")

        body = resp.json()
        assert "status" in body
        assert "checks" in body
        for key in ("database", "redis", "listener", "celery_worker"):
            assert key in body["checks"]


# ============================================================
# TestMetricsEndpoint
# ============================================================


class TestMetricsEndpoint:
    def test_returns_expected_keys(self) -> None:
        from fastapi.testclient import TestClient

        from mie.api.app import create_app

        app = create_app()

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one = MagicMock(return_value=5)
        mock_session.execute = AsyncMock(return_value=mock_result)

        mock_group_repo = AsyncMock()
        mock_group_repo.get_active = AsyncMock(return_value=[SimpleNamespace(id=1)])
        mock_draft_repo = AsyncMock()
        mock_draft_repo.get_pending = AsyncMock(return_value=[])
        mock_draft_repo.get_queued = AsyncMock(return_value=[])

        with (
            patch(
                "mie.api.routes.get_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "mie.api.routes.get_session",
                return_value=_fake_session_ctx(mock_session),
            ),
            patch(
                "mie.api.routes.GroupRepository",
                return_value=mock_group_repo,
            ),
            patch(
                "mie.api.routes.DraftRepository",
                return_value=mock_draft_repo,
            ),
        ):
            client = TestClient(app)
            resp = client.get("/metrics")

        assert resp.status_code == 200
        body = resp.json()
        expected_keys = {
            "messages_processed_today",
            "drafts_generated_today",
            "published_today",
            "filtered_today",
            "pending_drafts",
            "queue_size",
            "active_groups",
            "llm_usage",
        }
        assert expected_keys == set(body.keys())

    def test_values_are_integers(self) -> None:
        from fastapi.testclient import TestClient

        from mie.api.app import create_app

        app = create_app()

        mock_session = AsyncMock()
        mock_result = MagicMock()
        mock_result.scalar_one = MagicMock(return_value=3)
        mock_session.execute = AsyncMock(return_value=mock_result)

        mock_group_repo = AsyncMock()
        mock_group_repo.get_active = AsyncMock(
            return_value=[SimpleNamespace(id=1), SimpleNamespace(id=2)]
        )
        mock_draft_repo = AsyncMock()
        mock_draft_repo.get_pending = AsyncMock(return_value=[SimpleNamespace(id=10)])
        mock_draft_repo.get_queued = AsyncMock(return_value=[])

        with (
            patch(
                "mie.api.routes.get_settings",
                return_value=_fake_settings(),
            ),
            patch(
                "mie.api.routes.get_session",
                return_value=_fake_session_ctx(mock_session),
            ),
            patch(
                "mie.api.routes.GroupRepository",
                return_value=mock_group_repo,
            ),
            patch(
                "mie.api.routes.DraftRepository",
                return_value=mock_draft_repo,
            ),
        ):
            client = TestClient(app)
            resp = client.get("/metrics")

        body = resp.json()
        for key, val in body.items():
            if key == "llm_usage":
                assert isinstance(val, dict)
            else:
                assert isinstance(val, int)


# ============================================================
# TestApprovalEditTimeout
# ============================================================


class TestApprovalEditTimeout:
    def test_edit_timeout_and_cancel_timeout_removed(self) -> None:
        from mie.bot.handlers import approval

        assert not hasattr(approval, "_edit_timeout")
        assert not hasattr(approval, "_cancel_timeout")

    @pytest.mark.asyncio
    async def test_on_edit_dispatches_celery_task(self) -> None:
        draft = _make_draft(draft_id=7, status="pending")
        mock_repo = AsyncMock()
        mock_repo.get = AsyncMock(return_value=draft)
        mock_repo.set_approval = AsyncMock()

        callback = AsyncMock()
        callback.data = "edit:7"
        callback.message = AsyncMock()
        callback.message.text = "Some draft"
        callback.message.__class__ = type("FakeMessage", (), {})

        state = AsyncMock()

        with (
            patch(
                "mie.bot.handlers.approval.get_session",
                return_value=_fake_session_ctx(AsyncMock()),
            ),
            patch(
                "mie.bot.handlers.approval.DraftRepository",
                return_value=mock_repo,
            ),
            patch(
                "mie.tasks.publishing.edit_timeout",
            ) as mock_celery_task,
        ):
            from mie.bot.handlers.approval import on_edit

            await on_edit(callback, state)

            mock_celery_task.apply_async.assert_called_once_with(args=[7], countdown=30 * 60)
            state.set_state.assert_awaited_once()


# ============================================================
# TestHeartbeat
# ============================================================


class TestHeartbeat:
    @pytest.mark.asyncio
    async def test_heartbeat_sets_redis_key(self) -> None:
        mock_redis = AsyncMock()
        call_count = 0

        async def fake_sleep(seconds: float) -> None:
            nonlocal call_count
            call_count += 1
            if call_count >= 1:
                raise asyncio.CancelledError()

        with (
            patch("redis.asyncio.from_url", return_value=mock_redis),
            patch(
                "mie.listener.__main__.asyncio.sleep",
                side_effect=fake_sleep,
            ),
        ):
            from mie.listener.__main__ import _heartbeat_loop

            await _heartbeat_loop(REDIS_URL)

        mock_redis.set.assert_awaited_once_with("mie:listener_heartbeat", "1", ex=120)
        mock_redis.close.assert_awaited_once()


# ============================================================
# TestDLQHandler
# ============================================================


class TestDLQHandler:
    def test_dlq_push_on_final_failure(self) -> None:
        mock_redis = MagicMock()

        sender = MagicMock()
        sender.name = "mie.tasks.processing.process_message"
        sender.max_retries = 3
        sender.request.retries = 3

        with patch("redis.from_url", return_value=mock_redis):
            from mie.tasks import on_task_failure

            on_task_failure(
                sender=sender,
                task_id="abc-123",
                exception=RuntimeError("boom"),
                args=[42],
                kwargs={},
                traceback=None,
                einfo=None,
            )

            mock_redis.rpush.assert_called_once()
            pushed = json.loads(mock_redis.rpush.call_args[0][1])
            assert pushed["task"] == ("mie.tasks.processing.process_message")
            assert pushed["task_id"] == "abc-123"
            assert pushed["error"] == "boom"
