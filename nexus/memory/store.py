"""Local persistence: memories, task records and crash-safe checkpoints.

One SQLite file holds everything so a user can back up NEXUS by copying a single
folder. WAL mode means an interrupted write cannot corrupt the database, which
matters because the whole point of checkpoints is surviving a hard kill.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS memories (
    id        TEXT PRIMARY KEY,
    kind      TEXT NOT NULL,
    content   TEXT NOT NULL,
    tags      TEXT NOT NULL DEFAULT '',
    created   REAL NOT NULL,
    updated   REAL NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
    content, tags, content='memories', content_rowid='rowid'
);

CREATE TRIGGER IF NOT EXISTS memories_ai AFTER INSERT ON memories BEGIN
    INSERT INTO memories_fts(rowid, content, tags)
    VALUES (new.rowid, new.content, new.tags);
END;

CREATE TRIGGER IF NOT EXISTS memories_ad AFTER DELETE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, content, tags)
    VALUES ('delete', old.rowid, old.content, old.tags);
END;

CREATE TRIGGER IF NOT EXISTS memories_au AFTER UPDATE ON memories BEGIN
    INSERT INTO memories_fts(memories_fts, rowid, content, tags)
    VALUES ('delete', old.rowid, old.content, old.tags);
    INSERT INTO memories_fts(rowid, content, tags)
    VALUES (new.rowid, new.content, new.tags);
END;

CREATE TABLE IF NOT EXISTS tasks (
    id         TEXT PRIMARY KEY,
    goal       TEXT NOT NULL,
    status     TEXT NOT NULL,
    summary    TEXT NOT NULL DEFAULT '',
    steps      TEXT NOT NULL DEFAULT '[]',
    error      TEXT NOT NULL DEFAULT '',
    created    REAL NOT NULL,
    updated    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS checkpoints (
    task_id    TEXT PRIMARY KEY,
    state      TEXT NOT NULL,
    updated    REAL NOT NULL
);
"""


