"""Task routing and layered agent behaviour.

These tests separate four decisions that were previously entangled:
the LLM answer, the tool decision, the deterministic tool result, and the
complete agent run. The scripted adapter is a real ModelAdapter contract
implementation; every other component is the production code path.
"""

from __future__ import annotations

import pytest

from nexus.model.adapter import ChatReply, ToolCall
from nexus.runtime.agent_loop import (
    STOP_DENIED,
    STOP_FINISHED,
    AgentLoop,
)
from nexus.runtime.task_router import (
    MODE_AGENT,
    MODE_CALCULATE,
    MODE_CHAT,
    MODE_FILE,
    MODE_TEXT,
    TaskRouter,
    extract_arithmetic,
    route_goal,
)
from nexus.security.policy import Permissions, Scope
from nexus.tools.builtin.files import build_registry
from nexus.tools.sandbox import Sandbox


@pytest.mark.parametrize(
    "goal, mode",
    [
        ("你叫什么", MODE_CHAT),
        ("你好吗", MODE_CHAT),
        ("what is a file?", MODE_CHAT),
        ("2026-12-19", MODE_CHAT),
        ("127×38", MODE_CALCULATE),
        ("请计算 127 × 38 等于多少", MODE_CALCULATE),
        ("总结一段给定文本", MODE_TEXT),
        ("总结用户贴出的文字：今天天气很好", MODE_TEXT),
        ("读取 notes.txt", MODE_FILE),
        ("翻译 notes-en.txt", MODE_FILE),
        ("翻译下面这段文字：今天天气很好", MODE_TEXT),
        ("列一下当前目录", MODE_FILE),
        ("先读取 a.txt，然后总结并写入 summary.txt", MODE_AGENT),
    ],
)
def test_routes_by_task_shape_not_single_question_keywords(goal, mode):
    assert route_goal(goal, []).mode == mode


def test_arithmetic_normalises_operators_and_formula_framing():
    assert extract_arithmetic("127×38") == "127*38"
    assert extract_arithmetic("请计算（10+2）×3 等于多少") == "(10+2)*3"
    assert extract_arithmetic("今天是 12-19 吗") == ""
    assert extract_arithmetic("__import__('os').system('id')") == ""


class RecordingAdapter:
    name = "scripted"

    def __init__(self, model, replies):
        self.model = model
        self.replies = list(replies)
        self.calls: list[dict] = []

    def available(self):
        return True

    def list_models(self):
        return []

    def supports_tools(self, model):
        return True

    def unload(self, model):
        return False

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        self.calls.append({
            "model": self.model,
            "messages": [dict(m) for m in messages],
            "tools": tools,
        })
        if not self.replies:
            return ChatReply(content="")
        return self.replies.pop(0)


def make_loop(tmp_path, adapter, *, shell=False, permissions=None):
    sandbox = Sandbox(tmp_path / "ws")
    (sandbox.root / "a.txt").write_text("alpha", encoding="utf-8")
    registry = build_registry(
        sandbox,
        permissions=Permissions(permissions or {
            Scope.READ, Scope.WRITE, Scope.COMPUTE,
        }),
        shell_enabled=shell,
    )
    return AgentLoop(adapter, registry, task_router=TaskRouter())


def test_chat_layer_never_exposes_tools_or_calls_list_dir(tmp_path):
    adapter = RecordingAdapter("qwen-test", [ChatReply(content="我是 NEXUS。")])
    result = make_loop(tmp_path, adapter).run("你叫什么")

    assert result.status == STOP_FINISHED
    assert result.summary == "我是 NEXUS。"
    assert result.route == MODE_CHAT
    assert result.steps == []
    assert adapter.calls[0]["tools"] is None
    assert all(m["role"] != "tool" for m in adapter.calls[0]["messages"])


def test_text_summary_layer_does_not_demand_a_file_path(tmp_path):
    text = "Remote work reduces commuting and can improve scheduling flexibility."
    adapter = RecordingAdapter(
        "qwen-test", [ChatReply(content="远程办公减少通勤，也提升时间安排灵活性。")])
    result = make_loop(tmp_path, adapter).run(f"总结：{text}")

    assert result.status == STOP_FINISHED
    assert result.route == MODE_TEXT
    assert adapter.calls[0]["tools"] is None
    assert text in adapter.calls[0]["messages"][-1]["content"]
    assert "do not demand a file path" in (
        adapter.calls[0]["messages"][0]["content"].lower())


def test_math_route_uses_calculator_without_spending_a_model_turn(tmp_path):
    adapter = RecordingAdapter("qwen-test", [])
    result = make_loop(tmp_path, adapter).run("127×38")

    assert result.status == STOP_FINISHED
    assert result.summary == "4826"
    assert result.route == MODE_CALCULATE
    assert result.diagnostics["model_invoked"] is False
    assert adapter.calls == []
    assert result.steps[0].tool == "calculate"
    assert result.steps[0].ok


def test_file_route_exposes_file_tools_and_returns_tool_result(tmp_path):
    adapter = RecordingAdapter("qwen-test", [
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "a.txt"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "文件包含 alpha"})]),
    ])
    result = make_loop(tmp_path, adapter).run("读取 a.txt")

    assert result.status == STOP_FINISHED
    assert result.route == MODE_FILE
    tool_names = {t["function"]["name"] for t in adapter.calls[0]["tools"]}
    assert "read_file" in tool_names
    assert "write_file" in tool_names
    assert "run_shell" not in tool_names
    assert "alpha" in result.steps[0].output


def test_file_route_blocks_a_model_that_calls_an_unrelated_shell(tmp_path):
    adapter = RecordingAdapter("qwen-test", [
        ChatReply(tool_calls=[ToolCall("run_shell", {"command": "echo nope"})]),
    ])
    loop = make_loop(
        tmp_path, adapter, shell=True,
        permissions={Scope.READ, Scope.WRITE, Scope.COMPUTE, Scope.SHELL},
    )
    result = loop.run("读取 a.txt")

    assert result.status == STOP_DENIED
    assert result.steps[0].denied
    assert "task router" in result.error
    assert "nope" not in result.steps[0].output


def test_ssh_request_routes_to_the_agent_only_with_the_ssh_tool():
    tools = ["ssh_exec", "calculate", "finish", "read_file"]
    route = route_goal(
        "SSH 连接远程服务器并执行 uptime",
        tools,
    )
    assert route.mode == MODE_AGENT
    assert "ssh_exec" in route.tools

    # Without the optional SSH backend no SSH tool is advertised, so a
    # question containing the word "SSH" stays ordinary conversation.
    assert route_goal("SSH 连接远程服务器并执行 uptime", []).mode == MODE_CHAT

    assert route_goal(
        "你现在可以访问服务器吗", tools).mode == MODE_AGENT


def test_connected_ssh_routes_operational_questions_without_keyword_hacks():
    tools = ["ssh_exec", "calculate", "finish"]
    connected = TaskRouter(ssh_connected=lambda: True)
    route = connected.route("帮我看看磁盘和内存占用", tools)
    assert route.mode == MODE_AGENT
    assert "ssh_exec" in route.tools
    assert route.use_planner is False

    disconnected = TaskRouter(ssh_connected=lambda: False)
    assert disconnected.route("帮我看看磁盘和内存占用", tools).mode == MODE_CHAT
