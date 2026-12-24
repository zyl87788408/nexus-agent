"""HTTP contract tests for the browser Agent Console."""

from __future__ import annotations

import http.client
import json
import threading
import time

import pytest

from nexus.core.app import App
from nexus.model.adapter import ChatReply, ModelUnavailable
from nexus.security.policy import Scope
from nexus.tools.registry import ToolSpec
from nexus.ui.web import create_server


class _Adapter:
    name = "scripted"
    model = "scripted-model"

    def __init__(self):
        self.calls = []

    def available(self):
        return True

    def list_models(self):
        from nexus.model.adapter import ModelInfo
        return [ModelInfo(name="scripted-model")]

    def supports_tools(self, model):
        return True

    def unload(self, model):
        return False

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        self.calls.append({"messages": messages, "tools": tools})
        return ChatReply(content="我是 NEXUS。", model="scripted-model")


@pytest.fixture
def web(tmp_path):
    adapter = _Adapter()
    app = App(root=tmp_path / "home", adapter=adapter)
    server, controller, token = create_server(
        app, host="127.0.0.1", port=0, token="test-token")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield {
            "server": server,
            "controller": controller,
            "token": token,
            "app": app,
            "adapter": adapter,
            "port": server.server_port,
        }
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()


def request(web, method, path, body=None, *, token="test-token"):
    conn = http.client.HTTPConnection("127.0.0.1", web["port"], timeout=5)
    headers = {}
    if token is not None:
        headers["X-Nexus-Token"] = token
    raw = None
    if body is not None:
        raw = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    conn.request(method, path, body=raw, headers=headers)
    response = conn.getresponse()
    data = response.read()
    result_headers = dict(response.getheaders())
    conn.close()
    try:
        payload = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        payload = data
    return response.status, result_headers, payload


def test_web_static_is_available_and_api_requires_token(web):
    status, headers, body = request(web, "GET", "/", token=None)
    assert status == 200
    assert b"NEXUS Agent Console" in body
    assert b"signed by zyl" in body
    assert b'id="ssh-secret-toggle"' in body
    assert b'<textarea id="ssh-secret"' in body
    assert b"ssh-remote-root" in body
    assert b"ssh-allowed" in body
    assert "Content-Security-Policy" in headers

    status, _headers, body = request(web, "GET", "/api/state", token=None)
    assert status == 401
    assert body["error"] == "authentication required"


def test_web_trace_renders_complete_ssh_status_summary(web):
    status, _headers, script = request(web, "GET", "/app.js", token=None)
    assert status == 200
    text = script.decode("utf-8")
    assert "function stepTraceDetail(step)" in text
    assert "value.summary" in text
    assert "stepTraceDetail(step)" in text
    assert ".slice(0, 240)" not in text


def test_chat_task_through_real_web_task_runner(web):
    status, _headers, body = request(
        web, "POST", "/api/tasks", {"goal": "你叫什么"})
    assert status == 202
    assert body["route"] == "chat"
    task_id = body["task_id"]

    record = None
    for _ in range(100):
        code, _headers, record = request(
            web, "GET", f"/api/tasks/{task_id}")
        assert code == 200
        if record["status"] not in {"running", "interrupted"}:
            break
        time.sleep(0.03)
    assert record["status"] == "completed"
    assert record["summary"] == "我是 NEXUS。"
    assert record["steps"] == []
    assert web["adapter"].calls[-1]["tools"] is None


def test_unavailable_model_is_explained_while_math_stays_usable(web, monkeypatch):
    def unavailable():
        return False

    def no_models():
        raise ModelUnavailable("ollama is not running")

    monkeypatch.setattr(web["adapter"], "available", unavailable)
    monkeypatch.setattr(web["adapter"], "list_models", no_models)
    web["app"]._availability_cache = (0.0, False)

    status, _headers, body = request(
        web, "POST", "/api/tasks", {"goal": "你好"})
    assert status == 503
    assert "Ollama" in body["error"]

    status, _headers, body = request(
        web, "POST", "/api/tasks", {"goal": "127×38"})
    assert status == 202
    task_id = body["task_id"]
    record = None
    for _ in range(100):
        _code, _headers, record = request(
            web, "GET", f"/api/tasks/{task_id}")
        if record["status"] not in {"running", "interrupted"}:
            break
        time.sleep(0.02)
    assert record["status"] == "completed"
    assert record["summary"] == "4826"


def test_model_engine_start_endpoint_is_real_and_reports_diagnostic(web, monkeypatch):
    calls = []
    monkeypatch.setattr(
        web["app"], "start_model_engine",
        lambda: calls.append(True) or {
            "ok": True, "name": "start engine",
            "detail": "launched in the background",
        },
    )
    monkeypatch.setattr(web["app"], "model_diagnostic", lambda: "")
    status, _headers, body = request(
        web, "POST", "/api/models/start-engine", {})
    assert status == 200
    assert body["ok"] is True
    assert calls == [True]


