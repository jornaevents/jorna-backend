"""What a package costs for one function: the one pricer.

Suggestions, marketplace search estimates, booking totals (and so checkout,
change requests, the chatbot's bundles and contract defaults built from a
booking) all price through here. Before this module the rate x quantity
arithmetic lived in booking_service and again in vendor_service's search
estimate, and a package's included hours were stored but never priced.

A package is priced once per function. A vendor booked for several functions
is priced per function and summed by the caller.

| Unit                     | Price for one function                          |
|--------------------------|-------------------------------------------------|
| person                   | rate x guests                                   |
| hour                     | rate x hours                                    |
| hour, with included hours| rate x included hours as a base; extra hours at |
|                          | the package's overtime rate, else the hourly    |
|                          | rate. A shorter function still pays the base.   |
| day                      | rate x days (end date inclusive)                |
| performer                | rate x performers                               |
| event / none / unknown   | the price itself                                |

A rate whose quantity isn't known has no total (None), never the bare rate:
that's the state checkout refuses to charge in (see resolve_total_cents).

Not covered yet: add-ons, travel fees, tax and catering minimums.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

# The units a price can be stored in (services.price_unit, ck_services_price_unit).
UNITS = ("person", "hour", "day", "event", "performer")

# A booking's time window can't be longer than a day.
MAX_HOURS = 24


def normalize_unit(price_unit: str | None) -> str | None:
    """Map a service's price_unit to person/hour/day/event/performer.

    Tolerates legacy display strings ("Per Hour") and the words vendors type
    ("per head", "plate", "pax", "dancers"). None when it isn't a unit at all.
    Mirrored word for word by priceUnitKind in jorna-website's
    packages/shared/lib/priceUnits.ts.
    """
    if not price_unit:
        return None
    u = price_unit.strip().lower()
    if u.startswith("per "):
        u = u[4:].strip()
    if u.startswith("hour"):
        return "hour"
    if u.startswith("day"):
        return "day"
    if u.startswith("event"):
        return "event"
    if u.startswith("person") or u in ("head", "plate", "guest", "pax"):
        return "person"
    if u.startswith(("performer", "dancer", "entertainer")):
        return "performer"
    return None


# ── Quantities ───────────────────────────────────────────────────────

@dataclass(frozen=True)
class Quantities:
    """How much of each thing one function needs. None means not known."""
    guests: int | None = None
    performers: int | None = None
    days: int | None = None
    hours: float | None = None


def parse_clock(value: str | None) -> float | None:
    """Parse a clock string ("5:00 PM", "17:00", "5 pm") to fractional hours
    (0..24). None for vague values ("evening", "TBD", "")."""
    if not value:
        return None
    s = value.strip().lower()
    if not s or s in ("tbd", "n/a"):
        return None
    m = re.match(r"^(\d{1,2})(?::(\d{2}))?\s*(am|pm)?", s)
    if not m:
        return None
    hour = int(m.group(1))
    minute = int(m.group(2)) if m.group(2) else 0
    ampm = m.group(3)
    if ampm == "pm" and hour != 12:
        hour += 12
    elif ampm == "am" and hour == 12:
        hour = 0
    if hour > 24 or minute >= 60:
        return None
    return hour + minute / 60.0


def parse_date(value: str | None) -> date | None:
    """Parse an ISO-ish date (YYYY-MM-DD, optionally with a time) to a date.
    None for vague or unparseable values."""
    if not value:
        return None
    s = value.strip()
    if not s or s.upper() == "TBD":
        return None
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        return None


def hours_between(time_start: str | None, time_end: str | None) -> float | None:
    """Hours in a time window. A window that crosses midnight (8 PM - 1 AM)
    wraps. None when either end is vague or the window is over a day."""
    start, end = parse_clock(time_start), parse_clock(time_end)
    if start is None or end is None:
        return None
    hours = end - start
    if hours <= 0:
        hours += 24
    if hours <= 0 or hours > MAX_HOURS:
        return None
    return hours


def days_between(date_iso: str | None, date_end: str | None) -> int | None:
    """Days a date range spans, end date inclusive: a one-day event is 1."""
    start = parse_date(date_iso)
    if not start:
        return None
    end = parse_date(date_end) or start
    return max((end - start).days + 1, 1)


def quantities(
    *,
    guest_count: int | None = None,
    performer_count: int | None = None,
    date_iso: str | None = None,
    date_end: str | None = None,
    time_start: str | None = None,
    time_end: str | None = None,
) -> Quantities:
    """The quantities a booking or function's own fields give."""
    return Quantities(
        guests=guest_count,
        performers=performer_count,
        days=days_between(date_iso, date_end),
        hours=hours_between(time_start, time_end),
    )


# ── Prices ───────────────────────────────────────────────────────────

def _positive(value: float | None) -> float | None:
    return value if value is not None and value > 0 else None


def rate_total_cents(
    price: float | None,
    price_unit: str | None,
    q: Quantities,
    *,
    included_hours: float | None = None,
    overtime_rate_cents: int | None = None,
) -> int | None:
    """Rate x quantity in cents, for a rate-priced package.

    None when the package is flat (event, missing or unknown unit: there's
    nothing to multiply), unpriced, or its quantity isn't known.
    """
    rate = price or 0.0
    unit = normalize_unit(price_unit)
    if unit is None or unit == "event" or rate <= 0:
        return None
    rate_cents = rate * 100

    if unit == "person":
        guests = _positive(q.guests)
        return round(rate_cents * guests) if guests else None
    if unit == "performer":
        performers = _positive(q.performers)
        return round(rate_cents * performers) if performers else None
    if unit == "day":
        days = _positive(q.days)
        return round(rate_cents * days) if days else None

    # hour
    hours = _positive(q.hours)
    if not hours or hours > MAX_HOURS:
        return None
    included = _positive(included_hours)
    if not included:
        return round(rate_cents * hours)
    extra = max(hours - included, 0)
    extra_rate = overtime_rate_cents if _positive(overtime_rate_cents) else rate_cents
    return round(rate_cents * included + extra_rate * extra)


def package_total_cents(
    price: float | None,
    price_unit: str | None,
    q: Quantities,
    *,
    included_hours: float | None = None,
    overtime_rate_cents: int | None = None,
) -> int | None:
    """What a package costs for one function, in cents.

    A flat (event, missing or unknown unit) package costs its price. A
    rate-priced one costs rate x quantity, or None while the quantity isn't
    known.
    """
    unit = normalize_unit(price_unit)
    if unit in (None, "event"):
        return round((price or 0.0) * 100)
    return rate_total_cents(
        price, price_unit, q,
        included_hours=included_hours, overtime_rate_cents=overtime_rate_cents,
    )


def service_rate_total_cents(service, q: Quantities) -> int | None:
    """rate_total_cents for a Service row."""
    if service is None:
        return None
    return rate_total_cents(
        service.price, service.price_unit, q,
        included_hours=getattr(service, "included_hours", None),
        overtime_rate_cents=getattr(service, "overtime_rate_cents", None),
    )


def service_total_cents(service, q: Quantities) -> int | None:
    """package_total_cents for a Service row."""
    if service is None:
        return None
    return package_total_cents(
        service.price, service.price_unit, q,
        included_hours=getattr(service, "included_hours", None),
        overtime_rate_cents=getattr(service, "overtime_rate_cents", None),
    )
