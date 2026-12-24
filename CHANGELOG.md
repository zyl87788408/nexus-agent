# Changelog

## 2.0.6 — Complete SSH status in the execution trace

- Stop truncating structured tool output in the desktop and browser execution
  traces. The previous 220/240-character one-line cut hid everything after the
  opening sentence of an SSH status result.
- Decode the tool's JSON response for display and show its real multiline
  `summary`, including hostname, uptime/load, memory, disk and process sections.
- Keep a bounded 8000-character display fallback for unusually large tool
  output while retaining the complete record in the saved task.
- Add desktop and browser UI regressions for the exact SSH status response.

## 2.0.5 — Reliable SSH connection checks

- Route natural-language SSH connection questions, including Chinese wording
  without spaces and English status checks, directly to the read-only
  `ssh_status` tool. The model is not asked to guess whether a server is
  connected or to run a shell command just to answer.
- Keep conceptual questions such as “explain how a server connection works”
  in ordinary chat, and preserve explicit remote command execution.
- Report a command timeout as a live SSH session whose remote command did not
  return, instead of misleadingly saying the server cannot be reached.
- Add regression coverage for connected and disconnected routing, real
  Paramiko command timeouts, and the full App/SSH/Agent question path.

## 2.0.4 — Verified SSH Agent execution

- Add deterministic, read-only SSH status and path lookup tools. Queries such
  as checking CPU, memory, disk and running state no longer spend a model turn
  or allow a model to invent percentages.
- Restrict SSH task routing to SSH tools plus `finish`. A model cannot complete
  a remote task until a real SSH tool succeeds, and final summaries are taken
  from the actual remote output.
- Simplify connection to a single “save and connect” flow with visible
  password input, an optional hide button and collapsed advanced settings.
- Enable connected servers with a read-only command allowlist instead of `*`;
  dangerous commands and shell chaining remain blocked.
- Preserve the 2.0.3 command centre, model diagnostics, local engine launch
  and `signed by zyl`.

## 2.0.3 — Agent SSH bridge and signed command centre

- Make connected SSH servers immediately usable by the Agent. A single live
  server no longer requires the model to know an opaque server ID, and the
  Agent tool advertises the currently connected endpoint.
- Auto-enable Agent access when connecting a server saved by an older version.
  Every Agent remote command still requires explicit confirmation, and shell
  chaining/redirection remains blocked.
- Route operational questions such as “看看内存和磁盘” to the connected SSH
  server without keyword-specific prompt hacks, while ordinary chat stays
  tool-free.
- Simplify the SSH form to host, port, username, authentication and credential.
  Manual terminal and remote files moved to a secondary premium-styled tab.
- Redesign the native desktop as an Agent command centre with an Agent core
  mark, mission composer, quick actions, execution trace, live Agent stream,
  state badges and an explicit `zyl` signature.
- Add the `zyl` signature and premium backdrop treatment to the optional
  browser console.

## 2.0.2 — SSH, model response and native UI repair

- Make the SSH connection flow explicit: offline isolation is shown before
  connecting and requires the user's confirmation before switching online.
- Accept pasted `ssh://user@host:port`, `user@host` and `host:port` addresses,
  add private-key file import, and replace opaque socket errors with
  actionable DNS, refused-port and timeout messages.
- Stop sending the optional Ollama `think` flag to every model. Retry once with
  thinking disabled only when a reasoning model returns thinking without a
  final answer, and check that the selected model is actually installed.
- Normalise tool-call history for OpenAI-compatible providers, including JSON
  string arguments and matching `tool_call_id` values.
- Explain unavailable models in the model centre, add an explicit “start local
  engine” action, and prevent model-backed tasks from silently failing when
  no engine is ready. Deterministic calculation still works offline.
- Add a rollback-journal fallback when SQLite cannot enable WAL, so network and
  removable filesystems do not prevent NEXUS from starting.
- Refresh the native Tk interface: consistent dark scrollbars and borders,
  status chips, clearer panel spacing, semantic step/log colours, higher DPI
  awareness on Windows, and asynchronous model-list loading.

## 2.0.1 — Desktop callback and branding fix

- Route background model, SSH and multi-agent UI callbacks through a
  thread-safe queue consumed by the Tk main loop. This fixes silent callback
  loss that could leave a desktop operation stuck at “running”.
- Rename the native shell branding to NEXUS Agent Runtime and improve dark
  combobox styling.
- Add a regression test proving worker callbacks execute on the Tk thread.

## 2.0.0 — NEXUS Agent Runtime

- Consolidated the standalone offline agent into the formal NEXUS Agent Runtime
  repository.
- Added bounded multi-agent coordination with research, engineering and review
  roles, failure isolation and verdict conflict detection.
- Added deterministic task routing for chat, text transforms, arithmetic, file
  work and complex/SSH tasks.
- Added Ollama and OpenAI-compatible model adapters with a shared tool-call
  parser.
- Rebuilt the primary interface as a native offline desktop application with
  workbench, collaboration, tasks, models, tools, files, SSH, settings and
  logs views.
- Added optional SSH server management with encrypted credentials, pinned host
  keys, command policy and streaming SFTP.
- Added streaming local and SSH downloads with short-lived signed URLs for the
  optional browser control plane.
- Added the layered `nexus eval-agent` harness.
- Fixed the task-runner startup/close race that could join an unstarted thread.
- Preserved the offline socket guard, sandbox, permissions, task recovery,
  memory and audit facilities.

## Earlier standalone releases

- `1.3.0` — native desktop navigation and optional browser control plane.
- `1.0.1` — model-response and hidden-thinking compatibility fixes.
- `1.0.0` — standalone offline Agent Runtime baseline.
