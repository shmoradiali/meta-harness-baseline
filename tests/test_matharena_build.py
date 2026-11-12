"""datasets/matharena/build.py, offline: its two editions (August 2026 with GPT-6 Astra (low), the
default, and September 2026 with GPT-6.1 Sol (max)); the calibration items besides the edition's
model's recorded runs, a sample of four other models' runs stratified by MathArena's points (every
grade below full marks, a few full marks), of the runs MathArena's judge graded only; the rows API
fallback's rows; and, when built, the calibration file itself. No network, no pyarrow, no model
call."""
import hashlib
import importlib.util
import json
from pathlib import Path
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "datasets" / "matharena"
CALIBRATION = DATA / "calibration" / "items.json"
SPEC = importlib.util.spec_from_file_location("matharena_build", DATA / "build.py")
build = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(build)

MODEL = build.MODEL
DEEPSEEK, ARGON, QWEN, GROK = build.OTHER_MODELS
ANSWERS, PROOFS = build.FAMILIES["answer"], build.FAMILIES["proof"]


def problem_rows(prefix, count):
    """`count` problems of a set, as its parquet file has them."""
    rows = []
    for index in range(1, count + 1):
        row = {"problem_idx": index, "problem": f"Statement {prefix} {index}.",
               "source": f"2609.{prefix[0]}{index:04d}", "title": "A title", "authors": "Someone"}
        if prefix == "answer":
            row["answer"] = f"{index}7"
        else:
            row.update(original_problem=f"True statement {index}.", points=3)
        rows.append(row)
    return rows


def model_run(prefix, index, number, points):
    """A recorded run of MODEL as MathArena's data has it: its message, its one user turn and the
    judged response, its cost at MODEL's prices (1000 input tokens, 500 of them cached, and 100
    output tokens), its points."""
    prices = build.PRICES
    problem = f"Statement {prefix} {index}."
    message = (build.INSTRUCTIONS[prefix] + "\n\n" + problem + "\n\n"
               + build.time_block("2026-10-05T13:04:40+00:00"))
    answer = f"Response {index} {number}"
    run = {"model_config": MODEL, "problem_idx": str(index), "idx_answer": number,
           "problem": problem, "user_message": message, "answer": answer,
           "all_messages": json.dumps([{"role": "user", "content": message},
                                       {"role": "assistant", "type": "response",
                                        "content": answer}]),
           "input_tokens": 1000, "output_tokens": 100,
           "cost": (500 * prices["input"] + 500 * prices["cached_input"] + 100 * prices["output"]) / 1e6,
           "input_cost_per_tokens": prices["input"], "output_cost_per_tokens": prices["output"]}
    return {**run, **graded(prefix, points)}


def other_run(model, prefix, index, number, points, **changes):
    """A recorded run of another model that MathArena's judge graded (as `changes` leave it)."""
    answer = f"Response of {model} to {index}, run {number}"
    run = {"model_config": model, "problem_idx": str(index), "idx_answer": number,
           "problem": f"Statement {prefix} {index}.", "answer": answer}
    if prefix == "answer":
        run.update(parsed_answer=answer, gold_answer=f"{index}7")
    return {**run, **graded(prefix, points), **changes}


def graded(prefix, points):
    """The grading cells of a run MathArena's judge gave `points` (a proof's: its reply)."""
    if prefix == "answer":
        return {"correct": float(points)}
    reply = f"<points>{points}</points>\n<assessment>Words.</assessment>\n"
    return {"correct": points / 3, "points_judge_1": float(points), "max_points_judge_1": 3.0,
            "error_judge_1": None,
            "grading_details_judge_1": json.dumps([{"title": "Overall", "points": points,
                                                    "max_points": 3.0, "grading_scheme_desc": "",
                                                    "desc": reply}])}


def outputs(runs):
    """{row number: run} and SOURCES' places of the runs, each model's rows together."""
    rows, places = {}, {}
    for run in sorted(runs, key=lambda run: (run["model_config"] != MODEL, run["model_config"])):
        first, count = places.get(run["model_config"], (len(rows), 0))
        places[run["model_config"]] = (first, count + 1)
        rows[len(rows)] = run
    return rows, places


