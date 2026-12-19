"""Agent loop behaviour with a scripted model.

No real inference here: these tests pin the control flow (guards, stop
conditions, observation plumbing) so they stay fast and deterministic.
"""

from __future__ import annotations

import threading

import pytest

from nexus.model.adapter import ChatReply, ModelUnavailable, ToolCall
from nexus.runtime.agent_loop import (
    STOP_BUDGET,
    STOP_CANCELLED,
    STOP_EMPTY,
    STOP_ERROR,
    STOP_FINISHED,
    STOP_REPEATED,
    AgentLoop,
)
from nexus.security.policy import Permissions, Scope
from nexus.tools.builtin.files import build_registry
from nexus.tools.sandbox import Sandbox


class ScriptedAdapter:
    """Returns a prepared sequence of replies, recording what it was asked."""

    name = "scripted"
    model = "scripted-1"

    def __init__(self, replies):
        self._replies = list(replies)
        self.seen: list[list[dict]] = []

    def available(self):
        return True

    def list_models(self):
        return []

    def supports_tools(self, model):
        return True

    def unload(self, model):
        return None

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        self.seen.append([dict(m) for m in messages])
        if not self._replies:
            return ChatReply(content="")
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def sandbox(tmp_path):
    sb = Sandbox(tmp_path / "ws")
    (sb.root / "a.txt").write_text("alpha")
    (sb.root / "b.txt").write_text("beta")
    return sb


def registry(sandbox, scopes=(Scope.READ, Scope.WRITE)):
    return build_registry(sandbox, permissions=Permissions(set(scopes)))


def test_single_tool_call_then_finish(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "a.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "read alpha"})]),
    ])
    loop = AgentLoop(adapter, registry(sandbox))
    result = loop.run("read a.txt")
    assert result.status == STOP_FINISHED
    assert result.summary == "read alpha"
    assert len(result.steps) == 2
    assert result.steps[0].ok and "alpha" in result.steps[0].output


def test_tool_observation_is_fed_back_to_model(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "a.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "ok"})]),
    ])
    AgentLoop(adapter, registry(sandbox)).run("read a.txt")
    second_turn = adapter.seen[1]
    tool_messages = [m for m in second_turn if m.get("role") == "tool"]
    assert tool_messages, "the observation must be appended to the transcript"
    assert "alpha" in tool_messages[-1]["content"]


def test_budget_stops_a_model_that_never_finishes(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])
        for _ in range(50)
    ])
    loop = AgentLoop(adapter, registry(sandbox), max_steps=3, repeat_limit=99)
    result = loop.run("loop forever")
    assert result.status == STOP_BUDGET
    assert len(result.steps) <= 3


def test_repeated_identical_call_stops_the_run(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])
        for _ in range(10)
    ])
    loop = AgentLoop(adapter, registry(sandbox), max_steps=20, repeat_limit=2)
    result = loop.run("spin")
    assert result.status == STOP_REPEATED
    assert len(result.steps) < 10


def test_different_calls_after_each_other_are_not_repeats(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})]),
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "a.txt"})]),
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "done"})]),
    ])
    loop = AgentLoop(adapter, registry(sandbox), max_steps=10, repeat_limit=2)
    assert loop.run("alternate").status == STOP_FINISHED


def test_denied_tool_result_is_shown_to_the_model(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("write_file",
                                       {"path": "x.txt", "content": "no"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "gave up"})]),
    ])
    loop = AgentLoop(adapter, registry(sandbox, scopes=(Scope.READ,)))
    result = loop.run("write a file")
    assert not result.steps[0].ok
    assert result.steps[0].denied
    assert "ERROR" in adapter.seen[1][-1]["content"]


def test_empty_reply_stops_instead_of_spinning(sandbox):
    adapter = ScriptedAdapter([ChatReply(content="")])
    result = AgentLoop(adapter, registry(sandbox)).run("nothing")
    assert result.status == STOP_EMPTY
    assert result.steps == []


def test_prose_only_answer_after_work_completes_the_run(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "a.txt"})]),
        ChatReply(content="The file says alpha."),
    ])
    result = AgentLoop(adapter, registry(sandbox)).run("read a.txt")
    assert result.status == STOP_FINISHED
    assert "alpha" in result.summary


def test_prose_only_first_turn_is_a_completed_answer(sandbox):
    adapter = ScriptedAdapter([ChatReply(content="The answer is 42.")])
    result = AgentLoop(adapter, registry(sandbox)).run("read a.txt")
    assert result.status == STOP_FINISHED
    assert result.completed
    assert result.summary == "The answer is 42."


