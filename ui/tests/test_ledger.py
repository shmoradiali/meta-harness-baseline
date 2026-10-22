"""Offline tests for the model-call ledger (ui/ledger.py). No model, provider or network is involved.

    cd <repository> && PYTHONPATH=runner .venv/bin/python -B -m unittest discover -s ui/tests -p test_ledger.py -v

Most folders are built here by hand, in the shape runtime.py and the steps leave on disk (a search's
records folder: rounds/NN/..., private/rounds/NN/...), including the shapes they leave when
something was cut short: an episode that hit its time limit, a call cancelled when another one
failed, a CLI that exited with an error, run.py itself killed mid-call. The records of the first
version (request.json with a role, judge attempt-K folders) are built too: the import copies them
into a v2 run. RuntimeTests let runtime.py itself write single calls, and RealRecordsTests and
RetriedSessionTests read what a real `run.py search` and `run.py research` write, all with the
repository's stand-ins (fakerun.py); they compare the rows with the page's own fixtures.
"""

import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
sys.path.insert(0, str(ROOT))
sys.path.append(str(UI))
sys.path.append(str(ROOT / "runner"))

import ledger

try:
    import fakerun  # Real runs on stand-ins; it needs PyYAML and the runner's modules.
except Exception:  # noqa: BLE001 -- the tests of real records skip.
    fakerun = None

try:
    import runtime
except Exception:  # noqa: BLE001 -- an interpreter older than runtime.py supports.
    runtime = None

needs_runner = unittest.skipUnless(runtime, "needs the Python that can import runtime.py (3.11+)")
try:
    import yaml
except ImportError:  # The UI server needs PyYAML; these tests only skip without it.
    yaml = None
needs_yaml = unittest.skipUnless(yaml, "needs PyYAML, which the UI server needs too")
needs_fakerun = unittest.skipUnless(fakerun and yaml, "needs fakerun.py, PyYAML and the runner")
FIXTURES = UI / "tests" / "js" / "fixtures"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path, value):
    return write(path, json.dumps(value))


def lines(events):
    return "".join(json.dumps(event) + "\n" for event in events)


CODEX = {
    "backend": "codex",
    "command": ["codex"],
    "model": "gpt-6-astra",
    "effort": "max",
    "timeout_seconds": 0,
    "tools": True,
    "web_search": "live",
    "compact_tokens": 150000,
    "price_input": 10.0,
    "price_cached_input": 1.0,
    "price_cache_write": 12.5,
    "price_output": 50.0,
    "reasoning_summary": "auto",
}
CLAUDE = {
    "backend": "claude",
    "command": ["claude"],
    "model": "claude-fable-5-1",
    "effort": "max",
    "timeout_seconds": 0,
    "tools": True,
    "shell": False,
    "web_search": "live",
    "price_input": 10.0,
    "price_cached_input": 0.25,
    "price_cache_write": 12.5,
    "price_output": 50.0,
    "reasoning_summary": "auto",
}
PROPOSER = {"command": ["codex"], "model": "gpt-6-astra", "effort": "max", "web_search": "live"}
JUDGE = {"command": ["codex"], "model": "gpt-6-astra", "effort": "max", "web_search": "live"}
# Who made a call, as request.json says it: (kind, model_name). The first version's records said
# role instead: proposer, judge, or "student" (a base model).
ROLES = {
    "student": ("base_model", "base_model"),
    "proposer": ("ask", "proposer"),
    "judge": ("ask", "judge"),
}


def records_folder(folder, run_id="r1"):
    """A search's records folder: the run.json that names its run. The tests make the calls."""
    write_json(folder / "run.json", {"version": 2, "id": run_id, "flow": "search"})
    return folder


def workflow_text(base=CODEX, second=CLAUDE):
    """The YAML of a workflow whose run_harness step lists two base models (and a proposer and a
    judge, which are no base models)."""
    models = {"base_model": base, "second_base_model": second, "proposer": PROPOSER, "judge": JUDGE}
    solver = {"id": "solver", "kind": "run_harness", "models": ["base_model", "second_base_model"]}
    steps = {"evaluation": {"kind": "for_each", "items": "problems", "do": [solver]}}
    return yaml.safe_dump({"models": models, "steps": steps})


def profile(name, workspace, *, read=(), write=(), network=False, mode="write"):
    """request.json `access` as runtime resolves a Codex permission profile."""
    table = {":minimal": "read", "/opt/homebrew": "read"}
    table.update({path: "read" for path in read})
    table.update({path: "write" for path in write})
    table[":workspace_roots"] = {".": mode}
    return {
        "sandbox": "permission_profile",
        "profile": name,
        "filesystem": table,
        "network": network,
        "requested": {"read": list(read), "write": list(write), "network": network},
    }


def claude_events(requests=((1200, 0, 14000, 2500), (50, 16000, 0, 3100)), result="success"):
    """The stream of one Claude Code session. Each request is (new input, cache read, cache write,
    output); `result` is the subtype of the final result event, or None for a session cut short."""
    events = [{"type": "system", "subtype": "init", "model": "s-model", "tools": ["Read"]}]
    for index, (fresh, read, written, output) in enumerate(requests, 1):
        usage = {
            "input_tokens": fresh,
            "cache_read_input_tokens": read,
            "cache_creation_input_tokens": written,
            "output_tokens": 1,
        }
        start = {"type": "message_start", "message": {"id": f"msg_{index}", "usage": usage}}
        delta = {"type": "message_delta", "delta": {}, "usage": {"output_tokens": output}}
        events.append({"type": "stream_event", "event": start})
        events.append({"type": "stream_event", "event": delta})
        text = {"type": "text", "text": f"step {index}"}
        events.append({"type": "assistant", "message": {"id": f"msg_{index}", "content": [text]}})
    if result:
        events.append(
            {
                "type": "result",
                "subtype": result,
                "is_error": result != "success",
                "num_turns": len(requests),
                "total_cost_usd": 0.4721,
                "result": "proof" if result == "success" else "",
                "usage": {
                    "input_tokens": sum(r[0] for r in requests),
                    "cache_read_input_tokens": sum(r[1] for r in requests),
                    "cache_creation_input_tokens": sum(r[2] for r in requests),
                    "output_tokens": sum(r[3] for r in requests),
                    "server_tool_use": {"web_search_requests": 2},
                },
            }
        )
    return events


def who(role, old):
    """What request.json says of who made a call: kind and model_name, or, as the first version
    wrote it (old), only the role."""
    if old:
        return {"role": role, "proposer": role == "proposer"}
    kind, name = ROLES[role]
    return {"kind": kind, "model_name": name}


def claude_call(folder, events, *, ended=True, stored=True, response="proof", error=None,
                model=CLAUDE, role="student", old=False):  # fmt: skip
    """A call folder as runtime leaves it for Claude Code. `ended` is process.json (the CLI exited),
    `stored` is usage.json (runtime read the stream), then response.txt or error.json."""
    write(folder / "prompt.txt", "prove it")
    tools = ["Read", "Write", "Edit", "Glob", "Grep", "WebSearch"]
    request = {
        "model": model,
        **who(role, old),
        "backend": "claude",
        "tools": tools,
        "deny_read": [],
    }
    if not old:
        request.update(ultracode=False, access={"sandbox": "claude", "network": False,
                                                "writable_roots": ["/w"], "add_dirs": [],
                                                "read_only": [], "hidden": [], "requested": {}})  # fmt: skip
    write_json(folder / "request.json", request)
    command = ["claude", "--print", "--model", model["model"]]
    write_json(folder / "launch.json", {"command": command, "cwd": "/w", "timeout_seconds": 0})
    write(folder / "stdout.jsonl", lines(events))
    if ended:
        write_json(
            folder / "process.json", {"elapsed_seconds": 7.5, "exit_code": 1 if error else 0}
        )
    if stored:
        keys = ("usage", "modelUsage", "total_cost_usd", "num_turns")
        results = [event for event in events if event.get("type") == "result"]
        write_json(folder / "usage.json", [{key: r.get(key) for key in keys} for r in results])
    if response is not None:
        write(folder / "response.txt", response)
    if error is not None:
        write_json(folder / "error.json", error)
    return folder


CODEX_USAGE = {
    "input_tokens": 79144,
    "cached_input_tokens": 66112,
    "output_tokens": 7400,
    "reasoning_output_tokens": 5100,
}
# Weighted tokens at the first base model's weights (price ratios 10 / 1 / 12.5 / 50: 1, 0.1, 1.25
# and 5): fresh input, cached input and the whole output (visible and reasoning).
CODEX_WEIGHTED = 13032 * 1 + 66112 * 0.1 + 7400 * 5
# A whole Claude Code session (claude_events) at the second base model's weights:
# 1, 0.025, 1.25 and 5.
CLAUDE_WEIGHTED = 1250 * 1 + 16000 * 0.025 + 14000 * 1.25 + 5600 * 5
# The same session at the default ratios for claude-opus-5-5 (its official rates, 1 : 0.05 : 1.25 : 5).
CLAUDE_DEFAULT_WEIGHTED = 1250 * 1 + 16000 * 0.05 + 14000 * 1.25 + 5600 * 5


def codex_events(completed=True, usage=CODEX_USAGE):
    events = [
        {"type": "thread.started", "thread_id": "t"},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"id": "item_0", "type": "agent_message", "text": "ok"}},
    ]
    if completed:
        events.append({"type": "turn.completed", "usage": usage})
    return events


def codex_call(folder, events, *, role="student", model=CODEX, access=None, ended=True,
               stored=True, response="done", error=None, warnings=None, old=False):  # fmt: skip
    """A call folder as runtime leaves it for Codex. The Codex CLI writes response.txt itself."""
    write(folder / "prompt.txt", "design a harness" if role == "proposer" else "prove it")
    overrides = {"features.shell_tool": role != "judge", "web_search": "live",
                 "model_reasoning_effort": model["effort"]}  # fmt: skip
    request = {"model": model, **who(role, old), "backend": "codex",
               "access": access or profile("mh_" + ROLES[role][1], "/w", write=("/w",)),
               "output_schema": "/j/schema.json" if role == "judge" else None,
               "requested_overrides": overrides}  # fmt: skip
    write_json(folder / "request.json", request)
    command = ["codex", "exec", "--json", "--model", model["model"]]
    write_json(folder / "launch.json", {"command": command, "cwd": "/w", "timeout_seconds": 0})
    write(folder / "stdout.jsonl", lines(events))
    if ended:
        write_json(folder / "process.json", {"elapsed_seconds": 12.5, "exit_code": 0})
    if stored:
        completed = [e.get("usage", {}) for e in events if e.get("type") == "turn.completed"]
        write_json(folder / "usage.json", completed)
    if response is not None:
        write(folder / "response.txt", response)
    if error is not None:
        write_json(folder / "error.json", error)
    if warnings is not None:
        write_json(folder / "warnings.json", warnings)
    return folder


def episode(solver, result=None, students=(CODEX, CLAUDE)):
    """What runtime.run_harness writes next to the calls of one harness run: launch.json at the
    start, result.json once every call has been stopped and recorded."""
    listed = [{key: student[key] for key in ("model", "backend", "effort")} for student in students]
    write_json(solver / "launch.json", {"command": ["python"], "cwd": "/w", "sandbox": "codex",
                                        "students": listed, "limits": {"max_parallel_calls": 2}})  # fmt: skip
    if result is not None:
        write_json(solver / "result.json", result)
    return solver


def verdict(category="PASS", attempts=1, failed=()):
    """A judge's result.json as the first version wrote it (and an imported round has it): the
    normalized figures and the category."""
    return {"score": int(category != "REJECT"), "category": category, "verdict": "pass",
            "edits": "none", "bugs": "", "solution": "", "attempts": attempts,
            "model": "gpt-6-astra", "effort": "max", "failed_attempts": list(failed)}  # fmt: skip


def answer(verdict="pass", edits="none", solution="", bugs="", attempts=1, failed=()):
    """A judge's result.json as a run's judge step writes it: the answer as the judge gave it, with
    the attempts, and no category or score (the problem's verdict.json holds those)."""
    return {"verdict": verdict, "edits": edits, "solution": solution, "bugs": bugs,
            "attempts": attempts, "failed_attempts": list(failed),
            "model": "gpt-6-astra", "effort": "max"}  # fmt: skip


class Folders(unittest.TestCase):
    """A search's records folder with the places its calls are in: round 1's evaluation of the
    problem p1 (a harness run, solver-001, and the judge's review in private/), round 2's proposal.
    """

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ledger-test-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.records = records_folder(self.root / "run")
        self.evaluation = self.records / "rounds" / "01" / "evaluation" / "problem_p1"
        self.solver = episode(self.evaluation / "solver-001")
        self.proposals = self.records / "rounds" / "02" / "proposal"
        self.judges = self.records / "private" / "rounds" / "01" / "evaluation" / "problem_p1"
        self.text = None  # The workflow file the rows are weighed with, when a test gives one.
        ledger.forget()
        self.addCleanup(ledger.forget)

    def rows(self, role=None):
        books = ledger.price_books({}, self.text)
        found = ledger.scan_run(self.records, books=books)
        json.dumps(found, ensure_ascii=False).encode("utf-8")  # What the server does with them.
        return [row for row in found if role in (None, ledger.role_of(row))]

    def row(self, role=None):
        found = self.rows(role)
        self.assertEqual(len(found), 1, [row["id"] for row in found])
        return found[0]

    def tokens(self, row):
        return row["usage"] and (row["usage"]["input"], row["usage"]["output"])

    def judge(self, name="judge-001", call="call-001", **options):
        return codex_call(self.judges / name / call, codex_events(), role="judge", model=JUDGE,
                          access=profile("mh_judge", "/s", mode="read"), **options)  # fmt: skip


# What a workflow's proposer section holds: no prices, which only the base models have.
CLAUDE_PROPOSER = {key: value for key, value in dict(CLAUDE, model="claude-opus-5-5", ultracode=True,
                                                     tools=None).items() if key != "tools"
                   and not key.startswith("price_") and key != "shell"}  # fmt: skip
CLAUDE_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "WebSearch", "WebFetch",
                "Agent", "Workflow", "TaskOutput", "TaskStop"]  # fmt: skip


def claude_proposal(folder, events, *, ultracode=True, network=True, **options):
    """A call folder as runtime leaves it for a session of Claude Code that has tools: the usual
    call files, with the folders and the network it was given in request.json."""
    options.setdefault("role", "proposer")
    claude_call(folder, events, model=CLAUDE_PROPOSER, **options)
    request = json.loads((folder / "request.json").read_text())
    request.update(
        tools=CLAUDE_TOOLS, ultracode=ultracode,
        deny_read=["/repo/prompts", "/runs/r1/private"], deny_rules=["Read(//repo/prompts/**)"],
        access={"sandbox": "claude", "network": network,
                "writable_roots": ["/w", "/papers"], "add_dirs": ["/mem", "/ans", "/papers"],
                "read_only": ["/mem", "/ans"], "hidden": ["/repo/prompts", "/runs/r1/private"],
                "requested": {"read": ["/mem", "/ans", "/papers"], "write": ["/papers"],
                              "network": network}},
    )  # fmt: skip
    write_json(folder / "request.json", request)
    return folder


class CacheTests(Folders):
    def test_a_claude_call_is_not_failed_while_its_files_are_still_being_written(self):
        """runtime.execute writes process.json first; usage.json and response.txt follow only after
        runtime has read the whole stream. A scan in between must not freeze the call as failed."""
        call = self.solver / "call-001"
        events = claude_events()
        claude_call(call, events, stored=False, response=None)
        row = self.row("base_model")
        self.assertEqual((row["status"], row["usage"], row["tokens"]), ("running", None, None))

        claude_call(call, events)
        row = self.row("base_model")
        self.assertEqual((row["status"], self.tokens(row)), ("ok", (31250, 5600)))
        # Claude Code's reported cost is not used: its tokens are weighted like any other call's.
        self.assertEqual(
            (row["tokens"]["weighted"], row["weights_source"]), (CLAUDE_WEIGHTED, "call")
        )
        self.assertEqual((row["turns"], row["web_searches"], row["seconds"]), (2, 2, 7.5))
        self.assertEqual((row["usage_partial"], row["usage_lower_bound"]), (False, False))
        self.assertEqual((row["student"], row["attempt"], row["call"]), (2, 1, 1))

    def test_a_codex_call_gains_its_usage_and_a_late_error(self):
        """codex_call writes usage.json after process.json, and run.propose can still reject the
        attempt afterwards: each later file must reach the row."""
        attempt = self.proposals / "call-001"
        codex_call(attempt, codex_events(), role="proposer", model=PROPOSER, stored=False)
        row = self.row("proposer")
        # Codex wrote response.txt itself; the totals are already in the stream, which runtime
        # counts as partial until usage.json is there.
        self.assertEqual((row["status"], self.tokens(row)), ("ok", (79144, 7400)))
        self.assertEqual((row["usage_partial"], row["usage_lower_bound"]), (True, False))

        codex_call(attempt, codex_events(), role="proposer", model=PROPOSER)
        row = self.row("proposer")
        self.assertEqual((self.tokens(row), row["usage_partial"]), ((79144, 7400), False))
        self.assertEqual((row["usage"]["cached"], row["usage"]["reasoning"]), (66112, 5100))
        self.assertEqual((row["usage"]["fresh"], row["turns"]), (13032, 1))

        write_json(attempt / "error.json", {"error": "The session ended without harness.py"})
        row = self.row("proposer")
        self.assertEqual(
            (row["status"], row["error"]), ("error", "The session ended without harness.py")
        )

    def test_folders_created_again_are_read_again(self):
        """A run's records folder is deleted and the same paths are written by a new run while the
        UI stays open: the rows must be the new run's."""
        claude_call(self.solver / "call-001", claude_events())
        codex_call(self.proposals / "call-001", codex_events(), role="proposer", model=PROPOSER)
        first = self.rows()
        self.assertEqual({row["run_id"] for row in first}, {"r1"})
        self.assertEqual({row["status"] for row in first}, {"ok"})

        shutil.rmtree(self.records)
        records_folder(self.records, "r2")
        codex_call(self.proposals / "call-001", codex_events(completed=False), role="proposer",
                   model=PROPOSER, ended=False, stored=False, response=None)  # fmt: skip
        row = self.row()
        self.assertEqual((row["run_id"], row["status"], row["usage"]), ("r2", "running", None))
        self.assertEqual([key for key in ledger._final if "problem_p1" in key], [])


