from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from mie.bot.keyboards import parse_approval_callback
from mie.bot.middleware import OwnerAuthMiddleware

# ============================================================
# Helpers
# ============================================================

OWNER_ID = 999


def _make_user(user_id: int = OWNER_ID) -> MagicMock:
    user = MagicMock()
    user.id = user_id
    return user


def _make_callback(
    data: str = "publish:1",
    user_id: int = OWNER_ID,
    message_text: str = "Draft text",
) -> MagicMock:
    cb = AsyncMock()
    cb.data = data
    cb.from_user = _make_user(user_id)
    msg = AsyncMock()
    msg.text = message_text
    msg.__class__ = type("Message", (), {})  # isinstance check placeholder
    cb.message = msg
    cb.bot = MagicMock()
    cb.answer = AsyncMock()
    return cb


def _make_message_obj(
    text: str = "/test",
    user_id: int = OWNER_ID,
) -> MagicMock:
    msg = AsyncMock()
    msg.text = text
    msg.from_user = _make_user(user_id)
    msg.answer = AsyncMock()
    msg.bot = MagicMock()
    return msg


def _make_draft(
    draft_id: int = 1,
    status: str = "pending",
    generated_text: str = "Draft answer",
    edited_text: str | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=draft_id,
        message_id=10,
        status=status,
        generated_text=generated_text,
        edited_text=edited_text,
    )


def _mock_session_ctx(repo_mock: MagicMock) -> MagicMock:
    """Create a mock for get_session() that returns a context manager yielding a session."""
    session = MagicMock()

    @asynccontextmanager
    async def _ctx():  # type: ignore[no-untyped-def]
        yield session

    return _ctx


# ============================================================
# parse_approval_callback
# ============================================================


class TestParseApprovalCallback:
    def test_publish(self) -> None:
        action, draft_id = parse_approval_callback("publish:42")
        assert action == "publish"
        assert draft_id == 42

    def test_edit(self) -> None:
        action, draft_id = parse_approval_callback("edit:7")
        assert action == "edit"
        assert draft_id == 7

    def test_ignore(self) -> None:
        action, draft_id = parse_approval_callback("ignore:100")
        assert action == "ignore"
        assert draft_id == 100

    def test_invalid_format_no_colon(self) -> None:
        with pytest.raises(ValueError, match="Invalid callback format"):
            parse_approval_callback("publish42")

    def test_invalid_format_extra_colon(self) -> None:
        with pytest.raises(ValueError, match="Invalid callback format"):
            parse_approval_callback("publish:42:extra")

    def test_unknown_action(self) -> None:
        with pytest.raises(ValueError, match="Unknown action"):
            parse_approval_callback("unknown:42")

    def test_non_integer_id(self) -> None:
        with pytest.raises(ValueError):
            parse_approval_callback("publish:abc")


# ============================================================
# OwnerAuthMiddleware
# ============================================================


class TestOwnerAuthMiddleware:
    async def test_allows_owner_message(self) -> None:
        from aiogram.types import Message

        mw = OwnerAuthMiddleware(OWNER_ID)
        handler = AsyncMock(return_value="ok")
        event = MagicMock(spec=Message)
        event.from_user = _make_user(OWNER_ID)
        result = await mw(handler, event, {})
        assert result == "ok"
        handler.assert_awaited_once()

    async def test_blocks_non_owner_message(self) -> None:
        from aiogram.types import Message

        mw = OwnerAuthMiddleware(OWNER_ID)
        handler = AsyncMock()
        event = MagicMock(spec=Message)
        event.from_user = _make_user(12345)
        result = await mw(handler, event, {})
        assert result is None
        handler.assert_not_awaited()

    async def test_blocks_missing_user(self) -> None:
        from aiogram.types import Message

        mw = OwnerAuthMiddleware(OWNER_ID)
        handler = AsyncMock()
        event = MagicMock(spec=Message)
        event.from_user = None
        result = await mw(handler, event, {})
        assert result is None
        handler.assert_not_awaited()

    async def test_allows_owner_callback(self) -> None:
        from aiogram.types import CallbackQuery

        mw = OwnerAuthMiddleware(OWNER_ID)
        handler = AsyncMock(return_value="ok")
        event = MagicMock(spec=CallbackQuery)
        event.from_user = _make_user(OWNER_ID)
        result = await mw(handler, event, {})
        assert result == "ok"

    async def test_blocks_non_owner_callback(self) -> None:
        from aiogram.types import CallbackQuery

        mw = OwnerAuthMiddleware(OWNER_ID)
        handler = AsyncMock()
        event = MagicMock(spec=CallbackQuery)
        event.from_user = _make_user(12345)
        result = await mw(handler, event, {})
        assert result is None


# ============================================================
# Approval Handlers — Publish
# ============================================================


