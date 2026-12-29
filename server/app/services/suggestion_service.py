"""Suggest vendors (plan v2, PR 4): one plan for one function of an event.

Three steps, each its own function so each can be tested alone:

1. `candidates` — the active packages in a slot that could do the job: their
   vendor is free on the date (only a confirmed booking blocks) and near
   enough (a venue by where it stands, anyone else by their travel radius).
2. `score` — 0 to 1 from budget, access, vibe and reviews, plus a small
   tradition bonus. Every number is in suggestion_config.
3. `build_plan` — the best package per slot, traded down while the plan is
   more than 10% over budget, traded up while a clearly better one still
   fits, with the next few per slot as alternatives.

`suggest` runs the three and logs the run; `accept` puts picks on the event
as drafts (nothing reaches a vendor until the client sends them) and takes
them off again. DECISIONS #73.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import and_, case, or_
from sqlalchemy.orm import Session

from app import taxonomy
from app.services import directory
from app.db.models import (
    Booking,
    Bundle,
    Event,
    EventFunction,
    Service,
    SuggestionRun,
    User,
    Vendor,
)
from app.services import suggestion_config as cfg
from app.services.names import vendor_display_name
from app.services.vibe_board_service import client_words
from app.taxonomy.data import VIBE_GROUPS
from app.utils.location import VENUE_MAX_DISTANCE_MILES, calculate_distance_miles


class SuggestionError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


@dataclass
class Ask:
    """What one run is asked: the function's when, where and who, and the
    client's budget, vibe and traditions."""

    anchor: tuple[float, float]
    budget_cents: int
    shares: dict[str, int]
    date_iso: str | None = None
    date_end: str | None = None
    time_start: str | None = None
    time_end: str | None = None
    guest_count: int | None = None
    performer_count: int | None = None
    words: dict[str, int] = field(default_factory=dict)
    traditions: list[str] = field(default_factory=list)
    busy: set[str] = field(default_factory=set)  # vendors booked that day
    on_event: dict[str, set[str]] = field(default_factory=dict)  # slot → vendors already added


@dataclass
class Option:
    """One package that could fill a slot, and what it scored."""

    slot: str
    service: Service
    vendor: Vendor
    user: User
    price_cents: int | None
    distance: float
    radius: float  # the vendor's travel radius, or the venue maximum
    stretched: bool = False
    on_event: bool = False
    score: float = 0.0
    matched_vibes: list[str] = field(default_factory=list)


# ── Small helpers ─────────────────────────────────────────────────────

def _group(slot: str) -> str | None:
    """The taxonomy group a slot is in: "photography" → photo_video."""
    target = taxonomy.bundle_slot(slot) or slot
    return target if taxonomy.is_group(target) else taxonomy.group_of(target)


def is_venue(slot: str) -> bool:
    return _group(slot) == "venues"


def split_budget(budget_cents: int, slots: list[str], fixed: dict[str, float] | None = None) -> dict[str, int]:
    """Each slot's share of the budget, in cents. Slots the client set a
    figure for keep it; the rest of the budget is split across the others by
    their typical share."""
    fixed_cents = {s: round(v * 100) for s, v in (fixed or {}).items() if s in slots}
    rest = max(0, budget_cents - sum(fixed_cents.values()))
    weights = {s: cfg.BUDGET_SHARES.get(s, cfg.OTHER_SLOT_SHARE) for s in slots if s not in fixed_cents}
    total = sum(weights.values()) or 1
    shares = {s: round(rest * w / total) for s, w in weights.items()}
    return {s: fixed_cents.get(s, shares.get(s, 0)) for s in slots}


def _confirmed():
    """SQL: a booking that takes its vendor's date (Dec 3: only confirmed
    bookings block a suggestion). Approved or paid, with no contract or a
    signed one. An unsigned contract's hold doesn't count, unlike for the
    marketplace's date filter (booking_service.commits_vendor_date)."""
    from app.services.booking_service import LOCKED_BOOKING_STATUSES, overlap_allowed_vendor_ids

    # A vendor who takes overlapping bookings is never busy (DECISIONS #74).
    return and_(
        Booking.status.in_(LOCKED_BOOKING_STATUSES),
        Booking.vendor_id.notin_(overlap_allowed_vendor_ids()),
        or_(Booking.contract_token.is_(None), Booking.signed_at.isnot(None)),
    )


