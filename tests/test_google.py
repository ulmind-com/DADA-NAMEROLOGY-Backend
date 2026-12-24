"""Google sign-in, with Google's own check faked."""

import pytest

from app.core.config import settings

URL = "/api/v1/auth/google"


@pytest.fixture
def google(monkeypatch):
    from google.oauth2 import id_token

    monkeypatch.setattr(settings, "GOOGLE_CLIENT_IDS_RAW", "ours.apps.googleusercontent.com")
    claims = {"aud": "ours.apps.googleusercontent.com", "iss": "https://accounts.google.com",
              "sub": "g-1", "email": "Googler@Example.com", "email_verified": True, "name": "Asha Roy"}

    def verify(token, _request, audience):
        if token != "good" or audience != claims["aud"]:
            raise ValueError("wrong audience")
        return claims

    monkeypatch.setattr(id_token, "verify_oauth2_token", verify)
    return claims


def test_first_sign_in_makes_an_account_and_the_next_one_opens_it(client, google):
    first = client.post(URL, json={"id_token": "good"})
    assert first.status_code == 200 and first.json()["user"]["email"] == "googler@example.com"
    again = client.post(URL, json={"id_token": "good"})
    assert again.json()["user"]["id"] == first.json()["user"]["id"]
    assert client.get("/api/v1/config").json()["google_client_id"] == "ours.apps.googleusercontent.com"


def test_a_token_made_for_another_app_is_refused(client, google):
    google["aud"] = "theirs.apps.googleusercontent.com"
    assert client.post(URL, json={"id_token": "good"}).status_code == 401


def test_an_unverified_google_email_opens_nothing(client, google):
    google.update(sub="g-2", email_verified=False)
    assert client.post(URL, json={"id_token": "good"}).status_code == 400


def test_google_is_off_until_a_client_id_is_set(client, google, monkeypatch):
    monkeypatch.setattr(settings, "GOOGLE_CLIENT_IDS_RAW", "")
    monkeypatch.setattr(settings, "GOOGLE_WEB_CLIENT_ID", "")
    assert client.post(URL, json={"id_token": "good"}).status_code == 503
    assert client.get("/api/v1/config").json()["google_client_id"] is None
