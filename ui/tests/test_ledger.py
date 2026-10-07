"""Offline tests for the model-call ledger (ui/ledger.py). No model, provider or network is involved.

    python -m unittest discover -s ui/tests -v

Every folder is built here in the shape runtime.py and run.py leave on disk, including the shapes
they leave when something was cut short: an episode that hit its time limit, a call cancelled
when another one failed, a CLI that exited with an error, run.py itself killed mid-call. The
runner-only tests let the real runtime.py write the records, with stand-in CLIs.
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

import ledger

try:
    import run
    import runtime
except Exception:  # noqa: BLE001 -- an interpreter older than run.py supports.
    run = runtime = None

needs_runner = unittest.skipUnless(runtime, "needs the Python that can import run.py (3.11+)")
try:
    import yaml
except ImportError:  # The UI server needs PyYAML; these tests only skip without it.
    yaml = None
needs_yaml = unittest.skipUnless(yaml, "needs PyYAML, which the UI server needs too")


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


def claude_call(
    folder, events, *, ended=True, stored=True, response="proof", error=None, model=CLAUDE
):
    """A call folder as runtime.claude_call leaves it. `ended` is process.json (the CLI exited),
    `stored` is usage.json (runtime read the stream), then response.txt or error.json."""
    write(folder / "prompt.txt", "prove it")
    tools = ["Read", "Write", "Edit", "Glob", "Grep", "WebSearch"]
    write_json(folder / "request.json", {"model": model, "role": "student", "proposer": False,
                                         "backend": "claude", "tools": tools, "deny_read": []})  # fmt: skip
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
# Weighted tokens at the target's weights (price ratios 10 / 1 / 12.5 / 50: 1, 0.1, 1.25 and 5):
# fresh input, cached input and the whole output (visible and reasoning).
CODEX_WEIGHTED = 13032 * 1 + 66112 * 0.1 + 7400 * 5
# A whole Claude Code session (claude_events) at the second base model's weights:
# 1, 0.025, 1.25 and 5.
CLAUDE_WEIGHTED = 1250 * 1 + 16000 * 0.025 + 14000 * 1.25 + 5600 * 5
# The same session at run.py's defaults for claude-opus-5-5 (its official rates, 1 : 0.05 : 1.25 : 5).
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
               stored=True, response="done", error=None, warnings=None):  # fmt: skip
    """A call folder as runtime.codex_call leaves it. The Codex CLI writes response.txt itself."""
    write(folder / "prompt.txt", "design a harness" if role == "proposer" else "prove it")
    overrides = {"features.shell_tool": role != "judge", "web_search": "live",
                 "model_reasoning_effort": model["effort"]}  # fmt: skip
    request = {"model": model, "role": role, "proposer": role == "proposer", "backend": "codex",
               "access": access or profile(f"mh_{role}", "/w", write=("/w",)),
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
                                        "students": listed, "limits": {"max_calls": 0}})  # fmt: skip
    if result is not None:
        write_json(solver / "result.json", result)
    return solver


def verdict(category="PASS", attempts=1, failed=()):
    return {"score": int(category != "REJECT"), "category": category, "verdict": "pass",
            "edits": "none", "bugs": "", "solution": "", "attempts": attempts,
            "model": "gpt-6-astra", "effort": "max", "failed_attempts": list(failed)}  # fmt: skip


class Folders(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ledger-test-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.memory = self.root / "memory"
        self.harness = self.memory / "harness1"
        write_json(self.harness / "origin.json", {"run_id": "r1", "iteration": 1})
        self.evaluation = self.harness / "problem_p1" / "evaluation_harness1_challenger"
        write_json(
            self.evaluation / "evaluation.json",
            {
                "harness": "harness1",
                "comparison": "harness1",
                "role": "challenger",
                "problem_id": "p1",
            },
        )
        self.solver = episode(self.evaluation / "solver-001")
        self.run = self.root / "run"
        config = {"target": CODEX, "target2": CLAUDE, "proposer": PROPOSER, "judge": JUDGE}
        write_json(self.run / "run.json", {"id": "r1", "identity": {"config": config}})
        self.judges = (
            self.run / "judge" / "harness1" / "problem_p1" / "evaluation_harness1_challenger"
        )
        self.runs = {"r1": str(self.run)}
        ledger.forget()
        self.addCleanup(ledger.forget)

    def rows(self, kind=None):
        books = ledger.price_books(self.runs)
        found = ledger.scan_memory(self.memory, runs=self.runs, books=books)
        json.dumps(found, ensure_ascii=False).encode("utf-8")  # What the server does with them.
        return [row for row in found if kind in (None, row["kind"])]

    def row(self, kind=None):
        found = self.rows(kind)
        self.assertEqual(len(found), 1, [row["id"] for row in found])
        return found[0]

    def tokens(self, row):
        return row["usage"] and (row["usage"]["input"], row["usage"]["output"])

    def judge(self, name="judge-001", attempt="attempt-1", **options):
        return codex_call(self.judges / name / attempt, codex_events(), role="judge", model=JUDGE,
                          access=profile("mh_judge", "/s", mode="read"), **options)  # fmt: skip


class CacheTests(Folders):
    def test_a_claude_call_is_not_failed_while_its_files_are_still_being_written(self):
        """runtime.execute writes process.json first; usage.json and response.txt follow only after
        runtime has read the whole stream. A scan in between must not freeze the call as failed."""
        call = self.solver / "call-001"
        events = claude_events()
        claude_call(call, events, stored=False, response=None)
        row = self.row("student")
        self.assertEqual((row["status"], row["usage"], row["tokens"]), ("running", None, None))

        claude_call(call, events)
        row = self.row("student")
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
        attempt = self.harness / "proposal-001"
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

        write_json(attempt / "error.json", {"error": "Proposer did not create harness.py"})
        row = self.row("proposer")
        self.assertEqual(
            (row["status"], row["error"]), ("error", "Proposer did not create harness.py")
        )

    def test_folders_created_again_are_read_again(self):
        """A run and its memory are deleted and the same paths are written by a new run while the
        UI stays open: the rows must be the new run's."""
        claude_call(self.solver / "call-001", claude_events())
        codex_call(self.harness / "proposal-001", codex_events(), role="proposer", model=PROPOSER)
        first = self.rows()
        self.assertEqual({row["run_id"] for row in first}, {"r1"})
        self.assertEqual({row["status"] for row in first}, {"ok"})

        shutil.rmtree(self.harness)
        write_json(self.harness / "origin.json", {"run_id": "r2", "iteration": 1})
        codex_call(self.harness / "proposal-001", codex_events(completed=False), role="proposer",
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
        row = self.row("student")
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
        row = self.row("student")
        self.assertEqual(row["status"], "interrupted")
        notes = " ".join(ledger.call_detail(row)["notes"])
        self.assertIn("reached its whole-problem token limit (50,000 weighted tokens)", notes)
        self.assertIn("scored 0 (LIMIT_EXCEEDED) without a judge call", notes)
        self.assertNotIn("another evaluation failed", notes)
        # The time limit says so in seconds of active time; a figure that is not a number is left out.
        episode(self.solver, {**limit, "limit": "time", "limit_value": 3600})
        ledger.forget()
        notes = " ".join(ledger.call_detail(self.row("student"))["notes"])
        self.assertIn("whole-problem time limit (3,600 s of active time)", notes)
        episode(self.solver, {**limit, "limit_value": "lots"})
        ledger.forget()
        notes = " ".join(ledger.call_detail(self.row("student"))["notes"])
        self.assertIn("whole-problem token limit, and runtime stopped", notes)

    def test_a_call_stopped_because_another_failed_says_so(self):
        claude_call(self.solver / "call-001", claude_events(result=None)[:3], stored=False,
                    response=None, error={"type": "InfrastructureError", "error": "Evaluation cancelled"})  # fmt: skip
        codex_call(self.solver / "call-002", codex_events(completed=False), stored=False,
                   response=None, error={"type": "InfrastructureError", "error": "Process exited 7"})  # fmt: skip
        episode(self.solver, {"status": "infrastructure_error",
                              "error": "call-002 failed: InfrastructureError: Process exited 7"})  # fmt: skip
        first, second = self.rows("student")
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
        row = self.rows("student")[0]
        self.assertEqual((row["status"], self.tokens(row), row["usage_lower_bound"]),
                         ("interrupted", (15200, 2500), True))  # fmt: skip

        with open(call / "stdout.jsonl", "a", encoding="utf-8") as stream:
            stream.write(lines(events[4:-1]) + json.dumps(events[-1])[:40])  # A line being written.
        row = self.rows("student")[0]
        self.assertEqual((self.tokens(row), row["usage_lower_bound"]), ((31250, 5600), True))
        reader = ledger._readers[str(call / "stdout.jsonl")]
        consumed = reader.offset

        with open(call / "stdout.jsonl", "a", encoding="utf-8") as stream:
            stream.write(json.dumps(events[-1])[40:] + "\n")
        row = self.rows("student")[0]
        self.assertEqual((self.tokens(row), row["usage_lower_bound"], row["tokens"]["weighted"]),
                         ((31250, 5600), False, CLAUDE_WEIGHTED))  # fmt: skip
        self.assertIs(ledger._readers[str(call / "stdout.jsonl")], reader)
        self.assertGreater(reader.offset, consumed)

    def test_a_call_is_in_flight_until_its_episode_ends(self):
        call = claude_call(self.solver / "call-001", claude_events(result=None), ended=False,
                           stored=False, response=None)  # fmt: skip
        self.assertEqual(self.row("student")["status"], "running")
        episode(self.solver, {"status": "infrastructure_error", "error": "Interrupted"})
        row = self.row("student")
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
        for name in ("proposal-001", "proposal-002"):
            codex_call(self.harness / name, codex_events(completed=False), role="proposer",
                       model=PROPOSER, ended=False, stored=False, response=None)  # fmt: skip
        found = {row["sub"]: row for row in self.rows()}
        self.assertEqual(
            {sub: row["status"] for sub, row in found.items()},
            {
                "proposal-001": "interrupted",
                "proposal-002": "running",
                "solver-001/call-001": "interrupted",
                "solver-002/call-001": "running",
            },
        )
        self.assertEqual(self.tokens(found["solver-001/call-001"]), (31250, 5600))
        self.assertIsNone(found["solver-002/call-001"]["usage"])
        self.assertIsNone(found["proposal-001"]["usage"])
        self.assertEqual(
            (found["solver-002/call-001"]["attempt"], found["proposal-002"]["attempt"]), (2, 2)
        )

    def test_a_proposal_stopped_by_the_user_is_interrupted_not_failed(self):
        attempt = self.harness / "proposal-001"
        codex_call(attempt, codex_events(completed=False), role="proposer", model=PROPOSER,
                   stored=False, response=None, error={"type": "KeyboardInterrupt", "error": ""})  # fmt: skip
        row = self.row("proposer")
        self.assertEqual((row["status"], row["usage"], row["error"]), ("interrupted", None, ""))
        self.assertIn("search was stopped", " ".join(ledger.call_detail(row)["notes"]))

    def test_a_row_the_caller_knows_to_be_dead_is_filled_the_same_way(self):
        """The server settles "running" rows when nothing runs any more; interrupted() does it."""
        call = self.solver / "call-001"
        claude_call(call, claude_events(), ended=False, stored=False, response=None)
        row = self.row("student")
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
        row = self.row("student")
        self.assertEqual((row["status"], self.tokens(row)), ("error", (31250, 5600)))
        self.assertEqual((row["tokens"]["weighted"], row["turns"]), (CLAUDE_WEIGHTED, 2))
        self.assertEqual((row["usage_partial"], row["usage_lower_bound"]), (True, False))

    def test_a_call_killed_at_its_own_deadline_reports_a_lower_bound(self):
        error = {"type": "TimeoutExpired", "error": "timed out after 5 seconds"}
        claude_call(self.solver / "call-001", claude_events(result=None), stored=False,
                    response=None, error=error)  # fmt: skip
        row = self.row("student")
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
        row = self.row("student")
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
        return {row["sub"]: (row["status"], row["retry_pending"]) for row in self.rows("student")}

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

    def test_a_retried_attempt_is_explained_as_one(self):
        self.failed("call-001")
        codex_call(self.solver / "call-002", codex_events())
        row = next(row for row in self.rows("student") if row["sub"] == "solver-001/call-001")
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
        row = next(row for row in self.rows("student") if row["sub"] == "solver-001/call-003")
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
        row = self.row("student")
        self.assertIn("does not support this model", row["refused"])
        self.assertEqual((row["status"], row["retry_pending"]), ("error", False))
        # A server error (5xx) is no refusal: runtime retries it.
        events[-1].update(api_error_status=529, result="API Error: 529 Overloaded")
        claude_call(self.solver / "call-001", events, stored=False, response=None, error=FAILED)
        ledger.forget()
        row = self.row("student")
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
        row = self.row("student")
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
        self.assertEqual(
            [ledger.refusal(folder), runtime.client_rejection(folder)], ["bad", "bad"]
        )

    def test_a_refusal_is_read_from_the_end_of_a_long_stream(self):
        """How the call ended is at the end of its stream, however long the stream is."""
        folder = self.root / "long"
        filler = [{"type": "item.completed", "item": {"type": "reasoning", "text": "x" * 500}}] * 20
        body = json.dumps({"status": 422, "error": {"message": "unsupported parameter"}})
        write(folder / "stdout.jsonl", lines([*filler, {"type": "turn.failed", "error": {"message": body}}]))  # fmt: skip
        self.assertEqual(ledger.refusal(folder, limit=2_000), "unsupported parameter")
        self.assertEqual(ledger.tail_text(folder / "missing.jsonl"), "")


class JudgeTests(Folders):
    def test_judge_calls_are_read_from_the_run_folder_with_their_evaluation(self):
        self.judge()
        write_json(self.judges / "judge-001" / "result.json", verdict("PASS_WITH_FIX"))
        row = self.row("judge")
        self.assertEqual(
            row["id"], "m:harness1/problem_p1/evaluation_harness1_challenger/judge-001/attempt-1"
        )
        self.assertEqual(
            (row["sub"], row["judge"], row["attempt"]), ("judge-001/attempt-1", "judge-001", 1)
        )
        self.assertEqual(
            (row["iteration"], row["run_id"], row["problem"], row["role"]),
            (1, "r1", "p1", "challenger"),
        )
        self.assertEqual(
            (row["status"], row["verdict"], row["model"], row["effort"]),
            ("ok", "PASS_WITH_FIX", "gpt-6-astra", "max"),
        )
        self.assertEqual((row["sandbox"], row["network"], row["tools"]), ("mh_judge", False, False))
        # No weights of its own: weighted like the run's base model with the same model (no workflow
        # file is given here; it would come first).
        self.assertEqual(row["weights_source"], "run")
        self.assertAlmostEqual(row["tokens"]["weighted"], CODEX_WEIGHTED)
        self.assertTrue(row["path"].startswith(str(self.run)))
        detail = ledger.call_detail(row)
        self.assertEqual(
            (detail["judge"]["category"], detail["judge"]["attempts"]), ("PASS_WITH_FIX", 1)
        )
        self.assertEqual(detail["settings"]["output_schema"], "/j/schema.json")
        # What a critic call is: an explanation that holds for every one, kept apart from the notes
        # about how this call went.
        self.assertIn("critic", " ".join(detail["about"]))
        self.assertNotIn("critic", " ".join(detail["notes"]))

    def test_a_retry_after_an_unusable_answer_is_a_second_call(self):
        self.judge()
        self.judge(attempt="attempt-2")
        failed = [{"attempt": 1, "error": "Expecting value: line 1 column 1"}]
        write_json(self.judges / "judge-001" / "result.json", verdict("REJECT", 2, failed))
        first, second = self.rows("judge")
        self.assertEqual(
            (first["status"], first["verdict"], second["verdict"]), ("ok", "", "REJECT")
        )
        self.assertIn("could not use this answer", first["note"])
        self.assertEqual(second["note"], "")

    def test_a_judge_call_is_in_flight_until_the_judge_ends(self):
        self.judge(ended=False, stored=False, response=None)
        self.assertEqual(self.row("judge")["status"], "running")
        # Both attempts failed: the judge wrote its error, so nothing is in flight any more.
        write_json(self.judges / "judge-001" / "error.json", {"type": "InfrastructureError",
                                                              "error": "attempt 1: timed out",
                                                              "failed_attempts": []})  # fmt: skip
        self.assertEqual(self.row("judge")["status"], "interrupted")
        shutil.rmtree(self.judges / "judge-001")
        self.judge(ended=False, stored=False, response=None)
        self.judge(name="judge-002")  # Resume judged again.
        first, second = self.rows("judge")
        self.assertEqual((first["status"], second["status"]), ("interrupted", "ok"))
        self.assertEqual((first["judge"], second["judge"]), ("judge-001", "judge-002"))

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

    def test_another_run_keeps_its_judge_records_in_its_own_run_folder(self):
        """A second run that shares the memory folder: its run folder is not next to the selected
        one, but the evaluation's result.json names its judge folder."""
        other = self.root / "elsewhere" / "run-b"
        write_json(
            other / "run.json",
            {"id": "r2", "identity": {"config": {"target": dict(CODEX, price_input=2.0)}}},
        )
        harness = self.memory / "harness2"
        write_json(harness / "origin.json", {"run_id": "r2", "iteration": 1})
        evaluation = harness / "problem_p1" / "evaluation_harness2_challenger"
        write_json(
            evaluation / "evaluation.json",
            {"comparison": "harness2", "role": "challenger", "problem_id": "p1"},
        )
        folder = (
            other
            / "judge"
            / "harness2"
            / "problem_p1"
            / "evaluation_harness2_challenger"
            / "judge-001"
        )
        codex_call(folder / "attempt-1", codex_events(), role="judge", model=JUDGE)
        write_json(evaluation / "result.json", {"id": "p1", "score": 1, "judge_dir": str(folder)})
        row = self.row("judge")
        self.assertEqual((row["run_id"], row["harness"]), ("r2", "harness2"))
        self.assertEqual(
            row["id"], "m:harness2/problem_p1/evaluation_harness2_challenger/judge-001/attempt-1"
        )
        # Run r2 is not among the known runs: the workflow file's base models would apply, and it names none.
        self.assertEqual(row["weights_source"], "default")
        self.runs["r2"] = str(other)
        row = self.row("judge")
        # Input 2 against cached 1: a cached token counts half a fresh one in run r2.
        self.assertEqual((row["weights_source"], row["weights"]["cached_input"]), ("run", 0.5))

    def test_without_a_student_on_its_model_a_judge_call_is_priced_at_the_default(self):
        config = {"target": dict(CLAUDE, backend="claude"), "judge": JUDGE}
        write_json(self.run / "run.json", {"id": "r1", "identity": {"config": config}})
        self.judge()
        row = self.row("judge")
        # run.py's default for its model (gpt-6-astra: 1 : 0.1 : 1.25 : 5).
        self.assertEqual(
            (row["weights_source"], row["weights"]),
            ("default", ledger.default_weights("codex", "gpt-6-astra")),
        )
        self.assertAlmostEqual(row["tokens"]["weighted"], CODEX_WEIGHTED)


class PriceTests(Folders):
    def test_a_student_call_is_priced_with_the_prices_recorded_with_it(self):
        model = dict(
            CODEX, price_input=2.0, price_cached_input=0.5, price_cache_write=3.0, price_output=8.0
        )
        usage = dict(CODEX_USAGE, cache_write_input_tokens=1000)
        codex_call(self.solver / "call-001", codex_events(usage=usage), model=model)
        row = self.row("student")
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
        reported, plain = self.rows("student")
        self.assertEqual(reported["tokens"], plain["tokens"])
        self.assertAlmostEqual(reported["tokens"]["weighted"], CLAUDE_WEIGHTED)
        for row in (reported, plain):
            self.assertFalse([key for key in row if "cost" in key or "price" in key])

    def test_a_proposer_is_priced_like_the_student_with_its_model_else_at_the_default(self):
        codex_call(self.harness / "proposal-001", codex_events(), role="proposer", model=PROPOSER)
        row = self.row("proposer")
        self.assertEqual(
            (row["weights_source"], row["weights"]),
            ("run", ledger.default_weights("codex", "gpt-6-astra")),
        )
        self.assertAlmostEqual(row["tokens"]["weighted"], CODEX_WEIGHTED)
        write_json(
            self.run / "run.json",
            {"id": "r1", "identity": {"config": {"target": dict(CODEX, price_output=5.0)}}},
        )
        self.assertEqual(self.row("proposer")["weights"]["output"], 0.5)
        codex_call(self.harness / "proposal-001", codex_events(), role="proposer",
                   model=dict(PROPOSER, model="gpt-other"))  # fmt: skip
        self.assertEqual(self.row("proposer")["weights_source"], "default")

    @needs_yaml
    def test_students_are_read_as_run_py_fills_them_in(self):
        self.assertEqual(ledger.students(None), [])
        found = ledger.students({"target": {}, "target2": {"model": ""}})
        self.assertEqual([(s["student"], s["slot"], s["model"], s["backend"]) for s in found],
                         [(1, "target", "gpt-6.1-sol", "codex")])  # fmt: skip
        self.assertNotIn("prices", found[0])  # Only the weights: no money-like figures.
        self.assertEqual(found[0]["weights"], ledger.default_weights("codex"))
        found = ledger.students({"target": {"backend": "claude", "model": "c", "price_output": "x"},
                                 "target2": {"model": "d", "price_input": 1}})  # fmt: skip
        self.assertEqual(
            [(s["model"], s["backend"]) for s in found], [("c", "claude"), ("d", "claude")]
        )
        # "x" is no number: run.py's default for the backend (claude: output 20 to input 4).
        self.assertEqual(found[0]["weights"]["output"], 5.0)
        self.assertEqual(
            found[1]["weights"]["cached_input"], 0.2
        )  # Input 1: the ratio is the setting.
        text = "target:\n  model: m1\n  price_input: 3\ntarget2:\n  backend: codex\n  model: m2\n"
        found = ledger.workflow_students(text)
        self.assertEqual(
            [(s["model"], s["weights"]["output"], s["student"]) for s in found],
            [("m1", 10.0 / 3, 1), ("m2", 5.0, 2)],
        )
        self.assertEqual(ledger.workflow_students("{not yaml"), [])
        books = ledger.price_books({"r1": str(self.run), "gone": str(self.root / "missing")}, text)
        self.assertEqual(sorted(books[None]), ["m1", "m2"])
        self.assertEqual(sorted(books["r1"]), ["claude-fable-5-1", "gpt-6-astra"])
        self.assertEqual(books["gone"], {})

    def test_spend_adds_up_by_role_and_by_model(self):
        codex_call(self.harness / "proposal-001", codex_events(), role="proposer", model=PROPOSER)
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
            {kind: entry["calls"] for kind, entry in roles.items()},
            {"proposer": 1, "student": 4, "judge": 1},
        )
        student = roles["student"]
        self.assertEqual(
            (student["failed"], student["interrupted"], student["unreported"]), (1, 1, 1)
        )
        self.assertEqual((student["partial"], student["lower_bound"]), (1, 1))
        self.assertEqual(student["input"], 79144 + 31250 + 31250)
        self.assertAlmostEqual(student["weighted"], CODEX_WEIGHTED + 2 * CLAUDE_WEIGHTED)
        self.assertEqual(student["reasoning"], 5100)
        self.assertEqual(student["output"], 7400 - 5100 + 2 * 5600)
        self.assertEqual(sorted(models), ["claude-fable-5-1", "gpt-6-astra"])
        self.assertEqual(models["gpt-6-astra"]["roles"], {"proposer": 1, "student": 2, "judge": 1})
        self.assertEqual(
            (models["gpt-6-astra"]["student"], models["claude-fable-5-1"]["student"]), (1, 2)
        )
        self.assertEqual(models["claude-fable-5-1"]["backend"], "claude")
        self.assertEqual(total["calls"], 6)
        self.assertAlmostEqual(total["weighted"], 3 * CODEX_WEIGHTED + 2 * CLAUDE_WEIGHTED)
        self.assertEqual(ledger.usage_totals([])["total"]["weighted"], 0)


