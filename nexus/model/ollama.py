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
            data = net_guard.request(
                f"{self.host}/api/tags", timeout=5, as_json=True)
        except (net_guard.NetworkFailure, net_guard.NetworkBlocked):
            return False
        names = {
            item.get("name") or item.get("model")
            for item in (data.get("models") or [])
            if isinstance(item, dict)
        }
        # "Engine reachable" is not enough: a configured model that is not
        # installed cannot answer any prompt. Reporting ready here used to
        # leave the UI claiming success until every task failed at chat time.
        if self.model:
            return self.model in names
        return bool(names)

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

        data = self._post_chat(payload)
        message = _message_of(data)
        calls = [
            call for call in (
                _parse_call(item)
                for item in (message.get("tool_calls") or [])
                if isinstance(item, dict)
            ) if call is not None
        ]
        content = _content_text(message.get("content"))

        # Older Ollama versions reject the optional ``think`` field on models
        # that do not support reasoning. Send only the common contract first,
        # then retry reasoning-only models with thinking disabled.
        if (not content and not calls
                and _content_text(message.get("thinking"))):
            fallback = dict(payload)
            fallback["think"] = False
            try:
                retry_data = self._post_chat(fallback)
            except net_guard.NetworkBlocked:
                raise
            except ModelUnavailable:
                retry_data = None
            if retry_data is not None:
                retry_message = _message_of(retry_data)
                retry_calls = [
                    call for call in (
                        _parse_call(item)
                        for item in (retry_message.get("tool_calls") or [])
                        if isinstance(item, dict)
                    ) if call is not None
                ]
                retry_content = _content_text(retry_message.get("content"))
                if retry_content or retry_calls:
                    data = retry_data
                    message = retry_message
                    calls = retry_calls
                    content = retry_content

        return ChatReply(
            content=content,
            tool_calls=calls,
            model=data.get("model") or self.model,
            raw=data,
        )

    def _post_chat(self, payload: dict[str, Any]) -> dict[str, Any]:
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
        if not isinstance(data, dict):
            raise ModelUnavailable(
                "Ollama returned a non-object response for /api/chat")
        error = data.get("error")
        if error:
            raise ModelUnavailable(f"Ollama rejected the request: {error}")
        return data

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


def _content_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        return "".join(
            str(item.get("text") or "") if isinstance(item, dict) else str(item)
            for item in value
        ).strip()
    return ""


def _message_of(data: dict[str, Any]) -> dict[str, Any]:
    message = data.get("message")
    if not isinstance(message, dict):
        raise ModelUnavailable("Ollama response did not include an assistant message")
    return message


def _parse_call(raw: dict[str, Any]):
    """Backward-compatible name used by existing adapter tests."""
    return parse_tool_call(raw)
