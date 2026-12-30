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

from app import taxonomy
from app.db.models import Booking, SavedPackage, SavedVendor, Service, User, Vendor
from app.services import directory, places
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


CHECK_PIN = "check_pin"
NEEDS_TOWN = "needs_town"


def _flag(vendor: Vendor, flag: str, on: bool = True) -> None:
    flags = [f for f in (vendor.review_flags or []) if f != flag]
    if on:
        flags.append(flag)
    vendor.review_flags = flags


def _place(vendor: Vendor, fields: dict) -> None:
    """City, state, address and pin (Stage 1 build, Location).

    An explicit pin wins. A street address is geocoded; when the geocoder
    misses, the pin goes to the address's ZIP center and the listing is
    flagged "check_pin". A listing with only a town gets the town's center.
    A listing still without a pin is flagged "needs_town"."""
    explicit = "latitude" in fields or "longitude" in fields
    if "address" in fields:
        address = fields.pop("address")
        addr.write(vendor, address)
        if address:
            vendor.address_city, vendor.address_state = address["city"], address["state"]
            if not explicit:
                found = addr.pin(address)
                if found:
                    vendor.latitude, vendor.longitude = found
                    _flag(vendor, CHECK_PIN, False)
                else:
                    found = places.zip_center(address.get("zip"))
                    if found:
                        vendor.latitude, vendor.longitude = found
                        _flag(vendor, CHECK_PIN)
    if "city" in fields:
        vendor.address_city = (fields.pop("city") or "").strip() or None
    if "state" in fields:
        vendor.address_state = (fields.pop("state") or "").strip().upper() or None
    if explicit:
        lat, lng = fields.pop("latitude", vendor.latitude), fields.pop("longitude", vendor.longitude)
        if (lat is None) != (lng is None):
            raise ListingError(400, "Give both latitude and longitude, or neither")
        vendor.latitude, vendor.longitude = lat, lng
        # An admin who sets the pin has checked it.
        _flag(vendor, CHECK_PIN, False)
    if vendor.latitude is None:
        # _place runs before the generic fields, so a new listing's metro is
        # still only in fields.
        metro = fields.get("metro") or vendor.metro
        found = places.town_center(vendor.address_city, vendor.address_state, metro)
        if found:
            vendor.latitude, vendor.longitude = found
            # A street address that fell back to its town wants a look, and
            # so does a town whose name more than one town shares.
            shared = len(places.town_centers(vendor.address_city, vendor.address_state)) > 1
            _flag(vendor, CHECK_PIN, shared or addr.read(vendor) is not None)
    _flag(vendor, NEEDS_TOWN, vendor.latitude is None)


def has_pin(vendor: Vendor) -> bool:
    return vendor.latitude is not None and vendor.longitude is not None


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
        if hidden is False and not has_pin(vendor):
            raise ListingError(409, "This listing has no pin yet. Pick its town before clients can see it.")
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
        "review_flags": vendor.review_flags or [],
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
    from app.services.listing_contacts import totals

    counts = totals([v.vendor_id for v in rows], db)
    return [{**listing_dict(v, db), **counts[v.vendor_id]} for v in rows]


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
    from app.db.models import ListingContact, ListingOwnerRequest
    db.query(ListingContact).filter(ListingContact.vendor_id == vid).delete(synchronize_session=False)
    db.query(ListingOwnerRequest).filter(ListingOwnerRequest.vendor_id == vid).delete(synchronize_session=False)
    vendor.tags = []
    db.delete(vendor)
    db.commit()


# ── Approve ──────────────────────────────────────────────────────────


def approve_listing(*, vendor_id: str, db: Session) -> dict:
    """Show a reviewed draft to clients. Refused while it has no pin: search
    and suggestions couldn't place it."""
    vendor = _get(vendor_id, db)
    if not has_pin(vendor):
        raise ListingError(409, "This listing has no pin yet. Pick its town before approving it.")
    if not db.query(Service.service_id).filter(
        Service.vendor_id == vendor.vendor_id, Service.status == "active",
    ).first():
        raise ListingError(409, "This listing has no packages. Add one before approving it.")
    vendor.hidden_at = None
    # Reviewing is what the flags asked for.
    vendor.review_flags = []
    db.commit()
    db.refresh(vendor)
    return listing_dict(vendor, db, with_packages=True)


