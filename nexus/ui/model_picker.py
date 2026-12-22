"""The hardware-check dialog that lets a customer choose a model.

Flow: run detection, show what this machine is, list every model with how it
fits, how fast it would be and what it is good at, and let the customer pick.
Nothing is chosen for them: the recommendation is marked, not applied, and
models too large for the machine stay visible with a warning so a customer
planning an upgrade can see them.

The filtering logic lives in ``visible_rows`` so it can be tested without a Tk
display; the dialog is a thin shell around it.
"""

from __future__ import annotations

from typing import Any

from nexus.model.catalog import ROLE_CODER, ROLE_REASONER, VERDICT_COMFORTABLE
from nexus.ui.model_choices import build_options, summary_lines

FILTER_ALL = "all"
FILTER_FITS = "fits"
FILTER_INSTALLED = "installed"
FILTER_CODER = "coder"
FILTER_REASONER = "reasoner"

FILTERS = (FILTER_ALL, FILTER_FITS, FILTER_INSTALLED, FILTER_CODER,
           FILTER_REASONER)

_FILTER_MATCH = {
    FILTER_FITS: lambda r: r.get("verdict") == VERDICT_COMFORTABLE,
    FILTER_INSTALLED: lambda r: bool(r.get("installed")),
    FILTER_CODER: lambda r: ROLE_CODER in (r.get("roles") or []),
    FILTER_REASONER: lambda r: ROLE_REASONER in (r.get("roles") or []),
}


def visible_rows(rows: list[dict[str, Any]], flt: str) -> list[dict[str, Any]]:
    """Apply a filter to catalogue rows; an unknown filter shows everything."""
    match = _FILTER_MATCH.get(flt)
    if match is None:
        return list(rows)
    return [r for r in rows if match(r)]


def row_for(row: dict[str, Any], tr) -> tuple[str, ...]:
    """Treeview columns for one row: model, size, speed, roles, status."""
    size = f"{row['size_gb']:.1f} GB" if row.get("size_gb") else "-"
    speed = f"{row['speed_tps']:g} t/s" if row.get("speed_tps") else "-"
    roles = ",".join(row.get("roles") or []) or "-"
    if row.get("installed"):
        status = tr("picker_status_installed")
    elif not row.get("tools", True):
        status = tr("picker_status_no_tools")
    else:
        status = tr(f"fit_{row['verdict']}")
    return (row["name"], size, speed, roles, status)


def detail_text(row: dict[str, Any], tr) -> str:
    """The one-paragraph explanation shown under the list."""
    from nexus.model.catalog import CATALOG

    entry = next((m for m in CATALOG if m.name == row["name"]), None)
    if entry is None:
        return ""
    lines = [entry.strengths]
    if row.get("verdict") == "too_big":
        lines.append(tr("picker_detail_too_big", need=entry.min_ram_gb))
    elif row.get("verdict") == "tight":
        lines.append(tr("picker_detail_tight"))
    if not entry.tools:
        lines.append(tr("picker_detail_no_tools"))
    if not row.get("installed"):
        lines.append(tr("picker_detail_download", cmd=entry.pull_command))
    return "\n".join(lines)


