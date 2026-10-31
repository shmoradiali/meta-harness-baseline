"""The offline demo (Overview, Run offline demo): the workflow file server.App._write_demo writes from
the shipped one, and a whole demo search and research on the stand-ins of ui/demo (run.py itself, no
model call, no network). It needs neither fakerun.py nor support.py.

    cd <repository> && PYTHONPATH=runner .venv/bin/python -B -m unittest discover -s ui/tests -p test_demo.py -v

The shipped workflow is the code search's since 2026-10-30: a round builds a C++ program (the seed, then
the proposer's) and runs it, timed, checked and profiled, on every instance of jobs/. The demo keeps that
real (the build, the runs, the checker and the profiler run as in a real search: its search takes about a
minute) and plays only the models: the proposer (stand_in.proposal builds the last round's program with
other compiler flags) and the researcher. Its instances are copies of small ones of the repository's
jobs/, so the tests that write a demo need them built (datasets/negsssp/build.py: the graphs and the
checker), and are skipped where they are not.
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
    import scan  # noqa: E402
    import server  # noqa: E402
    import settings  # noqa: E402
needs_yaml = unittest.skipUnless(yaml, "needs PyYAML, which the UI server needs too")
# What the demo copies and runs: the repository's instances (each one's card and graph) and its checker.
BUILT = all((ROOT / "data" / f"{name}{suffix}").is_file()
            for name in ("bad-gor-1e4-1", "grid-nhard-1e4-1", "planted-long-1e4-1")
            for suffix in (".md", ".sp")) and (ROOT / "datasets" / "negsssp" / "bin" / "check").is_file()
needs_instances = unittest.skipUnless(BUILT, "needs the instances and the checker built (python3 datasets/negsssp/build.py)")


def run_py(base, *arguments):
    """runner/run.py in the demo's folder, as the UI's job starts it (the stand-ins' pace 0)."""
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
        # Outside /tmp, as runs/ui-demo/ is.
        self.base = Path(tempfile.mkdtemp(prefix="test-ui-demo-", dir=runs)).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)

    def written(self, **options):
        return server.App._write_demo(self.base, sys.executable, **options)

    @needs_instances
    def test_the_demo_file_is_the_shipped_file_with_the_demos_values(self):
        config = self.written(rounds=3, problems=2, workers=2, speed=0)
        text = config.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("# OFFLINE DEMO"))
        loaded = settings.read_config(config)
        workflow = loaded["workflow"]
        self.assertIsNone(loaded["error"])
        shipped = settings.read_config(ROOT / "workflows" / "workflow.yaml")["workflow"]
        # run.py check: no warning (every model is a stand-in it can resolve, and needs no key).
        runner_workflow = settings.runner_module("workflow")
        engine = settings.runner_module("engine")
        found, notes = runner_workflow.load(config)
        checked = engine.check(found, list(notes) + list(runner_workflow.check(found)))
        self.assertEqual([warning["text"] for warning in checked["warnings"]], [])
        # The models are the shipped file's (the proposer and the researcher: no base model, no judge), each a stand-in.
        self.assertEqual(sorted(workflow.models), sorted(shipped.models))
        for name, entry in workflow.models.items():
            self.assertEqual(entry["timeout_seconds"], 600, name)
            self.assertIn("fake_", entry["command"][-1], name)
            self.assertEqual(entry.get("stand_in"), True if entry["backend"] == "codex" else None, name)
            self.assertEqual(entry["env"]["MH_DEMO_STATE"], str(self.base / "stand-in-state"), name)
            self.assertEqual(entry["env"]["MH_DEMO_SPEED"], "0", name)
            for key in ("api_key", "api_url", "api_header"):
                self.assertNotIn(key, entry, name)
            if entry.get("effort") != "ultra":
                self.assertIs(entry.get("sub_agents", False), False, name)
        variables = workflow.flows["search"]["variables"]
        self.assertEqual((variables["rounds"], variables["k"]), (3, 2))
        self.assertNotIn("seed_program", variables)  # round 1's program is the proposer's
        self.assertEqual(workflow.steps["evaluation"]["parallel"], 2)
        self.assertEqual(workflow.sections["limits"]["problem_timeout_seconds"], 60)
        # The demo's own folders, and the repository's (or the machine's) for the rest: the checker, the runner, the
        # programs' toolchain; the program steps keep their real tool roots.
        own = ("run", "problems", "data", "papers", "papers_archive", "research")
        for name, folder in workflow.folders.items():
            if name in own:
                self.assertTrue(str(folder).startswith(str(self.base)), (name, folder))
            else:
                self.assertEqual(Path(folder), Path(shipped.folders[name]), name)
        self.assertEqual(Path(workflow.folders["checker"]), ROOT / "datasets" / "negsssp" / "bin")
        self.assertEqual(workflow.sections["runner"]["program"]["tool_roots"],
                         shipped.sections["runner"]["program"]["tool_roots"])
        names = ["README.md", "grid-nhard-1e4-1.md", "grid-nhard-1e4-1.sp", "planted-long-1e4-1.md",
                 "planted-long-1e4-1.sp"]
        for folder in ("jobs", "data"):  # evaluated, and the demo's collection
            self.assertEqual(sorted(path.name for path in (self.base / folder).iterdir()), names)
            for name in names:
                self.assertEqual((self.base / folder / name).read_bytes(), (ROOT / "data" / name).read_bytes(), name)
        self.assertFalse((self.base / "answers").exists() or (self.base / "calibration").exists())
        for name, file in workflow.text_files.items():
            self.assertEqual(file.parent, self.base / "prompts", "the prompt files are the demo's copies")
            self.assertEqual(file.read_bytes(), (ROOT / "prompts" / file.name).read_bytes())

    @needs_instances
    def test_the_sandbox_follows_the_codex_cli_and_unbuilt_instances_are_named(self):
        config = self.written(problems=1, sandbox=False)
        self.assertIs(settings.read_config(config)["workflow"].sections["runner"]["sandbox"], False)
        with mock.patch.object(server.shutil, "which", lambda name: None):
            config = self.written(problems=1)
        self.assertIs(settings.read_config(config)["workflow"].sections["runner"]["sandbox"], False)
        # An instance that is not built: the demo says what to build first, and writes no workflow file.
        (self.base / "workflow.yaml").unlink()
        with mock.patch.object(server, "DEMO_PROBLEMS", ("no-such-instance",)):
            with self.assertRaises(server.ApiError) as raised:
                self.written(problems=1)
        self.assertEqual(raised.exception.status, 409)
        self.assertIn("no-such-instance.sp", str(raised.exception))
        self.assertIn("datasets/negsssp/build.py", str(raised.exception))
        self.assertFalse((self.base / "workflow.yaml").exists())

    @needs_instances
    @unittest.skipUnless(sys.platform == "linux" and shutil.which("bwrap"), "the programs run in bubblewrap (Linux)")
    def test_a_demo_search_and_research_run_on_the_stand_ins(self):
        self.written(rounds=2, problems=2, workers=2, speed=0)
        done = run_py(self.base, "search")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Finished: the flow search reached its end (round 2)", done.stdout, done.stderr)
        records = self.base / "run"
        index = json.loads((records / "rounds" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual([row["round"] for row in index["rounds"]], [1, 2])
        first, second = index["rounds"]
        for row in index["rounds"]:
            summary = row["summary"]["evaluation"]
            self.assertEqual((summary["problems"], summary["runs"], summary["pass"], summary["correct_rate"]), (2, 4, 4, 1.0))
            self.assertIsInstance(summary["expected_seconds"], (int, float))
            self.assertEqual(index["other"]["build"][str(row["round"])]["status"], "ok")
        # Round 1 (the proposer's first program: there is no seed) is the base of the speedups; round 2
        # has one, and keeps round 1's times. Each program was checked (the stand-in checker accepts).
        self.assertNotIn("use_seed", first["steps"])
        self.assertIn("guarantee", first["steps"])
        self.assertIsNone(first["summary"]["evaluation"]["speedup"])
        self.assertGreater(second["summary"]["evaluation"]["speedup"], 0)
        self.assertEqual(first["set"]["base_seconds"], first["summary"]["evaluation"]["seconds_by_problem"])
        self.assertEqual(second["set"]["base_seconds"], first["set"]["base_seconds"])
        # Round 2's program is the proposer's: round 1's built with other flags, with its rationale.
        build = (records / "rounds" / "02" / "harness" / "build.sh").read_text(encoding="utf-8")
        self.assertIn("-O3 -march=native", build)
        self.assertTrue((records / "rounds" / "02" / "proposal" / "rationale.md").is_file())
        table = index["tables"]["evaluation"]
        self.assertLessEqual({"category", "score", "seconds", "speedup"}, set(table["columns"]))
        cells = [cell for by_round in table["items"].values() for cell in by_round.values()]
        self.assertEqual({cell["category"] for cell in cells}, {"PASS"})
        # No warning of the stand-ins' sessions (they have no sub-agents to count).
        warnings = (records / "warnings.jsonl").read_text(encoding="utf-8") if (records / "warnings.jsonl").exists() else ""
        self.assertNotIn("sub_agent_tokens", warnings)
        # What the pages read of it: the rounds view (the cells with their time and speedup) and one run in full (its
        # result, the checker's verdict, the profile of the first run of its instance, and the instance's card).
        programs = {"evaluation": {"solver": False, "profile": True}}
        view = scan.rounds_view(records, [("evaluation", "problem")], programs)
        cell = view["tables"]["evaluation"]["items"]["planted-long-1e4-1-c2"]["2"]
        self.assertEqual((cell["base"], cell["category"]), ("planted-long-1e4-1", "PASS"))
        self.assertGreater(cell["speedup"], 0)
        self.assertIsNone(view["live"])
        rows = scan.run_entry(records)["rounds"]
        self.assertEqual([(row["round"], row["seed"], row["correct_rate"]) for row in rows], [(1, False, 1.0), (2, False, 1.0)])
        detail = scan.evaluation_detail(records / "rounds" / "02" / "evaluation" / "problem_planted-long-1e4-1-c2",
                                        programs["evaluation"], self.base / "jobs")
        self.assertEqual((detail["kind"], detail["evaluation"]["problem"], detail["result"]["category"]),
                         ("program", "planted-long-1e4-1", "PASS"))
        program = detail["program"]
        self.assertEqual([run["name"] for run in program["runs"]], ["solver-001"])
        self.assertIs(program["runs"][0]["verdict"]["correct"], True)
        self.assertTrue(program["card"]["text"].startswith("# planted-long-1e4-1"))
        if program["profile"] is not None:  # the profiler of the toolchain (gperftools) or perf
            self.assertEqual(program["profile_of"], "planted-long-1e4-1-c1")
            self.assertTrue(program["profile"]["profile"]["self"])
        done = run_py(self.base, "research")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertTrue((self.base / "papers" / "index.md").is_file())


if __name__ == "__main__":
    unittest.main()
