"""Real Paramiko client/server tests for SSH command and SFTP support."""

from __future__ import annotations

import io
import http.client
import json
import os
import posixpath
import socket
import threading
import time
from pathlib import Path

import pytest

paramiko = pytest.importorskip("paramiko")

from nexus.core import net_guard
from nexus.ssh.manager import (
    DEFAULT_AGENT_COMMANDS,
    ConfirmationRequired,
    HostKeyMismatch,
    HostKeyUnverified,
    RemotePolicyError,
    SSHCommandError,
    SSHManager,
)


class _Handle(paramiko.SFTPHandle):
    def __init__(self, file_obj, flags):
        super().__init__(flags)
        self._file = file_obj
        if "r" in file_obj.mode or "+" in file_obj.mode:
            self.readfile = file_obj
        if any(char in file_obj.mode for char in ("w", "a", "+")):
            self.writefile = file_obj

    def stat(self):
        return paramiko.SFTPAttributes.from_stat(
            os.fstat(self._file.fileno()))


class _SFTP(paramiko.SFTPServerInterface):
    def __init__(self, server, *args, root: Path, **kwargs):
        super().__init__(server, *args, **kwargs)
        self.root = root

    def canonicalize(self, path):
        clean = posixpath.normpath("/" + str(path or "").lstrip("/"))
        if clean.startswith("/../"):
            return None
        return clean

    def _real(self, path):
        clean = self.canonicalize(path)
        if clean is None:
            return None
        return self.root / clean.lstrip("/")

    def list_folder(self, path):
        target = self._real(path)
        try:
            out = []
            for name in os.listdir(target):
                info = paramiko.SFTPAttributes.from_stat(
                    os.lstat(target / name), filename=name)
                out.append(info)
            return out
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def stat(self, path):
        return self.lstat(path)

    def lstat(self, path):
        try:
            return paramiko.SFTPAttributes.from_stat(
                os.lstat(self._real(path)))
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)

    def open(self, path, flags, attr):
        target = self._real(path)
        accmode = flags & os.O_ACCMODE
        if accmode == os.O_WRONLY:
            mode = "ab" if flags & os.O_APPEND else "wb"
        else:
            mode = "rb"
        try:
            fh = open(target, mode, buffering=0)
            return _Handle(fh, flags)
        except OSError as exc:
            return paramiko.SFTPServer.convert_errno(exc.errno)


class _ServerInterface(paramiko.ServerInterface):
    def __init__(self, root: Path, allowed_key: paramiko.PKey, transport):
        self.root = root
        self.allowed_key = allowed_key
        self.transport_ref = transport

    def check_auth_password(self, username, password):
        if username == "tester" and password == "secret-pass":
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def check_auth_publickey(self, username, key):
        if username == "tester" and key.get_base64() == self.allowed_key.get_base64():
            return paramiko.AUTH_SUCCESSFUL
        return paramiko.AUTH_FAILED

    def get_allowed_auths(self, username):
        return "password,publickey"

    def check_channel_request(self, kind, chanid):
        if kind == "session":
            return paramiko.OPEN_SUCCEEDED
        return paramiko.OPEN_FAILED_ADMINISTRATIVELY_PROHIBITED

    def check_channel_exec_request(self, channel, command):
        text = command.decode("utf-8", "replace")
        if text == "echo __hang__":
            return True

        def reply():
            # Let the transport send the exec-success response before the
            # short-lived channel closes.
            time.sleep(0.05)
            channel.sendall((f"ran:{text}\n").encode("utf-8"))
            channel.sendall_stderr(b"")
            channel.send_exit_status(0)

        threading.Thread(target=reply, daemon=True).start()
        return True

