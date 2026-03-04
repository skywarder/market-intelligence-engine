"""initial schema

Revision ID: 001
Revises:
Create Date: 2026-03-04

"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "groups",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("telegram_chat_id", sa.BigInteger(), unique=True, nullable=False),
        sa.Column("title", sa.String(255)),
        sa.Column("is_active", sa.Boolean(), server_default="true"),
        sa.Column("rag_enabled", sa.Boolean(), server_default="false"),
        sa.Column("daily_publish_limit", sa.Integer(), server_default="5"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    op.create_table(
        "messages",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "group_id", sa.Integer(), sa.ForeignKey("groups.id"), nullable=False
        ),
        sa.Column("telegram_message_id", sa.BigInteger(), nullable=False),
        sa.Column("user_id", sa.BigInteger()),
        sa.Column("username", sa.String(255)),
        sa.Column("text", sa.Text()),
        sa.Column("reply_to_message_id", sa.BigInteger()),
        sa.Column("has_media", sa.Boolean(), server_default="false"),
        sa.Column("relevance_score", sa.Float()),
        sa.Column("category", sa.String(50)),
        sa.Column("is_question", sa.Boolean()),
        sa.Column("status", sa.String(20), server_default="new"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("processed_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint(
            "telegram_message_id", "group_id", name="uq_messages_telegram_group"
        ),
    )
    op.create_index("ix_messages_group_status", "messages", ["group_id", "status"])
    op.create_index("ix_messages_group_created", "messages", ["group_id", "created_at"])

    op.create_table(
        "drafts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "message_id", sa.Integer(), sa.ForeignKey("messages.id"), unique=True, nullable=False
        ),
        sa.Column("generated_text", sa.Text(), nullable=False),
        sa.Column("edited_text", sa.Text()),
        sa.Column("published_text", sa.Text()),
        sa.Column("confidence_score", sa.Float()),
        sa.Column("risk_flag", sa.String(50)),
        sa.Column("status", sa.String(20), server_default="pending"),
        sa.Column("approval_action", sa.String(20)),
        sa.Column("bot_message_id", sa.BigInteger()),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("published_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    op.create_table(
        "channel_stats",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column(
            "group_id", sa.Integer(), sa.ForeignKey("groups.id"), nullable=False
        ),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("total_messages", sa.Integer()),
        sa.Column("target_ratio", sa.Float()),
        sa.Column("avg_questions_per_day", sa.Float()),
        sa.Column("engagement_score", sa.Float()),
        sa.Column("expert_score", sa.Float()),
        sa.Column("noise_ratio", sa.Float()),
        sa.Column("final_score", sa.Float()),
        sa.Column("recommendation", sa.String(50)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index(
        "ix_channel_stats_group_period", "channel_stats", ["group_id", "period_end"]
    )
    op.create_index(
        "ix_channel_stats_group_created", "channel_stats", ["group_id", "created_at"]
    )

    op.create_table(
        "keywords",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("word", sa.String(100), unique=True, nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default="true"),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    op.create_table(
        "blacklist",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("telegram_user_id", sa.BigInteger(), unique=True, nullable=False),
        sa.Column("reason", sa.String(255)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

    op.create_table(
        "config",
        sa.Column("key", sa.String(100), primary_key=True),
        sa.Column("value", sa.Text(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )


def downgrade() -> None:
    op.drop_table("config")
    op.drop_table("blacklist")
    op.drop_table("keywords")
    op.drop_index("ix_channel_stats_group_created", table_name="channel_stats")
    op.drop_index("ix_channel_stats_group_period", table_name="channel_stats")
    op.drop_table("channel_stats")
    op.drop_table("drafts")
    op.drop_index("ix_messages_group_created", table_name="messages")
    op.drop_index("ix_messages_group_status", table_name="messages")
    op.drop_table("messages")
    op.drop_table("groups")
