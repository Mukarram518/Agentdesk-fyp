"""Centralized backend input validation and normalization utilities (Phase 17 Stage 1)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import re
from typing import List, Optional, Tuple
import unicodedata

# Email bounds (RFC 5321 practical limits matching String(255) DB columns)
MAX_EMAIL_LENGTH = 254
EMAIL_LOCAL_MAX_LENGTH = 64
EMAIL_DOMAIN_MAX_LENGTH = 253

_EMAIL_LOCAL_REGEX = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+$")
_EMAIL_DOMAIN_LABEL_REGEX = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?$")
_EMAIL_TLD_REGEX = re.compile(r"^[A-Za-z]{2,24}$")

# Password bounds (Phase 17 Stage 1 policy for new passwords)
MIN_PASSWORD_LENGTH = 8
MAX_PASSWORD_LENGTH = 128
_PASSWORD_UPPER_REGEX = re.compile(r"[A-Z]")
_PASSWORD_LOWER_REGEX = re.compile(r"[a-z]")
_PASSWORD_DIGIT_REGEX = re.compile(r"[0-9]")
_PASSWORD_SPECIAL_REGEX = re.compile(r"[^A-Za-z0-9\s]")

# Phone formatting characters allowed (ASCII digits, Urdu/Arabic-Indic digits, spaces, punctuation)
_PHONE_ALLOWED_CHARS_REGEX = re.compile(r"^[+\d\u0660-\u0669\u06F0-\u06F9\s().-]+$")
_PAKISTANI_CANONICAL_REGEX = re.compile(r"^\+923\d{9}$")
_UNICODE_DIGIT_TRANSLATION = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
    "01234567890123456789",
)

# Business slug pattern
SLUG_REGEX = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

# Knowledge tag bounds
MAX_KNOWLEDGE_TAGS = 20
MAX_KNOWLEDGE_TAG_LENGTH = 50

# Appointment duration ceiling (24 hours)
MAX_APPOINTMENT_DURATION_MINUTES = 1440

# Global & Conversation Search bounds (Phase 17 Stage 3)
MAX_SEARCH_QUERY_LENGTH = 120


@dataclass(frozen=True)
class EmailValidationResult:
    """Result of strict email syntax and length validation."""

    is_valid: bool
    normalized_email: Optional[str] = None
    reason: str = ""


@dataclass(frozen=True)
class PhoneValidationResult:
    """Result of Pakistani / E.164 phone validation and canonical normalization."""

    is_valid: bool
    normalized_phone: Optional[str] = None
    reason: str = ""


def translate_unicode_digits(value: str) -> str:
    """Translates Arabic-Indic and Urdu numerals to ASCII 0-9."""
    return value.translate(_UNICODE_DIGIT_TRANSLATION)


def sanitize_preserving_unicode(
    value: Optional[str],
    *,
    field_name: str,
    max_length: int,
) -> Optional[str]:
    """Strips outer whitespace and rejects control characters while preserving Unicode text."""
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


def validate_and_normalize_email(
    value: object,
    *,
    field_name: str = "Email",
) -> EmailValidationResult:
    """Validates email syntax/length strictly and returns trimmed lowercase email."""
    if not isinstance(value, str):
        return EmailValidationResult(is_valid=False, reason=f"{field_name} must be a string.")

    if "\x00" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return EmailValidationResult(
            is_valid=False,
            reason=f"{field_name} contains unsupported control characters.",
        )

    cleaned = value.strip()
    if not cleaned:
        return EmailValidationResult(is_valid=False, reason=f"{field_name} cannot be empty.")

    if len(cleaned) > MAX_EMAIL_LENGTH or any(ch.isspace() for ch in cleaned):
        return EmailValidationResult(
            is_valid=False,
            reason=f"{field_name} contains whitespace or exceeds {MAX_EMAIL_LENGTH} characters.",
        )

    if cleaned.count("@") != 1:
        return EmailValidationResult(
            is_valid=False,
            reason=f"{field_name} must contain a valid '@' domain.",
        )

    local_part, domain_part = cleaned.split("@", 1)
    if (
        not (1 <= len(local_part) <= EMAIL_LOCAL_MAX_LENGTH)
        or not (3 <= len(domain_part) <= EMAIL_DOMAIN_MAX_LENGTH)
    ):
        return EmailValidationResult(
            is_valid=False,
            reason=f"{field_name} length is outside valid limits.",
        )

    if (
        local_part.startswith(".")
        or local_part.endswith(".")
        or ".." in local_part
        or not _EMAIL_LOCAL_REGEX.fullmatch(local_part)
    ):
        return EmailValidationResult(
            is_valid=False,
            reason=f"{field_name} format is invalid.",
        )

    if "." not in domain_part or ".." in domain_part:
        return EmailValidationResult(
            is_valid=False,
            reason=f"{field_name} domain must include a valid dot-separated suffix.",
        )

    labels = domain_part.split(".")
    if any(not _EMAIL_DOMAIN_LABEL_REGEX.fullmatch(label) for label in labels):
        return EmailValidationResult(
            is_valid=False,
            reason=f"{field_name} domain format is invalid.",
        )

    if not _EMAIL_TLD_REGEX.fullmatch(labels[-1]):
        return EmailValidationResult(
            is_valid=False,
            reason=f"{field_name} top-level domain is invalid.",
        )

    return EmailValidationResult(
        is_valid=True,
        normalized_email=cleaned.lower(),
        reason="Valid email address.",
    )


def normalize_email_or_raise(value: object, *, field_name: str = "Email") -> str:
    """Validates an email address or raises ValueError with an owner-friendly message."""
    result = validate_and_normalize_email(value, field_name=field_name)
    if not result.is_valid or not result.normalized_email:
        raise ValueError(result.reason or f"Invalid {field_name.lower()}.")
    return result.normalized_email


def validate_password_strength(password: object) -> Optional[str]:
    """Validates new-password complexity and safety policies (8-128 chars + 4 character classes).

    Note: Applied to user registration and password creation/change flows only.
    Login flows verify hashes directly so pre-existing user accounts keep working.
    """
    if not isinstance(password, str) or not password or len(password.strip()) == 0:
        return "Password cannot be empty or contain only whitespace."
    if "\x00" in password or any(ord(ch) < 32 or ord(ch) == 127 for ch in password):
        return "Password contains unsupported control characters."
    if password != password.strip():
        return "Password cannot start or end with spaces."
    if len(password) < MIN_PASSWORD_LENGTH:
        return f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
    if len(password) > MAX_PASSWORD_LENGTH:
        return f"Password must not exceed {MAX_PASSWORD_LENGTH} characters."
    if not _PASSWORD_UPPER_REGEX.search(password):
        return "Password must include at least one uppercase letter."
    if not _PASSWORD_LOWER_REGEX.search(password):
        return "Password must include at least one lowercase letter."
    if not _PASSWORD_DIGIT_REGEX.search(password):
        return "Password must include at least one number."
    if not _PASSWORD_SPECIAL_REGEX.search(password):
        return "Password must include at least one special character (for example ! @ # $ %)."
    return None


def _precheck_phone_characters(value: object, *, field_name: str) -> Tuple[Optional[str], Optional[str]]:
    """Checks basic character, '+' placement, parenthesis balance, and repeated-digit rules."""
    if not isinstance(value, str):
        return None, f"{field_name} must be a string."
    if "\x00" in value or any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        return None, f"{field_name} contains unsupported control characters."
    cleaned = value.strip()
    if not cleaned:
        return None, f"{field_name} cannot be empty."
    if not _PHONE_ALLOWED_CHARS_REGEX.fullmatch(cleaned):
        return None, f"{field_name} contains unsupported characters."
    if "+" in cleaned and not cleaned.startswith("+"):
        return None, "Phone '+' prefix may only appear at the beginning."
    if cleaned.count("+") > 1:
        return None, "Phone number may contain at most one '+' prefix."
    if cleaned.count("(") != cleaned.count(")") or cleaned.count("(") > 1:
        return None, "Phone number has unbalanced parentheses."
    if "(" in cleaned and cleaned.index("(") > cleaned.index(")"):
        return None, "Phone number has malformed parentheses."

    translated = translate_unicode_digits(cleaned)
    digits = "".join(ch for ch in translated if ch.isdigit())
    if not digits:
        return None, f"{field_name} must contain digits."
    if len(set(digits)) <= 1:
        return None, "Phone number cannot consist of a single repeated digit."
    return cleaned, None


def _try_normalize_pakistani_digits(*, starts_with_plus: bool, digits: str) -> Optional[str]:
    """Normalizes recognized Pakistani mobile digit patterns strictly to `+923XXXXXXXXX`."""
    national: Optional[str] = None
    if starts_with_plus:
        if digits.startswith("92") and len(digits) == 12:
            national = digits[2:]
    else:
        if digits.startswith("0092") and len(digits) == 14:
            national = digits[4:]
        elif digits.startswith("92") and len(digits) == 12:
            national = digits[2:]
        elif digits.startswith("0") and len(digits) == 11 and not digits.startswith("00"):
            national = digits[1:]

    if national is None:
        return None

    candidate = f"+92{national}"
    if _PAKISTANI_CANONICAL_REGEX.fullmatch(candidate):
        return candidate
    return None


def normalize_pakistani_phone(
    value: object,
    *,
    field_name: str = "Phone number",
) -> PhoneValidationResult:
    """Validates and normalizes recognized Pakistani mobile numbers strictly to `+923XXXXXXXXX`."""
    cleaned, err = _precheck_phone_characters(value, field_name=field_name)
    if err or cleaned is None:
        return PhoneValidationResult(is_valid=False, reason=err or f"Invalid {field_name.lower()}.")

    translated = translate_unicode_digits(cleaned)
    digits = "".join(ch for ch in translated if ch.isdigit())
    canonical = _try_normalize_pakistani_digits(
        starts_with_plus=cleaned.startswith("+"),
        digits=digits,
    )
    if canonical is None:
        return PhoneValidationResult(
            is_valid=False,
            reason=(
                "Enter a valid Pakistani mobile number in +923XXXXXXXXX format "
                "(for example +923001234567 or 0300-1234567). Landlines are not accepted."
            ),
        )
    return PhoneValidationResult(
        is_valid=True,
        normalized_phone=canonical,
        reason="Valid Pakistani mobile number.",
    )


def validate_and_normalize_phone(
    value: object,
    *,
    require_pakistani: bool = False,
    field_name: str = "Phone number",
) -> PhoneValidationResult:
    """Validates phone numbers, normalizing Pakistani numbers to `+92XXXXXXXXXX`.

    When `require_pakistani=False`, valid non-Pakistani international E.164 numbers
    (`+` or `00` prefix, 8-15 digits) are also accepted and normalized to `+<digits>`,
    supporting inbound WhatsApp international customers while Pakistani inputs are always
    normalized consistently to `+92` + 10 national digits.
    """
    if require_pakistani:
        return normalize_pakistani_phone(value, field_name=field_name)

    cleaned, err = _precheck_phone_characters(value, field_name=field_name)
    if err or cleaned is None:
        return PhoneValidationResult(is_valid=False, reason=err or f"Invalid {field_name.lower()}.")

    translated = translate_unicode_digits(cleaned)
    digits = "".join(ch for ch in translated if ch.isdigit())
    starts_with_plus = cleaned.startswith("+")

    # If the input uses a Pakistani prefix (+92, 0092, 92) or local 0-prefix, enforce PK rules
    is_pk_candidate = (
        (starts_with_plus and digits.startswith("92"))
        or (not starts_with_plus and (digits.startswith("0092") or digits.startswith("92") or (digits.startswith("0") and not digits.startswith("00"))))
    )
    if is_pk_candidate:
        return normalize_pakistani_phone(value, field_name=field_name)

    # Otherwise allow explicit international E.164 (`+` or `00` + country code)
    if starts_with_plus:
        intl_digits = digits
    elif digits.startswith("00"):
        intl_digits = digits[2:]
    else:
        return normalize_pakistani_phone(value, field_name=field_name)

    if not (8 <= len(intl_digits) <= 15) or intl_digits.startswith("0") or len(set(intl_digits)) <= 1:
        return PhoneValidationResult(
            is_valid=False,
            reason="International phone number must contain 8-15 digits with a valid country code.",
        )

    return PhoneValidationResult(
        is_valid=True,
        normalized_phone=f"+{intl_digits}",
        reason="Valid international phone number.",
    )


def normalize_pakistani_phone_or_raise(value: object, *, field_name: str = "Phone number") -> str:
    """Normalizes a Pakistani phone number to `+92XXXXXXXXXX` or raises ValueError."""
    res = normalize_pakistani_phone(value, field_name=field_name)
    if not res.is_valid or not res.normalized_phone:
        raise ValueError(res.reason)
    return res.normalized_phone


def are_phone_numbers_equivalent(stored: Optional[str], candidate: Optional[str]) -> bool:
    """Checks phone equality, treating legacy local `03...` rows and canonical `+923...` as equal."""
    if stored is None or candidate is None:
        return False
    if stored == candidate:
        return True
    stored_norm = validate_and_normalize_phone(stored, require_pakistani=False)
    cand_norm = validate_and_normalize_phone(candidate, require_pakistani=False)
    return (
        stored_norm.is_valid
        and cand_norm.is_valid
        and stored_norm.normalized_phone is not None
        and stored_norm.normalized_phone == cand_norm.normalized_phone
    )


def normalize_filter_datetime(value: Optional[datetime]) -> Optional[datetime]:
    """Attaches UTC tzinfo to naive filter datetimes and preserves timezone-aware datetimes."""
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def validate_and_normalize_slug(value: Optional[str]) -> Optional[str]:
    """Lowercases, trims, and validates a custom business URL slug."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("Business slug must be a string.")
    cleaned = value.strip().lower()
    if not cleaned:
        return None
    if len(cleaned) < 2:
        raise ValueError("Business slug must be at least 2 characters.")
    if len(cleaned) > 100:
        raise ValueError("Business slug cannot exceed 100 characters.")
    if not SLUG_REGEX.fullmatch(cleaned):
        raise ValueError(
            "Business slug must contain only lowercase alphanumeric characters and hyphens."
        )
    return cleaned