class _LocalSSHServer:
    def __init__(self, root: Path):
        self.root = root
        self.host_key = paramiko.RSAKey.generate(2048)
        self.client_key = paramiko.RSAKey.generate(2048)
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(5)
        self.sock.settimeout(0.2)
        self.port = self.sock.getsockname()[1]
        self.stop = threading.Event()
        self.transports = []
        self.channels = []
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self.stop.is_set():
            try:
                conn, _addr = self.sock.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(
                target=self._connection, args=(conn,), daemon=True).start()

    def _connection(self, conn):
        transport = paramiko.Transport(conn)
        transport.add_server_key(self.host_key)
        transport.set_subsystem_handler(
            "sftp", paramiko.SFTPServer, sftp_si=_SFTP, root=self.root)
        self.transports.append(transport)
        server = _ServerInterface(self.root, self.client_key, transport)
        try:
            transport.start_server(server=server)
            while transport.is_active() and not self.stop.is_set():
                channel = transport.accept(0.2)
                if channel is not None:
                    # Paramiko closes a server-side Channel when the last
                    # Python reference disappears, even though the SSH channel
                    # is still in use by the request callback.
                    self.channels.append(channel)
        except Exception:
            pass
        finally:
            try:
                transport.close()
            except Exception:
                pass

    def fingerprint(self):
        digest = __import__("hashlib").sha256(
            self.host_key.asbytes()).digest()
        import base64
        return "SHA256:" + base64.b64encode(digest).decode().rstrip("=")

    def close(self):
        self.stop.set()
        try:
            self.sock.close()
        except OSError:
            pass
        for transport in self.transports:
            try:
                transport.close()
            except Exception:
                pass
        for channel in self.channels:
            try:
                channel.close()
            except Exception:
                pass
        self.thread.join(timeout=3)


@pytest.fixture
def ssh_server(tmp_path):
    root = tmp_path / "remote-root"
    root.mkdir()
    (root / "existing.txt").write_text("existing", encoding="utf-8")
    server = _LocalSSHServer(root)
    net_guard.set_offline(False)
    try:
        yield server
    finally:
        server.close()
        net_guard.set_offline(True)


def _password_manager(tmp_path):
    return SSHManager(tmp_path / "ssh", offline_check=lambda: False)


def _save_password_server(manager, server):
    return manager.save_server({
        "host": "127.0.0.1",
        "port": server.port,
        "username": "tester",
        "auth_type": "password",
        "secret": "secret-pass",
        "remote_root": "/",
        "agent_enabled": True,
        "allowed_commands": ["echo "],
    })


def test_host_key_must_be_verified_on_first_connect(tmp_path, ssh_server):
    manager = _password_manager(tmp_path)
    saved = _save_password_server(manager, ssh_server)
    with pytest.raises(HostKeyUnverified) as exc:
        manager.connect(saved["id"])
    assert exc.value.fingerprint == ssh_server.fingerprint()

    connected = manager.connect(
        saved["id"], trust_fingerprint=ssh_server.fingerprint())
    assert connected["connected"] is True
    assert manager.status()["servers"][0]["host_key_trusted"] is True

    wrong = "SHA256:" + "A" * 43
    with pytest.raises(HostKeyMismatch):
        manager.connect(saved["id"], trust_fingerprint=wrong)
    manager.disconnect_all()


def test_password_auth_command_policy_and_sftp(tmp_path, ssh_server):
    manager = _password_manager(tmp_path)
    saved = _save_password_server(manager, ssh_server)
    manager.connect(saved["id"], trust_fingerprint=ssh_server.fingerprint())

    result = manager.exec_user(saved["id"], "echo hello")
    assert "ran:echo hello" in result["stdout"]
    assert result["exit_status"] == 0

    with pytest.raises(ConfirmationRequired):
        manager.exec_user(saved["id"], "rm -rf /")
    confirmed = manager.exec_user(
        saved["id"], "rm -rf /", confirmed=True)
    assert confirmed["exit_status"] == 0

    allowed = manager.agent_exec(saved["id"], "echo remote-safe")
    assert "ran:echo remote-safe" in allowed["stdout"]
    with pytest.raises(RemotePolicyError):
        manager.agent_exec(saved["id"], "cat /etc/passwd")
    with pytest.raises(RemotePolicyError, match="chaining"):
        manager.agent_exec(saved["id"], "echo safe; rm -rf /")

    manager.sftp_write(saved["id"], "uploaded.txt", b"from-browser")
    assert (ssh_server.root / "uploaded.txt").read_bytes() == b"from-browser"
    listing = manager.sftp_list(saved["id"], ".")
    assert "uploaded.txt" in {entry["name"] for entry in listing["entries"]}
    import base64
    read = manager.sftp_read(saved["id"], "uploaded.txt")
    assert base64.b64decode(read["content_base64"]) == b"from-browser"
    with manager.sftp_download(saved["id"], "uploaded.txt") as (
            _target, size, stream):
        assert size == len(b"from-browser")
        assert stream.read() == b"from-browser"
    manager.disconnect_all()


