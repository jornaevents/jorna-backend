"""Business logic for vendor profiles, CRUD, and search / discovery."""

from sqlalchemy.orm import Session

from app import taxonomy
from app.services import directory
from app.config import ESCROW_ENABLED
from app.db.models import Vendor, Service, User, Tag, VendorAvailability, vendor_tags
from app.utils import address as addr
from app.utils.location import calculate_distance_miles


def _normalize_tag(name: str) -> str:
    """Lowercase and strip whitespace so 'Bridal Mehndi' and 'bridal mehndi' are the same tag."""
    return name.strip().lower()


def _service_cover_url(media) -> str | None:
    """The photo a search card should lead with: this listing's own first image,
    or a video's poster frame if that's all it has. Older rows predate the
    {"url", "type", "thumbnail_url"} shape and store a bare URL string — treated
    as an image, same as routers/services.py's own defensive read of this column.
    """
    if not media:
        return None
    for item in media:
        kind = item.get("type") if isinstance(item, dict) else "image"
        if kind == "image":
            return item.get("url") if isinstance(item, dict) else item
    for item in media:
        if isinstance(item, dict) and item.get("type") == "video" and item.get("thumbnail_url"):
            return item["thumbnail_url"]
    return None


class VendorError(Exception):
    """Raised when a vendor operation fails."""

    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def apply_specialties(vendor: Vendor, *, specialties: list[str] | None, specializations: list[dict] | None) -> None:
    """What a vendor sells, from either shape (DECISIONS #35). Service keys
    win: the old pairs and category/subcategory are derived from them for
    older clients and the search paths still on those columns. Old pairs
    alone (an older client) set the keys they map to, keeping any the vendor
    already picked inside a category the pairs leave ambiguous."""
    if specialties is not None:
        try:
            keys = taxonomy.clean_specialties(specialties)
        except taxonomy.TaxonomyError as e:
            raise VendorError(400, str(e))
        vendor.specialties = keys
        vendor.specializations = taxonomy.pairs_from_specialties(keys)
        if keys:
            vendor.category, vendor.subcategory = taxonomy.legacy_pair(keys[0])
    elif specializations is not None:
        vendor.specializations = specializations
        vendor.specialties = taxonomy.specialties_from_pairs(specializations, keep=vendor.specialties)


def specialty_fields(vendor: Vendor) -> dict:
    """specialties, the categories that still need the vendor to say which
    service (the "Pick your services" prompt), and the vibe words and
    traditions the vendor describes themselves with."""
    pairs = vendor.specializations or (
        [{"category": vendor.category, "subcategory": vendor.subcategory}] if vendor.category else []
    )
    return {
        "specialties": vendor.specialties or [],
        "service_picks_needed": taxonomy.picks_needed(pairs, vendor.specialties),
        "vibes": vendor.vibes or [],
        "traditions": vendor.traditions or [],
    }


def create_vendor(
    *,
    user_id: str,
    bio: str,
    category: str | None = None,
    subcategory: str | None = None,
    specializations: list[dict] | None = None,
    specialties: list[str] | None = None,
    years_experience: int | None = None,
    business_name: str | None = None,
    db: Session,
) -> dict:
    """Create a vendor profile for *user_id*. Raises 400 if one already exists.

    ``category`` is optional. The column is NOT NULL, so an unset one becomes
    "other" — a placeholder, not a claim. What this vendor actually sells is
    each service's own category, and search reads those; see search_vendors.

    ``specializations`` is the full category(+subcategory) list; ``category``/
    ``subcategory`` above still get set independently (mirroring its first
    entry, from the router) since search and the older list endpoints filter
    on those columns, not this one.
    """
    existing = db.query(Vendor).filter(Vendor.user_id == user_id).first()
    if existing:
        raise VendorError(400, "You already have a vendor profile")
    vendor = Vendor(
        user_id=user_id,
        bio=bio,
        category=category or "other",
        subcategory=subcategory,
        specializations=specializations,
        years_experience=years_experience,
        business_name=business_name,
        rating=0.0,
        num_events=0,
    )
    if specialties is None and specializations is None and category and category != "other":
        specializations_for_keys = [{"category": category, "subcategory": subcategory}]
        vendor.specialties = taxonomy.specialties_from_pairs(specializations_for_keys)
    else:
        apply_specialties(vendor, specialties=specialties, specializations=specializations)
    db.add(vendor)
    db.commit()
    db.refresh(vendor)
    return {
        "vendor_id": vendor.vendor_id,
        "user_id": vendor.user_id,
        "bio": vendor.bio,
        "category": vendor.category,
        "subcategory": vendor.subcategory,
        "specializations": vendor.specializations or [],
        **specialty_fields(vendor),
        "years_experience": vendor.years_experience,
        "business_name": vendor.business_name,
        "rating": vendor.rating,
        "num_events": vendor.num_events,
        "tags": [],
    }


