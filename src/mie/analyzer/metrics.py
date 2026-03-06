from __future__ import annotations

from dataclasses import dataclass

from mie.analyzer.classifier import ClassifiedMessage

# Weights for final score calculation
_W_TARGET = 0.30
_W_DENSITY = 0.25
_W_ENGAGEMENT = 0.20
_W_EXPERT = 0.15
_W_NOISE = -0.10

# Theoretical range of the weighted sum: min = -0.10, max = 0.90
_WEIGHTED_MIN = -0.10
_WEIGHTED_MAX = 0.90


@dataclass
class ChannelScore:
    target_ratio: float  # 0.0-1.0
    avg_questions_per_day: float
    engagement_score: float  # avg replies per thread
    expert_score: float  # 0.0-1.0
    noise_ratio: float  # 0.0-1.0
    final_score: float  # 0-100
    recommendation: str  # "active" / "monitor" / "skip"


class MetricsCalculator:
    """Pure computation of channel quality metrics."""

    def __init__(
        self,
        active_threshold: int = 70,
        monitor_threshold: int = 40,
    ) -> None:
        self._active_threshold = active_threshold
        self._monitor_threshold = monitor_threshold

    def compute(
        self,
        classified: list[ClassifiedMessage],
        reply_counts: dict[int, int],
        period_days: int,
    ) -> ChannelScore:
        total = len(classified)
        if total == 0:
            return ChannelScore(
                target_ratio=0.0,
                avg_questions_per_day=0.0,
                engagement_score=0.0,
                expert_score=0.0,
                noise_ratio=0.0,
                final_score=0.0,
                recommendation="skip",
            )

        target_count = sum(1 for c in classified if c.classification.is_target_question)
        expert_count = sum(1 for c in classified if c.classification.expertise_level >= 4)
        noise_count = sum(
            1
            for c in classified
            if not c.classification.is_target_question
            and c.classification.commercial_potential <= 1
        )

        target_ratio = target_count / total

        days = max(period_days, 1)
        questions_per_day = target_count / days

        # Engagement: average reply count for messages that have replies
        reply_values = [v for v in reply_counts.values() if v > 0]
        avg_replies = sum(reply_values) / len(reply_values) if reply_values else 0.0

        expert_score = expert_count / total
        noise_ratio = noise_count / total

        # Normalized sub-metrics for weighted sum
        # Caps calibrated to real Telegram seller group data:
        # - density: 10 q/day is excellent (observed max ~9-10)
        # - engagement: 5 replies/thread is excellent (observed max ~3)
        n_target = target_ratio
        n_density = min(questions_per_day / 10, 1.0)
        n_engagement = min(avg_replies / 5, 1.0)
        n_expert = expert_score
        n_noise = noise_ratio

        weighted_sum = (
            _W_TARGET * n_target
            + _W_DENSITY * n_density
            + _W_ENGAGEMENT * n_engagement
            + _W_EXPERT * n_expert
            + _W_NOISE * n_noise
        )

        # Map from [-0.10, 0.90] to [0, 100]
        raw_score = (weighted_sum - _WEIGHTED_MIN) / (_WEIGHTED_MAX - _WEIGHTED_MIN) * 100
        final_score = max(0.0, min(100.0, raw_score))

        if final_score >= self._active_threshold:
            recommendation = "active"
        elif final_score >= self._monitor_threshold:
            recommendation = "monitor"
        else:
            recommendation = "skip"

        return ChannelScore(
            target_ratio=target_ratio,
            avg_questions_per_day=questions_per_day,
            engagement_score=avg_replies,
            expert_score=expert_score,
            noise_ratio=noise_ratio,
            final_score=round(final_score, 1),
            recommendation=recommendation,
        )
