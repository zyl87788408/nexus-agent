"""Tool registration, permission enforcement and invocation.

Every call passes: known tool -> permission scope -> optional human confirmation
-> sandboxed handler. Failures come back as structured results instead of
exceptions, because a broken tool must not kill a running task, and a refusal
must be visible to the model so it can choose another approach.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from nexus.security.audit import AuditLog
from nexus.security.policy import (
    ConfirmationDenied,
    Confirmer,
    Permissions,
    Scope,
)
from nexus.tools.sandbox import Sandbox, SandboxViolation


@dataclass
class ToolResult:
    ok: bool
    output: Any = None
    error: str = ""
    tool: str = ""
    denied: bool = False

    def to_message(self) -> str:
        """Compact text handed back to the model as the observation."""
        if self.ok:
            if isinstance(self.output, str):
                return self.output
            return json.dumps(self.output, ensure_ascii=False, default=str)
        return f"ERROR: {self.error}"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "output": self.output,
            "error": self.error,
            "tool": self.tool,
            "denied": self.denied,
        }


@dataclass
class ToolSpec:
    name: str
    description: str
    handler: Callable[..., Any]
    scope: Scope | str = Scope.READ
    parameters: dict[str, Any] = field(default_factory=dict)
    dangerous: bool = False
    # A tool with no side effects (signalling completion, pure arithmetic)
    # must keep working under the narrowest permission set, otherwise the agent
    # can be starved of the only way it has to stop cleanly.
    always_allowed: bool = False

    def schema(self) -> dict[str, Any]:
        """OpenAI-style function schema for the model."""
        params = self.parameters or {"type": "object", "properties": {}}
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": params,
            },
        }


class ToolRegistry:
    def __init__(
        self,
        sandbox: Sandbox,
        permissions: Permissions | None = None,
        confirmer: Confirmer | None = None,
        audit: AuditLog | None = None,
    ) -> None:
        self.sandbox = sandbox
        self.permissions = permissions or Permissions()
        self.confirmer = confirmer or Confirmer()
        self.audit = audit
        self._tools: dict[str, ToolSpec] = {}

    # ------------------------------------------------------------- registry
    def register(self, spec: ToolSpec) -> None:
        if not spec.name or not callable(spec.handler):
            raise ValueError("a tool needs a name and a callable handler")
        if spec.name in self._tools:
            raise ValueError(f"tool {spec.name!r} is already registered")
        Scope.parse(spec.scope)
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def names(self) -> list[str]:
        return sorted(self._tools)

    def schemas(self, names: set[str] | list[str] | tuple[str, ...] | None = None
                ) -> list[dict[str, Any]]:
        """Only permitted tools, optionally restricted to a routed task scope."""
        selected = set(names) if names is not None else None
        return [
            t.schema() for t in self._tools.values()
            if self._permitted(t) and (selected is None or t.name in selected)
        ]

    def describe(self) -> list[dict[str, Any]]:
        return [
            {"name": t.name, "description": t.description,
             "scope": str(Scope.parse(t.scope).value),
             "dangerous": t.dangerous,
             "allowed": self._permitted(t)}
            for t in self._tools.values()
        ]

    # ----------------------------------------------------------- invocation
    def call(self, name: str, arguments: dict[str, Any] | None = None,
             **kwargs: Any) -> ToolResult:
        args = dict(arguments or {})
        args.update(kwargs)

        spec = self._tools.get(name)
        if spec is None:
            return self._deny(name, f"unknown tool {name!r}", 0)

        args = _normalise_arguments(spec, args)

        if not self._permitted(spec):
            return self._deny(
                name,
                f"tool {name!r} requires the {Scope.parse(spec.scope).value!r} "
                f"permission, which is not granted",
                1,
            )

        if spec.dangerous:
            try:
                approved = self.confirmer.confirm(
                    name, json.dumps(args, ensure_ascii=False)[:500]
                )
            except ConfirmationDenied as exc:
                return self._deny(name, str(exc), 3)
            if not approved:
                return self._deny(name, "the user declined this action", 3)

        try:
            output = spec.handler(**args)
        except SandboxViolation as exc:
            return self._deny(name, f"sandbox refused: {exc}", 2)
        except TypeError as exc:
            return self._fail(name, f"invalid arguments: {exc}")
        except FileNotFoundError as exc:
            return self._fail(name, str(exc))
        except Exception as exc:
            return self._fail(name, f"{type(exc).__name__}: {exc}")

        if self.audit:
            self.audit.record("tool_ok", tool=name, args=args)
        return ToolResult(ok=True, output=output, tool=name)

    # ----------------------------------------------------------- internals
    def _permitted(self, spec: ToolSpec) -> bool:
        return spec.always_allowed or self.permissions.allows(spec.scope)

    def _deny(self, name: str, reason: str, code: int) -> ToolResult:
        if self.audit:
            self.audit.record("tool_denied", tool=name, reason=reason, code=code)
        return ToolResult(ok=False, error=reason, tool=name, denied=True)

    def _fail(self, name: str, reason: str) -> ToolResult:
        if self.audit:
            self.audit.record("tool_error", tool=name, reason=reason)
        return ToolResult(ok=False, error=reason, tool=name)


# Small models rename arguments constantly ("file" for "path", "text" for
# "content"). Rejecting those turns a solvable task into a failed one, so the
# keys are mapped onto the declared names before the handler is called.
ARGUMENT_ALIASES = {
    "path": ("file", "filename", "filepath", "file_path", "dir", "directory",
             "name"),
    "content": ("text", "data", "body", "contents", "value"),
    "pattern": ("glob", "glob_pattern", "query"),
    "summary": ("message", "result", "answer", "output"),
    "command": ("cmd", "expression", "expr"),
}


def _normalise_arguments(spec: ToolSpec, args: dict[str, Any]) -> dict[str, Any]:
    """Map misspelled keys onto the tool's declared parameters, drop the rest.

    Unknown keys are dropped rather than passed through: a stray key would make
    the handler raise ``TypeError`` and lose an otherwise valid call.
    """
    declared = set((spec.parameters or {}).get("properties", {}))
    if not declared:
        return args

    clean: dict[str, Any] = {}
    leftovers: dict[str, Any] = {}
    for key, value in args.items():
        if key in declared:
            clean[key] = value
        else:
            leftovers[key] = value

    for target, spellings in ARGUMENT_ALIASES.items():
        if target not in declared or target in clean:
            continue
        for spelling in spellings:
            if spelling in leftovers:
                clean[target] = leftovers.pop(spelling)
                break
    return clean
