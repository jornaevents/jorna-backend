"""Directory listings (DECISIONS #77): vendors Jorna lists before they join.

Admins create them; clients find them like any vendor; nothing can send them an
inquiry, a message, a booking or a plan; search places them by their own pin.
"""
import uuid
from datetime import datetime

from app.db.models import Booking, Bundle, Service, User, Vendor
from app.services import directory
from tests.test_api import TestingSessionLocal, client, make_auth_headers

EDISON = (40.5187, -74.4121)
NEAR_EVENT = (40.5795, -74.2766)   # Woodbridge, NJ — about 8 miles from Edison
FAR_EVENT = (37.5485, -121.9886)   # Fremont, CA


def _user(prefix: str, *, admin: bool = False, at=None) -> User:
    db = TestingSessionLocal()
    tag = uuid.uuid4().hex[:8]
    u = User(
        email=f"{prefix}_{tag}@t.com", username=f"{prefix}_{tag}", password="pw",
        f_name=prefix.title(), l_name="Test", token_version=0, is_admin=admin,
        email_verified_at=datetime.utcnow(),
        latitude=at[0] if at else None, longitude=at[1] if at else None,
    )
    db.add(u); db.commit(); db.refresh(u); db.expunge(u); db.close()
    return u


def _admin():
    return make_auth_headers(_user("admin", admin=True))