class TestApprovalPublish:
    async def test_publish_success(self) -> None:
        draft = _make_draft(draft_id=1, status="pending")
        repo = AsyncMock()
        repo.get = AsyncMock(return_value=draft)
        repo.set_approval = AsyncMock()

        redis_mock = AsyncMock()
        callback = _make_callback("publish:1")

        with (
            patch("mie.bot.handlers.approval.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.approval.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.approval import on_publish

            await on_publish(callback, redis_mock)

        repo.set_approval.assert_awaited_once_with(1, "publish", "queued")
        redis_mock.publish.assert_awaited_once_with("mie:publish", "1")
        callback.answer.assert_awaited()

    async def test_publish_draft_not_found(self) -> None:
        repo = AsyncMock()
        repo.get = AsyncMock(return_value=None)

        redis_mock = AsyncMock()
        callback = _make_callback("publish:99")

        with (
            patch("mie.bot.handlers.approval.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.approval.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.approval import on_publish

            await on_publish(callback, redis_mock)

        callback.answer.assert_awaited_once_with("Draft not available", show_alert=True)
        repo.set_approval.assert_not_awaited()

    async def test_publish_draft_wrong_status(self) -> None:
        draft = _make_draft(draft_id=1, status="queued")
        repo = AsyncMock()
        repo.get = AsyncMock(return_value=draft)

        redis_mock = AsyncMock()
        callback = _make_callback("publish:1")

        with (
            patch("mie.bot.handlers.approval.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.approval.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.approval import on_publish

            await on_publish(callback, redis_mock)

        callback.answer.assert_awaited_once_with("Draft not available", show_alert=True)
        repo.set_approval.assert_not_awaited()


# ============================================================
# Approval Handlers — Ignore
# ============================================================


class TestApprovalIgnore:
    async def test_ignore_success(self) -> None:
        draft = _make_draft(draft_id=2, status="pending")
        repo = AsyncMock()
        repo.get = AsyncMock(return_value=draft)
        repo.set_approval = AsyncMock()

        callback = _make_callback("ignore:2")

        with (
            patch("mie.bot.handlers.approval.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.approval.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.approval import on_ignore

            await on_ignore(callback)

        repo.set_approval.assert_awaited_once_with(2, "ignore", "ignored")
        callback.answer.assert_awaited()

    async def test_ignore_draft_not_available(self) -> None:
        repo = AsyncMock()
        repo.get = AsyncMock(return_value=None)

        callback = _make_callback("ignore:99")

        with (
            patch("mie.bot.handlers.approval.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.approval.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.approval import on_ignore

            await on_ignore(callback)

        callback.answer.assert_awaited_once_with("Draft not available", show_alert=True)


# ============================================================
# Approval Handlers — Edit
# ============================================================


class TestApprovalEdit:
    async def test_edit_start(self) -> None:
        draft = _make_draft(draft_id=3, status="pending")
        repo = AsyncMock()
        repo.get = AsyncMock(return_value=draft)
        repo.set_approval = AsyncMock()

        state = AsyncMock()
        state.set_state = AsyncMock()
        state.update_data = AsyncMock()

        callback = _make_callback("edit:3")

        with (
            patch("mie.bot.handlers.approval.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.approval.DraftRepository", return_value=repo),
            patch("mie.tasks.publishing.edit_timeout") as mock_celery_task,
        ):
            from mie.bot.handlers.approval import on_edit

            await on_edit(callback, state)

        repo.set_approval.assert_awaited_once_with(3, "edit", "editing")
        state.set_state.assert_awaited_once()
        state.update_data.assert_awaited_once_with(draft_id=3)
        mock_celery_task.apply_async.assert_called_once_with(args=[3], countdown=30 * 60)

    async def test_edit_text_received(self) -> None:
        draft = _make_draft(draft_id=3, status="editing")
        repo = AsyncMock()
        repo.get = AsyncMock(return_value=draft)
        repo.set_approval = AsyncMock()

        state = AsyncMock()
        state.get_data = AsyncMock(return_value={"draft_id": 3})
        state.clear = AsyncMock()

        redis_mock = AsyncMock()
        msg = _make_message_obj(text="Corrected text")

        with (
            patch("mie.bot.handlers.approval.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.approval.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.approval import on_edit_text

            await on_edit_text(msg, state, redis_mock)

        repo.set_approval.assert_awaited_once_with(
            3, "edit", "queued", edited_text="Corrected text"
        )
        redis_mock.publish.assert_awaited_once_with("mie:publish", "3")
        state.clear.assert_awaited()

    async def test_edit_text_draft_no_longer_editing(self) -> None:
        draft = _make_draft(draft_id=3, status="queued")
        repo = AsyncMock()
        repo.get = AsyncMock(return_value=draft)

        state = AsyncMock()
        state.get_data = AsyncMock(return_value={"draft_id": 3})
        state.clear = AsyncMock()

        redis_mock = AsyncMock()
        msg = _make_message_obj(text="Too late")

        with (
            patch("mie.bot.handlers.approval.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.approval.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.approval import on_edit_text

            await on_edit_text(msg, state, redis_mock)

        repo.set_approval.assert_not_awaited()
        msg.answer.assert_awaited_once_with("Draft is no longer available for editing.")


# ============================================================
# parse_group_input
# ============================================================


class TestParseGroupInput:
    def test_numeric_positive(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        assert parse_group_input("12345") == 12345

    def test_numeric_negative(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        assert parse_group_input("-100123456") == -100123456

    def test_at_username(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        assert parse_group_input("@groupname") == "@groupname"

    def test_bare_username(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        assert parse_group_input("groupname") == "@groupname"

    def test_tme_link_https(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        assert parse_group_input("https://t.me/groupname") == "@groupname"

    def test_tme_link_http(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        assert parse_group_input("http://t.me/groupname") == "@groupname"

    def test_tme_link_no_scheme(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        assert parse_group_input("t.me/groupname") == "@groupname"

    def test_telegram_me_link(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        assert parse_group_input("https://telegram.me/groupname") == "@groupname"

    def test_tme_link_trailing_slash(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        assert parse_group_input("https://t.me/groupname/") == "@groupname"

    def test_invite_link_plus(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        with pytest.raises(ValueError, match="Invite links are not supported"):
            parse_group_input("https://t.me/+abcdef123")

    def test_invite_link_joinchat(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        with pytest.raises(ValueError, match="Invite links are not supported"):
            parse_group_input("https://t.me/joinchat/abcdef123")

    def test_invite_link_no_scheme(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        with pytest.raises(ValueError, match="Invite links are not supported"):
            parse_group_input("t.me/+abcdef123")

    def test_whitespace_stripped(self) -> None:
        from mie.bot.handlers.groups import parse_group_input

        assert parse_group_input("  -100123456  ") == -100123456


# ============================================================
# resolve_group
# ============================================================


def _make_chat(chat_id: int = -100123456, title: str = "Test Group") -> MagicMock:
    chat = MagicMock()
    chat.id = chat_id
    chat.title = title
    return chat


def _make_group(
    group_id: int = 1,
    chat_id: int = -100123456,
    title: str = "Test Group",
    is_active: bool = True,
) -> SimpleNamespace:
    return SimpleNamespace(id=group_id, telegram_chat_id=chat_id, title=title, is_active=is_active)


class TestResolveGroup:
    async def test_success(self) -> None:
        group = _make_group()
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=group)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
        ):
            from mie.bot.handlers.groups import resolve_group

            result = await resolve_group(msg, "@testgroup")

        assert result is not None
        resolved_group, title = result
        assert resolved_group.id == 1
        assert title == "Test Group"

    async def test_bot_not_member(self) -> None:
        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(side_effect=Exception("Chat not found"))

        from mie.bot.handlers.groups import resolve_group

        result = await resolve_group(msg, "@nonexistent")

        assert result is None
        assert "Cannot resolve group" in msg.answer.call_args[0][0]

    async def test_group_not_in_db(self) -> None:
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=None)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
        ):
            from mie.bot.handlers.groups import resolve_group

            result = await resolve_group(msg, "@testgroup")

        assert result is None
        assert "not found" in msg.answer.call_args[0][0]

    async def test_group_inactive(self) -> None:
        group = _make_group(is_active=False)
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=group)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
        ):
            from mie.bot.handlers.groups import resolve_group

            result = await resolve_group(msg, "@testgroup")

        assert result is None
        assert "not found" in msg.answer.call_args[0][0]

    async def test_invite_link_rejected(self) -> None:
        msg = _make_message_obj()

        from mie.bot.handlers.groups import resolve_group

        result = await resolve_group(msg, "https://t.me/+abcdef123")

        assert result is None
        assert "Invite links are not supported" in msg.answer.call_args[0][0]


# ============================================================
# Group handlers
# ============================================================


class TestGroupHandlers:
    async def test_addgroup_success(self) -> None:
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=None)
        group = SimpleNamespace(id=1)
        repo.create = AsyncMock(return_value=group)
        config_repo = AsyncMock()
        config_repo.get = AsyncMock(return_value=False)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())
        command = MagicMock()
        command.args = "-100123456"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
            patch("mie.bot.handlers.groups.ConfigRepository", return_value=config_repo),
        ):
            from mie.bot.handlers.groups import cmd_addgroup

            await cmd_addgroup(msg, command)

        repo.create.assert_awaited_once_with(telegram_chat_id=-100123456, title="Test Group")
        msg.answer.assert_awaited_once()
        assert "added" in msg.answer.call_args[0][0]
        assert "Test Group" in msg.answer.call_args[0][0]

    async def test_addgroup_by_username(self) -> None:
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=None)
        group = SimpleNamespace(id=1)
        repo.create = AsyncMock(return_value=group)
        config_repo = AsyncMock()
        config_repo.get = AsyncMock(return_value=False)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat(-100999, "WB Sellers"))
        command = MagicMock()
        command.args = "@wbsellers"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
            patch("mie.bot.handlers.groups.ConfigRepository", return_value=config_repo),
        ):
            from mie.bot.handlers.groups import cmd_addgroup

            await cmd_addgroup(msg, command)

        msg.bot.get_chat.assert_awaited_once_with(chat_id="@wbsellers")
        repo.create.assert_awaited_once_with(telegram_chat_id=-100999, title="WB Sellers")
        assert "added" in msg.answer.call_args[0][0]

    async def test_addgroup_by_tme_link(self) -> None:
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=None)
        group = SimpleNamespace(id=1)
        repo.create = AsyncMock(return_value=group)
        config_repo = AsyncMock()
        config_repo.get = AsyncMock(return_value=False)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat(-100999, "WB Sellers"))
        command = MagicMock()
        command.args = "https://t.me/wbsellers"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
            patch("mie.bot.handlers.groups.ConfigRepository", return_value=config_repo),
        ):
            from mie.bot.handlers.groups import cmd_addgroup

            await cmd_addgroup(msg, command)

        msg.bot.get_chat.assert_awaited_once_with(chat_id="@wbsellers")
        repo.create.assert_awaited_once_with(telegram_chat_id=-100999, title="WB Sellers")

    async def test_addgroup_invite_link_rejected(self) -> None:
        msg = _make_message_obj()
        command = MagicMock()
        command.args = "https://t.me/+abcdef123"

        from mie.bot.handlers.groups import cmd_addgroup

        await cmd_addgroup(msg, command)

        assert "Invite links are not supported" in msg.answer.call_args[0][0]

    async def test_addgroup_bot_not_member(self) -> None:
        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(side_effect=Exception("Chat not found"))
        command = MagicMock()
        command.args = "@nonexistent"

        from mie.bot.handlers.groups import cmd_addgroup

        await cmd_addgroup(msg, command)

        assert "Cannot resolve group" in msg.answer.call_args[0][0]
        assert "bot is a member" in msg.answer.call_args[0][0]

    async def test_addgroup_duplicate(self) -> None:
        existing = SimpleNamespace(id=1, is_active=True)
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=existing)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())
        command = MagicMock()
        command.args = "-100123456"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
        ):
            from mie.bot.handlers.groups import cmd_addgroup

            await cmd_addgroup(msg, command)

        repo.create.assert_not_awaited()
        assert "already exists" in msg.answer.call_args[0][0]

    async def test_addgroup_reactivate(self) -> None:
        existing = SimpleNamespace(id=1, is_active=False)
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=existing)
        repo.update = AsyncMock()
        config_repo = AsyncMock()
        config_repo.get = AsyncMock(return_value=False)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())
        command = MagicMock()
        command.args = "-100123456"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
            patch("mie.bot.handlers.groups.ConfigRepository", return_value=config_repo),
        ):
            from mie.bot.handlers.groups import cmd_addgroup

            await cmd_addgroup(msg, command)

        repo.update.assert_awaited_once_with(1, is_active=True, title="Test Group")
        assert "reactivated" in msg.answer.call_args[0][0]

    async def test_addgroup_auto_analyze_triggers(self) -> None:
        """When auto_analyze_on_add is True, analysis task is dispatched."""
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=None)
        group = SimpleNamespace(id=5)
        repo.create = AsyncMock(return_value=group)
        config_repo = AsyncMock()
        config_repo.get = AsyncMock(return_value=True)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())
        command = MagicMock()
        command.args = "-100123456"

        mock_task = MagicMock()

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
            patch("mie.bot.handlers.groups.ConfigRepository", return_value=config_repo),
            patch("mie.tasks.analysis.analyze_channel", mock_task),
        ):
            from mie.bot.handlers.groups import cmd_addgroup

            await cmd_addgroup(msg, command)

        mock_task.delay.assert_called_once_with(5)
        # Two answers: "added" + "Analysis started"
        assert msg.answer.await_count == 2
        assert "Analysis started" in msg.answer.call_args_list[1][0][0]

    async def test_addgroup_no_args(self) -> None:
        msg = _make_message_obj()
        command = MagicMock()
        command.args = None

        from mie.bot.handlers.groups import cmd_addgroup

        await cmd_addgroup(msg, command)
        assert "Usage" in msg.answer.call_args[0][0]

    async def test_removegroup_success(self) -> None:
        group = SimpleNamespace(id=1, is_active=True)
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=group)
        repo.deactivate = AsyncMock()

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())
        command = MagicMock()
        command.args = "-100123456"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
        ):
            from mie.bot.handlers.groups import cmd_removegroup

            await cmd_removegroup(msg, command)

        repo.deactivate.assert_awaited_once_with(1)
        assert "deactivated" in msg.answer.call_args[0][0]

    async def test_removegroup_by_username(self) -> None:
        group = SimpleNamespace(id=1, is_active=True)
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=group)
        repo.deactivate = AsyncMock()

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat(-100123456, "WB Sellers"))
        command = MagicMock()
        command.args = "@wbsellers"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
        ):
            from mie.bot.handlers.groups import cmd_removegroup

            await cmd_removegroup(msg, command)

        msg.bot.get_chat.assert_awaited_once_with(chat_id="@wbsellers")
        repo.deactivate.assert_awaited_once_with(1)

    async def test_removegroup_not_found(self) -> None:
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=None)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())
        command = MagicMock()
        command.args = "-100123456"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
        ):
            from mie.bot.handlers.groups import cmd_removegroup

            await cmd_removegroup(msg, command)

        assert "not found" in msg.answer.call_args[0][0]

    async def test_removegroup_bot_not_member(self) -> None:
        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(side_effect=Exception("Chat not found"))
        command = MagicMock()
        command.args = "@nonexistent"

        from mie.bot.handlers.groups import cmd_removegroup

        await cmd_removegroup(msg, command)

        assert "Cannot resolve group" in msg.answer.call_args[0][0]

    async def test_listgroups_with_groups(self) -> None:
        groups = [
            SimpleNamespace(id=1, title="Group A", telegram_chat_id=-100),
            SimpleNamespace(id=2, title="Group B", telegram_chat_id=-200),
        ]
        stats = [SimpleNamespace(group_id=1, engagement_score=4.5)]

        group_repo = AsyncMock()
        group_repo.get_active = AsyncMock(return_value=groups)
        stats_repo = AsyncMock()
        stats_repo.get_all_latest = AsyncMock(return_value=stats)

        msg = _make_message_obj()

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(group_repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=group_repo),
            patch("mie.bot.handlers.groups.ChannelStatsRepository", return_value=stats_repo),
        ):
            from mie.bot.handlers.groups import cmd_listgroups

            await cmd_listgroups(msg)

        text = msg.answer.call_args[0][0]
        assert "Group A" in text
        assert "Group B" in text
        assert "4.5" in text

    async def test_listgroups_empty(self) -> None:
        group_repo = AsyncMock()
        group_repo.get_active = AsyncMock(return_value=[])
        stats_repo = AsyncMock()
        stats_repo.get_all_latest = AsyncMock(return_value=[])

        msg = _make_message_obj()

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(group_repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=group_repo),
            patch("mie.bot.handlers.groups.ChannelStatsRepository", return_value=stats_repo),
        ):
            from mie.bot.handlers.groups import cmd_listgroups

            await cmd_listgroups(msg)

        assert "No active groups" in msg.answer.call_args[0][0]


