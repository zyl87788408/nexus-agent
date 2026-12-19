# Usage

## Interfaces

NEXUS provides three interfaces over the same runtime:

1. **Native desktop** — default and recommended for offline use.
2. **CLI** — scripting, diagnostics and automation.
3. **Optional browser console** — explicit LAN/mobile access only.

## Native desktop views

| View | Function |
| --- | --- |
| 工作台 | Goal composer, model run, step list and activity log |
| 协作 | Researcher/engineer/reviewer collaboration with merged output |
| 任务 | Persistent task ledger, cancel/resume controls |
| 模型 | Installed models, selection, hardware picker and pull |
| 工具 | Effective tool permissions and dangerous-action flags |
| 文件 | Workspace browse/open/save/import/export/delete |
| SSH | Encrypted server profiles, host-key trust, command and SFTP |
| 设置 | Live configuration for model, agent, security and UI |
| 日志 | Runtime status and append-only audit trail |

## Task routing

Requests are routed before tool schemas are exposed:

- Ordinary conversation gets no tools.
- Numeric expressions use the deterministic calculator.
- Supplied text can be summarized/rewritten without a file path.
- File requests expose only file/calculation tools.
- Explicit SSH work exposes the authorized SSH tool route.
- Complex work can use planning and replanning.

## CLI reference

```bash
nexus                         # native desktop
nexus run "goal"              # run one task
nexus plan "goal"             # show a plan
nexus team "goal"             # bounded multi-agent collaboration
nexus tasks                   # task ledger
nexus tasks --resume <id>     # resume an interrupted task
nexus models                  # installed models
nexus models --use <name>     # select a model
nexus models --pull <name>    # download through Ollama
nexus tools                   # effective tool permissions
nexus audit --limit 50        # persisted audit entries
nexus doctor                  # installation/model status
nexus check                   # environment report
nexus verify                  # offline acceptance checks
nexus eval-agent              # layered model/tool/agent evaluation
```

## Model providers

Ollama is the default:

```bash
nexus config set model.backend ollama
nexus config set model.host http://127.0.0.1:11434
```

OpenAI-compatible endpoints:

```bash
nexus config set model.backend openai
nexus config set model.base_url https://api.openai.com/v1
nexus config set model.api_key_env NEXUS_CLOUD_API_KEY
nexus models --use <model-id>
```

The environment variable contains the credential; the config file contains
only its variable name.

## SSH

Install the optional extra:

```bash
python -m pip install -e ".[ssh]"
```

In the desktop SSH view:

1. Enter host, port, user and password/key.
2. Set the remote root directory.
3. Enable Agent access only with explicit allowed command prefixes.
4. Save, then connect. The first connection displays a host-key fingerprint
   that must be explicitly trusted.

Agent SSH execution also requires dangerous-tool confirmation. Shell chaining
and redirection are rejected for Agent commands. The browser console is not
required for any of this.

## Browser console (optional)

```bash
nexus web --open
```

For non-loopback access use TLS:

```bash
nexus web --host 0.0.0.0 --tls-cert cert.pem --tls-key key.pem
```

The access token is delivered in the URL fragment and sent to the server only
in the `X-Nexus-Token` header.

## Data locations

Default per-user data contains:

- configuration
- SQLite task/memory database
- workspace files
- audit JSONL
- encrypted SSH vault

The path is shown by `nexus doctor` and in the desktop footer.
