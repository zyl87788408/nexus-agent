"""The single egress point for every outbound connection.

The offline guarantee is only real if nothing can bypass it. Two layers enforce
that:

1. :func:`request` refuses non-loopback targets while in offline mode.
2. :func:`install_socket_guard` monkey-patches ``socket.create_connection`` and
   ``socket.socket.connect`` so that even third-party libraries which open
   sockets directly are blocked.

Loopback is always allowed: that is how NEXUS talks to a model server running on
the same machine, which is part of the offline execution path.
"""

from __future__ import annotations

import ipaddress
import os
import json
import socket
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

LOOPBACK_NAMES = {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}


class NetworkBlocked(RuntimeError):
    """Raised when policy forbids reaching a non-loopback endpoint."""


class NetworkFailure(RuntimeError):
    """Transport-level problem: refused, timed out, bad status."""


def _host_of(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in {"http", "https"}:
        raise NetworkBlocked(f"unsupported scheme in {url!r}")
    return (parsed.hostname or "").lower()


def _is_loopback_ip(value: str) -> bool:
    try:
        ip = ipaddress.ip_address(value.strip("[]"))
    except ValueError:
        return False
    return ip.is_loopback or ip.is_unspecified


def is_loopback(target: str, *, resolve: bool = True) -> bool:
    """True when ``target`` is an address on this machine.

    Unresolvable hostnames count as remote so the check fails closed.

    ``resolve=False`` decides on the literal name/address only. A name lookup
    is itself an outbound query that reaches the resolver, so offline mode
    must not perform one to find out whether it is allowed to perform one: a
    name that cannot be proven local without a lookup stays remote.
    """
    host = _host_of(target) if "://" in target else str(target).strip("[]").lower()
    if not host:
        return False
    if host in LOOPBACK_NAMES:
        return True
    if _is_loopback_ip(host):
        return True
    if not resolve:
        return False
    try:
        infos = socket.getaddrinfo(host, None)
    except (socket.gaierror, UnicodeError):
        return False
    return bool(infos) and all(_is_loopback_ip(info[4][0]) for info in infos)


class NetworkPolicy:
    """Decides what may leave the machine."""

    def __init__(self, offline: bool = True) -> None:
        self._offline = bool(offline)
        self.blocked_attempts: list[str] = []

    @property
    def offline(self) -> bool:
        return self._offline

    def set_offline(self, value: bool) -> None:
        self._offline = bool(value)

    def allows(self, target: str) -> bool:
        # While offline the decision is made without a name lookup, because
        # the lookup would already be traffic leaving the machine.
        if is_loopback(target, resolve=not self._offline):
            return True
        return not self._offline

    def check(self, target: str) -> None:
        if not self.allows(target):
            self.blocked_attempts.append(target)
            raise NetworkBlocked(
                f"offline mode blocks outbound connection to {target!r}"
            )


_policy = NetworkPolicy(offline=True)
_guard_installed = False
_original_create_connection = socket.create_connection
_original_connect = socket.socket.connect
_original_sendto = socket.socket.sendto
_original_sendmsg = getattr(socket.socket, "sendmsg", None)


def policy() -> NetworkPolicy:
    return _policy


def set_offline(value: bool) -> None:
    _policy.set_offline(value)


def request(
    url: str,
    *,
    method: str = "GET",
    data: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float = 30.0,
    as_json: bool = False,
) -> Any:
    """Perform an HTTP request, honouring the offline policy."""
    _policy.check(url)
    body: bytes | None = None
    hdrs = dict(headers or {})
    if data is not None:
        if isinstance(data, (bytes, bytearray)):
            body = bytes(data)
        else:
            body = json.dumps(data).encode("utf-8")
            hdrs.setdefault("Content-Type", "application/json")

    req = urllib.request.Request(url, data=body, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:2000]
        raise NetworkFailure(f"HTTP {exc.code} from {url}: {detail}") from exc
    except (urllib.error.URLError, socket.timeout, OSError) as exc:
        raise NetworkFailure(f"cannot reach {url}: {exc}") from exc

    if as_json:
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise NetworkFailure(f"invalid JSON from {url}: {exc}") from exc
    return raw


# --------------------------------------------------------- shell isolation
_SHELL_PREFIX: list[str] | None = None
_SHELL_PREFIX_CHECKED = False


def _no_isolation_message() -> str:
    """Explain the block in terms of the platform the customer is on.

    The original text told every user to install Linux 'unshare', which is
    meaningless on macOS and Windows: there is nothing they could install.
    """
    if sys.platform == "darwin":
        return ("offline mode blocks shell commands on macOS: macOS has no "
                "network namespace that would keep a command off the "
                "internet. File, memory and compute tools still work; turn "
                "off offline mode if the task needs the shell.")
    if os.name == "nt":
        return ("offline mode blocks shell commands on Windows: Windows "
                "cannot isolate a command's network, so it could reach the "
                "internet and break the offline promise. File, memory and "
                "compute tools still work; turn off offline mode if the task "
                "needs the shell.")
    return ("offline mode blocks shell commands: this system cannot run them "
            "without network access (needs Linux user/network namespaces via "
            "'unshare'). File, memory and compute tools still work.")


def shell_isolation_prefix() -> list[str]:
    """Argument prefix that runs a command with no network at all.

    The socket guard only covers this Python process; a subprocess it spawns
    inherits an untouched network stack and can reach the internet. Offline
    mode is only honest if shell commands are isolated too, so they are run
    in a network namespace that has no route out.

    Raises :class:`NetworkBlocked` when the platform cannot provide such a
    namespace: refusing to run is the correct answer, because running would
    break the guarantee the user was given.
    """
    global _SHELL_PREFIX, _SHELL_PREFIX_CHECKED
    if _SHELL_PREFIX_CHECKED:
        if _SHELL_PREFIX is None:
            if os.name == "nt":
                raise NetworkBlocked(
                    "offline mode blocks shell commands on Windows: Windows "
                    "cannot isolate a subprocess's network, so a command "
                    "could reach the internet and break the offline promise. "
                    "File, memory and compute tools still work."
                )
            raise NetworkBlocked(_no_isolation_message())
        return list(_SHELL_PREFIX)

    _SHELL_PREFIX_CHECKED = True
    import shutil
    import subprocess

    tool = shutil.which("unshare")
    if tool:
        try:
            probe = subprocess.run([tool, "-n", "--", "/bin/sh", "-c", "exit 0"],
                                   capture_output=True, timeout=10)
            if probe.returncode == 0:
                # Bring loopback up so a command may still use local sockets
                # (pipes, unix sockets, 127.0.0.1 within its own namespace).
                _SHELL_PREFIX = [tool, "-n", "--", "/bin/sh", "-c",
                                 'ip link set lo up 2>/dev/null; exec "$0" "$@"']
        except (OSError, subprocess.SubprocessError):
            _SHELL_PREFIX = None
    return shell_isolation_prefix()


def install_socket_guard() -> None:
    """Block direct socket connections to non-loopback hosts while offline."""
    global _guard_installed
    if _guard_installed:
        return

    def guarded_create_connection(address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) else address
        _policy.check(str(host))
        return _original_create_connection(address, *args, **kwargs)

    def guarded_connect(self, address, *args, **kwargs):
        host = address[0] if isinstance(address, tuple) else address
        _policy.check(str(host))
        return _original_connect(self, address, *args, **kwargs)

    # A datagram socket needs no connect() call: sendto()/sendmsg() address the
    # peer inline, so guarding connect() alone would let UDP traffic out.
    def guarded_sendto(self, data, *args, **kwargs):
        address = kwargs.get("address", args[-1] if args else None)
        if address is not None:
            host = address[0] if isinstance(address, tuple) else address
            _policy.check(str(host))
        return _original_sendto(self, data, *args, **kwargs)

    def guarded_sendmsg(self, buffers, *args, **kwargs):
        # sendmsg(buffer, ancdata, flags, address)
        address = kwargs.get("address", args[2] if len(args) > 2 else None)
        if address is not None:
            host = address[0] if isinstance(address, tuple) else address
            _policy.check(str(host))
        return _original_sendmsg(self, buffers, *args, **kwargs)

    socket.create_connection = guarded_create_connection  # type: ignore[assignment]
    socket.socket.connect = guarded_connect  # type: ignore[assignment]
    socket.socket.sendto = guarded_sendto  # type: ignore[assignment]
    if _original_sendmsg is not None:
        socket.socket.sendmsg = guarded_sendmsg  # type: ignore[assignment]
    _guard_installed = True


def uninstall_socket_guard() -> None:
    global _guard_installed
    if not _guard_installed:
        return
    socket.create_connection = _original_create_connection  # type: ignore[assignment]
    socket.socket.connect = _original_connect  # type: ignore[assignment]
    socket.socket.sendto = _original_sendto  # type: ignore[assignment]
    if _original_sendmsg is not None:
        socket.socket.sendmsg = _original_sendmsg  # type: ignore[assignment]
    _guard_installed = False
