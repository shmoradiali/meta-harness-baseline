"""The shipped workflow of the code search (workflows/workflow.yaml), offline: a clean `run.py
check`, what the proposer is told and may read, the result and summary formulas, the instances
against datasets/negsssp/MANIFEST.json, and two rounds of the search end to end on two small
graphs, with the web UI demo's stand-in proposer (ui/demo/fake_codex.py) and the real evaluator
(the toolchain, bubblewrap and the checker: skipped without them). No model is called.

    PYTHONPATH=runner:tests .venv/bin/python -B -m unittest test_shipped_workflow
"""
import hashlib
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

import steps
import workflow
from workflow import formula

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "workflows" / "workflow.yaml"
PYTHON = ROOT / ".venv" / "bin" / "python"
TOOLCHAIN = Path("~/.local/share/mhc-toolchain").expanduser()
CHECKER = ROOT / "datasets" / "negsssp" / "bin" / "check"
JOBS = ROOT / "jobs"


def shipped():
    return workflow.load(str(SHIPPED))[0]


def run_py(*args, config=SHIPPED, env=None):
    return subprocess.run([str(PYTHON if PYTHON.exists() else sys.executable), "-B",
                           str(ROOT / "runner" / "run.py"), *args, "--config", str(config)],
                          capture_output=True, text=True, cwd=ROOT, env=env, timeout=1800)


class ShippedCheckTests(unittest.TestCase):
    def test_run_py_check_is_clean_with_every_instance_k_times(self):
        done = run_py("check", "--json")
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        report = json.loads(done.stdout)
        self.assertEqual(report.get("warnings"), [], report.get("warnings"))
        cards = [path for path in JOBS.glob("*.md") if path.name != "README.md"]
        self.assertEqual(len(cards), len(json.loads((ROOT / "datasets" / "negsssp" / "MANIFEST.json")
                                                    .read_text())["instances"]))
        self.assertEqual(shipped().flows["search"]["variables"]["k"], 3)


class ProposerTests(unittest.TestCase):
    def rendered(self, round_number=4):
        wf = shipped()
        values = {"task": wf.texts["research_task"].strip(), "round": round_number,
                  "records": "/R", "problems": "/P", "checker": "/C", "toolchain": "/T",
                  "papers": "/A", "runner": "/U",
                  "time_limit_seconds": wf.sections["limits"]["problem_timeout_seconds"],
                  "build_timeout_seconds": wf.sections["limits"]["build_timeout_seconds"],
                  "k": wf.flows["search"]["variables"]["k"]}
        done = run_py("render", "--text", "proposer_prompt", "--values", json.dumps(values))
        self.assertEqual(done.returncode, 0, done.stderr[-2000:])
        return done.stdout

    def test_the_prompt_tells_the_round_but_never_how_many(self):
        text = self.rendered()
        self.assertTrue(text.startswith("Round 4. Your task:"), text[:80])
        self.assertIn("no fixed last round", text)
        for words in (" of 10", "the last round", "final round", "{rounds}", "handed over"):
            self.assertNotIn(words, text)

    def test_the_prompt_states_the_rules_the_evaluator_applies(self):
        text = self.rendered()
        wf = shipped()
        for words in (f"time limit of {wf.sections['limits']['problem_timeout_seconds']} seconds",
                      f"after {wf.sections['limits']['build_timeout_seconds']} seconds",
                      "one CPU core", "without network", "`solver INPUT OUTPUT`", "/C/check",
                      "geometric mean", "profile.txt", "rationale.md", "/T"):
            self.assertIn(words, text)
        self.assertNotIn("{", text.replace("{id}", ""))  # every placeholder filled

    def test_the_proposer_reads_what_it_needs_and_keeps_the_network(self):
        step = shipped().steps["proposal"]
        self.assertTrue(step["network"])
        self.assertEqual(step["reads"], ['folders.run + "/rounds"', "folders.problems",
                                         "folders.checker", "folders.toolchain", "folders.papers",
                                         "folders.runner"])
        self.assertEqual(step["must_exist"], ['proposal.workspace + "/src/build.sh"'])
        never = shipped().runner["never_readable"]
        for path in ("~/.config/meta-harness", "~/.codex", "/home/jyonggang/meta-harness-matharena"):
            self.assertIn(path, never)


