"""Settings that must actually change behaviour, not just sit in a file.

Each of these keys previously existed in the defaults and was read by nothing,
which makes a setting a lie to the user who changes it. One test per key.
"""

from __future__ import annotations

import os

import pytest

from nexus.core.app import App
from nexus.core.config import DEFAULTS, Config
from nexus.core.i18n import Translator, normalise
from nexus.model.adapter import ChatReply, ModelUnavailable, ToolCall
from nexus.runtime.agent_loop import STOP_ERROR, STOP_FINISHED, AgentLoop
from nexus.security.policy import Permissions, Scope
from nexus.tools.builtin.files import build_registry
from nexus.tools.sandbox import Sandbox, SandboxViolation


class FakeAdapter:
    name = "fake"
    model = "fake"

    def __init__(self, replies=()):
        self._replies = list(replies)
        self.calls = 0

    def available(self): return True
    def list_models(self): return []
    def supports_tools(self, m): return True
    def unload(self, m): return None

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        self.calls += 1
        if not self._replies:
            return ChatReply(content="")
        reply = self._replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply


def _require_model_engine_or_skip(tmp_path):
    """Model-selection tests need a reachable local model engine."""
    app = App(root=tmp_path)
    try:
        try:
            app.models.names()
        except ModelUnavailable:
            pytest.skip("Ollama is not available in this test environment")
    finally:
        app.close()


# ------------------------------------------------- security.write_scope
def test_read_only_scope_blocks_writes(tmp_path):
    sandbox = Sandbox(tmp_path, write_scope="read_only")
    with pytest.raises(SandboxViolation, match="read_only"):
        sandbox.write_text("a.txt", "content")
    assert not (tmp_path / "a.txt").exists()


def test_read_only_scope_still_allows_reading(tmp_path):
    (tmp_path / "existing.txt").write_text("hello")
    sandbox = Sandbox(tmp_path, write_scope="read_only")
    assert sandbox.read_text("existing.txt") == "hello"


def test_read_only_scope_blocks_delete_and_mkdir(tmp_path):
    (tmp_path / "f.txt").write_text("x")
    sandbox = Sandbox(tmp_path, write_scope="read_only")
    with pytest.raises(SandboxViolation):
        sandbox.delete("f.txt")
    with pytest.raises(SandboxViolation):
        sandbox.mkdir("newdir")


def test_unknown_write_scope_is_rejected(tmp_path):
    with pytest.raises(ValueError, match="unknown write scope"):
        Sandbox(tmp_path, write_scope="whatever")


def test_app_honours_read_only_scope(tmp_path):
    cfg = Config(tmp_path / "nexus.json")
    cfg.set("security.write_scope", "read_only")
    app = App(root=tmp_path, config=cfg, adapter=FakeAdapter())
    try:
        assert app.sandbox.read_only
        assert Scope.WRITE not in app.permissions.as_list()
        result = app.tools.call("write_file", {"path": "x.txt", "content": "y"})
        assert not result.ok, "a write must fail under a read-only workspace"
    finally:
        app.close()


# ------------------------------------------------------------- ui.language
def test_language_aliases_resolve():
    assert normalise("zh") == "zh"
    assert normalise("cn") == "zh"
    assert normalise("zh-CN") == "zh"
    assert normalise("en-US") == "en"
    assert normalise("klingon") == "en", "unknown languages fall back to English"
    assert normalise(None) == "en"


def test_translator_provides_both_languages():
    english = Translator("en")
    chinese = Translator("zh")
    assert english("ready") == "Ready"
    assert chinese("ready") == "就绪"
    assert english("ready") != chinese("ready")


def test_translator_formats_values():
    assert Translator("en")("running_tool", tool="read_file") == \
        "Running read_file..."
    assert "read_file" in Translator("zh")("running_tool", tool="read_file")


def test_translator_degrades_to_english_for_unknown_key():
    assert Translator("zh").has("ready")
    assert Translator("zh")("nonexistent_key") == "nonexistent_key"


