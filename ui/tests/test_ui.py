"""Offline tests for the web UI's backend. No model, provider or network is involved.

    python -m unittest discover -s ui/tests -v

Run them with the interpreter that runs run.py (Python 3.11+): the round-trip tests ask
run.py itself whether the YAML the UI writes means the same as the YAML it read. On an
older interpreter those tests are skipped and the rest still run.
"""

import http.client
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
sys.path.insert(0, str(ROOT))
sys.path.append(str(UI))

import jobs
import ledger
import scan
import server
import settings

try:
    import run
    import storage
except Exception:  # noqa: BLE001 -- an interpreter older than run.py supports.
    run = storage = None

needs_runner = unittest.skipUnless(run, "needs the Python that can import run.py (3.11+)")


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path, value):
    return write(path, json.dumps(value))


class Temporary(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-test-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()


class SettingsTests(Temporary):
    @needs_runner
    def test_form_offers_exactly_the_settings_run_py_accepts(self):
        offered = {
            group["section"]: {f["key"] for f in group["fields"]} for group in settings.SCHEMA
        }
        self.assertEqual(offered, run.SECTIONS)
        self.assertEqual(offered["target"], run.STUDENT)
        self.assertEqual(offered["target2"], run.STUDENT)

    @needs_runner
    def test_saving_a_template_unchanged_keeps_its_meaning(self):
        for name in settings.TEMPLATES:
            with self.subTest(template=name):
                original = write(
                    self.root / name / "workflows" / "a.yaml",
                    (ROOT / "workflows" / name).read_text(encoding="utf-8"),
                )
                _, values, error = settings.load_yaml(original)
                self.assertEqual(error, "")
                typed, errors = settings.from_form(settings.to_form(values))
                self.assertEqual(errors, {})
                saved = write(original.with_name("b.yaml"), settings.emit_workflow_yaml(typed))
                self.assertEqual(run.load_config(saved), run.load_config(original))

    @needs_runner
    def test_both_student_backends_produce_files_run_py_accepts(self):
        for backend, model in (("claude", "claude-other"), ("codex", "gpt-other")):
            for section in ("target", "target2"):
                with self.subTest(backend=backend, base_model=section):
                    form = settings.to_form({"target2": {}})  # Both base models on.
                    form[section].update(backend=backend, command=[backend], model=model)
                    typed, errors = settings.from_form(form)
                    self.assertEqual(errors, {})
                    self.assertEqual("shell" in typed[section], backend == "claude")
                    self.assertEqual("windows_sandbox" in typed[section], backend == "codex")
                    self.assertEqual("compact_tokens" in typed[section], backend == "codex")
                    text = settings.emit_workflow_yaml(typed)
                    config = run.load_config(write(self.root / backend / section / "w.yaml", text))
                    self.assertEqual(
                        (config[section]["backend"], config[section]["model"]), (backend, model)
                    )

    def test_field_errors_are_reported_per_field(self):
        form = settings.to_form({})
        form["benchmark"]["batch_size"] = -1
        form["search"]["iterations"] = "many"
        form["search"]["cost_scope"] = "cheapest"
        form["target"]["effort"] = "ultra"
        form["target"]["price_output"] = -5
        form["proposer"]["timeout_seconds"] = float("inf")
        _, errors = settings.from_form(form)
        self.assertEqual(
            set(errors),
            {
                "benchmark.batch_size",
                "search.iterations",
                "search.cost_scope",
                "target.effort",
                "target.price_output",
                "proposer.timeout_seconds",
            },
        )
        form = settings.to_form({})
        form["benchmark"]["batch_size"] = 0  # The whole set every round.
        self.assertEqual(settings.from_form(form)[1], {})

    def test_unknown_keys_survive_loading_and_old_judge_settings_are_unknown(self):
        form = settings.to_form(
            {"judge": {"args": ["--model", "m"], "config": "j.yaml", "typo": 1}, "extra": {}}
        )
        self.assertEqual(
            sorted(form["_unknown"]), ["extra", "judge.args", "judge.config", "judge.typo"]
        )
        self.assertNotIn("args", form["judge"])
        self.assertNotIn("judge_args", form)

    def test_strings_with_quotes_and_backslashes_round_trip(self):
        import yaml

        typed, _ = settings.from_form(settings.to_form({}))
        typed["benchmark"]["path"] = 'C:\\data\\"odd" name: #1.jsonl'
        typed["proposer"]["command"] = ["codex", "--flag=a b"]
        typed["proposer"]["timeout_seconds"] = 0.00001
        loaded = yaml.safe_load(settings.emit_workflow_yaml(typed))
        self.assertEqual(loaded["benchmark"]["path"], typed["benchmark"]["path"])
        self.assertEqual(loaded["proposer"]["command"], typed["proposer"]["command"])
        self.assertEqual(loaded["proposer"]["timeout_seconds"], 0.00001)
        self.assertEqual(loaded["workflow"], ["sample", "propose", "evaluate", "select"])

    def test_templates_are_read_only_and_writes_stay_in_known_folders(self):
        self.assertIn("read-only", settings.writable_config(ROOT / "workflows" / "workflow.yaml"))
        self.assertEqual(settings.writable_config(ROOT / "workflows" / "workflow.local.yaml"), "")
        self.assertNotEqual(settings.writable_config(self.root / "elsewhere.yaml"), "")
        opened = write(self.root / "mine.yaml", "workflow: []\n")
        self.assertEqual(settings.writable_config(self.root / "copy.yaml", [str(opened)]), "")
        self.assertNotEqual(settings.writable_config(ROOT / "workflows" / "notes.txt"), "")

    @needs_runner
    def test_the_judge_settings_are_the_critics_own(self):
        from judge import critic

        form = settings.to_form({})
        form["judge"].update(model="gpt-other", effort="high", timeout_seconds="600")
        typed, errors = settings.from_form(form)
        self.assertEqual(errors, {})
        config = run.load_config(write(self.root / "w.yaml", settings.emit_workflow_yaml(typed)))
        self.assertEqual(set(config["judge"]), set(critic.DEFAULTS))
        self.assertEqual(
            (config["judge"]["model"], config["judge"]["effort"]), ("gpt-other", "high")
        )
        self.assertEqual(config["judge"]["timeout_seconds"], 600)


class LedgerTests(Temporary):
    def test_token_accounting_follows_each_provider(self):
        claude = ledger.figures(
            ledger.tally(
                [{"usage": {"input_tokens": 10, "cache_read_input_tokens": 70,
                            "cache_creation_input_tokens": 20, "output_tokens": 5},
                  "total_cost_usd": 0.01}],
                "claude",
            )
        )  # fmt: skip
        self.assertEqual(
            (claude["input"], claude["fresh"], claude["cached"], claude["total"]),
            (100, 10, 70, 105),
        )
        codex = ledger.figures(
            ledger.tally(
                [{"input_tokens": 100, "cached_input_tokens": 70, "cache_write_input_tokens": 20,
                  "output_tokens": 9, "reasoning_output_tokens": 4}],
                "codex",
            )
        )  # fmt: skip
        self.assertEqual((codex["input"], codex["fresh"], codex["cached"]), (100, 10, 70))
        self.assertEqual((codex["output"], codex["reasoning"], codex["total"]), (9, 4, 109))
        weights = ledger.default_weights("codex")
        # run.py's defaults for Codex: the official rates of gpt-6.1-sol, 1 : 0.05 : 1.25 : 5.
        self.assertAlmostEqual(ledger.weighted(codex, weights), 10 + 70 * 0.05 + 20 * 1.25 + 9 * 5)
        # A cost Claude Code reports plays no part: its tokens are weighted like Codex's.
        self.assertAlmostEqual(
            ledger.breakdown(claude, weights)["weighted"], ledger.weighted(claude, weights)
        )

    def test_codex_stream_keeps_tool_output_and_survives_quirks(self):
        events = [
            {"type": "thread.started", "thread_id": "t"},
            {"type": "item.started", "item": {"id": "item_0", "type": "command_execution", "command": "cat a",
                                              "aggregated_output": "", "exit_code": None}},
            {"type": "item.completed", "item": {"id": "item_0", "type": "command_execution", "command": "cat a",
                                                "aggregated_output": "SECRET FILE", "exit_code": 0}},
            {"type": "item.completed", "item": {"id": "ws_1", "type": "web_search", "query": "q1",
                                                "action": {"type": "search"}}},
            {"type": "item.completed", "item": {"id": "item_2", "type": "error", "message": "model rerouted"}},
            {"type": "item.completed", "item": {"id": "item_3", "type": "agent_message", "text": "done"}},
            {"type": "turn.completed", "usage": {"input_tokens": 9, "cached_input_tokens": 4, "output_tokens": 2}},
        ]  # fmt: skip
        lines = [json.dumps(event) for event in events] + ["not json"]
        timeline = ledger.parse_codex(lines)["timeline"]
        sent = [entry for entry in timeline.entries if entry["dir"] == "out"]
        self.assertEqual([entry["text"] for entry in sent], ["SECRET FILE"])
        self.assertEqual(timeline.queries, ["q1"])
        self.assertEqual(timeline.tools, {"shell": 1, "web_search": 1})
        self.assertEqual(timeline.errors, ["model rerouted"])
        self.assertEqual(sum(entry["kind"] == "tool_call" for entry in timeline.entries), 2)
        found = ledger.StreamUsage("codex")
        for event in events:
            found.feed(event)
        self.assertEqual(ledger.figures(ledger.tally(found.records(), "codex"))["fresh"], 5)

    def test_claude_stream_reports_partial_usage_when_the_session_was_cut_short(self):
        events = [
            {"type": "system", "subtype": "init", "model": "m", "tools": ["Read"], "session_id": "s"},
            {"type": "stream_event", "event": {"type": "message_start", "message": {
                "id": "a", "usage": {"input_tokens": 3, "cache_read_input_tokens": 40, "output_tokens": 1}}}},
            {"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": 25}}},
            {"type": "assistant", "message": {"id": "a", "content": [
                {"type": "thinking", "thinking": "hm"},
                {"type": "tool_use", "id": "u1", "name": "Read", "input": {"file_path": "x"}}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "u1", "content": [{"type": "text", "text": "file body"}]}]}},
        ]  # fmt: skip
        found = ledger.StreamUsage("claude")
        for event in events:
            found.feed(event)
        totals = ledger.tally(found.records(), "claude")
        self.assertEqual((totals["input"], totals["output"], found.final()), (43, 25, False))
        parsed = ledger.parse_claude([json.dumps(event) for event in events])
        titles = [entry["title"] for entry in parsed["timeline"].entries]
        self.assertIn("Result of Read (returned to the model)", titles)
        self.assertEqual(parsed["timeline"].sent, len("file body"))

    def build_memory(self):
        """A run's calls as runtime writes them: a proposal and a base model call in memory, the
        critic's call in the run folder. The base model call has no process record."""
        memory = self.root / "memory"
        harness = memory / "harness1"
        write_json(harness / "origin.json", {"run_id": "r1", "iteration": 1})
        proposal = harness / "proposal-001"
        write(proposal / "prompt.txt", "design a harness")
        write_json(proposal / "request.json", {
            "model": {"model": "p-model", "effort": "xhigh"}, "role": "proposer", "proposer": True,
            "backend": "codex", "access": {"sandbox": "permission_profile", "profile": "mh_proposer",
                                           "filesystem": {":workspace_roots": {".": "write"}}, "network": True}})  # fmt: skip
        write_json(proposal / "launch.json", {"command": ["codex", "exec"]})
        write_json(proposal / "process.json", {"elapsed_seconds": 12.5, "exit_code": 0})
        write_json(
            proposal / "usage.json",
            [{"input_tokens": 100, "cached_input_tokens": 60, "output_tokens": 7}],
        )
        write(proposal / "response.txt", "done")
        write(proposal / "stdout.jsonl", json.dumps({"type": "turn.completed", "usage": {}}) + "\n")
        evaluation = harness / "problem_p1" / "evaluation_harness1_challenger"
        write_json(evaluation / "evaluation.json",
                   {"harness": "harness1", "comparison": "harness1", "role": "challenger", "problem_id": "p1"})  # fmt: skip
        call = evaluation / "solver-001" / "call-001"
        write(call / "prompt.txt", "prove it")
        write_json(
            call / "request.json",
            {
                "backend": "claude",
                "role": "student",
                "model": {"model": "s-model", "effort": "high"},
            },
        )
        write_json(call / "launch.json", {"command": ["claude", "--print"]})
        write(call / "stdout.jsonl", "")
        judge = self.root / "run" / "judge" / "harness1" / "problem_p1"
        judge = judge / "evaluation_harness1_challenger" / "judge-001"
        attempt = judge / "attempt-1"
        write(attempt / "prompt.txt", "critic prompt")
        write_json(attempt / "request.json", {
            "model": {"model": "j-model", "effort": "max"}, "role": "judge", "backend": "codex",
            "access": {"sandbox": "read-only", "writable_roots": [], "network": False}})  # fmt: skip
        write_json(
            attempt / "launch.json", {"command": ["codex", "exec"], "cwd": str(judge / "scratch")}
        )
        write_json(attempt / "process.json", {"elapsed_seconds": 2.0, "exit_code": 0})
        write_json(
            attempt / "usage.json",
            [{"input_tokens": 50, "cached_input_tokens": 0, "output_tokens": 9}],
        )
        write(attempt / "response.txt", '{"verdict": "pass"}')
        write_json(
            judge / "result.json",
            {"score": 1, "category": "PASS", "attempts": 1, "failed_attempts": []},
        )
        return memory

    def test_every_kind_of_call_is_found_with_its_context(self):
        ledger.forget()
        memory = self.build_memory()
        rows = ledger.scan_memory(memory, runs={"r1": str(self.root / "run")}, books={})
        records = {record["kind"]: record for record in rows}
        self.assertEqual(set(records), {"proposer", "student", "judge"})
        proposer, student, judge = records["proposer"], records["student"], records["judge"]
        self.assertEqual(
            (proposer["status"], proposer["provider"], proposer["seconds"]), ("ok", "OpenAI", 12.5)
        )
        self.assertEqual(
            (proposer["usage"]["fresh"], proposer["iteration"], proposer["run_id"]), (40, 1, "r1")
        )
        self.assertEqual((proposer["sandbox"], proposer["network"]), ("mh_proposer", True))
        self.assertEqual(
            (student["status"], student["provider"], student["problem"]),
            ("running", "Anthropic", "p1"),
        )
        self.assertEqual(
            (judge["status"], judge["model"], judge["seconds"], judge["role"], judge["verdict"]),
            ("ok", "j-model", 2.0, "challenger", "PASS"),
        )
        self.assertEqual((judge["sub"], judge["sandbox"]), ("judge-001/attempt-1", "read-only"))
        self.assertEqual(
            {row["weights_source"] for row in rows}, {"default"}
        )  # No weights are recorded or configured here: run.py's defaults apply.

    def test_offline_stand_ins_are_labelled_as_sending_nothing(self):
        self.assertTrue(ledger.is_fake(["/usr/bin/python", "-B", "/repo/ui/demo/fake_claude.py"]))
        self.assertFalse(ledger.is_fake(["claude", "--print", "--model", "fake-looking-model"]))
        self.assertEqual(ledger.provider_of("claude", True)[0], "offline demo")


