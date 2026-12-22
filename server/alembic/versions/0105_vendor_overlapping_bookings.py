"""Let a vendor take overlapping bookings (a venue with several halls).

Revision ID: 0105_vendor_overlapping_bookings
Revises: 0104_event_vendor_links
"""

import sqlalchemy as sa
from alembic import op

revision = "0105_vendor_overlapping_bookings"
down_revision = "0104_event_vendor_links"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "vendors",
        sa.Column("allows_overlapping_bookings", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    op.drop_column("vendors", "allows_overlapping_bookings")
