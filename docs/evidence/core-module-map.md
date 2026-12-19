# Core Module Map

| Runtime capability | Code location |
| --- | --- |
| Composition root | `nexus/core/app.py` |
| Validated configuration | `nexus/core/config.py` |
| Portable/user data paths | `nexus/core/paths.py` |
| Offline network policy and socket guard | `nexus/core/net_guard.py` |
| Model adapter contract | `nexus/model/adapter.py` |
| Ollama adapter | `nexus/model/ollama.py` |
| OpenAI-compatible adapter | `nexus/model/openai.py` |
| Shared tool-call wire parser | `nexus/model/wire.py` |
| Task routing before tool exposure | `nexus/runtime/task_router.py` |
| Agent loop, budget and claims | `nexus/runtime/agent_loop.py` |
| Persistence, cancel and resume | `nexus/runtime/task_runner.py` |
| Multi-agent profiles | `nexus/agents/base.py` |
| Bounded coordination and conflicts | `nexus/orchestration/coordinator.py` |
| Sandboxed tools | `nexus/tools/registry.py`, `nexus/tools/builtin/files.py` |
| Path confinement | `nexus/tools/sandbox.py` |
| Permission/confirmation scopes | `nexus/security/policy.py` |
| Append-only audit log | `nexus/security/audit.py` |
| SQLite task/memory store | `nexus/memory/store.py` |
| Native desktop | `nexus/ui/desktop.py`, `nexus/ui/controller.py`, `nexus/ui/viewmodel.py` |
| Optional browser console | `nexus/ui/web.py`, `nexus/ui/web_assets/` |
| SSH vault, host key, command policy, SFTP | `nexus/ssh/manager.py` |
| Layered evaluation harness | `nexus/evaluation/layers.py` |

Primary offline guarantee:

```text
nexus/core/net_guard.py
```

Model output never directly executes a tool. `AgentLoop` validates the named
tool against the registry and routed allowlist; `ToolRegistry` applies scope
and confirmation before the handler runs.
