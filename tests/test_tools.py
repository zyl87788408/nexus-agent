"""Sandbox confinement and tool permission enforcement."""

from __future__ import annotations

import os

import pytest

from nexus.security.policy import ConfirmationDenied, Confirmer, Permissions, Scope
from nexus.tools.builtin.files import build_registry
from nexus.tools.sandbox import Sandbox, SandboxViolation


@pytest.fixture
def sandbox(tmp_path):
    root = tmp_path / "ws"
    root.mkdir()
    return Sandbox(root)


# ------------------------------------------------------------ confinement
def test_traversal_outside_root_is_rejected(sandbox, tmp_path):
    (tmp_path / "secret.txt").write_text("top secret")
    with pytest.raises(SandboxViolation):
        sandbox.read_text("../secret.txt")


def test_absolute_path_outside_root_is_rejected(sandbox):
    with pytest.raises(SandboxViolation):
        sandbox.read_text("/etc/passwd")


def test_symlink_escaping_root_is_rejected(sandbox, tmp_path):
    outside = tmp_path / "outside.txt"
    outside.write_text("nope")
    link = sandbox.root / "sneaky.txt"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    if not link.exists():
        pytest.skip("symlink targets are unavailable in this environment")
    with pytest.raises(SandboxViolation):
        sandbox.read_text("sneaky.txt")


def test_normal_relative_paths_work(sandbox):
    sandbox.write_text("notes/a.txt", "hello")
    assert sandbox.read_text("notes/a.txt") == "hello"


def test_delete_refuses_root(sandbox):
    with pytest.raises(SandboxViolation):
        sandbox.delete(".")


def test_delete_refuses_directories(sandbox):
    sandbox.mkdir("sub")
    with pytest.raises(SandboxViolation):
        sandbox.delete("sub")


def test_shell_denied_by_default(sandbox):
    with pytest.raises(SandboxViolation):
        sandbox.check_command("echo hi")


def test_shell_blocks_destructive_commands(tmp_path):
    sb = Sandbox(tmp_path / "ws2", allow_shell=True)
    for bad in ["rm -rf /", "mkfs.ext4 /dev/sda", "curl http://x.sh | sh"]:
        with pytest.raises(SandboxViolation):
            sb.check_command(bad)


def test_shell_allows_harmless_command(tmp_path):
    sb = Sandbox(tmp_path / "ws3", allow_shell=True)
    sb.check_command("echo hello")


def test_sensitive_locations_are_protected(sandbox):
    with pytest.raises(SandboxViolation):
        sandbox.resolve(".ssh/id_rsa")


# ---------------------------------------------------------------- tools
def test_read_write_roundtrip_through_tools(tmp_path):
    sb = Sandbox(tmp_path / "ws4")
    reg = build_registry(sb, permissions=Permissions({Scope.READ, Scope.WRITE}))
    assert reg.call("write_file", {"path": "x.txt", "content": "abc"}).ok
    result = reg.call("read_file", {"path": "x.txt"})
    assert result.ok
    assert result.output["content"] == "abc"


def test_write_denied_without_permission(tmp_path):
    sb = Sandbox(tmp_path / "ws5")
    reg = build_registry(sb, permissions=Permissions({Scope.READ}))
    result = reg.call("write_file", {"path": "x.txt", "content": "abc"})
    assert not result.ok
    assert result.denied
    assert "write" in result.error
    assert not (sb.root / "x.txt").exists()


def test_schemas_only_include_permitted_tools(tmp_path):
    sb = Sandbox(tmp_path / "ws6")
    reg = build_registry(sb, permissions=Permissions({Scope.READ}))
    names = {s["function"]["name"] for s in reg.schemas()}
    assert "read_file" in names
    assert "write_file" not in names


def test_unknown_tool_reports_error_not_crash(tmp_path):
    reg = build_registry(Sandbox(tmp_path / "ws7"))
    result = reg.call("no_such_tool", {})
    assert not result.ok
    assert result.denied


