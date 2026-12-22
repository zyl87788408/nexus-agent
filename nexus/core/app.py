"""Application composition root.

Wires the layers together in one place so the UI, the CLI and the tests all
build the same object graph. Nothing here contains agent logic; it is only the
question of "what talks to what".
"""

from __future__ import annotations

import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from nexus import __version__
from nexus.core import net_guard
from nexus.core.config import DEFAULTS, Config
from nexus.core.i18n import Translator
from nexus.core.paths import Paths, paths as default_paths
from nexus.hardware.detect import (
    HardwareReport,
    detect,
    model_budget_mb,
    recommended_settings,
    warnings_for,
)
from nexus.memory.store import Store
from nexus.model.adapter import ModelAdapter, ModelUnavailable
from nexus.model.manager import ModelManager
from nexus.model.ollama import OllamaAdapter
from nexus.model.openai import OpenAICompatibleAdapter
from nexus.orchestration.coordinator import Coordinator
from nexus.planning.planner import Plan, Planner
from nexus.planning.replanner import Replanner
from nexus.runtime.agent_loop import AgentLoop
from nexus.runtime.task_router import TaskRouter
from nexus.runtime.task_runner import TaskRunner
from nexus.security.audit import AuditLog
from nexus.security.policy import Confirmer, Permissions, Scope
from nexus.ssh.manager import SSHManager
from nexus.tools.builtin.files import build_registry
from nexus.tools.registry import ToolRegistry, ToolSpec
from nexus.tools.sandbox import Sandbox


@dataclass
class AppState:
    version: str = __version__
    offline: bool = True
    model: str = ""
    provider: str = ""
    model_available: bool = False
    hardware: dict[str, Any] = field(default_factory=dict)
    permissions: list[str] = field(default_factory=list)
    workspace: str = ""
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version, "offline": self.offline,
            "model": self.model, "provider": self.provider,
            "model_available": self.model_available,
            "hardware": self.hardware, "permissions": self.permissions,
            "workspace": self.workspace, "warnings": self.warnings,
        }


