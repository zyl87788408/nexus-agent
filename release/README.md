# NEXUS Agent Runtime 2.0.5 Release Files

- `NEXUS-Setup-2.0.5-win64.exe` — 64-bit Windows 10/11 installer with an
  embedded Python/Tk runtime, SSH dependencies and the native desktop app.
- `NEXUS-Installer-2.0.5-win64.zip` — the same installer packaged as a ZIP.
- `NEXUS-Portable-2.0.5-win64.zip` — portable fallback when an installer is
  blocked; extract the complete folder and run `Start-NEXUS.cmd`.
- `nexus_agent_runtime-2.0.5-py3-none-any.whl` — Python 3.10+ wheel for
  Linux/macOS and compatible environments.
- `SHA256SUMS` — checksums for the files in this directory.

The 2.0.0–2.0.3 artifacts remain in this directory for rollback/history.

The Windows packages embed Python 3.12, Tcl/Tk, the native desktop runtime,
the optional browser control plane assets and the SSH dependencies. Ollama
and model files are not bundled; NEXUS explains when Ollama is not installed
or running and lets the user start an installed Ollama from Model Centre.

Version 2.0.5 makes SSH connection checks deterministic: natural-language
status questions run the fixed read-only `ssh_status` tool without a model
guess or a shell command. Real command timeouts distinguish a live SSH session
from an unreachable server. The 2.0.4 read-only SSH tools, simplified
credential form, native command centre and `signed by zyl` remain unchanged.

Verify before running:

```bash
sha256sum -c SHA256SUMS
```
