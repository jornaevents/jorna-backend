"""Suggestion runs

Revision ID: 0103_suggestion_runs
Revises: 0102_vibe_board
Create Date: 2026-12-05

Suggest vendors plan, PR 4: a log of each run — what was asked, what was
shown, and what the client added or took off.
"""
import sqlalchemy as sa

from alembic import op

revision = "0103_suggestion_runs"
down_revision = "0102_vibe_board"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "suggestion_runs",
        sa.Column("run_id", sa.String(36), primary_key=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_id", sa.String(36), nullable=False),
        sa.Column("function_id", sa.String(36), nullable=False),
        sa.Column("inputs", sa.JSON, nullable=False),
        sa.Column("shown", sa.JSON, nullable=False),
        sa.Column("actions", sa.JSON, nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_suggestion_runs_user_id", "suggestion_runs", ["user_id"])
    op.create_index("ix_suggestion_runs_event_id", "suggestion_runs", ["event_id"])


def downgrade() -> None:
    op.drop_index("ix_suggestion_runs_event_id", "suggestion_runs")
    op.drop_index("ix_suggestion_runs_user_id", "suggestion_runs")
    op.drop_table("suggestion_runs")
