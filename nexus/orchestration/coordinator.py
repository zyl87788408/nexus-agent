"""Multi-agent coordination with bounded concurrency and isolated failures."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Callable

from nexus.agents.base import DEFAULT_PROFILES, AgentProfile


@dataclass
class SubTask:
    goal: str
    agent: str
    result: str = ""
    error: str = ""
    ok: bool = False

    def to_dict(self) -> dict:
        return {
            "goal": self.goal,
            "agent": self.agent,
            "ok": self.ok,
            "output": self.result,
            "error": self.error,
        }


@dataclass
class TeamResult:
    goal: str
    subtasks: list[SubTask] = field(default_factory=list)
    summary: str = ""
    conflicts: list[str] = field(default_factory=list)
    ok: bool = False

    def to_dict(self) -> dict:
        return {
            "goal": self.goal,
            "ok": self.ok,
            "summary": self.summary,
            "conflicts": self.conflicts,
            "subtasks": [task.to_dict() for task in self.subtasks],
        }


class Coordinator:
    def __init__(self, chat_fn: Callable[[list[dict]], str],
                 profiles: dict[str, AgentProfile] | None = None,
                 max_parallel: int = 1) -> None:
        self.chat = chat_fn
        self.profiles = profiles or DEFAULT_PROFILES
        self.max_parallel = max(1, int(max_parallel))

    def plan(self, goal: str, agents: list[str] | None = None) -> list[SubTask]:
        chosen = agents or list(self.profiles)
        unknown = [agent for agent in chosen if agent not in self.profiles]
        if unknown:
            raise ValueError(
                f"unknown specialist(s): {', '.join(sorted(unknown))}; "
                f"available: {', '.join(sorted(self.profiles))}")
        return [SubTask(goal=goal, agent=agent) for agent in chosen]

    def _run_one(self, task: SubTask) -> SubTask:
        profile = self.profiles[task.agent]
        messages = [
            {"role": "system", "content": profile.system_prompt},
            {"role": "user", "content": task.goal},
        ]
        try:
            task.result = str(self.chat(messages) or "").strip()
            task.ok = bool(task.result)
            if not task.ok:
                task.error = "empty response from specialist"
        except Exception as exc:
            task.error = f"{type(exc).__name__}: {exc}"
            task.ok = False
        return task

    def run(self, goal: str, agents: list[str] | None = None) -> TeamResult:
        subtasks = self.plan(goal, agents)
        with ThreadPoolExecutor(max_workers=self.max_parallel) as pool:
            completed = list(pool.map(self._run_one, subtasks))
        ok_tasks = [task for task in completed if task.ok]
        result = TeamResult(goal=goal, subtasks=completed)
        result.conflicts = self._detect_conflicts(ok_tasks)
        result.summary = self._merge(ok_tasks, completed)
        result.ok = bool(ok_tasks)
        return result

    @staticmethod
    def _merge(ok_tasks: list[SubTask], all_tasks: list[SubTask]) -> str:
        if not ok_tasks:
            errors = "; ".join(f"{task.agent}: {task.error}" for task in all_tasks)
            return f"No specialist produced a result ({errors})"
        blocks = [f"[{task.agent}]\n{task.result}" for task in ok_tasks]
        failed = [task for task in all_tasks if not task.ok]
        if failed:
            blocks.append("Failed specialists: " + ", ".join(
                f"{task.agent} ({task.error})" for task in failed))
        return "\n\n".join(blocks)

    @staticmethod
    def _detect_conflicts(tasks: list[SubTask]) -> list[str]:
        verdicts: dict[str, str] = {}
        for task in tasks:
            lowered = task.result.lower()
            if any(word in lowered for word in (
                    "cannot", "impossible", "not possible", "unsafe",
                    "拒绝", "不可行")):
                verdicts[task.agent] = "negative"
            elif any(word in lowered for word in (
                    "可以", "feasible", "possible", "approved", "可行")):
                verdicts[task.agent] = "positive"
        if {"positive", "negative"} <= set(verdicts.values()):
            return [
                "conflicting verdicts: "
                + ", ".join(f"{agent}={verdict}"
                            for agent, verdict in sorted(verdicts.items()))
            ]
        return []
