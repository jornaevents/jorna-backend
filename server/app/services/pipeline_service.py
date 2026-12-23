"""A vendor's leads: everything before a contract is signed, in one list.

The web app's Leads page (redesign step 2, docs/DECISIONS.md #20) used to be
assembled from three places — pending marketplace requests, unsigned
contracts, and the informal Lead table — each with its own idea of what
"needs you" meant. This puts them in one list with one set of rules, so web
and iOS can't disagree:

- **Inquiry**: nothing sent yet. A marketplace request, a lead (typed in, or
  added from a Messages thread), or a contract still in draft.
- **Negotiation**: the contract link has gone to the couple — sent, viewed,
  countered, changes proposed, declined or expired — and it isn't signed.

A request on a plan the client hasn't sent yet isn't on it either: the
vendor can't answer it until it's sent (booking_service.sent_to_vendor).

Signed contracts are bookings, not leads, and leave this list. Closed ones
(a declined request, a request the client cancelled, a declined contract, a
lead marked lost) stay in it archived, with an `outcome` saying how they
ended (DECISIONS #28). Voided contracts and converted leads leave it — a
lead converts from its own "Create contract", or when any contract is
written for the same client (contract_service.claim_open_leads).
Archived items stay in it, flagged, so the page can show them on request.
"""

from datetime import datetime, timezone

from sqlalchemy.orm import Session

from app.db.models import Booking, Bundle, Conversation, ConversationMember, Lead, User, Vendor
from app.models.schemas import BookingStatus, RejectionReason
from app.services.booking_service import _booking_dict, sent_to_vendor
from app.services.pricing import quantities, service_total_cents
from app.utils.timeutil import utc_iso


class PipelineError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


SUBJECT_ENQUIRY = "enquiry"

# Contract states once the link has been sent. "expired" is derived on read
# (contract_service.contract_state) but arrives here already resolved via
# _booking_dict's contract_status.
SENT_STATES = ("sent", "viewed", "declined", "expired", "awaiting_vendor")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _vendor_for(caller_user_id: str, db: Session) -> Vendor:
    vendor = db.query(Vendor).filter(Vendor.user_id == caller_user_id).first()
    if not vendor:
        raise PipelineError(403, "You must be a vendor to do this")
    return vendor


def _is_live_unsigned(b: Booking) -> bool:
    if b.signed_at is not None or b.cancelled_at is not None:
        return False
    if b.status == BookingStatus.REJECTED.value:
        return False
    if b.contract_token:
        return b.contract_status != "voided"
    # A marketplace request before it became a proposal.
    return b.status in (BookingStatus.PENDING.value, BookingStatus.NEGOTIATION_ONGOING.value)


def _attention(source: str, stage: str, d: dict) -> tuple[str | None, str | None]:
    """(needs_you | waiting | None, why). The order is the order a vendor
    should act in: a couple's proposed changes, then a counter, beat the
    contract's own state."""
    # The client signed; it's booked once the vendor does too (DECISIONS #34).
    if d.get("contract_status") == "awaiting_vendor":
        return "needs_you", "countersign"
    negotiation = d.get("negotiation")
    if negotiation and negotiation["waiting_vendor"]:
        return "needs_you", "changes_proposed"
    proposal = d.get("proposal_status")
    if proposal == "open":
        return "needs_you", "changes_proposed"
    if d.get("negotiation_awaiting_role") == "vendor":
        return "needs_you", "counter_offer"
    if d.get("negotiation_awaiting_role") == "client":
        return "waiting", "counter_sent"
    if source == "request":
        return "needs_you", "new_request"
    status = d.get("contract_status")
    if status == "declined":
        return "needs_you", "declined"
    if status == "expired":
        return "needs_you", "expired"
    if status == "draft":
        return "needs_you", "draft"
    if status in ("sent", "viewed"):
        # A version the vendor sent back in answer to proposed changes.
        if proposal in ("accepted", "revised"):
            return "waiting", "revised"
        if negotiation and negotiation["round"] > 1 and negotiation["turn"] == "client":
            return "waiting", "revised"
        return "waiting", status
    return None, None


