"""The Claude Code proposer: command line, settings, isolation, events, search loop. Offline only.

Every call goes to tests/fake_claude.py (or an intercepted execute): no model service, network or
real `claude` is used, so these tests pin what we ask of the CLI, not what the CLI then does.
"""

import contextlib
import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import test_baseline
from test_baseline import review
from test_runtime import FAKE_CLAUDE

import research
import run
import runtime
from runtime import Access, InfrastructureError

ROOT = runtime.ROOT
# Added to the environment of every Claude Code call: the CLI's own API retries at their maximum
# (15; 10 by default) and no self-update during a run ...
LIMITS_ENVIRONMENT = {"CLAUDE_CODE_MAX_RETRIES": "15", "DISABLE_AUTOUPDATER": "1"}
# ... of a call that may use WebSearch: 2000 searches per session (200 by default, then nothing) ...
WEB_SEARCHES = {"CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "2000"}
# ... and of a proposer call: its shell commands do not get the CLI's environment.
SCRUB = {"CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1"}


def claude_proposer(mode="ok", *extra, ultracode=False):
    """An offline Claude Code proposer: it writes src/harness.py when it finds context.json."""
    return {
        "backend": "claude",
        "command": [sys.executable, "-B", str(FAKE_CLAUDE), f"--fake-mode={mode}", *extra],
        "model": "claude-opus-5-5",
        "effort": "max",
        "ultracode": ultracode,
        "reasoning_summary": "auto",
        "timeout_seconds": 20,
        "papers_dir": "",
        "web_search": "disabled",
        "network": False,
    }


def option(command, flag):
    return command[command.index(flag) + 1]


class Layout(unittest.TestCase):
    """A proposer workspace with memory, answers, a problem folder, papers and judge folders."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mh-claude-proposer-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.run_dir = self.root / "run"
        self.workspace = self.run_dir / "workspace"
        (self.workspace / "src").mkdir(parents=True)
        (self.workspace / "context.json").write_text('{"iteration": 1}')
        self.memory, self.answers = self.root / "memory", self.root / "answers"
        self.problems, self.papers = self.root / "jobs", self.root / "papers"
        for folder in (self.memory, self.answers, self.problems, self.papers):
            folder.mkdir()
        self.csv = self.root / "problems.csv"
        self.csv.write_text("id,problem_statement\na,A\n")
        self.hidden = [ROOT / "judge", self.run_dir / "judge", self.run_dir / "sandbox"]
        (self.run_dir / "judge").mkdir()  # run/sandbox does not exist yet

    def access(self, *, problems=None, network=False):
        """The proposer's Access (run.proposer_access): it writes only its workspace."""
        return Access(
            read=(self.memory, self.answers, problems or self.problems, self.papers),
            network=network,
        )

    def call(self, model=None, name="call", **options):
        options.setdefault("access", self.access())
        options.setdefault("deny_read", self.hidden)
        return runtime.claude_call(
            model or claude_proposer(),
            options.pop("prompt", "Propose a harness"),
            self.root / name,
            self.workspace,
            role="proposer",
            **options,
        )

    def intercept(self, model=None, **options):
        """Build the command of a proposer call without running anything."""
        captured = {}

        def execute(command, directory, **kwargs):
            captured.update(command=command, kwargs=kwargs)
            (directory / "stdout.jsonl").write_text(
                json.dumps(
                    {"type": "result", "subtype": "success", "is_error": False, "result": "done"}
                )
                + "\n"
            )

        with (
            patch.object(runtime, "execute", side_effect=execute),
            patch.object(runtime, "check_claude_target"),
        ):
            self.call(model, name=options.pop("name", "intercepted"), **options)
        command = captured["command"]
        captured["settings"] = json.loads(option(command, "--settings"))
        captured["tools"] = option(command, "--tools").split(",")
        return captured

    def add_dirs(self, command):
        start = command.index("--add-dir") + 1
        end = next(i for i in range(start, len(command)) if command[i].startswith("--"))
        return command[start:end]


class CommandLineTests(Layout):
    def test_folders_rules_and_sandbox_settings(self):
        got = self.intercept()
        command, settings = got["command"], got["settings"]
        # Folders beyond the workspace: exactly memory, answers, the problem folder and papers.
        self.assertEqual(
            sorted(self.add_dirs(command)),
            sorted(map(str, (self.memory, self.answers, self.problems, self.papers))),
        )
        for flag in (
            "--restricted",
            "--safe-mode",
            "--strict-mcp-config",
            "--no-session-persistence",
        ):
            self.assertIn(flag, command)
        self.assertEqual(option(command, "--setting-sources"), "")
        self.assertEqual(option(command, "--permission-mode"), "dontAsk")
        self.assertEqual(option(command, "--model"), "claude-opus-5-5")
        self.assertEqual(option(command, "--effort"), "max")
        self.assertTrue(settings["disableAllHooks"] and not settings["autoMemoryEnabled"])
        self.assertEqual(option(command, "--mcp-config"), '{"mcpServers":{}}')
        deny = settings["permissions"]["deny"]
        # The judge folders: no read, write or edit (a Read deny covers Write too), by `//abs`.
        for path in self.hidden:
            for kind in ("Read", "Edit"):
                self.assertIn(f"{kind}(/{path}/**)", deny)
                self.assertIn(f"{kind}(/{path})", deny)
        # Memory, answers, problems and papers: readable, never writable.
        for path in (self.memory, self.answers, self.problems, self.papers):
            self.assertIn(f"Edit(/{path}/**)", deny)
            self.assertNotIn(f"Read(/{path}/**)", deny)
        sandbox = settings["sandbox"]
        self.assertTrue(sandbox["enabled"] and sandbox["failIfUnavailable"])
        self.assertFalse(sandbox["allowUnsandboxedCommands"])
        self.assertTrue(sandbox["autoAllowBashIfSandboxed"])
        filesystem = sandbox["filesystem"]
        # The sandbox mounts what exists: run/sandbox is not there yet, ROOT/judge is.
        self.assertIn(str(ROOT / "judge"), filesystem["denyRead"])
        self.assertIn(str(self.run_dir / "judge"), filesystem["denyRead"])
        self.assertNotIn(str(self.run_dir / "sandbox"), filesystem["denyRead"])
        self.assertIn(f"Read(/{self.run_dir / 'sandbox'}/**)", deny)
        for path in (self.memory, self.answers, self.problems, self.papers, ROOT / "judge"):
            self.assertIn(str(path), filesystem["denyWrite"])
        self.assertEqual(filesystem["allowWrite"], [])
        # Neither ROOT as a whole (memory defaults to ROOT/memory) nor the run folder is denied.
        for path in (ROOT, self.run_dir, self.workspace):
            self.assertNotIn(str(path), filesystem["denyRead"] + filesystem["denyWrite"])
            self.assertNotIn(f"Read(/{path}/**)", deny)
        self.assertEqual(got["kwargs"]["env"], {**LIMITS_ENVIRONMENT, **SCRUB})
        self.assertNotIn("--max-turns", command)

    def test_controller_code_and_ui_are_hidden_by_run_py(self):
        config = run.load_config(ROOT / "workflows" / "workflow.yaml")
        hidden = {str(path) for path in run.proposer_hidden(config)}
        for name in ("judge", "ui", "run.py", "runtime.py", "research.py", "storage.py"):
            self.assertIn(str(ROOT / name), hidden)
        # The stand-ins of tests/ describe the judge's and the controller's protocol, and an
        # archived run keeps the judge's records (its prompts).
        for name in ("tests", "archive", "goal.py", "appserver.py"):
            self.assertIn(str(ROOT / name), hidden)
        self.assertIn(str(ROOT / ".git"), hidden)  # its history still holds earlier judge files
        run_dir = Path(config["search"]["run_dir"])
        self.assertTrue({str(run_dir / "judge"), str(run_dir / "sandbox")} <= hidden)
        self.assertNotIn(str(ROOT), hidden)
        self.assertNotIn(str(run_dir), hidden)
        self.assertNotIn(config["storage"]["memory_dir"], hidden)  # ROOT/memory stays readable

    def test_other_runs_judge_records_are_hidden_too(self):
        with tempfile.TemporaryDirectory() as folder:
            runs = Path(folder)
            for name in ("old", "new"):
                (runs / name / "judge").mkdir(parents=True)
                (runs / name / "sandbox").mkdir()
            (runs / "notes.txt").write_text("x")
            config = {"search": {"run_dir": str(runs / "new")}}
            hidden = {str(path) for path in run.proposer_hidden(config)}
            for name in ("old", "new"):
                for part in ("judge", "sandbox"):
                    self.assertIn(str(runs / name / part), hidden)
            self.assertNotIn(str(runs / "old"), hidden)

    def test_rule_paths_escape_pattern_characters_and_refuse_parentheses(self):
        self.assertEqual(runtime.rule_path("/a/b"), "//a/b")
        self.assertEqual(runtime.rule_path("/a/mem [v2]/x*"), "//a/mem \\[v2\\]/x\\*")
        self.assertEqual(runtime.rule_path("/a/#n/!m"), "//a/\\#n/\\!m")
        runtime.check_rule_paths([Path("/a/ok")])
        with self.assertRaisesRegex(ValueError, "parentheses"):
            runtime.check_rule_paths([Path("/a/mem (old)")])

    def test_problem_file_is_not_an_added_folder_but_is_read_only(self):
        got = self.intercept(access=self.access(problems=self.csv))
        self.assertNotIn(str(self.csv), self.add_dirs(got["command"]))
        self.assertIn(f"Edit(/{self.csv})", got["settings"]["permissions"]["deny"])
        self.assertIn(str(self.csv), got["settings"]["sandbox"]["filesystem"]["denyWrite"])

    def test_links_are_denied_at_their_real_location_too(self):
        link = self.root / "shortcut"
        link.symlink_to(self.run_dir / "judge")
        got = self.intercept(deny_read=[link])
        deny = got["settings"]["permissions"]["deny"]
        # A deny rule applies where the path really is (and to a request made through the link).
        self.assertIn(f"Read(/{self.run_dir / 'judge'}/**)", deny)
        self.assertIn(f"Edit(/{self.run_dir / 'judge'}/**)", deny)

    def test_credential_folders_are_not_readable_by_the_shell(self):
        home = self.root / "home"
        (home / ".ssh").mkdir(parents=True)
        (home / ".claude.json").write_text("{}")
        with patch.dict(os.environ, {"HOME": str(home)}):
            got = self.intercept()
        denied = got["settings"]["sandbox"]["filesystem"]["denyRead"]
        self.assertIn(str(home / ".ssh"), denied)
        self.assertIn(str(home / ".claude.json"), denied)
        self.assertNotIn(str(home / ".aws"), denied)  # only what exists

    def test_network_off_and_on(self):
        off = self.intercept(access=self.access(network=False))
        network = off["settings"]["sandbox"]["network"]
        self.assertEqual(network["allowedDomains"], [])
        self.assertEqual(network["deniedDomains"], ["*"])
        self.assertTrue(network["strictAllowlist"])
        self.assertNotIn("WebFetch", off["tools"])
        self.assertIn("WebFetch", off["settings"]["permissions"]["deny"])
        self.assertFalse(
            any(r.startswith("WebFetch") for r in off["settings"]["permissions"]["allow"])
        )
        on = self.intercept(access=self.access(network=True), name="on")
        network = on["settings"]["sandbox"]["network"]
        self.assertEqual(network["allowedDomains"], runtime.PROPOSER_HOSTS)
        self.assertNotIn("deniedDomains", network)
        self.assertNotIn("*", network["allowedDomains"])  # the CLI rejects a bare "*" there
        self.assertIn("WebFetch", on["tools"])
        self.assertIn("WebFetch(domain:*)", on["settings"]["permissions"]["allow"])
        self.assertNotIn("WebFetch", on["settings"]["permissions"]["deny"])
        for got in (off, on):
            self.assertFalse(got["settings"]["sandbox"]["network"]["allowLocalBinding"])
            self.assertFalse(got["settings"]["sandbox"]["network"]["allowAllUnixSockets"])

    def test_web_search_follows_the_model_setting(self):
        self.assertNotIn("WebSearch", self.intercept()["tools"])
        live = self.intercept({**claude_proposer(), "web_search": "live"}, name="live")
        self.assertIn("WebSearch", live["tools"])
        self.assertIn("WebSearch", live["settings"]["permissions"]["allow"])

    def test_shell_and_file_tools_are_always_there_and_bash_needs_the_sandbox(self):
        got = self.intercept()
        self.assertEqual(got["tools"], ["Read", "Write", "Edit", "Glob", "Grep", "Bash"])
        # Allowed outright: with the environment scrub on, Claude Code drops to its default
        # permission mode and would deny every shell command; the Bash sandbox still applies.
        self.assertIn("Bash", got["settings"]["permissions"]["allow"])
        sandbox = got["settings"]["sandbox"]
        self.assertTrue(sandbox["enabled"] and sandbox["failIfUnavailable"])
        self.assertFalse(sandbox["allowUnsandboxedCommands"])
        for name in ("mcp__*", "Skill", "PowerShell", "Agent", "Task"):
            self.assertIn(name, got["settings"]["permissions"]["deny"])
        self.assertNotIn("--forward-subagent-text", got["command"])
        self.assertNotIn("enableWorkflows", got["settings"])

    def test_ultracode_adds_the_orchestration_tools(self):
        got = self.intercept(claude_proposer(ultracode=True), ultracode=True)
        for tool in ("Agent", "Workflow", "TaskOutput", "TaskStop", "ToolSearch"):
            self.assertIn(tool, got["tools"])
            self.assertIn(tool, got["settings"]["permissions"]["allow"])
        for name in ("Agent", "Task"):
            self.assertNotIn(name, got["settings"]["permissions"]["deny"])
        # Everything else stays as strict as without it.
        for name in ("mcp__*", "Skill", "PowerShell"):
            self.assertIn(name, got["settings"]["permissions"]["deny"])
        self.assertIn("Edit(/" + str(self.memory) + "/**)", got["settings"]["permissions"]["deny"])
        self.assertIn("--forward-subagent-text", got["command"])
        self.assertTrue(got["settings"]["enableWorkflows"])
        self.assertEqual(option(got["command"], "--effort"), "max")  # not the xhigh of the key
        self.assertNotIn("ultracode", got["settings"])
        self.assertTrue(got["settings"]["sandbox"]["failIfUnavailable"])
        # The CLI waits for the sub-agents and workflows left running when a turn ends, however
        # long they take, instead of killing them 600 s later.
        self.assertEqual(
            got["kwargs"]["env"],
            {**LIMITS_ENVIRONMENT, **SCRUB, "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"},
        )

    def test_ultracode_is_for_either_role_and_the_role_must_be_known(self):
        workspace = self.root / "scratch"
        workspace.mkdir()
        # A base model's call may run sub-agents too (tests/test_claude.py has the details).
        answer = runtime.claude_call(
            claude_proposer(), "P", self.root / "x", workspace, ultracode=True
        )
        self.assertEqual(answer, "fake Claude proof 1")
        self.assertIn("Agent", runtime.read_json(self.root / "x" / "request.json")["tools"])
        with self.assertRaisesRegex(ValueError, "Unknown Claude role"):
            runtime.claude_call(claude_proposer(), "P", self.root / "y", workspace, role="judge")

    def test_request_json_records_the_proposer_access(self):
        self.intercept(claude_proposer(ultracode=True), ultracode=True, name="recorded")
        request = runtime.read_json(self.root / "recorded" / "request.json")
        self.assertEqual(
            (request["role"], request["backend"], request["proposer"], request["ultracode"]),
            ("proposer", "claude", True, True),
        )
        self.assertIn("Workflow", request["tools"])
        access = request["access"]
        self.assertEqual(access["requested"]["write"], [])
        self.assertEqual(
            access["requested"]["read"],
            [str(p) for p in (self.memory, self.answers, self.problems, self.papers)],
        )
        self.assertFalse(access["network"])
        self.assertEqual(access["writable_roots"], [str(self.workspace)])
        self.assertIn(str(ROOT / "judge"), access["hidden"])
        self.assertEqual(
            sorted(access["read_only"]),
            sorted(map(str, (self.memory, self.answers, self.problems, self.papers))),
        )
        self.assertIn(f"Read(/{ROOT / 'judge'}/**)", request["deny_rules"])
        self.assertIn(str(ROOT / "judge"), request["deny_read"])
        self.assertEqual(request["requested_overrides"]["permissions"]["defaultMode"], "dontAsk")
        # The environment variables added to the CLI's are on record too.
        self.assertEqual(
            request["environment"],
            {**LIMITS_ENVIRONMENT, **SCRUB, "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"},
        )

    def test_the_student_call_is_unchanged(self):
        from test_runtime import claude_student

        captured = {}

        def execute(command, directory, **kwargs):
            captured.update(command=command, kwargs=kwargs)
            (directory / "stdout.jsonl").write_text(
                json.dumps(
                    {"type": "result", "subtype": "success", "is_error": False, "result": "p"}
                )
                + "\n"
            )

        workspace = self.root / "student"
        workspace.mkdir()
        with patch.object(runtime, "execute", side_effect=execute):
            runtime.claude_call(claude_student(), "P", self.root / "s", workspace)
        self.assertNotIn("--add-dir", captured["command"])
        # The CLI's limits only (its web search is live); no environment scrub for its tools.
        self.assertEqual(captured["kwargs"]["env"], {**LIMITS_ENVIRONMENT, **WEB_SEARCHES})
        settings = json.loads(option(captured["command"], "--settings"))
        self.assertNotIn("filesystem", settings["sandbox"])
        self.assertEqual(settings["sandbox"]["network"]["deniedDomains"], ["*"])
        self.assertNotIn("strictAllowlist", settings["sandbox"]["network"])
        self.assertEqual(runtime.read_json(self.root / "s" / "request.json")["role"], "student")

    def test_every_claude_call_gets_the_cli_limits_in_its_environment(self):
        """What the CLI process really gets (tests/fake_claude.py records it), and what the
        call's request.json says it got: for every call the CLI's API retries at their maximum
        and no self-update; with WebSearch allowed, a search budget of 2000 per session; for the
        proposer, the scrub of its shell's environment."""
        from test_runtime import claude_student

        names = (*LIMITS_ENVIRONMENT, *WEB_SEARCHES, *SCRUB, "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS")
        workspace = self.root / "base-model"
        workspace.mkdir()
        cases = {
            "proposer": (claude_proposer(), {**LIMITS_ENVIRONMENT, **SCRUB}),
            "proposer-web": (
                {**claude_proposer(), "web_search": "live"},
                {**LIMITS_ENVIRONMENT, **WEB_SEARCHES, **SCRUB},
            ),
            "base-model": (claude_student(), {**LIMITS_ENVIRONMENT, **WEB_SEARCHES}),
            "base-model-no-web": (
                {**claude_student(), "web_search": "disabled"},
                LIMITS_ENVIRONMENT,
            ),
        }
        for name, (model, expected) in cases.items():
            with self.subTest(call=name), patch.dict(os.environ):
                for variable in names:  # whatever the shell that runs the tests has set
                    os.environ.pop(variable, None)
                records = self.root / f"records-{name}"
                records.mkdir()
                model = {**model, "command": [*model["command"], f"--fake-record={records}"]}
                if name.startswith("proposer"):
                    self.call(model, name=name)
                else:  # as a harness's llm() call reaches it (Episode.model_call)
                    runtime.target_call(model, "P", self.root / name, workspace)
                request = runtime.read_json(self.root / name / "request.json")
                self.assertEqual(request["environment"], expected)
                (record,) = [runtime.read_json(path) for path in records.glob("*.json")]
                seen = {key: value for key, value in record["environment"].items() if value}
                self.assertEqual(seen, expected)
                # The file the call ran, links resolved (for `claude`: its version's folder).
                self.assertEqual(request["cli_path"], os.path.realpath(sys.executable))

    def test_check_claude_target_names_the_proposer(self):
        model = claude_proposer()
        runtime.check_claude_target(model, "proposer")
        for key in ("model", "effort"):
            with self.assertRaisesRegex(ValueError, f"proposer.{key}"):
                runtime.check_claude_target({**model, key: ""}, "proposer")
        with self.assertRaisesRegex(ValueError, "proposer.model"):
            runtime.check_claude_target({**model, "model": "gpt-6-astra"}, "proposer")
        with patch.object(runtime.sys, "platform", "win32"):
            with self.assertRaisesRegex(ValueError, "always has a shell"):
                runtime.check_claude_target({**model, "command": ["claude"]}, "proposer")
            runtime.check_claude_target(
                {**model, "command": ["wsl.exe", "--exec", "claude"]}, "proposer"
            )


class EventTests(Layout):
    def run_call(self, mode, *, ultracode):
        model = {**claude_proposer(mode, ultracode=ultracode), "web_search": "live"}
        with contextlib.redirect_stderr(io.StringIO()):  # the denial warning
            return self.call(model, name=f"{mode}-{ultracode}", ultracode=ultracode)

    def attempt(self, mode, ultracode):
        return self.root / f"{mode}-{ultracode}"

    def test_sub_agent_events_need_ultracode(self):
        with self.assertRaisesRegex(InfrastructureError, "unexpected subagent"):
            self.run_call("subagent", ultracode=False)
        self.assertEqual(self.run_call("subagent", ultracode=True), "Fake proposal complete")

    def test_a_sub_agents_unlisted_tool_is_recorded_not_fatal(self):
        # --tools and the deny rules refuse it; the proposer's expensive session is kept.
        self.assertEqual(self.run_call("subagent_bad", ultracode=True), "Fake proposal complete")
        warnings = runtime.read_json(self.attempt("subagent_bad", True) / "warnings.json")
        self.assertEqual(warnings["subagent_unexpected_tools"], ["NotebookEdit"])

    def test_ultracode_notes_when_no_sub_agent_ran(self):
        self.run_call("ok", ultracode=True)
        warnings = runtime.read_json(self.attempt("ok", True) / "warnings.json")
        self.assertIn("ultracode_unused", warnings)
        self.assertNotIn("ultracode_unavailable", warnings)  # the stand-in lists no tools
        # Without ultracode there is nothing to note.
        self.run_call("ok", ultracode=False)
        self.assertFalse((self.attempt("ok", False) / "warnings.json").exists())

    def test_ultracode_notes_a_session_without_the_orchestration_tools(self):
        self.run_call("no_workflow_tool", ultracode=True)
        warnings = runtime.read_json(self.attempt("no_workflow_tool", True) / "warnings.json")
        self.assertIn("ultracode_unavailable", warnings)

    def test_no_note_when_the_orchestration_tool_ran(self):
        self.run_call("unexpected_tool", ultracode=True)  # the stand-in calls Agent
        self.assertFalse((self.attempt("unexpected_tool", True) / "warnings.json").exists())

    def test_an_empty_final_message_keeps_the_proposers_files(self):
        self.assertIn("without a final message", self.run_call("empty", ultracode=False))
        warnings = runtime.read_json(self.attempt("empty", False) / "warnings.json")
        self.assertTrue(warnings["empty_final_response"])

    def test_sub_agent_api_error_is_a_warning_not_a_failure(self):
        self.assertEqual(self.run_call("subagent_error", ultracode=True), "Fake proposal complete")
        warnings = runtime.read_json(self.attempt("subagent_error", True) / "warnings.json")
        self.assertEqual(warnings["subagent_errors"], ["rate_limit"])

    def test_a_tool_outside_the_allowed_set_fails_with_or_without_ultracode(self):
        for ultracode in (False, True):
            with (
                self.subTest(ultracode=ultracode),
                self.assertRaisesRegex(InfrastructureError, "unexpected tool"),
            ):
                self.run_call("bad_tool", ultracode=ultracode)
        # The orchestration tool names are only allowed when ultracode is on.
        with self.assertRaisesRegex(InfrastructureError, "unexpected tool"):
            self.run_call("unexpected_tool", ultracode=False)
        self.assertEqual(self.run_call("unexpected_tool", ultracode=True), "Fake proposal complete")

    def test_last_result_carries_the_totals(self):
        self.run_call("two_results", ultracode=True)
        directory = self.attempt("two_results", True)
        usage = runtime.read_json(directory / "usage.json")
        self.assertEqual(len(usage), 1)
        self.assertAlmostEqual(usage[0]["total_cost_usd"], 0.0321 * 3)
        # The cost of every result is kept for comparison with the token counts.
        warnings = runtime.read_json(directory / "warnings.json")
        self.assertEqual(len(warnings["result_events"]), 2)
        self.assertEqual(
            runtime.usage_of(directory)["reported_cost_usd"], usage[0]["total_cost_usd"]
        )
        self.assertEqual(runtime.usage_of(directory)["backend"], "claude")
        self.assertEqual(
            len(
                [
                    e
                    for e in runtime.read_events(directory / "stdout.jsonl")
                    if e["type"] == "result"
                ]
            ),
            2,
        )

    def test_background_work_is_waited_for_with_ultracode_and_a_kill_is_a_warning(self):
        """tests/fake_claude.py mode background: a workflow left running when the turn ends. The
        ultracode call tells the CLI to wait for it (the session wakes and finishes); a session
        whose background work was killed at the CLI's wait ceiling records that as warnings."""
        with patch.dict(os.environ):
            os.environ.pop("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS", None)
            self.assertEqual(
                self.run_call("background", ultracode=True), "Fake proposal complete"
            )
            warnings = runtime.read_json(self.attempt("background", True) / "warnings.json")
            self.assertNotIn("background_tasks_ended", warnings)
            self.assertNotIn("killed_tasks", warnings)
            self.assertEqual(len(warnings["result_events"]), 2)  # it woke again
            self.assertTrue((self.workspace / "src" / "harness.py").is_file())
            (self.workspace / "src" / "harness.py").unlink()
            answer = self.run_call("background", ultracode=False)
        self.assertIn("The search is still running.", answer)
        warnings = runtime.read_json(self.attempt("background", False) / "warnings.json")
        self.assertEqual(warnings["killed_tasks"], ["wf1 (Fake literature sweep)"])
        (line,) = warnings["background_tasks_ended"]
        self.assertTrue(line.startswith("Background tasks still running after 600s; terminating."))
        self.assertFalse((self.workspace / "src" / "harness.py").exists())  # its work not done
        self.assertNotIn("failed_tasks", warnings)
        self.assertEqual(runtime.ended_tasks([{"type": "assistant"}], "killed"), [])

    def test_a_failed_sub_agent_is_a_warning(self):
        """ultracode's stall watchdog aborts a sub-agent after 600 s without progress: the CLI
        marks its task failed and the session goes on to a success, but the agent's work is lost.
        warnings.json says so (failed_tasks), with the CLI's error."""
        self.assertEqual(self.run_call("failed_task", ultracode=True), "Fake proposal complete")
        warnings = runtime.read_json(self.attempt("failed_task", True) / "warnings.json")
        self.assertEqual(
            warnings["failed_tasks"],
            ["agent1 (Fake proof check): Agent stalled: no progress for 600s (stream watchdog did not recover)"],  # fmt: skip
        )
        self.assertNotIn("killed_tasks", warnings)
        self.assertTrue((self.workspace / "src" / "harness.py").is_file())  # the proposal counts
        # A background command that exits with an error is "failed" too, but nothing was lost:
        # the model got its output as for any command. It is no warning.
        self.assertEqual(self.run_call("failed_command", ultracode=True), "Fake proposal complete")
        warnings = runtime.read_json(self.attempt("failed_command", True) / "warnings.json")
        self.assertNotIn("failed_tasks", warnings)
        self.assertEqual(list(warnings), ["ultracode_unused"])

    def test_ended_tasks_reads_task_updated_events_only(self):
        def updated(task, **patch):
            return {"type": "system", "subtype": "task_updated", "task_id": task, "patch": patch}

        def started(task, description, kind):
            return {"type": "system", "subtype": "task_started", "task_id": task,
                    "description": description, "task_type": kind}  # fmt: skip

        events = [
            {"type": "system", "subtype": "task_started", "task_id": "a", "description": "Sweep"},
            started("e", "Run the tests", "local_bash"),
            updated("a", status="running"),
            updated("a", status="failed", error="Agent stalled"),
            updated("b", status="failed"),  # no task_started, no error: the id alone
            updated("c", status="killed"),
            # The CLI also sends a task_notification when a long foreground command exits with
            # an error; the model saw that as its tool result, so it is not counted.
            {"type": "system", "subtype": "task_notification", "task_id": "d", "status": "failed"},
            # Nor a background command that failed (exited with an error), unlike one killed.
            updated("e", status="failed"),
            updated("e", status="killed"),
            {"type": "assistant", "message": {"content": []}},
        ]
        self.assertEqual(runtime.ended_tasks(events, "failed"), ["a (Sweep): Agent stalled", "b"])
        self.assertEqual(runtime.ended_tasks(events, "killed"), ["c", "e (Run the tests)"])
        self.assertEqual(runtime.ended_tasks(events, "completed"), [])

    def test_web_searches_past_the_session_budget_are_a_warning(self):
        """Past CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION every WebSearch returns "Web search was
        not performed: this session has used its web search budget ..." as an ordinary result:
        warnings.json counts them (web_search_budget_hit), for a proposer and a base model."""
        from test_runtime import claude_student

        self.assertEqual(self.run_call("search_budget", ultracode=False), "Fake proposal complete")
        warnings = runtime.read_json(self.attempt("search_budget", False) / "warnings.json")
        self.assertEqual(warnings, {"web_search_budget_hit": 2})
        work = self.root / "base-model"
        work.mkdir()
        self.assertEqual(
            runtime.target_call(claude_student("search_budget"), "P", self.root / "base", work),
            "fake Claude proof 1",
        )
        warnings = runtime.read_json(self.root / "base" / "warnings.json")
        self.assertEqual(warnings, {"web_search_budget_hit": 2})
        self.assertEqual(runtime.searches_refused([{"type": "user", "message": {}}]), 0)

    def test_denied_actions_are_warnings_for_the_proposer_only(self):
        self.assertEqual(self.run_call("denied", ultracode=False), "Fake proposal complete")
        warnings = runtime.read_json(self.attempt("denied", False) / "warnings.json")
        self.assertEqual(warnings["permission_denials"], [{"tool_name": "Read"}])
        with self.assertRaisesRegex(InfrastructureError, "denied by policy"):
            from test_runtime import claude_student

            runtime.target_call(
                claude_student("denied"), "P", self.root / "student", self.workspace / "src"
            )

    def test_a_403_is_waited_out_but_400_404_422_are_the_providers_refusal(self):
        """An API error result with status 403 (the CLI exits 1): the proposer call is tried
        again in its folder within the window, and the run pauses if it lasts. 400, 404 and 422
        are the provider's refusal: the call fails at once, no retry, no pause."""
        from test_runtime import fast_retries

        fast_retries(self, delays=(0,), window=900)
        counter = self.workspace / "fake-failures.txt"
        with contextlib.redirect_stderr(io.StringIO()) as log:
            answer = self.call(claude_proposer("ok", "--fake-status=403"), name="forbidden")
        self.assertEqual(answer, "Fake proposal complete")
        self.assertTrue((self.root / "forbidden" / "failed-01" / "error.json").is_file())
        self.assertIn("Waiting: the proposer call", log.getvalue())
        self.assertNotIn("refused", log.getvalue())
        counter.unlink()
        fast_retries(self, delays=(0.1,), window=0.25)
        lasting = claude_proposer("ok", "--fake-status=403", "--fake-failures=99")
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaises(runtime.Interruption) as raised,
        ):
            self.call(lasting, name="lasting")
        self.assertEqual(raised.exception.kind, "outage")
        # Its reason names the 403 (the CLI's exit code alone says nothing).
        self.assertIn("(the provider answered HTTP 403: API Error: 403", raised.exception.detail)
        runtime.INTERRUPT.clear()
        # A 403 that says the CLI is signed out (its OAuth token was revoked): only signing in
        # again helps, so the run pauses at once with the CLI's words, nothing tried again.
        fast_retries(self, delays=(0,), window=900)
        signed_out = claude_proposer("ok", "--fake-signed-out")
        with self.assertRaises(runtime.Interruption) as raised:
            self.call(signed_out, name="signed-out")
        self.assertEqual(raised.exception.kind, "usage_limit")
        self.assertTrue(
            raised.exception.detail.startswith(
                "the CLI is signed out: Failed to authenticate: OAuth token revoked. Please log in"
            ),
            raised.exception.detail,
        )
        self.assertEqual(list((self.root / "signed-out").glob("failed-*")), [])
        self.assertEqual(runtime.INTERRUPT.reason()["kind"], "usage_limit")
        for status in (400, 404, 422):
            with self.subTest(status=status):
                fast_retries(self, delays=(0,), window=900)
                counter.unlink(missing_ok=True)
                model = claude_proposer("ok", f"--fake-status={status}")
                with self.assertRaisesRegex(InfrastructureError, "the provider refused"):
                    self.call(model, name=f"refused-{status}")
                self.assertEqual(list((self.root / f"refused-{status}").glob("failed-*")), [])
                self.assertFalse(runtime.INTERRUPT.is_set())

    def test_real_failures_still_fail(self):
        for mode, message in (
            ("failed", "did not complete"),
            ("missing_result", "did not complete"),
            ("mcp", "MCP servers"),
            ("malformed", "Malformed|JSON"),
        ):
            with self.subTest(mode=mode), self.assertRaisesRegex(InfrastructureError, message):
                self.call(claude_proposer(mode), name=f"fail-{mode}")
        # A CLI that exits non-zero is waited out (pause, never kill) until it is cancelled.
        cancel = threading.Event()
        threading.Timer(1.0, cancel.set).start()
        with (
            patch.object(runtime, "RETRY_DELAYS", (0.2,)),
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(InfrastructureError, "Evaluation cancelled"),
        ):
            self.call(claude_proposer("exit"), name="fail-exit", cancel_event=cancel)
        self.assertTrue((self.root / "fail-exit" / "failed-01" / "error.json").is_file())

    def test_trajectory_files_are_those_of_a_student_call(self):
        model = {**claude_proposer("tools"), "web_search": "live"}
        self.call(model, name="files", access=self.access(network=True))
        directory = self.root / "files"
        for name in (
            "prompt.txt",
            "request.json",
            "stdout.jsonl",
            "usage.json",
            "response.txt",
            "reasoning.json",
            "reasoning.md",
            "launch.json",
            "process.json",
        ):
            self.assertTrue((directory / name).is_file(), name)
        self.assertEqual(runtime.read_json(directory / "reasoning.json")["backend"], "claude")
        self.assertEqual((self.workspace / "rationale.md").read_text(), "Fake rationale")
        self.assertTrue((self.workspace / "src" / "harness.py").is_file())