class CalibrationSampleTests(unittest.TestCase):
    """build(): every run of MODEL, then the sample of OTHER_MODELS' graded runs."""

    def build(self, answer_runs, proof_runs, keep=None):
        answers, answer_places = outputs(answer_runs)
        proofs, proof_places = outputs(proof_runs)
        sources = {f"{ANSWERS}_outputs": ("revision", "sha256", 1, answer_places),
                   f"{PROOFS}_outputs": ("revision", "sha256", 1, proof_places)}
        tables = {ANSWERS: problem_rows("answer", 3), PROOFS: problem_rows("proof", 2),
                  f"{ANSWERS}_outputs": answers, f"{PROOFS}_outputs": proofs}
        with patch.dict(build.SOURCES, sources), patch.dict(build.CALIBRATION_KEEP, keep or {}):
            built, errors = build.build(tables)
        return built, errors, json.loads(built["calibration"])["items"]

    def recorded(self):
        return ([model_run("answer", index, number, (index + number) % 2)
                 for index in (1, 2, 3) for number in (0, 1)],
                [model_run("proof", index, number, 3 - number)
                 for index in (1, 2) for number in (0, 1)])

    def test_active_selection_keeps_excluded_texts_and_the_broader_judge_sample(self):
        with patch.object(build, "CUT", ("answer-01", "proof-02")):
            built, errors, items = self.build(*self.recorded())
        self.assertEqual(errors, [])
        self.assertEqual(set(built["jobs"]), {"answer-01", "proof-02"})
        self.assertEqual(set(built["excluded_jobs"]), {"answer-02", "answer-03", "proof-01"})
        self.assertEqual(set(built["references"]), set(built["jobs"]) | set(built["excluded_jobs"]))
        self.assertEqual({item["base"] for item in items}, set(built["references"]))
        self.assertEqual(set(built["figures"]["per_problem"]), set(built["jobs"]))

    def test_the_sample_holds_the_graded_runs_below_full_marks_and_some_full_marks(self):
        answers, proofs = self.recorded()
        answers += [
            other_run(DEEPSEEK, "answer", 1, 0, 0),
            other_run(DEEPSEEK, "answer", 1, 1, 1),
            other_run(ARGON, "answer", 2, 0, 1, answer="Ends in a line break\n",
                      parsed_answer="Ends in a line break\n"),
            other_run(QWEN, "answer", 3, 0, 1), other_run(QWEN, "answer", 3, 1, 1),
            other_run(GROK, "answer", 2, 1, 0, parsed_answer=None),  # ended by a limit: no judge
            other_run(GROK, "answer", 3, 0, 0, answer="", parsed_answer=""),  # nothing to grade
        ]
        proofs += [
            other_run(ARGON, "proof", 1, 0, 0, grading_details_judge_1=json.dumps([{
                "title": "Overall", "points": 0, "max_points": 3.0,
                "desc": "Manual adjudication approved by the user. The model treats ..."}])),
            other_run(ARGON, "proof", 1, 1, 1),
            other_run(ARGON, "proof", 2, 0, 0, points_judge_1=None, grading_details_judge_1=None,
                      max_points_judge_1=None),  # not judged
            other_run(DEEPSEEK, "proof", 2, 1, 2, grading_details_judge_1=json.dumps([{
                "title": "Overall", "points": 2, "desc": "<points>3</points>"}])),  # not its reply
            other_run(QWEN, "proof", 2, 0, 2),
            other_run(QWEN, "proof", 1, 0, 3), other_run(QWEN, "proof", 1, 1, 3),
        ]
        keep = {"answer": {0: None, 1: 3}, "proof": {0: None, 1: None, 2: None, 3: 1}}
        built, errors, items = self.build(answers, proofs, keep)
        self.assertEqual(errors, [])
        self.assertEqual([(item["id"], item["model"]) for item in items[:10]],
                         [(f"{prefix}-0{index}-r{number}", MODEL)
                          for prefix, problems in (("answer", (1, 2, 3)), ("proof", (1, 2)))
                          for index in problems for number in (0, 1)])
        sample = {item["id"]: item for item in items[10:]}
        # Every graded run below full marks (not the manual adjudication, the runs no judge
        # graded, the empty response, the reply of other points) ...
        self.assertEqual(sorted(ident for ident, item in sample.items()
                                if item["points"] < item["max_points"]),
                         ["answer-01-m1-r0", "proof-01-m2-r1", "proof-02-m3-r0"])
        # ... and of the full marks `keep`'s number, a problem at a time: answer-01's, answer-02's
        # and one of answer-03's two; one of proof-01's two.
        full = sorted(ident for ident, item in sample.items()
                      if item["points"] == item["max_points"])
        self.assertEqual([ident.rsplit("-", 2)[0] for ident in full],
                         ["answer-01", "answer-02", "answer-03", "proof-01"])
        self.assertEqual(list(sample), sorted(sample))
        self.assertEqual(built["sampled"], 7)
        for ident, item in sample.items():
            with self.subTest(item=ident):
                tag = build.OTHER_MODELS[item["model"]]
                self.assertEqual(ident, f"{item['base']}-{tag}-r{item['run']}")
                self.assertEqual((item["problem"], item["max_points"]),
                                 (item["base"], 1 if ident.startswith("answer-") else 3))
        self.assertEqual(sample["answer-02-m2-r0"]["student_answer"], "Ends in a line break\n")
        self.assertEqual(sample["proof-01-m2-r1"]["points"], 1)
        manifest = json.loads(built["manifest"])
        self.assertEqual(manifest["message"]["runs_checked"], 10)
        self.assertEqual(manifest["calibration"]["tags"], build.OTHER_MODELS)
        runs = manifest["calibration"]["runs"]
        self.assertEqual(list(runs), sorted(runs))
        self.assertEqual(runs["proof 1/3"], {ARGON: 1})
        self.assertEqual(sum(sum(models.values()) for models in runs.values()), len(items))
        self.assertEqual(manifest["calibration_sha256"],
                         hashlib.sha256(built["calibration"]).hexdigest())

    def test_a_row_the_sources_do_not_place_or_a_changed_problem_stops_the_build(self):
        answers, proofs = self.recorded()
        answers.append(other_run(DEEPSEEK, "answer", 1, 0, 0, problem="Another statement."))
        _, errors, _ = self.build(answers, proofs)
        self.assertEqual(errors, ["answer-01 (deepseek/deepseek_v41_flash run 0): the run's "
                                  "problem differs from the dataset's"])
        answers[-1] = other_run(DEEPSEEK, "answer", 1, 0, 0, gold_answer="18")
        _, errors, _ = self.build(answers, proofs)
        self.assertEqual(errors, ["answer-01 (deepseek/deepseek_v41_flash run 0): the run's "
                                  "answer to find differs from the dataset's"])
        answers[-1] = other_run("anthropic/opus_55_high", "answer", 1, 0, 0)  # the judge's model
        rows, places = outputs(answers)
        del places["anthropic/opus_55_high"]
        tables = {ANSWERS: problem_rows("answer", 3), PROOFS: problem_rows("proof", 2),
                  f"{ANSWERS}_outputs": rows, f"{PROOFS}_outputs": outputs(proofs)[0]}
        sources = {f"{ANSWERS}_outputs": ("revision", "sha256", 1, places),
                   f"{PROOFS}_outputs": ("revision", "sha256", 1, outputs(proofs)[1])}
        with patch.dict(build.SOURCES, sources):
            _, errors = build.build(tables)
        self.assertEqual(errors, [f"{ANSWERS}_outputs: 1 rows of another model than SOURCES "
                                  "places there, 0 of its rows missing (not the pinned revision)"])

    def test_the_rounds_go_over_the_problems(self):
        strata = {("answer", 1): [("answer-01", f"answer-01-m1-r{number}") for number in range(3)]
                  + [("answer-02", "answer-02-m1-r0")]}
        with patch.dict(build.CALIBRATION_KEEP, {"answer": {1: 2}}):
            kept = build.calibration_sample(strata)
        self.assertEqual(sorted(run[0] for run in kept), ["answer-01", "answer-02"])
        with patch.dict(build.CALIBRATION_KEEP, {"answer": {1: None}}):
            self.assertEqual(len(build.calibration_sample(strata)), 4)


