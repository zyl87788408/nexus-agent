# Architecture

## Design goal

NEXUS Agent Runtime is a local-first execution layer. It is not only a model
proxy: it owns task routing, bounded agent execution, tool permissions,
multi-agent coordination, persistence, desktop UI and optional SSH control.

## Layers

| Layer | Modules | Responsibility |
| --- | --- | --- |
| Composition | `nexus/core/app.py` | Wires configuration, model, tools, memory, runner, UI and SSH |
| Configuration | `nexus/core/config.py`, `paths.py` | Validated settings and user-local data paths |
| Egress control | `nexus/core/net_guard.py` | Single outbound policy and socket guard |
| Models | `nexus/model/` | `ModelAdapter`, Ollama, OpenAI-compatible and wire-tool parsing |
| Routing | `nexus/runtime/task_router.py` | Select direct answer, calculation, file or Agent path before exposing tools |
| Agent loop | `nexus/runtime/agent_loop.py` | Tool calls, budgets, repeats, plans, claim checks and final result |
| Multi-agent | `nexus/agents/`, `nexus/orchestration/` | Specialist profiles, bounded concurrency, merge and conflicts |
| Persistence | `nexus/runtime/task_runner.py`, `nexus/memory/store.py` | Task ledger, checkpoints, recovery and SQLite memory |
| Tools | `nexus/tools/` | Registry, permission/confirmation gate and workspace sandbox |
| Security | `nexus/security/` | Scopes, confirmation and audit |
| SSH | `nexus/ssh/` | Encrypted credentials, pinned host keys, commands and SFTP |
| UI | `nexus/ui/` | Native Tk desktop, optional browser control plane, model picker |
| Evaluation | `nexus/evaluation/` | Four-layer reproducible model/agent report |

## Execution flow

```mermaid
flowchart LR
    U[User goal] --> R[Task router]
    R -->|chat / text| D[Direct model answer]
    R -->|pure arithmetic| C[Deterministic calculate]
    R -->|file task| F[Scoped file tools]
    R -->|complex / SSH| P[Planner and Agent loop]
    D --> A[RunResult]
    C --> A
    F --> A
    P --> A
    A --> T[Task ledger + audit]
```

## Multi-agent flow

```mermaid
flowchart LR
    G[Shared goal] --> C[Coordinator]
    C --> R[Researcher]
    C --> E[Engineer]
    C --> V[Reviewer]
    R --> M[Merge]
    E --> M
    V --> M
    M --> X[Conflict detection]
    X --> P[Persist task + audit]
```

Parallelism is capped by hardware (one worker on machines below 6 GB RAM, at
most three otherwise). One specialist failure is isolated; it does not erase
successful outputs.

## Offline boundary

All intentional HTTP access goes through `nexus/core/net_guard.py`. The module
also patches socket connection, UDP send, and sendmsg entry points. In offline
mode:

- loopback model servers remain reachable;
- non-loopback HTTP and direct socket connections are refused;
- cloud providers and SSH are refused;
- shell execution is refused on platforms that cannot provide a network-
  isolated subprocess.

## Storage and recovery

The task ledger and memory live in SQLite. Task checkpoints identify the owning
process; interrupted tasks are marked on startup and can be resumed with saved
step history. Audit records are append-only JSONL. No database migration is
needed for the 2.0.0 consolidation.

## Optional browser control plane

The optional browser UI is implemented with the standard-library HTTP server
and requires a per-install token. It shares the same `App` objects and data
paths as the desktop UI. It is not the default runtime entry.
