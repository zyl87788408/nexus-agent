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
    MODE_SSH_FIND,
    MODE_SSH_STATUS,
    MODE_TEXT,
    TaskRouter,
    extract_arithmetic,
    route_goal,
)
from nexus.security.policy import Permissions, Scope
from nexus.tools.builtin.files import build_registry
from nexus.tools.registry import ToolSpec
from nexus.tools.sandbox import Sandbox


@pytest.mark.parametrize(
    "goal, mode",
    [
        ("你叫什么", MODE_CHAT),
        ("你好吗", MODE_CHAT),
        ("what is a file?", MODE_CHAT),
        ("解释一下服务器连接原理", MODE_CHAT),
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


def test_remote_status_and_path_queries_are_deterministic_and_narrow():
    tools = [
        "ssh_exec", "ssh_status", "ssh_find_path",
        "calculate", "finish", "read_file",
    ]
    status = route_goal(
        "检查当前连接服务器的 CPU、内存、磁盘和运行状态", tools)
    assert status.mode == MODE_SSH_STATUS
    assert status.tools == ("ssh_status",)
    assert "calculate" not in status.tools

    path_query = route_goal(
        "看看我的nexus在哪个路径", tools, remote_ready=True)
    assert path_query.mode == MODE_SSH_FIND
    assert path_query.tools == ("ssh_find_path",)
    assert path_query.remote_query == "nexus"
    assert route_goal(
        "看看我的nexus在哪个路径", tools,
        remote_ready=False).mode not in (MODE_SSH_FIND, MODE_SSH_STATUS)


@pytest.mark.parametrize(
    "goal",
    [
        "你好 看看有没有连上我的服务器",
        "看看有没有连上我的服务器",
        "帮我看看服务器连上了吗",
        "服务器连接正常吗",
        "告诉我 SSH 连上没有",
        "检查一下 SSH 连接状态",
        "测试 SSH 连接",
        "SSH 还能用吗",
        "当前连接状态怎么样",
        "查看当前连接的服务器的状态",
        "看看服务器有没有连上",
        "check if ssh is connected",
        "is the server connected",
        "show ssh connection status",
        "SSH连接了没",
        "can you connect to the server",
        "please verify remote host connectivity",
    ],
)
@pytest.mark.parametrize("remote_ready", [False, True])
def test_ssh_connection_questions_use_the_fixed_status_tool(
        goal, remote_ready):
    tools = [
        "ssh_exec", "ssh_status", "ssh_find_path",
        "calculate", "finish", "read_file",
    ]
    route = route_goal(goal, tools, remote_ready=remote_ready)

    assert route.mode == MODE_SSH_STATUS
    assert route.tools == ("ssh_status",)


def test_generic_ssh_route_never_exposes_calculate_or_file_tools():
    tools = [
        "ssh_exec", "ssh_status", "ssh_find_path",
        "calculate", "finish", "read_file",
    ]
    route = route_goal("SSH 连接远程服务器并执行 uptime", tools)
    assert route.mode == MODE_AGENT
    assert set(route.tools) == {
        "ssh_exec", "ssh_status", "ssh_find_path", "finish",
    }
    assert "calculate" not in route.tools
    assert "read_file" not in route.tools
    assert route.required_any_tools == (
        "ssh_exec", "ssh_find_path", "ssh_status")


def test_status_query_executes_real_tool_without_a_model_turn(tmp_path):
    adapter = RecordingAdapter("qwen-test", [])
    sandbox = Sandbox(tmp_path / "ws")
    registry = build_registry(
        sandbox, permissions=Permissions({Scope.READ, Scope.NETWORK}))
    registry.register(ToolSpec(
        name="ssh_status",
        description="test status",
        scope=Scope.NETWORK,
        handler=lambda server_id="": {
            "server_id": server_id or "one",
            "exit_status": 0,
            "summary": "真实状态：load 0.12，内存 310 MB，磁盘 41%",
        },
    ))
    loop = AgentLoop(
        adapter, registry, task_router=TaskRouter(remote_ready=lambda: True))
    result = loop.run("检查当前连接服务器的 CPU、内存、磁盘和运行状态")

    assert result.status == STOP_FINISHED
    assert result.route == MODE_SSH_STATUS
    assert result.diagnostics["model_invoked"] is False
    assert adapter.calls == []
    assert "load 0.12" in result.summary
    assert "100%" not in result.summary
    assert [step.tool for step in result.steps] == ["ssh_status"]


def test_connection_question_runs_status_without_a_model_turn(tmp_path):
    adapter = RecordingAdapter("qwen-test", [])
    sandbox = Sandbox(tmp_path / "ws")
    registry = build_registry(
        sandbox, permissions=Permissions({Scope.READ, Scope.NETWORK}))
    registry.register(ToolSpec(
        name="ssh_status",
        description="test status",
        scope=Scope.NETWORK,
        handler=lambda server_id="": {
            "server_id": server_id or "one",
            "exit_status": 0,
            "summary": "SSH 会话在线，远端 HOST 为 nexus-test",
        },
    ))
    loop = AgentLoop(
        adapter, registry, task_router=TaskRouter(remote_ready=lambda: True))

    result = loop.run("你好 看看有没有连上我的服务器")

    assert result.status == STOP_FINISHED
    assert result.route == MODE_SSH_STATUS
    assert result.diagnostics["model_invoked"] is False
    assert adapter.calls == []
    assert [step.tool for step in result.steps] == ["ssh_status"]
    assert "SSH 会话在线" in result.summary


def test_connection_question_failure_is_structured_without_model_guess(
        tmp_path):
    adapter = RecordingAdapter("qwen-test", [])
    sandbox = Sandbox(tmp_path / "ws")
    registry = build_registry(
        sandbox, permissions=Permissions({Scope.READ, Scope.NETWORK}))

    def unavailable(server_id=""):
        raise RuntimeError(
            "no connected SSH server with Agent access is available")

    registry.register(ToolSpec(
        name="ssh_status",
        description="test status",
        scope=Scope.NETWORK,
        handler=unavailable,
    ))
    loop = AgentLoop(
        adapter, registry, task_router=TaskRouter(remote_ready=lambda: False))

    result = loop.run("你好 看看有没有连上我的服务器")

    assert result.status == "error"
    assert result.route == MODE_SSH_STATUS
    assert result.summary == ""
    assert "no connected SSH server" in result.error
    assert adapter.calls == []
    assert [step.tool for step in result.steps] == ["ssh_status"]


def _remote_registry(tmp_path, *, fail=False, stdout="load average: 0.12"):
    sandbox = Sandbox(tmp_path / "ws")
    registry = build_registry(
        sandbox,
        permissions=Permissions({
            Scope.READ, Scope.WRITE, Scope.COMPUTE, Scope.NETWORK,
        }),
    )

    def execute(server_id="", command=""):
        return {
            "server_id": server_id or "one",
            "command": command,
            "stdout": "" if fail else stdout,
            "stderr": "remote failure" if fail else "",
            "exit_status": 1 if fail else 0,
        }

    registry.register(ToolSpec(
        name="ssh_exec",
        description="test ssh exec",
        scope=Scope.NETWORK,
        parameters={
            "type": "object",
            "properties": {
                "server_id": {"type": "string"},
                "command": {"type": "string"},
            },
            "required": ["command"],
        },
        handler=execute,
    ))
    return registry


def test_remote_finish_is_rejected_until_an_ssh_tool_actually_succeeds(
        tmp_path):
    adapter = RecordingAdapter("qwen-test", [
        ChatReply(tool_calls=[ToolCall(
            "finish", {"summary": "CPU 100%，内存 100%，磁盘 100%"})]),
    ])
    loop = AgentLoop(
        adapter, _remote_registry(tmp_path, fail=True),
        task_router=TaskRouter(), max_lie_retries=0,
    )
    result = loop.run("SSH 连接远程服务器并执行 uptime")

    assert result.status == "error"
    assert result.summary == ""
    assert "never executed" in result.error


def test_remote_final_summary_uses_real_output_not_model_claims(tmp_path):
    adapter = RecordingAdapter("qwen-test", [
        ChatReply(tool_calls=[ToolCall(
            "ssh_exec", {"command": "uptime"})]),
        ChatReply(tool_calls=[ToolCall(
            "finish", {"summary": "CPU 100%，运行状态正常"})]),
    ])
    loop = AgentLoop(
        adapter, _remote_registry(
            tmp_path, stdout="load average: 0.12, 0.20, 0.31"),
        task_router=TaskRouter(),
    )
    result = loop.run("SSH 连接远程服务器并执行 uptime")

    assert result.status == STOP_FINISHED
    assert "load average: 0.12" in result.summary
    assert "100%" not in result.summary
    assert "calculate" not in {
        tool["function"]["name"] for tool in adapter.calls[0]["tools"]
    }
