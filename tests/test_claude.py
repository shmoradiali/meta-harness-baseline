"""The Claude Code base model: its adapter, isolation policy, trajectories, the v2 rules for what
its CLI reports (SPEC 7.2 rows 54-61), and backend routing. Offline only."""

import json
import threading
import unittest
from unittest.mock import patch

from test_runtime import (
    CLAUDE_COST,
    Folder,
    base_session,
    caught_warnings,
    claude_student,
    codex_student,
    gone,
)

import runtime


# The stand-in's answer as a base model (it counts its calls in the working folder).
PROOF = r"^fake Claude proof \d+$"
# What a Claude base model with ultracode sets in its env (SPEC_v2_UPDATES U10 c; the shipped
# proposer and researcher set it too): its background sub-agents are waited for, not killed 600 s
# after its turn ends.
WAIT_FOR_BACKGROUND = {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}


def model(mode="ok"):
    return {**claude_student(mode), "effort": "high", "timeout_seconds": 10}


def ultracode(mode="ok", **changes):
    """A Claude base model with sub-agents (ultracode), and the env that waits for them."""
    return {**model(mode), "ultracode": True, "env": WAIT_FOR_BACKGROUND, **changes}


class ClaudeTests(Folder):
    def call(self, config=None, name="call", **options):
        workspace = self.root / "scratch"
        workspace.mkdir(exist_ok=True)
        session = options.pop("session", None) or base_session(workspace)
        return runtime.base_call(
            config or model(), "Prove a fake claim", self.root / name, workspace, session, **options
        )

    def test_a_blank_model_or_effort_cannot_be_called(self):
        """SPEC 7.2 row 54: a call without a model or an effort cannot be made at all: it fails
        for good, before the CLI starts (the step is blocked)."""
        for key in ("model", "effort"):
            with self.subTest(key=key):
                with self.assertRaises(runtime.InfrastructureError) as caught:
                    self.call({**model(), key: ""}, f"blank-{key}")
                self.assertIn(f"models.base model.{key} for Claude Code", str(caught.exception))
                self.assertFalse(runtime.retryable(caught.exception))
                self.assertFalse((self.root / f"blank-{key}" / "stdout.jsonl").exists())

    def test_a_gpt_model_or_a_windows_shell_is_a_warning(self):
        """SPEC 7.2 row 54: the call is made as written, with a warning."""
        self.assertEqual(runtime.claude_warnings(model(), False), [])
        self.assertIn(
            "not a Claude model", runtime.claude_warnings({**model(), "model": "gpt-6"}, False)[0]
        )
        with patch.object(runtime.sys, "platform", "win32"):
            (found,) = runtime.claude_warnings({**model(), "command": ["claude"]}, True)
            self.assertIn("native Windows", found)
            wsl = {**model(), "command": ["wsl.exe", "-d", "Ubuntu", "--exec", "claude"]}
            self.assertEqual(runtime.claude_warnings(wsl, True), [])
            self.assertEqual(runtime.claude_warnings(model(), False), [])  # no shell
        seen = caught_warnings(self)
        self.assertEqual(self.call({**model(), "model": "gpt-6-astra"}), "fake Claude proof 1")
        warnings = runtime.read_json(self.root / "call" / "warnings.json")
        self.assertIn("not a Claude model", warnings["model"][0])
        self.assertEqual(len(seen), 1)

    def test_omitted_shell_keeps_native_windows_tools(self):
        target = model("tools")
        del target["shell"]
        with patch.object(runtime.sys, "platform", "win32"):
            self.assertEqual(runtime.claude_warnings(target, False), [])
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
        # A base model's call keeps its session too: a new id, given before the CLI starts.
        command = launch["command"]
        session_id = command[command.index("--session-id") + 1]
        self.assertNotIn("--no-session-persistence", command)
        self.assertNotIn("--bare", launch["command"])
        request = runtime.read_json(directory / "request.json")
        self.assertEqual([request["kind"], request["backend"]], ["base_model", "claude"])
        self.assertEqual(request["session"], {"id": session_id, "resume": False, "kept": True,
                                              "resumed_from": None, "replaces": None,
                                              "restored": None})
        self.assertNotIn("role", request)

    def test_student_prompt_is_verbatim_and_web_search_is_available(self):
        prompt = "  Explore this graph.\nChoose your own approach: α → β.\n"
        for backend, target in (("claude", model("tools")), ("codex", codex_student("tools"))):
            with self.subTest(backend=backend):
                target["command"].append("--fake-echo-prompt")
                workspace = self.root / backend / "scratch"
                workspace.mkdir(parents=True)
                directory = self.root / backend / "call"
                session = base_session(workspace)
                answer = runtime.base_call(target, prompt, directory, workspace, session)
                self.assertEqual(answer, prompt)
                self.assertEqual((directory / "prompt.txt").read_text(encoding="utf-8"), prompt)
                request = runtime.read_json(directory / "request.json")
                self.assertEqual(request["kind"], "base_model")
                if backend == "claude":
                    self.assertIn("WebSearch", request["tools"])
                else:
                    self.assertEqual(request["requested_overrides"]["web_search"], "live")

    def test_ultracode_sends_the_keyword_and_allows_sub_agents_in_the_same_confinement(self):
        """SPEC_v2_UPDATES U10 c: a Claude base model with ultracode is sent the line `ultracode`
        and a blank line before the harness's prompt, and has the sub-agent tools; nothing else
        about its confinement changes."""
        for with_ultracode in (False, True):
            with self.subTest(ultracode=with_ultracode):
                name = f"ultracode-{with_ultracode}"
                records = self.root / f"records-{with_ultracode}"
                records.mkdir()
                target = {**model(), "ultracode": with_ultracode, "env": WAIT_FOR_BACKGROUND}
                target["command"] = [*target["command"], f"--fake-record={records}"]
                self.assertRegex(self.call(target, name), PROOF)
                directory = self.root / name
                # The keyword on its own first line, a blank line, then the prompt; prompt.txt is
                # what was sent. Nothing is added without ultracode.
                self.assertEqual(
                    (directory / "prompt.txt").read_text(encoding="utf-8"),
                    ("ultracode\n\n" if with_ultracode else "") + "Prove a fake claim",
                )
                command = runtime.read_json(directory / "launch.json")["command"]
                settings = json.loads(command[command.index("--settings") + 1])
                tools = command[command.index("--tools") + 1].split(",")
                for tool in runtime.ULTRACODE_TOOLS:
                    self.assertEqual(tool in tools, with_ultracode, tool)
                    allowed = tool in settings["permissions"]["allow"]
                    self.assertEqual(allowed, with_ultracode, tool)
                self.assertEqual("Agent" in settings["permissions"]["deny"], not with_ultracode)
                self.assertEqual("--forward-subagent-text" in command, with_ultracode)
                self.assertEqual(settings.get("enableWorkflows"), True if with_ultracode else None)
                self.assertEqual(settings.get("ultracode"), True if with_ultracode else None)
                # Confined as before: its working folder only, no shell, no network.
                self.assertIn("--restricted", command)
                self.assertNotIn("--add-dir", command)
                self.assertNotIn("Bash", tools)
                self.assertFalse(settings["sandbox"]["enabled"])
                self.assertEqual(settings["sandbox"]["network"]["deniedDomains"], ["*"])
                self.assertIn("WebFetch", settings["permissions"]["deny"])
                request = runtime.read_json(directory / "request.json")
                self.assertEqual(
                    (request["kind"], request["ultracode"]), ("base_model", with_ultracode)
                )
                # runner.claude_env, then the model's own env; the runtime forces only that no git
                # status of the working folder's repository is sent (GitStatusTests).
                self.assertEqual(
                    request["environment"], {**runtime.CLAUDE_ENV, **WAIT_FOR_BACKGROUND,
                                             "CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS": "1"}
                )
                (seen,) = [json.loads(path.read_text()) for path in records.glob("*.json")]
                self.assertEqual(seen["environment"]["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"], "0")
                self.assertEqual(seen["environment"]["CLAUDE_CODE_MAX_RETRIES"], "15")
                if with_ultracode:
                    # The stand-in ran no sub-agent: a note (which is no warning of the flow).
                    warning = runtime.read_json(directory / "warnings.json")["ultracode_unused"]
                    self.assertIn("never called the Workflow or Agent tool", warning)
                else:
                    self.assertFalse((directory / "warnings.json").exists())

    def test_the_keyword_is_for_claude_only_and_for_the_models_own_setting(self):
        """A Codex base model has no sub-agents: an ultracode setting on it sends no keyword, and
        a Claude model without the setting gets none."""
        codex = {**codex_student(), "ultracode": True}
        workspace = self.root / "scratch"
        workspace.mkdir()
        session = base_session(workspace)
        runtime.base_call(codex, "Prove a fake claim", self.root / "codex", workspace, session)
        self.assertEqual((self.root / "codex" / "prompt.txt").read_text(), "Prove a fake claim")
        self.assertFalse(runtime.uses_ultracode(codex, session))
        self.assertTrue(runtime.uses_ultracode(ultracode(), session))
        self.assertFalse(runtime.uses_ultracode(model(), session))
        # An ask session's sub-agents are its step's setting, whatever its model entry says.
        ask = runtime.Session(kind="ask", ultracode=True)
        self.assertTrue(runtime.uses_ultracode(model(), ask))
        self.assertFalse(runtime.uses_ultracode(ultracode(), runtime.Session(kind="ask")))

    def test_ultracode_session_events_are_warnings_but_errors_still_fail(self):
        """U10 c: a base model with sub-agents is judged as an ask session is: its sub-agents'
        events, a denied action, killed or failed background work and a second turn are warnings.
        An error event, a failed result and an empty final message still fail the call (v1's rule
        for a base model, Q11), and the episode tries it again."""
        seen = caught_warnings(self)
        # Sub-agent events are expected with ultracode (a plain base model: a warning).
        self.assertRegex(self.call(ultracode("subagent"), "subagent"), PROOF)
        warnings = runtime.read_json(self.root / "subagent" / "warnings.json")
        self.assertNotIn("unexpected_subagents", warnings)
        self.assertIn("ultracode_unused", warnings)
        self.assertRegex(self.call(model("subagent"), "plain-subagent"), PROOF)
        plain = runtime.read_json(self.root / "plain-subagent" / "warnings.json")
        self.assertIn("unexpected_subagents", plain)
        # A sub-agent that died on an API error is that agent's failure.
        self.assertRegex(self.call(ultracode("subagent_error"), "subagent_error"), PROOF)
        self.assertEqual(
            runtime.read_json(self.root / "subagent_error" / "warnings.json")["subagent_errors"],
            ["rate_limit"],
        )
        # A denied action is part of the trajectory; for a plain base model it fails the call.
        self.assertRegex(self.call(ultracode("denied_event"), "denied"), PROOF)
        self.assertIn("permission_events", runtime.read_json(self.root / "denied/warnings.json"))
        with self.assertRaisesRegex(runtime.InfrastructureError, "invocation or permission error"):
            self.call(model("denied_event"), "plain-denied")
        # A sub-agent task that the CLI marked failed (its stall watchdog), a background shell
        # command that exited with an error (no loss), and a search budget used up.
        self.assertRegex(self.call(ultracode("failed_task"), "failed_task"), PROOF)
        failed = runtime.read_json(self.root / "failed_task" / "warnings.json")["failed_tasks"]
        self.assertIn("Agent stalled", failed[0])
        self.assertRegex(self.call(ultracode("failed_command"), "failed_command"), PROOF)
        self.assertNotIn(
            "failed_tasks", runtime.read_json(self.root / "failed_command" / "warnings.json")
        )
        self.assertRegex(self.call(ultracode("search_budget"), "budget"), PROOF)
        self.assertEqual(
            runtime.read_json(self.root / "budget" / "warnings.json")["web_search_budget_hit"], 2
        )
        # A session that ends two turns: the last result carries the session's totals.
        self.assertRegex(self.call(ultracode("two_results"), "two"), PROOF)
        self.assertEqual(len(runtime.read_json(self.root / "two" / "usage.json")), 1)
        two = runtime.read_json(self.root / "two" / "warnings.json")
        self.assertEqual(len(two["result_events"]), 2)
        with self.assertRaisesRegex(runtime.InfrastructureError, "did not complete successfully"):
            self.call(model("two_results"), "plain-two")  # one turn only, for a plain base model
        # A failed result, an empty final response and an error event still fail the call.
        for mode in ("failed", "empty"):
            with self.subTest(mode=mode), self.assertRaises(runtime.InfrastructureError) as caught:
                self.call(ultracode(mode), f"strict-{mode}")
            self.assertTrue(runtime.retryable(caught.exception))
        for mode in ("error_event", "api_error"):
            with self.subTest(mode=mode), self.assertRaises(runtime.InfrastructureError):
                self.call(ultracode(mode), f"strict-{mode}")
        self.assertTrue(all(where["source"] == "call" for _, where in seen))

    def test_background_work_is_waited_for_with_the_models_env_and_lost_without_it(self):
        """The 600 s ceiling after which the CLI kills background sub-agents is removed by the
        model's own env (a YAML's models.<name>.env), never by the runtime: with it
        the session wakes again and finishes, without it the killed work is a warning."""
        seen = caught_warnings(self)
        self.assertRegex(self.call(ultracode("background"), "waited"), PROOF)
        self.assertEqual(len(runtime.read_json(self.root / "waited" / "usage.json")), 1)
        waited = runtime.read_json(self.root / "waited" / "warnings.json")
        self.assertEqual(sorted(waited), ["result_events", "ultracode_unused"])  # nothing was lost
        lost = ultracode("background", env={})
        answer = self.call(lost, "lost")
        self.assertTrue(answer.startswith("The search is still running"), answer)
        warnings = runtime.read_json(self.root / "lost" / "warnings.json")
        self.assertIn("Background tasks still running after", warnings["background_tasks_ended"][0])
        self.assertIn("wf1", warnings["killed_tasks"][0])
        self.assertTrue(any("background_tasks_ended" in text for text, _ in seen))

    def test_an_episodes_replay_key_is_the_harness_prompt_with_ultracode(self):
        problem = "Prove that 1 + 1 = 2."
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n", [ultracode()], problem=problem
        )
        self.assertEqual(result["status"], "ok", result)
        sent = self.solver("call-001", "prompt.txt").read_text(encoding="utf-8")
        self.assertEqual(sent, f"ultracode\n\n{problem}")
        (entry,) = runtime.read_json(self.solver("state.json"))["calls"]
        self.assertEqual(entry["prompt_sha256"], runtime.prompt_hash(problem))
        self.assertNotIn("effort", entry)
        request = runtime.read_json(self.solver("call-001", "request.json"))
        self.assertTrue(request["ultracode"])
        self.assertEqual(request["kind"], "base_model")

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

        session = base_session(workspace, hidden=(self.root, hidden))
        with patch.object(runtime, "execute", side_effect=execute):
            reply = runtime.claude_once(
                {**model(), "shell": True},
                "P",
                self.root / "shell",
                workspace,
                session,
                cancel_event=threading.Event(),
            )
        self.assertEqual(reply["text"], "proof")
        deny = captured["settings"]["permissions"]["deny"]
        filesystem = captured["settings"]["sandbox"]["filesystem"]
        request = runtime.read_json(self.root / "shell" / "request.json")
        others = (hidden, self.root / "episode" / "bundle", self.root / "shell",
                  self.root / "episode" / "other-episode")
        for path in others:
            # Hidden; outside what the file tools may open (--restricted), so no rule names it;
            # the shell cannot read it (a denied folder holds it, no allowed one does).
            self.assertIn(str(path), request["hidden"])
            self.assertNotIn(f"Read(/{path}/**)", deny)
            self.assertTrue(shut(filesystem, path), path)
        # The workspace and the folders above it stay readable: only their siblings are hidden.
        for path in (workspace, self.root / "episode", self.root):
            self.assertNotIn(str(path), request["hidden"])
        self.assertFalse(shut(filesystem, workspace))
        self.assertEqual(request_paths(deny), [])
        self.assertIn("WebFetch", deny)
        self.assertEqual(request["deny_read"], request["hidden"])
        self.call({**model(), "tools": False, "web_search": "disabled"}, "tool-free")
        request = runtime.read_json(self.root / "tool-free" / "request.json")
        self.assertEqual(request["tools"], [])
        self.assertEqual(request["hidden"], [])

    def test_a_parenthesis_in_a_hidden_folder_blocks_the_call(self):
        """SPEC 7.2 row 74: a permission rule cannot name such a folder, so the session could not
        be confined as its step says: the call is not made, and the reason names the folder."""
        workspace = self.root / "work"
        workspace.mkdir()
        odd = workspace / "memory (old)"  # inside what the file tools may open: a rule names it
        odd.mkdir()
        session = base_session(workspace, hidden=(odd,))
        with self.assertRaises(runtime.InfrastructureError) as caught:
            runtime.claude_once(
                {**model(), "shell": True}, "P", self.root / "odd", workspace, session
            )
        self.assertIn(f"may not contain parentheses: {odd}", str(caught.exception))
        self.assertFalse(runtime.retryable(caught.exception))
        self.assertFalse((self.root / "odd" / "stdout.jsonl").exists())
        # Without a shell there are no rules, and nothing to refuse.
        runtime.claude_once(model(), "P", self.root / "no-shell", workspace, session)
        # Outside it no rule names the folder (runtime.in_reach), so the call is made.
        far = self.root / "memory (older)"
        far.mkdir()
        runtime.claude_once({**model(), "shell": True}, "P", self.root / "far", workspace,
                            base_session(workspace, hidden=(far,)))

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
        # A granted folder (`kept`) is opened up the same way, level by level, and stays readable.
        (self.root / "run" / "rounds").mkdir()
        hidden = runtime.hidden_paths(
            [self.root / "run"], workspace, [self.root / "run" / "rounds"]
        )
        self.assertEqual(
            hidden,
            [self.root / "run" / "judge", self.root / "run" / "sandbox" / "episode" / "bundle"],
        )

    def test_builtin_plugins_are_fine_and_others_are_a_warning(self):
        """Claude Code 2.1.289 reports its own plugins in the init event; another plugin or an MCP
        server is a warning now (SPEC 7.2 row 58), and the answer is used."""
        self.assertEqual(self.call(model("builtin_plugins"), "builtin"), "fake Claude proof 1")
        self.assertFalse((self.root / "builtin" / "warnings.json").exists())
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
        seen = caught_warnings(self)
        for mode, key in (("foreign_plugin", "plugins"), ("mcp", "mcp_servers")):
            with self.subTest(mode=mode):
                self.assertTrue(self.call(model(mode), mode).startswith("fake Claude proof"))
                self.assertIn(key, runtime.read_json(self.root / mode / "warnings.json"))
        self.assertEqual(len(seen), 2)

    def test_the_guards_that_threw_an_answer_away_are_warnings(self):
        """SPEC 7.2 rows 56, 58, 59: denied tools, an unexpected tool or sub-agent: the base
        model's answer is used, and the call has a warning (v1 failed it, and so the run)."""
        seen = caught_warnings(self)
        for mode, key in (
            ("denied", "permission_denials"),
            ("unexpected_tool", "unexpected_tools"),
            ("bad_tool", "unexpected_tools"),
            ("subagent", "unexpected_subagents"),
        ):
            with self.subTest(mode=mode):
                answer = self.call(model(mode), mode)
                self.assertTrue(answer.startswith("fake Claude proof"))
                warnings = runtime.read_json(self.root / mode / "warnings.json")
                self.assertIn(key, warnings)
                self.assertFalse((self.root / mode / "error.json").exists())
        self.assertEqual(len(seen), 4)

    def test_a_call_without_a_usable_answer_fails_and_may_be_tried_again(self):
        """SPEC 7.2 rows 57, 59, 61 (Q11): for a base model an error event of the CLI, an API error
        of its main turn and an empty final message stay what they were in v1: the call fails, and
        the failure is one that the episode tries again within runner.retries."""
        for mode, words in (
            ("denied_event", "invocation or permission error"),
            ("error_event", "invocation or permission error"),
            ("api_error", "API error"),
            ("empty", "no final response"),
            ("subagent_error", None),  # a sub-agent's API error is that agent's: a warning
        ):
            with self.subTest(mode=mode):
                if words is None:
                    self.assertTrue(self.call(model(mode), mode).startswith("fake Claude proof"))
                    warnings = runtime.read_json(self.root / mode / "warnings.json")
                    self.assertEqual(warnings["subagent_errors"], ["rate_limit"])
                    continue
                with self.assertRaisesRegex(runtime.InfrastructureError, words) as caught:
                    self.call(model(mode), mode)
                self.assertTrue(runtime.retryable(caught.exception))
                self.assertTrue((self.root / mode / "error.json").is_file())
                self.assertFalse((self.root / mode / "response.txt").exists())

    def test_failures_and_malformed_streams_are_unscored(self):
        for mode in ("exit", "failed", "malformed", "missing_result", "empty"):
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
            self.assertEqual(request["model_name"], "fake-claude")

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
        settings = json.loads(launch["command"][launch["command"].index("--settings") + 1])
        filesystem = settings["sandbox"]["filesystem"]
        work = launch["cwd"]
        request = runtime.read_json(self.solver("call-001", "request.json"))
        # All outside what the file tools may open (--restricted); the shell is kept out of each.
        for path in (memory, runtime.ROOT, runtime.Path(work).parent / "bundle",
                     runtime.Path(work).parent / "boot.py"):
            self.assertIn(str(path), request["hidden"])
            self.assertTrue(shut(filesystem, path), path)
        self.assertFalse(shut(filesystem, work))
        self.assertIn(str(runtime.ROOT), request["hidden"])
        # The judge's prompt (prompts/judge.md, inside the repository) is under a hidden path.
        judge = runtime.ROOT / "prompts" / "judge.md"
        self.assertTrue(
            any(judge.is_relative_to(path) for path in map(runtime.Path, request["hidden"]))
        )


