"""What a contract says — line items, payment schedule, clauses — and the
record around it: the signed snapshot and the timeline. docs/DECISIONS.md #16.

Everything a vendor puts in a contract is snapshotted onto the booking. A
package or add-on is looked up once, to check it's the vendor's own and to
fill in a name or price the vendor left blank; after that nothing joins back
to it, so editing or archiving a package never rewrites a contract.

The legacy single-deposit fields (Booking.deposit_percent/_amount_cents,
deposit_marked_paid_at/confirmed_received_at, payment_status and the
manual_payment_* pair) are kept in step with the schedule by
sync_legacy_payment_fields, so every reader of those — the bookings page,
earnings, the pipeline, iOS — sees a scheduled contract the way it saw one
with a deposit.

Pure bookkeeping: callers own the session and commit.
"""
import hashlib
import json
import secrets
from datetime import date, datetime, timedelta, timezone

from sqlalchemy.orm import Session

from app.db.models import Booking, ContractEvent, ContractRevision, Service
from app.models.schemas import PaymentStatus
from app.services.names import booking_vendor_name
from app.utils.timeutil import utc_iso

ITEM_KINDS = ("package", "addon", "custom")
UNITS = ("event", "person", "hour", "day", "item")
DUE_TYPES = ("on_signing", "date", "before_event")
MAX_ITEMS = 30
MAX_INSTALLMENTS = 12
MAX_CLAUSES = 30


class DocumentError(Exception):
    """A contract document the vendor sent doesn't hold together. Always a
    400 — it's about what was typed, not about who's asking."""

    def __init__(self, detail: str):
        self.status_code = 400
        self.detail = detail
        super().__init__(detail)


def _id() -> str:
    return secrets.token_hex(6)


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _text(raw, limit: int) -> str:
    return (raw or "").strip()[:limit] if isinstance(raw, str) or raw is None else str(raw)[:limit]


def _money(cents: int) -> str:
    return f"${cents / 100:,.2f}"


# ── Line items ───────────────────────────────────────────────────────

def normalize_line_items(raw: list, *, vendor_id: str, db: Session, draft: bool = False) -> tuple[list[dict], str]:
    """Validate and total a vendor's line items. Returns (items, the first
    package's service_id — Booking.service_id can't be null, so it names the
    lead package).

    A draft keeps unfinished lines — a custom line not named yet, a price not
    typed — so the editor can save as the vendor works (2026-11-14). It still
    needs one of the vendor's packages: Booking.service_id names it. Sending
    runs the strict version over what was kept (contract_service.send_contract).

    Prices come from the vendor, not the catalogue: quoting a package below
    list for one client is exactly what a contract is for. The catalogue
    only fills a price or name left blank.
    """
    if not raw:
        raise DocumentError("Add at least one package")
    if len(raw) > MAX_ITEMS:
        raise DocumentError(f"A contract can have at most {MAX_ITEMS} line items")

    services = {s.service_id: s for s in db.query(Service).filter(Service.vendor_id == vendor_id).all()}
    items, primary = [], None
    for r in raw:
        kind = r.get("kind")
        if kind not in ITEM_KINDS:
            raise DocumentError("Each line item is a package, an add-on, or a custom item")
        service = None
        catalogue_name, catalogue_cents, catalogue_unit = None, None, None

        if kind in ("package", "addon"):
            service = services.get(r.get("service_id"))
            if service is None:
                raise DocumentError("A line item names a package that isn't one of yours")
            if service.status == "archived":
                raise DocumentError(f"“{service.name}” is archived — restore it before using it in a contract")
        if kind == "package":
            catalogue_name, catalogue_unit = service.name, service.price_unit
            catalogue_cents = round((service.price or 0) * 100)
            primary = primary or service.service_id
        elif kind == "addon":
            addon = next((a for a in (service.add_ons or []) if a.get("id") == r.get("addon_id")), None)
            if addon is None:
                raise DocumentError(f"That add-on isn't on “{service.name}” any more")
            catalogue_name, catalogue_unit = addon.get("name"), addon.get("price_unit")
            catalogue_cents = round((addon.get("price") or 0) * 100)

        name = _text(r.get("name"), 200) or catalogue_name
        if not name and not draft:
            raise DocumentError("Every custom line item needs a name")
        name = name or ""
        unit = r.get("unit") or catalogue_unit or "event"
        if unit not in UNITS:
            unit = "event"
        unit_price = r.get("unit_price_cents")
        if unit_price is None:
            unit_price = catalogue_cents
        if unit_price is None or not isinstance(unit_price, int) or unit_price < 0:
            if not draft:
                raise DocumentError(f"“{name}” needs a price")
            unit_price = 0
        quantity = r.get("quantity", 1)
        if not isinstance(quantity, (int, float)) or isinstance(quantity, bool) or not (0 < quantity <= 100_000):
            if not draft:
                raise DocumentError(f"“{name}” needs a quantity above zero")
            quantity = 1

        items.append({
            "id": _text(r.get("id"), 40) or _id(),
            "kind": kind,
            "service_id": service.service_id if service else None,
            "addon_id": r.get("addon_id") if kind == "addon" else None,
            "name": name,
            "description": _text(r.get("description"), 1000) or None,
            "unit": unit,
            "unit_price_cents": unit_price,
            "quantity": quantity,
            "total_cents": round(unit_price * quantity),
        })

    if primary is None:
        raise DocumentError("A contract needs at least one of your packages")
    return items, primary


