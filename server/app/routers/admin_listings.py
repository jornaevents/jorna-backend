"""Admin endpoints for directory listings (DECISIONS #77). Admin accounts only."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import User
from app.dependencies import get_current_admin
from app.routers.services import CreateServiceRequest, UpdateServiceRequest, create_kwargs
from app.services.listing_service import (
    ListingError,
    create_listing,
    delete_listing,
    get_listing,
    list_listings,
    update_listing,
)
from app.services.service_service import ServiceError, create_service, delete_service, update_service
from app.utils.address import AddressIn

router = APIRouter(prefix="/admin", tags=["admin"])


class SourceIn(BaseModel):
    field: str = Field(..., max_length=60)
    url: str = Field(..., max_length=1000)
    checked_on: Optional[str] = Field(None, max_length=10)


class ListingFields(BaseModel):
    business_name: Optional[str] = Field(None, max_length=120)
    bio: Optional[str] = Field(None, max_length=4000)
    # Service keys from the taxonomy, like the vendor's own service picker.
    services: Optional[list[str]] = None
    city: Optional[str] = Field(None, max_length=100)
    state: Optional[str] = Field(None, max_length=2)
    # A street address is geocoded to the listing's pin.
    address: Optional[AddressIn] = None
    latitude: Optional[float] = Field(None, ge=-90, le=90)
    longitude: Optional[float] = Field(None, ge=-180, le=180)
    travel_radius_miles: Optional[int] = Field(None, ge=0, le=3000)
    public_phone: Optional[str] = Field(None, max_length=50)
    public_email: Optional[str] = Field(None, max_length=255)
    website_url: Optional[str] = Field(None, max_length=512)
    instagram_username: Optional[str] = Field(None, max_length=100)
    metro: Optional[str] = Field(None, max_length=40)
    hidden: Optional[bool] = None
    admin_notes: Optional[str] = Field(None, max_length=8000)
    info_checked_on: Optional[str] = Field(None, max_length=10)
    sources: Optional[list[SourceIn]] = None


class CreateListingRequest(ListingFields):
    business_name: str = Field(..., min_length=1, max_length=120)


def _fields(body: ListingFields) -> dict:
    fields = body.model_dump(exclude_unset=True)
    if body.address is not None:
        fields["address"] = body.address.model_dump()
    if body.sources is not None:
        fields["sources"] = [s.model_dump() for s in body.sources]
    return fields


def _listing_error(e: ListingError) -> HTTPException:
    return HTTPException(status_code=e.status_code, detail=e.detail)


@router.get("/listings", summary="All directory listings, hidden ones included")
def list_listings_route(db: Session = Depends(get_db), admin: User = Depends(get_current_admin)):
    return list_listings(db=db)


@router.post("/listings", summary="Create a directory listing", status_code=201)
def create_listing_route(
    body: CreateListingRequest, db: Session = Depends(get_db), admin: User = Depends(get_current_admin),
):
    """Creates the listing hidden unless ``hidden`` is false, so its packages
    can be added before clients see it."""
    try:
        return create_listing(fields=_fields(body), db=db)
    except ListingError as e:
        raise _listing_error(e)


@router.get("/listings/{vendor_id}", summary="One directory listing, with its packages and private fields")
def get_listing_route(vendor_id: str, db: Session = Depends(get_db), admin: User = Depends(get_current_admin)):
    try:
        return get_listing(vendor_id=vendor_id, db=db)
    except ListingError as e:
        raise _listing_error(e)


@router.patch("/listings/{vendor_id}", summary="Edit a directory listing; hide or unhide it")
def update_listing_route(
    vendor_id: str, body: ListingFields, db: Session = Depends(get_db), admin: User = Depends(get_current_admin),
):
    try:
        return update_listing(vendor_id=vendor_id, fields=_fields(body), db=db)
    except ListingError as e:
        raise _listing_error(e)


@router.delete("/listings/{vendor_id}", summary="Delete a directory listing", status_code=204)
def delete_listing_route(vendor_id: str, db: Session = Depends(get_db), admin: User = Depends(get_current_admin)):
    """Refused (409) once a client has the listing in an event; hide it instead."""
    try:
        delete_listing(vendor_id=vendor_id, db=db)
    except ListingError as e:
        raise _listing_error(e)


@router.post("/listings/{vendor_id}/packages", summary="Add a package to a directory listing", status_code=201)
def create_listing_package_route(
    vendor_id: str,
    body: CreateServiceRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    """The same fields as the vendor's own package form."""
    try:
        return create_service(user_id=admin.user_id, vendor_id=vendor_id, **create_kwargs(body), db=db)
    except ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.patch("/packages/{service_id}", summary="Edit a directory listing's package")
def update_listing_package_route(
    service_id: str,
    body: UpdateServiceRequest,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    try:
        return update_service(
            user_id=admin.user_id, service_id=service_id,
            update_data=body.model_dump(exclude_unset=True), db=db, as_admin=True,
        )
    except ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.delete("/packages/{service_id}", summary="Delete a directory listing's package", status_code=204)
def delete_listing_package_route(
    service_id: str, db: Session = Depends(get_db), admin: User = Depends(get_current_admin),
):
    try:
        delete_service(user_id=admin.user_id, service_id=service_id, db=db, as_admin=True)
    except ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