def busy_vendor_ids(ask: Ask, db: Session) -> set[str]:
    """Vendors with a confirmed booking that collides with the function. No
    settled date, nobody is busy."""
    from app.services.booking_service import booking_blocks

    if not ask.date_iso or ask.date_iso == "TBD":
        return set()
    end = ask.date_end or ask.date_iso
    booking_end = case((Booking.date_end.isnot(None), Booking.date_end), else_=Booking.date_iso)
    rows = db.query(Booking).filter(_confirmed(), Booking.date_iso <= end, booking_end >= ask.date_iso)
    return {
        b.vendor_id for b in rows
        if booking_blocks(
            b, date_iso=ask.date_iso, date_end=ask.date_end,
            time_start=ask.time_start, time_end=ask.time_end,
        )
    }


# ── 1. Candidates ─────────────────────────────────────────────────────

def candidates(slot: str, ask: Ask, db: Session, *, stretch: float = 1.0) -> list[Option]:
    """Packages that could fill *slot*: active, of a service the slot takes,
    from a vendor who is free and in range. *stretch* widens every range."""
    from app.services.pricing import quantities, service_total_cents

    q = quantities(
        guest_count=ask.guest_count, performer_count=ask.performer_count,
        date_iso=ask.date_iso, date_end=ask.date_end,
        time_start=ask.time_start, time_end=ask.time_end,
    )
    rows = (
        db.query(Service, Vendor, User)
        .join(Vendor, Service.vendor_id == Vendor.vendor_id)
        .join(User, Vendor.user_id == User.user_id)
        .filter(Service.service_key.in_(taxonomy.slot_services(slot)), Service.status == "active")
        .filter(directory.visible())
        .all()
    )
    already = ask.on_event.get(slot, set())
    if slot in cfg.ONE_PER_EVENT and already:
        rows = [r for r in rows if r[1].vendor_id in already]

    out = []
    for service, vendor, user in rows:
        if vendor.vendor_id in ask.busy:
            continue
        # A venue is where it stands; anyone else travels from their pin.
        # Either one unplaced can't be measured, and is left out (Dec 3).
        if is_venue(slot):
            where = (service.venue_latitude, service.venue_longitude)
            radius, waived = VENUE_MAX_DISTANCE_MILES, False
        else:
            where = directory.vendor_pin(vendor, user)
            radius, waived = vendor.travel_radius_miles or 0, vendor.open_to_long_distance
        if where[0] is None or where[1] is None:
            continue
        distance = calculate_distance_miles(ask.anchor[0], ask.anchor[1], where[0], where[1])
        if distance > radius * stretch and not waived:
            continue
        # A directory package on request has no price to weigh (DECISIONS #77).
        unpriced = service.negotiable or service.price_source == "on_request"
        price = None if unpriced else service_total_cents(service, q)
        out.append(Option(
            slot=slot, service=service, vendor=vendor, user=user, price_cents=price,
            distance=distance, radius=radius, stretched=distance > radius and not waived,
            on_event=vendor.vendor_id in already,
        ))
    return out


# ── 2. Scores ─────────────────────────────────────────────────────────

def budget_score(price_cents: int | None, share_cents: int) -> float:
    if price_cents is None:
        return cfg.UNPRICED_BUDGET_SCORE
    if price_cents <= share_cents:
        return 1.0
    if share_cents <= 0:
        return 0.0
    over = price_cents / share_cents - 1
    return max(0.0, 1 - over / cfg.OVER_SHARE_ZERO)


def access_score(distance: float, radius: float) -> float:
    """1 next door, easing to 0.6 at the edge of the radius; past it (a
    vendor who travels anyway, or a stretched search), 0.4 and falling."""
    radius = max(radius, 1.0)
    if distance <= radius:
        return 1 - 0.4 * distance / radius
    return 0.4 * radius / distance


