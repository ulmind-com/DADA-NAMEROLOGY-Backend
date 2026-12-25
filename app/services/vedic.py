"""Vedic numerology readings from Kundlit's free tool.

Kundlit writes one reading per number, 1 to 9. We work out the person's numbers here and ask
only for "number 7", using a stand-in date, so no birth date or name ever leaves this server.
Kundlit asks for its source line to be shown wherever the text appears.
"""

from __future__ import annotations

import json
import logging
import re
import time
from datetime import UTC, date, datetime, timedelta

import httpx

from app.core.config import settings
from app.db.mongo import DB
from app.numerology.chaldean import reduce_to_root

log = logging.getLogger("dada.vedic")

FRESH = timedelta(days=7)


class VedicUnavailable(Exception):
    """Kundlit could not be reached and nothing is saved for this number."""


def stand_in_date(n: int) -> date:
    """A date whose Mulank and Bhagyank are both `n`."""
    return next(
        d for y in range(1991, 2000)
        if reduce_to_root(int((d := date(y, 1, n)).strftime("%d%m%Y"))) == n
    )


def _fetch(n: int) -> dict:
    try:
        res = httpx.post(
            settings.KUNDLIT_URL,
            headers={"Accept": "application/json, text/event-stream"},
            json={
                "jsonrpc": "2.0", "id": 1, "method": "tools/call",
                "params": {
                    "name": "get_numerology",
                    "arguments": {"birth_date": stand_in_date(n).isoformat()},
                },
            },
            timeout=10.0,
        )
        res.raise_for_status()
        body = res.text
        if "event-stream" in res.headers.get("content-type", ""):
            body = [ln[5:] for ln in body.splitlines() if ln.startswith("data:")][-1]
        text = json.loads(body)["result"]["content"][0]["text"]
        end = text.rindex("}") + 1
        data, source = json.loads(text[:end]), text[end:].strip()
        if data["mulank"] != n or not data["mulank_meaning"]:
            raise ValueError(f"asked for {n}, got {data['mulank']}")
        lucky = data["lucky"]
        return {
            "planet": data["mulank_planet"],
            "meaning": data["mulank_meaning"],
            "lucky": {
                "colors": list(lucky["colors"]), "day": lucky["day"],
                "direction": lucky["direction"], "gemstone": lucky["gemstone"],
            },
            "source": source or "Source: Kundlit (kundlit.com)",
        }
    except (httpx.HTTPError, ValueError, KeyError, IndexError, TypeError) as exc:
        log.warning("Kundlit reading %s failed: %s", n, exc)
        raise VedicUnavailable(str(n)) from exc


def reading(db: DB, n: int) -> dict:
    """Kundlit's reading for a number. Kept for a week; an older copy covers an outage."""
    col = db.raw["vedic_readings"]
    now = datetime.now(UTC)
    saved = col.find_one({"_id": n})
    if saved and now - saved["at"] < FRESH:
        return saved["data"]
    try:
        data = _fetch(n)
    except VedicUnavailable:
        if saved:
            return saved["data"]
        raise
    col.replace_one({"_id": n}, {"_id": n, "data": data, "at": now}, upsert=True)
    return data


def fill(db: DB, pause: float = 2.0) -> None:
    """Fetch what is missing or old, so that no reader waits for Kundlit."""
    for n in range(1, 10):
        try:
            reading(db, n)
        except VedicUnavailable:
            pass   # a reader who needs it will ask again
        except Exception:
            log.exception("Could not save the Vedic readings")
            return
        time.sleep(pause)


def source_link(source: str) -> str:
    """The page Kundlit's line points to, and never anywhere but Kundlit."""
    found = re.search(r"https://kundlit\.com/[^\s]*", source)
    return found.group(0) if found else "https://kundlit.com/numerology"