def test_command_timeout_reports_the_live_ssh_session(tmp_path, ssh_server):
    manager = _password_manager(tmp_path)
    saved = _save_password_server(manager, ssh_server)
    manager.connect(saved["id"], trust_fingerprint=ssh_server.fingerprint())

    with pytest.raises(SSHCommandError, match="SSH session exists") as exc:
        manager.exec_user(saved["id"], "echo __hang__", timeout=0.1)

    assert "did not return within 0.1s" in str(exc.value)
    # A timed-out remote command must not destroy a still-valid transport.
    after = manager.exec_user(saved["id"], "echo still-connected")
    assert "ran:echo still-connected" in after["stdout"]
    manager.disconnect_all()


def test_connection_question_uses_real_ssh_without_a_model(
        tmp_path, ssh_server):
    from nexus.core.app import App

    app = App(root=tmp_path / "connection-app")
    app.set_offline(False)
    try:
        saved = app.ssh.save_server({
            "host": "127.0.0.1",
            "port": ssh_server.port,
            "username": "tester",
            "auth_type": "password",
            "secret": "secret-pass",
            "remote_root": "/",
            "agent_enabled": True,
            "allowed_commands": ["uptime"],
        })
        app.ssh.connect(
            saved["id"], trust_fingerprint=ssh_server.fingerprint())
        app.refresh_ssh_permissions()

        result = app._loop().run("你好 看看有没有连上我的服务器")

        assert result.status == "finished"
        assert result.route == "ssh_status"
        assert result.diagnostics["model_invoked"] is False
        assert [step.tool for step in result.steps] == ["ssh_status"]
        assert "实际执行只读状态查询" in result.summary
    finally:
        app.close()


def test_agent_can_use_the_only_connected_server_without_an_id(
        tmp_path, ssh_server):
    manager = _password_manager(tmp_path)
    saved = _save_password_server(manager, ssh_server)
    manager.connect(saved["id"], trust_fingerprint=ssh_server.fingerprint())

    connected = manager.connected_agent_servers()
    assert [item["id"] for item in connected] == [saved["id"]]
    result = manager.agent_exec("", "echo automatic-server")
    assert "ran:echo automatic-server" in result["stdout"]
    assert result["authorized"] is True
    manager.save_server({"allowed_commands": ["*"]}, saved["id"])
    wildcard = manager.agent_exec("", "pwd")
    assert "ran:pwd" in wildcard["stdout"]
    manager.disconnect_all()


def test_private_key_auth_and_symlink_escape_protection(tmp_path, ssh_server):
    manager = _password_manager(tmp_path)
    buffer = io.StringIO()
    ssh_server.client_key.write_private_key(buffer)
    saved = manager.save_server({
        "host": "127.0.0.1",
        "port": ssh_server.port,
        "username": "tester",
        "auth_type": "key",
        "secret": buffer.getvalue(),
        "remote_root": "/",
    })
    manager.connect(saved["id"], trust_fingerprint=ssh_server.fingerprint())
    assert manager.exec_user(saved["id"], "whoami")["exit_status"] == 0

    outside = tmp_path / "outside-secret"
    outside.write_text("secret", encoding="utf-8")
    try:
        (ssh_server.root / "link").symlink_to(outside)
    except OSError:
        pytest.skip("symlinks unavailable")
    with pytest.raises(RemotePolicyError, match="symlink"):
        manager.sftp_read(saved["id"], "link")
    manager.disconnect_all()


def test_offline_mode_refuses_ssh_before_host_key_exchange(tmp_path, ssh_server):
    manager = SSHManager(tmp_path / "ssh", offline_check=lambda: True)
    saved = _save_password_server(manager, ssh_server)
    with pytest.raises(net_guard.NetworkBlocked, match="switch to online"):
        manager.connect(saved["id"])


