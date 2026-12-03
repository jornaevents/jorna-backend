"""The one pricer (app/services/pricing.py): what a package costs for one
function, and that booking totals and search estimates both go through it."""
from types import SimpleNamespace

import pytest

from app.services.booking_service import (
    canonical_price_unit,
    estimate_amount_cents,
    resolve_total_cents,
)
from app.services.pricing import (
    Quantities,
    normalize_unit,
    package_total_cents,
    quantities,
    rate_total_cents,
)
from app.services.vendor_service import _search_estimate


def _service(price, price_unit, included_hours=None, overtime_rate_cents=None):
    return SimpleNamespace(
        price=price, price_unit=price_unit,
        included_hours=included_hours, overtime_rate_cents=overtime_rate_cents,
    )


# ── The table in plan v2 ─────────────────────────────────────────────

@pytest.mark.parametrize("unit, q, expected", [
    ("person", Quantities(guests=200), 1_700_000),        # $85 x 200
    ("hour", Quantities(hours=5), 42_500),                # $85 x 5 h
    ("day", Quantities(days=1), 8_500),
    ("performer", Quantities(performers=4), 34_000),
    ("event", Quantities(guests=200), 8_500),             # flat: the price
    (None, Quantities(), 8_500),
])
def test_each_unit(unit, q, expected):
    assert package_total_cents(85, unit, q) == expected


def test_included_hours_are_a_base_and_extra_hours_go_at_overtime():
    # $350 x 4 h = $1,400; a 6 h function = $2,100 at the hourly rate.
    assert rate_total_cents(350, "hour", Quantities(hours=4), included_hours=4) == 140_000
    assert rate_total_cents(350, "hour", Quantities(hours=6), included_hours=4) == 210_000
    # A shorter function still pays the base.
    assert rate_total_cents(350, "hour", Quantities(hours=2), included_hours=4) == 140_000
    # The package's overtime rate prices the extra hours.
    assert rate_total_cents(
        350, "hour", Quantities(hours=6), included_hours=4, overtime_rate_cents=40_000,
    ) == 220_000
    # Hours still unknown: no total, even with included hours.
    assert rate_total_cents(350, "hour", Quantities(), included_hours=4) is None


def test_included_hours_only_change_per_hour_pricing():
    # A flat package's included hours describe what it covers; they don't
    # price it.
    assert package_total_cents(2400, "event", Quantities(hours=8), included_hours=6) == 240_000
    assert package_total_cents(1200, "day", Quantities(days=2), included_hours=6) == 240_000


def test_unknown_quantity_is_none_not_the_rate():
    for unit in ("person", "hour", "day", "performer"):
        assert package_total_cents(100, unit, Quantities()) is None
    assert package_total_cents(100, "hour", Quantities(hours=25)) is None


def test_quantities_from_a_bookings_fields():
    q = quantities(
        guest_count=150, performer_count=3, date_iso="2030-05-01", date_end="2030-05-03",
        time_start="8:00 PM", time_end="1:00 AM",
    )
    assert q == Quantities(guests=150, performers=3, days=3, hours=5)
    assert quantities(time_start="TBD", time_end="5 PM").hours is None


def test_performer_is_a_stored_unit():
    assert normalize_unit("per dancer") == "performer"
    assert canonical_price_unit("Per Performer") == "performer"
    with pytest.raises(ValueError):
        canonical_price_unit("per vibe")


# ── Callers agree ────────────────────────────────────────────────────

def test_booking_estimate_prices_included_hours():
    svc = _service(350, "hour", included_hours=4, overtime_rate_cents=40_000)
    assert estimate_amount_cents(svc, time_start="5:00 PM", time_end="11:00 PM") == 220_000
    assert estimate_amount_cents(svc, time_start="5:00 PM", time_end="7:00 PM") == 140_000
    # Flat stays None ("nothing to multiply"), as before.
    assert estimate_amount_cents(_service(2400, "event"), guest_count=100) is None


def test_resolve_total_uses_the_same_price():
    svc = _service(350, "hour", included_hours=4)
    booking = SimpleNamespace(
        amount_cents=None, guest_count=None, performer_count=None,
        date_iso="2030-05-01", date_end=None, time_start="17:00", time_end="23:00",
    )
    assert resolve_total_cents(booking, svc) == 210_000
    # A stored price still wins.
    booking.amount_cents = 99_00
    assert resolve_total_cents(booking, svc) == 99_00


def test_search_estimate_matches_the_booking():
    svc = _service(350, "hour", included_hours=4, overtime_rate_cents=40_000)
    assert _search_estimate(
        svc.price, svc.price_unit, hours=6,
        included_hours=svc.included_hours, overtime_rate_cents=svc.overtime_rate_cents,
    ) == 2200.0
    assert _search_estimate(85, "per head", guests=200) == 17000.0
    assert _search_estimate(2400, "event") == 2400.0
    assert _search_estimate(0, "event") is None
    assert _search_estimate(85, "person") is None