# ============================================================
# Keywords & Blacklist handlers
# ============================================================


class TestKeywordHandlers:
    async def test_keywords_list(self) -> None:
        repo = AsyncMock()
        repo.get_active = AsyncMock(return_value=["купить", "цена", "стоимость"])

        msg = _make_message_obj()
        command = MagicMock()
        command.args = None

        with (
            patch("mie.bot.handlers.keywords.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.keywords.KeywordRepository", return_value=repo),
        ):
            from mie.bot.handlers.keywords import cmd_keywords

            await cmd_keywords(msg, command)

        text = msg.answer.call_args[0][0]
        assert "купить" in text
        assert "цена" in text

    async def test_keywords_add(self) -> None:
        repo = AsyncMock()
        repo.add = AsyncMock()

        msg = _make_message_obj()
        command = MagicMock()
        command.args = "add новое"

        with (
            patch("mie.bot.handlers.keywords.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.keywords.KeywordRepository", return_value=repo),
        ):
            from mie.bot.handlers.keywords import cmd_keywords

            await cmd_keywords(msg, command)

        repo.add.assert_awaited_once_with("новое")
        assert "added" in msg.answer.call_args[0][0]

    async def test_keywords_remove(self) -> None:
        repo = AsyncMock()
        repo.remove = AsyncMock()

        msg = _make_message_obj()
        command = MagicMock()
        command.args = "remove старое"

        with (
            patch("mie.bot.handlers.keywords.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.keywords.KeywordRepository", return_value=repo),
        ):
            from mie.bot.handlers.keywords import cmd_keywords

            await cmd_keywords(msg, command)

        repo.remove.assert_awaited_once_with("старое")
        assert "removed" in msg.answer.call_args[0][0]

    async def test_blacklist_add(self) -> None:
        repo = AsyncMock()
        repo.add = AsyncMock()

        msg = _make_message_obj()
        command = MagicMock()
        command.args = "add 12345 спам"

        with (
            patch("mie.bot.handlers.keywords.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.keywords.BlacklistRepository", return_value=repo),
        ):
            from mie.bot.handlers.keywords import cmd_blacklist

            await cmd_blacklist(msg, command)

        repo.add.assert_awaited_once_with(12345, "спам")

    async def test_blacklist_remove(self) -> None:
        repo = AsyncMock()
        repo.remove = AsyncMock()

        msg = _make_message_obj()
        command = MagicMock()
        command.args = "remove 12345"

        with (
            patch("mie.bot.handlers.keywords.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.keywords.BlacklistRepository", return_value=repo),
        ):
            from mie.bot.handlers.keywords import cmd_blacklist

            await cmd_blacklist(msg, command)

        repo.remove.assert_awaited_once_with(12345)

    async def test_blacklist_no_args(self) -> None:
        msg = _make_message_obj()
        command = MagicMock()
        command.args = None

        from mie.bot.handlers.keywords import cmd_blacklist

        await cmd_blacklist(msg, command)
        assert "Usage" in msg.answer.call_args[0][0]