def test_pasted_ssh_url_is_normalised_and_connects(tmp_path, ssh_server):
    manager = _password_manager(tmp_path)
    saved = manager.save_server({
        "host": f"ssh://tester@127.0.0.1:{ssh_server.port}/",
        "port": 22,
        "username": "",
        "auth_type": "password",
        "secret": "secret-pass",
        "remote_root": "/",
    })
    assert saved["host"] == "127.0.0.1"
    assert saved["port"] == ssh_server.port
    assert saved["username"] == "tester"

    connected = manager.connect(
        saved["id"], trust_fingerprint=ssh_server.fingerprint())
    assert connected["connected"] is True
    assert "ran:echo pasted" in manager.exec_user(
        saved["id"], "echo pasted")["stdout"]
    manager.disconnect_all()


def test_app_registers_agent_ssh_tool_with_least_privilege(tmp_path, ssh_server):
    from nexus.core.app import App

    app = App(root=tmp_path / "app")
    try:
        assert app.tools.get("ssh_exec") is not None
        saved = app.ssh.save_server({
            "host": "127.0.0.1",
            "port": ssh_server.port,
            "username": "tester",
            "auth_type": "password",
            "secret": "secret-pass",
            "remote_root": "/",
            "agent_enabled": True,
            "allowed_commands": ["uptime"],
        })
        app.refresh_ssh_permissions()
        assert "network" in app.permissions.as_list()
        ssh_tool = app.tools.get("ssh_exec")
        assert ssh_tool.dangerous is True
        assert ssh_tool.parameters["required"] == ["command"]
        assert saved["agent_enabled"] is True
    finally:
        app.close()


def test_agent_can_operate_connected_server_without_server_id(
        tmp_path, ssh_server):
    from nexus.core.app import App
    from nexus.model.adapter import ChatReply, ModelInfo, ToolCall

    class Scripted:
        name = "scripted"
        model = "scripted-model"

        def __init__(self):
            self.replies = [
                ChatReply(tool_calls=[
                    ToolCall("ssh_exec", {"command": "echo agent-auto"}),
                ], model=self.model),
                ChatReply(tool_calls=[
                    ToolCall("finish", {"summary": "远程检查完成"}),
                ], model=self.model),
            ]
            self.tool_names = []

        def available(self):
            return True

        def list_models(self):
            return [ModelInfo(name=self.model)]

        def supports_tools(self, model):
            return True

        def unload(self, model):
            return False

        def chat(self, messages, *, tools=None, temperature=None,
                 max_tokens=None):
            self.tool_names.append({
                (item.get("function") or {}).get("name")
                for item in (tools or [])
            })
            return self.replies.pop(0)

    adapter = Scripted()
    app = App(root=tmp_path / "agent-ssh", adapter=adapter)
    try:
        app.set_offline(False)
        app.confirmer.set_callback(lambda _action, _detail: True)
        saved = app.ssh.save_server({
            "host": "127.0.0.1",
            "port": ssh_server.port,
            "username": "tester",
            "auth_type": "password",
            "secret": "secret-pass",
            "remote_root": "/",
            "agent_enabled": True,
            "allowed_commands": ["*"],
        })
        app.ssh.connect(
            saved["id"], trust_fingerprint=ssh_server.fingerprint())
        app.refresh_ssh_permissions()

        result = app._loop().run(
            "SSH 连接远程服务器并执行 echo agent-auto")
        assert result.status == "finished"
        assert result.route == "agent"
        assert "agent-auto" in result.summary
        assert "ran:echo agent-auto" in result.steps[0].output
        assert "ssh_exec" in adapter.tool_names[0]
        description = app.tools.get("ssh_exec").description
        assert "tester@127.0.0.1" in description
    finally:
        app.close()


