"""Passive real-CLI accounting, with local event/rollout fixtures only."""

import json
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path

import cli_observer
import runtime
import tokenprofile


MODEL = {"model": "gpt-6.1-sol", "backend": "codex", "effort": "max",
         "price_input": 2, "price_cached_input": .1, "price_cache_write": 2.5,
         "price_output": 10}


def raw(inp, out=0, cached=0, reasoning=0):
    return {"input_tokens": inp, "cached_input_tokens": cached,
            "cache_write_input_tokens": 0, "output_tokens": out,
            "reasoning_output_tokens": reasoning}


class ObserverTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mh-cli-observer-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.solver = self.root / "solver"
        self.solver.mkdir()
        self.start = time.time() - 20
        self.paths = {}

    def line(self, kind, payload, at=None):
        at = self.start + 1 if at is None else at
        return {"timestamp": datetime.fromtimestamp(at, timezone.utc).isoformat(),
                "type": kind, "payload": payload}

    def session(self, thread, parent=None, at=None):
        path = self.home / "sessions" / time.strftime("%Y/%m/%d", time.localtime(self.start))
        path.mkdir(parents=True, exist_ok=True)
        path /= f"rollout-fixture-{thread}.jsonl"
        meta = {"id": thread, "parent_thread_id": parent}
        path.write_text(json.dumps(self.line("session_meta", meta, at)) + "\n")
        self.paths[thread] = path
        return path

    def append(self, thread, *rows):
        with self.paths[thread].open("a") as stream:
            for row in rows:
                stream.write(json.dumps(row) + "\n")

    def request(self, thread, response, usage, at=None, turn="turn", compact=False):
        rows = [self.line("token_usage_record", {"thread_id": thread, "root_turn_id": turn,
                "turn_id": turn, "response_id": response, "usage": usage}, at)]
        if compact:
            rows.append(self.line("compacted", {"compaction_response_id": response}, at))
        self.append(thread, *rows)

    def snapshot(self, thread, usage, at=None):
        self.append(thread, self.line("event_msg", {"type": "token_count", "info": {
            "total_token_usage": usage}}, at))

    def completed(self, thread):
        self.append(thread, self.line("event_msg", {"type": "task_complete", "turn_id": "turn"}))

    def observer(self, number=1, started=None, updates=None, transport=None):
        folder = self.solver / f"call-{number:03d}"
        folder.mkdir()
        runtime.write_json(folder / "request.json", {"backend": "codex", "model": MODEL})
        observer = cli_observer.Observer(folder, MODEL, self.home,
            self.start if started is None else started,
            on_usage=updates.append if updates is not None else None, transport=transport)
        self.addCleanup(lambda: observer._stream.close())
        return observer

    def exec_start(self, observer, thread):
        observer.feed({"type": "thread.started", "thread_id": thread})
        observer.feed({"type": "turn.started"})

    def exec_end(self, observer, usage):
        observer.feed({"type": "item.completed", "item": {
            "type": "agent_message", "text": "Complete proof."}})
        observer.feed({"type": "turn.completed", "usage": usage})

    def test_provider_environment_never_enters_observer_records(self):
        self.session("root")
        self.request("root", "response", raw(100, 30))
        observer = cli_observer.Observer(self.solver / "call-001",
            {**MODEL, "env": {"CUSTOM_PROVIDER_AUTH": "private-credential-sentinel"}},
            self.home, self.start)
        self.exec_start(observer, "root")
        self.exec_end(observer, raw(100, 30))
        self.assertFalse(observer.finish()["partial"])
        request = json.loads((observer.directory / "threads/root/request.json").read_text())
        self.assertNotIn("env", request["model"])
        for path in observer.directory.rglob("*"):
            if path.is_file():
                self.assertNotIn("private-credential-sentinel", path.read_text())

    def rpc(self, observer, method, **params):
        observer.feed({"method": method, "params": params}, "app-server")

    def rpc_start(self, observer, thread, identifier):
        observer.register_request({"id": identifier, "method": "thread/start", "params": {}})
        observer.feed({"id": identifier, "result": {"thread": {"id": thread}}}, "app-server")
        self.rpc(observer, "turn/started", threadId=thread, turn={"id": "turn"})

    def rpc_end(self, observer, thread):
        self.rpc(observer, "turn/completed", threadId=thread,
                 turn={"id": "turn", "status": "completed", "items": []})

    def profile(self, usages):
        tokens = runtime.empty_tokens()
        for usage in usages:
            runtime.add_tokens(tokens, runtime.tokens_block(usage, MODEL))
        runtime.write_json(self.solver / "result.json", {"status": "ok", "tokens": tokens})
        runtime.write_json(self.solver / "state.json", {"status": "done",
            "tokens_weighted": tokens["weighted"], "calls": []})
        return tokenprofile.build(self.solver, codex_home=self.home)

    def test_exec_counts_inclusive_categories_and_compaction_separately(self):
        self.session("main")
        self.request("main", "ordinary", raw(100, 10, 40, 4))
        self.request("main", "summary", raw(20, 2), compact=True)
        updates = []
        observer = self.observer(updates=updates)
        self.exec_start(observer, "main")
        self.exec_end(observer, raw(100, 10, 40, 4))
        usage = observer.finish()
        self.assertFalse(usage["partial"])
        self.assertEqual(usage["input"], 100)
        self.assertEqual(usage["output"], 10)
        self.assertEqual(updates[-1], usage)
        profile = self.profile([usage])
        self.assertTrue(profile["summary"]["complete"])
        self.assertFalse(profile["summary"]["usage_may_be_missing"])
        self.assertEqual(profile["summary"]["weighted_counted"], 112)
        self.assertEqual(profile["summary"]["weighted_all"], 142)
        self.assertEqual((observer.directory / "response.txt").read_text(), "Complete proof.")

    def app_server_usage(self, observer, thread, total, last):
        self.rpc(observer, "thread/tokenUsage/updated", threadId=thread, turnId="turn",
                 tokenUsage={"total": cli_observer.camel(total), "last": cli_observer.camel(last)})

    def test_a_compaction_codex_counts_live_is_certified_and_counted(self):
        # Codex of a provider of its own (an API route, 2026-10-16) compacts with an ordinary
        # request and counts it in the thread's live total, which the login's Codex leaves out:
        # the persisted requests, the compaction one included, cover that total exactly.
        self.session("main")
        observer = self.observer(transport="app-server")
        self.rpc_start(observer, "main", 1)
        self.request("main", "ordinary", raw(100, 10, 40, 4))
        self.app_server_usage(observer, "main", raw(100, 10, 40, 4), raw(100, 10, 40, 4))
        self.request("main", "summary", raw(20, 2), compact=True)
        self.app_server_usage(observer, "main", raw(120, 12, 40, 4), raw(20, 2))
        self.completed("main")
        self.rpc_end(observer, "main")
        usage = observer.finish()
        self.assertFalse(usage["partial"])
        self.assertEqual((usage["input"], usage["output"]), (120, 12))
        profile = self.profile([usage])
        self.assertFalse(profile["summary"]["usage_may_be_missing"])
        self.assertTrue(profile["summary"]["reported_usage_reconciled"])
        self.assertEqual(profile["summary"]["weighted_counted"], 142)  # the compaction counted
        self.assertEqual(profile["summary"]["weighted_all"], 142)  # and not twice

    def test_a_live_total_above_its_requests_and_compactions_stays_uncertain(self):
        self.session("main")
        observer = self.observer(transport="app-server")
        self.rpc_start(observer, "main", 1)
        self.request("main", "ordinary", raw(100, 10, 40, 4))
        self.request("main", "summary", raw(20, 2), compact=True)
        self.app_server_usage(observer, "main", raw(130, 12, 40, 4), raw(130, 12, 40, 4))
        self.completed("main")
        self.rpc_end(observer, "main")
        usage = observer.finish()
        self.assertTrue(usage["partial"])
        self.assertIn("main: live usage exceeds persisted request coverage", observer.errors)

    def test_a_fork_meters_from_the_total_codex_replays_for_it(self):
        # thread/fork: Codex reports the parent's lifetime total for the new thread at once, on
        # the parent's turn: where the fork starts, not what it spent (review of e3a7b10).
        self.session("child")
        observer = self.observer(transport="app-server")
        observer.register_request({"id": 1, "method": "thread/fork", "params": {"threadId": "parent"}})
        observer.feed({"id": 1, "result": {"thread": {"id": "child"}}}, "app-server")
        self.rpc(observer, "thread/tokenUsage/updated", threadId="child", turnId="old",
                 tokenUsage={"total": cli_observer.camel(raw(1000, 100, 300)),
                             "last": cli_observer.camel(raw(1000, 100, 300))})
        self.rpc(observer, "turn/started", threadId="child", turn={"id": "turn"})
        self.request("child", "new", raw(200, 20, 100))
        self.app_server_usage(observer, "child", raw(1200, 120, 400), raw(200, 20, 100))
        self.completed("child")
        self.rpc_end(observer, "child")
        usage = observer.finish()
        self.assertFalse(usage["partial"], observer.errors)
        self.assertEqual((usage["input"], usage["output"], usage["cached"]), (200, 20, 100))

    def test_a_child_thread_without_a_request_of_its_own_is_a_certain_zero(self):
        # Its process did model work on another thread; this one never made a request (Codex
        # writes a thread's session file before its first): nothing to cover, not an uncertainty.
        self.session("main")
        observer = self.observer(transport="app-server")
        self.rpc_start(observer, "main", 1)
        observer.register_request({"id": 2, "method": "turn/start", "params": {"threadId": "main"}})
        observer.feed({"id": 2, "result": {"turn": {"id": "turn"}}}, "app-server")
        self.request("main", "r", raw(100, 10))
        self.app_server_usage(observer, "main", raw(100, 10), raw(100, 10))
        self.rpc(observer, "thread/started", thread={"id": "helper", "parentThreadId": "main"})
        self.completed("main")
        self.rpc_end(observer, "main")
        usage = observer.finish()
        self.assertFalse(usage["partial"], observer.errors)
        self.assertEqual(usage["input"], 100)

    def test_a_pause_stop_that_loses_the_last_report_after_a_compaction_is_a_stop_effect(self):
        # API route: requests A, compaction C (counted live), then B persisted but its live
        # report lost to the pause's stop. The persisted requests are the count.
        self.session("main")
        observer = self.observer(transport="app-server")
        self.rpc_start(observer, "main", 1)
        self.request("main", "a", raw(100, 10))
        self.app_server_usage(observer, "main", raw(100, 10), raw(100, 10))
        self.request("main", "c", raw(80, 8), compact=True)
        self.app_server_usage(observer, "main", raw(180, 18), raw(80, 8))
        self.request("main", "b", raw(50, 5))
        observer.stopping({"kind": "user", "detail": "you paused the run",
                           "at": datetime.now(timezone.utc).isoformat()})
        usage = observer.finish(returncode=-9)
        self.assertFalse(usage["partial"], observer.errors)
        self.assertEqual((usage["input"], usage["output"]), (230, 23))
        # without a pause the same gap stays uncertain
        other = self.root / "other"
        other.mkdir()

    def test_resume_excludes_prior_lifetime_and_replayed_totals(self):
        self.session("main", at=self.start - 50)
        self.request("main", "old", raw(1000, 100, 300), at=self.start - 40)
        self.snapshot("main", raw(1000, 100, 300), at=self.start - 30)
        observer = self.observer()
        observer.register_resume("main")
        observer.register_request({"id": 1, "method": "thread/resume",
                                   "params": {"threadId": "main"}})
        observer.feed({"id": 1, "result": {"thread": {"id": "main"}}}, "app-server")
        self.rpc(observer, "thread/tokenUsage/updated", threadId="main", turnId="old",
                 tokenUsage={"total": cli_observer.camel(raw(1000, 100, 300)),
                             "last": cli_observer.camel(raw(1000, 100, 300))})
        self.rpc(observer, "turn/started", threadId="main", turn={"id": "turn"})
        self.request("main", "new", raw(200, 20, 100))
        self.rpc(observer, "thread/tokenUsage/updated", threadId="main", turnId="turn",
                 tokenUsage={"total": cli_observer.camel(raw(1200, 120, 400)),
                             "last": cli_observer.camel(raw(200, 20, 100))})
        self.rpc_end(observer, "main")
        usage = observer.finish()
        self.assertFalse(usage["partial"])
        self.assertEqual((usage["input"], usage["output"], usage["cached"]), (200, 20, 100))
        profile = self.profile([usage])
        self.assertEqual(profile["totals"]["requests"], 1)
        self.assertEqual(profile["totals"]["weighted_all"], 205)

    def test_multiple_roots_and_unnotified_descendant_have_full_profiles(self):
        for thread, parent in (("main", None), ("second", None), ("child", "main")):
            self.session(thread, parent)
            self.request(thread, f"r-{thread}", raw(100, 10))
            self.request(thread, f"c-{thread}", raw(20, 2), compact=True)
            self.completed(thread)
        observer = self.observer()
        self.rpc_start(observer, "main", 1)
        self.rpc_start(observer, "second", 2)
        self.rpc_end(observer, "main")
        self.rpc_end(observer, "second")
        usage = observer.finish()
        self.assertEqual(usage["input"], 300)
        self.assertFalse(usage["partial"])
        profile = self.profile([usage])
        self.assertTrue(profile["summary"]["complete"])
        self.assertTrue(profile["summary"]["reported_usage_reconciled"])
        self.assertEqual(profile["totals"]["weighted_all"], 540)
        self.assertEqual(profile["totals"]["compactions"], 3)

    def test_missing_last_notification_recovers_usage_but_failure_is_partial(self):
        self.session("main")
        self.request("main", "response", raw(100, 10))
        observer = self.observer()
        self.exec_start(observer, "main")
        usage = observer.finish(returncode=1)
        self.assertEqual(usage["input"], 100)
        self.assertTrue(usage["partial"])
        self.assertTrue(self.profile([usage])["summary"]["usage_may_be_missing"])

    def test_zero_usage_cannot_certify_success_or_trust_candidate_usage(self):
        observer = self.observer(transport="exec")  # every exec process asks for model work
        runtime.write_json(observer.directory / "usage.json", [raw(900000)])
        usage = observer.finish()
        self.assertEqual(usage["input"], 0)
        self.assertTrue(usage["partial"])
        self.assertTrue(self.profile([usage])["summary"]["usage_may_be_missing"])

    def test_process_without_model_work_is_a_certain_zero(self):
        # A reopened thread (the seed's lost-completion path): resume, read, close. No
        # turn/start, turn/steer or thread/compact/start, a clean exit: zero is certain.
        self.session("main", at=self.start - 50)
        self.request("main", "old", raw(1000, 100), at=self.start - 40)
        self.snapshot("main", raw(1000, 100), at=self.start - 30)
        observer = self.observer(transport="app-server")
        runtime.write_json(observer.directory / "usage.json", [raw(900000)])
        observer.register_request({"id": 1, "method": "thread/resume", "params": {"threadId": "main"}})
        observer.feed({"id": 1, "result": {"thread": {"id": "main"}}}, "app-server")
        # Codex repeats the restored total on resume; it is a baseline, not new spending.
        self.rpc(observer, "thread/tokenUsage/updated", threadId="main", turnId="old",
                 tokenUsage={"total": cli_observer.camel(raw(1000, 100)),
                             "last": cli_observer.camel(raw(1000, 100))})
        observer.register_request({"id": 2, "method": "thread/read", "params": {"threadId": "main"}})
        observer.feed({"id": 2, "result": {"thread": {"id": "main"}}}, "app-server")
        usage = observer.finish(returncode=0)
        self.assertEqual((usage["input"], usage["partial"]), (0, False))
        report = json.loads((observer.directory / "observer.json").read_text())
        self.assertEqual((report["partial"], report["model_work"], report["errors"]),
                         (False, False, []))
        self.assertFalse((observer.directory / "error.json").exists())
        summary = self.profile([usage])["summary"]
        self.assertFalse(summary["usage_may_be_missing"], summary)
        # A model-work request without paid usage stays uncertain.
        for number, method in enumerate(("turn/start", "turn/steer", "thread/compact/start"), 2):
            with self.subTest(method=method):
                other = self.observer(number=number, transport="app-server")
                other.register_request({"id": 1, "method": "thread/resume",
                                        "params": {"threadId": "main"}})
                other.feed({"id": 1, "result": {"thread": {"id": "main"}}}, "app-server")
                other.register_request({"id": 2, "method": method,
                                        "params": {"threadId": "main"}})
                other.feed({"id": 2, "result": {}}, "app-server")
                self.assertTrue(other.finish()["partial"])
                errors = json.loads((other.directory / "observer.json").read_text())["errors"]
                self.assertEqual(errors, ["No observed paid model usage; cannot certify a "
                                          "zero-cost success"])
        # So does a turn Codex started by itself (an active goal continues) without a request.
        auto = self.observer(number=5, transport="app-server")
        auto.register_request({"id": 1, "method": "thread/resume", "params": {"threadId": "main"}})
        auto.feed({"id": 1, "result": {"thread": {"id": "main"}}}, "app-server")
        self.rpc(auto, "turn/started", threadId="main", turn={"id": "auto-turn"})
        self.rpc(auto, "turn/completed", threadId="main",
                 turn={"id": "auto-turn", "status": "completed", "items": []})
        self.assertTrue(auto.finish()["partial"])
        self.assertTrue(json.loads((auto.directory / "observer.json").read_text())["model_work"])

    def test_retry_notice_is_a_note_and_the_rollout_still_decides(self):
        self.session("main")
        self.request("main", "response", raw(100, 10))
        self.completed("main")
        observer = self.observer(transport="app-server")
        self.rpc_start(observer, "main", 1)
        self.rpc(observer, "error", threadId="main", turnId="turn", willRetry=True,
                 error={"message": "Reconnecting... 1/5", "codexErrorInfo": None})
        self.rpc_end(observer, "main")
        usage = observer.finish()
        self.assertEqual((usage["input"], usage["partial"]), (100, False))
        report = json.loads((observer.directory / "observer.json").read_text())
        self.assertEqual(report["retries"], ["main: Reconnecting... 1/5"])
        self.assertEqual(json.loads((observer.directory / "warnings.json").read_text()),
                         {"retries": ["main: Reconnecting... 1/5"]})
        self.assertFalse(self.profile([usage])["summary"]["usage_may_be_missing"])

    STREAM = ("stream disconnected before completion: An error occurred while processing your "
              "request.")

    def give_up(self, observer, thread="main", info="other", saved="other", saved_too=True):
        """What Codex 0.160.0 sends when it gives up on a stream (runs/cost-opt-20261013,
        problem_19 c2, call-001): reconnect notices, a fallback warning, the goal blocked,
        systemError, the error with willRetry false, the rollout's failed task_complete (its
        codex_error_info `saved`, in snake case) and the failed turn."""
        for number in range(1, 6):
            self.rpc(observer, "error", threadId=thread, turnId="turn", willRetry=True, error={
                "message": f"Reconnecting... {number}/5",
                "codexErrorInfo": {"responseStreamDisconnected": {"httpStatusCode": None}}})
        self.rpc(observer, "warning", threadId=thread,
                 message="Falling back from WebSockets to HTTPS transport.")
        self.rpc(observer, "thread/goal/updated", threadId=thread, turnId="turn",
                 goal={"threadId": thread, "status": "blocked"})
        self.rpc(observer, "thread/status/changed", threadId=thread, status={"type": "systemError"})
        error = {"message": self.STREAM, "codexErrorInfo": info, "additionalDetails": None}
        self.rpc(observer, "error", threadId=thread, turnId="turn", willRetry=False, error=error)
        if saved_too:
            self.append(thread, self.line("event_msg", {
                "type": "task_complete", "turn_id": "turn", "last_agent_message": None,
                "error": {"message": self.STREAM, "codex_error_info": saved}}))
        self.rpc(observer, "turn/completed", threadId=thread, turn={
            "id": "turn", "status": "failed", "error": error, "items": []})

    def test_turn_codex_gave_up_on_for_a_transient_provider_error_is_certified(self):
        # The legacy rule (goal.classify): not the usage limit and not a permanent error. The
        # rollout covers every response reported live; only the failed request may be missing.
        self.session("main")
        self.append("main", self.line("event_msg", {"type": "task_started", "turn_id": "turn"}))
        self.request("main", "response", raw(100, 10))
        observer = self.observer(transport="app-server")
        self.rpc_start(observer, "main", 1)
        self.rpc(observer, "thread/tokenUsage/updated", threadId="main", turnId="turn",
                 tokenUsage={"total": cli_observer.camel(raw(100, 10)),
                             "last": cli_observer.camel(raw(100, 10))})
        self.give_up(observer)
        usage = observer.finish()
        self.assertEqual((usage["input"], usage["partial"]), (100, False))
        report = json.loads((observer.directory / "observer.json").read_text())
        self.assertEqual(report["errors"], [])
        self.assertEqual([(f["thread"], f["turn"], f["message"]) for f in report["provider_failures"]],
                         [("main", "turn", self.STREAM)])
        self.assertTrue(report["provider_failures"][0]["at"].endswith("+00:00"))
        self.assertEqual(set(report["provider_effects"]), {
            "App-server reported an error; unacknowledged usage may be missing",
            "main: turn did not complete successfully",
            "main: rollout reports a failed or interrupted turn",
            "main: no completed turn observed for its paid requests"})
        self.assertEqual(len(report["retries"]), 5)
        self.assertNotIn("stopped_by_pause", report)
        self.assertFalse((observer.directory / "error.json").exists())
        found = self.profile([usage])
        summary = found["summary"]
        # The YAML's measurement_valid holds: ok, complete, reconciled, not usage_may_be_missing.
        self.assertTrue(summary["ok"] and summary["complete"] and summary["reported_usage_reconciled"])
        self.assertFalse(summary["usage_may_be_missing"], found["accounting"])
        self.assertEqual((summary["provider_failed_turns"], summary["retries"],
                          summary["pause_stopped_calls"]), (1, 5, 0))
        page = tokenprofile.digest(found, "x")
        self.assertIn("Turns Codex gave up on for a transient provider error: call-001: main/turn. "
                      "Each call accounts for every response recorded up to the failure, but the "
                      "failed request in flight may be unrecorded", page)
        self.assertIn("Codex retried a request by itself 5 time(s)", page)
        # The round table shows them per run: visible, not invalid.
        table = tokenprofile.aggregate([("problem/solver-001", found)])
        self.assertEqual({key: table["runs"][0][key] for key in (
            "pause_stopped_calls", "provider_failed_turns", "retries")},
            {"pause_stopped_calls": 0, "provider_failed_turns": 1, "retries": 5})
        page = tokenprofile.aggregate_digest(table, "round 1")
        self.assertIn("| pause-stopped / provider-failed / retries |", page)
        row = next(line for line in page.splitlines() if line.startswith("| problem/solver-001 |"))
        self.assertTrue(row.endswith("| 0 / 1 / 5 |"), row)

    def test_a_failed_turn_still_fails_unless_transient_and_covered(self):
        cases = {
            "permanent": ("main: turn did not complete successfully",
                          {"info": "badRequest", "saved": "bad_request"}),
            "permanent in the rollout only": ("main: rollout reports a failed or interrupted turn",
                                              {"saved": "context_window_exceeded"}),
            "the usage limit, outside a pause": (  # recognised by its code, as goal.classify does
                "main: the account refused the request (stream disconnected before completion: An "
                "error occurred while processing your request.)",
                {"info": "usageLimitExceeded", "saved": "usage_limit_exceeded"}),
            "live usage above the rollout": ("main: live usage exceeds persisted request coverage",
                                             {}),
            "no rollout": ("main: no request-level rollout coverage", {"saved_too": False}),
            "the harness interrupted it": ("main: the harness interrupted a turn", {}),
            "an error, but no failed turn": (
                "App-server reported an error; unacknowledged usage may be missing", {}),
            "an RPC error as well": ("App-server returned an RPC error", {}),
        }
        for number, (case, (error, options)) in enumerate(cases.items(), 1):
            with self.subTest(case=case):
                self.home = self.root / f"home-{number}"  # a fresh session file per case
                if case != "no rollout":
                    self.session("main")
                    self.request("main", f"response-{number}", raw(100, 10))
                observer = self.observer(number=number, transport="app-server")
                self.rpc_start(observer, "main", 1)
                if case == "live usage above the rollout":
                    self.rpc(observer, "thread/tokenUsage/updated", threadId="main", turnId="turn",
                             tokenUsage={"total": cli_observer.camel(raw(300, 30)),
                                         "last": cli_observer.camel(raw(200, 20))})
                if case == "the harness interrupted it":
                    observer.register_request({"id": 2, "method": "turn/interrupt",
                        "params": {"threadId": "main", "turnId": "turn"}})
                    observer.feed({"id": 2, "result": {}}, "app-server")
                if case == "an RPC error as well":
                    observer.register_request({"id": 2, "method": "thread/goal/set",
                                               "params": {"threadId": "main"}})
                    observer.feed({"id": 2, "error": {"code": -32600, "message": "bad"}},
                                  "app-server")
                if case == "an error, but no failed turn":
                    self.rpc(observer, "error", threadId="main", turnId="turn", willRetry=False,
                             error={"message": self.STREAM, "codexErrorInfo": "other"})
                    self.completed("main")
                    self.rpc_end(observer, "main")
                else:
                    self.give_up(observer, **options)
                usage = observer.finish()
                self.assertTrue(usage["partial"])
                report = json.loads((observer.directory / "observer.json").read_text())
                self.assertIn(error, report["errors"])
                if case.startswith("permanent") or case.startswith("the usage limit"):
                    self.assertEqual(report["provider_failures"], [])

    def test_exec_turn_failed_for_a_transient_provider_error_and_its_exit_code_are_certified(self):
        # Codex 0.160.0 exec (a judge call in runs/cost-opt): reconnect notices, the error, the
        # failed turn, exit code 1. Its rollout names the turn and how it failed.
        message = "workspace routing discovery timed out"
        for number, (code, saved, certified) in enumerate((
                (1, "other", True), (2, "other", False),
                (1, "context_window_exceeded", False)), 1):
            with self.subTest(code=code, saved=saved):
                self.home = self.root / f"home-{number}"
                self.session("main")
                self.append("main", self.line("event_msg", {"type": "task_started",
                                                            "turn_id": "turn-1"}))
                self.request("main", f"response-{number}", raw(100, 10), turn="turn-1")
                self.append("main", self.line("event_msg", {
                    "type": "task_complete", "turn_id": "turn-1",
                    "error": {"message": message, "codex_error_info": saved}}))
                observer = self.observer(number=number, transport="exec")
                self.exec_start(observer, "main")
                observer.feed({"type": "error", "message": f"Reconnecting... 5/5 ({message})"})
                observer.feed({"type": "error", "message": message})
                observer.feed({"type": "turn.failed", "error": {"message": message}})
                usage = observer.finish(returncode=code)
                self.assertEqual((usage["input"], usage["partial"]), (100, not certified))
                report = json.loads((observer.directory / "observer.json").read_text())
                if certified:
                    # One turn: exec names none, the rollout's id stands for it.
                    self.assertEqual([(f["thread"], f["turn"]) for f in report["provider_failures"]],
                                     [("main", "turn-1")])
                    self.assertIn("CLI exited with code 1; server usage may be unreported",
                                  report["provider_effects"])
                    summary = self.profile([usage])["summary"]
                    self.assertFalse(summary["usage_may_be_missing"])
                    self.assertEqual(summary["provider_failed_turns"], 1)
                elif code != 1:
                    self.assertIn(f"CLI exited with code {code}; server usage may be unreported",
                                  report["errors"])
                else:
                    self.assertIn("main: rollout reports a failed or interrupted turn",
                                  report["errors"])

    def test_exec_reconnect_notice_is_a_note(self):
        self.session("main")
        self.request("main", "response", raw(100, 10))
        observer = self.observer(transport="exec")
        self.exec_start(observer, "main")
        observer.feed({"type": "error", "message": "Reconnecting... 1/5 (stream disconnected)"})
        self.exec_end(observer, raw(100, 10))
        usage = observer.finish()
        self.assertEqual((usage["input"], usage["partial"]), (100, False))
        report = json.loads((observer.directory / "observer.json").read_text())
        self.assertEqual(report["retries"], ["exec: Reconnecting... 1/5 (stream disconnected)"])
        # Any other error event still makes the call uncertain.
        other = self.observer(number=2, transport="exec")
        self.exec_start(other, "main")
        other.feed({"type": "error", "message": "stream disconnected before completion"})
        self.exec_end(other, raw(100, 10))
        self.assertTrue(other.finish()["partial"])

    def pause(self, offset=0):
        at = datetime.fromtimestamp(time.time() + offset, timezone.utc)
        return {"kind": "user", "detail": "you paused the run",
                "at": at.isoformat(timespec="seconds")}

    def test_pause_stop_explains_only_what_it_cut_short(self):
        self.session("main")
        self.request("main", "response", raw(100, 10, 20, 4))
        self.append("main", self.line("event_msg", {"type": "task_started", "turn_id": "turn"}))
        observer = self.observer(transport="app-server")
        self.rpc_start(observer, "main", 1)
        observer.register_request({"id": 2, "method": "thread/goal/set",
                                   "params": {"threadId": "main"}})  # not model work
        # A turn/start in flight at the stop is as uncertain as a turn in flight.
        observer.register_request({"id": 3, "method": "turn/start",
                                   "params": {"threadId": "main"}})
        pause = self.pause()
        observer.stopping(pause)
        usage = observer.finish(returncode=-9)
        self.assertEqual((usage["input"], usage["partial"]), (100, False))
        report = json.loads((observer.directory / "observer.json").read_text())
        self.assertEqual(report["errors"], [])
        self.assertEqual({key: report["stopped_by_pause"][key] for key in pause}, pause)
        self.assertEqual(set(report["stop_effects"]), {
            "CLI exited with code -9; server usage may be unreported",
            "main: unfinished turn may have unreported usage",
            "main: no completed turn observed for its paid requests",
            "CLI ended with an unanswered model-work request"})
        self.assertEqual(report["threads"][0]["response_ids"], ["response"])
        self.assertFalse((observer.directory / "error.json").exists())
        found = self.profile([usage])
        summary = found["summary"]
        self.assertFalse(summary["usage_may_be_missing"], summary)
        self.assertEqual(summary["pause_stopped_calls"], 1)
        self.assertTrue(summary["complete"] and summary["reported_usage_reconciled"])
        self.assertIn("Stopped by the run's pause: call-001. Each accounts for every response "
                      "recorded up to the stop, but a request in flight at the stop may be "
                      "unrecorded", tokenprofile.digest(found, "x"))

    def test_pause_stopped_call_without_rollout_coverage_still_fails(self):
        observer = self.observer(transport="app-server")
        self.rpc_start(observer, "main", 1)
        self.rpc(observer, "thread/tokenUsage/updated", threadId="main", turnId="turn",
                 tokenUsage={"total": cli_observer.camel(raw(100, 10)),
                             "last": cli_observer.camel(raw(100, 10))})
        observer.stopping(self.pause())
        usage = observer.finish(returncode=-9)
        self.assertEqual((usage["input"], usage["partial"]), (100, True))  # observed usage kept
        report = json.loads((observer.directory / "observer.json").read_text())
        self.assertIn("main: no request-level rollout coverage", report["errors"])
        self.assertEqual(report["stopped_by_pause"]["kind"], "user")
        summary = self.profile([usage])["summary"]
        self.assertTrue(summary["usage_may_be_missing"])
        self.assertEqual(summary["pause_stopped_calls"], 0)

    def test_pause_before_codex_writes_a_new_threads_session_file_is_a_certain_zero(self):
        # Codex 0.160.0 writes a new thread's session file at its first goal/set. A pause after
        # thread/start and before it (round 2 of cost-opt-top8-20261015: 02_steiner_lower-c1,
        # 15-c2, 17-c3) leaves a thread without one: the observer certifies its zero (no model
        # work, no response), and the profile must too, or the run is charged the cap.
        observer = self.observer(transport="app-server")
        observer.register_request({"id": 1, "method": "thread/start", "params": {}})
        observer.feed({"id": 1, "result": {"thread": {"id": "fresh"}}}, "app-server")
        observer.register_request({"id": 2, "method": "thread/goal/get",
                                   "params": {"threadId": "fresh"}})
        observer.feed({"id": 2, "result": {"goal": None}}, "app-server")
        observer.stopping(self.pause())
        usage = observer.finish(returncode=-9)
        path = observer.directory / "observer.json"
        report = json.loads(path.read_text())
        self.assertEqual((usage["input"], report["partial"], report["model_work"], report["errors"],
                          report["threads"][0]["response_ids"]), (0, False, False, [], []))
        found = self.profile([usage])
        (row,) = found["calls"]
        self.assertEqual((row["call"], row["source"]), ("call-001/fresh", "none"))
        self.assertEqual(found["accounting"]["uncertain_calls"], [])
        summary = found["summary"]
        self.assertTrue(summary["complete"] and summary["reported_usage_reconciled"], summary)
        self.assertFalse(summary["usage_may_be_missing"], summary)
        self.assertEqual(summary["pause_stopped_calls"], 1)
        # Model work without a session file stays uncertain, though the observer certified the
        # process; so does an observer.json that does not say (model_work None: no key).
        for model_work in (True, None):
            with self.subTest(model_work=model_work):
                changed = {**report, "model_work": model_work}
                path.write_text(json.dumps({k: v for k, v in changed.items() if v is not None}))
                found = self.profile([usage])
                self.assertEqual(found["calls"][0]["source"], "usage")
                self.assertTrue(found["summary"]["usage_may_be_missing"])
                self.assertIn("no request-level rollout coverage, including compaction",
                              found["accounting"]["uncertain_calls"][0]["reasons"])

    def test_pause_does_not_excuse_what_came_before_it_or_what_the_harness_did(self):
        cases = {
            "failure before the pause": "main: turn did not complete successfully",
            "harness interrupt": "main: the harness interrupted a turn",
            "model mismatch": "main: observed effort differs from fixed effort",
            "live above rollout": "main: live usage exceeds persisted request coverage",
            "RPC error": "App-server returned an RPC error",
        }
        for number, (case, error) in enumerate(cases.items(), 1):
            with self.subTest(case=case):
                self.session("main")
                self.request("main", f"response-{number}", raw(100, 10))
                observer = self.observer(number=number, transport="app-server")
                self.rpc_start(observer, "main", 1)
                if case == "failure before the pause":  # (a transient one is a provider failure)
                    self.rpc(observer, "turn/completed", threadId="main", turn={
                        "id": "turn", "status": "failed",
                        "error": {"message": "boom", "codexErrorInfo": "badRequest"}})
                elif case == "harness interrupt":
                    observer.register_request({"id": 2, "method": "turn/interrupt",
                        "params": {"threadId": "main", "turnId": "turn"}})
                    observer.feed({"id": 2, "result": {}}, "app-server")
                    self.rpc(observer, "turn/completed", threadId="main",
                             turn={"id": "turn", "status": "interrupted"})
                elif case == "model mismatch":
                    self.append("main", self.line("turn_context", {"model": MODEL["model"],
                                                                   "effort": "low"}))
                elif case == "live above rollout":
                    self.rpc(observer, "thread/tokenUsage/updated", threadId="main",
                             turnId="turn", tokenUsage={"total": cli_observer.camel(raw(500)),
                                                        "last": cli_observer.camel(raw(500))})
                else:
                    observer.register_request({"id": 2, "method": "thread/goal/set",
                                               "params": {"threadId": "main"}})
                    observer.feed({"id": 2, "error": {"code": -32600, "message": "bad"}},
                                  "app-server")
                # The pause began later than all of this (its "at" is to the second).
                observer.stopping(self.pause(offset=5))
                usage = observer.finish(returncode=-9)
                self.assertTrue(usage["partial"])
                report = json.loads((observer.directory / "observer.json").read_text())
                self.assertIn(error, report["errors"])

    def test_account_refusal_is_the_pause_cause_only_when_the_pause_stopped_it(self):
        limit = {"message": "You've hit your usage limit. Try again later.",
                 "codexErrorInfo": "usageLimitExceeded"}
        for number, stopped in ((1, True), (2, False)):
            with self.subTest(stopped=stopped):
                self.session("main")
                self.request("main", f"response-{number}", raw(100, 10))
                observer = self.observer(number=number, transport="app-server")
                self.rpc_start(observer, "main", 1)
                self.rpc(observer, "error", threadId="main", turnId="turn", willRetry=False,
                         error=limit)
                self.rpc(observer, "turn/completed", threadId="main",
                         turn={"id": "turn", "status": "failed", "error": limit})
                if stopped:
                    observer.stopping({**self.pause(), "kind": "usage_limit"})
                usage = observer.finish(returncode=-9 if stopped else 0)
                self.assertEqual((usage["input"], usage["partial"]), (100, not stopped))
                report = json.loads((observer.directory / "observer.json").read_text())
                refusal = "main: the account refused the request (You've hit your usage limit. " \
                          "Try again later.)"
                self.assertIn(refusal, report["stop_effects"] if stopped else report["errors"])

    def test_no_rollout_preserves_observed_counts_but_is_partial(self):
        observer = self.observer()
        self.exec_start(observer, "main")
        self.exec_end(observer, raw(100, 10))
        usage = observer.finish()
        self.assertEqual(usage["input"], 100)
        self.assertTrue(usage["partial"])

    def test_conflicting_response_replay_is_partial_and_not_double_counted(self):
        self.session("main")
        self.request("main", "response", raw(100, 10))
        self.request("main", "response", raw(100, 10))
        self.request("main", "response", raw(101, 10))
        observer = self.observer()
        self.exec_start(observer, "main")
        self.exec_end(observer, raw(100, 10))
        usage = observer.finish()
        self.assertEqual(usage["input"], 100)
        self.assertTrue(usage["partial"])

    def test_missing_resume_counter_is_uncertain_without_charging_history(self):
        self.session("main")
        self.request("main", "old", raw(1000), at=self.start - 10)
        observer = self.observer()
        observer.register_resume("main")
        self.exec_start(observer, "main")
        self.request("main", "new", raw(100))
        self.exec_end(observer, raw(1100))
        usage = observer.finish()
        self.assertTrue(usage["partial"])
        # The ambiguous lifetime snapshot does not recharge historical usage. Exact new
        # response records are retained, while the missing baseline prevents certification.
        self.assertEqual(usage["input"], 100)

    def test_resume_before_any_saved_response_has_a_certain_zero_baseline(self):
        # Codex 0.160.0 saves the session at thread/start, but its first counter (token_count)
        # with its first response: a pause before that leaves neither, so nothing was spent.
        for transport in ("app-server", "exec"):
            with self.subTest(transport=transport):
                self.home = self.root / f"home-{transport}"
                self.session("main", at=self.start - 50)
                self.append("main", self.line("event_msg", {"type": "task_started",
                                                            "turn_id": "old"}, self.start - 40))
                observer = self.observer(number=1 if transport == "exec" else 2,
                                         transport=transport)
                if transport == "exec":
                    observer.register_resume("main")  # exec resume <session>
                    self.exec_start(observer, "main")
                else:
                    observer.register_request({"id": 1, "method": "thread/resume",
                                               "params": {"threadId": "main"}})
                    observer.feed({"id": 1, "result": {"thread": {"id": "main"}}}, "app-server")
                    self.rpc(observer, "turn/started", threadId="main", turn={"id": "turn"})
                self.request("main", "first", raw(100, 10))
                self.completed("main")
                if transport == "exec":
                    self.exec_end(observer, raw(100, 10))  # exec's lifetime total
                else:
                    self.rpc(observer, "thread/tokenUsage/updated", threadId="main", turnId="turn",
                             tokenUsage={"total": cli_observer.camel(raw(100, 10)),
                                         "last": cli_observer.camel(raw(100, 10))})
                    self.rpc_end(observer, "main")
                usage = observer.finish()
                self.assertEqual((usage["input"], usage["partial"]), (100, False))
                report = json.loads((observer.directory / "observer.json").read_text())
                self.assertEqual(report["errors"], [])

    def test_pause_before_a_sub_agents_first_response_is_a_certain_zero(self):
        # The child's session file exists (session_meta, task_started) without a request.
        self.session("main")
        self.request("main", "r1", raw(100, 10))
        self.completed("main")
        self.session("child", "main")
        self.append("child", self.line("event_msg", {"type": "task_started", "turn_id": "cturn"}))
        observer = self.observer(transport="app-server")
        self.rpc_start(observer, "main", 1)
        self.rpc(observer, "thread/started", thread={"id": "child", "parentThreadId": "main"})
        self.rpc(observer, "turn/started", threadId="child", turn={"id": "cturn"})
        self.rpc_end(observer, "main")
        observer.stopping(self.pause())
        usage = observer.finish(returncode=-9)
        self.assertEqual((usage["input"], usage["partial"]), (100, False))
        found = self.profile([usage])
        summary = found["summary"]
        self.assertTrue(summary["complete"] and summary["reported_usage_reconciled"], summary)
        self.assertFalse(summary["usage_may_be_missing"], found["accounting"])
        self.assertEqual(summary["sources"], {"rollout": 2})
        self.assertEqual([row["requests"] for row in found["calls"]], [1, 0])

    def test_a_sub_agent_naming_another_model_effort_or_provider_is_an_error_at_once(self):
        model = {**MODEL, "model_provider": "openai"}
        fixed = {"model": MODEL["model"], "reasoningEffort": "max", "modelProvider": "openai"}
        cases = (
            ("thread/started", {"parentThreadId": "main", **fixed}, None),
            ("thread/started", {"parentThreadId": "main", "model": None, "reasoningEffort": None},
             None),  # unknown, never a mismatch
            ("thread/started", {"parentThreadId": "main", "reasoningEffort": "low"},
             "child: sub-agent reported reasoningEffort 'low', not the fixed 'max'"),
            ("thread/started", {"modelProvider": "other"},  # no root of this process
             "child: sub-agent reported modelProvider 'other', not the fixed 'openai'"),
            ("collabAgentToolCall", {"model": "other", "reasoningEffort": None},
             "main: sub-agent reported model 'other', not the fixed 'gpt-6.1-sol'"),
        )
        for number, (kind, fields, mismatch) in enumerate(cases, 1):
            with self.subTest(kind=kind, fields=fields):
                folder = self.solver / f"call-{number:03d}"
                observer = cli_observer.Observer(folder, model, self.home, self.start,
                                                 transport="app-server")
                self.addCleanup(observer._stream.close)
                self.rpc_start(observer, "main", 1)
                if kind == "thread/started":
                    self.rpc(observer, "thread/started", thread={"id": "child", **fields})
                else:
                    self.rpc(observer, "item/started", threadId="main", turnId="turn", item={
                        "type": "collabAgentToolCall", "id": "call", "tool": "spawnAgent",
                        "senderThreadId": "main", "receiverThreadIds": [], "agentsStates": {},
                        "status": "inProgress", **fields})
                self.assertEqual(observer.mismatch, mismatch)
                if mismatch:
                    self.assertIn(mismatch, observer.errors)

    def test_two_attempts_share_rollout_but_each_response_costs_once(self):
        self.session("main")
        self.request("main", "first", raw(100, 10))
        first = self.observer()
        self.exec_start(first, "main")
        self.exec_end(first, raw(100, 10))
        one = first.finish()
        self.snapshot("main", raw(100, 10))
        second = self.observer(number=2, started=self.start + 5)
        second.register_resume("main")
        self.exec_start(second, "main")
        self.request("main", "second", raw(200, 20), at=self.start + 6)
        self.request("main", "compact", raw(50, 5), at=self.start + 7, compact=True)
        self.exec_end(second, raw(300, 30))
        two = second.finish()
        self.assertEqual((one["input"], two["input"]), (100, 200))
        profile = self.profile([one, two])
        self.assertTrue(profile["summary"]["reported_usage_reconciled"])
        self.assertFalse(profile["summary"]["usage_may_be_missing"])
        self.assertEqual(profile["totals"]["requests"], 2)
        self.assertEqual(profile["totals"]["weighted_all"], 525)

    def test_unfinished_turn_even_with_clean_exit_is_partial(self):
        self.session("main")
        self.request("main", "response", raw(100))
        observer = self.observer()
        self.rpc_start(observer, "main", 1)
        self.assertTrue(observer.finish()["partial"])

    def test_counter_reset_after_resume_uses_only_new_requests(self):
        self.session("main", at=self.start - 50)
        self.request("main", "old", raw(1000, 100), at=self.start - 40)
        self.snapshot("main", raw(1000, 100), at=self.start - 30)
        observer = self.observer()
        observer.register_resume("main")
        self.exec_start(observer, "main")
        self.request("main", "new", raw(50, 5))
        self.exec_end(observer, raw(50, 5))
        usage = observer.finish()
        self.assertEqual(usage["input"], 50)
        self.assertFalse(usage["partial"])

    def test_child_fork_history_and_historical_child_activity_are_not_charged(self):
        self.session("main")
        self.session("child", "main")
        self.request("main", "root-request", raw(100))
        # A fork can contain parent token records. They belong solely to the parent.
        self.append("child", self.line("token_usage_record", {"thread_id": "main",
                    "response_id": "root-request", "usage": raw(100)}))
        self.request("child", "child-request", raw(20))
        self.completed("child")
        self.append("main", self.line("event_msg", {"item": {"type": "SubAgentActivity",
                    "agent_thread_id": "old-missing-child"}}, self.start - 100))
        observer = self.observer()
        self.exec_start(observer, "main")
        self.exec_end(observer, raw(100))
        usage = observer.finish()
        self.assertEqual(usage["input"], 120)
        self.assertFalse(usage["partial"])
        self.assertEqual(observer.thread_ids, {"main", "child"})

    def test_late_turn_start_response_does_not_reopen_completed_turn(self):
        self.session("main")
        self.request("main", "request", raw(100))
        observer = self.observer()
        self.rpc_start(observer, "main", 1)
        observer.register_request({"id": 2, "method": "turn/start",
                                   "params": {"threadId": "main"}})
        self.rpc_end(observer, "main")
        observer.feed({"id": 2, "result": {"turn": {"id": "turn"}}}, "app-server")
        self.assertFalse(observer.finish()["partial"])

    def test_error_and_changed_model_fail_closed_without_losing_cost(self):
        self.session("main")
        self.request("main", "request", raw(100))
        self.append("main", self.line("turn_context", {"model": "other", "effort": "low"}))
        observer = self.observer()
        self.exec_start(observer, "main")
        observer.feed({"type": "error", "message": "connection lost"})
        self.exec_end(observer, raw(100))
        usage = observer.finish()
        self.assertEqual(usage["input"], 100)
        self.assertTrue(usage["partial"])
        errors = json.loads((observer.directory / "observer.json").read_text())["errors"]
        self.assertTrue(any("model differs" in error for error in errors))

    def test_unanswered_model_request_cannot_be_certified_complete(self):
        self.session("main")
        self.request("main", "request", raw(100))
        observer = self.observer()
        self.rpc_start(observer, "main", 1)
        self.rpc_end(observer, "main")
        observer.register_request({"id": 2, "method": "turn/start",
                                   "params": {"threadId": "main"}})
        self.assertTrue(observer.finish()["partial"])

    def test_unfinished_unnotified_child_prevents_complete_accounting(self):
        self.session("main")
        self.session("child", "main")
        self.request("main", "root-request", raw(100))
        self.request("child", "child-request", raw(20))
        self.append("child", self.line("event_msg", {"type": "task_started", "turn_id": "turn"}))
        observer = self.observer()
        self.exec_start(observer, "main")
        self.exec_end(observer, raw(100))
        usage = observer.finish()
        self.assertEqual(usage["input"], 120)
        self.assertTrue(usage["partial"])

    # poll: an exec process metered as it runs (exec reports usage only when its turn ends).
    def counter(self, thread, total, last, at=None):
        """The counter Codex 0.160.0 saves after a response: the running total and its own."""
        self.append(thread, self.line("event_msg", {"type": "token_count", "info": {
            "total_token_usage": total, "last_token_usage": last}}, at))

    def respond(self, thread, response, usage, total, at=None):
        """One model response as Codex saves it: its request record, then the counter."""
        self.request(thread, response, usage, at)
        self.counter(thread, total, usage, at)

    def test_poll_meters_a_running_exec_per_response_and_its_end_stays_exact(self):
        self.session("main")
        updates = []
        observer = self.observer(updates=updates, transport="exec")
        self.exec_start(observer, "main")
        observer.poll()
        self.assertEqual(updates, [])
        self.respond("main", "first", raw(100, 10, 40, 4), raw(100, 10, 40, 4))
        observer.poll()
        self.assertEqual((updates[-1]["input"], updates[-1]["output"]), (100, 10))
        # A line still being written waits for the next poll, which reads it whole.
        self.request("main", "second", raw(200, 20, 150, 8))
        line = json.dumps(self.line("event_msg", {"type": "token_count", "info": {
            "total_token_usage": raw(300, 30, 190, 12),
            "last_token_usage": raw(200, 20, 150, 8)}})) + "\n"
        with self.paths["main"].open("a") as stream:
            stream.write(line[:60])
        observer.poll()
        with self.paths["main"].open("a") as stream:
            stream.write(line[60:])
        observer.poll()
        observer.poll()
        self.assertEqual([(u["input"], u["cached"], u["reasoning"]) for u in updates],
                         [(100, 40, 4), (300, 190, 12)])  # once per response
        self.completed("main")
        self.exec_end(observer, raw(300, 30, 190, 12))  # turn.completed: the same total
        usage = observer.finish()
        self.assertFalse(usage["partial"], observer.errors)
        self.assertEqual((usage["input"], usage["output"], usage["cached"]), (300, 30, 190))
        self.assertEqual(updates[-1], usage)
        summary = self.profile([usage])["summary"]
        self.assertTrue(summary["reported_usage_reconciled"])
        self.assertFalse(summary["usage_may_be_missing"])

    def test_poll_finds_a_rollout_that_appears_late(self):
        updates = []
        observer = self.observer(updates=updates, transport="exec")
        self.exec_start(observer, "main")
        observer.poll()  # Codex has not written the session file yet
        self.session("main")
        self.respond("main", "first", raw(100, 10), raw(100, 10))
        observer.poll()
        self.assertEqual([u["input"] for u in updates], [100])

    def test_poll_meters_a_resumed_thread_from_its_earlier_total(self):
        self.session("main", at=self.start - 50)
        self.respond("main", "old", raw(1000, 100, 300), raw(1000, 100, 300), at=self.start - 40)
        updates = []
        observer = self.observer(updates=updates, transport="exec")
        observer.register_resume("main")  # exec resume main
        self.exec_start(observer, "main")
        # The thread's total again before a request of this process: nothing spent.
        self.counter("main", raw(1000, 100, 300), raw(1000, 100, 300))
        observer.poll()
        self.assertEqual(updates, [])
        self.respond("main", "new", raw(200, 20, 100), raw(1200, 120, 400))
        observer.poll()
        self.assertEqual([(u["input"], u["output"]) for u in updates], [(200, 20)])
        self.completed("main")
        self.exec_end(observer, raw(1200, 120, 400))  # exec's lifetime total
        usage = observer.finish()
        self.assertFalse(usage["partial"], observer.errors)
        self.assertEqual((usage["input"], usage["output"], usage["cached"]), (200, 20, 100))
        self.assertEqual(updates[-1], usage)

    def test_an_exec_fork_meters_from_its_sources_counter(self):
        # `codex exec fork <id>`: Codex starts the new thread's running total at its source's
        # (Codex 0.160.0: a source at 1000 input tokens, the fork's first request of 2000 reports
        # 3000 in its counter and in turn.completed). Only its own request counts, live and at its
        # end; until 2026-10-21 the fork was metered from zero, its source's history again.
        self.session("source", at=self.start - 50)
        self.respond("source", "first", raw(1000, 10, 0, 5), raw(1000, 10, 0, 5), at=self.start - 40)
        updates = []
        observer = self.observer(updates=updates, transport="exec")
        observer.register_fork("source")  # exec fork source
        self.exec_start(observer, "fork")
        self.session("fork")
        self.respond("fork", "second", raw(2000, 10, 0, 5), raw(3000, 20, 0, 10))
        observer.poll()
        self.assertEqual([(u["input"], u["output"]) for u in updates], [(2000, 10)])
        self.completed("fork")
        self.exec_end(observer, raw(3000, 20, 0, 10))  # the fork's lifetime total
        usage = observer.finish()
        self.assertFalse(usage["partial"], observer.errors)
        self.assertEqual((usage["input"], usage["output"], usage["reasoning"]), (2000, 10, 5))
        self.assertEqual(updates[-1], usage)
        # The source keeps what it had: the fork never charges it, nor its requests.
        self.assertEqual(set(observer.threads), {"fork"})
        # A source without a saved counter: uncertain, and its history is never charged.
        self.session("bare")
        other = self.observer(number=2, transport="exec")
        other.register_fork("missing-source")
        self.exec_start(other, "bare")
        self.request("bare", "own", raw(200, 2))
        self.completed("bare")
        self.exec_end(other, raw(1200, 12))
        usage = other.finish()
        self.assertTrue(usage["partial"])
        self.assertEqual(usage["input"], 200)
        self.assertTrue(any("no persisted fork counter baseline" in e for e in other.errors), other.errors)

    def test_poll_never_counts_a_response_twice_from_a_rollout_read_again(self):
        self.session("main")
        updates = []
        observer = self.observer(updates=updates, transport="exec")
        self.exec_start(observer, "main")
        self.respond("main", "first", raw(100, 10), raw(100, 10))
        self.respond("main", "second", raw(200, 20), raw(300, 30))
        observer.poll()
        # Replaced by a copy of itself (another file): read from its start again.
        path = self.paths["main"]
        copy = path.with_name("copy.tmp")
        copy.write_bytes(path.read_bytes())
        copy.replace(path)
        self.respond("main", "third", raw(400, 40), raw(700, 70))
        observer.poll()
        self.assertEqual([u["input"] for u in updates], [300, 700])
        self.completed("main")
        self.exec_end(observer, raw(700, 70))
        usage = observer.finish()
        self.assertEqual((usage["input"], usage["partial"]), (700, False))
        # Cut short, then read from its start again: still nothing twice.
        self.session("cut")
        cut, updates = self.paths["cut"], []
        other = self.observer(number=2, updates=updates, transport="exec")
        self.exec_start(other, "cut")
        self.respond("cut", "first", raw(50, 5), raw(50, 5))
        other.poll()
        cut.write_text(cut.read_text().splitlines(True)[0])  # its session_meta line alone
        other.poll()
        self.respond("cut", "second", raw(50, 5), raw(100, 10))
        other.poll()
        self.assertEqual([u["input"] for u in updates], [50, 100])

    def test_poll_meters_a_sub_agent_from_its_first_request_of_its_own(self):
        # A forked sub-agent's file begins with copies of its parent's counters.
        self.session("main")
        self.session("child", "main")
        self.append("main", self.line("event_msg", {"item": {"type": "SubAgentActivity",
                    "agent_thread_id": "old-missing-child"}}, self.start - 100))  # history
        updates = []
        observer = self.observer(updates=updates, transport="exec")
        self.exec_start(observer, "main")
        self.respond("main", "root-request", raw(100, 10), raw(100, 10))
        self.append("main", self.line("event_msg", {"type": "item_completed", "item": {
            "type": "SubAgentActivity", "agent_thread_id": "child"}}))
        self.counter("child", raw(100, 10), raw(100, 10))
        observer.poll()  # finds the child
        self.respond("child", "child-request", raw(20, 2), raw(120, 12))
        observer.poll()
        self.assertEqual([u["input"] for u in updates], [100, 120])
        self.completed("child")
        self.completed("main")
        self.exec_end(observer, raw(100, 10))
        usage = observer.finish()
        self.assertEqual((usage["input"], usage["partial"]), (120, False))
        self.assertEqual(updates[-1], usage)
        self.assertEqual(observer.thread_ids, {"main", "child"})

    def test_poll_then_a_turn_codex_gave_up_on_counts_each_response_once(self):
        # As Codex 0.160.0 exec did on 2026-10-21: two answers, the model at capacity, exit 1.
        message = "Selected model is at capacity. Please try a different model."
        self.session("main")
        self.append("main", self.line("event_msg", {"type": "task_started", "turn_id": "turn"}))
        updates = []
        observer = self.observer(updates=updates, transport="exec")
        self.exec_start(observer, "main")
        self.respond("main", "first", raw(100, 10), raw(100, 10))
        self.respond("main", "second", raw(200, 20), raw(300, 30))
        self.counter("main", raw(300, 30), raw(200, 20))  # repeated as the turn fails
        self.append("main", self.line("event_msg", {"type": "token_count", "info": None}))
        observer.poll()
        self.append("main", self.line("event_msg", {"type": "task_complete", "turn_id": "turn",
            "error": {"message": message, "codex_error_info": "server_overloaded"}}))
        observer.feed({"type": "error", "message": message})
        observer.feed({"type": "turn.failed", "error": {"message": message}})
        usage = observer.finish(returncode=1)
        self.assertEqual((usage["input"], usage["partial"]), (300, False))
        self.assertEqual([u["input"] for u in updates], [300])  # live, and the final the same

    def test_poll_leaves_an_app_server_to_its_own_reports(self):
        self.session("main")
        updates = []
        observer = self.observer(updates=updates, transport="app-server")
        self.rpc_start(observer, "main", 1)
        self.respond("main", "response", raw(100, 10), raw(100, 10))
        observer.poll()
        self.assertEqual(updates, [])
        self.app_server_usage(observer, "main", raw(100, 10), raw(100, 10))
        self.completed("main")
        self.rpc_end(observer, "main")
        usage = observer.finish()
        self.assertEqual((usage["input"], usage["partial"]), (100, False))


if __name__ == "__main__":
    unittest.main()


class RouteTests(unittest.TestCase):
    def test_a_thread_row_reads_its_processs_launch_route(self):
        # A real CLI process's threads are rows of their own (call-NNN/threads/<id>), whose route
        # is the process's: call-NNN/launch.json (2026-10-16: they read "not recorded" before).
        with tempfile.TemporaryDirectory() as temporary:
            call = Path(temporary) / "call-001"
            thread = call / "threads" / "t1"
            thread.mkdir(parents=True)
            runtime.write_json(call / "launch.json", {"command": ["codex"], "route": {
                "provider": "mh_api", "openai_base_url": "https://proxy.example/v1", "from": "api_key"}})
            row = {"folder": thread, "launch_folder": call, "is_goal": False}
            self.assertEqual(tokenprofile.route_of(row), "https://proxy.example/v1")
            self.assertIsNone(tokenprofile.route_of({"folder": thread, "is_goal": False}))
