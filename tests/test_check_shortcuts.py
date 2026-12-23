import unittest

from gate.check_shortcuts import added_lines, find_shortcuts, render_markdown


def rules(path, text):
    return [s.rule for s in find_shortcuts([(path, 7, text)])]


class FindShortcutsTest(unittest.TestCase):
    def test_flags_temporary_fix_comments_without_an_issue(self):
        for path, text in (
            ("a.py", "x = 1  # TODO clean this up"),
            ("a.py", "# hard-coded for now"),
            ("a.ts", "retry(); // workaround: the API drops requests"),
            ("a.tsx", "{/* temporary fix */}"),
            ("a.js", " * FIXME later"),
            ("a.sh", "# temporarily disable the check"),
        ):
            with self.subTest(text=text):
                self.assertEqual(rules(path, text), ["temporary-fix"])

    def test_flags_suppressions_without_a_reason(self):
        for path, text in (
            ("a.py", "except Exception:  # noqa: BLE001"),
            ("a.py", "x = y  # type: ignore[arg-type]  # noqa: E501, F401"),
            ("a.ts", "// eslint-disable-next-line no-console, no-alert"),
            ("a.ts", "// @ts-ignore"),
        ):
            with self.subTest(text=text):
                self.assertEqual(rules(path, text), ["suppression"])

    def test_allows_linked_reasoned_and_ordinary_lines(self):
        for path, text in (
            ("a.py", "# TODO(#123): drop once the export is fixed"),
            ("a.py", "# workaround for https://example.com/issues/9"),
            ("a.py", "except Exception:  # noqa: BLE001 - a bad file must not stop the batch"),
            ("a.ts", "// eslint-disable-next-line no-console -- the CLI prints here"),
            ("a.py", "# Write to a temporary file, then rename it."),
            ("a.py", 'label = "# TODO for now"'),
            ("a.ts", 'const url = "https://example.com/workaround";'),
            ("notes.md", "# TODO"),
            ("lib.min.js", "// TODO"),
        ):
            with self.subTest(text=text):
                self.assertEqual(rules(path, text), [])


class AddedLinesTest(unittest.TestCase):
    def test_numbers_added_lines_and_ignores_removed_ones(self):
        diff = ("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n@@ -3 +3,2 @@ def f():\n"
                "-# TODO old\n+++ counter\n+second\n"
                "diff --git a/b c.py b/b c.py\n--- /dev/null\n+++ b/b c.py\t\n@@ -0,0 +1 @@\n+third\n"
                "\\ No newline at end of file\n")

        self.assertEqual(added_lines(diff), [("a.py", 3, "++ counter"), ("a.py", 4, "second"), ("b c.py", 1, "third")])


class RenderMarkdownTest(unittest.TestCase):
    def test_lists_each_place_and_is_empty_without_findings(self):
        found = find_shortcuts([("a.py", 7, "# TODO")])

        self.assertIn("- `a.py:7`: ", render_markdown(found))
        self.assertEqual(render_markdown([]), "")


if __name__ == "__main__":
    unittest.main()
