"""What the model dropdown offers: installed first, then what could be installed.

The list is built here rather than in the window so it can be tested without a
display, and so the CLI and the window agree on the wording. Every row states
three things a customer needs before choosing: can this machine run it, how
fast will it be, and what is it good at. Nothing is hidden: models that will
not fit are still listed (greyed by the mark) so the choice is the user's,
not the program's.
"""

from __future__ import annotations

from typing import Any, Callable

from nexus.hardware.detect import HardwareReport
from nexus.model.catalog import VERDICT_COMFORTABLE, assess

FIT_MARK = {
    VERDICT_COMFORTABLE: "",
    "tight": " (!)",
    "too_big": " (x)",
}

ROLE_LABEL = {
    "chat": "chat",
    "coder": "code",
    "reasoner": "reason",
    "vision": "vision",
}


def _speed_note(row: dict[str, Any]) -> str:
    speed = row.get("speed_tps") or 0
    if not speed:
        return ""
    return f"{speed:g}t/s"


def build_options(hardware: HardwareReport,
                  installed: list[str],
                  tr: Callable[..., str], *,
                  include_catalog: bool = True) -> list[dict[str, Any]]:
    """Rows for the dropdown, each with a label and whether it needs a download.

    Installed models come first, in the order the engine reports them, because
    that is the short list a user actually picks from. Everything else in the
    catalogue follows, marked with how well it would fit and how fast it would
    generate. Models too large for this machine stay in the list, marked, so a
    user who plans to upgrade their RAM can still see them; the mark is a
    warning, not a block.

    A model that cannot emit tool calls is marked separately: NEXUS drives the
    machine through tools, so picking one makes it a chat box.
    """
    have = list(dict.fromkeys(installed))
    # An installed model is still described: "qwen2.5:1.5b" alone tells a
    # customer nothing about how big it is or what it is good at.
    catalog = {r["name"]: r for r in assess(hardware, installed=have)}
    rows = []
    for name in have:
        known_row = catalog.get(name) or {}
        row_label = name
        speed = known_row.get("speed_tps")
        if speed:
            row_label = f"{name}  {speed:g}t/s"
        rows.append({
            "name": name,
            "label": row_label,
            "installed": True,
            "verdict": known_row.get("verdict"),
            "needs_download": False,
            "size_gb": known_row.get("size_gb"),
            "speed_tps": speed,
            "roles": known_row.get("roles", []),
            "tools": known_row.get("tools", True),
        })

    known = set(have)
    candidates = assess(hardware, installed=have) if include_catalog else []
    for row in candidates:
        if row["name"] in known:
            continue
        parts = [row["name"]]
        parts.append(FIT_MARK.get(row["verdict"], ""))
        parts.append(f"{row['size_gb']:.1f}GB")
        speed = _speed_note(row)
        if speed:
            parts.append(speed)
        if not row["tools"]:
            parts.append(f"<{tr('model_no_tool_calls')}>")
        else:
            parts.append(tr("model_needs_download"))
        roles = ",".join(ROLE_LABEL.get(r, r) for r in row["roles"])
        if roles:
            parts.append(f"[{roles}]")
        rows.append({
            "name": row["name"],
            "label": " ".join(p for p in parts if p),
            "installed": False,
            "verdict": row["verdict"],
            "needs_download": True,
            "size_gb": row["size_gb"],
            "speed_tps": row["speed_tps"],
            "roles": row["roles"],
            "tools": row["tools"],
        })
    return rows


def label_for(rows: list[dict[str, Any]], name: str) -> str | None:
    for row in rows:
        if row["name"] == name:
            return row["label"]
    return None


def summary_lines(hardware: HardwareReport, rows: list[dict[str, Any]],
                  tr: Callable[..., str]) -> list[str]:
    """One plain-language paragraph: what this machine is and what it can take.

    The window shows this above the list so a customer who does not know what
    "7B" means still gets an answer to "what should I pick?".
    """
    total = max(1, len(rows))
    fits = sum(1 for r in rows if r.get("verdict") == VERDICT_COMFORTABLE)
    tight = sum(1 for r in rows if r.get("verdict") == "tight")
    lines = [
        tr("hw_line_cpu", cores=hardware.cpu_count,
           name=hardware.cpu_name or hardware.machine or "-"),
        tr("hw_line_mem", free=hardware.ram_available_mb,
           total=hardware.ram_total_mb, disk=hardware.disk_free_mb),
        tr("hw_line_gpu",
           gpu=hardware.gpu_name
           or ("Apple/统一内存" if hardware.gpu_unified else tr("hw_no_gpu"))),
        tr("hw_line_catalog", fits=fits, total=total, tight=tight),
    ]
    return lines
