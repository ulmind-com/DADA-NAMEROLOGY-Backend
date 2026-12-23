"""One-time codes over WhatsApp, through the apitxt.com gateway.

The gateway posts a pre-approved WhatsApp template whose only parameter is the code.

An account that signs up with a number has no email, but every account is keyed on one.
It is given an internal address on the reserved `.invalid` domain: nobody can own that
domain or receive mail there, and `EmailStr` refuses it, so it can never be typed in.
It is never shown to anyone.
"""

from __future__ import annotations

import logging
import re

import httpx

from app.core.config import settings

log = logging.getLogger("dada.whatsapp")

IDENTITY_DOMAIN = "@whatsapp.invalid"


class WhatsAppError(RuntimeError):
    """The code was not delivered. The message is safe to show to the user."""


def enabled() -> bool:
    return bool(settings.APITXT_AUTHKEY and settings.APITXT_PROJECT_REF_ID)


def normalise(raw: str) -> str | None:
    """`+91 95311 99355`, `09531199355` and `9531199355` all become `919531199355`."""
    digits = re.sub(r"\D", "", raw or "")
    if digits.startswith("00"):
        digits = digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10:
        digits = "91" + digits
    if digits.startswith("91") and not re.fullmatch(r"91[6-9]\d{9}", digits):
        return None
    return digits if 11 <= len(digits) <= 15 else None


def display(number: str) -> str:
    """How the number is stored in a profile: plain ten digits for India."""
    return number[2:] if len(number) == 12 and number.startswith("91") else f"+{number}"


def identity(number: str) -> str:
    return f"{number}{IDENTITY_DOMAIN}"


def is_identity(email: str | None) -> bool:
    return bool(email) and email.endswith(IDENTITY_DOMAIN)


def number_of(email: str) -> str:
    return email.removesuffix(IDENTITY_DOMAIN)


def public_email(email: str | None) -> str:
    """The email to show: blank for an account that only has a number."""
    return "" if not email or is_identity(email) else email


def send_code(number: str, code: str) -> None:
    if not enabled():
        raise WhatsAppError("WhatsApp sign-in is not available right now. Please use your email.")
    try:
        res = httpx.post(
            settings.APITXT_URL,
            json={
                "authkey": settings.APITXT_AUTHKEY,
                "template_name": settings.APITXT_TEMPLATE,
                "project_ref_id": settings.APITXT_PROJECT_REF_ID,
                "mobiles": number,
                "body_params": [code],
            },
            timeout=20.0,
        )
    except httpx.HTTPError as exc:
        log.warning("WhatsApp gateway unreachable: %s", type(exc).__name__)
        raise WhatsAppError("Could not reach WhatsApp just now. Please try again.") from exc

    # It answers 200 even when nothing went out, so the counts in the body decide.
    try:
        body = res.json()
        ok = int(body.get("sent") or 0) >= 1 and int(body.get("failed") or 0) == 0
    except (ValueError, TypeError, AttributeError):
        ok = False
    if res.status_code >= 400 or not ok:
        log.warning("WhatsApp code to ...%s failed: HTTP %s", number[-4:], res.status_code)
        raise WhatsAppError(
            "WhatsApp could not deliver the code. Check that this number is on WhatsApp, "
            "or use your email."
        )
