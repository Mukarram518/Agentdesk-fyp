"""Pydantic schemas for authentication and user accounts."""

import re
import uuid
from typing import Optional
from pydantic import BaseModel, Field, field_validator, model_validator

from app.core.validators import normalize_email_or_raise, validate_password_strength


class RegisterRequest(BaseModel):
    """Payload for registering a new user account."""

    email: str = Field(..., max_length=254, description="Valid user email address")
    password: str = Field(..., min_length=8, max_length=128, description="User password")
    full_name: Optional[str] = Field(None, max_length=255, description="Full name of user")

    @field_validator("email", mode="before")
    @classmethod
    def validate_email(cls, v: object) -> str:
        return normalize_email_or_raise(v, field_name="Email")

    @field_validator("full_name", mode="before")
    @classmethod
    def validate_full_name(cls, v: Optional[str]) -> Optional[str]:
        if v is None:
            return None
        if not isinstance(v, str):
            raise ValueError("Full name must be a string.")
        cleaned = v.strip()
        if not cleaned:
            return None
        if len(cleaned) > 255:
            raise ValueError("Full name must not exceed 255 characters.")
        return cleaned


class LoginRequest(BaseModel):
    """Payload for user email and password authentication."""

    email: str = Field(..., max_length=254, description="Registered user email address")
    password: str = Field(..., min_length=1, max_length=128, description="User password")

    @field_validator("email", mode="before")
    @classmethod
    def validate_email(cls, v: object) -> str:
        return normalize_email_or_raise(v, field_name="Email")


class UserResponse(BaseModel):
    """Public user account details returned in API responses."""

    id: uuid.UUID
    email: str
    full_name: Optional[str] = None
    verified: bool = Field(default=False)
    is_active: bool = True

    model_config = {
        "from_attributes": True,
        "populate_by_name": True,
    }

    @classmethod
    def from_orm_user(cls, user) -> "UserResponse":
        return cls(
            id=user.id,
            email=user.email,
            full_name=user.full_name,
            verified=getattr(user, "is_verified", False),
            is_active=user.is_active,
        )


class AuthResponse(BaseModel):
    """Response returned upon registration or login."""

    user: UserResponse
    requires_verification: bool = False
    verification_email_sent: bool = True
    cooldown_seconds: Optional[int] = None
    message: Optional[str] = None


class VerifyEmailRequest(BaseModel):
    """Payload to submit the 6-digit signup email verification code."""

    code: str = Field(..., min_length=6, max_length=6, description="6-digit numeric verification code")
    email: Optional[str] = Field(None, max_length=254, description="Optional account email when unauthenticated")

    @field_validator("code", mode="before")
    @classmethod
    def validate_code(cls, v: object) -> str:
        if not isinstance(v, str):
            raise ValueError("Please enter the 6-digit verification code.")
        cleaned = v.strip()
        if not re.fullmatch(r"\d{6}", cleaned):
            raise ValueError("Verification code must be exactly 6 digits.")
        return cleaned

    @field_validator("email", mode="before")
    @classmethod
    def validate_optional_email(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, str) and not v.strip():
            return None
        return normalize_email_or_raise(v, field_name="Email")


class VerifyEmailResponse(BaseModel):
    """Response returned after successful email verification."""

    verified: bool = True
    message: str
    user: Optional[UserResponse] = None
    requires_login: bool = False


class ResendVerificationRequest(BaseModel):
    """Optional payload for requesting a new verification code."""

    email: Optional[str] = Field(None, max_length=254)

    @field_validator("email", mode="before")
    @classmethod
    def validate_optional_email(cls, v: object) -> Optional[str]:
        if v is None:
            return None
        if isinstance(v, str) and not v.strip():
            return None
        return normalize_email_or_raise(v, field_name="Email")


class ResendVerificationResponse(BaseModel):
    """Response returned when requesting a fresh verification code."""

    message: str
    cooldown_seconds: int = 60


class ForgotPasswordRequest(BaseModel):
    """Payload to request a password reset email."""

    email: str = Field(..., max_length=254)

    @field_validator("email", mode="before")
    @classmethod
    def validate_email(cls, v: object) -> str:
        return normalize_email_or_raise(v, field_name="Email")


class ForgotPasswordResponse(BaseModel):
    """Generic non-enumerating response for password reset requests."""

    message: str


class ValidateResetTokenRequest(BaseModel):
    """Payload to check whether a password reset token is currently usable."""

    token: str = Field(..., min_length=16, max_length=256)

    @field_validator("token", mode="before")
    @classmethod
    def validate_token(cls, v: object) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Reset token is required.")
        return v.strip()


class ValidateResetTokenResponse(BaseModel):
    """Validation result for a password reset link."""

    valid: bool
    message: Optional[str] = None


class ResetPasswordRequest(BaseModel):
    """Payload to complete a password reset using a one-time token."""

    token: str = Field(..., min_length=16, max_length=256)
    new_password: str = Field(..., min_length=8, max_length=128)
    confirm_password: str = Field(..., min_length=1, max_length=128)

    @field_validator("token", mode="before")
    @classmethod
    def validate_token(cls, v: object) -> str:
        if not isinstance(v, str) or not v.strip():
            raise ValueError("Reset token is required.")
        return v.strip()

    @field_validator("new_password")
    @classmethod
    def validate_new_password_policy(cls, v: str) -> str:
        error = validate_password_strength(v)
        if error:
            raise ValueError(error)
        return v

    @model_validator(mode="after")
    def validate_passwords_match(self) -> "ResetPasswordRequest":
        if self.new_password != self.confirm_password:
            raise ValueError("Passwords do not match. Please verify both fields.")
        return self


class ResetPasswordResponse(BaseModel):
    """Response returned after a password reset succeeds."""

    message: str


class LogoutResponse(BaseModel):
    """Response returned upon successful logout."""

    success: bool = True


class GoogleAuthUrlResponse(BaseModel):
    """Response containing Google OAuth authorization redirection URL."""

    authorization_url: str
