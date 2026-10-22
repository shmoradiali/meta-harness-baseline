"""Offline tests for the HTTP API in ui/server.py. No model, provider or network is involved.

    python -m unittest discover -s ui/tests -p test_server.py -v

The workflow files are the shipped one made offline (fakerun.write: every model a stand-in, every
folder inside a temporary folder), and the runs are real `run.py` runs on those stand-ins. Nothing
here starts a search through the UI unless it says so: where a test goes through `/api/job/start`,
either the job manager's `start` is replaced by a recorder first, or the job is a run of stand-ins
in a temporary folder.
"""

import contextlib
import http.client
import io
import json
import os
import re
import shutil
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock
from pathlib import Path

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
sys.path.insert(0, str(ROOT / "runner"))
sys.path.append(str(UI))
sys.path.append(str(UI / "tests"))

import fakerun
import jobs
import server
import settings
from support import ServerCase, write, write_json


class ConnectionTests(ServerCase):
    """Rejected requests, unexpected errors and dropped connections."""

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
        body = json.dumps({"config": str(self.config()), "format": "csv"})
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
        terminal = io.StringIO()
        with contextlib.redirect_stderr(terminal):
            self.assertEqual(
                self.get("/api/job/log", id="x", offset="abc"),
                (400, {"error": "'offset' must be a whole number."}),
            )
            self.assertEqual(self.get("/api/file", path="a\x00b")[0], 400)
            self.assertEqual(self.get("/api/workflow", path="a\x00b.yaml")[0], 400)
            self.assertEqual(self.post("/api/export", config=["w.yaml"])[0], 400)
            self.assertEqual(self.post("/api/workflow/preview", path=["x"])[0], 400)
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


class AccessTests(ServerCase):
    """Who may read what: the token, the page's own files, and only the folders a workflow names."""

    def test_the_api_needs_the_token_and_the_local_host_name(self):
        self.assertEqual(self.request("GET", "/api/bootstrap", token=False)[0], 401)
        self.assertEqual(self.request("GET", "/api/bootstrap", headers={"Host": "evil.example"})[0], 403)
        self.assertEqual(self.get("/api/bootstrap")[0], 200)

    def test_static_files_cannot_escape_their_folder(self):
        for path in ("/static/../server.py", "/../server.py", "/static/%2e%2e/server.py"):
            status, _ = self.request("GET", path)
            self.assertEqual(status, 404, path)
        status, page = self.request("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("main.js", page)

    def test_files_outside_the_known_folders_are_refused(self):
        outside = write(Path(settings.STATE_DIR).parent / "outside" / "secret.txt", "no")
        self.assertEqual(self.get("/api/file", path=str(outside))[0], 403)
        config = self.config()
        self.ok("/api/workflow", path=str(config))
        inside = self.root / "jobs" / "x.md"
        write(inside, "statement")
        self.assertEqual(self.ok("/api/file", path=str(inside))["text"], "statement")
        self.assertEqual(self.get("/api/file", path="/etc/passwd")[0], 403)

    def test_a_workflow_cannot_open_the_whole_disk_or_the_home_folder_to_the_file_reader(self):
        home = os.path.expanduser("~")
        for folder in ("/", home, str(ROOT), str(Path(home).parent)):
            with self.subTest(folder=folder):
                self.assertFalse(self.app.allow(folder))
        self.assertTrue(self.app.allow(str(self.root / "somewhere")))

    def test_the_bootstrap_lists_the_files_the_models_and_the_efforts(self):
        boot = self.ok("/api/bootstrap")
        self.assertEqual(boot["efforts"], ["low", "medium", "high", "xhigh", "max"])
        self.assertIn("claude-opus-5-5", boot["model_suggestions"]["claude"])
        self.assertTrue(boot["model_suggestions"]["codex"])
        for gone in ("schema", "student_defaults"):
            self.assertNotIn(gone, boot)
        self.assertTrue(any(item["template"] for item in boot["configs"]))

    def test_the_bootstrap_gives_the_efforts_of_each_program_and_of_each_codex_model(self):
        """Low to max for every program (Codex also takes ultra, which the pages do not offer); each Codex model offers
        those of them that its models_cache.json lists."""
        cache = {"models": [
            {"slug": "gpt-x", "visibility": "list", "supported_reasoning_levels": [
                {"effort": name} for name in ("low", "medium", "high", "xhigh", "max", "ultra")]},
            {"slug": "gpt-y", "visibility": "list", "supported_reasoning_levels": [{"effort": "low"}, {"effort": "max"}]},
        ]}  # fmt: skip
        write_json(self.root / "codex-home" / "models_cache.json", cache)
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / "codex-home")}):
            boot = self.ok("/api/bootstrap")
        self.assertEqual(boot["efforts"], ["low", "medium", "high", "xhigh", "max"])
        self.assertEqual(boot["efforts_by_backend"], {
            "codex": ["low", "medium", "high", "xhigh", "max"], "claude": ["low", "medium", "high", "xhigh", "max"]})
        self.assertEqual(boot["model_efforts"], {"gpt-x": ["low", "medium", "high", "xhigh", "max"], "gpt-y": ["low", "max"]})
        self.assertEqual(boot["model_suggestions"]["codex"], ["gpt-x", "gpt-y"])
        with mock.patch.dict(os.environ, {"CODEX_HOME": str(self.root / "no-codex")}):
            self.assertEqual(self.ok("/api/bootstrap")["model_efforts"], {})


class WorkflowApiTests(ServerCase):
    """/api/workflow, its text by key, preview, save and render: the file edited with every byte kept."""

    copy_repository = True

    def setUp(self):
        super().setUp()
        self.local = self.config("workflow.local.yaml")
        self.shipped = self.config("workflow.yaml")  # The shipped file of the swapped WORKFLOWS.

    def test_the_outline_has_the_file_s_own_comments_lines_and_text_figures(self):
        found = self.ok("/api/workflow", path=str(self.local))
        self.assertEqual(found["error"], None)
        self.assertEqual(found["read_only"], "")
        self.assertEqual(found["label"], "workflows/workflow.local.yaml")
        outline = found["outline"]
        self.assertEqual(sorted(outline["flows"]), ["research", "search"])
        search = outline["flows"]["search"]
        self.assertEqual([node["id"] for node in search["nodes"]], ["propose", "evaluate", "final_evaluate"])
        self.assertIn("round", search["nodes"][0]["comment"] + search["comment"])
        rounds = [field for field in search["fields"] if field["key"] == "rounds"][0]
        self.assertEqual((rounds["kind"], rounds["value"]), ("number", 2))
        text = [item for item in outline["texts"] if item["name"] == "proposer_prompt"][0]
        self.assertTrue(text["file"]["exists"])
        self.assertEqual(text["bytes"], len(Path(text["file"]["resolved"]).read_bytes()))  # the file's own size
        self.assertNotIn("text", text, "the texts themselves are not in the outline")
        self.assertEqual(found["stand_ins"]["judge"], True)
        self.assertTrue(found["demo"], "every model is a stand-in")
        self.assertEqual(len(found["sha256"]), 64)

    def test_an_edit_of_a_prompt_file_outside_the_ui_shows_in_the_outline_at_once(self):
        def figures():
            texts = self.ok("/api/workflow", path=str(self.local))["outline"]["texts"]
            return next(item for item in texts if item["name"] == "research_task")

        before = figures()
        (self.root / "prompts" / "research_task.md").write_text("A shorter task.\n", encoding="utf-8")
        after = figures()
        self.assertEqual((after["bytes"], after["lines"]), (len("A shorter task.\n"), 1))
        self.assertNotEqual(after["sha256"], before["sha256"])

    def test_the_shipped_file_says_it_is_shipped_and_a_file_that_is_not_yaml_gives_its_line(self):
        self.assertIn("shipped", self.ok("/api/workflow", path=str(self.shipped))["read_only"])
        bad = write(self.root / "workflows" / "bad.yaml", "version: 2\nfolders: [unclosed\n")
        found = self.ok("/api/workflow", path=str(bad))
        self.assertIsInstance(found["error"]["line"], int)
        self.assertEqual(found["outline"]["flows"], {})
        self.assertEqual(self.get("/api/workflow", path=str(self.root / "nope.yaml"))[0], 404)
        self.assertEqual(self.get("/api/workflow", path=str(self.root / "x.txt"))[0], 400)

    def test_a_text_comes_by_its_key_and_a_block_with_its_comments(self):
        task = self.ok("/api/workflow/text", path=str(self.local), key="texts.research_task")
        self.assertEqual(
            task["text"], (self.root / "prompts" / "research_task.md").read_text(encoding="utf-8")
        )
        self.assertEqual(len(task["sha256"]), 64)
        inline = self.ok("/api/workflow/text", path=str(self.local), key="texts.research_continue")
        self.assertIn("{papers_dir}", inline["text"])
        block = self.ok("/api/workflow/text", path=str(self.local), key="flows.search")["text"]
        self.assertIn("records: folders.run", block)
        self.assertIn("# PROVISIONAL", block)
        whole = self.ok("/api/workflow/text", path=str(self.local))["text"]
        self.assertEqual(whole, self.local.read_text(encoding="utf-8"))
        self.assertEqual(self.get("/api/workflow/text", path=str(self.local), key="texts.nope")[0], 404)
        self.assertEqual(self.get("/api/workflow/text", path=str(self.local), key="flows.nope")[0], 404)

    def test_preview_writes_nothing_and_shows_the_diff_of_the_yaml_and_of_each_prompt_file(self):
        before = self.local.read_bytes()
        prompt = self.root / "prompts" / "research_task.md"
        prompt_before = prompt.read_bytes()
        answer = self.posted(
            "/api/workflow/preview",
            path=str(self.local),
            changes={"flows.search.variables.rounds": 9, "texts.research_task": "A new task.\n"},
        )
        self.assertIn("-      rounds: 2", answer["diff"])
        self.assertIn("+      rounds: 9", answer["diff"])
        self.assertIn("prompts/research_task.md", answer["diff"])
        self.assertIn("+A new task.", answer["diff"])
        self.assertEqual(answer["files"], [{"name": "research_task", "path": str(prompt)}])
        self.assertEqual(answer["outline"]["flows"]["search"]["variables"]["rounds"], 9)
        self.assertIn("rounds: 9", answer["text"])
        self.assertEqual((self.local.read_bytes(), prompt.read_bytes()), (before, prompt_before))

    def test_save_keeps_every_byte_outside_the_edited_values_and_writes_prompt_files_exactly(self):
        before = self.local.read_text(encoding="utf-8")
        sha = self.ok("/api/workflow", path=str(self.local))["sha256"]
        typed = "Typed in the page\r\nwith a CRLF and pi \u03c0\n\n"
        answer = self.posted(
            "/api/workflow/save",
            path=str(self.local),
            base_sha256=sha,
            changes={
                "flows.search.variables.rounds": 5,
                "models.judge.effort": "high",
                "texts.research_task": typed,
            },
        )
        self.assertTrue(answer["saved"])
        self.assertEqual(answer["files"], ["research_task"])
        after = self.local.read_text(encoding="utf-8")
        old, new = before.splitlines(), after.splitlines()
        self.assertEqual(len(old), len(new))
        changed = [(a, b) for a, b in zip(old, new) if a != b]
        self.assertEqual(len(changed), 2, changed)
        self.assertEqual(answer["sha256"], settings.sha256(after))
        self.assertEqual((self.root / "prompts" / "research_task.md").read_bytes(), typed.encode("utf-8"))
        self.assertEqual(self.ok("/api/workflow", path=str(self.local))["sha256"], answer["sha256"])
        # A change of every text with itself, as the page's Texts tab makes by accident, changes nothing.
        again = self.posted(
            "/api/workflow/save", path=str(self.local), base_sha256=answer["sha256"], changes={"models.judge.effort": "high"}
        )
        self.assertEqual(again["sha256"], answer["sha256"])

    def test_a_stale_page_never_overwrites_a_file_that_changed_on_disk(self):
        sha = self.ok("/api/workflow", path=str(self.local))["sha256"]
        self.local.write_text(self.local.read_text(encoding="utf-8") + "\n# edited elsewhere\n", encoding="utf-8")
        status, answer = self.post(
            "/api/workflow/save", path=str(self.local), base_sha256=sha, changes={"flows.search.variables.rounds": 3}
        )
        self.assertEqual(status, 409)
        self.assertIn("changed on disk", answer["error"])
        self.assertIn("# edited elsewhere", self.local.read_text(encoding="utf-8"))
        self.assertIn("rounds: 2", self.local.read_text(encoding="utf-8"))

    def test_a_shipped_file_is_written_only_after_a_confirmation(self):
        sha = self.ok("/api/workflow", path=str(self.shipped))["sha256"]
        body = {"path": str(self.shipped), "base_sha256": sha, "changes": {"flows.search.variables.rounds": 3}}
        status, answer = self.post("/api/workflow/save", **body)
        self.assertEqual(status, 409)
        self.assertIn("shipped", answer["error"])
        self.assertIn("rounds: 2", self.shipped.read_text(encoding="utf-8"))
        self.posted("/api/workflow/save", confirm_shipped=True, **body)
        self.assertIn("rounds: 3", self.shipped.read_text(encoding="utf-8"))

    def test_save_as_writes_a_new_file_in_workflows_and_never_over_another(self):
        sha = self.ok("/api/workflow", path=str(self.local))["sha256"]
        answer = self.posted(
            "/api/workflow/save",
            path=str(self.local),
            base_sha256=sha,
            changes={"flows.search.variables.rounds": 8},
            save_as="workflow.mine.yaml",
        )
        mine = self.root / "workflows" / "workflow.mine.yaml"
        self.assertEqual(answer["path"], str(mine))
        self.assertIn("rounds: 8", mine.read_text(encoding="utf-8"))
        self.assertIn("rounds: 2", self.local.read_text(encoding="utf-8"), "the original is untouched")
        status, refused = self.post(
            "/api/workflow/save", path=str(self.local), base_sha256=sha, save_as="workflow.mine.yaml"
        )
        self.assertEqual(status, 409)
        self.assertEqual(
            self.post("/api/workflow/save", path=str(self.local), save_as="../evil.yaml")[0], 400
        )
        self.posted(
            "/api/workflow/save", path=str(self.local), save_as="workflow.mine.yaml", overwrite=True
        )

    def test_the_yaml_tab_is_saved_exactly_as_typed_with_its_warnings(self):
        sha = self.ok("/api/workflow", path=str(self.local))["sha256"]
        typed = self.local.read_text(encoding="utf-8").replace("rounds: 2", "rounds: 4") + "# a note\r\n"
        preview = self.posted("/api/workflow/preview", path=str(self.local), text=typed)
        self.assertEqual(preview["text"], typed)
        self.assertIn("+      rounds: 4", preview["diff"])
        saved = self.posted("/api/workflow/save", path=str(self.local), base_sha256=sha, text=typed)
        self.assertEqual(self.local.read_bytes(), typed.encode("utf-8"))
        broken = self.posted("/api/workflow/preview", path=str(self.local), text="version: 2\nfolders: [x\n")
        self.assertIsInstance(broken["outline"]["error"]["line"], int)
        self.assertEqual(saved["sha256"], settings.sha256(typed))

    def test_an_edit_that_cannot_be_made_exactly_is_refused_with_its_reason(self):
        status, answer = self.post(
            "/api/workflow/preview", path=str(self.local), changes={"flows.search.variables.rounds.deeper.x": 1}
        )
        self.assertEqual(status, 400)
        self.assertTrue(answer["error"])
        status, answer = self.post(
            "/api/workflow/preview", path=str(self.local), blocks={"flows.search": "start: [unclosed"}
        )
        self.assertEqual(status, 400)
        self.assertEqual(self.post("/api/workflow/preview", path=str(self.local), changes=[1])[0], 200)

    def test_a_prompt_file_outside_the_repository_and_the_workflow_folder_is_not_written(self):
        elsewhere = Path(settings.STATE_DIR).parent.parent / "elsewhere-prompts"
        self.addCleanup(lambda: elsewhere.exists() and elsewhere.rmdir())
        text = self.local.read_text(encoding="utf-8").replace("../prompts/research_task.md", str(elsewhere / "x.md"))
        self.local.write_text(text, encoding="utf-8")
        sha = self.ok("/api/workflow", path=str(self.local))["sha256"]
        status, answer = self.post(
            "/api/workflow/save", path=str(self.local), base_sha256=sha, changes={"texts.research_task": "x\n"}
        )
        self.assertEqual(status, 403)
        self.assertIn("For safety", answer["error"])

    def test_render_fills_the_placeholders_with_the_runners_own_function(self):
        answer = self.posted(
            "/api/workflow/render",
            path=str(self.local),
            text="research_prompt",
            values={"task": "prove {it}", "keep_top": 4},
        )
        self.assertIn("prove {it}", answer["text"])
        self.assertNotIn("{keep_top}", answer["text"])
        self.assertIn(str(self.root / "papers"), answer["text"])
        self.assertEqual(answer["bytes"], len(answer["text"].encode("utf-8")))
        draft = self.posted(
            "/api/workflow/render", path=str(self.local), text="research_prompt", values={"task": "T"}, template="Draft {task}"
        )
        self.assertEqual(draft["text"], "Draft T")
        self.assertEqual(self.post("/api/workflow/render", path=str(self.local), text="nope")[0], 404)
        self.assertEqual(self.post("/api/workflow/render", path=str(self.local), text="x", values=[1])[0], 400)