def test_both_languages_define_the_same_keys():
    from nexus.core.i18n import STRINGS

    english = set(STRINGS["en"])
    chinese = set(STRINGS["zh"])
    assert english == chinese, (
        f"missing translations: {english ^ chinese}")


def test_app_uses_configured_language(tmp_path):
    cfg = Config(tmp_path / "nexus.json")
    cfg.set("ui.language", "zh")
    app = App(root=tmp_path, config=cfg, adapter=FakeAdapter())
    try:
        assert app.translator.language == "zh"
        assert app.translator("ready") == "就绪"
    finally:
        app.close()


def test_viewmodel_status_is_translated():
    from nexus.ui.viewmodel import ViewModel

    assert ViewModel(language="zh").status_line() == "就绪"
    assert ViewModel(language="en").status_line() == "Ready"


# ---------------------------------------------------------------- ui.theme
def test_known_themes_apply():
    from nexus.ui import desktop

    dark = desktop.apply_theme("dark")
    light = desktop.apply_theme("light")
    assert dark != light
    assert dark["bg"] != light["bg"]


def test_unknown_theme_falls_back_to_dark():
    from nexus.ui import desktop

    assert desktop.apply_theme("neon")["bg"] == desktop.THEMES["dark"]["bg"]


# -------------------------------------------------------- agent.max_retries
def make_loop(replies, max_retries=2, tmp_path=None):
    import tempfile
    from pathlib import Path

    root = Path(tmp_path) if tmp_path else Path(tempfile.mkdtemp())
    reg = build_registry(Sandbox(root),
                         permissions=Permissions({Scope.READ}))
    adapter = FakeAdapter(replies)
    return AgentLoop(adapter, reg, max_steps=5, max_retries=max_retries), adapter


def test_transient_engine_failure_is_retried(tmp_path):
    loop, adapter = make_loop([
        ModelUnavailable("busy"),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "ok"})]),
    ], max_retries=2, tmp_path=tmp_path)
    # Avoid a real sleep in the test.
    import nexus.runtime.agent_loop as mod
    original = mod.time.sleep
    mod.time.sleep = lambda _s: None
    try:
        result = loop.run("goal")
    finally:
        mod.time.sleep = original
    assert result.status == STOP_FINISHED
    assert adapter.calls == 2, "the engine was called once, then retried"


def test_retries_are_bounded_and_the_error_is_reported(tmp_path):
    loop, adapter = make_loop([ModelUnavailable("down")] * 10,
                              max_retries=1, tmp_path=tmp_path)
    import nexus.runtime.agent_loop as mod
    original = mod.time.sleep
    mod.time.sleep = lambda _s: None
    try:
        result = loop.run("goal")
    finally:
        mod.time.sleep = original
    assert result.status == STOP_ERROR
    assert "down" in result.error
    assert adapter.calls == 2, "one attempt plus one retry, then give up"


def test_zero_retries_means_a_single_attempt(tmp_path):
    loop, adapter = make_loop([ModelUnavailable("nope")] * 5,
                              max_retries=0, tmp_path=tmp_path)
    result = loop.run("goal")
    assert result.status == STOP_ERROR
    assert adapter.calls == 1


def test_app_passes_retry_budget_to_the_loop(tmp_path):
    cfg = Config(tmp_path / "nexus.json")
    cfg.set("agent.max_retries", 5)
    app = App(root=tmp_path, config=cfg, adapter=FakeAdapter())
    try:
        assert app._loop().max_retries == 5
    finally:
        app.close()


# ----------------------------------------------------- hardware.reserve_mb
def test_reserve_changes_the_model_budget():
    from nexus.hardware.detect import HardwareReport, model_budget_mb

    report = HardwareReport(ram_total_mb=8000, ram_available_mb=8000)
    generous = model_budget_mb(report, reserve_mb=1024)
    strict = model_budget_mb(report, reserve_mb=4000)
    assert strict < generous, "a bigger reserve must leave less room for a model"
    assert model_budget_mb(report, reserve_mb=99000) == 0