# ── Import ───────────────────────────────────────────────────────────


def _domain(url: str | None) -> str | None:
    if not url:
        return None
    d = re.sub(r"^[a-z]+://", "", url.strip().lower())
    d = d.split("/")[0].split("?")[0]
    return d[4:] if d.startswith("www.") else d or None


def _digits(phone: str | None) -> str | None:
    d = re.sub(r"\D", "", phone or "")
    return d[-10:] if len(d) >= 10 else None


def _name_city(name: str | None, city: str | None) -> str | None:
    if not name or not city:
        return None
    return re.sub(r"[^a-z0-9]", "", name.lower()) + "|" + city.strip().lower()


class _Seen:
    """Every vendor's website, phone, name and town, to flag duplicates."""

    def __init__(self, db: Session):
        self.websites: dict[str, str] = {}
        self.phones: dict[str, str] = {}
        self.names: dict[str, str] = {}
        self.instagram: set[str] = set()
        rows = (
            db.query(Vendor, User.phone)
            .join(User, Vendor.user_id == User.user_id)
            .all()
        )
        for vendor, user_phone in rows:
            self.add(vendor, user_phone=None if directory.is_directory(vendor) else user_phone)

    def add(self, vendor: Vendor, *, user_phone: str | None = None) -> None:
        vid = vendor.vendor_id
        if (d := _domain(vendor.website_url)):
            self.websites.setdefault(d, vid)
        for p in (vendor.public_phone, user_phone):
            if (d := _digits(p)):
                self.phones.setdefault(d, vid)
        if (k := _name_city(vendor.business_name, vendor.address_city)):
            self.names.setdefault(k, vid)
        if vendor.instagram_username:
            self.instagram.add(vendor.instagram_username.lower())

    def match(self, entry: dict) -> str | None:
        for found in (
            self.websites.get(_domain(entry.get("website_url")) or ""),
            self.phones.get(_digits(entry.get("public_phone")) or ""),
            self.names.get(_name_city(entry.get("business_name"), entry.get("city")) or ""),
        ):
            if found:
                return found
        return None


def _package(vendor: Vendor, pkg: dict, *, metro: str | None, checked_on: str | None, db: Session) -> None:
    """One imported package. A published price is kept with its date; any
    other takes the metro's typical range, or is on request."""
    from app.services import typical_prices as tp
    from app.services.service_service import ServiceError, create_service

    key = pkg.get("service_key")
    if not key or not taxonomy.is_service(key):
        raise ListingError(400, f"Unknown service '{key}'")
    published = pkg.get("price") is not None and (pkg.get("price_source") or tp.PUBLISHED) == tp.PUBLISHED
    # A venue package is the building, so it carries the listing's place;
    # other packages travel and carry none.
    is_venue = taxonomy.legacy_pair(key)[0] == "venue"
    pin = (vendor.latitude, vendor.longitude) if is_venue else (None, None)
    location = None
    if is_venue:
        location = addr.one_line(addr.read(vendor)) if addr.read(vendor) else (
            ", ".join(p for p in (vendor.address_city, vendor.address_state) if p) or None
        )
    try:
        made = create_service(
            user_id=vendor.user_id,
            vendor_id=vendor.vendor_id,
            name=(pkg.get("name") or taxonomy.label(key) or "Package").strip()[:255],
            price=float(pkg["price"]) if published else 0.0,
            price_unit=pkg.get("price_unit") if published else None,
            duration_minutes=None,
            experience=None,
            media=None,
            description=pkg.get("description"),
            inclusions=pkg.get("inclusions") or None,
            included_hours=pkg.get("included_hours"),
            service_key=key,
            location=location,
            venue_latitude=pin[0],
            venue_longitude=pin[1],
            db=db,
        )
    except ServiceError as e:
        raise ListingError(e.status_code, e.detail)
    service = db.query(Service).filter(Service.service_id == made["service_id"]).one()
    if published:
        service.price_source = tp.PUBLISHED
        service.price_checked_on = pkg.get("checked_on") or checked_on
    else:
        tp.apply(service, tp.find(metro, key, db))
    db.commit()


