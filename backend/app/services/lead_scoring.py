"""Deterministic lead qualification and scoring service (Phase 8.2).

Responsibilities:
- Strictly validates structured qualification signals (`LeadQualificationSignals`).
- Rejects unexpected fields (`extra='forbid'`) and forbids AI-supplied scores or statuses.
- Validates contact info (email / international & Pakistani phone formats) independently
  of boolean claims (`has_contact=True` with missing or malformed contact earns +0).
- Applies approved deterministic point weights and HOT/WARM/COLD thresholds.
- Prevents duplicate signal points across multiple turns via idempotent signal merging.
- Distinguishes customer buying interest from capture-ready lead sufficiency.
- Reuses existing orchestrator language detection for English, Urdu, and Roman Urdu
  while preserving customer Urdu Unicode text without corruption.
"""

from enum import Enum
import re
from typing import Any, Dict, List, Literal, Mapping, Optional, Sequence, Union
import unicodedata

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.exceptions import AgentDeskException
from app.models.lead import LeadScore
from app.orchestrator.language import detect_language
from app.orchestrator.schemas import LanguageCode


# Authoritative scoring point weights (Phase 8.2 specification)
POINTS_VALID_CONTACT = 3
POINTS_CLEAR_NEED = 2
POINTS_STRONG_INTENT = 3  # explicit_buy_intent OR requested_callback (never double-counted)
POINTS_URGENCY_TIMELINE = 2
POINTS_PRICING_INQUIRY = 1
POINTS_CUSTOMER_NAME = 1
MAX_LEAD_POINTS = (
    POINTS_VALID_CONTACT
    + POINTS_CLEAR_NEED
    + POINTS_STRONG_INTENT
    + POINTS_URGENCY_TIMELINE
    + POINTS_PRICING_INQUIRY
    + POINTS_CUSTOMER_NAME
)

# Classification thresholds
HOT_SCORE_THRESHOLD = 7
WARM_MIN_THRESHOLD = 4
WARM_MAX_THRESHOLD = 6

# Email validation (RFC-practical strict format checking)
_EMAIL_LOCAL_REGEX = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
_EMAIL_DOMAIN_LABEL_REGEX = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_EMAIL_TLD_REGEX = re.compile(r"^[A-Za-z]{2,24}$")

# Phone formatting characters allowed (ASCII digits, Urdu/Arabic-Indic digits, spaces, punctuation)
_PHONE_ALLOWED_CHARS_REGEX = re.compile(
    r"^[+\d\u0660-\u0669\u06F0-\u06F9\s().-]+$"
)

# Translation table for Urdu / Extended Arabic-Indic and Eastern Arabic-Indic numerals
_UNICODE_DIGIT_TRANSLATION = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
    "01234567890123456789",
)


class LeadScoringError(ValueError, AgentDeskException):
    """Raised when deterministic lead qualification input fails backend validation."""


class LeadQualificationStage(str, Enum):
    """Distinguishes mere buying interest from an actionable, capture-ready lead."""

    UNQUALIFIED = "unqualified"
    INTEREST_ONLY = "interest_only"
    QUALIFIED_FOR_CAPTURE = "qualified_for_capture"


def _ensure_strict_bool(value: Any, *, field_name: str) -> bool:
    """Validates strictly that a qualification signal is a Python bool (not int/str/None)."""
    if not isinstance(value, bool):
        raise ValueError(
            f"Signal '{field_name}' must be strictly boolean (True or False), got {type(value).__name__}."
        )
    return value


