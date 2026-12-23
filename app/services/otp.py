from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status

from app.core.config import settings
from app.core.security import generate_otp, hash_otp, verify_otp
from app.db.mongo import DB, DESC
from app.models import OtpCode, OtpPurpose
from app.services import whatsapp
from app.services.email import send_otp_email

log = logging.getLogger("dada.otp")

# WhatsApp codes allowed per hour. Indian mobile networks share addresses between
# many people, so the per-address limit is generous.
WHATSAPP_PER_NUMBER = 5
WHATSAPP_PER_IP = 30


def _now() -> datetime:
    return datetime.now(UTC)


def _latest(db: DB, email: str, purpose: OtpPurpose) -> OtpCode | None:
    rows = db.otps.find(
        {"email": email, "purpose": purpose, "consumed_at": None},
        sort=[("created_at", DESC)],
        limit=1,
    )
    return rows[0] if rows else None


def _limit_whatsapp(db: DB, address: str, ip: str | None) -> None:
    """Every WhatsApp code costs money, so one number or one caller cannot keep asking."""
    since = _now() - timedelta(hours=1)
    recent = {"created_at": {"$gte": since}}
    too_many = db.otps.count({"email": address, **recent}) >= WHATSAPP_PER_NUMBER or (
        ip and db.otps.count({"ip": ip, **recent}) >= WHATSAPP_PER_IP
    )
    if too_many:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many codes were requested. Please try again in an hour, or use your email.",
        )


def issue_otp(
    db: DB, email: str, purpose: OtpPurpose, name: str = "", ip: str | None = None
) -> dict:
    """Send a code to an email, or to WhatsApp when given a number's internal address."""
    email = email.lower().strip()
    by_whatsapp = whatsapp.is_identity(email)

    latest = _latest(db, email, purpose)
    if latest:
        age = (_now() - latest.created_at).total_seconds()
        if age < settings.OTP_RESEND_SECONDS:
            raise HTTPException(
                status.HTTP_429_TOO_MANY_REQUESTS,
                detail=f"Please wait {int(settings.OTP_RESEND_SECONDS - age)}s before requesting a new code.",
            )
        db.otps.update(latest.id, {"consumed_at": _now()})
    if by_whatsapp:
        _limit_whatsapp(db, email, ip)

    code = generate_otp()
    row_id = db.otps.insert(
        OtpCode(
            email=email,
            code_hash=hash_otp(code),
            purpose=purpose,
            ip=ip,
            expires_at=_now() + timedelta(minutes=settings.OTP_TTL_MINUTES),
        )
    ).id

    if by_whatsapp:
        try:
            whatsapp.send_code(whatsapp.number_of(email), code)
            delivered = True
        except whatsapp.WhatsAppError as exc:
            delivered = False
            if not settings.OTP_DEV_ECHO:
                db.otps.update(row_id, {"consumed_at": _now()})
                raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None
    else:
        delivered = send_otp_email(email, code, purpose.value, name)

    if not delivered and not settings.OTP_DEV_ECHO:
        # Nothing was emailed and the code is not echoed back, so the user would be
        # sent to a verification screen they could never pass. Fail loudly instead.
        db.otps.update(row_id, {"consumed_at": _now()})
        log.error(
            "OTP for %s could not be delivered and OTP_DEV_ECHO is off — "
            "configure SMTP_HOST or signup cannot complete.",
            email,
        )
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "We could not send the verification email right now. Please try again shortly.",
        )

    out = {
        "email": whatsapp.public_email(email),
        "expires_in": settings.OTP_TTL_MINUTES * 60,
        "resend_in": settings.OTP_RESEND_SECONDS,
        "delivered": delivered,
    }
    if settings.OTP_DEV_ECHO and not delivered:
        # dev convenience only - never enabled in production
        out["dev_otp"] = code
    return out


def check_otp(db: DB, email: str, code: str, purpose: OtpPurpose) -> None:
    email = email.lower().strip()
    row = _latest(db, email, purpose)

    if not row:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "No active code. Please request a new one.")
    if row.expires_at < _now():
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "This code has expired. Request a new one.")
    if row.attempts >= settings.OTP_MAX_ATTEMPTS:
        db.otps.update(row.id, {"consumed_at": _now()})
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS, "Too many wrong attempts. Request a new code."
        )

    if not verify_otp(code.strip(), row.code_hash):
        db.otps.increment(row.id, "attempts")
        left = settings.OTP_MAX_ATTEMPTS - (row.attempts + 1)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Incorrect code. {left} attempt(s) left.")

    db.otps.update(row.id, {"consumed_at": _now()})
