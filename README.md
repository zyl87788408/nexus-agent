# NEXUS Agent Runtime

**Local-first multi-agent runtime and execution framework.**

NEXUS runs on a user's computer, routes work between direct model responses and
deterministic tools, coordinates specialist agents with bounded concurrency, and
persists tasks, memory and audit records locally. The primary interface is an
offline native desktop application. A browser control plane is optional.

Version: **2.0.6** · License: **MIT**

## Core capabilities

| Area | Implemented behaviour |
| --- | --- |
| Native desktop | Workbench, multi-agent coordination, tasks, models, tools, files, SSH, settings and logs in one Tk desktop window |
| Task routing | Chat stays tool-free; arithmetic is deterministic; text transforms use supplied text; file and SSH work receive scoped tools |
| Agent loop | Step budget, repeat detection, plan/replan, claim verification, task persistence, cancellation and crash recovery |
| Multi-agent | Researcher, engineer and reviewer specialists; bounded parallelism; failure isolation; verdict conflict detection |
| Model adapters | Ollama and OpenAI-compatible endpoints through one `ModelAdapter` contract |
| Memory | Local SQLite with full-text search |
| Tools and security | Sandboxed workspace, permission scopes, dangerous-action confirmation and JSONL audit log |
| SSH | Optional Paramiko backend: password/key auth, host-key pinning, command policy, SFTP and audit |
| Offline guarantee | Non-loopback sockets are blocked in offline mode through one network gate and a socket-level guard |
| Evaluation | Repeatable layered model/tool/execution/agent harness |

## Quick start

1. Install Ollama and pull a model:

   ```bash
   ollama pull qwen2.5:1.5b
   ```

2. Install NEXUS Agent Runtime:

   ```bash
   python -m pip install -e ".[ssh]"
   nexus doctor
   ```

3. Launch the native desktop application:

   ```bash
   nexus
   ```

Windows users can install the packaged release described in
[INSTALL.md](INSTALL.md).

## Example usage

```bash
nexus run "127×38"
nexus run "总结这段文字：远程办公减少通勤，也提升时间安排灵活性。"
nexus run "读取 a.txt"
nexus team "对比本地优先部署与纯云端方案的风险并给出建议"
nexus eval-agent --output NEXUS-agent-eval.json
```

The native desktop app is the default product interface. `nexus web` starts an
optional authenticated browser console for explicit LAN/mobile access; it is
not required for normal offline use.

## Architecture

```text
Native desktop / optional browser / CLI
                │
          App composition root
                │
        Task router + Coordinator
       /            │             \
Model adapters   Tool registry   Task ledger + audit
       │            │             │
Ollama/OpenAI   Scoped tools   SQLite storage/checkpoints
                  /   \
             Workspace  SSH (optional)
```

See [ARCHITECTURE.md](ARCHITECTURE.md) for module-level detail and
[docs/evidence/](docs/evidence/) for reproducible verification material.

## Documentation

- [INSTALL.md](INSTALL.md) — installation, packaging and troubleshooting
- [QUICKSTART.md](QUICKSTART.md) — first run and representative tasks
- [USAGE.md](USAGE.md) — CLI, desktop, models, SSH and settings
- [ARCHITECTURE.md](ARCHITECTURE.md) — execution layers and data flow
- [TESTING.md](TESTING.md) — commands, environment and test coverage
- [SECURITY.md](SECURITY.md) — security model and limitations
- [CHANGELOG.md](CHANGELOG.md) — release history

## Known boundaries

- Ollama and model weights are not bundled; users install and choose them.
- Cloud providers and SSH require explicit online mode. Offline mode blocks
  these connections.
- The Windows installer is currently unsigned. SmartScreen may show an
  unknown-publisher warning.
- This repository does not claim independent third-party certification.

## License

MIT. See [LICENSE](LICENSE).
