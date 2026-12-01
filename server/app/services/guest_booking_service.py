"""The client-facing, no-login side of a guest/contract booking — see
docs/DECISIONS.md #13. Every function here is reached by a public,
unauthenticated endpoint; the `contract_token` is the entire security
boundary (same trust model as the existing RSVP system's `Guest.token`).
Nothing here accepts a `caller_user_id` — there isn't one.

The vendor-authenticated side (create/edit a contract, confirm receiving a
payment) lives in contract_service.py / stripe_service.py instead.
"""
import logging
import re
from datetime import date, datetime, time, timezone

from sqlalchemy.orm import Session

from app import config
from app.db.models import Booking, Service, User, Vendor
from app.models.schemas import BookingStatus, PaymentStatus, RejectionReason
from app.services import contract_document as doc
from app.services import esign_consent, signing_evidence
from app.services.booking_service import vendor_has_conflicting_booking
from app.services.contract_service import contract_state
from app.services.email_service import pdf_attachment, send_email
from app.utils.notifications import notify_vendor_contract_event
from app.utils.timeutil import utc_iso
from app.services.names import vendor_display_name

logger = logging.getLogger(__name__)

# Same loose shape as a lead's email (contract_service._check_lead): catches
# a typo before the vendor and the signing code rely on it.
_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class GuestBookingError(Exception):
    """Raised when a guest-booking operation fails."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _by_token(contract_token: str, db: Session) -> Booking:
    booking = db.query(Booking).filter(Booking.contract_token == contract_token).first()
    if not booking or booking.contract_status is None:
        # Only a booking that has become a contract answers to a token. That
        # includes a signed-in client's accepted request (DECISIONS #17):
        # they sign on this same no-login link, by the user's choice — the
        # token is as much the credential for them as for a guest. An
        # account booking that never became a contract has no token and
        # stays unreachable here.
        raise GuestBookingError(404, "Booking not found")
    if booking.contract_status == "draft":
        # The vendor hasn't sent it yet — as far as the link goes, it
        # doesn't exist.
        raise GuestBookingError(404, "Booking not found")
    if not booking.guest_email and booking.user_id is not None:
        # An account holder's contract goes to their account's email. A
        # contract saved with the email blanked (the vendor's editor could)
        # otherwise asked a signed-in client to "add your email" before they
        # could send changes or sign.
        account = db.query(User).filter(User.user_id == booking.user_id).first()
        if account is not None and account.email:
            booking.guest_email = account.email
    return booking


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _pretty_date(iso: str | None) -> str:
    """"Saturday, November 13, 2027" — the receipt and vendor notices used to
    print the raw ISO string."""
    try:
        d = date.fromisoformat(iso or "")
    except ValueError:
        return iso or "TBD"
    return f"{d.strftime('%A, %B')} {d.day}, {d.year}"


def _pretty_time(raw: str | None) -> str:
    """"19:00" → "7:00 PM"."""
    try:
        t = time.fromisoformat((raw or "")[:5])
    except ValueError:
        return raw or ""
    return f"{t.hour % 12 or 12}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'}"


def _require_live(booking: Booking) -> None:
    """A voided contract's link still opens (so the client sees *why* it
    stopped working), but nothing on it can be acted on any more."""
    if booking.contract_status == "declined":
        raise GuestBookingError(410, "You declined this booking offer")
    if booking.status == BookingStatus.REJECTED.value:
        raise GuestBookingError(410, "This booking offer was withdrawn by the vendor")


def _require_open_offer(booking: Booking) -> None:
    """Signing needs the offer to still be on the table: an expired hold
    means the vendor's date may have gone to someone else. The vendor can
    resend it (contract_service.send_contract) if it's still free."""
    if contract_state(booking) == "expired":
        raise GuestBookingError(
            410, "This offer has expired — ask your vendor to resend it if the date is still open",
        )


