"""The command line (check, search, solve, judge), preflight, and a search in the real OS sandbox.

Stand-ins replace every model CLI. The sandboxed search uses `codex sandbox`, which runs a command
under Codex's seatbelt profile and makes no model call.
"""

import contextlib
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import test_baseline
import yaml
from test_baseline import FAKE, FAKE_JUDGE

import run
import runtime

FAKE_CLAUDE = Path(__file__).with_name("fake_claude.py").resolve()


class CommandTests(unittest.TestCase):
    setUp = test_baseline.BaselineTests.setUp
    file = test_baseline.BaselineTests.file

    def workflow(self, change=None):
        """A workflow file whose every command is an offline stand-in."""
        self.file("jobs/p1.md", "Problem one")
        self.file("jobs/p2.md", "Problem two")
        settings = yaml.safe_load(test_baseline.WORKFLOW)
        settings["benchmark"]["path"] = "jobs"
        settings["proposer"]["command"] = [sys.executable, "-B", str(FAKE)]
        settings["target"] = {"command": [sys.executable, "-B", str(FAKE)], "model": "fake"}
        settings["judge"] = {
            "command": [sys.executable, "-B", str(FAKE_JUDGE), "--fake-judge=fix"],
            "timeout_seconds": 10,
        }
        if change:
            change(settings)
        return self.file("workflow.yaml", yaml.safe_dump(settings))

    def main(self, *arguments):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = run.main(list(arguments))
        return code, output.getvalue(), errors.getvalue()

    def test_check_reports_the_problem_set(self):
        code, output, _ = self.main("check", "--config", str(self.workflow()))
        self.assertEqual(code, 0)
        self.assertIn(f"Configuration OK: 2 problems in {self.root / 'jobs'}; whole set", output)
        self.assertIn("Proposer: gpt-6.1-sol (codex, effort max).", output)
        self.assertIn("Students: fake (codex, effort max). Sandbox: off.", output)
        self.assertIn("Round 1: written by the proposer.", output)
        self.assertIn("No model calls were made", output)
        sampled = self.workflow(lambda s: s["benchmark"].update(batch_size=1))
        self.assertIn(
            "a fresh random sample of 1 each round", self.main("check", "--config", str(sampled))[1]
        )
        claude = self.workflow(
            lambda s: s["proposer"].update(
                backend="claude",
                command=[sys.executable, "-B", str(runtime.ROOT / "tests" / "fake_claude.py")],
                model="claude-opus-5-5",
                ultracode=True,
            )
        )
        self.assertIn(
            "Proposer: claude-opus-5-5 (claude, effort max, ultracode on).",
            self.main("check", "--config", str(claude))[1],
        )
        seeded = self.workflow(
            lambda s: s["search"].update(seed_harness=str(runtime.ROOT / "seeds" / "tcs_prover"))
        )
        code, output, _ = self.main("check", "--config", str(seeded))
        self.assertEqual(code, 0)
        self.assertIn(f"Round 1: the seed harness {runtime.ROOT / 'seeds' / 'tcs_prover'}.", output)

    def test_private_folders_under_tmp_are_reported(self):
        config = run.load_config(self.workflow())
        self.assertEqual(run.exposed_folders(config), [])
        config["storage"]["memory_dir"] = "/tmp/mh-memory"
        self.assertEqual(run.exposed_folders(config), [Path("/tmp/mh-memory")])

    def test_preflight_failures_make_no_call(self):
        cases = (
            (
                lambda s: s["proposer"].update(command=["no-such-codex-command"]),
                "Executable not found for proposer",
            ),
            (
                lambda s: s["judge"].update(command=["no-such-codex-command"]),
                "Executable not found for judge",
            ),
            (
                lambda s: s.update(target2={"backend": "claude", "command": ["no-such-claude"]}),
                "Executable not found for target2",
            ),
            (lambda s: s["benchmark"].update(path=""), "Set benchmark.path"),
            (lambda s: s["benchmark"].update(path="empty"), "No problems found"),
            (lambda s: s["search"].update(seed_harness="missing-seed"), "seed_harness must be"),
            (
                lambda s: s.update(
                    target2={
                        "backend": "claude",
                        "model": "gpt-6-luna",
                        "command": [sys.executable],
                    }
                ),
                "Claude model",
            ),
        )
        (self.root / "empty").mkdir()
        for change, message in cases:
            with self.subTest(message=message), patch.object(run.subprocess, "Popen") as popen:
                code, _, errors = self.main("check", "--config", str(self.workflow(change)))
                self.assertEqual(code, 1)
                self.assertIn(message, errors)
                popen.assert_not_called()
        sandboxed = self.workflow(lambda s: s["search"].update(sandbox=True))
        with patch.object(run, "sandbox_available", return_value=False):
            code, _, errors = self.main("check", "--config", str(sandboxed))
        self.assertEqual(code, 1)
        self.assertIn("search.sandbox needs the codex command", errors)
        with patch.object(run, "sandbox_available", return_value=True):
            self.assertEqual(self.main("check", "--config", str(sandboxed))[0], 0)

    def test_solve_runs_the_harness_with_both_students(self):
        def two_students(settings):
            settings["target2"] = {
                "backend": "claude",
                "command": [sys.executable, "-B", str(FAKE_CLAUDE)],
                "model": "fake-claude",
                "effort": "high",
            }

        workflow = self.workflow(two_students)
        harness = self.file(
            "bundle/harness.py",
            "def solve(problem, llm):\n"
            "    assert llm.models == ['fake', 'fake-claude'], llm.models\n"
            "    return llm(problem) + ' / ' + llm(problem, model=llm.models[1], effort='low')\n",
        )
        problem = self.file("problem.md", "Prove it.")
        output = self.root / "solved"
        code, printed, errors = self.main(
            "solve", "--config", str(workflow), "--harness", str(harness),
            "--problem", str(problem), "--output", str(output),
        )  # fmt: skip
        self.assertEqual(code, 0, errors)
        self.assertEqual((output / "proof.md").read_text(), "fake proof 1 / fake Claude proof 2")
        result = json.loads(printed.splitlines()[0])
        self.assertEqual((result["status"], result["calls"]), ("ok", 2))
        self.assertEqual(set(result["usage"]), {"fake", "fake-claude"})
        self.assertEqual(
            runtime.read_json(output / "call-001" / "request.json")["backend"], "codex"
        )
        claude = runtime.read_json(output / "call-002" / "request.json")
        self.assertEqual((claude["backend"], claude["model"]["effort"]), ("claude", "low"))
        self.assertEqual((output / "work" / "problem.md").read_text(), "Prove it.")
        self.assertIn(f"Proof: {output / 'proof.md'}", printed)
        code, _, errors = self.main(
            "solve", "--config", str(workflow), "--harness", str(harness),
            "--problem", str(problem), "--output", str(output),
        )  # fmt: skip
        self.assertEqual(code, 1)
        self.assertIn("Output directory must be new or empty", errors)
        code, _, errors = self.main(
            "solve", "--config", str(workflow), "--harness", str(harness),
            "--problem", str(problem), "--output", str(harness.parent / "out"),
        )  # fmt: skip
        self.assertEqual(code, 1)
        self.assertIn("outside the folder that holds the harness", errors)
        failing = self.file("failing/harness.py", "def solve(problem, llm):\n    return ''\n")
        code, printed, _ = self.main(
            "solve", "--config", str(workflow), "--harness", str(failing),
            "--problem", str(problem), "--output", str(self.root / "failed"),
        )  # fmt: skip
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(printed)["status"], "candidate_error")

    def test_judge_reviews_one_proof_with_the_workflow_settings(self):
        workflow = self.workflow()
        problem = self.file("problem.md", "Prove that 1 + 1 = 2.")
        proof = self.file("proof.md", "By the definition of addition, 1 + 1 = 2.")
        output = self.root / "judged"
        code, printed, errors = self.main(
            "judge", "--config", str(workflow), "--problem", str(problem),
            "--proof", str(proof), "--output", str(output),
        )  # fmt: skip
        self.assertEqual(code, 0, errors)
        result = json.loads(printed.splitlines()[0])
        self.assertEqual((result["score"], result["category"]), (1, "PASS_WITH_FIX"))
        self.assertIn("Verdict: PASS_WITH_FIX (score 1)", printed)
        self.assertEqual(runtime.read_json(output / "result.json")["category"], "PASS_WITH_FIX")
        prompt = (output / "attempt-1" / "prompt.txt").read_text()
        self.assertIn("By the definition of addition", prompt)
        request = runtime.read_json(output / "attempt-1" / "request.json")
        self.assertEqual((request["role"], request["model"]["timeout_seconds"]), ("judge", 10))
        code, _, errors = self.main(
            "judge", "--config", str(workflow), "--problem", str(problem),
            "--proof", str(proof), "--output", str(output),
        )  # fmt: skip
        self.assertEqual(code, 1)
        self.assertIn("Output directory must be new or empty", errors)
        broken = self.workflow(lambda s: s["judge"].update(command=["no-such-codex-command"]))
        code, _, errors = self.main(
            "judge", "--config", str(broken), "--problem", str(problem),
            "--proof", str(proof), "--output", str(self.root / "never"),
        )  # fmt: skip
        self.assertEqual(code, 1)
        self.assertIn("Executable not found for judge", errors)

    def test_search_subcommand_and_resume(self):
        workflow = self.workflow(lambda s: s["search"].update(iterations=1))
        code, output, errors = self.main("search", "--config", str(workflow))
        self.assertEqual(code, 0, errors)
        self.assertIn("Exported harness:", output)
        code, _, errors = self.main("search", "--config", str(workflow))
        self.assertEqual(code, 1)
        self.assertIn("use --resume", errors)
        code, _, errors = self.main("search", "--config", str(workflow), "--resume")
        self.assertEqual(code, 0, errors)


