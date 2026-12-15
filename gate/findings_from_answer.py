"""Read a pr-gate review answer (Claude stream-json or OpenRouter plain text) as findings.

The Claude action path's later steps read findings.json written by the agent's Write tool. The
OpenRouter path (Claude Code CLI) asks for the same JSON list in the final answer, so this turns
that answer into the same file.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

SEVERITIES = {"blocking", "non-blocking"}
LABELS = {
    "blocking": "issue (blocking):",
    "non-blocking": "suggestion (non-blocking):",
}
FENCE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)


def _valid(items) -> bool:
    if not isinstance(items, list):
        return False
    for finding in items:
        if not isinstance(finding, dict):
            return False
        if not isinstance(finding.get("path"), str) or not finding["path"].strip():
            return False
        line = finding.get("line")
        if isinstance(line, bool) or not isinstance(line, int) or line < 1:
            return False
        if finding.get("severity") not in SEVERITIES:
            return False
        if not isinstance(finding.get("body"), str) or not finding["body"].strip():
            return False
    return True


def _candidates(text: str):
    """Yield parsed JSON candidates, final answer last: fences, whole text, then every '['."""
    for match in FENCE.finditer(text):
        try:
            yield json.loads(match.group(1).strip())
        except json.JSONDecodeError:
            pass
    whole = text.strip()
    if whole:
        try:
            yield json.loads(whole)
        except json.JSONDecodeError:
            pass
    decoder = json.JSONDecoder()
    pos = 0
    while pos < len(text):
        if text[pos] in "[{":
            try:
                value, end = decoder.raw_decode(text, pos)
            except json.JSONDecodeError:
                pos += 1
                continue
            if isinstance(value, list):
                yield value
            pos = end
            continue
        pos += 1


def _labelled(finding: dict) -> dict:
    """Return a copy of the finding whose body starts with its severity's label."""
    label = LABELS[finding["severity"]]
    body = finding["body"].strip()
    if not body.lower().startswith(label.lower()):
        body = f"{label} {body}"
    return {**finding, "body": body}


def extract_findings(text: str) -> list[dict]:
    """Return the last valid findings list in the answer, or raise ValueError."""
    if not text.strip():
        raise ValueError("review answer is empty")
    valid = [value for value in _candidates(text) if _valid(value)]
    if not valid:
        raise ValueError("review answer has no valid JSON findings list")
    return [_labelled(finding) for finding in valid[-1]]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("answer", type=Path)
    parser.add_argument("--out", type=Path, default=Path("findings.json"))
    args = parser.parse_args()
    try:
        text = args.answer.read_text(encoding="utf-8")
        findings = extract_findings(text)
    except (OSError, ValueError) as error:
        sys.exit(f"::error::Could not read the review answer: {error}")
    args.out.write_text(json.dumps(findings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"OpenRouter review reported {len(findings)} finding(s).")


if __name__ == "__main__":
    main()