class ResultTests(unittest.TestCase):
    """The result step's formulas for each kind of run."""

    def result(self, solver, base=None, profile=None):
        wf = shipped()
        step = next(s for s in wf.steps["evaluation"]["do"] if s["id"] == "result")
        names = {**wf.sections, "problem": {"id": "x-c1", "base": "x", "rep": 1},
                 "solver": solver, "seed_seconds": {"x": base} if base else {},
                 "profile": {"profile": profile}}
        for key, text in step["compute"].items():
            names[key] = formula(text, names)
        return names

    def test_categories_times_and_speedups(self):
        limit = shipped().sections["limits"]["problem_timeout_seconds"]
        ok = {"status": "ok", "correct": True, "seconds": 2.5, "cpu_seconds": 2.0,
              "cpus_exceeded": False}
        cases = {
            "pass": (ok, ("PASS", 1, 2.0)),
            "wrong": ({**ok, "correct": False}, ("WRONG", 0, limit)),
            "cpu rule": ({**ok, "cpus_exceeded": True}, ("CPU_RULE", 0, limit)),
            "limit": ({"status": "limit", "correct": None, "seconds": 301.0, "cpu_seconds": 300.0,
                       "cpus_exceeded": False}, ("LIMIT_EXCEEDED", 0, limit)),
            "crash": ({"status": "crash", "correct": None, "seconds": 0.1, "cpu_seconds": 0.1,
                       "cpus_exceeded": False}, ("CRASH", 0, limit)),
            "no build": ({"status": "failed", "correct": None, "seconds": None,
                          "cpu_seconds": None, "cpus_exceeded": False}, ("BUILD_FAILURE", 0, limit)),
        }
        for name, (solver, expected) in cases.items():
            with self.subTest(name):
                found = self.result(solver)
                self.assertEqual((found["category"], found["score"], found["seconds"]), expected)
                self.assertIsNone(found["speedup"])  # round 1: no base yet
        self.assertEqual(self.result(ok, base=6.0)["speedup"], 3.0)
        self.assertEqual(self.result({**ok, "correct": False}, base=6.0)["speedup"], 6.0 / limit)


class SummaryTests(unittest.TestCase):
    def test_the_figures(self):
        evaluation = shipped().steps["evaluation"]

        def item(base, correct, seconds, speedup):
            return {"problem": {"base": base}, "solver": {"max_rss_mb": 10.0, "seconds": seconds},
                    "result": {"category": "PASS" if correct else "WRONG", "correct": correct,
                               "score": 1 if correct else 0, "seconds": seconds,
                               "speedup": speedup}}

        items = [item("a", True, 1.0, 2.0), item("a", True, 1.0, 8.0),
                 item("b", True, 4.0, 1.0), item("b", False, 300.0, 0.01)]
        summary = steps.aggregate(evaluation["summary"], items)
        self.assertAlmostEqual(summary["speedup"], math.sqrt(4.0 * math.sqrt(0.01)), places=3)
        self.assertEqual(summary["correct_rate"], 0.75)
        self.assertEqual(summary["expected_seconds"], 2.5)  # (1 + 4) / 2, correct runs only
        self.assertEqual(summary["seconds_by_problem"], {"a": 1.0, "b": 152.0})
        self.assertEqual((summary["pass"], summary["wrong"], summary["solved"]), (3, 1, 2))
        # Round 1's means become the base of every later speedup.
        rule = evaluation["set"]["seed_seconds"]
        names = {"evaluation": summary, "seed_seconds": {"old": 1}}
        self.assertEqual(formula(rule, {**names, "round": 1}), summary["seconds_by_problem"])
        self.assertEqual(formula(rule, {**names, "round": 2}), {"old": 1})


class DataTests(unittest.TestCase):
    def test_the_cards_and_graphs_are_the_manifests(self):
        manifest = json.loads((ROOT / "datasets" / "negsssp" / "MANIFEST.json").read_text())["instances"]
        cards = {path.stem for path in JOBS.glob("*.md") if path.name != "README.md"}
        self.assertEqual(cards, set(manifest))
        for name, entry in manifest.items():
            card = (JOBS / f"{name}.md").read_text()
            self.assertIn(f"{entry['n']} nodes, {entry['m']} arcs, source {entry['source']}", card)
            graph = JOBS / f"{name}.sp"
            if graph.is_file():
                self.assertEqual(hashlib.sha256(graph.read_bytes()).hexdigest(), entry["sha256"], name)


