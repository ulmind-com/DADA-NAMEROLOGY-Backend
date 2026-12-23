"""Keeps the next two weeks of panchang in our own database, so nobody waits on the provider.

The server checks every hour, and once when it starts, and fetches only what is missing. On most
mornings that is one new day. The free server sleeps when unused, so a check can be missed; the
days already stored cover for it until the next one.

Provider calls are metered. A day costs about 19 calls for everyone plus 4 for each place, so only
places people have opened lately are kept ready: at most about 3,000 calls a month.
"""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta

from pymongo.errors import DuplicateKeyError

from app.db.mongo import DB
from app.services import panchang as svc

log = logging.getLogger("dada.panchang")

DAYS = 14
MOST_PLACES = 20
ALWAYS = 5            # the first cities of our list, ready even if nobody opened them yet
EVERY = 3600
LEASE = timedelta(minutes=20)


def note_place(db: DB, city_id: str) -> None:
    db.raw["panchang_places"].update_one(
        {"_id": city_id}, {"$set": {"seen": datetime.now(UTC)}, "$inc": {"opens": 1}}, upsert=True
    )


def _places(db: DB) -> list[dict]:
    since = datetime.now(UTC) - timedelta(days=DAYS)
    used = db.raw["panchang_places"].find({"seen": {"$gte": since}}).sort("opens", -1)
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


def fill(db: DB, stop: threading.Event | None = None) -> int:
    """Fetch whatever is missing, nearest day first. Returns how many pieces were added."""
    if not _claim(db):
        return 0
    added = 0
    try:
        today, where = svc.today_ist(), _places(db)
        col = db.raw["panchang_cache"]
        for n in range(DAYS):
            day = today + timedelta(days=n)
            keys = {f"{svc.CACHE_VERSION}:city:{c['id']}:{day}": c for c in where}
            stars = f"{svc.CACHE_VERSION}:signs:{day}"
            have = {d["_id"] for d in col.find({"_id": {"$in": [*keys, stars]}}, {"_id": 1})}
            if stars not in have:
                svc.day_stars(db, day)
                added += 1
            for key, city in keys.items():
                if stop and stop.is_set():
                    return added
                if key not in have:
                    svc.day_panchang(db, city, day)
                    added += 1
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
