"""Audio calls in a vendor–client chat (DECISIONS #62).

The audio goes browser to browser over WebRTC. The server's part is small:
check who may call whom, keep a record of each call and of each person's
answer to recording, ring the other person (a card in the thread and a push
notification), relay the connection setup over the conversation's socket, and
hand out short-lived TURN credentials for networks that block a direct link.

Every function returns what it answers plus the frames the router broadcasts
on the conversation's socket, so the socket stays the router's business, as it
is for messages.
"""

import json
import logging
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy.orm import Session

from app import config
from app.db.models import Call, CallConsent, Conversation, ConversationMember, GroupMessage, User, Vendor
from app.services.conversation_service import (
    SUBJECT_BOOKING,
    SUBJECT_ENQUIRY,
    _assert_not_blocked,
    _message_dict,
    _with_inquiry,
    send_group_message,
)
from app.services.names import vendor_user_display_name

logger = logging.getLogger(__name__)

# Unanswered this long, a call is missed.
RING_SECONDS = 60
# A call nobody hung up (both tabs closed mid-call) is ended after this.
MAX_CALL = timedelta(hours=4)
# Answered, but the browsers never reported the audio connected (they couldn't
# reach each other, or a tab closed mid-setup): ended after this, so the chat
# isn't blocked for MAX_CALL (DECISIONS #66). The apps give up after 30s.
NEVER_CONNECTED = timedelta(minutes=2)
# Connection setup is small: an offer, an answer, ICE candidates.
MAX_SIGNAL_BYTES = 64 * 1024
# How long a call's TURN credentials last; a call outlives MAX_CALL rarely.
TURN_TTL_SECONDS = 4 * 60 * 60
STUN = {"urls": ["stun:stun.cloudflare.com:3478"]}

ACTIVE = ("ringing", "live")
KIND_CALL = "call"


class CallError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── Who may call ───────────────────────────────────────────────────────


def _parties(conv: Conversation, db: Session) -> tuple[str, str]:
    """(client user id, vendor user id) of a two-person vendor–client thread."""
    if conv.subject_type not in (SUBJECT_BOOKING, SUBJECT_ENQUIRY) or not conv.vendor_id or not conv.client_user_id:
        raise CallError(400, "Calls are only for a chat between a client and a vendor.")
    vendor = db.query(Vendor).filter(Vendor.vendor_id == conv.vendor_id).first()
    if not vendor or not vendor.user_id:
        raise CallError(400, "Calls are only for a chat between a client and a vendor.")
    members = {
        uid for (uid,) in db.query(ConversationMember.user_id).filter(
            ConversationMember.conversation_id == conv.conversation_id
        ).all()
    }
    if conv.client_user_id not in members or vendor.user_id not in members:
        raise CallError(400, "Both of you need to be in this chat to call.")
    return conv.client_user_id, vendor.user_id


def _call_for(call_id: str, user_id: str, db: Session) -> Call:
    call = db.query(Call).filter(Call.call_id == call_id).first()
    if not call or user_id not in (call.caller_user_id, call.callee_user_id):
        raise CallError(404, "Call not found")
    return call


# ── What the call looks like ───────────────────────────────────────────


def _duration(call: Call) -> int | None:
    if call.answered_at and call.ended_at:
        return max(0, int((call.ended_at - call.answered_at).total_seconds()))
    return None


def call_dict(call: Call) -> dict:
    return {
        "call_id": call.call_id,
        "conversation_id": call.conversation_id,
        "caller_user_id": call.caller_user_id,
        "callee_user_id": call.callee_user_id,
        "status": call.status,
        "recording": call.recording,
        "message_id": call.message_id,
        "created_at": call.created_at.isoformat(),
        "answered_at": call.answered_at.isoformat() if call.answered_at else None,
        "connected_at": call.connected_at.isoformat() if call.connected_at else None,
        "ended_at": call.ended_at.isoformat() if call.ended_at else None,
        "duration_seconds": _duration(call),
    }


def _card_text(call: Call, caller_name: str) -> str:
    if call.status == "ringing":
        return f"{caller_name} is calling"
    if call.status == "live":
        return "Voice call in progress"
    if call.status == "declined":
        return "Declined call"
    if call.status == "missed":
        return "Missed call"
    seconds = _duration(call) or 0
    minutes = round(seconds / 60)
    return "Voice call · less than a minute" if minutes < 1 else f"Voice call · {minutes} min"


