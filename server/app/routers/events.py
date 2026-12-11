"""Thin router for event endpoints — delegates to event_service."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy.orm import Session

from app import taxonomy
from app.db.database import get_db
from app.db.models import User
from app.dependencies import get_current_user
from app.services.event_service import EventError, create_event, update_event, list_events, delete_event
from app.services.event_vendor_service import list_event_vendors

router = APIRouter(prefix="/events", tags=["events"])


# ── Request schemas ───────────────────────────────────────────────────


class CreateEventRequest(BaseModel):
    name: str
    date_iso: str
    # Last day of a multi-day celebration; omit or null for one day.
    date_end: Optional[str] = None
    location: str
    event_type: Optional[str] = None
    description: Optional[str] = None
    guest_count: Optional[int] = None
    budget: Optional[float] = None
    services_needed: Optional[list[str]] = None
    # The traditions it follows, keys from GET /taxonomy (PR 2b).
    traditions: Optional[list[str]] = None

    _traditions = field_validator("traditions")(taxonomy.clean_traditions)


class UpdateEventRequest(BaseModel):
    name: Optional[str] = None
    date_iso: Optional[str] = None
    date_end: Optional[str] = None
    location: Optional[str] = None
    event_type: Optional[str] = None
    description: Optional[str] = None
    guest_count: Optional[int] = None
    budget: Optional[float] = None
    services_needed: Optional[list[str]] = None
    # The client's own address, geocoded. Distinct from venue_latitude/longitude,
    # which are derived from a booked venue and are not client-settable.
    address_latitude: Optional[float] = None
    address_longitude: Optional[float] = None
    # null or [] clears them.
    traditions: Optional[list[str]] = None
    # The vibe board photos the client hearted (GET /vibe-board), up to 3;
    # [] when they skipped it.
    vibe_picks: Optional[list[str]] = Field(default=None, max_length=3)

    _traditions = field_validator("traditions")(taxonomy.clean_traditions)


# ── Routes ────────────────────────────────────────────────────────────


@router.post("", summary="Create an event", status_code=201)
def create_event_route(
    body: CreateEventRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Create a new event owned by the authenticated user."""
    try:
        return create_event(
            user_id=current_user.user_id,
            name=body.name,
            date_iso=body.date_iso,
            date_end=body.date_end,
            location=body.location,
            event_type=body.event_type,
            description=body.description,
            guest_count=body.guest_count,
            budget=body.budget,
            services_needed=body.services_needed,
            traditions=body.traditions,
            db=db,
        )
    except EventError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.get("", summary="List current user's events")
def list_events_route(
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Return all events belonging to the authenticated user."""
    return list_events(user_id=current_user.user_id, db=db)


@router.get("/{event_id}/vendors", summary="List an event's vendors and client actions")
def list_event_vendors_route(
    event_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    try:
        return list_event_vendors(event_id=event_id, user_id=current_user.user_id, db=db)
    except EventError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.delete("/{event_id}", summary="Delete an event", status_code=204)
def delete_event_route(
    event_id: str,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Permanently delete an event. Only the event owner may call this."""
    try:
        delete_event(user_id=current_user.user_id, event_id=event_id, db=db)
    except EventError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.patch("/{event_id}", summary="Update an event")
def update_event_route(
    event_id: str,
    body: UpdateEventRequest,
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
):
    """Partially update an event. Only the event owner may call this."""
    try:
        return update_event(
            user_id=current_user.user_id,
            event_id=event_id,
            update_data=body.model_dump(exclude_unset=True),
            db=db,
        )
    except EventError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