class EpisodeTests(Folders):
    """A harness run (episode) stops and records every call still in flight when it ends."""

    def test_a_call_stopped_at_the_time_limit_is_interrupted_and_counted(self):
        call = claude_call(self.solver / "call-001", claude_events(), stored=False, response=None,
                           error={"type": "InfrastructureError", "error": "Evaluation cancelled"})  # fmt: skip
        episode(self.solver, {"status": "timeout", "error": "Whole-problem time limit exceeded"})
        row = self.row("base_model")
        self.assertEqual((row["status"], self.tokens(row)), ("interrupted", (31250, 5600)))
        # The CLI had printed its totals: runtime still calls figures read from the stream partial.
        self.assertEqual((row["usage_partial"], row["usage_lower_bound"]), (True, False))
        self.assertEqual(
            (row["tokens"]["weighted"], row["turns"], row["web_searches"]), (CLAUDE_WEIGHTED, 2, 2)
        )
        notes = " ".join(ledger.call_detail(row)["notes"])
        self.assertIn("whole-problem time limit", notes)
        self.assertIn("totals the CLI printed", notes)
        self.assertTrue(call.is_dir())

    def test_a_call_stopped_at_a_token_or_time_limit_says_which_and_what_follows(self):
        error = {"type": "InfrastructureError", "error": "Evaluation cancelled"}
        claude_call(self.solver / "call-001", claude_events(), stored=False, response=None,
                    error=error)  # fmt: skip
        limit = {"status": "limit", "error": "Whole-problem token limit exceeded",
                 "limit": "tokens", "limit_value": 50000, "used": 54187.5}  # fmt: skip
        episode(self.solver, limit)
        row = self.row("base_model")
        self.assertEqual(row["status"], "interrupted")
        notes = " ".join(ledger.call_detail(row)["notes"])
        self.assertIn("reached its whole-problem token limit (50,000 weighted tokens)", notes)
        self.assertIn("Nothing this call returned is used: the problem is LIMIT_EXCEEDED", notes)
        self.assertNotIn("another evaluation failed", notes)
        # The time limit says so in seconds of active time; a figure that is not a number is left out.
        episode(self.solver, {**limit, "limit": "time", "limit_value": 3600})
        ledger.forget()
        notes = " ".join(ledger.call_detail(self.row("base_model"))["notes"])
        self.assertIn("whole-problem time limit (3,600 s of active time)", notes)
        episode(self.solver, {**limit, "limit_value": "lots"})
        ledger.forget()
        notes = " ".join(ledger.call_detail(self.row("base_model"))["notes"])
        self.assertIn("whole-problem token limit, and runtime stopped", notes)

    def test_a_call_stopped_because_another_failed_says_so(self):
        claude_call(self.solver / "call-001", claude_events(result=None)[:3], stored=False,
                    response=None, error={"type": "InfrastructureError", "error": "Evaluation cancelled"})  # fmt: skip
        codex_call(self.solver / "call-002", codex_events(completed=False), stored=False,
                   response=None, error={"type": "InfrastructureError", "error": "Process exited 7"})  # fmt: skip
        episode(self.solver, {"status": "infrastructure_error",
                              "error": "call-002 failed: InfrastructureError: Process exited 7"})  # fmt: skip
        first, second = self.rows("base_model")
        self.assertEqual((first["status"], second["status"]), ("interrupted", "error"))
        # Stopped during its first request: what the stream holds is a lower bound.
        self.assertEqual((self.tokens(first), first["usage_lower_bound"]), ((15200, 2500), True))
        weighted = 1200 + 14000 * 1.25 + 2500 * 5  # The base model's weights.
        self.assertAlmostEqual(first["tokens"]["weighted"], weighted)
        self.assertEqual(first["weights_source"], "call")
        # Codex reports usage only when a turn completes: nothing is known, which is not free.
        self.assertEqual(
            (second["usage"], second["tokens"], second["error"]), (None, None, "Process exited 7")
        )
        notes = " ".join(ledger.call_detail(first)["notes"])
        self.assertIn("Another call of the same harness run failed (call-002 failed)", notes)
        self.assertIn("lower bound", notes)
        self.assertIn("unknown", " ".join(ledger.call_detail(second)["notes"]))

    def test_the_figures_follow_a_session_that_outlives_run_py(self):
        """run.py was killed: the CLI session lives on in its own process group, its stream grows,
        and the row follows it without reading the whole file again."""
        call = self.solver / "call-001"
        events = claude_events()
        claude_call(call, events[:4], ended=False, stored=False, response=None)
        episode(self.evaluation / "solver-002")  # Resumed: the old episode is over.
        row = self.rows("base_model")[0]
        self.assertEqual((row["status"], self.tokens(row), row["usage_lower_bound"]),
                         ("interrupted", (15200, 2500), True))  # fmt: skip

        with open(call / "stdout.jsonl", "a", encoding="utf-8") as stream:
            stream.write(lines(events[4:-1]) + json.dumps(events[-1])[:40])  # A line being written.
        row = self.rows("base_model")[0]
        self.assertEqual((self.tokens(row), row["usage_lower_bound"]), ((31250, 5600), True))
        reader = ledger._readers[str(call / "stdout.jsonl")]
        consumed = reader.offset

        with open(call / "stdout.jsonl", "a", encoding="utf-8") as stream:
            stream.write(json.dumps(events[-1])[40:] + "\n")
        row = self.rows("base_model")[0]
        self.assertEqual((self.tokens(row), row["usage_lower_bound"], row["tokens"]["weighted"]),
                         ((31250, 5600), False, CLAUDE_WEIGHTED))  # fmt: skip
        self.assertIs(ledger._readers[str(call / "stdout.jsonl")], reader)
        self.assertGreater(reader.offset, consumed)

    def test_a_call_is_in_flight_until_its_episode_ends(self):
        call = claude_call(self.solver / "call-001", claude_events(result=None), ended=False,
                           stored=False, response=None)  # fmt: skip
        self.assertEqual(self.row("base_model")["status"], "running")
        episode(self.solver, {"status": "infrastructure_error", "error": "Interrupted"})
        row = self.row("base_model")
        self.assertEqual((row["status"], self.tokens(row)), ("interrupted", (31250, 5600)))
        self.assertIn("search was stopped", " ".join(ledger.call_detail(row)["notes"]))
        self.assertIsNotNone(row["seconds"])
        self.assertTrue(call.is_dir())

    def test_an_older_attempt_is_over_even_without_any_record(self):
        """run.py itself was killed: no episode result.json either. After Resume a new attempt
        exists, so the old call is not in flight."""
        old, new = self.solver, episode(self.evaluation / "solver-002")
        for solver in (old, new):
            claude_call(solver / "call-001", claude_events(result=None), ended=False,
                        stored=False, response=None)  # fmt: skip
        for name in ("call-001", "call-002"):  # A proposal's second call: a new attempt.
            codex_call(self.proposals / name, codex_events(completed=False), role="proposer",
                       model=PROPOSER, ended=False, stored=False, response=None)  # fmt: skip
        found = {row["sub"]: row for row in self.rows()}
        self.assertEqual(
            {sub: row["status"] for sub, row in found.items()},
            {
                "call-001": "interrupted",
                "call-002": "running",
                "solver-001/call-001": "interrupted",
                "solver-002/call-001": "running",
            },
        )
        self.assertEqual(self.tokens(found["solver-001/call-001"]), (31250, 5600))
        self.assertIsNone(found["solver-002/call-001"]["usage"])
        self.assertIsNone(found["call-001"]["usage"])
        # A base model call's attempt is its harness run, a session's its call.
        self.assertEqual(
            (found["solver-002/call-001"]["attempt"], found["call-002"]["attempt"]), (2, 2)
        )

    def test_a_proposal_stopped_by_the_user_is_interrupted_not_failed(self):
        attempt = self.proposals / "call-001"
        codex_call(attempt, codex_events(completed=False), role="proposer", model=PROPOSER,
                   stored=False, response=None, error={"type": "KeyboardInterrupt", "error": ""})  # fmt: skip
        row = self.row("proposer")
        self.assertEqual((row["status"], row["usage"], row["error"]), ("interrupted", None, ""))
        self.assertIn("search was stopped", " ".join(ledger.call_detail(row)["notes"]))

    def test_a_row_the_caller_knows_to_be_dead_is_filled_the_same_way(self):
        """The server settles "running" rows when nothing runs any more; interrupted() does it."""
        call = self.solver / "call-001"
        claude_call(call, claude_events(), ended=False, stored=False, response=None)
        row = self.row("base_model")
        self.assertEqual(row["status"], "running")
        fixed = ledger.interrupted(row)
        self.assertEqual((fixed["status"], self.tokens(fixed)), ("interrupted", (31250, 5600)))
        self.assertEqual(
            (fixed["usage_partial"], fixed["tokens"]["weighted"]), (True, CLAUDE_WEIGHTED)
        )
        self.assertEqual(row["status"], "running")  # The cached row is left alone.
        done = dict(row, status="ok")
        self.assertIs(ledger.interrupted(done), done)


class FailedCallTests(Folders):
    def test_a_failed_claude_call_takes_its_totals_from_the_stream(self):
        """Claude Code prints a result event with usage and cost and then exits 1. runtime.execute
        raises before usage.json is written."""
        error = {"type": "InfrastructureError", "error": "Process exited 1; see ..."}
        claude_call(self.solver / "call-001", claude_events(result="error_during_execution"),
                    stored=False, response=None, error=error)  # fmt: skip
        row = self.row("base_model")
        self.assertEqual((row["status"], self.tokens(row)), ("error", (31250, 5600)))
        self.assertEqual((row["tokens"]["weighted"], row["turns"]), (CLAUDE_WEIGHTED, 2))
        self.assertEqual((row["usage_partial"], row["usage_lower_bound"]), (True, False))

    def test_a_call_killed_at_its_own_deadline_reports_a_lower_bound(self):
        error = {"type": "TimeoutExpired", "error": "timed out after 5 seconds"}
        claude_call(self.solver / "call-001", claude_events(result=None), stored=False,
                    response=None, error=error)  # fmt: skip
        row = self.row("base_model")
        self.assertEqual((row["status"], self.tokens(row)), ("error", (31250, 5600)))
        self.assertEqual((row["usage_partial"], row["usage_lower_bound"]), (True, True))
        # The base model's weights apply.
        self.assertAlmostEqual(row["tokens"]["weighted"], CLAUDE_WEIGHTED)

    def test_an_empty_usage_record_counts_as_missing(self):
        """claude_call writes usage.json before it checks the session: a session without a result
        event leaves an empty list, which runtime reads past, to the stream."""
        claude_call(self.solver / "call-001", claude_events(result=None), response=None,
                    error={"type": "InfrastructureError", "error": "Claude Code did not complete successfully"})  # fmt: skip
        self.assertEqual(json.loads((self.solver / "call-001" / "usage.json").read_text()), [])
        row = self.row("base_model")
        self.assertEqual((self.tokens(row), row["usage_partial"], row["usage_lower_bound"]),
                         ((31250, 5600), True, True))  # fmt: skip


FAILED = {"type": "InfrastructureError", "error": "Codex did not complete successfully"}


class RetryTests(Folders):
    """runtime retries a failed base model call in a new call-NNN folder (Episode.call) unless the
    provider refused the request (runtime.client_rejection): what the ledger makes of both."""

    def failed(self, name, events=None, error=None):
        return codex_call(self.solver / name, events or codex_events(completed=False),
                          stored=False, response=None, error=error or FAILED)  # fmt: skip

    def statuses(self):
        return {
            row["sub"]: (row["status"], row["retry_pending"]) for row in self.rows("base_model")
        }

    def test_a_failed_attempt_that_was_tried_again_is_retried_not_failed(self):
        self.failed("call-001")
        # While the episode runs: the newest failed call may be waiting for its retry.
        self.assertEqual(self.statuses(), {"solver-001/call-001": ("error", True)})
        codex_call(self.solver / "call-002", codex_events())
        self.assertEqual(
            self.statuses(),
            {"solver-001/call-001": ("retried", False), "solver-001/call-002": ("ok", False)},
        )
        # Once the episode has ended, its warnings say which calls were tried again: in the words
        # of runtime today ("attempt 1") and of the runs made before the retry window ("1 of 7").
        for attempt in ("1", "1 of 7"):
            warning = f"call-001 failed (attempt {attempt}); retrying in 60 s: Codex did not complete successfully"
            episode(self.solver, {"status": "ok", "calls": 2, "warnings": [warning]})
            ledger.forget()
            self.assertEqual(
                self.statuses(),
                {"solver-001/call-001": ("retried", False), "solver-001/call-002": ("ok", False)},
                attempt,
            )
        # Without that warning an ended episode's failure is a failure.
        episode(self.solver, {"status": "infrastructure_error", "error": "call-001 failed"})
        ledger.forget()
        self.assertEqual(self.statuses()["solver-001/call-001"], ("error", False))

    def test_the_waits_of_an_ended_harness_run_name_the_calls_tried_again(self):
        """result.json's waits name the calls each wait was for: these were tried again, also when the warning that said
        so was lost at a pause (as with problem 12 of tcs3's round 1). A later call must still be the retry."""
        self.failed("call-003")
        codex_call(self.solver / "call-004", codex_events())
        wait = {"from": 1791491708.7, "to": 1791491738.7, "reason": "provider_unavailable", "calls": ["call-003"]}
        resumed = "Resumed (stopped: you paused the run): the harness was started again"
        episode(self.solver, {"status": "ok", "calls": 4, "warnings": [resumed], "waits": [wait]})
        ledger.forget()
        self.assertEqual(self.statuses()["solver-001/call-003"], ("retried", False))
        # Without a later call that is its retry, a wait alone does not make the failure a retry.
        other = episode(self.evaluation / "solver-002", {"status": "infrastructure_error", "error": "call-001 failed",
                                                         "waits": [dict(wait, calls=["call-001"])]})  # fmt: skip
        codex_call(other / "call-001", codex_events(completed=False), stored=False, response=None, error=FAILED)
        ledger.forget()
        self.assertEqual(self.statuses()["solver-002/call-001"], ("error", False))

    def test_a_retried_attempt_is_explained_as_one(self):
        self.failed("call-001")
        codex_call(self.solver / "call-002", codex_events())
        row = next(row for row in self.rows("base_model") if row["sub"] == "solver-001/call-001")
        self.assertEqual(row["status"], "retried")
        notes = " ".join(ledger.call_detail(row)["notes"])
        self.assertIn("sent the same request again", notes)
        self.assertNotIn("run.py ended before this call finished", notes)

    def test_a_search_stopped_while_a_retry_waited_retried_nothing(self):
        """runtime records the warning before it waits; a Stop during the wait leaves no retry."""
        self.failed("call-001")
        warning = "call-001 failed (attempt 1 of 7); retrying in 60 s: Codex did not complete successfully"
        episode(
            self.solver,
            {"status": "infrastructure_error", "error": "Interrupted", "warnings": [warning]},
        )
        ledger.forget()
        self.assertEqual(self.statuses(), {"solver-001/call-001": ("error", False)})

    def test_a_call_running_alongside_is_not_the_retry(self):
        """Calls run in parallel: a later-numbered call that started before the failure, or that
        sent another prompt, is not runtime's retry of the failed one."""
        codex_call(self.solver / "call-002", codex_events(completed=False), stored=False,
                   response=None, ended=False)  # fmt: skip
        self.failed("call-001")
        old = (self.solver / "call-002" / "prompt.txt").stat().st_mtime - 5
        os.utime(self.solver / "call-002" / "prompt.txt", (old, old))
        self.assertEqual(self.statuses()["solver-001/call-001"], ("error", True))
        # A call started after the failure with another prompt is not it either.
        codex_call(self.solver / "call-003", codex_events())
        (self.solver / "call-003" / "prompt.txt").write_text("another prompt", encoding="utf-8")
        ledger.forget()
        self.assertEqual(self.statuses()["solver-001/call-001"], ("error", True))
        # The same prompt, sent once the call had failed: the retry.
        codex_call(self.solver / "call-004", codex_events())
        ledger.forget()
        self.assertEqual(self.statuses()["solver-001/call-001"], ("retried", False))

    def test_the_time_limit_and_a_refusal_are_never_retried(self):
        self.failed("call-001", error={"type": "TimeoutExpired", "error": "timed out after 60 s"})
        codex_call(self.solver / "call-002", codex_events())
        self.assertEqual(self.statuses()["solver-001/call-001"], ("error", False))
        refusal = {"type": "error", "message": json.dumps({"type": "error", "status": 400, "error": {
            "type": "invalid_request_error", "message": "The 'gpt-6.1-sol' model is not supported when using "
            "Codex with a ChatGPT account."}})}  # fmt: skip
        self.failed("call-003", events=[{"type": "thread.started", "thread_id": "t"}, refusal])
        row = next(row for row in self.rows("base_model") if row["sub"] == "solver-001/call-003")
        self.assertEqual((row["status"], row["retry_pending"]), ("error", False))
        self.assertEqual(
            row["refused"],
            "The 'gpt-6.1-sol' model is not supported when using Codex with a ChatGPT account.",
        )
        self.assertTrue(
            row["error"].endswith(f"(the provider refused the request: {row['refused']})")
        )

    def test_a_claude_code_refusal_is_read_from_its_result_event(self):
        events = claude_events(result="error_during_execution")
        events[-1].update(is_error=True, api_error_status=400, result="API Error: 400 Claude Code "
                          "2.1.269 does not support this model; version 2.1.280 or newer is required. "
                          "Run 'claude update'")  # fmt: skip
        claude_call(self.solver / "call-001", events, stored=False, response=None, error=FAILED)
        row = self.row("base_model")
        self.assertIn("does not support this model", row["refused"])
        self.assertEqual((row["status"], row["retry_pending"]), ("error", False))
        # A server error (5xx) is no refusal: runtime retries it.
        events[-1].update(api_error_status=529, result="API Error: 529 Overloaded")
        claude_call(self.solver / "call-001", events, stored=False, response=None, error=FAILED)
        ledger.forget()
        row = self.row("base_model")
        self.assertEqual((row["refused"], row["retry_pending"]), (None, True))

    def test_a_403_is_no_refusal_and_waits_for_its_retry(self):
        """runtime waits out an HTTP 403 like an outage (Codex's websocket was refused so at the
        provider's edge network, 2026-10-05): the ledger must not call it a refusal."""
        words = (
            "unexpected status 403 Forbidden: Unknown error, url: "
            "wss://chatgpt.com/backend-api/codex/responses, cf-ray: 8f0c1d2e3a4b5c6d-SJC"
        )
        events = [
            {"type": "thread.started", "thread_id": "t"},
            {"type": "error", "message": f"Reconnecting... 1/5 ({words})"},
            {"type": "turn.failed", "error": {"message": words}},
        ]
        self.failed("call-001", events=events)
        row = self.row("base_model")
        self.assertEqual(
            (row["status"], row["retry_pending"], row["refused"]), ("error", True, None)
        )
        self.assertNotIn("refused", row["error"])
        codex_call(self.solver / "call-002", codex_events())
        self.assertEqual(self.statuses()["solver-001/call-001"], ("retried", False))

    def test_the_refusal_words_are_runtime_s(self):
        if runtime is None:
            self.skipTest("needs the Python that can import runtime.py (3.11+)")
        cases = [
            [
                {
                    "type": "error",
                    "message": json.dumps({"status": 404, "error": {"message": "no such model"}}),
                }
            ],
            [
                {
                    "type": "turn.failed",
                    "error": {"message": "unexpected status 403 Forbidden: denied"},
                }
            ],
            [
                {
                    "type": "result",
                    "is_error": True,
                    "api_error_status": None,
                    "result": "API Error: 422 bad",
                }
            ],
            [
                {
                    "type": "result",
                    "is_error": True,
                    "api_error_status": 500,
                    "result": "API Error: 500",
                }
            ],
            [{"type": "error", "message": "Reconnecting... 1/5"}],
            # Only the error that ended the call counts: not a reconnect notice that names a
            # status (Codex retrying by itself), but a refusal after one.
            [
                {"type": "error", "message": "Reconnecting... 1/5 (unexpected status 404 Not Found)"},  # fmt: skip
                {"type": "turn.failed", "error": {"message": "stream disconnected before completion"}},  # fmt: skip
            ],
            [
                {"type": "error", "message": "Reconnecting... 1/5 (unexpected status 404 Not Found)"},  # fmt: skip
                {"type": "turn.failed", "error": {"message": json.dumps({"status": 400, "error": {"message": "bad"}})}},  # fmt: skip
            ],
        ]
        for events in cases:
            with self.subTest(events=events):
                folder = self.root / "refusal"
                write(folder / "stdout.jsonl", lines(events))
                self.assertEqual(ledger.refusal(folder), runtime.client_rejection(folder))
                for event in events:
                    text = event.get("message") or event.get("result") or ""
                    if isinstance(text, str):
                        self.assertEqual(ledger.stream_status(text), runtime.stream_status(text))
        # The last case: the refusal after the notice.
        self.assertEqual([ledger.refusal(folder), runtime.client_rejection(folder)], ["bad", "bad"])

    def test_a_refusal_is_read_from_the_end_of_a_long_stream(self):
        """How the call ended is at the end of its stream, however long the stream is."""
        folder = self.root / "long"
        filler = [{"type": "item.completed", "item": {"type": "reasoning", "text": "x" * 500}}] * 20
        body = json.dumps({"status": 422, "error": {"message": "unsupported parameter"}})
        write(folder / "stdout.jsonl", lines([*filler, {"type": "turn.failed", "error": {"message": body}}]))  # fmt: skip
        self.assertEqual(ledger.refusal(folder, limit=2_000), "unsupported parameter")
        self.assertEqual(ledger.tail_text(folder / "missing.jsonl"), "")