def vibe_score(package_words: list[str], words: dict[str, int]) -> tuple[float, list[str]]:
    """The share of the client's word weight the package's words cover, and
    the words that matched (shown as chips). A client who skipped the board
    has no words; vibe then carries no weight, and this scores nothing."""
    if not words:
        return 0.0, []
    if not package_words:
        return cfg.NO_VIBE_SCORE, []
    matched = [w for w in package_words if w in words]
    return sum(words[w] for w in matched) / sum(words.values()), matched


def review_score(rating: float | None, count: int | None) -> float:
    if not count:
        return cfg.NO_REVIEWS_SCORE
    smoothed = (rating * count + cfg.TYPICAL_RATING * cfg.RATING_PULL) / (count + cfg.RATING_PULL)
    return (smoothed - 1) / 4


def tradition_bonus(vendor_traditions: list[str] | None, wanted: list[str]) -> float:
    if not wanted or not vendor_traditions:
        return 0.0
    covered = set(wanted) & set(vendor_traditions)
    if covered == set(wanted):
        return cfg.TRADITION_BONUS_ALL
    return cfg.TRADITION_BONUS_SOME if covered else 0.0


def vibe_weight(slot: str, words: dict[str, int]) -> float:
    if not words:  # the client skipped the board
        return 0.0
    group = _group(slot)
    if group in VIBE_GROUPS:
        return cfg.VIBE_WEIGHT_VISUAL
    return cfg.VIBE_WEIGHT_CATERING if group == "food_drink" else 0.0


def score(option: Option, ask: Ask) -> Option:
    """Fill in *option*'s score and matched words, and return it."""
    vibe, option.matched_vibes = vibe_score(option.service.vibes or option.vendor.vibes or [], ask.words)
    parts = [
        (cfg.BUDGET_WEIGHT, budget_score(option.price_cents, ask.shares.get(option.slot, 0))),
        (cfg.ACCESS_WEIGHT, access_score(option.distance, option.radius)),
        (cfg.REVIEWS_WEIGHT, review_score(option.service.rating, option.service.num_reviews)),
        (vibe_weight(option.slot, ask.words), vibe),
    ]
    weighted = sum(w * s for w, s in parts) / sum(w for w, _ in parts)
    option.score = min(1.0, weighted + tradition_bonus(option.vendor.traditions, ask.traditions))
    return option


def ranked(slot: str, ask: Ask, db: Session) -> list[Option]:
    """A slot's options, best first: a vendor already on the event leads,
    then by score. Nobody in range: searched once more, wider."""
    options = candidates(slot, ask, db) or candidates(slot, ask, db, stretch=cfg.STRETCH)
    return sorted((score(o, ask) for o in options), key=lambda o: (not o.on_event, -o.score))


# ── 3. The plan ───────────────────────────────────────────────────────

def _total(picks: dict[str, Option | None]) -> int:
    return sum(p.price_cents for p in picks.values() if p and p.price_cents is not None)


def _choices(slot: str, picks: dict, options: dict[str, list[Option]]) -> list[Option]:
    """Options for *slot* whose vendor isn't picked for another slot."""
    taken = {p.vendor.vendor_id for s, p in picks.items() if p and s != slot}
    return [o for o in options[slot] if o.vendor.vendor_id not in taken]


def _best_swap(picks, options, better) -> tuple[str, Option] | None:
    """The swap *better* rates highest (it returns a sort key, or None to
    rule a swap out)."""
    best = None
    for slot, pick in picks.items():
        if pick is None:
            continue
        for option in _choices(slot, picks, options):
            key = better(pick, option)
            if key is not None and (best is None or key > best[0]):
                best = (key, slot, option)
    return (best[1], best[2]) if best else None