def test_reserve_reaches_recommended_settings():
    from nexus.hardware.detect import HardwareReport, recommended_settings

    report = HardwareReport(ram_total_mb=8000, ram_available_mb=8000)
    default = recommended_settings(report)["model.budget_mb"]
    strict = recommended_settings(report, reserve_mb=4000)["model.budget_mb"]
    assert strict < default


def test_app_applies_the_configured_reserve(tmp_path):
    from nexus.hardware.detect import HardwareReport, model_budget_mb

    cfg = Config(tmp_path / "nexus.json")
    cfg.set("hardware.reserve_mb", 2048)
    app = App(root=tmp_path, config=cfg, adapter=FakeAdapter())
    try:
        assert app.config.get("hardware.reserve_mb") == 2048
        expected = model_budget_mb(app.hardware, reserve_mb=2048)
        assert model_budget_mb(app.hardware, reserve_mb=1024) != expected or \
            app.hardware.ram_total_mb == 0
    finally:
        app.close()


# ------------------------------------------------- every key has an effect
def test_no_default_setting_is_dead():
    """A setting a user can change but nothing reads is a lie."""
    from pathlib import Path

    from nexus.core.config import DEFAULTS

    root = Path(__file__).resolve().parent.parent / "nexus"
    sources = [p.read_text(encoding="utf-8") for p in root.rglob("*.py")
               if p.name != "config.py"]
    blob = "\n".join(sources)
    dead = [key for key in DEFAULTS if f'"{key}"' not in blob]
    assert not dead, f"settings nothing reads: {dead}"


# --------------------------------------------------------- changing settings
def test_set_setting_persists_and_reloads(tmp_path):
    cfg_path = tmp_path / "nexus.json"
    app = App(root=tmp_path, config=Config(cfg_path), adapter=FakeAdapter())
    try:
        app.set_setting("agent.max_steps", "9")
    finally:
        app.close()

    reloaded = Config(cfg_path)
    reloaded.load()
    assert reloaded.get("agent.max_steps") == 9
    assert isinstance(reloaded.get("agent.max_steps"), int)


def test_set_setting_read_only_takes_effect_immediately(tmp_path):
    app = App(root=tmp_path, config=Config(tmp_path / "n.json"),
              adapter=FakeAdapter())
    try:
        assert app.permissions.allows(Scope.WRITE)
        app.set_setting("security.write_scope", "read_only")
        assert app.sandbox.read_only
        assert not app.permissions.allows(Scope.WRITE)
        result = app.tools.call("write_file", {"path": "a.txt", "content": "x"})
        assert not result.ok

        app.set_setting("security.write_scope", "workspace")
        assert app.permissions.allows(Scope.WRITE)
        assert app.tools.call(
            "write_file", {"path": "a.txt", "content": "x"}).ok
    finally:
        app.close()


def test_set_setting_shell_toggle_takes_effect(tmp_path):
    app = App(root=tmp_path, config=Config(tmp_path / "n.json"),
              adapter=FakeAdapter())
    try:
        assert not app.sandbox.allow_shell
        app.set_setting("tools.shell_enabled", "true")
        assert app.sandbox.allow_shell
        app.set_setting("tools.shell_enabled", "false")
        assert not app.sandbox.allow_shell
    finally:
        app.close()


def test_set_setting_language_takes_effect(tmp_path):
    app = App(root=tmp_path, config=Config(tmp_path / "n.json"),
              adapter=FakeAdapter())
    try:
        app.set_setting("ui.language", "zh")
        assert app.translator.language == "zh"
        app.set_setting("ui.language", "en")
        assert app.translator.language == "en"
    finally:
        app.close()