class LooseTests(Folders):
    """Single solves and single judge runs started from the UI live in its state folder."""

    def test_a_single_solve_that_was_stopped_is_interrupted_and_counted(self):
        out = episode(self.root / "solve" / "20261002-solve" / "out")
        claude_call(out / "call-001", claude_events())
        claude_call(
            out / "call-002", claude_events(result=None), ended=False, stored=False, response=None
        )
        first, second = ledger.scan_loose(self.root / "solve", "s", "(single solve)")
        self.assertEqual((first["id"], first["status"]), ("s:20261002-solve/out/call-001", "ok"))
        self.assertEqual(
            (first["student"], first["sub"], first["kind"]), (2, "call-001", "student")
        )
        self.assertEqual((second["status"], second["usage"]), ("running", None))
        self.assertEqual(
            (second["harness"], second["problem"]), ("(single solve)", "20261002-solve")
        )
        # `run.py solve` records how the episode ended in the output folder itself.
        write_json(out / "result.json", {"status": "infrastructure_error", "error": "Interrupted"})
        second = ledger.scan_loose(self.root / "solve", "s", "(single solve)")[1]
        self.assertEqual((second["status"], self.tokens(second)), ("interrupted", (31250, 5600)))
        self.assertTrue(second["usage_lower_bound"])
        self.assertEqual(ledger.scan_loose(self.root / "missing", "s", "x"), [])

    @needs_yaml
    def test_a_single_judge_run_lists_its_attempts(self):
        out = self.root / "judge" / "20261002-judge" / "out"
        codex_call(out / "attempt-1", codex_events(), role="judge", model=JUDGE)
        codex_call(out / "attempt-2", codex_events(completed=False), role="judge", model=JUDGE,
                   ended=False, stored=False, response=None)  # fmt: skip
        books = ledger.price_books({}, "target:\n  model: gpt-6-astra\n  price_output: 1\n")
        first, second = ledger.scan_loose(self.root / "judge", "u", "(single judge)", books)
        self.assertEqual(
            (first["id"], first["kind"], first["attempt"]),
            ("u:20261002-judge/out/attempt-1", "judge", 1),
        )
        self.assertEqual((first["weights_source"], first["weights"]["output"]), ("workflow", 0.1))
        self.assertEqual(second["status"], "running")
        write_json(out / "result.json", verdict())
        second = ledger.scan_loose(self.root / "judge", "u", "(single judge)", books)[1]
        self.assertEqual(second["status"], "interrupted")