def _tell_vendor(booking: Booking, title: str, body: str, event: str, db: Session) -> None:
    vendor = db.query(Vendor).filter(Vendor.vendor_id == booking.vendor_id).first()
    vendor_user = db.query(User).filter(User.user_id == vendor.user_id).first() if vendor else None
    notify_vendor_contract_event(
        vendor_user=vendor_user, title=title, body=body,
        booking_id=booking.booking_id, event=event, db=db,
    )


def _client_label(booking: Booking) -> str:
    return booking.guest_name or booking.signer_name or "Your client"


def _guest_dict(booking: Booking, service: Service | None, vendor: Vendor | None, vendor_user: User | None) -> dict:
    from sqlalchemy.orm import object_session
    from app.services.field_negotiation_service import summary as negotiation_summary

    db = object_session(booking)
    return {
        "booking_id": booking.booking_id,
        "vendor_display_name": vendor_display_name(vendor, vendor_user),
        "vendor_venmo_handle": vendor.venmo_handle if vendor else None,
        "vendor_zelle_contact": vendor.zelle_contact if vendor else None,
        "service_name": service.name if service else None,
        "date_iso": booking.date_iso,
        "date_end": booking.date_end,
        "time_start": booking.time_start,
        "time_end": booking.time_end,
        "location": booking.location,
        "guest_count": booking.guest_count,
        "amount_cents": booking.amount_cents,
        "line_items": booking.line_items,
        "subtotal_cents": sum(i["total_cents"] for i in booking.line_items) if booking.line_items else booking.amount_cents,
        "discount_cents": booking.discount_cents,
        "payment_schedule": doc.schedule_view(booking),
        "payment_method": booking.payment_method,
        "terms_clauses": booking.terms_clauses,
        "document_title": booking.document_title,
        "document_layout": booking.document_layout,
        # Sent back with the signature: a signature is for the version the
        # client read, and sign_contract refuses a stale one.
        "revision": booking.revision,
        "signed_snapshot_sha256": booking.signed_snapshot_sha256,
        "deposit_percent": booking.deposit_percent,
        "deposit_amount_cents": booking.deposit_amount_cents,
        "cancellation_window_hours": booking.cancellation_window_hours,
        "overtime_rate_cents": booking.overtime_rate_cents,
        "addon_rate_cents": booking.addon_rate_cents,
        "contract_terms": booking.contract_terms,
        "guest_name": booking.guest_name,
        "guest_email": booking.guest_email,
        "guest_phone": booking.guest_phone,
        "signer_name": booking.signer_name,
        # Booked once both have signed (DECISIONS #34): signed_at is the
        # vendor's countersignature; client_signed_at, the client's own.
        "signed_at": utc_iso(booking.signed_at),
        "client_signed_at": utc_iso(booking.client_signed_at),
        "vendor_signer_name": booking.vendor_signer_name,
        "vendor_signed_at": utc_iso(booking.vendor_signed_at),
        "status": booking.status,
        # Why a dead contract ended, so the link can say so: the vendor
        # declining to sign after the client did (DECISIONS #34) carries the
        # reason they gave the client.
        "rejected_reason": booking.rejected_reason,
        "vendor_decline_note": booking.vendor_decline_note,
        "contract_status": contract_state(booking),
        "hold_expires_at": utc_iso(booking.hold_expires_at),
        "payment_status": booking.payment_status,
        "deposit_marked_paid_at": utc_iso(booking.deposit_marked_paid_at),
        "deposit_confirmed_received_at": utc_iso(booking.deposit_confirmed_received_at),
        # The latest change proposal's status (docs/DECISIONS.md #23): open,
        # accepted, declined, revised… Null on a contract with none, or once
        # signed. GET …/proposals has the detail.
        "proposal_status": _proposal_status(booking),
        "negotiation": negotiation_summary(booking, db) if db is not None and booking.client_signed_at is None else None,
        # Why Sign is held back, if it is: see sign_blockers.
        "sign_blockers": _sign_blockers(booking) if booking.client_signed_at is None else [],
        # What the signing page asks for before it signs (DECISIONS #27):
        # the consent words to show, and whether a code is required.
        "esign_consent": esign_consent.view(),
        "signing_code_required": config.SIGNING_REQUIRE_CODE,
    }


