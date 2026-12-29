"""Admin management of directory listings (DECISIONS #77).

Admins create, edit, hide and delete the vendors Jorna lists from public
information. Every listing is owned by the house account
(services/directory.house_account). Packages go through service_service
with the listing's vendor_id, since "the caller's vendor" can't name one.
"""
from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db.models import Booking, SavedPackage, SavedVendor, Service, Vendor
from app.services import directory
from app.services.vendor_service import VendorError, apply_specialties, specialty_fields
from app.utils import address as addr


class ListingError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

# Fields an admin sets directly, as the request names them.
_PLAIN = (
    "business_name", "bio", "public_phone", "public_email", "website_url",
    "instagram_username", "travel_radius_miles", "admin_notes", "info_checked_on",
    "sources", "metro",
)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _get(vendor_id: str, db: Session) -> Vendor:
    vendor = db.query(Vendor).filter(Vendor.vendor_id == vendor_id).first()
    if vendor is None or not directory.is_directory(vendor):
        raise ListingError(404, "Listing not found")
    return vendor


def _clean(fields: dict) -> dict:
    if "business_name" in fields:
        name = (fields["business_name"] or "").strip()
        if not name:
            # The house account's name must never stand in for a business.
            raise ListingError(400, "A directory listing needs a business name")
        fields["business_name"] = name
    if fields.get("info_checked_on") and not _DATE.match(fields["info_checked_on"]):
        raise ListingError(400, "info_checked_on is a date like 2026-12-28")
    if fields.get("instagram_username"):
        fields["instagram_username"] = fields["instagram_username"].strip().lstrip("@") or None
    for key in ("public_phone", "public_email", "website_url", "metro"):
        if key in fields and isinstance(fields[key], str):
            fields[key] = fields[key].strip() or None
    return fields


def _place(vendor: Vendor, fields: dict) -> None:
    """City, state, address and pin. An explicit pin wins; else a full street
    address is geocoded; a pin the geocoder can't find stays as it was."""
    if "address" in fields:
        address = fields.pop("address")
        addr.write(vendor, address)
        found = addr.pin(address) if address else None
        if found:
            vendor.latitude, vendor.longitude = found
    if "city" in fields:
        vendor.address_city = (fields.pop("city") or "").strip() or None
    if "state" in fields:
        vendor.address_state = (fields.pop("state") or "").strip().upper() or None
    if "latitude" in fields or "longitude" in fields:
        lat, lng = fields.pop("latitude", vendor.latitude), fields.pop("longitude", vendor.longitude)
        if (lat is None) != (lng is None):
            raise ListingError(400, "Give both latitude and longitude, or neither")
        vendor.latitude, vendor.longitude = lat, lng


def _apply(vendor: Vendor, fields: dict) -> None:
    fields = _clean(dict(fields))
    _place(vendor, fields)
    if "services" in fields:
        try:
            apply_specialties(vendor, specialties=fields.pop("services") or [], specializations=None)
        except VendorError as e:
            raise ListingError(e.status_code, e.detail)
    if "hidden" in fields:
        hidden = fields.pop("hidden")
        if hidden is not None:
            vendor.hidden_at = (vendor.hidden_at or _now()) if hidden else None
    for key in _PLAIN:
        if key in fields:
            value = fields[key]
            if key == "travel_radius_miles" and value is None:
                continue
            setattr(vendor, key, value)


def _commit(db: Session) -> None:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        # instagram_username is unique across vendors.
        raise ListingError(409, "That Instagram handle already belongs to another vendor")


def listing_dict(vendor: Vendor, db: Session, *, with_packages: bool = False) -> dict:
    """A listing as admins see it, private fields included."""
    packages = db.query(Service).filter(Service.vendor_id == vendor.vendor_id).all()
    out = {
        "vendor_id": vendor.vendor_id,
        "listing_type": vendor.listing_type,
        "business_name": vendor.business_name,
        "bio": vendor.bio,
        **specialty_fields(vendor),
        "city": vendor.address_city,
        "state": vendor.address_state,
        "address": addr.read(vendor),
        "latitude": vendor.latitude,
        "longitude": vendor.longitude,
        "travel_radius_miles": vendor.travel_radius_miles,
        "public_phone": vendor.public_phone,
        "public_email": vendor.public_email,
        "website_url": vendor.website_url,
        "instagram_username": vendor.instagram_username,
        "metro": vendor.metro,
        "hidden": vendor.hidden_at is not None,
        "hidden_at": vendor.hidden_at.isoformat() if vendor.hidden_at else None,
        "admin_notes": vendor.admin_notes,
        "info_checked_on": vendor.info_checked_on,
        "sources": vendor.sources or [],
        "package_count": len([p for p in packages if p.status != "archived"]),
    }
    if with_packages:
        from app.services.service_service import _service_dict

        out["packages"] = [_service_dict(p) for p in packages if p.status != "archived"]
    return out


def list_listings(*, db: Session) -> list[dict]:
    rows = (
        db.query(Vendor)
        .filter(Vendor.listing_type == directory.DIRECTORY)
        .order_by(Vendor.business_name)
        .all()
    )
    return [listing_dict(v, db) for v in rows]


def get_listing(*, vendor_id: str, db: Session) -> dict:
    return listing_dict(_get(vendor_id, db), db, with_packages=True)


def create_listing(*, fields: dict, db: Session) -> dict:
    """A new listing, hidden unless the request says otherwise, so an admin
    can add its packages before clients see it."""
    if not (fields.get("business_name") or "").strip():
        raise ListingError(400, "A directory listing needs a business name")
    house = directory.house_account(db)
    vendor = Vendor(
        user_id=house.user_id,
        listing_type=directory.DIRECTORY,
        bio=(fields.get("bio") or "").strip(),
        category="other",
        rating=0.0,
        num_events=0,
        hidden_at=_now(),
    )
    fields = dict(fields)
    fields.setdefault("hidden", True)
    fields["bio"] = vendor.bio
    _apply(vendor, fields)
    db.add(vendor)
    _commit(db)
    db.refresh(vendor)
    return listing_dict(vendor, db, with_packages=True)


def update_listing(*, vendor_id: str, fields: dict, db: Session) -> dict:
    vendor = _get(vendor_id, db)
    if "bio" in fields and fields["bio"] is None:
        fields = {**fields, "bio": ""}
    _apply(vendor, fields)
    _commit(db)
    db.refresh(vendor)
    return listing_dict(vendor, db, with_packages=True)


def delete_listing(*, vendor_id: str, db: Session) -> None:
    """Delete a listing and its packages. Refused once a client has it in an
    event: their plan would lose a row. Hide it instead."""
    vendor = _get(vendor_id, db)
    vid = vendor.vendor_id
    if db.query(Booking.booking_id).filter(Booking.vendor_id == vid).first():
        raise ListingError(409, "A client has this listing in an event. Hide it instead.")
    service_ids = [s for (s,) in db.query(Service.service_id).filter(Service.vendor_id == vid)]
    # Saves go with it, the way they go with a deleted package.
    db.query(SavedVendor).filter(SavedVendor.vendor_id == vid).delete(synchronize_session=False)
    if service_ids:
        db.query(SavedPackage).filter(SavedPackage.service_id.in_(service_ids)).delete(synchronize_session=False)
    db.query(Service).filter(Service.vendor_id == vid).delete(synchronize_session=False)
    vendor.tags = []
    db.delete(vendor)
    db.commit()
