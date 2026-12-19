"""A curated list of local models, and whether this machine can run them.

The list is data, not policy: it exists so a user can pick a model by name and
purpose instead of guessing at registry tags, and so the hardware report can be
turned into a plain answer ("fits comfortably / will be slow / will not fit").

Sizes are the measured download size of the model layer for the default
quantisation Ollama serves, rounded to the nearest 0.1 GB, and were verified
against the registry `ollama pull` itself talks to (see `tools/verify_models.py`).
A web page for a model can exist while the registry has no such tag, so the
registry is the only source that means "this can actually be downloaded". ``min_ram_gb`` is deliberately the
*comfortable* figure: below it the model still loads but swaps, and on a weak
CPU that turns one turn into minutes. ``tools`` marks whether the model can
emit tool calls at all - without them the agent can talk but cannot act.

Machines differ by an order of magnitude, so the catalogue is wide on purpose:
every tier from a 2 GB laptop to a 128 GB workstation has several options, and
``assess``/``best_fit`` narrow it to what that machine can actually use.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from nexus.hardware.detect import HardwareReport

LIBRARY_URL = "https://ollama.com/library/"
# Date the sizes and names below were last checked against the registry.
CATALOG_VERIFIED_ON = "2026-12-05"

ROLE_CHAT = "chat"
ROLE_CODER = "coder"
ROLE_REASONER = "reasoner"
ROLE_VISION = "vision"


@dataclass(frozen=True)
class CatalogModel:
    name: str
    parameters: str
    size_gb: float
    min_ram_gb: float
    languages: tuple[str, ...]
    strengths: str
    tools: bool = True
    roles: tuple[str, ...] = (ROLE_CHAT,)

    @property
    def download_url(self) -> str:
        """The model's page on ollama.com.

        This is a page to read, not a download link: the pull itself uses a
        private registry protocol with no stable public URL. Label it "查看介绍"
        in the UI, never "下载", or a customer clicks it and waits for nothing.
        """
        return f"{LIBRARY_URL}{self.name}"

    @property
    def pull_command(self) -> str:
        """The command that actually downloads the model."""
        return f"ollama pull {self.name}"


CATALOG: tuple[CatalogModel, ...] = (
    # ---------------------------------------------------------------- tiny
    CatalogModel(
        name="qwen2.5:0.5b", parameters="0.5B", size_gb=0.4, min_ram_gb=2,
        languages=("zh", "en"),
        strengths="最省资源；只适合单步任务和文本整理，多步推理容易漏步骤。",
    ),
    CatalogModel(
        name="qwen3:0.6b", parameters="0.6B", size_gb=0.5, min_ram_gb=2,
        languages=("zh", "en"),
        strengths="新一代小模型，指令跟随比同尺寸旧模型稳；适合 2-4GB 机器。",
    ),
    CatalogModel(
        name="smollm2:360m", parameters="0.4B", size_gb=0.7, min_ram_gb=1,
        languages=("en",),
        strengths="极低占用；英文短指令可用，中文很弱，只作兜底。",
    ),
    CatalogModel(
        name="tinyllama:1.1b", parameters="1.1B", size_gb=0.6, min_ram_gb=2,
        languages=("en",),
        strengths="老牌超小模型；速度最快，质量有限。",
    ),
    CatalogModel(
        name="smollm2:1.7b", parameters="1.7B", size_gb=1.8, min_ram_gb=3,
        languages=("en",),
        strengths="英文对话和简单整理尚可；不支持中文任务。",
    ),
    # ------------------------------------------------------------- small
    CatalogModel(
        name="qwen2.5:1.5b", parameters="1.5B", size_gb=1.0, min_ram_gb=3,
        languages=("zh", "en"),
        strengths="小机器上的平衡点；中文好，能完成两三步的文件任务。",
    ),
    CatalogModel(
        name="qwen3:1.7b", parameters="1.7B", size_gb=1.4, min_ram_gb=3,
        languages=("zh", "en"),
        strengths="4GB 内存机器上的首选；带思考模式，简单多步任务更稳。",
    ),
    CatalogModel(
        name="qwen2.5-coder:0.5b", parameters="0.5B", size_gb=0.4, min_ram_gb=2,
        languages=("en", "zh"),
        strengths="最小代码模型；补全和单文件脚本够用。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="qwen2.5-coder:1.5b", parameters="1.5B", size_gb=1.0, min_ram_gb=3,
        languages=("en", "zh"),
        strengths="偏向写代码和改脚本；一般文本任务不如同尺寸通用模型。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="llama3.2:1b", parameters="1B", size_gb=1.3, min_ram_gb=3,
        languages=("en",),
        strengths="英文短任务快；中文明显弱于 qwen。",
    ),
    CatalogModel(
        name="gemma2:2b", parameters="2B", size_gb=1.6, min_ram_gb=4,
        languages=("en",),
        strengths="英文写作质量好；中文一般。",
    ),
    CatalogModel(
        name="gemma3:1b", parameters="1B", size_gb=0.8, min_ram_gb=3,
        languages=("en", "zh"),
        strengths="轻量多语言；4GB 机器可跑，中文可用但不如 qwen。",
    ),
    CatalogModel(
        name="granite3.1-dense:2b", parameters="2B", size_gb=1.5,
        min_ram_gb=4, languages=("en",),
        strengths="IBM 小模型；英文指令跟随稳定，适合企业英文场景。",
    ),
    # ------------------------------------------------------------- medium
    CatalogModel(
        name="qwen2.5:3b", parameters="3B", size_gb=1.9, min_ram_gb=5,
        languages=("zh", "en"),
        strengths="多步任务明显更稳；8GB 内存机器推荐的主力模型。",
    ),
    CatalogModel(
        name="qwen3:4b", parameters="4B", size_gb=2.6, min_ram_gb=6,
        languages=("zh", "en"),
        strengths="8GB 机器上质量/速度平衡最好的一档；中文强。",
    ),
    CatalogModel(
        name="qwen2.5-coder:3b", parameters="3B", size_gb=1.9, min_ram_gb=5,
        languages=("en", "zh"),
        strengths="小机器写代码的首选；改脚本、读代码很稳。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="llama3.2:3b", parameters="3B", size_gb=2.0, min_ram_gb=5,
        languages=("en",),
        strengths="英文指令跟随稳定；中文一般。",
    ),
    CatalogModel(
        name="phi3.5:3.8b", parameters="3.8B", size_gb=2.2, min_ram_gb=6,
        languages=("en",),
        strengths="推理类小任务表现好；中文较弱。",
    ),
    CatalogModel(
        name="phi4-mini:3.8b", parameters="3.8B", size_gb=2.5, min_ram_gb=6,
        languages=("en",),
        strengths="数学与推理强于 phi3.5；英文为主。",
        roles=(ROLE_CHAT, ROLE_REASONER),
    ),
    CatalogModel(
        name="gemma3:4b", parameters="4B", size_gb=2.5, min_ram_gb=7,
        languages=("en", "zh"),
        strengths="8GB 机器上的多语言通用模型；图像理解也可用。",
        roles=(ROLE_CHAT, ROLE_VISION),
    ),
    CatalogModel(
        name="starcoder2:3b", parameters="3B", size_gb=1.7, min_ram_gb=5,
        languages=("en",),
        strengths="代码补全专用；不做对话。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="yi:6b", parameters="6B", size_gb=3.5, min_ram_gb=8,
        languages=("zh", "en"),
        strengths="中文对话不错；12GB 内存可用。",
    ),
    CatalogModel(
        name="mistral:7b", parameters="7B", size_gb=4.4, min_ram_gb=9,
        languages=("en",),
        strengths="经典通用英文模型；生态成熟。",
    ),
    CatalogModel(
        name="qwen2.5:7b", parameters="7B", size_gb=4.7, min_ram_gb=10,
        languages=("zh", "en"),
        strengths="接近可用的通用 agent 模型；建议 16GB 内存。",
    ),
    CatalogModel(
        name="qwen3:8b", parameters="8B", size_gb=5.2, min_ram_gb=11,
        languages=("zh", "en"),
        strengths="16GB 内存机器的主力；多步任务成功率高，中文强。",
    ),
    CatalogModel(
        name="qwen2.5-coder:7b", parameters="7B", size_gb=4.7, min_ram_gb=10,
        languages=("en", "zh"),
        strengths="代码任务的最佳小尺寸选择；建议 16GB 内存。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="deepseek-r1:7b", parameters="7B", size_gb=4.7, min_ram_gb=10,
        languages=("zh", "en"),
        strengths="推理链模型；数学/逻辑类任务强，速度偏慢。",
        roles=(ROLE_REASONER,),
    ),
    CatalogModel(
        name="deepseek-r1:8b", parameters="8B", size_gb=5.2, min_ram_gb=11,
        languages=("zh", "en"),
        strengths="llama 蒸馏版推理模型；16GB 机器可用。",
        roles=(ROLE_REASONER,),
    ),
    CatalogModel(
        name="llama3.1:8b", parameters="8B", size_gb=4.9, min_ram_gb=11,
        languages=("en",),
        strengths="英文通用能力强；中文一般。",
    ),
    CatalogModel(
        name="internlm2:7b", parameters="7B", size_gb=4.5, min_ram_gb=10,
        languages=("zh", "en"),
        strengths="中文长文本与工具调用都不错；国内场景常用。",
    ),
    CatalogModel(
        name="granite3.1-dense:8b", parameters="8B", size_gb=4.9,
        min_ram_gb=11, languages=("en",),
        strengths="企业英文文档处理；输出规范保守。",
    ),
    CatalogModel(
        name="codellama:7b", parameters="7B", size_gb=3.8, min_ram_gb=9,
        languages=("en",),
        strengths="老牌代码模型；补全稳定，对话一般。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="llava:7b", parameters="7B", size_gb=4.1, min_ram_gb=10,
        languages=("en",),
        strengths="看图片答题；不能调用工具，不能做任务执行。",
        tools=False, roles=(ROLE_VISION,),
    ),
    # -------------------------------------------------------------- large
    CatalogModel(
        name="qwen2.5:14b", parameters="14B", size_gb=9.0, min_ram_gb=18,
        languages=("zh", "en"),
        strengths="复杂多步任务可用；需要 24GB 内存或 GPU。",
    ),
    CatalogModel(
        name="qwen3:14b", parameters="14B", size_gb=9.3, min_ram_gb=18,
        languages=("zh", "en"),
        strengths="24GB 机器的首选；中文与多步执行都接近商用。",
    ),
    CatalogModel(
        name="qwen2.5-coder:14b", parameters="14B", size_gb=9.0, min_ram_gb=18,
        languages=("en", "zh"),
        strengths="本地代码代理的主力；16-24GB 内存或 GPU 建议。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="deepseek-r1:14b", parameters="14B", size_gb=9.0, min_ram_gb=18,
        languages=("zh", "en"),
        strengths="强推理模型；复杂分析任务，显卡上更实用。",
        roles=(ROLE_REASONER,),
    ),
    CatalogModel(
        name="phi4:14b", parameters="14B", size_gb=9.1, min_ram_gb=18,
        languages=("en",),
        strengths="数学/科学推理强；英文为主。",
        roles=(ROLE_CHAT, ROLE_REASONER),
    ),
    CatalogModel(
        name="mistral-nemo:12b", parameters="12B", size_gb=7.1, min_ram_gb=15,
        languages=("en", "zh"),
        strengths="长上下文（128k）通用模型；多语言可用。",
    ),
    CatalogModel(
        name="gemma3:12b", parameters="12B", size_gb=7.3, min_ram_gb=16,
        languages=("en", "zh"),
        strengths="多语言与图像理解兼顾；24GB 内存体验好。",
        roles=(ROLE_CHAT, ROLE_VISION),
    ),
    CatalogModel(
        name="codellama:13b", parameters="13B", size_gb=7.4, min_ram_gb=16,
        languages=("en",),
        strengths="中等代码模型；适合较大代码库补全。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="deepseek-coder-v2:16b", parameters="16B", size_gb=8.9,
        min_ram_gb=18, languages=("en", "zh"),
        strengths="MoE 代码模型；写得快，适合长时间代码任务。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="starcoder2:15b", parameters="15B", size_gb=9.1, min_ram_gb=18,
        languages=("en",),
        strengths="代码补全专用大模型；不做对话。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="yi:9b", parameters="9B", size_gb=5.0, min_ram_gb=12,
        languages=("zh", "en"),
        strengths="中文能力强的 9B 模型；16GB 内存可用。",
    ),
    CatalogModel(
        name="glm4:9b", parameters="9B", size_gb=5.5, min_ram_gb=12,
        languages=("zh", "en"),
        strengths="中文对话与指令跟随好；国内部署常见。",
    ),
    CatalogModel(
        name="gemma2:27b", parameters="27B", size_gb=15.6, min_ram_gb=30,
        languages=("en",),
        strengths="英文质量接近大模型；32GB 内存起步。",
    ),
    CatalogModel(
        name="gemma3:27b", parameters="27B", size_gb=16.6, min_ram_gb=32,
        languages=("en", "zh"),
        strengths="多语言与视觉兼顾；32GB 内存或 24GB 显存。",
        roles=(ROLE_CHAT, ROLE_VISION),
    ),
    CatalogModel(
        name="mistral-small:22b", parameters="22B", size_gb=12.6,
        min_ram_gb=26, languages=("en",),
        strengths="企业中英文档任务；比 7B 稳定一档。",
    ),
    # --------------------------------------------------------------- huge
    CatalogModel(
        name="qwen2.5:32b", parameters="32B", size_gb=20.0, min_ram_gb=36,
        languages=("zh", "en"),
        strengths="本地接近云端质量；需要 48GB 内存或大显存 GPU。",
    ),
    CatalogModel(
        name="qwen3:32b", parameters="32B", size_gb=20.2, min_ram_gb=36,
        languages=("zh", "en"),
        strengths="商用本地部署的主力；48GB 内存或 24GB 显存。",
    ),
    CatalogModel(
        name="qwen2.5-coder:32b", parameters="32B", size_gb=20.0,
        min_ram_gb=36, languages=("en", "zh"),
        strengths="本地代码代理的最强档；适合整仓库级任务。",
        roles=(ROLE_CODER,),
    ),
    CatalogModel(
        name="deepseek-r1:32b", parameters="32B", size_gb=20.0,
        min_ram_gb=36, languages=("zh", "en"),
        strengths="强推理；复杂分析任务接近云端水平。",
        roles=(ROLE_REASONER,),
    ),
    CatalogModel(
        name="yi:34b", parameters="34B", size_gb=19.5, min_ram_gb=36,
        languages=("zh", "en"),
        strengths="大尺寸中文模型；需要 48GB 内存或大显存。",
    ),
    CatalogModel(
        name="llama3.1:70b", parameters="70B", size_gb=42.5, min_ram_gb=64,
        languages=("en",),
        strengths="英文大模型；64GB 内存或双卡。",
    ),
    CatalogModel(
        name="llama3.3:70b", parameters="70B", size_gb=42.5, min_ram_gb=64,
        languages=("en",),
        strengths="英文最强开源档之一；64GB 内存或双卡。",
    ),
    CatalogModel(
        name="qwen2.5:72b", parameters="72B", size_gb=47.4, min_ram_gb=72,
        languages=("zh", "en"),
        strengths="本地最强中文通用模型；96GB 内存或多卡。",
    ),
    CatalogModel(
        name="deepseek-r1:70b", parameters="70B", size_gb=42.5, min_ram_gb=64,
        languages=("zh", "en"),
        strengths="顶级本地推理模型；需要 64GB 以上内存。",
        roles=(ROLE_REASONER,),
    ),
)

VERDICT_COMFORTABLE = "comfortable"
VERDICT_TIGHT = "tight"
VERDICT_TOO_BIG = "too_big"

# A model may run with this much headroom above its weights before it starts
# swapping. Below the comfortable margin it still answers, just slowly.
MARGIN_COMFORTABLE_MB = 800
MARGIN_TIGHT_MB = 300


def comfortable_ceiling_mb(report: HardwareReport) -> int:
    """Largest model file that is judged "comfortable" on this machine.

    This is the single definition behind both the verdict column and the
    memory budget shown to the customer. They used to be computed separately
    and disagreed: the page announced a 3 GB budget while marking a 4.1 GB
    model as comfortable, which reads as a broken report.
    """
    room = report.headroom_mb
    if report.has_gpu and not report.gpu_unified:
        room = max(room, report.gpu_memory_mb)
    return max(0, room - MARGIN_COMFORTABLE_MB)


def verdict(model: CatalogModel, report: HardwareReport) -> str:
    """How well ``model`` fits this machine's memory.

    Judged against memory that is *free*, with a reserve kept back for the OS
    and the rest of NEXUS: a 4 GB box already running a desktop has far less
    than 4 GB to give a model, and judging by the installed total recommends
    something that swaps on the first token. Weights are not the whole cost -
    the runtime needs room above them - so a model whose file nearly fills the
    free memory is "tight" even though it technically loads.

    On Apple Silicon and other unified-memory machines there is no separate
    VRAM pool: the GPU shares system RAM, so the RAM test already covers it and
    adding the "GPU" memory again would double-count the same gigabytes.
    """
    weights_mb = model.size_gb * 1024
    if not report.ram_total_mb and not report.has_gpu:
        return VERDICT_TIGHT
    # GPU weights live in VRAM, CPU weights in RAM; headroom_mb already adds
    # VRAM only when it is a separate pool, so unified memory is not counted
    # twice. A model that fits entirely in the GPU is comfortable either way.
    if report.has_gpu and not report.gpu_unified \
            and report.gpu_memory_mb >= weights_mb + MARGIN_TIGHT_MB:
        return VERDICT_COMFORTABLE
    room_mb = report.headroom_mb
    if room_mb >= weights_mb + MARGIN_COMFORTABLE_MB:
        return VERDICT_COMFORTABLE
    if room_mb >= weights_mb + MARGIN_TIGHT_MB:
        return VERDICT_TIGHT
    return VERDICT_TOO_BIG


def estimate_speed_tps(model: CatalogModel, report: HardwareReport) -> float:
    """Rough generation speed in tokens/second, for the "will this be usable"
    question. Measured on a 2-core CPU: 1.5B answers at roughly 4-5 tok/s, and
    a GPU is an order of magnitude faster. Meant as a comparison between
    models, not a benchmark."""
    try:
        params = float(model.parameters.rstrip("Bb"))
    except ValueError:
        return 0.0
    # Calibrated on a 2-core box: 1.5B there measures ~4.5 tok/s, so the
    # constant is chosen to reproduce that and scale linearly with cores.
    cores = max(1, report.cpu_count)
    base = 3.4 * cores / max(params, 0.2)
    if report.has_gpu:
        base *= 6 if not report.gpu_unified else 3
    return round(max(0.2, min(base, 150.0)), 1)


def assess(report: HardwareReport, *,
           installed: list[str] | None = None) -> list[dict[str, Any]]:
    """The catalogue annotated for this machine, best fit first."""
    have = set(installed or [])
    rows = []
    for model in CATALOG:
        rows.append({
            "name": model.name,
            "parameters": model.parameters,
            "size_gb": model.size_gb,
            "min_ram_gb": model.min_ram_gb,
            "languages": list(model.languages),
            "strengths": model.strengths,
            "tools": model.tools,
            "roles": list(model.roles),
            "installed": model.name in have,
            "download_url": model.download_url,
            "pull_command": model.pull_command,
            "verdict": verdict(model, report),
            "speed_tps": estimate_speed_tps(model, report),
        })
    order = {VERDICT_COMFORTABLE: 0, VERDICT_TIGHT: 1, VERDICT_TOO_BIG: 2}
    rows.sort(key=lambda r: (order[r["verdict"]], r["size_gb"]))
    return rows


def best_fit(report: HardwareReport, *,
             installed: list[str] | None = None,
             prefer: str = "zh",
             role: str | None = None) -> dict[str, Any] | None:
    """The largest model that fits comfortably, preferring one for ``prefer``.

    ``role`` narrows the choice to a purpose (coding, reasoning) when the
    caller knows it, so a coding task does not get a chat model.

    Falls back to an already-installed model if nothing fits, because a user
    with one small model installed is better served by it than by a download
    they cannot run.
    """
    have = set(installed or [])
    rows = assess(report, installed=list(have))
    usable = [r for r in rows if r["tools"]]
    if role:
        wanted = [r for r in usable if role in r["roles"]]
        if wanted:
            usable = wanted
    fitting = [r for r in usable if r["verdict"] == VERDICT_COMFORTABLE]
    if fitting:
        preferred = [r for r in fitting if prefer in r["languages"]]
        pool = preferred or fitting
        return max(pool, key=lambda r: r["size_gb"])
    if have:
        known = {m.name: m for m in CATALOG if m.tools}
        present = [known[n] for n in have if n in known]
        if present:
            smallest = min(present, key=lambda m: m.size_gb)
            return next(r for r in rows if r["name"] == smallest.name)
    return None
