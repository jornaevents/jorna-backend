"""Addresses as street, city, state and ZIP, and their pins (PR 2a).

What matters: a bad part is refused by name, the one-line `location` older
readers use follows the four fields, the pin is looked up on every save that
gives an address, and a geocoder that doesn't answer never fails a save.
"""
import uuid

import pytest

from app.db.models import Event, EventFunction, User, Vendor
from app.services import geocode_service
from app.services.vendor_service import create_vendor
from scripts.backfill_pins import backfill
from tests.test_api import TestingSessionLocal, client, make_auth_headers_from_parts

EDISON = {"line1": "12 Maple Ave", "city": "Edison", "state": "nj", "zip": "08817"}
EDISON_LINE = "12 Maple Ave, Edison, NJ 08817"
PIN = (40.52, -74.41)


@pytest.fixture
def geocoder(monkeypatch):
    """A stand-in geocoder that records what it was asked, and can be told
    not to answer."""
    calls: list[str] = []
    state = {"answer": PIN}

    def fake(query):
        calls.append(query)
        return state["answer"]

    monkeypatch.setattr(geocode_service, "geocode_us_address", fake)
    return {"calls": calls, "state": state}


def _user(db, tag="a"):
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"addr_{tag}_{uid}@t.com", username=f"addr_{tag}_{uid}", password="pw", phone="1",
        f_name="A", l_name="D", age=30, location="Chicago, IL", gender="F",
        language="EN", token_version=0, latitude=41.88, longitude=-87.63,
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return user


def _headers(user):
    return make_auth_headers_from_parts(user.user_id, user.email, 0)


# ── Functions ─────────────────────────────────────────────────────────

@pytest.fixture
def event():
    db = TestingSessionLocal()
    owner = _user(db, "host")
    ev = Event(user_id=owner.user_id, name="Wedding", date_iso="2027-06-05", location="Somewhere")
    db.add(ev)
    db.commit()
    out = {"event_id": ev.event_id, "headers": _headers(owner)}
    db.close()
    return out


def test_a_function_takes_a_guest_count_and_an_address_and_gets_a_pin(event, geocoder):
    r = client.post(
        f"/events/{event['event_id']}/functions", headers=event["headers"],
        json={"name": "Sangeet", "guest_count": 180, "address": EDISON},
    )
    assert r.status_code == 201, r.text
    fn = r.json()
    assert fn["guest_count"] == 180
    assert fn["address"] == {**EDISON, "state": "NJ"}
    assert fn["location"] == EDISON_LINE
    assert (fn["latitude"], fn["longitude"]) == PIN
    assert geocoder["calls"] == [EDISON_LINE]


def test_a_function_address_is_looked_up_only_when_it_changes(event, geocoder):
    fn = client.post(
        f"/events/{event['event_id']}/functions", headers=event["headers"],
        json={"name": "Mehndi", "address": EDISON},
    ).json()
    # Same address again, and an unrelated edit: no new lookup.
    client.patch(f"/functions/{fn['function_id']}", headers=event["headers"], json={"address": EDISON})
    client.patch(f"/functions/{fn['function_id']}", headers=event["headers"], json={"name": "Mehndi night"})
    assert len(geocoder["calls"]) == 1

    moved = client.patch(
        f"/functions/{fn['function_id']}", headers=event["headers"],
        json={"address": {**EDISON, "line1": "40 Oak St"}},
    ).json()
    assert moved["location"] == "40 Oak St, Edison, NJ 08817"
    assert len(geocoder["calls"]) == 2


def test_a_geocoder_that_does_not_answer_never_fails_a_save(event, geocoder):
    geocoder["state"]["answer"] = None
    r = client.post(
        f"/events/{event['event_id']}/functions", headers=event["headers"],
        json={"name": "Reception", "address": EDISON},
    )
    assert r.status_code == 201
    assert r.json()["address"] is not None
    assert r.json()["latitude"] is None


def test_clearing_and_editing_location_alone_drop_the_four_fields(event, geocoder):
    fn = client.post(
        f"/events/{event['event_id']}/functions", headers=event["headers"],
        json={"name": "Haldi", "address": EDISON, "guest_count": 50},
    ).json()
    url = f"/functions/{fn['function_id']}"
    # An older client typing a new one-line location.
    edited = client.patch(url, headers=event["headers"], json={"location": "Grandma's house"}).json()
    assert edited["address"] is None and edited["latitude"] is None
    assert edited["location"] == "Grandma's house"

    client.patch(url, headers=event["headers"], json={"address": EDISON})
    cleared = client.patch(url, headers=event["headers"], json={"address": None, "guest_count": None}).json()
    assert cleared["address"] is None and cleared["location"] is None and cleared["guest_count"] is None


@pytest.mark.parametrize("bad, field", [
    ({**EDISON, "state": "ZZ"}, "state"),
    ({**EDISON, "zip": "8817"}, "zip"),
    ({**EDISON, "line1": "  "}, "line1"),
    ({k: v for k, v in EDISON.items() if k != "city"}, "city"),
])
def test_an_incomplete_address_is_refused_by_name(event, geocoder, bad, field):
    r = client.post(
        f"/events/{event['event_id']}/functions", headers=event["headers"],
        json={"name": "X", "address": bad},
    )
    assert r.status_code == 422
    assert field in r.text
    assert geocoder["calls"] == []


def test_guest_count_must_be_positive(event):
    r = client.post(
        f"/events/{event['event_id']}/functions", headers=event["headers"],
        json={"name": "X", "guest_count": 0},
    )
    assert r.status_code == 422


