"""Business logic for conversations.

A conversation is about one of three things, and `subject_type` says which:

    bundle    the group chat for a plan — every vendor on it, and the client
    booking   the client and one vendor, privately, about one booking
    enquiry   the client and one vendor, before anything is booked

Only the first existed. The second was a separate table with its own service and
no caller anywhere in the web app; the third could not exist at all, because a
conversation needed a bundle. See migration 0042.
"""

import logging
from datetime import datetime, timedelta, timezone
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.services import directory
from app.services.message_labels import client_labels
from app.services.names import vendor_display_name, vendor_user_display_name
from html import escape

from app.config import CLIENT_WEB_APP_URL
from app.db.models import (
    Booking, Bundle, Conversation, ConversationMember, Event,
    GroupMessage, GroupMessageRead, Lead, Service, User, UserBlock, Vendor,
)

logger = logging.getLogger(__name__)

SUBJECT_BUNDLE = "bundle"
SUBJECT_BOOKING = "booking"
SUBJECT_ENQUIRY = "enquiry"

# The lead source inquiry_service writes for the client's inquiry form.
INQUIRY_FORM_SOURCE = "inquiry_form"
# A vendor asking the client for that form (DECISIONS #54), and how often.
KIND_INQUIRY_REQUEST = "inquiry_request"
INQUIRY_REQUEST_EVERY = timedelta(hours=24)

# ── Limits ────────────────────────────────────────────────────────────
#
# Item 8 in CLIENT_FLOW_PLAN deferred client→vendor messaging with a condition:
# build it *with* the limits, because it is the one surface a spammer can reach
# every vendor through. These are those limits.
#
# slowapi is wired (app/limiter.py) but keyed on IP at 60/minute, which is flood
# control, not spam control — one client on one connection can be well inside it
# and still contact three hundred vendors. These are per user and enforced here,
# where the rule is about who is asking rather than where from.

# The anti-spray rule, and the one that matters. A client may hold this many
# enquiries that no vendor has answered yet; the next one is refused until
# somebody replies. Bulk contact can only take this shape, and a client with a
# real question has one or two outstanding, not ten.
#
# Note this is not the "no second thread to a vendor who hasn't replied" from
# MESSAGING_PROPOSAL: threads are one per client, vendor and event (DECISIONS
# #61), and a question with no event reuses the one the client already has with
# that vendor. Written per-pair, the same intent is a cap across vendors.
MAX_UNANSWERED_ENQUIRIES = 3

# A ceiling for the pathological case, where every vendor answers promptly and
# the rule above never bites.
MAX_ENQUIRIES_PER_DAY = 10

# Flood control, per user rather than per IP, across every thread they're in.
MAX_MESSAGES_PER_MINUTE = 20


class ConversationError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


# ── Helpers ───────────────────────────────────────────────────────────


def _assert_is_member(conversation_id: str, caller_user_id: str, db: Session) -> None:
    member = db.query(ConversationMember).filter(
        ConversationMember.conversation_id == conversation_id,
        ConversationMember.user_id == caller_user_id,
    ).first()
    if not member:
        raise ConversationError(403, "You are not a member of this conversation")


def _get_vendor_user_ids(bundle_id: str, db: Session) -> list[str]:
    """Return the user_ids of all vendor users in a bundle's bookings."""
    bookings = db.query(Booking).filter(Booking.bundle_id == bundle_id).all()
    vendor_user_ids = []
    seen = set()
    for booking in bookings:
        vendor = db.query(Vendor).filter(Vendor.vendor_id == booking.vendor_id).first()
        # A directory listing isn't on Jorna to talk to (DECISIONS #77).
        if vendor and not directory.is_directory(vendor) and vendor.user_id not in seen:
            vendor_user_ids.append(vendor.user_id)
            seen.add(vendor.user_id)
    return vendor_user_ids


def _member_dict(user: User) -> dict:
    return {
        "user_id": user.user_id,
        "f_name": user.f_name,
        "l_name": user.l_name,
        "pfp_url": user.pfp_url,
    }


def _display_name(conv: Conversation, members: list[User], caller_user_id: str, db: Session) -> str:
    """What to call this chat, from the caller's side of it.

    A bundle chat is named for the plan and keeps the name it was given. The
    two-person threads are not: "Priya Sharma" is the right name for a thread
    the vendor is reading and the wrong one for the client, who is not talking
    to themselves. So they are named at read time, per viewer, and their stored
    `name` is empty.
    """
    if conv.subject_type == SUBJECT_BUNDLE:
        return conv.name

    other = next((u for u in members if u.user_id != caller_user_id), None)
    who = vendor_user_display_name(other, "Conversation")
    booking = (
        db.query(Booking).filter(Booking.booking_id == conv.booking_id).first()
        if conv.subject_type == SUBJECT_BOOKING and conv.booking_id else None
    )
    if other is None and booking is not None:
        # The client is on the contract link, not a member (DECISIONS #41).
        from app.services.guest_message_service import client_label
        who = client_label(booking)

    if booking is not None:
        service = (
            db.query(Service).filter(Service.service_id == booking.service_id).first()
            if booking else None
        )
        # The service, not the plan: this thread is about one booking, and the
        # plan's own chat is a separate row in the same list.
        return f"{who} · {service.name}" if service else who

    return who


def _conversation_dict(
    conv: Conversation,
    members: list[User],
    last_message: GroupMessage | None,
    *,
    caller_user_id: str | None = None,
    unread_count: int = 0,
    db: Session | None = None,
    label: dict | None = None,
    has_inquiry: bool = False,
    where: dict | None = None,
) -> dict:
    where = where or {}
    return {
        "conversation_id": conv.conversation_id,
        "subject_type": conv.subject_type,
        "bundle_id": conv.bundle_id,
        "booking_id": conv.booking_id,
        "vendor_id": conv.vendor_id,
        "type": conv.type,
        "name": (
            _display_name(conv, members, caller_user_id, db)
            if caller_user_id and db is not None
            else conv.name
        ),
        "member_count": len(members),
        "members": [_member_dict(u) for u in members],
        # Per row, not one number for the whole inbox. The tab could say "you
        # have 4 unread" and not which of eleven chats they were in.
        "unread_count": unread_count,
        # Inquiry, Negotiation, Booked or Closed, with the booking it's about —
        # set only for the client in a chat with one vendor, who sees the same
        # label that vendor does (message_labels). Null otherwise.
        "label": label,
        # The client has sent this vendor the inquiry form from this thread
        # (a lead with source "inquiry_form" on it): what a contract is built
        # from, so the vendor's Send contract waits for it (DECISIONS #54).
        "has_inquiry": has_inquiry,
        # Which event the chat is about and what kind of vendor it's with, so
        # the client's Messages can group by event, then by category
        # (DECISIONS #61). Null when there's no event or no vendor.
        "event_id": where.get("event_id"),
        "event_name": where.get("event_name"),
        "event_date": where.get("event_date"),
        "event_date_end": where.get("event_date_end"),
        "event_location": where.get("event_location"),
        "vendor_category": where.get("vendor_category"),
        "last_message": {
            "content": last_message.content,
            "sender_id": last_message.sender_id,
            "kind": last_message.kind,
            "created_at": last_message.created_at.isoformat(),
        } if last_message else None,
        "created_at": conv.created_at.isoformat(),
    }


