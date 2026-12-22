"""OpenAI-compatible model backend for local servers and cloud providers.

This adapter implements the same ``ModelAdapter`` contract as Ollama. It does
not guess a provider from a display name: the configured endpoint is queried
for its model ids, the response's actual ``model`` field is preserved, and
tool-call arguments are parsed from the provider's wire shape into NEXUS's
canonical ``ToolCall`` objects.
"""

from __future__ import annotations

import os
import json
import urllib.parse
from typing import Any

from nexus.core import net_guard
from nexus.model.adapter import (
    ChatReply,
    ModelInfo,
    ModelUnavailable,
)
from nexus.model.wire import parse_tool_call


def _content_text(value: Any) -> str:
    if isinstance(value, str):
        return value.strip()
    if isinstance(value, list):
        parts = []
        for item in value:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in {"text", "output_text"}:
                parts.append(str(item.get("text") or ""))
        return "".join(parts).strip()
    return ""


class OpenAICompatibleAdapter:
    name = "openai"

    def __init__(
        self,
        *,
        base_url: str = "https://api.openai.com/v1",
        model: str = "",
        api_key_env: str = "NEXUS_CLOUD_API_KEY",
        timeout: float = 120.0,
    ) -> None:
        base_url = (base_url or "").strip().rstrip("/")
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError(
                "model.base_url must be an http(s) endpoint, "
                f"got {base_url!r}"
            )
        if parsed.username or parsed.password:
            raise ValueError(
                "model.base_url must not contain credentials; use an "
                "environment variable named by model.api_key_env"
            )
        self.base_url = base_url
        self.model = model
        self.api_key_env = api_key_env
        self.timeout = float(timeout)
        self._observed_tool_models: set[str] = set()

    @property
    def api_key(self) -> str:
        name = (self.api_key_env or "").strip()
        return os.environ.get(name, "") if name else ""

    def _headers(self) -> dict[str, str]:
        key = self.api_key
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _request(self, path: str, *, method: str = "GET",
                 data: dict[str, Any] | None = None) -> Any:
        return net_guard.request(
            self.base_url + path,
            method=method,
            data=data,
            headers=self._headers(),
            timeout=self.timeout,
            as_json=True,
        )

    def _require_selected(self) -> None:
        if self.model:
            return
        raise ModelUnavailable(
            "no OpenAI-compatible model selected; run 'nexus models --use <id>'"
        )

    def _require_remote_credentials(self) -> None:
        if self.api_key:
            return
        # Loopback servers such as vLLM or llama.cpp commonly run without
        # authentication. A remote endpoint without a key is more likely a
        # configuration error than a valid anonymous service.
        if not net_guard.is_loopback(self.base_url, resolve=False):
            raise ModelUnavailable(
                f"API key is not set in environment variable "
                f"{self.api_key_env!r}"
            )

    # ----------------------------------------------------------- discovery
    def available(self) -> bool:
        if not self.model:
            return False
        try:
            return any(m.name == self.model for m in self.list_models())
        except (net_guard.NetworkBlocked, net_guard.NetworkFailure):
            return False

    def list_models(self) -> list[ModelInfo]:
        try:
            data = self._request("/models")
        except (net_guard.NetworkBlocked, net_guard.NetworkFailure) as exc:
            raise ModelUnavailable(f"OpenAI-compatible endpoint unavailable: {exc}"
                                   ) from exc
        items = data.get("data") if isinstance(data, dict) else None
        if not isinstance(items, list):
            raise ModelUnavailable("endpoint /models did not return a data list")
        models: list[ModelInfo] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or "").strip()
            if not model_id:
                continue
            caps = item.get("capabilities")
            context = (
                item.get("context_length")
                or item.get("context_window")
                or (caps.get("context_length") if isinstance(caps, dict) else 0)
                or 0
            )
            try:
                context = int(context)
            except (TypeError, ValueError):
                context = 0
            models.append(ModelInfo(
                name=model_id,
                family=str(item.get("owned_by") or ""),
                context_length=context,
            ))
        return models

    def supports_tools(self, model: str) -> bool:
        """Read explicit endpoint metadata; preserve compatibility when absent."""
        if model in self._observed_tool_models:
            return True
        try:
            data = self._request("/models")
        except (net_guard.NetworkBlocked, net_guard.NetworkFailure):
            return False
        for item in (data.get("data") if isinstance(data, dict) else []) or []:
            if str(item.get("id") or "") != model:
                continue
            caps = item.get("capabilities")
            if isinstance(caps, list) and caps:
                return "tools" in caps or "tool_calls" in caps
            if isinstance(caps, dict) and "tools" in caps:
                return bool(caps["tools"])
            for key in ("supports_tools", "tool_calling", "tools"):
                if key in item:
                    return bool(item[key])
            return True
        return False

    def unload(self, model: str) -> bool:
        # OpenAI-compatible endpoints do not expose a common unload contract.
        return False

    # --------------------------------------------------------------- chat
    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> ChatReply:
        self._require_selected()
        self._require_remote_credentials()
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": _openai_messages(messages),
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if temperature is not None:
            payload["temperature"] = float(temperature)
        if max_tokens is not None:
            payload["max_tokens"] = int(max_tokens)
        try:
            data = self._request("/chat/completions", method="POST", data=payload)
        except net_guard.NetworkBlocked:
            raise
        except net_guard.NetworkFailure as exc:
            raise ModelUnavailable(f"OpenAI-compatible request failed: {exc}"
                                   ) from exc
        if isinstance(data, dict) and data.get("error"):
            error = data["error"]
            if isinstance(error, dict):
                error = error.get("message") or error
            raise ModelUnavailable(f"model provider rejected the request: {error}")
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError) as exc:
            raise ModelUnavailable(
                f"OpenAI-compatible response has no assistant message: {exc}"
            ) from exc
        if not isinstance(message, dict):
            raise ModelUnavailable(
                "OpenAI-compatible response message is not an object")
        calls = []
        for raw in message.get("tool_calls") or []:
            call = parse_tool_call(raw)
            if call is not None:
                calls.append(call)
        if calls:
            self._observed_tool_models.add(self.model)
        return ChatReply(
            content=_content_text(message.get("content")),
            tool_calls=calls,
            model=str(data.get("model") or self.model),
            raw=data,
        )


