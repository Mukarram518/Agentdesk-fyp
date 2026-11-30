"""AgentDesk AI Orchestrator module."""

from app.orchestrator.context import (
    ContextBuilder,
    OrchestratorContext,
    RetrievedKnowledgeItem,
    build_orchestrator_context,
)
from app.orchestrator.language import detect_language
from app.orchestrator.prompts import (
    build_llm_messages,
    build_system_prompt,
    format_retrieved_knowledge,
)
from app.orchestrator.routing import detect_intent, resolve_agent, select_agent
from app.orchestrator.schemas import (
    AgentConfig,
    AgentTurnInput,
    AgentTurnOutput,
    AgentType,
    ChannelType,
    IntentType,
    LanguageCode,
)
from app.orchestrator.service import (
    AIOrchestrator,
    DEFAULT_MAX_TOOL_ITERATIONS,
    DEFAULT_MAX_TOTAL_TOOL_CALLS,
)

__all__ = [
    "AIOrchestrator",
    "AgentConfig",
    "AgentTurnInput",
    "AgentTurnOutput",
    "AgentType",
    "ChannelType",
    "ContextBuilder",
    "DEFAULT_MAX_TOOL_ITERATIONS",
    "DEFAULT_MAX_TOTAL_TOOL_CALLS",
    "IntentType",
    "LanguageCode",
    "OrchestratorContext",
    "RetrievedKnowledgeItem",
    "build_llm_messages",
    "build_orchestrator_context",
    "build_system_prompt",
    "detect_intent",
    "detect_language",
    "format_retrieved_knowledge",
    "resolve_agent",
    "select_agent",
]
