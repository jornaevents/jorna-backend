"""Business logic for user profile management."""

import logging

from sqlalchemy.orm import Session
from sqlalchemy import delete as sql_delete, or_

from app.db.models import (
    Booking,
    Bundle,
    ChangeRequest,
    ContentReport,
    Conversation,
    ConversationMember,
    EmailCode,
    Event,
    EventFunction,
    GroupMessage,
    GroupMessageRead,
    Guest,
    GuestInvite,
    Lead,
    Message,
    Negotiation,
    NegotiationOffer,
    PasswordResetToken,
    PushToken,
    RefreshToken,
    Review,
    Service,
    User,
    UserBlock,
    Vendor,
    VendorAvailability,
    vendor_tags,
)

logger = logging.getLogger(__name__)


class UserError(Exception):
    """Raised when a user operation fails."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _user_dict(user: User, db: Session) -> dict:
    is_vendor = db.query(Vendor.vendor_id).filter(Vendor.user_id == user.user_id).first() is not None
    return {
        "user_id": user.user_id,
        "email": user.email,
        "username": user.username,
        "phone": user.phone,
        "f_name": user.f_name,
        "l_name": user.l_name,
        "age": user.age,
        "location": user.location,
        "gender": user.gender,
        "language": user.language,
        "pfp_url": user.pfp_url,
        # False for a Google-only account (users.password is NULL), so account
        # settings can offer "set a password" instead of asking for a current one
        # that does not exist. Never the hash itself.
        "has_password": user.password is not None,
        # Whether the account has proved it reads this email (DECISIONS #44).
        "email_verified": user.email_verified_at is not None,
        "open_to_price_negotiation": user.open_to_price_negotiation,
        "flexible_on_location": user.flexible_on_location,
        # What the account is, with the account, so an app can pick its
        # screens the moment it knows who's signed in rather than after a
        # second request (GET /vendors/me). A vendor is a vendors row.
        "is_vendor": is_vendor,
        # Which sign-up made it ("client", "vendor", or None for older
        # accounts and iOS): with is_vendor false, "vendor" means onboarding
        # isn't finished.
        "signup_side": user.signup_side,
        # Opens the admin screens in the vendor app (/admin/listings).
        "is_admin": bool(user.is_admin),
    }


def get_user(*, user_id: str, db: Session) -> dict:
    """Return the profile for *user_id*. Raises 404 if not found."""
    user = db.query(User).filter(User.user_id == user_id).first()
    if not user:
        raise UserError(404, "User not found")
    return _user_dict(user, db)


def _contract_still_ahead(booking: Booking) -> bool:
    """Signed, and its last day not yet over at the venue — the same "over"
    escrow release uses (booking_service.event_confirmable_date). A contract
    with no date yet is still ahead: nothing says it's done."""
    from app.services.booking_service import _parse_date, venue_today
    from app.services.bundle_service import _has_signed_contract

    if not _has_signed_contract(booking):
        return False
    end = _parse_date(booking.date_end) or _parse_date(booking.date_iso)
    return end is None or venue_today(booking) <= end


