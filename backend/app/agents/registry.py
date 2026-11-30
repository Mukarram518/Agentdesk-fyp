"""Central registry coordinating specialized agents and tool allowlist verification."""

from typing import Dict

from app.agents.base import BaseAgent
from app.agents.booking import BookingAgent
from app.agents.chat import ChatAgent
from app.agents.lead import LeadAgent
from app.agents.voice import VoiceAgent
from app.orchestrator.schemas import AgentType
from app.tools.registry import AGENT_TOOL_ALLOWLISTS


class AgentRegistry:
    """Registry maintaining singleton instances of all specialized agents.

    Guarantees:
    - Stateless singletons: agents do not hold business or session state.
    - Strict allowlist validation: verifies each agent's allowed_tools against AGENT_TOOL_ALLOWLISTS.
    - Safe resolution: unknown agent types are rejected with ValueError.
    - Zero circular imports: self-contained within app.agents.
    """

    def __init__(self) -> None:
        self._agents: Dict[AgentType, BaseAgent] = {}
        self._initialize_agents()

    def _initialize_agents(self) -> None:
        """Instantiates and validates all specialized agents."""
        agents = [
            ChatAgent(),
            LeadAgent(),
            BookingAgent(),
            VoiceAgent(),
        ]
        for agent in agents:
            # Validate allowlist against canonical Phase 6A allowlist
            expected_tools = AGENT_TOOL_ALLOWLISTS.get(agent.agent_type, frozenset())
            if agent.allowed_tools != expected_tools:
                raise ValueError(
                    f"Agent '{agent.name}' allowlist {agent.allowed_tools} does not match "
                    f"expected canonical allowlist {expected_tools} for {agent.agent_type}."
                )
            self._agents[agent.agent_type] = agent

    def get_agent(self, agent_type: AgentType) -> BaseAgent:
        """Retrieves the specialized agent singleton instance for the given AgentType.

        Args:
            agent_type: The target AgentType enum.

        Returns:
            The corresponding BaseAgent instance.

        Raises:
            ValueError: If the agent_type is unrecognized or not registered.
        """
        if not isinstance(agent_type, AgentType) or agent_type not in self._agents:
            raise ValueError(f"Unknown or unregistered agent type: '{agent_type}'")
        return self._agents[agent_type]


# Singleton default registry instance
default_agent_registry = AgentRegistry()


def get_agent(agent_type: AgentType) -> BaseAgent:
    """Convenience accessor to retrieve a specialized agent from the default registry."""
    return default_agent_registry.get_agent(agent_type)
