"""Finding a place in India by name, pincode or phone location.

Suggestions come from a list of post offices kept with the app (GeoNames, CC BY 4.0), so typing
never waits on anyone. Only a place somebody picks is looked up on the map (Photon, on
OpenStreetMap data), once, and remembered.

A place becomes either one of our known cities or a point on a 0.2 degree grid, so neighbours
share one cached panchang. Sunrise at any address is then at most about 25 seconds from the one
calculated for its point.
"""

from __future__ import annotations

import gzip
import logging
import re
import time
from datetime import UTC, datetime
from functools import lru_cache
from pathlib import Path

import httpx

from app.db.mongo import DB
from app.services.panchang import cities, find_city, grid_id, today_ist

log = logging.getLogger("dada.places")

PHOTON = "https://photon.komoot.io"
NOMINATIM = "https://nominatim.openstreetmap.org/search"
AGENT = {"User-Agent": "numerology-app/1.0"}
LAYERS = [("layer", x) for x in ("city", "district", "locality", "county")]
SOUTH, NORTH, WEST, EAST = 6.0, 37.6, 68.0, 97.6
# A new grid point costs provider credits, so one account cannot open them without end.
PLACES_PER_DAY = 12


class PlacesUnavailable(Exception):
    """The place search could not be reached."""


def in_india_box(lat: float, lng: float) -> bool:
    return SOUTH <= lat <= NORTH and WEST <= lng <= EAST


def place_id(lat: float, lng: float) -> str:
    near = min(cities(), key=lambda c: max(abs(c["lat"] - lat), abs(c["lng"] - lng)))
    if max(abs(near["lat"] - lat), abs(near["lng"] - lng)) <= 0.1:
        return near["id"]
    return grid_id(lat, lng)


def _get(url: str, params: list[tuple[str, str]]):
    error = ""
    for attempt in range(2):
        if attempt:
            time.sleep(0.5)
        try:
            res = httpx.get(url, params=params, headers=AGENT, timeout=5.0)
            res.raise_for_status()
            return res.json()
        except (httpx.HTTPError, ValueError) as exc:
            error = type(exc).__name__
    log.warning("Place lookup failed: %s", error)
    raise PlacesUnavailable


def _photon(path: str, params: list[tuple[str, str]]) -> list[dict]:
    found = _get(f"{PHOTON}/{path}", [*params, ("lang", "en")]).get("features", [])
    out = []
    for f in found:
        lng, lat = f["geometry"]["coordinates"]
        p = f["properties"]
        if p.get("countrycode") == "IN" and in_india_box(lat, lng):
            out.append({**p, "lat": lat, "lng": lng})
    return out


@lru_cache
def _post_offices() -> str:
    """One line per place, `name, pincode, is a town, district, state`, kept as a single string:
    scanning it takes a few milliseconds and a fraction of the memory of 100,000 objects."""
    raw = (Path(__file__).parent / "pincodes.txt.gz").read_bytes()
    return "\n" + gzip.decompress(raw).decode() + "\n"


@lru_cache
def _points() -> dict[str, tuple[float, float]]:
    raw = gzip.decompress((Path(__file__).parent / "pincode_points.txt.gz").read_bytes()).decode()
    rows = (line.split("\t") for line in raw.splitlines())
    return {pin: (float(lat), float(lng)) for pin, lat, lng in rows}


def _estimate(row: dict) -> str | None:
    """Roughly where a place is, from our own files: usually within a minute of sunrise,
    a few minutes at worst."""
    for name in (row["name"], row["area"]):
        for c in cities():
            if c["name"].lower() == name.lower() and c["state"] == row["state"]:
                return c["id"]
    point = _points().get(row["pin"])
    return place_id(*point) if point else None


def _rows(pattern: str) -> list[dict]:
    out = []
    for m in re.finditer(pattern, _post_offices(), re.I | re.M):
        name, pin, town, district, state = m.group().split("\t")
        out.append({"name": name, "pin": pin, "town": town == "1", "area": district,
                    "state": state})
    return out