# ============================================================
# Config handlers
# ============================================================


class TestConfigHandlers:
    async def test_setlimit_success(self) -> None:
        group = _make_group(group_id=1)
        groups_repo = AsyncMock()
        groups_repo.get_by_chat_id = AsyncMock(return_value=group)

        config_repo = AsyncMock()
        config_repo.update = AsyncMock()

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat(-100123456, "WB Sellers"))
        command = MagicMock()
        command.args = "@wbsellers 10"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(groups_repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=groups_repo),
            patch("mie.bot.handlers.config.get_session", _mock_session_ctx(config_repo)),
            patch("mie.bot.handlers.config.GroupRepository", return_value=config_repo),
        ):
            from mie.bot.handlers.config import cmd_setlimit

            await cmd_setlimit(msg, command)

        config_repo.update.assert_awaited_once_with(1, daily_publish_limit=10)
        assert "set to 10" in msg.answer.call_args[0][0]

    async def test_setlimit_by_tme_link(self) -> None:
        group = _make_group(group_id=1)
        groups_repo = AsyncMock()
        groups_repo.get_by_chat_id = AsyncMock(return_value=group)

        config_repo = AsyncMock()
        config_repo.update = AsyncMock()

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat(-100123456, "WB Sellers"))
        command = MagicMock()
        command.args = "https://t.me/wbsellers 5"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(groups_repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=groups_repo),
            patch("mie.bot.handlers.config.get_session", _mock_session_ctx(config_repo)),
            patch("mie.bot.handlers.config.GroupRepository", return_value=config_repo),
        ):
            from mie.bot.handlers.config import cmd_setlimit

            await cmd_setlimit(msg, command)

        msg.bot.get_chat.assert_awaited_once_with(chat_id="@wbsellers")
        config_repo.update.assert_awaited_once_with(1, daily_publish_limit=5)

    async def test_setlimit_group_not_found(self) -> None:
        groups_repo = AsyncMock()
        groups_repo.get_by_chat_id = AsyncMock(return_value=None)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())
        command = MagicMock()
        command.args = "@nonexistent 10"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(groups_repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=groups_repo),
        ):
            from mie.bot.handlers.config import cmd_setlimit

            await cmd_setlimit(msg, command)

        assert "not found" in msg.answer.call_args[0][0]

    async def test_setlimit_bot_not_member(self) -> None:
        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(side_effect=Exception("Chat not found"))
        command = MagicMock()
        command.args = "@nonexistent 10"

        from mie.bot.handlers.config import cmd_setlimit

        await cmd_setlimit(msg, command)

        assert "Cannot resolve group" in msg.answer.call_args[0][0]

    async def test_setlimit_no_args(self) -> None:
        msg = _make_message_obj()
        command = MagicMock()
        command.args = None

        from mie.bot.handlers.config import cmd_setlimit

        await cmd_setlimit(msg, command)
        assert "Usage" in msg.answer.call_args[0][0]

    async def test_setthreshold_relevance(self) -> None:
        repo = AsyncMock()
        repo.set = AsyncMock()

        msg = _make_message_obj()
        command = MagicMock()
        command.args = "relevance 0.7"

        with (
            patch("mie.bot.handlers.config.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.config.ConfigRepository", return_value=repo),
        ):
            from mie.bot.handlers.config import cmd_setthreshold

            await cmd_setthreshold(msg, command)

        repo.set.assert_awaited_once_with("relevance_threshold", 0.7)

    async def test_setthreshold_unknown_param(self) -> None:
        msg = _make_message_obj()
        command = MagicMock()
        command.args = "unknown 0.5"

        from mie.bot.handlers.config import cmd_setthreshold

        await cmd_setthreshold(msg, command)
        assert "Unknown param" in msg.answer.call_args[0][0]

    async def test_rag_on_global(self) -> None:
        repo = AsyncMock()
        repo.set = AsyncMock()

        msg = _make_message_obj()
        command = MagicMock()
        command.args = "on"

        with (
            patch("mie.bot.handlers.config.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.config.ConfigRepository", return_value=repo),
        ):
            from mie.bot.handlers.config import cmd_rag

            await cmd_rag(msg, command)

        repo.set.assert_awaited_once_with("rag_enabled", True)

    async def test_rag_off_per_group(self) -> None:
        group = SimpleNamespace(id=1)
        repo = AsyncMock()
        repo.get = AsyncMock(return_value=group)
        repo.update = AsyncMock()

        msg = _make_message_obj()
        command = MagicMock()
        command.args = "off 1"

        with (
            patch("mie.bot.handlers.config.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.config.GroupRepository", return_value=repo),
        ):
            from mie.bot.handlers.config import cmd_rag

            await cmd_rag(msg, command)

        repo.update.assert_awaited_once_with(1, rag_enabled=False)

    async def test_autoanalyze_on(self) -> None:
        repo = AsyncMock()
        repo.set = AsyncMock()

        msg = _make_message_obj()
        command = MagicMock()
        command.args = "on"

        with (
            patch("mie.bot.handlers.config.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.config.ConfigRepository", return_value=repo),
        ):
            from mie.bot.handlers.config import cmd_autoanalyze

            await cmd_autoanalyze(msg, command)

        repo.set.assert_awaited_once_with("auto_analyze_on_add", True)


