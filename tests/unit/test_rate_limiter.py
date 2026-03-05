from __future__ import annotations

import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

from mie.publisher.rate_limiter import RateLimiter

# ============================================================
# Helpers
# ============================================================


def _make_settings(**overrides: object) -> MagicMock:
    s = MagicMock()
    s.default_quiet_hours_start = 23
    s.default_quiet_hours_end = 7
    s.default_daily_publish_limit = 5
    s.default_min_publish_interval_minutes = 10
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def _mock_session_ctx(session: AsyncMock) -> MagicMock:
    """Return a context-manager mock suitable for patching get_session."""
    ctx = MagicMock()
    ctx.__aenter__ = AsyncMock(return_value=session)
    ctx.__aexit__ = AsyncMock(return_value=False)
    return ctx


# ============================================================
# _in_quiet_hours (static, no DB)
# ============================================================


class TestInQuietHours:
    """Tests for the pure static helper."""

    def test_overnight_range_start_boundary(self) -> None:
        assert RateLimiter._in_quiet_hours(23, 23, 7) is True

    def test_overnight_range_middle(self) -> None:
        assert RateLimiter._in_quiet_hours(3, 23, 7) is True

    def test_overnight_range_outside(self) -> None:
        assert RateLimiter._in_quiet_hours(12, 23, 7) is False

    def test_overnight_range_end_boundary(self) -> None:
        # end=7 means hour=7 is NOT quiet (range is [start, end))
        assert RateLimiter._in_quiet_hours(7, 23, 7) is False

    def test_daytime_range_inside(self) -> None:
        assert RateLimiter._in_quiet_hours(3, 2, 6) is True

    def test_daytime_range_outside(self) -> None:
        assert RateLimiter._in_quiet_hours(10, 2, 6) is False

    def test_same_start_end(self) -> None:
        # start == end → empty range → never quiet
        assert RateLimiter._in_quiet_hours(5, 5, 5) is False


# ============================================================
# Quiet hours integration (mocked DB + patched datetime)
# ============================================================

_MODULE = "mie.publisher.rate_limiter"