def delete_user(*, user_id: str, db: Session) -> None:
    """Permanently delete a user and everything that hangs off them.

    This deleted bookings and the vendor row and then went straight for the
    user, which meant it never worked: fifteen-odd tables carry a foreign key to
    users.user_id, and an account that had done nothing but log in already had a
    refresh token pointing at it. Every attempt died on that constraint and
    surfaced as a 500 with the account still there — so "Delete account" was a
    button that could not succeed for anybody.

    Order is the whole job. Children before parents, and the two existing
    cascades do most of it: _delete_bundle_cascade takes a plan's bookings,
    conversations and event, and _delete_booking_cascade takes a booking's
    negotiations, messages and reviews. Reusing them keeps this path honest with
    the ones clients already use, including their refusal when money has moved.
    What neither reaches is a direct thread with no bundle or booking behind
    it — an enquiry, a client asking a vendor a question before any plan
    exists — since both cascades walk from a bundle/booking, not from a
    person; that gets its own cleanup below, by client_user_id/vendor_id.
    """
    user = db.query(User).filter(User.user_id == user_id).first()
    if not user:
        raise UserError(404, "User not found")

    from app.services.bundle_service import (
        BundleError,
        _delete_booking_cascade,
        _delete_bundle_cascade,
        _money_has_moved,
    )

    vendor = db.query(Vendor).filter(Vendor.user_id == user_id).first()
    vendor_id = vendor.vendor_id if vendor else None

    # Both sides. A vendor's account holds their clients' bookings as surely as
    # a client's holds their own, and deleting it takes those with it.
    sides = [Booking.user_id == user_id]
    if vendor_id:
        sides.append(Booking.vendor_id == vendor_id)

    # Asked before anything is touched, the way delete_bundle asks. The cascade
    # refuses these too, but only once it is halfway through a transaction —
    # this is the version that can name the problem.
    held = [b for b in db.query(Booking).filter(or_(*sides)).all() if _money_has_moved(b)]
    if held:
        raise UserError(
            400,
            f"{len(held)} of your bookings {'has' if len(held) == 1 else 'have'} money "
            "against them. Deleting your account wouldn't return it — it would only "
            "lose the record of where it went. Refund or resolve "
            f"{'that booking' if len(held) == 1 else 'those bookings'} first, then "
            "delete your account.",
        )

    # A signed contract is the record of what both sides agreed — its frozen
    # copy, fingerprint and timeline hang off the booking row, and the other
    # party is owed it as much as this one (DECISIONS.md #19). Until its event
    # is over, deleting the account would take it from both of them mid-
    # agreement; after that, the account can go.
    ahead = [b for b in db.query(Booking).filter(or_(*sides)).all() if _contract_still_ahead(b)]
    if ahead:
        many = len(ahead) > 1
        raise UserError(
            400,
            f"You have {len(ahead)} signed contract{'s' if many else ''} for "
            f"{'events that haven' if many else 'an event that hasn'}'t happened yet, so your "
            "account can't be deleted until "
            f"{'they are' if many else 'it is'} over — "
            f"{'they are' if many else 'it is'} the record of what you and "
            f"{'the other parties' if many else 'the other party'} agreed.",
        )

    service_ids = (
        [s.service_id for s in db.query(Service).filter(Service.vendor_id == vendor_id).all()]
        if vendor_id
        else []
    )

    try:
        # Leads have no cascade on any of their keys. A vendor's own pipeline
        # goes with them; a lead a client sent another vendor stays that
        # vendor's, without the account. Every contract starts from an
        # inquiry (DECISIONS #54), so this blocked every working vendor.
        if vendor_id:
            db.query(Lead).filter(Lead.vendor_id == vendor_id).delete(synchronize_session=False)
        db.query(Lead).filter(Lead.user_id == user_id).update(
            {Lead.user_id: None}, synchronize_session=False
        )
        db.flush()

        # Their plans, with the bookings and conversations hanging off each.
        for bundle in db.query(Bundle).filter(Bundle.user_id == user_id).all():
            _delete_bundle_cascade(bundle, db)
        db.flush()

        # Whatever the plans didn't cover: bookings they take as a vendor, and
        # any that never belonged to a bundle.
        for booking in db.query(Booking).filter(or_(*sides)).all():
            _delete_booking_cascade(booking, db)
        db.flush()

        # Rows that point at the person rather than at a plan. Group messages
        # before the reads that reference them; offers before negotiations.
        own_group_messages = [
            m.message_id
            for m in db.query(GroupMessage).filter(GroupMessage.sender_id == user_id).all()
        ]
        if own_group_messages:
            db.query(GroupMessageRead).filter(
                GroupMessageRead.message_id.in_(own_group_messages)
            ).delete(synchronize_session=False)
        db.query(GroupMessageRead).filter(GroupMessageRead.user_id == user_id).delete(
            synchronize_session=False
        )
        db.query(GroupMessage).filter(GroupMessage.sender_id == user_id).delete(
            synchronize_session=False
        )
        db.query(ConversationMember).filter(ConversationMember.user_id == user_id).delete(
            synchronize_session=False
        )
        db.query(Message).filter(
            or_(Message.sender_id == user_id, Message.receiver_id == user_id)
        ).delete(synchronize_session=False)

        # Direct threads with no bundle or booking behind them — an "enquiry",
        # a client asking a vendor a question before any plan exists (see
        # Conversation.bundle_id's docstring). _delete_bundle_cascade and
        # _delete_booking_cascade above only ever look for a conversation
        # hanging off a bundle/booking they're deleting, so they can't reach
        # one that hangs off a person instead — this deleted bookings and
        # bundles first and then went straight for the user, same shape as
        # the bug this function's own docstring describes, just one layer
        # further down. Filtered on client_user_id/vendor_id rather than
        # subject_type == "enquiry" by name, so it also catches anything else
        # that ever ends up pointing at this user/vendor with no bundle or
        # booking to have been cleaned up through.
        convo_sides = [Conversation.client_user_id == user_id]
        if vendor_id:
            convo_sides.append(Conversation.vendor_id == vendor_id)
        leftover_conv_ids = [
            c.conversation_id for c in db.query(Conversation).filter(or_(*convo_sides)).all()
        ]
        if leftover_conv_ids:
            # Calls point at the conversation and at both people (DECISIONS #62).
            from app.services.call_transcription import delete_calls_in
            delete_calls_in(leftover_conv_ids, db)
            db.query(Lead).filter(Lead.conversation_id.in_(leftover_conv_ids)).update(
                {Lead.conversation_id: None}, synchronize_session=False
            )
            leftover_msg_ids = [
                m.message_id
                for m in db.query(GroupMessage)
                .filter(GroupMessage.conversation_id.in_(leftover_conv_ids))
                .all()
            ]
            if leftover_msg_ids:
                db.query(GroupMessageRead).filter(
                    GroupMessageRead.message_id.in_(leftover_msg_ids)
                ).delete(synchronize_session=False)
                db.query(GroupMessage).filter(
                    GroupMessage.conversation_id.in_(leftover_conv_ids)
                ).delete(synchronize_session=False)
            db.query(ConversationMember).filter(
                ConversationMember.conversation_id.in_(leftover_conv_ids)
            ).delete(synchronize_session=False)
            db.query(Conversation).filter(
                Conversation.conversation_id.in_(leftover_conv_ids)
            ).delete(synchronize_session=False)

        own_negotiations = [
            n.negotiation_id
            for n in db.query(Negotiation).filter(Negotiation.proposed_by == user_id).all()
        ]
        db.query(NegotiationOffer).filter(NegotiationOffer.proposed_by == user_id).delete(
            synchronize_session=False
        )
        if own_negotiations:
            db.query(NegotiationOffer).filter(
                NegotiationOffer.negotiation_id.in_(own_negotiations)
            ).delete(synchronize_session=False)
            db.query(Negotiation).filter(
                Negotiation.negotiation_id.in_(own_negotiations)
            ).delete(synchronize_session=False)
        db.query(ChangeRequest).filter(ChangeRequest.proposed_by == user_id).delete(
            synchronize_session=False
        )

        # Reviews they wrote, and — for a vendor — the ones written about them.
        # Both before services, which reviews reference.
        review_sides = [Review.user_id == user_id]
        if vendor_id:
            review_sides.append(Review.vendor_id == vendor_id)
        if service_ids:
            review_sides.append(Review.service_id.in_(service_ids))
        db.query(Review).filter(or_(*review_sides)).delete(synchronize_session=False)

        # The guest list hangs off the event with no cascade: invites first,
        # then the guests and functions they join.
        event_ids = [e.event_id for e in db.query(Event).filter(Event.user_id == user_id).all()]
        if event_ids:
            guest_ids = [g.guest_id for g in db.query(Guest).filter(Guest.event_id.in_(event_ids)).all()]
            function_ids = [
                f.function_id
                for f in db.query(EventFunction).filter(EventFunction.event_id.in_(event_ids)).all()
            ]
            if guest_ids or function_ids:
                db.query(GuestInvite).filter(
                    or_(GuestInvite.guest_id.in_(guest_ids), GuestInvite.function_id.in_(function_ids))
                ).delete(synchronize_session=False)
            db.query(Guest).filter(Guest.event_id.in_(event_ids)).delete(synchronize_session=False)
            db.query(EventFunction).filter(EventFunction.event_id.in_(event_ids)).delete(
                synchronize_session=False
            )
            db.flush()
        from app.services.conversation_service import detach_events
        detach_events(db.query(Event.event_id).filter(Event.user_id == user_id), db)
        db.query(Event).filter(Event.user_id == user_id).delete(synchronize_session=False)
        db.query(PushToken).filter(PushToken.user_id == user_id).delete(synchronize_session=False)
        db.query(RefreshToken).filter(RefreshToken.user_id == user_id).delete(
            synchronize_session=False
        )
        db.query(PasswordResetToken).filter(PasswordResetToken.user_id == user_id).delete(
            synchronize_session=False
        )
        db.query(EmailCode).filter(EmailCode.user_id == user_id).delete(synchronize_session=False)
        db.query(ContentReport).filter(ContentReport.reporter_user_id == user_id).delete(
            synchronize_session=False
        )
        # Both directions: blocks they made, and blocks made against them.
        db.query(UserBlock).filter(
            or_(UserBlock.blocker_user_id == user_id, UserBlock.blocked_user_id == user_id)
        ).delete(synchronize_session=False)
        db.flush()

        # Listing views and contacts stay as anonymous counts (DECISIONS #77).
        from app.db.models import ListingContact, ListingOwnerRequest
        db.query(ListingContact).filter(ListingContact.user_id == user_id).update(
            {ListingContact.user_id: None}, synchronize_session=False,
        )
        if vendor_id:
            db.query(ListingContact).filter(ListingContact.vendor_id == vendor_id).delete(synchronize_session=False)
            db.query(ListingOwnerRequest).filter(ListingOwnerRequest.vendor_id == vendor_id).delete(synchronize_session=False)
            db.execute(
                sql_delete(VendorAvailability).where(VendorAvailability.vendor_id == vendor_id)
            )
            db.execute(vendor_tags.delete().where(vendor_tags.c.vendor_id == vendor_id))
            db.execute(sql_delete(Service).where(Service.vendor_id == vendor_id))
            db.flush()
            db.delete(vendor)
            db.flush()

        db.delete(user)
        db.commit()
    except BundleError as e:
        # A considered refusal from the cascade — money moved between the check
        # above and here. Pass it on as one rather than as a 500.
        db.rollback()
        raise UserError(e.status_code, e.detail)
    except Exception:
        db.rollback()
        # Logged in full server-side; the client only ever sees a generic
        # message — the raw exception text (table/constraint names, the SQL
        # itself) has no business leaving the server.
        logger.exception("delete_user failed for user %s", user_id)
        raise UserError(500, "Something went wrong deleting your account. Please try again.")


def update_user(*, user_id: str, update_data: dict, db: Session) -> dict:
    """Apply *update_data* (partial) to the user and return the updated profile."""
    user = db.query(User).filter(User.user_id == user_id).first()
    if not user:
        raise UserError(404, "User not found")
    if "email" in update_data:
        conflict = db.query(User).filter(
            User.email == update_data["email"],
            User.user_id != user_id,
        ).first()
        if conflict:
            raise UserError(400, "Email is already in use by another account")
        # A new address hasn't been proved yet (DECISIONS #44).
        if (update_data["email"] or "").strip().lower() != (user.email or "").strip().lower():
            user.email_verified_at = None
    for field, value in update_data.items():
        setattr(user, field, value)
    db.commit()
    db.refresh(user)
    return _user_dict(user, db)