def _latest(*stamps: str | None) -> str | None:
    present = [s for s in stamps if s]
    return max(present) if present else None


def _outcome(b: Booking) -> str | None:
    """How a lead ended without a signature, when it ended in a way the vendor
    wants to look back on: they declined the request, the client cancelled it,
    or the client declined the contract. A voided contract or a withdrawn
    booking is the vendor's own undo and stays out."""
    if b.signed_at is not None:
        return None
    reason = b.rejected_reason if b.status == BookingStatus.REJECTED.value else None
    if reason == RejectionReason.VENDOR_DECLINED.value:
        return "declined"
    if reason == RejectionReason.CLIENT_DECLINED.value:
        return "contract_declined"
    if reason == RejectionReason.CLIENT_CANCELLED.value or b.cancelled_at is not None:
        return "cancelled_by_client"
    return None


def _booking_item(b: Booking, d: dict, conversation_id: str | None, outcome: str | None = None) -> dict:
    source = "contract" if b.contract_token else "request"
    stage = "negotiation" if b.contract_token and d.get("contract_status") in SENT_STATES else "inquiry"
    # A closed lead is archived on its own: nothing more to do on it.
    archived = outcome is not None or b.vendor_archived_at is not None
    attention, reason = (None, None) if archived else _attention(source, stage, d)
    price = d.get("price")
    return {
        "id": f"booking:{b.booking_id}",
        "source": source,
        "stage": stage,
        "booking_id": b.booking_id,
        "lead_id": None,
        "conversation_id": conversation_id,
        "name": d.get("guest_name") or d.get("client_name") or "Client",
        "email": d.get("guest_email"),
        "phone": d.get("guest_phone"),
        "event_name": d.get("event_name"),
        "event_date": d.get("date_iso"),
        "event_date_end": d.get("date_end"),
        "location": d.get("location"),
        "service_name": d.get("service_name"),
        "estimated_value_cents": round(price * 100) if price is not None else None,
        "contract_status": d.get("contract_status"),
        "hold_expires_at": d.get("hold_expires_at"),
        "proposal_status": d.get("proposal_status"),
        "attention": attention,
        "attention_reason": reason,
        "archived": archived,
        "outcome": outcome,
        # The vendor's note when they declined a request; the client's reason
        # when they declined the contract.
        "outcome_note": d.get("vendor_decline_note") if outcome == "declined" else (
            d.get("decline_reason") if outcome == "contract_declined" else None
        ),
        "client_note": d.get("client_note"),
        "time_start": d.get("time_start"),
        "time_end": d.get("time_end"),
        "guest_count": d.get("guest_count"),
        "created_at": d.get("created_at"),
        "updated_at": _latest(
            d.get("created_at"), d.get("sent_at"), d.get("viewed_at"), d.get("declined_at"),
            utc_iso(b.cancelled_at) if outcome else None,
        ),
    }


def _lead_estimate_cents(lead: Lead) -> int | None:
    """The package they asked about, priced for what they told us: a flat
    package its price, a per-guest one times the guests, an hourly one times
    the hours. None with no package, or a rate whose quantity isn't known."""
    if lead.service is None:
        return None
    q = quantities(
        guest_count=lead.guest_count, date_iso=lead.event_date_iso,
        time_start=lead.time_start, time_end=lead.time_end,
    )
    return service_total_cents(lead.service, q)


