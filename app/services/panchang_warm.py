"""Keeps the next two weeks of panchang in our own database, so nobody waits on the provider.

The server checks every hour, and once when it starts, and fetches only what is missing. On most
mornings that is one new day. The free server sleeps when unused, so a check can be missed; the
days already stored cover for it until the next one.

A place opened for the first time gets its two weeks at once, and from then on a new day every day
whether or not anyone opens it again.

Provider calls are metered. A day costs about 19 calls for everyone plus 4 for each place, so the 20
places opened last are kept ready: about 3,000 calls a month. Work done ahead of time stops at
MONTH_CALLS, which leaves the rest of the allowance for people opening a day that is not stored.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta

from pymongo.errors import DuplicateKeyError

from app.core.config import settings
from app.db.mongo import DB
from app.services import panchang as svc

log = logging.getLogger("dada.panchang")

DAYS = 14
MOST_PLACES = 20
ALWAYS = 5            # the first cities of our list, ready even if nobody opened them yet
PLACE_CALLS, DAY_CALLS = 4, 19
MONTH_CALLS = 4000
EVERY = 3600
LEASE = timedelta(minutes=20)


def live() -> bool:
    """Only the live server spends provider calls ahead of time."""
    return settings.ENV == "production" and bool(settings.NAVAMSHA_API_KEY)


def note_place(db: DB, city: dict) -> None:
    """Remember that a place was opened. A new one gets its two weeks straight away."""
    done = db.raw["panchang_places"].update_one(
        {"_id": city["id"]}, {"$set": {"seen": datetime.now(UTC)}, "$inc": {"opens": 1}}, upsert=True
    )
    if done.upserted_id is None or not live():
        return
    try:
        _fill_days(db, [city])
    except svc.PanchangUnavailable:
        log.warning("Could not get a new place ready; the hourly check will finish it")


def _afford(db: DB, calls: int) -> bool:
    col, month = db.raw["panchang_usage"], f"{svc.today_ist():%Y-%m}"
    spent = (col.find_one({"_id": month}) or {}).get("ahead", 0)
    if spent + calls > MONTH_CALLS:
        log.warning("Panchang fill is at its monthly limit of %s calls", MONTH_CALLS)
        return False
    col.update_one({"_id": month}, {"$inc": {"ahead": calls}}, upsert=True)
    return True


def _places(db: DB) -> list[dict]:
    used = db.raw["panchang_places"].find().sort("seen", -1)
    ids = [p["_id"] for p in used.limit(MOST_PLACES)]
    ids += [c["id"] for c in svc.cities()[:ALWAYS] if c["id"] not in ids]
    return [c for c in map(svc.find_city, ids[:MOST_PLACES]) if c]


def _claim(db: DB) -> bool:
    """Two servers overlap during a deploy; only one of them should spend the calls."""
    now = datetime.now(UTC)
    try:
        db.raw["jobs"].update_one(
            {"_id": "panchang_warm", "until": {"$lt": now}},
            {"$set": {"until": now + LEASE}}, upsert=True,
        )
        return True
    except DuplicateKeyError:
        return False


def _fill_days(db: DB, where: list[dict], stop: threading.Event | None = None) -> int:
    """Fetch what is missing for these places, nearest day first."""
    added, col, today = 0, db.raw["panchang_cache"], svc.today_ist()
    for n in range(DAYS):
        day = today + timedelta(days=n)
        keys = {f"{svc.CACHE_VERSION}:city:{c['id']}:{day}": c for c in where}
        stars = f"{svc.CACHE_VERSION}:signs:{day}"
        have = {d["_id"] for d in col.find({"_id": {"$in": [*keys, stars]}}, {"_id": 1})}
        if stars not in have:
            if not _afford(db, DAY_CALLS):
                return added
            svc.day_stars(db, day)
            added += 1
        for key, city in keys.items():
            if stop and stop.is_set():
                return added
            if key not in have:
                if not _afford(db, PLACE_CALLS):
                    return added
                svc.day_panchang(db, city, day)
                added += 1
    return added


def fill(db: DB, stop: threading.Event | None = None) -> int:
    """Top up every place we keep ready. Returns how many pieces were added."""
    if not _claim(db):
        return 0
    added = 0
    try:
        today = svc.today_ist()
        added = _fill_days(db, _places(db), stop)
        for day in {today.replace(day=1), (today + timedelta(days=DAYS)).replace(day=1)}:
            svc.month_calendar(db, svc.cities()[0], day)
    except svc.PanchangUnavailable:
        log.warning("Panchang fill stopped early; the next check carries on from here")
    finally:
        db.raw["jobs"].update_one({"_id": "panchang_warm"}, {"$set": {"until": datetime.now(UTC)}})
    if added:
        log.info("Panchang fill added %s pieces", added)
    return added


def start(db: DB) -> threading.Event:
    stop = threading.Event()

    def loop() -> None:
        while not stop.is_set():
            try:
                fill(db, stop)
            except Exception:
                log.exception("Panchang fill failed")
            stop.wait(EVERY)

    threading.Thread(target=loop, name="panchang-warm", daemon=True).start()
    return stop
