"""The page's JavaScript, run in node with a minimal DOM: ui/tests/js/test.mjs (it runs the area files next to it).

    python -m unittest discover -s ui/tests -p test_js.py -v

Skipped when node is not installed. Every module and the test files are also syntax-checked with `node --check`.
"""

import shutil
import subprocess
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "needs node")
class JavaScriptTests(unittest.TestCase):
    def test_every_module_and_test_file_parses(self):
        modules = sorted((UI / "static").rglob("*.js")) + sorted((UI / "tests" / "js").glob("*.mjs"))
        self.assertGreater(len(modules), 20)
        for path in modules:
            with self.subTest(module=path.name):
                checked = subprocess.run(
                    [NODE, "--check", str(path)], capture_output=True, text=True, check=False
                )
                self.assertEqual(checked.returncode, 0, checked.stderr)

    def test_the_dialogs_and_pages_do_what_they_say(self):
        done = subprocess.run(
            [NODE, str(UI / "tests" / "js" / "test.mjs")],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertNotIn("FAIL", done.stdout)
        # test.mjs skips an area whose file is not in the checkout (of this repository only figures.mjs is
        # committed): at least 20 tests of each area that runs.
        areas = len(list((UI / "tests" / "js").glob("*.mjs"))) - 2  # all but test.mjs and dom.mjs
        self.assertGreaterEqual(done.stdout.count("ok  "), 20 * max(1, areas), done.stdout)


if __name__ == "__main__":
    unittest.main()