# ============================================================
# Queue handlers
# ============================================================


class TestQueueHandlers:
    async def test_queue_status(self) -> None:
        queued = [_make_draft(1, "queued"), _make_draft(2, "queued")]
        pending = [_make_draft(3, "pending")]
        repo = AsyncMock()
        repo.get_queued = AsyncMock(return_value=queued)
        repo.get_pending = AsyncMock(return_value=pending)

        msg = _make_message_obj()
        command = MagicMock()
        command.args = None
        state = AsyncMock()
        redis_mock = AsyncMock()

        with (
            patch("mie.bot.handlers.queue.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.queue.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.queue import cmd_queue

            await cmd_queue(msg, command, state, redis_mock)

        text = msg.answer.call_args[0][0]
        assert "Queued: 2" in text
        assert "Pending: 1" in text

    async def test_queue_flush(self) -> None:
        queued = [_make_draft(1, "queued"), _make_draft(2, "queued")]
        repo = AsyncMock()
        repo.get_queued = AsyncMock(return_value=queued)

        msg = _make_message_obj()
        command = MagicMock()
        command.args = "flush"
        state = AsyncMock()
        redis_mock = AsyncMock()

        with (
            patch("mie.bot.handlers.queue.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.queue.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.queue import cmd_queue

            await cmd_queue(msg, command, state, redis_mock)

        assert redis_mock.publish.await_count == 2
        assert "Flushed 2" in msg.answer.call_args[0][0]

    async def test_queue_flush_empty(self) -> None:
        repo = AsyncMock()
        repo.get_queued = AsyncMock(return_value=[])

        msg = _make_message_obj()
        command = MagicMock()
        command.args = "flush"
        state = AsyncMock()
        redis_mock = AsyncMock()

        with (
            patch("mie.bot.handlers.queue.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.queue.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.queue import cmd_queue

            await cmd_queue(msg, command, state, redis_mock)

        assert "No queued drafts" in msg.answer.call_args[0][0]

    async def test_queue_clear_confirm(self) -> None:
        queued = [_make_draft(1, "queued")]
        repo = AsyncMock()
        repo.get_queued = AsyncMock(return_value=queued)
        repo.update_status = AsyncMock()

        msg = _make_message_obj()
        state = AsyncMock()
        state.clear = AsyncMock()

        with (
            patch("mie.bot.handlers.queue.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.queue.DraftRepository", return_value=repo),
        ):
            from mie.bot.handlers.queue import cmd_queue_clear_confirm

            await cmd_queue_clear_confirm(msg, state)

        repo.update_status.assert_awaited_once_with(1, "ignored")
        state.clear.assert_awaited()

    async def test_queue_clear_cancel(self) -> None:
        msg = _make_message_obj(text="no")
        state = AsyncMock()
        state.clear = AsyncMock()

        from mie.bot.handlers.queue import cmd_queue_clear_cancel

        await cmd_queue_clear_cancel(msg, state)

        state.clear.assert_awaited()
        assert "cancelled" in msg.answer.call_args[0][0]


# ============================================================
# Status handler
# ============================================================


class TestStatusHandler:
    async def test_status(self) -> None:
        groups = [SimpleNamespace(id=1)]
        pending = [_make_draft(1, "pending")]
        queued = [_make_draft(2, "queued"), _make_draft(3, "queued")]

        group_repo = AsyncMock()
        group_repo.get_active = AsyncMock(return_value=groups)
        draft_repo = AsyncMock()
        draft_repo.get_pending = AsyncMock(return_value=pending)
        draft_repo.get_queued = AsyncMock(return_value=queued)

        # Mock session.execute for the 4 raw SQL count queries
        exec_result = MagicMock()
        exec_result.scalar_one.return_value = 42

        session_mock = AsyncMock()
        session_mock.execute = AsyncMock(return_value=exec_result)

        @asynccontextmanager
        async def _status_session():  # type: ignore[no-untyped-def]
            yield session_mock

        msg = _make_message_obj()

        with (
            patch("mie.bot.handlers.status.get_session", _status_session),
            patch("mie.bot.handlers.status.GroupRepository", return_value=group_repo),
            patch("mie.bot.handlers.status.DraftRepository", return_value=draft_repo),
        ):
            from mie.bot.handlers.status import cmd_status

            await cmd_status(msg)

        text = msg.answer.call_args[0][0]
        assert "Active groups: 1" in text
        assert "Pending drafts: 1" in text
        assert "Queued drafts: 2" in text


# ============================================================
# Analyze handler
# ============================================================


class TestAnalyzeHandler:
    async def test_analyze_success(self) -> None:
        group = _make_group(group_id=1)
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=group)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat(-100123456, "WB Sellers"))
        command = MagicMock()
        command.args = "@wbsellers"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
            patch("mie.bot.handlers.status.analyze_channel_task") as mock_task,
        ):
            from mie.bot.handlers.status import cmd_analyze

            await cmd_analyze(msg, command)

        mock_task.delay.assert_called_once_with(1)
        text = msg.answer.call_args[0][0]
        assert "Analysis started" in text
        assert "WB Sellers" in text

    async def test_analyze_by_tme_link(self) -> None:
        group = _make_group(group_id=2)
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=group)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat(-100999, "Sellers Chat"))
        command = MagicMock()
        command.args = "https://t.me/sellerschat"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
            patch("mie.bot.handlers.status.analyze_channel_task") as mock_task,
        ):
            from mie.bot.handlers.status import cmd_analyze

            await cmd_analyze(msg, command)

        msg.bot.get_chat.assert_awaited_once_with(chat_id="@sellerschat")
        mock_task.delay.assert_called_once_with(2)

    async def test_analyze_group_not_found(self) -> None:
        repo = AsyncMock()
        repo.get_by_chat_id = AsyncMock(return_value=None)

        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(return_value=_make_chat())
        command = MagicMock()
        command.args = "@nonexistent"

        with (
            patch("mie.bot.handlers.groups.get_session", _mock_session_ctx(repo)),
            patch("mie.bot.handlers.groups.GroupRepository", return_value=repo),
        ):
            from mie.bot.handlers.status import cmd_analyze

            await cmd_analyze(msg, command)

        assert "not found" in msg.answer.call_args[0][0]

    async def test_analyze_bot_not_member(self) -> None:
        msg = _make_message_obj()
        msg.bot.get_chat = AsyncMock(side_effect=Exception("Chat not found"))
        command = MagicMock()
        command.args = "@nonexistent"

        from mie.bot.handlers.status import cmd_analyze

        await cmd_analyze(msg, command)

        assert "Cannot resolve group" in msg.answer.call_args[0][0]

    async def test_analyze_no_args(self) -> None:
        msg = _make_message_obj()
        command = MagicMock()
        command.args = None

        from mie.bot.handlers.status import cmd_analyze

        await cmd_analyze(msg, command)
        assert "Usage" in msg.answer.call_args[0][0]


# ============================================================
# App factory
# ============================================================


class TestAppFactory:
    def test_create_bot(self) -> None:
        settings = MagicMock()
        settings.bot_token = "123:ABC"

        from mie.bot.app import create_bot

        bot = create_bot(settings)
        assert bot.token == "123:ABC"

    def test_create_dispatcher(self) -> None:
        settings = MagicMock()
        settings.owner_telegram_id = OWNER_ID

        with patch("mie.bot.app.register_handlers"):
            from mie.bot.app import create_dispatcher

            dp = create_dispatcher(settings)

        # Verify middleware was registered
        assert len(dp.message.middleware) > 0
        assert len(dp.callback_query.middleware) > 0