def _card_meta(call: Call) -> dict:
    return {
        "call_id": call.call_id,
        "status": call.status,
        "recording": call.recording,
        "duration_seconds": _duration(call),
    }


def _refresh_card(call: Call, db: Session) -> dict | None:
    """Bring the thread's call card up to date; returns it, to broadcast."""
    if not call.message_id:
        return None
    msg = db.query(GroupMessage).filter(GroupMessage.message_id == call.message_id).first()
    if not msg:
        return None
    caller = db.query(User).filter(User.user_id == call.caller_user_id).first()
    msg.content = _card_text(call, vendor_user_display_name(caller, "Someone"))
    msg.meta = _card_meta(call)
    db.commit()
    db.refresh(msg)
    return _message_dict(msg, caller, [])


def _frames(call: Call, event: str, card: dict | None) -> list[dict]:
    frames = [card] if card else []
    frames.append({"type": "call", "event": event, "call": call_dict(call)})
    return frames


def _expire(call: Call, db: Session) -> list[dict]:
    """End a call that has rung or run too long. Frames if it changed."""
    now = _now()
    if call.status == "ringing" and now - call.created_at > timedelta(seconds=RING_SECONDS):
        call.status, call.ended_at = "missed", now
    elif call.status == "live" and call.answered_at and now - call.answered_at > MAX_CALL:
        call.status, call.ended_at = "ended", now
    elif (
        call.status == "live" and call.answered_at and not call.connected_at
        and now - call.answered_at > NEVER_CONNECTED
    ):
        call.status, call.ended_at = "ended", now
    else:
        return []
    db.commit()
    return _frames(call, call.status, _refresh_card(call, db))


# ── TURN ───────────────────────────────────────────────────────────────


def _fixed_turn() -> list[dict]:
    """A relay with a fixed username and password (TURN_URLS etc.), if set."""
    if not (config.TURN_URLS and config.TURN_USERNAME and config.TURN_CREDENTIAL):
        return []
    return [{"urls": list(config.TURN_URLS), "username": config.TURN_USERNAME, "credential": config.TURN_CREDENTIAL}]


def ice_servers() -> list[dict]:
    """STUN always, plus a TURN relay when one is set: Cloudflare (short-lived
    credentials per call) or else a fixed relay. A Cloudflare failure falls
    back to the fixed relay or STUN rather than failing the call: most
    networks connect directly."""
    if not (config.CLOUDFLARE_TURN_KEY_ID and config.CLOUDFLARE_TURN_API_TOKEN):
        return [STUN, *_fixed_turn()]
    url = (
        "https://rtc.live.cloudflare.com/v1/turn/keys/"
        f"{config.CLOUDFLARE_TURN_KEY_ID}/credentials/generate-ice-servers"
    )
    try:
        res = httpx.post(
            url,
            headers={"Authorization": f"Bearer {config.CLOUDFLARE_TURN_API_TOKEN}"},
            json={"ttl": TURN_TTL_SECONDS},
            timeout=5.0,
        )
        res.raise_for_status()
        servers = res.json().get("iceServers")
        if isinstance(servers, dict):
            servers = [servers]
        if isinstance(servers, list) and servers:
            return servers
        logger.warning("Cloudflare TURN answered without iceServers")
    except Exception as exc:  # noqa: BLE001 — STUN alone still connects most calls
        logger.warning("Couldn't get TURN credentials: %s", exc)
    return [STUN, *_fixed_turn()]


# ── Calling ────────────────────────────────────────────────────────────


def _record_consent(call: Call, user_id: str, agreed: bool, db: Session) -> None:
    """One row per person per call: a later opt-out updates it."""
    row = db.query(CallConsent).filter(CallConsent.call_id == call.call_id, CallConsent.user_id == user_id).first()
    if row:
        row.agreed, row.consent_version, row.created_at = bool(agreed), config.CALL_CONSENT_VERSION, _now()
    else:
        db.add(CallConsent(
            call_id=call.call_id, user_id=user_id, agreed=bool(agreed),
            consent_version=config.CALL_CONSENT_VERSION, created_at=_now(),
        ))


