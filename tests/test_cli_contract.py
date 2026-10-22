"""Run-level fixed parameters and workflow dispatch; no inference."""

from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import engine
import steps
import workflow


class ContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mh-cli-contract-")
        self.addCleanup(temporary.cleanup)
        self.records = Path(temporary.name)
        self.model = {"backend": "codex", "model": "gpt-6.1-sol", "effort": "max",
                      "sub_agents": False, "agent_threads": 1, "fast": False}

    def freeze(self, **changes):
        steps.freeze_model_policy(self.records, [{**self.model, **changes}])

    def test_freeze_is_idempotent_and_excludes_credentials(self):
        self.freeze(env={"OPENAI_API_KEY": "never-record-this"})
        self.freeze()
        contents = (self.records / "fixed-base-model.json").read_text()
        self.assertNotIn("never-record", contents)
        self.assertEqual(json.loads(contents), {
            "model": "gpt-6.1-sol", "reasoning_effort": "max", "fast": False,
        })

    def test_fixed_settings_are_frozen_with_the_model(self):
        # models.<name>.fixed_settings (the matharena workflow: no web search, no shell) cannot
        # change within a run, as the model and its effort cannot.
        fixed = {"web_search": "disabled", "features.shell_tool": False}
        self.freeze(web_search="disabled", fixed_settings=fixed)
        frozen = json.loads((self.records / "fixed-base-model.json").read_text())
        self.assertEqual(frozen["fixed_settings"], {"features.shell_tool": False, "web_search": "disabled"})
        self.freeze(web_search="disabled", fixed_settings=dict(reversed(list(fixed.items()))))
        for change in ({}, {"web_search": "live"}, {**fixed, "features.shell_tool": True}):
            with self.subTest(change=change), self.assertRaises(steps.Blocked):
                self.freeze(web_search="disabled", fixed_settings=change)

    def test_each_fixed_setting_rejects_change_in_existing_run(self):
        self.freeze()
        for change in ({"model": "other"}, {"effort": "low"}, {"fast": True}):
            with self.subTest(change=change), self.assertRaises(steps.Blocked):
                self.freeze(**change)
        self.freeze()  # A rejection must not overwrite the frozen policy.

    def test_agent_settings_are_defaults_not_frozen(self):
        self.freeze()
        before = (self.records / "fixed-base-model.json").read_text()
        self.freeze(sub_agents=True, agent_threads=4)
        self.freeze(sub_agents=False, agent_threads=2)
        self.assertEqual((self.records / "fixed-base-model.json").read_text(), before)

    def test_an_earlier_runs_file_with_agent_settings_does_not_block(self):
        earlier = {"model": "gpt-6.1-sol", "reasoning_effort": "max", "sub_agents": False,
                   "agent_threads": 1, "fast": False}
        path = self.records / "fixed-base-model.json"
        path.write_text(json.dumps(earlier, indent=2) + "\n")
        self.freeze()
        self.freeze(sub_agents=True, agent_threads=3)
        self.assertEqual(json.loads(path.read_text()), earlier)  # kept as it was
        for change in ({"model": "other"}, {"effort": "low"}, {"fast": True}):
            with self.subTest(change=change), self.assertRaises(steps.Blocked):
                self.freeze(**change)

    def test_proposer_can_change_unfrozen_orchestration_defaults(self):
        self.freeze(web_search="disabled", compact_tokens=10000)
        self.freeze(web_search="live", compact_tokens=20000, shell=False)

    def test_parallel_evaluations_freeze_one_policy(self):
        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(lambda _: self.freeze(), range(24)))
        self.assertEqual(json.loads((self.records / "fixed-base-model.json").read_text())[
            "model"], "gpt-6.1-sol")

    def test_corrupt_policy_is_not_silently_replaced(self):
        (self.records / "fixed-base-model.json").write_text("unfinished")
        with self.assertRaises(steps.Blocked):
            self.freeze()
        self.assertEqual((self.records / "fixed-base-model.json").read_text(), "unfinished")

    def test_exactly_one_codex_model_required(self):
        for models in ([], [self.model, self.model], [{**self.model, "backend": "claude"}]):
            with self.subTest(models=models), self.assertRaises(steps.Blocked):
                steps.freeze_model_policy(self.records, models)

    def warnings(self, models, selected, api="codex-cli-v1"):
        found = []
        workflow.check_run_harness(SimpleNamespace(models=models, texts={}),
                                  lambda message, path: found.append(message), "steps.solver",
                                  {"api": api, "models": selected})
        return found

    def test_workflow_rejects_backend_selection_but_not_agent_defaults(self):
        self.assertEqual(self.warnings({"base": self.model}, ["base"]), [])
        self.assertTrue(self.warnings({"base": self.model}, []))
        self.assertTrue(self.warnings({"base": {**self.model, "backend": "claude"}}, ["base"]))
        # sub_agents/agent_threads are only the harness's defaults: any combination is valid.
        for agents in ({"agent_threads": 2}, {"agent_threads": 2, "sub_agents": True}):
            with self.subTest(agents=agents):
                self.assertEqual(self.warnings({"base": {**self.model, **agents}}, ["base"]), [])


