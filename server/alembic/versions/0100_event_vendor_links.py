"""Persist the client event on direct inquiries and contracts.

Revision ID: 0100_event_vendor_links
Revises: 0099_call_connected_at
"""

import sqlalchemy as sa
from alembic import op

revision = "0100_event_vendor_links"
down_revision = "0099_call_connected_at"
branch_labels = None
depends_on = None


def backfill(connection) -> None:
    """Use the client's exact event start date only when it identifies one event."""
    connection.execute(sa.text("""
        WITH unique_events AS (
            SELECT user_id, date_iso, MIN(event_id) AS event_id
            FROM events WHERE date_iso LIKE '____-__-__'
            GROUP BY user_id, date_iso HAVING COUNT(*) = 1
        )
        UPDATE leads SET event_id = matches.event_id
        FROM unique_events AS matches
        WHERE leads.event_id IS NULL AND leads.source = 'inquiry_form'
          AND leads.user_id = matches.user_id AND leads.event_date_iso = matches.date_iso
    """))
    connection.execute(sa.text("""
        WITH unique_events AS (
            SELECT user_id, date_iso, MIN(event_id) AS event_id
            FROM events WHERE date_iso LIKE '____-__-__'
            GROUP BY user_id, date_iso HAVING COUNT(*) = 1
        )
        UPDATE bookings SET event_id = matches.event_id
        FROM unique_events AS matches
        WHERE bookings.event_id IS NULL AND bookings.bundle_id IS NULL
          AND bookings.contract_token IS NOT NULL
          AND bookings.user_id = matches.user_id AND bookings.date_iso = matches.date_iso
    """))


def upgrade() -> None:
    for table in ("leads", "bookings"):
        with op.batch_alter_table(table) as batch:
            batch.add_column(sa.Column("event_id", sa.String(36), nullable=True))
            batch.create_foreign_key(
                f"fk_{table}_event_id", "events", ["event_id"], ["event_id"], ondelete="SET NULL",
            )
        op.create_index(f"ix_{table}_event_id", table, ["event_id"])
    backfill(op.get_bind())


def downgrade() -> None:
    for table in ("bookings", "leads"):
        op.drop_index(f"ix_{table}_event_id", table_name=table)
        with op.batch_alter_table(table) as batch:
            batch.drop_constraint(f"fk_{table}_event_id", type_="foreignkey")
            batch.drop_column("event_id")
