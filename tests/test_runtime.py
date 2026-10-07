"""runtime.py: Codex flags per role, event tolerance, usage and cost, and harness episodes.

Offline: every model call goes to tests/fake_codex.py or tests/fake_claude.py. Episodes use the real
`codex sandbox` when codex is on PATH (no model call) and run unsandboxed otherwise.
"""

import _thread
import contextlib
import hashlib
import io
import json
import os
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


def codex_student(mode="ok", *extra, name="fake-codex"):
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
        options = {key: settings.pop(key) for key in list(settings) if key not in LIMITS}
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
    "max_calls": 0,
    "problem_timeout_seconds": 60,
    "problem_token_limit": 0,
    "max_parallel_calls": 2,
}


class CodexCallTests(Folder):
    def setUp(self):
        super().setUp()
        self.work = self.root / "work"
        self.work.mkdir()

    def call(self, model, name="call", **options):
        return runtime.codex_call(model, "Fake task", self.root / name, self.work, **options)

    def command(self, name="call"):
        return runtime.read_json(self.root / name / "launch.json")["command"]

    def test_profile_flags_per_role(self):
        memory, answers, papers = self.root / "memory", self.root / "answers", self.root / "papers"
        memory.mkdir()
        answers.mkdir()
        schema = self.file("schema.json", '{"type": "object"}')
        cases = {
            "student": runtime.Access(write=(self.work,)),
            "proposer": runtime.Access(read=(memory, answers), write=(papers,), network=True),
            "judge": runtime.Access(),
        }
        for role, access in cases.items():
            with self.subTest(role=role):
                options = {"output_schema": schema} if role == "judge" else {}
                self.call(codex_student(), role, role=role, access=access, **options)
                # The base model's profile is named for what a person calls it (the role is
                # "student" in the records); the others are mh_<role>.
                command = self.command(role)
                name = "mh_base_model" if role == "student" else f"mh_{role}"
                values = overrides(command)
                for flag in ("--ephemeral", "--ignore-user-config", "--ignore-rules", "--json"):
                    self.assertIn(flag, command)
                self.assertIn("--skip-git-repo-check", command)
                self.assertEqual(command[command.index("--color") + 1], "never")
                self.assertEqual(command[command.index("--model") + 1], "fake-codex")
                self.assertEqual(command[command.index("--cd") + 1], str(self.work))
                self.assertEqual(command[-1], "-")
                self.assertNotIn("--sandbox", command)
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
                self.assertEqual(values["features.shell_tool"], role != "judge")
                self.assertEqual(values["default_permissions"], name)
                table = values[f"permissions.{name}.filesystem"]
                self.assertEqual(table[":minimal"], "read")
                workspace = "read" if role == "judge" else "write"
                self.assertEqual(table[":workspace_roots"], {".": workspace})
                for path in access.read:
                    self.assertEqual(table[str(runtime.real(path))], "read")
                for path in access.write:
                    self.assertEqual(table[str(runtime.real(path))], "write")
                    self.assertTrue(path.is_dir())  # Write folders are created.
                self.assertEqual(table[str(runtime.real(sys.base_prefix))], "read")
                for root in runtime.TOOL_ROOTS:
                    if Path(root).exists():
                        self.assertEqual(table[str(runtime.real(root))], "read")
                self.assertEqual(
                    values.get(f"permissions.{name}.network"),
                    {"enabled": True} if role == "proposer" else None,
                )
                self.assertNotIn("sandbox_workspace_write.network_access", values)
                request = runtime.read_json(self.root / role / "request.json")
                self.assertEqual(request["role"], role)
                self.assertEqual(request["backend"], "codex")
                self.assertEqual(request["proposer"], role == "proposer")
                self.assertEqual(request["access"]["sandbox"], "permission_profile")
                self.assertEqual(request["access"]["profile"], name)
                self.assertEqual(request["access"]["filesystem"], table)
                self.assertEqual(request["access"]["network"], role == "proposer")
        judge = self.command("judge")
        self.assertEqual(judge[judge.index("--output-schema") + 1], str(schema))

    def test_permission_paths_are_real_quoted_and_missing_reads_skipped(self):
        odd = self.root / 'odd "dir" \\ é'
        odd.mkdir()
        link = self.root / "link"
        link.symlink_to(odd)
        access = runtime.Access(read=(link, self.root / "missing"), write=(self.root / "new",))
        self.call(codex_student(), access=access)
        table = overrides(self.command())["permissions.mh_base_model.filesystem"]
        self.assertEqual(table[str(odd)], "read")
        self.assertNotIn(str(link), table)
        self.assertNotIn(str(self.root / "missing"), table)
        self.assertEqual(table[str(self.root / "new")], "write")

    def test_disabled_paths_grant_nothing_and_relative_paths_are_refused(self):
        access = runtime.Access(read=("", Path("")), write=("",))
        self.call(codex_student(), access=access)
        table = overrides(self.command())["permissions.mh_base_model.filesystem"]
        self.assertNotIn(str(Path.cwd()), table)
        self.assertNotIn(str(runtime.ROOT), table)
        with self.assertRaisesRegex(ValueError, "absolute"):
            self.call(codex_student(), "relative", access=runtime.Access(read=("memory",)))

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
            ("student", None, "workspace-write", False),
            ("proposer", runtime.Access(write=(papers,), network=True), "workspace-write", True),
            ("judge", None, "read-only", False),
        )
        for role, access, mode, network in cases:
            with self.subTest(role=role):
                self.call(codex_student(), role, role=role, access=access, sandbox=False)
                command = self.command(role)
                values = overrides(command)
                self.assertEqual(command[command.index("--sandbox") + 1], mode)
                self.assertEqual(values["sandbox_workspace_write.network_access"], network)
                self.assertFalse(any(key.startswith("permissions.") for key in values))
                self.assertNotIn("default_permissions", values)
                request = runtime.read_json(self.root / role / "request.json")
                self.assertEqual(request["access"]["sandbox"], mode)
        proposer = overrides(self.command("proposer"))
        self.assertEqual(proposer["sandbox_workspace_write.writable_roots"], [str(papers)])
        # Without an Access the call is unsandboxed by profile even when sandbox is on.
        self.call(codex_student(), "plain")
        self.assertIn("--sandbox", self.command("plain"))

    def test_tools_off_compaction_off_and_effort(self):
        student = {**codex_student(), "tools": False, "compact_tokens": 0, "effort": "low"}
        self.call(student, access=runtime.Access(write=(self.work,)))
        values = overrides(self.command())
        self.assertFalse(values["features.shell_tool"])
        self.assertNotIn("model_auto_compact_token_limit", values)
        self.assertEqual(values["model_reasoning_effort"], "low")
        self.call(student, "legacy", sandbox=False)
        legacy = self.command("legacy")
        self.assertEqual(legacy[legacy.index("--sandbox") + 1], "read-only")

    def test_unknown_role_is_refused(self):
        with self.assertRaises(ValueError):
            self.call(codex_student(), role="critic")

    def test_error_events_and_items_are_warnings(self):
        for mode, kind in (("error-event", "error"), ("error-item", "error")):
            with self.subTest(mode=mode):
                self.assertEqual(self.call(codex_student(mode), mode), "fake proof 1")
                (self.work / "counter.txt").unlink()
                warnings = runtime.read_json(self.root / mode / "warnings.json")
                self.assertEqual(len(warnings["errors"]), 1)
                self.assertEqual(warnings["errors"][0]["type"], kind)
                self.assertFalse((self.root / mode / "error.json").exists())

    def test_todo_list_is_allowed_and_tools_follow_the_role(self):
        self.assertEqual(self.call(codex_student("todo"), "todo"), "fake proof 1")
        self.assertFalse((self.root / "todo" / "warnings.json").exists())
        self.assertEqual(self.call(codex_student("tools"), "student"), "fake proof 2")
        self.call(codex_student("tools"), "proposer", role="proposer")
        for name, model, role in (
            ("judge", codex_student("tools"), "judge"),
            ("no-tools", {**codex_student("tools"), "tools": False}, "student"),
            ("no-web", {**codex_student("tools"), "web_search": "disabled"}, "student"),
        ):
            with (
                self.subTest(name=name),
                self.assertRaisesRegex(runtime.InfrastructureError, "unexpected tool"),
            ):
                self.call(model, name, role=role)

    def test_fatal_outcomes(self):
        for mode, message in (
            ("collab", "unexpected tool"),
            ("mcp", "unexpected tool"),
            ("failed", "did not complete"),
            ("no_completion", "did not complete"),
            ("exit", "exited 7"),
            ("malformed", "Malformed"),
            ("no_response", "no final response"),
            ("empty_response", "no final response"),
        ):
            with self.subTest(mode=mode):
                with self.assertRaisesRegex(runtime.InfrastructureError, message):
                    self.call(codex_student(mode), mode)
                self.assertTrue((self.root / mode / "error.json").is_file())
                self.assertTrue((self.root / mode / "reasoning.json").is_file())

    def test_policy_denials_are_warnings_for_every_role(self):
        for role in ("student", "proposer", "judge"):
            with self.subTest(role=role):
                with patch("sys.stderr"):
                    self.call(codex_student("policy"), role, role=role)
                warnings = runtime.read_json(self.root / role / "warnings.json")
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


