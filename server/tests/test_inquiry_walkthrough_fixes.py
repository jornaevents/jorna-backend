"""What the 2026-12-22 staging walkthrough found an inquiry losing: the time
and the value on the vendor's lead (#2, #3), a venue's client asked where the
event is (#5), the package's capacity (#6), and an inquiry that belonged to
no event, so My Events stayed empty (#9)."""

from app.db.models import Event, Lead, Service, Vendor
from tests.test_api import TestingSessionLocal, client
from tests.test_api import make_auth_headers
from tests.test_public_inquiries import (  # noqa: F401 — _isolate and emails are fixtures
    _client,
    _created,
    _isolate,
    _leads,
    _send,
    _user,
    emails,
)


def _venue(price=4500.0, unit="event", capacity=250) -> dict:
    user = _user("inq_venue", f_name="Oasis", l_name="Palace")
    db = TestingSessionLocal()
    vendor = Vendor(user_id=user.user_id, bio="b", category="venue", rating=0.0, num_events=0, payment_method="manual")
    db.add(vendor); db.commit(); db.refresh(vendor)
    db.add(Service(
        name="Grand Ballroom", price=price, price_unit=unit, vendor_id=vendor.vendor_id,
        experience="e", category="venue", negotiable=False, status="active",
        location="35145 Newark Blvd, Newark, CA 94560", venue_latitude=37.53, venue_longitude=-122.04,
        attributes={"capacity": capacity},
    ))
    db.commit()
    out = {"vendor_id": vendor.vendor_id, "headers": make_auth_headers(user)}
    _created["vendors"].append(vendor.vendor_id)
    db.close()
    return out


def _lead_item(v: dict, lead: Lead) -> dict:
    pipe = client.get("/leads/pipeline", headers=v["headers"]).json()
    return next(i for i in pipe["items"] if i["id"] == f"lead:{lead.lead_id}")


def test_the_lead_keeps_the_time_value_and_capacity(emails):
    v, c = _venue(), _client()
    resp = _send(v["vendor_id"], c, time_start="18:00", time_end="23:00", guest_count=300)
    assert resp.status_code == 201, resp.text
    [lead] = _leads(v["vendor_id"])
    item = _lead_item(v, lead)
    assert (item["time_start"], item["time_end"]) == ("18:00", "23:00")
    assert item["estimated_value_cents"] == 450000
    assert item["package_capacity"] == 250


def test_a_per_guest_package_is_valued_for_the_guests(emails):
    v, c = _venue(price=40.0, unit="person"), _client()
    assert _send(v["vendor_id"], c, guest_count=200).status_code == 201
    [lead] = _leads(v["vendor_id"])
    assert _lead_item(v, lead)["estimated_value_cents"] == 800000


def test_a_venue_inquiry_with_no_place_is_at_the_venue(emails):
    v, c = _venue(), _client()
    resp = _send(
        v["vendor_id"], c, location_kind=None, location_city=None, location_state=None,
    )
    assert resp.status_code == 201, resp.text
    [lead] = _leads(v["vendor_id"])
    assert lead.event_location == "35145 Newark Blvd, Newark, CA 94560"


def test_a_place_the_client_gave_still_wins_at_a_venue(emails):
    v, c = _venue(), _client()
    assert _send(v["vendor_id"], c).status_code == 201
    [lead] = _leads(v["vendor_id"])
    assert lead.event_location == "Edison, NJ"


def test_a_first_inquiry_with_no_event_makes_one(emails):
    v, c = _venue(), _client()
    assert _send(v["vendor_id"], c).status_code == 201
    [lead] = _leads(v["vendor_id"])
    assert lead.event_id
    db = TestingSessionLocal()
    try:
        event = db.query(Event).filter(Event.event_id == lead.event_id).one()
        assert (event.user_id, event.name, event.event_type) == (c["user_id"], "Sangeet", "Sangeet")
        assert (event.date_iso, event.location, event.guest_count) == (lead.event_date_iso, "Edison, NJ", 180)
    finally:
        db.close()

    # The same celebration asked about again is the same event.
    other = _venue()
    assert _send(other["vendor_id"], c).status_code == 201
    [lead2] = _leads(other["vendor_id"])
    assert lead2.event_id == lead.event_id

    # A different one, once they have an event, stays unassigned: on the
    # form that's "Not for an event yet", a choice they made.
    third = _venue()
    assert _send(third["vendor_id"], c, event_type="Mehndi").status_code == 201
    [lead3] = _leads(third["vendor_id"])
    assert lead3.event_id is None
