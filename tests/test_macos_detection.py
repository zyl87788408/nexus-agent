"""macOS hardware probes: the parts a Linux CI can pin without a Mac.

Two real defects are covered here:
  * available memory was hard-coded to 0, so the report said "available 0 MB"
    while still recommending a 7 GB model as comfortable;
  * `vm_stat` parsing has to tolerate the header line and the trailing dot in
    every page count, or it silently returns 0.
"""

from __future__ import annotations

import os
import platform
import subprocess

import pytest

from nexus.hardware import detect

VM_STAT = """Mach Virtual Memory Statistics: (page size of 16384 bytes)
Pages free:                               120340.
Pages active:                             400120.
Pages inactive:                           250881.
Pages speculative:                          5123.
Pages throttled:                               0.
Pages wired down:                         180222.
Pages purgeable:                           30100.
"""


def test_available_memory_counts_free_inactive_purgeable(monkeypatch):
    def fake_check_output(argv, **kw):
        assert argv[0] == "vm_stat"
        return VM_STAT

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    mb = detect._macos_available_mb()
    pages = 120340 + 250881 + 30100
    assert mb == pages * 16384 // (1024 * 1024)
    assert mb > 0


def test_page_size_defaults_to_4096_when_header_missing(monkeypatch):
    monkeypatch.setattr(subprocess, "check_output",
                        lambda *a, **k: "Pages free: 256.\n")
    assert detect._macos_available_mb() == 256 * 4096 // (1024 * 1024)


def test_vm_stat_failure_does_not_raise(monkeypatch):
    def boom(*a, **k):
        raise subprocess.SubprocessError("no vm_stat")

    monkeypatch.setattr(subprocess, "check_output", boom)
    assert detect._macos_available_mb() == 0


@pytest.mark.skipif(os.name == "nt", reason="Windows takes the Windows RAM branch")
def test_darwin_total_is_reported_with_a_real_available_figure(monkeypatch):
    """The old code returned (total, 0) on macOS. A non-zero available value
    is what keeps the budget, the verdict column and the printed memory line
    from contradicting each other."""
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(detect, "_macos_available_mb", lambda: 5200)

    def fake_check_output(argv, **kw):
        if argv[:2] == ["sysctl", "-n"] and argv[2] == "hw.memsize":
            return str(8192 * 1024 * 1024)
        raise AssertionError(f"unexpected probe {argv}")

    monkeypatch.setattr(subprocess, "check_output", fake_check_output)
    total, available = detect._ram_mb()
    assert total == 8192
    assert available == 5200


def test_zero_available_line_states_it_is_unknown():
    """When the figure really is unavailable, the page must not print
    'available 0 MB' next to a comfortable verdict."""
    from nexus.hardware.detect import HardwareReport
    from nexus.packaging.envreport import _memory_line

    line = _memory_line(HardwareReport(ram_total_mb=8192, ram_available_mb=0))
    assert "0 MB" not in line
    assert "无法读取" in line
    assert "8192" in line


def test_darwin_engine_bundle_is_launched_through_open(monkeypatch):
    """The app bundle's inner binary works, but `open -a Ollama` is what
    starts the menu-bar app the customer looks for afterwards."""
    import sys
    from nexus.packaging import installer

    recorded = {}

    def fake_popen(argv, **kw):
        recorded["argv"] = argv

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(installer, "find_engine",
                        lambda: "/Applications/Ollama.app/Contents/Resources/ollama")
    monkeypatch.setattr(installer.subprocess, "Popen", fake_popen)

    result = installer.launch_engine()
    assert result.ok
    assert recorded["argv"] == ["open", "-a", "Ollama"]


def test_non_bundle_engine_still_runs_serve(monkeypatch):
    import sys
    from nexus.packaging import installer

    recorded = {}

    def fake_popen(argv, **kw):
        recorded["argv"] = argv

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(installer, "find_engine", lambda: "/opt/homebrew/bin/ollama")
    monkeypatch.setattr(installer.subprocess, "Popen", fake_popen)

    assert installer.launch_engine().ok
    assert recorded["argv"] == ["/opt/homebrew/bin/ollama", "serve"]