class ResearchEventTests(unittest.TestCase):
    def test_web_events_from_a_claude_stream(self):
        stream = [
            {
                "type": "assistant",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "WebSearch",
                            "id": "t1",
                            "input": {"query": "q"},
                        },
                        {"type": "tool_use", "name": "Read", "id": "t2", "input": {}},
                    ]
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {"type": "tool_result", "tool_use_id": "t1", "content": "hits " * 1000},
                    ]
                },
            },
            {
                "type": "assistant",
                "parent_tool_use_id": "agent",
                "message": {
                    "content": [
                        {
                            "type": "tool_use",
                            "name": "WebFetch",
                            "id": "t3",
                            "input": {"url": "https://a.org"},
                        },
                    ]
                },
            },
            {
                "type": "user",
                "message": {
                    "content": [
                        {
                            "type": "tool_result",
                            "tool_use_id": "t3",
                            "content": [{"type": "text", "text": "page"}],
                        },
                    ]
                },
            },
            {"type": "stream_event", "event": {"type": "content_block_start"}},
            {"type": "item.completed", "item": {"id": "w1", "type": "web_search"}},
            {"type": "assistant", "message": {"content": "not a list"}},
        ]
        entries = [{"line": n, "record": record} for n, record in enumerate(stream, 1)]
        events = research.web_events(entries)
        records = [entry["record"] for entry in events.values()]
        self.assertEqual([r.get("tool") for r in records], ["WebSearch", "WebFetch", None])
        self.assertEqual(records[0]["type"], "web_search")
        self.assertEqual(records[0]["input"], {"query": "q"})
        self.assertFalse(records[0]["sub_agent"])
        self.assertEqual(len(records[0]["result"]), research.RESULT_CLIP)
        self.assertEqual(records[1]["type"], "web_fetch")
        self.assertTrue(records[1]["sub_agent"])
        self.assertEqual(records[1]["result"], "page")
        self.assertEqual(records[2]["item"]["type"], "web_search")  # a Codex item still counts

    def test_hosted_search_and_repeated_snapshots(self):
        def message(line, block, **extra):
            return {
                "line": line,
                "record": {"type": "assistant", **extra, "message": {"content": [block]}},
            }

        stream = [
            message(3, {"type": "server_tool_use", "name": "web_search", "id": "s1", "input": {}}),
            # The same call again (a repeated snapshot) with its input filled in.
            message(
                9,
                {
                    "type": "server_tool_use",
                    "name": "web_search",
                    "id": "s1",
                    "input": {"query": "q"},
                },
            ),
            {
                "line": 10,
                "record": {
                    "type": "user",
                    "message": {
                        "content": [
                            {"type": "web_search_tool_result", "tool_use_id": "s1", "content": "r"}
                        ]
                    },
                },
            },
        ]
        events = research.web_events(stream)
        self.assertEqual(list(events), ["s1"])
        self.assertEqual(events["s1"]["line"], 3)  # the first line seen
        self.assertEqual(events["s1"]["record"]["input"], {"query": "q"})
        self.assertEqual(events["s1"]["record"]["type"], "web_search")
        self.assertEqual(events["s1"]["record"]["result"], "r")


