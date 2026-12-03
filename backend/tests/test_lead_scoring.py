"""Unit tests for AgentDesk Phase 8.2 — Lead Qualification and Scoring.

Verifies:
- Deterministic point weights and exact score boundaries (0..3 cold, 4..6 warm, >=7 hot).
- HOT classification override rules (valid contact + explicit intent / callback / urgency).
- No double-counting of explicit buying intent and callback request (+3 max combined).
- Independent email and phone validation; bare `has_contact=True` or malformed contact gets +0.
- Strict signal types, unexpected-field rejection, and blocking AI score/status overrides.
- Idempotent multi-turn signal merging without repeated point stacking.
- Qualification readiness vs casual buying interest (pricing inquiry alone != qualified lead).
- English, Urdu, and Roman Urdu compatibility reusing orchestrator language detection and
  preserving Urdu Unicode intact.
- Deterministic repeatability.
"""

from pydantic import ValidationError
import pytest

from app.models.lead import LeadScore
from app.orchestrator.schemas import LanguageCode
from app.services.lead_scoring import (
    LeadQualificationInput,
    LeadQualificationResult,
    LeadQualificationSignals,
    LeadQualificationStage,
    LeadScoringService,
    MAX_LEAD_POINTS,
    evaluate_lead_qualification,
    lead_scoring_service,
    merge_qualification_signals,
    validate_contact,
)


# ---------------------------------------------------------------------------
# 1. Exact Classification & Boundary Tests (HOT / WARM / COLD)
# ---------------------------------------------------------------------------


def test_cold_classification_boundaries_0_to_3():
    """Total points 0 through 3 classify strictly as 'cold'."""
    # 0 points: all missing
    r0 = evaluate_lead_qualification({"signals": {}})
    assert r0.score == LeadScore.COLD
    assert r0.classification == LeadScore.COLD
    assert r0.total_points == 0
    assert r0.qualification_stage == LeadQualificationStage.UNQUALIFIED

    # 1 point: pricing inquiry alone
    r1 = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(asked_pricing_or_quote=True)
        )
    )
    assert r1.score == LeadScore.COLD
    assert r1.total_points == 1

    # 3 points: name (+1) + clear need (+2)
    r3_need_name = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(has_name=True, has_need=True),
            name="Usman",
            need="Website development",
        )
    )
    assert r3_need_name.score == LeadScore.COLD
    assert r3_need_name.total_points == 3

    # 3 points: valid contact alone (no intent, callback, urgency, need, or pricing)
    r3_contact_only = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(has_contact=True),
            contact="+923001234567",
        )
    )
    assert r3_contact_only.score == LeadScore.COLD
    assert r3_contact_only.total_points == 3

    # 3 points: explicit buy intent alone (no contact)
    r3_intent_only = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(explicit_buy_intent=True)
        )
    )
    assert r3_intent_only.score == LeadScore.COLD
    assert r3_intent_only.total_points == 3


def test_warm_classification_boundaries_4_to_6():
    """Total points 4 through 6 without a HOT trigger classify strictly as 'warm'."""
    # 4 points: need (+2) + urgency (+2)
    r4 = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(has_need=True, urgency_or_timeline=True),
            need="CRM onboarding",
        )
    )
    assert r4.score == LeadScore.WARM
    assert r4.total_points == 4

    # 5 points: valid contact (+3) + pricing (+1) + name (+1) — NO buy intent/callback/urgency
    r5 = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_contact=True,
                asked_pricing_or_quote=True,
                has_name=True,
            ),
            name="Sana",
            contact="sana@example.com",
        )
    )
    assert r5.score == LeadScore.WARM
    assert r5.total_points == 5

    # 6 points: valid contact (+3) + need (+2) + name (+1) — NO buy intent/callback/urgency
    r6 = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_contact=True,
                has_need=True,
                has_name=True,
            ),
            name="Tariq",
            contact="03211234567",
            need="Monthly dental plan",
        )
    )
    assert r6.score == LeadScore.WARM
    assert r6.total_points == 6


