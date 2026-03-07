from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator


class RelevanceResult(BaseModel):
    """Classifier output: relevance score, category, and question flag."""

    relevance_score: float = Field(ge=0.0, le=1.0)
    category: Literal[
        "conversion",
        "advertising",
        "product_card",
        "logistics",
        "penalties",
        "pricing",
        "other",
    ]
    is_question: bool


class DraftResult(BaseModel):
    """Generator output: draft answer with confidence and optional risk flag."""

    draft_answer: str
    confidence_score: float = Field(ge=0.0, le=1.0)
    risk_flag: str | None = None


class MessageContext(BaseModel):
    """Input context for draft generation."""

    target_message: str
    thread_messages: list[str] = Field(default_factory=list)
    group_title: str
    group_category: str | None = None
    rag_documents: list[str] | None = None


class BatchClassificationItem(BaseModel):
    """Single item in batch classification result."""

    message_index: int
    is_target_question: bool
    category: str
    expertise_level: int = Field(ge=1, le=5)
    commercial_potential: int = Field(ge=1, le=5)

    @field_validator("expertise_level", "commercial_potential", mode="before")
    @classmethod
    def clamp_score(cls, v: object) -> int:
        """Clamp LLM-returned scores to the valid 1–5 range."""
        try:
            return max(1, min(5, int(v)))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 1


class BatchClassificationResult(BaseModel):
    """Batch classification output: list of classified items."""

    items: list[BatchClassificationItem]
