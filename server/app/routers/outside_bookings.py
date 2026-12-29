"""Vendors a client booked outside Jorna (DECISIONS #77). The event's owner only."""
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import User
from app.dependencies import get_current_user
from app.services import outside_booking_service as svc

router = APIRouter(prefix="/events/{event_id}/outside-bookings", tags=["events"])


class OutsideBookingIn(BaseModel):
    # A directory listing, or leave it out and name the vendor.
    vendor_id: Optional[str] = Field(None, max_length=36)
    vendor_name: Optional[str] = Field(None, max_length=120)
    # The service slot; defaults to the listing's first service.
    service_key: Optional[str] = Field(None, max_length=50)
    price_cents: Optional[int] = Field(None, ge=0, le=100_000_000)
    note: Optional[str] = Field(None, max_length=2000)


class OutsideBookingPatch(BaseModel):
    vendor_name: Optional[str] = Field(None, max_length=120)
    service_key: Optional[str] = Field(None, max_length=50)
    price_cents: Optional[int] = Field(None, ge=0, le=100_000_000)
    note: Optional[str] = Field(None, max_length=2000)


def _error(e: svc.OutsideBookingError) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail=e.detail)


@router.get("", summary="Vendors booked outside Jorna for this event")
def list_route(event_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db)):
    try:
        return svc.list_outside(event_id=event_id, user_id=user.user_id, db=db)
    except svc.OutsideBookingError as e:
        raise _error(e)


@router.post("", summary="Mark a vendor booked outside Jorna", status_code=201)
def create_route(
    event_id: str, body: OutsideBookingIn, user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    try:
        return svc.create_outside(event_id=event_id, user_id=user.user_id, fields=body.model_dump(), db=db)
    except svc.OutsideBookingError as e:
        raise _error(e)


@router.patch("/{outside_booking_id}", summary="Change a booking made outside Jorna")
def update_route(
    event_id: str, outside_booking_id: str, body: OutsideBookingPatch,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    try:
        return svc.update_outside(
            event_id=event_id, outside_booking_id=outside_booking_id, user_id=user.user_id,
            fields=body.model_dump(exclude_unset=True), db=db,
        )
    except svc.OutsideBookingError as e:
        raise _error(e)


@router.delete("/{outside_booking_id}", summary="Remove a booking made outside Jorna", status_code=204)
def delete_route(
    event_id: str, outside_booking_id: str, user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    try:
        svc.delete_outside(event_id=event_id, outside_booking_id=outside_booking_id, user_id=user.user_id, db=db)
    except svc.OutsideBookingError as e:
        raise _error(e)
