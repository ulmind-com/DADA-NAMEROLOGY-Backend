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
import math
import re
import threading
import time as time_mod
from collections import defaultdict, deque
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

# Tithis people look for on a calendar.
MARKED = {11: "ekadashi", 15: "purnima", 26: "ekadashi", 30: "amavasya"}

RASHIS = ("Aries", "Taurus", "Gemini", "Cancer", "Leo", "Virgo", "Libra", "Scorpio",
          "Sagittarius", "Capricorn", "Aquarius", "Pisces")
NAKSHATRAS = (
    "Ashwini", "Bharani", "Krittika", "Rohini", "Mrigashira", "Ardra", "Punarvasu", "Pushya",
    "Ashlesha", "Magha", "Purva Phalguni", "Uttara Phalguni", "Hasta", "Chitra", "Swati",
    "Vishakha", "Anuradha", "Jyeshtha", "Mula", "Purva Ashadha", "Uttara Ashadha", "Shravana",
    "Dhanishta", "Shatabhisha", "Purva Bhadrapada", "Uttara Bhadrapada", "Revati",
)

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


GRID = 0.2


def grid_id(lat: float, lng: float) -> str:
    return f"{round(lat / GRID) * GRID:.1f},{round(lng / GRID) * GRID:.1f}"


def find_city(city_id: str) -> dict | None:
    """A known city, or any point of the grid that other places in India are rounded to."""
    if known := next((c for c in cities() if c["id"] == city_id), None):
        return known
    if not re.fullmatch(r"\d{1,2}\.\d,\d{2}\.\d", city_id):
        return None
    lat, lng = map(float, city_id.split(","))
    if not (6 <= lat <= 37.6 and 68 <= lng <= 97.6) or grid_id(lat, lng) != city_id:
        return None
    return {"id": city_id, "name": "", "state": "", "lat": lat, "lng": lng}


# ---------------------------------------------------------------- upstream
# The provider refuses more than 10 calls in 3 seconds, and one new day takes 4. Calls over the
# limit wait their turn here instead of failing in front of a user.
RATE_CALLS, RATE_SECONDS = 9, 3.2
_sent: deque[float] = deque()
_sent_lock = threading.Lock()


def _take_turn() -> None:
    while True:
        with _sent_lock:
            now = time_mod.monotonic()
            while _sent and now - _sent[0] >= RATE_SECONDS:
                _sent.popleft()
            if len(_sent) < RATE_CALLS:
                _sent.append(now)
                return
            wait = RATE_SECONDS - (now - _sent[0])
        time_mod.sleep(wait + 0.01)


def _retry_after(res: httpx.Response) -> float:
    try:
        return min(float(res.headers["retry-after"]), 5.0) + 0.2
    except (KeyError, ValueError):
        return 1.5


def _call(endpoint: str, at: datetime, lat: float, lng: float) -> dict:
    local = at.astimezone(IST)
    body = {
        "year": local.year, "month": local.month, "date": local.day,
        "hours": local.hour, "minutes": local.minute, "seconds": local.second,
        "latitude": lat, "longitude": lng, "timezone": TZ_HOURS,
    }
    path = endpoint if "/" in endpoint else f"panchang/{endpoint}"
    url = f"{settings.NAVAMSHA_BASE_URL}/{path}"
    error = "no response"
    pause = 0.0
    for attempt in range(4):
        if attempt:
            time_mod.sleep(pause)
        pause = 0.6 * 2 ** attempt
        _take_turn()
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
        if res.status_code == 429:
            pause = _retry_after(res)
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
def _limb_timeline(kind: str, start: datetime, end: datetime, most: int = 8) -> list[dict]:
    """Every tithi (or nakshatra...) that touches the span, with its end time."""
    ref = cities()[0]          # any place works: these instants are global
    out: list[dict] = []
    at = start
    for _ in range(most):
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