def sign_blockers(booking: Booking, db: Session) -> list[str]:
    """Why the client can't sign yet, as codes the app words itself
    (2026-11-16): "location" and "price" while the vendor hasn't filled them
    in — a draft may be sent with the place still "TBD" or no price — and
    "waiting_on_vendor" while the client's own changes are unanswered, on
    either negotiation flow. Empty when nothing stands in the way."""
    from app.services.field_negotiation_service import waits_on_vendor
    from app.services.proposal_service import latest_status

    out: list[str] = []
    location = (booking.location or "").strip()
    if not location or location.upper() == "TBD":
        out.append("location")
    if not booking.amount_cents or booking.amount_cents <= 0:
        out.append("price")
    if waits_on_vendor(booking, db) or latest_status(db, booking) == "open":
        out.append("waiting_on_vendor")
    return out


def _sign_blockers(booking: Booking) -> list[str]:
    from sqlalchemy.orm import object_session

    db = object_session(booking)
    return sign_blockers(booking, db) if db is not None else []


def _proposal_status(booking: Booking) -> str | None:
    from sqlalchemy.orm import object_session

    from app.services.proposal_service import latest_status

    db = object_session(booking)
    return latest_status(db, booking) if db is not None else None


def get_guest_booking(*, contract_token: str, db: Session, preview: bool = False, client: dict | None = None) -> dict:
    """The client opening their link. The first open marks the contract
    viewed; preview=True is the vendor's own "View as client", which
    mustn't count as the client having seen it. It's only a hint anyone
    could send — the worst a forged one does is leave "viewed" unset.
    `client` is request_meta.client_meta: where the first open came from."""
    booking = _by_token(contract_token, db)
    if not preview and booking.viewed_at is None and booking.contract_status == "sent":
        booking.contract_status = "viewed"
        booking.viewed_at = _now()
        doc.record(db, booking, "viewed", "client", client)
        db.commit()
        db.refresh(booking)
    service = db.query(Service).filter(Service.service_id == booking.service_id).first()
    vendor = db.query(Vendor).filter(Vendor.vendor_id == booking.vendor_id).first()
    vendor_user = db.query(User).filter(User.user_id == vendor.user_id).first() if vendor else None
    return _guest_dict(booking, service, vendor, vendor_user)


def guest_contract_pdf(*, contract_token: str, db: Session) -> tuple[bytes, str]:
    """The client's copy, by their link. Doesn't count as opening it."""
    from app.services import pdf_service

    return pdf_service.contract_pdf(_by_token(contract_token, db), db)


def fill_details(
    *,
    contract_token: str,
    guest_name: str | None,
    guest_email: str | None,
    guest_phone: str | None,
    location: str | None,
    guest_count: int | None,
    db: Session,
) -> dict:
    """The client's own contact + venue info. Refused once signed — the
    agreement is what was signed, not whatever gets typed in afterward.

    Venue and guest count are terms of the contract: the client can fill
    in one the vendor left blank, but changing a set one goes through
    negotiation, where the vendor answers it. The page resends both
    unchanged, so the same value is fine. A change to the client's own
    name, email or phone is put on the timeline: the signature is checked
    against that name (signing_evidence.name_check).

    The email is the link's first step (DECISIONS #29). The client may
    give a different one than the vendor typed: the timeline names the new
    address, and the old one is told, since the link alone lets anyone
    change it and the signing code then goes to the new inbox."""
    booking = _by_token(contract_token, db)
    _require_live(booking)
    if booking.client_signed_at is not None:
        raise GuestBookingError(400, "This booking has already been signed and can no longer be edited")
    if guest_email is not None and guest_email.strip() and not _EMAIL.match(guest_email.strip()):
        raise GuestBookingError(422, "That email doesn't look right — check it and try again")

    if location is not None:
        new_location = location.strip() or "TBD"
        if booking.location not in (None, "", "TBD") and new_location != booking.location:
            raise GuestBookingError(
                409, f"The venue is part of the contract — ask {_vendor_name(booking, db)} for a change instead",
            )
        booking.location = new_location
    if guest_count is not None:
        if booking.guest_count is not None and guest_count != booking.guest_count:
            raise GuestBookingError(
                409, f"The guest count is part of the contract — ask {_vendor_name(booking, db)} for a change instead",
            )
        booking.guest_count = guest_count

    changed = []
    old_email = booking.guest_email
    for field, value in (("name", guest_name), ("email", guest_email), ("phone", guest_phone)):
        if value is None:
            continue
        attr = f"guest_{field}"
        before, after = getattr(booking, attr), value.strip() or None
        if before and after != before:
            changed.append(field)
        setattr(booking, attr, after)
    if changed:
        detail: dict = {"fields": changed}
        if "email" in changed:
            detail["email_to"] = booking.guest_email
        doc.record(db, booking, "details_updated", "client", detail)

    db.commit()
    db.refresh(booking)
    if "email" in changed and old_email and booking.guest_email:
        _tell_old_email(old_email, booking, db)
    service = db.query(Service).filter(Service.service_id == booking.service_id).first()
    vendor = db.query(Vendor).filter(Vendor.vendor_id == booking.vendor_id).first()
    vendor_user = db.query(User).filter(User.user_id == vendor.user_id).first() if vendor else None
    return _guest_dict(booking, service, vendor, vendor_user)


