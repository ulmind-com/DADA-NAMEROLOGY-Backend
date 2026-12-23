"""WhatsApp sign-up, sign-in and reset. The gateway is never called."""

import httpx
import pytest

from app.core.config import settings
from app.db.mongo import get_client
from app.services import otp, whatsapp

A = "/api/v1/auth"
PW = "Secret12345"


def start(client, number, path="signup"):
    return client.post(f"{A}/whatsapp/{path}/start", json={"phone": number})


def signup(client, number, **extra):
    code = start(client, number).json()["dev_otp"]
    token = client.post(
        f"{A}/whatsapp/signup/verify", json={"phone": number, "code": code}
    ).json()["signup_token"]
    return client.post(
        f"{A}/signup/complete",
        json={"signup_token": token, "full_name": "Wa User", "password": PW, **extra},
    )


@pytest.mark.parametrize("raw", ["9531100001", "+91 95311 00001", "09531100001", "00919531100001"])
def test_every_way_of_writing_a_number_is_one_number(raw):
    assert whatsapp.normalise(raw) == "919531100001"


@pytest.mark.parametrize("raw", ["", "12345", "1234567890", "91123"])
def test_impossible_numbers_are_refused(raw):
    assert whatsapp.normalise(raw) is None


def test_signup_login_and_reset(client):
    done = signup(client, "95311 00002")
    assert done.status_code == 200
    user = done.json()["user"]
    assert (user["email"], user["phone"], user["whatsapp"]) == ("", "9531100002", "919531100002")
    assert user["is_email_verified"] is False
    assert start(client, "9531100002").status_code == 409

    body = {"phone": "+919531100002", "password": PW}
    assert client.post(f"{A}/whatsapp/login", json=body).status_code == 200
    assert client.post(f"{A}/whatsapp/login", json={**body, "password": "no"}).status_code == 401

    code = start(client, "9531100002", "forgot").json()["dev_otp"]
    token = client.post(
        f"{A}/whatsapp/forgot/verify", json={"phone": "9531100002", "code": code}
    ).json()["signup_token"]
    reset = client.post(f"{A}/forgot/reset", json={"reset_token": token, "password": "Newer12345"})
    assert reset.status_code == 200
    assert client.post(f"{A}/whatsapp/login", json=body).status_code == 401
    assert client.post(
        f"{A}/whatsapp/login", json={**body, "password": "Newer12345"}
    ).status_code == 200


def _code_login(client, number):
    code = client.post(f"{A}/whatsapp/start", json={"phone": number}).json()["dev_otp"]
    return client.post(f"{A}/whatsapp/verify", json={"phone": number, "code": code})


def test_code_alone_signs_in_a_known_number(client):
    signup(client, "9531100020")
    got = _code_login(client, "+91 95311 00020").json()
    assert got["session"]["user"]["whatsapp"] == "919531100020" and got["signup_token"] is None
    me = client.get(
        f"{A}/me", headers={"Authorization": f"Bearer {got['session']['access_token']}"}
    )
    assert me.status_code == 200


def test_code_for_a_new_number_leads_to_signup(client):
    got = _code_login(client, "9531100021").json()
    assert got["session"] is None and got["email_account"] is False
    done = client.post(f"{A}/signup/complete", json={
        "signup_token": got["signup_token"], "full_name": "New Wa", "password": PW,
    })
    assert done.status_code == 200
    assert _code_login(client, "9531100021").json()["session"]


def test_code_login_refuses_wrong_codes_and_disabled_accounts(client):
    signup(client, "9531100022")
    client.post(f"{A}/whatsapp/start", json={"phone": "9531100022"})
    bad = client.post(f"{A}/whatsapp/verify", json={"phone": "9531100022", "code": "0000"})
    assert bad.status_code == 400
    signup(client, "9531100023")
    users = get_client()[settings.MONGODB_DB].users
    users.update_one({"whatsapp": "919531100023"}, {"$set": {"is_active": False}})
    assert _code_login(client, "9531100023").status_code == 403


def test_code_login_never_opens_an_account_that_only_typed_the_number(client, user_headers):
    got = _code_login(client, "9531199355").json()
    assert got["session"] is None and got["email_account"] is True


def test_reset_does_not_reveal_unknown_numbers(client):
    res = start(client, "9531100099", "forgot")
    assert res.status_code == 200 and res.json()["dev_otp"] is None