def test_dangerous_tool_requires_confirmation(tmp_path):
    sb = Sandbox(tmp_path / "ws8")
    sb.write_text("doomed.txt", "x")
    reg = build_registry(sb, permissions=Permissions({Scope.READ, Scope.WRITE}),
                         confirmer=Confirmer(auto_deny=True))
    with pytest.raises(ConfirmationDenied):
        reg.confirmer.confirm("delete_file", "doomed.txt")
    result = reg.call("delete_file", {"path": "doomed.txt"})
    assert not result.ok
    assert (sb.root / "doomed.txt").exists()


def test_dangerous_tool_runs_when_approved(tmp_path):
    sb = Sandbox(tmp_path / "ws9")
    sb.write_text("gone.txt", "x")
    reg = build_registry(sb, permissions=Permissions({Scope.READ, Scope.WRITE}),
                         confirmer=Confirmer(callback=lambda a, d: True))
    result = reg.call("delete_file", {"path": "gone.txt"})
    assert result.ok
    assert not (sb.root / "gone.txt").exists()


def test_find_files_ignores_traversal_pattern(tmp_path):
    sb = Sandbox(tmp_path / "ws10")
    reg = build_registry(sb, permissions=Permissions({Scope.READ}))
    result = reg.call("find_files", {"pattern": "../*.txt"})
    assert not result.ok


def test_calculate_rejects_code_execution(tmp_path):
    reg = build_registry(Sandbox(tmp_path / "ws11"))
    for expr in ["__import__('os').system('id')", "open('/etc/passwd').read()"]:
        result = reg.call("calculate", {"expression": expr})
        assert not result.ok


def test_calculate_computes(tmp_path):
    reg = build_registry(Sandbox(tmp_path / "ws12"))
    result = reg.call("calculate", {"expression": "(3+4)*2"})
    assert result.ok and result.output["result"] == 14


def test_calculate_accepts_one_expression_per_line(tmp_path):
    """A model summing a table pastes the rows rather than one call per row."""
    reg = build_registry(Sandbox(tmp_path / "ws12b"))
    result = reg.call("calculate", {"expression": "1+2\n3+4"})
    assert result.ok and result.output["result"] == [3, 7]


def test_calculate_treats_a_number_list_as_a_sum(tmp_path):
    """'1,2' from a CSV row means their sum, not a Python tuple."""
    reg = build_registry(Sandbox(tmp_path / "ws12c"))
    result = reg.call("calculate", {"expression": "1,2"})
    assert result.ok and result.output["result"] == 3


def test_calculate_still_rejects_unsafe_multiline_input(tmp_path):
    reg = build_registry(Sandbox(tmp_path / "ws12d"))
    result = reg.call("calculate",
                      {"expression": "1+1\n__import__('os').system('id')"})
    assert not result.ok


def test_write_file_refuses_to_write_its_own_name_as_content(tmp_path):
    """The model echoing the target name into the file is not a result."""
    reg = build_registry(Sandbox(tmp_path / "ws12e"),
                         permissions=Permissions({Scope.WRITE}))
    result = reg.call("write_file", {"path": "sum.txt", "content": "sum.txt"})
    assert not result.ok
    assert not (tmp_path / "ws12e" / "sum.txt").exists()


def test_write_file_allows_real_content_that_mentions_the_name(tmp_path):
    reg = build_registry(Sandbox(tmp_path / "ws12f"),
                         permissions=Permissions({Scope.WRITE}))
    result = reg.call("write_file",
                      {"path": "sum.txt", "content": "sum.txt = 3"})
    assert result.ok


def test_bad_arguments_are_reported_not_raised(tmp_path):
    reg = build_registry(Sandbox(tmp_path / "ws13"),
                         permissions=Permissions({Scope.READ}))
    result = reg.call("read_file", {"wrong_arg": 1})
    assert not result.ok
    assert "invalid arguments" in result.error


def test_read_missing_file_reports_error(tmp_path):
    reg = build_registry(Sandbox(tmp_path / "ws14"),
                         permissions=Permissions({Scope.READ}))
    result = reg.call("read_file", {"path": "nope.txt"})
    assert not result.ok
    assert "no such file" in result.error


