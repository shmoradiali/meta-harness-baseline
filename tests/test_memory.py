"""Workflow YAML, persistent memory, answers, the proposer's view of them, and prompt bundles."""

import os
import unittest
from pathlib import Path
from unittest.mock import patch

import test_baseline
import yaml
from test_baseline import model, review, reviews

import run
import runtime
import storage


def fake_solver(source, problem, students, limits, directory, **options):
    """run_harness without a child process: one proof, fixed tokens and time per harness. Its
    result.json has the older shape (no "tokens"): the evaluation backfills them from usage."""
    directory.mkdir(parents=True, exist_ok=True)
    number = int(source.parent.parent.name.removeprefix("harness"))
    (directory / "work").mkdir()
    (directory / "work" / "notes.md").write_text(f"Work of harness{number}")
    (directory / "proof.md").write_text(f"Proof by harness{number}")
    usage = {
        students[0]["model"]: {
            "calls": number,
            "input": 1000 * number,
            "output": 100 * number,
            "cost_usd": 0.5 * number,
        }
    }
    result = {
        "status": "ok",
        "calls": number,
        "seconds": 10.0 * number,
        "usage": usage,
        "cost_usd": 0.5 * number,
        "sandbox": "none",
    }
    runtime.write_json(directory / "result.json", result)
    return result


