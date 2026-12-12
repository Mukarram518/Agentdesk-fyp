"""Deterministic keyword and rule-based intent routing for the AI Orchestrator."""

import re
from typing import Optional, Sequence

from app.agents.base import BaseAgent
from app.agents.registry import AgentRegistry, default_agent_registry
from app.orchestrator.schemas import (
    AgentConfig,
    AgentType,
    ChannelType,
    IntentType,
)
from app.providers.llm.schemas import ChatMessage, MessageRole


# 0. Knowledge Search Directive Patterns
# Directives targeting knowledge base or uploaded document search route to FAQ/Chat,
# preventing meta-instructions containing quoted price/cost terms from triggering Lead intent.
KNOWLEDGE_SEARCH_DIRECTIVE_REGEX = re.compile(
    r"\b(?:"
    r"knowledge\s+search\s+tool|"
    r"search_knowledge|"
    r"search\s+(?:the\s+)?knowledge\s*base|"
    r"search\s+(?:the\s+|in\s+(?:the\s+)?)?(?:uploaded|attached)\s+(?:pdf|doc|docx|file|document)s?|"
    r"search\s+(?:the\s+)?(?:uploaded\s+)?pdf\s+for|"
    r"use\s+(?:the\s+)?(?:knowledge\s+search(?:\s+tool)?|search\s+tool)|"
    r"(?:look\s*up|find|retrieve)\s+(?:in|from)\s+(?:the\s+)?(?:knowledge\s*base|uploaded|attached|document|pdf)"
    r")\b",
    re.IGNORECASE,
)

# 1. Lead / Buying Intent Patterns (English, Roman Urdu, Native Urdu)
# Checked before appointment so fee/cost/callback inquiries (e.g., 'consultation fee', 'call me') route to Lead
LEAD_REGEX = re.compile(
    r"\b(?:"
    # English buying & pricing
    r"buy|buying|purchase|purchasing|price|pricing|cost|costs|package|packages|quote|quotation|hire|order|ordering|fee|fees|charges|rate|rates|"
    r"how\s+much|"
    r"interested\s+in\s+(?:buying|purchasing|ordering|getting|signing\s+up|your\s+(?:services?|products?|packages?|plans?)|this)|"
    # English explicit contact, callback, reach-out & follow-up forwarding requests
    r"please\s+contact\s+me|(?:have\s+(?:someone|the\s+team|your\s+team|the\s+shop|staff)\s+)?contact\s+me|"
    r"reach\s+out(?:\s+to\s+me)?|get\s+in\s+touch(?:\s+with\s+me)?|follow\s+up(?:\s+with\s+me)?|"
    r"call\s+me(?:\s+back)?|call\s+back|"
    r"forward\s+my\s+(?:email|e-mail|phone|number|contact(?:\s+(?:details|info|information))?|details|info|information|inquiry|enquiry|request|message)|"
    r"(?:pass\s+(?:along\s+|on\s+)?|share\s+)my\s+(?:email|e-mail|phone|number|contact(?:\s+(?:details|info|information))?|details|inquiry|enquiry|request)|"
    # Roman Urdu
    r"kharidna|kharidne|kharid|keemat|qimat|dam|daam|"
    r"price\s+kya|cost\s+kitni|charges\s+kya|fee\s+kitni|fees\s+kitni|rate\s+kya|"
    r"rabta\s+(?:karein|karen|karna|karo|kijiye)|mujhse\s+rabta|mujhe\s+(?:call|contact)"
    r")\b|"
    # Native Urdu script
    r"[\u0600-\u06FF]*(?:خریدنا|خریداری|قیمت|قیمتیں|نرخ|پیکیج|پیکج|پیکیجز|چارجز|فیس|آرڈر)[\u0600-\u06FF]*|"
    r"مجھ\s*سے\s*رابطہ|مجھے\s*کال\s*کریں|رابطہ\s*کریں",
    re.IGNORECASE,
)