class ScanTests(Temporary):
    @needs_runner
    def test_problem_folders_match_the_runner(self):
        for identifier in ("a", "A.b/c d", "x" * 150, "ünï", "p:1?", ".."):
            self.assertEqual(scan.problem_folder(identifier), storage.problem_folder(identifier))

    def test_a_run_is_located_from_its_files_alone(self):
        run_dir, memory = self.root / "run", self.root / "memory"
        self.assertEqual(
            scan.scan_run(run_dir, memory, 3, False)["current"], {"round": None, "stage": "idle"}
        )
        config = {"search": {"iterations": 2}, "storage": {"memory_dir": str(memory)}}
        write_json(run_dir / "run.json", {"id": "r1", "identity": {"config": config}})
        self.assertEqual(
            scan.scan_run(run_dir, memory, 9, True)["current"],
            {"round": 1, "stage": "sample", "seeded": False},
        )

        write_json(run_dir / "rounds" / "001.json", {"harness": "harness1"})
        candidate = memory / "harness1"
        write_json(
            candidate / "origin.json", {"run_id": "r1", "iteration": 1}
        )  # as storage.allocate does
        write_json(candidate / "batch.json", [{"id": "p1", "problem_statement": "S"}])
        write_json(candidate / "proposal-001" / "launch.json", {})
        state = scan.scan_run(run_dir, memory, 9, True)
        self.assertEqual(
            (state["iterations"], state["current"]),
            (2, {"round": 1, "stage": "propose", "seeded": False}),
        )
        self.assertEqual(state["rounds"][0]["proposals"][0]["state"], "running")
        self.assertEqual(
            scan.scan_run(run_dir, memory, 9, False)["rounds"][0]["proposals"][0]["state"],
            "interrupted",
        )

        write(
            candidate / "src" / "harness.py", "def solve(problem, llm):\n    return llm(problem)\n"
        )
        write_json(candidate / "proposal-001" / "process.json", {"elapsed_seconds": 1})
        write(candidate / "proposal-001" / "response.txt", "ok")
        episode = candidate / "problem_p1" / "evaluation_harness1_challenger"
        write_json(episode / "solver-001" / "launch.json", {})
        state = scan.scan_run(run_dir, memory, 9, True)
        self.assertEqual(state["current"]["stage"], "evaluate")
        self.assertEqual(state["rounds"][0]["cells"]["challenger"][0]["state"], "solving")

        # A finished harness run (solver-NNN/result.json), then the judge's verdict.
        usage = {
            "m": {
                "backend": "codex",
                "calls": 2,
                "cost_usd": 0.04,
                "input": 100,
                "cached": 60,
                "output": 10,
            }
        }
        record = {"calls": 2, "seconds": 3.0, "cost_usd": 0.04, "usage": usage}
        write_json(episode / "solver-001" / "result.json", dict(record, status="ok"))
        write_json(episode / "solver.json", dict(record, status="ok", solver_dir="solver-001"))
        state = scan.scan_run(run_dir, memory, 9, True)
        self.assertEqual(state["rounds"][0]["cells"]["challenger"][0]["state"], "judging")
        verdict = {"id": "p1", "score": 1, "category": "PASS_WITH_FIX", "solver_dir": "solver-001"}
        write_json(episode / "result.json", dict(record, **verdict))
        self.assertEqual(scan.scan_run(run_dir, memory, 9, True)["current"]["stage"], "select")
        scores = {"problems": 1, "solved": 1, "cost_usd_solved": 0.04, "seconds_solved": 3.0}
        decision = {"winner": "challenger", "rule": "first", "reason": "First valid harness."}
        write_json(candidate / "result.json", {
            "iteration": 1, "harness": "harness1", "seeded": False, "status": "complete",
            "incumbent": None, "winner": 1, "incumbent_harness": None, "winner_harness": "harness1",
            "challenger_scores": scores, "incumbent_scores": None, "mean_difference": None,
            "decision": decision, "challenger_evaluations": {"p1": "harness1/problem_p1/" + episode.name},
            "incumbent_evaluations": {},
        })  # fmt: skip
        state = scan.scan_run(run_dir, memory, 9, True)
        self.assertEqual(
            (state["current"], state["incumbent"]),
            ({"round": 2, "stage": "sample", "seeded": False}, "harness1"),
        )
        first = state["rounds"][0]
        self.assertEqual(
            (first["decision"], first["totals"]["challenger"]["solved"]), (decision, 1)
        )
        cell = first["cells"]["challenger"][0]
        self.assertEqual(
            (cell["category"], cell["tokens"]["weighted"], cell["models"]["m"]["calls"]),
            ("PASS_WITH_FIX", 40 + 60 * 0.05 + 50, 2),  # run.py's Codex defaults: cached 0.05.
        )
        self.assertEqual(state["rounds"][1]["incumbent"], "harness1")
        harness = scan.scan_harnesses(memory)[0]
        self.assertEqual(
            (harness["stats"]["solved"], harness["stats"]["pass_with_fix"], harness["origin"]),
            (1, 1, "proposed"),
        )
        scan.forget()

    def test_bundles_are_compared_file_by_file(self):
        write(self.root / "a" / "harness.py", "x = 1\n")
        write(self.root / "a" / "__pycache__" / "harness.cpython-311.pyc", "bytes")
        write(self.root / "b" / "harness.py", "x = 2\n")
        write(self.root / "b" / "extra.md", "prompt")
        changes = {
            c["file"]: c for c in scan.diff_bundles(self.root / "a", self.root / "b", "a", "b")
        }
        self.assertEqual(
            {name: c["status"] for name, c in changes.items()},
            {"harness.py": "changed", "extra.md": "added"},
        )
        self.assertIn("-x = 1\n+x = 2", changes["harness.py"]["diff"])


