"""Fill in map pins the geocoder couldn't give at save time.

A function, venue or vendor whose four-field address (app/utils/address.py)
was saved while the Census geocoder didn't answer keeps its address and has
no pin. This looks those up again. A dry run by default; nothing is written
without --apply.

    cd server
    python -m scripts.backfill_pins            # what it would change
    python -m scripts.backfill_pins --apply    # change it

Vendors are only checked for a missing pin: one whose pin is stale (they
moved while the geocoder was down) is fixed by saving their address again.
"""
import sys

from app.db.database import SessionLocal
from app.db.models import EventFunction, Service, User, Vendor
from app.utils import address as addr


def backfill(db, *, apply: bool) -> dict:
    """Look up every address with no pin. Returns how many were found, per kind."""
    found = {"functions": 0, "venues": 0, "vendors": 0}

    for fn in db.query(EventFunction).filter(
        EventFunction.address_line1.isnot(None), EventFunction.latitude.is_(None),
    ):
        pin = addr.pin(addr.read(fn))
        if pin:
            found["functions"] += 1
            if apply:
                fn.latitude, fn.longitude = pin

    for service in db.query(Service).filter(
        Service.address_line1.isnot(None), Service.venue_latitude.is_(None),
    ):
        pin = addr.pin(addr.read(service))
        if pin:
            found["venues"] += 1
            if apply:
                service.venue_latitude, service.venue_longitude = pin

    rows = db.query(Vendor, User).join(User, Vendor.user_id == User.user_id).filter(
        Vendor.address_line1.isnot(None), User.latitude.is_(None),
    )
    for vendor, user in rows:
        pin = addr.pin(addr.read(vendor))
        if pin:
            found["vendors"] += 1
            if apply:
                user.latitude, user.longitude = pin

    if apply:
        db.commit()
    return found


def main() -> None:
    apply = "--apply" in sys.argv[1:]
    db = SessionLocal()
    try:
        found = backfill(db, apply=apply)
    finally:
        db.close()
    verb = "Filled" if apply else "Would fill"
    print(f"{verb} pins for {found['functions']} functions, {found['venues']} venues, {found['vendors']} vendors.")


if __name__ == "__main__":
    main()
