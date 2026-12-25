from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.numerology.chaldean import normalize_name
from app.numerology.vehicle import VEHICLE_TYPES


class NameQuickIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    kind: Literal["personal", "business"] = "personal"


class NameFullIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    dob: date
    gender: str | None = ""
    kind: Literal["personal", "business"] = "personal"
    accept_terms: bool = True


class NewBornIn(BaseModel):
    dob: date
    time: str | None = ""
    place: str | None = ""
    gender: str | None = ""


class VedicIn(BaseModel):
    dob: date
    name: str = Field(min_length=1, max_length=80)

    @field_validator("dob")
    @classmethod
    def _born(cls, v: date) -> date:
        if not 1900 <= v.year or v > date.today() + timedelta(days=1):
            raise ValueError("Please enter a valid date of birth.")
        return v

    @field_validator("name")
    @classmethod
    def _letters(cls, v: str) -> str:
        if not normalize_name(v):
            raise ValueError("Please enter the name in English letters.")
        return v.strip()


class MobileIn(BaseModel):
    number: str = Field(min_length=6, max_length=24)
    name: str | None = ""
    dob: date | None = None


class MobileCompareIn(BaseModel):
    current: str = Field(min_length=6, max_length=24)
    candidate: str = Field(min_length=6, max_length=24)
    dob: date | None = None
    name: str | None = ""


class VehicleIn(BaseModel):
    registration: str = Field(min_length=2, max_length=24)
    dob: date | None = None
    vehicle_type: str = "car"
    owner_name: str | None = ""


    @field_validator("vehicle_type")
    @classmethod
    def _known_vehicle(cls, v: str) -> str:
        if v not in VEHICLE_TYPES:
            raise ValueError(f"vehicle_type should be one of: {', '.join(VEHICLE_TYPES)}")
        return v


class PlateSuggestIn(BaseModel):
    dob: date
    length: int = Field(default=4, ge=2, le=4)


class AnalysisOut(BaseModel):
    report_id: str | None = None
    saved: bool = False
    tier: str = "free"
    result: dict[str, Any]


class ReportOut(BaseModel):
    id: str
    type: str
    tier: str
    title: str
    subtitle: str
    score: float | None
    payload: dict[str, Any]
    result: dict[str, Any]
    created_at: Any

    model_config = ConfigDict(from_attributes=True)
