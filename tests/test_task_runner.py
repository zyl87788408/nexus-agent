"""TaskRunner: persistence, cancellation and resume wiring."""

from __future__ import annotations

import time

import pytest

from nexus.memory.store import Store
from nexus.model.adapter import ChatReply, ToolCall
from nexus.runtime.agent_loop import AgentLoop
from nexus.runtime.task_runner import (
    STATUS_COMPLETED,
    STATUS_FAILED,
    STATUS_INTERRUPTED,
    STATUS_RUNNING,
    TaskRunner,
)
from nexus.security.policy import Permissions, Scope
from nexus.tools.builtin.files import build_registry
from nexus.tools.sandbox import Sandbox


class Scripted:
    name = "scripted"
    model = "scripted-1"

    def __init__(self, replies, delay=0.0):
        self._replies = list(replies)
        self._delay = delay

    def available(self): return True
    def list_models(self): return []
    def supports_tools(self, m): return True
    def unload(self, m): return None

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        if self._delay:
            time.sleep(self._delay)
        if not self._replies:
            return ChatReply(content="")
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


@pytest.fixture
def env(tmp_path):
    sb = Sandbox(tmp_path / "ws")
    (sb.root / "in.txt").write_text("payload", encoding="utf-8")
    store = Store(tmp_path / "nexus.db")
    reg = build_registry(sb, permissions=Permissions({Scope.READ, Scope.WRITE}))

    def factory(replies, delay=0.0):
        return lambda: AgentLoop(Scripted(replies, delay), reg, max_steps=6)

    yield store, factory, sb
    store.close()


def test_completed_task_is_persisted(env):
    store, factory, _ = env
    runner = TaskRunner(factory([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "in.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "read it"})]),
    ]), store)

    result = runner.run_sync("read in.txt", task_id="t1")
    assert result.completed

    record = store.get_task("t1")
    assert record["status"] == STATUS_COMPLETED
    assert record["summary"] == "read it"
    assert len(record["steps"]) == 2
    assert store.load_checkpoint("t1") is None, "checkpoint cleared on success"


def test_step_progress_is_recorded_while_running(env):
    store, factory, _ = env
    seen = []
    runner = TaskRunner(factory([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "in.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "ok"})]),
    ]), store)

    runner.run_sync("go", on_step=seen.append)
    assert len(seen) == 2
    assert seen[0].tool == "read_file"


def test_failed_task_records_the_error(env):
    store, factory, _ = env
    from nexus.model.adapter import ModelUnavailable
    runner = TaskRunner(factory([ModelUnavailable("engine gone")]), store)

    result = runner.run_sync("fail please", task_id="bad")
    assert not result.completed
    record = store.get_task("bad")
    assert record["status"] == STATUS_FAILED
    assert "engine gone" in record["error"]


def test_cancel_stops_a_running_task(env):
    store, factory, _ = env
    endless = [ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])
               for _ in range(50)]
    runner = TaskRunner(factory(endless, delay=0.15), store)

    handle = runner.start("loop", task_id="long")
    time.sleep(0.3)
    assert runner.cancel("long")
    handle.thread.join(timeout=10)
    assert not handle.running
    assert store.get_task("long")["status"] in (STATUS_INTERRUPTED, "cancelled")


def test_resume_restarts_an_interrupted_task(env):
    store, factory, _ = env
    store.save_task("res", goal="finish the job", status=STATUS_INTERRUPTED)
    store.save_checkpoint("res", {"goal": "finish the job"})

    runner = TaskRunner(factory([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "in.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "resumed ok"})]),
    ]), store)

    handle = runner.resume("res")
    handle.thread.join(timeout=10)
    record = store.get_task("res")
    assert record["status"] == STATUS_COMPLETED
    assert record["summary"] == "resumed ok"


def test_resume_refuses_a_completed_task(env):
    store, factory, _ = env
    store.save_task("done", goal="g", status=STATUS_COMPLETED)
    runner = TaskRunner(factory([]), store)
    with pytest.raises(ValueError):
        runner.resume("done")


def test_resume_unknown_task_raises(env):
    store, factory, _ = env
    runner = TaskRunner(factory([]), store)
    with pytest.raises(KeyError):
        runner.resume("nope")


def test_empty_goal_is_rejected(env):
    store, factory, _ = env
    runner = TaskRunner(factory([]), store)
    with pytest.raises(ValueError):
        runner.start("   ")


def test_active_list_tracks_running_tasks(env):
    store, factory, _ = env
    endless = [ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])
               for _ in range(50)]
    runner = TaskRunner(factory(endless, delay=0.2), store)
    handle = runner.start("work", task_id="track")
    assert "track" in runner.active()
    runner.cancel("track")
    handle.thread.join(timeout=10)
    assert "track" not in runner.active()
