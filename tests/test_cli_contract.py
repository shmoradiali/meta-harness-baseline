"""Run-level fixed parameters and workflow dispatch; no inference."""

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

import steps
import workflow


class ContractTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mh-cli-contract-")
        self.addCleanup(temporary.cleanup)
        self.records = Path(temporary.name)
        self.model = {"backend": "codex", "model": "gpt-6.1-sol", "effort": "max",
                      "sub_agents": False, "agent_threads": 1, "fast": False}

    def freeze(self, **changes):
        steps.freeze_model_policy(self.records, [{**self.model, **changes}])

    def test_freeze_is_idempotent_and_excludes_credentials(self):
        self.freeze(env={"OPENAI_API_KEY": "never-record-this"})
        self.freeze()
        contents = (self.records / "fixed-base-model.json").read_text()
        self.assertNotIn("never-record", contents)
        self.assertEqual(json.loads(contents), {
            "model": "gpt-6.1-sol", "reasoning_effort": "max", "fast": False,
        })

    def test_each_fixed_setting_rejects_change_in_existing_run(self):
        self.freeze()
        for change in ({"model": "other"}, {"effort": "low"}, {"fast": True}):
            with self.subTest(change=change), self.assertRaises(steps.Blocked):
                self.freeze(**change)
        self.freeze()  # A rejection must not overwrite the frozen policy.

    def test_agent_settings_are_defaults_not_frozen(self):
        self.freeze()
        before = (self.records / "fixed-base-model.json").read_text()
        self.freeze(sub_agents=True, agent_threads=4)
        self.freeze(sub_agents=False, agent_threads=2)
        self.assertEqual((self.records / "fixed-base-model.json").read_text(), before)

    def test_an_earlier_runs_file_with_agent_settings_does_not_block(self):
        earlier = {"model": "gpt-6.1-sol", "reasoning_effort": "max", "sub_agents": False,
                   "agent_threads": 1, "fast": False}
        path = self.records / "fixed-base-model.json"
        path.write_text(json.dumps(earlier, indent=2) + "\n")
        self.freeze()
        self.freeze(sub_agents=True, agent_threads=3)
        self.assertEqual(json.loads(path.read_text()), earlier)  # kept as it was
        for change in ({"model": "other"}, {"effort": "low"}, {"fast": True}):
            with self.subTest(change=change), self.assertRaises(steps.Blocked):
                self.freeze(**change)

    def test_proposer_can_change_unfrozen_orchestration_defaults(self):
        self.freeze(web_search="disabled", compact_tokens=10000)
        self.freeze(web_search="live", compact_tokens=20000, shell=False)

    def test_parallel_evaluations_freeze_one_policy(self):
        with ThreadPoolExecutor(max_workers=8) as executor:
            list(executor.map(lambda _: self.freeze(), range(24)))
        self.assertEqual(json.loads((self.records / "fixed-base-model.json").read_text())[
            "model"], "gpt-6.1-sol")

    def test_corrupt_policy_is_not_silently_replaced(self):
        (self.records / "fixed-base-model.json").write_text("unfinished")
        with self.assertRaises(steps.Blocked):
            self.freeze()
        self.assertEqual((self.records / "fixed-base-model.json").read_text(), "unfinished")

    def test_exactly_one_codex_model_required(self):
        for models in ([], [self.model, self.model], [{**self.model, "backend": "claude"}]):
            with self.subTest(models=models), self.assertRaises(steps.Blocked):
                steps.freeze_model_policy(self.records, models)

    def warnings(self, models, selected, api="codex-cli-v1"):
        found = []
        workflow.check_run_harness(SimpleNamespace(models=models, texts={}),
                                  lambda message, path: found.append(message), "steps.solver",
                                  {"api": api, "models": selected})
        return found

    def test_workflow_rejects_backend_selection_but_not_agent_defaults(self):
        self.assertEqual(self.warnings({"base": self.model}, ["base"]), [])
        self.assertTrue(self.warnings({"base": self.model}, []))
        self.assertTrue(self.warnings({"base": {**self.model, "backend": "claude"}}, ["base"]))
        # sub_agents/agent_threads are only the harness's defaults: any combination is valid.
        for agents in ({"agent_threads": 2}, {"agent_threads": 2, "sub_agents": True}):
            with self.subTest(agents=agents):
                self.assertEqual(self.warnings({"base": {**self.model, **agents}}, ["base"]), [])


if __name__ == "__main__":
    unittest.main()
