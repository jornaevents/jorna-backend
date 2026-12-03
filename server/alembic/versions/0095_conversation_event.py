"""A conversation belongs to an event

Revision ID: 0095_conversation_event
Revises: 0094_lead_times
Create Date: 2026-12-03

The client's Messages groups chats by event, then by category (DECISIONS
#61). Nothing on a conversation said which event it was about: a plan's chat
could be traced through its plan, a booking's through the booking's plan, and
a question thread not at all. And a client who hired the same caterer for two
events had one thread for both, because enquiry threads were one per client
and vendor.

- conversations.event_id: the event the chat is about. NULL for a question
  asked before any event was named. SET NULL if the event is deleted.
- Backfilled from the plan for plan chats and booking threads, and for a
  question thread from the client's bookings with that vendor when those are
  all for one event.
- bookings.conversation_id: the thread a vendor wrote the contract in, so
  its card goes back there when the client has threads for two events.
  SET NULL when that thread is deleted (a plan or an account going).
- uq_conversations_enquiry becomes one question thread per client, vendor
  and event (an expression index so two NULL events still collide).
"""
import sqlalchemy as sa

from alembic import op

revision = "0095_conversation_event"
down_revision = "0094_lead_times"
branch_labels = None
depends_on = None


def upgrade() -> None:
    with op.batch_alter_table("conversations") as batch:
        batch.add_column(sa.Column("event_id", sa.String(36), nullable=True))
        batch.create_foreign_key(
            "fk_conversations_event_id", "events", ["event_id"], ["event_id"], ondelete="SET NULL"
        )
    op.create_index("ix_conversations_event_id", "conversations", ["event_id"])
    with op.batch_alter_table("bookings") as batch:
        batch.add_column(sa.Column("conversation_id", sa.String(36), nullable=True))
        batch.create_foreign_key(
            "fk_bookings_conversation_id", "conversations", ["conversation_id"], ["conversation_id"],
            ondelete="SET NULL",
        )

    op.execute(sa.text("""
        UPDATE conversations SET event_id = (
            SELECT b.event_id FROM bundles b WHERE b.bundle_id = conversations.bundle_id
        )
        WHERE bundle_id IS NOT NULL
    """))
    op.execute(sa.text("""
        UPDATE conversations SET event_id = (
            SELECT b.event_id FROM bookings bk JOIN bundles b ON b.bundle_id = bk.bundle_id
            WHERE bk.booking_id = conversations.booking_id
        )
        WHERE event_id IS NULL AND booking_id IS NOT NULL
    """))
    # Only when the answer is unambiguous: every booking this client has with
    # this vendor is for the same event.
    op.execute(sa.text("""
        UPDATE conversations SET event_id = (
            SELECT MIN(b.event_id) FROM bookings bk JOIN bundles b ON b.bundle_id = bk.bundle_id
            WHERE bk.user_id = conversations.client_user_id
              AND bk.vendor_id = conversations.vendor_id
              AND b.event_id IS NOT NULL
            HAVING COUNT(DISTINCT b.event_id) = 1
        )
        WHERE event_id IS NULL AND subject_type = 'enquiry'
          AND client_user_id IS NOT NULL AND vendor_id IS NOT NULL
    """))

    op.drop_index("uq_conversations_enquiry", table_name="conversations")
    op.create_index(
        "uq_conversations_enquiry",
        "conversations",
        ["vendor_id", "client_user_id", sa.text("coalesce(event_id, '')")],
        unique=True,
        sqlite_where=sa.text("subject_type = 'enquiry'"),
        postgresql_where=sa.text("subject_type = 'enquiry'"),
    )


def downgrade() -> None:
    op.drop_index("uq_conversations_enquiry", table_name="conversations")
    # Going back to one thread per pair: keep each pair's oldest question
    # thread as the enquiry and turn the rest into booking-less "direct"
    # threads the old index doesn't cover.
    op.execute(sa.text("""
        UPDATE conversations SET subject_type = 'booking'
        WHERE subject_type = 'enquiry' AND conversation_id NOT IN (
            SELECT MIN(c2.conversation_id) FROM conversations c2
            WHERE c2.subject_type = 'enquiry'
            GROUP BY c2.vendor_id, c2.client_user_id
        )
    """))
    op.create_index(
        "uq_conversations_enquiry",
        "conversations",
        ["vendor_id", "client_user_id"],
        unique=True,
        sqlite_where=sa.text("subject_type = 'enquiry'"),
        postgresql_where=sa.text("subject_type = 'enquiry'"),
    )
    with op.batch_alter_table("bookings") as batch:
        batch.drop_constraint("fk_bookings_conversation_id", type_="foreignkey")
        batch.drop_column("conversation_id")
    op.drop_index("ix_conversations_event_id", table_name="conversations")
    with op.batch_alter_table("conversations") as batch:
        batch.drop_constraint("fk_conversations_event_id", type_="foreignkey")
        batch.drop_column("event_id")