def test_unavailable_model_is_reported_as_error(sandbox):
    adapter = ScriptedAdapter([ModelUnavailable("engine down")])
    result = AgentLoop(adapter, registry(sandbox)).run("do work")
    assert result.status == STOP_ERROR
    assert "engine down" in result.error


def test_cancellation_is_honoured_before_a_turn(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])
        for _ in range(5)
    ])
    calls = {"n": 0}

    def cancel():
        calls["n"] += 1
        return calls["n"] > 1

    result = AgentLoop(adapter, registry(sandbox), max_steps=10).run(
        "work", cancel=cancel)
    assert result.status == STOP_CANCELLED


def test_on_step_callback_reports_progress(sandbox):
    seen = []
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "a.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "ok"})]),
    ])
    AgentLoop(adapter, registry(sandbox)).run("read", on_step=seen.append)
    assert [s.tool for s in seen] == ["read_file", "finish"]


def test_transcript_is_trimmed_for_small_context_windows(sandbox):
    big = "x" * 5000
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "a.txt"})])
        for _ in range(3)
    ] + [ChatReply(tool_calls=[ToolCall("finish", {"summary": "ok"})])])
    loop = AgentLoop(adapter, registry(sandbox), max_steps=10,
                     context_limit=1000, repeat_limit=99)
    loop.run("read " + big)
    # The final request must stay bounded rather than growing without limit.
    last = adapter.seen[-1]
    assert sum(len(str(m.get("content", ""))) for m in last) < 1000 * 4 * 2


# ------------------------------------------------- empty turns and bad arguments
def test_a_silent_turn_is_retried_once_with_a_reminder(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(content=""),
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "a.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "read it"})]),
    ])
    result = AgentLoop(adapter, registry(sandbox)).run("read a.txt")
    assert result.status == STOP_FINISHED
    assert [s.tool for s in result.steps] == ["read_file", "finish"]
    # The second request must carry the reminder, or the retry is pointless.
    nudge = adapter.seen[1][-1]
    assert nudge["role"] == "user"
    assert "call" in nudge["content"].lower()


def test_two_silent_turns_in_a_row_give_up(sandbox):
    adapter = ScriptedAdapter([ChatReply(content=""), ChatReply(content="")])
    result = AgentLoop(adapter, registry(sandbox)).run("do something")
    assert result.status == STOP_EMPTY
    assert len(adapter.seen) == 2


def test_the_silent_turn_retry_is_bounded(sandbox):
    """A model that never speaks must not consume the whole step budget."""
    adapter = ScriptedAdapter([ChatReply(content="") for _ in range(30)])
    AgentLoop(adapter, registry(sandbox), max_steps=10).run("do something")
    assert len(adapter.seen) == 2


def test_a_misspelled_path_argument_is_understood(sandbox):
    """Observed for real: qwen2.5 emits {"file": ...} for write_file."""
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("write_file",
                                       {"file": "x.txt", "text": "hi"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "wrote it"})]),
    ])
    result = AgentLoop(adapter, registry(sandbox)).run("write x.txt")
    assert result.status == STOP_FINISHED
    assert result.steps[0].ok, result.steps[0].error
    assert (sandbox.root / "x.txt").read_text() == "hi"


def test_an_unknown_argument_does_not_lose_the_call(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("read_file",
                                       {"path": "a.txt", "verbose": True})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "done"})]),
    ])
    result = AgentLoop(adapter, registry(sandbox)).run("read a.txt")
    assert result.steps[0].ok, result.steps[0].error
    assert "alpha" in result.steps[0].output


def test_a_refused_action_is_reported_as_failure_not_success(sandbox):
    """Prose that explains a refusal must not be scored as completion."""
    from nexus.security.policy import Confirmer

    reg = build_registry(sandbox, permissions=Permissions({Scope.READ, Scope.WRITE}),
                         confirmer=Confirmer(auto_deny=True))
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("delete_file", {"path": "a.txt"})]),
        ChatReply(content="I cannot delete that file without permission."),
    ])
    result = AgentLoop(adapter, reg).run("delete a.txt")

    assert not result.completed
    assert result.status == "action_denied"
    assert (sandbox.root / "a.txt").exists()


def test_finish_after_every_failed_call_is_not_completion(sandbox):
    """The finish tool always succeeds; that must not mask total failure."""
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "missing.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "all done"})]),
    ])
    result = AgentLoop(adapter, registry(sandbox)).run("read missing.txt")
    assert not result.completed
    assert result.status == STOP_ERROR