def _tell_old_email(old_email: str, booking: Booking, db: Session) -> None:
    """A heads-up to the address the contract used to go to. Best-effort,
    like every email here: a failed send doesn't undo the change."""
    vendor_name = _vendor_name(booking, db)
    new = signing_evidence.mask_email(booking.guest_email)
    html = f"""
    <p>The email on your contract with {vendor_name} for {_pretty_date(booking.date_iso)} was changed to {new}.
    Replies, the signing code and the signed copy will go there from now on.</p>
    <p>If you changed it, there's nothing to do. If you didn't, contact {vendor_name} — someone with your
    contract link may have changed it.</p>
    """
    send_email(to=old_email, subject=f"The email on your contract with {vendor_name} was changed", html=html)


def send_signing_code(*, contract_token: str, db: Session) -> dict:
    """Email the client the code they sign with (DECISIONS #27)."""
    booking = _by_token(contract_token, db)
    _require_live(booking)
    if booking.client_signed_at is not None:
        raise GuestBookingError(400, "This booking has already been signed")
    _require_open_offer(booking)
    try:
        return signing_evidence.send_code(
            db, booking, email=booking.guest_email, vendor_name=_vendor_name(booking, db), what="your contract",
        )
    except signing_evidence.SigningError as e:
        raise GuestBookingError(e.status_code, e.detail)


def _vendor_name(booking: Booking, db: Session) -> str:
    vendor = db.query(Vendor).filter(Vendor.vendor_id == booking.vendor_id).first()
    vendor_user = db.query(User).filter(User.user_id == vendor.user_id).first() if vendor else None
    return vendor_display_name(vendor, vendor_user, "your vendor")


