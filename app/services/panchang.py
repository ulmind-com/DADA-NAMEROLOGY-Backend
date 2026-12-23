"""Panchang and muhurat, backed by the Navamsha API.

Upstream calls are metered, so results are cached in Mongo. The maths is
deterministic for a given date and place, which makes the cache permanent, and it is
split in two because of how the data behaves:

* tithi, nakshatra, yoga and karana change at the same instant everywhere, so one
  timeline per date serves every city;
* choghadiya, hora, Rahu Kaal and moonrise hang off local sunrise, so they are
  cached per date and city.

The key never leaves the server.
"""

from __future__ import annotations

import json
import logging
import threading
import time as time_mod
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, time, timedelta, timezone
from functools import lru_cache
from pathlib import Path

import httpx

from app.core.config import settings
from app.db.mongo import DB

log = logging.getLogger("dada.panchang")

TZ_HOURS = 5.5
IST = timezone(timedelta(hours=TZ_HOURS))
CACHE_VERSION = "v1"

# How far the app may browse. Bounded so a script cannot drain the monthly credits.
DAYS_BACK = 7
DAYS_AHEAD = 60

LIMBS = ("tithi", "nakshatra", "yoga", "karana")

# The API names each choghadiya but does not grade it. This is the standard
# grouping, with the literal sense of each word.
CHOGHADIYA = {
    "Amrit": ("good", "Nectar"),
    "Shubh": ("good", "Auspicious"),
    "Labh": ("good", "Gain"),
    "Char": ("neutral", "Moving"),
    "Rog": ("avoid", "Illness"),
    "Kaal": ("avoid", "Loss"),
    "Udveg": ("avoid", "Anxiety"),
}

MIN_WINDOW = timedelta(minutes=10)


class PanchangUnavailable(Exception):
    """The provider could not be reached, or refused the request."""


# ------------------------------------------------------------------ cities
@lru_cache
def cities() -> list[dict]:
    return json.loads((Path(__file__).parent / "cities.json").read_text(encoding="utf-8"))


def find_city(city_id: str) -> dict | None:
    return next((c for c in cities() if c["id"] == city_id), None)


# ---------------------------------------------------------------- upstream
def _call(endpoint: str, at: datetime, lat: float, lng: float) -> dict:
    local = at.astimezone(IST)
    body = {
        "year": local.year, "month": local.month, "date": local.day,
        "hours": local.hour, "minutes": local.minute, "seconds": local.second,
        "latitude": lat, "longitude": lng, "timezone": TZ_HOURS,
    }
    url = f"{settings.NAVAMSHA_BASE_URL}/panchang/{endpoint}"
    error = "no response"
    for attempt in range(3):
        if attempt:
            time_mod.sleep(0.6 * 2 ** (attempt - 1))
        try:
            res = httpx.post(
                url, json=body, headers={"X-API-Key": settings.NAVAMSHA_API_KEY}, timeout=8.0
            )
        except httpx.HTTPError as exc:
            error = type(exc).__name__
            continue
        if res.status_code == 200:
            try:
                return res.json()["output"]
            except (ValueError, KeyError) as exc:
                raise PanchangUnavailable(f"{endpoint}: unreadable response") from exc
        error = f"HTTP {res.status_code}"
        if res.status_code != 429 and res.status_code < 500:
            break
    log.warning("Navamsha %s failed: %s", endpoint, error)
    raise PanchangUnavailable(f"{endpoint}: {error}")


