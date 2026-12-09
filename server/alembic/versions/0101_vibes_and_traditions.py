"""Vibe words and traditions

Revision ID: 0101_vibes_and_traditions
Revises: 0100_structured_addresses
Create Date: 2026-12-05

Suggest vendors plan, PR 2b. Adds nullable JSON lists:

- vendors.vibes, vendors.traditions
- services.vibes — filled from each package's single `vibe`, which stays as
  the first of them.
- events.traditions
"""
import sqlalchemy as sa

from alembic import op

revision = "0101_vibes_and_traditions"
down_revision = "0100_structured_addresses"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("vendors") as batch:
        batch.add_column(sa.Column("vibes", sa.JSON, nullable=True))
        batch.add_column(sa.Column("traditions", sa.JSON, nullable=True))
    with op.batch_alter_table("services") as batch:
        batch.add_column(sa.Column("vibes", sa.JSON, nullable=True))
    with op.batch_alter_table("events") as batch:
        batch.add_column(sa.Column("traditions", sa.JSON, nullable=True))

    services = sa.table(
        "services", sa.column("service_id", sa.String), sa.column("vibe", sa.String), sa.column("vibes", sa.JSON),
    )
    conn = op.get_bind()
    rows = conn.execute(sa.select(services.c.service_id, services.c.vibe).where(services.c.vibe.isnot(None)))
    for service_id, vibe in rows.fetchall():
        conn.execute(services.update().where(services.c.service_id == service_id).values(vibes=[vibe]))


def downgrade() -> None:
    with op.batch_alter_table("events") as batch:
        batch.drop_column("traditions")
    with op.batch_alter_table("services") as batch:
        batch.drop_column("vibes")
    with op.batch_alter_table("vendors") as batch:
        batch.drop_column("traditions")
        batch.drop_column("vibes")