# ---------------------------------------------------------- moon calendar
def _build_month(first: date) -> list[dict]:
    """Every tithi that touches the month, in order, with exact start and end."""
    after = (first + timedelta(days=32)).replace(day=1)
    start = datetime.combine(first, time(0, 0), IST)
    end = datetime.combine(after, time(8, 0), IST)
    cuts = [start + (end - start) * i / 4 for i in range(5)]
    with ThreadPoolExecutor(max_workers=4) as pool:
        parts = pool.map(
            lambda span: _limb_timeline("tithi", *span, most=14), zip(cuts, cuts[1:], strict=False)
        )
        rows = {t["end"][:16]: t for part in parts for t in part}   # the joins repeat one tithi
    ordered = [rows[k] for k in sorted(rows)]
    for before, this in zip(ordered, ordered[1:], strict=False):
        this["start"] = before["end"]
    if any(b["number"] != a["number"] % 30 + 1 for a, b in zip(ordered, ordered[1:], strict=False)):
        raise PanchangUnavailable("tithi calendar has a gap")
    return ordered


def sunrise_estimate(day: date, lat: float, lng: float) -> datetime:
    """Sunrise to about a minute of the provider's (sun's centre on the horizon), used only to pick a day's tithi.

    Asking the provider for 31 sunrises to label one month would waste credits.
    """
    n = 2 * math.pi * (day.timetuple().tm_yday - 1 + 0.25) / 365
    eq = 229.18 * (0.000075 + 0.001868 * math.cos(n) - 0.032077 * math.sin(n)
                   - 0.014615 * math.cos(2 * n) - 0.040849 * math.sin(2 * n))
    dec = (0.006918 - 0.399912 * math.cos(n) + 0.070257 * math.sin(n)
           - 0.006758 * math.cos(2 * n) + 0.000907 * math.sin(2 * n)
           - 0.002697 * math.cos(3 * n) + 0.00148 * math.sin(3 * n))
    phi = math.radians(lat)
    cos_h = math.cos(math.radians(90)) / (math.cos(phi) * math.cos(dec))
    hour = math.degrees(math.acos(cos_h - math.tan(phi) * math.tan(dec)))
    return datetime.combine(day, time(0, 0), UTC) + timedelta(minutes=720 - 4 * (lng + hour) - eq)


def month_calendar(db: DB, city: dict, first: date) -> dict:
    """Each day carries the tithi at its sunrise, which is how a panchang day is named."""
    tithis = _cached(db, f"month:{first:%Y-%m}", lambda: _build_month(first))
    days, day = [], first
    while day.month == first.month:
        at = _iso(sunrise_estimate(day, city["lat"], city["lng"]))
        now = next(t for t in tithis if (t["start"] is None or t["start"] <= at) and at < t["end"])
        days.append({"date": day.isoformat(),
                     "tithi": {k: now.get(k) for k in ("number", "name", "paksha")}})
        day += timedelta(days=1)
    last = _iso(datetime.combine(day, time(0, 0), IST))
    marks = [
        {**{k: t[k] for k in ("number", "name", "paksha", "start", "end")},
         "kind": MARKED[t["number"]]}
        for t in tithis
        if t["number"] in MARKED and t["start"] and t["start"] < last
    ]
    return {"month": f"{first:%Y-%m}", "days": days, "marks": marks}