class PlanTests(ServerCase):
    """/api/plan is `run.py check --json`: no model call, nothing written."""

    def test_the_plan_is_what_run_py_check_says(self):
        config = self.config(rounds=3)
        plan = self.ok("/api/plan", path=str(config))
        self.assertTrue(plan["ok"])
        search = plan["flows"]["search"]
        self.assertEqual(search["records"], str(self.root / "runs" / "search"))
        self.assertEqual(search["next"], {"round": 1, "node": "propose", "step": "use_seed"})
        self.assertEqual(search["rounds"], 3)
        self.assertIn("Propose", search["summary"])
        self.assertEqual(plan["problems"]["count"], 3)
        steps = [entry["step"] for entry in plan["calls"]["per_round"]]
        self.assertEqual(steps, ["proposal", "evaluation.solver", "evaluation.judge"])
        self.assertEqual(plan["runner"], fakerun.python())
        self.assertFalse((self.root / "runs").exists(), "check writes nothing")

    def test_a_file_that_is_not_yaml_is_not_ok_and_says_where(self):
        bad = write(self.root / "workflows" / "bad.yaml", "version: 2\nfolders: [unclosed\n")
        plan = self.ok("/api/plan", path=str(bad))
        self.assertFalse(plan["ok"])
        self.assertIsInstance(plan["error"]["line"], int)

    def test_the_plan_is_cached_for_a_few_seconds_and_fresh_when_asked(self):
        calls = []
        real = server.subprocess.run

        def counting(argv, *args, **options):
            if "check" in argv:  # Not the probe of the interpreters or the CLIs' versions.
                calls.append(list(argv))
            return real(argv, *args, **options)

        self.swap(server.subprocess, "run", counting)
        config = self.config()
        self.ok("/api/plan", path=str(config))
        self.ok("/api/plan", path=str(config))
        self.assertEqual(len(calls), 1)
        self.ok("/api/plan", path=str(config), fresh=1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][-3:], ["--config", str(config), "--json"])
        self.assertTrue(calls[0][2].endswith("run.py") and calls[0][3] == "check")

    def test_what_changed_since_the_last_start_is_a_note_of_the_plan_not_a_warning(self):
        config = self.config(rounds=2)
        self.run_flow(config, "search", pause_after=1)
        sha = self.ok("/api/workflow", path=str(config))["sha256"]
        self.posted(
            "/api/workflow/save",
            path=str(config),
            base_sha256=sha,
            changes={"models.judge.effort": "high", "flows.search.variables.rounds": 4},
        )
        plan = self.ok("/api/plan", path=str(config), fresh=1)
        changed = plan["changed_since_last_start"]
        self.assertTrue(any("models.judge.effort" in line for line in changed), changed)
        self.assertTrue(any("rounds" in line for line in changed), changed)
        self.assertFalse(any("changed" in warning["text"] and "since" in warning["text"] for warning in plan["warnings"]))
        self.assertEqual(plan["flows"]["search"]["state"]["reason"], "requested")


class JobStartTests(ServerCase):
    """What the buttons run: `runner/run.py <flow> --config F ...`, detached, never refused for a warning."""

    def test_start_runs_run_py_search_with_the_pause_after_round(self):
        started = self.record_starts()
        config = self.config()
        self.posted("/api/job/start", kind="search", config=str(config), pause_after=2)
        job = started[0]
        self.assertEqual(job["kind"], "search")
        self.assertEqual(
            job["argv"],
            [fakerun.python(), "-B", str(ROOT / "runner" / "run.py"), "search", "--config", str(config.resolve()), "--pause-after", "2"],
        )
        self.assertEqual(Path(job["cwd"]), ROOT)
        self.assertEqual(job["key"], "run:" + jobs.folder_key(self.root / "runs" / "search"))
        self.assertEqual(job["meta"]["run_dir"], str(self.root / "runs" / "search"))
        self.assertEqual(job["meta"]["pause_late_after_seconds"], 150.0)
        self.assertEqual(job["env"]["MH_DEMO_SPEED"], "1", "the models are stand-ins: they are paced")
        self.posted("/api/job/start", kind="search", config=str(config))
        self.assertNotIn("--pause-after", started[1]["argv"])
        self.assertEqual(self.post("/api/job/start", kind="search", config=str(config), pause_after=0)[0], 400)
        self.assertEqual(self.post("/api/job/start", kind="search", config=str(config), pause_after="x")[0], 400)

    def test_the_pause_late_after_number_follows_the_workflow_file(self):
        started = self.record_starts()
        config = self.config(**{"runner.retries.pause_grace_seconds": 200})
        self.posted("/api/job/start", kind="search", config=str(config))
        self.assertEqual(started[0]["meta"]["pause_late_after_seconds"], 260.0)
        self.assertEqual(self.ok("/api/state", config=str(config))["pause_late_after_seconds"], 260.0)

    def test_research_runs_run_py_research_and_new_starts_a_new_session(self):
        started = self.record_starts()
        config = self.config()
        self.posted("/api/job/start", kind="research", config=str(config))
        self.posted("/api/job/start", kind="research", config=str(config), new=True)
        self.assertEqual(started[0]["argv"][3:6], ["research", "--config", str(config.resolve())])
        self.assertNotIn("--new", started[0]["argv"])
        self.assertEqual(started[1]["argv"][-1], "--new")
        self.assertIsNone(started[0].get("key"), "a research session is never refused for another")
        self.assertEqual(started[0]["meta"]["research_dir"], str(self.root / "runs" / "research"))
        self.assertEqual(self.post("/api/job/start", kind="research", config=str(config), new="yes")[0], 400)

    def test_check_runs_run_py_check_and_a_file_that_is_not_yaml_starts_nothing(self):
        started = self.record_starts()
        config = self.config()
        self.posted("/api/job/start", kind="check", config=str(config))
        self.assertEqual(started[0]["argv"][3:5], ["check", "--config"])
        bad = write(self.root / "workflows" / "bad.yaml", "version: 2\nfolders: [unclosed\n")
        status, answer = self.post("/api/job/start", kind="search", config=str(bad))
        self.assertEqual(status, 400)
        self.assertTrue(answer["error"])
        self.assertEqual(self.post("/api/job/start", kind="nothing", config=str(config))[0], 400)
        self.assertEqual(len(started), 1)

    def test_the_old_job_kinds_are_gone(self):
        started = self.record_starts()
        config = self.config()
        for kind in ("resume", "add_problems", "solve", "judge"):
            self.assertEqual(self.post("/api/job/start", kind=kind, config=str(config))[0], 400, kind)
        self.assertEqual(started, [])

    def test_a_search_is_not_refused_for_what_the_records_or_the_file_hold(self):
        """Warnings, never refusals: a folder with a run in it, files that are not a run, a v1 run next to it."""
        started = self.record_starts()
        config = self.config()
        records = self.root / "runs" / "search"
        write(records / "notes.txt", "someone's file")
        self.posted("/api/job/start", kind="search", config=str(config))
        write_json(records / "run.json", {"id": "old", "iterations": 10})  # A run of the old format.
        write_json(records / "paused.json", {"after_round": 1, "iterations": 10})
        self.posted("/api/job/start", kind="search", config=str(config))
        self.assertEqual(len(started), 2)

    def test_a_search_that_is_running_in_the_folder_is_refused_by_the_lock_only(self):
        started = self.record_starts()
        config = self.config()
        records = self.root / "runs" / "search"
        with HeldLock(records / ".lock"):
            status, answer = self.post("/api/job/start", kind="search", config=str(config))
            self.assertEqual(status, 409)
            self.assertIn("already working in this records folder", answer["error"])
            self.assertEqual(self.posted("/api/job/start", kind="research", config=str(config))["status"], "running")
        self.assertEqual(len(started), 1)
        self.posted("/api/job/start", kind="search", config=str(config))
        self.assertEqual(len(started), 2)

    def test_a_demo_gets_the_trash_of_its_own_and_other_files_do_not(self):
        started = self.record_starts()
        demo_base = self.root / "demo"
        demo = server.App._write_demo(demo_base, fakerun.python(), rounds=2, problems=1, workers=1, sandbox=False)
        self.posted("/api/job/start", kind="research", config=str(demo))
        self.assertEqual(started[0]["env"]["MH_TRASH_DIR"], str(demo_base / "trash"))
        started.clear()
        local = self.config(flavor="tests")
        self.posted("/api/job/start", kind="research", config=str(local))
        # The test files are stand-ins as well (the files of tests/), but they are not in runs/ui-demo.
        self.assertTrue(self.app.context(local)["demo"])


