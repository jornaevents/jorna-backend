"""Audio calls in a vendor–client chat

Revision ID: 0096_calls
Revises: 0095_conversation_event
Create Date: 2026-12-03

Step 1 of voice calls (DECISIONS #62). The audio goes browser to browser; the
server keeps a record of each call and each person's answer to recording.

- calls: one row per call in a thread: who called whom, ringing / live /
  ended / declined / missed, whether both agreed to recording, the call card's
  message, and when it was answered and ended.
- call_consents: one row per person per call: agreed or declined, when, and
  which consent wording they saw.
"""
import sqlalchemy as sa

from alembic import op

revision = "0096_calls"
down_revision = "0095_conversation_event"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "calls",
        sa.Column("call_id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("conversations.conversation_id"), nullable=False),
        sa.Column("caller_user_id", sa.String(36), sa.ForeignKey("users.user_id"), nullable=False),
        sa.Column("callee_user_id", sa.String(36), sa.ForeignKey("users.user_id"), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="ringing"),
        sa.Column("recording", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("message_id", sa.String(36), nullable=True),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.Column("answered_at", sa.DateTime, nullable=True),
        sa.Column("ended_at", sa.DateTime, nullable=True),
        sa.Column("ended_by_user_id", sa.String(36), nullable=True),
    )
    op.create_index("ix_calls_conversation_id", "calls", ["conversation_id"])
    op.create_table(
        "call_consents",
        sa.Column("consent_id", sa.String(36), primary_key=True),
        sa.Column("call_id", sa.String(36), sa.ForeignKey("calls.call_id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.user_id"), nullable=False),
        sa.Column("agreed", sa.Boolean, nullable=False),
        sa.Column("consent_version", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("call_id", "user_id", name="uq_call_consent"),
    )
    op.create_index("ix_call_consents_call_id", "call_consents", ["call_id"])


def downgrade() -> None:
    op.drop_index("ix_call_consents_call_id", table_name="call_consents")
    op.drop_table("call_consents")
    op.drop_index("ix_calls_conversation_id", table_name="calls")
    op.drop_table("calls")