def _unread_by_conversation(
    conv_ids: list[str], caller_user_id: str, db: Session
) -> dict[str, int]:
    """Unread counts for many conversations in one query.

    A per-conversation count inside the list loop would be one query per row on
    a page that already does several; this is the same arithmetic done once.
    """
    if not conv_ids:
        return {}
    rows = (
        db.query(GroupMessage.conversation_id, func.count(GroupMessage.message_id))
        .outerjoin(
            GroupMessageRead,
            (GroupMessageRead.message_id == GroupMessage.message_id)
            & (GroupMessageRead.user_id == caller_user_id),
        )
        .filter(
            GroupMessage.conversation_id.in_(conv_ids),
            GroupMessageRead.read_id.is_(None),
        )
        .group_by(GroupMessage.conversation_id)
        .all()
    )
    counts = {conv_id: count for conv_id, count in rows}
    # "Mark as unread": a thread the reader flagged counts as unread even with
    # every message read, until they open it again.
    flagged = db.query(ConversationMember.conversation_id).filter(
        ConversationMember.conversation_id.in_(conv_ids),
        ConversationMember.user_id == caller_user_id,
        ConversationMember.marked_unread_at.isnot(None),
    ).all()
    for (conv_id,) in flagged:
        counts[conv_id] = max(counts.get(conv_id, 0), 1)
    return counts


def _where(conversations: list[Conversation], db: Session) -> dict[str, dict]:
    """For each conversation, the event it's about and its vendor's category,
    in a few queries for the whole list.

    The event is the conversation's own (0095), else its plan's, else its
    booking's plan's — a plan can be moved to another event after its chat was
    made, and a thread from before 0095 may not have been backfilled. The
    category is the booked package's, else the package the client's inquiry
    asked about, else the vendor's own.
    """
    if not conversations:
        return {}
    booking_ids = {c.booking_id for c in conversations if c.booking_id}
    bookings = {
        b.booking_id: b for b in db.query(Booking).filter(Booking.booking_id.in_(booking_ids)).all()
    } if booking_ids else {}
    bundle_ids = {c.bundle_id for c in conversations if c.bundle_id} | {
        b.bundle_id for b in bookings.values() if b.bundle_id
    }
    bundle_event = dict(
        db.query(Bundle.bundle_id, Bundle.event_id).filter(Bundle.bundle_id.in_(bundle_ids)).all()
    ) if bundle_ids else {}

    def event_of(c: Conversation) -> str | None:
        if c.subject_type == SUBJECT_BUNDLE and c.bundle_id:
            return bundle_event.get(c.bundle_id) or c.event_id
        booking = bookings.get(c.booking_id) if c.booking_id else None
        return (
            c.event_id
            or (bundle_event.get(c.bundle_id) if c.bundle_id else None)
            or (bundle_event.get(booking.bundle_id) if booking and booking.bundle_id else None)
        )

    event_ids = {e for e in (event_of(c) for c in conversations) if e}
    events = {
        e.event_id: e for e in db.query(Event).filter(Event.event_id.in_(event_ids)).all()
    } if event_ids else {}

    vendor_ids = {c.vendor_id for c in conversations if c.vendor_id}
    vendor_category = dict(
        db.query(Vendor.vendor_id, Vendor.category).filter(Vendor.vendor_id.in_(vendor_ids)).all()
    ) if vendor_ids else {}
    conv_ids = [c.conversation_id for c in conversations if c.vendor_id]
    lead_service = {
        cid: sid for cid, sid in db.query(Lead.conversation_id, Lead.service_id).filter(
            Lead.conversation_id.in_(conv_ids), Lead.service_id.isnot(None),
        ).order_by(Lead.updated_at).all()
    } if conv_ids else {}
    service_ids = set(lead_service.values()) | {b.service_id for b in bookings.values()}
    service_category = dict(
        db.query(Service.service_id, Service.category).filter(Service.service_id.in_(service_ids)).all()
    ) if service_ids else {}

    out = {}
    for c in conversations:
        event = events.get(event_of(c) or "")
        category = None
        if c.vendor_id:
            booking = bookings.get(c.booking_id) if c.booking_id else None
            category = (
                (service_category.get(booking.service_id) if booking else None)
                or service_category.get(lead_service.get(c.conversation_id, ""))
                or vendor_category.get(c.vendor_id)
            )
        out[c.conversation_id] = {
            "event_id": event.event_id if event else None,
            "event_name": event.name if event else None,
            "event_date": event.date_iso if event else None,
            "event_date_end": event.date_end if event else None,
            "event_location": event.location if event else None,
            "vendor_category": category,
        }
    return out


def _message_dict(
    msg: GroupMessage, sender: User | None, read_by: list[str], link_client: str | None = None,
    *, sender_name: str | None = None,
) -> dict:
    return {
        "message_id": msg.message_id,
        "conversation_id": msg.conversation_id,
        "sender_id": msg.sender_id,
        # No sender: the client on the contract link (DECISIONS #41).
        "sender_name": (sender_name or vendor_user_display_name(sender, "Someone")) if sender else (link_client if msg.sender_id is None else None),
        "from_link_client": msg.sender_id is None,
        "sender_pfp": sender.pfp_url if sender else None,
        "content": msg.content,
        "created_at": msg.created_at.isoformat(),
        "kind": msg.kind,
        "meta": msg.meta,
        "read_by": read_by,
    }