def totals(items: list[dict], discount_cents: int | None) -> tuple[int, int]:
    """(subtotal, total). A discount can't take the total to zero or below."""
    subtotal = sum(i["total_cents"] for i in items)
    discount = discount_cents or 0
    if discount < 0:
        raise DocumentError("A discount can't be negative")
    total = subtotal - discount
    if total <= 0:
        raise DocumentError("The total after the discount must be more than $0")
    return subtotal, total


def single_item(service: Service, amount_cents: int) -> list[dict]:
    """The one-line version of a contract made the old way — one package, one
    price — so every contract reads the same on both sides."""
    return [{
        "id": _id(), "kind": "package", "service_id": service.service_id, "addon_id": None,
        "name": service.name, "description": None, "unit": "event",
        "unit_price_cents": amount_cents, "quantity": 1, "total_cents": amount_cents,
    }]


# ── Payment schedule ─────────────────────────────────────────────────

def normalize_schedule(raw: list, *, total_cents: int, draft: bool = False) -> list[dict]:
    """Installments that add up to the total, to the cent. Payment marks are
    never taken from the request — a schedule can only change before signing,
    and nothing is paid before signing.

    A draft keeps a schedule mid-edit — a payment not named or priced yet,
    one that doesn't add up yet — and sending checks it properly."""
    if not raw:
        if draft:
            return []
        raise DocumentError("A payment schedule needs at least one payment")
    if len(raw) > MAX_INSTALLMENTS:
        raise DocumentError(f"A payment schedule can have at most {MAX_INSTALLMENTS} payments")
    out = []
    for r in raw:
        label = _text(r.get("label"), 80)
        if not label and not draft:
            raise DocumentError("Every payment needs a name, like “Deposit” or “Final balance”")
        amount = r.get("amount_cents")
        if not isinstance(amount, int) or isinstance(amount, bool) or amount <= 0:
            if not draft:
                raise DocumentError(f"“{label}” needs an amount above $0")
            amount = amount if isinstance(amount, int) and not isinstance(amount, bool) and amount >= 0 else 0
        due_type = r.get("due_type") or "on_signing"
        if due_type not in DUE_TYPES:
            if not draft:
                raise DocumentError(f"“{label}” has an unknown due date rule")
            due_type = "on_signing"
        due_date, due_days = None, None
        if due_type == "date":
            try:
                due_date = date.fromisoformat(r.get("due_date") or "").isoformat()
            except ValueError:
                if not draft:
                    raise DocumentError(f"“{label}” needs a due date")
        elif due_type == "before_event":
            due_days = r.get("due_days")
            if not isinstance(due_days, int) or not (0 <= due_days <= 730):
                if not draft:
                    raise DocumentError(f"“{label}” needs how many days before the event it's due")
                due_days = None
        out.append({
            "id": _text(r.get("id"), 40) or _id(),
            "label": label,
            "amount_cents": amount,
            "due_type": due_type,
            "due_date": due_date,
            "due_days": due_days,
            "marked_paid_at": None,
            "confirmed_at": None,
        })
        # Draft editor metadata. It never changes the amounts validated here.
        weight = r.get("draft_weight")
        if draft and type(weight) is int and 0 < weight <= 10_000:
            out[-1]["draft_weight"] = weight
    scheduled = sum(i["amount_cents"] for i in out)
    if scheduled != total_cents and not draft:
        raise DocumentError(
            f"The payments add up to {_money(scheduled)} but the total is {_money(total_cents)}"
        )
    return out


