"""Interface strings in the two languages NEXUS ships with.

Deliberately small: a dict per language with identical keys, and a lookup that
falls back to English so a missing translation degrades to readable text rather
than a KeyError.
"""

from __future__ import annotations

DEFAULT_LANGUAGE = "en"

STRINGS: dict[str, dict[str, str]] = {
    "en": {
        "ready": "Ready",
        "thinking": "Thinking...",
        "running_tool": "Running {tool}...",
        "finished": "Finished",
        "stopped": "Stopped: {status}",
        "run": "Run",
        "launch_agent": "Launch Agent",
        "stop": "Stop",
        "steps": "Steps",
        "activity": "Activity log",
        "go_online": "Go online",
        "go_offline": "Go offline",
        "workspace": "Workspace: {path}",
        "model": "Model:",
        "model_switched": "Now using {model}",
        "model_no_tools": ("{model} cannot call tools, so NEXUS will not be "
                           "able to act on its own; choose a tool-capable model"),
        "task_started": "Task started: {goal}",
        "log_step": "step {index}: {tool} -> {result}",
        "step_ok": "ok",
        "mark_ok": "OK ",
        "mark_failed": "ERR",
        "log_finished": "Finished: {status}",
        "model_change_queued": ("a task is running; the model change takes "
                               "effect on the next task"),
        "model_switch_failed": "cannot switch to {model}: {reason}",
        "quit_confirm": "A task is running. Stop it and quit?",
        "cancelling": "Cancellation requested",
        "summary": "Summary: {text}",
        "error": "Error: {text}",
        "mode": "Mode: {mode}",
        "engine_missing": ("The local model engine is not reachable. Start it "
                           "with 'ollama serve', then reopen NEXUS."),
        "permission_title": "Permission required",
        "permission_body": ("NEXUS wants to run a dangerous action:\n\n"
                            "{action}\n{detail}\n\nAllow it?"),
        "offline": "offline",
        "online": "online",
        "no_model": "no model",
        "engine_ready": "ready",
        "engine_offline": "engine offline",
        "warning": "warning",
        "stop_step_budget_exhausted": "the agent ran out of steps",
        "stop_repeated_action": "the agent kept repeating the same action",
        "stop_model_returned_nothing": (
            "the model returned no text or tool call. Use a tool-capable model "
            "such as qwen2.5:1.5b or qwen3:1.7b and try again"),
        "stop_action_denied": "a required action was refused",
        "stop_error": "the task stopped because of an error",
        "stop_cancelled": "the task was stopped",
        "fit_comfortable": "runs comfortably",
        "fit_tight": "runs, but slowly (swapping)",
        "fit_too_big": "not enough memory",
        "catalog_title": "Available models (assessed for this machine)",
        "catalog_installed": "installed",
        "catalog_recommend": "recommended",
        "catalog_speed": "approx. speed",
        "catalog_roles": "best for",
        "model_no_tool_calls": "no tool calls",
        "hw_line_cpu": "CPU: {name} ({cores} cores)",
        "hw_line_mem": "memory: {free} MB free of {total} MB, {disk} MB disk free",
        "hw_line_gpu": "GPU: {gpu}",
        "hw_no_gpu": "none (CPU only)",
        "hw_line_catalog": "{fits} of {total} models run comfortably; {tight} more will run slowly",
        "picker_title": "Choose a model for this computer",
        "picker_heading": "Hardware check done. Pick the model you want.",
        "picker_filter": "show",
        "picker_filter_all": "all models",
        "picker_filter_fits": "run comfortably",
        "picker_filter_installed": "installed",
        "picker_filter_coder": "for coding",
        "picker_filter_reasoner": "for reasoning",
        "picker_redetect": "re-check hardware",
        "picker_col_model": "model",
        "picker_col_size": "download",
        "picker_col_speed": "est. speed",
        "picker_col_roles": "best for",
        "picker_col_status": "on this computer",
        "picker_status_installed": "already installed",
        "picker_status_no_tools": "cannot run tasks",
        "picker_detail_too_big": "This machine needs about {need} GB of memory for it.",
        "picker_detail_tight": "It will run but slowly: the model is close to the memory limit.",
        "picker_detail_no_tools": "It can chat but cannot use tools, so NEXUS cannot run tasks with it.",
        "picker_detail_download": "To get it, run in a terminal: {cmd}",
        "picker_detail_page": "Model page (a description, not a download): {url}",
        "picker_choose": "Use this model",
        "picker_cancel": "Cancel",
        "picker_reopen": "Choose model...",

        "hardware_summary": ("This machine: {cpu} ({cores} cores) | RAM {total} MB "
                             "(free {avail} MB) | disk {disk} MB free | GPU: {gpu}"),
        "hardware_tier": "tier: {tier} (suggested model ceiling ~{budget} MB)",
        "pull_needs_online": ("downloading needs online mode: run 'nexus mode online', "
                              "then switch back to offline"),
        "model_needs_download": "download",
        "model_pull_started": "downloading {model}, this can take a while",
        "model_pull_done": "{model} is ready",
        "model_pull_failed": "could not download {model}: {reason}",
        "model_pull_confirm": "Download {model} ({size} GB)?",
    },
    "zh": {
        "ready": "就绪",
        "thinking": "正在思考…",
        "running_tool": "正在执行 {tool}…",
        "finished": "已完成",
        "stopped": "已停止：{status}",
        "run": "运行",
        "launch_agent": "启动 Agent",
        "stop": "停止",
        "steps": "步骤",
        "activity": "活动日志",
        "go_online": "切换到在线",
        "go_offline": "切换到离线",
        "workspace": "工作目录：{path}",
        "model": "模型：",
        "model_switched": "已切换到 {model}",
        "model_no_tools": "{model} 不支持工具调用，NEXUS 无法自主操作；请选择支持工具的模型",
        "task_started": "任务开始：{goal}",
        "log_step": "步骤 {index}：{tool} -> {result}",
        "step_ok": "成功",
        "mark_ok": "成功",
        "mark_failed": "失败",
        "log_finished": "结束：{status}",
        "model_change_queued": "任务正在运行；模型切换将在下一个任务生效",
        "model_switch_failed": "无法切换到 {model}：{reason}",
        "quit_confirm": "任务正在运行。要停止它并退出吗？",
        "cancelling": "已请求取消",
        "summary": "小结：{text}",
        "error": "错误：{text}",
        "mode": "模式：{mode}",
        "engine_missing": "本地模型引擎不可达。请先运行 'ollama serve'，再重新打开 NEXUS。",
        "permission_title": "需要授权",
        "permission_body": "NEXUS 想要执行一个危险操作：\n\n{action}\n{detail}\n\n允许吗？",
        "offline": "离线",
        "online": "在线",
        "no_model": "无模型",
        "engine_ready": "就绪",
        "engine_offline": "引擎离线",
        "warning": "警告",
        "stop_step_budget_exhausted": "智能体用完了所有步骤",
        "stop_repeated_action": "智能体一直重复同一个动作",
        "stop_model_returned_nothing": (
            "模型没有返回文字或工具调用。请换用支持工具调用的 "
            "qwen2.5:1.5b 或 qwen3:1.7b 后重试"),
        "stop_action_denied": "所需的操作被拒绝",
        "stop_error": "任务因错误而停止",
        "stop_cancelled": "任务已停止",
        "fit_comfortable": "能流畅运行",
        "fit_tight": "能跑但会慢/换页",
        "fit_too_big": "内存不够",
        "catalog_title": "可选模型（按本机配置评估）",
        "catalog_installed": "已安装",
        "catalog_recommend": "推荐",
        "catalog_speed": "约速度",
        "catalog_roles": "适合",
        "model_no_tool_calls": "不能调用工具",
        "hw_line_cpu": "CPU：{name}（{cores} 核）",
        "hw_line_mem": "内存：{total} MB 中可用 {free} MB，磁盘剩余 {disk} MB",
        "hw_line_gpu": "显卡：{gpu}",
        "hw_no_gpu": "无（仅用 CPU）",
        "hw_line_catalog": "{total} 个模型中 {fits} 个可流畅运行，另 {tight} 个会偏慢",
        "picker_title": "为本机选择模型",
        "picker_heading": "环境检测完成。请自己挑一个模型。",
        "picker_filter": "显示",
        "picker_filter_all": "全部模型",
        "picker_filter_fits": "能流畅运行",
        "picker_filter_installed": "已安装",
        "picker_filter_coder": "适合写代码",
        "picker_filter_reasoner": "适合推理",
        "picker_redetect": "重新检测硬件",
        "picker_col_model": "模型",
        "picker_col_size": "下载大小",
        "picker_col_speed": "预计速度",
        "picker_col_roles": "擅长",
        "picker_col_status": "本机情况",
        "picker_status_installed": "已安装",
        "picker_status_no_tools": "不能执行任务",
        "picker_detail_too_big": "这台机器大约需要 {need} GB 内存才能跑动它。",
        "picker_detail_tight": "能跑但会慢：模型接近内存上限，会频繁换页。",
        "picker_detail_no_tools": "它只能对话、不能调用工具，NEXUS 无法用它执行任务。",
        "picker_detail_download": "下载方法：在终端或命令提示符里运行  {cmd}",
        "picker_detail_page": "模型介绍页（是说明，不是下载按钮）：{url}",
        "picker_choose": "使用这个模型",
        "picker_cancel": "取消",
        "picker_reopen": "选择模型…",

        "hardware_summary": ("本机：{cpu}（{cores} 核） | 内存 {total} MB（可用 {avail} MB）"
                             " | 磁盘剩余 {disk} MB | GPU：{gpu}"),
        "hardware_tier": "档位：{tier}（建议模型上限约 {budget} MB）",
        "pull_needs_online": "下载模型需要在线模式：先执行 nexus mode online，完成后再切回 offline",
        "model_needs_download": "需下载",
        "model_pull_started": "正在下载 {model}，可能需要一段时间",
        "model_pull_done": "{model} 已就绪",
        "model_pull_failed": "下载 {model} 失败：{reason}",
        "model_pull_confirm": "要下载 {model}（约 {size} GB）吗？",
    },
}

ALIASES = {"cn": "zh", "zh-cn": "zh", "zh_cn": "zh", "en-us": "en",
           "en_us": "en", "eng": "en"}


def normalise(language: str | None) -> str:
    if not language:
        return DEFAULT_LANGUAGE
    code = language.strip().lower().replace("_", "-")
    code = ALIASES.get(code, code)
    code = code.split("-")[0]
    return code if code in STRINGS else DEFAULT_LANGUAGE


class Translator:
    def __init__(self, language: str | None = None) -> None:
        self.language = normalise(language)

    def __call__(self, key: str, **values: object) -> str:
        table = STRINGS.get(self.language, STRINGS[DEFAULT_LANGUAGE])
        text = table.get(key) or STRINGS[DEFAULT_LANGUAGE].get(key) or key
        try:
            return text.format(**values)
        except (KeyError, IndexError):
            return text

    def has(self, key: str) -> bool:
        return key in STRINGS[self.language]
