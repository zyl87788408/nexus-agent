"""Ollama backend: a local HTTP server on loopback.

Ollama is the reference engine because it is easy to install and already emits
OpenAI-shaped tool calls. The adapter is intentionally thin - all policy
(timeouts, offline enforcement, retries) belongs to the runtime above it.
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from typing import Any

from nexus.core import net_guard
from nexus.model.adapter import (
    ChatReply,
    ModelInfo,
    ModelUnavailable,
)
from nexus.model.wire import parse_tool_call

DEFAULT_HOST = "http://127.0.0.1:11434"


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


class OllamaAdapter:
    name = "ollama"

    def __init__(self, host: str = DEFAULT_HOST, model: str = "",
                 timeout: float = 180.0) -> None:
        self.host = host.rstrip("/")
        self.model = model
        self.timeout = timeout
        # Ollama serves some endpoints that would download models. Refusing
        # non-loopback keeps the offline promise intact even if a user pastes a
        # remote host into the settings.
        if not net_guard.is_loopback(self.host):
            raise ValueError(
                f"Ollama host must be on this machine, got {host!r}"
            )

    # ------------------------------------------------------------- discovery
    def available(self) -> bool:
        try:
            net_guard.request(f"{self.host}/api/tags", timeout=5, as_json=True)
            return True
        except (net_guard.NetworkFailure, net_guard.NetworkBlocked):
            return False

    def list_models(self) -> list[ModelInfo]:
        try:
            data = net_guard.request(f"{self.host}/api/tags", timeout=10,
                                     as_json=True)
        except (net_guard.NetworkFailure, net_guard.NetworkBlocked) as exc:
            raise ModelUnavailable(f"Ollama is not reachable: {exc}") from exc

        infos: list[ModelInfo] = []
        for item in data.get("models", []) or []:
            details = item.get("details") or {}
            infos.append(ModelInfo(
                name=item.get("name") or item.get("model") or "",
                size_bytes=_as_int(item.get("size")),
                parameter_size=details.get("parameter_size", ""),
                quantization=details.get("quantization_level", ""),
                family=details.get("family", ""),
                context_length=_as_int(details.get("context_length")),
            ))
        return infos

    def supports_tools(self, model: str) -> bool:
        """Ollama reports capabilities per model; absent that, assume yes.

        The agent loop still validates every tool call it receives, so a model
        that claims support but emits junk is caught downstream.
        """
        try:
            data = net_guard.request(f"{self.host}/api/tags", timeout=10,
                                     as_json=True)
        except (net_guard.NetworkFailure, net_guard.NetworkBlocked):
            return False
        for item in data.get("models", []) or []:
            if (item.get("name") or item.get("model")) == model:
                caps = item.get("capabilities")
                if caps is None:
                    return True
                return "tools" in caps
        return False

    # ---------------------------------------------------------------- chat
    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ChatReply:
        if not self.model:
            installed = self.list_models()
            if not installed:
                raise ModelUnavailable("no local model installed")
            self.model = installed[0].name

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [_clean_message(m) for m in messages],
            "stream": False,
            # NEXUS does not display or use a hidden reasoning trace. Some
            # thinking models return an empty assistant message when thinking
            # is combined with tool definitions; disabling it also avoids
            # wasting local compute and context on an unused trace.
            "think": False,
        }
        options: dict[str, Any] = {}
        if temperature is not None:
            options["temperature"] = float(temperature)
        if max_tokens is not None:
            options["num_predict"] = int(max_tokens)
        if options:
            payload["options"] = options
        if tools:
            payload["tools"] = tools

        try:
            data = net_guard.request(
                f"{self.host}/api/chat",
                method="POST",
                data=payload,
                timeout=self.timeout,
                as_json=True,
            )
        except net_guard.NetworkBlocked:
            raise
        except net_guard.NetworkFailure as exc:
            raise ModelUnavailable(f"Ollama request failed: {exc}") from exc

        message = (data or {}).get("message") or {}
        calls = [_parse_call(c) for c in message.get("tool_calls") or []]
        return ChatReply(
            content=(message.get("content") or "").strip(),
            tool_calls=[c for c in calls if c is not None],
            model=data.get("model") or self.model,
            raw=data,
        )

    def unload(self, model: str) -> bool:
        """Ask Ollama to drop the model from memory (keep_alive=0).

        Returns whether the engine accepted the request. An unresponsive
        engine has bigger problems than a lingering model in RAM, so this
        never raises - but the caller must not claim memory was freed when
        the engine could not be reached.
        """
        payload = {"model": model or self.model, "keep_alive": 0}
        try:
            net_guard.request(f"{self.host}/api/generate", method="POST",
                              data=payload, timeout=15, as_json=True)
        except (net_guard.NetworkFailure, net_guard.NetworkBlocked):
            return False
        return True

    # ------------------------------------------------------------ download
    def pull(self, name: str, progress=None) -> dict[str, Any]:
        """Stream a model download. Only meaningful during installation.

        Ollama itself fetches from its registry, so the caller must have
        online mode enabled; the network layer enforces that.
        """
        payload = {"model": name, "stream": True}
        url = f"{self.host}/api/pull"
        net_guard.policy().check(url)

        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        last: dict[str, Any] = {}
        try:
            with urllib.request.urlopen(req, timeout=600) as resp:
                for line in resp:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        event = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    last = event
                    if progress:
                        progress(event.get("status", ""),
                                 _as_int(event.get("completed")),
                                 _as_int(event.get("total")))
                    if event.get("error"):
                        raise ModelUnavailable(
                            f"download of {name!r} failed: {event['error']}"
                        )
        except net_guard.NetworkBlocked:
            raise
        except (urllib.error.URLError, OSError) as exc:
            raise ModelUnavailable(f"download of {name!r} failed: {exc}") from exc
        return last


def _clean_message(message: dict[str, Any]) -> dict[str, Any]:
    """Strip NEXUS-only bookkeeping before the engine sees it.

    Ollama rejects unknown fields, and our internal messages carry a few.
    """
    allowed = {"role", "content", "name", "tool_calls", "tool_name", "images"}
    clean = {k: v for k, v in message.items() if k in allowed}
    if "content" not in clean:
        clean["content"] = ""
    return clean


def _parse_call(raw: dict[str, Any]):
    """Backward-compatible name used by existing adapter tests."""
    return parse_tool_call(raw)
