"""Build app/assets/geo/{places,zips}.tsv.gz from the Census Gazetteer files.

Directory listings with only a town, or an address the geocoder misses, are
pinned at the town's or ZIP's center (services/places.py, DECISIONS #77).

    python -m scripts.build_places 2024_Gaz_place_national.txt \
        2024_Gaz_cousubs_national.txt 2024_Gaz_zcta_national.txt

Download the three national files from
https://www.census.gov/geographies/reference-files/time-series/geo/gazetteer-files.html
Places (cities, boroughs, CDPs) come first; county subdivisions add the
townships that are towns in their own right (Edison, Woodbridge NJ).
"""
from __future__ import annotations

import csv
import gzip
import math
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "app" / "assets" / "geo"

# Census name suffixes ("Edison township", "Fremont city"), longest first.
SUFFIXES = (
    " city and borough", " unified government", " consolidated government",
    " metropolitan government", " urban county", " charter township",
    " township", " borough", " city", " town", " village", " CDP", " municipality",
    " plantation", " comunidad", " zona urbana", " (balance)",
)
# County subdivisions that are not towns.
SKIP_COUSUB = (" CCD", "unorganized", "census subarea", "UT", "district", "precinct", "gore", "grant")


def town_name(name: str) -> str:
    name = name.strip()
    changed = True
    while changed:
        changed = False
        for s in SUFFIXES:
            if name.endswith(s):
                name = name[: -len(s)].strip()
                changed = True
    return name.lower()


def rows(path: str):
    with open(path, encoding="latin-1") as f:
        reader = csv.reader(f, delimiter="\t")
        header = [h.strip() for h in next(reader)]
        for r in reader:
            yield dict(zip(header, (c.strip() for c in r)))


# A township and the borough or CDP of the same name inside it (Princeton,
# Freehold) are one town; further apart than this they are two (NJ's two
# Monroe Townships, its five Washington Townships).
SAME_TOWN_KM = 15


def km(a: tuple[float, float], b: tuple[float, float]) -> float:
    dlat = math.radians(b[0] - a[0])
    dlng = math.radians(b[1] - a[1]) * math.cos(math.radians((a[0] + b[0]) / 2))
    return 6371 * math.hypot(dlat, dlng)


def main(place_path: str, cousub_path: str, zcta_path: str) -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    # Every town of a name is kept; services/places.py picks among them.
    towns: dict[tuple[str, str], list[tuple[float, float]]] = {}

    def add(r: dict) -> None:
        point = (float(r["INTPTLAT"]), float(r["INTPTLONG"]))
        found = towns.setdefault((r["USPS"], town_name(r["NAME"])), [])
        if all(km(point, other) > SAME_TOWN_KM for other in found):
            found.append(point)

    for r in rows(place_path):
        add(r)
    for r in rows(cousub_path):
        if not any(s in r["NAME"] for s in SKIP_COUSUB):
            add(r)
    with gzip.open(OUT / "places.tsv.gz", "wt", encoding="utf-8") as f:
        for (state, name), points in sorted(towns.items()):
            for lat, lng in points:
                f.write(f"{state}\t{name}\t{lat:.5f}\t{lng:.5f}\n")
    with gzip.open(OUT / "zips.tsv.gz", "wt", encoding="utf-8") as f:
        for r in rows(zcta_path):
            f.write(f"{r['GEOID']}\t{float(r['INTPTLAT']):.5f}\t{float(r['INTPTLONG']):.5f}\n")
    shared = sum(1 for points in towns.values() if len(points) > 1)
    print(f"{len(towns)} town names, {shared} shared by towns far apart")


if __name__ == "__main__":
    main(*sys.argv[1:4])
