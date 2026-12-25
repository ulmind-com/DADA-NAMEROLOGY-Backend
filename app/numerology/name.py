"""Name / business-name numerology: free result, paid full report, corrections."""

from __future__ import annotations

from datetime import date

from . import rules
from .chaldean import (
    CHALDEAN_MAP,
    analyse_name,
    destiny_number,
    normalize_name,
    radical_number,
    reduce_to_root,
    reduction_chain,
)

# ------------------------------------------------------------------ helpers


def _compat(a: int, b: int) -> dict:
    """How two root numbers sit with each other."""
    pa = rules.root_profile_client(a)
    if not pa:
        return {"level": "neutral", "label": "Neutral", "color": "#E0A32E", "note": ""}
    if b in pa.get("friendly", []):
        return {
            "level": "friendly", "label": "Friendly", "color": "#1E9E6A",
            "note": f"{pa.get('planet')} supports {rules.root_profile_client(b).get('planet')} — this combination helps you.",
        }
    if b in pa.get("enemy", []):
        return {
            "level": "enemy", "label": "Enemy", "color": "#D24B4B",
            "note": f"{pa.get('planet')} opposes {rules.root_profile_client(b).get('planet')} — this combination creates friction.",
        }
    return {
        "level": "neutral", "label": "Neutral", "color": "#E0A32E",
        "note": f"{pa.get('planet')} is neutral to {rules.root_profile_client(b).get('planet')} — no strong push either way.",
    }


def _luckiest_letters(target_roots: list[int]) -> list[str]:
    return sorted({ch for ch, v in CHALDEAN_MAP.items() if v in target_roots})


# ------------------------------------------------------- free / quick result
def quick_name(name: str, kind: str = "personal") -> dict:
    """Free name result.

    Personal names read the client's Name Compound Chart; business names read the
    client's separate Business Numerology database.
    """
    a = analyse_name(name)
    compound = a["compound"]
    total = a["root"]
    is_business = kind == "business"

    if is_business:
        entry = rules.business_compound(compound)
        master = rules.business_master(compound)
        description = entry.get("business_text", "") or master.get("description", "")
        favourable = rules.business_favourable(compound)
    else:
        entry = rules.name_chart(compound)
        master = {}
        description = entry.get("description", "")
        favourable = rules.name_favourable(compound)
    rating = "good" if favourable else "bad"

    if favourable:
        suggest = (
            "This business name is well aligned with its number. No correction is required."
            if is_business
            else "Your name is well aligned with its number. No correction is required — "
            "keep the spelling exactly as it is."
        )
    else:
        suggest = (
            "This business name is not perfectly aligned. It would be advisable to make "
            "the necessary corrections."
            if is_business
            else "Your Name is not perfectly aligned. It would be advisable to make "
            "the necessary corrections."
        )

    out = {
        "kind": kind,
        "name": name,
        "normalized": a["normalized"],
        "compound": compound,
        "total": total,
        "chain": a["chain"],
        "title": (master.get("title") or f"Number {compound}") if is_business
                 else f"Name Number {compound}",
        "rating": rating,
        "rating_color": rules.rating_color(rating),
        "description": description,
        "short": rules.name_root_short(total),
        "suggest": suggest,
        "needs_correction": not favourable,
        "words": [
            {"word": w["word"], "compound": w["compound"], "root": w["root"]}
            for w in a["words"]
        ],
    }

    if is_business:
        # everything below comes straight from the client's business database
        out["business"] = {
            "archetype": master.get("archetype", ""),
            "stars": entry.get("stars", 0),
            "star_rating": entry.get("rating", ""),
            "detailed_description": master.get("description", ""),
            "example_company": master.get("example_company", ""),
            "industries": master.get("industries", ""),
            "founder_compatibility": master.get("founder_compatibility", ""),
            "financial": master.get("financial", ""),
            "customer": master.get("customer", ""),
            "stability_score": master.get("stability_score"),
            "expansion_score": master.get("expansion_score"),
            "risk": master.get("risk", ""),
            "case_study": master.get("case_study", ""),
        }
    return out


# --------------------------------------------------------- name corrections
_VARIANT_RULES: list[tuple[str, str]] = [
    ("EE", "I"), ("I", "EE"), ("Y", "I"), ("I", "Y"), ("K", "CK"), ("C", "K"),
    ("S", "Z"), ("Z", "S"), ("OO", "U"), ("U", "OO"), ("PH", "F"), ("F", "PH"),
    ("V", "W"), ("W", "V"), ("AA", "A"), ("A", "AA"),
]
_SUFFIXES = ["A", "H", "E", "AA", "I", "Y"]
_DOUBLES = "BDGKLMNPRSTZ"


