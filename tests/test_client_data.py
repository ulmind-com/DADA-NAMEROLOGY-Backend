import re
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

import app.numerology as numerology
from app.numerology.name import newborn_report
from app.numerology.vehicle import VEHICLE_TYPES
from app.schemas.numerology import VehicleIn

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


def test_every_vehicle_the_app_draws_is_accepted():
    for kind in VEHICLE_TYPES:
        assert VehicleIn(registration="WB06AB1234", vehicle_type=kind).vehicle_type == kind
    with pytest.raises(ValidationError):
        VehicleIn(registration="WB06AB1234", vehicle_type="spaceship")
