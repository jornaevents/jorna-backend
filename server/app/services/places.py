"""US town and ZIP centers, for pinning directory listings (DECISIONS #77).

Most artists, DJs and decorators publish only a town, and the Census geocoder
misses some street addresses. Both are pinned from the Census Gazetteer
files, kept in app/assets/geo and rebuilt by scripts/build_places.py:

- places.tsv.gz: state, town name (lower case, without "township", "city"…),
  latitude, longitude. Cities, boroughs and CDPs, plus the townships that
  are towns in their own right (Edison NJ). A name can have several rows:
  New Jersey has two Monroe Townships 80 km apart. The one nearest the
  listing's metro wins, and the listing is flagged for a check.
- zips.tsv.gz: ZIP (ZCTA), latitude, longitude.

Loaded on first use and kept in memory (about 80,000 short rows).
"""
from __future__ import annotations

import gzip
import math
import re
from functools import lru_cache
from pathlib import Path

_DIR = Path(__file__).resolve().parent.parent / "assets" / "geo"

# The suffixes a typed town may carry, stripped the same way the build does.
_SUFFIX = re.compile(r"\s+(township|twp\.?|borough|boro|city|town|village|cdp)$")


def _town_keys(name: str) -> list[str]:
    """The name as typed, then without each trailing "township", "city"…:
    "Jersey City" must stay itself, "Edison Township" become "edison"."""
    name = re.sub(r"\s+", " ", (name or "").strip().lower())
    name = re.sub(r"^(st\.?|saint) ", "st. ", name)
    keys = [name]
    while (stripped := _SUFFIX.sub("", keys[-1])) != keys[-1]:
        keys.append(stripped)
    return keys


# Where each launch metro sits, to choose between same-named towns. Central
# New Jersey (Edison) and the middle of the Bay (Fremont).
METRO_CENTERS: dict[str, tuple[float, float]] = {
    "nj": (40.52, -74.41),
    "bay_area": (37.55, -122.0),
}


# Towns whose Gazetteer point is not where the town is. San Francisco's
# takes in the Farallon Islands and lands about 50 km offshore.
_CORRECTED: dict[tuple[str, str], tuple[float, float]] = {
    ("CA", "san francisco"): (37.7749, -122.4194),
}


@lru_cache(maxsize=1)
def _towns() -> dict[tuple[str, str], list[tuple[float, float]]]:
    out: dict[tuple[str, str], list[tuple[float, float]]] = {}
    with gzip.open(_DIR / "places.tsv.gz", "rt", encoding="utf-8") as f:
        for line in f:
            state, name, lat, lng = line.rstrip("\n").split("\t")
            out.setdefault((state, name), []).append((float(lat), float(lng)))
    for town, point in _CORRECTED.items():
        out[town] = [point]
    return out


def _km(a: tuple[float, float], b: tuple[float, float]) -> float:
    dlat = math.radians(b[0] - a[0])
    dlng = math.radians(b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    return 6371 * math.hypot(dlat, dlng)


@lru_cache(maxsize=1)
def _zips() -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    with gzip.open(_DIR / "zips.tsv.gz", "rt", encoding="utf-8") as f:
        for line in f:
            zip_code, lat, lng = line.rstrip("\n").split("\t")
            out[zip_code] = (float(lat), float(lng))
    return out


def town_centers(city: str | None, state: str | None) -> list[tuple[float, float]]:
    """Every town of that name in the state; empty if the Gazetteer has none."""
    if not city or not state:
        return []
    state = state.strip().upper()
    towns = _towns()
    for key in _town_keys(city):
        found = towns.get((state, key))
        if found is None and key.startswith("st. "):
            found = towns.get((state, "saint " + key[4:]))
        if found:
            return found
    return []


def town_center(
    city: str | None, state: str | None, metro: str | None = None,
) -> tuple[float, float] | None:
    """The town's center, or None if the Gazetteer doesn't know it. Of
    same-named towns, the one nearest the metro (else the first listed)."""
    found = town_centers(city, state)
    if not found:
        return None
    near = METRO_CENTERS.get((metro or "").strip().lower())
    if near is None:
        return found[0]
    return min(found, key=lambda point: _km(point, near))


def zip_center(zip_code: str | None) -> tuple[float, float] | None:
    """The ZIP's center, or None."""
    if not zip_code:
        return None
    return _zips().get(zip_code.strip()[:5])
