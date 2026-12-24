"""View-model logic, plus the UI's behaviour when no display is available.

tkinter is not installed in every environment (and this build machine's package
mirror is unreachable), so the drawing layer is exercised through its
view-model and its failure path rather than pretended to be verified.
"""

from __future__ import annotations

import json

import pytest

from nexus import __version__
from nexus.runtime.agent_loop import RunResult, Step
from nexus.ui import desktop
from nexus.ui.viewmodel import Activity, ViewModel


def step(index=1, tool="read_file", ok=True, output="data", error=""):
    return Step(index=index, tool=tool, arguments={}, ok=ok, output=output,
                error=error)


# ------------------------------------------------------------- view-model
def test_initial_state_is_idle_and_cannot_run():
    vm = ViewModel()
    assert vm.activity == Activity.IDLE
    assert not vm.can_start, "an empty goal must not be startable"
    assert not vm.can_cancel


def test_start_requires_a_non_empty_goal():
    vm = ViewModel(goal="   ")
    assert not vm.can_start
    vm.goal = "do something"
    assert vm.can_start


def test_running_state_disables_start_and_enables_cancel():
    vm = ViewModel()
    vm.begin("task")
    assert vm.activity == Activity.THINKING
    assert not vm.can_start
    assert vm.can_cancel
    assert "Thinking" in vm.status_line()


def test_step_updates_activity_and_lines():
    vm = ViewModel()
    vm.begin("task")
    vm.on_step(step(1, "list_dir", output="a.txt b.txt"))
    assert vm.activity == Activity.RUNNING_TOOL
    assert "list_dir" in vm.status_line()
    assert vm.step_lines()[0].startswith("[ 1] OK ")


def test_failed_step_is_marked_as_error():
    vm = ViewModel()
    vm.begin("task")
    vm.on_step(step(1, "read_file", ok=False, error="no such file"))
    assert "ERR" in vm.step_lines()[0]
    assert "no such file" in vm.step_lines()[0]


def test_finish_completed_sets_done_state():
    vm = ViewModel()
    vm.begin("task")
    result = RunResult(status="finished", summary="all good",
                       steps=[step()])
    vm.finish(result)
    assert vm.activity == Activity.DONE
    assert vm.can_start
    assert "Finished" in vm.status_line()


def test_finish_failed_sets_error_state():
    vm = ViewModel()
    vm.begin("task")
    vm.finish(RunResult(status="error", error="engine down"))
    assert vm.activity == Activity.FAILED
    assert "engine down" in vm.status_line()


def test_header_reports_mode_and_engine():
    vm = ViewModel(offline=True, model="qwen2.5:0.5b", engine_ready=True)
    header = vm.header()
    assert "offline" in header and "qwen2.5:0.5b" in header and "ready" in header
    assert f"NEXUS {__version__}" in header


def test_header_without_a_model_is_explicit():
    assert "no model" in ViewModel(model="").header()


def test_log_is_bounded():
    vm = ViewModel()
    vm.begin("t")
    for i in range(400):
        vm.on_step(step(i + 1, "list_dir"))
    assert len(vm.log) <= 300


def test_long_tool_output_is_truncated_in_display():
    vm = ViewModel()
    vm.begin("t")
    vm.on_step(step(output="x" * 500))
    assert len(vm.step_lines()[0]) < 120


def test_ssh_status_trace_preserves_the_real_multiline_summary():
    summary = (
        "已在 root@115.42.60.240 实际执行只读状态查询。\n"
        "HOST\nsernnguuceaim38\n\n"
        "UPTIME_LOAD\n 11:00:58 up 1 day, 20:01\n\n"
        "MEMORY\n               total        used        free\n"
        "Mem:            3.8Gi       1.1Gi       1.2Gi\n\n"
        "DISK\n/dev/vda1  40G  12G  28G  30% /\n"
    )
    rendered = desktop.step_trace_detail(step(
        tool="ssh_status",
        output=json.dumps({
            "server_id": "023601aa5f29",
            "host": "115.42.60.240",
            "summary": summary,
        }),
    ))

    assert rendered == summary.strip()
    assert "HOST\nsernnguuceaim38" in rendered
    assert "MEMORY" in rendered and "DISK" in rendered
    assert '{"server_id"' not in rendered


def test_ssh_status_trace_keeps_structured_sections_beyond_old_limit():
    summary = "HEADER\n" + ("detailed status line\n" * 40) + "FINAL_DISK"
    rendered = desktop.step_trace_detail(step(
        tool="ssh_status",
        output=json.dumps({"summary": summary}),
    ))

    assert "FINAL_DISK" in rendered
    assert len(rendered) > 500


# --------------------------------------------------------- headless guard
def test_ui_reports_missing_tkinter_clearly(monkeypatch, capsys):
    monkeypatch.setattr(desktop, "TK_AVAILABLE", False)
    code = desktop.launch()
    captured = capsys.readouterr().out
    assert code == 2
    assert "tkinter" in captured
    assert "nexus run" in captured, "the user must be told what still works"


def test_window_class_refuses_to_build_without_tkinter(monkeypatch):
    monkeypatch.setattr(desktop, "TK_AVAILABLE", False)
    with pytest.raises(RuntimeError, match="tkinter"):
        desktop.NexusWindow(object())


# ------------------------------------------------- confirmer wiring (GUI path)
def _fake_app(confirm_dangerous: bool):
    from nexus.security.policy import Confirmer

    class Cfg:
        def get(self, key, default=None):
            return confirm_dangerous if key == "tools.confirm_dangerous" else default

    class App:
        config = Cfg()
        confirmer = Confirmer(auto_deny=True)

    return App()


def test_gui_wires_the_prompt_when_confirmation_is_on():
    app = _fake_app(True)
    asked = []
    assert desktop.wire_confirmer(app, lambda a, d: asked.append(a) or True)
    assert app.confirmer.confirm("delete_file", "x") is True
    assert asked == ["delete_file"]


def test_gui_leaves_confirmation_off_when_the_user_disabled_it():
    from nexus.security.policy import ConfirmationDenied

    app = _fake_app(False)
    assert not desktop.wire_confirmer(app, lambda a, d: True)
    with pytest.raises(ConfirmationDenied):
        app.confirmer.confirm("delete_file", "x")