def sign_contract(
    *, contract_token: str, signer_name: str, db: Session, revision: int | None = None, as_is: bool = False,
    code: str | None = None, consent: bool = False, consent_version: str | None = None, client: dict | None = None,
) -> dict:
    """The client's e-signature: a typed full legal name, plus the evidence
    signing_evidence.collect gathers — the e-records consent they ticked,
    the code we emailed them, and where they signed from (DECISIONS #27).
    The token is still the only credential to open the contract (#13).
    Requires an email on file: it's where the code goes, and where both
    sides' signed copies are sent.

    The client signs first: the contract is then frozen and waits for the
    vendor's countersignature (countersign_service), which is what books
    it and sends both sides the signed PDF (DECISIONS #34)."""
    booking = _by_token(contract_token, db)
    _require_live(booking)
    if booking.signed_at is not None:
        raise GuestBookingError(400, "This booking has already been signed")
    if booking.client_signed_at is not None:
        raise GuestBookingError(400, "You've already signed this — it's waiting for your vendor's signature")
    if not signer_name or not signer_name.strip():
        raise GuestBookingError(400, "Type your full legal name to sign")
    if not booking.guest_email:
        raise GuestBookingError(400, "Add your email first so we can send you a copy of this agreement")
    _require_open_offer(booking)
    blockers = sign_blockers(booking, db)
    if "waiting_on_vendor" in blockers:
        raise GuestBookingError(409, "Your changes are with your vendor — you can sign once they answer")
    if "price" in blockers:
        raise GuestBookingError(409, "Your vendor still needs to add the price before you can sign")
    # A blank venue is the client's to fill in (fill_details), so this one
    # asks them rather than sending them back to the vendor.
    if "location" in blockers:
        raise GuestBookingError(409, "Add where the event is before you sign")
    # Older clients don't send a revision; the builder-era page always does.
    if revision is not None and booking.revision is not None and revision != booking.revision:
        raise GuestBookingError(
            409, "Your vendor updated this contract after you opened it — review the latest version and sign again",
        )
    # The hold should have kept the date clear, but a contract from before
    # holds existed, or one resent after lapsing, might not have been.
    # Signing is the hard block, so it's the last place to catch it.
    if vendor_has_conflicting_booking(
        vendor_id=booking.vendor_id, date_iso=booking.date_iso, date_end=booking.date_end,
        time_start=booking.time_start, time_end=booking.time_end,
        exclude_booking_id=booking.booking_id, db=db,
    ):
        raise GuestBookingError(409, "Your vendor is no longer free on this date — contact them directly")

    from app.services.field_negotiation_service import before_signing
    from app.services.proposal_service import close_open

    # Last check before anything changes, so a refusal elsewhere doesn't
    # spend the code — and a wrong code commits nothing but its count.
    try:
        evidence = signing_evidence.collect(
            db, booking, email=booking.guest_email, client=client,
            code=code, consent=consent, consent_version=consent_version,
            signer_name=signer_name, on_contract=booking.guest_name,
        )
    except signing_evidence.SigningError as e:
        raise GuestBookingError(e.status_code, e.detail)

    # Field-by-field negotiation (DECISIONS #26): nothing may be waiting,
    # unless the client signs the contract as it is.
    before_signing(booking, as_is=as_is, db=db)
    booking.signer_name = signer_name.strip()
    booking.client_signed_at = datetime.now(timezone.utc)
    booking.contract_status = "awaiting_vendor"
    # Signing takes the version on the table; a proposal still open was
    # asking for a different one (docs/DECISIONS.md #23).
    close_open(db, booking, "withdrawn", "client")
    doc.freeze(booking, evidence)
    doc.record(db, booking, "signed", "client", {
        "signer_name": booking.signer_name, "revision": booking.revision,
        "sha256": booking.signed_snapshot_sha256, "ip": evidence["ip"],
        "email_verified": evidence["email_verified_at"] is not None,
        **({"name_on_contract": evidence["name_on_contract"]} if evidence["name_matches"] is False else {}),
    })
    db.commit()
    db.refresh(booking)

    service = db.query(Service).filter(Service.service_id == booking.service_id).first()
    vendor = db.query(Vendor).filter(Vendor.vendor_id == booking.vendor_id).first()
    vendor_user = db.query(User).filter(User.user_id == vendor.user_id).first() if vendor else None
    vendor_name = vendor_display_name(vendor, vendor_user, "your vendor")

    # No PDF yet: the signed copy goes to both once the vendor has signed.
    send_email(
        to=booking.guest_email,
        subject=f"You signed — waiting for {vendor_name}",
        html=(
            f"<p>You signed your contract with {vendor_name} for "
            f"{service.name if service else 'their services'} on {_pretty_date(booking.date_iso)}.</p>"
            f"<p>{vendor_name} signs next. Your date is held for you in the meantime, and we'll email "
            "you the signed copy, with both signatures, as soon as they do.</p>"
        ),
    )
    notify_vendor_contract_event(
        vendor_user=vendor_user,
        title=f"{booking.signer_name} signed — add your signature",
        body=(
            f"{service.name if service else 'Your contract'} on {_pretty_date(booking.date_iso)}. "
            "It's booked once you sign too."
        ),
        booking_id=booking.booking_id, event="contract_client_signed", db=db,
    )

    return _guest_dict(booking, service, vendor, vendor_user)


