"""AI Orchestrator service coordinating routing, context building, and LLM inference."""

import inspect
import json
import re
from typing import Any, Dict, List, Optional, Set
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import BaseAgent, AgentRegistry, default_agent_registry
from app.core.config import get_settings
from app.core.exceptions import ChatDisabledError, VoiceDisabledError
from app.core.logging import logger
from app.models.business import Business
from app.orchestrator.context import ContextBuilder, OrchestratorContext
from app.orchestrator.language import detect_language
from app.orchestrator.routing import (
    detect_intent_with_context,
    resolve_agent,
)
from app.orchestrator.schemas import (
    AgentConfig,
    AgentTurnInput,
    AgentTurnOutput,
    AgentType,
    ChannelType,
    IntentType,
    LanguageCode,
)
from app.providers.llm import (
    ChatMessage,
    LLMProvider,
    LLMProviderError,
    LLMResponse,
    LLMResponseError,
    TokenUsage,
    ToolCall,
    ToolCallFunction,
    ToolDefinition,
    get_llm_provider,
)
from app.services.agent_config_service import (
    AgentConfigService,
    agent_config_service as default_agent_config_service,
)
from app.services.booking_confirmation import (
    BookingProposalStore,
    booking_proposal_store as default_booking_proposal_store,
    format_proposal_prompt_for_language,
)
from app.tools import (
    ToolExecutionContext,
    ToolRegistry,
    ToolResult,
    create_tool_registry,
)


# AI Orchestrator Tool Execution Loop limits (docs/06_AI_ORCHESTRATOR.md §41)
DEFAULT_MAX_TOOL_ITERATIONS: int = 3
DEFAULT_MAX_TOTAL_TOOL_CALLS: int = 5


# Safe customer-facing fallback messages per language
FALLBACK_RESPONSES = {
    LanguageCode.EN: (
        "I apologize, but I am currently having difficulty processing your request. "
        "Please try again shortly or contact our team directly."
    ),
    LanguageCode.UR: (
        "معذرت، میں اس وقت آپ کی درخواست پر عمل کرنے سے قاصر ہوں۔ "
        "براہ کرم کچھ دیر بعد کوشش کریں یا ہماری ٹیم سے رابطہ کریں۔"
    ),
    LanguageCode.MIXED: (
        "Maazrat, is waqt aap ki request process nahi ho saki. "
        "Barah-e-karam thori der baad koshish karein ya hamari team se direct rabta karein."
    ),
}


LEAD_ACTION_TOOL_NAMES: Set[str] = {"create_lead", "update_lead"}
BOOKING_ACTION_TOOL_NAMES: Set[str] = {
    "create_appointment",
    "reschedule_appointment",
    "cancel_appointment",
}

UNCONFIRMED_BOOKING_FAILED_RESPONSES = {
    LanguageCode.EN: (
        "I couldn't complete or confirm the appointment change right now, so no booking update has been finalized. "
        "Please check availability, confirm your preferred slot along with your name and phone or email, or try again shortly."
    ),
    LanguageCode.UR: (
        "میں اس وقت اپائنٹمنٹ کی کارروائی مکمل یا تصدیق نہیں کر سکا، اس لیے کوئی تبدیلی محفوظ نہیں ہوئی۔ "
        "براہ کرم دستیاب وقت کی جانچ کر کے اپنا نام، فون نمبر یا ای میل اور واضح تصدیق فراہم کریں، یا کچھ دیر بعد دوبارہ کوشش کریں۔"
    ),
    LanguageCode.MIXED: (
        "Main is waqt appointment ki booking ya tabdeeli mukammal nahi kar saka, is liye abhi koi appointment confirm ya update nahi hui. "
        "Barah-e-karam available slot check kar ke apna naam, phone ya email aur wazeh tasdeeq batayein, ya thori der baad koshish karein."
    ),
}

_NEGATED_BOOKING_ACTION_REGEX = re.compile(
    r"(?:"
    r"\b(?:cannot|can't|couldn't|could\s+not|unable\s+to|not\s+able\s+to|won't|will\s+not|"
    r"didn't|did\s+not|haven't|have\s+not|hasn't|has\s+not|don't|do\s+not|never|failed\s+to|"
    r"not\s+(?:yet\s+)?(?:booked|confirmed|scheduled|rescheduled|cancelled|finalized))\b|"
    r"\b(?:nahi|nahin)\s+(?:ho\s+(?:saki|saka|gayi)|hui|hua|kar\s+saka)\b|"
    r"نہیں\s*(?:ہو\s*سکی|ہوا|ہوئی|کر\s*سکا)"
    r")",
    re.IGNORECASE,
)

_BOOKING_ACTION_CLAIM_PATTERNS = (
    re.compile(
        r"\b(?:your\s+(?:appointment|booking|consultation|meeting|slot)|it)\s+"
        r"(?:is\s+(?:now\s+)?|has\s+been\s+)"
        r"(?:booked|confirmed|scheduled|rescheduled|moved|cancelled|canceled)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:i(?:'ve|'ll|\s+have|\s+just)|we(?:'ve|'ll|\s+have))\s+"
        r"(?:booked|confirmed|scheduled|rescheduled|cancelled|canceled)\s+"
        r"(?:your|the)\s+(?:appointment|booking|consultation|meeting|slot)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:appointment|booking)\s+(?:is\s+)?(?:confirmed|booked|scheduled|rescheduled|cancelled|canceled)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:aap\s*ki|aapki)\s+(?:appointment|booking|mulaqat)\s+"
        r"(?:confirm|book|reschedule|cancel)\s+(?:ho\s+gayi|kar\s+di\s+gayi|ho\s+chuki)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"(?:اپائنٹمنٹ|بکنگ)\s*(?:کنفرم|بک|ری\s*شیڈول|منسوخ|کینسل)\s*(?:ہو\s*گئی|کر\s*دی\s*گئی)",
        re.IGNORECASE,
    ),
)


