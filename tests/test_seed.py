"""The tcs_prover seed harness, driven offline by scripted llm stand-ins in a temporary folder."""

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

SEED = Path(__file__).resolve().parent.parent / "seeds" / "tcs_prover"
# Braces and the template markers inside a statement must reach the prompts unchanged.
STATEMENT = "Every tournament has a Hamiltonian path. {statement} [STATEMENT] [BRIEF] $\\{v_i\\}$"


def load_harness():
    """Import harness.py from its file without leaving bytecode in the seed folder."""
    spec = importlib.util.spec_from_file_location("tcs_prover_seed", SEED / "harness.py")
    module = importlib.util.module_from_spec(spec)
    previous, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec.loader.exec_module(module)
    finally:
        sys.dont_write_bytecode = previous
    return module


harness = load_harness()


def text(name):
    return (SEED / name).read_text(encoding="utf-8").strip()


def seed_hashes():
    return {
        path.relative_to(SEED).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(SEED.rglob("*"))
        if path.is_file() and "__pycache__" not in path.parts
    }


def limit():
    return RuntimeError("Target call limit exceeded")


class Script:
    """An llm(prompt) stand-in: records each prompt and answers with the next scripted reply.

    A reply is a string, a function of the prompt (to act in the working folder first), or an
    exception to raise. Taking only `prompt` also checks that the seed passes no model or effort.
    """

    def __init__(self, replies):
        self.replies = list(replies)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        reply = self.replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply(prompt) if callable(reply) else reply


class SeedHarnessTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name).resolve()
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.work)

    def solve(self, *replies):
        llm = Script(replies)
        with contextlib.redirect_stdout(io.StringIO()):
            proof = harness.solve(STATEMENT, llm)
        self.assertEqual(llm.replies, [], "every scripted reply is used")
        self.assertIsInstance(proof, str)
        self.assertTrue(proof.strip())
        return proof, llm.prompts

    def brief(self, content="Brief: prove L3 (each tournament has a king) or find an obstruction."):
        """A scripted author turn that writes a subagent brief and asks for a subagent."""

        def request(prompt):
            (self.work / "SUBAGENT_BRIEF.md").write_text(content + "\n", encoding="utf-8")
            return "STATUS: SUBAGENT"

        return request

    def later_prompt(self):
        rules = text("author.md").split("\n\nSTATEMENT:\n")[0]
        compaction = text("compaction.md").replace("{statement}", STATEMENT)
        return "\n\n".join([rules, compaction, text("continuation.md")])

    def test_complete_on_the_first_turn(self):
        proof, prompts = self.solve("STATUS: COMPLETE\n\nProof. Induct on n.\n")
        self.assertEqual(proof, "Proof. Induct on n.")
        self.assertEqual(prompts, [text("author.md").replace("[STATEMENT]", STATEMENT, 1)])
        # tcs-prover puts the statement at the author prompt's [STATEMENT] marker, its last line.
        self.assertTrue(prompts[0].endswith("\n\nSTATEMENT:\n" + STATEMENT))
        self.assertEqual(prompts[0].count(STATEMENT), 1)
        self.assertNotIn("Your context was compacted", prompts[0])
        self.assertEqual((self.work / "saved-candidate.md").read_text(), "Proof. Induct on n.\n")

    def test_continue_then_complete(self):
        proof, prompts = self.solve(
            "STATUS: CONTINUE\nMissing: L2 for odd n. Next: brute force n <= 7.",
            "STATUS: COMPLETE\nThe proof.",
        )
        self.assertEqual(proof, "The proof.")
        self.assertEqual(len(prompts), 2)
        self.assertEqual(prompts[1], self.later_prompt())
        # The author rules come first, as on turn 1; the statement comes once, where tcs-prover's
        # compaction message puts it, and the author prompt's own STATEMENT block is left out.
        self.assertTrue(prompts[1].startswith(prompts[0].split("\n\nSTATEMENT:\n")[0] + "\n\n"))
        self.assertEqual(prompts[1].count(STATEMENT), 1)
        self.assertIn(
            "The exact statement is:\n" + STATEMENT + "\n\n" + text("continuation.md"), prompts[1]
        )
        self.assertNotIn("\nSTATEMENT:\n", prompts[1])
        self.assertIn(text("compaction.md").split("{statement}")[0], prompts[1])

    def test_subagent_then_complete(self):
        before = seed_hashes()
        proof, prompts = self.solve(
            self.brief("Brief: prove L3."),
            "Report: L3 holds by induction.",
            "STATUS: COMPLETE\nDone.",
        )
        self.assertEqual(proof, "Done.")
        self.assertEqual(len(prompts), 3)
        # One subagent call: the subagent framing around the brief alone.
        self.assertEqual(prompts[1], text("subagent.md").replace("[BRIEF]", "Brief: prove L3.", 1))
        self.assertNotIn(STATEMENT, prompts[1])
        report = self.work / "SUBAGENT_REPORT.md"
        self.assertEqual(report.read_text(), "Report: L3 holds by induction.\n")
        self.assertFalse((self.work / "SUBAGENT_BRIEF.md").exists())
        self.assertEqual(prompts[2], self.later_prompt() + "\n\n" + harness.REPORTED)
        self.assertIn("SUBAGENT_REPORT.md", harness.REPORTED)
        self.assertEqual(prompts[2].count(STATEMENT), 1)
        # The harness wrote only in the working folder; its own bundle is unchanged.
        self.assertEqual(seed_hashes(), before)
        self.assertEqual(
            sorted(path.name for path in self.work.iterdir()),
            ["SUBAGENT_REPORT.md", "saved-candidate.md"],
        )

    def test_subagent_budget_and_missing_brief(self):
        n = harness.MAX_SUBAGENTS
        replies = ["STATUS: SUBAGENT"]  # no brief written
        for index in range(n):
            replies += [self.brief(f"brief {index}"), f"report {index}"]
        replies += [self.brief("one too many"), "STATUS: COMPLETE\nP."]
        proof, prompts = self.solve(*replies)
        self.assertEqual(proof, "P.")
        no_brief = harness.NO_SUBAGENT.format(reason=harness.NO_BRIEF)
        spent = harness.NO_SUBAGENT.format(reason=harness.SPENT)
        self.assertEqual(prompts[1], self.later_prompt() + "\n\n" + no_brief)
        framing = text("subagent.md").split("[BRIEF]")[0]
        subagent_prompts = [prompt for prompt in prompts if prompt.startswith(framing)]
        self.assertEqual(subagent_prompts, [framing + f"brief {index}" for index in range(n)])
        self.assertEqual(prompts[-1], self.later_prompt() + "\n\n" + spent)
        self.assertEqual((self.work / "SUBAGENT_REPORT.md").read_text(), f"report {n - 1}\n")

    def test_reply_without_status_line_continues(self):
        proof, prompts = self.solve(
            "Lemma 2 is proved; the odd case remains.", "STATUS: COMPLETE", "STATUS: COMPLETE\nP."
        )
        # Neither a missing marker nor a COMPLETE without a proof ends the loop.
        self.assertEqual(proof, "P.")
        self.assertEqual(prompts[1:], [self.later_prompt()] * 2)

    def test_turn_budget_returns_the_last_reply(self):
        turns = harness.MAX_AUTHOR_TURNS
        replies = [f"STATUS: CONTINUE\nmissing step {turn}" for turn in range(1, turns)]
        # A subagent request on the last turn runs nothing: no author turn would read the report.
        proof, prompts = self.solve(*replies, self.brief())
        self.assertEqual(len(prompts), turns)
        self.assertEqual(proof, f"missing step {turns - 1}")

    def test_turn_budget_returns_the_last_reply_without_status_line(self):
        replies = [f"Unfinished proof, draft {turn}." for turn in range(harness.MAX_AUTHOR_TURNS)]
        proof, _ = self.solve(*replies)
        self.assertEqual(proof, replies[-1])

    def test_turn_budget_returns_saved_candidate(self):
        (self.work / "saved-candidate.md").write_text("\nSaved proof.\n", encoding="utf-8")
        proof, _ = self.solve(*["STATUS: CONTINUE\nmissing L5"] * harness.MAX_AUTHOR_TURNS)
        self.assertEqual(proof, "Saved proof.")

    def test_call_limit_returns_the_last_reply(self):
        proof, prompts = self.solve("STATUS: CONTINUE\nmissing L4", "STATUS: CONTINUE", limit())
        self.assertEqual(proof, "missing L4")
        self.assertEqual(len(prompts), 3)

    def test_call_limit_during_a_subagent_returns_saved_candidate(self):
        (self.work / "saved-candidate.md").write_text("Best proof so far.", encoding="utf-8")
        proof, prompts = self.solve("Draft without status.", self.brief(), limit())
        self.assertEqual(proof, "Best proof so far.")
        self.assertTrue(prompts[2].startswith(text("subagent.md").split("[BRIEF]")[0]))

    def test_call_limit_before_any_reply_still_returns_text(self):
        proof, _ = self.solve(limit())
        self.assertEqual(proof, harness.NO_PROOF)

    def test_status_line_parsing(self):
        cases = [
            ("STATUS: COMPLETE\nProof.", ("COMPLETE", "Proof.")),
            ("   STATUS: COMPLETE\n\n  Proof.\n", ("COMPLETE", "Proof.")),
            ("\n\n  **STATUS: COMPLETE**\r\nProof.", ("COMPLETE", "Proof.")),
            ("## STATUS: CONTINUE\nmissing L2", ("CONTINUE", "missing L2")),
            ("> `STATUS: SUBAGENT`", ("SUBAGENT", "")),
            ("**Status:** complete\nProof.", ("COMPLETE", "Proof.")),
            ("- status:continue (missing L2)", ("CONTINUE", "")),
            ("---\n__STATUS: COMPLETE__\nProof.", ("COMPLETE", "Proof.")),
            ("Proof. STATUS: COMPLETE", (None, "Proof. STATUS: COMPLETE")),
            (
                "Here it is.\nSTATUS: COMPLETE\nProof.",
                (None, "Here it is.\nSTATUS: COMPLETE\nProof."),
            ),
            ("STATUS: COMPLETED\nProof.", (None, "STATUS: COMPLETED\nProof.")),
            ("STATUS: DONE\nProof.", (None, "STATUS: DONE\nProof.")),
            ("", (None, "")),
        ]
        for reply, expected in cases:
            with self.subTest(reply=reply):
                self.assertEqual(harness.parse_status(reply), expected)

    def test_prompt_files(self):
        author = text("author.md")
        self.assertEqual(author.count("[STATEMENT]"), 1)
        self.assertTrue(author.endswith("\n\nSTATEMENT:\n[STATEMENT]"))
        for status in ("STATUS: COMPLETE", "STATUS: CONTINUE", "STATUS: SUBAGENT"):
            self.assertIn(status, author)
        self.assertEqual(text("compaction.md").count("{statement}"), 1)
        self.assertEqual(text("subagent.md").count("[BRIEF]"), 1)
        self.assertEqual(text("repair.md").count("{bugs}"), 1)
        # Codex goal-mode and multi-agent tools do not exist in a fresh llm() session.
        for name in ("author.md", "compaction.md", "continuation.md", "subagent.md", "repair.md"):
            for word in ("update_goal", "spawn_agent", "wait_agent", "fork_turns", "{candidate"):
                self.assertNotIn(word, text(name), name)

    def test_harness_imports_only_the_standard_library(self):
        tree = ast.parse((SEED / "harness.py").read_text(encoding="utf-8"))
        modules = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                modules.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                modules.add(node.module.split(".")[0])
        self.assertTrue(modules)
        self.assertEqual(modules - sys.stdlib_module_names, set())

    def test_bundle_passes_the_candidate_check(self):
        import run

        names = set(seed_hashes())
        expected = {"harness.py", "README.md", "author.md", "compaction.md", "continuation.md"}
        self.assertLessEqual(expected | {"subagent.md", "repair.md"}, names)
        for name in names:
            self.assertTrue(name == "harness.py" or name.endswith((".md", ".txt")), name)
        run.validate_candidate(SEED / "harness.py", bundle=True)


if __name__ == "__main__":
    unittest.main()
