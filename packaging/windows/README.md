# NEXUS Windows packaging

This directory builds the native Windows installer. The installer contains an
embedded CPython 3.12 runtime with Tcl/Tk and the NEXUS application. Customers
do not need Python installed.

The model engine is not embedded in the standard installer. If Ollama is
already installed, the launcher starts it automatically; otherwise NEXUS opens
normally and reports that the local model engine is unavailable.

Version 2.0.x includes the native desktop Agent UI, the optional browser
console and the optional Paramiko/Cryptography SSH runtime. The installed
shortcut opens the native desktop app. The browser console is optional:

Double-click `Start-NEXUS-Web.cmd`. It sets up the packaged application path
and launches the authenticated browser console.

SSH credentials remain encrypted on disk and are never returned to the
browser. Offline mode refuses SSH connections.

## Build requirements

- NSIS 3.x
- The pinned Python standalone Windows archive
- The NEXUS source tree

The release is tested with:

```text
cpython-3.12.16+20261211-x86_64-pc-windows-msvc-install_only.tar.gz
```

Build the installer with `makensis`. The staging tree must contain:

```text
launcher.py
Start-NEXUS.cmd
Start-NEXUS-Web.cmd
Diagnose-NEXUS.cmd
app\nexus\...
runtime\python\...
```

Do not embed the old NSIS `NEXUS.exe` launcher in the installer. Shortcuts
launch the bundled `pythonw.exe` directly, avoiding one NSIS executable nested
inside another and reducing antivirus false positives.

User data is stored at `%LOCALAPPDATA%\NEXUS` and is preserved by uninstall.
