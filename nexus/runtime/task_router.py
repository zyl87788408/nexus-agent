"""Route a user goal before exposing any tools to a model.

The agent loop used to send the full tool catalogue to every request. Small
models then answered "what is your name?" by listing the workspace and answered
"how are you?" with a calculation. Tools are useful only for a subset of work,
so the route decides which prompt and tool schema may leave the process.

Routing is deliberately deterministic and cheap: no extra model call is spent
on ordinary conversation, pure arithmetic is solved by the deterministic
calculator, and ambiguous requests fall back to a direct answer without tools.
"""

from __future__ import annotations

import ast
import re
import unicodedata
from dataclasses import dataclass

MODE_CHAT = "chat"
MODE_TEXT = "text"
MODE_CALCULATE = "calculate"
MODE_FILE = "file"
MODE_AGENT = "agent"

_FILE_TOOLS = {
    "list_dir", "read_file", "write_file", "make_dir", "delete_file",
    "find_files", "sum_column_to_file",
}
_ALWAYS_TOOLS = {"calculate", "finish"}


@dataclass(frozen=True)
class TaskRoute:
    mode: str
    reason: str
    expression: str = ""
    tools: tuple[str, ...] = ()
    use_planner: bool = False


class TaskRouter:
    """Routing interface with an optional live-SSH predicate."""

    def __init__(self, *, ssh_connected=None) -> None:
        self.ssh_connected = ssh_connected

    def route(self, goal: str, available_tools: list[str] | tuple[str, ...]
              ) -> TaskRoute:
        route = route_goal(goal, available_tools)
        if route.mode != MODE_CHAT or "ssh_exec" not in available_tools:
            return route
        if self.ssh_connected is None or not self.ssh_connected():
            return route
        if _REMOTE_OPERATION_INTENT.search(goal or ""):
            return TaskRoute(
                mode=MODE_AGENT,
                reason=(
                    "a connected SSH server can service this operational "
                    "request; the command still requires user confirmation"),
                tools=tuple(sorted(available_tools)),
                use_planner=False,
            )
        return route


def route_goal(goal: str, available_tools: list[str] | tuple[str, ...]
               ) -> TaskRoute:
    text = (goal or "").strip()
    tools = set(available_tools)

    expression = extract_arithmetic(text)
    if expression:
        return TaskRoute(
            mode=MODE_CALCULATE,
            reason="the entire request is a self-contained arithmetic expression",
            expression=expression,
            tools=("calculate",) if "calculate" in tools else (),
        )

    if _has_ssh_intent(text) and "ssh_exec" in tools:
        return TaskRoute(
            mode=MODE_AGENT,
            reason="the request explicitly asks to operate a remote SSH server",
            tools=tuple(sorted(tools)),
            use_planner=True,
        )

    if _has_file_intent(text):
        allowed = _FILE_TOOLS | _ALWAYS_TOOLS
        selected = tuple(sorted(tools & allowed))
        complex_goal = _is_complex(text)
        return TaskRoute(
            mode=MODE_AGENT if complex_goal else MODE_FILE,
            reason=("the request names a concrete file/directory operation"
                    if not complex_goal
                    else "the request combines multiple file operations"),
            tools=selected,
            use_planner=complex_goal,
        )

    if _has_shell_intent(text) and "run_shell" in tools:
        return TaskRoute(
            mode=MODE_AGENT,
            reason="the request explicitly asks to run a shell command",
            tools=tuple(sorted(tools)),
            use_planner=True,
        )

    if _TEXT_INTENT.search(text):
        return TaskRoute(
            mode=MODE_TEXT,
            reason="the request transforms user-supplied text, not workspace files",
        )

    return TaskRoute(
        mode=MODE_CHAT,
        reason="ordinary conversation or knowledge question needs no tools",
    )


# ---------------------------------------------------------------- arithmetic
_MATH_PREFIX = re.compile(
    r"^(?:(?:请|麻烦|帮我|帮忙)\s*)?"
    r"(?:计算一下|算一下|算一算|计算|算|求|"
    r"calculate|compute|evaluate|what\s+is|what's)\s*[:：]?\s*",
    re.I,
)
_MATH_SUFFIX = re.compile(
    r"\s*(?:等于多少|是多少|等于几|的结果|结果|"
    r"=\s*(?:\?|多少)?|[?？])\s*$",
    re.I,
)
_MATH_TRANSLATION = str.maketrans({
    "×": "*", "✕": "*", "·": "*", "÷": "/", "−": "-", "—": "-",
    "＋": "+", "－": "-", "（": "(", "）": ")", "＝": "=",
})
_MATH_NODES = {
    ast.Expression, ast.BinOp, ast.UnaryOp, ast.Constant,
    ast.Add, ast.Sub, ast.Mult, ast.Div, ast.FloorDiv, ast.Mod, ast.Pow,
    ast.USub, ast.UAdd,
}