def test_file_management_and_calculate_tool_are_real(web):
    status, _headers, body = request(web, "POST", "/api/files/write", {
        "path": "notes.txt", "content": "hello",
    })
    assert status == 200 and body["bytes"] == 5
    assert (web["app"].workspace / "notes.txt").read_text() == "hello"

    status, _headers, body = request(
        web, "GET", "/api/files/read?path=notes.txt")
    assert status == 200 and body["content"] == "hello"
    download_url = body["download_url"]
    assert download_url.startswith("/api/files/download?")

    status, headers, body = request(
        web, "GET", download_url, token=None)
    assert status == 200
    assert body == b"hello"
    assert "attachment" in headers["Content-Disposition"]

    tampered = download_url[:-1] + ("0" if download_url[-1] != "0" else "1")
    status, _headers, _body = request(web, "GET", tampered, token=None)
    assert status == 403

    status, _headers, body = request(web, "POST", "/api/tools/run", {
        "tool": "calculate", "arguments": {"expression": "127*38"},
    })
    assert status == 200 and body["ok"] is True
    assert body["output"]["result"] == 4826

    status, _headers, _body = request(
        web, "DELETE", "/api/files?path=notes.txt",
        {"confirm": "notes.txt"})
    assert status == 200
    assert not (web["app"].workspace / "notes.txt").exists()


def test_path_escape_is_rejected(web):
    status, _headers, body = request(
        web, "GET", "/api/files/read?path=../../etc/passwd")
    assert status == 403
    assert "sandbox denied" in body["error"]


def test_settings_update_reaches_the_live_app(web):
    status, _headers, body = request(web, "GET", "/api/settings")
    assert status == 200
    assert body["values"]["model.backend"] == "ollama"

    status, _headers, body = request(web, "POST", "/api/settings", {
        "key": "ui.theme", "value": "light",
    })
    assert status == 200
    assert body["values"]["ui.theme"] == "light"
    assert web["app"].config.get("ui.theme") == "light"


def test_ssh_credentials_are_encrypted_and_never_returned(web):
    status, _headers, body = request(web, "GET", "/api/ssh/status")
    assert status == 200
    if not body["available"]:
        pytest.skip(body["reason"])

    status, _headers, body = request(web, "POST", "/api/ssh/servers", {
        "host": "example.com",
        "port": 22,
        "username": "operator",
        "auth_type": "password",
        "secret": "plain-secret-must-not-leak",
        "remote_root": "/srv/nexus",
        "agent_enabled": True,
        "allowed_commands": ["uptime"],
    })
    assert status == 200
    server = body["server"]
    assert "secret" not in server
    assert server["has_secret"] is True
    assert server["host_key_trusted"] is False

    storage = web["app"].paths.data / "ssh" / "servers.json"
    raw = storage.read_text(encoding="utf-8")
    assert "plain-secret-must-not-leak" not in raw
    assert "secret_token" in raw

    status, _headers, _body = request(
        web, "DELETE", f"/api/ssh/servers/{server['id']}")
    assert status == 200


def test_web_connect_can_enable_simple_agent_access(web, monkeypatch):
    status, _headers, body = request(web, "GET", "/api/ssh/status")
    if status != 200 or not body.get("available"):
        pytest.skip("SSH backend unavailable")
    status, _headers, body = request(web, "POST", "/api/ssh/servers", {
        "host": "127.0.0.1",
        "port": 22,
        "username": "operator",
        "auth_type": "password",
        "secret": "secret",
    })
    assert status == 200
    server_id = body["server"]["id"]
    assert body["server"]["agent_enabled"] is False

    monkeypatch.setattr(
        web["app"].ssh, "connect",
        lambda server_id, trust_fingerprint=None: {
            "server_id": server_id,
            "connected": True,
            "host_key_fingerprint": "SHA256:test",
        },
    )
    status, _headers, body = request(
        web, "POST", f"/api/ssh/servers/{server_id}/connect",
        {"enable_agent": True},
    )
    assert status == 200 and body["connected"] is True

    status, _headers, body = request(web, "GET", "/api/ssh/status")
    saved = next(item for item in body["servers"] if item["id"] == server_id)
    assert saved["agent_enabled"] is True
    assert "hostname" in saved["allowed_commands"]
    assert "*" not in saved["allowed_commands"]


def test_dangerous_tool_waits_for_explicit_browser_approval(web):
    calls = []
    web["app"].tools.register(ToolSpec(
        name="danger_test",
        description="test-only dangerous action",
        scope=Scope.COMPUTE,
        dangerous=True,
        handler=lambda: calls.append("ran") or "approved-output",
    ))
    result = []
    worker = threading.Thread(
        target=lambda: result.append(
            web["app"].tools.call("danger_test", {})),
        daemon=True,
    )
    worker.start()

    items = []
    for _ in range(100):
        _code, _headers, body = request(web, "GET", "/api/approvals")
        items = body["items"]
        if items:
            break
        time.sleep(0.02)
    assert len(items) == 1
    assert not calls, "dangerous handler ran before approval"

    status, _headers, body = request(
        web, "POST", f"/api/approvals/{items[0]['id']}",
        {"approved": True},
    )
    assert status == 200 and body["approved"] is True
    worker.join(timeout=3)
    assert result[0].ok is True
    assert calls == ["ran"]
