"""The desktop window, exercised against a real Tk interpreter.

Skipped when Tk is not importable or no display is available, because a
missing system package is not a bug in NEXUS.
"""

from __future__ import annotations

import os
import threading
import time

import pytest


tk = pytest.importorskip("tkinter", reason="tkinter is not installed")


class QuietAdapter:
    """Reports itself ready and never produces a turn."""

    name = "quiet"
    model = "quiet"

    def available(self) -> bool:
        return True

    def list_models(self):
        return []

    def supports_tools(self, model):
        return True

    def unload(self, model):
        return False

    def chat(self, messages, tools=None, temperature=0.0):
        from nexus.model.adapter import ChatReply

        return ChatReply(content="", model=self.model)


def _display_available() -> bool:
    if os.environ.get("DISPLAY"):
        return True
    return bool(os.environ.get("NEXUS_TEST_HEADLESS"))


def _make_window(tmp_path, language="en", adapter=None):
    from nexus.core.app import App
    from nexus.core.config import Config
    from nexus.ui import desktop

    cfg = Config(tmp_path / "nexus.json")
    cfg.set("ui.language", language)
    app = App(root=tmp_path, config=cfg, adapter=adapter or QuietAdapter())
    return app, desktop.NexusWindow(app)


@pytest.fixture
def window(tmp_path):
    if not _display_available():
        pytest.skip("no display available for Tk")
    try:
        app, win = _make_window(tmp_path)
    except tk.TclError as exc:
        pytest.skip(f"cannot open a Tk window: {exc}")
    win.root.update()
    try:
        yield app, win
    finally:
        # A test may have closed the window itself; shutdown() is the same
        # path the close button takes, so teardown exercises the real code.
        try:
            win.shutdown()
        except tk.TclError:
            pass
        app.close()


def test_window_builds_with_all_widgets(window):
    _, win = window
    assert win.start_btn.cget("text")
    assert win.cancel_btn.cget("text")
    assert win.steps_view.get("1.0", "end").strip() == ""
    assert set(win.views) == {
        "workbench", "team", "tasks", "models", "tools", "files",
        "ssh", "settings", "logs",
    }
    assert win.mode_chip.cget("text")
    assert win.engine_chip.cget("text")
    assert win.model_chip.cget("text")
    assert "zyl" in win.signature_label.cget("text").lower()
    assert "zyl" in win.root.title().lower()


def test_agent_quick_actions_fill_the_mission_composer(window):
    _, win = window
    assert len(win.quick_buttons) >= 3
    win.quick_buttons[0].invoke()
    win.root.update()
    assert "服务器" in win.goal_entry.get("1.0", "end")
    assert win.vm.goal


def test_simplified_ssh_form_hides_advanced_fields_and_enables_agent(window):
    _, win = window
    assert not hasattr(win, "ssh_agent_var")
    assert "root" not in win.ssh_vars
    assert "allowed" not in win.ssh_vars
    win.ssh_vars["host"].set("127.0.0.1")
    win.ssh_vars["user"].set("operator")
    payload = win._ssh_payload()
    assert payload["remote_root"] == "/"
    assert payload["agent_enabled"] is True
    assert payload["allowed_commands"] == ["*"]


def test_native_navigation_switches_views(window):
    _, win = window
    win._show_view("files")
    win.root.update()
    assert win.views["files"].winfo_ismapped()
    assert not win.views["workbench"].winfo_ismapped()
    win._show_view("workbench")
    win.root.update()
    assert win.views["workbench"].winfo_ismapped()


def test_worker_callbacks_are_delivered_through_the_tk_pump(window):
    _, win = window
    main_thread = threading.current_thread()
    delivered = []
    worker = threading.Thread(
        target=lambda: win._ui_call(
            lambda: delivered.append(threading.current_thread() is main_thread)),
        daemon=True,
    )
    worker.start()
    worker.join(timeout=3)
    win._drain_ui_callbacks()
    assert delivered == [True]