class HeldLock:
    """An flock on a file, held as run.py holds its records folder's lock (pid and time inside)."""

    def __init__(self, path):
        self.path = Path(path)

    def __enter__(self):
        import fcntl

        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.handle = open(self.path, "a+", encoding="utf-8")
        fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write(f"{os.getpid()}\n2026-10-07T10:00:00+02:00\n")
        self.handle.flush()
        return self

    def __exit__(self, *exc):
        self.handle.close()


class PauseAfterTests(ServerCase):
    def test_a_planned_pause_is_written_moved_and_cleared_while_the_search_runs(self):
        config = self.config()
        records = self.root / "runs" / "search"
        self.assertEqual(self.posted("/api/run/pause-after", config=str(config), round=3), {"round": 3})
        planned = json.loads((records / "pause-after.json").read_text(encoding="utf-8"))
        self.assertEqual(planned["round"], 3)
        self.assertRegex(planned["at"], r"^20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        self.posted("/api/run/pause-after", config=str(config), round=5)
        self.assertEqual(json.loads((records / "pause-after.json").read_text())["round"], 5)
        self.assertEqual(self.posted("/api/run/pause-after", config=str(config), round=None), {"round": None})
        self.assertFalse((records / "pause-after.json").exists())
        self.posted("/api/run/pause-after", config=str(config), round=None)  # Clearing twice is fine.
        for bad in (0, -1, "x", 1.5):
            self.assertEqual(self.post("/api/run/pause-after", config=str(config), round=bad)[0], 400, bad)

    def test_the_runner_pauses_where_the_page_planned_it(self):
        config = self.config(rounds=3)
        self.posted("/api/run/pause-after", config=str(config), round=2)
        output = self.run_flow(config, "search")
        self.assertIn("Paused after round 2", output)
        state = self.ok("/api/state", config=str(config))["run"]
        self.assertEqual((state["now"]["state"], state["now"]["reason"], state["after_round"]), ("paused", "requested", 2))
        self.assertIsNone(state["pause_after"], "the file is removed once the pause was made")
        plan = self.ok("/api/plan", path=str(config), fresh=1)
        self.assertEqual(plan["flows"]["search"]["next"]["round"], 3)


ISO_TIME = r"^20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$"
BUSY = "A run.py works in this records folder: pause it first."
RUN_KEYS = ["name", "folder", "current", "format", "state", "now", "cancelled", "created", "last",
            "after_round", "rounds", "lock_pid", "workflow"]
ROUND_KEYS = ["round", "problems", "solved", "pass", "pass_with_fix", "partial", "reject", "harness_failures",
              "discarded", "limit_exceeded", "tokens_weighted", "seconds", "expected_performance",
              "performance_answer", "performance_proof", "expected_cost", "expected_cost_usd"]


class RunsTests(ServerCase):
    """Named runs (RUNS_HISTORY.md): Cancel leaves a run where it is, with its cancelled.json; History
    (/api/runs, /api/runs/view) lists every run of the runs folder (the folder that holds folders.run);
    Delete moves one run to archive/deleted-runs/ and is the only way a run leaves the runs folder. The
    archive is the temporary folder's: server.ROOT is patched, so nothing is written in the checkout."""

    def setUp(self):
        super().setUp()
        self.runs = self.root / "runs"
        patched = mock.patch.object(server, "ROOT", self.root)
        patched.start()
        self.addCleanup(patched.stop)

    def paused_run(self, **options):
        """The workflow file, once run.py search paused after round 1 in runs/search."""
        config = self.config(**options)
        self.run_flow(config, "search", pause_after=1)
        return config

    def old_run(self, name="tcs"):
        """A run of the old format (v1) in the runs folder: run.json, paused.json and rounds.json."""
        folder = self.runs / name
        write_json(folder / "run.json", {"id": "5b87", "identity": {}})
        write_json(folder / "paused.json", {"after_round": 1, "next_round": 2, "iterations": 10,
                                            "reason": "interrupted", "at": "2026-10-07T21:33:41+00:00"})
        figures = {"problems": 20, "solved": 10, "pass": 10, "pass_with_fix": 0, "reject": 0,
                   "harness_failures": 0, "limit_exceeded": 10, "tokens_weighted": 139455509.6,
                   "seconds": 533852.3, "mean_score": 0.5}
        write_json(folder / "rounds.json", [{"iteration": 1, "challenger_scores": figures}])
        return folder

    def not_runs(self):
        """What the runs folder holds besides runs: the research flow's records folder (with a now.json
        of its own, so that only its name keeps it out), folders and files of anything else, a folder
        whose run.json says version 2 but has no now.json, and a link to a run."""
        write_json(self.runs / "research" / "now.json", {"state": "finished"})
        write_json(self.runs / "research" / "20261008-101500" / "now.json", {"state": "finished"})
        write(self.runs / "notes" / "readme.txt", "notes")
        (self.runs / "empty").mkdir()
        write_json(self.runs / "v2-without-now" / "run.json", {"version": 2, "id": "x"})
        write(self.runs / "launch.log", "a log")
        os.symlink(self.runs / "search", self.runs / "link")

    # ------------------------------------------------------------------ Cancel
    def test_cancel_writes_its_marker_moves_nothing_and_says_the_same_the_second_time(self):
        config = self.paused_run()
        records = self.runs / "search"
        before = sorted(path.relative_to(records) for path in records.rglob("*"))
        now = (records / "now.json").read_bytes()
        self.ok("/api/plan", path=str(config))  # cached for a few seconds ...
        asked = set(self.app.plans)
        answer = self.posted("/api/run/cancel", config=str(config))
        marker = answer["cancelled"]
        self.assertEqual(answer["folder"], str(records))
        self.assertEqual(sorted(marker), ["after_round", "at", "by", "state"])
        self.assertEqual((marker["by"], marker["after_round"], marker["state"]), ("web UI", 1, "paused (requested)"))
        self.assertRegex(marker["at"], ISO_TIME)
        self.assertEqual(json.loads((records / "cancelled.json").read_text(encoding="utf-8")), marker)
        # The run stays where it was, whole: only the marker is new, and nothing went to an archive.
        after = sorted(path.relative_to(records) for path in records.rglob("*"))
        self.assertEqual(after, sorted(before + [Path("cancelled.json")]))
        self.assertEqual((records / "now.json").read_bytes(), now)
        self.assertFalse((self.root / "archive").exists())
        # Cancelling again changes nothing: the marker that is there is the answer.
        written = (records / "cancelled.json").read_bytes()
        self.assertEqual(self.posted("/api/run/cancel", config=str(config)), answer)
        self.assertEqual((records / "cancelled.json").read_bytes(), written)
        # The page sees it in the state, and the plan is asked again (... and not once the run was cancelled).
        self.assertEqual(self.ok("/api/state", config=str(config))["run"]["cancelled"], marker)
        self.ok("/api/plan", path=str(config))
        self.assertTrue(set(self.app.plans) - asked, "the plan of a cancelled run is not the cached one")

    def test_cancel_needs_a_run_and_waits_for_no_run_py(self):
        config = self.config()
        records = self.runs / "search"
        self.assertIsNone(self.ok("/api/state", config=str(config))["run"]["cancelled"])
        status, answer = self.post("/api/run/cancel", config=str(config))
        self.assertEqual((status, answer["error"]), (404, "There is no run to cancel."))
        self.posted("/api/run/pause-after", config=str(config), round=2)  # A folder that holds no run yet.
        self.assertEqual(self.post("/api/run/cancel", config=str(config))[0], 404)
        write_json(records / "now.json", {"state": "paused", "reason": "blocked", "round": 2, "after_round": 1})
        with HeldLock(records / ".lock"):
            status, answer = self.post("/api/run/cancel", config=str(config))
            self.assertEqual((status, answer["error"]), (409, BUSY))
        self.assertFalse((records / "cancelled.json").exists())
        marker = self.posted("/api/run/cancel", config=str(config))["cancelled"]
        self.assertEqual((marker["after_round"], marker["state"]), (1, "paused (blocked)"))
        # A run of the old format in folders.run can be cancelled as well.
        old = self.config(**{"folders.run": "../runs/tcs"})
        self.old_run("tcs")
        marker = self.posted("/api/run/cancel", config=str(old))["cancelled"]
        self.assertEqual((marker["after_round"], marker["state"]), (1, "old format"))
        self.assertTrue((self.runs / "tcs" / "rounds.json").is_file())

    def test_after_cancel_the_next_start_is_a_new_run_under_a_new_name(self):
        config = self.paused_run()
        old = self.runs / "search"
        self.posted("/api/run/cancel", config=str(config))
        # What the Start dialog does with a new run name: folders.run = the same prefix + the name.
        sha = self.ok("/api/workflow", path=str(config))["sha256"]
        self.posted("/api/workflow/save", path=str(config), base_sha256=sha, changes={"folders.run": "../runs/tcs3"})
        plan = self.ok("/api/plan", path=str(config), fresh=1)
        self.assertEqual(Path(plan["flows"]["search"]["records"]).resolve(), self.runs / "tcs3")
        self.assertEqual(plan["flows"]["search"]["next"]["round"], 1)
        self.run_flow(config, "search", pause_after=1)
        listing = self.ok("/api/runs", config=str(config))
        self.assertEqual(listing["current"], str(self.runs / "tcs3"))
        states = {entry["name"]: (entry["current"], entry["state"]) for entry in listing["runs"]}
        self.assertEqual(states, {"tcs3": (True, "paused"), "search": (False, "cancelled")})
        self.assertTrue((old / "rounds" / "01").is_dir(), "the cancelled run stays as it was")

    # ------------------------------------------------------------------ History
    def test_history_lists_every_run_of_the_runs_folder_newest_first(self):
        config = self.paused_run()
        records = self.runs / "search"
        # A copy of it, made long ago and cancelled; a run of the old format; and what is not a run.
        other = self.runs / "tcs2"
        shutil.copytree(records, other)
        run = json.loads((other / "run.json").read_text(encoding="utf-8"))
        write_json(other / "run.json", dict(run, created="2001-10-01T10:00:00+00:00"))
        marker = {"at": "2026-10-08T18:00:00+02:00", "by": "web UI", "after_round": 1, "state": "paused (requested)"}
        write_json(other / "cancelled.json", marker)
        self.old_run("tcs")
        self.not_runs()
        answer = self.ok("/api/runs", config=str(config))
        self.assertEqual(sorted(answer), ["current", "parent", "runs"])
        self.assertEqual((answer["parent"], answer["current"]), (str(self.runs), str(records)))
        # Newest first: the old run's folder was made now (it has no "created"), the copy long ago.
        self.assertEqual([entry["name"] for entry in answer["runs"]], ["tcs", "search", "tcs2"])
        found = {entry["name"]: entry for entry in answer["runs"]}
        for name, entry in found.items():
            self.assertEqual(sorted(entry), sorted(RUN_KEYS), name)
            self.assertEqual(entry["folder"], str(self.runs / name))
            self.assertRegex(entry["last"], ISO_TIME)
        search = found["search"]
        self.assertEqual((search["current"], search["format"], search["state"], search["after_round"]), (True, 2, "paused", 1))
        self.assertEqual((search["now"]["state"], search["now"]["reason"]), ("paused", "requested"))
        self.assertEqual((search["cancelled"], search["lock_pid"]), (None, None))
        self.assertEqual(search["created"], run["created"])
        self.assertTrue(os.path.samefile(search["workflow"], config))
        self.assertEqual([row["round"] for row in search["rounds"]], [1])
        self.assertEqual(sorted(search["rounds"][0]), sorted(ROUND_KEYS))
        self.assertEqual(search["rounds"][0]["problems"], 3)
        tcs2 = found["tcs2"]
        self.assertEqual((tcs2["current"], tcs2["format"], tcs2["state"], tcs2["cancelled"]), (False, 2, "cancelled", marker))
        self.assertEqual(tcs2["created"], "2001-10-01T10:00:00+00:00")
        tcs = found["tcs"]
        self.assertEqual((tcs["current"], tcs["format"], tcs["state"], tcs["now"]), (False, 1, "old", None))
        self.assertEqual((tcs["after_round"], tcs["workflow"], tcs["cancelled"]), (1, None, None))
        self.assertRegex(tcs["created"], ISO_TIME)
        figures = {"round": 1, "problems": 20, "solved": 10, "pass": 10, "pass_with_fix": 0, "reject": 0,
                   "harness_failures": 0, "limit_exceeded": 10, "tokens_weighted": 139455509.6, "seconds": 533852.3}
        figures.update(dict.fromkeys(set(ROUND_KEYS) - set(figures)))  # what an old run's rounds.json does not say
        self.assertEqual(tcs["rounds"], [figures])
        # A run.py at work in a run makes it running, cancelled or not.
        with HeldLock(other / ".lock"):
            entry = next(e for e in self.ok("/api/runs", config=str(config))["runs"] if e["name"] == "tcs2")
        self.assertEqual((entry["state"], entry["lock_pid"]), ("running", str(os.getpid())))

    def test_the_view_of_a_run_is_its_run_index_or_a_table_of_the_old_format(self):
        config = self.paused_run()
        records = self.runs / "search"
        self.old_run("tcs")
        self.not_runs()
        index = (records / "rounds" / "index.md").read_text(encoding="utf-8")
        self.assertTrue(index)
        view = self.ok("/api/runs/view", config=str(config), name="search")
        self.assertEqual(view, {"name": "search", "folder": str(records), "format": 2, "markdown": index})
        old = self.ok("/api/runs/view", config=str(config), name="tcs")
        self.assertEqual(sorted(old), ["folder", "format", "markdown", "name"])
        self.assertEqual((old["name"], old["folder"], old["format"]), ("tcs", str(self.runs / "tcs"), 1))
        self.assertIn("| round | problems | solved | pass | reject | limit_exceeded |\n|---|", old["markdown"])
        self.assertIn("\n| 1 | 20 | 10 | 10 | 0 | 10 |\n", old["markdown"])
        self.assertIn("Paused after round 1 of 10 (interrupted), 2026-10-07T21:33:41+00:00.", old["markdown"])
        # Only a name that the runs folder lists as a run: nothing else, no path.
        for bad in ("", ".", "..", "../runs/search", "search/", str(records), "nothing", "notes", "empty",
                    "research", "v2-without-now", "launch.log", "link", "SEARCH"):
            status, answer = self.get("/api/runs/view", config=str(config), name=bad)
            self.assertEqual(status, 404, bad)
            self.assertIn("There is no run", answer["error"])
        self.assertEqual(self.get("/api/runs/view", config=str(config), name="a\x00b")[0], 400)

    # ------------------------------------------------------------------ Delete
    def test_delete_moves_the_run_whole_to_the_archive_and_only_a_run(self):
        config = self.paused_run()
        records = self.runs / "search"
        self.old_run("tcs")
        self.not_runs()
        answer = self.posted("/api/run/delete", config=str(config), name="tcs")
        self.assertEqual(sorted(answer), ["moved_to", "was_current"])
        moved = Path(answer["moved_to"])
        self.assertEqual((moved.parent, answer["was_current"]), (self.root / "archive" / "deleted-runs", False))
        self.assertRegex(moved.name, r"^tcs-\d{8}-\d{6}$")
        self.assertFalse((self.runs / "tcs").exists())
        self.assertEqual(json.loads((moved / "rounds.json").read_text(encoding="utf-8"))[0]["iteration"], 1)
        self.assertTrue((moved / "paused.json").is_file() and (moved / "run.json").is_file(), "moved whole")
        note = json.loads((moved / "deleted.json").read_text(encoding="utf-8"))
        self.assertEqual(sorted(note), ["at", "by", "from"])
        self.assertEqual((note["from"], note["by"]), (str(self.runs / "tcs"), "web UI"))
        self.assertRegex(note["at"], ISO_TIME)
        self.assertEqual([entry["name"] for entry in self.ok("/api/runs", config=str(config))["runs"]], ["search"])
        # Not what is not a run (the research flow's records, a link, a path), not a run a run.py holds.
        for bad in ("tcs", "notes", "empty", "research", "v2-without-now", "launch.log", "link", "..",
                    "../runs/search", str(records), ""):
            status, answer = self.post("/api/run/delete", config=str(config), name=bad)
            self.assertEqual(status, 404, bad)
        self.assertTrue((self.runs / "research" / "20261008-101500" / "now.json").is_file())
        self.assertTrue((self.runs / "link").is_symlink() and (self.runs / "notes" / "readme.txt").is_file())
        with HeldLock(records / ".lock"):
            status, answer = self.post("/api/run/delete", config=str(config), name="search")
            self.assertEqual((status, answer["error"]), (409, BUSY))
        self.assertTrue((records / "now.json").is_file())
        # The current run may go too: folders.run then names a folder that is not there.
        answer = self.posted("/api/run/delete", config=str(config), name="search")
        self.assertTrue(answer["was_current"])
        self.assertFalse(records.exists())
        self.assertTrue((Path(answer["moved_to"]) / "rounds" / "01").is_dir())
        listing = self.ok("/api/runs", config=str(config))
        self.assertEqual((listing["current"], listing["runs"]), (str(records), []))
        self.assertEqual(self.ok("/api/state", config=str(config))["run"]["exists"], False)
        plan = self.ok("/api/plan", path=str(config), fresh=1)
        self.assertEqual(plan["flows"]["search"]["next"]["round"], 1)

    def test_two_runs_of_one_name_deleted_in_the_same_second_keep_both(self):
        config = self.config()
        real = time.strftime

        def same_second(form, *moment):
            return "20261008-120000" if form == "%Y%m%d-%H%M%S" else real(form, *moment)

        moved = []
        with mock.patch.object(server.time, "strftime", same_second):
            for number in (1, 2):
                write_json(self.runs / "twin" / "now.json", {"state": "finished", "round": number})
                moved.append(Path(self.posted("/api/run/delete", config=str(config), name="twin")["moved_to"]))
        self.assertEqual([path.name for path in moved], ["twin-20261008-120000", "twin-20261008-120000-2"])
        self.assertEqual([json.loads((path / "now.json").read_text())["round"] for path in moved], [1, 2])

    def test_cancel_and_delete_wait_for_a_search_that_is_starting(self):
        """A search this UI started a moment ago has not taken the folder's lock yet: Cancel, and
        Delete of the current run, answer 409 all the same, as Start does. Another run can go."""
        config = self.paused_run()
        records = self.runs / "search"
        shutil.copytree(records, self.runs / "tcs2")
        starting = [{"id": "j1", "kind": "search", "status": "running", "run_dir": str(records)}]
        self.swap(self.app.jobs, "running", lambda kinds=None: list(starting))
        status, answer = self.post("/api/run/cancel", config=str(config))
        self.assertEqual((status, answer["error"]), (409, BUSY))
        status, answer = self.post("/api/run/delete", config=str(config), name="search")
        self.assertEqual((status, answer["error"]), (409, BUSY))
        self.assertFalse((records / "cancelled.json").exists())
        self.assertTrue((records / "now.json").is_file())
        self.assertFalse(self.posted("/api/run/delete", config=str(config), name="tcs2")["was_current"])
        starting.clear()  # run.py has ended
        self.assertEqual(self.posted("/api/run/cancel", config=str(config))["folder"], str(records))

    def test_an_old_run_that_a_run_beside_it_was_imported_from_is_not_offered_again(self):
        """runs/tcs (the old format) was imported into runs/tcs2, which was then cancelled, and
        folders.run names a new, empty folder: neither /api/state nor the plan offers to import
        runs/tcs again, and History's View of it names the run it was imported as."""
        config = self.config(**{"folders.run": "../runs/tcs3"})
        old = self.old_run("tcs")
        copy = self.runs / "tcs2"
        write_json(copy / "now.json", {"state": "paused", "reason": "requested", "round": 2, "after_round": 1})
        record = {"version": 2, "id": "5b87", "flow": "search", "created": "2026-10-05T19:43:00+00:00"}
        write_json(copy / "run.json", dict(record, imported={"from_run": str(old), "by": "import_v1_run.py"}))
        write_json(copy / "cancelled.json", {"at": "2026-10-08T18:00:00+02:00", "by": "web UI", "after_round": 1,
                                             "state": "paused (requested)"})
        run = self.ok("/api/state", config=str(config))["run"]
        self.assertEqual((run["exists"], run["old_format_next_to_it"]), (False, None))
        plan = self.ok("/api/plan", path=str(config), fresh=1)
        self.assertEqual([item["text"] for item in plan["warnings"] if "old format" in item["text"]], [])
        self.assertIsNone(plan["flows"]["search"]["old_format_next_to_it"])
        view = self.ok("/api/runs/view", config=str(config), name="tcs")["markdown"]
        self.assertIn("run.py cannot continue it. It was imported as **tcs2**", view)
        # Without the import record, the state names it again, with the command that imports it.
        write_json(copy / "run.json", record)
        found = self.ok("/api/state", config=str(config))["run"]["old_format_next_to_it"]
        self.assertEqual(found["folder"], str(old))
        self.assertIn("--from-run runs/tcs --from-memory memory --to runs/tcs3", found["command"])
        view = self.ok("/api/runs/view", config=str(config), name="tcs")["markdown"]
        self.assertIn("run.py cannot continue it. `runner/import_v1_run.py` copies it", view)


class LibraryArchiveTests(ServerCase):
    """The archived libraries: listed newest first, and Restore brings one back into papers/."""

    def setUp(self):
        super().setUp()
        self.config_path = self.config()
        self.papers = self.root / "papers"
        self.archive = self.root / "archive" / "papers"

    def archived(self, name, files, at="2026-10-08T10:00:00+02:00"):
        folder = self.archive / name
        folder.mkdir(parents=True)
        for file, text in files.items():
            (folder / file).write_text(text, encoding="utf-8")
        (folder / "archived.json").write_text(json.dumps({"from": str(self.papers), "at": at, "names": sorted(files)}), encoding="utf-8")
        return folder

    def test_the_archive_lists_the_folders_newest_first_with_what_they_hold(self):
        self.archived("2026-10-08 10.00.00", {"index.md": "# Older\n", "a.pdf": "x"})
        self.archived("2026-10-08 12.00.00", {"index.md": "# Newer\n"})
        answer = self.ok("/api/library/archive", config=str(self.config_path))
        self.assertEqual(answer["folder"], str(self.archive))
        self.assertEqual([item["name"] for item in answer["items"]], ["2026-10-08 12.00.00", "2026-10-08 10.00.00"])
        newer, older = answer["items"]
        self.assertEqual((newer["names"], older["names"]), (["index.md"], ["a.pdf", "index.md"]))
        self.assertIn("# Newer", newer["index"])
        self.assertEqual(older["from"], str(self.papers))

    def test_no_archive_yet_is_an_empty_list(self):
        answer = self.ok("/api/library/archive", config=str(self.config_path))
        self.assertEqual((answer["exists"], answer["items"]), (False, []))

    def test_restore_archives_the_current_library_first_and_moves_the_old_one_back(self):
        self.papers.mkdir(exist_ok=True)
        (self.papers / ".gitkeep").write_text("")
        (self.papers / "index.md").write_text("# Current\n")
        old = self.archived("2026-10-08 10.00.00", {"index.md": "# Old\n", "a.pdf": "pdf"})
        answer = self.posted("/api/library/restore", config=str(self.config_path), name=old.name)
        self.assertEqual(answer["restored"], old.name)
        self.assertEqual((self.papers / "index.md").read_text(), "# Old\n")
        self.assertTrue((self.papers / "a.pdf").is_file() and (self.papers / ".gitkeep").is_file())
        self.assertFalse(old.exists(), "the restored folder left the archive")
        swapped = self.archive / answer["archived_current_as"]
        self.assertEqual((swapped / "index.md").read_text(), "# Current\n")
        self.assertEqual(json.loads((swapped / "archived.json").read_text())["names"], ["index.md"])

    def test_restore_leaves_papers_gitkeep_in_place(self):
        """git tracks papers/.gitkeep: it is not archived with the current papers, and an archived
        .gitkeep does not come back over it (it moves in only when papers/ has none)."""
        self.papers.mkdir(exist_ok=True)
        (self.papers / ".gitkeep").write_text("tracked\n")
        (self.papers / "index.md").write_text("# Current\n")
        old = self.archived("2026-10-08 10.00.00", {"index.md": "# Old\n", ".gitkeep": "archived\n"})
        answer = self.posted("/api/library/restore", config=str(self.config_path), name=old.name)
        self.assertEqual((self.papers / ".gitkeep").read_text(), "tracked\n")
        self.assertEqual(sorted(path.name for path in self.papers.iterdir()), [".gitkeep", "index.md"])
        self.assertFalse(old.exists())
        swapped = self.archive / answer["archived_current_as"]
        self.assertEqual(sorted(path.name for path in swapped.iterdir()), ["archived.json", "index.md"])
        (self.papers / ".gitkeep").unlink()
        newer = self.archived("2026-10-08 11.00.00", {".gitkeep": "archived\n"})
        self.posted("/api/library/restore", config=str(self.config_path), name=newer.name)
        self.assertEqual((self.papers / ".gitkeep").read_text(), "archived\n")

    def test_restore_into_an_empty_papers_folder_and_bad_names(self):
        old = self.archived("2026-10-08 10.00.00", {"index.md": "# Old\n"})
        answer = self.posted("/api/library/restore", config=str(self.config_path), name=old.name)
        self.assertIsNone(answer["archived_current_as"])
        self.assertEqual((self.papers / "index.md").read_text(), "# Old\n")
        for bad in ("", "..", "../papers", "nope", ".hidden"):
            self.assertEqual(self.post("/api/library/restore", config=str(self.config_path), name=bad)[0], 404, bad)


# A stand-in for runner/leftovers.py (the runner writes the real one): sweep() as agreed between the runner and the UI,
# answering from answers.json (by the run it is asked about, "*" for any other) and noting what it was asked.
STUB_LEFTOVERS = """
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def sweep(*, run=None, episode=None, call=None, folders=(), dry_run=False):
    asked = {"run": run, "episode": episode, "call": call, "folders": list(folders), "dry_run": dry_run}
    with open(os.path.join(HERE, "asked.jsonl"), "a", encoding="utf-8") as stream:
        stream.write(json.dumps(asked) + "\\n")
    with open(os.path.join(HERE, "answers.json"), encoding="utf-8") as stream:
        answers = json.load(stream)
    answer = answers.get(run or "", answers.get("*"))
    if answer == "crash":
        raise OSError("proc_pidinfo failed")
    return answer
"""
# A stand-in for runner/runtime.py's run_temps: the temp folders of a run's sessions, from temps.json (by run).
STUB_RUNTIME = """
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))


def run_temps(records):
    try:
        with open(os.path.join(HERE, "temps.json"), encoding="utf-8") as stream:
            temps = json.load(stream)
    except OSError:
        return []
    return temps.get(str(records), [])
"""
NOTHING = {"found": [], "killed": [], "stuck": [], "gone": [], "errors": []}


def process(pid, state="S", command="python3 tool.py"):
    """One process of a sweep's answer, as the agreed API gives it."""
    return {"pid": pid, "command": command, "cwd": "/w", "started": [1791491708, 5], "state": state, "tag": "MH_RUN"}


class LeftoversTests(ServerCase):
    """Stop leftovers covers every run of a workflow file, also one started in a terminal: runner/leftovers.py's sweep,
    run by the runner's Python in a child process (a stand-in here), by the run's tag (MH_RUN: its records folder) and
    its folder, as run.py sweeps a run when it starts. Looking stops nothing; a run that a run.py works on is neither
    looked into nor stopped; the answer says what really happened."""

    def setUp(self):
        super().setUp()
        self.stub = self.root / "stub-runner"
        write(self.stub / "leftovers.py", STUB_LEFTOVERS)
        write(self.stub / "runtime.py", STUB_RUNTIME)
        self.swap(server, "SWEEP_FOLDER", self.stub)
        self.workflow = self.config()
        paths = self.app.context(self.workflow)["paths"]
        self.current, self.research = Path(paths["run"]), Path(paths["research"])
        self.runs = self.current.parent
        self.session = self.research / "20261008-201738"
        for folder in (self.current, self.runs / "tcs", self.session, self.runs / "tcs3"):
            write_json(folder / "now.json", {"state": "paused", "reason": "requested"})
            write_json(folder / "run.json", {"version": 2, "id": folder.name, "flow": "search"})
        self.answer({"*": NOTHING})

    def answer(self, answers):
        write_json(self.stub / "answers.json", {str(key): value for key, value in answers.items()})

    def asked(self):
        path = self.stub / "asked.jsonl"
        found = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
        path.unlink(missing_ok=True)
        return found

    @staticmethod
    def sweep(folder, dry_run):
        """What the UI asks runner/leftovers.py for a run: what run.py's own start sweeps."""
        return {"run": str(folder), "episode": None, "call": None, "folders": [str(folder)], "dry_run": dry_run}

    def test_looking_lists_every_run_without_stopping_anything_and_leaves_a_live_one_alone(self):
        tcs = self.runs / "tcs"
        # A run of the old format: its leftovers carry no tag, but were left behind in its folder.
        old = self.runs / "tcs-v1"
        write_json(old / "run.json", {"id": "5b87c5353d4c469ea8e8c1ba567d2f85", "identity": {}})
        write_json(old / "paused.json", {"after_round": 1, "iterations": 10})
        self.answer({tcs: dict(NOTHING, found=[process(97056), process(2123, "UE")]), "*": NOTHING})
        with HeldLock(self.runs / "tcs3" / ".lock"):
            found = self.ok("/api/leftovers", config=str(self.workflow))
        asked = sorted(self.asked(), key=lambda item: item["run"])
        self.assertEqual(asked, sorted([self.sweep(folder, True) for folder in (self.current, tcs, old, self.session)],
                                       key=lambda item: item["run"]))  # fmt: skip
        runs = {(run["kind"], run["name"]): run for run in found["runs"]}
        self.assertEqual(sorted(runs), [("research", "20261008-201738"), ("search", "search"), ("search", "tcs"),
                                        ("search", "tcs-v1"), ("search", "tcs3")])  # fmt: skip
        shown = runs[("search", "tcs")]
        self.assertEqual(([item["pid"] for item in shown["found"]], [item["pid"] for item in shown["stuck"]]), ([97056], [2123]))
        self.assertEqual((shown["live"], shown["run"], shown["error"]), (False, str(tcs), None))
        live = runs[("search", "tcs3")]
        self.assertEqual((live["live"], live["lock_pid"], live["found"], live["stuck"]), (True, str(os.getpid()), [], []))
        self.assertIn("Pause it first", found["live_words"])

    def test_stop_leftovers_of_one_run_says_what_really_happened(self):
        tcs = self.runs / "tcs"
        tool, stuck = process(97056), process(2123, "UE")
        errors = ["process 5 (python3 tool.py) is still running after SIGKILL"]
        self.answer({tcs: dict(NOTHING, found=[tool, stuck, process(5)], killed=[tool], stuck=[stuck], errors=errors), "*": NOTHING})
        answer = self.posted("/api/leftovers/stop", config=str(self.workflow), kind="search", name="tcs")
        self.assertEqual(self.asked(), [self.sweep(tcs, False)])
        result = answer["result"]
        self.assertEqual((answer["kind"], answer["name"], answer["folder"]), ("search", "tcs", str(tcs)))
        self.assertEqual([item["pid"] for item in result["killed"]], [97056])
        self.assertEqual([item["pid"] for item in result["stuck"]], [2123])
        # Found, and in none of the others: not stopped. The sweep's own words about it are not said twice.
        self.assertEqual(([item["pid"] for item in result["running"]], result["errors"]), ([5], []))
        # A research session is stopped by its own tag and folder.
        self.posted("/api/leftovers/stop", config=str(self.workflow), kind="research", name="20261008-201738")
        self.assertEqual(self.asked(), [self.sweep(self.session, False)])
        # The temp folders of a run's sessions (runtime.run_temps) are swept too, as run.py's start sweeps them.
        temp = "/private/tmp/mh-tcs-1a2b3c4d"
        write_json(self.stub / "temps.json", {str(tcs): [temp]})
        self.posted("/api/leftovers/stop", config=str(self.workflow), kind="search", name="tcs")
        self.assertEqual(self.asked(), [dict(self.sweep(tcs, False), folders=[str(tcs), temp])])
        # Without runtime.py the records folder is still swept, and the answer says what was not looked into.
        write(self.stub / "runtime.py", "raise ImportError('no runtime here')\n")
        self.answer({"*": NOTHING})
        result = self.posted("/api/leftovers/stop", config=str(self.workflow), kind="search", name="tcs")["result"]
        self.assertEqual(self.asked(), [self.sweep(tcs, False)])
        self.assertEqual(result["errors"], ["the temp folders of the run's sessions were not looked into "
                                             "(ImportError: no runtime here)"])  # fmt: skip

    def test_a_run_whose_search_this_ui_is_starting_is_live_before_it_holds_its_lock(self):
        tcs = self.runs / "tcs"
        starting = [{"id": "j1", "kind": "search", "status": "running", "run_dir": str(tcs)},
                    {"id": "j2", "kind": "research", "status": "running", "research_dir": str(self.research)}]  # fmt: skip
        self.swap(self.app.jobs, "running", lambda kinds=None: [job for job in starting if kinds is None or job["kind"] in kinds])
        found = {run["name"]: run for run in self.ok("/api/leftovers", config=str(self.workflow))["runs"]}
        self.assertEqual([name for name, run in sorted(found.items()) if run["live"]], ["20261008-201738", "tcs"])
        self.assertEqual(sorted(item["run"] for item in self.asked()), sorted([str(self.current), str(self.runs / "tcs3")]))
        status, _ = self.post("/api/leftovers/stop", config=str(self.workflow), kind="search", name="tcs")
        self.assertEqual((status, self.asked()), (409, []))

    def test_a_live_run_an_unknown_one_and_a_sweep_that_cannot_run_are_said_so(self):
        with HeldLock(self.runs / "tcs3" / ".lock"):
            status, answer = self.post("/api/leftovers/stop", config=str(self.workflow), kind="search", name="tcs3")
        self.assertEqual(status, 409)
        self.assertIn("A run.py works on this run", answer["error"])
        status, _ = self.post("/api/leftovers/stop", config=str(self.workflow), kind="search", name="../tcs")
        self.assertEqual(status, 404)
        self.assertEqual(self.asked(), [])
        # A sweep that raises: its words come back as an error of that run, and nothing else is affected.
        self.answer({self.runs / "tcs": "crash", "*": NOTHING})
        result = self.posted("/api/leftovers/stop", config=str(self.workflow), kind="search", name="tcs")["result"]
        self.assertEqual(result["errors"], ["OSError: proc_pidinfo failed"])
        listed = {run["name"]: run for run in self.ok("/api/leftovers", config=str(self.workflow))["runs"]}
        self.assertEqual((listed["tcs"]["error"], listed["search"]["error"]), ("OSError: proc_pidinfo failed", None))
        # Without runner/leftovers.py nothing is looked for, and the page is told why.
        self.swap(server, "SWEEP_FOLDER", self.root / "no-runner")
        status, answer = self.post("/api/leftovers/stop", config=str(self.workflow), kind="search", name="tcs")
        self.assertEqual((status, answer["error"]), (503, "runner/leftovers.py is not there, so nothing was looked for."))
        listed = self.ok("/api/leftovers", config=str(self.workflow))["runs"]
        self.assertTrue(all(run["error"] == "runner/leftovers.py is not there, so nothing was looked for." for run in listed))

    @unittest.skipUnless(jobs.POSIX and (settings.RUNNER / "leftovers.py").is_file(), "needs runner/leftovers.py on macOS or Linux")
    def test_the_runners_own_sweep_stops_what_carries_the_runs_tag_and_nothing_else(self):
        """The real runner/leftovers.py, on two sleeping processes this test starts: one tagged with the run tcs, one
        with the run search. Looking stops nothing; Stop leftovers of tcs stops its process only."""
        self.swap(server, "SWEEP_FOLDER", None)
        tcs = self.runs / "tcs"
        sleeping = [sys.executable, "-c", "import time; time.sleep(300)"]
        tagged = subprocess.Popen(sleeping, env=dict(os.environ, MH_RUN=str(tcs)), start_new_session=True)
        other = subprocess.Popen(sleeping, env=dict(os.environ, MH_RUN=str(self.current)), start_new_session=True)
        for process in (tagged, other):
            self.addCleanup(process.wait)
            self.addCleanup(process.kill)
        time.sleep(0.5)  # until each has exec'd the program that carries the tag
        found = {run["name"]: run for run in self.ok("/api/leftovers", config=str(self.workflow))["runs"]}
        self.assertEqual([item["pid"] for item in found["tcs"]["found"]], [tagged.pid])
        self.assertEqual(found["tcs"]["found"][0]["tag"], {"MH_RUN": str(tcs)})
        self.assertEqual([item["pid"] for item in found["search"]["found"]], [other.pid])
        self.assertEqual((tagged.poll(), other.poll()), (None, None))  # looking stops nothing
        result = self.posted("/api/leftovers/stop", config=str(self.workflow), kind="search", name="tcs")["result"]
        self.assertEqual(([item["pid"] for item in result["killed"]], result["stuck"], result["running"]), ([tagged.pid], [], []))
        self.assertEqual(tagged.wait(timeout=10), -signal.SIGKILL)
        self.assertIsNone(other.poll())  # the other run's process is left alone

    def test_stop_leftovers_of_a_job_sweeps_its_run_once_it_has_ended(self):
        tcs = self.runs / "tcs"
        self.answer({tcs: dict(NOTHING, found=[process(97056)], killed=[process(97056)]), "*": NOTHING})
        jobs_of = self.app.jobs
        record = {"id": "20261005-214259-search-156f", "kind": "search", "title": "Search tcs", "status": "ended",
                  "run_dir": str(tcs), "strays": [], "orphans": [], "seen": {}, "stop_requested": False,
                  "started_at": time.time() - 60}  # fmt: skip
        with jobs_of.lock:
            jobs_of.jobs[record["id"]] = record
        answer = self.posted("/api/job/kill-strays", id=record["id"])
        self.assertEqual([item["pid"] for item in answer["stopped"]["killed"]], [97056])
        self.assertEqual(self.asked(), [self.sweep(tcs, False)])
        # While the job runs, its run is its own: nothing is swept (only what it orphaned is stopped, by its pid).
        self.assertIsNone(self.app.sweep_job(dict(record, status="running")))
        # Nor is a run that another run.py works on now, nor a job that has no run.
        with HeldLock(tcs / ".lock"):
            answer = self.posted("/api/job/kill-strays", id=record["id"])
        self.assertEqual((answer["stopped"]["swept"], self.asked()), (None, []))
        self.assertIsNone(self.app.sweep_job(dict(record, kind="tests", run_dir=None)))
        self.assertEqual(self.asked(), [])
        # A research job sweeps the sessions of its research folder.
        research = dict(record, kind="research", run_dir=None, research_dir=str(self.research))
        self.app.sweep_job(research)
        self.assertEqual(self.asked(), [self.sweep(self.session, False)])


class StateTests(ServerCase):
    """/api/state: where the search stands, read from the records folder and the process list."""

    def state(self, config):
        return self.ok("/api/state", config=str(config))

    def test_a_folder_without_a_run_has_no_run_and_the_research_card_has_the_papers(self):
        config = self.config()
        write(self.root / "papers" / "old-notes.md", "notes")
        state = self.state(config)
        self.assertFalse(state["live"])
        self.assertEqual((state["run"]["exists"], state["run"]["format"], state["run"]["now"]), (False, None, None))
        self.assertEqual(state["run"]["folder"], str(self.root / "runs" / "search"))
        self.assertEqual(state["research"]["papers"]["items"], 1)
        self.assertEqual(state["research"]["papers"]["names"], ["old-notes.md"])
        self.assertIsNone(state["research"]["session"])
        # (The process table of this machine may hold a run.py of somebody's: it is never this file's.)
        here = [entry for entry in state["external"] + state["external_research"] if entry["here"]]
        self.assertEqual((state["job"], state["research_job"], here), (None, None, []))
        self.assertEqual(state["pause_late_after_seconds"], 150.0)
        self.assertTrue(state["stand_ins"]["proposer"])

    def test_a_search_paused_after_round_1_then_finished_shows_its_rounds_and_its_handover(self):
        config = self.config(rounds=2)
        self.run_flow(config, "search", pause_after=1)
        run = self.state(config)["run"]
        self.assertEqual((run["exists"], run["format"], run["flow"]), (True, 2, "search"))
        self.assertEqual((run["now"]["state"], run["now"]["reason"], run["after_round"]), ("paused", "requested", 1))
        self.assertEqual([entry["round"] for entry in run["rounds"]], [1])
        self.assertIsNone(run["handover"])
        self.assertEqual(run["warnings"]["count"], len(run["warnings"]["newest"]))
        self.run_flow(config, "search")
        run = self.state(config)["run"]
        self.assertEqual(run["now"]["state"], "finished")
        self.assertEqual([entry["round"] for entry in run["rounds"]], [1, 2])
        self.assertEqual(run["handover"]["in_round"], 2)
        self.assertIn(run["handover"]["round"], (1, 2))
        self.assertTrue(run["handover"]["ranking"])
        self.assertTrue(Path(run["handover"]["folder"]).is_dir())

    def test_a_search_that_holds_the_lock_is_live_and_one_that_was_killed_is_not(self):
        config = self.config(rounds=2)
        self.run_flow(config, "search", pause_after=1)
        records = self.root / "runs" / "search"
        job = {"id": "j1", "kind": "search", "status": "running", "run_dir": str(records),
               "config": str(config), "title": "t", "pid": 1}
        with HeldLock(records / ".lock"):
            write_json(
                records / "now.json",
                {"state": "running", "flow": "search", "round": 2, "node": "propose", "step": "proposal",
                 "since": "2026-10-07T10:00:00+02:00", "pid": os.getpid()},
            )
            self.swap(self.app.jobs, "running", lambda kinds=None: [job])
            state = self.state(config)
            self.assertTrue(state["live"])
            self.assertEqual(state["run"]["lock_pid"], str(os.getpid()), "the lock's pid (as text), while a search holds it")
        self.swap(self.app.jobs, "running", lambda kinds=None: [])
        killed = self.state(config)
        self.assertFalse(killed["live"])
        self.assertIsNone(killed["run"]["lock_pid"])
        self.assertEqual(killed["run"]["now"]["state"], "running", "now.json still says running: the process was killed")

    def test_a_run_of_the_old_format_in_the_records_folder_is_format_1_with_its_import_command(self):
        config = self.config()
        records = self.root / "runs" / "search"
        write_json(records / "run.json", {"id": "5b87", "identity": {}})
        write_json(records / "paused.json", {"after_round": 1, "next_round": 2, "iterations": 10})
        run = self.state(config)["run"]
        self.assertEqual((run["exists"], run["format"], run["now"]), (False, 1, None))
        self.assertEqual(run["after_round"], 1)
        # The copy goes beside the old folder: no --to.
        self.assertIn(f"--from-run {records} ", run["import_command"] + " ")
        self.assertNotIn("--to", run["import_command"])

    def test_a_run_of_the_old_format_next_to_an_empty_records_folder_comes_with_the_import_command(self):
        config = self.config()
        old = self.root / "runs" / "tcs"
        write_json(old / "run.json", {"id": "5b87", "identity": {}})
        write_json(old / "paused.json", {"after_round": 1, "next_round": 2, "iterations": 10})
        run = self.state(config)["run"]
        self.assertEqual(run["exists"], False)
        found = run["old_format_next_to_it"]
        self.assertEqual((found["folder"], found["after_round"], found["rounds"]), (str(old), 1, 10))
        self.assertTrue(found["command"].startswith(".venv/bin/python -B runner/import_v1_run.py --config "))
        self.assertIn(f"--from-run {old} --from-memory memory --to {self.root}/runs/search", found["command"])
        self.assertIn(f"--config {config} ", found["command"])

    def test_the_import_command_uses_the_importers_own_flags(self):
        done = subprocess.run(
            [fakerun.python(), "-B", str(ROOT / "runner" / "import_v1_run.py"), "--help"],
            env=dict(os.environ, PYTHONPATH=str(ROOT / "runner")),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            timeout=60,
            check=False,
        )
        command = server.App.import_command("/a/old", "/a/new", "/a/workflow.yaml")
        for flag in re.findall(r"--[a-z][a-z-]*", command):
            self.assertIn(flag, done.stdout, command)

    def test_a_job_of_this_ui_is_the_job_of_the_workflow_file_it_started_on(self):
        config = self.config()
        other = self.config("workflow.other.yaml", **{"folders.run": "../runs/other"})
        self.record_starts()
        job = {"id": "j1", "kind": "search", "status": "running", "run_dir": str(self.root / "runs" / "search"),
               "config": str(config), "title": "Search search", "pid": 1}
        self.swap(self.app.jobs, "list", lambda limit=60: [job])
        self.swap(self.app.jobs, "running", lambda kinds=None: [job] if (kinds is None or "search" in kinds) else [])
        self.assertEqual(self.state(config)["job"]["id"], "j1")
        self.assertTrue(self.state(config)["live"])
        self.assertIsNone(self.state(other)["job"])

    def test_the_diagnosis_of_a_search_that_ended_is_in_the_state_but_not_for_a_pause(self):
        config = self.config(rounds=2)
        records = self.root / "runs" / "search"
        self.run_flow(config, "search", pause_after=1)
        log = self.root / "console.log"
        write(log, "$ run.py search\n" + str(config) + ":3:7: mapping values are not allowed here\n")
        job = {"id": "j9", "kind": "search", "status": "failed", "exit_code": 1, "run_dir": str(records),
               "config": str(config), "title": "t", "log": str(log), "argv": [fakerun.python()]}
        self.swap(self.app.jobs, "list", lambda limit=60: [job])
        self.swap(self.app.jobs, "tail", lambda job_id, offset=0, limit=262144: {"text": log.read_text(), "offset": 0, "size": 1})
        diagnosis = self.state(config)["diagnosis"]
        self.assertIn("mapping values are not allowed here", diagnosis["summary"] + " ".join(diagnosis["hints"]) + log.read_text())
        self.assertTrue(any("cannot be read as YAML" in hint for hint in diagnosis["hints"]), diagnosis)
        job["status"] = "ended"
        self.assertNotIn("diagnosis", self.state(config), "ended while paused: nothing to explain")


class RunPagesTests(ServerCase):
    """/api/rounds, /api/evaluation, /api/library and the run's calls, on a real run of stand-ins."""

    @classmethod
    def build(cls, folder):
        config = fakerun.write(folder, "tests", rounds=2, problems=2)
        fakerun.run(config, "search")
        fakerun.run(config, "research")

    def setUp(self):
        super().setUp()
        shared = fakerun.shared("server-run-pages", self.build)
        self.shared = shared
        self.config_path = shared / "workflows" / "workflow.yaml"
        for folder in settings.folders_of(settings.read_config(self.config_path)["workflow"]).values():
            self.app.allow(folder)

    def test_the_rounds_view_is_the_run_index_with_the_live_cells_left_out_when_nothing_runs(self):
        rounds = self.ok("/api/rounds", config=str(self.config_path))
        self.assertEqual(rounds["exists"], True)
        self.assertEqual([entry["round"] for entry in rounds["rounds"]], [1, 2])
        table = rounds["tables"]["evaluation"]
        self.assertEqual(table["columns"], ["category", "tokens_weighted", "seconds"])
        self.assertEqual(sorted(table["items"]), ["tournament-path", "tree-edges"])
        cell = table["items"]["tree-edges"]["1"]
        self.assertTrue(cell["folder"].startswith("01/evaluation/problem_tree-edges"))
        self.assertIn(cell["category"], ("PASS", "PASS_WITH_FIX", "REJECT", "HARNESS_FAILURE", "LIMIT_EXCEEDED"))
        self.assertIsNone(rounds["live"])

    def test_one_problem_of_one_round_has_its_solver_calls_its_judge_and_its_verdict(self):
        folder = self.shared / "runs" / "search" / "rounds" / "02" / "evaluation" / "problem_tree-edges"
        detail = self.ok("/api/evaluation", config=str(self.config_path), dir=str(folder))
        self.assertEqual(detail["evaluation"]["problem_id"], "tree-edges")
        self.assertEqual(detail["evaluation"]["round"], 2)
        ids = [call["id"] for solver in detail["solvers"] for call in solver["calls"]]
        self.assertTrue(ids and all(identifier.startswith("run:rounds/02/evaluation/problem_tree-edges/solver-") for identifier in ids))
        self.assertTrue(detail["judges"])
        judged = [call["id"] for judge in detail["judges"] for call in judge["attempts"]]
        self.assertTrue(all(identifier.startswith("run:private/rounds/02/evaluation/problem_tree-edges/judge-") for identifier in judged))
        self.assertEqual(self.get("/api/evaluation", config=str(self.config_path), dir=str(self.shared / "papers"))[0], 404)
        self.assertEqual(self.get("/api/evaluation", config=str(self.config_path), dir=str(self.root))[0], 403)

    def test_the_library_is_papers_with_its_index_and_the_session_it_came_from(self):
        library = self.ok("/api/library", config=str(self.config_path))
        self.assertTrue(library["exists"])
        self.assertEqual(library["index"]["name"], "index.md")
        self.assertIn("|", library["index"]["text"])
        names = [entry["name"] for entry in library["files"]]
        self.assertIn("index.md", names)
        self.assertEqual(library["session"]["state"], "finished")
        self.assertFalse(library["older"])
        pdf = [name for name in names if name.endswith(".pdf")][0]
        status, body = self.request("GET", "/api/library/file?config=%s&name=%s" % (str(self.config_path).replace("/", "%2F"), pdf))
        self.assertEqual(status, 200)
        self.assertTrue(str(body).startswith("%PDF"))
        for bad in ("../workflows/workflow.yaml", "nope.pdf", ""):
            self.assertEqual(self.get("/api/library/file", config=str(self.config_path), name=bad)[0], 404, bad)

    def test_the_ledger_lists_the_search_and_the_research_calls_with_v2_ids_and_labels(self):
        ledger_page = self.ok("/api/ledger", config=str(self.config_path))
        by_id = {call["id"]: call for call in ledger_page["calls"]}
        self.assertTrue(all(identifier.startswith(("run:", "research:")) for identifier in by_id))
        proposal = [call for call in by_id.values() if call["step"] == "proposal"]
        self.assertEqual([(call["model_name"], call["kind"], call["round"]) for call in proposal], [("proposer", "ask", 2)])
        research = [call for call in by_id.values() if call["id"].startswith("research:")]
        self.assertEqual([(call["model_name"], call["records"]) for call in research], [("researcher", "research")])
        solvers = [call for call in by_id.values() if call["step"] == "evaluation.solver"]
        self.assertTrue(solvers and all(call["kind"] == "base_model" and call["student"] in (1, 2) for call in solvers))
        self.assertEqual([entry["slot"] for entry in ledger_page["students"]], ["base_model"])  # one base model
        self.assertEqual(ledger_page["records"], str(self.shared / "runs" / "search"))
        self.assertFalse(ledger_page["live"])
        one = self.ok("/api/call", config=str(self.config_path), id=proposal[0]["id"])
        self.assertEqual(one["record"]["id"], proposal[0]["id"])
        self.assertEqual(one["request"]["template"], "texts.proposer_prompt")
        self.assertIn("round", one["request"]["values"])
        self.assertEqual(self.get("/api/call", config=str(self.config_path), id="run:rounds/99/x")[0], 404)

    def test_usage_is_the_runs_own_calls_by_kind_with_no_money(self):
        usage = self.ok("/api/usage", config=str(self.config_path))
        self.assertFalse(usage["live"])
        self.assertTrue(usage["run_id"])
        self.assertGreater(usage["totals"]["total"]["calls"], 0)
        self.assertEqual(usage["in_flight"], [])
        self.assertNotIn("cost", json.dumps(usage).lower().replace("cost_per", ""))
        self.assertEqual([entry["slot"] for entry in usage["students"]], ["base_model"])  # one base model

    def test_the_export_has_one_row_per_call_and_the_content_when_asked(self):
        for form in ("csv", "jsonl"):
            answer = self.posted("/api/export", config=str(self.config_path), format=form, content=False)
            self.assertGreater(answer["calls"], 3)
            self.assertTrue(Path(answer["path"]).is_file())
        lines = Path(answer["path"]).read_text(encoding="utf-8").splitlines()
        self.assertEqual(json.loads(lines[0])["id"].split(":")[0] in ("run", "research"), True)
        with_content = self.posted("/api/export", config=str(self.config_path), format="jsonl")
        first = json.loads(Path(with_content["path"]).read_text(encoding="utf-8").splitlines()[0])
        self.assertIn("prompt", first["sent"])
        self.assertIn("received", first)


class DemoTests(ServerCase):
    """The offline demo: the shipped workflow file with every model a stand-in and its own folders."""

    def written(self, **options):
        base = self.root / "demo"
        config = server.App._write_demo(base, fakerun.python(), sandbox=False, **options)
        return base, config

    def test_the_demo_file_is_the_shipped_file_with_the_demo_s_values_spliced_in(self):
        base, config = self.written(rounds=3, problems=2, workers=2)
        shipped = (ROOT / "workflows" / "workflow.yaml").read_text(encoding="utf-8")
        demo = config.read_text(encoding="utf-8")
        self.assertTrue(demo.startswith("# OFFLINE DEMO"))
        body = demo.split("\n", 4)[4]
        # Only values the demo sets differ or are added: every comment line of the shipped file is kept, in order.
        comments = [line for line in shipped.splitlines() if line.lstrip().startswith("#")]
        self.assertEqual([line for line in body.splitlines() if line.lstrip().startswith("#")], comments)
        loaded = settings.read_config(config)
        workflow = loaded["workflow"]
        self.assertIsNone(loaded["error"])
        for name, entry in workflow.models.items():
            self.assertEqual(entry["timeout_seconds"], 600, name)
            self.assertIn("fake_", entry["command"][-1], name)
            self.assertEqual(entry.get("stand_in"), True if entry["backend"] == "codex" else None, name)
        self.assertEqual(workflow.flows["search"]["variables"]["rounds"], 3)
        self.assertEqual(workflow.flows["search"]["variables"]["seed_harness"], str(ROOT / "seeds" / "baseline"))
        self.assertEqual(workflow.steps["evaluation"]["parallel"], 2)
        limits = workflow.sections["limits"]
        self.assertEqual((limits["problem_timeout_seconds"], limits["max_parallel_calls"]), (900, 2))
        self.assertNotIn("max_calls", limits)
        self.assertIs(workflow.sections["runner"]["sandbox"], False)
        for name in ("run", "problems", "answers", "calibration", "papers", "research", "calibrate"):
            self.assertTrue(str(workflow.folders[name]).startswith(str(base)), name)
        self.assertEqual(sorted(path.name for path in (base / "jobs").iterdir()), ["answer-01.md", "proof-01.md"])
        self.assertEqual(sorted(path.name for path in (base / "answers").iterdir()), ["answer-01", "proof-01"])
        for name, file in workflow.text_files.items():
            self.assertEqual(file.parent, base / "prompts", "the prompt files are the demo's copies")
            self.assertEqual(file.read_bytes(), (ROOT / "prompts" / file.name).read_bytes())

    def test_the_sandbox_follows_the_codex_command_when_it_is_not_given(self):
        for found, expected in ((None, False), ("/usr/bin/codex", True)):
            with self.subTest(codex=found):
                self.swap(server.shutil, "which", lambda name, found=found: found)
                config = server.App._write_demo(self.root / f"demo-{expected}", fakerun.python())
                value = settings.read_config(config)["workflow"].sections["runner"]["sandbox"]
                self.assertIs(value, expected if os.name != "nt" else False)

    def test_two_demos_in_one_second_get_two_folders(self):
        self.swap(settings, "stamp", lambda: "2026-10-07_10-00-00")
        first, second = server.App._demo_folder(), server.App._demo_folder()
        self.assertNotEqual(first, second)
        self.assertEqual(first.parent, self.root / "runs" / "ui-demo")

    def test_a_demo_starts_as_a_job_with_the_trash_of_its_own_and_the_speed_asked_for(self):
        started = self.record_starts()
        answer = self.posted("/api/job/start", kind="demo", rounds=2, batch=2, workers=1, speed=0)
        job = started[0]
        self.assertEqual(job["kind"], "demo")
        self.assertEqual(job["argv"][-3:-1], ["search", "--config"])
        config = Path(job["argv"][-1])
        self.assertEqual(config.parent.parent, self.root / "runs" / "ui-demo")
        self.assertEqual(job["env"], {"MH_DEMO_SPEED": "0.0", "MH_TRASH_DIR": str(config.parent / "trash")})
        # The runner gives a model's CLI the model's env of the file: the stand-ins' pace is written there too.
        models = settings.read_config(config)["workflow"].models
        self.assertEqual({name: entry["env"]["MH_DEMO_SPEED"] for name, entry in models.items()}, dict.fromkeys(models, "0.0"))
        self.assertEqual(models["proposer"]["env"]["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"], "0")  # kept
        self.assertEqual(job["key"], "run:" + jobs.folder_key(config.parent / "run"))
        self.assertEqual(answer["config"], str(config))
        self.assertEqual(self.get("/api/workflow", path=str(config))[1]["demo"], True)



# What `python run.py <flow> --config FILE <records folder>` looks like in a terminal, for the tests of
# processes this UI did not start: it holds the records folder's lock as run.py does, says it works,
# answers the first SIGINT by exiting at once (saved) unless FAKE_DEAF is set, and the second ends it.
OUTSIDE = r"""
import fcntl, os, signal, sys, time
from pathlib import Path

records = Path(sys.argv[-1])
records.mkdir(parents=True, exist_ok=True)
handle = open(records / ".lock", "a+")
fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
handle.seek(0)
handle.truncate()
handle.write(f"{os.getpid()}\n2026-10-07T10:00:00+02:00\n")
handle.flush()


def interrupted(number, frame):
    with open(records / "interrupts.txt", "a") as log:
        log.write("x")
    if not os.environ.get("FAKE_DEAF"):
        sys.exit(0)


signal.signal(signal.SIGINT, interrupted)
print("working", flush=True)
while True:
    time.sleep(0.1)
"""


class OutsideTests(ServerCase):
    """Searches and researches started outside the UI (a terminal): seen read only, paused on a click."""

    def setUp(self):
        super().setUp()
        self.terminal = self.root / "terminal"
        write(self.terminal / "run.py", OUTSIDE)
        self.processes = []

    def outside(self, flow, config, records, **environment):
        process = subprocess.Popen(
            [fakerun.python(), "-B", "run.py", flow, "--config", str(config), str(records)],
            cwd=self.terminal,
            env=dict(os.environ, **environment),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.addCleanup(process.wait)
        self.addCleanup(lambda: process.poll() is None and process.kill())
        self.until(lambda: (Path(records) / ".lock").exists(), "the process to take its lock")
        jobs.process_table(fresh=True)
        return process

    def until(self, check, what, seconds=20):
        deadline = time.time() + seconds
        while time.time() < deadline:
            found = check()
            if found:
                return found
            time.sleep(0.1)
        self.fail(f"timed out waiting for {what}")

    def entry(self, state, process, key="external"):
        return next((entry for entry in state[key] if entry["pid"] == process.pid), None)

    def test_only_a_search_on_this_workflow_file_makes_the_run_live(self):
        mine = self.config("workflow.local.yaml")
        other = self.config("workflow.other.yaml", **{"folders.run": "../runs/other"})
        process = self.outside("search", mine, self.root / "runs" / "search")
        state = self.until(
            lambda: (lambda state: state if self.entry(state, process) else None)(self.ok("/api/state", config=str(mine))),
            "the UI to see the process",
        )
        entry = self.entry(state, process)
        self.assertTrue(entry["here"])
        self.assertTrue(state["live"])
        self.assertEqual(entry["config"].split()[0], str(mine))
        elsewhere = self.ok("/api/state", config=str(other))
        self.assertFalse(self.entry(elsewhere, process)["here"])
        self.assertFalse(elsewhere["live"])

    def test_the_search_that_holds_the_records_lock_is_this_run_whatever_file_it_names(self):
        mine = self.config("workflow.local.yaml")
        names_another = self.config("workflow.copy.yaml", **{"folders.run": "../runs/other"})
        process = self.outside("search", names_another, self.root / "runs" / "search")
        state = self.ok("/api/state", config=str(mine))
        self.assertTrue(self.entry(state, process)["here"], "it holds this run's lock")
        self.assertTrue(state["live"])

    def test_a_pause_is_one_interrupt_and_force_stop_needs_it_first(self):
        config = self.config()
        records = self.root / "runs" / "search"
        process = self.outside("search", config, records, FAKE_DEAF="1")
        entry = self.entry(self.ok("/api/state", config=str(config)), process)
        target = {"pid": process.pid, "started": entry["started"], "config": str(config)}
        status, answer = self.post("/api/external/force-stop", **target)
        self.assertEqual(status, 400)
        self.assertIn("Pause it first", answer["error"])
        self.assertIsNone(process.poll())
        self.posted("/api/external/stop", **target)
        self.until(lambda: (records / "interrupts.txt").exists(), "the process to hear it")
        self.posted("/api/external/stop", **target)  # Asked again: not sent twice.
        time.sleep(0.5)
        self.assertEqual((records / "interrupts.txt").read_text(), "x")
        asked = self.entry(self.ok("/api/state", config=str(config)), process)
        self.assertIsInstance(asked["interrupted_at"], float)
        self.assertEqual(asked["pausing_until"], asked["interrupted_at"] + 150.0)
        self.assertIsNone(process.poll(), "nothing is done to it but the interrupt")
        self.posted("/api/external/force-stop", **target)
        self.assertEqual(process.wait(timeout=30), -9)

    def test_a_pause_that_is_answered_ends_the_process_by_itself(self):
        config = self.config()
        process = self.outside("search", config, self.root / "runs" / "search")
        entry = self.entry(self.ok("/api/state", config=str(config)), process)
        self.posted("/api/external/stop", pid=process.pid, started=entry["started"], config=str(config))
        self.assertEqual(process.wait(timeout=30), 0)

    def test_a_process_of_another_workflow_is_never_stopped_from_this_one(self):
        mine = self.config("workflow.local.yaml")
        other = self.config("workflow.other.yaml", **{"folders.run": "../runs/other"})
        process = self.outside("search", other, self.root / "runs" / "other")
        entry = self.entry(self.ok("/api/state", config=str(other)), process)
        status, answer = self.post(
            "/api/external/stop", pid=process.pid, started=entry["started"], config=str(mine)
        )
        self.assertEqual(status, 409)
        self.assertIn("another workflow file", answer["error"])
        self.assertIsNone(process.poll())
        self.assertEqual(
            self.post("/api/external/stop", pid=process.pid, started="Thu Jan  1 00:00:00 1970", config=str(other))[0], 400
        )
        self.assertEqual(self.post("/api/external/stop", started="x", config=str(other))[0], 400)

    def test_a_research_started_in_a_terminal_is_listed_apart_and_paused_like_a_search(self):
        config = self.config()
        process = self.outside("research", config, self.root / "runs" / "research" / "20261007-100000")
        state = self.ok("/api/state", config=str(config))
        entry = self.entry(state, process, "external_research")
        self.assertTrue(entry["here"])
        self.assertIsNone(self.entry(state, process, "external"), "it is no search")
        self.assertFalse(state["live"], "a research does not make the search live")
        listed = self.ok("/api/jobs")
        self.assertIn(process.pid, [item["pid"] for item in listed["external"]])
        self.assertIsInstance(listed["now"], float)
        self.posted("/api/external/stop", pid=process.pid, started=entry["started"], config=str(config))
        self.assertEqual(process.wait(timeout=30), 0)



class RealJobTests(ServerCase):
    """A search and a research started from the UI are real detached run.py processes on stand-ins."""

    def wait_for(self, job_id, seconds=180):
        deadline = time.time() + seconds
        while time.time() < deadline:
            listed = {job["id"]: job for job in self.ok("/api/jobs")["jobs"]}
            if listed[job_id]["status"] not in ("running", "stopping"):
                return listed[job_id]
            time.sleep(0.2)
        self.fail("the job did not end")

    def test_a_search_pauses_where_planned_continues_and_finishes_and_a_research_follows(self):
        config = self.config(rounds=2, problems=2)
        job = self.posted("/api/job/start", kind="search", config=str(config), pause_after=1)
        self.assertEqual((job["kind"], job["status"]), ("search", "running"))
        self.assertIsInstance(job["pid"], int)
        ended = self.wait_for(job["id"])
        # It paused by itself after round 1, with exit code 0: its last words say so, and the job is paused.
        self.assertEqual((ended["status"], ended["exit_code"]), ("paused", 0))
        self.assertTrue(ended["pause_line"].startswith("Paused after round 1, as planned."), ended["pause_line"])
        state = self.ok("/api/state", config=str(config))
        self.assertEqual(state["job"]["id"], job["id"])
        self.assertEqual((state["run"]["now"]["reason"], state["run"]["after_round"]), ("requested", 1))
        self.assertFalse(state["live"])
        self.assertNotIn("diagnosis", state)
        again = self.posted("/api/job/start", kind="search", config=str(config))
        self.assertEqual(self.wait_for(again["id"])["status"], "finished")
        state = self.ok("/api/state", config=str(config))
        self.assertEqual(state["run"]["now"]["state"], "finished")
        self.assertEqual(state["run"]["handover"]["in_round"], 2)
        log = self.ok("/api/job/log", id=again["id"])["text"]
        self.assertIn("Finished: the flow search reached its end", log)
        research = self.posted("/api/job/start", kind="research", config=str(config), new=True)
        self.wait_for(research["id"])
        state = self.ok("/api/state", config=str(config))
        self.assertEqual(state["research_job"]["id"], research["id"])
        self.assertEqual(state["research"]["session"]["state"], "finished")
        self.assertGreater(state["research"]["papers"]["items"], 1)
        self.assertEqual(state["research"]["session"]["result"]["index"], True)
        # A UI started again on the same state folder finds the finished jobs.
        second = server.App(settings.Preferences(settings.STATE_DIR))
        self.addCleanup(second.jobs.shutdown)
        self.assertEqual(
            {entry["id"] for entry in second.jobs.list()}, {job["id"], again["id"], research["id"]}
        )

    def test_a_job_that_cannot_work_ends_with_a_diagnosis_that_says_why(self):
        config = self.config(rounds=2, problems=1)
        records = self.root / "runs" / "search"
        with HeldLock(records / ".lock"):
            # A run.py that is told to start in a folder another run.py holds stops at its lock (the
            # one stop besides a YAML that cannot be read); the UI refuses it first, so ask run.py itself.
            job = self.app.jobs.start(
                "search",
                [fakerun.python(), "-B", str(ROOT / "runner" / "run.py"), "search", "--config", str(config)],
                title="t",
                cwd=ROOT,
                meta={"config": str(config), "run_dir": str(records)},
            )
            ended = self.wait_for(job["id"])
            self.assertEqual(ended["exit_code"], 1)
            state = self.ok("/api/state", config=str(config))
            self.assertTrue(any("Another `run.py` is working" in hint for hint in state["diagnosis"]["hints"]), state["diagnosis"])
            self.assertIn("Another run.py works in", state["diagnosis"]["summary"] + self.ok("/api/job/log", id=job["id"])["text"])


if __name__ == "__main__":
    unittest.main()