# ── Core conversation creation ─────────────────────────────────────────


def create_bundle_conversations(*, bundle_id: str, client_user_id: str, db: Session) -> list[dict]:
    """Create vendors_only and all_parties group chats for a bundle.
    Called automatically when a bundle is created.
    """
    bundle = db.query(Bundle).filter(Bundle.bundle_id == bundle_id).first()
    if not bundle:
        raise ConversationError(404, "Bundle not found")

    vendor_user_ids = _get_vendor_user_ids(bundle_id, db)
    now = datetime.now(timezone.utc)
    created = []

    for conv_type, member_ids in [
        ("vendors_only", vendor_user_ids),
        ("all_parties", list(dict.fromkeys([client_user_id] + vendor_user_ids))),
    ]:
        # Skip vendors_only if there are no vendors yet
        if conv_type == "vendors_only" and not vendor_user_ids:
            continue
        label = "Vendors" if conv_type == "vendors_only" else "All Parties"
        conv = Conversation(
            subject_type=SUBJECT_BUNDLE,
            bundle_id=bundle_id,
            event_id=bundle.event_id,
            type=conv_type,
            name=f"{bundle.name} — {label}",
            created_at=now,
        )
        db.add(conv)
        db.flush()

        for uid in member_ids:
            db.add(ConversationMember(
                conversation_id=conv.conversation_id,
                user_id=uid,
                joined_at=now,
            ))

        db.commit()
        members = db.query(User).filter(User.user_id.in_(member_ids)).all()
        created.append(_conversation_dict(conv, members, None))

    # Notify all vendors that they've been added to group chats
    try:
        from app.utils.notifications import send_push_to_user
        for uid in vendor_user_ids:
            user = db.query(User).filter(User.user_id == uid).first()
            if user:
                send_push_to_user(
                    user,
                    "You've been added to a group chat",
                    f"You're now part of group chats for bundle '{bundle.name}'.",
                    {"bundle_id": bundle_id, "type": "added_to_conversation"},
                    db=db,
                )
    except Exception as exc:
        logger.warning("Failed to notify vendors of group chat creation: %s", exc)

    return created


# ── Two-person threads ────────────────────────────────────────────────


def _vendor_user(vendor_id: str, db: Session) -> User:
    vendor = db.query(Vendor).filter(Vendor.vendor_id == vendor_id).first()
    if not vendor:
        raise ConversationError(404, "Vendor not found")
    user = db.query(User).filter(User.user_id == vendor.user_id).first()
    if not user:
        raise ConversationError(404, "Vendor has no account")
    return user


def _assert_not_blocked(a: str, b: str, db: Session) -> None:
    """Refuse in either direction.

    Client-side filtering alone is not enforcement — it is a request that the
    other end behave. It costs one query to mean it, and this is the surface
    where it matters: everywhere else a block hides content, here it would be a
    stranger arriving in an inbox. Checked on opening a thread and on every
    send into a two-person one (_assert_direct_not_blocked).
    """
    blocked = db.query(UserBlock).filter(
        ((UserBlock.blocker_user_id == a) & (UserBlock.blocked_user_id == b))
        | ((UserBlock.blocker_user_id == b) & (UserBlock.blocked_user_id == a))
    ).first()
    if blocked:
        raise ConversationError(403, "You can't message this person.")


def _create_thread(
    *, subject_type: str, client_user_id: str | None, other_user_id: str,
    vendor_id: str | None, booking_id: str | None, db: Session,
    bundle_id: str | None = None, event_id: str | None = None,
) -> Conversation:
    now = datetime.now(timezone.utc)
    conv = Conversation(
        subject_type=subject_type,
        bundle_id=bundle_id,
        event_id=event_id,
        booking_id=booking_id,
        vendor_id=vendor_id,
        client_user_id=client_user_id,
        type="direct",
        # Named per viewer at read time — see _display_name.
        name="",
        created_at=now,
    )
    db.add(conv)
    db.flush()
    # No client member for a booking whose client has only the contract link
    # (DECISIONS #41): they read and write through the link instead.
    for uid in dict.fromkeys(u for u in (client_user_id, other_user_id) if u):
        db.add(ConversationMember(
            conversation_id=conv.conversation_id, user_id=uid, joined_at=now,
        ))
    db.commit()
    db.refresh(conv)
    return conv


def _assert_enquiry_allowed(client_user_id: str, db: Session) -> None:
    """The limits from MESSAGING_PROPOSAL §Limits, checked on opening a thread.

    Deliberately not checked on every message: a conversation a vendor is taking
    part in is not spam, and a client who has to watch a counter while talking
    to someone who answered them is being punished for the behaviour we wanted.
    """
    unanswered = 0
    threads = db.query(Conversation).filter(
        Conversation.subject_type == SUBJECT_ENQUIRY,
        Conversation.client_user_id == client_user_id,
    ).all()
    for t in threads:
        replied = db.query(GroupMessage).filter(
            GroupMessage.conversation_id == t.conversation_id,
            GroupMessage.sender_id != client_user_id,
        ).first()
        if not replied:
            unanswered += 1
    if unanswered >= MAX_UNANSWERED_ENQUIRIES:
        raise ConversationError(
            429,
            f"You have {unanswered} questions still waiting for an answer. "
            "Give them a chance to reply before starting another.",
        )

    since = datetime.now(timezone.utc) - timedelta(days=1)
    today = db.query(Conversation).filter(
        Conversation.subject_type == SUBJECT_ENQUIRY,
        Conversation.client_user_id == client_user_id,
        Conversation.created_at >= since,
    ).count()
    if today >= MAX_ENQUIRIES_PER_DAY:
        raise ConversationError(429, "That's a lot of vendors for one day. Try again tomorrow.")


def _last_activity(conv: Conversation, db: Session):
    last = db.query(func.max(GroupMessage.created_at)).filter(
        GroupMessage.conversation_id == conv.conversation_id
    ).scalar()
    return last or conv.created_at


