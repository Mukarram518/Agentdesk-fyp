"""Specialized Agent Modules for AgentDesk AI Orchestrator.

Provides the foundational agent abstractions, role-specific prompt instructions,
and central agent registry.
"""

from app.agents.base import BaseAgent
from app.agents.booking import BookingAgent
from app.agents.chat import ChatAgent
from app.agents.lead import LeadAgent
from app.agents.registry import AgentRegistry, default_agent_registry, get_agent
from app.agents.voice import VoiceAgent

__all__ = [
    "BaseAgent",
    "ChatAgent",
    "LeadAgent",
    "BookingAgent",
    "VoiceAgent",
    "AgentRegistry",
    "default_agent_registry",
    "get_agent",
]
