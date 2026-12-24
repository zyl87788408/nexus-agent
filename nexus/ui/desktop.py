"""The desktop window.

Deliberately thin: it owns widgets and event plumbing, while every decision
lives in :mod:`nexus.ui.viewmodel`. The agent runs on a worker thread and posts
updates back through a queue, because a tkinter callback that blocks for the
90 seconds a 0.5B model needs would freeze the whole window.
"""

from __future__ import annotations

import json
import os
import queue
import threading
import time
import traceback
from typing import Any, Callable

try:
    import tkinter as tk
    from tkinter import filedialog, messagebox, scrolledtext, ttk
    TK_AVAILABLE = True
except ImportError:  # headless server without python3-tk
    TK_AVAILABLE = False
    tk = None  # type: ignore[assignment]

from nexus.runtime.agent_loop import RunResult, Step
from nexus.ui.controller import TaskController
from nexus.ui.viewmodel import Activity, ViewModel
from nexus import __version__

FONT_UI = "Microsoft YaHei UI" if os.name == "nt" else "DejaVu Sans"
FONT_MONO = "Cascadia Mono" if os.name == "nt" else "DejaVu Sans Mono"
AUTHOR_SIGNATURE = "zyl"
TRACE_DETAIL_LIMIT = 8000

THEMES = {
    "dark": {
        "bg": "#0b1118", "sidebar": "#0f1722", "panel": "#121b27",
        "card": "#162231", "fg": "#edf3fa", "dim": "#8fa2b8",
        "input": "#0a1119", "accent": "#6cb8ff", "accent_bg": "#183854",
        "accent_2": "#9b7dff",
        "border": "#26374a", "ok": "#56d38a", "danger": "#ff7b72",
        "warning": "#e3b341",
    },
    "light": {
        "bg": "#f2f5f9", "sidebar": "#ffffff", "panel": "#ffffff",
        "card": "#f8fafc", "fg": "#17212e", "dim": "#64748b",
        "input": "#ffffff", "accent": "#0969da", "accent_bg": "#dbeafe",
        "accent_2": "#7c3aed",
        "border": "#d5deea", "ok": "#1a7f37", "danger": "#cf222e",
        "warning": "#9a6700",
    },
}

BG = THEMES["dark"]["bg"]
BG_SIDEBAR = THEMES["dark"]["sidebar"]
BG_PANEL = THEMES["dark"]["panel"]
BG_CARD = THEMES["dark"]["card"]
FG = THEMES["dark"]["fg"]
FG_DIM = THEMES["dark"]["dim"]
ACCENT = THEMES["dark"]["accent"]
ACCENT_2 = THEMES["dark"]["accent_2"]
ACCENT_BG = THEMES["dark"]["accent_bg"]
BORDER = THEMES["dark"]["border"]
OK = THEMES["dark"]["ok"]
DANGER = THEMES["dark"]["danger"]
WARNING = THEMES["dark"]["warning"]
INPUT_BG = THEMES["dark"]["input"]


def apply_theme(name: str) -> dict[str, str]:
    """Select a palette; an unknown name falls back to dark rather than failing."""
    global BG, BG_SIDEBAR, BG_PANEL, BG_CARD, FG, FG_DIM
    global ACCENT, ACCENT_2, ACCENT_BG, BORDER, OK, DANGER, WARNING, INPUT_BG
    palette = THEMES.get(name, THEMES["dark"])
    BG, BG_SIDEBAR, BG_PANEL = palette["bg"], palette["sidebar"], palette["panel"]
    BG_CARD = palette["card"]
    FG, FG_DIM = palette["fg"], palette["dim"]
    ACCENT, ACCENT_2 = palette["accent"], palette["accent_2"]
    ACCENT_BG = palette["accent_bg"]
    BORDER, OK, DANGER, WARNING = (
        palette["border"], palette["ok"], palette["danger"], palette["warning"]
    )
    INPUT_BG = palette["input"]
    return palette

POLL_MS = 120
# How often the header re-checks whether the engine is up. Startup state is
# only true at startup: a user who launches Ollama after opening the window
# would otherwise be told the engine is offline for the rest of the session.
ENGINE_CHECK_MS = 2500

# A destroyed Tk interpreter must be freed by the thread that created it. A
# worker thread finishing its task can trigger a garbage collection that
# would otherwise drop the last reference here, and Tcl aborts the whole
# process ("Tcl_AsyncDelete: async handler deleted by the wrong thread").
# The most recent few are kept, so a window whose worker is still unwinding
# stays referenced, and trimming frees the oldest on the Tk thread instead of
# letting the list grow without bound.
_RETAINED_ROOTS: list[Any] = []


def _enable_windows_dpi_awareness() -> None:
    """Stop Windows from bitmap-scaling the Tk window into a blurry image."""
    if os.name != "nt":
        return
    try:
        import ctypes

        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass


def _mix_colour(first: str, second: str, amount: float) -> str:
    """Blend two #rrggbb colours for a quiet signature accent bar."""
    def rgb(value: str) -> tuple[int, int, int]:
        value = value.lstrip("#")
        return tuple(int(value[index:index + 2], 16) for index in (0, 2, 4))

    a, b = rgb(first), rgb(second)
    return "#" + "".join(
        f"{round(left + (right - left) * amount):02x}"
        for left, right in zip(a, b)
    )


def step_trace_detail(step: Step) -> str:
    """Render a step result without collapsing its structured output.

    SSH status results keep the useful host/resource information in a JSON
    ``summary`` field.  Showing the serialized object and cutting it at a
    fixed character count made every status check look like only its first
    sentence.  Preserve the real line breaks and reuse the bounded backend
    summary, while still imposing a display limit on arbitrary tools.
    """
    if not step.ok:
        text = str(step.error or "no output").strip()
    else:
        text = str(step.output or "").strip()
        try:
            value = json.loads(text)
        except (TypeError, json.JSONDecodeError):
            value = None
        if isinstance(value, dict):
            summary = str(value.get("summary") or "").strip()
            if summary:
                text = summary
            else:
                stdout = str(value.get("stdout") or "").strip()
                stderr = str(value.get("stderr") or "").strip()
                if stdout or stderr:
                    text = "\n".join(part for part in (stdout, stderr) if part)
    if len(text) > TRACE_DETAIL_LIMIT:
        text = (
            text[:TRACE_DETAIL_LIMIT - 32].rstrip()
            + "\n…（执行轨迹已截断，完整内容保留在任务记录中）"
        )
    return text or "no output"


def _paint_signature_bar(canvas, first: str, second: str) -> None:
    """Draw the accent line used as NEXUS's visual signature."""
    width = max(1, canvas.winfo_width())
    height = max(1, canvas.winfo_height())
    canvas.delete("all")
    step = 24
    for x in range(0, width, step):
        amount = x / max(1, width - step)
        canvas.create_rectangle(
            x, 0, min(width, x + step), height,
            outline="", fill=_mix_colour(first, second, amount))


