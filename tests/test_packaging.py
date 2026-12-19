"""Installer checks and the offline acceptance tool.

The acceptance tool's honesty is itself under test: a run that could not
disconnect the machine must never claim to be a complete offline acceptance.
"""

from __future__ import annotations

import json
import os

import pytest

from nexus.core import net_guard
from nexus.packaging import installer
from nexus.packaging.verify_offline import (
    FAIL,
    PASS,
    SKIP,
    AcceptanceReport,
    Check,
    describe_disconnect,
    probe_internet,
    run_acceptance,
    write_report,
)


# ------------------------------------------------------------- installer
def test_python_check_passes_on_supported_version():
    assert installer.check_python().ok


def test_writable_check_passes(tmp_path, monkeypatch):
    from nexus.core import paths as paths_mod

    monkeypatch.setattr(paths_mod, "_default", paths_mod.Paths(tmp_path))
    assert installer.check_writable().ok


def test_offline_guard_check_passes_while_offline():
    net_guard.set_offline(True)
    assert installer.check_offline_guard().ok
    net_guard.set_offline(True)


def test_engine_check_reports_a_clear_message_when_down():
    result = installer.check_engine("http://127.0.0.1:9")
    assert not result.ok
    assert "not reachable" in result.detail


def test_engine_check_rejects_remote_hosts():
    result = installer.check_engine("http://10.0.0.5:11434")
    assert not result.ok


def test_setup_report_marks_fatal_failures():
    report = installer.SetupReport(checks=[
        installer.CheckResult("a", True),
        installer.CheckResult("b", False, "bad", fatal=True),
    ])
    assert not report.ok


def test_setup_report_ignores_non_fatal_warnings():
    report = installer.SetupReport(checks=[
        installer.CheckResult("a", True),
        installer.CheckResult("b", False, "optional", fatal=False),
    ])
    assert report.ok
    assert "warn" in report.as_text()


def test_model_download_refused_while_offline():
    net_guard.set_offline(True)
    result = installer.download_model("any:model")
    assert not result.ok
    assert "offline mode" in result.detail


# -------------------------------------------------------- acceptance tool
def test_probe_internet_returns_a_bool():
    assert isinstance(probe_internet(timeout=0.5), bool)


def test_describe_disconnect_is_consistent():
    state, explanation = describe_disconnect()
    assert state in ("yes", "no")
    assert explanation


def test_report_is_not_complete_without_a_physical_disconnect():
    report = AcceptanceReport(physical_disconnect="no")
    report.add("everything", PASS)
    assert not report.complete, (
        "an online machine must never be reported as a passed offline acceptance")
    text = report.as_text()
    assert "NOT A COMPLETE OFFLINE ACCEPTANCE" in text


def test_report_is_complete_when_offline_and_all_pass():
    report = AcceptanceReport(physical_disconnect="yes")
    report.add("a", PASS)
    report.add("b", PASS)
    assert report.complete
    assert "RESULT: PASS" in report.as_text()


def test_report_fails_when_a_check_fails():
    report = AcceptanceReport(physical_disconnect="yes")
    report.add("a", PASS)
    report.add("b", FAIL, "broke")
    assert not report.complete
    assert "RESULT: FAIL" in report.as_text()


def test_report_incomplete_when_something_is_unverified():
    report = AcceptanceReport(physical_disconnect="yes")
    report.add("a", PASS)
    report.add("b", SKIP, "cannot test here")
    assert not report.complete
    assert "INCOMPLETE" in report.as_text()


def test_report_serialises_to_json():
    report = AcceptanceReport(physical_disconnect="no")
    report.add("a", PASS, "fine", extra=1)
    payload = json.loads(json.dumps(report.to_dict()))
    assert payload["counts"]["verified"] == 1
    assert payload["complete_acceptance"] is False
    assert payload["checks"][0]["evidence"] == {"extra": 1}


