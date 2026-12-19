"""The tools the agent can actually use.

Constraints that shaped this set:

* Small models emit malformed arguments, so every handler validates its input
  and reports a clear error instead of raising.
* The set is deliberately small. A 0.5B model cannot reliably choose between
  thirty tools; five that always work beat thirty that sometimes do.
"""

from __future__ import annotations

import os

import ast
import fnmatch
import json
import re
from pathlib import Path
from typing import Any

from nexus.security.policy import Scope
from nexus.tools.registry import ToolRegistry, ToolSpec
from nexus.tools.sandbox import Sandbox, SandboxViolation

MAX_READ_CHARS = 60_000


# --------------------------------------------------------------- handlers
def _list_dir(sandbox: Sandbox, path: str = ".") -> dict[str, Any]:
    entries = sandbox.list_dir(path or ".")
    return {
        "path": path or ".",
        "count": len(entries),
        "entries": entries[:200],
        "truncated": len(entries) > 200,
    }


def _read_file(sandbox: Sandbox, path: str) -> dict[str, Any]:
    if not path:
        raise ValueError("path is required")
    text = sandbox.read_text(path)
    truncated = len(text) > MAX_READ_CHARS
    return {
        "path": path,
        "chars": len(text),
        "truncated": truncated,
        "content": text[:MAX_READ_CHARS],
    }


def _write_file(sandbox: Sandbox, path: str, content: str = "",
                append: bool = False) -> dict[str, Any]:
    if not path:
        raise ValueError("path is required")
    if not isinstance(content, str):
        content = str(content)
    # The classic small-model failure: it echoes the target name into the file
    # ("sum.txt" containing "sum.txt") and moves on. The write succeeds, so
    # without this check the task is reported done with useless content.
    target = Path(path).name
    if content.strip() and content.strip() in {path.strip(), target}:
        raise ValueError(
            f"refusing to write {path!r}: the content is just the file name. "
            "Write the actual computed result as the content."
        )
    written = sandbox.write_text(path, content, append=bool(append))
    return {"path": str(written.relative_to(sandbox.root)),
            "bytes": len(content.encode("utf-8")),
            "append": bool(append)}


def _sum_rows_to_file(sandbox: Sandbox, source: str, target: str, *,
                      has_header: bool = True) -> dict[str, Any]:
    """Sum each row of a table and write one result per line.

    A 0.5b model reads the file, computes and writes correctly when each step
    is right, but across three turns it loses the thread: it writes the row
    total instead of the rows, or emits a call as text. One deterministic tool
    removes the turns it can get wrong.
    """
    raw = sandbox.read_text(source)
    lines = [ln for ln in raw.splitlines() if ln.strip()]
    if has_header and lines:
        lines = lines[1:]
    if not lines:
        raise ValueError(f"{source} has no data rows")
    totals: list[str] = []
    for number, line in enumerate(lines, start=1):
        cells = [c.strip() for c in line.replace(";", ",").split(",") if c.strip()]
        try:
            values = [float(c) for c in cells]
        except ValueError as exc:
            raise ValueError(
                f"{source} row {number} is not numeric: {line!r}") from exc
        total = sum(values)
        totals.append(f"{total:g}")
    content = "\n".join(totals) + "\n"
    written = sandbox.write_text(target, content)
    return {"source": source, "target": str(written.relative_to(sandbox.root)),
            "rows": len(totals), "content": content,
            "message": f"wrote {len(totals)} totals to {target}"}


def _make_dir(sandbox: Sandbox, path: str) -> dict[str, Any]:
    if not path:
        raise ValueError("path is required")
    made = sandbox.mkdir(path)
    return {"path": str(made.relative_to(sandbox.root)), "created": True}


def _delete_file(sandbox: Sandbox, path: str) -> dict[str, Any]:
    if not path:
        raise ValueError("path is required")
    gone = sandbox.delete(path)
    return {"path": path, "deleted": gone}


def _find_files(sandbox: Sandbox, pattern: str = "*", path: str = ".") -> dict[str, Any]:
    """Glob inside the sandbox; refuses patterns that try to climb out."""
    if not pattern or ".." in pattern:
        raise ValueError("pattern must not contain '..'")
    base = sandbox.resolve(path or ".")
    if not base.is_dir():
        raise NotADirectoryError(f"not a directory: {path}")
    matches = []
    for item in base.rglob("*"):
        if item.is_file() and fnmatch.fnmatch(item.name, pattern):
            try:
                matches.append(str(item.relative_to(sandbox.root)))
            except ValueError:
                continue  # symlink pointing outside: ignore it
        if len(matches) >= 500:
            break
    return {"pattern": pattern, "count": len(matches), "files": matches}


_ALLOWED_NODES = {
    "Expression", "BinOp", "UnaryOp", "Constant", "Name", "Load",
    "Add", "Sub", "Mult", "Div", "FloorDiv", "Mod", "Pow", "USub", "UAdd",
    "Compare", "Eq", "NotEq", "Lt", "LtE", "Gt", "GtE",
    "BoolOp", "And", "Or", "Not", "IfExp", "Call",
    "List", "Tuple", "Dict", "Subscript", "Slice",
}


