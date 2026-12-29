"""Directory listings: vendors Jorna lists before they join (DECISIONS #77).

Revision ID: 0106_directory_listings
Revises: 0105_vendor_overlapping_bookings
"""

import sqlalchemy as sa
from alembic import op

revision = "0106_directory_listings"
down_revision = "0105_vendor_overlapping_bookings"
branch_labels = None
depends_on = None

COLUMNS = [
    ("public_phone", sa.String(50)),
    ("public_email", sa.String(255)),
    ("website_url", sa.String(512)),
    ("latitude", sa.Float()),
    ("longitude", sa.Float()),
    ("hidden_at", sa.DateTime()),
    ("admin_notes", sa.Text()),
    ("info_checked_on", sa.String(10)),
    ("sources", sa.JSON()),
    ("metro", sa.String(40)),
]


def upgrade() -> None:
    # Every existing vendor signed up themselves, so the default is "member".
    op.add_column(
        "vendors",
        sa.Column("listing_type", sa.String(20), nullable=False, server_default="member"),
    )
    for name, type_ in COLUMNS:
        op.add_column("vendors", sa.Column(name, type_, nullable=True))
    with op.batch_alter_table("vendors") as batch:
        batch.create_check_constraint(
            "ck_vendors_listing_type", "listing_type IN ('member', 'directory')"
        )


def downgrade() -> None:
    with op.batch_alter_table("vendors") as batch:
        batch.drop_constraint("ck_vendors_listing_type", type_="check")
    for name, _ in reversed(COLUMNS):
        op.drop_column("vendors", name)
    op.drop_column("vendors", "listing_type")