def test_write_report_creates_the_file(tmp_path):
    report = AcceptanceReport(physical_disconnect="no")
    report.add("a", PASS)
    target = tmp_path / "reports" / "acceptance.json"
    write_report(report, target)
    assert target.is_file()
    assert json.loads(target.read_text())["checks"][0]["name"] == "a"


def test_check_serialises():
    check = Check(name="x", status=PASS, detail="d", evidence={"k": "v"})
    assert check.to_dict() == {"name": "x", "status": PASS, "detail": "d",
                               "evidence": {"k": "v"}}


# ---------------------------------------------------------- engine discovery
def test_find_engine_prefers_path(monkeypatch):
    from nexus.packaging import installer

    monkeypatch.setattr(installer.shutil, "which",
                        lambda name: "/usr/bin/ollama")
    assert installer.find_engine() == "/usr/bin/ollama"


def test_find_engine_falls_back_to_known_locations(monkeypatch, tmp_path):
    from nexus.packaging import installer

    fake = tmp_path / "ollama"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setattr(installer.shutil, "which", lambda name: None)
    monkeypatch.setattr(installer, "ENGINE_LOCATIONS", (str(fake),))
    assert installer.find_engine() == str(fake)


def test_find_engine_returns_none_when_absent(monkeypatch, tmp_path):
    from nexus.packaging import installer

    monkeypatch.setattr(installer.shutil, "which", lambda name: None)
    monkeypatch.setattr(installer, "ENGINE_LOCATIONS",
                        (str(tmp_path / "nope"),))
    assert installer.find_engine() is None


def test_launch_engine_reports_a_missing_binary(monkeypatch):
    from nexus.packaging import installer

    monkeypatch.setattr(installer, "find_engine", lambda: None)
    result = installer.launch_engine()
    assert not result.ok
    assert "no ollama executable" in result.detail


def test_setup_accepts_the_start_engine_flag():
    from nexus.__main__ import build_parser

    args = build_parser().parse_args(["setup", "--start-engine"])
    assert args.command == "setup" and args.start_engine is True

    plain = build_parser().parse_args(["setup"])
    assert plain.start_engine is False


# ------------------------------------------- the retry check must be honest
def _acceptance_with(tmp_path, monkeypatch, adapter):
    """Run the acceptance tool against a stubbed engine in a temp home."""
    from nexus.core import paths as paths_mod
    from nexus.core.app import App

    monkeypatch.setattr(paths_mod, "_default", paths_mod.Paths(tmp_path))
    return run_acceptance(app_factory=lambda: App(root=tmp_path,
                                                  adapter=adapter))


def _check(report, name):
    return next(c for c in report.checks if c.name == name)


def test_retry_check_passes_when_the_loop_recovers(tmp_path, monkeypatch):
    class Flaky:
        model = "flaky"

        def __init__(self):
            self.calls = 0

        def available(self):
            return True

        def list_models(self):
            from nexus.model.adapter import ModelInfo
            return [ModelInfo(name="flaky")]

        def supports_tools(self, name=None):
            return True

        def unload(self, name=None):
            return None

        def chat(self, messages, tools=None, temperature=None, max_tokens=None):
            from nexus.model.adapter import ChatReply

            self.calls += 1
            if self.calls <= 2:
                raise RuntimeError("engine overloaded")
            return ChatReply(content="ready")

    report = _acceptance_with(tmp_path, monkeypatch, Flaky())
    retry = _check(report, "12. failure retry/repair")
    assert retry.status == PASS, retry.detail


def test_retry_check_fails_when_the_loop_does_not_retry(tmp_path, monkeypatch):
    """A loop that gives up on the first hiccup must not be reported as good."""
    import nexus.runtime.agent_loop as loop_mod

    monkeypatch.setattr(loop_mod.AgentLoop, "_chat_with_retry",
                        lambda self, *a, **k: (None, "boom", "boom"))

    class Ready:
        model = "ready"

        def available(self):
            return True

        def list_models(self):
            from nexus.model.adapter import ModelInfo
            return [ModelInfo(name="ready")]

        def supports_tools(self, name=None):
            return True

        def unload(self, name=None):
            return None

        def chat(self, messages, tools=None, temperature=None, max_tokens=None):
            from nexus.model.adapter import ChatReply

            return ChatReply(content="ready")

    report = _acceptance_with(tmp_path, monkeypatch, Ready())
    assert _check(report, "12. failure retry/repair").status == FAIL