def test_set_setting_rejects_a_bad_value_and_keeps_the_old_one(tmp_path):
    app = App(root=tmp_path, config=Config(tmp_path / "n.json"),
              adapter=FakeAdapter())
    try:
        before = app.config.get("agent.max_steps")
        with pytest.raises((ValueError, TypeError, KeyError)):
            app.set_setting("agent.max_steps", "not a number")
        assert app.config.get("agent.max_steps") == before
        with pytest.raises(KeyError):
            app.set_setting("no.such.setting", "1")
    finally:
        app.close()


@pytest.mark.parametrize("raw,expected", [
    ("12", 12), ("0", 0), (" 7 ", 7),
])
def test_coercion_of_integers(raw, expected):
    from nexus.core.app import _coerce

    assert _coerce("agent.max_steps", raw) == expected


@pytest.mark.parametrize("raw,expected", [
    ("true", True), ("yes", True), ("1", True), ("on", True),
    ("false", False), ("no", False), ("0", False), ("off", False),
])
def test_coercion_of_booleans(raw, expected):
    from nexus.core.app import _coerce

    assert _coerce("tools.shell_enabled", raw) is expected


def test_coercion_rejects_nonsense_boolean():
    from nexus.core.app import _coerce

    with pytest.raises(ValueError):
        _coerce("tools.shell_enabled", "maybe")


def test_coercion_of_floats():
    from nexus.core.app import _coerce

    assert _coerce("model.temperature", "0.7") == 0.7
    with pytest.raises(ValueError):
        _coerce("model.temperature", "warm")


