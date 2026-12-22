"""Local browser control plane for NEXUS.

The desktop window and this server drive the same :class:`App`, task runner,
model adapter, sandbox and audit log. Nothing is reimplemented here: an entry
shown in the browser is either backed by a real operation or returns an honest
error.

The server binds to loopback by default. API requests require a per-install
token delivered in the URL fragment (never in the HTTP request or access log)
and then sent in the ``X-Nexus-Token`` header.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import mimetypes
import os
import secrets
import ssl
import threading
import time
import uuid
import webbrowser
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlencode, urlparse

from nexus import __version__
from nexus.core import net_guard
from nexus.core.app import App
from nexus.core.config import DEFAULTS
from nexus.model.adapter import ModelUnavailable
from nexus.model.catalog import CATALOG
from nexus.runtime.task_router import MODE_CALCULATE, route_goal
from nexus.security.audit import current_task
from nexus.ssh.manager import (
    ConfirmationRequired,
    HostKeyMismatch,
    HostKeyUnverified,
    RemoteFileError,
    RemotePolicyError,
    SSHCommandError,
    SSHConnectionError,
    SSHUnavailable,
)
from nexus.tools.sandbox import SandboxViolation

_ASSETS = Path(__file__).resolve().parent / "web_assets"
_MAX_BODY = 8 * 1024 * 1024
_MAX_FILE_TEXT = 5_000_000
_DOWNLOAD_TTL = 900


def _write_token(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        token = path.read_text(encoding="utf-8").strip()
        if token:
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            return token
    except OSError:
        pass
    token = secrets.token_urlsafe(32)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(token, encoding="utf-8")
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)
    return token


class DownloadSigner:
    """Issue short-lived, path-scoped URLs for browser-native downloads."""

    def __init__(self, secret: str) -> None:
        self._key = secret.encode("utf-8")

    def _signature(self, scope: str, server_id: str, path: str,
                   expires: int) -> str:
        payload = f"{scope}\0{server_id}\0{path}\0{expires}".encode("utf-8")
        return hmac.new(self._key, payload, hashlib.sha256).hexdigest()

    def url(self, scope: str, path: str, *, server_id: str = "",
            base: str) -> str:
        expires = int(time.time()) + _DOWNLOAD_TTL
        query = urlencode({
            "server": server_id,
            "path": path,
            "expires": expires,
            "sig": self._signature(scope, server_id, path, expires),
        })
        return f"{base}?{query}"

    def verify(self, scope: str, query: dict[str, list[str]]) -> tuple[str, str] | None:
        server_id = (query.get("server") or [""])[0]
        path = (query.get("path") or [""])[0]
        signature = (query.get("sig") or [""])[0]
        try:
            expires = int((query.get("expires") or ["0"])[0])
        except ValueError:
            return None
        if not path or expires < int(time.time()):
            return None
        expected = self._signature(scope, server_id, path, expires)
        if not secrets.compare_digest(signature, expected):
            return None
        return server_id, path


@dataclass
class _PendingApproval:
    approval_id: str
    action: str
    detail: str
    task_id: str
    created: float
    event: threading.Event
    approved: bool = False

    def public(self) -> dict[str, Any]:
        return {
            "id": self.approval_id,
            "action": self.action,
            "detail": self.detail,
            "task_id": self.task_id,
            "created": self.created,
        }


class ConfirmationBroker:
    """Connect background tasks with explicit browser approvals."""

    def __init__(self, timeout: float = 120.0) -> None:
        self.timeout = timeout
        self._pending: dict[str, _PendingApproval] = {}
        self._lock = threading.Lock()

    def confirm(self, action: str, detail: str) -> bool:
        item = _PendingApproval(
            approval_id=uuid.uuid4().hex[:12],
            action=action,
            detail=detail,
            task_id=current_task(),
            created=time.time(),
            event=threading.Event(),
        )
        with self._lock:
            self._prune_locked()
            self._pending[item.approval_id] = item
        item.event.wait(self.timeout)
        with self._lock:
            self._pending.pop(item.approval_id, None)
        return item.approved

    def pending(self) -> list[dict[str, Any]]:
        with self._lock:
            self._prune_locked()
            return [item.public() for item in self._pending.values()]

    def decide(self, approval_id: str, approved: bool) -> bool:
        with self._lock:
            item = self._pending.pop(approval_id, None)
        if item is None:
            return False
        item.approved = bool(approved)
        item.event.set()
        return True

    def _prune_locked(self) -> None:
        cutoff = time.time() - self.timeout
        for key, item in list(self._pending.items()):
            if item.created < cutoff and not item.event.is_set():
                item.event.set()
                self._pending.pop(key, None)


class WebController:
    """Pure request dispatcher; the HTTP layer only parses and authenticates."""

    def __init__(self, app: App, broker: ConfirmationBroker | None = None,
                 download_signer: DownloadSigner | None = None) -> None:
        self.app = app
        self.broker = broker or ConfirmationBroker()
        self.download_signer = download_signer or DownloadSigner(
            _write_token(app.paths.data / "web-download.key"))

    # ------------------------------------------------------------- dispatch
    def dispatch(self, method: str, path: str, query: dict[str, list[str]],
                 body: dict[str, Any] | None = None) -> tuple[int, dict[str, Any]]:
        try:
            if method == "GET" and path == "/api/state":
                return 200, self.state()
            if method == "POST" and path == "/api/mode":
                return 200, self.set_mode(body or {})
            if method == "GET" and path == "/api/models":
                return 200, self.models()
            if method == "POST" and path == "/api/models/start-engine":
                return 200, self.start_model_engine()
            if method == "POST" and path == "/api/models/select":
                return 200, self.select_model(body or {})
            if method == "POST" and path == "/api/models/pull":
                return 200, self.pull_model(body or {})
            if method == "GET" and path == "/api/tasks":
                return 200, self.tasks(query)
            if method == "POST" and path == "/api/tasks":
                return 202, self.start_task(body or {})
            if path.startswith("/api/tasks/"):
                return self.task_action(method, path, body or {})
            if method == "GET" and path == "/api/tools":
                return 200, {"tools": self.app.tools.describe()}
            if method == "POST" and path == "/api/tools/run":
                return self.run_tool(body or {})
            if method == "GET" and path == "/api/files":
                return 200, self.list_files(query)
            if method == "GET" and path == "/api/files/read":
                return 200, self.read_file(query)
            if method == "POST" and path == "/api/files/write":
                return self.write_file(body or {})
            if method == "POST" and path == "/api/files/mkdir":
                return self.make_dir(body or {})
            if method == "DELETE" and path == "/api/files":
                return self.delete_file(query, body or {})
            if method == "GET" and path == "/api/settings":
                return 200, self.settings()
            if method == "POST" and path == "/api/settings":
                return 200, self.set_setting(body or {})
            if method == "GET" and path == "/api/logs":
                return 200, self.logs(query)
            if method == "GET" and path == "/api/approvals":
                return 200, {"items": self.broker.pending()}
            if path.startswith("/api/approvals/") and method == "POST":
                return self.decide_approval(path, body or {})
            if path.startswith("/api/ssh/"):
                return self.ssh_action(method, path, query, body or {})
            return 404, {"error": "not found"}
        except KeyError as exc:
            return 404, {"error": str(exc)}
        except (ValueError, TypeError) as exc:
            return 400, {"error": str(exc)}
        except SandboxViolation as exc:
            return 403, {"error": f"sandbox denied: {exc}"}
        except ModelUnavailable as exc:
            return 503, {"error": str(exc)}
        except net_guard.NetworkBlocked as exc:
            return 409, {"error": str(exc)}
        except SSHUnavailable as exc:
            return 503, {"error": str(exc)}
        except HostKeyUnverified as exc:
            return 409, {
                "error": str(exc),
                "trust_required": True,
                "host_key_fingerprint": exc.fingerprint,
            }
        except HostKeyMismatch as exc:
            return 409, {
                "error": str(exc),
                "host_key_mismatch": True,
                "expected": exc.expected,
                "actual": exc.actual,
            }
        except ConfirmationRequired as exc:
            return 409, {
                "error": str(exc),
                "confirmation_required": True,
                "command": exc.command,
            }
        except RemotePolicyError as exc:
            return 403, {"error": str(exc)}
        except RemoteFileError as exc:
            return 404, {"error": str(exc)}
        except SSHCommandError as exc:
            return 504, {"error": str(exc)}
        except SSHConnectionError as exc:
            return 502, {"error": str(exc)}
        except OSError as exc:
            return 500, {"error": f"{type(exc).__name__}: {exc}"}

    # ------------------------------------------------------------- state/auth
    def state(self) -> dict[str, Any]:
        state = self.app.state().to_dict()
        state.update({
            "service": "nexus-ui",
            "server_version": __version__,
            "task_count": len(self.app.store.list_tasks(limit=1000)),
            "active_tasks": self.app.runner.active(),
            "tool_count": len(self.app.tools.describe()),
            "audit_count": self.app.audit.count(),
            "audit_healthy": self.app.audit.healthy,
        })
        return state

    def set_mode(self, body: dict[str, Any]) -> dict[str, Any]:
        if "offline" not in body or not isinstance(body["offline"], bool):
            raise ValueError("body.offline must be true or false")
        self.app.set_offline(body["offline"])
        return self.state()

    # ---------------------------------------------------------------- models
    def models(self) -> dict[str, Any]:
        installed: list[dict[str, Any]] = []
        error = ""
        try:
            installed = [m.to_dict() for m in self.app.models.installed()]
        except Exception as exc:
            error = str(exc)
        names = {m["name"] for m in installed}
        active = self.app.models.active()
        catalog = []
        if self.app.models.can_download():
            for model in CATALOG:
                catalog.append({
                    "name": model.name,
                    "size_gb": model.size_gb,
                    "min_ram_gb": model.min_ram_gb,
                    "tools": model.tools,
                    "installed": model.name in names,
                    "strengths": model.strengths,
                })
        available = (not error
                     and (not active or active in names)
                     and (bool(names) if active else True))
        diagnostic = "" if available else self.app.model_diagnostic()
        return {
            "provider": getattr(self.app.adapter, "name", ""),
            "active": active,
            "available": available,
            "error": error,
            "diagnostic": diagnostic,
            "installed": installed,
            "catalog": catalog,
            "can_download": self.app.models.can_download(),
            "offline": self.app.offline,
        }

    def start_model_engine(self) -> dict[str, Any]:
        result = self.app.start_model_engine()
        return {
            "ok": bool(result.get("ok")),
            "name": result.get("name", ""),
            "detail": result.get("detail", ""),
            "diagnostic": self.app.model_diagnostic(),
        }

    def select_model(self, body: dict[str, Any]) -> dict[str, Any]:
        name = str(body.get("name") or "").strip()
        if not name:
            raise ValueError("model name is required")
        self.app.set_model(name)
        return self.models()

    def pull_model(self, body: dict[str, Any]) -> dict[str, Any]:
        name = str(body.get("name") or "").strip()
        if not name:
            raise ValueError("model name is required")
        if self.app.offline:
            raise net_guard.NetworkBlocked(
                "model download requires online mode")
        result = self.app.models.pull(name)
        return {"name": name, "result": result}

    # ----------------------------------------------------------------- tasks
    def tasks(self, query: dict[str, list[str]]) -> dict[str, Any]:
        try:
            limit = max(1, min(200, int((query.get("limit") or ["50"])[0])))
        except ValueError:
            raise ValueError("limit must be an integer") from None
        return {
            "items": self.app.store.list_tasks(limit=limit),
            "active": self.app.runner.active(),
        }

    def start_task(self, body: dict[str, Any]) -> dict[str, Any]:
        goal = str(body.get("goal") or "").strip()
        if not goal:
            raise ValueError("goal is required")
        if len(goal) > 20_000:
            raise ValueError("goal is too long")
        route = self.app.task_router.route(goal, self.app.tools.names())
        if route.mode != MODE_CALCULATE and not self.app.model_available():
            raise ModelUnavailable(self.app.model_diagnostic())
        plan_factory = None
        if body.get("plan", True) and route.use_planner:
            plan_factory = lambda: self.app.plan_for(goal)
        handle = self.app.runner.start(goal, plan_factory=plan_factory)
        return {
            "task_id": handle.task_id,
            "status": "running",
            "route": route.mode,
            "route_reason": route.reason,
            "tools": list(route.tools),
        }

    def task_action(self, method: str, path: str,
                    body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        parts = [unquote(p) for p in path.strip("/").split("/")]
        # api / tasks / <id> [/ cancel|resume]
        if len(parts) < 3 or parts[:2] != ["api", "tasks"]:
            return 404, {"error": "not found"}
        task_id = parts[2]
        if method == "GET" and len(parts) == 3:
            record = self.app.store.get_task(task_id)
            if record is None:
                return 404, {"error": "task not found"}
            return 200, record
        if method == "POST" and len(parts) == 4 and parts[3] == "cancel":
            return 200, {"cancelled": self.app.runner.cancel(task_id)}
        if method == "POST" and len(parts) == 4 and parts[3] == "resume":
            handle = self.app.runner.resume(task_id)
            return 202, {"task_id": handle.task_id, "status": "running"}
        return 404, {"error": "not found"}

    # ------------------------------------------------------------------ tools
    def run_tool(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        name = str(body.get("tool") or "").strip()
        args = body.get("arguments") or {}
        if not name or not isinstance(args, dict):
            raise ValueError("tool and an arguments object are required")
        spec = self.app.tools.get(name)
        if spec is None:
            return 404, {"error": f"unknown tool {name!r}"}
        if spec.dangerous:
            return 409, {
                "error": ("dangerous tools require the Agent confirmation "
                          "flow and cannot be invoked directly here"),
            }
        result = self.app.tools.call(name, args)
        code = 200 if result.ok else (403 if result.denied else 400)
        return code, result.to_dict()

    # ------------------------------------------------------------------ files
    def list_files(self, query: dict[str, list[str]]) -> dict[str, Any]:
        path = (query.get("path") or ["."])[0]
        entries = self.app.sandbox.list_dir(path)
        for entry in entries:
            if entry.get("type") == "file":
                entry["download_url"] = self.download_signer.url(
                    "local", entry["relpath"], base="/api/files/download")
        return {"path": path, "entries": entries}

    def read_file(self, query: dict[str, list[str]]) -> dict[str, Any]:
        path = (query.get("path") or [""])[0]
        if not path:
            raise ValueError("path is required")
        text = self.app.sandbox.read_text(path)
        if len(text.encode("utf-8")) > _MAX_FILE_TEXT:
            raise ValueError("file is too large for the text browser")
        return {
            "path": path,
            "content": text,
            "download_url": self.download_signer.url(
                "local", path, base="/api/files/download"),
        }

    def write_file(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        path = str(body.get("path") or "").strip()
        content = body.get("content")
        if not path or not isinstance(content, str):
            raise ValueError("path and text content are required")
        encoding = str(body.get("encoding") or "text")
        if encoding == "base64":
            try:
                raw = base64.b64decode(content, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError("invalid base64 content") from exc
            if len(raw) > _MAX_FILE_TEXT:
                raise ValueError("content is too large")
            written = self.app.sandbox.write_bytes(
                path, raw, append=bool(body.get("append")))
            size = len(raw)
        elif encoding == "text":
            raw = content.encode("utf-8")
            if len(raw) > _MAX_FILE_TEXT:
                raise ValueError("content is too large")
            written = self.app.sandbox.write_text(
                path, content, append=bool(body.get("append")))
            size = len(raw)
        else:
            raise ValueError("encoding must be 'text' or 'base64'")
        self.app.audit.record("web_file_write", path=path,
                              bytes=size, encoding=encoding)
        return 200, {
            "path": str(written),
            "bytes": size,
            "encoding": encoding,
            "download_url": self.download_signer.url(
                "local", path, base="/api/files/download"),
        }

    def make_dir(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        path = str(body.get("path") or "").strip()
        if not path:
            raise ValueError("path is required")
        created = self.app.sandbox.mkdir(path)
        self.app.audit.record("web_file_mkdir", path=path)
        return 200, {"path": str(created)}

    def delete_file(self, query: dict[str, list[str]],
                    body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        path = (query.get("path") or [""])[0]
        if not path or body.get("confirm") != path:
            raise ValueError("delete requires confirm to exactly match path")
        deleted = self.app.sandbox.delete(path)
        if not deleted:
            return 404, {"error": f"file not found: {path}"}
        self.app.audit.record("web_file_delete", path=path)
        return 200, {"deleted": True, "path": path}

    # --------------------------------------------------------------- settings
    def settings(self) -> dict[str, Any]:
        return {
            "values": {key: self.app.config.get(key) for key in DEFAULTS},
            "rejected": self.app.config.rejected,
            "config_path": str(self.app.config.path),
        }

    def set_setting(self, body: dict[str, Any]) -> dict[str, Any]:
        key = str(body.get("key") or "")
        if key not in DEFAULTS:
            raise ValueError(f"unknown setting {key!r}")
        if "value" not in body:
            raise ValueError("value is required")
        self.app.set_setting(key, body["value"])
        return self.settings()

    # ------------------------------------------------------------------- logs
    def logs(self, query: dict[str, list[str]]) -> dict[str, Any]:
        try:
            limit = max(1, min(500, int((query.get("limit") or ["100"])[0])))
        except ValueError:
            raise ValueError("limit must be an integer") from None
        return {
            "items": self.app.audit.tail(limit),
            "healthy": self.app.audit.healthy,
            "errors": list(self.app.audit.errors),
            "count": self.app.audit.count(),
        }

    def decide_approval(self, path: str, body: dict[str, Any]
                        ) -> tuple[int, dict[str, Any]]:
        approval_id = unquote(path.rsplit("/", 1)[-1])
        if "approved" not in body:
            raise ValueError("approved must be true or false")
        changed = self.broker.decide(approval_id, bool(body["approved"]))
        if not changed:
            return 404, {"error": "approval not found or expired"}
        return 200, {"id": approval_id, "approved": bool(body["approved"])}

    # -------------------------------------------------------------------- ssh
    def ssh_action(self, method: str, path: str,
                   query: dict[str, list[str]],
                   body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        parts = [unquote(p) for p in path.strip("/").split("/")]
        # api / ssh / status
        if method == "GET" and parts == ["api", "ssh", "status"]:
            return 200, self.app.ssh.status()
        if method == "POST" and parts == ["api", "ssh", "servers"]:
            server_id = body.get("id")
            server = self.app.ssh.save_server(
                body, str(server_id) if server_id else None)
            self.app.refresh_ssh_permissions()
            return 200, {"server": server}
        if len(parts) < 4 or parts[:3] != ["api", "ssh", "servers"]:
            return 404, {"error": "not found"}
        server_id = parts[3]
        action = parts[4] if len(parts) > 4 else ""
        if method == "DELETE" and not action:
            deleted = self.app.ssh.delete_server(server_id)
            self.app.refresh_ssh_permissions()
            return (200, {"deleted": True}
                    if deleted else (404, {"error": "server not found"}))
        if method == "POST" and action == "connect":
            if body.get("agent_access"):
                # The simplified console has no command-prefix form. Grant
                # the connected server's Agent capability explicitly here;
                # individual dangerous tool calls still require approval.
                self.app.ssh.save_server({
                    "remote_root": "/",
                    "agent_enabled": True,
                    "allowed_commands": ["*"],
                }, server_id)
                self.app.refresh_ssh_permissions()
            result = self.app.ssh.connect(
                server_id,
                trust_fingerprint=(
                    str(body.get("trust_fingerprint"))
                    if body.get("trust_fingerprint") else None
                ),
            )
            return 200, result
        if method == "POST" and action == "disconnect":
            disconnected = self.app.ssh.disconnect(server_id)
            self.app.refresh_ssh_permissions()
            return 200, {
                "server_id": server_id,
                "disconnected": disconnected,
            }
        if method == "POST" and action == "exec":
            command = str(body.get("command") or "")
            return 200, self.app.ssh.exec_user(
                server_id, command,
                confirmed=bool(body.get("confirmed")),
                timeout=float(body.get("timeout", 30)),
            )
        if method == "GET" and action == "files":
            path = (query.get("path") or ["."])[0]
            result = self.app.ssh.sftp_list(server_id, path)
            for entry in result.get("entries") or []:
                if not entry.get("is_dir"):
                    entry["download_url"] = self.download_signer.url(
                        "ssh", entry["path"], server_id=server_id,
                        base="/api/ssh/files-download")
            return 200, result
        if method == "GET" and action == "files-read":
            path = (query.get("path") or [""])[0]
            return 200, self.app.ssh.sftp_read(server_id, path)
        if method == "POST" and action == "files-upload":
            path = str(body.get("path") or "").strip()
            encoded = body.get("content_base64")
            if not path or not isinstance(encoded, str):
                raise ValueError("path and content_base64 are required")
            try:
                raw = base64.b64decode(encoded, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise ValueError("invalid base64 content") from exc
            return 200, self.app.ssh.sftp_write(server_id, path, raw)
        return 404, {"error": "not found"}


class _Handler(BaseHTTPRequestHandler):
    server_version = "NexusUI/1"

    def do_GET(self) -> None:
        self._handle("GET")

    def do_POST(self) -> None:
        self._handle("POST")

    def do_DELETE(self) -> None:
        self._handle("DELETE")

    def log_message(self, _format: str, *_args: Any) -> None:
        # Never log a path that might contain a query token or private path.
        return

    def _handle(self, method: str) -> None:
        state: _ServerState = self.server.nexus_state  # type: ignore[attr-defined]
        parsed = urlparse(self.path)
        path = unquote(parsed.path)
        if not path.startswith("/api/"):
            if method != "GET":
                self._send(405, {"error": "method not allowed"})
                return
            self._static(path)
            return
        if method == "GET" and path == "/api/files/download":
            self._download(parse_qs(parsed.query, keep_blank_values=True))
            return
        if method == "GET" and path == "/api/ssh/files-download":
            self._ssh_download(parse_qs(parsed.query, keep_blank_values=True))
            return
        if not state.authorized(self.headers):
            self._send(401, {"error": "authentication required"})
            return
        body: dict[str, Any] | None = None
        if method in {"POST", "PUT", "DELETE"}:
            try:
                body = self._read_json()
            except ValueError as exc:
                self._send(400, {"error": str(exc)})
                return
        query = parse_qs(parsed.query, keep_blank_values=True)
        code, payload = state.controller.dispatch(method, path, query, body)
        self._send(code, payload)

    def _read_json(self) -> dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError as exc:
            raise ValueError("invalid Content-Length") from exc
        if length < 0 or length > _MAX_BODY:
            raise ValueError("request body is too large")
        raw = self.rfile.read(length) if length else b"{}"
        try:
            value = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"invalid JSON body: {exc}") from exc
        if not isinstance(value, dict):
            raise ValueError("JSON body must be an object")
        return value

    def _send(self, code: int, payload: dict[str, Any]) -> None:
        raw = json.dumps(payload, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self._security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _download(self, query: dict[str, list[str]]) -> None:
        state: _ServerState = self.server.nexus_state  # type: ignore[attr-defined]
        verified = state.controller.download_signer.verify("local", query)
        if verified is None:
            self._send(403, {"error": "download link is invalid or expired"})
            return
        _server_id, path = verified
        try:
            target = state.controller.app.sandbox.resolve(path)
            if not target.is_file():
                raise FileNotFoundError(path)
            handle = open(target, "rb")
            size = target.stat().st_size
        except (SandboxViolation, ValueError) as exc:
            self._send(403, {"error": str(exc)})
            return
        except (FileNotFoundError, OSError) as exc:
            self._send(404, {"error": str(exc)})
            return
        filename = Path(path).name or "download.bin"
        try:
            with handle:
                self._download_headers(filename, size)
                self._stream(handle)
        except (BrokenPipeError, ConnectionResetError):
            return

    def _ssh_download(self, query: dict[str, list[str]]) -> None:
        state: _ServerState = self.server.nexus_state  # type: ignore[attr-defined]
        verified = state.controller.download_signer.verify("ssh", query)
        if verified is None:
            self._send(403, {"error": "download link is invalid or expired"})
            return
        server_id, path = verified
        manager = state.controller.app.ssh
        filename = Path(path).name or "download.bin"
        try:
            with manager.sftp_download(server_id, path) as (_target, size, handle):
                self._download_headers(filename, size)
                self._stream(handle)
        except (BrokenPipeError, ConnectionResetError):
            return
        except RemoteFileError as exc:
            self._send(404, {"error": str(exc)})
        except RemotePolicyError as exc:
            self._send(403, {"error": str(exc)})
        except net_guard.NetworkBlocked as exc:
            self._send(409, {"error": str(exc)})
        except SSHUnavailable as exc:
            self._send(503, {"error": str(exc)})
        except SSHConnectionError as exc:
            self._send(502, {"error": str(exc)})

    def _download_headers(self, filename: str, size: int) -> None:
        self.send_response(200)
        self._security_headers()
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header(
            "Content-Disposition",
            f"attachment; filename*=UTF-8''{quote(filename)}",
        )
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(size))
        self.end_headers()

    def _stream(self, handle: Any) -> None:
        while True:
            chunk = handle.read(256 * 1024)
            if not chunk:
                break
            self.wfile.write(chunk)
        self.wfile.flush()

    def _static(self, path: str) -> None:
        relative = "index.html" if path in {"", "/"} else path.lstrip("/")
        target = (_ASSETS / relative).resolve()
        try:
            target.relative_to(_ASSETS.resolve())
        except ValueError:
            self.send_error(HTTPStatus.FORBIDDEN)
            return
        if not target.is_file():
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        raw = target.read_bytes()
        content_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if content_type.startswith("text/") or content_type.endswith("javascript"):
            content_type += "; charset=utf-8"
        self.send_response(200)
        self._security_headers()
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; base-uri 'none'; "
            "frame-ancestors 'none'",
        )


class _ServerState:
    def __init__(self, controller: WebController, token: str) -> None:
        self.controller = controller
        self.token = token

    def authorized(self, headers: Any) -> bool:
        supplied = headers.get("X-Nexus-Token") or ""
        if not supplied:
            auth = headers.get("Authorization") or ""
            if auth.lower().startswith("bearer "):
                supplied = auth[7:].strip()
        return bool(supplied) and secrets.compare_digest(supplied, self.token)


class WebServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def create_server(app: App, *, host: str = "127.0.0.1", port: int = 8765,
                  token: str | None = None, tls_cert: str | None = None,
                  tls_key: str | None = None
                  ) -> tuple[WebServer, WebController, str]:
    broker = ConfirmationBroker()
    # App's confirmer was created before this broker. Replace it explicitly so
    # dangerous actions wait for a real browser decision.
    app.confirmer.set_callback(broker.confirm)
    controller = WebController(app, broker)
    effective_token = token or _write_token(app.paths.data / "web.token")
    server = WebServer((host, port), _Handler)
    if bool(tls_cert) != bool(tls_key):
        server.server_close()
        raise ValueError("tls_cert and tls_key must be provided together")
    if tls_cert and tls_key:
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.minimum_version = ssl.TLSVersion.TLSv1_2
        context.load_cert_chain(certfile=tls_cert, keyfile=tls_key)
        server.socket = context.wrap_socket(server.socket, server_side=True)
    server.nexus_state = _ServerState(controller, effective_token)  # type: ignore[attr-defined]
    return server, controller, effective_token


def serve(app: App | None = None, *, host: str = "127.0.0.1", port: int = 8765,
          open_browser: bool = False, tls_cert: str | None = None,
          tls_key: str | None = None) -> int:
    owned = app is None
    application = app or App()
    server, _controller, token = create_server(
        application, host=host, port=port,
        tls_cert=tls_cert, tls_key=tls_key,
    )
    bound_host = "127.0.0.1" if host in {"0.0.0.0", "::"} else host
    scheme = "https" if tls_cert else "http"
    url = f"{scheme}://{bound_host}:{server.server_port}/#token={token}"
    print(f"NEXUS Web UI: {url}")
    if host not in {"127.0.0.1", "localhost", "::1"}:
        if not tls_cert:
            print("WARNING: non-loopback HTTP exposes the access token to "
                  "the network. Use --tls-cert/--tls-key or a TLS reverse proxy.")
        else:
            print("LAN clients: replace 127.0.0.1 with this computer's "
                  "address and keep the #token fragment.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if owned:
            application.close()
    return 0
