"""Redis-backed, HMAC-authenticated exact appointment confirmation binding (Phase 9)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import hmac
import json
import re
from typing import Any, Dict, Literal, Optional, Union
import uuid
from zoneinfo import ZoneInfo

from pydantic import SecretStr
from redis.exceptions import RedisError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import get_settings
from app.core.logging import logger
from app.core.redis import get_redis_client
from app.models.business import WEEKDAY_KEYS
from app.models.message import MessageRole
from app.orchestrator.schemas import LanguageCode
from app.repositories.conversation_repository import conversation_repository

ConfirmationAction = Literal["create", "reschedule", "cancel"]

MIN_BOOKING_CONFIRMATION_SECRET_LENGTH = 32
DEFAULT_BOOKING_PROPOSAL_TTL_SECONDS = 900
BOOKING_PROPOSAL_KEY_PREFIX = "booking_proposal"

_DELETE_IF_MATCH_LUA = """
if redis.call("GET", KEYS[1]) == ARGV[1] then
    return redis.call("DEL", KEYS[1])
else
    return 0
end
"""


class BookingConfirmationError(Exception):
    """Base error for server-side booking confirmation binding."""


class BookingConfirmationUnavailableError(BookingConfirmationError):
    """Raised when Redis or the server HMAC signing secret is unavailable/misconfigured."""


@dataclass(frozen=True)
class PendingProposalSpec:
    """Normalized parameters and optional existing-appointment snapshot for binding."""

    business_id: uuid.UUID
    conversation_id: uuid.UUID
    action: ConfirmationAction
    timezone: str
    customer_name: str
    customer_phone: Optional[str] = None
    customer_email: Optional[str] = None
    scheduled_at_utc: Optional[datetime] = None
    duration_minutes: Optional[int] = None
    service: Optional[str] = None
    appointment_id: Optional[uuid.UUID] = None
    existing_scheduled_at_utc: Optional[datetime] = None
    existing_duration_minutes: Optional[int] = None
    existing_service: Optional[str] = None
    existing_status: Optional[str] = None
    existing_updated_at_utc: Optional[datetime] = None


@dataclass(frozen=True)
class StagedProposalInfo:
    """Non-PII metadata returned after staging or matching a pending booking proposal."""

    proposal_id: str
    action: ConfirmationAction
    timezone: str
    scheduled_at_utc: Optional[str]
    duration_minutes: Optional[int]
    service: Optional[str]
    customer_name: str
    appointment_id: Optional[str]
    existing_scheduled_at_utc: Optional[str]
    existing_duration_minutes: Optional[int]
    existing_service: Optional[str]
    existing_status: Optional[str]
    summary_en: str
    summary_ur: str
    summary_mixed: str


@dataclass(frozen=True)
class ProposalResolutionResult:
    """Outcome of staging, verifying, or atomically consuming a bound proposal."""

    authorized: bool
    status: Literal[
        "consumed",
        "staged",
        "mismatch_restaged",
        "same_turn_blocked",
        "confirmation_rejected",
        "conflicting_details",
        "confirmation_missing",
    ]
    reason: str
    staged_info: Optional[StagedProposalInfo] = None
    verified_message_source: Optional[str] = None


@dataclass(frozen=True)
class CustomerConfirmationResult:
    """Result of validating an actual customer-authored confirmation message."""

    verified: bool
    reason: str
    is_explicit_rejection: bool = False
    is_conflicting_detail: bool = False
    verified_message_source: Optional[str] = None


_NEGATION_OR_REFUSAL_REGEX = re.compile(
    r"(?:"
    r"\b(?:no|nope|nah|don't|do\s+not|not\s+now|not\s+yet|wait|hold\s+on|"
    r"never\s*mind|forget\s+it|maybe|might|unsure|nahi|nahin|mat|abhi\s+nahi|ruk(?:o|ein))\b|"
    r"نہیں|مت|ابھی\s*نہیں"
    r")",
    re.IGNORECASE,
)

_CANCEL_WORD_REGEX = re.compile(
    r"(?:\bcancel\b|منسوخ|کینسل)",
    re.IGNORECASE,
)

_INQUIRY_OR_QUESTION_REGEX = re.compile(
    r"(?:"
    r"\?\s*$|"
    r"^\s*(?:can|could|would|will|is|are|do|does|did|what|when|which|how|check)\b|"
    r"\b(?:is\s+(?:it|that|this|\d{1,2}(?::\d{2})?\s*(?:am|pm)?)\s+available|"
    r"check\s+availab(?:ility|le)|what\s+slots|any\s+slots)\b|"
    r"دستیاب\s+ہے"
    r")",
    re.IGNORECASE,
)

_EXPLICIT_BOOKING_CONFIRM_REGEX = re.compile(
    r"(?:"
    r"\b(?:yes|yeah|yep|yup|sure|confirm(?:ed)?|please\s+confirm|i\s+confirm|"
    r"book\s+it|schedule\s+it|reschedule\s+it|lock\s+it|go\s+ahead|proceed|"
    r"ok\s+(?:book|confirm|schedule|reschedule|go\s+ahead)|"
    r"okay\s+(?:book|confirm|schedule|reschedule|go\s+ahead)|"
    r"that\s+works|sounds\s+good|agreed|i\s+agree|"
    r"ji|jee|haan|han|hanji|ji\s+haan|theek\s+hai|thik\s+hai|bilkul|manzoor|"
    r"confirm\s+kar(?:ein|o|\s+dein)|book\s+kar(?:ein|o|\s+dein)|pakka)\b|"
    r"جی\s*ہاں|جی|ہاں|ٹھیک\s*ہے|بالکل|تصدیق|بک\s*کر(?:\s*دیں|یں)|منظور|پکا"
    r")",
    re.IGNORECASE,
)

_EXPLICIT_CANCEL_CONFIRM_REGEX = re.compile(
    r"(?:"
    r"\b(?:yes|yeah|yep|yup|sure|confirm(?:ed)?|go\s+ahead|proceed|"
    r"cancel\s+(?:it|my\s+(?:appointment|booking)|the\s+(?:appointment|booking))|"
    r"please\s+cancel|yes\s+cancel|"
    r"ji|jee|haan|han|hanji|ji\s+haan|theek\s+hai|thik\s+hai|bilkul|"
    r"cancel\s+kar(?:ein|o|\s+dein))\b|"
    r"منسوخ|کینسل|جی\s*ہاں|جی|ہاں|ٹھیک\s*ہے|تصدیق"
    r")",
    re.IGNORECASE,
)

_EXPLICIT_CLOCK_TIME_REGEX = re.compile(
    r"\b(?P<hour>[01]?\d|2[0-3])(?::(?P<minute>[0-5]\d))?\s*(?P<ampm>am|pm)\b"
    r"|\b(?P<hour24>[01]?\d|2[0-3]):(?P<minute24>[0-5]\d)\b",
    re.IGNORECASE,
)
_EXPLICIT_WEEKDAY_REGEX = re.compile(
    r"\b(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b",
    re.IGNORECASE,
)
_EXPLICIT_ISO_DATE_REGEX = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
_EXPLICIT_DURATION_REGEX = re.compile(
    r"\b(\d{1,4})\s*(?:minutes?|mins?)\b",
    re.IGNORECASE,
)


def _is_real_async_session(db: Any) -> bool:
    return isinstance(db, AsyncSession) and not hasattr(db, "_mock_name")


def _proposal_redis_key(business_id: uuid.UUID, conversation_id: uuid.UUID) -> str:
    return f"{BOOKING_PROPOSAL_KEY_PREFIX}:{business_id}:{conversation_id}"


def _resolve_hmac_secret(secret_override: Optional[Union[str, SecretStr]] = None) -> bytes:
    """Resolves and validates the server-side HMAC confirmation secret; fails closed."""
    raw = (
        secret_override
        if secret_override is not None
        else get_settings().BOOKING_CONFIRMATION_HMAC_SECRET
    )
    if isinstance(raw, SecretStr):
        secret_str = raw.get_secret_value()
    elif isinstance(raw, str):
        secret_str = raw
    else:
        secret_str = ""

    stripped = secret_str.strip()
    if len(stripped) < MIN_BOOKING_CONFIRMATION_SECRET_LENGTH:
        logger.error(
            "BOOKING_CONFIRMATION_HMAC_SECRET is missing or shorter than 32 characters."
        )
        raise BookingConfirmationUnavailableError(
            "Booking confirmation security secret is not configured."
        )
    return stripped.encode("utf-8")


def _resolve_ttl_seconds() -> int:
    ttl = getattr(get_settings(), "BOOKING_PROPOSAL_TTL_SECONDS", DEFAULT_BOOKING_PROPOSAL_TTL_SECONDS)
    if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl <= 0:
        return DEFAULT_BOOKING_PROPOSAL_TTL_SECONDS
    return ttl


def _iso_utc(dt: Optional[datetime]) -> Optional[str]:
    if dt is None:
        return None
    aware = dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    return aware.isoformat()


def _build_canonical_signing_payload(
    *,
    proposal_id: str,
    created_turn_nonce: str,
    spec: PendingProposalSpec,
) -> str:
    """Builds the canonical JSON string authenticated via HMAC-SHA256."""
    existing_snapshot: Optional[Dict[str, Any]] = None
    if spec.action in ("reschedule", "cancel"):
        existing_snapshot = {
            "appointment_id": str(spec.appointment_id) if spec.appointment_id else None,
            "customer_name": spec.customer_name,
            "duration_minutes": spec.existing_duration_minutes,
            "scheduled_at_utc": _iso_utc(spec.existing_scheduled_at_utc),
            "service": spec.existing_service,
            "status": spec.existing_status,
            "updated_at_utc": _iso_utc(spec.existing_updated_at_utc),
        }

    canonical_obj: Dict[str, Any] = {
        "v": 1,
        "action": spec.action,
        "appointment_id": str(spec.appointment_id) if spec.appointment_id else None,
        "business_id": str(spec.business_id),
        "conversation_id": str(spec.conversation_id),
        "created_turn_nonce": created_turn_nonce,
        "customer_email": spec.customer_email,
        "customer_name": spec.customer_name,
        "customer_phone": spec.customer_phone,
        "existing_snapshot": existing_snapshot,
        "proposal_id": proposal_id,
        "proposed_duration_minutes": spec.duration_minutes if spec.action != "cancel" else None,
        "proposed_scheduled_at_utc": (
            _iso_utc(spec.scheduled_at_utc) if spec.action != "cancel" else None
        ),
        "proposed_service": spec.service if spec.action == "create" else None,
    }
    return json.dumps(canonical_obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _compute_proposal_hmac(secret: bytes, canonical_payload: str) -> str:
    return hmac.new(secret, canonical_payload.encode("utf-8"), hashlib.sha256).hexdigest()


def _format_local_slot(dt_utc: Optional[datetime], tz_name: str) -> str:
    if dt_utc is None:
        return "N/A"
    aware = dt_utc.replace(tzinfo=timezone.utc) if dt_utc.tzinfo is None else dt_utc.astimezone(timezone.utc)
    local_dt = aware.astimezone(ZoneInfo(tz_name))
    return f"{local_dt.strftime('%A, %Y-%m-%d at %I:%M %p')} ({tz_name})"


def build_server_proposal_summaries(spec: PendingProposalSpec) -> tuple[str, str, str]:
    """Generates server-authored EN/UR/MIXED proposal summaries without customer phone/email PII."""
    proposed_str = _format_local_slot(spec.scheduled_at_utc, spec.timezone)
    existing_str = _format_local_slot(spec.existing_scheduled_at_utc, spec.timezone)
    service_part_en = f", Service: {spec.service}" if spec.service else ""
    existing_service_en = f", Service: {spec.existing_service}" if spec.existing_service else ""

    if spec.action == "create":
        en = (
            f"Please reply 'Yes' or 'Confirm' to confirm booking this appointment: "
            f"{proposed_str}, Duration: {spec.duration_minutes} minutes"
            f"{service_part_en}, Name: {spec.customer_name}. "
            f"(If you want any changes, reply with the updated details.)"
        )
        ur = (
            f"اس اپائنٹمنٹ کی تصدیق کے لیے براہ کرم 'جی ہاں' یا 'تصدیق' لکھیں: "
            f"{proposed_str}، دورانیہ: {spec.duration_minutes} منٹ"
            f"{('، سروس: ' + spec.service) if spec.service else ''}، نام: {spec.customer_name}۔"
        )
        mixed = (
            f"Is appointment ko confirm karne ke liye 'Yes' ya 'Confirm' likhein: "
            f"{proposed_str}, Duration: {spec.duration_minutes} minutes"
            f"{service_part_en}, Name: {spec.customer_name}."
        )
        return en, ur, mixed

    if spec.action == "reschedule":
        en = (
            f"Please reply 'Yes' or 'Confirm' to reschedule appointment {spec.appointment_id} "
            f"from {existing_str} ({spec.existing_duration_minutes} minutes{existing_service_en}, "
            f"Status: {spec.existing_status}) to {proposed_str} ({spec.duration_minutes} minutes)."
        )
        ur = (
            f"اپائنٹمنٹ {spec.appointment_id} کو {existing_str} ({spec.existing_duration_minutes} منٹ، "
            f"اسٹیٹس: {spec.existing_status}) سے {proposed_str} ({spec.duration_minutes} منٹ) پر "
            f"ری شیڈول کرنے کی تصدیق کے لیے 'جی ہاں' یا 'تصدیق' لکھیں۔"
        )
        mixed = (
            f"Appointment {spec.appointment_id} ko {existing_str} ({spec.existing_duration_minutes} mins) se "
            f"{proposed_str} ({spec.duration_minutes} mins) par reschedule karne ke liye 'Yes' ya 'Confirm' likhein."
        )
        return en, ur, mixed

    # Cancel
    en = (
        f"Please reply 'Yes' or 'Confirm cancellation' to cancel appointment {spec.appointment_id}: "
        f"{existing_str} ({spec.existing_duration_minutes} minutes{existing_service_en}, "
        f"Status: {spec.existing_status}, Name: {spec.customer_name})."
    )
    ur = (
        f"اپائنٹمنٹ {spec.appointment_id} ({existing_str}، {spec.existing_duration_minutes} منٹ، "
        f"اسٹیٹس: {spec.existing_status}) منسوخ کرنے کی تصدیق کے لیے 'جی ہاں' یا 'منسوخ کریں' لکھیں۔"
    )
    mixed = (
        f"Appointment {spec.appointment_id} ({existing_str}, {spec.existing_duration_minutes} mins) "
        f"cancel karne ki tasdeeq ke liye 'Yes' ya 'Cancel it' likhein."
    )
    return en, ur, mixed


def build_staged_proposal_info(proposal_id: str, spec: PendingProposalSpec) -> StagedProposalInfo:
    en, ur, mixed = build_server_proposal_summaries(spec)
    return StagedProposalInfo(
        proposal_id=proposal_id,
        action=spec.action,
        timezone=spec.timezone,
        scheduled_at_utc=_iso_utc(spec.scheduled_at_utc),
        duration_minutes=spec.duration_minutes,
        service=spec.service,
        customer_name=spec.customer_name,
        appointment_id=str(spec.appointment_id) if spec.appointment_id else None,
        existing_scheduled_at_utc=_iso_utc(spec.existing_scheduled_at_utc),
        existing_duration_minutes=spec.existing_duration_minutes,
        existing_service=spec.existing_service,
        existing_status=spec.existing_status,
        summary_en=en,
        summary_ur=ur,
        summary_mixed=mixed,
    )


def format_proposal_prompt_for_language(
    info: Union[StagedProposalInfo, Dict[str, Any]],
    language: LanguageCode,
) -> str:
    if isinstance(info, dict):
        en = str(info.get("summary_en") or "")
        ur = str(info.get("summary_ur") or en)
        mixed = str(info.get("summary_mixed") or en)
    else:
        en = info.summary_en
        ur = info.summary_ur
        mixed = info.summary_mixed

    if language == LanguageCode.UR:
        return ur
    if language == LanguageCode.MIXED:
        return mixed
    return en


def _parse_explicit_times_hm(text: str) -> list[tuple[int, int]]:
    parsed: list[tuple[int, int]] = []
    for m in _EXPLICIT_CLOCK_TIME_REGEX.finditer(text):
        if m.group("ampm"):
            hour = int(m.group("hour"))
            minute = int(m.group("minute") or 0)
            ampm = m.group("ampm").lower()
            if ampm == "pm" and hour != 12:
                hour += 12
            elif ampm == "am" and hour == 12:
                hour = 0
            parsed.append((hour, minute))
        elif m.group("hour24") is not None:
            hour = int(m.group("hour24"))
            minute = int(m.group("minute24"))
            parsed.append((hour, minute))
    return parsed


def _has_conflicting_customer_details(
    *,
    customer_message: str,
    action: ConfirmationAction,
    tz_name: str,
    target_dt_utc: Optional[datetime],
    target_duration: Optional[int],
    existing_dt_utc: Optional[datetime] = None,
) -> bool:
    """Detects when a customer message states dates, times, weekdays, or durations conflicting with the staged proposal."""
    if target_dt_utc is None:
        return False

    tz = ZoneInfo(tz_name)
    target_local = target_dt_utc.astimezone(tz)
    allowed_hm = {(target_local.hour, target_local.minute)}
    allowed_weekdays = {WEEKDAY_KEYS[target_local.weekday()]}
    allowed_dates = {target_local.date().isoformat()}

    if action == "reschedule" and existing_dt_utc is not None:
        existing_local = existing_dt_utc.astimezone(tz)
        allowed_hm.add((existing_local.hour, existing_local.minute))
        allowed_weekdays.add(WEEKDAY_KEYS[existing_local.weekday()])
        allowed_dates.add(existing_local.date().isoformat())

    mentioned_times = _parse_explicit_times_hm(customer_message)
    if any(hm not in allowed_hm for hm in mentioned_times):
        return True

    mentioned_weekdays = [w.lower() for w in _EXPLICIT_WEEKDAY_REGEX.findall(customer_message)]
    if any(w not in allowed_weekdays for w in mentioned_weekdays):
        return True

    mentioned_dates = _EXPLICIT_ISO_DATE_REGEX.findall(customer_message)
    if any(d not in allowed_dates for d in mentioned_dates):
        return True

    if target_duration is not None:
        mentioned_durations = [int(d) for d in _EXPLICIT_DURATION_REGEX.findall(customer_message)]
        if any(d != target_duration for d in mentioned_durations):
            return True

    return False


async def _resolve_authoritative_user_message(
    *,
    db: Any,
    business_id: uuid.UUID,
    conversation_id: uuid.UUID,
    latest_user_message: Optional[str],
) -> tuple[Optional[str], Optional[str]]:
    """Resolves latest actual customer ('user') text without ever trusting assistant messages."""
    cleaned_ctx = latest_user_message.strip() if isinstance(latest_user_message, str) else ""

    if _is_real_async_session(db):
        recent = await conversation_repository.get_recent_messages(
            db,
            business_id=business_id,
            conversation_id=conversation_id,
            limit=20,
        )
        db_user_msgs = [
            m.content.strip()
            for m in recent
            if getattr(m, "role", None) == MessageRole.USER.value
            and isinstance(getattr(m, "content", None), str)
            and m.content.strip()
        ]
        if db_user_msgs:
            latest_db_user = db_user_msgs[-1]
            if cleaned_ctx and cleaned_ctx != latest_db_user:
                return cleaned_ctx, "turn_input_user_message"
            return latest_db_user, "persisted_user_message"

    if cleaned_ctx:
        return cleaned_ctx, "turn_input_user_message"

    return None, None


async def verify_customer_booking_confirmation(
    *,
    db: Any,
    business_id: uuid.UUID,
    conversation_id: Optional[uuid.UUID],
    action: ConfirmationAction,
    latest_user_message: Optional[str],
    llm_confirmed_flag: bool,
    tz_name: str = "Asia/Karachi",
    target_dt_utc: Optional[datetime] = None,
    target_duration: Optional[int] = None,
    existing_dt_utc: Optional[datetime] = None,
) -> CustomerConfirmationResult:
    """Verifies explicit customer confirmation text without trusting LLM flags or assistant messages."""
    if conversation_id is None:
        return CustomerConfirmationResult(
            verified=False,
            reason="A verified conversation is required before confirming an appointment action.",
        )

    customer_message, source = await _resolve_authoritative_user_message(
        db=db,
        business_id=business_id,
        conversation_id=conversation_id,
        latest_user_message=latest_user_message,
    )
    if not customer_message:
        return CustomerConfirmationResult(
            verified=False,
            reason="No verified customer confirmation message was found for this turn.",
        )

    if _NEGATION_OR_REFUSAL_REGEX.search(customer_message):
        return CustomerConfirmationResult(
            verified=False,
            reason="Customer declined or paused the pending appointment proposal.",
            is_explicit_rejection=True,
            verified_message_source=source,
        )

    if action in ("create", "reschedule") and _CANCEL_WORD_REGEX.search(customer_message):
        return CustomerConfirmationResult(
            verified=False,
            reason="Customer requested cancellation instead of confirming the pending proposal.",
            is_explicit_rejection=True,
            verified_message_source=source,
        )

    if llm_confirmed_flag is not True:
        return CustomerConfirmationResult(
            verified=False,
            reason="Explicit customer confirmation is required before modifying appointments.",
            verified_message_source=source,
        )

    if _INQUIRY_OR_QUESTION_REGEX.search(customer_message):
        return CustomerConfirmationResult(
            verified=False,
            reason="Customer message is a question or inquiry rather than explicit confirmation.",
            verified_message_source=source,
        )

    confirm_regex = (
        _EXPLICIT_CANCEL_CONFIRM_REGEX
        if action == "cancel"
        else _EXPLICIT_BOOKING_CONFIRM_REGEX
    )
    if not confirm_regex.search(customer_message):
        return CustomerConfirmationResult(
            verified=False,
            reason="Customer has not explicitly confirmed the exact appointment proposal yet.",
            verified_message_source=source,
        )

    if _has_conflicting_customer_details(
        customer_message=customer_message,
        action=action,
        tz_name=tz_name,
        target_dt_utc=target_dt_utc,
        target_duration=target_duration,
        existing_dt_utc=existing_dt_utc,
    ):
        return CustomerConfirmationResult(
            verified=False,
            reason="Customer message specifies different date, time, or duration details than the pending proposal.",
            is_conflicting_detail=True,
            verified_message_source=source,
        )

    return CustomerConfirmationResult(
        verified=True,
        reason="Explicit customer confirmation verified against customer message.",
        verified_message_source=source,
    )


class BookingProposalStore:
    """Manages Redis-backed, HMAC-authenticated pending booking proposals."""

    def __init__(
        self,
        *,
        redis_client: Optional[Any] = None,
        secret_override: Optional[Union[str, SecretStr]] = None,
    ) -> None:
        self._redis_client = redis_client
        self._secret_override = secret_override

    def _get_redis(self) -> Any:
        client = self._redis_client if self._redis_client is not None else get_redis_client()
        if client is None:
            raise BookingConfirmationUnavailableError("Redis client is not available.")
        return client

    async def _delete_exact_or_key(
        self,
        *,
        redis: Any,
        key: str,
        raw_expected: Optional[str],
    ) -> None:
        if raw_expected is None:
            await redis.delete(key)
            return
        try:
            await redis.eval(_DELETE_IF_MATCH_LUA, 1, key, raw_expected)
        except Exception:
            await redis.delete(key)

    async def invalidate_if_customer_rejects(
        self,
        *,
        business_id: uuid.UUID,
        conversation_id: Optional[uuid.UUID],
        customer_message: Optional[str],
    ) -> bool:
        """Clears any staged proposal when the customer rejects or cancels."""
        if conversation_id is None or not isinstance(customer_message, str) or not customer_message.strip():
            return False

        key = _proposal_redis_key(business_id, conversation_id)
        try:
            redis = self._get_redis()
            raw = await redis.get(key)
        except (RedisError, OSError, TimeoutError, BookingConfirmationUnavailableError):
            return False

        if not raw:
            return False

        try:
            parsed = json.loads(raw)
            pending_action = parsed.get("action")
        except Exception:
            await redis.delete(key)
            return True

        rejected = bool(_NEGATION_OR_REFUSAL_REGEX.search(customer_message))
        if pending_action in ("create", "reschedule") and _CANCEL_WORD_REGEX.search(customer_message):
            rejected = True

        if rejected:
            await self._delete_exact_or_key(redis=redis, key=key, raw_expected=raw)
            return True
        return False

    async def invalidate_proposal(
        self,
        *,
        business_id: uuid.UUID,
        conversation_id: Optional[uuid.UUID],
    ) -> None:
        if conversation_id is None:
            return
        try:
            redis = self._get_redis()
            await redis.delete(_proposal_redis_key(business_id, conversation_id))
        except (RedisError, OSError, TimeoutError, BookingConfirmationUnavailableError) as exc:
            logger.warning(f"Failed invalidating booking proposal in Redis ({type(exc).__name__}).")
            raise BookingConfirmationUnavailableError(
                "Confirmation state service is temporarily unavailable."
            ) from exc

    async def stage_proposal(
        self,
        *,
        spec: PendingProposalSpec,
        created_turn_nonce: str,
    ) -> StagedProposalInfo:
        """Stores a minimal HMAC-authenticated pending proposal envelope in Redis with 15-minute TTL."""
        if not created_turn_nonce or not isinstance(created_turn_nonce, str):
            raise BookingConfirmationUnavailableError("A valid server turn nonce is required.")

        secret = _resolve_hmac_secret(self._secret_override)
        ttl_seconds = _resolve_ttl_seconds()
        proposal_id = str(uuid.uuid4())
        canonical_payload = _build_canonical_signing_payload(
            proposal_id=proposal_id,
            created_turn_nonce=created_turn_nonce,
            spec=spec,
        )
        signature = _compute_proposal_hmac(secret, canonical_payload)
        staged_info = build_staged_proposal_info(proposal_id, spec)

        redis_record = {
            "v": 1,
            "proposal_id": proposal_id,
            "action": spec.action,
            "created_turn_nonce": created_turn_nonce,
            "hmac": signature,
        }
        key = _proposal_redis_key(spec.business_id, spec.conversation_id)
        try:
            redis = self._get_redis()
            await redis.set(key, json.dumps(redis_record, separators=(",", ":")), ex=ttl_seconds)
        except (RedisError, OSError, TimeoutError, TypeError, ValueError) as exc:
            logger.error(f"Redis failure staging booking proposal ({type(exc).__name__}).")
            raise BookingConfirmationUnavailableError(
                "Confirmation service is temporarily unavailable. Please try again shortly."
            ) from exc

        return staged_info

    async def verify_and_consume_or_stage(
        self,
        *,
        db: Any,
        spec: PendingProposalSpec,
        current_turn_nonce: Optional[str],
        latest_user_message: Optional[str],
        llm_confirmed_flag: bool,
    ) -> ProposalResolutionResult:
        """Verifies a prior-turn HMAC-authenticated proposal + customer consent, or stages a new one.

        Security guarantees:
        - Rejects missing/weak HMAC secret or Redis outage (fail closed).
        - Rejects same-turn self-confirmation (`created_turn_nonce == current_turn_nonce`).
        - Authenticates all bound fields + existing appointment snapshot via HMAC-SHA256.
        - Invalidates mismatched proposals immediately and stages the updated proposal for fresh approval.
        - Atomically deletes (consumes) the Redis proposal before DB mutation; never restores on DB failure.
        """
        secret = _resolve_hmac_secret(self._secret_override)
        key = _proposal_redis_key(spec.business_id, spec.conversation_id)

        try:
            redis = self._get_redis()
            raw_record = await redis.get(key)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.error(f"Redis unavailable reading pending booking proposal ({type(exc).__name__}).")
            raise BookingConfirmationUnavailableError(
                "Confirmation service is temporarily unavailable. Please try again shortly."
            ) from exc

        effective_nonce = current_turn_nonce or uuid.uuid4().hex

        if not raw_record:
            staged = await self.stage_proposal(spec=spec, created_turn_nonce=effective_nonce)
            return ProposalResolutionResult(
                authorized=False,
                status="staged",
                reason=(
                    "No prior customer-approved proposal exists for these details. "
                    "Present the pending proposal summary and ask the customer to confirm."
                ),
                staged_info=staged,
            )

        try:
            stored = json.loads(raw_record)
            stored_proposal_id = str(stored["proposal_id"])
            stored_turn_nonce = str(stored["created_turn_nonce"])
            stored_action = str(stored["action"])
            stored_hmac = str(stored["hmac"])
        except Exception:
            await self._delete_exact_or_key(redis=redis, key=key, raw_expected=raw_record)
            staged = await self.stage_proposal(spec=spec, created_turn_nonce=effective_nonce)
            return ProposalResolutionResult(
                authorized=False,
                status="mismatch_restaged",
                reason="Previous pending proposal was invalid and has been replaced; fresh customer confirmation is required.",
                staged_info=staged,
            )

        # Compute expected HMAC using stored proposal_id + created_turn_nonce and live verified fields
        expected_canonical = _build_canonical_signing_payload(
            proposal_id=stored_proposal_id,
            created_turn_nonce=stored_turn_nonce,
            spec=spec,
        )
        expected_hmac = _compute_proposal_hmac(secret, expected_canonical)
        hmac_valid = (
            stored_action == spec.action
            and len(stored_hmac) == 64
            and hmac.compare_digest(expected_hmac, stored_hmac)
        )

        # Block same-turn double tool call regardless of matching or altered args
        if current_turn_nonce and stored_turn_nonce == current_turn_nonce:
            if not hmac_valid:
                staged = await self.stage_proposal(spec=spec, created_turn_nonce=effective_nonce)
                return ProposalResolutionResult(
                    authorized=False,
                    status="same_turn_blocked",
                    reason="Appointment confirmation cannot occur in the same turn the proposal was created or modified.",
                    staged_info=staged,
                )
            existing_staged = build_staged_proposal_info(stored_proposal_id, spec)
            return ProposalResolutionResult(
                authorized=False,
                status="same_turn_blocked",
                reason="Appointment confirmation cannot occur in the same turn the proposal was created.",
                staged_info=existing_staged,
            )

        # If ANY detail changed (slot, duration, service, customer, phone/email, action, or existing DB snapshot)
        if not hmac_valid:
            await self._delete_exact_or_key(redis=redis, key=key, raw_expected=raw_record)
            staged = await self.stage_proposal(spec=spec, created_turn_nonce=effective_nonce)
            return ProposalResolutionResult(
                authorized=False,
                status="mismatch_restaged",
                reason=(
                    "Proposed or existing appointment details changed since the previous proposal; "
                    "previous approval was invalidated and fresh customer confirmation is required."
                ),
                staged_info=staged,
            )

        # Verify actual customer message in subsequent turn
        target_dt_for_msg = (
            spec.existing_scheduled_at_utc if spec.action == "cancel" else spec.scheduled_at_utc
        )
        target_dur_for_msg = (
            spec.existing_duration_minutes if spec.action == "cancel" else spec.duration_minutes
        )
        msg_check = await verify_customer_booking_confirmation(
            db=db,
            business_id=spec.business_id,
            conversation_id=spec.conversation_id,
            action=spec.action,
            latest_user_message=latest_user_message,
            llm_confirmed_flag=llm_confirmed_flag,
            tz_name=spec.timezone,
            target_dt_utc=target_dt_for_msg,
            target_duration=target_dur_for_msg,
            existing_dt_utc=spec.existing_scheduled_at_utc,
        )

        if not msg_check.verified:
            if msg_check.is_explicit_rejection or msg_check.is_conflicting_detail:
                await self._delete_exact_or_key(redis=redis, key=key, raw_expected=raw_record)
                return ProposalResolutionResult(
                    authorized=False,
                    status=(
                        "conflicting_details"
                        if msg_check.is_conflicting_detail
                        else "confirmation_rejected"
                    ),
                    reason=msg_check.reason,
                    staged_info=None,
                    verified_message_source=msg_check.verified_message_source,
                )

            existing_staged = build_staged_proposal_info(stored_proposal_id, spec)
            return ProposalResolutionResult(
                authorized=False,
                status="confirmation_missing",
                reason=msg_check.reason,
                staged_info=existing_staged,
                verified_message_source=msg_check.verified_message_source,
            )

        # Atomic single-use consumption BEFORE database mutation (never restored on failure)
        try:
            consumed = await redis.eval(_DELETE_IF_MATCH_LUA, 1, key, raw_record)
        except (RedisError, OSError, TimeoutError) as exc:
            logger.error(f"Redis failure consuming booking proposal ({type(exc).__name__}).")
            raise BookingConfirmationUnavailableError(
                "Confirmation service is temporarily unavailable. Please try again shortly."
            ) from exc

        if int(consumed or 0) != 1:
            return ProposalResolutionResult(
                authorized=False,
                status="confirmation_missing",
                reason="Pending appointment proposal has expired or was already consumed.",
                verified_message_source=msg_check.verified_message_source,
            )

        return ProposalResolutionResult(
            authorized=True,
            status="consumed",
            reason="HMAC proposal and explicit customer confirmation verified and atomically consumed.",
            verified_message_source=msg_check.verified_message_source,
        )


booking_proposal_store = BookingProposalStore()

__all__ = [
    "BOOKING_PROPOSAL_KEY_PREFIX",
    "BookingConfirmationError",
    "BookingConfirmationUnavailableError",
    "BookingProposalStore",
    "ConfirmationAction",
    "CustomerConfirmationResult",
    "DEFAULT_BOOKING_PROPOSAL_TTL_SECONDS",
    "MIN_BOOKING_CONFIRMATION_SECRET_LENGTH",
    "PendingProposalSpec",
    "ProposalResolutionResult",
    "StagedProposalInfo",
    "booking_proposal_store",
    "build_server_proposal_summaries",
    "build_staged_proposal_info",
    "format_proposal_prompt_for_language",
    "verify_customer_booking_confirmation",
]
