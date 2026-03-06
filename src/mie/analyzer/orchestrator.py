from __future__ import annotations

import datetime
import logging

from mie.analyzer.backfill import BackfillRequester
from mie.analyzer.classifier import BatchClassifier
from mie.analyzer.metrics import MetricsCalculator
from mie.analyzer.report import ReportFormatter, send_report
from mie.db.engine import get_session
from mie.db.repositories.channel_stats import ChannelStatsRepository
from mie.db.repositories.config import ConfigRepository
from mie.db.repositories.groups import GroupRepository
from mie.db.repositories.messages import MessageRepository
from mie.llm.bedrock import BedrockLLM
from mie.llm.exceptions import CircuitOpenError
from mie.llm.prompts import PromptManager
from mie.settings import get_settings

logger = logging.getLogger(__name__)

_PERIOD_DAYS = 30


async def analyze_channel(group_id: int, *, skip_backfill: bool = False) -> None:
    """Full channel analysis pipeline.

    1. Backfill (unless skip_backfill)
    2. Fetch messages from DB
    3. Batch classify via LLM
    4. Compute metrics
    5. Persist to channel_stats
    6. Format and send report to owner
    """
    settings = get_settings()

    # Step 1: Backfill
    if not skip_backfill:
        requester = BackfillRequester(settings)
        try:
            count = await requester.request_and_wait(group_id)
            logger.info("Backfill completed for group %d: %d messages", group_id, count)
        except TimeoutError:
            logger.warning(
                "Backfill timed out for group %d, proceeding with existing data",
                group_id,
            )

    today = datetime.date.today()
    start_date = today - datetime.timedelta(days=_PERIOD_DAYS)

    # Step 2: Fetch group and messages — release DB connection before LLM calls
    async with get_session() as session:
        group_repo = GroupRepository(session)
        group = await group_repo.get(group_id)
        if group is None:
            logger.error("Group %d not found", group_id)
            return

        message_repo = MessageRepository(session)
        messages = await message_repo.get_by_group_and_period(group_id, start_date, today)
        if not messages:
            logger.info("No messages for group %d in the last %d days", group_id, _PERIOD_DAYS)
            return

        # Step 3: Fetch reply counts
        reply_counts = await message_repo.get_reply_counts_for_group(group_id, start_date, today)

        # Step 4a: Load config thresholds while session is open
        config_repo = ConfigRepository(session)
        active_threshold = int(await config_repo.get("active_threshold", 70))
        monitor_threshold = int(await config_repo.get("monitor_threshold", 40))
        prompt_manager = PromptManager(config_repo)

    # Step 4b: Batch classify — no DB connection held during LLM calls
    llm = BedrockLLM(settings)
    classifier = BatchClassifier(llm, prompt_manager, settings)
    try:
        classified = await classifier.classify_all(messages)
    except CircuitOpenError:
        logger.error("Circuit breaker open during analysis of group %d, aborting", group_id)
        return

    # Step 5: Compute metrics (pure CPU, no I/O)
    calculator = MetricsCalculator(
        active_threshold=active_threshold,
        monitor_threshold=monitor_threshold,
    )
    score = calculator.compute(classified, reply_counts, _PERIOD_DAYS)

    # Step 6: Persist results
    async with get_session() as session:
        stats_repo = ChannelStatsRepository(session)
        await stats_repo.create(
            group_id=group_id,
            period_start=start_date,
            period_end=today,
            total_messages=len(messages),
            target_ratio=score.target_ratio,
            avg_questions_per_day=score.avg_questions_per_day,
            engagement_score=score.engagement_score,
            expert_score=score.expert_score,
            noise_ratio=score.noise_ratio,
            final_score=score.final_score,
            recommendation=score.recommendation,
        )

    # Step 7: Format and send report
    formatter = ReportFormatter()
    report_text = formatter.format(group, score, len(messages), _PERIOD_DAYS)
    await send_report(report_text, settings)
