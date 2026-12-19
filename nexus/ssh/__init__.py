"""Optional secure SSH server management."""

from nexus.ssh.manager import (
    ConfirmationRequired,
    HostKeyMismatch,
    HostKeyUnverified,
    RemoteFileError,
    SSHCommandError,
    SSHConnectionError,
    SSHManager,
    SSHUnavailable,
)

__all__ = [
    "ConfirmationRequired",
    "HostKeyMismatch",
    "HostKeyUnverified",
    "RemoteFileError",
    "SSHCommandError",
    "SSHConnectionError",
    "SSHManager",
    "SSHUnavailable",
]
