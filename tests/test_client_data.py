import re
from datetime import date
from pathlib import Path

import app.numerology as numerology
from app.numerology.name import newborn_report

DATA = Path(numerology.__file__).parent / "data"


def test_no_page_footer_in_the_readings():
    """The client's PDF prints an email and a code on every page; neither belongs in a reading."""
    footer = re.compile(r"\S+@\S+\.\w+|\b[0-9a-f]{20,}\b|gurukul", re.I)
    for file in DATA.glob("*.json"):
        assert not footer.search(file.read_text()), file.name


def test_newborn_text_reads_as_sentences():
    for day in range(1, 32):
        r = newborn_report(date(1995, 1, day))
        assert "[" not in r["guidance"], r["guidance"]
        assert all(re.search(r"[.!?…]$|^[^.]+$", c["short"]) for c in r["target_compounds"]), r["target_compounds"]