def get_vendor(*, vendor_id: str, db: Session) -> dict:
    """Return a single vendor's full profile including tags. Raises 404 if not found."""
    row = (
        db.query(Vendor, User)
        .join(User, Vendor.user_id == User.user_id)
        .filter(Vendor.vendor_id == vendor_id)
        .first()
    )
    if not row or row[0].hidden_at is not None:
        raise VendorError(404, "Vendor not found")
    v, u = row
    listing = directory.is_directory(v)
    return {
        "vendor_id": v.vendor_id,
        "user_id": v.user_id,
        "bio": v.bio,
        "category": v.category,
        "subcategory": v.subcategory,
        "specializations": v.specializations or [],
        **specialty_fields(v),
        "rating": v.rating,
        "num_events": v.num_events,
        "travel_radius_miles": v.travel_radius_miles,
        "open_to_long_distance": v.open_to_long_distance,
        "open_to_price_negotiation": v.open_to_price_negotiation,
        "open_to_location_negotiation": v.open_to_location_negotiation,
        "business_name": v.business_name,
        "f_name": u.f_name,
        "l_name": u.l_name,
        "location": directory.public_location(v, u),
        "pfp_url": u.pfp_url,
        # Public contact — surfaced on the storefront so clients can reach out.
        # A directory listing's account is Jorna's house account, whose details
        # aren't the business's; its own come from POST /vendors/{id}/contact.
        "email": None if listing else u.email,
        "phone": None if listing else u.phone,
        **directory.listing_fields(v),
        "website_url": v.website_url,
        "contact_available": directory.contact_available(v),
        "tags": sorted(t.name for t in v.tags),
        "instagram_username": v.instagram_username,
        "instagram_tags": v.instagram_tags or [],
        # "stripe" (protected, escrow-held) or "manual" (paid directly via
        # Venmo/Zelle) — a client needs this before booking, so it's public.
        # venmo_handle/zelle_contact stay private until an actual booking
        # exists (see bundle_service._booking_summary).
        "payment_method": v.payment_method,
        # Only meaningful when payment_method is "stripe": a client can still
        # send this vendor a request while it's False, but checkout will
        # refuse the charge until Stripe Connect onboarding finishes (see
        # stripe_service's stripe_onboarding_complete checks) — surfaced here
        # so that failure doesn't land only at the payment step, after a
        # client has already gotten the vendor to approve a request.
        "stripe_ready": v.stripe_onboarding_complete,
    }


