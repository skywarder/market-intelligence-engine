from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

from sqlalchemy.exc import IntegrityError

from mie.listener.client import ListenerClient
from mie.listener.handlers import extract_text, on_new_message
from mie.listener.publisher import QueueDrainer, RateLimiterPlaceholder, send_draft

# ============================================================
# Helpers
# ============================================================


def _make_message(
    *,
    text: str | None = None,
    voice: object | None = None,
    sticker: object | None = None,
    gif: object | None = None,
    video_note: object | None = None,
    media: object | None = None,
) -> SimpleNamespace:
    """Build a fake Telethon message with the given attributes."""
    return SimpleNamespace(
        text=text,
        voice=voice,
        sticker=sticker,
        gif=gif,
        video_note=video_note,
        media=media,
    )


def _make_settings(**overrides: object) -> MagicMock:
    s = MagicMock()
    s.telegram_api_id = 12345
    s.telegram_api_hash = "test_hash"
    s.telegram_session_name = "test_session"
    s.bot_token = "123:ABC"
    s.owner_telegram_id = 999
    s.redis_url = "redis://localhost:6379/0"
    s.default_publish_delay_min = 0
    s.default_publish_delay_max = 0
    for k, v in overrides.items():
        setattr(s, k, v)
    return s


def _make_event(
    *,
    chat_id: int = 100,
    message_id: int = 1,
    text: str = "Hello",
    sender_id: int = 42,
    sender_username: str | None = "user1",
    reply_to_msg_id: int | None = None,
    media: object | None = None,
) -> MagicMock:
    """Build a fake Telethon NewMessage event."""
    reply_to = None
    if reply_to_msg_id is not None:
        reply_to = SimpleNamespace(reply_to_msg_id=reply_to_msg_id)

    message = _make_message(text=text, media=media)
    message.id = message_id
    message.reply_to = reply_to

    sender = SimpleNamespace(id=sender_id, username=sender_username)

    event = MagicMock()
    event.chat_id = chat_id
    event.message = message
    event.get_sender = AsyncMock(return_value=sender)
    return event


def _make_listener(active_chat_ids: set[int] | None = None) -> MagicMock:
    """Build a mock ListenerClient."""
    listener = MagicMock(spec=ListenerClient)
    listener.active_chat_ids = active_chat_ids or set()
    listener.get_group_id = MagicMock(return_value=None)
    listener.get_chat_id = MagicMock(return_value=None)
    listener.client = MagicMock()
    listener.alert_owner = AsyncMock()
    return listener


# ============================================================
# extract_text Tests
# ============================================================


class TestExtractText:
    def test_plain_text(self) -> None:
        msg = _make_message(text="Hello world")
        assert extract_text(msg) == "Hello world"

    def test_media_with_caption(self) -> None:
        msg = _make_message(text="Caption here", media=object())
        assert extract_text(msg) == "Caption here"

    def test_media_only(self) -> None:
        msg = _make_message(text=None, media=object())
        assert extract_text(msg) is None

    def test_voice_message(self) -> None:
        msg = _make_message(text="some text", voice=object())
        assert extract_text(msg) is None

    def test_sticker(self) -> None:
        msg = _make_message(text="some text", sticker=object())
        assert extract_text(msg) is None

    def test_gif(self) -> None:
        msg = _make_message(text="some text", gif=object())
        assert extract_text(msg) is None

    def test_video_note(self) -> None:
        msg = _make_message(text="some text", video_note=object())
        assert extract_text(msg) is None

    def test_empty_text(self) -> None:
        msg = _make_message(text="")
        assert extract_text(msg) is None


# ============================================================
# on_new_message Tests
# ============================================================


