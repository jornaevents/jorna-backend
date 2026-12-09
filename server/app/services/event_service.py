"""Business logic for user events."""

from typing import Optional
from sqlalchemy.orm import Session

from app.db.models import Event
from app.services.vibe_board_service import VibeBoardError, clean_picks


class EventError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail
        super().__init__(detail)


def _event_dict(event: Event) -> dict:
    return {
        "event_id": event.event_id,
        "user_id": event.user_id,
        "name": event.name,
        "date_iso": event.date_iso,
        "date_end": event.date_end,
        "location": event.location,
        "event_type": event.event_type,
        "description": event.description,
        "guest_count": event.guest_count,
        "budget": event.budget,
        "services_needed": event.services_needed,
        "traditions": event.traditions or [],
        "vibe_picks": event.vibe_picks,
        "venue_latitude": event.venue_latitude,
        "venue_longitude": event.venue_longitude,
        "address_latitude": event.address_latitude,
        "address_longitude": event.address_longitude,
    }


def _end_date(date_iso: Optional[str], date_end: Optional[str]) -> Optional[str]:
    """The stored end date: None for a one-day event (blank, or the same day
    as the start), else a real date on or after the start."""
    from datetime import date

    end = (date_end or "").strip()
    if not end or end == date_iso:
        return None
    try:
        last = date.fromisoformat(end)
    except ValueError:
        raise EventError(400, "The end date must be YYYY-MM-DD")
    try:
        first = date.fromisoformat(date_iso or "")
    except ValueError:
        return end
    if last < first:
        raise EventError(400, "The end date is before the start date")
    return end


def create_event(
    *,
    user_id: str,
    name: str,
    date_iso: str,
    date_end: Optional[str] = None,
    location: str,
    event_type: Optional[str] = None,
    description: Optional[str] = None,
    guest_count: Optional[int] = None,
    budget: Optional[float] = None,
    services_needed: Optional[list[str]] = None,
    traditions: Optional[list[str]] = None,
    db: Session,
) -> dict:
    event = Event(
        user_id=user_id,
        name=name,
        date_iso=date_iso,
        date_end=_end_date(date_iso, date_end),
        location=location,
        event_type=event_type,
        description=description,
        guest_count=guest_count,
        budget=budget,
        services_needed=services_needed,
        traditions=traditions or None,
    )
    db.add(event)
    db.commit()
    db.refresh(event)
    return _event_dict(event)


def update_event(*, user_id: str, event_id: str, update_data: dict, db: Session) -> dict:
    event = db.query(Event).filter(Event.event_id == event_id).first()
    if not event:
        raise EventError(404, "Event not found")
    if event.user_id != user_id:
        raise EventError(403, "Not authorized to edit this event")
    location_changed = (
        "address_latitude" not in update_data
        and "location" in update_data
        and (update_data.get("location") or "") != (event.location or "")
    )
    # Checked against the start date as it will stand; a start moved past the
    # end it had leaves a one-day event rather than a backwards one.
    if "date_end" in update_data or "date_iso" in update_data:
        start = update_data.get("date_iso", event.date_iso)
        if "date_end" in update_data:
            update_data["date_end"] = _end_date(start, update_data["date_end"])
        elif event.date_end and event.date_end <= (start or ""):
            update_data["date_end"] = None
    if update_data.get("vibe_picks") is not None:
        try:
            update_data["vibe_picks"] = clean_picks(update_data["vibe_picks"], db)
        except VibeBoardError as e:
            raise EventError(400, str(e))
    for field, value in update_data.items():
        setattr(event, field, value)

    # A new address invalidates the old pin, and check-in is measured against
    # the pin. Cleared and re-derived here rather than left to whoever wrote the
    # address: the web geocodes before it saves, but the builder, POST /bookings
    # and iOS all write a location with no coordinates at all — and then nobody
    # on the plan can check in, against an address sitting right there on screen.
    if location_changed:
        from app.services.geocode_service import geocode_us_address

        pin = geocode_us_address(event.location)
        event.address_latitude, event.address_longitude = pin or (None, None)

    db.commit()
    db.refresh(event)
    return _event_dict(event)


def list_events(*, user_id: str, db: Session) -> list[dict]:
    events = db.query(Event).filter(Event.user_id == user_id).all()
    return [_event_dict(e) for e in events]


def delete_event(*, user_id: str, event_id: str, db: Session) -> None:
    event = db.query(Event).filter(Event.event_id == event_id).first()
    if not event:
        raise EventError(404, "Event not found")
    if event.user_id != user_id:
        raise EventError(403, "Not authorized to delete this event")

    # A celebration with plans on it is deleted by deleting them —
    # _delete_bundle_cascade removes the event once the last bundle referencing
    # it is gone, and only then. This had no such check, so it was a way round
    # that rule: the web used to call it straight after DELETE /bundles, which
    # took the celebration out from under any sibling plan and orphaned it.
    #
    # That caller is gone. This is the guard that stops the next one — or iOS,
    # which has never been through this path.
    from app.db.models import Bundle

    referenced = db.query(Bundle).filter(Bundle.event_id == event_id).count()
    if referenced:
        raise EventError(
            400,
            f"This celebration still has {referenced} "
            f"plan{'s' if referenced > 1 else ''} on it. Delete "
            f"{'those' if referenced > 1 else 'that'} first — deleting them "
            "removes the celebration once the last one is gone.",
        )

    from app.services.conversation_service import detach_events
    detach_events([event.event_id], db)
    db.delete(event)
    db.commit()
