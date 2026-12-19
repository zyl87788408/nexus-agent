"""The audit trail is only worth writing if a user can read it.

AuditLog.tail() and count() existed and were called by nothing, so the
record of what the agent did was write-only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from nexus.security.audit import AuditLog


def _run(home: Path, *argv: str) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    env["NEXUS_HOME"] = str(home)
    return subprocess.run([sys.executable, "-m", "nexus", *argv],
                          capture_output=True, text=True, env=env, timeout=180)


def test_an_empty_audit_log_says_so_and_exits_cleanly(tmp_path):
    out = _run(tmp_path / "home", "audit")
    assert out.returncode == 0
    assert "nothing has been audited yet" in out.stderr


def test_a_denied_action_is_visible_to_the_user(tmp_path):
    home = tmp_path / "home"
    log = AuditLog(home / "logs" / "audit.jsonl")
    log.record("tool_denied", tool="write_file",
               reason="tool 'write_file' requires the 'write' permission",
               code=1)

    out = _run(home, "audit")
    assert out.returncode == 0
    assert "tool_denied" in out.stdout
    assert "write_file" in out.stdout
    assert "requires the 'write' permission" in out.stdout


def test_limit_caps_what_is_printed_and_reports_the_total(tmp_path):
    home = tmp_path / "home"
    log = AuditLog(home / "logs" / "audit.jsonl")
    for i in range(5):
        log.record("tool_ok", tool=f"tool{i}", args={"n": i})

    out = _run(home, "audit", "--limit", "2")
    assert out.returncode == 0
    lines = [l for l in out.stdout.splitlines() if "tool_ok" in l]
    assert len(lines) == 2
    assert "tool3" in out.stdout and "tool4" in out.stdout
    assert "tool0" not in out.stdout
    assert "showing the last 2 of 5 entries" in out.stderr


def test_a_corrupt_final_line_does_not_break_the_view(tmp_path):
    """A crash mid-write must not make the whole log unreadable."""
    home = tmp_path / "home"
    path = home / "logs" / "audit.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"ts": 1, "event": "tool_ok", "tool": "list_dir"})
                    + "\n" + '{"ts": 2, "event": "tool_o')

    out = _run(home, "audit")
    assert out.returncode == 0
    assert "list_dir" in out.stdout


def test_doctor_reports_a_log_that_is_no_longer_writable(tmp_path):
    """Writes fail silently by design, so doctor has to say so."""
    home = tmp_path / "home"
    log = AuditLog(home / "logs" / "audit.jsonl")
    log.record("tool_ok", tool="list_dir")

    # Replace the log with a directory: appending now fails exactly as a real
    # full or unlinked disk would.
    log.path.unlink()
    log.path.mkdir()

    out = _run(home, "doctor")
    assert "audit log" in out.stdout
    assert "NOT WRITABLE" in out.stdout
