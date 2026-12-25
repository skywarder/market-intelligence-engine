import datetime
import time
from unittest.mock import patch

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.repositories.blacklist import BlacklistRepository
from mie.db.repositories.channel_stats import ChannelStatsRepository
from mie.db.repositories.config import ConfigRepository
from mie.db.repositories.drafts import DraftRepository
from mie.db.repositories.groups import GroupRepository
from mie.db.repositories.keywords import KeywordRepository
from mie.db.repositories.messages import MessageRepository

# --- Group Repository ---


class TestGroupRepository:
    async def test_create_and_get(self, session: AsyncSession) -> None:
        repo = GroupRepository(session)
        group = await repo.create(telegram_chat_id=-1001234567890, title="Test Group")
        assert group.id is not None
        assert group.telegram_chat_id == -1001234567890
        assert group.title == "Test Group"
        assert group.is_active is True

        found = await repo.get_by_chat_id(-1001234567890)
        assert found is not None
        assert found.id == group.id

    async def test_get_active(self, session: AsyncSession) -> None:
        repo = GroupRepository(session)
        g1 = await repo.create(telegram_chat_id=-100001)
        g2 = await repo.create(telegram_chat_id=-100002)
        await repo.deactivate(g2.id)

        active = await repo.get_active()
        active_ids = {g.id for g in active}
        assert g1.id in active_ids
        assert g2.id not in active_ids

    async def test_get_active_chat_ids(self, session: AsyncSession) -> None:
        repo = GroupRepository(session)
        await repo.create(telegram_chat_id=-100101)
        await repo.create(telegram_chat_id=-100102)

        ids = await repo.get_active_chat_ids()
        assert -100101 in ids
        assert -100102 in ids

    async def test_update(self, session: AsyncSession) -> None:
        repo = GroupRepository(session)
        group = await repo.create(telegram_chat_id=-100201, title="Old")
        updated = await repo.update(group.id, title="New")
        assert updated.title == "New"


# --- Message Repository ---


class TestMessageRepository:
    async def test_create_and_get(self, session: AsyncSession) -> None:
        group_repo = GroupRepository(session)
        group = await group_repo.create(telegram_chat_id=-200001)

        msg_repo = MessageRepository(session)
        msg = await msg_repo.create(
            group_id=group.id,
            telegram_message_id=42,
            user_id=12345,
            username="testuser",
            text="Hello world",
        )
        assert msg.id is not None
        assert msg.status == "new"

        found = await msg_repo.get(msg.id)
        assert found is not None
        assert found.text == "Hello world"

    async def test_get_by_telegram_id(self, session: AsyncSession) -> None:
        group_repo = GroupRepository(session)
        group = await group_repo.create(telegram_chat_id=-200002)

        msg_repo = MessageRepository(session)
        await msg_repo.create(group_id=group.id, telegram_message_id=100, text="test")

        found = await msg_repo.get_by_telegram_id(group.id, 100)
        assert found is not None
        assert found.telegram_message_id == 100

        not_found = await msg_repo.get_by_telegram_id(group.id, 999)
        assert not_found is None

    async def test_update_status(self, session: AsyncSession) -> None:
        group_repo = GroupRepository(session)
        group = await group_repo.create(telegram_chat_id=-200003)

        msg_repo = MessageRepository(session)
        msg = await msg_repo.create(group_id=group.id, telegram_message_id=200, text="test")
        await msg_repo.update_status(msg.id, "filtered")

        updated = await msg_repo.get(msg.id)
        assert updated is not None
        assert updated.status == "filtered"

    async def test_get_thread(self, session: AsyncSession) -> None:
        """Test following a reply chain."""
        group_repo = GroupRepository(session)
        group = await group_repo.create(telegram_chat_id=-200004)

        msg_repo = MessageRepository(session)

        # Create a chain: msg1 -> msg2 (replies to 1) -> msg3 (replies to 2)
        msg1 = await msg_repo.create(
            group_id=group.id, telegram_message_id=1, text="First message"
        )
        msg2 = await msg_repo.create(
            group_id=group.id,
            telegram_message_id=2,
            text="Reply to first",
            reply_to_message_id=msg1.telegram_message_id,
        )
        msg3 = await msg_repo.create(
            group_id=group.id,
            telegram_message_id=3,
            text="Reply to second",
            reply_to_message_id=msg2.telegram_message_id,
        )

        # Get thread from msg3's perspective
        thread = await msg_repo.get_thread(group.id, msg3.reply_to_message_id)
        assert len(thread) == 2
        # Should be in chronological order
        assert thread[0].telegram_message_id == 1
        assert thread[1].telegram_message_id == 2

    async def test_get_thread_none(self, session: AsyncSession) -> None:
        msg_repo = MessageRepository(session)
        thread = await msg_repo.get_thread(1, None)
        assert thread == []

    async def test_update_relevance(self, session: AsyncSession) -> None:
        group_repo = GroupRepository(session)
        group = await group_repo.create(telegram_chat_id=-200005)

        msg_repo = MessageRepository(session)
        msg = await msg_repo.create(group_id=group.id, telegram_message_id=300, text="question?")
        msg_id = msg.id
        await msg_repo.update_relevance(
            msg_id, relevance_score=0.85, category="logistics", is_question=True
        )

        # Flush and re-fetch to see updated values
        await session.flush()
        session.expunge_all()
        updated = await msg_repo.get(msg_id)
        assert updated is not None
        assert updated.relevance_score == pytest.approx(0.85)
        assert updated.category == "logistics"
        assert updated.is_question is True


