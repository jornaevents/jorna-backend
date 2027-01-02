"""Suggest vendors v2 (PR 4): filters, scores, plan building and the two
endpoints.

The test database is shared with every other test, so filter tests look only
at the vendors they made, and the end-to-end ones run in Fairbanks, AK, far
from everyone else's vendors.
"""
import uuid
from types import SimpleNamespace

import pytest

from app import config
from app.db.models import (
    Booking,
    Bundle,
    Event,
    EventFunction,
    Service,
    SuggestionRun,
    User,
    VibeBoardImage,
)
from app.services import suggestion_service as ss
from app.services.vendor_service import create_vendor
from tests.test_api import TestingSessionLocal, client, make_auth_headers_from_parts

HERE = (64.84, -147.72)  # Fairbanks
DATE = "2027-07-10"


# ── Scores ────────────────────────────────────────────────────────────

def test_budget_score():
    assert ss.budget_score(100_00, 100_00) == 1.0
    assert ss.budget_score(115_00, 100_00) == pytest.approx(0.5)
    assert ss.budget_score(130_00, 100_00) == 0.0
    assert ss.budget_score(None, 100_00) == 0.35


def test_access_score():
    assert ss.access_score(0, 30) == 1.0
    assert ss.access_score(30, 30) == pytest.approx(0.6)
    assert ss.access_score(60, 30) == pytest.approx(0.2)


def test_vibe_score_is_the_share_of_the_clients_word_weight():
    words = {"elegant": 2, "traditional": 1, "modern": 1}
    assert ss.vibe_score(["elegant", "playful"], words) == (0.5, ["elegant"])
    assert ss.vibe_score([], words) == (0.5, [])


def test_one_five_star_review_reads_as_about_4_4():
    assert ss.review_score(5.0, 1) == pytest.approx((4.4 - 1) / 4)
    assert ss.review_score(0.0, 0) == 0.5


def test_tradition_bonus():
    assert ss.tradition_bonus(["sikh", "punjabi"], ["punjabi"]) == 0.08
    assert ss.tradition_bonus(["sikh"], ["punjabi", "sikh"]) == 0.04
    assert ss.tradition_bonus([], ["punjabi"]) == 0.0


def test_vibe_counts_only_where_the_look_matters_and_the_client_answered():
    words = {"elegant": 1}
    assert ss.vibe_weight("photography", words) == 0.17
    assert ss.vibe_weight("catering", words) == 0.05
    assert ss.vibe_weight("dj", words) == 0.0
    assert ss.vibe_weight("photography", {}) == 0.0


def test_split_budget_keeps_set_figures_and_shares_the_rest():
    shares = ss.split_budget(10_000_00, ["venue", "photography"], {"photography": 2000})
    assert shares == {"venue": 8_000_00, "photography": 2_000_00}
    even = ss.split_budget(3_800_00, ["venue", "photography"])
    assert even["venue"] == round(3_800_00 * 0.28 / 0.38)
    assert sum(even.values()) == pytest.approx(3_800_00, abs=1)


# ── Plan building, on made-up options ─────────────────────────────────

def _opt(slot, vendor, price, score):
    return SimpleNamespace(
        slot=slot, vendor=SimpleNamespace(vendor_id=vendor), service=object(),
        price_cents=price, score=score,
    )


def test_the_plan_takes_the_best_per_slot_and_never_one_vendor_twice():
    options = {
        "photography": [_opt("photography", "v1", 100, 0.9), _opt("photography", "v2", 100, 0.8)],
        "videography": [_opt("videography", "v1", 100, 0.9), _opt("videography", "v3", 100, 0.7)],
    }
    picks = ss.build_plan(options, 1000)
    assert picks["photography"].vendor.vendor_id == "v1"
    assert picks["videography"].vendor.vendor_id == "v3"


def test_an_over_budget_plan_trades_down_where_it_loses_least():
    options = {
        "venue": [_opt("venue", "a", 800, 0.9), _opt("venue", "b", 500, 0.5)],
        "catering": [_opt("catering", "c", 600, 0.9), _opt("catering", "d", 300, 0.85)],
    }
    picks = ss.build_plan(options, 1000)  # 1400 is 40% over
    assert picks["catering"].vendor.vendor_id == "d"  # loses 0.05, not 0.4
    assert picks["venue"].vendor.vendor_id == "a"  # 1100 is within 10%


