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
from app.services import places

router = APIRouter(prefix="/panchang", tags=["panchang"])


@router.get("/cities", summary="Cities the panchang can be calculated for")
def list_cities():
    return {"items": [{k: c[k] for k in ("id", "name", "state")} for c in svc.cities()]}


def _place(city: str, user: User | None = None, db: DB | None = None) -> dict:
    if not settings.NAVAMSHA_API_KEY:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Panchang is not available yet.")
    place = svc.find_city(city)
    if not place:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We do not have that city yet.")
    if user and not places.allow_place(db, user.id, city):
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "That is a lot of places for one day. Please try a new one tomorrow.",
        )
    return place


@router.get("/places", summary="Suggest places in India by name or 6-digit pincode")
def find_places(
    q: str = Query(min_length=2, max_length=60),
    state: str = Query("", max_length=60, description="Places here are listed first"),
    _: User = Depends(current_user),
):
    return {"items": places.search(q, state)}


class PickIn(BaseModel):
    pin: str = Field(pattern=r"^[1-9]\d{5}$")
    name: str = Field(max_length=80)


@router.post("/places", summary="Turn a suggestion into a place the panchang can be read for")
def pick_place(body: PickIn, _: User = Depends(current_user), db: DB = Depends(get_db)):
    try:
        found = places.resolve(db, body.pin, body.name)
    except places.PlacesUnavailable:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Could not look up this place right now. Try again, or pick a city from the list.",
        ) from None
    if not found:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "Could not place this on the map. Try a town nearby."
        )
    return found


class SpotIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lng: float = Field(ge=-180, le=180)


@router.post("/locate", summary="The town at a phone's location")
def locate(body: SpotIn, _: User = Depends(current_user), db: DB = Depends(get_db)):
    try:
        found = places.locate(db, body.lat, body.lng)
    except places.PlacesUnavailable:
        # The timings only need the point, so a missing name is no reason to fail.
        found = places.unnamed(body.lat, body.lng)
    if not found:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "You seem to be outside India. Please choose a city."
        )
    return found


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
    user: User = Depends(current_user),
    db: DB = Depends(get_db),
):
    place = _place(city, user, db)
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
    user: User = Depends(current_user),
    db: DB = Depends(get_db),
):
    place = _place(city, user, db)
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
    place: str | None = Field(None, max_length=80, description="What the user calls it")


class StarIn(BaseModel):
    rashi: Literal[svc.RASHIS] | None = None
    nakshatra: Literal[svc.NAKSHATRAS] | None = None


@router.post("/my-star", response_model=UserOut, summary="Work out my birth star and moon sign")
def my_star(body: BirthIn, user: User = Depends(current_user), db: DB = Depends(get_db)):
    place = _place(body.city, user, db)
    if not date(1900, 1, 1) <= body.dob <= svc.today_ist():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Please check the date of birth.")
    with _provider():
        star = svc.birth_star(db, datetime.combine(body.dob, body.time, svc.IST), place)
    changes = {"birth_star": star}
    # Fill in the profile, but never overwrite what is already there.
    for key, value in (("dob", body.dob), ("birth_time", f"{body.time:%H:%M}"),
                       ("birth_place", body.place or place["name"])):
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