class RowTests(Folders):
    FLAGS = ("usage_partial", "usage_lower_bound", "fake", "tools", "unreadable")

    def test_every_row_carries_the_same_fields(self):
        claude_call(self.solver / "call-001", claude_events())
        codex_call(self.harness / "proposal-001", codex_events(), role="proposer", model=PROPOSER)
        self.judge()
        self.judge(name="judge-002", ended=False, stored=False, response=None)
        found = self.rows()
        self.assertEqual([row["kind"] for row in found], ["proposer", "student", "judge", "judge"])
        names = set(ledger._fields())
        for row in found:
            self.assertEqual(set(row), names)
            self.assertEqual([type(row[flag]) for flag in self.FLAGS], [bool] * len(self.FLAGS))
            self.assertIn(row["status"], ("running", "ok", "error", "interrupted"))
            self.assertIn(row["weights_source"], ("call", "workflow", "run", "default"))
        self.assertEqual(found[1]["sub"], "solver-001/call-001")
        self.assertEqual((found[2]["judge"], found[3]["judge"]), ("judge-001", "judge-002"))
        self.assertEqual(found[3]["status"], "running")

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
        row = self.row("student")
        shutil.rmtree(call)
        detail = ledger.call_detail(row)
        self.assertEqual((detail["files"], detail["prompt"], detail["stream"]), ([], "", None))
        self.assertEqual(ledger.call_timeline(row), {"entries": [], "total": 0, "offset": 0})
        self.assertEqual((ledger.call_line(row, 1), ledger.tool_results(row)), ("", []))
        self.assertEqual(self.rows(), [])
        self.assertEqual([key for key in ledger._final if "call-001" in key], [])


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
        row = self.row("student")
        self.assertEqual(
            (row["warnings"], row["effort"], row["sandbox"], row["network"]),
            (2, "low", "mh_student", False),
        )
        detail = ledger.call_detail(row)
        self.assertEqual(detail["warnings"], warnings)
        self.assertEqual((detail["response"], detail["prompt"]), ("done", "prove it"))
        self.assertEqual(detail["reasoning"], "# Reasoning summaries\n")
        self.assertEqual(detail["settings"]["effort"], "low")
        self.assertEqual(detail["settings"]["tools"], ["shell", "file changes"])
        self.assertEqual(
            (detail["episode"]["status"], detail["episode"]["configured_effort"]), ("ok", "max")
        )
        self.assertEqual(detail["access"]["summary"][-1], "Network: off.")
        self.assertIsNone(detail["judge"])
        exported = ledger.export_row(row)
        self.assertEqual(set(exported), set(ledger.EXPORT_COLUMNS))
        self.assertEqual(
            (exported["weight_output"], exported["weights_source"], exported["warnings"]),
            (5.0, "call", 2),
        )
        self.assertAlmostEqual(exported["weighted"], CODEX_WEIGHTED)
        self.assertEqual((exported["output"], exported["reasoning"]), (7400 - 5100, 5100))
        self.assertEqual(detail["episode"]["tokens"], None)  # The episode result names no usage.
        quoted = ledger.quoted(row)
        self.assertEqual((quoted["sent"]["prompt"], quoted["received"]), ("prove it", "done"))
        self.assertEqual(quoted["warnings_raw"], warnings)
        self.assertIn("Network: off.", quoted["sent"]["access"])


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
        student = ledger.access_of(
            {"backend": "codex", "access": profile("mh_student", "/w", write=("/w",))},
            {"cwd": "/w"},
        )
        self.assertEqual(student["summary"][2], "Writes: its working folder.")

    def test_the_legacy_sandbox_and_claude_code(self):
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
        tools = ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "WebSearch"]
        found = ledger.access_of(
            {"backend": "claude", "tools": tools, "deny_read": ["/repo", "/runs/memory"]},
            {"cwd": "/w"},
        )
        self.assertEqual(
            (found["mode"], found["write"], found["hidden"]),
            ("claude", ["/w"], ["/repo", "/runs/memory"]),
        )
        self.assertIn("may not read the 2 folders", found["summary"][1])
        self.assertIn("hosted web search", found["summary"][2])
        self.assertEqual(
            ledger.access_of({}, {})["summary"],
            ["request.json does not record the sandbox of this call."],
        )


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
        row = self.row("student")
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
        codex_call(self.harness / "proposal-001", events, role="proposer", model=PROPOSER)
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
        row = self.row("student")  # rows() encodes what it returns.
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
        row = self.row("student")
        self.assertEqual(
            (row["goal"], row["thread_id"], row["resumed_from"]), (True, "thr-1", "call-000")
        )
        self.assertEqual((row["status"], row["turns"]), ("ok", 2))
        self.assertEqual(self.tokens(row), (2500, 300))
        # A plain call has none of it.
        plain = codex_call(self.solver / "call-002", codex_events())
        self.assertTrue(plain.is_dir())
        other = [r for r in self.rows("student") if r["sub"].endswith("call-002")][0]
        self.assertEqual(
            (other["goal"], other["thread_id"], other["resumed_from"]), (False, None, None)
        )
        # A goal.json of any shape is not trusted.
        write_json(self.solver / "call-002" / "goal.json", ["not", "an", "object"])
        for odd in ({}, {"thread_id": 7, "resumed_from": ["x"]}):
            write_json(self.solver / "call-002" / "goal.json", odd)
            row2 = [r for r in self.rows("student") if r["sub"].endswith("call-002")][0]
            self.assertEqual((row2["thread_id"], row2["resumed_from"]), (None, None))

    def test_the_timeline_lists_turns_goal_status_changes_and_compactions_and_notes_the_rest(self):
        self.goal_call()
        row = self.row("student")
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
        row = self.row("student")
        self.assertIsNone(ledger.call_detail(row)["goal"])
        # Its turn.started carries nothing, and is no entry.
        titles = [entry["title"] for entry in ledger.call_timeline(row)["entries"]]
        self.assertEqual([t for t in titles if t.startswith("Turn") and t != "Turn completed"], [])

    def test_a_running_goal_session_shows_the_servers_running_total_not_an_estimate(self):
        call = self.goal_call(goal_events(finished=False), ended=False, stored=False, response=None)
        row = self.row("student")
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
        row = self.row("student")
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
        self.assertIn("a goal session goes on in its thread", notes)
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
        row = self.row("student")
        self.assertEqual(row["status"], "interrupted")
        self.assertEqual(self.tokens(row), (2500, 300))
        self.assertEqual((row["usage_partial"], row["usage_lower_bound"]), (False, False))
        notes = " ".join(ledger.call_detail(row)["notes"])
        self.assertIn("The run was paused while this call was in flight", notes)
        self.assertIn("The tokens it used until then are counted.", notes)
        self.assertNotIn("usage.json was never written", notes)

    def test_the_explanations_are_kept_apart_from_the_notes_about_how_a_call_went(self):
        self.goal_call()
        row = self.row("student")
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
        other = [r for r in self.rows("student") if r["sub"].endswith("call-002")][0]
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
        detail = ledger.call_detail(self.row("student"))
        self.assertEqual(len(detail["notes"]), 1)
        self.assertIn("Offline demo call", detail["notes"][0])
        self.assertEqual(detail["about"], [])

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
        codex_call(self.harness / "proposal-001", codex_events(), role="proposer", model=PROPOSER)
        self.judge()
        return {row["kind"]: row for row in self.rows()}

    def test_unexpected_shapes_do_not_blank_the_ledger(self):
        clean = self.build()
        self.assertEqual({kind: row["status"] for kind, row in clean.items()},
                         {"proposer": "ok", "student": "ok", "judge": "ok"})  # fmt: skip
        call = self.solver / "call-001"
        attempt = self.judges / "judge-001" / "attempt-1"
        write_json(call / "request.json", [1])
        write_json(call / "launch.json", "x")
        write_json(call / "process.json", {"elapsed_seconds": "12", "exit_code": [0]})
        write_json(call / "usage.json", {"usage": 1})
        write_json(self.harness / "origin.json", ["r1"])
        write_json(self.evaluation / "evaluation.json", [{"comparison": ["harness1"]}])
        write_json(self.solver / "launch.json", {"students": "two"})
        write_json(self.harness / "proposal-001" / "request.json", {"model": ["m"], "access": 3})
        write_json(self.harness / "proposal-001" / "usage.json", [3, {"input_tokens": "9"}, None])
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
        shutil.copytree(attempt, self.judges / "judge-001" / "attempt-1 copy")
        shutil.copytree(self.solver, self.evaluation / "solver-001 copy")
        shutil.copytree(self.harness / "proposal-001", self.harness / "proposal-001.bak")
        write(self.judges / "judge-001" / "notes.txt", "stray")
        ledger.forget()
        found = {row["kind"]: row for row in self.rows()}
        self.assertEqual(len(self.rows()), 3)  # The copies are not calls.
        student, judge, proposer = found["student"], found["judge"], found["proposer"]
        self.assertEqual(
            (student["unreadable"], student["seconds"], student["backend"]), (True, None, "codex")
        )
        self.assertIn("request.json", student["error"])
        self.assertEqual(
            (student["iteration"], student["run_id"], student["problem"]), (None, None, "p1")
        )
        # usage.json holds a list, as runtime writes it, of something else: runtime counts nothing.
        self.assertEqual((judge["model"], self.tokens(judge), judge["warnings"]), ("", (0, 0), 0))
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
        self.assertIn("do not have the shape", " ".join(ledger.call_detail(student)["notes"]))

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
            (ledger.number(10**400), ledger.measure(10**400), ledger.count(10**400)), (0, None, 0)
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

    def test_a_folder_that_cannot_be_read_gives_one_row_that_says_so(self):
        self.build()
        ledger.forget()
        real = ledger._call_fields

        def broken(key, files, abandoned):
            if "solver-001" in key or "attempt-1" in key:
                raise TypeError("unhashable type: 'list'")
            return real(key, files, abandoned)

        with mock.patch.object(ledger, "_call_fields", broken):
            found = {row["kind"]: row for row in self.rows()}
        self.assertEqual(found["proposer"]["status"], "ok")
        for kind, sub in (("student", "solver-001/call-001"), ("judge", "judge-001/attempt-1")):
            row = found[kind]
            self.assertEqual((row["unreadable"], row["status"], row["sub"]), (True, "error", sub))
            self.assertIn("could not be read", row["error"])
            self.assertEqual((row["problem"], row["run_id"], row["usage"]), ("p1", "r1", None))
            self.assertEqual(set(row), set(ledger._fields()))
            detail = ledger.call_detail(row)
            self.assertTrue(detail["files"])

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "needs file permissions that bind")
    def test_a_folder_that_may_not_be_opened_is_not_shown_as_a_call_in_flight(self):
        self.build()
        closed = [self.solver / "call-001", self.judges / "judge-001" / "attempt-1"]
        for folder in closed:
            os.chmod(folder, 0)
            self.addCleanup(os.chmod, folder, 0o755)
        found = {row["kind"]: row for row in self.rows()}
        self.assertEqual(found["proposer"]["status"], "ok")
        for kind in ("student", "judge"):
            row = found[kind]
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


