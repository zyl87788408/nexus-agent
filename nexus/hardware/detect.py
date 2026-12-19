"""Detect the machine's capacity and pick safe defaults.

Everything here is read-only and standard library only, because it runs before
the app knows whether it can afford to do anything else. A detected value of
"unknown" is reported as such rather than guessed: policy built on an invented
number would be worse than policy built on none.
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# Models need roughly their file size plus room for the KV cache and the
# runtime. 1.35x with a floor is a deliberately conservative rule of thumb.
MODEL_OVERHEAD = 1.35
MIN_CONTEXT_TOKENS = 2048


@dataclass
class HardwareReport:
    platform: str = ""
    machine: str = ""
    cpu_count: int = 0
    cpu_name: str = ""
    ram_total_mb: int = 0
    ram_available_mb: int = 0
    disk_free_mb: int = 0
    gpu_name: str = ""
    gpu_memory_mb: int = 0
    # Apple Silicon and some SoCs share one pool of memory between the CPU and
    # the GPU. Counting it as extra VRAM would double the machine's real RAM.
    gpu_unified: bool = False
    notes: list[str] = field(default_factory=list)

    @property
    def has_gpu(self) -> bool:
        return bool(self.gpu_name) and self.gpu_memory_mb > 0

    @property
    def headroom_mb(self) -> int:
        """Memory a model may occupy: free RAM, plus VRAM when it is separate."""
        usable = self.ram_available_mb or self.ram_total_mb
        if self.has_gpu and not self.gpu_unified:
            usable += self.gpu_memory_mb
        return usable

    @property
    def tier(self) -> str:
        """Coarse capability class used to choose defaults."""
        if self.ram_total_mb >= 16000 and self.has_gpu:
            return "high"
        if self.ram_total_mb >= 8000:
            return "medium"
        return "low"

    def to_dict(self) -> dict[str, Any]:
        return {
            "platform": self.platform, "machine": self.machine,
            "cpu_count": self.cpu_count, "cpu_name": self.cpu_name,
            "ram_total_mb": self.ram_total_mb,
            "ram_available_mb": self.ram_available_mb,
            "disk_free_mb": self.disk_free_mb,
            "gpu_name": self.gpu_name, "gpu_memory_mb": self.gpu_memory_mb,
            "gpu_unified": self.gpu_unified,
            "tier": self.tier, "has_gpu": self.has_gpu, "notes": self.notes,
        }


def _ram_mb() -> tuple[int, int]:
    """(total, available) in MB; (0, 0) when it cannot be determined."""
    try:
        import ctypes

        class Status(ctypes.Structure):
            _fields_ = [
                ("dwLength", ctypes.c_ulong),
                ("dwMemoryLoad", ctypes.c_ulong),
                ("ullTotalPhys", ctypes.c_ulonglong),
                ("ullAvailPhys", ctypes.c_ulonglong),
                ("ullTotalPageFile", ctypes.c_ulonglong),
                ("ullAvailPageFile", ctypes.c_ulonglong),
                ("ullTotalVirtual", ctypes.c_ulonglong),
                ("ullAvailVirtual", ctypes.c_ulonglong),
                ("ullAvailExtendedVirtual", ctypes.c_ulonglong),
            ]

        status = Status()
        status.dwLength = ctypes.sizeof(Status)
        if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
            return (status.ullTotalPhys // (1024 * 1024),
                    status.ullAvailPhys // (1024 * 1024))
    except (AttributeError, OSError, ValueError):
        pass

    # Check the platform before the /proc file. macOS has no /proc, but the
    # ordering still matters: anything that happens to expose /proc would take
    # this branch and never reach the Darwin probe below.
    if platform.system() == "Darwin":
        try:
            total = int(subprocess.check_output(
                ["sysctl", "-n", "hw.memsize"], text=True,
                encoding="utf-8", errors="replace").strip()) // (1024 * 1024)
        except (subprocess.SubprocessError, ValueError, OSError):
            return (0, 0)
        return (total, _macos_available_mb())

    meminfo = Path("/proc/meminfo")
    if meminfo.is_file():
        total = avail = 0
        try:
            for line in meminfo.read_text().splitlines():
                key, _, rest = line.partition(":")
                value = int(rest.strip().split()[0])  # kB
                if key == "MemTotal":
                    total = value // 1024
                elif key == "MemAvailable":
                    avail = value // 1024
        except (ValueError, IndexError):
            return (0, 0)
        return (total, avail)
    return (0, 0)


def _macos_available_mb() -> int:
    """Free + inactive + purgeable pages, in MB.

    macOS has no MemAvailable. `vm_stat` reports page counts, and the pages
    that are available to a new process are free, inactive and purgeable -
    active/wired/compressor pages are in use and would overstate the figure.
    Returning 0 (the old behaviour) made the report print "available 0 MB"
    while still calling a 7 GB model comfortable.
    """
    try:
        out = subprocess.check_output(["vm_stat"], text=True,
                                      encoding="utf-8", errors="replace",
                                      stderr=subprocess.DEVNULL, timeout=5)
    except (subprocess.SubprocessError, OSError):
        return 0
    page_size = 4096
    counts: dict[str, int] = {}
    for line in out.splitlines():
        # The page size lives in the header line, which has no countable
        # value and is skipped below. Read it first, or every figure is
        # scaled by the wrong page size (Apple Silicon uses 16 KB, four
        # times the 4 KB default, so memory would be understated 4x).
        if "page size of" in line:
            try:
                page_size = int(line.split("page size of")[1].split()[0])
            except (IndexError, ValueError):
                pass
        key, sep, rest = line.partition(":")
        if not sep:
            continue
        digits = rest.strip().split()
        if not digits:
            continue
        try:
            value = int(digits[0].rstrip("."))
        except ValueError:
            continue
        counts[key.strip()] = value
    wanted = ("Pages free", "Pages inactive", "Pages purgeable")
    pages = sum(counts.get(k, 0) for k in wanted)
    return pages * page_size // (1024 * 1024)


def _cpu_name() -> str:
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.is_file():
        try:
            for line in cpuinfo.read_text().splitlines():
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
        except OSError:
            pass
    return platform.processor() or platform.machine()


def _gpu() -> tuple[str, int, bool]:
    """Best-effort GPU detection: (name, MB, unified_memory).

    Covers the three families a customer machine is likely to have. Each probe
    is independent and failure-tolerant: a missing vendor tool is the normal
    case, not an error.
    """
    name, memory = _gpu_nvidia()
    if name:
        return (name, memory, False)
    name, memory = _gpu_apple()
    if name:
        return (name, memory, True)
    name, memory = _gpu_amd()
    if name:
        return (name, memory, False)
    return ("", 0, False)


def _gpu_nvidia() -> tuple[str, int]:
    if not shutil.which("nvidia-smi"):
        return ("", 0)
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=name,memory.total",
             "--format=csv,noheader,nounits"],
            text=True, encoding="utf-8", errors="replace",
            timeout=5, stderr=subprocess.DEVNULL,
        ).strip().splitlines()
        if out:
            name, _, mem = out[0].partition(",")
            return (name.strip(), int(mem.strip()))
    except (subprocess.SubprocessError, ValueError, OSError):
        pass
    return ("", 0)


def _gpu_apple() -> tuple[str, int]:
    """Apple Silicon shares RAM with the GPU, so report the chip and the RAM."""
    if platform.system() != "Darwin":
        return ("", 0)
    try:
        chip = subprocess.check_output(
            ["sysctl", "-n", "machdep.cpu.brand_string"],
            text=True, encoding="utf-8", errors="replace",
            timeout=5, stderr=subprocess.DEVNULL).strip()
    except (subprocess.SubprocessError, OSError):
        chip = ""
    if "Apple" not in chip:
        return ("", 0)
    try:
        total = int(subprocess.check_output(
            ["sysctl", "-n", "hw.memsize"],
            text=True, encoding="utf-8", errors="replace",
            timeout=5, stderr=subprocess.DEVNULL).strip())
        return (chip, total // (1024 * 1024))
    except (subprocess.SubprocessError, ValueError, OSError):
        return (chip, 0)


def _gpu_amd() -> tuple[str, int]:
    """AMD on Linux: rocm-smi when present, otherwise the sysfs VRAM file."""
    if shutil.which("rocm-smi"):
        try:
            out = subprocess.check_output(
                ["rocm-smi", "--showproductname", "--showmeminfo", "vram",
                 "--csv"], text=True, encoding="utf-8", errors="replace",
            timeout=5, stderr=subprocess.DEVNULL)
            lines = [ln for ln in out.strip().splitlines() if ln.strip()]
            if len(lines) >= 2:
                name = lines[0].split(",")[-1].strip() or "AMD GPU"
                for cell in lines[1].split(","):
                    if cell.strip().isdigit():
                        return (name, int(cell.strip()) // (1024 * 1024 * 1024))
                return (name, 0)
        except (subprocess.SubprocessError, ValueError, OSError):
            pass
    vram = Path("/sys/class/drm/card0/device/mem_info_vram_total")
    if vram.is_file():
        try:
            return ("AMD GPU", int(vram.read_text().strip()) // (1024 * 1024))
        except (OSError, ValueError):
            pass
    return ("", 0)


def detect(workspace: Path | str | None = None) -> HardwareReport:
    total, available = _ram_mb()
    report = HardwareReport(
        platform=f"{platform.system()} {platform.release()}",
        machine=platform.machine(),
        cpu_count=os.cpu_count() or 1,
        cpu_name=_cpu_name(),
        ram_total_mb=total,
        ram_available_mb=available,
    )
    try:
        target = Path(workspace) if workspace else Path.cwd()
        report.disk_free_mb = shutil.disk_usage(target).free // (1024 * 1024)
    except OSError:
        report.notes.append("free disk space could not be determined")

    report.gpu_name, report.gpu_memory_mb, report.gpu_unified = _gpu()
    if not total:
        report.notes.append("total RAM could not be determined")
    if not report.has_gpu:
        report.notes.append("no GPU detected; inference will use the CPU")
    elif report.gpu_unified:
        report.notes.append("GPU shares system memory with the CPU")
    return report


def model_budget_mb(report: HardwareReport, *, reserve_mb: int = 1024) -> int:
    """How large a model file this machine can realistically hold.

    Uses available (not total) RAM so the estimate reflects what is free right
    now, and keeps a reserve so the rest of the system stays responsive.
    """
    usable = (report.ram_available_mb or report.ram_total_mb) - reserve_mb
    if usable <= 0:
        return 0
    if report.has_gpu and not report.gpu_unified:
        usable += int(report.gpu_memory_mb * 0.8)
    return int(usable / MODEL_OVERHEAD)


def recommended_settings(report: HardwareReport, *,
                         reserve_mb: int = 1024) -> dict[str, Any]:
    """Conservative defaults derived from the hardware tier."""
    budget = model_budget_mb(report, reserve_mb=reserve_mb)
    settings: dict[str, Any] = {
        "hardware.tier": report.tier,
        "model.budget_mb": budget,
        "agent.max_steps": 24,
        "model.context_limit": 8192,
        "model.timeout": 180,
    }
    if report.tier == "low":
        # Small windows and short budgets keep a 4 GB machine usable; a long
        # transcript on a weak CPU turns one task into an afternoon.
        settings.update({
            "agent.max_steps": 12,
            "model.context_limit": 4096,
            "model.timeout": 300,
        })
    elif report.tier == "high":
        settings.update({"agent.max_steps": 40, "model.context_limit": 16384})
    return settings


_WARNINGS = {
    "en": {
        "ram": ("Only {ram} MB of RAM: use a model smaller than {budget} MB or "
                "expect swapping."),
        "disk": "Only {disk} MB free disk: model downloads may fail.",
        "cpu": ("{cpu} CPU cores: a model turn can take minutes. This is "
                "expected, not a hang - NEXUS raises the request deadline "
                "automatically the first time a turn overruns it."),
    },
    "zh": {
        "ram": "内存只有 {ram} MB：请使用小于 {budget} MB 的模型，否则会频繁换页。",
        "disk": "磁盘剩余仅 {disk} MB：模型下载可能失败。",
        "cpu": ("只有 {cpu} 个 CPU 核心：单次推理可能要几分钟，这是正常现象，"
                "不是卡死——第一次超过时限时 NEXUS 会自动放宽等待时间。"),
    },
}


def warnings_for(report: HardwareReport, *,
                 reserve_mb: int = 1024,
                 language: str = "en") -> list[str]:
    """Human-readable cautions shown in the UI before a task starts."""
    from nexus.core.i18n import normalise

    text = _WARNINGS.get(normalise(language), _WARNINGS["en"])
    messages = []
    if report.ram_total_mb and report.ram_total_mb < 4096:
        messages.append(text["ram"].format(
            ram=report.ram_total_mb,
            budget=model_budget_mb(report, reserve_mb=reserve_mb),
        ))
    if report.disk_free_mb and report.disk_free_mb < 2048:
        messages.append(text["disk"].format(disk=report.disk_free_mb))
    if report.cpu_count <= 2:
        messages.append(text["cpu"].format(cpu=report.cpu_count))
    return messages
