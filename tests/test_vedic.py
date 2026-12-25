"""Vedic numerology: the numbers, the client's relations, and Kundlit behind a fake."""

import json
from datetime import date, timedelta

import httpx
import pytest

from app.core.security import create_access_token
from app.db.mongo import DB, get_database
from app.models.models import User
from app.numerology.chaldean import destiny_number, radical_number
from app.numerology.vedic import build
from app.services import vedic as svc

SOURCE = "Source: Kundlit (kundlit.com) - arithmetic. More: https://kundlit.com/numerology?utm_medium=mcp"


@pytest.fixture
def kundlit(monkeypatch):
    """Answers like Kundlit; `sent` holds every request body, `down` breaks it."""
    state = {"sent": [], "down": False}

    def post(url, **kw):
        state["sent"].append(kw["json"])
        req = httpx.Request("POST", url)
        if state["down"]:
            return httpx.Response(502, request=req)
        born = date.fromisoformat(kw["json"]["params"]["arguments"]["birth_date"])
        n = radical_number(born.day)
        text = json.dumps({
            "mulank": n, "mulank_planet": f"P{n}", "mulank_meaning": f"meaning {n}",
            "lucky": {"numbers": [n], "colors": ["Red"], "day": "Tuesday",
                      "direction": "South", "gemstone": "Red Coral (Moonga)"},
        }) + "\n\n" + SOURCE
        body = json.dumps({"result": {"content": [{"type": "text", "text": text}]}})
        return httpx.Response(200, request=req, text=f"event: message\ndata: {body}\n\n",
                              headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(svc.httpx, "post", post)
    DB(get_database()).raw["vedic_readings"].delete_many({})
    return state


@pytest.fixture
def headers(client):
    users = DB(get_database()).users
    me = users.find_one({"email": "vedic@example.com"}) or users.insert(User(email="vedic@example.com"))
    return {"Authorization": f"Bearer {create_access_token(me.id)}"}


def test_the_clients_worked_example():
    r = build(date(1985, 6, 18), "Pankaj Kabiraj")
    m, b, n = r["numbers"]
    assert (m["number"], m["parts"], m["chain"], m["planet"], m["role"]) == (9, [1, 8], [9], "Mars", "Commander")
    assert (b["number"], b["chain"], b["planet"]) == (2, [38, 11, 2], "Moon")
    assert (n["number"], n["parts"], n["chain"]) == (1, [18, 10], [28, 10, 1])
    assert n["meaning"].startswith("You may have emotional pain") and n["avoid"]
    assert [x["level"] for x in r["links"]] == ["enemy", "lucky", "lucky"]
    assert (r["lucky_numbers"], r["unlucky_numbers"]) == ([1, 3, 5], [2, 4, 8, 9])


def test_every_pair_in_the_clients_table_has_a_relation():
    from app.numerology.vedic import relation
    missing = [(a, b) for a in range(1, 10) for b in range(1, 10) if not relation(a, b)]
    assert missing == []
    assert relation(8, 4) == "mixed" and relation(3, 7) == "mixed"


def test_stand_in_dates_carry_the_number_twice():
    for n in range(1, 10):
        d = svc.stand_in_date(n)
        assert radical_number(d.day) == n == destiny_number(d.day, d.month, d.year)


def test_no_birth_date_or_name_reaches_kundlit(client, headers, kundlit):
    res = client.post("/api/v1/numerology/vedic", headers=headers,
                      json={"dob": "1985-06-18", "name": "Pankaj Kabiraj"})
    assert res.status_code == 200, res.text
    r = res.json()["result"]
    assert [x["meaning"][:9] for x in r["numbers"][:2]] == ["meaning 9", "meaning 2"]
    assert r["lucky"]["day"] == "Tuesday" and "numbers" not in r["lucky"]
    assert r["source"] == SOURCE and r["source_url"].startswith("https://kundlit.com/numerology")
    sent = json.dumps(kundlit["sent"])
    assert len(kundlit["sent"]) == 2 and "1985" not in sent and "ankaj" not in sent.lower()

    client.post("/api/v1/numerology/vedic", headers=headers, json={"dob": "1985-06-18", "name": "Asha"})
    assert len(kundlit["sent"]) == 2, "a saved reading is not asked for again"


def test_an_outage_uses_the_older_copy_or_says_so(client, headers, kundlit):
    ask = {"dob": "1985-06-18", "name": "Asha"}
    kundlit["down"] = True
    res = client.post("/api/v1/numerology/vedic", headers=headers, json=ask)
    assert res.status_code == 503 and "not available" in res.text

    kundlit["down"] = False
    assert client.post("/api/v1/numerology/vedic", headers=headers, json=ask).status_code == 200
    col = DB(get_database()).raw["vedic_readings"]
    for doc in col.find():
        col.update_one({"_id": doc["_id"]}, {"$set": {"at": doc["at"] - timedelta(days=30)}})
    kundlit["down"] = True
    assert client.post("/api/v1/numerology/vedic", headers=headers, json=ask).status_code == 200


def test_bad_input_and_signed_out(client, headers, kundlit):
    url = "/api/v1/numerology/vedic"
    assert client.post(url, json={"dob": "1985-06-18", "name": "Asha"}).status_code == 401
    for bad in ({"dob": "2999-01-01", "name": "Asha"}, {"dob": "1985-06-18", "name": "আশা"},
                {"dob": "1985-06-18", "name": ""}):
        assert client.post(url, headers=headers, json=bad).status_code == 422
    assert kundlit["sent"] == []


def test_filling_ahead_covers_all_nine_once(client, kundlit):
    db = DB(get_database())
    svc.fill(db, pause=0)
    svc.fill(db, pause=0)
    assert len(kundlit["sent"]) == 9
    assert sorted(d["_id"] for d in db.raw["vedic_readings"].find()) == list(range(1, 10))
