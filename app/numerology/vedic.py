"""Mulank, Bhagyank and Namank, and how the client's table says they get along."""

from __future__ import annotations

from datetime import date

from . import rules
from .chaldean import analyse_name, destiny_number, radical_number, reduction_chain
from .numeroscope import build as build_numeroscope


def _number(key: str, n: int, parts: list[int], total: int) -> dict:
    row = rules.number_compatibility(n)
    return {
        "key": key, "number": n, "parts": parts, "chain": reduction_chain(total),
        "planet": row.get("planet", ""), "role": row.get("role", ""),
    }


def relation(a: int, b: int) -> str:
    """How `a` sees `b` in the client's Compatibility of Numbers table."""
    row = rules.number_compatibility(a)
    if any(b in row.get(f"{k}_conditional", []) for k in ("lucky", "enemy", "neutral")):
        return "mixed"
    for key in ("lucky", "enemy", "neutral"):
        if b in row.get(key, []):
            return key
    return ""


def build(dob: date, name: str) -> dict:
    a = analyse_name(name)
    digits = [int(c) for c in dob.strftime("%d%m%Y") if c != "0"]
    day = [int(c) for c in str(dob.day)]
    mulank = radical_number(dob.day)
    bhagyank = destiny_number(dob.day, dob.month, dob.year)
    chart = rules.name_chart(a["compound"])
    scope = build_numeroscope(dob)

    numbers = [
        _number("mulank", mulank, day, sum(day)),
        _number("bhagyank", bhagyank, digits, sum(digits)),
        {
            **_number("namank", a["root"], [w["compound"] for w in a["words"]], a["compound"]),
            "meaning": chart.get("description", ""),
            "avoid": bool(chart) and not rules.name_favourable(a["compound"]),
        },
    ]
    pairs = (("mulank", "bhagyank"), ("mulank", "namank"), ("bhagyank", "namank"))
    by_key = {n["key"]: n["number"] for n in numbers}
    links = [
        {"from": x, "to": y, "level": relation(by_key[x], by_key[y])} for x, y in pairs
    ]
    return {
        "dob": dob.isoformat(),
        "name": a["normalized"],
        "numbers": numbers,
        "links": links,
        "lucky_numbers": scope["lucky_numbers"],
        "unlucky_numbers": scope["unlucky_numbers"],
        "neutral_numbers": scope["neutral_numbers"],
        "note": rules.compatibility_note()
        if any(x["level"] == "mixed" for x in links) else "",
    }