def scheduled_date(installment: dict, date_iso: str | None) -> date | None:
    """The day a dated payment falls on for an event starting date_iso: its
    own date, or so many days before the event. None for "on signing", or
    when the event has no date to count back from."""
    kind = installment.get("due_type")
    try:
        if kind == "date":
            return date.fromisoformat(installment.get("due_date") or "")
        if kind == "before_event":
            return date.fromisoformat(date_iso or "") - timedelta(days=installment.get("due_days") or 0)
    except ValueError:
        return None
    return None


def due_on(installment: dict, booking: Booking) -> str | None:
    """The calendar date a payment is due, for display. Null for "on signing"
    until it's signed."""
    if installment.get("due_type") in ("date", "before_event"):
        day = scheduled_date(installment, booking.date_iso)
        return day.isoformat() if day else None
    return booking.signed_at.date().isoformat() if booking.signed_at else None


def effective_due(installment: dict, booking: Booking) -> date | None:
    """When a payment is actually due: its schedule date, but never before
    the day the contract was signed. A contract signed ten days before the
    event has a "14 days before" balance whose date is already gone; the
    first thing that should happen is a reminder, not an overdue notice."""
    raw = due_on(installment, booking)
    if raw is None or booking.signed_at is None:
        return None
    due = date.fromisoformat(raw)
    return max(due, booking.signed_at.date())


def schedule_view(booking: Booking) -> list[dict] | None:
    if not booking.payment_schedule:
        return None
    return [
        {
            **{key: value for key, value in i.items() if key != "draft_weight" or booking.contract_status == "draft"},
            "due_on": due_on(i, booking),
            # What reminders count from, and what a client should read as the
            # due date: never before the signing day. Null until signed.
            "effective_due": _iso_date(effective_due(i, booking)),
            "marked_paid_at": utc_iso(i.get("marked_paid_at")),
            "confirmed_at": utc_iso(i.get("confirmed_at")),
            "paid_via": i.get("paid_via"),
        }
        for i in booking.payment_schedule
    ]


def _iso_date(d: date | None) -> str | None:
    return d.isoformat() if d else None


def _parse(ts: str | None) -> datetime | None:
    return datetime.fromisoformat(ts) if ts else None


def sync_legacy_payment_fields(booking: Booking) -> None:
    """Mirror the schedule into the single-deposit fields every older reader
    uses: with two or more payments, the first is "the deposit"; the whole
    thing is marked paid once every remaining payment is, and confirmed once
    every payment is."""
    schedule = booking.payment_schedule
    if not schedule:
        return
    if len(schedule) >= 2:
        first = schedule[0]
        booking.deposit_amount_cents = first["amount_cents"]
        # A draft can still total $0 (prices not typed yet).
        booking.deposit_percent = round(100 * first["amount_cents"] / booking.amount_cents) if booking.amount_cents else None
        booking.deposit_marked_paid_at = _parse(first.get("marked_paid_at"))
        booking.deposit_confirmed_received_at = _parse(first.get("confirmed_at"))
        rest = schedule[1:]
    else:
        booking.deposit_amount_cents = None
        booking.deposit_percent = None
        booking.deposit_marked_paid_at = None
        booking.deposit_confirmed_received_at = None
        rest = schedule

    if all(i.get("confirmed_at") for i in schedule):
        booking.payment_status = PaymentStatus.CONFIRMED_PAID.value
        booking.manual_payment_marked_at = max(_parse(i["marked_paid_at"]) for i in rest)
        booking.manual_payment_confirmed_at = max(_parse(i["confirmed_at"]) for i in schedule)
    elif all(i.get("marked_paid_at") for i in rest):
        booking.payment_status = PaymentStatus.MARKED_PAID.value
        booking.manual_payment_marked_at = max(_parse(i["marked_paid_at"]) for i in rest)
        booking.manual_payment_confirmed_at = None
    else:
        booking.payment_status = PaymentStatus.UNPAID.value
        booking.manual_payment_marked_at = None
        booking.manual_payment_confirmed_at = None


PAID_VIA = ("venmo", "zelle", "other")


