"""Offline tests of the critic judge with tests/fake_codex_judge.py; no model or web requests."""

import contextlib
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import runtime
from judge import critic

FAKE = Path(__file__).with_name("fake_codex_judge.py").resolve()
CRITIC = runtime.ROOT / "judge" / "critic.py"
TCS_PROVER = Path(os.environ.get("TCS_PROVER_DIR", Path.home() / "Downloads" / "tcs-prover"))
STATEMENT = "Prove that n^2 + n is even for every integer n."
PROOF = (
    "Proof. We have n^2 + n = n(n + 1), a product of two consecutive integers.\n"
    "One of n and n + 1 is even, so the product is even."
)
CALL_FILES = {
    "prompt.txt",
    "request.json",
    "launch.json",
    "stdout.jsonl",
    "stderr.txt",
    "process.json",
    "response.txt",
    "usage.json",
    "reasoning.md",
    "reasoning.json",
    "schema.json",
}


def settings(mode="pass", *extra, timeout=30):
    return {
        "command": [sys.executable, "-B", str(FAKE), f"--fake-judge={mode}", *extra],
        "model": "gpt-6-astra",
        "effort": "max",
        "reasoning_summary": "auto",
        "timeout_seconds": timeout,
        "web_search": "live",
    }


def answer(verdict="pass", edits="none", solution="", bugs=""):
    return {"verdict": verdict, "edits": edits, "solution": solution, "bugs": bugs}


def filled(template, instructions, statement, proof):
    """critic_input.md with each placeholder replaced by hand, to compare with render_prompt."""
    head, rest = template.split("{instructions}")
    middle, rest = rest.split("{statement}")
    before, tail = rest.split("{solution}")
    return head + instructions + middle + statement + before + proof + tail


