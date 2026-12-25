from __future__ import annotations

import asyncio
import contextlib
import datetime
import logging
import os

from aiogram import Bot
from telethon import TelegramClient
from telethon.errors import AuthKeyUnregisteredError

from mie.db.engine import get_session
from mie.db.repositories import GroupRepository
from mie.outbox import events
from mie.outbox.emit import emit
from mie.settings import Settings

logger = logging.getLogger(__name__)

_REFRESH_INTERVAL = 60  # seconds
_MAX_CONNECT_ATTEMPTS = 10
_MAX_BACKOFF = 60  # seconds


class ListenerClient:
    """Owns the sole Telethon session. Manages active-group cache."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings
        os.makedirs(settings.telegram_session_dir, exist_ok=True)
        session_path = os.path.join(settings.telegram_session_dir, settings.telegram_session_name)
        self._client = TelegramClient(
            session_path,
            settings.telegram_api_id,
            settings.telegram_api_hash,
            connection_retries=-1,
        )
        self._bot = Bot(token=settings.bot_token)

        self._chat_id_to_group_id: dict[int, int] = {}
        self._group_id_to_chat_id: dict[int, int] = {}
        self._active_chat_ids: set[int] = set()
        self._refresh_task: asyncio.Task[None] | None = None

        # Health signals reported to LeadGen via the listener.health heartbeat
        self.flood_wait_until: datetime.datetime | None = None
        self.last_message_at: datetime.datetime | None = None

    @property
    def client(self) -> TelegramClient:
        return self._client

    @property
    def active_chat_ids(self) -> set[int]:
        return self._active_chat_ids

    def get_group_id(self, chat_id: int) -> int | None:
        return self._chat_id_to_group_id.get(chat_id)

    def get_chat_id(self, group_id: int) -> int | None:
        return self._group_id_to_chat_id.get(group_id)

    async def _refresh_groups(self) -> None:
        async with get_session() as session:
            repo = GroupRepository(session)
            groups = await repo.get_active()

        chat_to_group: dict[int, int] = {}
        group_to_chat: dict[int, int] = {}
        chat_ids: set[int] = set()

        for g in groups:
            chat_to_group[g.telegram_chat_id] = g.id
            group_to_chat[g.id] = g.telegram_chat_id
            chat_ids.add(g.telegram_chat_id)

        self._chat_id_to_group_id = chat_to_group
        self._group_id_to_chat_id = group_to_chat
        self._active_chat_ids = chat_ids
        logger.info("Refreshed active groups: %d", len(chat_ids))

    async def _refresh_loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(_REFRESH_INTERVAL)
                await self._refresh_groups()
            except asyncio.CancelledError:
                break
            except Exception:
                logger.exception("Group refresh failed")

    async def start(self) -> None:
        backoff = 1
        for attempt in range(1, _MAX_CONNECT_ATTEMPTS + 1):
            try:
                await self._client.connect()
                if not await self._client.is_user_authorized():
                    raise AuthKeyUnregisteredError(
                        "Session file exists but is not authorized. "
                        "Run scripts/auth_telegram.py first."
                    )
                break
            except AuthKeyUnregisteredError:
                await self.alert_owner("Telegram session invalidated (AuthKeyUnregistered).")
                await self.report_health("unauthorized")
                raise
            except ConnectionError:
                if attempt == _MAX_CONNECT_ATTEMPTS:
                    raise
                logger.warning(
                    "Connection failed (attempt %d/%d), retrying in %ds",
                    attempt,
                    _MAX_CONNECT_ATTEMPTS,
                    backoff,
                )
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, _MAX_BACKOFF)

        await self._refresh_groups()
        self._refresh_task = asyncio.create_task(self._refresh_loop())

    async def stop(self) -> None:
        if self._refresh_task is not None:
            self._refresh_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._refresh_task
        await self._client.disconnect()
        await self._bot.session.close()

    async def report_health(self, status: events.SessionStatus) -> None:
        """Best effort: enqueue a ``listener.health`` event (the worker delivers it)."""
        try:
            async with get_session() as session:
                await emit(
                    session,
                    events.LISTENER_HEALTH,
                    events.listener_health(status, self.last_message_at),
                )
        except Exception:
            logger.exception("Failed to enqueue listener.health")

    async def alert_owner(self, text: str) -> None:
        try:
            await self._bot.send_message(
                chat_id=self._settings.owner_telegram_id,
                text=text,
            )
        except Exception:
            logger.exception("Failed to alert owner")