def _update_schedule(
    booking: Booking, ids: set[str], *, mark: bool, confirm: bool, paid_via: str | None = None,
) -> list[dict]:
    """Set marks on the given installments. A new list is assigned, not the
    old one mutated — the JSON column doesn't notice in-place changes."""
    now = _now().isoformat()
    changed, schedule = [], []
    for i in booking.payment_schedule:
        i = dict(i)
        if i["id"] in ids:
            if mark and not i.get("marked_paid_at"):
                i["marked_paid_at"] = now
                if paid_via:
                    i["paid_via"] = paid_via
                changed.append(i)
            if confirm and not i.get("confirmed_at"):
                # A vendor can confirm money the client never marked as sent
                # — they're the one who'd know it arrived.
                i["marked_paid_at"] = i.get("marked_paid_at") or now
                i["confirmed_at"] = now
                changed.append(i)
        schedule.append(i)
    booking.payment_schedule = schedule
    sync_legacy_payment_fields(booking)
    return changed


def installment(booking: Booking, installment_id: str) -> dict:
    found = next((i for i in booking.payment_schedule or [] if i["id"] == installment_id), None)
    if found is None:
        raise DocumentError("That payment isn't on this contract")
    return found


def mark_paid(booking: Booking, installment_ids: list[str], paid_via: str | None = None) -> list[dict]:
    """The client says these payments are sent, and how, when they said.
    Returns the ones that changed — empty if they were all marked already."""
    return _update_schedule(booking, set(installment_ids), mark=True, confirm=False, paid_via=paid_via)


def confirm_received(booking: Booking, installment_ids: list[str]) -> list[dict]:
    return _update_schedule(booking, set(installment_ids), mark=False, confirm=True)


def _undo(booking: Booking, installment_id: str, keys: tuple[str, ...]) -> dict:
    """Clear `keys` on one payment, through the same copy-and-assign and
    legacy-field sync every other change uses (DECISIONS #33)."""
    schedule, found = [], None
    for i in booking.payment_schedule or []:
        i = dict(i)
        if i["id"] == installment_id:
            for key in keys:
                i.pop(key, None)
            found = i
        schedule.append(i)
    if found is None:
        raise DocumentError("That payment isn't on this contract")
    booking.payment_schedule = schedule
    sync_legacy_payment_fields(booking)
    return found


def unmark(booking: Booking, installment_id: str) -> dict:
    """The client's "I've sent this" is withdrawn: the vendor hasn't got it."""
    return _undo(booking, installment_id, ("marked_paid_at", "paid_via"))


def unconfirm(booking: Booking, installment_id: str, *, keep_mark: bool) -> dict:
    """The vendor takes back "received". The client's own mark stays when
    they made one; a mark the confirmation filled in goes with it."""
    keys = ("confirmed_at",) if keep_mark else ("confirmed_at", "marked_paid_at", "paid_via")
    return _undo(booking, installment_id, keys)


# ── Terms ────────────────────────────────────────────────────────────

def normalize_clauses(raw: list | None) -> list[dict] | None:
    """Clause text exactly as it will be sent. The key is the vendor's own
    handle for a clause across contracts (cancellation, travel, …); the text
    is what's agreed, so it's what the signed snapshot keeps."""
    if not raw:
        return None
    if len(raw) > MAX_CLAUSES:
        raise DocumentError(f"A contract can have at most {MAX_CLAUSES} clauses")
    out = []
    for r in raw:
        title = _text(r.get("title"), 120)
        body = _text(r.get("body"), 5000)
        if not title or not body:
            raise DocumentError("Every clause needs a title and some text")
        out.append({"key": _text(r.get("key"), 60) or _id(), "title": title, "body": body})
    return out


# ── The editor's layout (0067) ───────────────────────────────────────

# The structured blocks the rest of the app reads; each appears at most once.
STRUCTURED_BLOCKS = ("parties", "event", "items", "schedule", "signature")
MAX_LAYOUT_BLOCKS = 40


def normalize_layout(raw: list | None) -> tuple[list[dict] | None, list[dict] | None]:
    """The document editor's blocks, in order: terms sections (title + text)
    and where the structured blocks sit among them. Returns (layout,
    clauses) — the terms sections become terms_clauses too, in the same
    order, so the signing page (which reads clauses) shows what the editor
    shows. The structured blocks carry no content of their own here: the
    event, items and schedule live in their own columns."""
    if raw is None:
        return None, None
    if len(raw) > MAX_LAYOUT_BLOCKS:
        raise DocumentError(f"A contract can have at most {MAX_LAYOUT_BLOCKS} blocks")
    layout: list[dict] = []
    seen: set[str] = set()
    terms: list[dict] = []
    for r in raw:
        kind = _text(r.get("type"), 20)
        block_id = _text(r.get("id"), 60) or _id()
        if kind == "terms":
            terms.append({"key": block_id, "title": r.get("title"), "body": r.get("body")})
            layout.append({"id": block_id, "type": "terms"})
        elif kind in STRUCTURED_BLOCKS:
            if kind in seen:
                raise DocumentError(f"A contract can have only one {kind} block")
            seen.add(kind)
            layout.append({"id": block_id, "type": kind})
        else:
            raise DocumentError(f"Unknown contract block: {kind or 'missing type'}")
    clauses = normalize_clauses(terms)
    return layout, clauses


