"""Views, contact reveals, taps and owner requests (DECISIONS #77, 0108).

The numbers Jorna will show a vendor before asking them to join: how many
clients looked them up and reached out. Rules:

- A view counts once per visitor (or signed-in client) per vendor per day,
  for member vendors as well as directory listings.
- A reveal (a signed-in client asking for the phone and email) counts once
  per client per listing per day. Only directory listings have one.
- Taps (call, text, email, website, Instagram) are each recorded.
- "Contacts" in the totals are reveals plus website and Instagram taps: a
  call, text or email tap follows a reveal already counted.
- Admin stats are totals only; nothing names a client.
"""
from __future__ import annotations

import logging
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.db.models import Event, ListingContact, ListingOwnerRequest, User, Vendor
from app.services import directory

logger = logging.getLogger(__name__)

VIEW, REVEAL, TAP = "view", "reveal", "tap"
METHODS = ("call", "text", "email", "website", "instagram")
SURFACES = ("vendor_page", "package_page", "card", "suggestions", "event_board")
# Taps that are a contact on their own, without a reveal first.
OPEN_METHODS = ("website", "instagram")


class ContactError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _today() -> datetime:
    n = _now()
    return datetime(n.year, n.month, n.day)


def _visible_vendor(vendor_id: str, db: Session) -> Vendor:
    vendor = db.query(Vendor).filter(Vendor.vendor_id == vendor_id).first()
    if vendor is None or vendor.hidden_at is not None:
        raise ContactError(404, "Vendor not found")
    return vendor


def _surface(surface: str | None) -> str | None:
    return surface if surface in SURFACES else None


def _own_event(event_id: str | None, user: User | None, db: Session) -> str | None:
    """The event, only if it is the caller's own."""
    if not event_id or user is None:
        return None
    found = db.query(Event.event_id).filter(Event.event_id == event_id, Event.user_id == user.user_id).first()
    return event_id if found else None


def _counted_today(vendor_id: str, kind: str, *, user_id: str | None, visitor_id: str | None, db: Session) -> bool:
    q = db.query(ListingContact.contact_id).filter(
        ListingContact.vendor_id == vendor_id,
        ListingContact.kind == kind,
        ListingContact.created_at >= _today(),
    )
    if user_id:
        q = q.filter(ListingContact.user_id == user_id)
    elif visitor_id:
        q = q.filter(ListingContact.visitor_id == visitor_id)
    else:
        return False
    return q.first() is not None


def record_view(
    *, vendor_id: str, user: User | None, visitor_id: str | None,
    service_id: str | None = None, surface: str | None = None, event_id: str | None = None, db: Session,
) -> dict:
    vendor = _visible_vendor(vendor_id, db)
    user_id = user.user_id if user else None
    if not user_id and not visitor_id:
        # Nothing to count it once by.
        return {"counted": False}
    if user is not None and user.user_id == vendor.user_id:
        return {"counted": False}
    if _counted_today(vendor.vendor_id, VIEW, user_id=user_id, visitor_id=visitor_id, db=db):
        return {"counted": False}
    db.add(ListingContact(
        vendor_id=vendor.vendor_id, service_id=service_id, user_id=user_id,
        event_id=_own_event(event_id, user, db), visitor_id=visitor_id,
        kind=VIEW, surface=_surface(surface),
    ))
    db.commit()
    return {"counted": True}


def reveal_contact(
    *, vendor_id: str, user: User, event_id: str | None = None,
    service_id: str | None = None, surface: str | None = None, db: Session,
) -> dict:
    """A directory listing's contact details, for a signed-in client."""
    vendor = _visible_vendor(vendor_id, db)
    if not directory.is_directory(vendor):
        raise ContactError(409, "This vendor takes inquiries on Jorna. Send them one instead.")
    if not _counted_today(vendor.vendor_id, REVEAL, user_id=user.user_id, visitor_id=None, db=db):
        db.add(ListingContact(
            vendor_id=vendor.vendor_id, service_id=service_id, user_id=user.user_id,
            event_id=_own_event(event_id, user, db), kind=REVEAL, surface=_surface(surface),
        ))
        db.commit()
    return {
        "vendor_id": vendor.vendor_id,
        "phone": vendor.public_phone,
        "email": vendor.public_email,
        "website_url": vendor.website_url,
        "instagram_username": vendor.instagram_username,
    }