def decline_contract(*, contract_token: str, reason: str | None, db: Session) -> dict:
    """The client turns the offer down, which frees the vendor's date now
    rather than when the hold runs out. Recorded like any other dead
    booking (REJECTED), with CLIENT_DECLINED saying who ended it."""
    booking = _by_token(contract_token, db)
    _require_live(booking)
    if booking.client_signed_at is not None:
        raise GuestBookingError(400, "This booking has already been signed")

    booking.status = BookingStatus.REJECTED.value
    booking.rejected_reason = RejectionReason.CLIENT_DECLINED.value
    booking.contract_status = "declined"
    booking.declined_at = _now()
    booking.decline_reason = (reason or "").strip()[:500] or None
    doc.record(db, booking, "declined", "client", {"reason": booking.decline_reason})
    from app.services.proposal_service import close_open

    close_open(db, booking, "withdrawn", "client")
    db.commit()
    db.refresh(booking)

    service = db.query(Service).filter(Service.service_id == booking.service_id).first()
    vendor = db.query(Vendor).filter(Vendor.vendor_id == booking.vendor_id).first()
    vendor_user = db.query(User).filter(User.user_id == vendor.user_id).first() if vendor else None
    _tell_vendor(
        booking,
        f"{_client_label(booking)} declined your contract",
        f"{service.name if service else 'Your contract'} on {_pretty_date(booking.date_iso)}. "
        "The date is open again."
        + (f' They said: "{booking.decline_reason}"' if booking.decline_reason else ""),
        "contract_declined", db,
    )
    return _guest_dict(booking, service, vendor, vendor_user)


def _send_signed_copies(
    booking: Booking, service: Service | None, vendor: Vendor | None, vendor_user: User | None,
    vendor_name: str, db: Session,
) -> None:
    """Both sides get the signed PDF, certificate included (DECISIONS #27),
    once both have signed — sent from the vendor's countersignature (#34).
    Best-effort — a failed send must not fail the signature itself, which
    is already committed by the time this runs. Each send that went out is
    on the timeline with its delivery id."""
    from app.services import pdf_service

    try:
        attachment = [pdf_attachment(pdf_service.contract_pdf(booking, db))]
    except Exception:
        logger.exception("Couldn't draw the signed PDF for %s", booking.booking_id)
        attachment = None
    sent = _send_signed_receipt(booking, service, vendor, vendor_name, attachment)
    if sent.get("success"):
        doc.record(db, booking, "copy_sent", "system", {"to": "client", "email_id": sent.get("id")})
    vendor_email = getattr(vendor_user, "email", None)
    if vendor_email:
        client = booking.signer_name or "Your client"
        sent = send_email(
            to=vendor_email,
            subject=f"Signed: {client}, {_pretty_date(booking.date_iso)}",
            html=(
                f"<p>You and {client} have both signed the contract for "
                f"{service.name if service else 'your services'} on {_pretty_date(booking.date_iso)}. "
                "It's booked.</p>"
                "<p>The signed copy is attached, with its signing certificate. Keep it with your records.</p>"
            ),
            attachments=attachment,
        )
        if sent.get("success"):
            doc.record(db, booking, "copy_sent", "system", {"to": "vendor", "email_id": sent.get("id")})
    db.commit()