class RowsApiTests(unittest.TestCase):
    """Without pyarrow: the pinned rows of every model, other models' without their
    conversations, which the API may cut."""

    def test_the_pinned_rows_in_pages_of_ten(self):
        asked = []

        places = build.SOURCES[f"{ANSWERS}_outputs"][3]
        other = places[DEEPSEEK][0]  # another model's first row, whose conversation the API cut

        def fetch(url):
            query = dict(part.split("=", 1) for part in url.split("?", 1)[1].split("&"))
            first, length = int(query["offset"]), int(query["length"])
            asked.append((query["dataset"], first, length))
            rows = [{"row_idx": number,
                     "truncated_cells": ["all_messages"] if number == other else [],
                     "row": {"model_config": "x", "all_messages": "[...]", "answer": str(number)}}
                    for number in range(first, first + length)]
            return json.dumps({"rows": rows}).encode("utf-8")

        with patch.object(build, "fetch", side_effect=fetch):
            rows = build.rows_outputs_api(f"{ANSWERS}_outputs")
        self.assertEqual(sorted(rows), sorted(number for first, count in places.values()
                                              for number in range(first, first + count)))
        self.assertTrue(all(length <= 10 for _, _, length in asked))
        self.assertEqual(rows[places[MODEL][0]]["all_messages"], "[...]")  # MODEL's: its message is checked
        self.assertNotIn("all_messages", rows[other])
        self.assertEqual(rows[other]["answer"], str(other))

        def cut(url):
            return json.dumps({"rows": [{"row_idx": 0, "truncated_cells": ["answer"],
                                         "row": {"answer": "..."}}]}).encode("utf-8")

        with patch.object(build, "fetch", side_effect=cut), self.assertRaises(SystemExit):
            build.rows_api(f"{ANSWERS}_outputs", 0, 1, unused=("all_messages",))


