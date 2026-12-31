"""Claiming a directory listing (DECISIONS #78, PR 6)."""
from datetime import datetime, timedelta

import pytest

from app.db.models import ListingClaim, ListingContact, ListingOwnerRequest, Service, Vendor
from app.limiter import limiter
from app.services import directory, email_service
from tests.test_api import TestingSessionLocal, client, make_auth_headers
from tests.test_directory_listings import _admin, _listing, _live_listing, _package, _user


@pytest.fixture(autouse=True)
def no_limits():
    limiter.enabled = False
    yield
    limiter.enabled = True


@pytest.fixture
def sent(monkeypatch):
    mails = []

    def fake(**kw):
        mails.append(kw)
        return {"success": True, "id": "x"}
    monkeypatch.setattr(email_service, "send_email", fake)
    return mails


def _claim_link(admin, vendor_id, **body):
    resp = client.post(f"/admin/listings/{vendor_id}/claims", json=body, headers=admin)
    assert resp.status_code == 201, resp.text
    out = resp.json()
    out["token"] = out["claim_url"].split("token=", 1)[1]
    return out


def _vendor(vendor_id):
    db = TestingSessionLocal()
    v = db.get(Vendor, vendor_id)
    db.expunge(v); db.close()
    return v


def _owner_request(vendor_id, action="claim"):
    resp = client.post(f"/listings/{vendor_id}/owner-requests", json={
        "name": "Owner", "email": "owner@example.com", "phone": "732-555-0199", "action": action,
    })
    assert resp.status_code == 201, resp.text
    db = TestingSessionLocal()
    r = (db.query(ListingOwnerRequest).filter(ListingOwnerRequest.vendor_id == vendor_id)
         .order_by(ListingOwnerRequest.created_at.desc()).first())
    db.expunge(r); db.close()
    return r


def test_only_admins_make_links_and_a_new_link_revokes_the_old():
    admin = _admin()
    listing, _, _ = _live_listing(admin)
    vid = listing["vendor_id"]
    member = make_auth_headers(_user("member"))
    assert client.post(f"/admin/listings/{vid}/claims", json={}, headers=member).status_code == 403

    first = _claim_link(admin, vid)
    assert first["status"] == "open" and first["email_sent"] is False
    second = _claim_link(admin, vid)
    claims = client.get(f"/admin/listings/{vid}/claims", headers=admin).json()
    assert [c["status"] for c in claims] == ["open", "revoked"]
    assert all("claim_url" not in c and "token" not in c for c in claims)
    assert client.post("/claims/preview", json={"token": first["token"]}).status_code == 404
    assert client.post("/claims/preview", json={"token": second["token"]}).status_code == 200
    # Revoking by id.
    assert client.delete(f"/admin/claims/{second['claim_id']}", headers=admin).json()["status"] == "revoked"
    assert client.post("/claims/preview", json={"token": second["token"]}).status_code == 404


def test_link_can_be_emailed_to_the_owner_request(sent):
    admin = _admin()
    listing, _, _ = _live_listing(admin)
    vid = listing["vendor_id"]
    assert client.post(f"/admin/listings/{vid}/claims", json={"send_email": True}, headers=admin).status_code == 400
    req = _owner_request(vid)
    link = _claim_link(admin, vid, request_id=req.request_id, send_email=True)
    assert link["email"] == "owner@example.com" and link["email_sent"] is True
    assert sent[-1]["to"] == "owner@example.com" and link["claim_url"] in sent[-1]["text"]


def test_claiming_moves_the_listing_to_the_owner_with_its_history():
    admin = _admin()
    listing, pkg, _ = _live_listing(admin)
    vid = listing["vendor_id"]
    client.post(f"/listings/{vid}/views", json={"visitor_id": "v-claim-1"})
    req = _owner_request(vid)
    link = _claim_link(admin, vid)

    preview = client.post("/claims/preview", json={"token": link["token"]})
    assert preview.status_code == 200
    assert preview.json()["business_name"] == listing["business_name"]
    assert client.post("/claims", json={"token": link["token"]}).status_code == 401

    owner = _user("owner")
    resp = client.post("/claims", json={"token": link["token"]}, headers=make_auth_headers(owner))
    assert resp.status_code == 200, resp.text
    assert resp.json()["prices_to_confirm"] == 1

    v = _vendor(vid)
    assert v.user_id == owner.user_id and v.listing_type == directory.MEMBER and v.claimed_at
    me = client.get("/vendors/me", headers=make_auth_headers(owner)).json()
    assert me["vendor_id"] == vid and me["claimed_at"]
    # The contact history stays with it, and the request is handled.
    db = TestingSessionLocal()
    assert db.query(ListingContact).filter(ListingContact.vendor_id == vid).count() == 1
    assert db.get(ListingOwnerRequest, req.request_id).handled_at is not None
    db.close()
    # Gone from the admin directory list; the link works once.
    assert vid not in {x["vendor_id"] for x in client.get("/admin/listings", headers=admin).json()}
    again = client.post("/claims", json={"token": link["token"]}, headers=make_auth_headers(_user("late")))
    assert again.status_code == 410
    # A member vendor: contact details come from their profile, not the reveal.
    assert client.post(f"/vendors/{vid}/contact", json={}, headers=make_auth_headers(_user("c"))).status_code == 409


