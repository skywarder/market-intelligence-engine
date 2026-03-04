from __future__ import annotations

import datetime
import logging
import time

from mie.db.models import Group, Message
from mie.db.repositories.blacklist import BlacklistRepository
from mie.db.repositories.config import ConfigRepository
from mie.db.repositories.drafts import DraftRepository
from mie.db.repositories.keywords import KeywordRepository
from mie.db.repositories.messages import MessageRepository
from mie.settings import Settings

logger = logging.getLogger(__name__)

_MOSCOW_TZ = datetime.timezone(datetime.timedelta(hours=3))
_CACHE_TTL = 60.0


class KeywordFilter:
    """Matches message text against active keywords from the database."""

    def __init__(self, keyword_repo: KeywordRepository) -> None:
        self._keyword_repo = keyword_repo
        self._keywords: list[str] = []
        self._last_refresh: float = 0.0

    async def ensure_loaded(self) -> None:
        now = time.monotonic()
        if now - self._last_refresh >= _CACHE_TTL:
            self._keywords = await self._keyword_repo.get_active()
            self._last_refresh = now

    def matches(self, text: str) -> bool:
        if not text or not self._keywords:
            return False
        text_lower = text.lower()
        return any(kw in text_lower for kw in self._keywords)


class AntiSpamFilter:
    """Checks multiple anti-spam rules; returns True if message should be blocked."""

    def __init__(
        self,
        message_repo: MessageRepository,
        blacklist_repo: BlacklistRepository,
        draft_repo: DraftRepository,
        config_repo: ConfigRepository,
        settings: Settings,
    ) -> None:
        self._message_repo = message_repo
        self._blacklist_repo = blacklist_repo
        self._draft_repo = draft_repo
        self._config_repo = config_repo
        self._settings = settings

    async def is_blocked(self, message: Message, group: Group) -> bool:
        text = message.text or ""

        # 1. Too short
        min_length = await self._config_repo.get(
            "min_message_length", self._settings.default_min_message_length
        )
        if len(text) < int(min_length):
            logger.debug("Message %d blocked: too short (%d chars)", message.id, len(text))
            return True

        # 2. Too old
        max_age_hours = await self._config_repo.get(
            "max_message_age_hours", self._settings.default_max_message_age_hours
        )
        created_at = message.created_at.replace(tzinfo=datetime.UTC)
        age = datetime.datetime.now(datetime.UTC) - created_at
        if age > datetime.timedelta(hours=int(max_age_hours)):
            logger.debug("Message %d blocked: too old (%s)", message.id, age)
            return True

        # 3. Too many replies
        max_replies = await self._config_repo.get(
            "max_thread_replies", self._settings.default_max_thread_replies
        )
        reply_count = await self._message_repo.get_replies_count(
            message.group_id, message.telegram_message_id
        )
        if reply_count > int(max_replies):
            logger.debug("Message %d blocked: too many replies (%d)", message.id, reply_count)
            return True

        # 4. Blacklisted user
        if message.user_id is not None and await self._blacklist_repo.is_blocked(message.user_id):
            logger.debug("Message %d blocked: user %d blacklisted", message.id, message.user_id)
            return True

        # 5. Daily publish limit
        published_today = await self._draft_repo.count_published_today(group.id, tz=_MOSCOW_TZ)
        if published_today >= group.daily_publish_limit:
            logger.debug(
                "Message %d blocked: daily limit reached (%d/%d)",
                message.id,
                published_today,
                group.daily_publish_limit,
            )
            return True

        return False
