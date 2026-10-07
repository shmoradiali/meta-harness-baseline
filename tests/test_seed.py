"""The goal seed harness (seeds/goal), driven offline by a scripted llm stand-in.

The seed is one prompt and one llm(prompt, goal=True) call, so most of what is checked here is
what it must not do: loop, parse the reply, pass other options or touch a file. Offline; no model
call.
"""

import ast
import contextlib
import hashlib
import importlib.util
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SEED = ROOT / "seeds" / "goal"
# Braces and template markers inside a statement must reach the prompt unchanged.
STATEMENT = "Every tournament has a Hamiltonian path. {problem} {} [STATEMENT] $\\{v_i\\}$"
# The prompt as the user specified it: a first-year undergraduate should be able to read it.
PROMPT = 'Solve the following problem: give a complete, rigorous solution.\n\nYour task is to resolve the problem, not to report on it. Saying that it is open, unknown or too hard\nis not a solution, and neither is a partial result, a plan or a reduction to something unproved\n(assuming a well-established complexity conjecture such as P != NP, stated explicitly, is fine). If\nyou get stuck, keep working: try another approach. Mark the goal complete only when your final\nmessage is a full solution, and then give the full solution as your final message.\n\nPROBLEM:\n{problem}'


def load_harness():
    """Import harness.py from its file without leaving bytecode in the seed folder."""
    spec = importlib.util.spec_from_file_location("goal_seed", SEED / "harness.py")
    module = importlib.util.module_from_spec(spec)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


harness = load_harness()


def seed_hashes():
    return {
        path.relative_to(SEED).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(SEED.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


class Script:
    """An llm stand-in: records every call (prompt and options) and answers with one reply."""

    def __init__(self, reply="The solution."):
        self.reply = reply
        self.calls = []

    def __call__(self, prompt, **options):
        self.calls.append((prompt, options))
        if isinstance(self.reply, BaseException):
            raise self.reply
        return self.reply


class SeedHarnessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name).resolve()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work)

    def solve(self, problem=STATEMENT, reply="The solution."):
        llm = Script(reply)
        with contextlib.redirect_stdout(io.StringIO()) as printed:
            answer = harness.solve(problem, llm)
        self.assertEqual(printed.getvalue(), "", "the seed prints nothing")
        return answer, llm.calls

    def test_one_goal_call_with_the_prompt_and_nothing_else(self):
        answer, calls = self.solve()
        # No model, no effort and no other option: exactly goal=True.
        self.assertEqual(calls, [(PROMPT.format(problem=STATEMENT), {"goal": True})])
        self.assertEqual(calls[0][0].count(STATEMENT), 1)
        self.assertTrue(calls[0][0].endswith("\n\nPROBLEM:\n" + STATEMENT))
        self.assertEqual(answer, "The solution.")

    def test_the_prompt_is_the_one_in_the_specification(self):
        self.assertEqual(harness.PROMPT, PROMPT)
        self.assertEqual(harness.PROMPT.count("{problem}"), 1)
        # The words that make the goal end: the model marks it complete, then answers.
        self.assertIn("Mark the goal complete only when", harness.PROMPT)
        self.assertIn("final message", harness.PROMPT)

    def test_the_problem_is_stripped_and_inserted_whole(self):
        _, calls = self.solve("\n\n  Prove that P != NP.  \n")
        self.assertTrue(calls[0][0].endswith("PROBLEM:\nProve that P != NP."))
        _, calls = self.solve("{problem} and {0} and {x}")
        self.assertTrue(calls[0][0].endswith("PROBLEM:\n{problem} and {0} and {x}"))

    def test_the_reply_is_returned_as_it_is(self):
        # No parsing, no stripping and no status line: whatever llm returns is the solution.
        reply = "  \nLemma 1.\n\nSTATUS: CONTINUE\n\nProof. QED.\n  "
        answer, calls = self.solve(reply=reply)
        self.assertEqual(answer, reply)
        self.assertEqual(len(calls), 1)

    def test_a_failure_of_the_call_is_not_caught(self):
        # A limit, an interruption or a failure is the meta-harness's business: the seed has no
        # loop to retry in and nothing to return instead.
        for error in (RuntimeError("Target call limit exceeded"), ValueError("goal mode")):
            with self.subTest(error=error), self.assertRaises(type(error)):
                self.solve(reply=error)

    def test_it_writes_no_file(self):
        before = seed_hashes()
        self.solve()
        self.assertEqual(list(self.work.iterdir()), [])
        self.assertEqual(seed_hashes(), before)

    def test_harness_imports_nothing_and_has_one_function(self):
        tree = ast.parse((SEED / "harness.py").read_text(encoding="utf-8"))
        imports = [n for n in ast.walk(tree) if isinstance(n, (ast.Import, ast.ImportFrom))]
        self.assertEqual(imports, [])
        functions = [node.name for node in tree.body if isinstance(node, ast.FunctionDef)]
        self.assertEqual(functions, ["solve"])
        self.assertFalse([n for n in ast.walk(tree) if isinstance(n, (ast.For, ast.While))])
        self.assertIsNotNone(ast.get_docstring(tree), "the module says what it does")

    def test_the_folder_holds_the_harness_and_a_short_readme_only(self):
        self.assertEqual(sorted(seed_hashes()), ["README.md", "harness.py"])
        lines = (SEED / "README.md").read_text(encoding="utf-8").splitlines()
        self.assertLessEqual(len(lines), 25)
        text = "\n".join(lines)
        settings = ("goal=True", "problem_timeout_seconds", "problem_token_limit", "LIMIT_EXCEEDED")
        for name in settings:
            self.assertIn(name, text)
        # Nothing about the earlier seed's author prompt, status lines or subagents.
        for word in ("tcs-prover", "STATUS", "subagent", "author", "turn budget"):
            self.assertNotIn(word, text)

    def test_the_readme_of_the_repository_carries_the_seed_code(self):
        # The seeds folder is git-ignored, so the top-level README must let a reader recreate it.
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        code = (SEED / "harness.py").read_text(encoding="utf-8")
        self.assertIn("```python\n" + code + "```", readme)

    def test_the_bundle_passes_the_harness_contract_the_runner_checks(self):
        import steps

        warned = []

        class Context:  # what steps.check_harness warns through
            def warn(self, text, **where):
                warned.append(text)

            warn_once = lambda self, key, text, **where: warned.append(text)  # noqa: E731

        steps.check_harness(SEED, Context())  # harness.py and .md/.txt files only, solve(problem, llm)
        self.assertEqual(warned, [])


if __name__ == "__main__":
    unittest.main()