class EditionTests(unittest.TestCase):
    """Historical August 2026 by default, active September 2026 behind
    --edition 0926 (use()), each with its own folders, and each tracked manifest its edition's."""

    def tearDown(self):
        build.use("0826")

    def test_the_default_is_august_and_september_an_option(self):
        self.assertEqual((build.EDITION, build.MODEL, build.KEEP, build.CUT, build.JOBS, build.MANIFEST),
                         ("0826", "openai/gpt-6-astra-low", 25, None, ROOT / "jobs", DATA / "MANIFEST.json"))
        self.assertEqual((build.PRICES, build.WEIGHTED_PER_USD), ({"input": 10.0, "cached_input": 1.0,
                                                                   "output": 50.0}, 1e5))
        build.use("0926")
        self.assertEqual((build.EDITION, build.MODEL, build.KEEP, len(build.CUT), build.JOBS, build.MANIFEST),
                         ("0926", "openai/gpt-61-sol", 50, 70, ROOT / "jobs-0926", DATA / "0926" / "MANIFEST.json"))
        self.assertEqual((build.REFERENCES, build.CALIBRATION),
                         (DATA / "0926" / "references", DATA / "0926" / "calibration" / "items.json"))
        self.assertEqual(build.WEIGHTED_PER_USD, 5e5)
        build.use("0826")
        self.assertEqual((build.MODEL, build.REFERENCES), ("openai/gpt-6-astra-low", DATA / "references"))

    def test_each_tracked_manifest_is_its_editions(self):
        for edition, (month, model, problems) in {"0826": ("August 2026", MODEL, 50),
                                                  "0926": ("September 2026", "openai/gpt-61-sol", 100)}.items():
            with self.subTest(edition=edition):
                build.use(edition)
                manifest = json.loads(build.MANIFEST.read_text(encoding="utf-8"))
                self.assertIn(month, manifest["name"])
                self.assertEqual({name: source["revision"] for name, source in manifest["sources"].items()},
                                 {name: source[0] for name, source in build.SOURCES.items()})
                self.assertEqual(manifest["protocol"], build.protocol())
                self.assertEqual(manifest["code"], build.code_of(build.CODE_FILES))
                self.assertTrue(manifest["protocol"]["model"].startswith(model))
                self.assertEqual(len(manifest["problems"]), problems)
                reference = json.loads(build.REFERENCE.read_text(encoding="utf-8"))
                active = 50 if edition == "0826" else 70
                self.assertEqual(reference["label"], f"MathArena: {build.MODEL_NAME}, its recorded runs on "
                                                     f"these {active} problems")
                self.assertEqual(len(reference["per_problem"]), active)

    @unittest.skipUnless((ROOT / "jobs-0926").is_dir(), "September problems built locally")
    def test_septembers_active_problem_files_match_the_reference_and_manifest(self):
        build.use("0926")
        manifest = json.loads(build.MANIFEST.read_text(encoding="utf-8"))
        reference = json.loads(build.REFERENCE.read_text(encoding="utf-8"))
        active = {path.stem: path for path in build.problem_files()}
        expected = set(manifest["cut"]["kept"])
        self.assertEqual(set(active), expected)
        self.assertEqual(set(reference["per_problem"]), expected)
        self.assertEqual({kind: sum(ident.startswith(kind + "-") for ident in expected)
                          for kind in ("answer", "proof")}, {"answer": 35, "proof": 35})
        sampled = {problem["id"]: problem for problem in manifest["problems"]}
        cut = {path.stem for path in (build.JOBS / "cut").glob("*.md")}
        self.assertEqual(cut, set(sampled) - expected)
        for ident, path in active.items():
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), sampled[ident]["jobs_sha256"], ident)
        self.assertIn("datasets/matharena/0926/MANIFEST.json", reference["source"])
        self.assertEqual(reference["runs"], sum(item["runs"] for item in reference["per_problem"].values()))

    @unittest.skipUnless((DATA / "0926" / "calibration" / "items.json").is_file(), "built locally")
    def test_septembers_broader_calibration_and_references_keep_the_original_sample(self):
        build.use("0926")
        manifest = json.loads(build.MANIFEST.read_text(encoding="utf-8"))
        sampled = {problem["id"] for problem in manifest["problems"]}
        calibration = build.CALIBRATION.read_bytes()
        self.assertEqual(hashlib.sha256(calibration).hexdigest(), manifest["calibration_sha256"])
        items = json.loads(calibration)["items"]
        self.assertEqual(len(items), 713)
        self.assertEqual({item["base"] for item in items if item["model"] == build.MODEL}, sampled)
        self.assertEqual(sum(item["model"] == build.MODEL for item in items), 200)
        for ident in sampled:
            self.assertTrue((build.REFERENCES / ident / "problem.md").is_file(), ident)
            self.assertTrue((build.REFERENCES / ident / "reference.md").is_file(), ident)


