"""Filesystem confinement and dangerous-command screening.

Two separate concerns live here because both are about "what may a tool touch":

* Path confinement: every path is resolved (symlinks included) and must remain
  inside the configured root. A traversal like ``../../etc/passwd`` is rejected,
  and so is a symlink pointing outside.
* Command screening: a shell command has to pass a deny-list and may only
  reference paths inside the root.

The sandbox never *runs* anything; that is the tool's job. Keeping the check and
the execution separate means a new tool cannot forget the check without also
bypassing this class.
"""

from __future__ import annotations

import os
import re
from pathlib import Path

DENIED_PATTERNS = [
    r"\brm\s+-[a-z]*[rf]",          # recursive force delete
    r"\bmkfs\b", r"\bdd\s+if=", r"\bformat\b",
    r"\bshutdown\b", r"\breboot\b", r"\bhalt\b", r"\bpoweroff\b",
    r":\(\)\s*\{",                  # fork bomb
    r"\bchmod\s+777\s+/", r"\bchown\b.*\s/",
    r">\s*/dev/sd", r"\bdiskpart\b", r"\bbcdedit\b",
    r"\breg\s+delete\b", r"\bnet\s+user\b.*\/add",
    r"\bcurl\b.*\|\s*(ba)?sh", r"\bwget\b.*\|\s*(ba)?sh",  # remote pipe-to-shell
    r"\bpip\s+install\b", r"\bnpm\s+install\s+-g\b",
]

SENSITIVE_PARTS = {
    ".ssh", ".aws", ".gnupg", "id_rsa", "id_ed25519",
    "credentials", ".netrc", ".git-credentials",
    "wallet.dat", "login.keychain",
}


class SandboxViolation(PermissionError):
    """A tool tried to leave its permitted area."""


