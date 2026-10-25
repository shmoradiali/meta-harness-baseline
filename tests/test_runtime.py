"""runtime.py: Codex calls per session, event tolerance, usage and cost, harness episodes, the
runner settings (configure) and the golden argv of every call path.

Offline: every model call goes to tests/fake_codex.py or tests/fake_claude.py. Episodes use the real
`codex sandbox` when codex is on PATH (no model call) and run unsandboxed otherwise. The helpers
at the top (Folder, codex_student, claude_student, fast_retries, ...) are shared by other suites.
"""

import _thread
import ast
import contextlib
import hashlib
import io
import json
import os
import shutil
import signal
import sys
import tempfile
import textwrap
import threading
import time
import tomllib
import unittest
from pathlib import Path
from unittest.mock import patch

import goal
import runtime

HERE = Path(__file__).resolve().parent
FAKE_CODEX = HERE / "fake_codex.py"
FAKE_CLAUDE = HERE / "fake_claude.py"
PRICES = {
    "price_input": 10.0,
    "price_cached_input": 1.0,
    "price_cache_write": 12.5,
    "price_output": 50.0,
}
CLAUDE_PRICES = {**PRICES, "price_cached_input": 0.25}
CODEX_COST = 0.02005  # fake_codex.USAGE at PRICES
CLAUDE_COST = 0.0321  # fake_claude.COST, reported by the (fake) CLI
CLAUDE_TOKEN_COST = 0.02525  # fake_claude.USAGE at CLAUDE_PRICES
# The goal session texts of the shipped workflow files (the step solver's goal_session and
# runner.goal_sessions): v1's texts, which runs/tcs round 1 was run with.
GOAL_TEXTS = goal.GoalTexts(
    objective_max_chars=3900,
    long_prompt_objective=(
        "Complete the task described in the first message of this thread. When it is complete, "
        "mark the goal complete and give the full result as the final message of that same turn."
    ),
    resume=(
        "This session was interrupted and resumed. Continue working toward the goal; "
        "your files are in the working folder."
    ),
    resume_long_prompt=(
        "This session was interrupted and resumed. Continue working toward the goal; "
        "your files are in the working folder.\n\n{prompt}"
    ),
    continue_text="Continue working toward the goal. Do not stop until the solution is complete.",
    idle_restart_seconds=120,
)


def codex_student(mode="ok", *extra, name="fake-codex"):
    """An offline Codex base model (tests/fake_codex.py with --fake-mode=mode and `extra`)."""
    return {
        "backend": "codex",
        "command": [sys.executable, "-B", str(FAKE_CODEX), f"--fake-mode={mode}", *extra],
        "model": name,
        "effort": "max",
        "reasoning_summary": "auto",
        "timeout_seconds": 20,
        "windows_sandbox": "unelevated",
        "tools": True,
        "web_search": "live",
        "compact_tokens": 150000,
        **PRICES,
    }


def claude_student(mode="ok", *extra, name="fake-claude"):
    """An offline Claude Code base model (tests/fake_claude.py)."""
    return {
        "backend": "claude",
        "command": [sys.executable, "-B", str(FAKE_CLAUDE), f"--fake-mode={mode}", *extra],
        "model": name,
        "effort": "max",
        "reasoning_summary": "auto",
        "timeout_seconds": 20,
        "tools": True,
        "shell": False,
        "web_search": "live",
        **CLAUDE_PRICES,
    }


def base_session(work, **changes):
    """The Session of a base model call in the working folder `work`, as an episode builds it."""
    fields = {"kind": "base_model", "model_name": "base model"}
    fields["access"] = runtime.Access(write=(Path(work),))
    return runtime.Session(**{**fields, **changes})


def ask_session(name="judge", **changes):
    """The Session of a call of an ask step to the models entry `name` (profile mh_<name>)."""
    fields = {"kind": "ask", "step": f"rounds/01/{name}", "model_name": name}
    fields["profile"] = f"mh_{name}"
    return runtime.Session(**{**fields, **changes})


def warnings_of(call):
    """A call's warnings.json."""
    return runtime.read_json(Path(call) / "warnings.json")


def overrides(command):
    """The -c settings of a command line, parsed as TOML values."""
    values = {}
    for index, argument in enumerate(command[:-1]):
        if argument == "-c":
            key, _, value = command[index + 1].partition("=")
            values[key] = tomllib.loads(f"value = {value}")["value"]
    return values


def alive(pid):
    try:
        os.kill(pid, 0)  # Signal 0 only checks that the process exists.
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def gone(pids, seconds=5):
    """Whether every pid has exited (killed grandchildren are reaped by init shortly after)."""
    deadline = time.monotonic() + seconds
    while any(alive(pid) for pid in pids) and time.monotonic() < deadline:
        time.sleep(0.05)
    return not any(alive(pid) for pid in pids)


def fast_retries(case, delays=(0, 0), window=None):
    """Retries without their real waits (runtime.RETRY_DELAYS) for one test (`window`: another
    runtime.TRANSIENT_WINDOW_SECONDS), no run folder for waiting.json left configured by another
    test, and no pause left requested (runtime.INTERRUPT) by another one."""
    patcher = patch.object(runtime, "RETRY_DELAYS", delays)
    patcher.start()
    case.addCleanup(patcher.stop)
    if window is not None:
        patcher = patch.object(runtime, "TRANSIENT_WINDOW_SECONDS", window)
        patcher.start()
        case.addCleanup(patcher.stop)
    runtime.WAITS.configure(None)
    runtime.INTERRUPT.clear()
    case.addCleanup(runtime.INTERRUPT.clear)


def caught_warnings(case):
    """What runtime.WARN receives during one test: a list of (text, where)."""
    seen = []
    patcher = patch.object(runtime, "WARN", lambda text, where: seen.append((text, where)))
    patcher.start()
    case.addCleanup(patcher.stop)
    return seen


