"""Secure SSH connection, command and SFTP manager.

SSH is optional: the core agent remains standard-library only. When Paramiko
is installed, credentials are encrypted at rest with Fernet, host keys must be
explicitly pinned and verified, offline mode refuses every connection, and
agent execution requires per-server command prefixes.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import posixpath
import re
import secrets
import shlex
import socket
import stat
import tempfile
import threading
import time
import urllib.parse
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from nexus.core import net_guard

try:
    import paramiko
    from cryptography.fernet import Fernet, InvalidToken
    _IMPORT_ERROR = ""
except ImportError as exc:  # optional dependency
    paramiko = None  # type: ignore[assignment]
    Fernet = None  # type: ignore[assignment]
    InvalidToken = Exception  # type: ignore[assignment,misc]
    _IMPORT_ERROR = f"SSH backend requires the optional 'ssh' dependency: {exc}"


class SSHUnavailable(RuntimeError):
    pass


class SSHConnectionError(RuntimeError):
    pass


class SSHCommandError(RuntimeError):
    pass


class RemoteFileError(RuntimeError):
    pass


class RemotePolicyError(PermissionError):
    pass


class ConfirmationRequired(RuntimeError):
    def __init__(self, command: str) -> None:
        super().__init__("this command requires explicit confirmation")
        self.command = command


class HostKeyUnverified(SSHConnectionError):
    def __init__(self, fingerprint: str) -> None:
        super().__init__(
            f"server host key is not trusted yet: {fingerprint}")
        self.fingerprint = fingerprint


class HostKeyMismatch(SSHConnectionError):
    def __init__(self, expected: str, actual: str) -> None:
        super().__init__(
            f"server host key changed: expected {expected}, got {actual}")
        self.expected = expected
        self.actual = actual


_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_AGENT_SHELL_META = re.compile(r"(?:\|\||&&|[;|`]|\$\(|>|<)")
_HIGH_RISK = re.compile(
    r"(^|[;&|]\s*)(sudo\s+)?("
    r"rm\s+-[^\n]*[rf]|mkfs|dd\s+if=|shutdown|reboot|poweroff|halt|"
    r"diskpart|bcdedit|format\s+[a-z]:|del\s+/[sq]|"
    r"chmod\s+-R\s+777\s+/|chown\s+-R[^\n]*\s+/|"
    r"systemctl\s+(stop|disable|mask)|service\s+\S+\s+stop"
    r")",
    re.I,
)
DEFAULT_AGENT_COMMANDS = (
    "hostname",
    "uptime",
    "whoami",
    "pwd",
    "uname ",
    "df ",
    "free ",
    "ps ",
    "ls ",
    "stat ",
    "readlink ",
)
_STATUS_COMMAND = (
    "LC_ALL=C sh -c '"
    "printf \"HOST\\n\"; (hostname 2>/dev/null || uname -n); "
    "printf \"\\nUPTIME_LOAD\\n\"; uptime 2>/dev/null; "
    "cat /proc/loadavg 2>/dev/null; "
    "printf \"\\nMEMORY\\n\"; (free -h 2>/dev/null || true); "
    "printf \"\\nDISK\\n\"; (df -hP / 2>/dev/null || true); "
    "printf \"\\nCPU_TOP\\n\"; (top -bn1 2>/dev/null | sed -n \"1,12p\") "
    "|| true; "
    "printf \"\\nPROCESSES\\n\"; "
    "(ps -eo pid=,comm=,%cpu=,%mem= --sort=-%cpu 2>/dev/null | head -n 10) "
    "|| true'"
)


def _fingerprint(key: Any) -> str:
    digest = hashlib.sha256(key.asbytes()).digest()
    return "SHA256:" + base64.b64encode(digest).decode("ascii").rstrip("=")


def _normalise_target(
    host_value: Any,
    port_value: Any,
    username_value: Any,
) -> tuple[str, int, str]:
    """Accept the forms users copy from terminals and SSH configs.

    ``ssh://root@host:2222``, ``root@host`` and ``host:2222`` are all common
    pastes into the desktop form. Treating them as literal DNS names produced
    an opaque connect failure even though the separate username/port fields
    already existed.
    """
    raw = str(host_value or "").strip()
    username = str(username_value or "").strip()
    if _CONTROL.search(raw):
        raise ValueError("invalid SSH host")
    try:
        port = int(port_value or 22)
    except (TypeError, ValueError):
        raise ValueError("SSH port must be an integer") from None
    if not raw:
        return "", port, username

    # A bare IPv6 address contains multiple colons and is not a user@host
    # value, so wrapping it in a URL would misparse it.
    looks_like_ipv6 = (
        raw.count(":") >= 2
        and "://" not in raw
        and "@" not in raw
        and not raw.startswith("[")
    )
    if looks_like_ipv6:
        host = raw
    else:
        if "://" in raw and not raw.lower().startswith("ssh://"):
            raise ValueError("SSH host must not include a non-ssh URL scheme")
        candidate = raw if "://" in raw else "ssh://" + raw
        try:
            parsed = urllib.parse.urlsplit(candidate)
            parsed_port = parsed.port
        except ValueError as exc:
            raise ValueError(f"invalid SSH address: {exc}") from exc
        if parsed.scheme.lower() != "ssh":
            raise ValueError("SSH address must use the ssh:// scheme")
        if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
            raise ValueError("SSH host field must not contain a path, query or fragment")
        if parsed.password is not None:
            raise ValueError(
                "do not put the password in the address; use the secret field")
        host = parsed.hostname or ""
        if parsed_port is not None:
            port = parsed_port
        if not username and parsed.username:
            username = urllib.parse.unquote(parsed.username)

    if not host or _CONTROL.search(host) or len(host) > 255:
        raise ValueError("invalid SSH host")
    if not username or _CONTROL.search(username) or len(username) > 128:
        raise ValueError("invalid SSH username")
    if not 1 <= port <= 65535:
        raise ValueError("SSH port must be between 1 and 65535")
    return host, port, username


def _connection_message(host: str, port: int, exc: Exception) -> str:
    detail = str(exc).strip() or type(exc).__name__
    lower = detail.lower()
    if isinstance(exc, socket.gaierror) or "getaddrinfo" in lower:
        return f"cannot resolve SSH host {host!r}; check the address and DNS"
    if ("connection refused" in lower or "unable to connect to port" in lower
            or "actively refused" in lower):
        return (f"SSH connection refused by {host}:{port}; check that sshd "
                "is running, the port is correct, and the firewall allows it")
    if ("timed out" in lower or "timeout" in lower
            or isinstance(exc, (TimeoutError, socket.timeout))):
        return (f"SSH connection to {host}:{port} timed out; check the "
                "network, VPN, security group and server firewall")
    return f"cannot connect to {host}:{port}: {detail}"


class _PinnedKeyPolicy(paramiko.MissingHostKeyPolicy if paramiko else object):
    def __init__(self, expected: str) -> None:
        self.expected = expected

    def missing_host_key(self, client: Any, hostname: str, key: Any) -> None:
        actual = _fingerprint(key)
        if not self.expected:
            raise HostKeyUnverified(actual)
        if not secrets.compare_digest(actual, self.expected):
            raise HostKeyMismatch(self.expected, actual)
        client.get_host_keys().add(hostname, key.get_name(), key)


@dataclass
class _Server:
    server_id: str
    name: str
    host: str
    port: int
    username: str
    auth_type: str
    secret_token: str
    passphrase_token: str
    host_key_fingerprint: str
    remote_root: str
    agent_enabled: bool
    allowed_commands: list[str]
    created: float

    def public(self, connected: bool) -> dict[str, Any]:
        return {
            "id": self.server_id,
            "name": self.name,
            "host": self.host,
            "port": self.port,
            "username": self.username,
            "auth_type": self.auth_type,
            "host_key_fingerprint": self.host_key_fingerprint,
            "host_key_trusted": bool(self.host_key_fingerprint),
            "has_secret": bool(self.secret_token),
            "has_passphrase": bool(self.passphrase_token),
            "remote_root": self.remote_root,
            "agent_enabled": self.agent_enabled,
            "allowed_commands": list(self.allowed_commands),
            "connected": connected,
            "created": self.created,
        }

    def to_storage(self) -> dict[str, Any]:
        return self.__dict__.copy()

    @classmethod
    def from_storage(cls, value: dict[str, Any]) -> "_Server":
        return cls(
            server_id=str(value["server_id"]),
            name=str(value.get("name") or value["host"]),
            host=str(value["host"]),
            port=int(value["port"]),
            username=str(value["username"]),
            auth_type=str(value.get("auth_type") or "password"),
            secret_token=str(value.get("secret_token") or ""),
            passphrase_token=str(value.get("passphrase_token") or ""),
            host_key_fingerprint=str(value.get("host_key_fingerprint") or ""),
            remote_root=str(value.get("remote_root") or "/"),
            agent_enabled=bool(value.get("agent_enabled")),
            allowed_commands=list(value.get("allowed_commands") or []),
            created=float(value.get("created") or time.time()),
        )


class SSHManager:
    def __init__(self, root: Path | str, *, offline_check=lambda: True,
                 audit=None) -> None:
        self.root = Path(root)
        self.offline_check = offline_check
        self.audit = audit
        self._fernet = self._load_key() if self.available else None
        self._servers: dict[str, _Server] = self._load_servers()
        self._sessions: dict[str, Any] = {}
        self._lock = threading.Lock()

    @property
    def available(self) -> bool:
        return paramiko is not None and Fernet is not None

    @property
    def unavailable_reason(self) -> str:
        return _IMPORT_ERROR

    # --------------------------------------------------------------- vault
    def _load_key(self):
        self.root.mkdir(parents=True, exist_ok=True)
        path = self.root / "vault.key"
        if path.is_file():
            try:
                try:
                    os.chmod(path, 0o600)
                except OSError:
                    pass
                return Fernet(path.read_bytes().strip())
            except (OSError, ValueError) as exc:
                raise SSHUnavailable(
                    f"invalid SSH credential key at {path}: {exc}") from exc
        key = Fernet.generate_key()
        fd, tmp = tempfile.mkstemp(dir=self.root, suffix=".key.tmp")
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(key)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, path)
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            raise
        return Fernet(key)

    def _encrypt(self, value: str) -> str:
        if not value:
            return ""
        if self._fernet is None:
            raise SSHUnavailable(self.unavailable_reason)
        return self._fernet.encrypt(value.encode("utf-8")).decode("ascii")

    def _decrypt(self, token: str) -> str:
        if not token:
            return ""
        if self._fernet is None:
            raise SSHUnavailable(self.unavailable_reason)
        try:
            return self._fernet.decrypt(token.encode("ascii")).decode("utf-8")
        except (InvalidToken, ValueError) as exc:
            raise SSHUnavailable(
                "SSH credentials cannot be decrypted by this installation"
            ) from exc

    def _servers_path(self) -> Path:
        return self.root / "servers.json"

    def _load_servers(self) -> dict[str, _Server]:
        if not self.available:
            return {}
        path = self._servers_path()
        if not path.is_file():
            return {}
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}
        if not isinstance(raw, list):
            return {}
        servers: dict[str, _Server] = {}
        for item in raw:
            if not isinstance(item, dict):
                continue
            try:
                server = _Server.from_storage(item)
            except (KeyError, TypeError, ValueError):
                continue
            servers[server.server_id] = server
        return servers

    def _save_servers(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        payload = [s.to_storage() for s in self._servers.values()]
        fd, tmp = tempfile.mkstemp(dir=self.root, suffix=".json.tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self._servers_path())
        except Exception:
            Path(tmp).unlink(missing_ok=True)
            raise

    # ------------------------------------------------------------- servers
    def status(self) -> dict[str, Any]:
        with self._lock:
            servers = [
                server.public(server.server_id in self._sessions)
                for server in self._servers.values()
            ]
        return {
            "available": self.available,
            "reason": self.unavailable_reason,
            "servers": servers,
        }

    def has_agent_servers(self) -> bool:
        return any(s.agent_enabled and s.allowed_commands
                   for s in self._servers.values())

    def connected_agent_servers(self) -> list[dict[str, Any]]:
        """Public metadata for connected servers the Agent may use."""
        connected: list[dict[str, Any]] = []
        with self._lock:
            sessions = dict(self._sessions)
            servers = list(self._servers.values())
        for server in servers:
            client = sessions.get(server.server_id)
            if not server.agent_enabled or not server.allowed_commands or client is None:
                continue
            transport = client.get_transport()
            if transport is not None and transport.is_active():
                connected.append(server.public(True))
        return connected

    def has_connected_agent_servers(self) -> bool:
        return bool(self.connected_agent_servers())

    def has_connected_agent_server(self) -> bool:
        """Compatibility alias matching the Agent runtime predicate."""
        return self.has_connected_agent_servers()

    def _validated(self, value: dict[str, Any],
                   existing: _Server | None = None) -> _Server:
        host, port, username = _normalise_target(
            value.get("host") if existing is None
            else value.get("host", existing.host),
            value.get("port", existing.port if existing else 22),
            value.get("username") if existing is None
            else value.get("username", existing.username),
        )
        auth_type = str(value.get("auth_type",
                                  existing.auth_type if existing else "password"))
        if auth_type not in {"password", "key"}:
            raise ValueError("auth_type must be 'password' or 'key'")
        if (existing is not None and auth_type != existing.auth_type
                and not str(value.get("secret") or "")):
            raise ValueError(
                "changing authentication type requires a new secret")
        remote_root = str(value.get("remote_root",
                                    existing.remote_root if existing else "/"))
        if not remote_root.startswith("/") or _CONTROL.search(remote_root):
            raise ValueError("remote_root must be an absolute POSIX path")
        remote_root = posixpath.normpath(remote_root)
        allowed_raw = value.get(
            "allowed_commands",
            existing.allowed_commands if existing else [],
        )
        if isinstance(allowed_raw, str):
            allowed_raw = re.split(r"[\n,]+", allowed_raw)
        if not isinstance(allowed_raw, list):
            raise ValueError("allowed_commands must be a list or comma string")
        allowed = []
        for prefix in allowed_raw:
            prefix = str(prefix).strip()
            if not prefix:
                continue
            if (len(prefix) > 100 or _CONTROL.search(prefix)
                    or _AGENT_SHELL_META.search(prefix)):
                raise ValueError("invalid allowed command prefix")
            allowed.append(prefix)
        agent_enabled = bool(value.get(
            "agent_enabled", existing.agent_enabled if existing else False))
        if agent_enabled and not allowed:
            # A connected server should be useful without asking the user to
            # understand command-prefix policy. Persist an explicit read-only
            # default; remote writes and dangerous commands stay denied.
            allowed = list(DEFAULT_AGENT_COMMANDS)
        name = str(value.get(
            "name", existing.name if existing else f"{username}@{host}")).strip()
        if not name or len(name) > 120 or _CONTROL.search(name):
            raise ValueError("invalid server name")

        secret_token = existing.secret_token if existing else ""
        if "secret" in value and str(value["secret"]):
            secret_token = self._encrypt(str(value["secret"]))
        if not secret_token:
            raise ValueError(f"{auth_type} secret is required")

        passphrase_token = existing.passphrase_token if existing else ""
        if "passphrase" in value and str(value["passphrase"]):
            passphrase_token = self._encrypt(str(value["passphrase"]))

        return _Server(
            server_id=existing.server_id if existing else secrets.token_hex(6),
            name=name,
            host=host,
            port=port,
            username=username,
            auth_type=auth_type,
            secret_token=secret_token,
            passphrase_token=passphrase_token,
            host_key_fingerprint=(
                existing.host_key_fingerprint if existing else ""
            ),
            remote_root=remote_root,
            agent_enabled=agent_enabled,
            allowed_commands=allowed,
            created=existing.created if existing else time.time(),
        )

    def save_server(self, value: dict[str, Any],
                    server_id: str | None = None) -> dict[str, Any]:
        if not self.available:
            raise SSHUnavailable(self.unavailable_reason)
        with self._lock:
            existing = self._servers.get(server_id) if server_id else None
            if server_id and existing is None:
                raise KeyError(f"no such SSH server: {server_id}")
            server = self._validated(value, existing)
            self._servers[server.server_id] = server
            self._save_servers()
        self._audit("ssh_server_saved", server_id=server.server_id,
                    host=server.host, agent_enabled=server.agent_enabled)
        return server.public(server.server_id in self._sessions)

    def enable_agent(self, server_id: str) -> dict[str, Any]:
        """Grant the Agent the read-only default policy for one connection."""
        with self._lock:
            server = self._servers.get(server_id)
            if server is None:
                raise KeyError(f"no such SSH server: {server_id}")
            if not server.allowed_commands:
                server.allowed_commands = list(DEFAULT_AGENT_COMMANDS)
            server.agent_enabled = True
            self._save_servers()
            public = server.public(server_id in self._sessions)
        self._audit(
            "ssh_agent_enabled", server_id=server_id,
            allowed_commands=len(server.allowed_commands))
        return public

    def delete_server(self, server_id: str) -> bool:
        self.disconnect(server_id)
        with self._lock:
            removed = self._servers.pop(server_id, None)
            if removed is None:
                return False
            self._save_servers()
        self._audit("ssh_server_deleted", server_id=server_id,
                    host=removed.host)
        return True

    def _server(self, server_id: str) -> _Server:
        with self._lock:
            server = self._servers.get(server_id)
        if server is None:
            raise KeyError(f"no such SSH server: {server_id}")
        return server

    def _require_online(self, server: _Server) -> None:
        if self.offline_check():
            raise net_guard.NetworkBlocked(
                "offline mode blocks SSH connections; switch to online mode "
                "before connecting")
        net_guard.policy().check(server.host)

    # ---------------------------------------------------------- connections
    def connect(self, server_id: str, *,
                trust_fingerprint: str | None = None) -> dict[str, Any]:
        if not self.available:
            raise SSHUnavailable(self.unavailable_reason)
        server = self._server(server_id)
        self._require_online(server)
        expected = server.host_key_fingerprint
        if trust_fingerprint:
            trust_fingerprint = trust_fingerprint.strip()
            if expected and not secrets.compare_digest(
                    trust_fingerprint, expected):
                raise HostKeyMismatch(expected, trust_fingerprint)
            expected = trust_fingerprint

        client = paramiko.SSHClient()
        client.set_missing_host_key_policy(_PinnedKeyPolicy(expected))
        secret = self._decrypt(server.secret_token)
        passphrase = self._decrypt(server.passphrase_token)
        try:
            kwargs: dict[str, Any] = {
                "hostname": server.host,
                "port": server.port,
                "username": server.username,
                "timeout": 10,
                "banner_timeout": 10,
                "auth_timeout": 15,
                "look_for_keys": False,
                "allow_agent": False,
            }
            if server.auth_type == "password":
                kwargs["password"] = secret
            else:
                kwargs["pkey"] = self._private_key(secret, passphrase)
            client.connect(**kwargs)
        except (HostKeyUnverified, HostKeyMismatch):
            client.close()
            raise
        except paramiko.AuthenticationException as exc:
            client.close()
            raise SSHConnectionError(
                f"authentication failed for {server.username}@{server.host}"
            ) from exc
        except Exception as exc:
            client.close()
            raise SSHConnectionError(
                _connection_message(server.host, server.port, exc)
            ) from exc

        if expected and not server.host_key_fingerprint:
            with self._lock:
                stored = self._servers.get(server_id)
                if stored is not None:
                    stored.host_key_fingerprint = expected
                    self._save_servers()
        transport = client.get_transport()
        if transport is not None:
            transport.set_keepalive(30)
        with self._lock:
            old = self._sessions.pop(server_id, None)
            if old is not None:
                try:
                    old.close()
                except Exception:
                    pass
            self._sessions[server_id] = client
        self._audit("ssh_connect", server_id=server_id, host=server.host,
                    port=server.port)
        return {
            "server_id": server_id,
            "connected": True,
            "host_key_fingerprint": server.host_key_fingerprint or expected,
        }

    @staticmethod
    def _private_key(secret: str, passphrase: str) -> Any:
        classes = [
            getattr(paramiko, "Ed25519Key", None),
            getattr(paramiko, "RSAKey", None),
            getattr(paramiko, "ECDSAKey", None),
        ]
        last_error: Exception | None = None
        for cls in classes:
            if cls is None:
                continue
            try:
                return cls.from_private_key(
                    io.StringIO(secret), password=passphrase or None)
            except Exception as exc:
                last_error = exc
        raise SSHConnectionError(
            f"cannot parse SSH private key: {last_error or 'unsupported key'}"
        )

    def disconnect(self, server_id: str) -> bool:
        with self._lock:
            client = self._sessions.pop(server_id, None)
        if client is None:
            return False
        try:
            client.close()
        except Exception:
            pass
        self._audit("ssh_disconnect", server_id=server_id)
        return True

    def disconnect_all(self) -> None:
        with self._lock:
            ids = list(self._sessions)
        for server_id in ids:
            self.disconnect(server_id)

    def _session(self, server_id: str) -> tuple[_Server, Any]:
        server = self._server(server_id)
        with self._lock:
            client = self._sessions.get(server_id)
        if client is None:
            raise SSHConnectionError(
                f"SSH server {server.name!r} is not connected")
        transport = client.get_transport()
        if transport is None or not transport.is_active():
            self.disconnect(server_id)
            raise SSHConnectionError(
                f"SSH connection to {server.name!r} is no longer active")
        return server, client

    # ------------------------------------------------------------ execution
    def exec_user(self, server_id: str, command: str, *,
                  confirmed: bool = False, timeout: float = 30.0) -> dict[str, Any]:
        command = (command or "").strip()
        if not command or len(command) > 4000 or "\x00" in command:
            raise ValueError("command must be 1..4000 characters")
        if _HIGH_RISK.search(command) and not confirmed:
            raise ConfirmationRequired(command)
        return self._exec(server_id, command, authorized=False, timeout=timeout)

    def _agent_server(self, selector: str = "") -> _Server:
        """Resolve the user's or model's server selector to one live session.

        The common case has exactly one connected server. Requiring its opaque
        id made small models stall even though the desktop already showed a
        live connection.
        """
        selector = (selector or "").strip()
        with self._lock:
            servers = list(self._servers.values())
            sessions = dict(self._sessions)

        if selector:
            candidates = [
                server for server in servers
                if selector in {
                    server.server_id,
                    server.name,
                    server.host,
                    f"{server.username}@{server.host}",
                    f"{server.host}:{server.port}",
                }
            ]
            if not candidates:
                raise KeyError(f"no such SSH server: {selector}")
            server = candidates[0]
        else:
            live = []
            for server in servers:
                client = sessions.get(server.server_id)
                transport = client.get_transport() if client is not None else None
                if (server.agent_enabled and server.allowed_commands
                        and transport is not None and transport.is_active()):
                    live.append(server)
            if not live:
                raise SSHConnectionError(
                    "no connected SSH server with Agent access is available")
            if len(live) > 1:
                names = ", ".join(
                    f"{server.name} ({server.server_id})" for server in live)
                raise RemotePolicyError(
                    "multiple SSH servers are connected; specify server_id "
                    f"from: {names}")
            server = live[0]

        if not server.agent_enabled:
            raise RemotePolicyError(
                f"agent execution is disabled for SSH server {server.name!r}")
        # _session also proves that the connection is still active and evicts
        # a stale session instead of attempting a command on a dead socket.
        self._session(server.server_id)
        return server

    def agent_exec(self, server_id: str = "", command: str = "") -> dict[str, Any]:
        server = self._agent_server(server_id)
        command = (command or "").strip()
        if not command or "\n" in command or len(command) > 1000:
            raise RemotePolicyError(
                "agent SSH commands must be a single line up to 1000 chars")
        if _AGENT_SHELL_META.search(command):
            raise RemotePolicyError(
                "agent SSH commands cannot contain shell chaining or "
                "redirection operators")
        if ("*" not in server.allowed_commands
                and not any(command.startswith(prefix)
                            for prefix in server.allowed_commands)):
            raise RemotePolicyError(
                f"command does not start with any allowed prefix for "
                f"{server.name!r}")
        return self._exec(server.server_id, command, authorized=True)

    def agent_status(self, server_id: str = "") -> dict[str, Any]:
        """Return real host, resource, process and load information."""
        server = self._agent_server(server_id)
        result = self._exec(
            server.server_id, _STATUS_COMMAND, authorized=True, timeout=20.0)
        stdout = str(result.get("stdout") or "").strip()
        stderr = str(result.get("stderr") or "").strip()
        if not stdout:
            detail = stderr or "remote command returned no data"
            raise SSHCommandError(
                f"status query on {server.name!r} returned no data: {detail}")
        lines = [
            f"已在 {server.name} ({server.host}) 实际执行只读状态查询。",
            stdout[:6000],
        ]
        if stderr:
            lines.append(f"远程 stderr:\n{stderr[:1000]}")
        return {
            "server_id": server.server_id,
            "host": server.host,
            "summary": "\n".join(lines),
            "output": stdout,
            "stderr": stderr,
            "exit_status": result.get("exit_status"),
            "duration_ms": result.get("duration_ms"),
        }

    def agent_find_path(
        self, pattern: str = "nexus", server_id: str = "",
    ) -> dict[str, Any]:
        """Find an installed item by a validated name in common remote roots."""
        value = str(pattern or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]{0,63}", value):
            raise RemotePolicyError(
                "path query must be a 1..64 character name without slashes "
                "or shell syntax")
        server = self._agent_server(server_id)
        match = shlex.quote(f"*{value}*")
        command = (
            "for root in \"$HOME\" /opt /srv /app /var/www /home "
            "/usr/local; do "
            "if [ -d \"$root\" ]; then "
            f"find \"$root\" -maxdepth 5 -iname {match} -print 2>/dev/null; "
            "fi; done | head -n 80"
        )
        result = self._exec(
            server.server_id, command, authorized=True, timeout=30.0)
        matches: list[str] = []
        for line in str(result.get("stdout") or "").splitlines():
            path = line.strip()
            if path.startswith("/") and path not in matches:
                matches.append(path)
        if matches:
            body = "\n".join(f"- {path}" for path in matches)
            summary = (
                f"已在 {server.name} ({server.host}) 的常见目录中查找名称包含 "
                f"{value!r} 的路径，共找到 {len(matches)} 项：\n{body}"
            )
        else:
            summary = (
                f"已在 {server.name} ({server.host}) 的常见目录中实际查找名称"
                f"包含 {value!r} 的路径，但没有找到匹配项。"
            )
        return {
            "server_id": server.server_id,
            "host": server.host,
            "pattern": value,
            "matches": matches,
            "summary": summary,
            "exit_status": result.get("exit_status"),
            "duration_ms": result.get("duration_ms"),
        }

    def _exec(self, server_id: str, command: str, *, authorized: bool,
              timeout: float = 30.0) -> dict[str, Any]:
        server, client = self._session(server_id)
        self._require_online(server)
        transport = client.get_transport()
        if transport is None:
            raise SSHConnectionError("SSH transport is unavailable")
        started = time.monotonic()
        try:
            channel = transport.open_session(timeout=10)
            channel.settimeout(0.2)
            channel.exec_command(command)
        except (paramiko.SSHException, OSError) as exc:
            raise SSHConnectionError(
                f"cannot start command on {server.name!r}: {exc}") from exc
        out = bytearray()
        err = bytearray()
        truncated = False
        timed_out = False
        limit = 200_000
        while True:
            while channel.recv_ready():
                chunk = channel.recv(32768)
                if len(out) + len(chunk) > limit:
                    out.extend(chunk[:max(0, limit - len(out))])
                    truncated = True
                    break
                out.extend(chunk)
            while channel.recv_stderr_ready():
                chunk = channel.recv_stderr(32768)
                if len(err) + len(chunk) > limit:
                    err.extend(chunk[:max(0, limit - len(err))])
                    truncated = True
                    break
                err.extend(chunk)
            if truncated:
                channel.close()
                break
            if channel.exit_status_ready():
                break
            if time.monotonic() - started > timeout:
                timed_out = True
                channel.close()
                break
            time.sleep(0.03)
        try:
            exit_status = channel.recv_exit_status()
        except Exception:
            exit_status = -1
        finally:
            try:
                channel.close()
            except Exception:
                pass
        duration = round(time.monotonic() - started, 3)
        result = {
            "server_id": server_id,
            "host": server.host,
            "command": command,
            "stdout": out.decode("utf-8", "replace"),
            "stderr": err.decode("utf-8", "replace"),
            "exit_status": exit_status,
            "truncated": truncated,
            "timed_out": timed_out,
            "duration_ms": round(duration * 1000, 1),
            "authorized": authorized,
        }
        self._audit(
            "ssh_exec",
            server_id=server_id,
            host=server.host,
            command=command,
            authorized=authorized,
            exit_status=exit_status,
            timed_out=timed_out,
            duration_ms=result["duration_ms"],
        )
        if timed_out:
            raise SSHCommandError(
                f"SSH session exists, but the remote command did not return "
                f"within {timeout:g}s on {server.name!r}")
        return result

    # ---------------------------------------------------------- remote files
    def _target(self, server: _Server, relative: str) -> str:
        relative = (relative or ".").strip()
        if "\x00" in relative or len(relative) > 2000:
            raise RemotePolicyError("invalid remote path")
        root = posixpath.normpath(server.remote_root)
        target = posixpath.normpath(
            posixpath.join(root, relative.lstrip("/")))
        if target != root and not target.startswith(root.rstrip("/") + "/"):
            raise RemotePolicyError("remote path escapes the configured root")
        return target

    @staticmethod
    def _reject_symlinks(sftp: Any, root: str, target: str) -> None:
        try:
            root_info = sftp.lstat(root)
        except FileNotFoundError:
            root_info = None
        if root_info is not None and stat.S_ISLNK(root_info.st_mode):
            raise RemotePolicyError("remote_root must not be a symlink")
        rel = posixpath.relpath(target, root)
        if rel == ".":
            current = root
        else:
            current = root
            parts = rel.split("/")
            for index, _part in enumerate(parts):
                current = posixpath.join(current, parts[index])
                try:
                    info = sftp.lstat(current)
                except FileNotFoundError:
                    break
                if stat.S_ISLNK(info.st_mode):
                    raise RemotePolicyError(
                        f"remote symlink is not followed: {current}")

    def sftp_list(self, server_id: str, path: str = ".") -> dict[str, Any]:
        server, client = self._session(server_id)
        self._require_online(server)
        target = self._target(server, path)
        try:
            with client.open_sftp() as sftp:
                self._reject_symlinks(sftp, server.remote_root, target)
                entries = []
                for item in sftp.listdir_attr(target):
                    entries.append({
                        "name": item.filename,
                        "size": int(item.st_size or 0),
                        "is_dir": stat.S_ISDIR(item.st_mode),
                        "is_symlink": stat.S_ISLNK(item.st_mode),
                        "path": posixpath.relpath(
                            posixpath.join(target, item.filename),
                            server.remote_root),
                    })
        except FileNotFoundError as exc:
            raise RemoteFileError(f"remote path not found: {target}") from exc
        except paramiko.SSHException as exc:
            raise SSHConnectionError(f"SFTP list failed: {exc}") from exc
        result = {"server_id": server_id, "path": target, "entries": entries}
        self._audit("ssh_file_list", server_id=server_id, path=target,
                    entries=len(entries))
        return result

    def sftp_read(self, server_id: str, path: str,
                  limit: int = 5_000_000) -> dict[str, Any]:
        server, client = self._session(server_id)
        self._require_online(server)
        target = self._target(server, path)
        try:
            with client.open_sftp() as sftp:
                self._reject_symlinks(sftp, server.remote_root, target)
                with sftp.open(target, "rb") as fh:
                    raw = fh.read(limit + 1)
        except FileNotFoundError as exc:
            raise RemoteFileError(f"remote file not found: {target}") from exc
        except paramiko.SSHException as exc:
            raise SSHConnectionError(f"SFTP read failed: {exc}") from exc
        if len(raw) > limit:
            raise RemotePolicyError(
                f"remote file exceeds the {limit} byte browser limit")
        self._audit("ssh_file_read", server_id=server_id, path=target,
                    bytes=len(raw))
        return {
            "server_id": server_id,
            "path": target,
            "size": len(raw),
            "content_base64": base64.b64encode(raw).decode("ascii"),
        }

    @contextmanager
    def sftp_download(self, server_id: str, path: str):
        """Stream a remote file without buffering it in memory."""
        server, client = self._session(server_id)
        self._require_online(server)
        target = self._target(server, path)
        sftp = client.open_sftp()
        handle = None
        try:
            self._reject_symlinks(sftp, server.remote_root, target)
            info = sftp.stat(target)
            if stat.S_ISDIR(info.st_mode):
                raise RemoteFileError(f"remote path is a directory: {target}")
            size = int(info.st_size or 0)
            handle = sftp.open(target, "rb")
            self._audit("ssh_file_download", server_id=server_id,
                        path=target, bytes=size)
            yield target, size, handle
        except FileNotFoundError as exc:
            raise RemoteFileError(f"remote file not found: {target}") from exc
        except paramiko.SSHException as exc:
            raise SSHConnectionError(f"SFTP download failed: {exc}") from exc
        finally:
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass
            try:
                sftp.close()
            except Exception:
                pass

    def sftp_write(self, server_id: str, path: str, content: bytes) -> dict[str, Any]:
        if len(content) > 5_000_000:
            raise RemotePolicyError("remote upload exceeds the 5 MB browser limit")
        server, client = self._session(server_id)
        self._require_online(server)
        target = self._target(server, path)
        if not target or target == server.remote_root:
            raise RemotePolicyError("remote file path is required")
        try:
            with client.open_sftp() as sftp:
                self._reject_symlinks(sftp, server.remote_root, target)
                with sftp.open(target, "wb") as fh:
                    fh.write(content)
        except FileNotFoundError as exc:
            raise RemoteFileError(
                f"remote directory does not exist for {target}") from exc
        except paramiko.SSHException as exc:
            raise SSHConnectionError(f"SFTP write failed: {exc}") from exc
        self._audit("ssh_file_write", server_id=server_id, path=target,
                    bytes=len(content))
        return {"server_id": server_id, "path": target, "bytes": len(content)}

    def sftp_upload_file(self, server_id: str, remote_path: str,
                         local_path: str) -> dict[str, Any]:
        """Stream a local file to the server without a browser size limit."""
        server, client = self._session(server_id)
        self._require_online(server)
        target = self._target(server, remote_path)
        if target == server.remote_root:
            raise RemotePolicyError("remote file path is required")
        total = 0
        try:
            with open(local_path, "rb") as source:
                with client.open_sftp() as sftp:
                    self._reject_symlinks(sftp, server.remote_root, target)
                    with sftp.open(target, "wb") as destination:
                        while True:
                            chunk = source.read(256 * 1024)
                            if not chunk:
                                break
                            destination.write(chunk)
                            total += len(chunk)
        except FileNotFoundError as exc:
            raise RemoteFileError(f"local file not found: {local_path}") from exc
        except paramiko.SSHException as exc:
            raise SSHConnectionError(f"SFTP upload failed: {exc}") from exc
        self._audit("ssh_file_upload", server_id=server_id, path=target,
                    bytes=total)
        return {"server_id": server_id, "path": target, "bytes": total}

    def _audit(self, event: str, **fields: Any) -> None:
        if self.audit is not None:
            self.audit.record(event, **fields)
