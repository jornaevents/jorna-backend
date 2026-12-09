"""Suggest vendors v2 (DECISIONS #73): one plan for one function, and adding
its picks to the event as drafts. 404 while config.SUGGESTIONS_ENABLED is
off. The old bundle builder (POST /chatbot/bundles) is unchanged."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app import config
from app.db.database import get_db
from app.db.models import User
from app.dependencies import get_current_user
from app.limiter import limiter
from app.services.suggestion_service import SuggestionError, accept, suggest

router = APIRouter(prefix="/events", tags=["suggestions"])


class SuggestRequest(BaseModel):
    function_id: str
    # Dollars, for these vendors at this function.
    budget: float = Field(gt=0, le=10_000_000)
    # The open slots, as the event lists them (venue, catering, photography, …).
    slots: list[str] = Field(min_length=1, max_length=20)
    # Dollars the client set for some slots; the rest split by typical share.
    slot_budgets: dict[str, float] | None = None
    performer_count: int | None = Field(default=None, ge=1, le=500)


class AcceptRequest(BaseModel):
    function_id: str
    run_id: str | None = None
    add: list[str] = Field(default_factory=list, max_length=20)  # service ids
    remove: list[str] = Field(default_factory=list, max_length=20)  # booking ids
    performer_count: int | None = Field(default=None, ge=1, le=500)


def _enabled() -> None:
    if not config.SUGGESTIONS_ENABLED:
        raise HTTPException(status_code=404, detail="Not found")


@router.post("/{event_id}/suggestions", summary="Suggest a plan of vendors for one function")
@limiter.limit("20/minute")
def suggest_route(
    request: Request,
    event_id: str,
    body: SuggestRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _enabled()
    try:
        return suggest(user_id=current_user.user_id, event_id=event_id, db=db, **body.model_dump())
    except SuggestionError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.post("/{event_id}/suggestions/accept", summary="Add suggested packages to the event, or take them off")
@limiter.limit("30/minute")
def accept_route(
    request: Request,
    event_id: str,
    body: AcceptRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    _enabled()
    try:
        return accept(user_id=current_user.user_id, event_id=event_id, db=db, **body.model_dump())
    except SuggestionError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