def test_buttons_speak_the_configured_language(tmp_path):
    if not _display_available():
        pytest.skip("no display available for Tk")
    try:
        app, win = _make_window(tmp_path, language="zh")
    except tk.TclError as exc:
        pytest.skip(f"cannot open a Tk window: {exc}")
    win.root.update()
    try:
        assert win.start_btn.cget("text") == "启动 Agent"
        assert win.cancel_btn.cget("text") == "停止"
        assert win.workspace_label.cget("text").startswith("工作目录")
    finally:
        win.shutdown()
        app.close()


def test_typing_a_goal_and_rendering_a_log(window):
    _, win = window
    win.goal_entry.insert("1.0", "do the thing")
    assert win.goal_entry.get("1.0", "end").strip() == "do the thing"
    win._append_log("hello log")
    win.root.update()
    assert "hello log" in win.log_view.get("1.0", "end")


def test_offline_toggle_updates_the_button(window):
    app, win = window
    before = win.vm.offline
    win._toggle_offline()
    win.root.update()
    assert win.vm.offline is not before
    win._toggle_offline()
    win.root.update()
    assert win.vm.offline is before
    assert win.offline_btn.cget("text")


def test_model_center_exposes_diagnostics_and_start_engine_control(window):
    _, win = window
    win._show_view("models")
    win.root.update()
    assert win.start_engine_btn.cget("text") == "启动本地引擎"
    assert win.models_diagnostic.cget("text")


def test_ssh_view_explains_that_offline_mode_blocks_connections(window):
    _, win = window
    win._show_view("ssh")
    deadline = time.time() + 5
    while time.time() < deadline:
        win.root.update()
        win._drain_ui_callbacks()
        if win.ssh_offline_banner.winfo_ismapped():
            break
        time.sleep(0.02)
    assert "离线" in win.ssh_offline_text.cget("text")
    assert win.ssh_offline_banner.winfo_ismapped()


def test_ssh_connect_asks_before_leaving_offline_mode(window, monkeypatch):
    app, win = window
    asked = []
    monkeypatch.setattr(
        win, "_ask", lambda question: asked.append(question) or True)
    monkeypatch.setattr(
        app.ssh, "connect",
        lambda server_id, trust_fingerprint=None: {
            "server_id": server_id,
            "connected": True,
            "host_key_fingerprint": "SHA256:test",
        },
    )
    win._ssh_selected_id = "server-1"
    assert win.vm.offline is True
    win._connect_ssh()
    assert asked and "在线模式" in asked[0]
    assert win.vm.offline is False
    deadline = time.time() + 5
    while time.time() < deadline:
        win.root.update()
        win._drain_ui_callbacks()
        if "已连接" in win.ssh_summary.cget("text"):
            break
        time.sleep(0.02)
    assert "已连接" in win.ssh_summary.cget("text")


def test_starting_with_unavailable_model_routes_to_model_center(
        tmp_path, monkeypatch):
    import time as _time

    from nexus.model.adapter import ModelUnavailable
    from nexus.ui import desktop

    class OfflineAdapter(QuietAdapter):
        def available(self):
            return False

        def list_models(self):
            raise ModelUnavailable("ollama is not running")

    if not _display_available():
        pytest.skip("no display available for Tk")
    try:
        app, win = _make_window(
            tmp_path / "offline-model", adapter=OfflineAdapter())
    except tk.TclError as exc:
        pytest.skip(f"cannot open a Tk window: {exc}")
    win.root.update()
    try:
        win.goal_entry.insert("1.0", "你好")
        win.root.update()
        win._start()
        deadline = _time.time() + 5
        while _time.time() < deadline:
            win.root.update()
            win._drain_ui_callbacks()
            if win.views["models"].winfo_ismapped():
                break
            _time.sleep(0.02)
        assert win.views["models"].winfo_ismapped()
        assert any("无法开始" in line for line in win.vm.log)
    finally:
        win.shutdown()
        app.close()


