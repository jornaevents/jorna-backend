"""Directory listing import, pins and typical prices (DECISIONS #77, PR 1b)."""
import uuid

import pytest

from app.db.models import Service, Vendor
from app.services import geocode_service, places
from tests.test_api import TestingSessionLocal, client, make_auth_headers
from tests.test_directory_listings import _admin, _user

GEOCODED = (40.5301, -74.3554)


@pytest.fixture
def geocoder(monkeypatch):
    """The Census geocoder finds "1 Found St" and nothing else."""
    def fake(line):
        return GEOCODED if line and line.startswith("1 Found St") else None
    monkeypatch.setattr(geocode_service, "geocode_us_address", fake)


def _tag() -> str:
    return uuid.uuid4().hex[:8]


def _vendor(tag: str, name: str, **over) -> dict:
    return {
        "business_name": f"{name} {tag}",
        "services": ["catering"],
        "public_phone": f"732-555-{abs(hash(name + tag)) % 10000:04d}",
        "website_url": f"https://{name.lower().replace(' ', '')}-{tag}.example.com/menu",
        **over,
    }


def _import(batch, headers=None):
    resp = client.post("/admin/listings/import", json=batch, headers=headers or _admin())
    assert resp.status_code == 200, resp.text
    return resp.json()


def _set_range(metro, key, low, high, unit="event", headers=None):
    resp = client.put(
        "/admin/typical-prices",
        json={"metro": metro, "service_key": key, "low": low, "high": high, "price_unit": unit},
        headers=headers or _admin(),
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def _packages(vendor_id):
    db = TestingSessionLocal()
    rows = db.query(Service).filter(Service.vendor_id == vendor_id).all()
    db.expunge_all()
    db.close()
    return rows


def _vendor_row(vendor_id):
    db = TestingSessionLocal()
    v = db.get(Vendor, vendor_id)
    db.expunge(v)
    db.close()
    return v


# ── Town and ZIP centers ─────────────────────────────────────────────


def test_town_and_zip_centers_cover_towns_the_city_list_lacks():
    edison = places.town_center("Edison", "NJ")
    assert edison and abs(edison[0] - 40.50) < 0.1
    assert places.town_center("South Plainfield", "nj")
    assert places.town_center("Edison Township", "NJ") == edison
    assert places.town_center("Downers Grove", "IL")
    assert places.town_center("Fremont", "CA")
    assert places.town_center("Nowhereville", "NJ") is None
    z = places.zip_center("08817")
    assert z and abs(z[1] - -74.39) < 0.1


# ── Import ───────────────────────────────────────────────────────────


def test_import_creates_pinned_hidden_drafts_and_reports(geocoder):
    tag = _tag()
    metro = f"m{tag}"
    _set_range(metro, "catering", 30, 50, unit="person")
    report = _import({
        "metro": metro,
        "checked_on": "2026-12-28",
        "vendors": [
            _vendor(tag, "Found Caterer", address={"line1": "1 Found St", "city": "Edison", "state": "NJ", "zip": "08817"},
                    packages=[{"name": "Silver menu", "service_key": "catering", "price": 42, "price_unit": "person",
                               "checked_on": "2026-11-02"}]),
            _vendor(tag, "Missed Caterer", address={"line1": "9 Lost Rd", "city": "Edison", "state": "NJ", "zip": "08820"}),
            _vendor(tag, "Town Artist", services=["mehndi_artist"], city="South Plainfield", state="NJ"),
            _vendor(tag, "Nowhere DJ", services=["dj"], flags=["phone only on Instagram"]),
            _vendor(tag, "No Contact", public_phone=None),
        ],
    })
    by_name = {c["business_name"].rsplit(" ", 1)[0]: c for c in report["created"]}
    assert set(by_name) == {"Found Caterer", "Missed Caterer", "Town Artist", "Nowhere DJ"}
    assert report["skipped"] == [{"business_name": f"No Contact {tag}", "reason": "No phone or email"}]

    found = _vendor_row(by_name["Found Caterer"]["vendor_id"])
    assert (found.latitude, found.longitude) == GEOCODED
    assert found.hidden_at is not None and found.metro == metro
    assert found.info_checked_on == "2026-12-28"
    assert found.travel_radius_miles == 30
    assert by_name["Found Caterer"]["review_flags"] == []

    # Geocoder miss: the ZIP's center, flagged.
    missed = _vendor_row(by_name["Missed Caterer"]["vendor_id"])
    assert (missed.latitude, missed.longitude) == places.zip_center("08820")
    assert "check_pin" in by_name["Missed Caterer"]["review_flags"]

    # Only a town, and one the client app's city list doesn't have.
    town = _vendor_row(by_name["Town Artist"]["vendor_id"])
    assert (town.latitude, town.longitude) == places.town_center("South Plainfield", "NJ")
    assert by_name["Town Artist"]["review_flags"] == []

    # No town at all: no pin, flagged, and the research note kept.
    assert by_name["Nowhere DJ"]["has_pin"] is False
    assert set(by_name["Nowhere DJ"]["review_flags"]) == {"needs_town", "phone only on Instagram"}
    assert {c["business_name"] for c in report["flagged"]} == {
        f"Missed Caterer {tag}", f"Nowhere DJ {tag}",
    }

    # Prices: published kept with its date; else the metro's typical range.
    [silver] = _packages(found.vendor_id)
    assert (silver.price, silver.price_source, silver.price_checked_on) == (42, "published", "2026-11-02")
    [typical] = _packages(missed.vendor_id)
    assert (typical.price_source, typical.price, typical.price_low, typical.price_high, typical.price_unit) == (
        "typical", 40, 30, 50, "person",
    )
    # No range set for mehndi in this metro: on request.
    [mehndi] = _packages(town.vendor_id)
    assert (mehndi.price_source, mehndi.price, mehndi.service_key) == ("on_request", 0, "mehndi_artist")


def test_import_flags_duplicates_and_skips_a_repeat(geocoder):
    tag = _tag()
    first = _vendor(tag, "Spice Route", city="Edison", state="NJ")
    report = _import({"metro": "nj", "vendors": [first]})
    original = report["created"][0]["vendor_id"]

    # The same file again: already listed.
    again = _import({"metro": "nj", "vendors": [first]})
    assert again["created"] == []
    assert again["skipped"][0]["reason"] == "Already listed"

    # A different name on the same website: created, flagged.
    twin = {**_vendor(tag, "Spice Route Catering", city="Edison", state="NJ"), "website_url": first["website_url"]}
    flagged = _import({"metro": "nj", "vendors": [twin]})
    assert flagged["created"][0]["review_flags"] == [f"possible_duplicate:{original}"]

    # Same phone, different site and name: flagged too.
    by_phone = {**_vendor(tag, "Other Name", city="Iselin", state="NJ"), "public_phone": "(732) " + first["public_phone"][4:]}
    assert _import({"vendors": [by_phone]})["created"][0]["review_flags"] == [f"possible_duplicate:{original}"]


def test_import_keeps_a_taken_instagram_handle_in_the_notes(geocoder):
    tag = _tag()
    handle = f"spice_{tag}"
    _import({"vendors": [_vendor(tag, "Insta One", city="Edison", state="NJ", instagram_username=handle)]})
    report = _import({"vendors": [_vendor(tag, "Insta Two", city="Edison", state="NJ", instagram_username="@" + handle)]})
    created = report["created"][0]
    assert "instagram_taken" in created["review_flags"]
    vendor = _vendor_row(created["vendor_id"])
    assert vendor.instagram_username is None
    assert handle in vendor.admin_notes


def test_a_bad_package_skips_its_vendor_and_leaves_no_draft(geocoder):
    tag = _tag()
    report = _import({"vendors": [
        _vendor(tag, "Bad Pkg", city="Edison", state="NJ", packages=[{"service_key": "not-a-service"}]),
    ]})
    assert report["created"] == []
    assert "Unknown service" in report["skipped"][0]["reason"]
    listed = client.get("/admin/listings", headers=_admin()).json()
    assert not [x for x in listed if x["business_name"] == f"Bad Pkg {tag}"]


def test_import_and_typical_prices_are_admin_only():
    headers = make_auth_headers(_user("plain"))
    assert client.post("/admin/listings/import", json={"vendors": []}, headers=headers).status_code == 403
    assert client.get("/admin/typical-prices", headers=headers).status_code == 403
    assert client.put("/admin/typical-prices", json={"metro": "nj", "service_key": "dj"}, headers=headers).status_code == 403
    assert client.post("/admin/listings/x/approve", headers=headers).status_code == 403


# ── Approve ──────────────────────────────────────────────────────────


def test_san_francisco_is_pinned_in_the_city_not_offshore():
    # The Gazetteer's point is out by the Farallon Islands.
    for metro in (None, "bay_area"):
        lat, lng = places.town_center("San Francisco", "CA", metro)
        assert abs(lat - 37.77) < 0.05 and abs(lng - -122.42) < 0.05


def test_same_named_towns_pick_the_one_near_the_metro():
    # New Jersey has two Monroe Townships: Middlesex County (near Edison)
    # and Gloucester County, about 80 km south.
    both = places.town_centers("Monroe Township", "NJ")
    assert len(both) == 2
    middlesex = places.town_center("Monroe Township", "NJ", "nj")
    assert abs(middlesex[0] - 40.32) < 0.05 and abs(middlesex[1] - -74.43) < 0.05
    # Without a metro it's still some Monroe, but no guarantee which.
    assert places.town_center("Monroe", "NJ") in both
    # A township and the borough inside it are one town, not two.
    assert len(places.town_centers("Princeton", "NJ")) == 1


def test_import_flags_a_town_whose_name_is_shared(geocoder):
    tag = _tag()
    headers = _admin()
    created = _import({"metro": "nj", "vendors": [
        _vendor(tag, "Monroe DJ", city="Monroe Township", state="NJ"),
    ]}, headers)["created"][0]
    row = _vendor_row(created["vendor_id"])
    assert (row.latitude, row.longitude) == places.town_center("Monroe", "NJ", "nj")
    assert "check_pin" in created["review_flags"]


def test_approve_is_refused_without_a_pin_until_a_town_is_picked(geocoder):
    tag = _tag()
    headers = _admin()
    created = _import({"vendors": [_vendor(tag, "Pinless DJ", services=["dj"])]}, headers)["created"][0]
    vid = created["vendor_id"]
    resp = client.post(f"/admin/listings/{vid}/approve", headers=headers)
    assert resp.status_code == 409 and "pin" in resp.json()["detail"]
    # Unhiding by PATCH is held to the same rule.
    assert client.patch(f"/admin/listings/{vid}", json={"hidden": False}, headers=headers).status_code == 409

    # The town picker: a town fills the pin and clears the flag.
    picked = client.patch(f"/admin/listings/{vid}", json={"city": "Jersey City", "state": "NJ"}, headers=headers).json()
    assert picked["latitude"] is not None and "needs_town" not in picked["review_flags"]
    approved = client.post(f"/admin/listings/{vid}/approve", headers=headers)
    assert approved.status_code == 200, approved.text
    assert approved.json()["hidden"] is False
    assert approved.json()["review_flags"] == []
    # Out of other tests' searches.
    client.patch(f"/admin/listings/{vid}", json={"hidden": True}, headers=headers)


# ── Typical prices ───────────────────────────────────────────────────


def test_a_range_change_reprices_typical_and_on_request_packages(geocoder):
    tag = _tag()
    metro = f"m{tag}"
    headers = _admin()
    report = _import({"metro": metro, "vendors": [
        _vendor(tag, "Range DJ", services=["dj"], city="Edison", state="NJ"),
        _vendor(tag, "Priced DJ", services=["dj"], city="Edison", state="NJ",
                packages=[{"service_key": "dj", "price": 1500, "price_unit": "event"}]),
    ]}, headers)
    range_id, priced_id = (c["vendor_id"] for c in report["created"])
    assert _packages(range_id)[0].price_source == "on_request"

    out = _set_range(metro, "dj", 1000, 2000, headers=headers)
    assert out["packages_repriced"] == 1
    [pkg] = _packages(range_id)
    assert (pkg.price_source, pkg.price, pkg.price_low, pkg.price_high) == ("typical", 1500, 1000, 2000)
    # A published price is the vendor's own and stays.
    assert _packages(priced_id)[0].price_source == "published"

    _set_range(metro, "dj", 1200, 3000, headers=headers)
    assert _packages(range_id)[0].price == 2100

    listed = client.get("/admin/typical-prices", headers=headers).json()
    assert {"metro": metro, "service_key": "dj", "low": 1200, "high": 3000}.items() <= next(
        r for r in listed if r["metro"] == metro
    ).items()

    # Clearing the range puts the package back on request.
    cleared = client.put("/admin/typical-prices", json={"metro": metro, "service_key": "dj"}, headers=headers)
    assert cleared.json()["cleared"] is True
    assert _packages(range_id)[0].price_source == "on_request"

    bad = client.put("/admin/typical-prices", json={"metro": metro, "service_key": "dj", "low": 500, "high": 100}, headers=headers)
    assert bad.status_code == 400


def test_on_request_packages_stay_out_of_price_filters(geocoder):
    tag = _tag()
    headers = _admin()
    created = _import({"metro": f"m{tag}", "vendors": [
        _vendor(tag, "Ask Us Caterer", city="Edison", state="NJ",
                packages=[{"name": f"Ask {tag}", "service_key": "catering"}]),
    ]}, headers)["created"][0]
    vid = created["vendor_id"]
    assert client.post(f"/admin/listings/{vid}/approve", headers=headers).status_code == 200
    edison = places.town_center("Edison", "NJ")
    params = {"latitude": edison[0], "longitude": edison[1], "service_name": f"Ask {tag}"}

    rows = client.get("/vendors/search", params=params).json()["items"]
    mine = [r for r in rows if r["vendor_id"] == vid]
    assert mine and mine[0]["price_source"] == "on_request" and mine[0]["estimated_total"] is None

    filtered = client.get("/vendors/search", params={**params, "max_price": 100000}).json()["items"]
    assert not [r for r in filtered if r["vendor_id"] == vid]

    # The package page says where its price came from.
    service_id = _packages(vid)[0].service_id
    assert client.get(f"/services/{service_id}").json()["price_source"] == "on_request"
    client.patch(f"/admin/listings/{vid}", json={"hidden": True}, headers=headers)


def test_admin_package_price_sources(geocoder):
    tag = _tag()
    metro = f"m{tag}"
    headers = _admin()
    _set_range(metro, "catering", 20, 40, unit="person", headers=headers)
    vid = _import({"metro": metro, "vendors": [
        _vendor(tag, "Hand Caterer", city="Edison", state="NJ", packages=[{"service_key": "catering", "price": 30, "price_unit": "person"}]),
    ]}, headers)["created"][0]["vendor_id"]

    made = client.post(f"/admin/listings/{vid}/packages", json={
        "name": "Gold", "price": 55, "price_unit": "person", "service_key": "catering",
        "price_checked_on": "2026-12-01",
    }, headers=headers).json()
    assert (made["price_source"], made["price_checked_on"]) == ("published", "2026-12-01")

    typical = client.patch(f"/admin/packages/{made['service_id']}", json={"price_source": "typical"}, headers=headers).json()
    assert (typical["price_source"], typical["price"], typical["price_low"]) == ("typical", 30, 20)


def test_published_prices_are_listed_for_setting_ranges(geocoder):
    tag = _tag()
    metro = f"m{tag}"
    headers = _admin()
    _import({"metro": metro, "vendors": [
        _vendor(tag, "Pub One", city="Edison", state="NJ",
                packages=[{"service_key": "catering", "price": 55, "price_unit": "person", "checked_on": "2026-12-01"}]),
        _vendor(tag, "Pub Two", city="Edison", state="NJ", packages=[{"service_key": "catering"}]),
    ]}, headers)
    rows = client.get("/admin/typical-prices/published", headers=headers).json()
    mine = next(r for r in rows if r["metro"] == metro)
    assert mine["service_key"] == "catering"
    assert [p["price"] for p in mine["prices"]] == [55]
    assert client.get("/admin/typical-prices/published", headers=make_auth_headers(_user("p"))).status_code == 403
