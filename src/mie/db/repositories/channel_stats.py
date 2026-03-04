import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from mie.db.models import ChannelStats


class ChannelStatsRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def create(
        self,
        *,
        group_id: int,
        period_start: datetime.date,
        period_end: datetime.date,
        total_messages: int | None = None,
        target_ratio: float | None = None,
        avg_questions_per_day: float | None = None,
        engagement_score: float | None = None,
        expert_score: float | None = None,
        noise_ratio: float | None = None,
        final_score: float | None = None,
        recommendation: str | None = None,
    ) -> ChannelStats:
        stats = ChannelStats(
            group_id=group_id,
            period_start=period_start,
            period_end=period_end,
            total_messages=total_messages,
            target_ratio=target_ratio,
            avg_questions_per_day=avg_questions_per_day,
            engagement_score=engagement_score,
            expert_score=expert_score,
            noise_ratio=noise_ratio,
            final_score=final_score,
            recommendation=recommendation,
        )
        self.session.add(stats)
        await self.session.flush()
        return stats

    async def get_latest(self, group_id: int) -> ChannelStats | None:
        stmt = (
            select(ChannelStats)
            .where(ChannelStats.group_id == group_id)
            .order_by(ChannelStats.created_at.desc())
            .limit(1)
        )
        result = await self.session.execute(stmt)
        return result.scalar_one_or_none()

    async def get_all_latest(self) -> list[ChannelStats]:
        # Subquery: max created_at per group_id
        subq = (
            select(
                ChannelStats.group_id,
                func.max(ChannelStats.created_at).label("max_created"),
            )
            .group_by(ChannelStats.group_id)
            .subquery()
        )
        stmt = select(ChannelStats).join(
            subq,
            (ChannelStats.group_id == subq.c.group_id)
            & (ChannelStats.created_at == subq.c.max_created),
        )
        result = await self.session.execute(stmt)
        return list(result.scalars().all())