def active_call(*, conversation_id: str, caller_user_id: str, db: Session) -> tuple[dict | None, list[dict]]:
    """The thread's ringing or live call, if any — for a chat opened while one
    is going, so it can show the ringing card or rejoin."""
    conv = db.query(Conversation).filter(Conversation.conversation_id == conversation_id).first()
    if not conv:
        raise CallError(404, "Conversation not found")
    member = db.query(ConversationMember).filter(
        ConversationMember.conversation_id == conversation_id,
        ConversationMember.user_id == caller_user_id,
    ).first()
    if not member:
        raise CallError(403, "Not a member of this conversation")
    frames: list[dict] = []
    for call in db.query(Call).filter(Call.conversation_id == conversation_id, Call.status.in_(ACTIVE)).all():
        frames += _expire(call, db)
    call = db.query(Call).filter(
        Call.conversation_id == conversation_id, Call.status.in_(ACTIVE)
    ).order_by(Call.created_at.desc()).first()
    return (call_dict(call) if call else None), frames


def start_call(*, conversation_id: str, caller_user_id: str, consent: bool, db: Session) -> tuple[dict, list[dict]]:
    conv = db.query(Conversation).filter(Conversation.conversation_id == conversation_id).first()
    if not conv:
        raise CallError(404, "Conversation not found")
    client_id, vendor_user_id = _parties(conv, db)
    if caller_user_id not in (client_id, vendor_user_id):
        raise CallError(403, "Not a member of this conversation")
    callee_id = vendor_user_id if caller_user_id == client_id else client_id
    try:
        _assert_not_blocked(client_id, vendor_user_id, db)
    except Exception as exc:  # ConversationError
        raise CallError(403, "You can't call this person.") from exc
    # Every contract starts from the client's inquiry (DECISIONS #54), and so
    # does calling: before it, a vendor could ring a stranger who only asked a
    # question.
    if conversation_id not in _with_inquiry([conversation_id], db):
        raise CallError(409, "Calls open once the client has sent the inquiry form.")

    frames: list[dict] = []
    for stale in db.query(Call).filter(Call.conversation_id == conversation_id, Call.status.in_(ACTIVE)).all():
        frames += _expire(stale, db)
    if db.query(Call).filter(Call.conversation_id == conversation_id, Call.status.in_(ACTIVE)).first():
        raise CallError(409, "There's already a call in this chat.")

    call = Call(
        conversation_id=conversation_id, caller_user_id=caller_user_id, callee_user_id=callee_id,
        status="ringing", recording=False, created_at=_now(),
    )
    db.add(call)
    db.flush()
    _record_consent(call, caller_user_id, consent, db)
    db.commit()

    caller = db.query(User).filter(User.user_id == caller_user_id).first()
    caller_name = vendor_user_display_name(caller, "Someone")
    card = send_group_message(
        conversation_id=conversation_id,
        content=_card_text(call, caller_name),
        caller_user_id=caller_user_id,
        db=db,
        kind=KIND_CALL,
        meta=_card_meta(call),
        skip_limits=True,
    )
    call.message_id = card["message_id"]
    db.commit()

    callee = db.query(User).filter(User.user_id == callee_id).first()
    if callee:
        try:
            from app.utils.notifications import send_push_to_user
            send_push_to_user(
                callee, f"{caller_name} is calling", "Open the chat to answer.",
                {"type": "call", "conversation_id": conversation_id, "call_id": call.call_id},
                db=db,
            )
        except Exception as exc:  # noqa: BLE001 — the card in the thread still rings
            logger.warning("Call push failed: %s", exc)

    frames += [card, {"type": "call", "event": "ringing", "call": call_dict(call)}]
    return {"call": call_dict(call), "ice_servers": ice_servers(), "message": card}, frames


def answer_call(*, call_id: str, user_id: str, consent: bool, db: Session) -> tuple[dict, list[dict]]:
    call = _call_for(call_id, user_id, db)
    frames = _expire(call, db)
    if user_id != call.callee_user_id:
        raise CallError(403, "Only the person being called can answer.")
    if call.status != "ringing":
        raise CallError(409, f"This call is {call.status}.")
    _record_consent(call, user_id, consent, db)
    caller_agreed = db.query(CallConsent.agreed).filter(
        CallConsent.call_id == call.call_id, CallConsent.user_id == call.caller_user_id,
    ).scalar()
    # Recorded unless either opted out (DECISIONS #68).
    call.recording = bool(caller_agreed) and bool(consent)
    # Recorded calls wait for both sides' audio, then are transcribed
    # (call_transcription, DECISIONS #63).
    call.transcript_status = "pending" if call.recording else "none"
    call.status, call.answered_at = "live", _now()
    db.commit()
    frames += _frames(call, "accepted", _refresh_card(call, db))
    return {"call": call_dict(call), "ice_servers": ice_servers()}, frames


