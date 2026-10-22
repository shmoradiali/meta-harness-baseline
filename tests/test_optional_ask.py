"""An ask step with `optional: true` (the audit of a proof answer, in no score): when every attempt
fails (a call that failed for good, or no reply that held its schema or `valid`), the step goes on
with an empty text, a warning in warnings.jsonl, error.json and, for an inner step, result.json
(`failed`: true), which a Continue of its item reuses; its item and the flow go on. Without it the
item fails and the flow pauses, as before; a pause (runtime.Interruption) is never taken for a
failure. And workflow.check_ask's check of the new key. No model call: runtime.ask_call patched."""

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import engine
import runtime
import steps
import workflow

OPTIONAL_FILE = """\
version: 2
folders: {run: RUN, data: DATA}
models:
  judge: {backend: claude, command: [claude], model: m, effort: high, web_search: disabled}
flows:
  main: {records: folders.run, start: evaluate, nodes: {evaluate: {steps: [evaluation], next: end}}}
steps:
  evaluation:
    kind: for_each
    items: read_json(folders.data + "/items.json").items
    as: problem
    do:
    - {id: audit, kind: ask, private: true, model: judge, prompt: texts.p, values: {name: problem.id}OPTIONAL}
    - id: claim
      kind: compute
      compute: {refutation: '"shown" if "<refutation>shown</refutation>" in audit.text else "unknown"'}
    summary:
      unknown: {count: claim.refutation == "unknown"}
texts:
  p: 'Audit {name}.'
"""
# The runtime settings engine.run takes from the file (engine.configure_runtime): restored after it.
RUNTIME_SETTINGS = ("RETRY_DELAYS", "TRANSIENT_WINDOW_SECONDS", "STARTUP_WATCHDOG", "CODEX_TRIMS",
                    "CODEX_SUB_AGENTS", "NETWORK_SITES", "CLAUDE_ENV", "COPY_LIMIT", "SANDBOX",
                    "CLI_TRANSPORT_SANDBOX")


class OptionalAskTests(unittest.TestCase):
    def setUp(self):
        for name in RUNTIME_SETTINGS:
            patcher = patch.object(runtime, name, getattr(runtime, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        runtime.INTERRUPT.clear()
        self.addCleanup(runtime.INTERRUPT.clear)
        temporary = tempfile.TemporaryDirectory(prefix="mh-optional-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        (self.root / "data").mkdir()
        (self.root / "data" / "items.json").write_text(json.dumps({"items": [{"id": "a"}, {"id": "b"}]}))
        self.tried = self.root / "run" / "private" / "evaluation" / "problem_a" / "audit-001"

    def run_flow(self, optional, failure):
        """The flow, with item a's audit call raising `failure` and item b's answered."""
        path = self.root / "workflow.yaml"
        path.write_text(OPTIONAL_FILE.replace("RUN", str(self.root / "run")).replace("DATA", str(self.root / "data"))
                        .replace("OPTIONAL", ", optional: true" if optional else ""))
        loaded, _ = workflow.load(path)
        sent = []

        def ask_call(model, prompt, call, workspace, session, **options):
            sent.append(prompt)
            if "Audit a." in prompt:
                raise failure
            return {"text": "<refutation>shown</refutation>", "session_id": "s", "warnings": {}, "usage": []}

        with patch.object(runtime, "ask_call", side_effect=ask_call):
            return engine.run(loaded, "main"), sent

    def test_a_failed_call_is_an_empty_reply_and_the_flow_goes_on(self):
        result, sent = self.run_flow(True, runtime.InfrastructureError("timed out after 3600 s"))
        self.assertEqual(result["state"], "finished", result)
        self.assertEqual(len(sent), 2)  # one attempt each: the failed call is not asked again
        run = self.root / "run"
        self.assertEqual(json.loads((run / "evaluation.json").read_text())["outputs"], {"unknown": 1})
        self.assertIn("timed out after 3600 s", (self.tried / "error.json").read_text())
        kept = json.loads((self.tried / "result.json").read_text())
        self.assertEqual({key: kept[key] for key in ("text", "failed", "attempts")},
                         {"text": "", "failed": True, "attempts": 1})
        self.assertEqual([entry["attempt"] for entry in kept["failed_attempts"]], [1])
        warnings = [json.loads(line) for line in (run / "warnings.jsonl").read_text().splitlines()]
        found = [entry for entry in warnings if "step audit (optional)" in entry["text"]]
        self.assertEqual(len(found), 1, warnings)
        self.assertIn("it goes on with an empty text", found[0]["text"])
        # A Continue of the item reuses the try: its outputs, and no call.
        folder, outputs = steps.ask_try(self.tried.parent, "audit", {"id": "audit"},
                                        SimpleNamespace(scope=lambda step: {}))
        self.assertEqual(folder, self.tried)
        self.assertEqual((outputs["text"], outputs["failed"], outputs["session"]), ("", True, None))

    def test_a_reply_that_never_holds_valid_is_a_failure_too(self):
        path = self.root / "workflow.yaml"
        path.write_text(OPTIONAL_FILE.replace("RUN", str(self.root / "run")).replace("DATA", str(self.root / "data"))
                        .replace("OPTIONAL", ", optional: true, valid: '\"<refutation>\" in reply'"))
        loaded, _ = workflow.load(path)
        replies = {"Audit a.": "no tag", "Audit b.": "<refutation>shown</refutation>"}
        with patch.object(runtime, "ask_call", side_effect=lambda model, prompt, *rest, **options: {
                "text": replies[prompt], "session_id": "s", "warnings": {}, "usage": []}):
            result = engine.run(loaded, "main")
        self.assertEqual(result["state"], "finished", result)
        self.assertEqual(json.loads((self.root / "run" / "evaluation.json").read_text())["outputs"], {"unknown": 1})
        self.assertIs(json.loads((self.tried / "result.json").read_text())["failed"], True)

    def test_without_optional_the_item_fails_and_the_flow_pauses(self):
        result, _ = self.run_flow(False, runtime.InfrastructureError("timed out after 3600 s"))
        self.assertEqual((result["state"], result["reason"]), ("paused", "blocked"), result)
        self.assertTrue((self.tried / "error.json").is_file())
        self.assertFalse((self.tried / "result.json").exists())

    def test_a_pause_is_never_an_empty_reply(self):
        result, _ = self.run_flow(True, runtime.Interruption("usage_limit", "the usage limit"))
        self.assertEqual(result["state"], "paused", result)
        self.assertFalse((self.tried / "result.json").exists())
        self.assertFalse((self.tried / "error.json").exists())


class OptionalKeyTests(unittest.TestCase):
    """`optional` is an ask step's key, false unless the step says true; anything but true or
    false is a warning of run.py check."""

    def warnings(self, **changes):
        step = {"kind": "ask", "model": "judge", "prompt": "'p'", **changes}
        found = []
        workflow.check_ask(SimpleNamespace(models={"judge": {"backend": "claude"}}, texts={}),
                           lambda text, where: found.append(text), "steps.x", step)
        return found

    def test_a_key_of_the_ask_step_false_by_default(self):
        self.assertIs(workflow.KIND_KEYS["ask"]["optional"], False)
        for value in (True, False):
            with self.subTest(value=value):
                self.assertFalse([text for text in self.warnings(optional=value) if "optional" in text])

    def test_true_or_false_only(self):
        for value in ("yes", 1, None):
            with self.subTest(value=value):
                self.assertIn("steps.x.optional must be true or false", self.warnings(optional=value))


if __name__ == "__main__":
    unittest.main()