def extract_arithmetic(goal: str) -> str:
    """Return a safe expression when the whole goal is arithmetic, else ""."""
    text = unicodedata.normalize("NFKC", goal or "").translate(
        _MATH_TRANSLATION).strip()
    for _ in range(2):
        text = _MATH_PREFIX.sub("", text).strip()
        text = _MATH_SUFFIX.sub("", text).strip()
    text = text.strip("`").strip()
    if not text or len(text) > 200:
        return ""
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", text):
        return ""
    if not re.search(r"\d", text) or re.search(r"[^\d\s+\-*/%().]", text):
        return ""
    if not re.search(r"[+\-*/%]", text[1:]):
        return ""
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        return ""
    if any(type(node) not in _MATH_NODES for node in ast.walk(tree)):
        return ""
    constants = [
        node for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, (int, float))
        and not isinstance(node.value, bool)
    ]
    if len(constants) < 2:
        return ""
    return text


# --------------------------------------------------------------- file intent
_PATH_TOKEN = re.compile(
    r"(?<![\w])"
    r"(?:[A-Za-z]:[\\/]|\.{0,2}[\\/])?"
    r"[\w.-]+(?:[\\/][\w.-]+)*"
    r"\.[A-Za-z0-9]{1,8}\b"
)
_FILE_VERBS = re.compile(
    r"(读取|查看|打开|写入|写到|保存|存为|创建|新建|删除|移除|列出|列一下|"
    r"搜索|查找|找一下|整理|移动|复制|重命名|统计|汇总|求和|合并|概括|总结|"
    r"翻译|改写|润色|"
    r"read|open|view|write|save|create|delete|remove|list|search|find|"
    r"organize|move|copy|rename|count|sum|merge|summari[sz]e|translate|"
    r"rewrite|polish)",
    re.I,
)
_FILE_OBJECT = re.compile(
    r"(文件|目录|文件夹|工作区|路径|"
    r"\bfiles?\b|\bfolders?\b|\bdirector(?:y|ies)\b|\bworkspace\b|\bpath\b)",
    re.I,
)
_SHELL_INTENT = re.compile(
    r"(执行|运行)\s*.{0,20}(命令|脚本|终端)|"
    r"\b(?:run|execute)\s+(?:a\s+)?(?:shell\s+)?command\b|"
    r"\b(?:terminal|shell|command\s+line)\b",
    re.I,
)
_SSH_INTENT = re.compile(
    r"(?:ssh|远程(?:服务器|主机|机器)|服务器|server).{0,30}"
    r"(?:连接|执行|运行|登录|查看|列出|检查|重启|命令|访问|操作|使用|控制)|"
    r"(?:连接|登录|执行|运行|访问|操作|使用|控制).{0,30}"
    r"(?:ssh|远程(?:服务器|主机|机器)|服务器|server)",
    re.I | re.S,
)
_REMOTE_OPERATION_INTENT = re.compile(
    r"(?:检查|查看|看看|诊断|分析|监控|排查|确认).{0,24}"
    r"(?:服务器|主机|内存|磁盘|硬盘|处理器|cpu|负载|进程|服务|端口|日志|网络|系统|"
    r"机器|容量|运行状态|占用).{0,20}(?:情况|状态|占用|使用|正常|空间)?|"
    r"(?:服务器|主机|内存|磁盘|硬盘|处理器|cpu|负载|进程|服务|端口|日志|网络|系统)"
    r".{0,16}(?:占用|使用|状态|情况|正常吗|还剩多少|有多少)|"
    r"\b(?:check|inspect|show|diagnose|review)\b.{0,32}"
    r"\b(?:memory|disk|cpu|load|process|service|port|logs?|network|"
    r"system\s+status|uptime)\b",
    re.I | re.S,
)
_COMPLEX_MARKER = re.compile(
    r"(先.+?(?:然后|再)|然后|接着|之后|最后|同时|并(?:且)?|"
    r"批量|多步|分步骤|first.+then|then|next|after\s+that|finally|"
    r"multiple\s+steps)",
    re.I | re.S,
)
_TEXT_INTENT = re.compile(
    r"(总结|概括|摘要|提炼|改写|润色|重写|翻译|提取要点|整理成|分类|"
    r"summari[sz]e|rewrite|polish|translate|extract\s+(?:the\s+)?key\s+points|"
    r"classify)",
    re.I,
)


def _concrete_paths(text: str) -> list[str]:
    found: list[str] = []
    for token in _PATH_TOKEN.findall(text):
        if re.fullmatch(r"[\d.]+", token) or token.endswith((".0", ".5")):
            continue
        found.append(token)
    return found


def _has_file_intent(text: str) -> bool:
    paths = _concrete_paths(text)
    has_verb = bool(_FILE_VERBS.search(text))
    if paths and has_verb:
        return True
    # File/directory wording alone ("what is a file?") is knowledge, not an
    # operation. It needs an action verb in the same sentence.
    for clause in re.split(r"[.!?。！？\n]+", text):
        if _FILE_VERBS.search(clause) and _FILE_OBJECT.search(clause):
            return True
    return False


def _is_complex(text: str) -> bool:
    if _COMPLEX_MARKER.search(text):
        return True
    return len(_concrete_paths(text)) > 1


def _has_shell_intent(text: str) -> bool:
    return bool(_SHELL_INTENT.search(text))


def _has_ssh_intent(text: str) -> bool:
    return bool(_SSH_INTENT.search(text))