class UsageTests(Folder):
    def setUp(self):
        super().setUp()
        self.work = self.root / "work"
        self.work.mkdir()

    def test_codex_counts_are_inclusive(self):
        runtime.codex_call(codex_student(), "Task", self.root / "call", self.work)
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
        student = codex_student("ok", f"--fake-usage={json.dumps(usage)}")
        runtime.codex_call(student, "Task", self.root / "call", self.work)
        # 1.5M fresh * 10 + 1M cached * 1 + 0.5M written * 12.5 + 0.2M out * 50
        self.assertAlmostEqual(runtime.cost_of(self.root / "call", PRICES), 15 + 1 + 6.25 + 10)

    def test_claude_counts_are_additive_and_reported_cost_wins(self):
        runtime.claude_call(claude_student(), "Task", self.root / "call", self.work)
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
        runtime.claude_call(
            claude_student("ok", "--fake-no-cost"), "Task", self.root / "priced", self.work
        )
        self.assertIsNone(runtime.usage_of(self.root / "priced")["reported_cost_usd"])
        self.assertAlmostEqual(
            runtime.cost_of(self.root / "priced", CLAUDE_PRICES), CLAUDE_TOKEN_COST
        )

    def test_interrupted_calls_fall_back_to_the_event_stream(self):
        with self.assertRaises(runtime.InfrastructureError):
            runtime.claude_call(
                claude_student("missing_result"), "Task", self.root / "claude", self.work
            )
        usage = runtime.usage_of(self.root / "claude")
        self.assertTrue(usage["partial"])
        self.assertEqual([usage["input"], usage["cached"], usage["output"]], [2400, 2000, 400])
        self.assertAlmostEqual(
            runtime.cost_of(self.root / "claude", CLAUDE_PRICES), CLAUDE_TOKEN_COST
        )
        with self.assertRaises(runtime.InfrastructureError):
            runtime.claude_call(
                {**claude_student("slow"), "timeout_seconds": 1},
                "Task",
                self.root / "slow",
                self.work,
            )
        usage = runtime.usage_of(self.root / "slow")
        self.assertTrue(usage["partial"])
        self.assertEqual([usage["input"], usage["output"]], [2400, 1])
        with self.assertRaises(runtime.InfrastructureError):
            runtime.codex_call(
                {**codex_student("slow"), "timeout_seconds": 1},
                "Task",
                self.root / "codex",
                self.work,
            )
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


