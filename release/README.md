# NEXUS Agent Runtime 2.0.3 Release Files

- `NEXUS-Setup-2.0.3-win64.exe` — 64-bit Windows 10/11 installer with an
  embedded Python/Tk runtime, SSH dependencies and the native desktop app.
- `NEXUS-Installer-2.0.3-win64.zip` — the same installer packaged as a ZIP.
- `NEXUS-Portable-2.0.3-win64.zip` — portable fallback when an installer is
  blocked; extract the complete folder and run `Start-NEXUS.cmd`.
- `nexus_agent_runtime-2.0.3-py3-none-any.whl` — Python 3.10+ wheel for
  Linux/macOS and compatible environments.
- `SHA256SUMS` — checksums for the files in this directory.

The 2.0.0–2.0.2 artifacts remain in this directory for rollback/history.

The Windows packages embed Python 3.12, Tcl/Tk, the native desktop runtime,
the optional browser control plane assets and the SSH dependencies. Ollama
and model files are not bundled; NEXUS explains when Ollama is not installed
or running and lets the user start an installed Ollama from Model Centre.

Version 2.0.3 makes SSH direct for the Agent: one connected server can be used
without an opaque server ID, ordinary server-health questions route to it,
and every Agent command still goes through confirmation. The native desktop
is now an Agent command centre signed by `zyl`.

Verify before running:

```bash
sha256sum -c SHA256SUMS
```
