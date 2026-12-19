"""Windows-specific behaviour that Linux CI cannot exercise by running it.

Each case pins a place where a POSIX assumption silently misbehaves on
Windows. The Windows branch calls ctypes; here the ctypes surface is stubbed so
the *logic* is tested (which handle is asked for, what is done with the answer),
not the kernel.
"""

from __future__ import annotations

import os
import sys

import pytest

from nexus.runtime import task_runner


class _FakeKernel32:
    """Minimal stand-in for kernel32, recording what it was asked."""

    def __init__(self, handle: int, exit_code: int) -> None:
        self.handle = handle
        self.exit_code = exit_code
        self.opened: list[tuple[int, bool]] = []
        self.closed: list[int] = []

    def OpenProcess(self, access, inherit, pid):  # noqa: N802
        self.opened.append((access, bool(inherit)))
        return self.handle

    def GetExitCodeProcess(self, handle, ref):  # noqa: N802
        # ctypes.byref loses the object, so put the answer where the caller
        # will read it: the same memory the byref pointed at.
        ref._obj.value = self.exit_code
        return 1

    def CloseHandle(self, handle):  # noqa: N802
        self.closed.append(handle)
        return 1


def _install_fake_windll(monkeypatch, kernel32):
    ctypes = pytest.importorskip("ctypes")

    class _Windll:
        def __getattr__(self, name):
            if name == "kernel32":
                return kernel32
            raise AttributeError(name)

    monkeypatch.setattr(ctypes, "windll", _Windll(), raising=False)
    monkeypatch.setattr(os, "name", "nt")


def test_liveness_probe_never_signals_the_process(monkeypatch):
    """os.kill(pid, 0) terminates a process on Windows, so the liveness check
    must go through OpenProcess/GetExitCodeProcess instead."""
    kernel32 = _FakeKernel32(handle=4242, exit_code=259)
    _install_fake_windll(monkeypatch, kernel32)

    def forbidden_kill(*a, **k):
        raise AssertionError("os.kill must not be called on Windows")

    monkeypatch.setattr(os, "kill", forbidden_kill)

    assert task_runner._pid_exists(1234) is True
    assert kernel32.opened == [(0x1000, False)]
    assert kernel32.closed == [4242]


def test_exited_process_is_not_alive(monkeypatch):
    kernel32 = _FakeKernel32(handle=1, exit_code=0)  # 0 != STILL_ACTIVE
    _install_fake_windll(monkeypatch, kernel32)
    assert task_runner._pid_exists(999) is False
    assert kernel32.closed == [1]


def test_missing_process_opens_no_handle(monkeypatch):
    kernel32 = _FakeKernel32(handle=0, exit_code=259)  # OpenProcess failed
    _install_fake_windll(monkeypatch, kernel32)
    assert task_runner._pid_exists(999) is False
    assert kernel32.closed == []


def test_handle_is_closed_even_when_query_fails(monkeypatch):
    class Broken(_FakeKernel32):
        def GetExitCodeProcess(self, handle, ref):  # noqa: N802
            return 0

    kernel32 = Broken(handle=7, exit_code=259)
    _install_fake_windll(monkeypatch, kernel32)
    assert task_runner._pid_exists(1234) is False
    assert kernel32.closed == [7], "a leaked handle would accumulate per call"


@pytest.mark.skipif(os.name == "nt", reason="asserts the POSIX kill(0) branch")
def test_posix_still_uses_kill_zero(monkeypatch):
    calls: list[tuple[int, int]] = []

    def fake_kill(pid, sig):
        calls.append((pid, sig))

    monkeypatch.setattr(os, "kill", fake_kill)
    assert task_runner._pid_exists(1234) is True
    assert calls == [(1234, 0)]


@pytest.mark.skipif(os.name == "nt", reason="asserts the POSIX kill(0) branch")
def test_posix_reports_a_dead_process(monkeypatch):
    def fake_kill(pid, sig):
        raise ProcessLookupError

    monkeypatch.setattr(os, "kill", fake_kill)
    assert task_runner._pid_exists(1234) is False


def test_start_time_is_unknown_but_not_fatal_without_proc(monkeypatch):
    """Windows has no /proc. Returning 0.0 must not make callers think the
    process is gone, or every resume after a restart is misjudged."""
    monkeypatch.setattr(os, "name", "nt")
    ctypes = pytest.importorskip("ctypes")

    class _K:
        def OpenProcess(self, *a):  # noqa: N802
            return 0

        def CloseHandle(self, *a):  # noqa: N802
            return 1

    class _Windll:
        def __getattr__(self, name):
            return _K()

    monkeypatch.setattr(ctypes, "windll", _Windll(), raising=False)
    assert task_runner._process_start_time(4321) == 0.0
