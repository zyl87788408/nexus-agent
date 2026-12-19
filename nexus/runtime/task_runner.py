"""Runs an agent task with durable progress, cancellation and resume.

The runner is deliberately thin: it wraps :class:`AgentLoop` with persistence so
a crash or a closed window leaves a record that can be picked up again. It does
not reimplement any agent logic, which keeps one source of truth for how tasks
execute.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

from nexus.memory.store import Store
from nexus.runtime.agent_loop import AgentLoop, RunResult, STOP_CANCELLED, Step
from nexus.security.audit import audit_task

STATUS_RUNNING = "running"
STATUS_COMPLETED = "completed"
STATUS_FAILED = "failed"
STATUS_INTERRUPTED = "interrupted"
STATUS_CANCELLED = "cancelled"


@dataclass
class TaskHandle:
    """A task being executed on a background thread."""

    task_id: str
    goal: str
    thread: threading.Thread
    cancel_event: threading.Event
    result: RunResult | None = None
    error: str = ""

    def cancel(self) -> None:
        self.cancel_event.set()

    @property
    def running(self) -> bool:
        return self.thread.is_alive()


class TaskRunner:
    def __init__(self, loop_factory: Callable[[], AgentLoop],
                 store: Store) -> None:
        self._loop_factory = loop_factory
        self.store = store
        self._handles: dict[str, TaskHandle] = {}
        self._lock = threading.Lock()

    # ------------------------------------------------------------- lifecycle
    def start(self, goal: str, *, task_id: str | None = None,
              on_step: Callable[[Step], None] | None = None,
              on_done: Callable[[str, RunResult], None] | None = None,
              daemon: bool = True,
              history: list[dict] | None = None,
              plan: object = None,
              plan_factory: Callable[[], object] | None = None) -> TaskHandle:
        if not goal.strip():
            raise ValueError("a task needs a goal")

        task_id = task_id or uuid.uuid4().hex[:12]
        cancel_event = threading.Event()
        # A resume must not wipe the history it is about to continue from,
        # so existing steps are kept rather than overwritten with none.
        previous = self.store.get_task(task_id) if task_id else None
        kept_steps = (previous or {}).get("steps") or []
        self.store.save_task(task_id, goal=goal, status=STATUS_RUNNING,
                             steps=kept_steps)

        ready = threading.Event()

        def target() -> None:
            # The handle is published only after the OS thread exists. This
            # prevents close()/wait() from joining a thread before start().
            ready.wait()
            handle = self._handles.get(task_id)
            try:
                # A plan is built here rather than by the caller so that it
                # runs inside the cancellable task: a model call made before
                # start() returns could not be stopped.
                task_plan = plan
                if task_plan is None and plan_factory is not None:
                    if cancel_event.is_set():
                        task_plan = None
                    else:
                        try:
                            task_plan = plan_factory()
                        except Exception:
                            task_plan = None
                if cancel_event.is_set():
                    result = RunResult(STOP_CANCELLED,
                                       model=getattr(self._loop_factory().adapter,
                                                     "model", ""))
                    if handle is not None:
                        handle.result = result
                    self.store.save_task(task_id, goal=goal,
                                         status=STATUS_CANCELLED)
                    self.store.clear_checkpoint(task_id)
                    return
                loop = self._loop_factory()
                # On a resume the model must also see the steps taken before
                # the interruption, so new ones continue the same numbering.
                if history:
                    loop.seed_steps(_steps_from_dicts(
                        (self.store.get_task(task_id) or {}).get("steps") or []))
                with audit_task(task_id):
                    result = loop.run(
                        goal,
                        cancel=cancel_event.is_set,
                        on_step=lambda step: self._record_step(
                            task_id, step, on_step),
                        history=history,
                        plan=task_plan,
                    )
                if handle is not None:
                    handle.result = result
                status = (STATUS_COMPLETED if result.status != STOP_CANCELLED
                          else STATUS_CANCELLED)
                if result.status not in ("finished", STOP_CANCELLED):
                    status = STATUS_FAILED if result.error else STATUS_INTERRUPTED
                self.store.save_task(
                    task_id, goal=goal, status=status,
                    summary=result.summary, error=result.error,
                    steps=[s.to_dict() for s in result.steps],
                )
                self.store.clear_checkpoint(task_id)
                if on_done:
                    on_done(task_id, result)
            except Exception as exc:  # a crash must still be recorded
                if handle is not None:
                    handle.error = f"{type(exc).__name__}: {exc}"
                self.store.save_task(task_id, goal=goal, status=STATUS_FAILED,
                                     error=handle.error if handle else str(exc))
            finally:
                with self._lock:
                    self._handles.pop(task_id, None)

        thread = threading.Thread(target=target, name=f"nexus-task-{task_id}",
                                  daemon=daemon)
        handle = TaskHandle(task_id=task_id, goal=goal, thread=thread,
                            cancel_event=cancel_event)
        self.store.save_checkpoint(task_id, {
            "goal": goal,
            "started": time.time(),
            "status": STATUS_RUNNING,
            "owner_pid": os.getpid(),
            "owner_started": _process_start_time(os.getpid()),
        })
        thread.start()
        with self._lock:
            self._handles[task_id] = handle
        ready.set()
        return handle

    def run_sync(self, goal: str, *, task_id: str | None = None,
                 on_step: Callable[[Step], None] | None = None,
                 plan: object = None) -> RunResult:
        """Blocking execution - used by the CLI and by tests."""
        handle = self.start(goal, task_id=task_id, on_step=on_step,
                            daemon=False, plan=plan)
        handle.thread.join()
        if handle.result is None:
            raise RuntimeError(handle.error or "task produced no result")
        return handle.result

    # ---------------------------------------------------------------- control
    def cancel(self, task_id: str) -> bool:
        with self._lock:
            handle = self._handles.get(task_id)
        if handle is None:
            return False
        handle.cancel()
        return True

    def active(self) -> list[str]:
        with self._lock:
            return sorted(self._handles)

    def wait(self, task_id: str, timeout: float | None = None) -> RunResult | None:
        with self._lock:
            handle = self._handles.get(task_id)
        if handle is None:
            return None
        handle.thread.join(timeout)
        return handle.result

    # ------------------------------------------------------------- recovery
    def resumable(self) -> list[dict[str, Any]]:
        """Tasks that were running when their owner process ended."""
        pending = []
        for record in self.store.unfinished_tasks():
            if record["id"] in self.active():
                continue
            checkpoint = self.store.load_checkpoint(record["id"]) or {}
            owner = checkpoint.get("owner_pid")
            if owner and owner != os.getpid() and _process_is_alive(
                    owner, checkpoint.get("owner_started")):
                continue
            pending.append(record)
        return pending

    def mark_interrupted(self) -> int:
        """Flag stale 'running' rows left behind by a previous crash.

        A row is stale when no live process owns it. Another NEXUS instance may
        legitimately be working on the task, so process liveness (not just this
        instance's in-memory handles) decides.
        """
        count = 0
        for record in self.store.unfinished_tasks():
            if record["id"] in self.active():
                continue
            checkpoint = self.store.load_checkpoint(record["id"])
            if checkpoint is None or record["status"] == STATUS_INTERRUPTED:
                continue
            owner = checkpoint.get("owner_pid")
            if owner and owner != os.getpid() and _process_is_alive(
                    owner, checkpoint.get("owner_started")):
                continue
            self.store.save_task(record["id"], goal=record["goal"],
                                 status=STATUS_INTERRUPTED,
                                 steps=record.get("steps", []))
            count += 1
        return count

    def resume(self, task_id: str, *,
               on_step: Callable[[Step], None] | None = None) -> TaskHandle:
        """Restart a previously interrupted task, keeping its id and history."""
        record = self.store.get_task(task_id)
        if record is None:
            raise KeyError(f"no such task: {task_id}")
        if record["status"] not in (STATUS_INTERRUPTED, STATUS_RUNNING):
            raise ValueError(
                f"task {task_id} is {record['status']!r}; only interrupted tasks "
                "can be resumed"
            )
        # Work already done is handed back to the model as conversation, so it
        # continues from where it stopped instead of repeating the first step -
        # the previous behaviour simply replayed the goal from scratch.
        history = _steps_to_history(record.get("steps") or [])
        return self.start(record["goal"], task_id=task_id, on_step=on_step,
                          history=history)

    # -------------------------------------------------------------- internals
    def _record_step(self, task_id: str, step: Step,
                     forward: Callable[[Step], None] | None) -> None:
        record = self.store.get_task(task_id)
        history = (record or {}).get("steps", [])
        history.append(step.to_dict())
        self.store.save_task(task_id, goal=(record or {}).get("goal", ""),
                             status=STATUS_RUNNING, steps=history)
        if forward:
            forward(step)


def _process_start_time(pid: int) -> float:
    """Wall-clock start time of a process, used to detect pid reuse.

    Returns 0.0 when it cannot be determined; callers treat that as "no
    information" rather than as an old process, so a platform without a
    usable clock never causes a running task to be declared stale.
    """
    if os.name == "nt":
        # /proc does not exist on Windows. Process creation time is available
        # through GetProcessTimes, in 100ns ticks since 1601-01-01 UTC.
        try:
            import ctypes
            from ctypes import wintypes
        except ImportError:
            return 0.0
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return 0.0
        try:
            created = wintypes.FILETIME()
            exit_t = wintypes.FILETIME()
            kernel_t = wintypes.FILETIME()
            user_t = wintypes.FILETIME()
            ok = kernel32.GetProcessTimes(
                handle, ctypes.byref(created), ctypes.byref(exit_t),
                ctypes.byref(kernel_t), ctypes.byref(user_t))
            if not ok:
                return 0.0
            ticks = (created.dwHighDateTime << 32) | created.dwLowDateTime
            # 11644473600 s between 1601-01-01 and the Unix epoch.
            return ticks / 1e7 - 11644473600
        finally:
            kernel32.CloseHandle(handle)

    try:
        with open(f"/proc/{pid}/stat", "r", encoding="utf-8") as handle:
            # Field 22 (starttime) is index 19 once pid and (comm) are removed.
            start_ticks = float(handle.read().rsplit(")", 1)[1].split()[19])
        with open("/proc/stat", "r", encoding="utf-8") as handle:
            btime = next(int(line.split()[1]) for line in handle
                         if line.startswith("btime"))
        return btime + start_ticks / os.sysconf("SC_CLK_TCK")
    except (OSError, IndexError, ValueError, StopIteration):
        return 0.0


def _pid_exists(pid: int) -> bool:
    """Whether a process with this pid exists, without signalling it.

    On POSIX `os.kill(pid, 0)` only checks. On Windows it does not: any signal
    other than CTRL_C_EVENT/CTRL_BREAK_EVENT is passed to TerminateProcess, so
    `os.kill(pid, 0)` *kills* pid with exit code 0. Probing liveness this way
    would terminate the very process we are checking - another NEXUS instance
    still working on the task, or an unrelated process that reused the pid.
    """
    if os.name == "nt":
        import ctypes

        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(
            PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return False
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    return True


def _process_is_alive(pid: int, started: float | None = None) -> bool:
    """True when the pid still exists and is still the same process."""
    if not _pid_exists(pid):
        return False
    if started:
        current = _process_start_time(pid)
        if current and abs(current - started) > 2.0:
            return False  # the pid was recycled by an unrelated process
    return True


def _steps_from_dicts(rows: list[dict]) -> list[Step]:
    """Rebuild Steps from what was written to the database."""
    steps: list[Step] = []
    for row in rows:
        if not isinstance(row, dict) or "tool" not in row:
            continue
        steps.append(Step(
            index=int(row.get("index", len(steps) + 1)),
            tool=str(row["tool"]),
            arguments=dict(row.get("arguments") or {}),
            ok=bool(row.get("ok")),
            output=str(row.get("output", "")),
            error=str(row.get("error", "")),
            denied=bool(row.get("denied")),
            at=float(row.get("at", 0.0)),
        ))
    return steps


def _steps_to_history(steps: list[dict]) -> list[dict]:
    """Express earlier steps as a conversation the model can continue from.

    The pairs mirror what the loop itself writes for a tool call, so a resumed
    run looks like the same conversation with a pause in the middle.
    """
    history: list[dict] = []
    for step in _steps_from_dicts(steps):
        history.append({
            "role": "assistant", "content": "",
            "tool_calls": [{"id": f"resumed-{step.index}",
                            "type": "function",
                            "function": {"name": step.tool,
                                         "arguments": step.arguments}}],
        })
        outcome = (step.output if step.ok
                   else f"failed: {step.error or 'unknown error'}")
        history.append({"role": "tool", "tool_call_id": f"resumed-{step.index}",
                        "content": outcome})
    return history