class JudgeTests(Folders):
    """A judge call is an ask call of the step judge, in private/. The conclusion of its review is
    the problem's verdict.json (the answer after the workflow's rules); its result.json holds the
    answer as the judge gave it. A review of the first version has its category in result.json."""

    def verdict_file(self, **figures):
        """The problem's verdict.json, as the verdict step saves it."""
        saved = {"score": 1, "category": "PASS", "verdict": "pass", "edits": "none", "bugs": ""}
        return write_json(self.evaluation / "verdict.json", dict(saved, **figures))

    def test_a_judge_call_is_labelled_and_concluded_by_the_verdict_file(self):
        self.judge()
        write_json(
            self.judges / "judge-001" / "result.json",
            answer("pass", edits="applied", solution="fixed"),
        )
        self.verdict_file(category="PASS_WITH_FIX", edits="applied")
        row = self.row("judge")
        self.assertEqual(
            row["id"], "run:private/rounds/01/evaluation/problem_p1/judge-001/call-001"
        )
        self.assertEqual(
            (row["kind"], row["model_name"], row["step"]), ("ask", "judge", "evaluation.judge")
        )
        self.assertEqual((row["sub"], row["attempt"], row["call"]), ("judge-001/call-001", 1, 1))
        self.assertEqual(
            (row["round"], row["iteration"], row["records"], row["run_id"], row["problem"]),
            (1, 1, "run", "r1", "p1"),
        )
        self.assertEqual(
            (row["status"], row["verdict"], row["model"], row["effort"]),
            ("ok", "PASS_WITH_FIX", "gpt-6-astra", "max"),
        )
        self.assertEqual((row["sandbox"], row["network"], row["tools"]), ("mh_judge", False, False))
        self.assertEqual(row["weights_source"], "default")  # No workflow file is given here.
        self.assertAlmostEqual(row["tokens"]["weighted"], CODEX_WEIGHTED)
        self.assertTrue(row["path"].startswith(str(self.records)))
        self.assertIsNone(row["student"])
        detail = ledger.call_detail(row)["judge"]
        self.assertEqual(
            (detail["category"], detail["score"], detail["verdict"]), ("PASS_WITH_FIX", 1, "pass")
        )
        self.assertEqual(
            (detail["edits"], detail["attempts"], detail["failed_attempts"]), ("applied", 1, [])
        )
        self.assertEqual(detail["folder"], str(self.judges / "judge-001"))
        self.assertEqual(detail["verdict_file"], str(self.evaluation / "verdict.json"))
        self.assertEqual(
            (detail["answer"]["verdict"], detail["answer"]["solution"]), ("pass", "fixed")
        )
        self.assertEqual(ledger.call_detail(row)["settings"]["output_schema"], "/j/schema.json")
        # What an ask call is, kept apart from the notes about how this call went.
        about = " ".join(ledger.call_detail(row)["about"])
        self.assertIn("one session of the model named in the step", about)
        self.assertNotIn("critic", about)

    def test_a_pass_the_rules_turned_into_a_reject_is_never_the_conclusion(self):
        self.judge()
        write_json(
            self.judges / "judge-001" / "result.json",
            answer("pass", edits="applied", solution="short"),
        )
        self.verdict_file(score=0, category="REJECT", verdict="reject", edits="applied",
                          bugs="The repaired proof is shorter than half of the proof.")  # fmt: skip
        row = self.row("judge")
        self.assertEqual(row["verdict"], "REJECT")
        detail = ledger.call_detail(row)["judge"]
        self.assertEqual(
            (detail["category"], detail["score"], detail["verdict"]), ("REJECT", 0, "reject")
        )
        self.assertIn("shorter than half", detail["bugs"])
        self.assertEqual(detail["answer"]["verdict"], "pass")  # Shown apart, as the judge gave it.

    def test_a_proof_judged_on_points_keeps_the_fraction_it_scored(self):
        """The shipped verdict step writes a proof's score as its points over the maximum (2 of 3:
        0.667, a pass 1.0): the conclusion keeps it. What is no score (a flag, a text, a number
        below 0, NaN) is none."""
        self.judge()
        write_json(self.judges / "judge-001" / "result.json", answer("pass"))
        self.verdict_file(score=2 / 3, category="PARTIAL", bugs="The last step is not justified.")
        row = self.row("judge")
        self.assertEqual(row["verdict"], "PARTIAL")
        detail = ledger.call_detail(row)["judge"]
        self.assertEqual((detail["category"], detail["score"]), ("PARTIAL", 2 / 3))
        cases = ((1.0, 1.0), (0.0, 0.0), (1, 1), (True, None), ("1", None), (-1, None),
                 (float("nan"), None))  # fmt: skip
        for score, kept in cases:
            with self.subTest(score=score):
                self.verdict_file(score=score, category="PASS")
                self.assertEqual(ledger.call_detail(self.row("judge"))["judge"]["score"], kept)

    def test_a_problem_without_a_verdict_file_has_no_conclusion_yet(self):
        self.judge()
        write_json(self.judges / "judge-001" / "result.json", answer("pass"))
        row = self.row("judge")
        self.assertEqual(row["verdict"], "")
        detail = ledger.call_detail(row)["judge"]
        self.assertEqual(
            (detail["category"], detail["score"], detail["verdict_file"]), ("", None, None)
        )
        self.assertEqual(
            detail["answer"]["verdict"], "pass"
        )  # The judge's own words are still shown.
        # A review that has not answered has no answer either.
        (self.judges / "judge-001" / "result.json").unlink()
        self.assertIsNone(ledger.call_detail(self.row("judge"))["judge"]["answer"])

    def test_a_review_of_the_first_version_holds_its_category_itself(self):
        """request.json says role judge; the review folder has attempt-K folders and a result.json with
        a category, which is read as it is (there is no verdict.json to read, nor to be wrong by).
        """
        for number in (1, 2):
            codex_call(self.judges / "judge-001" / f"attempt-{number}", codex_events(), role="judge",
                       model=JUDGE, old=True, access=profile("mh_judge", "/s", mode="read"))  # fmt: skip
        failed = [{"attempt": 1, "error": "Expecting value: line 1 column 1"}]
        write_json(self.judges / "judge-001" / "result.json", verdict("REJECT", 2, failed))
        first, second = self.rows("judge")
        self.assertEqual((first["id"], first["sub"], first["step"], first["model_name"], first["kind"]),
                         ("run:private/rounds/01/evaluation/problem_p1/judge-001/attempt-1",
                          "judge-001/attempt-1", "evaluation.judge", "judge", "ask"))  # fmt: skip
        self.assertEqual((first["verdict"], second["verdict"]), ("", "REJECT"))
        self.assertIn("could not use this answer", first["note"])
        self.assertEqual(second["note"], "")
        detail = ledger.call_detail(second)["judge"]
        self.assertEqual(
            (detail["category"], detail["attempts"], detail["answer"]), ("REJECT", 2, None)
        )
        self.assertEqual(detail["failed_attempts"], failed)

    def test_a_retry_after_an_unusable_answer_is_a_second_call_of_the_review(self):
        self.judge()
        self.judge(call="call-002")
        failed = [{"attempt": 1, "error": "Expecting value: line 1 column 1"}]
        write_json(
            self.judges / "judge-001" / "result.json", answer("reject", attempts=2, failed=failed)
        )
        self.verdict_file(score=0, category="REJECT", verdict="reject", bugs="wrong")
        first, second = self.rows("judge")
        self.assertEqual(
            (first["status"], first["verdict"], second["verdict"]), ("ok", "", "REJECT")
        )
        self.assertIn("could not use this answer", first["note"])
        self.assertEqual(second["note"], "")
        self.assertEqual((first["attempt"], second["attempt"]), (1, 2))
        self.assertEqual(ledger.call_detail(first)["judge"]["failed_attempts"], failed)

    def test_a_judge_call_is_in_flight_until_the_review_ends(self):
        self.judge(ended=False, stored=False, response=None)
        self.assertEqual(self.row("judge")["status"], "running")
        # Every attempt failed: the step wrote its error, so nothing is in flight any more.
        write_json(self.judges / "judge-001" / "error.json", {"type": "InfrastructureError",
                                                              "error": "attempt 1: timed out",
                                                              "failed_attempts": []})  # fmt: skip
        row = self.row("judge")
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(ledger.call_detail(row)["judge"]["error"], "attempt 1: timed out")
        shutil.rmtree(self.judges / "judge-001")
        self.judge(ended=False, stored=False, response=None)
        self.judge(name="judge-002")  # Continue made a new review.
        first, second = self.rows("judge")
        self.assertEqual((first["status"], second["status"]), ("interrupted", "ok"))
        self.assertEqual(
            (first["sub"], second["sub"]), ("judge-001/call-001", "judge-002/call-001")
        )
        # A later call of the same review replaces the one before it as well.
        shutil.rmtree(self.judges / "judge-002")
        shutil.rmtree(self.judges / "judge-001")
        self.judge(ended=False, stored=False, response=None)
        self.judge(call="call-002", ended=False, stored=False, response=None)
        first, second = self.rows("judge")
        self.assertEqual((first["status"], second["status"]), ("interrupted", "running"))

    def test_a_cancelled_judge_call_is_interrupted(self):
        self.judge(
            stored=False,
            response=None,
            error={"type": "InfrastructureError", "error": "Evaluation cancelled"},
        )
        row = self.row("judge")
        self.assertEqual(
            (row["status"], self.tokens(row), row["usage_partial"]),
            ("interrupted", (79144, 7400), True),
        )

    @needs_yaml
    def test_a_judge_call_is_weighed_like_the_base_model_that_runs_its_model(self):
        self.judge()
        self.text = workflow_text(base=dict(CODEX, price_output=100.0))
        row = self.row("judge")
        self.assertEqual((row["weights_source"], row["weights"]["output"]), ("workflow", 10.0))
        # No base model runs its model, but one runs a model of its backend: the first one weighs it.
        self.text = workflow_text(base=dict(CODEX, model="other", price_output=200.0))
        row = self.row("judge")
        self.assertEqual((row["weights_source"], row["weights"]["output"]), ("workflow", 20.0))
        # None on its backend: the default ratios of its model.
        self.text = workflow_text(base=dict(CLAUDE, model="c"), second=dict(CLAUDE, model="d"))
        row = self.row("judge")
        self.assertEqual(
            (row["weights_source"], row["weights"]),
            ("default", ledger.default_weights("codex", "gpt-6-astra")),
        )


class PriceTests(Folders):
    def test_a_base_model_call_is_priced_with_the_prices_recorded_with_it(self):
        model = dict(
            CODEX, price_input=2.0, price_cached_input=0.5, price_cache_write=3.0, price_output=8.0
        )
        usage = dict(CODEX_USAGE, cache_write_input_tokens=1000)
        codex_call(self.solver / "call-001", codex_events(usage=usage), model=model)
        row = self.row("base_model")
        self.assertEqual(
            row["weights"],
            {"fresh_input": 1.0, "cached_input": 0.25, "cache_write": 1.5, "output": 4.0},
        )
        self.assertEqual((row["weights_source"], row["student"]), ("call", 1))
        fresh = 79144 - 66112 - 1000
        self.assertAlmostEqual(
            row["tokens"]["weighted"], fresh + 66112 * 0.25 + 1000 * 1.5 + 7400 * 4
        )
        self.assertEqual(
            (row["tokens"]["output"], row["tokens"]["reasoning"], row["tokens"]["total"]),
            (7400 - 5100, 5100, 79144 + 7400),
        )
        self.assertEqual((row["usage"]["fresh"], row["usage"]["cache_write"]), (fresh, 1000))

    def test_a_cost_claude_code_reports_is_not_used(self):
        claude_call(self.solver / "call-001", claude_events())
        events = claude_events()
        del events[-1]["total_cost_usd"]
        claude_call(self.solver / "call-002", events)
        reported, plain = self.rows("base_model")
        self.assertEqual(reported["tokens"], plain["tokens"])
        self.assertAlmostEqual(reported["tokens"]["weighted"], CLAUDE_WEIGHTED)
        for row in (reported, plain):
            self.assertFalse([key for key in row if "cost" in key or "price" in key])

    @needs_yaml
    def test_a_proposer_is_priced_like_the_base_model_with_its_model_else_at_the_default(self):
        codex_call(self.proposals / "call-001", codex_events(), role="proposer", model=PROPOSER)
        row = self.row("proposer")
        self.assertEqual(
            (row["weights_source"], row["weights"]),
            ("default", ledger.default_weights("codex", "gpt-6-astra")),
        )
        self.assertAlmostEqual(row["tokens"]["weighted"], CODEX_WEIGHTED)
        self.text = workflow_text(base=dict(CODEX, price_output=5.0))
        row = self.row("proposer")
        self.assertEqual((row["weights_source"], row["weights"]["output"]), ("workflow", 0.5))
        codex_call(self.proposals / "call-001", codex_events(), role="proposer",
                   model=dict(PROPOSER, model="gpt-other"))  # fmt: skip
        row = self.row("proposer")
        # No base model on that model, but one on its backend: the first one there weighs it.
        self.assertEqual((row["weights_source"], row["weights"]["output"]), ("workflow", 0.5))
        self.text = workflow_text(base=dict(CLAUDE, model="c"), second=dict(CLAUDE, model="d"))
        self.assertEqual(self.row("proposer")["weights_source"], "default")

    @needs_yaml
    def test_the_base_models_are_the_models_a_run_harness_step_lists(self):
        self.assertEqual(ledger.students(None), [])
        self.assertEqual(
            ledger.students({"models": {"a": {"model": "m"}}}), []
        )  # No step lists it.
        text = """
models:
  first: {backend: codex, model: m1, effort: high, price_input: 3}
  second: {backend: claude, model: m2, price_output: x}
  third: {backend: codex}
  helper: {backend: codex, model: not-a-base-model}
steps:
  evaluation:
    kind: for_each
    items: problems
    do:
      - {id: solver, kind: run_harness, models: [second, first, missing]}
      - {id: again, kind: run_harness, models: [first, third]}
  other: {kind: ask, model: helper}
"""
        found = ledger.workflow_students(text)
        self.assertEqual(
            [(s["student"], s["slot"], s["model"], s["backend"], s["effort"]) for s in found],
            [(1, "second", "m2", "claude", "max"), (2, "first", "m1", "codex", "high"),
             (3, "third", "gpt-6.1-sol", "codex", "max")],
        )  # fmt: skip
        self.assertNotIn("prices", found[0])  # Only the weights: no money-like figures.
        # Without prices of its own, a base model has the defaults of its model, else of its backend
        # (claude: output 20 to input 4); "x" is no number.
        self.assertEqual(found[0]["weights"], ledger.default_weights("claude"))
        self.assertEqual(found[1]["weights"]["output"], 10.0 / 3)
        self.assertEqual(found[2]["weights"], ledger.default_weights("codex", "gpt-6.1-sol"))
        self.assertEqual(ledger.workflow_students("{not yaml"), [])
        self.assertEqual(ledger.workflow_students(""), [])
        books = ledger.price_books({"r1": str(self.records)}, text)
        self.assertEqual(sorted(books[None]), ["gpt-6.1-sol", "m1", "m2"])
        self.assertIs(books["r1"], books[None])  # A run has no weights of its own.
        self.assertEqual(ledger.price_books({}, None), {None: {}})

    @needs_yaml
    def test_the_shipped_workflow_names_its_base_model(self):
        text = (ROOT / "workflows" / "workflow.yaml").read_text(encoding="utf-8")
        found = ledger.workflow_students(text)
        self.assertEqual(
            [(s["student"], s["slot"], s["model"], s["backend"]) for s in found],
            [(1, "base_model", "gpt-6.1-sol", "codex")],  # one base model since 2026-10-08
        )
        self.assertEqual(
            found[0]["weights"],
            {"fresh_input": 1.0, "cached_input": 0.05, "cache_write": 1.25, "output": 5.0},
        )
    def test_spend_adds_up_by_role_and_by_model(self):
        codex_call(self.proposals / "call-001", codex_events(), role="proposer", model=PROPOSER)
        codex_call(self.solver / "call-001", codex_events())
        claude_call(self.solver / "call-002", claude_events())
        claude_call(self.solver / "call-003", claude_events(result=None), stored=False, response=None,
                    error={"type": "TimeoutExpired", "error": "timed out"})  # fmt: skip
        codex_call(self.solver / "call-004", codex_events(completed=False), stored=False, response=None,
                   error={"type": "InfrastructureError", "error": "Evaluation cancelled"})  # fmt: skip
        self.judge()
        totals = ledger.usage_totals(self.rows())
        roles, models, total = totals["roles"], totals["models"], totals["total"]
        self.assertEqual(
            {role: entry["calls"] for role, entry in roles.items()},
            {"proposer": 1, "base_model": 4, "judge": 1},
        )
        base = roles["base_model"]
        self.assertEqual((base["failed"], base["interrupted"], base["unreported"]), (1, 1, 1))
        self.assertEqual((base["partial"], base["lower_bound"]), (1, 1))
        self.assertEqual(base["input"], 79144 + 31250 + 31250)
        self.assertAlmostEqual(base["weighted"], CODEX_WEIGHTED + 2 * CLAUDE_WEIGHTED)
        self.assertEqual(base["reasoning"], 5100)
        self.assertEqual(base["output"], 7400 - 5100 + 2 * 5600)
        self.assertEqual(sorted(models), ["claude-fable-5-1", "gpt-6-astra"])
        self.assertEqual(
            models["gpt-6-astra"]["roles"], {"proposer": 1, "base_model": 2, "judge": 1}
        )
        self.assertEqual(
            (models["gpt-6-astra"]["student"], models["claude-fable-5-1"]["student"]), (1, 2)
        )
        self.assertEqual(models["claude-fable-5-1"]["backend"], "claude")
        self.assertEqual(total["calls"], 6)
        self.assertAlmostEqual(total["weighted"], 3 * CODEX_WEIGHTED + 2 * CLAUDE_WEIGHTED)
        self.assertEqual(ledger.usage_totals([])["total"]["weighted"], 0)
        # By round (the harness of round N is what its proposal wrote and its evaluation ran), by
        # problem and by evaluation, which holds the harness run's calls and the judge's together.
        self.assertEqual(
            {key: entry["calls"] for key, entry in totals["harnesses"].items()},
            {"round 1": 5, "round 2": 1},
        )
        self.assertEqual(
            {key: entry["calls"] for key, entry in totals["problems"].items()}, {"p1": 5}
        )
        self.assertEqual(
            {key: entry["calls"] for key, entry in totals["evaluations"].items()},
            {"rounds/01/evaluation/problem_p1": 5},
        )

    def test_a_call_counts_in_the_evaluation_of_its_round_and_problem(self):
        base = "run:rounds/01/evaluation/problem_p1"
        calls = [
            {"id": base + "/solver-001/call-001", "kind": "base_model", "problem": "p1", "status": "ok", "usage": {"input": 10, "cached": 0, "output": 5, "reasoning": 0}, "tokens": ledger.breakdown({"input": 10, "output": 5})},
            {"id": "run:private/rounds/01/evaluation/problem_p1/judge-001/call-001", "kind": "ask", "model_name": "judge", "problem": "p1", "status": "running", "live": {"tokens": {"input": 7, "output": 1, "reasoning": 0, "total": 8}, "steps": {"model_steps": 2}}},
            {"id": "run:rounds/02/proposal/call-001", "kind": "ask", "model_name": "proposer", "status": "ok"},
        ]  # fmt: skip
        found = ledger.usage_totals(calls)["evaluations"]
        self.assertEqual(list(found), ["rounds/01/evaluation/problem_p1"])
        entry = found["rounds/01/evaluation/problem_p1"]
        self.assertEqual(
            (entry["calls"], entry["running"], entry["total"], entry["in_flight"]["total"]),
            (2, 1, 15, 8),
        )
        row = ledger.export_row(calls[1])
        self.assertEqual((row["live_total_at_least"], row["live_model_steps"]), (8, 2))
        self.assertIn("lower bound", row["live_note"])
        self.assertIsNone(ledger.export_row(calls[0])["live_total_at_least"])
        self.assertEqual(
            [ledger.role_of(call) for call in calls], ["base_model", "judge", "proposer"]
        )
        self.assertEqual(
            ledger.role_of({"kind": "student"}), "base_model"
        )  # The first version's word.


