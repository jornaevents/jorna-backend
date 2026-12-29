"""Vendors a client booked outside Jorna (DECISIONS #77, 0109).

A directory listing takes no booking on Jorna, so once the client has hired
them they mark it here: the vendor fills its slot on the event board and
its price counts in the committed total. So can a vendor not on Jorna at
all, typed in by name. Only the event's owner can see or change them.
"""
from __future__ import annotations

from sqlalchemy.orm import Session

from app import taxonomy
from app.db.models import Event, OutsideBooking, Vendor
from app.services import directory


class OutsideBookingError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


def _event(event_id: str, user_id: str, db: Session) -> Event:
    event = db.query(Event).filter(Event.event_id == event_id, Event.user_id == user_id).first()
    if event is None:
        raise OutsideBookingError(404, "Event not found")
    return event


def _get(event_id: str, outside_booking_id: str, user_id: str, db: Session) -> OutsideBooking:
    _event(event_id, user_id, db)
    row = db.query(OutsideBooking).filter(
        OutsideBooking.outside_booking_id == outside_booking_id, OutsideBooking.event_id == event_id,
    ).first()
    if row is None:
        raise OutsideBookingError(404, "Not found")
    return row


def to_dict(row: OutsideBooking, vendor: Vendor | None = None) -> dict:
    return {
        "outside_booking_id": row.outside_booking_id,
        "event_id": row.event_id,
        "vendor_id": row.vendor_id,
        "vendor_name": (vendor.business_name if vendor else None) or row.vendor_name,
        "service_key": row.service_key,
        "price_cents": row.price_cents,
        "note": row.note,
    }


def _vendor(vendor_id: str | None, db: Session) -> Vendor | None:
    if not vendor_id:
        return None
    vendor = db.query(Vendor).filter(Vendor.vendor_id == vendor_id).first()
    if vendor is None:
        raise OutsideBookingError(404, "Vendor not found")
    if not directory.is_directory(vendor):
        raise OutsideBookingError(409, "This vendor takes bookings on Jorna. Send them an inquiry instead.")
    return vendor


def _service_key(key: str | None, vendor: Vendor | None) -> str:
    if not key and vendor is not None and vendor.specialties:
        key = vendor.specialties[0]
    if not key or not taxonomy.is_service(key):
        raise OutsideBookingError(400, "Pick the service they were booked for")
    return key


def _clean(fields: dict) -> dict:
    if "price_cents" in fields and fields["price_cents"] is not None and fields["price_cents"] < 0:
        raise OutsideBookingError(400, "The price can't be negative")
    if "vendor_name" in fields:
        fields["vendor_name"] = (fields["vendor_name"] or "").strip()[:120] or None
    if "note" in fields:
        fields["note"] = (fields["note"] or "").strip() or None
    return fields


def list_outside(*, event_id: str, user_id: str, db: Session) -> list[dict]:
    _event(event_id, user_id, db)
    rows = (
        db.query(OutsideBooking, Vendor)
        .outerjoin(Vendor, Vendor.vendor_id == OutsideBooking.vendor_id)
        .filter(OutsideBooking.event_id == event_id)
        .order_by(OutsideBooking.created_at)
        .all()
    )
    return [to_dict(r, v) for r, v in rows]


def create_outside(*, event_id: str, user_id: str, fields: dict, db: Session) -> dict:
    _event(event_id, user_id, db)
    fields = _clean(dict(fields))
    vendor = _vendor(fields.get("vendor_id"), db)
    if vendor is None and not fields.get("vendor_name"):
        raise OutsideBookingError(400, "Name the vendor you booked")
    row = OutsideBooking(
        event_id=event_id, user_id=user_id,
        vendor_id=vendor.vendor_id if vendor else None,
        vendor_name=None if vendor else fields["vendor_name"],
        service_key=_service_key(fields.get("service_key"), vendor),
        price_cents=fields.get("price_cents"),
        note=fields.get("note"),
    )
    db.add(row)
    db.commit()
    db.refresh(row)
    return to_dict(row, vendor)


def update_outside(*, event_id: str, outside_booking_id: str, user_id: str, fields: dict, db: Session) -> dict:
    row = _get(event_id, outside_booking_id, user_id, db)
    fields = _clean(dict(fields))
    vendor = _vendor(row.vendor_id, db) if row.vendor_id else None
    if "service_key" in fields:
        row.service_key = _service_key(fields["service_key"], vendor)
    if "vendor_name" in fields and vendor is None:
        if not fields["vendor_name"]:
            raise OutsideBookingError(400, "Name the vendor you booked")
        row.vendor_name = fields["vendor_name"]
    for key in ("price_cents", "note"):
        if key in fields:
            setattr(row, key, fields[key])
    db.commit()
    db.refresh(row)
    return to_dict(row, vendor)


def delete_outside(*, event_id: str, outside_booking_id: str, user_id: str, db: Session) -> None:
    row = _get(event_id, outside_booking_id, user_id, db)
    db.delete(row)
    db.commit()
