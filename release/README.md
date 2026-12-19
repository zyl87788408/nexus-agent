# NEXUS Agent Runtime 2.0.1 Release Files

- `NEXUS-Installer-2.0.1-win64.zip` — contains
  `NEXUS-Setup-2.0.1-win64.exe` for 64-bit Windows 10/11.
- `nexus_agent_runtime-2.0.1-py3-none-any.whl` — Python 3.10+ wheel for
  Linux/macOS and compatible environments.
- `SHA256SUMS` — checksums for the files in this directory.

The 2.0.0 artifacts remain in this directory for rollback/history.

The Windows installer embeds Python 3.12, Tcl/Tk, the native desktop runtime,
the optional browser control plane assets and the SSH dependencies.
Ollama and model files are not bundled.

Verify before running:

```bash
sha256sum -c SHA256SUMS
```