def _send_signed_receipt(
    booking: Booking, service: Service | None, vendor: Vendor | None, vendor_name: str,
    attachments: list[dict] | None = None,
) -> dict:
    """The client's confirmation, with the signed PDF attached."""
    if booking.payment_schedule:
        payment_line = "<br>".join(
            f"{i['label']}: ${i['amount_cents'] / 100:,.2f}"
            + (f" — due {_pretty_date(i['due_on'])}" if i.get("due_on") else " — due now")
            for i in doc.schedule_view(booking)
        )
    elif booking.deposit_percent is not None:
        payment_line = f"A {booking.deposit_percent}% deposit (${(booking.deposit_amount_cents or 0) / 100:,.2f}) is due"
    else:
        payment_line = f"${(booking.amount_cents or 0) / 100:,.2f} is due"
    pay_to = []
    if vendor and vendor.venmo_handle:
        pay_to.append(f"Venmo: {vendor.venmo_handle}")
    if vendor and vendor.zelle_contact:
        pay_to.append(f"Zelle: {vendor.zelle_contact}")
    pay_to_line = " · ".join(pay_to) if pay_to else "the contact info your vendor gave you"

    html = f"""
    <p>Your booking with {vendor_name} is confirmed.</p>
    <p><strong>{service.name if service else 'Service'}</strong><br>
    {_pretty_date(booking.date_iso)}, {_pretty_time(booking.time_start)}–{_pretty_time(booking.time_end)}<br>
    {booking.location}</p>
    <p>Total: ${(booking.amount_cents or 0) / 100:,.2f}<br>
    {payment_line}</p>
    <p>You'll pay {vendor_name} directly — Jorna doesn't handle the money.
    {pay_to_line}</p>
    <p>Signed by {booking.signer_name} on {(booking.client_signed_at or booking.signed_at).strftime('%B %d, %Y')}
    and by {booking.vendor_signer_name or vendor_name} on {booking.signed_at.strftime('%B %d, %Y')}.
    {"Your signed copy is attached." if attachments else ""}</p>
    """
    return send_email(
        to=booking.guest_email,
        subject=f"Your booking with {vendor_name} is confirmed",
        html=html,
        attachments=attachments,
    )


_VIA_LABEL = {"venmo": "Venmo", "zelle": "Zelle"}


def _mark_scheduled(booking: Booking, ids: list[str], db: Session, paid_via: str | None = None) -> list[dict]:
    """Mark scheduled payments sent and tell the vendor, one notice for the
    lot. Returns the payments that changed."""
    changed = doc.mark_paid(booking, ids, paid_via)
    if not changed:
        return changed
    for i in changed:
        doc.record(db, booking, "payment_marked", "client", {
            "installment_id": i["id"], "label": i["label"], "amount_cents": i["amount_cents"],
            **({"paid_via": paid_via} if paid_via else {}),
        })
    db.commit()
    db.refresh(booking)
    labels = ", ".join(i["label"] for i in changed)
    amount = sum(i["amount_cents"] for i in changed)
    by = f" by {_VIA_LABEL[paid_via]}" if paid_via in _VIA_LABEL else ""
    _tell_vendor(
        booking,
        f"{_client_label(booking)} says they've sent {labels}{by}",
        f"${amount / 100:,.2f} for {_pretty_date(booking.date_iso)}. "
        "Confirm it arrived on the contract's page.",
        "contract_payment_marked", db,
    )
    return changed


def _require_signed(booking: Booking) -> None:
    _require_live(booking)
    if booking.signed_at is None:
        if booking.client_signed_at is not None:
            raise GuestBookingError(400, "Your vendor hasn't signed yet — payments start once they do")
        raise GuestBookingError(400, "This booking hasn't been signed yet")


def mark_installment_paid(
    *, contract_token: str, installment_id: str, db: Session, paid_via: str | None = None,
) -> dict:
    """The client says one scheduled payment is sent, and how, if they said."""
    if paid_via is not None and paid_via not in doc.PAID_VIA:
        raise GuestBookingError(422, "Say Venmo, Zelle or other")
    booking = _by_token(contract_token, db)
    _require_signed(booking)
    try:
        item = doc.installment(booking, installment_id)
    except doc.DocumentError as e:
        raise GuestBookingError(404, e.detail)
    if not _mark_scheduled(booking, [installment_id], db, paid_via):
        raise GuestBookingError(400, f"“{item['label']}” is already marked as sent")
    return get_guest_booking(contract_token=contract_token, db=db, preview=True)


