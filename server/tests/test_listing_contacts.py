"""Listing views, contact reveals, taps and owner requests (DECISIONS #77, PR 2)."""
import uuid
from datetime import datetime, timedelta

import pytest

from app.db.models import Event, ListingContact, ListingOwnerRequest
from app.limiter import limiter
from tests.test_api import TestingSessionLocal, client, make_auth_headers
from tests.test_directory_listings import _admin, _live_listing, _user


@pytest.fixture
def no_limits():
    limiter.enabled = False
    yield
    limiter.enabled = True


def _event(user, **over):
    db = TestingSessionLocal()
    e = Event(
        user_id=user.user_id, name="Wedding", date_iso="2027-06-12", location="Edison, NJ",
        event_type="Wedding", guest_count=220, budget=60000, **over,
    )
    db.add(e); db.commit(); db.refresh(e); db.expunge(e); db.close()
    return e


def _contacts(vendor_id):
    db = TestingSessionLocal()
    rows = db.query(ListingContact).filter(ListingContact.vendor_id == vendor_id).all()
    db.expunge_all(); db.close()
    return rows


def _age(vendor_id, days):
    """Move a vendor's rows back in time, as if recorded earlier."""
    db = TestingSessionLocal()
    for c in db.query(ListingContact).filter(ListingContact.vendor_id == vendor_id):
        c.created_at = c.created_at - timedelta(days=days)
    db.commit(); db.close()


def test_views_count_once_a_day_per_visitor(no_limits):
    listing, _, _ = _live_listing(_admin())
    vid = listing["vendor_id"]
    url = f"/listings/{vid}/views"
    assert client.post(url, json={"visitor_id": "v1", "surface": "vendor_page"}).json() == {"counted": True}
    assert client.post(url, json={"visitor_id": "v1"}).json() == {"counted": False}
    assert client.post(url, json={"visitor_id": "v2"}).json() == {"counted": True}
    # No id at all: nothing to count it once by.
    assert client.post(url, json={}).json() == {"counted": False}
    client_user = _user("viewer")
    headers = make_auth_headers(client_user)
    assert client.post(url, json={}, headers=headers).json() == {"counted": True}
    assert client.post(url, json={"visitor_id": "v9"}, headers=headers).json() == {"counted": False}
    assert len(_contacts(vid)) == 3

    # Tomorrow it counts again.
    _age(vid, 1)
    assert client.post(url, json={"visitor_id": "v1"}).json() == {"counted": True}


def test_views_are_recorded_for_member_vendors_too(no_limits):
    vendor_user = _user("member")
    headers = make_auth_headers(vendor_user)
    made = client.post("/vendors", json={"business_name": f"Member {uuid.uuid4().hex[:6]}", "category": "music_entertainment", "bio": "DJ"}, headers=headers)
    assert made.status_code in (200, 201), made.text
    vid = made.json()["vendor_id"]
    assert client.post(f"/listings/{vid}/views", json={"visitor_id": "m1"}).json() == {"counted": True}
    # The vendor's own visits don't count.
    assert client.post(f"/listings/{vid}/views", json={}, headers=headers).json() == {"counted": False}


