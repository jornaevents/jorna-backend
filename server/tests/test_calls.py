"""Audio calls in a vendor–client chat (DECISIONS #62): who may call, ringing,
answering with each person's answer to recording, hanging up, missed calls,
the connection setup relayed on the socket, and TURN credentials."""

import uuid
from datetime import datetime, timedelta
from unittest.mock import AsyncMock

import pytest

from app import config
from app.db.models import Call, CallConsent, Conversation, GroupMessage, Lead, User, Vendor
from app.services import call_service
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


@pytest.fixture
def world(monkeypatch):
    monkeypatch.setattr(config, "CALLS_ENABLED", True)
    monkeypatch.setattr(config, "CLOUDFLARE_TURN_KEY_ID", None)
    monkeypatch.setattr(config, "CLOUDFLARE_TURN_API_TOKEN", None)
    monkeypatch.setattr(config, "TURN_URLS", [])
    monkeypatch.setattr(config, "TURN_USERNAME", None)
    monkeypatch.setattr(config, "TURN_CREDENTIAL", None)
    pushes = []
    monkeypatch.setattr(
        "app.utils.notifications.send_push_to_user",
        lambda user, title, body, data=None, **kw: pushes.append((user.user_id, title, data)),
    )
    frames = []

    async def capture(conversation_id, payload):
        frames.append((conversation_id, payload))

    monkeypatch.setattr("app.routers.calls.manager.broadcast", AsyncMock(side_effect=capture))

    db = TestingSessionLocal()
    uid = str(uuid.uuid4())[:8]
    host = _user(db, "callhost", uid)
    stranger = _user(db, "callstranger", uid)
    vendor_user = _user(db, "callvendor", uid)
    vendor = Vendor(user_id=vendor_user.user_id, bio="Photos", rating=4.9, num_events=3)
    db.add(vendor)
    db.commit()
    db.refresh(vendor)
    asked = client.post(
        "/conversations/enquiry",
        json={"vendor_id": vendor.vendor_id, "content": "Are you free in May?"},
        headers=make_auth_headers(host),
    )
    conv_id = asked.json()["conversation_id"]
    yield {
        "db": db, "host": host, "stranger": stranger, "vendor_user": vendor_user, "vendor": vendor,
        "conv": conv_id, "pushes": pushes, "frames": frames,
    }
    db.close()


def _inquire(world):
    now = datetime.utcnow()
    world["db"].add(Lead(
        vendor_id=world["vendor"].vendor_id, name="Host", status="new", source="inquiry_form",
        conversation_id=world["conv"], user_id=world["host"].user_id, created_at=now, updated_at=now,
    ))
    world["db"].commit()


def _start(world, who="host", consent=True):
    return client.post(
        f"/conversations/{world['conv']}/calls", json={"consent": consent},
        headers=make_auth_headers(world[who]),
    )


def _as(world, who, path, body=None):
    return client.post(path, json=body or {}, headers=make_auth_headers(world[who]))


def test_calls_are_off_without_the_flag(world, monkeypatch):
    monkeypatch.setattr(config, "CALLS_ENABLED", False)
    _inquire(world)
    assert _start(world).status_code == 404


def test_no_call_before_the_client_sends_the_inquiry(world):
    res = _start(world)
    assert res.status_code == 409
    assert "inquiry" in res.json()["detail"]


def test_starting_rings_the_vendor_with_a_card_and_a_push(world):
    _inquire(world)
    res = _start(world)
    assert res.status_code == 201, res.text
    body = res.json()
    assert body["call"]["status"] == "ringing"
    assert body["call"]["callee_user_id"] == world["vendor_user"].user_id
    assert body["ice_servers"] == [call_service.STUN]
    assert body["message"]["kind"] == "call"
    assert body["message"]["meta"]["call_id"] == body["call"]["call_id"]
    assert world["pushes"][0][0] == world["vendor_user"].user_id
    events = [p for _, p in world["frames"] if p.get("type") == "call"]
    assert events[-1]["event"] == "ringing"
    # One call at a time per chat.
    assert _start(world, "vendor_user").status_code == 409


def test_answering_records_only_when_both_agree(world):
    _inquire(world)
    call_id = _start(world, consent=True).json()["call"]["call_id"]
    # The caller can't answer their own call.
    assert _as(world, "host", f"/calls/{call_id}/answer", {"consent": True}).status_code == 403
    res = _as(world, "vendor_user", f"/calls/{call_id}/answer", {"consent": True})
    assert res.status_code == 200, res.text
    assert res.json()["call"]["status"] == "live"
    assert res.json()["call"]["recording"] is True
    db = world["db"]
    db.expire_all()
    assert db.query(CallConsent).filter(CallConsent.call_id == call_id).count() == 2
    card = db.query(GroupMessage).filter(GroupMessage.message_id == res.json()["call"]["message_id"]).first()
    assert card.content == "Voice call in progress"