def get_my_vendor(*, user_id: str, db: Session) -> dict:
    """Return the authenticated user's vendor profile. Raises 404 if no vendor exists."""
    row = (
        db.query(Vendor, User)
        .join(User, Vendor.user_id == User.user_id)
        .filter(Vendor.user_id == user_id)
        .first()
    )
    if not row:
        raise VendorError(404, "Vendor profile not found for this user")
    v, u = row
    return {
        "vendor_id": v.vendor_id,
        "user_id": v.user_id,
        # Set when the business took over a Jorna listing (DECISIONS #78).
        "claimed_at": v.claimed_at.isoformat() if v.claimed_at else None,
        "bio": v.bio,
        "category": v.category,
        "subcategory": v.subcategory,
        "specializations": v.specializations or [],
        **specialty_fields(v),
        "rating": v.rating,
        "num_events": v.num_events,
        "travel_radius_miles": v.travel_radius_miles,
        "open_to_long_distance": v.open_to_long_distance,
        "open_to_price_negotiation": v.open_to_price_negotiation,
        "open_to_location_negotiation": v.open_to_location_negotiation,
        "business_name": v.business_name,
        "f_name": u.f_name,
        "l_name": u.l_name,
        "location": u.location,
        "pfp_url": u.pfp_url,
        "tags": sorted(t.name for t in v.tags),
        "instagram_username": v.instagram_username,
        "instagram_tags": v.instagram_tags or [],
        "payment_method": v.payment_method,
        "venmo_handle": v.venmo_handle,
        "zelle_contact": v.zelle_contact,
        "default_deposit_percent": v.default_deposit_percent,
        "default_cancellation_window_hours": v.default_cancellation_window_hours,
        "default_overtime_rate_cents": v.default_overtime_rate_cents,
        "default_addon_rate_cents": v.default_addon_rate_cents,
        "default_contract_terms": v.default_contract_terms,
        "default_guest_count_mode": v.default_guest_count_mode,
        "years_experience": v.years_experience,
        "contract_hold_days": v.contract_hold_days,
        "allows_overlapping_bookings": bool(v.allows_overlapping_bookings),
        "default_payment_plan": v.default_payment_plan,
        "negotiation_locks": v.negotiation_locks or [],
        # Private: only this, the vendor's own profile, returns it. False
        # until they've given one, so the dashboard can ask for it.
        "address": addr.read(v),
        "address_complete": addr.read(v) is not None,
    }


def _set_base_address(vendor: Vendor, address: dict | None, db: Session) -> None:
    """Store where the vendor travels from, and move their pin to it.

    The pin is the account's latitude/longitude, set at sign-up and never
    since: PATCH /users/me changes `location` but not the pin, so a vendor
    who moved kept being measured from where they signed up. Every save that
    gives an address looks it up again, changed or not, so saving the same
    address once the geocoder answers fixes a pin it missed. One the geocoder
    can't place keeps the previous pin rather than drop the vendor from
    search; scripts/backfill_pins.py moves it later.
    """
    addr.write(vendor, address)
    if not address:
        return
    found = addr.pin(address)
    if found:
        user = db.query(User).filter(User.user_id == vendor.user_id).first()
        if user:
            user.latitude, user.longitude = found


