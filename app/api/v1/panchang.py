from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, timedelta
from datetime import time as clock_time
from typing import Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field

from app.api.deps import current_user
from app.core.config import settings
from app.db.mongo import DB, get_db
from app.models import User
from app.schemas.auth import UserOut
from app.services import panchang as svc

router = APIRouter(prefix="/panchang", tags=["panchang"])


@router.get("/cities", summary="Cities the panchang can be calculated for")
def list_cities():
    return {"items": [{k: c[k] for k in ("id", "name", "state")} for c in svc.cities()]}


def _place(city: str) -> dict:
    if not settings.NAVAMSHA_API_KEY:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Panchang is not available yet.")
    place = svc.find_city(city)
    if not place:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We do not have that city yet.")
    return place


def _in_range(on: date) -> None:
    today = svc.today_ist()
    if not today - timedelta(days=svc.DAYS_BACK) <= on <= today + timedelta(days=svc.DAYS_AHEAD):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Choose a date within the next {svc.DAYS_AHEAD} days.",
        )


@contextmanager
def _provider():
    try:
        yield
    except svc.PanchangUnavailable:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Panchang could not be loaded right now. Please try again in a moment.",
        ) from None


@router.get("/day", summary="Panchang, choghadiya, hora and muhurat windows for one day")
def day(
    background: BackgroundTasks,
    city: str = Query("kolkata", max_length=40),
    on: date | None = Query(None, alias="date", description="Omit for the panchang day running now"),
    _: User = Depends(current_user),
    db: DB = Depends(get_db),
):
    place = _place(city)
    if on:
        _in_range(on)
    with _provider():
        if on:
            return svc.day_panchang(db, place, on)
        result = svc.current_panchang(db, place)
    background.add_task(svc.warm_date, db, svc.today_ist() + timedelta(days=1))
    return result


@router.get("/stars", summary="Where the moon is, and Chandra and Tara Bala for every birth star")
def stars(
    on: date = Query(alias="date"),
    _: User = Depends(current_user),
    db: DB = Depends(get_db),
):
    _place("kolkata")
    _in_range(on)
    with _provider():
        return svc.day_stars(db, on)


@router.get("/calendar", summary="A month of tithis with Ekadashi, Purnima and Amavasya marked")
def calendar(
    month: str = Query(pattern=r"^20\d\d-(0[1-9]|1[0-2])$"),
    city: str = Query("kolkata", max_length=40),
    _: User = Depends(current_user),
    db: DB = Depends(get_db),
):
    place = _place(city)
    first = date.fromisoformat(f"{month}-01")
    now = svc.today_ist().replace(day=1)
    away = (first.year - now.year) * 12 + first.month - now.month
    if not -1 <= away <= 12:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose a month within the next year.")
    with _provider():
        return svc.month_calendar(db, place, first)


class BirthIn(BaseModel):
    dob: date
    time: clock_time
    city: str = Field(max_length=40)


class StarIn(BaseModel):
    rashi: Literal[svc.RASHIS] | None = None
    nakshatra: Literal[svc.NAKSHATRAS] | None = None


@router.post("/my-star", response_model=UserOut, summary="Work out my birth star and moon sign")
def my_star(body: BirthIn, user: User = Depends(current_user), db: DB = Depends(get_db)):
    place = _place(body.city)
    if not date(1900, 1, 1) <= body.dob <= svc.today_ist():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Please check the date of birth.")
    with _provider():
        star = svc.birth_star(db, datetime.combine(body.dob, body.time, svc.IST), place)
    changes = {"birth_star": star}
    # Fill in the profile, but never overwrite what is already there.
    for key, value in (("dob", body.dob), ("birth_time", f"{body.time:%H:%M}"),
                       ("birth_place", place["name"])):
        if not getattr(user, key):
            changes[key] = value
    db.users.update(user.id, changes)
    return UserOut.model_validate(db.users.get(user.id))


@router.put("/my-star", response_model=UserOut, summary="Set my moon sign or nakshatra by hand")
def pick_star(body: StarIn, user: User = Depends(current_user), db: DB = Depends(get_db)):
    if not (body.rashi or body.nakshatra):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Choose a moon sign or a nakshatra.")
    star = svc.picked_star(user.birth_star, body.rashi, body.nakshatra)
    db.users.update(user.id, {"birth_star": star})
    return UserOut.model_validate(db.users.get(user.id))
