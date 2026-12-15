import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from gate.findings_from_answer import extract_findings

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "gate/findings_from_answer.py"
FINDING = {
    "path": "src/app.py",
    "line": 12,
    "severity": "blocking",
    "body": "issue (blocking): x fails when y is empty.",
}


class ExtractFindingsTest(unittest.TestCase):
    def test_reads_a_plain_json_list(self):
        self.assertEqual(extract_findings(json.dumps([FINDING])), [FINDING])

    def test_reads_a_fenced_list_after_prose(self):
        text = "Summary\n\n```json\n" + json.dumps([FINDING]) + "\n```\n"

        self.assertEqual(extract_findings(text), [FINDING])

    def test_reads_a_list_embedded_in_prose(self):
        text = "Findings: " + json.dumps([FINDING]) + "\nDone."

        self.assertEqual(extract_findings(text), [FINDING])

    def test_an_empty_list_is_a_clean_review(self):
        self.assertEqual(extract_findings("```json\n[]\n```"), [])

    def test_body_gets_the_label_for_its_severity(self):
        cases = (
            ("blocking", "x fails when y is empty.", "issue (blocking): x fails when y is empty."),
            (
                "non-blocking",
                "issue (blocking): wrong label for this severity.",
                "suggestion (non-blocking): issue (blocking): wrong label for this severity.",
            ),
            (
                "non-blocking",
                "  suggestion (non-blocking): already labelled.",
                "suggestion (non-blocking): already labelled.",
            ),
            (
                "blocking",
                "ISSUE (BLOCKING): case-insensitive label.",
                "ISSUE (BLOCKING): case-insensitive label.",
            ),
        )
        for severity, body, expected in cases:
            with self.subTest(severity=severity, body=body):
                finding = {**FINDING, "severity": severity, "body": body}

                result = extract_findings(json.dumps([finding]))

                self.assertEqual(result[0]["body"], expected)
                self.assertEqual(finding["body"], body)

    def test_empty_or_unreadable_answers_fail(self):
        for text in ("", "   \n", "No JSON here", '{"findings": []}', '[{"path": "a.py"}]'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                extract_findings(text)

    def test_cli_writes_findings_or_fails_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            answer = folder / "answer.txt"
            out = folder / "findings.json"
            answer.write_text("text\n" + json.dumps([FINDING]), encoding="utf-8")
            done = subprocess.run(
                [sys.executable, str(SCRIPT), str(answer), "--out", str(out)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(out.read_text(encoding="utf-8")), [FINDING])

            answer.write_text("not readable", encoding="utf-8")
            failed = subprocess.run(
                [sys.executable, str(SCRIPT), str(answer), "--out", str(out)],
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(failed.returncode, 0)
            self.assertIn("::error::", failed.stderr)


if __name__ == "__main__":
    unittest.main()
