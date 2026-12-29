"""Vendors a client booked outside Jorna (DECISIONS #77).

Revision ID: 0109_outside_bookings
Revises: 0108_listing_contacts
"""

import sqlalchemy as sa
from alembic import op

revision = "0109_outside_bookings"
down_revision = "0108_listing_contacts"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "outside_bookings",
        sa.Column("outside_booking_id", sa.String(36), primary_key=True),
        sa.Column("event_id", sa.String(36), sa.ForeignKey("events.event_id", ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.user_id", ondelete="CASCADE"), nullable=False),
        sa.Column("vendor_id", sa.String(36), sa.ForeignKey("vendors.vendor_id", ondelete="SET NULL"), nullable=True),
        sa.Column("vendor_name", sa.String(120), nullable=True),
        sa.Column("service_key", sa.String(50), nullable=False),
        sa.Column("price_cents", sa.Integer(), nullable=True),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )
    op.create_index("ix_outside_bookings_event_id", "outside_bookings", ["event_id"])
    op.create_index("ix_outside_bookings_user_id", "outside_bookings", ["user_id"])


def downgrade() -> None:
    op.drop_index("ix_outside_bookings_user_id", table_name="outside_bookings")
    op.drop_index("ix_outside_bookings_event_id", table_name="outside_bookings")
    op.drop_table("outside_bookings")
