"""Offline tests for a round's expected performance and cost and the scoring reference, the server's part
(the pages' part is ui/tests/js/figures.mjs). No model, provider or network is involved, and no run.

    cd <repository> && PYTHONPATH=runner .venv/bin/python -B -m unittest discover -s ui/tests -p test_figures.py -v

The scoring reference is the JSON file that a flow's variable `scoring_reference` names, the search
flow's or else another flow's (settings.scoring_reference: the shipped workflow keeps it in its
calibrate flow, as a search's run index records the search flow's variables and the proposer reads
it; /api/rounds carries it). The run indexes and markers are written here by
hand, in the shapes the runner leaves: a summary of the shipped workflow's kind (expected_performance,
expected_cost_usd, ... and cost_by_problem, a mapping of one value per problem), a `set` that holds a
mapping, the score of a proof that earned part of the points. History (/api/runs) and the live cells
take the numbers they know and leave the rest; the run index reaches the pages as it is.
"""

import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
sys.path.append(str(UI))
sys.path.append(str(ROOT / "runner"))

import scan  # noqa: E402
import server  # noqa: E402
import settings  # noqa: E402

try:
    import yaml  # noqa: F401  (the server and the runner's workflow module read YAML with it)
except ImportError:
    yaml = None
needs_yaml = unittest.skipUnless(yaml, "needs PyYAML, which the UI server needs too")
SHIPPED_REFERENCE = ROOT / "datasets" / "matharena" / "reference.json"
# The keys of the scoring reference the pages read (datasets/matharena/README.md has its schema).
FIGURE_KEYS = ("expected_performance", "performance_answer", "performance_proof", "expected_cost_usd",
               "expected_cost", "ci_performance")


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path, value):
    return write(path, json.dumps(value))


def naming_flow(workflow):
    """The flow of a loaded workflow file whose variables name a scoring_reference, the search flow
    first (settings.scoring_reference looks in that order); None when none does."""
    for name in ["search", *workflow.flows]:
        variables = (workflow.flows.get(name) or {}).get("variables") or {}
        if "scoring_reference" in variables:
            return name
    return None


# A round of the shipped workflow's kind: the figures, and the mappings the summary and `set` hold.
SUMMARY = {
    "problems": 2, "runs": 4, "discarded": 1, "expected_performance": 0.667, "performance_answer": 1,
    "performance_proof": 0.333, "expected_cost": 440000, "expected_cost_usd": 0.88,
    "cost_by_problem": {"answer-01": 280000, "proof-52": 600000}, "cost_valid_mean": 440000, "solved": 1,
    "pass": 2, "partial": 1, "reject": 0, "limit_exceeded": 0, "capped": 1, "harness_failures": 0,
    "measurement_uncertain": 0, "tokens_weighted": 1760000, "tokens_weighted_solved": 560000,
    "seconds": 4000, "calls": 4, "memory_peak_mb_max": 512,
}
INDEX = {
    "flow": "search",
    "rounds": [
        {"round": 1, "steps": {"use_seed": "01/use_seed", "evaluation": "01/evaluation"},
         "summary": {"evaluation": dict(SUMMARY, expected_cost={"answer-01": 1})},
         "set": {"seed_cost": {"answer-01": 300000, "proof-52": 500000}, "seed_cost_default": 400000}},
        {"round": 2, "steps": {"evaluation": "02/evaluation"}, "summary": {"evaluation": SUMMARY}, "set": {}},
    ],
    "tables": {},
    "other": {},
}