# 2. Appointment Patterns (English, Roman Urdu, Native Urdu)
# Standalone 'book' removed to prevent false positives with nouns (e.g. 'Zain Book Shop', 'textbook')
APPOINTMENT_REGEX = re.compile(
    r"\b(?:"
    # English
    r"appointment|appointments|booking|bookings|schedule|scheduling|consultation|consultations|meeting|meetings|slot|slots|reschedule|reserve|reservation|reservations|"
    r"book\s+(?:an?\s+)?(?:appointment|meeting|consultation|session|slot|call|table|visit)|"
    r"book\s+(?:for|on|at|now|today|online|in)|"
    r"(?:i\s+)?(?:want|need|like|wish)\s+to\s+book|"
    r"(?:can|could|may)\s+i\s+book|"
    r"how\s+to\s+book|"
    r"reserve\s+(?:an?\s+)?(?:slot|appointment|table|seat)|"
    # Roman Urdu
    r"mulaqat|mulaqaat|rabta karna|waqt chahiye|time chahiye|"
    # Common collocations like 'book karwana', 'book kar dein', 'mil sakti hai'
    r"book\s+(?:karwa|karna|karein|karen|karwana|kar\s*(?:dein|den|do))|"
    r"mil\s+(?:sakti|sakta|sakte)\s+hai|"
    r"available\s+hai"
    r")\b|"
    # Native Urdu script
    r"[\u0600-\u06FF]*(?:اپائنٹمنٹ|بکنگ|مشاورت|میٹنگ|شیڈول|ملاقات|ریزرویشن|سلاٹ|سلاٹس|دستیاب)[\u0600-\u06FF]*",
    re.IGNORECASE,
)

# 3. Informational / FAQ Patterns (English, Roman Urdu, Native Urdu)
# Focused on business domain concepts, omitting standalone conversational interrogatives
FAQ_REGEX = re.compile(
    r"\b(?:"
    # English
    r"hours|timings|timing|open|opening|close|closing|closed|location|located|address|services|service|policy|policies|refund|refunds|support|information|info|details|where|when|clinic|office|company|"
    # Roman Urdu
    r"kab|kahan|kaha|kidhar|khulta|khulti|khulte|auqat|waqt|pata|rabta|madad|maloomat|daftar|clinic"
    r")\b|"
    # Native Urdu script
    r"[\u0600-\u06FF]*(?:کہاں|کب|کیوں|اوقات|وقت|کھلتا|کھلتی|بند|پتہ|خدمات|رابطہ|مدد|معلومات|پالیسی|دفتر|کلینک|کمپنی)[\u0600-\u06FF]*",
    re.IGNORECASE,
)

# 4. General Conversation / Pleasantry Patterns (English, Roman Urdu, Native Urdu)
GENERAL_REGEX = re.compile(
    r"\b(?:"
    # English
    r"hello|hi|hey|greetings|good\s+morning|good\s+afternoon|good\s+evening|how\s+are\s+you|thank\s+you|thanks|bye|goodbye|"
    # Roman Urdu
    r"salam|assalam|assalamu|walaikum|kya\s+haal|kaise\s+ho|kese\s+ho|kaise\s+hain|kese\s+hain|shukriya|shukria|mehrbani|khuda\s+hafiz|allah\s+hafiz"
    r")\b|"
    # Native Urdu script
    r"[\u0600-\u06FF]*(?:سلام|السلام|وعلیکم|کیسے\s+ہیں|کیا\s+حال|شکریہ|مہربانی|اللہ\s+حافظ|خدا\s+حافظ)[\u0600-\u06FF]*",
    re.IGNORECASE,
)


