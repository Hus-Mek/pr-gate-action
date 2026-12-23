"""Find added comments that excuse a temporary fix or silence a check without saying why."""

import re
from pathlib import PurePosixPath
from typing import NamedTuple

STRINGS = r"""^(?:"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`|[^"'`])*?"""
HASH_RE = re.compile(STRINGS + r"(?P<comment>(?:^|(?<=\s))#.*)$")
SLASH_RE = re.compile(r"^\s*(?P<star>\*.*)$|" + STRINGS + r"(?P<comment>(?<!:)//.*|/\*.*)$")
COMMENT_RES = {
    **dict.fromkeys((".py", ".sh", ".ps1"), HASH_RE),
    **dict.fromkeys((".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go"), SLASH_RE),
}
TEMPORARY_RE = re.compile(
    r"\b(?:TODO|FIXME|HACK|XXX)\b|(?i:\b(?:for now|work-?\s?around|quick fix|stopgap"
    r"|temporary (?:fix|hack|solution|measure|patch|code|change|until)"
    r"|temporarily (?:disabl|skip|hard-?cod|comment|remov|bypass|allow)\w*)\b)")
LINK_RE = re.compile(r"#\d+|https?://|\b[A-Z]{2,}-\d+|\bADR \d+")
SUPPRESSION_RE = re.compile(
    r"noqa(?::\s*[A-Z]+\d+(?:[,\s]+[A-Z]+\d+)*)?|type:\s*ignore(?:\[[^\]]*\])?|pylint:\s*disable=[\w,-]+"
    r"|eslint-disable(?:-next-line|-line)?(?:\s+[\w@/-]+(?:\s*,\s*[\w@/-]+)*)?|@ts-(?:ignore|expect-error|nocheck)")
WORD_RE = re.compile(r"[^\W\d_]{2,}")
HUNK_RE = re.compile(r"@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
MIN_REASON_WORDS = 2
MESSAGES = {
    "temporary-fix": "temporary fix without an issue link. Fix the cause, or link the issue that removes it.",
    "suppression": "check silenced without a reason. Fix the code, or say why the check is wrong here.",
}


class Shortcut(NamedTuple):
    path: str
    line: int
    rule: str


def added_lines(diff: str) -> list[tuple[str, int, str]]:
    """(path, line number, text) for each added line of a `git diff -U0`."""
    found, path, number, left = [], "", 0, 0
    for line in diff.split("\n"):
        if left and line[:1] in "+-":
            left -= 1
            if line[0] == "+":
                found.append((path, number, line[1:]))
                number += 1
        elif line.startswith("+++ "):
            path = line[4:].rstrip("\t").strip('"').removeprefix("b/")
        elif match := HUNK_RE.match(line):
            old, start, new = match.groups()
            number, left = int(start), int(old or 1) + int(new or 1)
    return found


def comment_in(path: str, text: str) -> str:
    pattern = None if path.endswith(".min.js") else COMMENT_RES.get(PurePosixPath(path).suffix)
    match = pattern.match(text) if pattern else None
    return next((g for g in match.groups() if g), "") if match else ""


def broken_rules(comment: str) -> list[str]:
    reason, suppressions = SUPPRESSION_RE.subn("", comment)
    checks = {
        "temporary-fix": TEMPORARY_RE.search(comment) and not LINK_RE.search(comment),
        "suppression": suppressions and len(WORD_RE.findall(reason)) < MIN_REASON_WORDS,
    }
    return [rule for rule, broken in checks.items() if broken]


def find_shortcuts(lines: list[tuple[str, int, str]]) -> list[Shortcut]:
    return [Shortcut(path, n, rule) for path, n, text in lines for rule in broken_rules(comment_in(path, text))]