class Folder(unittest.TestCase):
    """A fresh temporary folder per test, and a helper that runs one harness episode."""

    def setUp(self):
        fast_retries(self)
        temporary = tempfile.TemporaryDirectory(prefix="mh-runtime-test-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.records = self.root / "records"
        self.records.mkdir()

    def file(self, name, text):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def harness(self, source, students=None, *, problem="Prove that 1 + 1 = 2.", **settings):
        """One episode of `source` with these base models (default: one fake Codex), the limits
        of LIMITS changed by `settings`, and the shipped goal texts (GOAL_TEXTS)."""
        # (max_calls is a key of v1's limits: given, it is passed on and runtime ignores it.)
        options = {
            key: settings.pop(key) for key in list(settings) if key not in (*LIMITS, "max_calls")
        }
        options.setdefault("goal_texts", GOAL_TEXTS)
        source = self.file("bundle/harness.py", textwrap.dedent(source))
        return runtime.run_harness(
            source,
            problem,
            students or [codex_student()],
            {**LIMITS, **settings},
            self.root / options.pop("name", "solver-001"),
            sandbox_root=self.root / "sandbox",
            **options,
        )

    def solver(self, *parts, name="solver-001"):
        return self.root.joinpath(name, *parts)

    def recorded(self):
        """The fake CLI processes' records (pid, child, start, end); partial writes are skipped."""
        records = []
        for path in self.records.glob("*.json"):
            try:
                records.append(json.loads(path.read_text()))
            except ValueError:
                pass
        return records

    def when_started(self, count, action):
        """Run action once count recorded fake processes have started their child process."""

        def wait():
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if sum("child" in record for record in self.recorded()) >= count:
                    break
                time.sleep(0.05)
            action()

        thread = threading.Thread(target=wait, daemon=True)
        thread.start()
        return thread


LIMITS = {
    "problem_timeout_seconds": 60,
    "problem_token_limit": 0,
    "max_parallel_calls": 2,
    "cap_grace_seconds": 0,  # a codex-cli-v1 run's grace at its token cap: none
}


class CodexCallTests(Folder):
    def setUp(self):
        super().setUp()
        self.work = self.root / "work"
        self.work.mkdir()

    def call(self, model, name="call", session=None, **options):
        session = session or base_session(self.work)
        reply = runtime.codex_once(
            model, "Fake task", self.root / name, self.work, session, **options
        )
        return reply["text"]

    def command(self, name="call"):
        return runtime.read_json(self.root / name / "launch.json")["command"]

    def test_profile_flags_per_session(self):
        memory, answers, papers = self.root / "memory", self.root / "answers", self.root / "papers"
        memory.mkdir()
        answers.mkdir()
        schema = self.file("schema.json", '{"type": "object"}')
        cases = {
            "base_model": base_session(self.work),
            "proposer": ask_session(
                "proposer",
                tools=True,
                access=runtime.Access(read=(memory, answers), write=(papers,), network=True),
            ),
            "judge": ask_session("judge", schema=schema),
        }
        for name, session in cases.items():
            with self.subTest(session=name):
                self.call(codex_student(), name, session)
                # A base model's profile is mh_base_model; an ask session's mh_<model name>.
                command = self.command(name)
                profile = "mh_base_model" if name == "base_model" else f"mh_{name}"
                values = overrides(command)
                for flag in ("--ignore-user-config", "--ignore-rules", "--json"):
                    self.assertIn(flag, command)
                self.assertNotIn("--ephemeral", command)  # every call keeps its thread
                self.assertIn("--skip-git-repo-check", command)
                self.assertEqual(command[command.index("--color") + 1], "never")
                self.assertEqual(command[command.index("--model") + 1], "fake-codex")
                self.assertEqual(command[command.index("--cd") + 1], str(self.work))
                self.assertEqual(command[-1], "-")
                self.assertNotIn("--sandbox", command)
                self.assertNotIn("resume", command)
                for key, value in runtime.CODEX_TRIMS.items():
                    self.assertEqual(values[key], value, key)
                self.assertFalse(values["agents.enabled"])
                self.assertEqual(values["personality"], "none")
                self.assertFalse(values["tools.update_plan.enabled"])
                self.assertEqual(values["approval_policy"], "never")
                self.assertEqual(values["model_reasoning_effort"], "max")
                self.assertEqual(values["model_reasoning_summary"], "auto")
                self.assertEqual(values["model_auto_compact_token_limit"], 150000)
                self.assertEqual(values["web_search"], "live")
                self.assertEqual(values["features.shell_tool"], name != "judge")
                # An ask session with a shell: no *KEY*, *SECRET* or *TOKEN* variable reaches it.
                self.assertEqual(values.get("shell_environment_policy.ignore_default_excludes"),
                                 False if name == "proposer" else None)
                self.assertEqual(values["default_permissions"], profile)
                table = values[f"permissions.{profile}.filesystem"]
                self.assertEqual(table[":minimal"], "read")
                workspace = "read" if name == "judge" else "write"
                self.assertEqual(table[":workspace_roots"], {".": workspace})
                for path in session.access.read:
                    self.assertEqual(table[str(runtime.real(path))], "read")
                for path in session.access.write:
                    self.assertEqual(table[str(runtime.real(path))], "write")
                    self.assertTrue(path.is_dir())  # Write folders are created.
                self.assertEqual(table[str(runtime.real(sys.base_prefix))], "read")
                for root in runtime.TOOL_ROOTS:
                    if Path(root).exists():
                        self.assertEqual(table[str(runtime.real(root))], "read")
                self.assertEqual(
                    values.get(f"permissions.{profile}.network"),
                    {"enabled": True} if name == "proposer" else None,
                )
                self.assertNotIn("sandbox_workspace_write.network_access", values)
                request = runtime.read_json(self.root / name / "request.json")
                self.assertEqual(request["kind"], session.kind)
                self.assertEqual(
                    (request["model_name"], request["step"]), (session.model_name, session.step)
                )
                self.assertNotIn("role", request)
                self.assertEqual(request["backend"], "codex")
                self.assertEqual(request["access"]["sandbox"], "permission_profile")
                self.assertEqual(request["access"]["profile"], profile)
                self.assertEqual(request["access"]["filesystem"], table)
                self.assertEqual(request["access"]["network"], name == "proposer")
                self.assertEqual(request["session"], {"id": None, "resume": False, "kept": True,
                                                      "resumed_from": None, "replaces": None,
                                                      "restored": None})
        judge = self.command("judge")
        self.assertEqual(judge[judge.index("--output-schema") + 1], str(schema))
        # Only an ask step with resume_session: false keeps no thread.
        self.call(codex_student(), "not-kept", ask_session("judge", keep=False))
        self.assertIn("--ephemeral", self.command("not-kept"))
        request = runtime.read_json(self.root / "not-kept" / "request.json")
        self.assertIs(request["session"]["kept"], False)

    def test_permission_paths_are_real_quoted_and_missing_reads_skipped(self):
        odd = self.root / 'odd "dir" \\ é'
        odd.mkdir()
        link = self.root / "link"
        link.symlink_to(odd)
        access = runtime.Access(read=(link, self.root / "missing"), write=(self.root / "new",))
        self.call(codex_student(), session=base_session(self.work, access=access))
        table = overrides(self.command())["permissions.mh_base_model.filesystem"]
        self.assertEqual(table[str(odd)], "read")
        self.assertNotIn(str(link), table)
        self.assertNotIn(str(self.root / "missing"), table)
        self.assertEqual(table[str(self.root / "new")], "write")

    def test_disabled_paths_grant_nothing_and_relative_paths_are_refused(self):
        access = runtime.Access(read=("", Path("")), write=("",))
        self.call(codex_student(), session=base_session(self.work, access=access))
        table = overrides(self.command())["permissions.mh_base_model.filesystem"]
        self.assertNotIn(str(Path.cwd()), table)
        self.assertNotIn(str(runtime.ROOT), table)
        with self.assertRaisesRegex(ValueError, "absolute"):
            relative = base_session(self.work, access=runtime.Access(read=("memory",)))
            self.call(codex_student(), "relative", relative)

    def test_codex_install_folders_are_readable(self):
        # A PATH entry that links into a package through another link, like ~/.local/bin/codex.
        package = self.root / "packages" / "releases" / "1.0" / "bin"
        package.mkdir(parents=True)
        binary = package / "codex"
        binary.write_text("#!/bin/sh\n")
        binary.chmod(0o755)
        (self.root / "packages" / "current").symlink_to(self.root / "packages" / "releases" / "1.0")
        bin_folder = self.root / "bin"
        bin_folder.mkdir()
        (bin_folder / "codex").symlink_to(self.root / "packages" / "current" / "bin" / "codex")
        roots = runtime.codex_roots(str(bin_folder / "codex"))
        self.assertEqual(
            roots,
            [bin_folder, self.root / "packages", self.root / "packages" / "releases" / "1.0"],
        )
        self.assertEqual(runtime.codex_roots("no-such-codex-command"), [])

    def test_legacy_flags_without_a_profile(self):
        papers = self.root / "papers"
        cases = (
            ("base_model", base_session(self.work), "workspace-write", False),
            (
                "proposer",
                ask_session(
                    "proposer", tools=True, access=runtime.Access(write=(papers,), network=True)
                ),
                "workspace-write",
                True,
            ),
            ("judge", ask_session("judge"), "read-only", False),
        )
        for name, session, mode, network in cases:
            with self.subTest(session=name):
                self.call(codex_student(), name, session, sandbox=False)
                command = self.command(name)
                values = overrides(command)
                self.assertEqual(command[command.index("--sandbox") + 1], mode)
                self.assertEqual(values["sandbox_workspace_write.network_access"], network)
                self.assertFalse(any(key.startswith("permissions.") for key in values))
                self.assertNotIn("default_permissions", values)
                request = runtime.read_json(self.root / name / "request.json")
                self.assertEqual(request["access"]["sandbox"], mode)
        proposer = overrides(self.command("proposer"))
        self.assertEqual(proposer["sandbox_workspace_write.writable_roots"], [str(papers)])

    def test_an_api_key_model_gets_its_provider_and_the_key_only_at_launch(self):
        # models.<name>.api_key (2026-10-16): the provider on the command line, the key in the
        # CLI's environment only (never request.json, launch.json or the command), the shell's
        # *KEY* variables left out whatever runner.codex_settings says; shell_env and TMPPREFIX.
        key = self.file("api-key", "cp-test-api-secret\n")
        model = {**codex_student("ok", "--fake-env"), "api_key": f"file:{key}",
                 "api_url": "https://proxy.example", "api_header": "mbk-test-source",
                 "shell_env": {"CPLUS_INCLUDE_PATH": "/sdk/c++/v1"},
                 "env": {"CODEX_HOME": str(self.root / "no-codex-home")}}  # no catalog: hermetic
        temp = self.root / "judge-temp"
        own = {**runtime.CODEX_TRIMS, "shell_environment_policy.ignore_default_excludes": True}
        with patch.object(runtime, "CODEX_TRIMS", own):
            self.call(model, "judge", ask_session("judge", tools=True,
                                                  access=runtime.Access(temp=temp)))
        values = overrides(self.command("judge"))
        self.assertEqual(values["model_provider"], "mh_api")
        self.assertEqual(values["model_providers.mh_api"], {
            "name": "API key", "base_url": "https://proxy.example/v1",
            "env_key": "MH_CODEX_API_KEY", "wire_api": "responses",
            "supports_standalone_web_search": True,
            "http_headers": {"X-CLIProxy-Source": "mbk-test-source"}})
        self.assertIs(values["shell_environment_policy.ignore_default_excludes"], False)
        seen = json.loads((self.work / "fake-env.json").read_text())
        self.assertEqual(seen["MH_CODEX_API_KEY"], "cp-test-api-secret")
        self.assertEqual(seen["CPLUS_INCLUDE_PATH"], "/sdk/c++/v1")
        self.assertTrue(seen["TMPPREFIX"].endswith("/zsh"))
        self.assertEqual(Path(seen["TMPPREFIX"]).parent, Path(seen["TMPDIR"]))
        launch = runtime.read_json(self.root / "judge" / "launch.json")
        self.assertEqual(launch["route"]["provider"], "mh_api")
        self.assertEqual(launch["route"]["openai_base_url"], "https://proxy.example/v1")
        for path in (self.root / "judge").rglob("*"):
            if path.is_file():
                self.assertNotIn("cp-test-api-secret", path.read_text(errors="replace"), path)
        request = runtime.read_json(self.root / "judge" / "request.json")
        self.assertEqual(request["model"]["api_key"], "<private>")

    def test_an_api_key_models_scrub_comes_after_a_table_of_runner_codex_settings(self):
        # runner.codex_settings may write the whole table (shell_environment_policy = {...}); a
        # later table replaces earlier dotted keys, so the API route's scrub is set after it.
        key = self.file("api-key", "cp-test-api-secret\n")
        model = {**codex_student(), "api_key": f"file:{key}"}
        table = {**runtime.CODEX_TRIMS, "shell_environment_policy": {"inherit": "all"}}
        with patch.object(runtime, "CODEX_TRIMS", table):
            self.call(model, "judge", ask_session("judge", tools=True))
        command = self.command("judge")
        values = [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == "-c"]
        self.assertLess(values.index('shell_environment_policy={"inherit"="all"}'),
                        values.index("shell_environment_policy.ignore_default_excludes=false"))

    def test_a_bad_api_key_blocks_the_call_before_the_cli_starts(self):
        model = {**codex_student(), "api_key": f"file:{self.root / 'no-such-key'}"}
        with self.assertRaisesRegex(runtime.PermanentError, "key file .* cannot be read"):
            self.call(model, "blocked", ask_session("judge"))
        self.assertFalse((self.root / "blocked" / "launch.json").exists())

    def test_runner_codex_settings_may_change_an_ask_shells_environment_policy(self):
        key = "shell_environment_policy.ignore_default_excludes"
        own = {**runtime.CODEX_TRIMS, key: True}
        with patch.object(runtime, "CODEX_TRIMS", own):
            self.call(codex_student(), "own", ask_session("researcher", tools=True))
        self.assertIs(overrides(self.command("own"))[key], True)
        # A whole table comes after the runner's default, so Codex takes the table.
        table = {**runtime.CODEX_TRIMS, "shell_environment_policy": {"inherit": "core"}}
        with patch.object(runtime, "CODEX_TRIMS", table):
            self.call(codex_student(), "table", ask_session("researcher", tools=True))
        command = self.command("table")
        values = [command[i + 1] for i, arg in enumerate(command[:-1]) if arg == "-c"]
        self.assertLess(values.index(f"{key}=false"),
                        values.index('shell_environment_policy={"inherit"="core"}'))

    def test_an_ask_session_follows_runner_sandbox(self):
        # runtime.SANDBOX is runner.sandbox (configure): an ask session's call without its own
        # `sandbox` takes it.
        with patch.object(runtime, "SANDBOX", False):
            self.call(codex_student(), "off", ask_session("judge"))
        self.assertIn("--sandbox", self.command("off"))
        self.call(codex_student(), "on", ask_session("judge"))
        self.assertNotIn("--sandbox", self.command("on"))

    def test_tools_off_compaction_off_and_effort(self):
        student = {**codex_student(), "tools": False, "compact_tokens": 0, "effort": "low"}
        self.call(student)
        values = overrides(self.command())
        self.assertFalse(values["features.shell_tool"])
        self.assertNotIn("model_auto_compact_token_limit", values)
        self.assertEqual(values["model_reasoning_effort"], "low")
        self.call(student, "legacy", sandbox=False)
        legacy = self.command("legacy")
        self.assertEqual(legacy[legacy.index("--sandbox") + 1], "read-only")

    def test_an_unknown_backend_fails_for_good(self):
        model = {**codex_student(), "backend": "llama"}
        with self.assertRaisesRegex(runtime.PermanentError, "Unknown backend") as caught:
            runtime.call_once(model, "P", self.root / "x", self.work, ask_session())
        self.assertFalse(runtime.retryable(caught.exception))
        with self.assertRaisesRegex(runtime.PermanentError, "Unknown backend"):
            runtime.base_call(model, "P", self.root / "y", self.work, base_session(self.work))

    def test_error_events_and_items_are_warnings_of_the_call_only(self):
        seen = caught_warnings(self)
        # Codex's notice that it reconnects by itself ("Reconnecting... 1/5 ...") is kept apart
        # (retries); an error item stays an error.
        for mode, key in (("error-event", "retries"), ("error-item", "errors")):
            with self.subTest(mode=mode):
                self.assertEqual(self.call(codex_student(mode), mode), "fake proof 1")
                (self.work / "counter.txt").unlink()
                warnings = runtime.read_json(self.root / mode / "warnings.json")
                self.assertEqual(list(warnings), [key])
                self.assertEqual(len(warnings[key]), 1)
                self.assertEqual(warnings[key][0]["type"], "error")
                self.assertFalse((self.root / mode / "error.json").exists())
        self.assertTrue(warnings_of(self.root / "error-event")["retries"][0]["message"].startswith(
            "Reconnecting"))
        # Neither is a cause for a warning of the flow.
        self.assertEqual(seen, [])

    def test_a_tool_the_session_was_not_given_is_a_warning_and_the_answer_is_used(self):
        """SPEC 7.2 row 60: Codex's unexpected tool items are warnings, for every session."""
        seen = caught_warnings(self)
        self.assertEqual(self.call(codex_student("todo"), "todo"), "fake proof 1")
        self.assertFalse((self.root / "todo" / "warnings.json").exists())
        self.assertEqual(self.call(codex_student("tools"), "base"), "fake proof 2")
        self.assertFalse((self.root / "base" / "warnings.json").exists())
        cases = (
            ("judge", codex_student("tools"), ask_session("judge"), "command_execution"),
            ("no-tools", {**codex_student("tools"), "tools": False}, None, "command_execution"),
            ("no-web", {**codex_student("tools"), "web_search": "disabled"}, None, "web_search"),
            ("collab", codex_student("collab"), None, "collab_tool_call"),
            ("mcp", codex_student("mcp"), None, "mcp_tool_call"),
        )
        for name, model, session, kind in cases:
            with self.subTest(name=name):
                self.assertTrue(self.call(model, name, session).startswith("fake proof"))
                warnings = runtime.read_json(self.root / name / "warnings.json")
                self.assertIn(kind, warnings["unexpected_tools"])
                self.assertFalse((self.root / name / "error.json").exists())
                where = {"source": "call", "where": str(self.root / name)}
                self.assertIn(where, [found for _, found in seen])
        self.assertTrue(all("unexpected_tools" in text for text, _ in seen))

    def test_failures_that_end_the_call(self):
        for mode, message in (
            ("failed", "did not complete"),
            ("no_completion", "did not complete"),
            ("exit", "exited 7"),
            ("malformed", "Malformed"),
        ):
            with self.subTest(mode=mode):
                with self.assertRaisesRegex(runtime.InfrastructureError, message):
                    self.call(codex_student(mode), mode)
                self.assertTrue((self.root / mode / "error.json").is_file())
                self.assertTrue((self.root / mode / "reasoning.json").is_file())

    def test_an_empty_final_message(self):
        """SPEC 7.2 row 61: a base model's call without a final message fails (the episode tries
        it again); an ask session's gives an empty answer, with a warning, and no stand-in text."""
        seen = caught_warnings(self)
        for mode in ("no_response", "empty_response"):
            with self.subTest(mode=mode):
                with self.assertRaisesRegex(runtime.InfrastructureError, "no final response"):
                    self.call(codex_student(mode), mode)
                self.assertTrue(runtime.retryable(self.raised(codex_student(mode), mode + "-2")))
                reply = runtime.codex_once(
                    codex_student(mode), "P", self.root / f"{mode}-ask", self.work, ask_session()
                )
                self.assertEqual(reply["text"], "")
                self.assertIs(reply["warnings"]["empty_final_response"], True)
        self.assertEqual(len(seen), 2)

    def raised(self, model, name):
        try:
            self.call(model, name)
        except runtime.InfrastructureError as error:
            return error
        self.fail("the call did not fail")

    def test_policy_denials_are_warnings_for_every_session(self):
        for name, session in (("base", None), ("judge", ask_session("judge"))):
            with self.subTest(session=name):
                with patch("sys.stderr"):
                    self.call(codex_student("policy"), name, session)
                warnings = runtime.read_json(self.root / name / "warnings.json")
                self.assertEqual(len(warnings["policy_denials"]), 1)

    def test_cancel_event_stops_a_running_call(self):
        cancel = threading.Event()
        self.when_started(1, cancel.set)
        started = time.monotonic()
        with self.assertRaisesRegex(runtime.InfrastructureError, "cancelled"):
            self.call(
                {**codex_student("hang", f"--fake-record={self.records}"), "timeout_seconds": 0},
                cancel_event=cancel,
            )
        self.assertLess(time.monotonic() - started, 10)
        (record,) = self.recorded()
        self.assertTrue(gone([record["pid"], record["child"]]))

    def test_a_kept_session_reports_its_thread_and_can_be_resumed(self):
        heard = []
        kept = ask_session("researcher", tools=True, keep=True)
        reply = runtime.codex_once(
            codex_student(), "first", self.root / "kept", self.work, kept, on_session=heard.append
        )
        command = self.command("kept")
        self.assertNotIn("--ephemeral", command)
        self.assertNotIn("resume", command)
        thread = reply["session_id"]
        self.assertTrue(thread)
        self.assertEqual(heard, [thread])  # as soon as Codex printed it
        request = runtime.read_json(self.root / "kept" / "request.json")
        self.assertEqual(request["session"], {"id": None, "resume": False, "kept": True,
                                              "resumed_from": None, "replaces": None,
                                              "restored": None})
        # Continue: `codex exec ... resume <id> -`, the same thread.
        resumed = runtime.replace(kept, session_id=thread, resume=True, resumed_from="call-001")
        reply = runtime.codex_once(
            codex_student(), "go on", self.root / "resumed", self.work, resumed
        )
        command = self.command("resumed")
        self.assertEqual(command[-3:], ["resume", thread, "-"])
        self.assertNotIn("--ephemeral", command)
        self.assertEqual(reply["session_id"], thread)
        sessions = runtime.read_json(self.work / "fake-sessions.json")
        self.assertEqual(
            [(s["session_id"], s["resumed"]) for s in sessions], [(thread, False), (thread, True)]
        )
        request = runtime.read_json(self.root / "resumed" / "request.json")
        self.assertEqual(request["resumed_from"], "call-001")
        self.assertEqual(request["session"], {"id": thread, "resume": True, "kept": True,
                                              "resumed_from": "call-001", "replaces": None,
                                              "restored": None})
        # A thread Codex no longer has: SessionMissing, which no retry can fix.
        gone_thread = runtime.replace(kept, session_id="no-such-thread", resume=True)
        with self.assertRaises(runtime.SessionMissing) as caught:
            runtime.codex_once(codex_student(), "x", self.root / "gone", self.work, gone_thread)
        self.assertIn("no rollout found", str(caught.exception))
        self.assertFalse(runtime.retryable(caught.exception))
        # resume without a thread id: fails at once, nothing is run.
        no_id = runtime.replace(kept, resume=True)
        with self.assertRaises(runtime.InfrastructureError) as caught:
            runtime.codex_once(codex_student(), "x", self.root / "no-id", self.work, no_id)
        self.assertIn("needs its thread id", str(caught.exception))
        self.assertFalse(runtime.retryable(caught.exception))
        self.assertFalse((self.root / "no-id" / "launch.json").exists())

    def test_a_kept_session_whose_cli_dies_at_once_still_tells_its_thread(self):
        """ui-to-core request 1: a Codex CLI that names its thread and dies before execute's first
        look at the stream fails the call, and codex_once's failure path still tells on_session
        the thread id, so that Continue resumes that thread instead of starting a new one. Here
        execute gets no watch at all: only the failure path can tell it."""
        real = runtime.execute

        def without_watch(command, directory, **kwargs):
            kwargs.pop("watch", None)
            return real(command, directory, **kwargs)

        heard = []
        kept = ask_session("researcher", tools=True, keep=True)
        with patch.object(runtime, "execute", side_effect=without_watch):
            with self.assertRaisesRegex(runtime.InfrastructureError, "exited 7"):
                runtime.codex_once(
                    codex_student("exit"), "first", self.root / "dies", self.work, kept,
                    on_session=heard.append,
                )
            (started,) = runtime.read_json(self.work / "fake-sessions.json")
            self.assertEqual(heard, [started["session_id"]])
            self.assertTrue((self.root / "dies" / "error.json").is_file())
            # A session that is not kept (resume_session: false) has no thread to tell.
            with self.assertRaises(runtime.InfrastructureError):
                runtime.codex_once(
                    codex_student("exit"), "x", self.root / "not-kept", self.work,
                    ask_session(keep=False), on_session=heard.append,
                )
        self.assertEqual(len(heard), 1)

    def test_the_models_env_reaches_the_codex_process_and_its_record(self):
        captured = {}

        def execute(command, directory, **kwargs):
            captured.update(kwargs)
            raise runtime.InfrastructureError("not run")

        model = {**codex_student(), "env": {"CODEX_X": 1}}
        with patch.object(runtime, "execute", side_effect=execute), self.assertRaises(
            runtime.InfrastructureError
        ):
            self.call(model, "env")
        self.assertEqual(captured["env"], {"CODEX_X": "1"})
        request = runtime.read_json(self.root / "env" / "request.json")
        self.assertEqual(request["environment"], {"CODEX_X": "1"})


# What tests/fake_codex.py's sub-agents spend (fake_codex.SUB_AGENT_USAGE and EARLIER), in
# Codex's names: helper, and helper's own sub-agent grand.
HELPER = {"input_tokens": 52000, "cached_input_tokens": 2000, "cache_write_input_tokens": 0,
          "output_tokens": 520, "reasoning_output_tokens": 20}
GRAND = {"input_tokens": 63000, "cached_input_tokens": 3000, "cache_write_input_tokens": 300,
         "output_tokens": 630, "reasoning_output_tokens": 30}
FAKE_USAGE = {"input_tokens": 1200, "cached_input_tokens": 800, "cache_write_input_tokens": 100,
              "output_tokens": 300, "reasoning_output_tokens": 200}


class SubAgentCallTests(CodexCallTests):
    """A Codex model with sub_agents: true (runtime.codex_sub_agents) in a `codex exec` call:
    runner.codex_sub_agents after runner.codex_settings, no --ephemeral, its collaboration tool
    items are its own, and its sub-agents' tokens come from the session files Codex writes in its
    home (here a scratch CODEX_HOME that tests/fake_codex.py writes as Codex 0.160.0 does)."""

    def setUp(self):
        super().setUp()
        self.home = self.root / "codex-home"
        self.home.mkdir()
        patcher = patch.dict(os.environ, {"CODEX_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        keep_runner_settings(self)
        runtime.configure(SHIPPED_RETRIES, SHIPPED_CODEX_SETTINGS, [], {}, 20,
                          codex_sub_agents=SHIPPED_SUB_AGENTS)
        self.seen = caught_warnings(self)

    def model(self, kind="tree", **changes):
        """A fake Codex base model whose calls have sub-agents (--fake-sub-agents=kind)."""
        return {**codex_student("ok", f"--fake-sub-agents={kind}"), "sub_agents": True, **changes}

    def usage_records(self, name):
        return runtime.read_json(self.root / name / "usage.json")

    def test_the_switch_gives_the_call_codexs_sub_agents_and_their_tokens(self):
        self.assertEqual(self.call(self.model(), "tree"), "fake proof 1")
        command = self.command("tree")
        self.assertNotIn("--ephemeral", command)  # a sub-agent forks the call's saved thread
        values = overrides(command)
        self.assertIs(values["agents.enabled"], True)
        self.assertIs(values["features.multi_agent_v2.enabled"], True)
        self.assertIs(values[OVERRIDES_KEY], False)
        self.assertEqual(values[HINT_KEY], CODEX_PROACTIVE_TEXT)
        self.assertEqual(values["model_reasoning_effort"], "max")
        self.assertEqual(values["agents.default_subagent_reasoning_effort"], "max")  # every agent
        keys = [command[at + 1].partition("=")[0]
                for at, word in enumerate(command) if word == "-c"]
        self.assertLess(keys.index("tools.update_plan.enabled"), keys.index(HINT_KEY))
        request = runtime.read_json(self.root / "tree" / "request.json")
        self.assertIs(request["sub_agents"], True)
        self.assertEqual(request["sub_agent_settings"],
                         {"agents.default_subagent_reasoning_effort": "max", **SHIPPED_SUB_AGENTS})
        self.assertEqual(request["requested_overrides"][HINT_KEY], CODEX_PROACTIVE_TEXT)
        # The wait for the sub-agents (collab_tool_call) is no warning, and nothing is missing.
        self.assertFalse((self.root / "tree" / "warnings.json").exists())
        self.assertEqual(self.seen, [])
        # The call's own turn as Codex reported it, then one record per sub-agent (helper, and its
        # own sub-agent grand): its tokens (its token_usage_records of the call) and "sub_agent",
        # which agent it is. The thread of another session next to them is not counted.
        own, helper, grand = self.usage_records("tree")
        (started,) = runtime.read_json(self.work / "fake-sessions.json")
        root = started["session_id"]
        self.assertEqual(own, FAKE_USAGE)
        self.assertEqual({key: helper[key] for key in HELPER}, HELPER)
        about = helper["sub_agent"]
        self.assertEqual(set(helper), {*HELPER, "sub_agent"})
        self.assertEqual({key: about[key] for key in about if key != "thread_id"},
                         {"agent_path": "/root/helper", "parent_thread_id": root,
                          "model": "fake-codex", "effort": "max"})
        self.assertEqual({key: grand[key] for key in GRAND}, GRAND)
        self.assertEqual(grand["sub_agent"]["parent_thread_id"], about["thread_id"])
        self.assertEqual(grand["sub_agent"]["agent_path"], "/root/helper/grand")
        usage = runtime.usage_of(self.root / "tree")
        self.assertEqual((usage["input"], usage["cached"], usage["cache_write"]),
                         (116200, 5800, 400))
        self.assertEqual((usage["output"], usage["reasoning"]), (1450, 250))
        self.assertNotIn("partial", usage)
        self.assertFalse(runtime.INTERRUPT.is_set())

    def test_a_sub_agent_at_the_usage_limit_pauses_the_run(self):
        """A sub-agent whose turn ended at the account's usage limit (its session file's
        task_complete: usage_limit_exceeded): the call keeps its answer and its tokens, says so in
        warnings.json, and asks the run to pause (INTERRUPT usage_limit), as the main agent's own
        usage limit would: every next request would fail the same way."""
        self.addCleanup(runtime.INTERRUPT.clear)
        self.assertEqual(self.call(self.model("limit"), "limit"), "fake proof 1")
        own, helper = self.usage_records("limit")
        self.assertEqual(helper["input_tokens"], HELPER["input_tokens"] // 2)  # its first request
        (words,) = runtime.read_json(self.root / "limit" / "warnings.json")["sub_agent_usage_limit"]
        self.assertIn("/root/helper: You've hit your usage limit.", words)
        self.assertTrue(runtime.INTERRUPT.is_set())
        reason = runtime.INTERRUPT.reason()
        self.assertEqual(reason["kind"], "usage_limit")
        self.assertIn("A sub-agent reached the usage limit: /root/helper", reason["detail"])

    def test_a_sub_agent_of_another_effort_is_a_warning(self):
        """A sub-agent that ran at another effort (spawn_agent can name one unless the file takes
        that out of the tool): counted all the same, and a warning says so."""
        self.call(self.model("other"), "other")
        self.assertEqual(len(self.usage_records("other")), 3)
        texts = runtime.read_json(self.root / "other" / "warnings.json")["sub_agent_models"]
        self.assertEqual(len(texts), 2)
        self.assertIn("ran fake-codex at low, not fake-codex at max", texts[0])

    def test_without_the_switch_the_sub_agents_stay_off(self):
        """The same stand-in for a model without sub_agents (false, or not true or false):
        runner.codex_settings as it is, the collaboration item is an unexpected tool, and
        usage.json is the call's own turn (no session file is read). The thread is kept all the
        same (no --ephemeral): every call keeps its session."""
        for value in (False, "yes"):
            with self.subTest(sub_agents=value):
                name = f"off-{value}"
                self.call({**self.model(), "sub_agents": value}, name)
                command = self.command(name)
                self.assertNotIn("--ephemeral", command)
                self.assertIs(overrides(command)["agents.enabled"], False)
                self.assertNotIn(HINT_KEY, overrides(command))
                request = runtime.read_json(self.root / name / "request.json")
                self.assertIs(request["sub_agents"], False)
                self.assertIsNone(request["sub_agent_settings"])
                warnings = runtime.read_json(self.root / name / "warnings.json")
                self.assertEqual(warnings["unexpected_tools"], ["collab_tool_call"])
                self.assertEqual(self.usage_records(name), [FAKE_USAGE])

    def test_a_sub_agent_without_a_session_file_is_a_warning_and_the_rest_counts(self):
        self.assertEqual(self.call(self.model("missing"), "missing"), "fake proof 1")
        records = self.usage_records("missing")
        self.assertEqual([(record.get("sub_agent") or {}).get("agent_path") for record in records],
                         [None, "/root/helper", "/root/helper/grand"])
        (words,) = runtime.read_json(self.root / "missing" / "warnings.json")["sub_agent_tokens"]
        self.assertIn("has no session file in", words)
        self.assertIn("its tokens are not counted", words)
        self.assertTrue(any("sub_agent_tokens" in text for text, _ in self.seen))

    def test_a_sub_agent_of_an_earlier_call_counts_what_it_spent_during_this_one(self):
        """A kept session's sub-agent that this call spoke to again: its file holds a total from
        before the call; only what it grew by is the call's."""
        self.call(self.model("earlier"), "earlier")
        own, helper = self.usage_records("earlier")
        self.assertEqual({key: helper[key] for key in HELPER}, HELPER)
        self.assertFalse((self.root / "earlier" / "warnings.json").exists())

    def test_no_sub_agent_and_no_session_file(self):
        """A call that started no sub-agent: its own record only, unmarked, and no warning. Codex's
        files not found at all (another home, say): a warning, and the call's own tokens count."""
        self.call(self.model("none"), "none")
        self.assertEqual(self.usage_records("none"), [FAKE_USAGE])
        self.assertFalse((self.root / "none" / "warnings.json").exists())
        self.call(self.model("no-files"), "no-files")
        self.assertEqual(self.usage_records("no-files"), [FAKE_USAGE])
        (words,) = runtime.read_json(self.root / "no-files" / "warnings.json")["sub_agent_tokens"]
        self.assertIn("Codex's session file of the call's thread", words)
        self.assertIn(str(self.home / "sessions"), words)

    def test_files_that_cannot_be_read_never_fail_the_call(self):
        """A session file that is not JSON, or an empty one, next to the call's: ignored; reading
        Codex's files never fails a call."""
        today = self.home / "sessions" / time.strftime("%Y/%m/%d")
        today.mkdir(parents=True)
        (today / "rollout-2026-10-08T00-00-00-bad.jsonl").write_text("not json\n")
        (today / "rollout-2026-10-08T00-00-01-empty.jsonl").write_text("")
        self.assertEqual(self.call(self.model(), "odd"), "fake proof 1")
        self.assertEqual(len(self.usage_records("odd")), 3)
        with patch.object(runtime, "sub_agent_usage", side_effect=RuntimeError("disk")):
            self.assertEqual(self.call(self.model(), "broken"), "fake proof 2")
        self.assertEqual(self.usage_records("broken"), [FAKE_USAGE])
        words = runtime.read_json(self.root / "broken" / "warnings.json")["sub_agent_tokens"]
        self.assertIn("could not be read", words[0])

    def test_the_codex_home_of_the_call(self):
        """The home whose sessions/ is read: the call's CODEX_HOME (the model's env wins), else
        .codex in its HOME."""
        self.assertEqual(runtime.codex_home({"CODEX_HOME": "/x/home", "HOME": "/y"}),
                         Path("/x/home"))
        self.assertEqual(runtime.codex_home({"HOME": "/y"}), Path("/y/.codex"))
        elsewhere = self.root / "elsewhere"
        model = self.model(env={"CODEX_HOME": str(elsewhere)})
        self.call(model, "env-home")
        self.assertEqual(len(self.usage_records("env-home")), 3)
        self.assertTrue((elsewhere / "sessions").is_dir())

    def test_the_token_limit_counts_the_sub_agents(self):
        """problem_token_limit and an episode's weighted tokens count every sub-agent: the call
        spends 2,005 weighted tokens itself (at PRICES) and 116,325 through its sub-agents, so a
        limit of 50,000 stops the episode after it."""
        result = self.harness(
            "def solve(p, llm):\n    return llm(p) + llm(p)\n",
            [self.model()],
            problem_token_limit=50000,
        )
        self.assertEqual((result["status"], result["calls"]), ("limit", 1), result)
        self.assertEqual(result["used"], 118330.0)
        self.assertEqual(result["tokens"]["weighted"], 118330.0)


class UsageTests(Folder):
    def setUp(self):
        super().setUp()
        self.work = self.root / "work"
        self.work.mkdir()

    def codex(self, model, name="call"):
        session = base_session(self.work)
        return runtime.codex_once(model, "Task", self.root / name, self.work, session)["text"]

    def claude(self, model, name="call"):
        session = base_session(self.work)
        return runtime.claude_once(model, "Task", self.root / name, self.work, session)["text"]

    def test_codex_counts_are_inclusive(self):
        self.codex(codex_student())
        usage = runtime.usage_of(self.root / "call")
        self.assertEqual(
            usage,
            {
                "backend": "codex",
                "model": "fake-codex",
                "input": 1200,
                "cached": 800,
                "cache_write": 100,
                "output": 300,
                "reasoning": 200,
                "reported_cost_usd": None,
            },
        )
        self.assertAlmostEqual(runtime.cost_of(self.root / "call", PRICES), CODEX_COST)
        self.assertEqual(runtime.cost_of(self.root / "call", {}), 0)

    def test_codex_price_arithmetic(self):
        usage = {"input_tokens": 3_000_000, "cached_input_tokens": 1_000_000}
        usage.update(cache_write_input_tokens=500_000, output_tokens=200_000)
        self.codex(codex_student("ok", f"--fake-usage={json.dumps(usage)}"))
        # 1.5M fresh * 10 + 1M cached * 1 + 0.5M written * 12.5 + 0.2M out * 50
        self.assertAlmostEqual(runtime.cost_of(self.root / "call", PRICES), 15 + 1 + 6.25 + 10)

    def test_claude_counts_are_additive_and_reported_cost_wins(self):
        self.claude(claude_student())
        usage = runtime.usage_of(self.root / "call")
        self.assertEqual(usage["backend"], "claude")
        self.assertEqual(usage["model"], "fake-claude")
        self.assertEqual(
            [usage[key] for key in ("input", "cached", "cache_write", "output", "reasoning")],
            [2400, 2000, 300, 400, 0],
        )
        self.assertEqual(usage["reported_cost_usd"], CLAUDE_COST)
        self.assertNotIn("partial", usage)
        self.assertAlmostEqual(runtime.cost_of(self.root / "call", CLAUDE_PRICES), CLAUDE_COST)
        self.claude(claude_student("ok", "--fake-no-cost"), "priced")
        self.assertIsNone(runtime.usage_of(self.root / "priced")["reported_cost_usd"])
        self.assertAlmostEqual(
            runtime.cost_of(self.root / "priced", CLAUDE_PRICES), CLAUDE_TOKEN_COST
        )

    def test_claude_totals_are_the_sessions_not_the_main_conversations(self):
        """A Claude Code result's `usage` counts the main conversation of the turn that ended; the
        process's totals over every model (sub-agents, workflow agents, the web search model) are
        its modelUsage. The numbers are those of the last result of the research session of
        2026-10-07 17:49 (ultracode): 67,000 output tokens in `usage`, 2.15 million in
        modelUsage."""
        result = {
            "usage": {
                "input_tokens": 32,
                "cache_creation_input_tokens": 137715,
                "cache_read_input_tokens": 5613011,
                "output_tokens": 66957,
                "output_tokens_details": {"thinking_tokens": 46895},
            },
            "modelUsage": {
                "claude-haiku-4-5-20251001": {
                    "inputTokens": 13277442,
                    "outputTokens": 401104,
                    "cacheReadInputTokens": 0,
                    "cacheCreationInputTokens": 0,
                    "webSearchRequests": 306,
                    "thinkingTokens": 0,
                },
                "claude-opus-5-5": {
                    "inputTokens": 2504,
                    "outputTokens": 1752164,
                    "cacheReadInputTokens": 196264946,
                    "cacheCreationInputTokens": 5681141,
                    "webSearchRequests": 0,
                    "thinkingTokens": 1093902,
                },
            },
            "total_cost_usd": 122.38655920000012,
            "num_turns": 16,
        }
        record = runtime.claude_totals(result)
        self.assertEqual(
            record["usage"],
            {
                "input_tokens": 13279946,
                "cache_creation_input_tokens": 5681141,
                "cache_read_input_tokens": 196264946,
                "output_tokens": 2153268,
                "output_tokens_details": {"thinking_tokens": 1093902},
            },
        )
        self.assertEqual(record["reported_usage"], result["usage"])
        self.assertEqual(
            (record["modelUsage"], record["total_cost_usd"], record["num_turns"]),
            (result["modelUsage"], result["total_cost_usd"], 16),
        )
        # What usage_of makes of it: input is the sum, thinking is the reasoning part of output.
        call = self.root / "research"
        runtime.write_json(call / "request.json", {"backend": "claude", "model": {"model": "m"}})
        runtime.write_json(call / "usage.json", [record])
        usage = runtime.usage_of(call)
        self.assertEqual(
            [usage[key] for key in ("input", "cached", "cache_write", "output", "reasoning")],
            [13279946 + 196264946 + 5681141, 196264946, 5681141, 2153268, 1093902],
        )
        # A session without sub-agents (or a CLI without modelUsage): the record is as reported.
        main = {"inputTokens": 1, "outputTokens": 2, "cacheReadInputTokens": 0}
        plain = {"usage": {"input_tokens": 1, "output_tokens": 2}, "modelUsage": {"m": main}}
        self.assertEqual(runtime.claude_totals(plain)["usage"], plain["usage"])
        self.assertNotIn("reported_usage", runtime.claude_totals(plain))
        only = runtime.claude_totals({"usage": {"output_tokens": 5}})
        self.assertEqual(only["usage"], {"output_tokens": 5})
        self.assertEqual(runtime.claude_totals({})["usage"], {})

    def test_a_calls_usage_includes_the_other_models_of_its_session(self):
        self.claude(claude_student("ok", "--fake-side-model"))
        records = runtime.read_json(self.root / "call" / "usage.json")
        self.assertEqual(records[0]["reported_usage"]["input_tokens"], 100)
        usage = runtime.usage_of(self.root / "call")
        # input 5,100 fresh (100 + the side model's 5,000) + 2,000 read + 300 written; output 1,100.
        self.assertEqual(
            [usage[key] for key in ("input", "cached", "cache_write", "output", "reasoning")],
            [7400, 2000, 300, 1100, 0],
        )
        self.assertEqual(usage["reported_cost_usd"], CLAUDE_COST + 0.01)
        # The same in an episode: its tokens (and so the token limit) count them, weighed with the
        # base model's own prices.
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n",
            [claude_student("ok", "--fake-side-model")],
        )
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["usage"]["fake-claude"]["input"], 7400)
        self.assertEqual(result["tokens"]["fresh_input"], 5100)
        self.assertEqual(result["tokens"]["output"], 1100)
        self.assertEqual(result["tokens"]["weighted"], 5100 + 2000 * 0.025 + 300 * 1.25 + 1100 * 5)

    def test_interrupted_calls_fall_back_to_the_event_stream(self):
        with self.assertRaises(runtime.InfrastructureError):
            self.claude(claude_student("missing_result"), "claude")
        usage = runtime.usage_of(self.root / "claude")
        self.assertTrue(usage["partial"])
        self.assertEqual([usage["input"], usage["cached"], usage["output"]], [2400, 2000, 400])
        self.assertAlmostEqual(
            runtime.cost_of(self.root / "claude", CLAUDE_PRICES), CLAUDE_TOKEN_COST
        )
        with self.assertRaises(runtime.InfrastructureError):
            self.claude({**claude_student("slow"), "timeout_seconds": 1}, "slow")
        usage = runtime.usage_of(self.root / "slow")
        self.assertTrue(usage["partial"])
        self.assertEqual([usage["input"], usage["output"]], [2400, 1])
        with self.assertRaises(runtime.InfrastructureError):
            self.codex({**codex_student("slow"), "timeout_seconds": 1}, "codex")
        usage = runtime.usage_of(self.root / "codex")
        self.assertTrue(usage["partial"])
        self.assertEqual(usage["input"] + usage["output"], 0)
        # A Codex stream that completed but has no usage.json (an older or interrupted record).
        call = self.root / "recovered"
        runtime.write_json(call / "request.json", {"model": {"model": "old"}, "proposer": False})
        events = [{"type": "turn.completed", "usage": {"input_tokens": 7, "output_tokens": 3}}]
        self.file("recovered/stdout.jsonl", "\n".join(map(json.dumps, events)) + "\nnot json\n")
        usage = runtime.usage_of(call)
        self.assertEqual([usage["backend"], usage["model"]], ["codex", "old"])
        self.assertEqual([usage["input"], usage["output"], usage["partial"]], [7, 3, True])

    def test_malformed_usage_values_count_as_zero(self):
        call = self.root / "odd"
        runtime.write_json(call / "request.json", {"backend": "codex", "model": {"model": "m"}})
        records = [{"input_tokens": -5, "output_tokens": "9", "cached_input_tokens": True}, None]
        runtime.write_json(call / "usage.json", records)
        usage = runtime.usage_of(call)
        self.assertEqual([usage["input"], usage["output"], usage["cached"]], [0, 0, 0])


class ReasoningReportTests(Folder):
    def test_app_server_reasoning_items_give_their_summary_parts(self):
        # A codex-cli-v1 call's stdout.jsonl holds the app-server's own items (cli_observer): a
        # reasoning item has no text but its summary parts (texts, or {text}). Until 2026-10-16
        # every such call's reasoning.md said that no summary was emitted.
        events = [
            {"type": "thread.started", "thread_id": "t"},
            {"type": "item.completed", "thread_id": "t",
             "item": {"type": "reasoning", "id": "rs_1", "summary": [], "content": []}},
            {"type": "item.completed", "thread_id": "t",
             "item": {"type": "reasoning", "id": "rs_2", "content": [],
                      "summary": ["**Exploring**\n\nThe first part.", "The second part."]}},
            {"type": "item.completed", "thread_id": "t",
             "item": {"type": "reasoning", "id": "rs_3", "content": [],
                      "summary": [{"type": "summary_text", "text": "As objects."}, " ", 7]}},
            {"type": "item.completed",  # `codex exec --json` and goal sessions: its text
             "item": {"id": "item_4", "type": "reasoning", "text": "An exec item."}},
        ]
        path = self.file("call/stdout.jsonl", "".join(json.dumps(e) + "\n" for e in events))
        runtime.record_reasoning(path.parent)
        report = runtime.read_json(path.parent / "reasoning.json")
        self.assertEqual([(r["item_id"], r["text"]) for r in report["summaries"]], [
            ("rs_2", "**Exploring**\n\nThe first part.\n\nThe second part."),
            ("rs_3", "As objects."),
            ("item_4", "An exec item."),
        ])
        text = (path.parent / "reasoning.md").read_text(encoding="utf-8")
        self.assertNotIn("No reasoning summaries were emitted", text)
        self.assertIn("## Summary 3 (completed item; stdout.jsonl:5)\n\nAn exec item.", text)


class EpisodeTests(Folder):
    def test_two_models_every_call_with_its_models_settings_and_the_result_fields(self):
        result = self.harness(
            """
            def solve(problem, llm):
                print("models", llm.models)
                first = llm(problem)
                second = llm(problem, model="fake-claude")
                third = llm("again", "fake-codex")
                open("notes.md", "w").write("trajectory notes")
                return "\\n".join([repr(llm.models), first, second, third])
            """,
            [codex_student(), claude_student()],
        )
        self.assertEqual(result["status"], "ok", result)
        self.assertNotIn("error", result)
        proof = self.solver("proof.md").read_text()
        # Both fakes count calls in counter.txt of the episode's shared working folder.
        self.assertEqual(
            proof,
            "['fake-codex', 'fake-claude']\nfake proof 1\nfake Claude proof 2\nfake proof 3",
        )
        self.assertEqual(result["calls"], 3)
        self.assertGreater(result["seconds"], 0)
        self.assertEqual(result["sandbox"], "codex" if runtime.sandbox_available() else "none")
        codex, claude = result["usage"]["fake-codex"], result["usage"]["fake-claude"]
        self.assertEqual([codex["calls"], codex["backend"], codex["input"]], [2, "codex", 2400])
        self.assertEqual(
            [claude["calls"], claude["backend"], claude["cached"]], [1, "claude", 2000]
        )
        self.assertFalse(codex["partial"] or claude["partial"])
        self.assertAlmostEqual(codex["cost_usd"], 2 * CODEX_COST)
        self.assertAlmostEqual(claude["cost_usd"], CLAUDE_COST)
        self.assertAlmostEqual(result["cost_usd"], 2 * CODEX_COST + CLAUDE_COST)
        self.assertEqual(runtime.read_json(self.solver("result.json")), result)
        requests = [
            runtime.read_json(self.solver(f"call-00{n}", "request.json")) for n in (1, 2, 3)
        ]
        self.assertEqual([r["backend"] for r in requests], ["codex", "claude", "codex"])
        # A call has no effort of its own: each runs with its model's settings.
        self.assertEqual([r["model"]["effort"] for r in requests], ["max", "max", "max"])
        self.assertEqual([r["kind"] for r in requests], ["base_model"] * 3)
        self.assertEqual(
            [r["step"] for r in requests], [f"solver-001/call-00{n}" for n in (1, 2, 3)]
        )
        self.assertEqual(
            [r["model_name"] for r in requests], ["fake-codex", "fake-claude", "fake-codex"]
        )
        claude_command = runtime.read_json(self.solver("call-002", "launch.json"))["command"]
        self.assertEqual(claude_command[claude_command.index("--effort") + 1], "max")
        third = overrides(runtime.read_json(self.solver("call-003", "launch.json"))["command"])
        self.assertEqual(third["model_reasoning_effort"], "max")
        self.assertEqual(self.solver("call-003", "prompt.txt").read_text(), "again")
        # Every call shares the episode's working folder, which is copied as the trajectory.
        cwd = runtime.read_json(self.solver("call-001", "launch.json"))["cwd"]
        self.assertEqual(runtime.read_json(self.solver("call-002", "launch.json"))["cwd"], cwd)
        self.assertEqual(Path(cwd).name, "work")
        self.assertEqual(self.solver("work", "problem.md").read_text(), "Prove that 1 + 1 = 2.")
        self.assertEqual(self.solver("work", "notes.md").read_text(), "trajectory notes")
        self.assertEqual(self.solver("work", "counter.txt").read_text(), "3")
        self.assertIn(
            "models ['fake-codex', 'fake-claude']", self.solver("harness.log").read_text()
        )
        launch = runtime.read_json(self.solver("launch.json"))
        self.assertEqual(
            launch["limits"],
            {"problem_timeout_seconds": 60, "problem_token_limit": 0, "max_parallel_calls": 2},
        )
        self.assertEqual([s["model"] for s in launch["students"]], ["fake-codex", "fake-claude"])
        self.assertEqual(list((self.root / "sandbox").iterdir()), [])  # The episode is removed.

    def test_problem_statement_is_passed_exactly(self):
        statement = 'Prove: α → β.\r\nSecond line with {braces} and "quotes".\n'
        result = self.harness("def solve(problem, llm):\n    return problem\n", problem=statement)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.solver("proof.md").read_bytes(), statement.encode())
        self.assertEqual(self.solver("work", "problem.md").read_bytes(), statement.encode())
        self.assertEqual(result["calls"], 0)

    def test_invalid_calls_raise_value_error_in_the_harness(self):
        result = self.harness(
            """
            def solve(problem, llm):
                errors = []
                for arguments in (
                    {"prompt": "x", "model": "unknown-model"},
                    {"prompt": "x", "model": 3},
                    {"prompt": "   "},
                    {"prompt": 7},
                    {"prompt": "x", "goal": "yes"},
                    {"prompt": "x", "model": "fake-claude", "goal": True},
                ):
                    try:
                        llm(**arguments)
                    except ValueError as error:
                        errors.append(str(error))
                return "\\n".join(errors)
            """,
            [codex_student(), claude_student()],
        )
        self.assertEqual(result["status"], "ok")
        errors = self.solver("proof.md").read_text().splitlines()
        self.assertEqual(len(errors), 6)
        self.assertIn("Unknown model 'unknown-model'", errors[0])
        self.assertIn("llm model must be a string or None", errors[1])
        self.assertIn("nonempty string prompt", errors[2])
        self.assertIn("nonempty string prompt", errors[3])
        self.assertIn("llm goal must be True or False", errors[4])
        self.assertIn(runtime.GOAL_NEEDS_CODEX, errors[5])
        self.assertEqual(result["calls"], 0)
        self.assertFalse(list(self.root.joinpath("solver-001").glob("call-*")))

    def test_llm_has_no_effort_and_no_other_argument(self):
        """llm(prompt, model=None, goal=False): an effort (or anything else) is a TypeError like
        any wrong argument, raised in the harness before the controller hears of the call."""
        result = self.harness(
            """
            import inspect

            def solve(problem, llm):
                shown = [str(inspect.signature(llm))]
                for arguments in ({"effort": "low"}, {"max_calls": 3}, {"model": None, "n": 1}):
                    try:
                        llm(problem, **arguments)
                    except TypeError as error:
                        shown.append(str(error))
                shown.append(repr(llm.models))
                return "\\n".join(shown)
            """,
            [codex_student(), claude_student()],
        )
        self.assertEqual(result["status"], "ok", result)
        shown = self.solver("proof.md").read_text().splitlines()
        self.assertEqual(shown[0], "(prompt, model=None, goal=False, codex=None)")
        for line, name in zip(shown[1:4], ("effort", "max_calls", "n")):
            self.assertIn(f"unexpected keyword argument '{name}'", line)
        self.assertEqual(shown[4], "['fake-codex', 'fake-claude']")
        self.assertEqual(result["calls"], 0)
        self.assertFalse(list(self.root.joinpath("solver-001").glob("call-*")))

    def test_there_is_no_limit_on_the_number_of_calls(self):
        """The user's decision (SPEC_v2_UPDATES U10 a): no max_calls. A key of that name in the
        limits is not looked at, and no call is ever refused for how many were made."""
        result = self.harness(
            """
            def solve(problem, llm):
                answers = []
                for number in range(12):
                    model = "fake-claude" if number % 4 == 3 else None
                    answers.append(llm(problem, model=model))
                return "\\n".join(answers)
            """,
            [codex_student(), claude_student()],
            max_calls=3,  # an old key: ignored
        )
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["calls"], 12)
        self.assertEqual(len(self.solver("proof.md").read_text().splitlines()), 12)
        self.assertEqual(result["usage"]["fake-claude"]["calls"], 3)
        self.assertNotIn("max_calls", runtime.read_json(self.solver("launch.json"))["limits"])

    def test_parallel_calls_are_capped(self):
        record = f"--fake-record={self.records}"
        result = self.harness(
            """
            import threading

            def solve(problem, llm):
                answers = []
                threads = [
                    threading.Thread(target=lambda: answers.append(llm(problem)))
                    for _ in range(5)
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                return " ".join(sorted(answers))
            """,
            [codex_student("ok", "--fake-sleep=0.6", record)],
            max_parallel_calls=2,
        )
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["calls"], 5)
        self.assertEqual(self.most_alive(), 2)

    def most_alive(self, count=5):
        """The most fake CLI processes alive at once, of `count` that were recorded."""
        intervals = sorted((r["start"], r["end"]) for r in self.recorded())
        self.assertEqual(len(intervals), count)
        # The most processes alive at once is reached at some process's start.
        return max(sum(s <= start < e for s, e in intervals) for start, _ in intervals)

    def test_zero_parallel_calls_means_no_cap_and_a_missing_key_means_two(self):
        record = f"--fake-record={self.records}"
        source = """
            import threading

            def solve(problem, llm):
                answers = []
                threads = [
                    threading.Thread(target=lambda: answers.append(llm(problem)))
                    for _ in range(5)
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                return " ".join(sorted(answers))
            """
        result = self.harness(
            source, [codex_student("ok", "--fake-sleep=4", record)], max_parallel_calls=0
        )
        self.assertEqual((result["status"], result["calls"]), ("ok", 5), result)
        self.assertEqual(self.most_alive(), 5)
        launched = runtime.read_json(self.solver("launch.json"))
        self.assertEqual(launched["limits"]["max_parallel_calls"], 0)
        # The limits of a mapping without the key: two at a time (SPEC 2.4).
        for old in self.records.glob("*.json"):
            old.unlink()
        source = self.file("bundle/harness.py", textwrap.dedent(source))
        limits = {"problem_timeout_seconds": 60}
        result = runtime.run_harness(
            source,
            "P",
            [codex_student("ok", "--fake-sleep=0.6", record)],
            limits,
            self.root / "solver-002",
            sandbox_root=self.root / "sandbox",
        )
        self.assertEqual((result["status"], result["calls"]), ("ok", 5), result)
        self.assertEqual(self.most_alive(), 2)
        self.assertEqual(runtime.parallel_calls({}), 2)
        self.assertEqual(runtime.parallel_calls({"max_parallel_calls": 7}), 7)
        self.assertIsNone(runtime.parallel_calls({"max_parallel_calls": 0}))
        self.assertEqual(runtime.parallel_calls({"max_parallel_calls": "many"}), 2)

    def test_failed_call_poisons_later_calls(self):
        result = self.harness(
            """
            def solve(problem, llm):
                messages = []
                for _ in range(2):
                    try:
                        llm(problem)
                    except RuntimeError as error:
                        messages.append(str(error))
                return "recovered: " + " | ".join(messages)
            """,
            [codex_student("fail-then-ok", "--fake-status=400", "--fake-failures=9")],
        )
        # A permanent failure (the provider's 400) ends the request at once; the episode fails.
        self.assertEqual(result["status"], "infrastructure_error")
        self.assertTrue(result["error"].startswith("call-001 failed: InfrastructureError"))
        self.assertIn("the provider refused the request", result["error"])
        self.assertEqual(result["calls"], 1)
        self.assertFalse(self.solver("call-002").exists())
        self.assertFalse(self.solver("proof.md").exists())
        self.assertTrue(self.solver("call-001", "error.json").is_file())
        self.assertFalse(any("retrying" in warning for warning in result.get("warnings", [])))

    def test_failed_call_is_retried_in_a_new_folder_and_the_harness_sees_one_call(self):
        result = self.harness(
            """
            def solve(problem, llm):
                first = llm(problem)
                second = llm("Revise: " + first)
                return first + " | " + second
            """,
            [codex_student("fail-then-ok")],
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.solver("proof.md").read_text(), "fake proof 1 | fake proof 2")
        self.assertTrue(self.solver("call-001", "error.json").is_file())
        # The failed attempt left an empty response.txt, as `codex exec` does on a failure.
        self.assertEqual(self.solver("call-001", "response.txt").read_text(), "")
        self.assertEqual(self.solver("call-002", "response.txt").read_text(), "fake proof 1")
        self.assertEqual(self.solver("call-003", "response.txt").read_text(), "fake proof 2")
        self.assertIn("Revise: fake proof 1", self.solver("call-003", "prompt.txt").read_text())
        self.assertEqual(
            self.solver("call-001", "prompt.txt").read_text(),
            self.solver("call-002", "prompt.txt").read_text(),
        )
        # calls counts started calls; the failed attempt's tokens are paid for and counted.
        self.assertEqual(result["calls"], 3)
        usage = result["usage"]["fake-codex"]
        self.assertEqual((usage["calls"], usage["input"], usage["partial"]), (3, 3600, True))
        self.assertAlmostEqual(result["cost_usd"], 3 * CODEX_COST)
        retries = [warning for warning in result["warnings"] if "retrying" in warning]
        self.assertEqual(len(retries), 1)
        self.assertIn("call-001 failed (attempt 1); retrying in 0 s", retries[0])
        self.assertEqual((result["paused_seconds"] >= 0, len(result["waits"])), (True, 1))

    def test_a_provider_refusal_is_not_retried_but_a_rate_limit_is(self):
        # A 400 (here: what Codex answers for a model the account cannot use) fails at once with
        # the provider's own words; waiting could not help. A 429 is retried like any outage.
        fast_retries(self, delays=(30, 30))
        started = time.monotonic()
        result = self.harness(
            "def solve(problem, llm):\n    return llm(problem)\n",
            [codex_student("fail-then-ok", "--fake-status=400")],
        )
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(result["status"], "infrastructure_error")
        self.assertEqual(result["calls"], 1)
        self.assertIn("the provider refused the request: fake provider refusal", result["error"])
        self.assertFalse(any("retrying" in warning for warning in result.get("warnings", [])))
        fast_retries(self)
        result = self.harness(
            "def solve(problem, llm):\n    return llm(problem)\n",
            [codex_student("fail-then-ok", "--fake-status=429")],
            name="limited",
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["calls"], 2)

    def test_a_403_is_waited_out_and_400_404_422_stay_refusals(self):
        """Codex's websocket was refused with "403 Forbidden" at the provider's edge network for
        minutes at a time (2026-10-05): no refusal of the request, so it is tried again like any
        outage, and the run pauses when it lasts. 400, 404 and 422 still fail at once."""
        source = "def solve(problem, llm):\n    return llm(problem)\n"
        result = self.harness(source, [codex_student("fail-then-ok", "--fake-status=403")])
        self.assertEqual((result["status"], result["calls"]), ("ok", 2), result)
        self.assertEqual(self.solver("proof.md").read_text(), "fake proof 1")
        (retry,) = [warning for warning in result["warnings"] if "retrying" in warning]
        self.assertIn("call-001 failed (attempt 1)", retry)
        self.assertNotIn("refused", json.dumps(result))
        # It lasts: past the window the run pauses (an outage); nothing fails.
        fast_retries(self, delays=(0.1,), window=0.25)
        lasting = codex_student("fail-then-ok", "--fake-status=403", "--fake-failures=99")
        result = self.harness(source, [lasting], name="lasting")
        self.assertEqual((result["status"], result["calls"]), ("paused", 3), result)
        self.assertEqual(result["pause"]["kind"], "outage")
        self.assertEqual(runtime.INTERRUPT.reason()["kind"], "outage")
        # The reason names what the provider answered (the CLI's exit code says nothing).
        self.assertIn(
            "(the provider answered HTTP 403: unexpected status 403 Forbidden",
            result["pause"]["detail"],
        )
        # The provider's own refusals: no retry, no pause; the episode fails with their words.
        for status in (400, 404, 422):
            with self.subTest(status=status):
                fast_retries(self)  # the pause above is over
                student = codex_student("fail-then-ok", f"--fake-status={status}")
                result = self.harness(source, [student], name=f"refused-{status}")
                self.assertEqual((result["status"], result["calls"]), ("infrastructure_error", 1))
                self.assertIn(
                    "the provider refused the request: fake provider refusal", result["error"]
                )
                self.assertFalse(runtime.INTERRUPT.is_set())

    def test_client_rejection_reads_only_the_providers_own_4xx(self):
        def rejection(*events):
            folder = self.file("call/stdout.jsonl", "\n".join(events) + "\n").parent
            return runtime.client_rejection(folder)

        def body(status):
            return json.dumps(
                {"type": "error", "status": status, "error": {"message": "refused: x"}}
            )

        # Codex: the error event and turn.failed carry the JSON body.
        self.assertEqual(
            rejection(json.dumps({"type": "error", "message": body(400)})), "refused: x"
        )
        self.assertEqual(
            rejection(json.dumps({"type": "turn.failed", "error": {"message": body(404)}})),
            "refused: x",
        )
        self.assertEqual(
            rejection(json.dumps({"type": "error", "message": body(422)})), "refused: x"
        )
        # 403 is no refusal: Codex's websocket was refused so at the provider's edge network for
        # minutes at a time (2026-10-05), in these words, reconnect notices first.
        for status in (401, 403, 429, 500, 503):
            self.assertIsNone(rejection(json.dumps({"type": "error", "message": body(status)})))
        words = (
            "unexpected status 403 Forbidden: Unknown error, url: "
            "wss://chatgpt.com/backend-api/codex/responses, cf-ray: 8f0c1d2e3a4b5c6d-SJC"
        )
        self.assertIsNone(
            rejection(
                json.dumps({"type": "error", "message": f"Reconnecting... 1/5 ({words})"}),
                json.dumps({"type": "error", "message": words}),
                json.dumps({"type": "turn.failed", "error": {"message": words}}),
            )
        )
        # Warnings that only look alike carry no status and do not count.
        item = {"type": "item.completed", "item": {"type": "error", "message": body(400)}}
        self.assertIsNone(rejection(json.dumps(item)))
        notice = {"type": "error", "message": "Reconnecting... 1/5 (stream disconnected)"}
        self.assertIsNone(rejection(json.dumps(notice), "not json", "[]"))
        # Claude Code: a result event with an error status, or one named in the text.
        result = {"type": "result", "is_error": True, "api_error_status": 400, "result": "bad"}
        self.assertEqual(rejection(json.dumps(result)), "bad")
        text = {"type": "result", "is_error": True, "result": "API Error: 404 model missing"}
        self.assertEqual(rejection(json.dumps(text)), "API Error: 404 model missing")
        for retryable in (
            {"type": "result", "is_error": True, "api_error_status": 529},
            {"type": "result", "is_error": True, "api_error_status": 403, "result": "forbidden"},
            {"type": "result", "is_error": True, "result": "API Error: 403 forbidden"},
        ):
            self.assertIsNone(rejection(json.dumps(retryable)))
        self.assertIsNone(runtime.client_rejection(self.root / "missing"))
        # And so a failure with only a 403 in its events is no permanent failure; its error says
        # what the provider answered, which makes it the provider being unavailable.
        rejection(json.dumps({"type": "turn.failed", "error": {"message": words}}))
        failed = runtime.InfrastructureError(f"Process exited 1; see {self.root / 'call'}")
        error = runtime.InfrastructureError(runtime.failure_text(failed, self.root / "call"))
        self.assertEqual(
            str(error),
            f"InfrastructureError: Process exited 1 (the provider answered HTTP 403: {words}); "
            f"see {self.root / 'call'}",
        )
        self.assertTrue(runtime.retryable(error))
        self.assertEqual(runtime.wait_kind(error, self.root / "call"), "provider_unavailable")
        self.assertTrue(runtime.waits_out(error, "provider_unavailable"))

    def test_only_the_error_that_ended_the_call_can_be_the_providers_refusal(self):
        """A reconnect notice that names a status (Codex retrying by itself, which may recover) is
        not how the call ended: a later failure without a status is no refusal, and a refusal is
        read from the last error (turn.failed), not from an earlier notice."""

        def ended(*events):
            folder = self.file("call/stdout.jsonl", "\n".join(map(json.dumps, events)) + "\n")
            return runtime.client_rejection(folder.parent), runtime.final_error(folder.parent)

        notice = {
            "type": "error",
            "message": "Reconnecting... 1/5 (unexpected status 404 Not Found)",
        }
        failed = {
            "type": "turn.failed",
            "error": {"message": "stream disconnected before completion"},
        }
        self.assertEqual(runtime.stream_status(notice["message"]), 404)  # it does name one
        self.assertEqual(
            ended(notice, failed), (None, (None, "stream disconnected before completion"))
        )
        self.assertEqual(ended(notice), (None, None))  # only notices: nothing ended the call yet
        body = json.dumps({"type": "error", "status": 400, "error": {"message": "bad model"}})
        refused = {"type": "turn.failed", "error": {"message": body}}
        self.assertEqual(ended(notice, refused), ("bad model", (400, "bad model")))
        # Claude Code: the last result with is_error.
        first = {"type": "result", "is_error": False, "result": "first turn"}
        last = {"type": "result", "is_error": True, "api_error_status": 529, "result": "Overloaded"}
        self.assertEqual(ended(first, last), (None, (529, "Overloaded")))
        # A goal session's error already says it: nothing is added twice.
        goal = runtime.InfrastructureError("Codex failed: other: Overloaded (HTTP 529)")
        self.assertEqual(
            runtime.failure_text(goal, self.root / "call"),
            f"InfrastructureError: Codex failed: other: Overloaded (HTTP 529); see {self.root / 'call'}",  # fmt: skip
        )

    def test_retries_wait_and_the_harness_sees_one_call(self):
        started = time.monotonic()
        with patch.object(runtime, "RETRY_DELAYS", (0.4, 0.8)):
            result = self.harness(
                """
                def solve(problem, llm):
                    return llm(problem)
                """,
                [codex_student("fail-then-ok", "--fake-failures=2")],
            )
        self.assertGreaterEqual(time.monotonic() - started, 1.2)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.solver("proof.md").read_text(), "fake proof 1")
        self.assertEqual(result["calls"], 3)
        self.assertEqual(sorted(p.name for p in self.solver().glob("call-*")), [
            "call-001", "call-002", "call-003"])  # fmt: skip
        self.assertIn("retrying in 0.8 s", result["warnings"][-2])

    def test_transient_failures_are_retried_while_the_window_allows(self):
        # Eight transient failures in a row, all within the window (the waits are 0 s here), then
        # the call succeeds: the harness sees one call.
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n",
            [codex_student("fail-then-ok", "--fake-failures=8")],
        )
        self.assertEqual((result["status"], result["calls"]), ("ok", 9), result)
        self.assertEqual(self.solver("proof.md").read_text(), "fake proof 1")
        self.assertIn("call-008 failed (attempt 8); retrying in 0 s", result["warnings"][-2])
        self.assertIn("succeeded after waiting out transient failures", result["warnings"][-1])

    def test_an_outage_that_outlasts_the_window_pauses_the_episode(self):
        # Retries wait 0.1 s, 0.2 s and 0.3 s (0.6 s in all would pass the 0.35 s window): the
        # fourth failure is an outage, and the episode is paused, not failed.
        fast_retries(self, delays=(0.1,), window=0.35)
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n",
            [codex_student("fail-then-ok", "--fake-failures=99")],
        )
        self.assertEqual((result["status"], result["calls"]), ("paused", 4), result)
        pause = result["pause"]
        self.assertEqual(pause["kind"], "outage")
        self.assertIn("still failing after 3 retries", pause["detail"])
        self.assertTrue(runtime.INTERRUPT.is_set())
        self.assertEqual(runtime.INTERRUPT.reason()["kind"], "outage")
        # No result.json: an unfinished attempt keeps its state, and its sandbox folder.
        self.assertFalse(self.solver("result.json").exists())
        state = runtime.read_json(self.solver("state.json"))
        self.assertEqual(state["status"], "paused")
        self.assertEqual(state["pause"], pause)
        self.assertEqual([call["state"] for call in state["calls"]], ["replaced"] * 3 + ["running"])
        self.assertTrue(Path(state["work"]).is_dir())
        self.assertEqual(len(list((self.root / "sandbox").iterdir())), 1)
        self.assertFalse(self.solver("work").exists())  # Copied only when the episode ends.

    def test_a_reached_usage_limit_pauses_at_once_and_is_not_retried(self):
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n",
            [codex_student("ok", "--fake-limits=1")],
        )
        self.assertEqual((result["status"], result["calls"]), ("paused", 1), result)
        self.assertEqual(result["pause"]["kind"], "usage_limit")
        self.assertIn("You've hit your usage limit", result["pause"]["detail"])
        self.assertFalse(self.solver("call-002").exists())  # nothing tried again
        self.assertEqual(
            [call["state"] for call in runtime.read_json(self.solver("state.json"))["calls"]],
            ["running"],
        )
        self.assertEqual(runtime.INTERRUPT.reason()["kind"], "usage_limit")

    def test_cancel_during_the_retry_wait_ends_promptly(self):
        cancel = threading.Event()

        def cancel_after_first_failure():
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if self.solver("call-001", "error.json").is_file():
                    break
                time.sleep(0.05)
            time.sleep(0.3)
            cancel.set()

        threads = threading.active_count()
        watcher = threading.Thread(target=cancel_after_first_failure, daemon=True)
        watcher.start()
        started = time.monotonic()
        with patch.object(runtime, "RETRY_DELAYS", (60,)):
            result = self.harness(
                "def solve(p, llm):\n    return llm(p)\n",
                [codex_student("exit")],
                cancel_event=cancel,
            )
        watcher.join()
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(result["status"], "infrastructure_error")
        self.assertEqual(result["error"], "Evaluation cancelled")
        self.assertEqual(result["calls"], 1)
        self.assertFalse(self.solver("call-002").exists())
        self.assertEqual(threading.active_count(), threads)  # No call thread is left behind.

    def test_a_wait_past_the_deadline_does_not_end_the_episode(self):
        # The wait moves the deadline and is not part of the episode's time.
        threads = threading.active_count()
        with patch.object(runtime, "RETRY_DELAYS", (4,)):
            result = self.harness(
                "def solve(p, llm):\n    return llm(p)\n",
                [codex_student("fail-then-ok")],
                problem_timeout_seconds=3,
            )
        self.assertEqual((result["status"], result["calls"]), ("ok", 2), result)
        self.assertGreaterEqual(result["paused_seconds"], 3.5)
        self.assertLess(result["seconds"], 3)
        (wait,) = result["waits"]
        self.assertEqual((wait["reason"], wait["calls"]), ("unknown", ["call-001"]))
        self.assertGreaterEqual(wait["to"] - wait["from"], 3.5)
        self.assertEqual(threading.active_count(), threads)

    def test_interrupt_during_the_retry_wait_stops_everything(self):
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, previous)

        def interrupt_after_first_failure():
            # Only once the first call has failed: a late interrupt would land in a later test.
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if self.solver("call-001", "error.json").is_file():
                    time.sleep(0.3)
                    _thread.interrupt_main()
                    return
                time.sleep(0.05)

        threads = threading.active_count()
        watcher = threading.Thread(target=interrupt_after_first_failure, daemon=True)
        watcher.start()
        with patch.object(runtime, "RETRY_DELAYS", (60,)), self.assertRaises(KeyboardInterrupt):
            self.harness("def solve(p, llm):\n    return llm(p)\n", [codex_student("exit")])
        watcher.join()
        result = runtime.read_json(self.solver("result.json"))
        self.assertEqual(
            (result["status"], result["error"]), ("infrastructure_error", "Interrupted")
        )
        self.assertEqual(result["calls"], 1)
        self.assertEqual(threading.active_count(), threads)

    def test_shipped_retry_schedule_is_a_bounded_window(self):
        # Read from the module's source: setUp patches the live values for speed.
        text = Path(runtime.__file__).read_text(encoding="utf-8")
        self.assertIn("\nRETRY_DELAYS = (30, 60, 120, 300)\n", text)
        self.assertIn("\nTRANSIENT_WINDOW_SECONDS = 900\n", text)
        self.assertNotIn("USAGE_LIMIT_POLL", text)  # the usage limit is not polled any more
        waits, waited = [], 0.0
        with patch.object(runtime, "RETRY_DELAYS", (30, 60, 120, 300)):
            for failures in range(1, 30):
                delay = runtime.retry_delay(failures, waited)
                if delay is None:
                    break
                waits.append(delay)
                waited += delay
            self.assertIsNone(runtime.retry_delay(1, runtime.TRANSIENT_WINDOW_SECONDS))
        # 30, 60, 120, then 300 again, while all the waiting stays within the 900 s of the window.
        self.assertEqual(waits, [30, 60, 120, 300, 300])
        self.assertLessEqual(sum(waits), runtime.TRANSIENT_WINDOW_SECONDS)

    def test_deadline_during_a_retry_attempt_is_the_limit_like_any_other(self):
        # The first attempt fails at once; the retry is still running when the deadline passes.
        # A limit is a scored result. An unscored episode would be started again by a resume with a
        # fresh budget, and a goal session that had failed once would never end as the limit.
        with patch.object(runtime, "RETRY_DELAYS", (0,)):
            result = self.harness(
                "def solve(p, llm):\n    return llm(p)\n",
                [codex_student("fail-then-ok", "--fake-sleep=30")],
                problem_timeout_seconds=3,
            )
        self.assertEqual(result["status"], "limit", result)
        self.assertEqual(result["error"], "Whole-problem time limit exceeded")
        self.assertEqual((result["limit"], result["limit_value"]), ("time", 3))
        self.assertEqual(result["calls"], 2)
        self.assertFalse(self.solver("proof.md").exists())
        self.assertEqual(runtime.read_json(self.solver("state.json"))["status"], "limit")

    def test_a_broken_log_does_not_lose_the_reply(self):
        class Broken(io.StringIO):
            def write(self, text):
                raise BrokenPipeError(32, "Broken pipe")

        started = time.monotonic()
        with patch.object(runtime.sys, "stderr", Broken()):
            result = self.harness(
                "def solve(p, llm):\n    return llm(p)\n",
                [codex_student("fail-then-ok")],
                problem_timeout_seconds=30,
            )
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual((result["status"], result["calls"]), ("ok", 2))
        self.assertTrue(any("retrying in 0 s" in warning for warning in result["warnings"]))

    @unittest.skipIf(os.name == "nt", "process groups are POSIX")
    def test_tools_a_failed_call_left_running_are_stopped(self):
        pid_file = self.root / "tool.pid"
        command = ["/bin/sh", "-c", f"sleep 30 & echo $! > '{pid_file}'; exit 7"]
        with self.assertRaisesRegex(runtime.InfrastructureError, "Process exited 7"):
            runtime.execute(command, self.root / "call", cwd=self.root)
        self.assertTrue(gone([int(pid_file.read_text())]))
        command = ["/bin/sh", "-c", f"sleep 30 & echo $! > '{pid_file}'; exit 0"]
        runtime.execute(
            command, self.root / "call-2", cwd=self.root, cancel_event=threading.Event()
        )
        self.assertTrue(gone([int(pid_file.read_text())]))

    def test_a_prompt_larger_than_the_pipe_buffer_reaches_a_child_that_starts_slowly(self):
        # `codex exec` reads its prompt from stdin once it has started, and the pipe holds only
        # 16-64 KB. The polling branch of execute() used communicate(), which cannot resume
        # writing after a timeout: a judge's 20 KB prompt was never delivered in full and the CLI
        # waited for the end of its input for the whole deadline (seen in the live run).
        reader = textwrap.dedent(
            """
            import hashlib, sys, time
            time.sleep(1.2)
            data = sys.stdin.buffer.read()
            print(len(data), hashlib.sha256(data).hexdigest())
            """
        )
        command = [sys.executable, "-B", "-c", reader]
        prompt = "".join(f"line {i:06d} \u00e9\u2211 " + "x" * 70 + "\n" for i in range(1500))
        data = prompt.encode("utf-8")
        wanted = f"{len(data)} {hashlib.sha256(data).hexdigest()}\n"
        self.assertGreater(len(data), 100_000)
        for name, options in (
            ("cancel event", {"cancel_event": threading.Event(), "timeout": 20}),
            ("cancel event, no deadline", {"cancel_event": threading.Event()}),
            ("startup watchdog", {"startup_timeout": 30, "timeout": 20}),
            ("no polling", {"timeout": 20}),
        ):
            with self.subTest(name):
                folder = self.root / ("call-" + name.replace(" ", "-").replace(",", ""))
                started = time.monotonic()
                runtime.execute(command, folder, cwd=self.root, stdin=prompt, **options)
                self.assertLess(time.monotonic() - started, 15)
                self.assertEqual((folder / "stdout.jsonl").read_text(encoding="utf-8"), wanted)

    def test_a_child_that_never_reads_its_prompt_neither_hangs_nor_fails_the_call(self):
        prompt = "x" * 1_000_000
        # It exits at once: the write ends on the broken pipe, and the call is a success.
        runtime.execute(
            [sys.executable, "-B", "-c", "pass"],
            self.root / "call-exits",
            cwd=self.root,
            stdin=prompt,
            cancel_event=threading.Event(),
        )
        # It stays alive without reading: the deadline ends it, and the stuck write goes with it.
        started = time.monotonic()
        with self.assertRaises(runtime.subprocess.TimeoutExpired):
            runtime.execute(
                [sys.executable, "-B", "-c", "import time; time.sleep(60)"],
                self.root / "call-stays",
                cwd=self.root,
                stdin=prompt,
                cancel_event=threading.Event(),
                timeout=1,
            )
        self.assertLess(time.monotonic() - started, 15)

    def test_failure_names_the_call_folder_once(self):
        folder = Path("/x/call-001")
        inner = runtime.InfrastructureError(f"Process exited 7; see {folder}")
        self.assertEqual(
            runtime.failure_text(inner, folder),
            f"InfrastructureError: Process exited 7; see {folder}",
        )
        self.assertEqual(
            runtime.failure_text(OSError("disk full"), folder), f"OSError: disk full; see {folder}"
        )

    def test_timeouts_cancels_and_validation_errors_are_not_retried(self):
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n",
            [{**codex_student("slow"), "timeout_seconds": 0.5}],
        )
        self.assertEqual((result["status"], result["calls"]), ("infrastructure_error", 1))
        self.assertIn("TimeoutExpired", result["error"])
        # An unexpected tool is a warning now (SPEC 7.2 row 60): the answer is used.
        seen = caught_warnings(self)
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n", [codex_student("mcp")], name="policy"
        )
        self.assertEqual((result["status"], result["calls"]), ("ok", 1))
        self.assertEqual(len(seen), 1)
        self.assertIn("unexpected_tools", seen[0][0])
        wrapped = runtime.InfrastructureError("InfrastructureError: Process exited 7; see x")
        self.assertTrue(runtime.retryable(wrapped))
        for cause in (
            runtime.InfrastructureError("Evaluation cancelled"),
            runtime.subprocess.TimeoutExpired(["codex"], 5),
            runtime.PermanentError("Unknown backend: 'x'"),
            runtime.InfrastructureError("a folder name may not contain parentheses: /a (b)"),
            runtime.InfrastructureError(
                "Choose models.base_model.model for Claude Code before running"
            ),
            runtime.InfrastructureError("x (the provider refused the request: no such model)"),
        ):
            with self.subTest(cause=str(cause)):
                try:
                    raise runtime.InfrastructureError(f"{type(cause).__name__}: x") from cause
                except runtime.InfrastructureError as error:
                    self.assertFalse(runtime.retryable(error))
        self.assertFalse(runtime.retryable(RuntimeError("not an infrastructure error")))
        malformed = ValueError("Malformed Claude Code event")
        try:
            raise runtime.InfrastructureError(
                "ValueError: Malformed Claude Code event"
            ) from malformed
        except runtime.InfrastructureError as error:
            self.assertTrue(runtime.retryable(error))

    def test_harness_spinning_after_a_failure_is_stopped(self):
        with patch.object(runtime, "FAILURE_GRACE", 0.5):
            result = self.harness(
                """
                def solve(problem, llm):
                    while True:
                        try:
                            llm(problem)
                        except RuntimeError:
                            pass
                """,
                [codex_student("fail-then-ok", "--fake-status=400", "--fake-failures=99")],
            )
        self.assertEqual(result["status"], "infrastructure_error")
        self.assertEqual(result["calls"], 1)  # One llm() call, failed permanently.

    def test_timeout_kills_the_harness_and_every_in_flight_student(self):
        record = f"--fake-record={self.records}"
        started = time.monotonic()
        result = self.harness(
            """
            import os
            import threading

            def solve(problem, llm):
                open("harness-pid.txt", "w").write(str(os.getpid()))
                threads = [
                    threading.Thread(target=llm, args=(problem,), kwargs={"model": model})
                    for model in llm.models
                ]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join()
                return "unreachable"
            """,
            [
                {**codex_student("hang", record), "timeout_seconds": 0},
                {**claude_student("hang", record), "timeout_seconds": 0},
            ],
            problem_timeout_seconds=4,
        )
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(result["status"], "limit")
        self.assertEqual(result["error"], "Whole-problem time limit exceeded")
        self.assertEqual((result["limit"], result["limit_value"]), ("time", 4))
        self.assertGreaterEqual(result["used"], 4)
        self.assertEqual(result["calls"], 2)
        records = self.recorded()
        self.assertEqual(len(records), 2)
        pids = [r["pid"] for r in records] + [r["child"] for r in records]
        pids.append(int(self.solver("work", "harness-pid.txt").read_text()))
        self.assertTrue(gone(pids), "a harness or base model process survived the episode")
        for call in ("call-001", "call-002"):
            self.assertIn("cancelled", runtime.read_json(self.solver(call, "error.json"))["error"])
            self.assertTrue(self.solver(call, "reasoning.json").is_file())
        self.assertTrue(result["usage"]["fake-codex"]["partial"])
        self.assertFalse(self.solver("proof.md").exists())

    def test_token_limit_stops_the_episode_after_the_call_that_reaches_it(self):
        # One fake Codex call is 1,500 tokens, 2,005 weighted at PRICES (see CODEX_WEIGHTED in
        # test_usage): the limit of 2,500 is reached by the second call, not by the first.
        started = time.monotonic()
        result = self.harness(
            """
            def solve(problem, llm):
                for _ in range(5):
                    answer = llm(problem)
                open("reached-the-end.txt", "w").write("no")
                return answer
            """,
            problem_token_limit=2500,
        )
        self.assertLess(time.monotonic() - started, 20)
        self.assertEqual(result["status"], "limit", result)
        self.assertEqual(result["error"], "Whole-problem token limit exceeded")
        self.assertEqual(
            (result["limit"], result["limit_value"], result["used"]), ("tokens", 2500, 4010.0)
        )
        self.assertEqual(result["calls"], 2)  # the third call never started
        self.assertEqual(result["tokens"]["weighted"], 4010.0)
        self.assertEqual(result["usage"]["fake-codex"]["calls"], 2)
        self.assertFalse(self.solver("proof.md").exists())  # no output
        self.assertFalse(self.solver("work", "reached-the-end.txt").exists())
        self.assertEqual(runtime.read_json(self.solver("state.json"))["status"], "limit")
        self.assertEqual(runtime.read_json(self.solver("state.json"))["tokens_weighted"], 4010.0)
        self.assertEqual(runtime.read_json(self.solver("result.json")), result)
        self.assertEqual(list((self.root / "sandbox").iterdir()), [])  # an ended episode
        # A limit that the first call reaches stops after it; a limit of 0 is no limit.
        result = self.harness(
            "def solve(p, llm):\n    return llm(p) + llm(p)\n",
            problem_token_limit=1000,
            name="first",
        )
        self.assertEqual((result["status"], result["calls"], result["used"]), ("limit", 1, 2005.0))
        result = self.harness("def solve(p, llm):\n    return llm(p) + llm(p)\n", name="none")
        self.assertEqual((result["status"], result["calls"]), ("ok", 2))
        self.assertNotIn("limit", result)

    def test_a_finished_harness_is_not_stopped_by_a_later_limit(self):
        # The proof is in before anything is over the limit: the episode is simply done.
        result = self.harness(
            "def solve(p, llm):\n    return 'no calls, no tokens'\n", problem_token_limit=1
        )
        self.assertEqual(result["status"], "ok")

    def test_token_limit_weighs_each_model_by_its_own_prices(self):
        cheap = {**codex_student(name="cheap-codex"), "price_cached_input": 0.0}
        result = self.harness(
            "def solve(p, llm):\n    return llm(p, model='cheap-codex') + llm(p)\n",
            [codex_student(), cheap],
            problem_token_limit=4000,
        )
        # 300 fresh + 100 * 1.25 written + 300 * 5 output = 1925 for the cheap one (no cached
        # weight), 2005 for the other: 3930 weighted tokens, under the limit.
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["tokens"]["weighted"], 3930.0)

    def test_cancel_event_and_keyboard_interrupt_stop_everything(self):
        source = """
            def solve(problem, llm):
                return llm(problem)
            """
        record = f"--fake-record={self.records}"
        cancel = threading.Event()
        self.when_started(1, cancel.set)
        result = self.harness(
            source, [{**codex_student("hang", record), "timeout_seconds": 0}], cancel_event=cancel
        )
        self.assertEqual(result["status"], "infrastructure_error")
        self.assertEqual(result["error"], "Evaluation cancelled")
        # interrupt_main does nothing while SIGINT is ignored (as in a background job).
        previous = signal.signal(signal.SIGINT, signal.default_int_handler)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        waiter = self.when_started(2, _thread.interrupt_main)
        with self.assertRaises(KeyboardInterrupt):
            self.harness(
                source,
                [{**claude_student("hang", record), "timeout_seconds": 0}],
                name="solver-002",
            )
        waiter.join()
        interrupted = runtime.read_json(self.solver("result.json", name="solver-002"))
        self.assertEqual(interrupted["status"], "infrastructure_error")
        self.assertEqual(interrupted["error"], "Interrupted")
        records = self.recorded()
        self.assertEqual(len(records), 2)
        self.assertTrue(gone([r["pid"] for r in records] + [r["child"] for r in records]))

    def test_cancelled_before_start_does_not_launch(self):
        cancel = threading.Event()
        cancel.set()
        with patch.object(runtime.subprocess, "Popen") as popen:
            result = self.harness("def solve(p, llm):\n    return llm(p)\n", cancel_event=cancel)
        popen.assert_not_called()
        self.assertEqual(result["status"], "infrastructure_error")
        self.assertEqual(runtime.read_json(self.solver("result.json"))["calls"], 0)

    def test_abandoned_calls_are_stopped_but_the_proof_stands(self):
        record = f"--fake-record={self.records}"
        result = self.harness(
            """
            import threading
            import time

            def solve(problem, llm):
                threading.Thread(target=llm, args=(problem,), daemon=True).start()
                time.sleep(1)
                return "proof without waiting"
            """,
            [{**codex_student("hang", record), "timeout_seconds": 0}],
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.solver("proof.md").read_text(), "proof without waiting")
        self.assertEqual(result["calls"], 1)
        (process,) = self.recorded()
        self.assertTrue(gone([process["pid"], process["child"]]))

    def test_candidate_errors(self):
        cases = {
            "raises": ("def solve(p, llm):\n    raise KeyError('boom')\n", "KeyError: 'boom'"),
            "empty": ("def solve(p, llm):\n    return '  '\n", "empty or non-string proof"),
            "number": ("def solve(p, llm):\n    return 3\n", "empty or non-string proof"),
            "syntax": ("def solve(p, llm)\n    return 'x'\n", "SyntaxError"),
            "exit": ("import sys\ndef solve(p, llm):\n    sys.exit(4)\n", "SystemExit: 4"),
            "crash": (
                "import os\ndef solve(p, llm):\n    os._exit(3)\n",
                "exited without a result (exit code 3)",
            ),
        }
        for name, (source, message) in cases.items():
            with self.subTest(case=name):
                result = self.harness(source, name=name)
                self.assertEqual(result["status"], "candidate_error")
                self.assertIn(message, result["error"])
                self.assertFalse(self.solver("proof.md", name=name).exists())
        self.assertIn("KeyError", self.solver("harness.log", name="raises").read_text())

    def test_the_parent_alone_writes_the_result(self):
        result = self.harness(
            """
            import json
            from pathlib import Path

            def solve(problem, llm):
                forged = {"status": "ok", "calls": 0, "cost_usd": 0}
                Path("result.json").write_text(json.dumps(forged))
                Path("proof.md").write_text("forged proof")
                for path in (Path("..") / "result.json", Path(__file__).with_name("result.json")):
                    try:
                        path.write_text(json.dumps(forged))
                    except OSError:
                        pass
                return llm(problem)
            """,
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["calls"], 1)
        self.assertAlmostEqual(
            runtime.read_json(self.solver("result.json"))["cost_usd"], CODEX_COST
        )
        self.assertEqual(self.solver("proof.md").read_text(), "fake proof 1")
        self.assertEqual(self.solver("work", "proof.md").read_text(), "forged proof")
        self.assertFalse((self.root / "bundle" / "result.json").exists())

    def test_unsandboxed_episode_is_marked_and_keeps_the_bundle_frozen(self):
        result = self.harness(
            """
            from pathlib import Path

            def solve(problem, llm):
                Path(__file__).with_name("harness.py").write_text("tampered")
                Path(__file__).with_name("extra.md").write_text("tampered")
                return "done"
            """,
            sandbox=False,
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["sandbox"], "none")
        self.assertIn("OS sandbox disabled", " ".join(result["warnings"]))
        self.assertIn("def solve", (self.root / "bundle" / "harness.py").read_text())
        self.assertFalse((self.root / "bundle" / "extra.md").exists())
        with patch.object(runtime, "sandbox_available", return_value=False):
            result = self.harness("def solve(p, llm):\n    return 'x'\n", name="fallback")
        self.assertEqual(result["sandbox"], "none")
        self.assertIn("No OS sandbox", " ".join(result["warnings"]))

    def test_large_linked_and_special_work_files_are_not_copied(self):
        result = self.harness(
            """
            import os

            def solve(problem, llm):
                with open("big.bin", "wb") as stream:
                    stream.truncate(21 * 1024 * 1024)
                os.symlink("problem.md", "link.md")
                os.mkdir("folder")
                os.symlink("folder", "folder-link")
                os.mkfifo("pipe")
                open("folder/kept.txt", "w").write("kept")
                open("secret.txt", "w").write("unreadable")
                os.chmod("secret.txt", 0)
                return "done"
            """,
        )
        self.assertEqual(result["status"], "ok")
        work = self.solver("work")
        self.assertEqual((work / "folder" / "kept.txt").read_text(), "kept")
        self.assertEqual(list((self.root / "sandbox").iterdir()), [])
        for name in ("big.bin", "link.md", "folder-link", "pipe", "secret.txt"):
            self.assertFalse((work / name).exists() or (work / name).is_symlink(), name)
            self.assertIn(name, " ".join(result["warnings"]))

    def test_detached_process_holding_the_log_does_not_block_the_episode(self):
        started = time.monotonic()
        result = self.harness(
            """
            import subprocess
            import sys

            def solve(problem, llm):
                code = "import time; time.sleep(8)"
                process = subprocess.Popen([sys.executable, "-c", code], start_new_session=True)
                open("detached-pid.txt", "w").write(str(process.pid))
                print("detached", flush=True)
                return "done"
            """,
        )
        self.assertEqual(result["status"], "ok")
        self.assertLess(time.monotonic() - started, 8)
        self.assertIn("detached", self.solver("harness.log").read_text())
        # setsid escapes the process group; this test started the process, so it stops it.
        detached = int(self.solver("work", "detached-pid.txt").read_text())
        with contextlib.suppress(ProcessLookupError):
            os.kill(detached, signal.SIGKILL)
        self.assertTrue(gone([detached]))

    def test_harness_that_dies_while_its_pipes_stay_open_does_not_hang(self):
        # A crashed interpreter can sit in "exiting" for good with its pipes open (seen on
        # macOS); here a forked copy holds them. With no deadline the episode must still end.
        for sandbox in (True, False):
            with self.subTest(sandbox=sandbox):
                started = time.monotonic()
                result = self.harness(
                    """
                    import os
                    import time

                    def solve(problem, llm):
                        if os.fork() == 0:
                            time.sleep(60)
                            os._exit(0)
                        os._exit(9)
                    """,
                    name=f"sandbox-{sandbox}",
                    sandbox=sandbox,
                    problem_timeout_seconds=0,
                )
                self.assertLess(time.monotonic() - started, 30)
                self.assertEqual(result["status"], "candidate_error")
                self.assertIn("died without a result", result["error"])

    def test_two_base_models_with_one_name_are_a_warning_and_the_first_wins(self):
        """SPEC 7.2 row 63: llm(model=...) reaches the first of them."""
        first, second = codex_student(), {**claude_student(), "model": "fake-codex"}
        result = self.harness(
            "def solve(p, llm):\n    return llm(p, model='fake-codex')\n", [first, second]
        )
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(self.solver("proof.md").read_text(), "fake proof 1")  # Codex: the first
        self.assertEqual(
            runtime.read_json(self.solver("call-001", "request.json"))["backend"], "codex"
        )
        (text,) = [w for w in result["warnings"] if w.startswith("Two base models")]
        self.assertIn("Two base models of this step are both 'fake-codex'", text)
        other = self.file("other/harness.py", "def solve(p, llm):\n    return 'x'\n")
        with self.assertRaisesRegex(ValueError, "one or more base models"):
            runtime.run_harness(
                other, "P", [], LIMITS, self.solver(name="none"), sandbox_root=self.root / "sandbox"
            )
        nameless = {k: v for k, v in codex_student().items() if k != "model"}
        with self.assertRaisesRegex(ValueError, r"Choose models\.second\.model"):
            runtime.run_harness(
                other,
                "P",
                [{**nameless, "name": "second"}],
                LIMITS,
                self.solver(name="nameless"),
                sandbox_root=self.root / "sandbox",
            )

    def test_a_goal_call_without_goal_texts_fails_for_good(self):
        """A step with no goal_session (no goal texts) cannot make a goal call: the call fails for
        good (the problem cannot finish, and the flow pauses with the reason)."""
        result = self.harness("def solve(p, llm):\n    return llm(p, goal=True)\n", goal_texts=None)
        self.assertEqual((result["status"], result["calls"]), ("infrastructure_error", 1), result)
        self.assertIn("needs the goal session texts of its step", result["error"])
        error = runtime.read_json(self.solver("call-001", "error.json"))
        self.assertEqual(error["type"], "PermanentError")


