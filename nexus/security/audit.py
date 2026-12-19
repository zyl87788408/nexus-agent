"""Append-only audit trail of everything the agent tried to do.

Written as JSON lines so it can be tailed while the app runs and read back line
by line even if the process was killed mid-write.

Two rules make the trail trustworthy rather than decorative:

* a failure to append must never take down the action it was recording, but it
  must never be silent either - the first failure is reported and the error is
  kept so ``nexus audit`` and ``nexus doctor`` can tell the user the record is
  incomplete;
* entries carry the task that produced them, so a denial can be traced back to
  the goal that asked for it instead of an anonymous timestamp.
"""

from __future__ import annotations

import json
import os
import sys
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Iterator

_current_task: ContextVar[str] = ContextVar("nexus_audit_task", default="")


def current_task() -> str:
    return _current_task.get()


@contextmanager
def audit_task(task_id: str) -> Iterator[None]:
    """Attribute every entry written inside this block to ``task_id``."""
    token = _current_task.set(task_id)
    try:
        yield
    finally:
        _current_task.reset(token)


class AuditLog:
    def __init__(self, path: Path | str) -> None:
        # The directory is created on the first write, so a session that never
        # touches a tool leaves no empty logs/ folder behind.
        self.path = Path(path)
        self.errors: list[str] = []
        self._reported = False

    def record(self, event: str, **fields: Any) -> dict[str, Any]:
        entry = {"ts": round(time.time(), 3), "event": event, **fields}
        task = _current_task.get()
        if task:
            entry.setdefault("task", task)
        line = json.dumps(entry, ensure_ascii=False, default=str)
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # One write per line keeps entries intact for a reader tailing it.
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
                fh.flush()
                os.fsync(fh.fileno())
        except OSError as exc:
            self._note_failure(f"{type(exc).__name__}: {exc}")
        return entry

    def _note_failure(self, message: str) -> None:
        """Keep going, but never pretend the entry was written."""
        self.errors.append(message)
        if not self._reported:
            self._reported = True
            print(f"warning: cannot write the audit log at {self.path}: "
                  f"{message}. Actions continue, but the record is incomplete.",
                  file=sys.stderr)

    @property
    def healthy(self) -> bool:
        return not self.errors

    def check(self) -> list[str]:
        """Report whether the next entry could actually be written.

        Opening an existing log for append is the real test: it fails exactly
        the ways a write would. When the file does not exist yet the nearest
        existing parent is probed instead, so a check never creates anything.
        """
        if self.path.exists():
            try:
                with open(self.path, "a", encoding="utf-8"):
                    pass
            except OSError as exc:
                return [f"cannot open {self.path} for append: {exc}"]
            return []

        parent = self.path.parent
        while not parent.exists() and parent != parent.parent:
            parent = parent.parent
        if not os.access(parent, os.W_OK):
            return [f"cannot write inside {parent}"]
        return []

    def tail(self, limit: int = 50) -> list[dict[str, Any]]:
        if not self.path.is_file():
            return []
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                lines = fh.readlines()[-limit:]
        except OSError:
            return []
        entries = []
        for line in lines:
            line = line.strip()
            if not line:
                continue
            try:
                entries.append(json.loads(line))
            except json.JSONDecodeError:
                # A partially written final line is possible after a crash.
                continue
        return entries

    def count(self) -> int:
        if not self.path.is_file():
            return 0
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                return sum(1 for line in fh if line.strip())
        except OSError:
            return 0