def _trimmed_then_upgraded(best_photo_score):
    """Venue and photos too dear together: the plan trades down both, which
    frees money, and then trades the photos back up if that's clearly better."""
    v1, v2 = _opt("venue", "v1", 900, 0.9), _opt("venue", "v2", 200, 0.75)
    p1, p2 = _opt("photography", "p1", 300, best_photo_score), _opt("photography", "p2", 150, 0.8)
    picks = ss.build_plan({"venue": [v1, v2], "photography": [p1, p2]}, 900)
    return picks, p1, p2, v2


def test_money_a_cheaper_venue_frees_goes_to_better_photos():
    picks, p1, _, v2 = _trimmed_then_upgraded(0.9)
    assert picks["venue"] is v2 and picks["photography"] is p1


def test_leftover_money_buys_only_a_clearly_better_package():
    picks, _, p2, _ = _trimmed_then_upgraded(0.83)  # +0.03 isn't worth it
    assert picks["photography"] is p2


# ── Filters, against the database ─────────────────────────────────────

def _user(db, pin=HERE):
    uid = uuid.uuid4().hex[:8]
    user = User(
        email=f"sg_{uid}@t.com", username=f"sg_{uid}", password="pw", phone="1", f_name="S",
        l_name="G", age=30, location="Fairbanks, AK", gender="F", language="EN", token_version=0,
        latitude=pin[0] if pin else None, longitude=pin[1] if pin else None,
    )
    db.add(user)
    db.commit()
    return user


def _vendor(db, *, pin=HERE, radius=30, long_distance=False, vibes=None, traditions=None):
    user = _user(db, pin)
    create_vendor(user_id=user.user_id, bio="b", category="photographer", db=db)
    from app.db.models import Vendor

    vendor = db.query(Vendor).filter(Vendor.user_id == user.user_id).first()
    vendor.travel_radius_miles = radius
    vendor.open_to_long_distance = long_distance
    vendor.vibes = vibes
    vendor.traditions = traditions
    db.commit()
    return vendor


def _package(db, vendor, key="photography", price=2000, price_unit="event", **extra):
    service = Service(
        vendor_id=vendor.vendor_id, name=f"{key} package", price=price, price_unit=price_unit,
        category="photography", service_key=key, experience="5", status="active", **extra,
    )
    db.add(service)
    db.commit()
    return service


def _ask(**extra):
    return ss.Ask(anchor=HERE, budget_cents=10_000_00, shares={"photography": 3_000_00, "venue": 7_000_00},
                  date_iso=DATE, **extra)


@pytest.fixture
def db():
    session = TestingSessionLocal()
    yield session
    session.close()


def _ids(options, *vendors):
    mine = {v.vendor_id for v in vendors}
    return {o.vendor.vendor_id for o in options if o.vendor.vendor_id in mine}


def test_vendors_are_kept_by_travel_radius_or_willingness_to_travel(db):
    near = _vendor(db, pin=(64.90, -147.70))  # ~4 mi
    far = _vendor(db, pin=(61.22, -149.90))  # Anchorage, ~260 mi
    traveler = _vendor(db, pin=(61.22, -149.90), long_distance=True)
    unplaced = _vendor(db, pin=None)
    for v in (near, far, traveler, unplaced):
        _package(db, v)
    found = _ids(ss.candidates("photography", _ask(), db), near, far, traveler, unplaced)
    assert found == {near.vendor_id, traveler.vendor_id}


def test_a_venue_is_measured_from_where_it_stands(db):
    owner_far_away = _vendor(db, pin=(40.7, -74.0))
    hall = _package(db, owner_far_away, key="venue", venue_latitude=64.85, venue_longitude=-147.70)
    distant_hall = _package(db, owner_far_away, key="venue", venue_latitude=61.22, venue_longitude=-149.90)
    found = {o.service.service_id for o in ss.candidates("venue", _ask(), db)}
    assert hall.service_id in found and distant_hall.service_id not in found


