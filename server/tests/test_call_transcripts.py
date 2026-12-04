"""Call recordings and transcripts (DECISIONS #63): uploads only for calls
both people agreed to record, transcription once both sides are in, lines in
the order they were said, audio deleted, retries on rate limits, and the
transcript cleared when a contract version is sent."""

from datetime import timedelta

import pytest

from app import config
from app.db.models import Call, CallConsent, CallRecordingChunk, CallTranscriptSegment
from app.services import call_transcription as ct
from tests.test_api import client, make_auth_headers
from tests.test_calls import _as, _inquire, _start, world  # noqa: F401 — world is a fixture

T0 = 1_800_000_000_000


@pytest.fixture
def store(monkeypatch):
    files: dict[str, bytes] = {}
    monkeypatch.setattr(ct, "_put", lambda path, data, ctype: files.__setitem__(path, data))
    monkeypatch.setattr(ct, "_get", lambda path: files[path])
    monkeypatch.setattr(ct, "_remove", lambda paths: [files.pop(p, None) for p in paths])
    monkeypatch.setattr(config, "GROQ_API_KEY", "groq-test")
    return files


class Reply:
    def __init__(self, status, body=None):
        self.status_code, self._body = status, body or {}

    def json(self):
        return self._body


def _groq(monkeypatch, by_audio):
    """Answers each side's audio with its own lines, keyed by the bytes sent."""
    calls = []

    def post(url, headers, files, data, timeout):
        audio = files["file"][1]
        calls.append(audio)
        answer = by_audio(audio)
        return answer if isinstance(answer, Reply) else Reply(200, {"segments": answer})

    monkeypatch.setattr(ct.httpx, "post", post)
    return calls


def _recorded_call(world, both_agree=True):
    _inquire(world)
    call_id = _start(world, consent=True).json()["call"]["call_id"]
    _as(world, "vendor_user", f"/calls/{call_id}/answer", {"consent": both_agree})
    return call_id


def _upload(world, who, call_id, seq, data=b"", final=False, started=T0, ctype="audio/webm"):
    files = {"file": ("piece.webm", data, ctype)} if data else None
    return client.post(
        f"/calls/{call_id}/chunks",
        data={"seq": str(seq), "started_at_ms": str(started), "final": "true" if final else "false"},
        files=files,
        headers=make_auth_headers(world[who]),
    )


def _call(world, call_id) -> Call:
    world["db"].expire_all()
    return world["db"].query(Call).filter(Call.call_id == call_id).first()


def test_an_unrecorded_call_takes_no_audio(world, store):
    call_id = _recorded_call(world, both_agree=False)
    assert _call(world, call_id).transcript_status == "none"
    assert _upload(world, "host", call_id, 0, b"audio").status_code == 409


def test_both_sides_are_transcribed_in_order_and_the_audio_deleted(world, store, monkeypatch):
    call_id = _recorded_call(world)
    assert _call(world, call_id).transcript_status == "pending"
    # The host started recording at T0, the vendor two seconds later.
    assert _upload(world, "host", call_id, 0, b"host-1").status_code == 200
    assert _upload(world, "host", call_id, 1, b"host-2", final=True).status_code == 200
    assert _upload(world, "vendor_user", call_id, 0, b"vendor-1", final=True, started=T0 + 2000).status_code == 200
    assert len(store) == 3

    sent = _groq(monkeypatch, lambda audio: (
        [{"start": 0.0, "end": 1.5, "text": " Can we do 150 guests?"}, {"start": 6.0, "end": 7.0, "text": " Great."}]
        if audio == b"host-1host-2"
        else [{"start": 1.0, "end": 3.0, "text": " Yes, 150 works."}]
    ))
    # Not before the call has ended.
    assert ct.transcribe_due(world["db"]) == 0
    _as(world, "host", f"/calls/{call_id}/end")
    assert ct.transcribe_due(world["db"]) == 1
    assert sorted(sent) == [b"host-1host-2", b"vendor-1"]

    call = _call(world, call_id)
    assert call.transcript_status == "done"
    # Next, contract findings for the thread (DECISIONS #64).
    assert call.findings_status == "pending"
    lines = world["db"].query(CallTranscriptSegment).filter(
        CallTranscriptSegment.call_id == call_id,
    ).order_by(CallTranscriptSegment.line).all()
    assert [(s.line, s.speaker_user_id, s.text, s.start_ms) for s in lines] == [
        (1, world["host"].user_id, "Can we do 150 guests?", 0),
        (2, world["vendor_user"].user_id, "Yes, 150 works.", 3000),
        (3, world["host"].user_id, "Great.", 6000),
    ]
    assert store == {}
    assert world["db"].query(CallRecordingChunk).filter(CallRecordingChunk.call_id == call_id).count() == 0
    # Neither app can read it.
    body = client.get(f"/calls/{call_id}", headers=make_auth_headers(world["host"])).json()
    assert "Can we do" not in str(body)
    # And the recording is closed.
    assert _upload(world, "host", call_id, 2, b"late").status_code == 409


def test_a_side_that_never_finishes_is_waited_for_a_few_minutes(world, store, monkeypatch):
    call_id = _recorded_call(world)
    _upload(world, "host", call_id, 0, b"host-1", final=True)
    _as(world, "host", f"/calls/{call_id}/end")
    _groq(monkeypatch, lambda audio: [{"start": 0, "end": 1, "text": "Hello"}])
    assert ct.transcribe_due(world["db"]) == 0
    call = _call(world, call_id)
    call.ended_at = call.ended_at - ct.WAIT_FOR_UPLOADS - timedelta(seconds=5)
    world["db"].commit()
    assert ct.transcribe_due(world["db"]) == 1
    assert _call(world, call_id).transcript_status == "done"