def build_plan(options: dict[str, list[Option]], budget_cents: int) -> dict[str, Option | None]:
    """The pick per slot, from each slot's ranked options."""
    picks: dict[str, Option | None] = {}
    for slot in options:
        picks[slot] = None
        choices = _choices(slot, picks, options)
        picks[slot] = choices[0] if choices else None

    # Over by more than the allowance: trade down where it loses least.
    def cheaper(pick, option):
        if pick.price_cents is None or option.price_cents is None or option.price_cents >= pick.price_cents:
            return None
        return option.score - pick.score

    while _total(picks) > budget_cents * (1 + cfg.ALLOWED_OVER):
        swap = _best_swap(picks, options, cheaper)
        if not swap:
            break
        picks[swap[0]] = swap[1]

    # Money left: trade up where it buys the most, if clearly better and it fits.
    def upgrade(pick, option):
        gain = option.score - pick.score
        if option.price_cents is None or gain < cfg.UPGRADE_MIN_GAIN:
            return None
        extra = option.price_cents - (pick.price_cents or 0)
        if _total(picks) + extra > budget_cents:
            return None
        return gain / max(extra, 1)

    while swap := _best_swap(picks, options, upgrade):
        picks[swap[0]] = swap[1]
    return picks


def alternatives(slot: str, picks: dict, options: dict[str, list[Option]]) -> list[Option]:
    pick = picks.get(slot)
    rest = [o for o in _choices(slot, picks, options) if pick is None or o.service is not pick.service]
    return rest[: cfg.ALTERNATIVES]


# ── Endpoints ─────────────────────────────────────────────────────────

def _own_event(event_id: str, user_id: str, db: Session) -> Event:
    event = db.query(Event).filter(Event.event_id == event_id).first()
    if not event or event.user_id != user_id:
        raise SuggestionError(404, "Event not found")
    return event


def _function(event: Event, function_id: str, db: Session) -> EventFunction:
    fn = db.query(EventFunction).filter(
        EventFunction.function_id == function_id, EventFunction.event_id == event.event_id,
    ).first()
    if not fn:
        raise SuggestionError(404, "Function not found")
    return fn


def _anchor(fn: EventFunction, event: Event) -> tuple[float, float]:
    """Where distance is measured from: the function's address, else the
    event's booked venue, else the event's own address."""
    for lat, lng in (
        (fn.latitude, fn.longitude),
        (event.venue_latitude, event.venue_longitude),
        (event.address_latitude, event.address_longitude),
    ):
        if lat is not None and lng is not None:
            return lat, lng
    raise SuggestionError(400, "Add the function's street address so we can find vendors near it.")


def _event_vendors(event: Event, db: Session) -> list[tuple[str, str | None]]:
    """(vendor_id, service_key) for every live booking on the event, sent or
    not: those on its plans, and direct contracts — by their own event (0104),
    or by the chat they were sent in. Dead ones (declined, cancelled,
    refunded) don't count, by the same rule as the booking's `is_dead`: a
    photographer the client cancelled mustn't become the only one offered."""
    from app.db.models import Conversation
    from app.services.booking_service import (
        _DEAD_BOOKING_STATUSES,
        _DEAD_VENUE_PAYMENT_STATUSES,
    )

    live = and_(
        Booking.status.notin_(_DEAD_BOOKING_STATUSES),
        Booking.payment_status.notin_(_DEAD_VENUE_PAYMENT_STATUSES),
    )
    on_plans = (
        db.query(Booking.vendor_id, Service.service_key)
        .join(Bundle, Booking.bundle_id == Bundle.bundle_id)
        .join(Service, Booking.service_id == Service.service_id)
        .filter(Bundle.event_id == event.event_id, live)
    )
    in_chat = (
        db.query(Booking.vendor_id, Service.service_key)
        .join(Conversation, or_(
            Booking.conversation_id == Conversation.conversation_id,
            Conversation.booking_id == Booking.booking_id,
        ))
        .join(Service, Booking.service_id == Service.service_id)
        .filter(Conversation.event_id == event.event_id, Booking.user_id == event.user_id, live)
    )
    direct = (
        db.query(Booking.vendor_id, Service.service_key)
        .join(Service, Booking.service_id == Service.service_id)
        .filter(Booking.event_id == event.event_id, Booking.user_id == event.user_id, live)
    )
    return list(dict.fromkeys([*on_plans.all(), *in_chat.all(), *direct.all()]))