class PromptTests(unittest.TestCase):
    def test_prompt_is_critic_input_with_the_three_placeholders_filled(self):
        template = (critic.PROMPTS / "critic_input.md").read_text(encoding="utf-8")
        instructions = (critic.PROMPTS / "critic.md").read_text(encoding="utf-8")
        prompt = critic.render_prompt(STATEMENT, PROOF)
        self.assertEqual(prompt, filled(template, instructions, STATEMENT, PROOF))
        self.assertTrue(prompt.startswith("CRITIC INSTRUCTIONS:\nAct as a rigorous proof critic"))
        self.assertIn(
            f"\n\nSTATEMENT:\n{STATEMENT}\n\nCANDIDATE PROOF:\n{PROOF}\n\nDECISION:", prompt
        )
        self.assertTrue(prompt.endswith("\nReturn only the requested JSON.\n"))

    def test_braces_in_statement_and_proof_stay_literal(self):
        statement = r"Let $S = \{x : x > 0\}$; show that the \text{solution} {statement} is unique."
        proof = "Take {x} in S {instructions} and f({solution}) = {{0}} and {}; {0} {!r} done."
        template = (critic.PROMPTS / "critic_input.md").read_text(encoding="utf-8")
        instructions = (critic.PROMPTS / "critic.md").read_text(encoding="utf-8")
        prompt = critic.render_prompt(statement, proof)
        self.assertEqual(prompt, filled(template, instructions, statement, proof))
        self.assertEqual(prompt.count(proof), 1)
        self.assertEqual(prompt.count(instructions), 1)

    def test_prompt_files_keep_the_yaml_block_scalar_newlines(self):
        critic_text = (critic.PROMPTS / "critic.md").read_bytes()
        critic_input = (critic.PROMPTS / "critic_input.md").read_bytes()
        # prompts.critic is a `|-` block (no final newline), prompts.critic_input a `|` block (one).
        self.assertFalse(critic_text.endswith(b"\n"))
        self.assertTrue(critic_input.endswith(b"JSON.\n"))
        self.assertNotIn(b"\r", critic_text + critic_input)
        self.assertNotIn(b"{", critic_text)
        for name in (b"{instructions}", b"{statement}", b"{solution}"):
            self.assertEqual(critic_input.count(name), 1)
        self.assertEqual(critic_input.count(b"{"), 3)

    def test_prompts_are_verbatim_copies_of_tcs_prover_cac2744(self):
        try:
            import yaml

            source = subprocess.run(
                [
                    "git",
                    "-C",
                    str(TCS_PROVER),
                    "show",
                    "cac2744:workflows/author_critic_cheap.yaml",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=True,
            ).stdout
        except (ImportError, OSError, subprocess.CalledProcessError):
            self.skipTest("tcs-prover at cac2744 or PyYAML is not available")
        prompts = yaml.safe_load(source)["prompts"]
        self.assertEqual((critic.PROMPTS / "critic.md").read_bytes(), prompts["critic"].encode())
        self.assertEqual(
            (critic.PROMPTS / "critic_input.md").read_bytes(), prompts["critic_input"].encode()
        )
        node = yaml.safe_load(source)["nodes"]["critic"]
        self.assertEqual(
            critic.SCHEMA,
            {
                "type": "object",
                "properties": {
                    name: {"type": "string", "enum": kind}
                    if isinstance(kind, list)
                    else {"type": kind}
                    for name, kind in node["response"].items()
                },
                "required": list(node["response"]),
                "additionalProperties": False,
            },
        )
        self.assertEqual(list(node["normalize"]), ["edits", "verdict", "bugs", "solution"])

    def test_schema_file_is_the_strict_critic_schema(self):
        self.assertEqual(
            critic.SCHEMA,
            {
                "type": "object",
                "additionalProperties": False,
                "required": ["verdict", "edits", "solution", "bugs"],
                "properties": {
                    "verdict": {"type": "string", "enum": ["pass", "reject"]},
                    "edits": {"type": "string", "enum": ["none", "applied"]},
                    "solution": {"type": "string"},
                    "bugs": {"type": "string"},
                },
            },
        )

    def test_retry_prompt_is_tcs_prover_recovery_prompt(self):
        schema = (
            '{"additionalProperties": false, "properties": {"bugs": {"type": "string"}, '
            '"edits": {"enum": ["none", "applied"], "type": "string"}, "solution": {"type": '
            '"string"}, "verdict": {"enum": ["pass", "reject"], "type": "string"}}, "required": '
            '["verdict", "edits", "solution", "bugs"], "type": "object"}'
        )
        expected = (
            "PROMPT\n\nSTRUCTURED OUTPUT RECOVERY RETRY\nThe previous attempt did not produce one "
            "valid final JSON object. Do not discuss the formatting failure or return a "
            "placeholder. Re-evaluate the task, using web search if needed, and return the "
            "complete substantive answer as exactly one JSON object matching this schema:\n"
            f"{schema}\n\nPREVIOUS INVALID OUTPUT:\n"
        )
        self.assertEqual(critic.retry_prompt("PROMPT", "  not json \n"), expected + "not json")
        self.assertEqual(
            critic.retry_prompt("PROMPT", " \n"),
            expected + "(empty: the previous attempt produced no final message)",
        )
        raw = "a" * 7000 + "b" * 7000
        self.assertEqual(
            critic.retry_prompt("PROMPT", raw),
            expected + "a" * 6000 + "\n...[middle of previous output omitted]...\n" + "b" * 6000,
        )
        exact = "c" * 12000
        self.assertEqual(critic.retry_prompt("PROMPT", exact), expected + exact)


class NormalizationTests(unittest.TestCase):
    long_proof = "\n".join(f"Step {i}: the claim holds for case {i}." for i in range(100))

    def check(self, given, proof, **expected):
        report = critic.normalize(given, proof)
        self.assertEqual({key: report[key] for key in expected}, expected)
        return report

    def test_normalized_text_is_tcs_prover(self):
        self.assertEqual(critic.normalized_text("\n \r\n  a  \r\nb\t\rc \n\n  \n"), "  a\nb\nc")
        self.assertEqual(critic.normalized_text(" \n\n"), "")

    def test_reject_discards_text_and_keeps_bugs(self):
        self.check(
            answer("reject", "applied", "a corrected proof", "bug at step 2"),
            PROOF,
            verdict="reject",
            edits="none",
            solution="",
            bugs="bug at step 2",
        )

    def test_reject_without_bugs_gets_the_unusable_decision_message(self):
        self.check(answer("reject", bugs=" \n"), PROOF, bugs=critic.UNUSABLE)
        self.assertTrue(critic.UNUSABLE.startswith("The critic did not return its decision"))

    def test_pass_without_edits(self):
        self.check(
            answer("pass", "none", "", "stray"),
            PROOF,
            verdict="pass",
            edits="none",
            solution="",
            bugs="",
        )

    def test_a_copy_of_the_proof_is_not_an_edit(self):
        copy = "\r\n" + "\r\n".join(line + "   " for line in PROOF.split("\n")) + "\n\n"
        self.check(
            answer("pass", "applied", copy), PROOF, verdict="pass", edits="none", solution=""
        )
        self.check(answer("pass", "none", copy), PROOF, verdict="pass", edits="none", solution="")

    def test_applied_fix_is_kept(self):
        fixed = PROOF + "\nThe case n = 0 is immediate."
        self.check(
            answer("pass", "applied", fixed, "fixed the case n = 0"),
            PROOF,
            verdict="pass",
            edits="applied",
            solution=fixed,
            bugs="",
        )

    def test_full_length_text_under_edits_none_counts_as_applied(self):
        changed = self.long_proof.replace("Step 3:", "Step 3 (fixed):")
        self.check(
            answer("pass", "none", changed),
            self.long_proof,
            verdict="pass",
            edits="applied",
            solution=changed,
        )

    def test_abridged_text_under_edits_none_is_ignored(self):
        # Under 90% of the proof: a placeholder or an abridged copy, not an edit.
        abridged = self.long_proof[: int(0.85 * len(self.long_proof))]
        self.check(answer("pass", "none", abridged), self.long_proof, edits="none", solution="")
        self.check(answer("pass", "none", "  \n"), self.long_proof, edits="none", solution="")

    def test_text_more_than_200_characters_shorter_is_ignored(self):
        # At least 90% of a long proof but over 200 characters shorter: still not an edit.
        size = len(self.long_proof)
        self.assertGreater(size, 2000)
        cut = self.long_proof[: size - 250]
        self.assertGreaterEqual(len(cut), 0.9 * size)
        self.check(answer("pass", "none", cut), self.long_proof, edits="none", solution="")
        near = self.long_proof[: size - 150] + "!"
        self.check(answer("pass", "none", near), self.long_proof, edits="applied", solution=near)

    def test_applied_fix_shorter_than_half_the_proof_is_a_reject(self):
        short = PROOF[: len(PROOF) // 3]
        self.check(
            answer("pass", "applied", short, ""),
            PROOF,
            verdict="reject",
            edits="applied",
            solution="",
            bugs=critic.UNUSABLE,
        )
        self.check(
            answer("pass", "applied", "", "gap in step 2"),
            PROOF,
            verdict="reject",
            solution="",
            bugs="gap in step 2",
        )
        half = "x" * ((len(PROOF) + 1) // 2)
        self.check(answer("pass", "applied", half), PROOF, verdict="pass", solution=half)
        self.check(answer("pass", "applied", half[1:]), PROOF, verdict="reject", solution="")

    def test_each_step_reads_the_values_already_normalized(self):
        # solution reads the normalized edits: a copy under "applied" becomes "none", text dropped.
        copy = PROOF + "\n"
        self.check(answer("pass", "applied", copy), PROOF, edits="none", solution="")
        # bugs reads the normalized verdict: the short fix became a reject, so bugs is filled.
        self.check(
            answer("pass", "applied", "x", ""), PROOF, verdict="reject", bugs=critic.UNUSABLE
        )

    def test_categories(self):
        self.assertEqual(critic.category(answer("pass", "none")), "PASS")
        self.assertEqual(critic.category(answer("pass", "applied")), "PASS_WITH_FIX")
        self.assertEqual(critic.category(answer("reject", "none")), "REJECT")
        self.assertEqual(critic.category(answer("reject", "applied")), "REJECT")


class DecodingTests(unittest.TestCase):
    def test_decodes_plain_fenced_and_embedded_objects(self):
        value = answer("reject", bugs="b")
        text = json.dumps(value)
        self.assertEqual(critic.decoded_json_object(f"  {text}\n"), value)
        self.assertEqual(critic.decoded_json_object(f"```json\n{text}\n```"), value)
        last = answer("pass")
        embedded = f"Draft {{not json}} {text} then the final answer: {json.dumps(last)} done"
        self.assertEqual(critic.decoded_json_object(embedded), last)

    def test_rejects_empty_non_object_and_malformed_answers(self):
        for raw, error in (
            ("", ValueError),
            (" \n", ValueError),
            ("[1, 2]", TypeError),
            ('"pass"', TypeError),
            ("The proof is fine.", ValueError),
            ('{"verdict": "pass", ', ValueError),
        ):
            with self.subTest(raw=raw), self.assertRaises(error):
                critic.decoded_json_object(raw)

    def test_schema_check(self):
        self.assertEqual(critic.checked(answer()), answer())
        for bad, error in (
            ({**answer(), "score": 1}, ValueError),
            ({key: value for key, value in answer().items() if key != "bugs"}, ValueError),
            (answer(verdict="maybe"), ValueError),
            (answer(edits="some"), ValueError),
            ({**answer(), "solution": None}, TypeError),
            ({**answer(), "bugs": ["b"]}, TypeError),
        ):
            with self.subTest(bad=bad), self.assertRaises(error):
                critic.checked(bad)


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="judge-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.count = 0
        # A provider failure is waited out inside the call (runtime.waiting_call): no real waits.
        patcher = patch.object(runtime, "RETRY_DELAYS", (0,))
        patcher.start()
        self.addCleanup(patcher.stop)

    def review(self, mode="pass", *extra, timeout=30, proof=PROOF, **options):
        self.count += 1
        directory = self.root / f"judge-{self.count:03d}"
        return critic.review(
            STATEMENT, proof, directory, settings(mode, *extra, timeout=timeout), **options
        ), directory

    def launch(self, call):
        return runtime.read_json(call / "launch.json")["command"]

    def test_verdicts_categories_and_scores(self):
        fixed = PROOF.rstrip() + "\nFix: the case n = 0 holds by direct substitution."
        for mode, score, category, edits, solution in (
            ("pass", 1, "PASS", "none", ""),
            ("fix", 1, "PASS_WITH_FIX", "applied", fixed),
            ("copy", 1, "PASS", "none", ""),
            ("reject", 0, "REJECT", "none", ""),
            ("short-fix", 0, "REJECT", "applied", ""),
        ):
            with self.subTest(mode=mode):
                result, directory = self.review(mode)
                self.assertEqual(
                    [result[key] for key in ("score", "category", "edits", "solution")],
                    [score, category, edits, solution],
                )
                self.assertEqual(result["verdict"], "pass" if score else "reject")
                self.assertEqual(result["attempts"], 1)
                self.assertEqual(result["failed_attempts"], [])
                self.assertEqual([result["model"], result["effort"]], ["gpt-6-astra", "max"])
                self.assertEqual(runtime.read_json(directory / "result.json"), result)
                if mode == "reject":
                    self.assertIn("unjustified", result["bugs"])
                elif mode == "short-fix":
                    self.assertEqual(result["bugs"], critic.UNUSABLE)
                else:
                    self.assertEqual(result["bugs"], "")

    def test_records_one_complete_codex_call(self):
        echo = self.root / "echo.txt"
        result, directory = self.review("pass", f"--fake-echo={echo}")
        self.assertEqual(result["score"], 1)
        call = directory / "attempt-1"
        self.assertLessEqual(CALL_FILES, {path.name for path in call.iterdir()})
        self.assertFalse((directory / "attempt-2").exists())
        self.assertFalse((directory / "error.json").exists())
        self.assertEqual(runtime.read_json(directory / "schema.json"), critic.SCHEMA)
        self.assertEqual(runtime.read_json(call / "schema.json"), critic.SCHEMA)
        self.assertTrue((directory / "scratch").is_dir())
        prompt = critic.render_prompt(STATEMENT, PROOF)
        self.assertEqual((call / "prompt.txt").read_text(encoding="utf-8"), prompt)
        self.assertEqual(echo.read_text(encoding="utf-8"), prompt)
        self.assertEqual(json.loads((call / "response.txt").read_text())["verdict"], "pass")
        self.assertIn("Checking the proof", (call / "reasoning.md").read_text())

    def test_judge_call_has_no_shell_and_uses_the_judge_role(self):
        _, directory = self.review("pass")
        call = directory / "attempt-1"
        request = runtime.read_json(call / "request.json")
        self.assertEqual(request["role"], "judge")
        command = self.launch(call)
        self.assertEqual(command[: len(settings()["command"])], settings()["command"])
        pairs = list(itertools.pairwise(command))
        self.assertIn(("--output-schema", str(call / "schema.json")), pairs)
        self.assertTrue(
            ("--disable", "shell_tool") in pairs or ("-c", "features.shell_tool=false") in pairs,
            command,
        )
        self.assertNotIn(("--enable", "shell_tool"), pairs)
        self.assertNotIn(("-c", "features.shell_tool=true"), pairs)
        self.assertNotIn("ultra", " ".join(command))

    @unittest.skipIf(os.name == "nt", "Codex permission profiles are not used on Windows")
    def test_sandbox_uses_the_read_only_judge_profile(self):
        _, directory = self.review("pass")
        call = directory / "attempt-1"
        command = " ".join(self.launch(call))
        self.assertIn('default_permissions="mh_judge"', command)
        self.assertNotIn("--sandbox", self.launch(call))
        access = runtime.read_json(call / "request.json")["access"]
        self.assertTrue(access)
        self.assertNotIn(str(runtime.ROOT / "judge"), json.dumps(access))
        _, directory = self.review("pass", sandbox=False)
        command = self.launch(directory / "attempt-1")
        self.assertIn(("--sandbox", "read-only"), list(itertools.pairwise(command)))
        self.assertNotIn("mh_judge", " ".join(command))

    def test_retry_after_an_invalid_answer(self):
        for mode, category in (("invalid-then-pass", "PASS"), ("bad-schema-then-reject", "REJECT")):
            with self.subTest(mode=mode):
                result, directory = self.review(mode)
                self.assertEqual([result["category"], result["attempts"]], [category, 2])
                self.assertEqual([f["attempt"] for f in result["failed_attempts"]], [1])
                prompt = critic.render_prompt(STATEMENT, PROOF)
                first = directory / "attempt-1"
                self.assertEqual((first / "prompt.txt").read_text(encoding="utf-8"), prompt)
                raw = (first / "response.txt").read_text(encoding="utf-8")
                self.assertEqual(
                    (directory / "attempt-2" / "prompt.txt").read_text(encoding="utf-8"),
                    critic.retry_prompt(prompt, raw),
                )
                self.assertLessEqual(
                    CALL_FILES, {p.name for p in (directory / "attempt-2").iterdir()}
                )

    def test_a_provider_failure_is_waited_out_within_the_attempt(self):
        # Pause, never kill: the failed call starts again in the same attempt folder, with the
        # same prompt; the failed try's records are kept in failed-01/.
        with contextlib.redirect_stderr(io.StringIO()):
            result, directory = self.review("exit-then-fix")
        self.assertEqual([result["category"], result["attempts"]], ["PASS_WITH_FIX", 1])
        self.assertTrue((directory / "attempt-1" / "failed-01" / "error.json").is_file())
        self.assertFalse((directory / "attempt-1" / "error.json").exists())
        self.assertFalse((directory / "attempt-2").exists())
        self.assertEqual(result["failed_attempts"], [])

    def test_retry_after_a_timeout(self):
        result, directory = self.review("slow-then-pass", timeout=1)
        self.assertEqual([result["category"], result["attempts"]], ["PASS", 2])
        self.assertTrue((directory / "attempt-1" / "error.json").is_file())

    def test_two_failures_raise_an_infrastructure_error(self):
        for mode in ("invalid", "bad-schema", "empty", "invalid-then-empty"):
            with self.subTest(mode=mode):
                with self.assertRaises(runtime.InfrastructureError) as caught:
                    self.review(mode)
                directory = self.root / f"judge-{self.count:03d}"
                self.assertIn(str(directory), str(caught.exception))
                self.assertFalse((directory / "result.json").exists())
                self.assertTrue((directory / "attempt-2" / "prompt.txt").is_file())
                self.assertFalse((directory / "attempt-3").exists())
                error = runtime.read_json(directory / "error.json")
                self.assertEqual([f["attempt"] for f in error["failed_attempts"]], [1, 2])

    def test_refuses_a_used_folder_and_empty_input(self):
        _, directory = self.review("pass")
        with self.assertRaises(ValueError):
            critic.review(STATEMENT, PROOF, directory, settings())
        with self.assertRaises(ValueError):
            critic.review(STATEMENT, " \n", self.root / "empty-proof", settings())
        with self.assertRaises(ValueError):
            critic.review("", PROOF, self.root / "empty-statement", settings())

    def test_statement_and_proof_are_stripped_like_tcs_prover_text(self):
        result, directory = self.review("copy", proof=f"\n\n{PROOF}\n\n")
        self.assertEqual(result["category"], "PASS")
        self.assertEqual(
            (directory / "attempt-1" / "prompt.txt").read_text(encoding="utf-8"),
            critic.render_prompt(STATEMENT, PROOF),
        )

    def test_stand_in_picks_the_mode_by_proof_and_records_its_process(self):
        record = self.root / "record"
        record.mkdir()
        options = (
            f"--fake-by-proof={json.dumps({'consecutive': 'fix'})}",
            f"--fake-record={record}",
        )
        result, _ = self.review("reject", *options)
        self.assertEqual(result["category"], "PASS_WITH_FIX")
        result, _ = self.review("reject", *options, proof="Another proof of the claim.")
        self.assertEqual(result["category"], "REJECT")
        notes = [runtime.read_json(path) for path in record.glob("*.json")]
        self.assertEqual(len(notes), 2)
        self.assertTrue(all(note["end"] >= note["start"] for note in notes))

    def test_cancelled_review_makes_no_call(self):
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(runtime.InfrastructureError):
            self.review("pass", cancel_event=cancel)
        self.assertFalse((self.root / "judge-001" / "attempt-1").exists())

    def test_call_arguments(self):
        calls = []

        def fake_call(model, prompt, directory, workspace, **options):
            calls.append((model, prompt, directory, workspace, options))
            return json.dumps(answer())

        cancel = threading.Event()
        for sandbox in (True, False):
            with patch.object(runtime, "codex_call", fake_call):
                critic.review(
                    STATEMENT,
                    PROOF,
                    self.root / str(sandbox),
                    {},
                    sandbox=sandbox,
                    cancel_event=cancel,
                )
        for (model, prompt, directory, workspace, options), sandbox in zip(calls, (True, False)):
            self.assertEqual(model, critic.DEFAULTS)
            self.assertEqual(prompt, critic.render_prompt(STATEMENT, PROOF))
            self.assertEqual(directory, self.root / str(sandbox) / "attempt-1")
            self.assertEqual(workspace, self.root / str(sandbox) / "scratch")
            self.assertEqual(options["role"], "judge")
            self.assertEqual(options["output_schema"], directory / "schema.json")
            self.assertEqual(options["access"], runtime.Access() if sandbox else None)
            self.assertIs(options["cancel_event"], cancel)
        self.assertEqual(critic.DEFAULTS["timeout_seconds"], 3600)

    def test_cancel_during_the_first_call_stops_without_a_second(self):
        cancel = threading.Event()

        def cancelled_call(model, prompt, directory, workspace, **options):
            cancel.set()
            raise runtime.InfrastructureError("Evaluation cancelled")

        with (
            patch.object(runtime, "codex_call", cancelled_call),
            self.assertRaises(runtime.InfrastructureError),
        ):
            critic.review(STATEMENT, PROOF, self.root / "cancel", {}, cancel_event=cancel)
        self.assertFalse((self.root / "cancel" / "attempt-2").exists())


FAKE_CODEX = FAKE.with_name("fake_codex.py")
PROBE = r"""
import json, os, socket, sys

def attempt(kind, path):
    try:
        if kind == "read":
            open(path).read()
        elif kind == "write":
            open(path, "w").write("x")
        elif kind == "list":
            os.listdir(path)
        else:
            socket.create_connection(("127.0.0.1", 9), timeout=2).close()
        return "allowed"
    except OSError as error:
        return type(error).__name__

print(json.dumps({name: attempt(*target) for name, target in json.loads(sys.argv[1]).items()}))
"""


@unittest.skipUnless(
    sys.platform == "darwin" and runtime.sandbox_available(), "needs macOS and codex on PATH"
)
class SandboxTests(unittest.TestCase):
    """The profiles codex_call builds, enforced for real by `codex sandbox` (no model call)."""

    def setUp(self):
        # Under the home folder: everything under /private/tmp stays readable in any profile.
        (runtime.ROOT / "runs").mkdir(exist_ok=True)
        self.base = Path(tempfile.mkdtemp(prefix=".judge-sandbox-", dir=runtime.ROOT / "runs"))
        self.addCleanup(shutil.rmtree, self.base, True)

    def file(self, name, text="data"):
        path = self.base / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def sandboxed(self, name, entries, cwd, targets, network=False):
        """Each target's outcome under profile `name`: "allowed" or the OSError's class."""
        completed = subprocess.run(
            [
                "codex",
                "sandbox",
                "-P",
                name,
                "-C",
                str(cwd),
                *runtime.profile_arguments(name, entries, network),
                "--",
                os.path.realpath(getattr(sys, "_base_executable", sys.executable)),
                "-I",
                "-c",
                PROBE,
                json.dumps({key: [kind, str(path)] for key, (kind, path) in targets.items()}),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    def test_judge_reads_only_its_scratch_folder(self):
        judge = self.base / "run" / "judge" / "judge-001"
        critic.review(STATEMENT, PROOF, judge, settings("pass"))
        # The profile codex_call gave this judge call, rebuilt for the real codex command.
        request = runtime.read_json(judge / "attempt-1" / "request.json")
        executable = settings()["command"][0]
        self.assertEqual(
            request["access"]["filesystem"],
            runtime.profile_entries(runtime.Access(), workspace="read", executable=executable),
        )
        entries = runtime.profile_entries(runtime.Access(), workspace="read", executable="codex")
        scratch = judge / "scratch"
        visible = self.file("run/judge/judge-001/scratch/visible.txt")
        outcome = self.sandboxed(
            "mh_judge",
            entries,
            scratch,
            {
                "read scratch": ("read", visible),
                "write scratch": ("write", scratch / "new.txt"),
                "read judge prompt": ("read", critic.PROMPTS / "critic.md"),
                "read run folder": ("read", self.file("memory/secret.txt")),
                "connect": ("connect", ""),
            },
        )
        self.assertEqual(
            outcome,
            {
                "read scratch": "allowed",
                "write scratch": "PermissionError",
                "read judge prompt": "PermissionError",
                "read run folder": "PermissionError",
                "connect": "PermissionError",
            },
        )

    def test_proposer_can_neither_read_nor_touch_the_judge(self):
        import run

        config = {
            "storage": {
                "memory_dir": str(self.file("memory/m.md").parent),
                "answers_dir": str(self.file("answers/a.md").parent),
            },
            "benchmark": {"path": str(self.file("jobs/p.md").parent)},
            "proposer": {"papers_dir": str(self.base / "papers"), "network": False},
        }
        access = run.proposer_access(config)
        workspace = self.base / "run" / "workspace"
        workspace.mkdir(parents=True)
        # The profile codex_call gives the proposer, rebuilt for the real codex command.
        model = {
            "command": [sys.executable, "-B", str(FAKE_CODEX)],
            "model": "fake",
            "effort": "max",
            "timeout_seconds": 30,
            "web_search": "disabled",
        }
        call = self.base / "run" / "proposal-001"
        runtime.codex_call(model, "Task", call, workspace, role="proposer", access=access)
        self.assertEqual(
            runtime.read_json(call / "request.json")["access"]["filesystem"],
            runtime.profile_entries(access, workspace="write", executable=sys.executable),
        )
        entries = runtime.profile_entries(access, workspace="write", executable="codex")
        judge = runtime.ROOT / "judge"
        records = self.file("run/judge/harness1/problem_p/evaluation/judge-001/result.json", "{}")
        self.addCleanup(lambda: (judge / "planted.txt").unlink(missing_ok=True))
        outcome = self.sandboxed(
            "mh_proposer",
            entries,
            workspace,
            {
                "read memory": ("read", self.base / "memory" / "m.md"),
                "read answers": ("read", self.base / "answers" / "a.md"),
                "read problems": ("read", self.base / "jobs" / "p.md"),
                "write papers": ("write", self.base / "papers" / "note.md"),
                "list judge": ("list", judge),
                "read judge prompt": ("read", judge / "prompts" / "critic.md"),
                "read judge code": ("read", judge / "critic.py"),
                "write judge": ("write", judge / "planted.txt"),
                "read judge records": ("read", records),
                "write judge records": ("write", records.with_name("planted.json")),
            },
            network=access.network,
        )
        self.assertEqual(
            outcome,
            {
                "read memory": "allowed",
                "read answers": "allowed",
                "read problems": "allowed",
                "write papers": "allowed",
                "list judge": "PermissionError",
                "read judge prompt": "PermissionError",
                "read judge code": "PermissionError",
                "write judge": "PermissionError",
                "read judge records": "PermissionError",
                "write judge records": "PermissionError",
            },
        )


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="judge-cli-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.problem = self.root / "problem.md"
        self.problem.write_text(STATEMENT + "\n", encoding="utf-8")
        self.proof = self.root / "proof.md"
        self.proof.write_text(PROOF, encoding="utf-8")

    def cli(self, mode, output, *extra):
        command = [sys.executable, "-B", str(FAKE), f"--fake-judge={mode}"]
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(CRITIC),
                "--problem",
                str(self.problem),
                "--proof",
                str(self.proof),
                "--output",
                str(output),
                "--command",
                json.dumps(command),
                "--timeout",
                "30",
                *extra,
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            cwd=self.root,
            timeout=120,
            check=False,
        )

    def test_prints_the_result(self):
        output = self.root / "out"
        completed = self.cli("fix", output, "--no-sandbox", "--effort", "low", "--model", "m")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = json.loads(completed.stdout)
        self.assertEqual([result["score"], result["category"]], [1, "PASS_WITH_FIX"])
        self.assertEqual([result["model"], result["effort"]], ["m", "low"])
        self.assertEqual(runtime.read_json(output / "result.json"), result)
        launch = runtime.read_json(output / "attempt-1" / "launch.json")
        self.assertEqual(launch["timeout_seconds"], 30)

    def test_failure_exits_nonzero(self):
        completed = self.cli("invalid", self.root / "bad", "--no-sandbox")
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(completed.stdout, "")
        self.assertIn("error: The judge failed twice", completed.stderr)
        completed = self.cli("pass", self.root / "bad", "--no-sandbox")
        self.assertEqual(completed.returncode, 1)
        self.assertIn("already holds a review", completed.stderr)

    def test_shell_style_command_and_defaults(self):
        command = f"{sys.executable} -B {FAKE} --fake-judge=reject"
        parsed = critic.command_argument(command)
        self.assertEqual(parsed, [sys.executable, "-B", str(FAKE), "--fake-judge=reject"])
        self.assertEqual(critic.command_argument('["codex"]'), ["codex"])
        self.assertEqual(critic.seconds("0"), 0)
        self.assertEqual(critic.seconds("2.5"), 2.5)
        completed = subprocess.run(
            [sys.executable, "-B", str(CRITIC), "--help"],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(completed.returncode, 0)
        for flag in ("--problem", "--proof", "--output", "--model", "--effort", "--timeout"):
            self.assertIn(flag, completed.stdout)
        self.assertIn("--no-sandbox", completed.stdout)


if __name__ == "__main__":
    unittest.main()
