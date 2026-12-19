"""The environment check a customer runs before anything else.

One page that answers three questions on a machine we know nothing about:

* What is missing before NEXUS can run? (Python, tkinter, Ollama, disk)
* How much machine is here? (CPU, RAM, GPU, including Apple/AMD)
* Which of the catalogue models can this machine actually run?

It is written as a self-contained HTML file: no server, no network, no external
CSS. The customer can double-click it, read it, and know exactly what to
download. Missing prerequisites carry a link, and models too large for the
machine are shown greyed with the memory they would need, because hiding them
tells the customer nothing about why.
"""

from __future__ import annotations

import html
import platform
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nexus.hardware.detect import HardwareReport, detect, model_budget_mb
from nexus.model.catalog import (CATALOG, CATALOG_VERIFIED_ON,
                                 VERDICT_COMFORTABLE, assess,
                                 comfortable_ceiling_mb)

OLLAMA_DOWNLOAD = {
    "Windows": "https://ollama.com/download/windows",
    "Darwin": "https://ollama.com/download/mac",
}
PYTHON_DOWNLOAD = "https://www.python.org/downloads/"

# What each prerequisite is for, in the customer's terms. A check that only
# says "missing" leaves them to search; a check that says what breaks without
# it lets them decide whether they care.
PREREQUISITES = {
    "python": ("Python 3.10+", "运行 NEXUS 本身", PYTHON_DOWNLOAD),
    "tkinter": ("图形界面组件 tkinter", "没有它只能用命令行，窗口打不开",
                PYTHON_DOWNLOAD),
    "engine": ("Ollama 模型引擎", "本地模型都跑在它上面，没有它无法推理",
               "https://ollama.com/download"),
    "disk": ("磁盘空间", "模型要下载到本地，至少留 2 GB", None),
}


@dataclass
class Item:
    key: str
    status: str          # ok | missing | warn
    title: str
    detail: str
    fix: str = ""
    url: str = ""
    fatal: bool = True

    @property
    def ok(self) -> bool:
        return self.status == "ok"


@dataclass
class EnvReport:
    hardware: HardwareReport
    items: list[Item] = field(default_factory=list)
    models: list[dict[str, Any]] = field(default_factory=list)
    budget_mb: int = 0
    generated_on: str = ""

    @property
    def blocking(self) -> list[Item]:
        return [i for i in self.items if not i.ok and i.fatal]

    @property
    def ready(self) -> bool:
        return not self.blocking

    @property
    def fits(self) -> list[dict[str, Any]]:
        return [m for m in self.models if m["verdict"] == VERDICT_COMFORTABLE]


def _check_python() -> Item:
    v = sys.version_info
    major, minor, micro = v[0], v[1], v[2]
    ok = (major, minor) >= (3, 10)
    name, why, url = PREREQUISITES["python"]
    return Item(
        "python", "ok" if ok else "missing", name,
        f"当前 {major}.{minor}.{micro}" + ("" if ok else "，需要 3.10 或更新"),
        "" if ok else "到官网下载安装，安装时勾选 Add Python to PATH", url,
    )


def _check_tkinter() -> Item:
    name, why, url = PREREQUISITES["tkinter"]
    try:
        import tkinter  # noqa: F401
    except ImportError:
        return Item("tkinter", "missing", name, why,
                    "重新运行 Python 安装包，勾选 tcl/tk and IDLE",
                    url, fatal=False)
    return Item("tkinter", "ok", name, "已可用")


def _check_engine(host: str) -> tuple[Item, list[str]]:
    name, why, url = PREREQUISITES["engine"]
    try:
        from nexus.model.ollama import OllamaAdapter

        adapter = OllamaAdapter(host=host)
        if not adapter.available():
            raise ConnectionError("not reachable")
        models = adapter.list_models()
    except Exception as exc:
        return (Item("engine", "missing", name, f"{why}（{exc}）",
                     "到官网下载安装，装完它会自动在后台运行", url,
                     fatal=False), [])
    # ModelInfo is a dataclass, not a dict: str() on it yields the whole
    # repr, so the "installed" flag never matched and every downloaded model
    # still showed a download link.
    names = []
    for entry in models or []:
        name = getattr(entry, "name", None)
        if name is None and isinstance(entry, dict):
            name = entry.get("name") or entry.get("model")
        if name:
            names.append(str(name))
    detail = f"已运行，已安装 {len(names)} 个模型" if names else \
        "已运行，但还没下载任何模型"
    return (Item("engine", "ok", name, detail,
                 "" if names else "打开终端执行：ollama pull qwen2.5:0.5b",
                 url, fatal=False), [n for n in names if n])


