"""Offline tests of the search loop and the call records: stand-in proposer, base models and judge.

No model service, network or web request is made: every command is one of the fakes in tests/.
"""

import contextlib
import copy
import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_runtime import fast_retries

import research
import run
import runtime
import storage

FAKE = Path(__file__).with_name("fake_codex.py").resolve()
FAKE_JUDGE = Path(__file__).with_name("fake_codex_judge.py").resolve()
# A complete workflow; config() replaces every command with an offline stand-in.
WORKFLOW = """\
workflow: [sample, propose, evaluate, select]
benchmark:
  path: problems.csv
search:
  iterations: 2
  run_dir: run
  seed_harness: ''
  sandbox: false
storage:
  memory_dir: memory
  answers_dir: answers
proposer:
  papers_dir: ''
  web_search: disabled
  network: false
target: {}
judge: {}
"""


def model(mode="ok"):
    """An offline Codex base model (tests/fake_codex.py)."""
    return {
        "backend": "codex",
        "command": [sys.executable, "-B", str(FAKE), f"--fake-mode={mode}"],
        "model": "fake",
        "effort": "xhigh",
        "reasoning_summary": "auto",
        "timeout_seconds": 10,
        "windows_sandbox": "unelevated",
        "tools": True,
        "web_search": "live",
        "compact_tokens": 0,
        "price_input": 10.0,
        "price_cached_input": 1.0,
        "price_cache_write": 12.5,
        "price_output": 50.0,
    }


def proposer(mode="ok"):
    """An offline Codex proposer: it writes src/harness.py when it finds context.json."""
    return {
        "command": [sys.executable, "-B", str(FAKE), f"--fake-mode={mode}"],
        "model": "fake-proposer",
        "effort": "max",
        "reasoning_summary": "auto",
        "timeout_seconds": 10,
        "windows_sandbox": "unelevated",
        "papers_dir": "",
        "web_search": "disabled",
        "network": False,
    }


def refused():
    """A base model whose provider refuses every request (HTTP 400): a permanent failure, which ends
    the episode at once (transient ones are waited out without a limit)."""
    student = model("fail-then-ok")
    student["command"] += ["--fake-status=400", "--fake-failures=99"]
    return student


def judge(mode="pass"):
    """The real critic, with an offline Codex stand-in (tests/fake_codex_judge.py)."""
    return {
        "command": [sys.executable, "-B", str(FAKE_JUDGE), f"--fake-judge={mode}"],
        "model": "fake-judge",
        "effort": "max",
        "reasoning_summary": "auto",
        "timeout_seconds": 10,
        "web_search": "live",
    }


def review(score=1, category=None):
    """What run.judge_proof returns, for tests that replace it."""
    category = category or ("PASS" if score else "REJECT")
    return {
        "score": score,
        "category": category,
        "verdict": "pass" if score else "reject",
        "edits": "applied" if category == "PASS_WITH_FIX" else "none",
        "bugs": "" if score else "The key step is unjustified.",
        "solution": "The repaired proof." if category == "PASS_WITH_FIX" else "",
    }


def reviews(*scores):
    return [review(score) for score in scores]


