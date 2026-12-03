"""Recordings and transcripts of calls (DECISIONS #63).

Each browser records only its own microphone and uploads it in pieces during
the call, so every line's speaker is exact. Once the call has ended and both
sides have finished uploading (or a few minutes have passed), a job sends each
side's audio to Groq's hosted Whisper, puts the two sides' lines in order, stores
them as numbered transcript segments, and deletes the audio.

Neither app ever receives a transcript. It exists to produce contract findings
(voice calls step 5), and it's deleted each time a contract version is sent in
the thread, with any audio still waiting.
"""

import logging
import os
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy.orm import Session

from app import config
from app.db.models import Call, CallConsent, CallFinding, CallRecordingChunk, CallTranscriptSegment
from app.services.call_service import CallError
from app.services.storage_service import StorageError, _storage_headers

logger = logging.getLogger(__name__)

# A piece is 30 seconds of compressed audio; this is far above that.
MAX_CHUNK_BYTES = 5 * 1024 * 1024
# Groq's free tier takes files up to 25 MB; a side longer than this is cut.
MAX_SIDE_BYTES = 24 * 1024 * 1024
# The last pieces can arrive just after hanging up.
UPLOAD_GRACE = timedelta(minutes=10)
# A side that never says it's finished (a closed tab) is waited for this long.
WAIT_FOR_UPLOADS = timedelta(minutes=3)
MAX_ATTEMPTS = 8
NO_KEY_RETRY = timedelta(minutes=10)
ALLOWED_TYPES = ("audio/webm", "audio/ogg", "audio/mp4", "audio/mpeg", "audio/wav")
GROQ_URL = "https://api.groq.com/openai/v1/audio/transcriptions"

# What a transcript can be waiting on or holding, so a contract send clears it.
LIVE_TRANSCRIPT = ("pending", "done", "failed")


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


# ── Storage (private bucket) ───────────────────────────────────────────


def _bucket_url() -> str:
    supabase_url = os.environ.get("SUPABASE_URL", "").rstrip("/")
    if not supabase_url:
        raise StorageError(500, "Server is not configured for file uploads (missing SUPABASE_URL)")
    return f"{supabase_url}/storage/v1/object/{config.CALL_AUDIO_BUCKET}"


def _put(path: str, data: bytes, content_type: str) -> None:
    headers = {**_storage_headers(), "Content-Type": content_type, "x-upsert": "true"}
    res = httpx.put(f"{_bucket_url()}/{path}", content=data, headers=headers, timeout=30)
    if res.status_code not in (200, 201):
        raise StorageError(502, f"Storage upload failed: {res.status_code}")


def _get(path: str) -> bytes:
    res = httpx.get(f"{_bucket_url()}/{path}", headers=_storage_headers(), timeout=60)
    if res.status_code != 200:
        raise StorageError(502, f"Storage download failed: {res.status_code}")
    return res.content


def _remove(paths: list[str]) -> None:
    """Best effort: a file left behind is private and is retried next time."""
    if not paths:
        return
    try:
        httpx.request(
            "DELETE", _bucket_url(), headers=_storage_headers(), json={"prefixes": paths}, timeout=30,
        )
    except Exception as exc:  # noqa: BLE001
        logger.warning("Couldn't delete call audio: %s", exc)


def _drop_audio(call: Call, db: Session) -> None:
    chunks = db.query(CallRecordingChunk).filter(CallRecordingChunk.call_id == call.call_id).all()
    _remove([c.storage_path for c in chunks])
    for c in chunks:
        db.delete(c)


# ── Uploads ────────────────────────────────────────────────────────────