# What a workflow's proposer section holds: no prices, which only the base models have.
CLAUDE_PROPOSER = {key: value for key, value in dict(CLAUDE, model="claude-opus-5-5", ultracode=True,
                                                     tools=None).items() if key != "tools"
                   and not key.startswith("price_") and key != "shell"}  # fmt: skip
CLAUDE_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "WebSearch", "WebFetch",
                "Agent", "Workflow", "TaskOutput", "TaskStop"]  # fmt: skip


def claude_proposal(folder, events, *, ultracode=True, network=True, **options):
    """A proposal folder as runtime.claude_call leaves it for a Claude Code proposer: the usual
    call files, with the folders and the network it was given in request.json."""
    claude_call(folder, events, model=CLAUDE_PROPOSER, **options)
    request = json.loads((folder / "request.json").read_text())
    request.update(
        role="proposer", proposer=True, tools=CLAUDE_TOOLS, ultracode=ultracode,
        deny_read=["/repo/judge", "/runs/r1/judge"], deny_rules=["Read(//repo/judge/**)"],
        access={"sandbox": "claude", "network": network,
                "writable_roots": ["/w", "/papers"], "add_dirs": ["/mem", "/ans", "/papers"],
                "read_only": ["/mem", "/ans"], "hidden": ["/repo/judge", "/runs/r1/judge"],
                "requested": {"read": ["/mem", "/ans", "/papers"], "write": ["/papers"],
                              "network": network}},
    )  # fmt: skip
    write_json(folder / "request.json", request)
    return folder


