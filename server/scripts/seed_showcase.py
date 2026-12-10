"""Create a standalone SQLite database for vendor screenshots.

From server/, run: venv/bin/python -m scripts.seed_showcase /absolute/path/showcase.db
Start the API with DATABASE_URL pointing at that file and local dotenv disabled.
"""

import argparse
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

EMAIL = "demo@marigold.example.test"
PASSWORD = "MarigoldDemo2026!"

PACKAGES = (
    ("Signature Mandap", 4800, "mandap", "lake-mandap.jpg",
     "A custom mandap with seasonal florals, flowing fabric, and coordinated aisle details.",
     ["Custom mandap design", "Fresh floral installations", "Delivery, setup, and teardown"]),
    ("Candlelight Reception", 3600, "decor", "candlelit-florals.jpg",
     "Layered candlelight, garden-inspired centerpieces, and florals for the sweetheart table.",
     ["Up to 20 table centerpieces", "Sweetheart table styling", "Candle and vessel rentals"]),
    ("Garden Ceremony", 2950, "floral", "garden-ceremony.jpg",
     "An airy floral ceremony with a garden arch, aisle arrangements, and a coordinated welcome display.",
     ["Seasonal floral arch", "Six aisle arrangements", "Welcome table florals"]),
)

EVENTS = (
    ("Priya Shah", "Sangeet Reception", 12, 1, 180, "signed"),
    ("Anika Mehta", "Wedding Ceremony", 19, 0, 240, "signed"),
    ("Neha Rao", "Garden Wedding", 26, 2, 110, "awaiting_vendor"),
    ("Rohan Patel", "Wedding Reception", 33, 1, 200, "sent"),
    ("Leena Joshi", "Wedding Ceremony", 40, 0, 225, "draft"),
    ("Vikram Desai", "Outdoor Ceremony", 47, 2, 125, "sent"),
    ("Priya Shah", "Wedding Ceremony", 54, 0, 220, "signed"),
)


