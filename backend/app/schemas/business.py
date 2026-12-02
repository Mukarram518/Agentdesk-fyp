"""Pydantic schemas for business entities and onboarding."""

import re
import uuid
from datetime import datetime
from typing import List, Optional
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.widget_auth import validate_allowed_origins


class BusinessCreate(BaseModel):
    """Payload for creating a new business during onboarding."""

    name: str = Field(
        ...,
        min_length=2,
        max_length=255,
        description="Business display name",
        examples=["Acme Dental Care"],
    )
    slug: Optional[str] = Field(
        None,
        min_length=2,
        max_length=100,
        description="Optional custom URL-friendly identifier",
        examples=["acme-dental-care"],
    )

    @field_validator("name")
    @classmethod
    def validate_name(cls, v: str) -> str:
        """Trims whitespace and ensures name is not empty."""
        if not v or not v.strip():
            raise ValueError("Business name cannot be empty.")
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Business name must be at least 2 characters.")
        if len(cleaned) > 255:
            raise ValueError("Business name cannot exceed 255 characters.")
        return cleaned

    @field_validator("slug")
    @classmethod
    def validate_slug(cls, v: Optional[str]) -> Optional[str]:
        """Normalizes and validates user-supplied slug if provided."""
        if v is None:
            return None
        cleaned = v.strip().lower()
        if not cleaned:
            return None
        if len(cleaned) < 2:
            raise ValueError("Business slug must be at least 2 characters.")
        if len(cleaned) > 100:
            raise ValueError("Business slug cannot exceed 100 characters.")
        if not re.match(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", cleaned):
            raise ValueError(
                "Business slug must contain only lowercase alphanumeric characters and hyphens."
            )
        return cleaned


# Backward-compatible alias matching project request conventions
BusinessCreateRequest = BusinessCreate


class BusinessResponse(BaseModel):
    """Public business representation returned to authenticated users."""

    id: uuid.UUID
    name: str
    slug: str
    is_active: bool = True
    role: Optional[str] = Field(
        None,
        description="The authenticated user's role in this business ('owner', 'admin', 'member')",
    )
    created_at: datetime
    updated_at: datetime

    model_config = {
        "from_attributes": True,
        "populate_by_name": True,
    }

    @classmethod
    def from_orm_business(
        cls, business, role: Optional[str] = None
    ) -> "BusinessResponse":
        """Factory method constructing BusinessResponse from an ORM Business model."""
        return cls(
            id=business.id,
            name=business.name,
            slug=business.slug,
            is_active=business.is_active,
            role=role,
            created_at=business.created_at,
            updated_at=business.updated_at,
        )


class BusinessWidgetSettingsResponse(BaseModel):
    """Owner-facing representation of a business's public widget identity and allowed origins."""

    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
    )

    business_id: uuid.UUID = Field(..., description="Authorized business tenant UUID.")
    public_widget_id: uuid.UUID = Field(
        ...,
        description="Non-secret public identifier used to locate the business widget.",
    )
    widget_token_version: int = Field(
        ...,
        ge=1,
        description="Monotonic token version incremented whenever public_widget_id is rotated.",
    )
    allowed_origins: List[str] = Field(
        default_factory=list,
        description="Normalized allowlist of origins permitted to load the public widget.",
    )
    updated_at: datetime = Field(..., description="Timestamp of last business settings update.")

    @classmethod
    def from_orm_business(cls, business) -> "BusinessWidgetSettingsResponse":
        """Constructs BusinessWidgetSettingsResponse from an ORM Business model."""
        return cls(
            business_id=business.id,
            public_widget_id=business.public_widget_id,
            widget_token_version=business.widget_token_version,
            allowed_origins=list(business.allowed_origins or []),
            updated_at=business.updated_at,
        )


class BusinessWidgetOriginsUpdate(BaseModel):
    """Payload for updating a business's allowed_origins list."""

    model_config = ConfigDict(extra="forbid")

    allowed_origins: List[str] = Field(
        ...,
        description="List of normalized HTTP/HTTPS origins (empty list denies all public widget access).",
    )

    @field_validator("allowed_origins")
    @classmethod
    def validate_origins_list(cls, v: List[str]) -> List[str]:
        """Validates, normalizes, deduplicates, and caps allowed_origins."""
        return validate_allowed_origins(v)


class BusinessWidgetRotateRequest(BaseModel):
    """Strict optional empty body for public widget ID rotation (rejects client-injected fields)."""

    model_config = ConfigDict(extra="forbid")


class BusinessWidgetRotateResponse(BaseModel):
    """Response returned after rotating a business's public widget identifier."""

    model_config = ConfigDict(
        from_attributes=True,
        extra="forbid",
    )

    business_id: uuid.UUID = Field(..., description="Authorized business tenant UUID.")
    public_widget_id: uuid.UUID = Field(
        ...,
        description="Newly generated non-secret public widget identifier.",
    )
    widget_token_version: int = Field(
        ...,
        ge=1,
        description="Incremented token version invalidating prior public widget tokens.",
    )
    updated_at: datetime = Field(..., description="Timestamp of rotation.")

    @classmethod
    def from_orm_business(cls, business) -> "BusinessWidgetRotateResponse":
        """Constructs BusinessWidgetRotateResponse from an ORM Business model."""
        return cls(
            business_id=business.id,
            public_widget_id=business.public_widget_id,
            widget_token_version=business.widget_token_version,
            updated_at=business.updated_at,
        )