class ClaudeProposerTests(Folders):
    """A proposal made by Claude Code (proposer.backend: claude) is a proposer row like a Codex one."""

    def test_the_row_is_a_proposer_call_counted_in_tokens(self):
        claude_proposal(self.harness / "proposal-001", claude_events())
        row = self.row("proposer")
        self.assertEqual(
            (row["kind"], row["backend"], row["model"]), ("proposer", "claude", "claude-opus-5-5")
        )
        self.assertEqual((row["provider"], row["via"]), ("Anthropic", "Claude Code CLI"))
        self.assertEqual((row["sandbox"], row["network"], row["tools"], row["web"]),
                         ("claude", True, True, "live"))  # fmt: skip
        # No base model on its model: weighted with run.py's defaults for it; its reported cost is not used.
        self.assertEqual(row["weights_source"], "default")
        self.assertAlmostEqual(row["tokens"]["weighted"], CLAUDE_DEFAULT_WEIGHTED)
        self.assertEqual((row["turns"], row["web_searches"]), (2, 2))
        self.assertEqual(self.tokens(row), (31250, 5600))
        self.assertIsNone(row["student"])

    def test_the_network_is_the_proposers_setting_and_a_student_never_has_it(self):
        claude_proposal(self.harness / "proposal-001", claude_events(), network=False)
        self.assertIs(self.row("proposer")["network"], False)
        claude_call(self.solver / "call-001", claude_events())
        self.assertIs(self.row("student")["network"], False)

    def test_its_weights_come_from_the_student_of_the_same_model_and_backend(self):
        claude_proposal(self.harness / "proposal-001", claude_events(), stored=False, response=None)
        self.assertEqual(self.row("proposer")["weights_source"], "default")
        second = dict(CLAUDE, model="claude-opus-5-5", price_output=75.0)
        write_json(self.run / "run.json", {"id": "r1", "identity": {"config": {
            "target": CODEX, "target2": second, "proposer": CLAUDE_PROPOSER, "judge": JUDGE}}})  # fmt: skip
        ledger.forget()
        row = self.row("proposer")
        self.assertEqual((row["weights_source"], row["weights"]["output"]), ("run", 7.5))
        # The same name on another backend has other weights.
        other = dict(CODEX, model="claude-opus-5-5", price_output=99.0)
        write_json(self.run / "run.json", {"id": "r1", "identity": {"config": {
            "target": other, "proposer": CLAUDE_PROPOSER, "judge": JUDGE}}})  # fmt: skip
        ledger.forget()
        row = self.row("proposer")
        self.assertEqual((row["weights_source"], row["weights"]["output"]), ("default", 5.0))

    def test_the_call_says_where_it_could_read_write_and_what_is_hidden(self):
        call = claude_proposal(self.harness / "proposal-001", claude_events())
        detail = ledger.call_detail(self.row("proposer"))
        access = detail["access"]
        self.assertEqual(
            (access["mode"], access["network"], access["workspace_access"]),
            ("claude", True, "write"),
        )
        self.assertEqual(access["read"], ["/papers"])  # The read-only ones are listed apart.
        self.assertEqual(access["read_only"], ["/mem", "/ans"])
        self.assertEqual(access["write"], ["/papers"])
        self.assertEqual(access["hidden"], ["/repo/judge", "/runs/r1/judge"])
        text = " ".join(access["summary"])
        self.assertIn("Network: on", text)
        self.assertIn("Ultracode", text)
        self.assertEqual(detail["settings"]["ultracode"], True)
        self.assertEqual(detail["settings"]["role"], "proposer")
        shutil.rmtree(call)
        claude_proposal(
            self.harness / "proposal-001", claude_events(), ultracode=False, network=False
        )
        ledger.forget()
        quiet = ledger.call_detail(self.row("proposer"))
        self.assertNotIn("Ultracode", " ".join(quiet["access"]["summary"]))
        self.assertIn("off for the shell", " ".join(quiet["access"]["summary"]))
        self.assertEqual(quiet["settings"]["ultracode"], False)

    def test_a_student_call_has_no_ultracode_setting(self):
        claude_call(self.solver / "call-001", claude_events())
        detail = ledger.call_detail(self.row("student"))
        self.assertIsNone(detail["settings"]["ultracode"])
        self.assertEqual(detail["access"]["read_only"], [])

    def test_sub_agent_events_are_marked_in_the_timeline_and_the_activity(self):
        events = claude_events()[:-1]
        nested = {"type": "assistant", "parent_tool_use_id": "toolu_1", "message": {"id": "msg_s", "content": [
            {"type": "tool_use", "id": "toolu_2", "name": "Read", "input": {"file_path": "/mem/x.json"}}]}}  # fmt: skip
        answer = {"type": "user", "parent_tool_use_id": "toolu_1", "message": {"content": [
            {"type": "tool_result", "tool_use_id": "toolu_2", "content": "contents"}]}}  # fmt: skip
        top = {"type": "assistant", "parent_tool_use_id": None, "message": {"id": "msg_t", "content": [
            {"type": "tool_use", "id": "toolu_3", "name": "Bash", "input": {"command": "ls memory"}}]}}  # fmt: skip
        call = claude_proposal(self.harness / "proposal-001", [*events, nested, answer])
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
        call = claude_proposal(self.harness / "proposal-001", [*events[:-1], first, events[-1]])
        # runtime keeps only the last result of a proposer session in usage.json.
        keys = ("usage", "modelUsage", "total_cost_usd", "num_turns")
        write_json(call / "usage.json", [{key: events[-1].get(key) for key in keys}])
        row = self.row("proposer")
        self.assertEqual((row["tokens"]["weighted"], row["turns"]), (CLAUDE_DEFAULT_WEIGHTED, 2))
        # Cut short after the first turn: the stream's last result still decides.
        write(call / "stdout.jsonl", lines([*events[:-1], first]))
        (call / "usage.json").unlink()
        ledger.forget()
        self.assertEqual(self.row("proposer")["turns"], 1)

    def test_what_claude_code_refused_counts_as_warnings(self):
        call = claude_proposal(self.harness / "proposal-001", claude_events())
        write_json(call / "warnings.json", {"permission_denials": [{"tool_name": "Read"}],
                                            "permission_events": [{"subtype": "permission_denied"}],
                                            "subagent_errors": ["rate_limit"]})  # fmt: skip
        self.assertEqual(self.row("proposer")["warnings"], 3)

    def test_background_tasks_killed_or_failed_count_as_warnings(self):
        call = claude_proposal(self.harness / "proposal-001", claude_events())
        stalled = "Agent stalled: no progress for 600s (stream watchdog did not recover)"
        write_json(call / "warnings.json", {"killed_tasks": ["wf1 (Literature sweep)"],
                                            "failed_tasks": [f"a1 (Proof check): {stalled}",
                                                             "a2 (Counterexample search)"]})  # fmt: skip
        ledger.forget()
        self.assertEqual(self.row("proposer")["warnings"], 3)

    def test_web_searches_past_the_budget_count_as_one_warning(self):
        """web_search_budget_hit holds how many searches the CLI did not perform: one note."""
        call = claude_proposal(self.harness / "proposal-001", claude_events())
        write_json(call / "warnings.json", {"web_search_budget_hit": 7,
                                            "failed_tasks": ["a1 (Proof check)"]})  # fmt: skip
        ledger.forget()
        self.assertEqual(self.row("proposer")["warnings"], 2)

    def test_ultracode_notes_count_as_warnings(self):
        call = claude_proposal(self.harness / "proposal-001", claude_events())
        write_json(call / "warnings.json", {"ultracode_unused": "never started a sub-agent",
                                            "subagent_unexpected_tools": ["NotebookEdit"],
                                            "result_events": [{"total_cost_usd": 1}]})  # fmt: skip
        ledger.forget()
        # The result events are for comparison only; they are not a problem.
        self.assertEqual(self.row("proposer")["warnings"], 2)


