from __future__ import annotations

import logging

from aiogram import Bot
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup
from sqlalchemy import update as sa_update

from mie.db.engine import get_session
from mie.db.models import Draft
from mie.db.repositories.blacklist import BlacklistRepository
from mie.db.repositories.config import ConfigRepository
from mie.db.repositories.drafts import DraftRepository
from mie.db.repositories.groups import GroupRepository
from mie.db.repositories.keywords import KeywordRepository
from mie.db.repositories.messages import MessageRepository
from mie.llm.bedrock import BedrockLLM
from mie.llm.embeddings import BedrockEmbedder
from mie.llm.exceptions import CircuitOpenError, LLMInvocationError, LLMParseError
from mie.llm.prompts import PromptManager
from mie.llm.schemas import DraftResult
from mie.outbox import events
from mie.outbox.emit import emit
from mie.processing.context import ContextBuilder
from mie.processing.filters import AntiSpamFilter, KeywordFilter
from mie.processing.relevance import RelevanceScorer
from mie.settings import Settings, get_settings

logger = logging.getLogger(__name__)

_TELEGRAM_TEXT_LIMIT = 4000


async def process_message(message_id: int) -> None:
    """Main processing pipeline for a single message."""
    settings = get_settings()
    llm = BedrockLLM(settings)

    async with get_session() as session:
        # Repositories
        message_repo = MessageRepository(session)
        group_repo = GroupRepository(session)
        keyword_repo = KeywordRepository(session)
        blacklist_repo = BlacklistRepository(session)
        draft_repo = DraftRepository(session)
        config_repo = ConfigRepository(session)
        prompt_manager = PromptManager(config_repo)

        # Step 1: Load message
        message = await message_repo.get(message_id)
        if message is None or not message.text:
            logger.info("Message %d not found or has no text, skipping", message_id)
            return

        # Step 2: Load group
        group = await group_repo.get(message.group_id)
        if group is None:
            logger.warning("Group %d not found for message %d", message.group_id, message_id)
            return

        # Step 3: Keyword filter
        keyword_filter = KeywordFilter(keyword_repo)
        await keyword_filter.ensure_loaded()
        if not keyword_filter.matches(message.text):
            logger.info("Message %d filtered by keywords", message_id)
            await message_repo.update_status(message_id, "filtered")
            return

        # Step 4: Anti-spam filter
        antispam = AntiSpamFilter(message_repo, blacklist_repo, draft_repo, config_repo, settings)
        if await antispam.is_blocked(message, group):
            logger.info("Message %d filtered by anti-spam", message_id)
            await message_repo.update_status(message_id, "filtered")
            return

        # Step 5: Thread context
        thread_messages = await message_repo.get_thread(
            message.group_id, message.reply_to_message_id
        )
        thread_texts = [m.text for m in thread_messages if m.text]

        # Step 6: Relevance scoring
        scorer = RelevanceScorer(llm, prompt_manager, config_repo, settings)
        try:
            result = await scorer.score(message.text, thread_texts)
        except CircuitOpenError:
            logger.warning("Circuit breaker open for message %d, leaving as new", message_id)
            return

        await message_repo.update_relevance(
            message_id,
            relevance_score=result.relevance_score,
            category=result.category,
            is_question=result.is_question,
        )
        await emit(
            session,
            events.MESSAGE_SCORED,
            events.message_scored(
                message,
                group,
                relevance_score=result.relevance_score,
                category=result.category,
                is_question=result.is_question,
                thread_context=thread_texts,
            ),
            event_id=events.message_scored_event_id(message_id),
        )

        if not await scorer.is_relevant(result):
            logger.info("Message %d not relevant (score=%.2f)", message_id, result.relevance_score)
            await message_repo.update_status(message_id, "filtered")
            return

        # Step 7: Build context + generate draft
        embedder = BedrockEmbedder(settings)
        context_builder = ContextBuilder(session, embedder=embedder)
        context = await context_builder.build(message, thread_messages, group)

        system_prompt = await prompt_manager.get_system_prompt()
        user_prompt = prompt_manager.render_user_prompt(context)

        try:
            raw_draft = await llm.invoke_generator(system_prompt, user_prompt)
            draft_result = BedrockLLM.parse_json(raw_draft, DraftResult)
        except CircuitOpenError:
            logger.warning("Circuit breaker open during generation for message %d", message_id)
            return
        except (LLMInvocationError, LLMParseError) as exc:
            logger.error("Draft generation failed for message %d: %s", message_id, exc)
            await message_repo.update_status(message_id, "error")
            return

        # Step 8: Save draft + notify owner
        draft = await draft_repo.create(
            message_id=message_id,
            generated_text=draft_result.draft_answer,
            confidence_score=draft_result.confidence_score,
            risk_flag=draft_result.risk_flag,
        )
        await emit(
            session,
            events.DRAFT_CREATED,
            events.draft_created(draft, model=settings.bedrock_model_id),
        )
        await message_repo.update_status(message_id, "draft")

    # Notify owner outside the main session
    bot_message_id = await _notify_owner(
        settings=settings,
        draft_id=draft.id,
        group_title=group.title or "",
        author=_format_author(message.username, message.user_id),
        message_link=_message_link(group.telegram_chat_id, message.telegram_message_id),
        question_text=message.text or "",
        draft_text=draft_result.draft_answer,
        confidence=draft_result.confidence_score,
        risk_flag=draft_result.risk_flag,
    )

    if bot_message_id is not None:
        async with get_session() as session:
            stmt = (
                sa_update(Draft).where(Draft.id == draft.id).values(bot_message_id=bot_message_id)
            )
            await session.execute(stmt)


