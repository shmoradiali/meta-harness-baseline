"""Pause and continue: --stop-after, paused.json, the run identity that --resume compares (hard
parts) and what may change between rounds (soft parts), and --accept-runner-changes. Offline."""

import contextlib
import copy
import io
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_baseline
import yaml
from test_baseline import FAKE, FAKE_JUDGE, review
from test_memory import fake_solver
from test_seeding import SEED_FILES

import run
import runtime
import storage


def nothing(*args, **kwargs):
    raise AssertionError("a paused run must not do any work")


class ResumeTests(unittest.TestCase):
    setUp = test_baseline.BaselineTests.setUp
    file = test_baseline.BaselineTests.file
    config = test_baseline.BaselineTests.config
    candidate = test_baseline.BaselineTests.candidate

    def search(self, config, **options):
        """run.search with the solver and judge replaced (one proof per problem, all solved)."""
        with (
            patch.object(run, "run_harness", side_effect=fake_solver),
            patch.object(run, "judge_proof", return_value=review(1)),
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()) as errors,
        ):
            result = run.search(config, **options)
        self.errors = errors.getvalue()
        return result

    def paused(self):
        return runtime.read_json(self.root / "run" / "paused.json")

    def rounds(self):
        return [r["iteration"] for r in runtime.read_json(self.root / "run" / "rounds.json")]

    def harnesses(self):
        return sorted(p.name for p in (self.root / "memory").glob("harness*"))

    def seeded(self):
        for name, text in SEED_FILES.items():
            self.file(f"seed/{name}", text)
        config = self.config()
        config["search"]["seed_harness"] = str(self.root / "seed")
        return config

    # --- Pausing ------------------------------------------------------------------------------

    def test_pause_after_the_seed_round_then_continue_to_the_end(self):
        config = self.seeded()
        config["search"]["iterations"] = 3
        with patch.object(run, "propose", side_effect=nothing):
            self.assertIsNone(self.search(config, stop_after=1))
        paused = self.paused()
        self.assertEqual(
            {key: value for key, value in paused.items() if key != "at"},
            {"after_round": 1, "next_round": 2, "iterations": 3, "reason": "requested"},
        )
        self.assertRegex(paused["at"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        # Round 1 is complete and exported; round 2 has not started (no harness2, no proposal).
        self.assertEqual(self.rounds(), [1])
        self.assertEqual(self.harnesses(), ["harness1"])
        manifest = runtime.read_json(self.root / "run" / "best" / "manifest.json")
        self.assertEqual(manifest["selected_after_round"], 1)
        # Continue: the same run goes on with round 2 (the proposer's first challenger).
        best = self.search(config, resume=True)
        self.assertTrue(best.is_file())
        self.assertFalse((self.root / "run" / "paused.json").exists())
        self.assertEqual(self.rounds(), [1, 2, 3])
        self.assertEqual(self.harnesses(), ["harness1", "harness2", "harness3"])
        self.assertEqual([p.name for p in self.candidate(2).glob("proposal-*")], ["proposal-001"])
        run_id = runtime.read_json(self.root / "run" / "run.json")["id"]
        for number in (1, 2, 3):
            origin = runtime.read_json(self.candidate(number) / "origin.json")
            self.assertEqual(origin, {"run_id": run_id, "iteration": number})

    def test_pause_marker_lifecycle(self):
        config = self.config()
        config["search"]["iterations"] = 3
        self.assertIsNone(self.search(config, stop_after=1))
        self.assertEqual(self.paused()["after_round"], 1)
        # A run already at the pause point pauses again at once, without doing any work.
        with (
            patch.object(run, "propose", side_effect=nothing),
            patch.object(run, "evaluate_round", side_effect=nothing),
            patch.object(storage, "allocate", wraps=storage.allocate) as made,
        ):
            self.assertIsNone(self.search(config, resume=True, stop_after=1))
        self.assertEqual([call.args[1] for call in made.call_args_list], [1])
        self.assertEqual(self.paused()["after_round"], 1)
        # A later pause point: round 2 runs, then the run pauses after it.
        self.assertIsNone(self.search(config, resume=True, stop_after=2))
        self.assertEqual((self.paused()["after_round"], self.paused()["next_round"]), (2, 3))
        self.assertEqual(self.rounds(), [1, 2])
        # Past the pause point: a run at round 2 asked to stop after round 1 pauses after 2.
        with patch.object(run, "propose", side_effect=nothing):
            self.assertIsNone(self.search(config, resume=True, stop_after=1))
        self.assertEqual(self.paused()["after_round"], 2)
        # Starting rounds removes the marker, also when the run then fails.
        with (
            self.assertRaisesRegex(runtime.InfrastructureError, "offline"),
            patch.object(run, "propose", side_effect=runtime.InfrastructureError("offline")),
        ):
            self.search(config, resume=True)
        self.assertFalse((self.root / "run" / "paused.json").exists())
        # A pause point at or past the last round is no pause.
        self.assertTrue(self.search(config, resume=True, stop_after=3).is_file())
        self.assertFalse((self.root / "run" / "paused.json").exists())
        self.assertEqual(self.rounds(), [1, 2, 3])
        # A finished run resumed with an early pause point has nothing left to pause before.
        self.assertTrue(self.search(config, resume=True, stop_after=1).is_file())
        self.assertFalse((self.root / "run" / "paused.json").exists())

    def test_stop_after_must_be_a_positive_whole_number(self):
        for value in (0, -1, 1.5, True, "1"):
            with self.subTest(value=value), self.assertRaisesRegex(ValueError, "--stop-after"):
                self.search(self.config(), stop_after=value)

    def test_iterations_raised_from_one_to_three_across_a_pause(self):
        config = self.config()
        config["search"]["iterations"] = 1
        self.assertTrue(self.search(config, stop_after=1).is_file())  # N >= iterations: no pause
        self.assertFalse((self.root / "run" / "paused.json").exists())
        self.assertEqual(self.rounds(), [1])
        config["search"]["iterations"] = 3
        self.assertIsNone(self.search(config, resume=True, stop_after=2))
        self.assertEqual(self.paused(), {**self.paused(), "after_round": 2, "iterations": 3})
        self.assertTrue(self.search(config, resume=True).is_file())
        self.assertEqual(self.rounds(), [1, 2, 3])
        soft = runtime.read_json(self.root / "run" / "run.json")["soft"]
        self.assertEqual(soft["iterations"], 3)

    # --- What may and may not change between rounds -------------------------------------------

    def test_soft_changes_do_not_block_resume(self):
        config = self.seeded()
        config["search"]["iterations"] = 2
        self.assertIsNone(self.search(config, stop_after=1))
        before = runtime.read_json(self.root / "run" / "run.json")
        changed = copy.deepcopy(config)
        changed["proposer"].update(
            model="another-proposer", effort="low", timeout_seconds=99, web_search="live"
        )
        changed["proposer"]["command"] = [*changed["proposer"]["command"], "--fake-reasoning"]
        changed["search"]["iterations"] = 4
        changed["search"]["evaluation_workers"] = 6
        changed["target"]["effort"] = "high"  # A base model's effort is soft too.
        self.file("answers/a.tex", "A new reference answer")
        self.file("answers/b", "An answer without an extension")
        digest = run.digest

        def edited_prompts(path):
            if Path(path).name in ("proposer.md", "proposer_research.md", "research.py"):
                return "edited"
            return digest(path)

        with patch.object(run, "digest", side_effect=edited_prompts):
            check = run.resume_check(changed)
            self.assertEqual(
                check, {"run_exists": True, "can_resume": True, "differences": [], "parts": []}
            )
            changed["search"]["iterations"] = 2
            self.assertTrue(self.search(changed, resume=True).is_file())
        after = runtime.read_json(self.root / "run" / "run.json")
        self.assertEqual(after["id"], before["id"])
        self.assertEqual(after["identity"], before["identity"])
        soft = after["soft"]
        self.assertEqual(soft["proposer"]["model"], "another-proposer")
        self.assertEqual(soft["evaluation_workers"], 6)
        self.assertEqual(set(soft["answers_sha256"]), {"a.tex", "b"})
        self.assertEqual(
            soft["source_sha256"],
            {
                "research.py": "edited",
                "prompts/proposer.md": "edited",
                "prompts/proposer_research.md": "edited",
            },
        )
        self.assertNotEqual(soft["at"], "")
        prompt = (self.candidate(2) / "proposal-001" / "request.json").read_text()
        self.assertIn("another-proposer", prompt)

    def test_base_model_effort_and_ultracode_may_change_between_rounds(self):
        """As for runs/tcs: run.json holds target2's effort (written before effort and ultracode
        were soft) and no ultracode; the run continues at another effort with ultracode on."""
        config = self.config()
        config["target2"] = {
            "backend": "claude",
            "command": ["claude"],
            "model": "fake-claude",
            "effort": "high",
            "tools": True,
            "shell": False,
        }
        saved = run.run_identity(config)
        saved["config"]["target2"]["effort"] = "high"  # what the earlier runner kept
        (self.root / "run").mkdir()
        runtime.write_json(self.root / "run" / "run.json", {"identity": saved})
        changed = copy.deepcopy(config)
        changed["target2"].update(effort="max", ultracode=True)
        changed["target"]["effort"] = "max"
        self.assertEqual(
            run.resume_check(changed),
            {"run_exists": True, "can_resume": True, "differences": [], "parts": []},
        )
        changed["target2"]["shell"] = True  # Any other setting of a base model still blocks.
        check = run.resume_check(changed)
        self.assertEqual(check["parts"], ["config"])
        self.assertEqual(check["differences"], ["settings: target2.shell: false -> true"])

    def test_hard_changes_block_resume_with_named_parts(self):
        config = self.seeded()
        config["search"]["iterations"] = 2
        self.assertIsNone(self.search(config, stop_after=1))
        bundle, digest = run.bundle_hashes, run.digest

        def judge_changed(directory, **kwargs):
            hashes = bundle(directory, **kwargs)
            if directory == runtime.ROOT / "judge":
                hashes["prompts/critic.md"] = "changed"
            return hashes

        def runner_changed(path):
            return "changed" if Path(path).name == "runtime.py" else digest(path)

        def setting(section, key, value):
            def change(c):
                c[section][key] = value

            return change

        cases = (
            ("base models", setting("target", "model", "other"), ["config"],
             "settings: target.model: fake -> other"),
            ("second base model", lambda c: c.update(target2={**c["target"], "model": "two"}),
             ["config"], "settings: target2: null -> "),
            ("limits", lambda c: c["limits"].update(max_calls=5), ["config"],
             "settings: limits.max_calls: 0 -> 5"),
            ("selection", setting("search", "cost_margin", 0.2), ["config"],
             "settings: search.cost_margin: 0.1 -> 0.2"),
            ("reevaluate", setting("search", "reevaluate_incumbent", True), ["config"],
             "settings: search.reevaluate_incumbent: false -> true"),
            ("sampling", setting("benchmark", "batch_size", 1), ["config"],
             "settings: benchmark.batch_size: 0 -> 1"),
            ("judge settings", setting("judge", "effort", "low"), ["config"],
             "settings: judge.effort: max -> low"),
        )  # fmt: skip
        for name, change, parts, line in cases:
            with self.subTest(change=name):
                altered = copy.deepcopy(config)
                change(altered)
                check = run.resume_check(altered)
                self.assertEqual((check["can_resume"], check["parts"]), (False, parts))
                self.assertTrue(any(d.startswith(line) for d in check["differences"]), check)
                with self.assertRaisesRegex(ValueError, "^Resume requires unchanged settings: "):
                    self.search(altered, resume=True)
        problems = self.root / "problems.csv"
        original = problems.read_text()
        problems.write_text(original.replace("Problem B", "Problem B, edited"))
        check = run.resume_check(config)
        self.assertEqual(check["parts"], ["benchmark"])
        self.assertEqual(check["differences"], ["problem set: the file's contents changed"])
        problems.write_text(original)
        seed = self.root / "seed" / "prompts" / "author.md"
        seed.write_text("Changed seed prompt")
        check = run.resume_check(config)
        self.assertEqual(
            (check["parts"], check["differences"]),
            (["seed"], ["seed harness: prompts/author.md was changed"]),
        )
        with self.assertRaisesRegex(ValueError, "^Resume requires unchanged seed harness: "):
            self.search(config, resume=True)
        seed.write_text(SEED_FILES["prompts/author.md"])
        with patch.object(run, "bundle_hashes", side_effect=judge_changed):
            check = run.resume_check(config)
        self.assertEqual(
            (check["parts"], check["differences"]),
            (["judge"], ["judge: prompts/critic.md was changed"]),
        )
        with patch.object(run, "digest", side_effect=runner_changed):
            check = run.resume_check(config)
            self.assertEqual(
                (check["parts"], check["differences"]),
                (["source"], ["runner code: runtime.py was changed"]),
            )
            with self.assertRaisesRegex(ValueError, "add --accept-runner-changes"):
                self.search(config, resume=True)
            several = copy.deepcopy(config)
            several["limits"]["max_calls"] = 9
            check = run.resume_check(several)
            self.assertEqual(check["parts"], ["config", "source"])
            with self.assertRaisesRegex(ValueError, "accepts only runner code changes"):
                self.search(several, resume=True, accept_runner_changes=True)
        # Nothing ran: still paused after round 1, the identity unchanged.
        self.assertEqual(self.harnesses(), ["harness1"])
        self.assertEqual(self.paused()["after_round"], 1)
        self.assertTrue(run.resume_check(config)["can_resume"])

    def test_accept_runner_changes(self):
        config = self.config()
        config["search"]["iterations"] = 2
        self.assertIsNone(self.search(config, stop_after=1))
        saved = runtime.read_json(self.root / "run" / "run.json")["identity"]["source_sha256"]
        digest = run.digest

        def runner_changed(path):
            return "new" if Path(path).name in ("run.py", "storage.py") else digest(path)

        with patch.object(run, "digest", side_effect=runner_changed):
            best = self.search(config, resume=True, accept_runner_changes=True)
            self.assertTrue(best.is_file())
            self.assertIn("Earlier rounds were produced by the old code", self.errors)
            self.assertIn("runner code: run.py was changed", self.errors)
            state = runtime.read_json(self.root / "run" / "run.json")
            (accepted,) = state["accepted_source_changes"]
            self.assertEqual(set(accepted), {"at", "old", "new"})
            self.assertEqual(accepted["old"], saved)
            self.assertEqual(accepted["new"], {**saved, "run.py": "new", "storage.py": "new"})
            self.assertEqual(state["identity"]["source_sha256"], accepted["new"])
            # Accepted once: the next resume matches without the flag.
            self.assertTrue(run.resume_check(config)["can_resume"])
            self.search(config, resume=True)
        self.assertEqual(
            run.resume_check(config)["differences"],
            ["runner code: run.py was changed", "runner code: storage.py was changed"],
        )

    def test_a_run_started_before_tokens_and_memory_continues_with_the_flag(self):
        # The live run's run.json: no search.memory_margin, three runner files, older hashes.
        config = self.config()
        config["search"]["iterations"] = 2
        self.assertIsNone(self.search(config, stop_after=1))
        path = self.root / "run" / "run.json"
        state = runtime.read_json(path)
        del state["identity"]["config"]["search"]["memory_margin"]
        state["identity"]["source_sha256"] = {
            "run.py": "7dc5ed79",
            "runtime.py": "d0c3edb3",
            "storage.py": "a7f1472a",
        }
        runtime.write_json(path, state)
        check = run.resume_check(config)
        self.assertEqual(check["parts"], ["source"])
        self.assertEqual(
            check["differences"],
            [
                "runner code: appserver.py was added",
                "runner code: goal.py was added",
                "runner code: limits.py was added",
                "runner code: resources.py was added",
                "runner code: run.py was changed",
                "runner code: runtime.py was changed",
                "runner code: storage.py was changed",
            ],
        )
        with self.assertRaisesRegex(ValueError, "add --accept-runner-changes"):
            self.search(config, resume=True)
        # A memory_margin other than the default is a settings change: refused, flag or not.
        changed = copy.deepcopy(config)
        changed["search"]["memory_margin"] = 0.2
        check = run.resume_check(changed)
        self.assertEqual(check["parts"], ["config", "source"])
        self.assertIn("settings: search.memory_margin: 0.1 -> 0.2", check["differences"])
        with self.assertRaisesRegex(ValueError, "accepts only runner code changes"):
            self.search(changed, resume=True, accept_runner_changes=True)
        self.assertTrue(self.search(config, resume=True, accept_runner_changes=True).is_file())
        state = runtime.read_json(path)
        self.assertEqual(state["identity"]["config"]["search"]["memory_margin"], 0.1)
        self.assertEqual(sorted(state["identity"]["source_sha256"]), sorted(run.SOURCES))
        self.assertTrue(run.resume_check(config)["can_resume"])

    def test_resume_check_without_a_run_and_with_an_older_identity(self):
        config = self.config()
        self.assertEqual(
            run.resume_check(config),
            {"run_exists": False, "can_resume": None, "differences": [], "parts": []},
        )
        with self.assertRaisesRegex(ValueError, "Nothing to resume"):
            self.search(config, resume=True)
        config["search"]["iterations"] = 2
        self.assertIsNone(self.search(config, stop_after=1))
        # An identity written by the earlier runner (it held the soft parts too) still matches.
        path = self.root / "run" / "run.json"
        state = runtime.read_json(path)
        old = state["identity"]
        old["config"]["proposer"] = config["proposer"]
        old["config"]["search"].update(iterations=2, evaluation_workers=1)
        old["answers_sha256"] = {}
        old["source_sha256"].update({"research.py": "x", "prompts/proposer.md": "y"})
        runtime.write_json(path, state)
        self.assertTrue(run.resume_check(config)["can_resume"])
        self.assertTrue(self.search(config, resume=True).is_file())
        self.assertNotIn("answers_sha256", runtime.read_json(path)["identity"])
        path.write_text("not json")
        check = run.resume_check(config)
        self.assertEqual((check["run_exists"], check["can_resume"]), (True, False))
        self.assertIn("run.json is unreadable", check["differences"][0])

    # --- Command line -----------------------------------------------------------------------

    def workflow(self, iterations=2):
        self.file("jobs/p1", "Problem one, a file without an extension")
        self.file("jobs/p2.md", "Problem two")
        settings = yaml.safe_load(test_baseline.WORKFLOW)
        settings["benchmark"]["path"] = "jobs"
        settings["search"]["iterations"] = iterations
        settings["proposer"]["command"] = [sys.executable, "-B", str(FAKE)]
        settings["target"] = {"command": [sys.executable, "-B", str(FAKE)], "model": "fake"}
        settings["judge"] = {
            "command": [sys.executable, "-B", str(FAKE_JUDGE), "--fake-judge=pass"],
            "timeout_seconds": 10,
        }
        return self.file("workflow.yaml", yaml.safe_dump(settings))

    def main(self, *arguments):
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            code = run.main(list(arguments))
        return code, output.getvalue(), errors.getvalue()

    def test_cli_pause_continue_and_errors(self):
        path = self.workflow()
        code, output, errors = self.main("search", "--config", str(path), "--stop-after", "1")
        self.assertEqual(code, 0, errors)
        self.assertIn(
            f"Paused after round 1 of 2. Continue with: run.py search --resume --config {path}\n",
            output,
        )
        self.assertNotIn("Exported harness", output)
        self.assertEqual(self.paused()["next_round"], 2)
        code, _, errors = self.main("search", "--config", str(path), "--accept-runner-changes")
        self.assertEqual(code, 1)
        self.assertIn("--accept-runner-changes needs --resume", errors)
        code, _, errors = self.main("search", "--config", str(path), "--stop-after", "1")
        self.assertEqual(code, 1)
        self.assertIn("Run directory is not empty", errors)
        for value in ("0", "-2", "x", "1.5"):
            with (
                self.subTest(value=value),
                contextlib.redirect_stderr(io.StringIO()) as usage,
                self.assertRaises(SystemExit) as exit_code,
            ):
                run.main(["search", "--config", str(path), "--stop-after", value])
            self.assertEqual(exit_code.exception.code, 2)
            self.assertIn("--stop-after: must be a positive whole number", usage.getvalue())
        # A hard setting of a base model (its effort is soft: SOFT_MODEL_KEYS).
        altered = path.read_text().replace("model: fake\n", "model: fake\n  web_search: disabled\n")
        path.write_text(altered)
        code, _, errors = self.main("search", "--resume", "--config", str(path))
        self.assertEqual(code, 1)
        self.assertIn(
            "Resume requires unchanged settings: settings: target.web_search: live -> disabled",
            errors,
        )
        path.write_text(altered.replace("  web_search: disabled\n", ""))
        code, output, errors = self.main("search", "--resume", "--config", str(path))
        self.assertEqual(code, 0, errors)
        self.assertIn("Exported harness:", output)
        self.assertFalse((self.root / "run" / "paused.json").exists())
        self.assertEqual(self.rounds(), [1, 2])

    # --- Review fixes: the recorded pause, the run lock, tolerant checks ---------------------

    def test_a_requested_pause_survives_a_failed_round(self):
        config = self.config()
        config["search"]["iterations"] = 3
        with (
            self.assertRaisesRegex(ValueError, "judge down"),
            patch.object(run, "judge_proof", side_effect=ValueError("judge down")),
            contextlib.redirect_stderr(io.StringIO()),
            contextlib.redirect_stdout(io.StringIO()),
            patch.object(run, "run_harness", side_effect=fake_solver),
        ):
            run.search(config, stop_after=1)
        state = runtime.read_json(self.root / "run" / "run.json")
        self.assertEqual(state["stop_after"], 1)
        self.assertFalse((self.root / "run" / "paused.json").exists())
        # A bare --resume (the UI's Resume) finishes round 1 and still pauses before round 2.
        with patch.object(run, "propose", side_effect=nothing):
            self.assertIsNone(self.search(config, resume=True))
        self.assertEqual(self.paused()["after_round"], 1)
        self.assertEqual(self.rounds(), [1])
        # The pause has happened: the next bare --resume runs on to the end.
        self.assertIsNone(runtime.read_json(self.root / "run" / "run.json")["stop_after"])
        self.assertTrue(self.search(config, resume=True).is_file())
        self.assertEqual(self.rounds(), [1, 2, 3])

    def test_a_recorded_pause_is_replaced_by_a_new_stop_after(self):
        config = self.config()
        config["search"]["iterations"] = 3
        path = self.root / "run" / "run.json"
        self.assertIsNone(self.search(config, stop_after=1))
        state = runtime.read_json(path)
        state["stop_after"] = 2  # As if round 2 had failed after a --resume --stop-after 2.
        runtime.write_json(path, state)
        # --stop-after N >= iterations cancels the recorded pause.
        self.assertTrue(self.search(config, resume=True, stop_after=3).is_file())
        self.assertIsNone(runtime.read_json(path)["stop_after"])
        self.assertEqual(self.rounds(), [1, 2, 3])
        # A finished run has nothing left to pause before: a stale request is cleared.
        state = runtime.read_json(path)
        state["stop_after"] = 1
        runtime.write_json(path, state)
        self.assertTrue(self.search(config, resume=True).is_file())
        self.assertIsNone(runtime.read_json(path)["stop_after"])

    def test_a_second_search_in_the_same_run_dir_is_refused(self):
        config = self.config()
        config["search"]["iterations"] = 2
        run_dir = self.root / "run"
        with (
            run.run_lock(run_dir),
            self.assertRaisesRegex(ValueError, "^Another search is running in "),
        ):
            self.search(config, stop_after=1)
        # A folder holding only the lock file counts as empty.
        self.assertEqual([p.name for p in run_dir.iterdir()], [".lock"])
        self.assertIsNone(self.search(config, stop_after=1))
        with (
            run.run_lock(run_dir),
            self.assertRaisesRegex(ValueError, "^Another search is running in "),
            patch.object(run, "propose", side_effect=nothing),
        ):
            self.search(config, resume=True)
        self.assertEqual(self.paused()["after_round"], 1)  # The refused search changed nothing.
        self.assertTrue(self.search(config, resume=True).is_file())
        self.assertEqual((run_dir / ".lock").read_text().strip(), str(run.os.getpid()))

    def test_resume_check_reports_unreadable_parts_instead_of_raising(self):
        config = self.seeded()
        config["search"]["iterations"] = 2
        self.assertIsNone(self.search(config, stop_after=1))
        problems = self.root / "problems.csv"
        original = problems.read_text()
        problems.unlink()
        check = run.resume_check(config)
        self.assertEqual((check["can_resume"], check["parts"]), (False, ["benchmark"]))
        self.assertTrue(check["differences"][0].startswith("problem set: cannot be read: "))
        problems.write_text(original)
        seed = self.root / "seed"
        seed.rename(self.root / "seed-moved")
        check = run.resume_check(config)
        self.assertEqual(check["parts"], ["seed"])
        self.assertTrue(check["differences"][0].startswith("seed harness: cannot be read: "))
        with self.assertRaisesRegex(ValueError, "seed_harness must be a folder"):
            self.search(config, resume=True)  # search() itself reports the error as it is.
        (self.root / "seed-moved").rename(seed)
        self.assertTrue(run.resume_check(config)["can_resume"])

    def test_resume_check_on_a_folder_mid_rename(self):
        self.file("jobs/p1", "Problem one")
        self.file("jobs/p2.md", "Problem two")
        config = self.config()
        config["benchmark"]["path"] = str(self.root / "jobs")
        config["search"]["iterations"] = 2
        self.assertIsNone(self.search(config, stop_after=1))
        self.file("jobs/p1.md", "Problem one, renamed half-way")
        check = run.resume_check(config)
        self.assertEqual(check["parts"], ["benchmark"])
        self.assertIn("Two problem files have the id 'p1'", check["differences"][0])
        (self.root / "jobs" / "p1").unlink()
        self.assertEqual(
            run.resume_check(config)["differences"],
            ["problem set: p1 was removed", "problem set: p1.md was added"],
        )

    def test_judge_identity_holds_only_what_the_judge_reads(self):
        for name in ("critic.py", "__init__.py", "schema.json", "prompts/critic.md", "prompts/x"):
            self.assertTrue(run.judge_file(name), name)
        for name in (
            "README.md",
            ".DS_Store",
            "prompts/.DS_Store",
            "prompts/critic.md~",
            "prompts/#critic.md#",
            "prompts/.critic.md.swp",
            "critic.py.orig",
            "__pycache__/critic.cpython-312.pyc",
            "notes.txt",
            "docs/notes.md",
        ):
            self.assertFalse(run.judge_file(name), name)
        self.assertEqual(
            set(run.run_identity(self.config())["judge_sha256"]),
            {
                "__init__.py",
                "critic.py",
                "schema.json",
                "prompts/critic.md",
                "prompts/critic_input.md",
            },
        )
        # A run started when the judge's README and junk were hashed still matches.
        config = self.config()
        config["search"]["iterations"] = 2
        self.assertIsNone(self.search(config, stop_after=1))
        path = self.root / "run" / "run.json"
        state = runtime.read_json(path)
        state["identity"]["judge_sha256"].update({"README.md": "x", ".DS_Store": "y"})
        runtime.write_json(path, state)
        self.assertTrue(run.resume_check(config)["can_resume"])

    def test_informational_parts_and_hidden_memory_files_do_not_block(self):
        config = self.config()
        config["search"]["iterations"] = 2
        self.file("memory/.DS_Store", "finder 1")
        self.assertIsNone(self.search(config, stop_after=1))
        state = runtime.read_json(self.root / "run" / "run.json")
        self.assertNotIn(".DS_Store", state["initial_memory"])
        self.file("memory/.DS_Store", "finder 2")
        self.file("outside.tex", "An answer kept elsewhere")
        (self.root / "answers").mkdir(exist_ok=True)
        (self.root / "answers" / "a.tex").symlink_to(self.root / "outside.tex")
        # A refused resume prepares nothing (the research library included).
        altered = copy.deepcopy(config)
        altered["target"]["model"] = "other"
        with (
            patch.object(run.research, "prepare_library", side_effect=nothing),
            self.assertRaisesRegex(ValueError, "^Resume requires unchanged settings"),
        ):
            self.search(altered, resume=True)
        self.assertTrue(self.search(config, resume=True).is_file())
        soft = runtime.read_json(self.root / "run" / "run.json")["soft"]
        self.assertIn("Links are not supported", soft["answers_sha256"]["error"])

    def test_pause_message_quotes_the_config_path(self):
        settings = yaml.safe_load(self.workflow().read_text())
        settings["benchmark"]["path"] = str(self.root / "jobs")
        settings["search"]["run_dir"] = str(self.root / "run")
        settings["storage"] = {key: str(self.root / key[:-4]) for key in settings["storage"]}
        spaced = self.file("my workflows/real run.yaml", yaml.safe_dump(settings))
        code, output, errors = self.main("search", "--config", str(spaced), "--stop-after", "1")
        self.assertEqual(code, 0, errors)
        self.assertIn(f"--resume --config '{spaced}'\n", output)


if __name__ == "__main__":
    unittest.main()