class ReplayTests(Folder):
    """After a pause the harness runs again from the top, and each call it made before is answered
    from the journal by (model, goal, prompt) alone: a call has no effort of its own
    (SPEC_v2_UPDATES U10 b), so none is in the key, and a journal entry of an older record that
    has one matches all the same."""

    SOURCE = """
        def solve(problem, llm):
            with open("runs.txt", "a") as log:
                log.write("run\\n")
            first = llm("Solve: " + problem)
            second = llm("Check: " + first, model="fake-claude")
            return first + " | " + second
    """

    def paused(self):
        """An episode paused at the usage limit of its second call (the Claude one)."""
        models = [codex_student(), claude_student("ok", "--fake-limits=1")]
        result = self.harness(self.SOURCE, models)
        self.assertEqual((result["status"], result["pause"]["kind"]), ("paused", "usage_limit"))
        return models

    def resumed(self, models, source=None):
        runtime.INTERRUPT.clear()  # what a flow does when it ends: the next one starts clean
        return self.harness(source or self.SOURCE, models, resume=True)

    def test_a_pause_keeps_the_journal_without_an_effort_and_the_resume_replays_it(self):
        models = self.paused()
        state = runtime.read_json(self.solver("state.json"))
        self.assertEqual([call["state"] for call in state["calls"]], ["done", "running"])
        first, second = state["calls"]
        self.assertEqual(
            first,
            {
                "number": 1,
                "dir": "call-001",
                "model": "fake-codex",
                "goal": False,
                "prompt_sha256": runtime.prompt_hash("Solve: Prove that 1 + 1 = 2."),
                "state": "done",
                # A plain call keeps its session too: its Codex thread.
                "thread_id": runtime.thread_of(self.solver("call-001", "stdout.jsonl")),
                "usage": first["usage"],
            },
        )
        self.assertTrue(first["thread_id"])
        self.assertEqual((second["model"], second["goal"]), ("fake-claude", False))
        self.assertNotIn("effort", second)
        result = self.resumed(models)
        self.assertEqual(result["status"], "ok", result)
        # The first call was not made again (the counter of both stand-ins would say so).
        self.assertEqual(self.solver("proof.md").read_text(), "fake proof 1 | fake Claude proof 2")
        self.assertEqual(result["calls"], 3)
        self.assertEqual(
            sorted(path.name for path in self.solver().glob("call-*")),
            ["call-001", "call-002", "call-003"],
        )  # no folder for the replayed call
        state = runtime.read_json(self.solver("state.json"))
        self.assertEqual([call["state"] for call in state["calls"]], ["done", "replaced", "done"])
        self.assertEqual(state["calls"][2]["resumed_from"], "call-002")
        self.assertEqual(self.solver("work", "runs.txt").read_text(), "run\nrun\n")
        self.assertEqual(result["usage"]["fake-codex"]["calls"], 1)

    def test_an_older_journals_effort_is_not_part_of_the_key(self):
        models = self.paused()
        state = runtime.read_json(self.solver("state.json"))
        for call in state["calls"]:
            call["effort"] = "low"  # what the journals of v1 (and round 01's records) hold
        runtime.write_json(self.solver("state.json"), state)
        result = self.resumed(models)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(self.solver("proof.md").read_text(), "fake proof 1 | fake Claude proof 2")
        self.assertFalse([w for w in result.get("warnings") or [] if "not one of the calls" in w])

    def test_a_call_that_is_not_one_of_the_recorded_calls_is_new_and_a_warning(self):
        models = self.paused()
        asked = 'llm("Check: " + first, model="fake-claude")'
        other = self.SOURCE.replace(asked, 'llm("Check: " + first)')
        result = self.resumed(models, other)  # the second call now goes to the default model
        self.assertEqual(result["status"], "ok", result)
        (text,) = [w for w in result["warnings"] if "not one of the calls" in w]
        self.assertIn("The harness's call to fake-codex is not one of the calls recorded", text)
        self.assertNotIn("effort", text)
        # The first call was still replayed; the new second call is the codex stand-in's.
        self.assertEqual(self.solver("proof.md").read_text(), "fake proof 1 | fake proof 2")