def _listing(headers, **over) -> dict:
    tag = uuid.uuid4().hex[:6]
    body = {
        "business_name": f"Dir Caterer {tag}",
        "bio": "Gujarati and Punjabi catering.",
        "services": ["catering"],
        "city": "Edison", "state": "NJ",
        "latitude": EDISON[0], "longitude": EDISON[1],
        "travel_radius_miles": 30,
        "public_phone": "732-555-0100", "public_email": "hello@example.com",
        "website_url": "https://example.com",
        "admin_notes": "From their site", "info_checked_on": "2026-12-28",
        "sources": [{"field": "phone", "url": "https://example.com/contact", "checked_on": "2026-12-28"}],
        "metro": "nj",
        **over,
    }
    resp = client.post("/admin/listings", json=body, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _package(headers, vendor_id: str, name: str, **over) -> dict:
    body = {"name": name, "price": 45.0, "price_unit": "person", "service_key": "catering", **over}
    resp = client.post(f"/admin/listings/{vendor_id}/packages", json=body, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _live_listing(headers):
    listing = _listing(headers)
    name = f"dirpkg-{uuid.uuid4().hex[:8]}"
    pkg = _package(headers, listing["vendor_id"], name)
    resp = client.patch(f"/admin/listings/{listing['vendor_id']}", json={"hidden": False}, headers=headers)
    assert resp.status_code == 200, resp.text
    return listing, pkg, name


# ── Admin endpoints ────────────────────────────────────────────────────


def test_admin_creates_a_hidden_listing_owned_by_the_house_account():
    headers = _admin()
    listing = _listing(headers)
    assert listing["listing_type"] == "directory"
    assert listing["hidden"] is True
    assert listing["specialties"] == ["catering"]
    assert listing["sources"][0]["url"].endswith("/contact")

    db = TestingSessionLocal()
    vendor = db.get(Vendor, listing["vendor_id"])
    owner = db.get(User, vendor.user_id)
    assert owner.email == directory.HOUSE_EMAIL
    assert owner.password is None
    db.close()

    # A second listing shares the same house account.
    other = _listing(headers)
    db = TestingSessionLocal()
    assert db.get(Vendor, other["vendor_id"]).user_id == vendor.user_id
    db.close()


def test_non_admins_get_403():
    headers = make_auth_headers(_user("plain"))
    assert client.get("/admin/listings", headers=headers).status_code == 403
    assert client.post("/admin/listings", json={"business_name": "X"}, headers=headers).status_code == 403
    assert client.patch("/admin/packages/whatever", json={}, headers=headers).status_code == 403


def test_a_listing_needs_a_business_name():
    resp = client.post("/admin/listings", json={"business_name": "  "}, headers=_admin())
    assert resp.status_code == 400


def test_admin_edits_hides_and_lists_a_listing():
    headers = _admin()
    listing = _listing(headers)
    vid = listing["vendor_id"]
    resp = client.patch(
        f"/admin/listings/{vid}",
        json={"public_phone": "732-555-0199", "hidden": False, "instagram_username": "@dircaterer"},
        headers=headers,
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["public_phone"] == "732-555-0199"
    assert resp.json()["instagram_username"] == "dircaterer"
    assert resp.json()["hidden"] is False

    rows = client.get("/admin/listings", headers=headers).json()
    assert vid in {r["vendor_id"] for r in rows}


def test_admin_package_path_only_reaches_directory_listings():
    headers = _admin()
    listing = _listing(headers)
    pkg = _package(headers, listing["vendor_id"], "Gold package")
    resp = client.patch(f"/admin/packages/{pkg['service_id']}", json={"price": 50.0}, headers=headers)
    assert resp.status_code == 200 and resp.json()["price"] == 50.0

    # A member vendor's package is out of reach.
    db = TestingSessionLocal()
    member = _user("member")
    v = Vendor(user_id=member.user_id, bio="b", rating=0, num_events=0)
    db.add(v); db.commit(); db.refresh(v)
    s = Service(name="Member pkg", price=10.0, vendor_id=v.vendor_id, experience="e", category="dj")
    db.add(s); db.commit(); db.refresh(s)
    member_vendor_id, member_service_id = v.vendor_id, s.service_id
    db.close()
    assert client.patch(f"/admin/packages/{member_service_id}", json={"price": 1.0}, headers=headers).status_code == 403
    assert client.post(
        f"/admin/listings/{member_vendor_id}/packages", json={"name": "x", "price": 1.0}, headers=headers,
    ).status_code == 403
    assert client.patch(f"/admin/listings/{member_vendor_id}", json={"bio": "x"}, headers=headers).status_code == 404

    assert client.delete(f"/admin/packages/{pkg['service_id']}", headers=headers).status_code == 204


def test_delete_is_refused_once_a_client_has_it_in_an_event():
    headers = _admin()
    listing, pkg, _ = _live_listing(headers)
    c = _user("planner")
    db = TestingSessionLocal()
    bundle = Bundle(user_id=c.user_id, name="Plan", status="draft", created_at=datetime.utcnow(), updated_at=datetime.utcnow())
    db.add(bundle); db.flush()
    db.add(Booking(
        user_id=c.user_id, vendor_id=listing["vendor_id"], service_id=pkg["service_id"],
        date_iso="2027-06-01", time_start="TBD", time_end="TBD", location="Edison, NJ",
        status="pending", bundle_id=bundle.bundle_id,
    ))
    db.commit(); db.close()
    assert client.delete(f"/admin/listings/{listing['vendor_id']}", headers=headers).status_code == 409

    fresh = _listing(headers)
    _package(headers, fresh["vendor_id"], "Silver")
    assert client.delete(f"/admin/listings/{fresh['vendor_id']}", headers=headers).status_code == 204
    assert client.get(f"/admin/listings/{fresh['vendor_id']}", headers=headers).status_code == 404


# ── The house account ──────────────────────────────────────────────────


def test_house_account_cannot_sign_in_or_reset_its_password():
    _listing(_admin())
    resp = client.post("/auth/login", json={"identifier": directory.HOUSE_EMAIL, "password": ""})
    assert resp.status_code in (401, 422)
    resp = client.post("/auth/login", json={"identifier": "jorna-directory", "password": "anything"})
    assert resp.status_code == 401
    resp = client.post("/auth/forgot-password", json={"email": directory.HOUSE_EMAIL})
    assert resp.status_code in (200, 404, 422)
    from app.db.models import PasswordResetToken
    db = TestingSessionLocal()
    house = db.query(User).filter(User.email == directory.HOUSE_EMAIL).one()
    assert db.query(PasswordResetToken).filter(PasswordResetToken.user_id == house.user_id).count() == 0
    db.close()


# ── What clients see ───────────────────────────────────────────────────


def test_hidden_listing_is_out_of_search_profile_and_package_page():
    headers = _admin()
    listing = _listing(headers)
    name = f"hidpkg-{uuid.uuid4().hex[:8]}"
    pkg = _package(headers, listing["vendor_id"], name)

    items = client.get(f"/vendors/search?service_name={name}").json()["items"]
    assert items == []
    assert client.get(f"/vendors/{listing['vendor_id']}").status_code == 404
    assert client.get(f"/services/{pkg['service_id']}").status_code == 404
    assert client.get(f"/services?vendor_id={listing['vendor_id']}").json()["items"] == []


def test_search_places_a_listing_at_its_own_pin():
    headers = _admin()
    listing, _pkg, name = _live_listing(headers)

    near = client.get(f"/vendors/search?service_name={name}&latitude={NEAR_EVENT[0]}&longitude={NEAR_EVENT[1]}")
    items = near.json()["items"]
    assert [it["vendor_id"] for it in items] == [listing["vendor_id"]]
    assert items[0]["listing_type"] == "directory"
    assert items[0]["location"] == "Edison, NJ"
    assert 3 < items[0]["distance_miles"] < 15

    far = client.get(f"/vendors/search?service_name={name}&latitude={FAR_EVENT[0]}&longitude={FAR_EVENT[1]}")
    assert far.json()["items"] == []


def test_profile_carries_listing_type_and_never_the_house_contact():
    headers = _admin()
    listing, pkg, _ = _live_listing(headers)
    profile = client.get(f"/vendors/{listing['vendor_id']}").json()
    assert profile["listing_type"] == "directory"
    assert profile["business_name"] == listing["business_name"]
    assert profile["email"] is None and profile["phone"] is None
    assert profile["website_url"] == "https://example.com"
    assert profile["contact_available"] == {"phone": True, "email": True, "website": True, "instagram": False}
    assert "public_phone" not in profile and "admin_notes" not in profile and "sources" not in profile

    package = client.get(f"/services/{pkg['service_id']}").json()
    assert package["listing_type"] == "directory"


def test_member_vendors_are_unchanged():
    db = TestingSessionLocal()
    u = _user("memb", at=EDISON)
    v = Vendor(user_id=u.user_id, bio="b", rating=0, num_events=0, travel_radius_miles=30)
    db.add(v); db.commit(); db.refresh(v)
    name = f"mempkg-{uuid.uuid4().hex[:8]}"
    db.add(Service(name=name, price=10.0, vendor_id=v.vendor_id, experience="e", category="dj"))
    db.commit()
    vid = v.vendor_id
    assert v.listing_type == "member"
    db.close()
    profile = client.get(f"/vendors/{vid}").json()
    assert profile["listing_type"] == "member"
    assert profile["email"] == u.email
    items = client.get(f"/vendors/search?service_name={name}&latitude={NEAR_EVENT[0]}&longitude={NEAR_EVENT[1]}").json()["items"]
    assert [it["vendor_id"] for it in items] == [vid]


def test_me_carries_is_admin():
    admin = _user("adm", admin=True)
    assert client.get("/me", headers=make_auth_headers(admin)).json()["is_admin"] is True
    plain = _user("pln")
    assert client.get("/me", headers=make_auth_headers(plain)).json()["is_admin"] is False


# ── Guards ─────────────────────────────────────────────────────────────


def test_nothing_can_be_sent_to_a_directory_listing():
    headers = _admin()
    listing, pkg, _ = _live_listing(headers)
    vid = listing["vendor_id"]
    c = _user("guarded")
    ch = make_auth_headers(c)

    resp = client.post(
        f"/vendors/{vid}/inquiries",
        json={"event_date_iso": "2027-06-01", "event_type": "wedding", "service_id": pkg["service_id"]},
        headers=ch,
    )
    assert resp.status_code == 409, resp.text
    assert "contact details" in resp.json()["detail"]

    resp = client.post("/conversations/enquiry", json={"vendor_id": vid, "content": "Hi"}, headers=ch)
    assert resp.status_code == 409, resp.text

    resp = client.post("/bookings", json={
        "service_id": pkg["service_id"], "event_name": "Wedding", "time_start": "10:00",
        "time_end": "12:00", "location": "Edison, NJ", "date_iso": "2027-06-01",
    }, headers=ch)
    assert resp.status_code == 409, resp.text

    # A plan can hold a directory pick, but it can't be sent.
    db = TestingSessionLocal()
    bundle = Bundle(user_id=c.user_id, name="Plan", event_name="Wedding", status="draft", created_at=datetime.utcnow(), updated_at=datetime.utcnow())
    db.add(bundle); db.flush()
    db.add(Booking(
        user_id=c.user_id, vendor_id=vid, service_id=pkg["service_id"], date_iso="2027-06-01",
        time_start="10:00", time_end="12:00", location="1 Main St, Edison, NJ 08817",
        guest_count=100, status="pending", bundle_id=bundle.bundle_id,
    ))
    db.commit()
    bundle_id = bundle.bundle_id
    db.close()
    resp = client.post(f"/bundles/{bundle_id}/select", headers=ch)
    assert resp.status_code == 409, resp.text


def test_vendor_pin_prefers_the_vendors_own():
    v = Vendor(latitude=1.0, longitude=2.0)
    u = User(latitude=3.0, longitude=4.0)
    assert directory.vendor_pin(v, u) == (1.0, 2.0)
    assert directory.vendor_pin(Vendor(), u) == (3.0, 4.0)
    assert directory.vendor_pin(None, None) == (None, None)


def test_bundle_group_chats_leave_listings_out():
    from app.services.conversation_service import _get_vendor_user_ids

    headers = _admin()
    listing, pkg, _ = _live_listing(headers)
    c = _user("chatter")
    db = TestingSessionLocal()
    bundle = Bundle(user_id=c.user_id, name="Plan", status="draft", created_at=datetime.utcnow(), updated_at=datetime.utcnow())
    db.add(bundle); db.flush()
    db.add(Booking(
        user_id=c.user_id, vendor_id=listing["vendor_id"], service_id=pkg["service_id"],
        date_iso="2027-06-01", time_start="TBD", time_end="TBD", location="Edison, NJ",
        status="pending", bundle_id=bundle.bundle_id,
    ))
    db.commit()
    assert _get_vendor_user_ids(bundle.bundle_id, db) == []
    db.close()
