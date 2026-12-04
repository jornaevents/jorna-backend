"""When a call's audio actually connected

Revision ID: 0099_call_connected_at
Revises: 0098_call_findings
Create Date: 2026-12-03

calls.connected_at: set when either browser reports the audio connected.
A call answered but never connected (the browsers couldn't reach each
other, or a tab closed mid-setup) now ends after two minutes instead of
staying live for four hours and blocking new calls in the chat (DECISIONS
#66).
"""
import sqlalchemy as sa

from alembic import op

revision = "0099_call_connected_at"
down_revision = "0098_call_findings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("calls") as batch:
        batch.add_column(sa.Column("connected_at", sa.DateTime, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("calls") as batch:
        batch.drop_column("connected_at")