def upload_chunk(
    *, call_id: str, user_id: str, seq: int, final: bool, started_at_ms: int,
    data: bytes, content_type: str, db: Session,
) -> dict:
    call = db.query(Call).filter(Call.call_id == call_id).first()
    if not call or user_id not in (call.caller_user_id, call.callee_user_id):
        raise CallError(404, "Call not found")
    if not call.recording:
        raise CallError(409, "This call isn't being recorded.")
    if call.status not in ("live", "ended"):
        raise CallError(409, f"This call is {call.status}.")
    if call.status == "ended" and call.ended_at and _now() - call.ended_at > UPLOAD_GRACE:
        raise CallError(409, "This call's recording is closed.")
    if call.transcript_status != "pending":
        raise CallError(409, "This call's recording is closed.")
    if seq < 0 or started_at_ms <= 0:
        raise CallError(422, "Bad recording piece.")
    if len(data) > MAX_CHUNK_BYTES:
        raise CallError(413, "That recording piece is too large.")
    base_type = (content_type or "").split(";")[0].strip().lower()
    if data and base_type not in ALLOWED_TYPES:
        raise CallError(415, "That isn't an audio recording.")

    if data:
        path = f"{call.call_id}/{user_id}/{seq:05d}"
        try:
            _put(path, data, base_type)
        except StorageError as exc:
            raise CallError(502, "Couldn't save the recording. It will be retried.") from exc
        chunk = db.query(CallRecordingChunk).filter(
            CallRecordingChunk.call_id == call.call_id,
            CallRecordingChunk.user_id == user_id,
            CallRecordingChunk.seq == seq,
        ).first() or CallRecordingChunk(call_id=call.call_id, user_id=user_id, seq=seq)
        chunk.started_at_ms = started_at_ms
        chunk.storage_path = path
        chunk.size_bytes = len(data)
        chunk.content_type = base_type
        chunk.created_at = _now()
        db.add(chunk)
    if final:
        if user_id == call.caller_user_id:
            call.caller_upload_done_at = _now()
        else:
            call.callee_upload_done_at = _now()
    db.commit()
    return {"stored": bool(data), "final": final}


# ── Transcribing ───────────────────────────────────────────────────────


def _ready(call: Call, now: datetime) -> bool:
    if call.status != "ended" or call.transcript_status != "pending" or not call.ended_at:
        return False
    if call.transcript_next_at and call.transcript_next_at > now:
        return False
    both_done = bool(call.caller_upload_done_at and call.callee_upload_done_at)
    return both_done or now - call.ended_at > WAIT_FOR_UPLOADS


class _Retry(Exception):
    """A failure worth trying again later: a rate limit, Groq down, the network."""


def _transcribe_side(audio: bytes, content_type: str) -> list[tuple[float, float, str]]:
    """(start s, end s, text) lines from Groq's Whisper."""
    try:
        res = httpx.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {config.GROQ_API_KEY}"},
            files={"file": ("call.webm", audio, content_type)},
            data={"model": config.GROQ_TRANSCRIBE_MODEL, "response_format": "verbose_json", "temperature": "0"},
            timeout=180,
        )
    except httpx.HTTPError as exc:
        raise _Retry(str(exc)) from exc
    if res.status_code == 429 or res.status_code >= 500:
        raise _Retry(f"Groq answered {res.status_code}")
    if res.status_code != 200:
        raise ValueError(f"Groq refused the audio ({res.status_code})")
    body = res.json()
    segments = body.get("segments")
    if isinstance(segments, list) and segments:
        return [
            (float(s.get("start") or 0), float(s.get("end") or 0), str(s.get("text") or "").strip())
            for s in segments
            if str(s.get("text") or "").strip()
        ]
    text = str(body.get("text") or "").strip()
    return [(0.0, 0.0, text)] if text else []