@unittest.skipUnless(runtime.sandbox_available(), "needs the codex command (codex sandbox)")
class SandboxedSearchTests(unittest.TestCase):
    """One search with the OS sandbox on. The folder sits under the home directory, where the
    sandbox denies what it does not grant (/private/tmp is always open)."""

    def setUp(self):
        (runtime.ROOT / "runs").mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="test-sandbox-", dir=runtime.ROOT / "runs"))
        self.addCleanup(shutil.rmtree, self.root, True)

    file = test_baseline.BaselineTests.file

    def test_harness_sees_only_its_episode(self):
        self.file("jobs/p1.md", "Problem one")
        self.file("answers/p1.md", "The secret reference answer")
        self.file("papers/INDEX.md", "# Library\n")
        settings = yaml.safe_load(test_baseline.WORKFLOW)
        settings["benchmark"]["path"] = "jobs"
        settings["search"].update(iterations=1, sandbox=True)
        settings["proposer"]["papers_dir"] = "papers"
        config = run.load_config(self.file("workflow.yaml", yaml.safe_dump(settings)))
        config["proposer"] = {
            **test_baseline.proposer(),
            "papers_dir": config["proposer"]["papers_dir"],
        }
        config["target"] = test_baseline.model()
        config["judge"] = test_baseline.judge("pass")
        probes = {
            "answers": self.root / "answers",
            "memory": self.root / "memory",
            "problems": self.root / "jobs",
            "judge": runtime.ROOT / "judge",
            "runner": runtime.ROOT,
        }
        outside = self.root / "escape.txt"
        harness = (
            "from pathlib import Path\n"
            f"PROBES = { ({k: str(v) for k, v in probes.items()})!r}\n"
            "def solve(problem, llm):\n"
            "    lines = []\n"
            "    for name, path in PROBES.items():\n"
            "        try:\n"
            "            list(Path(path).iterdir())\n"
            "            lines.append(name + ' readable')\n"
            "        except OSError:\n"
            "            lines.append(name + ' denied')\n"
            "    try:\n"
            f"        Path({str(outside)!r}).write_text('x')\n"
            "        lines.append('outside writable')\n"
            "    except OSError:\n"
            "        lines.append('outside denied')\n"
            "    Path('own-note.md').write_text('mine')\n"
            "    return llm(problem) + '\\n' + '\\n'.join(lines)\n"
        )
        propose = run.codex_call

        def write(model, prompt, directory, workspace, **options):
            response = propose(model, prompt, directory, workspace, **options)
            (workspace / "src" / "harness.py").write_text(harness)
            return response

        with patch.object(run, "codex_call", side_effect=write):
            test_baseline.BaselineTests.search(self, config)
        evaluation = self.root / "memory/harness1/problem_p1/evaluation_harness1_challenger"
        solver = runtime.read_json(evaluation / "solver-001" / "result.json")
        self.assertEqual((solver["status"], solver["sandbox"]), ("ok", "codex"))
        launch = runtime.read_json(evaluation / "solver-001" / "launch.json")
        self.assertEqual(launch["command"][1:3], ["sandbox", "-P"])
        proof = (evaluation / "solution.md").read_text().splitlines()
        self.assertEqual(proof[0], "fake proof 1")
        self.assertEqual(proof[1:], [f"{name} denied" for name in probes] + ["outside denied"])
        self.assertFalse(outside.exists())
        self.assertEqual((evaluation / "solver-001" / "work" / "own-note.md").read_text(), "mine")
        self.assertEqual(runtime.read_json(evaluation / "result.json")["category"], "PASS")
        request = runtime.read_json(self.root / "memory/harness1/proposal-001/request.json")
        self.assertEqual(request["access"]["sandbox"], "permission_profile")
        judged = self.root / "run" / "judge" / "harness1" / "problem_p1"
        judge_request = next(judged.glob("*/judge-001/attempt-1/request.json"))
        self.assertEqual(runtime.read_json(judge_request)["access"]["profile"], "mh_judge")
        self.assertEqual(list((self.root / "run" / "sandbox").iterdir()), [])
        self.assertFalse(os.path.exists(self.root / "memory" / "harness1" / "src" / ".work"))


if __name__ == "__main__":
    unittest.main()