def _variants(word: str, limit: int = 400) -> set[str]:
    out: set[str] = set()
    for old, new in _VARIANT_RULES:
        if old in word:
            out.add(word.replace(old, new, 1))
    for suf in _SUFFIXES:
        out.add(word + suf)
    for i, ch in enumerate(word):
        if ch in _DOUBLES:
            out.add(word[: i + 1] + ch + word[i + 1 :])
    # combine one substitution with one suffix for a second layer of options
    layer2: set[str] = set()
    for v in list(out)[:60]:
        for suf in _SUFFIXES[:3]:
            layer2.add(v + suf)
    out |= layer2
    out.discard(word)
    return set(list(out)[:limit])


def suggest_corrections(
    name: str,
    radical: int | None = None,
    destiny: int | None = None,
    limit: int = 8,
    kind: str = "personal",
) -> list[dict]:
    """Spelling variants of the same name that carry a favourable compound number."""
    norm = normalize_name(name)
    words = norm.split(" ")
    if not words or not norm:
        return []

    base_rest = words[:-1]
    last = words[-1]

    candidates: dict[str, dict] = {}

    def consider(full_words: list[str]) -> None:
        full = " ".join(full_words)
        if full == norm or full in candidates:
            return
        a = analyse_name(full)
        is_business = kind == "business"
        if is_business:
            if not rules.business_favourable(a["compound"]):
                return
            entry = {"description": rules.business_compound(a["compound"]).get("business_text", "")}
        else:
            if not rules.name_favourable(a["compound"]):
                return
            entry = rules.name_chart(a["compound"])
        score = 20
        # bonus when the corrected root befriends the birth numbers
        for birth in (radical, destiny):
            if birth:
                lvl = _compat(a["root"], birth)["level"]
                score += {"friendly": 6, "neutral": 2, "enemy": -12}[lvl]
        score -= abs(len(full) - len(norm))  # prefer minimal edits
        candidates[full] = {
            "name": " ".join(w.capitalize() for w in full_words),
            "compound": a["compound"],
            "total": a["root"],
            "title": (rules.business_master(a["compound"]).get("title") or f"Number {a['compound']}")
                     if is_business else f"Name Number {a['compound']}",
            "rating": "good",
            "rating_color": rules.rating_color("good"),
            "short": _opening(entry.get("description", ""), 90),
            "score": score,
            "change": _describe_change(norm, full),
        }

    # vary the surname (most common correction), then the first name
    for v in _variants(last):
        consider(base_rest + [v])
    if len(words) > 1:
        first = words[0]
        for v in _variants(first):
            consider([v] + words[1:])

    ranked = sorted(candidates.values(), key=lambda c: (-c["score"], c["compound"]))
    for c in ranked:
        c.pop("score", None)
    return ranked[:limit]


def _describe_change(old: str, new: str) -> str:
    if len(new) > len(old):
        return f"Added {len(new) - len(old)} letter(s)"
    if len(new) < len(old):
        return f"Removed {len(old) - len(new)} letter(s)"
    return "Changed spelling"


# ------------------------------------------------------------- full report
def full_name_report(
    name: str,
    dob: date,
    gender: str = "",
    kind: str = "personal",
) -> dict:
    a = analyse_name(name)
    quick = quick_name(name, kind)

    radical = radical_number(dob.day)
    destiny = destiny_number(dob.day, dob.month, dob.year)
    rp_rad = rules.root_profile_client(radical)
    rp_des = rules.root_profile_client(destiny)
    rp_name = rules.root_profile_client(a["root"])

    friendly = sorted(set(rp_rad.get("friendly", [])) & set(rp_des.get("friendly", [])))
    enemy = sorted(set(rp_rad.get("enemy", [])) | set(rp_des.get("enemy", [])))
    neutral = sorted(set(range(1, 10)) - set(friendly) - set(enemy))

    name_vs_radical = _compat(a["root"], radical)
    name_vs_destiny = _compat(a["root"], destiny)

    corrections = suggest_corrections(name, radical, destiny, kind=kind)

    verdict_score = 0
    verdict_score += 45 if quick["rating"] == "good" else 0
    verdict_score += {"friendly": 20, "neutral": 8, "enemy": 0}[name_vs_radical["level"]]
    verdict_score += {"friendly": 20, "neutral": 8, "enemy": 0}[name_vs_destiny["level"]]
    verdict_score = min(100, int(verdict_score * 100 / 100))

    return {
        **quick,
        "dob": dob.isoformat(),
        "gender": gender,
        "radical": {
            "number": radical, "planet": rp_rad.get("planet"),
            "element": rp_rad.get("element"),
            "title": rp_rad.get("title"), "description": rp_rad.get("description"),
            "colors": rp_rad.get("colors", []),
        },
        "destiny": {
            "number": destiny, "planet": rp_des.get("planet"),
            "element": rp_des.get("element"),
            "title": rp_des.get("title"), "description": rp_des.get("description"),
        },
        "name_number": {
            "number": a["root"], "compound": a["compound"],
            "planet": rp_name.get("planet"), "title": rp_name.get("title"),
        },
        "soul_urge": {"number": a["soul_urge"], "planet": rules.root_profile_client(a["soul_urge"]).get("planet"),
                      "note": "What you truly want, drawn from the vowels of your name."},
        "personality": {"number": a["personality"], "planet": rules.root_profile_client(a["personality"]).get("planet"),
                        "note": "How the world reads you, drawn from the consonants of your name."},
        "friendly_numbers": friendly,
        "neutral_numbers": neutral,
        "enemy_numbers": enemy,
        "lucky_letters": _luckiest_letters(friendly),
        "avoid_letters": _luckiest_letters(enemy),
        "word_details": [
            {
                "word": w["word"].capitalize(),
                "compound": w["compound"],
                "root": w["root"],
                "chain": w["chain"],
                "letters": w["letters"],
                "meaning": rules.name_root_short(w["root"]),
            }
            for w in a["words"]
        ],
        "compatibility": {
            "name_vs_radical": name_vs_radical,
            "name_vs_destiny": name_vs_destiny,
        },
        "alignment_score": verdict_score,
        "similar_names": corrections,
        "case_study": _case_study(a["compound"], a["root"], radical, destiny),
        "remedies": _remedies(radical, destiny, quick["rating"]),
    }