def test_agent_defaults_are_readonly_and_auto_select_the_connected_server(
        tmp_path, ssh_server):
    manager = _password_manager(tmp_path)
    saved = manager.save_server({
        "host": "127.0.0.1",
        "port": ssh_server.port,
        "username": "tester",
        "auth_type": "password",
        "secret": "secret-pass",
        "remote_root": "/",
        "agent_enabled": False,
    })
    assert saved["agent_enabled"] is False

    enabled = manager.enable_agent(saved["id"])
    assert enabled["agent_enabled"] is True
    assert enabled["allowed_commands"] == list(DEFAULT_AGENT_COMMANDS)
    assert "rm " not in enabled["allowed_commands"]

    manager.connect(saved["id"], trust_fingerprint=ssh_server.fingerprint())
    status = manager.agent_status()
    assert status["server_id"] == saved["id"]
    assert "HOST" in status["output"]
    assert "100%" not in status["summary"]

    found = manager.agent_find_path("nexus")
    assert found["pattern"] == "nexus"
    assert found["matches"] == []
    assert "没有找到" in found["summary"]
    manager.disconnect_all()


def test_web_connect_enables_agent_and_returns_real_remote_output(
        tmp_path, ssh_server):
    from nexus.core.app import App
    from nexus.ui.web import create_server

    app = App(root=tmp_path / "web-connect-home")
    app.set_offline(False)
    server, controller, _token = create_server(
        app, host="127.0.0.1", port=0, token="web-token")
    try:
        saved = app.ssh.save_server({
            "host": "127.0.0.1",
            "port": ssh_server.port,
            "username": "tester",
            "auth_type": "password",
            "secret": "secret-pass",
            "remote_root": "/",
            "agent_enabled": False,
        })
        assert saved["agent_enabled"] is False

        code, connected = controller.dispatch(
            "POST",
            f"/api/ssh/servers/{saved['id']}/connect",
            {},
            {
                "enable_agent": True,
                "trust_fingerprint": ssh_server.fingerprint(),
            },
        )
        assert code == 200 and connected["connected"] is True
        current = app.ssh.status()["servers"][0]
        assert current["agent_enabled"] is True
        assert "network" in app.permissions.as_list()

        result = app.tools.call("ssh_status", {})
        assert result.ok
        assert result.output["server_id"] == saved["id"]
        assert "HOST" in result.output["summary"]

        code, status = controller.dispatch(
            "POST",
            f"/api/ssh/servers/{saved['id']}/status",
            {},
            {},
        )
        assert code == 200
        assert status["server_id"] == saved["id"]
        assert "100%" not in status["summary"]
    finally:
        server.server_close()
        app.close()


def test_signed_web_download_streams_a_real_remote_file(tmp_path, ssh_server):
    from nexus.core.app import App
    from nexus.ui.web import create_server

    app = App(root=tmp_path / "web-home")
    app.set_offline(False)
    saved = app.ssh.save_server({
        "host": "127.0.0.1",
        "port": ssh_server.port,
        "username": "tester",
        "auth_type": "password",
        "secret": "secret-pass",
        "remote_root": "/",
    })
    app.ssh.connect(
        saved["id"], trust_fingerprint=ssh_server.fingerprint())
    server, _controller, token = create_server(
        app, host="127.0.0.1", port=0, token="web-token")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()

    def get(path, *, auth=True):
        conn = http.client.HTTPConnection(
            "127.0.0.1", server.server_port, timeout=5)
        headers = {"X-Nexus-Token": token} if auth else {}
        conn.request("GET", path, headers=headers)
        response = conn.getresponse()
        raw = response.read()
        result_headers = dict(response.getheaders())
        conn.close()
        return response.status, result_headers, raw

    try:
        code, _headers, raw = get(
            f"/api/ssh/servers/{saved['id']}/files?path=.")
        assert code == 200
        entries = json.loads(raw)["entries"]
        target = next(entry for entry in entries
                      if entry["name"] == "existing.txt")
        download_url = target["download_url"]
        assert download_url.startswith("/api/ssh/files-download?")

        code, headers, raw = get(download_url, auth=False)
        assert code == 200
        assert raw == b"existing"
        assert "attachment" in headers["Content-Disposition"]

        tampered = download_url[:-1] + (
            "0" if download_url[-1] != "0" else "1")
        code, _headers, _raw = get(tampered, auth=False)
        assert code == 403
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        app.close()
