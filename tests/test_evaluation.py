"""The layered evaluation harness records each stage independently."""

from __future__ import annotations

from nexus.evaluation.layers import run_evaluation
from nexus.model.adapter import ChatReply, ModelInfo, ToolCall


class _EvalAdapter:
    name = "scripted"
    model = "scripted-eval-1"

    def available(self):
        return True

    def list_models(self):
        return [ModelInfo(name=self.model)]

    def supports_tools(self, model):
        return True

    def unload(self, model):
        return False

    def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
        text = messages[-1].get("content", "")
        if any(m.get("role") == "tool" for m in messages):
            return ChatReply(
                tool_calls=[ToolCall("finish", {"summary": "completed"})],
                model=self.model,
            )
        offered = {
            ((entry.get("function") or {}).get("name") or entry.get("name"))
            for entry in (tools or [])
        }
        if offered:
            if "查找" in text:
                return ChatReply(tool_calls=[ToolCall(
                    "find_files", {"pattern": "*.txt"})], model=self.model)
            if "读取 a.txt" in text:
                return ChatReply(tool_calls=[ToolCall(
                    "read_file", {"path": "a.txt"})], model=self.model)
            if "创建 report.txt" in text:
                return ChatReply(tool_calls=[ToolCall(
                    "write_file", {"path": "report.txt", "content": "hello"})
                ], model=self.model)
            if "total.txt" in text:
                return ChatReply(tool_calls=[ToolCall(
                    "sum_column_to_file",
                    {"source": "data.csv", "target": "total.txt"},
                )], model=self.model)
        if "你叫什么" in text:
            return ChatReply(content="我是 NEXUS。", model=self.model)
        if "你好吗" in text:
            return ChatReply(content="我很好，谢谢。", model=self.model)
        if "127" in text:
            return ChatReply(content="4826", model=self.model)
        return ChatReply(content="已直接处理文本。", model=self.model)


def test_evaluation_separates_pure_model_tools_execution_and_agent():
    report = run_evaluation(adapter=_EvalAdapter())
    by_name = {item["name"]: item for item in report["scenarios"]}

    assert len(by_name) == 9
    identity = by_name["identity"]
    assert identity["A_pure_llm"]["result"]["content"] == "我是 NEXUS。"
    assert identity["D_full_agent"]["status"] == "finished"
    assert identity["D_full_agent"]["route"] == "chat"
    assert identity["B_tool_decision"]["model_calls"][0]["tools_offered"] == []

    math = by_name["math"]
    assert math["D_full_agent"]["status"] == "finished"
    assert math["D_full_agent"]["diagnostics"]["model_invoked"] is False
    assert math["C_tool_execution"][0]["tool"] == "calculate"
    assert "4826" in math["C_tool_execution"][0]["output"]

    read = by_name["file_read"]
    assert read["D_full_agent"]["status"] == "finished"
    assert read["B_tool_decision"]["tools_chosen"][0] == "read_file"
    assert "alpha" in read["C_tool_execution"][0]["output"]

    create = by_name["file_create"]
    assert create["D_full_agent"]["status"] == "finished"
    assert create["B_tool_decision"]["tools_chosen"][0] == "write_file"

    multi = by_name["multi_step"]
    assert multi["D_full_agent"]["status"] == "finished"
    assert multi["C_tool_execution"][0]["tool"] == "sum_column_to_file"