@pytest.mark.parametrize("caller_ok,callee_ok", [(True, False), (False, True)])
def test_either_decline_means_no_recording(world, caller_ok, callee_ok):
    _inquire(world)
    call_id = _start(world, consent=caller_ok).json()["call"]["call_id"]
    res = _as(world, "vendor_user", f"/calls/{call_id}/answer", {"consent": callee_ok})
    assert res.json()["call"]["status"] == "live"
    assert res.json()["call"]["recording"] is False


def test_declining_and_hanging_up_update_the_card(world):
    _inquire(world)
    call_id = _start(world).json()["call"]["call_id"]
    res = _as(world, "vendor_user", f"/calls/{call_id}/decline")
    assert res.json()["call"]["status"] == "declined"
    db = world["db"]
    db.expire_all()
    assert db.query(GroupMessage).filter(GroupMessage.message_id == res.json()["call"]["message_id"]).first().content == "Declined call"

    # The caller hangs up while it still rings: the vendor missed it.
    call_id = _start(world).json()["call"]["call_id"]
    assert _as(world, "host", f"/calls/{call_id}/end").json()["call"]["status"] == "missed"

    # A live call ends with its length on the card.
    call_id = _start(world).json()["call"]["call_id"]
    _as(world, "vendor_user", f"/calls/{call_id}/answer", {"consent": True})
    ended = _as(world, "vendor_user", f"/calls/{call_id}/end").json()["call"]
    assert ended["status"] == "ended" and ended["duration_seconds"] is not None
    db.expire_all()
    assert db.query(GroupMessage).filter(GroupMessage.message_id == ended["message_id"]).first().content.startswith("Voice call ·")


def test_an_unanswered_call_is_missed_after_a_minute(world):
    _inquire(world)
    call_id = _start(world).json()["call"]["call_id"]
    db = world["db"]
    call = db.query(Call).filter(Call.call_id == call_id).first()
    call.created_at = call.created_at - timedelta(seconds=call_service.RING_SECONDS + 5)
    db.commit()
    changed = call_service.sweep(db)
    assert [c for c, _ in changed] == [world["conv"]]
    db.expire_all()
    assert db.query(Call).filter(Call.call_id == call_id).first().status == "missed"
    assert _as(world, "vendor_user", f"/calls/{call_id}/answer", {"consent": True}).status_code == 409


def test_connection_setup_is_relayed_to_the_chat(world):
    _inquire(world)
    call_id = _start(world).json()["call"]["call_id"]
    offer = {"type": "offer", "sdp": "v=0..."}
    assert _as(world, "host", f"/calls/{call_id}/signal", {"data": offer}).json() == {"relayed": True}
    signal = [p for _, p in world["frames"] if p.get("type") == "call_signal"][-1]
    assert signal == {"type": "call_signal", "call_id": call_id, "from_user_id": world["host"].user_id, "data": offer}
    # Someone not on the call can't see or use it.
    assert _as(world, "stranger", f"/calls/{call_id}/signal", {"data": offer}).status_code == 404
    assert _as(world, "host", f"/calls/{call_id}/signal", {"data": {"x": "y" * 70_000}}).status_code == 413
    _as(world, "host", f"/calls/{call_id}/end")
    assert _as(world, "host", f"/calls/{call_id}/signal", {"data": offer}).status_code == 409


def test_a_chat_opened_mid_call_finds_it(world):
    _inquire(world)
    headers = make_auth_headers(world["vendor_user"])
    assert client.get(f"/conversations/{world['conv']}/calls/active", headers=headers).json() == {"call": None}
    call_id = _start(world).json()["call"]["call_id"]
    assert client.get(f"/conversations/{world['conv']}/calls/active", headers=headers).json()["call"]["call_id"] == call_id
    assert client.get(
        f"/conversations/{world['conv']}/calls/active", headers=make_auth_headers(world["stranger"]),
    ).status_code == 403


def test_a_plan_group_chat_has_no_calls(world):
    db = world["db"]
    group = Conversation(subject_type="bundle", type="all_parties", name="Plan", created_at=datetime.utcnow())
    db.add(group)
    db.commit()
    from app.db.models import ConversationMember
    db.add(ConversationMember(conversation_id=group.conversation_id, user_id=world["host"].user_id, joined_at=datetime.utcnow()))
    db.commit()
    res = client.post(
        f"/conversations/{group.conversation_id}/calls", json={"consent": True}, headers=make_auth_headers(world["host"]),
    )
    assert res.status_code == 400


