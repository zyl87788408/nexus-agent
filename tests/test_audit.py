"""The audit trail must record every attempt, and survive a broken log.

Two failures matter here and neither is cosmetic. An audit write that raises
takes down the action it was recording, which turns a bookkeeping problem into
a broken tool call. And an entry that cannot be traced to a task is useless
when a user asks which goal asked for the delete.
"""

from __future__ import annotations

import io
import contextlib

import pytest

from nexus.core.app import App
from nexus.security.audit import AuditLog, audit_task, current_task
from nexus.security.policy import Permissions, Scope
from nexus.tools.builtin.files import build_registry


@pytest.fixture
def app(tmp_path):
    application = App(root=tmp_path / "home")
    yield application
    application.close()


def test_every_tool_outcome_is_recorded(app):
    """Success, denial and handler failure each leave an entry."""
    app.tools.call("read_file", {"path": "missing.txt"})   # tool_error
    app.tools.call("no_such_tool", {})                      # tool_denied
    app.tools.call("list_dir", {"path": "."})               # tool_ok

    events = [e["event"] for e in app.audit.tail(10)]
    assert "tool_error" in events
    assert "tool_denied" in events
    assert "tool_ok" in events


def test_a_permission_denial_records_the_reason(app):
    registry = build_registry(app.sandbox, permissions=Permissions({Scope.READ}),
                              audit=app.audit)
    result = registry.call("write_file", {"path": "x.txt", "content": "hi"})

    assert result.denied
    entry = app.audit.tail(1)[0]
    assert entry["event"] == "tool_denied"
    assert entry["tool"] == "write_file"
    assert "write" in entry["reason"]


def test_entries_carry_the_task_that_caused_them(tmp_path):
    log = AuditLog(tmp_path / "logs" / "audit.jsonl")
    with audit_task("task-abc"):
        log.record("tool_denied", tool="delete_file", reason="declined")
    log.record("tool_ok", tool="list_dir")

    task_entry, plain_entry = log.tail(2)
    assert task_entry["task"] == "task-abc"
    assert "task" not in plain_entry


def test_the_task_scope_is_restored_after_the_block(tmp_path):
    log = AuditLog(tmp_path / "logs" / "audit.jsonl")
    with audit_task("outer"):
        with audit_task("inner"):
            log.record("tool_ok", tool="a")
        log.record("tool_ok", tool="b")
    log.record("tool_ok", tool="c")

    assert [e.get("task") for e in log.tail(3)] == ["inner", "outer", None]
    assert current_task() == ""


class _ToolCallingAdapter:
    name = "fake"
    model = "fake:1b"

    def __init__(self, replies):
        self._replies = list(replies)

    def available(self): return True
    def list_models(self): return []
    def supports_tools(self, model): return True
    def unload(self, model): return None

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        from nexus.model.adapter import ChatReply

        return self._replies.pop(0) if self._replies else ChatReply(content="")


def test_a_real_task_attributes_its_tool_calls(tmp_path):
    """End-to-end: the runner's task id reaches the log."""
    from nexus.model.adapter import ChatReply, ToolCall

    adapter = _ToolCallingAdapter([
        ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "looked"})]),
    ])
    application = App(root=tmp_path / "home", adapter=adapter)
    try:
        # Product entry points route tool work by task shape; use a real
        # directory task so this test continues to assert audit attribution.
        application.runner.run_sync("列出当前目录", task_id="runner-task")
        entries = [e for e in application.audit.tail(20)
                   if e.get("tool") == "list_dir"]
        assert entries, "the tool call was not audited at all"
        assert all(e.get("task") == "runner-task" for e in entries)
    finally:
        application.close()


def test_an_unwritable_log_does_not_break_the_action(tmp_path):
    """A bookkeeping failure must not become a tool failure."""
    log = AuditLog(tmp_path / "logs" / "audit.jsonl")
    log.path.parent.mkdir(parents=True, exist_ok=True)
    log.path.mkdir()  # a directory where the file belongs

    stderr = io.StringIO()
    with contextlib.redirect_stderr(stderr):
        entry = log.record("tool_ok", tool="list_dir", args={"path": "."})

    assert entry["event"] == "tool_ok"
    assert not log.healthy
    assert "cannot write the audit log" in stderr.getvalue()


def test_a_tool_call_survives_an_unwritable_log(tmp_path):
    application = App(root=tmp_path / "home")
    try:
        path = application.audit.path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.mkdir()
        with contextlib.redirect_stderr(io.StringIO()):
            result = application.tools.call("list_dir", {"path": "."})
        assert result.ok, result.error
        assert not application.audit.healthy
    finally:
        path.rmdir()
        application.close()


def test_reading_a_missing_or_unreadable_log_is_not_an_error(tmp_path):
    log = AuditLog(tmp_path / "logs" / "audit.jsonl")
    assert log.tail(5) == []
    assert log.count() == 0

    log.path.parent.mkdir(parents=True, exist_ok=True)
    log.path.mkdir()
    assert log.tail(5) == []
    assert log.count() == 0


def test_check_reports_why_a_log_cannot_be_written(tmp_path):
    log = AuditLog(tmp_path / "logs" / "audit.jsonl")
    assert log.check() == []

    log.path.parent.mkdir(parents=True, exist_ok=True)
    log.path.mkdir()
    problems = log.check()
    assert problems and "audit.jsonl" in problems[0]
