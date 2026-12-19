"""Model adapter behaviour, exercised against a fake engine (not a real model).

Real inference is slow on a 2-core box, so these tests pin down the protocol
handling exactly and the live test lives in the integration file.
"""

from __future__ import annotations

import pytest

from nexus.core import net_guard
from nexus.model.adapter import ChatReply, ModelUnavailable, ToolCall
from nexus.model.manager import ModelManager, OfflineDownloadRefused
from nexus.model.ollama import OllamaAdapter, _parse_call
from nexus.model.openai import OpenAICompatibleAdapter


class FakeOllama(OllamaAdapter):
    """Adapter with the HTTP layer replaced by scripted responses."""

    def __init__(self, responses, model="qwen2.5:0.5b"):
        super().__init__(model=model)
        self._responses = list(responses)
        self.calls: list[tuple[str, dict]] = []

    def _next(self):
        if not self._responses:
            raise ModelUnavailable("no scripted response left")
        return self._responses.pop(0)


@pytest.fixture(autouse=True)
def offline():
    net_guard.set_offline(True)
    yield
    net_guard.set_offline(True)


def test_adapter_rejects_remote_host():
    with pytest.raises(ValueError):
        OllamaAdapter(host="http://192.168.1.5:11434")


def test_loopback_host_accepted():
    assert OllamaAdapter(host="http://localhost:11434").host.endswith(":11434")


def test_parse_tool_call_with_object_arguments():
    call = _parse_call({"id": "c1", "function": {"name": "read_file",
                                                 "arguments": {"path": "a.txt"}}})
    assert call.name == "read_file"
    assert call.arguments == {"path": "a.txt"}


def test_parse_tool_call_with_json_string_arguments():
    call = _parse_call({"function": {"name": "write_file",
                                     "arguments": '{"path": "b.txt", "content": "hi"}'}})
    assert call.arguments == {"path": "b.txt", "content": "hi"}


def test_tool_call_wire_format_is_openai_shaped():
    wire = ToolCall(name="list_dir", arguments={"path": "."}, id="x").to_wire()
    assert wire["type"] == "function"
    assert wire["function"]["name"] == "list_dir"


def test_chat_reply_flags_tool_requests():
    assert not ChatReply(content="hello").wants_tools
    assert ChatReply(tool_calls=[ToolCall("x", {})]).wants_tools


def test_openai_compatible_adapter_preserves_model_and_tool_calls(monkeypatch):
    monkeypatch.setenv("NEXUS_TEST_CLOUD_KEY", "secret")
    seen = []

    def fake_request(url, **kwargs):
        seen.append((url, kwargs))
        if url.endswith("/models"):
            return {"data": [{
                "id": "provider-model-a",
                "owned_by": "test",
                "capabilities": {"tools": True, "context_length": 32768},
            }]}
        return {
            "model": "provider-model-a-2026-12",
            "choices": [{"message": {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": "call_1",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": '{"path":"a.txt"}',
                    },
                }],
            }}],
        }

    monkeypatch.setattr("nexus.model.openai.net_guard.request", fake_request)
    adapter = OpenAICompatibleAdapter(
        base_url="http://127.0.0.1:9999/v1", model="provider-model-a",
        api_key_env="NEXUS_TEST_CLOUD_KEY", timeout=5,
    )

    assert adapter.available() is True
    assert adapter.supports_tools("provider-model-a") is True
    reply = adapter.chat(
        [{"role": "user", "content": "read it"}],
        tools=[{"type": "function", "function": {"name": "read_file"}}],
    )

    assert reply.model == "provider-model-a-2026-12"
    assert reply.tool_calls[0].name == "read_file"
    assert reply.tool_calls[0].arguments == {"path": "a.txt"}
    assert seen[-1][1]["headers"]["Authorization"] == "Bearer secret"
    assert seen[-1][1]["data"]["tool_choice"] == "auto"


def test_openai_compatible_adapter_requires_remote_key(monkeypatch):
    monkeypatch.delenv("NEXUS_TEST_CLOUD_KEY", raising=False)
    adapter = OpenAICompatibleAdapter(
        base_url="https://example.invalid/v1", model="model-a",
        api_key_env="NEXUS_TEST_CLOUD_KEY",
    )
    with pytest.raises(ModelUnavailable, match="API key is not set"):
        adapter.chat([{"role": "user", "content": "hello"}])


def test_openai_compatible_adapter_is_blocked_in_offline_mode(monkeypatch):
    monkeypatch.setenv("NEXUS_TEST_CLOUD_KEY", "secret")
    adapter = OpenAICompatibleAdapter(
        base_url="https://example.invalid/v1", model="model-a",
        api_key_env="NEXUS_TEST_CLOUD_KEY",
    )
    net_guard.set_offline(True)
    with pytest.raises(net_guard.NetworkBlocked):
        adapter.chat([{"role": "user", "content": "hello"}])


def test_chat_disables_unused_hidden_thinking(monkeypatch):
    seen = {}

    def fake_request(url, **kwargs):
        seen["url"] = url
        seen["payload"] = kwargs["data"]
        return {"model": "qwen3:1.7b",
                "message": {"role": "assistant", "content": "ready"}}

    monkeypatch.setattr("nexus.model.ollama.net_guard.request", fake_request)
    adapter = OllamaAdapter(model="qwen3:1.7b")
    reply = adapter.chat([{"role": "user", "content": "hello"}])

    assert seen["url"].endswith("/api/chat")
    assert seen["payload"]["think"] is False
    assert reply.content == "ready"


def test_manager_select_rejects_missing_model():
    class A(FakeOllama):
        def list_models(self):
            from nexus.model.adapter import ModelInfo
            return [ModelInfo(name="only-one")]

    mgr = ModelManager(A([]))
    with pytest.raises(ModelUnavailable):
        mgr.select("does-not-exist")
    mgr.select("only-one")
    assert mgr.active() == "only-one"


def test_manager_recommend_prefers_largest_fitting_model():
    from nexus.model.adapter import ModelInfo

    class A(FakeOllama):
        def list_models(self):
            return [ModelInfo(name="small", size_bytes=100 * 1024 * 1024),
                    ModelInfo(name="big", size_bytes=3000 * 1024 * 1024)]

    mgr = ModelManager(A([]))
    assert mgr.recommend(budget_mb=2048) == "small"
    assert mgr.recommend(budget_mb=8192) == "big"


def test_manager_recommend_falls_back_to_smallest_when_nothing_fits():
    from nexus.model.adapter import ModelInfo

    class A(FakeOllama):
        def list_models(self):
            return [ModelInfo(name="huge", size_bytes=9000 * 1024 * 1024),
                    ModelInfo(name="bigger", size_bytes=20000 * 1024 * 1024)]

    assert ModelManager(A([])).recommend(budget_mb=1024) == "huge"


def test_manager_refuses_download_while_offline():
    class A(FakeOllama):
        def pull(self, name, progress=None):
            raise AssertionError("must not be reached while offline")

    with pytest.raises(OfflineDownloadRefused):
        ModelManager(A([])).pull("qwen2.5:0.5b")


def test_manager_download_allowed_when_online():
    class A(FakeOllama):
        def pull(self, name, progress=None):
            return {"status": "success", "model": name}

    net_guard.set_offline(False)
    assert ModelManager(A([])).pull("m")["status"] == "success"
