"""UI controller: threading, event delivery, cancellation and shutdown.

This is the part of the interface that can actually break (races, lost events,
use-after-close), so it is tested against a real runner and real threads.
"""

from __future__ import annotations

import threading
import time

import pytest

from nexus.memory.store import Store
from nexus.model.adapter import ChatReply, ModelUnavailable, ToolCall
from nexus.runtime.agent_loop import AgentLoop
from nexus.runtime.task_runner import TaskRunner
from nexus.security.policy import Permissions, Scope
from nexus.tools.builtin.files import build_registry
from nexus.tools.sandbox import Sandbox
from nexus.ui.controller import EVENT_DONE, EVENT_ERROR, EVENT_STEP, TaskController
from nexus.ui.viewmodel import Activity, ViewModel


class Scripted:
    name = "scripted"
    model = "scripted-1"

    def __init__(self, replies, delay=0.0):
        self._replies = list(replies)
        self.delay = delay

    def available(self): return True
    def list_models(self): return []
    def supports_tools(self, m): return True
    def unload(self, m): return None

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        if self.delay:
            time.sleep(self.delay)
        if not self._replies:
            return ChatReply(content="")
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


class FakeApp:
    """Just enough of App for the controller."""

    def __init__(self, tmp_path, replies, delay=0.0):
        self.sandbox = Sandbox(tmp_path / "ws")
        (self.sandbox.root / "f.txt").write_text("body")
        self.store = Store(tmp_path / "nexus.db")
        self.reg = build_registry(self.sandbox,
                                  permissions=Permissions({Scope.READ, Scope.WRITE}))
        self.runner = TaskRunner(
            lambda: AgentLoop(Scripted(replies, delay), self.reg, max_steps=8),
            self.store)
        self.offline = True

    def plan_for(self, goal):
        """App plans before running; this fake keeps the same surface."""
        return None


def wait_until(predicate, timeout=15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


@pytest.fixture
def app(tmp_path):
    instance = FakeApp(tmp_path, [
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "f.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "read the file"})]),
    ])
    yield instance
    instance.store.close()


def test_start_rejects_an_empty_goal(app):
    ctrl = TaskController(app, ViewModel())
    assert ctrl.start("   ") is False
    assert ctrl.vm.activity == Activity.IDLE


def test_events_reach_the_view_model(app):
    ctrl = TaskController(app, ViewModel())
    assert ctrl.start("read f.txt")
    assert wait_until(lambda: (ctrl.drain(),
                               ctrl.vm.activity == Activity.DONE)[1], timeout=20)
    ctrl.join(5)
    ctrl.drain()
    assert ctrl.vm.activity == Activity.DONE
    assert ctrl.vm.summary == "read the file"
    assert [s.tool for s in ctrl.vm.steps] == ["read_file", "finish"]


def test_change_callback_fires(app):
    calls = []
    ctrl = TaskController(app, ViewModel(), on_change=lambda: calls.append(1))
    ctrl.start("read f.txt")
    assert wait_until(lambda: (ctrl.drain(), bool(calls))[1], timeout=20)
    ctrl.join(5)
    assert calls


def test_second_start_is_refused_while_running(tmp_path):
    slow = FakeApp(tmp_path, [ChatReply(
        tool_calls=[ToolCall("list_dir", {"path": "."})]) for _ in range(20)],
        delay=0.3)
    ctrl = TaskController(slow, ViewModel())
    assert ctrl.start("first") is True
    assert ctrl.start("second") is False, "one task at a time"
    ctrl.cancel()
    ctrl.join(10)
    slow.store.close()


def test_cancel_returns_the_view_model_to_idle(tmp_path):
    slow = FakeApp(tmp_path, [ChatReply(
        tool_calls=[ToolCall("list_dir", {"path": "."})]) for _ in range(20)],
        delay=0.25)
    vm = ViewModel()
    ctrl = TaskController(slow, vm)
    ctrl.start("spin")
    time.sleep(0.2)
    assert ctrl.cancel() is True
    assert vm.activity == Activity.IDLE
    ctrl.join(15)
    assert not ctrl.busy
    slow.store.close()


def test_engine_failure_surfaces_as_a_failed_state(tmp_path):
    failing = FakeApp(tmp_path, [ModelUnavailable("engine went away")])
    vm = ViewModel()
    ctrl = TaskController(failing, vm)
    ctrl.start("do work")
    assert wait_until(lambda: (ctrl.drain(),
                               vm.activity == Activity.FAILED)[1], timeout=20)
    ctrl.join(5)
    assert "engine went away" in vm.error
    failing.store.close()


def test_events_after_close_are_ignored(app):
    ctrl = TaskController(app, ViewModel())
    ctrl.start("read f.txt")
    ctrl.close()
    before = len(ctrl.vm.steps)
    time.sleep(0.2)
    ctrl.drain()
    ctrl.join(10)
    # Nothing new may be applied once the window is gone.
    assert len(ctrl.vm.steps) == before


def test_drain_is_safe_with_no_events(app):
    ctrl = TaskController(app, ViewModel())
    assert ctrl.drain() == []


def test_cancel_without_a_running_task_is_a_noop(app):
    ctrl = TaskController(app, ViewModel())
    assert ctrl.cancel() is False


def test_callback_failure_does_not_break_processing(app):
    def boom():
        raise RuntimeError("redraw failed")

    ctrl = TaskController(app, ViewModel(), on_change=boom)
    ctrl.start("read f.txt")
    assert wait_until(lambda: (ctrl.drain(),
                               ctrl.vm.activity == Activity.DONE)[1], timeout=20)
    ctrl.join(5)
    assert ctrl.vm.activity == Activity.DONE


def test_cancel_before_the_worker_has_a_handle_still_stops_the_task(tmp_path):
    """Stop is often pressed right after Run, before the task exists.

    That cancel used to be accepted and then forgotten, so the task ran to
    completion while the window said it had been stopped.
    """
    slow = FakeApp(tmp_path, [
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "f.txt"})]),
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "f.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "read it"})]),
    ], delay=0.15)
    try:
        ctrl = TaskController(slow, ViewModel())
        assert ctrl.start("read f.txt")
        assert ctrl.cancel() is True          # handle not published yet
        assert wait_until(lambda: (ctrl.join(10) or True) and not ctrl.busy)
        ctrl.drain()
        assert ctrl.vm.activity == Activity.CANCELLED
    finally:
        slow.store.close()


