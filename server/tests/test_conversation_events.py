"""A chat belongs to an event (DECISIONS #61).

The client's Messages groups chats by event, then by vendor category, so every
conversation summary says which event it's about and what kind of vendor it's
with. And a client who hires one vendor for two events has a thread for each:
question threads are one per client, vendor and event.
"""

import uuid
from datetime import datetime, timezone

import pytest

from app.db.models import Booking, Bundle, Conversation, Event, Service, User, Vendor
from app.services import conversation_service as cs
from tests.test_api import TestingSessionLocal, client, make_auth_headers


def _user(db, tag, uid):
    u = User(
        email=f"{tag}_{uid}@test.com", username=f"{tag}_{uid}", password="pw",
        phone="1", f_name=tag.title(), l_name="Tester", age=30, location="1",
        gender="F", language="EN", token_version=0,
    )
    db.add(u)
    db.commit()
    db.refresh(u)
    return u


def _event(db, user, name, date_iso):
    e = Event(user_id=user.user_id, name=name, date_iso=date_iso, location="Edison, NJ")
    db.add(e)
    db.commit()
    db.refresh(e)
    return e


def _bundle(db, user, event):
    now = datetime.now(timezone.utc)
    b = Bundle(user_id=user.user_id, name=f"{event.name} plan", status="sent",
               event_id=event.event_id, created_at=now, updated_at=now)
    db.add(b)
    db.commit()
    db.refresh(b)
    return b


@pytest.fixture
def world():
    db = TestingSessionLocal()
    uid = str(uuid.uuid4())[:8]
    host = _user(db, "evhost", uid)
    other = _user(db, "evother", uid)
    caterer_user = _user(db, "evcaterer", uid)
    caterer = Vendor(user_id=caterer_user.user_id, bio="Food", rating=4.8, num_events=3, category="catering")
    db.add(caterer)
    db.commit()
    db.refresh(caterer)
    menu = Service(name="Grand Menu", price=5000.0, duration_minutes=300, vendor_id=caterer.vendor_id,
                   experience="5 years", negotiable=True, category="catering")
    db.add(menu)
    db.commit()
    db.refresh(menu)
    wedding = _event(db, host, "Priya & Arjun's Wedding", "2031-05-22")
    birthday = _event(db, host, "Anaya's 1st Birthday", "2030-12-12")
    yield {
        "db": db, "host": host, "other": other, "caterer_user": caterer_user,
        "caterer": caterer, "menu": menu, "wedding": wedding, "birthday": birthday,
    }
    db.close()


def _ask(world, event=None, content="Are you free?", user=None):
    body = {"vendor_id": world["caterer"].vendor_id, "content": content}
    if event is not None:
        body["event_id"] = event.event_id
    return client.post("/conversations/enquiry", json=body,
                       headers=make_auth_headers(user or world["host"]))


def _row(world, conversation_id):
    rows = client.get("/conversations", headers=make_auth_headers(world["host"])).json()
    return next(r for r in rows if r["conversation_id"] == conversation_id)


def _booking(world, *, bundle=None, conversation_id=None, signed=False, date="2031-05-22"):
    db = world["db"]
    b = Booking(
        user_id=world["host"].user_id, vendor_id=world["caterer"].vendor_id,
        service_id=world["menu"].service_id, time_start="10:00", time_end="18:00",
        location="Hall", date_iso=date, status="approved",
        bundle_id=bundle.bundle_id if bundle else None, conversation_id=conversation_id,
        contract_token=f"tok-{uuid.uuid4().hex[:8]}", contract_status="signed" if signed else "sent",
        signed_at=datetime.now(timezone.utc) if signed else None,
        created_at=datetime.now(timezone.utc),
    )
    db.add(b)
    db.commit()
    db.refresh(b)
    return b


def test_two_events_with_one_vendor_are_two_threads(world):
    wedding = _ask(world, world["wedding"]).json()["conversation_id"]
    birthday = _ask(world, world["birthday"]).json()["conversation_id"]
    assert wedding != birthday
    assert _ask(world, world["wedding"], "And the 23rd?").json()["conversation_id"] == wedding

    row = _row(world, wedding)
    assert row["event_id"] == world["wedding"].event_id
    assert row["event_name"] == "Priya & Arjun's Wedding"
    assert row["event_date"] == "2031-05-22"
    assert row["event_location"] == "Edison, NJ"
    assert row["vendor_category"] == "catering"
    assert _row(world, birthday)["event_name"] == "Anaya's 1st Birthday"