class ScanTests(Folders):
    """Which folders are calls, and what their paths and request.json say about them."""

    def test_a_call_is_a_folder_with_a_prompt_and_a_request_below_rounds_or_private_rounds(self):
        codex_call(self.proposals / "call-001", codex_events(), role="proposer", model=PROPOSER)
        claude_call(self.solver / "call-001", claude_events())
        self.judge()
        # Not calls: no request.json, a working folder, work set aside, a place outside rounds/.
        write(self.proposals / "call-002" / "prompt.txt", "just a prompt")
        for place in (self.solver / "work", self.proposals / "set-aside-001",
                      self.records / "workspace", self.records / "sandbox" / "x"):  # fmt: skip
            claude_call(place / "call-001", claude_events())
        found = ledger.scan_run(self.records)
        self.assertEqual(
            [row["id"] for row in found],
            [
                "run:private/rounds/01/evaluation/problem_p1/judge-001/call-001",
                "run:rounds/01/evaluation/problem_p1/solver-001/call-001",
                "run:rounds/02/proposal/call-001",
            ],
        )
        judge, base, proposal = found
        self.assertEqual(
            [
                (r["kind"], r["model_name"], r["step"], r["round"], r["problem"], r["sub"])
                for r in found
            ],
            [
                ("ask", "judge", "evaluation.judge", 1, "p1", "judge-001/call-001"),
                ("base_model", "base_model", "evaluation.solver", 1, "p1", "solver-001/call-001"),
                ("ask", "proposer", "proposal", 2, "", "call-001"),
            ],
        )
        self.assertEqual({r["records"] for r in found}, {"run"})
        self.assertEqual({r["run_id"] for r in found}, {"r1"})
        self.assertEqual((proposal["iteration"], base["iteration"]), (2, 1))
        self.assertEqual((base["student"], proposal["student"], judge["student"]), (2, None, None))
        self.assertEqual(ledger.scan_run(self.records, label="tcs2")[0]["records"], "tcs2")
        self.assertEqual(ledger.scan_run(self.root / "missing"), [])
        self.assertEqual(
            ledger.scan_run(self.records / "rounds" / "01"), []
        )  # No rounds/ below it.

    def test_the_problem_is_decoded_and_a_second_visit_of_a_step_keeps_its_name(self):
        for folder in ("problem_07_Naskrecki", "problem_a%2Fb", "problem_x%2E1"):
            claude_call(self.records / "rounds" / "01" / "evaluation" / folder / "solver-001" / "call-001",
                        claude_events())  # fmt: skip
        codex_call(self.records / "rounds" / "03" / "proposal-2" / "call-001", codex_events(),
                   role="proposer", model=PROPOSER)  # fmt: skip
        found = {row["problem"] or row["step"]: row for row in self.rows()}
        self.assertEqual(sorted(found), ["07_Naskrecki", "a/b", "proposal", "x.1"])
        self.assertEqual(found["proposal"]["round"], 3)
        self.assertEqual(
            found["a/b"]["id"], "run:rounds/01/evaluation/problem_a%2Fb/solver-001/call-001"
        )

    def test_a_failed_attempt_is_a_call_when_it_holds_a_prompt_and_a_request(self):
        """runtime.set_aside moves the failed attempt's records into call-NNN/failed-NN/ and the retry
        goes on in call-NNN/. Listed when the attempt's folder holds prompt.txt and request.json."""
        call = self.proposals / "call-001"
        codex_call(call / "failed-01", codex_events(completed=False), role="proposer", model=PROPOSER,
                   stored=False, response=None, error={"type": "InfrastructureError", "error": "stalled"})  # fmt: skip
        write_json(
            call / "failed-02" / "error.json", {"error": "no prompt"}
        )  # What set_aside leaves.
        codex_call(call, codex_events(), role="proposer", model=PROPOSER)
        found = self.rows("proposer")
        self.assertEqual([row["sub"] for row in found], ["call-001", "call-001/failed-01"])
        retry, failed = found
        self.assertEqual((retry["status"], failed["status"]), ("ok", "error"))
        self.assertEqual(failed["id"], "run:rounds/02/proposal/call-001/failed-01")
        self.assertEqual((failed["step"], failed["call"], failed["attempt"]), ("proposal", 1, 1))
        self.assertIn("A failed attempt", " ".join(ledger.call_detail(failed)["notes"]))
        self.assertNotIn("A failed attempt", " ".join(ledger.call_detail(retry)["notes"]))

    def test_a_failed_attempt_that_kept_only_the_clis_records_is_described_by_its_call(self):
        """runtime.set_aside moves launch.json, stdout.jsonl, process.json, error.json ... into
        failed-NN/ but not prompt.txt and request.json, which the retry rewrites in call-NNN/. The
        attempt used tokens, so it is a row, described by the call that holds it."""
        call = self.proposals / "call-001"
        failed = claude_proposal(call / "failed-01", claude_events(result=None), stored=False,
                                 response=None, error={"type": "InfrastructureError", "error": "stalled"})  # fmt: skip
        for name in ("prompt.txt", "request.json"):
            (failed / name).unlink()
        claude_proposal(call, claude_events())
        request = json.loads((call / "request.json").read_text(encoding="utf-8"))
        write_json(call / "request.json", dict(request, resumed_from="call-001/failed-01"))
        # Not a failed attempt of a call: a folder of that name beside the call, with a stream.
        claude_proposal(self.proposals / "failed-02", claude_events(), role="proposer")
        for name in ("prompt.txt", "request.json"):
            (self.proposals / "failed-02" / name).unlink()
        retry, attempt = self.rows("proposer")
        self.assertEqual((retry["sub"], attempt["sub"]), ("call-001", "call-001/failed-01"))
        self.assertEqual(
            (attempt["kind"], attempt["model_name"], attempt["backend"], attempt["step"]),
            ("ask", "proposer", "claude", "proposal"),
        )
        self.assertEqual((attempt["status"], attempt["unreadable"]), ("error", False))
        self.assertTrue(attempt["usage_lower_bound"] and attempt["usage"]["output"] > 0)
        self.assertEqual(attempt["prompt_bytes"], len("prove it"))
        self.assertIsNone(
            attempt["resumed_from"]
        )  # The call's own request says it resumed this one.
        self.assertEqual(retry["resumed_from"], attempt["id"])
        detail = ledger.call_detail(attempt)
        self.assertEqual(
            (detail["prompt"], detail["request"]["model_name"]), ("prove it", "proposer")
        )
        self.assertIn("prompt and request shown are that call's", " ".join(detail["notes"]))
        self.assertEqual(ledger.usage_totals([retry, attempt])["total"]["calls"], 2)

    def test_a_retry_that_resumed_the_session_of_its_failed_attempt_links_to_it(self):
        call = self.proposals / "call-001"
        codex_call(call / "failed-01", codex_events(completed=False), role="proposer", model=PROPOSER,
                   stored=False, response=None, error={"type": "InfrastructureError", "error": "stalled"})  # fmt: skip
        codex_call(call, codex_events(), role="proposer", model=PROPOSER)
        request = json.loads((call / "request.json").read_text(encoding="utf-8"))
        write_json(call / "request.json", dict(request, resumed_from="call-001/failed-01"))
        retry = next(row for row in self.rows("proposer") if row["sub"] == "call-001")
        failed_id = "run:rounds/02/proposal/call-001/failed-01"
        self.assertEqual(retry["resumed_from"], failed_id)
        self.assertEqual(ledger.call_detail(retry)["request"]["resumed_from"], failed_id)

    def test_a_resumed_session_names_the_call_it_continues(self):
        first = codex_call(
            self.proposals / "call-001", codex_events(), role="proposer", model=PROPOSER
        )
        second = codex_call(
            self.proposals / "call-002", codex_events(), role="proposer", model=PROPOSER
        )
        request = json.loads((second / "request.json").read_text(encoding="utf-8"))
        # The step records a path from the records folder.
        write_json(
            second / "request.json", dict(request, resumed_from="rounds/02/proposal/call-001")
        )
        # A goal session of a harness run names the folder next to its own.
        goal = codex_call(self.solver / "call-003", codex_events(), model=CODEX)
        write_json(
            goal / "request.json",
            dict(json.loads((goal / "request.json").read_text()), resumed_from="call-001"),
        )
        codex_call(self.solver / "call-001", codex_events())
        found = {row["sub"]: row for row in self.rows()}
        self.assertEqual(found["call-002"]["resumed_from"], "run:rounds/02/proposal/call-001")
        self.assertEqual(found["solver-001/call-003"]["resumed_from"],
                         "run:rounds/01/evaluation/problem_p1/solver-001/call-001")  # fmt: skip
        self.assertIsNone(found["call-001"]["resumed_from"])
        self.assertTrue(first.is_dir())
        # Something that names no folder stays as it was recorded; so does a path that leaves the records.
        for text in ("call-009", "../../outside", "/etc"):
            write_json(second / "request.json", dict(request, resumed_from=text))
            found = {row["sub"]: row for row in self.rows("proposer")}
            self.assertEqual(found["call-002"]["resumed_from"], text)

    def test_a_folder_that_says_nothing_is_what_its_place_says_it_is(self):
        """Unreadable request.json: no kind or model in it. A call next to a harness run's launch.json
        is a base model's; any other is a session of an ask step."""
        claude_call(self.solver / "call-001", claude_events())
        codex_call(self.proposals / "call-001", codex_events(), role="proposer", model=PROPOSER)
        write(self.solver / "call-001" / "request.json", "[1]")
        write(self.proposals / "call-001" / "request.json", "{not json")
        base, ask = sorted(self.rows(), key=lambda row: row["sub"])[::-1]
        self.assertEqual(
            (base["kind"], base["model_name"], base["step"], base["problem"]),
            ("base_model", "", "evaluation.solver", "p1"),
        )
        self.assertEqual((ask["kind"], ask["model_name"], ask["step"]), ("ask", "", "proposal"))
        self.assertEqual((base["unreadable"], ask["unreadable"]), (True, True))
        self.assertEqual(ledger.role_of(ask), "")

    def test_the_old_role_names_are_a_kind_and_a_model_name(self):
        """Records an import copied from the first version: request.json says role, the proposal is a
        proposal-NNN folder, the judge's calls are attempt-K folders."""
        codex_call(
            self.proposals / "proposal-001",
            codex_events(),
            role="proposer",
            model=PROPOSER,
            old=True,
        )
        codex_call(self.solver / "call-001", codex_events(), old=True)
        claude_call(self.solver / "call-002", claude_events(), old=True)
        codex_call(self.judges / "judge-001" / "attempt-1", codex_events(), role="judge", model=JUDGE,
                   old=True, access=profile("mh_judge", "/s", mode="read"))  # fmt: skip
        found = {row["sub"]: row for row in self.rows()}
        self.assertEqual(
            {sub: (row["kind"], row["model_name"], row["step"]) for sub, row in found.items()},
            {
                "proposal-001": ("ask", "proposer", "proposal"),
                "solver-001/call-001": ("base_model", "gpt-6-astra", "evaluation.solver"),
                "solver-001/call-002": ("base_model", "claude-fable-5-1", "evaluation.solver"),
                "judge-001/attempt-1": ("ask", "judge", "evaluation.judge"),
            },
        )
        self.assertEqual(
            [found[sub]["student"] for sub in ("solver-001/call-001", "solver-001/call-002")],
            [1, 2],
        )
        self.assertEqual(ledger.role_of(found["proposal-001"]), "proposer")
        self.assertEqual(ledger.role_of(found["solver-001/call-001"]), "base_model")

    @needs_yaml
    def test_a_base_model_is_found_by_its_models_entry_else_by_its_place_in_the_harness_run(self):
        self.text = workflow_text()
        codex_call(self.solver / "call-001", codex_events())
        claude_call(self.solver / "call-002", claude_events())
        for name, number in (("base_model", 1), ("second_base_model", 2)):
            path = self.solver / f"call-00{number}" / "request.json"
            write_json(path, dict(json.loads(path.read_text()), model_name=name))
        self.assertEqual([row["student"] for row in self.rows("base_model")], [1, 2])
        # Calls that name an entry the workflow does not have are told by the order in launch.json.
        for number in (1, 2):
            path = self.solver / f"call-00{number}" / "request.json"
            write_json(path, dict(json.loads(path.read_text()), model_name="renamed"))
        self.assertEqual([row["student"] for row in self.rows("base_model")], [1, 2])
        # An entry the workflow names wins over a harness run that listed its models differently.
        episode(self.solver, students=(CLAUDE, CODEX))
        write_json(
            self.solver / "call-001" / "request.json",
            dict(
                json.loads((self.solver / "call-001" / "request.json").read_text()),
                model_name="second_base_model",
            ),
        )
        self.assertEqual([row["student"] for row in self.rows("base_model")], [2, 1])

    def test_what_made_a_session_ending_ends_its_calls(self):
        """A call with no record of its own end is "running" only while nothing says that what made
        it has ended: its step's marker, its review's result or error, a later call, a later try."""
        call = codex_call(self.proposals / "call-001", codex_events(completed=False), role="proposer",
                          model=PROPOSER, ended=False, stored=False, response=None)  # fmt: skip
        self.assertEqual(self.row("proposer")["status"], "running")
        write_json(self.records / "rounds" / "02" / "proposal.json", {"status": "done"})
        row = self.row("proposer")
        self.assertEqual(row["status"], "interrupted")
        self.assertTrue(call.is_dir())
        (self.records / "rounds" / "02" / "proposal.json").unlink()
        write_json(
            self.proposals / "error.json", {"error": "every attempt failed"}
        )  # The step's own.
        self.assertEqual(self.row("proposer")["status"], "interrupted")

    def test_a_paused_harness_run_ends_the_calls_it_had_in_flight(self):
        claude_call(
            self.solver / "call-001",
            claude_events(result=None),
            ended=False,
            stored=False,
            response=None,
        )
        self.assertEqual(self.row("base_model")["status"], "running")
        write_json(self.solver / "state.json", {"status": "running"})
        self.assertEqual(self.row("base_model")["status"], "running")
        write_json(
            self.solver / "state.json", {"status": "paused", "pause": {"kind": "usage_limit"}}
        )
        self.assertEqual(self.row("base_model")["status"], "interrupted")  # Continue resumes it.


class ResearchTests(unittest.TestCase):
    """The researcher's calls of Start research: a session folder per research, in <base>/<stamp>/."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ledger-research-")
        self.addCleanup(holder.cleanup)
        self.base = Path(holder.name).resolve() / "research"
        self.session = self.base / "20261007-101500"
        write_json(self.session / "now.json", {"state": "running", "flow": "research"})
        ledger.forget()
        self.addCleanup(ledger.forget)

    def call(self, name, **request):
        folder = claude_proposal(self.session / "find_papers" / name, claude_events())
        saved = json.loads((folder / "request.json").read_text(encoding="utf-8"))
        saved.update(model_name="researcher", step="find_papers", **request)
        write_json(folder / "request.json", saved)
        return folder

    def test_a_session_has_its_calls_in_the_step_folder(self):
        self.call("call-001")
        self.call("call-002", resumed_from="find_papers/call-001")
        claude_call(
            self.session / "find_papers" / "workspace" / "call-001", claude_events()
        )  # Scratch.
        (self.base / "stray").mkdir()  # Not a session.
        found = ledger.scan_research(self.base)
        self.assertEqual(
            [row["id"] for row in found],
            [
                "research:20261007-101500/find_papers/call-001",
                "research:20261007-101500/find_papers/call-002",
            ],
        )
        first, second = found
        self.assertEqual(
            (first["kind"], first["model_name"], first["step"], first["sub"], first["records"]),
            ("ask", "researcher", "find_papers", "call-001", "research"),
        )
        self.assertEqual(
            (first["run_id"], first["round"], first["iteration"], first["problem"]),
            (None, None, None, ""),
        )
        self.assertIsNone(first["resumed_from"])
        self.assertEqual(second["resumed_from"], "research:20261007-101500/find_papers/call-001")
        detail = ledger.call_detail(second)
        self.assertEqual(
            detail["request"]["resumed_from"], "research:20261007-101500/find_papers/call-001"
        )

    def test_the_last_call_of_a_session_is_in_flight_until_the_step_has_ended(self):
        folder = self.call("call-001")
        for name in ("process.json", "usage.json", "response.txt"):
            (folder / name).unlink()
        self.assertEqual(ledger.scan_research(self.base)[0]["status"], "running")
        write_json(self.session / "find_papers.json", {"status": "done"})
        self.assertEqual(ledger.scan_research(self.base)[0]["status"], "interrupted")

    def test_a_session_of_the_first_version_is_listed_read_only_as_the_researchers(self):
        old = self.base / "20261006-201137"
        write_json(old / "request.json", {"task": "x"})  # Its records, beside call-001.
        claude_proposal(old / "call-001", claude_events(), role="proposer", old=True)
        write_json(old / "result.json", {"status": "done"})
        found = ledger.scan_research(self.base)
        self.assertEqual([row["id"] for row in found], ["research:20261006-201137/call-001"])
        row = found[0]
        self.assertEqual(
            (row["kind"], row["model_name"], row["step"], row["sub"]),
            ("ask", "researcher", "", "call-001"),
        )
        self.assertEqual((row["records"], row["status"], row["run_id"]), ("research", "ok", None))
        self.assertEqual(ledger.scan_research(self.base / "missing"), [])
        self.assertEqual(ledger.role_of(row), "researcher")


class RowTests(Folders):
    FLAGS = ("usage_partial", "usage_lower_bound", "fake", "tools", "unreadable")

    def test_every_row_carries_the_same_fields(self):
        claude_call(self.solver / "call-001", claude_events())
        codex_call(self.proposals / "call-001", codex_events(), role="proposer", model=PROPOSER)
        self.judge()
        self.judge(call="call-002", ended=False, stored=False, response=None)
        found = self.rows()
        self.assertEqual(
            [ledger.role_of(row) for row in found], ["judge", "judge", "base_model", "proposer"]
        )
        names = set(ledger._fields())
        for row in found:
            self.assertEqual(set(row), names)
            self.assertEqual([type(row[flag]) for flag in self.FLAGS], [bool] * len(self.FLAGS))
            self.assertIn(row["status"], ("running", "ok", "error", "interrupted"))
            self.assertIn(row["weights_source"], ("call", "workflow", "default"))
        self.assertEqual(
            [row["sub"] for row in found],
            ["judge-001/call-001", "judge-001/call-002", "solver-001/call-001", "call-001"],
        )
        self.assertEqual(found[1]["status"], "running")
        self.assertFalse(names & {"harness", "comparison", "role", "judge", "outside_round"})

    def test_helpers_other_modules_rely_on(self):
        folder = write_json(self.root / "x" / "process.json", {}).parent
        marks = ledger.signature(folder, ("process.json", "missing.json"))
        self.assertEqual((len(marks[0]), marks[1]), (3, None))
        write_json(folder / "process.json", {"elapsed_seconds": 1})
        self.assertNotEqual(ledger.signature(folder, ("process.json", "missing.json")), marks)
        self.assertEqual(ledger.stat(folder / "process.json")[0], 22)
        self.assertIsNone(ledger.stat(folder / "missing.json"))
        self.assertTrue(ledger.stopped({"type": "KeyboardInterrupt", "error": ""}))
        self.assertTrue(
            ledger.stopped({"type": "InfrastructureError", "error": "Evaluation cancelled"})
        )
        self.assertFalse(ledger.stopped({"type": "TimeoutExpired", "error": "timed out"}))
        self.assertFalse(ledger.stopped(None))
        self.assertEqual(ledger.read_json(write(self.root / "n.json", "[NaN, 1e999, -Infinity, 2.5]")),
                         [None, None, None, 2.5])  # fmt: skip
        self.assertEqual(ledger.read_text(self.root / "missing.txt"), ("", False, 0))
        self.assertEqual(ledger.last_activity(self.root / "missing.jsonl", "codex"), "")

    def test_a_call_whose_folder_is_gone_still_opens(self):
        call = claude_call(self.solver / "call-001", claude_events())
        row = self.row("base_model")
        shutil.rmtree(call)
        detail = ledger.call_detail(row)
        self.assertEqual((detail["files"], detail["prompt"], detail["stream"]), ([], "", None))
        self.assertEqual(ledger.call_timeline(row), {"entries": [], "total": 0, "offset": 0})
        self.assertEqual((ledger.call_line(row, 1), ledger.tool_results(row)), ("", []))
        self.assertEqual(self.rows(), [])
        self.assertEqual([key for key in ledger._final if "call-001" in key], [])

    def test_a_scan_twice_gives_the_same_rows_and_forgets_what_was_deleted(self):
        claude_call(self.solver / "call-001", claude_events())
        codex_call(self.proposals / "call-001", codex_events(), role="proposer", model=PROPOSER)
        self.assertEqual(self.rows(), self.rows())
        shutil.rmtree(self.proposals)
        self.assertEqual(len(self.rows()), 1)
        self.assertEqual([key for key in ledger._final if "proposal" in key], [])


class DetailTests(Folders):
    def test_a_call_in_full(self):
        warnings = {"errors": [{"type": "error", "message": "Reconnecting... 1/5"}],
                    "policy_denials": ["codex_core::tools::router: error=blocked by policy"]}  # fmt: skip
        call = codex_call(
            self.solver / "call-001",
            codex_events(),
            model=dict(CODEX, effort="low"),
            warnings=warnings,
        )
        write(call / "reasoning.md", "# Reasoning summaries\n")
        episode(
            self.solver,
            {"status": "ok", "calls": 1, "seconds": 3.0, "cost_usd": 0.5, "sandbox": "codex"},
        )
        row = self.row("base_model")
        # Codex reconnecting by itself is no finding: the one warning is the sandbox's denial.
        self.assertEqual(
            (row["warnings"], row["effort"], row["sandbox"], row["network"]),
            (1, "low", "mh_base_model", False),
        )
        detail = ledger.call_detail(row)
        self.assertEqual(detail["warnings"], warnings)
        self.assertEqual((detail["response"], detail["prompt"]), ("done", "prove it"))
        self.assertEqual(detail["reasoning"], "# Reasoning summaries\n")
        self.assertEqual(detail["settings"]["effort"], "low")
        self.assertEqual(
            (detail["settings"]["kind"], detail["settings"]["model_name"]),
            ("base_model", "base_model"),
        )
        self.assertEqual(detail["settings"]["tools"], ["shell", "file changes"])
        self.assertEqual(
            (detail["episode"]["status"], detail["episode"]["configured_effort"]), ("ok", "max")
        )
        self.assertEqual(detail["access"]["summary"][-1], "Network: off.")
        self.assertIsNone(detail["judge"])
        self.assertIsNone(detail["goal"])
        exported = ledger.export_row(row)
        self.assertEqual(set(exported), set(ledger.EXPORT_COLUMNS))
        self.assertEqual(
            (exported["weight_output"], exported["weights_source"], exported["warnings"]),
            (5.0, "call", 1),
        )
        self.assertEqual(
            (exported["model_name"], exported["step"], exported["round"]),
            ("base_model", "evaluation.solver", 1),
        )
        self.assertAlmostEqual(exported["weighted"], CODEX_WEIGHTED)
        self.assertEqual((exported["output"], exported["reasoning"]), (7400 - 5100, 5100))
        self.assertEqual(detail["episode"]["tokens"], None)  # The episode result names no usage.
        quoted = ledger.quoted(row)
        self.assertEqual((quoted["sent"]["prompt"], quoted["received"]), ("prove it", "done"))
        self.assertEqual(quoted["warnings_raw"], warnings)
        self.assertIn("Network: off.", quoted["sent"]["access"])

    def test_what_a_reader_is_told_names_no_money_and_no_student(self):
        claude_call(self.solver / "call-001", claude_events(), stored=False, response=None,
                    error={"type": "InfrastructureError", "error": "Evaluation cancelled"})  # fmt: skip
        codex_call(self.solver / "call-002", codex_events(completed=False), stored=False, response=None,
                   error=FAILED)  # fmt: skip
        codex_call(self.solver / "call-003", codex_events(), old=True)
        codex_call(
            self.proposals / "call-001" / "failed-01",
            codex_events(),
            role="proposer",
            model=PROPOSER,
        )
        self.judge()
        episode(self.solver, {"status": "timeout", "error": "Whole-problem time limit exceeded"})
        words = []
        for row in self.rows():
            detail = ledger.call_detail(row)
            words += detail["notes"] + detail["about"] + [row["note"], str(row["error"])]
        text = "\n".join(words)
        self.assertGreater(len(text), 500)
        # (The word of the first version, written in two pieces: this file is read for it as well.)
        self.assertNotRegex(text, r"(?i)\b" + "stud" + r"ents?\b|\busd\b|dollar|\$")


def sub_agent(thread, parent, path, **usage):
    """A usage.json entry of one of Codex's sub-agents, as runtime appends it (sub_agents: true)."""
    return {**usage, "sub_agent": {"thread_id": thread, "agent_path": path, "parent_thread_id": parent,
                                   "model": "gpt-6-astra", "effort": "max"}}  # fmt: skip