class TestQuietHours:
    async def test_blocked_during_quiet_hours(self) -> None:
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        config_repo.get = AsyncMock(
            side_effect=lambda key, default: {
                "timezone": "Europe/Moscow",
                "quiet_hours_start": 23,
                "quiet_hours_end": 7,
            }.get(key, default)
        )

        # Simulate 2:00 AM Moscow time → inside quiet hours
        fake_now = datetime.datetime(2026, 3, 4, 2, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=1)

        assert allowed is False
        assert "quiet hours" in reason  # type: ignore[operator]

    async def test_allowed_outside_quiet_hours(self) -> None:
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        config_repo.get = AsyncMock(
            side_effect=lambda key, default: {
                "timezone": "Europe/Moscow",
                "quiet_hours_start": 23,
                "quiet_hours_end": 7,
                "min_publish_interval_minutes": 10,
            }.get(key, default)
        )

        group = SimpleNamespace(daily_publish_limit=5)
        group_repo = MagicMock()
        group_repo.get = AsyncMock(return_value=group)

        draft_repo = MagicMock()
        draft_repo.count_published_today = AsyncMock(return_value=0)
        draft_repo.get_last_published_time = AsyncMock(return_value=None)

        fake_now = datetime.datetime(2026, 3, 4, 12, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.GroupRepository", return_value=group_repo),
            patch(f"{_MODULE}.DraftRepository", return_value=draft_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=1)

        assert allowed is True
        assert reason is None

    async def test_config_override_quiet_hours(self) -> None:
        """Config can override default quiet hours to a daytime range."""
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        config_repo.get = AsyncMock(
            side_effect=lambda key, default: {
                "timezone": "Europe/Moscow",
                "quiet_hours_start": 10,
                "quiet_hours_end": 14,
            }.get(key, default)
        )

        fake_now = datetime.datetime(2026, 3, 4, 11, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=1)

        assert allowed is False
        assert "quiet hours" in reason  # type: ignore[operator]

    async def test_timezone_override(self) -> None:
        """Config timezone changes which wall-clock hour is used."""
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        # Use UTC timezone; 2 AM UTC is not in quiet hours with default 23→7 *UTC*
        # but 2 AM UTC = 5 AM Moscow → still in quiet hours for Moscow.
        # Here we set timezone to UTC so 12:00 UTC is noon → outside quiet hours.
        config_repo.get = AsyncMock(
            side_effect=lambda key, default: {
                "timezone": "UTC",
                "quiet_hours_start": 23,
                "quiet_hours_end": 7,
                "min_publish_interval_minutes": 10,
            }.get(key, default)
        )

        group_repo = MagicMock()
        group_repo.get = AsyncMock(return_value=SimpleNamespace(daily_publish_limit=5))

        draft_repo = MagicMock()
        draft_repo.count_published_today = AsyncMock(return_value=0)
        draft_repo.get_last_published_time = AsyncMock(return_value=None)

        fake_now = datetime.datetime(2026, 3, 4, 12, 0, 0, tzinfo=ZoneInfo("UTC"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.GroupRepository", return_value=group_repo),
            patch(f"{_MODULE}.DraftRepository", return_value=draft_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=1)

        assert allowed is True
        assert reason is None


# ============================================================
# Daily limit
# ============================================================


def _setup_past_quiet_hours(
    config_repo: MagicMock,
    *,
    min_interval: int = 10,
) -> None:
    """Configure config_repo to return values that pass quiet hours check."""
    config_repo.get = AsyncMock(
        side_effect=lambda key, default: {
            "timezone": "Europe/Moscow",
            "quiet_hours_start": 23,
            "quiet_hours_end": 7,
            "min_publish_interval_minutes": min_interval,
        }.get(key, default)
    )


class TestDailyLimit:
    async def test_under_limit_allowed(self) -> None:
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        _setup_past_quiet_hours(config_repo)

        group_repo = MagicMock()
        group_repo.get = AsyncMock(return_value=SimpleNamespace(daily_publish_limit=5))

        draft_repo = MagicMock()
        draft_repo.count_published_today = AsyncMock(return_value=3)
        draft_repo.get_last_published_time = AsyncMock(return_value=None)

        fake_now = datetime.datetime(2026, 3, 4, 12, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.GroupRepository", return_value=group_repo),
            patch(f"{_MODULE}.DraftRepository", return_value=draft_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=1)

        assert allowed is True
        assert reason is None

    async def test_at_limit_blocked(self) -> None:
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        _setup_past_quiet_hours(config_repo)

        group_repo = MagicMock()
        group_repo.get = AsyncMock(return_value=SimpleNamespace(daily_publish_limit=5))

        draft_repo = MagicMock()
        draft_repo.count_published_today = AsyncMock(return_value=5)

        fake_now = datetime.datetime(2026, 3, 4, 12, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.GroupRepository", return_value=group_repo),
            patch(f"{_MODULE}.DraftRepository", return_value=draft_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=1)

        assert allowed is False
        assert "daily limit" in reason  # type: ignore[operator]

    async def test_group_specific_limit(self) -> None:
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        _setup_past_quiet_hours(config_repo)

        group_repo = MagicMock()
        group_repo.get = AsyncMock(return_value=SimpleNamespace(daily_publish_limit=2))

        draft_repo = MagicMock()
        draft_repo.count_published_today = AsyncMock(return_value=2)

        fake_now = datetime.datetime(2026, 3, 4, 12, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.GroupRepository", return_value=group_repo),
            patch(f"{_MODULE}.DraftRepository", return_value=draft_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=1)

        assert allowed is False
        assert "2/2" in reason  # type: ignore[operator]

    async def test_group_not_found_uses_default(self) -> None:
        settings = _make_settings(default_daily_publish_limit=3)
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        _setup_past_quiet_hours(config_repo)

        group_repo = MagicMock()
        group_repo.get = AsyncMock(return_value=None)

        draft_repo = MagicMock()
        draft_repo.count_published_today = AsyncMock(return_value=3)

        fake_now = datetime.datetime(2026, 3, 4, 12, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.GroupRepository", return_value=group_repo),
            patch(f"{_MODULE}.DraftRepository", return_value=draft_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=999)

        assert allowed is False
        assert "3/3" in reason  # type: ignore[operator]


# ============================================================
# Global interval
# ============================================================


class TestGlobalInterval:
    async def _run_interval_test(
        self,
        last_published: datetime.datetime | None,
        now_utc: datetime.datetime,
        min_interval: int = 10,
    ) -> tuple[bool, str | None]:
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        _setup_past_quiet_hours(config_repo, min_interval=min_interval)

        group_repo = MagicMock()
        group_repo.get = AsyncMock(return_value=SimpleNamespace(daily_publish_limit=5))

        draft_repo = MagicMock()
        draft_repo.count_published_today = AsyncMock(return_value=0)
        draft_repo.get_last_published_time = AsyncMock(return_value=last_published)

        fake_now_local = datetime.datetime(2026, 3, 4, 12, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.GroupRepository", return_value=group_repo),
            patch(f"{_MODULE}.DraftRepository", return_value=draft_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.side_effect = lambda tz: (
                fake_now_local if tz != datetime.UTC else now_utc
            )
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            return await rl.can_publish(group_id=1)

    async def test_no_previous_pub_allowed(self) -> None:
        now_utc = datetime.datetime(2026, 3, 4, 9, 0, 0, tzinfo=datetime.UTC)
        allowed, reason = await self._run_interval_test(None, now_utc)
        assert allowed is True
        assert reason is None

    async def test_old_enough_allowed(self) -> None:
        now_utc = datetime.datetime(2026, 3, 4, 9, 30, 0, tzinfo=datetime.UTC)
        last = datetime.datetime(2026, 3, 4, 9, 10, 0, tzinfo=datetime.UTC)
        allowed, reason = await self._run_interval_test(last, now_utc)
        assert allowed is True
        assert reason is None

    async def test_too_recent_blocked(self) -> None:
        now_utc = datetime.datetime(2026, 3, 4, 9, 5, 0, tzinfo=datetime.UTC)
        last = datetime.datetime(2026, 3, 4, 9, 0, 0, tzinfo=datetime.UTC)
        allowed, reason = await self._run_interval_test(last, now_utc)
        assert allowed is False
        assert "wait" in reason  # type: ignore[operator]
        assert "5m 00s" in reason  # type: ignore[operator]

    async def test_exactly_at_interval_allowed(self) -> None:
        now_utc = datetime.datetime(2026, 3, 4, 9, 10, 0, tzinfo=datetime.UTC)
        last = datetime.datetime(2026, 3, 4, 9, 0, 0, tzinfo=datetime.UTC)
        allowed, reason = await self._run_interval_test(last, now_utc)
        assert allowed is True
        assert reason is None

    async def test_naive_datetime_handled(self) -> None:
        """DB may return naive (UTC) datetime — should still compare correctly."""
        now_utc = datetime.datetime(2026, 3, 4, 9, 5, 0, tzinfo=datetime.UTC)
        # Naive datetime from DB (treated as UTC)
        last = datetime.datetime(2026, 3, 4, 9, 0, 0)
        allowed, reason = await self._run_interval_test(last, now_utc)
        assert allowed is False
        assert "wait" in reason  # type: ignore[operator]

    async def test_config_override_interval(self) -> None:
        now_utc = datetime.datetime(2026, 3, 4, 9, 3, 0, tzinfo=datetime.UTC)
        last = datetime.datetime(2026, 3, 4, 9, 0, 0, tzinfo=datetime.UTC)
        # Override to 2 minutes — 3 min elapsed should pass
        allowed, reason = await self._run_interval_test(last, now_utc, min_interval=2)
        assert allowed is True
        assert reason is None


# ============================================================
# Combined checks (short-circuit order)
# ============================================================


class TestCombined:
    async def test_all_pass(self) -> None:
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        _setup_past_quiet_hours(config_repo)

        group_repo = MagicMock()
        group_repo.get = AsyncMock(return_value=SimpleNamespace(daily_publish_limit=5))

        draft_repo = MagicMock()
        draft_repo.count_published_today = AsyncMock(return_value=0)
        draft_repo.get_last_published_time = AsyncMock(return_value=None)

        fake_now = datetime.datetime(2026, 3, 4, 12, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.GroupRepository", return_value=group_repo),
            patch(f"{_MODULE}.DraftRepository", return_value=draft_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=1)

        assert allowed is True
        assert reason is None

    async def test_quiet_hours_blocks_first(self) -> None:
        """Quiet hours should block before daily limit is even checked."""
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        config_repo.get = AsyncMock(
            side_effect=lambda key, default: {
                "timezone": "Europe/Moscow",
                "quiet_hours_start": 23,
                "quiet_hours_end": 7,
            }.get(key, default)
        )

        group_repo = MagicMock()
        draft_repo = MagicMock()

        fake_now = datetime.datetime(2026, 3, 4, 2, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.GroupRepository", return_value=group_repo),
            patch(f"{_MODULE}.DraftRepository", return_value=draft_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=1)

        assert allowed is False
        assert "quiet hours" in reason  # type: ignore[operator]
        # Group and draft repos should NOT have been called
        group_repo.get.assert_not_called()
        draft_repo.count_published_today.assert_not_called()

    async def test_daily_limit_blocks_before_interval(self) -> None:
        """Daily limit should block before global interval is checked."""
        settings = _make_settings()
        rl = RateLimiter(settings)

        session = AsyncMock()
        config_repo = MagicMock()
        _setup_past_quiet_hours(config_repo)

        group_repo = MagicMock()
        group_repo.get = AsyncMock(return_value=SimpleNamespace(daily_publish_limit=5))

        draft_repo = MagicMock()
        draft_repo.count_published_today = AsyncMock(return_value=5)

        fake_now = datetime.datetime(2026, 3, 4, 12, 0, 0, tzinfo=ZoneInfo("Europe/Moscow"))

        with (
            patch(f"{_MODULE}.get_session", return_value=_mock_session_ctx(session)),
            patch(f"{_MODULE}.ConfigRepository", return_value=config_repo),
            patch(f"{_MODULE}.GroupRepository", return_value=group_repo),
            patch(f"{_MODULE}.DraftRepository", return_value=draft_repo),
            patch(f"{_MODULE}.datetime") as mock_dt,
        ):
            mock_dt.datetime.now.return_value = fake_now
            mock_dt.UTC = datetime.UTC
            mock_dt.timedelta = datetime.timedelta

            allowed, reason = await rl.can_publish(group_id=1)

        assert allowed is False
        assert "daily limit" in reason  # type: ignore[operator]
        # get_last_published_time should NOT have been called
        draft_repo.get_last_published_time.assert_not_called()