def validate_and_normalize_tags(
    value: Optional[List[str]],
    *,
    max_items: int = MAX_KNOWLEDGE_TAGS,
    max_item_length: int = MAX_KNOWLEDGE_TAG_LENGTH,
) -> List[str]:
    """Normalizes, deduplicates, and bounds knowledge tag lists."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("Tags must be a list of strings.")
    cleaned_tags: List[str] = []
    seen = set()
    for item in value:
        if not isinstance(item, str):
            raise ValueError("Each tag must be a string.")
        cleaned = item.strip()
        if not cleaned:
            continue
        if len(cleaned) > max_item_length:
            raise ValueError(f"Each tag must not exceed {max_item_length} characters.")
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in cleaned):
            raise ValueError("Tags cannot contain control characters.")
        if unicodedata.normalize("NFC", cleaned.lower()) not in seen:
            seen.add(unicodedata.normalize("NFC", cleaned.lower()))
            cleaned_tags.append(cleaned)
    if len(cleaned_tags) > max_items:
        raise ValueError(f"At most {max_items} tags may be assigned to an FAQ entry.")
    return cleaned_tags


def escape_sql_like_pattern(value: str) -> str:
    """Escapes backslash and SQL LIKE wildcard characters (`%`, `_`)."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def build_contains_ilike_pattern(value: str) -> str:
    """Builds an escaped substring ILIKE pattern using backslash as escape char."""
    return f"%{escape_sql_like_pattern(value)}%"


def normalize_search_query(
    value: Optional[str],
    *,
    min_length: int = 1,
    max_length: int = MAX_SEARCH_QUERY_LENGTH,
    allow_empty: bool = False,
) -> Optional[str]:
    """Validates and normalizes owner search text cleanly without allowing control characters."""
    if value is None:
        if allow_empty:
            return None
        raise ValueError("Please enter a search term.")
    if not isinstance(value, str):
        raise ValueError("Search query must be a string.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ValueError("Search query contains unsupported control characters.")

    cleaned = " ".join(value.split())
    if not cleaned:
        if allow_empty:
            return None
        raise ValueError("Please enter a search term.")
    if len(cleaned) < min_length:
        raise ValueError(f"Search query must be at least {min_length} character(s).")
    if len(cleaned) > max_length:
        raise ValueError(f"Search query must not exceed {max_length} characters.")
    return cleaned