def test_finish_after_some_work_is_completion(sandbox):
    adapter = ScriptedAdapter([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "a.txt"})]),
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "nope.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "read a.txt"})]),
    ])
    result = AgentLoop(adapter, registry(sandbox)).run("read a.txt")
    assert result.completed


# ------------------------------------------------- transcript trimming limits
class _Quiet:
    name = "stub"
    model = "stub-1"

    def available(self): return True
    def list_models(self): return []
    def supports_tools(self, model): return True
    def unload(self, model): return None


def _bare_loop(context_limit=2048):
    from nexus.runtime.agent_loop import AgentLoop
    loop = AgentLoop(_Quiet(), None, context_limit=context_limit)
    loop.tools = type("T", (), {"schemas": staticmethod(lambda: []),
                                "names": staticmethod(lambda: []),
                                "sandbox": None})()
    return loop


def test_trimming_never_drops_the_users_goal():
    """Losing the goal leaves the model working on a task it cannot see."""
    loop = _bare_loop()
    messages = [
        {"role": "system", "content": "S" * 800},
        {"role": "system", "content": "Your plan: ..."},
        {"role": "user", "content": "GOAL-MARKER write the report"},
        {"role": "assistant", "content": ""},
        {"role": "tool", "content": "T" * 50000},
    ]
    kept = loop._fit(messages)
    assert any("GOAL-MARKER" in m["content"] for m in kept)
    assert any("Your plan" in m.get("content", "") for m in kept)


def test_trimming_shrinks_an_oversized_observation_instead_of_dropping_all():
    loop = _bare_loop()
    messages = [
        {"role": "system", "content": "S" * 600},
        {"role": "user", "content": "GOAL"},
        {"role": "assistant", "content": ""},
        {"role": "tool", "content": "X" * 40000},
    ]
    kept = loop._fit(messages)
    assert kept[-1]["role"] == "tool"
    assert "truncated" in kept[-1]["content"]
    assert sum(len(str(m["content"])) for m in kept) <= loop.context_limit * 4 + 100


def test_trimming_never_starts_the_middle_with_an_orphan_tool_result():
    """A tool message with no preceding tool_call is invalid for the engine."""
    loop = _bare_loop(context_limit=1000)
    messages = [
        {"role": "system", "content": "S" * 400},
        {"role": "user", "content": "GOAL"},
        {"role": "assistant", "content": ""},
        {"role": "tool", "content": "a" * 2000},
        {"role": "assistant", "content": ""},
        {"role": "tool", "content": "b" * 2000},
    ]
    kept = loop._fit(messages)
    goal_at = next(i for i, m in enumerate(kept) if m.get("content") == "GOAL")
    if len(kept) > goal_at + 1:
        assert kept[goal_at + 1]["role"] != "tool"


def test_short_transcripts_are_returned_untouched():
    loop = _bare_loop()
    messages = [{"role": "system", "content": "short"},
                {"role": "user", "content": "goal"}]
    assert loop._fit(messages) is messages


def test_a_cancel_during_the_model_call_is_honoured(tmp_path):
    """A cancel that lands while the engine is thinking must win.

    The reply is only known after the call returns, so the cancelled turn was
    being interpreted as an ordinary reply - prose here, reported as the
    agent's answer instead of a cancellation.
    """
    started = threading.Event()
    release = threading.Event()

    class Slow:
        name = "slow"
        model = "slow-1"

        def available(self): return True
        def list_models(self): return []
        def supports_tools(self, m): return True
        def unload(self, m): return None

        def chat(self, messages, *, tools=None, temperature=None,
                 max_tokens=None):
            started.set()
            release.wait(10)
            return ChatReply(content="I would rather not.")

    sandbox = Sandbox(tmp_path / "ws")
    reg = build_registry(sandbox,
                         permissions=Permissions({Scope.READ, Scope.WRITE}))
    loop = AgentLoop(Slow(), reg, max_steps=3)
    cancelled = threading.Event()

    def cancel():
        if started.is_set():
            cancelled.set()
        return cancelled.is_set()

    result: list = []
    worker = threading.Thread(
        target=lambda: result.append(loop.run("look around", cancel=cancel)))
    worker.start()
    assert started.wait(10)
    cancelled.set()
    release.set()
    worker.join(15)
    assert result[0].status == "cancelled"
    assert result[0].summary == ""


# ------------------------------------------------- timeout on a slow machine
class _SlowAdapter:
    """Fails with a timeout until the deadline is large enough."""

    name = "stub"
    model = "slow-1"

    def __init__(self, timeout=180.0, need=500.0):
        self.timeout = timeout
        self.need = need
        self.calls = 0

    def available(self):
        return True

    def list_models(self):
        return []

    def supports_tools(self, model):
        return True

    def unload(self, model):
        return None

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        from nexus.model.adapter import ChatReply, ModelUnavailable

        self.calls += 1
        if self.timeout < self.need:
            raise ModelUnavailable(
                "Ollama request failed: cannot reach http://x/api/chat: timed out")
        return ChatReply(content="done")