def test_turn_credentials_when_a_key_is_set(world, monkeypatch):
    monkeypatch.setattr(config, "CLOUDFLARE_TURN_KEY_ID", "key-1")
    monkeypatch.setattr(config, "CLOUDFLARE_TURN_API_TOKEN", "token-1")
    seen = {}

    class Reply:
        def raise_for_status(self):
            pass

        def json(self):
            return {"iceServers": [{"urls": ["turn:turn.cloudflare.com:3478"], "username": "u", "credential": "c"}]}

    def fake_post(url, headers, json, timeout):
        seen.update(url=url, auth=headers["Authorization"], ttl=json["ttl"])
        return Reply()

    monkeypatch.setattr(call_service.httpx, "post", fake_post)
    servers = call_service.ice_servers()
    assert servers[0]["urls"] == ["turn:turn.cloudflare.com:3478"]
    assert seen["url"].endswith("/turn/keys/key-1/credentials/generate-ice-servers")
    assert seen["auth"] == "Bearer token-1"

    def broken(*a, **k):
        raise RuntimeError("down")

    monkeypatch.setattr(call_service.httpx, "post", broken)
    assert call_service.ice_servers() == [call_service.STUN]


def test_a_ringing_call_shows_for_the_person_called_anywhere(world):
    _inquire(world)
    call_id = _start(world).json()["call"]["call_id"]
    mine = client.get("/calls/incoming", headers=make_auth_headers(world["vendor_user"])).json()["calls"]
    assert [c["call_id"] for c in mine] == [call_id]
    assert mine[0]["caller_name"]
    # Not for the caller, and gone once answered.
    assert client.get("/calls/incoming", headers=make_auth_headers(world["host"])).json() == {"calls": []}
    _as(world, "vendor_user", f"/calls/{call_id}/answer", {"consent": False})
    assert client.get("/calls/incoming", headers=make_auth_headers(world["vendor_user"])).json() == {"calls": []}


def test_a_fixed_relay_when_no_cloudflare_key(world, monkeypatch):
    assert call_service.ice_servers() == [call_service.STUN]
    monkeypatch.setattr(config, "TURN_URLS", ["turn:relay.example.com:3478", "turns:relay.example.com:443"])
    monkeypatch.setattr(config, "TURN_USERNAME", "user-1")
    monkeypatch.setattr(config, "TURN_CREDENTIAL", "pass-1")
    assert call_service.ice_servers() == [
        call_service.STUN,
        {"urls": ["turn:relay.example.com:3478", "turns:relay.example.com:443"], "username": "user-1", "credential": "pass-1"},
    ]
    # Half-set is no relay, not a broken one.
    monkeypatch.setattr(config, "TURN_CREDENTIAL", None)
    assert call_service.ice_servers() == [call_service.STUN]


def test_an_answered_call_that_never_connects_ends_and_frees_the_chat(world):
    _inquire(world)
    call_id = _start(world).json()["call"]["call_id"]
    _as(world, "vendor_user", f"/calls/{call_id}/answer", {"consent": True})
    db = world["db"]
    call = db.query(Call).filter(Call.call_id == call_id).first()
    call.answered_at = call.answered_at - call_service.NEVER_CONNECTED - timedelta(seconds=5)
    db.commit()
    # A new call clears the stuck one instead of being refused.
    res = _start(world)
    assert res.status_code == 201, res.text
    db.expire_all()
    assert db.query(Call).filter(Call.call_id == call_id).first().status == "ended"


def test_a_connected_call_stays_live(world):
    _inquire(world)
    call_id = _start(world).json()["call"]["call_id"]
    _as(world, "vendor_user", f"/calls/{call_id}/answer", {"consent": True})
    res = _as(world, "host", f"/calls/{call_id}/connected")
    assert res.status_code == 200 and res.json()["call"]["connected_at"]
    assert _as(world, "stranger", f"/calls/{call_id}/connected").status_code == 404
    db = world["db"]
    call = db.query(Call).filter(Call.call_id == call_id).first()
    call.answered_at = call.answered_at - call_service.NEVER_CONNECTED - timedelta(seconds=5)
    db.commit()
    assert call_service.sweep(db) == []
    db.expire_all()
    assert db.query(Call).filter(Call.call_id == call_id).first().status == "live"
