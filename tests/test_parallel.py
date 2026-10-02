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

from test_baseline import model

import run
import runtime
import storage


class ParallelTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="tcs-parallel-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    def candidate(self, iteration):
        return self.root / "memory" / f"harness{int(iteration)}"

    def evaluation(self, harness, comparison, role, index=1):
        batch = runtime.read_json(self.candidate(comparison) / "batch.json")
        return (
            self.candidate(harness)
            / storage.problem_folder(batch[index - 1]["id"])
            / f"evaluation_harness{comparison}_{role}"
        )

    def file(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def config(self, workers=2):
        config = run.load_config(runtime.ROOT / "workflows" / "workflow.yaml")
        config["search"].update(evaluation_workers=workers, run_dir=str(self.root / "run"))
        config["storage"] = {
            "memory_dir": str(self.root / "memory"),
            "answers_dir": str(self.root / "answers"),
        }
        config["benchmark"]["path"] = str(
            self.file("problems.csv", "id,problem_statement\na,Problem A\nb,Problem B\n")
        )
        config["judge"]["config"] = str(self.file("judge.yaml", "fake: true\n"))
        config["proposer"] = {**model(), "papers_dir": "", "web_search": "disabled"}
        config["target"] = model()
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
        text = (runtime.ROOT / "workflows" / "workflow.yaml").read_text()
        omitted = "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("evaluation_workers")
        )
        self.assertEqual(
            run.load_config(self.file("default.yaml", omitted))["search"]["evaluation_workers"], 1
        )
        for value in ("0", "-1", "1.5", "true", "'2'"):
            with (
                self.subTest(value=value),
                self.assertRaisesRegex(ValueError, "evaluation_workers"),
            ):
                run.load_config(
                    self.file(
                        "bad.yaml",
                        text.replace("evaluation_workers: 1", f"evaluation_workers: {value}"),
                    )
                )
        for filename in ("workflow.yaml", "workflow.smoke.yaml"):
            self.assertEqual(
                run.load_config(runtime.ROOT / "workflows" / filename)["search"][
                    "evaluation_workers"
                ],
                1,
            )
        parallel = self.file(
            "parallel.yaml", text.replace("evaluation_workers: 1", "evaluation_workers: 3")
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
            return {"score": 1 if role == "challenger" else 0.5, "calls": int(problem["id"]) + 1}

        with (
            patch.object(run, "evaluate_problem", side_effect=evaluate),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            scores = run.evaluate_round(sources, batch, config, self.root / "evaluations")
        self.assertEqual(peak, 2)
        self.assertIn({"challenger", "incumbent"}, overlapping_roles)
        self.assertEqual(len(set(directories)), 6)
        self.assertEqual(scores["challenger"]["mean_score"], 1)
        self.assertEqual(scores["incumbent"]["mean_score"], 0.5)
        self.assertEqual(scores["challenger"]["mean_calls"], 2)

    def test_parallel_search_matches_sequential_and_keeps_workspaces_separate(self):
        rounds = []
        for workers in (1, 3):
            config = self.config(workers)
            config["benchmark"]["batch_size"] = 2
            config["search"]["run_dir"] = str(self.root / f"run-{workers}")
            config["storage"]["memory_dir"] = str(self.root / f"memory-{workers}")
            config["target"]["command"].append("--fake-reasoning")

            def judge(config, statement, proof, directory, **kwargs):
                # Fake round-two challenger makes two calls; other episodes make one.
                score = 1 if proof.read_text() == "fake proof 2" else 0.5
                return {"score": score, "category": "FAKE"}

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
            rounds.append(runtime.read_json(run_dir / "rounds.json"))
            self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)
            memory = Path(config["storage"]["memory_dir"])
            proofs = list(memory.glob("harness*/problem_*/evaluation_*/solver-001/proof.md"))
            self.assertEqual(len(proofs), 6)
            workspaces = []
            for proof in proofs:
                episode = proof.parent
                is_new_challenger = episode.parent.name == "evaluation_harness2_challenger"
                expected = "2" if is_new_challenger else "1"
                self.assertEqual(proof.read_text(), f"fake proof {expected}")
                workspace = Path(runtime.read_json(episode / "workspace.json")["path"])
                workspaces.append(workspace)
                harness = episode.parents[2]
                self.assertEqual(workspace.parent, harness / "src" / ".work")
                self.assertEqual((workspace / "counter.txt").read_text(), expected)
                for launch in [episode / "launch.json", *episode.glob("call-*/launch.json")]:
                    self.assertEqual(Path(runtime.read_json(launch)["cwd"]), workspace)
                self.assertTrue(
                    runtime.read_json(episode / "call-001" / "reasoning.json")["summaries"]
                )
            self.assertEqual(len(set(workspaces)), 6)
            self.assertFalse((best.parent / ".work").exists())
            self.assertTrue((memory / "harness2" / "result.json").exists())
        self.assertEqual(rounds[0], rounds[1])

    def test_parallel_failure_preserves_checkpoints_and_resume_reuses_work(self):
        config = self.config()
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
            patch.object(run, "judge_proof", return_value={"score": 1, "category": "PASS"}),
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
        with (
            patch.object(run, "propose", side_effect=AssertionError("must reuse challenger")),
            patch.object(run, "sample_batch", side_effect=AssertionError("must reuse batch")),
            patch.object(run, "run_harness", wraps=run.run_harness) as solver,
            patch.object(
                run, "judge_proof", return_value={"score": 0, "category": "FAIL"}
            ) as judge,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config, resume=True)
        self.assertEqual(solver.call_count, 1)
        self.assertEqual(judge.call_count, 1)
        self.assertEqual(batch_before, (candidate / "batch.json").read_bytes())
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)

    def test_failure_cancels_unlimited_process_and_does_not_start_backlog(self):
        config, sources = self.config(), self.sources()
        batch = [{"id": str(i), "problem_statement": "P"} for i in range(6)]
        started = []
        slow_dir = self.root / "challenger" / "problem_0" / "evaluation_evaluations_challenger"

        def evaluate(source, problem, config, directory, *, cancel_event=None):
            started.append(problem["id"])
            if problem["id"] == "0":
                runtime.execute(
                    [sys.executable, "-u", "-c", "import time; print('ready'); time.sleep(30)"],
                    directory,
                    cwd=self.root,
                    cancel_event=cancel_event,
                )
            else:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    log = slow_dir / "stdout.jsonl"
                    if log.exists() and "ready" in log.read_text():
                        raise runtime.InfrastructureError("fake provider failure")
                    time.sleep(0.01)
                raise AssertionError("slow process never started")

        with (
            patch.object(run, "evaluate_problem", side_effect=evaluate),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaisesRegex(runtime.InfrastructureError, "fake provider failure"),
        ):
            run.evaluate_round(sources, batch, config, self.root / "evaluations")
        self.assertEqual(set(started), {"0", "1"})
        self.assertEqual(len(started), 2)
        process = runtime.read_json(slow_dir / "process.json")
        self.assertIsNotNone(process["exit_code"])
        self.assertNotEqual(process["exit_code"], 0)
        self.assertIn("cancelled", runtime.read_json(slow_dir / "error.json")["error"])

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
                config["target"],
                config["limits"],
                self.root / "solver",
                cancel_event=cancel,
            )
            self.assertEqual(result["status"], "infrastructure_error")
            with self.assertRaises(runtime.InfrastructureError):
                run.judge_proof(
                    config["judge"],
                    self.root / "problem.md",
                    self.root / "proof.md",
                    self.root / "judge",
                    cancel_event=cancel,
                )
        popen.assert_not_called()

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
