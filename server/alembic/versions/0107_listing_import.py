"""Directory listing import: price sources, typical prices, review flags (DECISIONS #77).

Revision ID: 0107_listing_import
Revises: 0106_directory_listings
"""

import sqlalchemy as sa
from alembic import op

revision = "0107_listing_import"
down_revision = "0106_directory_listings"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Every existing package's price is its vendor's own.
    op.add_column(
        "services",
        sa.Column("price_source", sa.String(20), nullable=False, server_default="vendor"),
    )
    op.add_column("services", sa.Column("price_checked_on", sa.String(10), nullable=True))
    op.add_column("services", sa.Column("price_low", sa.Float(), nullable=True))
    op.add_column("services", sa.Column("price_high", sa.Float(), nullable=True))
    with op.batch_alter_table("services") as batch:
        batch.create_check_constraint(
            "ck_services_price_source",
            "price_source IN ('vendor', 'published', 'typical', 'on_request')",
        )
    op.add_column("vendors", sa.Column("review_flags", sa.JSON(), nullable=True))
    op.create_table(
        "typical_prices",
        sa.Column("typical_price_id", sa.String(36), primary_key=True),
        sa.Column("metro", sa.String(40), nullable=False),
        sa.Column("service_key", sa.String(50), nullable=False),
        sa.Column("price_unit", sa.String(20), nullable=False, server_default="event"),
        sa.Column("low", sa.Float(), nullable=False),
        sa.Column("high", sa.Float(), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("metro", "service_key", name="uq_typical_prices_metro_service"),
    )


def downgrade() -> None:
    op.drop_table("typical_prices")
    op.drop_column("vendors", "review_flags")
    with op.batch_alter_table("services") as batch:
        batch.drop_constraint("ck_services_price_source", type_="check")
    for name in ("price_high", "price_low", "price_checked_on", "price_source"):
        op.drop_column("services", name)