class CliFindingsTests(Folder):
    """What the CLI reports about a call that still answered (warnings.json and the run's
    warnings): a tool the CLI refused itself, each refusal once with its words, plain words."""

    def run_call(self, mode, session=None, name="call"):
        workspace = self.root / "ws"
        workspace.mkdir(exist_ok=True)
        session = session or base_session(workspace)
        reply = runtime.claude_once(model(mode), "P", self.root / name, workspace, session)
        return reply, runtime.read_json(self.root / name / "warnings.json")

    def test_a_tool_the_cli_answered_itself_is_refused_not_unexpected(self):
        """SendMessage, which the session does not have: the CLI answered "No such tool
        available", nothing ran, the model knows: refused_tools, and no warning of the run."""
        seen = caught_warnings(self)
        _, found = self.run_call("refused_tool")
        self.assertEqual(found["refused_tools"], ["SendMessage"])
        self.assertNotIn("unexpected_tools", found)
        self.assertEqual(seen, [])

    def test_a_tool_that_ran_without_being_allowed_is_unexpected_and_a_warning(self):
        seen = caught_warnings(self)
        _, found = self.run_call("bad_tool")
        self.assertEqual(found["unexpected_tools"], ["NotebookEdit"])
        self.assertNotIn("refused_tools", found)
        self.assertEqual(len(seen), 1)
        self.assertIn("unexpected_tools (1)", seen[0][0])

    def test_each_refusal_is_kept_once_with_its_words_and_said_plainly(self):
        seen = caught_warnings(self)
        session = runtime.Session(kind="ask", step="rounds/02/proposal", model_name="proposer")
        _, found = self.run_call("denied_twice", session)
        denials = found["permission_denials"]
        self.assertEqual([entry["tool_use_id"] for entry in denials], ["deny1", "deny2"])
        self.assertTrue(all(entry.get("message") for entry in denials))
        self.assertEqual(denials[0]["decision_reason_type"], "rule")
        self.assertNotIn("permission_events", found)
        (text, where), = seen
        self.assertTrue(text.startswith(
            "Claude Code refused 2 actions of the proposer: 1 Read of ~/.claude/…/tool-results "
            "(its own saved output), 1 Bash command. The session went on; see "), text)
        self.assertEqual(where, {"source": "call", "where": str(self.root / "call")})

    def test_the_words_of_refusals_group_by_tool_and_folder(self):
        home = runtime.Path.home()
        found = {"permission_denials": [
            {"tool_name": "Read", "tool_use_id": "a", "tool_input": {"file_path": "/tmp/x/a.txt"}},
            {"tool_name": "Read", "tool_use_id": "b", "tool_input": {"file_path": "/tmp/y/b.txt"}},
            {"tool_name": "Read", "tool_use_id": "b", "tool_input": {"file_path": "/tmp/y/b.txt"}},
            {"tool_name": "Bash", "tool_use_id": "c", "tool_input": {"command": "ls"}},
            {"tool_name": "Read", "tool_use_id": "d",
             "tool_input": {"file_path": str(home / "notes" / "n.md")}},
        ], "permission_events": [{"tool_name": "Bash", "tool_use_id": "e"}]}
        words = runtime.refusal_words(found, "researcher")
        self.assertEqual(words, "Claude Code refused 5 actions of the researcher: 2 Read of /tmp/…, "
                                "2 Bash commands, 1 Read of ~/notes")