class SubAgentTests(Folders):
    """A Codex call of a model with sub_agents: true: usage.json holds the main agent's turns and one
    entry per sub-agent (a "sub_agent" object). The sub-agents' tokens count for the call, in its row
    and in every total; they are no turns of the call, and no calls or attempts of their own."""

    HELPER = {"input_tokens": 20000, "cached_input_tokens": 15000, "output_tokens": 3000,
              "reasoning_output_tokens": 2000}  # fmt: skip
    NESTED = {"input_tokens": 1000, "cached_input_tokens": 0, "output_tokens": 100,
              "reasoning_output_tokens": 0}  # fmt: skip

    def call(self):
        folder = codex_call(self.solver / "call-001", codex_events())
        records = json.loads((folder / "usage.json").read_text())
        records += [sub_agent("t-1", "t", "/root/helper", **self.HELPER),
                    sub_agent("t-2", "t-1", "/root/helper/check", **self.NESTED)]  # fmt: skip
        write_json(folder / "usage.json", records)
        return folder

    def test_the_row_and_the_totals_count_every_agent(self):
        self.call()
        row = self.row("base_model")
        main, helper, nested = CODEX_USAGE, self.HELPER, self.NESTED
        self.assertEqual(
            self.tokens(row),
            (sum(x["input_tokens"] for x in (main, helper, nested)),
             sum(x["output_tokens"] for x in (main, helper, nested))),
        )  # fmt: skip
        self.assertEqual(row["usage"]["reasoning"], 5100 + 2000)
        self.assertEqual(row["turns"], 1)  # the main agent's one turn: a sub-agent is no turn
        weighted = CODEX_WEIGHTED + (5000 + 15000 * 0.1 + 3000 * 5) + (1000 + 100 * 5)
        self.assertAlmostEqual(row["tokens"]["weighted"], weighted)
        totals = ledger.usage_totals(self.rows())
        self.assertEqual(totals["total"]["calls"], 1)
        self.assertEqual(totals["total"]["failed"], 0)
        self.assertAlmostEqual(totals["total"]["weighted"], weighted)
        self.assertAlmostEqual(totals["roles"]["base_model"]["weighted"], weighted)
        self.assertEqual(totals["roles"]["base_model"]["reasoning"], 7100)

    def test_the_call_page_breaks_its_tokens_down_by_agent(self):
        self.call()
        row = self.row("base_model")
        agents = ledger.call_detail(row)["agents"]
        self.assertEqual(
            [(a["agent"], a["thread_id"], a["agent_path"], a["parent_thread_id"], a["records"]) for a in agents],
            [("main", None, None, None, 1), ("sub_agent", "t-1", "/root/helper", "t", 1),
             ("sub_agent", "t-2", "/root/helper/check", "t-1", 1)],
        )  # fmt: skip
        self.assertEqual((agents[1]["model"], agents[1]["effort"]), ("gpt-6-astra", "max"))
        self.assertEqual(agents[2]["tokens"]["total"], 1100)
        self.assertAlmostEqual(
            sum(a["tokens"]["weighted"] for a in agents), row["tokens"]["weighted"]
        )
        self.assertEqual(sum(a["tokens"]["total"] for a in agents), row["tokens"]["total"])

    def test_a_call_without_sub_agents_has_no_breakdown(self):
        codex_call(self.solver / "call-001", codex_events())
        claude_call(self.solver / "call-002", claude_events())
        for row in self.rows():
            self.assertIsNone(ledger.call_detail(row)["agents"], row["id"])

    def test_a_sub_agent_entry_with_odd_fields_still_counts(self):
        folder = codex_call(self.solver / "call-001", codex_events())
        records = json.loads((folder / "usage.json").read_text())
        records += [{"input_tokens": 10, "output_tokens": 1, "sub_agent": {"thread_id": None}},
                    {"input_tokens": 5, "output_tokens": 1, "sub_agent": "odd"}]  # fmt: skip
        write_json(folder / "usage.json", records)
        row = self.row("base_model")
        self.assertEqual(self.tokens(row), (79144 + 15, 7400 + 2))
        self.assertEqual(row["turns"], 1)
        agents = ledger.call_detail(row)["agents"]
        self.assertEqual([a["agent"] for a in agents], ["main", "sub_agent", "sub_agent"])


class AccessTests(unittest.TestCase):
    def test_a_permission_profile_in_plain_words(self):
        memory, papers = "/runs/memory", "/runs/papers"
        request = {
            "backend": "codex",
            "access": profile("mh_proposer", "/w", read=(memory,), write=(papers,), network=True),
        }
        found = ledger.access_of(request, {"cwd": "/w"})
        self.assertEqual(
            (found["mode"], found["profile"], found["network"]),
            ("permission_profile", "mh_proposer", True),
        )
        self.assertEqual(
            (found["read"], found["write"], found["system"]),
            ([memory], [papers], ["/opt/homebrew"]),
        )
        self.assertEqual(
            found["summary"][1],
            f"Reads: its working folder, {memory}, the system minimum and the installed tools listed below.",
        )
        self.assertEqual(
            found["summary"][2:], [f"Writes: its working folder, {papers}.", "Network: on."]
        )
        judge = ledger.access_of(
            {"backend": "codex", "access": profile("mh_judge", "/s", mode="read")}, {"cwd": "/s"}
        )
        self.assertEqual(
            (judge["workspace_access"], judge["summary"][2], judge["summary"][3]),
            ("read", "Writes: nothing.", "Network: off."),
        )
        base = ledger.access_of(
            {"backend": "codex", "access": profile("mh_base_model", "/w", write=("/w",))},
            {"cwd": "/w"},
        )
        self.assertEqual(base["summary"][2], "Writes: its working folder.")

    def test_the_legacy_sandbox_and_a_call_that_records_none(self):
        legacy = {
            "sandbox": "workspace-write",
            "writable_roots": ["/w", "/runs/papers"],
            "network": True,
        }
        found = ledger.access_of({"backend": "codex", "access": legacy}, {"cwd": "/w"})
        self.assertEqual(found["summary"][1:], ["Reads: every file this user account can read.",
                                                "Writes: its working folder, /runs/papers.", "Network: on."])  # fmt: skip
        found = ledger.access_of(
            {
                "backend": "codex",
                "access": {"sandbox": "read-only", "writable_roots": [], "network": False},
            },
            {},
        )
        self.assertIn("read-only mode", found["summary"][0])
        self.assertEqual(found["summary"][2], "Writes: nothing.")
        self.assertEqual(
            ledger.access_of({}, {})["summary"],
            ["request.json does not record the sandbox of this call."],
        )

    def test_claude_code_in_words(self):
        tools = ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "WebSearch"]
        # A record of the first version: tools and the folders its shell may not read.
        found = ledger.access_of(
            {"backend": "claude", "tools": tools, "deny_read": ["/repo", "/runs/memory"]},
            {"cwd": "/w"},
        )
        self.assertEqual(
            (
                found["mode"],
                found["workspace_access"],
                found["write"],
                found["hidden"],
                found["network"],
            ),
            ("claude", "write", [], ["/repo", "/runs/memory"], False),
        )
        self.assertIn("restricted file tools (Read, Write, Edit, Glob, Grep)", found["summary"][0])
        self.assertIn("Shell (Bash)", found["summary"][1])
        self.assertEqual(
            found["summary"][2],
            "Network: off for the shell and WebFetch; the hosted web search runs on the provider's side.",
        )
        # A session of an ask step that has no tools: no files, no shell, only the hosted web search.
        found = ledger.access_of(
            {
                "backend": "claude",
                "tools": ["WebSearch"],
                "access": {"sandbox": "claude", "network": False},
            },
            {"cwd": "/w"},
        )
        self.assertEqual((found["workspace_access"], found["read"], found["write"]), ("", [], []))
        self.assertEqual(
            found["summary"][:2],
            ["Claude Code without file tools: it can neither read nor write files.", "No shell."],
        )
        # With the folders and the network an ask step was given, and a base model's sandbox.
        access = {"sandbox": "claude", "network": True, "writable_roots": ["/w", "/papers"],
                  "add_dirs": ["/papers", "/answers"], "read_only": ["/answers"], "hidden": ["/prompts"]}  # fmt: skip
        found = ledger.access_of(
            {"backend": "claude", "tools": tools, "access": access, "ultracode": True},
            {"cwd": "/w"},
        )
        self.assertEqual((found["read"], found["write"], found["read_only"], found["hidden"], found["network"]),
                         (["/papers"], ["/papers"], ["/answers"], ["/prompts"], True))  # fmt: skip
        self.assertIn(
            "Network: on, for the shell and the WebFetch tool", " ".join(found["summary"])
        )
        self.assertIn("Ultracode", " ".join(found["summary"]))


class StreamTests(Folders):
    def test_tool_results_are_given_in_full(self):
        long = "x" * 20000
        events = [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "u1", "name": "Read", "input": {"file_path": "a"}}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "u1", "content": [{"type": "text", "text": long}]}]}},
            {"type": "assistant", "message": {"content": [{"type": "text", "text": "done"}]}},
        ]  # fmt: skip
        call = claude_call(self.solver / "call-001", events)
        row = self.row("base_model")
        self.assertEqual(ledger.tool_results(row), [{"line": 2, "tool": "Read", "text": long}])
        shown = ledger.call_timeline(row)["entries"][1]
        self.assertEqual((len(shown["text"]), shown["len"]), (ledger.TEXT_LIMIT, 20000))
        self.assertEqual(ledger.call_detail(row)["stream"]["sent_chars"], 20000)
        shutil.rmtree(call)
        self.assertEqual(ledger.tool_results(row), [])

    def test_codex_tool_results_include_search_results_but_not_unfinished_commands(self):
        events = [
            {"type": "item.started", "item": {"id": "item_0", "type": "command_execution",
                                              "command": "cat a", "aggregated_output": "", "exit_code": None}},
            {"type": "item.completed", "item": {"id": "item_0", "type": "command_execution",
                                                "command": "cat a", "aggregated_output": "A" * 9000, "exit_code": 0}},
            {"type": "item.completed", "item": {"id": "ws_1", "type": "web_search", "query": "old codex",
                                                "action": {"type": "search"}}},
            {"type": "item.completed", "item": {"id": "ws_2", "type": "web_search", "query": "new codex",
                                                "results": [{"title": "T", "url": "u", "snippet": "TEXT GIVEN"}]}},
            {"type": "item.started", "item": {"id": "item_3", "type": "command_execution",
                                              "command": "sleep 9", "aggregated_output": "so far", "exit_code": None}},
        ]  # fmt: skip
        codex_call(self.proposals / "call-001", events, role="proposer", model=PROPOSER)
        row = self.row("proposer")
        results = ledger.tool_results(row)
        self.assertEqual(
            [(r["line"], r["tool"], len(r["text"])) for r in results[:1]], [(2, "shell", 9000)]
        )
        self.assertEqual((results[1]["line"], results[1]["tool"]), (4, "web_search"))
        self.assertIn("TEXT GIVEN", results[1]["text"])
        self.assertEqual(len(results), 2)

    def test_the_timeline_shows_reasoning_errors_and_searches(self):
        events = [
            {"type": "thread.started", "thread_id": "t"},
            {"type": "item.completed", "item": {"id": "r1", "type": "reasoning", "text": "**Checking**"}},
            {"type": "error", "message": "Reconnecting... 1/5"},
            {"type": "item.completed", "item": {"id": "e1", "type": "error", "message": "model rerouted"}},
            {"type": "item.completed", "item": {"id": "t1", "type": "todo_list", "items": [{"text": "a", "completed": True}]}},
            {"type": "item.completed", "item": {"id": "ws", "type": "web_search", "query": "q1",
                                                "action": {"type": "search"}}},
            {"type": "item.completed", "item": {"id": "m", "type": "agent_message", "text": "{}"}},
            {"type": "turn.completed", "usage": {"input_tokens": 9}},
        ]  # fmt: skip
        timeline = ledger.parse_codex([json.dumps(event) for event in events])["timeline"]
        kinds = [(entry["kind"], entry["title"]) for entry in timeline.entries]
        self.assertEqual(kinds, [("init", "Session started"), ("reasoning", "Reasoning summary"),
                                 ("error", "Error event"), ("error", "Error item"), ("note", "To-do list"),
                                 ("tool_call", "Hosted web search"), ("message", "Assistant message"),
                                 ("result", "Turn completed")])  # fmt: skip
        self.assertEqual(timeline.errors, ['"Reconnecting... 1/5"', "model rerouted"])
        self.assertEqual((timeline.queries, timeline.tools), (["q1"], {"web_search": 1}))
        self.assertEqual(timeline.entries[4]["text"], "[x] a")

    def test_an_unfinished_last_line_is_not_an_error(self):
        events = claude_events(result=None)
        text = lines(events[:2]) + "not json\n" + lines(events[2:]) + '{"type": "assistant", "mess'
        stream = write(self.root / "stdout.jsonl", text)
        parsed = ledger.parse_stream(stream, "claude")
        notes = [entry for entry in parsed["entries"] if entry["title"] == "Unparseable line"]
        self.assertEqual([(entry["line"], entry["text"]) for entry in notes], [(3, "not json\n")])
        self.assertEqual(parsed["stats"]["errors"], [])
        found = ledger.stream_usage(stream, "claude")
        self.assertEqual(
            (ledger.tally(found["records"], "claude")["input"], found["final"]), (31250, False)
        )
        # The same for lines handed over without their line endings, as the tests of parse_* do.
        parsed = ledger.parse_codex(['{"type": "turn.started"}', "not json", '{"type": "turn.sta'])
        self.assertEqual([entry["line"] for entry in parsed["timeline"].entries], [2])

    def test_half_a_surrogate_pair_cannot_make_a_response_unencodable(self):
        half = (
            '{"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": "u",'
        )
        half += ' "content": "cut \\ud83d"}]}}\n'
        whole = '{"type": "assistant", "message": {"content": [{"type": "text", "text": "\\ud83d\\ude00"}]}}\n'
        call = claude_call(self.solver / "call-001", [])
        write(call / "stdout.jsonl", half + whole)
        write(call / "error.json", '{"type": "X", "error": "bad \\udc00 text"}')
        row = self.row("base_model")  # rows() encodes what it returns.
        self.assertEqual(row["error"], "bad \ufffd text")
        entries = ledger.call_timeline(row)["entries"]
        self.assertEqual([entry["text"] for entry in entries], ["cut \ufffd", "\U0001f600"])
        everything = [ledger.call_detail(row), ledger.tool_results(row), ledger.call_line(row, 1),
                      ledger.last_activity(call / "stdout.jsonl", "claude")]  # fmt: skip
        json.dumps(everything, ensure_ascii=False).encode("utf-8")
        self.assertIn("cut \ufffd", ledger.call_line(row, 1))


GOAL_USAGE = {
    "input_tokens": 1000,
    "cached_input_tokens": 800,
    "output_tokens": 100,
    "reasoning_output_tokens": 60,
}


# goal.json as goal.py writes it.
GOAL_JSON = {
    "version": 1,
    "thread_id": "thr-1",
    "rollout": "/c/sessions/rollout-thr-1.jsonl",
    "objective": "Solve it",
    "mode": True,
    "status": "complete",
    "statuses": [
        {"at": 1791000001.5, "status": "active"},
        {"at": 1791000090.0, "status": "complete"},
    ],
    "turns": [
        {
            "id": "turn-a",
            "trigger": "explicit",
            "at": 1791000001.0,
            "ended": 1791000050.0,
            "status": "completed",
        },
        {
            "id": "turn-b",
            "trigger": "auto",
            "at": 1791000052.0,
            "ended": 1791000090.0,
            "status": "completed",
        },
    ],
    "compactions": 1,
    "resumed": False,
    "resumed_from": "call-000",
    "model": "gpt-6.1-sol",
    "server": "codex-app-server 0.160.0",
    "tokens": {"input_tokens": 2500},
    "ended": "complete",
    "seconds": 91.25,
}


def goal_events(*, finished=True, last=(2500, 2000, 300, 180)):
    """The stream of a goal session in the dialect of `codex exec --json` (see goal.py): two
    turns, the second continued by Codex on its own, the goal's status, a compaction, the server's
    running token total (usage.updated) and the turn totals (turn.completed: what each turn
    added), then events of kinds the ledger does not know."""
    usage = {
        "input_tokens": last[0],
        "cached_input_tokens": last[1],
        "output_tokens": last[2],
        "reasoning_output_tokens": last[3],
    }
    rest = {key: usage[key] - GOAL_USAGE[key] for key in usage}
    message = {"id": "item_0", "type": "agent_message", "text": "turn one", "phase": "commentary"}
    final = {
        "id": "item_1",
        "type": "agent_message",
        "text": "the solution",
        "phase": "final_answer",
    }
    events = [
        {"type": "thread.started", "thread_id": "thr-1", "model": "gpt-6.1-sol"},
        {"type": "turn.started", "turn_id": "turn-a", "trigger": "explicit"},
        {"type": "turn.input", "turn_id": "turn-a", "text": "Solve the following problem"},
        {"type": "goal.updated", "status": "active", "tokens_used": 0},
        {"type": "usage.updated", "thread_id": "thr-1", "usage": GOAL_USAGE},
        {"type": "item.completed", "item": message},
        {"type": "turn.completed", "turn_id": "turn-a", "usage": GOAL_USAGE},
        {"type": "turn.started", "turn_id": "turn-b", "trigger": "auto"},
        {"type": "goal.updated", "status": "active", "tokens_used": 1},
        {"type": "context.compacted", "turn_id": "turn-b", "count": 1},
        {"type": "usage.updated", "thread_id": "thr-1", "usage": usage},
    ]
    if finished:
        events += [
            {"type": "goal.updated", "status": "complete", "tokens_used": 2},
            {"type": "item.completed", "item": final},
            {"type": "turn.completed", "turn_id": "turn-b", "usage": rest},
        ]
    return events + [
        {"type": "rate_limits", "rate_limits": {"primary": {"usedPercent": 12.0}}},
        {"type": "warning", "message": "something to know"},
        {"type": "server.request", "method": "item/tool/requestUserInput", "answered": "error"},
        {"type": "something.new", "detail": "an event kind this version does not know"},
    ]