class TestOnNewMessage:
    async def test_skips_inactive_group(self) -> None:
        """Messages from groups not in active_chat_ids are ignored."""
        listener = _make_listener(active_chat_ids={200})
        event = _make_event(chat_id=100)
        await on_new_message(event, listener)
        listener.get_group_id.assert_not_called()

    async def test_skips_unknown_group_id(self) -> None:
        """If get_group_id returns None, message is skipped."""
        listener = _make_listener(active_chat_ids={100})
        listener.get_group_id.return_value = None
        event = _make_event(chat_id=100)
        await on_new_message(event, listener)
        event.get_sender.assert_not_called()

    async def test_skips_media_only(self) -> None:
        """Messages with no extractable text are skipped."""
        listener = _make_listener(active_chat_ids={100})
        listener.get_group_id.return_value = 1
        event = _make_event(chat_id=100, text="")
        # Empty text → extract_text returns None
        event.message.text = ""
        await on_new_message(event, listener)
        event.get_sender.assert_not_called()

    async def test_persists_and_dispatches(self) -> None:
        """Happy path: message persisted, Celery task dispatched."""
        listener = _make_listener(active_chat_ids={100})
        listener.get_group_id.return_value = 1

        event = _make_event(chat_id=100, text="Test message", sender_id=42)

        mock_msg = MagicMock()
        mock_msg.id = 10

        mock_session = AsyncMock()
        mock_repo = MagicMock()
        mock_repo.create = AsyncMock(return_value=mock_msg)

        with (
            patch("mie.listener.handlers.get_session") as mock_get_session,
            patch("mie.listener.handlers.MessageRepository", return_value=mock_repo),
            patch.dict("sys.modules", {"mie.tasks": MagicMock()}),
        ):
            mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

            await on_new_message(event, listener)

        mock_repo.create.assert_called_once()
        call_kwargs = mock_repo.create.call_args.kwargs
        assert call_kwargs["group_id"] == 1
        assert call_kwargs["text"] == "Test message"
        assert call_kwargs["user_id"] == 42

    async def test_handles_duplicate_gracefully(self) -> None:
        """IntegrityError from duplicate message is caught silently."""
        listener = _make_listener(active_chat_ids={100})
        listener.get_group_id.return_value = 1

        event = _make_event(chat_id=100)

        mock_session = AsyncMock()
        mock_repo = MagicMock()
        mock_repo.create = AsyncMock(
            side_effect=IntegrityError("dup", params=None, orig=Exception())
        )

        with (
            patch("mie.listener.handlers.get_session") as mock_get_session,
            patch("mie.listener.handlers.MessageRepository", return_value=mock_repo),
        ):
            mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            # Return False so IntegrityError propagates to the outer try/except
            mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

            # Should not raise — IntegrityError is caught and logged
            await on_new_message(event, listener)

    async def test_handles_missing_tasks_module(self) -> None:
        """When mie.tasks doesn't exist, ImportError is caught."""
        listener = _make_listener(active_chat_ids={100})
        listener.get_group_id.return_value = 1

        event = _make_event(chat_id=100, text="Test")

        mock_msg = MagicMock()
        mock_msg.id = 10
        mock_session = AsyncMock()
        mock_repo = MagicMock()
        mock_repo.create = AsyncMock(return_value=mock_msg)

        with (
            patch("mie.listener.handlers.get_session") as mock_get_session,
            patch("mie.listener.handlers.MessageRepository", return_value=mock_repo),
        ):
            mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

            # Ensure mie.tasks is NOT importable
            import sys

            modules_backup = sys.modules.pop("mie.tasks", None)
            try:
                # Should not raise even though tasks module is missing
                await on_new_message(event, listener)
            finally:
                if modules_backup is not None:
                    sys.modules["mie.tasks"] = modules_backup


# ============================================================
# ListenerClient Tests
# ============================================================


class TestListenerClient:
    def test_get_group_id_unknown(self) -> None:
        """get_group_id returns None for unmapped chat_id."""
        with (
            patch("mie.listener.client.TelegramClient"),
            patch("mie.listener.client.Bot"),
        ):
            client = ListenerClient(_make_settings())
        assert client.get_group_id(12345) is None

    def test_get_chat_id_unknown(self) -> None:
        """get_chat_id returns None for unmapped group_id."""
        with (
            patch("mie.listener.client.TelegramClient"),
            patch("mie.listener.client.Bot"),
        ):
            client = ListenerClient(_make_settings())
        assert client.get_chat_id(1) is None

    async def test_refresh_populates_cache(self) -> None:
        """_refresh_groups populates the dual cache from DB."""
        group1 = SimpleNamespace(id=1, telegram_chat_id=100, is_active=True)
        group2 = SimpleNamespace(id=2, telegram_chat_id=200, is_active=True)

        mock_session = AsyncMock()
        mock_repo = MagicMock()
        mock_repo.get_active = AsyncMock(return_value=[group1, group2])

        with (
            patch("mie.listener.client.TelegramClient"),
            patch("mie.listener.client.Bot"),
            patch("mie.listener.client.get_session") as mock_get_session,
            patch("mie.listener.client.GroupRepository", return_value=mock_repo),
        ):
            mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

            client = ListenerClient(_make_settings())
            await client._refresh_groups()

        assert client.get_group_id(100) == 1
        assert client.get_group_id(200) == 2
        assert client.get_chat_id(1) == 100
        assert client.get_chat_id(2) == 200
        assert client.active_chat_ids == {100, 200}