def test_a_cancelled_task_reports_cancelled_not_a_failure(tmp_path):
    """The model answered while the user was stopping it.

    The reply arrived for a task that was already cancelled; it must not be
    reported as "the model returned nothing" and painted as a failure.
    """
    slow = FakeApp(tmp_path, [
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "f.txt"})]),
        ChatReply(content=""),
    ], delay=0.15)
    try:
        ctrl = TaskController(slow, ViewModel())
        assert ctrl.start("read f.txt")
        assert wait_until(lambda: ctrl._handle is not None, timeout=10)
        ctrl.cancel()
        assert wait_until(lambda: (ctrl.join(10) or True) and not ctrl.busy)
        ctrl.drain()
        assert ctrl.vm.status == "cancelled"
        assert ctrl.vm.activity == Activity.CANCELLED
        assert ctrl.vm.status_colour != "#e05555"
    finally:
        slow.store.close()


def test_the_activity_log_is_written_in_the_chosen_language():
    """The window draws Chinese, but the log used to stay English.

    ``task_started``/``cancelling``/``summary`` existed in the translation
    table and were never used, while the log lines were formatted by hand -
    so a zh session showed an English activity log.
    """
    from nexus.runtime.agent_loop import Step

    vm = ViewModel(language="zh")
    vm.begin("整理笔记")
    assert "任务开始" in vm.log[0], vm.log

    vm.on_step(Step(index=1, tool="list_dir", arguments={}, ok=True,
                    output={}))
    assert "步骤 1" in vm.log[-1] and "成功" in vm.log[-1], vm.log

    vm.language = "en"
    vm.begin("tidy notes")
    assert vm.log[0].startswith("Task started: tidy notes"), vm.log


def test_cancellation_and_errors_are_translated_too(tmp_path):
    slow = FakeApp(tmp_path, [ChatReply(
        tool_calls=[ToolCall("list_dir", {"path": "."})]) for _ in range(20)],
        delay=0.25)
    vm = ViewModel(language="zh")
    ctrl = TaskController(slow, vm)
    ctrl.start("spin")
    time.sleep(0.2)
    ctrl.cancel()
    assert "已请求取消" in vm.log, vm.log
    ctrl.join(15)
    slow.store.close()