# --- Draft Repository ---


class TestDraftRepository:
    async def test_create_and_get(self, session: AsyncSession) -> None:
        group_repo = GroupRepository(session)
        group = await group_repo.create(telegram_chat_id=-300001)

        msg_repo = MessageRepository(session)
        msg = await msg_repo.create(group_id=group.id, telegram_message_id=1, text="question?")

        draft_repo = DraftRepository(session)
        draft = await draft_repo.create(
            message_id=msg.id,
            generated_text="Here is a draft answer.",
            confidence_score=0.9,
        )
        assert draft.id is not None
        assert draft.status == "pending"

        found = await draft_repo.get(draft.id)
        assert found is not None
        assert found.generated_text == "Here is a draft answer."

    async def test_long_risk_flag_is_stored(self, session: AsyncSession) -> None:
        group = await GroupRepository(session).create(telegram_chat_id=-300099)
        msg = await MessageRepository(session).create(
            group_id=group.id, telegram_message_id=99, text="q?"
        )
        risk = "legal question: check the applicable regulation for this product " * 5
        draft = await DraftRepository(session).create(
            message_id=msg.id, generated_text="draft", risk_flag=risk
        )
        await session.flush()
        found = await DraftRepository(session).get(draft.id)
        assert found is not None
        assert found.risk_flag == risk

    async def test_get_by_message_id(self, session: AsyncSession) -> None:
        group_repo = GroupRepository(session)
        group = await group_repo.create(telegram_chat_id=-300002)

        msg_repo = MessageRepository(session)
        msg = await msg_repo.create(group_id=group.id, telegram_message_id=2, text="q?")

        draft_repo = DraftRepository(session)
        draft = await draft_repo.create(message_id=msg.id, generated_text="answer")

        found = await draft_repo.get_by_message_id(msg.id)
        assert found is not None
        assert found.id == draft.id

    async def test_approval_and_publish(self, session: AsyncSession) -> None:
        group_repo = GroupRepository(session)
        group = await group_repo.create(telegram_chat_id=-300003)

        msg_repo = MessageRepository(session)
        msg = await msg_repo.create(group_id=group.id, telegram_message_id=3, text="q?")

        draft_repo = DraftRepository(session)
        draft = await draft_repo.create(message_id=msg.id, generated_text="answer")
        draft_id = draft.id

        # Approve and queue
        await draft_repo.set_approval(draft_id, action="publish", status="queued")
        session.expunge_all()
        updated = await draft_repo.get(draft_id)
        assert updated is not None
        assert updated.approval_action == "publish"
        assert updated.status == "queued"
        assert updated.approved_at is not None

        # Publish
        await draft_repo.set_published(draft_id, published_text="answer")
        session.expunge_all()
        published = await draft_repo.get(draft_id)
        assert published is not None
        assert published.status == "published"
        assert published.published_at is not None

    async def test_get_pending_and_queued(self, session: AsyncSession) -> None:
        group_repo = GroupRepository(session)
        group = await group_repo.create(telegram_chat_id=-300004)

        msg_repo = MessageRepository(session)
        msg1 = await msg_repo.create(group_id=group.id, telegram_message_id=10, text="q1?")
        msg2 = await msg_repo.create(group_id=group.id, telegram_message_id=11, text="q2?")

        draft_repo = DraftRepository(session)
        d1 = await draft_repo.create(message_id=msg1.id, generated_text="a1")
        d2 = await draft_repo.create(message_id=msg2.id, generated_text="a2")
        await draft_repo.set_approval(d2.id, action="publish", status="queued")

        pending = await draft_repo.get_pending()
        assert any(d.id == d1.id for d in pending)

        queued = await draft_repo.get_queued()
        assert any(d.id == d2.id for d in queued)


