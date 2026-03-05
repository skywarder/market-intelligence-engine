from __future__ import annotations

import datetime
import logging
from zoneinfo import ZoneInfo

from mie.db.engine import get_session
from mie.db.repositories import ConfigRepository, DraftRepository, GroupRepository
from mie.settings import Settings

logger = logging.getLogger(__name__)

_DEFAULT_TIMEZONE = "Europe/Moscow"


class RateLimiter:
    """Real rate limiter with quiet hours, daily limit, and global interval checks."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def can_publish(self, group_id: int) -> tuple[bool, str | None]:
        """Check whether publishing to *group_id* is allowed right now.

        Returns ``(True, None)`` when allowed, or ``(False, reason)`` when blocked.
        Checks are short-circuited: quiet hours → daily limit → global interval.
        """
        async with get_session() as session:
            config_repo = ConfigRepository(session)
            draft_repo = DraftRepository(session)
            group_repo = GroupRepository(session)

            # Resolve timezone
            tz_name: str = await config_repo.get("timezone", _DEFAULT_TIMEZONE)
            tz = ZoneInfo(tz_name)
            now = datetime.datetime.now(tz=tz)

            # 1. Quiet hours (FR-21)
            quiet_start: int = await config_repo.get(
                "quiet_hours_start", self._settings.default_quiet_hours_start
            )
            quiet_end: int = await config_repo.get(
                "quiet_hours_end", self._settings.default_quiet_hours_end
            )
            if self._in_quiet_hours(now.hour, quiet_start, quiet_end):
                return (False, f"quiet hours ({quiet_start}:00-{quiet_end}:00)")

            # 2. Per-group daily limit (FR-19)
            group = await group_repo.get(group_id)
            if group is not None:
                limit = group.daily_publish_limit
            else:
                limit = self._settings.default_daily_publish_limit

            published_today = await draft_repo.count_published_today(group_id, tz=tz)
            if published_today >= limit:
                return (False, f"daily limit reached ({published_today}/{limit})")

            # 3. Global interval (FR-20)
            min_interval: int = await config_repo.get(
                "min_publish_interval_minutes",
                self._settings.default_min_publish_interval_minutes,
            )
            last_published = await draft_repo.get_last_published_time()
            if last_published is not None:
                # DB stores naive UTC datetimes; attach UTC tzinfo for comparison
                if last_published.tzinfo is None:
                    last_published = last_published.replace(tzinfo=datetime.UTC)
                now_utc = datetime.datetime.now(tz=datetime.UTC)
                elapsed = now_utc - last_published
                min_delta = datetime.timedelta(minutes=min_interval)
                if elapsed < min_delta:
                    remaining = min_delta - elapsed
                    total_seconds = int(remaining.total_seconds())
                    minutes, seconds = divmod(total_seconds, 60)
                    return (False, f"wait {minutes}m {seconds:02d}s")

        return (True, None)

    @staticmethod
    def _in_quiet_hours(current_hour: int, start: int, end: int) -> bool:
        """Check if *current_hour* falls within the quiet range [start, end).

        Handles overnight wrap (e.g. start=23, end=7 → hours 23,0,1,...,6 are quiet).
        When start == end the range is empty (never quiet).
        """
        if start == end:
            return False
        if start < end:
            # Daytime range, e.g. 2→6
            return start <= current_hour < end
        # Overnight range, e.g. 23→7
        return current_hour >= start or current_hour < end