def client_thread(
    *, vendor_id: str, client_user_id: str, event_id: str | None, db: Session,
    reuse_named_thread: bool = True,
) -> Conversation | None:
    """This client's question thread with this vendor for this event, if
    there is one (DECISIONS #61).

    For an event: that event's thread, or else the client's thread with no
    event yet, which becomes this event's — the question they asked before
    choosing an event moves in with the inquiry that names it. With no event:
    the thread with no event, or else the one most recently active — asking
    from the vendor's page continues the conversation they're already having
    rather than starting another beside it.
    """
    threads = db.query(Conversation).filter(
        Conversation.subject_type == SUBJECT_ENQUIRY,
        Conversation.vendor_id == vendor_id,
        Conversation.client_user_id == client_user_id,
    ).all()
    loose = next((c for c in threads if c.event_id is None), None)
    if event_id is not None:
        exact = next((c for c in threads if c.event_id == event_id), None)
        if exact is not None:
            return exact
        if loose is not None:
            loose.event_id = event_id
            db.commit()
            db.refresh(loose)
        return loose
    if loose is not None or not threads or not reuse_named_thread:
        return loose
    return max(threads, key=lambda c: _last_activity(c, db))


def detach_events(event_ids, db: Session) -> None:
    """Before events are deleted: their chats, leads and bookings stay. Postgres
    does this itself (ON DELETE SET NULL); SQLite, which the tests run on,
    doesn't enforce foreign keys. Doesn't commit."""
    for model in (Conversation, Lead, Booking):
        db.query(model).filter(model.event_id.in_(event_ids)).update(
            {model.event_id: None}, synchronize_session=False
        )
    # Bookings made outside Jorna belong to the event and go with it
    # (DECISIONS #77); listing contacts stay as counts without it.
    from app.db.models import ListingContact, OutsideBooking
    db.query(OutsideBooking).filter(OutsideBooking.event_id.in_(event_ids)).delete(synchronize_session=False)
    db.query(ListingContact).filter(ListingContact.event_id.in_(event_ids)).update(
        {ListingContact.event_id: None}, synchronize_session=False
    )


def _own_event(event_id: str | None, caller_user_id: str, db: Session) -> str | None:
    if event_id is None:
        return None
    event = db.query(Event).filter(Event.event_id == event_id).first()
    if event is None or event.user_id != caller_user_id:
        raise ConversationError(404, "Event not found")
    return event.event_id


def open_enquiry(
    *, vendor_id: str, content: str, caller_user_id: str, service_id: str | None = None,
    db: Session, event_id: str | None = None, reuse_named_thread: bool = True,
) -> dict:
    """Open — or reuse — the thread between this client and this vendor for
    one of the client's events (DECISIONS #61), or with no event yet.

    One thread per vendor and event, not per listing. A client comparing three
    of a vendor's packages is one customer with one question, and three
    near-identical threads would have the vendor answering the same person
    three times. The listing it was asked from rides along on the message as a
    reference card, so the subject is carried without being the thread's
    identity. Two events are two jobs, though: a caterer doing the wedding and
    the birthday keeps the two conversations, and the two contracts, apart.
    """
    if not content.strip():
        raise ConversationError(400, "Message content cannot be empty")

    directory.refuse_directory_vendor_id(vendor_id, db, ConversationError)
    vendor_user = _vendor_user(vendor_id, db)
    if vendor_user.user_id == caller_user_id:
        raise ConversationError(400, "You can't message yourself.")
    _assert_not_blocked(caller_user_id, vendor_user.user_id, db)
    event_id = _own_event(event_id, caller_user_id, db)

    existing = client_thread(
        vendor_id=vendor_id, client_user_id=caller_user_id, event_id=event_id, db=db,
        reuse_named_thread=reuse_named_thread,
    )

    if existing:
        conv = existing
    else:
        _assert_enquiry_allowed(caller_user_id, db)
        conv = _create_thread(
            subject_type=SUBJECT_ENQUIRY,
            client_user_id=caller_user_id,
            other_user_id=vendor_user.user_id,
            vendor_id=vendor_id,
            booking_id=None,
            event_id=event_id,
            db=db,
        )

    meta = None
    if service_id:
        service = db.query(Service).filter(Service.service_id == service_id).first()
        if service and service.vendor_id == vendor_id:
            meta = {"service_id": service.service_id, "service_name": service.name}

    message = send_group_message(
        conversation_id=conv.conversation_id,
        content=content,
        caller_user_id=caller_user_id,
        db=db,
        meta=meta,
    )
    return {"conversation_id": conv.conversation_id, "message": message}


def open_booking_thread(*, booking_id: str, caller_user_id: str, db: Session) -> dict:
    """The private thread for one booking. Either party may open it.

    The plan's group chat has every vendor on it, so it is the wrong room for
    "can you arrive an hour earlier?" — a question about one booking, asked in
    front of five other businesses. Idempotent: opening is how you get to it.

    The booking's own thread if it has one; otherwise the client's question
    thread with this vendor, when they asked before booking, so the booking
    continues that conversation instead of starting a second one beside it
    (docs/DECISIONS.md #39). Only with neither is a booking thread created.
    """
    booking = db.query(Booking).filter(Booking.booking_id == booking_id).first()
    if not booking:
        raise ConversationError(404, "Booking not found")
    vendor_user = _vendor_user(booking.vendor_id, db)

    if caller_user_id not in (booking.user_id, vendor_user.user_id):
        raise ConversationError(403, "You are not a party to this booking")
    if booking.user_id is not None:
        _assert_not_blocked(booking.user_id, vendor_user.user_id, db)

    conv = booking_thread(booking, vendor_user, db)
    return get_conversation(
        conversation_id=conv.conversation_id, caller_user_id=caller_user_id, db=db
    )