class MemoryTests(unittest.TestCase):
    # Reuse fixture utilities, not the other TestCase's test methods.
    setUp = test_baseline.BaselineTests.setUp
    file = test_baseline.BaselineTests.file
    config = test_baseline.BaselineTests.config
    candidate = test_baseline.BaselineTests.candidate
    evaluation = test_baseline.BaselineTests.evaluation
    search = test_baseline.BaselineTests.search

    def test_yaml_workflow_and_safe_loader(self):
        text = test_baseline.WORKFLOW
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
        answer = self.file("answers/a.md", "Strong-model reference answer")
        with patch.object(run, "judge_proof", return_value=review(1)):
            self.search(config)
        before = runtime.bundle_hashes(self.candidate(1))
        config["search"]["run_dir"] = str(self.root / "second-run")
        proposer = run.codex_call
        inspected = []

        def inspect(model_config, prompt, directory, workspace, **kwargs):
            context = runtime.read_json(workspace / "context.json")
            self.assertEqual(context["harness"], "harness2")
            self.assertIsNone(context["incumbent"])
            self.assertEqual(context["answers"], {"a": ["a.md"], "b": []})
            self.assertEqual(Path(context["answers_dir"]) / "a.md", answer)
            self.assertTrue((Path(context["memory_dir"]) / "harness1" / "result.json").is_file())
            index = runtime.read_json(workspace / "memory_index.json")
            self.assertEqual([h["harness"] for h in index["harnesses"]], ["harness1"])
            self.assertFalse(index["harnesses"][0]["this_run"])
            self.assertEqual(index["problems"][0]["solved_by"], ["harness1"])
            inspected.append(True)
            return proposer(model_config, prompt, directory, workspace, **kwargs)

        with (
            patch.object(run, "codex_call", side_effect=inspect),
            patch.object(run, "judge_proof", return_value=review(1)),
        ):
            best = self.search(config)
        self.assertEqual(inspected, [True])
        self.assertEqual(before, runtime.bundle_hashes(self.candidate(1)))
        result = runtime.read_json(self.candidate(2) / "result.json")
        self.assertIsNone(result["incumbent"])
        self.assertEqual(result["incumbent_evaluations"], {})
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["harness"], "harness2")
        self.assertEqual(len(list(self.candidate(2).glob("problem_*/evaluation_*"))), 2)

    def test_context_json_and_proposer_prompt(self):
        config = self.config()
        config["search"]["iterations"] = 1
        config["target2"] = {
            **test_baseline.model(),
            "backend": "claude",
            "model": "fake-claude",
            "shell": False,
            "price_cached_input": 0.25,
        }
        del config["target2"]["compact_tokens"], config["target2"]["windows_sandbox"]
        self.file("answers/b/proof.md", "Reference proof")
        self.file("answers/b/notes/trajectory.txt", "Reference trajectory")
        self.file("answers/.gitkeep", "")
        with (
            patch.object(run, "run_harness", side_effect=fake_solver),
            patch.object(run, "judge_proof", return_value=review(1)),
        ):
            self.search(config)
        workspace = self.root / "run" / "workspace"
        context = runtime.read_json(workspace / "context.json")
        self.assertEqual(
            list(context),
            [
                "iteration",
                "harness",
                "incumbent",
                "run_id",
                "memory_dir",
                "answers_dir",
                "papers_dir",
                "problems_path",
                "answers",
                "students",
                "limits",
                "selection",
                "sandbox",
            ],
        )
        run_id = runtime.read_json(self.root / "run" / "run.json")["id"]
        self.assertEqual(
            (context["iteration"], context["harness"], context["incumbent"], context["run_id"]),
            (1, "harness1", None, run_id),
        )
        self.assertEqual(Path(context["memory_dir"]), self.root / "memory")
        self.assertEqual(Path(context["problems_path"]), self.root / "problems.csv")
        self.assertEqual(context["papers_dir"], "")
        self.assertEqual(
            context["answers"], {"a": [], "b": ["b/notes/trajectory.txt", "b/proof.md"]}
        )
        self.assertEqual(
            [(s["name"], s["backend"], s["shell"]) for s in context["students"]],
            [("fake", "codex", True), ("fake-claude", "claude", False)],
        )
        self.assertEqual(
            context["students"][0],
            {
                "name": "fake",
                "backend": "codex",
                "effort": "xhigh",
                "tools": True,
                "shell": True,
                "web_search": "live",
                "timeout_seconds": 10,
                "prices": {"input": 10.0, "cached_input": 1.0, "cache_write": 12.5, "output": 50.0},
                "token_weights": {
                    "fresh_input": 1.0,
                    "cached_input": 0.1,
                    "cache_write": 1.25,
                    "output": 5.0,
                },
            },
        )
        self.assertEqual(context["students"][1]["token_weights"]["cached_input"], 0.025)
        self.assertEqual(context["students"][1]["prices"]["cached_input"], 0.25)
        self.assertEqual(context["limits"], run.proposer_limits(config))
        self.assertNotIn("max_calls", context["limits"])
        self.assertEqual(
            context["selection"],
            {
                "order": ["solved", "tokens", "seconds", "memory"],
                "cost_scope": "solved",
                "cost_margin": 0.1,
                "time_margin": 0.1,
                "memory_margin": 0.1,
            },
        )
        self.assertFalse(context["sandbox"])
        prompt = (self.candidate(1) / "proposal-001" / "prompt.txt").read_text()
        self.assertTrue(prompt.startswith((runtime.ROOT / "prompts/proposer.md").read_text()))
        self.assertIn('Base model settings: [{"name": "fake", "backend": "codex"', prompt)
        self.assertIn('{"name": "fake-claude", "backend": "claude"', prompt)
        self.assertIn('Per-problem limits: {"problem_timeout_seconds": ', prompt)
        self.assertNotIn('"max_calls"', prompt)
        self.assertNotIn('"command":', prompt)
        self.assertNotIn("## Research", prompt)  # Research is off in this configuration.
        # Both base models reach the harness, the default first.
        self.assertEqual([s["model"] for s in run.students(config)], ["fake", "fake-claude"])
        manifest = runtime.read_json(self.root / "run" / "best" / "manifest.json")
        self.assertEqual(manifest["target2"]["model"], "fake-claude")

    def test_memory_index_contents(self):
        config = self.config()
        self.file("answers/a.md", "Reference answer")
        # harness1: a passes, b is rejected. harness2: a passes with a fix, b passes.
        verdicts = [review(1), review(0), review(1, "PASS_WITH_FIX"), review(1)]
        with (
            patch.object(run, "run_harness", side_effect=fake_solver),
            patch.object(run, "judge_proof", side_effect=verdicts),
        ):
            self.search(config)
        # The index the round-2 proposer read: only harness1 existed then.
        early = runtime.read_json(self.root / "run" / "workspace" / "memory_index.json")
        self.assertEqual((early["harness"], early["incumbent"]), ("harness2", "harness1"))
        self.assertEqual([h["harness"] for h in early["harnesses"]], ["harness1"])
        self.file("memory/harness7/src/harness.py", "def solve(p, llm): return llm(p)\n")
        run_id = runtime.read_json(self.root / "run" / "run.json")["id"]
        problems = run.load_problems(config["benchmark"])
        index = storage.memory_index(
            config, run_id=run_id, current="harness3", incumbent="harness2", problems=problems
        )
        self.assertEqual(Path(index["memory_dir"]), self.root / "memory")
        self.assertIn("by the base models' current price_* ratios", index["note"])
        a, b = index["problems"]
        self.assertEqual(
            (a["id"], a["answers"], a["solved_by"]), ("a", ["a.md"], ["harness1", "harness2"])
        )
        self.assertEqual(
            a["cheapest_solve"],
            {
                "harness": "harness1",
                "evaluation": "harness1/problem_a/evaluation_harness1_challenger",
                "tokens_weighted": 1500.0,  # 1000 fresh input + 100 output * 5
                "tokens_total": 1100,
                "seconds": 10.0,
                "memory_peak_mb": None,
            },
        )
        self.assertEqual((b["answers"], b["solved_by"]), ([], ["harness2"]))
        self.assertEqual(b["cheapest_solve"]["harness"], "harness2")
        names = [h["harness"] for h in index["harnesses"]]
        self.assertEqual(names, ["harness2", "harness1", "harness7"])
        second, first, external = index["harnesses"]
        self.assertEqual(
            (second["this_run"], second["round"], second["origin"], second["incumbent"]),
            (True, 2, "proposed", True),
        )
        self.assertEqual(second["rationale"], "harness2/rationale.md")
        self.assertEqual(second["source"], "harness2/src")
        self.assertEqual(second["decision"]["rule"], "solved")
        self.assertEqual(
            (external["this_run"], external["origin"], external["evaluations"]),
            (False, "external", []),
        )
        rows = {row["problem"]: row for row in first["evaluations"]}
        self.assertEqual(rows["a"]["category"], "PASS")
        self.assertEqual(rows["b"]["category"], "REJECT")
        self.assertEqual(rows["b"]["calls"], {"fake": 1})
        self.assertEqual(
            rows["b"]["work"], "harness1/problem_b/evaluation_harness1_challenger/solver-001/work"
        )
        self.assertEqual(
            rows["b"]["verdict"], "harness1/problem_b/evaluation_harness1_challenger/verdict.json"
        )
        self.assertIsNone(rows["b"]["judge_fixed_proof"])
        fixed = {row["problem"]: row for row in second["evaluations"]}["a"]
        self.assertEqual(
            fixed["judge_fixed_proof"],
            "harness2/problem_a/evaluation_harness2_challenger/judge-fixed-proof.md",
        )
        self.assertEqual((fixed["round"], fixed["role"]), ("harness2", "challenger"))
        self.assertEqual(
            first["totals"],
            {
                "evaluations": 2,
                "solved": 1,
                "tokens_weighted": 3000.0,
                "tokens_total": 2200,
                "seconds": 20.0,
                "memory_peak_mb_max": None,
                "calls": 2,
            },
        )
        for row in first["evaluations"] + second["evaluations"]:
            for key in ("evaluation", "work", "verdict", "solution"):
                self.assertTrue((self.root / "memory" / row[key]).exists(), row[key])
        text = storage.index_markdown(index)
        self.assertIn("## Problems", text)
        self.assertIn("### harness2 (this run, round 2, proposed, incumbent)", text)
        self.assertIn("| a | PASS_WITH_FIX | 3000 | 2200 | 20 | - | fake: 2 |", text)
        self.assertNotIn("USD", text)
        self.assertIn("### harness7 (not from a run, external)", text)
        self.assertIn(second["decision"]["reason"], text)
        workspace = self.root / "run" / "workspace"
        self.assertTrue((workspace / "memory_index.md").read_text().startswith("# Memory index"))

    def test_memory_index_tolerates_old_and_broken_records(self):
        config = self.config()
        old = self.root / "memory" / "harness3" / "problem_a" / "evaluation_harness3_challenger"
        self.file(f"{old}/result.json", '{"id": "a", "score": 0.5, "category": "REPAIRED"}')
        self.file(f"{old}/solver-001/call-001/request.json", '{"model": {"model": "older"}}')
        self.file("memory/harness3/problem_a/problem.json", '{"id": "a"}')
        self.file("memory/harness3/result.json", "not json")
        broken = self.root / "memory" / "harness3" / "problem_b" / "evaluation_harness3_challenger"
        self.file(f"{broken}/result.json", "[]")
        problems = [{"id": "a", "problem_statement": "A"}]
        index = storage.memory_index(
            config, run_id="x", current="harness4", incumbent=None, problems=problems
        )
        (harness,) = index["harnesses"]
        (row,) = harness["evaluations"]
        self.assertEqual((row["category"], row["calls"]), ("REPAIRED", {"older": 1}))
        self.assertIsNone(harness["status"])
        self.assertEqual(index["problems"][0]["solved_by"], [])
        self.assertIn("REPAIRED", storage.index_markdown(index))

    def test_proposer_access_profile(self):
        """The proposer reads memory, answers, problems and papers, never the judge; it writes only
        its workspace."""
        for network in (True, False):
            with self.subTest(network=network):
                self.setUp()
                config = self.config()
                config["search"].update(iterations=1, sandbox=True)
                config["proposer"].update(papers_dir=str(self.root / "papers"), network=network)
                with (
                    patch.object(run, "run_harness", side_effect=fake_solver),
                    patch.object(run, "judge_proof", return_value=review(1)),
                ):
                    self.search(config)
                request = runtime.read_json(self.candidate(1) / "proposal-001" / "request.json")
                self.assertEqual(request["role"], "proposer")
                access = request["access"]
                self.assertEqual(access["sandbox"], "permission_profile")
                self.assertEqual(access["network"], network)
                entries = access["filesystem"]

                def real(name):
                    return os.path.realpath(self.root / name)

                self.assertEqual(entries[real("memory")], "read")
                self.assertEqual(entries[real("answers")], "read")
                self.assertEqual(entries[real("problems.csv")], "read")
                self.assertEqual(entries[real("papers")], "read")
                self.assertEqual(entries[":workspace_roots"], {".": "write"})
                modes = [mode for name, mode in entries.items() if not name.startswith(":")]
                self.assertNotIn("write", modes)
                hidden = [
                    runtime.ROOT / "judge",
                    Path(real("run")) / "judge",
                    Path(real("run")) / "sandbox",
                ]
                for name, mode in entries.items():
                    if name.startswith(":"):
                        continue
                    for folder in hidden:
                        self.assertFalse(folder.is_relative_to(name), (name, mode, folder))
                launch = runtime.read_json(self.candidate(1) / "proposal-001" / "launch.json")
                flags = " ".join(launch["command"])
                self.assertIn('default_permissions="mh_proposer"', flags)
                self.assertEqual("permissions.mh_proposer.network" in flags, network)
                self.assertNotIn("--sandbox", launch["command"])
                self.assertEqual(Path(launch["cwd"]), Path(real("run")) / "workspace")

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
                f"PROMPT = (Path(__file__).parent / 'prompts/solve-{iteration}.md').read_text()\n"
                "def solve(problem, llm): return llm(PROMPT + '\\n' + problem)\n",
                encoding="utf-8",
            )
            return response

        with (
            patch.object(run, "codex_call", side_effect=write_bundle),
            patch.object(run, "judge_proof", side_effect=reviews(0, 0, 1, 0)),
        ):
            best = self.search(config)
        self.assertTrue((best.parent / "prompts" / "solve-2.md").is_file())
        self.assertFalse((best.parent / "prompts" / "solve-1.md").exists())
        manifest = runtime.read_json(self.candidate(2) / "source.json")
        self.assertEqual(set(manifest["files"]), {"harness.py", "prompts/solve-2.md"})
        result = runtime.run_harness(
            best,
            "Separate problem",
            [model()],
            config["limits"],
            self.root / "solve",
            sandbox_root=self.root / "solve-sandbox",
            sandbox=False,
        )
        self.assertEqual(result["status"], "ok")
        self.assertIn("Template 2", (self.root / "solve" / "call-001" / "prompt.txt").read_text())
        self.search(config, resume=True)
        (self.candidate(2) / "src" / "prompts" / "solve-2.md").write_text("changed")
        with self.assertRaisesRegex(ValueError, "changed"):
            self.search(config, resume=True)

    def test_harness_runs_in_a_fresh_episode_and_its_work_is_kept(self):
        config = self.config()
        config["search"]["iterations"] = 1
        proposer = run.codex_call

        def write(model_config, prompt, directory, workspace, **kwargs):
            response = proposer(model_config, prompt, directory, workspace, **kwargs)
            (workspace / "src" / "harness.py").write_text(
                "from pathlib import Path\n"
                "def solve(problem, llm):\n"
                "    here = Path.cwd()\n"
                "    assert Path('problem.md').read_text() == problem\n"
                "    assert not Path('harness-note.txt').exists()\n"
                "    assert here.parent != Path(__file__).parent\n"
                "    Path('harness-note.txt').write_text(problem)\n"
                "    result = llm(problem)\n"
                "    assert Path('counter.txt').read_text() == '1'\n"
                "    print('harness log line')\n"
                "    return result\n",
            )
            return response

        with (
            patch.object(run, "codex_call", side_effect=write),
            patch.object(run, "judge_proof", return_value=review(1)),
        ):
            self.search(config)
        for index, statement in ((1, "Problem A"), (2, "Problem B")):
            solver = self.evaluation(1, 1, "challenger", index) / "solver-001"
            self.assertEqual(runtime.read_json(solver / "result.json")["status"], "ok")
            self.assertEqual((solver / "work" / "harness-note.txt").read_text(), statement)
            self.assertIn("harness log line", (solver / "harness.log").read_text())
        self.assertEqual(
            set(runtime.read_json(self.candidate(1) / "source.json")["files"]), {"harness.py"}
        )
        storage.verify_source(self.candidate(1))
        self.assertFalse((self.candidate(1) / "src" / ".work").exists())
        self.assertFalse((self.root / "counter.txt").exists())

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

        with (
            patch.object(run, "codex_call", side_effect=extra_code),
            self.assertRaisesRegex(ValueError, "No valid candidate"),
        ):
            self.search(config)
        self.assertEqual(runtime.read_json(self.candidate(1) / "result.json")["status"], "invalid")
        self.assertEqual(list(self.candidate(1).glob("problem_*")), [])

    def test_repeat_problem_keeps_every_evaluation_under_actual_harness(self):
        for reevaluate in (False, True):
            with self.subTest(reevaluate_incumbent=reevaluate):
                self.setUp()
                config = self.config()
                config["search"].update(
                    iterations=3, evaluation_workers=2, reevaluate_incumbent=reevaluate
                )
                config["benchmark"]["path"] = str(
                    self.file("single.csv", "id,problem_statement\na,Problem A\n")
                )
                with patch.object(run, "judge_proof", return_value=review(1)):
                    self.search(config)
                episodes = sorted(p.name for p in self.root.glob("memory/*/problem_a/evaluation_*"))
                incumbent = ["evaluation_harness2_incumbent", "evaluation_harness3_incumbent"]
                expected = ["evaluation_harness1_challenger"]
                expected += ["evaluation_harness2_challenger", "evaluation_harness3_challenger"]
                self.assertEqual(episodes, sorted(expected + (incumbent if reevaluate else [])))
                first = self.candidate(1) / "problem_a"
                for episode in first.glob("evaluation_*"):
                    self.assertEqual((episode / "problem.md").read_text(), "Problem A")
                    self.assertEqual((episode / "solution.md").read_text(), "fake proof 1")
                    self.assertTrue(
                        (episode / "solver-001" / "call-001" / "stdout.jsonl").is_file()
                    )
                    meta = runtime.read_json(episode / "evaluation.json")
                    self.assertEqual(meta["harness"], "harness1")
                rounds = runtime.read_json(self.root / "run" / "rounds.json")
                self.assertEqual([r["winner"] for r in rounds], [1, 1, 1])
                used = rounds[2]["incumbent_evaluations"]["a"]
                self.assertEqual(
                    used,
                    "harness1/problem_a/"
                    + (
                        "evaluation_harness3_incumbent"
                        if reevaluate
                        else "evaluation_harness1_challenger"
                    ),
                )
                before = runtime.bundle_hashes(self.root / "memory")
                with patch.object(run, "judge_proof", return_value=review(1)):
                    self.search(config, resume=True)
                self.assertEqual(before, runtime.bundle_hashes(self.root / "memory"))

    def test_answers_are_recorded_but_changes_do_not_block_resume(self):
        config = self.config()
        config["search"]["iterations"] = 1
        answer = self.file("answers/a/trajectory.jsonl", '{"text":"reference"}\n')
        with patch.object(run, "judge_proof", return_value=review(1)):
            self.search(config)
        state = runtime.read_json(self.root / "run" / "run.json")
        self.assertNotIn("answers_sha256", state["identity"])
        self.assertIn("a/trajectory.jsonl", state["soft"]["answers_sha256"])
        # Answers may change between rounds: the user adds or corrects them for the proposer.
        answer.write_text("changed")
        self.file("answers/b.tex", "A new answer")
        with patch.object(run, "judge_proof", return_value=review(1)):
            self.search(config, resume=True)
        soft = runtime.read_json(self.root / "run" / "run.json")["soft"]["answers_sha256"]
        self.assertEqual(set(soft), {"a/trajectory.jsonl", "b.tex"})
        self.assertEqual(
            soft["a/trajectory.jsonl"], runtime.bundle_hashes(answer.parent)["trajectory.jsonl"]
        )

    def test_answer_files_layouts(self):
        answers = self.root / "answers"
        self.file("answers/p1.md", "Answer")
        self.file("answers/p1.extra.md", "Not p1: its stem is p1.extra")
        self.file("answers/p2/proof.md", "Proof")
        self.file("answers/p2/.hidden", "skip")
        self.file("answers/p2/logs/run.jsonl", "{}")
        self.file(f"answers/{storage.problem_folder('a/b')}/old.md", "Legacy layout")
        self.file("answers/.DS_Store", "skip")
        # The user's layout: .tex, .txt and extensionless answers; ids with digits and _.
        self.file("answers/01_det_par_reach.tex", "TeX answer")
        self.file("answers/02_steiner_lower.txt", "Text answer")
        self.file("answers/03_dirmincut", "Answer without an extension")
        self.file("answers/x.y", "id x.y without an extension, or id x with extension .y")
        self.assertEqual(storage.answer_files(answers, "p1"), ["p1.md"])
        self.assertEqual(storage.answer_files(answers, "p2"), ["p2/logs/run.jsonl", "p2/proof.md"])
        self.assertEqual(
            storage.answer_files(answers, "a/b"), [f"{storage.problem_folder('a/b')}/old.md"]
        )
        self.assertEqual(
            storage.answer_files(answers, "01_det_par_reach"), ["01_det_par_reach.tex"]
        )
        self.assertEqual(
            storage.answer_files(answers, "02_steiner_lower"), ["02_steiner_lower.txt"]
        )
        self.assertEqual(storage.answer_files(answers, "03_dirmincut"), ["03_dirmincut"])
        self.assertEqual(storage.answer_files(answers, "03_dirmin"), [])
        self.assertEqual(storage.answer_files(answers, "x.y"), ["x.y"])
        self.assertEqual(storage.answer_files(answers, "x"), ["x.y"])
        # A suffix of digits only is part of the name: answers/1.5 is problem 1.5's, not 1's.
        self.file("answers/1.5", "Answer to problem 1.5")
        self.file("answers/1.tex", "Answer to problem 1")
        self.assertEqual(storage.answer_files(answers, "1"), ["1.tex"])
        self.assertEqual(storage.answer_files(answers, "1.5"), ["1.5"])
        self.assertEqual(storage.answer_files(answers, "p3"), [])
        self.assertEqual(storage.answer_files(self.root / "missing", "p1"), [])

    def test_nonempty_external_memory_is_not_overwritten(self):
        config = self.config()
        config["search"]["iterations"] = 1
        self.file("memory/harness7/src/harness.py", "# supplied historical example\n")
        before = runtime.bundle_hashes(self.candidate(7))
        with patch.object(run, "judge_proof", return_value=review(1)):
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
        for section, key, value in (
            ("storage", "answers_dir", "memory/answers"),
            ("proposer", "papers_dir", "answers/papers"),
            ("benchmark", "path", "memory/jobs"),
            ("benchmark", "path", "run/problems.csv"),
            ("proposer", "papers_dir", "run"),
        ):
            with self.subTest(setting=f"{section}.{key}", value=value):
                config = self.config()
                config[section][key] = str(self.root / value)
                with self.assertRaisesRegex(ValueError, "non-nested"):
                    storage.validate_paths(config)
        config = self.config()
        config["benchmark"]["path"] = str(runtime.ROOT.parent)
        with self.assertRaisesRegex(ValueError, "runner repository"):
            storage.validate_paths(config)
        config = self.config()
        config["benchmark"]["path"] = str(runtime.ROOT / "jobs")
        config["proposer"]["papers_dir"] = str(runtime.ROOT / "papers")
        storage.validate_paths(config)


if __name__ == "__main__":
    unittest.main()
