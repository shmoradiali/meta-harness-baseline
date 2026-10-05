"""Parallel scheduling, isolation, checkpoints, and cancellation. No model services."""

import contextlib
import io
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

import test_baseline
from test_baseline import model, review
from test_runtime import fast_retries

import run
import runtime

TIMING = {"seconds", "seconds_solved", "memory_peak_mb", "memory_peak_mb_max"}


def untimed(rounds):
    """Round results without wall-clock and memory fields (and the reasons that quote them)."""
    for result in rounds:
        result.pop("decision", None)
        for key in ("challenger_scores", "incumbent_scores"):
            if result.get(key):
                result[key] = {k: v for k, v in result[key].items() if k not in TIMING}
    return rounds


class ParallelTests(unittest.TestCase):
    def setUp(self):
        fast_retries(self)
        temporary = tempfile.TemporaryDirectory(prefix="tcs-parallel-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    file = test_baseline.BaselineTests.file
    candidate = test_baseline.BaselineTests.candidate
    evaluation = test_baseline.BaselineTests.evaluation

    def config(self, workers=2):
        config = test_baseline.BaselineTests.config(self)
        config["search"]["evaluation_workers"] = workers
        return config

    def sources(self):
        sources = {}
        for role in ("challenger", "incumbent"):
            source = self.file(f"{role}/src/harness.py", "def solve(p, llm): return llm(p)\n")
            runtime.write_json(
                source.parent.parent / "source.json",
                {"files": runtime.bundle_hashes(source.parent)},
            )
            sources[role] = source
        return sources

    def test_worker_setting_defaults_and_validation(self):
        text = test_baseline.WORKFLOW
        self.assertEqual(
            run.load_config(self.file("default.yaml", text))["search"]["evaluation_workers"], 1
        )
        configured = text.replace("  iterations: 2\n", "  iterations: 2\n  evaluation_workers: 1\n")
        for value in ("-1", "1.5", "true", "'2'"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "evaluation_workers"),
            ):
                run.load_config(
                    self.file(
                        "bad.yaml",
                        configured.replace("evaluation_workers: 1", f"evaluation_workers: {value}"),
                    )
                )
        # 0 is valid: every evaluation at once, however many problems there are.
        zero = configured.replace("evaluation_workers: 1", "evaluation_workers: 0")
        self.assertEqual(
            run.load_config(self.file("zero.yaml", zero))["search"]["evaluation_workers"], 0
        )
        for filename in ("workflow.yaml", "workflow.smoke.yaml"):
            self.assertEqual(
                run.load_config(runtime.ROOT / "workflows" / filename)["search"][
                    "evaluation_workers"
                ],
                1,
            )
        parallel = self.file(
            "parallel.yaml", configured.replace("evaluation_workers: 1", "evaluation_workers: 3")
        )
        self.assertEqual(run.load_config(parallel)["search"]["evaluation_workers"], 3)

    def test_global_worker_bound_and_overlap_across_roles(self):
        config, sources = self.config(), self.sources()
        batch = [{"id": str(i), "problem_statement": f"P{i}"} for i in range(3)]
        barrier, lock = threading.Barrier(2, timeout=5), threading.Lock()
        active, peak, overlapping_roles, directories = {}, 0, [], []

        def evaluate(source, problem, config, directory, *, cancel_event=None):
            nonlocal peak
            role = directory.name.rsplit("_", 1)[1]
            self.assertEqual(source, sources[role])
            self.assertIsNotNone(cancel_event)
            with lock:
                active[directory] = role
                peak = max(peak, len(active))
                overlapping_roles.append(set(active.values()))
                directories.append(directory)
            barrier.wait()
            with lock:
                del active[directory]
            solved = role == "challenger" or problem["id"] == "0"
            return {
                "id": problem["id"],
                "score": int(solved),
                "category": "PASS" if solved else "REJECT",
                "calls": int(problem["id"]) + 1,
                "seconds": 1.0,
                "cost_usd": 0.25,
            }

        with (
            patch.object(run, "evaluate_problem", side_effect=evaluate),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            scores, folders = run.evaluate_round(sources, batch, config, self.root / "evaluations")
        self.assertEqual(peak, 2)
        self.assertIn({"challenger", "incumbent"}, overlapping_roles)
        self.assertEqual(len(set(directories)), 6)
        self.assertEqual(scores["challenger"]["solved"], 3)
        self.assertEqual(scores["incumbent"]["solved"], 1)
        self.assertEqual(scores["incumbent"]["reject"], 2)
        self.assertEqual(scores["challenger"]["mean_calls"], 2)
        self.assertEqual(scores["incumbent"]["cost_usd_solved"], 0.25)
        self.assertEqual(
            folders["incumbent"]["2"],
            self.root / "incumbent" / "problem_2" / "evaluation_evaluations_incumbent",
        )

    def test_parallel_search_matches_sequential_and_keeps_workspaces_separate(self):
        rounds = []
        for workers in (1, 3):
            config = self.config(workers)
            config["search"]["run_dir"] = str(self.root / f"run-{workers}")
            config["storage"]["memory_dir"] = str(self.root / f"memory-{workers}")
            config["search"]["reevaluate_incumbent"] = True
            config["target"]["command"].append("--fake-reasoning")

            def judge(settings, statement, proof, directory, **kwargs):
                # The round-two challenger makes two calls; every other episode makes one.
                return review(1 if proof == "fake proof 2" else 0)

            with (
                patch.object(run, "judge_proof", side_effect=judge),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                best = run.search(config)
                with (
                    patch.object(
                        run, "codex_call", side_effect=AssertionError("must reuse proposal")
                    ),
                    patch.object(
                        run, "run_harness", side_effect=AssertionError("must reuse results")
                    ),
                ):
                    run.search(config, resume=True)
            run_dir = best.parent.parent
            rounds.append(untimed(runtime.read_json(run_dir / "rounds.json")))
            self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)
            memory = Path(config["storage"]["memory_dir"])
            proofs = list(memory.glob("harness*/problem_*/evaluation_*/solver-001/proof.md"))
            self.assertEqual(len(proofs), 6)
            episodes = set()
            for proof in proofs:
                solver = proof.parent
                is_new_challenger = solver.parent.name == "evaluation_harness2_challenger"
                expected = "2" if is_new_challenger else "1"
                self.assertEqual(proof.read_text(), f"fake proof {expected}")
                self.assertEqual((solver / "work" / "counter.txt").read_text(), expected)
                launch = runtime.read_json(solver / "launch.json")
                episodes.add(launch["episode"])
                for call in solver.glob("call-*"):
                    self.assertEqual(runtime.read_json(call / "launch.json")["cwd"], launch["cwd"])
                self.assertTrue(
                    runtime.read_json(solver / "call-001" / "reasoning.json")["summaries"]
                )
            self.assertEqual(len(episodes), 6)
            self.assertEqual(list((run_dir / "sandbox").iterdir()), [])
            self.assertTrue((memory / "harness2" / "result.json").exists())
        self.assertEqual(rounds[0], rounds[1])

    def test_parallel_failure_preserves_checkpoints_and_resume_reuses_work(self):
        config = self.config()
        config["search"]["reevaluate_incumbent"] = True
        completed_challenger = threading.Event()
        evaluate = run.evaluate_problem

        def fail_incumbent(source, problem, config, directory, **kwargs):
            if directory.name.endswith("_incumbent"):
                self.assertTrue(completed_challenger.wait(10))
                raise runtime.InfrastructureError("fake incumbent failure")
            result = evaluate(source, problem, config, directory, **kwargs)
            if directory.name == "evaluation_harness2_challenger":
                completed_challenger.set()
            return result

        with (
            patch.object(run, "evaluate_problem", side_effect=fail_incumbent),
            patch.object(run, "judge_proof", return_value=review(1)),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(runtime.InfrastructureError, "fake incumbent failure"),
        ):
            run.search(config)
        run_dir = Path(config["search"]["run_dir"])
        candidate = self.candidate(2)
        batch_before = (candidate / "batch.json").read_bytes()
        self.assertFalse((candidate / "result.json").exists())
        self.assertTrue(candidate.is_dir())  # Even partial attempts stay in memory.
        self.assertEqual(runtime.read_json(run_dir / "best" / "manifest.json")["iteration"], 1)
        finished = [
            p for p in candidate.glob("problem_*/evaluation_*") if (p / "result.json").exists()
        ]
        with (
            patch.object(run, "propose", side_effect=AssertionError("must reuse challenger")),
            patch.object(run, "sample_batch", side_effect=AssertionError("must reuse batch")),
            patch.object(run, "run_harness", wraps=run.run_harness) as solver,
            patch.object(run, "judge_proof", return_value=review(0)) as judged,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config, resume=True)
        # Every evaluation that finished before the failure is kept; the rest run now.
        self.assertEqual(solver.call_count, 4 - len(finished))
        self.assertEqual(judged.call_count, 4 - len(finished))
        self.assertEqual(batch_before, (candidate / "batch.json").read_bytes())
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)

    def test_failure_lets_running_evaluations_finish_and_does_not_start_backlog(self):
        config, sources = self.config(), self.sources()
        batch = [{"id": str(i), "problem_statement": "P"} for i in range(6)]
        started = []
        slow_dir = self.root / "challenger" / "problem_0" / "evaluation_evaluations_challenger"

        def evaluate(source, problem, config, directory, *, cancel_event=None):
            started.append(problem["id"])
            if problem["id"] == "0":
                # Still running when problem 1 fails; it must finish, not be cancelled.
                runtime.execute(
                    [
                        sys.executable,
                        "-u",
                        "-c",
                        "import time; print('ready', flush=True); time.sleep(1.5)",
                    ],
                    directory,
                    cwd=self.root,
                    cancel_event=cancel_event,
                )
                return {"id": "0", "score": 1, "category": "PASS", "calls": 1}
            deadline = time.monotonic() + 5
            while time.monotonic() < deadline:
                log = slow_dir / "stdout.jsonl"
                if log.exists() and "ready" in log.read_text():
                    raise runtime.InfrastructureError("fake provider failure")
                time.sleep(0.01)
            raise AssertionError("slow process never started")

        errors = io.StringIO()
        with (
            patch.object(run, "evaluate_problem", side_effect=evaluate),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(errors),
            self.assertRaisesRegex(runtime.InfrastructureError, "fake provider failure"),
        ):
            run.evaluate_round(sources, batch, config, self.root / "evaluations")
        self.assertEqual(sorted(started), ["0", "1"])  # The backlog never starts.
        process = runtime.read_json(slow_dir / "process.json")
        self.assertEqual(process["exit_code"], 0)
        self.assertFalse((slow_dir / "error.json").exists())
        self.assertEqual(
            errors.getvalue(),
            "  challenger problem 1 failed: fake provider failure; waiting for 1 running "
            "evaluation(s) to finish\n",
        )

    def test_every_failure_is_logged_and_the_first_is_raised(self):
        config, sources = self.config(workers=3), self.sources()
        batch = [{"id": str(i), "problem_statement": "P"} for i in range(3)]
        barrier = threading.Barrier(3, timeout=5)

        def evaluate(source, problem, config, directory, *, cancel_event=None):
            barrier.wait()
            if directory.name.endswith("_incumbent"):
                return {"id": problem["id"], "score": 0, "category": "REJECT"}
            time.sleep(0.2 * int(problem["id"]))
            if problem["id"] == "1":
                return {"id": problem["id"], "score": 1, "category": "PASS"}
            raise runtime.InfrastructureError(f"failure {problem['id']}")

        errors = io.StringIO()
        with (
            patch.object(run, "evaluate_problem", side_effect=evaluate),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(errors),
            self.assertRaisesRegex(runtime.InfrastructureError, "^failure 0$"),
        ):
            run.evaluate_round(
                {"challenger": sources["challenger"]}, batch, config, self.root / "evaluations"
            )
        lines = errors.getvalue().splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("  challenger problem 0 failed: failure 0"))
        self.assertEqual(lines[1], "  challenger problem 2 failed: failure 2")

    def test_parallel_problems_one_fails_the_others_finish_and_resume_redoes_it(self):
        config = self.config(workers=4)
        self.file(
            "problems.csv",
            "id,problem_statement\na,Problem A\nb,Problem B\nc,Problem C\nd,Problem D\n",
        )
        config["search"]["iterations"] = 1
        # Every solve takes a second, so a and d are still running when b fails.
        config["target"]["command"].append("--fake-sleep=1")
        solve, judged = run.run_harness, []

        def failing_solver(source, statement, *args, **kwargs):
            if statement == "Problem B":
                raise runtime.InfrastructureError("fake solver failure on b")
            return solve(source, statement, *args, **kwargs)

        def judge(settings, statement, proof, directory, **kwargs):
            judged.append(statement)
            if statement == "Problem C":
                raise runtime.InfrastructureError("Judge failed on c")
            return review(1)

        with (
            patch.object(run, "run_harness", side_effect=failing_solver),
            patch.object(run, "judge_proof", side_effect=judge),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as errors,
            self.assertRaisesRegex(runtime.InfrastructureError, "fake solver failure on b"),
        ):
            run.search(config)
        self.assertIn("challenger problem c failed: Judge failed on c", errors.getvalue())
        candidate = self.candidate(1)
        folder = {p: candidate / f"problem_{p}" / "evaluation_harness1_challenger" for p in "abcd"}
        for problem in "ad":
            self.assertEqual(runtime.read_json(folder[problem] / "result.json")["score"], 1)
        self.assertFalse((folder["b"] / "result.json").exists())
        self.assertFalse((folder["b"] / "solver.json").exists())
        self.assertFalse((folder["c"] / "result.json").exists())
        self.assertTrue((folder["c"] / "solver.json").exists())  # Solved, then the judge failed.
        self.assertFalse((candidate / "result.json").exists())
        # The four ran at once: their solver windows overlap.
        windows = []
        for problem in "acd":
            launch = folder[problem] / "solver-001" / "launch.json"
            result = folder[problem] / "solver-001" / "result.json"
            windows.append((launch.stat().st_mtime, result.stat().st_mtime))
        self.assertLess(max(start for start, _ in windows), min(end for _, end in windows))
        judged.clear()
        with (
            patch.object(run, "run_harness", wraps=run.run_harness) as solver,
            patch.object(run, "judge_proof", side_effect=judge) as judging,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            judging.side_effect = lambda *args, **kwargs: (judged.append(args[1]), review(1))[1]
            best = run.search(config, resume=True)
        # Only b is solved again; c's proof is judged again without a new solve.
        self.assertEqual([call.args[1] for call in solver.call_args_list], ["Problem B"])
        self.assertEqual(sorted(judged), ["Problem B", "Problem C"])
        self.assertEqual(len(list(folder["c"].glob("solver-*"))), 1)
        self.assertEqual(
            runtime.read_json(candidate / "result.json")["challenger_scores"]["solved"], 4
        )
        self.assertTrue(best.is_file())

    def test_keyboard_interrupt_signals_running_evaluations(self):
        config, sources = self.config(), self.sources()
        barrier = threading.Barrier(3, timeout=5)
        released = []

        def evaluate(source, problem, config, directory, *, cancel_event=None):
            barrier.wait()
            self.assertTrue(cancel_event.wait(5))
            released.append(directory)
            raise runtime.InfrastructureError("cancelled")

        def interrupt(*args, **kwargs):
            barrier.wait()
            raise KeyboardInterrupt()

        with (
            patch.object(run, "evaluate_problem", side_effect=evaluate),
            patch.object(run, "wait", side_effect=interrupt),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(KeyboardInterrupt),
        ):
            run.evaluate_round(
                sources, [{"id": "a", "problem_statement": "P"}], config, self.root / "eval"
            )
        self.assertEqual(len(released), 2)

    def test_cancellable_process_still_enforces_timeout(self):
        with self.assertRaises(subprocess.TimeoutExpired):
            runtime.execute(
                [sys.executable, "-c", "import time; time.sleep(30)"],
                self.root / "timeout",
                cwd=self.root,
                timeout=0.3,
                cancel_event=threading.Event(),
            )
        self.assertEqual(
            runtime.read_json(self.root / "timeout" / "error.json")["type"], "TimeoutExpired"
        )

    def test_cancelled_solver_and_judge_are_unscored_and_do_not_launch(self):
        cancel = threading.Event()
        cancel.set()
        config, sources = self.config(), self.sources()
        with patch.object(runtime.subprocess, "Popen") as popen:
            result = runtime.run_harness(
                sources["challenger"],
                "P",
                [model()],
                config["limits"],
                self.root / "solver",
                sandbox_root=self.root / "sandbox",
                sandbox=False,
                cancel_event=cancel,
            )
            self.assertEqual(result["status"], "infrastructure_error")
            with self.assertRaises(runtime.InfrastructureError):
                run.judge_proof(
                    config["judge"], "P", "A proof", self.root / "judge", cancel_event=cancel
                )
            with self.assertRaises(runtime.InfrastructureError):
                run.evaluate_problem(
                    sources["challenger"],
                    {"id": "a", "problem_statement": "P"},
                    config,
                    self.root / "evaluation",
                    cancel_event=cancel,
                )
        popen.assert_not_called()
        self.assertFalse((self.root / "judge").exists())

    def test_source_hash_is_checked_before_and_after_parallel_evaluation(self):
        config, sources = self.config(), self.sources()
        batch = [{"id": "a", "problem_statement": "P"}]
        original = sources["incumbent"].read_text()
        sources["incumbent"].write_text("changed")
        with (
            patch.object(run, "evaluate_problem") as evaluate,
            self.assertRaisesRegex(ValueError, "frozen"),
        ):
            run.evaluate_round(sources, batch, config, self.root / "eval")
        evaluate.assert_not_called()
        sources["incumbent"].write_text(original)

        def change_source(source, problem, config, directory, **kwargs):
            source.write_text("changed")
            return {"score": 1, "calls": 1}

        with (
            patch.object(run, "evaluate_problem", side_effect=change_source),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(ValueError, "during evaluation"),
        ):
            run.evaluate_round(sources, batch, config, self.root / "eval")


if __name__ == "__main__":
    unittest.main()