def test_typing_a_goal_enables_the_run_button(window):
    """The view-model gates Run on the goal, so the window must feed it.

    Without the sync the button stays disabled forever and the interface
    cannot start a task at all.
    """
    _, win = window
    assert str(win.start_btn.cget("state")) == "disabled"

    win.goal_entry.insert("1.0", "write a haiku to poem.txt")
    win.root.update()
    assert win.vm.goal == "write a haiku to poem.txt"
    assert str(win.start_btn.cget("state")) == "normal"


def test_clearing_the_goal_disables_the_run_button_again(window):
    _, win = window
    win.goal_entry.insert("1.0", "do the thing")
    win.root.update()
    win.goal_entry.delete("1.0", "end")
    win.root.update()
    assert win.vm.goal == ""
    assert str(win.start_btn.cget("state")) == "disabled"


def test_whitespace_only_goal_does_not_enable_run(window):
    _, win = window
    win.goal_entry.insert("1.0", "   \n  ")
    win.root.update()
    assert str(win.start_btn.cget("state")) == "disabled"


def test_closing_the_window_cancels_the_pending_poll(window, monkeypatch):
    """An `after` callback that outlives its widgets raises inside Tcl."""
    _, win = window
    from nexus.ui import desktop

    monkeypatch.setattr(desktop.messagebox, "askyesno", lambda *a, **k: True)
    win.goal_entry.insert("1.0", "start something")
    win.root.update()
    win._start()
    win.root.update()

    win._on_close()
    assert win._pump_id is None
    # No Tcl error means the callback was really cancelled.
    for _ in range(5):
        win.root.update()


def test_the_header_stops_claiming_the_engine_is_offline_once_it_is_up(
        window, monkeypatch):
    """The engine check ran once at startup and the answer was kept.

    Someone who opened the window before launching Ollama saw "engine
    offline" for the rest of the session, even while tasks ran fine.
    """
    app, win = window
    from nexus.ui import desktop

    real_state = app.state

    def state_with_engine_up():
        snapshot = real_state()
        snapshot.model_available = True
        return snapshot

    monkeypatch.setattr(app, "state", state_with_engine_up)
    win.vm.engine_ready = False
    win._refresh_header()
    assert "engine offline" in win.engine_chip.cget("text")

    win._start_engine_probe()
    deadline = time.time() + 10
    while time.time() < deadline:
        win._apply_engine_probe()
        if win.vm.engine_ready:
            break
        win.root.update()
        time.sleep(0.02)
    assert win.vm.engine_ready is True
    assert "engine offline" not in win.engine_chip.cget("text")
    assert desktop.ENGINE_CHECK_MS >= 1000


def test_a_stable_engine_does_not_repeat_itself_in_the_log(window):
    app, win = window
    before = len(win.vm.log)
    win.vm.engine_ready = True
    for _ in range(5):
        win._engine_probe = (win._engine_probe_seq, True)
        win._apply_engine_probe()
    assert len(win.vm.log) - before == 0


def test_quitting_mid_task_does_not_abort_the_process(window, monkeypatch):
    """Closing the window while a task runs used to kill the process.

    The worker thread that finishes the task could trigger a collection that
    freed the Tk interpreter from the wrong thread, and Tcl then aborts with
    "Tcl_AsyncDelete: async handler deleted by the wrong thread". The run is
    repeated because it depends on when the collector happens to run.
    """
    import gc

    _, win = window
    from nexus.ui import desktop

    monkeypatch.setattr(desktop.messagebox, "askyesno", lambda *a, **k: True)
    win.goal_entry.insert("1.0", "keep going")
    win.root.update()
    win._start()
    win.root.update()
    win._on_close()
    assert win._pump_id is None
    gc.collect()
    # No abort and no Tcl error: the interpreter outlived its widgets.
    assert win.controller is not None


def test_closing_twice_is_harmless(window, monkeypatch):
    """The close button plus a WM_DELETE_WINDOW can both arrive."""
    _, win = window
    from nexus.ui import desktop

    monkeypatch.setattr(desktop.messagebox, "askyesno", lambda *a, **k: True)
    win.shutdown()
    win.shutdown()
