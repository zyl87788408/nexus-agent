"""The composition root wires layers correctly and stays isolated."""

from __future__ import annotations

import time

import pytest

from nexus import __version__
from nexus.core import net_guard
from nexus.core.app import App
from nexus.core.config import DEFAULTS, Config
from nexus.memory.store import Store
from nexus.model.adapter import ChatReply, ModelInfo, ToolCall


class FakeAdapter:
    name = "fake"
    model = "fake:1b"

    def __init__(self, replies=()):
        self._replies = list(replies)
        self.available_flag = True

    def available(self):
        return self.available_flag

    def list_models(self):
        return [ModelInfo(name="fake:1b", size_bytes=200 * 1024 * 1024)]

    def supports_tools(self, model):
        return True

    def unload(self, model):
        return None

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        if self._replies:
            return self._replies.pop(0)
        return ChatReply(content="done")


@pytest.fixture
def app(tmp_path):
    instance = App(root=tmp_path, adapter=FakeAdapter())
    yield instance
    instance.close()


def test_app_builds_all_layers(app):
    assert app.store is not None
    assert app.tools.names()
    assert app.runner is not None
    assert app.sandbox.root.is_dir()


def test_app_starts_offline_by_default(app):
    assert app.offline is True
    assert net_guard.policy().offline is True


def test_app_state_is_serialisable(app):
    state = app.state().to_dict()
    assert state["version"] == __version__
    assert state["offline"] is True
    assert state["hardware"]["tier"] in {"low", "medium", "high"}


def test_workspace_is_created_inside_the_root(app, tmp_path):
    assert app.workspace == (tmp_path / "data" / "workspace").resolve()
    assert app.workspace.is_dir()


def test_site_packages_install_keeps_data_out_of_the_package(tmp_path, monkeypatch):
    # A pip-installed copy must not store the user's data inside site-packages,
    # where an upgrade or uninstall would delete it.
    from nexus.core import paths as paths_mod

    installed = tmp_path / "venv" / "lib" / "python3.12" / "site-packages"
    installed.mkdir(parents=True)
    monkeypatch.setattr(paths_mod, "_package_root", lambda: installed)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("NEXUS_HOME", raising=False)
    paths = paths_mod.Paths()
    assert paths.base != installed
    assert "site-packages" not in paths.base.parts


def test_switching_offline_persists(app):
    app.set_offline(False)
    assert Config(app.paths.config_file).get("offline") is False
    app.set_offline(True)


def test_tool_execution_end_to_end_through_app(app):
    app.sandbox.write_text("hello.txt", "hi there")
    result = app.tools.call("read_file", {"path": "hello.txt"})
    assert result.ok
    assert result.output["content"] == "hi there"


def test_app_run_produces_a_task_record(app):
    app.adapter._replies = [
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "nothing to do"})]),
    ]
    # A product entry point routes by task shape. Use a file-shaped goal so
    # this test continues to exercise task persistence and tool completion,
    # rather than the no-tool conversation path.
    result = app.runner.run_sync("列出目录", task_id="app-task")
    assert result.completed
    assert app.store.get_task("app-task")["status"] == "completed"


def test_memory_wrapper_roundtrip(app):
    app.remember("the user works in Chinese", tags=["prefs"])
    hits = app.recall("Chinese")
    assert hits and "Chinese" in hits[0]["content"]


def test_audit_log_records_tool_calls(app):
    app.tools.call("list_dir", {"path": "."})
    entries = app.audit.tail(10)
    assert any(e["event"] == "tool_ok" and e.get("tool") == "list_dir"
               for e in entries)


def test_backend_setting_is_validated_and_selects_a_real_adapter(tmp_path):
    """Multi-provider support must reject names that have no implementation."""
    cfg = Config(tmp_path / "nexus.json")
    assert DEFAULTS["model.backend"] == "ollama"
    cfg.set("model.backend", "openai")
    assert cfg.get("model.backend") == "openai"
    with pytest.raises(ValueError):
        cfg.set("model.backend", "magic")