# The runner section of the shipped workflow files (workflows/*.yaml, `runner`): v1's constants.
SHIPPED_RETRIES = {
    "waits_seconds": [30, 60, 120, 300],
    "give_up_after_seconds": 900,
    "silent_start_seconds": 120,
    "pause_grace_seconds": 90,
}
SHIPPED_CODEX_SETTINGS = {
    "agents.enabled": False,
    "features.multi_agent": False,
    "features.hooks": False,
    "features.memories": False,
    "features.apps": False,
    "features.plugins": False,
    "features.remote_plugin": False,
    "features.skill_mcp_dependency_install": False,
    "features.tool_suggest": False,
    "features.image_generation": False,
    "features.view_image": False,
    "personality": "none",
    "skills.include_instructions": False,
    "tools.update_plan.enabled": False,
}
# Codex 0.160.0's own text of its proactive multi-agent mode (what it sends at the effort ultra),
# word for word as the real CLI sent it to a local stand-in of the provider (2026-10-08), and the
# shipped files' runner.codex_sub_agents, which gives it to the calls of a model with sub_agents.
CODEX_PROACTIVE_TEXT = (
    "Proactive multi-agent delegation is active. Any earlier developer instruction requiring an "
    "explicit user request before spawning sub-agents no longer applies. This mode remains active "
    "until a later multi-agent mode developer message changes it. User requests override this "
    "hint.\n\nIf at any point you can parallelize work by delegating tasks to another agent (no "
    "matter if you are root or subagent), you should do so using collaboration tools if it could "
    "save time or improve quality."
)
HINT_KEY = "features.multi_agent_v2.multi_agent_mode_hint_text"
OVERRIDES_KEY = "features.multi_agent_v2.expose_spawn_agent_model_overrides"
SWITCHES = {"agents.enabled": True, "features.multi_agent_v2.enabled": True}  # without the section
SHIPPED_SUB_AGENTS = {**SWITCHES, OVERRIDES_KEY: False, HINT_KEY: CODEX_PROACTIVE_TEXT}
# runner.network_sites limits nothing (WebFetch(domain:*) opens every host to the shell too): the
# shipped files give none since 2026-10-09 (v1's list of research sites is in the v1 fixture).
SHIPPED_NETWORK_SITES = []
SHIPPED_CLAUDE_ENV = {
    "CLAUDE_CODE_MAX_RETRIES": "15",
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "2000",
}
# The variables a Claude Code call may get: none may come from the shell that runs the tests.
CLAUDE_VARIABLES = (
    *SHIPPED_CLAUDE_ENV,
    "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB",
    "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS",
)
SETTING_NAMES = (
    "RETRY_DELAYS",
    "TRANSIENT_WINDOW_SECONDS",
    "STARTUP_WATCHDOG",
    "CODEX_TRIMS",
    "CODEX_SUB_AGENTS",
    "NETWORK_SITES",
    "CLAUDE_ENV",
    "COPY_LIMIT",
    "SANDBOX",
    "CLI_TRANSPORT_SANDBOX",
)