def test_nobody_in_range_widens_the_search_once_and_says_so(db):
    just_out = _vendor(db, pin=(64.84, -148.65), radius=20)  # ~28 mi, within 1.5 × 20
    _package(db, just_out)
    assert just_out.vendor_id not in _ids(ss.candidates("photography", _ask(), db), just_out)
    stretched = [o for o in ss.candidates("photography", _ask(), db, stretch=1.5) if o.vendor is just_out]
    assert stretched and stretched[0].stretched


def _booking(db, vendor, service, **extra):
    booking = Booking(
        user_id=vendor.user_id, vendor_id=vendor.vendor_id, service_id=service.service_id,
        date_iso=DATE, time_start="TBD", time_end="TBD", location="x", **extra,
    )
    db.add(booking)
    db.commit()


def test_only_a_confirmed_booking_makes_a_vendor_busy(db):
    confirmed, pending, held = _vendor(db), _vendor(db), _vendor(db)
    for v, extra in (
        (confirmed, {"status": "approved"}),
        (pending, {"status": "pending"}),
        (held, {"status": "approved", "contract_token": uuid.uuid4().hex, "contract_status": "sent"}),
    ):
        _booking(db, v, _package(db, v), **extra)
    busy = ss.busy_vendor_ids(_ask(), db)
    assert confirmed.vendor_id in busy
    assert pending.vendor_id not in busy and held.vendor_id not in busy


def test_a_negotiable_package_is_priced_on_request(db):
    vendor = _vendor(db)
    _package(db, vendor, negotiable=True)
    [option] = [o for o in ss.candidates("photography", _ask(), db) if o.vendor.vendor_id == vendor.vendor_id]
    assert option.price_cents is None


def test_package_words_override_the_vendors_and_matching_words_are_named(db):
    vendor = _vendor(db, vibes=["modern"], traditions=["punjabi"])
    package = _package(db, vendor, vibes=["elegant", "traditional"])
    [option] = [o for o in ss.candidates("photography", _ask(), db) if o.service is package]
    plain = ss.score(option, _ask()).score
    scored = ss.score(option, _ask(words={"elegant": 2, "modern": 1}, traditions=["punjabi"]))
    assert scored.matched_vibes == ["elegant"]
    assert scored.score != plain


# ── The endpoints ─────────────────────────────────────────────────────

@pytest.fixture
def enabled(monkeypatch):
    monkeypatch.setattr(config, "SUGGESTIONS_ENABLED", True)


@pytest.fixture
def host(db):
    # Somewhere in Alaska no other test's vendors are.
    import random

    pin = (random.uniform(56, 70), random.uniform(-160, -142))
    owner = _user(db)
    event = Event(user_id=owner.user_id, name="Wedding", date_iso=DATE, location="Fairbanks, AK", guest_count=150)
    db.add(event)
    db.commit()
    fn = EventFunction(event_id=event.event_id, name="Sangeet", date_iso=DATE, latitude=pin[0], longitude=pin[1],
                       location="1 Main St, Fairbanks, AK 99701", sort_order=0)
    db.add(fn)
    db.commit()
    return SimpleNamespace(
        event_id=event.event_id, function_id=fn.function_id, user_id=owner.user_id, pin=pin,
        headers=make_auth_headers_from_parts(owner.user_id, owner.email, 0),
    )


def _suggest(host, **body):
    return client.post(
        f"/events/{host.event_id}/suggestions", headers=host.headers,
        json={"function_id": host.function_id, "budget": 10_000, "slots": ["photography"], **body},
    )


def test_the_endpoints_are_off_until_the_flag_is_on(host):
    assert _suggest(host).status_code == 404
    assert client.post(
        f"/events/{host.event_id}/suggestions/accept", headers=host.headers,
        json={"function_id": host.function_id},
    ).status_code == 404


def test_a_plan_picks_the_nearby_vendor_and_logs_the_run(enabled, host, db):
    near = _vendor(db, pin=host.pin)
    mine = _package(db, near, price=2500)
    r = _suggest(host)
    assert r.status_code == 200, r.text
    body = r.json()
    [slot] = body["slots"]
    assert slot["pick"]["service_id"] == mine.service_id
    assert body["total_cents"] == 2500_00 and body["over_cents"] == 0

    run = db.get(SuggestionRun, body["run_id"])
    assert run.shown["photography"][0] == mine.service_id
    assert run.inputs["budget_cents"] == 10_000_00


