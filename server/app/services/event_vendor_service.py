"""The client event's vendor rows and the actions that actually need the client."""

from datetime import datetime, timezone

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app import taxonomy
from app.services import directory
from app.db.models import (
    Booking, Bundle, Conversation, Event, GroupMessage, Lead, ListingContact, OutsideBooking, Service, User, Vendor,
)
from app.services import contract_document, field_negotiation_service, proposal_service
from app.services.booking_service import (
    _DEAD_BOOKING_STATUSES, _DEAD_VENUE_PAYMENT_STATUSES, estimate_amount_cents, resolve_total_cents,
)
from app.services.contract_service import contract_state
from app.services.event_service import EventError
from app.services.names import vendor_display_name
from app.services.pricing import normalize_unit
from app.taxonomy.data import SERVICES
from app.utils.timeutil import utc_iso


def _category(vendor: Vendor, service: Service | None) -> str:
    if service:
        return service.service_key or taxonomy.from_legacy(service.category, service.subcategory) or service.category or vendor.category
    return taxonomy.from_legacy(vendor.category, vendor.subcategory) or vendor.category


def _action(kind: str, **details) -> dict:
    return {"kind": kind, **details}


def _contract_action(booking: Booking, state: str | None, now: datetime, db: Session) -> dict | None:
    if state in ("sent", "viewed") and booking.client_signed_at is None:
        if field_negotiation_service.is_fields(booking):
            if booking.negotiation_turn == "vendor" or field_negotiation_service.waits_on_vendor(booking, db):
                return None
            changed = (booking.negotiation_round or 1) > 1
        else:
            proposal = proposal_service.latest_status(db, booking)
            if proposal == "open":
                return None
            changed = proposal in ("accepted", "declined", "revised")
        return _action(
            "review_changes" if changed else "review_contract",
            booking_id=booking.booking_id, due_at=utc_iso(booking.hold_expires_at),
        )
    if booking.signed_at is None:
        return None
    payments = []
    for installment in booking.payment_schedule or ():
        due = contract_document.effective_due(installment, booking)
        if due and due <= now.date() and not (installment.get("marked_paid_at") or installment.get("confirmed_at")):
            payments.append((due, installment))
    if payments:
        due, installment = min(payments, key=lambda item: item[0])
        return _action(
            "pay", booking_id=booking.booking_id, installment_id=installment["id"],
            amount_cents=installment["amount_cents"], due_on=due.isoformat(),
        )
    if (
        not booking.payment_schedule and booking.deposit_amount_cents
        and not (booking.deposit_marked_paid_at or booking.deposit_confirmed_received_at)
        and booking.payment_status == "unpaid"
    ):
        return _action(
            "pay", booking_id=booking.booking_id, installment_id=None,
            amount_cents=booking.deposit_amount_cents, due_on=booking.signed_at.date().isoformat(),
        )
    return None


def _row(
    vendor: Vendor, vendor_user: User, service: Service | None, total_cents: int | None,
    *, category: str | None = None, **fields,
) -> dict:
    category = category or _category(vendor, service)
    source = (service.price_source if service else None) or "vendor"
    if source == "on_request":
        # No price to show or add up (DECISIONS #77).
        total_cents = None
    return {
        "id": f"{vendor.vendor_id}:{category}",
        "vendor_id": vendor.vendor_id,
        "vendor_name": vendor_display_name(vendor, vendor_user),
        **directory.listing_fields(vendor),
        "category": category,
        "service_id": service.service_id if service else None,
        "service_name": service.name if service else None,
        "price": {
            "amount_cents": total_cents,
            "rate_cents": round(service.price * 100) if service and total_cents is None and source != "on_request" else None,
            "unit": normalize_unit(service.price_unit) if service and total_cents is None else None,
            "source": source,
            "low": service.price_low if service else None,
            "high": service.price_high if service else None,
        },
        **fields,
    }


def _category_matches(needed: str, category: str) -> bool:
    if needed == category:
        return True
    return category in taxonomy.slot_services(needed) or (
        taxonomy.from_legacy(needed) == category
    )


def _listing_category(vendor: Vendor, service: Service | None) -> str:
    if service is not None:
        return _category(vendor, service)
    return (vendor.specialties or [None])[0] or _category(vendor, None)