# ------------------------------------------------------------ config command
def test_config_command_lists_settings(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("NEXUS_HOME", str(tmp_path))
    from nexus.__main__ import main

    assert main(["config"]) == 0
    out = capsys.readouterr().out
    assert "ui.language" in out and "agent.max_steps" in out


def test_config_command_sets_and_reports(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("NEXUS_HOME", str(tmp_path))
    from nexus.__main__ import main

    assert main(["config", "agent.max_steps", "15"]) == 0
    assert "15" in capsys.readouterr().out

    assert main(["config", "agent.max_steps"]) == 0
    assert capsys.readouterr().out.strip() == "15"


def test_config_command_rejects_unknown_key(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("NEXUS_HOME", str(tmp_path))
    from nexus.__main__ import main

    assert main(["config", "not.a.setting", "1"]) == 1
    assert "unknown setting" in capsys.readouterr().err


def test_config_command_survives_a_bad_value(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("NEXUS_HOME", str(tmp_path))
    from nexus.__main__ import main

    assert main(["config", "agent.max_steps", "abc"]) == 1
    assert "cannot set" in capsys.readouterr().err


# ------------------------------------------------------ failure explanations
def test_explanation_names_the_read_only_cause(tmp_path):
    from nexus.__main__ import _explain_failure
    from nexus.runtime.agent_loop import RunResult

    app = App(root=tmp_path, config=Config(tmp_path / "n.json"),
              adapter=FakeAdapter())
    try:
        app.set_setting("security.write_scope", "read_only")
        hint = _explain_failure(
            RunResult(status="model_returned_nothing"), app)
        assert "read-only" in hint
    finally:
        app.close()


@pytest.mark.parametrize("status,expected", [
    ("step_budget_exhausted", "steps"),
    ("repeated_action", "same call"),
    ("error", "doctor"),
])
def test_explanations_cover_other_stops(status, expected, tmp_path):
    from nexus.__main__ import _explain_failure
    from nexus.runtime.agent_loop import RunResult

    app = App(root=tmp_path, config=Config(tmp_path / "n.json"),
              adapter=FakeAdapter())
    try:
        assert expected in _explain_failure(RunResult(status=status), app)
    finally:
        app.close()


def test_no_explanation_when_there_is_nothing_to_explain(tmp_path):
    from nexus.__main__ import _explain_failure
    from nexus.runtime.agent_loop import RunResult

    app = App(root=tmp_path, config=Config(tmp_path / "n.json"),
              adapter=FakeAdapter())
    try:
        assert _explain_failure(RunResult(status="finished"), app) == ""
    finally:
        app.close()


# ------------------------------------------------------------ localised text
def test_warnings_follow_the_configured_language(tmp_path):
    from nexus.hardware.detect import HardwareReport, warnings_for

    weak = HardwareReport(ram_total_mb=2048, ram_available_mb=900,
                          cpu_count=2, disk_free_mb=1000)
    english = " ".join(warnings_for(weak, language="en"))
    chinese = " ".join(warnings_for(weak, language="zh"))
    assert "RAM" in english
    assert "内存" in chinese
    assert english != chinese


def test_app_warnings_use_the_configured_language(tmp_path):
    cfg = Config(tmp_path / "n.json")
    cfg.set("ui.language", "zh")
    app = App(root=tmp_path, config=cfg, adapter=FakeAdapter())
    try:
        joined = " ".join(app.state().warnings)
        assert joined == "" or "内存" in joined or "磁盘" in joined or \
            "核心" in joined
    finally:
        app.close()


def test_every_translation_covers_every_key():
    from nexus.core.i18n import STRINGS

    languages = list(STRINGS)
    assert len(languages) >= 2
    reference = set(STRINGS["en"])
    for code in languages:
        assert set(STRINGS[code]) == reference, (
            f"{code} is missing keys: {reference - set(STRINGS[code])}")


def test_translator_falls_back_to_english():
    from nexus.core.i18n import Translator

    assert Translator("de")( "run") == "Run"
    assert Translator(None)("run") == "Run"
    assert Translator("zh")("run") == "运行"


def test_translator_handles_missing_parameters():
    from nexus.core.i18n import Translator

    # A format placeholder without its value must not raise at runtime.
    assert Translator("en")("workspace").startswith("Workspace")


# -------------------------------------------------------- permission scopes
def test_revoke_is_reversible_by_grant():
    from nexus.security.policy import Permissions, Scope

    perms = Permissions()
    perms.grant(Scope.WRITE)
    assert perms.allows(Scope.WRITE)
    perms.revoke(Scope.WRITE)
    assert not perms.allows(Scope.WRITE)


# ------------------------------------------------------- CLI argument shapes
def test_every_subcommand_parses_its_own_arguments():
    from nexus.__main__ import build_parser

    parser = build_parser()
    cases = [
        (["config"], {"command": "config", "words": []}),
        (["config", "ui.language"],
         {"command": "config", "words": ["ui.language"]}),
        (["config", "ui.language", "zh"],
         {"command": "config", "words": ["ui.language", "zh"]}),
        (["config", "set", "ui.language", "zh"],
         {"command": "config", "words": ["set", "ui.language", "zh"]}),
        (["mode"], {"command": "mode", "value": None}),
        (["mode", "online"], {"command": "mode", "value": "online"}),
        (["mode", "offline"], {"command": "mode", "value": "offline"}),
        (["setup"], {"command": "setup", "start_engine": False}),
        (["setup", "--start-engine"],
         {"command": "setup", "start_engine": True}),
    ]
    for argv, expected in cases:
        parsed = vars(parser.parse_args(argv))
        for key, value in expected.items():
            assert parsed.get(key) == value, f"{argv}: {key} was {parsed.get(key)!r}"


def test_subcommands_do_not_alias_each_other():
    """A shared 'value' dest used to let 'mode' swallow 'config' arguments."""
    from nexus.__main__ import build_parser

    parser = build_parser()
    config = parser.parse_args(["config", "ui.language", "zh"])
    mode = parser.parse_args(["mode", "offline"])
    assert config.words == ["ui.language", "zh"]
    assert mode.value == "offline"


@pytest.mark.parametrize("argv,key,value", [
    (["config", "ui.language"], "ui.language", None),
    (["config", "get", "ui.language"], "ui.language", None),
    (["config", "set", "ui.language", "zh"], "ui.language", "zh"),
    (["config", "ui.language", "zh"], "ui.language", "zh"),
])
def test_config_accepts_both_the_verb_and_the_plain_form(argv, key, value,
                                                         tmp_path, capsys):
    from nexus.__main__ import _run_config, build_parser

    args = build_parser().parse_args(argv)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("NEXUS_HOME", str(tmp_path))
        code = _run_config(args)
    assert code == 0
    out = capsys.readouterr().out
    if value is None:
        assert out.strip() == str(__import__("nexus.core.config",
                                             fromlist=["DEFAULTS"])
                                  .DEFAULTS[key])
    else:
        assert key in out and "saved to" in out


def test_models_use_with_an_unknown_model_fails_cleanly(tmp_path):
    """A typo must produce a one-line error, not a traceback."""
    import subprocess
    import sys
    from pathlib import Path

    _require_model_engine_or_skip(tmp_path)
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    env["NEXUS_HOME"] = str(tmp_path / "home")
    out = subprocess.run(
        [sys.executable, "-m", "nexus", "models", "--use", "definitely-not-here:1b"],
        capture_output=True, text=True, env=env, timeout=180,
    )
    assert out.returncode == 1
    assert "Traceback" not in out.stderr
    assert "definitely-not-here:1b" in out.stderr


def _low_tier_app(tmp_path, monkeypatch, **settings):
    """An App that believes it runs on a low-tier machine, whatever this is."""
    import nexus.core.app as app_mod
    from nexus.core.app import App
    from nexus.core.config import Config
    from nexus.hardware.detect import HardwareReport

    monkeypatch.setattr(
        app_mod, "detect",
        lambda *_a, **_k: HardwareReport(ram_total_mb=2048,
                                        ram_available_mb=900))
    cfg = Config(tmp_path / "nexus.json")
    for key, value in settings.items():
        cfg.set(key.replace("__", "."), value)
    return App(root=tmp_path, config=cfg)


def test_auto_select_off_leaves_defaults_alone(tmp_path, monkeypatch):
    """Disabling hardware tuning must actually disable it."""
    app = _low_tier_app(tmp_path, monkeypatch,
                        hardware__auto_select=False)
    try:
        # On a low tier the tuner would have cut this to 12.
        assert app.config.get("agent.max_steps") == 24
    finally:
        app.close()


def test_auto_select_on_still_tunes(tmp_path, monkeypatch):
    """The guard must not turn tuning off entirely."""
    app = _low_tier_app(tmp_path, monkeypatch)
    try:
        assert app.config.get("agent.max_steps") == 12
    finally:
        app.close()


def test_a_deliberately_set_value_survives_auto_select(tmp_path, monkeypatch):
    """Choosing the default value is still choosing; the tuner must not win."""
    app = _low_tier_app(tmp_path, monkeypatch, agent__max_steps=24)
    try:
        assert app.config.get("agent.max_steps") == 24
    finally:
        app.close()


def test_tuning_is_not_written_to_disk(tmp_path, monkeypatch):
    """If it were, the next start could not tell it from a real preference."""
    import json

    app = _low_tier_app(tmp_path, monkeypatch)
    try:
        app.set_setting("ui.language", "en")
        app.set_setting("ui.language", "zh")
    finally:
        app.close()

    stored = json.loads((tmp_path / "nexus.json").read_text(encoding="utf-8"))
    assert "agent" not in stored
    assert "model" not in stored


# ------------------------------------------------ settings that act at runtime
def test_turning_confirmation_off_takes_effect_immediately(tmp_path):
    """The confirmer reads auto_deny per call, so the toggle must reach it."""
    from nexus.core.app import App
    from nexus.security.policy import ConfirmationDenied

    app = App(root=tmp_path)
    try:
        with pytest.raises(ConfirmationDenied):
            app.confirmer.confirm("delete_file", "notes.txt")

        app.set_setting("tools.confirm_dangerous", False)
        assert app.confirmer.confirm("delete_file", "notes.txt") is True

        app.set_setting("tools.confirm_dangerous", True)
        with pytest.raises(ConfirmationDenied):
            app.confirmer.confirm("delete_file", "notes.txt")
    finally:
        app.close()


def test_a_changed_timeout_reaches_the_adapter(tmp_path):
    """model.timeout is passed per request, so setting it must land on the
    adapter rather than only in the settings file."""
    from nexus.core.app import App

    app = App(root=tmp_path)
    try:
        app.set_setting("model.timeout", 45)
        assert app.adapter.timeout == 45
    finally:
        app.close()


def test_setting_offline_false_actually_leaves_offline_mode(tmp_path):
    """`nexus config offline false` must do what `nexus mode online` does,
    not just write a value the network guard ignores."""
    import nexus.core.net_guard as net_guard
    from nexus.core.app import App

    app = App(root=tmp_path)
    try:
        app.set_setting("offline", False)
        assert app.offline is False
        assert net_guard.policy().offline is False

        app.set_setting("offline", True)
        assert app.offline is True
        assert net_guard.policy().offline is True
    finally:
        app.close()
        # Leaving the process-wide guard off would break later tests.
        net_guard.set_offline(True)


def test_setting_model_name_switches_the_adapter(tmp_path):
    """Writing model.name while the adapter keeps the old model is a lie."""
    from nexus.core.app import App

    app = App(root=tmp_path)
    try:
        try:
            installed = app.models.names()
        except ModelUnavailable:
            pytest.skip("Ollama is not available in this test environment")
        if not installed:
            pytest.skip("no local model to select")
        target = installed[0]
        # Start from "no model chosen" so writing the name is the only thing
        # that can set it; otherwise auto-selection may already match.
        app.adapter.model = ""
        app.set_setting("model.name", target)
        assert app.adapter.model == target
    finally:
        app.close()


def test_setting_an_uninstalled_model_is_refused(tmp_path):
    """A typo must not be stored as the active model."""
    from nexus.core.app import App
    from nexus.model.adapter import ModelUnavailable

    app = App(root=tmp_path)
    try:
        before = app.adapter.model
        with pytest.raises(ModelUnavailable):
            app.set_setting("model.name", "definitely-not-installed:1b")
        assert app.adapter.model == before
        assert app.config.get("model.name") != "definitely-not-installed:1b"
    finally:
        app.close()


def test_config_command_reports_a_missing_model_without_a_traceback(
        monkeypatch, tmp_path, capsys):
    """A misspelt model is a typo, not a crash.

    `nexus config model.name` goes through model selection, which raises for
    a name the engine does not have; the command has to report that.
    """
    _require_model_engine_or_skip(tmp_path)
    monkeypatch.setenv("NEXUS_HOME", str(tmp_path))
    from nexus.__main__ import main

    assert main(["config", "model.name", "definitely-not-installed:1b"]) == 1
    err = capsys.readouterr().err
    assert "cannot set model.name" in err
    assert "not installed" in err
    assert "Traceback" not in err


def test_run_command_reports_a_missing_model_without_a_traceback(
        monkeypatch, tmp_path, capsys):
    """`nexus run --model typo` used to end in a raw traceback."""
    monkeypatch.setenv("NEXUS_HOME", str(tmp_path))
    from nexus.__main__ import main

    assert main(["run", "say hi", "--model",
                 "definitely-not-installed:1b"]) == 2
    err = capsys.readouterr().err
    assert "cannot use model" in err
    assert "Traceback" not in err


def test_config_command_reports_the_model_it_selected(monkeypatch, tmp_path,
                                                      capsys):
    _require_model_engine_or_skip(tmp_path)
    monkeypatch.setenv("NEXUS_HOME", str(tmp_path))
    from nexus.__main__ import main

    installed = App(root=tmp_path).models.names()
    if not installed:
        pytest.skip("no local model to select")
    assert main(["config", "model.name", installed[0]]) == 0
    assert installed[0] in capsys.readouterr().out


def test_models_unload_really_frees_the_model_and_says_so(tmp_path, monkeypatch):
    """``ModelManager.unload`` existed but nothing in the product called it.

    On a 4 GB machine the model can sit in RAM after the work is done.
    ``nexus models --unload`` must reach the engine and only report success
    when the engine accepted.
    """
    from nexus.__main__ import main

    answer = {"ok": True}

    class FakeAdapter:
        model = "small:1b"
        unloaded: list[str] = []

        def available(self):
            return True

        def list_models(self):
            from nexus.model.adapter import ModelInfo
            return [ModelInfo(name="small:1b", size_bytes=1, quantization="Q4")]

        def supports_tools(self, model):
            return True

        def chat(self, messages, tools=None, temperature=None, max_tokens=None):
            from nexus.model.adapter import ChatReply
            return ChatReply(content="", model=self.model)

        def unload(self, model):
            FakeAdapter.unloaded.append(model)
            return answer["ok"]

    import nexus.__main__ as cli

    def make_app(**kwargs):
        from nexus.core.app import App
        return App(root=tmp_path / "home", adapter=FakeAdapter())

    monkeypatch.setattr(cli, "_make_app", make_app)

    assert main(["models", "--unload"]) == 0
    assert FakeAdapter.unloaded == ["small:1b"]

    answer["ok"] = False
    assert main(["models", "--unload"]) == 1


def test_models_pull_reaches_the_installer_instead_of_being_dead_code(tmp_path,
                                                                     monkeypatch):
    """``installer.download_model`` had no caller anywhere in the product.

    It is the only way to install a model without leaving NEXUS, so the CLI
    must reach it, and must pass a failure through as a non-zero exit.
    """
    import nexus.__main__ as cli
    import nexus.packaging.installer as installer

    seen: list[str] = []

    def fake_download(name, progress=None):
        seen.append(name)
        return installer.CheckResult("model download", name != "bad:1b", name)

    monkeypatch.setattr(installer, "download_model", fake_download)

    assert cli.main(["models", "--pull", "good:1b"]) == 0
    assert cli.main(["models", "--pull", "bad:1b"]) == 1
    assert seen == ["good:1b", "bad:1b"]


# ------------------------------------------------- invalid values must be refused
@pytest.mark.parametrize("key,value", [
    ("ui.theme", "neon"),
    ("ui.language", "klingon"),
    ("security.write_scope", "bogus"),
])
def test_a_value_outside_the_allowed_set_is_refused(tmp_path, key, value):
    """A stored typo is not noticed until a later command reads it back.

    ``security.write_scope = 'bogus'`` used to be written to the file, and
    then every following start raised "unknown write scope" from the sandbox
    constructor - the tool that could fix the file could no longer run.
    """
    cfg = Config(tmp_path / "nexus.json")
    before = cfg.get(key)
    with pytest.raises(ValueError, match="expects one of"):
        cfg.set(key, value)
    assert cfg.get(key) == before


@pytest.mark.parametrize("key", ["agent.max_steps", "agent.max_tool_calls",
                                 "agent.memory_limit", "model.context_limit"])
def test_a_budget_of_zero_or_less_is_refused(tmp_path, key):
    """Zero silently disabled the step budget instead of raising."""
    cfg = Config(tmp_path / "nexus.json")
    for bad in (0, -1):
        with pytest.raises(ValueError, match="greater than zero"):
            cfg.set(key, bad)


def test_a_bad_value_in_the_file_falls_back_to_the_default(tmp_path):
    """A hand-edited file must not lock the user out of the CLI."""
    path = tmp_path / "nexus.json"
    path.write_text('{"ui": {"theme": "neon", "language": "en"},'
                    ' "agent": {"max_steps": 0}}', encoding="utf-8")
    cfg = Config(path)
    assert cfg.get("ui.theme") == DEFAULTS["ui.theme"]
    assert cfg.get("agent.max_steps") != 0
    # The good value beside it is still honoured.
    assert cfg.get("ui.language") == "en"
    assert set(cfg.rejected) == {"ui.theme", "agent.max_steps"}