def _openai_messages(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Convert NEXUS's canonical history to OpenAI's strict tool wire shape.

    NEXUS uses Ollama's ``tool_name`` field and lets tool-call arguments stay
    objects. OpenAI-compatible servers require a JSON string and a matching
    ``tool_call_id`` on every tool result. Sending the internal shape made a
    model that successfully requested a tool fail before it could answer.
    """
    cleaned: list[dict[str, Any]] = []
    pending: list[tuple[str, str]] = []
    sequence = 0
    seen_ids: set[str] = set()

    for raw in messages:
        if not isinstance(raw, dict):
            continue
        message = dict(raw)
        role = str(message.get("role") or "")

        if role == "assistant" and message.get("tool_calls"):
            calls: list[dict[str, Any]] = []
            pending = []
            for raw_call in message.get("tool_calls") or []:
                if not isinstance(raw_call, dict):
                    continue
                function = raw_call.get("function")
                if not isinstance(function, dict):
                    function = {}
                name = str(function.get("name") or raw_call.get("name") or "")
                if not name:
                    continue
                sequence += 1
                raw_id = str(raw_call.get("id") or "").strip()
                call_id = raw_id or f"call_{sequence}"
                if call_id in seen_ids:
                    call_id = f"{call_id}_{sequence}"
                seen_ids.add(call_id)
                arguments = function.get(
                    "arguments", raw_call.get("arguments", {}))
                if not isinstance(arguments, str):
                    arguments = json.dumps(
                        arguments, ensure_ascii=False, separators=(",", ":"))
                calls.append({
                    "id": call_id,
                    "type": "function",
                    "function": {"name": name, "arguments": arguments},
                })
                pending.append((name, call_id))
            message = {
                "role": "assistant",
                "content": _content_text(message.get("content")),
                "tool_calls": calls,
            }
        elif role == "tool":
            tool_name = str(message.get("tool_name") or message.get("name") or "")
            tool_id = str(message.get("tool_call_id") or "").strip()
            if not tool_id and pending:
                match_index = next(
                    (index for index, (name, _cid) in enumerate(pending)
                     if not tool_name or name == tool_name),
                    0,
                )
                _name, tool_id = pending.pop(match_index)
            if not tool_id:
                tool_id = f"call_{sequence or 1}"
            message = {
                "role": "tool",
                "tool_call_id": tool_id,
                "content": str(message.get("content") or ""),
            }
        else:
            # Keep only standard chat fields. Internal bookkeeping fields are
            # rejected by some otherwise OpenAI-compatible providers.
            allowed = {"role", "content", "name", "tool_calls", "tool_call_id"}
            message = {key: value for key, value in message.items()
                       if key in allowed}
            if "content" in message and not isinstance(message["content"], str):
                message["content"] = _content_text(message["content"])
        cleaned.append(message)
    return cleaned
