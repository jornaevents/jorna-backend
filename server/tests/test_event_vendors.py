"""Event-linked inquiries, contracts, and the client's vendor overview."""

from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import sqlalchemy as sa

from app.db.models import Booking, Bundle, Lead
from app.limiter import limiter
from app.services import contract_service, conversation_service
from tests.test_conversation_events import _booking, _bundle, _event, world  # noqa: F401
from tests.test_api import client, make_auth_headers


def _inquire(world, event_id, day):
    return client.post(
        f"/vendors/{world['caterer'].vendor_id}/inquiries",
        headers=make_auth_headers(world["host"]),
        json={
            "event_id": event_id, "event_date_iso": day, "event_type": "Sangeet",
            "event_location": "Edison, NJ", "phone": "732-555-0100", "service_id": world["menu"].service_id,
        },
    )


def _vendors(world, event=None, user=None):
    event = event or world["wedding"]
    return client.get(f"/events/{event.event_id}/vendors", headers=make_auth_headers(user or world["host"]))


def test_inquiry_stays_with_its_event_through_contract(world, monkeypatch):
    db, event, birthday = world["db"], world["wedding"], world["birthday"]
    event.services_needed = ["catering", "photography"]
    world["host"].email_verified_at = datetime.now(timezone.utc)
    db.commit()
    monkeypatch.setattr(limiter, "enabled", False)
    monkeypatch.setattr("app.services.inquiry_service.send_email", lambda **_: {"success": True})
    monkeypatch.setattr(contract_service, "send_email", lambda **_: {"success": True})
    pick = _booking(world, bundle=_bundle(db, world["host"], event))
    pick.contract_token = pick.contract_status = None
    pick.status = "pending"
    bundle = db.get(Bundle, pick.bundle_id)
    bundle.status = "draft"
    db.commit()

    assert _vendors(world, user=world["other"]).status_code == 404
    others_event = _event(db, world["other"], "Other client's event", event.date_iso)
    denied = _inquire(world, others_event.event_id, others_event.date_iso)
    assert denied.status_code == 404, denied.text
    assert _vendors(world).json()["vendors"][0]["next_action"]["kind"] == "send_inquiry"
    first = _inquire(world, event.event_id, event.date_iso)
    assert first.status_code == 201, first.text
    second = _inquire(world, birthday.event_id, birthday.date_iso)
    assert second.status_code == 201, second.text
    unassigned = _inquire(world, None, event.date_iso)
    assert unassigned.status_code == 201, unassigned.text
    assert unassigned.json()["conversation_id"] not in (first.json()["conversation_id"], second.json()["conversation_id"])

    lead = db.query(Lead).filter_by(user_id=world["host"].user_id, event_id=event.event_id).one()
    birthday_lead = db.query(Lead).filter_by(user_id=world["host"].user_id, event_id=birthday.event_id).one()
    assert db.query(Lead).filter_by(user_id=world["host"].user_id, event_id=None).count() == 1
    assert lead.conversation_id == first.json()["conversation_id"]
    assert lead.conversation_id != birthday_lead.conversation_id

    def wedding_vendor():
        result = _vendors(world).json()
        assert result["open_categories"] == ["photography"]
        assert len(result["vendors"]) == 1
        row = result["vendors"][0]
        assert row["plan_booking_id"] == pick.booking_id
        return row

    assert wedding_vendor()["next_action"] is None
    conversation_service.send_group_message(
        conversation_id=lead.conversation_id, content="Yes, we're free",
        caller_user_id=world["caterer_user"].user_id, db=db,
    )
    assert wedding_vendor()["next_action"]["kind"] == "reply"
    conversation_service.send_group_message(
        conversation_id=lead.conversation_id, content="Thanks!",
        caller_user_id=world["host"].user_id, db=db,
    )
    assert wedding_vendor()["next_action"] is None

    contract = contract_service.convert_lead(
        lead_id=lead.lead_id, caller_user_id=world["caterer_user"].user_id, db=db,
        service_id=world["menu"].service_id, date_iso=event.date_iso, date_end=None,
        time_start="10:00", time_end="18:00", location="Edison, NJ", amount_cents=250000,
        deposit_percent=50, draft=True,
    )
    assert contract["event_id"] == event.event_id
    assert wedding_vendor()["stage"] == "inquiry"
    assert wedding_vendor()["booking_id"] is None

    booking = db.get(Booking, contract["booking_id"])
    contract_service.send_contract(booking_id=booking.booking_id, caller_user_id=world["caterer_user"].user_id, db=db)
    assert wedding_vendor()["stage"] == "negotiation"
    assert wedding_vendor()["next_action"]["kind"] == "review_contract"
    assert _vendors(world, birthday).json()["vendors"][0]["lead_id"] == birthday_lead.lead_id

    now = datetime.now(timezone.utc)
    booking.client_signed_at = now
    booking.contract_status = "awaiting_vendor"
    db.commit()
    assert wedding_vendor()["stage"] == "negotiation"
    assert wedding_vendor()["next_action"] is None

    booking.signed_at = now
    booking.contract_status = "signed"
    db.commit()
    assert wedding_vendor()["stage"] == "booked"
    assert wedding_vendor()["next_action"]["amount_cents"] == 125000
    assert _vendors(world).json()["committed_cents"] == 250000
    booking.deposit_marked_paid_at = now
    db.commit()
    assert wedding_vendor()["next_action"] is None