def _utc(value: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(UTC)


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


# ------------------------------------------------------------------- cache
_locks: dict[str, threading.Lock] = defaultdict(threading.Lock)


def _cached(db: DB, key: str, build) -> dict:
    col = db.raw["panchang_cache"]
    doc_id = f"{CACHE_VERSION}:{key}"
    if hit := col.find_one({"_id": doc_id}):
        return hit["data"]
    # Two users opening the same day at once must not both pay for it.
    with _locks[doc_id]:
        if hit := col.find_one({"_id": doc_id}):
            return hit["data"]
        data = build()
        col.replace_one(
            {"_id": doc_id},
            {"_id": doc_id, "data": data, "created_at": datetime.now(UTC)},
            upsert=True,
        )
    return data


# ------------------------------------------------------- per-date timeline
def _limb_timeline(kind: str, start: datetime, end: datetime) -> list[dict]:
    """Every tithi (or nakshatra...) that touches the span, with its end time."""
    ref = cities()[0]          # any place works: these instants are global
    out: list[dict] = []
    at = start
    for _ in range(8):
        raw = _call(kind, at, ref["lat"], ref["lng"])
        item, ends = raw[kind], _utc(raw["ends_at"]["utc_datetime"])
        if ends <= at:
            raise PanchangUnavailable(f"{kind}: end time did not advance")
        number = item.get("number", item.get("index"))
        if not out or out[-1]["number"] != number:
            entry = {
                "number": number,
                "name": item["name"],
                "start": out[-1]["end"] if out else None,
                "end": _iso(ends),
            }
            for extra in ("paksha", "lord"):
                if extra in item:
                    entry[extra] = item[extra]
            out.append(entry)
        if ends >= end:
            return out
        at = ends + timedelta(seconds=5)
    raise PanchangUnavailable(f"{kind}: timeline did not reach the end of the day")


def _build_date(day: date) -> dict:
    # Indian sunrises fall between about 04:15 and 07:30.
    start = datetime.combine(day, time(4, 0), IST)
    end = datetime.combine(day + timedelta(days=1), time(7, 45), IST)
    noon = datetime.combine(day, time(12, 0), IST)
    ref = cities()[0]
    with ThreadPoolExecutor(max_workers=4) as pool:
        limbs = {k: pool.submit(_limb_timeline, k, start, end) for k in LIMBS}
        facts = {
            k: pool.submit(_call, k, noon, ref["lat"], ref["lng"])
            for k in ("disha-shool", "ritu", "solstice")
        }
        disha = facts["disha-shool"].result()
        ritu = facts["ritu"].result()
        return {
            "limbs": {k: f.result() for k, f in limbs.items()},
            "weekday": {k: disha["weekday"][k] for k in ("name", "lord")},
            "disha_shool": disha["inauspicious_direction"],
            "ritu": {"name": ritu["ritu"], "season": ritu["season"]},
            "ayana": facts["solstice"].result()["ayana"],
        }


# ------------------------------------------------------- per-city schedule
def _spans(items: list[dict], label: str) -> list[dict]:
    return [
        {"name": i[label], "start": _iso(_utc(i["start"])), "end": _iso(_utc(i["end"]))}
        for i in items
    ]


def _periods(items: list[dict]) -> list[dict]:
    return [
        {"name": i["name"], "start": _iso(_utc(p["start"])), "end": _iso(_utc(p["end"]))}
        for i in items
        for p in i["period"]
    ]


def _event(raw: dict | None) -> str | None:
    """The moon can skip a rise or a set on a given day."""
    return _iso(_utc(raw["utc_datetime"])) if raw and raw.get("utc_datetime") else None


def _build_city(day: date, city: dict) -> dict:
    noon = datetime.combine(day, time(12, 0), IST)
    names = ("choghadiya", "hora", "good-bad-times", "moon-times")
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = {n: pool.submit(_call, n, noon, city["lat"], city["lng"]) for n in names}
        raw = {n: f.result() for n, f in futures.items()}
    chog, hora, times, moon = (raw[n] for n in names)
    return {
        "choghadiya": {p: _spans(chog[p], "name") for p in ("day", "night")},
        "hora": {p: _spans(hora[p], "lord") for p in ("day", "night")},
        # "Amrit" in this list is the Amrit choghadiya again, so it is left out.
        "special": [p for p in _periods(times["good"]) if p["name"] != "Amrit"],
        "inauspicious": _periods(times["bad"]),
        "moonrise": _event(moon.get("rise")),
        "moonset": _event(moon.get("set")),
    }


# ----------------------------------------------------------------- muhurat
def _overlap(a: dict, b: dict) -> timedelta:
    return min(_utc(a["end"]), _utc(b["end"])) - max(_utc(a["start"]), _utc(b["start"]))


def clear_spans(span: dict, blocks: list[dict]) -> list[dict]:
    """What is left of `span` once every block is cut out of it."""
    free = [(_utc(span["start"]), _utc(span["end"]))]
    for b in blocks:
        bs, be = _utc(b["start"]), _utc(b["end"])
        free = [
            piece
            for s, e in free
            for piece in ((s, min(e, bs)), (max(s, be), e))
            if piece[1] > piece[0]
        ]
    return [{"start": _iso(s), "end": _iso(e)} for s, e in free if e - s >= MIN_WINDOW]


def _muhurat(sched: dict) -> dict:
    bad = sched["inauspicious"]
    slots, windows = [], []
    for part in ("day", "night"):
        for c in sched["choghadiya"][part]:
            quality, meaning = CHOGHADIYA.get(c["name"], ("neutral", ""))
            clashes = [b["name"] for b in bad if _overlap(c, b) > timedelta(minutes=1)]
            slots.append({**c, "part": part, "quality": quality, "meaning": meaning,
                          "clashes": clashes})
            if quality == "good":
                windows += [
                    {"name": c["name"], "kind": "choghadiya", "meaning": meaning, **free}
                    for free in clear_spans(c, bad)
                ]
    special = []
    for s in sched["special"]:
        clashes = [b["name"] for b in bad if _overlap(s, b) > timedelta(minutes=1)]
        special.append({**s, "clashes": clashes})
        windows += [
            {"name": s["name"], "kind": "special", "meaning": "", **free}
            for free in clear_spans(s, bad)
        ]
    windows.sort(key=lambda w: w["start"])
    return {"slots": slots, "windows": windows, "inauspicious": bad, "special": special}


# ------------------------------------------------------------------ public
def today_ist() -> date:
    return datetime.now(IST).date()


def day_panchang(db: DB, city: dict, day: date) -> dict:
    sched = _cached(db, f"city:{city['id']}:{day}", lambda: _build_city(day, city))
    shared = _cached(db, f"date:{day}", lambda: _build_date(day))

    sunrise = sched["choghadiya"]["day"][0]["start"]
    sunset = sched["choghadiya"]["day"][-1]["end"]
    next_sunrise = sched["choghadiya"]["night"][-1]["end"]
    # The panchang day runs sunrise to sunrise, so drop what falls outside it.
    limbs = {
        kind: [s for s in items
               if s["end"] > sunrise and (s["start"] is None or s["start"] < next_sunrise)]
        for kind, items in shared["limbs"].items()
    }
    return {
        "date": day.isoformat(),
        "tz_offset_minutes": int(TZ_HOURS * 60),
        "city": {k: city[k] for k in ("id", "name", "state")},
        "weekday": shared["weekday"],
        "sunrise": sunrise,
        "sunset": sunset,
        "next_sunrise": next_sunrise,
        "moonrise": sched["moonrise"],
        "moonset": sched["moonset"],
        "limbs": limbs,
        "disha_shool": shared["disha_shool"],
        "ritu": shared["ritu"],
        "ayana": shared["ayana"],
        "muhurat": _muhurat(sched),
        "hora": [{**h, "part": p} for p in ("day", "night") for h in sched["hora"][p]],
    }


def current_panchang(db: DB, city: dict) -> dict:
    """Before sunrise the previous panchang day is still running."""
    now = datetime.now(IST)
    today = now.date()
    if now.hour < 4:
        return day_panchang(db, city, today - timedelta(days=1))
    result = day_panchang(db, city, today)
    if now < _utc(result["sunrise"]):
        return day_panchang(db, city, today - timedelta(days=1))
    return result


def warm_date(db: DB, day: date) -> None:
    """Fetch the slow shared timeline ahead of time, so tomorrow opens instantly."""
    try:
        _cached(db, f"date:{day}", lambda: _build_date(day))
    except PanchangUnavailable:
        pass          # the real request will retry and report it
