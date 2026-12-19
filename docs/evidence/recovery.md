# Task Persistence and Recovery Evidence

Tasks are stored in SQLite with status, goal, steps, summary, error and
checkpoints. The runner writes step history as execution progresses.

## Relevant code

- `nexus/runtime/task_runner.py`
- `nexus/memory/store.py`
- the active task ledger is `Store.save_task` / `Store.load_checkpoint`.

## Tests

```bash
python -m pytest \
  tests/test_recovery.py \
  tests/test_task_runner.py \
  tests/test_store.py -q
```

`tests/test_recovery.py` uses a real child process and a real temporary
workspace to verify interrupted task marking and resume. The test suite also
checks cancellation and closing a window mid-task without losing final task
status.

The 2.0 runner publishes a handle only after its worker thread is started,
closing a startup/close race where `join()` could be called on an unstarted
thread.
