"""Audio calls in a vendor–client chat (DECISIONS #62).

The rules are in call_service; here the HTTP shape, the feature flag, and the
conversation socket, which carries the ringing, the answer and the connection
setup to whoever has the chat open.
"""

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app import config
from app.db.database import get_db
from app.dependencies import get_current_user
from app.services import call_findings, call_service, call_transcription
from app.services.call_service import CallError
from app.services.ws_manager import manager

router = APIRouter(tags=["calls"])


class StartCallRequest(BaseModel):
    # Recording is the default (DECISIONS #68): the Terms say calls are
    # recorded and every call shows a notice. False opts out.
    consent: bool = True


class AnswerCallRequest(BaseModel):
    consent: bool = True


class SignalRequest(BaseModel):
    # An SDP offer or answer, or an ICE candidate. Passed on as it is.
    data: dict


def _enabled() -> None:
    if not config.CALLS_ENABLED:
        raise HTTPException(status_code=404, detail="Calls aren't available yet.")


async def _run(fn, **kwargs):
    try:
        result, frames = await run_in_threadpool(fn, **kwargs)
    except CallError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    target = result["call"]["conversation_id"]
    for frame in frames:
        await manager.broadcast(target, frame)
    return result


@router.post("/conversations/{conversation_id}/calls", summary="Start a call", status_code=201)
async def start_call_route(
    conversation_id: str,
    body: StartCallRequest,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Ring the other person in this vendor–client chat. Only once the client
    has sent the inquiry form; one ringing or live call per chat. Returns the
    call, ICE servers for the connection, and the call card posted in the thread."""
    _enabled()
    return await _run(
        call_service.start_call,
        conversation_id=conversation_id, caller_user_id=current_user.user_id, consent=body.consent, db=db,
    )


@router.get("/conversations/{conversation_id}/calls/active", summary="The chat's current call")
async def active_call_route(
    conversation_id: str,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The ringing or live call in this chat, or null."""
    _enabled()
    try:
        call, frames = await run_in_threadpool(
            call_service.active_call, conversation_id=conversation_id, caller_user_id=current_user.user_id, db=db,
        )
    except CallError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    for frame in frames:
        await manager.broadcast(conversation_id, frame)
    return {"call": call}


@router.get("/calls/incoming", summary="Calls ringing for me")
async def incoming_calls_route(current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Calls ringing for the signed-in person in any of their chats, with the
    caller's name. The apps poll this so a call rings on any page."""
    _enabled()
    calls, expired = await run_in_threadpool(call_service.incoming_calls, user_id=current_user.user_id, db=db)
    for conversation_id, frames in expired:
        for frame in frames:
            await manager.broadcast(conversation_id, frame)
    return {"calls": calls}


@router.get("/calls/{call_id}", summary="One call")
async def get_call_route(call_id: str, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    _enabled()
    try:
        call, frames = await run_in_threadpool(call_service.get_call, call_id=call_id, user_id=current_user.user_id, db=db)
    except CallError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    for frame in frames:
        await manager.broadcast(call["conversation_id"], frame)
    return call


@router.post("/calls/{call_id}/answer", summary="Answer a call")
async def answer_call_route(
    call_id: str,
    body: AnswerCallRequest,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """The person being called picks up, with their answer to recording.
    Recording runs only if both agreed."""
    _enabled()
    return await _run(call_service.answer_call, call_id=call_id, user_id=current_user.user_id, consent=body.consent, db=db)


@router.post("/calls/{call_id}/decline", summary="Decline a call")
async def decline_call_route(call_id: str, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    _enabled()
    return await _run(call_service.decline_call, call_id=call_id, user_id=current_user.user_id, db=db)


@router.post("/calls/{call_id}/end", summary="Hang up")
async def end_call_route(call_id: str, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    _enabled()
    return await _run(call_service.end_call, call_id=call_id, user_id=current_user.user_id, db=db)


@router.post("/calls/{call_id}/connected", summary="The call's audio connected")
async def connected_route(call_id: str, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Either browser says the audio connected. A call answered but never
    connected is ended after two minutes, so it can't block the chat."""
    _enabled()
    return await _run(call_service.mark_connected, call_id=call_id, user_id=current_user.user_id, db=db)


@router.post("/calls/{call_id}/stop-recording", summary="Stop recording this call")
async def stop_recording_route(call_id: str, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    """Either person, at any point while it rings or runs: the call goes on
    unrecorded, and anything already uploaded from it is deleted."""
    _enabled()
    return await _run(call_service.stop_recording, call_id=call_id, user_id=current_user.user_id, db=db)


@router.post("/calls/{call_id}/chunks", summary="Upload a piece of my recording")
async def upload_chunk_route(
    call_id: str,
    seq: int = Form(...),
    started_at_ms: int = Form(...),
    final: bool = Form(False),
    file: UploadFile | None = File(None),
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Each browser uploads its own microphone, in order, while the call runs
    and just after. `started_at_ms` is when its recorder started (the same on
    every piece); `final` says this side is done. Only on a call both people
    agreed to record (DECISIONS #63)."""
    _enabled()
    data = await file.read(call_transcription.MAX_CHUNK_BYTES + 1) if file else b""
    content_type = (file.content_type if file else None) or ""
    try:
        return await run_in_threadpool(
            call_transcription.upload_chunk,
            call_id=call_id, user_id=current_user.user_id, seq=seq, final=final,
            started_at_ms=started_at_ms, data=data, content_type=content_type, db=db,
        )
    except CallError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.get("/conversations/{conversation_id}/call-findings", summary="Contract details found in this chat's calls")
async def call_findings_route(
    conversation_id: str,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """For the chat's vendor only: what the calls' transcripts say about the
    contract, each finding with the few lines it cites, plus open questions.
    `pending` while a call is still being transcribed or read (DECISIONS #64)."""
    _enabled()
    try:
        return await run_in_threadpool(
            call_findings.thread_findings, conversation_id=conversation_id, user_id=current_user.user_id, db=db,
        )
    except CallError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.post("/calls/{call_id}/findings/rerun", summary="Read a call's transcript again")
async def rerun_findings_route(call_id: str, current_user=Depends(get_current_user), db: Session = Depends(get_db)):
    _enabled()
    try:
        return await run_in_threadpool(call_findings.rerun, call_id=call_id, user_id=current_user.user_id, db=db)
    except CallError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.post("/calls/{call_id}/signal", summary="Pass connection setup to the other browser")
async def signal_route(
    call_id: str,
    body: SignalRequest,
    current_user=Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Relays an offer, answer or ICE candidate as a `call_signal` frame on the
    conversation's socket. Both browsers receive it; each ignores its own."""
    _enabled()
    try:
        call, _ = await run_in_threadpool(call_service.get_call, call_id=call_id, user_id=current_user.user_id, db=db)
        frames = await run_in_threadpool(
            call_service.relay_signal, call_id=call_id, user_id=current_user.user_id, data=body.data, db=db,
        )
    except CallError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    for frame in frames:
        await manager.broadcast(call["conversation_id"], frame)
    return {"relayed": True}
