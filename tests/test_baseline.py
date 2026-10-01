"""Offline tests: fake model processes and local judge checks; no model/web requests."""

import contextlib
import copy
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import research
import run
import runtime
import storage

FAKE = Path(__file__).with_name("fake_codex.py").resolve()


def model(mode="ok"):
    return {
        "backend": "codex",
        "command": [sys.executable, "-B", str(FAKE), f"--fake-mode={mode}"],
        "model": "fake",
        "effort": "xhigh",
        "timeout_seconds": 10,
        "windows_sandbox": "unelevated",
        "tools": True,
        "web_search": "live",
    }


class BaselineTests(unittest.TestCase):
    def setUp(self):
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

    def file(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def config(self):
        config = run.load_config(runtime.ROOT / "workflows" / "workflow.yaml")
        config["benchmark"]["path"] = str(
            self.file("problems.csv", "id,problem_statement\na,Problem A\nb,Problem B\n")
        )
        config["search"]["run_dir"] = str(self.root / "run")
        config["storage"] = {
            "memory_dir": str(self.root / "memory"),
            "answers_dir": str(self.root / "answers"),
        }
        config["judge"]["config"] = str(self.file("judge.yaml", "fake: true\n"))
        config["proposer"] = {**model(), "papers_dir": "", "web_search": "disabled"}
        config["target"] = model()
        return config

    def harness(self, source, *, target=None, limit=0, timeout=10, name="episode"):
        candidate = self.file("harness.py", source)
        return runtime.run_harness(
            candidate,
            "Problem",
            target or model(),
            {"max_calls": limit, "problem_timeout_seconds": timeout},
            self.root / name,
        )

    def call(self, target, name="call"):
        workspace = self.root / "scratch"
        workspace.mkdir(exist_ok=True)
        return runtime.codex_call(target, "Fake task", self.root / name, workspace)

    def test_defaults_have_no_deadlines_or_call_cap(self):
        config = run.load_config(runtime.ROOT / "workflows" / "workflow.yaml")
        self.assertEqual(
            [config[r]["timeout_seconds"] for r in ("proposer", "target", "judge")], [0, 0, 0]
        )
        self.assertEqual(config["limits"], {"max_calls": 0, "problem_timeout_seconds": 0})
        self.assertIn("none", config["judge"]["args"])

    def test_workflow_directory_preserves_resolved_paths(self):
        for filename, run_name in (
            ("workflow.yaml", "tcs"),
            ("workflow.smoke.yaml", "tcs-memory-smoke"),
        ):
            with self.subTest(config=filename):
                config = run.load_config(runtime.ROOT / "workflows" / filename)
                self.assertEqual(
                    Path(config["search"]["run_dir"]), runtime.ROOT / "runs" / run_name
                )
                self.assertEqual(Path(config["storage"]["memory_dir"]), runtime.ROOT / "memory")
                self.assertEqual(Path(config["storage"]["answers_dir"]), runtime.ROOT / "answers")
                self.assertEqual(config["benchmark"]["path"], "")
                self.assertEqual(
                    Path(config["judge"]["config"]),
                    runtime.ROOT / "judge" / "configs" / "judge.example.yaml",
                )
                self.assertEqual(config["judge"]["python"], sys.executable)
        self.assertEqual(Path(config["proposer"]["papers_dir"]), runtime.ROOT / "papers")

    def test_collaborator_paths_resolve_relative_to_local_workflow(self):
        text = (runtime.ROOT / "workflows" / "workflow.yaml").read_text()
        text = (
            text.replace("path: ''", "path: ../data/problems.csv")
            .replace("python: ''", "python: ../env/python")
            .replace("config: ../judge/configs/judge.example.yaml", "config: ../judge/config.yaml")
        )
        config = run.load_config(self.file("workflows/workflow.local.yaml", text))
        self.assertEqual(Path(config["benchmark"]["path"]), self.root / "data" / "problems.csv")
        self.assertEqual(Path(config["judge"]["python"]), self.root / "env" / "python")
        self.assertEqual(Path(config["judge"]["config"]), self.root / "judge" / "config.yaml")

    def test_missing_template_paths_stop_preflight_before_launch(self):
        for section, key in (("benchmark", "path"), ("judge", "config")):
            with self.subTest(setting=f"{section}.{key}"):
                config = self.config()
                config[section][key] = ""
                with (
                    patch.object(run.subprocess, "run") as launch,
                    self.assertRaisesRegex(ValueError, f"Set {section}.{key}"),
                ):
                    run.preflight(config)
                launch.assert_not_called()

    def test_cli_defaults_to_workflows_directory(self):
        with (
            patch.object(run, "load_config", wraps=run.load_config) as load,
            patch.object(run, "preflight"),
            patch.object(run, "load_problems", return_value=[{"id": "fake"}]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertEqual(run.main(["check"]), 0)
        load.assert_called_once_with(runtime.ROOT / "workflows" / "workflow.yaml")

    def test_omitted_timeouts_are_unlimited(self):
        text = (runtime.ROOT / "workflows" / "workflow.yaml").read_text()
        text = "\n".join(
            line
            for line in text.splitlines()
            if not line.lstrip().startswith(
                ("timeout_seconds", "problem_timeout_seconds", "max_calls")
            )
        )
        config = run.load_config(self.file("config.yaml", text))
        self.assertEqual(config["target"]["timeout_seconds"], 0)
        self.assertEqual(config["proposer"]["timeout_seconds"], 0)
        self.assertEqual(config["limits"]["max_calls"], 0)

    def test_smoke_settings_and_independent_timeouts(self):
        config = run.load_config(runtime.ROOT / "workflows" / "workflow.smoke.yaml")
        self.assertEqual(config["proposer"]["timeout_seconds"], 1800)
        self.assertEqual(config["target"]["timeout_seconds"], 0)
        self.assertEqual(config["limits"], {"max_calls": 0, "problem_timeout_seconds": 0})
        self.assertEqual(config["judge"]["timeout_seconds"], 4200)
        self.assertEqual(config["search"]["iterations"], 2)
        self.assertTrue(config["target"]["tools"])

    def test_reject_negative_nan_boolean_and_noninteger_limits(self):
        for value in (-1, float("nan"), float("inf"), True, "0"):
            with self.subTest(value=value), self.assertRaises(ValueError):
                run.number(value, "timeout")
        with self.assertRaises(ValueError):
            run.number(1.5, "calls", integer=True)

    def test_unknown_configuration_key_rejected(self):
        text = (
            (runtime.ROOT / "workflows" / "workflow.yaml")
            .read_text()
            .replace("max_calls: 0", "max_call: 0")
        )
        with self.assertRaises(ValueError):
            run.load_config(self.file("bad.yaml", text))

    def test_fresh_sampling_is_repeatable_and_unique_within_each_batch(self):
        config = self.config()["benchmark"]
        config["path"] = str(
            self.file(
                "many.csv",
                "id,problem_statement\n" + "".join(f"{i},Problem {i}\n" for i in range(20)),
            )
        )
        config["batch_size"] = 4
        problems = run.load_problems(config)
        first = run.sample_batch(problems, config, 1)
        self.assertEqual(first, run.sample_batch(problems, config, 1))
        self.assertEqual(len({p["id"] for p in first}), 4)
        self.assertNotEqual(first, run.sample_batch(problems, config, 2))
        self.assertNotEqual(first, run.sample_batch(problems, {**config, "seed": 43}, 1))

    def test_batch_size_validation_and_overlap_across_rounds(self):
        config = self.config()["benchmark"]
        config["batch_size"] = 3
        with self.assertRaises(ValueError):
            run.load_problems(config)
        config["batch_size"] = 1
        config["path"] = str(self.file("single.csv", "id,problem_statement\na,P\n"))
        problems = run.load_problems(config)
        self.assertEqual(
            run.sample_batch(problems, config, 1), run.sample_batch(problems, config, 2)
        )
        text = (
            (runtime.ROOT / "workflows" / "workflow.yaml")
            .read_text()
            .replace("batch_size: 1", "batch_size: 0")
        )
        with self.assertRaises(ValueError):
            run.load_config(self.file("bad.yaml", text))

    def test_jsonl_and_duplicate_ids(self):
        config = self.config()["benchmark"]
        config["path"] = str(self.file("p.jsonl", '{"id":7,"problem_statement":"P"}\n'))
        self.assertEqual(run.load_problems(config)[0]["id"], "7")
        config["path"] = str(self.file("bad.csv", "id,problem_statement\na,P\na,Q\n"))
        with self.assertRaises(ValueError):
            run.load_problems(config)

    def test_candidate_interface(self):
        run.validate_candidate(self.file("good.py", "def solve(p, llm): return 'proof'"))
        for source in (
            "x = 1",
            "async def solve(p, llm): pass",
            "def solve(p, llm, extra): pass",
            "def solve(p, llm, **kw): pass",
        ):
            with self.subTest(source=source), self.assertRaises(ValueError):
                run.validate_candidate(self.file("bad.py", source))

    def test_codex_tools_web_and_shell_network_settings(self):
        self.assertEqual(self.call(model("tools")), "fake proof 1")
        request = runtime.read_json(self.root / "call" / "request.json")
        overrides = request["requested_overrides"]
        self.assertTrue(overrides["features.shell_tool"])
        self.assertFalse(overrides["sandbox_workspace_write.network_access"])
        self.assertEqual(overrides["web_search"], "live")
        launch = runtime.read_json(self.root / "call" / "launch.json")
        self.assertIn("workspace-write", launch["command"])
        self.assertIn("--ignore-user-config", launch["command"])
        if sys.platform == "win32":
            self.assertEqual(overrides["windows.sandbox"], "unelevated")

    def test_reasoning_config_defaults_and_validation(self):
        text = (runtime.ROOT / "workflows" / "workflow.yaml").read_text()
        text = text.replace("backend: claude", "backend: codex").replace(
            "  shell: false", "  # shell: false"
        )
        text = text.replace("command: [claude]", "command: [codex]").replace(
            "model: claude-opus-5-5", "model: fake"
        )
        omitted = "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("reasoning_summary")
        )
        config = run.load_config(self.file("default.yaml", omitted))
        for role in ("proposer", "target"):
            self.assertEqual(config[role]["reasoning_summary"], "auto")
        for setting in ("auto", "concise", "detailed", "none"):
            configured = text.replace(
                "reasoning_summary: 'auto'", f"reasoning_summary: '{setting}'"
            )
            config = run.load_config(self.file("config.yaml", configured))
            for role in ("proposer", "target"):
                self.assertEqual(config[role]["reasoning_summary"], setting)
        with self.assertRaisesRegex(ValueError, "reasoning_summary"):
            invalid = text.replace("reasoning_summary: 'auto'", "reasoning_summary: true")
            run.load_config(self.file("bad.yaml", invalid))
        smoke = run.load_config(runtime.ROOT / "workflows" / "workflow.smoke.yaml")
        for role in ("proposer", "target"):
            self.assertEqual(smoke[role]["reasoning_summary"], "auto")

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
        self.assertEqual(records[0]["event"], "item.completed")
        self.assertEqual(records[0]["line"], 3)
        self.assertIn(records[0]["text"], (directory / "reasoning.md").read_text())
        raw = (directory / "stdout.jsonl").read_text()
        self.assertIn("Starting a fake summary.", raw)
        self.assertIn("Checking the fake argument.", raw)

    def test_reasoning_absent_or_disabled_is_not_a_failure(self):
        for name, target in (
            ("absent", model()),
            ("disabled", {**model(), "reasoning_summary": "none"}),
        ):
            if name == "disabled":
                target["command"].append("--fake-reasoning")
            with self.subTest(name=name):
                self.call(target, name)
                directory = self.root / name
                self.assertEqual(runtime.read_json(directory / "reasoning.json")["summaries"], [])
                self.assertIn("No reasoning summaries", (directory / "reasoning.md").read_text())
        overrides = runtime.read_json(self.root / "disabled" / "request.json")[
            "requested_overrides"
        ]
        self.assertEqual(overrides["model_reasoning_summary"], "none")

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
            if mode == "slow":
                self.assertEqual(records[0]["event"], "item.updated")
                self.assertIn("partial item", (directory / "reasoning.md").read_text())

    def test_reasoning_survives_keyboard_interrupt(self):
        def interrupted(command, directory, **kwargs):
            event = {
                "type": "item.updated",
                "item": {"id": "r1", "type": "reasoning", "text": "Partial summary"},
            }
            self.file("call/stdout.jsonl", json.dumps(event) + "\n")
            raise KeyboardInterrupt()

        with (
            patch.object(runtime, "execute", side_effect=interrupted),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.call(model())
        records = runtime.read_json(self.root / "call" / "reasoning.json")["summaries"]
        self.assertEqual(records[0]["text"], "Partial summary")

    def test_reasoning_parser_retains_order_and_marks_truncated_stream(self):
        events = [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": "Not reasoning"},
            },
            {
                "type": "item.started",
                "item": {"id": "r1", "type": "reasoning", "text": "Draft"},
            },
            {
                "type": "item.completed",
                "item": {"id": "r2", "type": "reasoning", "text": "Second"},
            },
            {
                "type": "item.completed",
                "item": {"id": "r1", "type": "reasoning", "text": "First"},
            },
            {
                "type": "item.completed",
                "item": {"type": "reasoning", "text": "Without ID"},
            },
        ]
        raw = "\n".join(json.dumps(e) for e in events) + '\n{"type":'
        log = self.file("call/stdout.jsonl", raw)
        runtime.record_reasoning(log.parent)
        report = runtime.read_json(log.parent / "reasoning.json")
        self.assertEqual(
            [r["text"] for r in report["summaries"]], ["First", "Second", "Without ID"]
        )
        self.assertEqual(len(report["warnings"]), 1)
        self.assertIn("stdout.jsonl:6", report["warnings"][0])
        self.assertEqual(log.read_text(), raw)
        self.assertNotIn("Not reasoning", (log.parent / "reasoning.md").read_text())

    def test_reasoning_report_io_error_does_not_hide_call_result(self):
        write = runtime.write_json

        def fail_report(path, value):
            if path.name == "reasoning.json":
                raise OSError("Fake report write failure")
            write(path, value)

        with (
            patch.object(runtime, "write_json", side_effect=fail_report),
            contextlib.redirect_stderr(io.StringIO()) as warnings,
        ):
            self.assertEqual(self.call(model()), "fake proof 1")
            with self.assertRaisesRegex(runtime.InfrastructureError, "Process exited 7"):
                self.call(model("exit"), "failed")
        self.assertIn("reasoning report incomplete", warnings.getvalue())

    def test_outer_timeout_recovers_partial_reasoning_from_worker(self):
        target = model("slow")
        target["command"].append("--fake-reasoning")
        target["timeout_seconds"] = 0
        result = self.harness("def solve(p, llm): return llm(p)", target=target, timeout=2)
        self.assertEqual(result["status"], "timeout")
        directory = self.root / "episode" / "call-001"
        records = runtime.read_json(directory / "reasoning.json")["summaries"]
        self.assertEqual(records[0]["text"], "Checking the fake argument.")
        self.assertIn("partial item", (directory / "reasoning.md").read_text())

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
            patch.object(run, "judge_proof", return_value={"score": 1, "category": "PASS"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertTrue(run.search(config).is_file())
        self.assertEqual(inspected, [True])

    def test_no_tools_mode_and_unexpected_mcp(self):
        with self.assertRaises(runtime.InfrastructureError):
            self.call({**model("tools"), "tools": False, "web_search": "disabled"})
        with self.assertRaises(runtime.InfrastructureError):
            self.call(model("mcp"), "mcp")
        self.assertEqual(
            self.call({**model(), "tools": False, "web_search": "disabled"}, "plain"),
            "fake proof 3",
        )

    def test_provider_failure_and_policy_failure_are_logged(self):
        for mode in ("exit", "failed", "policy", "malformed"):
            with self.subTest(mode=mode), self.assertRaises(runtime.InfrastructureError):
                self.call(model(mode), mode)
            self.assertTrue((self.root / mode / "error.json").exists())

    def test_completed_proposer_tool_denial_is_warning_and_search_continues(self):
        config = self.config()
        config["proposer"]["command"].append("--fake-policy-warning")
        warnings = io.StringIO()
        with (
            patch.object(
                run, "judge_proof", return_value={"score": 1, "category": "PASS"}
            ) as judge,
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(warnings),
        ):
            best = run.search(config)
        self.assertTrue(best.is_file())
        self.assertEqual(judge.call_count, 3)
        self.assertIn("proposer completed with denied tool actions", warnings.getvalue())
        for iteration in ("001", "002"):
            attempt = self.candidate(iteration) / "proposal-001"
            report = runtime.read_json(attempt / "warnings.json")
            self.assertIn("blocked by policy", report["policy_denials"][0])
            self.assertIn("blocked by policy", (attempt / "stderr.txt").read_text())
            self.assertFalse((attempt / "error.json").exists())
            self.assertTrue(
                (self.candidate(iteration) / "proposal-001" / "warnings.json").is_file()
            )

    def test_proposer_tool_denial_does_not_hide_missing_harness(self):
        config = self.config()
        config["proposer"]["command"] = model("missing")["command"] + ["--fake-policy-warning"]
        with (
            contextlib.redirect_stdout(io.StringIO()),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(runtime.InfrastructureError, "Proposal failed"),
        ):
            run.search(config)
        candidate = self.candidate(1)
        error = runtime.read_json(candidate / "proposal-001" / "error.json")
        self.assertIn("Proposer did not create harness.py", error["error"])
        self.assertFalse((candidate / "src" / "harness.py").exists())
        self.assertFalse((candidate / "result.json").exists())

    def test_proposer_tool_denial_does_not_hide_invocation_failures(self):
        workspace = self.root / "scratch"
        workspace.mkdir()
        for mode in (
            "exit",
            "failed",
            "malformed",
            "mcp",
            "no_response",
            "empty_response",
            "no_completion",
        ):
            proposer = model(mode)
            proposer["command"].append("--fake-policy-warning")
            with self.subTest(mode=mode), self.assertRaises(runtime.InfrastructureError):
                runtime.codex_call(
                    proposer, "Fake task", self.root / mode, workspace, proposer=True
                )
            self.assertTrue((self.root / mode / "error.json").exists())

    def test_target_tool_denial_still_stops_evaluation(self):
        target = model()
        target["command"].append("--fake-policy-warning")
        with self.assertRaisesRegex(runtime.InfrastructureError, "sandbox/approval policy"):
            self.call(target)
        self.assertFalse((self.root / "call" / "warnings.json").exists())

    def test_per_call_timeout_is_infrastructure_error(self):
        with self.assertRaises(runtime.InfrastructureError):
            self.call({**model("slow"), "timeout_seconds": 0.2})
        self.assertEqual(
            runtime.read_json(self.root / "call" / "error.json")["type"], "TimeoutExpired"
        )

    def test_unlimited_timeout_maps_to_none(self):
        with patch.object(runtime.subprocess, "Popen") as popen:
            process = popen.return_value
            process.returncode = 0
            runtime.execute(["fake"], self.root / "exec", cwd=self.root, timeout=0)
            process.communicate.assert_called_once_with("", timeout=None)

    def test_shared_scratch_within_problem_but_not_between_problems(self):
        source = (
            "def solve(p, llm):\n    assert llm(p) == 'fake proof 1'\n    return llm('revise')\n"
        )
        first = self.harness(source, limit=2)
        second = self.harness(source, limit=2, name="second")
        self.assertEqual(first["status"], "ok")
        self.assertEqual(first["calls"], 2)
        self.assertEqual(second["status"], "ok")
        self.assertEqual((self.root / "episode" / "proof.md").read_text(), "fake proof 2")

    def test_call_cap_and_unlimited_calls(self):
        source = (
            "def solve(p, llm):\n    for _ in range(3):\n        proof = llm(p)\n    return proof\n"
        )
        limited = self.harness(source, limit=2)
        unlimited = self.harness(source, name="unlimited")
        self.assertEqual(limited["status"], "candidate_error")
        self.assertEqual(limited["calls"], 2)
        self.assertEqual(unlimited["status"], "ok")
        self.assertEqual(unlimited["calls"], 3)

    def test_shipped_configs_allow_harness_to_make_more_than_two_calls(self):
        source = self.file(
            "harness.py",
            "def solve(p, llm):\n    for _ in range(3):\n        proof = llm(p)\n    return proof\n",
        )
        for name in ("workflow.yaml", "workflow.smoke.yaml"):
            with self.subTest(config=name):
                config = run.load_config(runtime.ROOT / "workflows" / name)
                result = runtime.run_harness(
                    source,
                    "Problem",
                    model(),
                    config["limits"],
                    self.root / name.removesuffix(".yaml"),
                )
                self.assertEqual(result["status"], "ok")
                self.assertEqual(result["calls"], 3)

    def test_bad_harness_and_whole_problem_timeout(self):
        bad = self.harness("def solve(p, llm): return None")
        self.assertEqual(bad["status"], "candidate_error")
        timed = self.harness(
            "def solve(p, llm):\n    while True: pass\n", timeout=0.3, name="timed"
        )
        self.assertEqual(timed["status"], "timeout")
        self.assertTrue((self.root / "timed" / "error.json").exists())

    def test_catching_provider_error_does_not_forge_success(self):
        result = self.harness(
            "def solve(p, llm):\n    try: llm(p)\n    except Exception: pass\n    return 'pretend proof'\n",
            target=model("exit"),
        )
        self.assertEqual(result["status"], "infrastructure_error")
        self.assertFalse((self.root / "episode" / "proof.md").exists())
        self.assertEqual(runtime.read_json(self.root / "episode" / "result.json"), result)

    def test_paired_search_tie_keeps_incumbent_and_completed_resume_reuses_work(self):
        config = self.config()
        config["proposer"]["command"] = model("cheaper_second")["command"]
        with (
            patch.object(
                run, "judge_proof", return_value={"score": 1, "category": "PASS"}
            ) as judge,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config)
            self.assertEqual(judge.call_count, 3)
            self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 1)
            run.search(config, resume=True)
            self.assertEqual(judge.call_count, 3)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertIsNone(rounds[0]["incumbent"])
        self.assertIsNone(rounds[0]["mean_difference"])
        self.assertEqual(rounds[1]["mean_difference"], 0)
        self.assertLess(
            rounds[1]["challenger_scores"]["mean_calls"],
            rounds[1]["incumbent_scores"]["mean_calls"],
        )
        challenger = runtime.read_json(self.evaluation(2, 2, "challenger") / "result.json")
        incumbent = runtime.read_json(self.evaluation(1, 2, "incumbent") / "result.json")
        self.assertEqual(challenger["id"], incumbent["id"])
        self.assertEqual(
            (self.evaluation(1, 2, "incumbent") / "solver-001" / "proof.md").read_text(),
            "fake proof 2",
        )
        self.assertTrue((self.candidate(2) / "result.json").exists())

    def test_resume_rejects_changed_inputs_and_candidate(self):
        config = self.config()
        with (
            patch.object(run, "judge_proof", return_value={"score": 1, "category": "PASS"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            run.search(config)
            altered = copy.deepcopy(config)
            altered["target"]["timeout_seconds"] += 1
            with self.assertRaises(ValueError):
                run.search(altered, resume=True)
            (self.candidate(1) / "src" / "harness.py").write_text("changed")
            with self.assertRaises(ValueError):
                run.search(config, resume=True)

    def test_resume_rejects_changed_bundled_judge(self):
        config = self.config()
        with (
            patch.object(run, "judge_proof", return_value={"score": 1, "category": "PASS"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            run.search(config)
        hashes = runtime.read_json(self.root / "run" / "run.json")["identity"]["judge_sha256"]
        self.assertIn("judge/controller.py", hashes["source"])
        self.assertIn("node_judge_v1.txt", hashes["prompts"])
        for path in (
            runtime.ROOT / "judge" / "run.py",
            runtime.ROOT / "judge" / "src" / "harness_eval" / "judge" / "controller.py",
            runtime.ROOT / "judge" / "prompts" / "node_judge_v1.txt",
        ):

            def changed_digest(file, changed_path=path):
                return "changed" if file == changed_path else research.digest(file)

            def changed_bundle(directory, changed_path=path):
                hashes = runtime.bundle_hashes(directory)
                if changed_path.is_relative_to(directory):
                    hashes[changed_path.relative_to(directory).as_posix()] = "changed"
                return hashes

            with (
                self.subTest(file=path),
                patch.object(run, "digest", side_effect=changed_digest),
                patch.object(run, "bundle_hashes", side_effect=changed_bundle),
                self.assertRaisesRegex(ValueError, "Resume requires unchanged"),
            ):
                run.search(config, resume=True)

    def test_missing_new_proposal_does_not_reuse_old_harness(self):
        config = self.config()
        config["proposer"]["command"] = model("missing_second")["command"]
        with (
            patch.object(run, "judge_proof", return_value={"score": 1, "category": "PASS"}),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(runtime.InfrastructureError),
        ):
            run.search(config)
        candidate = self.candidate(2)
        self.assertFalse((candidate / "src" / "harness.py").exists())
        self.assertFalse((candidate / "result.json").exists())
        self.assertTrue((candidate / "proposal-001" / "previous-src" / "harness.py").exists())

    def test_invalid_candidates_are_feedback_not_infrastructure_errors(self):
        config = self.config()
        config["proposer"]["command"] = model("invalid")["command"]
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(ValueError):
            run.search(config)
        results = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual([r["status"] for r in results], ["invalid", "invalid"])
        self.assertEqual([r["winner"] for r in results], [None, None])

    def test_promotion_uses_current_batch_not_the_incumbents_historical_score(self):
        config = self.config()
        scores = [{"score": score, "category": "FAKE"} for score in (1, 0.5, 0)]
        with (
            patch.object(run, "judge_proof", side_effect=scores),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual(rounds[0]["challenger_scores"]["mean_score"], 1)
        self.assertEqual(rounds[1]["mean_difference"], 0.5)
        self.assertEqual(rounds[1]["winner"], 2)
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)
        self.assertEqual(
            best.read_bytes(),
            (self.candidate(2) / "src" / "harness.py").read_bytes(),
        )

    def test_losing_challenger_does_not_replace_incumbent(self):
        config = self.config()
        scores = [{"score": score, "category": "FAKE"} for score in (0, 0, 1)]
        with (
            patch.object(run, "judge_proof", side_effect=scores),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual(rounds[1]["mean_difference"], -1)
        self.assertEqual(rounds[1]["winner"], 1)
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 1)
        self.assertTrue((self.candidate(2) / "src" / "harness.py").is_file())

    def test_promoted_incumbent_is_used_in_the_next_round_and_restored_on_resume(self):
        config = self.config()
        config["search"]["iterations"] = 3
        scores = [{"score": score, "category": "FAKE"} for score in (0, 0.5, 0, 0.5, 1)]
        with (
            patch.object(run, "judge_proof", side_effect=scores) as judge,
            patch.object(run, "run_harness", wraps=run.run_harness) as solver,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config)
            self.assertEqual(
                [call.args[0].parent.parent.name for call in solver.call_args_list],
                ["harness1", "harness2", "harness1", "harness3", "harness2"],
            )
            run.search(config, resume=True)
            self.assertEqual(judge.call_count, 5)
            self.assertEqual(solver.call_count, 5)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual([result["winner"] for result in rounds], [1, 2, 2])
        self.assertEqual(rounds[2]["incumbent"], 2)
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)
        context = runtime.read_json(self.root / "run" / "workspace" / "context.json")
        self.assertEqual(context["incumbent"], "harness2")

    def test_batch_is_visible_before_proposal_and_shared_by_both_harnesses(self):
        config = self.config()
        config["benchmark"]["batch_size"] = 2
        observed = []
        sample = run.sample_batch
        call = run.codex_call

        def proposer_call(model_config, prompt, directory, workspace, **kwargs):
            self.assertFalse((workspace / "development.jsonl").exists())
            saved = runtime.read_json(directory.parent / "batch.json")
            visible = runtime.read_json(workspace / "current_batch.json")
            self.assertEqual(visible, saved)
            self.assertEqual(len(visible), config["benchmark"]["batch_size"])
            self.assertEqual({p["problem_statement"] for p in visible}, {"Problem A", "Problem B"})
            self.assertFalse((directory.parent / "source.json").exists())
            self.assertFalse((directory.parent / "result.json").exists())
            self.assertIn("Read current_batch.json", prompt)
            response = call(model_config, prompt, directory, workspace, **kwargs)
            # Changing the workspace copy must not change evaluation or the next proposal's copy.
            runtime.write_json(workspace / "current_batch.json", [])
            return response

        def draw(problems, benchmark, iteration):
            candidate = self.candidate(iteration)
            self.assertFalse((candidate / "src" / "harness.py").exists())
            self.assertFalse((candidate / "source.json").exists())
            self.assertFalse((candidate / "proposal-001").exists())
            observed.append(iteration)
            return sample(problems, benchmark, iteration)

        with (
            patch.object(run, "codex_call", side_effect=proposer_call),
            patch.object(run, "sample_batch", side_effect=draw),
            patch.object(
                run, "judge_proof", return_value={"score": 1, "category": "PASS"}
            ) as judge,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            run.search(config)
        self.assertEqual(observed, [1, 2])
        self.assertEqual(judge.call_count, 6)  # x evaluations first round, 2x thereafter.
        candidate = self.candidate(2)
        batch = runtime.read_json(candidate / "batch.json")
        for index, problem in enumerate(batch, 1):
            for role in ("challenger", "incumbent"):
                result = runtime.read_json(
                    self.evaluation(2 if role == "challenger" else 1, 2, role, index)
                    / "result.json"
                )
                self.assertEqual(result["id"], problem["id"])

    def test_failed_proposal_resume_reuses_batch_and_refreshes_visible_copy(self):
        config = self.config()
        config["search"]["iterations"] = 1
        with (
            patch.object(run, "codex_call", side_effect=runtime.InfrastructureError("offline")),
            patch.object(run, "judge_proof") as judge,
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(runtime.InfrastructureError),
        ):
            run.search(config)
        judge.assert_not_called()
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
            patch.object(run, "codex_call", side_effect=retry) as proposer,
            patch.object(run, "judge_proof", return_value={"score": 1, "category": "PASS"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertTrue(run.search(config, resume=True).is_file())
        self.assertEqual(proposer.call_count, 1)
        self.assertEqual(batch_before, (candidate / "batch.json").read_bytes())
        history = self.candidate(1)
        self.assertEqual(runtime.read_json(history / "batch.json"), saved)

    def test_interrupted_comparison_resumes_same_batch_proof_and_challenger(self):
        config = self.config()
        with (
            patch.object(
                run,
                "judge_proof",
                side_effect=[
                    {"score": 1, "category": "PASS"},
                    {"score": 0.5, "category": "REPAIRED"},
                    runtime.InfrastructureError("incumbent judge unavailable"),
                ],
            ),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(runtime.InfrastructureError),
        ):
            run.search(config)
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
            patch.object(run, "run_harness", side_effect=AssertionError("must reuse proofs")),
            patch.object(
                run, "judge_proof", return_value={"score": 0, "category": "FAIL"}
            ) as judge,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config, resume=True)
            self.assertEqual(judge.call_count, 1)
        self.assertEqual(batch_before, (candidate / "batch.json").read_bytes())
        self.assertEqual(source_before, (candidate / "src" / "harness.py").read_bytes())
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)

    def test_invalid_first_candidate_does_not_initialize_incumbent(self):
        config = self.config()
        config["proposer"]["command"] = model("invalid_first")["command"]
        with (
            patch.object(
                run, "judge_proof", return_value={"score": 0.5, "category": "REPAIRED"}
            ) as judge,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config)
        self.assertEqual(judge.call_count, 1)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertIsNone(rounds[1]["incumbent"])
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 2)

    def test_invalid_challenger_keeps_incumbent_without_extra_evaluations(self):
        config = self.config()
        config["proposer"]["command"] = model("invalid_second")["command"]
        with (
            patch.object(
                run, "judge_proof", return_value={"score": 1, "category": "PASS"}
            ) as judge,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config)
        self.assertEqual(judge.call_count, 1)
        rounds = runtime.read_json(self.root / "run" / "rounds.json")
        self.assertEqual(rounds[1]["status"], "invalid")
        self.assertEqual(rounds[1]["winner"], 1)
        self.assertEqual(runtime.read_json(best.parent / "manifest.json")["iteration"], 1)

    def test_judge_failure_retries_proof_not_solver(self):
        config = self.config()
        source = self.file("harness.py", "def solve(p, llm): return llm(p)")
        directory = self.root / "evaluation"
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
            patch.object(run, "judge_proof", return_value={"score": 0.5, "category": "REPAIRED"}),
            patch.object(run, "run_harness") as solver,
        ):
            result = run.evaluate_problem(source, problem, config, directory)
            solver.assert_not_called()
        self.assertEqual(result["score"], 0.5)

    def test_target_failure_retry_is_new_solver_attempt(self):
        config = self.config()
        source = self.file("harness.py", "def solve(p, llm): return llm(p)")
        directory = self.root / "evaluation"
        problem = {"id": "a", "problem_statement": "P"}
        config["target"] = model("exit")
        with self.assertRaises(runtime.InfrastructureError):
            run.evaluate_problem(source, problem, config, directory)
        self.assertFalse((directory / "solver.json").exists())
        self.assertEqual(
            runtime.read_json(directory / "solver-001" / "result.json")["status"],
            "infrastructure_error",
        )
        config["target"] = model()
        with patch.object(run, "judge_proof", return_value={"score": 1, "category": "PASS"}):
            run.evaluate_problem(source, problem, config, directory)
        self.assertTrue((directory / "solver-002" / "proof.md").exists())

    def test_bundled_judge_launcher_from_unrelated_directory(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", str(runtime.ROOT / "judge" / "run.py"), "judge", "--help"],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--max-repair-rounds", result.stdout)

    def test_bundled_judge_adapter_without_model_calls(self):
        # Empty proofs are rejected locally. A nonexistent Codex executable makes
        # accidental model use fail instead of invoking the user's real CLI.
        for workflow, timeout in (("workflow.yaml", None), ("workflow.smoke.yaml", 600)):
            with self.subTest(workflow=workflow):
                config = run.load_config(runtime.ROOT / "workflows" / workflow)["judge"]
                config["args"] += ["--codex-executable", "not-a-real-codex-executable"]
                problem = self.file("problem.md", "Prove that 1 + 1 = 2.")
                proof = self.file("empty-proof.md", "")
                result = run.judge_proof(config, problem, proof, self.root / workflow)
                self.assertEqual(result["score"], 0)
                artifacts = Path(result["judge_dir"])
                manifest = runtime.read_json(artifacts / "manifest.json")
                settings = manifest["configuration"]
                for role in ("correctness", "scope"):
                    self.assertEqual(settings[role]["model"], "gpt-5.6-sol")
                    self.assertEqual(settings[role]["reasoning_effort"], "xhigh")
                    self.assertEqual(settings[role]["timeout_seconds"], timeout)
                self.assertEqual(settings["max_repair_rounds"], 2)
                self.assertEqual(list(artifacts.glob("rounds/**/request.json")), [])

    def test_judge_adapter_command_and_invalid_score(self):
        config = self.config()["judge"]
        statement, proof = self.file("p.md", "P"), self.file("proof.md", "proof")

        def judge(command, attempt, **kwargs):
            runtime.write_json(
                attempt / "artifacts" / "result.json",
                {"outcome_kind": "SCORED", "score": 0.5, "category": "REPAIRED"},
            )
            self.assertEqual(command[1:3], [str(runtime.ROOT / "judge" / "run.py"), "judge"])
            self.assertEqual(kwargs["timeout"], 0)

        with patch.object(run, "execute", side_effect=judge):
            result = run.judge_proof(config, statement, proof, self.root)
        self.assertEqual(result["score"], 0.5)
        with patch.object(run, "execute"), self.assertRaises(runtime.InfrastructureError):
            run.judge_proof(config, statement, proof, self.root)

    def test_research_off_has_no_report(self):
        config = self.config()
        with (
            patch.object(run, "judge_proof", return_value={"score": 0, "category": "FAIL"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            run.search(config)
        self.assertFalse((self.root / "run" / "research_sources.json").exists())

    def test_research_enabled_journal_web_and_resume(self):
        config = self.config()
        self.file("papers/note.md", "Fake methodology")
        config["proposer"]["papers_dir"] = str(self.root / "papers")
        config["proposer"]["web_search"] = "live"
        config["proposer"]["command"] = model("tools")["command"]
        with (
            patch.object(run, "judge_proof", return_value={"score": 1, "category": "PASS"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            run.search(config)
            run.search(config, resume=True)
        report = runtime.read_json(self.root / "run" / "research_sources.json")
        self.assertEqual(len(report["proposals"]), 2)
        self.assertEqual(report["proposals"][0]["reported_sources"][0]["record"]["access"], "read")
        self.assertEqual(len(report["proposals"][0]["web_events"]), 1)
        self.assertTrue((self.root / "run" / "research_sources.txt").exists())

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

    def test_paper_snapshot_hashes_and_pdf_conversion(self):
        self.file("papers/sample.pdf", "not a real PDF")
        config = {"papers_dir": str(self.root / "papers")}
        directory = self.root / "run"
        with patch.object(research.shutil, "which", return_value="pdftotext"):
            hashes = research.paper_hashes(config, directory)
            with patch.object(
                research.subprocess,
                "run",
                return_value=subprocess.CompletedProcess([], 0, "paper text"),
            ) as converter:
                research.prepare_papers(config, hashes, directory)
                research.prepare_papers(config, hashes, directory)
                self.assertEqual(converter.call_count, 1)
        (directory / "papers" / "text" / "sample.pdf.txt").write_text("tampered")
        with self.assertRaises(ValueError):
            research.prepare_papers(config, hashes, directory)


if __name__ == "__main__":
    unittest.main()