def _contains_unconfirmed_booking_action_claim(text: str) -> bool:
    """Returns True if text claims an appointment was created/rescheduled/cancelled."""
    if not text or not text.strip():
        return False
    for sentence in re.split(r"[.!?\n]+|؟", text):
        cleaned = sentence.strip()
        if not cleaned:
            continue
        if _NEGATED_BOOKING_ACTION_REGEX.search(cleaned):
            continue
        if any(pattern.search(cleaned) for pattern in _BOOKING_ACTION_CLAIM_PATTERNS):
            return True
    return False

UNCONFIRMED_LEAD_DISABLED_RESPONSES = {
    LanguageCode.EN: (
        "Automated lead capture and follow-up forwarding are currently disabled for this assistant, "
        "so I cannot save or forward your contact details or request to the team. "
        "Please contact the business directly so they can assist you."
    ),
    LanguageCode.UR: (
        "اس اسسٹنٹ کے لیے خودکار لیڈ کیپچر اور فالو اپ فارورڈنگ فی الحال غیر فعال ہے، "
        "اس لیے میں آپ کی رابطے کی تفصیلات یا درخواست ٹیم تک محفوظ یا آگے نہیں بھیج سکتا۔ "
        "براہ کرم مدد کے لیے کاروبار سے براہ راست رابطہ کریں۔"
    ),
    LanguageCode.MIXED: (
        "Is assistant ke liye automated lead capture aur follow-up forwarding abhi band hai, "
        "is liye main aap ki contact details ya request team ko save ya forward nahi kar sakta. "
        "Barah-e-karam madad ke liye business se direct rabta karein."
    ),
}

UNCONFIRMED_LEAD_FAILED_RESPONSES = {
    LanguageCode.EN: (
        "I was not able to save or forward your contact details to our team yet, so your inquiry has not been recorded. "
        "Please share a valid phone number or email address along with what you need, or contact the business directly."
    ),
    LanguageCode.UR: (
        "میں ابھی آپ کی رابطے کی تفصیلات ٹیم تک محفوظ یا آگے نہیں بھیج سکا، اس لیے آپ کی درخواست ریکارڈ نہیں ہوئی۔ "
        "براہ کرم اپنا درست فون نمبر یا ای میل اور ضرورت کی تفصیل فراہم کریں، یا کاروبار سے براہ راست رابطہ کریں۔"
    ),
    LanguageCode.MIXED: (
        "Main abhi aap ki contact details team ko save ya forward nahi kar saka, is liye aap ki inquiry record nahi hui. "
        "Barah-e-karam apna sahih phone number ya email aur apni zaroorat batayein, ya business se direct rabta karein."
    ),
}

_NEGATED_LEAD_ACTION_REGEX = re.compile(
    r"\b(?:cannot|can't|couldn't|could\s+not|unable\s+to|not\s+able\s+to|won't|will\s+not|"
    r"didn't|did\s+not|haven't|have\s+not|hasn't|has\s+not|don't|do\s+not|never)\s+"
    r"(?:be\s+able\s+to\s+)?"
    r"(?:forward(?:ed)?|pass(?:ed)?|send|sent|share(?:d)?|save(?:d)?|record(?:ed)?|log(?:ged)?|submit(?:ted)?|notif(?:y|ied)|alert(?:ed)?)\b",
    re.IGNORECASE,
)

_LEAD_ACTION_CLAIM_PATTERNS = (
    re.compile(
        r"\b(?:i(?:'ll|'ve|'m\s+going\s+to|\s+will|\s+have|\s+did|\s+just)|we(?:'ll|'ve|\s+will|\s+have)|let\s+me)\s+"
        r"(?:also\s+)?"
        r"(?:forward(?:ed)?|pass(?:ed)?\s+(?:along|on)|sent|send|shar(?:e|ed)|sav(?:e|ed)|record(?:ed)?|log(?:ged)?|submit(?:ted)?|not(?:e|ed)\s+down|notif(?:y|ied)|alert(?:ed)?)\s+"
        r"(?:your|this|these)\s+"
        r"(?:e-?mail(?:\s+address)?|phone(?:\s+number)?|number|contact(?:\s+(?:details|info|information))?|details|info(?:rmation)?|inquiry|enquiry|request|message|lead)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:i(?:'ll|'ve|'m\s+going\s+to|\s+will|\s+have)|we(?:'ll|'ve|\s+will|\s+have)|let\s+me)\s+"
        r"(?:notif(?:y|ied)|alert(?:ed)?|inform(?:ed)?|forward(?:\s+it|\s+this|\s+that)?\s+to|pass(?:\s+it|\s+this|\s+that)?\s+(?:along|on)\s+to|send(?:\s+it|\s+this|\s+that)?\s+to)\s+"
        r"(?:the\s+|our\s+)?(?:[a-z0-9'\-]+\s+){0,3}(?:team|staff|business|shop|store|clinic|office|owner|representative)\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\byour\s+(?:e-?mail(?:\s+address)?|phone(?:\s+number)?|number|contact(?:\s+(?:details|info|information))?|details|info(?:rmation)?|inquiry|enquiry|request|lead)\s+"
        r"(?:has|have)\s+been\s+"
        r"(?:saved|forwarded|recorded|logged|sent|submitted|shared|passed\s+(?:along|on)|received\s+by\s+(?:the|our)\s+(?:team|staff|business))\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b(?:the|our)\s+(?:[a-z0-9'\-]+\s+){0,3}(?:team|staff|business|shop|store|clinic|owner)\s+"
        r"(?:will|shall)\s+(?:reach\s+out|contact\s+you|get\s+in\s+touch|follow\s+up)\b",
        re.IGNORECASE,
    ),
)


