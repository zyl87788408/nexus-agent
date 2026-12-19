# Testing and Verification

## Environment used for the recorded run

- Python 3.12
- Linux x86_64
- pytest 9.x
- Paramiko 4.x for SSH integration tests
- Xvfb for real Tk desktop tests

The authoritative raw output is in
[`docs/evidence/pytest-output.txt`](docs/evidence/pytest-output.txt), with a
machine-readable summary in
[`docs/evidence/test-summary.json`](docs/evidence/test-summary.json).

Recorded result for Runtime 2.0.0:

- Full suite (Xvfb enabled): **550 passed, 4 skipped, 0 failed**.
- Key runtime suite (routing, multi-agent, permissions, offline, recovery,
  SSH, web, desktop and evaluation): **117 passed, 0 failed**.
- Kernel network-namespace run: **28 passed, 1 skipped, 0 failed**.

The full raw log is preserved without rewriting; skipped tests remain visible
as skipped rather than being presented as passes.

## Commands

```bash
python -m pytest -q -o addopts=''
xvfb-run -a python -m pytest tests/test_ui_desktop.py -q
python -m nexus doctor
python -m nexus eval-agent --output /tmp/nexus-eval.json
```

The optional live-model evaluation requires a running Ollama/OpenAI-compatible
endpoint. The automated suite uses a scripted `ModelAdapter`; other components
are production code with temporary SQLite databases, sandboxes and files.

## Coverage map

| Requirement | Tests |
| --- | --- |
| Task routing, no accidental tools | `tests/test_task_router.py`, `tests/test_agent_loop.py` |
| Multi-agent coordination | `tests/test_team.py` |
| Model adapter/tool wire format | `tests/test_model_adapter.py`, `tests/test_settings.py` |
| Permission and path escape | `tests/test_security_escape.py`, `tests/test_tools.py` |
| Offline network guard | `tests/test_net_guard.py`, `tests/test_shell_setting.py` |
| Recovery and task persistence | `tests/test_recovery.py`, `tests/test_task_runner.py` |
| SSH real protocol integration | `tests/test_ssh.py` |
| Browser control plane | `tests/test_web_ui.py` |
| Native desktop UI | `tests/test_ui_desktop.py`, `tests/test_ui_controller.py` |
| Evaluation harness | `tests/test_evaluation.py` |

## Network isolation verification

Automated tests verify that non-loopback socket attempts fail while the
network policy is offline. On Linux, an additional namespace check can be run:

```bash
unshare -n python -m nexus verify
```

The namespace probe requires permission for user/network namespaces. Do not
interpret a skipped namespace probe as a passed kernel isolation test.

## SSH verification

`tests/test_ssh.py` starts a local Paramiko SSH server and exercises:

- password and private-key authentication;
- explicit first-use host-key verification and mismatch rejection;
- command execution and per-server prefix authorization;
- shell-chaining rejection for Agent commands;
- streaming SFTP upload/download;
- symlink escape rejection;
- offline refusal before connecting;
- audit records.

## Reporting results honestly

Test failures must be reported with the command, environment, affected test and
last output line. A scripted-model test is evidence for the Agent/runtime code
path, not evidence of a particular model's semantic quality. Model quality must
be evaluated with `nexus eval-agent` against the real target model.
