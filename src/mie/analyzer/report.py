from __future__ import annotations

import logging

from aiogram import Bot

from mie.analyzer.metrics import ChannelScore
from mie.db.models import Group
from mie.settings import Settings

logger = logging.getLogger(__name__)

_RECOMMENDATION_LABELS: dict[str, str] = {
    "active": "Активно участвовать",
    "monitor": "Мониторить",
    "skip": "Не стоит внимания",
}


class ReportFormatter:
    """Formats a channel analysis report in Russian (FR-30)."""

    def format(
        self,
        group: Group,
        score: ChannelScore,
        message_count: int,
        period_days: int = 30,
    ) -> str:
        title = group.title or "N/A"
        label = _RECOMMENDATION_LABELS.get(score.recommendation, score.recommendation)

        return (
            f"Группа: {title}\n"
            f"Период анализа: {period_days} дней\n"
            f"Сообщений проанализировано: {message_count}\n"
            f"\n"
            f"Целевые сообщения: {score.target_ratio:.0%}\n"
            f"Вопросов в день: {score.avg_questions_per_day:.1f}\n"
            f"Уровень вовлечённости: {score.engagement_score:.1f}\n"
            f"Уровень экспертизы: {score.expert_score:.0%}\n"
            f"Уровень шума: {score.noise_ratio:.0%}\n"
            f"\n"
            f"Оценка канала: {score.final_score:.0f} / 100\n"
            f"Рекомендация: {label}"
        )


async def send_report(report_text: str, settings: Settings) -> int | None:
    """Send the analysis report to the owner via Bot API. Returns message_id or None."""
    bot = Bot(token=settings.bot_token)
    try:
        msg = await bot.send_message(
            chat_id=settings.owner_telegram_id,
            text=report_text,
        )
        return msg.message_id
    except Exception:
        logger.exception("Failed to send analysis report")
        return None
    finally:
        await bot.session.close()
