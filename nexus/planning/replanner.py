"""Revising a plan after a step fails.

Retrying a failed step unchanged usually fails identically. The replanner feeds
the failure back and asks only for the *remaining* work, so the model cannot
silently restart a task that already made progress.
"""

from __future__ import annotations

import json
from typing import Any

from nexus.model.adapter import ModelAdapter, ModelUnavailable
from nexus.planning.planner import Plan, PlanStep, parse_plan

REPLAN_PROMPT = (
    "A step of your plan failed. Produce a revised plan for the REMAINING work "
    "only - do not repeat steps that already succeeded.\n"
    "Reply with JSON only: an array of objects with keys 'step' and 'tool'.\n"
    "Use at most {max_steps} steps. Do not explain.\n"
    "Available tools: {tools}"
)


class Replanner:
    def __init__(self, adapter: ModelAdapter, *, max_steps: int = 6,
                 temperature: float = 0.2) -> None:
        self.adapter = adapter
        self.max_steps = max_steps
        self.temperature = temperature

    def revise(self, goal: str, completed: list[PlanStep],
               failure: str, tool_names: list[str]) -> Plan:
        done_text = "\n".join(f"- {s.description}" for s in completed) or "(none)"
        prompt = REPLAN_PROMPT.format(max_steps=self.max_steps,
                                      tools=", ".join(tool_names) or "none")
        messages = [
            {"role": "system", "content": prompt},
            {"role": "user", "content":
                f"Goal: {goal}\nAlready done:\n{done_text}\n"
                f"Failure: {failure}\nWhat are the next steps?"},
        ]
        try:
            reply = self.adapter.chat(messages, temperature=self.temperature)
        except ModelUnavailable as exc:
            return Plan(goal=goal, error=f"replanner unavailable: {exc}")

        steps = parse_plan(reply.content, known_tools=set(tool_names),
                           max_steps=self.max_steps)
        if not steps:
            return Plan(goal=goal, raw=reply.content,
                        error="the model did not return a usable revised plan")
        return Plan(goal=goal, steps=steps, raw=reply.content)


def plan_context(plan: Plan) -> dict[str, Any]:
    """Compact serialisable form for prompts and checkpoints."""
    return {
        "goal": plan.goal,
        "steps": [{"index": s.index, "step": s.description, "tool": s.tool}
                  for s in plan.steps],
    }


def format_plan_for_model(plan: Plan) -> str:
    """Text injected into the agent prompt so the plan and the loop agree."""
    if not plan.steps:
        return ""
    return ("Your plan:\n" + json.dumps(plan_context(plan), ensure_ascii=False)
            + "\nWork through it in order, adjusting if a step fails.")
