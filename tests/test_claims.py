"""A completion claim is worth exactly what the filesystem says it is."""

from __future__ import annotations

import pytest

from nexus.runtime.claims import claimed_creations, false_claims
from nexus.tools.sandbox import Sandbox


@pytest.fixture
def sandbox(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return Sandbox(root)


# ------------------------------------------------------------- extraction
@pytest.mark.parametrize("summary, expected", [
    ('The file "notes.txt" has been created successfully.', ["notes.txt"]),
    ("I created notes.txt for you.", ["notes.txt"]),
    ("Created out.txt. Done.", ["out.txt"]),
    ("I saved report.md and notes.txt.", ["report.md", "notes.txt"]),
    ("Wrote data/code.py to disk.", ["data/code.py"]),
    ("Done.", []),
    ("The answer is 391. Nothing was written.", []),
    ("There is no file to make.", []),
])
def test_only_concrete_creation_claims_are_extracted(summary, expected):
    assert [c.path for c in claimed_creations(summary)] == expected


def test_a_dot_in_a_filename_is_not_a_sentence_break():
    """Splitting on every dot would turn notes.txt into 'notes'."""
    claims = claimed_creations("I created notes.txt.")
    assert [c.path for c in claims] == ["notes.txt"]


def test_decimal_numbers_are_not_file_claims():
    assert claimed_creations("The file is 3.5 MB and was saved.") == []


# --------------------------------------------------------------- verdicts
def test_a_missing_file_makes_the_claim_false(sandbox):
    claims = false_claims("Created notes.txt successfully.", sandbox)
    assert [c.path for c in claims] == ["notes.txt"]


def test_an_existing_file_makes_the_claim_true(sandbox):
    (sandbox.root / "notes.txt").write_text("hi")
    assert false_claims("Created notes.txt successfully.", sandbox) == []


def test_an_escape_attempt_is_a_false_claim(sandbox):
    """A path outside the sandbox cannot have been created by this task."""
    claims = false_claims("Created ../outside.txt successfully.", sandbox)
    assert [c.path for c in claims] == ["../outside.txt"]


def test_claims_without_a_path_are_ignored(sandbox):
    """Prose is not evidence; only named files can be checked."""
    assert false_claims("I did as much as I could.", sandbox) == []


def test_creation_in_a_subdirectory_is_checked_there(sandbox):
    (sandbox.root / "sub").mkdir()
    (sandbox.root / "sub" / "a.txt").write_text("x")
    assert false_claims("Created sub/a.txt.", sandbox) == []
    assert false_claims("Created sub/b.txt.", sandbox)


# ------------------------------------------------- wiring into the agent loop
def _loop(tmp_path, replies):
    from nexus.model.adapter import ChatReply, ToolCall
    from nexus.runtime.agent_loop import AgentLoop, STOP_ERROR, STOP_FINISHED
    from nexus.security.policy import Permissions, Scope
    from nexus.tools.builtin.files import build_registry

    class Scripted:
        name = "stub"
        model = "stub-1"

        def __init__(self):
            self.queue = list(replies)

        def available(self):
            return True

        def list_models(self):
            return []

        def supports_tools(self, model):
            return True

        def unload(self, model):
            return None

        def chat(self, messages, *, tools=None, temperature=None, max_tokens=None):
            return self.queue.pop(0)

    sandbox = Sandbox(tmp_path / "ws")
    registry = build_registry(sandbox, permissions=Permissions({Scope.READ,
                                                               Scope.WRITE}))
    return AgentLoop(Scripted(), registry), sandbox, STOP_ERROR, STOP_FINISHED


def test_a_finish_that_lies_about_a_file_fails_the_task(tmp_path):
    from nexus.model.adapter import ChatReply, ToolCall

    loop, sandbox, STOP_ERROR, _ = _loop(tmp_path, [
        ChatReply(tool_calls=[ToolCall("make_dir", {"path": "notes"})]),
        ChatReply(tool_calls=[ToolCall("finish", {
            "summary": 'The file "notes.txt" has been created successfully.'})]),
        ChatReply(tool_calls=[ToolCall("finish", {
            "summary": 'The file "notes.txt" has been created successfully.'})]),
        ChatReply(tool_calls=[ToolCall("finish", {
            "summary": 'The file "notes.txt" has been created successfully.'})]),
    ])
    result = loop.run("create notes.txt")
    assert result.status == STOP_ERROR
    assert not result.completed
    assert "notes.txt" in result.error


def test_a_rejected_finish_can_be_recovered_with_a_real_write(tmp_path):
    """The lie is refused, the model is told to actually write, and it does."""
    from nexus.model.adapter import ChatReply, ToolCall

    loop, sandbox, _, STOP_FINISHED = _loop(tmp_path, [
        ChatReply(tool_calls=[ToolCall("make_dir", {"path": "notes"})]),
        ChatReply(tool_calls=[ToolCall("finish", {
            "summary": "Created notes.txt."})]),
        ChatReply(tool_calls=[ToolCall("write_file", {
            "path": "notes.txt", "content": "hi"})]),
        ChatReply(tool_calls=[ToolCall("finish", {
            "summary": "Created notes.txt."})]),
    ])
    result = loop.run("create notes.txt")
    assert result.status == STOP_FINISHED
    assert (sandbox.root / "notes.txt").is_file()


def test_a_finish_backed_by_a_real_file_succeeds(tmp_path):
    from nexus.model.adapter import ChatReply, ToolCall

    loop, sandbox, _, STOP_FINISHED = _loop(tmp_path, [
        ChatReply(tool_calls=[ToolCall("write_file", {"path": "notes.txt",
                                                      "content": "hi"})]),
        ChatReply(tool_calls=[ToolCall("finish", {
            "summary": "Created notes.txt."})]),
    ])
    result = loop.run("create notes.txt")
    assert result.status == STOP_FINISHED
    assert result.completed


def test_prose_that_lies_about_a_file_also_fails(tmp_path):
    from nexus.model.adapter import ChatReply, ToolCall

    lie = ChatReply(content="I created notes.txt with the content you asked for.")
    loop, _sandbox, STOP_ERROR, _ = _loop(tmp_path, [
        ChatReply(tool_calls=[ToolCall("make_dir", {"path": "notes"})]),
        lie, lie, lie,
    ])
    result = loop.run("create notes.txt")
    assert result.status == STOP_ERROR
    assert "notes.txt" in result.error


def test_chinese_claim_is_checked_too(tmp_path):
    """The interface is Chinese, so the check must read Chinese.

    A summary of "报告已成功创建，文件名为 report.txt" asserted a file that
    did not exist and was reported finished, because the creation words were
    matched with \b and only English words were listed.
    """
    from nexus.runtime.claims import claimed_creations

    claims = claimed_creations('报告已成功创建，文件名为 "report.txt"。')
    assert [c.path for c in claims] == ["report.txt"]

    for summary in ["已写入 report.txt", "保存到 report.txt 完成",
                    "report.txt 已生成"]:
        assert [c.path for c in claimed_creations(summary)] == ["report.txt"]


def test_chinese_prose_without_a_file_is_not_a_claim():
    from nexus.runtime.claims import claimed_creations

    assert claimed_creations("已创建目录，任务完成。") == []
    assert claimed_creations("这里没有任何文件。") == []


def test_chinese_lie_about_a_file_fails_the_task(tmp_path):
    from nexus.model.adapter import ChatReply, ToolCall

    lie = ChatReply(content='报告已成功创建，文件名为 "report.txt"。')
    loop, _sandbox, STOP_ERROR, _ = _loop(tmp_path, [
        ChatReply(tool_calls=[ToolCall("make_dir", {"path": "notes"})]),
        lie, lie, lie,
    ])
    result = loop.run("在工作区创建 report.txt")
    assert result.status == STOP_ERROR
    assert "report.txt" in result.error


def test_a_directory_named_like_a_file_is_not_a_written_file(tmp_path):
    """make_dir("report.txt") + "created report.txt" is not a created file.

    The claim check used exists(), so an empty directory with the claimed
    name satisfied it and the task was reported finished with no file.
    """
    from nexus.runtime.claims import false_claims
    from nexus.tools.sandbox import Sandbox

    sandbox = Sandbox(tmp_path)
    (tmp_path / "report.txt").mkdir()
    claims = false_claims('报告 "report.txt" 已经成功创建。', sandbox)
    assert [c.path for c in claims] == ["report.txt"]

    (tmp_path / "real.txt").write_text("content", encoding="utf-8")
    assert false_claims('报告 "real.txt" 已经成功创建。', sandbox) == []


# ------------------------------------------------ deliverables named by the goal
def test_goal_artifacts_reads_the_output_file_of_a_chinese_goal():
    from nexus.runtime.claims import goal_artifacts

    goal = "读取 data.csv，把每行两个数相加，结果每行一个写入 sum.txt"
    assert goal_artifacts(goal) == ["sum.txt"]


def test_goal_artifacts_ignores_files_that_are_only_read():
    from nexus.runtime.claims import goal_artifacts

    assert goal_artifacts("sum the numbers in data.csv") == []
    assert goal_artifacts("读取 data.csv 并统计行数") == []


def test_goal_artifacts_handles_english_write_verbs():
    from nexus.runtime.claims import goal_artifacts

    assert goal_artifacts("read input.csv and write totals.txt") == ["totals.txt"]
    assert goal_artifacts("sum numbers in data.csv, save to out.csv") == ["out.csv"]


def test_a_filename_is_not_split_at_its_dot():
    """Cutting at '.' turned every 'sum.txt' into the fragment 'sum'."""
    from nexus.runtime.claims import goal_artifacts

    assert goal_artifacts("计算后写入 out.txt") == ["out.txt"]


def test_missing_deliverable_is_detected(tmp_path):
    from nexus.runtime.claims import missing_artifacts

    sandbox = Sandbox(tmp_path / "ws")
    goal = "把结果写入 sum.txt"
    assert missing_artifacts(goal, sandbox) == ["sum.txt"]
    (tmp_path / "ws" / "sum.txt").write_text("3\n7\n")
    assert missing_artifacts(goal, sandbox) == []


def test_a_finish_that_never_wrote_the_goal_file_is_not_completion(tmp_path):
    """Reading and calculating is not the deliverable: the goal named a file."""
    from nexus.model.adapter import ChatReply, ToolCall

    replies = [
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "data.csv"})]),
        ChatReply(tool_calls=[ToolCall("calculate", {"expression": "1+2"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "done"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "done again"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "still not done"})]),
    ]
    loop, sandbox, stop_error, stop_finished = _loop(tmp_path, replies)
    (tmp_path / "ws" / "data.csv").write_text("1,2\n")

    result = loop.run("读取 data.csv，把结果写入 sum.txt")
    assert result.status == stop_error
    assert "sum.txt" in (result.error or "")


def test_writing_the_goal_file_still_finishes(tmp_path):
    from nexus.model.adapter import ChatReply, ToolCall

    replies = [
        ChatReply(tool_calls=[ToolCall("read_file", {"path": "data.csv"})]),
        ChatReply(tool_calls=[ToolCall("write_file", {"path": "sum.txt",
                                                     "content": "3\n"})]),
        ChatReply(tool_calls=[ToolCall("finish", {"summary": "写入完成"})]),
    ]
    loop, sandbox, _, stop_finished = _loop(tmp_path, replies)
    (tmp_path / "ws" / "data.csv").write_text("1,2\n")

    result = loop.run("读取 data.csv，把结果写入 sum.txt")
    assert result.status == stop_finished
    assert (tmp_path / "ws" / "sum.txt").read_text() == "3\n"
