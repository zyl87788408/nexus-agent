"""First-run setup and self-checks.

The installer is the only component allowed to use the network, and only while
the user explicitly asks for a model download. Everything else must work after
the machine is disconnected.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from nexus.core import net_guard
from nexus.core.paths import paths

MIN_PYTHON = (3, 10)


class SetupError(RuntimeError):
    """A prerequisite is missing and setup cannot continue."""


@dataclass
class CheckResult:
    name: str
    ok: bool
    detail: str = ""
    fatal: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {"name": self.name, "ok": self.ok, "detail": self.detail,
                "fatal": self.fatal}


@dataclass
class SetupReport:
    checks: list[CheckResult] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(c.ok or not c.fatal for c in self.checks)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "notes": self.notes,
                "checks": [c.to_dict() for c in self.checks]}

    def as_text(self) -> str:
        lines = []
        for check in self.checks:
            mark = "ok  " if check.ok else ("FAIL" if check.fatal else "warn")
            lines.append(f"[{mark}] {check.name}"
                         + (f" - {check.detail}" if check.detail else ""))
        lines.extend(f"       note: {n}" for n in self.notes)
        return "\n".join(lines)


def check_python() -> CheckResult:
    version = sys.version_info
    ok = version >= MIN_PYTHON
    return CheckResult(
        "python version",
        ok,
        f"{version.major}.{version.minor}.{version.micro}"
        + ("" if ok else f" - need {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+"),
    )


def check_tkinter() -> CheckResult:
    try:
        import tkinter  # noqa: F401
        return CheckResult("desktop interface (tkinter)", True)
    except ImportError:
        return CheckResult(
            "desktop interface (tkinter)",
            False,
            "not installed - the terminal interface still works "
            "(apt install python3-tk)",
            fatal=False,
        )


def check_disk(min_mb: int = 512) -> CheckResult:
    try:
        free = shutil.disk_usage(paths().base).free // (1024 * 1024)
    except OSError as exc:
        return CheckResult("free disk space", False, str(exc), fatal=False)
    return CheckResult("free disk space", free >= min_mb, f"{free} MB free")


def check_writable() -> CheckResult:
    try:
        paths().data.mkdir(parents=True, exist_ok=True)
        probe = paths().data / ".probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink()
        return CheckResult("data directory writable", True, str(paths().base))
    except OSError as exc:
        return CheckResult("data directory writable", False, str(exc))


def check_engine(host: str = "http://127.0.0.1:11434") -> CheckResult:
    from nexus.model.ollama import OllamaAdapter

    try:
        adapter = OllamaAdapter(host=host)
    except ValueError as exc:
        return CheckResult("local model engine", False, str(exc))
    if adapter.available():
        try:
            models = adapter.list_models()
        except Exception as exc:
            return CheckResult("local model engine", False, str(exc), fatal=False)
        if models:
            return CheckResult("local model engine", True,
                               f"running with {len(models)} model(s)")
        return CheckResult("local model engine", False,
                           "running but no model installed - "
                           "run: ollama pull qwen2.5:0.5b", fatal=False)
    return CheckResult(
        "local model engine", False,
        "not reachable - install Ollama from https://ollama.com and run "
        "'ollama serve'",
    )


def check_offline_guard() -> CheckResult:
    try:
        net_guard.request("https://example.com", timeout=1)
    except net_guard.NetworkBlocked:
        return CheckResult("offline enforcement", True, "outbound traffic blocked")
    except net_guard.NetworkFailure:
        return CheckResult("offline enforcement", True, "blocked before transport")
    return CheckResult("offline enforcement", False,
                       "a remote request was allowed while offline")


def run_checks(host: str = "http://127.0.0.1:11434") -> SetupReport:
    """Everything the app needs before it can do useful work."""
    report = SetupReport(checks=[
        check_python(),
        check_writable(),
        check_disk(),
        check_tkinter(),
        check_offline_guard(),
        check_engine(host),
    ])
    if platform.system() not in ("Linux", "Windows", "Darwin"):
        report.notes.append(f"untested platform: {platform.system()}")
    return report


def ollama_install_hint() -> str:
    system = platform.system()
    if system == "Windows":
        return "Download the installer from https://ollama.com/download/windows"
    if system == "Darwin":
        return "Download the app from https://ollama.com/download/mac"
    return "curl -fsSL https://ollama.com/install.sh | sh"


def download_model(name: str,
                   progress: Callable[[str, int, int], None] | None = None
                   ) -> CheckResult:
    """Fetch a model. Requires online mode and a running engine."""
    if net_guard.policy().offline:
        return CheckResult(
            "model download", False,
            "refused: NEXUS is in offline mode; switch to online first",
            fatal=False,
        )
    from nexus.model.manager import ModelManager
    from nexus.model.ollama import OllamaAdapter

    try:
        manager = ModelManager(OllamaAdapter())
        manager.pull(name, progress=progress)
    except Exception as exc:
        return CheckResult("model download", False, f"{name}: {exc}")
    return CheckResult("model download", True, name)


ENGINE_LOCATIONS = (
    "/usr/local/bin/ollama",
    "/usr/bin/ollama",
    "/opt/ollama/bin/ollama",
    "/opt/ollama-install/bin/ollama",
    "~/.local/bin/ollama",
    "/Applications/Ollama.app/Contents/Resources/ollama",
    "~/Applications/Ollama.app/Contents/Resources/ollama",
)

# A portable bundle ships the engine next to the program. Windows has no
# executable bit, so os.access(X_OK) is not a reliable test there; presence of
# the file is what matters.
ENGINE_RELATIVE = (
    Path("runtime") / "ollama" / "ollama.exe",
    Path("runtime") / "ollama" / "ollama",
    Path("ollama") / "ollama.exe",
    Path("ollama") / "ollama",
)

WINDOWS_ENGINE_LOCATIONS = (
    r"%LOCALAPPDATA%\Programs\Ollama\ollama.exe",
    r"%ProgramFiles%\Ollama\ollama.exe",
    r"%ProgramFiles(x86)%\Ollama\ollama.exe",
)


def _runnable(path: Path) -> bool:
    if not path.is_file():
        return False
    if os.name == "nt":
        return True
    return os.access(path, os.X_OK)


def find_engine() -> str | None:
    """Locate the engine on PATH, in the portable bundle, then in the usual
    install directories.

    A desktop launcher and a shell rarely share the same PATH, so relying on
    PATH alone leaves a perfectly good install unreachable.
    """
    found = shutil.which("ollama")
    if found:
        return found

    from nexus.core.paths import paths as _paths

    roots = [Path(_paths().root), Path(_paths().base)]
    for root in roots:
        for rel in ENGINE_RELATIVE:
            candidate = root / rel
            if _runnable(candidate):
                return str(candidate)

    for candidate in ENGINE_LOCATIONS:
        path = Path(candidate).expanduser()
        if _runnable(path):
            return str(path)

    if os.name == "nt":
        for template in WINDOWS_ENGINE_LOCATIONS:
            expanded = os.path.expandvars(template)
            path = Path(expanded)
            if _runnable(path):
                return str(path)
    return None


def launch_engine() -> CheckResult:
    """Try to start a locally installed Ollama in the background."""
    binary = find_engine()
    if not binary:
        return CheckResult(
            "start engine", False,
            "no ollama executable found on PATH or in the usual install "
            "directories")
    # Apple Silicon installs Ollama as an app bundle and expects it to run as
    # a logged-in user. Launching the inner binary directly still serves the
    # API, but `open -a Ollama` is the supported route and also brings up the
    # menu-bar item the customer will look for.
    argv = [binary, "serve"]
    if sys.platform == "darwin" and "/Ollama.app/" in binary:
        argv = ["open", "-a", "Ollama"]
    try:
        subprocess.Popen(argv, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError as exc:
        return CheckResult("start engine", False, str(exc))
    return CheckResult("start engine", True, "launched in the background")