def update_vendor(*, user_id: str, update_data: dict, db: Session) -> dict:
    """Apply *update_data* (partial) to the vendor profile and return the updated profile."""
    vendor = db.query(Vendor).filter(Vendor.user_id == user_id).first()
    if not vendor:
        raise VendorError(404, "Vendor profile not found for this user")
    
    # Validate category if provided
    if "category" in update_data:
        from app.models.schemas import VendorCategory
        try:
            VendorCategory(update_data["category"])
        except ValueError:
            raise VendorError(400, f"Invalid category: {update_data['category']}")

    # Validate subcategory against the (possibly updated) category
    if "subcategory" in update_data and update_data["subcategory"] is not None:
        from app.models.schemas import VENDOR_SUBCATEGORIES
        cat = update_data.get("category") or vendor.category
        valid = VENDOR_SUBCATEGORIES.get(cat, [])
        if valid and update_data["subcategory"] not in valid:
            raise VendorError(400, f"Invalid subcategory '{update_data['subcategory']}' for category '{cat}'. Valid: {valid}")
    
    # Validate travel_radius_miles if provided
    if "travel_radius_miles" in update_data:
        radius = update_data["travel_radius_miles"]
        if not isinstance(radius, int) or radius < 1 or radius > 500:
            raise VendorError(400, "Travel radius must be an integer between 1 and 500 miles")
    
    if "instagram_username" in update_data:
        ig = (update_data["instagram_username"] or "").strip().lstrip("@") or None
        # Check uniqueness if setting a new value
        if ig and ig != vendor.instagram_username:
            conflict = db.query(Vendor).filter(Vendor.instagram_username == ig).first()
            if conflict:
                raise VendorError(400, "That Instagram account is already linked to another vendor")
        update_data["instagram_username"] = ig

    if "payment_method" in update_data and update_data["payment_method"] not in ("stripe", "manual"):
        raise VendorError(400, "payment_method must be 'stripe' or 'manual'")

    if "venmo_handle" in update_data:
        update_data["venmo_handle"] = (update_data["venmo_handle"] or "").strip() or None

    if "zelle_contact" in update_data:
        update_data["zelle_contact"] = (update_data["zelle_contact"] or "").strip() or None

    # Escrow disabled → manual is the only payment track, and it needs
    # somewhere for a client to actually send money. Only enforced when this
    # update actually touches a payment field — an unrelated save (e.g. bio
    # during an earlier onboarding step, before payment info is ever set)
    # must not be blocked by a requirement it isn't trying to satisfy yet.
    # Checked against the resulting state, not just this request's fields, so
    # e.g. clearing venmo_handle with no zelle_contact on file still errors.
    # See docs/DECISIONS.md #12.
    touches_payment_fields = bool({"payment_method", "venmo_handle", "zelle_contact"} & update_data.keys())
    if not ESCROW_ENABLED and touches_payment_fields:
        if update_data.get("payment_method", "manual") != "manual":
            raise VendorError(400, "payment_method must be 'manual' — Stripe escrow is currently disabled")
        resulting_venmo = update_data.get("venmo_handle", vendor.venmo_handle)
        resulting_zelle = update_data.get("zelle_contact", vendor.zelle_contact)
        if not resulting_venmo and not resulting_zelle:
            raise VendorError(400, "Add a Venmo handle or Zelle contact so clients can pay you")

    if "address" in update_data:
        _set_base_address(vendor, update_data.pop("address"), db)

    if "specialties" in update_data or "specializations" in update_data:
        apply_specialties(
            vendor,
            specialties=update_data.pop("specialties", None),
            specializations=update_data.pop("specializations", None),
        )

    for field, value in update_data.items():
        if field in ["bio", "category", "subcategory", "specializations", "travel_radius_miles",
                     "open_to_long_distance", "open_to_price_negotiation",
                     "open_to_location_negotiation", "instagram_username",
                     "payment_method", "venmo_handle", "zelle_contact",
                     "default_deposit_percent", "default_cancellation_window_hours",
                     "default_overtime_rate_cents", "default_addon_rate_cents",
                     "default_contract_terms", "default_guest_count_mode",
                     "years_experience", "contract_hold_days", "default_payment_plan",
                     "allows_overlapping_bookings",
                     "negotiation_locks", "business_name", "vibes", "traditions"]:
            if field == "allows_overlapping_bookings" and value is None:
                continue  # not nullable: null means "leave it"
            setattr(vendor, field, value)
    
    db.commit()
    db.refresh(vendor)
    # Return updated vendor profile
    return get_my_vendor(user_id=user_id, db=db)