class Folder(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-figures-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()

    def workflow(self, value, flow="search", where="workflows/workflow.yaml"):
        """A loaded workflow file as the runner's workflow module gives it, as far as a flow's
        variables need: its path (its folder is there), its flows and its sections."""
        (self.root / where).parent.mkdir(parents=True, exist_ok=True)
        return types.SimpleNamespace(
            path=str(self.root / where),
            flows={flow: {"variables": {"rounds": 2, "scoring_reference": value}}},
            sections={"folders": {"answers": str(self.root / "answers")}},
        )


@needs_yaml
class ReferenceTests(Folder):
    def test_the_file_the_search_flow_names_is_read_from_the_workflow_file_s_folder(self):
        reference = {"label": "earlier runs", "expected_performance": 0.5, "per_problem": {"p": {"score": 1}}}
        write_json(self.root / "datasets" / "set" / "reference.json", reference)
        found = settings.scoring_reference(self.workflow("../datasets/set/reference.json"))
        self.assertEqual(found, dict(reference, file="../datasets/set/reference.json", flow="search"))
        absolute = str(self.root / "datasets" / "set" / "reference.json")
        self.assertEqual(settings.scoring_reference(self.workflow(absolute))["label"], "earlier runs")
        # A formula over the file's sections is worked out first, as run.py works out a flow's variables.
        written = write_json(self.root / "answers" / "reference.json", reference)
        found = settings.scoring_reference(self.workflow('folders.answers + "/reference.json"'))
        self.assertEqual(found, dict(reference, file=str(written), flow="search"))
        # A search flow that names none: the first other flow that names one (the shipped workflow's
        # calibrate flow, whose records the proposer never reads); the search flow's comes first.
        other = write_json(self.root / "datasets" / "other.json", dict(reference, label="other runs"))
        workflow = self.workflow("../datasets/set/reference.json", flow="calibrate")
        workflow.flows = {"search": {"variables": {"rounds": 2}}, "research": {"variables": "odd"},
                          **workflow.flows}  # fmt: skip
        found = settings.scoring_reference(workflow)
        self.assertEqual((found["label"], found["flow"]), ("earlier runs", "calibrate"))
        workflow.flows["search"]["variables"]["scoring_reference"] = str(other)
        self.assertEqual(settings.scoring_reference(workflow)["flow"], "search")
        self.assertEqual(settings.scoring_reference(workflow)["label"], "other runs")
        # No flow names one.
        workflow.flows = {"search": {"variables": {"rounds": 2}}, "research": None}
        self.assertIsNone(settings.scoring_reference(workflow))

    def test_no_reference_when_there_is_no_file_or_no_object_in_it(self):
        folder = self.root / "datasets"
        write(folder / "list.json", "[1, 2]")
        write(folder / "broken.json", '{"label": ')
        (folder / "latin1.json").write_bytes(b'{"label": "\xe9"}')
        (folder / "folder.json").mkdir()
        for value in ("../datasets/missing.json", "../datasets/list.json", "../datasets/broken.json",
                      "../datasets/latin1.json", "../datasets/folder.json", "", "  ", 5, None, ["a"],
                      "../datasets/\0.json"):
            with self.subTest(value=value):
                self.assertIsNone(settings.scoring_reference(self.workflow(value)))
        self.assertIsNone(settings.scoring_reference(None))
        write_json(folder / "large.json", {"label": "x" * 100})
        with mock.patch.object(settings, "REFERENCE_LIMIT", 50):
            self.assertIsNone(settings.scoring_reference(self.workflow("../datasets/large.json")))

    def test_the_shipped_reference_gives_the_figures_the_pages_read_for_every_problem(self):
        found = settings.scoring_reference(self.workflow("../datasets/matharena/reference.json", where="a/b/w.yaml"))
        self.assertIsNone(found, "the path is relative to the workflow file's folder")
        workflow = types.SimpleNamespace(
            path=str(ROOT / "workflows" / "any.yaml"),
            flows={"search": {"variables": {"scoring_reference": "../datasets/matharena/reference.json"}}},
            sections={},
        )
        found = settings.scoring_reference(workflow)
        self.assertEqual(found, dict(json.loads(SHIPPED_REFERENCE.read_text(encoding="utf-8")),
                                     file="../datasets/matharena/reference.json", flow="search"))
        self.assertIsInstance(found["label"], str)
        for key in FIGURE_KEYS:
            self.assertIsInstance(found[key], (int, float), key)
        for key in ("expected_performance", "performance_answer", "performance_proof"):
            self.assertTrue(0 <= found[key] <= 1, key)
        self.assertGreater(found["expected_cost"], found["expected_cost_usd"])
        self.assertIsInstance(found["runs"], int)
        jobs = sorted(path.stem for path in (ROOT / "jobs").glob("*.md") if path.name != "README.md")
        self.assertEqual(sorted(found["per_problem"]), jobs)
        for problem, entry in found["per_problem"].items():
            self.assertTrue(0 <= entry["score"] <= 1 and entry["cost_usd"] > 0 and entry["runs"] >= 1, problem)

    def test_the_shipped_workflow_names_the_shipped_reference(self):
        loaded = settings.read_config(ROOT / "workflows" / "workflow.yaml")
        self.assertIsNone(loaded["error"])
        flow = naming_flow(loaded["workflow"])
        if flow is None:
            self.skipTest("the shipped workflow names no scoring_reference (yet)")
        found = settings.scoring_reference(loaded["workflow"])
        self.assertIsNotNone(found, loaded["workflow"].flows[flow]["variables"]["scoring_reference"])
        self.assertEqual(found["label"], json.loads(SHIPPED_REFERENCE.read_text(encoding="utf-8"))["label"])
        self.assertEqual(found["flow"], flow)


class ScanTests(Folder):
    def records(self, now):
        records = self.root / "runs" / "search"
        write_json(records / "now.json", now)
        write_json(records / "run.json", {"version": 2, "id": "f1", "flow": "search"})
        write_json(records / "rounds" / "index.json", INDEX)
        return records

    def test_history_takes_each_round_s_numbers_and_leaves_its_mappings(self):
        records = self.records({"state": "finished", "flow": "search", "round": 2})
        rows = scan.run_entry(records)["rounds"]
        self.assertEqual([row["round"] for row in rows], [1, 2])
        self.assertEqual(sorted(rows[1]), sorted(("round", *scan.FIGURES)))
        for key in scan.FIGURES:
            self.assertEqual(rows[1][key], SUMMARY.get(key), key)
        self.assertEqual((rows[1]["expected_performance"], rows[1]["expected_cost_usd"], rows[1]["partial"]),
                         (0.667, 0.88, 1))
        self.assertIsNone(rows[0]["expected_cost"])  # a mapping where a number belongs
        self.assertEqual(rows[0]["expected_cost_usd"], 0.88)
        self.assertNotIn("cost_by_problem", rows[1])

    def test_the_rounds_view_carries_the_index_as_it_is(self):
        records = self.records({"state": "finished", "flow": "search", "round": 2})
        view = scan.rounds_view(records)
        self.assertEqual(view["rounds"], INDEX["rounds"])
        self.assertEqual(view["rounds"][0]["set"]["seed_cost"], {"answer-01": 300000, "proof-52": 500000})
        self.assertIsNone(view["live"])
        state = scan.run_state(records)
        self.assertEqual(state["rounds"], INDEX["rounds"])

    def test_a_scored_cell_of_the_round_at_work_carries_its_score(self):
        records = self.records({"state": "running", "flow": "search", "round": 3, "step": "evaluation"})
        step = records / "rounds" / "03" / "evaluation"
        ids = ["proof-52-c1", "proof-52-c2", "answer-01-c1", "answer-01-c2"]
        write_json(step / "items.json", [{"id": item, "base": item[: -len("-c1")]} for item in ids])
        solver = {"status": "limit", "calls": 3, "seconds": 61.5, "tokens": {"weighted": 1600000}}
        outputs = {
            "proof-52-c1": {"solver": solver, "verdict": {"category": "PARTIAL", "score": 1 / 3},
                            "result": {"category": "LIMIT_PARTIAL", "score": 1 / 3, "spent": 1600000}},
            "proof-52-c2": {"verdict": {"category": "PASS", "score": 1}, "result": {"category": "DISCARDED"}},
            "answer-01-c1": {"result": {"category": "PASS", "score": {"answer-01": 1}}},
        }
        for item, found in outputs.items():
            write_json(step / ("problem_%s.json" % item), {"status": "done", "id": item, "outputs": found})
        cells = scan.rounds_view(records, [("evaluation", "problem")])["live"]["items"]
        self.assertEqual(
            {key: cells["proof-52-c1"][key] for key in ("state", "category", "score", "tokens_weighted", "calls")},
            {"state": "scored", "category": "LIMIT_PARTIAL", "score": 1 / 3, "tokens_weighted": 1600000, "calls": 3},
        )
        self.assertEqual(cells["proof-52-c1"]["base"], "proof-52")
        # The later step's category wins, and its score with it (none when it gives none, or no number).
        self.assertEqual((cells["proof-52-c2"]["category"], cells["proof-52-c2"]["score"]), ("DISCARDED", None))
        self.assertEqual((cells["answer-01-c1"]["category"], cells["answer-01-c1"]["score"]), ("PASS", None))
        self.assertEqual(cells["answer-01-c2"], {"state": "queued", "folder": None, "base": "answer-01"})


@needs_yaml
class ServerTests(Folder):
    """/api/rounds and /api/runs of the shipped workflow file, answered by the server's own methods (no
    server is started and nothing runs), its search's records folder one written here by hand."""

    def setUp(self):
        super().setUp()
        state = self.root / "state"
        for target, name, value in ((server, "STATE_DIR", state), (server.App, "_warm", lambda app: None)):
            patcher = mock.patch.object(target, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.app = server.App(settings.Preferences(state))
        self.addCleanup(self.app.jobs.shutdown)
        self.query = {"config": [str(ROOT / "workflows" / "workflow.yaml")]}

    def answers(self, context):
        """/api/rounds and /api/runs with the file's context as `context` says."""
        with mock.patch.object(self.app, "context", lambda value: context):
            return self.app.api_rounds(self.query), self.app.api_runs(self.query)

    def test_the_rounds_carry_the_scoring_reference_and_a_copy_elsewhere_has_none(self):
        context = self.app.context(self.query["config"][0])
        workflow = context["workflow"]
        self.assertIsNotNone(workflow, context["error"])
        flow = naming_flow(workflow)
        if flow is None:
            self.skipTest("the shipped workflow names no scoring_reference (yet)")
        records = self.root / "runs" / "search"
        write_json(records / "now.json", {"state": "finished", "flow": "search", "round": 2})
        write_json(records / "rounds" / "index.json", INDEX)
        view, runs = self.answers(dict(context, paths=dict(context["paths"], run=str(records))))
        shipped = json.loads(SHIPPED_REFERENCE.read_text(encoding="utf-8"))
        self.assertEqual(view["reference"], dict(shipped, file="../datasets/matharena/reference.json", flow=flow))
        self.assertEqual(view["rounds"], INDEX["rounds"])
        json.dumps(view)  # what the page receives
        self.assertEqual([run["name"] for run in runs["runs"]], ["search"])
        rows = runs["runs"][0]["rounds"]
        self.assertEqual([row["expected_performance"] for row in rows], [0.667, 0.667])
        self.assertEqual([row["expected_cost"] for row in rows], [None, 440000])
        # The Problems page has each problem's figures for the tooltip of its row.
        self.assertEqual(self.app.problems_answer(context)["reference"], view["reference"])
        # A copy of the file in another folder (the offline demo writes one into its own) names a file
        # that is not there: no reference, and the rounds as before.
        copy = types.SimpleNamespace(path=str(self.root / "demo" / "workflow.yaml"), flows=workflow.flows,
                                     sections=workflow.sections)
        (self.root / "demo").mkdir()
        view, _ = self.answers(dict(context, workflow=copy, paths=dict(context["paths"], run=str(records))))
        self.assertIsNone(view["reference"])
        self.assertEqual(view["rounds"], INDEX["rounds"])


if __name__ == "__main__":
    unittest.main()