class GoalTests(Folders):
    """A goal session (llm(goal=True)): its record is the one of any call, plus goal.json and the
    events only a goal session has. Offline: the files are written here in the shape goal.py
    leaves."""

    def goal_call(self, events=None, *, request=None, goal=None, **options):
        call = codex_call(self.solver / "call-001", events or goal_events(), **options)
        written = json.loads((call / "request.json").read_text(encoding="utf-8"))
        written.update(
            request or {"transport": "app-server", "goal": {"objective": "Solve it", "mode": True}}
        )
        write_json(call / "request.json", written)
        write_json(call / "goal.json", goal or GOAL_JSON)
        return call

    def test_a_goal_session_is_marked_and_names_its_thread(self):
        self.goal_call()
        row = self.row("base_model")
        self.assertEqual(
            (row["goal"], row["thread_id"], row["resumed_from"]), (True, "thr-1", "call-000")
        )
        self.assertEqual((row["status"], row["turns"]), ("ok", 2))
        self.assertEqual(self.tokens(row), (2500, 300))
        # A plain call has none of it.
        plain = codex_call(self.solver / "call-002", codex_events())
        self.assertTrue(plain.is_dir())
        other = [r for r in self.rows("base_model") if r["sub"].endswith("call-002")][0]
        self.assertEqual(
            (other["goal"], other["thread_id"], other["resumed_from"]), (False, None, None)
        )
        # A goal.json of any shape is not trusted.
        write_json(self.solver / "call-002" / "goal.json", ["not", "an", "object"])
        for odd in ({}, {"thread_id": 7, "resumed_from": ["x"]}):
            write_json(self.solver / "call-002" / "goal.json", odd)
            row2 = [r for r in self.rows("base_model") if r["sub"].endswith("call-002")][0]
            self.assertEqual((row2["thread_id"], row2["resumed_from"]), (None, None))

    def test_the_timeline_lists_turns_goal_status_changes_and_compactions_and_notes_the_rest(self):
        self.goal_call()
        row = self.row("base_model")
        entries = ledger.call_timeline(row)["entries"]
        titles = [entry["title"] for entry in entries]
        self.assertIn("Turn 1 started (started by the meta-harness)", titles)
        self.assertIn("Turn 2 started (Codex continued the goal on its own)", titles)
        self.assertEqual(titles.count("Goal status: active"), 1, "only the changes are entries")
        self.assertIn("Goal status: complete", titles)
        self.assertEqual(titles.count("Context compacted"), 1)
        # A usage.updated is one per request: the summary has the last, the timeline none.
        self.assertFalse(
            [title for title in titles if "usage" in title.lower() and "Weekly" not in title]
        )
        # Unknown kinds, and a reading of the weekly limit, are plain notes.
        self.assertIn("Event: something.new", titles)
        kinds = {entry["title"]: entry["kind"] for entry in entries}
        self.assertEqual(
            (
                kinds["Event: something.new"],
                kinds["Weekly limit reading"],
                kinds["Context compacted"],
            ),
            ("note", "note", "compaction"),
        )
        self.assertEqual(kinds["Input of the turn"], "turn_input")
        self.assertEqual(
            (kinds["Turn 1 started (started by the meta-harness)"], kinds["Goal status: complete"]),
            ("turn", "goal"),
        )
        detail = ledger.call_detail(row)
        goal = detail["goal"]
        self.assertEqual(goal["thread_id"], "thr-1")
        self.assertEqual(
            [(t["number"], t["id"], t["trigger"]) for t in goal["turns"]],
            [(1, "turn-a", "explicit"), (2, "turn-b", "auto")],
        )
        self.assertEqual([s["status"] for s in goal["statuses"]], ["active", "complete"])
        self.assertEqual(
            (goal["status"], goal["compactions"], goal["usage_updates"]), ("complete", 1, 2)
        )
        self.assertEqual(
            (goal["usage"]["input"], goal["usage"]["cached"], goal["usage"]["output"]),
            (2500, 2000, 300),
        )
        self.assertEqual((goal["objective"], goal["resumed_from"]), ("Solve it", "call-000"))
        self.assertEqual(goal["recorded"]["thread_id"], "thr-1")
        # What goal.json adds: the times and the end of each turn, the time of each status, the
        # rollout.
        self.assertEqual(
            [(t["status"], t["at"], t["ended"]) for t in goal["turns"]],
            [("completed", 1791000001.0, 1791000050.0), ("completed", 1791000052.0, 1791000090.0)],
        )
        self.assertEqual(
            [(s["status"], s["at"]) for s in goal["statuses"]],
            [("active", 1791000001.5), ("complete", 1791000090.0)],
        )
        self.assertEqual(
            (goal["rollout"], goal["seconds"]), ("/c/sessions/rollout-thr-1.jsonl", 91.25)
        )
        self.assertIn("Input of the turn", titles)
        self.assertIn("Warning", titles)
        self.assertIn("The server asked for something (refused)", titles)
        self.assertEqual(detail["stream"]["entries"], len(entries))
        json.dumps(detail, ensure_ascii=False).encode("utf-8")  # What the server does with it.

    def test_a_call_that_is_no_goal_has_no_goal_detail(self):
        codex_call(self.solver / "call-001", codex_events())
        row = self.row("base_model")
        self.assertIsNone(ledger.call_detail(row)["goal"])
        # Its turn.started carries nothing, and is no entry.
        titles = [entry["title"] for entry in ledger.call_timeline(row)["entries"]]
        self.assertEqual([t for t in titles if t.startswith("Turn") and t != "Turn completed"], [])

    def test_a_running_goal_session_shows_the_servers_running_total_not_an_estimate(self):
        call = self.goal_call(goal_events(finished=False), ended=False, stored=False, response=None)
        row = self.row("base_model")
        self.assertEqual(row["status"], "running")
        live = ledger.live_estimate(call / "stdout.jsonl", "codex")
        self.assertTrue(live["exact"])
        # The estimate never goes below what is reported.
        self.assertEqual(live["tokens"]["input"], 2500)
        self.assertGreaterEqual(live["tokens"]["total"], 2800)
        self.assertEqual(live["reported"]["input"], 2500)
        # A call without usage.updated is an estimate.
        quiet = codex_call(
            self.solver / "call-002",
            codex_events(completed=False),
            ended=False,
            stored=False,
            response=None,
        )
        self.assertFalse(ledger.live_estimate(quiet / "stdout.jsonl", "codex")["exact"])

    def test_a_goal_session_that_was_paused_keeps_the_tokens_of_its_unfinished_turn(self):
        call = self.goal_call(
            goal_events(finished=False),
            stored=False,
            response=None,
            error={"type": "Interruption", "error": "usage_limit: You've hit your usage limit"},
        )
        row = self.row("base_model")
        self.assertEqual(row["status"], "interrupted")
        # The first turn completed (1000 in); the second never did, but the server's total says
        # 2500 in all.
        self.assertEqual(self.tokens(row), (2500, 300))
        self.assertEqual((row["usage_partial"], row["usage_lower_bound"]), (True, False))
        found = ledger.stream_usage(call / "stdout.jsonl", "codex")
        self.assertEqual((found["final"], found["found"], len(found["records"])), (True, True, 2))
        self.assertEqual(sum(r["input_tokens"] for r in found["records"]), 2500)
        notes = " ".join(ledger.call_detail(row)["notes"])
        paused = "The run was paused while this call was in flight"
        self.assertIn(f"{paused} (usage_limit: You've hit your usage limit)", notes)
        self.assertIn("Its thread was kept: Continue resumes it in a new call.", notes)
        self.assertNotIn("starts again", notes)
        # Both shapes of a usage record are read: the exec dialect, and the app-server's own names.
        camel = {
            "inputTokens": 40,
            "cachedInputTokens": 30,
            "outputTokens": 9,
            "reasoningOutputTokens": 4,
            "cacheWriteInputTokens": 2,
            "totalTokens": 49,
        }
        self.assertEqual(
            ledger.exec_usage(camel),
            {
                "input_tokens": 40,
                "cached_input_tokens": 30,
                "cache_write_input_tokens": 2,
                "output_tokens": 9,
                "reasoning_output_tokens": 4,
            },
        )
        self.assertEqual(ledger.exec_usage({"total": camel}), ledger.exec_usage(camel))
        self.assertEqual(ledger.exec_usage({"input_tokens": "many"}), {})
        for odd in (None, [], "x", {"inputTokens": -1}):
            self.assertEqual(ledger.exec_usage(odd), {})

    def test_a_paused_goal_session_that_wrote_its_usage_is_not_called_partial(self):
        # goal.py writes usage.json when it is interrupted: the turn totals plus the rest.
        rest = {"input_tokens": 1500, "cached_input_tokens": 1200, "output_tokens": 200}
        call = self.goal_call(
            goal_events(finished=False),
            stored=False,
            response=None,
            error={"type": "Interruption", "error": "usage_limit: You've hit your usage limit"},
        )
        write_json(call / "usage.json", [GOAL_USAGE, rest])
        row = self.row("base_model")
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(self.tokens(row), (2500, 300))
        self.assertEqual((row["usage_partial"], row["usage_lower_bound"]), (False, False))
        notes = " ".join(ledger.call_detail(row)["notes"])
        self.assertIn("The run was paused while this call was in flight", notes)
        self.assertIn("The tokens it used until then are counted.", notes)
        self.assertNotIn("usage.json was never written", notes)

    def test_the_explanations_are_kept_apart_from_the_notes_about_how_a_call_went(self):
        self.goal_call()
        row = self.row("base_model")
        detail = ledger.call_detail(row)
        self.assertEqual(detail["notes"], [])  # It went well: nothing to say about it.
        about = " ".join(detail["about"])
        self.assertIn("The prompt below is the exact text piped to the CLI", about)
        self.assertIn("This call had tools", about)
        self.assertIn("Hosted web search was enabled", about)
        self.assertIn("ran as a Codex goal", about)
        # A call that failed has its note, and the same explanations.
        failed = codex_call(
            self.solver / "call-002",
            codex_events(completed=False),
            stored=False,
            response=None,
            error={"type": "RuntimeError", "error": "boom"},
        )
        other = [r for r in self.rows("base_model") if r["sub"].endswith("call-002")][0]
        found = ledger.call_detail(other)
        self.assertTrue(failed.is_dir())
        self.assertIn(
            "This call failed before runtime recorded its usage", " ".join(found["notes"])
        )
        self.assertNotIn("ran as a Codex goal", " ".join(found["about"]))
        self.assertIn("This call had tools", " ".join(found["about"]))

    def test_a_stand_in_call_says_it_is_one_and_explains_nothing_it_did_not_do(self):
        call = codex_call(self.solver / "call-001", codex_events())
        launch = json.loads((call / "launch.json").read_text(encoding="utf-8"))
        launch["command"] = ["python", "-B", "/repo/ui/demo/fake_codex.py", "exec"]
        write_json(call / "launch.json", launch)
        detail = ledger.call_detail(self.row("base_model"))
        self.assertEqual(len(detail["notes"]), 1)
        self.assertIn("Offline demo call", detail["notes"][0])
        # What a base model call is, and nothing of what the CLI sends to a provider.
        self.assertEqual(len(detail["about"]), 1)
        self.assertIn("base model call", detail["about"][0])

    def test_what_is_stopped_is_a_pause_or_a_stop_and_nothing_else(self):
        for error, expected in (
            ({"type": "KeyboardInterrupt"}, True),
            ({"type": "Interruption", "error": "outage: down"}, True),
            ({"type": "RunInterrupted"}, True),
            ({"error": "Evaluation cancelled"}, True),
            ({"type": "RuntimeError", "error": "Interruption"}, False),
            ({"type": "InfrastructureError"}, False),
            (None, False),
            ("Interruption", False),
        ):
            with self.subTest(error=error):
                self.assertEqual(ledger.stopped(error), expected)

    def test_every_turn_input_is_listed_whole_in_order(self):
        """turns.jsonl: one line per turn input, whole (the event stream keeps 600 characters)."""
        call = self.goal_call()
        first = "Solve the following problem. " + "x" * 5000
        inputs = [
            {"at": 1791000001.0, "turn_id": "turn-a", "trigger": "explicit", "source": "prompt", "text": first},
            {"at": 1791000052.0, "turn_id": "turn-b", "trigger": "auto", "source": "codex", "text": "Continue working toward the goal."},
            {"at": 1791000099.0, "turn_id": "turn-unknown", "trigger": "explicit", "source": "continue", "text": "Go on."},
        ]  # fmt: skip
        write(call / "turns.jsonl", lines(inputs) + "not json\n" + json.dumps([1]) + "\n")
        goal = ledger.call_detail(self.row("base_model"))["goal"]
        self.assertEqual(
            [(item["turn"], item["at"], item["trigger"], item["source"], len(item["text"])) for item in goal["turn_inputs"]],
            [(1, 1791000001.0, "explicit", "prompt", len(first)),
             (2, 1791000052.0, "auto", "codex", 33),
             (3, 1791000099.0, "explicit", "continue", 6)],
        )  # fmt: skip
        self.assertEqual(goal["turn_inputs"][0]["text"], first)  # Whole, not cut.
        # No turns.jsonl (an older session): no inputs, and the rest of the record is as before.
        (call / "turns.jsonl").unlink()
        goal = ledger.call_detail(self.row("base_model"))["goal"]
        self.assertEqual(goal["turn_inputs"], [])
        self.assertEqual(goal["thread_id"], "thr-1")

    def test_a_goal_session_that_continues_another_names_it(self):
        self.goal_call()
        codex_call(self.solver / "call-000", codex_events())
        found = {row["sub"]: row for row in self.rows("base_model")}
        row = found["solver-001/call-001"]
        # goal.json says call-000: the folder next to this one.
        self.assertEqual(
            row["resumed_from"], "run:rounds/01/evaluation/problem_p1/solver-001/call-000"
        )
        self.assertEqual(ledger.call_detail(row)["goal"]["resumed_from"], row["resumed_from"])


class StandInTests(unittest.TestCase):
    def test_only_the_program_that_runs_decides(self):
        stand_ins = [
            ["/usr/bin/python3.11", "-B", "/repo/ui/demo/fake_codex.py", "exec", "--json"],
            ["python", "tests/fake_claude.py", "--print"],
            ["python", "-B", "/repo/tests/fake_codex_judge.py", "--fake-judge=pass"],
            ["C:\\Python\\python.exe", "-B", "C:\\repo\\ui\\demo\\fake_claude.py"],
            ["/runs/ui-demo/x/fake-codex"],
            ["fake-codex.cmd", "exec"],
        ]
        for command in stand_ins:
            self.assertTrue(ledger.is_fake(command), command)
        real = [
            ["codex", "--profile", "not-fake"],
            ["codex", "exec", "--cd", "/work/fake-run", "--model", "fake"],
            ["claude", "--print", "--model", "fake-looking-model"],
            ["python", "-B", "/repo/real_cli.py", "--config", "fake.toml"],
            ["python", "-c", "import fake_codex"],
            ["python", "-m", "fake_codex"],
            ["python", "-X", "fake_option", "cli.py"],
            ["/opt/fake/bin/codex"],
            ["faketime", "2026-01-01", "claude"],
            ["fakeroot", "codex", "exec"],
            [],
            None,
            "fake-codex",
        ]
        for command in real:
            self.assertFalse(ledger.is_fake(command), command)
        self.assertEqual(ledger.provider_of("claude", True)[0], "offline demo")
        self.assertEqual(ledger.provider_of("codex", False), ("OpenAI", "Codex CLI"))


class RobustnessTests(Folders):
    def build(self):
        claude_call(self.solver / "call-001", claude_events())
        codex_call(self.proposals / "call-001", codex_events(), role="proposer", model=PROPOSER)
        self.judge()
        return {row["sub"]: row for row in self.rows()}

    def test_unexpected_shapes_do_not_blank_the_ledger(self):
        clean = self.build()
        self.assertEqual({sub: row["status"] for sub, row in clean.items()},
                         {"call-001": "ok", "solver-001/call-001": "ok", "judge-001/call-001": "ok"})  # fmt: skip
        call = self.solver / "call-001"
        attempt = self.judges / "judge-001" / "call-001"
        write_json(call / "request.json", [1])
        write_json(call / "launch.json", "x")
        write_json(call / "process.json", {"elapsed_seconds": "12", "exit_code": [0]})
        write_json(call / "usage.json", {"usage": 1})
        write_json(self.records / "run.json", ["r1"])
        write_json(self.solver / "launch.json", {"students": "two"})
        write_json(self.solver / "result.json", {"warnings": 5, "usage": [1], "calls": "x"})
        write_json(self.proposals / "call-001" / "request.json", {"model": ["m"], "access": 3})
        write_json(self.proposals / "call-001" / "usage.json", [3, {"input_tokens": "9"}, None])
        write_json(
            attempt / "request.json",
            {"model": {"model": 5, "price_input": "x"}, "backend": "codex"},
        )
        write_json(attempt / "usage.json", [1])
        write_json(attempt / "warnings.json", {"errors": 3})
        write_json(
            self.judges / "judge-001" / "result.json",
            {"failed_attempts": {"a": 1}, "attempts": "1"},
        )
        write_json(self.evaluation / "verdict.json", ["not", "an", "object"])
        shutil.copytree(attempt, self.judges / "judge-001" / "call-001 copy")
        shutil.copytree(self.solver, self.evaluation / "solver-001 copy")
        shutil.copytree(self.proposals / "call-001", self.proposals / "call-001.bak")
        write(self.judges / "judge-001" / "notes.txt", "stray")
        ledger.forget()
        found = {row["sub"]: row for row in self.rows()}
        self.assertEqual(len(found), 3)  # The copies are not calls.
        base, judge, proposer = (
            found[sub] for sub in ("solver-001/call-001", "judge-001/call-001", "call-001")
        )
        self.assertEqual(
            (base["unreadable"], base["seconds"], base["backend"]), (True, None, "codex")
        )
        self.assertIn("request.json", base["error"])
        self.assertEqual((base["round"], base["run_id"], base["problem"]), (1, None, "p1"))
        self.assertEqual((base["kind"], base["step"]), ("base_model", "evaluation.solver"))
        # usage.json holds a list, as runtime writes it, of something else: runtime counts nothing.
        self.assertEqual((judge["model"], self.tokens(judge), judge["warnings"]), ("", (0, 0), 1))
        # An input weight that is not a number: the fallback ratios apply.
        self.assertEqual(
            (judge["weights_source"], judge["weights"]),
            ("call", dict(zip(ledger.WEIGHT_NAMES, ledger.FALLBACK_WEIGHTS))),
        )
        self.assertEqual(
            (proposer["model"], self.tokens(proposer), proposer["sandbox"]), ("", (0, 0), "")
        )
        for row in found.values():
            detail = ledger.call_detail(row)
            json.dumps(
                [
                    detail,
                    ledger.call_timeline(row),
                    ledger.tool_results(row),
                    ledger.export_row(row),
                ]
            ).encode("utf-8")
        self.assertIn("do not have the shape", " ".join(ledger.call_detail(base)["notes"]))
        detail = ledger.call_detail(judge)["judge"]  # Without a usable verdict file or answer.
        self.assertEqual(
            (detail["category"], detail["attempts"], detail["failed_attempts"]), ("", None, [])
        )

    def test_numbers_that_are_not_numbers_count_as_nothing(self):
        totals = ledger.tally([{"input_tokens": float("inf"), "output_tokens": True,
                                "cached_input_tokens": float("nan"), "reasoning_output_tokens": 2.7}], "codex")  # fmt: skip
        self.assertEqual(
            (totals["input"], totals["output"], totals["cached"], totals["reasoning"]), (0, 0, 0, 2)
        )
        self.assertEqual([ledger.measure(v) for v in (1.5, True, "2", -1, float("inf"), None)],
                         [1.5, None, None, None, None, None])  # fmt: skip
        self.assertEqual([ledger.whole(v) for v in (3, 3.0, True, -1)], [3, None, None, None])
        self.assertEqual(
            (ledger.number(10**400), ledger.measure(10**400), ledger.count(10**400)),
            (0, None, 0),
        )
        self.assertEqual(
            [ledger.rate(v) for v in (2, "1", True, float("nan"), None)], [2.0, 0.0, 0.0, 0.0, 0.0]
        )
        claude = ledger.tally(
            [{"usage": {"input_tokens": 10**400}, "total_cost_usd": -1}, None, 5], "claude"
        )
        self.assertEqual((claude["input"], claude["reasoning"]), (0, 0))
        self.assertEqual(ledger.read_object(write(self.root / "list.json", "[1, 2]")), {})
        self.assertEqual(ledger.read_object(self.root / "missing.json"), {})
        deep = write(self.root / "deep.json", "[" * 100000 + "]" * 100000)
        self.assertEqual(ledger.read_json(deep, "default"), "default")
        # warnings.json: a number is a note, a list counts its items, the turns of each result none.
        self.assertEqual([ledger._warning_count(v) for v in (None, [1], {}, {"errors": 3}, {"killed_tasks": [1, 2]},
                          {"result_events": [1, 2], "empty_final_response": True}, {"web_search_budget_hit": 0})],
                         [0, 0, 0, 1, 2, 1, 0])  # fmt: skip

    def test_a_folder_that_cannot_be_read_gives_one_row_that_says_so(self):
        self.build()
        ledger.forget()
        real = ledger._call_fields

        def broken(key, files, abandoned):
            if "solver-001" in key or "judge-001" in key:
                raise TypeError("unhashable type: 'list'")
            return real(key, files, abandoned)

        with mock.patch.object(ledger, "_call_fields", broken):
            found = {row["sub"]: row for row in self.rows()}
        self.assertEqual(found["call-001"]["status"], "ok")
        for sub in ("solver-001/call-001", "judge-001/call-001"):
            row = found[sub]
            self.assertEqual((row["unreadable"], row["status"], row["sub"]), (True, "error", sub))
            self.assertIn("could not be read", row["error"])
            self.assertEqual((row["problem"], row["run_id"], row["usage"]), ("p1", "r1", None))
            self.assertEqual(set(row), set(ledger._fields()))
            self.assertIn(row["kind"], ("base_model", "ask"))  # The folders say that much.
            detail = ledger.call_detail(row)
            self.assertTrue(detail["files"])

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "needs file permissions that bind")
    def test_a_folder_that_may_not_be_opened_is_not_shown_as_a_call_in_flight(self):
        self.build()
        closed = [self.solver / "call-001", self.judges / "judge-001" / "call-001"]
        for folder in closed:
            os.chmod(folder, 0)
            self.addCleanup(os.chmod, folder, 0o755)
        found = {row["sub"]: row for row in self.rows()}
        self.assertEqual(found["call-001"]["status"], "ok")
        for sub in ("solver-001/call-001", "judge-001/call-001"):
            row = found[sub]
            self.assertEqual(
                (row["unreadable"], row["status"], row["usage"]), (True, "error", None)
            )
            self.assertIn("no permission to open it", row["error"])
            detail = ledger.call_detail(row)
            self.assertEqual((detail["files"], len(detail["notes"])), ([], 1))
            self.assertIn("could not be read", detail["notes"][0])
        for folder in closed:
            os.chmod(folder, 0o755)
        self.assertEqual({row["status"] for row in self.rows()}, {"ok"})

    def test_events_with_unexpected_shapes_are_noted_and_skipped(self):
        events = [
            {"type": "stream_event", "event": {"type": "message_start", "message": {"id": ["x"], "usage": [1]}}},
            {"type": "stream_event", "event": {"type": "message_delta", "usage": "many"}},
            {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": {}, "name": 5, "input": [1]}]}},
            {"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": [], "content": 7}]}},
            {"type": "result", "subtype": "success", "usage": None, "total_cost_usd": "1", "num_turns": 2.5,
             "permission_denials": {"a": 1}},
            {"type": "assistant", "message": "nothing"},
            {"type": "assistant", "message": {"id": ["y"], "usage": {"input_tokens": 3},
                                              "content": [{"type": "text", "text": "still shown"}]}},
        ]  # fmt: skip
        parsed = ledger.parse_claude([json.dumps(event) for event in events])
        self.assertEqual(parsed["timeline"].entries[-1]["text"], "still shown")
        found = ledger.StreamUsage("claude")
        for event in events[:4] + events[5:]:
            found.feed(event)
        self.assertEqual(ledger.tally(found.records(), "claude")["input"], 3)
        found.feed(events[4])
        self.assertEqual(
            (ledger.tally(found.records(), "claude")["input"], found.final()), (0, True)
        )
        odd = [
            {"type": "item.completed", "item": {"id": ["x"], "type": "command_execution", "command": 5,
                                                "aggregated_output": 7, "exit_code": "x"}},
            {"type": "item.completed", "item": {"id": "a", "type": "file_change", "changes": {"a": 1}}},
            {"type": "item.completed", "item": {"id": "b", "type": "todo_list", "items": "x", "text": 3}},
            {"type": "item.completed", "item": "nothing"},
            {"type": "turn.completed", "usage": [1]},
            {"type": "turn.failed", "error": {"message": "x"}},
        ]  # fmt: skip
        parsed = ledger.parse_codex([json.dumps(event) for event in odd])
        self.assertTrue(parsed["timeline"].entries)
        found = ledger.StreamUsage("codex")
        for event in odd:
            found.feed(event)
        self.assertEqual(
            (ledger.tally(found.records(), "codex")["input"], found.final()), (0, True)
        )
        for depth in (600, 900, 3000):  # Nested too deeply to print, or even to read.
            block = '{"type": "x", "v": ' + "[" * depth + "]" * depth + "}"
            line = '{"type": "assistant", "message": {"content": [' + block + "]}}"
            parsed = ledger.parse_claude([line, json.dumps(events[-1])])
            titles = [entry["title"] for entry in parsed["timeline"].entries]
            self.assertEqual((len(titles), titles[-1]), (2, "Assistant text"))
        for backend in ("claude", "codex"):
            stream = write(self.root / f"{backend}.jsonl", lines(events + odd))
            self.assertIsInstance(ledger.last_activity(stream, backend), str)
            self.assertEqual(
                set(ledger.stream_usage(stream, backend)), {"records", "final", "found"}
            )


