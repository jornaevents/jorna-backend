"""Claiming a directory listing (DECISIONS #78, 0110).

A business takes over the listing Jorna made for it and becomes a member
vendor, keeping the listing's packages and its contact history:

1. The owner asks through "Is this your business?" (or Jorna approaches them).
2. An admin checks it's really them, for example by calling the listed number,
   and makes a claim link here, optionally emailed to them.
3. The owner opens the link signed in and claims it: the vendor row moves from
   the house account to theirs and stops being a directory listing.
4. They confirm or replace the prices Jorna listed (a package price they edit
   becomes their own) and see their numbers.

A link is single use, lasts CLAIM_DAYS, and only its hash is stored. Making a
new link revokes the listing's open ones. An account that already has a
vendor profile can't claim a second one: every "my vendor" lookup assumes one.
"""
from __future__ import annotations

import hashlib
import html
import logging
import secrets
from datetime import datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.config import WEB_APP_URL
from app.db.models import ListingClaim, ListingOwnerRequest, Service, User, Vendor
from app.services import directory
from app.services.listing_service import has_pin

logger = logging.getLogger(__name__)

CLAIM_DAYS = 30


class ClaimError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def claim_url(token: str) -> str:
    return f"{WEB_APP_URL.rstrip('/')}/claim?token={token}"


def _status(c: ListingClaim) -> str:
    if c.claimed_at:
        return "claimed"
    if c.revoked_at:
        return "revoked"
    if c.expires_at <= _now():
        return "expired"
    return "open"


def _claim_dict(c: ListingClaim) -> dict:
    return {
        "claim_id": c.claim_id,
        "vendor_id": c.vendor_id,
        "email": c.email,
        "request_id": c.request_id,
        "status": _status(c),
        "created_at": c.created_at.isoformat() if c.created_at else None,
        "expires_at": c.expires_at.isoformat() if c.expires_at else None,
        "claimed_at": c.claimed_at.isoformat() if c.claimed_at else None,
    }


def _listing(vendor_id: str, db: Session) -> Vendor:
    vendor = db.query(Vendor).filter(Vendor.vendor_id == vendor_id).first()
    if vendor is None or not directory.is_directory(vendor):
        raise ClaimError(404, "Listing not found")
    return vendor


# ── Admins ───────────────────────────────────────────────────────────


def create_claim(
    *, vendor_id: str, admin: User, email: str | None, request_id: str | None,
    send_email: bool, db: Session,
) -> dict:
    """A new claim link for a listing. Returns the link once; it can't be
    read back later. With ``request_id`` and no email, the request's email is
    used; ``send_email`` emails the link to that address."""
    vendor = _listing(vendor_id, db)
    if request_id:
        req = db.query(ListingOwnerRequest).filter(ListingOwnerRequest.request_id == request_id).first()
        if req is None or req.vendor_id != vendor.vendor_id:
            raise ClaimError(404, "Request not found for this listing")
        email = email or req.email
    email = (email or "").strip() or None
    if send_email and not email:
        raise ClaimError(400, "Give an email to send the link to")
    now = _now()
    for old in db.query(ListingClaim).filter(
        ListingClaim.vendor_id == vendor.vendor_id,
        ListingClaim.claimed_at.is_(None),
        ListingClaim.revoked_at.is_(None),
    ):
        old.revoked_at = now
    token = secrets.token_urlsafe(32)
    claim = ListingClaim(
        vendor_id=vendor.vendor_id, token_hash=_hash(token), email=email, request_id=request_id,
        created_by=admin.user_id, created_at=now, expires_at=now + timedelta(days=CLAIM_DAYS),
    )
    db.add(claim)
    db.commit()
    db.refresh(claim)
    url = claim_url(token)
    sent = _send(vendor, email, url) if send_email else False
    return {**_claim_dict(claim), "claim_url": url, "email_sent": sent}


def _send(vendor: Vendor, to: str, url: str) -> bool:
    from app.services.email_service import send_email

    name = html.escape(vendor.business_name or "your business")
    subject = f"Claim {vendor.business_name or 'your business'} on Jorna"
    body = (
        '<div style="font-family:Arial,sans-serif;max-width:480px;margin:0 auto;padding:24px;color:#1a1a1a">'
        f'<h2 style="margin:0 0 12px">Take over your Jorna listing</h2>'
        f'<p style="font-size:15px;line-height:1.5">Jorna lists {name} for couples planning South Asian '
        'celebrations. Claim the listing to edit it, set your own prices, take inquiries and see how many '
        'couples looked you up.</p>'
        f'<p style="margin:24px 0"><a href="{url}" style="background:#35101b;color:#fff;text-decoration:none;'
        'padding:12px 24px;border-radius:6px;font-size:15px;display:inline-block">Claim your listing</a></p>'
        f'<p style="font-size:13px;color:#555">The link works once and expires in {CLAIM_DAYS} days. '
        "If this isn't your business, ignore this email.</p>"
        '</div>'
    )
    text = (
        f"Jorna lists {vendor.business_name or 'your business'}. Claim the listing to edit it, set your "
        f"own prices, take inquiries and see your numbers:\n{url}\n\n"
        f"The link works once and expires in {CLAIM_DAYS} days."
    )
    result = send_email(to=to, subject=subject, html=body, text=text)
    if not result.get("success"):
        logger.warning("Claim email for %s not sent: %s", vendor.vendor_id, result.get("error"))
    return bool(result.get("success"))


