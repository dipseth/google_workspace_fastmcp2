"""Report a tool that failed as a failed MCP call.

Most tools here answer a failure with an ordinary result: ``success: false``, an
``error`` field, or text starting with a cross. The client then sees a call that
worked. This middleware finds those answers and sets ``isError`` on them; the
content is left alone, so nothing a tool explained is lost.
"""

import json
from typing import Any, Optional

from fastmcp.server.middleware import Middleware, MiddlewareContext

_FAILURE_PREFIXES = (
    "❌",
    "SandboxError:",
    "Search failed:",
    "Fetch failed:",
    "Analytics failed:",
    "Failed to get response details:",
)

# Set by batch tools to say how much of the batch worked.
_PARTIAL_SUCCESS_FIELDS = (
    "successful",
    "successful_count",
    "successful_items",
    "successfulOperations",
    "successfulUploads",
    "successfulMoves",
    "successfulCopies",
    "successfulDeletes",
    "totalCopied",
    "eventsCreated",
    "eventsDeleted",
    "contacts_modified",
    "contacts_created",
)


def failure_message(value: Any) -> Optional[str]:
    """What went wrong, if ``value`` is a tool's answer that reports a failure.

    Accepts structured content, text, or a list of text content blocks. A batch
    that partly worked is not a failure: its answer lists both halves, and an
    error would invite a retry of what already happened.
    """
    if isinstance(value, dict):
        if set(value) == {"result"}:  # FastMCP's wrapper around a plain value
            return failure_message(value["result"])
        return _dict_failure(value)
    if isinstance(value, str):
        text = value.lstrip()
        if text.startswith(_FAILURE_PREFIXES):
            return text
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
            except ValueError:
                return None
            return _dict_failure(parsed)
        return None
    if isinstance(value, (list, tuple)) and len(value) == 1:
        block = value[0]
        text = block.get("text") if isinstance(block, dict) else None
        return failure_message(text or getattr(block, "text", None))
    return None


def _dict_failure(value: dict) -> Optional[str]:
    # The user said no. The tool did what it was told, and an error would invite
    # a retry of something they just refused.
    if value.get("cancelled") is True:
        return None
    if any(value.get(field) for field in _PARTIAL_SUCCESS_FIELDS):
        return None
    error = value.get("error")
    if "success" in value:
        if value["success"] is not False:
            return None
    elif value.get("status") != "error":
        if not (isinstance(error, str) and error):
            return None
        # A read that returned rows and also a warning still answered.
        if any(isinstance(v, list) and v for v in value.values()):
            return None
    return str(error or value.get("message") or "The tool reported a failure")


class ToolOutcomeMiddleware(Middleware):
    """Add last, so that every other middleware sees the corrected result."""

    # Its answer is whatever the block returned, and it reports its own failures.
    _SKIP = frozenset({"execute"})

    async def on_call_tool(self, context: MiddlewareContext, call_next):
        result = await call_next(context)
        if context.message.name in self._SKIP or getattr(result, "is_error", True):
            return result
        structured = getattr(result, "structured_content", None)
        if failure_message(structured if structured is not None else result.content):
            result.is_error = True
        return result