class SearchTests(unittest.TestCase):
    """The whole loop with the stand-in Claude proposer, nothing replaced but the judge."""

    setUp = test_baseline.BaselineTests.setUp
    file = test_baseline.BaselineTests.file
    candidate = test_baseline.BaselineTests.candidate
    search = test_baseline.BaselineTests.search

    def config(self, proposer=None):
        config = test_baseline.BaselineTests.config(self)
        config["proposer"] = proposer or claude_proposer()
        return config

    def judged(self):
        return patch.object(run, "judge_proof", return_value=review(1))

    def test_two_rounds_resume_and_the_files_of_a_proposal(self):
        config = self.config()
        with self.judged():
            best = self.search(config)
            rounds = runtime.read_json(self.root / "run" / "rounds.json")
            self.assertEqual([r["status"] for r in rounds], ["complete", "complete"])
            self.assertTrue(best.is_file())
            self.search(config, resume=True)  # nothing left to do; the identity still matches
        for iteration in (1, 2):
            attempt = self.candidate(iteration) / "proposal-001"
            for name in (
                "prompt.txt",
                "request.json",
                "stdout.jsonl",
                "usage.json",
                "response.txt",
                "reasoning.md",
            ):
                self.assertTrue((attempt / name).is_file(), f"{attempt}/{name}")
            request = runtime.read_json(attempt / "request.json")
            self.assertEqual((request["role"], request["backend"]), ("proposer", "claude"))
            self.assertEqual(request["model"]["model"], "claude-opus-5-5")
            self.assertFalse((attempt / "error.json").exists())
            self.assertEqual(
                (self.candidate(iteration) / "rationale.md").read_text(), "Fake rationale"
            )
            usage = runtime.usage_of(attempt)
            self.assertEqual((usage["backend"], usage["reported_cost_usd"]), ("claude", 0.0321))
            self.assertEqual(usage["input"], 2400)
        prompt = (self.candidate(1) / "proposal-001" / "prompt.txt").read_text()
        self.assertFalse(prompt.startswith("ultracode"))
        self.assertNotIn("Ultracode is on", prompt)
        # The workspace the proposer left is the one the controller read the harness from.
        self.assertEqual(
            (self.candidate(2) / "src" / "harness.py").read_text(),
            "def solve(problem, llm):\n    draft = llm(problem)\n    return llm(draft)\n",
        )

    def test_failed_proposal_is_retried_on_resume(self):
        config = self.config()
        config["search"]["iterations"] = 1
        with (
            patch.object(run, "claude_call", side_effect=InfrastructureError("offline")),
            patch.object(run, "judge_proof") as judged,
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(InfrastructureError, "Proposal failed"),
        ):
            self.search(config)
        judged.assert_not_called()
        candidate = self.candidate(1)
        self.assertFalse((candidate / "src").exists())
        self.assertFalse((candidate / "result.json").exists())
        self.assertIn(
            "offline", runtime.read_json(candidate / "proposal-001" / "error.json")["error"]
        )
        with self.judged():
            self.assertTrue(self.search(config, resume=True).is_file())
        # The retry is a new proposal folder, run by the real (stand-in) Claude call.
        retry = candidate / "proposal-002"
        self.assertEqual(runtime.read_json(retry / "request.json")["role"], "proposer")
        self.assertTrue((candidate / "src" / "harness.py").is_file())

    def test_a_proposal_that_writes_no_harness_fails_unscored(self):
        config = self.config(claude_proposer("missing"))
        with (
            contextlib.redirect_stderr(io.StringIO()),
            self.assertRaisesRegex(InfrastructureError, "Proposal failed"),
        ):
            self.search(config)
        error = runtime.read_json(self.candidate(1) / "proposal-001" / "error.json")
        self.assertIn("did not create harness.py", error["error"])
        self.assertFalse((self.candidate(1) / "result.json").exists())

    def test_ultracode_prompt_starts_with_the_keyword(self):
        config = self.config({**claude_proposer("subagent", ultracode=True), "web_search": "live"})
        config["search"]["iterations"] = 1
        with self.judged():
            self.search(config)
        attempt = self.candidate(1) / "proposal-001"
        prompt = (attempt / "prompt.txt").read_text()
        self.assertEqual(prompt.splitlines()[0], "ultracode")
        self.assertEqual(prompt.splitlines()[1], "")
        self.assertIn("Ultracode is on", prompt)
        instructions = (ROOT / "prompts" / "proposer.md").read_text()
        self.assertEqual(
            prompt[len("ultracode\n\n") :].split("Ultracode is on")[0][:200], instructions[:200]
        )
        request = runtime.read_json(attempt / "request.json")
        self.assertTrue(request["ultracode"])
        self.assertIn("Workflow", request["tools"])
        launch = runtime.read_json(attempt / "launch.json")
        self.assertIn("--forward-subagent-text", launch["command"])

    def test_research_reports_web_events_from_the_claude_stream(self):
        config = self.config({**claude_proposer("tools"), "web_search": "live", "network": True})
        config["proposer"]["papers_dir"] = str(self.root / "papers")
        with self.judged():
            self.search(config)
            self.search(config, resume=True)
        report = runtime.read_json(self.root / "run" / "research_sources.json")
        self.assertEqual(len(report["proposals"]), 2)
        first = report["proposals"][0]
        self.assertEqual(first["reported_sources"][0]["record"]["access"], "read")
        self.assertEqual(
            sorted(e["record"]["tool"] for e in first["web_events"]), ["WebFetch", "WebSearch"]
        )
        fetched = next(e for e in first["web_events"] if e["record"]["tool"] == "WebFetch")
        self.assertEqual(fetched["record"]["result"], "fake page")
        text = (self.root / "run" / "research_sources.txt").read_text()
        self.assertIn('"tool": "WebSearch"', text)
        prompt = (self.candidate(1) / "proposal-001" / "prompt.txt").read_text()
        self.assertIn("Shell network access: on.", prompt)
        request = runtime.read_json(self.candidate(1) / "proposal-001" / "request.json")
        self.assertIn("WebFetch", request["tools"])
        self.assertEqual(request["access"]["requested"]["write"], [])
        self.assertIn(str(self.root / "papers"), request["access"]["requested"]["read"])

    def test_search_sandbox_flag_does_not_change_the_claude_settings(self):
        seen = []

        def fake(model, prompt, directory, workspace, **kwargs):
            seen.append(kwargs)
            (workspace / "src" / "harness.py").write_text(
                "def solve(problem, llm):\n    return 'x'\n"
            )
            return "done"

        for sandbox in (True, False):
            config = self.config()
            config["search"]["sandbox"] = sandbox
            workspace = self.root / f"workspace-{sandbox}"
            (workspace / "src").mkdir(parents=True)
            candidate = self.root / f"candidate-{sandbox}"
            candidate.mkdir()
            with patch.object(run, "claude_call", side_effect=fake):
                run.propose(config, candidate, workspace, "instructions")
        self.assertEqual(len(seen), 2)
        self.assertEqual(seen[0].keys(), seen[1].keys())
        self.assertNotIn("sandbox", seen[0])
        self.assertEqual(seen[0]["role"], "proposer")
        # The folders next to the run folder differ between the two calls here (this test makes
        # more of them); the controller's own entries must not.
        controller = [[p for p in kw["deny_read"] if run.ROOT in p.parents] for kw in seen]
        self.assertEqual(controller[0], controller[1])
        self.assertEqual(seen[0]["access"], seen[1]["access"])
        self.assertFalse(seen[0]["ultracode"])

    def test_preflight_checks_the_claude_proposer(self):
        config = self.config()
        config["search"]["sandbox"] = False
        run.check_commands(config, ("proposer",))
        config["proposer"]["command"] = ["definitely-not-installed-claude"]
        with self.assertRaisesRegex(ValueError, "Executable not found for proposer"):
            run.check_commands(config, ("proposer",))
        config["proposer"] = {**claude_proposer(), "model": "gpt-6-astra"}
        with self.assertRaisesRegex(ValueError, "proposer.model"):
            run.check_commands(config, ("proposer",))
        config["proposer"] = {**claude_proposer(), "effort": ""}
        with self.assertRaisesRegex(ValueError, "proposer.effort"):
            run.check_commands(config, ("proposer",))