class OutsideRoundTests(Folders):
    """The problems added after a run started are evaluated by add-problems in round 1's harness
    folder, which round 1's batch does not list until the run is continued with them: their calls
    are in the ledger, marked."""

    def added(self):
        """The evaluation of an added problem p9, with a call and the critic's call on its proof."""
        folder = self.harness / "problem_p9" / "evaluation_harness1_challenger"
        write_json(folder / "evaluation.json", {"harness": "harness1", "comparison": "harness1",
                                                "role": "challenger", "problem_id": "p9"})  # fmt: skip
        claude_call(episode(folder / "solver-001") / "call-001", claude_events())
        judges = self.run / "judge" / "harness1" / "problem_p9" / "evaluation_harness1_challenger"
        codex_call(judges / "judge-001" / "attempt-1", codex_events(), role="judge", model=JUDGE,
                   access=profile("mh_judge", "/s", mode="read"))  # fmt: skip

    def marks(self):
        rows = self.rows()
        return {(row["kind"], row["problem"]): row.get("outside_round", False) for row in rows}

    def test_calls_of_a_problem_outside_its_rounds_batch_are_marked(self):
        claude_call(self.solver / "call-001", claude_events())
        self.judge()
        self.added()
        # No batch.json: nothing is known about the round, nothing is marked.
        self.assertEqual(set(self.marks().values()), {False})
        write_json(self.harness / "batch.json", [{"id": "p1", "problem_statement": "S"}])
        self.assertEqual(
            self.marks(),
            {("student", "p1"): False, ("judge", "p1"): False,
             ("student", "p9"): True, ("judge", "p9"): True},
        )  # fmt: skip
        # The run was continued with it: round 1's batch lists it, and the same rows are not marked.
        write_json(self.harness / "batch.json", [{"id": "p1"}, {"id": "p9"}])
        self.assertEqual(set(self.marks().values()), {False})
        # A batch.json that holds anything else says nothing about the round.
        write(self.harness / "batch.json", '{"p1": 1}')
        self.assertEqual(set(self.marks().values()), {False})
        self.assertEqual(ledger.batch_ids(self.harness), None)