@unittest.skipUnless((TOOLCHAIN / "bin" / "g++").is_file() and shutil.which("bwrap")
                     and CHECKER.is_file(),
                     "needs the toolchain, bubblewrap and the built checker (datasets/negsssp/build.py)")
class EndToEndTests(unittest.TestCase):
    """Two rounds: the seed, then the demo's stand-in proposer (which only changes build.sh's
    optimization flags), each built, run k = 2 times per instance, checked and profiled."""

    def test_two_rounds_of_the_search(self):
        base = Path(tempfile.mkdtemp(prefix="mhc-e2e-"))
        try:
            jobs = base / "jobs"
            jobs.mkdir()
            shutil.copy(JOBS / "README.md", jobs)
            (jobs / "small.md").write_text("# small\n\nA small graph.\n")
            (jobs / "small.sp").write_text("p sp 4 4\nn 1\na 1 2 -1\na 2 3 2\na 1 3 5\na 3 4 -3\n")
            (jobs / "cycle.md").write_text("# cycle\n\nA negative cycle.\n")
            (jobs / "cycle.sp").write_text("p sp 3 3\nn 1\na 1 2 1\na 2 3 -2\na 3 2 1\n")
            data = yaml.safe_load(SHIPPED.read_text())
            data["folders"].update(run=str(base / "run"), problems=str(jobs),
                                   checker=str(CHECKER.parent), papers=str(base / "papers"),
                                   papers_archive=str(base / "archive"), research=str(base / "research"),
                                   runner=str(ROOT / "runner"), toolchain=str(TOOLCHAIN))
            (base / "papers").mkdir()
            data["models"]["proposer"].update(
                command=[sys.executable, "-B", str(ROOT / "ui" / "demo" / "fake_codex.py")],
                stand_in=True)
            for key in ("api_key", "api_url", "api_header"):
                data["models"]["proposer"].pop(key, None)
            data["flows"]["search"]["variables"].update(rounds=2, k=2,
                                                        seed_program=str(ROOT / "seeds" / "baseline"))
            for text in data["texts"].values():
                if isinstance(text, dict) and "file" in text:
                    text["file"] = str((SHIPPED.parent / text["file"]).resolve())
            config = base / "workflow.yaml"
            config.write_text(yaml.safe_dump(data, sort_keys=False))
            done = run_py("search", config=config, env={**os.environ, "MH_DEMO_SPEED": "0"})
            self.assertIn("reached its end", done.stdout + done.stderr, (done.stdout + done.stderr)[-3000:])
            index = json.loads((base / "run" / "rounds" / "index.json").read_text())
            figures = [row["summary"]["evaluation"] for row in index["rounds"]]
            self.assertEqual([f["correct_rate"] for f in figures], [1.0, 1.0])
            self.assertIsNone(figures[0]["speedup"])
            self.assertGreater(figures[1]["speedup"], 0)
            self.assertEqual(index["rounds"][0]["set"]["seed_seconds"].keys(), {"small", "cycle"})
            rounds = base / "run" / "rounds"
            self.assertIn("-O3", (rounds / "02" / "harness" / "build.sh").read_text())
            run = rounds / "02" / "evaluation" / "problem_cycle-c1"
            result = json.loads((run / "result.json").read_text())
            self.assertEqual((result["category"], result["verdict"]["answer"]), ("PASS", "negative-cycle"))
            self.assertTrue((run / "solver-001" / "check.json").is_file())
            self.assertTrue((run / "profile-001" / "profile.txt").is_file())
            self.assertFalse((rounds / "02" / "evaluation" / "problem_cycle-c2" / "profile-001").exists())
            prompt = (rounds / "02" / "proposal" / "call-001" / "prompt.txt").read_text()
            self.assertTrue(prompt.startswith("Round 2. Your task:"))
        finally:
            shutil.rmtree(base, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