def list_claims(*, vendor_id: str, db: Session) -> list[dict]:
    rows = (
        db.query(ListingClaim)
        .filter(ListingClaim.vendor_id == vendor_id)
        .order_by(ListingClaim.created_at.desc())
        .all()
    )
    return [_claim_dict(c) for c in rows]


def revoke_claim(*, claim_id: str, db: Session) -> dict:
    claim = db.query(ListingClaim).filter(ListingClaim.claim_id == claim_id).first()
    if claim is None:
        raise ClaimError(404, "Claim link not found")
    if claim.claimed_at:
        raise ClaimError(409, "This link was already used")
    claim.revoked_at = claim.revoked_at or _now()
    db.commit()
    return _claim_dict(claim)


# ── The owner ────────────────────────────────────────────────────────


def _open_claim(token: str, db: Session) -> ListingClaim:
    claim = db.query(ListingClaim).filter(ListingClaim.token_hash == _hash(token or "")).first()
    status = _status(claim) if claim else None
    if status in (None, "revoked"):
        raise ClaimError(404, "This claim link isn't valid. Ask Jorna for a new one.")
    if status == "claimed":
        raise ClaimError(410, "This listing has already been claimed.")
    if status == "expired":
        raise ClaimError(410, "This claim link has expired. Ask Jorna for a new one.")
    return claim


def preview(*, token: str, db: Session) -> dict:
    """What the claim page shows before anyone signs in."""
    claim = _open_claim(token, db)
    vendor = _listing(claim.vendor_id, db)
    packages = db.query(Service).filter(Service.vendor_id == vendor.vendor_id, Service.status != "archived").count()
    return {
        "vendor_id": vendor.vendor_id,
        "business_name": vendor.business_name,
        "city": vendor.address_city,
        "state": vendor.address_state,
        "services": vendor.specialties or [],
        "website_url": vendor.website_url,
        "package_count": packages,
        "expires_at": claim.expires_at.isoformat(),
    }


def claim(*, token: str, user: User, db: Session) -> dict:
    """Move the listing to ``user``'s account as a member vendor."""
    claim_row = _open_claim(token, db)
    vendor = _listing(claim_row.vendor_id, db)
    if directory.is_house_user(user):
        raise ClaimError(403, "This account can't claim listings")
    if db.query(Vendor.vendor_id).filter(Vendor.user_id == user.user_id).first():
        raise ClaimError(
            409,
            "This account already has a vendor profile. Sign in with another account, "
            "or contact Jorna to combine them.",
        )
    now = _now()
    vendor.user_id = user.user_id
    vendor.listing_type = directory.MEMBER
    vendor.claimed_at = now
    # It's theirs now: the review notes were for Jorna's draft. A listing
    # Jorna never approved goes live once it can be placed and booked.
    vendor.review_flags = []
    if vendor.hidden_at is not None and has_pin(vendor) and db.query(Service.service_id).filter(
        Service.vendor_id == vendor.vendor_id, Service.status == "active",
    ).first():
        vendor.hidden_at = None
    claim_row.claimed_at = now
    claim_row.claimed_by = user.user_id
    for other in db.query(ListingClaim).filter(
        ListingClaim.vendor_id == vendor.vendor_id,
        ListingClaim.claim_id != claim_row.claim_id,
        ListingClaim.claimed_at.is_(None),
        ListingClaim.revoked_at.is_(None),
    ):
        other.revoked_at = now
    db.query(ListingOwnerRequest).filter(
        ListingOwnerRequest.vendor_id == vendor.vendor_id,
        ListingOwnerRequest.action == "claim",
        ListingOwnerRequest.handled_at.is_(None),
    ).update({ListingOwnerRequest.handled_at: now}, synchronize_session=False)
    db.commit()
    return {
        "vendor_id": vendor.vendor_id,
        "business_name": vendor.business_name,
        "claimed_at": now.isoformat(),
        "prices_to_confirm": prices_to_confirm(vendor.vendor_id, db),
    }


def prices_to_confirm(vendor_id: str, db: Session) -> int:
    """Packages still carrying a price Jorna listed: published, typical or on
    request. Editing a package's price makes it the vendor's own."""
    return (
        db.query(Service)
        .filter(
            Service.vendor_id == vendor_id,
            Service.status != "archived",
            Service.price_source.in_(("published", "typical", "on_request")),
        )
        .count()
    )
