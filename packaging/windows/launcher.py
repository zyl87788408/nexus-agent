"""NEXUS desktop launcher used by the Windows installer."""

from __future__ import annotations

import os
import sys
import time
import traceback
from pathlib import Path


ROOT = Path(__file__).resolve().parent
APP_DIR = ROOT / "app"
sys.path.insert(0, str(APP_DIR))

local_app_data = os.environ.get("LOCALAPPDATA")
data_root = Path(local_app_data) / "NEXUS" if local_app_data else ROOT / "user-data"
os.environ.setdefault("NEXUS_HOME", str(data_root))


def _show_error(message: str) -> None:
    """Report startup failures even though pythonw has no console."""
    try:
        import tkinter as tk
        from tkinter import messagebox

        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("NEXUS could not start", message[:4000])
        root.destroy()
        return
    except Exception:
        pass

    # A broken or incomplete Tk installation is itself a common startup
    # failure. Fall back to the Win32 message box so the error is not silent.
    try:
        import ctypes

        ctypes.windll.user32.MessageBoxW(
            None,
            message[:4000],
            "NEXUS could not start",
            0x00000010,  # MB_ICONERROR
        )
    except Exception:
        pass


def _record_failure(detail: str) -> Path:
    log_dir = data_root / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    target = log_dir / "launcher-error.log"
    target.write_text(detail, encoding="utf-8")
    return target


def _start_engine_if_available() -> None:
    """Start an installed Ollama before showing the first screen."""
    from nexus.packaging.installer import (
        check_engine,
        find_engine,
        launch_engine,
    )

    if check_engine().ok or find_engine() is None:
        return
    launch_engine()
    for _ in range(10):
        if check_engine().ok:
            return
        time.sleep(0.4)


def main() -> int:
    try:
        _start_engine_if_available()
        if "--web" in sys.argv[1:]:
            from nexus.ui.web import serve

            return serve(open_browser=True)
        from nexus.__main__ import main as nexus_main

        return nexus_main(["gui"])
    except Exception:
        detail = traceback.format_exc()
        try:
            log_path = _record_failure(detail)
            message = (
                "NEXUS 启动失败。\n\n"
                f"错误日志：{log_path}\n\n"
                f"{detail[-1200:]}"
            )
        except Exception:
            message = f"NEXUS 启动失败。\n\n{detail[-1600:]}"
        _show_error(message)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
