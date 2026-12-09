"""Load the vibe board's photos from scripts/vibe_board.json.

Each entry is {"image_url", "words": [1–3 vibe words], "credit"?}, in the
order the board shows them. Photos are matched by URL: a new one is added,
a listed one is updated, and one no longer listed is taken off the board
(made inactive, so events that hearted it keep its words). Safe to re-run.

    cd server
    python -m scripts.seed_vibe_board            # what it would change
    python -m scripts.seed_vibe_board --apply    # change it

The file is empty until the photos and their permissions are settled
(Suggest vendors plan, still open).
"""
import json
import sys
from pathlib import Path

from app import taxonomy
from app.db.database import SessionLocal
from app.db.models import VibeBoardImage

BOARD_FILE = Path(__file__).with_name("vibe_board.json")


def check(entries: list[dict]) -> None:
    """Raise ValueError on an entry the board can't use."""
    seen = set()
    for i, e in enumerate(entries):
        url = (e.get("image_url") or "").strip()
        if not url.startswith("https://"):
            raise ValueError(f"Entry {i}: image_url must be an https URL")
        if url in seen:
            raise ValueError(f"Entry {i}: {url} is listed twice")
        seen.add(url)
        if not 1 <= len(taxonomy.clean_vibes(e.get("words"))) <= 3:
            raise ValueError(f"Entry {i}: needs 1–3 vibe words")


def seed(db, entries: list[dict], *, apply: bool) -> dict:
    """Make the board match *entries*. Returns how many were added, updated
    and taken off."""
    check(entries)
    existing = {r.image_url: r for r in db.query(VibeBoardImage)}
    counts = {"added": 0, "updated": 0, "removed": 0}
    for order, e in enumerate(entries):
        values = {
            "words": taxonomy.clean_vibes(e["words"]), "credit": e.get("credit"),
            "sort_order": order, "active": True,
        }
        row = existing.pop(e["image_url"].strip(), None)
        if row is None:
            counts["added"] += 1
            if apply:
                db.add(VibeBoardImage(image_url=e["image_url"].strip(), **values))
        elif any(getattr(row, k) != v for k, v in values.items()):
            counts["updated"] += 1
            if apply:
                for k, v in values.items():
                    setattr(row, k, v)
    for row in existing.values():
        if row.active:
            counts["removed"] += 1
            if apply:
                row.active = False
    if apply:
        db.commit()
    return counts


def main() -> None:
    apply = "--apply" in sys.argv[1:]
    entries = json.loads(BOARD_FILE.read_text())
    db = SessionLocal()
    try:
        counts = seed(db, entries, apply=apply)
    finally:
        db.close()
    verb = "Changed" if apply else "Would change"
    print(f"{verb}: {counts['added']} added, {counts['updated']} updated, {counts['removed']} taken off.")


if __name__ == "__main__":
    main()