def package_capacity(service) -> int | None:
    """A venue package's guest capacity (its "capacity" attribute), so the
    lead and the contract can say when the guests outnumber the room."""
    value = (getattr(service, "attributes", None) or {}).get("capacity") if service else None
    try:
        return int(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def _lead_item(lead: Lead) -> dict:
    # A lead marked lost is closed, so it's archived like a declined request.
    outcome = "not_going_ahead" if lead.status == "lost" else None
    archived = outcome is not None or lead.archived_at is not None
    # A lead nobody has replied to yet is the vendor's move; once they've
    # marked it contacted or quoted, it's waiting on the couple.
    if archived:
        attention, reason = None, None
    elif lead.status == "new":
        attention, reason = "needs_you", "new_lead"
    else:
        attention, reason = "waiting", lead.status
    return {
        "id": f"lead:{lead.lead_id}",
        "source": "lead",
        "stage": "inquiry",
        "booking_id": None,
        "lead_id": lead.lead_id,
        "conversation_id": lead.conversation_id,
        "name": lead.name,
        "email": lead.email,
        "phone": lead.phone,
        "event_name": lead.event_type,
        "event_date": lead.event_date_iso,
        "event_date_end": None,
        "location": lead.event_location,
        "service_name": lead.service.name if lead.service else None,
        # So "Create contract" can start from the package they asked about.
        "service_id": lead.service_id,
        "estimated_value_cents": _lead_estimate_cents(lead),
        "contract_status": None,
        "hold_expires_at": None,
        "attention": attention,
        "attention_reason": reason,
        "archived": archived,
        "outcome": outcome,
        "outcome_note": None,
        "created_at": utc_iso(lead.created_at),
        "updated_at": utc_iso(lead.updated_at),
        "note": lead.note,
        "lead_status": lead.status,
        "lead_source": lead.source or "manual",
        "guest_count": lead.guest_count,
        "time_start": lead.time_start,
        "time_end": lead.time_end,
        "package_capacity": package_capacity(lead.service),
    }


def _conversations_for(vendor: Vendor, bookings: list[Booking], leads: list[Lead], db: Session) -> dict[str, str]:
    """booking_id → the thread a vendor would open about it: the booking's own
    thread, else the thread its contract was written in, else the couple's
    enquiry with this vendor for the booking's event (DECISIONS #61), else
    the thread the lead it came from was added from. A few queries, not one
    per row."""
    ids = [b.booking_id for b in bookings]
    out: dict[str, str] = {}
    if not ids:
        return out
    for c in db.query(Conversation).filter(Conversation.booking_id.in_(ids)).all():
        out[c.booking_id] = c.conversation_id
    for b in bookings:
        if b.booking_id not in out and b.conversation_id:
            out[b.booking_id] = b.conversation_id
    clients = {b.user_id for b in bookings if b.user_id}
    if clients:
        threads = db.query(Conversation).filter(
            Conversation.subject_type == SUBJECT_ENQUIRY,
            Conversation.vendor_id == vendor.vendor_id,
            Conversation.client_user_id.in_(clients),
        ).all()
        by_client: dict[str, list[Conversation]] = {}
        for c in threads:
            by_client.setdefault(c.client_user_id, []).append(c)
        bundle_ids = {b.bundle_id for b in bookings if b.bundle_id}
        bundle_event = dict(
            db.query(Bundle.bundle_id, Bundle.event_id).filter(Bundle.bundle_id.in_(bundle_ids)).all()
        ) if bundle_ids else {}
        for b in bookings:
            if b.booking_id in out or b.user_id not in by_client:
                continue
            mine = by_client[b.user_id]
            event = bundle_event.get(b.bundle_id) if b.bundle_id else None
            match = (
                next((c for c in mine if c.event_id == event), None)
                or next((c for c in mine if c.event_id is None), None)
                or (mine[0] if len(mine) == 1 else None)
            )
            if match:
                out[b.booking_id] = match.conversation_id
    for lead in leads:
        if lead.converted_booking_id and lead.conversation_id and lead.converted_booking_id not in out:
            out[lead.converted_booking_id] = lead.conversation_id
    return out


def list_pipeline(*, caller_user_id: str, db: Session) -> dict:
    vendor = _vendor_for(caller_user_id, db)
    # A request on a plan the client hasn't sent isn't the vendor's to act on —
    # they can't accept it or send a contract — so it isn't a lead yet. It
    # arrives, with everything else on the plan, when the client presses Send.
    every = sent_to_vendor(db.query(Booking).filter(Booking.vendor_id == vendor.vendor_id)).all()
    bookings = [b for b in every if _is_live_unsigned(b)]
    closed = [(b, outcome) for b in every if not _is_live_unsigned(b) and (outcome := _outcome(b))]
    all_leads = db.query(Lead).filter(Lead.vendor_id == vendor.vendor_id).all()
    conversations = _conversations_for(vendor, bookings + [b for b, _ in closed], all_leads, db)

    items = [_booking_item(b, _booking_dict(b, db), conversations.get(b.booking_id)) for b in bookings]
    items += [
        _booking_item(b, _booking_dict(b, db), conversations.get(b.booking_id), outcome)
        for b, outcome in closed
    ]
    items += [
        _lead_item(lead) for lead in all_leads
        if not lead.converted_booking_id and lead.status != "won"
    ]
    items.sort(key=lambda i: i["updated_at"] or "", reverse=True)

    active = [i for i in items if not i["archived"]]
    return {
        "items": items,
        "counts": {
            "inquiries": sum(1 for i in active if i["stage"] == "inquiry"),
            "negotiations": sum(1 for i in active if i["stage"] == "negotiation"),
            "needs_you": sum(1 for i in active if i["attention"] == "needs_you"),
            "waiting": sum(1 for i in active if i["attention"] == "waiting"),
            "archived": len(items) - len(active),
        },
    }


def set_booking_archived(*, booking_id: str, archived: bool, caller_user_id: str, db: Session) -> dict:
    """Hide a request or unsigned contract from the vendor's active leads, or
    bring it back. Doesn't decline, void or notify anyone — a signed booking
    can't be archived, since it's no longer a lead."""
    vendor = _vendor_for(caller_user_id, db)
    booking = db.query(Booking).filter(Booking.booking_id == booking_id).first()
    if not booking or booking.vendor_id != vendor.vendor_id:
        raise PipelineError(404, "Booking not found")
    if booking.signed_at is not None:
        raise PipelineError(400, "A signed booking isn't a lead and can't be archived")
    if booking.client_signed_at is not None:
        raise PipelineError(400, "Your client has signed this — sign it, or decline to sign, instead of archiving it")
    booking.vendor_archived_at = _now() if archived else None
    db.commit()
    db.refresh(booking)
    return _booking_dict(booking, db)


def lead_from_conversation(*, conversation_id: str, caller_user_id: str, db: Session) -> tuple[dict, bool]:
    """"Add to leads" from a Messages thread: a lead for the couple on the
    other side. Returns (lead, created). Asking twice returns the same open
    lead instead of a duplicate."""
    from app.services.contract_service import _lead_dict

    vendor = _vendor_for(caller_user_id, db)
    conv = db.query(Conversation).filter(Conversation.conversation_id == conversation_id).first()
    is_member = conv and db.query(ConversationMember).filter(
        ConversationMember.conversation_id == conversation_id,
        ConversationMember.user_id == caller_user_id,
    ).first()
    if not conv or not is_member:
        raise PipelineError(404, "Conversation not found")

    client_id = conv.client_user_id
    if not client_id:
        # A bundle chat has no single couple to make a lead of.
        raise PipelineError(400, "Only a conversation with one couple can become a lead")

    existing = db.query(Lead).filter(
        Lead.vendor_id == vendor.vendor_id,
        Lead.conversation_id == conversation_id,
        Lead.converted_booking_id.is_(None),
        Lead.status.notin_(("won", "lost")),
    ).first()
    if existing:
        if existing.archived_at is not None:
            existing.archived_at = None
            existing.updated_at = _now()
            db.commit()
            db.refresh(existing)
        return _lead_dict(existing), False

    client = db.query(User).filter(User.user_id == client_id).first()
    name = f"{client.f_name or ''} {client.l_name or ''}".strip() if client else ""
    now = _now()
    lead = Lead(
        vendor_id=vendor.vendor_id,
        name=name or "New client",
        email=client.email if client else None,
        phone=client.phone if client else None,
        status="new",
        source="messages",
        user_id=client_id,
        conversation_id=conversation_id,
        event_id=conv.event_id,
        created_at=now,
        updated_at=now,
    )
    db.add(lead)
    db.commit()
    db.refresh(lead)
    return _lead_dict(lead), True
