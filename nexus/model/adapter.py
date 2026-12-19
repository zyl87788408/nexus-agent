"""Model-agnostic interface between the runtime and a local inference engine.

Everything above this layer is written against :class:`ModelAdapter`, so adding
llama.cpp, vLLM or any other local engine later does not touch the agent loop,
the planner or the tools. Providers must raise :class:`ModelUnavailable` rather
than returning invented text: the runtime treats a fabricated answer as a
correctness bug, not a convenience.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol, runtime_checkable


class ModelUnavailable(RuntimeError):
    """The engine cannot serve a request (not running, model missing...)."""


class ModelError(RuntimeError):
    """The engine answered, but with something unusable."""


@dataclass
class ToolCall:
    """A tool invocation the model asked for."""

    name: str
    arguments: dict[str, Any]
    id: str = ""

    def to_wire(self) -> dict[str, Any]:
        return {
            "id": self.id or f"call_{self.name}",
            "type": "function",
            "function": {"name": self.name, "arguments": self.arguments},
        }


@dataclass
class ChatReply:
    """One model turn: prose, tool calls, or both."""

    content: str = ""
    tool_calls: list[ToolCall] = field(default_factory=list)
    model: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def wants_tools(self) -> bool:
        return bool(self.tool_calls)


@dataclass
class ModelInfo:
    name: str
    size_bytes: int = 0
    parameter_size: str = ""
    quantization: str = ""
    family: str = ""
    context_length: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "size_bytes": self.size_bytes,
            "parameter_size": self.parameter_size,
            "quantization": self.quantization,
            "family": self.family,
            "context_length": self.context_length,
        }


@runtime_checkable
class ModelAdapter(Protocol):
    """Contract every local inference backend must satisfy."""

    name: str

    def available(self) -> bool:
        """True when the engine is reachable right now."""

    def list_models(self) -> list[ModelInfo]:
        """Models installed locally. Raises ModelUnavailable if unreachable."""

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ChatReply:
        """One completion turn. May return tool calls instead of prose."""

    def supports_tools(self, model: str) -> bool:
        """Whether this model can emit structured tool calls."""

    def unload(self, model: str) -> bool:
        """Free VRAM/RAM held by ``model``, if the engine supports it."""
