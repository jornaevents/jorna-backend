"""Typical price ranges per service and metro (DECISIONS #77).

Most vendors publish no price. A directory package without one shows the
range an admin set for its service in its listing's metro ("Typical in this
area: $3,000 to $6,000") and stores the range's middle as its price, so
budget totals and Suggest vendors have a number. With no range set, the
package is "on_request": price 0, left out of price filters, budgets and
suggestions.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app import taxonomy
from app.db.models import Service, TypicalPrice, Vendor
from app.services.pricing import UNITS

TYPICAL = "typical"
ON_REQUEST = "on_request"
PUBLISHED = "published"
VENDOR = "vendor"
PRICE_SOURCES = (VENDOR, PUBLISHED, TYPICAL, ON_REQUEST)


class TypicalPriceError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


def middle(low: float, high: float) -> float:
    return round((low + high) / 2, 2)


def _dict(row: TypicalPrice) -> dict:
    return {
        "metro": row.metro,
        "service_key": row.service_key,
        "service_label": taxonomy.label(row.service_key),
        "price_unit": row.price_unit,
        "low": row.low,
        "high": row.high,
        "note": row.note,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


def find(metro: str | None, service_key: str | None, db: Session) -> TypicalPrice | None:
    if not metro or not service_key:
        return None
    return (
        db.query(TypicalPrice)
        .filter(TypicalPrice.metro == metro, TypicalPrice.service_key == service_key)
        .first()
    )


def apply(service: Service, row: TypicalPrice | None) -> None:
    """Price a package from its typical range, or mark it on request."""
    if row is None:
        service.price_source = ON_REQUEST
        service.price = 0.0
        service.price_low = service.price_high = None
        return
    service.price_source = TYPICAL
    service.price = middle(row.low, row.high)
    service.price_low, service.price_high = row.low, row.high
    service.price_unit = row.price_unit


def list_ranges(*, db: Session) -> list[dict]:
    rows = db.query(TypicalPrice).order_by(TypicalPrice.metro, TypicalPrice.service_key).all()
    return [_dict(r) for r in rows]


def set_range(
    *, metro: str, service_key: str, low: float | None, high: float | None,
    price_unit: str = "event", note: str | None = None, db: Session,
) -> dict:
    """Set (or, with low and high both None, clear) one range, and reprice
    every typical or on-request directory package it covers."""
    metro = (metro or "").strip().lower()
    if not metro:
        raise TypicalPriceError(400, "Pick a metro")
    if not taxonomy.is_service(service_key):
        raise TypicalPriceError(400, f"Unknown service '{service_key}'")
    if price_unit not in UNITS:
        raise TypicalPriceError(400, f"price_unit is one of {', '.join(UNITS)}")
    row = find(metro, service_key, db)
    if low is None and high is None:
        if row is not None:
            db.delete(row)
            row = None
    else:
        if low is None or high is None or low <= 0 or high < low:
            raise TypicalPriceError(400, "Give a low and a high, with the high at least the low")
        if row is None:
            row = TypicalPrice(metro=metro, service_key=service_key)
            db.add(row)
        row.low, row.high, row.price_unit, row.note = low, high, price_unit, note
        row.updated_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.flush()
    covered = (
        db.query(Service)
        .join(Vendor, Service.vendor_id == Vendor.vendor_id)
        .filter(
            Vendor.listing_type == "directory",
            Vendor.metro == metro,
            Service.service_key == service_key,
            Service.price_source.in_((TYPICAL, ON_REQUEST)),
        )
        .all()
    )
    for service in covered:
        apply(service, row)
    db.commit()
    out = _dict(row) if row is not None else {"metro": metro, "service_key": service_key, "cleared": True}
    out["packages_repriced"] = len(covered)
    return out


def published_prices(*, db: Session) -> list[dict]:
    """The prices directory listings publish, per metro and service: what an
    admin sets a typical range from."""
    rows = (
        db.query(Service.service_key, Service.price, Service.price_unit, Service.price_checked_on,
                 Vendor.metro, Vendor.business_name)
        .join(Vendor, Service.vendor_id == Vendor.vendor_id)
        .filter(
            Vendor.listing_type == "directory",
            Service.price_source == PUBLISHED,
            Service.status != "archived",
        )
        .all()
    )
    grouped: dict[tuple[str | None, str | None], list[dict]] = {}
    for key, price, unit, checked, metro, name in rows:
        grouped.setdefault((metro, key), []).append(
            {"price": price, "price_unit": unit, "checked_on": checked, "business_name": name}
        )
    return [
        {"metro": metro, "service_key": key, "prices": sorted(items, key=lambda i: i["price"] or 0)}
        for (metro, key), items in sorted(grouped.items(), key=lambda kv: (kv[0][0] or "", kv[0][1] or ""))
    ]
