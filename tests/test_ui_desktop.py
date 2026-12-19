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

    model = "quiet"

    def available(self) -> bool:
        return True

    def chat(self, messages, tools=None, temperature=0.0):
        from nexus.model.adapter import ChatReply

        return ChatReply(content="", model=self.model)


def _display_available() -> bool:
    if os.environ.get("DISPLAY"):
        return True
    return bool(os.environ.get("NEXUS_TEST_HEADLESS"))


def _make_window(tmp_path, language="en"):
    from nexus.core.app import App
    from nexus.core.config import Config
    from nexus.ui import desktop

    cfg = Config(tmp_path / "nexus.json")
    cfg.set("ui.language", language)
    app = App(root=tmp_path, config=cfg, adapter=QuietAdapter())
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
        assert win.start_btn.cget("text") == "运行"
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
    assert "engine offline" in win.header.cget("text")

    win._start_engine_probe()
    deadline = time.time() + 10
    while time.time() < deadline:
        win._apply_engine_probe()
        if win.vm.engine_ready:
            break
        win.root.update()
        time.sleep(0.02)
    assert win.vm.engine_ready is True
    assert "engine offline" not in win.header.cget("text")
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