class BaselineTests(unittest.TestCase):
    def setUp(self):
        fast_retries(self)
        self.temporary = tempfile.TemporaryDirectory(prefix="tcs-baseline-test-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()

    def candidate(self, iteration):
        return self.root / "memory" / f"harness{int(iteration)}"

    def evaluation(self, harness, comparison, role, index=1):
        batch = runtime.read_json(self.candidate(comparison) / "batch.json")
        return (
            self.candidate(harness)
            / storage.problem_folder(batch[index - 1]["id"])
            / f"evaluation_harness{comparison}_{role}"
        )

    def judge_folder(self, evaluation):
        """Where the run keeps the judge's records of one evaluation folder."""
        return self.root / "run" / "judge" / Path(*evaluation.parts[-3:])

    def file(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def config(self):
        self.file("problems.csv", "id,problem_statement\na,Problem A\nb,Problem B\n")
        config = run.load_config(self.file("workflow.yaml", WORKFLOW))
        config["proposer"] = proposer()
        config["target"] = model()
        config["judge"] = judge()
        return config

    def search(self, config, *, resume=False):
        with contextlib.redirect_stdout(io.StringIO()):
            return run.search(config, resume=resume)

    def harness(self, source, *, target=None, limit=0, timeout=10, name="episode"):
        candidate = self.file("bundle/harness.py", source)
        return runtime.run_harness(
            candidate,
            "Problem",
            [target or model()],
            {"max_calls": limit, "problem_timeout_seconds": timeout, "max_parallel_calls": 2},
            self.root / name,
            sandbox_root=self.root / "sandbox",
            sandbox=False,
        )

    def call(self, target, name="call", **options):
        workspace = self.root / "scratch"
        workspace.mkdir(exist_ok=True)
        return runtime.codex_call(target, "Fake task", self.root / name, workspace, **options)

    def switchable_judge(self, mode):
        """A judge command whose fake mode can change between runs without changing the config."""
        state = self.file("judge-mode.txt", mode)
        wrapper = self.file(
            "fake_judge_wrapper.py",
            "import runpy, sys\nfrom pathlib import Path\n"
            f"mode = Path({str(state)!r}).read_text().strip()\n"
            f"sys.argv = [{str(FAKE_JUDGE)!r}, '--fake-judge=' + mode, *sys.argv[1:]]\n"
            f"runpy.run_path({str(FAKE_JUDGE)!r}, run_name='__main__')\n",
        )
        return {**judge(), "command": [sys.executable, "-B", str(wrapper)]}

    # --- The search loop with every stand-in, nothing replaced -----------------------------

    def test_two_rounds_offline_end_to_end(self):
        config = self.config()
        best = self.search(config)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual([r["status"] for r in rounds], ["complete", "complete"])
        self.assertEqual(rounds[0]["decision"]["rule"], "first")
        self.assertEqual(rounds[0]["challenger_scores"]["solved"], 2)
        # Round 2's challenger makes two calls per problem: it solves as many at twice the cost.
        second = rounds[1]
        self.assertEqual(second["challenger_scores"]["solved"], 2)
        self.assertEqual(second["incumbent_scores"]["solved"], 2)
        self.assertEqual(second["challenger_scores"]["calls"], 4)
        self.assertEqual(second["incumbent_scores"]["calls"], 2)
        self.assertEqual(second["decision"]["winner"], "incumbent")
        self.assertEqual(second["decision"]["rule"], "cost")
        self.assertEqual(second["winner"], 1)
        # The incumbent is not run again: its round-1 evaluations are reused.
        self.assertEqual(
            second["incumbent_evaluations"],
            {
                "a": "harness1/problem_a/evaluation_harness1_challenger",
                "b": "harness1/problem_b/evaluation_harness1_challenger",
            },
        )
        self.assertEqual(list(self.root.glob("memory/*/problem_*/evaluation_harness2_inc*")), [])
        manifest = runtime.read_json(best.parent / "manifest.json")
        self.assertEqual(manifest["harness"], "harness1")
        self.assertIn("solves more problems", manifest["selection"])
        self.assertEqual(best.read_bytes(), (self.candidate(1) / "src/harness.py").read_bytes())
        evaluation = self.evaluation(1, 1, "challenger")
        result = runtime.read_json(evaluation / "result.json")
        self.assertEqual(
            list(result),
            [
                "id",
                "score",
                "category",
                "calls",
                "seconds",
                "cost_usd",
                "tokens",
                "memory_peak_mb",
                "memory",
                "usage",
                "solver_dir",
                "judge_dir",
            ],
        )
        self.assertEqual((result["id"], result["score"], result["category"]), ("a", 1, "PASS"))
        self.assertEqual(result["solver_dir"], "solver-001")
        self.assertEqual(result["usage"]["fake"]["calls"], 1)
        self.assertGreater(result["tokens"]["weighted"], 0)
        self.assertEqual(result["tokens"]["total"], 1500)  # tests/fake_codex.py's USAGE
        self.assertEqual((evaluation / "solution.md").read_text(), "fake proof 1")
        self.assertEqual((evaluation / "problem.md").read_text(), "Problem A")
        self.assertEqual((evaluation / "solver-001/work/problem.md").read_text(), "Problem A")
        self.assertEqual((evaluation / "solver-001/work/counter.txt").read_text(), "1")
        self.assertEqual(
            runtime.read_json(evaluation / "verdict.json"),
            {"score": 1, "category": "PASS", "verdict": "pass", "edits": "none", "bugs": ""},
        )
        self.assertFalse((evaluation / "judge-fixed-proof.md").exists())
        # The judge's records live in the run folder only.
        judged = self.judge_folder(evaluation) / "judge-001"
        self.assertEqual(Path(result["judge_dir"]), judged)
        self.assertEqual(runtime.read_json(judged / "result.json")["category"], "PASS")
        self.assertIn("fake proof 1", (judged / "attempt-1" / "prompt.txt").read_text())
        self.assertEqual(list(self.root.glob("memory/**/judge-*")), [])
        self.assertEqual(list(self.root.glob("memory/**/attempt-*")), [])
        instructions = (runtime.ROOT / "judge/prompts/critic.md").read_text().strip()[:200]
        for path in (self.root / "memory").rglob("*"):
            if path.is_file():
                self.assertNotIn(instructions, path.read_text(errors="replace"), path)
        # Episodes are removed once they are copied into memory.
        self.assertEqual(list((self.root / "run" / "sandbox").iterdir()), [])

    def test_judge_fix_and_reject_reach_memory(self):
        for mode, category, score in (("fix", "PASS_WITH_FIX", 1), ("reject", "REJECT", 0)):
            with self.subTest(mode=mode):
                self.setUp()
                config = self.config()
                config["search"]["iterations"] = 1
                config["judge"] = judge(mode)
                self.search(config)
                evaluation = self.evaluation(1, 1, "challenger")
                verdict = runtime.read_json(evaluation / "verdict.json")
                self.assertEqual((verdict["category"], verdict["score"]), (category, score))
                judged = runtime.read_json(self.judge_folder(evaluation) / "judge-001/result.json")
                fixed = evaluation / "judge-fixed-proof.md"
                if mode == "fix":
                    self.assertEqual(verdict["edits"], "applied")
                    self.assertEqual(fixed.read_text(), judged["solution"])
                    self.assertIn("Fix:", fixed.read_text())
                else:
                    self.assertIn("unjustified", verdict["bugs"])
                    self.assertFalse(fixed.exists())
                self.assertNotIn("solution", verdict)
                scores = runtime.read_json(self.candidate(1) / "result.json")["challenger_scores"]
                self.assertEqual(scores["solved"], 2 * score)
                self.assertEqual(scores["pass_with_fix" if score else "reject"], 2)

    def test_judge_infrastructure_failure_stops_unscored_and_resume_rejudges(self):
        config = self.config()
        config["search"]["iterations"] = 1
        # Two unusable answers (a provider failure would be waited out instead).
        config["judge"] = self.switchable_judge("empty")
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(runtime.InfrastructureError, "Judge failed"),
        ):
            self.search(config)
        evaluation = self.evaluation(1, 1, "challenger")
        self.assertTrue((evaluation / "solver.json").is_file())
        self.assertTrue((evaluation / "solver-001" / "proof.md").is_file())
        self.assertFalse((evaluation / "result.json").exists())
        self.assertFalse((evaluation / "verdict.json").exists())
        self.assertFalse((self.candidate(1) / "result.json").exists())
        failed = self.judge_folder(evaluation) / "judge-001"
        self.assertTrue((failed / "error.json").is_file())
        self.assertEqual(
            sorted(p.name for p in failed.glob("attempt-*")), ["attempt-1", "attempt-2"]
        )
        self.file("judge-mode.txt", "pass")
        with patch.object(run, "run_harness", wraps=run.run_harness) as solver:
            best = self.search(config, resume=True)
        self.assertTrue(best.is_file())
        # Problem a keeps its proof; only b, which never ran, is solved now.
        self.assertEqual([call.args[1] for call in solver.call_args_list], ["Problem B"])
        result = runtime.read_json(evaluation / "result.json")
        self.assertEqual(
            (result["score"], result["judge_dir"]), (1, str(failed.parent / "judge-002"))
        )
        self.assertEqual(len(list(evaluation.glob("solver-*"))), 1)

    def test_harness_failure_scores_zero_without_the_judge(self):
        config = self.config()
        config["search"]["iterations"] = 1
        call = run.codex_call

        def failing(*args, **kwargs):
            response = call(*args, **kwargs)
            (args[3] / "src" / "harness.py").write_text(
                "def solve(problem, llm):\n    raise RuntimeError('no idea')\n"
            )
            return response

        with (
            patch.object(run, "codex_call", side_effect=failing),
            patch.object(run, "judge_proof", side_effect=AssertionError("nothing to judge")),
        ):
            self.search(config)
        evaluation = self.evaluation(1, 1, "challenger")
        result = runtime.read_json(evaluation / "result.json")
        self.assertEqual((result["score"], result["category"]), (0, "HARNESS_FAILURE"))
        self.assertIn("no idea", result["error"])
        self.assertFalse((evaluation / "solution.md").exists())
        self.assertIn("no idea", (evaluation / "solver-001" / "harness.log").read_text())
        scores = runtime.read_json(self.candidate(1) / "result.json")["challenger_scores"]
        self.assertEqual((scores["solved"], scores["harness_failures"]), (0, 2))

    def test_a_problem_over_a_limit_scores_zero_without_the_judge(self):
        # One fake call is 2,005 weighted tokens; the time case makes it take 5 s.
        cases = (
            ("tokens", "problem_token_limit", 1000, [], 2005.0),
            ("time", "problem_timeout_seconds", 1.5, ["--fake-sleep=5"], 0),
        )
        for limit, setting, value, extra, weighted in cases:
            with self.subTest(limit=limit):
                self.setUp()
                config = self.config()
                config["search"]["iterations"] = 1
                config["limits"][setting] = value
                config["target"]["command"] += extra
                with patch.object(run, "judge_proof", side_effect=AssertionError("not judged")):
                    best = self.search(config)
                self.assertTrue(best.is_file())
                evaluation = self.evaluation(1, 1, "challenger")
                result = runtime.read_json(evaluation / "result.json")
                self.assertEqual((result["score"], result["category"]), (0, "LIMIT_EXCEEDED"))
                self.assertEqual((result["limit"], result["limit_value"]), (limit, value))
                self.assertGreaterEqual(result["used"], value)
                self.assertEqual(result["tokens"]["weighted"], weighted)
                self.assertNotIn("error", result)
                # No output: nothing to judge, no solution, no verdict, no partial proof.
                for name in ("solution.md", "verdict.json"):
                    self.assertFalse((evaluation / name).exists(), name)
                attempt = evaluation / "solver-001"
                self.assertFalse((attempt / "proof.md").exists())
                stopped = runtime.read_json(attempt / "result.json")
                self.assertEqual((stopped["status"], stopped["limit"]), ("limit", limit))
                self.assertEqual(runtime.read_json(evaluation / "solver.json")["status"], "limit")
                scores = runtime.read_json(self.candidate(1) / "result.json")["challenger_scores"]
                self.assertEqual(
                    (scores["solved"], scores["limit_exceeded"], scores["harness_failures"]),
                    (0, 2, 0),
                )
                # A finished, scored result: a resume does not run it again.
                with (
                    patch.object(run, "run_harness", side_effect=AssertionError("not again")),
                    patch.object(run, "judge_proof", side_effect=AssertionError("not judged")),
                ):
                    self.search(config, resume=True)
                self.assertEqual(len(list(evaluation.glob("solver-*"))), 1)

    # --- Resume and identity ----------------------------------------------------------------

    def test_resume_rejects_changed_inputs_and_candidate(self):
        config = self.config()
        self.search(config)
        state = runtime.read_json(self.root / "run" / "run.json")
        identity = state["identity"]
        self.assertEqual(
            set(identity), {"config", "benchmark_sha256", "judge_sha256", "source_sha256"}
        )
        self.assertIn("critic.py", identity["judge_sha256"])
        self.assertIn("prompts/critic.md", identity["judge_sha256"])
        self.assertEqual(set(identity["source_sha256"]), set(run.SOURCES))
        self.assertEqual(
            set(run.SOURCES),
            {
                "run.py",
                "runtime.py",
                "storage.py",
                "resources.py",
                "limits.py",
                "appserver.py",
                "goal.py",
            },
        )
        # What may change between rounds is recorded, not compared.
        self.assertNotIn("proposer", identity["config"])
        self.assertNotIn("iterations", identity["config"]["search"])
        self.assertNotIn("evaluation_workers", identity["config"]["search"])
        self.assertEqual(
            set(state["soft"]),
            {
                "at",
                "proposer",
                "iterations",
                "evaluation_workers",
                "token_weights",
                "answers_sha256",
                "source_sha256",
            },
        )
        self.assertNotIn("price_input", identity["config"]["target"])
        self.assertEqual(
            set(state["soft"]["source_sha256"]),
            {"research.py", "prompts/proposer.md", "prompts/proposer_research.md"},
        )
        altered = copy.deepcopy(config)
        altered["target"]["timeout_seconds"] += 1
        with self.assertRaisesRegex(
            ValueError,
            "Resume requires unchanged settings: settings: target.timeout_seconds: 10 -> 11",
        ):
            self.search(altered, resume=True)
        problems = self.root / "problems.csv"
        original = problems.read_text()
        problems.write_text(original + "c,Problem C\n")
        with self.assertRaisesRegex(
            ValueError, "Resume requires unchanged problem set: problem set: the file's contents"
        ):
            self.search(config, resume=True)
        problems.write_text(original)
        self.search(config, resume=True)
        (self.candidate(1) / "src" / "harness.py").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.search(config, resume=True)

    def test_resume_rejects_changed_judge(self):
        config = self.config()
        self.search(config)
        bundle = run.bundle_hashes

        def changed(directory, **kwargs):
            hashes = bundle(directory, **kwargs)
            if directory == runtime.ROOT / "judge":
                hashes["prompts/critic.md"] = "changed"
            return hashes

        with (
            patch.object(run, "bundle_hashes", side_effect=changed),
            self.assertRaisesRegex(
                ValueError, "Resume requires unchanged judge: judge: prompts/critic.md was changed"
            ),
        ):
            self.search(config, resume=True)

    def test_missing_new_proposal_does_not_reuse_old_harness(self):
        config = self.config()
        config["proposer"]["command"] = proposer("missing_second")["command"]
        with self.assertRaises(runtime.InfrastructureError):
            self.search(config)
        candidate = self.candidate(2)
        self.assertFalse((candidate / "src" / "harness.py").exists())
        self.assertFalse((candidate / "result.json").exists())
        self.assertTrue((candidate / "proposal-001" / "previous-src" / "harness.py").exists())

    def test_invalid_candidates_are_feedback_not_infrastructure_errors(self):
        config = self.config()
        config["proposer"]["command"] = proposer("invalid")["command"]
        with self.assertRaisesRegex(ValueError, "No valid candidate"):
            self.search(config)
        results = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual([r["status"] for r in results], ["invalid", "invalid"])
        self.assertEqual([r["winner"] for r in results], [None, None])
        self.assertEqual([r["decision"] for r in results], [None, None])
        self.assertTrue(all(r["error"] for r in results))

    def test_invalid_first_candidate_does_not_initialize_incumbent(self):
        config = self.config()
        config["proposer"]["command"] = proposer("invalid_first")["command"]
        with patch.object(run, "judge_proof", return_value=review(1)) as judged:
            best = self.search(config)
        self.assertEqual(judged.call_count, 2)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertIsNone(rounds[1]["incumbent"])
        self.assertEqual(rounds[1]["decision"]["rule"], "first")
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)

    def test_invalid_challenger_keeps_incumbent_without_extra_evaluations(self):
        config = self.config()
        config["proposer"]["command"] = proposer("invalid_second")["command"]
        with patch.object(run, "judge_proof", return_value=review(1)) as judged:
            best = self.search(config)
        self.assertEqual(judged.call_count, 2)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual(rounds[1]["status"], "invalid")
        self.assertEqual((rounds[1]["winner"], rounds[1]["winner_harness"]), (1, "harness1"))
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 1)

    # --- Selection inside the loop ----------------------------------------------------------

    def test_more_solved_problems_replace_the_incumbent(self):
        config = self.config()
        # Round 1 solves a only; round 2's challenger solves both.
        with patch.object(run, "judge_proof", side_effect=reviews(1, 0, 1, 1)):
            best = self.search(config)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual(rounds[0]["challenger_scores"]["mean_score"], 0.5)
        self.assertEqual(rounds[1]["mean_difference"], 0.5)
        self.assertEqual(rounds[1]["decision"]["rule"], "solved")
        self.assertEqual((rounds[1]["winner"], rounds[1]["winner_harness"]), (2, "harness2"))
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)
        self.assertEqual(best.read_bytes(), (self.candidate(2) / "src/harness.py").read_bytes())
        archived = self.root / "run" / "exports" / "previous-001" / "best" / "manifest.json"
        self.assertEqual(runtime.read_json(archived)["iteration"], 1)

    def test_losing_challenger_does_not_replace_incumbent(self):
        config = self.config()
        with patch.object(run, "judge_proof", side_effect=reviews(1, 1, 0, 1)):
            best = self.search(config)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual(rounds[1]["mean_difference"], -0.5)
        self.assertEqual(rounds[1]["decision"], {**rounds[1]["decision"], "rule": "solved"})
        self.assertEqual(rounds[1]["winner"], 1)
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 1)
        self.assertTrue((self.candidate(2) / "src" / "harness.py").is_file())

    def test_promoted_incumbent_is_used_in_the_next_round_and_restored_on_resume(self):
        config = self.config()
        config["search"]["iterations"] = 3
        # harness1 solves a; harness2 solves a and b; harness3 solves nothing.
        verdicts = reviews(1, 0, 1, 1, 0, 0)
        with (
            patch.object(run, "judge_proof", side_effect=verdicts) as judged,
            patch.object(run, "run_harness", wraps=run.run_harness) as solver,
        ):
            best = self.search(config)
            self.assertEqual(
                [call.args[0].parent.parent.name for call in solver.call_args_list],
                ["harness1"] * 2 + ["harness2"] * 2 + ["harness3"] * 2,
            )
            self.search(config, resume=True)
            self.assertEqual((judged.call_count, solver.call_count), (6, 6))
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual([result["winner"] for result in rounds], [1, 2, 2])
        self.assertEqual(rounds[2]["incumbent"], 2)
        self.assertEqual(
            rounds[2]["incumbent_evaluations"]["b"],
            "harness2/problem_b/evaluation_harness2_challenger",
        )
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)
        context = runtime.read_json(self.root / "run" / "workspace" / "context.json")
        self.assertEqual(context["incumbent"], "harness2")

    def test_whole_set_is_visible_before_proposal_and_shared_by_both_harnesses(self):
        config = self.config()
        config["search"]["reevaluate_incumbent"] = True
        call = run.codex_call

        def proposer_call(model_config, prompt, directory, workspace, **kwargs):
            saved = runtime.read_json(directory.parent / "batch.json")
            visible = runtime.read_json(workspace / "current_batch.json")
            self.assertEqual(visible, saved)
            self.assertEqual([p["id"] for p in visible], ["a", "b"])
            self.assertFalse((directory.parent / "source.json").exists())
            self.assertFalse((directory.parent / "result.json").exists())
            self.assertEqual(kwargs["role"], "proposer")
            response = call(model_config, prompt, directory, workspace, **kwargs)
            # Changing the workspace copy must not change evaluation or the next proposal's copy.
            runtime.write_json(workspace / "current_batch.json", [])
            return response

        with (
            patch.object(run, "codex_call", side_effect=proposer_call),
            patch.object(run, "judge_proof", return_value=review(1)) as judged,
        ):
            self.search(config)
        self.assertEqual(judged.call_count, 6)  # 2 problems in round 1, 2 x 2 in round 2.
        for iteration in (1, 2):
            self.assertEqual(
                runtime.read_json(self.candidate(iteration) / "batch.json"),
                [
                    {"id": "a", "problem_statement": "Problem A"},
                    {"id": "b", "problem_statement": "Problem B"},
                ],
            )
        for index, problem in enumerate(runtime.read_json(self.candidate(2) / "batch.json"), 1):
            for role in ("challenger", "incumbent"):
                folder = self.evaluation(2 if role == "challenger" else 1, 2, role, index)
                self.assertEqual(runtime.read_json(folder / "result.json")["id"], problem["id"])

    def test_failed_proposal_resume_reuses_batch_and_refreshes_visible_copy(self):
        config = self.config()
        config["search"]["iterations"] = 1
        with (
            patch.object(run, "codex_call", side_effect=runtime.InfrastructureError("offline")),
            patch.object(run, "judge_proof") as judged,
            self.assertRaises(runtime.InfrastructureError),
        ):
            self.search(config)
        judged.assert_not_called()
        candidate = self.candidate(1)
        batch_before = (candidate / "batch.json").read_bytes()
        saved = runtime.read_json(candidate / "batch.json")
        workspace = self.root / "run" / "workspace"
        self.assertEqual(runtime.read_json(workspace / "current_batch.json"), saved)
        self.assertFalse((candidate / "src" / "harness.py").exists())
        runtime.write_json(workspace / "current_batch.json", [])
        call = run.codex_call

        def retry(model_config, prompt, directory, proposer_workspace, **kwargs):
            self.assertEqual(directory.name, "proposal-002")
            self.assertEqual(runtime.read_json(proposer_workspace / "current_batch.json"), saved)
            return call(model_config, prompt, directory, proposer_workspace, **kwargs)

        with (
            patch.object(run, "sample_batch", side_effect=AssertionError("must reuse batch")),
            patch.object(run, "codex_call", side_effect=retry) as proposing,
            patch.object(run, "judge_proof", return_value=review(1)),
        ):
            self.assertTrue(self.search(config, resume=True).is_file())
        self.assertEqual(proposing.call_count, 1)
        self.assertEqual(batch_before, (candidate / "batch.json").read_bytes())

    def test_interrupted_comparison_resumes_same_batch_proof_and_challenger(self):
        config = self.config()
        config["search"]["reevaluate_incumbent"] = True
        config["search"]["evaluation_workers"] = 1
        with (
            patch.object(
                run,
                "judge_proof",
                side_effect=[
                    *reviews(1, 1, 1, 1),
                    runtime.InfrastructureError("incumbent judge unavailable"),
                ],
            ),
            self.assertRaises(runtime.InfrastructureError),
        ):
            self.search(config)
        candidate = self.candidate(2)
        batch_before = (candidate / "batch.json").read_bytes()
        source_before = (candidate / "src" / "harness.py").read_bytes()
        self.assertFalse((candidate / "result.json").exists())
        self.assertEqual(
            runtime.read_json(self.root / "run" / "best" / "manifest.json")["iteration"], 1
        )
        with (
            patch.object(run, "propose", side_effect=AssertionError("must reuse challenger")),
            patch.object(run, "sample_batch", side_effect=AssertionError("must reuse batch")),
            patch.object(run, "run_harness", wraps=run.run_harness) as solver,
            patch.object(run, "judge_proof", side_effect=reviews(0, 0)) as judged,
        ):
            best = self.search(config, resume=True)
        # The incumbent's proof of a is judged again; only its run on b is new.
        self.assertEqual(
            [(c.args[0].parent.parent.name, c.args[1]) for c in solver.call_args_list],
            [("harness1", "Problem B")],
        )
        self.assertEqual(judged.call_count, 2)
        self.assertEqual(len(list(self.evaluation(1, 2, "incumbent").glob("solver-*"))), 1)
        self.assertEqual(batch_before, (candidate / "batch.json").read_bytes())
        self.assertEqual(source_before, (candidate / "src" / "harness.py").read_bytes())
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)

    def test_judge_failure_retries_proof_not_solver(self):
        config = self.config()
        source = self.file("bundle/harness.py", "def solve(p, llm): return llm(p)")
        directory = self.root / "memory" / "harness9" / "problem_a" / "evaluation_harness9_x"
        problem = {"id": "a", "problem_statement": "P"}
        with (
            patch.object(
                run, "judge_proof", side_effect=runtime.InfrastructureError("unavailable")
            ),
            self.assertRaises(runtime.InfrastructureError),
        ):
            run.evaluate_problem(source, problem, config, directory)
        self.assertTrue((directory / "solver.json").exists())
        self.assertFalse((directory / "result.json").exists())
        with (
            patch.object(run, "judge_proof", return_value=review(1, "PASS_WITH_FIX")) as judged,
            patch.object(run, "run_harness") as solver,
        ):
            result = run.evaluate_problem(source, problem, config, directory)
            solver.assert_not_called()
        statement, proof, folder = judged.call_args.args[1:]
        self.assertEqual((statement, proof), ("P", "fake proof 1"))
        self.assertEqual(
            folder, self.root / "run" / "judge" / "harness9" / "problem_a" / "evaluation_harness9_x"
        )
        self.assertEqual((result["score"], result["category"]), (1, "PASS_WITH_FIX"))
        self.assertEqual((directory / "judge-fixed-proof.md").read_text(), "The repaired proof.")

    def test_target_failure_retry_is_new_solver_attempt(self):
        config = self.config()
        source = self.file("bundle/harness.py", "def solve(p, llm): return llm(p)")
        directory = self.root / "evaluation"
        problem = {"id": "a", "problem_statement": "P"}
        config["target"] = refused()
        with self.assertRaisesRegex(runtime.InfrastructureError, "Target failed"):
            run.evaluate_problem(source, problem, config, directory)
        self.assertFalse((directory / "solver.json").exists())
        self.assertEqual(
            runtime.read_json(directory / "solver-001" / "result.json")["status"],
            "infrastructure_error",
        )
        config["target"] = model()
        with patch.object(run, "judge_proof", return_value=review(1)):
            run.evaluate_problem(source, problem, config, directory)
        self.assertTrue((directory / "solver-002" / "proof.md").exists())
        self.assertEqual(runtime.read_json(directory / "result.json")["solver_dir"], "solver-002")

    # --- Research ---------------------------------------------------------------------------

    def test_research_off_has_no_report_or_library(self):
        config = self.config()
        with patch.object(run, "judge_proof", return_value=review(0)):
            self.search(config)
        self.assertFalse((self.root / "run" / "research_sources.json").exists())
        self.assertFalse((self.root / "papers").exists())
        prompt = (self.candidate(1) / "proposal-001" / "prompt.txt").read_text()
        self.assertNotIn("This proposal's journal", prompt)

    def test_research_enabled_journal_web_and_resume(self):
        config = self.config()
        config["proposer"]["papers_dir"] = str(self.root / "papers")
        config["proposer"]["web_search"] = "live"
        config["proposer"]["command"] = proposer("tools")["command"]
        with patch.object(run, "judge_proof", return_value=review(1)):
            self.search(config)
            self.search(config, resume=True)
        report = runtime.read_json(self.root / "run" / "research_sources.json")
        self.assertEqual(len(report["proposals"]), 2)
        self.assertEqual(report["proposals"][0]["reported_sources"][0]["record"]["access"], "read")
        self.assertEqual(len(report["proposals"][0]["web_events"]), 1)
        self.assertTrue((self.root / "run" / "research_sources.txt").exists())
        prompt = (self.candidate(1) / "proposal-001" / "prompt.txt").read_text()
        papers = self.root / "papers"
        self.assertIn(
            f"Research library: {papers} (read-only; start with {papers / 'index.md'}). "
            "Hosted web search: live. ",
            prompt,
        )
        self.assertIn("Hosted web search: live.", prompt)
        self.assertIn("Shell network access: off.", prompt)
        self.assertIn(
            "This proposal's journal: source_access/harness1-proposal-001.jsonl.\n", prompt
        )

    def test_papers_library_is_read_only_and_not_part_of_the_identity(self):
        config = self.config()
        config["search"]["iterations"] = 1
        library = self.root / "papers"
        config["proposer"]["papers_dir"] = str(library)
        with patch.object(run, "judge_proof", return_value=review(1)):
            self.search(config)
        # The search only makes sure the folder exists; Start research writes index.md.
        self.assertEqual(list(library.iterdir()), [])
        identity = runtime.read_json(self.root / "run" / "run.json")["identity"]
        self.assertNotIn("paper_sha256", identity)
        # Start research may refill the library between rounds; resume works and leaves it alone.
        self.file("papers/index.md", "# Curated library\n")
        self.file("papers/doe-2026-paper.pdf", "%PDF")
        with patch.object(run, "judge_proof", return_value=review(1)):
            self.search(config, resume=True)
        self.assertEqual(
            sorted(p.name for p in library.iterdir()), ["doe-2026-paper.pdf", "index.md"]
        )
        self.assertEqual((library / "index.md").read_text(), "# Curated library\n")
        # The proposer reads the library and writes only its workspace.
        request = runtime.read_json(self.candidate(1) / "proposal-001" / "request.json")
        self.assertEqual(request["access"]["requested"]["write"], [])
        self.assertIn(str(library), request["access"]["requested"]["read"])
        self.assertEqual(
            request["access"]["writable_roots"], [str(self.root / "run" / "workspace")]
        )

    def test_interrupted_research_recovery_and_partial_journal(self):
        workspace = self.root / "workspace"
        workspace.mkdir()
        attempt = run.fresh_attempt(self.root / "candidates" / "001", "proposal")
        research.begin(attempt, workspace, {"papers_dir": "", "web_search": "live"})
        journal = Path(runtime.read_json(attempt / "research-session.json")["journal"])
        journal.write_text('{"source":"https://example.org"}\n{"partial":')
        research.report(self.root, workspace, [self.root / "candidates" / "001"])
        report = runtime.read_json(self.root / "research_sources.json")["proposals"][0]
        self.assertEqual(report["status"], "interrupted")
        self.assertEqual(len(report["reported_sources"]), 1)
        self.assertTrue(any("Malformed" in w for w in report["warnings"]))

    def test_existing_library_is_left_alone(self):
        library = self.file("papers/index.md", "# My library\n").parent
        self.assertEqual(research.prepare_library({"papers_dir": str(library)}), library)
        self.assertEqual([p.name for p in library.iterdir()], ["index.md"])
        self.assertEqual((library / "index.md").read_text(), "# My library\n")
        self.assertIsNone(research.prepare_library({"papers_dir": ""}))
        with self.assertRaisesRegex(ValueError, "not a folder"):
            research.prepare_library({"papers_dir": str(library / "index.md")})

    def test_prepare_library_writes_no_index(self):
        """Only Start research writes the library: a missing folder is made, and left empty (on
        macOS a starter INDEX.md would be the curated index.md)."""
        library = self.root / "new" / "papers"
        self.assertEqual(research.prepare_library({"papers_dir": str(library)}), library)
        self.assertTrue(library.is_dir())
        self.assertEqual(list(library.iterdir()), [])

    # --- Proposer calls ---------------------------------------------------------------------

    def test_reasoning_is_in_history_before_next_proposal(self):
        config = self.config()
        for role in ("proposer", "target"):
            config[role]["command"].append("--fake-reasoning")
        call = run.codex_call
        inspected = []

        def propose(model_config, prompt, directory, workspace, **kwargs):
            if directory.parent.name == "harness2":
                history = self.candidate(1)
                for invocation in (
                    history / "proposal-001",
                    self.evaluation(1, 1, "challenger") / "solver-001" / "call-001",
                ):
                    self.assertTrue((invocation / "reasoning.md").is_file())
                    self.assertTrue(runtime.read_json(invocation / "reasoning.json")["summaries"])
                self.assertIn("reasoning.md", prompt)
                inspected.append(True)
            return call(model_config, prompt, directory, workspace, **kwargs)

        with (
            patch.object(run, "codex_call", side_effect=propose),
            patch.object(run, "judge_proof", return_value=review(1)),
        ):
            self.assertTrue(self.search(config).is_file())
        self.assertEqual(inspected, [True])

    def test_completed_proposer_tool_denial_is_warning_and_search_continues(self):
        config = self.config()
        config["proposer"]["command"].append("--fake-policy-warning")
        warnings = io.StringIO()
        with (
            patch.object(run, "judge_proof", return_value=review(1)),
            contextlib.redirect_stderr(warnings),
        ):
            self.assertTrue(self.search(config).is_file())
        self.assertIn("proposer completed with denied tool actions", warnings.getvalue())
        for iteration in (1, 2):
            attempt = self.candidate(iteration) / "proposal-001"
            report = runtime.read_json(attempt / "warnings.json")
            self.assertIn("blocked by policy", report["policy_denials"][0])
            self.assertFalse((attempt / "error.json").exists())

    def test_proposer_tool_denial_does_not_hide_missing_harness(self):
        config = self.config()
        config["proposer"]["command"] = [*proposer("missing")["command"], "--fake-policy-warning"]
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(runtime.InfrastructureError, "Proposal failed"),
        ):
            self.search(config)
        candidate = self.candidate(1)
        error = runtime.read_json(candidate / "proposal-001" / "error.json")
        self.assertIn("Proposer did not create harness.py", error["error"])
        self.assertFalse((candidate / "src" / "harness.py").exists())
        self.assertFalse((candidate / "result.json").exists())

    # --- Call records (runtime) -------------------------------------------------------------

    def test_codex_tools_web_and_shell_network_settings(self):
        self.assertEqual(self.call(model("tools")), "fake proof 1")
        request = runtime.read_json(self.root / "call" / "request.json")
        overrides = request["requested_overrides"]
        self.assertTrue(overrides["features.shell_tool"])
        self.assertFalse(overrides["sandbox_workspace_write.network_access"])
        self.assertEqual(overrides["web_search"], "live")
        self.assertEqual(request["role"], "student")
        launch = runtime.read_json(self.root / "call" / "launch.json")
        self.assertIn("workspace-write", launch["command"])
        self.assertIn("--ignore-user-config", launch["command"])

    def test_reasoning_is_logged_but_not_returned_to_harness(self):
        target = model()
        target["command"].append("--fake-reasoning")
        self.assertEqual(self.call(target), "fake proof 1")
        directory = self.root / "call"
        overrides = runtime.read_json(directory / "request.json")["requested_overrides"]
        self.assertEqual(overrides["model_reasoning_summary"], "auto")
        self.assertFalse(overrides["hide_agent_reasoning"])
        records = runtime.read_json(directory / "reasoning.json")["summaries"]
        self.assertEqual(len(records), 1)  # Not three copies from started/updated/completed.
        self.assertEqual(records[0]["text"], "Checked the fake argument; ready to answer.")
        self.assertIn(records[0]["text"], (directory / "reasoning.md").read_text())

    def test_reasoning_survives_failed_or_timed_out_calls(self):
        for mode in ("exit", "failed", "malformed", "slow"):
            target = model(mode)
            target["command"].append("--fake-reasoning")
            if mode == "slow":
                target["timeout_seconds"] = 1
            with self.subTest(mode=mode), self.assertRaises(runtime.InfrastructureError):
                self.call(target, mode)
            directory = self.root / mode
            self.assertTrue((directory / "error.json").is_file())
            records = runtime.read_json(directory / "reasoning.json")["summaries"]
            self.assertEqual(len(records), 1)

    def test_no_tools_mode_and_unexpected_mcp(self):
        with self.assertRaises(runtime.InfrastructureError):
            self.call({**model("tools"), "tools": False, "web_search": "disabled"})
        with self.assertRaises(runtime.InfrastructureError):
            self.call(model("mcp"), "mcp")
        self.assertEqual(
            self.call({**model(), "tools": False, "web_search": "disabled"}, "plain"),
            "fake proof 3",
        )

    def test_provider_failures_are_logged(self):
        for mode in ("exit", "failed", "malformed", "no_completion", "no_response"):
            with self.subTest(mode=mode), self.assertRaises(runtime.InfrastructureError):
                self.call(model(mode), mode)
            self.assertTrue((self.root / mode / "error.json").exists())

    def test_per_call_timeout_is_infrastructure_error(self):
        with self.assertRaises(runtime.InfrastructureError):
            self.call({**model("slow"), "timeout_seconds": 0.2})
        self.assertEqual(
            runtime.read_json(self.root / "call" / "error.json")["type"], "TimeoutExpired"
        )

    def test_shared_scratch_within_problem_but_not_between_problems(self):
        source = (
            "def solve(p, llm):\n    assert llm(p) == 'fake proof 1'\n    return llm('revise')\n"
        )
        first = self.harness(source, limit=2)
        second = self.harness(source, limit=2, name="second")
        self.assertEqual((first["status"], first["calls"]), ("ok", 2))
        self.assertEqual(second["status"], "ok")
        self.assertEqual((self.root / "episode" / "proof.md").read_text(), "fake proof 2")
        self.assertEqual((self.root / "episode" / "work" / "counter.txt").read_text(), "2")

    def test_call_cap_and_unlimited_calls(self):
        source = (
            "def solve(p, llm):\n    for _ in range(3):\n        proof = llm(p)\n    return proof\n"
        )
        limited = self.harness(source, limit=2)
        unlimited = self.harness(source, name="unlimited")
        self.assertEqual(limited["status"], "candidate_error")
        self.assertIn("Target call limit exceeded", limited["error"])
        self.assertEqual(limited["calls"], 2)
        self.assertEqual((unlimited["status"], unlimited["calls"]), ("ok", 3))

    def test_shipped_configs_allow_harness_to_make_more_than_two_calls(self):
        source = self.file(
            "bundle/harness.py",
            "def solve(p, llm):\n    for _ in range(3):\n        proof = llm(p)\n"
            "    return proof\n",
        )
        for name in ("workflow.yaml", "workflow.smoke.yaml"):
            with self.subTest(config=name):
                config = run.load_config(runtime.ROOT / "workflows" / name)
                result = runtime.run_harness(
                    source,
                    "Problem",
                    [model()],
                    config["limits"],
                    self.root / name.removesuffix(".yaml"),
                    sandbox_root=self.root / "sandbox",
                    sandbox=False,
                )
                self.assertEqual((result["status"], result["calls"]), ("ok", 3))

    def test_bad_harness_and_whole_problem_timeout(self):
        bad = self.harness("def solve(p, llm): return None")
        self.assertEqual(bad["status"], "candidate_error")
        timed = self.harness(
            "def solve(p, llm):\n    while True: pass\n", timeout=0.5, name="timed"
        )
        self.assertEqual(
            (timed["status"], timed["limit"], timed["limit_value"]), ("limit", "time", 0.5)
        )
        self.assertGreaterEqual(timed["used"], 0.5)

    def test_catching_provider_error_does_not_forge_success(self):
        result = self.harness(
            "def solve(p, llm):\n    try: llm(p)\n    except Exception: pass\n"
            "    return 'pretend proof'\n",
            target=refused(),
        )
        self.assertEqual(result["status"], "infrastructure_error")
        self.assertFalse((self.root / "episode" / "proof.md").exists())
        self.assertEqual(runtime.read_json(self.root / "episode" / "result.json"), result)


if __name__ == "__main__":
    unittest.main()