def test_an_unpriced_pick_is_named_not_counted(enabled, host, db, monkeypatch):
    vendor = _vendor(db, pin=host.pin)
    _package(db, vendor, negotiable=True)
    # Other tests leave priced photographers who travel anywhere, and one can
    # outscore an unpriced pick from the random pin: consider only this one.
    real = ss.candidates
    monkeypatch.setattr(ss, "candidates", lambda *a, **k: [
        o for o in real(*a, **k) if o.vendor.vendor_id == vendor.vendor_id])
    body = _suggest(host, slots=["photography"]).json()
    assert body["slots"][0]["pick"]["price_cents"] is None
    assert body["unpriced_slots"] == ["photography"] and body["total_cents"] == 0


def test_hearted_photos_and_traditions_reach_the_score(enabled, host, db):
    db.query(VibeBoardImage).filter(VibeBoardImage.image_url == "https://img.example.com/sg.jpg").delete()
    photo = VibeBoardImage(image_url="https://img.example.com/sg.jpg", words=["elegant"], sort_order=0)
    db.add(photo)
    event = db.get(Event, host.event_id)
    db.flush()
    event.vibe_picks, event.traditions = [photo.image_id], ["sikh"]
    db.commit()
    _package(db, _vendor(db, pin=host.pin, traditions=["sikh"]), vibes=["elegant"])
    pick = _suggest(host).json()["slots"][0]["pick"]
    assert pick["matched_vibes"] == ["elegant"]


def test_a_function_with_no_address_or_venue_is_asked_for_one(enabled, host, db):
    fn = db.get(EventFunction, host.function_id)
    fn.latitude = fn.longitude = None
    db.commit()
    r = _suggest(host)
    assert r.status_code == 400 and "address" in r.text


def test_an_unknown_slot_or_someone_elses_event_is_refused(enabled, host, db):
    assert _suggest(host, slots=["spaceships"]).status_code == 400
    stranger = _user(db)
    r = client.post(
        f"/events/{host.event_id}/suggestions", json={"function_id": host.function_id, "budget": 1, "slots": ["dj"]},
        headers=make_auth_headers_from_parts(stranger.user_id, stranger.email, 0),
    )
    assert r.status_code == 404


def _accept(host, **body):
    return client.post(
        f"/events/{host.event_id}/suggestions/accept", headers=host.headers,
        json={"function_id": host.function_id, **body},
    )


def test_accept_adds_drafts_and_remove_deletes_them(enabled, host, db):
    vendor = _vendor(db, pin=host.pin)
    package = _package(db, vendor, price=12, price_unit="person")
    run_id = _suggest(host).json()["run_id"]

    r = _accept(host, run_id=run_id, add=[package.service_id])
    assert r.status_code == 200, r.text
    [added] = r.json()["added"]
    booking = db.get(Booking, added["booking_id"])
    bundle = db.get(Bundle, booking.bundle_id)
    assert booking.status == "pending" and bundle.status == "draft" and bundle.event_id == host.event_id
    assert booking.amount_cents == 12_00 * 150 and booking.date_iso == DATE and booking.guest_count == 150

    # A second pick for the same function goes on the same draft plan.
    other = _package(db, _vendor(db, pin=host.pin), key="videography")
    second = _accept(host, add=[other.service_id]).json()["added"][0]
    assert db.get(Booking, second["booking_id"]).bundle_id == bundle.bundle_id

    assert _accept(host, run_id=run_id, remove=[added["booking_id"]]).status_code == 200
    db.expire_all()
    assert db.get(Booking, added["booking_id"]) is None
    assert [a["added"] for a in db.get(SuggestionRun, run_id).actions] == [[package.service_id], []]


def test_accept_refuses_a_booking_from_another_event(enabled, host, db):
    assert _accept(host, remove=["no-such-booking"]).status_code == 404
    assert _accept(host, add=["no-such-package"]).status_code == 404


