# Multi-Agent Execution Evidence

## Design

- `nexus/agents/base.py` defines researcher, engineer and reviewer profiles.
- `nexus/orchestration/coordinator.py` runs agents through a bounded
  `ThreadPoolExecutor`.
- `App.run_team()` wraps the coordinator, writes a task ledger record and adds a
  `team_run` audit event.
- Low-memory machines are constrained to one concurrent specialist; other
  machines use at most three.

## Failure and conflict handling

Each specialist call is isolated. One failed specialist is retained as an
error while successful outputs are merged. Mutually exclusive verdict words
produce an explicit conflict list rather than silently choosing one answer.

## Tests

```bash
python -m pytest tests/test_team.py -q
```

The tests verify merging, failure isolation, conflict detection, bounded
coordination and persisted task/audit records.