def booking_thread(booking: Booking, vendor_user: User, db: Session) -> Conversation:
    """The booking's thread, found or made — see open_booking_thread. A
    booking whose client has only the contract link gets a thread with the
    vendor as its one member; the client writes through the link.

    In order: the booking's own thread; the thread its contract was written
    in, or its lead's; the client's question thread with this vendor for the
    booking's event (DECISIONS #61); and only then a new one."""
    event_id = booking.event_id
    if booking.bundle_id:
        event_id = db.query(Bundle.event_id).filter(Bundle.bundle_id == booking.bundle_id).scalar() or event_id
    conv = db.query(Conversation).filter(
        Conversation.subject_type == SUBJECT_BOOKING,
        Conversation.booking_id == booking.booking_id,
    ).first()
    if not conv:
        source = booking.conversation_id or db.query(Lead.conversation_id).filter(
            Lead.converted_booking_id == booking.booking_id, Lead.conversation_id.isnot(None),
        ).limit(1).scalar()
        if source:
            conv = db.query(Conversation).filter(
                Conversation.conversation_id == source,
                Conversation.vendor_id == booking.vendor_id,
            ).first()
    if not conv and booking.user_id:
        conv = client_thread(
            vendor_id=booking.vendor_id, client_user_id=booking.user_id, event_id=event_id, db=db,
        )
    if not conv:
        conv = _create_thread(
            subject_type=SUBJECT_BOOKING,
            client_user_id=booking.user_id,
            other_user_id=vendor_user.user_id,
            vendor_id=booking.vendor_id,
            booking_id=booking.booking_id,
            bundle_id=booking.bundle_id,
            event_id=event_id,
            db=db,
        )
    elif (
        conv.subject_type == SUBJECT_BOOKING
        and conv.bundle_id is None
        and booking.bundle_id is not None
    ):
        # Self-heal a thread created before bundle_id was tracked here — every
        # open is a chance to backfill it, on top of (not instead of) the
        # one-time migration for threads nobody happens to open again.
        conv.bundle_id = booking.bundle_id
        conv.event_id = conv.event_id or event_id
        db.commit()
        db.refresh(conv)
    return conv


def _booking_ref(booking: Booking) -> dict:
    """Which booking an offer or event line is about. Its thread may be the
    client's question thread, which has no booking of its own, so the
    message carries it — the web apps' offer cards link from this."""
    return {"booking_id": booking.booking_id, "bundle_id": booking.bundle_id}


def request_inquiry(*, conversation_id: str, caller_user_id: str, db: Session) -> dict:
    """The vendor on a thread asks the client for their event details: a card
    in the chat that opens the inquiry form (DECISIONS #54). Until the client
    sends it, there's nothing to build a contract from.

    Only the thread's vendor, only on a thread with a client, and not once the
    client has sent an inquiry. At most once a day, so it can't become a
    nag. The text says what to do and links to the chat, for a client app
    that doesn't draw the card (iOS).
    """
    _assert_is_member(conversation_id, caller_user_id, db)
    conv = db.query(Conversation).filter(Conversation.conversation_id == conversation_id).first()
    if not conv:
        raise ConversationError(404, "Conversation not found")
    vendor = (
        db.query(Vendor).filter(Vendor.vendor_id == conv.vendor_id).first()
        if conv.vendor_id else None
    )
    if vendor is None or vendor.user_id != caller_user_id:
        raise ConversationError(403, "Only the vendor in this chat can ask for an inquiry")
    if not conv.client_user_id:
        raise ConversationError(400, "This chat has no client to ask")
    client = db.query(User).filter(User.user_id == conv.client_user_id).first()
    client_name = ((client.f_name or "").strip() if client else "") or "The client"
    if conversation_id in _with_inquiry([conversation_id], db):
        raise ConversationError(409, f"{client_name} has already sent their event details")
    since = datetime.now(timezone.utc) - INQUIRY_REQUEST_EVERY
    asked = db.query(GroupMessage.message_id).filter(
        GroupMessage.conversation_id == conversation_id,
        GroupMessage.kind == KIND_INQUIRY_REQUEST,
        GroupMessage.created_at >= since,
    ).first()
    if asked:
        raise ConversationError(429, f"You asked {client_name} today. You can ask again tomorrow.")

    vendor_user = db.query(User).filter(User.user_id == vendor.user_id).first()
    vendor_name = vendor_user_display_name(vendor_user, "Your vendor")
    link = f"{CLIENT_WEB_APP_URL.rstrip('/')}/conversation/?id={conversation_id}"
    content = (
        f"{vendor_name} asked for your event details. "
        f"Fill in the inquiry form so they can send you a contract: {link}"
    )
    message = send_group_message(
        conversation_id=conversation_id,
        content=content,
        caller_user_id=caller_user_id,
        db=db,
        kind=KIND_INQUIRY_REQUEST,
        meta={"vendor_id": vendor.vendor_id},
        # Limited above, once a day; the flood count is for typed messages.
        skip_limits=True,
    )
    _email_inquiry_request(client, vendor_name, link)
    return message