def _slots_taken(event: Event, db: Session) -> dict[str, set[str]]:
    """One-per-event slot → the vendors already on the event in it."""
    taken: dict[str, set[str]] = {}
    for vendor_id, key in _event_vendors(event, db):
        for slot in cfg.ONE_PER_EVENT:
            if key in taxonomy.slot_services(slot):
                taken.setdefault(slot, set()).add(vendor_id)
    return taken


def _option_dict(o: Option) -> dict:
    from app.services.service_service import media_url

    media = o.service.media or []
    return {
        "service_id": o.service.service_id,
        "service_name": o.service.name,
        "vendor_id": o.vendor.vendor_id,
        "vendor_name": vendor_display_name(o.vendor, o.user),
        "price": o.service.price,
        "price_unit": o.service.price_unit,
        "price_cents": o.price_cents,
        "price_source": o.service.price_source or "vendor",
        "price_low": o.service.price_low,
        "price_high": o.service.price_high,
        "image_url": media_url(media[0]) if media else None,
        "rating": o.service.rating,
        "num_reviews": o.service.num_reviews,
        "score": round(o.score, 3),
        "matched_vibes": o.matched_vibes,
        "distance_miles": round(o.distance, 1),
        "stretched": o.stretched,
        "usual_radius_miles": o.radius,
        "on_event": o.on_event,
        **directory.listing_fields(o.vendor),
    }


def suggest(
    *, user_id: str, event_id: str, function_id: str, budget: float, slots: list[str],
    slot_budgets: dict[str, float] | None = None, performer_count: int | None = None, db: Session,
) -> dict:
    event = _own_event(event_id, user_id, db)
    fn = _function(event, function_id, db)
    slots = list(dict.fromkeys(slots))
    if unknown := [s for s in slots if not taxonomy.slot_services(s)]:
        raise SuggestionError(400, f"Unknown slot '{unknown[0]}'")
    budget_cents = round(budget * 100)

    ask = Ask(
        anchor=_anchor(fn, event),
        budget_cents=budget_cents,
        shares=split_budget(budget_cents, slots, slot_budgets),
        date_iso=fn.date_iso or event.date_iso,
        date_end=None if fn.date_iso else event.date_end,
        time_start=fn.time_start,
        time_end=fn.time_end,
        guest_count=fn.guest_count or event.guest_count,
        performer_count=performer_count,
        words=client_words(event.vibe_picks, db),
        traditions=event.traditions or [],
    )
    ask.busy = busy_vendor_ids(ask, db)
    for vendor_id, key in _event_vendors(event, db):
        for slot in slots:
            if key in taxonomy.slot_services(slot):
                ask.on_event.setdefault(slot, set()).add(vendor_id)

    options = {slot: ranked(slot, ask, db) for slot in slots}
    picks = build_plan(options, budget_cents)
    result = []
    for slot in slots:
        pick, alts = picks[slot], alternatives(slot, picks, options)
        result.append({
            "slot": slot,
            "share_cents": ask.shares[slot],
            "pick": _option_dict(pick) if pick else None,
            "alternatives": [_option_dict(o) for o in alts],
        })

    total = _total(picks)
    run = SuggestionRun(
        user_id=user_id, event_id=event.event_id, function_id=fn.function_id,
        inputs={
            "budget_cents": budget_cents, "slots": slots, "shares": ask.shares,
            "performer_count": performer_count, "words": ask.words, "traditions": ask.traditions,
        },
        shown={r["slot"]: [o["service_id"] for o in ([r["pick"]] if r["pick"] else []) + r["alternatives"]]
               for r in result},
        actions=[],
    )
    db.add(run)
    db.commit()
    return {
        "run_id": run.run_id,
        "budget_cents": budget_cents,
        "total_cents": total,
        "over_cents": max(0, total - budget_cents),
        # Slots whose pick has no price yet: the total leaves them out, and
        # says which.
        "unpriced_slots": [s for s in slots if picks[s] and picks[s].price_cents is None],
        "slots": result,
    }


