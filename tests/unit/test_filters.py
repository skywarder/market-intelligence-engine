import datetime
import time
from unittest.mock import AsyncMock, MagicMock

from mie.processing.filters import AntiSpamFilter, KeywordFilter

# ============================================================
# KeywordFilter Tests
# ============================================================


class TestKeywordFilter:
    def _make_filter(self, keywords: list[str] | None = None) -> KeywordFilter:
        repo = MagicMock()
        repo.get_active = AsyncMock(return_value=keywords or [])
        return KeywordFilter(repo)

    async def test_matches_single_keyword(self) -> None:
        kf = self._make_filter(["реклам"])
        await kf.ensure_loaded()
        assert kf.matches("Как настроить рекламу на маркетплейсе?") is True

    async def test_no_match(self) -> None:
        kf = self._make_filter(["реклам"])
        await kf.ensure_loaded()
        assert kf.matches("Привет всем!") is False

    async def test_case_insensitive(self) -> None:
        kf = self._make_filter(["маркетплейс"])
        await kf.ensure_loaded()
        assert kf.matches("Продаю на МАРКЕТПЛЕЙСЕ") is True

    async def test_multi_word_phrase(self) -> None:
        kf = self._make_filter(["карточка товара"])
        await kf.ensure_loaded()
        assert kf.matches("Как улучшить карточка товара?") is True

    async def test_empty_keywords(self) -> None:
        kf = self._make_filter([])
        await kf.ensure_loaded()
        assert kf.matches("Любой текст") is False

    async def test_empty_text(self) -> None:
        kf = self._make_filter(["маркетплейс"])
        await kf.ensure_loaded()
        assert kf.matches("") is False

    async def test_ensure_loaded_refreshes_stale_cache(self) -> None:
        repo = MagicMock()
        repo.get_active = AsyncMock(side_effect=[["первый"], ["второй"]])
        kf = KeywordFilter(repo)

        await kf.ensure_loaded()
        assert kf.matches("первый") is True
        assert repo.get_active.call_count == 1

        # Force staleness
        kf._last_refresh = time.monotonic() - 61
        await kf.ensure_loaded()
        assert repo.get_active.call_count == 2
        assert kf.matches("второй") is True

    async def test_ensure_loaded_skips_fresh_cache(self) -> None:
        repo = MagicMock()
        repo.get_active = AsyncMock(return_value=["kw"])
        kf = KeywordFilter(repo)

        await kf.ensure_loaded()
        await kf.ensure_loaded()
        assert repo.get_active.call_count == 1


# ============================================================
# AntiSpamFilter Tests
# ============================================================


class TestAntiSpamFilter:
    def _make_message(
        self,
        text: str = "Достаточно длинный текст для проверки",
        user_id: int | None = 12345,
        created_at: datetime.datetime | None = None,
        group_id: int = 1,
        telegram_message_id: int = 100,
    ) -> MagicMock:
        msg = MagicMock()
        msg.id = 1
        msg.text = text
        msg.user_id = user_id
        msg.group_id = group_id
        msg.telegram_message_id = telegram_message_id
        msg.created_at = created_at or datetime.datetime.now(datetime.UTC).replace(tzinfo=None)
        return msg

    def _make_group(self, daily_publish_limit: int = 5) -> MagicMock:
        group = MagicMock()
        group.id = 1
        group.daily_publish_limit = daily_publish_limit
        return group

    def _make_settings(self) -> MagicMock:
        s = MagicMock()
        s.default_min_message_length = 20
        s.default_max_message_age_hours = 2
        s.default_max_thread_replies = 10
        return s

    def _make_filter(
        self,
        replies_count: int = 0,
        is_blacklisted: bool = False,
        published_today: int = 0,
        config_overrides: dict[str, object] | None = None,
    ) -> AntiSpamFilter:
        message_repo = MagicMock()
        message_repo.get_replies_count = AsyncMock(return_value=replies_count)
        blacklist_repo = MagicMock()
        blacklist_repo.is_blocked = AsyncMock(return_value=is_blacklisted)
        draft_repo = MagicMock()
        draft_repo.count_published_today = AsyncMock(return_value=published_today)
        config_repo = MagicMock()

        overrides = config_overrides or {}

        async def mock_get(key: str, default: object = None) -> object:
            return overrides.get(key, default)

        config_repo.get = AsyncMock(side_effect=mock_get)
        return AntiSpamFilter(
            message_repo, blacklist_repo, draft_repo, config_repo, self._make_settings()
        )

    async def test_blocks_short_message(self) -> None:
        f = self._make_filter()
        msg = self._make_message(text="Кратко")
        assert await f.is_blocked(msg, self._make_group()) is True

    async def test_blocks_old_message(self) -> None:
        old_time = datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=3)
        f = self._make_filter()
        msg = self._make_message(created_at=old_time.replace(tzinfo=None))
        assert await f.is_blocked(msg, self._make_group()) is True

    async def test_blocks_many_replies(self) -> None:
        f = self._make_filter(replies_count=15)
        msg = self._make_message()
        assert await f.is_blocked(msg, self._make_group()) is True

    async def test_blocks_blacklisted_user(self) -> None:
        f = self._make_filter(is_blacklisted=True)
        msg = self._make_message()
        assert await f.is_blocked(msg, self._make_group()) is True

    async def test_blocks_daily_limit(self) -> None:
        f = self._make_filter(published_today=5)
        msg = self._make_message()
        assert await f.is_blocked(msg, self._make_group(daily_publish_limit=5)) is True

    async def test_passes_valid_message(self) -> None:
        f = self._make_filter()
        msg = self._make_message()
        assert await f.is_blocked(msg, self._make_group()) is False

    async def test_uses_config_overrides(self) -> None:
        f = self._make_filter(config_overrides={"min_message_length": 5})
        msg = self._make_message(text="Коротко")
        assert await f.is_blocked(msg, self._make_group()) is False

    async def test_skips_blacklist_check_when_user_id_none(self) -> None:
        f = self._make_filter(is_blacklisted=True)
        msg = self._make_message(user_id=None)
        # Even though is_blacklisted=True, check is skipped when user_id is None
        assert await f.is_blocked(msg, self._make_group()) is False