class JobsTests(Temporary):
    def wait_for(self, manager, job_id, statuses, seconds=20):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if manager.get(job_id)["status"] in statuses:
                return manager.get(job_id)
            time.sleep(0.1)
        self.fail(f"job stayed {manager.get(job_id)['status']}")

    def test_a_job_is_logged_and_its_exit_code_recorded(self):
        manager = jobs.Jobs(self.root / "jobs")
        self.addCleanup(manager.shutdown)
        job = manager.start(
            "check",
            [sys.executable, "-c", "print('hello'); raise SystemExit(3)"],
            title="t",
            cwd=self.root,
        )
        done = self.wait_for(manager, job["id"], ("failed",))
        self.assertEqual(done["exit_code"], 3)
        self.assertIn("hello", manager.tail(job["id"])["text"])
        with self.assertRaises(ValueError):
            manager.start("check", [str(self.root / "missing-program")], title="t", cwd=self.root)

    def test_only_one_job_per_memory_folder(self):
        manager = jobs.Jobs(self.root / "jobs")
        self.addCleanup(manager.shutdown)
        sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
        manager.start("search", sleeper, title="first", cwd=self.root, key="memory:m")
        with self.assertRaisesRegex(ValueError, "same folders"):
            manager.start("search", sleeper, title="second", cwd=self.root, key="memory:m")

    @unittest.skipUnless(jobs.POSIX, "process groups are a POSIX mechanism")
    def test_stop_also_ends_grandchildren_in_their_own_session(self):
        """The cost-control case: run.py's worker starts the model CLI in a new session and does
        not stop it. The Stop of a job that is not a search must still end that grandchild. A
        search is only asked to pause (the run's own code ends what it started): what it leaves
        is listed, and the user's click on the banner's button ends it."""
        marker = self.root / "grandchild.pid"
        grandchild = (
            f"import os, time; open({str(marker)!r}, 'w').write(str(os.getpid())); time.sleep(120)"
        )
        child = (
            "import subprocess, sys, time\n"
            f"subprocess.Popen([sys.executable, '-c', {grandchild!r}], start_new_session=True)\n"
            "time.sleep(120)\n"
        )
        manager = jobs.Jobs(self.root / "jobs")
        self.addCleanup(manager.shutdown)

        def started(kind):
            marker.unlink(missing_ok=True)
            job = manager.start(kind, [sys.executable, "-c", child], title="t", cwd=self.root)
            deadline = time.time() + 15
            while time.time() < deadline and not (marker.exists() and marker.read_text()):
                time.sleep(0.1)
            pid = int(marker.read_text())
            self.assertTrue(jobs.alive(pid))
            return job, pid

        def gone(pid):
            deadline = time.time() + 10
            while time.time() < deadline and pid in jobs.process_table():
                time.sleep(0.1)
            return pid not in jobs.process_table()

        job, pid = started("solve")
        manager.stop(job["id"])
        stopped = self.wait_for(manager, job["id"], ("stopped",))
        self.assertEqual(stopped["strays"], [])
        self.assertTrue(gone(pid))
        job, pid = started("search")
        manager.stop(job["id"])
        stopped = self.wait_for(manager, job["id"], ("stopped",))
        self.assertEqual([stray["pid"] for stray in stopped["strays"]], [pid])
        self.assertTrue(jobs.alive(pid))  # Nothing was ended behind the user's back.
        self.assertEqual(manager.kill_strays(job["id"])["strays"], [])
        self.assertTrue(gone(pid))

    def test_only_python_run_py_search_counts_as_an_outside_search(self):
        self.assertTrue(jobs.SEARCH.search("/usr/bin/python3.11 -B run.py search --config a.yaml"))
        self.assertFalse(jobs.SEARCH.search("grep run.py search"))
        self.assertFalse(jobs.SEARCH.search("python run.py check --config a.yaml"))