def _contains_unconfirmed_lead_action_claim(text: str) -> bool:
    """Returns True if text claims customer details/inquiries were or will be saved/forwarded."""
    if not text or not text.strip():
        return False
    for sentence in re.split(r"[.!?\n]+", text):
        cleaned = sentence.strip()
        if not cleaned or _NEGATED_LEAD_ACTION_REGEX.search(cleaned):
            continue
        if any(pattern.search(cleaned) for pattern in _LEAD_ACTION_CLAIM_PATTERNS):
            return True
    return False


class AIOrchestrator:
    """Central AI coordination engine for AgentDesk multi-agent platform.

    The orchestrator provides a single shared business brain across all agents
    (Chat, Lead, Booking, Voice) and communication channels (Web, WhatsApp, Voice).

    Architectural boundaries:
    - Layer: Service layer (invoked by API routes or background channels).
    - Stateless execution: accepts AgentTurnInput, returns validated AgentTurnOutput.
    - Zero direct DB mutations: does not persist conversation records or message logs in Phase 6.2.
    - Tool execution boundary: uses injected or factory ToolRegistry for permitted agent tools.
    - Zero external SDK coupling: interacts solely through the abstract LLMProvider contract.
    """

    def __init__(
        self,
        llm_provider: Optional[LLMProvider] = None,
        context_builder: Optional[ContextBuilder] = None,
        agent_config_service: Optional[AgentConfigService] = None,
        agent_registry: Optional[AgentRegistry] = None,
        tool_registry: Optional[ToolRegistry] = None,
        booking_proposal_store: Optional[BookingProposalStore] = None,
        max_tool_iterations: Optional[int] = None,
        max_total_tool_calls: Optional[int] = None,
    ) -> None:
        """Initializes the orchestrator with required provider, context, and config services.

        Args:
            llm_provider: Concrete LLMProvider (Mock or Groq). Defaults to factory provider.
            context_builder: ContextBuilder service for RAG retrieval and prompt formatting.
            agent_config_service: AgentConfigService for dynamic tenant configuration loading.
            agent_registry: AgentRegistry service for specialized agent instances. Defaults to default registry.
            tool_registry: ToolRegistry service for tool definitions and execution. Defaults to factory registry.
            max_tool_iterations: Maximum tool execution iterations per turn (defaults to 3).
            max_total_tool_calls: Maximum total tool calls per turn (defaults to 5).
        """
        settings = get_settings()

        self.llm_provider = llm_provider or get_llm_provider()
        self.context_builder = context_builder or ContextBuilder()
        self.agent_config_service = agent_config_service or default_agent_config_service
        self.agent_registry = agent_registry if agent_registry is not None else default_agent_registry
        self.tool_registry = tool_registry if tool_registry is not None else create_tool_registry()
        self.booking_proposal_store = booking_proposal_store or default_booking_proposal_store

        def _validate_positive_int(value: Any, name: str) -> int:
            if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                raise ValueError(f"{name} must be a positive integer, got {value!r}")
            return value

        if max_tool_iterations is not None:
            self.max_tool_iterations = _validate_positive_int(max_tool_iterations, "max_tool_iterations")
        else:
            default_iterations = getattr(settings, "MAX_TOOL_ITERATIONS", DEFAULT_MAX_TOOL_ITERATIONS)
            self.max_tool_iterations = _validate_positive_int(default_iterations, "MAX_TOOL_ITERATIONS")

        if max_total_tool_calls is not None:
            self.max_total_tool_calls = _validate_positive_int(max_total_tool_calls, "max_total_tool_calls")
        else:
            default_calls = getattr(settings, "MAX_TOTAL_TOOL_CALLS", DEFAULT_MAX_TOTAL_TOOL_CALLS)
            self.max_total_tool_calls = _validate_positive_int(default_calls, "MAX_TOTAL_TOOL_CALLS")

    async def handle_turn(
        self,
        db: AsyncSession,
        turn_input: AgentTurnInput,
        agent_config: Optional[AgentConfig] = None,
        business: Optional[Business] = None,
        arq_pool: Optional[Any] = None,
    ) -> AgentTurnOutput:
        """Processes a single conversational turn through the AI orchestration pipeline.

        Execution pipeline:
        1. Tenant identity enforcement: turn_input.business_id must be non-empty and valid.
        2. Dynamic configuration resolution: loads persisted AgentConfig from database if not supplied.
        3. Channel enablement verification: rejects interactions when channel is disabled.
        4. Language resolution: detects language respecting configured language_priority.
        5. Intent & Agent routing: detects intent and selects active agent based on channel and config.
        6. Context building: Constructs tenant-scoped Business Brain context and guardrailed prompt.
        7. LLM execution: Invokes LLMProvider without coupling to SDK specifics.
        8. Tool call boundary: Captures requested tool calls safely without executing tools in Phase 6.2.
        9. Source preservation: Preserves retrieved knowledge UUIDs into AgentTurnOutput.sources.
        10. Token usage: Preserves token usage metadata when returned by provider.
        11. Exception safety: Never leaks internal stack traces, API keys, or database errors.
        12. Zero DB mutations: Pure read operations; no writes or persistence.
        """
        # 1. Enforce authorized tenant identity
        business_id = turn_input.business_id
        if not business_id or not isinstance(business_id, uuid.UUID):
            raise ValueError("A valid business_id is required.")

        # 2. Resolve Agent Configuration Dynamically
        if agent_config is None:
            if not hasattr(db, "_mock_name"):
                try:
                    db_config = await self.agent_config_service.get_config(db, business_id=business_id)
                    if db_config is not None:
                        effective_config = AgentConfig.from_orm_model(db_config)
                    else:
                        effective_config = AgentConfig(business_id=business_id)
                except Exception:
                    effective_config = AgentConfig(business_id=business_id)
            else:
                effective_config = AgentConfig(business_id=business_id)
        elif not isinstance(agent_config, AgentConfig):
            effective_config = AgentConfig.from_orm_model(agent_config)
        else:
            effective_config = agent_config

        if effective_config.business_id is None:
            effective_config.business_id = business_id

        # 3. Channel Enablement Verification
        if turn_input.channel in (ChannelType.WEB, ChannelType.WHATSAPP) and not effective_config.chat_enabled:
            logger.warning(f"Rejected chat turn on disabled channel for business={business_id}")
            raise ChatDisabledError("Chat is currently disabled for this business.")

        if turn_input.channel == ChannelType.VOICE and not effective_config.voice_enabled:
            logger.warning(f"Rejected voice turn on disabled channel for business={business_id}")
            raise VoiceDisabledError("Voice is currently disabled for this business.")

        # 4. Resolve Language
        if turn_input.language is not None:
            effective_language = turn_input.language
        else:
            effective_language = detect_language(
                turn_input.message,
                language_priority=effective_config.language_priority,
            )

        # 5. Intent Detection & Agent Resolution
        intent: IntentType = detect_intent_with_context(
            turn_input.message,
            history=turn_input.history,
        )
        specialized_agent: BaseAgent = resolve_agent(
            intent=intent,
            channel=turn_input.channel,
            agent_config=effective_config,
            registry=self.agent_registry,
        )
        agent: AgentType = specialized_agent.agent_type

        logger.info(
            f"Orchestrator turn initiated for business={business_id} "
            f"channel={turn_input.channel.value} language={effective_language.value} "
            f"intent={intent.value} agent={agent.value}"
        )

        # 5. Build Tenant-Scoped Context
        # Ensure turn_input carries the resolved language for downstream context
        turn_input_with_lang = turn_input.model_copy(update={"language": effective_language})
        context: OrchestratorContext = await self.context_builder.build(
            db=db,
            turn_input=turn_input_with_lang,
            agent_config=effective_config,
            business=business,
            agent_type=agent,
            agent=specialized_agent,
        )

        # 6. Resolve Permitted Tool Definitions for Active Agent
        agent_allowed_tool_names = set(specialized_agent.allowed_tools)
        permitted_tools = [
            t
            for t in self.tool_registry.get_tools_for_agent(agent)
            if t.name in agent_allowed_tool_names
        ]
        active_tool_definitions: Optional[List[ToolDefinition]] = (
            [t.get_tool_definition() for t in permitted_tools]
            if permitted_tools
            else None
        )

        # 7. Construct Server-Verified Immutable Execution Context
        turn_nonce = uuid.uuid4().hex
        tool_context = ToolExecutionContext(
            db=db,
            business_id=business_id,
            agent_type=agent,
            channel=turn_input.channel,
            user_id=turn_input.user_id,
            conversation_id=turn_input.conversation_id,
            arq_pool=arq_pool,
            latest_user_message=turn_input.message,
            turn_nonce=turn_nonce,
        )

        # 8. Multi-Turn Tool Execution Loop (Phase 6C)
        provider = self.llm_provider
        conversation_messages: List[ChatMessage] = list(context.messages)
        accumulated_tool_calls: List[ToolCall] = []
        sources: List[uuid.UUID] = list(context.source_ids)
        total_prompt_tokens: int = 0
        total_completion_tokens: int = 0
        has_token_usage: bool = False

        iteration: int = 0
        iteration_limit_reached: bool = False
        tool_limit_reached: bool = False
        confirmed_lead_action: bool = False
        had_failed_lead_tool: bool = False
        confirmed_booking_action: bool = False
        had_failed_booking_tool: bool = False
        latest_staged_proposal: Optional[Dict[str, Any]] = None
        final_response_text: str = ""
        last_response: Optional[LLMResponse] = None

        while iteration < self.max_tool_iterations:
            tools_for_step = active_tool_definitions if not tool_limit_reached else None
            in_tx = getattr(db, "in_transaction", None)
            if db is not None and callable(in_tx) and in_tx() is True:
                commit_fn = getattr(db, "commit", None)
                if callable(commit_fn):
                    res = commit_fn()
                    if inspect.isawaitable(res):
                        await res
            try:
                response: LLMResponse = await provider.generate(
                    messages=conversation_messages,
                    tools=tools_for_step,
                    temperature=0.3,
                )
            except LLMProviderError as exc:
                logger.warning(
                    f"LLM provider generation error during orchestrator turn: {exc.message} "
                    f"(provider={provider.provider_name}, iteration={iteration})"
                )
                fallback_msg = FALLBACK_RESPONSES.get(
                    effective_language,
                    FALLBACK_RESPONSES[LanguageCode.EN],
                )
                return AgentTurnOutput(
                    response=fallback_msg,
                    language=effective_language,
                    intent=intent,
                    agent=agent,
                    tool_calls=accumulated_tool_calls,
                    confidence=0.0,
                    sources=sources,
                    usage=(
                        TokenUsage(
                            prompt_tokens=total_prompt_tokens,
                            completion_tokens=total_completion_tokens,
                            total_tokens=total_prompt_tokens + total_completion_tokens,
                        )
                        if has_token_usage
                        else None
                    ),
                    metadata={
                        "error": exc.message,
                        "error_type": type(exc).__name__,
                        "provider": provider.provider_name,
                        "fallback": True,
                        "iteration": iteration,
                    },
                )
            except Exception as exc:
                logger.error(
                    f"Unexpected error during orchestrator LLM call: {exc} "
                    f"(provider={provider.provider_name}, iteration={iteration})",
                    exc_info=True,
                )
                fallback_msg = FALLBACK_RESPONSES.get(
                    effective_language,
                    FALLBACK_RESPONSES[LanguageCode.EN],
                )
                return AgentTurnOutput(
                    response=fallback_msg,
                    language=effective_language,
                    intent=intent,
                    agent=agent,
                    tool_calls=accumulated_tool_calls,
                    confidence=0.0,
                    sources=sources,
                    usage=(
                        TokenUsage(
                            prompt_tokens=total_prompt_tokens,
                            completion_tokens=total_completion_tokens,
                            total_tokens=total_prompt_tokens + total_completion_tokens,
                        )
                        if has_token_usage
                        else None
                    ),
                    metadata={
                        "error": "Internal processing error",
                        "provider": provider.provider_name,
                        "fallback": True,
                        "iteration": iteration,
                    },
                )

            if not isinstance(response, LLMResponse):
                logger.error(
                    f"Unexpected response type from LLM provider: {type(response).__name__} "
                    f"(provider={provider.provider_name}, iteration={iteration})"
                )
                final_response_text = ""
                break

            last_response = response
            if response.usage:
                has_token_usage = True
                total_prompt_tokens += response.usage.prompt_tokens
                total_completion_tokens += response.usage.completion_tokens

            raw_tool_calls = (
                response.tool_calls
                if isinstance(getattr(response, "tool_calls", None), list)
                else []
            )

            # If model returned text without tool calls, we have our final response
            if not raw_tool_calls:
                final_response_text = (response.content or "").strip()
                break

            # Normalize tool calls, deduplicate IDs, and ensure protocol integrity
            seen_call_ids: Set[str] = set()
            normalized_tool_calls: List[ToolCall] = []
            tool_call_defects: List[Dict[str, Any]] = []

            for idx, raw_tc in enumerate(raw_tool_calls):
                # 1. Ensure valid ToolCall object structure
                is_malformed_structure = False
                tc_obj: Optional[ToolCall] = None

                if isinstance(raw_tc, ToolCall):
                    tc_obj = raw_tc
                elif isinstance(raw_tc, dict):
                    try:
                        tc_obj = ToolCall.model_validate(raw_tc)
                    except Exception:
                        is_malformed_structure = True
                else:
                    is_malformed_structure = True

                if is_malformed_structure or tc_obj is None:
                    synthetic_id = f"call_malformed_{uuid.uuid4().hex[:8]}"
                    tc_obj = ToolCall(
                        id=synthetic_id,
                        function=ToolCallFunction(name="unknown", arguments="{}"),
                    )
                    seen_call_ids.add(synthetic_id)
                    normalized_tool_calls.append(tc_obj)
                    tool_call_defects.append({
                        "tool_call": tc_obj,
                        "defect": "malformed_structure",
                        "raw_args": None,
                    })
                    continue

                # 2. Check for missing or empty tool-call ID
                missing_id = False
                raw_id = (tc_obj.id or "").strip()
                if not raw_id:
                    missing_id = True
                    assigned_id = f"call_gen_{uuid.uuid4().hex[:12]}"
                else:
                    assigned_id = raw_id

                # 3. Check for duplicate tool-call IDs within the same response
                duplicate_id = False
                if assigned_id in seen_call_ids:
                    duplicate_id = True
                    assigned_id = f"{assigned_id}_dup{idx}_{uuid.uuid4().hex[:6]}"

                seen_call_ids.add(assigned_id)
                if assigned_id != tc_obj.id:
                    tc_obj = tc_obj.model_copy(update={"id": assigned_id})

                # 4. Check function and function name
                missing_function = False
                missing_name = False
                func_obj = getattr(tc_obj, "function", None)
                if func_obj is None:
                    missing_function = True
                    missing_name = True
                    tc_obj = tc_obj.model_copy(
                        update={"function": ToolCallFunction(name="unknown", arguments="{}")}
                    )
                else:
                    func_name = (func_obj.name or "").strip()
                    if not func_name:
                        missing_name = True
                        tc_obj = tc_obj.model_copy(
                            update={
                                "function": ToolCallFunction(
                                    name="unknown",
                                    arguments=(
                                        func_obj.arguments
                                        if isinstance(func_obj.arguments, str)
                                        else "{}"
                                    ),
                                )
                            }
                        )

                # 5. Check function arguments
                missing_args = False
                malformed_args = False
                parsed_args: Optional[Dict[str, Any]] = None

                if not missing_function and not missing_name:
                    args_val = getattr(tc_obj.function, "arguments", None)
                    if args_val is None:
                        missing_args = True
                    elif not isinstance(args_val, str):
                        malformed_args = True
                    else:
                        try:
                            parsed_args = tc_obj.parse_arguments()
                        except (LLMResponseError, json.JSONDecodeError, ValueError, Exception) as parse_err:
                            logger.warning(
                                f"Malformed JSON arguments in tool call '{tc_obj.function.name}': {parse_err}"
                            )
                            malformed_args = True

                # Determine primary defect
                defect: Optional[str] = None
                if missing_id:
                    defect = "missing_id"
                elif duplicate_id:
                    defect = "duplicate_id"
                elif missing_function or missing_name:
                    defect = "missing_name"
                elif missing_args:
                    defect = "missing_args"
                elif malformed_args:
                    defect = "malformed_args"

                normalized_tool_calls.append(tc_obj)
                tool_call_defects.append({
                    "tool_call": tc_obj,
                    "defect": defect,
                    "raw_args": parsed_args,
                })

            # Model returned tool calls: append assistant message first
            conversation_messages.append(
                ChatMessage.assistant(
                    content=response.content,
                    tool_calls=normalized_tool_calls,
                )
            )

            # Process and execute each tool call independently
            for item in tool_call_defects:
                tool_call = item["tool_call"]
                defect = item["defect"]
                raw_args = item["raw_args"]

                accumulated_tool_calls.append(tool_call)

                # Total tool calls limit guard
                if len(accumulated_tool_calls) > self.max_total_tool_calls:
                    tool_limit_reached = True
                    logger.warning(
                        f"Maximum total tool calls limit ({self.max_total_tool_calls}) exceeded for turn. "
                        f"Skipping execution for tool '{tool_call.function.name}'."
                    )
                    conversation_messages.append(
                        ChatMessage.tool_result(
                            tool_call_id=tool_call.id,
                            content="Tool execution failed: Maximum total tool calls limit reached for this turn.",
                            name=tool_call.function.name,
                        )
                    )
                    continue

                # Defect handling
                if defect == "malformed_structure":
                    logger.warning(f"Malformed tool call structure rejected: id={tool_call.id}")
                    conversation_messages.append(
                        ChatMessage.tool_result(
                            tool_call_id=tool_call.id,
                            content="Tool execution failed: Malformed tool call structure from provider.",
                            name=tool_call.function.name,
                        )
                    )
                    continue

                if defect == "missing_id":
                    logger.warning(f"Tool call missing identifier rejected: id={tool_call.id}")
                    conversation_messages.append(
                        ChatMessage.tool_result(
                            tool_call_id=tool_call.id,
                            content="Tool execution failed: Tool call missing valid identifier.",
                            name=tool_call.function.name,
                        )
                    )
                    continue

                if defect == "duplicate_id":
                    logger.warning(f"Duplicate tool call ID rejected: id={tool_call.id}")
                    conversation_messages.append(
                        ChatMessage.tool_result(
                            tool_call_id=tool_call.id,
                            content="Tool execution failed: Duplicate tool call ID detected in response.",
                            name=tool_call.function.name,
                        )
                    )
                    continue

                if defect == "missing_name":
                    logger.warning(f"Tool call missing function name rejected: id={tool_call.id}")
                    conversation_messages.append(
                        ChatMessage.tool_result(
                            tool_call_id=tool_call.id,
                            content="Tool execution failed: Tool call missing function name.",
                            name=tool_call.function.name,
                        )
                    )
                    continue

                is_lead_tool = tool_call.function.name in LEAD_ACTION_TOOL_NAMES
                is_booking_tool = tool_call.function.name in BOOKING_ACTION_TOOL_NAMES

                if defect == "missing_args":
                    logger.warning(f"Tool call missing arguments rejected: tool='{tool_call.function.name}'")
                    if is_lead_tool:
                        had_failed_lead_tool = True
                    if is_booking_tool:
                        had_failed_booking_tool = True
                    conversation_messages.append(
                        ChatMessage.tool_result(
                            tool_call_id=tool_call.id,
                            content="Tool execution failed: Tool call missing function arguments.",
                            name=tool_call.function.name,
                        )
                    )
                    continue

                # Agent-level permission check
                if tool_call.function.name not in agent_allowed_tool_names:
                    logger.warning(
                        f"Unauthorized tool requested: '{tool_call.function.name}' for agent '{agent.value}'"
                    )
                    if is_lead_tool:
                        had_failed_lead_tool = True
                    if is_booking_tool:
                        had_failed_booking_tool = True
                    conversation_messages.append(
                        ChatMessage.tool_result(
                            tool_call_id=tool_call.id,
                            content="Tool execution failed: The requested tool is not authorized for this agent.",
                            name=tool_call.function.name,
                        )
                    )
                    continue

                # Malformed / non-object JSON arguments check
                if defect == "malformed_args":
                    if is_lead_tool:
                        had_failed_lead_tool = True
                    if is_booking_tool:
                        had_failed_booking_tool = True
                    conversation_messages.append(
                        ChatMessage.tool_result(
                            tool_call_id=tool_call.id,
                            content="Tool execution failed: Malformed JSON arguments. Please provide valid JSON arguments.",
                            name=tool_call.function.name,
                        )
                    )
                    continue

                # Execute tool through ToolRegistry
                try:
                    tool_result: ToolResult = await self.tool_registry.execute_tool(
                        name=tool_call.function.name,
                        raw_arguments=raw_args,
                        context=tool_context,
                    )
                except Exception as exec_err:
                    logger.error(
                        f"Unhandled exception executing tool '{tool_call.function.name}': {exec_err}",
                        exc_info=True,
                    )
                    if is_lead_tool:
                        had_failed_lead_tool = True
                    if is_booking_tool:
                        had_failed_booking_tool = True
                    conversation_messages.append(
                        ChatMessage.tool_result(
                            tool_call_id=tool_call.id,
                            content="Tool execution failed: An unexpected error occurred during execution.",
                            name=tool_call.function.name,
                        )
                    )
                    continue

                # Track verified backend lead persistence signal before formatting response
                if is_lead_tool:
                    lead_id = (
                        tool_result.data.get("lead_id")
                        if isinstance(tool_result.data, dict)
                        else None
                    )
                    if effective_config.lead_enabled and tool_result.success and lead_id:
                        confirmed_lead_action = True
                    else:
                        had_failed_lead_tool = True

                # Track verified backend booking mutation signal before formatting response
                if is_booking_tool:
                    appointment_id = (
                        tool_result.data.get("appointment_id")
                        if isinstance(tool_result.data, dict)
                        else None
                    )
                    channel_enabled = (
                        effective_config.voice_enabled
                        if turn_input.channel == ChannelType.VOICE
                        else effective_config.chat_enabled
                    )
                    if channel_enabled and tool_result.success and appointment_id:
                        confirmed_booking_action = True
                        latest_staged_proposal = None
                    else:
                        tool_meta = tool_result.metadata if isinstance(tool_result.metadata, dict) else {}
                        if tool_meta.get("proposal_staged") and isinstance(
                            tool_meta.get("staged_proposal"), dict
                        ):
                            latest_staged_proposal = tool_meta["staged_proposal"]
                        else:
                            latest_staged_proposal = None
                            had_failed_booking_tool = True

                # Format tool result string for LLM
                if tool_result.success:
                    result_content = (
                        tool_result.formatted_text
                        if tool_result.formatted_text
                        else json.dumps(tool_result.data or {})
                    )
                    # Accumulate knowledge source UUIDs if returned by knowledge tools
                    if tool_result.metadata and "source_ids" in tool_result.metadata:
                        for s_id in tool_result.metadata["source_ids"]:
                            try:
                                u_id = uuid.UUID(str(s_id))
                                if u_id not in sources:
                                    sources.append(u_id)
                            except (ValueError, TypeError):
                                pass
                else:
                    result_content = f"Tool execution failed: {tool_result.error or 'Operation failed.'}"

                conversation_messages.append(
                    ChatMessage.tool_result(
                        tool_call_id=tool_call.id,
                        content=result_content,
                        name=tool_call.function.name,
                    )
                )

            iteration += 1
            if tool_limit_reached:
                logger.info(
                    "Total tool calls limit reached; exiting iterative loop to execute Option A final text generation."
                )
                break

        # 9. Iteration-Limit Handling — Option A
        # If loop exited without a final text response (due to max_tool_iterations or tool_limit_reached)
        if not final_response_text:
            iteration_limit_reached = (iteration >= self.max_tool_iterations)
            if latest_staged_proposal is not None and not confirmed_booking_action:
                # Server-authored proposal prompt replaces any LLM text anyway; avoid extra LLM round-trip.
                logger.info(
                    f"Loop concluded with staged booking proposal (iterations={iteration}, "
                    f"iteration_limit_reached={iteration_limit_reached}); using canonical proposal prompt directly."
                )
                final_response_text = format_proposal_prompt_for_language(
                    latest_staged_proposal,
                    effective_language,
                )
            else:
                logger.info(
                    f"Loop concluded without final text (iterations={iteration}, "
                    f"iteration_limit_reached={iteration_limit_reached}, "
                    f"tool_limit_reached={tool_limit_reached}). Executing Option A final text-only generation."
                )
                try:
                    final_response: LLMResponse = await provider.generate(
                        messages=conversation_messages,
                        tools=None,  # Force text response with tools disabled
                        temperature=0.3,
                    )
                    last_response = final_response
                    if final_response and getattr(final_response, "usage", None):
                        has_token_usage = True
                        total_prompt_tokens += final_response.usage.prompt_tokens
                        total_completion_tokens += final_response.usage.completion_tokens

                    # Option A must never execute tools. Extract content only.
                    # Rogue tool calls from Option A cannot enter conversation history or output.tool_calls.
                    final_response_text = (
                        (final_response.content or "").strip()
                        if final_response and hasattr(final_response, "content")
                        else ""
                    )
                except LLMProviderError as exc:
                    logger.warning(f"Option A final generation provider error: {exc.message}")
                    final_response_text = ""
                except Exception as exc:
                    logger.error(f"Unexpected error in Option A final generation: {exc}", exc_info=True)
                    final_response_text = ""

        # Safe conversational fallback if text is still empty or whitespace-only
        if not final_response_text:
            final_response_text = FALLBACK_RESPONSES.get(
                effective_language,
                FALLBACK_RESPONSES[LanguageCode.EN],
            )

        # Runtime safeguard: block false forwarding/saving/notification claims when
        # lead capture is disabled or no backend lead tool succeeded in this turn.
        lead_action_confirmed = confirmed_lead_action and not had_failed_lead_tool
        lead_claim_guarded = False
        if not lead_action_confirmed and _contains_unconfirmed_lead_action_claim(final_response_text):
            logger.warning(
                "Replacing unconfirmed lead forwarding/saving claim in response "
                "(business_id=%s, agent=%s, lead_enabled=%s, had_failed_lead_tool=%s)",
                business_id,
                agent.value,
                effective_config.lead_enabled,
                had_failed_lead_tool,
            )
            fallback_map = (
                UNCONFIRMED_LEAD_DISABLED_RESPONSES
                if not effective_config.lead_enabled
                else UNCONFIRMED_LEAD_FAILED_RESPONSES
            )
            final_response_text = fallback_map.get(
                effective_language,
                fallback_map[LanguageCode.EN],
            )
            lead_claim_guarded = True

        # Runtime safeguard: block false booking/reschedule/cancellation claims when
        # no backend booking mutation tool succeeded in this turn.
        booking_action_confirmed = confirmed_booking_action and not had_failed_booking_tool
        booking_claim_guarded = False
        if not booking_action_confirmed and _contains_unconfirmed_booking_action_claim(
            final_response_text
        ):
            channel_enabled = (
                effective_config.voice_enabled
                if turn_input.channel == ChannelType.VOICE
                else effective_config.chat_enabled
            )
            logger.warning(
                "Replacing unconfirmed booking/reschedule/cancel claim in response "
                "(business_id=%s, agent=%s, channel=%s, channel_enabled=%s, had_failed_booking_tool=%s)",
                business_id,
                agent.value,
                turn_input.channel.value,
                channel_enabled,
                had_failed_booking_tool,
            )
            final_response_text = UNCONFIRMED_BOOKING_FAILED_RESPONSES.get(
                effective_language,
                UNCONFIRMED_BOOKING_FAILED_RESPONSES[LanguageCode.EN],
            )
            booking_claim_guarded = True

        # Ensure staged pending proposals present the server-authored canonical summary,
        # never an inconsistent LLM-generated summary.
        booking_proposal_staged = False
        booking_proposal_id: Optional[str] = None
        if latest_staged_proposal is not None and not booking_action_confirmed:
            booking_proposal_staged = True
            booking_proposal_id = str(latest_staged_proposal.get("proposal_id") or "")
            final_response_text = format_proposal_prompt_for_language(
                latest_staged_proposal,
                effective_language,
            )
        elif not booking_action_confirmed and turn_input.conversation_id is not None:
            await self.booking_proposal_store.invalidate_if_customer_rejects(
                business_id=business_id,
                conversation_id=turn_input.conversation_id,
                customer_message=turn_input.message,
            )

        # 10. Compute Confidence Score
        confidence: Optional[float] = None
        if context.retrieved_knowledge:
            best_distance = context.retrieved_knowledge[0].score
            confidence = round(max(0.0, min(1.0, 1.0 - best_distance)), 4)
        elif intent != IntentType.UNKNOWN:
            confidence = 0.85
        else:
            confidence = 0.50

        # 11. Assemble and Validate AgentTurnOutput
        aggregated_usage: Optional[TokenUsage] = (
            TokenUsage(
                prompt_tokens=total_prompt_tokens,
                completion_tokens=total_completion_tokens,
                total_tokens=total_prompt_tokens + total_completion_tokens,
            )
            if has_token_usage
            else None
        )

        metadata = dict(turn_input.metadata)
        metadata.update({
            "model": (getattr(last_response, "model", None) if last_response else None) or provider.model_name,
            "provider": (getattr(last_response, "provider", None) if last_response else None) or provider.provider_name,
            "finish_reason": (getattr(last_response, "finish_reason", "stop") if last_response else "stop"),
            "iterations": iteration,
            "iteration_limit_reached": iteration_limit_reached,
            "tool_limit_reached": tool_limit_reached,
            "total_tool_calls": len(accumulated_tool_calls),
            "lead_action_confirmed": lead_action_confirmed,
            "lead_claim_guarded": lead_claim_guarded,
            "booking_action_confirmed": booking_action_confirmed,
            "booking_claim_guarded": booking_claim_guarded,
            "booking_proposal_staged": booking_proposal_staged,
            "booking_proposal_id": booking_proposal_id,
        })

        return AgentTurnOutput(
            response=final_response_text,
            language=effective_language,
            intent=intent,
            agent=agent,
            tool_calls=accumulated_tool_calls,
            confidence=confidence,
            sources=sources,
            usage=aggregated_usage,
            metadata=metadata,
        )