def test_a_question_before_any_event_moves_in_with_the_first_event_named(world):
    loose = _ask(world).json()["conversation_id"]
    assert _row(world, loose)["event_id"] is None

    assert _ask(world, world["wedding"]).json()["conversation_id"] == loose
    assert _row(world, loose)["event_id"] == world["wedding"].event_id
    # The next event gets its own.
    assert _ask(world, world["birthday"]).json()["conversation_id"] != loose


def test_a_question_with_no_event_continues_the_latest_thread(world):
    _ask(world, world["wedding"])
    birthday = _ask(world, world["birthday"]).json()["conversation_id"]
    assert _ask(world, content="Quick one").json()["conversation_id"] == birthday


def test_someone_elses_event_is_refused(world):
    theirs = _event(world["db"], world["other"], "Not yours", "2031-01-01")
    res = _ask(world, theirs)
    assert res.status_code == 404


def test_a_plan_chat_and_a_booking_thread_take_the_plans_event(world):
    db = world["db"]
    bundle = _bundle(db, world["host"], world["birthday"])
    booking = _booking(world, bundle=bundle, date="2030-12-12")
    conv = cs.booking_thread(booking, world["caterer_user"], db)
    assert conv.event_id == world["birthday"].event_id

    group = Conversation(subject_type="bundle", bundle_id=bundle.bundle_id, type="all_parties",
                         name="All", created_at=datetime.now(timezone.utc))
    db.add(group)
    db.commit()
    db.add(cs.ConversationMember(conversation_id=group.conversation_id, user_id=world["host"].user_id,
                                 joined_at=datetime.now(timezone.utc)))
    db.commit()
    row = _row(world, group.conversation_id)
    assert row["event_id"] == world["birthday"].event_id
    assert row["vendor_category"] is None


def test_a_plan_booking_joins_its_events_question_thread_not_the_other_one(world):
    wedding = _ask(world, world["wedding"]).json()["conversation_id"]
    birthday = _ask(world, world["birthday"]).json()["conversation_id"]
    bundle = _bundle(world["db"], world["host"], world["wedding"])
    booking = _booking(world, bundle=bundle)
    conv = cs.booking_thread(booking, world["caterer_user"], world["db"])
    assert conv.conversation_id == wedding != birthday


def test_a_contract_goes_back_to_the_thread_it_was_written_in(world):
    _ask(world, world["wedding"])
    birthday = _ask(world, world["birthday"]).json()["conversation_id"]
    booking = _booking(world, conversation_id=birthday, date="2030-12-12")
    conv = cs.booking_thread(booking, world["caterer_user"], world["db"])
    assert conv.conversation_id == birthday


def test_each_events_thread_is_labelled_by_its_own_bookings(world):
    wedding = _ask(world, world["wedding"]).json()["conversation_id"]
    birthday = _ask(world, world["birthday"]).json()["conversation_id"]
    _booking(world, conversation_id=birthday, signed=True, date="2030-12-12")
    _booking(world, conversation_id=wedding, signed=False)

    assert _row(world, birthday)["label"]["stage"] == "booked"
    assert _row(world, wedding)["label"]["stage"] == "negotiation"


def test_the_booked_package_sets_the_category(world):
    db = world["db"]
    cake = Service(name="Cake", price=400.0, duration_minutes=60, vendor_id=world["caterer"].vendor_id,
                   experience="5 years", negotiable=True, category="cake")
    db.add(cake)
    db.commit()
    thread = _ask(world, world["wedding"]).json()["conversation_id"]
    booking = _booking(world, conversation_id=thread)
    booking.service_id = cake.service_id
    db.commit()
    conv = db.query(Conversation).filter(Conversation.conversation_id == thread).first()
    conv.booking_id = booking.booking_id
    db.commit()
    assert _row(world, thread)["vendor_category"] == "cake"


def test_deleting_an_event_keeps_its_chats(world):
    thread = _ask(world, world["birthday"]).json()["conversation_id"]
    res = client.delete(f"/events/{world['birthday'].event_id}", headers=make_auth_headers(world["host"]))
    assert res.status_code in (200, 204)
    row = _row(world, thread)
    assert row["event_id"] is None
    assert row["event_name"] is None