# ── Vendors ───────────────────────────────────────────────────────────

@pytest.fixture
def vendor():
    db = TestingSessionLocal()
    user = _user(db, "vendor")
    create_vendor(user_id=user.user_id, bio="b", category="photographer", db=db)
    out = {"user_id": user.user_id, "headers": _headers(user)}
    db.close()
    return out


def test_a_vendor_address_moves_their_pin_and_stays_private(vendor, geocoder):
    me = client.get("/vendors/me", headers=vendor["headers"]).json()
    assert me["address"] is None and me["address_complete"] is False

    r = client.patch("/vendors/me", headers=vendor["headers"], json={"address": EDISON})
    assert r.status_code == 200, r.text
    assert r.json()["address_complete"] is True

    db = TestingSessionLocal()
    user = db.query(User).filter(User.user_id == vendor["user_id"]).first()
    assert (user.latitude, user.longitude) == PIN
    vendor_id = db.query(Vendor).filter(Vendor.user_id == vendor["user_id"]).first().vendor_id
    db.close()

    public = client.get(f"/vendors/{vendor_id}").json()
    assert "address" not in public and "12 Maple" not in str(public)


def test_a_vendor_keeps_their_pin_when_the_geocoder_does_not_answer(vendor, geocoder):
    geocoder["state"]["answer"] = None
    r = client.patch("/vendors/me", headers=vendor["headers"], json={"address": EDISON})
    assert r.status_code == 200
    db = TestingSessionLocal()
    user = db.query(User).filter(User.user_id == vendor["user_id"]).first()
    assert (user.latitude, user.longitude) == (41.88, -87.63)
    db.close()


# ── Venues ────────────────────────────────────────────────────────────

def _venue_body(**extra):
    return {"name": "Hall", "price": 5000, "category": "venue", **extra}


def test_saving_the_same_address_again_fixes_a_missed_pin(vendor, geocoder):
    geocoder["state"]["answer"] = None
    client.patch("/vendors/me", headers=vendor["headers"], json={"address": EDISON})
    geocoder["state"]["answer"] = PIN
    r = client.patch("/vendors/me", headers=vendor["headers"], json={"address": EDISON})
    assert r.status_code == 200
    db = TestingSessionLocal()
    user = db.query(User).filter(User.user_id == vendor["user_id"]).first()
    assert (user.latitude, user.longitude) == PIN
    db.close()


def test_backfill_moves_a_stale_vendor_pin(vendor, geocoder):
    geocoder["state"]["answer"] = None
    client.patch("/vendors/me", headers=vendor["headers"], json={"address": EDISON})
    geocoder["state"]["answer"] = PIN

    db = TestingSessionLocal()
    assert backfill(db, apply=False)["vendors"] >= 1
    backfill(db, apply=True)
    db.expire_all()
    user = db.query(User).filter(User.user_id == vendor["user_id"]).first()
    assert (user.latitude, user.longitude) == PIN
    db.close()


def test_a_venue_address_sets_its_location_and_pin(vendor, geocoder):
    r = client.post("/services", headers=vendor["headers"], json=_venue_body(address=EDISON))
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["location"] == EDISON_LINE
    assert (body["venue_latitude"], body["venue_longitude"]) == PIN
    assert body["address"]["state"] == "NJ"


def test_a_venue_keeps_the_coordinates_the_client_sent(vendor, geocoder):
    body = client.post(
        "/services", headers=vendor["headers"],
        json=_venue_body(address=EDISON, venue_latitude=40.0, venue_longitude=-74.0),
    ).json()
    assert (body["venue_latitude"], body["venue_longitude"]) == (40.0, -74.0)
    assert geocoder["calls"] == []


def test_a_venue_the_map_cannot_place_is_refused_as_before(vendor, geocoder):
    geocoder["state"]["answer"] = None
    r = client.post("/services", headers=vendor["headers"], json=_venue_body(address=EDISON))
    assert r.status_code == 400
    assert "map coordinates" in r.text


def test_a_venue_still_works_the_old_way(vendor, geocoder):
    r = client.post(
        "/services", headers=vendor["headers"],
        json=_venue_body(location="1 Main St", venue_latitude=40.0, venue_longitude=-74.0),
    )
    assert r.status_code == 200
    assert r.json()["address"] is None


def test_editing_a_venue_location_alone_drops_its_four_fields(vendor, geocoder):
    svc = client.post("/services", headers=vendor["headers"], json=_venue_body(address=EDISON)).json()
    r = client.patch(
        f"/services/{svc['service_id']}", headers=vendor["headers"],
        json={"location": "2 Elm St, Edison, NJ 08817", "venue_latitude": 40.1, "venue_longitude": -74.1},
    )
    assert r.status_code == 200
    assert r.json()["address"] is None


# ── Backfill ──────────────────────────────────────────────────────────

def test_backfill_fills_missing_pins_only_when_applied(event, geocoder):
    geocoder["state"]["answer"] = None
    fn = client.post(
        f"/events/{event['event_id']}/functions", headers=event["headers"],
        json={"name": "Later", "address": EDISON},
    ).json()
    geocoder["state"]["answer"] = PIN

    db = TestingSessionLocal()
    assert backfill(db, apply=False)["functions"] >= 1
    assert db.get(EventFunction, fn["function_id"]).latitude is None
    backfill(db, apply=True)
    db.expire_all()
    assert db.get(EventFunction, fn["function_id"]).latitude == PIN[0]
    db.close()
