from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, status

from app.api.deps import current_user
from app.core.config import settings
from app.db.mongo import DB, get_db
from app.models import User
from app.services import panchang as svc

router = APIRouter(prefix="/panchang", tags=["panchang"])


@router.get("/cities", summary="Cities the panchang can be calculated for")
def list_cities():
    return {"items": [{k: c[k] for k in ("id", "name", "state")} for c in svc.cities()]}


@router.get("/day", summary="Panchang, choghadiya, hora and muhurat windows for one day")
def day(
    background: BackgroundTasks,
    city: str = Query("kolkata", max_length=40),
    on: date | None = Query(None, alias="date", description="Omit for the panchang day running now"),
    _: User = Depends(current_user),
    db: DB = Depends(get_db),
):
    if not settings.NAVAMSHA_API_KEY:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Panchang is not available yet.")
    place = svc.find_city(city)
    if not place:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "We do not have that city yet.")
    today = svc.today_ist()
    if on and not (
        today - timedelta(days=svc.DAYS_BACK) <= on <= today + timedelta(days=svc.DAYS_AHEAD)
    ):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            f"Choose a date within the next {svc.DAYS_AHEAD} days.",
        )
    try:
        if on:
            return svc.day_panchang(db, place, on)
        result = svc.current_panchang(db, place)
    except svc.PanchangUnavailable:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Panchang could not be loaded right now. Please try again in a moment.",
        ) from None
    background.add_task(svc.warm_date, db, today + timedelta(days=1))
    return result
