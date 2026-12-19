"""Long-term memory must actually reach the agent, both ways.

These tests use the real Store, not a stub: the point is that a memory written
in one run is visible in the next, which is exactly what used to be missing.
"""

from __future__ import annotations

import pytest

from nexus.memory.store import Store
from nexus.model.adapter import ChatReply, ToolCall
from nexus.runtime.agent_loop import AgentLoop
from nexus.security.policy import Permissions, Scope
from nexus.tools.builtin.files import build_registry
from nexus.tools.sandbox import Sandbox


class RecordingAdapter:
    name = "recording"
    model = "recording-1"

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
def store(tmp_path):
    store = Store(tmp_path / "nexus.db")
    yield store
    store.close()


@pytest.fixture
def sandbox(tmp_path):
    sb = Sandbox(tmp_path / "ws")
    (sb.root / "a.txt").write_text("alpha")
    return sb


def registry(sandbox):
    return build_registry(sandbox, permissions=Permissions({Scope.READ, Scope.WRITE}))


def test_a_stored_memory_is_put_in_front_of_the_model(store, sandbox):
    store.add_memory("Reports always go in the reports/ directory.",
                     tags=["convention"])
    adapter = RecordingAdapter([ChatReply(content="")])
    loop = AgentLoop(adapter, registry(sandbox), memory=store)
    loop.run("write a weekly report")

    first = adapter.seen[0]
    texts = "\n".join(m.get("content", "") for m in first)
    assert "reports/ directory" in texts


def test_an_unrelated_memory_is_not_injected(store, sandbox):
    store.add_memory("The stage server password rotation happens on Fridays.")
    adapter = RecordingAdapter([ChatReply(content="")])
    AgentLoop(adapter, registry(sandbox), memory=store).run("count to three")

    texts = "\n".join(m.get("content", "") for m in adapter.seen[0])
    assert "password rotation" not in texts


def test_a_completed_task_is_written_to_memory(store, sandbox):
    adapter = RecordingAdapter([
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "a.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "read alpha"})]),
    ])
    AgentLoop(adapter, registry(sandbox), memory=store).run("read a.txt")

    kinds = [m["kind"] for m in store.recent_memory(10)]
    assert "task" in kinds


def test_a_failed_task_is_not_written_to_memory(store, sandbox):
    adapter = RecordingAdapter([ChatReply(content="")])
    AgentLoop(adapter, registry(sandbox), memory=store).run("impossible")

    assert store.recent_memory(10) == []


def test_memory_is_off_when_the_limit_is_zero(store, sandbox):
    store.add_memory("Something highly relevant indeed.")
    adapter = RecordingAdapter([ChatReply(content="")])
    AgentLoop(adapter, registry(sandbox), memory=store,
              memory_limit=0).run("write a report")

    texts = "\n".join(m.get("content", "") for m in adapter.seen[0])
    assert "highly relevant" not in texts
