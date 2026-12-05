"""A US street address as four fields, and its map pin.

Functions, vendors and venue packages store an address as street, city,
state and ZIP (Suggest vendors plan, PR 2): a typed-in line can't be checked,
and a vendor or a geocoder can't read "near the temple off 27". Each also
keeps the joined one-line form in its `location` text, which everything that
already reads `location` goes on reading unchanged.

The pin comes from the Census geocoder the events already use
(geocode_service). A geocoder that doesn't answer never fails a save: the
row keeps its address and has no pin until the next save or
scripts/backfill_pins.py fills it.
"""
from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator

from app.services.plan_readiness import US_STATE_CODES

_ZIP = re.compile(r"^\d{5}(-\d{4})?$")

# The four columns each table has, in this order: street, city, state, ZIP.
COLUMNS = ("address_line1", "address_city", "address_state", "address_zip")


class AddressIn(BaseModel):
    """A complete US address, as a request sends it. All four are required:
    a part missing is a 422 naming it, not a pin dropped in the wrong town."""

    line1: str = Field(..., min_length=1, max_length=200)
    city: str = Field(..., min_length=1, max_length=100)
    state: str
    zip: str

    @field_validator("line1", "city", mode="before")
    @classmethod
    def _strip(cls, v):
        return v.strip() if isinstance(v, str) else v

    @field_validator("state", mode="before")
    @classmethod
    def _state(cls, v):
        code = (v or "").strip().upper() if isinstance(v, str) else v
        if code not in US_STATE_CODES:
            raise ValueError("Pick a US state, like NJ")
        return code

    @field_validator("zip", mode="before")
    @classmethod
    def _zip(cls, v):
        text = (v or "").strip() if isinstance(v, str) else str(v or "")
        if not _ZIP.match(text):
            raise ValueError("A ZIP code is 5 digits, like 08817")
        return text


def one_line(address: AddressIn | dict) -> str:
    """"12 Maple Ave, Edison, NJ 08817" — the form `location` holds, and the
    one plan_readiness.is_complete_address and the geocoder read."""
    a = address if isinstance(address, dict) else address.model_dump()
    return f"{a['line1']}, {a['city']}, {a['state']} {a['zip']}"


def read(row) -> dict | None:
    """The row's address as {line1, city, state, zip}, or None if it has none."""
    line1, city, state, zip_code = (getattr(row, c, None) for c in COLUMNS)
    if not line1:
        return None
    return {"line1": line1, "city": city, "state": state, "zip": zip_code}


def write(row, address: AddressIn | dict | None) -> bool:
    """Store an address (None clears it). Returns whether it changed."""
    a = (address if isinstance(address, dict) else address.model_dump()) if address else None
    values = (a["line1"], a["city"], a["state"], a["zip"]) if a else (None, None, None, None)
    changed = tuple(getattr(row, c, None) for c in COLUMNS) != values
    for column, value in zip(COLUMNS, values):
        setattr(row, column, value)
    return changed


def pin(address: AddressIn | dict | None) -> tuple[float, float] | None:
    """(lat, lng) for an address, or None — no address, no match, or the
    geocoder didn't answer. Looked up through the module so tests can stub it."""
    if not address:
        return None
    from app.services import geocode_service

    return geocode_service.geocode_us_address(one_line(address))
