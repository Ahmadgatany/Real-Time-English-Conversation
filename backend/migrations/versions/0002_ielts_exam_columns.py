"""Add persisted IELTS exam configuration and state.

Revision ID: 0002_ielts_exam
Revises: 0001_baseline
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0002_ielts_exam"
down_revision: str | Sequence[str] | None = "0001_baseline"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    columns = {column["name"] for column in inspect(op.get_bind()).get_columns("conversations")}
    if "exam_config" not in columns:
        op.add_column("conversations", sa.Column("exam_config", sa.JSON(), nullable=True))
    if "exam_state" not in columns:
        op.add_column("conversations", sa.Column("exam_state", sa.JSON(), nullable=True))


def downgrade() -> None:
    raise RuntimeError(
        "Downgrading IELTS exam columns is disabled because it would discard saved exam data"
    )
