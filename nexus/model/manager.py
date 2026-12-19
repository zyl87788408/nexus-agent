"""Model lifecycle: discover, choose, download during install, unload.

Downloading is the one operation that needs the network, and it is only legal
during the installation phase. Once the app is running offline, ``pull`` raises
:class:`OfflineDownloadRefused` so the promise is enforced rather than assumed.
"""

from __future__ import annotations

from typing import Any

from nexus.core import net_guard
from nexus.model.adapter import ModelAdapter, ModelInfo, ModelUnavailable


class OfflineDownloadRefused(RuntimeError):
    """A model download was attempted while offline."""


class ModelManager:
    def __init__(self, adapter: ModelAdapter) -> None:
        self.adapter = adapter

    # ------------------------------------------------------------ discovery
    def installed(self) -> list[ModelInfo]:
        return self.adapter.list_models()

    def names(self) -> list[str]:
        return [m.name for m in self.installed()]

    def active(self) -> str:
        return getattr(self.adapter, "model", "") or ""

    def select(self, name: str) -> None:
        """Switch the model the adapter will use for subsequent turns."""
        available = self.names()
        if name not in available:
            raise ModelUnavailable(
                f"model {name!r} is not available from backend "
                f"{getattr(self.adapter, 'name', 'unknown')!r}; "
                f"available: {', '.join(available) or 'none'}"
            )
        setattr(self.adapter, "model", name)

    def unload(self, name: str | None = None) -> bool:
        """Ask the engine to release the model. False means it did not."""
        return bool(self.adapter.unload(name or self.active()))

    # ------------------------------------------------------------- download
    def can_download(self) -> bool:
        return callable(getattr(self.adapter, "pull", None))

    def pull(self, name: str,
             progress: Callable[[str, int, int], None] | None = None
             ) -> dict[str, Any]:
        """Download a model. Installation phase only - needs the network."""
        if net_guard.policy().offline:
            raise OfflineDownloadRefused(
                "refusing to download a model while offline; "
                "install models first, then NEXUS can run disconnected"
            )
        if not self.can_download():
            raise ModelUnavailable(
                f"backend {self.adapter.name!r} cannot download models"
            )
        return self.adapter.pull(name, progress=progress)

    # ------------------------------------------------------------ selection
    def recommend(self, budget_mb: int = 0) -> str | None:
        """Pick the largest installed model that fits the memory budget."""
        candidates = [m for m in self.installed() if m.size_bytes]
        if not candidates:
            return None
        if budget_mb:
            fitting = [m for m in candidates
                       if m.size_bytes / (1024 * 1024) <= budget_mb]
            if fitting:
                return max(fitting, key=lambda m: m.size_bytes).name
        # Nothing fits: fall back to the smallest rather than refusing to
        # start. The caller warns that it will be slow.
        return min(candidates, key=lambda m: m.size_bytes).name