@unittest.skipUnless(CALIBRATION.is_file(), "built locally (datasets/matharena/build.py)")
class BuiltCalibrationTests(unittest.TestCase):
    """The calibration file build.py wrote: GPT-6 Astra (low)'s 100 runs, and other models' wrong
    answers and low proof grades, which a judge more lenient than MathArena's would raise."""

    def test_the_calibration_covers_wrong_answers_and_low_proof_grades(self):
        manifest = json.loads((DATA / "MANIFEST.json").read_text(encoding="utf-8"))
        data = CALIBRATION.read_bytes()
        self.assertEqual(hashlib.sha256(data).hexdigest(), manifest["calibration_sha256"])
        items = json.loads(data)["items"]
        counts = {}
        for item in items:
            stratum = f"{item['base'].split('-')[0]} {item['points']}/{item['max_points']}"
            models = counts.setdefault(stratum, {})
            models[item["model"]] = models.get(item["model"], 0) + 1
        self.assertEqual(counts, manifest["calibration"]["runs"])
        self.assertEqual([item["model"] for item in items[:100]], [MODEL] * 100)
        self.assertNotIn(MODEL, [item["model"] for item in items[100:]])
        for item in items:
            tag = "" if item["model"] == MODEL else build.OTHER_MODELS[item["model"]] + "-"
            self.assertEqual(item["id"], f"{item['base']}-{tag}r{item['run']}")
            # The judge step strips the text: that changes only gemini-4-argon's final line break.
            self.assertEqual(item["student_answer"],
                             item["student_answer"].strip() + "\n" * (item["model"] == ARGON))
        ids = {item["id"] for item in items}
        self.assertEqual(len(ids), len(items))
        # No judge graded these: an empty answer, a run without a grade, an empty response.
        self.assertFalse({"answer-49-m2-r0", "proof-54-m2-r0", "proof-22-m4-r0"} & ids)
        others = {stratum: sum(count for model, count in models.items() if model != MODEL)
                  for stratum, models in counts.items()}
        self.assertEqual((others["answer 0/1"], others["proof 0/3"], others["proof 2/3"]), (65, 36, 54))
        self.assertNotIn("proof 1/3", others)
        self.assertEqual((others["answer 1/1"], others["proof 3/3"]), (25, 25))


if __name__ == "__main__":
    unittest.main()
