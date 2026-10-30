"""Static contract checks for the standalone seed; subprocess behavior is in test_seed_cli."""
import ast
import importlib.util
import sysconfig
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / 'tests/harness_seeds/goal'  # the harness searches' goal seed, a fixture


class SeedHarnessTests(unittest.TestCase):
    def test_seed_has_no_repository_or_third_party_imports(self):
        tree = ast.parse((SEED/'harness.py').read_text())
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names = [a.name.split('.')[0] for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                names = [node.module.split('.')[0]]
            else:
                continue
            for name in names:
                spec = importlib.util.find_spec(name)
                origin = spec.origin or ""
                standard = Path(sysconfig.get_path("stdlib"))
                self.assertTrue(origin in ("built-in", "frozen") or
                                (str(origin).startswith(str(standard)) and
                                 "site-packages" not in str(origin)), (name, origin))
        functions = {n.name for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.assertIn('main', functions)
        self.assertNotIn('solve', functions)
        marker = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == 'HARNESS_API'
                              for t in n.targets))
        self.assertEqual(ast.literal_eval(marker), 'codex-cli-v1')

    def test_bundle_documents_the_cli_and_recovery_contract(self):
        files = {p.name for p in SEED.iterdir() if p.is_file()}
        self.assertEqual(files, {'harness.py', 'README.md'})
        text = (SEED/'README.md').read_text()
        for word in ('--problem', '--output', '--model', '--reasoning-effort', '--agent-threads',
                     '--sub-agents', '600', 'thread', 'standard library'):
            self.assertIn(word, text)
        self.assertNotIn('llm(prompt', text)


if __name__ == '__main__':
    unittest.main()