def _calculate(expression: str = "", **_: Any) -> dict[str, Any]:
    """Arithmetic with no builtins, no imports and no attribute access.

    Accepts several expressions at once, separated by newlines or semicolons,
    because a model asked to sum a table tends to paste the rows in that shape
    ("1+2\n3+4") rather than call the tool once per row. A line made only of
    numbers separated by commas is added up as well: "1,2" means the sum of the
    row, which is what a summing task expects, not a Python tuple.
    """
    if not expression:
        raise ValueError("expression is required")
    parts = [p.strip() for p in re.split(r"[\n;]+", expression) if p.strip()]
    if not parts:
        raise ValueError("expression is required")

    results: list[Any] = []
    skipped: list[str] = []
    for part in parts:
        row = [p.strip() for p in part.split(",") if p.strip()]
        if len(row) > 1 and all(_is_number_text(p) for p in row):
            results.append(sum(float(p) if "." in p else int(p) for p in row))
            continue
        if _is_header(part):
            # A table pasted with its header ("a b" / "a+b") is not arithmetic,
            # but rejecting the whole call makes the model stall or give up.
            # Only bare column names are skipped: anything with a call, an
            # attribute or a quote still goes through validation and fails.
            skipped.append(part)
            continue
        results.append(_evaluate(part))

    if not results:
        raise ValueError(f"no numbers to compute in {expression!r}")
    result = results[0] if len(results) == 1 else results
    output: dict[str, Any] = {"expression": expression, "result": result}
    if len(results) > 1:
        # Spell out the per-line results. Handed the bare list [3, 7], a small
        # model added the two numbers and wrote 14; the same values as a
        # labelled line-per-result block were copied correctly.
        output["per_line"] = "\n".join(str(r) for r in results)
        output["note"] = (f"{len(results)} results, one per input line; "
                          "write them one per line, do not add them together")
    if skipped:
        output["skipped"] = skipped
    return output


_HEADER_NAMES = re.compile(r"^[A-Za-z_][A-Za-z0-9_ ]*$")


def _is_header(text: str) -> bool:
    """A table header: column names only, with no digits or operators.

    Deliberately narrow. "a+b" is a header because both sides are bare names;
    "__import__('os')" and "x.__class__" are not, and must reach validation so
    they are rejected rather than silently dropped.
    """
    compact = text.strip()
    if not compact or any(ch.isdigit() for ch in compact):
        return False
    for piece in compact.replace("+", " ").replace("|", " ").split():
        if not _HEADER_NAMES.match(piece):
            return False
    return True


def _is_number_text(text: str) -> bool:
    try:
        float(text)
        return True
    except ValueError:
        return False


def _evaluate(expression: str) -> Any:
    try:
        tree = ast.parse(expression, mode="eval")
    except SyntaxError as exc:
        raise ValueError(f"not a valid expression: {exc.msg}") from exc
    for node in ast.walk(tree):
        if type(node).__name__ not in _ALLOWED_NODES:
            raise ValueError(
                f"expression uses disallowed construct {type(node).__name__}"
            )
    try:
        return eval(compile(tree, "<calc>", "eval"), {"__builtins__": {}}, {})
    except NameError as exc:
        # A column header reached the calculator ("a+b"): report it as invalid
        # input rather than leaking an interpreter error the caller can only
        # treat as an internal bug.
        name = getattr(exc, "name", "") or "that name"
        raise ValueError(f"not a number: {name}") from exc


def _finish(sandbox: Sandbox, summary: str = "", **_: Any) -> dict[str, Any]:
    """Signals that the agent considers the task done.

    This only states intent. The runtime checks any claim that a named file
    was created against the filesystem and fails the task if the file is not
    there, so "created successfully" cannot stand on its own.
    """
    return {"finished": True, "summary": str(summary).strip()}