def record_tap(
    *, vendor_id: str, method: str, user: User | None, visitor_id: str | None,
    event_id: str | None = None, service_id: str | None = None, surface: str | None = None, db: Session,
) -> dict:
    vendor = _visible_vendor(vendor_id, db)
    if not directory.is_directory(vendor):
        raise ContactError(409, "Only directory listings record contact taps")
    if method not in METHODS:
        raise ContactError(400, f"method is one of {', '.join(METHODS)}")
    db.add(ListingContact(
        vendor_id=vendor.vendor_id, service_id=service_id, user_id=user.user_id if user else None,
        event_id=_own_event(event_id, user, db), visitor_id=visitor_id,
        kind=TAP, method=method, surface=_surface(surface),
    ))
    db.commit()
    return {"recorded": True}


# ── Owner requests ───────────────────────────────────────────────────


def owner_request(
    *, vendor_id: str, name: str, email: str, phone: str | None, action: str,
    message: str | None, honeypot: str | None, db: Session,
) -> dict:
    """"Is this your business?" A filled honeypot gets the same reply and
    nothing is kept, so a bot learns nothing."""
    vendor = _visible_vendor(vendor_id, db)
    if not directory.is_directory(vendor):
        raise ContactError(404, "Vendor not found")
    if action not in ("claim", "remove"):
        raise ContactError(400, "action is claim or remove")
    reply = {"received": True}
    if honeypot:
        logger.info("Owner request for %s dropped: honeypot filled", vendor_id)
        return reply
    db.add(ListingOwnerRequest(
        vendor_id=vendor.vendor_id, name=name.strip(), email=email.strip(),
        phone=(phone or "").strip() or None, action=action, message=(message or "").strip() or None,
    ))
    db.commit()
    return reply


def _request_dict(r: ListingOwnerRequest, business_name: str | None) -> dict:
    return {
        "request_id": r.request_id,
        "vendor_id": r.vendor_id,
        "business_name": business_name,
        "name": r.name,
        "email": r.email,
        "phone": r.phone,
        "action": r.action,
        "message": r.message,
        "created_at": r.created_at.isoformat() if r.created_at else None,
        "handled_at": r.handled_at.isoformat() if r.handled_at else None,
    }


def list_owner_requests(*, open_only: bool, db: Session) -> list[dict]:
    q = db.query(ListingOwnerRequest, Vendor.business_name).join(
        Vendor, ListingOwnerRequest.vendor_id == Vendor.vendor_id,
    )
    if open_only:
        q = q.filter(ListingOwnerRequest.handled_at.is_(None))
    return [_request_dict(r, name) for r, name in q.order_by(ListingOwnerRequest.created_at.desc()).all()]


def set_handled(*, request_id: str, handled: bool, db: Session) -> dict:
    r = db.query(ListingOwnerRequest).filter(ListingOwnerRequest.request_id == request_id).first()
    if r is None:
        raise ContactError(404, "Request not found")
    r.handled_at = _now() if handled else None
    db.commit()
    name = db.query(Vendor.business_name).filter(Vendor.vendor_id == r.vendor_id).scalar()
    return _request_dict(r, name)


# ── Totals for admins ────────────────────────────────────────────────


def _is_contact(kind: str, method: str | None) -> bool:
    return kind == REVEAL or (kind == TAP and method in OPEN_METHODS)


