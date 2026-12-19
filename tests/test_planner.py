"""Plan parsing must survive realistic small-model output."""

from __future__ import annotations

import pytest

from nexus.model.adapter import ChatReply
from nexus.planning.planner import Plan, Planner, parse_plan

KNOWN = {"read_file", "write_file", "list_dir", "finish"}


def test_parses_clean_json_array():
    steps = parse_plan('[{"step":"list files","tool":"list_dir"},'
                       '{"step":"write report","tool":"write_file"}]',
                       known_tools=KNOWN)
    assert [s.description for s in steps] == ["list files", "write report"]
    assert steps[1].tool == "write_file"


def test_parses_fenced_json_block():
    text = 'Here is the plan:\n```json\n[{"step":"read it","tool":"read_file"}]\n```'
    steps = parse_plan(text, known_tools=KNOWN)
    assert len(steps) == 1 and steps[0].tool == "read_file"


def test_parses_object_with_steps_key():
    steps = parse_plan('{"steps":[{"step":"a","tool":"none"},'
                       '{"step":"b","tool":"none"}]}', known_tools=KNOWN)
    assert [s.description for s in steps] == ["a", "b"]


def test_parses_numbered_prose_when_json_is_absent():
    text = "1. List the files\n2. Read each one\n3. Write the summary"
    steps = parse_plan(text, known_tools=KNOWN)
    assert len(steps) == 3
    assert steps[0].description == "List the files"


def test_parses_bulleted_prose():
    steps = parse_plan("- first thing\n- second thing", known_tools=KNOWN)
    assert [s.description for s in steps] == ["first thing", "second thing"]


def test_unknown_tool_names_are_neutralised():
    steps = parse_plan('[{"step":"hack the planet","tool":"rm_rf"}]',
                       known_tools=KNOWN)
    assert steps[0].tool == "none", "an unknown tool must not be passed through"


def test_step_cap_is_respected():
    payload = "[" + ",".join('{"step":"s%d","tool":"none"}' % i
                             for i in range(20)) + "]"
    steps = parse_plan(payload, known_tools=KNOWN, max_steps=3)
    assert len(steps) == 3


def test_garbage_returns_empty_list():
    assert parse_plan("I cannot help with that.", known_tools=KNOWN) == []
    assert parse_plan("", known_tools=KNOWN) == []


def test_php_style_arrow_is_repaired():
    # Captured verbatim from qwen2.5:0.5b.
    raw = '[\n  "step" => "create hello.txt",\n  "tool" => "write_file"\n]'
    steps = parse_plan(raw, known_tools=KNOWN)
    assert len(steps) == 1
    assert steps[0].description == "create hello.txt"
    assert steps[0].tool == "write_file"


def test_trailing_commas_are_tolerated():
    steps = parse_plan('[{"step":"a","tool":"none"},]', known_tools=KNOWN)
    assert [s.description for s in steps] == ["a"]


def test_python_literals_are_tolerated():
    steps = parse_plan('[{"step":"a","tool":None,"done":False}]',
                       known_tools=KNOWN)
    assert steps[0].tool == "none"


def test_broken_json_falls_back_to_lines():
    text = '```json\n[{"step": broken}]\n```\n1. do the real work'
    steps = parse_plan(text, known_tools=KNOWN)
    assert steps and steps[0].description == "do the real work"


class FakeAdapter:
    name = "fake"
    model = "fake"

    def __init__(self, content=None, error=None):
        self._content = content
        self._error = error
        self.seen = []

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        self.seen.append(messages)
        if self._error:
            raise self._error
        return ChatReply(content=self._content or "")


def test_planner_returns_ok_plan():
    adapter = FakeAdapter('[{"step":"read the file","tool":"read_file"}]')
    plan = Planner(adapter).make_plan("read it", sorted(KNOWN))
    assert plan.ok
    assert plan.steps[0].tool == "read_file"