def _message_link(chat_id: int, telegram_message_id: int) -> str | None:
    """Deep link to a group message, or None for chats that don't support message links.

    Only supergroups and channels (marked ids starting with ``-100``) have them, and the
    link opens only for members of the chat.
    """
    raw = str(chat_id)
    if not raw.startswith("-100"):
        return None
    return f"https://t.me/c/{raw.removeprefix('-100')}/{telegram_message_id}"


def _format_author(username: str | None, user_id: int | None) -> str:
    if username:
        return f"@{username}"
    if user_id is not None:
        return f"id {user_id}"
    return "unknown"


async def _notify_owner(
    *,
    settings: Settings,
    draft_id: int,
    group_title: str,
    author: str,
    message_link: str | None,
    question_text: str,
    draft_text: str,
    confidence: float,
    risk_flag: str | None,
) -> int | None:
    """Send draft for approval to the owner via Bot API. Returns bot_message_id or None."""
    risk_line = f"\nRisk: {risk_flag}" if risk_flag else ""
    link_line = f"\nMessage: {message_link}" if message_link else ""
    text = (
        f"Group: {group_title}\n"
        f"From: {author}{link_line}\n\n"
        f"Question:\n{question_text}\n\n"
        f"Draft:\n{draft_text}\n\n"
        f"Confidence: {confidence:.0%}{risk_line}"
    )
    if len(text) > _TELEGRAM_TEXT_LIMIT:
        text = text[:_TELEGRAM_TEXT_LIMIT] + "..."

    keyboard = InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Publish", callback_data=f"publish:{draft_id}"),
                InlineKeyboardButton(text="Edit", callback_data=f"edit:{draft_id}"),
                InlineKeyboardButton(text="Ignore", callback_data=f"ignore:{draft_id}"),
            ]
        ]
    )

    bot = Bot(token=settings.bot_token)
    try:
        msg = await bot.send_message(
            chat_id=settings.owner_telegram_id,
            text=text,
            reply_markup=keyboard,
        )
        return msg.message_id
    except Exception:
        logger.exception("Failed to notify owner about draft %d", draft_id)
        return None
    finally:
        await bot.session.close()