def list_vendors(
    *,
    db: Session,
    category: str | None = None,
    subcategory: str | None = None,
    tag: str | None = None,
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """Return a paginated list of vendors with basic user info joined in."""
    from sqlalchemy import or_

    query = db.query(Vendor, User).join(User, Vendor.user_id == User.user_id).filter(directory.visible())
    # A vendor is in a category if they say so or if they sell something in it.
    # The second half is what keeps them findable now that signup no longer asks
    # — an unset category is stored as "other", which is a placeholder rather
    # than an answer.
    #
    # EXISTS rather than a join to Service: this returns vendors, and joining
    # would repeat one per matching service, inflating `total` and tearing holes
    # in the pagination below.
    if category:
        query = query.filter(
            or_(
                Vendor.category == category,
                db.query(Service)
                .filter(
                    Service.vendor_id == Vendor.vendor_id,
                    Service.category == category,
                    Service.status == "active",
                )
                .exists(),
            )
        )
    if subcategory:
        query = query.filter(
            or_(
                Vendor.subcategory == subcategory,
                db.query(Service)
                .filter(
                    Service.vendor_id == Vendor.vendor_id,
                    Service.subcategory == subcategory,
                    Service.status == "active",
                )
                .exists(),
            )
        )
    if tag:
        normalized = _normalize_tag(tag)
        query = (
            query.join(vendor_tags, Vendor.vendor_id == vendor_tags.c.vendor_id)
                 .join(Tag, vendor_tags.c.tag_id == Tag.tag_id)
                 .filter(Tag.name == normalized)
        )
    total = query.count()
    rows = query.offset(offset).limit(limit).all()
    items = [
        {
            "vendor_id": v.vendor_id,
            "user_id": v.user_id,
            "bio": v.bio,
            "category": v.category,
            "subcategory": v.subcategory,
            "rating": v.rating,
            "num_events": v.num_events,
            "business_name": v.business_name,
            "f_name": u.f_name,
            "l_name": u.l_name,
            "location": directory.public_location(v, u),
            "pfp_url": u.pfp_url,
            "tags": [t.name for t in v.tags],
            **directory.listing_fields(v),
            "payment_method": v.payment_method,
            "stripe_ready": v.stripe_onboarding_complete,
        }
        for v, u in rows
    ]
    return {"items": items, "total": total, "limit": limit, "offset": offset}


def _search_estimate(
    price: float | None,
    price_unit: str | None,
    *,
    guests: int | None = None,
    days: int | None = None,
    hours: float | None = None,
    performers: int | None = None,
    included_hours: float | None = None,
    overtime_rate_cents: int | None = None,
) -> float | None:
    """What a listing would cost for the event the client described, in dollars.

    Priced by pricing.package_total_cents, the same pricer as the booking,
    so the marketplace and the booking agree on what "per head" means and on
    a package's included hours. A flat or unrecognised unit is already a
    total. A rate whose quantity wasn't given returns None. So does an
    unpriced listing — $0 isn't a price to sort to the top. Hours cap at 24,
    the longest window a booking accepts.
    """
    from app.services.pricing import Quantities, package_total_cents

    if (price or 0.0) <= 0:
        return None
    cents = package_total_cents(
        price, price_unit,
        Quantities(guests=guests, performers=performers, days=days, hours=hours),
        included_hours=included_hours, overtime_rate_cents=overtime_rate_cents,
    )
    return None if cents is None else round(cents / 100, 2)


def search_vendors(
    *,
    service_name: str = "",
    latitude: float | None = None,
    longitude: float | None = None,
    category: str | None = None,
    subcategory: str | None = None,
    state: str | None = None,
    tag: str | None = None,
    min_price: float | None = None,
    max_price: float | None = None,
    min_rating: float | None = None,
    sort_by: str = "distance",
    limit: int = 20,
    offset: int = 0,
    services: list[str] | None = None,
    guests: int | None = None,
    days: int | None = None,
    hours: float | None = None,
    performers: int | None = None,
    db: Session,
) -> dict:
    """Search vendors offering a service. When coordinates are given, results are
    filtered by distance and can sort by it — a traveling vendor against their own
    travel radius from where they're based, a venue against where the building
    actually stands. When they aren't (e.g. the swap picker only knows the event's
    state), the location filter falls back to a `state` match against the vendor's
    own location — coarse, and see the note there — and distance is omitted. `category`
    matches a vendor's category OR subcategory, so simplified keys like "dj" work
    alongside canonical ones like "music_entertainment".

    `guests`/`days`/`hours`/`performers` are the client's event, as far as they've
    told us. Each row gets an `estimated_total` from them, and price sorting and
    the price bounds read that total — see _search_estimate.
    """
    from sqlalchemy import and_, or_

    from app.utils.location import VENUE_MAX_DISTANCE_MILES

    query = (
        db.query(Vendor, Service, User)
        .join(Service, Vendor.vendor_id == Service.vendor_id)
        .join(User, Vendor.user_id == User.user_id)
        # A search row is a bookable listing; hidden/archived packages aren't,
        # and nor is anything of a hidden directory listing's.
        .filter(Service.status == "active", directory.visible())
    )
    if service_name:
        query = query.filter(Service.name.ilike(f"%{service_name}%"))
    if category:
        # Service-first, matching what this endpoint returns: a row here is one
        # vendor paired with one of their listings, so the question is what that
        # listing is — not what its owner mostly does. Filtering on the vendor
        # put a DJ's lighting service in the results for "dj", and left a vendor
        # who sells across two categories findable under only one of them.
        #
        # The vendor's own category is still consulted, but only for a service
        # that has none of its own: Service.category is nullable, and rows
        # predating service-level categorisation would otherwise vanish.
        query = query.filter(
            or_(
                Service.category == category,
                Service.subcategory == category,
                and_(
                    Service.category.is_(None),
                    or_(Vendor.category == category, Vendor.subcategory == category),
                ),
            )
        )
    if subcategory:
        # Service-first: narrow to the exact specialty so e.g. a "dj" slot lists
        # DJ services only, not every music_entertainment service (dhol included).
        query = query.filter(Service.subcategory == subcategory)
    if services is not None:
        # The taxonomy's way (DECISIONS #35): packages that are one of these
        # services, a group standing for all of its own.
        query = query.filter(Service.service_key.in_(taxonomy.expand(*services)))
    # No coords → filter by the event's state string instead (best-effort).
    #
    # KNOWN GAP: for a venue this asks the wrong question — it matches the
    # owner's home state, and they may live nowhere near the building. Matching
    # Service.location instead was tried and reverted: it's a free-text street
    # address, so a two-letter code substring-matches inside ordinary words
    # ("MA" in "1 Market St"), trading a wrong-state venue for a wrong-state
    # match. Fixing it properly needs a structured state on the service rather
    # than a heuristic over an address. The coordinate path below is exact and
    # is what the app uses whenever a city is picked rather than free-typed.
    if state and state.strip() and state.strip().upper() != "TBD":
        query = query.filter(User.location.ilike(f"%{state.strip()}%"))
    if tag:
        normalized = _normalize_tag(tag)
        query = (
            query.join(vendor_tags, Vendor.vendor_id == vendor_tags.c.vendor_id)
                 .join(Tag, vendor_tags.c.tag_id == Tag.tag_id)
                 .filter(Tag.name == normalized)
        )
    # min_price/max_price are applied after the estimate below, not here: a
    # "$500 max" has to mean the event's total for a per-person caterer once the
    # guest count is known, and that isn't a column.
    if min_rating is not None:
        query = query.filter(Vendor.rating >= min_rating)

    results = query.all()
    have_coords = latitude is not None and longitude is not None

    nearby_vendors: list[dict] = []
    for vendor, service, user in results:
        distance_miles: float | None = None
        if have_coords:
            if service.category == "venue":
                # A venue is where the event happens, so it qualifies on where
                # the building stands — never on its owner's address or their
                # travel radius, and open_to_long_distance cannot waive it (a
                # building does not travel). Same rule as the bundle builder.
                # No coordinates means an unknowable distance, which is exactly
                # what this excludes; venue services created through the API
                # always carry them.
                if service.venue_latitude is None or service.venue_longitude is None:
                    continue
                distance_miles = calculate_distance_miles(
                    latitude, longitude, service.venue_latitude, service.venue_longitude
                )
                if distance_miles > VENUE_MAX_DISTANCE_MILES:
                    continue
            else:
                # Can't place a vendor with no coords relative to the event.
                # A vendor's own pin comes first (every directory listing
                # shares one account, so the account's can't place them).
                pin_lat, pin_lng = directory.vendor_pin(vendor, user)
                if pin_lat is None or pin_lng is None:
                    continue
                distance_miles = calculate_distance_miles(latitude, longitude, pin_lat, pin_lng)
                if not (vendor.open_to_long_distance or distance_miles <= vendor.travel_radius_miles):
                    continue
        estimated_total = _search_estimate(
            service.price, service.price_unit,
            guests=guests, days=days, hours=hours, performers=performers,
            included_hours=service.included_hours, overtime_rate_cents=service.overtime_rate_cents,
        )
        # What the price bounds compare: the total when there is one, else the
        # bare rate — which is all they ever compared before quantities existed.
        comparable = estimated_total if estimated_total is not None else (service.price or 0)
        # A package with no price can't be inside or outside a price range.
        if (min_price is not None or max_price is not None) and service.price_source == "on_request":
            continue
        if min_price is not None and comparable < min_price:
            continue
        if max_price is not None and comparable > max_price:
            continue
        nearby_vendors.append(
            {
                "vendor_id": vendor.vendor_id,
                "user_id": user.user_id,
                "business_name": vendor.business_name,
                "first_name": user.f_name,
                "last_name": user.l_name,
                "category": vendor.category,
                # A result row is a vendor+service pair, so the row has to name
                # which service it is — without this a card can show a listing
                # but has no way to link to it.
                "service_id": service.service_id,
                "service_name": service.name,
                "service_price": service.price,
                # What the rate is per (person, hour, event…), so a card can
                # say "$62 per person" rather than a bare $62 beside an $8,500
                # venue.
                "service_price_unit": service.price_unit,
                # DECISIONS #77: "typical" shows price_low..price_high,
                # "on_request" shows no price at all.
                "price_source": service.price_source or "vendor",
                "price_low": service.price_low,
                "price_high": service.price_high,
                "price_checked_on": service.price_checked_on,
                # Rate x the client's quantity, or the flat price. None when the
                # unit needs a quantity the client hasn't given — not zero, and
                # not the rate: "$38" isn't what a 200-guest dinner costs.
                "estimated_total": None if service.price_source == "on_request" else estimated_total,
                "distance_miles": round(distance_miles, 2) if distance_miles is not None else None,
                # The vendor's blended rating across everything they sell. Kept
                # under this name because min_rating and sort_by=rating filter on
                # it, and a card falls back to it for an unreviewed listing.
                "rating": vendor.rating,
                # This listing's own record. A result row is a vendor+service
                # pair and the card leads with the service, so this is the number
                # that actually describes what's being shown.
                "service_rating": service.rating,
                "service_num_reviews": service.num_reviews,
                "location": directory.public_location(vendor, user),
                **directory.listing_fields(vendor),
                "pfp_url": user.pfp_url,
                # This listing's own photo, not the vendor's avatar — a card
                # leads with the service (see the comment above on why category
                # filtering is service-first too), so it should show what's
                # being sold, not who's selling it. Falls back to pfp_url only
                # when the service itself has no photo yet.
                "service_photo_url": _service_cover_url(service.media),
                "travel_radius_miles": vendor.travel_radius_miles,
                "open_to_long_distance": vendor.open_to_long_distance,
                "tags": [t.name for t in vendor.tags],
                "payment_method": vendor.payment_method,
                "stripe_ready": vendor.stripe_onboarding_complete,
            }
        )

    sort_keys = {
        "rating": lambda x: -(x["rating"] or 0),
        # Cheapest event first, which is the total, not the rate: a $38-a-head
        # caterer isn't cheaper than a $2,000 flat one at 200 guests. Rows whose
        # total can't be worked out yet go last, by rate among themselves, rather
        # than being ranked against totals they aren't comparable to.
        "price": lambda x: (
            x["estimated_total"] is None,
            x["estimated_total"] if x["estimated_total"] is not None else (x["service_price"] or 0),
        ),
        "distance": lambda x: x["distance_miles"] if x["distance_miles"] is not None else float("inf"),
    }
    nearby_vendors.sort(key=sort_keys.get(sort_by, sort_keys["distance"]))

    total = len(nearby_vendors)
    return {
        "items": nearby_vendors[offset: offset + limit],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


# ── Vendor deletion ───────────────────────────────────────────────────


def delete_vendor(*, user_id: str, db: Session) -> None:
    """Delete the vendor profile for *user_id*, including services and availability slots."""
    from sqlalchemy import delete as sql_delete
    vendor = db.query(Vendor).filter(Vendor.user_id == user_id).first()
    if not vendor:
        raise VendorError(404, "Vendor profile not found for this user")
    vendor_id = vendor.vendor_id
    from app.db.models import ListingContact
    db.query(ListingContact).filter(ListingContact.vendor_id == vendor_id).delete(synchronize_session=False)
    db.execute(sql_delete(VendorAvailability).where(VendorAvailability.vendor_id == vendor_id))
    for service in db.query(Service).filter(Service.vendor_id == vendor_id).all():
        for url in list(service.media or []):
            from app.services.storage_service import delete_service_image
            delete_service_image(url)
        db.delete(service)
    db.execute(vendor_tags.delete().where(vendor_tags.c.vendor_id == vendor_id))
    db.delete(vendor)
    db.commit()


# ── Availability CRUD ─────────────────────────────────────────────────


def get_availability(*, vendor_id: str, db: Session) -> list[dict]:
    slots = db.query(VendorAvailability).filter(VendorAvailability.vendor_id == vendor_id).all()
    return [
        {
            "availability_id": s.availability_id,
            "day_of_week": s.day_of_week,
            "start_time": s.start_time,
            "end_time": s.end_time,
        }
        for s in slots
    ]


def set_availability(*, user_id: str, slots: list[dict], db: Session) -> list[dict]:
    """Replace all availability slots for the vendor with the provided list."""
    vendor = db.query(Vendor).filter(Vendor.user_id == user_id).first()
    if not vendor:
        raise VendorError(404, "Vendor profile not found for this user")
    db.query(VendorAvailability).filter(VendorAvailability.vendor_id == vendor.vendor_id).delete()
    for slot in slots:
        day = slot["day_of_week"]
        if not (0 <= day <= 6):
            raise VendorError(400, "day_of_week must be 0 (Monday) – 6 (Sunday)")
        db.add(VendorAvailability(
            vendor_id=vendor.vendor_id,
            day_of_week=day,
            start_time=slot["start_time"],
            end_time=slot["end_time"],
        ))
    db.commit()
    return get_availability(vendor_id=vendor.vendor_id, db=db)


# ── Tag management ────────────────────────────────────────────────────


def add_tag_to_vendor(*, vendor_id: str, tag_name: str, db: Session) -> dict:
    """Add a normalized tag to a vendor. Creates the tag row if it doesn't exist yet."""
    vendor = db.query(Vendor).filter(Vendor.vendor_id == vendor_id).first()
    if not vendor:
        raise VendorError(404, "Vendor not found")

    normalized = _normalize_tag(tag_name)
    if not normalized:
        raise VendorError(400, "Tag name cannot be empty")
    if len(normalized) > 100:
        raise VendorError(400, "Tag name must be 100 characters or fewer")

    tag = db.query(Tag).filter(Tag.name == normalized).first()
    if not tag:
        tag = Tag(name=normalized)
        db.add(tag)
        db.flush()  # assign tag_id without committing

    if len(vendor.tags) >= 20:
        raise VendorError(400, "Vendors may not have more than 20 tags")

    if tag not in vendor.tags:
        vendor.tags.append(tag)
        db.commit()

    return {"tag": tag.name}


def remove_tag_from_vendor(*, vendor_id: str, tag_name: str, db: Session) -> dict:
    """Remove a tag from a vendor's profile."""
    vendor = db.query(Vendor).filter(Vendor.vendor_id == vendor_id).first()
    if not vendor:
        raise VendorError(404, "Vendor not found")

    normalized = _normalize_tag(tag_name)
    tag = db.query(Tag).filter(Tag.name == normalized).first()
    if not tag or tag not in vendor.tags:
        raise VendorError(404, f"Tag '{normalized}' not found on this vendor")

    vendor.tags.remove(tag)
    db.commit()
    return {"message": f"Tag '{normalized}' removed"}


def get_vendor_tags(*, vendor_id: str, db: Session) -> list[str]:
    """Return all tag names for a given vendor, sorted alphabetically."""
    vendor = db.query(Vendor).filter(Vendor.vendor_id == vendor_id).first()
    if not vendor:
        raise VendorError(404, "Vendor not found")
    return sorted(t.name for t in vendor.tags)


def list_all_tags(*, db: Session) -> list[str]:
    """Return every tag name in the system, sorted alphabetically."""
    return [t.name for t in db.query(Tag).order_by(Tag.name).all()]