class ModelPicker:
    """Modal dialog: hardware report on top, model table below."""

    def __init__(self, parent, app, *, on_choose) -> None:
        import tkinter as tk
        from tkinter import ttk

        from nexus.core.i18n import Translator
        from nexus.ui.desktop import (
            ACCENT, BG, BG_CARD, BG_PANEL, BORDER, FG, FG_DIM, FONT_UI,
            WARNING,
        )

        self.app = app
        self.tr = Translator(str(app.config.get("ui.language")))
        self.on_choose = on_choose
        self.hardware = app.hardware
        self._rows: list[dict[str, Any]] = []
        self._filter = FILTER_ALL

        self.top = tk.Toplevel(parent)
        self.top.title(self.tr("picker_title"))
        self.top.configure(bg=BG)
        self.top.geometry("880x560")
        self.top.transient(parent)
        self.top.grab_set()

        head = tk.Frame(self.top, bg=BG)
        head.pack(fill="x", padx=16, pady=(14, 6))
        tk.Label(head, text=self.tr("picker_heading"), bg=BG, fg=FG,
                 font=(FONT_UI, 13, "bold")).pack(anchor="w")
        self.summary = tk.Label(head, text="", bg=BG, fg=FG_DIM,
                                justify="left", anchor="w",
                                font=(FONT_UI, 9))
        self.summary.pack(fill="x", pady=(6, 0))
        self.engine_notice = tk.Label(
            head, text="", bg=BG, fg=WARNING, justify="left", anchor="w",
            font=(FONT_UI, 9, "bold"))
        self.engine_notice.pack(fill="x", pady=(4, 0))

        bar = tk.Frame(self.top, bg=BG)
        bar.pack(fill="x", padx=16, pady=(4, 6))
        tk.Label(bar, text=self.tr("picker_filter"), bg=BG,
                 fg=FG_DIM, font=(FONT_UI, 9)).pack(side="left")
        self.filter_box = ttk.Combobox(
            bar, state="readonly", width=16,
            values=[self.tr(f"picker_filter_{f}") for f in FILTERS])
        self.filter_box.current(0)
        self.filter_box.pack(side="left", padx=(6, 12))
        self.filter_box.bind("<<ComboboxSelected>>", self._on_filter)
        self.redetect = ttk.Button(bar, text=self.tr("picker_redetect"),
                                   command=self._redetect)
        self.redetect.pack(side="left")

        body = tk.Frame(
            self.top, bg=BG_CARD, highlightbackground=BORDER,
            highlightthickness=1, bd=0)
        body.pack(fill="both", expand=True, padx=16, pady=(0, 6))

        cols = ("model", "size", "speed", "roles", "status")
        self.table = ttk.Treeview(
            body, columns=cols, show="headings", selectmode="browse",
            style="Plain.Treeview")
        headings = {
            "model": "picker_col_model", "size": "picker_col_size",
            "speed": "picker_col_speed", "roles": "picker_col_roles",
            "status": "picker_col_status",
        }
        widths = {"model": 300, "size": 100, "speed": 100, "roles": 150,
                  "status": 190}
        for col in cols:
            self.table.heading(col, text=self.tr(headings[col]))
            self.table.column(col, width=widths[col], anchor="w")
        self.table.tag_configure("too_big", foreground=FG_DIM)
        self.table.tag_configure("installed", foreground=ACCENT)
        scroll = ttk.Scrollbar(body, orient="vertical",
                              command=self.table.yview)
        self.table.configure(yscrollcommand=scroll.set)
        self.table.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.table.bind("<<TreeviewSelect>>", self._on_select)
        self.table.bind("<Double-1>", lambda e: self._choose())

        self.detail = tk.Label(self.top, text="", bg=BG, fg=FG_DIM,
                               justify="left", anchor="w", wraplength=820,
                               font=(FONT_UI, 9))
        self.detail.pack(fill="x", padx=16, pady=(0, 6))

        actions = tk.Frame(self.top, bg=BG)
        actions.pack(fill="x", padx=16, pady=(0, 14))
        self.choose_btn = ttk.Button(actions, text=self.tr("picker_choose"),
                                    style="Accent.TButton",
                                    command=self._choose, state="disabled")
        self.choose_btn.pack(side="right")
        ttk.Button(actions, text=self.tr("picker_cancel"),
                   command=self.top.destroy).pack(side="right", padx=(0, 8))

        self._fill()

    # ------------------------------------------------------------- content
    def _fill(self) -> None:
        engine_error = ""
        try:
            installed = self.app.models.names()
        except Exception as exc:
            installed = []
            engine_error = str(exc)
        self._rows = build_options(
            self.hardware, installed, self.tr,
            include_catalog=self.app.models.can_download(),
        )
        self.summary.configure(
            text="\n".join(summary_lines(self.hardware, self._rows, self.tr)))
        if engine_error:
            self.engine_notice.configure(
                text=("本地 Ollama 未就绪，下面仍可查看模型说明；下载前请先"
                      "安装并启动 Ollama。"))
        elif not installed:
            self.engine_notice.configure(
                text=("Ollama 已运行，但尚未安装模型。请联网下载一个支持工具"
                      "调用的模型。"))
        else:
            self.engine_notice.configure(text="")
        self._render()

    def _render(self) -> None:
        self.table.delete(*self.table.get_children())
        for row in visible_rows(self._rows, self._filter):
            tags = (("installed",) if row.get("installed") else
                    ("too_big",) if row.get("verdict") == "too_big" else ())
            self.table.insert("", "end", iid=row["name"],
                              values=row_for(row, self.tr), tags=tags)
        children = self.table.get_children()
        if children:
            self.table.selection_set(children[0])
            self.table.focus(children[0])

    def _on_filter(self, _event=None) -> None:
        self._filter = FILTERS[self.filter_box.current()]
        self._render()

    def _on_select(self, _event=None) -> None:
        row = self._selected()
        if row is None:
            self.choose_btn.configure(state="disabled")
            self.detail.configure(text="")
            return
        self.detail.configure(text=detail_text(row, self.tr))
        self.choose_btn.configure(state="normal")

    def _selected(self) -> dict[str, Any] | None:
        sel = self.table.selection()
        if not sel:
            return None
        name = sel[0]
        return next((r for r in self._rows if r["name"] == name), None)

    def _choose(self) -> None:
        row = self._selected()
        if row is None:
            return
        self.top.destroy()
        self.on_choose(row)

    def _redetect(self) -> None:
        from nexus.hardware.detect import detect

        try:
            self.hardware = detect(self.app.workspace)
        except Exception:
            pass
        self._fill()
