"""YAML workflow, persistent memory, answer references, and portable prompt bundles."""

import contextlib
import io
import unittest
from pathlib import Path
from unittest.mock import patch

import test_baseline
import yaml
from test_baseline import model

import run
import runtime
import storage


class MemoryTests(unittest.TestCase):
    # Reuse fixture utilities, not the other TestCase's test methods.
    setUp = test_baseline.BaselineTests.setUp
    file = test_baseline.BaselineTests.file
    config = test_baseline.BaselineTests.config
    candidate = test_baseline.BaselineTests.candidate

    def search(self, config, *, resume=False):
        with (
            patch.object(run, "judge_proof", return_value={"score": 1, "category": "PASS"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            return run.search(config, resume=resume)

    def test_yaml_workflow_and_safe_loader(self):
        text = (runtime.ROOT / "workflows" / "workflow.smoke.yaml").read_text()
        with self.assertRaisesRegex(ValueError, "workflow"):
            run.load_config(
                self.file(
                    "bad.yaml",
                    text.replace(
                        "[sample, propose, evaluate, select]", "[propose, sample, evaluate, select]"
                    ),
                )
            )
        with self.assertRaises(yaml.YAMLError):
            run.load_config(self.file("unsafe.yaml", "!!python/object/apply:os.system ['exit']"))

    def test_new_run_reads_prior_memory_and_answers_without_reusing_scores(self):
        config = self.config()
        config["search"]["iterations"] = 1
        answer = self.file("answers/problem_a/reasoning.md", "Strong-model reference trajectory")
        self.search(config)
        before = runtime.bundle_hashes(self.candidate(1))
        config["search"]["run_dir"] = str(self.root / "second-run")
        proposer = run.codex_call
        inspected = []

        def inspect(model_config, prompt, directory, workspace, **kwargs):
            context = runtime.read_json(workspace / "context.json")
            self.assertEqual(context["harness"], "harness2")
            self.assertIsNone(context["incumbent"])
            self.assertEqual(Path(context["answers_dir"]), answer.parent.parent)
            self.assertEqual(Path(context["memory_dir"]), self.root / "memory")
            self.assertTrue((Path(context["memory_dir"]) / "harness1" / "result.json").is_file())
            self.assertEqual(answer.read_text(), "Strong-model reference trajectory")
            inspected.append(True)
            return proposer(model_config, prompt, directory, workspace, **kwargs)

        with patch.object(run, "codex_call", side_effect=inspect):
            best = self.search(config)
        self.assertEqual(inspected, [True])
        self.assertEqual(before, runtime.bundle_hashes(self.candidate(1)))
        result = runtime.read_json(self.candidate(2) / "result.json")
        self.assertIsNone(result["incumbent"])
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["harness"], "harness2")
        self.assertEqual(len(list(self.candidate(2).glob("problem_*/evaluation_*"))), 1)

    def test_proposer_context_works_without_reference_solutions(self):
        for index, name in enumerate(("empty-answers", "trajectory-only"), 1):
            with self.subTest(references=name):
                config = self.config()
                config["search"].update(iterations=1, run_dir=str(self.root / name))
                if index == 2:
                    self.file(
                        "answers/problem_a/reasoning.md", "An incomplete attempt, no solution."
                    )
                self.assertTrue(self.search(config).is_file())
                prompt = (self.candidate(index) / "proposal-001" / "prompt.txt").read_text()
                self.assertIn("Read current_batch.json", prompt)
                self.assertIn("context.json", prompt)
                self.assertIn("Answers are optional inspiration", prompt)
                self.assertIn("Continue without missing", prompt)
                self.assertIn("def solve(problem: str, llm) -> str:", prompt)
                self.assertIn("Student settings:", prompt)
                self.assertIn("runner adds no student prompt", prompt)
                self.assertIn("whether and how", prompt)
                self.assertIn("provided working directory or its children", prompt)
                self.assertIn("memory/harness4/src/.work/episode-", prompt)
                self.assertNotIn("Never send private statements", prompt)
                self.assertIn('"model": "fake"', prompt)
                self.assertIn('"max_calls": 0', prompt)
                self.assertNotIn('"command":', prompt)
                self.assertNotIn("Current incumbent candidate", prompt)
                self.assertNotIn("Ties keep", prompt)
                context = runtime.read_json(self.root / name / "workspace" / "context.json")
                self.assertEqual(Path(context["answers_dir"]), self.root / "answers")
                self.assertFalse(list((self.root / "answers").rglob("solution.md")))

    def test_bundled_prompts_execute_freeze_export_and_resume(self):
        config = self.config()
        proposer = run.codex_call

        def write_bundle(model_config, prompt, directory, workspace, **kwargs):
            response = proposer(model_config, prompt, directory, workspace, **kwargs)
            iteration = runtime.read_json(workspace / "context.json")["iteration"]
            template = workspace / "src" / "prompts" / f"solve-{iteration}.md"
            template.parent.mkdir()
            template.write_text(f"Template {iteration}: build a proof", encoding="utf-8")
            (workspace / "src" / "harness.py").write_text(
                "from pathlib import Path\n"
                f"PROMPT = (Path(__file__).parent / 'prompts/solve-{iteration}.md').read_text(encoding='utf-8')\n"
                "def solve(problem, llm): return llm(PROMPT + '\\n' + problem)\n",
                encoding="utf-8",
            )
            return response

        with (
            patch.object(run, "codex_call", side_effect=write_bundle),
            patch.object(
                run,
                "judge_proof",
                side_effect=[
                    {"score": 0, "category": "FAIL"},
                    {"score": 1, "category": "PASS"},
                    {"score": 0, "category": "FAIL"},
                ],
            ),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config)
        self.assertTrue((best.parent / "prompts" / "solve-2.md").is_file())
        self.assertFalse((best.parent / "prompts" / "solve-1.md").exists())
        manifest = runtime.read_json(self.candidate(2) / "source.json")
        self.assertEqual(set(manifest["files"]), {"harness.py", "prompts/solve-2.md"})
        result = runtime.run_harness(
            best, "Separate problem", model(), config["limits"], self.root / "solve"
        )
        self.assertEqual(result["status"], "ok")
        self.assertIn("Template 2", (self.root / "solve" / "call-001" / "prompt.txt").read_text())
        self.search(config, resume=True)
        (self.candidate(2) / "src" / "prompts" / "solve-2.md").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.search(config, resume=True)

    def test_harness_and_student_share_only_their_evaluation_workspace(self):
        for harness in ("harness1", "harness2"):
            source = self.file(
                f"memory/{harness}/src/harness.py",
                "from pathlib import Path\n"
                "def solve(p, llm):\n"
                "    assert Path.cwd().parent == Path(__file__).parent / '.work'\n"
                "    assert not Path('harness-note.txt').exists()\n"
                "    Path('harness-note.txt').write_text(p)\n"
                "    result = llm(p)\n"
                "    assert Path('counter.txt').read_text() == '1'\n"
                "    return result\n",
            )
            before = runtime.source_hashes(source.parent)
            for name in ("first", "retry"):
                episode = self.root / "memory" / harness / name
                result = runtime.run_harness(
                    source, name, model(), self.config()["limits"], episode
                )
                self.assertEqual(result["status"], "ok")
                workspace = Path(runtime.read_json(episode / "workspace.json")["path"])
                self.assertEqual((workspace / "harness-note.txt").read_text(), name)
                self.assertFalse((episode / "harness-note.txt").exists())
                self.assertEqual(runtime.source_hashes(source.parent), before)
                run.validate_candidate(source, bundle=True)
            self.assertEqual(len(list((source.parent / ".work").iterdir())), 2)
        self.assertFalse((self.root / "counter.txt").exists())

    def test_proposer_cannot_supply_runtime_scratch(self):
        config = self.config()
        proposer = run.codex_call

        def write_scratch(model_config, prompt, directory, workspace, **kwargs):
            response = proposer(model_config, prompt, directory, workspace, **kwargs)
            (workspace / "src" / ".work").mkdir()
            return response

        with (
            patch.object(run, "codex_call", side_effect=write_scratch),
            self.assertRaisesRegex(runtime.InfrastructureError, "reserved for runtime scratch"),
        ):
            self.search(config)
        self.assertFalse((self.candidate(1) / "src").exists())

    def test_source_hashes_ignore_only_top_level_runtime_scratch(self):
        source = self.file("src/harness.py", "def solve(p, llm): return 'proof'\n")
        self.file("src/.work/episode/note.txt", "Scratch")
        self.file("src/prompts/.work/template.txt", "A real bundled prompt")
        hashes = runtime.source_hashes(source.parent)
        self.assertEqual(set(hashes), {"harness.py", "prompts/.work/template.txt"})
        self.assertIn(".work/episode/note.txt", runtime.bundle_hashes(source.parent))

    def test_single_python_file_is_enforced(self):
        source = self.file("src/harness.py", "def solve(p, llm): return 'proof'\n")
        self.file("src/prompts/solve.txt", "A template")
        run.validate_candidate(source, bundle=True)
        self.file("src/helper.py", "VALUE = 1\n")
        with self.assertRaisesRegex(ValueError, "only harness.py"):
            run.validate_candidate(source, bundle=True)

    def test_invalid_bundle_is_feedback_not_evaluated(self):
        config = self.config()
        config["search"]["iterations"] = 1
        proposer = run.codex_call

        def extra_code(*args, **kwargs):
            response = proposer(*args, **kwargs)
            (args[3] / "src" / "extra.py").write_text("pass")
            return response

        with patch.object(run, "codex_call", side_effect=extra_code), self.assertRaises(ValueError):
            self.search(config)
        self.assertEqual(runtime.read_json(self.candidate(1) / "result.json")["status"], "invalid")
        self.assertEqual(list(self.candidate(1).glob("problem_*")), [])

    def test_repeat_problem_keeps_every_evaluation_under_actual_harness(self):
        config = self.config()
        config["search"].update(iterations=3, evaluation_workers=2)
        config["benchmark"]["path"] = str(
            self.file("single.csv", "id,problem_statement\na,Problem A\n")
        )
        self.search(config)
        first = self.candidate(1) / "problem_a"
        episodes = sorted(first.glob("evaluation_*"))
        self.assertEqual(
            [p.name for p in episodes],
            [
                "evaluation_harness1_challenger",
                "evaluation_harness2_incumbent",
                "evaluation_harness3_incumbent",
            ],
        )
        for episode in episodes:
            self.assertEqual((episode / "problem.md").read_text(), "Problem A")
            self.assertEqual((episode / "solution.md").read_text(), "fake proof 1")
            self.assertTrue((episode / "solver-001" / "call-001" / "stdout.jsonl").is_file())
            self.assertEqual(runtime.read_json(episode / "evaluation.json")["harness"], "harness1")
        before = runtime.bundle_hashes(self.root / "memory")
        self.search(config, resume=True)
        self.assertEqual(before, runtime.bundle_hashes(self.root / "memory"))

    def test_answers_are_hashed_and_changes_block_resume(self):
        config = self.config()
        config["search"]["iterations"] = 1
        answer = self.file("answers/problem_a/trajectory.jsonl", '{"text":"reference"}\n')
        self.search(config)
        identity = runtime.read_json(self.root / "run" / "run.json")["identity"]
        self.assertIn("problem_a/trajectory.jsonl", identity["answers_sha256"])
        answer.write_text("changed")
        with self.assertRaisesRegex(ValueError, "answers"):
            self.search(config, resume=True)

    def test_nonempty_external_memory_is_not_overwritten(self):
        config = self.config()
        config["search"]["iterations"] = 1
        self.file("memory/harness7/src/harness.py", "# supplied historical example\n")
        before = runtime.bundle_hashes(self.candidate(7))
        best = self.search(config)
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["harness"], "harness8")
        self.assertEqual(before, runtime.bundle_hashes(self.candidate(7)))
        (self.candidate(7) / "src" / "harness.py").write_text("modified history")
        with self.assertRaisesRegex(ValueError, "Pre-existing memory changed"):
            self.search(config, resume=True)

    def test_problem_paths_are_safe_and_case_collisions_rejected(self):
        for identifier in ("../escape", "C:\\test", "CON", "a/b", "x.", "x" * 500):
            folder = storage.problem_folder(identifier)
            self.assertTrue(folder.startswith("problem_"))
            self.assertNotIn("/", folder)
            self.assertNotIn("\\", folder)
            self.assertFalse(folder.endswith("."))
            self.assertLess(len(folder), 110)
        self.assertEqual(storage.problem_folder("DG-GRAPH-04"), "problem_DG-GRAPH-04")
        config = self.config()["benchmark"]
        config["path"] = str(self.file("case.csv", "id,problem_statement\na,P\nA,Q\n"))
        with self.assertRaisesRegex(ValueError, "collide"):
            run.load_problems(config)

    def test_storage_paths_cannot_overlap(self):
        config = self.config()
        config["storage"]["answers_dir"] = str(self.root / "memory" / "answers")
        with self.assertRaisesRegex(ValueError, "non-nested"):
            storage.validate_paths(config)


if __name__ == "__main__":
    unittest.main()
