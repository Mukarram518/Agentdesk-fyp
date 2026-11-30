"""Base agent abstraction for AgentDesk specialized agent modules.

Defines the contract for all specialized agents operating under the AI Orchestrator.
"""

from abc import ABC, abstractmethod
from typing import FrozenSet, Optional

from app.orchestrator.schemas import AgentConfig, AgentType, LanguageCode


class BaseAgent(ABC):
    """Abstract base class for all AgentDesk specialized agents.

    Specialized agents provide role-specific system instructions, behavior constraints,
    and tool permissions while operating within the shared Business Brain.

    Architectural & Security Guarantees:
    - Stateless: Singleton instances hold no business, user, or conversation state.
    - Scoped: Tool permissions are strictly governed by server-side AGENT_TOOL_ALLOWLISTS.
    - Multilingual: Adapts role instructions according to customer LanguageCode and AgentConfig.
    """

    agent_type: AgentType
    name: str
    description: str
    allowed_tools: FrozenSet[str]

    @abstractmethod
    def get_system_instructions(
        self,
        language: LanguageCode,
        agent_config: Optional[AgentConfig] = None,
    ) -> str:
        """Generates role-specific behavioral instructions to be injected into the system prompt.

        Args:
            language: The resolved conversation LanguageCode (EN, UR, or MIXED).
            agent_config: Optional business-level AgentConfig (tone, greeting, etc.).

        Returns:
            Formatted behavioral instruction string.
        """
        raise NotImplementedError
