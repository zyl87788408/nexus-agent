"""Goal decomposition that tolerates unreliable model output.

A separate planner is worth having even though the agent loop can act without
one: an explicit plan gives the user something reviewable *before* file writes
happen, and gives the loop a checklist to detect "I am going in circles".

Small models routinely ignore format instructions, so the parser accepts a JSON
array, a fenced block, a lone object, or numbered prose lines. When nothing
usable comes back the planner returns an empty plan and says so - it never
invents steps the model did not produce.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from nexus.model.adapter import ModelAdapter, ModelUnavailable

PLANNER_PROMPT = (
    "You are a planning component. Break the user's goal into a short ordered "
    "list of concrete steps.\n"
    "Reply with JSON only - an array of objects, each with keys "
    '"step" (short action description) and "tool" (the tool name to use, or '
    '"none" if no tool is needed).\n'
    "Use at most {max_steps} steps. Do not explain.\n"
    "Available tools: {tools}"
)


@dataclass
class PlanStep:
    index: int
    description: str
    tool: str = "none"
    done: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {"index": self.index, "step": self.description,
                "tool": self.tool, "done": self.done}


@dataclass
class Plan:
    goal: str
    steps: list[PlanStep] = field(default_factory=list)
    raw: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.steps) and not self.error

    def to_dict(self) -> dict[str, Any]:
        return {"goal": self.goal, "ok": self.ok, "error": self.error,
                "steps": [s.to_dict() for s in self.steps]}

    def as_text(self) -> str:
        if not self.steps:
            return "(no plan)"
        return "\n".join(f"{i}. {s.description}"
                         + (f" [{s.tool}]" if s.tool != "none" else "")
                         for i, s in enumerate(self.steps, 1))


class Planner:
    def __init__(self, adapter: ModelAdapter, *, max_steps: int = 6,
                 temperature: float = 0.1) -> None:
        self.adapter = adapter
        self.max_steps = max_steps
        self.temperature = temperature

    def make_plan(self, goal: str, tool_names: list[str]) -> Plan:
        prompt = PLANNER_PROMPT.format(
            max_steps=self.max_steps,
            tools=", ".join(tool_names) or "none",
        )
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": goal},
        ]
        try:
            reply = self.adapter.chat(messages, temperature=self.temperature)
        except ModelUnavailable as exc:
            return Plan(goal=goal, error=f"planner unavailable: {exc}")

        steps = parse_plan(reply.content, known_tools=set(tool_names),
                           max_steps=self.max_steps)
        if not steps:
            return Plan(goal=goal, raw=reply.content,
                        error="the model did not return a usable plan")
        return Plan(goal=goal, steps=steps, raw=reply.content)


def parse_plan(text: str, *, known_tools: set[str] | None = None,
               max_steps: int = 6) -> list[PlanStep]:
    """Extract steps from whatever shape the model produced."""
    if not text or not text.strip():
        return []
    known = known_tools or set()
    candidates = _json_candidates(text)

    for payload in candidates:
        steps = _from_json(payload, known, max_steps)
        if steps:
            return steps

    return _from_lines(text, known, max_steps)


def _json_candidates(text: str) -> list[Any]:
    """Every JSON-ish region in the reply, most specific first."""
    found: list[Any] = []
    blocks = [m.group(1).strip()
              for m in re.finditer(r"```(?:json)?\s*(.+?)```", text, re.S)]
    regions = list(blocks)
    for open_ch, close_ch in (("[", "]"), ("{", "}")):
        start, end = text.find(open_ch), text.rfind(close_ch)
        if 0 <= start < end:
            regions.append(text[start:end + 1])

    for region in regions:
        for attempt in (region, _repair(region)):
            try:
                found.append(json.loads(attempt))
                break
            except json.JSONDecodeError:
                continue
    return found


def _repair(text: str) -> str:
    """Fix the malformed JSON small models actually emit.

    Observed from qwen2.5:0.5b: PHP-style ``=>`` instead of ``:``, trailing
    commas, and Python-style ``None``/``True``. These are cheap to correct and
    expensive to lose - a correct plan thrown away because of a colon.
    """
    fixed = text.replace("=>", ":")
    fixed = re.sub(r",(\s*[\]}])", r"\1", fixed)
    fixed = re.sub(r"\bNone\b", "null", fixed)
    fixed = re.sub(r"\bTrue\b", "true", fixed)
    fixed = re.sub(r"\bFalse\b", "false", fixed)
    # A bracketed list of key/value pairs is really one object.
    stripped = fixed.strip()
    if stripped.startswith("[") and stripped.endswith("]"):
        inner = stripped[1:-1].strip()
        if inner.count(":") and not re.search(r"[\[\{}]", inner):
            fixed = "{" + inner + "}"
    return fixed


def _from_json(payload: Any, known: set[str], max_steps: int) -> list[PlanStep]:
    if isinstance(payload, dict):
        for key in ("steps", "plan", "tasks", "actions"):
            if isinstance(payload.get(key), list):
                payload = payload[key]
                break
        else:
            # A lone step object (often what a small model emits) is a plan of
            # length one, not a parse failure.
            if any(k in payload for k in ("step", "description", "action", "task")):
                payload = [payload]
            else:
                return []
    if not isinstance(payload, list):
        return []

    steps: list[PlanStep] = []
    for item in payload[:max_steps]:
        if isinstance(item, str):
            description, tool = item.strip(), "none"
        elif isinstance(item, dict):
            description = str(
                item.get("step") or item.get("description")
                or item.get("action") or item.get("task") or ""
            ).strip()
            tool = str(item.get("tool") or "none").strip()
        else:
            continue
        if not description:
            continue
        if known and tool not in known:
            tool = "none"
        steps.append(PlanStep(index=len(steps) + 1, description=description,
                              tool=tool))
    return steps


def _from_lines(text: str, known: set[str], max_steps: int) -> list[PlanStep]:
    """Last resort: numbered or bulleted prose lines."""
    steps: list[PlanStep] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        match = re.match(r"^(?:\d+[.)]|[-*])\s+(.+)$", stripped)
        if not match:
            continue
        description = match.group(1).strip()
        tool = "none"
        inline = re.search(r"\[([a-z_]+)\]$", description)
        if inline:
            description = description[:inline.start()].strip()
            if inline.group(1) in known:
                tool = inline.group(1)
        if description:
            steps.append(PlanStep(index=len(steps) + 1,
                                  description=description, tool=tool))
        if len(steps) >= max_steps:
            break
    return steps
