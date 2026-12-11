"""Addresses as street, city, state and ZIP; a function's guest count and pin

Revision ID: 0100_structured_addresses
Revises: 0099_call_connected_at
Create Date: 2026-12-05

Suggest vendors plan, PR 2a. Adds only nullable columns, so every existing
row stays as it is:

- event_functions: guest_count, address_line1/city/state/zip, latitude,
  longitude.
- vendors: address_line1/city/state/zip — where the vendor travels from,
  private to the vendor. Its pin goes on users.latitude/longitude.
- services: address_line1/city/state/zip — a venue package's address.
"""
import sqlalchemy as sa

from alembic import op

revision = "0100_structured_addresses"
down_revision = "0099_call_connected_at"
branch_labels = None
depends_on = None


def _address_columns() -> list[sa.Column]:
    return [
        sa.Column("address_line1", sa.String(200), nullable=True),
        sa.Column("address_city", sa.String(100), nullable=True),
        sa.Column("address_state", sa.String(2), nullable=True),
        sa.Column("address_zip", sa.String(10), nullable=True),
    ]


def upgrade() -> None:
    with op.batch_alter_table("event_functions") as batch:
        batch.add_column(sa.Column("guest_count", sa.Integer, nullable=True))
        for column in _address_columns():
            batch.add_column(column)
        batch.add_column(sa.Column("latitude", sa.Float, nullable=True))
        batch.add_column(sa.Column("longitude", sa.Float, nullable=True))
    for table in ("vendors", "services"):
        with op.batch_alter_table(table) as batch:
            for column in _address_columns():
                batch.add_column(column)


def downgrade() -> None:
    names = ["address_line1", "address_city", "address_state", "address_zip"]
    for table in ("vendors", "services"):
        with op.batch_alter_table(table) as batch:
            for name in names:
                batch.drop_column(name)
    with op.batch_alter_table("event_functions") as batch:
        for name in ["longitude", "latitude", *reversed(names), "guest_count"]:
            batch.drop_column(name)
