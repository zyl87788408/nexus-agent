"""Replanning on failure: a stuck agent must get a second approach.

Before this was wired in, the replanner existed and was never called, so a
repeating agent always died with `repeated_action`. These tests pin the
behaviour that actually recovers it.
"""

from __future__ import annotations

import pytest

from nexus.model.adapter import ChatReply, ModelUnavailable, ToolCall
from nexus.planning.planner import Plan, PlanStep
from nexus.planning.replanner import Replanner, format_plan_for_model
from nexus.runtime.agent_loop import (
    STOP_BUDGET,
    STOP_FINISHED,
    STOP_REPEATED,
    AgentLoop,
)
from nexus.security.policy import Permissions, Scope
from nexus.tools.builtin.files import build_registry
from nexus.tools.sandbox import Sandbox


class Scripted:
    name = "scripted"
    model = "scripted-1"

    def __init__(self, replies):
        self._replies = list(replies)
        self.calls = 0

    def available(self): return True
    def list_models(self): return []
    def supports_tools(self, m): return True
    def unload(self, m): return None

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        self.calls += 1
        if not self._replies:
            return ChatReply(content="")
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class FixedReplanner:
    """A replanner that returns a known plan, so the test is deterministic."""

    def __init__(self, steps=None, error=None, raises=None):
        self._steps = steps or []
        self._error = error
        self._raises = raises
        self.calls = []

    def revise(self, goal, completed, failure, tool_names):
        self.calls.append({"goal": goal, "failure": failure,
                           "completed": len(completed)})
        if self._raises:
            raise self._raises
        return Plan(goal=goal, steps=self._steps, error=self._error or "")


@pytest.fixture
def sandbox(tmp_path):
    return Sandbox(tmp_path / "ws")


def make_loop(sandbox, replies, replanner=None, repeat_limit=2, max_steps=6):
    reg = build_registry(sandbox,
                         permissions=Permissions({Scope.READ, Scope.WRITE}))
    adapter = Scripted(replies)
    return AgentLoop(adapter, reg, max_steps=max_steps,
                     repeat_limit=repeat_limit, replanner=replanner)


def test_repeated_call_still_stops_without_a_replanner(sandbox):
    loop = make_loop(sandbox, [
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])] * 5)
    result = loop.run("do nothing useful")
    assert result.status == STOP_REPEATED
    assert not result.completed


def test_replanner_is_invoked_and_the_task_then_finishes(sandbox):
    replanner = FixedReplanner(steps=[
        PlanStep(index=1, description="give up gracefully", tool="finish")])
    loop = make_loop(sandbox, [
        # Three identical calls reach repeat_limit=2 and trigger a replan.
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})]),
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})]),
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "recovered"})]),
    ], replanner=replanner, repeat_limit=2)
    result = loop.run("inspect the workspace")
    assert replanner.calls, "the replanner must actually be consulted"
    assert result.status == STOP_FINISHED
    assert result.summary == "recovered"


def test_replanner_receives_the_failure_context(sandbox):
    replanner = FixedReplanner(steps=[
        PlanStep(index=1, description="x", tool="finish")])
    loop = make_loop(sandbox, [
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})]),
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})]),
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "ok"})]),
    ], replanner=replanner, repeat_limit=2)
    loop.run("the goal")
    call = replanner.calls[0]
    assert call["goal"] == "the goal"
    assert "list_dir" in call["failure"]


def test_a_failing_replanner_does_not_hide_the_repeat(sandbox):
    replanner = FixedReplanner(raises=RuntimeError("replanner exploded"))
    loop = make_loop(sandbox, [
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])] * 5,
        replanner=replanner, repeat_limit=2)
    result = loop.run("goal")
    assert result.status == STOP_REPEATED, "the original stop reason stands"


def test_an_unusable_plan_keeps_the_original_stop_reason(sandbox):
    replanner = FixedReplanner(error="model returned nothing usable")
    loop = make_loop(sandbox, [
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])] * 5,
        replanner=replanner, repeat_limit=2)
    result = loop.run("goal")
    assert result.status == STOP_REPEATED


def test_replanning_is_bounded(sandbox):
    """max_replans=1 means one rescue, not an infinite retry loop."""
    replanner = FixedReplanner(steps=[
        PlanStep(index=1, description="y", tool="none")])
    replies = [ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])] * 12
    loop = make_loop(sandbox, replies, replanner=replanner, repeat_limit=2,
                     max_steps=12)
    loop.max_replans = 1
    loop.run("goal")
    assert len(replanner.calls) == 1


def test_replanner_disabled_by_zero_budget(sandbox):
    replanner = FixedReplanner(steps=[PlanStep(index=1, description="z",
                                               tool="finish")])
    loop = make_loop(sandbox, [
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])] * 5,
        replanner=replanner, repeat_limit=2)
    loop.max_replans = 0
    result = loop.run("goal")
    assert result.status == STOP_REPEATED
    assert not replanner.calls


# ------------------------------------------------------------ replanner itself
class RawModel:
    name = "raw"
    model = "raw"

    def __init__(self, content=None, error=None):
        self._content = content
        self._error = error

    def available(self): return True
    def list_models(self): return []
    def supports_tools(self, m): return True
    def unload(self, m): return None

    def chat(self, messages, **kwargs):
        if self._error:
            raise self._error
        return ChatReply(content=self._content or "")


def test_replanner_parses_a_valid_revision():
    plan = Replanner(RawModel('[{"step":"try another file","tool":"read_file"}]')
                     ).revise("goal", [], "it failed", ["read_file", "finish"])
    assert plan.ok
    assert plan.steps[0].tool == "read_file"


def test_replanner_reports_unusable_output():
    plan = Replanner(RawModel("Sorry, I cannot help.")).revise(
        "goal", [], "failed", ["finish"])
    assert not plan.ok
    assert plan.steps == []


def test_replanner_survives_an_unavailable_model():
    plan = Replanner(RawModel(error=ModelUnavailable("down"))).revise(
        "goal", [], "failed", ["finish"])
    assert not plan.ok
    assert "unavailable" in plan.error


def test_plan_rendering_for_prompts():
    plan = Plan(goal="g", steps=[PlanStep(index=1, description="d",
                                          tool="finish")])
    text = format_plan_for_model(plan)
    assert "Your plan" in text and "finish" in text
    assert format_plan_for_model(Plan(goal="g")) == ""
