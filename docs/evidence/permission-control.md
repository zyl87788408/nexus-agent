# Permission and Sandbox Evidence

The tool path is:

```text
routed allowlist -> ToolRegistry scope -> confirmation gate -> sandbox
```

## Relevant code

- `nexus/runtime/agent_loop.py` rejects a tool outside the routed allowlist.
- `nexus/tools/registry.py` checks `Scope` and dangerous-action confirmation.
- `nexus/tools/sandbox.py` resolves symlinks before checking workspace
  containment and blocks sensitive path names.
- `nexus/security/audit.py` records tool success, denial and failure.

## Tests

```bash
python -m pytest \
  tests/test_security_escape.py \
  tests/test_tools.py \
  tests/test_task_router.py -q
```

The tests include path traversal, symlink escape, hard-link overlap, dangerous
tool denial, scope checks and router-level tool blocking.