def detect_intent(message: str) -> IntentType:
    """Deterministically detects customer intent from input message.

    Priority hierarchy:
    1. KNOWLEDGE SEARCH (Directives targeting knowledge base / uploaded docs route to FAQ)
    2. LEAD (Buying intent, pricing inquiries, package questions, fees)
    3. APPOINTMENT (Explicit booking, meeting, or scheduling requests)
    4. FAQ (Informational inquiries about business, hours, services)
    5. GENERAL (Greetings, polite pleasantries, gratitude, farewells)
    6. UNKNOWN (Unmatched, ambiguous, or empty input)
    """
    cleaned = message.strip()
    if not cleaned:
        return IntentType.UNKNOWN

    # Priority 1: Explicit Knowledge Search Directives
    # Directives targeting knowledge retrieval route to FAQ (which resolves to ChatAgent)
    # even when search terms contain pricing or purchasing keywords.
    if KNOWLEDGE_SEARCH_DIRECTIVE_REGEX.search(cleaned):
        return IntentType.FAQ

    # Priority 2: Buying / Lead Intent (takes precedence on fee/pricing inquiries)
    if LEAD_REGEX.search(cleaned):
        return IntentType.LEAD

    # Priority 3: Appointment & Booking Intent
    if APPOINTMENT_REGEX.search(cleaned):
        return IntentType.APPOINTMENT

    # Priority 4: Informational / FAQ Intent
    if FAQ_REGEX.search(cleaned):
        return IntentType.FAQ

    # Priority 5: General Greeting & Pleasantry Intent
    if GENERAL_REGEX.search(cleaned):
        return IntentType.GENERAL

    # Priority 6: Fallback to Unknown Intent
    return IntentType.UNKNOWN


_PENDING_BOOKING_ASSISTANT_CUE_REGEX = re.compile(
    r"(?:"
    r"appointment|booking|slot|slots|availab|reschedule|cancel|"
    r"preferred\s+(?:date|time|slot)|which\s+(?:day|time|slot)|would\s+you\s+like\s+to\s+(?:book|confirm|reschedule|cancel)|"
    r"confirm\s+(?:the|your|this)|share\s+(?:your\s+)?(?:name|phone|email)|"
    r"اپائنٹمنٹ|بکنگ|سلاٹ|دستیاب|تصدیق|منسوخ"
    r")",
    re.IGNORECASE,
)

_FINALIZED_BOOKING_ASSISTANT_REGEX = re.compile(
    r"(?:"
    r"\b(?:your\s+)?(?:appointment|booking)\s+(?:has\s+been|is\s+(?:now\s+)?)"
    r"(?:confirmed|booked|scheduled|rescheduled|cancelled)\b|"
    r"\baap\s+ki\s+appointment\b.*?\b(?:confirm|book|reschedule|cancel)\s+ho\s+gayi\b|"
    r"(?:اپائنٹمنٹ|بکنگ).*?(?:کنفرم|بک|تصدیق|ری\s*شیڈول|منسوخ)\s*(?:ہو\s*(?:گئی|گیا)|کر\s*دی\s*گئی)"
    r")",
    re.IGNORECASE,
)

_BOOKING_FOLLOWUP_REPLY_REGEX = re.compile(
    r"(?:"
    r"\b(?:yes|yeah|yep|yup|ok|okay|sure|confirm(?:ed)?(?:\s+it)?|go\s+ahead|proceed|book\s+it|schedule\s+it|reschedule\s+it|cancel\s+it|"
    r"that\s+works|sounds\s+good|ji|jee|haan|hanji|theek\s+hai|thik\s+hai|bilkul|manzoor|pakka|"
    r"kar\s*(?:dein|den|do)|"
    r"today|tomorrow|tonight|morning|afternoon|evening|monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b|"
    r"\b(?:[01]?\d(?::[0-5]\d)?\s*(?:am|pm)|(?:[01]?\d|2[0-3]):[0-5]\d)\b|"
    r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}|"
    r"\+?(?:\d[\s().-]*){10,15}|"
    r"[\u0600-\u06FF]*(?:جی|ہاں|ٹھیک|تصدیق|بک|منسوخ|کینسل|کل|آج|بجے)[\u0600-\u06FF]*"
    r")",
    re.IGNORECASE,
)


