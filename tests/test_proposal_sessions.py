"""Offline tests of proposer continuity across rounds through steps.ask's public API.

The recording stand-in checks orchestration and interruption behavior. The final test runs the
real CLI adapter against fake_codex.py, whose cumulative counters exercise per-round accounting.
No test uses the installed Codex command, authentication, or a model service.
"""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

import engine
import runtime
import steps
import workflow
from test_runtime import codex_student, fast_retries


class ProposalSessions(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mh-proposal-sessions-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.records = self.root / "run"
        self.records.mkdir()
        self.calls = []
        self.hook = None
        self.write_output = True
        self.responses = []
        fast_retries(self)
        self.spec = {
            "version": 2,
            "folders": {"run": str(self.records)},
            "models": {"proposer": codex_student()},
            "runner": {"sandbox": False, "never_readable": [], "repository_readable": []},
            "texts": {
                "prompt": "Make the proposal for round {round}; incumbent {incumbent}.",
                "continuation": "Resume the interrupted proposal.",
                "incomplete": "Finish the missing output: {missing}.",
                "environment": "Workspace files persist; temporary files are in {temp}.",
            },
            "flows": {
                "search": {
                    "records": "folders.run",
                    "variables": {"round": 0},
                    "start": "propose",
                    "nodes": {"propose": {"new_round": "round", "steps": ["proposal"], "next": None}},
                }
            },
            "steps": {
                "proposal": {
                    "kind": "ask", "model": "proposer", "tools": True,
                    "resume_session": True, "session_scope": "run",
                    "workspace": 'folders.run + "/workspace"',
                    "reads": ['folders.run + "/rounds"'], "writes": [],
                    "move_aside": ["src", "rationale.md"],
                    "prompt": "texts.prompt", "continue_prompt": "texts.continuation",
                    "incomplete_prompt": "texts.incomplete", "environment_prompt": "texts.environment",
                    "values": {"round": "round", "incumbent": "incumbent"},
                    "must_exist": ['proposal.workspace + "/src/harness.py"'],
                    "keep": ["rationale.md"],
                }
            },
        }

    def context(self, number, visit=1, records=None, changes=None):
        records = Path(records or self.records)
        records.mkdir(parents=True, exist_ok=True)
        data = copy.deepcopy(self.spec)
        data["folders"]["run"] = str(records)
        data["steps"]["proposal"].update(changes or {})
        config = records / "workflow.yaml"
        config.write_text(yaml.safe_dump(data), encoding="utf-8")
        loaded, _ = workflow.load(config)
        names = {"round": number, "incumbent": f"incumbent-{number - 1}"}
        step = loaded.steps["proposal"]
        place = engine.step_place(records, loaded.flows["search"], names, "proposal", visit, step)
        context = steps.Context(
            workflow=loaded, flow="search", records=records, place=place, names=names,
            outputs={}, node="propose", step_name="proposal",
        )
        return step, context

    def ask(self, number, **options):
        step, context = self.context(number, **options)
        with patch.object(runtime, "ask_call", side_effect=self.record_call):
            return steps.ask(step, context)

    def record_call(self, model, prompt, call_dir, workspace, session, **options):
        call_dir, workspace = Path(call_dir), Path(workspace)
        identifier = session.session_id or f"thread-{len(self.calls) + 1}"
        call = {
            "prompt": prompt, "directory": call_dir, "workspace": workspace,
            "session": session, "id": identifier,
        }
        self.calls.append(call)
        if options.get("on_session") is not None:
            options["on_session"](identifier)
        (call_dir / "prompt.txt").write_text(prompt, encoding="utf-8")
        runtime.write_json(call_dir / "request.json", {
            "model": model, "backend": model["backend"], "session": {
                "id": identifier, "resumed": session.resume, "resumed_from": session.resumed_from,
            },
        })
        started = {"type": "thread.started", "thread_id": identifier}
        (call_dir / "stdout.jsonl").write_text(json.dumps(started) + "\n", encoding="utf-8")
        if self.hook:
            self.hook(call)
        if self.write_output:
            (workspace / "src").mkdir(exist_ok=True)
            (workspace / "src" / "harness.py").write_text("# a proposed harness\n", encoding="utf-8")
            (workspace / "rationale.md").write_text(prompt, encoding="utf-8")
        answer = self.responses.pop(0) if self.responses else "Proposal complete"
        (call_dir / "response.txt").write_text(answer, encoding="utf-8")
        with (call_dir / "stdout.jsonl").open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 100}}) + "\n")
        return {"text": answer, "session_id": identifier, "usage": []}

    def test_three_rounds_share_thread_and_receive_current_round_prompt(self):
        outputs = [self.ask(number) for number in (2, 3, 4)]
        self.assertEqual([call["session"].resume for call in self.calls], [False, True, True])
        self.assertEqual(len({output["session"] for output in outputs}), 1)
        self.assertFalse((self.records / "rounds" / "01" / "proposal").exists())
        for number, call in zip((2, 3, 4), self.calls):
            self.assertIn(f"round {number}; incumbent incumbent-{number - 1}", call["prompt"])
            self.assertIn("Workspace files persist", call["prompt"])
            self.assertNotIn("Resume the interrupted", call["prompt"])
            self.assertIn(f"rounds/{number:02}/proposal/call-001", str(call["directory"]))
            state = runtime.read_json(call["directory"].parent / "session.json")
            self.assertEqual(state["id"], outputs[0]["session"])

    def test_round_outputs_are_moved_aside_without_resetting_conversation(self):
        self.ask(2)
        source = self.records / "workspace" / "src"
        (source / "old-round-only.txt").write_text("old", encoding="utf-8")
        self.ask(3)
        self.assertFalse((source / "old-round-only.txt").exists())
        archived = list((self.records / "rounds" / "03" / "proposal").glob("set-aside-*/src/old-round-only.txt"))
        self.assertEqual(len(archived), 1)
        self.assertEqual(self.calls[0]["id"], self.calls[1]["id"])

    def test_new_records_folder_starts_new_thread(self):
        first = self.ask(2)
        second = self.ask(2, records=self.root / "another-run")
        self.assertNotEqual(first["session"], second["session"])
        self.assertFalse(self.calls[1]["session"].resume)

    def test_default_step_scope_keeps_rounds_independent(self):
        del self.spec["steps"]["proposal"]["session_scope"]
        first, second = self.ask(2), self.ask(3)
        self.assertNotEqual(first["session"], second["session"])
        self.assertEqual([call["session"].resume for call in self.calls], [False, False])

    def test_interrupted_later_round_resumes_and_keeps_partial_files(self):
        first = self.ask(2)

        def interrupt(call):
            partial = call["workspace"] / "src" / "partial.py"
            partial.parent.mkdir(exist_ok=True)
            partial.write_text("# unfinished\n", encoding="utf-8")
            raise runtime.Interruption("stopped", "offline test")

        self.hook = interrupt
        with self.assertRaises(runtime.Interruption):
            self.ask(3)
        self.hook = None
        last = self.ask(3)
        self.assertEqual(first["session"], last["session"])
        self.assertTrue((self.records / "workspace" / "src" / "partial.py").is_file())
        self.assertTrue(self.calls[-1]["session"].resume)
        self.assertIn("Resume the interrupted proposal", self.calls[-1]["prompt"])
        self.assertIn("round 3", self.calls[-1]["prompt"])
        self.assertEqual(self.calls[-1]["directory"].name, "call-002")

    def test_missing_output_continues_current_round_in_same_thread(self):
        self.ask(2)
        self.write_output = False
        with self.assertRaises(steps.Blocked):
            self.ask(3)
        self.write_output = True
        self.ask(3)
        self.assertEqual(len({call["id"] for call in self.calls}), 1)
        self.assertIn("Finish the missing output", self.calls[-1]["prompt"])
        self.assertIn("round 3", self.calls[-1]["prompt"])

    def test_accounting_history_includes_prior_rounds_and_failed_attempts(self):
        self.ask(2)
        earlier = self.calls[0]["directory"]
        failed = earlier / "failed-01"
        failed.mkdir()
        (failed / "stdout.jsonl").write_text((earlier / "stdout.jsonl").read_text(), encoding="utf-8")
        self.ask(3)
        history = tuple(self.calls[-1]["session"].earlier)
        self.assertIn(failed, history)
        self.assertIn(earlier, history)
        self.assertLess(history.index(failed), history.index(earlier))
        self.assertEqual(self.calls[-1]["session"].resumed_from, "rounds/02/proposal/call-001")
        self.ask(4)
        self.assertIn(self.calls[1]["directory"], self.calls[-1]["session"].earlier)

    def test_previous_visit_of_same_round_is_resumed(self):
        first = self.ask(2)
        second = self.ask(2, visit=2)
        self.assertEqual(first["session"], second["session"])
        self.assertTrue(self.calls[-1]["session"].resume)
        self.assertIn("rounds/02/proposal-2/call-001", str(self.calls[-1]["directory"]))

    def test_future_round_is_never_used_to_seed_earlier_round(self):
        self.ask(10)
        earlier = self.ask(2)
        later = self.ask(3)
        self.assertNotEqual(self.calls[0]["id"], earlier["session"])
        self.assertEqual(earlier["session"], later["session"])
        self.assertFalse(any("rounds/10/" in str(path) for path in self.calls[-1]["session"].earlier))

    def test_missing_or_full_session_blocks_without_fresh_replacement(self):
        for error_type in (runtime.SessionMissing, runtime.SessionFull):
            with self.subTest(error_type=error_type.__name__):
                records = self.root / error_type.__name__
                self.hook = None
                self.ask(2, records=records)
                before = len(self.calls)

                def missing(call):
                    raise error_type("The earlier session cannot be resumed")

                self.hook = missing
                with self.assertRaises(steps.Blocked):
                    self.ask(3, records=records)
                self.assertEqual(len(self.calls), before + 1)
                self.assertTrue(self.calls[-1]["session"].resume)
        self.hook = None

    def test_changed_model_or_workspace_blocks_before_calling(self):
        self.ask(2)
        for change in ("model", "workspace"):
            with self.subTest(change=change):
                before = len(self.calls)
                if change == "model":
                    old = self.spec["models"]["proposer"]["model"]
                    self.spec["models"]["proposer"]["model"] = "another-model"
                    changes = None
                else:
                    changes = {"workspace": 'folders.run + "/different-workspace"'}
                try:
                    with self.assertRaises(steps.Blocked):
                        self.ask(3, changes=changes)
                finally:
                    if change == "model":
                        self.spec["models"]["proposer"]["model"] = old
                self.assertEqual(len(self.calls), before)

    def test_run_scope_requires_kept_session_and_explicit_workspace(self):
        for changes in ({"resume_session": False}, {"workspace": None}):
            with self.subTest(changes=changes):
                with self.assertRaises(steps.Blocked):
                    self.ask(2, changes=changes)
                self.assertEqual(self.calls, [])

    def test_schema_retry_and_failed_call_preserve_the_started_thread(self):
        self.spec["texts"]["schema"] = json.dumps({
            "type": "object", "properties": {"ok": {"type": "boolean"}},
            "required": ["ok"], "additionalProperties": False,
        })
        retry = {"attempts": 2, "retry_prompt": '"Retry the task: {prompt}. Previous: {previous}"'}
        self.responses = ["bad JSON", '{"ok": true}']
        result = self.ask(2, changes={**retry, "schema": "texts.schema"})
        self.assertTrue(result["ok"])
        self.assertEqual([call["session"].resume for call in self.calls], [False, True])
        self.assertEqual(len({call["id"] for call in self.calls}), 1)
        self.assertIn("bad JSON", self.calls[-1]["prompt"])

        def fail_once(call):
            self.hook = None
            raise runtime.InfrastructureError("A test failure after the session was saved")

        self.hook = fail_once
        self.ask(3, changes=retry)
        self.assertEqual(len({call["id"] for call in self.calls}), 1)
        self.assertTrue(all(call["session"].resume for call in self.calls[1:]))

    def test_old_per_round_session_records_are_adopted(self):
        first = self.ask(2, changes={"session_scope": "step"})
        path = self.records / "rounds" / "02" / "proposal" / "session.json"
        saved = runtime.read_json(path)
        runtime.write_json(path, {key: saved[key] for key in ("backend", "id", "call")})
        second = self.ask(3)
        self.assertEqual(first["session"], second["session"])
        adopted = runtime.read_json(self.records / "rounds" / "03" / "proposal" / "session.json")
        self.assertEqual(adopted["workspace"], str(self.records / "workspace"))
        self.assertEqual(adopted["model"], self.spec["models"]["proposer"]["model"])

    def test_missing_current_session_pointer_does_not_fall_back_to_prior_round(self):
        self.ask(2)
        self.ask(3)
        (self.records / "rounds" / "03" / "proposal" / "session.json").unlink()
        with self.assertRaises(steps.Blocked):
            self.ask(3)
        self.assertEqual(len(self.calls), 2)

    def test_corrupt_or_missing_prior_session_blocks_without_new_call(self):
        for broken in ("missing", "invalid JSON"):
            with self.subTest(broken=broken):
                records = self.root / broken.replace(" ", "-")
                self.ask(2, records=records)
                path = records / "rounds" / "02" / "proposal" / "session.json"
                if broken == "missing":
                    path.unlink()
                else:
                    path.write_text(broken, encoding="utf-8")
                before = len(self.calls)
                with self.assertRaises(steps.Blocked):
                    self.ask(3, records=records)
                self.assertEqual(len(self.calls), before)

    def test_resumed_cli_cannot_replace_the_saved_thread_id(self):
        first = self.ask(2)
        step, context = self.context(3)

        def wrong_thread(model, prompt, call_dir, workspace, session, **options):
            options["on_session"]("unexpected-replacement-thread")
            return {"text": "done", "session_id": "unexpected-replacement-thread"}

        with patch.object(runtime, "ask_call", side_effect=wrong_thread):
            with self.assertRaises(steps.Blocked):
                steps.ask(step, context)
        saved = runtime.read_json(context.place.folder / "session.json")
        self.assertEqual(saved["id"], first["session"])

    def test_real_cli_adapter_counts_only_each_rounds_increment(self):
        home = self.root / "codex-home"
        home.mkdir()
        self.spec["models"]["proposer"]["env"] = {"CODEX_HOME": str(home)}
        identifiers = []
        with patch.object(runtime, "SANDBOX", False), patch.object(runtime, "WARN", lambda *_: None):
            for number in (2, 3, 4):
                step, context = self.context(number)
                output = steps.ask(step, context)
                identifiers.append(output["session"])
                call = context.place.folder / "call-001"
                usage = runtime.read_json(call / "usage.json")
                self.assertEqual(sum(item["input_tokens"] for item in usage), 1200)
                self.assertEqual(sum(item["output_tokens"] for item in usage), 300)
                raw = runtime.read_events(call / "stdout.jsonl")
                completed = [event for event in raw if event.get("type") == "turn.completed"]
                self.assertEqual(completed[-1]["usage"]["input_tokens"], 1200 * (number - 1))
        self.assertEqual(len(set(identifiers)), 1)


if __name__ == "__main__":
    unittest.main()