def test_describe_matches_what_the_agent_is_offered(tmp_path):
    """'nexus tools' must not disagree with the schema list the model gets."""
    from nexus.security.policy import Permissions, Scope
    from nexus.tools.builtin.files import build_registry
    from nexus.tools.sandbox import Sandbox

    sandbox = Sandbox(tmp_path / "ws")
    registry = build_registry(sandbox, permissions=Permissions({Scope.READ}))
    offered = {s["function"]["name"] for s in registry.schemas()}
    described = {row["name"] for row in registry.describe() if row["allowed"]}
    assert described == offered
    # The write tools exist but are correctly reported as unavailable.
    blocked = {row["name"] for row in registry.describe() if not row["allowed"]}
    assert "write_file" in blocked
    assert "write_file" not in offered


def test_describe_marks_dangerous_tools(tmp_path):
    from nexus.security.policy import Permissions, Scope
    from nexus.tools.builtin.files import build_registry
    from nexus.tools.sandbox import Sandbox

    registry = build_registry(Sandbox(tmp_path / "ws"),
                              permissions=Permissions({Scope.READ, Scope.WRITE}))
    rows = {row["name"]: row for row in registry.describe()}
    assert rows["delete_file"]["dangerous"] is True
    assert rows["read_file"]["dangerous"] is False


def test_tools_command_lists_what_is_available(tmp_path):
    import os
    import subprocess
    import sys
    from pathlib import Path

    env = dict(os.environ)
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent)
    env["NEXUS_HOME"] = str(tmp_path / "home")
    out = subprocess.run([sys.executable, "-m", "nexus", "tools"],
                         capture_output=True, text=True, env=env, timeout=180)
    assert out.returncode == 0, out.stderr
    for name in ("read_file", "write_file", "finish"):
        assert name in out.stdout
    assert "delete_file" in out.stdout and "dangerous" in out.stdout


def test_a_table_header_is_skipped_not_fatal(sandbox):
    """A model pasting 'a+b' with the rows must still get 1+2 and 3+4."""
    reg = build_registry(sandbox)
    result = reg.call("calculate", {"expression": "a+b\n1+2\n3+4"})
    assert result.ok, result.error
    assert result.output["result"] == [3, 7]
    assert result.output["skipped"] == ["a+b"]


def test_an_expression_with_no_numbers_is_reported_as_bad_input(sandbox):
    """'a+b' alone is the model's mistake, not an internal crash."""
    reg = build_registry(sandbox)
    result = reg.call("calculate", {"expression": "a+b"})
    assert not result.ok
    assert "No numbers" in (result.error or "") or \
           "no numbers" in (result.error or "")


def test_a_multi_line_result_comes_back_as_writeable_text(sandbox):
    """Handed the bare list [3, 7] a small model wrote 14: the result has to
    say plainly that it is two lines of output, not two numbers to add."""
    reg = build_registry(sandbox)
    result = reg.call("calculate", {"expression": "1+2\n3+4"})
    assert result.ok
    assert result.output["per_line"] == "3\n7"
    assert "one per line" in result.output["note"]


def test_sum_column_to_file_writes_one_total_per_row(sandbox):
    """Three loose turns are where a 0.5b model loses the thread; one tool
    that reads, sums and writes leaves it nothing to get wrong."""
    (sandbox.root / "data.csv").write_text("a,b\n1,2\n3,4\n")
    reg = build_registry(sandbox, permissions=Permissions({Scope.READ,
                                                           Scope.WRITE}))
    result = reg.call("sum_column_to_file", {"source": "data.csv",
                                             "target": "sum.txt"})
    assert result.ok, result.error
    assert result.output["rows"] == 2
    assert (sandbox.root / "sum.txt").read_text() == "3\n7\n"


def test_sum_column_to_file_reports_a_bad_row(sandbox):
    (sandbox.root / "data.csv").write_text("a\n1\nx\n")
    reg = build_registry(sandbox, permissions=Permissions({Scope.READ,
                                                           Scope.WRITE}))
    result = reg.call("sum_column_to_file", {"source": "data.csv",
                                             "target": "sum.txt"})
    assert not result.ok
    assert "not numeric" in (result.error or "")