def search(text: str, state: str = "") -> list[dict]:
    """Up to 8 suggestions: exact names first, then towns, then places in the user's own state."""
    q = re.sub(r"\s+", " ", text).strip().lower()
    digits = q.replace(" ", "")
    if digits.isdigit():
        if not re.fullmatch(r"[1-9]\d{5}", digits):
            return []
        rows = _rows(rf"^[^\t\n]+\t{digits}\t.*$")
        rows.sort(key=lambda r: (not r["town"], len(r["name"]), r["name"]))
    else:
        if len(q) < 3:
            return []
        # "Salt Lake" and "Saltlake" are the same place, whichever way it was typed.
        word = " ?".join(re.escape(c) for c in q.replace(" ", ""))
        rows = _rows(rf"^{word}.*$")
        if len(rows) < 8:
            rows += _rows(rf"^[^\t\n]+[ -]{word}[^\t\n]*\t.*$")
        rows.sort(key=lambda r: (
            not (r["town"] and r["state"] == state and r["name"].lower()[:3] == q[:3]),
            r["name"].lower().replace(" ", "") != q.replace(" ", ""), not r["town"], r["state"] != state,
            len(r["name"]), r["name"], r["area"],
        ))
    keys = ("name", "pin", "area", "state")
    return [{k: r[k] for k in keys} for r in rows[:8]]


def _cached(db: DB, key: str, build):
    col = db.raw["places_cache"]
    if hit := col.find_one({"_id": key}):
        return hit["data"]
    data = build()
    if data:
        col.replace_one({"_id": key}, {"data": data, "created_at": datetime.now(UTC)}, upsert=True)
    return data


def resolve(db: DB, pin: str, name: str) -> dict | None:
    """Where a suggestion is, so the panchang can be calculated for it."""
    row = next((r for r in _rows(rf"^{re.escape(name)}\t{pin}\t.*$")), None)
    if not row:
        return None

    names = [f"{name}, {row['area']}, {row['state']}", f"{row['area']}, {row['state']}"]

    def photon() -> dict | None:
        hits = [p for p in _photon("api", [("q", pin), ("limit", "5")])
                if pin in (p.get("name"), p.get("postcode"))]
        hits.sort(key=lambda h: h.get("name") != pin)
        for place in names:
            hits = hits or _photon("api", [("q", place), ("limit", "3"), *LAYERS])
        return {"id": place_id(hits[0]["lat"], hits[0]["lng"])} if hits else None

    def nominatim() -> dict | None:
        for ask in (("postalcode", pin), ("q", names[0])):
            for h in _get(NOMINATIM, [ask, ("countrycodes", "in"), ("format", "jsonv2"),
                                      ("limit", "1")]):
                return {"id": place_id(float(h["lat"]), float(h["lon"]))}
        return None

    # Both maps are free and sometimes refuse. A pick must still work, so estimate as a last
    # resort, and leave that out of the cache so the maps are asked again next time.
    out = {"name": row["name"], "state": row["state"], "area": pin}
    for ask in (photon, nominatim):
        try:
            if spot := _cached(db, f"pin:{pin}", ask):
                return {**out, "id": spot["id"]}
        except PlacesUnavailable:
            continue
    where = _estimate(row)
    return where and {**out, "id": where, "approx": True}


def locate(db: DB, lat: float, lng: float) -> dict | None:
    """The town at a phone's location, or None outside India.

    Rounded to about a kilometre first: the exact spot is neither needed, kept nor passed on.
    """
    lat, lng = round(lat, 2), round(lng, 2)

    def build() -> dict | None:
        at = [("lat", str(lat)), ("lon", str(lng)), ("radius", "15"), ("limit", "6"), *LAYERS]
        hits = _photon("reverse", at)
        if not hits:
            return None
        town = next((h for h in hits if h.get("city") or h.get("type") == "city"), None)
        p = town or next((h for h in hits if h.get("type") != "county"), hits[0])
        name = (p.get("city") or p["name"]) if town else p["name"]
        return {"id": place_id(lat, lng), "name": name, "state": p.get("state") or "", "area": ""}

    return _cached(db, f"at:{lat},{lng}", build)


def unnamed(lat: float, lng: float) -> dict | None:
    if not in_india_box(lat, lng):
        return None
    known = find_city(place_id(lat, lng))
    return {"id": known["id"], "name": known["name"] or "My location", "state": known["state"],
            "area": ""}


def allow_place(db: DB, user_id: str, city_id: str) -> bool:
    """Known cities are always open; other points count towards a daily limit."""
    if any(c["id"] == city_id for c in cities()) or not find_city(city_id):
        return True
    col, key = db.raw["places_used"], {"_id": f"{user_id}:{today_ist()}"}
    used = (col.find_one(key) or {}).get("places", [])
    if city_id in used:
        return True
    if len(used) >= PLACES_PER_DAY:
        return False
    # Only today's count matters. `seen` lets the database clear it, so no history of places builds up.
    col.update_one(
        key, {"$addToSet": {"places": city_id}, "$set": {"seen": datetime.now(UTC)}}, upsert=True
    )
    return True