CODEX_CHECK = """\
version: 2
folders: {run: runs/main}
models:
  base_model:
    backend: codex
    command: COMMAND
    model: gpt-test
    effort: max
    web_search: disabled
    env: {CODEX_HOME: AUTH}
limits: {problem_timeout_seconds: 60}
flows:
  main:
    records: folders.run
    start: evaluate
    nodes:
      evaluate: {title: Evaluate, steps: [solver], next: end}
steps:
  solver:
    kind: run_harness
    api: codex-cli-v1
    harness: '"harness"'
    problem: '"Prove it."'
    models: [base_model]
    limits: limits
runner: {sandbox: SANDBOX}
"""


class CodexCheckTests(unittest.TestCase):
    """run.py check resolves the Codex of each codex-cli-v1 base model as a harness run does (no
    model call, nothing started): what would stop every run as it starts is a warning, never a
    refusal (2026-10-16: a web UI started from a plain shell had a zsh wrapper first on PATH)."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mh-codex-check-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.native = self.root / "release" / "bin" / "codex"
        self.native.parent.mkdir(parents=True)
        self.native.write_bytes(b"\xcf\xfa\xed\xfe" + b"stand-in, never run")
        self.native.chmod(0o755)
        shell = self.root / "local-bin" / "codex"  # the shape of ~/.local/bin/codex then
        shell.parent.mkdir()
        shell.write_text("#!/bin/zsh\nset -eu\nexport CODEX_HOME=/nowhere\n"
                         f'exec {self.native} --no-daemon "$@"\n')
        shell.chmod(0o755)
        path = patch.dict(os.environ, {"PATH": f"{shell.parent}{os.pathsep}/usr/bin:/bin"})
        path.start()
        self.addCleanup(path.stop)

    def check(self, command, sandbox=True, fixed=None, extra=""):
        config = self.root / "workflows" / "workflow.yaml"
        config.parent.mkdir(exist_ok=True)
        text = CODEX_CHECK if fixed is None else CODEX_CHECK.replace(
            "    web_search: disabled\n", f"    web_search: disabled\n    fixed_settings: {fixed}\n{extra}")
        config.write_text(text.replace("COMMAND", json.dumps(command))
                          .replace("AUTH", str(self.root / "auth"))
                          .replace("SANDBOX", json.dumps(sandbox)), encoding="utf-8")
        loaded, notes = workflow.load(config)
        result = engine.check(loaded, list(notes) + list(workflow.check(loaded)))
        self.assertTrue(result["ok"])
        return [warning for warning in result["warnings"]
                if "codex-cli-v1 harness run" in warning["text"]]

    def test_a_codex_the_runs_cannot_resolve_is_a_warning(self):
        (found,) = self.check(["codex"])  # the file before 2026-10-16: PATH's codex, the wrapper
        self.assertEqual((found["where"], found["flows"]), ("models.base_model.command", ["main"]))
        self.assertIsNotNone(found["line"])
        self.assertIn("cannot resolve its Codex (ValueError: Unsupported Codex shell wrapper; "
                      "configure the native executable explicitly): every run of steps.solver "
                      "fails as it starts", found["text"])

    def test_a_pinned_native_codex_is_no_warning_whatever_path_names(self):
        self.assertEqual(self.check([str(self.native)]), [])

    def test_fixed_settings_the_policy_cannot_take_are_a_warning(self):
        # models.<name>.fixed_settings (the matharena workflow: no web search, no shell): as
        # cli_episode builds the policy when a run starts.
        self.assertEqual(self.check([str(self.native)],
                                    fixed='{web_search: disabled, features.shell_tool: false}'), [])
        for fixed, why in (('{web_search: everywhere}', "web_search must be disabled, cached, or live"),
                           ('{features.apps: true}', "features.apps is fixed at False"),
                           ('{model: other}', "model is fixed at 'gpt-test'")):
            with self.subTest(fixed=fixed):
                (found,) = self.check([str(self.native)], fixed=fixed)
                self.assertEqual(found["where"], "models.base_model.fixed_settings")
                self.assertIn(why, found["text"])
                self.assertIn("every run of steps.solver fails as it starts", found["text"])

    def test_a_model_the_policy_cannot_take_is_a_warning_on_the_model_not_a_crash(self):
        (found,) = self.check([str(self.native)], fixed="{agents.max_threads: 2}",
                              extra="    agent_threads: null\n")
        self.assertEqual(found["where"], "models.base_model")
        self.assertIn("agent_threads must be a positive integer", found["text"])

    def test_the_harness_sandbox_launcher_is_resolved_too(self):
        with patch.object(engine.cli_environment, "sandbox_command",
                          side_effect=ValueError("no launcher")):
            (found,) = self.check([str(self.native)])
            self.assertIn("cannot resolve the harness's `codex sandbox` launcher (ValueError: no "
                          "launcher)", found["text"])
            self.assertEqual(self.check([str(self.native)], sandbox=False), [])  # none is needed


if __name__ == "__main__":
    unittest.main()


class DiscardFormulaTests(unittest.TestCase):
    """The shipped workflow's result formulas and summary (the user's discard rule, 2026-10-16): a
    discarded run is left out of every figure, a failure is never discarded."""

    def test_categories_scores_and_the_summary_leave_discarded_runs_out(self):
        import steps
        import workflow
        root = Path(__file__).resolve().parents[1]
        wf, _ = workflow.load(str(root / "workflows" / "workflow.yaml"))
        evaluation = wf.steps["evaluation"]
        compute = [s for s in evaluation["do"] if s.get("id") == "result"][0]["compute"]
        rest = {"weighted_real": 123.0, "interruptions": 0, "interruption_weighted": 0.0,
                "compaction_weighted": 0.0, "requests": 1}
        bad = {**rest, "ok": False, "complete": True, "reported_usage_reconciled": True,
               "usage_may_be_missing": True, "weighted_all": 1.0}
        good = {**rest, "ok": True, "complete": True, "reported_usage_reconciled": True,
                "usage_may_be_missing": False, "weighted_all": 123.0}
        uncertain = {**good, "usage_may_be_missing": True}
        cases = {
            "transport discarded": ({"status": "discarded", "profile": bad}, None, ("DISCARDED", 0, True)),
            "uncertain pass": ({"status": "ok", "profile": uncertain}, {"category": "PASS", "score": 1},
                               ("DISCARDED", 0, True)),
            "uncertain partial": ({"status": "ok", "profile": uncertain}, {"category": "PARTIAL", "score": 2 / 3},
                                  ("DISCARDED", 0, True)),
            "uncertain reject": ({"status": "ok", "profile": uncertain}, {"category": "REJECT", "score": 0},
                                 ("REJECT", 0, False)),
            "certified pass": ({"status": "ok", "profile": good}, {"category": "PASS", "score": 1}, ("PASS", 1, False)),
            "harness failure": ({"status": "candidate_error", "profile": bad}, None, ("HARNESS_FAILURE", 0, False)),
        }
        items = []
        for name, (solver, verdict, expected) in cases.items():
            solver = {"draft": "", "tokens": {"total": 1, "weighted": 1.0}, "seconds": 1, "calls": 1,
                      "memory_peak_mb": 1, **solver}
            names = {**wf.sections, "solver": solver, "verdict": verdict, "draft_counts": True,
                     "setup": {"proof": False, "cap": 10000000}}
            result = {}
            for key in ("judged", "measurement_valid", "discarded", "category", "score", "cap", "spent",
                        "cost_usd"):
                result[key] = workflow.formula(compute[key], {**names, **result})
            with self.subTest(case=name):
                self.assertEqual((result["category"], result["score"], result["discarded"]), expected)
                # The cost is what the run used (its profile, else its live meter), never the cap.
                self.assertEqual(result["spent"], 123.0 if solver["profile"]["ok"] else 1.0)
            items.append({"problem": {"id": name, "base": name, "tier": "search"}, "setup": names["setup"],
                          "solver": solver, "result": result})
        summary = steps.aggregate(evaluation["summary"], items)
        self.assertEqual((summary["runs"], summary["discarded"]), (6, 3))
        # The reject, the pass and the harness failure, one problem each: (0 + 1 + 0) / 3.
        self.assertEqual(summary["expected_performance"], 0.333)
        self.assertEqual(summary["expected_cost"], round((123.0 + 123.0 + 1.0) / 3, 3))
