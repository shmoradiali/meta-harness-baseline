"""The page's JavaScript, run in node with a minimal DOM: ui/tests/js/test.mjs.

    python -m unittest discover -s ui/tests -p test_js.py -v

Skipped when node is not installed. Every module is also syntax-checked with `node --check`.
"""

import shutil
import subprocess
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parents[1]
NODE = shutil.which("node")


@unittest.skipUnless(NODE, "needs node")
class JavaScriptTests(unittest.TestCase):
    def test_every_module_parses(self):
        for path in sorted((UI / "static").rglob("*.js")):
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
        self.assertGreaterEqual(done.stdout.count("ok  "), 14, done.stdout)


if __name__ == "__main__":
    unittest.main()
