"""Closing an account, and what it refuses to take with it.

delete_user removed bookings and the vendor row and then went for the user,
while fifteen-odd tables carry a foreign key to users.user_id. It never worked
for anyone: logging in writes a refresh token, and that alone was enough for the
delete to die on the constraint and surface as a 500 with the account intact.
The first test here is that account — nothing but a login behind it.
"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.db.models import (
    Booking,
    Bundle,
    Conversation,
    ConversationMember,
    Event,
    GroupMessage,
    Message,
    RefreshToken,
    Review,
    Service,
    User,
    Vendor,
    VendorAvailability,
)
from app.services.user_service import UserError, delete_user
from tests.test_api import TestingSessionLocal


def _user(db, tag: str) -> User:
    u = User(
        email=f"{tag}@t.com", username=tag, password="pw", phone="1",
        f_name="D", l_name="U", age=30, location="NJ", gender="M",
        language="EN", token_version=0,
    )
    db.add(u); db.commit(); db.refresh(u)
    return u


def _logged_in(db, user: User) -> None:
    """What signing in leaves behind — and what used to block every delete."""
    now = datetime.now(timezone.utc)
    db.add(RefreshToken(
        user_id=user.user_id, token_hash=uuid.uuid4().hex, family=str(uuid.uuid4()),
        expires_at=now + timedelta(days=30), created_at=now,
    ))
    db.commit()


def _exists(db, user_id: str) -> bool:
    return db.query(User).filter(User.user_id == user_id).first() is not None


def test_an_account_that_has_only_ever_logged_in_can_be_deleted():
    """The whole bug, in its smallest form."""
    db = TestingSessionLocal()
    user = _user(db, f"del_{uuid.uuid4().hex[:8]}")
    _logged_in(db, user)
    uid = user.user_id

    delete_user(user_id=uid, db=db)

    assert not _exists(db, uid)
    assert db.query(RefreshToken).filter(RefreshToken.user_id == uid).count() == 0
    db.close()


def _plan(db, client: User, *, payment_status: str = "unpaid"):
    """A client with a plan, a vendor, a booking, a message and a review."""
    uid = uuid.uuid4().hex[:8]
    vuser = _user(db, f"delv_{uid}")
    vendor = Vendor(user_id=vuser.user_id, bio="b", rating=4.5, num_events=1, category="dj")
    db.add(vendor); db.commit(); db.refresh(vendor)

    svc = Service(name="DJ", price=500.0, duration_minutes=180,
                  vendor_id=vendor.vendor_id, experience="5y", category="dj")
    db.add(svc); db.commit(); db.refresh(svc)

    now = datetime.now(timezone.utc)
    event = Event(user_id=client.user_id, name="Wedding", date_iso="2030-01-01", location="Hall")
    db.add(event); db.commit(); db.refresh(event)
    bundle = Bundle(user_id=client.user_id, name="B", event_id=event.event_id,
                    status="confirmed", created_at=now, updated_at=now)
    db.add(bundle); db.commit(); db.refresh(bundle)

    booking = Booking(
        user_id=client.user_id, vendor_id=vendor.vendor_id, service_id=svc.service_id,
        time_start="18:00", time_end="23:00", location="Hall", date_iso="2030-01-01",
        status="approved", payment_status=payment_status, amount_cents=50000,
        platform_fee_cents=2500, bundle_id=bundle.bundle_id,
    )
    db.add(booking); db.commit(); db.refresh(booking)

    db.add(Message(booking_id=booking.booking_id, sender_id=client.user_id,
                   receiver_id=vuser.user_id, content="hi", created_at=now))
    db.add(Review(booking_id=booking.booking_id, vendor_id=vendor.vendor_id,
                  service_id=svc.service_id, user_id=client.user_id,
                  rating=5.0, comment="great", created_at=now))
    db.commit()
    return vuser, vendor, svc, event, bundle, booking


def test_a_client_with_a_whole_plan_behind_them_can_be_deleted():
    db = TestingSessionLocal()
    client = _user(db, f"delc_{uuid.uuid4().hex[:8]}")
    _logged_in(db, client)
    _, _, _, event, bundle, booking = _plan(db, client)
    uid = client.user_id

    delete_user(user_id=uid, db=db)

    assert not _exists(db, uid)
    assert db.query(Booking).filter(Booking.booking_id == booking.booking_id).first() is None
    assert db.query(Bundle).filter(Bundle.bundle_id == bundle.bundle_id).first() is None
    assert db.query(Event).filter(Event.event_id == event.event_id).first() is None
    assert db.query(Message).filter(Message.sender_id == uid).count() == 0
    assert db.query(Review).filter(Review.user_id == uid).count() == 0
    db.close()


def test_a_vendor_account_takes_its_listings_with_it():
    db = TestingSessionLocal()
    client = _user(db, f"delc_{uuid.uuid4().hex[:8]}")
    vuser, vendor, svc, _, _, booking = _plan(db, client)
    db.add(VendorAvailability(vendor_id=vendor.vendor_id, day_of_week=1,
                              start_time="09:00", end_time="17:00"))
    db.commit()
    vid = vendor.vendor_id
    uid = vuser.user_id

    delete_user(user_id=uid, db=db)

    assert not _exists(db, uid)
    assert db.query(Vendor).filter(Vendor.vendor_id == vid).first() is None
    assert db.query(Service).filter(Service.service_id == svc.service_id).first() is None
    assert db.query(VendorAvailability).filter(VendorAvailability.vendor_id == vid).count() == 0
    # Their client's booking goes too — it was a booking with them.
    assert db.query(Booking).filter(Booking.booking_id == booking.booking_id).first() is None
    db.close()


def test_a_vendor_account_takes_a_booking_subject_conversation_with_it():
    """A conversation attached directly to a booking (subject_type="booking",
    e.g. a vendor enquiry that became a booking) lives outside the bundle
    cascade — _delete_bundle_cascade only ever looks up conversations by
    bundle_id. Reproduces the real bug: deleting the vendor side of a booking
    whose bundle belongs to the client used to die on
    fk_conversations_booking_id with a raw exception surfaced to the client."""
    db = TestingSessionLocal()
    client = _user(db, f"delc_{uuid.uuid4().hex[:8]}")
    vuser, vendor, svc, _, _, booking = _plan(db, client)
    now = datetime.now(timezone.utc)
    conv = Conversation(
        subject_type="booking", booking_id=booking.booking_id, vendor_id=vendor.vendor_id,
        client_user_id=client.user_id, type="direct", name="Booking chat", created_at=now,
    )
    db.add(conv); db.commit(); db.refresh(conv)
    db.add(ConversationMember(conversation_id=conv.conversation_id, user_id=client.user_id, joined_at=now))
    db.add(ConversationMember(conversation_id=conv.conversation_id, user_id=vuser.user_id, joined_at=now))
    db.add(GroupMessage(conversation_id=conv.conversation_id, sender_id=client.user_id,
                        content="hi", created_at=now))
    db.commit()
    uid = vuser.user_id
    conv_id = conv.conversation_id

    delete_user(user_id=uid, db=db)  # used to raise UserError(500, "Delete failed: ...")

    assert not _exists(db, uid)
    assert db.query(Conversation).filter(Conversation.conversation_id == conv_id).first() is None
    assert db.query(ConversationMember).filter(ConversationMember.conversation_id == conv_id).count() == 0
    assert db.query(GroupMessage).filter(GroupMessage.conversation_id == conv_id).count() == 0
    db.close()


def test_an_enquiry_conversation_with_no_bundle_or_booking_is_cleaned_up():
    """The real bug: an enquiry (a client asking a vendor a question before
    any plan exists — subject_type="enquiry", both bundle_id and booking_id
    null) hangs off neither a bundle nor a booking, so neither
    _delete_bundle_cascade nor _delete_booking_cascade ever finds it. Used to
    die on fk_conversations_client_user_id."""
    db = TestingSessionLocal()
    client = _user(db, f"delc_{uuid.uuid4().hex[:8]}")
    _logged_in(db, client)
    vuser = _user(db, f"delv_{uuid.uuid4().hex[:8]}")
    vendor = Vendor(user_id=vuser.user_id, bio="b", rating=4.5, num_events=1, category="dj")
    db.add(vendor); db.commit(); db.refresh(vendor)

    now = datetime.now(timezone.utc)
    conv = Conversation(
        subject_type="enquiry", vendor_id=vendor.vendor_id, client_user_id=client.user_id,
        type="direct", name="", created_at=now,
    )
    db.add(conv); db.commit(); db.refresh(conv)
    db.add(ConversationMember(conversation_id=conv.conversation_id, user_id=client.user_id, joined_at=now))
    db.add(ConversationMember(conversation_id=conv.conversation_id, user_id=vuser.user_id, joined_at=now))
    db.add(GroupMessage(conversation_id=conv.conversation_id, sender_id=client.user_id,
                        content="Are you free June 1st?", created_at=now))
    db.commit()
    uid = client.user_id
    conv_id = conv.conversation_id

    delete_user(user_id=uid, db=db)  # used to raise UserError(500, "Delete failed: ...")

    assert not _exists(db, uid)
    assert db.query(Conversation).filter(Conversation.conversation_id == conv_id).first() is None
    assert db.query(ConversationMember).filter(ConversationMember.conversation_id == conv_id).count() == 0
    assert db.query(GroupMessage).filter(GroupMessage.conversation_id == conv_id).count() == 0
    db.close()


def test_a_vendor_deleting_their_account_takes_enquiry_conversations_too():
    """Same bug, the other side — a vendor's account also carries vendor_id
    on the enquiry, which would otherwise trip fk_conversations_vendor_id the
    moment the Vendor row itself is deleted."""
    db = TestingSessionLocal()
    client = _user(db, f"delc_{uuid.uuid4().hex[:8]}")
    vuser = _user(db, f"delv_{uuid.uuid4().hex[:8]}")
    vendor = Vendor(user_id=vuser.user_id, bio="b", rating=4.5, num_events=1, category="dj")
    db.add(vendor); db.commit(); db.refresh(vendor)

    now = datetime.now(timezone.utc)
    conv = Conversation(
        subject_type="enquiry", vendor_id=vendor.vendor_id, client_user_id=client.user_id,
        type="direct", name="", created_at=now,
    )
    db.add(conv); db.commit(); db.refresh(conv)
    db.add(ConversationMember(conversation_id=conv.conversation_id, user_id=client.user_id, joined_at=now))
    db.add(ConversationMember(conversation_id=conv.conversation_id, user_id=vuser.user_id, joined_at=now))
    db.commit()
    uid = vuser.user_id
    conv_id = conv.conversation_id

    delete_user(user_id=uid, db=db)

    assert not _exists(db, uid)
    assert db.query(Vendor).filter(Vendor.vendor_id == vendor.vendor_id).first() is None
    assert db.query(Conversation).filter(Conversation.conversation_id == conv_id).first() is None
    db.close()


@pytest.mark.parametrize("status", ["paid", "released", "disputed", "processing", "refunded"])
def test_money_against_a_booking_refuses_the_whole_delete(status):
    """Deleting the account wouldn't return the money, only the record of where
    it went — the same reason deleting one plan is refused."""
    db = TestingSessionLocal()
    client = _user(db, f"delm_{uuid.uuid4().hex[:8]}")
    _plan(db, client, payment_status=status)
    uid = client.user_id

    with pytest.raises(UserError) as e:
        delete_user(user_id=uid, db=db)

    assert e.value.status_code == 400
    assert "wouldn't return it" in e.value.detail
    assert _exists(db, uid), "the account must survive a refused delete"
    db.close()


def test_a_vendor_holding_a_clients_money_is_refused_too():
    """The half the client-side check can't see: a vendor closing their account
    would take bookings their clients have paid for."""
    db = TestingSessionLocal()
    client = _user(db, f"delc_{uuid.uuid4().hex[:8]}")
    vuser, _, _, _, _, _ = _plan(db, client, payment_status="paid")
    uid = vuser.user_id

    with pytest.raises(UserError) as e:
        delete_user(user_id=uid, db=db)

    assert e.value.status_code == 400
    assert _exists(db, uid)
    db.close()


def _signed(db, client: User, date_iso: str, *, cancelled: bool = False):
    vuser, _, _, _, _, booking = _plan(db, client)
    booking.date_iso = date_iso
    booking.signed_at = datetime.now(timezone.utc)
    booking.contract_status = "signed"
    if cancelled:
        booking.status = "rejected"
    db.commit()
    return vuser, booking


@pytest.mark.parametrize("side", ["client", "vendor"])
@pytest.mark.parametrize("cancelled", [False, True])
def test_a_signed_contract_for_an_event_still_ahead_refuses_the_delete(side, cancelled):
    """Unpaid or not, cancelled or not: until the event is over the contract is
    both parties' record, and either one closing their account would take it
    from the other."""
    db = TestingSessionLocal()
    client = _user(db, f"dels_{uuid.uuid4().hex[:8]}")
    ahead = (datetime.now(timezone.utc) + timedelta(days=30)).date().isoformat()
    vuser, booking = _signed(db, client, ahead, cancelled=cancelled)
    uid = client.user_id if side == "client" else vuser.user_id

    with pytest.raises(UserError) as e:
        delete_user(user_id=uid, db=db)

    assert e.value.status_code == 400
    assert "signed contract" in e.value.detail
    assert _exists(db, uid)
    assert db.query(Booking).filter(Booking.booking_id == booking.booking_id).first() is not None
    db.close()


def test_today_is_not_over_yet():
    """The wedding day itself still counts as ahead — over means after it."""
    db = TestingSessionLocal()
    client = _user(db, f"delt_{uuid.uuid4().hex[:8]}")
    today = datetime.now(timezone.utc).date().isoformat()
    _signed(db, client, today)

    with pytest.raises(UserError):
        delete_user(user_id=client.user_id, db=db)
    db.close()


def test_a_contract_with_no_date_yet_refuses_the_delete():
    db = TestingSessionLocal()
    client = _user(db, f"delq_{uuid.uuid4().hex[:8]}")
    _signed(db, client, "TBD")

    with pytest.raises(UserError):
        delete_user(user_id=client.user_id, db=db)
    db.close()


@pytest.mark.parametrize("side", ["client", "vendor"])
def test_once_the_event_is_over_the_account_can_go(side):
    db = TestingSessionLocal()
    client = _user(db, f"delp_{uuid.uuid4().hex[:8]}")
    past = (datetime.now(timezone.utc) - timedelta(days=3)).date().isoformat()
    vuser, _ = _signed(db, client, past)
    uid = client.user_id if side == "client" else vuser.user_id

    delete_user(user_id=uid, db=db)

    assert not _exists(db, uid)
    db.close()


def test_deleting_an_account_that_isnt_there_is_a_404():
    db = TestingSessionLocal()
    with pytest.raises(UserError) as e:
        delete_user(user_id=str(uuid.uuid4()), db=db)
    assert e.value.status_code == 404
    db.close()


def test_a_vendor_with_leads_can_delete_their_account():
    """Every contract starts from an inquiry, so every working vendor has
    leads — and leads.vendor_id has no cascade. The delete died on it."""
    from app.db.models import Lead

    db = TestingSessionLocal()
    client = _user(db, f"dell_{uuid.uuid4().hex[:8]}")
    vuser, vendor, svc, _, _, booking = _plan(db, client)
    now = datetime.now(timezone.utc)
    db.add_all([
        Lead(vendor_id=vendor.vendor_id, name="Typed in", source="manual",
             created_at=now, updated_at=now),
        Lead(vendor_id=vendor.vendor_id, name="Asked", user_id=client.user_id,
             service_id=svc.service_id, converted_booking_id=booking.booking_id,
             source="inquiry", status="converted", created_at=now, updated_at=now),
    ])
    db.commit()
    vid = vendor.vendor_id

    delete_user(user_id=vuser.user_id, db=db)

    assert not _exists(db, vuser.user_id)
    assert db.query(Lead).filter(Lead.vendor_id == vid).count() == 0
    db.close()


def test_a_client_with_an_inquiry_can_delete_their_account():
    """The client's side of the same lead: it points at them through user_id."""
    from app.db.models import Lead

    db = TestingSessionLocal()
    client = _user(db, f"deli_{uuid.uuid4().hex[:8]}")
    _, vendor, _, _, _, _ = _plan(db, _user(db, f"delo_{uuid.uuid4().hex[:8]}"))
    now = datetime.now(timezone.utc)
    db.add(Lead(vendor_id=vendor.vendor_id, name="Asked", user_id=client.user_id,
                source="inquiry", created_at=now, updated_at=now))
    db.commit()

    delete_user(user_id=client.user_id, db=db)

    assert not _exists(db, client.user_id)
    # The vendor keeps the lead — it's their pipeline — without the account.
    lead = db.query(Lead).filter(Lead.vendor_id == vendor.vendor_id, Lead.name == "Asked").one()
    assert lead.user_id is None
    db.close()


def test_a_client_with_a_guest_list_can_delete_their_account():
    """Guests and functions point at the event with no cascade."""
    from app.db.models import EventFunction, Guest, GuestInvite

    db = TestingSessionLocal()
    client = _user(db, f"delg_{uuid.uuid4().hex[:8]}")
    event = Event(user_id=client.user_id, name="Wedding", date_iso="2027-06-01", location="Edison, NJ")
    db.add(event); db.commit(); db.refresh(event)
    fn = EventFunction(event_id=event.event_id, name="Sangeet")
    guest = Guest(event_id=event.event_id, name="Asha", token=uuid.uuid4().hex)
    db.add_all([fn, guest]); db.commit()
    db.add(GuestInvite(guest_id=guest.guest_id, function_id=fn.function_id)); db.commit()
    eid, gid = event.event_id, guest.guest_id

    delete_user(user_id=client.user_id, db=db)

    assert not _exists(db, client.user_id)
    assert db.query(Guest).filter(Guest.event_id == eid).count() == 0
    assert db.query(EventFunction).filter(EventFunction.event_id == eid).count() == 0
    assert db.query(GuestInvite).filter(GuestInvite.guest_id == gid).count() == 0
    db.close()