def import_batch(*, batch: dict, db: Session) -> dict:
    """Create each researched vendor as a hidden draft with its packages.

    ``batch``: {metro, checked_on, vendors: [{business_name, services, bio,
    city, state, address, latitude, longitude, travel_radius_miles,
    public_phone, public_email, website_url, instagram_username, sources,
    flags, packages: [{name, service_key, price, price_unit, price_source,
    checked_on, description, inclusions}]}]}.

    A vendor with neither phone nor email is skipped, as is one already
    listed (same name and the same website or phone). A likely duplicate of
    another vendor is created but flagged. Each vendor commits on its own,
    so one bad entry doesn't lose the batch.
    """
    metro = (batch.get("metro") or "").strip().lower() or None
    checked_on = batch.get("checked_on")
    seen = _Seen(db)
    created: list[dict] = []
    skipped: list[dict] = []
    for entry in batch.get("vendors") or []:
        name = (entry.get("business_name") or "").strip()
        if not name:
            skipped.append({"business_name": None, "reason": "No business name"})
            continue
        if not (entry.get("public_phone") or entry.get("public_email")):
            skipped.append({"business_name": name, "reason": "No phone or email"})
            continue
        twin_id = seen.match(entry)
        twin = db.query(Vendor).filter(Vendor.vendor_id == twin_id).first() if twin_id else None
        if twin is not None and directory.is_directory(twin) and (twin.business_name or "").strip().lower() == name.lower():
            skipped.append({"business_name": name, "reason": "Already listed", "vendor_id": twin.vendor_id})
            continue
        fields = {k: entry.get(k) for k in (
            "business_name", "bio", "services", "city", "state", "address", "latitude", "longitude",
            "travel_radius_miles", "public_phone", "public_email", "website_url", "instagram_username",
            "admin_notes", "sources",
        ) if entry.get(k) is not None}
        fields["metro"] = metro
        fields["info_checked_on"] = entry.get("info_checked_on") or checked_on
        fields.setdefault("travel_radius_miles", 30)
        flags = [str(f) for f in (entry.get("flags") or [])]
        handle = (fields.get("instagram_username") or "").strip().lstrip("@").lower()
        if handle and handle in seen.instagram:
            # The handle is unique across vendors; keep it in the notes.
            fields.pop("instagram_username")
            fields["admin_notes"] = ((fields.get("admin_notes") or "") + f"\nInstagram @{handle} is on another vendor.").strip()
            flags.append("instagram_taken")
        if twin_id:
            flags.append(f"possible_duplicate:{twin_id}")
        made = None
        try:
            made = create_listing(fields=fields, db=db)
            vendor = db.query(Vendor).filter(Vendor.vendor_id == made["vendor_id"]).one()
            vendor.review_flags = [*(vendor.review_flags or []), *flags]
            db.commit()
            packages = entry.get("packages") or [
                {"service_key": key} for key in (vendor.specialties or [])
            ]
            for pkg in packages:
                _package(vendor, pkg, metro=metro, checked_on=checked_on, db=db)
        except ListingError as e:
            db.rollback()
            if made is not None:
                # Half an entry is worse than none: take the draft back out.
                delete_listing(vendor_id=made["vendor_id"], db=db)
            skipped.append({"business_name": name, "reason": e.detail})
            continue
        db.refresh(vendor)
        seen.add(vendor)
        created.append({
            "vendor_id": vendor.vendor_id,
            "business_name": vendor.business_name,
            "review_flags": vendor.review_flags or [],
            "has_pin": has_pin(vendor),
            "packages": db.query(Service).filter(Service.vendor_id == vendor.vendor_id).count(),
        })
    return {
        "created": created,
        "flagged": [c for c in created if c["review_flags"]],
        "skipped": skipped,
    }
