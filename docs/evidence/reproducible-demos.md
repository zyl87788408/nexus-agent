# Reproducible Demos

These commands run against a configured local model in the desktop runtime.

## Deterministic arithmetic

```bash
nexus run "127×38"
```

Expected: `4826`, produced by `calculate` rather than a model guess.

## Direct text summary

```bash
nexus run "总结这段文字：远程办公减少通勤，也提升时间安排灵活性。"
```

Expected: a direct summary; the request receives no file/calculate tool schemas.

## Workspace file task

Place `a.txt` in the configured workspace, then:

```bash
nexus run "读取 a.txt"
```

Expected: a `read_file` step followed by the final summary.

## Multi-agent collaboration

```bash
nexus team "评估本地优先 Agent 部署的安全边界和落地风险"
```

The coordinator runs the selected specialist profiles with bounded concurrency.
The result includes per-agent subtasks, merged output, conflicts (if any) and a
persisted task id.

## Layered evaluation

```bash
nexus eval-agent --output NEXUS-agent-eval.json
```

The JSON report records for every scenario:

- actual model/provider;
- raw model content and tool calls;
- tools offered by the runtime;
- chosen tools and arguments;
- tool execution results;
- final Agent status and latency;
- available token counters.

The report uses a temporary workspace and does not modify the user's files.