class ClaudeAskTests(Folders):
    """An ask step's session on Claude Code (the proposer, the researcher ...) is a row like a Codex one."""

    def test_the_row_is_an_ask_call_counted_in_tokens(self):
        claude_proposal(self.proposals / "call-001", claude_events())
        row = self.row("proposer")
        self.assertEqual(
            (row["kind"], row["backend"], row["model"]), ("ask", "claude", "claude-opus-5-5")
        )
        self.assertEqual((row["provider"], row["via"]), ("Anthropic", "Claude Code CLI"))
        self.assertEqual((row["sandbox"], row["network"], row["tools"], row["web"]),
                         ("claude", True, True, "live"))  # fmt: skip
        # No base model on its model: weighted with the defaults for it; its reported cost is not used.
        self.assertEqual(row["weights_source"], "default")
        self.assertAlmostEqual(row["tokens"]["weighted"], CLAUDE_DEFAULT_WEIGHTED)
        self.assertEqual((row["turns"], row["web_searches"]), (2, 2))
        self.assertEqual(self.tokens(row), (31250, 5600))
        self.assertIsNone(row["student"])

    def test_the_network_is_the_asks_setting_and_a_base_model_never_has_it(self):
        claude_proposal(self.proposals / "call-001", claude_events(), network=False)
        self.assertIs(self.row("proposer")["network"], False)
        claude_call(self.solver / "call-001", claude_events())
        self.assertIs(self.row("base_model")["network"], False)

    @needs_yaml
    def test_its_weights_come_from_the_base_model_of_the_same_model_and_backend(self):
        claude_proposal(self.proposals / "call-001", claude_events(), stored=False, response=None)
        self.assertEqual(self.row("proposer")["weights_source"], "default")
        self.text = workflow_text(second=dict(CLAUDE, model="claude-opus-5-5", price_output=75.0))
        row = self.row("proposer")
        self.assertEqual((row["weights_source"], row["weights"]["output"]), ("workflow", 7.5))
        # The same name on another backend has other weights.
        self.text = workflow_text(base=dict(CODEX, model="claude-opus-5-5", price_output=99.0),
                                  second=dict(CODEX, model="x"))  # fmt: skip
        row = self.row("proposer")
        self.assertEqual((row["weights_source"], row["weights"]["output"]), ("default", 5.0))

    def test_the_call_says_where_it_could_read_write_and_what_is_hidden(self):
        call = claude_proposal(self.proposals / "call-001", claude_events())
        detail = ledger.call_detail(self.row("proposer"))
        access = detail["access"]
        self.assertEqual(
            (access["mode"], access["network"], access["workspace_access"]),
            ("claude", True, "write"),
        )
        self.assertEqual(access["read"], ["/papers"])  # The read-only ones are listed apart.
        self.assertEqual(access["read_only"], ["/mem", "/ans"])
        self.assertEqual(access["write"], ["/papers"])
        self.assertEqual(access["hidden"], ["/repo/prompts", "/runs/r1/private"])
        text = " ".join(access["summary"])
        self.assertIn("Network: on", text)
        self.assertIn("Ultracode", text)
        self.assertEqual(detail["settings"]["ultracode"], True)
        self.assertEqual(
            (detail["settings"]["kind"], detail["settings"]["model_name"]), ("ask", "proposer")
        )
        shutil.rmtree(call)
        claude_proposal(
            self.proposals / "call-001", claude_events(), ultracode=False, network=False
        )
        ledger.forget()
        quiet = ledger.call_detail(self.row("proposer"))
        self.assertNotIn("Ultracode", " ".join(quiet["access"]["summary"]))
        self.assertIn("off for the shell", " ".join(quiet["access"]["summary"]))
        self.assertEqual(quiet["settings"]["ultracode"], False)

    def test_the_hidden_folders_of_a_call_a_model_reads_come_from_its_private_copy(self):
        """runtime.write_request: a call folder in rounds/ (the next proposer reads it) keeps its
        hidden list out of request.json, whose whole copy is under the run's private/."""
        call = claude_proposal(self.proposals / "call-001", claude_events())
        whole = json.loads((call / "request.json").read_text())
        private = self.records / "private" / "rounds" / "02" / "proposal" / "call-001" / "request.json"
        write_json(private, whole)
        public = {key: value for key, value in whole.items() if key not in ("hidden", "deny_read")}
        public["access"] = {key: value for key, value in whole["access"].items() if key != "hidden"}
        public["hidden_record"] = "private/rounds/02/proposal/call-001/request.json"
        write_json(call / "request.json", public)
        ledger.forget()
        access = ledger.call_detail(self.row("proposer"))["access"]
        self.assertEqual(access["hidden"], ["/repo/prompts", "/runs/r1/private"])
        self.assertEqual(access["read_only"], ["/mem", "/ans"])
        self.assertEqual(ledger.private_request(call, public), whole)
        self.assertEqual(ledger.private_request(call / "failed-01", public), whole)
        self.assertIsNone(ledger.private_request(call, dict(public, hidden_record="private/../x/request.json")))
        private.unlink()
        ledger.forget()
        self.assertEqual(ledger.call_detail(self.row("proposer"))["access"]["hidden"], [])

    def test_a_base_model_call_has_the_ultracode_setting_only_when_its_record_says_so(self):
        claude_call(self.solver / "call-001", claude_events())
        detail = ledger.call_detail(self.row("base_model"))
        self.assertEqual(detail["settings"]["ultracode"], False)
        self.assertEqual(detail["access"]["read_only"], [])
        claude_call(self.solver / "call-001", claude_events(), old=True)  # The first version's.
        ledger.forget()
        self.assertIsNone(ledger.call_detail(self.row("base_model"))["settings"]["ultracode"])

    def test_sub_agent_events_are_marked_in_the_timeline_and_the_activity(self):
        events = claude_events()[:-1]
        nested = {"type": "assistant", "parent_tool_use_id": "toolu_1", "message": {"id": "msg_s", "content": [
            {"type": "tool_use", "id": "toolu_2", "name": "Read", "input": {"file_path": "/mem/x.json"}}]}}  # fmt: skip
        answer = {"type": "user", "parent_tool_use_id": "toolu_1", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "toolu_2", "content": "contents"}]}}  # fmt: skip
        top = {"type": "assistant", "parent_tool_use_id": None, "message": {"id": "msg_t", "content": [
            {"type": "tool_use", "id": "toolu_3", "name": "Bash", "input": {"command": "ls memory"}}]}}  # fmt: skip
        call = claude_proposal(self.proposals / "call-001", [*events, nested, answer])
        parsed = ledger.parse_stream(call / "stdout.jsonl", "claude")
        marked = [(e["title"], e.get("sub_agent")) for e in parsed["entries"] if e.get("sub_agent")]
        self.assertEqual(marked, [("Tool call: Read (sub-agent)", True),
                                  ("Result of Read (returned to the model) (sub-agent)", True)])  # fmt: skip
        self.assertEqual(
            ledger.last_activity(call / "stdout.jsonl", "claude"),
            "sub-agent: received a tool result",
        )
        write(call / "stdout.jsonl", lines([*events, nested]))
        self.assertEqual(
            ledger.last_activity(call / "stdout.jsonl", "claude"),
            "sub-agent: tool Read: /mem/x.json",
        )
        write(call / "stdout.jsonl", lines([*events, nested, top]))
        self.assertEqual(
            ledger.last_activity(call / "stdout.jsonl", "claude"), "tool Bash: ls memory"
        )

    def test_the_last_result_of_several_carries_the_totals(self):
        events = claude_events()
        first = dict(events[-1], total_cost_usd=0.1, num_turns=1)
        call = claude_proposal(self.proposals / "call-001", [*events[:-1], first, events[-1]])
        # runtime keeps only the last result of a session in usage.json.
        keys = ("usage", "modelUsage", "total_cost_usd", "num_turns")
        write_json(call / "usage.json", [{key: events[-1].get(key) for key in keys}])
        row = self.row("proposer")
        self.assertEqual((row["tokens"]["weighted"], row["turns"]), (CLAUDE_DEFAULT_WEIGHTED, 2))
        # Cut short after the first turn: the stream's last result still decides.
        write(call / "stdout.jsonl", lines([*events[:-1], first]))
        (call / "usage.json").unlink()
        ledger.forget()
        self.assertEqual(self.row("proposer")["turns"], 1)

    def test_the_tokens_of_the_whole_process_are_counted_as_runtime_wrote_them(self):
        """usage.json holds usage raised to the sum of modelUsage (sub-agents, the web search model):
        the row counts that, and the thinking tokens come from where runtime finds them."""
        call = claude_proposal(self.proposals / "call-001", claude_events())
        usage = {"input_tokens": 100, "cache_read_input_tokens": 900, "cache_creation_input_tokens": 0,
                 "output_tokens": 2000, "output_tokens_details": {"thinking_tokens": 500}}  # fmt: skip
        flat = dict(usage, output_tokens_details=None, thinking_tokens=300)
        write_json(call / "usage.json", [{"usage": usage, "modelUsage": {"m": {"thinkingTokens": 9}}},
                                         {"usage": flat}])  # fmt: skip
        row = self.row("proposer")
        self.assertEqual(
            (row["usage"]["input"], row["usage"]["output"], row["usage"]["reasoning"]),
            (2000, 4000, 800),
        )
        write_json(
            call / "usage.json",
            [
                {
                    "usage": {"output_tokens": 50},
                    "modelUsage": {"a": {"thinkingTokens": 7}, "b": {"thinkingTokens": 8}},
                }
            ],
        )
        self.assertEqual(self.row("proposer")["usage"]["reasoning"], 15)

    @needs_runner
    def test_the_thinking_tokens_are_found_where_runtime_finds_them(self):
        cases = [
            ({"output_tokens_details": {"thinking_tokens": 5}}, None),
            ({"thinking_tokens": 7}, None),
            ({"output_tokens_details": {"thinking_tokens": 0}}, {"m": {"thinkingTokens": 40}}),
            ({}, {"a": {"thinkingTokens": 7}, "b": {"thinkingTokens": 8}, "c": 3}),
            ({"output_tokens_details": {"thinking_tokens": "x"}, "thinking_tokens": 2}, None),
            ({}, None),
        ]
        for usage, models in cases:
            with self.subTest(usage=usage, models=models):
                record = dict(
                    {"usage": usage}, **({} if models is None else {"modelUsage": models})
                )
                self.assertEqual(
                    ledger.thinking(record, usage), runtime.claude_thinking(usage, models)
                )

    def test_what_claude_code_refused_counts_as_warnings(self):
        call = claude_proposal(self.proposals / "call-001", claude_events())
        write_json(call / "warnings.json", {"permission_denials": [{"tool_name": "Read"}],
                                            "permission_events": [{"subtype": "permission_denied"}],
                                            "subagent_errors": ["rate_limit"]})  # fmt: skip
        self.assertEqual(self.row("proposer")["warnings"], 3)

    def test_background_tasks_killed_or_failed_count_as_warnings(self):
        call = claude_proposal(self.proposals / "call-001", claude_events())
        stalled = "Agent stalled: no progress for 600s (stream watchdog did not recover)"
        write_json(call / "warnings.json", {"killed_tasks": ["wf1 (Literature sweep)"],
                                            "failed_tasks": [f"a1 (Proof check): {stalled}",
                                                             "a2 (Counterexample search)"]})  # fmt: skip
        ledger.forget()
        self.assertEqual(self.row("proposer")["warnings"], 3)

    def test_web_searches_past_the_budget_count_as_one_warning(self):
        """web_search_budget_hit holds how many searches the CLI did not perform: one note."""
        call = claude_proposal(self.proposals / "call-001", claude_events())
        write_json(call / "warnings.json", {"web_search_budget_hit": 7,
                                            "failed_tasks": ["a1 (Proof check)"]})  # fmt: skip
        ledger.forget()
        self.assertEqual(self.row("proposer")["warnings"], 2)

    def test_ultracode_notes_count_as_warnings(self):
        call = claude_proposal(self.proposals / "call-001", claude_events())
        write_json(call / "warnings.json", {"ultracode_unused": "never started a sub-agent",
                                            "subagent_unexpected_tools": ["NotebookEdit"],
                                            "result_events": [{"total_cost_usd": 1}]})  # fmt: skip
        ledger.forget()
        # The result events are for comparison only; they are not a problem.
        self.assertEqual(self.row("proposer")["warnings"], 2)

    def test_a_refusal_counts_once_and_what_is_no_finding_counts_nothing(self):
        """tcs3's round-2 proposer: 4 refusals (2 of them also as permission events) and 1 tool the CLI refused, which
        counted 7. Each refusal counts once, by its tool_use_id; Codex reconnecting by itself, a tool the CLI refused,
        the turns of each result and an empty list count nothing."""
        call = claude_proposal(self.proposals / "call-001", claude_events())
        denials = [{"tool_name": "Read", "tool_use_id": f"toolu_{n}", "tool_input": {"file_path": f"/x/{n}"}} for n in range(4)]
        events = [{"type": "system", "subtype": "permission_denied", "tool_name": "Read", "tool_use_id": f"toolu_{n}",
                   "message": "--restricted: path outside the working directory"} for n in (1, 2)]  # fmt: skip
        write_json(call / "warnings.json", {"permission_denials": denials, "permission_events": events,
                                            "unexpected_tools": ["SendMessage"]})  # fmt: skip
        ledger.forget()
        self.assertEqual(self.row("proposer")["warnings"], 5)
        self.assertEqual(ledger._warning_count({"errors": ["Reconnecting... 2/5 (HTTP 503)"], "refused_requests": []}), 0)
        quiet = {"errors": [{"message": "Reconnecting... 1/5"}, "stream disconnected"], "retries": ["Reconnecting... 2/5"],
                 "refused_tools": ["SendMessage"], "result_events": [{}], "unexpected_tools": []}  # fmt: skip
        self.assertEqual(ledger._warning_count(quiet), 1)

    def test_a_session_the_weekly_limit_stopped_is_interrupted_not_failed(self):
        """tcs3's round-2 proposer call-001: the CLI exited 1 (InfrastructureError) after a rate_limit_event that
        rejected the request. The run paused: the call was stopped, not failed."""
        events = claude_events(result="error_during_execution")
        rejected = {"status": "rejected", "resetsAt": 1791907200, "rateLimitType": "seven_day", "overageStatus": "rejected"}
        events.insert(-1, {"type": "rate_limit_event", "rate_limit_info": rejected})
        error = {"type": "InfrastructureError", "error": "Process exited 1; see the call's folder"}
        claude_proposal(self.proposals / "call-001", events, stored=False, response=None, error=error)
        ledger.forget()
        row = self.row("proposer")
        self.assertEqual((row["status"], row["stopped_by"]), ("interrupted", "seven-day limit reached"))

    def test_the_leftovers_of_a_call_are_in_its_detail(self):
        """What the runner found still running when the call ended (leftovers.json), as the call page shows it."""
        call = claude_proposal(self.proposals / "call-001", claude_events())
        ledger.forget()
        self.assertIsNone(ledger.call_detail(self.row("proposer"))["leftovers"])
        stuck = {"pid": 2123, "command": "python3 y2_h_search.py 8", "cwd": "/w", "started": "2026-10-09T00:42:00+02:00",
                 "state": "UE", "tag": {"MH_CALL": "c1"}, "why": ["tag"]}  # fmt: skip
        write_json(call / "leftovers.json", {"found": [stuck], "killed": [], "stuck": [stuck], "gone": [], "errors": []})
        ledger.forget()
        shown = ledger.call_detail(self.row("proposer"))["leftovers"]
        self.assertEqual((shown["stuck"], shown["killed"], shown["running"]), ([stuck], [], []))
        self.assertIn("leftovers.json", [file["name"] for file in ledger.call_detail(self.row("proposer"))["files"]])

    def test_everything_runtime_finds_in_a_session_counts(self):
        call = claude_proposal(self.proposals / "call-001", claude_events())
        write_json(call / "warnings.json", {"model": ["a gpt- model"], "error_events": [{}], "api_errors": ["x", "y"],
                                            "mcp_servers": [{"name": "m"}], "plugins": ["p"], "unexpected_tools": ["T"],
                                            "unexpected_subagents": ["toolu_1"], "background_tasks_ended": ["line"],
                                            "empty_final_response": True, "refused_requests": ["r"]})  # fmt: skip
        self.assertEqual(self.row("proposer")["warnings"], 11)