def _check_disk(workspace: Path | None) -> Item:
    name, why, _ = PREREQUISITES["disk"]
    target = workspace or Path.home()
    try:
        free_mb = shutil.disk_usage(target).free // (1024 * 1024)
    except OSError as exc:
        return Item("disk", "warn", name, str(exc), "", "", fatal=False)
    if free_mb >= 2048:
        return Item("disk", "ok", name, f"剩余 {free_mb} MB")
    return Item("disk", "warn", name, f"只剩 {free_mb} MB，可能放不下模型",
                "清理出至少 2 GB 空间", "", fatal=False)


def _check_platform() -> Item:
    system = platform.system()
    detail = f"{system} {platform.release()} / {platform.machine()}"
    if system in ("Linux", "Windows", "Darwin"):
        return Item("platform", "ok", "操作系统", detail)
    return Item("platform", "warn", "操作系统", detail + "（未测试的平台）",
                "", "", fatal=False)


def build(workspace: Path | None = None,
          host: str = "http://127.0.0.1:11434") -> EnvReport:
    """Run every check and assess the whole catalogue for this machine."""
    hardware = detect(workspace)
    engine_item, installed = _check_engine(host)
    items = [
        _check_platform(),
        _check_python(),
        _check_tkinter(),
        engine_item,
        _check_disk(workspace),
    ]
    return EnvReport(
        hardware=hardware,
        items=items,
        models=assess(hardware, installed=installed),
        budget_mb=comfortable_ceiling_mb(hardware),
        generated_on=platform.platform(),
    )


def _model_store_root() -> tuple[str, str, str]:
    """(platform label, default model directory, how to move it).

    Owners ask where a multi-gigabyte download will land before they start it,
    and whether it can go on another drive. Both answers are fixed by Ollama,
    not by NEXUS, so they are stated as facts rather than guessed.
    """
    system = platform.system()
    if system == "Windows":
        default = "%USERPROFILE%\\.ollama\\models"
        move = ("控制面板 → 系统 → 高级系统设置 → 环境变量，新建用户变量 "
                "OLLAMA_MODELS 指向新目录（如 D:\\ollama-models），"
                "然后重启 Ollama（退出托盘图标再打开）。")
        return ("Windows", default, move)
    if system == "Darwin":
        default = "~/.ollama/models"
        move = ("不推荐改：macOS 上 Ollama 以登录用户身份运行，"
                "设置 OLLAMA_MODELS 需要在启动它的环境里生效，"
                "普通安装方式下改了容易失效。空间不够时优先清理其他文件。")
        return ("macOS", default, move)
    default = "/usr/share/ollama/.ollama/models"
    move = ("sudo systemctl edit ollama，在 [Service] 下加 "
            "Environment=\"OLLAMA_MODELS=/data/ollama-models\"，"
            "然后 sudo systemctl restart ollama。")
    return ("Linux", default, move)


def _installed_models_line(report: "EnvReport") -> str:
    """Where the models that are already installed actually live, if knowable."""
    total = sum(1 for m in report.models if m["installed"])
    if not total:
        return "本机还没有安装任何模型。"
    return f"本机已安装 {total} 个模型，占用空间在上述目录里。"


_STATUS_STYLE = {
    "ok": ("#0f7b3f", "#e8f6ee", "正常"),
    "warn": ("#8a5b00", "#fdf3e0", "注意"),
    "missing": ("#a32020", "#fdeaea", "缺失"),
}
_VERDICT_STYLE = {
    "comfortable": ("#0f7b3f", "#e8f6ee", "可以流畅运行"),
    "tight": ("#8a5b00", "#fdf3e0", "能跑，但会慢"),
    "too_big": ("#7a7a85", "#f2f2f4", "内存不够"),
}


