"""Domain exceptions for the controlled tool system.

These exceptions maintain safe boundaries and avoid leaking internal
implementation details or database specifics to callers and LLMs.
"""


class ToolError(Exception):
    """Base exception for all tool-related errors."""

    def __init__(self, message: str = "A tool error occurred.", error_code: str = "TOOL_ERROR"):
        super().__init__(message)
        self.message = message
        self.error_code = error_code


class ToolNotFoundError(ToolError):
    """Raised when a requested tool is not found in the registry."""

    def __init__(self, name: str):
        super().__init__(
            message=f"Tool '{name}' is not recognized.",
            error_code="TOOL_NOT_FOUND",
        )
        self.tool_name = name


class ToolUnauthorizedError(ToolError):
    """Raised when an agent is not authorized to execute a requested tool."""

    def __init__(self, message: str = "Agent is not authorized to execute this tool."):
        super().__init__(
            message=message,
            error_code="TOOL_UNAUTHORIZED",
        )


class ToolValidationError(ToolError):
    """Raised when tool arguments fail schema validation."""

    def __init__(self, message: str = "Tool arguments failed validation."):
        super().__init__(
            message=message,
            error_code="TOOL_VALIDATION_ERROR",
        )


class ToolExecutionError(ToolError):
    """Raised when an unhandled exception occurs during tool execution."""

    def __init__(self, message: str = "An error occurred during tool execution."):
        super().__init__(
            message=message,
            error_code="TOOL_EXECUTION_ERROR",
        )


class DuplicateToolError(ToolError):
    """Raised when a tool registration attempts to overwrite an existing tool inappropriately."""

    def __init__(self, message: str = "Tool is already registered."):
        super().__init__(
            message=message,
            error_code="DUPLICATE_TOOL_REGISTRATION",
        )