class ShippedWorkflowTests(Layout):
    def test_the_shipped_defaults_build_the_expected_call(self):
        config = run.load_config(ROOT / "workflows" / "workflow.yaml")
        config["proposer"]["papers_dir"] = str(self.papers)  # keep the real library untouched
        proposer = config["proposer"]
        got = self.intercept(
            proposer,
            access=run.proposer_access(config),
            deny_read=run.proposer_hidden(config),
            ultracode=proposer["ultracode"],
        )
        command, settings = got["command"], got["settings"]
        self.assertEqual(option(command, "--model"), "claude-opus-5-5")
        self.assertEqual(option(command, "--effort"), "max")
        for tool in ("Bash", "WebSearch", "WebFetch", "Agent", "Workflow"):
            self.assertIn(tool, got["tools"])
        deny = settings["permissions"]["deny"]
        self.assertIn(f"Read(/{ROOT / 'judge'}/**)", deny)
        self.assertIn(f"Edit(/{ROOT / 'memory'}/**)", deny)
        self.assertNotIn(f"Read(/{ROOT / 'memory'}/**)", deny)
        if (ROOT / "memory").is_dir():
            self.assertIn(str(ROOT / "memory"), self.add_dirs(command))
        self.assertIn(str(self.papers), self.add_dirs(command))
        self.assertIn(f"Edit(/{self.papers}/**)", deny)
        self.assertEqual(settings["sandbox"]["filesystem"]["allowWrite"], [])

    def test_the_papers_library_is_read_only_for_either_proposer(self):
        """Start research fills papers/ (index.md and the papers); the proposer only reads it."""
        config = run.load_config(ROOT / "workflows" / "workflow.yaml")
        config["proposer"]["papers_dir"] = str(self.papers)  # keep the real library untouched
        access = run.proposer_access(config)
        self.assertEqual(access.write, ())
        self.assertIn(str(self.papers), access.describe()["read"])
        # Claude Code: no Edit or Write in papers (permission rules and the Bash sandbox); its
        # file tools may still open the folder to read.
        got = self.intercept(access=access)
        deny = got["settings"]["permissions"]["deny"]
        filesystem = got["settings"]["sandbox"]["filesystem"]
        self.assertIn(f"Edit(/{self.papers})", deny)
        self.assertIn(f"Edit(/{self.papers}/**)", deny)
        self.assertNotIn(f"Read(/{self.papers}/**)", deny)
        self.assertIn(str(self.papers), filesystem["denyWrite"])
        self.assertEqual(filesystem["allowWrite"], [])
        self.assertIn(str(self.papers), self.add_dirs(got["command"]))
        # Codex, under its permission profile (search.sandbox on) or its own workspace-write mode
        # (off): papers is a read entry, and the workspace the only writable root.
        model = {
            "command": [sys.executable, "-B", "-c", "pass"],
            "model": "gpt-6.1-sol",
            "effort": "max",
            "timeout_seconds": 30,
            "web_search": "live",
        }

        def execute(command, directory, **kwargs):
            (directory / "stdout.jsonl").write_text("")
            raise InfrastructureError("not run")

        for sandbox in (True, False):
            with self.subTest(sandbox=sandbox):
                call = self.root / f"codex-{sandbox}"
                with (
                    patch.object(runtime, "execute", side_effect=execute),
                    self.assertRaises(InfrastructureError),
                ):
                    runtime.codex_call(
                        model,
                        "P",
                        call,
                        self.workspace,
                        role="proposer",
                        access=access,
                        sandbox=sandbox,
                    )
                request = runtime.read_json(call / "request.json")
                sent = request["access"]
                self.assertEqual(sent["requested"]["write"], [])
                if sandbox:
                    table = sent["filesystem"]
                    self.assertEqual(table[str(self.papers)], "read")
                    modes = {mode for path, mode in table.items() if not path.startswith(":")}
                    self.assertEqual(modes, {"read"})
                else:
                    self.assertEqual(sent["writable_roots"], [str(self.workspace)])
                    self.assertNotIn(
                        "sandbox_workspace_write.writable_roots", request["requested_overrides"]
                    )


if __name__ == "__main__":
    unittest.main()
