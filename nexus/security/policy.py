"""Permission scopes and the confirmation gate.

The model may *ask* for anything; whether an action happens is decided here.
Scopes are additive grants, defaulting to the least privilege that still lets
the agent read its workspace. A dangerous tool additionally requires explicit
human approval, which the runtime obtains through a callback.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum


class Scope(str, Enum):
    READ = "read"
    WRITE = "write"
    COMPUTE = "compute"
    SHELL = "shell"
    NETWORK = "network"

    @classmethod
    def parse(cls, value: "Scope | str") -> "Scope":
        if isinstance(value, cls):
            return value
        try:
            return cls(str(value).lower())
        except ValueError as exc:
            raise ValueError(f"unknown permission scope {value!r}") from exc


# The starting grant set: read and compute are enough to inspect and reason
# about a workspace without any chance of damaging it.
DEFAULT_GRANTS = {Scope.READ, Scope.COMPUTE}


@dataclass
class Permissions:
    """Mutable grant set, persisted by the caller if desired."""

    grants: set[Scope] = field(default_factory=lambda: set(DEFAULT_GRANTS))

    def allows(self, scope: Scope | str) -> bool:
        return Scope.parse(scope) in self.grants

    def grant(self, scope: Scope | str) -> None:
        self.grants.add(Scope.parse(scope))

    def revoke(self, scope: Scope | str) -> None:
        self.grants.discard(Scope.parse(scope))

    def as_list(self) -> list[str]:
        return sorted(s.value for s in self.grants)


class ConfirmationDenied(RuntimeError):
    """The user declined a dangerous action (or nobody was there to ask)."""


class Confirmer:
    """Asks a human to approve a dangerous action.

    ``auto_deny`` is the safe default for headless runs: silence must not be
    read as consent.
    """

    def __init__(self, callback=None, auto_deny: bool = True) -> None:
        self._callback = callback
        self.auto_deny = auto_deny

    def set_callback(self, callback) -> None:
        """Attach a live confirmation channel without rebuilding the App."""
        self._callback = callback

    def confirm(self, action: str, detail: str) -> bool:
        if self._callback is None:
            if self.auto_deny:
                raise ConfirmationDenied(
                    f"no confirmation handler available for dangerous action "
                    f"{action!r}; refusing to proceed unattended"
                )
            return True
        return bool(self._callback(action, detail))
