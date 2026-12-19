"""Recovery after the process is killed mid-task.

These use a real subprocess and real ``SIGKILL``: a simulated exception proves
nothing about whether data survived on disk, which is the whole point.
"""

from __future__ import annotations

import os
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from nexus.memory.store import Store

REPO = Path(__file__).resolve().parent.parent


def _run_child(tmp_path: Path, script: str) -> subprocess.Popen:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(REPO)
    env["NEXUS_TEST_DB"] = str(tmp_path / "nexus.db")
    env["NEXUS_TEST_WS"] = str(tmp_path / "ws")
    return subprocess.Popen([sys.executable, "-c", textwrap.dedent(script)],
                            env=env, cwd=str(REPO),
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True)


SLOW_TASK = """
import os, time
from pathlib import Path
from nexus.memory.store import Store
from nexus.runtime.task_runner import TaskRunner
from nexus.runtime.agent_loop import AgentLoop
from nexus.model.adapter import ChatReply, ToolCall
from nexus.tools.builtin.files import build_registry
from nexus.tools.sandbox import Sandbox
from nexus.security.policy import Permissions, Scope

db = os.environ["NEXUS_TEST_DB"]
ws = Path(os.environ["NEXUS_TEST_WS"])
ws.mkdir(parents=True, exist_ok=True)

class Slow:
    name = "slow"; model = "slow-1"
    def available(self): return True
    def list_models(self): return []
    def supports_tools(self, m): return True
    def unload(self, m): return None
    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        time.sleep(30)          # killed long before this returns
        return ChatReply(content="never")

store = Store(db)
sb = Sandbox(ws)
reg = build_registry(sb, permissions=Permissions({Scope.READ, Scope.WRITE}))
runner = TaskRunner(lambda: AgentLoop(Slow(), reg), store)
handle = runner.start("a task that will be interrupted", task_id="crash-1")
print("started", handle.task_id, flush=True)
time.sleep(60)
"""


@pytest.mark.skipif(os.name == "nt", reason="uses SIGKILL")
def test_task_survives_sigkill_and_can_be_resumed(tmp_path):
    proc = _run_child(tmp_path, SLOW_TASK)
    try:
        # Wait until the child has actually recorded the task.
        deadline = time.time() + 30
        recorded = False
        while time.time() < deadline:
            if (tmp_path / "nexus.db").is_file():
                store = Store(tmp_path / "nexus.db")
                if store.get_task("crash-1"):
                    recorded = True
                    store.close()
                    break
                store.close()
            time.sleep(0.2)
        assert recorded, "child never persisted the task"
    finally:
        proc.kill()
        proc.wait(timeout=10)

    # Reopen as a fresh process would after a restart.
    store = Store(tmp_path / "nexus.db")
    try:
        record = store.get_task("crash-1")
        assert record is not None
        assert record["status"] == "running"
        assert record["goal"] == "a task that will be interrupted"
        assert store.load_checkpoint("crash-1") is not None

        unfinished = store.unfinished_tasks()
        assert [t["id"] for t in unfinished] == ["crash-1"]
    finally:
        store.close()


def test_mark_interrupted_flags_orphaned_tasks(tmp_path):
    from nexus.runtime.task_runner import TaskRunner
    from nexus.runtime.agent_loop import AgentLoop

    store = Store(tmp_path / "nexus.db")
    try:
        store.save_task("orphan", goal="g", status="running")
        store.save_checkpoint("orphan", {"goal": "g"})
        runner = TaskRunner(lambda: None, store)  # never started, so no handle
        assert runner.mark_interrupted() == 1
        assert store.get_task("orphan")["status"] == "interrupted"
        assert [t["id"] for t in runner.resumable()] == ["orphan"]
    finally:
        store.close()


def test_completed_tasks_are_not_offered_for_resume(tmp_path):
    store = Store(tmp_path / "nexus.db")
    try:
        store.save_task("done", goal="g", status="completed")
        assert store.unfinished_tasks() == []
    finally:
        store.close()


