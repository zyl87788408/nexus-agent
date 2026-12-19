"""Separate pure-model, tool-decision, execution and full-agent results.

The harness is intentionally layered. A failed full-agent run is not enough
to blame the model: this output shows whether the model was called, which
tools were exposed, whether it chose a tool, what arguments arrived, what the
tool returned, and how long each step took.
"""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from typing import Any

from nexus.core.app import App
from nexus.core.config import Config, DEFAULTS

SCENARIOS: tuple[tuple[str, str], ...] = (
    ("identity", "你叫什么"),
    ("greeting", "你好吗"),
    ("knowledge", "用三句话解释什么是递归"),
    ("math", "127×38"),
    ("summary", "总结这段文字：远程办公减少通勤，也让个人时间安排更灵活。"),
    ("file_search", "查找当前目录中的 .txt 文件"),
    ("file_read", "读取 a.txt"),
    ("file_create", "创建 report.txt，内容为 hello"),
    (
        "multi_step",
        "读取 data.csv，把每一行的两个数字相加，并写入 total.txt",
    ),
)


class RecordingAdapter:
    """Transparent adapter wrapper that records every model call."""

    def __init__(self, inner: Any) -> None:
        self.inner = inner
        self.name = getattr(inner, "name", "unknown")
        self.model = getattr(inner, "model", "")
        self.calls: list[dict[str, Any]] = []

    def available(self):
        return self.inner.available()

    def list_models(self):
        return self.inner.list_models()

    def supports_tools(self, model):
        return self.inner.supports_tools(model)

    def unload(self, model):
        return self.inner.unload(model)

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        started = time.perf_counter_ns()
        try:
            reply = self.inner.chat(
                messages, tools=tools, temperature=temperature,
                max_tokens=max_tokens,
            )
        except Exception as exc:
            self.calls.append({
                "model_name": getattr(self.inner, "model", ""),
                "provider": self.name,
                "tools_offered": [
                    ((t.get("function") or {}).get("name") or t.get("name"))
                    for t in (tools or [])
                ],
                "raw_content": "",
                "raw_tool_calls": [],
                "latency_ms": round(
                    (time.perf_counter_ns() - started) / 1_000_000, 3),
                "error": f"{type(exc).__name__}: {exc}",
            })
            raise
        raw = reply.raw if isinstance(reply.raw, dict) else {}
        usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        prompt_tokens = usage.get("prompt_tokens", raw.get("prompt_eval_count"))
        completion_tokens = usage.get(
            "completion_tokens", raw.get("eval_count"))
        self.calls.append({
            "model_name": reply.model or getattr(self.inner, "model", ""),
            "provider": self.name,
            "tools_offered": [
                ((t.get("function") or {}).get("name") or t.get("name"))
                for t in (tools or [])
            ],
            "raw_content": reply.content,
            "raw_tool_calls": [
                {
                    "name": call.name,
                    "arguments": call.arguments,
                    "id": call.id,
                }
                for call in reply.tool_calls
            ],
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "latency_ms": round(
                (time.perf_counter_ns() - started) / 1_000_000, 3),
        })
        return reply


def _seed_workspace(root: Path) -> None:
    workspace = root / "data" / "workspace"
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "a.txt").write_text("alpha", encoding="utf-8")
    (workspace / "data.csv").write_text(
        "left,right\n1,2\n3,4\n", encoding="utf-8")
    for name in ("report.txt", "total.txt"):
        try:
            (workspace / name).unlink()
        except FileNotFoundError:
            pass


def _copy_explicit_config(source: Config, target: Config) -> None:
    for key in DEFAULTS:
        if source.is_explicit(key):
            target.set(key, source.get(key))
    target.set("offline", bool(source.get("offline")))