class App:
    """Owns every long-lived object; one instance per running NEXUS."""

    def __init__(self, root: Path | None = None, *, config: Config | None = None,
                 adapter: ModelAdapter | None = None,
                 confirm_callback: Callable[[str, str], bool] | None = None,
                 ensure_layout: bool = True) -> None:
        self.paths: Paths = default_paths() if root is None else Paths(root)
        if ensure_layout:
            self.paths.data.mkdir(parents=True, exist_ok=True)

        self.config = config or Config(self.paths.config_file)
        self.offline = bool(self.config.get("offline"))
        net_guard.set_offline(self.offline)
        net_guard.install_socket_guard()
        self._availability_cache: tuple[float, bool] = (0.0, False)
        self._availability_ttl = 5.0

        self.hardware: HardwareReport = detect(self.paths.workspace)
        self._apply_hardware_defaults()

        self.adapter: ModelAdapter = adapter or self._build_adapter()
        self.models = ModelManager(self.adapter)
        self.store = Store(self.paths.db_file)
        self.audit = AuditLog(self.paths.logs / "audit.jsonl")
        self.ssh = SSHManager(
            self.paths.data / "ssh",
            offline_check=lambda: self.offline,
            audit=self.audit,
        )

        self.sandbox = Sandbox(
            self.paths.workspace,
            allow_shell=bool(self.config.get("tools.shell_enabled")),
            write_scope=str(self.config.get("security.write_scope")),
        )
        self.translator = Translator(self.config.get("ui.language"))
        self.permissions = Permissions(set())
        self._apply_scopes()
        self.confirmer = Confirmer(
            callback=confirm_callback,
            auto_deny=bool(self.config.get("tools.confirm_dangerous")),
        )
        self.tools: ToolRegistry = self._build_tools()
        self.task_router = TaskRouter(
            remote_ready=self.ssh.has_connected_agent_servers)
        self.runner = TaskRunner(self._loop, self.store)
        self.runner.mark_interrupted()
        self._lock = threading.Lock()
        self._startup_warnings = warnings_for(
            self.hardware,
            reserve_mb=int(self.config.get("hardware.reserve_mb")),
            language=str(self.config.get("ui.language")),
        )

    # ------------------------------------------------------------- factories
    def _build_adapter(self) -> ModelAdapter:
        if self.config.get("model.backend") == "openai":
            return OpenAICompatibleAdapter(
                base_url=str(self.config.get("model.base_url")),
                model=str(self.config.get("model.name") or ""),
                api_key_env=str(self.config.get("model.api_key_env")),
                timeout=float(self.config.get("model.timeout")),
            )
        adapter = OllamaAdapter(
            host=self.config.get("model.host"),
            model=self.config.get("model.name") or "",
            timeout=float(self.config.get("model.timeout")),
        )
        if not adapter.model:
            try:
                chosen = ModelManager(adapter).recommend(
                    model_budget_mb(
                        self.hardware,
                        reserve_mb=int(self.config.get("hardware.reserve_mb")),
                    ))
                if chosen:
                    adapter.model = chosen
            except ModelUnavailable:
                pass
        return adapter

    def _rebuild_adapter(self) -> None:
        """Apply a provider/endpoint change to live calls."""
        self.adapter = self._build_adapter()
        self.models = ModelManager(self.adapter)
        self._availability_cache = (0.0, False)

    def model_available(self) -> bool:
        """Cached liveness probe; status polling must not bill cloud APIs."""
        now = time.monotonic()
        stamp, value = self._availability_cache
        if now - stamp < self._availability_ttl:
            return value
        try:
            value = bool(self.adapter.available())
        except Exception:
            value = False
        self._availability_cache = (now, value)
        return value

    def model_diagnostic(self) -> str:
        """Explain why a goal that needs a model cannot run right now.

        The UI calls this only when the user opens the model centre or starts
        a model-backed task. Polling this path would repeatedly hit the local
        engine, so it is deliberately separate from :meth:`model_available`.
        """
        if self.model_available():
            return ""
        provider = getattr(self.adapter, "name", "")
        if provider == "openai":
            base_url = str(getattr(self.adapter, "base_url", ""))
            if self.offline and not net_guard.is_loopback(
                    base_url, resolve=False):
                return ("当前为离线模式，云端模型不会连接。需要云模型时请先切换"
                        "到在线模式；NEXUS 不会自动联网。")
            key_name = getattr(self.adapter, "api_key_env", "")
            if key_name and not getattr(self.adapter, "api_key", ""):
                return f"没有设置 API Key 环境变量 {key_name}。"
            return ("OpenAI-compatible 服务不可达，或当前选择的模型不在服务"
                    "返回的模型列表中。")

        try:
            installed = self.adapter.list_models()
        except Exception as exc:
            return ("本地 Ollama 引擎未启动或不可达。请先安装并启动 Ollama，"
                    f"然后点击“启动本地引擎”。详情：{exc}")
        names = [item.name for item in installed]
        if not names:
            return ("Ollama 已运行，但还没有本地模型。请先联网，在终端运行"
                    " `ollama pull qwen2.5:0.5b`，再回到模型中心选择它。")
        selected = self.models.active()
        if not selected:
            return "尚未选择模型。请从模型中心选择一个已安装且支持工具的模型。"
        if selected not in names:
            return (f"配置的模型 {selected} 未安装。请从模型中心选择已安装模型，"
                    "或先用 Ollama 下载该模型。")
        return "模型引擎暂时不可用，请稍后重试。"

    def start_model_engine(self) -> dict[str, Any]:
        """Start an installed Ollama in the background on explicit request."""
        if getattr(self.adapter, "name", "") != "ollama":
            raise ModelUnavailable(
                "only the local Ollama engine can be started from NEXUS")
        from nexus.packaging.installer import launch_engine

        result = launch_engine()
        self._availability_cache = (0.0, False)
        return result.to_dict()

    def _apply_scopes(self) -> None:
        """Derive the whole grant set from settings, in one place.

        Scopes and sandbox flags must never disagree: a scope that is granted
        while the sandbox refuses the call makes `nexus tools` claim a power
        the agent does not have, and a scope dropped by a temporary read-only
        mode has to come back when that mode is turned off.
        """
        desired = {Scope.READ, Scope.COMPUTE}
        if not self.sandbox.read_only:
            desired.add(Scope.WRITE)
            if self.sandbox.allow_shell:
                desired.add(Scope.SHELL)
        if self.ssh.has_agent_servers():
            desired.add(Scope.NETWORK)
        for scope in Scope:
            granted = self.permissions.allows(scope)
            if scope in desired and not granted:
                self.permissions.grant(scope)
            elif scope not in desired and granted:
                self.permissions.revoke(scope)

    def _build_tools(self) -> ToolRegistry:
        registry = build_registry(
            self.sandbox,
            permissions=self.permissions,
            confirmer=self.confirmer,
            audit=self.audit,
            shell_enabled=bool(self.config.get("tools.shell_enabled")),
        )
        if self.ssh.available:
            connected = self.ssh.connected_agent_servers()
            server_hint = ""
            if connected:
                server_hint = " Currently connected: " + ", ".join(
                    f"{item['name']} [server_id={item['id']}]"
                    for item in connected
                ) + "."
            registry.register(ToolSpec(
                name="ssh_exec",
                description=(
                    "Run one command through the user's connected SSH "
                    "server. Use this for server diagnostics or remote "
                    "operations. Omit server_id when exactly one server is "
                    "connected; NEXUS selects it automatically. Every call "
                    "requires the user's confirmation, and shell chaining or "
                    "redirection is rejected." + server_hint
                ),
                scope=Scope.NETWORK,
                dangerous=True,
                parameters={
                    "type": "object",
                    "properties": {
                        "server_id": {
                            "type": "string",
                            "description": (
                                "Optional when one server is connected."),
                        },
                        "command": {
                            "type": "string",
                            "description": "One non-chained remote command.",
                        },
                    },
                    "required": ["command"],
                },
                handler=self.ssh.agent_exec,
            ))
            registry.register(ToolSpec(
                name="ssh_status",
                description=(
                    "Read the real hostname, uptime/load, CPU, memory, disk "
                    "and top processes from the connected agent-authorized "
                    "SSH server. Use this for server health checks; omit "
                    "server_id when exactly one server is connected."
                ),
                scope=Scope.NETWORK,
                parameters={
                    "type": "object",
                    "properties": {
                        "server_id": {
                            "type": "string",
                            "description": (
                                "Optional for a single connected "
                                "authorized server."),
                        },
                    },
                    "required": [],
                },
                handler=self.ssh.agent_status,
            ))
            registry.register(ToolSpec(
                name="ssh_find_path",
                description=(
                    "Search common directories on the connected "
                    "agent-authorized SSH server for a name and return the "
                    "real matching paths. Use this for questions such as "
                    "'where is nexus installed?'."
                ),
                scope=Scope.NETWORK,
                parameters={
                    "type": "object",
                    "properties": {
                        "pattern": {
                            "type": "string",
                            "description": (
                                "Plain name fragment such as nexus."),
                        },
                        "server_id": {
                            "type": "string",
                            "description": (
                                "Optional for a single connected "
                                "authorized server."),
                        },
                    },
                    "required": ["pattern"],
                },
                handler=self.ssh.agent_find_path,
            ))
        return registry

    def refresh_ssh_permissions(self) -> None:
        """Apply the network scope when an SSH server grants agent access."""
        self._apply_scopes()
        # The SSH schema names the currently connected server and whether it
        # is usable. Rebuilding keeps that context accurate after connect,
        # disconnect and server deletion.
        self.tools = self._build_tools()

    def _loop(self) -> AgentLoop:
        return AgentLoop(
            self.adapter,
            self.tools,
            max_steps=int(self.config.get("agent.max_steps")),
            max_tool_calls=int(self.config.get("agent.max_tool_calls")),
            repeat_limit=int(self.config.get("agent.repeat_limit")),
            temperature=float(self.config.get("model.temperature")),
            context_limit=int(self.config.get("model.context_limit")),
            replanner=self.replanner(),
            max_replans=int(self.config.get("agent.max_replans")),
            max_retries=int(self.config.get("agent.max_retries")),
            max_empty_retries=int(self.config.get("agent.max_empty_retries")),
            max_lie_retries=int(self.config.get("agent.max_lie_retries")),
            memory=self.store if self.config.get("agent.use_memory") else None,
            memory_limit=int(self.config.get("agent.memory_limit")),
            task_router=self.task_router,
        )

    def _apply_hardware_defaults(self) -> None:
        if not self.config.get("hardware.auto_select"):
            return
        for key, value in recommended_settings(
                self.hardware,
                reserve_mb=int(self.config.get("hardware.reserve_mb")),
        ).items():
            if key in ("hardware.tier", "model.budget_mb"):
                continue
            # Only fill in what the user has not chosen. Comparing against the
            # default value is not enough: deliberately setting a key back to
            # its default would otherwise be overwritten by the hardware tier.
            if not self.config.is_explicit(key):
                self.config._values[key] = value

    # -------------------------------------------------------------- runtime
    @property
    def workspace(self) -> Path:
        return self.paths.workspace

    def plan_for(self, goal: str) -> Plan | None:
        """A plan to hand the agent, or None when planning is off.

        A plan is advisory: an unreachable engine or a model that answers with
        prose returns None and the task runs unplanned, which is no worse than
        the behaviour before plans were used at all.
        """
        if not self.config.get("agent.plan_first"):
            return None
        route = self.task_router.route(goal, self.tools.names())
        if not route.use_planner:
            return None
        try:
            plan = self.planner().make_plan(goal, list(route.tools))
        except Exception:
            return None
        return plan if plan.ok else None

    def planner(self) -> Planner:
        return Planner(self.adapter,
                       max_steps=max(2, int(self.config.get("agent.max_steps")) // 2))

    def replanner(self) -> Replanner:
        return Replanner(self.adapter,
                         max_steps=max(2, int(self.config.get("agent.max_steps")) // 2))

    def state(self) -> AppState:
        available = self.model_available()
        return AppState(
            version=__version__,
            offline=self.offline,
            model=getattr(self.adapter, "model", ""),
            provider=getattr(self.adapter, "name", ""),
            model_available=available,
            hardware=self.hardware.to_dict(),
            permissions=self.permissions.as_list(),
            workspace=str(self.workspace),
            warnings=list(self._startup_warnings),
        )

    def run_team(self, goal: str, agents: list[str] | None = None) -> dict[str, Any]:
        """Run bounded specialist collaboration and persist the team result."""
        goal = (goal or "").strip()
        if not goal:
            raise ValueError("a team goal is required")
        chosen = list(agents or ("researcher", "engineer", "reviewer"))
        if self.hardware.ram_total_mb and self.hardware.ram_total_mb < 6000:
            parallel = 1
        else:
            parallel = min(3, max(1, self.hardware.cpu_count or 1), len(chosen))

        def chat(messages: list[dict[str, Any]]) -> str:
            reply = self.adapter.chat(
                messages, temperature=float(self.config.get("model.temperature")))
            if not reply.content:
                raise ModelUnavailable("specialist returned an empty response")
            return reply.content

        started = time.monotonic()
        result = Coordinator(chat, max_parallel=parallel).run(goal, chosen)
        payload = result.to_dict()
        payload.update({
            "model": getattr(self.adapter, "model", ""),
            "provider": getattr(self.adapter, "name", ""),
            "parallelism": parallel,
            "elapsed_ms": round((time.monotonic() - started) * 1000, 1),
        })
        task_id = f"team-{uuid.uuid4().hex[:10]}"
        steps = [
            {
                "index": index,
                "tool": task.agent,
                "arguments": {"goal": goal},
                "ok": task.ok,
                "output": task.result,
                "error": task.error,
                "denied": False,
            }
            for index, task in enumerate(result.subtasks, start=1)
        ]
        self.store.save_task(
            task_id, goal=goal,
            status="completed" if payload["ok"] else "failed",
            summary=payload["summary"],
            error="" if payload["ok"] else payload["summary"],
            steps=steps,
        )
        self.audit.record(
            "team_run", task_id=task_id, agents=chosen,
            ok=bool(payload["ok"]), conflicts=payload["conflicts"],
            parallelism=parallel)
        payload["task_id"] = task_id
        return payload

    def set_offline(self, offline: bool) -> None:
        with self._lock:
            self.offline = bool(offline)
            self.config.set("offline", bool(offline))
            net_guard.set_offline(bool(offline))
            self.config.save()
            self._availability_cache = (0.0, False)

    def set_setting(self, key: str, value: Any) -> None:
        """Change one setting and persist it, re-applying what it controls."""
        # Two settings have their own path: they must change live behaviour,
        # not just a stored value. Setting the key alone would leave the
        # network guard enforcing the old mode, or the adapter on the old
        # model while the file claims otherwise.
        if key == "offline":
            self.set_offline(_coerce(key, value))
            return
        if key == "model.name":
            # Raises for a model that is not installed, the same check
            # `nexus models --use` applies.
            self.set_model(str(_coerce(key, value)))
            return
        if key in {
            "model.backend", "model.host", "model.base_url",
            "model.api_key_env", "model.timeout",
        }:
            self.config.set(key, _coerce(key, value))
            self.config.save()
            self._rebuild_adapter()
            return
        self.config.set(key, _coerce(key, value))
        if key == "security.write_scope":
            self.sandbox.write_scope = self.config.get(key)
            self._apply_scopes()
        elif key == "tools.shell_enabled":
            self.sandbox.allow_shell = bool(self.config.get(key))
            self._apply_scopes()
            # The registry is built from the flag, so a toggle at runtime must
            # rebuild it; editing the config and restarting is not the only
            # way a setting is meant to work.
            self.tools = self._build_tools()
        elif key == "tools.confirm_dangerous":
            # The confirmer reads auto_deny on every prompt, so a toggle has to
            # reach it: otherwise setting the flag to false still refuses the
            # action, and setting it to true still auto-approves.
            self.confirmer.auto_deny = bool(self.config.get(key))
        elif key == "ui.language":
            self.translator = Translator(self.config.get(key))
        elif key == "model.host":
            self.adapter.host = self.config.get(key)
        elif key == "model.timeout":
            # The adapter stores it on itself and passes it to every chat call,
            # so a changed timeout only counts if it is pushed down.
            self.adapter.timeout = float(self.config.get(key))
        self.config.save()

    def set_model(self, name: str) -> None:
        self.models.select(name)
        self.config.set("model.name", name)
        self.config.save()
        self._availability_cache = (0.0, False)

    def model_supports_tools(self, name: str | None = None) -> bool:
        """Whether the engine says this model can emit tool calls.

        A model without tool support cannot drive the agent at all: every turn
        becomes prose and the task stalls. The UI and CLI ask before switching
        so the user finds out immediately instead of watching a dead run.
        """
        try:
            return bool(self.adapter.supports_tools(name or self.models.active()))
        except Exception:
            return False

    def remember(self, content: str, tags: list[str] | None = None) -> str:
        return self.store.add_memory(content, tags=tags)

    def recall(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        return self.store.search_memory(query, limit=limit)

    def memories(self, limit: int = 20) -> list[dict[str, Any]]:
        """What the agent remembers, newest first.

        Memory is written automatically after tasks, so the user needs a way
        to read and remove it: an offline agent holding unseen notes about
        their machine is a privacy problem, not a feature.
        """
        return self.store.recent_memory(limit)

    def forget(self, memory_id: str) -> bool:
        return self.store.forget(memory_id)

    def close(self, timeout: float = 10.0) -> None:
        """Stop running tasks, then close the store they are still writing to.

        Cancelling only raises a flag; the worker joins its model call and
        then records the final status. Closing the database right after the
        cancel used to make that write fail, so quitting during a task left a
        traceback on the console and the task stuck as "running".
        """
        for task_id in list(self.runner.active()):
            self.runner.cancel(task_id)
            self.runner.wait(task_id, timeout)
        if self.runner.active():
            # A model call still in flight cannot be interrupted, and its
            # worker records the outcome when it returns. Closing the
            # connection underneath it would raise inside that worker, so the
            # connection is left open: every write it made is already
            # committed (synchronous=FULL) and process exit releases the file.
            net_guard.uninstall_socket_guard()
            return
        self.ssh.disconnect_all()
        self.store.close()
        net_guard.uninstall_socket_guard()


def _coerce(key: str, value: Any) -> Any:
    """Turn a command-line string into the type the setting expects."""
    expected = type(DEFAULTS[key])
    if isinstance(value, expected) and not (
            expected is float and isinstance(value, int)):
        return value
    if expected is bool:
        if isinstance(value, str):
            lowered = value.strip().lower()
            if lowered in ("1", "true", "yes", "on"):
                return True
            if lowered in ("0", "false", "no", "off"):
                return False
            raise ValueError(f"{key} expects true or false, got {value!r}")
        return bool(value)
    if expected is int:
        try:
            return int(str(value).strip())
        except ValueError:
            raise ValueError(f"{key} expects a whole number, got {value!r}") from None
    if expected is float:
        try:
            return float(str(value).strip())
        except ValueError:
            raise ValueError(f"{key} expects a number, got {value!r}") from None
    return str(value)
