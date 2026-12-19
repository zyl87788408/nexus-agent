"""The desktop window.

Deliberately thin: it owns widgets and event plumbing, while every decision
lives in :mod:`nexus.ui.viewmodel`. The agent runs on a worker thread and posts
updates back through a queue, because a tkinter callback that blocks for the
90 seconds a 0.5B model needs would freeze the whole window.
"""

from __future__ import annotations

import json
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

THEMES = {
    "dark": {
        "bg": "#0d1117", "sidebar": "#111821", "panel": "#161d27",
        "card": "#1b2430", "fg": "#e6edf3", "dim": "#8b9aab",
        "input": "#0a1016", "accent": "#58a6ff", "accent_bg": "#1d4f85",
        "border": "#2b394b", "ok": "#3fb950", "danger": "#f85149",
        "warning": "#d29922",
    },
    "light": {
        "bg": "#f3f6fa", "sidebar": "#ffffff", "panel": "#ffffff",
        "card": "#f7f9fc", "fg": "#17212e", "dim": "#64748b",
        "input": "#ffffff", "accent": "#0969da", "accent_bg": "#dbeafe",
        "border": "#d6dee9", "ok": "#1a7f37", "danger": "#cf222e",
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
ACCENT_BG = THEMES["dark"]["accent_bg"]
BORDER = THEMES["dark"]["border"]
OK = THEMES["dark"]["ok"]
DANGER = THEMES["dark"]["danger"]
WARNING = THEMES["dark"]["warning"]
INPUT_BG = THEMES["dark"]["input"]


def apply_theme(name: str) -> dict[str, str]:
    """Select a palette; an unknown name falls back to dark rather than failing."""
    global BG, BG_SIDEBAR, BG_PANEL, BG_CARD, FG, FG_DIM
    global ACCENT, ACCENT_BG, BORDER, OK, DANGER, WARNING, INPUT_BG
    palette = THEMES.get(name, THEMES["dark"])
    BG, BG_SIDEBAR, BG_PANEL = palette["bg"], palette["sidebar"], palette["panel"]
    BG_CARD = palette["card"]
    FG, FG_DIM = palette["fg"], palette["dim"]
    ACCENT, ACCENT_BG = palette["accent"], palette["accent_bg"]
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
        self.root.title("NEXUS Agent Runtime")
        self.root.geometry("1280x800")
        self.root.minsize(980, 660)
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
        style.configure("Header.TLabel", background=BG, foreground=FG,
                        font=("Segoe UI", 12, "bold"))
        style.configure("Title.TLabel", background=BG, foreground=FG,
                        font=("Segoe UI", 18, "bold"))
        style.configure("Card.TLabel", background=BG_CARD, foreground=FG)
        style.configure("CardDim.TLabel", background=BG_CARD, foreground=FG_DIM)
        style.configure("TButton", padding=(11, 6), background=BG_CARD,
                        foreground=FG, bordercolor=BORDER, focusthickness=0)
        style.map("TButton",
                  background=[("active", ACCENT_BG), ("disabled", BG_PANEL)],
                  foreground=[("active", FG), ("disabled", FG_DIM)])
        style.configure("Accent.TButton", padding=(15, 7), background=ACCENT,
                        foreground="#07111c", font=("Segoe UI", 10, "bold"))
        style.map("Accent.TButton", background=[("active", "#78bbff")])
        style.configure("Treeview", background=BG_CARD, fieldbackground=BG_CARD,
                        foreground=FG, bordercolor=BORDER, rowheight=29)
        style.map("Treeview",
                  background=[("selected", ACCENT_BG)],
                  foreground=[("selected", FG)])
        style.configure("Treeview.Heading", background=BG_PANEL,
                        foreground=FG_DIM, relief="flat")
        style.configure("TCombobox", fieldbackground=INPUT_BG,
                        background=BG_CARD, foreground=FG)
        style.map("TCombobox",
                  fieldbackground=[("readonly", INPUT_BG)],
                  selectbackground=[("readonly", INPUT_BG)],
                  selectforeground=[("readonly", FG)],
                  foreground=[("readonly", FG)])
        style.configure("TEntry", fieldbackground=INPUT_BG,
                        foreground=FG, insertcolor=FG)

        tr = self.tr
        self.root.grid_rowconfigure(0, weight=1)
        self.root.grid_columnconfigure(1, weight=1)

        sidebar = tk.Frame(self.root, bg=BG_SIDEBAR, width=196)
        sidebar.grid(row=0, column=0, sticky="nsew")
        sidebar.grid_propagate(False)
        tk.Label(sidebar, text="N", bg=ACCENT, fg="#07111c",
                 font=("Segoe UI", 16, "bold"), width=2, height=1).pack(
            anchor="w", padx=18, pady=(20, 10))
        tk.Label(sidebar, text="NEXUS", bg=BG_SIDEBAR, fg=FG,
                 font=("Segoe UI", 15, "bold")).pack(anchor="w", padx=18)
        tk.Label(sidebar, text="AGENT RUNTIME", bg=BG_SIDEBAR, fg=FG_DIM,
                 font=("Segoe UI", 8, "bold")).pack(anchor="w", padx=18, pady=(0, 18))

        self.nav_buttons: dict[str, tk.Button] = {}
        nav_items = [
            ("workbench", "工作台"), ("team", "协作"), ("tasks", "任务"), ("models", "模型"),
            ("tools", "工具"), ("files", "文件"), ("ssh", "SSH"),
            ("settings", "设置"), ("logs", "日志"),
        ]
        for key, label in nav_items:
            button = tk.Button(
                sidebar, text=label, anchor="w", padx=18, pady=9,
                bg=BG_SIDEBAR, fg=FG_DIM, activebackground=ACCENT_BG,
                activeforeground=FG, relief="flat", bd=0,
                font=("Segoe UI", 10), cursor="hand2",
                command=lambda name=key: self._show_view(name),
            )
            button.pack(fill="x", padx=8, pady=1)
            self.nav_buttons[key] = button
        tk.Label(sidebar, text=f"NEXUS {__version__}",
                 bg=BG_SIDEBAR, fg=FG_DIM,
                 font=("Segoe UI", 9)).pack(side="bottom", anchor="w", padx=18, pady=16)

        main_area = tk.Frame(self.root, bg=BG)
        main_area.grid(row=0, column=1, sticky="nsew")
        main_area.grid_rowconfigure(2, weight=1)
        main_area.grid_columnconfigure(0, weight=1)

        top = ttk.Frame(main_area)
        top.grid(row=0, column=0, sticky="ew", padx=22, pady=(16, 4))
        self.header = ttk.Label(top, text="", style="Header.TLabel")
        self.header.pack(anchor="w")
        self.status = ttk.Label(top, text=tr("ready"), style="Dim.TLabel")
        self.status.pack(anchor="w", pady=(2, 0))

        self.content = ttk.Frame(main_area)
        self.content.grid(row=2, column=0, sticky="nsew", padx=22, pady=(8, 10))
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

        bottom = ttk.Frame(main_area)
        bottom.grid(row=3, column=0, sticky="ew", padx=22, pady=(0, 14))
        self.offline_btn = ttk.Button(
            bottom,
            text=tr("go_online") if self.vm.offline else tr("go_offline"),
            command=self._toggle_offline)
        self.offline_btn.pack(side="left")
        self.workspace_label = ttk.Label(
            bottom, text=tr("workspace", path=self.app.workspace),
            style="Dim.TLabel")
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
        self._load_models()

        self._show_view("workbench")
        self._sync_buttons()

    def _build_workbench(self) -> ttk.Frame:
        tr = self.tr
        view = ttk.Frame(self.content)
        ttk.Label(view, text="Agent 工作台", style="Title.TLabel").pack(anchor="w")
        ttk.Label(view, text="普通聊天不调用工具；计算、文件和 SSH 任务按需路由。",
                  style="Dim.TLabel").pack(anchor="w", pady=(0, 10))

        composer = ttk.Frame(view, style="Card.TFrame")
        composer.pack(fill="x", pady=(0, 12))
        self.goal_entry = tk.Text(
            composer, height=4, wrap="word", bg=INPUT_BG, fg=FG,
            insertbackground=FG, relief="flat", padx=12, pady=10,
            font=("Segoe UI", 10), highlightthickness=1,
            highlightbackground=BORDER, highlightcolor=ACCENT)
        self.goal_entry.pack(fill="x", padx=12, pady=(12, 8))
        self.goal_entry.bind("<Control-Return>", lambda _e: self._start())
        self.goal_entry.bind("<<Modified>>", self._on_goal_changed)

        buttons = ttk.Frame(composer, style="Card.TFrame")
        buttons.pack(fill="x", padx=12, pady=(0, 12))
        ttk.Label(buttons, text="Ctrl + Enter 运行", style="CardDim.TLabel").pack(side="left")
        self.cancel_btn = ttk.Button(
            buttons, text=tr("stop"), command=self._cancel_task, state="disabled")
        self.cancel_btn.pack(side="right")
        self.start_btn = ttk.Button(
            buttons, text=tr("run"), style="Accent.TButton", command=self._start)
        self.start_btn.pack(side="right", padx=(0, 8))

        panes = ttk.Panedwindow(view, orient="horizontal")
        panes.pack(fill="both", expand=True)
        left = ttk.Frame(panes, style="Card.TFrame")
        ttk.Label(left, text=tr("steps"), style="CardDim.TLabel").pack(
            anchor="w", padx=12, pady=(10, 3))
        self.steps_view = scrolledtext.ScrolledText(
            left, wrap="word", bg=BG_CARD, fg=FG, relief="flat",
            insertbackground=FG, font=("Consolas", 10), padx=10, pady=8,
            state="disabled")
        self.steps_view.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        panes.add(left, weight=3)

        right = ttk.Frame(panes, style="Card.TFrame")
        ttk.Label(right, text=tr("activity"), style="CardDim.TLabel").pack(
            anchor="w", padx=12, pady=(10, 3))
        self.log_view = scrolledtext.ScrolledText(
            right, wrap="word", bg=BG_CARD, fg=FG_DIM, relief="flat",
            font=("Consolas", 9), padx=10, pady=8, state="disabled")
        self.log_view.pack(fill="both", expand=True, padx=8, pady=(0, 8))
        panes.add(right, weight=2)
        return view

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
        frame = ttk.Frame(parent, style="Card.TFrame")
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=height)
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
        self.models_summary.pack(anchor="w", pady=(0, 10))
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
        self.model_pull_var = tk.StringVar()
        ttk.Entry(pull_row, textvariable=self.model_pull_var).pack(side="left", fill="x", expand=True)
        ttk.Button(pull_row, text="下载模型", command=self._pull_model_from_view).pack(side="left", padx=(8, 0))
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
        ttk.Label(view, text="SSH 远程管理", style="Title.TLabel").pack(anchor="w")
        self.ssh_summary = ttk.Label(view, text="", style="Dim.TLabel")
        self.ssh_summary.pack(anchor="w", pady=(0, 8))

        form = ttk.Frame(view, style="Card.TFrame")
        form.pack(fill="x", pady=(0, 8))
        self.ssh_vars = {
            "host": tk.StringVar(), "port": tk.StringVar(value="22"),
            "user": tk.StringVar(), "auth": tk.StringVar(value="password"),
            "secret": tk.StringVar(), "root": tk.StringVar(value="/"),
            "allowed": tk.StringVar(),
        }
        self.ssh_agent_var = tk.BooleanVar(value=False)
        fields = [
            ("主机", "host", 22), ("端口", "port", 7), ("用户", "user", 16),
            ("认证", "auth", 10), ("密码/私钥", "secret", 24),
            ("远程根目录", "root", 18), ("允许命令前缀", "allowed", 20),
        ]
        for row_index, (label, key, width) in enumerate(fields[:4]):
            ttk.Label(form, text=label, style="CardDim.TLabel").grid(
                row=row_index, column=0, sticky="w", padx=(10, 6), pady=5)
            if key == "auth":
                control = ttk.Combobox(
                    form, textvariable=self.ssh_vars[key],
                    values=("password", "key"), state="readonly", width=width)
            else:
                control = ttk.Entry(form, textvariable=self.ssh_vars[key], width=width)
            control.grid(row=row_index, column=1, sticky="ew", pady=5)
        for row_index, (label, key, width) in enumerate(fields[4:], start=4):
            ttk.Label(form, text=label, style="CardDim.TLabel").grid(
                row=row_index, column=0, sticky="w", padx=(10, 6), pady=5)
            ttk.Entry(form, textvariable=self.ssh_vars[key], width=width).grid(
                row=row_index, column=1, sticky="ew", pady=5)
        ttk.Checkbutton(form, text="允许 Agent 执行受限命令",
                        variable=self.ssh_agent_var).grid(
            row=7, column=1, sticky="w", pady=5)
        ssh_actions = ttk.Frame(form, style="Card.TFrame")
        ssh_actions.grid(row=8, column=0, columnspan=2, sticky="w", padx=10, pady=(4, 10))
        ttk.Button(ssh_actions, text="保存服务器", style="Accent.TButton",
                   command=self._save_ssh_server).pack(side="left")
        ttk.Button(ssh_actions, text="连接", command=self._connect_ssh).pack(side="left", padx=6)
        ttk.Button(ssh_actions, text="断开", command=self._disconnect_ssh).pack(side="left")
        ttk.Button(ssh_actions, text="删除", command=self._delete_ssh_server).pack(side="left", padx=6)

        self.ssh_servers_tree = self._tree(
            view, ("name", "address", "agent", "state"),
            {"name": "服务器", "address": "地址", "agent": "Agent", "state": "连接"},
            height=5)
        self.ssh_servers_tree._frame.pack(fill="x", pady=(0, 8))  # type: ignore[attr-defined]
        self.ssh_servers_tree.bind("<<TreeviewSelect>>", self._on_ssh_select)

        terminal = ttk.Frame(view, style="Card.TFrame")
        terminal.pack(fill="x", pady=(0, 8))
        self.ssh_command_var = tk.StringVar()
        ttk.Entry(terminal, textvariable=self.ssh_command_var).pack(
            side="left", fill="x", expand=True, padx=10, pady=10)
        ttk.Button(terminal, text="执行", command=self._run_ssh_command).pack(
            side="right", padx=10, pady=10)
        self.ssh_output = scrolledtext.ScrolledText(
            view, height=9, bg="#070b0f", fg="#b8e7c3", relief="flat",
            font=("Consolas", 9), padx=10, pady=8, state="disabled")
        self.ssh_output.pack(fill="both", expand=True, pady=(0, 8))

        remote_bar = ttk.Frame(view)
        remote_bar.pack(fill="x")
        self.ssh_remote_path = tk.StringVar(value=".")
        ttk.Entry(remote_bar, textvariable=self.ssh_remote_path, width=26).pack(side="left")
        ttk.Button(remote_bar, text="远程浏览", command=self._refresh_ssh_files).pack(side="left", padx=6)
        ttk.Button(remote_bar, text="下载选中", command=self._download_ssh_selected).pack(side="left")
        ttk.Button(remote_bar, text="上传文件", command=self._upload_ssh_file).pack(side="left", padx=6)
        self.ssh_files_list = tk.Listbox(
            view, height=5, bg=BG_CARD, fg=FG, selectbackground=ACCENT_BG,
            relief="flat", highlightthickness=1, highlightbackground=BORDER)
        self.ssh_files_list.pack(fill="x", pady=(6, 0))
        self.ssh_files_list.bind(
            "<Double-Button-1>", lambda _e: self._open_ssh_selected_entry())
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
            box = ttk.Frame(settings_grid, style="Card.TFrame")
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
        self.models_summary.configure(
            text=f"后端：{getattr(self.app.adapter, 'name', '')} · "
                 f"当前模型：{self.app.models.active() or '未选择'} · "
                 f"{'离线' if self.app.offline else '在线'}")
        self.models_tree.delete(*self.models_tree.get_children())

        def done(items) -> None:
            for info in items:
                self.models_tree.insert(
                    "", "end", iid=info.name,
                    values=(
                        info.name,
                        "当前" if info.name == self.app.models.active() else "已安装",
                        f"{info.parameter_size} {info.quantization} "
                        f"ctx={info.context_length}".strip(),
                    ))

        def failed(message: str) -> None:
            self.models_tree.insert(
                "", "end", values=("无法读取模型", message, ""))

        self._run_async(self.app.models.installed, done, failed)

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
    def _refresh_ssh(self) -> None:
        def done(status: dict[str, Any]) -> None:
            available = bool(status.get("available"))
            servers = status.get("servers") or []
            self._ssh_servers = servers
            self.ssh_summary.configure(
                text=("SSH 后端就绪" if available
                      else status.get("reason") or "SSH 后端不可用")
                + f" · {len(servers)} 台服务器")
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
        self.ssh_vars["secret"].set("")
        self.ssh_vars["root"].set(server["remote_root"])
        self.ssh_vars["allowed"].set(",".join(server["allowed_commands"]))
        self.ssh_agent_var.set(bool(server["agent_enabled"]))

    def _ssh_payload(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "host": self.ssh_vars["host"].get().strip(),
            "port": int(self.ssh_vars["port"].get().strip() or "22"),
            "username": self.ssh_vars["user"].get().strip(),
            "auth_type": self.ssh_vars["auth"].get(),
            "remote_root": self.ssh_vars["root"].get().strip() or "/",
            "agent_enabled": bool(self.ssh_agent_var.get()),
            "allowed_commands": [
                item.strip() for item in
                self.ssh_vars["allowed"].get().split(",") if item.strip()
            ],
        }
        secret = self.ssh_vars["secret"].get()
        if secret:
            payload["secret"] = secret
        if getattr(self, "_ssh_selected_id", ""):
            payload["id"] = self._ssh_selected_id
        return payload

    def _save_ssh_server(self) -> None:
        try:
            payload = self._ssh_payload()
        except ValueError as exc:
            self.ssh_summary.configure(text=str(exc))
            return
        server_id = payload.pop("id", None)

        def done(server: dict[str, Any]) -> None:
            self._ssh_selected_id = server["id"]
            self.ssh_vars["secret"].set("")
            self.app.refresh_ssh_permissions()
            self.ssh_summary.configure(text=f"已保存：{server['name']}")
            self._refresh_ssh()

        self._run_async(
            lambda: self.app.ssh.save_server(payload, server_id),
            done, lambda msg: self.ssh_summary.configure(text=msg))

    def _connect_ssh(self, trust: str | None = None) -> None:
        server_id = getattr(self, "_ssh_selected_id", "")
        if not server_id:
            self.ssh_summary.configure(text="请先选择服务器")
            return
        from nexus.ssh.manager import HostKeyUnverified

        def work():
            try:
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
            self.ssh_summary.configure(text=f"已连接服务器: {server_id}")
            self._append_ssh_output(f"已连接 {value['host_key_fingerprint']}")
            self._refresh_ssh()

        self._run_async(work, done,
                        lambda msg: self.ssh_summary.configure(text=msg))

    def _disconnect_ssh(self) -> None:
        server_id = getattr(self, "_ssh_selected_id", "")
        if not server_id:
            return
        self.app.ssh.disconnect(server_id)
        self._append_ssh_output("已断开 SSH 连接")
        self._refresh_ssh()

    def _delete_ssh_server(self) -> None:
        server_id = getattr(self, "_ssh_selected_id", "")
        if not server_id or not messagebox.askyesno(
                "NEXUS", "删除该服务器和加密凭据？"):
            return
        self.app.ssh.delete_server(server_id)
        self.app.refresh_ssh_permissions()
        self._ssh_selected_id = ""
        self.ssh_vars["secret"].set("")
        self._refresh_ssh()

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
        if self.controller.start(goal):
            self._render_steps()
            self._sync_buttons()

    def _cancel_task(self) -> None:
        if self.controller is not None:
            self.controller.cancel()
            self._sync_buttons()

    def _load_models(self) -> None:
        """Fill the selector with installed models, then ones worth downloading."""
        from nexus.ui.model_choices import build_options, label_for

        try:
            names = self.app.models.names()
        except Exception:
            names = []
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
            self._load_models()
            return
        if row["needs_download"]:
            self._download_model(name, row)
            return
        try:
            self.app.set_model(name)
        except Exception as exc:
            self._append_log(self.tr("model_switch_failed", model=name,
                                     reason=exc))
            self._load_models()
            return
        self._apply_active_model(name)
        self._load_models()

    def _on_model_selected(self, _event=None) -> None:
        chosen = self._chosen_model()
        if chosen is None:
            self._load_models()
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
            self._load_models()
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
            self._load_models()
            return
        if self.app.offline:
            self._append_log(self.tr("pull_needs_online"))
            self._load_models()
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
        self._load_models()
        try:
            self.app.set_model(name)
        except Exception:
            return
        self._apply_active_model(name)

    def _toggle_offline(self) -> None:
        self.app.set_offline(not self.app.offline)
        self.vm.offline = self.app.offline
        self._refresh_header()
        tr = self.tr
        mode = tr("offline") if self.app.offline else tr("online")
        self._append_log(tr("mode", mode=mode))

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
            self._load_models()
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
        text = "\n".join(self.vm.step_lines())
        self.steps_view.configure(state="normal")
        self.steps_view.delete("1.0", "end")
        self.steps_view.insert("1.0", text)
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
        self.log_view.insert("1.0", "\n".join(self.vm.log))
        self.log_view.configure(state="disabled")
        self.log_view.see("end")

    def _refresh_header(self) -> None:
        self.header.configure(text=self.vm.header())
        tr = self.tr
        self.offline_btn.configure(
            text=tr("go_online") if self.vm.offline else tr("go_offline"))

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
