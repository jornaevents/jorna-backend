"""Contacted and Booked outside Jorna on the event board (DECISIONS #77, PR 5a)."""
import uuid
from datetime import datetime, timezone

import pytest

from app.db.models import Booking, Bundle, Event, OutsideBooking
from app.limiter import limiter
from tests.test_api import TestingSessionLocal, client, make_auth_headers
from tests.test_directory_listings import _admin, _live_listing, _user


@pytest.fixture
def no_limits():
    limiter.enabled = False
    yield
    limiter.enabled = True


@pytest.fixture
def setup(no_limits):
    host = _user("obhost")
    db = TestingSessionLocal()
    event = Event(user_id=host.user_id, name="Wedding", date_iso="2027-06-12", location="Edison, NJ",
                  services_needed=["catering", "photography"])
    db.add(event); db.commit(); db.refresh(event); db.expunge(event); db.close()
    admin = _admin()
    listing, pkg, _ = _live_listing(admin)
    yield {"host": host, "headers": make_auth_headers(host), "event": event, "listing": listing, "pkg": pkg, "admin": admin}
    client.patch(f"/admin/listings/{listing['vendor_id']}", json={"hidden": True}, headers=admin)


def _board(s):
    resp = client.get(f"/events/{s['event'].event_id}/vendors", headers=s["headers"])
    assert resp.status_code == 200, resp.text
    return resp.json()


def _url(s, suffix=""):
    return f"/events/{s['event'].event_id}/outside-bookings{suffix}"


def test_contact_then_mark_booked_fills_the_slot_and_the_total(setup):
    s = setup
    vid = s["listing"]["vendor_id"]
    assert _board(s)["vendors"] == []

    # Contacting the caterer from the event puts them in Inquiry, as Contacted.
    client.post(f"/vendors/{vid}/contact", json={"event_id": s["event"].event_id, "surface": "event_board"}, headers=s["headers"])
    board = _board(s)
    [row] = board["vendors"]
    assert (row["stage"], row["source"], row["label"], row["category"]) == ("inquiry", "contacted", "Contacted", "catering")
    assert row["next_action"] == {"kind": "contact", "vendor_id": vid}
    assert row["listing_type"] == "directory"
    assert board["open_categories"] == ["photography"]

    # Booked at $8,000: the same row moves to Booked and the total goes up.
    made = client.post(_url(s), json={"vendor_id": vid, "price_cents": 800000, "note": "Deposit paid"}, headers=s["headers"])
    assert made.status_code == 201, made.text
    assert made.json()["service_key"] == "catering"
    board = _board(s)
    [row] = board["vendors"]
    assert (row["stage"], row["source"], row["note"]) == ("booked", "outside", "Deposit paid")
    assert row["price"]["amount_cents"] == 800000
    assert board["committed_cents"] == 800000
    assert board["booked_category_count"] == 1

    # A photographer not on Jorna at all, typed in by name.
    photo = client.post(_url(s), json={"vendor_name": "Lens & Co", "service_key": "photography", "price_cents": 450000},
                        headers=s["headers"]).json()
    board = _board(s)
    assert board["open_categories"] == []
    assert board["committed_cents"] == 1250000
    named = next(r for r in board["vendors"] if r["vendor_name"] == "Lens & Co")
    assert (named["stage"], named["vendor_id"], named["category"]) == ("booked", None, "photography")

    # Change the price, then take it off.
    changed = client.patch(_url(s, f"/{photo['outside_booking_id']}"), json={"price_cents": 500000}, headers=s["headers"])
    assert changed.json()["price_cents"] == 500000
    assert _board(s)["committed_cents"] == 1300000
    assert client.delete(_url(s, f"/{photo['outside_booking_id']}"), headers=s["headers"]).status_code == 204
    assert _board(s)["committed_cents"] == 800000
    assert [b["vendor_name"] for b in client.get(_url(s), headers=s["headers"]).json()] == [s["listing"]["business_name"]]


def test_only_the_event_owner_and_only_directory_listings(setup):
    s = setup
    stranger = make_auth_headers(_user("obstranger"))
    assert client.post(_url(s), json={"vendor_name": "X", "service_key": "dj"}, headers=stranger).status_code == 404
    assert client.get(_url(s), headers=stranger).status_code == 404
    assert client.post(_url(s), json={"service_key": "dj"}, headers=s["headers"]).status_code == 400
    assert client.post(_url(s), json={"vendor_name": "X", "service_key": "nope"}, headers=s["headers"]).status_code == 400

    member = _user("obmember")
    made = client.post("/vendors", json={"business_name": f"M {uuid.uuid4().hex[:6]}", "category": "music_entertainment", "bio": "DJ"},
                       headers=make_auth_headers(member)).json()
    assert client.post(_url(s), json={"vendor_id": made["vendor_id"]}, headers=s["headers"]).status_code == 409


def test_a_directory_plan_pick_asks_for_contact_not_an_inquiry(setup):
    s = setup
    db = TestingSessionLocal()
    now = datetime.now(timezone.utc)
    bundle = Bundle(user_id=s["host"].user_id, name="Plan", status="draft", event_id=s["event"].event_id,
                    created_at=now, updated_at=now)
    db.add(bundle); db.commit()
    db.add(Booking(
        user_id=s["host"].user_id, vendor_id=s["listing"]["vendor_id"], service_id=s["pkg"]["service_id"],
        time_start="10:00", time_end="18:00", location="Hall", date_iso="2027-06-12", status="pending",
        bundle_id=bundle.bundle_id, created_at=now,
    ))
    db.commit(); db.close()
    [row] = _board(s)["vendors"]
    assert row["source"] == "plan_pick"
    assert row["next_action"] == {"kind": "contact", "vendor_id": s["listing"]["vendor_id"]}


def test_deleting_the_event_takes_its_outside_bookings(setup):
    s = setup
    client.post(_url(s), json={"vendor_name": "Lens & Co", "service_key": "photography"}, headers=s["headers"])
    from app.services.event_service import delete_event
    db = TestingSessionLocal()
    delete_event(user_id=s["host"].user_id, event_id=s["event"].event_id, db=db)
    assert db.query(OutsideBooking).filter(OutsideBooking.event_id == s["event"].event_id).count() == 0
    db.close()
