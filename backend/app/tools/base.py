"""Base tool abstractions, immutable execution context, and serialization utilities.

Provides the foundational contract for all controlled tools exposed to AI agents:
- ToolExecutionContext: strictly frozen dataclass for server-verified tenant identity.
- ToolResult: standardized result structure with safe JSON serialization.
- safe_json_serialize: recursive conversion of primitives, UUIDs, datetimes, and Enums.
- BaseTool: abstract base class compiling Pydantic argument schemas to ToolDefinition.
"""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime, time
import enum
import json
from typing import Any, Dict, Optional, Type
import uuid

from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.orchestrator.schemas import AgentType, ChannelType
from app.providers.llm.schemas import ToolDefinition


def safe_json_serialize(data: Any) -> Any:
    """Recursively converts supported values into JSON-safe representations.

    Supported types:
    - JSON primitives: None, bool, int, float, str
    - Collections: dict, list, tuple, set, frozenset
    - Identifiers & time: uuid.UUID, datetime, date, time
    - Enumerations: enum.Enum

    Guarantees:
    - Dictionary keys are validated against supported JSON-compatible scalar types
      (str, int, float, bool, UUID, Enum) and checked for collisions after
      string conversion to prevent silent data overwrites.
    - Set and frozenset collections are sorted deterministically based on
      canonical JSON representations of their serialized elements.
    - Raises TypeError for unsupported complex or ORM model objects and invalid keys.
    - Raises ValueError on dictionary key collisions.
    """
    if data is None or isinstance(data, (bool, str, int, float)):
        return data
    if isinstance(data, dict):
        result: Dict[str, Any] = {}
        for k, v in data.items():
            if not isinstance(k, (str, int, float, bool, uuid.UUID, enum.Enum)):
                raise TypeError(
                    f"Unsupported dictionary key type '{type(k).__name__}' for tool output. "
                    "Keys must be JSON-compatible scalar types."
                )
            key_str = str(k.value) if isinstance(k, enum.Enum) else str(k)
            if key_str in result:
                raise ValueError(
                    f"Dictionary key collision detected during serialization: "
                    f"key '{key_str}' already exists."
                )
            result[key_str] = safe_json_serialize(v)
        return result
    if isinstance(data, (list, tuple)):
        return [safe_json_serialize(v) for v in data]
    if isinstance(data, (set, frozenset)):
        serialized_items = [safe_json_serialize(v) for v in data]
        return sorted(serialized_items, key=lambda x: json.dumps(x, sort_keys=True))
    if isinstance(data, uuid.UUID):
        return str(data)
    if isinstance(data, (datetime, date, time)):
        return data.isoformat()
    if isinstance(data, enum.Enum):
        return safe_json_serialize(data.value)
    raise TypeError(
        f"Object of type '{type(data).__name__}' is not JSON serializable for tool output. "
        "Arbitrary complex objects and ORM model instances must not be serialized."
    )


@dataclass(frozen=True)
class ToolExecutionContext:
    """Server-verified, strictly immutable execution context for tool invocations.

    Guarantees:
    - business_id, conversation_id, agent_type, channel, and user_id are strictly frozen.
    - Zero open-ended mutable collections (lists/dicts) are attached.
    - The AsyncSession reference is frozen on the dataclass (though the underlying
      SQLAlchemy session manages its own database connection state).
    """

    db: AsyncSession
    business_id: uuid.UUID
    agent_type: AgentType
    channel: ChannelType
    user_id: Optional[uuid.UUID] = None
    conversation_id: Optional[uuid.UUID] = None
    arq_pool: Optional[Any] = field(default=None, repr=False, compare=False)
    latest_user_message: Optional[str] = None
    turn_nonce: Optional[str] = None


@dataclass
class ToolResult:
    """Standardized result produced by a controlled tool execution."""

    success: bool
    data: Optional[Dict[str, Any]] = None
    formatted_text: str = ""
    error: Optional[str] = None
    error_code: Optional[str] = None
    metadata: Optional[Dict[str, Any]] = None

    def to_safe_dict(self) -> Dict[str, Any]:
        """Serializes the result ensuring all nested values are JSON-serializable."""
        return {
            "success": self.success,
            "data": safe_json_serialize(self.data) if self.data is not None else None,
            "formatted_text": self.formatted_text,
            "error": self.error,
            "error_code": self.error_code,
            "metadata": safe_json_serialize(self.metadata) if self.metadata is not None else {},
        }


class BaseTool(ABC):
    """Abstract base class for all AgentDesk controlled tools.

    Subclasses must define:
    - name: Unique identifier for tool lookup and invocation.
    - description: Clear functional description exposed to the LLM.
    - args_schema: Pydantic model enforcing argument boundaries.
    - execute: Async execution method operating within trusted ToolExecutionContext.
    """

    name: str
    description: str
    args_schema: Type[BaseModel]

    def get_tool_definition(self) -> ToolDefinition:
        """Compiles the Pydantic argument schema into a provider-compatible ToolDefinition.

        Ensures additionalProperties is False to prevent argument injection attacks.
        """
        json_schema = self.args_schema.model_json_schema()
        properties = json_schema.get("properties", {})
        required = json_schema.get("required", [])

        return ToolDefinition.from_function(
            name=self.name,
            description=self.description,
            parameters={
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False,
            },
        )

    @abstractmethod
    async def execute(
        self,
        args: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolResult:
        """Executes tool logic with validated arguments and trusted server context."""
        raise NotImplementedError
