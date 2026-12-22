"""Shared parsing for tool calls emitted by different model protocols."""

from __future__ import annotations

import json
from typing import Any

from nexus.model.adapter import ModelError, ToolCall


def parse_tool_call(raw: dict[str, Any]) -> ToolCall | None:
    """Normalise OpenAI/Ollama function-call shapes into one ToolCall."""
    if not isinstance(raw, dict):
        return None
    function = raw.get("function") or {}
    if not isinstance(function, dict):
        function = {}
    name = function.get("name") or raw.get("name") or ""
    if not name:
        return None
    args = function.get("arguments", raw.get("arguments"))
    if isinstance(args, str):
        if not args.strip():
            args = {}
        else:
            try:
                args = json.loads(args)
            except json.JSONDecodeError as exc:
                raise ModelError(
                    f"tool call for {name!r} had unparseable arguments"
                ) from exc
    if not isinstance(args, dict):
        args = {}
    return ToolCall(name=name, arguments=args, id=str(raw.get("id") or ""))