def _directory_rows(event_id: str, user_id: str, add, db: Session) -> int:
    """Directory listings on the board (DECISIONS #77): each listing the
    client contacted for this event sits in Inquiry as "Contacted", and each
    vendor booked outside Jorna is Booked. Returns the outside bookings'
    committed cents."""
    contacted = (
        db.query(ListingContact.vendor_id, func.max(ListingContact.service_id), func.max(ListingContact.created_at))
        .filter(
            ListingContact.user_id == user_id,
            ListingContact.event_id == event_id,
            ListingContact.kind.in_(("reveal", "tap")),
        )
        .group_by(ListingContact.vendor_id)
        .all()
    )
    for vendor_id, service_id, last_at in contacted:
        found = (
            db.query(Vendor, User).join(User, User.user_id == Vendor.user_id)
            .filter(Vendor.vendor_id == vendor_id, directory.visible()).first()
        )
        if found is None:
            continue
        vendor, vendor_user = found
        service = db.query(Service).filter(Service.service_id == service_id).first() if service_id else None
        add(_row(
            vendor, vendor_user, service, None, category=_listing_category(vendor, service),
            stage="inquiry", source="contacted", label="Contacted", contacted_at=utc_iso(last_at),
            booking_id=None, lead_id=None, conversation_id=None, plan_booking_id=None, bundle_id=None,
            contract_status=None,
            signed_at=None, currency="usd", payment_schedule=None, payment_methods=None,
            next_action=_action("contact", vendor_id=vendor.vendor_id),
        ), 2)

    committed = 0
    outside = (
        db.query(OutsideBooking, Vendor, User)
        .outerjoin(Vendor, Vendor.vendor_id == OutsideBooking.vendor_id)
        .outerjoin(User, User.user_id == Vendor.user_id)
        .filter(OutsideBooking.event_id == event_id, OutsideBooking.user_id == user_id)
        .all()
    )
    for row, vendor, vendor_user in outside:
        committed += row.price_cents or 0
        price = {"amount_cents": row.price_cents, "rate_cents": None, "unit": None,
                 "source": "outside", "low": None, "high": None}
        extra = dict(
            stage="booked", source="outside", outside_booking_id=row.outside_booking_id, note=row.note,
            booking_id=None, lead_id=None, conversation_id=None, plan_booking_id=None, bundle_id=None,
            contract_status=None,
            signed_at=None, currency="usd", payment_schedule=None, payment_methods=None,
            next_action=None,
        )
        if vendor is not None:
            item = _row(vendor, vendor_user, None, row.price_cents, category=row.service_key, **extra)
            item["price"] = price
        else:
            item = {
                "id": f"outside-{row.outside_booking_id}:{row.service_key}",
                "vendor_id": None,
                "vendor_name": row.vendor_name,
                "listing_type": "outside",
                "category": row.service_key,
                "service_id": None,
                "service_name": None,
                "price": price,
                **extra,
            }
        add(item, 5)
    return committed