# ------------------------------------------- another process may own the task
def _owner_child(tmp_path: Path) -> subprocess.Popen:
    """A process that starts a task and then sits there holding it."""
    script = """
        import sys, time
        sys.path.insert(0, %r)
        from nexus.memory.store import Store
        from nexus.runtime.task_runner import TaskRunner

        store = Store(%r)
        store.save_task("shared", goal="held by another process",
                        status="running")
        store.save_checkpoint("shared", {
            "goal": "held by another process",
            "owner_pid": __import__("os").getpid(),
            "owner_started": __import__("nexus.runtime.task_runner",
                fromlist=["x"])._process_start_time(__import__("os").getpid()),
        })
        print("ready", flush=True)
        time.sleep(60)
    """ % (str(REPO), str(tmp_path / "nexus.db"))
    child = subprocess.Popen([sys.executable, "-c", textwrap.dedent(script)],
                             env=dict(os.environ, PYTHONPATH=str(REPO)),
                             cwd=str(REPO), stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, text=True)
    assert child.stdout.readline().strip() == "ready"
    return child


def test_a_task_owned_by_a_live_process_is_not_offered_for_resume(tmp_path):
    from nexus.runtime.task_runner import TaskRunner

    child = _owner_child(tmp_path)
    try:
        store = Store(tmp_path / "nexus.db")
        try:
            runner = TaskRunner(lambda: None, store)
            # Nothing in this process holds a handle, but the owner is alive.
            assert runner.active() == []
            assert runner.resumable() == []
            assert runner.mark_interrupted() == 0
            assert store.get_task("shared")["status"] == "running"
        finally:
            store.close()
    finally:
        child.kill()
        child.wait(timeout=10)


def test_the_same_task_is_resumable_once_the_owner_dies(tmp_path):
    from nexus.runtime.task_runner import TaskRunner

    child = _owner_child(tmp_path)
    child.kill()
    child.wait(timeout=10)

    store = Store(tmp_path / "nexus.db")
    try:
        runner = TaskRunner(lambda: None, store)
        assert [t["id"] for t in runner.resumable()] == ["shared"]
        assert runner.mark_interrupted() == 1
        assert store.get_task("shared")["status"] == "interrupted"
    finally:
        store.close()


def test_process_liveness_rejects_a_recycled_pid():
    from nexus.runtime.task_runner import _process_is_alive

    assert _process_is_alive(os.getpid()) is True
    # Wastefully old start time cannot belong to the real process.
    assert _process_is_alive(os.getpid(), started=1.0) is False
    assert _process_is_alive(2 ** 22 + 12345) is False


# --------------------------------------------- resume continues, not restarts
class _Scripted:
    """Answers with a fixed script and records what it was shown."""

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
        return self._replies.pop(0)


def test_resume_shows_the_model_what_was_already_done(tmp_path):
    from nexus.model.adapter import ChatReply, ToolCall
    from nexus.runtime.agent_loop import AgentLoop
    from nexus.runtime.task_runner import TaskRunner
    from nexus.security.policy import Permissions, Scope
    from nexus.tools.builtin.files import build_registry
    from nexus.tools.sandbox import Sandbox

    store = Store(tmp_path / "nexus.db")
    ws = tmp_path / "ws"
    sb = Sandbox(ws)
    reg = build_registry(sb, permissions=Permissions({Scope.READ, Scope.WRITE}))

    # Pretend a previous process wrote a file and died before finishing. The
    # file has to be on disk for the pretend to hold: completion is checked
    # against the filesystem, not against the step log.
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "a.txt").write_text("hello")
    store.save_task("half", goal="write a.txt then finish", status="interrupted",
                    steps=[{
                        "index": 1, "tool": "write_file",
                        "arguments": {"path": "a.txt", "content": "hello"},
                        "ok": True, "output": "wrote a.txt", "error": "",
                        "denied": False, "at": 1.0,
                    }])
    store.save_checkpoint("half", {"goal": "write a.txt then finish"})

    adapter = _Scripted([
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "already done"})]),
    ])
    runner = TaskRunner(lambda: AgentLoop(adapter, reg), store)
    handle = runner.resume("half")
    handle.thread.join()
    result = handle.result

    assert result is not None
    # The earlier step is in the transcript the model saw...
    transcript = "".join(str(m) for m in adapter.seen[0])
    assert "wrote a.txt" in transcript
    assert "write_file" in transcript
    # ...and it was not run again: only finish is new.
    assert [s.tool for s in result.steps] == ["write_file", "finish"]
    assert result.steps[0].at == 1.0, "the old step was replaced by a rerun"
    assert result.completed
    store.close()