def test_rate_limits_back_off_and_eventually_give_up(world, store, monkeypatch):
    call_id = _recorded_call(world)
    _upload(world, "host", call_id, 0, b"host-1", final=True)
    _upload(world, "vendor_user", call_id, 0, b"vendor-1", final=True)
    _as(world, "host", f"/calls/{call_id}/end")
    _groq(monkeypatch, lambda audio: Reply(429))
    assert ct.transcribe_due(world["db"]) == 1
    call = _call(world, call_id)
    assert (call.transcript_status, call.transcript_attempts) == ("pending", 1)
    assert call.transcript_next_at is not None
    assert len(store) == 2
    # Not again until the back-off has passed.
    assert ct.transcribe_due(world["db"]) == 0
    call.transcript_attempts = ct.MAX_ATTEMPTS - 1
    call.transcript_next_at = None
    world["db"].commit()
    ct.transcribe_due(world["db"])
    assert _call(world, call_id).transcript_status == "failed"
    assert store == {}


def test_without_a_key_it_waits(world, store, monkeypatch):
    monkeypatch.setattr(config, "GROQ_API_KEY", None)
    call_id = _recorded_call(world)
    _upload(world, "host", call_id, 0, b"host-1", final=True)
    _upload(world, "vendor_user", call_id, 0, b"vendor-1", final=True)
    _as(world, "host", f"/calls/{call_id}/end")
    ct.transcribe_due(world["db"])
    call = _call(world, call_id)
    assert call.transcript_status == "pending" and call.transcript_next_at is not None


def test_uploads_are_checked(world, store):
    call_id = _recorded_call(world)
    assert _upload(world, "stranger", call_id, 0, b"x").status_code == 404
    assert _upload(world, "host", call_id, 0, b"x", ctype="image/png").status_code == 415
    assert _upload(world, "host", call_id, 0, b"x" * (ct.MAX_CHUNK_BYTES + 1)).status_code == 413
    # A final with no audio just says this side is done.
    assert _upload(world, "host", call_id, 0, final=True).json() == {"stored": False, "final": True}


def test_sending_a_contract_version_clears_the_thread(world, store, monkeypatch):
    call_id = _recorded_call(world)
    _upload(world, "host", call_id, 0, b"host-1", final=True)
    _upload(world, "vendor_user", call_id, 0, b"vendor-1", final=True)
    _as(world, "host", f"/calls/{call_id}/end")
    _groq(monkeypatch, lambda audio: [{"start": 0, "end": 1, "text": "Hello"}])
    ct.transcribe_due(world["db"])
    assert ct.forget_thread(world["conv"], world["db"]) == 1
    assert _call(world, call_id).transcript_status == "deleted"
    assert world["db"].query(CallTranscriptSegment).filter(CallTranscriptSegment.call_id == call_id).count() == 0


def test_deleting_a_thread_takes_its_calls(world, store):
    call_id = _recorded_call(world)
    _upload(world, "host", call_id, 0, b"host-1")
    db = world["db"]
    ct.delete_calls_in([world["conv"]], db)
    db.commit()
    assert db.query(Call).filter(Call.call_id == call_id).count() == 0
    assert db.query(CallConsent).filter(CallConsent.call_id == call_id).count() == 0
    assert store == {}


def test_calls_are_recorded_by_default_with_the_notice_version(world, store):
    _inquire(world)
    res = client.post(f"/conversations/{world['conv']}/calls", json={}, headers=make_auth_headers(world["host"]))
    call_id = res.json()["call"]["call_id"]
    assert _as(world, "vendor_user", f"/calls/{call_id}/answer").json()["call"]["recording"] is True
    versions = {c.consent_version for c in world["db"].query(CallConsent).filter(CallConsent.call_id == call_id)}
    assert versions == {config.CALL_CONSENT_VERSION}


def test_either_side_can_stop_recording_and_the_audio_goes(world, store):
    _inquire(world)
    call_id = _start(world).json()["call"]["call_id"]
    _as(world, "vendor_user", f"/calls/{call_id}/answer")
    up = client.post(
        f"/calls/{call_id}/chunks", data={"seq": "0", "final": "false", "started_at_ms": str(T0)},
        files={"file": ("a.webm", b"host-audio", "audio/webm")}, headers=make_auth_headers(world["host"]),
    )
    assert up.status_code == 200, up.text
    assert store

    res = _as(world, "vendor_user", f"/calls/{call_id}/stop-recording")
    assert res.status_code == 200 and res.json()["call"]["recording"] is False
    assert not store
    db = world["db"]
    db.expire_all()
    assert db.query(CallRecordingChunk).filter(CallRecordingChunk.call_id == call_id).count() == 0
    assert db.query(Call).filter(Call.call_id == call_id).first().transcript_status == "none"
    stopped = db.query(CallConsent).filter(CallConsent.call_id == call_id, CallConsent.user_id == world["vendor_user"].user_id).one()
    assert stopped.agreed is False
    assert any(p.get("event") == "recording_stopped" for _, p in world["frames"])
    # No more pieces, and a stranger can't stop anyone's recording.
    again = client.post(
        f"/calls/{call_id}/chunks", data={"seq": "1", "final": "false", "started_at_ms": str(T0)},
        files={"file": ("a.webm", b"more", "audio/webm")}, headers=make_auth_headers(world["host"]),
    )
    assert again.status_code == 409
    assert _as(world, "stranger", f"/calls/{call_id}/stop-recording").status_code == 404


def test_the_caller_can_opt_out_while_it_rings(world, store):
    _inquire(world)
    call_id = _start(world).json()["call"]["call_id"]
    assert _as(world, "host", f"/calls/{call_id}/stop-recording").status_code == 200
    assert _as(world, "vendor_user", f"/calls/{call_id}/answer").json()["call"]["recording"] is False