def test_backend_switch_rebuilds_the_live_adapter(tmp_path):
    from nexus.model.openai import OpenAICompatibleAdapter

    cfg = Config(tmp_path / "nexus.json")
    instance = App(root=tmp_path, config=cfg)
    try:
        instance.set_setting("model.backend", "openai")
        assert isinstance(instance.adapter, OpenAICompatibleAdapter)
        instance.set_setting("model.backend", "ollama")
        assert instance.adapter.name == "ollama"
    finally:
        instance.close()


def test_state_caches_availability_probes(tmp_path):
    class CountingAdapter:
        name = "counting"
        model = "counting-model"

        def __init__(self):
            self.probes = 0

        def available(self):
            self.probes += 1
            return True

    adapter = CountingAdapter()
    instance = App(root=tmp_path, adapter=adapter)
    try:
        assert instance.state().model_available is True
        assert instance.state().model_available is True
        assert adapter.probes == 1
        instance.set_offline(False)
        assert instance.state().model_available is True
        assert adapter.probes == 2
    finally:
        instance.close()


def test_shutdown_cancels_and_releases(app):
    app.close()
    # Closing twice must not explode; the UI may call it from a signal handler.
    app.close()


# ------------------------------------------------- models must be able to act
class _NoToolsAdapter:
    """An installed model the engine reports as unable to call tools."""

    name = "no-tools"
    model = "tiny-1"

    def available(self):
        return True

    def list_models(self):
        from nexus.model.adapter import ModelInfo
        return [ModelInfo(name="tiny-1", size_bytes=1, quantization="Q4")]

    def supports_tools(self, model):
        return False

    def unload(self, model):
        return None


def test_a_model_without_tool_support_is_reported(app):
    """A model that cannot call tools is reported as such, not assumed fine."""
    assert app.model_supports_tools() is True  # FakeAdapter supports tools
    try:
        app.adapter = _NoToolsAdapter()
        assert app.model_supports_tools() is False
        # An engine that errors out must read as "no", not as "maybe yes".
        class Broken(_NoToolsAdapter):
            def supports_tools(self, model):
                raise RuntimeError("engine gone")
        app.adapter = Broken()
        assert app.model_supports_tools() is False
    finally:
        app.close()


def test_closing_during_a_task_records_the_outcome_before_the_store_shuts(tmp_path):
    """Quitting mid-task used to lose the task's final status.

    ``close()`` cancelled the worker, which only raises a flag, and then shut
    the database immediately. The worker's own bookkeeping then hit
    "Cannot operate on a closed database", printed a traceback on exit, and
    the task stayed "running" in the store - so the next start offered to
    resume a task the user had already abandoned.
    """
    class Slow:
        name = "slow"
        model = "slow-1"

        def available(self): return True
        def list_models(self): return []
        def supports_tools(self, model): return True
        def unload(self, model): return None

        def chat(self, messages, *, tools=None, temperature=None,
                 max_tokens=None):
            time.sleep(0.2)
            return ChatReply(tool_calls=[ToolCall("list_dir", {"path": "."})])

    cfg = Config(tmp_path / "nexus.json")
    app = App(root=tmp_path, config=cfg, adapter=Slow())
    handle = app.runner.start("列出当前目录", plan_factory=lambda: None)
    time.sleep(0.3)
    app.close()

    assert not app.runner.active(), "close must wait for the worker to finish"
    reopened = Store(tmp_path / "data" / "nexus.db")
    try:
        record = reopened.get_task(handle.task_id)
        assert record["status"] == "cancelled", record
    finally:
        reopened.close()


def test_close_does_not_wait_forever_on_a_stuck_model_call(tmp_path):
    """A model call that never returns must not hang the shutdown.

    The worker keeps the database open in that case, which is harmless: every
    write is committed, and process exit releases the file.
    """
    class Stuck:
        name = "stuck"
        model = "stuck-1"
        def available(self): return True
        def list_models(self): return []
        def supports_tools(self, model): return True
        def unload(self, model): return None

        def chat(self, messages, *, tools=None, temperature=None,
                 max_tokens=None):
            time.sleep(30)
            return ChatReply(content="late", model=self.model)

    cfg = Config(tmp_path / "nexus.json")
    app = App(root=tmp_path, config=cfg, adapter=Stuck())
    app.runner.start("stall", plan_factory=lambda: None)
    started = time.time()
    app.close(timeout=0.5)
    assert time.time() - started < 10, "close must respect its timeout"