def relayout(layout: list[dict] | None, clauses: list[dict] | None) -> tuple[list[dict] | None, list[dict] | None]:
    """Fit an editor layout to a new set of clauses (a change proposal edits
    the clauses, not the blocks). Kept clauses stay where they were; removed
    ones leave; new ones go just before the signature, or at the end. The
    clauses come back in the layout's order, which is the order both the
    editor and the signing page show."""
    if layout is None:
        return None, clauses
    by_key = {c["key"]: c for c in clauses or []}
    out = [b for b in layout if b["type"] != "terms" or b["id"] in by_key]
    placed = {b["id"] for b in out if b["type"] == "terms"}
    new = [{"id": c["key"], "type": "terms"} for c in clauses or [] if c["key"] not in placed]
    at = next((i for i, b in enumerate(out) if b["type"] == "signature"), len(out))
    out[at:at] = new
    ordered = [by_key[b["id"]] for b in out if b["type"] == "terms"]
    return out, ordered or None


# ── Versions (0068) ──────────────────────────────────────────────────

# What a change proposal can change, and what a version records. Who the
# client is isn't here: the client fills that in on the link, and it isn't
# the vendor's to accept.
TERMS_FIELDS = (
    "date_iso", "date_end", "time_start", "time_end", "location", "guest_count",
    "line_items", "discount_cents", "amount_cents", "payment_schedule", "terms_clauses",
    "cancellation_window_hours", "overtime_rate_cents",
)

SCHEDULE_KEYS = ("id", "label", "amount_cents", "due_type", "due_date", "due_days")


def bare_schedule(schedule: list[dict] | None) -> list[dict] | None:
    """A schedule's terms without its payment marks — what was agreed, not
    what's been paid."""
    return [{k: i.get(k) for k in SCHEDULE_KEYS} for i in schedule] if schedule else None


def terms(booking: Booking) -> dict:
    """The booking's terms as one version — for contract_revisions, and the
    base a change proposal is compared against."""
    out = {f: getattr(booking, f) for f in TERMS_FIELDS}
    out["payment_schedule"] = bare_schedule(booking.payment_schedule)
    return out


def snapshot_revision(db: Session, booking: Booking, *, replace: bool = False) -> None:
    """Keep this revision's terms, once. Called wherever the revision number
    is set; a second call for the same number is a no-op, so the first
    version of a revision is the one kept.

    replace=True overwrites it instead: an unsent draft is one version that
    keeps changing as the editor saves, and nobody has read it to need the
    old wording kept."""
    exists = db.query(ContractRevision).filter(
        ContractRevision.booking_id == booking.booking_id,
        ContractRevision.revision == booking.revision,
    ).first()
    if exists is not None and replace:
        exists.terms = terms(booking)
        return
    if exists is None and booking.revision is not None:
        db.add(ContractRevision(
            booking_id=booking.booking_id, revision=booking.revision, terms=terms(booking), created_at=_now(),
        ))


# ── The signed record ────────────────────────────────────────────────

def agreement(booking: Booking) -> dict:
    """Everything the client is agreeing to, in one plain structure — what a
    signature freezes and hashes."""
    return {
        "revision": booking.revision,
        "date_iso": booking.date_iso,
        "date_end": booking.date_end,
        "time_start": booking.time_start,
        "time_end": booking.time_end,
        "location": booking.location,
        "guest_count": booking.guest_count,
        "client": {
            "name": booking.guest_name,
            "email": booking.guest_email,
            "phone": booking.guest_phone,
        },
        "line_items": booking.line_items,
        "discount_cents": booking.discount_cents,
        "amount_cents": booking.amount_cents,
        "payment_schedule": [
            {k: i[k] for k in ("id", "label", "amount_cents", "due_type", "due_date", "due_days")}
            for i in booking.payment_schedule or []
        ] or None,
        "deposit_percent": booking.deposit_percent,
        "deposit_amount_cents": booking.deposit_amount_cents,
        "cancellation_window_hours": booking.cancellation_window_hours,
        "overtime_rate_cents": booking.overtime_rate_cents,
        "addon_rate_cents": booking.addon_rate_cents,
        "terms_clauses": booking.terms_clauses,
        "contract_terms": booking.contract_terms,
        "document_title": booking.document_title,
        "document_layout": booking.document_layout,
    }