def test_contract_from_an_event_chat_appears_without_a_plan_or_lead(world, monkeypatch):
    db, event = world["db"], world["wedding"]
    monkeypatch.setattr(contract_service, "send_email", lambda **_: {"success": True})
    thread = conversation_service.open_enquiry(
        vendor_id=world["caterer"].vendor_id, content="Can we check your availability?",
        caller_user_id=world["host"].user_id, event_id=event.event_id, db=db,
    )
    contract = contract_service.create_contract(
        vendor_id=world["caterer"].vendor_id, caller_user_id=world["caterer_user"].user_id,
        conversation_id=thread["conversation_id"], service_id=world["menu"].service_id,
        date_iso=event.date_iso, date_end=None, time_start="10:00", time_end="18:00",
        location="Edison, NJ", amount_cents=250000, db=db,
    )
    assert contract["event_id"] == event.event_id
    row, = _vendors(world).json()["vendors"]
    assert row["booking_id"] == contract["booking_id"]
    assert row["conversation_id"] == thread["conversation_id"]
    assert row["stage"] == "negotiation"

    booking = db.get(Booking, contract["booking_id"])
    booking.status = "rejected"
    db.commit()
    assert _vendors(world).json()["vendors"] == []


def test_backfill_matches_only_unique_owner_and_exact_date():
    path = Path(__file__).resolve().parents[1] / "alembic/versions/0104_event_vendor_links.py"
    spec = spec_from_file_location("event_vendor_links", path)
    migration = module_from_spec(spec)
    spec.loader.exec_module(migration)
    engine = sa.create_engine("sqlite://")
    with engine.begin() as db:
        db.exec_driver_sql("CREATE TABLE events (event_id, user_id, date_iso)")
        db.exec_driver_sql("CREATE TABLE leads (lead_id, event_id, user_id, event_date_iso, source)")
        db.exec_driver_sql("CREATE TABLE bookings (booking_id, event_id, user_id, date_iso, bundle_id, contract_token)")
        db.exec_driver_sql("""
            INSERT INTO events VALUES ('a', 'alice', '2031-01-01'), ('b', 'bob', '2031-01-01'),
               ('c', 'alice', '2031-02-01'), ('d', 'alice', '2031-02-01')
        """)
        db.exec_driver_sql("""
            INSERT INTO leads VALUES (1, NULL, 'alice', '2031-01-01', 'inquiry_form'),
               (2, NULL, 'alice', '2031-02-01', 'inquiry_form'), (3, NULL, 'eve', '2031-01-01', 'inquiry_form'),
               (4, 'c', 'alice', '2031-01-01', 'inquiry_form'), (5, NULL, 'alice', '2031-01-01', 'manual')
        """)
        db.exec_driver_sql("""
            INSERT INTO bookings VALUES (1, NULL, 'bob', '2031-01-01', NULL, 'token'),
               (2, NULL, 'alice', '2031-02-01', NULL, 'token'), (3, NULL, 'alice', '2031-01-01', 'plan', 'token'),
               (4, NULL, NULL, '2031-01-01', NULL, 'token'), (5, 'c', 'alice', '2031-01-01', NULL, 'token')
        """)
        migration.backfill(db)
        migration.backfill(db)
        assert db.exec_driver_sql("SELECT event_id FROM leads ORDER BY lead_id").scalars().all() == [
            "a", None, None, "c", None,
        ]
        assert db.exec_driver_sql("SELECT event_id FROM bookings ORDER BY booking_id").scalars().all() == [
            "b", None, None, None, "c",
        ]


def test_a_draft_stays_private_and_claims_no_lead_for_another_event(world, monkeypatch):
    db, event, birthday = world["db"], world["wedding"], world["birthday"]
    world["host"].email_verified_at = datetime.now(timezone.utc)
    db.commit()
    monkeypatch.setattr(limiter, "enabled", False)
    monkeypatch.setattr("app.services.inquiry_service.send_email", lambda **_: {"success": True})
    monkeypatch.setattr(contract_service, "send_email", lambda **_: {"success": True})
    assert _inquire(world, birthday.event_id, birthday.date_iso).status_code == 201
    birthday_lead = db.query(Lead).filter_by(user_id=world["host"].user_id, event_id=birthday.event_id).one()

    thread = conversation_service.open_enquiry(
        vendor_id=world["caterer"].vendor_id, content="Wedding catering?",
        caller_user_id=world["host"].user_id, event_id=event.event_id, db=db,
    )
    contract = contract_service.create_contract(
        vendor_id=world["caterer"].vendor_id, caller_user_id=world["caterer_user"].user_id,
        conversation_id=thread["conversation_id"], service_id=world["menu"].service_id,
        date_iso=event.date_iso, date_end=None, time_start="10:00", time_end="18:00",
        location="Edison, NJ", amount_cents=250000, draft=True, db=db,
    )
    # The vendor's unsent draft isn't shown to the client.
    assert _vendors(world).json()["vendors"] == []

    contract_service.send_contract(
        booking_id=contract["booking_id"], caller_user_id=world["caterer_user"].user_id, db=db,
    )
    db.refresh(birthday_lead)
    # Same client and vendor, but the wedding's contract isn't the birthday's lead.
    assert birthday_lead.converted_booking_id is None and birthday_lead.status != "won"