# ---------------------------------------------------------------- registry
def build_registry(
    sandbox: Sandbox,
    *,
    permissions=None,
    confirmer=None,
    audit=None,
    shell_enabled: bool = False,
) -> ToolRegistry:
    reg = ToolRegistry(sandbox, permissions=permissions, confirmer=confirmer,
                       audit=audit)

    reg.register(ToolSpec(
        name="list_dir",
        description="List the files and folders inside a directory. "
                    "Use '.' for the workspace root.",
        scope=Scope.READ,
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string",
                                    "description": "Directory path relative to the workspace"}},
            "required": [],
        },
        handler=lambda path=".": _list_dir(sandbox, path),
    ))

    reg.register(ToolSpec(
        name="read_file",
        description="Read a UTF-8 text file and return its contents.",
        scope=Scope.READ,
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        handler=lambda path: _read_file(sandbox, path),
    ))

    reg.register(ToolSpec(
        name="write_file",
        description=(
            "Create or overwrite a text file. 'content' must be the data to "
            "store, never the file name. Set append=true to add to the end."
        ),
        scope=Scope.WRITE,
        parameters={
            "type": "object",
            "properties": {
                "path": {"type": "string"},
                "content": {"type": "string"},
                "append": {"type": "boolean"},
            },
            "required": ["path", "content"],
        },
        handler=lambda path, content="", append=False: _write_file(
            sandbox, path, content, append),
    ))

    reg.register(ToolSpec(
        name="make_dir",
        description="Create a directory (and any missing parents).",
        scope=Scope.WRITE,
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        handler=lambda path: _make_dir(sandbox, path),
    ))

    reg.register(ToolSpec(
        name="delete_file",
        description="Delete a single file. Directories cannot be deleted.",
        scope=Scope.WRITE,
        dangerous=True,
        parameters={
            "type": "object",
            "properties": {"path": {"type": "string"}},
            "required": ["path"],
        },
        handler=lambda path: _delete_file(sandbox, path),
    ))

    reg.register(ToolSpec(
        name="find_files",
        description="Find files by name pattern, e.g. '*.txt'.",
        scope=Scope.READ,
        parameters={
            "type": "object",
            "properties": {
                "pattern": {"type": "string"},
                "path": {"type": "string"},
            },
            "required": ["pattern"],
        },
        handler=lambda pattern="*", path=".": _find_files(sandbox, pattern, path),
    ))

    reg.register(ToolSpec(
        name="calculate",
        description=(
            "Evaluate arithmetic, e.g. '(3+4)*2'. For a table, pass one "
            "expression per line ('1+2\\n3+4') and you get one result per "
            "line ('per_line' gives the exact text to write); '1,2' adds the "
            "row to 3."
        ),
        scope=Scope.COMPUTE,
        always_allowed=True,
        parameters={
            "type": "object",
            "properties": {"expression": {"type": "string"}},
            "required": ["expression"],
        },
        handler=lambda expression: _calculate(expression),
    ))

    reg.register(ToolSpec(
        name="sum_column_to_file",
        description=(
            "Read a CSV/table file, add the numbers on each data row, and write "
            "one total per line to an output file - in a single call. Skips a "
            "header row such as 'a,b'. Use this instead of reading, calculating "
            "and writing by hand whenever the task asks for per-row sums."
        ),
        scope=Scope.WRITE,
        parameters={
            "type": "object",
            "properties": {
                "source": {"type": "string",
                           "description": "input file, e.g. data.csv"},
                "target": {"type": "string",
                           "description": "output file, e.g. sum.txt"},
                "has_header": {"type": "boolean",
                               "description": "first row is column names"},
            },
            "required": ["source", "target"],
        },
        handler=lambda source, target, has_header=True: _sum_rows_to_file(
            sandbox, source, target, has_header=has_header),
    ))

    reg.register(ToolSpec(
        name="finish",
        description="Call this when the task is complete, with a short summary "
                    "of what you did.",
        scope=Scope.COMPUTE,
        always_allowed=True,
        parameters={
            "type": "object",
            "properties": {"summary": {"type": "string"}},
            "required": ["summary"],
        },
        handler=lambda summary="": _finish(sandbox, summary),
    ))

    if shell_enabled:
        reg.register(ToolSpec(
            name="run_shell",
            description="Run a shell command inside the workspace. "
                        "Use sparingly; prefer the file tools.",
            scope=Scope.SHELL,
            dangerous=True,
            parameters={
                "type": "object",
                "properties": {"command": {"type": "string"}},
                "required": ["command"],
            },
            handler=lambda command: _run_shell(sandbox, command),
        ))

    return reg


def _decode_output(data: bytes) -> str:
    """Best effort across the encodings a command's output can actually be in.

    Windows console programs emit the OEM code page (cp936 for Chinese), POSIX
    tools emit UTF-8, and some emit raw bytes. Guessing one and failing is
    worse than trying the likely ones and never raising.
    """
    if not data:
        return ""
    for encoding in ("utf-8", "gbk", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _run_shell(sandbox: Sandbox, command: str) -> dict[str, Any]:
    import subprocess

    from nexus.core import net_guard

    if not command:
        raise ValueError("command is required")
    sandbox.check_command(command)
    # Windows has no /bin/sh; cmd.exe is the equivalent there. The deny-list
    # screening above covers both syntaxes.
    if os.name == "nt":
        argv = [os.environ.get("COMSPEC", "cmd.exe"), "/c", command]
    else:
        argv = ["/bin/sh", "-c", command]
    if net_guard.policy().offline:
        # A subprocess inherits this process's sockets but not its guard, so
        # an unisolated command could reach the internet and quietly break
        # the offline promise. Run it in a network namespace instead, or not
        # at all when the platform cannot provide one.
        argv = net_guard.shell_isolation_prefix() + argv
    proc = subprocess.run(
        argv, cwd=sandbox.root, capture_output=True, timeout=60,
    )
    # Decode explicitly. text=True would use the locale codec: GBK on a
    # Chinese Windows, which raises on a UTF-8 byte sequence and would turn a
    # successful command into a UnicodeDecodeError the user cannot act on.
    return {"returncode": proc.returncode,
            "stdout": _decode_output(proc.stdout)[:8000],
            "stderr": _decode_output(proc.stderr)[:4000]}
