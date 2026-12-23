"""Place search: the map service is faked, so these run offline."""

import pytest

from app.services import panchang as svc
from app.services import places
from tests.test_panchang import _clean_cache, _day, upstream  # noqa: F401

B = "/api/v1"


def _hit(name, lat, lng, **p):
    base = {"name": name, "type": "city", "state": "West Bengal", "countrycode": "IN"}
    return {"properties": {**base, **p}, "geometry": {"coordinates": [lng, lat]}}


@pytest.fixture
def web(client, monkeypatch):
    from app.db.mongo import get_database

    for name in ("places_cache", "places_used"):
        get_database()[name].delete_many({})
    state = {"calls": [], "photon": [], "nominatim": []}

    def fake(url, params):
        state["calls"].append((url, dict(params)))
        if "nominatim" in url:
            return state["nominatim"]
        found = state["photon"]
        return {"features": found(dict(params)) if callable(found) else found}

    monkeypatch.setattr(places, "_get", fake)
    return state


def _find(client, headers, q, state="West Bengal"):
    res = client.get(f"{B}/panchang/places", params={"q": q, "state": state}, headers=headers)
    return [(i["name"], i["pin"], i["area"]) for i in res.json()["items"]]


def _pick(client, headers, pin, name):
    return client.post(f"{B}/panchang/places", json={"pin": pin, "name": name}, headers=headers)


def test_suggestions_need_no_map_and_put_towns_nearby_first(client, user_headers, web):
    assert _find(client, user_headers, " Bara")[0][0].startswith("Bara")
    assert _find(client, user_headers, "barasa")[0] == ("Barasat", "700124", "North 24 Parganas")
    assert _find(client, user_headers, "kalyani")[0][:2] == ("Kalyani", "741235")
    assert _find(client, user_headers, "salt lake")[0][:2] == ("Saltlake", "700064")
    assert len(_find(client, user_headers, "pur")) == 8
    assert _find(client, user_headers, "zzqx") == [] == _find(client, user_headers, "ka")
    assert _find(client, user_headers, "a.*(") == []
    assert web["calls"] == []


def test_pincode_suggestions(client, user_headers, web):
    assert _find(client, user_headers, "741 235")[0] == ("Kalyani", "741235", "Nadia")
    assert _find(client, user_headers, "7412") == []        # not a whole pincode yet
    assert _find(client, user_headers, "999999") == []


def test_a_pick_is_placed_by_its_pincode_once(client, user_headers, web):
    web["photon"] = [_hit("Shop", 10.0, 77.0, postcode="741235"),
                     _hit("741235", 22.97, 88.45, type="other")]
    got = _pick(client, user_headers, "741235", "Kalyani").json()
    assert got == {"id": "23.0,88.4", "name": "Kalyani", "state": "West Bengal", "area": "741235"}
    assert _pick(client, user_headers, "741235", "Kalyani").json() == got
    assert len(web["calls"]) == 1
    assert _pick(client, user_headers, "741235", "Atlantis").status_code == 404


def test_a_pincode_missing_from_the_map_falls_back_to_the_town(client, user_headers, web):
    web["photon"] = lambda p: [] if p["q"].isdigit() else [_hit("Barasat", 22.72, 88.48)]
    assert _pick(client, user_headers, "700124", "Barasat").status_code == 200
    assert web["calls"][1][1]["q"] == "Barasat, North 24 Parganas, West Bengal"


def test_locate_names_the_town_and_rounds_the_spot(client, user_headers, web):
    web["photon"] = [_hit("B-7", 22.98, 88.43, type="district", city="Kalyani")]
    spot = {"lat": 22.981234, "lng": 88.434321}
    res = client.post(f"{B}/panchang/locate", json=spot, headers=user_headers)
    assert res.json()["name"] == "Kalyani"
    assert (web["calls"][0][1]["lat"], web["calls"][0][1]["lon"]) == ("22.98", "88.43")


def test_locate_outside_india_and_without_the_map(client, user_headers, web, monkeypatch):
    def at(lat, lng):
        return client.post(f"{B}/panchang/locate", json={"lat": lat, "lng": lng},
                           headers=user_headers)
    assert at(51.5, -0.12).status_code == 404

    def down(*_):
        raise places.PlacesUnavailable

    monkeypatch.setattr(places, "_get", down)
    assert at(22.57, 88.36).json()["name"] == "Kolkata"
    assert at(23.9, 87.5).json()["name"] == "My location"


def test_a_pick_works_even_when_a_map_is_down(client, user_headers, web, monkeypatch):
    fake = places._get

    def photon_down(url, params):
        if "photon" in url:
            raise places.PlacesUnavailable
        return fake(url, params)

    def all_down(*_):
        raise places.PlacesUnavailable

    # Both maps refuse: an estimate, which is not remembered.
    monkeypatch.setattr(places, "_get", all_down)
    rough = _pick(client, user_headers, "721154", "Deulia").json()
    assert rough["approx"] is True and svc.find_city(rough["id"])
    assert _pick(client, user_headers, "713201", "Durgapur").json()["id"] == "durgapur"

    # One map answers: the real spot, remembered from then on.
    web["nominatim"] = [{"lat": "22.38", "lon": "87.74"}]
    monkeypatch.setattr(places, "_get", photon_down)
    exact = _pick(client, user_headers, "721154", "Deulia").json()
    assert exact == {"id": "22.4,87.8", "name": "Deulia", "state": "West Bengal", "area": "721154"}
    monkeypatch.setattr(places, "_get", all_down)
    assert _pick(client, user_headers, "721154", "Deulia").json() == exact


def test_every_grid_point_is_within_reach_of_its_place():
    for lat, lng in ((8.09, 77.54), (34.15, 77.58), (23.91, 87.53), (27.99, 95.3)):
        spot = svc.find_city(places.place_id(lat, lng))
        assert abs(spot["lat"] - lat) <= 0.1001 and abs(spot["lng"] - lng) <= 0.1001
    for bad in ("23.9,87.5", "51.4,10.2", "1.0,80.0", "x", "24.0,87.6;"):
        assert svc.find_city(bad) is None


def test_panchang_for_a_grid_point_and_the_daily_limit(
    client, user_headers, web, upstream, monkeypatch  # noqa: F811
):
    monkeypatch.setattr(places, "PLACES_PER_DAY", 1)
    assert _day(client, user_headers, city="24.0,87.6").status_code == 200
    assert _day(client, user_headers, city="24.0,87.6").status_code == 200
    assert _day(client, user_headers, city="26.0,87.6").status_code == 429
    assert _day(client, user_headers, city="mumbai").status_code == 200
