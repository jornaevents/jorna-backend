"""Views, contact reveals, taps and owner requests for vendors (DECISIONS #77).

Public: a client's browser records views and taps. Signed in: a client gets
a directory listing's phone and email. Anyone: "Is this your business?"
"""
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import User
from app.dependencies import get_current_user, get_optional_user
from app.limiter import limiter
from app.services import listing_contacts as lc

router = APIRouter(tags=["listings"])


class Where(BaseModel):
    # Which of the client's events this was for, if they came from one.
    event_id: Optional[str] = Field(None, max_length=36)
    service_id: Optional[str] = Field(None, max_length=36)
    surface: Optional[str] = Field(None, max_length=20)


class ViewIn(Where):
    # A random id the browser keeps, so a signed-out visitor counts once a day.
    visitor_id: Optional[str] = Field(None, max_length=64)


class TapIn(ViewIn):
    method: Literal["call", "text", "email", "website", "instagram"]


class OwnerRequestIn(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    email: EmailStr
    phone: Optional[str] = Field(None, max_length=50)
    action: Literal["claim", "remove"]
    message: Optional[str] = Field(None, max_length=2000)
    # The honeypot: hidden on the form, so only a bot fills it in.
    website: Optional[str] = None


def _error(e: lc.ContactError) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail=e.detail)


@router.post("/listings/{vendor_id}/views", summary="Record a view of a vendor or package page")
@limiter.limit("60/minute")
def record_view_route(
    request: Request, vendor_id: str, body: ViewIn,
    user: Optional[User] = Depends(get_optional_user), db: Session = Depends(get_db),
):
    """Counted once per visitor (or client) per vendor per day. Member
    vendors too. Replies {counted}."""
    try:
        return lc.record_view(vendor_id=vendor_id, user=user, db=db, **body.model_dump())
    except lc.ContactError as e:
        raise _error(e)


@router.post("/vendors/{vendor_id}/contact", summary="A directory listing's contact details")
@limiter.limit("30/minute")
def reveal_contact_route(
    request: Request, vendor_id: str, body: Where,
    user: User = Depends(get_current_user), db: Session = Depends(get_db),
):
    """Signed-in clients only. {vendor_id, phone, email, website_url,
    instagram_username}; 409 for a vendor who takes inquiries on Jorna."""
    try:
        return lc.reveal_contact(vendor_id=vendor_id, user=user, db=db, **body.model_dump())
    except lc.ContactError as e:
        raise _error(e)


@router.post("/listings/{vendor_id}/taps", summary="Record a tap on Call, Text, Email, website or Instagram")
@limiter.limit("60/minute")
def record_tap_route(
    request: Request, vendor_id: str, body: TapIn,
    user: Optional[User] = Depends(get_optional_user), db: Session = Depends(get_db),
):
    try:
        return lc.record_tap(vendor_id=vendor_id, user=user, db=db, **body.model_dump())
    except lc.ContactError as e:
        raise _error(e)


@router.post("/listings/{vendor_id}/owner-requests", summary="Is this your business? Claim or remove", status_code=201)
@limiter.limit("3/minute")
def owner_request_route(request: Request, vendor_id: str, body: OwnerRequestIn, db: Session = Depends(get_db)):
    """Replies {received: true}; Jorna follows up by email."""
    try:
        return lc.owner_request(
            vendor_id=vendor_id, name=body.name, email=str(body.email), phone=body.phone,
            action=body.action, message=body.message, honeypot=body.website, db=db,
        )
    except lc.ContactError as e:
        raise _error(e)
