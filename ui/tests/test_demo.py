"""The offline demo (Overview, Run offline demo): the workflow file server.App._write_demo writes from
the shipped one, and a whole demo search, research and calibration on the stand-ins of ui/demo
(run.py itself, no model call, no network). It needs neither fakerun.py nor support.py.

    cd <repository> && PYTHONPATH=runner .venv/bin/python -B -m unittest discover -s ui/tests -p test_demo.py -v

Until 2026-10-21 the demo could not run the shipped workflow: its Codex stand-in was refused as the
base model's Codex (a codex-cli-v1 run takes only a native one, unless the model is a `stand_in`),
its seed was the goal seed (whose app-server stand-in is gone), its problems had no references in
the judge's layout (answers/<id>/problem.md, reference.md) and its stand-ins spoke the old judge's
JSON and wrote solve(problem, llm) harnesses.
"""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
sys.path.append(str(UI))
sys.path.append(str(ROOT / "runner"))

try:
    import yaml  # noqa: F401  (the server and the runner's workflow module read YAML with it)
except ImportError:
    yaml = None

if yaml is not None:
    import server  # noqa: E402
    import settings  # noqa: E402
needs_yaml = unittest.skipUnless(yaml, "needs PyYAML, which the UI server needs too")


def run_py(base, *arguments):
    """runner/run.py in the demo's folder, as the UI's job starts it (the stand-ins' pace 0), with
    the user manager's bus that the base model's cgroup_limits need (systemd-run --user)."""
    names = ("HOME", "USER", "LANG", "PATH", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
    environment = {key: os.environ[key] for key in names if key in os.environ}
    environment.update(MH_DEMO_SPEED="0", MH_TRASH_DIR=str(base / "trash"))
    return subprocess.run([sys.executable, "-B", str(ROOT / "runner" / "run.py"), *arguments,
                           "--config", str(base / "workflow.yaml")],
                          cwd=ROOT, env=environment, capture_output=True, text=True, timeout=900)


@needs_yaml
class DemoTests(unittest.TestCase):
    def setUp(self):
        runs = ROOT / "runs"
        runs.mkdir(exist_ok=True)
        # Outside /tmp, as runs/ui-demo/: a work_mount namespace shows the episode's temp folder there.
        self.base = Path(tempfile.mkdtemp(prefix="test-ui-demo-", dir=runs)).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)

    def written(self, **options):
        return server.App._write_demo(self.base, sys.executable, **options)

    def test_the_demo_file_is_the_shipped_file_with_the_demos_values(self):
        config = self.written(rounds=3, problems=2, workers=2, speed=0)
        text = config.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# OFFLINE DEMO"))
        loaded = settings.read_config(config)
        workflow = loaded["workflow"]
        self.assertIsNone(loaded["error"])
        # run.py check: no warning (the base model's Codex is a stand-in it can resolve).
        runner_workflow = settings.runner_module("workflow")
        engine = settings.runner_module("engine")
        found, notes = runner_workflow.load(config)
        checked = engine.check(found, list(notes) + list(runner_workflow.check(found)))
        self.assertEqual([warning["text"] for warning in checked["warnings"]], [])
        for name, entry in workflow.models.items():
            self.assertEqual(entry["timeout_seconds"], 600, name)
            self.assertIn("fake_", entry["command"][-1], name)
            self.assertEqual(entry.get("stand_in"), True if entry["backend"] == "codex" else None, name)
            self.assertEqual(entry["env"]["MH_DEMO_STATE"], str(self.base / "stand-in-state"), name)
            self.assertEqual(entry["env"]["MH_DEMO_SPEED"], "0", name)
        variables = workflow.flows["search"]["variables"]
        self.assertEqual((variables["rounds"], variables["k"], variables["seed_harness"]),
                         (3, 2, str(ROOT / "seeds" / "baseline")))
        self.assertEqual(workflow.steps["evaluation"]["parallel"], 2)
        for name, folder in workflow.folders.items():
            expected = ROOT / "runner" if name == "runner" else None
            if expected is None:
                self.assertTrue(str(folder).startswith(str(self.base)), (name, folder))
            else:
                self.assertEqual(Path(folder), expected)
        self.assertEqual(sorted(path.name for path in (self.base / "jobs").iterdir()), ["answer-01.md", "proof-01.md"])
        for ident in ("answer-01", "proof-01"):
            self.assertEqual(sorted(path.name for path in (self.base / "answers" / ident).iterdir()),
                             ["problem.md", "reference.md"])
        items = json.loads((self.base / "calibration" / "items.json").read_text(encoding="utf-8"))["items"]
        self.assertEqual([(item["id"], item["points"], item["max_points"]) for item in items],
                         [("answer-01-r0", 1, 1), ("proof-01-r0", 3, 3)])
        for name, file in workflow.text_files.items():
            self.assertEqual(file.parent, self.base / "prompts", "the prompt files are the demo's copies")
            self.assertEqual(file.read_bytes(), (ROOT / "prompts" / file.name).read_bytes())

    def test_work_mount_and_tool_roots_are_left_out_where_this_machine_lacks_them(self):
        expand, home, missing = server.os.path.expanduser, str(Path.home()), str(self.base / "no-home")
        moved = lambda path: expand(path).replace(home, missing, 1) if str(path).startswith("~/") else expand(path)  # noqa: E731
        with mock.patch.object(server.shutil, "which", lambda name: None), \
                mock.patch.object(server.os.path, "expanduser", moved):
            config = self.written(problems=1, sandbox=False)
        model = settings.read_config(config)["workflow"].models["base_model"]
        self.assertNotIn("work_mount", model)
        self.assertNotIn("tool_roots", model)
        self.assertNotIn("cgroup_limits", model)  # no systemd-run
        # Nor without a user manager to make its scopes.
        with mock.patch.dict(server.os.environ, {"XDG_RUNTIME_DIR": ""}):
            config = self.written(problems=1, sandbox=False)
        self.assertNotIn("cgroup_limits", settings.read_config(config)["workflow"].models["base_model"])
        self.assertIs(settings.read_config(config)["workflow"].sections["runner"]["sandbox"], False)

    @unittest.skipUnless(os.name == "posix", "the demo's stand-ins run on Linux and macOS")
    def test_a_demo_search_research_and_calibration_run_on_the_stand_ins(self):
        self.written(rounds=2, problems=4, workers=4, speed=0)
        done = run_py(self.base, "search")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Finished: the flow search reached its end (round 2)", done.stdout, done.stderr)
        index = json.loads((self.base / "run" / "rounds" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual([row["round"] for row in index["rounds"]], [1, 2])
        for row in index["rounds"]:
            summary = row["summary"]["evaluation"]
            self.assertEqual((summary["problems"], summary["runs"], summary["harness_failures"]), (4, 8, 0))
            for key in ("expected_performance", "performance_answer", "performance_proof", "expected_cost",
                        "expected_cost_usd"):
                self.assertIsInstance(summary[key], (int, float), key)
        # Round 1 records this run's seed measurements; round 2 preserves them for later caps.
        first, second = index["rounds"]
        seed_summary = first["summary"]["evaluation"]
        self.assertEqual(first["set"]["seed_cost"], seed_summary["cap_cost_by_problem"])
        self.assertEqual(first["set"]["seed_cost_default"], seed_summary["cap_cost_mean"])
        self.assertEqual(len(first["set"]["seed_cost"]), 4)
        for key in ("seed_cost", "seed_cost_default"):
            self.assertEqual(second["set"][key], first["set"][key])
        # Round 2's harness is the proposer's: round 1's with the draft request in its instructions.
        harness = (self.base / "run" / "rounds" / "02" / "harness" / "harness.py").read_text(encoding="utf-8")
        self.assertIn("Keep your best answer so far in ANSWER.md", harness)
        self.assertIn('HARNESS_API = "codex-cli-v1"', harness)
        cells = [cell for by_round in index["tables"]["evaluation"]["items"].values() for cell in by_round.values()]
        self.assertTrue({cell["category"] for cell in cells} & {"PASS", "PARTIAL", "REJECT"})
        done = run_py(self.base, "research")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue((self.base / "papers" / "index.md").is_file())
        done = run_py(self.base, "calibrate")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        (agreement,) = self.base.glob("calibrate/*/calibration/agreement.json")
        self.assertEqual(json.loads(agreement.read_text(encoding="utf-8"))["exact"], 1.0)


if __name__ == "__main__":
    unittest.main()
