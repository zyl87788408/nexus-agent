"""Checks on the current Windows release artifacts and installer scripts."""

from __future__ import annotations

import hashlib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "release"
PACKAGING = ROOT / "packaging" / "windows"


def test_release_checksums_match_the_files_on_disk():
    sums = RELEASE / "SHA256SUMS"
    lines = [line.split() for line in sums.read_text(encoding="utf-8").splitlines()
             if line.strip()]
    assert lines
    for digest, name in lines:
        target = RELEASE / name
        assert target.is_file(), f"missing release file {name}"
        assert hashlib.sha256(target.read_bytes()).hexdigest() == digest


def test_windows_batch_files_use_crlf():
    for name in (
        "Start-NEXUS.cmd", "Start-NEXUS-Web.cmd", "Diagnose-NEXUS.cmd",
    ):
        data = (PACKAGING / name).read_bytes()
        assert data.count(b"\r\n") > 0
        assert data.count(b"\n") == data.count(b"\r\n")


def test_installer_defaults_to_the_native_desktop_app():
    text = (PACKAGING / "installer.nsi").read_text(encoding="utf-8")
    assert 'OutFile "NEXUS-Setup-2.0.6-win64.exe"' in text
    assert "RequestExecutionLevel user" in text
    shortcut_lines = [
        line for line in text.splitlines()
        if "CreateShortcut" in line or "launcher.py" in line
    ]
    assert shortcut_lines
    assert not any("--web" in line for line in shortcut_lines), (
        "the installed default shortcut must open the offline desktop app")


def test_installer_only_zip_contains_the_setup_executable():
    archive = RELEASE / "NEXUS-Installer-2.0.6-win64.zip"
    with zipfile.ZipFile(archive) as z:
        names = z.namelist()
    assert "NEXUS-Setup-2.0.6-win64.exe" in names
    assert not any("__pycache__" in name for name in names)


def test_portable_zip_contains_runtime_app_launcher_and_ssh_backend():
    archive = RELEASE / "NEXUS-Portable-2.0.6-win64.zip"
    with zipfile.ZipFile(archive) as z:
        names = set(z.namelist())
        router = z.read("app/nexus/runtime/task_router.py")
        console = z.read("app/nexus/ui/web_assets/index.html")
        desktop = z.read("app/nexus/ui/desktop.py")
        console_js = z.read("app/nexus/ui/web_assets/app.js")
    required = {
        "Start-NEXUS.cmd",
        "launcher.py",
        "runtime/python/python.exe",
        "app/nexus/__init__.py",
        "app/nexus/ui/desktop.py",
        "runtime/python/Lib/site-packages/paramiko/__init__.py",
    }
    missing = required - names
    assert not missing, f"portable package is missing: {sorted(missing)}"
    assert b"MODE_SSH_STATUS" in router
    assert b"ssh-secret-toggle" in console
    assert b"step_trace_detail" in desktop
    assert b"stepTraceDetail" in console_js
    assert b".slice(0, 240)" not in console_js
