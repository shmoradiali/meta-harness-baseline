"""Workflow YAML: the shipped defaults, defaults for omitted keys, and validation."""

import contextlib
import copy
import io
import unittest
from pathlib import Path
from unittest.mock import patch

import test_baseline
import yaml

import run
import runtime
from judge import critic

BASE = yaml.safe_load(test_baseline.WORKFLOW)
EFFORTS = ["low", "medium", "high", "xhigh", "max"]


class ConfigTests(unittest.TestCase):
    setUp = test_baseline.BaselineTests.setUp
    file = test_baseline.BaselineTests.file

    def load(self, change=None, name="workflow.yaml"):
        """load_config on the test workflow after change(settings) edits its mapping."""
        settings = copy.deepcopy(BASE)
        if change:
            change(settings)
        return run.load_config(self.file(name, yaml.safe_dump(settings)))

    def rejects(self, change, message=""):
        with self.assertRaisesRegex((ValueError, TypeError), message):
            self.load(change)

    def test_shipped_workflow_defaults(self):
        config = run.load_config(runtime.ROOT / "workflows" / "workflow.yaml")
        for role, model in (
            ("proposer", "claude-opus-5-5"),
            ("target", "gpt-6.1-sol"),
            ("judge", "gpt-6.1-sol"),
        ):
            self.assertEqual((config[role]["model"], config[role]["effort"]), (model, "max"))
            self.assertEqual(config[role]["command"], ["claude" if role == "proposer" else "codex"])
        proposer = config["proposer"]
        self.assertEqual((proposer["backend"], proposer["ultracode"]), ("claude", True))
        self.assertNotIn("windows_sandbox", proposer)
        self.assertNotIn("shell", proposer)
        runtime.check_claude_target(proposer, "proposer")
        self.assertEqual(config["target"]["backend"], "codex")
        self.assertEqual(config["target"]["compact_tokens"], 150000)
        # The published list rates of gpt-6.1-sol and claude-opus-5-5 (only the ratios matter).
        self.assertEqual([config["target"][key] for key in run.PRICES], [2.0, 0.10, 2.50, 10.0])
        target2 = config["target2"]
        self.assertEqual(
            (target2["backend"], target2["model"], target2["effort"], target2["command"]),
            ("claude", "claude-opus-5-5", "high", ["claude"]),
        )
        self.assertFalse(target2["shell"])
        self.assertEqual([target2[key] for key in run.PRICES], [4.0, 0.20, 5.0, 20.0])
        self.assertNotIn("compact_tokens", target2)
        runtime.check_claude_target(target2)
        self.assertEqual(Path(config["benchmark"]["path"]), runtime.ROOT / "jobs")
        self.assertEqual(config["benchmark"]["batch_size"], 0)
        search = config["search"]
        self.assertEqual(Path(search["run_dir"]), runtime.ROOT / "runs" / "tcs")
        self.assertEqual(Path(search["seed_harness"]), runtime.ROOT / "seeds" / "goal")
        self.assertEqual(
            (search["reevaluate_incumbent"], search["cost_scope"], search["sandbox"]),
            (False, "solved", True),
        )
        self.assertEqual((search["cost_margin"], search["time_margin"]), (0.1, 0.1))
        self.assertEqual(Path(config["storage"]["memory_dir"]), runtime.ROOT / "memory")
        self.assertEqual(Path(config["storage"]["answers_dir"]), runtime.ROOT / "answers")
        self.assertEqual(Path(proposer["papers_dir"]), runtime.ROOT / "papers")
        self.assertEqual((proposer["web_search"], proposer["network"]), ("live", True))
        self.assertEqual(
            config["limits"],
            {
                "max_calls": 0,
                "problem_timeout_seconds": 0,
                "problem_token_limit": 0,
                "max_parallel_calls": 2,
            },
        )
        self.assertEqual(
            (config["judge"]["timeout_seconds"], config["judge"]["web_search"]), (3600, "live")
        )
        self.assertEqual([config[r]["timeout_seconds"] for r in ("proposer", "target")], [0, 0])
        run.check_seed(search["seed_harness"])

    def test_shipped_smoke_workflow(self):
        config = run.load_config(runtime.ROOT / "workflows" / "workflow.smoke.yaml")
        for role, model in (
            ("proposer", "claude-opus-5-5"),
            ("target", "gpt-6.1-sol"),
            ("judge", "gpt-6.1-sol"),
        ):
            self.assertEqual((config[role]["model"], config[role]["effort"]), (model, "low"))
        self.assertEqual(
            (config["proposer"]["backend"], config["proposer"]["ultracode"]), ("claude", False)
        )
        self.assertIsNone(config["target2"])
        self.assertEqual(config["benchmark"]["batch_size"], 1)
        self.assertEqual(config["search"]["iterations"], 2)
        self.assertEqual(config["proposer"]["timeout_seconds"], 1800)
        self.assertEqual(config["judge"]["timeout_seconds"], 600)
        self.assertEqual(config["limits"]["problem_timeout_seconds"], 1800)
        self.assertEqual(config["limits"]["max_calls"], 6)
        text = (runtime.ROOT / "workflows" / "workflow.smoke.yaml").read_text()
        self.assertIn("low", text.split("workflow:")[0])  # Its header says it is a cheap test.

    def test_omitted_keys_take_the_documented_defaults(self):
        config = self.load(
            lambda s: s.update(
                benchmark={"path": "problems.csv"},
                search={"iterations": 1, "run_dir": "run"},
                proposer={},
                target={},
                judge={},
            )
        )
        for role in ("proposer", "target", "judge"):
            self.assertEqual(
                (config[role]["model"], config[role]["effort"]), ("gpt-6.1-sol", "max")
            )
            self.assertEqual(config[role]["web_search"], "live")
            self.assertEqual(config[role]["reasoning_summary"], "auto")
        self.assertEqual(config["target"]["backend"], "codex")
        self.assertEqual(run.DEFAULT_MODELS, {"codex": "gpt-6.1-sol", "claude": "claude-opus-5-5"})
        self.assertEqual(
            (critic.DEFAULTS["model"], critic.DEFAULTS["effort"]), ("gpt-6.1-sol", "max")
        )
        self.assertEqual(config["target"]["compact_tokens"], 150000)
        self.assertTrue(config["target"]["tools"])
        self.assertIsNone(config["target2"])
        self.assertEqual(config["judge"]["timeout_seconds"], 3600)
        self.assertEqual(
            set(config["judge"]),
            {"command", "model", "effort", "reasoning_summary", "timeout_seconds", "web_search"},
        )
        self.assertEqual(
            (config["proposer"]["papers_dir"], config["proposer"]["network"]), ("", True)
        )
        self.assertEqual(
            {k: config["search"][k] for k in run.SECTIONS["search"] - {"run_dir"}},
            {
                "iterations": 1,
                "evaluation_workers": 1,
                "seed_harness": "",
                "reevaluate_incumbent": False,
                "cost_scope": "solved",
                "cost_margin": 0.1,
                "time_margin": 0.1,
                "memory_margin": 0.1,
                "sandbox": True,
            },
        )
        self.assertEqual(
            config["benchmark"],
            {
                "path": str(self.root / "problems.csv"),
                "id_column": "id",
                "problem_column": "problem_statement",
                "batch_size": 0,
                "seed": 42,
            },
        )
        self.assertEqual(
            config["limits"],
            {
                "max_calls": 0,
                "problem_timeout_seconds": 0,
                "problem_token_limit": 0,
                "max_parallel_calls": 2,
            },
        )

    def test_target2_is_optional_and_needs_its_own_model(self):
        self.assertIsNone(self.load()["target2"])
        off = self.load(lambda s: s.update(target2={"model": "", "backend": "claude"}))
        self.assertIsNone(off["target2"])
        self.assertIsNone(self.load(lambda s: s.update(target2=None))["target2"])
        claude = self.load(lambda s: s.update(target2={"backend": "claude"}))["target2"]
        self.assertEqual(
            (claude["model"], claude["effort"], claude["shell"], claude["tools"]),
            ("claude-opus-5-5", "max", False, True),
        )
        self.assertEqual(claude["price_cached_input"], 0.20)  # claude-opus-5-5's list rate
        codex = self.load(lambda s: s.update(target2={"backend": "codex", "model": "gpt-6-luna"}))
        self.assertEqual(codex["target2"]["compact_tokens"], 150000)
        self.assertEqual([m["model"] for m in run.students(codex)], ["gpt-6.1-sol", "gpt-6-luna"])
        self.rejects(
            lambda s: s.update(target2={"backend": "codex"}), "must differ.*picks a base model"
        )
        self.rejects(lambda s: s.update(target2={"backend": "openai"}), "backend")
        self.rejects(lambda s: s.update(target2={"model": "x", "colour": 1}), "Unknown setting")

    def test_prices_compact_tokens_shell_and_windows_sandbox(self):
        for value in (-1, float("nan"), True, "10"):
            with self.subTest(price=value):
                self.rejects(lambda s, v=value: s["target"].update(price_output=v), "price_output")
        self.assertEqual(
            self.load(lambda s: s["target"].update(price_input=0))["target"]["price_input"], 0
        )
        for value in (-1, 1.5, "0", False):
            with self.subTest(compact_tokens=value):
                self.rejects(
                    lambda s, v=value: s["target"].update(compact_tokens=v), "compact_tokens"
                )
        self.assertEqual(
            self.load(lambda s: s["target"].update(compact_tokens=0))["target"]["compact_tokens"], 0
        )
        claude = {"backend": "claude", "model": "claude-opus-5-5"}
        self.rejects(lambda s: s.update(target={**claude, "compact_tokens": 1}), "Codex backend")
        self.rejects(
            lambda s: s.update(target={**claude, "windows_sandbox": "unelevated"}), "Codex"
        )
        self.rejects(lambda s: s.update(target={**claude, "shell": "true"}), "shell")
        self.rejects(
            lambda s: s.update(target={**claude, "reasoning_summary": "detailed"}), "summary"
        )
        self.rejects(lambda s: s["target"].update(shell=False), "Claude backend")
        self.rejects(lambda s: s["target"].update(windows_sandbox="admin"), "windows_sandbox")
        self.rejects(lambda s: s["target"].update(tools="yes"), "tools")
        self.rejects(lambda s: s["judge"].update(windows_sandbox="unelevated"), "Unknown setting")
        self.rejects(lambda s: s["proposer"].update(compact_tokens=1), "Unknown setting")

    def test_proposer_backend_and_ultracode(self):
        # Omitted keys: the code default stays Codex (the shipped workflows choose Claude).
        codex = self.load()["proposer"]
        self.assertEqual((codex["backend"], codex["model"]), ("codex", "gpt-6.1-sol"))
        self.assertEqual(codex["windows_sandbox"], "unelevated")
        self.assertNotIn("ultracode", codex)
        claude = self.load(lambda s: s["proposer"].update(backend="claude"))["proposer"]
        self.assertEqual(
            (claude["model"], claude["effort"], claude["command"], claude["ultracode"]),
            ("claude-opus-5-5", "max", ["claude"], False),
        )
        for key in ("windows_sandbox", "shell", "compact_tokens", "price_input"):
            self.assertNotIn(key, claude)
        on = self.load(lambda s: s["proposer"].update(backend="claude", ultracode=True))
        self.assertTrue(on["proposer"]["ultracode"])
        self.rejects(lambda s: s["proposer"].update(backend="openai"), "proposer.backend")
        self.rejects(
            lambda s: s["proposer"].update(ultracode=True), "needs proposer.backend: claude"
        )
        self.rejects(lambda s: s["proposer"].update(backend="claude", ultracode="yes"), "ultracode")
        self.rejects(
            lambda s: s["proposer"].update(backend="claude", windows_sandbox="unelevated"),
            "Codex backend",
        )
        self.rejects(lambda s: s["proposer"].update(backend="claude", shell=True), "Unknown")
        self.rejects(
            lambda s: s["proposer"].update(backend="claude", reasoning_summary="detailed"),
            "summary",
        )
        for effort in EFFORTS:
            config = self.load(lambda s, e=effort: s["proposer"].update(backend="claude", effort=e))
            self.assertEqual(config["proposer"]["effort"], effort)
        self.rejects(
            lambda s: s["proposer"].update(backend="claude", effort="ultra"), "proposer.effort"
        )

    def test_base_model_ultracode(self):
        on = self.load(lambda s: s.update(target2={"backend": "claude", "ultracode": True}))
        self.assertIs(on["target2"]["ultracode"], True)
        self.assertIs(run.student_settings(on["target2"])["ultracode"], True)
        self.assertNotIn("ultracode", run.student_settings(on["target"]))  # Codex
        off = self.load(lambda s: s.update(target2={"backend": "claude"}))["target2"]
        self.assertIs(off["ultracode"], False)
        self.rejects(
            lambda s: s.update(target2={"backend": "claude", "ultracode": "yes"}),
            "target2.ultracode must be true or false",
        )
        self.rejects(
            lambda s: s.update(target2={"backend": "codex", "model": "m", "ultracode": True}),
            "^target2.ultracode needs target2.backend: claude$",
        )
        self.rejects(
            lambda s: s["target"].update(ultracode=True),
            "target.ultracode needs target.backend: claude",
        )

    def test_efforts(self):
        for effort in EFFORTS:
            config = self.load(
                lambda s, e=effort: [
                    s[role].update(effort=e) for role in ("proposer", "target", "judge")
                ]
            )
            self.assertEqual(config["judge"]["effort"], effort)
            claude = self.load(
                lambda s, e=effort: s.update(target2={"backend": "claude", "effort": e})
            )
            self.assertEqual(claude["target2"]["effort"], effort)
        for role in ("proposer", "target", "judge"):
            for effort in ("ultra", "minimal", ""):
                with self.subTest(role=role, effort=effort):
                    self.rejects(
                        lambda s, r=role, e=effort: s[r].update(effort=e), f"{role}.effort"
                    )
        self.rejects(lambda s: s.update(target2={"backend": "claude", "effort": "ultra"}), "effort")

    def test_search_benchmark_limits_and_judge_validation(self):
        bad = (
            ("benchmark", "batch_size", -1),
            ("benchmark", "batch_size", 1.5),
            ("benchmark", "seed", -2),
            ("search", "cost_scope", "some"),
            ("search", "cost_margin", 1),
            ("search", "cost_margin", -0.1),
            ("search", "memory_margin", 1),
            ("search", "memory_margin", -0.1),
            ("search", "memory_margin", "0.1"),
            ("search", "time_margin", float("nan")),
            ("search", "time_margin", True),
            ("search", "reevaluate_incumbent", "yes"),
            ("search", "sandbox", 1),
            ("search", "iterations", 0),
            ("search", "seed_harness", 5),
            ("proposer", "network", "true"),
            ("proposer", "papers_dir", None),
            ("limits", "max_parallel_calls", 0),
            ("limits", "max_calls", 2.5),
            ("limits", "problem_timeout_seconds", -1),
            ("judge", "web_search", "on"),
            ("judge", "timeout_seconds", -1),
            ("judge", "backend", "codex"),
            ("judge", "reasoning_summary", "verbose"),
        )
        for section, key, value in bad:
            with self.subTest(setting=f"{section}.{key}", value=value):
                self.rejects(
                    lambda s, a=section, k=key, v=value: s.setdefault(a, {}).update({k: v}), key
                )
        good = self.load(
            lambda s: (
                s["search"].update(cost_scope="all", cost_margin=0, time_margin=0.99),
                s["benchmark"].update(batch_size=2),
                s["judge"].update(timeout_seconds=0, web_search="disabled"),
            )
        )
        self.assertEqual(good["search"]["cost_scope"], "all")
        self.assertEqual((good["search"]["cost_margin"], good["search"]["time_margin"]), (0, 0.99))
        self.assertEqual(good["judge"]["timeout_seconds"], 0)

    def test_sections_and_required_paths(self):
        self.rejects(lambda s: s.pop("judge"), "Expected configuration sections")
        self.rejects(lambda s: s.update(extra={}), "Expected configuration sections")
        self.assertEqual(
            self.load(lambda s: s.update(limits=None))["limits"]["max_parallel_calls"], 2
        )
        self.rejects(lambda s: s.update(target=[]), "target")
        self.rejects(lambda s: s["search"].update(run_dir=""), "Set search.run_dir")
        self.rejects(lambda s: s["storage"].pop("answers_dir"), "Set storage.answers_dir")
        self.rejects(
            lambda s: s["search"].update(max_call=1), "Unknown setting in \\[search\\]: max_call"
        )
        unset = self.load(lambda s: s["benchmark"].update(path=""))
        self.assertEqual(unset["benchmark"]["path"], "")

    def test_paths_resolve_against_the_yaml_folder(self):
        def change(settings):
            settings["benchmark"]["path"] = "../data/jobs"
            settings["search"].update(run_dir="../runs/x", seed_harness="../seeds/mine")
            settings["storage"] = {"memory_dir": "../memory", "answers_dir": "/abs/answers"}
            settings["proposer"]["papers_dir"] = "../papers"
            settings["target"]["command"] = ["../bin/codex", "--flag"]
            settings["judge"]["command"] = ["codex"]

        settings = copy.deepcopy(BASE)
        change(settings)
        config = run.load_config(self.file("workflows/local.yaml", yaml.safe_dump(settings)))
        self.assertEqual(Path(config["benchmark"]["path"]), self.root / "data" / "jobs")
        self.assertEqual(Path(config["search"]["run_dir"]), self.root / "runs" / "x")
        self.assertEqual(Path(config["search"]["seed_harness"]), self.root / "seeds" / "mine")
        self.assertEqual(Path(config["storage"]["memory_dir"]), self.root / "memory")
        self.assertEqual(config["storage"]["answers_dir"], str(Path("/abs/answers").resolve()))
        self.assertEqual(Path(config["proposer"]["papers_dir"]), self.root / "papers")
        self.assertEqual(config["target"]["command"], [str(self.root / "bin" / "codex"), "--flag"])
        self.assertEqual(config["judge"]["command"], ["codex"])

    def test_reject_negative_nan_boolean_and_noninteger_numbers(self):
        for value in (-1, float("nan"), float("inf"), True, "0", None):
            with self.subTest(value=value), self.assertRaises(ValueError):
                run.number(value, "timeout")
        with self.assertRaises(ValueError):
            run.number(1.5, "calls", integer=True)
        with self.assertRaisesRegex(ValueError, "< 1"):
            run.number(1, "margin", below=1)

    def test_reasoning_summaries(self):
        for setting in ("auto", "concise", "detailed", "none"):
            config = self.load(
                lambda s, v=setting: [
                    s[r].update(reasoning_summary=v) for r in ("proposer", "target")
                ]
            )
            self.assertEqual(config["target"]["reasoning_summary"], setting)
        self.rejects(lambda s: s["proposer"].update(reasoning_summary=True), "reasoning_summary")

    def test_cli_defaults_to_workflows_directory(self):
        with (
            patch.object(run, "load_config", wraps=run.load_config) as load,
            patch.object(run, "preflight"),
            patch.object(run, "load_problems", return_value=[{"id": "fake"}]),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            self.assertEqual(run.main(["check"]), 0)
        load.assert_called_once_with(runtime.ROOT / "workflows" / "workflow.yaml")
        self.assertIn("Configuration OK: 1 problems", output.getvalue())
        self.assertIn("whole set each round", output.getvalue())


if __name__ == "__main__":
    unittest.main()