# ----------------------------------- shell isolation must be really checked
def _probe_reply(monkeypatch, verdict):
    """Make the isolation probe report ``verdict`` regardless of this host.

    The check is inherently environment-dependent: on a machine with no route
    out, a command stays inside even with no isolation at all. A test that
    relied on the host having a route would pass or fail depending on where it
    runs, so the probe's own answer is stubbed and the decision logic is what
    gets tested. ``echo`` still runs for real.
    """
    import subprocess as sp

    real_run = sp.run

    def fake_run(argv, *args, **kwargs):
        text = " ".join(argv) if isinstance(argv, (list, tuple)) else str(argv)
        if "isolated-ok" in text:
            return real_run(argv, *args, **kwargs)
        return sp.CompletedProcess(argv, 0, stdout=verdict + "\n", stderr="")

    monkeypatch.setattr(sp, "run", fake_run)


class _Ready:
    model = "ready"

    def available(self):
        return True

    def list_models(self):
        from nexus.model.adapter import ModelInfo
        return [ModelInfo(name="ready")]

    def supports_tools(self, name=None):
        return True

    def unload(self, name=None):
        return True

    def chat(self, messages, tools=None, temperature=None, max_tokens=None):
        from nexus.model.adapter import ChatReply
        return ChatReply(content="ready")


def _no_isolation(monkeypatch):
    monkeypatch.setattr(net_guard, "_SHELL_PREFIX", [])
    monkeypatch.setattr(net_guard, "_SHELL_PREFIX_CHECKED", True)
    monkeypatch.setattr(net_guard, "uninstall_socket_guard", lambda: None)
    monkeypatch.setattr(net_guard, "install_socket_guard", lambda: None)


@pytest.mark.skipif(os.name == "nt", reason="probe fixture uses /bin/sh")
def test_shell_isolation_check_fails_when_the_command_reaches_the_network(
        tmp_path, monkeypatch):
    """Isolation that lets a command out must be reported as a failure.

    Regression for a probe that only looked for missing HTML: a probe that
    could not run at all was indistinguishable from a blocked one.
    """
    _no_isolation(monkeypatch)
    _probe_reply(monkeypatch, "REACHED")

    report = _acceptance_with(tmp_path, monkeypatch, _Ready())
    check = _check(report, "shell commands cannot escape the network")
    assert check.status == FAIL, check.detail
    assert "reached the internet" in check.detail


@pytest.mark.skipif(os.name == "nt", reason="probe fixture uses /bin/sh")
def test_shell_isolation_check_passes_when_the_command_is_held_in(
        tmp_path, monkeypatch):
    """The passing direction must be earned by evidence, not by silence."""
    _no_isolation(monkeypatch)
    _probe_reply(monkeypatch, "NOTREACHED")

    report = _acceptance_with(tmp_path, monkeypatch, _Ready())
    check = _check(report, "shell commands cannot escape the network")
    assert check.status == PASS, check.detail


@pytest.mark.skipif(os.name == "nt", reason="probe fixture uses /bin/sh")
def test_shell_isolation_check_fails_when_the_probe_cannot_run(
        tmp_path, monkeypatch):
    """A probe that produced no verdict proves nothing, so it must not pass."""
    _no_isolation(monkeypatch)
    _probe_reply(monkeypatch, "")

    report = _acceptance_with(tmp_path, monkeypatch, _Ready())
    check = _check(report, "shell commands cannot escape the network")
    assert check.status == FAIL, check.detail
    assert "did not run" in check.detail
