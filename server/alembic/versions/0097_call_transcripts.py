"""Call recordings and transcripts

Revision ID: 0097_call_transcripts
Revises: 0096_calls
Create Date: 2026-12-03

Step 3 of voice calls (DECISIONS #63).

- calls.transcript_status (none / pending / done / failed / deleted), with
  the job's attempts and next try, and when each side finished uploading.
- call_recording_chunks: pieces of each person's own recording, and where
  the audio waits. Deleted with the audio once the call is transcribed.
- call_transcript_segments: numbered, speaker-labelled lines. Seen by
  neither app, and deleted each time a contract version is sent in the thread.
"""
import sqlalchemy as sa

from alembic import op

revision = "0097_call_transcripts"
down_revision = "0096_calls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("calls") as batch:
        batch.add_column(sa.Column("transcript_status", sa.String(16), nullable=False, server_default="none"))
        batch.add_column(sa.Column("transcript_attempts", sa.Integer, nullable=False, server_default="0"))
        batch.add_column(sa.Column("transcript_next_at", sa.DateTime, nullable=True))
        batch.add_column(sa.Column("caller_upload_done_at", sa.DateTime, nullable=True))
        batch.add_column(sa.Column("callee_upload_done_at", sa.DateTime, nullable=True))
    op.create_table(
        "call_recording_chunks",
        sa.Column("chunk_id", sa.String(36), primary_key=True),
        sa.Column("call_id", sa.String(36), sa.ForeignKey("calls.call_id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.user_id"), nullable=False),
        sa.Column("seq", sa.Integer, nullable=False),
        sa.Column("started_at_ms", sa.BigInteger, nullable=False),
        sa.Column("storage_path", sa.String(255), nullable=False),
        sa.Column("size_bytes", sa.Integer, nullable=False),
        sa.Column("content_type", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime, nullable=False),
        sa.UniqueConstraint("call_id", "user_id", "seq", name="uq_call_chunk"),
    )
    op.create_index("ix_call_recording_chunks_call_id", "call_recording_chunks", ["call_id"])
    op.create_table(
        "call_transcript_segments",
        sa.Column("segment_id", sa.String(36), primary_key=True),
        sa.Column("call_id", sa.String(36), sa.ForeignKey("calls.call_id", ondelete="CASCADE"), nullable=False),
        sa.Column("line", sa.Integer, nullable=False),
        sa.Column("speaker_user_id", sa.String(36), nullable=False),
        sa.Column("start_ms", sa.Integer, nullable=False),
        sa.Column("end_ms", sa.Integer, nullable=False),
        sa.Column("text", sa.Text, nullable=False),
        sa.UniqueConstraint("call_id", "line", name="uq_call_segment_line"),
    )
    op.create_index("ix_call_transcript_segments_call_id", "call_transcript_segments", ["call_id"])


def downgrade() -> None:
    op.drop_index("ix_call_transcript_segments_call_id", table_name="call_transcript_segments")
    op.drop_table("call_transcript_segments")
    op.drop_index("ix_call_recording_chunks_call_id", table_name="call_recording_chunks")
    op.drop_table("call_recording_chunks")
    with op.batch_alter_table("calls") as batch:
        batch.drop_column("callee_upload_done_at")
        batch.drop_column("caller_upload_done_at")
        batch.drop_column("transcript_next_at")
        batch.drop_column("transcript_attempts")
        batch.drop_column("transcript_status")