def unmark_installment(*, contract_token: str, installment_id: str, db: Session) -> dict:
    """The client takes back their own "I've sent this" — a mistaken tap had
    no way back (2026-10-26). Only until the vendor confirms receiving it;
    after that it's the vendor's to correct (ledger_service.not_received)."""
    booking = _by_token(contract_token, db)
    _require_signed(booking)
    try:
        item = doc.installment(booking, installment_id)
    except doc.DocumentError as e:
        raise GuestBookingError(404, e.detail)
    if item.get("confirmed_at"):
        raise GuestBookingError(400, f"Your vendor already confirmed “{item['label']}” — ask them if that's wrong")
    if not item.get("marked_paid_at"):
        raise GuestBookingError(400, f"“{item['label']}” isn't marked as sent")
    doc.unmark(booking, installment_id)
    doc.record(db, booking, "payment_unmarked", "client", {
        "installment_id": installment_id, "label": item["label"], "amount_cents": item["amount_cents"],
    })
    db.commit()
    db.refresh(booking)
    return get_guest_booking(contract_token=contract_token, db=db, preview=True)


def mark_full_paid(*, contract_token: str, db: Session) -> dict:
    """The guest sibling of stripe_service.mark_booking_paid — no session,
    so the token is the only proof this is the right person. On a scheduled
    contract, "paid in full" marks every payment not yet marked."""
    booking = _by_token(contract_token, db)
    _require_signed(booking)
    if booking.payment_schedule:
        if not _mark_scheduled(booking, [i["id"] for i in booking.payment_schedule], db):
            raise GuestBookingError(400, "Every payment is already marked as sent")
        return {"message": "Marked as paid.", "payment_status": booking.payment_status}
    if booking.payment_status != PaymentStatus.UNPAID.value:
        raise GuestBookingError(400, f"Already marked (payment status: '{booking.payment_status}')")

    booking.payment_status = PaymentStatus.MARKED_PAID.value
    booking.manual_payment_marked_at = datetime.now(timezone.utc)
    doc.record(db, booking, "payment_marked", "client", {"label": "Full payment", "amount_cents": booking.amount_cents})
    db.commit()
    db.refresh(booking)
    _tell_vendor(
        booking,
        f"{_client_label(booking)} says they've paid in full",
        f"${(booking.amount_cents or 0) / 100:,.2f} for {_pretty_date(booking.date_iso)}. "
        "Confirm it arrived on your Bookings page.",
        "contract_marked_paid", db,
    )
    return {"message": "Marked as paid.", "payment_status": booking.payment_status}


def mark_deposit_paid(*, contract_token: str, db: Session) -> dict:
    """The guest sibling of stripe_service.mark_deposit_paid. On a scheduled
    contract the deposit is the first of two or more payments."""
    booking = _by_token(contract_token, db)
    _require_signed(booking)
    if booking.payment_schedule and len(booking.payment_schedule) >= 2:
        if not _mark_scheduled(booking, [booking.payment_schedule[0]["id"]], db):
            raise GuestBookingError(400, "Deposit already marked as paid")
        return {
            "message": "Deposit marked as paid.",
            "deposit_marked_paid_at": utc_iso(booking.deposit_marked_paid_at),
        }
    if booking.deposit_percent is None:
        raise GuestBookingError(400, "This booking has no deposit configured")
    if booking.deposit_marked_paid_at is not None:
        raise GuestBookingError(400, "Deposit already marked as paid")

    booking.deposit_marked_paid_at = datetime.now(timezone.utc)
    doc.record(db, booking, "payment_marked", "client", {"label": "Deposit", "amount_cents": booking.deposit_amount_cents})
    db.commit()
    db.refresh(booking)
    _tell_vendor(
        booking,
        f"{_client_label(booking)} says they've sent the deposit",
        f"${(booking.deposit_amount_cents or 0) / 100:,.2f} for {_pretty_date(booking.date_iso)}. "
        "Confirm it arrived on your Bookings page.",
        "contract_deposit_marked_paid", db,
    )
    return {
        "message": "Deposit marked as paid.",
        "deposit_marked_paid_at": utc_iso(booking.deposit_marked_paid_at),
    }
