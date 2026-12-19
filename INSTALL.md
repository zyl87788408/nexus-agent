# Installation

## Requirements

- Python 3.10 or newer
- A local model engine for inference (Ollama is the reference backend)
- Optional: `paramiko>=3.4,<5` for SSH server management

The core runtime uses the Python standard library. No server or cloud account
is required for offline desktop operation.

## Windows 10/11 x64

1. Download the official installer-only ZIP from the GitHub Release or the
   `release/` directory.
2. Extract it and run `NEXUS-Setup-2.0.0-win64.exe`.
3. The installer targets the current user and defaults to:

   ```text
   %LOCALAPPDATA%\Programs\NEXUS
   ```

4. Launch the desktop shortcut `NEXUS`.

User data is stored separately in `%LOCALAPPDATA%\NEXUS`.

The installer is unsigned, so Windows SmartScreen can warn about an unknown
publisher. Verify the release SHA-256 before choosing to run it.

## Linux and macOS from source

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[ssh]"
nexus doctor
nexus
```

The included installer script provides a user-local installation:

```bash
./install.sh
```

It installs the command under `~/.local/bin` and keeps user data outside the
package directory.

## Optional dependencies

SSH management:

```bash
python -m pip install -e ".[ssh]"
```

Without the SSH extra, the desktop and SSH views still open but report that the
SSH backend is unavailable rather than pretending to connect.

## Model engine

NEXUS does not include Ollama or model weights:

```bash
ollama pull qwen2.5:1.5b
ollama list
```

For cloud or LAN model endpoints:

```bash
nexus config set model.backend openai
nexus config set model.base_url https://api.openai.com/v1
nexus config set model.api_key_env NEXUS_CLOUD_API_KEY
nexus models --use <model-id>
```

Set the API key in the environment named by `model.api_key_env`; the key value
is not stored in the configuration file.

## Troubleshooting

- `nexus doctor` reports configuration and model-engine readiness.
- `nexus check` creates a hardware/environment report.
- `nexus tools` shows the effective permission state.
- `nexus eval-agent` diagnoses model, routing, tool and final-answer layers.
- The optional browser console can be started with `nexus web --open`; daily
  desktop use does not require it.

Do not send private logs, API keys or SSH credentials in a public issue.
