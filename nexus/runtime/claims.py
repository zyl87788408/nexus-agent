"""Check a completion claim against what is actually on disk.

Small models announce success whether or not anything happened: "the file
has been created successfully" reads perfectly while the file does not
exist. Reporting that as a finished task is the worst failure mode this
agent can have, because the user has no reason to look again.

The check is deliberately narrow. It only inspects sentences that assert
creation (created / wrote / saved / generated) about a concrete path, and
it only trusts the filesystem. A summary that describes the work without
naming a file is left alone: prose is not evidence either way.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Words that turn a mention of a file into a claim that it now exists.
_CREATION_WORDS = re.compile(
    r"\b(creat\w*|wrote|written|writ\w*|saved|saving|generated|"
    r"made|writes?|appended)\b",
    re.IGNORECASE,
)

# Chinese has no word boundaries, so the same words are listed without \b.
# Without this the check silently passed every Chinese summary, which is the
# language the interface is written in: "报告已成功创建，文件名为
# report.txt" claimed a file that was never written and was reported finished.
_CREATION_WORDS_CJK = re.compile(
    r"(创建|建立|新建|生成|写入|写了|保存|存到|存为|存储|输出到|已写好)"
)

# A path-like token: has a dot in the last segment, and no spaces.
_PATHLIKE = re.compile(r"[A-Za-z0-9_./\\-]*[A-Za-z0-9_-]\.[A-Za-z0-9]{1,8}\b")

# Split only where a sentence really ends: punctuation followed by space or
# end of text. Splitting at every dot would cut "notes.txt" in half.
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?。！？])\s+|\n+")


@dataclass(frozen=True)
class Claim:
    path: str
    sentence: str


_QUOTE = chr(34)
_LEAD = _QUOTE + "'`([{<"
_TAIL = ".,;:!?)]}>'`" + _QUOTE


def _clean(raw: str) -> str:
    """Trim quoting and punctuation without eating a leading '.' or '/'."""
    path = raw.lstrip(_LEAD)
    while path and path[-1] in _TAIL:
        path = path[:-1]
    return path


def _sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENTENCE_SPLIT.split(text) if s.strip()]


def claimed_creations(summary: str) -> list[Claim]:
    """Sentences that say a named file was created or written."""
    found: list[Claim] = []
    seen: set[str] = set()
    for sentence in _sentences(summary or ""):
        if not (_CREATION_WORDS.search(sentence)
                or _CREATION_WORDS_CJK.search(sentence)):
            continue
        for raw in _PATHLIKE.findall(sentence):
            path = _clean(raw)
            if not path or path in seen:
                continue
            # Version numbers and decimals are not files.
            if re.fullmatch(r"[\d.]+", path) or path.endswith((".0", ".5")):
                continue
            seen.add(path)
            found.append(Claim(path=path, sentence=sentence))
    return found


def false_claims(summary: str, sandbox) -> list[Claim]:
    """Claims of creation that the sandbox does not back up.

    Anything unreadable counts as false: a path that escapes the sandbox or
    that cannot be resolved is certainly not a file this task created.

    A claim is about a *file*, so a directory with the claimed name is not
    evidence either. A model that called make_dir("report.txt") and then said
    it had written report.txt left an empty directory behind, and a bare
    exists() check accepted that as success.
    """
    false: list[Claim] = []
    for claim in claimed_creations(summary):
        try:
            target = sandbox.resolve(claim.path)
        except Exception:
            false.append(claim)
            continue
        try:
            backed = target.is_file()
        except OSError:
            backed = False
        if not backed:
            false.append(claim)
    return false


def explain_false_claims(claims: list[Claim]) -> str:
    names = ", ".join(dict.fromkeys(c.path for c in claims))
    return (f"the task claimed to create {names}, but it does not exist in the "
            "workspace; the goal was not achieved")


# ------------------------------------------------------ what the goal demands
# A goal such as "把结果写入 sum.txt" names a file the task must produce. The
# summary check above cannot help there: a small model often finishes with a
# summary that never mentions the file at all ("计算完成"), so nothing is
# claimed and nothing is checked - the task is reported finished while the
# deliverable is missing. The goal is the contract, so it is read directly.
_WRITE_WORDS = re.compile(
    r"\b(write|writes|written|save|saves|saved|create|creates|created|"
    r"generate|generates|generated|output|store|append)\b",
    re.IGNORECASE,
)
_WRITE_WORDS_CJK = re.compile(
    r"(写入|写到|写进|保存到|保存为|存为|存储到|输出到|创建|新建|生成)"
)
# Only write-clauses matter: "读取 data.csv" names an input, not a deliverable.
_READ_WORDS = re.compile(r"\b(read|reads|load|loads|open|opens)\b", re.IGNORECASE)
_READ_WORDS_CJK = re.compile(r"(读取|读出|读入|打开|加载)")

# A clause ends at a comma or sentence mark, which keeps "读取 a.csv，写入 b.txt"
# from attributing both paths to the write verb. A '.' only ends a clause when
# whitespace or end-of-string follows: inside "sum.txt" it separates the name
# from the extension, and splitting there cut every filename in half.
_CLAUSE_SPLIT = re.compile(r"(?<=[.!?,;])\s+|(?<=[。！？，；、])|\n+")


def goal_artifacts(goal: str) -> list[str]:
    """Files the goal asks to be written, ignoring the ones it only reads."""
    wanted: list[str] = []
    seen: set[str] = set()
    for clause in _CLAUSE_SPLIT.split(goal or ""):
        if not clause.strip():
            continue
        writes = (_WRITE_WORDS.search(clause)
                  or _WRITE_WORDS_CJK.search(clause))
        if not writes:
            continue
        if (_READ_WORDS.search(clause) or _READ_WORDS_CJK.search(clause)):
            # "读取 a.csv 并写入 b.txt" puts both in one clause; the read verb
            # names the source, so only take paths that follow the write verb.
            start = writes.start()
            clause = clause[start:]
        for raw in _PATHLIKE.findall(clause):
            path = _clean(raw)
            if not path or path in seen:
                continue
            if re.fullmatch(r"[\d.]+", path) or path.endswith((".0", ".5")):
                continue
            seen.add(path)
            wanted.append(path)
    return wanted


def missing_artifacts(goal: str, sandbox) -> list[str]:
    """Deliverables named by the goal that are not on disk."""
    missing: list[str] = []
    for path in goal_artifacts(goal):
        try:
            target = sandbox.resolve(path)
            present = target.is_file()
        except Exception:
            present = False
        if not present:
            missing.append(path)
    return missing