def test_a_photographer_already_on_the_event_is_the_only_one_offered_again(enabled, host, db):
    chosen = _vendor(db, pin=host.pin)
    chosen_package = _package(db, chosen, price=3000)
    _package(db, _vendor(db, pin=host.pin), price=1000)
    assert _accept(host, add=[chosen_package.service_id]).status_code == 200

    body = _suggest(host).json()["slots"][0]
    offered = {o["vendor_id"] for o in [body["pick"], *body["alternatives"]] if o}
    assert offered == {chosen.vendor_id}
    assert body["pick"]["on_event"] is True


def test_a_cancelled_or_refunded_vendor_doesnt_count_as_on_the_event(enabled, host, db):
    gone = _vendor(db, pin=host.pin)
    gone_package = _package(db, gone, price=3000)
    other = _vendor(db, pin=host.pin)
    _package(db, other, price=1000)
    [added] = _accept(host, add=[gone_package.service_id]).json()["added"]

    booking = db.get(Booking, added["booking_id"])
    # The refunded one is moved off the date: an approved booking still holds
    # its date (commits_vendor_date), which is a separate rule.
    for status, payment, date in (("cancelled", "unpaid", DATE), ("approved", "refunded", "2099-01-01")):
        booking.status, booking.payment_status, booking.date_iso = status, payment, date
        db.commit()
        body = _suggest(host).json()["slots"][0]
        offered = {o["vendor_id"] for o in [body["pick"], *body["alternatives"]] if o}
        assert {gone.vendor_id, other.vendor_id} <= offered, status
        assert not any(o["on_event"] for o in [body["pick"], *body["alternatives"]] if o)


def test_a_photographer_booked_by_chat_contract_counts_as_on_the_event(enabled, host, db):
    from datetime import datetime

    from app.db.models import Conversation

    chosen = _vendor(db, pin=host.pin)
    chosen_package = _package(db, chosen, price=3000)
    _package(db, _vendor(db, pin=host.pin), price=1000)
    # A contract sent in Messages: no plan, the thread carries the event.
    thread = Conversation(
        subject_type="enquiry", vendor_id=chosen.vendor_id, client_user_id=host.user_id,
        event_id=host.event_id, type="direct", name="Chat", created_at=datetime.utcnow(),
    )
    db.add(thread)
    db.flush()
    db.add(Booking(
        user_id=host.user_id, vendor_id=chosen.vendor_id, service_id=chosen_package.service_id,
        date_iso=DATE, time_start="TBD", time_end="TBD", status="pending", location="Fairbanks, AK",
        conversation_id=thread.conversation_id,
    ))
    db.commit()

    body = _suggest(host).json()["slots"][0]
    offered = {o["vendor_id"] for o in [body["pick"], *body["alternatives"]] if o}
    assert offered == {chosen.vendor_id}


def test_accept_refuses_a_second_photographer(enabled, host, db):
    first = _package(db, _vendor(db, pin=host.pin), price=3000)
    second = _package(db, _vendor(db, pin=host.pin), price=1000)
    assert _accept(host, add=[first.service_id]).status_code == 200
    r = _accept(host, add=[second.service_id])
    assert r.status_code == 409 and "photography" in r.text
    # Both at once is refused too, and nothing is added.
    other_host_pkg = _package(db, _vendor(db, pin=host.pin), price=900)
    assert _accept(host, add=[second.service_id, other_host_pkg.service_id]).status_code == 409


def test_a_direct_contract_on_the_event_counts_as_on_the_event(enabled, host, db):
    chosen = _vendor(db, pin=host.pin)
    chosen_package = _package(db, chosen, price=3000)
    _package(db, _vendor(db, pin=host.pin), price=1000)
    db.add(Booking(
        user_id=host.user_id, vendor_id=chosen.vendor_id, service_id=chosen_package.service_id,
        date_iso=DATE, time_start="TBD", time_end="TBD", status="pending", location="Fairbanks, AK",
        event_id=host.event_id,
    ))
    db.commit()
    body = _suggest(host).json()["slots"][0]
    assert {o["vendor_id"] for o in [body["pick"], *body["alternatives"]] if o} == {chosen.vendor_id}
