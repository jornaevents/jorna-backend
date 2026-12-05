"""Vibe words and traditions (PR 2b).

What matters: only known keys are stored, at most three vibe words, a
package's older single `vibe` and its new `vibes` never disagree, and
GET /taxonomy lists all three so the apps don't hard-code them.
"""
import uuid

import pytest

from app import taxonomy
from app.db.models import User
from app.services.vendor_service import create_vendor
from tests.test_api import TestingSessionLocal, client, make_auth_headers_from_parts


def _headers(tag, vendor=False):
    db = TestingSessionLocal()
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"vibe_{tag}_{uid}@t.com", username=f"vibe_{tag}_{uid}", password="pw", phone="1",
        f_name="V", l_name="T", age=30, location="Edison, NJ", gender="F",
        language="EN", token_version=0, latitude=40.5, longitude=-74.4,
    )
    db.add(user)
    db.commit()
    if vendor:
        create_vendor(user_id=user.user_id, bio="b", category="photographer", db=db)
    headers = make_auth_headers_from_parts(user.user_id, user.email, 0)
    db.close()
    return headers


def test_taxonomy_lists_vibe_words_groups_and_traditions():
    body = client.get("/taxonomy").json()
    assert [w["key"] for w in body["vibe_words"]][:2] == ["elegant", "traditional"]
    assert "photo_video" in body["vibe_groups"]
    assert {"key": "punjabi", "label": "Punjabi"} in body["traditions"]


def test_clean_vibes_lowercases_dedupes_and_limits():
    assert taxonomy.clean_vibes([" Modern", "modern", "playful"]) == ["modern", "playful"]
    assert taxonomy.clean_vibes(None) == []
    with pytest.raises(taxonomy.TaxonomyError):
        taxonomy.clean_vibes(["elegant", "modern", "playful", "minimal"])
    with pytest.raises(taxonomy.TaxonomyError):
        taxonomy.clean_vibes(["boho"])


# ── Vendors ───────────────────────────────────────────────────────────

def test_a_vendor_saves_vibe_words_and_traditions():
    headers = _headers("vendor", vendor=True)
    r = client.patch("/vendors/me", headers=headers, json={"vibes": ["Modern"], "traditions": ["sikh", "punjabi"]})
    assert r.status_code == 200, r.text
    assert r.json()["vibes"] == ["modern"]
    assert r.json()["traditions"] == ["sikh", "punjabi"]

    cleared = client.patch("/vendors/me", headers=headers, json={"vibes": None}).json()
    assert cleared["vibes"] == [] and cleared["traditions"] == ["sikh", "punjabi"]


@pytest.mark.parametrize("body", [
    {"vibes": ["elegant", "modern", "playful", "minimal"]},
    {"vibes": ["boho"]},
    {"traditions": ["klingon"]},
])
def test_a_vendor_cannot_save_unknown_or_too_many(body):
    r = client.patch("/vendors/me", headers=_headers("bad", vendor=True), json=body)
    assert r.status_code == 422


# ── Packages ──────────────────────────────────────────────────────────

def _package(headers, **extra):
    r = client.post("/services", headers=headers, json={"name": "Photos", "price": 2000, **extra})
    assert r.status_code == 200, r.text
    return r.json()


def test_package_vibes_and_vibe_stay_in_step():
    headers = _headers("pkg", vendor=True)
    pkg = _package(headers, vibes=["fusion", "modern"])
    assert pkg["vibes"] == ["fusion", "modern"] and pkg["vibe"] == "fusion"

    # An older client setting only `vibe` replaces the list.
    url = f"/services/{pkg['service_id']}"
    old = client.patch(url, headers=headers, json={"vibe": "Elegant"}).json()
    assert old["vibe"] == "elegant" and old["vibes"] == ["elegant"]

    cleared = client.patch(url, headers=headers, json={"vibes": []}).json()
    assert cleared["vibe"] is None and cleared["vibes"] == []


def test_a_package_created_the_old_way_gets_its_vibe_as_a_list():
    pkg = _package(_headers("old", vendor=True), vibe="minimal")
    assert pkg["vibes"] == ["minimal"]


def test_a_package_with_four_vibe_words_is_refused():
    r = client.post(
        "/services", headers=_headers("four", vendor=True),
        json={"name": "P", "price": 1, "vibes": ["elegant", "modern", "playful", "minimal"]},
    )
    assert r.status_code == 422


# ── Events ────────────────────────────────────────────────────────────

def test_an_event_saves_its_traditions():
    headers = _headers("host")
    r = client.post("/events", headers=headers, json={
        "name": "Wedding", "date_iso": "2027-06-05", "location": "Edison, NJ", "traditions": ["Gujarati"],
    })
    assert r.status_code == 201, r.text
    assert r.json()["traditions"] == ["gujarati"]

    patched = client.patch(f"/events/{r.json()['event_id']}", headers=headers, json={"traditions": ["fusion"]})
    assert patched.json()["traditions"] == ["fusion"]
    assert client.patch(
        f"/events/{r.json()['event_id']}", headers=headers, json={"traditions": ["nope"]},
    ).status_code == 422
