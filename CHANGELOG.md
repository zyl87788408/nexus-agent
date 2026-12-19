# Changelog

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
