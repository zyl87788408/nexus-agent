"""The offline guarantee must be enforced, not merely documented."""

from __future__ import annotations

import socket

import pytest

from nexus.core import net_guard


@pytest.fixture(autouse=True)
def restore_policy():
    """Always leave the module in its default offline state."""
    net_guard.set_offline(True)
    net_guard.uninstall_socket_guard()
    yield
    net_guard.uninstall_socket_guard()
    net_guard.set_offline(True)


def test_loopback_targets_are_recognised():
    assert net_guard.is_loopback("http://127.0.0.1:11434/api/tags")
    assert net_guard.is_loopback("http://localhost:8080")
    assert net_guard.is_loopback("http://[::1]:9000")
    assert net_guard.is_loopback("127.0.0.1")


def test_remote_targets_are_not_loopback():
    assert not net_guard.is_loopback("https://api.openai.com/v1/chat")
    assert not net_guard.is_loopback("http://192.168.1.10:11434")
    assert not net_guard.is_loopback("8.8.8.8")


def test_unresolvable_host_fails_closed():
    assert not net_guard.is_loopback("http://this-host-does-not-exist.invalid")


def test_offline_mode_blocks_remote_request():
    with pytest.raises(net_guard.NetworkBlocked):
        net_guard.request("https://example.com/api")


def test_offline_mode_allows_loopback_request():
    # Nothing listens there, so it must fail as a transport error - crucially
    # *not* as a policy block. That distinction proves loopback is permitted.
    with pytest.raises(net_guard.NetworkFailure):
        net_guard.request("http://127.0.0.1:9/never", timeout=1.0)


def test_online_mode_permits_remote_policy():
    net_guard.set_offline(False)
    assert net_guard.policy().allows("https://example.com")
    net_guard.set_offline(True)
    assert not net_guard.policy().allows("https://example.com")


def test_blocked_attempts_are_recorded():
    net_guard.set_offline(True)
    before = len(net_guard.policy().blocked_attempts)
    with pytest.raises(net_guard.NetworkBlocked):
        net_guard.request("https://example.com/x")
    assert len(net_guard.policy().blocked_attempts) == before + 1


def test_socket_guard_blocks_direct_connections():
    net_guard.install_socket_guard()
    with pytest.raises(net_guard.NetworkBlocked):
        socket.create_connection(("example.com", 80), timeout=1)


def test_socket_guard_allows_loopback_by_default():
    net_guard.install_socket_guard()
    with pytest.raises((ConnectionRefusedError, OSError)) as exc:
        socket.create_connection(("127.0.0.1", 9), timeout=1)
    assert not isinstance(exc.value, net_guard.NetworkBlocked)


def test_socket_guard_can_be_removed():
    net_guard.install_socket_guard()
    net_guard.uninstall_socket_guard()
    assert socket.create_connection is net_guard._original_create_connection


def test_socket_guard_blocks_datagrams_addressed_inline():
    """UDP needs no connect(), so sendto()/sendmsg() must be guarded too.

    Guarding connect() alone left a hole: a single sendto() to a remote
    address put data on the wire while offline mode was on. The check is made
    before the call, so no packet is sent and the test needs no route.
    """
    net_guard.install_socket_guard()
    with pytest.raises(net_guard.NetworkBlocked):
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.sendto(b"leak", ("8.8.8.8", 53))
        finally:
            sock.close()

    if hasattr(socket.socket, "sendmsg"):
        with pytest.raises(net_guard.NetworkBlocked):
            sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                sock.sendmsg([b"leak"], [], 0, ("1.1.1.1", 53))
            finally:
                sock.close()


def test_socket_guard_still_allows_loopback_datagrams():
    """Blocking must not break local IPC, which the engine does not use but
    a tool or a plugin might."""
    net_guard.install_socket_guard()
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    try:
        client = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            client.sendto(b"hi", server.getsockname())
        finally:
            client.close()
        assert server.recvfrom(16)[0] == b"hi"
    finally:
        server.close()


def test_socket_guard_removal_restores_datagram_methods():
    net_guard.install_socket_guard()
    net_guard.uninstall_socket_guard()
    assert socket.socket.sendto is net_guard._original_sendto
    if net_guard._original_sendmsg is not None:
        assert socket.socket.sendmsg is net_guard._original_sendmsg


def test_offline_block_does_not_look_the_name_up(monkeypatch):
    """Refusing a request must not first ask a resolver about it.

    is_loopback() resolved hostnames with getaddrinfo, so every *blocked*
    request had already sent the hostname to the system resolver - the block
    protected the payload and leaked the destination. The decision now avoids
    a lookup while offline; an IP literal or a loopback name needs none.
    """
    looked_up = []
    real = socket.getaddrinfo

    def spy(host, *args, **kwargs):
        looked_up.append(host)
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", spy)

    net_guard.set_offline(True)
    with pytest.raises(net_guard.NetworkBlocked):
        net_guard.request("https://example.com/x", timeout=1)
    net_guard.install_socket_guard()
    with pytest.raises(net_guard.NetworkBlocked):
        socket.create_connection(("example.com", 80), timeout=1)

    assert looked_up == [], f"offline mode resolved {looked_up}"


def test_loopback_is_still_recognised_without_a_lookup():
    assert net_guard.is_loopback("http://127.0.0.1:11434", resolve=False)
    assert net_guard.is_loopback("http://localhost:11434", resolve=False)
    assert net_guard.is_loopback("http://[::1]:11434", resolve=False)
    # A name that is only local by resolution must not be assumed local.
    assert not net_guard.is_loopback("http://some-host.local", resolve=False)


def test_online_mode_still_resolves_names():
    net_guard.set_offline(False)
    assert net_guard.policy().allows("https://example.com/x")


def test_unsupported_scheme_is_rejected():
    with pytest.raises(net_guard.NetworkBlocked):
        net_guard.request("ftp://example.com/file")