def _has_pending_booking_interaction(history: Sequence[ChatMessage]) -> bool:
    """Returns True only when recent turns show an unfinished booking/reschedule/cancel exchange."""
    if not history:
        return False

    recent = list(history[-4:])
    last_assistant_idx: Optional[int] = None
    for idx in range(len(recent) - 1, -1, -1):
        if recent[idx].role == MessageRole.ASSISTANT and (recent[idx].content or "").strip():
            last_assistant_idx = idx
            break

    if last_assistant_idx is None:
        # Single unanswered user turn with appointment intent immediately prior
        return any(
            msg.role == MessageRole.USER and detect_intent(msg.content or "") == IntentType.APPOINTMENT
            for msg in recent[-2:]
        )

    last_assistant_text = (recent[last_assistant_idx].content or "").strip()
    if _FINALIZED_BOOKING_ASSISTANT_REGEX.search(last_assistant_text) and "?" not in last_assistant_text:
        return False

    if _PENDING_BOOKING_ASSISTANT_CUE_REGEX.search(last_assistant_text):
        return True

    # Assistant asked a direct clarifying follow-up right after a customer appointment turn
    if "?" in last_assistant_text and last_assistant_idx > 0:
        prev_msg = recent[last_assistant_idx - 1]
        if prev_msg.role == MessageRole.USER and detect_intent(prev_msg.content or "") == IntentType.APPOINTMENT:
            return True

    return False


def _is_booking_followup_reply(message: str) -> bool:
    """Detects concise slot, confirmation, cancellation, or contact-sharing replies."""
    cleaned = message.strip()
    if not cleaned or len(cleaned) > 200:
        return False
    return bool(_BOOKING_FOLLOWUP_REPLY_REGEX.search(cleaned))


def detect_intent_with_context(
    message: str,
    history: Optional[Sequence[ChatMessage]] = None,
) -> IntentType:
    """Extends detect_intent conservatively for active pending booking follow-ups.

    Explicit knowledge directives, lead, appointment, FAQ, and general pleasantries
    keep their primary classification; short UNKNOWN continuations stay with BookingAgent
    only when recent history demonstrates a genuinely pending booking interaction.
    """
    base_intent = detect_intent(message)
    if base_intent != IntentType.UNKNOWN or not history:
        return base_intent

    if _has_pending_booking_interaction(history) and _is_booking_followup_reply(message):
        return IntentType.APPOINTMENT

    return IntentType.UNKNOWN


def select_agent(
    intent: IntentType,
    channel: ChannelType,
    agent_config: Optional[AgentConfig] = None,
) -> AgentType:
    """Selects the active agent based on intent, channel, and agent configuration.

    Rules (Phase 12 Option A):
    - If intent is APPOINTMENT: AgentType.BOOKING (available across web, WhatsApp, and voice).
    - If intent is LEAD:
        - If lead_enabled is True: AgentType.LEAD
        - If lead_enabled is False and channel is VOICE with voice_enabled: AgentType.VOICE
        - Otherwise: AgentType.CHAT
    - If channel is VOICE and voice_enabled is True (FAQ, GENERAL, UNKNOWN): AgentType.VOICE
    - Otherwise (FAQ, GENERAL, UNKNOWN): AgentType.CHAT
    """
    config = agent_config or AgentConfig()

    # Rule 1: Appointment Intent
    if intent == IntentType.APPOINTMENT:
        return AgentType.BOOKING

    # Rule 2: Lead Intent (respects lead_enabled configuration)
    if intent == IntentType.LEAD:
        if config.lead_enabled:
            return AgentType.LEAD
        if channel == ChannelType.VOICE and config.voice_enabled:
            return AgentType.VOICE
        return AgentType.CHAT

    # Rule 3: Voice Channel handling for FAQ, General conversation, and Unknown fallback
    if channel == ChannelType.VOICE and config.voice_enabled:
        return AgentType.VOICE

    # Rule 4: FAQ, General conversation, and Unknown fallback
    return AgentType.CHAT


def resolve_agent(
    intent: IntentType,
    channel: ChannelType,
    agent_config: Optional[AgentConfig] = None,
    registry: Optional[AgentRegistry] = None,
) -> BaseAgent:
    """Deterministically resolves the specialized BaseAgent instance for the turn.

    1. Selects the active AgentType using select_agent(intent, channel, agent_config).
    2. Resolves and returns the validated BaseAgent singleton from the AgentRegistry.
    """
    agent_type = select_agent(intent=intent, channel=channel, agent_config=agent_config)
    effective_registry = registry if registry is not None else default_agent_registry
    return effective_registry.get_agent(agent_type)
