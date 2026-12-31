"""Admin endpoints for directory listings (DECISIONS #77). Admin accounts only."""

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import User
from app.dependencies import get_current_admin
from app.routers.services import CreateServiceRequest, UpdateServiceRequest, create_kwargs
from app.services import listing_claims as lcl
from app.services import listing_contacts as lc
from app.services import typical_prices as tp
from app.services.listing_service import (
    ListingError,
    approve_listing,
    import_batch,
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


class ImportPackage(BaseModel):
    name: Optional[str] = Field(None, max_length=255)
    service_key: str = Field(..., max_length=50)
    # Only a price from the vendor's own site; leave it out for the typical range.
    price: Optional[float] = Field(None, ge=0)
    price_unit: Optional[str] = Field(None, max_length=20)
    price_source: Optional[str] = Field(None, max_length=20)
    checked_on: Optional[str] = Field(None, max_length=10)
    description: Optional[str] = Field(None, max_length=4000)
    inclusions: Optional[list[str]] = None
    included_hours: Optional[float] = Field(None, ge=0, le=24)


class ImportVendor(ListingFields):
    business_name: Optional[str] = Field(None, max_length=120)
    # The research review sheet's notes ("price older than a year", …).
    flags: Optional[list[str]] = None
    packages: Optional[list[ImportPackage]] = None


class ImportBatch(BaseModel):
    metro: Optional[str] = Field(None, max_length=40)
    checked_on: Optional[str] = Field(None, max_length=10)
    vendors: list[ImportVendor] = Field(..., max_length=500)


class TypicalPriceIn(BaseModel):
    metro: str = Field(..., min_length=1, max_length=40)
    service_key: str = Field(..., max_length=50)
    # Both None clears the range: its packages become "Price on request".
    low: Optional[float] = None
    high: Optional[float] = None
    price_unit: str = Field("event", max_length=20)
    note: Optional[str] = Field(None, max_length=2000)


class PriceSourceFields(BaseModel):
    # published (with price_checked_on), typical (the metro's range) or
    # on_request. Leave out to keep the package's current one.
    price_source: Optional[str] = Field(None, max_length=20)
    price_checked_on: Optional[str] = Field(None, max_length=10)


class AdminCreatePackage(CreateServiceRequest, PriceSourceFields):
    pass


class AdminUpdatePackage(UpdateServiceRequest, PriceSourceFields):
    pass


def _set_price_source(service_id: str, body: PriceSourceFields, db: Session) -> dict | None:
    """Apply a package's price source after the ordinary create or update."""
    from app.db.models import Service, Vendor
    from app.services.service_service import _service_dict

    if body.price_source is None and body.price_checked_on is None:
        return None
    service = db.query(Service).filter(Service.service_id == service_id).one()
    source = body.price_source or service.price_source
    if source not in (tp.PUBLISHED, tp.TYPICAL, tp.ON_REQUEST):
        raise HTTPException(status_code=400, detail="price_source is published, typical or on_request")
    if source == tp.PUBLISHED:
        service.price_source = tp.PUBLISHED
        service.price_low = service.price_high = None
        if body.price_checked_on is not None:
            service.price_checked_on = body.price_checked_on
    else:
        vendor = db.query(Vendor).filter(Vendor.vendor_id == service.vendor_id).one()
        row = tp.find(vendor.metro, service.service_key, db) if source == tp.TYPICAL else None
        tp.apply(service, row)
    db.commit()
    db.refresh(service)
    return _service_dict(service)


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


@router.post("/listings/import", summary="Import a researched batch as hidden drafts")
def import_listings_route(
    body: ImportBatch, db: Session = Depends(get_db), admin: User = Depends(get_current_admin),
):
    """Creates each vendor as a hidden draft with its packages, pins it, and
    flags likely duplicates. Returns what was created, flagged and skipped."""
    batch = body.model_dump(exclude_none=True)
    batch["vendors"] = [
        {**_fields(v), **{k: getattr(v, k) for k in ("flags",) if getattr(v, k) is not None},
         **({"packages": [p.model_dump(exclude_none=True) for p in v.packages]} if v.packages else {})}
        for v in body.vendors
    ]
    return import_batch(batch=batch, db=db)


@router.post("/listings/{vendor_id}/approve", summary="Show a reviewed draft to clients")
def approve_listing_route(vendor_id: str, db: Session = Depends(get_db), admin: User = Depends(get_current_admin)):
    """Refused (409) while the listing has no pin or no packages."""
    try:
        return approve_listing(vendor_id=vendor_id, db=db)
    except ListingError as e:
        raise _listing_error(e)


@router.get("/typical-prices", summary="Typical price ranges per service and metro")
def list_typical_prices_route(db: Session = Depends(get_db), admin: User = Depends(get_current_admin)):
    return tp.list_ranges(db=db)


@router.get("/typical-prices/published", summary="Published directory prices per metro and service")
def published_prices_route(db: Session = Depends(get_db), admin: User = Depends(get_current_admin)):
    """[{metro, service_key, prices: [{price, price_unit, checked_on, business_name}]}]"""
    return tp.published_prices(db=db)


@router.put("/typical-prices", summary="Set or clear one typical price range")
def set_typical_price_route(
    body: TypicalPriceIn, db: Session = Depends(get_db), admin: User = Depends(get_current_admin),
):
    """Reprices every typical or on-request directory package it covers."""
    try:
        return tp.set_range(
            metro=body.metro, service_key=body.service_key, low=body.low, high=body.high,
            price_unit=body.price_unit, note=body.note, db=db,
        )
    except tp.TypicalPriceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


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
    body: AdminCreatePackage,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    """The same fields as the vendor's own package form, plus where the
    price came from. Without price_source the price is taken as published."""
    try:
        made = create_service(user_id=admin.user_id, vendor_id=vendor_id, **create_kwargs(body), db=db)
    except ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    if body.price_source is None:
        body = body.model_copy(update={"price_source": tp.PUBLISHED})
    return _set_price_source(made["service_id"], body, db) or made


@router.patch("/packages/{service_id}", summary="Edit a directory listing's package")
def update_listing_package_route(
    service_id: str,
    body: AdminUpdatePackage,
    db: Session = Depends(get_db),
    admin: User = Depends(get_current_admin),
):
    data = body.model_dump(exclude_unset=True)
    data.pop("price_source", None)
    data.pop("price_checked_on", None)
    try:
        made = update_service(
            user_id=admin.user_id, service_id=service_id, update_data=data, db=db, as_admin=True,
        )
    except ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
    return _set_price_source(service_id, body, db) or made


@router.delete("/packages/{service_id}", summary="Delete a directory listing's package", status_code=204)
def delete_listing_package_route(
    service_id: str, db: Session = Depends(get_db), admin: User = Depends(get_current_admin),
):
    try:
        delete_service(user_id=admin.user_id, service_id=service_id, db=db, as_admin=True)
    except ServiceError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.get("/listings/{vendor_id}/stats", summary="A listing's views and contacts, totals only")
def listing_stats_route(vendor_id: str, db: Session = Depends(get_db), admin: User = Depends(get_current_admin)):
    try:
        return lc.stats(vendor_id=vendor_id, db=db)
    except lc.ContactError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.get("/owner-requests", summary="Is this your business? requests")
def owner_requests_route(
    open: bool = True, db: Session = Depends(get_db), admin: User = Depends(get_current_admin),
):
    """Open ones by default; ?open=false for all."""
    return lc.list_owner_requests(open_only=open, db=db)


class HandledIn(BaseModel):
    handled: bool = True


@router.patch("/owner-requests/{request_id}", summary="Mark an owner request handled")
def owner_request_handled_route(
    request_id: str, body: HandledIn, db: Session = Depends(get_db), admin: User = Depends(get_current_admin),
):
    try:
        return lc.set_handled(request_id=request_id, handled=body.handled, db=db)
    except lc.ContactError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


# ── Claim links (DECISIONS #78) ──────────────────────────────────────


class ClaimIn(BaseModel):
    # Who it's for; defaults to the owner request's email.
    email: Optional[str] = Field(None, max_length=255)
    request_id: Optional[str] = Field(None, max_length=36)
    send_email: bool = False


@router.post("/listings/{vendor_id}/claims", summary="Make a claim link for a listing", status_code=201)
def create_claim_route(
    vendor_id: str, body: ClaimIn, db: Session = Depends(get_db), admin: User = Depends(get_current_admin),
):
    """Returns ``claim_url`` once; it can't be read back. Revokes the
    listing's open links. ``send_email`` emails it (``email_sent`` says
    whether that worked)."""
    try:
        return lcl.create_claim(vendor_id=vendor_id, admin=admin, db=db, **body.model_dump())
    except lcl.ClaimError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)


@router.get("/listings/{vendor_id}/claims", summary="A listing's claim links, without the links")
def list_claims_route(vendor_id: str, db: Session = Depends(get_db), admin: User = Depends(get_current_admin)):
    return lcl.list_claims(vendor_id=vendor_id, db=db)


@router.delete("/claims/{claim_id}", summary="Revoke a claim link")
def revoke_claim_route(claim_id: str, db: Session = Depends(get_db), admin: User = Depends(get_current_admin)):
    try:
        return lcl.revoke_claim(claim_id=claim_id, db=db)
    except lcl.ClaimError as e:
        raise HTTPException(status_code=e.status_code, detail=e.detail)
