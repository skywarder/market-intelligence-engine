from __future__ import annotations

import datetime
import json
import logging
import time

import redis.asyncio as aioredis
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message
from sqlalchemy import Date, cast, func, select

from mie.bot.handlers.groups import resolve_group
from mie.db.engine import get_session
from mie.db.models import Draft
from mie.db.models import Message as DBMessage
from mie.db.repositories.drafts import DraftRepository
from mie.db.repositories.groups import GroupRepository
from mie.settings import get_settings
from mie.tasks import analyze_channel as analyze_channel_task

logger = logging.getLogger(__name__)

router = Router(name="status")


def _fmt_elapsed(seconds: float) -> str:
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m {seconds % 60}s"
    return f"{seconds // 3600}h {(seconds % 3600) // 60}m"


@router.message(Command("status"))
async def cmd_status(message: Message) -> None:
    today = datetime.date.today()
    settings = get_settings()

    # Listener heartbeat + analyze job statuses + task queue length + LLM counters
    analyze_lines: list[str] = []
    task_queue_len: int | None = None
    analyze_queued: int = 0
    analyze_running: int = 0
    llm_lines: list[str] = []
    try:
        r = aioredis.from_url(settings.redis_url, decode_responses=True)
        val = await r.get("mie:listener_heartbeat")
        task_queue_len = await r.llen("celery")
        analyze_queued = await r.llen("analyze")
        keys = await r.keys("mie:analyze:*")
        if keys:
            values = await r.mget(*keys)
            now = time.time()
            for key, raw in zip(keys, values):
                if not raw:
                    continue
                group_id_str = key.split(":")[-1]
                data = json.loads(raw)
                status = data.get("status", "?")
                started = data.get("started_at", now)
                finished = data.get("finished_at")
                if status == "running":
                    analyze_running += 1
                    elapsed = _fmt_elapsed(now - started)
                    analyze_lines.append(f"  group {group_id_str}: running ({elapsed})")
                elif status == "done":
                    ago = _fmt_elapsed(now - finished) if finished else "?"
                    analyze_lines.append(f"  group {group_id_str}: done {ago} ago")
                elif status == "failed":
                    ago = _fmt_elapsed(now - finished) if finished else "?"
                    err = data.get("error", "")[:60]
                    analyze_lines.append(f"  group {group_id_str}: FAILED {ago} ago — {err}")
        for model in ("haiku", "sonnet"):
            llm_keys = [
                f"mie:llm:{model}:requests",
                f"mie:llm:{model}:input_tokens",
                f"mie:llm:{model}:output_tokens",
            ]
            reqs, inp, out = await r.mget(*llm_keys)
            reqs_i, inp_i, out_i = int(reqs or 0), int(inp or 0), int(out or 0)
            if reqs_i or inp_i or out_i:
                llm_lines.append(
                    f"  {model}: {reqs_i} req, {inp_i:,} in / {out_i:,} out tokens"
                )
        await r.aclose()
        listener_status = "connected" if val else "disconnected"
    except Exception:
        listener_status = "unknown"

    async with get_session() as session:
        group_repo = GroupRepository(session)
        draft_repo = DraftRepository(session)
        groups = await group_repo.get_active()
        pending = await draft_repo.get_pending()
        queued = await draft_repo.get_queued()

        # Today's message count
        msg_count_result = await session.execute(
            select(func.count())
            .select_from(DBMessage)
            .where(cast(DBMessage.created_at, Date) == today)
        )
        today_messages = msg_count_result.scalar_one()

        # Today's draft count
        draft_count_result = await session.execute(
            select(func.count()).select_from(Draft).where(cast(Draft.created_at, Date) == today)
        )
        today_drafts = draft_count_result.scalar_one()

        # Today's published count
        pub_count_result = await session.execute(
            select(func.count())
            .select_from(Draft)
            .where(
                Draft.status == "published",
                cast(Draft.published_at, Date) == today,
            )
        )
        today_published = pub_count_result.scalar_one()

        # Today's filtered count
        filtered_result = await session.execute(
            select(func.count())
            .select_from(DBMessage)
            .where(
                DBMessage.status == "filtered",
                cast(DBMessage.created_at, Date) == today,
            )
        )
        today_filtered = filtered_result.scalar_one()

    listener_icon = "🟢" if listener_status == "connected" else "🔴"
    lines = [
        f"{listener_icon} Listener: {listener_status}",
        "",
        f"📡 Active groups: {len(groups)}",
        f"⏳ Pending drafts: {len(pending)}",
        f"📬 Queued drafts: {len(queued)}",
        f"⚙️ Task queue: {task_queue_len}" if task_queue_len is not None else "⚙️ Task queue: ?",
        f"🔬 Analyze: {analyze_running} running, {analyze_queued} queued",
        "",
        f"💬 Today messages: {today_messages}",
        f"✍️ Today drafts: {today_drafts}",
        f"✅ Today published: {today_published}",
        f"🚫 Today filtered: {today_filtered}",
    ]
    if analyze_lines:
        lines.append("")
        lines.append("🔍 Analysis jobs:")
        lines.extend(analyze_lines)
    if llm_lines:
        lines.append("")
        lines.append("🤖 LLM usage (lifetime):")
        lines.extend(llm_lines)
    await message.answer("\n".join(lines))


_USAGE_ANALYZE = (
    "Usage: /analyze &lt;group&gt;\n"
    "Examples:\n"
    "  /analyze @groupname\n"
    "  /analyze https://t.me/groupname\n"
    "  /analyze -100123456"
)


@router.message(Command("analyze"))
async def cmd_analyze(message: Message, command: CommandObject) -> None:
    if not command.args:
        await message.answer(_USAGE_ANALYZE)
        return

    result = await resolve_group(message, command.args.strip())
    if result is None:
        return
    group, title = result

    analyze_channel_task.delay(group.id)
    await message.answer(
        f"Analysis started for <b>{title}</b>.\n"
        "You'll receive a report when it completes."
    )
