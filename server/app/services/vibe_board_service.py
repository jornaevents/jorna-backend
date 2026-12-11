"""The vibe board (Suggest vendors plan, PR 3).

A client hearts up to three photos, once per event. Their vibe is the words
on those photos, each counted once per hearted photo that carries it — so a
word on two of three hearts weighs twice a word on one.
"""
from collections import Counter

from sqlalchemy.orm import Session

from app.db.models import VibeBoardImage

MAX_PICKS = 3


class VibeBoardError(ValueError):
    pass


def board(db: Session) -> list[dict]:
    """The photos on the board, in order."""
    rows = (
        db.query(VibeBoardImage)
        .filter(VibeBoardImage.active.is_(True))
        .order_by(VibeBoardImage.sort_order, VibeBoardImage.image_id)
        .all()
    )
    return [
        {"image_id": r.image_id, "image_url": r.image_url, "words": r.words, "credit": r.credit}
        for r in rows
    ]


def clean_picks(image_ids: list[str] | None, db: Session) -> list[str]:
    """Photos on the board, de-duplicated in order, at most three. Raises on
    one that isn't on the board."""
    picks = list(dict.fromkeys(image_ids or []))
    if len(picks) > MAX_PICKS:
        raise VibeBoardError(f"Heart at most {MAX_PICKS} photos")
    if picks:
        found = {
            r.image_id
            for r in db.query(VibeBoardImage.image_id).filter(
                VibeBoardImage.image_id.in_(picks), VibeBoardImage.active.is_(True),
            )
        }
        if missing := [p for p in picks if p not in found]:
            raise VibeBoardError(f"Not on the vibe board: {missing[0]}")
    return picks


def client_words(image_ids: list[str] | None, db: Session) -> dict[str, int]:
    """{word: how many of the hearted photos carry it}. Empty when the client
    skipped the board or hasn't seen it. A photo since taken off the board
    still counts: the client chose it."""
    if not image_ids:
        return {}
    rows = db.query(VibeBoardImage.words).filter(VibeBoardImage.image_id.in_(image_ids))
    return dict(Counter(word for (words,) in rows for word in words))