# ============================================================
# RateLimiterPlaceholder Tests
# ============================================================


class TestRateLimiterPlaceholder:
    def test_always_allows(self) -> None:
        rl = RateLimiterPlaceholder()
        allowed, reason = rl.can_publish(group_id=1)
        assert allowed is True
        assert reason is None


# ============================================================
# QueueDrainer Tests
# ============================================================


class TestQueueDrainer:
    async def test_skips_when_no_queued(self) -> None:
        """drain_once does nothing when there are no queued drafts."""
        listener = _make_listener()
        settings = _make_settings()
        rl = RateLimiterPlaceholder()

        mock_session = AsyncMock()
        mock_draft_repo = MagicMock()
        mock_draft_repo.get_queued = AsyncMock(return_value=[])

        with (
            patch("mie.listener.publisher.get_session") as mock_get_session,
            patch("mie.listener.publisher.DraftRepository", return_value=mock_draft_repo),
        ):
            mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

            drainer = QueueDrainer(listener, settings, rl)
            await drainer._drain_once()

        mock_draft_repo.get_queued.assert_called_once()

    async def test_processes_queued_draft(self) -> None:
        """drain_once processes a queued draft via send_draft."""
        listener = _make_listener(active_chat_ids={100})
        listener.get_chat_id.return_value = 100
        listener.client.send_message = AsyncMock()
        settings = _make_settings()
        rl = RateLimiterPlaceholder()

        mock_draft = MagicMock()
        mock_draft.id = 1
        mock_draft.status = "queued"
        mock_draft.message_id = 10

        # For get_queued call
        mock_draft_repo_queued = MagicMock()
        mock_draft_repo_queued.get_queued = AsyncMock(return_value=[mock_draft])

        # For re-check call
        mock_draft_repo_recheck = MagicMock()
        mock_draft_repo_recheck.get = AsyncMock(return_value=mock_draft)

        call_count = 0
        repos = [mock_draft_repo_queued, mock_draft_repo_recheck]

        def make_draft_repo(session: object) -> MagicMock:
            nonlocal call_count
            repo = repos[min(call_count, len(repos) - 1)]
            call_count += 1
            return repo

        with (
            patch("mie.listener.publisher.get_session") as mock_get_session,
            patch("mie.listener.publisher.DraftRepository", side_effect=make_draft_repo),
            patch("mie.listener.publisher.send_draft", new_callable=AsyncMock) as mock_send,
        ):
            mock_get_session.return_value.__aenter__ = AsyncMock(return_value=AsyncMock())
            mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

            drainer = QueueDrainer(listener, settings, rl)
            await drainer._drain_once()

        mock_send.assert_called_once_with(
            listener=listener,
            draft_id=1,
            settings=settings,
        )


# ============================================================
# send_draft Tests
# ============================================================


class TestSendDraft:
    async def test_returns_false_when_draft_not_found(self) -> None:
        listener = _make_listener()
        settings = _make_settings()

        mock_session = AsyncMock()
        mock_draft_repo = MagicMock()
        mock_draft_repo.get = AsyncMock(return_value=None)

        with (
            patch("mie.listener.publisher.get_session") as mock_get_session,
            patch("mie.listener.publisher.DraftRepository", return_value=mock_draft_repo),
        ):
            mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await send_draft(listener=listener, draft_id=999, settings=settings)

        assert result is False

    async def test_returns_false_when_no_chat_id(self) -> None:
        listener = _make_listener()
        listener.get_chat_id.return_value = None
        settings = _make_settings()

        mock_draft = MagicMock()
        mock_draft.message_id = 10
        mock_draft.edited_text = None
        mock_draft.generated_text = "Draft text"

        mock_message = MagicMock()
        mock_message.group_id = 1

        mock_session = AsyncMock()
        mock_draft_repo = MagicMock()
        mock_draft_repo.get = AsyncMock(return_value=mock_draft)
        mock_msg_repo = MagicMock()
        mock_msg_repo.get = AsyncMock(return_value=mock_message)

        with (
            patch("mie.listener.publisher.get_session") as mock_get_session,
            patch("mie.listener.publisher.DraftRepository", return_value=mock_draft_repo),
            patch("mie.listener.publisher.MessageRepository", return_value=mock_msg_repo),
            patch("mie.listener.publisher.asyncio.sleep", new_callable=AsyncMock),
        ):
            mock_get_session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
            mock_get_session.return_value.__aexit__ = AsyncMock(return_value=False)

            result = await send_draft(listener=listener, draft_id=1, settings=settings)

        assert result is False
