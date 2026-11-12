"""Offline tests of what the pages read of the code search's runs, the server's part (the pages' part is
ui/tests/js/figures.mjs, "a program's round"). No model, provider or network is involved, and no run:
the records are written here by hand, in the shapes runner/program.py and the shipped workflow leave.

    cd <repository> && PYTHONPATH=runner .venv/bin/python -B -m unittest discover -s ui/tests -p test_program.py -v

A round of the code search builds a program (build/build-NNN/) and runs it on every instance k times: an
item rounds/NN/evaluation/problem_<id>-c<n>/ holds its timed run (solver-NNN/: result.json, check.json,
stdout.txt, stderr.txt, output_head.txt), for the first run of an instance one more run under the
profiler (profile-NNN/: profile.json and profile.txt), and the item's result.json (its category, its
time as scored, its speedup). History takes a round's figures (its speedup, correct rate, time per
instance), the live cells of the round at work say which of its runs is at work, the evaluation detail
gives a run in full, and a copy step named handover hands over the last round's program.
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
sys.path.append(str(UI))
sys.path.append(str(ROOT / "runner"))

import scan  # noqa: E402

try:
    import yaml  # noqa: F401  (the server and the runner's workflow module read YAML with it)
except ImportError:
    yaml = None
needs_yaml = unittest.skipUnless(yaml, "needs PyYAML, which the UI server needs too")

PROGRAMS = {"evaluation": {"solver": False, "profile": True}}  # the shipped workflow's run_program steps
SUMMARY_1 = {"problems": 2, "runs": 4, "speedup": None, "correct_rate": 1.0, "expected_seconds": 0.531,
             "expected_wall_seconds": 0.61, "seconds_total": 2.12, "solved": 2, "pass": 4, "wrong": 0,
             "limit_exceeded": 0, "crashes": 0, "cpu_rule": 0, "build_failures": 0,
             "seconds_by_problem": {"bad-gor": 0.4, "planted-few": 0.66}, "speedup_by_problem": {},
             "max_rss_mb_max": 51.0}
SUMMARY_2 = dict(SUMMARY_1, speedup=1.2345, correct_rate=0.75, expected_seconds=0.43, wrong=1,
                 speedup_by_problem={"bad-gor": 1.118, "planted-few": 0.115}, **{"pass": 3})
TIMED = {"status": "ok", "seconds": 0.36, "user_seconds": 0.3, "sys_seconds": 0.02, "cpu_seconds": 0.32,
         "max_rss_mb": 51.2, "exit_code": 0, "signal": None, "processes": 1, "cores": [5],
         "cpus_exceeded": False, "timeout_seconds": 60, "input": "/r/jobs/bad-gor.sp", "profiled": False,
         "error": None, "output_bytes": 120,
         "verdict": {"correct": True, "answer": "distances", "reason": "", "n": 40001}, "correct": True}
PROFILE = {"ok": True, "tool": "gperftools", "samples": 320, "seconds": 0.32,
           "self": [{"function": f"f{n}", "samples": 1, "share": 0.01, "seconds": 0.001, "where": "?"} for n in range(60)],
           "total": [], "lines": [], "paths": [{"path": "main > read_graph", "samples": 200, "share": 0.625}]}


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path, value):
    return write(path, json.dumps(value))


class Records(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-program-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.records = self.root / "run"
        write_json(self.records / "run.json", {"version": 2, "id": "c1", "flow": "search"})

    def index(self, rounds):
        write_json(self.records / "rounds" / "index.json", {"flow": "search", "rounds": rounds, "tables": {}, "other": {}})

    def item(self, number, item, *, timed=None, stdout=None, profile=None, result=None, marker=None):
        """One item of round `number`'s evaluation: its timed run (solver-001: result.json `timed`, else an empty folder
        when stdout is None, or only stdout.txt), its profiled run (profile-001: profile.json `profile`, or an empty
        folder when profile is {}), its result.json and its marker."""
        folder = self.records / "rounds" / ("%02d" % number) / "evaluation" / f"problem_{item}"
        (folder / "solver-001").mkdir(parents=True, exist_ok=True)
        if stdout is not None:
            write(folder / "solver-001" / "stdout.txt", stdout)
        if timed is not None:
            write_json(folder / "solver-001" / "result.json", timed)
            write_json(folder / "solver-001" / "check.json", timed.get("verdict") or {})
            write(folder / "solver-001" / "output_head.txt", "distances\n0\n")
            write(folder / "solver-001" / "stderr.txt", "")
        if profile is not None:
            (folder / "profile-001").mkdir(exist_ok=True)
            if profile:
                write_json(folder / "profile-001" / "profile.json", profile)
                write(folder / "profile-001" / "profile.txt", "Where solver's time went.\n")
                write_json(folder / "profile-001" / "result.json", dict(TIMED, profiled=True, profile={"ok": True}))
        if result is not None:
            write_json(folder / "result.json", result)
        if marker is not None:
            write_json(folder.parent / f"problem_{item}.json", {"status": "done", "id": item, "outputs": marker})
        return folder


class HistoryTests(Records):
    def test_history_takes_a_program_round_s_figures_and_whether_it_copied_the_seed(self):
        write_json(self.records / "now.json", {"state": "finished", "flow": "search", "round": 2})
        self.index([
            {"round": 1, "steps": {"use_seed": "01/use_seed", "evaluation": "01/evaluation"}, "summary": {"evaluation": SUMMARY_1}},
            {"round": 2, "steps": {"proposal": "02/proposal", "evaluation": "02/evaluation"}, "summary": {"evaluation": SUMMARY_2}},
        ])
        rows = scan.run_entry(self.records)["rounds"]
        self.assertEqual([(row["round"], row["seed"]) for row in rows], [(1, True), (2, False)])
        self.assertEqual(sorted(rows[1]), sorted(("round", "seed", *scan.FIGURES)))
        self.assertEqual((rows[0]["speedup"], rows[0]["correct_rate"], rows[0]["expected_seconds"], rows[0]["expected_wall_seconds"]),
                         (None, 1.0, 0.531, 0.61))
        self.assertEqual((rows[1]["speedup"], rows[1]["runs"], rows[1]["pass"], rows[1]["wrong"]), (1.2345, 4, 3, 1))
        self.assertNotIn("seconds_by_problem", rows[1])  # a mapping: not a figure of the page

    def test_a_copy_named_handover_hands_over_the_last_round_s_program(self):
        rounds = self.records / "rounds"
        write_json(rounds / "03" / "handover.json", {"status": "done", "kind": "copy", "step": "handover", "round": 3,
                                                     "outputs": {"folder": "/elsewhere/run/rounds/03/handover",
                                                                 "from": "/elsewhere/run/rounds/02/harness"}})
        found = scan._handover(str(self.records))
        self.assertEqual(found, {"round": 2, "in_round": 3, "folder": str(rounds / "03" / "handover"), "ranking": [], "copied": True})
        # A choose step wins; an unfinished copy is none.
        write_json(rounds / "03" / "choose.json", {"status": "done", "kind": "choose", "outputs": {"round": 1, "ranking": []}})
        self.assertEqual(scan._handover(str(self.records))["round"], 1)
        (rounds / "03" / "choose.json").unlink()
        write_json(rounds / "03" / "handover.json", {"status": "running", "kind": "copy", "outputs": {}})
        self.assertIsNone(scan._handover(str(self.records)))


class LiveTests(Records):
    def test_the_live_cells_say_which_run_of_a_program_is_at_work(self):
        write_json(self.records / "now.json", {"state": "running", "flow": "search", "round": 2, "step": "evaluation"})
        step = self.records / "rounds" / "02" / "evaluation"
        ids = ["bad-gor-c1", "bad-gor-c2", "planted-few-c1", "planted-few-c2", "rand-c1"]
        write_json(step / "items.json", [{"id": item, "base": item[: -len("-c1")], "rep": int(item[-1])} for item in ids])
        self.item(2, "bad-gor-c1")  # its timed run at work: an empty folder
        self.item(2, "bad-gor-c2", stdout="")  # what it printed is saved: the checker reads its output
        self.item(2, "planted-few-c1", timed=TIMED, profile={})  # the profiled run at work
        outputs = {"solver": TIMED, "profile": None,
                   "result": {"category": "PASS", "correct": True, "score": 1, "seconds": 0.32, "speedup": 1.25}}
        self.item(2, "planted-few-c2", timed=TIMED, marker=outputs)
        with mock.patch.object(scan, "lock_held", lambda path: True):
            cells = scan.rounds_view(self.records, [("evaluation", "problem")], PROGRAMS)["live"]["items"]
            words = {item: (cell["state"], cell.get("activity"), cell.get("program")) for item, cell in cells.items()}
            self.assertEqual(words, {
                "bad-gor-c1": ("running", "timed run", True),
                "bad-gor-c2": ("checking", "checking its output", True),
                "planted-few-c1": ("profiling", "profiled run", True),
                "planted-few-c2": ("scored", None, None),
                "rand-c1": ("queued", None, None),
            })
            done = cells["planted-few-c2"]
            self.assertEqual({key: done[key] for key in ("category", "score", "seconds", "speedup", "wall_seconds", "base")},
                             {"category": "PASS", "score": 1, "seconds": 0.32, "speedup": 1.25, "wall_seconds": 0.36, "base": "planted-few"})
            # Without the workflow's steps a program's run is told by its files: a timed run that ended is checked or scored.
            cells = scan.rounds_view(self.records, [("evaluation", "problem")])["live"]["items"]
            self.assertEqual((cells["planted-few-c1"]["state"], cells["planted-few-c1"]["program"]), ("checking", True))
        # No run.py at work: whatever was at work is interrupted.
        cells = scan.rounds_view(self.records, [("evaluation", "problem")], PROGRAMS)["live"]["items"]
        self.assertEqual({cells[item]["state"] for item in ("bad-gor-c1", "bad-gor-c2", "planted-few-c1")}, {"interrupted"})
        # A harness's scored cell has no speedup (the pages tell a program's run by that key).
        harness = scan._figures({"solver": {"tokens": {"weighted": 5}, "seconds": 9}, "result": {"category": "PASS", "score": 1}})
        self.assertNotIn("speedup", harness)
        self.assertNotIn("wall_seconds", harness)


class DetailTests(Records):
    def test_a_program_s_run_in_full_with_the_profile_of_its_instance_s_profiled_run(self):
        step = self.records / "rounds" / "02" / "evaluation"
        write_json(step / "items.json", [{"id": "bad-gor-c1", "base": "bad-gor", "rep": 1}, {"id": "bad-gor-c2", "base": "bad-gor", "rep": 2}])
        result = {"id": "bad-gor-c2", "problem": "bad-gor", "category": "PASS", "correct": True, "score": 1, "seconds": 0.32,
                  "speedup": 1.25, "wall_seconds": 0.36, "cpu_seconds": 0.32, "max_rss_mb": 51.2, "status": "ok", "error": None,
                  "verdict": TIMED["verdict"], "profile": None}
        self.item(2, "bad-gor-c1", timed=TIMED, profile=PROFILE, result=dict(result, id="bad-gor-c1"))
        folder = self.item(2, "bad-gor-c2", timed=TIMED, result=result)
        jobs = self.root / "jobs"
        write(jobs / "bad-gor.md", "# bad-gor\n\nBAD-GOR.\n")
        detail = scan.evaluation_detail(folder, PROGRAMS["evaluation"], jobs)
        self.assertEqual((detail["kind"], detail["evaluation"], detail["result"]["category"]),
                         ("program", {"problem_id": "bad-gor-c2", "round": 2, "problem": "bad-gor"}, "PASS"))
        self.assertEqual((detail["solvers"], detail["judges"], detail["tokens"], detail["problem"]), ([], [], None, "# bad-gor\n\nBAD-GOR.\n"))
        json.dumps(detail)  # what the page receives
        program = detail["program"]
        (timed,) = program["runs"]
        self.assertEqual((timed["name"], timed["step"], timed["profiled"], timed["running"]), ("solver-001", "solver", False, False))
        self.assertEqual(timed["verdict"]["answer"], "distances")
        self.assertEqual((timed["output_head"]["text"], timed["stderr"]["bytes"], timed["stdout"]), ("distances\n0\n", 0, None))
        # Not profiled itself: the profile of bad-gor-c1, each table cut to its first rows.
        self.assertEqual(program["profile_of"], "bad-gor-c1")
        self.assertEqual(program["profile"]["name"], "profile-001")
        self.assertEqual(len(program["profile"]["profile"]["self"]), scan.PROFILE_ROWS)
        self.assertEqual(program["profile"]["profile_text"]["text"], "Where solver's time went.\n")
        self.assertEqual((program["problem"], program["input"], program["card"]["path"]), ("bad-gor", "/r/jobs/bad-gor.sp", str(jobs / "bad-gor.md")))
        # The profiled item has its own; without the workflow's steps, its runs are told by their files, in the order they ran.
        own = scan.evaluation_detail(step / "problem_bad-gor-c1")
        self.assertEqual(own["kind"], "program")
        self.assertEqual(([run["name"] for run in own["program"]["runs"]], own["program"]["profile_of"]), (["solver-001", "profile-001"], None))
        self.assertIsNone(own["program"]["card"])  # no problems folder given
        # A harness's item is as it was.
        harness = self.records / "rounds" / "01" / "evaluation" / "problem_p1"
        write_json(harness / "solver-001" / "launch.json", {"students": []})
        write_json(harness / "result.json", {"category": "PASS", "score": 1})
        found = scan.evaluation_detail(harness)
        self.assertEqual((found["kind"], found["program"], [entry["name"] for entry in found["solvers"]]), ("harness", None, ["solver-001"]))


class TimeTests(Records):
    def test_a_round_s_running_time_by_instance_and_by_function(self):
        step = self.records / "rounds" / "02" / "evaluation"
        write_json(step / "items.json", [{"id": f"{base}-c{rep}", "base": base, "rep": rep}
                                         for base in ("bad-gor", "planted-few") for rep in (1, 2)])
        result = {"category": "PASS", "correct": True, "seconds": 0.4, "speedup": 2.0, "wall_seconds": 0.5,
                  "cpu_seconds": 0.4, "max_rss_mb": 50.0}
        main = {"function": "main", "samples": 3, "share": 0.75, "seconds": 0.3, "where": "solver.cpp:10"}
        scanf = {"function": "scanf", "samples": 1, "share": 0.25, "seconds": 0.1, "where": "??:?"}
        self.item(2, "bad-gor-c1", timed=TIMED, result=dict(result, seconds=0.1, cpu_seconds=0.1, speedup=8.0),
                  profile=dict(PROFILE, self=[main, scanf], total=[dict(main, share=1.0), dict(scanf, share=0.5)]))
        self.item(2, "bad-gor-c2", timed=TIMED, result=dict(result, seconds=0.4, cpu_seconds=0.4, speedup=2.0))
        # planted-few: one run not correct (it counts at the time limit), and scanf has the most self time.
        self.item(2, "planted-few-c1", timed=TIMED, result=dict(result, seconds=1.0, cpu_seconds=1.0, speedup=1.0),
                  profile=dict(PROFILE, self=[dict(scanf, share=0.6), dict(main, share=0.4)], total=[dict(main, share=1.0)]))
        self.item(2, "planted-few-c2", timed=TIMED, result=dict(result, category="WRONG", correct=False, seconds=60,
                                                                cpu_seconds=0.9, speedup=None))
        found = scan.round_time(step)
        json.dumps(found)  # what the page receives
        self.assertEqual((found["round"], found["step"], found["runs"], found["profiled"]), (2, "evaluation", 4, 2))
        bad, planted = found["instances"]
        self.assertEqual((bad["problem"], bad["runs"], bad["correct"], bad["categories"]), ("bad-gor", 2, 2, {"PASS": 2}))
        self.assertAlmostEqual(bad["seconds"], 0.2)  # the geometric mean of 0.1 and 0.4
        self.assertAlmostEqual(bad["cpu_seconds"], 0.25)
        self.assertAlmostEqual(bad["speedup"], 4.0)
        self.assertEqual(bad["folder"], str(step / "problem_bad-gor-c1"))  # the run whose profile is read
        self.assertEqual(bad["profile"]["top"][0], {"function": "main", "share": 0.75})
        self.assertEqual((planted["correct"], planted["categories"]), (1, {"PASS": 1, "WRONG": 1}))
        self.assertAlmostEqual(planted["seconds"], 60 ** 0.5)  # the wrong run at its counted time
        self.assertAlmostEqual(planted["speedup"], 1.0)  # a run without a speedup is left out
        self.assertAlmostEqual(bad["share"] + planted["share"], 1.0)
        # By function: each instance weighs the same (the mean of its shares), whatever its time.
        first, second = found["functions"]
        self.assertEqual((first["function"], first["self"], first["total"], first["instances"], first["top"]),
                         ("main", 0.575, 1.0, 2, 1))
        self.assertEqual((second["function"], second["self"], second["total"], second["top"]), ("scanf", 0.425, 0.25, 1))
        self.assertAlmostEqual(second["seconds"], 0.2)
        # A folder that is not a round's step, or a step without items, has no breakdown.
        self.assertIsNone(scan.round_time(self.root))
        self.assertIsNone(scan.round_time(self.records / "rounds" / "03" / "evaluation"))


class InstanceTests(unittest.TestCase):
    def test_an_instance_s_input_belongs_to_its_card(self):
        import problems

        with tempfile.TemporaryDirectory(prefix="mh-ui-instances-") as name:
            folder = Path(name)
            write(folder / "README.md", "# The problem\n")
            write(folder / "bad-gor.md", "# bad-gor\n\nBAD-GOR.\n\n- Graph: `bad-gor.sp`, 4 nodes, 3 arcs, source 1\n")
            write(folder / "bad-gor.sp", "p sp 4 3\n")
            write(folder / "lone.md", "# lone\n")
            write(folder / "stray.sp", "p sp 1 0\n")
            write(folder / "lone.md~", "an editor's backup\n")
            found = problems.listing(str(folder))
        rows = {row["id"]: row for row in found["problems"]}
        self.assertEqual(rows["bad-gor"]["inputs"], [{"name": "bad-gor.sp", "size": 9}])
        self.assertEqual(rows["lone"]["inputs"], [])
        # An input without a card, a backup and the README stay among the entries that are no problem.
        self.assertEqual(sorted(item["name"] for item in found["ignored"]), ["README.md", "lone.md~", "stray.sp"])


@needs_yaml
class ServerTests(unittest.TestCase):
    def test_the_shipped_workflow_s_program_steps(self):
        import server
        import settings

        loaded = settings.read_config(ROOT / "workflows" / "workflow.yaml")
        self.assertIsNone(loaded["error"])
        self.assertEqual(server.App.program_steps({"workflow": loaded["workflow"]}), PROGRAMS)
        self.assertEqual(server.App.program_steps({"workflow": None}), {})


if __name__ == "__main__":
    unittest.main()
