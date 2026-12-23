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


# ---------------------------------------------------- moon calendar and stars
@pytest.fixture
def sky(monkeypatch):
    """A moon moving 13.2 degrees a day, with tithis 23h37m long."""
    size = timedelta(hours=23, minutes=37)
    calls = []

    def fake(endpoint, at, lat, lng):
        calls.append(endpoint)
        lng_moon = ((at - EPOCH).total_seconds() / 86400 * 13.2) % 360
        sign = svc.RASHIS[int(lng_moon // 30)]
        if endpoint in svc.LIMBS:
            n = (at - EPOCH) // size
            name = svc.NAKSHATRAS[n % 27] if endpoint == "nakshatra" else f"t{n % 30 + 1}"
            return {endpoint: {"number": n % 30 + 1, "name": name, "paksha": "Shukla"},
                    "ends_at": {"utc_datetime": _z(EPOCH + size * (n + 1))}}
        if endpoint == "chandra-bala":
            return {"transit_moon": {"longitude": lng_moon, "sign": sign},
                    "results_by_birth_moon_sign": {
                        r: {"position": 1, "name": sign, "quality": "favorable"}
                        for r in svc.RASHIS}}
        if endpoint == "tara-bala":
            return {"results_by_birth_nakshatra": {
                n: {"tara_name": "Sampat", "tara_number": 2, "quality": "favorable"}
                for n in svc.NAKSHATRAS}}
        if endpoint == "disha-shool":
            return {"weekday": {"name": "Friday", "lord": "Venus"},
                    "inauspicious_direction": "West"}
        if endpoint == "ritu":
            return {"ritu": "Hemanta", "season": "Pre-winter"}
        if endpoint == "solstice":
            return {"ayana": "Uttarayana"}
        if endpoint == "astrology/birth-details":
            return {"nakshatra": {"name": "Revati", "pada": 3, "lord": {"name": "Mercury"}},
                    "chandra_rasi": {"name": "Pisces", "lord": {"name": "Jupiter"}},
                    "soorya_rasi": {"name": "Cancer"},
                    "additional_info": {"ganam": "Deva", "animal_sign": "Elephant",
                                        "nadi": "Antya"}}
        raise AssertionError(endpoint)

    monkeypatch.setattr(svc, "_call", fake)
    return calls


@pytest.fixture
def clean_cache(client):
    from app.core.config import settings
    from app.db.mongo import get_client
    get_client()[settings.MONGODB_DB]["panchang_cache"].delete_many({})


def test_calendar_has_every_day_and_no_gaps(client, user_headers, sky, clean_cache):
    month = f"{svc.today_ist():%Y-%m}"
    url = f"{B}/panchang/calendar?month={month}&city=mumbai"
    got = client.get(url, headers=user_headers).json()
    assert [int(d["date"][-2:]) for d in got["days"]] == list(range(1, len(got["days"]) + 1))
    assert {m["kind"] for m in got["marks"]} <= {"ekadashi", "purnima", "amavasya"}
    assert got["marks"]
    before = len(sky)
    client.get(url.replace("mumbai", "delhi"), headers=user_headers)
    assert len(sky) == before       # tithis are the same everywhere, so nothing is re-bought


def test_calendar_month_is_bounded(client, user_headers, sky):
    for month in ("2019-01", "2099-01"):
        assert client.get(
            f"{B}/panchang/calendar?month={month}", headers=user_headers
        ).status_code == 400
    assert client.get(
        f"{B}/panchang/calendar?month=2026-13", headers=user_headers
    ).status_code == 422


def test_moon_sign_change_is_exact(sky):
    turns = 0
    for i in range(6):
        for s in svc._moon_signs((EPOCH + timedelta(days=10 + i)).date()):
            if s["end"]:
                turns += 1
                deg = (svc._utc(s["end"]) - EPOCH).total_seconds() / 86400 * 13.2 % 30
                assert min(deg, 30 - deg) < 0.01
    assert turns >= 2


def test_stars_cover_every_sign_and_nakshatra(client, user_headers, sky, clean_cache):
    got = client.get(f"{B}/panchang/stars?date={svc.today_ist()}", headers=user_headers).json()
    assert all([b["for"] for b in s["bala"]] == list(svc.RASHIS) for s in got["signs"])
    assert all([b["for"] for b in n["bala"]] == list(svc.NAKSHATRAS) for n in got["nakshatras"])


def test_birth_star_is_saved_without_overwriting_the_profile(client, user_headers, sky):
    me = client.post(
        f"{B}/panchang/my-star", headers=user_headers,
        json={"dob": "1990-01-01", "time": "10:30", "city": "kolkata"},
    ).json()
    assert me["birth_star"]["nakshatra"] == "Revati" and me["birth_star"]["rashi"] == "Pisces"
    assert me["dob"] == "1995-08-15"          # was already set
    assert me["birth_time"] == "10:30" and me["birth_place"] == "Kolkata"


def test_a_picked_sign_drops_a_nakshatra_that_cannot_match():
    star = {"rashi": "Pisces", "nakshatra": "Revati"}
    assert svc.picked_star(star, "Aries", None)["nakshatra"] is None
    assert svc.picked_star(star, None, "Uttara Bhadrapada")["rashi"] == "Pisces"
    # Krittika runs across Aries and Taurus
    for r in ("Aries", "Taurus"):
        assert svc.picked_star({"rashi": r}, None, "Krittika")["rashi"] == r