class Store:
    def __init__(self, db_path: Path | str) -> None:
        self.path = Path(db_path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(str(self.path), timeout=10,
                                     check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        # WAL gives crash-safe checkpoints, but some network, removable and
        # constrained filesystems reject it with "disk I/O error". Falling
        # back to the standard rollback journal keeps NEXUS usable instead of
        # aborting before the window can even open.
        self.journal_mode = "delete"
        try:
            row = self._conn.execute("PRAGMA journal_mode=WAL").fetchone()
            self.journal_mode = str(row[0] if row else "").lower() or "wal"
        except sqlite3.OperationalError:
            try:
                self._conn.execute("PRAGMA journal_mode=DELETE").fetchone()
            except sqlite3.OperationalError as exc:
                self._conn.close()
                raise sqlite3.OperationalError(
                    f"cannot initialise NEXUS database at {self.path}: {exc}"
                ) from exc
        self._conn.execute("PRAGMA synchronous=FULL")
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    def close(self) -> None:
        self._conn.close()

    # ------------------------------------------------------------- memories
    def add_memory(self, content: str, *, kind: str = "note",
                   tags: list[str] | None = None) -> str:
        if not content.strip():
            raise ValueError("memory content must not be empty")
        memory_id = uuid.uuid4().hex[:16]
        now = time.time()
        self._conn.execute(
            "INSERT INTO memories (id, kind, content, tags, created, updated)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (memory_id, kind, content,
             ",".join(tags or []), now, now),
        )
        self._conn.commit()
        return memory_id

    def search_memory(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        """Full-text search, degrading to LIKE when FTS cannot parse the query."""
        if not query.strip():
            return []
        # CJK needs substring semantics: the FTS tokenizer would report no
        # match for any term that does not start the stored text.
        if _has_cjk(query):
            return self._search_like(query, limit)
        try:
            rows = self._conn.execute(
                "SELECT m.* FROM memories_fts f JOIN memories m ON m.rowid = f.rowid"
                " WHERE memories_fts MATCH ? ORDER BY rank LIMIT ?",
                (_fts_query(query), limit),
            ).fetchall()
        except sqlite3.OperationalError:
            rows = self._search_like(query, limit)
        return [dict(r) for r in rows]

    def _search_like(self, query: str, limit: int) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM memories WHERE content LIKE ? OR tags LIKE ?"
            " ORDER BY updated DESC LIMIT ?",
            (f"%{query}%", f"%{query}%", limit),
        ).fetchall()
        return [dict(r) for r in rows]

    def recent_memory(self, limit: int = 5) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT * FROM memories ORDER BY updated DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def forget(self, memory_id: str) -> bool:
        cur = self._conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        self._conn.commit()
        return cur.rowcount > 0

    # ---------------------------------------------------------------- tasks
    def save_task(self, task_id: str, *, goal: str, status: str,
                  summary: str = "", steps: list[dict] | None = None,
                  error: str = "") -> None:
        now = time.time()
        self._conn.execute(
            "INSERT INTO tasks (id, goal, status, summary, steps, error, created, updated)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(id) DO UPDATE SET status=excluded.status,"
            " summary=excluded.summary, steps=excluded.steps,"
            " error=excluded.error, updated=excluded.updated",
            (task_id, goal, status, summary,
             json.dumps(steps or [], ensure_ascii=False), error, now, now),
        )
        self._conn.commit()

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        row = self._conn.execute("SELECT * FROM tasks WHERE id = ?",
                                 (task_id,)).fetchone()
        if row is None:
            return None
        record = dict(row)
        record["steps"] = json.loads(record["steps"] or "[]")
        return record

    def list_tasks(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._conn.execute(
            "SELECT id, goal, status, summary, error, created, updated"
            " FROM tasks ORDER BY updated DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]

    def unfinished_tasks(self) -> list[dict[str, Any]]:
        """Tasks left running when the process died - candidates for resume."""
        rows = self._conn.execute(
            "SELECT * FROM tasks WHERE status IN ('running', 'interrupted')"
            " ORDER BY updated DESC"
        ).fetchall()
        out = []
        for row in rows:
            record = dict(row)
            record["steps"] = json.loads(record["steps"] or "[]")
            out.append(record)
        return out

    # ----------------------------------------------------------- checkpoints
    def save_checkpoint(self, task_id: str, state: dict[str, Any]) -> None:
        self._conn.execute(
            "INSERT INTO checkpoints (task_id, state, updated) VALUES (?, ?, ?)"
            " ON CONFLICT(task_id) DO UPDATE SET state=excluded.state,"
            " updated=excluded.updated",
            (task_id, json.dumps(state, ensure_ascii=False, default=str),
             time.time()),
        )
        self._conn.commit()

    def load_checkpoint(self, task_id: str) -> dict[str, Any] | None:
        row = self._conn.execute(
            "SELECT state FROM checkpoints WHERE task_id = ?", (task_id,)
        ).fetchone()
        if row is None:
            return None
        try:
            return json.loads(row["state"])
        except json.JSONDecodeError:
            # A corrupt checkpoint means "start over", never "guess".
            return None

    def clear_checkpoint(self, task_id: str) -> None:
        self._conn.execute("DELETE FROM checkpoints WHERE task_id = ?", (task_id,))
        self._conn.commit()


def _has_cjk(text: str) -> bool:
    """True when ``text`` contains CJK characters.

    FTS5's unicode61 tokenizer splits CJK into single characters, so a prefix
    query such as ``"偏好"*`` can never match a word that starts at the second
    character — ``recall "偏好"`` silently found nothing while the memory
    plainly contained it. Substring matching is what users expect here.
    """
    return any(
        "\u3040" <= ch <= "\u30ff"      # kana
        or "\u3400" <= ch <= "\u4dbf"   # CJK ext A
        or "\u4e00" <= ch <= "\u9fff"   # CJK unified
        or "\uac00" <= ch <= "\ud7af"   # hangul
        for ch in text
    )


def _fts_query(query: str) -> str:
    """Turn a free-text query into a safe FTS5 expression."""
    tokens = [t for t in "".join(
        c if c.isalnum() else " " for c in query).split() if t]
    if not tokens:
        return '""'
    return " OR ".join(f'"{t}"*' for t in tokens)