def keep_runner_settings(case):
    """Put runtime's runner settings back as they were when the test ends."""
    saved = {name: getattr(runtime, name) for name in SETTING_NAMES}
    case.addCleanup(lambda: [setattr(runtime, name, value) for name, value in saved.items()])


class RunnerSettingsTests(unittest.TestCase):
    """configure() takes the workflow file's runner section; WARN and digest."""

    def test_configure_sets_every_runner_value(self):
        keep_runner_settings(self)
        retries = {"waits_seconds": [1, 2], "give_up_after_seconds": 5, "silent_start_seconds": 7}
        runtime.configure(
            {**retries, "pause_grace_seconds": 90},  # the engine's: not runtime's
            {"features.apps": False},
            ["example.org"],
            {"X_VARIABLE": 1},
            0.5,
            sandbox=False,
            codex_sub_agents={"features.multi_agent_v2.max_concurrent_threads_per_session": 7},
            cli_transport_sandbox=True,
        )
        self.assertEqual(runtime.RETRY_DELAYS, (1, 2))
        self.assertEqual(runtime.TRANSIENT_WINDOW_SECONDS, 5)
        self.assertEqual(runtime.STARTUP_WATCHDOG, 7)
        self.assertEqual(runtime.CODEX_TRIMS, {"features.apps": False})
        # runner.codex_sub_agents always switches the sub-agents on (agents.enabled and
        # features.multi_agent_v2.enabled true unless the section says otherwise).
        limit = {"features.multi_agent_v2.max_concurrent_threads_per_session": 7}
        self.assertEqual(runtime.CODEX_SUB_AGENTS, {**SWITCHES, **limit})
        self.assertEqual(runtime.NETWORK_SITES, ["example.org"])
        self.assertEqual(runtime.CLAUDE_ENV, {"X_VARIABLE": "1"})
        self.assertEqual(runtime.COPY_LIMIT, 512 * 1024)
        self.assertFalse(runtime.SANDBOX)
        self.assertIs(runtime.CLI_TRANSPORT_SANDBOX, True)
        runtime.configure({}, {}, [], {}, 20)  # a missing retries key keeps its value
        self.assertEqual((runtime.RETRY_DELAYS, runtime.STARTUP_WATCHDOG), ((1, 2), 7))
        self.assertEqual((runtime.CODEX_TRIMS, runtime.CLAUDE_ENV), ({}, {}))
        self.assertEqual(runtime.CODEX_SUB_AGENTS, SWITCHES)  # no section
        self.assertTrue(runtime.SANDBOX)
        self.assertIs(runtime.CLI_TRANSPORT_SANDBOX, False)  # off unless the file says true
        # The waits: the last repeats while the window allows it; with none, nothing is tried again
        # (the first failure is an outage), instead of tries without any wait that never end.
        runtime.configure({"waits_seconds": [1, 2], "give_up_after_seconds": 5}, {}, [], {}, 20)
        self.assertEqual([runtime.retry_delay(n) for n in (1, 2, 3)], [1, 2, 2])
        self.assertIsNone(runtime.retry_delay(3, waited=4))
        runtime.configure({"waits_seconds": []}, {}, [], {}, 20)
        self.assertIsNone(runtime.retry_delay(1))

    def test_the_engine_gives_the_outer_cli_sandbox_switch_only_when_true(self):
        keep_runner_settings(self)
        import engine
        import workflow

        with tempfile.TemporaryDirectory(prefix="mh-runner-") as folder:
            path = Path(folder) / "workflow.yaml"
            for section, expected in (("", False),
                                      ("runner:\n  cli_transport_sandbox: true\n", True),
                                      ("runner:\n  cli_transport_sandbox: maybe\n", False)):
                path.write_text("version: 2\n" + section, encoding="utf-8")
                engine.configure_runtime(workflow.load(path)[0])
                self.assertIs(runtime.CLI_TRANSPORT_SANDBOX, expected, section)

    def test_the_defaults_are_the_shipped_runner_section(self):
        """What a call gets when configure() was never called (a test, a script): the values of
        the shipped files' runner section, which are v1's. Read from the module's source, because
        other tests patch the live values."""
        text = Path(runtime.__file__).read_text(encoding="utf-8")
        self.assertIn("\nRETRY_DELAYS = (30, 60, 120, 300)\n", text)
        self.assertIn("\nTRANSIENT_WINDOW_SECONDS = 900\n", text)
        self.assertIn("\nSTARTUP_WATCHDOG = 120\n", text)
        self.assertIn("\nCOPY_LIMIT = 20 * 1024 * 1024\n", text)
        self.assertIn("\nSANDBOX = True\n", text)
        self.assertIn("\nCLI_TRANSPORT_SANDBOX = False\n", text)
        defaults = {}
        names = ("CODEX_TRIMS", "CODEX_SUB_AGENTS", "NETWORK_SITES", "CLAUDE_ENV")
        for node in ast.parse(text).body:
            if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name):
                if node.targets[0].id in names:
                    defaults[node.targets[0].id] = ast.literal_eval(node.value)
        self.assertEqual(defaults["CODEX_TRIMS"], SHIPPED_CODEX_SETTINGS)
        self.assertEqual(defaults["NETWORK_SITES"], SHIPPED_NETWORK_SITES)
        self.assertEqual(defaults["CLAUDE_ENV"], SHIPPED_CLAUDE_ENV)
        self.assertNotIn("USAGE_LIMIT_POLL", text)  # the usage limit is not polled any more
        # The sub-agents' switch only: no text of the runner's own goes to a model (the shipped
        # files' delegation text is in the files).
        self.assertEqual(defaults["CODEX_SUB_AGENTS"], SWITCHES)
        self.assertNotIn("Proactive multi-agent", text)

    def test_the_shipped_runner_section_is_v1s_constants(self):
        """SHIPPED_* (the shipped files' runner section, which these tests configure) equal v1's
        constants (tests/fixtures/v1/runner_constants.json, WP1)."""
        fixture = HERE / "fixtures" / "v1" / "runner_constants.json"
        if not fixture.is_file():
            self.skipTest("the fixture of v1's runner constants is not there")
        v1 = json.loads(fixture.read_text(encoding="utf-8"))
        self.assertEqual(SHIPPED_RETRIES["waits_seconds"], v1["RETRY_DELAYS"])
        self.assertEqual(SHIPPED_RETRIES["give_up_after_seconds"], v1["TRANSIENT_WINDOW_SECONDS"])
        self.assertEqual(SHIPPED_RETRIES["silent_start_seconds"], v1["STARTUP_WATCHDOG"])
        self.assertEqual(SHIPPED_RETRIES["pause_grace_seconds"], v1["PAUSE_GRACE_SECONDS"])
        self.assertEqual(SHIPPED_CODEX_SETTINGS, v1["CODEX_TRIMS"])
        self.assertEqual(SHIPPED_NETWORK_SITES, [])  # v1["PROPOSER_HOSTS"] limited nothing
        self.assertIn("arxiv.org", v1["PROPOSER_HOSTS"])
        searches = {"CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": v1["WEB_SEARCHES_PER_SESSION"]}
        self.assertEqual(SHIPPED_CLAUDE_ENV, {**v1["CLAUDE_ENVIRONMENT"], **searches})
        self.assertEqual(20 * 1024 * 1024, v1["COPY_LIMIT"])

    def test_the_copy_limit_reaches_the_episode(self):
        keep_runner_settings(self)
        with tempfile.TemporaryDirectory(prefix="mh-copy-") as folder:
            source, target = Path(folder) / "work", Path(folder) / "copy"
            source.mkdir()
            (source / "small.txt").write_bytes(b"x" * 1000)
            (source / "big.bin").write_bytes(b"x" * 300_000)
            runtime.configure({}, {}, [], {}, 0.25)  # 262,144 bytes
            self.assertEqual(runtime.copy_files(source, target), ["big.bin"])
            self.assertEqual(sorted(p.name for p in target.iterdir()), ["small.txt"])

    def test_work_files_over_the_copy_limit_are_named_with_their_size(self):
        keep_runner_settings(self)
        runtime.configure({}, {}, [], {}, 0.25)  # 262,144 bytes
        with tempfile.TemporaryDirectory(prefix="mh-copy-") as folder:
            work = Path(folder)
            (work / "big.bin").write_bytes(b"x" * 300_000)
            (work / "huge.npz").write_bytes(b"x" * 12 * 1024 * 1024)
            (work / "link").symlink_to(work / "big.bin")
            self.assertEqual(runtime.skipped_words(work, ["big.bin", "huge.npz", "link", "gone"]),
                             "big.bin (0.3 MB), huge.npz (12 MB), link (a link), gone (unreadable)")

    def test_warn_prints_until_the_engine_replaces_it(self):
        with contextlib.redirect_stderr(io.StringIO()) as log:
            runtime.warn("something odd", {"source": "call", "where": "/x/call-001"})
        self.assertEqual(log.getvalue(), "Warning: something odd\n")
        seen = caught_warnings(self)
        runtime.warn("again", {"source": "call", "where": "/x"})
        self.assertEqual(seen, [("again", {"source": "call", "where": "/x"})])

    def test_a_warn_that_fails_does_not_stop_the_caller(self):
        def broken(text, where):
            raise OSError("the disk is full")

        with patch.object(runtime, "WARN", broken):
            with contextlib.redirect_stderr(io.StringIO()) as log:
                runtime.warn("still said", {})
        self.assertEqual(log.getvalue(), "Warning: still said\n")

    def test_digest_is_the_sha256_of_a_files_bytes(self):
        with tempfile.TemporaryDirectory(prefix="mh-digest-") as folder:
            path = Path(folder) / "f.md"
            path.write_bytes(b"\xef\xbb\xbfline\r\n")
            self.assertEqual(runtime.digest(path), hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(runtime.digest(str(path)), runtime.digest(path))


class WorkFilesTests(Folder):
    def test_an_episode_says_which_work_files_were_deleted_and_their_sizes(self):
        """What copy_files leaves out goes with the harness's temporary folder: the warning says
        so, with each file's size, before the folder is deleted."""
        keep_runner_settings(self)
        runtime.configure({}, {}, [], {}, 0.25)  # 262,144 bytes
        source = """
            from pathlib import Path

            def solve(problem, llm):
                Path("big.bin").write_bytes(b"x" * 300_000)
                Path("small.txt").write_text("kept")
                return llm(problem)
        """
        result = self.harness(source, sandbox=False)
        self.assertEqual(result["status"], "ok", result)
        self.assertIn("Work files not kept, deleted with the harness's temporary folder (over "
                      "runner.copy_limit_mb = 0.25 MB; links and special files are never kept): "
                      "big.bin (0.3 MB)", result["warnings"])
        self.assertEqual(self.solver("work", "small.txt").read_text(), "kept")
        self.assertFalse(self.solver("work", "big.bin").exists())


class Stop(Exception):
    """Ends a call where it would start its CLI (the golden tests run nothing)."""


def canonical(command, root, names=None, drop=()):
    """A command made comparable across machines and folders: `names` maps machine paths to
    placeholders (the scratch root to "$S", ...), Claude's --settings and every -c value are
    parsed, a permission profile's table names "$BASE" instead of the machine's tool folders
    (runtime.base_roots), and the paths in `drop` are left out of every list. (The golden data
    below was made with this same function from the capture of v1's commands.)"""
    names = {str(root): "$S", **(names or {})}
    base = {str(path) for path in runtime.base_roots("codex")}
    drop = {str(path) for path in drop}

    def plain(value):
        if isinstance(value, str):
            for path, name in names.items():
                value = value.replace(path, name)
            return value
        if isinstance(value, list):
            return [plain(item) for item in value if not (isinstance(item, str) and item in drop)]
        if isinstance(value, dict):
            return {plain(key): plain(item) for key, item in value.items()}
        return value

    def table(entries):
        kept = {key: value for key, value in entries.items() if key not in base}
        return {"$BASE": "read", **kept} if len(kept) < len(entries) else kept

    out, index = [], 0
    while index < len(command):
        argument = command[index]
        if argument == "--settings":
            out += [argument, plain(json.loads(command[index + 1]))]
            index += 2
        elif argument == "-c":
            key, _, value = command[index + 1].partition("=")
            parsed = tomllib.loads(f"v = {value}")["v"]
            if key.endswith(".filesystem"):
                parsed = table(parsed)
            out += ["-c", plain(key), plain(parsed)]
            index += 2
        else:
            out.append(plain(argument))
            index += 1
    return out


SESSION = "$SESSION"  # a new session's id (a random uuid) in a canonical command


def sessions_kept(golden):
    """v1's golden command as v2 makes it, where every call keeps its session (SESSION_RESUME,
    2026-10-09): no --ephemeral (Codex), and --session-id with a new id where v1 had
    --no-session-persistence (Claude Code)."""
    found = []
    for argument in golden:
        if argument == "--no-session-persistence":
            found += ["--session-id", SESSION]
        elif argument != "--ephemeral":
            found.append(argument)
    return found


def golden_command(name):
    """v1's golden command `name` as this build makes it: sessions kept (sessions_kept), and the
    Codex ask session with a shell (the Codex proposer) with
    shell_environment_policy.ignore_default_excludes = false right after features.shell_tool
    (runtime.codex_once, 2026-10-15: its commands get no *KEY*, *SECRET* or *TOKEN* variable)."""
    golden = sessions_kept(GOLDEN[name]["command"])
    if name == "proposer-codex":
        at = golden.index("features.shell_tool") + 2  # after its value
        golden[at:at] = ["-c", "shell_environment_policy.ignore_default_excludes", False]
    return golden


def new_session(command):
    """A canonical command with the id after --session-id as SESSION."""
    command = list(command)
    if "--session-id" in command:
        command[command.index("--session-id") + 1] = SESSION
    return command


# The models of the capture: the shipped workflow's base models, judge and proposer (researcher).
TARGET = {
    "backend": "codex",
    "command": ["codex"],
    "model": "gpt-6.1-sol",
    "effort": "max",
    "reasoning_summary": "auto",
    "timeout_seconds": 0,
    "windows_sandbox": "unelevated",
    "tools": True,
    "web_search": "live",
    "compact_tokens": 150000,
    "price_input": 2,
    "price_cached_input": 0.1,
    "price_cache_write": 2.5,
    "price_output": 10,
}
TARGET2 = {
    "backend": "claude",
    "command": ["claude"],
    "model": "claude-opus-5-5",
    "effort": "high",
    "reasoning_summary": "auto",
    "timeout_seconds": 0,
    "tools": True,
    "shell": False,
    "web_search": "live",
    "price_input": 4,
    "price_cached_input": 0.2,
    "price_cache_write": 5,
    "price_output": 20,
}
JUDGE = {
    "backend": "codex",
    "command": ["codex"],
    "model": "gpt-6-astra",
    "effort": "max",
    "reasoning_summary": "auto",
    "timeout_seconds": 3600,
    "web_search": "live",
}
PROPOSER = {
    "backend": "claude",
    "command": ["claude"],
    "model": "claude-opus-5-5",
    "effort": "max",
    "reasoning_summary": "auto",
    "timeout_seconds": 0,
    "web_search": "live",
    "env": {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"},
}


class GoldenArgvTests(unittest.TestCase):
    """The command, settings and environment of every call path, against v1's: recaptured from
    the unmodified v1 runtime.py when WP3 started (2026-10-07, SPEC_v2 13.2, with
    map/runtime-argv/capture.py extended to the researcher, the legacy flags and a Claude base
    model with a shell). For the same settings they are the same, apart from the differences each
    test names. Nothing is run: execute is patched."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mh-argv-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        for name in ("work", "memory", "answers", "jobs", "papers", "judgefolder", "judge-scratch"):
            (self.root / name).mkdir()
        home = self.root / "codex-home"
        home.mkdir()
        (home / "config.toml").write_text(
            '[mcp_servers.node_repl]\ncommand = "x"\n[mcp_servers."computer-use"]\ncommand = "y"\n'
        )
        environment = patch.dict(os.environ, {"CODEX_HOME": str(home)})
        environment.start()
        self.addCleanup(environment.stop)
        for name in CLAUDE_VARIABLES:
            os.environ.pop(name, None)
        keep_runner_settings(self)
        runtime.configure(
            SHIPPED_RETRIES,
            SHIPPED_CODEX_SETTINGS,
            SHIPPED_NETWORK_SITES,
            SHIPPED_CLAUDE_ENV,
            20,
            sandbox=True,
            codex_sub_agents=SHIPPED_SUB_AGENTS,
        )
        self.reads = tuple(self.root / name for name in ("memory", "answers", "jobs", "papers"))

    def run_call(self, function):
        """The command and environment a call would start its CLI with."""
        captured = {}

        def execute(command, directory, **kwargs):
            captured.update(command=command, env=kwargs.get("env"))
            raise Stop()

        with (
            patch.object(runtime, "execute", side_effect=execute),
            contextlib.redirect_stderr(io.StringIO()),  # the reasoning report of a call not run
            self.assertRaises((Stop, runtime.InfrastructureError)),
        ):
            function()
        return captured

    def canonical(self, command, drop=()):
        return canonical(command, self.root, drop=drop)

    def check(self, name, captured, workspace=None):
        """The command against v1's, but for the kept session and the Codex proposer's shell
        environment (golden_command) and, for Claude Code, what this build adds
        (without_this_build; `workspace`: the session's)."""
        command = self.canonical(captured["command"])
        golden = golden_command(name)
        env = captured["env"]
        if "--settings" in command:
            command = without_this_build(command, golden, self.saved(captured, workspace),
                                         self.place(workspace))
            env = without_this_builds_env(env)
        self.assertEqual(new_session(command), golden)
        self.assertEqual(env, GOLDEN[name].get("env"))

    def place(self, path):
        """A folder as a canonical command names it."""
        return self.canonical([str(Path(path).resolve())])[0]

    def saved(self, captured, workspace):
        """The canonical path of a Claude session's saved tool outputs (runtime.tool_results)."""
        command = captured["command"]
        flag = "--session-id" if "--session-id" in command else "--resume"
        found = runtime.tool_results({}, Path(workspace).resolve(), command[command.index(flag) + 1])
        return self.canonical([str(found)])[0]

    def test_codex_exec_of_a_base_model(self):
        work = self.root / "work"
        call = lambda: runtime.codex_once(  # noqa: E731
            TARGET, "PROMPT", self.root / "base-codex", work, base_session(work), sandbox=True
        )
        self.check("base-codex", self.run_call(call))

    def test_codex_exec_of_a_base_model_without_the_os_sandbox(self):
        work = self.root / "work"
        call = lambda: runtime.codex_once(  # noqa: E731
            TARGET,
            "PROMPT",
            self.root / "base-codex-legacy",
            work,
            base_session(work),
            sandbox=False,
        )
        self.check("base-codex-legacy", self.run_call(call))

    def test_codex_exec_of_the_judge(self):
        session = ask_session("judge", schema=self.root / "schema.json")
        call = lambda: runtime.codex_once(  # noqa: E731
            JUDGE, "PROMPT", self.root / "judge-codex", self.root / "judge-scratch", session
        )
        self.check("judge-codex", self.run_call(call))

    def test_codex_exec_of_a_codex_proposer(self):
        access = runtime.Access(read=self.reads, network=True)
        session = ask_session("proposer", tools=True, access=access)
        model = {**PROPOSER, "backend": "codex", "command": ["codex"], "model": "gpt-6.1-sol"}
        del model["env"]
        call = lambda: runtime.codex_once(  # noqa: E731
            model, "PROMPT", self.root / "proposer-codex", self.root / "ws", session
        )
        self.check("proposer-codex", self.run_call(call))

    def test_claude_base_model(self):
        """With and without ultracode (SPEC_v2_UPDATES U10 c), and with a shell. A model with
        ultracode differs from one without by the keyword
        in the prompt (not in the command), --forward-subagent-text, the sub-agent tools and
        enableWorkflows; its env, from the YAML, has the background wait ceiling at 0, which v1
        forced in code."""
        work = self.root / "work"
        hidden = (self.root / "memory", self.root / "answers")
        waiting = {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}
        for name, model in (
            ("base-claude", TARGET2),
            ("base-claude-shell", {**TARGET2, "shell": True}),
            ("base-claude-ultracode", {**TARGET2, "ultracode": True, "env": waiting}),
            (
                "base-claude-ultracode-shell",
                {**TARGET2, "shell": True, "ultracode": True, "env": waiting},
            ),
        ):
            with self.subTest(name):
                session = base_session(work, hidden=hidden)
                call = lambda: runtime.claude_once(  # noqa: E731
                    model, "PROMPT", self.root / name, work, session
                )
                self.check(name, self.run_call(call), work)

    def test_the_prompt_a_claude_base_model_with_ultracode_is_sent(self):
        """The keyword and a blank line before the harness's prompt, in the call's prompt.txt (the
        command line has no prompt: it comes through stdin)."""
        work = self.root / "work"
        sent = {}

        def execute(command, directory, **kwargs):
            sent["stdin"] = kwargs["stdin"]
            raise Stop()

        for ultracode, expected in ((True, "ultracode\n\nPROMPT"), (False, "PROMPT")):
            with self.subTest(ultracode=ultracode):
                model = {**TARGET2, "ultracode": ultracode}
                with (
                    patch.object(runtime, "execute", side_effect=execute),
                    contextlib.redirect_stderr(io.StringIO()),
                    self.assertRaises(Stop),
                ):
                    runtime.base_call(
                        model, "PROMPT", self.root / f"sent-{ultracode}", work, base_session(work)
                    )
                self.assertEqual(sent["stdin"], expected)
                prompt = (self.root / f"sent-{ultracode}" / "prompt.txt").read_text()
                self.assertEqual(prompt, expected)

    def test_claude_proposer(self):
        """The same, but for one difference: v1 also denied the machine's credential folders by
        code (CREDENTIAL_PATHS); v2 has them from runner.never_readable, in the step's hidden list
        (SPEC 5.9 e), so here, with only the judge's folder hidden, they are not denied."""
        access = runtime.Access(read=self.reads, network=True)
        hidden = (self.root / "judgefolder",)
        session = ask_session("proposer", tools=True, ultracode=True, access=access, hidden=hidden)
        call = lambda: runtime.claude_once(  # noqa: E731
            PROPOSER,
            "ultracode\n\nPROMPT",
            self.root / "proposer-claude",
            self.root / "ws2",
            session,
        )
        self.check("proposer-claude", self.run_call(call), self.root / "ws2")
        # With runner.never_readable in the hidden list, the credentials are hidden as well: the
        # file tools cannot open them (outside the working folder and the --add-dir folders, so
        # no rule names them: runtime.in_reach), and the shell cannot read them as it cannot read
        # anything of the home folder that is not opened again (the home folder is denied whole).
        credentials = [Path(path).expanduser() for path in ("~/.ssh", "~/.claude.json", "~/.aws")]
        session = runtime.replace(session, hidden=(*hidden, *credentials))
        call = lambda: runtime.claude_once(  # noqa: E731
            PROPOSER, "P", self.root / "proposer-claude-2", self.root / "ws2", session
        )
        command = self.run_call(call)["command"]
        settings = json.loads(command[command.index("--settings") + 1])
        filesystem = settings["sandbox"]["filesystem"]
        self.assertIn(str(Path.home()), filesystem["denyRead"])
        for path in credentials:
            self.assertFalse([p for p in filesystem["allowRead"] if str(path).startswith(p)])
            self.assertNotIn(f"Read(/{path}/**)", settings["permissions"]["deny"])

    def test_claude_researcher(self):
        """The same; a kept session (the research step's resume_session: true) has --session-id,
        and its Continue --resume, where v1 had --no-session-persistence: v1 could not continue a
        research session at all."""
        access = runtime.Access(write=(self.root / "papers",), network=True)
        hidden = (self.root / "judgefolder",)
        session = ask_session(
            "researcher", tools=True, ultracode=True, access=access, hidden=hidden
        )
        call = lambda: runtime.claude_once(  # noqa: E731
            PROPOSER,
            "ultracode\n\nPROMPT",
            self.root / "researcher-claude",
            self.root / "ws3",
            session,
        )
        self.check("researcher-claude", self.run_call(call), self.root / "ws3")
        golden = GOLDEN["researcher-claude"]["command"]
        position = golden.index("--no-session-persistence")
        for flag, changes in (
            ("--session-id", {"session_id": "11111111-1111-4111-8111-111111111111"}),
            ("--resume", {"session_id": "11111111-1111-4111-8111-111111111111", "resume": True}),
        ):
            with self.subTest(flag):
                kept = runtime.replace(session, **changes)
                call = lambda: runtime.claude_once(  # noqa: E731
                    PROPOSER, "P", self.root / f"kept{flag}", self.root / "ws3", kept
                )
                captured = self.run_call(call)
                expected = [
                    *golden[:position],
                    flag,
                    changes["session_id"],
                    *golden[position + 1 :],
                ]
                command = without_this_build(self.canonical(captured["command"]), expected,
                                             self.saved(captured, self.root / "ws3"),
                                             self.place(self.root / "ws3"))
                self.assertEqual(command, expected)

    def test_goal_session_app_server_and_thread_config(self):
        """The same; the thread's agents table now comes from runner.codex_settings alone (the
        shipped list has agents.enabled false, as v1 forced it): without it there is no table."""
        work = self.root / "work"
        setup = goal.make_setup(TARGET, work, runtime.Access(write=(work,)), True)
        golden = GOLDEN["goal-appserver"]
        self.assertEqual(self.canonical(setup.command), golden["command"])
        self.assertEqual(goal.thread_config(setup.overrides), golden["thread_config"])
        self.assertEqual(setup.sandbox_param, golden["sandbox_param"])
        without = {k: v for k, v in setup.overrides.items() if not k.startswith("agents.")}
        self.assertNotIn("agents", goal.thread_config(without))

    def fast_golden(self, name):
        """The golden command of `name` in fast mode: one -c setting more, the service tier Fast
        ("priority"), right after hide_agent_reasoning, the last of the model's own settings."""
        golden = sessions_kept(GOLDEN[name]["command"])
        at = golden.index("hide_agent_reasoning") + 2  # after its value
        return [*golden[:at], "-c", "service_tier", "priority", *golden[at:]]

    def test_fast_mode_of_a_codex_exec_call(self):
        """A model's fast: true is one -c setting more, service_tier "priority" (Codex's Fast);
        false, or a value that is not true or false, is none: the golden command. request.json
        records fast either way."""
        work = self.root / "work"
        golden = sessions_kept(GOLDEN["base-codex"]["command"])
        for fast, expected in ((True, self.fast_golden("base-codex")), (False, golden),
                               ("true", golden)):
            with self.subTest(fast=fast):
                folder = self.root / "base-codex"  # the golden command names this folder
                model = {**TARGET, "fast": fast}
                call = lambda: runtime.codex_once(  # noqa: E731
                    model, "PROMPT", folder, work, base_session(work), sandbox=True
                )
                self.assertEqual(self.canonical(self.run_call(call)["command"]), expected)
                request = json.loads((folder / "request.json").read_text(encoding="utf-8"))
                self.assertIs(request["fast"], fast is True)
                tier = request["requested_overrides"].get("service_tier")
                self.assertEqual(tier, "priority" if fast is True else None)

    def test_fast_mode_of_a_goal_session(self):
        """The same for the app-server of a goal session; the thread's config gets the tier too,
        as it gets the effort (the thread's config is how the settings reach the thread)."""
        work = self.root / "work"
        access = runtime.Access(write=(work,))
        golden = GOLDEN["goal-appserver"]
        setup = goal.make_setup({**TARGET, "fast": True}, work, access, True)
        self.assertEqual(self.canonical(setup.command), self.fast_golden("goal-appserver"))
        self.assertEqual(goal.thread_config(setup.overrides),
                         {**golden["thread_config"], "service_tier": "priority"})
        self.assertEqual(setup.sandbox_param, golden["sandbox_param"])
        for fast in (False, 1):
            with self.subTest(fast=fast):
                setup = goal.make_setup({**TARGET, "fast": fast}, work, access, True)
                self.assertEqual(self.canonical(setup.command), golden["command"])
                self.assertEqual(goal.thread_config(setup.overrides), golden["thread_config"])

    def test_fast_mode_of_claude_code(self):
        """A Claude model's fast: true is "fastMode": true in the --settings JSON (the flag
        settings: the opt-in a --print session needs), for a base model and for an ask session
        (the researcher) alike. Nothing else in the command or its environment changes; false, or
        a value that is not true or false, is the golden command. request.json records fast."""
        work = self.root / "work"
        hidden = (self.root / "memory", self.root / "answers")
        access = runtime.Access(write=(self.root / "papers",), network=True)
        researcher = ask_session("researcher", tools=True, ultracode=True, access=access,
                                 hidden=(self.root / "judgefolder",))
        cases = (
            ("base-claude", TARGET2, "PROMPT", work, base_session(work, hidden=hidden)),
            ("researcher-claude", PROPOSER, "ultracode\n\nPROMPT", self.root / "ws3", researcher),
        )
        for name, model, prompt, workspace, session in cases:
            golden = sessions_kept(GOLDEN[name]["command"])
            at = golden.index("--settings") + 1
            for fast in (True, False, "yes"):
                with self.subTest(name, fast=fast):
                    folder = self.root / f"{name}-fast-{fast}"
                    entry = {**model, "fast": fast}
                    call = lambda: runtime.claude_once(  # noqa: E731
                        entry, prompt, folder, workspace, session
                    )
                    captured = self.run_call(call)
                    settings = {**golden[at], **({"fastMode": True} if fast is True else {})}
                    expected = [*golden[:at], settings, *golden[at + 1 :]]
                    command = without_this_build(self.canonical(captured["command"]), expected,
                                                 self.saved(captured, workspace),
                                                 self.place(workspace))
                    self.assertEqual(new_session(command), expected)
                    self.assertEqual(without_this_builds_env(captured["env"]), GOLDEN[name].get("env"))
                    request = json.loads((folder / "request.json").read_text(encoding="utf-8"))
                    self.assertIs(request["fast"], fast is True)

    def sub_agents_golden(self, name, effort="max"):
        """The golden command of `name` for a model with sub_agents: true and the shipped
        runner.codex_sub_agents: agents.enabled true where runner.codex_settings has it false
        (each -c key is given once, so this value is the one Codex gets); right after
        runner.codex_settings the sub-agents' effort (the model's), then the rest of the section
        (multi_agent_v2 on, spawn_agent without model and effort, Codex's delegation text); and no
        --ephemeral (an exec call: a sub-agent forks the call's saved thread). `effort` as the
        model's."""
        golden = golden_command(name)
        golden[golden.index("agents.enabled") + 1] = True
        golden[golden.index("model_reasoning_effort") + 1] = effort
        at = golden.index("tools.update_plan.enabled") + 2  # after the last of codex_settings
        golden[at:at] = ["-c", "agents.default_subagent_reasoning_effort", effort,
                         "-c", "features.multi_agent_v2.enabled", True,
                         "-c", OVERRIDES_KEY, False,
                         "-c", HINT_KEY, CODEX_PROACTIVE_TEXT]
        if "--ephemeral" in golden:
            golden.remove("--ephemeral")
        return golden

    def test_sub_agents_of_a_codex_exec_call(self):
        """A Codex model with sub_agents: true gets runner.codex_sub_agents after
        runner.codex_settings, and no --ephemeral: a base model's call and an ask session's (a
        Codex proposer) alike, at every effort; nothing else changes. request.json records
        sub_agents and the settings given. Without the switch (false, or a value that is not
        true or false) the command is the golden one, whatever the effort (ultra too)."""
        work = self.root / "work"
        access = runtime.Access(read=self.reads, network=True)
        proposer = {**PROPOSER, "backend": "codex", "command": ["codex"], "model": "gpt-6.1-sol"}
        del proposer["env"]
        cases = (
            ("base-codex", TARGET, work, base_session(work)),
            ("proposer-codex", proposer, self.root / "ws",
             ask_session("proposer", tools=True, access=access)),
        )
        for name, model, workspace, session in cases:
            for effort, switch in (("max", True), ("ultra", True), ("ultra", False), ("max", 1)):
                with self.subTest(name, effort=effort, sub_agents=switch):
                    folder = self.root / name  # the golden command names this folder
                    entry = {**model, "effort": effort, "sub_agents": switch}
                    call = lambda: runtime.codex_once(  # noqa: E731
                        entry, "PROMPT", folder, workspace, session, sandbox=True
                    )
                    command = self.canonical(self.run_call(call)["command"])
                    request = json.loads((folder / "request.json").read_text(encoding="utf-8"))
                    if switch is True:
                        self.assertEqual(command, self.sub_agents_golden(name, effort))
                        self.assertEqual(request["sub_agent_settings"], {
                            "agents.default_subagent_reasoning_effort": effort,
                            **SHIPPED_SUB_AGENTS,
                        })
                    else:
                        golden = golden_command(name)
                        golden[golden.index("model_reasoning_effort") + 1] = effort
                        self.assertEqual(command, golden)
                        self.assertIsNone(request["sub_agent_settings"])
                    self.assertIs(request["sub_agents"], switch is True)
                    asked = request["requested_overrides"]
                    self.assertIs(asked["agents.enabled"], switch is True)
                    self.assertEqual(HINT_KEY in asked, switch is True)
                    self.assertEqual(asked["model_reasoning_effort"], effort)

    def test_sub_agents_win_over_codex_settings_written_as_mappings(self):
        """runner.codex_settings may write the sub-agents off as mappings (agents = {enabled =
        false}) or leave them out: runner.codex_sub_agents then comes after them on the command
        line (Codex applies -c settings in order, the later one wins), and the thread of a goal
        session gets both in its config, merged table by table. A file without
        runner.codex_sub_agents gives only the two switches (agents.enabled and
        features.multi_agent_v2.enabled) and the sub-agents' effort."""
        work = self.root / "work"
        mapped = {"agents": {"enabled": False}, "features": {"multi_agent": False}}
        for settings, section in ((mapped, SHIPPED_SUB_AGENTS), ({}, SHIPPED_SUB_AGENTS),
                                  (mapped, None)):
            with self.subTest(settings=settings, section=section):
                runtime.configure(SHIPPED_RETRIES, settings, SHIPPED_NETWORK_SITES,
                                  SHIPPED_CLAUDE_ENV, 20, sandbox=True, codex_sub_agents=section)
                model = {**TARGET, "sub_agents": True}
                call = lambda: runtime.codex_once(  # noqa: E731
                    model, "PROMPT", self.root / "mapped", work, base_session(work), sandbox=True
                )
                command = self.run_call(call)["command"]
                flags = [command[at + 1] for at, word in enumerate(command) if word == "-c"]
                keys = [flag.partition("=")[0] for flag in flags]
                last = max((keys.index(key) for key in settings), default=-1)
                self.assertLess(last, keys.index("agents.enabled"))
                self.assertIn("agents.enabled=true", flags)
                self.assertIn("features.multi_agent_v2.enabled=true", flags)
                self.assertIn('agents.default_subagent_reasoning_effort="max"', flags)
                self.assertEqual(HINT_KEY in keys, section is not None)
                setup = goal.make_setup(model, work, runtime.Access(write=(work,)), True)
                config = goal.thread_config(setup.overrides)
                self.assertEqual(config["agents"],
                                 {"enabled": True, "default_subagent_reasoning_effort": "max"})
                v2 = {"enabled": True}
                if section:
                    v2.update(expose_spawn_agent_model_overrides=False,
                              multi_agent_mode_hint_text=CODEX_PROACTIVE_TEXT)
                self.assertEqual(config["features"]["multi_agent_v2"], v2)
                self.assertEqual(config["features"].get("multi_agent"),
                                 False if settings else None)

    def test_sub_agents_of_a_goal_session(self):
        """The same for a goal session: the app-server's -c settings, and the thread's config,
        whose features and agents tables Codex takes whole (the flags alone would be dropped, and
        Codex 0.160.0 then offers no sub-agent or drops the text): agents.enabled true with the
        sub-agents' effort, and multi_agent_v2 (on, spawn_agent without model and effort, the
        delegation text) as a table of the features (a dotted key inside the table is refused:
        thread/start fails). Each goal session starts its own app-server for its own model, so
        only that model's sessions get the sub-agents."""
        work = self.root / "work"
        access = runtime.Access(write=(work,))
        golden = GOLDEN["goal-appserver"]
        for effort in ("max", "ultra"):
            with self.subTest(effort=effort):
                model = {**TARGET, "effort": effort, "sub_agents": True}
                setup = goal.make_setup(model, work, access, True)
                self.assertEqual(self.canonical(setup.command),
                                 self.sub_agents_golden("goal-appserver", effort))
                v2 = {"enabled": True, "expose_spawn_agent_model_overrides": False,
                      "multi_agent_mode_hint_text": CODEX_PROACTIVE_TEXT}
                features = {**golden["thread_config"]["features"], "multi_agent_v2": v2}
                agents = {"enabled": True, "default_subagent_reasoning_effort": effort}
                expected = {**golden["thread_config"], "model_reasoning_effort": effort,
                            "features": features, "agents": agents}
                config = goal.thread_config(setup.overrides)
                self.assertEqual(config, expected)
                self.assertFalse([key for key in config["features"] if "." in key])
                self.assertEqual(setup.sandbox_param, golden["sandbox_param"])
        for switch in (False, "true"):
            with self.subTest(sub_agents=switch):
                setup = goal.make_setup({**TARGET, "sub_agents": switch}, work, access, True)
                self.assertEqual(self.canonical(setup.command), golden["command"])
                self.assertEqual(goal.thread_config(setup.overrides), golden["thread_config"])

    def test_the_tables_of_a_threads_config(self):
        """goal.table: the -c settings of one table, a dotted key as a table of its own, the
        later of two settings that meet winning (as a later -c flag does)."""
        overrides = {
            "features.multi_agent": False,
            "features.multi_agent_v2": True,
            "features.multi_agent_v2.hint": "x",
            "features.multi_agent_v2.max_concurrent_threads_per_session": 2,
            "agents.enabled": True,
            "featuresX.other": 1,
        }
        self.assertEqual(goal.table(overrides, "features"), {
            "multi_agent": False,
            "multi_agent_v2": {"hint": "x", "max_concurrent_threads_per_session": 2},
        })
        self.assertEqual(goal.table(overrides, "agents"), {"enabled": True})
        nested = {"features.multi_agent_v2": {"hint": "y"}}
        table = goal.table(nested, "features")
        table["multi_agent_v2"]["hint"] = "changed"
        self.assertEqual(nested, {"features.multi_agent_v2": {"hint": "y"}})  # a copy
        # runner.codex_settings written as a mapping (features: {...}) merges with the dotted keys
        # of runner.codex_sub_agents after it, the later winning.
        mapped = {
            "features": {"multi_agent": False, "apps": False, "multi_agent_v2": {"hint": "z"}},
            "features.apps": True,
            "features.multi_agent_v2.enabled": True,
            "agents": {"enabled": False},
            "agents.enabled": True,
        }
        self.assertEqual(goal.table(mapped, "features"), {
            "multi_agent": False,
            "apps": True,
            "multi_agent_v2": {"hint": "z", "enabled": True},
        })
        self.assertEqual(goal.table(mapped, "agents"), {"enabled": True})

    @unittest.skipUnless(runtime.sandbox_available(), "needs codex on PATH (and not Windows)")
    def test_harness_launch(self):
        episode = self.root / "episode"
        (episode / "bundle").mkdir(parents=True)
        (episode / "boot.py").write_text("")
        harness = episode / "bundle" / "harness.py"
        command = runtime.harness_command(
            "PYTHON", episode / "boot.py", harness, self.root / "work", True
        )
        codex = shutil.which("codex")
        got = canonical(command, self.root, names={codex: "$CODEX"})
        places = {"BOOT": "$S/episode/boot.py", "HARNESS": "$S/episode/bundle/harness.py"}
        golden = [
            places.get(part, part) if isinstance(part, str) else part
            for part in GOLDEN["harness-launch"]["command"]
        ]
        self.assertEqual(got, golden)
        unsandboxed = runtime.harness_command("PYTHON", "BOOT", "HARNESS", self.root, False)
        self.assertEqual(unsandboxed, ["PYTHON", "-I", "-B", "-X", "utf8", "BOOT", "HARNESS"])


# v1's commands (canonical forms, see canonical()): captured from the unmodified v1 runtime.py of
# the development copy on 2026-10-07 (sha256 3e18349c...), credential folders left out.
GOLDEN = json.loads(
    r"""
{
 "base-codex": {
  "command": [
   "codex",
   "exec",
   "--ephemeral",
   "--ignore-user-config",
   "--ignore-rules",
   "--skip-git-repo-check",
   "--json",
   "--color",
   "never",
   "--model",
   "gpt-6.1-sol",
   "--cd",
   "$S/work",
   "--output-last-message",
   "$S/base-codex/response.txt",
   "-c",
   "approval_policy",
   "never",
   "-c",
   "history.persistence",
   "none",
   "-c",
   "check_for_update_on_startup",
   false,
   "-c",
   "features.shell_tool",
   true,
   "-c",
   "agents.enabled",
   false,
   "-c",
   "features.multi_agent",
   false,
   "-c",
   "features.hooks",
   false,
   "-c",
   "features.memories",
   false,
   "-c",
   "features.apps",
   false,
   "-c",
   "features.plugins",
   false,
   "-c",
   "features.remote_plugin",
   false,
   "-c",
   "features.skill_mcp_dependency_install",
   false,
   "-c",
   "features.tool_suggest",
   false,
   "-c",
   "features.image_generation",
   false,
   "-c",
   "features.view_image",
   false,
   "-c",
   "personality",
   "none",
   "-c",
   "skills.include_instructions",
   false,
   "-c",
   "tools.update_plan.enabled",
   false,
   "-c",
   "web_search",
   "live",
   "-c",
   "model_reasoning_effort",
   "max",
   "-c",
   "model_reasoning_summary",
   "auto",
   "-c",
   "hide_agent_reasoning",
   false,
   "-c",
   "model_auto_compact_token_limit",
   150000,
   "-c",
   "permissions.mh_base_model.filesystem",
   {"$BASE": "read", ":minimal": "read", "$S/work": "write", ":workspace_roots": {".": "write"}},
   "-c",
   "default_permissions",
   "mh_base_model",
   "-"
  ]
 },
 "base-codex-legacy": {
  "command": [
   "codex",
   "exec",
   "--ephemeral",
   "--ignore-user-config",
   "--ignore-rules",
   "--skip-git-repo-check",
   "--json",
   "--color",
   "never",
   "--sandbox",
   "workspace-write",
   "--model",
   "gpt-6.1-sol",
   "--cd",
   "$S/work",
   "--output-last-message",
   "$S/base-codex-legacy/response.txt",
   "-c",
   "approval_policy",
   "never",
   "-c",
   "history.persistence",
   "none",
   "-c",
   "check_for_update_on_startup",
   false,
   "-c",
   "features.shell_tool",
   true,
   "-c",
   "agents.enabled",
   false,
   "-c",
   "features.multi_agent",
   false,
   "-c",
   "features.hooks",
   false,
   "-c",
   "features.memories",
   false,
   "-c",
   "features.apps",
   false,
   "-c",
   "features.plugins",
   false,
   "-c",
   "features.remote_plugin",
   false,
   "-c",
   "features.skill_mcp_dependency_install",
   false,
   "-c",
   "features.tool_suggest",
   false,
   "-c",
   "features.image_generation",
   false,
   "-c",
   "features.view_image",
   false,
   "-c",
   "personality",
   "none",
   "-c",
   "skills.include_instructions",
   false,
   "-c",
   "tools.update_plan.enabled",
   false,
   "-c",
   "web_search",
   "live",
   "-c",
   "model_reasoning_effort",
   "max",
   "-c",
   "model_reasoning_summary",
   "auto",
   "-c",
   "hide_agent_reasoning",
   false,
   "-c",
   "model_auto_compact_token_limit",
   150000,
   "-c",
   "sandbox_workspace_write.network_access",
   false,
   "-"
  ]
 },
 "judge-codex": {
  "command": [
   "codex",
   "exec",
   "--ephemeral",
   "--ignore-user-config",
   "--ignore-rules",
   "--skip-git-repo-check",
   "--json",
   "--color",
   "never",
   "--model",
   "gpt-6-astra",
   "--cd",
   "$S/judge-scratch",
   "--output-last-message",
   "$S/judge-codex/response.txt",
   "--output-schema",
   "$S/schema.json",
   "-c",
   "approval_policy",
   "never",
   "-c",
   "history.persistence",
   "none",
   "-c",
   "check_for_update_on_startup",
   false,
   "-c",
   "features.shell_tool",
   false,
   "-c",
   "agents.enabled",
   false,
   "-c",
   "features.multi_agent",
   false,
   "-c",
   "features.hooks",
   false,
   "-c",
   "features.memories",
   false,
   "-c",
   "features.apps",
   false,
   "-c",
   "features.plugins",
   false,
   "-c",
   "features.remote_plugin",
   false,
   "-c",
   "features.skill_mcp_dependency_install",
   false,
   "-c",
   "features.tool_suggest",
   false,
   "-c",
   "features.image_generation",
   false,
   "-c",
   "features.view_image",
   false,
   "-c",
   "personality",
   "none",
   "-c",
   "skills.include_instructions",
   false,
   "-c",
   "tools.update_plan.enabled",
   false,
   "-c",
   "web_search",
   "live",
   "-c",
   "model_reasoning_effort",
   "max",
   "-c",
   "model_reasoning_summary",
   "auto",
   "-c",
   "hide_agent_reasoning",
   false,
   "-c",
   "permissions.mh_judge.filesystem",
   {"$BASE": "read", ":minimal": "read", ":workspace_roots": {".": "read"}},
   "-c",
   "default_permissions",
   "mh_judge",
   "-"
  ]
 },
 "proposer-codex": {
  "command": [
   "codex",
   "exec",
   "--ephemeral",
   "--ignore-user-config",
   "--ignore-rules",
   "--skip-git-repo-check",
   "--json",
   "--color",
   "never",
   "--model",
   "gpt-6.1-sol",
   "--cd",
   "$S/ws",
   "--output-last-message",
   "$S/proposer-codex/response.txt",
   "-c",
   "approval_policy",
   "never",
   "-c",
   "history.persistence",
   "none",
   "-c",
   "check_for_update_on_startup",
   false,
   "-c",
   "features.shell_tool",
   true,
   "-c",
   "agents.enabled",
   false,
   "-c",
   "features.multi_agent",
   false,
   "-c",
   "features.hooks",
   false,
   "-c",
   "features.memories",
   false,
   "-c",
   "features.apps",
   false,
   "-c",
   "features.plugins",
   false,
   "-c",
   "features.remote_plugin",
   false,
   "-c",
   "features.skill_mcp_dependency_install",
   false,
   "-c",
   "features.tool_suggest",
   false,
   "-c",
   "features.image_generation",
   false,
   "-c",
   "features.view_image",
   false,
   "-c",
   "personality",
   "none",
   "-c",
   "skills.include_instructions",
   false,
   "-c",
   "tools.update_plan.enabled",
   false,
   "-c",
   "web_search",
   "live",
   "-c",
   "model_reasoning_effort",
   "max",
   "-c",
   "model_reasoning_summary",
   "auto",
   "-c",
   "hide_agent_reasoning",
   false,
   "-c",
   "permissions.mh_proposer.filesystem",
   {"$BASE": "read", ":minimal": "read", "$S/memory": "read", "$S/answers": "read", "$S/jobs": "read", "$S/papers": "read", ":workspace_roots": {".": "write"}},
   "-c",
   "permissions.mh_proposer.network",
   {"enabled": true},
   "-c",
   "default_permissions",
   "mh_proposer",
   "-"
  ]
 },
 "base-claude": {
  "command": [
   "claude",
   "--print",
   "--output-format",
   "stream-json",
   "--verbose",
   "--include-partial-messages",
   "--no-session-persistence",
   "--safe-mode",
   "--restricted",
   "--setting-sources",
   "",
   "--settings",
   {"disableAllHooks": true, "autoMemoryEnabled": false, "disableClaudeAiConnectors": true, "permissions": {"defaultMode": "dontAsk", "allow": ["Read", "Write", "Edit", "Glob", "Grep", "WebSearch"], "deny": ["mcp__*", "Skill", "PowerShell", "WebFetch", "Agent", "Task"]}, "sandbox": {"enabled": false, "failIfUnavailable": false, "autoAllowBashIfSandboxed": true, "allowUnsandboxedCommands": false, "excludedCommands": [], "network": {"allowedDomains": [], "deniedDomains": ["*"], "allowAllUnixSockets": false, "allowUnixSockets": [], "allowLocalBinding": false}}},
   "--strict-mcp-config",
   "--mcp-config",
   "{\"mcpServers\":{}}",
   "--disable-slash-commands",
   "--no-chrome",
   "--permission-mode",
   "dontAsk",
   "--permission-prompts",
   "none",
   "--tools",
   "Read,Write,Edit,Glob,Grep,WebSearch",
   "--model",
   "claude-opus-5-5",
   "--effort",
   "high"
  ],
  "env": {"CLAUDE_CODE_MAX_RETRIES": "15", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "2000"}
 },
 "base-claude-shell": {
  "command": [
   "claude",
   "--print",
   "--output-format",
   "stream-json",
   "--verbose",
   "--include-partial-messages",
   "--no-session-persistence",
   "--safe-mode",
   "--restricted",
   "--setting-sources",
   "",
   "--settings",
   {"disableAllHooks": true, "autoMemoryEnabled": false, "disableClaudeAiConnectors": true, "permissions": {"defaultMode": "dontAsk", "allow": ["Read", "Write", "Edit", "Glob", "Grep", "WebSearch"], "deny": ["mcp__*", "Skill", "PowerShell", "WebFetch", "Agent", "Task", "Read(/$S/answers)", "Read(/$S/answers/**)", "Read(/$S/memory)", "Read(/$S/memory/**)"]}, "sandbox": {"enabled": true, "failIfUnavailable": true, "autoAllowBashIfSandboxed": true, "allowUnsandboxedCommands": false, "excludedCommands": [], "network": {"allowedDomains": [], "deniedDomains": ["*"], "allowAllUnixSockets": false, "allowUnixSockets": [], "allowLocalBinding": false}}},
   "--strict-mcp-config",
   "--mcp-config",
   "{\"mcpServers\":{}}",
   "--disable-slash-commands",
   "--no-chrome",
   "--permission-mode",
   "dontAsk",
   "--permission-prompts",
   "none",
   "--tools",
   "Read,Write,Edit,Glob,Grep,Bash,WebSearch",
   "--model",
   "claude-opus-5-5",
   "--effort",
   "high"
  ],
  "env": {"CLAUDE_CODE_MAX_RETRIES": "15", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "2000"}
 },
 "base-claude-ultracode": {
  "command": [
   "claude",
   "--print",
   "--output-format",
   "stream-json",
   "--verbose",
   "--include-partial-messages",
   "--no-session-persistence",
   "--safe-mode",
   "--restricted",
   "--forward-subagent-text",
   "--setting-sources",
   "",
   "--settings",
   {"disableAllHooks": true, "autoMemoryEnabled": false, "disableClaudeAiConnectors": true, "permissions": {"defaultMode": "dontAsk", "allow": ["Read", "Write", "Edit", "Glob", "Grep", "WebSearch", "Agent", "Workflow", "TaskOutput", "TaskStop", "ToolSearch"], "deny": ["mcp__*", "Skill", "PowerShell", "WebFetch"]}, "sandbox": {"enabled": false, "failIfUnavailable": false, "autoAllowBashIfSandboxed": true, "allowUnsandboxedCommands": false, "excludedCommands": [], "network": {"allowedDomains": [], "deniedDomains": ["*"], "allowAllUnixSockets": false, "allowUnixSockets": [], "allowLocalBinding": false}}, "enableWorkflows": true},
   "--strict-mcp-config",
   "--mcp-config",
   "{\"mcpServers\":{}}",
   "--disable-slash-commands",
   "--no-chrome",
   "--permission-mode",
   "dontAsk",
   "--permission-prompts",
   "none",
   "--tools",
   "Read,Write,Edit,Glob,Grep,WebSearch,Agent,Workflow,TaskOutput,TaskStop,ToolSearch",
   "--model",
   "claude-opus-5-5",
   "--effort",
   "high"
  ],
  "env": {"CLAUDE_CODE_MAX_RETRIES": "15", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "2000", "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}
 },
 "base-claude-ultracode-shell": {
  "command": [
   "claude",
   "--print",
   "--output-format",
   "stream-json",
   "--verbose",
   "--include-partial-messages",
   "--no-session-persistence",
   "--safe-mode",
   "--restricted",
   "--forward-subagent-text",
   "--setting-sources",
   "",
   "--settings",
   {"disableAllHooks": true, "autoMemoryEnabled": false, "disableClaudeAiConnectors": true, "permissions": {"defaultMode": "dontAsk", "allow": ["Read", "Write", "Edit", "Glob", "Grep", "WebSearch", "Agent", "Workflow", "TaskOutput", "TaskStop", "ToolSearch"], "deny": ["mcp__*", "Skill", "PowerShell", "WebFetch", "Read(/$S/answers)", "Read(/$S/answers/**)", "Read(/$S/memory)", "Read(/$S/memory/**)"]}, "sandbox": {"enabled": true, "failIfUnavailable": true, "autoAllowBashIfSandboxed": true, "allowUnsandboxedCommands": false, "excludedCommands": [], "network": {"allowedDomains": [], "deniedDomains": ["*"], "allowAllUnixSockets": false, "allowUnixSockets": [], "allowLocalBinding": false}}, "enableWorkflows": true},
   "--strict-mcp-config",
   "--mcp-config",
   "{\"mcpServers\":{}}",
   "--disable-slash-commands",
   "--no-chrome",
   "--permission-mode",
   "dontAsk",
   "--permission-prompts",
   "none",
   "--tools",
   "Read,Write,Edit,Glob,Grep,Bash,WebSearch,Agent,Workflow,TaskOutput,TaskStop,ToolSearch",
   "--model",
   "claude-opus-5-5",
   "--effort",
   "high"
  ],
  "env": {"CLAUDE_CODE_MAX_RETRIES": "15", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "2000", "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}
 },
 "proposer-claude": {
  "command": [
   "claude",
   "--print",
   "--output-format",
   "stream-json",
   "--verbose",
   "--include-partial-messages",
   "--no-session-persistence",
   "--safe-mode",
   "--restricted",
   "--add-dir",
   "$S/memory",
   "$S/answers",
   "$S/jobs",
   "$S/papers",
   "--forward-subagent-text",
   "--setting-sources",
   "",
   "--settings",
   {"disableAllHooks": true, "autoMemoryEnabled": false, "disableClaudeAiConnectors": true, "permissions": {"defaultMode": "dontAsk", "allow": ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "WebSearch", "WebFetch(domain:*)", "Agent", "Workflow", "TaskOutput", "TaskStop", "ToolSearch"], "deny": ["mcp__*", "Skill", "PowerShell", "Read(/$S/judgefolder)", "Read(/$S/judgefolder/**)", "Edit(/$S/judgefolder)", "Edit(/$S/judgefolder/**)", "Edit(/$S/memory)", "Edit(/$S/memory/**)", "Edit(/$S/answers)", "Edit(/$S/answers/**)", "Edit(/$S/jobs)", "Edit(/$S/jobs/**)", "Edit(/$S/papers)", "Edit(/$S/papers/**)"]}, "sandbox": {"enabled": true, "failIfUnavailable": true, "autoAllowBashIfSandboxed": true, "allowUnsandboxedCommands": false, "excludedCommands": [], "filesystem": {"denyRead": ["$S/judgefolder"], "denyWrite": ["$S/judgefolder", "$S/memory", "$S/answers", "$S/jobs", "$S/papers"], "allowWrite": []}, "network": {"allowedDomains": ["arxiv.org", "github.com", "githubusercontent.com", "openreview.net", "aclanthology.org", "semanticscholar.org", "huggingface.co", "doi.org", "pypi.org", "pythonhosted.org"], "allowAllUnixSockets": false, "allowUnixSockets": [], "allowLocalBinding": false}}, "enableWorkflows": true},
   "--strict-mcp-config",
   "--mcp-config",
   "{\"mcpServers\":{}}",
   "--disable-slash-commands",
   "--no-chrome",
   "--permission-mode",
   "dontAsk",
   "--permission-prompts",
   "none",
   "--tools",
   "Read,Write,Edit,Glob,Grep,Bash,WebSearch,WebFetch,Agent,Workflow,TaskOutput,TaskStop,ToolSearch",
   "--model",
   "claude-opus-5-5",
   "--effort",
   "max"
  ],
  "env": {"CLAUDE_CODE_MAX_RETRIES": "15", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1", "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "2000", "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}
 },
 "researcher-claude": {
  "command": [
   "claude",
   "--print",
   "--output-format",
   "stream-json",
   "--verbose",
   "--include-partial-messages",
   "--no-session-persistence",
   "--safe-mode",
   "--restricted",
   "--add-dir",
   "$S/papers",
   "--forward-subagent-text",
   "--setting-sources",
   "",
   "--settings",
   {"disableAllHooks": true, "autoMemoryEnabled": false, "disableClaudeAiConnectors": true, "permissions": {"defaultMode": "dontAsk", "allow": ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "WebSearch", "WebFetch(domain:*)", "Agent", "Workflow", "TaskOutput", "TaskStop", "ToolSearch"], "deny": ["mcp__*", "Skill", "PowerShell", "Read(/$S/judgefolder)", "Read(/$S/judgefolder/**)", "Edit(/$S/judgefolder)", "Edit(/$S/judgefolder/**)"]}, "sandbox": {"enabled": true, "failIfUnavailable": true, "autoAllowBashIfSandboxed": true, "allowUnsandboxedCommands": false, "excludedCommands": [], "filesystem": {"denyRead": ["$S/judgefolder"], "denyWrite": ["$S/judgefolder"], "allowWrite": ["$S/papers"]}, "network": {"allowedDomains": ["arxiv.org", "github.com", "githubusercontent.com", "openreview.net", "aclanthology.org", "semanticscholar.org", "huggingface.co", "doi.org", "pypi.org", "pythonhosted.org"], "allowAllUnixSockets": false, "allowUnixSockets": [], "allowLocalBinding": false}}, "enableWorkflows": true},
   "--strict-mcp-config",
   "--mcp-config",
   "{\"mcpServers\":{}}",
   "--disable-slash-commands",
   "--no-chrome",
   "--permission-mode",
   "dontAsk",
   "--permission-prompts",
   "none",
   "--tools",
   "Read,Write,Edit,Glob,Grep,Bash,WebSearch,WebFetch,Agent,Workflow,TaskOutput,TaskStop,ToolSearch",
   "--model",
   "claude-opus-5-5",
   "--effort",
   "max"
  ],
  "env": {"CLAUDE_CODE_MAX_RETRIES": "15", "DISABLE_AUTOUPDATER": "1", "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB": "1", "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "2000", "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0"}
 },
 "goal-appserver": {
  "command": [
   "codex",
   "app-server",
   "-c",
   "approval_policy",
   "never",
   "-c",
   "check_for_update_on_startup",
   false,
   "-c",
   "features.shell_tool",
   true,
   "-c",
   "agents.enabled",
   false,
   "-c",
   "features.multi_agent",
   false,
   "-c",
   "features.hooks",
   false,
   "-c",
   "features.memories",
   false,
   "-c",
   "features.apps",
   false,
   "-c",
   "features.plugins",
   false,
   "-c",
   "features.remote_plugin",
   false,
   "-c",
   "features.skill_mcp_dependency_install",
   false,
   "-c",
   "features.tool_suggest",
   false,
   "-c",
   "features.image_generation",
   false,
   "-c",
   "features.view_image",
   false,
   "-c",
   "personality",
   "none",
   "-c",
   "skills.include_instructions",
   false,
   "-c",
   "tools.update_plan.enabled",
   false,
   "-c",
   "notify",
   [],
   "-c",
   "web_search",
   "live",
   "-c",
   "model_reasoning_effort",
   "max",
   "-c",
   "model_reasoning_summary",
   "auto",
   "-c",
   "hide_agent_reasoning",
   false,
   "-c",
   "model_auto_compact_token_limit",
   150000,
   "-c",
   "permissions.mh_base_model.filesystem",
   {"$BASE": "read", ":minimal": "read", "$S/work": "write", ":workspace_roots": {".": "write"}},
   "-c",
   "default_permissions",
   "mh_base_model",
   "-c",
   "mcp_servers.computer-use.enabled",
   false,
   "-c",
   "mcp_servers.node_repl.enabled",
   false,
   "--enable",
   "goals"
  ],
  "thread_config": {"model_reasoning_effort": "max", "model_reasoning_summary": "auto", "web_search": "live", "features": {"shell_tool": true, "multi_agent": false, "hooks": false, "memories": false, "apps": false, "plugins": false, "remote_plugin": false, "skill_mcp_dependency_install": false, "tool_suggest": false, "image_generation": false, "view_image": false, "goals": true}, "agents": {"enabled": false}, "notify": [], "include_apps_instructions": false, "model_auto_compact_token_limit": 150000},
  "sandbox_param": {"permissions": "mh_base_model"}
 },
 "harness-launch": {
  "command": [
   "$CODEX",
   "sandbox",
   "-P",
   "mh_harness",
   "-C",
   "$S/work",
   "-c",
   "permissions.mh_harness.filesystem",
   {"$BASE": "read", ":minimal": "read", "$S/episode/bundle": "read", "$S/episode/boot.py": "read", "$S/work": "write"},
   "-c",
   "default_permissions",
   "mh_harness",
   "--",
   "PYTHON",
   "-I",
   "-B",
   "-X",
   "utf8",
   "BOOT",
   "HARNESS"
  ]
 }
}
"""
)


def tmp_denied(command):
    """A golden command as this build makes it: every Codex permission profile also denies the
    machine's temp folders (runtime.TMP_DENIED, and ":tmpdir" without a temp folder of its own;
    NEXT_BUILD 2026-10-09, item 3), the judge's that writes nothing too."""
    return [{**item, **runtime.TMP_DENIED, ":tmpdir": "deny"}
            if isinstance(item, dict) and ":minimal" in item else item for item in command]


for _name in ("base-codex", "proposer-codex", "judge-codex", "goal-appserver", "harness-launch"):
    GOLDEN[_name]["command"] = tmp_denied(GOLDEN[_name]["command"])


def without_this_build(command, golden, saved, workspace):
    """A canonical Claude Code command without what this build adds (NEXT_BUILD 2026-10-09), so
    that the rest can be held to v1's (`golden`, also canonical): the session's saved tool outputs
    (`saved`, canonical) in --add-dir and in its rules, the rules about Claude Code's shared temp
    folder, the shell's read allowlist (sandbox.filesystem), the mode of an ask session with tools
    and its bashOutputMaxChars, and the empty list of hosts of a session with network (v1's
    research sites limited nothing: SHIPPED_NETWORK_SITES). And what it leaves out: the rules of
    the hidden paths outside the working folder (`workspace`, canonical) and the --add-dir
    folders, which the file tools cannot open anyway (runtime.in_reach), are v1's again.
    AskSessionAccessTests (test_claude.py) pins those."""
    command = list(command)
    reach = [workspace] + (add_dir_folders(command) if "--add-dir" in command else [])
    shared = (f"/tmp/claude-{os.getuid()}", f"/private/tmp/claude-{os.getuid()}")
    if "--add-dir" in command:
        start = command.index("--add-dir") + 1
        end = start
        while end < len(command) and not str(command[end]).startswith("--"):
            end += 1
        kept = [item for item in command[start:end] if item != saved]
        command[start - 1 : end] = ["--add-dir", *kept] if kept else []
    at = command.index("--settings") + 1
    settings = json.loads(json.dumps(command[at]))
    before = golden[golden.index("--settings") + 1]
    settings["permissions"]["deny"] = [
        rule for rule in settings["permissions"]["deny"]
        if saved not in rule and not any(f"/{path})" in rule or f"/{path}/**)" in rule
                                         for path in shared)
    ]
    settings["permissions"]["deny"] = with_rules_out_of_reach(
        settings["permissions"]["deny"], before["permissions"]["deny"], reach)
    settings["permissions"]["defaultMode"] = before["permissions"]["defaultMode"]
    settings.pop("bashOutputMaxChars", None)
    settings.pop("ultracode", None)  # the mode's own key, with enableWorkflows (2026-10-17)
    # Never the git status of the working folder's repository (2026-10-21; GitStatusTests in
    # test_runner_extensions.py), with its variable (without_this_builds_env).
    if settings.pop("includeGitInstructions", None) is not False:
        raise AssertionError("a Claude Code session without includeGitInstructions: false")
    if "filesystem" in before["sandbox"]:
        settings["sandbox"]["filesystem"] = before["sandbox"]["filesystem"]
    else:
        settings["sandbox"].pop("filesystem", None)
    network = settings["sandbox"]["network"]
    if network.get("allowedDomains") == [] and "deniedDomains" not in network:
        network["allowedDomains"] = before["sandbox"]["network"]["allowedDomains"]
    command[at] = settings
    mode = command.index("--permission-mode") + 1
    command[mode] = golden[golden.index("--permission-mode") + 1]
    return command


def without_this_builds_env(env):
    """A Claude Code call's environment without what this build adds to every session:
    CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1 (2026-10-21; GitStatusTests in
    test_runner_extensions.py)."""
    env = dict(env or {})
    if env.pop("CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS", None) != "1":
        raise AssertionError("a Claude Code session without CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1")
    return env or None


def add_dir_folders(command):
    """The --add-dir folders of a canonical command."""
    start = command.index("--add-dir") + 1
    end = start
    while end < len(command) and not str(command[end]).startswith("--"):
        end += 1
    return [str(item) for item in command[start:end]]


def with_rules_out_of_reach(deny, golden, reach):
    """`deny` with v1's rules (`golden`) for the hidden paths outside `reach` put back in their
    places: a hidden path is one with a Read rule; its Read and Edit rules are put back."""
    hidden = {rule[len("Read("):-1] for rule in golden
              if rule.startswith("Read(") and not rule.endswith("/**)")}

    def out_of_reach(rule):
        for kind in ("Read(", "Edit("):
            if rule.startswith(kind):
                path = rule[len(kind):-1]
                path = path[:-len("/**")] if path.endswith("/**") else path
                return path in hidden and not any(
                    path == "/" + folder or path.startswith("/" + folder + "/") for folder in reach)
        return False

    rest, result = iter(deny), []
    for rule in golden:
        result.append(rule if out_of_reach(rule) else next(rest, None))
    return [rule for rule in result if rule is not None] + list(rest)


if __name__ == "__main__":
    unittest.main()
