from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.services import whatsapp


class EmailIn(BaseModel):
    email: EmailStr


class WhatsAppIn(BaseModel):
    """Any way of writing the number; it is stored as country code + digits."""

    phone: str = Field(max_length=24)

    @field_validator("phone")
    @classmethod
    def number(cls, v: str) -> str:
        number = whatsapp.normalise(v)
        if not number:
            raise ValueError("Enter a valid WhatsApp number.")
        return number


class WhatsAppVerifyIn(WhatsAppIn):
    code: str = Field(min_length=4, max_length=8)


class WhatsAppLoginIn(WhatsAppIn):
    password: str


class OtpStartOut(BaseModel):
    email: str = ""
    expires_in: int
    resend_in: int
    delivered: bool
    dev_otp: str | None = None
    message: str = "Verification code sent."


class OtpVerifyIn(BaseModel):
    email: EmailStr
    code: str = Field(min_length=4, max_length=8)


class SignupTokenOut(BaseModel):
    signup_token: str
    email: str
    expires_in: int


class SignupCompleteIn(BaseModel):
    signup_token: str
    # Only for a WhatsApp signup that also adds an email: its own verified token.
    email_token: str | None = None
    full_name: str = Field(min_length=2, max_length=120)
    phone: str | None = Field(default=None, min_length=6, max_length=20)
    password: str = Field(min_length=8, max_length=128)
    dob: date | None = None
    gender: str | None = None

    @field_validator("password")
    @classmethod
    def strong(cls, v: str) -> str:
        if not any(c.isalpha() for c in v) or not any(c.isdigit() for c in v):
            raise ValueError("Password must contain both letters and numbers.")
        return v

    @field_validator("phone")
    @classmethod
    def digits(cls, v: str | None) -> str | None:
        if v is None:
            return None
        cleaned = "".join(ch for ch in v if ch.isdigit() or ch == "+")
        if len(cleaned.lstrip("+")) < 6:
            raise ValueError("Enter a valid phone number.")
        return cleaned


class LoginIn(BaseModel):
    email: EmailStr
    password: str


class GoogleIn(BaseModel):
    id_token: str


class RefreshIn(BaseModel):
    refresh_token: str


class ResetIn(BaseModel):
    reset_token: str
    password: str = Field(min_length=8, max_length=128)


class UserOut(BaseModel):
    id: str
    email: str
    full_name: str
    phone: str | None = None
    whatsapp: str | None = None
    avatar_url: str | None = None
    avatar: str | None = None
    dob: date | None = None
    birth_time: str | None = None
    birth_place: str | None = None
    gender: str | None = None
    birth_star: dict | None = None
    role: str
    is_premium: bool
    is_email_verified: bool
    free_reports_used: int
    created_at: datetime

    model_config = ConfigDict(from_attributes=True)

    @field_validator("email", mode="before")
    @classmethod
    def hide_internal(cls, v):
        return whatsapp.public_email(v)

    @field_validator("role", mode="before")
    @classmethod
    def role_str(cls, v):
        return getattr(v, "value", v)


class TokenOut(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str = "bearer"
    expires_in: int
    user: UserOut


class WhatsAppVerifiedOut(BaseModel):
    """A session for a number we know, or a token to finish signing up with a new one."""

    session: TokenOut | None = None
    signup_token: str | None = None
    # Someone typed this number on an account that signs in by email. It may be the same person.
    email_account: bool = False


class ProfileUpdateIn(BaseModel):
    full_name: str | None = Field(default=None, max_length=120)
    phone: str | None = Field(default=None, max_length=20)
    dob: date | None = None
    birth_time: str | None = None
    birth_place: str | None = None
    gender: str | None = None
    # One of the pictures the app can draw, or "" to go back to the photo.
    avatar: str | None = Field(
        default=None,
        pattern=r"^(|planet-[1-9]|rashi-([1-9]|1[0-2])|vastu-(ganesha|lotus|diya|kalash|compass|yantra|home|bell|feather))$",
    )


class PasswordChangeIn(BaseModel):
    current_password: str | None = None
    new_password: str = Field(min_length=8, max_length=128)
