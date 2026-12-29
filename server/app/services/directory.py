"""Directory listings: vendors Jorna lists from public information (DECISIONS #77).

A directory listing is an ordinary Vendor row with listing_type "directory",
so search, packages, saving, compare and suggestions work on it unchanged.
What differs lives here:

- One house account owns every listing. Every vendor row needs a user, and
  the listing's business never signed up. The account's email is on the
  .invalid domain, which can't receive mail or be a Google account, and it
  has no password, so no one can sign in as it.
- The listing's own pin (Vendor.latitude/longitude) places it. The house
  account's pin would put every listing at one spot.
- A hidden listing (Vendor.hidden_at) is out of every client-facing list.
- Nothing can send a listing an inquiry, a message or a contract:
  ``refuse_if_directory`` raises the same 409 everywhere.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.db.models import User, Vendor

if TYPE_CHECKING:
    from app.db.models import Service

MEMBER = "member"
DIRECTORY = "directory"
LISTING_TYPES = (MEMBER, DIRECTORY)

HOUSE_EMAIL = "directory@jorna.invalid"
HOUSE_FIRST, HOUSE_LAST = "Jorna", "directory"

NOT_TAKING_INQUIRIES = (
    "This vendor isn't taking inquiries on Jorna yet. Use their contact details instead."
)


def is_directory(vendor: Vendor | None) -> bool:
    return vendor is not None and (vendor.listing_type or MEMBER) == DIRECTORY


def refuse_if_directory(vendor: Vendor | None, error_cls) -> None:
    """Raise ``error_cls(409, ...)`` when the vendor is a directory listing.

    ``error_cls`` is the calling service's own error type, so its router
    turns it into a 409 like any other refusal.
    """
    if is_directory(vendor):
        raise error_cls(409, NOT_TAKING_INQUIRIES)


def refuse_directory_vendor_id(vendor_id: str | None, db: Session, error_cls) -> None:
    if not vendor_id:
        return
    refuse_if_directory(db.query(Vendor).filter(Vendor.vendor_id == vendor_id).first(), error_cls)


def is_house_user(user: User | None) -> bool:
    return user is not None and (user.email or "").lower() == HOUSE_EMAIL


def house_account(db: Session) -> User:
    """The account that owns every directory listing, made on first use."""
    user = db.query(User).filter(User.email == HOUSE_EMAIL).first()
    if user:
        return user
    user = User(
        username="jorna-directory",
        email=HOUSE_EMAIL,
        password=None,
        f_name=HOUSE_FIRST,
        l_name=HOUSE_LAST,
        is_admin=False,
    )
    db.add(user)
    db.flush()
    return user


def visible():
    """Filter clause: the vendor isn't a hidden listing. Use on any query that
    joins Vendor and lists vendors or packages to clients."""
    return Vendor.hidden_at.is_(None)


def visible_service():
    """Filter clause on Service alone: its vendor isn't hidden. For queries
    that don't join Vendor (services_service.listed)."""
    from app.db.models import Service

    hidden = Vendor.__table__.select().with_only_columns(Vendor.vendor_id).where(Vendor.hidden_at.isnot(None))
    return or_(Service.vendor_id.is_(None), Service.vendor_id.notin_(hidden))


def vendor_pin(vendor: Vendor | None, user: User | None) -> tuple[float | None, float | None]:
    """Where the vendor travels from: their own pin, else their account's."""
    if vendor is not None and vendor.latitude is not None and vendor.longitude is not None:
        return vendor.latitude, vendor.longitude
    if user is not None:
        return user.latitude, user.longitude
    return None, None


def public_location(vendor: Vendor | None, user: User | None) -> str | None:
    """The place shown under a vendor's name. A listing shows its town; a
    member shows the location on their account, as before."""
    if is_directory(vendor):
        parts = [p for p in (vendor.address_city, vendor.address_state) if p]
        return ", ".join(parts) or None
    return user.location if user else None


def contact_available(vendor: Vendor | None) -> dict:
    """Which contact details a listing has, without the values."""
    if not is_directory(vendor):
        return {"phone": False, "email": False, "website": False, "instagram": False}
    return {
        "phone": bool(vendor.public_phone),
        "email": bool(vendor.public_email),
        "website": bool(vendor.website_url),
        "instagram": bool(vendor.instagram_username),
    }


def listing_fields(vendor: Vendor | None) -> dict:
    """What every client payload naming a vendor carries about its listing."""
    return {"listing_type": (vendor.listing_type if vendor is not None else None) or MEMBER}


def service_is_directory(service: "Service | None", db: Session) -> bool:
    if service is None:
        return False
    return is_directory(db.query(Vendor).filter(Vendor.vendor_id == service.vendor_id).first())