def _e(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _memory_line(hw: Any) -> str:
    """Never print "available 0 MB": a machine where it cannot be measured
    would look broken while the rest of the page still calls models
    comfortable. Say the figure is unavailable instead."""
    if not hw.ram_total_mb:
        return "无法读取"
    if not hw.ram_available_mb:
        return f"共 {hw.ram_total_mb} MB（可用内存无法读取，按总量估算）"
    return f"共 {hw.ram_total_mb} MB，可用 {hw.ram_available_mb} MB"


def render_html(report: EnvReport) -> str:
    """A single self-contained page. No external assets: an offline machine
    must be able to open it with no network and no fonts to fetch."""
    hw = report.hardware
    rows = []
    for item in report.items:
        fg, bg, label = _STATUS_STYLE[item.status]
        action = ""
        if item.url:
            action = f'<a href="{_e(item.url)}" target="_blank">下载</a>'
        rows.append(
            f'<tr><td><span class="pill" style="color:{fg};background:{bg}">'
            f'{label}</span></td>'
            f'<td><b>{_e(item.title)}</b><div class="dim">{_e(item.detail)}'
            f'</div>'
            + (f'<div class="hint">怎么办：{_e(item.fix)}</div>'
               if item.fix and not item.ok else "")
            + f'</td><td class="act">{action}</td></tr>'
        )

    if report.ready:
        banner = ('<div class="banner good">环境齐全，可以开始使用。</div>')
    else:
        names = "、".join(i.title for i in report.blocking)
        banner = (f'<div class="banner bad">还缺：{_e(names)}。'
                  f'按下面表格里的链接下载即可。</div>')

    model_rows = []
    for m in report.models:
        fg, bg, label = _VERDICT_STYLE[m["verdict"]]
        tools = "" if m["tools"] else '<span class="tag">不能执行任务</span>'
        inst = ('<span class="tag inst">已安装</span>'
                if m["installed"] else "")
        size = f'{m["size_gb"]:.1f} GB'
        speed = f'{m["speed_tps"]:g} t/s'
        link = ("" if m["installed"] else
                f'<a href="{_e(m["download_url"])}" target="_blank">查看</a>')
        model_rows.append(
            f'<tr><td><code>{_e(m["name"])}</code> {inst}</td>'
            f'<td>{size}</td><td>{speed}</td>'
            f'<td>{_e(",".join(m["roles"]))}</td>'
            f'<td><span class="pill" style="color:{fg};background:{bg}">'
            f'{label}</span>{tools}</td>'
            f'<td class="dim">{_e(m["strengths"])}</td>'
            f'<td class="act">{link}</td></tr>'
        )

    pull_block = (
        '<div class="card"><h2>怎么下载</h2>'
        '<p class="dim" style="margin-top:0">模型不在包里。装好 Ollama 后，'
        '在终端或命令提示符里运行对应的命令即可。右边的「查看」是模型介绍页，'
        '<b>不是下载按钮</b>。</p>'
        + "".join(
            f'<div class="cmd"><code>{_e(m["pull_command"])}</code></div>'
            for m in report.models[:3] if not m["installed"]
        )
        + f'<p class="dim">以上三个是最可能适合这台机器的。完整命令见下表，'
        f'也可以用 <code>nexus models</code> 查看。'
        f'模型数据核实于 {_e(CATALOG_VERIFIED_ON)}。</p></div>'
    )

    os_label, model_dir, move_hint = _model_store_root()
    store_block = (
        '<div class="card"><h2>模型下载到哪个文件夹</h2>'
        f'<p class="dim" style="margin-top:0">你用的是 <b>{_e(os_label)}</b>。'
        'Ollama 会自己选目录，不需要你先选：</p>'
        f'<div class="cmd"><code>{_e(model_dir)}</code></div>'
        f'<p class="dim">{_e(_installed_models_line(report))}</p>'
        '<p class="dim" style="margin-top:10px"><b>想换到别的盘（比如 C 盘不够）：</b>'
        f'{_e(move_hint)}</p>'
        '<p class="dim">只想确认位置，不必做任何事——'
        '下载完成后在上面这个目录里就能看到。</p></div>'
    )

    if report.fits:
        low_spec = ""
    else:
        low_spec = (
            '<div class="banner bad" style="font-weight:400;margin-bottom:14px">'
            '这台机器的可用内存偏低，没有能「流畅运行」的模型。'
            '最低配置约需 4 GB 内存（可用 2 GB 以上）。'
            '可以试着装最小的 <code>qwen2.5:0.5b</code>，'
            '它会在可用内存不足时变得很慢，但能跑起来。'
            '加内存是最省钱的升级。</div>'
        )

    gpu = hw.gpu_name or "无独立显卡（仅用 CPU）"
    if hw.gpu_unified:
        gpu += "（统一内存，与系统内存共用）"

    return f"""<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8">
<title>NEXUS 环境检测报告</title>
<style>
 body{{font-family:"Microsoft YaHei","PingFang SC",system-ui,sans-serif;
   margin:0;padding:28px;background:#f4f4f6;color:#1b1b1f;line-height:1.6}}
 .wrap{{max-width:1040px;margin:0 auto}}
 h1{{font-size:22px;margin:0 0 4px}}
 .sub{{color:#5c5c66;font-size:13px;margin-bottom:20px}}
 .card{{background:#fff;border-radius:10px;padding:18px 20px;margin-bottom:18px;
   box-shadow:0 1px 3px rgba(0,0,0,.08)}}
 h2{{font-size:16px;margin:0 0 12px;padding-bottom:8px;
   border-bottom:1px solid #ececf0}}
 table{{width:100%;border-collapse:collapse;font-size:14px}}
 th{{text-align:left;color:#5c5c66;font-weight:600;font-size:13px;
   padding:6px 8px;border-bottom:1px solid #ececf0}}
 td{{padding:9px 8px;border-bottom:1px solid #f2f2f4;vertical-align:top}}
 tr:last-child td{{border-bottom:none}}
 .pill{{display:inline-block;padding:2px 9px;border-radius:10px;
   font-size:12px;font-weight:600;white-space:nowrap}}
 .tag{{display:inline-block;margin-left:6px;padding:1px 7px;border-radius:8px;
   font-size:11px;background:#f2f2f4;color:#5c5c66}}
 .tag.inst{{background:#e8f0fe;color:#1a4b9c}}
 .dim{{color:#5c5c66;font-size:13px}}
 .hint{{color:#8a5b00;font-size:13px;margin-top:2px}}
 .act{{white-space:nowrap}}
 a{{color:#1f6feb;text-decoration:none}}
 a:hover{{text-decoration:underline}}
 .banner{{padding:12px 16px;border-radius:8px;font-weight:600;margin-bottom:18px}}
 .banner.good{{background:#e8f6ee;color:#0f7b3f}}
 .banner.bad{{background:#fdeaea;color:#a32020}}
 .specs{{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));
   gap:10px}}
 .spec{{background:#f8f8fa;border-radius:8px;padding:10px 12px}}
 .spec b{{display:block;font-size:12px;color:#5c5c66;font-weight:600}}
 .spec span{{font-size:14px}}
 code{{background:#f2f2f4;padding:1px 5px;border-radius:4px;font-size:13px}}
 .foot{{color:#8a8a95;font-size:12px;text-align:center;margin-top:8px}}
</style></head><body><div class="wrap">
<h1>NEXUS 环境检测报告</h1>
<div class="sub">检测时间：{_e(report.generated_on)} ｜ 本报告在本机生成，未联网上传</div>
{banner}
<div class="card"><h2>这台机器</h2><div class="specs">
 <div class="spec"><b>CPU</b><span>{_e(hw.cpu_name or "-")} / {hw.cpu_count} 核</span></div>
 <div class="spec"><b>内存</b><span>{_memory_line(hw)}</span></div>
 <div class="spec"><b>显卡</b><span>{_e(gpu)}</span></div>
 <div class="spec"><b>磁盘剩余</b><span>{hw.disk_free_mb} MB</span></div>
 <div class="spec"><b>可流畅运行的最大模型</b><span>约 {report.budget_mb} MB</span></div>
 <div class="spec"><b>流畅可跑模型</b><span>{len(report.fits)} / {len(report.models)}</span></div>
</div></div>
<div class="card"><h2>必需品检查</h2>
<table><tr><th style="width:80px">状态</th><th>项目</th><th></th></tr>
{''.join(rows)}
</table></div>
{pull_block}
{store_block}
<div class="card"><h2>这台机器能装的模型（共 {len(report.models)} 个）</h2>
{low_spec}
<table><tr><th>模型</th><th>下载大小</th><th>预计速度</th><th>擅长</th>
<th>本机情况</th><th>说明</th><th></th></tr>
{''.join(model_rows)}
</table>
<div class="dim" style="margin-top:10px">模型由你自己选择下载。下载命令：
<code>ollama pull 模型名</code>。也可在 NEXUS 窗口里选择，程序会提示下载。</div>
</div>
<div class="foot">NEXUS Standalone ｜ 全部检查在本机完成</div>
</div></body></html>
"""


def write(workspace: Path | None = None,
          host: str = "http://127.0.0.1:11434",
          out: Path | None = None) -> Path:
    """Build the report and write it next to the workspace."""
    report = build(workspace, host)
    target = out or (Path.cwd() / "NEXUS-环境报告.html")
    target.write_text(render_html(report), encoding="utf-8")
    return target