class Sandbox:
    WRITE_SCOPES = ("workspace", "read_only")

    def __init__(self, root: Path | str, *, allow_shell: bool = False,
                 write_scope: str = "workspace") -> None:
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.allow_shell = allow_shell
        if write_scope not in self.WRITE_SCOPES:
            raise ValueError(
                f"unknown write scope {write_scope!r}; "
                f"expected one of {self.WRITE_SCOPES}")
        self.write_scope = write_scope

    @property
    def read_only(self) -> bool:
        return self.write_scope == "read_only"

    def _require_writable(self, action: str) -> None:
        if self.read_only:
            raise SandboxViolation(
                f"{action} is disabled because security.write_scope is "
                "'read_only'")

    # ----------------------------------------------------------- confinement
    def resolve(self, path: str | Path) -> Path:
        """Resolve ``path`` and guarantee it stays inside the root."""
        candidate = Path(path).expanduser()
        if not candidate.is_absolute():
            candidate = self.root / candidate
        # resolve() collapses ``..`` and follows symlinks, so a link pointing
        # outside the sandbox is caught rather than trusted.
        resolved = candidate.resolve()
        try:
            resolved.relative_to(self.root)
        except ValueError:
            raise SandboxViolation(
                f"path {path!r} escapes the sandbox at {self.root}"
            ) from None
        if self._hits_sensitive(resolved):
            raise SandboxViolation(f"path {path!r} touches a protected location")
        return resolved

    def _hits_sensitive(self, path: Path) -> bool:
        parts = {p.lower() for p in path.parts}
        return bool(parts & SENSITIVE_PARTS)

    # ---------------------------------------------------------------- reading
    def read_text(self, path: str) -> str:
        target = self.resolve(path)
        if not target.is_file():
            raise FileNotFoundError(f"no such file: {path}")
        data = target.read_bytes()
        for encoding in ("utf-8", "gbk", "latin-1"):
            try:
                return data.decode(encoding)
            except UnicodeDecodeError:
                continue
        return data.decode("utf-8", "replace")

    def read_bytes(self, path: str, *, limit: int = 2_000_000) -> bytes:
        target = self.resolve(path)
        if not target.is_file():
            raise FileNotFoundError(f"no such file: {path}")
        if target.stat().st_size > limit:
            raise SandboxViolation(
                f"file {path!r} is larger than the {limit} byte read limit"
            )
        return target.read_bytes()

    def list_dir(self, path: str = ".") -> list[dict]:
        target = self.resolve(path)
        if not target.is_dir():
            raise NotADirectoryError(f"not a directory: {path}")
        entries = []
        for item in sorted(target.iterdir()):
            try:
                stat = item.stat()
            except OSError:
                continue
            entries.append({
                "name": item.name,
                "type": "dir" if item.is_dir() else "file",
                "size": stat.st_size,
                "relpath": str(item.relative_to(self.root)),
            })
        return entries

    def exists(self, path: str) -> bool:
        try:
            return self.resolve(path).exists()
        except SandboxViolation:
            return False

    # ---------------------------------------------------------------- writing
    def write_text(self, path: str, content: str, *, append: bool = False) -> Path:
        self._require_writable("writing files")
        target = self.resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "a" if append else "w"
        with open(target, mode, encoding="utf-8", newline="") as fh:
            fh.write(content)
        return target

    def write_bytes(self, path: str, content: bytes, *,
                    append: bool = False) -> Path:
        self._require_writable("writing files")
        target = self.resolve(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        mode = "ab" if append else "wb"
        with open(target, mode) as fh:
            fh.write(content)
        return target

    def mkdir(self, path: str) -> Path:
        self._require_writable("creating directories")
        target = self.resolve(path)
        target.mkdir(parents=True, exist_ok=True)
        return target

    def delete(self, path: str) -> bool:
        self._require_writable("deleting files")
        target = self.resolve(path)
        if target == self.root:
            raise SandboxViolation("refusing to delete the sandbox root itself")
        if target.is_dir():
            raise SandboxViolation(
                f"{path!r} is a directory; recursive deletion is not permitted"
            )
        if not target.exists():
            return False
        target.unlink()
        return True

    # -------------------------------------------------------------- commands
    def check_command(self, command: str) -> None:
        self._require_writable("running shell commands")
        if not self.allow_shell:
            raise SandboxViolation(
                "shell execution is disabled in settings; enable "
                "tools.shell_enabled to allow it"
            )
        lowered = command.lower()
        for pattern in DENIED_PATTERNS:
            if re.search(pattern, lowered):
                raise SandboxViolation(
                    f"command matches denied pattern {pattern!r}"
                )
        for token in re.split(r"[\s;|&<>()]+", command):
            cleaned = token.strip("\"'")
            if not cleaned:
                continue
            # "--out=/tmp/x" hides a path after '='; check the value too.
            candidates = [cleaned]
            if "=" in cleaned:
                candidates.append(cleaned.split("=", 1)[1])
            for candidate in candidates:
                self._check_path_token(candidate)

    def _check_path_token(self, token: str) -> None:
        if not token:
            return
        if any(part in token.lower() for part in SENSITIVE_PARTS):
            raise SandboxViolation(
                f"command references protected location {token!r}")
        # A bare word has no path in it; only tokens that name a location are
        # resolved. ".." alone counts, because it leaves the root by itself.
        looks_like_path = (
            "/" in token or "\\" in token
            or token in (".", "..")
            or token.startswith(("~", "$HOME", "${HOME}"))
            or re.match(r"^[a-zA-Z]:", token) is not None
        )
        if not looks_like_path:
            return
        candidate = Path(token)
        if not candidate.is_absolute():
            # Relative paths are resolved against the root, which is where the
            # command will actually run. Skipping this let "../outside/x" read
            # a file outside the sandbox while the check said it was fine.
            candidate = self.root / candidate
        try:
            self.resolve(candidate)
        except SandboxViolation:
            raise SandboxViolation(
                f"command touches a path outside the sandbox: {token!r}"
            ) from None
