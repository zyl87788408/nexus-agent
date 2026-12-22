"""Memory, task records and crash recovery."""

from __future__ import annotations

import time

import pytest

from nexus.memory import store as store_module
from nexus.memory.store import Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "nexus.db")
    yield s
    s.close()


# ------------------------------------------------------------- memories
def test_add_and_search_memory(store):
    store.add_memory("the user prefers dark mode", tags=["prefs"])
    store.add_memory("project deadline is friday", tags=["work"])
    hits = store.search_memory("dark")
    assert hits and "dark mode" in hits[0]["content"]


def test_search_is_case_insensitive(store):
    store.add_memory("Deployment uses Pandoc")
    assert store.search_memory("pandoc")


def test_search_returns_empty_for_no_match(store):
    store.add_memory("alpha")
    assert store.search_memory("zzzznotfound") == []


def test_search_with_punctuation_does_not_crash(store):
    store.add_memory("C++ and Python: which?")
    assert store.search_memory("C++ ?") is not None


def test_search_finds_chinese_substring(store):
    # FTS5 tokenizes CJK per character, so a term that does not start the
    # stored text used to return nothing at all.
    store.add_memory("用户偏好中文")
    assert store.search_memory("偏好")
    assert store.search_memory("中文")


def test_search_chinese_still_respects_no_match(store):
    store.add_memory("用户偏好中文")
    assert store.search_memory("完全不存在的词") == []


def test_empty_memory_is_rejected(store):
    with pytest.raises(ValueError):
        store.add_memory("   ")


def test_memories_survive_reopen(tmp_path):
    path = tmp_path / "nexus.db"
    s1 = Store(path)
    s1.add_memory("durable fact")
    s1.close()
    s2 = Store(path)
    assert any("durable fact" in m["content"] for m in s2.recent_memory())
    s2.close()


def test_forget_removes_memory(store):
    mid = store.add_memory("temporary")
    assert store.forget(mid)
    assert not any(m["id"] == mid for m in store.recent_memory(50))


# ---------------------------------------------------------------- tasks
def test_task_roundtrip(store):
    store.save_task("t1", goal="do it", status="completed",
                    summary="done", steps=[{"index": 1}])
    record = store.get_task("t1")
    assert record["goal"] == "do it"
    assert record["status"] == "completed"
    assert record["steps"] == [{"index": 1}]


def test_task_update_overwrites(store):
    store.save_task("t1", goal="g", status="running")
    store.save_task("t1", goal="g", status="completed", summary="ok")
    assert store.get_task("t1")["status"] == "completed"


def test_unfinished_tasks_lists_only_running_or_interrupted(store):
    store.save_task("a", goal="g", status="running")
    store.save_task("b", goal="g", status="completed")
    store.save_task("c", goal="g", status="interrupted")
    ids = {t["id"] for t in store.unfinished_tasks()}
    assert ids == {"a", "c"}


def test_list_tasks_returns_newest_first(store):
    store.save_task("old", goal="g1", status="completed")
    time.sleep(0.01)
    store.save_task("new", goal="g2", status="completed")
    assert store.list_tasks()[0]["id"] == "new"


# ----------------------------------------------------------- checkpoints
def test_checkpoint_roundtrip(store):
    store.save_checkpoint("t1", {"done": 3, "plan": ["a", "b"]})
    assert store.load_checkpoint("t1") == {"done": 3, "plan": ["a", "b"]}


def test_checkpoint_clears(store):
    store.save_checkpoint("t1", {"x": 1})
    store.clear_checkpoint("t1")
    assert store.load_checkpoint("t1") is None


def test_missing_checkpoint_returns_none(store):
    assert store.load_checkpoint("ghost") is None


def test_corrupt_checkpoint_returns_none_rather_than_raising(store):
    store.save_checkpoint("t1", {"x": 1})
    store._conn.execute("UPDATE checkpoints SET state = ? WHERE task_id = ?",
                        ("{not json", "t1"))
    store._conn.commit()
    assert store.load_checkpoint("t1") is None


def test_database_survives_reopen_after_writes(tmp_path):
    path = tmp_path / "nexus.db"
    s1 = Store(path)
    s1.save_checkpoint("t", {"progress": 5})
    s1.save_task("t", goal="g", status="running")
    s1.close()

    s2 = Store(path)
    assert s2.load_checkpoint("t") == {"progress": 5}
    assert s2.unfinished_tasks()[0]["id"] == "t"
    s2.close()


def test_store_falls_back_when_wal_is_unavailable(tmp_path, monkeypatch):
    """Network/removable filesystems may reject WAL with an I/O error."""
    real_connect = store_module.sqlite3.connect

    class RejectWal:
        def __init__(self, inner):
            object.__setattr__(self, "_inner", inner)
            object.__setattr__(self, "_failed", False)

        def execute(self, sql, *args, **kwargs):
            if ("JOURNAL_MODE=WAL" in sql.upper()
                    and not self._failed):
                self._failed = True
                raise store_module.sqlite3.OperationalError("disk I/O error")
            return self._inner.execute(sql, *args, **kwargs)

        def __getattr__(self, name):
            return getattr(self._inner, name)

        def __setattr__(self, name, value):
            if name.startswith("_"):
                object.__setattr__(self, name, value)
            else:
                setattr(self._inner, name, value)

    monkeypatch.setattr(
        store_module.sqlite3, "connect",
        lambda *args, **kwargs: RejectWal(real_connect(*args, **kwargs)),
    )
    saved = Store(tmp_path / "rollback.db")
    try:
        saved.add_memory("still persisted")
        assert saved.journal_mode == "delete"
        assert saved.search_memory("persisted")
    finally:
        saved.close()
