"""The vibe board

Revision ID: 0102_vibe_board
Revises: 0101_vibes_and_traditions
Create Date: 2026-12-05

Suggest vendors plan, PR 3: vibe_board_images, the photos a client hearts,
each tagged with 1–3 vibe words, and events.vibe_picks, the ones they
hearted. The photos are loaded by scripts/seed_vibe_board.py, not here.
"""
import sqlalchemy as sa

from alembic import op

revision = "0102_vibe_board"
down_revision = "0101_vibes_and_traditions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "vibe_board_images",
        sa.Column("image_id", sa.String(36), primary_key=True),
        sa.Column("image_url", sa.String(1000), nullable=False, unique=True),
        sa.Column("words", sa.JSON, nullable=False),
        sa.Column("credit", sa.String(200), nullable=True),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.true()),
    )
    with op.batch_alter_table("events") as batch:
        batch.add_column(sa.Column("vibe_picks", sa.JSON, nullable=True))


def downgrade() -> None:
    with op.batch_alter_table("events") as batch:
        batch.drop_column("vibe_picks")
    op.drop_table("vibe_board_images")
