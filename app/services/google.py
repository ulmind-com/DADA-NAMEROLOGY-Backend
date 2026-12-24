from __future__ import annotations

import logging

from fastapi import HTTPException, status

from app.core.config import settings

log = logging.getLogger("dada.google")


def verify_google_id_token(token: str) -> dict:
    """Validate a Google ID token and return the normalised profile."""
    # Without our own client id to compare with, a token made for any other app would pass.
    if not settings.GOOGLE_CLIENT_IDS:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Google sign-in is not available yet.")

    try:
        from google.auth.transport import requests as g_requests
        from google.oauth2 import id_token as g_id_token
    except ImportError:  # pragma: no cover
        raise HTTPException(status.HTTP_500_INTERNAL_SERVER_ERROR, "google-auth is not installed") from None

    request = g_requests.Request()
    info = None
    last_error: Exception | None = None

    for aud in settings.GOOGLE_CLIENT_IDS:
        try:
            info = g_id_token.verify_oauth2_token(token, request, aud)
            break
        except Exception as exc:
            last_error = exc

    if not info:
        log.warning("Google token rejected: %s", last_error)
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Google sign-in could not be verified.")

    if info.get("iss") not in ("accounts.google.com", "https://accounts.google.com"):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token issuer.")
    if not info.get("email"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Google account has no email address.")
    # An unverified address could belong to someone else, whose account it would open.
    if not info.get("email_verified"):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Please verify your email with Google first.")

    return {
        "google_id": info["sub"],
        "email": info["email"].lower(),
        "email_verified": bool(info.get("email_verified")),
        "name": info.get("name") or "",
        "picture": info.get("picture"),
    }