class ServerTests(Temporary):
    def setUp(self):
        super().setUp()
        state = self.root / "state"
        original = (server.STATE_DIR, settings.STATE_DIR)
        server.STATE_DIR = settings.STATE_DIR = state
        self.addCleanup(lambda: setattr(server, "STATE_DIR", original[0]))
        self.addCleanup(lambda: setattr(settings, "STATE_DIR", original[1]))
        preferences = settings.Preferences(state)
        preferences.set(
            "runner", sys.executable
        )  # Keeps the warm-up from probing every interpreter.
        self.app = server.App(preferences)
        self.server = server.Server(("127.0.0.1", 0), self.app, preferences.get("token"))
        self.addCleanup(self.app.jobs.shutdown)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.token = preferences.get("token")

    def request(
        self, method, path, *, token=True, host=None, body=None, content_type="application/json"
    ):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_port, timeout=30)
        headers = {"Host": host or f"127.0.0.1:{self.server.server_port}"}
        if token:
            headers["X-MH-Token"] = self.token if token is True else token
        if body is not None:
            headers["Content-Type"] = content_type
        connection.request(method, path, body=body, headers=headers)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        try:
            return response.status, json.loads(data)
        except ValueError:
            return response.status, data.decode("utf-8", "replace")

    def test_the_api_needs_the_token_and_the_local_host_name(self):
        self.assertEqual(self.request("GET", "/api/bootstrap", token=False)[0], 401)
        self.assertEqual(self.request("GET", "/api/bootstrap", token="wrong")[0], 401)
        self.assertEqual(self.request("GET", "/api/bootstrap", host="evil.example")[0], 403)
        self.assertEqual(self.request("GET", "/", token=False, host="evil.example")[0], 403)
        status, body = self.request("GET", "/api/bootstrap")
        self.assertEqual(status, 200)
        self.assertEqual(body["schema"][0]["section"], "benchmark")
        self.assertEqual(
            self.request("POST", "/api/export", body="x=1", content_type="text/plain")[0], 415
        )
        self.assertEqual(self.request("POST", "/api/export", body="[1]")[0], 400)

    def test_static_files_cannot_escape_their_folder(self):
        self.assertEqual(self.request("GET", "/", token=False)[0], 200)
        self.assertEqual(self.request("GET", "/static/main.js", token=False)[0], 200)
        self.assertEqual(self.request("GET", "/static/../server.py", token=False)[0], 404)
        self.assertEqual(self.request("GET", "/static/%2e%2e/server.py", token=False)[0], 404)

    def test_files_outside_the_known_folders_are_refused(self):
        self.assertEqual(self.request("GET", "/api/file?path=/etc/hosts")[0], 403)
        status, body = self.request("GET", "/api/file?path=" + str(ROOT / "README.md"))
        self.assertEqual(status, 200)
        self.assertIn("meta-harness", body["text"])
        outside = write(self.root / "run" / "note.txt", "inside a run folder")
        self.assertEqual(self.request("GET", f"/api/file?path={outside}")[0], 403)
        config = write(
            self.root / "w.yaml",
            "workflow: [sample, propose, evaluate, select]\nsearch: {run_dir: run}\n",
        )
        self.assertEqual(self.request("GET", f"/api/config?path={config}")[0], 200)
        self.assertEqual(self.request("GET", f"/api/file?path={outside}")[0], 200)

    def test_saving_respects_templates_and_reports_field_errors(self):
        template = ROOT / "workflows" / "workflow.yaml"
        before = template.read_bytes()
        form = settings.to_form({})
        body = json.dumps({"path": str(template), "form": form, "overwrite": True})
        self.assertEqual(self.request("POST", "/api/config/save", body=body)[0], 403)
        self.assertEqual(template.read_bytes(), before)
        target = write(self.root / "mine.yaml", "workflow: [sample, propose, evaluate, select]\n")
        self.request("GET", f"/api/config?path={target}")
        form["benchmark"]["batch_size"] = -1  # 0 is fine: the whole set every round.
        status, result = self.request(
            "POST",
            "/api/config/save",
            body=json.dumps({"path": str(target), "form": form, "overwrite": True}),
        )
        self.assertEqual(
            (status, result["saved"], list(result["errors"])),
            (200, False, ["benchmark.batch_size"]),
        )
        form["benchmark"]["batch_size"] = 2
        status, result = self.request(
            "POST",
            "/api/config/save",
            body=json.dumps({"path": str(target), "form": form, "overwrite": True}),
        )
        self.assertTrue(result["saved"])
        self.assertIn("batch_size: 2", target.read_text(encoding="utf-8"))

    def test_judge_prompt_edits_must_keep_the_placeholder(self):
        path = "judge/prompts/critic_input.md"
        before = (ROOT / path).read_bytes()
        body = json.dumps({"path": path, "text": "no placeholder here"})
        status, result = self.request("POST", "/api/prompt/save", body=body)
        self.assertEqual(status, 400)
        self.assertIn("placeholder", result["error"])
        self.assertIn("{instructions}, {statement}, {solution}", result["error"])
        self.assertEqual(
            self.request(
                "POST", "/api/prompt/save", body=json.dumps({"path": "run.py", "text": "x"})
            )[0],
            403,
        )
        self.assertEqual((ROOT / path).read_bytes(), before)

    def test_state_and_ledger_describe_a_run_on_disk(self):
        ledger.forget()
        scan.forget()
        memory = LedgerTests.build_memory(self)
        run_dir = self.root / "run"
        config = {"search": {"iterations": 1}, "storage": {"memory_dir": str(memory)}}
        write_json(run_dir / "run.json", {"id": "r1", "identity": {"config": config}})
        write_json(run_dir / "rounds" / "001.json", {"harness": "harness1"})
        path = write(
            self.root / "w.yaml",
            "workflow: [sample, propose, evaluate, select]\nsearch: {iterations: 1, run_dir: run}\n"
            "storage: {memory_dir: memory, answers_dir: answers}\n",
        )
        status, state = self.request("GET", f"/api/state?config={path}")
        self.assertEqual((status, state["live"], state["run"]["id"]), (200, False, "r1"))
        status, book = self.request("GET", f"/api/ledger?config={path}")
        statuses = {call["kind"]: call["status"] for call in book["calls"]}
        # Nothing is running, so the base model call without a process record is "interrupted", not
        # "running".
        self.assertEqual(statuses, {"proposer": "ok", "student": "interrupted", "judge": "ok"})
        judge = next(call for call in book["calls"] if call["kind"] == "judge")
        self.assertEqual((judge["iteration"], judge["verdict"]), (1, "PASS"))
        status, detail = self.request("GET", f"/api/call?config={path}&id={judge['id']}")
        self.assertEqual(
            (status, detail["judge"]["category"], detail["prompt"]), (200, "PASS", "critic prompt")
        )
        self.assertIn("read-only mode", detail["access"]["summary"][0])
        status, export = self.request(
            "POST",
            "/api/export",
            body=json.dumps({"config": str(path), "format": "jsonl", "content": True}),
        )
        rows = [
            json.loads(line)
            for line in Path(export["path"]).read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(len(rows), 3)
        self.assertEqual(
            next(r for r in rows if r["kind"] == "proposer")["sent"]["prompt"], "design a harness"
        )
        self.assertEqual(
            next(r for r in rows if r["kind"] == "judge")["sent"]["prompt"], "critic prompt"
        )


class SeedTests(Temporary):
    def seed(self, iteration, *real):
        workspace = self.root / "workspace"
        (workspace / "src").mkdir(parents=True, exist_ok=True)
        write_json(workspace / "context.json", {"iteration": iteration})
        attempt = self.root / "proposal"
        attempt.mkdir(exist_ok=True)
        command = [
            sys.executable,
            "-B",
            str(UI / "seed_proposer.py"),
            str(self.root / "seed"),
            "--",
            *real,
            "exec",
            "--cd",
            str(workspace),
            "--output-last-message",
            str(attempt / "response.txt"),
            "-",
        ]
        completed = subprocess.run(
            command,
            input="the proposer prompt",
            capture_output=True,
            text=True,
            cwd=workspace,
            check=False,
        )
        return completed, workspace, attempt

    def test_round_one_copies_the_seed_and_later_rounds_run_the_real_proposer(self):
        write(
            self.root / "seed" / "harness.py", "def solve(problem, llm):\n    return llm(problem)\n"
        )
        write(self.root / "seed" / "prompts" / "critic.md", "be strict")
        write(self.root / "seed" / "manifest.json", "{}")
        write(self.root / "seed" / ".work" / "episode-1" / "notes.md", "scratch")
        real = [sys.executable, "-c", "import sys; print('REAL', sys.argv[1:], sys.stdin.read())"]

        completed, workspace, attempt = self.seed(1, *real)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        copied = sorted(
            p.relative_to(workspace).as_posix()
            for p in (workspace / "src").rglob("*")
            if p.is_file()
        )
        self.assertEqual(copied, ["src/harness.py", "src/prompts/critic.md"])
        events = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual([event["type"] for event in events][-1], "turn.completed")
        self.assertTrue(all(e["item"]["type"] == "agent_message" for e in events if "item" in e))
        self.assertIn("No model was called", (attempt / "response.txt").read_text())
        self.assertIn("harness.py", json.loads((attempt / "seeded.json").read_text())["files"])
        self.assertIn("Seed harness", (workspace / "rationale.md").read_text())

        completed, _, _ = self.seed(2, *real)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("REAL ['exec', '--cd'", completed.stdout)
        self.assertIn("the proposer prompt", completed.stdout)

    def test_a_seed_without_a_harness_fails_instead_of_starting_a_round(self):
        (self.root / "seed").mkdir()
        completed, workspace, _ = self.seed(1, "codex")
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(list((workspace / "src").iterdir()), [])


class DemoTests(Temporary):
    def test_the_demo_texts_call_the_role_a_base_model(self):
        """What the demo shows a person: its workflow file, the harnesses and rationales its
        stand-in proposer writes, the library note and the error of a harness that crashes."""
        spec = importlib.util.spec_from_file_location("demo_stand_in", UI / "demo" / "stand_in.py")
        stand_in = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(stand_in)
        texts = {"note": stand_in.NOTE, "row": stand_in.ROW}
        for iteration in (2, 3, 4):  # The three designs, one after the other.
            files, rationale = stand_in.design(iteration, "")
            texts[f"rationale {iteration}"] = rationale
            texts.update({f"{iteration}/{name}": text for name, text in files.items()})
        crashing = stand_in.design(2, "crash2")[0]["harness.py"]
        texts["crashing harness"] = crashing
        config = server.App._write_demo(self.root / "demo", sys.executable, rounds=1, problems=1)
        workflow = config.read_text(encoding="utf-8")
        # The paths of this checkout and of Python are not demo text, and may say anything.
        for place in (str(ROOT), sys.executable):
            workflow = workflow.replace(place, "").replace(json.dumps(place)[1:-1], "")
        texts["workflow"] = workflow
        for name, text in texts.items():
            self.assertNotIn("student", text.lower(), name)
        self.assertIn("calling a base model", crashing)
        self.assertIn("the second base model", texts["3/harness.py"])

    @needs_runner
    def test_the_demo_programs_drive_a_whole_search(self):
        """The demo as the UI writes it: the real run.py, the real seed harness (one goal run of
        the problem, which talks to the app-server stand-in), the real judge code and, when codex
        is on PATH, the real `codex sandbox` (which calls no model). Only the models are the
        stand-ins of ui/demo. Four rounds show every selection rule and every verdict."""
        config = server.App._write_demo(
            self.root / "demo", sys.executable, rounds=4, problems=4, workers=2
        )
        done = subprocess.run(
            [sys.executable, "-B", "run.py", "search", "--config", str(config)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
            env=dict(os.environ, MH_DEMO_SPEED="0"),
        )
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        base, memory = config.parent, config.parent / "memory"
        rounds = json.loads((base / "run" / "rounds.json").read_text(encoding="utf-8"))
        self.assertEqual([entry["status"] for entry in rounds], ["complete"] * 4)
        rules = [entry["decision"]["rule"] for entry in rounds]
        self.assertEqual(rules[:3], ["first", "solved", "cost"])
        # Equal tokens; time (and then memory, the last tie-breaker) is noise without pauses.
        self.assertIn(rules[3], ("time", "memory", "tie"))
        reasons = " ".join(entry["decision"]["reason"] for entry in rounds)
        self.assertNotIn("$", reasons)
        # Round 1 is the seed, copied rather than proposed: one goal session per problem, whose
        # turns (one to three, by the difficulty of the problem) the app-server stand-in plays.
        self.assertTrue((memory / "harness1" / "seed.json").is_file())
        self.assertEqual(list((memory / "harness1").glob("proposal-*")), [])
        solvers = {
            path.parts[-4]: path.parent
            for path in (memory / "harness1").glob("problem_*/evaluation_*/solver-001/result.json")
        }
        self.assertEqual(len(solvers), 4)
        for name, folder in solvers.items():
            with self.subTest(problem=name):
                self.assertEqual((folder / "harness.log").read_text(encoding="utf-8"), "")
                self.assertEqual(json.loads((folder / "result.json").read_text())["calls"], 1)
                goal = json.loads((folder / "call-001" / "goal.json").read_text(encoding="utf-8"))
                self.assertTrue(goal["thread_id"] and goal["mode"])
                self.assertEqual(goal["status"], "complete")
        turns = {
            name: len(json.loads((folder / "call-001" / "goal.json").read_text())["turns"])
            for name, folder in solvers.items()
        }
        self.assertEqual(turns["problem_tournament-path"], 1)
        self.assertEqual(turns["problem_pigeonhole-divisors"], 3)
        results = [
            json.loads(path.read_text(encoding="utf-8"))
            for path in memory.glob("harness*/problem_*/evaluation_*/result.json")
        ]
        self.assertEqual(
            {result["category"] for result in results}, {"PASS", "PASS_WITH_FIX", "REJECT"}
        )
        self.assertTrue(all(result["usage"]["gpt-6.1-sol"]["calls"] for result in results))
        self.assertTrue(any(result["usage"]["claude-opus-5-5"]["calls"] for result in results))
        sandbox = "codex" if os.name != "nt" and shutil.which("codex") else "none"
        solvers = memory.glob("harness*/problem_*/evaluation_*/solver-001/result.json")
        self.assertEqual({json.loads(path.read_text())["sandbox"] for path in solvers}, {sandbox})
        judged = list((base / "run" / "judge").glob("*/*/*/judge-001/attempt-1/request.json"))
        self.assertEqual(len(judged), len(results))
        self.assertEqual({json.loads(path.read_text())["role"] for path in judged}, {"judge"})
        self.assertTrue((base / "run" / "best" / "harness.py").is_file())
        self.assertTrue((base / "papers" / "notes" / "demo-verify-and-revise.md").is_file())
        context = json.loads((base / "run" / "workspace" / "context.json").read_text())
        self.assertEqual(context["answers"]["tree-edges"], ["tree-edges.md"])
        # The proposer is the Claude Code stand-in with ultracode: the same record as a real Claude
        # Code proposal, with a sub-agent in the stream, and the ledger reads it back as one.
        proposals = sorted(memory.glob("harness*/proposal-*"))
        self.assertEqual(len(proposals), 3)
        for folder in proposals:
            request = json.loads((folder / "request.json").read_text())
            self.assertEqual(
                (request["backend"], request["role"], request["ultracode"]),
                ("claude", "proposer", True),
            )
            self.assertTrue((folder / "prompt.txt").read_text().startswith("ultracode\n"))
            events = [
                json.loads(line) for line in (folder / "stdout.jsonl").read_text().splitlines()
            ]
            self.assertTrue(any(event.get("parent_tool_use_id") for event in events))
            self.assertEqual([e["type"] for e in events].count("result"), 1)
            sources = json.loads((folder / "research-sources.json").read_text())
            self.assertTrue(any(w["record"]["sub_agent"] for w in sources["web_events"]))
        run_id = json.loads((base / "run" / "run.json").read_text())["id"]
        books = ledger.price_books({run_id: str(base / "run")}, config.read_text())
        rows = [
            row
            for row in ledger.scan_memory(memory, runs={run_id: str(base / "run")}, books=books)
            if row["kind"] == "proposer"
        ]
        self.assertEqual(len(rows), 3)
        for row in rows:
            self.assertEqual(
                (row["backend"], row["fake"], row["status"], row["weights_source"]),
                ("claude", True, "ok", "workflow"),
            )
            self.assertGreater(row["tokens"]["weighted"], 0)
            self.assertEqual((row["sandbox"], row["network"]), ("claude", True))
        self.assertEqual(
            sum(row["tokens"]["total"] for row in rows),
            sum(
                sum(json.loads((folder / "usage.json").read_text())[0]["usage"][key]
                    for key in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens", "output_tokens"))
                for folder in proposals
            ),
        )  # fmt: skip


if __name__ == "__main__":
    unittest.main()