class AskSessionAccessTests(Folder):
    """An ask session with tools (the proposer, a Claude researcher): its file tools and its shell
    get the same places (README.md, "What the runner does by itself"); checked against Claude Code
    2.1.289 with a local stand-in of the Messages API, pinned here."""

    def setUp(self):
        super().setUp()
        self.ws = self.root / "run" / "workspace"
        self.ws.mkdir(parents=True)
        self.rounds = self.root / "run" / "rounds"
        (self.rounds / "01" / ".claude" / ".cc-writes").mkdir(parents=True)  # what the CLI leaves
        (self.rounds / "01" / "kept" / ".claude").mkdir(parents=True)
        (self.rounds / "01" / "kept" / ".claude" / "notes.md").write_text("not ours")
        self.temp = runtime.session_temp(self.root / "run", self.ws)
        self.addCleanup(runtime.shutil.rmtree, self.temp, ignore_errors=True)
        self.temp.mkdir()
        (self.temp / "old.txt").write_text("from an earlier call")
        self.config = self.root / "claude-config"
        (self.config / "projects" / "-other").mkdir(parents=True)
        (self.config / "settings.json").write_text("{}")
        self.env = {"CLAUDE_CONFIG_DIR": str(self.config)}

    def session(self, **changes):
        fields = dict(kind="ask", step="rounds/01/proposal", model_name="proposer", tools=True,
                      access=runtime.Access(read=(str(self.rounds),), temp=str(self.temp)),
                      hidden=(str(self.config),), shell_reads=(str(self.root / ".venv"),))
        return runtime.Session(**{**fields, **changes})

    def called(self, session, mode="ok", name="call"):
        observed = {}
        real = runtime.execute

        def execute(command, directory, **kwargs):
            observed["temp_at_start"] = sorted(p.name for p in self.temp.iterdir())
            return real(command, directory, **kwargs)

        with patch.object(runtime, "execute", side_effect=execute):
            runtime.claude_once({**model(mode), "env": self.env}, "P", self.root / name, self.ws,
                                session)
        launch = runtime.read_json(self.root / name / "launch.json")
        command = launch["command"]
        settings = json.loads(command[command.index("--settings") + 1])
        request = runtime.read_json(self.root / name / "request.json")
        return command, settings, request, observed

    def test_the_shell_reads_an_allowlist_and_the_file_tools_the_same_places(self):
        command, settings, request, observed = self.called(self.session())
        saved = runtime.tool_results(self.env, self.ws, request["session"]["id"])
        self.assertEqual(saved, self.config / "projects" / runtime.project_name(self.ws)
                         / request["session"]["id"] / "tool-results")
        filesystem = settings["sandbox"]["filesystem"]
        home = runtime.Path.home()
        self.assertIn(str(home), filesystem["denyRead"])
        self.assertIn("/private/tmp", filesystem["denyRead"])
        for path in (self.ws, self.rounds, self.temp, saved, self.root / ".venv"):
            self.assertIn(str(path), filesystem["allowRead"])
        self.assertEqual(filesystem["allowWrite"], [str(self.temp)])
        self.assertIn(str(self.rounds), filesystem["denyWrite"])
        self.assertIn(str(saved), filesystem["denyWrite"])
        # The file tools: the working folder and the --add-dir folders, the temp folder and the
        # session's saved outputs among them; not .venv (the shell's only).
        dirs = command[command.index("--add-dir") + 1 : command.index("--setting-sources")]
        self.assertEqual(sorted(dirs), sorted(map(str, (self.rounds, saved, self.temp))))
        deny = settings["permissions"]["deny"]
        self.assertIn(f"Edit(/{saved}/**)", deny)  # its saved outputs: read only
        self.assertNotIn(f"Read(/{self.config}/**)", deny)  # opened toward them ...
        # ... and nothing else of it is readable: the file tools cannot open what lies outside
        # the working folder and the --add-dir folders (--restricted), the shell what lies in
        # the home or a temp folder (denyRead above), so these get no rules of their own.
        for other in (self.config / "settings.json", self.config / "projects" / "-other"):
            self.assertNotIn(f"Read(/{other}/**)", deny)
            self.assertNotIn(str(other), filesystem["denyRead"])
        shared = runtime.Path(f"/private/tmp/claude-{runtime.os.getuid()}")
        self.assertNotIn(f"Read(/{shared}/**)", deny)  # every session's shared temp folder ...
        self.assertTrue(any(shared == runtime.Path(root) or runtime.Path(root) in shared.parents
                            for root in filesystem["denyRead"]))  # ... is in a denied one
        # Long outputs reach the model whole up to the CLI's most; the mode it runs in is asked.
        self.assertEqual(settings["bashOutputMaxChars"], 128000)
        self.assertEqual(command[command.index("--permission-mode") + 1], "default")
        self.assertEqual(settings["permissions"]["defaultMode"], "default")
        # Its temp folder: Claude Code's CLAUDE_CODE_TMPDIR, short, emptied before the call,
        # removed after it.
        self.assertEqual(request["environment"]["CLAUDE_CODE_TMPDIR"], str(self.temp))
        self.assertLessEqual(len(str(self.temp).encode()), runtime.CLAUDE_TEMP_MAX)
        self.assertTrue(str(self.temp).startswith(runtime.os.path.realpath("/tmp")))
        self.assertEqual(observed["temp_at_start"], [])
        self.assertFalse(self.temp.exists())
        self.assertEqual((request["access"]["temp"], request["access"]["tool_results"]),
                         (str(self.temp), str(saved)))
        # The empty .claude/.cc-writes folders the CLI made in a read-only folder are gone; a
        # .claude folder that holds anything else stays.
        self.assertFalse((self.rounds / "01" / ".claude").exists())
        self.assertTrue((self.rounds / "01" / "kept" / ".claude" / "notes.md").exists())
        # The saved outputs' folder was made to be granted; the call saved nothing, so what was
        # made for it is gone again (a test never leaves anything in a Claude Code folder).
        self.assertFalse((self.config / "projects" / runtime.project_name(self.ws)).exists())
        self.assertTrue((self.config / "projects" / "-other").is_dir())

    def test_many_claude_code_projects_do_not_lengthen_the_command(self):
        """Opening ~/.claude toward the session's saved outputs leaves every other project folder
        hidden, but outside what the file tools may open: no rule names them, so the command does
        not grow with them (2,000 of them once made it too long to start, E2BIG)."""
        command, _, _, _ = self.called(self.session(), name="few")
        for number in range(300):
            (self.config / "projects" / f"-project-{number:04d}").mkdir()
        many, settings, _, _ = self.called(self.session(), name="many")
        # (before: four rules for each, about 300 bytes a project)
        self.assertLess(abs(len(json.dumps(many)) - len(json.dumps(command))), 100)
        self.assertNotIn("-project-0000", json.dumps(settings))
        # A hidden path the file tools could reach still gets its rules.
        hidden = self.ws / "secret"
        hidden.mkdir()
        _, settings, _, _ = self.called(self.session(hidden=(str(self.config), str(hidden))),
                                        name="inside")
        self.assertIn(f"Read(/{hidden}/**)", settings["permissions"]["deny"])
        self.assertIn(f"Edit(/{hidden}/**)", settings["permissions"]["deny"])

    def test_saved_outputs_stay_and_only_empty_folders_the_call_made_go(self):
        identifier = "11111111-1111-4111-8111-111111111111"
        saved = runtime.tool_results(self.env, self.ws, identifier)
        saved.mkdir(parents=True)
        (saved / "b1.txt").write_text("a long output of an earlier call")
        self.called(self.session(session_id=identifier))
        self.assertEqual([p.name for p in saved.iterdir()], ["b1.txt"])
        other = "22222222-2222-4222-8222-222222222222"
        self.called(self.session(session_id=other), name="call-2")
        self.assertFalse(runtime.tool_results(self.env, self.ws, other).parent.exists())
        self.assertTrue(saved.is_dir())
        self.assertEqual(runtime.folders_to_make(saved), [])
        self.assertEqual(runtime.folders_to_make(saved / "a" / "b"), [saved / "a" / "b", saved / "a"])

    def test_a_base_model_keeps_its_mode_and_its_default_output_size(self):
        work = self.root / "work"
        work.mkdir()
        runtime.claude_once({**model(), "shell": True}, "P", self.root / "base", work,
                            base_session(work))
        command = runtime.read_json(self.root / "base" / "launch.json")["command"]
        settings = json.loads(command[command.index("--settings") + 1])
        self.assertEqual(command[command.index("--permission-mode") + 1], "dontAsk")
        self.assertEqual(settings["permissions"]["defaultMode"], "dontAsk")
        self.assertNotIn("bashOutputMaxChars", settings)
        request = runtime.read_json(self.root / "base" / "request.json")
        temp = runtime.Path(request["access"]["temp"]) if request["access"]["temp"] else None
        self.assertIsNone(temp)  # no temp folder given (an episode gives one: call_temp)


def shut(filesystem, path):
    """Whether the Bash sandbox's filesystem keeps its shell from reading `path`: a denyRead entry
    holds it and no allowRead entry does (a deeper denial wins over an allowed folder too)."""
    path = runtime.real(path)

    def holds(entry):
        entry = runtime.Path(entry)
        return entry == path or entry in path.parents

    denied = [runtime.Path(e) for e in filesystem.get("denyRead", []) if holds(e)]
    allowed = [runtime.Path(e) for e in filesystem.get("allowRead", []) if holds(e)]
    deepest = max(denied, key=lambda e: len(e.parts), default=None)
    return deepest is not None and all(len(e.parts) < len(deepest.parts) for e in allowed)


def request_paths(deny):
    """The paths of a deny list's Read rules (Read(/<path>) and Read(/<path>/**)), once each."""
    found = []
    for rule in deny:
        if rule.startswith("Read(/") and not rule.endswith("/**)"):
            found.append(runtime.Path(rule[len("Read(/") : -1]))
    return found


if __name__ == "__main__":
    unittest.main()