def test_a_typed_phone_is_not_proof_of_owning_it(client, user_headers):
    """`user_headers` signed up by email and only typed 9531199355."""
    res = client.post(
        f"{A}/whatsapp/login", json={"phone": "9531199355", "password": "Testing12345"}
    )
    assert res.status_code == 401


def test_email_added_at_signup_must_be_verified(client):
    bad = signup(client, "9531100003", email_token="nonsense")
    assert bad.status_code == 400
    email = "wa3@example.com"
    code = client.post(f"{A}/signup/start", json={"email": email}).json()["dev_otp"]
    proof = client.post(f"{A}/signup/verify", json={"email": email, "code": code}).json()
    done = signup(client, "9531100004", email_token=proof["signup_token"])
    assert done.json()["user"]["email"] == email
    assert client.post(f"{A}/login", json={"email": email, "password": PW}).status_code == 200


def test_email_signup_still_needs_a_phone(client):
    email = "nophone@example.com"
    code = client.post(f"{A}/signup/start", json={"email": email}).json()["dev_otp"]
    proof = client.post(f"{A}/signup/verify", json={"email": email, "code": code}).json()
    res = client.post(
        f"{A}/signup/complete",
        json={"signup_token": proof["signup_token"], "full_name": "No Phone", "password": PW},
    )
    assert res.status_code == 422


def test_link_contacts_from_the_profile(client):
    head = {"Authorization": f"Bearer {signup(client, '9531100005').json()['access_token']}"}
    email = {"email": "wa5@example.com"}
    code = client.post(f"{A}/me/email/start", json=email, headers=head).json()["dev_otp"]
    me = client.post(f"{A}/me/email/verify", json={**email, "code": code}, headers=head).json()
    assert me["email"] == email["email"] and me["is_email_verified"] is True
    # an email that is already there cannot be swapped
    assert client.post(
        f"{A}/me/email/start", json={"email": "other@example.com"}, headers=head
    ).status_code == 409

    taken = client.post(f"{A}/me/whatsapp/start", json={"phone": "9531100002"}, headers=head)
    assert taken.status_code == 409
    new = {"phone": "9531100006"}
    code = client.post(f"{A}/me/whatsapp/start", json=new, headers=head).json()["dev_otp"]
    me = client.post(f"{A}/me/whatsapp/verify", json={**new, "code": code}, headers=head).json()
    assert me["whatsapp"] == "919531100006"


def test_internal_address_cannot_be_typed_in(client):
    res = client.post(
        f"{A}/forgot/start", json={"email": whatsapp.identity("919531100002")}
    )
    assert res.status_code == 422


def test_codes_per_number_are_limited(client, monkeypatch):
    monkeypatch.setattr(settings, "OTP_RESEND_SECONDS", 0)
    codes = [start(client, "9531100007").status_code for _ in range(otp.WHATSAPP_PER_NUMBER + 1)]
    assert codes == [200] * otp.WHATSAPP_PER_NUMBER + [429]


@pytest.mark.parametrize(
    ("status", "body", "ok"),
    [(200, {"sent": 1, "failed": 0}, True), (200, {"sent": 0, "failed": 1}, False),
     (200, {}, False), (500, {"sent": 1}, False)],
)
def test_gateway_counts_decide_delivery(monkeypatch, status, body, ok):
    monkeypatch.setattr(settings, "APITXT_AUTHKEY", "k")
    monkeypatch.setattr(settings, "APITXT_PROJECT_REF_ID", "p")
    sent = {}

    def post(url, json, timeout):
        sent.update(json)
        return httpx.Response(status, json=body)

    monkeypatch.setattr(whatsapp.httpx, "post", post)
    if ok:
        whatsapp.send_code("919531100001", "123456")
        assert sent["mobiles"] == "919531100001" and sent["body_params"] == ["123456"]
    else:
        with pytest.raises(whatsapp.WhatsAppError):
            whatsapp.send_code("919531100001", "123456")


def test_failed_delivery_is_reported_not_hidden(client, monkeypatch):
    monkeypatch.setattr(settings, "OTP_DEV_ECHO", False)
    assert start(client, "9531100008").status_code == 502


def test_admin_never_sees_the_internal_address(client, admin_headers):
    rows = client.get("/api/v1/admin/users?q=9531100002", headers=admin_headers).json()["items"]
    assert rows and rows[0]["email"] == "" and rows[0]["provider"] == "whatsapp"