def totals(vendor_ids: list[str], db: Session) -> dict[str, dict]:
    """Per listing: views and contacts in the last 30 days and all time,
    and open owner requests."""
    out = {vid: {"views_30d": 0, "contacts_30d": 0, "views_total": 0, "contacts_total": 0, "open_owner_requests": 0}
           for vid in vendor_ids}
    if not vendor_ids:
        return out
    since = _now() - timedelta(days=30)
    rows = (
        db.query(
            ListingContact.vendor_id, ListingContact.kind, ListingContact.method,
            ListingContact.created_at >= since, func.count(),
        )
        .filter(ListingContact.vendor_id.in_(vendor_ids))
        .group_by(ListingContact.vendor_id, ListingContact.kind, ListingContact.method, ListingContact.created_at >= since)
        .all()
    )
    for vid, kind, method, recent, n in rows:
        t = out[vid]
        if kind == VIEW:
            t["views_total"] += n
            if recent:
                t["views_30d"] += n
        elif _is_contact(kind, method):
            t["contacts_total"] += n
            if recent:
                t["contacts_30d"] += n
    for vid, n in (
        db.query(ListingOwnerRequest.vendor_id, func.count())
        .filter(ListingOwnerRequest.vendor_id.in_(vendor_ids), ListingOwnerRequest.handled_at.is_(None))
        .group_by(ListingOwnerRequest.vendor_id)
        .all()
    ):
        out[vid]["open_owner_requests"] = n
    return out


def _guest_bucket(n: int | None) -> str:
    if not n:
        return "unknown"
    for top, label in ((50, "under 50"), (150, "50 to 149"), (300, "150 to 299"), (500, "300 to 499")):
        if n < top:
            return label
    return "500 or more"


def _budget_bucket(b: float | None) -> str:
    if not b:
        return "unknown"
    for top, label in ((10_000, "under $10k"), (25_000, "$10k to $25k"), (50_000, "$25k to $50k"), (100_000, "$50k to $100k")):
        if b < top:
            return label
    return "$100k or more"


def stats(*, vendor_id: str, db: Session) -> dict:
    """One vendor's numbers, totals only."""
    if db.query(Vendor.vendor_id).filter(Vendor.vendor_id == vendor_id).first() is None:
        raise ContactError(404, "Vendor not found")
    rows = (
        db.query(ListingContact, Event.event_type, Event.date_iso, Event.guest_count, Event.budget)
        .outerjoin(Event, ListingContact.event_id == Event.event_id)
        .filter(ListingContact.vendor_id == vendor_id)
        .all()
    )
    monthly: dict[str, dict] = defaultdict(lambda: {"views": 0, "contacts": 0})
    taps: Counter = Counter()
    clients: set[str] = set()
    by_type: Counter = Counter()
    by_month: Counter = Counter()
    by_guests: Counter = Counter()
    by_budget: Counter = Counter()
    views = contacts = with_event = 0
    for c, event_type, date_iso, guests, budget in rows:
        month = c.created_at.strftime("%Y-%m")
        if c.kind == VIEW:
            views += 1
            monthly[month]["views"] += 1
            continue
        if c.kind == TAP:
            taps[c.method] += 1
        if not _is_contact(c.kind, c.method):
            continue
        contacts += 1
        monthly[month]["contacts"] += 1
        if c.user_id:
            clients.add(c.user_id)
        if c.event_id and date_iso is not None:
            with_event += 1
            by_type[(event_type or "unknown").lower()] += 1
            by_month[(date_iso or "")[:7] or "unknown"] += 1
            by_guests[_guest_bucket(guests)] += 1
            by_budget[_budget_bucket(budget)] += 1
    return {
        "vendor_id": vendor_id,
        "views": views,
        "contacts": contacts,
        "clients": len(clients),
        "contacts_with_event": with_event,
        "monthly": [{"month": m, **v} for m, v in sorted(monthly.items())],
        "taps": {m: taps.get(m, 0) for m in METHODS},
        "by_event_type": dict(by_type),
        "by_event_month": dict(sorted(by_month.items())),
        "by_guest_count": dict(by_guests),
        "by_budget": dict(by_budget),
    }
