# Quick Start

## 1. Start a local model

```bash
ollama pull qwen2.5:1.5b
ollama list
```

NEXUS can also be configured for an OpenAI-compatible endpoint, but Ollama is
the simplest offline setup.

## 2. Launch the native application

```bash
nexus
```

The Tk desktop window is the primary interface. It contains:

```text
工作台 / 协作 / 任务 / 模型 / 工具 / 文件 / SSH / 设置 / 日志
```

No website is required.

## 3. Basic examples

Chat and identity:

```text
你叫什么
你好吗
```

Deterministic arithmetic:

```text
127×38
```

Direct text work:

```text
总结这段文字：远程办公减少通勤，也提升时间安排灵活性。
```

Workspace files:

```text
读取 a.txt
把 data.csv 每行求和并写入 total.txt
```

Multi-agent collaboration:

```bash
nexus team "评估本地优先 Agent 部署的安全边界和落地风险"
```

Or open the desktop **协作** page, choose researcher/engineer/reviewer and run
the goal.

## 4. Verify the installation

```bash
nexus doctor
nexus eval-agent --output NEXUS-agent-eval.json
```

The evaluation report separates:

1. Pure model output.
2. Offered and selected tools.
3. Tool arguments and execution results.
4. Final Agent result, latency and model metadata.

## 5. Optional browser console

The browser UI is only for explicit LAN/mobile access:

```bash
nexus web --open
```

It binds to loopback by default and requires a generated access token.
