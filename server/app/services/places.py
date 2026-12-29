"""US town and ZIP centers, for pinning directory listings (DECISIONS #77).

Most artists, DJs and decorators publish only a town, and the Census geocoder
misses some street addresses. Both are pinned from the Census Gazetteer
files, kept in app/assets/geo and rebuilt by scripts/build_places.py:

- places.tsv.gz: state, town name (lower case, without "township", "city"…),
  latitude, longitude. Cities, boroughs and CDPs, plus the townships that
  are towns in their own right (Edison NJ).
- zips.tsv.gz: ZIP (ZCTA), latitude, longitude.

Loaded on first use and kept in memory (about 80,000 short rows).
"""
from __future__ import annotations

import gzip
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


@lru_cache(maxsize=1)
def _towns() -> dict[tuple[str, str], tuple[float, float]]:
    out: dict[tuple[str, str], tuple[float, float]] = {}
    with gzip.open(_DIR / "places.tsv.gz", "rt", encoding="utf-8") as f:
        for line in f:
            state, name, lat, lng = line.rstrip("\n").split("\t")
            out[(state, name)] = (float(lat), float(lng))
    return out


@lru_cache(maxsize=1)
def _zips() -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    with gzip.open(_DIR / "zips.tsv.gz", "rt", encoding="utf-8") as f:
        for line in f:
            zip_code, lat, lng = line.rstrip("\n").split("\t")
            out[zip_code] = (float(lat), float(lng))
    return out


def town_center(city: str | None, state: str | None) -> tuple[float, float] | None:
    """The town's center, or None if the Gazetteer doesn't know it."""
    if not city or not state:
        return None
    state = state.strip().upper()
    towns = _towns()
    for key in _town_keys(city):
        found = towns.get((state, key))
        if found is None and key.startswith("st. "):
            found = towns.get((state, "saint " + key[4:]))
        if found is not None:
            return found
    return None


def zip_center(zip_code: str | None) -> tuple[float, float] | None:
    """The ZIP's center, or None."""
    if not zip_code:
        return None
    return _zips().get(zip_code.strip()[:5])