def test_hot_classification_points_threshold_and_contact_rules():
    """HOT applies at >=7 points OR valid contact + (buy intent | callback | urgency)."""
    # Score >= 7 without contact: need (2) + explicit_buy_intent (3) + urgency (2) = 7
    r7_no_contact = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_need=True,
                explicit_buy_intent=True,
                urgency_or_timeline=True,
            ),
            need="Enterprise chatbot deployment",
        )
    )
    assert r7_no_contact.total_points == 7
    assert r7_no_contact.score == LeadScore.HOT

    # Valid contact (+3) + explicit_buy_intent (+3) = 6 points -> HOT rule triggers
    r_contact_buy = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_contact=True,
                explicit_buy_intent=True,
            ),
            contact="+923001234567",
        )
    )
    assert r_contact_buy.total_points == 6
    assert r_contact_buy.score == LeadScore.HOT

    # Valid contact (+3) + requested_callback (+3) = 6 points -> HOT rule triggers
    r_contact_callback = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_contact=True,
                requested_callback=True,
            ),
            contact="lead@clinic.pk",
        )
    )
    assert r_contact_callback.total_points == 6
    assert r_contact_callback.score == LeadScore.HOT

    # Valid contact (+3) + urgency_or_timeline (+2) = 5 points -> HOT rule triggers
    r_contact_urgency = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_contact=True,
                urgency_or_timeline=True,
            ),
            contact="03009876543",
        )
    )
    assert r_contact_urgency.total_points == 5
    assert r_contact_urgency.score == LeadScore.HOT

    # Full maximum points: 12/12
    r_max = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_name=True,
                has_contact=True,
                has_need=True,
                explicit_buy_intent=True,
                asked_pricing_or_quote=True,
                requested_callback=True,
                urgency_or_timeline=True,
            ),
            name="Fatima Noor",
            contact="+923331112233",
            need="Clinic WhatsApp automation package",
        )
    )
    assert MAX_LEAD_POINTS == 12
    assert r_max.total_points == 12
    assert r_max.score == LeadScore.HOT


# ---------------------------------------------------------------------------
# 2. Callback + Explicit Buy Intent Non-Double-Counting
# ---------------------------------------------------------------------------


def test_explicit_buy_intent_and_callback_not_double_counted():
    """Strong intent category awards +3 max even when both explicit intent and callback are True."""
    res_buy_only = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(explicit_buy_intent=True)
        )
    )
    res_callback_only = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(requested_callback=True)
        )
    )
    res_both = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                explicit_buy_intent=True,
                requested_callback=True,
            )
        )
    )

    assert res_buy_only.total_points == 3
    assert res_callback_only.total_points == 3
    assert res_both.total_points == 3
    assert res_both.score == LeadScore.COLD
    assert "explicit_buy_intent" in res_both.buying_signals
    assert "requested_callback" in res_both.buying_signals
    strong_item = next(i for i in res_both.breakdown if i.category == "strong_intent")
    assert strong_item.points == 3
    assert "not double-counted" in strong_item.reason


# ---------------------------------------------------------------------------
# 3. Independent Contact Validation Rules
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "valid_value,expected_type",
    [
        ("ayesha@example.com", "email"),
        ("sales+team@clinic.pk", "email"),
        ("+923001234567", "phone"),
        ("+92 300 1234567", "phone"),
        ("0300-1234567", "phone"),
        ("03001234567", "phone"),
        ("+1 (415) 555-2671", "phone"),
        ("۰۳۰۰۱۲۳۴۵۶۷", "phone"),  # Urdu numerals
    ],
)
def test_validate_contact_accepts_valid_emails_and_phones(valid_value, expected_type):
    result = validate_contact(valid_value)
    assert result.is_valid is True
    assert result.contact_type == expected_type
    assert result.original_contact == valid_value.strip()


@pytest.mark.parametrize(
    "invalid_value",
    [
        None,
        "",
        "   ",
        "not-an-email",
        "@example.com",
        "user@",
        "user@domain",
        "user@domain..com",
        "user name@example.com",
        "123",
        "12345",
        "00000000000",
        "abc12345678",
        "call me tomorrow",
        "+92-300-123+45",
        "+92300123456789012345",
        "bad\x00@example.com",
    ],
)
def test_validate_contact_rejects_malformed_values(invalid_value):
    result = validate_contact(invalid_value)
    assert result.is_valid is False
    assert result.contact_type is None