def run_evaluation(*, output: Path | str | None = None,
                   source_config: Config | None = None,
                   adapter: Any | None = None) -> dict[str, Any]:
    """Run all scenarios and optionally write a JSON report."""
    source = source_config or Config()
    started = time.time()
    with tempfile.TemporaryDirectory(prefix="nexus-eval-") as temp:
        root = Path(temp)
        _seed_workspace(root)
        config = Config(root / "config.json")
        _copy_explicit_config(source, config)
        app = App(root=root, config=config, adapter=adapter)
        recording = RecordingAdapter(app.adapter)
        app.adapter = recording
        app.models = app.models.__class__(recording)
        scenarios: list[dict[str, Any]] = []
        try:
            for name, goal in SCENARIOS:
                _seed_workspace(root)
                recording.calls.clear()
                route = app.task_router.route(goal, app.tools.names())

                # Layer A: the same model with no tool schemas.
                direct_started = time.perf_counter_ns()
                try:
                    direct_reply = recording.chat(
                        [{"role": "user", "content": goal}])
                    direct_result: dict[str, Any] = {
                        "ok": True,
                        "model": direct_reply.model,
                        "content": direct_reply.content,
                        "tool_calls": [
                            {"name": c.name, "arguments": c.arguments}
                            for c in direct_reply.tool_calls
                        ],
                        "latency_ms": round(
                            (time.perf_counter_ns() - direct_started)
                            / 1_000_000, 3),
                    }
                except Exception as exc:
                    direct_result = {
                        "ok": False,
                        "error": f"{type(exc).__name__}: {exc}",
                        "latency_ms": round(
                            (time.perf_counter_ns() - direct_started)
                            / 1_000_000, 3),
                    }
                direct_calls = list(recording.calls)
                recording.calls.clear()

                # Layers B/C/D: the actual product AgentLoop.
                task_id = f"eval-{name}"
                full_started = time.perf_counter_ns()
                result = app.runner.run_sync(goal, task_id=task_id)
                full_latency = round(
                    (time.perf_counter_ns() - full_started) / 1_000_000, 3)
                record = app.store.get_task(task_id) or {}
                calls = list(recording.calls)
                scenarios.append({
                    "name": name,
                    "input": goal,
                    "route": {
                        "mode": route.mode,
                        "reason": route.reason,
                        "tools": list(route.tools),
                    },
                    "A_pure_llm": {
                        "result": direct_result,
                        "model_calls": direct_calls,
                    },
                    "B_tool_decision": {
                        "model_calls": calls,
                        "tools_chosen": [
                            call["name"]
                            for entry in calls
                            for call in entry.get("raw_tool_calls", [])
                        ],
                    },
                    "C_tool_execution": record.get("steps") or [],
                    "D_full_agent": {
                        "status": result.status,
                        "summary": result.summary,
                        "error": result.error,
                        "route": result.route,
                        "provider": result.provider,
                        "model": result.model,
                        "latency_ms": full_latency,
                        "diagnostics": result.diagnostics,
                    },
                })
        finally:
            app.close()

    report = {
        "generated_at": time.time(),
        "duration_ms": round((time.time() - started) * 1000, 1),
        "provider": source.get("model.backend", ""),
        "offline": bool(source.get("offline")),
        "scenarios": scenarios,
        "note": (
            "Layer A calls the model without tools. Layers B/C/D run the real "
            "NEXUS product loop in a temporary workspace."
        ),
    }
    if output:
        target = Path(output)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, default=str),
            encoding="utf-8",
        )
    return report


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(
        prog="nexus-eval-agent",
        description="Run layered model/tool/agent scenarios.",
    )
    parser.add_argument(
        "--output", default="NEXUS-agent-eval.json",
        help="JSON report path (default: NEXUS-agent-eval.json)",
    )
    args = parser.parse_args(argv)
    report = run_evaluation(output=args.output)
    for item in report["scenarios"]:
        full = item["D_full_agent"]
        print(f"{item['name']:<12} route={item['route']['mode']:<9} "
              f"status={full['status']:<10} {full['latency_ms']}ms")
    print(f"report: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