def fingerprint(snapshot: dict) -> str:
    return hashlib.sha256(
        json.dumps(snapshot, sort_keys=True, separators=(",", ":"), default=str).encode()
    ).hexdigest()


def freeze(booking: Booking, evidence: dict | None = None) -> None:
    """At the client's signature: keep exactly what was signed, and its
    fingerprint, so a later dispute can be settled against the text rather
    than memory. The signing evidence (signing_evidence.collect) goes
    inside, so the fingerprint covers who signed from where, too.
    signer_name/signed_at here are the client's (DECISIONS #34)."""
    snapshot = {
        **agreement(booking),
        # Who the vendor was called when the client signed, so the signed
        # PDF keeps that name if the business is renamed later (0082).
        "vendor_name": booking_vendor_name(booking),
        "signer_name": booking.signer_name,
        "signed_at": booking.client_signed_at.isoformat(),
    }
    if evidence is not None:
        snapshot["evidence"] = evidence
    booking.signed_snapshot = snapshot
    booking.signed_snapshot_sha256 = fingerprint(snapshot)


def countersignature(snapshot: dict, sha256: str, *, signer_name: str, provider: str,
                     signed_at: datetime, evidence: dict) -> tuple[dict, str]:
    """The vendor's signature added to a snapshot the client already signed
    (DECISIONS #34): it names the fingerprint the vendor signed, so the
    final fingerprint covers both signatures and proves they're on the
    same text. Shared by contracts and attached documents."""
    signed = {
        **snapshot,
        "countersignature": {
            "signer_name": signer_name,
            "provider": provider,
            "signed_at": signed_at.isoformat(),
            "client_sha256": sha256,
            "evidence": evidence,
        },
    }
    return signed, fingerprint(signed)


# ── Timeline ─────────────────────────────────────────────────────────

def record(db: Session, booking: Booking, kind: str, actor: str, detail: dict | None = None) -> None:
    db.add(ContractEvent(booking_id=booking.booking_id, at=_now(), kind=kind, actor=actor, detail=detail))


def _derived_events(booking: Booking) -> list[dict]:
    """A timeline for a contract written before events were recorded,
    rebuilt from the timestamps the booking already has."""
    stamps = [
        (booking.confirmed_at, "created", "vendor"),
        (booking.sent_at, "sent", "vendor"),
        (booking.viewed_at, "viewed", "client"),
        (booking.client_signed_at or booking.signed_at, "signed", "client"),
        (booking.vendor_signed_at, "countersigned", "vendor"),
        (booking.deposit_marked_paid_at, "payment_marked", "client"),
        (booking.deposit_confirmed_received_at, "payment_confirmed", "vendor"),
        (booking.manual_payment_marked_at, "payment_marked", "client"),
        (booking.manual_payment_confirmed_at, "payment_confirmed", "vendor"),
        (booking.declined_at, "declined", "client"),
        (booking.voided_at, "voided", "vendor"),
    ]
    return [
        {"at": at.replace(tzinfo=None) if at.tzinfo else at, "kind": kind, "actor": actor, "detail": None}
        for at, kind, actor in stamps if at
    ]


def timeline(booking: Booking, db: Session, state: str | None) -> list[dict]:
    rows = (
        db.query(ContractEvent)
        .filter(ContractEvent.booking_id == booking.booking_id)
        .order_by(ContractEvent.at)
        .all()
    )
    events = (
        [{"at": r.at, "kind": r.kind, "actor": r.actor, "detail": r.detail} for r in rows]
        if rows else _derived_events(booking)
    )
    # Expiry is never stored (contract_service.contract_state), so neither
    # is its event.
    if state == "expired" and booking.hold_expires_at:
        events.append({"at": booking.hold_expires_at, "kind": "expired", "actor": "system", "detail": None})
    events.sort(key=lambda e: e["at"])
    return [{**e, "at": utc_iso(e["at"])} for e in events]
