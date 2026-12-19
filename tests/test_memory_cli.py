"""Memory must be readable and removable by the user, not just writable.

Memory is captured automatically after tasks, so a store that can only be
appended to leaves the user unable to see or delete what the agent wrote
about their machine.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from nexus.memory.store import Store


def _run(home: Path, *argv: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    env["NEXUS_HOME"] = str(home)
    return subprocess.run([sys.executable, "-m", "nexus", *argv],
                          capture_output=True, text=True, env=env, timeout=180)


def test_remembered_items_can_be_listed(tmp_path):
    home = tmp_path / "home"
    assert _run(home, "remember", "reports live in the work folder").returncode == 0

    out = _run(home, "memories")
    assert out.returncode == 0
    assert "reports live in the work folder" in out.stdout


def test_the_listing_reports_an_empty_store_honestly(tmp_path):
    out = _run(tmp_path / "home", "memories")
    assert out.returncode == 0
    assert "nothing is remembered yet" in out.stdout


def test_the_limit_is_respected(tmp_path):
    home = tmp_path / "home"
    for i in range(3):
        _run(home, "remember", f"fact number {i}")

    out = _run(home, "memories", "--limit", "2")
    listed = [line for line in out.stdout.splitlines() if "fact number" in line]
    assert len(listed) == 2


def test_forget_removes_the_memory_from_the_store(tmp_path):
    home = tmp_path / "home"
    _run(home, "remember", "the user's private note")

    store = Store(home / "data" / "nexus.db")
    memory_id = store.recent_memory(1)[0]["id"]
    store.close()

    assert _run(home, "forget", memory_id).returncode == 0

    reopened = Store(home / "data" / "nexus.db")
    try:
        assert reopened.recent_memory(20) == []
    finally:
        reopened.close()


def test_forgetting_an_unknown_id_fails_loudly(tmp_path):
    out = _run(tmp_path / "home", "forget", "does-not-exist")
    assert out.returncode == 2
    assert "no memory with id" in out.stderr
    assert "nexus memories" in out.stderr