@needs_runner
class RuntimeTests(Folders):
    """The real runtime.py writes the records of one call (call_once), with the repository's
    stand-ins for the CLIs: the row's figures are runtime.usage_of's in every ending a call has."""

    def model(self, backend, *extra):
        fake = "fake_claude.py" if backend == "claude" else "fake_codex.py"
        command = [sys.executable, "-B", str(ROOT / "tests" / fake), *extra]
        prices = {key: CODEX[key] for key in ledger.PRICE_KEYS}
        return dict(prices, backend=backend, command=command, model="m-" + backend, effort="max",
                    timeout_seconds=30, web_search="live", reasoning_summary="auto")  # fmt: skip

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(runtime, "WARN", lambda text, where: None)  # No console noise.
        patch.start()
        self.addCleanup(patch.stop)

    def call(self, backend, name, *extra):
        """A call folder runtime leaves; the call may fail, as the stand-in says."""
        folder = self.root / "calls" / f"{backend}-{name}"
        (self.root / "work").mkdir(exist_ok=True)
        session = runtime.Session(kind="ask", step="x", model_name="proposer")
        try:
            runtime.call_once(
                self.model(backend, *extra), "prove it", folder, self.root / "work", session
            )
        except runtime.InfrastructureError:
            pass
        return folder

    def same_as_runtime(self, folder):
        expected = runtime.usage_of(folder)
        row = ledger.call_row(folder, "x", {}, True, {})
        if row["usage"] is None:
            # Nothing on record anywhere: runtime counts zeros and partial; the ledger says unknown.
            self.assertEqual(
                [expected[k] for k in ("input", "cached", "cache_write", "output", "reasoning")],
                [0] * 5,
            )
            self.assertTrue(expected.get("partial"))
            return row
        for key in ("input", "cached", "cache_write", "output", "reasoning"):
            self.assertEqual(row["usage"][key], expected[key], (folder, key))
        self.assertEqual(row["usage_partial"], bool(expected.get("partial")), folder)
        self.assertEqual(row["backend"], expected["backend"])
        return row

    def test_the_figures_are_runtimes_in_every_ending(self):
        usage = json.dumps(dict(CODEX_USAGE, cache_write_input_tokens=900))
        cases = [
            ("codex", "ok", (f"--fake-usage={usage}",)),
            ("codex", "no-completion", ("--fake-mode=no_completion",)),
            ("codex", "exit", ("--fake-mode=exit",)),
            ("claude", "ok", ()),
            ("claude", "no-cost", ("--fake-no-cost",)),
            ("claude", "missing-result", ("--fake-mode=missing_result",)),
            ("claude", "exit", ("--fake-mode=exit",)),
        ]
        rows = {
            (backend, name): self.same_as_runtime(self.call(backend, name, *extra))
            for backend, name, extra in cases
        }
        self.assertEqual(rows[("codex", "ok")]["usage"]["cache_write"], 900)
        self.assertEqual(
            (rows[("codex", "no-completion")]["usage"], rows[("codex", "exit")]["status"]),
            (None, "error"),
        )
        # Whether Claude Code reports a cost makes no difference: calls are compared in tokens.
        self.assertEqual(rows[("claude", "ok")]["tokens"], rows[("claude", "no-cost")]["tokens"])
        self.assertTrue(rows[("claude", "missing-result")]["usage_lower_bound"])
        self.assertEqual(rows[("claude", "exit")]["usage"]["output"], 1)
        # What runtime itself writes reads back as it was recorded.
        ask = rows[("claude", "ok")]
        self.assertEqual(
            (ask["backend"], ask["provider"], ask["sandbox"], ask["fake"]),
            ("claude", "offline demo", "claude", True),
        )
        request = json.loads(
            (self.root / "calls" / "claude-ok" / "request.json").read_text(encoding="utf-8")
        )
        self.assertEqual(
            (request["kind"], request["model_name"], request["step"]), ("ask", "proposer", "x")
        )

    def test_the_stream_of_a_session_with_sub_agents_is_read_whole(self):
        folder = self.call("claude", "sub-agents", "--fake-mode=subagent", "--fake-side-model")
        row = self.same_as_runtime(folder)
        parsed = ledger.parse_stream(folder / "stdout.jsonl", "claude")
        self.assertTrue(any(entry.get("sub_agent") for entry in parsed["entries"]))
        # The tokens of the whole process (the side model's too) are the call's, as runtime counts them.
        self.assertGreater(row["usage"]["output"], 0)


def build_real(folder):
    """A search of two rounds on two problems and a research session: what `run.py search` and
    `run.py research` write with the repository's stand-ins (fakerun.py), built once per process."""
    fakerun.run(fakerun.search(folder, rounds=2, problems=2), "research")


@needs_fakerun
class RealRecordsTests(unittest.TestCase):
    """The ledger on records a real run.py wrote, compared with the fixtures the page was written
    against (ui/tests/js/fixtures/ledger.json and calls.json, which ui/tests/record_fixtures.py records from
    another run of the same stand-ins)."""

    def setUp(self):
        self.copy = fakerun.copy_of(fakerun.shared("ledger-real", build_real))
        self.records = self.copy / "runs" / "search"
        self.research = self.copy / "runs" / "research"
        self.text = (self.copy / "workflows" / "workflow.yaml").read_text(encoding="utf-8")
        ledger.forget()
        self.addCleanup(ledger.forget)

    def scan(self):
        books = ledger.price_books({}, self.text)
        return ledger.scan_run(self.records, books=books) + ledger.scan_research(
            self.research, books=books
        )

    def row(self, **labels):
        found = [
            row for row in self.scan() if all(row[key] == value for key, value in labels.items())
        ]
        self.assertTrue(found, labels)
        return found[0]

    def test_every_call_of_a_real_search_and_research_is_a_row_with_its_labels(self):
        found = self.scan()
        evaluation = self.records / "rounds" / "01" / "evaluation"
        problems = sorted(path.name for path in evaluation.glob("problem_*") if path.is_dir())
        self.assertEqual(len(problems), 2)
        expected = {"run:rounds/02/proposal/call-001"}
        for number in ("01", "02"):
            for problem in problems:
                expected.add(f"run:rounds/{number}/evaluation/{problem}/solver-001/call-001")
                expected.add(f"run:private/rounds/{number}/evaluation/{problem}/judge-001/call-001")
        session = next(self.research.iterdir()).name
        expected.add(f"research:{session}/find_papers/call-001")
        self.assertEqual(sorted(row["id"] for row in found), sorted(expected))
        run_id = json.loads((self.records / "run.json").read_text(encoding="utf-8"))["id"]
        by_step = {}
        for row in found:
            by_step.setdefault((row["kind"], row["model_name"], row["step"]), []).append(row)
        self.assertEqual({key: len(rows) for key, rows in by_step.items()},
                         {("ask", "proposer", "proposal"): 1, ("ask", "judge", "evaluation.judge"): 4,
                          ("base_model", "base_model", "evaluation.solver"): 4,
                          ("ask", "researcher", "find_papers"): 1})  # fmt: skip
        for row in found:
            self.assertEqual(row["status"], "ok", row["id"])
            # A base model's prices are in the workflow file; the proposer, researcher and judge have
            # none since the one base model is a Codex model (2026-10-08), so they use the rate card.
            expected = "workflow" if row["kind"] == "base_model" else ("workflow", "default")
            self.assertIn(row["weights_source"], expected if isinstance(expected, tuple) else (expected,), row["id"])
            if row["records"] == "run":
                self.assertEqual((row["run_id"], row["iteration"]), (run_id, row["round"]))
        for row in by_step[("base_model", "base_model", "evaluation.solver")]:
            self.assertEqual(
                (row["student"], row["sub"], row["records"]), (1, "solver-001/call-001", "run")
            )
            self.assertIn(row["problem"], [name[len("problem_") :] for name in problems])
            self.assertEqual(
                row["goal"], row["round"] == 1
            )  # Round 1 runs the seed, which asks for goal sessions.
        for row in by_step[("ask", "judge", "evaluation.judge")]:
            self.assertEqual(row["verdict"], "PASS")
        research = by_step[("ask", "researcher", "find_papers")][0]
        self.assertEqual(
            (research["records"], research["run_id"], research["round"]), ("research", None, None)
        )

    def test_the_rows_and_details_hold_every_key_the_page_was_written_against(self):
        found = self.scan()
        rows = json.loads((FIXTURES / "ledger.json").read_text(encoding="utf-8"))
        wanted = set().union(*(set(call) for call in rows["calls"]))
        for row in found:
            self.assertEqual(wanted - set(row), set(), row["id"])
        # The page reads the base models' model and number; the ledger gives no prices.
        students = ledger.workflow_students(self.text)
        self.assertEqual(set().union(*(set(item) for item in rows["students"])) - set(students[0]), set())
        self.assertNotIn("prices", students[0])
        details = json.loads((FIXTURES / "calls.json").read_text(encoding="utf-8"))
        chosen = {
            "proposal": self.row(step="proposal"),
            "judge_v2": self.row(step="evaluation.judge", round=1),
            "goal": self.row(step="evaluation.solver", round=1),
            "research_resumed": self.row(step="find_papers"),
        }
        for name, row in chosen.items():
            detail = ledger.call_detail(row)
            fixture = details[name]
            self.assertEqual(set(fixture) - set(detail), set(), name)
            self.assertEqual(set(fixture["record"]) - set(detail["record"]), set(), name)
            self.assertEqual(set(fixture["request"]) - set(detail["request"]), set(), name)
            for key in ("judge", "goal"):
                if fixture[key]:
                    self.assertEqual(set(fixture[key]) - set(detail[key]), set(), (name, key))
            self.assertEqual(set(fixture["access"]) - set(detail["access"]), set(), name)
            self.assertEqual(set(fixture["settings"]) - set(detail["settings"]), set(), name)
        proposal = ledger.call_detail(chosen["proposal"])["request"]
        self.assertEqual(
            (proposal["template"], len(proposal["template_sha256"])), ("texts.proposer_prompt", 64)
        )
        self.assertIn("round", proposal["values"])

    @needs_runner
    def test_the_figures_are_runtimes_on_real_records(self):
        for row in self.scan():
            folder = Path(row["path"])
            expected = runtime.usage_of(folder)
            for key in ("input", "cached", "cache_write", "output", "reasoning"):
                self.assertEqual(row["usage"][key], expected[key], (row["id"], key))
            self.assertEqual(row["usage_partial"], bool(expected.get("partial")), row["id"])
            self.assertEqual(row["backend"], expected["backend"])
            if row["kind"] == "base_model":  # The workflow's prices are the ones the call recorded.
                request = json.loads((folder / "request.json").read_text(encoding="utf-8"))
                self.assertAlmostEqual(
                    row["tokens"]["weighted"],
                    runtime.weighted_tokens(expected, request["model"]),
                    places=3,
                )

    def test_a_judge_call_is_concluded_by_the_verdict_file_never_by_the_judges_raw_answer(self):
        row = self.row(step="evaluation.judge", round=1)
        item = self.records / "rounds" / "01" / "evaluation" / f"problem_{row['problem']}"
        review = (
            self.records
            / "private"
            / "rounds"
            / "01"
            / "evaluation"
            / f"problem_{row['problem']}"
            / "judge-001"
        )
        original = json.loads((item / "verdict.json").read_text(encoding="utf-8"))
        self.assertEqual((row["verdict"], original["category"]), ("PASS", "PASS"))
        asked = json.loads((review / "result.json").read_text(encoding="utf-8"))
        self.assertEqual(ledger.call_detail(row)["judge"]["answer"], asked)
        # The workflow's rules turn the judge's pass into a reject: that is the conclusion.
        write_json(
            item / "verdict.json",
            dict(original, category="REJECT", score=0, verdict="reject", bugs="the rules"),
        )
        row = self.row(step="evaluation.judge", round=1, problem=row["problem"])
        judge = ledger.call_detail(row)["judge"]
        self.assertEqual((row["verdict"], judge["category"], judge["score"], judge["verdict"], judge["bugs"]),
                         ("REJECT", "REJECT", 0, "reject", "the rules"))  # fmt: skip
        self.assertEqual((judge["answer"]["verdict"], judge["attempts"]), ("pass", 1))
        self.assertEqual(judge["verdict_file"], str(item / "verdict.json"))
        # The problem has no verdict yet: no conclusion, the answer is still shown.
        (item / "verdict.json").unlink()
        row = self.row(step="evaluation.judge", round=1, problem=row["problem"])
        judge = ledger.call_detail(row)["judge"]
        self.assertEqual((row["verdict"], judge["category"], judge["verdict_file"]), ("", "", None))
        self.assertEqual(judge["answer"]["verdict"], "pass")
        # A review whose result.json has a category (the first version, an imported round) is read as it is.
        write_json(review / "result.json", verdict("PASS_WITH_FIX"))
        row = self.row(step="evaluation.judge", round=1, problem=row["problem"])
        judge = ledger.call_detail(row)["judge"]
        self.assertEqual(
            (row["verdict"], judge["category"], judge["answer"]),
            ("PASS_WITH_FIX", "PASS_WITH_FIX", None),
        )

    def test_a_goal_call_lists_the_whole_input_of_every_turn(self):
        row = self.row(step="evaluation.solver", round=1)
        call = Path(row["path"])
        recorded = [
            json.loads(line)
            for line in (call / "turns.jsonl").read_text(encoding="utf-8").splitlines()
        ]
        goal = ledger.call_detail(row)["goal"]
        self.assertEqual(
            [item["text"] for item in goal["turn_inputs"]], [item["text"] for item in recorded]
        )
        self.assertEqual(
            [(item["turn"], item["trigger"]) for item in goal["turn_inputs"]],
            [(1, recorded[0]["trigger"])],
        )
        more = {
            "at": 1791403200.0,
            "turn_id": "turn-later",
            "trigger": "auto",
            "source": "codex",
            "text": "Continue working toward the goal.",
        }
        with open(call / "turns.jsonl", "a", encoding="utf-8") as stream:
            stream.write(json.dumps(more) + "\n")
        goal = ledger.call_detail(self.row(step="evaluation.solver", round=1))["goal"]
        self.assertEqual([(item["turn"], item["trigger"], item["text"]) for item in goal["turn_inputs"]][1:],
                         [(2, "auto", "Continue working toward the goal.")])  # fmt: skip

    def test_a_resumed_research_session_links_to_the_call_it_continues(self):
        session = next(self.research.iterdir())
        first = session / "find_papers" / "call-001"
        second = session / "find_papers" / "call-002"
        shutil.copytree(first, second)
        request = json.loads((second / "request.json").read_text(encoding="utf-8"))
        self.assertIsNone(request["resumed_from"])
        write_json(second / "request.json", dict(request, resumed_from="find_papers/call-001"))
        found = ledger.scan_research(self.research)
        self.assertEqual(
            [row["resumed_from"] for row in found],
            [None, f"research:{session.name}/find_papers/call-001"],
        )
        detail = ledger.call_detail(found[1])
        self.assertEqual(
            detail["request"]["resumed_from"], f"research:{session.name}/find_papers/call-001"
        )
        self.assertEqual(detail["record"]["resumed_from"], found[1]["resumed_from"])

    def test_a_call_with_no_end_is_running_until_what_made_it_has_ended(self):
        row = self.row(step="proposal")
        call = Path(row["path"])
        for name in ("process.json", "usage.json", "response.txt"):
            (call / name).unlink()
        marker = self.records / "rounds" / "02" / "proposal.json"
        saved = marker.read_text(encoding="utf-8")
        marker.unlink()
        row = self.row(step="proposal")
        self.assertEqual((row["status"], row["usage"]), ("running", None))
        fixed = ledger.interrupted(row)  # What the server does when no run.py works in the folder.
        self.assertEqual(fixed["status"], "interrupted")
        self.assertIsNotNone(fixed["usage"])  # Read from the stream.
        self.assertEqual(row["status"], "running")
        marker.write_text(saved, encoding="utf-8")  # The step is done: nothing is in flight.
        self.assertEqual(self.row(step="proposal")["status"], "interrupted")

    def test_an_unreadable_request_in_a_real_run_leaves_the_labels_the_folders_give(self):
        row = self.row(step="evaluation.solver", round=2)
        write(Path(row["path"]) / "request.json", "{broken")
        found = self.row(id=row["id"])
        self.assertEqual((found["unreadable"], found["kind"], found["model_name"], found["step"], found["round"]),
                         (True, "base_model", "", "evaluation.solver", 2))  # fmt: skip
        self.assertEqual((found["problem"], found["sub"]), (row["problem"], "solver-001/call-001"))
        json.dumps(ledger.call_detail(found))

    def test_the_base_models_of_the_run_are_those_the_workflow_file_lists(self):
        found = ledger.workflow_students(self.text)
        self.assertEqual([(s["student"], s["slot"], s["model"], s["backend"]) for s in found],
                         [(1, "base_model", "gpt-6.1-sol", "codex")])  # fmt: skip
        self.assertEqual(found[0]["weights"]["cached_input"], 0.05)
        row = self.row(step="evaluation.solver", round=1)
        self.assertEqual((row["weights"], row["weights_source"]), (found[0]["weights"], "workflow"))


def build_retried(folder):
    """A search whose proposer is unreachable at first (its stand-in exits with code 7, as a provider
    that is down does) and works once the first attempt has failed: runtime sets the failed attempt
    aside in call-001/failed-01/ and tries the same request again in call-001/."""
    switch = folder / "switch.json"
    write_json(switch, {"outage": [""]})
    fakes = ROOT / "tests"
    command = [
        fakerun.python(),
        "-B",
        str(fakes / "fake_switch.py"),
        str(switch),
        str(fakes / "fake_claude.py"),
    ]
    config = fakerun.write(folder, rounds=2, problems=1,
                           **{"models.proposer.command": command, "runner.retries.waits_seconds": [1]})  # fmt: skip
    runs = []
    thread = threading.Thread(target=lambda: runs.append(fakerun.run(config, "search")))
    thread.start()
    log = Path(str(switch) + ".log")
    deadline = time.time() + 60
    while time.time() < deadline and not (log.is_file() and '"code": 7' in log.read_text()):
        time.sleep(0.05)
    write(switch, "{}")
    thread.join(120)
    if not runs:
        raise RuntimeError("the search did not end")


@needs_fakerun
class RetriedSessionTests(unittest.TestCase):
    """The failed attempts of a session that runtime tried again, as the real runtime leaves them."""

    def setUp(self):
        self.copy = fakerun.copy_of(fakerun.shared("ledger-retried", build_retried))
        self.records = self.copy / "runs" / "search"
        self.text = (self.copy / "workflows" / "workflow.yaml").read_text(encoding="utf-8")
        ledger.forget()
        self.addCleanup(ledger.forget)

    def test_every_failed_attempt_is_a_row_described_by_the_call_that_holds_it(self):
        call = self.records / "rounds" / "02" / "proposal" / "call-001"
        failed = sorted(path.name for path in call.glob("failed-*"))
        self.assertTrue(failed)
        # What runtime.set_aside moves: the CLI's own files. The prompt and the request stay for the next
        # attempt; a runner that copies them keeps the attempt's own beside its records.
        own = (call / failed[0] / "request.json").exists()
        books = ledger.price_books({}, self.text)
        rows = [r for r in ledger.scan_run(self.records, books=books) if r["step"] == "proposal"]
        self.assertEqual(
            [row["sub"] for row in rows], ["call-001"] + [f"call-001/{name}" for name in failed]
        )
        retry, attempts = rows[0], rows[1:]
        self.assertEqual(retry["status"], "ok")
        for attempt in attempts:
            self.assertEqual((attempt["status"], attempt["kind"], attempt["model_name"], attempt["backend"]),
                             ("error", "ask", "proposer", "claude"))  # fmt: skip
            self.assertIn("Process exited 7", attempt["error"])
            self.assertEqual(attempt["round"], 2)
            detail = ledger.call_detail(attempt)
            described = Path(attempt["path"]) if own else call
            self.assertEqual(detail["prompt"], (described / "prompt.txt").read_text(encoding="utf-8"))
            self.assertEqual(detail["request"]["template"], "texts.proposer_prompt")
            self.assertEqual("that call's" in " ".join(detail["notes"]), not own)
        self.assertIsNone(attempts[0]["resumed_from"])  # The first attempt resumed nothing.
        self.assertEqual(ledger.usage_totals(rows)["total"]["calls"], len(rows))
        self.assertEqual(ledger.usage_totals(rows)["total"]["failed"], len(attempts))


if __name__ == "__main__":
    unittest.main()