def test_an_account_with_a_vendor_profile_cannot_claim_another():
    admin = _admin()
    listing, _, _ = _live_listing(admin)
    other, _, _ = _live_listing(admin)
    owner = _user("owner2")
    headers = make_auth_headers(owner)
    assert client.post("/claims", json={"token": _claim_link(admin, listing["vendor_id"])["token"]},
                       headers=headers).status_code == 200
    resp = client.post("/claims", json={"token": _claim_link(admin, other["vendor_id"])["token"]}, headers=headers)
    assert resp.status_code == 409 and "already has a vendor profile" in resp.json()["detail"]
    assert _vendor(other["vendor_id"]).listing_type == directory.DIRECTORY


def test_expired_links_are_refused():
    admin = _admin()
    listing, _, _ = _live_listing(admin)
    link = _claim_link(admin, listing["vendor_id"])
    db = TestingSessionLocal()
    c = db.get(ListingClaim, link["claim_id"])
    c.expires_at = datetime.utcnow() - timedelta(minutes=1)
    db.commit(); db.close()
    assert client.post("/claims/preview", json={"token": link["token"]}).status_code == 410
    resp = client.post("/claims", json={"token": link["token"]}, headers=make_auth_headers(_user("x")))
    assert resp.status_code == 410
    claims = client.get(f"/admin/listings/{listing['vendor_id']}/claims", headers=admin).json()
    assert claims[0]["status"] == "expired"


def test_a_claimed_draft_goes_live_when_it_can_be_placed():
    admin = _admin()
    draft = _listing(admin)
    _package(admin, draft["vendor_id"], "Silver")
    assert _vendor(draft["vendor_id"]).hidden_at is not None
    link = _claim_link(admin, draft["vendor_id"])
    client.post("/claims", json={"token": link["token"]}, headers=make_auth_headers(_user("d")))
    v = _vendor(draft["vendor_id"])
    assert v.hidden_at is None and v.review_flags == []


def test_a_price_the_vendor_sets_is_theirs_and_stats_show_their_numbers():
    admin = _admin()
    listing, pkg, _ = _live_listing(admin)
    vid = listing["vendor_id"]
    db = TestingSessionLocal()
    s = db.get(Service, pkg["service_id"])
    s.price_source, s.price_low, s.price_high, s.price = "typical", 40, 90, 65
    db.commit(); db.close()
    client.post(f"/listings/{vid}/views", json={"visitor_id": "v-claim-2"})
    owner = _user("owner3")
    headers = make_auth_headers(owner)
    client.post("/claims", json={"token": _claim_link(admin, vid)["token"]}, headers=headers)

    stats = client.get("/vendors/me/stats", headers=headers).json()
    assert stats["views"] == 1 and stats["prices_to_confirm"] == 1 and stats["claimed_at"]
    # Editing something else leaves the label; setting the price replaces it.
    resp = client.patch(f"/services/{pkg['service_id']}", json={"name": "Gold menu"}, headers=headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["price_source"] == "typical"
    resp = client.patch(f"/services/{pkg['service_id']}", json={"price": 72}, headers=headers)
    body = resp.json()
    assert (body["price_source"], body["price"], body["price_low"], body["price_high"]) == ("vendor", 72, None, None)
    assert client.get("/vendors/me/stats", headers=headers).json()["prices_to_confirm"] == 0
    # A vendor with no profile gets a 404.
    assert client.get("/vendors/me/stats", headers=make_auth_headers(_user("nobody"))).status_code == 404


def test_the_house_account_cannot_claim():
    admin = _admin()
    listing, _, _ = _live_listing(admin)
    db = TestingSessionLocal()
    house = directory.house_account(db)
    db.expunge(house); db.close()
    resp = client.post("/claims", json={"token": _claim_link(admin, listing["vendor_id"])["token"]},
                       headers=make_auth_headers(house))
    assert resp.status_code in (401, 403)