def seed(db, web_origin: str) -> str:
    import bcrypt

    from app import taxonomy
    from app.db.models import Booking, Service, User, Vendor
    from app.services import contract_document as doc
    from app.services import (
        contract_service,
        countersign_service,
        esign_consent,
        guest_booking_service,
    )

    today = datetime.now(timezone.utc).date()
    now = datetime.now(timezone.utc)
    images = f"{web_origin}/app/img/landing"
    owner = User(
        username="marigold_demo", email=EMAIL,
        password=bcrypt.hashpw(PASSWORD.encode(), bcrypt.gensalt()).decode(),
        f_name="Mira", l_name="Kapoor", city="Edison", state="NJ", location="Edison, NJ",
        latitude=40.5187, longitude=-74.4121,
        terms_accepted_at=now, email_verified_at=now,
        pfp_url=f"{images}/petal-shower.jpg",
    )
    db.add(owner)
    db.flush()
    specialties = [package[2] for package in PACKAGES]
    pairs = taxonomy.pairs_from_specialties(specialties)
    vendor = Vendor(
        user_id=owner.user_id, business_name="Marigold & Moss Events",
        bio="We design wedding florals and décor for South Asian celebrations across New Jersey "
            "and New York. From a garden-inspired mandap to a candlelit reception, we carry the "
            "same floral palette through each event and take care of installation and teardown.",
        category=pairs[0]["category"], subcategory=pairs[0]["subcategory"],
        specialties=specialties, specializations=pairs,
        rating=0, num_events=0, years_experience=8, travel_radius_miles=75,
        payment_method="manual", zelle_contact=EMAIL,
        default_deposit_percent=30,
    )
    db.add(vendor)
    db.flush()
    packages = []
    for name, price, key, image, description, inclusions in PACKAGES:
        pair = taxonomy.pairs_from_specialties([key])[0]
        package = Service(
            vendor_id=vendor.vendor_id, name=name, price=price, price_unit="event",
            service_key=key, category=pair["category"], subcategory=pair["subcategory"],
            experience="8 years", description=description, inclusions=inclusions,
            media=[f"{images}/{image}"],
        )
        db.add(package)
        packages.append(package)

    clients = {}
    for name, *_ in EVENTS:
        if name in clients:
            continue
        first, last = name.split()
        handle = f"{first.lower()}.{last.lower()}"
        client = User(
            username=handle, email=f"{handle}@example.test",
            f_name=first, l_name=last, phone=f"732-555-01{len(clients):02d}",
        )
        db.add(client)
        clients[name] = client
    db.commit()
    demo_contract = None
    for name, event, days, package_index, guests, state in EVENTS:
        package = packages[package_index]
        day = today + timedelta(days=days)
        price = round(package.price * 100)
        result = contract_service.create_contract(
            vendor_id=vendor.vendor_id, caller_user_id=owner.user_id, db=db,
            client_user_id=clients[name].user_id, service_id=package.service_id,
            amount_cents=price, date_iso=day.isoformat(), date_end=None,
            time_start="16:00", time_end="22:00", guest_count=guests,
            location="Edison, NJ" if package_index != 2 else "Princeton, NJ",
            document_title=f"{event} · {name}",
            draft=state == "draft",
            payment_schedule=[
                {"label": "Booking retainer", "amount_cents": price * 3 // 10, "due_type": "on_signing"},
                {"label": "Final balance", "amount_cents": price * 7 // 10,
                 "due_type": "before_event", "due_days": 7},
            ],
            terms_clauses=[
                {"title": "Installation and teardown", "body": "Our team installs all pieces before guest arrival "
                 "and collects rental items after the event."},
                {"title": "Final details", "body": "Please confirm venue access, table counts, and floral colors "
                 "two weeks before the event."},
            ],
        )
        booking = db.get(Booking, result["booking_id"])
        if state in {"signed", "awaiting_vendor"}:
            guest_booking_service.sign_contract(
                contract_token=booking.contract_token, signer_name=name, db=db,
                consent=True, consent_version=esign_consent.VERSION,
            )
        if state == "signed":
            countersign_service.countersign_contract(
                booking_id=booking.booking_id, caller_user_id=owner.user_id, signer_name=vendor.business_name,
                db=db, consent=True, consent_version=esign_consent.VERSION,
            )
            installment_id = booking.payment_schedule[0]["id"]
            doc.mark_paid(booking, [installment_id], paid_via="zelle")
            contract_service.confirm_installment(
                booking_id=booking.booking_id, installment_id=installment_id,
                caller_user_id=owner.user_id, db=db,
            )
            demo_contract = demo_contract or booking.booking_id

    for index, (name, event, guests, note) in enumerate((
        ("Asha Bhat", "Mehndi", 65, "Interested in a marigold backdrop and low seating."),
        ("Dev Kapoor", "Wedding", 180, "Asked about a cream-and-sage mandap with aisle florals."),
        ("Sonia Iyer", "Reception", 145, "Would like low centerpieces and a candlelit head table."),
    )):
        contract_service.create_lead(
            vendor_id=vendor.vendor_id, caller_user_id=owner.user_id, name=name,
            phone=f"732-555-011{index}", email=f"{name.lower().replace(' ', '.')}@example.test",
            event_date_iso=(today + timedelta(days=60 + 7 * index)).isoformat(),
            note=note, event_type=event, guest_count=guests, db=db,
        )

    print(f"Login: {web_origin}/app/login\nEmail: {EMAIL}\nPassword: {PASSWORD}")
    print(f"Storefront: {web_origin}/app/vendor?id={vendor.vendor_id}")
    print(f"Signed contract: {web_origin}/app/contracts/view?id={demo_contract}")
    return vendor.vendor_id


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("database", type=Path, help="A new SQLite database file")
    parser.add_argument("--web-origin", default="http://localhost:3300")
    args = parser.parse_args()
    database = args.database.resolve()
    try:
        database.touch(exist_ok=False)
    except FileExistsError:
        parser.error(f"{database} already exists. Choose a new file.")

    # Configure the isolated database before importing app modules, with
    # external integrations disabled even when the shell has service keys.
    os.environ.update(
        DATABASE_URL=f"sqlite:///{database}",
        PYTHON_DOTENV_DISABLED="1",
        ESCROW_ENABLED="false",
        SIGNING_REQUIRE_CODE="false",
        RESEND_API_KEY="",
        FIREBASE_CREDENTIALS_PATH="",
    )
    from app.db.database import Base, SessionLocal, engine

    try:
        with SessionLocal() as db:
            from app.db import models  # noqa: F401 — register tables before create_all

            Base.metadata.create_all(engine)
            seed(db, args.web_origin.rstrip("/"))
    except Exception:
        engine.dispose()
        database.unlink()
        raise


if __name__ == "__main__":
    main()