def _case_study(compound: int, name_root: int, radical: int, destiny: int) -> dict:
    rp = rules.root_profile_client(name_root)
    lines = [
        f"Your name carries compound number {compound} "
        f"which reduces to {name_root}, ruled by {rp.get('planet')}.",
        f"Your radical number is {radical} and your destiny number is {destiny}.",
    ]
    c1 = _compat(name_root, radical)
    c2 = _compat(name_root, destiny)
    lines.append(c1["note"])
    lines.append(c2["note"])
    if c1["level"] == "enemy" or c2["level"] == "enemy":
        lines.append(
            "The name number conflicts with your birth numbers, so a spelling correction "
            "is worth considering."
        )
    else:
        lines.append("The name number does not conflict with either of your birth numbers.")
    return {"summary": " ".join(lines), "points": lines}


def _remedies(radical: int, destiny: int, rating: str) -> list[str]:
    rp = rules.root_profile_client(radical)
    out = [
        f"Radical number {radical} is ruled by {rp.get('planet')} ({rp.get('element')}).",
        f"Favourable colours for you: {', '.join(rp.get('colors', [])) or '—'}.",
        f"Friendly numbers: {', '.join(map(str, rp.get('friendly', []))) or '—'}. "
        f"Numbers to avoid: {', '.join(map(str, rp.get('enemy', []))) or '—'}.",
    ]
    if rating == "bad":
        out.insert(0, "Choose one of the corrected spellings above.")
    return out


def _opening(text: str, limit: int) -> str:
    """The first whole sentences of `text` within `limit`; never half a word."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    stop = text.rfind(". ", 0, limit)
    return text[: stop + 1] if stop > 0 else text[:limit].rsplit(" ", 1)[0].rstrip(",;:") + "…"


def _either(numbers: list[int]) -> str:
    words = [str(n) for n in numbers]
    return " or ".join(filter(None, [", ".join(words[:-1]), words[-1] if words else ""]))


# --------------------------------------------------------------- new born
def newborn_report(dob: date, birth_time: str = "", place: str = "", gender: str = "") -> dict:
    radical = radical_number(dob.day)
    destiny = destiny_number(dob.day, dob.month, dob.year)
    rp_rad = rules.root_profile_client(radical)
    rp_des = rules.root_profile_client(destiny)

    friendly = sorted(set(rp_rad.get("friendly", [])) & set(rp_des.get("friendly", [])))
    if not friendly:
        friendly = rp_rad.get("friendly", [])
    enemy = sorted(set(rp_rad.get("enemy", [])) | set(rp_des.get("enemy", [])))

    good_compounds = [
        {
            "compound": c,
            "title": f"Name Number {c}",
            "rating": "good",
            "short": _opening(rules.name_chart(c).get("description", ""), 90),
        }
        for c in range(10, 101)
        if rules.name_favourable(c) and reduce_to_root(c) in friendly
    ][:10]

    return {
        "dob": dob.isoformat(),
        "time": birth_time,
        "place": place,
        "gender": gender,
        "radical": {"number": radical, "planet": rp_rad.get("planet"),
                    "element": rp_rad.get("element"), "description": rp_rad.get("description")},
        "destiny": {"number": destiny, "planet": rp_des.get("planet"),
                    "element": rp_des.get("element"), "description": rp_des.get("description")},
        "chain": reduction_chain(int(f"{dob.day:02d}{dob.month:02d}{dob.year}")),
        "favourable_numbers": friendly,
        "avoid_numbers": enemy,
        "start_letters": _luckiest_letters(friendly),
        "avoid_letters": _luckiest_letters(enemy),
        "target_compounds": good_compounds,
        "guidance": (
            f"Look for a name that totals {_either(friendly)}, beginning with one of the letters below."
            + (f" Avoid names that total {_either(enemy)}." if enemy else "")
        ),
        "colors": rp_rad.get("colors", []),
    }