def test_claimed_has_contact_with_missing_or_malformed_contact_earns_zero_and_no_hot_override():
    """AI claiming has_contact=True without a valid email/phone must get 0 contact points."""
    # Missing contact string
    missing_res = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_contact=True,
                explicit_buy_intent=True,
            ),
            contact=None,
        )
    )
    assert missing_res.validated_signals.has_contact is False
    assert missing_res.total_points == 3  # only explicit_buy_intent (+3), +0 for contact
    assert missing_res.score == LeadScore.COLD  # NOT HOT!

    # Malformed phone & malformed email
    for bad_contact in ("12345", "bad@email"):
        bad_res = evaluate_lead_qualification(
            LeadQualificationInput(
                signals=LeadQualificationSignals(
                    has_contact=True,
                    requested_callback=True,
                ),
                contact=bad_contact,
            )
        )
        assert bad_res.contact_validation.is_valid is False
        assert bad_res.validated_signals.has_contact is False
        assert bad_res.total_points == 3
        assert bad_res.score == LeadScore.COLD


# ---------------------------------------------------------------------------
# 4. Strict Validation & Rejection of Unexpected Fields / Overrides
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "field_name",
    [
        "has_name",
        "has_contact",
        "has_need",
        "explicit_buy_intent",
        "asked_pricing_or_quote",
        "requested_callback",
        "urgency_or_timeline",
    ],
)
@pytest.mark.parametrize("bad_value", ["true", "false", 1, 0, None, [], {}])
def test_signal_fields_reject_non_boolean_types(field_name, bad_value):
    with pytest.raises(ValidationError):
        LeadQualificationSignals(**{field_name: bad_value})


@pytest.mark.parametrize(
    "forbidden_payload",
    [
        {"has_name": True, "score": "hot"},
        {"has_name": True, "classification": "hot"},
        {"has_name": True, "status": "qualified"},
        {"has_name": True, "total_points": 12},
        {"has_name": True, "unexpected_flag": True},
    ],
)
def test_signals_and_input_reject_unexpected_fields_and_score_status_overrides(forbidden_payload):
    with pytest.raises(ValidationError):
        LeadQualificationSignals(**forbidden_payload)

    with pytest.raises(ValidationError):
        evaluate_lead_qualification(
            {
                "signals": {"has_name": True},
                **{k: v for k, v in forbidden_payload.items() if k != "has_name"},
            }
        )


# ---------------------------------------------------------------------------
# 5. Preventing Duplicate Signal Points Across Multiple Messages
# ---------------------------------------------------------------------------


def test_duplicate_signals_across_multiple_messages_never_stack_points():
    """Repeated pricing or intent signals across turns only count once."""
    turn1 = LeadQualificationSignals(asked_pricing_or_quote=True)
    turn2 = LeadQualificationSignals(asked_pricing_or_quote=True, has_name=True)
    turn3 = LeadQualificationSignals(
        asked_pricing_or_quote=True,
        has_name=True,
        has_need=True,
    )

    merged = merge_qualification_signals(turn1, turn2, turn3)
    assert merged.asked_pricing_or_quote is True
    assert merged.has_name is True
    assert merged.has_need is True

    result = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=turn3,
            prior_signals=[turn1, turn2],
            name="Bilal",
            need="POS software license",
        )
    )
    # pricing (1) + name (1) + need (2) = 4 (NOT 1+1+1+1+1+2 = 7!)
    assert result.total_points == 4
    assert result.score == LeadScore.WARM


# ---------------------------------------------------------------------------
# 6. Qualification Readiness vs Casual Interest
# ---------------------------------------------------------------------------