def transcribe_call(call: Call, db: Session) -> None:
    """One call's transcript: each side transcribed, the lines merged by when
    they were said, the audio deleted. Rate limits and outages back off and
    retry; anything else fails the transcript (and still deletes the audio)."""
    now = _now()
    if not config.GROQ_API_KEY:
        call.transcript_next_at = now + NO_KEY_RETRY
        db.commit()
        return
    chunks = db.query(CallRecordingChunk).filter(
        CallRecordingChunk.call_id == call.call_id,
    ).order_by(CallRecordingChunk.user_id, CallRecordingChunk.seq).all()
    if not chunks:
        call.transcript_status = "failed"
        db.commit()
        return

    sides: dict[str, list[CallRecordingChunk]] = {}
    for c in chunks:
        sides.setdefault(c.user_id, []).append(c)
    base = min(c.started_at_ms for c in chunks)
    lines: list[tuple[int, int, str, str]] = []
    try:
        for speaker, pieces in sides.items():
            audio = b"".join(_get(p.storage_path) for p in pieces)[:MAX_SIDE_BYTES]
            offset = min(p.started_at_ms for p in pieces) - base
            for start, end, text in _transcribe_side(audio, pieces[0].content_type):
                lines.append((offset + int(start * 1000), offset + int(end * 1000), speaker, text))
    except (_Retry, StorageError) as exc:
        call.transcript_attempts += 1
        if call.transcript_attempts >= MAX_ATTEMPTS:
            logger.warning("Giving up on call %s's transcript: %s", call.call_id, exc)
            call.transcript_status = "failed"
            _drop_audio(call, db)
        else:
            call.transcript_next_at = now + timedelta(minutes=min(2 ** call.transcript_attempts, 60))
        db.commit()
        return
    except Exception as exc:  # noqa: BLE001 — bad audio won't get better on retry
        logger.warning("Call %s couldn't be transcribed: %s", call.call_id, exc)
        call.transcript_status = "failed"
        _drop_audio(call, db)
        db.commit()
        return

    lines.sort(key=lambda line: (line[0], line[1]))
    for number, (start, end, speaker, text) in enumerate(lines, start=1):
        db.add(CallTranscriptSegment(
            call_id=call.call_id, line=number, speaker_user_id=speaker,
            start_ms=start, end_ms=max(end, start), text=text,
        ))
    call.transcript_status = "done"
    # Next: contract findings for the thread (call_findings, DECISIONS #64).
    call.findings_status = "pending"
    _drop_audio(call, db)
    db.commit()


def transcribe_due(db: Session) -> int:
    """The periodic job: every call whose recording is ready. How many ran."""
    now = _now()
    ran = 0
    for call in db.query(Call).filter(Call.transcript_status == "pending", Call.status == "ended").all():
        if _ready(call, now):
            transcribe_call(call, db)
            ran += 1
    return ran


# ── Forgetting ─────────────────────────────────────────────────────────


def forget_thread(conversation_id: str, db: Session) -> int:
    """A contract version was sent in this thread: delete its calls'
    transcripts, and any audio still waiting (DECISIONS #63). Calls made
    after this start over. Returns how many calls were cleared. Commits."""
    calls = db.query(Call).filter(
        Call.conversation_id == conversation_id, Call.transcript_status.in_(LIVE_TRANSCRIPT),
    ).all()
    for call in calls:
        _drop_audio(call, db)
        db.query(CallTranscriptSegment).filter(CallTranscriptSegment.call_id == call.call_id).delete(
            synchronize_session=False
        )
        call.transcript_status = "deleted"
        call.findings_status = "none"
    db.query(CallFinding).filter(CallFinding.conversation_id == conversation_id).delete(synchronize_session=False)
    db.commit()
    return len(calls)


def delete_calls_in(conversation_ids: list[str], db: Session) -> None:
    """Before conversations are deleted (a plan or an account going): their
    calls and everything under them. Doesn't commit."""
    if not conversation_ids:
        return
    db.query(CallFinding).filter(CallFinding.conversation_id.in_(conversation_ids)).delete(synchronize_session=False)
    calls = db.query(Call).filter(Call.conversation_id.in_(conversation_ids)).all()
    for call in calls:
        _drop_audio(call, db)
    ids = [c.call_id for c in calls]
    if ids:
        db.query(CallTranscriptSegment).filter(CallTranscriptSegment.call_id.in_(ids)).delete(synchronize_session=False)
        db.query(CallConsent).filter(CallConsent.call_id.in_(ids)).delete(synchronize_session=False)
        db.query(Call).filter(Call.call_id.in_(ids)).delete(synchronize_session=False)
    db.flush()
