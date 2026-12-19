"""Declarative specialist profiles for bounded multi-agent execution."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class AgentProfile:
    name: str
    role: str
    system_prompt: str
    tools: tuple[str, ...] = ()


@dataclass
class AgentTask:
    goal: str
    assigned_to: str = ""
    status: str = "pending"
    output: str = ""
    error: str = ""


DEFAULT_PROFILES: dict[str, AgentProfile] = {
    "researcher": AgentProfile(
        name="researcher",
        role="researcher",
        system_prompt=(
            "You are the research specialist. Gather and summarize the facts "
            "needed for the goal. Separate facts from assumptions and be concise."
        ),
    ),
    "engineer": AgentProfile(
        name="engineer",
        role="engineer",
        system_prompt=(
            "You are the engineering specialist. Produce a concrete, executable "
            "solution or artifact plan with exact steps and risks."
        ),
    ),
    "reviewer": AgentProfile(
        name="reviewer",
        role="reviewer",
        system_prompt=(
            "You are the review specialist. Check the goal and proposed solution "
            "for errors, missing evidence, safety gaps and contradictions. "
            "Give a clear verdict."
        ),
    ),
}
