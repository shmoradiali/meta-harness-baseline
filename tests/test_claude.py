"""Claude base model adapter, isolation policy, trajectories, and backend routing. Offline only."""

import json
import threading
import unittest
from unittest.mock import patch

from test_runtime import CLAUDE_COST, Folder, claude_student, codex_student, gone

import runtime


# The stand-in's answer as a base model (it counts its calls in the working folder).
PROOF = r"^fake Claude proof \d+$"


def model(mode="ok"):
    return {**claude_student(mode), "effort": "high", "timeout_seconds": 10}


class ClaudeTests(Folder):
    def call(self, config=None, name="call", **options):
        workspace = self.root / "scratch"
        workspace.mkdir(exist_ok=True)
        return runtime.target_call(
            config or model(), "Prove a fake claim", self.root / name, workspace, **options
        )

    def test_explicit_model_required_and_windows_shell_fails_closed(self):
        for key in ("model", "effort"):
            with self.subTest(key=key), self.assertRaisesRegex(ValueError, f"target.{key}"):
                runtime.check_claude_target({**model(), key: ""})
        with self.assertRaisesRegex(ValueError, "requires a Claude model"):
            runtime.check_claude_target({**model(), "model": "gpt-6-astra"})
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
        usage = runtime.read_json(directory / "usage.json")[0]
        self.assertEqual(usage["usage"]["output_tokens"], 400)
        self.assertEqual(usage["total_cost_usd"], CLAUDE_COST)
        launch = runtime.read_json(directory / "launch.json")
        settings = json.loads(launch["command"][launch["command"].index("--settings") + 1])
        self.assertEqual(settings["permissions"]["defaultMode"], "dontAsk")
        self.assertFalse(settings["sandbox"]["enabled"])
        self.assertIn("--strict-mcp-config", launch["command"])
        self.assertNotIn("--bare", launch["command"])
        request = runtime.read_json(directory / "request.json")
        self.assertEqual([request["role"], request["backend"]], ["student", "claude"])
        self.assertFalse(request["proposer"])

    def test_student_prompt_is_verbatim_and_web_search_is_available(self):
        prompt = "  Explore this graph.\nChoose your own approach: α → β.\n"
        for backend, target in (("claude", model("tools")), ("codex", codex_student("tools"))):
            with self.subTest(backend=backend):
                target["command"].append("--fake-echo-prompt")
                workspace = self.root / backend / "scratch"
                workspace.mkdir(parents=True)
                directory = self.root / backend / "call"
                self.assertEqual(runtime.target_call(target, prompt, directory, workspace), prompt)
                self.assertEqual((directory / "prompt.txt").read_text(encoding="utf-8"), prompt)
                request = runtime.read_json(directory / "request.json")
                self.assertEqual(request["role"], "student")
                if backend == "claude":
                    self.assertIn("WebSearch", request["tools"])
                else:
                    self.assertEqual(request["requested_overrides"]["web_search"], "live")

    def test_ultracode_sends_the_keyword_and_allows_sub_agents_in_the_same_confinement(self):
        for ultracode in (False, True):
            with self.subTest(ultracode=ultracode):
                name = f"ultracode-{ultracode}"
                records = self.root / f"records-{ultracode}"
                records.mkdir()
                target = {**model(), "ultracode": ultracode}
                target["command"] = [*target["command"], f"--fake-record={records}"]
                self.assertRegex(self.call(target, name), PROOF)
                directory = self.root / name
                # The keyword on its own first line; nothing added without ultracode.
                self.assertEqual(
                    (directory / "prompt.txt").read_text(encoding="utf-8"),
                    ("ultracode\n\n" if ultracode else "") + "Prove a fake claim",
                )
                command = runtime.read_json(directory / "launch.json")["command"]
                settings = json.loads(command[command.index("--settings") + 1])
                tools = command[command.index("--tools") + 1].split(",")
                for tool in runtime.ULTRACODE_TOOLS:
                    self.assertEqual(tool in tools, ultracode, tool)
                    self.assertEqual(tool in settings["permissions"]["allow"], ultracode, tool)
                self.assertEqual("Agent" in settings["permissions"]["deny"], not ultracode)
                self.assertEqual("--forward-subagent-text" in command, ultracode)
                self.assertEqual(settings.get("enableWorkflows"), True if ultracode else None)
                # Confined as before: its working folder only, no shell, no network.
                self.assertIn("--restricted", command)
                self.assertNotIn("--add-dir", command)
                self.assertNotIn("Bash", tools)
                self.assertFalse(settings["sandbox"]["enabled"])
                self.assertEqual(settings["sandbox"]["network"]["deniedDomains"], ["*"])
                self.assertIn("WebFetch", settings["permissions"]["deny"])
                request = runtime.read_json(directory / "request.json")
                self.assertEqual((request["role"], request["ultracode"]), ("student", ultracode))
                self.assertEqual(
                    request["environment"],
                    {
                        "CLAUDE_CODE_MAX_RETRIES": "15",
                        "DISABLE_AUTOUPDATER": "1",
                        "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "2000",
                        **({"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"} if ultracode else {}),
                    },
                )
                if ultracode:
                    (seen,) = [json.loads(path.read_text()) for path in records.glob("*.json")]
                    self.assertEqual(
                        seen["environment"]["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"], "0"
                    )
                    # The stand-in ran no sub-agent: a note, worded for a base model.
                    warning = runtime.read_json(directory / "warnings.json")["ultracode_unused"]
                    self.assertTrue(warning.startswith("The base model never called"), warning)
                else:
                    self.assertFalse((directory / "warnings.json").exists())

    def test_ultracode_session_events_are_warnings_but_errors_still_fail(self):
        def ultracode(mode):
            return {**model(mode), "ultracode": True}

        # Sub-agent events need ultracode.
        with self.assertRaisesRegex(runtime.InfrastructureError, "unexpected subagent"):
            self.call(model("subagent"), "plain-subagent")
        self.assertRegex(self.call(ultracode("subagent"), "subagent"), PROOF)
        # A denied action and a failed sub-agent are warnings, as for the proposer.
        self.assertRegex(self.call(ultracode("denied_event"), "denied"), PROOF)
        self.assertIn("permission_events", runtime.read_json(self.root / "denied/warnings.json"))
        self.assertRegex(self.call(ultracode("failed_task"), "failed_task"), PROOF)
        warnings = runtime.read_json(self.root / "failed_task" / "warnings.json")
        self.assertIn("Agent stalled", warnings["failed_tasks"][0])
        # Background work left running: the session waits, wakes again and ends a second turn,
        # whose result (the session's totals) is the one counted.
        self.assertRegex(self.call(ultracode("background"), "background"), PROOF)
        self.assertEqual(len(runtime.read_json(self.root / "background" / "usage.json")), 1)
        # A failed result, an empty final response and an error event still fail the call.
        for mode in ("failed", "empty"):
            with self.subTest(mode=mode), self.assertRaises(runtime.InfrastructureError):
                self.call(ultracode(mode), f"strict-{mode}")

        def error_event(command, directory, **kwargs):
            done = {"type": "result", "subtype": "success", "is_error": False, "result": "proof"}
            events = [{"type": "error"}, done]
            (directory / "stdout.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))

        with (
            patch.object(runtime, "execute", side_effect=error_event),
            self.assertRaisesRegex(runtime.InfrastructureError, "invocation error"),
        ):
            self.call(ultracode("ok"), "error-event")

    def test_an_episodes_replay_key_is_the_harness_prompt_with_ultracode(self):
        problem = "Prove that 1 + 1 = 2."
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n",
            [{**model(), "ultracode": True}],
            problem=problem,
        )
        self.assertEqual(result["status"], "ok", result)
        sent = self.solver("call-001", "prompt.txt").read_text(encoding="utf-8")
        self.assertEqual(sent, f"ultracode\n\n{problem}")
        (entry,) = runtime.read_json(self.solver("state.json"))["calls"]
        self.assertEqual(entry["prompt_sha256"], runtime.prompt_hash(problem))

    def test_tool_and_shell_policy(self):
        # Build a shell-enabled request with an intercepted invocation; run no actual shell tools.
        workspace = self.root / "episode" / "work"
        workspace.mkdir(parents=True)
        for name in ("bundle", "boot.py", "memory", "other-episode"):
            (self.root / "episode" / name).mkdir()
        hidden = self.root / "answers"
        hidden.mkdir()
        captured = {}

        def execute(command, directory, **kwargs):
            captured["settings"] = json.loads(command[command.index("--settings") + 1])
            settings = captured["settings"]
            self.assertTrue(settings["sandbox"]["enabled"])
            self.assertTrue(settings["sandbox"]["failIfUnavailable"])
            self.assertFalse(settings["sandbox"]["allowUnsandboxedCommands"])
            self.assertEqual(settings["sandbox"]["network"]["deniedDomains"], ["*"])
            self.assertNotIn("Bash", settings["permissions"]["allow"])
            self.assertIn("Bash", command[command.index("--tools") + 1])
            self.assertNotIn("--max-turns", command)
            self.assertNotIn("--max-budget-usd", command)
            self.assertIsNotNone(kwargs["cancel_event"])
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
                    {**model(), "shell": True},
                    "P",
                    self.root / "shell",
                    workspace,
                    deny_read=(self.root, hidden),
                    cancel_event=threading.Event(),
                ),
                "proof",
            )
        deny = captured["settings"]["permissions"]["deny"]
        for path in (hidden, self.root / "episode" / "bundle", self.root / "shell"):
            self.assertIn(f"Read(/{path}/**)", deny)
            self.assertIn(f"Read(/{path})", deny)
        self.assertIn(f"Read(/{self.root / 'episode' / 'other-episode'}/**)", deny)
        # The workspace and the folders above it stay readable: only their siblings are hidden.
        for path in (workspace, self.root / "episode", self.root):
            self.assertNotIn(f"Read(/{path}/**)", deny)
        self.assertIn("WebFetch", deny)
        request = runtime.read_json(self.root / "shell" / "request.json")
        self.assertEqual(request["deny_read"], [str(self.root), str(hidden)])
        self.call({**model(), "tools": False, "web_search": "disabled"}, "tool-free")
        request = runtime.read_json(self.root / "tool-free" / "request.json")
        self.assertEqual(request["tools"], [])
        self.assertEqual(request["deny_read"], [])

    def test_hidden_paths_replace_ancestors_by_their_other_entries(self):
        workspace = self.root / "run" / "sandbox" / "episode" / "work"
        workspace.mkdir(parents=True)
        (self.root / "run" / "judge").mkdir()
        (self.root / "run" / "sandbox" / "episode" / "bundle").mkdir()
        (self.root / "memory").mkdir()
        hidden = runtime.hidden_paths([self.root / "run", self.root / "memory"], workspace)
        self.assertEqual(
            hidden,
            sorted(
                [
                    self.root / "memory",
                    self.root / "run" / "judge",
                    self.root / "run" / "sandbox" / "episode" / "bundle",
                ]
            ),
        )
        self.assertEqual(runtime.hidden_paths([workspace], workspace), [])

    def test_builtin_plugins_are_accepted_and_others_are_not(self):
        # Claude Code 2.1.289 reports its own plugins in the init event; they are not ours to
        # refuse, but any other plugin or MCP server is.
        self.assertEqual(self.call(model("builtin_plugins"), "builtin"), "fake Claude proof 1")
        builtin = {"name": "a", "path": "builtin", "source": "a@builtin"}
        self.assertEqual(runtime.foreign_plugins([builtin, builtin]), [])
        self.assertEqual(runtime.foreign_plugins(None), [])
        for odd in (
            {"name": "a", "path": "/x", "source": "a@builtin"},
            {"name": "a", "path": "builtin", "source": "a@market"},
            {"name": "a"},
            "a",
        ):
            self.assertEqual(runtime.foreign_plugins([builtin, odd]), [odd])
        self.assertEqual(runtime.foreign_plugins("not a list"), ["not a list"])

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
            "foreign_plugin",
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

    def test_cancel_event_kills_the_claude_process_group(self):
        cancel = threading.Event()
        self.when_started(1, cancel.set)
        record = f"--fake-record={self.records}"
        with self.assertRaisesRegex(runtime.InfrastructureError, "cancelled"):
            self.call({**claude_student("hang", record), "timeout_seconds": 0}, cancel_event=cancel)
        (process,) = self.recorded()
        self.assertTrue(gone([process["pid"], process["child"]]))

    def test_outer_timeout_recovers_claude_reasoning(self):
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n",
            [{**model("slow"), "timeout_seconds": 0}],
            problem_timeout_seconds=3,
        )
        self.assertEqual((result["status"], result["limit"]), ("limit", "time"))
        reasoning = runtime.read_json(self.solver("call-001", "reasoning.json"))
        self.assertEqual(reasoning["backend"], "claude")
        self.assertEqual(reasoning["summaries"][0]["text"], "Checking the argument.")
        usage = result["usage"]["fake-claude"]
        self.assertTrue(usage["partial"])
        self.assertEqual(usage["input"], 2400)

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

    def test_episode_routes_claude_and_shares_scratch_only_within_problem(self):
        source = (
            "def solve(p, llm):\n"
            "    assert llm(p) == 'fake Claude proof 1'\n"
            "    return llm('revise')\n"
        )
        for name in ("one", "two"):
            result = self.harness(source, [model()], name=name)
            self.assertEqual(result["status"], "ok", result)
            self.assertEqual(result["calls"], 2)
            self.assertEqual(self.solver("proof.md", name=name).read_text(), "fake Claude proof 2")
            self.assertAlmostEqual(result["cost_usd"], 2 * CLAUDE_COST)
            request = runtime.read_json(self.solver("call-001", "request.json", name=name))
            self.assertEqual(request["backend"], "claude")

    def test_episode_hides_the_repository_and_other_episodes_from_a_claude_shell(self):
        memory = self.root / "memory"
        memory.mkdir()
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n",
            [{**model(), "shell": True}],
            deny_read=(memory,),
        )
        self.assertEqual(result["status"], "ok", result)
        launch = runtime.read_json(self.solver("call-001", "launch.json"))
        deny = json.loads(launch["command"][launch["command"].index("--settings") + 1])
        deny = deny["permissions"]["deny"]
        work = launch["cwd"]
        self.assertIn(f"Read(/{memory}/**)", deny)
        self.assertIn(f"Read(/{runtime.ROOT}/**)", deny)
        self.assertIn(f"Read(/{runtime.Path(work).parent / 'bundle'}/**)", deny)
        self.assertIn(f"Read(/{runtime.Path(work).parent / 'boot.py'}/**)", deny)
        self.assertNotIn(f"Read(/{work}/**)", deny)
        request = runtime.read_json(self.solver("call-001", "request.json"))
        self.assertIn(str(runtime.ROOT), request["deny_read"])


if __name__ == "__main__":
    unittest.main()
