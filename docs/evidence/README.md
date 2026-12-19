# Reproducible Technical Evidence

This directory contains reproducible evidence for the runtime claims. It is
internal project verification, not an independent third-party audit.

| Evidence | File |
| --- | --- |
| Raw automated test output | `pytest-output.txt` |
| Machine-readable test summary | `test-summary.json` |
| Test environment | `environment.txt` |
| Key runtime tests (verbose) | `key-tests-verbose.txt` |
| Kernel network-namespace run | `network-namespace-test.txt` |
| Source/module map | `core-module-map.md` |
| Reproducible demos | `reproducible-demos.md` |
| Network isolation | `network-isolation.md` |
| Permission and sandbox controls | `permission-control.md` |
| Task recovery | `recovery.md` |
| Multi-agent execution | `multi-agent.md` |
| Sensitive-data scan | `sensitive-scan.txt` |
| Release artifact identity | `release.md` |

The automated suite uses temporary databases/workspaces and a scripted model
adapter. That verifies runtime behaviour without claiming the semantic quality
of any external model. Real-model quality is measured separately with
`nexus eval-agent` on the target machine.