def test_contact_needs_sign_in_and_a_directory_listing(no_limits):
    listing, _, _ = _live_listing(_admin())
    vid = listing["vendor_id"]
    assert client.post(f"/vendors/{vid}/contact", json={}).status_code == 401

    client_user = _user("revealer")
    headers = make_auth_headers(client_user)
    event = _event(client_user)
    resp = client.post(f"/vendors/{vid}/contact", json={"event_id": event.event_id, "surface": "vendor_page"}, headers=headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["phone"] == "732-555-0100" and body["email"] == "hello@example.com"
    assert body["website_url"] == "https://example.com"

    # Again the same day: the details, but one reveal.
    assert client.post(f"/vendors/{vid}/contact", json={}, headers=headers).status_code == 200
    reveals = [c for c in _contacts(vid) if c.kind == "reveal"]
    assert len(reveals) == 1
    assert reveals[0].event_id == event.event_id and reveals[0].surface == "vendor_page"

    # Someone else's event isn't recorded against this client's reveal.
    other = _user("other")
    other_event = _event(other)
    second = _user("second")
    client.post(f"/vendors/{vid}/contact", json={"event_id": other_event.event_id}, headers=make_auth_headers(second))
    assert [c.event_id for c in _contacts(vid) if c.user_id == second.user_id] == [None]

    # A member vendor takes inquiries instead.
    member = _user("member2")
    made = client.post("/vendors", json={"business_name": f"M {uuid.uuid4().hex[:6]}", "category": "music_entertainment", "bio": "DJ"},
                       headers=make_auth_headers(member)).json()
    assert client.post(f"/vendors/{made['vendor_id']}/contact", json={}, headers=headers).status_code == 409


def test_taps_are_recorded_by_method(no_limits):
    listing, _, _ = _live_listing(_admin())
    vid = listing["vendor_id"]
    for method in ("website", "website", "call", "instagram"):
        assert client.post(f"/listings/{vid}/taps", json={"method": method, "visitor_id": "t1"}).status_code == 200
    assert client.post(f"/listings/{vid}/taps", json={"method": "fax"}).status_code == 422
    assert sorted(c.method for c in _contacts(vid) if c.kind == "tap") == ["call", "instagram", "website", "website"]


def test_hidden_listings_record_nothing(no_limits):
    headers = _admin()
    listing, _, _ = _live_listing(headers)
    vid = listing["vendor_id"]
    client.patch(f"/admin/listings/{vid}", json={"hidden": True}, headers=headers)
    assert client.post(f"/listings/{vid}/views", json={"visitor_id": "h"}).status_code == 404
    assert client.post(f"/vendors/{vid}/contact", json={}, headers=make_auth_headers(_user("h"))).status_code == 404


def test_stats_and_totals_are_counts_only(no_limits):
    headers = _admin()
    listing, _, _ = _live_listing(headers)
    vid = listing["vendor_id"]
    a, b = _user("stat_a"), _user("stat_b")
    event = _event(a)
    client.post(f"/listings/{vid}/views", json={"visitor_id": "s1"})
    client.post(f"/listings/{vid}/views", json={"visitor_id": "s2"})
    client.post(f"/vendors/{vid}/contact", json={"event_id": event.event_id}, headers=make_auth_headers(a))
    client.post(f"/vendors/{vid}/contact", json={}, headers=make_auth_headers(b))
    client.post(f"/listings/{vid}/taps", json={"method": "website", "visitor_id": "s1"})
    client.post(f"/listings/{vid}/taps", json={"method": "call"}, headers=make_auth_headers(a))

    stats = client.get(f"/admin/listings/{vid}/stats", headers=headers).json()
    assert (stats["views"], stats["contacts"], stats["clients"], stats["contacts_with_event"]) == (2, 3, 2, 1)
    assert stats["taps"]["website"] == 1 and stats["taps"]["call"] == 1
    assert stats["by_event_type"] == {"wedding": 1}
    assert stats["by_event_month"] == {"2027-06": 1}
    assert stats["by_guest_count"] == {"150 to 299": 1}
    assert stats["by_budget"] == {"$50k to $100k": 1}
    month = datetime.utcnow().strftime("%Y-%m")
    assert {"month": month, "views": 2, "contacts": 3} in stats["monthly"]
    # Nothing in it names a client.
    assert a.user_id not in str(stats) and b.user_id not in str(stats)

    row = next(x for x in client.get("/admin/listings", headers=headers).json() if x["vendor_id"] == vid)
    assert (row["views_30d"], row["contacts_30d"], row["views_total"], row["contacts_total"]) == (2, 3, 2, 3)

    _age(vid, 40)
    row = next(x for x in client.get("/admin/listings", headers=headers).json() if x["vendor_id"] == vid)
    assert (row["views_30d"], row["contacts_30d"], row["views_total"], row["contacts_total"]) == (0, 0, 2, 3)

    assert client.get(f"/admin/listings/{vid}/stats", headers=make_auth_headers(a)).status_code == 403


def test_owner_requests_honeypot_rate_limit_and_handling():
    headers = _admin()
    listing, _, _ = _live_listing(headers)
    vid = listing["vendor_id"]
    body = {"name": "Owner", "email": "owner@example.com", "action": "remove", "message": "Please take it down"}

    limiter.enabled = False
    try:
        assert client.post(f"/listings/{vid}/owner-requests", json={**body, "website": "spam"}).status_code == 201
        assert client.post(f"/listings/{vid}/owner-requests", json=body).status_code == 201
        assert client.post(f"/listings/{vid}/owner-requests", json={**body, "action": "delete"}).status_code == 422
    finally:
        limiter.enabled = True
    db = TestingSessionLocal()
    kept = db.query(ListingOwnerRequest).filter(ListingOwnerRequest.vendor_id == vid).all()
    assert len(kept) == 1  # the honeypot one was dropped
    db.close()

    open_requests = client.get("/admin/owner-requests", headers=headers).json()
    mine = next(r for r in open_requests if r["vendor_id"] == vid)
    assert mine["action"] == "remove" and mine["business_name"] == listing["business_name"]
    row = next(x for x in client.get("/admin/listings", headers=headers).json() if x["vendor_id"] == vid)
    assert row["open_owner_requests"] == 1

    done = client.patch(f"/admin/owner-requests/{mine['request_id']}", json={"handled": True}, headers=headers).json()
    assert done["handled_at"] is not None
    assert not [r for r in client.get("/admin/owner-requests", headers=headers).json() if r["vendor_id"] == vid]
    assert [r for r in client.get("/admin/owner-requests?open=false", headers=headers).json() if r["vendor_id"] == vid]

    # Rate-limited: a burst from one address is refused.
    codes = [client.post(f"/listings/{vid}/owner-requests", json=body).status_code for _ in range(5)]
    assert 429 in codes


def test_deleting_a_listing_takes_its_contacts(no_limits):
    headers = _admin()
    listing, _, _ = _live_listing(headers)
    vid = listing["vendor_id"]
    client.post(f"/listings/{vid}/views", json={"visitor_id": "d"})
    client.post(f"/listings/{vid}/owner-requests", json={"name": "O", "email": "o@example.com", "action": "claim"})
    assert client.delete(f"/admin/listings/{vid}", headers=headers).status_code == 204
    assert _contacts(vid) == []
