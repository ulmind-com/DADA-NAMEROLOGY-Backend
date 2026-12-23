"""The nightly fill: the provider is faked."""

from datetime import timedelta

from app.db.mongo import DB, get_database
from app.services import panchang as svc
from app.services import panchang_warm as warm
from tests.test_panchang import _clean_cache, upstream  # noqa: F401


def test_fill_stores_two_weeks_once_then_only_the_new_day(client, upstream, monkeypatch):  # noqa: F811
    db = DB(get_database())
    for name in ("panchang_places", "panchang_usage", "jobs"):
        db.raw[name].delete_many({})
    warm.note_place(db, svc.find_city("24.0,87.6"))
    monkeypatch.setattr(warm, "ALWAYS", 1)
    monkeypatch.setattr(warm, "PAUSE", 0)
    monkeypatch.setattr(svc, "month_calendar", lambda *_: None)
    monkeypatch.setattr(svc, "_moon_signs", lambda _: [])       # not part of the fake provider
    monkeypatch.setattr(svc, "_bala", lambda *_: [])

    assert warm.fill(db) == warm.DAYS * 3          # shared part, the opened place, Kolkata
    upstream.clear()
    assert warm.fill(db) == 0 and upstream == []   # nothing is paid for twice
    svc.day_panchang(db, svc.find_city("24.0,87.6"), svc.today_ist() + timedelta(days=13))
    assert upstream == []

    tomorrow = svc.today_ist() + timedelta(days=1)
    monkeypatch.setattr(svc, "today_ist", lambda: tomorrow)
    assert warm.fill(db) == 3


def test_only_one_server_fills_at_a_time(client):
    db = DB(get_database())
    db.raw["jobs"].delete_many({})
    assert warm._claim(db) is True
    assert warm._claim(db) is False
    db.raw["jobs"].delete_many({})


def _fresh(monkeypatch) -> DB:
    db = DB(get_database())
    for name in ("panchang_places", "panchang_usage", "jobs"):
        db.raw[name].delete_many({})
    monkeypatch.setattr(svc, "_moon_signs", lambda _: [])
    monkeypatch.setattr(svc, "_bala", lambda *_: [])
    monkeypatch.setattr(warm, "PAUSE", 0)
    warm._wake.clear()
    return db


def test_a_new_place_is_ready_for_two_weeks_as_soon_as_it_is_opened(client, upstream, monkeypatch):  # noqa: F811
    db, place = _fresh(monkeypatch), svc.find_city("24.0,87.6")
    monkeypatch.setattr(warm, "ALWAYS", 0)
    monkeypatch.setattr(svc, "month_calendar", lambda *_: None)
    warm.note_place(db, place)
    assert warm._wake.is_set()                     # the filler starts now, not at the next hour
    warm.fill(db)
    warm._wake.clear()
    upstream.clear()
    for n in range(warm.DAYS):
        svc.day_panchang(db, place, svc.today_ist() + timedelta(days=n))
    warm.note_place(db, place)
    assert upstream == [] and not warm._wake.is_set()


def test_a_place_nobody_reopens_is_still_kept_ready(client, monkeypatch):
    db = _fresh(monkeypatch)
    long_ago = svc.datetime(2020, 1, 1, tzinfo=svc.UTC)
    db.raw["panchang_places"].insert_one({"_id": "24.0,87.6", "seen": long_ago, "opens": 1})
    assert "24.0,87.6" in [c["id"] for c in warm._places(db)]


def test_work_ahead_of_time_stops_at_the_monthly_limit(client, upstream, monkeypatch):  # noqa: F811
    db = _fresh(monkeypatch)
    monkeypatch.setattr(warm, "MONTH_CALLS", 0)
    assert warm._fill_days(db, [svc.find_city("24.0,87.6")]) == 0
    assert upstream == []


def test_calls_over_the_rate_limit_wait_and_a_refusal_is_retried(monkeypatch):
    clock, sent, refuse = [100.0], [], [True]
    monkeypatch.setattr(svc.time_mod, "monotonic", lambda: clock[0])
    monkeypatch.setattr(svc.time_mod, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    svc._sent.clear()

    def post(*_, **__):
        sent.append(clock[0])
        if refuse[0]:
            refuse[0] = False
            return svc.httpx.Response(429, headers={"retry-after": "2"}, json={})
        return svc.httpx.Response(200, json={"output": {"ok": True}})

    monkeypatch.setattr(svc.httpx, "post", post)
    for _ in range(25):
        assert svc._call("hora", svc.datetime.now(svc.IST), 22.0, 88.0) == {"ok": True}
    assert len(sent) == 26 and sent[1] - sent[0] >= 2
    assert all(b - a > 3 for a, b in zip(sent, sent[9:], strict=False))
    svc._sent.clear()
