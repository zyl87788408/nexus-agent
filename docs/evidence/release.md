# Release Evidence

Release identity:

- Project: **NEXUS Agent Runtime**
- Version: **2.0.1**
- Branch: `main` (integration branch during verification: `runtime-v2`)
- Git tag: `v2.0.1`
- Repository: <https://github.com/zyl87788408/nexus-agent>

Release artifacts built from this source tree:

| Artifact | Purpose |
| --- | --- |
| `release/NEXUS-Installer-2.0.1-win64.zip` | Contains the Windows x64 installer; recommended download |
| `release/nexus_agent_runtime-2.0.1-py3-none-any.whl` | Python 3.10+ wheel for Linux/macOS |
| `release/SHA256SUMS` | SHA-256 checksums |
| `NEXUS-Setup-2.0.1-win64.exe` | Raw installer attached to the GitHub Release |

The Windows package embeds CPython 3.12, Tcl/Tk, Paramiko/Cryptography and the
NEXUS runtime. Ollama and model weights are not embedded.

Source verification before release:

```text
550 passed, 4 skipped
118 key runtime tests passed
28 passed, 1 skipped in a kernel network namespace
```

The raw outputs are preserved in this directory. No independent security
certification is claimed.