# --- Config Repository ---


class TestConfigRepository:
    async def test_set_and_get(self, session: AsyncSession) -> None:
        repo = ConfigRepository(session)
        await repo.set("test_key", {"nested": "value", "count": 42})

        value = await repo.get("test_key")
        assert value == {"nested": "value", "count": 42}

    async def test_get_default(self, session: AsyncSession) -> None:
        repo = ConfigRepository(session)
        value = await repo.get("nonexistent", default="fallback")
        assert value == "fallback"

    async def test_get_all(self, session: AsyncSession) -> None:
        repo = ConfigRepository(session)
        await repo.set("cfg_a", "alpha")
        await repo.set("cfg_b", 123)

        all_cfg = await repo.get_all()
        assert all_cfg["cfg_a"] == "alpha"
        assert all_cfg["cfg_b"] == 123

    async def test_cache_ttl(self, session: AsyncSession) -> None:
        repo = ConfigRepository(session)
        await repo.set("cached_key", "original")

        # Value should come from cache
        value = await repo.get("cached_key")
        assert value == "original"

        # Simulate cache expiration by patching monotonic time
        future_time = time.monotonic() + 61
        with patch("mie.db.repositories.config.time.monotonic", return_value=future_time):
            # Cache expired, should re-read from DB
            value = await repo.get("cached_key")
            assert value == "original"

    async def test_upsert(self, session: AsyncSession) -> None:
        repo = ConfigRepository(session)
        await repo.set("upsert_key", "first")
        await repo.set("upsert_key", "second")

        value = await repo.get("upsert_key")
        assert value == "second"


# --- Keyword Repository ---


class TestKeywordRepository:
    async def test_add_and_get_active(self, session: AsyncSession) -> None:
        repo = KeywordRepository(session)
        await repo.add("  Маркетплейс  ")

        active = await repo.get_active()
        assert "маркетплейс" in active

    async def test_remove(self, session: AsyncSession) -> None:
        repo = KeywordRepository(session)
        await repo.add("removeme")
        await repo.remove("removeme")

        active = await repo.get_active()
        assert "removeme" not in active


# --- Blacklist Repository ---


class TestBlacklistRepository:
    async def test_add_and_check(self, session: AsyncSession) -> None:
        repo = BlacklistRepository(session)
        await repo.add(99999, reason="spam")

        assert await repo.is_blocked(99999) is True
        assert await repo.is_blocked(11111) is False

    async def test_remove(self, session: AsyncSession) -> None:
        repo = BlacklistRepository(session)
        await repo.add(88888)
        await repo.remove(88888)

        assert await repo.is_blocked(88888) is False


# --- Channel Stats Repository ---


class TestChannelStatsRepository:
    async def test_create_and_get_latest(self, session: AsyncSession) -> None:
        group_repo = GroupRepository(session)
        group = await group_repo.create(telegram_chat_id=-400001)

        stats_repo = ChannelStatsRepository(session)
        await stats_repo.create(
            group_id=group.id,
            period_start=datetime.date(2026, 2, 1),
            period_end=datetime.date(2026, 2, 28),
            total_messages=1000,
            final_score=75.5,
            recommendation="active",
        )
        s2 = await stats_repo.create(
            group_id=group.id,
            period_start=datetime.date(2026, 3, 1),
            period_end=datetime.date(2026, 3, 3),
            total_messages=200,
            final_score=80.0,
            recommendation="active",
        )

        latest = await stats_repo.get_latest(group.id)
        assert latest is not None
        assert latest.id == s2.id
        assert latest.final_score == pytest.approx(80.0)

    async def test_get_all_latest(self, session: AsyncSession) -> None:
        group_repo = GroupRepository(session)
        g1 = await group_repo.create(telegram_chat_id=-400101)
        g2 = await group_repo.create(telegram_chat_id=-400102)

        stats_repo = ChannelStatsRepository(session)
        await stats_repo.create(
            group_id=g1.id,
            period_start=datetime.date(2026, 1, 1),
            period_end=datetime.date(2026, 1, 31),
            final_score=60.0,
        )
        await stats_repo.create(
            group_id=g2.id,
            period_start=datetime.date(2026, 1, 1),
            period_end=datetime.date(2026, 1, 31),
            final_score=70.0,
        )

        all_latest = await stats_repo.get_all_latest()
        group_ids = {s.group_id for s in all_latest}
        assert g1.id in group_ids
        assert g2.id in group_ids
