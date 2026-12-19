"""Persistent settings with safe defaults.

Defaults are the fail-safe side of every choice: offline on, shell off, writes
confined to the workspace, dangerous tools requiring confirmation.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from nexus.core.paths import paths

DEFAULTS: dict[str, Any] = {
    "offline": True,
    "model.backend": "ollama",
    "model.host": "http://127.0.0.1:11434",
    "model.base_url": "https://api.openai.com/v1",
    "model.api_key_env": "NEXUS_CLOUD_API_KEY",
    "model.name": "",
    "model.temperature": 0.2,
    "model.context_limit": 8192,
    "model.timeout": 180,
    "agent.max_steps": 24,
    "agent.max_tool_calls": 40,
    "agent.max_retries": 2,
    "agent.repeat_limit": 3,
    "agent.max_replans": 1,
    "agent.max_empty_retries": 1,
    "agent.max_lie_retries": 2,
    "agent.plan_first": True,
    "agent.use_memory": True,
    "agent.memory_limit": 3,
    "tools.shell_enabled": False,
    "tools.confirm_dangerous": True,
    "security.write_scope": "workspace",
    "ui.theme": "dark",
    "ui.language": "zh",
    "hardware.auto_select": True,
    "hardware.reserve_mb": 1024,
}

# Settings whose value must be one of a fixed set. A typo has to be refused:
# stored unchecked, it is not noticed until a later command reads it back and
# fails on every start, long after the user typed it.
CHOICES: dict[str, tuple[str, ...]] = {
    "model.backend": ("ollama", "openai"),
    "security.write_scope": ("workspace", "read_only"),
    "ui.theme": ("dark", "light"),
    "ui.language": ("en", "zh"),
}

# Settings that must stay positive; zero or a negative number silently
# disables the step budget or the memory budget instead of raising.
POSITIVE: tuple[str, ...] = (
    "agent.max_steps", "agent.max_tool_calls", "agent.repeat_limit",
    "agent.memory_limit", "model.context_limit", "model.timeout",
    "hardware.reserve_mb",
)


def _flatten(data: dict, prefix: str = "") -> dict[str, Any]:
    flat: dict[str, Any] = {}
    for key, value in data.items():
        full = f"{prefix}{key}"
        if isinstance(value, dict):
            flat.update(_flatten(value, full + "."))
        else:
            flat[full] = value
    return flat


class Config:
    def __init__(self, path: Path | None = None) -> None:
        self.path = Path(path) if path else paths().config_file
        self._values: dict[str, Any] = dict(DEFAULTS)
        # Only keys the user actually chose are persisted. Anything filled in
        # by hardware auto-selection must not be written back: it would look
        # like a deliberate preference on the next start and block re-tuning
        # when the machine or the model changes.
        self._explicit: set[str] = set()
        # Values refused while loading a hand-edited file, kept so `doctor`
        # can tell the user their file was changed rather than silently fixed.
        self._rejected: dict[str, Any] = {}
        self.load()

    def load(self) -> None:
        if not self.path.is_file():
            return
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            # A corrupt settings file must not stop the app from starting.
            return
        if isinstance(raw, dict):
            for key, value in _flatten(raw).items():
                if key not in DEFAULTS:
                    continue
                # A hand-edited file gets the same scrutiny as the CLI, but a
                # rejected value falls back to the default rather than
                # refusing to start: the bad value is reported by
                # `nexus doctor`, and a typo must not lock the user out of the
                # tool that could fix it.
                try:
                    self.set(key, value)
                except (TypeError, ValueError):
                    self._rejected[key] = value

    def save(self) -> None:
        nested: dict[str, Any] = {}
        for key, value in self._values.items():
            if key not in self._explicit:
                continue
            node = nested
            parts = key.split(".")
            for part in parts[:-1]:
                node = node.setdefault(part, {})
            node[parts[-1]] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_name = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(nested, fh, ensure_ascii=False, indent=2)
            os.replace(tmp_name, self.path)
        except OSError:
            Path(tmp_name).unlink(missing_ok=True)
            raise

    def get(self, key: str, default: Any = None) -> Any:
        return self._values.get(key, default)

    @property
    def rejected(self) -> dict[str, Any]:
        return dict(self._rejected)

    def is_explicit(self, key: str) -> bool:
        """True when the user set this key, as opposed to a default or tuning."""
        return key in self._explicit

    def set(self, key: str, value: Any) -> None:
        if key not in DEFAULTS:
            raise KeyError(f"unknown setting {key!r}")
        expected = type(DEFAULTS[key])
        if expected is bool and not isinstance(value, bool):
            raise TypeError(f"{key} expects a bool")
        if expected in (int, float) and isinstance(value, bool):
            raise TypeError(f"{key} expects a number, not a bool")
        if key in CHOICES and value not in CHOICES[key]:
            options = ", ".join(repr(choice) for choice in CHOICES[key])
            raise ValueError(f"{key} expects one of {options}, got {value!r}")
        if key in POSITIVE and isinstance(value, (int, float)) and value <= 0:
            raise ValueError(f"{key} must be greater than zero, got {value!r}")
        self._values[key] = value
        self._explicit.add(key)