# ----------------------------------------------------------- moon and you
def _moon_signs(day: date) -> list[dict]:
    """The sign the moon is in, and the moment it crosses into the next one."""
    start = datetime.combine(day, time(4, 0), IST)
    end = datetime.combine(day + timedelta(days=1), time(7, 45), IST)
    ref = cities()[0]

    def moon(at: datetime) -> dict:
        return _call("chandra-bala", at, ref["lat"], ref["lng"])["transit_moon"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(moon, (start, end))
    if a["sign"] == b["sign"]:
        return [{"name": a["sign"], "start": None, "end": None}]
    # The moon moves almost evenly, so one correction lands within a few seconds.
    ahead = lambda lng: (lng - a["longitude"]) % 360   # noqa: E731
    edge = 30 - a["longitude"] % 30
    speed = ahead(b["longitude"]) / (end - start).total_seconds()
    guess = start + timedelta(seconds=edge / speed)
    guess += timedelta(seconds=(edge - ahead(moon(guess)["longitude"])) / speed)
    turn = _iso(guess)
    return [{"name": a["sign"], "start": None, "end": turn},
            {"name": b["sign"], "start": turn, "end": None}]


def _middle(span: dict, day: date) -> datetime:
    """An instant safely inside the span, for asking about it."""
    lo = _utc(span["start"]) if span["start"] else datetime.combine(day, time(4, 0), IST)
    hi = (_utc(span["end"]) if span["end"]
          else datetime.combine(day + timedelta(days=1), time(7, 45), IST))
    return lo + (hi - lo) / 2


def _bala(db: DB, endpoint: str, span: dict, day: date) -> list[dict]:
    """Depends only on where the moon is, so 12 + 27 answers cover every day forever."""
    def build() -> list[dict]:
        ref = cities()[0]
        raw = _call(endpoint, _middle(span, day), ref["lat"], ref["lng"])
        if endpoint == "tara-bala":
            return [{"for": k, "name": v["tara_name"], "count": v["tara_number"],
                     "quality": v["quality"]}
                    for k, v in raw["results_by_birth_nakshatra"].items()]
        return [{"for": k, "name": v["name"], "count": v["position"], "quality": v["quality"]}
                for k, v in raw["results_by_birth_moon_sign"].items()]

    return _cached(db, f"{endpoint}:{span['name']}", build)


def day_stars(db: DB, day: date) -> dict:
    shared = _cached(db, f"date:{day}", lambda: _build_date(day))
    signs = _cached(db, f"signs:{day}", lambda: _moon_signs(day))
    nakshatras = shared["limbs"]["nakshatra"]
    return {
        "date": day.isoformat(),
        "signs": [{**s, "bala": _bala(db, "chandra-bala", s, day)} for s in signs],
        "nakshatras": [
            {**{k: n[k] for k in ("name", "start", "end")}, "bala": _bala(db, "tara-bala", n, day)}
            for n in nakshatras
        ],
    }


def birth_star(db: DB, born: datetime, city: dict) -> dict:
    key = f"birth:{born:%Y-%m-%dT%H:%M}:{city['id']}"
    raw = _cached(
        db, key, lambda: _call("astrology/birth-details", born, city["lat"], city["lng"])
    )
    more = raw["additional_info"]
    return {
        "nakshatra": raw["nakshatra"]["name"],
        "pada": raw["nakshatra"]["pada"],
        "nakshatra_lord": raw["nakshatra"]["lord"]["name"],
        "rashi": raw["chandra_rasi"]["name"],
        "rashi_lord": raw["chandra_rasi"]["lord"]["name"],
        "sun_rashi": raw["soorya_rasi"]["name"],
        "gana": more["ganam"], "yoni": more["animal_sign"], "nadi": more["nadi"],
        "picked": False,
    }


def picked_star(current: dict | None, rashi: str | None, nakshatra: str | None) -> dict:
    """Someone who knows their sign can just say so. Each sign holds 9 of the 108 padas,
    so a new choice that cannot go with the old one replaces it."""
    keep = {k: (current or {}).get(k) for k in ("rashi", "nakshatra")}
    if rashi:
        keep["rashi"] = rashi
    if nakshatra:
        keep["nakshatra"] = nakshatra
    if keep["rashi"] and keep["nakshatra"]:
        r, n = RASHIS.index(keep["rashi"]) * 9, NAKSHATRAS.index(keep["nakshatra"]) * 4
        if n + 4 <= r or n >= r + 9:
            keep["nakshatra" if rashi else "rashi"] = None
    return {**keep, "picked": True}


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
        _cached(db, f"signs:{day}", lambda: _moon_signs(day))
    except PanchangUnavailable:
        pass          # the real request will retry and report it