def _email_inquiry_request(client: User | None, vendor_name: str, link: str) -> None:
    """The request by email too: a chat message and a push are easy to miss,
    and until the client answers there's no contract to send. Best effort,
    like the contract email: the card is in the chat either way."""
    if not client or not client.email:
        return
    from app.services.email_service import send_email

    name = escape(vendor_name)
    try:
        send_email(
            to=client.email,
            subject=f"{vendor_name} asked for your event details",
            html=(
                f"<p>{name} asked for your event details so they can send you a contract.</p>"
                f'<p><a href="{escape(link)}">Fill in the inquiry form in your messages on Jorna</a>.</p>'
            ),
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Inquiry request email failed for %s: %s", client.user_id, exc)


def post_offer_message(
    *, booking_id: str, sender_user_id: str, content: str, meta: dict, db: Session
) -> None:
    """Write a negotiation event into the booking's thread.

    Best-effort by design: a price offer that saved and then failed to post a
    message would be an offer the other party never heard about, and the offer
    is the part that matters. Called by negotiation_service, which owns the
    money; this owns only the sentence about it.
    """
    try:
        booking = db.query(Booking).filter(Booking.booking_id == booking_id).first()
        if not booking:
            return
        thread = open_booking_thread(
            booking_id=booking_id, caller_user_id=sender_user_id, db=db
        )
        send_group_message(
            conversation_id=thread["conversation_id"],
            content=content,
            caller_user_id=sender_user_id,
            db=db,
            kind="offer",
            meta={**meta, **_booking_ref(booking)},
            skip_limits=True,
        )
    except Exception as exc:
        logger.warning("Couldn't post offer message for booking %s: %s", booking_id, exc)


def _mark_read_up_to_now(conversation_id: str, user_id: str, db: Session) -> None:
    unread = (
        db.query(GroupMessage.message_id)
        .outerjoin(
            GroupMessageRead,
            (GroupMessageRead.message_id == GroupMessage.message_id) & (GroupMessageRead.user_id == user_id),
        )
        .filter(GroupMessage.conversation_id == conversation_id, GroupMessageRead.read_id.is_(None))
        .all()
    )
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    for (message_id,) in unread:
        db.add(GroupMessageRead(message_id=message_id, user_id=user_id, read_at=now))
    db.commit()


def post_contract_message(
    *, booking_id: str, sender_user_id: str, content: str, meta: dict | None, db: Session
) -> str | None:
    """A contract sent in the chat (docs/DECISIONS.md #48): a card in the
    client's thread with the vendor that opens it in the client's app.
    Returns the thread's id, or None if it couldn't be posted.

    Best effort like post_offer_message — the contract is sent and holding
    either way, and the client is emailed to look in their messages."""
    try:
        booking = db.query(Booking).filter(Booking.booking_id == booking_id).first()
        if not booking:
            return None
        thread = open_booking_thread(
            booking_id=booking_id, caller_user_id=sender_user_id, db=db
        )
        send_group_message(
            conversation_id=thread["conversation_id"],
            content=content,
            caller_user_id=sender_user_id,
            db=db,
            kind="contract",
            meta={**(meta or {}), **_booking_ref(booking)},
            skip_limits=True,
        )
        # Sending a contract is answering the thread: what came before it
        # (often the client's inquiry, read from Leads, never from the chat)
        # stops counting as unread for the sender (walkthrough #23).
        _mark_read_up_to_now(thread["conversation_id"], sender_user_id, db)
        return thread["conversation_id"]
    except Exception as exc:
        logger.warning("Couldn't post contract message for booking %s: %s", booking_id, exc)
        return None


def post_system_message(
    *, booking_id: str, sender_user_id: str, content: str, meta: dict | None, db: Session,
    notify: bool = True,
) -> None:
    """Write an event-log line into the booking's thread — a reschedule
    proposed, accepted, declined, withdrawn, or expired.

    Same best-effort shape as post_offer_message and the same reasoning:
    change_request_service owns the reschedule itself, this owns only the
    sentence about it, and that sentence failing to post must never fail
    the reschedule action that triggered it. `sender_user_id` attributes
    the line (whoever's action caused it) but nothing renders it as coming
    from them — the frontend shows kind="system" as an unattributed,
    centered line, not a chat bubble.
    """
    try:
        booking = db.query(Booking).filter(Booking.booking_id == booking_id).first()
        if not booking:
            return
        thread = open_booking_thread(
            booking_id=booking_id, caller_user_id=sender_user_id, db=db
        )
        send_group_message(
            conversation_id=thread["conversation_id"],
            content=content,
            caller_user_id=sender_user_id,
            db=db,
            kind="system",
            meta={**(meta or {}), **_booking_ref(booking)},
            skip_limits=True,
            notify=notify,
        )
    except Exception as exc:
        logger.warning("Couldn't post system message for booking %s: %s", booking_id, exc)


# ── Membership updates ────────────────────────────────────────────────


def add_vendor_to_bundle_conversations(*, bundle_id: str, vendor_user_id: str, db: Session) -> None:
    """Add a vendor to all conversations for a bundle (called when booking is added)."""
    conversations = db.query(Conversation).filter(Conversation.bundle_id == bundle_id).all()
    now = datetime.now(timezone.utc)
    for conv in conversations:
        existing = db.query(ConversationMember).filter(
            ConversationMember.conversation_id == conv.conversation_id,
            ConversationMember.user_id == vendor_user_id,
        ).first()
        if not existing:
            db.add(ConversationMember(
                conversation_id=conv.conversation_id,
                user_id=vendor_user_id,
                joined_at=now,
            ))
    db.commit()

    # Notify the vendor they've been added
    try:
        from app.utils.notifications import send_push_to_user
        bundle = db.query(Bundle).filter(Bundle.bundle_id == bundle_id).first()
        user = db.query(User).filter(User.user_id == vendor_user_id).first()
        if user and bundle:
            send_push_to_user(
                user,
                "You've been added to a group chat",
                f"You're now part of group chats for bundle '{bundle.name}'.",
                {"bundle_id": bundle_id, "type": "added_to_conversation"},
                db=db,
            )
    except Exception as exc:
        logger.warning("Failed to notify vendor of conversation addition: %s", exc)


def remove_vendor_from_bundle_conversations(*, bundle_id: str, vendor_user_id: str, db: Session) -> None:
    """Remove a vendor from bundle conversations (called when booking is removed).
    Only removes if the vendor has no other bookings in the bundle.
    """
    remaining = db.query(Booking).filter(
        Booking.bundle_id == bundle_id,
        Booking.vendor_id.in_(
            db.query(Vendor.vendor_id).filter(Vendor.user_id == vendor_user_id)
        ),
    ).count()

    if remaining == 0:
        conversations = db.query(Conversation).filter(Conversation.bundle_id == bundle_id).all()
        for conv in conversations:
            db.query(ConversationMember).filter(
                ConversationMember.conversation_id == conv.conversation_id,
                ConversationMember.user_id == vendor_user_id,
            ).delete()
        db.commit()


# ── Conversation queries ──────────────────────────────────────────────


def _subject_is_live(conv: Conversation, live_bundles: set[str], live_bookings: set[str]) -> bool:
    """Is the thing this conversation is about still there?

    A chat outliving its subject is an orphan, and orphans should never
    resurface in an inbox. This used to be one line — keep it only if its bundle
    is live — which was right when every conversation had a bundle and became a
    silent delete of everything else the moment they didn't: an enquiry would be
    created, sent, notified, and never appear in anyone's list.
    """
    if conv.subject_type == SUBJECT_BOOKING:
        return conv.booking_id in live_bookings
    if conv.subject_type == SUBJECT_ENQUIRY:
        # Nothing to outlive. An enquiry is about a vendor, and a vendor leaving
        # takes their user with them, which takes the membership row.
        return True
    return conv.bundle_id in live_bundles


def _live_conversations(caller_user_id: str, db: Session) -> list[Conversation]:
    """Every conversation the caller is in whose subject still exists — what
    the inbox lists, and so what the unread badge may count."""
    conv_ids = db.query(ConversationMember.conversation_id).filter(
        ConversationMember.user_id == caller_user_id
    )
    conversations = db.query(Conversation).filter(
        Conversation.conversation_id.in_(conv_ids)
    ).all()

    bundle_ids = {c.bundle_id for c in conversations if c.bundle_id}
    booking_ids = {c.booking_id for c in conversations if c.booking_id}
    live_bundles = {
        bid for (bid,) in db.query(Bundle.bundle_id).filter(
            Bundle.bundle_id.in_(bundle_ids)
        ).all()
    } if bundle_ids else set()
    live_bookings = {
        bid for (bid,) in db.query(Booking.booking_id).filter(
            Booking.booking_id.in_(booking_ids)
        ).all()
    } if booking_ids else set()
    return [c for c in conversations if _subject_is_live(c, live_bundles, live_bookings)]


def _with_inquiry(conversation_ids: list[str], db: Session) -> set[str]:
    """Of these threads, the ones with a lead the client sent through the
    inquiry form. A lead the vendor typed in ("manual", or added from a
    thread) doesn't count: it's the vendor's notes, not the client's answers.
    Any status: a won or lost inquiry still left its details."""
    if not conversation_ids:
        return set()
    rows = db.query(Lead.conversation_id).filter(
        Lead.conversation_id.in_(conversation_ids),
        Lead.source == INQUIRY_FORM_SOURCE,
    ).distinct().all()
    return {cid for (cid,) in rows}


def list_conversations(*, caller_user_id: str, db: Session) -> list[dict]:
    """Return every conversation the caller is in, newest activity first."""
    conversations = _live_conversations(caller_user_id, db)
    unread = _unread_by_conversation([c.conversation_id for c in conversations], caller_user_id, db)
    labels = client_labels(conversations, caller_user_id, db)
    inquired = _with_inquiry([c.conversation_id for c in conversations], db)
    where = _where(conversations, db)

    result = []
    for conv in conversations:
        members_rows = db.query(ConversationMember).filter(
            ConversationMember.conversation_id == conv.conversation_id
        ).all()
        user_ids = [m.user_id for m in members_rows]
        members = db.query(User).filter(User.user_id.in_(user_ids)).all()
        last_msg = (
            db.query(GroupMessage)
            .filter(GroupMessage.conversation_id == conv.conversation_id)
            .order_by(GroupMessage.created_at.desc())
            .first()
        )
        result.append(_conversation_dict(
            conv, members, last_msg,
            caller_user_id=caller_user_id,
            unread_count=unread.get(conv.conversation_id, 0),
            db=db,
            label=labels.get(conv.conversation_id),
            has_inquiry=conv.conversation_id in inquired,
            where=where.get(conv.conversation_id),
        ))

    # Ordered by what happened last, not by when the chat was made. Created-at
    # order puts a plan you opened in January above the vendor who answered you
    # this morning, and an inbox sorted by anything other than activity is one
    # people scroll rather than read.
    result.sort(
        key=lambda c: (c["last_message"] or {}).get("created_at") or c["created_at"],
        reverse=True,
    )
    return result


def get_conversation(*, conversation_id: str, caller_user_id: str, db: Session) -> dict:
    _assert_is_member(conversation_id, caller_user_id, db)
    conv = db.query(Conversation).filter(Conversation.conversation_id == conversation_id).first()
    if not conv:
        raise ConversationError(404, "Conversation not found")
    members_rows = db.query(ConversationMember).filter(
        ConversationMember.conversation_id == conversation_id
    ).all()
    user_ids = [m.user_id for m in members_rows]
    members = db.query(User).filter(User.user_id.in_(user_ids)).all()
    last_msg = (
        db.query(GroupMessage)
        .filter(GroupMessage.conversation_id == conversation_id)
        .order_by(GroupMessage.created_at.desc())
        .first()
    )
    unread = _unread_by_conversation([conversation_id], caller_user_id, db)
    return _conversation_dict(
        conv, members, last_msg,
        caller_user_id=caller_user_id,
        unread_count=unread.get(conversation_id, 0),
        db=db,
        label=client_labels([conv], caller_user_id, db).get(conversation_id),
        has_inquiry=conversation_id in _with_inquiry([conversation_id], db),
        where=_where([conv], db).get(conversation_id),
    )


# ── Messaging ─────────────────────────────────────────────────────────


def _assert_not_flooding(caller_user_id: str, db: Session) -> None:
    """Per-user flood control, across every thread they're in.

    slowapi's default is per IP, which a phone on a shared network shares with
    strangers and a script on one connection sits comfortably inside. Counted
    from the messages themselves so it holds across replicas, which an
    in-process counter would not.
    """
    since = datetime.now(timezone.utc) - timedelta(minutes=1)
    recent = db.query(GroupMessage).filter(
        GroupMessage.sender_id == caller_user_id,
        GroupMessage.created_at >= since,
    ).count()
    if recent >= MAX_MESSAGES_PER_MINUTE:
        raise ConversationError(429, "You're sending messages too quickly. Wait a moment.")


def _assert_direct_not_blocked(conversation_id: str, caller_user_id: str, db: Session) -> None:
    """A block ends a two-person thread that already exists, not just new ones.

    Checking only when a thread is opened left the one that mattered most
    untouched: the person you blocked already has a thread with you, and
    sending into it never opened anything. Plan chats are not covered: a block
    between two people on a plan can't silence it for everyone else on it.
    """
    conv = db.query(Conversation).filter(Conversation.conversation_id == conversation_id).first()
    if not conv or conv.type != "direct":
        return
    others = db.query(ConversationMember.user_id).filter(
        ConversationMember.conversation_id == conversation_id,
        ConversationMember.user_id != caller_user_id,
    ).all()
    for (other_user_id,) in others:
        _assert_not_blocked(caller_user_id, other_user_id, db)


def send_group_message(
    *, conversation_id: str, content: str, caller_user_id: str, db: Session,
    kind: str = "text", meta: dict | None = None, skip_limits: bool = False,
    notify: bool = True,
) -> dict:
    """Send a message to a conversation.

    `kind` is what the message *is* — text, an offer, a system notice. `content`
    is a human sentence whatever the kind, so a client that doesn't know one
    still renders something true; the kind only decides whether a card is drawn
    around it.

    `skip_limits` is for messages the server writes on someone's behalf — an
    offer posted by negotiation_service is the user's action, but it is rate
    limited where that action is taken, and counting it twice would let a
    haggle exhaust a client's own allowance.
    """
    if not content.strip():
        raise ConversationError(400, "Message content cannot be empty")
    _assert_is_member(conversation_id, caller_user_id, db)
    _assert_direct_not_blocked(conversation_id, caller_user_id, db)
    if not skip_limits:
        _assert_not_flooding(caller_user_id, db)

    msg = GroupMessage(
        conversation_id=conversation_id,
        sender_id=caller_user_id,
        content=content.strip(),
        created_at=datetime.now(timezone.utc),
        kind=kind,
        meta=meta,
    )
    db.add(msg)
    db.commit()
    db.refresh(msg)

    # Mark as read for the sender immediately
    db.add(GroupMessageRead(
        message_id=msg.message_id,
        user_id=caller_user_id,
        read_at=msg.created_at,
    ))
    db.commit()

    # Push notify all other members
    members = db.query(ConversationMember).filter(
        ConversationMember.conversation_id == conversation_id,
        ConversationMember.user_id != caller_user_id,
    ).all()
    sender = db.query(User).filter(User.user_id == caller_user_id).first()
    sender_name = vendor_user_display_name(sender, "Someone")

    if notify:
        try:
            from app.utils.notifications import send_push_to_user
            for member in members:
                user = db.query(User).filter(User.user_id == member.user_id).first()
                if user:
                    send_push_to_user(
                        user,
                        f"New message from {sender_name}",
                        content.strip()[:100],
                        {"conversation_id": conversation_id, "type": "group_message"},
                        db=db,
                    )
        except Exception as exc:
            logger.warning("Group message notification failed: %s", exc)

    # A client who only has the contract link isn't a member, so no push
    # reaches them: they're emailed instead (DECISIONS #41).
    # Text only: offers and system lines about the contract already reach
    # them by the contract's own emails.
    try:
        from app.services.guest_message_service import email_link_client
        if kind == "text":
            email_link_client(conversation_id, db)
    except Exception as exc:
        logger.warning("Link client reply email failed: %s", exc)

    read_by = [caller_user_id]
    return _message_dict(msg, sender, read_by, sender_name=sender_name if sender else None)


def get_group_messages(
    *, conversation_id: str, caller_user_id: str, limit: int = 50, offset: int = 0, db: Session
) -> dict:
    """Return a page of messages, newest-window first, in chronological order.

    offset=0 returns the most RECENT `limit` messages; higher offsets page further
    back into history. Within the page they're ordered oldest→newest for display.
    (The old ascending+offset paging returned only the OLDEST `limit` messages, so
    once a conversation passed `limit` the newer ones never loaded.) Marks the
    returned messages as read.
    """
    _assert_is_member(conversation_id, caller_user_id, db)

    base = db.query(GroupMessage).filter(
        GroupMessage.conversation_id == conversation_id
    )
    total = base.count()
    messages = (
        base.order_by(GroupMessage.created_at.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    messages.reverse()  # oldest → newest for display

    # Mark all fetched messages as read for this user
    now = datetime.now(timezone.utc)
    if offset == 0:
        # Opening the thread is reading it, so a "mark as unread" ends here.
        # Paging back through history (offset > 0) isn't.
        db.query(ConversationMember).filter(
            ConversationMember.conversation_id == conversation_id,
            ConversationMember.user_id == caller_user_id,
            ConversationMember.marked_unread_at.isnot(None),
        ).update({ConversationMember.marked_unread_at: None}, synchronize_session=False)
        db.commit()
    msg_ids = [m.message_id for m in messages]
    already_read = {
        r.message_id for r in db.query(GroupMessageRead).filter(
            GroupMessageRead.message_id.in_(msg_ids),
            GroupMessageRead.user_id == caller_user_id,
        ).all()
    }
    for msg in messages:
        if msg.message_id not in already_read:
            db.add(GroupMessageRead(
                message_id=msg.message_id,
                user_id=caller_user_id,
                read_at=now,
            ))
    if msg_ids:
        db.commit()

    # Fetch sender info and read receipts
    sender_ids = {m.sender_id for m in messages if m.sender_id}
    link_client = None
    if any(m.sender_id is None for m in messages):
        from app.services.guest_message_service import thread_client_label
        link_client = thread_client_label(conversation_id, db)
    senders = {u.user_id: u for u in db.query(User).filter(User.user_id.in_(sender_ids)).all()}
    vendors = {v.user_id: v for v in db.query(Vendor).filter(Vendor.user_id.in_(sender_ids)).all()}
    names = {uid: vendor_display_name(vendors.get(uid), sender, "Someone") for uid, sender in senders.items()}
    read_receipts = db.query(GroupMessageRead).filter(
        GroupMessageRead.message_id.in_(msg_ids)
    ).all()
    reads_by_message: dict[str, list[str]] = {}
    for r in read_receipts:
        reads_by_message.setdefault(r.message_id, []).append(r.user_id)

    return {
        "items": [
            _message_dict(
                m, senders.get(m.sender_id), reads_by_message.get(m.message_id, []), link_client,
                sender_name=names.get(m.sender_id),
            )
            for m in messages
        ],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


def get_unread_count(
    *, caller_user_id: str, db: Session, include_plan_chats: bool = True
) -> dict:
    """Return total unread messages across the caller's inbox.

    The same conversations list_conversations shows and the same per-row
    counts, summed — so the badge never counts a thread whose bundle or
    booking is gone, which the inbox hides.

    `include_plan_chats=False` leaves out plan group chats, for an inbox that
    doesn't list them (the vendor app's Messages): a badge must not count
    messages its reader has nowhere to open.
    """
    conv_ids = [
        c.conversation_id for c in _live_conversations(caller_user_id, db)
        if include_plan_chats or c.subject_type != SUBJECT_BUNDLE
    ]
    unread = _unread_by_conversation(conv_ids, caller_user_id, db)
    return {"unread_count": sum(unread.values())}


def mark_unread(*, conversation_id: str, caller_user_id: str, db: Session) -> dict:
    """Flag a thread as unread for the caller only, until they next open it."""
    member = db.query(ConversationMember).filter(
        ConversationMember.conversation_id == conversation_id,
        ConversationMember.user_id == caller_user_id,
    ).first()
    if not member:
        raise ConversationError(404, "Conversation not found")
    member.marked_unread_at = datetime.now(timezone.utc).replace(tzinfo=None)
    db.commit()
    return get_conversation(conversation_id=conversation_id, caller_user_id=caller_user_id, db=db)