class EpisodeTests(Folder):
    def test_two_models_effort_override_and_result_fields(self):
        result = self.harness(
            """
            def solve(problem, llm):
                print("models", llm.models)
                first = llm(problem)
                second = llm(problem, model="fake-claude", effort="low")
                third = llm("again", effort="medium")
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
        self.assertEqual([r["model"]["effort"] for r in requests], ["max", "low", "medium"])
        self.assertTrue(all(r["role"] == "student" for r in requests))
        claude_command = runtime.read_json(self.solver("call-002", "launch.json"))["command"]
        self.assertEqual(claude_command[claude_command.index("--effort") + 1], "low")
        third = overrides(runtime.read_json(self.solver("call-003", "launch.json"))["command"])
        self.assertEqual(third["model_reasoning_effort"], "medium")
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
        self.assertEqual(launch["limits"]["max_parallel_calls"], 2)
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
                    {"prompt": "x", "effort": "ultra"},
                    {"prompt": "x", "model": "fake-claude", "effort": "minimal"},
                    {"prompt": "   "},
                    {"prompt": 7},
                    {"prompt": "x", "effort": 3},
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
        self.assertIn("Unknown effort 'ultra' for codex", errors[1])
        self.assertIn("Unknown effort 'minimal' for claude", errors[2])
        self.assertEqual(result["calls"], 0)
        self.assertFalse(list(self.root.joinpath("solver-001").glob("call-*")))

    def test_call_limit_counts_both_models_and_reaches_the_harness(self):
        result = self.harness(
            """
            def solve(problem, llm):
                answers = [llm(problem), llm(problem, model="fake-claude"), llm(problem)]
                try:
                    llm(problem, model="fake-claude")
                except RuntimeError as error:
                    answers.append(str(error))
                return "\\n".join(answers)
            """,
            [codex_student(), claude_student()],
            max_calls=3,
        )
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["calls"], 3)
        self.assertEqual(
            self.solver("proof.md").read_text().splitlines()[-1], "Target call limit exceeded"
        )
        self.assertFalse(self.solver("call-004").exists())
        self.assertEqual(result["usage"]["fake-claude"]["calls"], 1)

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
        intervals = sorted((r["start"], r["end"]) for r in self.recorded())
        self.assertEqual(len(intervals), 5)
        # The most processes alive at once is reached at some process's start.
        most = max(sum(s <= start < e for s, e in intervals) for start, _ in intervals)
        self.assertEqual(most, 2)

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
            max_calls=2,  # Retries do not count: two llm() calls, three started calls.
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

        notice = {"type": "error", "message": "Reconnecting... 1/5 (unexpected status 404 Not Found)"}
        failed = {"type": "turn.failed", "error": {"message": "stream disconnected before completion"}}
        self.assertEqual(runtime.stream_status(notice["message"]), 404)  # it does name one
        self.assertEqual(ended(notice, failed), (None, (None, "stream disconnected before completion")))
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

    def test_retries_wait_and_do_not_count_against_max_calls(self):
        started = time.monotonic()
        with patch.object(runtime, "RETRY_DELAYS", (0.4, 0.8)):
            result = self.harness(
                """
                def solve(problem, llm):
                    proof = llm(problem)
                    try:
                        llm(problem)
                    except RuntimeError as error:
                        return proof + " / " + str(error)
                    return "the second call should have been refused"
                """,
                [codex_student("fail-then-ok", "--fake-failures=2")],
                max_calls=1,
            )
        self.assertGreaterEqual(time.monotonic() - started, 1.2)
        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            self.solver("proof.md").read_text(), "fake proof 1 / Target call limit exceeded"
        )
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
            max_calls=1,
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
        self.assertEqual(
            [call["state"] for call in state["calls"]], ["replaced"] * 3 + ["running"]
        )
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
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                if self.solver("call-001", "error.json").is_file():
                    break
                time.sleep(0.05)
            time.sleep(0.3)
            _thread.interrupt_main()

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

    def test_timeouts_cancels_and_policy_errors_are_not_retried(self):
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n",
            [{**codex_student("slow"), "timeout_seconds": 0.5}],
        )
        self.assertEqual((result["status"], result["calls"]), ("infrastructure_error", 1))
        self.assertIn("TimeoutExpired", result["error"])
        result = self.harness(
            "def solve(p, llm):\n    return llm(p)\n", [codex_student("mcp")], name="policy"
        )
        self.assertEqual((result["status"], result["calls"]), ("infrastructure_error", 1))
        self.assertIn("unexpected tool", result["error"])
        wrapped = runtime.InfrastructureError("InfrastructureError: Process exited 7; see x")
        self.assertTrue(runtime.retryable(wrapped))
        for cause in (
            runtime.InfrastructureError("Evaluation cancelled"),
            runtime.subprocess.TimeoutExpired(["codex"], 5),
            runtime.InfrastructureError("Codex used an unexpected tool; inspect stdout.jsonl"),
            runtime.InfrastructureError("Claude Code tools were denied by policy"),
            ValueError("Claude Code requires a Claude model; choose target.model"),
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

    def test_students_need_distinct_names(self):
        with self.assertRaisesRegex(ValueError, "one or more base models with distinct"):
            self.harness("def solve(p, llm):\n    return 'x'\n", [codex_student(), codex_student()])


if __name__ == "__main__":
    unittest.main()