def _sanitize_preserving_unicode(
    value: Optional[str],
    *,
    field_name: str,
    max_length: int,
) -> Optional[str]:
    """Strips outer whitespace and rejects control characters while preserving Urdu/Unicode text."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError(f"{field_name} must be a string.")
    if "\x00" in value:
        raise ValueError(f"{field_name} contains an invalid null character.")
    for ch in value:
        code = ord(ch)
        if code < 32 and ch not in ("\t", "\n", "\r"):
            raise ValueError(f"{field_name} contains unsupported control characters.")
        if code == 127:
            raise ValueError(f"{field_name} contains unsupported control characters.")
    cleaned = value.strip()
    if not cleaned:
        return None
    if len(cleaned) > max_length:
        raise ValueError(f"{field_name} must not exceed {max_length} characters.")
    return cleaned


def _has_meaningful_text(text_value: Optional[str], *, min_word_chars: int = 2) -> bool:
    """Checks whether text contains meaningful alphabetic/numeric Unicode characters (not only punctuation)."""
    if not text_value:
        return False
    word_chars = 0
    for ch in text_value:
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "N"):
            word_chars += 1
            if word_chars >= min_word_chars:
                return True
    return False


class ContactValidationResult(BaseModel):
    """Result of independent backend email/phone contact validation."""

    model_config = ConfigDict(extra="forbid")

    is_valid: bool
    contact_type: Optional[Literal["email", "phone"]] = None
    original_contact: Optional[str] = None
    normalized_contact: Optional[str] = None
    reason: str


def _validate_email_address(cleaned: str) -> ContactValidationResult:
    """Validates an email address strictly without external dependencies."""
    if len(cleaned) > 254 or any(ch.isspace() for ch in cleaned):
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Email address contains whitespace or exceeds 254 characters.",
        )
    if cleaned.count("@") != 1:
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Email address must contain exactly one '@' symbol.",
        )

    local_part, domain_part = cleaned.split("@", 1)
    if not (1 <= len(local_part) <= 64) or not (3 <= len(domain_part) <= 253):
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Email local or domain part length is invalid.",
        )
    if (
        local_part.startswith(".")
        or local_part.endswith(".")
        or ".." in local_part
        or not _EMAIL_LOCAL_REGEX.fullmatch(local_part)
    ):
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Email local part format is invalid.",
        )
    if "." not in domain_part or ".." in domain_part:
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Email domain must include a valid dot-separated suffix.",
        )

    labels = domain_part.split(".")
    if any(not _EMAIL_DOMAIN_LABEL_REGEX.fullmatch(label) for label in labels):
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Email domain contains an invalid label.",
        )
    if not _EMAIL_TLD_REGEX.fullmatch(labels[-1]):
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Email top-level domain is invalid.",
        )

    return ContactValidationResult(
        is_valid=True,
        contact_type="email",
        original_contact=cleaned,
        normalized_contact=cleaned.lower(),
        reason="Valid email address.",
    )


def _validate_phone_number(cleaned: str) -> ContactValidationResult:
    """Validates international and Pakistani phone numbers, including Urdu/Arabic-Indic numerals."""
    if not _PHONE_ALLOWED_CHARS_REGEX.fullmatch(cleaned):
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Phone number contains unsupported characters.",
        )
    if "+" in cleaned and not cleaned.startswith("+"):
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Phone '+' prefix may only appear at the beginning.",
        )
    if cleaned.count("+") > 1:
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Phone number may contain at most one '+' prefix.",
        )
    if cleaned.count("(") != cleaned.count(")") or cleaned.count("(") > 1:
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Phone number has unbalanced parentheses.",
        )
    if "(" in cleaned and cleaned.index("(") > cleaned.index(")"):
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Phone number has malformed parentheses.",
        )

    translated = cleaned.translate(_UNICODE_DIGIT_TRANSLATION)
    digits = "".join(ch for ch in translated if ch.isdigit())
    has_intl_prefix = cleaned.startswith("+") or digits.startswith("00")
    min_digits = 8 if has_intl_prefix else 10
    max_digits = 15

    if not (min_digits <= len(digits) <= max_digits):
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason=(
                f"Phone number must contain {min_digits}-{max_digits} digits "
                f"(got {len(digits)})."
            ),
        )
    if len(set(digits)) <= 1:
        return ContactValidationResult(
            is_valid=False,
            original_contact=cleaned,
            reason="Phone number cannot consist of a single repeated digit.",
        )

    normalized = f"+{digits}" if cleaned.startswith("+") else digits
    return ContactValidationResult(
        is_valid=True,
        contact_type="phone",
        original_contact=cleaned,
        normalized_contact=normalized,
        reason="Valid phone number.",
    )


def validate_contact(contact: Optional[str]) -> ContactValidationResult:
    """Validates whether a contact string is a genuine email address or phone number.

    Rejects missing, blank, control-character, or malformed values so an AI-supplied
    `has_contact=True` claim cannot bypass backend contact verification.
    """
    if contact is None:
        return ContactValidationResult(
            is_valid=False,
            reason="No contact value provided.",
        )
    if not isinstance(contact, str):
        return ContactValidationResult(
            is_valid=False,
            reason="Contact value must be a string.",
        )

    try:
        cleaned = _sanitize_preserving_unicode(
            contact,
            field_name="contact",
            max_length=255,
        )
    except ValueError as exc:
        return ContactValidationResult(
            is_valid=False,
            reason=str(exc),
        )

    if cleaned is None:
        return ContactValidationResult(
            is_valid=False,
            reason="Contact value is blank.",
        )

    if "@" in cleaned:
        return _validate_email_address(cleaned)
    return _validate_phone_number(cleaned)


class LeadQualificationSignals(BaseModel):
    """Strictly validated structured qualification signals.

    Security & Determinism Guarantees:
    - `extra='forbid'` rejects unexpected fields including AI-supplied `score`,
      `classification`, `status`, or `business_id`.
    - All seven fields validate strictly as Python `bool`.
    """

    model_config = ConfigDict(extra="forbid")

    has_name: bool = Field(default=False)
    has_contact: bool = Field(default=False)
    has_need: bool = Field(default=False)
    explicit_buy_intent: bool = Field(default=False)
    asked_pricing_or_quote: bool = Field(default=False)
    requested_callback: bool = Field(default=False)
    urgency_or_timeline: bool = Field(default=False)

    @field_validator(
        "has_name",
        "has_contact",
        "has_need",
        "explicit_buy_intent",
        "asked_pricing_or_quote",
        "requested_callback",
        "urgency_or_timeline",
        mode="before",
    )
    @classmethod
    def validate_strict_boolean(cls, value: Any, info) -> bool:
        return _ensure_strict_bool(value, field_name=info.field_name)


class LeadQualificationInput(BaseModel):
    """Validated backend input envelope for deterministic lead scoring and qualification.

    Rejects any score, classification, status, or tenant override attempt.
    """

    model_config = ConfigDict(extra="forbid")

    signals: LeadQualificationSignals = Field(
        default_factory=LeadQualificationSignals,
        description="Current turn structured qualification signals.",
    )
    name: Optional[str] = Field(
        default=None,
        description="Optional customer name (validated & preserved in original script).",
    )
    contact: Optional[str] = Field(
        default=None,
        description="Customer email or phone; independently verified before awarding contact points.",
    )
    need: Optional[str] = Field(
        default=None,
        description="Optional customer need summary (validated & preserved in original script).",
    )
    prior_signals: Optional[Union[LeadQualificationSignals, List[LeadQualificationSignals]]] = Field(
        default=None,
        description="Optional earlier-turn signal snapshot(s) to merge idempotently without double counting.",
    )
    context_text: Optional[str] = Field(
        default=None,
        description="Optional customer utterance context for language detection reuse (en/ur/mixed).",
    )
    language_priority: Optional[List[str]] = Field(
        default=None,
        description="Optional business preferred language fallback list.",
    )

    @field_validator("name")
    @classmethod
    def sanitize_name(cls, value: Optional[str]) -> Optional[str]:
        return _sanitize_preserving_unicode(value, field_name="name", max_length=255)

    @field_validator("contact")
    @classmethod
    def sanitize_contact(cls, value: Optional[str]) -> Optional[str]:
        return _sanitize_preserving_unicode(value, field_name="contact", max_length=255)

    @field_validator("need")
    @classmethod
    def sanitize_need(cls, value: Optional[str]) -> Optional[str]:
        return _sanitize_preserving_unicode(value, field_name="need", max_length=4000)

    @field_validator("context_text")
    @classmethod
    def sanitize_context_text(cls, value: Optional[str]) -> Optional[str]:
        return _sanitize_preserving_unicode(value, field_name="context_text", max_length=4000)


class ScoreBreakdownItem(BaseModel):
    """Single deterministic scoring line item."""

    model_config = ConfigDict(extra="forbid")

    category: str
    awarded: bool
    points: int
    reason: str


class CustomerInfoPreview(BaseModel):
    """Sanitized customer detail preview preserving English/Urdu/Roman Urdu Unicode."""

    model_config = ConfigDict(extra="forbid")

    name: Optional[str] = None
    contact: Optional[str] = None
    need: Optional[str] = None


class LeadQualificationResult(BaseModel):
    """Authoritative backend qualification and deterministic scoring output."""

    model_config = ConfigDict(extra="forbid")

    score: LeadScore
    classification: LeadScore
    total_points: int
    max_points: int = MAX_LEAD_POINTS
    validated_signals: LeadQualificationSignals
    buying_signals: List[str] = Field(default_factory=list)
    breakdown: List[ScoreBreakdownItem] = Field(default_factory=list)
    reasons: List[str] = Field(default_factory=list)
    contact_validation: ContactValidationResult
    has_buying_interest: bool
    has_sufficient_details: bool
    qualification_stage: LeadQualificationStage
    missing_details: List[str] = Field(default_factory=list)
    detected_language: Optional[LanguageCode] = None
    customer_info: CustomerInfoPreview = Field(default_factory=CustomerInfoPreview)


def merge_qualification_signals(
    *signal_sets: Optional[LeadQualificationSignals],
) -> LeadQualificationSignals:
    """Idempotently merges structured signals across turns using logical OR.

    Prevents the same signal (e.g., asking pricing in multiple messages) from ever
    being awarded points more than once.
    """
    valid_sets = [s for s in signal_sets if s is not None]
    if not valid_sets:
        return LeadQualificationSignals()

    return LeadQualificationSignals(
        has_name=any(s.has_name for s in valid_sets),
        has_contact=any(s.has_contact for s in valid_sets),
        has_need=any(s.has_need for s in valid_sets),
        explicit_buy_intent=any(s.explicit_buy_intent for s in valid_sets),
        asked_pricing_or_quote=any(s.asked_pricing_or_quote for s in valid_sets),
        requested_callback=any(s.requested_callback for s in valid_sets),
        urgency_or_timeline=any(s.urgency_or_timeline for s in valid_sets),
    )


def _classify_score(
    *,
    total_points: int,
    has_valid_contact: bool,
    explicit_buy_intent: bool,
    requested_callback: bool,
    urgency_or_timeline: bool,
) -> LeadScore:
    """Applies the approved deterministic HOT/WARM/COLD thresholds."""
    if total_points >= HOT_SCORE_THRESHOLD or (
        has_valid_contact
        and (explicit_buy_intent or requested_callback or urgency_or_timeline)
    ):
        return LeadScore.HOT
    if WARM_MIN_THRESHOLD <= total_points <= WARM_MAX_THRESHOLD:
        return LeadScore.WARM
    return LeadScore.COLD


def _build_canonical_signal_tags(
    *,
    has_valid_contact: bool,
    has_valid_need: bool,
    explicit_buy_intent: bool,
    requested_callback: bool,
    urgency_or_timeline: bool,
    asked_pricing_or_quote: bool,
    has_valid_name: bool,
) -> List[str]:
    """Produces deduplicated canonical buying-signal tags compatible with Phase 8.1 schema."""
    tags: List[str] = []
    if explicit_buy_intent:
        tags.append("explicit_buy_intent")
    if requested_callback:
        tags.append("requested_callback")
    if urgency_or_timeline:
        tags.append("urgency_or_timeline")
    if asked_pricing_or_quote:
        tags.append("asked_pricing_or_quote")
    if has_valid_need:
        tags.append("clear_need")
    if has_valid_contact:
        tags.append("valid_contact")
    if has_valid_name:
        tags.append("has_name")
    return tags


class LeadScoringService:
    """Stateless deterministic qualification and scoring service (no DB writes in Phase 8.2)."""

    def validate_contact(self, contact: Optional[str]) -> ContactValidationResult:
        """Validates a customer email or phone number independently."""
        return validate_contact(contact)

    def merge_signals(
        self,
        *signal_sets: Optional[LeadQualificationSignals],
    ) -> LeadQualificationSignals:
        """Idempotently combines signals across conversation messages."""
        return merge_qualification_signals(*signal_sets)

    def evaluate(
        self,
        payload: Union[LeadQualificationInput, Mapping[str, Any]],
    ) -> LeadQualificationResult:
        """Validates signals/contact and deterministically computes score and readiness.

        Accepts either a `LeadQualificationInput` instance or raw mapping payload
        (validated strictly via `LeadQualificationInput.model_validate`).
        """
        validated_input = (
            payload
            if isinstance(payload, LeadQualificationInput)
            else LeadQualificationInput.model_validate(payload)
        )

        # 1. Merge prior and current signals idempotently so duplicate turns cannot stack points.
        prior_list: List[LeadQualificationSignals] = []
        if validated_input.prior_signals is not None:
            if isinstance(validated_input.prior_signals, list):
                prior_list.extend(validated_input.prior_signals)
            else:
                prior_list.append(validated_input.prior_signals)

        merged_signals = merge_qualification_signals(
            *prior_list,
            validated_input.signals,
        )

        # 2. Independently verify contact validity; never trust bare `has_contact=True`.
        contact_validation = validate_contact(validated_input.contact)
        effective_has_contact = contact_validation.is_valid

        # 3. Verify name and need when raw customer text is supplied, preserving Urdu Unicode.
        if validated_input.name is not None:
            effective_has_name = _has_meaningful_text(
                validated_input.name,
                min_word_chars=1,
            )
        else:
            effective_has_name = merged_signals.has_name

        if validated_input.need is not None:
            effective_has_need = _has_meaningful_text(
                validated_input.need,
                min_word_chars=2,
            )
        else:
            effective_has_need = merged_signals.has_need

        effective_signals = LeadQualificationSignals(
            has_name=effective_has_name,
            has_contact=effective_has_contact,
            has_need=effective_has_need,
            explicit_buy_intent=merged_signals.explicit_buy_intent,
            asked_pricing_or_quote=merged_signals.asked_pricing_or_quote,
            requested_callback=merged_signals.requested_callback,
            urgency_or_timeline=merged_signals.urgency_or_timeline,
        )

        # 4. Compute deterministic weighted breakdown.
        breakdown: List[ScoreBreakdownItem] = []
        reasons: List[str] = []

        # Contact (+3)
        if effective_has_contact:
            reason = f"Valid {contact_validation.contact_type} contact provided (+{POINTS_VALID_CONTACT})."
            breakdown.append(
                ScoreBreakdownItem(
                    category="valid_contact",
                    awarded=True,
                    points=POINTS_VALID_CONTACT,
                    reason=reason,
                )
            )
            reasons.append(reason)
        else:
            if merged_signals.has_contact:
                reason = (
                    f"Contact claimed without valid email or phone (+0): "
                    f"{contact_validation.reason}"
                )
            else:
                reason = "Valid contact information not provided (+0)."
            breakdown.append(
                ScoreBreakdownItem(
                    category="valid_contact",
                    awarded=False,
                    points=0,
                    reason=reason,
                )
            )
            if merged_signals.has_contact:
                reasons.append(reason)

        # Clear customer need (+2)
        if effective_has_need:
            reason = f"Clear customer need specified (+{POINTS_CLEAR_NEED})."
            breakdown.append(
                ScoreBreakdownItem(
                    category="clear_need",
                    awarded=True,
                    points=POINTS_CLEAR_NEED,
                    reason=reason,
                )
            )
            reasons.append(reason)
        else:
            breakdown.append(
                ScoreBreakdownItem(
                    category="clear_need",
                    awarded=False,
                    points=0,
                    reason="Clear customer need not established (+0).",
                )
            )

        # Strong intent: explicit_buy_intent OR requested_callback (+3 total; never double-counted)
        has_strong_intent = (
            effective_signals.explicit_buy_intent
            or effective_signals.requested_callback
        )
        if has_strong_intent:
            matched_intent_parts = []
            if effective_signals.explicit_buy_intent:
                matched_intent_parts.append("explicit_buy_intent")
            if effective_signals.requested_callback:
                matched_intent_parts.append("requested_callback")
            suffix = (
                " (same strong-intent category; not double-counted)"
                if len(matched_intent_parts) > 1
                else ""
            )
            reason = (
                f"Strong buying intent [{', '.join(matched_intent_parts)}] "
                f"(+{POINTS_STRONG_INTENT}){suffix}."
            )
            breakdown.append(
                ScoreBreakdownItem(
                    category="strong_intent",
                    awarded=True,
                    points=POINTS_STRONG_INTENT,
                    reason=reason,
                )
            )
            reasons.append(reason)
        else:
            breakdown.append(
                ScoreBreakdownItem(
                    category="strong_intent",
                    awarded=False,
                    points=0,
                    reason="No explicit buying intent or callback request (+0).",
                )
            )

        # Urgency or timeline (+2)
        if effective_signals.urgency_or_timeline:
            reason = f"Urgency or purchase timeline indicated (+{POINTS_URGENCY_TIMELINE})."
            breakdown.append(
                ScoreBreakdownItem(
                    category="urgency_or_timeline",
                    awarded=True,
                    points=POINTS_URGENCY_TIMELINE,
                    reason=reason,
                )
            )
            reasons.append(reason)
        else:
            breakdown.append(
                ScoreBreakdownItem(
                    category="urgency_or_timeline",
                    awarded=False,
                    points=0,
                    reason="No urgency or timeline signal (+0).",
                )
            )

        # Pricing / quotation inquiry (+1)
        if effective_signals.asked_pricing_or_quote:
            reason = f"Pricing or quotation inquiry (+{POINTS_PRICING_INQUIRY})."
            breakdown.append(
                ScoreBreakdownItem(
                    category="asked_pricing_or_quote",
                    awarded=True,
                    points=POINTS_PRICING_INQUIRY,
                    reason=reason,
                )
            )
            reasons.append(reason)
        else:
            breakdown.append(
                ScoreBreakdownItem(
                    category="asked_pricing_or_quote",
                    awarded=False,
                    points=0,
                    reason="No pricing or quotation inquiry (+0).",
                )
            )

        # Customer name (+1)
        if effective_has_name:
            reason = f"Customer name provided (+{POINTS_CUSTOMER_NAME})."
            breakdown.append(
                ScoreBreakdownItem(
                    category="customer_name",
                    awarded=True,
                    points=POINTS_CUSTOMER_NAME,
                    reason=reason,
                )
            )
            reasons.append(reason)
        else:
            breakdown.append(
                ScoreBreakdownItem(
                    category="customer_name",
                    awarded=False,
                    points=0,
                    reason="Customer name not provided (+0).",
                )
            )

        total_points = sum(item.points for item in breakdown)

        classification = _classify_score(
            total_points=total_points,
            has_valid_contact=effective_has_contact,
            explicit_buy_intent=effective_signals.explicit_buy_intent,
            requested_callback=effective_signals.requested_callback,
            urgency_or_timeline=effective_signals.urgency_or_timeline,
        )

        # 5. Distinguish interest vs capture-ready lead sufficiency vs score.
        has_buying_interest = (
            effective_signals.explicit_buy_intent
            or effective_signals.requested_callback
            or effective_signals.asked_pricing_or_quote
            or effective_signals.urgency_or_timeline
        )

        # A pricing question alone (even with contact) is NOT automatically sufficient without need or concrete intent.
        has_actionable_context = (
            effective_has_need
            or effective_signals.explicit_buy_intent
            or effective_signals.requested_callback
            or effective_signals.urgency_or_timeline
        )
        has_sufficient_details = effective_has_contact and has_actionable_context

        if has_sufficient_details:
            qualification_stage = LeadQualificationStage.QUALIFIED_FOR_CAPTURE
        elif has_buying_interest or effective_has_need or effective_has_contact:
            qualification_stage = LeadQualificationStage.INTEREST_ONLY
        else:
            qualification_stage = LeadQualificationStage.UNQUALIFIED

        missing_details: List[str] = []
        if not effective_has_contact:
            missing_details.append("valid_contact")
        if not has_actionable_context:
            missing_details.append("need_or_intent")
        if not effective_has_name:
            missing_details.append("name")

        # 6. Multilingual context detection reusing orchestrator's language detector.
        text_parts = [
            part
            for part in (
                validated_input.context_text,
                validated_input.need,
                validated_input.name,
            )
            if part
        ]
        detected_language: Optional[LanguageCode] = None
        if text_parts:
            detected_language = detect_language(
                " ".join(text_parts),
                language_priority=validated_input.language_priority,
            )
        elif validated_input.language_priority:
            detected_language = detect_language(
                "",
                language_priority=validated_input.language_priority,
            )

        buying_signals = _build_canonical_signal_tags(
            has_valid_contact=effective_has_contact,
            has_valid_need=effective_has_need,
            explicit_buy_intent=effective_signals.explicit_buy_intent,
            requested_callback=effective_signals.requested_callback,
            urgency_or_timeline=effective_signals.urgency_or_timeline,
            asked_pricing_or_quote=effective_signals.asked_pricing_or_quote,
            has_valid_name=effective_has_name,
        )

        return LeadQualificationResult(
            score=classification,
            classification=classification,
            total_points=total_points,
            validated_signals=effective_signals,
            buying_signals=buying_signals,
            breakdown=breakdown,
            reasons=reasons,
            contact_validation=contact_validation,
            has_buying_interest=has_buying_interest,
            has_sufficient_details=has_sufficient_details,
            qualification_stage=qualification_stage,
            missing_details=missing_details,
            detected_language=detected_language,
            customer_info=CustomerInfoPreview(
                name=validated_input.name,
                contact=(
                    contact_validation.original_contact
                    if contact_validation.is_valid
                    else None
                ),
                need=validated_input.need,
            ),
        )


lead_scoring_service = LeadScoringService()


def evaluate_lead_qualification(
    payload: Union[LeadQualificationInput, Mapping[str, Any]],
) -> LeadQualificationResult:
    """Module-level convenience wrapper for deterministic lead qualification and scoring."""
    return lead_scoring_service.evaluate(payload)


__all__ = [
    "CustomerInfoPreview",
    "ContactValidationResult",
    "HOT_SCORE_THRESHOLD",
    "LeadQualificationInput",
    "LeadQualificationResult",
    "LeadQualificationSignals",
    "LeadQualificationStage",
    "LeadScoringError",
    "LeadScoringService",
    "MAX_LEAD_POINTS",
    "POINTS_CLEAR_NEED",
    "POINTS_CUSTOMER_NAME",
    "POINTS_PRICING_INQUIRY",
    "POINTS_STRONG_INTENT",
    "POINTS_URGENCY_TIMELINE",
    "POINTS_VALID_CONTACT",
    "ScoreBreakdownItem",
    "WARM_MAX_THRESHOLD",
    "WARM_MIN_THRESHOLD",
    "evaluate_lead_qualification",
    "lead_scoring_service",
    "merge_qualification_signals",
    "validate_contact",
]
