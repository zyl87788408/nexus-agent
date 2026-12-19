"""Filesystem layout for a portable installation.

NEXUS is meant to be copied to a USB stick or unzipped into any folder and just
run, so data lives next to the program by default. When that location is not
writable (Program Files, a read-only mount) we fall back to the per-user
application directory instead of crashing.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "NEXUS"


def _package_root() -> Path:
    """Directory holding the running program.

    Inside a zipapp ``__file__`` points into the archive, so it cannot be used
    as a data location; the archive's own directory is what we want.
    """
    if getattr(sys, "frozen", False):  # PyInstaller
        return Path(sys.executable).resolve().parent
    if hasattr(sys, "_MEIPASS"):  # legacy PyInstaller hook
        return Path(sys._MEIPASS).resolve()
    here = Path(__file__).resolve()
    if ".pyz" in here.parts or ".zip" in here.parts:
        for parent in here.parents:
            if parent.suffix in {".pyz", ".zip"}:
                return parent.parent
    return here.parent.parent.parent


def _user_dir() -> Path:
    if os.name == "nt":
        base = os.environ.get("APPDATA") or str(Path.home())
        return Path(base) / APP_NAME
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / APP_NAME
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base) / APP_NAME


def _is_writable(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".write-probe"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _inside_site_packages(path: Path) -> bool:
    """True when ``path`` is an installed package inside site-packages."""
    return any(part.startswith(("site-packages", "dist-packages"))
               for part in path.parts)


class Paths:
    """Resolved, cached locations used across the app."""

    def __init__(self, root: Path | None = None) -> None:
        self._explicit = root is not None
        self.root = Path(root).resolve() if root else _package_root()

    @property
    def base(self) -> Path:
        """Writable base directory (portable when possible)."""
        # An explicit root is the most specific instruction available, so it
        # wins over the NEXUS_HOME environment override.
        if self._explicit:
            base = self.root
            base.mkdir(parents=True, exist_ok=True)
            return base
        override = os.environ.get("NEXUS_HOME")
        if override:
            base = Path(override).expanduser()
            base.mkdir(parents=True, exist_ok=True)
            return base
        portable = self.root
        # A pip-installed copy lives in site-packages, which is writable but is
        # the wrong place to keep data: `pip install --upgrade`, a venv rebuild
        # or `pip uninstall` takes the user's workspace, database and config
        # with it. Only treat the program directory as portable when it is a
        # real unpacked tree (the USB-stick / zipapp case this class targets).
        if _is_writable(portable) and not _inside_site_packages(portable):
            return portable
        fallback = _user_dir()
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback

    @property
    def data(self) -> Path:
        return self._ensure(self.base / "data")

    @property
    def workspace(self) -> Path:
        """Default sandbox root for user file operations."""
        return self._ensure(self.data / "workspace")

    @property
    def models(self) -> Path:
        return self._ensure(self.base / "models")

    @property
    def logs(self) -> Path:
        # Not created here: asking where the log lives must not litter the
        # data directory with an empty folder. AuditLog creates it on the
        # first entry it actually writes.
        return self.base / "logs"

    @property
    def config_file(self) -> Path:
        return self.base / "nexus.json"

    @property
    def db_file(self) -> Path:
        return self.data / "nexus.db"

    @staticmethod
    def _ensure(path: Path) -> Path:
        path.mkdir(parents=True, exist_ok=True)
        return path


_default: Paths | None = None


def paths() -> Paths:
    global _default
    if _default is None:
        _default = Paths()
    return _default