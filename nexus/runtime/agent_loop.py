"""The agent loop: think -> call tools -> observe -> repeat.

This is where "autonomous" is actually implemented. The model only *proposes*
tool calls; this module decides whether they run, records what happened, and
decides when to stop.

Three guards exist because small local models fail in predictable ways:

* step budget - a model that never calls ``finish`` must not run forever;
* repetition detection - the same call with the same arguments twice in a row
  means the model is stuck, and repeating it again cannot help;
* empty-turn detection - a model that returns neither text nor a tool call has
  nothing left to say. Before giving up, the loop asks once more with an
  explicit reminder, because small models frequently produce an empty turn on
  the first try and then work normally. Retrying twice on the same silence would
  only waste the step budget.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol

from nexus.model.adapter import ChatReply, ModelAdapter, ModelUnavailable, ToolCall
from nexus.planning.replanner import Replanner, format_plan_for_model
from nexus.runtime.claims import (explain_false_claims, false_claims,
                                  goal_artifacts)
from nexus.runtime.task_router import (
    MODE_AGENT,
    MODE_CALCULATE,
    MODE_CHAT,
    MODE_FILE,
    MODE_SSH_FIND,
    MODE_SSH_STATUS,
    MODE_TEXT,
    TaskRoute,
    TaskRouter,
)
from nexus.tools.registry import ToolRegistry, ToolResult


class Memory(Protocol):
    """What the loop needs from long-term memory; ``Store`` satisfies it."""

    def search_memory(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        ...

    def add_memory(self, content: str, *, kind: str = "note",
                   tags: list[str] | None = None) -> str:
        ...


STOP_FINISHED = "finished"
STOP_BUDGET = "step_budget_exhausted"
STOP_REPEATED = "repeated_action"
STOP_EMPTY = "model_returned_nothing"
STOP_DENIED = "action_denied"
STOP_CANCELLED = "cancelled"
STOP_ERROR = "error"


@dataclass
class Step:
    index: int
    tool: str
    arguments: dict[str, Any]
    ok: bool
    output: str
    error: str = ""
    denied: bool = False
    at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "index": self.index, "tool": self.tool, "arguments": self.arguments,
            "ok": self.ok, "output": self.output, "error": self.error,
            "denied": self.denied, "at": self.at,
        }


@dataclass
class RunResult:
    status: str
    summary: str = ""
    steps: list[Step] = field(default_factory=list)
    messages: list[dict[str, Any]] = field(default_factory=list)
    error: str = ""
    model: str = ""
    provider: str = ""
    route: str = ""
    route_reason: str = ""
    diagnostics: dict[str, Any] = field(default_factory=dict)

    @property
    def completed(self) -> bool:
        return self.status == STOP_FINISHED

    def to_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "completed": self.completed,
            "summary": self.summary,
            "error": self.error,
            "model": self.model,
            "provider": self.provider,
            "route": self.route,
            "route_reason": self.route_reason,
            "diagnostics": self.diagnostics,
            "turn_count": len(self.steps),
            "steps": [s.to_dict() for s in self.steps],
        }


class AgentLoop:
    def __init__(
        self,
        adapter: ModelAdapter,
        tools: ToolRegistry,
        *,
        max_steps: int = 24,
        max_tool_calls: int = 40,
        repeat_limit: int = 2,
        temperature: float = 0.2,
        system_prompt: str | None = None,
        context_limit: int = 8192,
        replanner: Replanner | None = None,
        max_replans: int = 1,
        max_retries: int = 2,
        max_empty_retries: int = 1,
        max_lie_retries: int = 2,
        memory: "Memory | None" = None,
        memory_limit: int = 3,
        task_router: TaskRouter | None = None,
    ) -> None:
        self.adapter = adapter
        self.tools = tools
        self.max_steps = max_steps
        self.max_tool_calls = max_tool_calls
        self.repeat_limit = max(1, repeat_limit)
        self.temperature = temperature
        self.system_prompt = system_prompt or self._default_system_prompt()
        self.context_limit = context_limit
        self.replanner = replanner
        self.max_replans = max(0, max_replans)
        # Engine hiccups (a momentarily overloaded local server) deserve another
        # try; a genuinely unreachable engine will fail all attempts quickly.
        self.max_retries = max(0, max_retries)
        self.max_empty_retries = max(0, max_empty_retries)
        # A weak model often answers a task by describing the work instead of
        # calling the tool that does it. Ending the run there reports failure
        # for work the model can still do when told plainly what it skipped.
        self.max_lie_retries = max(0, max_lie_retries)
        self.memory = memory
        self.memory_limit = max(0, memory_limit)
        # Product entry points inject a router so ordinary conversation never
        # receives tool schemas. Direct loop tests leave it off and exercise
        # the low-level tool loop exactly as before.
        self.task_router = task_router

    # ------------------------------------------------------------- prompts
    def _default_system_prompt(self) -> str:
        return (
            "You are NEXUS, an autonomous agent running entirely on the user's "
            "computer with no internet access.\n"
            "Work step by step using the provided tools. Never claim you did "
            "something without calling the tool that does it.\n"
            "Rules:\n"
            "1. Inspect before you modify: list and read files before writing.\n"
            "2. One tool call per turn.\n"
            "3. If a tool returns an error, read it and try a different approach "
            "instead of repeating the same call.\n"
            "4. When the goal is achieved, call the 'finish' tool with a short "
            "summary of what you actually did.\n"
            "5. A table of numbers is one calculate call: pass the rows one per "
            "line ('1+2\\n3+4') to get one result per line, never a combined "
            "formula. For a whole file of rows, prefer sum_column_to_file: it "
            "reads, sums and writes in one call.\n"
            "All file paths are relative to the workspace directory."
        )

    # ------------------------------------------------------------ execution
    def seed_steps(self, steps: list[Step]) -> None:
        """Make a resumed run continue the previous run's step numbering."""
        self._seeded_steps = list(steps)

    def run(
        self,
        goal: str,
        *,
        cancel: Callable[[], bool] | None = None,
        on_step: Callable[[Step], None] | None = None,
        history: list[dict[str, Any]] | None = None,
        plan: Any = None,
    ) -> RunResult:
        route = self._route(goal)
        result = self._run(goal, route=route, cancel=cancel, on_step=on_step,
                           history=history, plan=plan)
        result.route = route.mode
        result.route_reason = route.reason
        result.provider = getattr(self.adapter, "name", "") or result.provider
        result.diagnostics.setdefault("tools_allowed", list(route.tools))
        result.diagnostics.setdefault(
            "model_invoked",
            route.mode not in (
                MODE_CALCULATE, MODE_SSH_STATUS, MODE_SSH_FIND),
        )
        if result.status == STOP_FINISHED and route.mode in (MODE_CHAT, MODE_TEXT):
            result.model = result.model or getattr(self.adapter, "model", "")
        self._remember(goal, result)
        return result

    def _route(self, goal: str) -> TaskRoute:
        if self.task_router is None:
            return TaskRoute(
                mode=MODE_AGENT,
                reason="task router disabled by caller",
                tools=tuple(self.tools.names()),
            )
        return self.task_router.route(goal, self.tools.names())

    def _run(
        self,
        goal: str,
        *,
        route: TaskRoute,
        cancel: Callable[[], bool] | None = None,
        on_step: Callable[[Step], None] | None = None,
        history: list[dict[str, Any]] | None = None,
        plan: Any = None,
    ) -> RunResult:
        if route.mode in (MODE_CHAT, MODE_TEXT):
            return self._run_direct(goal, route, cancel=cancel, history=history)
        if route.mode == MODE_CALCULATE:
            return self._run_calculation(goal, route, cancel=cancel,
                                         on_step=on_step)
        if route.mode in (MODE_SSH_STATUS, MODE_SSH_FIND):
            return self._run_remote_tool(
                goal, route, cancel=cancel, on_step=on_step)

        allowed_names = (
            set(route.tools) if route.mode in (MODE_FILE, MODE_AGENT)
            else None
        )
        route_prompt = self._route_system_prompt(route)
        messages: list[dict[str, Any]] = [{"role": "system",
                                           "content": route_prompt}]
        if plan is not None:
            plan_text = format_plan_for_model(plan)
            if plan_text:
                messages.append({"role": "system", "content": plan_text})
        if history:
            messages.extend(self._trim_history(history))
        recalled = self._recall(goal)
        if recalled:
            messages.append({"role": "system", "content": recalled})
        messages.append({"role": "user", "content": goal})

        steps: list[Step] = list(getattr(self, "_seeded_steps", []))
        last_signature: tuple[str, str] | None = None
        repeats = 0
        tool_calls_made = 0
        replans_used = 0
        empty_retries = 0
        lie_retries = 0
        deliverable_retries = 0
        last_compute: dict[str, Any] | None = None
        engine_error = ""

        for turn in range(1, self.max_steps + 1):
            if cancel and cancel():
                return RunResult(STOP_CANCELLED, steps=steps, messages=messages,
                                 model=getattr(self.adapter, "model", ""))

            schemas = self.tools.schemas(allowed_names)
            reply, error, transient = self._chat_with_retry(
                messages, schemas, cancel)
            if transient:
                engine_error = transient
            if error is not None:
                return RunResult(STOP_ERROR, steps=steps, messages=messages,
                                 error=error,
                                 model=getattr(self.adapter, "model", ""))

            # A cancel that arrived while the model was thinking has to be
            # honoured before the reply is interpreted: a cancelled turn would
            # otherwise be reported as whatever the reply happened to look
            # like - "the model said nothing" for an empty one.
            if cancel and cancel():
                return RunResult(STOP_CANCELLED, steps=steps, messages=messages,
                                 model=getattr(self.adapter, "model", ""))

            if not reply.wants_tools:
                if not reply.content:
                    # An engine that failed a moment ago and now says nothing is
                    # still broken; reporting "nothing to say" would hide that.
                    if engine_error:
                        return RunResult(STOP_ERROR, steps=steps,
                                         messages=messages, error=engine_error,
                                         model=reply.model)
                    # A small model often goes silent on the first try and then
                    # works when reminded. Ask again before giving up.
                    if empty_retries < self.max_empty_retries:
                        empty_retries += 1
                        messages.append({
                            "role": "user",
                            "content": self._empty_nudge(steps, allowed_names),
                        })
                        continue
                    return RunResult(STOP_EMPTY, steps=steps, messages=messages,
                                     model=reply.model)
                # Prose without a tool call is a normal answer, including for
                # models that support chat but cannot drive tools. A run whose
                # tool calls all failed is still rejected below, and explicit
                # file-creation claims are checked against the workspace.
                if any(s.denied for s in steps):
                    return RunResult(STOP_DENIED, summary=reply.content,
                                     steps=steps, messages=messages,
                                     model=reply.model,
                                     error="a required action was refused; "
                                           "the goal was not achieved")
                if steps and not any(s.ok for s in steps):
                    return RunResult(STOP_ERROR, summary=reply.content,
                                     steps=steps, messages=messages,
                                     model=reply.model,
                                     error="every tool call failed; the goal "
                                           "was not achieved")
                missing_remote = self._missing_required_remote(route, steps)
                if missing_remote:
                    if lie_retries < self.max_lie_retries:
                        lie_retries += 1
                        messages.append({"role": "assistant",
                                         "content": reply.content})
                        messages.append({
                            "role": "user",
                            "content": self._remote_tool_nudge(
                                missing_remote, allowed_names),
                        })
                        continue
                    return RunResult(
                        STOP_ERROR, steps=steps, messages=messages,
                        model=reply.model,
                        error=("the remote task did not execute a successful "
                               f"SSH tool ({', '.join(missing_remote)}); "
                               "model prose cannot replace real tool output"),
                    )
                lies = self._false_claims(reply.content)
                if lies:
                    # Asking again is only safe while nothing has been claimed
                    # that cannot be undone; retrying costs one turn and often
                    # converts a described-but-not-done task into a real one.
                    if lie_retries < self.max_lie_retries:
                        lie_retries += 1
                        messages.append({"role": "assistant",
                                         "content": reply.content})
                        messages.append({
                            "role": "user",
                            "content": self._lie_nudge(lies, allowed_names),
                        })
                        continue
                    return RunResult(STOP_ERROR, summary=reply.content,
                                     steps=steps, messages=messages,
                                     model=reply.model,
                                     error=explain_false_claims(lies))
                # A summary that names no file can still be wrong about the
                # one the goal demanded. Checked here too, or "calc done" ends
                # a task whose output file was never written.
                missing = self._missing_deliverables(goal)
                if missing:
                    if deliverable_retries < self.max_lie_retries:
                        deliverable_retries += 1
                        messages.append({"role": "assistant",
                                         "content": reply.content})
                        messages.append({
                            "role": "user",
                            "content": self._deliverable_nudge(
                                missing, allowed_names),
                        })
                        continue
                    return RunResult(
                        STOP_ERROR, summary=reply.content, steps=steps,
                        messages=messages, model=reply.model,
                        error=(f"the goal asked for {', '.join(missing)}, but "
                               "it was never written; the task is not "
                               "finished"))
                return RunResult(
                    STOP_FINISHED,
                    summary=self._verified_remote_summary(
                        route, steps) or reply.content,
                    steps=steps, messages=messages,
                    model=reply.model,
                )

            for call in reply.tool_calls:
                if cancel and cancel():
                    return RunResult(STOP_CANCELLED, steps=steps,
                                     messages=messages, model=reply.model)
                if allowed_names is not None and call.name not in allowed_names:
                    step = Step(
                        index=len(steps) + 1, tool=call.name,
                        arguments=call.arguments, ok=False, output="",
                        error=(f"tool {call.name!r} is not permitted for the "
                               f"{route.mode} task route"),
                        denied=True,
                    )
                    steps.append(step)
                    if on_step:
                        on_step(step)
                    return RunResult(
                        STOP_DENIED, steps=steps, messages=messages,
                        model=reply.model,
                        error=(f"the model tried to call unrelated tool "
                               f"{call.name!r}; it was blocked by the task "
                               "router"),
                    )
                if tool_calls_made >= self.max_tool_calls:
                    return RunResult(STOP_BUDGET, steps=steps, messages=messages,
                                     model=reply.model)

                signature = (call.name, json.dumps(call.arguments, sort_keys=True,
                                                  default=str))
                if signature == last_signature:
                    repeats += 1
                else:
                    repeats = 0
                last_signature = signature

                if repeats >= self.repeat_limit:
                    revised = self._try_replan(goal, steps, call.name,
                                              replans_used, allowed_names)
                    if revised:
                        replans_used += 1
                        messages.append({
                            "role": "user",
                            "content": "The previous approach stopped working. "
                                       + format_plan_for_model(revised),
                        })
                        last_signature = None
                        repeats = 0
                        break
                    return RunResult(
                        STOP_REPEATED,
                        summary=f"stopped because the agent repeated the same "
                                f"call ({call.name}) without progress",
                        steps=steps, messages=messages, model=reply.model,
                    )

                result = self.tools.call(call.name, call.arguments)
                tool_calls_made += 1
                step = Step(
                    index=len(steps) + 1, tool=call.name,
                    arguments=call.arguments, ok=result.ok,
                    output=_stringify(result.output) if result.ok else "",
                    error=result.error, denied=result.denied,
                )
                steps.append(step)
                if on_step:
                    on_step(step)

                if result.ok and isinstance(result.output, dict):
                    if call.name == "calculate":
                        last_compute = result.output
                    elif call.name == "write_file":
                        collapsed = _collapsed_rows(last_compute,
                                                    call.arguments)
                        if collapsed:
                            # Keep the last computation: if the model ignores
                            # the correction and writes the same total again,
                            # the second attempt must be caught too.
                            if deliverable_retries < self.max_lie_retries:
                                deliverable_retries += 1
                                messages.append({
                                    "role": "assistant",
                                    "content": reply.content or "",
                                    "tool_calls": [call.to_wire()],
                                })
                                messages.append({
                                    "role": "tool", "tool_name": call.name,
                                    "content": collapsed,
                                })
                                # The correction makes this a new attempt,
                                # not a repeat of the write it replaces.
                                last_signature = None
                                repeats = 0
                                continue
                            return RunResult(
                                STOP_ERROR, steps=steps,
                                messages=messages, model=reply.model,
                                error=collapsed,
                            )

                if result.ok and isinstance(result.output, dict) \
                        and result.output.get("finished"):
                    summary = str(result.output.get("summary") or "").strip()
                    # The finish call itself always succeeds; what matters is
                    # whether any work before it did. Claiming completion after
                    # a string of failures is the same lie as prose doing so.
                    worked = [s for s in steps[:-1] if s.ok]
                    if any(s.denied for s in steps):
                        return RunResult(STOP_DENIED, summary=summary,
                                         steps=steps, messages=messages,
                                         model=reply.model,
                                         error="a required action was refused; "
                                               "the goal was not achieved")
                    if steps[:-1] and not worked:
                        return RunResult(STOP_ERROR, summary=summary,
                                         steps=steps, messages=messages,
                                         model=reply.model,
                                         error="every tool call before the "
                                               "finish failed; the goal was "
                                               "not achieved")
                    missing_remote = self._missing_required_remote(
                        route, steps[:-1])
                    if missing_remote:
                        if lie_retries < self.max_lie_retries:
                            lie_retries += 1
                            messages.append({
                                "role": "assistant", "content": reply.content,
                                "tool_calls": [call.to_wire()],
                            })
                            messages.append({
                                "role": "tool", "tool_name": call.name,
                                "content": self._remote_tool_nudge(
                                    missing_remote, allowed_names),
                            })
                            steps.pop()
                            last_signature = None
                            break
                        return RunResult(
                            STOP_ERROR, steps=steps, messages=messages,
                            model=reply.model,
                            error=("the remote task never executed a "
                                   "successful SSH tool; refusing to accept "
                                   "the claimed completion"),
                        )
                    lies = self._false_claims(summary)
                    if lies:
                        if lie_retries < self.max_lie_retries:
                            lie_retries += 1
                            messages.append({
                                "role": "assistant", "content": reply.content,
                                "tool_calls": [call.to_wire()],
                            })
                            messages.append({
                                "role": "tool", "tool_name": call.name,
                                "content": self._lie_nudge(lies, allowed_names),
                            })
                            # The rejected finish must not count as progress.
                            steps.pop()
                            last_signature = None
                            break
                        return RunResult(STOP_ERROR, summary=summary,
                                         steps=steps, messages=messages,
                                         model=reply.model,
                                         error=explain_false_claims(lies))
                    missing = self._missing_deliverables(goal)
                    if missing and deliverable_retries < self.max_lie_retries:
                        deliverable_retries += 1
                        messages.append({
                            "role": "assistant", "content": reply.content,
                            "tool_calls": [call.to_wire()],
                        })
                        messages.append({
                            "role": "tool", "tool_name": call.name,
                            "content": self._deliverable_nudge(
                                missing, allowed_names),
                        })
                        steps.pop()
                        last_signature = None
                        break
                    if missing:
                        return RunResult(
                            STOP_ERROR, summary=summary, steps=steps,
                            messages=messages, model=reply.model,
                            error=(f"the goal asked for "
                                   f"{', '.join(missing)}, but it was never "
                                   f"written; the task is not finished"))
                    verified = self._verified_remote_summary(
                        route, steps[:-1])
                    return RunResult(
                        STOP_FINISHED, summary=verified or summary, steps=steps,
                        messages=messages, model=reply.model)

                messages.append({"role": "assistant", "content": reply.content,
                                 "tool_calls": [call.to_wire()]})
                messages.append({
                    "role": "tool",
                    "tool_name": call.name,
                    "content": result.to_message()[:4000],
                })

        return RunResult(STOP_BUDGET, steps=steps, messages=messages,
                         model=getattr(self.adapter, "model", ""))

    def _route_system_prompt(self, route: TaskRoute) -> str:
        if route.mode == MODE_FILE:
            return (
                "You are NEXUS completing a file task. Use only the provided "
                "file tools and calculator. Call tools only when needed, and "
                "call 'finish' with a short summary after the requested work "
                "has actually succeeded. All paths are relative to the "
                "workspace.\n" + self.system_prompt
            )
        if route.mode == MODE_AGENT and route.required_any_tools:
            return (
                "You are NEXUS completing a remote SSH task. Use only the "
                "provided SSH tools. Omit server_id when one server is "
                "connected. Never invent command output or resource numbers. "
                "Do not call finish until an SSH tool has returned a real "
                "successful result; the runtime enforces this rule.\n"
                + self.system_prompt
            )
        return self.system_prompt

    def _direct_system_prompt(self, route: TaskRoute) -> str:
        base = (
            "You are NEXUS, a helpful general-purpose assistant. Answer in "
            "the user's language. Answer directly without claiming to inspect "
            "files or run tools unless the request is handled by a tool route."
        )
        if route.mode == MODE_TEXT:
            return (
                base + "\nThe user is asking for a text transformation such as "
                "summarising, rewriting, or translating. Work directly from "
                "the text the user supplied. If no text was supplied, ask the "
                "user to paste it; do not demand a file path."
            )
        return base + "\nFor identity questions, identify yourself as NEXUS."

    def _run_direct(
        self,
        goal: str,
        route: TaskRoute,
        *,
        cancel: Callable[[], bool] | None = None,
        history: list[dict[str, Any]] | None = None,
    ) -> RunResult:
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": self._direct_system_prompt(route)}
        ]
        if history:
            messages.extend(self._trim_history(history))
        recalled = self._recall(goal)
        if recalled:
            messages.append({"role": "system", "content": recalled})
        messages.append({"role": "user", "content": goal})

        empty_retries = 0
        while True:
            if cancel and cancel():
                return RunResult(STOP_CANCELLED, messages=messages,
                                 model=getattr(self.adapter, "model", ""))
            # No tool schemas are ever sent on chat/text routes. Even a model
            # that likes to emit tool calls cannot trigger a filesystem action.
            reply, error, _transient = self._chat_with_retry(
                messages, [], cancel)
            if error is not None:
                return RunResult(STOP_ERROR, messages=messages, error=error,
                                 model=getattr(self.adapter, "model", ""))
            if cancel and cancel():
                return RunResult(STOP_CANCELLED, messages=messages,
                                 model=reply.model)
            if reply.content:
                messages.append({"role": "assistant",
                                 "content": reply.content})
                return RunResult(
                    STOP_FINISHED, summary=reply.content, messages=messages,
                    model=reply.model or getattr(self.adapter, "model", ""),
                    diagnostics={"model_invoked": True, "tools_allowed": []},
                )
            if reply.tool_calls:
                return RunResult(
                    STOP_ERROR, messages=messages, model=reply.model,
                    error=("the model proposed tool calls on a no-tool route; "
                           "no tool was executed"),
                )
            if empty_retries < self.max_empty_retries:
                empty_retries += 1
                messages.append({
                    "role": "user",
                    "content": ("Please answer the user's request directly. "
                                "Do not describe tool calls."),
                })
                continue
            return RunResult(STOP_EMPTY, messages=messages, model=reply.model)

    def _run_calculation(
        self,
        goal: str,
        route: TaskRoute,
        *,
        cancel: Callable[[], bool] | None = None,
        on_step: Callable[[Step], None] | None = None,
    ) -> RunResult:
        if cancel and cancel():
            return RunResult(STOP_CANCELLED,
                             model=getattr(self.adapter, "model", ""))
        result = self.tools.call("calculate", expression=route.expression)
        step = Step(
            index=1, tool="calculate",
            arguments={"expression": route.expression}, ok=result.ok,
            output=_stringify(result.output) if result.ok else "",
            error=result.error, denied=result.denied,
        )
        steps = list(getattr(self, "_seeded_steps", [])) + [step]
        if on_step:
            on_step(step)
        messages = [
            {"role": "user", "content": goal},
            {"role": "tool", "tool_name": "calculate",
             "content": step.output or step.error},
        ]
        if not result.ok:
            return RunResult(
                STOP_DENIED if result.denied else STOP_ERROR,
                steps=steps, messages=messages, error=result.error,
                diagnostics={"model_invoked": False,
                             "expression": route.expression},
            )
        value = result.output.get("result") if isinstance(result.output, dict) \
            else result.output
        return RunResult(
            STOP_FINISHED, summary=_stringify(value), steps=steps,
            messages=messages,
            diagnostics={"model_invoked": False,
                         "expression": route.expression},
        )

    def _run_remote_tool(
        self,
        goal: str,
        route: TaskRoute,
        *,
        cancel: Callable[[], bool] | None = None,
        on_step: Callable[[Step], None] | None = None,
    ) -> RunResult:
        """Execute a fixed read-only SSH task without asking a model to guess."""
        if cancel and cancel():
            return RunResult(
                STOP_CANCELLED, model=getattr(self.adapter, "model", ""))
        if route.mode == MODE_SSH_STATUS:
            tool_name, arguments = "ssh_status", {}
        else:
            tool_name = "ssh_find_path"
            arguments = {"pattern": route.remote_query}
        result = self.tools.call(tool_name, arguments)
        step = Step(
            index=1, tool=tool_name, arguments=arguments, ok=result.ok,
            output=_stringify(result.output) if result.ok else "",
            error=result.error, denied=result.denied,
        )
        steps = list(getattr(self, "_seeded_steps", [])) + [step]
        if on_step:
            on_step(step)
        messages = [
            {"role": "user", "content": goal},
            {"role": "tool", "tool_name": tool_name,
             "content": step.output or step.error},
        ]
        diagnostics = {
            "model_invoked": False,
            "tool": tool_name,
        }
        if not result.ok:
            return RunResult(
                STOP_DENIED if result.denied else STOP_ERROR,
                steps=steps, messages=messages, error=result.error,
                diagnostics=diagnostics,
            )
        output = result.output if isinstance(result.output, dict) else {}
        summary = str(output.get("summary") or "").strip()
        if not summary:
            summary = _stringify(result.output)
        return RunResult(
            STOP_FINISHED, summary=summary, steps=steps, messages=messages,
            diagnostics=diagnostics,
        )

    @staticmethod
    def _remote_step_succeeded(step: Step) -> bool:
        if not step.ok:
            return False
        try:
            value = json.loads(step.output)
        except (TypeError, json.JSONDecodeError):
            return False
        if not isinstance(value, dict):
            return False
        status = value.get("exit_status")
        return status in (0, None) and not value.get("timed_out")

    def _missing_required_remote(
        self, route: TaskRoute, steps: list[Step],
    ) -> tuple[str, ...]:
        if not route.required_any_tools:
            return ()
        if any(
            step.tool in route.required_any_tools
            and self._remote_step_succeeded(step)
            for step in steps
        ):
            return ()
        return route.required_any_tools

    @staticmethod
    def _remote_tool_nudge(
        missing: tuple[str, ...], allowed_names: set[str] | None,
    ) -> str:
        choices = ", ".join(missing)
        prefix = (
            "Allowed tools for this SSH task: "
            f"{', '.join(sorted(allowed_names or missing))}. "
        )
        return (
            prefix + f"The remote task has not succeeded. Call one of: "
            f"{choices}. Do not claim completion or invent CPU, memory, disk, "
            "process or path results before a real SSH tool returns success."
        )

    @staticmethod
    def _verified_remote_summary(
        route: TaskRoute, steps: list[Step],
    ) -> str:
        """Return actual SSH tool output instead of a model-written summary."""
        if not route.required_any_tools:
            return ""
        parts: list[str] = []
        for step in steps:
            if (step.tool not in route.required_any_tools
                    or not AgentLoop._remote_step_succeeded(step)):
                continue
            try:
                output = json.loads(step.output)
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(output, dict):
                continue
            summary = str(output.get("summary") or "").strip()
            if summary:
                parts.append(summary)
            elif output.get("stdout"):
                stdout = str(output["stdout"]).strip()
                parts.append(
                    f"[{step.tool} exit={output.get('exit_status')}]\n"
                    f"{stdout[:3000]}"
                )
        return "\n\n".join(parts)[:6000]

    def _chat_with_retry(self, messages, schemas, cancel):
        """Call the model, retrying transient failures up to max_retries.

        Returns ``(reply, error, transient)``: on success ``error`` is None and
        ``transient`` holds the last recovered failure, so the caller can tell
        "the engine stumbled, then said nothing" from "the engine is quiet".

        A timeout on a local model is not a stumble to retry as-is: the same
        request with the same deadline will time out again, so a retry only
        doubles the wait. On a machine slow enough to overrun the deadline the
        answer is to give it more room once, which is what the escalation below
        does. Nothing is sent twice to a remote endpoint, because there the
        deadline is a network property, not a speed one.
        """
        attempt = 0
        last_error = ""
        escalations = 0
        while True:
            try:
                reply = self.adapter.chat(
                    self._fit(messages),
                    tools=schemas or None,
                    temperature=self.temperature,
                )
                return reply, None, last_error
            except ModelUnavailable as exc:
                last_error = str(exc)
                if self._is_timeout(last_error) and escalations < 2:
                    # Once is not always enough on a 2-core machine: a 3B
                    # model's first turn can take longer than twice the
                    # low-tier deadline.
                    if self._extend_deadline():
                        escalations += 1
            except Exception as exc:  # engine bug: surface it, do not fake
                last_error = f"{type(exc).__name__}: {exc}"
            if attempt >= self.max_retries:
                return None, last_error, last_error
            attempt += 1
            if cancel and cancel():
                return None, STOP_CANCELLED, last_error
            time.sleep(min(0.5 * 2 ** (attempt - 1), 3.0))

    @staticmethod
    def _is_timeout(error: str) -> bool:
        text = (error or "").lower()
        return "timed out" in text or "timeout" in text

    def _extend_deadline(self) -> bool:
        """Grant a slow local model more time after it overran the deadline.

        Capped so a truly stuck engine still fails the task instead of hanging
        for an hour. Returns False when there is nothing to extend.
        """
        adapter = self.adapter
        current = getattr(adapter, "timeout", None)
        if not isinstance(current, (int, float)):
            return False
        if float(current) >= 1800.0:
            return False
        setattr(adapter, "timeout", min(float(current) * 2, 1800.0))
        return True

    def _recall(self, goal: str) -> str:
        """Turn relevant long-term memories into one system message.

        Searching is best-effort: a memory problem must never stop a task.
        """
        if self.memory is None or self.memory_limit <= 0:
            return ""
        try:
            hits = self.memory.search_memory(goal, limit=self.memory_limit)
        except Exception:
            return ""
        lines = [f"- {h['content']}" for h in hits if h.get("content")]
        if not lines:
            return ""
        return ("Things you learned in earlier sessions and may find relevant:\n"
                + "\n".join(lines))

    def _false_claims(self, summary: str):
        """Creation claims the filesystem contradicts."""
        sandbox = getattr(self.tools, "sandbox", None)
        if sandbox is None or not summary:
            return []
        return false_claims(summary, sandbox)

    def _missing_deliverables(self, goal: str) -> list[str]:
        """Files the goal asked for that are not in the workspace."""
        sandbox = getattr(self.tools, "sandbox", None)
        if sandbox is None:
            return []
        missing: list[str] = []
        for path in goal_artifacts(goal):
            try:
                present = sandbox.resolve(path).is_file()
            except Exception:
                present = False
            if not present:
                missing.append(path)
        return missing

    def _available_tools(self, allowed: set[str] | None) -> list[str]:
        names = self.tools.names()
        return names if allowed is None else [n for n in names if n in allowed]

    def _deliverable_nudge(self, missing: list[str],
                           allowed: set[str] | None = None) -> str:
        names = ", ".join(missing)
        available = ", ".join(self._available_tools(allowed))
        return (f"The goal asks for {names}, but no such file is in the "
                "workspace, so the task is not done. Call the write_file tool "
                "now with a tool_call, not as text (available: "
                f"{available}). Never print the JSON of a call: the last "
                "answer contained one and nothing ran.")

    def _remember(self, goal: str, result: RunResult) -> None:
        """Store what a finished task achieved so a later task can reuse it.

        Only real work is recorded: a run that never called a tool teaches
        nothing, and storing it would fill the memory with noise that later
        searches would surface.
        """
        if self.memory is None or self.memory_limit <= 0:
            return
        if not result.completed or not result.steps:
            return
        actions = ", ".join(dict.fromkeys(s.tool for s in result.steps if s.ok))
        if not actions:
            return
        text = f"Task {goal.strip()[:160]!r} done with: {actions}."
        if result.summary:
            text += f" Outcome: {result.summary.strip()[:240]}"
        try:
            self.memory.add_memory(text, kind="task",
                                   tags=["task", *sorted(
                                       {s.tool for s in result.steps if s.ok})])
        except Exception:
            return

    def _empty_nudge(self, steps: list[Step],
                     allowed: set[str] | None = None) -> str:
        """Remind a silent model what it is expected to do next."""
        available = ", ".join(self._available_tools(allowed))
        done = (f"You have completed {len(steps)} step(s) so far. "
                if steps else "You have not started yet. ")
        return (
            done
            + "Reply by calling exactly one tool. Do not answer in prose. "
            "Available tools: " + available + ". "
            "If the goal is already achieved, call 'finish' with a summary."
        )

    def _lie_nudge(self, claims, allowed: set[str] | None = None) -> str:
        """Tell the model, in plain terms, which claim was not backed by a tool."""
        names = ", ".join(dict.fromkeys(c.path for c in claims))
        available = ", ".join(self._available_tools(allowed))
        return (
            f"You said {names} was created, but no tool wrote it, so it does "
            "not exist. Describing the work is not doing it. Call the tool "
            f"that actually writes the file now (available: {available}). "
            "Do not reply with prose."
        )

    def _try_replan(self, goal: str, steps: list[Step], stuck_on: str,
                    already_used: int, allowed: set[str] | None = None):
        """Ask for a revised plan when the agent loops. None means give up."""
        if self.replanner is None or already_used >= self.max_replans:
            return None
        from nexus.planning.planner import PlanStep

        completed = [PlanStep(index=i + 1, description=f"{s.tool} on "
                                                      f"{json.dumps(s.arguments, default=str)[:80]}",
                              tool=s.tool)
                     for i, s in enumerate(steps) if s.ok]
        try:
            plan = self.replanner.revise(
                goal, completed,
                failure=f"the agent kept repeating the {stuck_on} call "
                        f"instead of making progress",
                tool_names=self._available_tools(allowed),
            )
        except Exception:
            return None
        return plan if plan.ok else None

    # -------------------------------------------------------------- helpers
    def _trim_history(self, history: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Keep the most recent history that plausibly fits the context."""
        budget = max(2, self.context_limit // 400)
        return history[-budget:]

    def _fit(self, messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Drop the oldest observations when the transcript grows too long.

        The system prompt and the user's goal are never dropped: trimming the
        goal leaves the model working on a task it can no longer see, which is
        worse than a truncated observation. Only the conversation between them
        is cut, newest kept first. An oversized observation is shortened rather
        than removed so the model still learns something happened.
        """
        limit = self.context_limit * 4  # chars, a deliberately rough proxy
        total = sum(len(str(m.get("content", ""))) for m in messages)
        if total <= limit:
            return messages

        goal_index = next((i for i, m in enumerate(messages)
                           if m.get("role") == "user"), len(messages) - 1)
        head = messages[:goal_index + 1]
        running = sum(len(str(m.get("content", ""))) for m in head)
        middle = messages[goal_index + 1:]

        start = len(middle)
        for index in range(len(middle) - 1, -1, -1):
            size = len(str(middle[index].get("content", "")))
            if running + size > limit:
                break
            running += size
            start = index
        kept = middle[start:]

        # A tool result only makes sense after its assistant tool_call, so the
        # oldest kept message must not be an orphaned tool reply.
        while kept and kept[0].get("role") == "tool":
            kept = kept[1:]

        if not kept and middle:
            # Nothing fit whole. Keep the newest exchange anyway, shortened, so
            # the model still learns that something happened. A tool result
            # travels with the assistant call that produced it.
            room = limit - sum(len(str(m.get("content", ""))) for m in head)
            pair = middle[-2:] if (len(middle) >= 2
                                   and middle[-1].get("role") == "tool"
                                   and middle[-2].get("role") == "assistant") \
                else middle[-1:]
            if room > 200:
                trimmed = dict(pair[-1])
                text = str(trimmed.get("content", ""))
                trimmed["content"] = text[:room] + "\n...[truncated]"
                kept = list(pair[:-1]) + [trimmed]
        return head + kept


def _collapsed_rows(compute: dict[str, Any] | None,
                    arguments: dict[str, Any]) -> str:
    """Detect a per-line result written as its grand total.

    Asked to sum each row, a small model computes [3, 7] and then writes "10",
    because to it the list is unfinished arithmetic. The file exists, so a
    presence check passes. Return a correction naming the exact text, or "".
    """
    if not compute or "per_line" not in compute:
        return ""
    results = compute.get("result")
    if not isinstance(results, list) or len(results) < 2:
        return ""
    content = str(arguments.get("content") or "").strip()
    if not content:
        return ""
    try:
        values = [float(v) for v in results]
    except (TypeError, ValueError):
        return ""
    total = sum(values)
    lines = [ln.strip() for ln in content.splitlines() if ln.strip()]
    if len(lines) >= len(values):
        return ""
    if not all(_is_number(ln) for ln in lines):
        return ""
    got = [float(ln) for ln in lines]
    kind = ("the total" if got and abs(sum(got) - total) < 1e-9
            else f"{len(got)} number(s)")
    return (f"{len(values)} rows were computed and their results are "
            f"{compute['per_line']!r}; the file holds only {kind}. "
            "Write every result, one per line, exactly as per_line shows. "
            "Do not add them together.")


def _is_number(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def _stringify(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError):
        return str(value)