def list_event_vendors(*, event_id: str, user_id: str, db: Session) -> dict:
    event = db.query(Event).filter(Event.event_id == event_id, Event.user_id == user_id).first()
    if event is None:
        raise EventError(404, "Event not found")

    bookings = (
        db.query(Booking, Bundle, Vendor, User, Service)
        .outerjoin(Bundle, Bundle.bundle_id == Booking.bundle_id)
        .join(Vendor, Vendor.vendor_id == Booking.vendor_id)
        .join(User, User.user_id == Vendor.user_id)
        .join(Service, Service.service_id == Booking.service_id)
        .filter(
            Booking.user_id == user_id,
            or_(
                (Bundle.event_id == event_id) & (Bundle.user_id == user_id) & (Bundle.status != "cancelled"),
                Booking.bundle_id.is_(None) & (Booking.event_id == event_id),
            ),
            Booking.status.notin_(_DEAD_BOOKING_STATUSES),
            Booking.payment_status.notin_(_DEAD_VENUE_PAYMENT_STATUSES),
            Booking.cancelled_at.is_(None),
            or_(Booking.contract_status.is_(None), Booking.contract_status.notin_(("draft", "declined", "voided"))),
        )
        .order_by(Booking.created_at.desc().nulls_last(), Booking.booking_id)
        .all()
    )
    leads = (
        db.query(Lead, Vendor, User)
        .join(Vendor, Vendor.vendor_id == Lead.vendor_id)
        .join(User, User.user_id == Vendor.user_id)
        .filter(Lead.user_id == user_id, Lead.event_id == event_id, Lead.status != "lost")
        .order_by(Lead.updated_at.desc(), Lead.lead_id)
        .all()
    )
    # A failed/closed contract ends the converted inquiry. A draft simply
    # leaves it at Inquiry and must never expose the vendor's private terms.
    converted_ids = {lead.converted_booking_id for lead, _, _ in leads if lead.converted_booking_id}
    converted_states = dict(db.query(Booking.booking_id, Booking.contract_status).outerjoin(
        Bundle, Bundle.bundle_id == Booking.bundle_id,
    ).filter(
        Booking.booking_id.in_(converted_ids), Booking.user_id == user_id,
        func.coalesce(Bundle.event_id, Booking.event_id) == event_id,
    ).all()) if converted_ids else {}

    conversation_ids = {lead.conversation_id for lead, _, _ in leads if lead.conversation_id}
    latest_messages = {}
    if conversation_ids:
        message_rank = db.query(
            GroupMessage.conversation_id, GroupMessage.sender_id, GroupMessage.created_at,
            func.row_number().over(
                partition_by=GroupMessage.conversation_id,
                order_by=(GroupMessage.created_at.desc(), GroupMessage.message_id.desc()),
            ).label("position"),
        ).filter(
            GroupMessage.conversation_id.in_(conversation_ids),
            GroupMessage.kind == "text", GroupMessage.sender_id.isnot(None),
        ).subquery()
        latest_messages = {
            row.conversation_id: row
            for row in db.query(message_rank).filter(message_rank.c.position == 1)
        }

    booking_ids = [booking.booking_id for booking, _, _, _, _ in bookings if not booking.conversation_id]
    booking_threads = {
        booking_id: conversation_id
        for booking_id, conversation_id in db.query(Conversation.booking_id, Conversation.conversation_id).filter(
            Conversation.booking_id.in_(booking_ids), Conversation.client_user_id == user_id,
        ).order_by(Conversation.created_at, Conversation.conversation_id)
    } if booking_ids else {}

    rows: dict[str, tuple[int, dict]] = {}
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    committed_cents = 0

    def add(row: dict, priority: int) -> None:
        previous = rows.get(row["id"])
        if previous is None or priority > previous[0]:
            if previous is not None:
                row["plan_booking_id"] = row["plan_booking_id"] or previous[1]["plan_booking_id"]
                row["bundle_id"] = row["bundle_id"] or previous[1]["bundle_id"]
            rows[row["id"]] = (priority, row)
        elif row["plan_booking_id"] and not previous[1]["plan_booking_id"]:
            previous[1]["plan_booking_id"] = row["plan_booking_id"]
            previous[1]["bundle_id"] = row["bundle_id"]

    for booking, bundle, vendor, vendor_user, service in bookings:
        state = contract_state(booking, now)
        total = resolve_total_cents(booking, service)
        conversation_id = booking.conversation_id or booking_threads.get(booking.booking_id)
        is_pick = bundle is not None and bundle.status == "draft" and booking.status == "pending" and state is None
        if booking.signed_at or (not booking.contract_token and booking.status in ("approved", "payment_confirmed")):
            stage, priority = "booked", 4
            committed_cents += total or 0
        elif state is not None or booking.status == "negotiation_ongoing":
            stage, priority = "negotiation", 3
        else:
            stage, priority = "inquiry", 1 if is_pick else 2
        if is_pick and directory.is_directory(vendor):
            # A directory listing takes no inquiry: the client contacts them
            # directly (DECISIONS #77).
            action = _action("contact", vendor_id=vendor.vendor_id)
        elif is_pick:
            action = _action("send_inquiry", booking_id=booking.booking_id)
        else:
            action = _contract_action(booking, state, now, db)
        add(_row(
            vendor, vendor_user, service, total,
            stage=stage, source="plan_pick" if is_pick else "booking",
            booking_id=booking.booking_id, lead_id=None, conversation_id=conversation_id,
            plan_booking_id=booking.booking_id if bundle else None, bundle_id=bundle.bundle_id if bundle else None,
            contract_status=state, signed_at=utc_iso(booking.signed_at),
            currency=booking.currency, payment_schedule=contract_document.schedule_view(booking),
            payment_methods={"venmo": vendor.venmo_handle, "zelle": vendor.zelle_contact}
            if stage == "booked" and booking.payment_method == "manual" else None,
            next_action=action,
        ), priority)

    for lead, vendor, vendor_user in leads:
        if lead.converted_booking_id in converted_states and converted_states[lead.converted_booking_id] != "draft":
            continue
        if lead.status == "won" and not lead.converted_booking_id:
            continue
        reply = latest_messages.get(lead.conversation_id)
        next_action = (
            _action("reply", conversation_id=lead.conversation_id, received_at=utc_iso(reply.created_at))
            if reply and reply.sender_id == vendor.user_id else None
        )
        service = lead.service
        total = estimate_amount_cents(
            service, guest_count=lead.guest_count, date_iso=lead.event_date_iso,
            time_start=lead.time_start, time_end=lead.time_end,
        )
        if total is None and service and normalize_unit(service.price_unit) in (None, "event"):
            total = round(service.price * 100)
        add(_row(
            vendor, vendor_user, service, total,
            stage="inquiry", source="lead", booking_id=None, lead_id=lead.lead_id,
            plan_booking_id=None, bundle_id=None, conversation_id=lead.conversation_id,
            contract_status=None, signed_at=None,
            currency="usd", payment_schedule=None, payment_methods=None,
            next_action=next_action,
        ), 2)

    committed_cents += _directory_rows(event_id, user_id, add, db)

    category_order = {service["key"]: index for index, service in enumerate(SERVICES)}
    items = sorted(
        (row for _, row in rows.values()),
        key=lambda row: (category_order.get(row["category"], len(category_order)), row["category"], row["id"]),
    )
    needed = list(dict.fromkeys(category.strip().lower() for category in event.services_needed or () if category.strip()))
    chosen = {row["category"] for row in items}
    booked = {row["category"] for row in items if row["stage"] == "booked"}
    extra = {category for category in chosen if not any(_category_matches(slot, category) for slot in needed)}
    return {
        "event_id": event_id,
        "vendors": items,
        "open_categories": [slot for slot in needed if not any(_category_matches(slot, category) for category in chosen)],
        "category_count": len(needed) + len(extra),
        "booked_category_count": len(extra & booked) + sum(
            any(_category_matches(slot, category) for category in booked) for slot in needed
        ),
        "committed_cents": committed_cents,
    }