def _draft_bundle(event: Event, fn: EventFunction, user_id: str, db: Session) -> Bundle:
    """The event's draft plan for this function's suggestions, made the first
    time one is added. Once sent it's no longer a draft, and the next pick
    starts a new one."""
    name = f"{fn.name} · suggested"
    bundle = db.query(Bundle).filter(
        Bundle.event_id == event.event_id, Bundle.user_id == user_id,
        Bundle.status == "draft", Bundle.name == name,
    ).first()
    if bundle:
        return bundle
    now = datetime.now(UTC)
    bundle = Bundle(
        user_id=user_id, name=name, event_name=event.name, status="draft",
        event_id=event.event_id, created_at=now, updated_at=now,
    )
    db.add(bundle)
    db.flush()
    return bundle


def accept(
    *, user_id: str, event_id: str, function_id: str, add: list[str], remove: list[str],
    run_id: str | None = None, performer_count: int | None = None, db: Session,
) -> dict:
    """Add packages to the event as drafts for this function, and take drafts
    off (removing a pick deletes its draft; one already sent is cancelled,
    as removing it from the plan always does)."""
    from app.services.booking_service import estimate_amount_cents, sync_event_venue
    from app.services.bundle_service import BundleError, remove_booking_from_bundle

    event = _own_event(event_id, user_id, db)
    fn = _function(event, function_id, db)

    for booking_id in remove:
        booking = db.query(Booking).filter(Booking.booking_id == booking_id).first()
        bundle = db.query(Bundle).filter(Bundle.bundle_id == booking.bundle_id).first() if booking else None
        if not bundle or bundle.event_id != event.event_id:
            raise SuggestionError(404, "Booking not found on this event")
        try:
            remove_booking_from_bundle(
                bundle_id=booking.bundle_id, booking_id=booking_id, caller_user_id=user_id, db=db,
            )
        except BundleError as e:
            raise SuggestionError(e.status_code, e.detail)

    added = []
    if add:
        services = {s.service_id: s for s in db.query(Service).filter(Service.service_id.in_(add))}
        if missing := [sid for sid in add if sid not in services or services[sid].status != "active"]:
            raise SuggestionError(404, f"Package not available: {missing[0]}")
        # One photographer (videographer, DJ, decorator) per event, however
        # it's asked: the page hides a second, and this refuses one.
        taken = _slots_taken(event, db)
        for service_id in dict.fromkeys(add):
            service = services[service_id]
            for slot in cfg.ONE_PER_EVENT:
                if service.service_key not in taxonomy.slot_services(slot):
                    continue
                others = taken.get(slot, set()) - {service.vendor_id}
                if others:
                    raise SuggestionError(
                        409, f"This event already has a {slot.replace('_', ' ')} vendor. Take them off first.",
                    )
                taken.setdefault(slot, set()).add(service.vendor_id)
        bundle = _draft_bundle(event, fn, user_id, db)
        date_iso = fn.date_iso or event.date_iso
        date_end = None if fn.date_iso else event.date_end
        guests = fn.guest_count or event.guest_count
        for service_id in dict.fromkeys(add):
            service = services[service_id]
            booking = Booking(
                user_id=user_id, vendor_id=service.vendor_id, service_id=service_id,
                date_iso=date_iso, date_end=date_end, guest_count=guests,
                performer_count=performer_count,
                time_start=fn.time_start or "TBD", time_end=fn.time_end or "TBD",
                location=fn.location or event.location, status="pending",
                bundle_id=bundle.bundle_id,
                amount_cents=estimate_amount_cents(
                    service, guest_count=guests, performer_count=performer_count,
                    date_iso=date_iso, date_end=date_end,
                    time_start=fn.time_start, time_end=fn.time_end,
                ),
            )
            db.add(booking)
            db.flush()
            added.append({"service_id": service_id, "booking_id": booking.booking_id})
        sync_event_venue(bundle.bundle_id, db)

    if run_id:
        run = db.query(SuggestionRun).filter(
            SuggestionRun.run_id == run_id, SuggestionRun.user_id == user_id,
        ).first()
        if run:
            run.actions = [*(run.actions or []), {
                "at": datetime.now(UTC).isoformat(),
                "added": [a["service_id"] for a in added], "removed": remove,
            }]
    db.commit()
    return {"added": added, "removed": remove}
