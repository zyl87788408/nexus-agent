"""Threading and event plumbing for the desktop UI, free of any widget code.

Separating this from tkinter is what makes the UI testable: the part that can
actually go wrong - a worker thread posting events, a cancellation arriving at
the wrong moment, a result landing after the window closed - is ordinary Python
and is covered by tests. The tkinter module only draws what this produces.
"""

from __future__ import annotations

import queue
import threading
from dataclasses import dataclass
from typing import Any, Callable

from nexus.runtime.agent_loop import RunResult, Step
from nexus.ui.viewmodel import Activity, ViewModel

EVENT_STEP = "step"
EVENT_DONE = "done"
EVENT_ERROR = "error"


@dataclass
class Event:
    kind: str
    payload: Any = None


class TaskController:
    """Owns the worker thread and translates its output into view-model changes."""

    def __init__(self, app, vm: ViewModel,
                 on_change: Callable[[], None] | None = None) -> None:
        self.app = app
        self.vm = vm
        self._on_change = on_change or (lambda: None)
        self.events: queue.Queue[Event] = queue.Queue()
        self._handle = None
        self._thread: threading.Thread | None = None
        self._closed = False
        # A cancel can arrive before the worker thread has published its
        # handle; remembering it here stops the task from running regardless.
        self._cancel_requested = False

    # ------------------------------------------------------------- lifecycle
    def start(self, goal: str) -> bool:
        """Begin a task. Returns False when it is not legal to start now."""
        if not goal.strip():
            return False
        if self.vm.activity in (Activity.THINKING, Activity.RUNNING_TOOL):
            return False
        self.vm.begin(goal)
        self._cancel_requested = False
        self._notify()
        self._thread = threading.Thread(target=self._worker, args=(goal,),
                                        daemon=True, name="nexus-ui-worker")
        self._thread.start()
        return True

    def cancel(self) -> bool:
        if not self.vm.can_cancel:
            return False
        self._cancel_requested = True
        handle = self._handle
        if handle is not None:
            self.app.runner.cancel(handle.task_id)
        self.vm.activity = Activity.IDLE
        self.vm.status = "cancelled"
        self.vm.log.append(self.vm.t("cancelling"))
        self._notify()
        return True

    def close(self) -> None:
        """Stop following events; safe to call once the window is gone."""
        self._closed = True
        self._cancel_requested = True
        if self._handle is not None:
            self.app.runner.cancel(self._handle.task_id)

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    @property
    def busy(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ------------------------------------------------------------- internals
    def _worker(self, goal: str) -> None:
        try:
            handle = self.app.runner.start(
                goal, on_step=lambda step: self.events.put(Event(EVENT_STEP, step)),
                plan_factory=lambda: self.app.plan_for(goal))
            self._handle = handle
            if self._cancel_requested:
                self.app.runner.cancel(handle.task_id)
            handle.thread.join()
            result = handle.result
            if result is None:
                self.events.put(Event(EVENT_ERROR,
                                      handle.error or "the task produced no result"))
            else:
                self.events.put(Event(EVENT_DONE, result))
        except Exception as exc:
            self.events.put(Event(EVENT_ERROR, f"{type(exc).__name__}: {exc}"))

    def drain(self, limit: int = 200) -> list[Event]:
        """Apply queued events to the view-model; returns what was applied."""
        applied: list[Event] = []
        for _ in range(limit):
            try:
                event = self.events.get_nowait()
            except queue.Empty:
                break
            if self._closed:
                continue
            self._apply(event)
            applied.append(event)
        if applied:
            self._notify()
        return applied

    def _apply(self, event: Event) -> None:
        if event.kind == EVENT_STEP:
            self.vm.on_step(event.payload)
        elif event.kind == EVENT_DONE:
            self.vm.finish(event.payload)
            self._handle = None
        elif event.kind == EVENT_ERROR:
            self.vm.activity = Activity.FAILED
            self.vm.status = "failed"
            self.vm.error = str(event.payload)
            self.vm.log.append(self.vm.t("error", text=event.payload))
            self._handle = None

    def _notify(self) -> None:
        try:
            self._on_change()
        except Exception:
            # A redraw failure must never abort task processing.
            pass
