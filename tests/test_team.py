"""Bounded multi-agent coordination and runtime persistence."""

from __future__ import annotations

from nexus.core.app import App
from nexus.model.adapter import ChatReply, ModelInfo
from nexus.orchestration.coordinator import Coordinator


class _TeamAdapter:
    name = "scripted"
    model = "team-model"

    def available(self):
        return True

    def list_models(self):
        return [ModelInfo(name=self.model)]

    def supports_tools(self, model):
        return True

    def unload(self, model):
        return False

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        system = messages[0].get("content", "").lower()
        if "research" in system:
            return ChatReply(content="research facts; feasible", model=self.model)
        if "engineering" in system:
            return ChatReply(content="engineering steps; approved", model=self.model)
        return ChatReply(content="review approved", model=self.model)


def test_coordinator_runs_specialists_and_merges_outputs():
    adapter = _TeamAdapter()

    def chat(messages):
        return adapter.chat(messages).content

    result = Coordinator(chat, max_parallel=2).run(
        "plan a local backup", ["researcher", "engineer", "reviewer"])

    assert result.ok is True
    assert len(result.subtasks) == 3
    assert all(task.ok for task in result.subtasks)
    assert "[researcher]" in result.summary
    assert "[engineer]" in result.summary
    assert result.conflicts == []


def test_coordinator_isolates_one_failed_specialist():
    def chat(messages):
        if "engineering" in messages[0]["content"].lower():
            raise RuntimeError("specialist unavailable")
        return "feasible"

    result = Coordinator(chat).run(
        "plan work", ["researcher", "engineer", "reviewer"])

    assert result.ok is True
    engineer = next(task for task in result.subtasks if task.agent == "engineer")
    assert engineer.ok is False
    assert "specialist unavailable" in engineer.error
    assert "Failed specialists" in result.summary


def test_coordinator_flags_positive_and_negative_verdicts():
    def chat(messages):
        return ("impossible" if "review" in messages[0]["content"].lower()
                else "feasible")

    result = Coordinator(chat).run(
        "evaluate proposal", ["researcher", "reviewer"])

    assert result.conflicts
    assert "conflicting verdicts" in result.conflicts[0]


def test_app_persists_team_task_and_audit_record(tmp_path):
    app = App(root=tmp_path, adapter=_TeamAdapter())
    try:
        result = app.run_team(
            "设计一个本地备份流程",
            ["researcher", "engineer", "reviewer"],
        )
        assert result["ok"] is True
        assert result["task_id"].startswith("team-")
        record = app.store.get_task(result["task_id"])
        assert record["status"] == "completed"
        assert len(record["steps"]) == 3
        entries = app.audit.tail(10)
        assert any(entry["event"] == "team_run" for entry in entries)
    finally:
        app.close()