def _draw_agent_mark(canvas, size: int) -> None:
    """Concentric agent-core mark drawn without external image assets."""
    pad = 2
    canvas.create_oval(
        pad, pad, size - pad, size - pad,
        outline=BORDER, width=1)
    canvas.create_oval(
        pad + 7, pad + 7, size - pad - 7, size - pad - 7,
        outline=ACCENT, width=1)
    canvas.create_oval(
        pad + 14, pad + 14, size - pad - 14, size - pad - 14,
        fill=ACCENT_BG, outline=ACCENT, width=1)
    canvas.create_text(
        size / 2, size / 2, text="N", fill=ACCENT,
        font=(FONT_UI, max(10, size // 3), "bold"))
    canvas.create_oval(
        size - 13, 5, size - 7, 11,
        fill=OK, outline="")


def wire_confirmer(app, ask) -> bool:
    """Give the app a prompt callback, unless the user turned prompting off.

    With ``tools.confirm_dangerous`` off the confirmer must keep its default
    behaviour; wiring a callback unconditionally would prompt anyway and make
    the setting a no-op in the window. Returns whether a callback was set.
    """
    if not app.config.get("tools.confirm_dangerous"):
        return False
    app.confirmer._callback = ask
    return True


def launch(root_dir: str | None = None) -> int:
    """Start the GUI; returns a process exit code."""
    if not TK_AVAILABLE:
        print("The desktop interface needs tkinter.\n"
              "  Debian/Ubuntu: sudo apt install python3-tk\n"
              "  Windows/macOS: included with the official Python installer")
        print("Meanwhile the terminal interface works: nexus run \"your goal\"")
        return 2

    _enable_windows_dpi_awareness()

    from nexus.core.app import App

    app = App()

    from nexus.core.i18n import Translator

    tr = Translator(app.config.get("ui.language"))

    def ask(action: str, detail: str) -> bool:
        """Ask on the Tk thread.

        Tools run on a worker thread, and tkinter may only be touched from the
        thread that created it, so the question is posted to the main loop and
        the worker waits for the answer.
        """
        answered = threading.Event()
        answer: list[bool] = [False]

        def prompt() -> None:
            try:
                answer[0] = bool(messagebox.askyesno(
                    tr("permission_title"),
                    tr("permission_body", action=action, detail=detail),
                ))
            finally:
                answered.set()

        try:
            app_window = getattr(ask, "window", None)
            if app_window is None:
                raise RuntimeError("no window to ask through")
            app_window.root.after(0, prompt)
            if not answered.wait(timeout=300):
                return False
        except RuntimeError:
            # The window is gone; refusing is the only safe answer.
            return False
        return answer[0]

    wire_confirmer(app, ask)

    window = NexusWindow(app)
    ask.window = window  # the prompt needs a live Tk root to run on
    try:
        window.run()
    finally:
        app.close()
    return 0


class NexusWindow:
    def __init__(self, app) -> None:
        if not TK_AVAILABLE:
            raise RuntimeError("the desktop interface needs tkinter")
        self.app = app
        apply_theme(str(app.config.get("ui.theme")))
        self.language = str(app.config.get("ui.language"))
        self.vm = ViewModel(
            offline=app.offline,
            model=getattr(app.adapter, "model", ""),
            engine_ready=False,
            warnings=[],
            language=self.language,
        )
        self.controller: TaskController | None = None
        # (generation, ready) of the newest finished probe; a stale answer
        # from an older probe must not undo a newer one.
        self._engine_probe: tuple[int, bool] | None = None
        self._engine_probe_seq = 0
        self._engine_ticks = 0
        self._closed = False
        self._ui_queue: queue.Queue[Callable[[], None]] = queue.Queue()

        self.root = tk.Tk()
        try:
            self.root.tk.call(
                "tk", "scaling",
                max(1.0, float(self.root.winfo_fpixels("1i")) / 72.0),
            )
        except (tk.TclError, ValueError):
            pass
        self.root.title(f"NEXUS Agent Runtime · {AUTHOR_SIGNATURE}")
        screen_w = self.root.winfo_screenwidth()
        screen_h = self.root.winfo_screenheight()
        window_w = max(1040, min(1380, screen_w - 80))
        window_h = max(700, min(880, screen_h - 120))
        self.root.geometry(f"{window_w}x{window_h}")
        self.root.minsize(min(1040, window_w), min(700, window_h))
        self.root.configure(bg=BG)
        self._build()

        state = app.state()
        self.vm.model = state.model
        self.vm.engine_ready = state.model_available
        self.vm.warnings = list(state.warnings)
        self.vm.offline = state.offline
        self.controller = TaskController(app, self.vm, on_change=self._on_model_change)
        self._refresh_header()
        self._show_warnings()
        self._pump_id = self.root.after(POLL_MS, self._pump)
        if state.model_available:
            self.root.after(50, self._refresh_model_choices)
        if not state.model:
            # No model chosen yet: the customer must run the hardware check and
            # pick one, rather than being handed a default they did not see.
            self.root.after(200, self.open_model_picker)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    # ------------------------------------------------------------- layout
    @property
    def tr(self):
        from nexus.core.i18n import Translator
        return Translator(self.language)

    def _build(self) -> None:
        # Classic Tk scrollbars are created by ScrolledText (not ttk), so style
        # them through Tk's option database as well. Without this the window
        # shows bright legacy scrollbars around an otherwise dark interface.
        for option, value in {
            "*Scrollbar.background": BG_CARD,
            "*Scrollbar.troughColor": BG_PANEL,
            "*Scrollbar.activeBackground": ACCENT_BG,
            "*Scrollbar.highlightThickness": 0,
            "*Scrollbar.relief": "flat",
            "*Scrollbar.borderWidth": 0,
        }.items():
            try:
                self.root.option_add(option, value)
            except tk.TclError:
                pass

        style = ttk.Style(self.root)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure("TFrame", background=BG)
        style.configure("Panel.TFrame", background=BG_PANEL)
        style.configure("Card.TFrame", background=BG_CARD)
        style.configure("Sidebar.TFrame", background=BG_SIDEBAR)
        style.configure("TLabel", background=BG, foreground=FG)
        style.configure("Dim.TLabel", background=BG, foreground=FG_DIM)
        style.configure("SidebarDim.TLabel", background=BG_SIDEBAR,
                        foreground=FG_DIM)
        style.configure("Header.TLabel", background=BG, foreground=FG,
                        font=(FONT_UI, 14, "bold"))
        style.configure("Title.TLabel", background=BG, foreground=FG,
                        font=(FONT_UI, 19, "bold"))
        style.configure("Card.TLabel", background=BG_CARD, foreground=FG)
        style.configure("CardDim.TLabel", background=BG_CARD, foreground=FG_DIM)
        style.configure(
            "TButton", padding=(12, 7), background=BG_CARD, foreground=FG,
            bordercolor=BORDER, lightcolor=BG_CARD, darkcolor=BG_CARD,
            focusthickness=0, relief="flat", borderwidth=0,
            font=(FONT_UI, 9),
        )
        style.map("TButton",
                  background=[("pressed", ACCENT_BG), ("active", INPUT_BG),
                              ("disabled", BG_PANEL)],
                  foreground=[("active", FG), ("disabled", FG_DIM)])
        style.configure("Accent.TButton", padding=(15, 7), background=ACCENT,
                        foreground="#07111c", bordercolor=ACCENT,
                        font=(FONT_UI, 10, "bold"))
        style.map("Accent.TButton", background=[("active", "#78bbff")])
        style.configure("Treeview", background=BG_CARD, fieldbackground=BG_CARD,
                        foreground=FG, bordercolor=BORDER, borderwidth=0,
                        relief="flat", rowheight=32, font=(FONT_UI, 9))
        style.layout("Plain.Treeview", [
            ("Treeview.field", {
                "sticky": "nswe", "border": "0",
                "children": [
                    ("Treeview.padding", {
                        "sticky": "nswe",
                        "children": [
                            ("Treeview.treearea", {"sticky": "nswe"}),
                        ],
                    }),
                ],
            }),
        ])
        style.map("Treeview",
                  background=[("selected", ACCENT_BG)],
                  foreground=[("selected", FG)])
        style.configure("Treeview.Heading", background=BG_PANEL,
                        foreground=FG_DIM, relief="flat", borderwidth=0,
                        font=(FONT_UI, 9, "bold"))
        style.configure(
            "TScrollbar", background=BG_CARD, troughcolor=BG_PANEL,
            bordercolor=BG_PANEL, lightcolor=BG_CARD, darkcolor=BG_CARD,
            arrowcolor=FG_DIM, relief="flat", borderwidth=0, arrowsize=11,
        )
        style.map(
            "TScrollbar",
            background=[("pressed", ACCENT_BG), ("active", INPUT_BG)],
            arrowcolor=[("active", FG)],
        )
        style.configure("TCombobox", fieldbackground=INPUT_BG,
                        background=BG_CARD, foreground=FG,
                        bordercolor=BORDER, arrowcolor=FG_DIM,
                        lightcolor=INPUT_BG, darkcolor=INPUT_BG,
                        borderwidth=0, relief="flat")
        style.configure("TEntry", fieldbackground=INPUT_BG,
                        foreground=FG, insertcolor=FG,
                        bordercolor=BORDER, lightcolor=INPUT_BG,
                        darkcolor=INPUT_BG, borderwidth=0, relief="flat")
        style.layout("TEntry", [
            ("Entry.field", {
                "sticky": "nswe", "border": "0",
                "children": [
                    ("Entry.padding", {
                        "sticky": "nswe",
                        "children": [
                            ("Entry.textarea", {"sticky": "nswe"}),
                        ],
                    }),
                ],
            }),
        ])
        style.map("TCombobox",
                  fieldbackground=[("readonly", INPUT_BG)],
                  selectbackground=[("readonly", INPUT_BG)],
                  selectforeground=[("readonly", FG)],
                  foreground=[("readonly", FG)])
        style.configure("TCheckbutton", background=BG, foreground=FG,
                        indicatorbackground=INPUT_BG,
                        indicatorforeground=ACCENT,
                        upperbordercolor=BORDER, lowerbordercolor=BORDER,
                        font=(FONT_UI, 9))
        style.map("TCheckbutton",
                  background=[("active", BG)],
                  foreground=[("active", FG)])
        style.configure("Card.TCheckbutton", background=BG_CARD, foreground=FG,
                        indicatorbackground=INPUT_BG,
                        indicatorforeground=ACCENT,
                        upperbordercolor=BORDER, lowerbordercolor=BORDER,
                        font=(FONT_UI, 9))
        style.map("Card.TCheckbutton",
                  background=[("active", BG_CARD)],
                  foreground=[("active", FG)])
        style.configure(
            "TNotebook", background=BG, borderwidth=0,
            tabmargins=(0, 4, 0, 0))
        style.configure(
            "TNotebook.Tab", background=BG_PANEL, foreground=FG_DIM,
            padding=(16, 8), borderwidth=0, font=(FONT_UI, 9, "bold"))
        style.map(
            "TNotebook.Tab",
            background=[("selected", BG_CARD)],
            foreground=[("selected", ACCENT)])

        tr = self.tr
        self.root.grid_rowconfigure(0, weight=1)
        self.root.grid_columnconfigure(1, weight=1)

        sidebar = tk.Frame(self.root, bg=BG_SIDEBAR, width=210,
                           highlightthickness=0)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)

        brand = tk.Frame(sidebar, bg=BG_SIDEBAR)
        brand.pack(fill="x", padx=14, pady=(20, 18))
        brand_mark = tk.Canvas(
            brand, width=44, height=44, bg=BG_SIDEBAR,
            highlightthickness=0)
        brand_mark.pack(side="left")
        _draw_agent_mark(brand_mark, 44)
        brand_copy = tk.Frame(brand, bg=BG_SIDEBAR)
        brand_copy.pack(side="left", padx=(10, 0))
        tk.Label(
            brand_copy, text="NEXUS", bg=BG_SIDEBAR, fg=FG,
            font=(FONT_UI, 16, "bold")).pack(anchor="w")
        tk.Label(
            brand_copy, text=f"AGENT RUNTIME · {AUTHOR_SIGNATURE}",
            bg=BG_SIDEBAR, fg=ACCENT,
            font=(FONT_UI, 7, "bold")).pack(anchor="w", pady=(1, 0))

        self.nav_buttons: dict[str, tk.Button] = {}
        nav_sections = [
            ("AGENT", [
                ("workbench", "工作台"), ("team", "协作"), ("tasks", "任务"),
            ]),
            ("OPERATIONS", [
                ("models", "模型"), ("tools", "工具"),
                ("files", "文件"), ("ssh", "SSH"),
            ]),
            ("CONTROL", [
                ("settings", "设置"), ("logs", "日志"),
            ]),
        ]
        for section, items in nav_sections:
            tk.Label(
                sidebar, text=section, bg=BG_SIDEBAR, fg=FG_DIM,
                font=(FONT_UI, 7, "bold"),
            ).pack(anchor="w", padx=18, pady=(9, 3))
            for key, label in items:
                button = tk.Button(
                    sidebar, text=label, anchor="w", padx=16, pady=8,
                    bg=BG_SIDEBAR, fg="#a8b6c7",
                    activebackground=ACCENT_BG, activeforeground=FG,
                    relief="flat", bd=0, highlightthickness=0,
                    font=(FONT_UI, 10), cursor="hand2",
                    command=lambda name=key: self._show_view(name),
                )
                button.pack(fill="x", padx=9, pady=1)
                self.nav_buttons[key] = button

        signature_card = tk.Frame(
            sidebar, bg=BG_CARD, highlightbackground=BORDER,
            highlightthickness=1, bd=0)
        signature_card.pack(side="bottom", fill="x", padx=12, pady=14)
        tk.Label(
            signature_card, text="SIGNED BY", bg=BG_CARD, fg=FG_DIM,
            font=(FONT_UI, 7, "bold")).pack(anchor="w", padx=12, pady=(10, 0))
        tk.Label(
            signature_card, text=AUTHOR_SIGNATURE, bg=BG_CARD, fg=ACCENT,
            font=(FONT_MONO, 16, "bold")).pack(anchor="w", padx=12)
        tk.Label(
            signature_card, text=f"NEXUS {__version__} · LOCAL FIRST",
            bg=BG_CARD, fg=FG_DIM,
            font=(FONT_UI, 7)).pack(anchor="w", padx=12, pady=(1, 10))

        main_area = tk.Frame(self.root, bg=BG)
        main_area.grid(row=0, column=1, sticky="nsew")
        main_area.grid_rowconfigure(3, weight=1)
        main_area.grid_columnconfigure(0, weight=1)

        self.signature_bar = tk.Canvas(
            main_area, height=3, bg=BG, highlightthickness=0)
        self.signature_bar.grid(row=0, column=0, sticky="ew")
        self.signature_bar.bind(
            "<Configure>",
            lambda _event: _paint_signature_bar(
                self.signature_bar, ACCENT, ACCENT_2))

        top = ttk.Frame(main_area)
        top.grid(row=1, column=0, sticky="ew", padx=24, pady=(16, 10))
        top.grid_columnconfigure(0, weight=1)
        heading = ttk.Frame(top)
        heading.grid(row=0, column=0, sticky="w")
        header_mark = tk.Canvas(
            heading, width=58, height=58, bg=BG,
            highlightthickness=0)
        header_mark.pack(side="left", padx=(0, 14))
        _draw_agent_mark(header_mark, 58)
        heading_copy = ttk.Frame(heading)
        heading_copy.pack(side="left")
        tk.Label(
            heading_copy, text="LOCAL-FIRST INTELLIGENCE", bg=BG, fg=ACCENT,
            font=(FONT_UI, 7, "bold")).pack(anchor="w")
        title_row = ttk.Frame(heading_copy)
        title_row.pack(anchor="w", pady=(1, 0))
        self.header = ttk.Label(
            title_row, text="NEXUS Agent Runtime", style="Header.TLabel")
        self.header.pack(side="left")
        self.signature_label = tk.Label(
            title_row, text=f"{AUTHOR_SIGNATURE}  ·  SIGNATURE",
            bg=ACCENT_BG, fg=ACCENT, font=(FONT_MONO, 8, "bold"),
            padx=9, pady=3, highlightthickness=1,
            highlightbackground=ACCENT)
        self.signature_label.pack(side="left", padx=(12, 0))
        self.status = ttk.Label(heading_copy, text=tr("ready"),
                                style="Dim.TLabel")
        self.status.pack(anchor="w", pady=(1, 0))

        chips = ttk.Frame(top)
        chips.grid(row=0, column=1, sticky="e")
        self.mode_chip = tk.Label(
            chips, text="", bg=BG_CARD, fg=FG_DIM,
            font=(FONT_UI, 8, "bold"), padx=10, pady=5,
            highlightthickness=1, highlightbackground=BORDER)
        self.mode_chip.pack(side="left", padx=(0, 6))
        self.engine_chip = tk.Label(
            chips, text="", bg=BG_CARD, fg=FG_DIM,
            font=(FONT_UI, 8, "bold"), padx=10, pady=5,
            highlightthickness=1, highlightbackground=BORDER)
        self.engine_chip.pack(side="left", padx=(0, 6))
        self.model_chip = tk.Label(
            chips, text="", bg=BG_CARD, fg=FG,
            font=(FONT_UI, 8), padx=10, pady=5,
            highlightthickness=1, highlightbackground=BORDER)
        self.model_chip.pack(side="left")

        tk.Frame(main_area, bg=BORDER, height=1).grid(
            row=2, column=0, sticky="ew")

        self.content = ttk.Frame(main_area)
        self.content.grid(row=3, column=0, sticky="nsew",
                          padx=24, pady=(14, 12))
        self.views: dict[str, ttk.Frame] = {}
        self.views["workbench"] = self._build_workbench()
        self.views["team"] = self._build_team_view()
        self.views["tasks"] = self._build_tasks_view()
        self.views["models"] = self._build_models_view()
        self.views["tools"] = self._build_tools_view()
        self.views["files"] = self._build_files_view()
        self.views["ssh"] = self._build_ssh_view()
        self.views["settings"] = self._build_settings_view()
        self.views["logs"] = self._build_logs_view()

        bottom_shell = tk.Frame(
            main_area, bg=BG_SIDEBAR, highlightbackground=BORDER,
            highlightthickness=1)
        bottom_shell.grid(row=4, column=0, sticky="ew")
        bottom = ttk.Frame(bottom_shell, style="Sidebar.TFrame")
        bottom.pack(fill="x", padx=18, pady=10)
        self.offline_btn = ttk.Button(
            bottom,
            text=tr("go_online") if self.vm.offline else tr("go_offline"),
            command=self._toggle_offline)
        self.offline_btn.pack(side="left")
        self.workspace_label = ttk.Label(
            bottom, text=tr("workspace", path=self.app.workspace),
            style="SidebarDim.TLabel")
        self.workspace_label.pack(side="left", padx=12)

        model_row = ttk.Frame(bottom)
        model_row.pack(side="right")
        ttk.Label(model_row, text=tr("model"), style="Dim.TLabel").pack(side="left")
        self.model_box = ttk.Combobox(model_row, state="readonly", width=30)
        self.model_box.pack(side="left", padx=(6, 0))
        self.picker_btn = ttk.Button(
            model_row, text=tr("picker_reopen"), command=self.open_model_picker)
        self.picker_btn.pack(side="left", padx=(6, 0))
        self.model_box.bind("<<ComboboxSelected>>", self._on_model_selected)
        self._load_models([])

        self._show_view("workbench")
        self._sync_buttons()

    def _build_workbench(self) -> ttk.Frame:
        tr = self.tr
        view = ttk.Frame(self.content)
        hero = ttk.Frame(view)
        hero.pack(fill="x", pady=(0, 10))
        hero.grid_columnconfigure(0, weight=1)
        hero_copy = ttk.Frame(hero)
        hero_copy.grid(row=0, column=0, sticky="w")
        tk.Label(
            hero_copy, text="NEXUS MISSION CONTROL", bg=BG, fg=ACCENT,
            font=(FONT_UI, 7, "bold")).pack(anchor="w")
        ttk.Label(
            hero_copy, text="Agent 指挥台", style="Title.TLabel",
        ).pack(anchor="w", pady=(1, 0))
        ttk.Label(
            hero_copy,
            text="描述目标，NEXUS 会自主完成路由、规划、工具执行和结果核验。",
            style="Dim.TLabel",
        ).pack(anchor="w", pady=(2, 0))
        self.agent_badge = tk.Label(
            hero, text="●  NEXUS AGENT", bg=ACCENT_BG, fg=ACCENT,
            font=(FONT_MONO, 9, "bold"), padx=12, pady=7,
            highlightthickness=1, highlightbackground=ACCENT)
        self.agent_badge.grid(row=0, column=1, sticky="ne")

        quick = ttk.Frame(view)
        quick.pack(fill="x", pady=(0, 10))
        ttk.Label(quick, text="QUICK START", style="Dim.TLabel").pack(
            side="left", padx=(0, 10))
        self.quick_buttons = []
        for label, prompt in [
            ("服务器巡检", "检查当前连接服务器的 CPU、内存、磁盘和运行状态"),
            ("整理工作区", "列出当前工作区文件并整理一份概要"),
            ("总结文本", "总结下面这段文字："),
            ("系统诊断", "诊断当前系统负载、进程和网络状态"),
        ]:
            button = ttk.Button(
                quick, text=label,
                command=lambda value=prompt: self._quick_goal(value),
            )
            button.pack(side="left", padx=(0, 7))
            self.quick_buttons.append(button)

        self.engine_banner = tk.Frame(
            view, bg=BG_CARD, highlightbackground=WARNING,
            highlightthickness=1, bd=0)
        tk.Label(
            self.engine_banner, text="模型尚未就绪",
            bg=BG_CARD, fg=WARNING, font=(FONT_UI, 9, "bold"),
        ).pack(side="left", padx=(13, 8), pady=9)
        tk.Label(
            self.engine_banner,
            text="普通问答和文件任务需要 Ollama 与可用模型；计算仍可离线执行。",
            bg=BG_CARD, fg=FG_DIM, font=(FONT_UI, 9),
        ).pack(side="left", pady=9)
        ttk.Button(
            self.engine_banner, text="打开模型中心",
            command=lambda: self._show_view("models"),
        ).pack(side="right", padx=9, pady=6)
        self.engine_banner.pack(fill="x", pady=(0, 12))

        composer = tk.Frame(
            view, bg=BG_CARD, highlightbackground=BORDER,
            highlightthickness=1, bd=0)
        self.workbench_composer = composer
        composer.pack(fill="x", pady=(0, 12))
        mission_head = tk.Frame(composer, bg=BG_CARD)
        mission_head.pack(fill="x", padx=14, pady=(11, 5))
        tk.Label(
            mission_head, text="MISSION BRIEF", bg=BG_CARD, fg=ACCENT,
            font=(FONT_MONO, 8, "bold")).pack(side="left")
        tk.Label(
            mission_head, text="  Agent 将自动选择聊天、计算、文件或远程工具",
            bg=BG_CARD, fg=FG_DIM, font=(FONT_UI, 8)).pack(side="left")
        self.goal_entry = tk.Text(
            composer, height=5, wrap="word", bg=INPUT_BG, fg=FG,
            insertbackground=FG, relief="flat", padx=14, pady=12,
            font=(FONT_UI, 10), highlightthickness=1,
            highlightbackground=BORDER, highlightcolor=ACCENT,
            selectbackground=ACCENT_BG, selectforeground=FG)
        self.goal_entry.pack(fill="x", padx=12, pady=(0, 8))
        self.goal_entry.bind("<Control-Return>", lambda _e: self._start())
        self.goal_entry.bind("<<Modified>>", self._on_goal_changed)

        buttons = ttk.Frame(composer, style="Card.TFrame")
        buttons.pack(fill="x", padx=12, pady=(0, 12))
        ttk.Label(
            buttons, text="Ctrl + Enter  ·  local execution",
            style="CardDim.TLabel").pack(side="left")
        self.cancel_btn = ttk.Button(
            buttons, text=tr("stop"), command=self._cancel_task, state="disabled")
        self.cancel_btn.pack(side="right")
        self.start_btn = ttk.Button(
            buttons, text=tr("launch_agent"),
            style="Accent.TButton", command=self._start)
        self.start_btn.pack(side="right", padx=(0, 8))

        panes = tk.PanedWindow(
            view, orient="horizontal", bg=BG, bd=0, relief="flat",
            sashwidth=8, showhandle=False, opaqueresize=True)
        panes.pack(fill="both", expand=True)
        left = self._panel(panes)
        left_head = tk.Frame(left, bg=BG_CARD)
        left_head.pack(fill="x", padx=14, pady=(11, 5))
        tk.Label(
            left_head, text="EXECUTION TRACE", bg=BG_CARD, fg=ACCENT,
            font=(FONT_MONO, 7, "bold")).pack(anchor="w")
        left_title = tk.Frame(left_head, bg=BG_CARD)
        left_title.pack(fill="x", pady=(1, 0))
        tk.Label(
            left_title, text=tr("steps"), bg=BG_CARD, fg=FG,
            font=(FONT_UI, 11, "bold")).pack(side="left")
        self.steps_count = tk.Label(
            left_title, text="0", bg=BG_CARD, fg=FG_DIM,
            font=(FONT_MONO, 8))
        self.steps_count.pack(side="right")
        self.steps_view = scrolledtext.ScrolledText(
            left, wrap="word", bg=BG_CARD, fg=FG, relief="flat",
            bd=0, highlightthickness=0, insertbackground=FG,
            selectbackground=ACCENT_BG, selectforeground=FG,
            font=(FONT_MONO, 10), padx=14, pady=11,
            spacing1=4, spacing3=7,
            state="disabled")
        self.steps_view.tag_configure("ok", foreground=OK)
        self.steps_view.tag_configure("err", foreground=DANGER)
        self.steps_view.tag_configure("index", foreground=FG_DIM)
        self.steps_view.tag_configure("tool", foreground=ACCENT,
                                      font=(FONT_MONO, 10, "bold"))
        self.steps_view.tag_configure("detail", foreground=FG)
        self.steps_view.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.steps_empty = tk.Label(
            left, text="NEXUS\n等待新的 Agent 任务",
            bg=BG_CARD, fg=FG_DIM, justify="center",
            font=(FONT_UI, 10))
        self.steps_empty.place(relx=0.5, rely=0.54, anchor="center")
        panes.add(left, stretch="always", minsize=360, width=720)

        right = self._panel(panes)
        right_head = tk.Frame(right, bg=BG_CARD)
        right_head.pack(fill="x", padx=14, pady=(11, 5))
        tk.Label(
            right_head, text="AGENT STREAM", bg=BG_CARD, fg=ACCENT_2,
            font=(FONT_MONO, 7, "bold")).pack(anchor="w")
        right_title = tk.Frame(right_head, bg=BG_CARD)
        right_title.pack(fill="x", pady=(1, 0))
        tk.Label(
            right_title, text=tr("activity"), bg=BG_CARD, fg=FG,
            font=(FONT_UI, 11, "bold")).pack(side="left")
        self.log_count = tk.Label(
            right_title, text="0", bg=BG_CARD, fg=FG_DIM,
            font=(FONT_MONO, 8))
        self.log_count.pack(side="right")
        self.log_view = scrolledtext.ScrolledText(
            right, wrap="word", bg=BG_CARD, fg=FG_DIM, relief="flat",
            bd=0, highlightthickness=0, insertbackground=FG,
            selectbackground=ACCENT_BG, selectforeground=FG,
            font=(FONT_MONO, 9), padx=14, pady=11,
            spacing1=3, spacing3=5, state="disabled")
        self.log_view.tag_configure("err", foreground=DANGER)
        self.log_view.tag_configure("warn", foreground=WARNING)
        self.log_view.tag_configure("bullet", foreground=ACCENT)
        self.log_view.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        self.log_empty = tk.Label(
            right, text="Agent stream\n事件将在这里实时出现",
            bg=BG_CARD, fg=FG_DIM, justify="center",
            font=(FONT_UI, 10))
        self.log_empty.place(relx=0.5, rely=0.54, anchor="center")
        panes.add(right, stretch="always", minsize=260, width=480)
        return view

    def _panel(self, parent) -> tk.Frame:
        """A restrained one-pixel card; ttk frames cannot express this edge."""
        return tk.Frame(
            parent, bg=BG_CARD, highlightbackground=BORDER,
            highlightthickness=1, bd=0, relief="flat")

    def _build_team_view(self) -> ttk.Frame:
        view = ttk.Frame(self.content)
        ttk.Label(view, text="多 Agent 协作", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            view, text="研究、工程与审查角色并发协作；低内存机器自动限制并发。",
            style="Dim.TLabel").pack(anchor="w", pady=(0, 10))
        card = ttk.Frame(view, style="Card.TFrame")
        card.pack(fill="x", pady=(0, 10))
        self.team_goal = tk.Text(
            card, height=4, wrap="word", bg=INPUT_BG, fg=FG,
            insertbackground=FG, relief="flat", padx=12, pady=10,
            font=("Segoe UI", 10), highlightthickness=1,
            highlightbackground=BORDER, highlightcolor=ACCENT)
        self.team_goal.pack(fill="x", padx=12, pady=(12, 8))
        row = ttk.Frame(card, style="Card.TFrame")
        row.pack(fill="x", padx=12, pady=(0, 12))
        self.team_agent_vars = {
            name: tk.BooleanVar(value=True)
            for name in ("researcher", "engineer", "reviewer")
        }
        for name, variable in self.team_agent_vars.items():
            ttk.Checkbutton(row, text=name, variable=variable).pack(
                side="left", padx=(0, 12))
        ttk.Button(row, text="开始协作", style="Accent.TButton",
                   command=self._run_team_from_ui).pack(side="right")
        self.team_output = scrolledtext.ScrolledText(
            view, wrap="word", bg=BG_CARD, fg=FG, relief="flat",
            font=("Consolas", 10), padx=12, pady=10, state="disabled")
        self.team_output.pack(fill="both", expand=True)
        self.team_message = ttk.Label(view, text="", style="Dim.TLabel")
        self.team_message.pack(anchor="w", pady=(6, 0))
        return view

    def _tree(self, parent, columns: tuple[str, ...], headings: dict[str, str],
              height: int = 10) -> ttk.Treeview:
        frame = self._panel(parent)
        tree = ttk.Treeview(
            frame, columns=columns, show="headings", height=height,
            style="Plain.Treeview")
        for column in columns:
            tree.heading(column, text=headings.get(column, column))
            tree.column(column, width=140, stretch=True)
        scrollbar = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        tree.configure(yscrollcommand=scrollbar.set)
        tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        tree._frame = frame  # type: ignore[attr-defined]
        return tree

    def _build_tasks_view(self) -> ttk.Frame:
        view = ttk.Frame(self.content)
        ttk.Label(view, text="任务管理", style="Title.TLabel").pack(anchor="w")
        ttk.Label(view, text="查看任务账本、取消运行中的任务或恢复中断任务。",
                  style="Dim.TLabel").pack(anchor="w", pady=(0, 10))
        toolbar = ttk.Frame(view)
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(toolbar, text="刷新", command=self._refresh_tasks).pack(side="left")
        ttk.Button(toolbar, text="取消选中", command=self._cancel_selected_task).pack(side="left", padx=6)
        ttk.Button(toolbar, text="恢复选中", command=self._resume_selected_task).pack(side="left")
        self.tasks_tree = self._tree(
            view, ("id", "status", "goal"), {"id": "ID", "status": "状态", "goal": "任务"},
            height=16)
        self.tasks_tree._frame.pack(fill="both", expand=True)  # type: ignore[attr-defined]
        return view

    def _build_models_view(self) -> ttk.Frame:
        view = ttk.Frame(self.content)
        ttk.Label(view, text="模型中心", style="Title.TLabel").pack(anchor="w")
        self.models_summary = ttk.Label(view, text="", style="Dim.TLabel")
        self.models_summary.pack(anchor="w", pady=(2, 10))

        status_card = tk.Frame(
            view, bg=BG_CARD, highlightbackground=BORDER,
            highlightthickness=1, bd=0)
        status_card.pack(fill="x", pady=(0, 10))
        self.models_diagnostic = tk.Label(
            status_card, text="正在检测本地模型引擎…", bg=BG_CARD, fg=FG_DIM,
            justify="left", anchor="w", wraplength=820,
            font=(FONT_UI, 9))
        self.models_diagnostic.pack(side="left", fill="x", expand=True,
                                    padx=14, pady=11)
        self.start_engine_btn = ttk.Button(
            status_card, text="启动本地引擎",
            command=self._start_local_engine)
        self.start_engine_btn.pack(side="right", padx=10, pady=8)

        toolbar = ttk.Frame(view)
        toolbar.pack(fill="x", pady=(0, 8))
        ttk.Button(toolbar, text="使用选中模型", style="Accent.TButton",
                   command=self._use_selected_model).pack(side="left")
        ttk.Button(toolbar, text="重新检测硬件",
                   command=self.open_model_picker).pack(side="left", padx=6)
        ttk.Button(toolbar, text="刷新", command=self._refresh_models_view).pack(side="left")
        self.models_tree = self._tree(
            view, ("name", "state", "detail"),
            {"name": "模型", "state": "状态", "detail": "说明"}, height=11)
        self.models_tree._frame.pack(fill="both", expand=True, pady=(0, 10))  # type: ignore[attr-defined]
        pull_row = ttk.Frame(view)
        pull_row.pack(fill="x")
        ttk.Label(pull_row, text="模型名称", style="Dim.TLabel").pack(
            side="left", padx=(0, 8))
        self.model_pull_var = tk.StringVar()
        ttk.Entry(pull_row, textvariable=self.model_pull_var).pack(
            side="left", fill="x", expand=True)
        ttk.Button(pull_row, text="下载模型",
                   command=self._pull_model_from_view).pack(
                       side="left", padx=(8, 0))
        return view

    def _build_tools_view(self) -> ttk.Frame:
        view = ttk.Frame(self.content)
        ttk.Label(view, text="工具中心", style="Title.TLabel").pack(anchor="w")
        ttk.Label(view, text="显示真实权限状态；危险工具仍由确认机制保护。",
                  style="Dim.TLabel").pack(anchor="w", pady=(0, 10))
        ttk.Button(view, text="刷新", command=self._refresh_tools).pack(anchor="w", pady=(0, 8))
        self.tools_tree = self._tree(
            view, ("name", "scope", "allowed", "danger", "description"),
            {"name": "工具", "scope": "权限", "allowed": "状态",
             "danger": "风险", "description": "说明"}, height=18)
        self.tools_tree._frame.pack(fill="both", expand=True)  # type: ignore[attr-defined]
        return view

    def _build_files_view(self) -> ttk.Frame:
        view = ttk.Frame(self.content)
        ttk.Label(view, text="文件管理", style="Title.TLabel").pack(anchor="w")
        ttk.Label(view, text="操作范围限制在当前工作区，支持导入和导出。",
                  style="Dim.TLabel").pack(anchor="w", pady=(0, 10))
        bar = ttk.Frame(view)
        bar.pack(fill="x", pady=(0, 8))
        self.file_path_var = tk.StringVar(value=".")
        ttk.Entry(bar, textvariable=self.file_path_var, width=28).pack(side="left")
        ttk.Button(bar, text="浏览", command=self._refresh_files).pack(side="left", padx=6)
        ttk.Button(bar, text="导入文件", command=self._import_file).pack(side="left")
        ttk.Button(bar, text="导出选中", command=self._export_selected_file).pack(side="left", padx=6)
        self.file_listbox = tk.Listbox(
            view, height=8, bg=BG_CARD, fg=FG, selectbackground=ACCENT_BG,
            selectforeground=FG, relief="flat", highlightthickness=1,
            highlightbackground=BORDER, font=("Segoe UI", 10))
        self.file_listbox.pack(fill="x", pady=(0, 8))
        self.file_listbox.bind("<Double-Button-1>", lambda _e: self._open_selected_file())

        edit_bar = ttk.Frame(view)
        edit_bar.pack(fill="x", pady=(0, 6))
        self.file_edit_path = tk.StringVar()
        ttk.Entry(edit_bar, textvariable=self.file_edit_path).pack(side="left", fill="x", expand=True)
        ttk.Button(edit_bar, text="打开", command=self._open_selected_file).pack(side="left", padx=(6, 0))
        ttk.Button(edit_bar, text="保存", command=self._save_file).pack(side="left", padx=(6, 0))
        ttk.Button(edit_bar, text="删除", command=self._delete_selected_file).pack(side="left", padx=(6, 0))
        self.file_editor = tk.Text(
            view, wrap="word", bg=INPUT_BG, fg=FG, insertbackground=FG,
            relief="flat", padx=12, pady=10, font=("Consolas", 10),
            highlightthickness=1, highlightbackground=BORDER)
        self.file_editor.pack(fill="both", expand=True)
        self.file_message = ttk.Label(view, text="", style="Dim.TLabel")
        self.file_message.pack(anchor="w", pady=(6, 0))
        return view

    def _build_ssh_view(self) -> ttk.Frame:
        view = ttk.Frame(self.content)
        tk.Label(
            view, text="REMOTE OPERATIONS", bg=BG, fg=ACCENT,
            font=(FONT_MONO, 7, "bold")).pack(anchor="w")
        ttk.Label(
            view, text="SSH Agent Bridge", style="Title.TLabel",
        ).pack(anchor="w", pady=(1, 0))
        self.ssh_summary = ttk.Label(view, text="", style="Dim.TLabel")
        self.ssh_summary.pack(anchor="w", pady=(2, 10))

        self.ssh_offline_banner = tk.Frame(
            view, bg=BG_CARD, highlightbackground=WARNING,
            highlightthickness=1, bd=0)
        tk.Label(
            self.ssh_offline_banner, text="离线隔离会阻止 SSH",
            bg=BG_CARD, fg=WARNING, font=(FONT_UI, 9, "bold"),
        ).pack(side="left", padx=(13, 8), pady=9)
        self.ssh_offline_text = tk.Label(
            self.ssh_offline_banner,
            text="SSH 必须访问远程网络；点击“连接”时会询问是否暂时切换到在线模式。",
            bg=BG_CARD, fg=FG_DIM, font=(FONT_UI, 9),
        )
        self.ssh_offline_text.pack(side="left", pady=9)
        ttk.Button(
            self.ssh_offline_banner, text="切换到在线",
            command=lambda: self._set_offline(False),
        ).pack(side="right", padx=9, pady=6)

        self.ssh_notebook = ttk.Notebook(view)
        self.ssh_notebook.pack(fill="both", expand=True)
        connect_tab = ttk.Frame(self.ssh_notebook)
        console_tab = ttk.Frame(self.ssh_notebook)
        self.ssh_notebook.add(connect_tab, text="  连接与 Agent  ")
        self.ssh_notebook.add(console_tab, text="  手动终端与文件  ")

        form = self._panel(connect_tab)
        form.pack(fill="x", pady=(0, 10))
        self.ssh_form_frame = form
        form.grid_columnconfigure(1, weight=1)
        self.ssh_vars = {
            "host": tk.StringVar(), "port": tk.StringVar(value="22"),
            "user": tk.StringVar(), "auth": tk.StringVar(value="password"),
            "passphrase": tk.StringVar(),
        }
        for row_index, (label, key) in enumerate([
            ("主机 / SSH 地址", "host"), ("端口", "port"),
            ("用户名", "user"), ("认证方式", "auth"),
        ]):
            ttk.Label(form, text=label, style="CardDim.TLabel").grid(
                row=row_index, column=0, sticky="w", padx=(14, 10), pady=6)
            if key == "auth":
                control = ttk.Combobox(
                    form, textvariable=self.ssh_vars[key],
                    values=("password", "key"), state="readonly")
                control.bind("<<ComboboxSelected>>",
                             lambda _event: self._on_ssh_auth_change())
            else:
                control = ttk.Entry(form, textvariable=self.ssh_vars[key])
            control.grid(row=row_index, column=1, sticky="ew",
                         padx=(0, 14), pady=6)

        ttk.Label(form, text="密码 / 私钥", style="CardDim.TLabel").grid(
            row=4, column=0, sticky="nw", padx=(14, 10), pady=(8, 6))
        secret_area = tk.Frame(form, bg=BG_CARD)
        secret_area.grid(row=4, column=1, sticky="ew",
                         padx=(0, 14), pady=(7, 6))
        self.ssh_secret_entry = ttk.Entry(secret_area, show="•")
        self.ssh_secret_entry.pack(fill="x")

        self.ssh_key_frame = tk.Frame(secret_area, bg=BG_CARD)
        self.ssh_key_text = tk.Text(
            self.ssh_key_frame, height=4, wrap="none", bg=INPUT_BG, fg=FG,
            insertbackground=FG, relief="flat", bd=0,
            highlightthickness=1, highlightbackground=BORDER,
            selectbackground=ACCENT_BG, selectforeground=FG,
            font=(FONT_MONO, 9), padx=8, pady=7)
        self.ssh_key_text.pack(side="left", fill="both", expand=True)
        ttk.Button(
            self.ssh_key_frame, text="选择私钥文件",
            command=self._load_private_key_file,
        ).pack(side="left", padx=(8, 0))

        ttk.Label(form, text="私钥口令", style="CardDim.TLabel").grid(
            row=5, column=0, sticky="w", padx=(14, 10), pady=6)
        ttk.Entry(
            form, textvariable=self.ssh_vars["passphrase"], show="•",
        ).grid(row=5, column=1, sticky="ew", padx=(0, 14), pady=6)

        tk.Label(
            form,
            text=(
                "连接后，NEXUS Agent 可直接协助操作此服务器；每条远程命令"
                "执行前仍会向你确认。"
            ),
            bg=BG_CARD, fg=FG_DIM, font=(FONT_UI, 9),
            justify="left", anchor="w",
        ).grid(row=6, column=0, columnspan=2, sticky="ew",
               padx=14, pady=(4, 2))

        ssh_actions = ttk.Frame(form, style="Card.TFrame")
        ssh_actions.grid(row=7, column=0, columnspan=2, sticky="w",
                         padx=12, pady=(5, 12))
        ttk.Button(ssh_actions, text="保存服务器", style="Accent.TButton",
                   command=self._save_ssh_server).pack(side="left")
        ttk.Button(ssh_actions, text="连接", command=self._connect_ssh).pack(side="left", padx=6)
        ttk.Button(ssh_actions, text="断开", command=self._disconnect_ssh).pack(side="left")
        ttk.Button(ssh_actions, text="新建", command=self._reset_ssh_form).pack(
            side="left", padx=6)
        ttk.Button(ssh_actions, text="删除",
                   command=self._delete_ssh_server).pack(side="left")

        self.ssh_servers_tree = self._tree(
            connect_tab, ("name", "address", "agent", "state"),
            {"name": "服务器", "address": "地址", "agent": "Agent", "state": "连接"},
            height=10)
        self.ssh_servers_tree._frame.pack(
            fill="both", expand=True, pady=(0, 8))  # type: ignore[attr-defined]
        self.ssh_servers_tree.bind("<<TreeviewSelect>>", self._on_ssh_select)

        terminal = self._panel(console_tab)
        terminal.pack(fill="x", pady=(8, 8))
        self.ssh_command_var = tk.StringVar()
        ttk.Entry(terminal, textvariable=self.ssh_command_var).pack(
            side="left", fill="x", expand=True, padx=12, pady=10)
        ttk.Button(terminal, text="执行", command=self._run_ssh_command).pack(
            side="right", padx=10, pady=8)
        self.ssh_output = scrolledtext.ScrolledText(
            console_tab, height=16, bg="#070b0f", fg="#b8e7c3", relief="flat",
            bd=0, highlightthickness=0, insertbackground="#b8e7c3",
            selectbackground=ACCENT_BG, selectforeground=FG,
            font=(FONT_MONO, 9), padx=12, pady=9,
            spacing1=2, spacing3=3, state="disabled")
        self.ssh_output.pack(fill="both", expand=True, pady=(0, 8))

        remote_bar = ttk.Frame(console_tab)
        remote_bar.pack(fill="x")
        self.ssh_remote_path = tk.StringVar(value=".")
        ttk.Entry(remote_bar, textvariable=self.ssh_remote_path, width=26).pack(side="left")
        ttk.Button(remote_bar, text="远程浏览", command=self._refresh_ssh_files).pack(side="left", padx=6)
        ttk.Button(remote_bar, text="下载选中", command=self._download_ssh_selected).pack(side="left")
        ttk.Button(remote_bar, text="上传文件", command=self._upload_ssh_file).pack(side="left", padx=6)
        self.ssh_files_list = tk.Listbox(
            console_tab, height=6, bg=BG_CARD, fg=FG, selectbackground=ACCENT_BG,
            relief="flat", highlightthickness=1, highlightbackground=BORDER)
        self.ssh_files_list.pack(fill="x", pady=(6, 0))
        self.ssh_files_list.bind(
            "<Double-Button-1>", lambda _e: self._open_ssh_selected_entry())
        self._on_ssh_auth_change()
        return view

    def _build_settings_view(self) -> ttk.Frame:
        view = ttk.Frame(self.content)
        ttk.Label(view, text="系统设置", style="Title.TLabel").pack(anchor="w")
        ttk.Label(view, text="设置会写入当前配置文件，并在对应运行路径生效。",
                  style="Dim.TLabel").pack(anchor="w", pady=(0, 10))
        self.settings_vars: dict[str, Any] = {}
        settings_grid = ttk.Frame(view)
        settings_grid.pack(fill="x")
        keys = [
            ("model.backend", "模型后端", ("ollama", "openai")),
            ("model.host", "Ollama 地址", None),
            ("model.base_url", "OpenAI Base URL", None),
            ("model.api_key_env", "API Key 环境变量", None),
            ("model.name", "当前模型", None),
            ("model.timeout", "模型超时", None),
            ("agent.max_steps", "任务最大步数", None),
            ("security.write_scope", "写入范围", ("workspace", "read_only")),
            ("ui.theme", "主题", ("dark", "light")),
            ("ui.language", "语言", ("zh", "en")),
        ]
        for index, (key, label, choices) in enumerate(keys):
            row, column = divmod(index, 2)
            box = self._panel(settings_grid)
            box.grid(row=row, column=column, sticky="ew", padx=5, pady=5)
            settings_grid.grid_columnconfigure(column, weight=1)
            ttk.Label(box, text=label, style="CardDim.TLabel").pack(
                anchor="w", padx=10, pady=(8, 2))
            value = self.app.config.get(key)
            var = tk.StringVar(value=str(value))
            self.settings_vars[key] = var
            if choices:
                ttk.Combobox(box, textvariable=var, values=choices,
                             state="readonly").pack(fill="x", padx=10, pady=(0, 8))
            else:
                ttk.Entry(box, textvariable=var).pack(fill="x", padx=10, pady=(0, 8))
        bool_row = ttk.Frame(view)
        bool_row.pack(fill="x", pady=12)
        for key, label in [
            ("tools.confirm_dangerous", "危险操作确认"),
            ("tools.shell_enabled", "启用本机 Shell"),
            ("agent.use_memory", "启用长期记忆"),
        ]:
            var = tk.BooleanVar(value=bool(self.app.config.get(key)))
            self.settings_vars[key] = var
            ttk.Checkbutton(bool_row, text=label, variable=var).pack(side="left", padx=(0, 16))
        ttk.Button(view, text="保存设置", style="Accent.TButton",
                   command=self._save_settings).pack(anchor="w")
        self.settings_message = ttk.Label(view, text="", style="Dim.TLabel")
        self.settings_message.pack(anchor="w", pady=(8, 0))
        return view

    def _build_logs_view(self) -> ttk.Frame:
        view = ttk.Frame(self.content)
        ttk.Label(view, text="日志与运行状态", style="Title.TLabel").pack(anchor="w")
        self.logs_summary = ttk.Label(view, text="", style="Dim.TLabel")
        self.logs_summary.pack(anchor="w", pady=(0, 8))
        ttk.Button(view, text="刷新", command=self._refresh_logs).pack(anchor="w", pady=(0, 8))
        self.audit_view = scrolledtext.ScrolledText(
            view, wrap="word", bg=BG_CARD, fg=FG_DIM, relief="flat",
            font=("Consolas", 9), padx=10, pady=8, state="disabled")
        self.audit_view.pack(fill="both", expand=True)
        return view

    def _show_view(self, name: str) -> None:
        for key, frame in self.views.items():
            if key == name:
                frame.pack(fill="both", expand=True)
            else:
                frame.pack_forget()
        for key, button in self.nav_buttons.items():
            button.configure(
                bg=ACCENT_BG if key == name else BG_SIDEBAR,
                fg=FG if key == name else FG_DIM,
                font=(FONT_UI, 10, "bold" if key == name else "normal"),
            )
        refreshers = {
            "tasks": self._refresh_tasks,
            "models": self._refresh_models_view,
            "tools": self._refresh_tools,
            "files": self._refresh_files,
            "ssh": self._refresh_ssh,
            "logs": self._refresh_logs,
        }
        refresh = refreshers.get(name)
        if refresh:
            try:
                refresh()
            except Exception as exc:
                self._append_log(f"刷新失败: {exc}")

    def _run_async(self, work, success, failure=None) -> None:
        def worker() -> None:
            try:
                result = work()
            except Exception as exc:
                message = f"{type(exc).__name__}: {exc}"
                callback = failure or (lambda text: self._append_log(f"错误: {text}"))
                self._ui_call(lambda: callback(message))
            else:
                self._ui_call(lambda: success(result))
        threading.Thread(target=worker, daemon=True).start()

    def _run_team_from_ui(self) -> None:
        goal = self.team_goal.get("1.0", "end").strip()
        agents = [
            name for name, variable in self.team_agent_vars.items()
            if variable.get()
        ]
        if not goal or not agents:
            self.team_message.configure(text="请输入目标并至少选择一个角色")
            return
        self.team_message.configure(text="多 Agent 协作运行中…")

        def done(result: dict[str, Any]) -> None:
            blocks = [result.get("summary") or ""]
            for conflict in result.get("conflicts") or []:
                blocks.append(f"[conflict] {conflict}")
            self.team_output.configure(state="normal")
            self.team_output.delete("1.0", "end")
            self.team_output.insert("1.0", "\n\n".join(blocks))
            self.team_output.configure(state="disabled")
            self.team_message.configure(
                text=f"任务 {result.get('task_id', '')} · "
                     f"并发 {result.get('parallelism')} · "
                     f"{result.get('elapsed_ms')} ms")
            self._refresh_tasks()

        self._run_async(
            lambda: self.app.run_team(goal, agents),
            done,
            lambda message: self.team_message.configure(text=message),
        )

    # ------------------------------------------------------------- tasks view
    def _refresh_tasks(self) -> None:
        self.tasks_tree.delete(*self.tasks_tree.get_children())
        for record in self.app.store.list_tasks(limit=100):
            self.tasks_tree.insert(
                "", "end", iid=record["id"],
                values=(record["id"], record["status"], record["goal"][:120]))

    def _selected_task(self) -> str:
        selection = self.tasks_tree.selection()
        return selection[0] if selection else ""

    def _cancel_selected_task(self) -> None:
        task_id = self._selected_task()
        if not task_id:
            return
        self.app.runner.cancel(task_id)
        self._refresh_tasks()

    def _resume_selected_task(self) -> None:
        task_id = self._selected_task()
        if not task_id:
            return
        try:
            self.app.runner.resume(task_id)
        except Exception as exc:
            self._append_log(f"恢复失败: {exc}")
            return
        self._append_log(f"任务已恢复: {task_id}")
        self._refresh_tasks()

    # ------------------------------------------------------------ models view
    def _refresh_models_view(self) -> None:
        provider = getattr(self.app.adapter, "name", "")
        active = self.app.models.active() or "未选择"
        self.models_summary.configure(
            text=f"后端：{provider} · 当前模型：{active} · "
                 f"{'离线' if self.app.offline else '在线'}")
        self.models_tree.delete(*self.models_tree.get_children())
        self.start_engine_btn.configure(
            state="normal" if provider == "ollama" else "disabled")

        def done(items) -> None:
            names = [info.name for info in items]
            self._load_models(names)
            for info in items:
                self.models_tree.insert(
                    "", "end", iid=info.name,
                    values=(
                        info.name,
                        "当前" if info.name == self.app.models.active() else "已安装",
                        f"{info.parameter_size} {info.quantization} "
                        f"ctx={info.context_length}".strip(),
                    ))
            active_name = self.app.models.active()
            if not names:
                self.models_diagnostic.configure(
                    text=("Ollama 已运行，但还没有本地模型。请联网后在终端运行 "
                          "`ollama pull qwen2.5:0.5b`，或在上方输入模型名下载。"),
                    fg=WARNING)
            elif active_name and active_name not in names:
                self.models_diagnostic.configure(
                    text=(f"配置的模型 {active_name} 未安装。请选中一个已安装模型"
                          "并点击“使用选中模型”。"),
                    fg=WARNING)
            elif active_name:
                self.models_diagnostic.configure(
                    text=f"模型引擎就绪，当前使用 {active_name}。",
                    fg=OK)
            else:
                self.models_diagnostic.configure(
                    text="模型引擎已运行，但尚未选择模型。",
                    fg=WARNING)

        def failed(message: str) -> None:
            self.models_tree.insert(
                "", "end", values=("无法读取模型", message, ""))
            self.models_diagnostic.configure(
                text=("本地 Ollama 未启动或不可达。请先运行 `ollama serve`，"
                      f"或点击“启动本地引擎”。\n{message}"),
                fg=DANGER)

        self._run_async(self.app.models.installed, done, failed)

    def _start_local_engine(self) -> None:
        self.start_engine_btn.configure(state="disabled")
        self.models_diagnostic.configure(
            text="正在请求启动本地 Ollama…", fg=FG_DIM)

        def work():
            result = self.app.start_model_engine()
            if not result.get("ok"):
                raise RuntimeError(result.get("detail") or "Ollama 启动失败")
            for _ in range(24):
                if self.app.adapter.available():
                    return result
                time.sleep(0.25)
            return result

        def done(_result) -> None:
            self._append_log("本地模型引擎已启动")
            self._refresh_models_view()
            self._start_engine_probe()

        def failed(message: str) -> None:
            self.models_diagnostic.configure(
                text=f"未能启动 Ollama：{message}", fg=DANGER)
            self.start_engine_btn.configure(state="normal")

        self._run_async(work, done, failed)

    def _use_selected_model(self) -> None:
        selection = self.models_tree.selection()
        if not selection:
            return
        name = selection[0]

        def done(_value) -> None:
            self._apply_active_model(name)
            self._refresh_models_view()

        def failed(message: str) -> None:
            self._append_log(self.tr("model_switch_failed", model=name,
                                     reason=message))

        self._run_async(lambda: self.app.set_model(name), done, failed)

    def _pull_model_from_view(self) -> None:
        name = self.model_pull_var.get().strip()
        if not name:
            return
        if self.app.offline:
            self._append_log(self.tr("pull_needs_online"))
            return
        if not self._ask(f"下载模型 {name}？先确认 Ollama 已启动。"):
            return
        self._append_log(self.tr("model_pull_started", model=name))

        def done(_result) -> None:
            self._append_log(self.tr("model_pull_done", model=name))
            self._run_async(lambda: self.app.set_model(name),
                            lambda _v: (self._apply_active_model(name),
                                        self._refresh_models_view()),
                            lambda msg: self._append_log(msg))

        def failed(message: str) -> None:
            self._append_log(self.tr("model_pull_failed", model=name,
                                     reason=message))

        self._run_async(lambda: self.app.models.pull(name), done, failed)

    # ------------------------------------------------------------- tools view
    def _refresh_tools(self) -> None:
        self.tools_tree.delete(*self.tools_tree.get_children())
        for tool in self.app.tools.describe():
            self.tools_tree.insert("", "end", values=(
                tool["name"], tool["scope"],
                "可调用" if tool["allowed"] else "未授权",
                "需确认" if tool["dangerous"] else "普通",
                tool["description"],
            ))

    # ------------------------------------------------------------- files view
    def _refresh_files(self) -> None:
        path = self.file_path_var.get().strip() or "."
        try:
            entries = self.app.sandbox.list_dir(path)
        except Exception as exc:
            self.file_message.configure(text=f"读取目录失败: {exc}")
            return
        self._file_entries = entries
        self.file_listbox.delete(0, "end")
        for entry in entries:
            icon = "DIR " if entry["type"] == "dir" else "FILE"
            self.file_listbox.insert(
                "end", f"{icon}  {entry['name']}  ({entry['size']} bytes)")
        self.file_message.configure(text=f"目录：{path}")

    def _selected_file_entry(self) -> dict | None:
        selection = self.file_listbox.curselection()
        if not selection or not hasattr(self, "_file_entries"):
            return None
        index = int(selection[0])
        return self._file_entries[index] if index < len(self._file_entries) else None

    def _open_selected_file(self) -> None:
        entry = self._selected_file_entry()
        if entry is None:
            return
        if entry["type"] == "dir":
            self.file_path_var.set(entry["relpath"])
            self._refresh_files()
            return
        try:
            content = self.app.sandbox.read_text(entry["relpath"])
        except Exception as exc:
            self.file_message.configure(text=str(exc))
            return
        self.file_edit_path.set(entry["relpath"])
        self.file_editor.delete("1.0", "end")
        self.file_editor.insert("1.0", content)
        self.file_message.configure(text=f"已打开：{entry['relpath']}")

    def _save_file(self) -> None:
        path = self.file_edit_path.get().strip()
        if not path:
            return
        try:
            self.app.sandbox.write_text(path, self.file_editor.get("1.0", "end-1c"))
        except Exception as exc:
            self.file_message.configure(text=f"保存失败: {exc}")
            return
        self.file_message.configure(text=f"已保存：{path}")
        self._refresh_files()

    def _delete_selected_file(self) -> None:
        entry = self._selected_file_entry()
        if entry is None or not messagebox.askyesno(
                "NEXUS", f"删除 {entry['relpath']}？此操作不可撤销。"):
            return
        try:
            self.app.sandbox.delete(entry["relpath"])
        except Exception as exc:
            self.file_message.configure(text=f"删除失败: {exc}")
            return
        self.file_message.configure(text=f"已删除：{entry['relpath']}")
        self._refresh_files()

    def _import_file(self) -> None:
        source = filedialog.askopenfilename(title="导入文件到工作区")
        if not source:
            return
        from pathlib import Path

        base = Path(self.file_path_var.get().strip() or ".")
        target = str(base / Path(source).name)
        try:
            target_path = self.app.sandbox.write_bytes(target, b"")
            with open(source, "rb") as src, open(target_path, "wb") as dst:
                while True:
                    chunk = src.read(256 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
        except Exception as exc:
            self.file_message.configure(text=f"导入失败: {exc}")
            return
        self.file_message.configure(text=f"已导入：{target}")
        self._refresh_files()

    def _export_selected_file(self) -> None:
        entry = self._selected_file_entry()
        if entry is None or entry["type"] != "file":
            return
        destination = filedialog.asksaveasfilename(
            title="导出文件", initialfile=entry["name"])
        if not destination:
            return
        try:
            source = self.app.sandbox.resolve(entry["relpath"])
            with open(source, "rb") as src, open(destination, "wb") as dst:
                while True:
                    chunk = src.read(256 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
        except Exception as exc:
            self.file_message.configure(text=f"导出失败: {exc}")
            return
        self.file_message.configure(text=f"已导出到：{destination}")

    # -------------------------------------------------------------- ssh view
    def _refresh_ssh(self, message: str | None = None) -> None:
        def done(status: dict[str, Any]) -> None:
            available = bool(status.get("available"))
            servers = status.get("servers") or []
            self._ssh_servers = servers
            if available and self.app.offline:
                self.ssh_offline_text.configure(
                    text=("当前离线隔离模式会阻止连接；点击“连接”时会询问是否"
                          "暂时切换到在线模式。"))
                if not self.ssh_offline_banner.winfo_ismapped():
                    self.ssh_offline_banner.pack(
                        fill="x", pady=(0, 10), before=self.ssh_notebook)
            else:
                self.ssh_offline_banner.pack_forget()
            default_summary = (
                (("SSH 后端就绪 · 离线隔离" if self.app.offline
                  else "SSH 后端就绪 · 在线模式")
                 if available else status.get("reason") or "SSH 后端不可用")
                + (f" · {len(servers)} 台服务器" if available else "")
            )
            self.ssh_summary.configure(text=message or default_summary)
            self.ssh_servers_tree.delete(*self.ssh_servers_tree.get_children())
            for server in servers:
                self.ssh_servers_tree.insert(
                    "", "end", iid=server["id"],
                    values=(
                        server["name"],
                        f"{server['username']}@{server['host']}:{server['port']}",
                        "允许" if server["agent_enabled"] else "关闭",
                        "已连接" if server["connected"] else "未连接",
                    ))
            selected = getattr(self, "_ssh_selected_id", "")
            if selected in {server["id"] for server in servers}:
                self.ssh_servers_tree.selection_set(selected)
                self.ssh_servers_tree.focus(selected)

        self._run_async(self.app.ssh.status, done,
                        lambda msg: self.ssh_summary.configure(text=msg))

    def _on_ssh_select(self, _event=None) -> None:
        selection = self.ssh_servers_tree.selection()
        if not selection:
            return
        server = next((s for s in getattr(self, "_ssh_servers", [])
                       if s["id"] == selection[0]), None)
        if server is None:
            return
        self._ssh_selected_id = server["id"]
        self.ssh_vars["host"].set(server["host"])
        self.ssh_vars["port"].set(str(server["port"]))
        self.ssh_vars["user"].set(server["username"])
        self.ssh_vars["auth"].set(server["auth_type"])
        self._set_ssh_secret("")
        self._on_ssh_auth_change()

    def _on_ssh_auth_change(self) -> None:
        """Show a masked password field or a multiline private-key editor."""
        if getattr(self, "ssh_vars", {}).get("auth") is None:
            return
        if self.ssh_vars["auth"].get() == "key":
            self.ssh_secret_entry.pack_forget()
            self.ssh_key_frame.pack(fill="x")
        else:
            self.ssh_key_frame.pack_forget()
            self.ssh_secret_entry.pack(fill="x")

    def _ssh_secret_value(self) -> str:
        if self.ssh_vars["auth"].get() == "key":
            return self.ssh_key_text.get("1.0", "end-1c")
        return self.ssh_secret_entry.get()

    def _set_ssh_secret(self, value: str) -> None:
        self.ssh_secret_entry.delete(0, "end")
        self.ssh_secret_entry.insert(0, value)
        self.ssh_key_text.delete("1.0", "end")
        if value:
            self.ssh_key_text.insert("1.0", value)

    def _load_private_key_file(self) -> None:
        from pathlib import Path

        source = filedialog.askopenfilename(
            title="选择 SSH 私钥文件",
            filetypes=[("SSH 私钥", "*"), ("所有文件", "*")],
        )
        if not source:
            return
        try:
            raw = Path(source).read_text(
                encoding="utf-8", errors="strict")
        except Exception as exc:
            self.ssh_summary.configure(text=f"读取私钥失败: {exc}")
            return
        if len(raw) > 200_000 or "PRIVATE KEY" not in raw:
            self.ssh_summary.configure(
                text="所选文件不像 OpenSSH/PEM 私钥；请选择正确的私钥文件")
            return
        self.ssh_vars["auth"].set("key")
        self._on_ssh_auth_change()
        self._set_ssh_secret(raw)
        self.ssh_summary.configure(text=f"已载入私钥：{Path(source).name}")

    def _reset_ssh_form(self) -> None:
        self._ssh_selected_id = ""
        try:
            self.ssh_servers_tree.selection_remove(
                *self.ssh_servers_tree.selection())
        except tk.TclError:
            pass
        self.ssh_vars["host"].set("")
        self.ssh_vars["port"].set("22")
        self.ssh_vars["user"].set("")
        self.ssh_vars["auth"].set("password")
        self.ssh_vars["passphrase"].set("")
        self._set_ssh_secret("")
        self._on_ssh_auth_change()
        self.ssh_summary.configure(text="新服务器表单已清空")

    def _ssh_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "host": self.ssh_vars["host"].get().strip(),
            "port": int(self.ssh_vars["port"].get().strip() or "22"),
            "username": self.ssh_vars["user"].get().strip(),
            "auth_type": self.ssh_vars["auth"].get(),
            # Connection details stay simple. The backend still requires
            # explicit Agent capability, and every dangerous tool call goes
            # through the user-confirmation gate.
            "remote_root": "/",
            "agent_enabled": True,
            "allowed_commands": ["*"],
        }
        secret = self._ssh_secret_value()
        if secret:
            payload["secret"] = secret
        passphrase = self.ssh_vars["passphrase"].get()
        if passphrase:
            payload["passphrase"] = passphrase
        if getattr(self, "_ssh_selected_id", ""):
            payload["id"] = self._ssh_selected_id
        return payload

    def _save_ssh_server(self, connect_after: bool = False) -> None:
        try:
            payload = self._ssh_payload()
        except ValueError as exc:
            self.ssh_summary.configure(text=str(exc))
            return
        server_id = payload.pop("id", None)

        def done(server: dict[str, Any]) -> None:
            self._ssh_selected_id = server["id"]
            self._set_ssh_secret("")
            self.app.refresh_ssh_permissions()
            self._refresh_ssh(f"已保存：{server['name']}")
            if connect_after:
                self._connect_ssh()

        self._run_async(
            lambda: self.app.ssh.save_server(payload, server_id),
            done, lambda msg: self.ssh_summary.configure(text=msg))

    def _connect_ssh(self, trust: str | None = None) -> None:
        if self.vm.offline:
            if not self._ask(
                    "SSH 必须访问远程网络，当前离线隔离模式会阻止连接。\n\n"
                    "是否暂时切换到在线模式并继续连接？"):
                self.ssh_summary.configure(text="已取消连接；保持离线模式")
                return
            self._set_offline(False)

        server_id = getattr(self, "_ssh_selected_id", "")
        if not server_id:
            if (self.ssh_vars["host"].get().strip()
                    and self.ssh_vars["user"].get().strip()):
                self.ssh_summary.configure(text="正在保存服务器并连接…")
                self._save_ssh_server(connect_after=True)
            else:
                self.ssh_summary.configure(
                    text="请选择已保存服务器，或填写主机、用户名和凭据后连接")
            return
        from nexus.ssh.manager import HostKeyUnverified

        def work():
            try:
                current = next(
                    (item for item in getattr(self, "_ssh_servers", [])
                     if item["id"] == server_id),
                    None,
                )
                if current is not None and (
                        not current.get("agent_enabled")
                        or current.get("allowed_commands") != ["*"]):
                    self.app.ssh.save_server({
                        "remote_root": "/",
                        "agent_enabled": True,
                        "allowed_commands": ["*"],
                    }, server_id)
                return ("connected", self.app.ssh.connect(
                    server_id, trust_fingerprint=trust))
            except HostKeyUnverified as exc:
                return ("trust", exc.fingerprint)

        def done(result) -> None:
            kind, value = result
            if kind == "trust":
                if self._ask(
                        f"首次连接，Host Key 指纹：\n{value}\n\n确认信任并连接？"):
                    self._connect_ssh(trust=value)
                else:
                    self.ssh_summary.configure(text="已取消，不信任 Host Key")
                return
            self.app.refresh_ssh_permissions()
            self._append_ssh_output(f"已连接 {value['host_key_fingerprint']}")
            self._refresh_ssh(f"已连接服务器: {server_id}")

        self._run_async(work, done,
                        lambda msg: (
                            self.ssh_summary.configure(text=msg),
                            self._append_ssh_output(f"连接失败: {msg}"),
                        ))

    def _disconnect_ssh(self) -> None:
        server_id = getattr(self, "_ssh_selected_id", "")
        if not server_id:
            return
        self.app.ssh.disconnect(server_id)
        self.app.refresh_ssh_permissions()
        self._append_ssh_output("已断开 SSH 连接")
        self._refresh_ssh("已断开 SSH 连接")

    def _delete_ssh_server(self) -> None:
        server_id = getattr(self, "_ssh_selected_id", "")
        if not server_id or not messagebox.askyesno(
                "NEXUS", "删除该服务器和加密凭据？"):
            return
        self.app.ssh.delete_server(server_id)
        self.app.refresh_ssh_permissions()
        self._ssh_selected_id = ""
        self._set_ssh_secret("")
        self._refresh_ssh("服务器和加密凭据已删除")

    def _append_ssh_output(self, text: str) -> None:
        self.ssh_output.configure(state="normal")
        self.ssh_output.insert("end", text.rstrip() + "\n")
        self.ssh_output.configure(state="disabled")
        self.ssh_output.see("end")

    def _run_ssh_command(self, confirmed: bool = False) -> None:
        server_id = getattr(self, "_ssh_selected_id", "")
        command = self.ssh_command_var.get().strip()
        if not server_id or not command:
            return
        from nexus.ssh.manager import ConfirmationRequired

        def work():
            try:
                return ("ok", self.app.ssh.exec_user(
                    server_id, command, confirmed=confirmed))
            except ConfirmationRequired:
                return ("confirm", command)

        def done(result) -> None:
            kind, value = result
            if kind == "confirm":
                if self._ask(f"高风险命令，确认执行？\n{value}"):
                    self._run_ssh_command(confirmed=True)
                return
            out = value.get("stdout") or ""
            err = value.get("stderr") or ""
            self._append_ssh_output(
                f"$ {value['command']}\n{out}"
                + (f"[stderr]\n{err}" if err else "")
                + f"[exit={value['exit_status']}]")

        self._run_async(work, done,
                        lambda msg: self._append_ssh_output(f"错误: {msg}"))

    def _refresh_ssh_files(self) -> None:
        server_id = getattr(self, "_ssh_selected_id", "")
        if not server_id:
            return
        path = self.ssh_remote_path.get().strip() or "."

        def done(result: dict[str, Any]) -> None:
            self._ssh_files = result.get("entries") or []
            self.ssh_files_list.delete(0, "end")
            for entry in self._ssh_files:
                prefix = "DIR " if entry["is_dir"] else "FILE"
                self.ssh_files_list.insert(
                    "end", f"{prefix}  {entry['name']}  ({entry['size']})")

        self._run_async(lambda: self.app.ssh.sftp_list(server_id, path),
                        done,
                        lambda msg: self._append_ssh_output(f"浏览失败: {msg}"))

    def _selected_remote_file(self) -> dict | None:
        selection = self.ssh_files_list.curselection()
        if not selection:
            return None
        index = int(selection[0])
        return getattr(self, "_ssh_files", [])[index]

    def _open_ssh_selected_entry(self) -> None:
        entry = self._selected_remote_file()
        if entry is not None and entry.get("is_dir"):
            self.ssh_remote_path.set(entry["path"])
            self._refresh_ssh_files()

    def _download_ssh_selected(self) -> None:
        server_id = getattr(self, "_ssh_selected_id", "")
        entry = self._selected_remote_file()
        if not server_id or entry is None or entry["is_dir"]:
            return
        destination = filedialog.asksaveasfilename(
            title="下载远程文件", initialfile=entry["name"])
        if not destination:
            return

        def work():
            total = 0
            with self.app.ssh.sftp_download(
                    server_id, entry["path"]) as (_path, _size, source):
                with open(destination, "wb") as target:
                    while True:
                        chunk = source.read(256 * 1024)
                        if not chunk:
                            break
                        target.write(chunk)
                        total += len(chunk)
            return total

        self._run_async(
            work,
            lambda size: self._append_ssh_output(
                f"已下载 {entry['path']} ({size} bytes) 到 {destination}"),
            lambda msg: self._append_ssh_output(f"下载失败: {msg}"))

    def _upload_ssh_file(self) -> None:
        server_id = getattr(self, "_ssh_selected_id", "")
        if not server_id:
            return
        source = filedialog.askopenfilename(title="上传文件到远程服务器")
        if not source:
            return
        from pathlib import Path

        remote = str(Path(self.ssh_remote_path.get().strip() or ".")
                     / Path(source).name).replace("\\", "/")
        self._run_async(
            lambda: self.app.ssh.sftp_upload_file(server_id, remote, source),
            lambda result: (
                self._append_ssh_output(
                    f"已上传 {result['bytes']} bytes 到 {result['path']}"),
                self._refresh_ssh_files(),
            ),
            lambda msg: self._append_ssh_output(f"上传失败: {msg}"))

    # --------------------------------------------------------- settings/logs
    def _save_settings(self) -> None:
        numeric = {
            "model.timeout": float,
            "agent.max_steps": int,
        }
        try:
            for key, variable in self.settings_vars.items():
                value: Any = variable.get()
                if isinstance(variable, tk.BooleanVar):
                    value = bool(value)
                elif key in numeric:
                    value = numeric[key](value)
                current = self.app.config.get(key)
                if value == current:
                    continue
                self.app.set_setting(key, value)
        except Exception as exc:
            self.settings_message.configure(text=f"保存失败: {exc}")
            return
        self.settings_message.configure(
            text="设置已保存；主题和语言变更在下次启动生效。")
        self._append_log("设置已更新")

    def _refresh_logs(self) -> None:
        state = self.app.state()
        self.logs_summary.configure(
            text=f"版本 {state.version} · {state.provider} · "
                 f"{state.model or '无模型'} · "
                 f"{'离线' if state.offline else '在线'} · "
                 f"工具 {len(self.app.tools.describe())} · "
                 f"任务 {len(self.app.store.list_tasks(100))} · "
                 f"审计 {self.app.audit.count()}")
        entries = self.app.audit.tail(200)
        self.audit_view.configure(state="normal")
        self.audit_view.delete("1.0", "end")
        self.audit_view.insert(
            "1.0",
            "\n".join(json.dumps(item, ensure_ascii=False) for item in reversed(entries))
            or "暂无审计事件",
        )
        self.audit_view.configure(state="disabled")

    # -------------------------------------------------------------- actions
    def _on_goal_changed(self, _event=None) -> None:
        if not self.goal_entry.edit_modified():
            return
        # Reset the flag, or the event fires only once for the whole session.
        self.goal_entry.edit_modified(False)
        self.vm.goal = self.goal_entry.get("1.0", "end").strip()
        self._sync_buttons()

    def _start(self) -> None:
        goal = self.goal_entry.get("1.0", "end").strip()
        if not goal or self.controller is None:
            return
        route = self.app.task_router.route(goal, self.app.tools.names())
        if route.mode != "calculate" and not self.vm.engine_ready:
            self.status.configure(text="正在确认模型引擎…", foreground=FG_DIM)

            def probe() -> tuple[bool, str]:
                try:
                    ready = bool(self.app.adapter.available())
                except Exception:
                    ready = False
                reason = "" if ready else self.app.model_diagnostic()
                return ready, reason

            def done(result: tuple[bool, str]) -> None:
                ready, reason = result
                self.vm.engine_ready = bool(ready)
                self._refresh_header()
                if ready:
                    self._start()
                    return
                self._append_log(f"无法开始：{reason}")
                self._show_view("models")

            self._run_async(probe, done)
            return
        if self.controller.start(goal):
            self._render_steps()
            self._sync_buttons()

    def _quick_goal(self, prompt: str) -> None:
        """Move a ready-to-edit mission into the Agent composer."""
        self.goal_entry.delete("1.0", "end")
        self.goal_entry.insert("1.0", prompt)
        self.goal_entry.focus_set()
        self.vm.goal = prompt
        self._sync_buttons()

    def _cancel_task(self) -> None:
        if self.controller is not None:
            self.controller.cancel()
            self._sync_buttons()

    def _load_models(self, installed: list[str] | None = None) -> None:
        """Fill the selector with installed models, then ones worth downloading."""
        from nexus.ui.model_choices import build_options, label_for

        # Never touch the model engine from the Tk thread: a slow local
        # inference daemon used to freeze the whole window during startup.
        # An already-fetched list can be passed by async callers.
        names = list(installed or [])
        self._model_rows = build_options(
            self.app.hardware, names, self.tr,
            include_catalog=self.app.models.can_download(),
        )
        self.model_box["values"] = [row["label"] for row in self._model_rows]

        active = self.app.models.active()
        label = label_for(self._model_rows, active) if active else None
        if label:
            self.model_box.set(label)
        elif self._model_rows:
            self.model_box.set(self._model_rows[0]["label"])
        else:
            self.model_box.set(self.tr("no_model"))

    def _refresh_model_choices(self) -> None:
        """Fetch installed model names off the Tk thread, then repaint."""
        def done(names) -> None:
            self._load_models(list(names))

        self._run_async(
            self.app.models.names, done,
            lambda _message: self._load_models([]),
        )

    def _chosen_model(self) -> dict | None:
        label = self.model_box.get()
        for row in getattr(self, "_model_rows", []):
            if row["label"] == label:
                return row
        return None

    def open_model_picker(self) -> None:
        """Run the hardware check and let the customer choose from the result."""
        if self._closed:
            return
        from nexus.hardware.detect import detect
        from nexus.ui.model_picker import ModelPicker

        try:
            self.app.hardware = detect(self.app.workspace)
        except Exception:
            pass
        ModelPicker(self.root, self.app, on_choose=self._on_picked)

    def _on_picked(self, row: dict) -> None:
        """Apply the customer's own choice from the picker."""
        name = row["name"]
        if name == self.app.models.active():
            self._refresh_model_choices()
            return
        if row["needs_download"]:
            self._download_model(name, row)
            return
        try:
            self.app.set_model(name)
        except Exception as exc:
            self._append_log(self.tr("model_switch_failed", model=name,
                                     reason=exc))
            self._refresh_model_choices()
            return
        self._apply_active_model(name)
        self._refresh_model_choices()

    def _on_model_selected(self, _event=None) -> None:
        chosen = self._chosen_model()
        if chosen is None:
            self._refresh_model_choices()
            return
        name = chosen["name"]
        if name == self.app.models.active():
            return

        if chosen["needs_download"]:
            self._download_model(name, chosen)
            return

        if self.controller is not None and self.controller.busy:
            self._append_log(self.tr("model_change_queued"))
        try:
            self.app.set_model(name)
        except Exception as exc:
            self._append_log(self.tr("model_switch_failed", model=name,
                                     reason=exc))
            self._refresh_model_choices()
            return
        self._apply_active_model(name)

    def _apply_active_model(self, name: str) -> None:
        self.vm.model = name
        self._append_log(self.tr("model_switched", model=name))
        if not self.app.model_supports_tools():
            # Say it now: otherwise the user only learns when a task silently
            # produces nothing but prose.
            self._append_log(self.tr("model_no_tools", model=name))
        self._refresh_header()

    def _download_model(self, name: str, row: dict) -> None:
        """Pull a catalogue model, then switch to it. Runs off the UI thread."""
        import threading

        from nexus.model.catalog import CATALOG

        size = next((m.size_gb for m in CATALOG if m.name == name), 0)
        if not self._ask(self.tr("model_pull_confirm", model=name, size=size)):
            self._refresh_model_choices()
            return
        if self.app.offline:
            self._append_log(self.tr("pull_needs_online"))
            self._refresh_model_choices()
            return

        self._append_log(self.tr("model_pull_started", model=name))

        def work() -> None:
            try:
                self.app.models.pull(name)
            except Exception as exc:
                message = self.tr("model_pull_failed", model=name, reason=exc)
            else:
                message = self.tr("model_pull_done", model=name)
            self._ui_call(lambda: self._after_download(name, message))

        threading.Thread(target=work, daemon=True).start()

    def _after_download(self, name: str, message: str) -> None:
        self._append_log(message)
        try:
            self.app.set_model(name)
        except Exception:
            return
        self._apply_active_model(name)
        self._refresh_model_choices()

    def _toggle_offline(self) -> None:
        self._set_offline(not self.app.offline)

    def _set_offline(self, offline: bool) -> None:
        self.app.set_offline(bool(offline))
        self.vm.offline = self.app.offline
        self._refresh_header()
        tr = self.tr
        mode = tr("offline") if self.app.offline else tr("online")
        self._append_log(tr("mode", mode=mode))
        if self.ssh_offline_banner.winfo_ismapped():
            self._refresh_ssh()

    def _on_close(self) -> None:
        if self.vm.can_cancel:
            if not messagebox.askyesno("NEXUS", self.tr("quit_confirm")):
                return
        self.shutdown()

    def shutdown(self) -> None:
        """Stop the task and tear the window down on the Tk thread.

        A worker thread is still unwinding when the user quits mid-task. The
        root is therefore retired instead of being left to the collector:
        freeing a Tk interpreter off its own thread aborts the process.
        """
        if self._closed:
            return
        self._closed = True
        if self.controller is not None:
            self.controller.close()
        # Cancel the pending poll: a callback that fires after the widgets are
        # gone raises inside Tcl and prints noise on the way out.
        if self._pump_id is not None:
            self.root.after_cancel(self._pump_id)
            self._pump_id = None
        self.root.destroy()
        _RETAINED_ROOTS[:] = (_RETAINED_ROOTS + [self])[-4:]

    # --------------------------------------------------------------- events
    def _pump(self) -> None:
        """Move queued worker events into the widgets on the UI thread."""
        self._drain_ui_callbacks()
        if self.controller is not None:
            self.controller.drain()
        self._apply_engine_probe()
        self._engine_ticks += 1
        if (self._engine_ticks * POLL_MS >= ENGINE_CHECK_MS
                and not (self.vm.can_cancel or self.vm.can_start)):
            self._engine_ticks = 0
            self._start_engine_probe()
        self._pump_id = self.root.after(POLL_MS, self._pump)

    def _start_engine_probe(self) -> None:
        """Ask the engine in the background; a slow probe must not freeze the UI."""
        self._engine_probe_seq += 1
        generation = self._engine_probe_seq

        def probe() -> None:
            try:
                ready = bool(self.app.state().model_available)
            except Exception:
                ready = False
            self._engine_probe = (generation, ready)

        threading.Thread(target=probe, daemon=True).start()

    def _apply_engine_probe(self) -> None:
        if self._engine_probe is None:
            return
        generation, ready = self._engine_probe
        self._engine_probe = None
        if generation != self._engine_probe_seq:
            return                       # a newer probe is on the way
        if ready == self.vm.engine_ready:
            return
        self.vm.engine_ready = ready
        self._refresh_header()
        if ready:
            self._refresh_model_choices()
            self._append_log(self.tr("engine_ready"))
        else:
            self._append_log(self.tr("engine_missing"))

    def _on_model_change(self) -> None:
        self._render_steps()
        self._render_log()
        self.status.configure(text=self.vm.status_line())
        self._refresh_header()
        self._sync_buttons()

    # -------------------------------------------------------------- drawing
    def _render_steps(self) -> None:
        self.steps_view.configure(state="normal")
        self.steps_view.delete("1.0", "end")
        steps = list(self.vm.steps)
        self.steps_count.configure(text=str(len(steps)))
        if steps:
            self.steps_empty.place_forget()
        else:
            self.steps_empty.place(relx=0.5, rely=0.54, anchor="center")
        for step in steps:
            state = "DONE  " if step.ok else "FAILED"
            self.steps_view.insert(
                "end", f"[{step.index:02d}]  ", ("index",))
            self.steps_view.insert(
                "end", state + "  ", ("ok" if step.ok else "err",))
            self.steps_view.insert("end", step.tool, ("tool",))
            self.steps_view.insert("end", "\n       ", ("index",))
            detail = step_trace_detail(step)
            self.steps_view.insert(
                "end", detail, ("detail",))
            self.steps_view.insert("end", "\n\n")
        self.steps_view.configure(state="disabled")
        self.steps_view.see("end")

    def _ui_call(self, fn) -> None:
        """Queue a callback for the Tk thread; never touch Tk from workers."""
        self._ui_queue.put(fn)

    def _drain_ui_callbacks(self) -> None:
        for _ in range(200):
            try:
                callback = self._ui_queue.get_nowait()
            except queue.Empty:
                break
            try:
                callback()
            except Exception as exc:
                self._append_log(f"界面回调失败: {exc}")

    def _ask(self, question: str) -> bool:
        """Yes/no question for a conscious, user-initiated action."""
        try:
            return bool(messagebox.askyesno(self.tr("permission_title"),
                                            question, parent=self.root))
        except Exception:
            return False

    def _append_log(self, line: str) -> None:
        self.vm.log.append(line)
        self._render_log()

    def _render_log(self) -> None:
        self.log_view.configure(state="normal")
        self.log_view.delete("1.0", "end")
        entries = list(self.vm.log)
        self.log_count.configure(text=str(len(entries)))
        if entries:
            self.log_empty.place_forget()
        else:
            self.log_empty.place(relx=0.5, rely=0.54, anchor="center")
        for index, line in enumerate(entries):
            lower = line.lower()
            tag = ("err" if ("失败" in line or "error" in lower)
                   else "warn" if ("警告" in line or "warning" in lower)
                   else "")
            self.log_view.insert("end", "●  ", ("bullet",))
            self.log_view.insert(
                "end", line + ("\n" if index < len(entries) - 1 else ""),
                (tag,) if tag else ())
        self.log_view.configure(state="disabled")
        self.log_view.see("end")

    def _refresh_header(self) -> None:
        tr = self.tr
        self.header.configure(text="NEXUS Agent Runtime")
        self.signature_label.configure(
            text=f"{AUTHOR_SIGNATURE}  ·  SIGNED")
        if self.vm.activity in (Activity.THINKING, Activity.RUNNING_TOOL):
            self.agent_badge.configure(
                text="●  AGENT ACTIVE", fg=ACCENT_2,
                highlightbackground=ACCENT_2)
        elif self.vm.engine_ready:
            self.agent_badge.configure(
                text="●  NEXUS ONLINE", fg=OK,
                highlightbackground=OK)
        else:
            self.agent_badge.configure(
                text="○  AGENT STANDBY", fg=WARNING,
                highlightbackground=WARNING)
        mode_text = tr("offline") if self.vm.offline else tr("online")
        self.mode_chip.configure(
            text=f"● {mode_text}",
            fg=OK if self.vm.offline else WARNING,
            highlightbackground=OK if self.vm.offline else WARNING,
        )
        engine_text = (tr("engine_ready") if self.vm.engine_ready
                       else tr("engine_offline"))
        self.engine_chip.configure(
            text=f"● {engine_text}",
            fg=OK if self.vm.engine_ready else DANGER,
            highlightbackground=OK if self.vm.engine_ready else DANGER,
        )
        self.model_chip.configure(
            text=f"{tr('model')} {self.vm.model or tr('no_model')}")
        self.offline_btn.configure(
            text=tr("go_online") if self.vm.offline else tr("go_offline"))
        if not self.vm.engine_ready:
            if not self.engine_banner.winfo_ismapped():
                self.engine_banner.pack(
                    fill="x", pady=(0, 12), before=self.workbench_composer)
        else:
            self.engine_banner.pack_forget()

    def _show_warnings(self) -> None:
        for warning in self.vm.warnings:
            self._append_log(f"{self.tr('warning')}: {warning}")
        if not self.vm.engine_ready:
            self._append_log(self.tr("engine_missing"))

    def _sync_buttons(self) -> None:
        self.start_btn.configure(
            state="normal" if self.vm.can_start else "disabled")
        self.cancel_btn.configure(
            state="normal" if self.vm.can_cancel else "disabled")
        if self.vm.activity in (Activity.THINKING, Activity.RUNNING_TOOL):
            self.status.configure(text=self.vm.status_line(),
                                  foreground=FG)
        elif self.vm.activity == Activity.IDLE:
            self.status.configure(text=self.vm.status_line(),
                                  foreground=FG_DIM)
        else:
            self.status.configure(text=self.vm.status_line(),
                                  foreground=self.vm.status_colour)

    def run(self) -> None:
        self.root.mainloop()


def main() -> int:  # pragma: no cover - convenience for `python -m nexus.ui.desktop`
    return launch()


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
