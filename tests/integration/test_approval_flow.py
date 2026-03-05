"""Integration tests for the draft approval flow.

These tests use a real PostgreSQL database (via testcontainers) and verify
the complete lifecycle of draft statuses and approval actions.
"""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.repositories.drafts import DraftRepository
from mie.db.repositories.groups import GroupRepository
from mie.db.repositories.messages import MessageRepository


@pytest.fixture
async def draft_with_message(session: AsyncSession) -> tuple[int, int]:
    """Create a group, message, and draft. Return (draft_id, message_id)."""
    group_repo = GroupRepository(session)
    group = await group_repo.create(telegram_chat_id=-6001001, title="Approval Test Group")

    msg_repo = MessageRepository(session)
    msg = await msg_repo.create(
        group_id=group.id,
        telegram_message_id=1,
        user_id=100,
        text="Как оформить карточку на WB?",
    )

    draft_repo = DraftRepository(session)
    draft = await draft_repo.create(
        message_id=msg.id,
        generated_text="Вот инструкция по оформлению карточки...",
        confidence_score=0.9,
    )

    return draft.id, msg.id


class TestPublishFlow:
    async def test_publish_approval(
        self, session: AsyncSession, draft_with_message: tuple[int, int]
    ) -> None:
        """Publish: pending → queued (with approval_action=publish)."""
        draft_id, _ = draft_with_message
        draft_repo = DraftRepository(session)

        await draft_repo.set_approval(draft_id, action="publish", status="queued")

        draft = await draft_repo.get(draft_id)
        assert draft is not None
        assert draft.status == "queued"
        assert draft.approval_action == "publish"
        assert draft.approved_at is not None

    async def test_full_publish_lifecycle(
        self, session: AsyncSession, draft_with_message: tuple[int, int]
    ) -> None:
        """Full lifecycle: pending → queued → published."""
        draft_id, _ = draft_with_message
        draft_repo = DraftRepository(session)

        # Approve
        await draft_repo.set_approval(draft_id, action="publish", status="queued")

        # Publish
        published_text = "Вот инструкция по оформлению карточки..."
        await draft_repo.set_published(draft_id, published_text=published_text)

        session.expunge_all()
        draft = await draft_repo.get(draft_id)
        assert draft is not None
        assert draft.status == "published"
        assert draft.published_at is not None
        assert draft.published_text == published_text


class TestEditFlow:
    async def test_edit_then_publish(
        self, session: AsyncSession, draft_with_message: tuple[int, int]
    ) -> None:
        """Edit flow: pending → editing → queued (with edited text)."""
        draft_id, _ = draft_with_message
        draft_repo = DraftRepository(session)

        # Owner chooses edit
        await draft_repo.set_approval(draft_id, action="edit", status="editing")

        session.expunge_all()
        draft = await draft_repo.get(draft_id)
        assert draft is not None
        assert draft.status == "editing"
        assert draft.approval_action == "edit"

        # Owner submits edited text and approves
        edited_text = "Улучшенная инструкция по оформлению карточки на WB."
        await draft_repo.set_approval(
            draft_id, action="edit", status="queued", edited_text=edited_text
        )

        session.expunge_all()
        draft = await draft_repo.get(draft_id)
        assert draft is not None
        assert draft.status == "queued"
        assert draft.edited_text == edited_text


class TestIgnoreFlow:
    async def test_ignore_approval(
        self, session: AsyncSession, draft_with_message: tuple[int, int]
    ) -> None:
        """Ignore: pending → ignored."""
        draft_id, _ = draft_with_message
        draft_repo = DraftRepository(session)

        await draft_repo.set_approval(draft_id, action="ignore", status="ignored")

        session.expunge_all()
        draft = await draft_repo.get(draft_id)
        assert draft is not None
        assert draft.status == "ignored"
        assert draft.approval_action == "ignore"
        assert draft.approved_at is not None
