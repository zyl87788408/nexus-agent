"""Headless view-model for the desktop UI.

The window itself is hard to test; the decisions it makes are not. Everything
that can be reasoned about without a display lives here - formatting a step,
deciding whether a button should be enabled, turning a runtime result into
lines of text - so the tkinter file stays a thin drawing layer.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from nexus import __version__
from nexus.core.i18n import Translator
from nexus.runtime.agent_loop import RunResult, Step
from nexus.runtime.task_runner import (
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
)


class Activity(str, Enum):
    IDLE = "idle"
    THINKING = "thinking"
    RUNNING_TOOL = "running_tool"
    DONE = "done"
    FAILED = "failed"
    CANCELLED = "cancelled"


# Statuses that describe a finished task, used to pick the right colour.
STATUS_COLOURS = {
    STATUS_COMPLETED: "#3fbf6f",
    STATUS_FAILED: "#e05555",
    STATUS_INTERRUPTED: "#e0a030",
    STATUS_CANCELLED: "#888888",
}


@dataclass
class ViewModel:
    """Observable state for one window."""

    goal: str = ""
    activity: Activity = Activity.IDLE
    task_id: str = ""
    steps: list[Step] = field(default_factory=list)
    status: str = "idle"
    summary: str = ""
    error: str = ""
    log: list[str] = field(default_factory=list)
    offline: bool = True
    model: str = ""
    engine_ready: bool = False
    warnings: list[str] = field(default_factory=list)
    language: str = "en"

    # ------------------------------------------------------------- queries
    @property
    def can_start(self) -> bool:
        return (self.activity in (Activity.IDLE, Activity.DONE,
                                  Activity.FAILED, Activity.CANCELLED)
                and bool(self.goal.strip()))

    @property
    def can_cancel(self) -> bool:
        return self.activity in (Activity.THINKING, Activity.RUNNING_TOOL)

    @property
    def status_colour(self) -> str:
        if self.activity == Activity.FAILED:
            return STATUS_COLOURS[STATUS_FAILED]
        if self.activity == Activity.DONE:
            return STATUS_COLOURS[STATUS_COMPLETED]
        if self.activity == Activity.CANCELLED:
            return STATUS_COLOURS[STATUS_CANCELLED]
        return STATUS_COLOURS.get(self.status, "#888888")

    @property
    def t(self) -> Translator:
        return Translator(self.language)

    def header(self) -> str:
        tr = self.t
        mode = tr("offline") if self.offline else tr("online")
        model = self.model or tr("no_model")
        engine = tr("engine_ready") if self.engine_ready else tr("engine_offline")
        return f"NEXUS {__version__}  |  {mode}  |  {model}  |  {engine}"

    def status_line(self) -> str:
        tr = self.t
        if self.activity == Activity.THINKING:
            return tr("thinking")
        if self.activity == Activity.RUNNING_TOOL and self.steps:
            return tr("running_tool", tool=self.steps[-1].tool)
        if self.activity == Activity.DONE:
            return tr("finished")
        if self.activity == Activity.CANCELLED:
            return tr("stop_cancelled")
        if self.activity == Activity.FAILED:
            return self.error or tr(
                "stopped", status=self.status_text())
        return tr("ready")

    def status_text(self) -> str:
        """Readable form of the runtime status code.

        Status codes are internal names ("model_returned_nothing"); showing
        them raw tells the user nothing about what to do.
        """
        key = f"stop_{self.status}"
        if self.t.has(key):
            return self.t(key)
        return self.status.replace("_", " ")

    def step_lines(self) -> list[str]:
        lines = []
        for step in self.steps:
            mark = self.t("mark_ok") if step.ok else self.t("mark_failed")
            detail = step.error if not step.ok else _summarise(step.output)
            lines.append(f"[{step.index:>2}] {mark} {step.tool}  {detail}")
        return lines

    # ------------------------------------------------------------ mutation
    def begin(self, goal: str) -> None:
        self.goal = goal
        self.steps = []
        self.summary = ""
        self.error = ""
        self.status = "running"
        self.activity = Activity.THINKING
        self.log = [self.t("task_started", goal=goal)]

    def on_step(self, step: Step) -> None:
        self.steps.append(step)
        self.activity = Activity.RUNNING_TOOL
        outcome = self.t("step_ok") if step.ok else str(step.error)
        self.log.append(self.t("log_step", index=step.index, tool=step.tool,
                               result=outcome))
        self.log = self.log[-300:]

    def finish(self, result: RunResult) -> None:
        self.summary = result.summary
        self.error = result.error
        self.status = result.status
        self.steps = result.steps or self.steps
        if result.status == STATUS_CANCELLED:
            self.activity = Activity.CANCELLED
        elif result.completed:
            self.activity = Activity.DONE
        else:
            self.activity = Activity.FAILED
        self.log.append(self.t("log_finished",
                               status=self.status_text()))
        if result.summary:
            self.log.append(self.t("summary", text=result.summary))


def _summarise(output: str, limit: int = 70) -> str:
    text = " ".join(output.split())
    return text[:limit] + ("..." if len(text) > limit else "")
