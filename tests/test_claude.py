"""Claude student adapter, isolation policy, trajectories, and backend routing. Offline only."""

import contextlib
import io
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import test_baseline

import run
import runtime

FAKE = Path(__file__).with_name("fake_claude.py").resolve()


def model(mode="ok"):
    return {
        "backend": "claude",
        "command": [sys.executable, "-B", str(FAKE), f"--fake-mode={mode}"],
        "model": "fake-claude",
        "effort": "high",
        "timeout_seconds": 10,
        "tools": True,
        "shell": False,
        "web_search": "live",
        "reasoning_summary": "auto",
    }


class ClaudeTests(unittest.TestCase):
    setUp = test_baseline.BaselineTests.setUp
    file = test_baseline.BaselineTests.file
    config = test_baseline.BaselineTests.config

    def call(self, config=None, name="call"):
        workspace = self.root / "scratch"
        workspace.mkdir(exist_ok=True)
        return runtime.target_call(
            config or model(), "Prove a fake claim", self.root / name, workspace
        )

    def test_default_student_changes_but_proposer_and_judge_do_not(self):
        for name in ("workflow.yaml", "workflow.smoke.yaml"):
            config = run.load_config(runtime.ROOT / "workflows" / name)
            self.assertEqual(config["target"]["backend"], "claude")
            self.assertEqual(config["target"]["command"], ["claude"])
            self.assertEqual(config["target"]["model"], "claude-opus-5-5")
            self.assertEqual(config["target"]["effort"], "high")
            self.assertFalse(config["target"]["shell"])
            self.assertTrue(config["target"]["tools"])
            self.assertEqual(config["target"]["web_search"], "live")
            runtime.check_claude_target(config["target"])
            self.assertEqual(config["proposer"]["command"], ["codex"])
            self.assertEqual(config["proposer"]["model"], "gpt-5.6-sol")
            self.assertEqual(config["proposer"]["effort"], "xhigh")
            self.assertEqual(config["judge"]["backend"], "codex")
            self.assertIn("gpt-5.6-sol", config["judge"]["args"])

    def test_configuration_defaults_and_validation(self):
        import yaml

        base = yaml.safe_load((runtime.ROOT / "workflows" / "workflow.yaml").read_text())
        base["target"] = {}
        path = self.file("workflow.yaml", yaml.safe_dump(base))
        config = run.load_config(path)["target"]
        self.assertEqual(config["backend"], "claude")
        self.assertEqual(config["command"], ["claude"])
        self.assertEqual(config["model"], "claude-opus-5-5")
        self.assertEqual(config["effort"], "high")
        self.assertFalse(config["shell"])
        for key, value in (
            ("backend", "unknown"),
            ("model", ""),
            ("effort", ""),
            ("effort", "ultra"),
            ("shell", "true"),
            ("windows_sandbox", "unelevated"),
            ("reasoning_summary", "detailed"),
        ):
            with self.subTest(key=key), self.assertRaises((ValueError, TypeError)):
                invalid = {**base, "target": {**base["target"], key: value}}
                run.load_config(self.file("bad.yaml", yaml.safe_dump(invalid)))
        base["target"] = {"backend": "codex", "model": "gpt-5.6-luna", "effort": "xhigh"}
        self.assertEqual(
            run.load_config(self.file("codex.yaml", yaml.safe_dump(base)))["target"]["command"],
            ["codex"],
        )

    def test_explicit_model_required_and_windows_shell_fails_closed(self):
        for key in ("model", "effort"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"target.{key}"):
                runtime.check_claude_target({**model(), key: ""})
        with self.assertRaisesRegex(ValueError, "requires a Claude model"):
            runtime.check_claude_target({**model(), "model": "gpt-5.6-luna"})
        with patch.object(runtime.sys, "platform", "win32"):
            with self.assertRaisesRegex(ValueError, "native Windows"):
                runtime.check_claude_target({**model(), "command": ["claude"], "shell": True})
            runtime.check_claude_target(
                {
                    **model(),
                    "command": ["wsl.exe", "-d", "Ubuntu", "--exec", "claude"],
                    "shell": True,
                }
            )
            runtime.check_claude_target(model())

    def test_omitted_shell_keeps_native_windows_tools(self):
        target = model("tools")
        del target["shell"]
        with patch.object(runtime.sys, "platform", "win32"):
            runtime.check_claude_target(target)
        self.call(target)
        request = runtime.read_json(self.root / "call" / "request.json")
        self.assertEqual(request["tools"], ["Read", "Write", "Edit", "Glob", "Grep", "WebSearch"])
        self.assertFalse(request["requested_overrides"]["sandbox"]["enabled"])

    def test_final_result_and_exposed_reasoning_are_separate(self):
        self.assertEqual(self.call(model("tools")), "fake Claude proof 1")
        directory = self.root / "call"
        report = runtime.read_json(directory / "reasoning.json")
        self.assertEqual(report["backend"], "claude")
        self.assertEqual([r["text"] for r in report["summaries"]], ["Checking the argument."])
        self.assertEqual(report["summaries"][0]["event"], "assistant")
        self.assertEqual((directory / "response.txt").read_text(), "fake Claude proof 1")
        self.assertNotIn("DO_NOT_DECODE", (directory / "reasoning.md").read_text())
        self.assertIn("Intermediate draft", (directory / "stdout.jsonl").read_text())
        self.assertEqual(
            runtime.read_json(directory / "usage.json")[0]["usage"]["output_tokens"], 2
        )
        launch = runtime.read_json(directory / "launch.json")
        settings = json.loads(launch["command"][launch["command"].index("--settings") + 1])
        self.assertEqual(settings["permissions"]["defaultMode"], "dontAsk")
        self.assertFalse(settings["sandbox"]["enabled"])
        self.assertIn("--strict-mcp-config", launch["command"])
        self.assertNotIn("--bare", launch["command"])

    def test_student_prompt_is_verbatim_and_web_search_is_available(self):
        prompt = "  Explore this graph.\nChoose your own approach: α → β.\n"
        for backend, target in (
            ("claude", model("tools")),
            ("codex", test_baseline.model("tools")),
        ):
            with self.subTest(backend=backend):
                target["command"].append("--fake-echo-prompt")
                workspace = self.root / backend / "scratch"
                workspace.mkdir(parents=True)
                directory = self.root / backend / "call"
                self.assertEqual(runtime.target_call(target, prompt, directory, workspace), prompt)
                self.assertEqual((directory / "prompt.txt").read_text(encoding="utf-8"), prompt)
                request = runtime.read_json(directory / "request.json")
                if backend == "claude":
                    self.assertIn("WebSearch", request["tools"])
                else:
                    self.assertEqual(request["requested_overrides"]["web_search"], "live")
        for workflow in ("workflow.yaml", "workflow.smoke.yaml"):
            config = run.load_config(runtime.ROOT / "workflows" / workflow)
            self.assertEqual(config["target"]["web_search"], "live")

    def test_tool_and_shell_policy(self):
        # Build a shell-enabled request with an intercepted invocation; run no actual shell tools.
        workspace = self.root / "scratch"
        workspace.mkdir()

        def execute(command, directory, **kwargs):
            settings = json.loads(command[command.index("--settings") + 1])
            self.assertTrue(settings["sandbox"]["enabled"])
            self.assertTrue(settings["sandbox"]["failIfUnavailable"])
            self.assertFalse(settings["sandbox"]["allowUnsandboxedCommands"])
            self.assertEqual(settings["sandbox"]["network"]["deniedDomains"], ["*"])
            self.assertNotIn("Bash", settings["permissions"]["allow"])
            self.assertIn("Bash", command[command.index("--tools") + 1])
            self.assertNotIn("--max-turns", command)
            self.assertNotIn("--max-budget-usd", command)
            self.file(
                "shell/stdout.jsonl",
                json.dumps(
                    {"type": "result", "subtype": "success", "is_error": False, "result": "proof"}
                )
                + "\n",
            )

        with (
            patch.object(runtime, "execute", side_effect=execute),
            patch.object(runtime, "check_claude_target"),
        ):
            self.assertEqual(
                runtime.claude_call(
                    {**model(), "shell": True}, "P", self.root / "shell", workspace
                ),
                "proof",
            )
        self.call({**model(), "tools": False, "web_search": "disabled"}, "tool-free")
        self.assertEqual(runtime.read_json(self.root / "tool-free" / "request.json")["tools"], [])

    def test_failures_denials_and_malformed_streams_are_unscored(self):
        for mode in (
            "exit",
            "failed",
            "malformed",
            "missing_result",
            "empty",
            "denied",
            "denied_event",
            "mcp",
            "unexpected_tool",
        ):
            with self.subTest(mode=mode), self.assertRaises(runtime.InfrastructureError):
                self.call(model(mode), mode)
            self.assertTrue((self.root / mode / "error.json").is_file())
            self.assertFalse((self.root / mode / "response.txt").exists())
            self.assertTrue(runtime.read_json(self.root / mode / "reasoning.json")["summaries"])

    def test_timeout_keeps_partial_reasoning(self):
        with self.assertRaises(runtime.InfrastructureError):
            self.call({**model("slow"), "timeout_seconds": 1})
        summary = runtime.read_json(self.root / "call" / "reasoning.json")["summaries"][0]
        self.assertEqual(summary["event"], "stream_event")
        self.assertIn("partial item", (self.root / "call" / "reasoning.md").read_text())

    def test_outer_timeout_recovers_claude_reasoning(self):
        source = self.file("harness.py", "def solve(p, llm):\n    return llm(p)\n")
        result = runtime.run_harness(
            source,
            "P",
            {**model("slow"), "timeout_seconds": 0},
            {"max_calls": 0, "problem_timeout_seconds": 2},
            self.root / "episode",
        )
        self.assertEqual(result["status"], "timeout")
        reasoning = runtime.read_json(self.root / "episode" / "call-001" / "reasoning.json")
        self.assertEqual(reasoning["backend"], "claude")
        self.assertEqual(reasoning["summaries"][0]["text"], "Checking the argument.")

    def test_malformed_reasoning_does_not_hide_valid_records(self):
        events = [
            {"type": "assistant", "message": None},
            {"type": "stream_event", "event": {"type": "content_block_delta", "delta": None}},
            {
                "type": "assistant",
                "message": {
                    "id": "m",
                    "content": [
                        {"type": "thinking", "thinking": "visible summary"},
                        {"type": "redacted_thinking", "data": "do not decode"},
                    ],
                },
            },
        ]
        path = self.file("broken/stdout.jsonl", "\n".join(json.dumps(e) for e in events))
        runtime.record_reasoning(path.parent, backend="claude")
        report = runtime.read_json(path.parent / "reasoning.json")
        self.assertEqual(len(report["warnings"]), 2)
        self.assertEqual([r["text"] for r in report["summaries"]], ["visible summary"])

    def test_reasoning_capture_can_be_disabled_without_losing_raw_events(self):
        self.call({**model(), "reasoning_summary": "none"})
        self.assertEqual(runtime.read_json(self.root / "call" / "reasoning.json")["summaries"], [])
        self.assertIn("thinking_delta", (self.root / "call" / "stdout.jsonl").read_text())

    def test_worker_routes_claude_and_shares_scratch_only_within_problem(self):
        source = self.file(
            "harness.py",
            "def solve(p, llm):\n    assert llm(p) == 'fake Claude proof 1'\n    return llm('revise')\n",
        )
        for name in ("one", "two"):
            result = runtime.run_harness(
                source,
                "P",
                model(),
                {"max_calls": 0, "problem_timeout_seconds": 0},
                self.root / name,
            )
            self.assertEqual(result["status"], "ok")
            self.assertEqual(result["calls"], 2)
            self.assertEqual((self.root / name / "proof.md").read_text(), "fake Claude proof 2")

    def test_search_keeps_codex_proposer_and_claude_student_with_resume(self):
        config = self.config()
        config["target"] = model()
        config["search"]["evaluation_workers"] = 2
        with (
            patch.object(run, "judge_proof", return_value={"score": 1, "category": "PASS"}),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            best = run.search(config)
            with patch.object(
                run, "codex_call", side_effect=AssertionError("proposal must be reused")
            ):
                self.assertEqual(run.search(config, resume=True), best)
        self.assertEqual(
            runtime.read_json(best.parent / "manifest.json")["target"]["backend"], "claude"
        )
        memory = self.root / "memory"
        proposer = runtime.read_json(memory / "harness1" / "proposal-001" / "request.json")
        self.assertTrue(proposer["proposer"])
        request = next(
            memory.glob("harness1/problem_*/evaluation_*/solver-001/call-001/request.json")
        )
        self.assertEqual(runtime.read_json(request)["backend"], "claude")


if __name__ == "__main__":
    unittest.main()