def test_distinguishes_buying_interest_from_qualified_capture_ready_lead():
    """A pricing question alone signals interest, not a capture-ready lead."""
    # Case 1: Pricing inquiry only
    pricing_only = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(asked_pricing_or_quote=True)
        )
    )
    assert pricing_only.has_buying_interest is True
    assert pricing_only.has_sufficient_details is False
    assert pricing_only.qualification_stage == LeadQualificationStage.INTEREST_ONLY
    assert pricing_only.score == LeadScore.COLD
    assert "valid_contact" in pricing_only.missing_details

    # Case 2: Pricing inquiry + valid email, but no need or purchase/callback/urgency intent
    pricing_with_email = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                asked_pricing_or_quote=True,
                has_contact=True,
            ),
            contact="curious@example.com",
        )
    )
    assert pricing_with_email.has_buying_interest is True
    assert pricing_with_email.has_sufficient_details is False
    assert pricing_with_email.qualification_stage == LeadQualificationStage.INTEREST_ONLY
    assert pricing_with_email.score == LeadScore.WARM  # 4 points
    assert "need_or_intent" in pricing_with_email.missing_details

    # Case 3: Valid contact + clear need -> sufficient details / capture-ready
    contact_and_need = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_contact=True,
                has_need=True,
            ),
            contact="+923001234567",
            need="Dental implants appointment inquiry",
        )
    )
    assert contact_and_need.has_sufficient_details is True
    assert (
        contact_and_need.qualification_stage
        == LeadQualificationStage.QUALIFIED_FOR_CAPTURE
    )
    assert contact_and_need.score == LeadScore.WARM  # 5 points


# ---------------------------------------------------------------------------
# 7. Multilingual Support (English, Urdu Script, Roman Urdu) & Determinism
# ---------------------------------------------------------------------------


def test_multilingual_english_urdu_roman_urdu_and_unicode_preservation():
    """Reuses orchestrator detect_language and preserves Urdu Unicode intact."""
    # English
    en_res = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_name=True,
                has_contact=True,
                has_need=True,
                explicit_buy_intent=True,
            ),
            name="Zainab Ali",
            contact="zainab@example.com",
            need="I want to subscribe to your monthly clinic package.",
            context_text="I want to purchase your monthly plan today.",
        )
    )
    assert en_res.detected_language == LanguageCode.EN
    assert en_res.score == LeadScore.HOT
    assert en_res.total_points == 9

    # Native Urdu script (must not corrupt Unicode or strip Urdu letters)
    urdu_name = "احمد رضا"
    urdu_need = "مجھے اپنے ریسٹورنٹ کے لیے واٹس ایپ آرڈر سسٹم خریدنا ہے"
    ur_res = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_name=True,
                has_contact=True,
                has_need=True,
                explicit_buy_intent=True,
            ),
            name=f"  {urdu_name}  ",
            contact="۰۳۰۰۱۲۳۴۵۶۷",
            need=f"  {urdu_need}  ",
            context_text="مجھے آج ہی یہ سروس خریدنی ہے، براہ کرم رابطہ کریں۔",
        )
    )
    assert ur_res.detected_language == LanguageCode.UR
    assert ur_res.customer_info.name == urdu_name
    assert ur_res.customer_info.need == urdu_need
    assert ur_res.contact_validation.is_valid is True
    assert ur_res.score == LeadScore.HOT
    assert ur_res.total_points == 9

    # Roman Urdu (reuses orchestrator LanguageCode.MIXED)
    roman_need = "Mujhe apni dukaan ke liye billing software chahiye"
    roman_res = evaluate_lead_qualification(
        LeadQualificationInput(
            signals=LeadQualificationSignals(
                has_name=True,
                has_contact=True,
                has_need=True,
                asked_pricing_or_quote=True,
                requested_callback=True,
            ),
            name="Kamran",
            contact="0321-7654321",
            need=roman_need,
            context_text="Aap mujhe call kar sakte hain? Mujhe price aur package chahiye.",
        )
    )
    assert roman_res.detected_language == LanguageCode.MIXED
    assert roman_res.customer_info.need == roman_need
    assert roman_res.score == LeadScore.HOT
    assert roman_res.total_points == 10


def test_deterministic_repeatability_across_calls():
    """Repeated evaluations with identical inputs produce identical structured results."""
    payload = {
        "signals": {
            "has_name": True,
            "has_contact": True,
            "has_need": True,
            "explicit_buy_intent": True,
            "asked_pricing_or_quote": True,
            "requested_callback": True,
            "urgency_or_timeline": True,
        },
        "name": "Hira",
        "contact": "+923001122334",
        "need": "Full AI customer support suite",
        "context_text": "We need to launch this week.",
    }

    service = LeadScoringService()
    first: LeadQualificationResult = lead_scoring_service.evaluate(payload)
    for _ in range(5):
        again = service.evaluate(payload)
        assert again.model_dump() == first.model_dump()
