"""Contract findings from call transcripts

Revision ID: 0098_call_findings
Revises: 0097_call_transcripts
Create Date: 2026-12-03

Step 5 of voice calls (DECISIONS #64).

- calls.findings_status (none / pending / done / failed), with the job's
  attempts and next try.
- call_findings: details found in a thread's transcripts (field, value, the
  package or add-on it names, agreed or proposed, who said it, the lines it
  rests on), plus open questions. Replaced whole on each run; deleted with the
  transcripts when a contract version is sent.
"""
import sqlalchemy as sa

from alembic import op

revision = "0098_call_findings"
down_revision = "0097_call_transcripts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("calls") as batch:
        batch.add_column(sa.Column("findings_status", sa.String(16), nullable=False, server_default="none"))
        batch.add_column(sa.Column("findings_attempts", sa.Integer, nullable=False, server_default="0"))
        batch.add_column(sa.Column("findings_next_at", sa.DateTime, nullable=True))
    op.create_table(
        "call_findings",
        sa.Column("finding_id", sa.String(36), primary_key=True),
        sa.Column("conversation_id", sa.String(36), sa.ForeignKey("conversations.conversation_id"), nullable=False),
        sa.Column("field", sa.String(32), nullable=False),
        sa.Column("value", sa.Text, nullable=False),
        sa.Column("ref_id", sa.String(36), nullable=True),
        sa.Column("status", sa.String(24), nullable=False),
        sa.Column("said_by", sa.String(8), nullable=False),
        sa.Column("cites", sa.JSON, nullable=False),
        sa.Column("model", sa.String(120), nullable=False),
        sa.Column("prompt_version", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
    )
    op.create_index("ix_call_findings_conversation_id", "call_findings", ["conversation_id"])


def downgrade() -> None:
    op.drop_index("ix_call_findings_conversation_id", table_name="call_findings")
    op.drop_table("call_findings")
    with op.batch_alter_table("calls") as batch:
        batch.drop_column("findings_next_at")
        batch.drop_column("findings_attempts")
        batch.drop_column("findings_status")
