"""Panchang: the provider is faked, so these run offline and spend no credits."""

from datetime import UTC, datetime, timedelta

import pytest

from app.services import panchang as svc

B = "/api/v1"
CHOG_DAY = ["Labh", "Amrit", "Kaal", "Shubh", "Rog", "Udveg", "Char", "Labh"]
CHOG_NIGHT = ["Udveg", "Shubh", "Amrit", "Char", "Rog", "Kaal", "Labh", "Udveg"]
EPOCH = datetime(2026, 1, 1, tzinfo=UTC)


def _z(t):
    return t.isoformat()


def _split(start, end, names, key):
    step = (end - start) / len(names)
    return [
        {key: n, "slot": i + 1, "start": _z(start + step * i), "end": _z(start + step * (i + 1))}
        for i, n in enumerate(names)
    ]


@pytest.fixture
def upstream(monkeypatch):
    calls = []

    def fake(endpoint, at, lat, lng):
        calls.append(endpoint)
        local = at.astimezone(svc.IST)
        sunrise = local.replace(hour=6, minute=0, second=0, microsecond=0)
        sunset, nxt = sunrise + timedelta(hours=12), sunrise + timedelta(hours=24)
        slot = timedelta(minutes=90)
        if endpoint in svc.LIMBS:
            size = timedelta(hours=11)
            n = (at - EPOCH) // size
            item = {"number": n % 30 + 1, "name": f"{endpoint}-{n % 30 + 1}"}
            return {endpoint: item, "ends_at": {"utc_datetime": _z(EPOCH + size * (n + 1))}}
        if endpoint == "choghadiya":
            return {"day": _split(sunrise, sunset, CHOG_DAY, "name"),
                    "night": _split(sunset, nxt, CHOG_NIGHT, "name")}
        if endpoint == "hora":
            return {"day": _split(sunrise, sunset, ["Mercury"] * 12, "lord"),
                    "night": _split(sunset, nxt, ["Sun"] * 12, "lord")}
        if endpoint == "good-bad-times":
            def per(name, a, b):
                return {"name": name, "period": [{"start": _z(a), "end": _z(b)}]}
            return {
                "good": [per("Amrit", sunrise + slot, sunrise + 2 * slot),
                         per("Abhijit Muhurat", sunrise + timedelta(hours=5, minutes=36),
                             sunrise + timedelta(hours=6, minutes=24))],
                "bad": [per("Yamaganda", sunrise + slot, sunrise + 2 * slot),
                        per("Rahu Kaal", sunrise + 4 * slot, sunrise + 5 * slot)],
            }
        if endpoint == "moon-times":
            return {"rise": None, "set": {"utc_datetime": _z(sunrise)}}
        if endpoint == "disha-shool":
            return {"weekday": {"name": "Wednesday", "lord": "Mercury"},
                    "inauspicious_direction": "North"}
        if endpoint == "ritu":
            return {"ritu": "Hemanta", "season": "Pre-winter"}
        return {"ayana": "Uttarayana"}

    monkeypatch.setattr(svc, "_call", fake)
    return calls


@pytest.fixture(autouse=True)
def _clean_cache(client):
    from app.db.mongo import get_database

    get_database()["panchang_cache"].delete_many({})


def _day(client, headers, offset=1, city="kolkata"):
    on = svc.today_ist() + timedelta(days=offset)
    return client.get(f"{B}/panchang/day?city={city}&date={on}", headers=headers)


def test_day_shape_and_limbs_cover_sunrise_to_sunrise(client, user_headers, upstream):
    body = _day(client, user_headers).json()
    assert len(body["muhurat"]["slots"]) == 16
    assert len(body["hora"]) == 24
    assert body["moonrise"] is None and body["moonset"]
    for segs in body["limbs"].values():
        assert segs[0]["start"] is None or segs[0]["start"] <= body["sunrise"]
        assert segs[-1]["end"] >= body["next_sunrise"]
        for a, b in zip(segs, segs[1:], strict=False):
            assert a["end"] == b["start"] and a["number"] != b["number"]


def test_good_windows_never_touch_an_inauspicious_period(client, user_headers, upstream):
    m = _day(client, user_headers).json()["muhurat"]
    for w in m["windows"]:
        for b in m["inauspicious"]:
            assert w["end"] <= b["start"] or w["start"] >= b["end"]
    amrit = next(s for s in m["slots"] if s["name"] == "Amrit" and s["part"] == "day")
    assert amrit["clashes"] == ["Yamaganda"]
    # Abhijit straddles the start of Rahu Kaal, so only its clear part is offered.
    abhijit = next(w for w in m["windows"] if w["name"] == "Abhijit Muhurat")
    rahu = next(b for b in m["inauspicious"] if b["name"] == "Rahu Kaal")
    assert abhijit["end"] == rahu["start"]


def test_cache_shares_the_date_and_repeats_are_free(client, user_headers, upstream):
    _day(client, user_headers)
    first = len(upstream)
    _day(client, user_headers)
    assert len(upstream) == first
    _day(client, user_headers, city="mumbai")
    assert sorted(upstream[first:]) == ["choghadiya", "good-bad-times", "hora", "moon-times"]


def test_failed_upstream_is_a_503_and_is_not_cached(client, user_headers, upstream, monkeypatch):
    good = svc._call

    def boom(*_):
        raise svc.PanchangUnavailable("down")

    monkeypatch.setattr(svc, "_call", boom)
    assert _day(client, user_headers).status_code == 503
    monkeypatch.setattr(svc, "_call", good)
    assert _day(client, user_headers).status_code == 200


def test_guards(client, user_headers, upstream):
    assert client.get(f"{B}/panchang/day").status_code == 401
    assert _day(client, user_headers, city="atlantis").status_code == 404
    assert _day(client, user_headers, offset=400).status_code == 400
    assert upstream == []
    ids = [c["id"] for c in client.get(f"{B}/panchang/cities").json()["items"]]
    assert "kolkata" in ids and len(ids) == len(set(ids))
    assert client.get(f"{B}/config").json()["panchang_enabled"] is True