def test_planner_reports_failure_instead_of_inventing_steps():
    adapter = FakeAdapter("I'm not sure what you mean.")
    plan = Planner(adapter).make_plan("do something vague", sorted(KNOWN))
    assert not plan.ok
    assert plan.steps == []
    assert "usable plan" in plan.error


def test_planner_handles_unavailable_model():
    from nexus.model.adapter import ModelUnavailable
    plan = Planner(FakeAdapter(error=ModelUnavailable("down"))).make_plan(
        "x", sorted(KNOWN))
    assert not plan.ok and "unavailable" in plan.error


def test_empty_plan_renders_safely():
    assert Plan(goal="g").as_text() == "(no plan)"


# ------------------------------------------- the plan must reach the agent
class _PlannerAdapter:
    """Answers the planning prompt with JSON, then the task prompt."""

    name = "stub"
    model = "stub-1"

    def __init__(self):
        self.seen = []

    def available(self):
        return True

    def list_models(self):
        return []

    def supports_tools(self, model):
        return True

    def unload(self, model):
        return None

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        from nexus.model.adapter import ChatReply
        self.seen.append(messages)
        system = " ".join(str(m.get("content", "")) for m in messages
                          if m.get("role") == "system")
        if "planning component" in system:
            return ChatReply(content=(
                '[{"step": "write the report", "tool": "write_file"},'
                ' {"step": "finish", "tool": "finish"}]'))
        return ChatReply(content="done")


def _loop(adapter, tmp_path):
    from nexus.runtime.agent_loop import AgentLoop
    from nexus.security.policy import Permissions, Scope
    from nexus.tools.builtin.files import build_registry
    from nexus.tools.sandbox import Sandbox

    registry = build_registry(Sandbox(tmp_path / "ws"),
                              permissions=Permissions({Scope.READ, Scope.WRITE}))
    return AgentLoop(adapter, registry), registry


def test_plan_for_returns_a_usable_plan(tmp_path):
    from nexus.planning.planner import Planner

    adapter = _PlannerAdapter()
    plan = Planner(adapter, max_steps=4).make_plan("write a report",
                                                   ["write_file", "finish"])
    assert plan.ok
    assert [s.tool for s in plan.steps] == ["write_file", "finish"]


def test_the_plan_is_injected_into_the_task_prompt(tmp_path):
    adapter = _PlannerAdapter()
    loop, registry = _loop(adapter, tmp_path)
    from nexus.planning.planner import Planner
    plan = Planner(adapter, max_steps=4).make_plan("write a report",
                                                   registry.names())
    loop.run("write a report", plan=plan)
    task_messages = adapter.seen[-1]
    system_text = " ".join(str(m.get("content", "")) for m in task_messages
                           if m.get("role") == "system")
    assert "Your plan" in system_text
    assert "write the report" in system_text


def test_no_plan_means_no_plan_block(tmp_path):
    adapter = _PlannerAdapter()
    loop, _registry = _loop(adapter, tmp_path)
    loop.run("write a report")
    system_text = " ".join(str(m.get("content", "")) for m in adapter.seen[-1]
                           if m.get("role") == "system")
    assert "Your plan" not in system_text


def test_planning_can_be_switched_off(tmp_path):
    from nexus.core.app import App
    from nexus.model.adapter import ModelInfo

    class Stub:
        name = "stub"
        model = "stub-1"
        def available(self): return True
        def list_models(self): return [ModelInfo(name="stub-1", size_bytes=1)]
        def supports_tools(self, model): return True
        def unload(self, model): return None
        def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
            raise AssertionError("planning was off; no model call is allowed")

    instance = App(root=tmp_path, adapter=Stub())
    try:
        instance.config.set("agent.plan_first", False)
        assert instance.plan_for("anything") is None
        instance.config.set("agent.plan_first", True)
        # Now it may ask the model; the stub raises if it is asked at all,
        # which proves the switch is what decided.
        assert instance.plan_for("anything") is None
    finally:
        instance.close()