class RuntimeTests(Folders):
    """The real runtime.py writes the records; only the model CLIs are the repository's stand-ins."""

    FAKES = ROOT / "tests"

    def student(self, backend, *extra, **settings):
        if backend == "claude":
            command = [sys.executable, "-B", str(self.FAKES / "fake_claude.py"), *extra]
            return dict(CLAUDE, command=command, timeout_seconds=30, **settings)
        command = [sys.executable, "-B", str(self.FAKES / "fake_codex.py"), *extra]
        return dict(CODEX, command=command, timeout_seconds=30, **settings)

    def same_as_runtime(self, folder, profile=None):
        """The row of a call folder agrees with runtime.usage_of (and runtime.weighted_tokens, where the
        core has it) on it."""
        expected = runtime.usage_of(folder)
        request = json.loads((folder / "request.json").read_text())
        row = ledger.call_row(folder, "x", {"kind": "student"}, True, {})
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
        if hasattr(runtime, "weighted_tokens"):
            self.assertAlmostEqual(
                row["tokens"]["weighted"],
                runtime.weighted_tokens(expected, profile or request["model"]),
                places=3,
            )
        return row

    @needs_runner
    def test_the_figures_are_runtimes_on_real_records(self):
        workspace = self.root / "workspace"
        workspace.mkdir()
        calls = self.root / "calls"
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
        rows = {}
        for backend, name, extra in cases:
            folder = calls / f"{backend}-{name}"
            model = self.student(backend, *extra)
            try:
                if backend == "claude":
                    runtime.claude_call(model, "prove it", folder, workspace)
                else:
                    runtime.codex_call(model, "prove it", folder, workspace, sandbox=False)
            except runtime.InfrastructureError:
                pass
            rows[(backend, name)] = self.same_as_runtime(folder)
        self.assertEqual(rows[("codex", "ok")]["usage"]["cache_write"], 900)
        self.assertEqual(
            (rows[("codex", "no-completion")]["usage"], rows[("codex", "exit")]["status"]),
            (None, "error"),
        )
        # Whether Claude Code reports a cost makes no difference: calls are compared in tokens.
        self.assertEqual(rows[("claude", "ok")]["tokens"], rows[("claude", "no-cost")]["tokens"])
        self.assertTrue(rows[("claude", "missing-result")]["usage_lower_bound"])
        self.assertEqual(rows[("claude", "exit")]["usage"]["output"], 1)
        # A proposer or judge call is weighted as runtime weights it with the base model's weights.
        judge = calls / "judge"
        unpriced = {
            key: value for key, value in self.student("codex").items() if key not in run.PRICES
        }
        runtime.codex_call(unpriced, "judge it", judge, workspace, role="judge", sandbox=False)
        self.same_as_runtime(judge, profile=CODEX)

    @needs_runner
    def test_a_claude_code_proposal_written_by_the_runtime_reads_back_as_it_was_recorded(self):
        workspace = self.root / "run" / "workspace"
        (workspace / "src").mkdir(parents=True)
        write_json(workspace / "context.json", {"iteration": 2})
        memory, answers = self.root / "memory", self.root / "answers"
        answers.mkdir()
        model = self.student("claude", "--fake-mode=subagent", model="claude-opus-5-5")
        model.pop("shell", None)
        folder = self.harness / "proposal-001"
        access = runtime.Access(read=(memory, answers), write=(), network=True)
        runtime.claude_call(model, "ultracode\nwrite a harness", folder, workspace, role="proposer",
                            access=access, deny_read=[self.root / "run" / "judge"],
                            ultracode=True)  # fmt: skip
        row = self.same_as_runtime(folder)
        self.assertEqual((row["backend"], row["status"]), ("claude", "ok"))
        row = self.row("proposer")
        self.assertEqual(
            (row["backend"], row["sandbox"], row["network"]), ("claude", "claude", True)
        )
        detail = ledger.call_detail(row)
        self.assertEqual(detail["settings"]["ultracode"], True)
        self.assertIn(str((self.root / "run" / "judge").resolve()), detail["access"]["hidden"])
        self.assertIn(str(memory.resolve()), detail["access"]["read_only"])
        self.assertNotIn(str(workspace.resolve()), detail["access"]["write"])
        parsed = ledger.parse_stream(folder / "stdout.jsonl", "claude")
        self.assertTrue(any(e.get("sub_agent") for e in parsed["entries"]))

    @needs_runner
    def test_two_students_in_parallel_use_what_the_episode_says(self):
        source = write(
            self.root / "src" / "harness.py",
            "import threading\n"
            "def solve(problem, llm):\n"
            "    out = {}\n"
            "    def ask(name, effort):\n"
            "        out[name] = llm(problem, model=name, effort=effort)\n"
            "    threads = [threading.Thread(target=ask, args=(llm.models[0], 'low')),\n"
            "               threading.Thread(target=ask, args=(llm.models[1], None))]\n"
            "    [thread.start() for thread in threads]\n"
            "    [thread.join() for thread in threads]\n"
            "    return out[llm.models[0]] + out[llm.models[1]]\n",
        )
        students = [
            self.student("codex", "--fake-reasoning"),
            self.student("claude", "--fake-no-cost"),
        ]
        limits = {"max_calls": 4, "problem_timeout_seconds": 60, "max_parallel_calls": 2}
        result = runtime.run_harness(source, "Prove 1 + 1 = 2.", students, limits, self.solver,
                                     sandbox_root=self.root / "sandbox", sandbox=False)  # fmt: skip
        self.assertEqual((result["status"], result["calls"]), ("ok", 2))
        rows = {row["model"]: row for row in self.rows("student")}
        self.assertEqual(sorted(rows), ["claude-fable-5-1", "gpt-6-astra"])
        self.assertEqual(
            (rows["gpt-6-astra"]["effort"], rows["gpt-6-astra"]["student"]), ("low", 1)
        )
        self.assertEqual(
            (rows["claude-fable-5-1"]["effort"], rows["claude-fable-5-1"]["student"]), ("max", 2)
        )
        weights = ledger.solver_weights(self.solver)
        tokens, models = ledger.evaluation_tokens(result, weights)
        for row in rows.values():
            self.same_as_runtime(Path(row["path"]))
            self.assertEqual(row["tokens"], models[row["model"]])
        self.assertAlmostEqual(
            sum(row["tokens"]["weighted"] for row in rows.values()), tokens["weighted"], places=3
        )

    @needs_runner
    def test_a_cli_that_reports_an_error_and_exits_1_still_shows_what_it_used(self):
        events = claude_events(result="error_during_execution")
        script = write(
            self.root / "cli.py",
            f"import sys\nsys.stdin.read()\nprint({lines(events)!r}, end='')\nsys.exit(1)\n",
        )
        model = dict(CLAUDE, command=[sys.executable, "-B", str(script)], model="claude-x")
        call = self.solver / "call-001"
        (self.root / "workspace").mkdir()
        with self.assertRaises(runtime.InfrastructureError):
            runtime.claude_call(model, "prove it", call, self.root / "workspace")
        self.assertFalse((call / "usage.json").exists())  # What runtime leaves out.
        row = self.row("student")
        self.assertEqual((row["status"], self.tokens(row)), ("error", (31250, 5600)))
        self.assertEqual(
            (row["tokens"]["weighted"], row["turns"], row["usage_partial"]),
            (CLAUDE_WEIGHTED, 2, True),
        )
        self.assertEqual(row["provider"], "Anthropic")
        self.same_as_runtime(call)

    @needs_runner
    def test_a_call_cancelled_with_its_episode_is_interrupted_and_counted(self):
        """The evaluation is cancelled (another one failed, or Stop): the episode kills the call it
        has in flight, and the call's error.json says it was cancelled."""
        source = write(
            self.root / "src" / "harness.py", "def solve(problem, llm):\n    return llm(problem)\n"
        )
        record = self.root / "record"
        record.mkdir()
        student = self.student("claude", "--fake-mode=hang", f"--fake-record={record}")
        cancel, result = threading.Event(), {}

        def episode_run():
            result.update(runtime.run_harness(source, "prove it", [student], {"max_calls": 0},
                                              self.solver, sandbox_root=self.root / "sandbox",
                                              sandbox=False, cancel_event=cancel))  # fmt: skip

        thread = threading.Thread(target=episode_run)
        thread.start()
        deadline = time.time() + 60
        while time.time() < deadline and not any(record.iterdir()):
            time.sleep(0.05)
        time.sleep(0.3)  # The stand-in has printed its first request.
        cancel.set()
        thread.join(60)
        self.assertEqual(
            (result.get("status"), result.get("error")),
            ("infrastructure_error", "Evaluation cancelled"),
        )
        call = self.solver / "call-001"
        self.assertEqual(
            json.loads((call / "error.json").read_text())["error"], "Evaluation cancelled"
        )
        row = self.row("student")
        self.assertEqual(
            (row["status"], row["usage_partial"], row["usage_lower_bound"]),
            ("interrupted", True, True),
        )
        self.assertEqual(self.tokens(row), (2400, 1))
        self.assertIn("cancelled", " ".join(ledger.call_detail(row)["notes"]))
        self.same_as_runtime(call)

    @needs_runner
    def test_the_defaults_are_run_pys(self):
        self.assertEqual(
            {k: tuple(v) for k, v in ledger.DEFAULT_PRICES.items()}, run.DEFAULT_PRICES
        )
        self.assertEqual(ledger.DEFAULT_MODELS, run.DEFAULT_MODELS)
        self.assertEqual(ledger.PRICE_KEYS, run.PRICES)
        self.assertEqual(
            ledger.PRICE_NAMES, tuple(key.removeprefix("price_") for key in run.PRICES)
        )


if __name__ == "__main__":
    unittest.main()
