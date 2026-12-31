"""Claim links for directory listings (DECISIONS #78).

Revision ID: 0110_listing_claims
Revises: 0109_outside_bookings
"""

import sqlalchemy as sa
from alembic import op

revision = "0110_listing_claims"
down_revision = "0109_outside_bookings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("vendors", sa.Column("claimed_at", sa.DateTime(), nullable=True))
    op.create_table(
        "listing_claims",
        sa.Column("claim_id", sa.String(36), primary_key=True),
        sa.Column("vendor_id", sa.String(36), sa.ForeignKey("vendors.vendor_id", ondelete="CASCADE"), nullable=False),
        sa.Column("token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("email", sa.String(255), nullable=True),
        sa.Column(
            "request_id", sa.String(36),
            sa.ForeignKey("listing_owner_requests.request_id", ondelete="SET NULL"), nullable=True,
        ),
        sa.Column("created_by", sa.String(36), sa.ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("expires_at", sa.DateTime(), nullable=False),
        sa.Column("revoked_at", sa.DateTime(), nullable=True),
        sa.Column("claimed_at", sa.DateTime(), nullable=True),
        sa.Column("claimed_by", sa.String(36), sa.ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True),
    )
    op.create_index("ix_listing_claims_vendor_id", "listing_claims", ["vendor_id"])


def downgrade() -> None:
    op.drop_index("ix_listing_claims_vendor_id", table_name="listing_claims")
    op.drop_table("listing_claims")
    op.drop_column("vendors", "claimed_at")
