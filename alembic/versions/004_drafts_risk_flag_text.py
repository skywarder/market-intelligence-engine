"""widen drafts.risk_flag to TEXT

Sonnet 5.6 writes risk notes longer than 50 characters, which made every draft insert fail.

Revision ID: 004
Revises: 003
Create Date: 2026-12-25

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "004"
down_revision: Union[str, None] = "003"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "drafts", "risk_flag", type_=sa.Text(), existing_type=sa.String(50), existing_nullable=True
    )


def downgrade() -> None:
    op.alter_column(
        "drafts",
        "risk_flag",
        type_=sa.String(50),
        existing_type=sa.Text(),
        existing_nullable=True,
        postgresql_using="left(risk_flag, 50)",
    )