def test_a_local_timeout_buys_more_time_instead_of_giving_up(sandbox):
    """Retrying the same request with the same deadline only doubles the wait."""
    adapter = _SlowAdapter()
    loop = AgentLoop(adapter, registry(sandbox), max_retries=3)
    result = loop.run("say done")
    assert adapter.timeout > 180.0
    assert adapter.calls >= 2
    assert result.status != STOP_ERROR or "timed out" not in (result.error or "")


def test_timeouts_stop_escalating_at_the_cap(sandbox):
    adapter = _SlowAdapter(timeout=1800.0, need=99999.0)
    loop = AgentLoop(adapter, registry(sandbox), max_retries=2)
    loop.run("say done")
    assert adapter.timeout == 1800.0


def test_writing_the_total_instead_of_each_row_is_caught(tmp_path):
    """1.5b computed [3, 7] then wrote 14. The file exists, so only a check on
    the written numbers can catch it."""
    from nexus.model.adapter import ChatReply, ToolCall
    from nexus.runtime.agent_loop import AgentLoop
    from nexus.security.policy import Permissions, Scope
    from nexus.tools.builtin.files import build_registry
    from nexus.tools.sandbox import Sandbox

    sb = Sandbox(tmp_path / "ws")
    reg = build_registry(sb, permissions=Permissions({Scope.READ, Scope.WRITE,
                                                      Scope.COMPUTE}))

    class Scripted:
        name = "stub"
        model = "stub-1"

        def __init__(self):
            self.queue = [
                ChatReply(tool_calls=[ToolCall("read_file",
                                               {"path": "data.csv"})]),
                ChatReply(tool_calls=[ToolCall("calculate",
                                               {"expression": "1+2\n3+4"})]),
                ChatReply(tool_calls=[ToolCall("write_file",
                                               {"path": "sum.txt",
                                                "content": "14"})]),
                ChatReply(tool_calls=[ToolCall("write_file",
                                               {"path": "sum.txt",
                                                "content": "3\n7"})]),
                ChatReply(tool_calls=[ToolCall("finish", {"summary": "done"})]),
            ]

        def available(self):
            return True

        def list_models(self):
            return []

        def supports_tools(self, model):
            return True

        def unload(self, model):
            return None

        def chat(self, messages, *, tools=None, temperature=None,
                 max_tokens=None):
            return self.queue.pop(0)

    (tmp_path / "ws" / "data.csv").write_text("a,b\n1,2\n3,4\n")
    loop = AgentLoop(Scripted(), reg)
    result = loop.run("读取 data.csv，把每行两个数相加，结果每行一个写入 sum.txt")

    assert result.status == "finished"
    assert (tmp_path / "ws" / "sum.txt").read_text() == "3\n7"


def test_collapsing_rows_fails_the_task_when_the_model_will_not_fix_it(
        tmp_path):
    from nexus.model.adapter import ChatReply, ToolCall
    from nexus.runtime.agent_loop import AgentLoop
    from nexus.security.policy import Permissions, Scope
    from nexus.tools.builtin.files import build_registry
    from nexus.tools.sandbox import Sandbox

    sb = Sandbox(tmp_path / "ws")
    reg = build_registry(sb, permissions=Permissions({Scope.WRITE,
                                                      Scope.COMPUTE}))
    bad = ChatReply(tool_calls=[ToolCall("calculate",
                                         {"expression": "1+2\n3+4"})])
    write = ChatReply(tool_calls=[ToolCall("write_file",
                                           {"path": "sum.txt",
                                            "content": "14"})])
    finish = ChatReply(tool_calls=[ToolCall("finish", {"summary": "done"})])

    class Scripted:
        name = "stub"
        model = "stub-1"

        def __init__(self):
            self.queue = [bad, write, write, write, finish]

        def available(self):
            return True

        def list_models(self):
            return []

        def supports_tools(self, model):
            return True

        def unload(self, model):
            return None

        def chat(self, messages, *, tools=None, temperature=None,
                 max_tokens=None):
            return self.queue.pop(0)

    loop = AgentLoop(Scripted(), reg, max_lie_retries=1)
    result = loop.run("把每行两个数相加写入 sum.txt")
    assert result.status != "finished"
    assert "one per line" in (result.error or "") or \
           "per_line" in (result.error or "")
