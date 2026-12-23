"""The nightly fill: the provider is faked."""

from datetime import timedelta

from app.db.mongo import DB, get_database
from app.services import panchang as svc
from app.services import panchang_warm as warm
from tests.test_panchang import _clean_cache, upstream  # noqa: F401


def test_fill_stores_two_weeks_once_then_only_the_new_day(client, upstream, monkeypatch):  # noqa: F811
    db = DB(get_database())
    for name in ("panchang_places", "jobs"):
        db.raw[name].delete_many({})
    warm.note_place(db, "24.0,87.6")
    monkeypatch.setattr(warm, "ALWAYS", 1)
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
