"""Listing views, contact reveals, taps and owner requests (DECISIONS #77).

Revision ID: 0108_listing_contacts
Revises: 0107_listing_import
"""

import sqlalchemy as sa
from alembic import op

revision = "0108_listing_contacts"
down_revision = "0107_listing_import"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "listing_contacts",
        sa.Column("contact_id", sa.String(36), primary_key=True),
        sa.Column("vendor_id", sa.String(36), sa.ForeignKey("vendors.vendor_id", ondelete="CASCADE"), nullable=False),
        sa.Column("service_id", sa.String(36), nullable=True),
        sa.Column("user_id", sa.String(36), sa.ForeignKey("users.user_id", ondelete="SET NULL"), nullable=True),
        sa.Column("event_id", sa.String(36), nullable=True),
        sa.Column("visitor_id", sa.String(64), nullable=True),
        sa.Column("kind", sa.String(10), nullable=False),
        sa.Column("method", sa.String(20), nullable=True),
        sa.Column("surface", sa.String(20), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.CheckConstraint("kind IN ('view', 'reveal', 'tap')", name="ck_listing_contacts_kind"),
    )
    op.create_index("ix_listing_contacts_vendor_kind_created", "listing_contacts", ["vendor_id", "kind", "created_at"])
    op.create_index("ix_listing_contacts_user_id", "listing_contacts", ["user_id"])
    op.create_table(
        "listing_owner_requests",
        sa.Column("request_id", sa.String(36), primary_key=True),
        sa.Column("vendor_id", sa.String(36), sa.ForeignKey("vendors.vendor_id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(120), nullable=False),
        sa.Column("email", sa.String(255), nullable=False),
        sa.Column("phone", sa.String(50), nullable=True),
        sa.Column("action", sa.String(10), nullable=False),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("handled_at", sa.DateTime(), nullable=True),
        sa.CheckConstraint("action IN ('claim', 'remove')", name="ck_listing_owner_requests_action"),
    )
    op.create_index("ix_listing_owner_requests_vendor_id", "listing_owner_requests", ["vendor_id"])


def downgrade() -> None:
    op.drop_index("ix_listing_owner_requests_vendor_id", table_name="listing_owner_requests")
    op.drop_table("listing_owner_requests")
    op.drop_index("ix_listing_contacts_user_id", table_name="listing_contacts")
    op.drop_index("ix_listing_contacts_vendor_kind_created", table_name="listing_contacts")
    op.drop_table("listing_contacts")