def decline_call(*, call_id: str, user_id: str, db: Session) -> tuple[dict, list[dict]]:
    call = _call_for(call_id, user_id, db)
    frames = _expire(call, db)
    if user_id != call.callee_user_id:
        raise CallError(403, "Only the person being called can decline.")
    if call.status != "ringing":
        raise CallError(409, f"This call is {call.status}.")
    call.status, call.ended_at, call.ended_by_user_id = "declined", _now(), user_id
    db.commit()
    frames += _frames(call, "declined", _refresh_card(call, db))
    return {"call": call_dict(call)}, frames


def end_call(*, call_id: str, user_id: str, db: Session) -> tuple[dict, list[dict]]:
    """Hang up. Either side; hanging up while it still rings leaves it missed."""
    call = _call_for(call_id, user_id, db)
    frames = _expire(call, db)
    if call.status not in ACTIVE:
        return {"call": call_dict(call)}, frames
    call.status = "ended" if call.status == "live" else "missed"
    call.ended_at, call.ended_by_user_id = _now(), user_id
    db.commit()
    frames += _frames(call, call.status, _refresh_card(call, db))
    return {"call": call_dict(call)}, frames


def mark_connected(*, call_id: str, user_id: str, db: Session) -> tuple[dict, list[dict]]:
    """A browser's audio connected. Recorded once; a call that never gets
    here is ended after NEVER_CONNECTED."""
    call = _call_for(call_id, user_id, db)
    frames = _expire(call, db)
    if call.status == "live" and not call.connected_at:
        call.connected_at = _now()
        db.commit()
    return {"call": call_dict(call)}, frames


def stop_recording(*, call_id: str, user_id: str, db: Session) -> tuple[dict, list[dict]]:
    """Either person opts out (DECISIONS #68), while it rings or runs. The call
    goes on unrecorded; audio already uploaded is deleted and there's no
    transcript. Recording never restarts for this call."""
    from app.services.call_transcription import _drop_audio

    call = _call_for(call_id, user_id, db)
    frames = _expire(call, db)
    if call.status not in ACTIVE:
        raise CallError(409, f"This call is {call.status}.")
    _record_consent(call, user_id, False, db)
    call.recording = False
    call.transcript_status = "none"
    call.caller_upload_done_at = call.callee_upload_done_at = None
    db.flush()
    _drop_audio(call, db)
    db.commit()
    frames += [{"type": "call", "event": "recording_stopped", "call": call_dict(call)}]
    return {"call": call_dict(call)}, frames


def relay_signal(*, call_id: str, user_id: str, data: dict, db: Session) -> list[dict]:
    """An offer, answer or ICE candidate, passed to the other browser on the
    conversation's socket. The server doesn't read it."""
    call = _call_for(call_id, user_id, db)
    if call.status not in ACTIVE:
        raise CallError(409, f"This call is {call.status}.")
    if len(json.dumps(data)) > MAX_SIGNAL_BYTES:
        raise CallError(413, "That's too large to relay.")
    return [{"type": "call_signal", "call_id": call.call_id, "from_user_id": user_id, "data": data}]


def get_call(*, call_id: str, user_id: str, db: Session) -> tuple[dict, list[dict]]:
    call = _call_for(call_id, user_id, db)
    frames = _expire(call, db)
    return call_dict(call), frames


def incoming_calls(*, user_id: str, db: Session) -> tuple[list[dict], list[tuple[str, list[dict]]]]:
    """Calls ringing for this person, wherever they are in the app. Web push
    is off in production, so this is how a phone or laptop not on the chat
    hears a call: the apps ask every few seconds. Each comes with who's
    calling, to show without another request."""
    expired: list[tuple[str, list[dict]]] = []
    out = []
    for call in db.query(Call).filter(Call.callee_user_id == user_id, Call.status == "ringing").all():
        frames = _expire(call, db)
        if frames:
            expired.append((call.conversation_id, frames))
            continue
        caller = db.query(User).filter(User.user_id == call.caller_user_id).first()
        out.append({**call_dict(call), "caller_name": vendor_user_display_name(caller, "Someone")})
    return out, expired


def sweep(db: Session) -> list[tuple[str, list[dict]]]:
    """Missed and abandoned calls, for the periodic task: (conversation, frames)."""
    out: list[tuple[str, list[dict]]] = []
    for call in db.query(Call).filter(Call.status.in_(ACTIVE)).all():
        frames = _expire(call, db)
        if frames:
            out.append((call.conversation_id, frames))
    return out
