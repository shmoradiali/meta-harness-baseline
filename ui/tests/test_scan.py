"""Offline tests for the progress scanner (ui/scan.py). No model, provider or network is involved.

    python -m unittest discover -s ui/tests -v

They cover what the scanner says about the files run.py writes, and about files that are not
what a clean run leaves behind: a run that was stopped, a memory folder that was emptied and
used again, files of the wrong shape. The tests marked `needs_runner` let run.py itself write the
files in question (with the offline stand-ins in tests/), so they also notice when run.py changes
what it writes; they are skipped on an interpreter that cannot import run.py (older than 3.11).
"""

import contextlib
import hashlib
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
sys.path.insert(0, str(ROOT))
sys.path.append(str(UI))

import yaml

import scan

try:
    import run
    import runtime
    import storage
except Exception:  # noqa: BLE001 -- an interpreter older than run.py supports.
    run = runtime = storage = None

needs_runner = unittest.skipUnless(run, "needs the Python that can import run.py (3.11+)")

CODE = "def solve(problem, llm):\n    return llm(problem)\n"
INTERRUPTED = {"type": "KeyboardInterrupt", "error": ""}  # A call's error.json after Ctrl-C.
CANCELLED = "Evaluation cancelled"  # run.py's text for the other evaluations of a parallel round.
STUDENTS = ("gpt-6.1-sol", "claude-opus-5-5")
SEED = "/seeds/tcs_prover"
FAKE = ROOT / "tests" / "fake_codex.py"
FAKE_JUDGE = ROOT / "tests" / "fake_codex_judge.py"


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path, value):
    """Through a temporary file, as run.py does: a file written again is a new file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value), encoding="utf-8")
    temporary.replace(path)
    return path


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def usage(calls, second=0):
    """A harness run's usage as runtime records it: every configured student, each with its calls."""
    found = {}
    for name, count, backend in ((STUDENTS[0], calls, "codex"), (STUDENTS[1], second, "claude")):
        found[name] = {
            "backend": backend,
            "calls": count,
            "input": 1200 * count,
            "cached": 800 * count,
            "cache_write": 100 * count,
            "output": 300 * count,
            "reasoning": 200 * count if backend == "codex" else 0,
            "cost_usd": 0.02 * count,
            "partial": False,
        }
    return found


def summary(records):
    """run.summarize, for the round results the fixtures write."""
    solved = [record for record in records if record["score"] == 1]

    def total(rows, key):
        return sum(row.get(key) or 0 for row in rows)

    def count(category):
        return sum(record.get("category") == category for record in records)

    return {
        "problems": len(records),
        "solved": len(solved),
        "pass": count("PASS"),
        "pass_with_fix": count("PASS_WITH_FIX"),
        "reject": count("REJECT"),
        "harness_failures": count("HARNESS_FAILURE"),
        "mean_score": len(solved) / len(records) if records else 0.0,
        "cost_usd": total(records, "cost_usd"),
        "seconds": total(records, "seconds"),
        "cost_usd_solved": total(solved, "cost_usd"),
        "seconds_solved": total(solved, "seconds"),
        "calls": total(records, "calls"),
        "mean_calls": total(records, "calls") / len(records) if records else 0.0,
    }


class Layout(unittest.TestCase):
    """A run folder and a memory folder, filled file by file in the layout run.py writes."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-scan-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.run_dir, self.memory = self.root / "run", self.root / "memory"
        scan.forget()
        self.addCleanup(scan.forget)

    def begin(self, run_id="r1", iterations=2, run_dir=None, seed="", reevaluate=False):
        search = {"iterations": iterations, "seed_harness": seed}
        search["reevaluate_incumbent"] = reevaluate
        config = {"search": search, "storage": {"memory_dir": str(self.memory)}}
        write_json(
            (run_dir or self.run_dir) / "run.json",
            {"id": run_id, "identity": {"config": config}, "initial_memory": {}},
        )

    def allocate(self, iteration, run_id="r1", run_dir=None):
        candidate = self.memory / f"harness{iteration}"
        write_json(candidate / "origin.json", {"run_id": run_id, "iteration": iteration})
        pointer = (run_dir or self.run_dir) / "rounds" / f"{iteration:03d}.json"
        write_json(pointer, {"harness": candidate.name})
        return candidate

    def sample(self, candidate, problems=("p1", "p2")):
        batch = [
            {"id": name, "problem_statement": f"Prove {name}.", "source": f"{name}.md"}
            for name in problems
        ]
        write_json(candidate / "batch.json", batch)

    def proposal(self, candidate, number=1, ended=True, error=None, response=True):
        folder = candidate / f"proposal-{number:03d}"
        write(folder / "prompt.txt", "design a harness")
        write_json(folder / "launch.json", {"command": ["codex", "exec"], "cwd": str(self.root)})
        write(folder / "stdout.jsonl", "")
        if error is not None:
            write_json(folder / "error.json", error)
        if ended:
            write_json(folder / "process.json", {"elapsed_seconds": 2.5, "exit_code": 0})
        if response:
            write(folder / "response.txt", "done")
        return folder

    def source(self, candidate):
        write(candidate / "src" / "harness.py", CODE)
        write_json(candidate / "source.json", {"files": {"harness.py": digest(CODE)}})

    def seed(self, candidate, folder=SEED):
        """Round 1 of a seeded run: run.seed_candidate's copy of the seed, with no proposer call."""
        write(candidate / "rationale.md", f"Seeded from {folder}; not proposed by a model.\n")
        write_json(candidate / "seed.json", {"seed": folder, "files": {"harness.py": digest(CODE)}})
        self.source(candidate)

    def cell(self, harness, comparison, role, problem):
        place = harness / scan.problem_folder(problem)
        write_json(place / "problem.json", {"id": problem})
        folder = place / f"evaluation_{comparison}_{role}"
        details = {
            "harness": harness.name,
            "comparison": comparison,
            "role": role,
            "problem_id": problem,
        }
        write_json(folder / "evaluation.json", details)
        write(folder / "problem.md", f"Prove {problem}.")
        return folder

    def solver(self, cell, number=1, result=None, calls=1, second=0):
        """A harness run: solver-NNN with its calls. Its result.json is written when it ends."""
        folder = cell / f"solver-{number:03d}"
        launch = {
            "command": ["codex", "sandbox", "--", "python", "boot.py"],
            "cwd": str(self.root / "episode" / "work"),
            "sandbox": "codex",
            "students": [{"model": STUDENTS[0], "backend": "codex", "effort": "max"}],
            "limits": {"max_calls": 0, "problem_timeout_seconds": 0, "max_parallel_calls": 2},
        }
        write_json(folder / "launch.json", launch)
        for index in range(1, calls + second + 1):
            call = folder / f"call-{index:03d}"
            model, backend = (STUDENTS[1], "claude") if index > calls else (STUDENTS[0], "codex")
            write(call / "prompt.txt", "prove it")
            write_json(
                call / "request.json",
                {"model": {"model": model, "effort": "max"}, "role": "student", "backend": backend},
            )
            write_json(call / "launch.json", {"command": [backend, "exec"]})
            write(call / "stdout.jsonl", "")
        write(folder / "harness.log", "")
        write(folder / "work" / "problem.md", "Prove it.")
        if result is not None:
            record = {"calls": calls + second, "seconds": 4.0, "usage": usage(calls, second)}
            record.update(cost_usd=0.02 * (calls + second), sandbox="codex")
            write_json(folder / "result.json", dict(result, **record))
        return folder

    def solved(self, cell, number=1, calls=1, second=0):
        """A harness run that returned a proof: what run.py records before it calls the judge."""
        folder = self.solver(cell, number, {"status": "ok"}, calls, second)
        write(folder / "proof.md", "QED")
        write_json(cell / "solver.json", dict(read(folder / "result.json"), solver_dir=folder.name))
        write(cell / "solution.md", "QED")
        return folder

    def judges(self, cell, run_dir=None):
        """Where run.py keeps the judge's reviews of an evaluation: in the run folder."""
        return (run_dir or self.run_dir) / "judge" / Path(*cell.parts[-3:])

    def judge(self, cell, number=1, ended=True, error=None, category="PASS", attempts=1):
        """One review (judge-NNN): a critic call per attempt, then result.json or error.json."""
        folder = self.judges(cell) / f"judge-{number:03d}"
        write_json(folder / "schema.json", {"type": "object"})
        (folder / "scratch").mkdir(exist_ok=True)
        for attempt in range(1, attempts + 1):
            call = folder / f"attempt-{attempt}"
            write(call / "prompt.txt", "judge this proof")
            request = {"model": {"model": "gpt-6.1-sol", "effort": "max"}, "role": "judge"}
            write_json(call / "request.json", dict(request, backend="codex"))
            write_json(call / "launch.json", {"command": ["codex", "exec"]})
            write(call / "stdout.jsonl", "")
            if ended or attempt < attempts:
                write_json(call / "process.json", {"elapsed_seconds": 3.0, "exit_code": 0})
                write(call / "response.txt", "{}")
        if error is not None:
            write_json(folder / "error.json", error)
        elif ended:
            passed = category != "REJECT"
            verdict = {
                "score": int(passed),
                "category": category,
                "verdict": "pass" if passed else "reject",
                "edits": "applied" if category == "PASS_WITH_FIX" else "none",
                "bugs": "" if passed else "The bound fails for n = 1.",
                "solution": "QED, fixed" if category == "PASS_WITH_FIX" else "",
            }
            verdict.update(attempts=attempts, model="gpt-6.1-sol", effort="max", failed_attempts=[])
            write_json(folder / "result.json", verdict)
        return folder

    def score(self, cell, category="PASS", calls=1):
        """A finished evaluation, written in run.evaluate_problem's order: result.json last."""
        problem = read(cell / "evaluation.json")["problem_id"]
        if category == "HARNESS_FAILURE":
            failed = {"status": "candidate_error", "error": "ValueError: no proof"}
            folder = self.solver(cell, result=failed, calls=calls)
            write_json(
                cell / "solver.json", dict(read(folder / "result.json"), solver_dir=folder.name)
            )
            verdict = {"score": 0, "category": category, "error": failed["error"]}
        else:
            self.solved(cell, calls=calls)
            review = read(self.judge(cell, category=category) / "result.json")
            kept = ("score", "category", "verdict", "edits", "bugs")
            write_json(cell / "verdict.json", {key: review[key] for key in kept})
            if review["solution"]:
                write(cell / "judge-fixed-proof.md", review["solution"])
            judge_dir = str(self.judges(cell) / "judge-001")
            verdict = {"score": review["score"], "category": category, "judge_dir": judge_dir}
        spent = read(cell / "solver.json")
        result = {"id": problem, "score": verdict["score"], "category": category}
        result.update({key: spent[key] for key in ("calls", "seconds", "cost_usd", "usage")})
        result.update(solver_dir=spent["solver_dir"])
        result.update({key: verdict[key] for key in ("judge_dir", "error") if key in verdict})
        write_json(cell / "result.json", result)
        return result

    def relative(self, folder):
        return folder.relative_to(self.memory).as_posix()

    def finish(self, candidate, iteration, incumbent=None, challenger=None, held=None, **more):
        """The round's result and then, as run.export_incumbent does, the run's record of it."""
        challenger, held = challenger or {}, held or {}

        def records(folders):
            return [read(self.memory / path / "result.json") for path in folders.values()]

        mine = summary(records(challenger))
        theirs = summary(records(held)) if incumbent is not None else None
        winner = more.pop("winner", None)
        if winner is None:
            winner = iteration if theirs is None or mine["solved"] > theirs["solved"] else incumbent
        rule = (
            "first" if theirs is None else "solved" if mine["solved"] != theirs["solved"] else "tie"
        )
        side = "challenger" if winner == iteration else "incumbent"
        result = {
            "iteration": iteration,
            "harness": candidate.name,
            "seeded": (candidate / "seed.json").is_file(),
            "status": "complete",
            "incumbent": incumbent,
            "winner": winner,
            "incumbent_harness": None if incumbent is None else f"harness{incumbent}",
            "winner_harness": f"harness{winner}",
            "challenger_scores": mine,
            "incumbent_scores": theirs,
            "mean_difference": None
            if theirs is None
            else mine["mean_score"] - theirs["mean_score"],
            "decision": {"winner": side, "rule": rule, "reason": more.pop("reason", "Decided.")},
            "challenger_evaluations": challenger,
            "incumbent_evaluations": held,
        }
        write_json(candidate / "result.json", dict(result, **more))
        self.export()
        return result

    def export(self, run_dir=None):
        run_dir = run_dir or self.run_dir
        rounds = []
        for pointer in sorted((run_dir / "rounds").glob("*.json")):
            result = self.memory / read(pointer)["harness"] / "result.json"
            if result.exists():
                rounds.append(read(result))
        write_json(run_dir / "rounds.json", rounds)
        if rounds and rounds[-1]["winner_harness"]:
            manifest = {
                "iteration": rounds[-1]["winner"],
                "harness": rounds[-1]["winner_harness"],
                "files": {"harness.py": digest(CODE)},
                "selected_after_round": rounds[-1]["iteration"],
            }
            write_json(run_dir / "best" / "manifest.json", manifest)

    def whole_round(
        self, iteration, incumbent=None, run_id="r1", problems=("p1", "p2"), verdicts=None, **more
    ):
        """One finished round: problems drawn, harness proposed (or seeded), every evaluation
        judged, the winner chosen. The incumbent's own earlier evaluations are reused, as run.py
        does by default; a problem it has not met is evaluated anew."""
        verdicts = verdicts or {}
        candidate = self.allocate(iteration, run_id)
        self.sample(candidate, problems)
        if more.pop("seeded", False):
            self.seed(candidate)
        else:
            self.proposal(candidate)
            self.source(candidate)
        challenger, held = {}, {}
        for problem in problems:
            cell = self.cell(candidate, candidate.name, "challenger", problem)
            self.score(cell, verdicts.get(problem, "PASS"))
            challenger[problem] = self.relative(cell)
            if incumbent is not None:
                other = self.memory / f"harness{incumbent}"
                own = other / scan.problem_folder(problem) / f"evaluation_{other.name}_challenger"
                if not (own / "result.json").is_file():
                    own = self.cell(other, candidate.name, "incumbent", problem)
                    self.score(own, "REJECT")
                held[problem] = self.relative(own)
        self.finish(candidate, iteration, incumbent, challenger, held, **more)
        return candidate

    def state(self, live=False, run_dir=None):
        return scan.scan_run(run_dir or self.run_dir, self.memory, 9, live)

    def assert_no_marks(self, state):
        """Nothing in a well-formed run may be reported as lost or unreadable."""
        for entry in state["rounds"]:
            self.assertFalse(entry.get("missing"), entry["iteration"])
            self.assertFalse(entry.get("unreadable"), entry["iteration"])


class RoundTests(Layout):
    def test_a_finished_round_shows_what_its_result_records(self):
        self.begin(seed=SEED)
        self.whole_round(1, seeded=True, verdicts={"p2": "PASS_WITH_FIX"})
        self.whole_round(2, incumbent=1, problems=("p1", "p2", "p3"), verdicts={"p1": "REJECT"})
        state = self.state()
        self.assert_no_marks(state)
        first, second = state["rounds"]
        self.assertEqual(
            (first["seeded"], first["seed"], first["proposals"], first["decision"]["rule"]),
            (True, SEED, [], "first"),
        )
        self.assertEqual(
            [c["category"] for c in first["cells"]["challenger"]], ["PASS", "PASS_WITH_FIX"]
        )
        self.assertEqual(first["totals"]["challenger"]["solved"], 2)
        self.assertEqual((second["seeded"], second["incumbent"]), (False, "harness1"))
        # The incumbent's evaluations of p1 and p2 are its own from round 1; p3 is new to it.
        held = second["cells"]["incumbent"]
        self.assertEqual([cell.get("reused", False) for cell in held], [True, True, False])
        self.assertEqual(held[0]["reused_from"], {"harness": "harness1", "role": "challenger"})
        self.assertEqual(
            [cell["dir"] for cell in held[:2]],
            [cell["dir"] for cell in first["cells"]["challenger"]],
        )
        self.assertEqual([cell["category"] for cell in held], ["PASS", "PASS_WITH_FIX", "REJECT"])
        self.assertEqual((second["reused"], second["scored"], second["evaluations"]), (2, 6, 6))
        recorded = read(self.memory / "harness2" / "result.json")
        for role in ("challenger", "incumbent"):
            totals = second["totals"][role]
            self.assertTrue(totals["recorded"])
            for key in scan.SCORES:
                self.assertEqual(totals[key], recorded[f"{role}_scores"][key], (role, key))
        self.assertEqual(second["decision"], recorded["decision"])
        self.assertEqual(
            (state["incumbent"], state["current"], state["completed_rounds"]),
            ("harness1", {"round": 2, "stage": "done"}, 2),
        )

    def test_each_cell_says_what_its_evaluation_cost_and_how_it_was_judged(self):
        self.begin(iterations=1)
        candidate = self.allocate(1)
        self.sample(candidate, ("p1", "p2", "p3"))
        self.proposal(candidate)
        self.source(candidate)
        first = self.cell(candidate, "harness1", "challenger", "p1")
        self.solved(first, calls=3, second=2)
        self.judge(first, attempts=2, category="PASS_WITH_FIX")
        failure = self.score(
            self.cell(candidate, "harness1", "challenger", "p2"), "HARNESS_FAILURE"
        )
        cells = self.state(True)["rounds"][0]["cells"]["challenger"]
        judging, failed, queued = cells
        self.assertEqual(
            (judging["state"], judging["calls"], judging["judge_runs"], judging["judge_attempts"]),
            ("judging", 5, 1, 2),
        )
        self.assertEqual(
            judging["models"],
            {
                STUDENTS[0]: {"calls": 3, "cost_usd": 0.06},
                STUDENTS[1]: {"calls": 2, "cost_usd": 0.04},
            },
        )
        self.assertEqual(
            (failed["state"], failed["score"], failed["category"], failed["error"]),
            ("scored", 0, "HARNESS_FAILURE", failure["error"]),
        )
        self.assertNotIn("judge_runs", failed)  # A harness failure is scored without the judge.
        self.assertEqual((queued["state"], queued["calls"]), ("queued", 0))
        totals = self.state(True)["rounds"][0]["totals"]["challenger"]
        self.assertEqual(
            (totals["problems"], totals["scored"], totals["solved"], totals["recorded"]),
            (3, 1, 0, False),
        )

    def test_an_invalid_candidate_has_no_evaluations(self):
        self.begin(iterations=2)
        self.whole_round(1)
        candidate = self.allocate(2)
        self.sample(candidate)
        self.proposal(candidate)
        write(candidate / "src" / "harness.py", "def solve(problem):\n    return problem\n")
        write_json(candidate / "source.json", {"files": {}})
        verdict = {
            "iteration": 2, "harness": "harness2", "seeded": False, "status": "invalid",
            "error": "Candidate must define synchronous solve(problem, llm)", "incumbent": 1,
            "winner": 1, "incumbent_harness": "harness1", "winner_harness": "harness1",
            "decision": None, "challenger_evaluations": {}, "incumbent_evaluations": {},
        }  # fmt: skip
        write_json(candidate / "result.json", verdict)
        self.export()
        state = self.state()
        entry = state["rounds"][1]
        self.assertEqual(
            (entry["state"], entry["decision"], entry["evaluations"], entry["totals"]),
            ("invalid", None, 0, {}),
        )
        self.assertEqual((state["incumbent"], state["current"]["stage"]), ("harness1", "done"))

    def test_while_a_round_runs_the_incumbent_reuses_what_run_py_will_reuse(self):
        """run.evaluate_round reuses the incumbent's finished evaluation of a problem: its own
        challenger evaluation first, otherwise its earliest. Only a problem it has not finished
        is evaluated again, in the round's own incumbent folder."""
        self.begin(iterations=3)
        self.whole_round(1, problems=("p1",))
        self.whole_round(2, incumbent=1, problems=("p2",), winner=1)  # harness1 meets p2 here.
        candidate = self.allocate(3)
        self.sample(candidate, ("p1", "p2", "p3"))
        self.proposal(candidate)
        self.source(candidate)
        late = self.cell(self.memory / "harness1", "harness3", "incumbent", "p3")
        self.solver(late, calls=2)
        held = self.state(True)["rounds"][2]["cells"]["incumbent"]
        names = [Path(cell["dir"]).name for cell in held]
        self.assertEqual(
            names,
            ["evaluation_harness1_challenger", "evaluation_harness2_incumbent", late.name],
        )
        self.assertEqual([cell.get("reused", False) for cell in held], [True, True, False])
        self.assertEqual([cell["state"] for cell in held], ["scored", "scored", "solving"])
        self.assertEqual(held[1]["reused_from"], {"harness": "harness2", "role": "incumbent"})

        # With search.reevaluate_incumbent nothing is reused: every problem is evaluated again.
        self.begin(iterations=3, reevaluate=True)
        held = self.state(True)["rounds"][2]["cells"]["incumbent"]
        self.assertEqual([cell["state"] for cell in held], ["queued", "queued", "solving"])
        self.assertFalse(any(cell.get("reused") for cell in held))

    def test_a_seeded_round_is_shown_as_seeded_before_the_copy_is_made(self):
        self.begin(seed=SEED)
        state = self.state(True)
        self.assertEqual(
            (state["rounds"][0]["seeded"], state["rounds"][1]["seeded"]), (True, False)
        )
        candidate = self.allocate(1)
        self.sample(candidate)
        state = self.state(True)
        self.assertEqual(state["current"], {"round": 1, "stage": "propose", "seeded": True})
        self.seed(candidate)
        entry = self.state(True)["rounds"][0]
        self.assertEqual(
            (entry["state"], entry["seeded"], entry["seed"], entry["proposals"]),
            ("evaluating", True, SEED, []),
        )


class CacheTests(Layout):
    def test_a_finished_round_is_reused_only_while_its_files_are_the_same(self):
        self.begin()
        candidate = self.whole_round(1, reason="first")
        first = scan.scan_round(candidate, self.memory, None, False)
        self.assertEqual(first["state"], "complete")
        self.assertIs(scan.scan_round(candidate, self.memory, None, True), first)

        result = read(candidate / "result.json")
        result["decision"]["reason"] = "second"
        write_json(candidate / "result.json", result)  # The same path, a new file.
        second = scan.scan_round(candidate, self.memory, None, False)
        self.assertIsNot(second, first)
        self.assertEqual(second["decision"]["reason"], "second")
        self.assertIs(scan.scan_round(candidate, self.memory, None, False), second)

        write_json(candidate / "origin.json", {"run_id": "r1", "iteration": 1})
        self.assertIsNot(scan.scan_round(candidate, self.memory, None, False), second)
        # Another run folder reads its judge records elsewhere: it is not given this one's round.
        other = scan.scan_round(candidate, self.memory, None, False, run_dir=self.root / "x")
        self.assertIsNot(other, scan.scan_round(candidate, self.memory, None, False))

    def test_a_new_run_in_the_same_folders_is_not_shown_as_the_deleted_one(self):
        self.begin("old")
        self.whole_round(1, run_id="old")
        self.whole_round(2, incumbent=1, run_id="old")
        before = self.state()
        self.assertEqual((before["id"], before["current"]["stage"]), ("old", "done"))

        shutil.rmtree(self.run_dir)
        shutil.rmtree(self.memory)
        self.begin("new")
        candidate = self.allocate(1, "new")
        self.sample(candidate, ("q1", "q2"))
        self.proposal(candidate, ended=False, response=False)
        state = self.state(live=True)
        entry = state["rounds"][0]
        self.assertEqual(
            (state["id"], state["current"], state["completed_rounds"], state["incumbent"]),
            ("new", {"round": 1, "stage": "propose", "seeded": False}, 0, None),
        )
        self.assertEqual(
            (entry["state"], entry["result"], [p["id"] for p in entry["batch"]]),
            ("proposing", None, ["q1", "q2"]),
        )
        self.assertEqual([p["state"] for p in entry["proposals"]], ["running"])

        # The new run finishes its round with another verdict: that is the one shown.
        self.proposal(candidate)
        self.source(candidate)
        folders = {}
        for problem in ("q1", "q2"):
            cell = self.cell(candidate, "harness1", "challenger", problem)
            self.score(cell, "REJECT")
            folders[problem] = self.relative(cell)
        self.finish(candidate, 1, challenger=folders)
        entry = self.state(live=True)["rounds"][0]
        self.assertEqual(entry["totals"]["challenger"]["solved"], 0)
        categories = [cell["category"] for cell in entry["cells"]["challenger"]]
        self.assertEqual(categories, ["REJECT", "REJECT"])

    def test_a_round_is_read_again_when_its_incumbent_folder_changes(self):
        """The incumbent's evaluations of a round are kept in the incumbent's own folder."""
        self.begin()
        self.whole_round(1)
        self.whole_round(2, incumbent=1)
        entry = self.state()["rounds"][1]
        self.assertEqual((entry["scored"], entry["evaluations"], entry["reused"]), (4, 4, 2))
        shutil.rmtree(self.memory / "harness1")
        state = self.state()
        entry = state["rounds"][1]
        self.assertEqual(
            (entry["state"], entry["scored"], entry["evaluations"]), ("complete", 2, 4)
        )
        self.assertEqual({cell["state"] for cell in entry["cells"]["incumbent"]}, {"queued"})
        self.assertEqual((state["rounds"][0]["missing"], state["current"]["stage"]), (True, "done"))


class OriginTests(Layout):
    def test_a_finished_run_still_reads_as_finished_after_its_memory_was_reused(self):
        """Run a finishes; the memory folder is emptied; run b then uses the same memory folder."""
        self.begin("a")
        self.whole_round(1, run_id="a", reason="a1")
        self.whole_round(2, incumbent=1, run_id="a", reason="a2", winner=2)
        own = read(self.run_dir / "rounds.json")
        shutil.rmtree(self.memory)
        other = self.root / "run-b"
        self.begin("b", run_dir=other)
        candidate = self.allocate(1, "b", run_dir=other)
        self.sample(candidate, ("q1", "q2"))
        self.proposal(candidate)
        self.source(candidate)
        for problem in ("q1", "q2"):
            self.score(self.cell(candidate, "harness1", "challenger", problem), "REJECT")
        decision = dict(own[0]["decision"], reason="b1")
        write_json(candidate / "result.json", dict(own[0], decision=decision))
        self.export(other)
        self.sample(self.allocate(2, "b", run_dir=other), ("q3", "q4"))

        state = self.state()
        self.assertEqual(
            (state["current"], state["completed_rounds"], state["incumbent"]),
            ({"round": 2, "stage": "done"}, 2, "harness2"),
        )
        self.assertEqual(state["best"]["harness"], "harness2")
        first, second = state["rounds"]
        # Its own verdicts, from its own rounds.json; nothing of run b's harness1 or harness2.
        self.assertEqual([entry["missing"] for entry in state["rounds"]], [True, True])
        self.assertEqual([entry["result"] for entry in state["rounds"]], own)
        self.assertEqual([entry["state"] for entry in state["rounds"]], ["complete", "complete"])
        self.assertEqual([entry["decision"]["reason"] for entry in state["rounds"]], ["a1", "a2"])
        self.assertEqual(first["totals"]["challenger"]["solved"], 2)
        self.assertEqual(second["totals"]["incumbent"]["solved"], 2)
        self.assertEqual((second["harness"], second["incumbent"]), ("harness2", "harness1"))
        for entry in state["rounds"]:
            self.assertEqual(
                (entry["batch"], entry["proposals"], entry["has_source"], entry["evaluations"]),
                ([], [], False, 0),
            )
            self.assertEqual(entry["cells"], {"challenger": [], "incumbent": []})

        # Run b, whose folders they now are, is read as usual.
        state = self.state(run_dir=other)
        self.assert_no_marks(state)
        self.assertEqual(state["current"], {"round": 2, "stage": "propose", "seeded": False})
        self.assertEqual(state["rounds"][0]["decision"]["reason"], "b1")
        self.assertEqual([p["id"] for p in state["rounds"][1]["batch"]], ["q3", "q4"])

    def test_an_unfinished_round_without_its_folder_is_marked_and_not_invented(self):
        self.begin()
        self.whole_round(1)
        candidate = self.allocate(2)
        self.sample(candidate)
        self.proposal(candidate, ended=False, response=False)
        self.assert_no_marks(self.state())
        shutil.rmtree(self.memory)
        state = self.state()
        first, second = state["rounds"]
        self.assertEqual((first["state"], first["missing"]), ("complete", True))
        self.assertEqual(
            (second["state"], second["missing"], second["result"]), ("allocated", True, None)
        )
        self.assertEqual((second["harness"], second["incumbent"]), ("harness2", "harness1"))
        self.assertEqual(
            (state["current"], state["completed_rounds"]),
            ({"round": 2, "stage": "sample", "seeded": False}, 1),
        )

    def test_the_folder_must_be_this_round_of_this_run(self):
        self.begin()
        candidate = self.allocate(1)
        self.sample(candidate)
        self.assertEqual(self.state()["rounds"][0]["state"], "sampled")
        for origin in (
            {"run_id": "r1", "iteration": 2},
            {"run_id": "someone-else", "iteration": 1},
            {"run_id": "r1"},
            ["r1", 1],
            None,
        ):
            with self.subTest(origin=origin):
                if origin is None:
                    (candidate / "origin.json").unlink()
                else:
                    write_json(candidate / "origin.json", origin)
                entry = self.state()["rounds"][0]
                self.assertEqual(
                    (entry["state"], entry["missing"], entry["batch"]), ("allocated", True, [])
                )

    @needs_runner
    def test_the_same_test_as_run_py_makes_when_it_allocates_a_round(self):
        config = {
            "search": {"run_dir": str(self.run_dir), "iterations": 2},
            "storage": {"memory_dir": str(self.memory)},
        }
        self.memory.mkdir()
        write_json(self.run_dir / "run.json", {"id": "mine", "identity": {"config": config}})
        candidate = storage.allocate(config, 1, "mine")
        state = self.state()
        entry = state["rounds"][0]
        self.assertEqual((entry["harness"], entry["state"]), (candidate.name, "allocated"))
        self.assert_no_marks(state)

        # An invalid candidate is the one verdict run.py records without exporting a harness.
        verdict = {
            "iteration": 1, "harness": candidate.name, "seeded": False, "status": "invalid",
            "error": "no solve()", "incumbent": None, "winner": None, "incumbent_harness": None,
            "winner_harness": None, "decision": None, "challenger_evaluations": {},
            "incumbent_evaluations": {},
        }  # fmt: skip
        write_json(candidate / "result.json", verdict)
        run.export_incumbent(self.run_dir, config)

        # The memory folder is emptied and another run allocates there: run.py now refuses the
        # first run, and the scanner takes the round from that run's own rounds.json.
        shutil.rmtree(self.memory)
        self.memory.mkdir()
        other = dict(config, search={"run_dir": str(self.root / "other"), "iterations": 2})
        self.assertEqual(storage.allocate(other, 1, "theirs").name, candidate.name)
        with self.assertRaisesRegex(ValueError, "origin does not match"):
            storage.allocate(config, 1, "mine")
        entry = self.state()["rounds"][0]
        self.assertEqual(
            (entry["missing"], entry["state"], entry["result"]), (True, "invalid", verdict)
        )


class StoppedTests(Layout):
    def round_in_evaluation(self):
        self.begin()
        candidate = self.allocate(1)
        self.sample(candidate, ("p1",))
        self.proposal(candidate)
        self.source(candidate)
        return candidate, self.cell(candidate, "harness1", "challenger", "p1")

    def the_cell(self, live):
        state = self.state(live)
        self.assert_no_marks(state)
        self.assertEqual(state["current"], {"round": 1, "stage": "evaluate", "seeded": False})
        return state["rounds"][0]["cells"]["challenger"][0]

    def assert_interrupted(self, expected):
        """Shown as interrupted, with no error, whether or not a search is running now."""
        for live in (False, True):
            cell = self.the_cell(live)
            found = (cell["state"], cell.get("interrupted"), cell.get("error"))
            self.assertEqual(found, (expected, True, None), f"live={live}")

    def test_a_cancelled_harness_run_is_interrupted_not_failed(self):
        _, cell = self.round_in_evaluation()
        self.solver(cell, result={"status": "infrastructure_error", "error": CANCELLED})
        self.assert_interrupted("solving")

    def test_a_harness_run_stopped_with_ctrl_c_is_interrupted_not_failed(self):
        _, cell = self.round_in_evaluation()
        self.solver(cell, result={"status": "infrastructure_error", "error": "Interrupted"})
        self.assert_interrupted("solving")

    def test_a_stopped_or_cancelled_judge_run_is_interrupted_not_failed(self):
        for error in (INTERRUPTED, {"type": "InfrastructureError", "error": CANCELLED}):
            with self.subTest(error=error):
                _, cell = self.round_in_evaluation()
                self.solved(cell)
                self.judge(cell, error=error, ended=False)
                self.assert_interrupted("judging")

    def test_real_failures_are_still_failures(self):
        _, cell = self.round_in_evaluation()
        text = "call-001 failed: Process exited 1; see call-001"
        self.solver(cell, result={"status": "infrastructure_error", "error": text})
        for live in (False, True):
            found = self.the_cell(live)
            self.assertEqual(
                (found["state"], found.get("interrupted"), found["error"]),
                ("solver_error", None, text),
            )

        self.solved(cell, 2)
        failed = {
            "type": "InfrastructureError",
            "error": "attempt 1: exited 1; attempt 2: exited 1",
        }
        self.judge(cell, error=failed, attempts=2)
        for live in (False, True):
            found = self.the_cell(live)
            self.assertEqual((found["state"], found.get("interrupted")), ("judge_error", None))
            self.assertIn("attempt 2: exited 1", found["error"])

    def test_work_in_flight_is_interrupted_only_when_nothing_is_running(self):
        _, cell = self.round_in_evaluation()
        self.solver(cell, result={"status": "infrastructure_error", "error": "Interrupted"})
        self.solver(cell, 2, calls=3)  # Resume started the evaluation again; it is solving.
        running = self.the_cell(True)
        self.assertEqual(
            (running["state"], running.get("interrupted"), running["solver_attempts"]),
            ("solving", None, 2),
        )
        self.assertEqual((running["calls"], running["models"][STUDENTS[0]]["calls"]), (3, 3))
        self.assertTrue(self.the_cell(False)["interrupted"])

        shutil.rmtree(cell / "solver-002")
        self.solved(cell, 2)
        self.judge(cell, ended=False)
        running = self.the_cell(True)
        self.assertEqual((running["state"], running.get("interrupted")), ("judging", None))
        self.assertEqual((running["judge_runs"], running["judge_attempts"]), (1, 1))
        self.assertTrue(self.the_cell(False)["interrupted"])

    def test_one_helper_names_the_state_of_a_proposal_attempt(self):
        self.begin()
        candidate = self.allocate(1)
        self.sample(candidate)
        cases = [
            ({"ended": False, "response": False}, "running", "interrupted"),
            ({"error": INTERRUPTED, "response": False}, "interrupted", "interrupted"),
            ({"error": {"type": "TimeoutExpired", "error": "timed out"}}, "error", "error"),
            ({"error": {"error": "Proposer did not create harness.py"}}, "error", "error"),
            ({"response": False}, "error", "error"),
            ({}, "ok", "ok"),
        ]
        for number, (files, live, idle) in enumerate(cases, 1):
            folder = self.proposal(candidate, number, **files)
            with self.subTest(files=files):
                self.assertEqual(scan.proposal_state(folder, True), live)
                self.assertEqual(scan.proposal_state(folder, False), idle)
        # An attempt that a later one replaced is not running, whatever the search does now.
        first = candidate / "proposal-001"
        self.assertEqual(scan.proposal_state(first, True, newest=False), "interrupted")

    def test_overview_and_harness_page_agree_on_every_attempt(self):
        self.begin()
        candidate = self.allocate(1)
        self.sample(candidate)
        self.proposal(candidate, 1, ended=False, response=False)  # Cut off without a trace.
        self.proposal(candidate, 2, error=INTERRUPTED, response=False)  # Stopped.
        self.proposal(candidate, 3, error={"error": "Proposer did not create harness.py"})
        self.proposal(candidate, 4, ended=False, response=False)  # In flight, or cut off.
        for live, last in ((True, "running"), (False, "interrupted")):
            with self.subTest(live=live):
                expected = ["interrupted", "interrupted", "error", last]
                state = self.state(live)
                self.assertEqual(
                    state["current"], {"round": 1, "stage": "propose", "seeded": False}
                )
                overview = state["rounds"][0]["proposals"]
                detail = scan.harness_detail(self.memory, "harness1", live)["proposals"]
                self.assertEqual([p["state"] for p in overview], expected)
                self.assertEqual([p["state"] for p in detail], expected)
                self.assertEqual([p["id"] for p in overview], [p["id"] for p in detail])
                self.assertEqual(
                    [p["error"] for p in detail],
                    [None, None, "Proposer did not create harness.py", None],
                )
                # Only an attempt that ran to its own end counts as finished.
                self.assertEqual([p["finished"] for p in detail], [False, False, True, False])
                self.assertEqual("activity" in overview[3], live)

        def last_attempt(*arguments, **named):
            detail = scan.harness_detail(self.memory, "harness1", *arguments, **named)
            return detail["proposals"][3]["state"]

        # Unless it is told that a search is running, the harness page claims no running attempt,
        # and a search that belongs to another run does not make this run's attempt run.
        self.assertEqual(last_attempt(), "interrupted")
        self.assertEqual(last_attempt(True, run_id="r1"), "running")
        self.assertEqual(last_attempt(True, run_id="another"), "interrupted")

    def test_a_running_claude_code_proposal_shows_what_its_stream_says(self):
        """A Claude Code proposer writes stream-json: the activity is read as Claude Code's, and an
        ultracode sub-agent's step says so. The attempt's state needs no other file than a Codex one."""
        self.begin()
        candidate = self.allocate(1)
        self.sample(candidate)
        folder = self.proposal(candidate, 1, ended=False, response=False)
        write_json(
            folder / "request.json", {"backend": "claude", "role": "proposer", "proposer": True}
        )
        step = {"type": "assistant", "parent_tool_use_id": "toolu_1", "message": {"content": [
            {"type": "tool_use", "id": "toolu_2", "name": "WebSearch",
             "input": {"query": "proof verification loops"}}]}}  # fmt: skip
        write(folder / "stdout.jsonl", json.dumps(step) + "\n")
        attempt = self.state(True)["rounds"][0]["proposals"][0]
        self.assertEqual(attempt["state"], "running")
        self.assertEqual(attempt["activity"], "sub-agent: tool WebSearch: proof verification loops")
        # The same stream under a Codex request would be read as Codex events: nothing to show.
        write_json(folder / "request.json", {"backend": "codex", "proposer": True})
        self.assertEqual(self.state(True)["rounds"][0]["proposals"][0]["activity"], "")

    def test_no_attempt_is_running_once_the_harness_was_delivered(self):
        self.begin()
        candidate = self.allocate(1)
        self.sample(candidate)
        self.proposal(candidate, 1, ended=False, response=False)
        self.proposal(candidate, 2)
        self.source(candidate)

        def states():
            overview = [p["state"] for p in self.state(True)["rounds"][0]["proposals"]]
            detail = scan.harness_detail(self.memory, "harness1", True)["proposals"]
            self.assertEqual([p["state"] for p in detail], overview)
            return overview

        self.assertEqual(states(), ["interrupted", "ok"])
        (candidate / "proposal-002" / "process.json").unlink()  # Not something run.py leaves.
        self.assertEqual(states(), ["interrupted", "interrupted"])

    def test_the_evaluation_drawer_can_tell_interrupted_attempts_from_failed_ones(self):
        _, cell = self.round_in_evaluation()
        self.solver(cell, 1, {"status": "infrastructure_error", "error": CANCELLED})
        self.solver(cell, 2, {"status": "infrastructure_error", "error": "Interrupted"})
        self.solver(cell, 3, {"status": "infrastructure_error", "error": "exited 1"})
        self.solved(cell, 4)
        self.judge(cell, 1, ended=False, error={"type": "InfrastructureError", "error": CANCELLED})
        self.judge(cell, 2, ended=False)  # Cut off: no verdict and no error.
        self.judge(cell, 3, attempts=2, error={"type": "InfrastructureError", "error": "failed"})
        self.judge(cell, 4)
        detail = scan.evaluation_detail(cell, self.judges(cell))
        solvers, judges = detail["solvers"], detail["judges"]
        self.assertEqual([s["interrupted"] for s in solvers], [True, True, False, False])
        self.assertEqual([j["interrupted"] for j in judges], [True, False, False, False])
        # An interrupted attempt carries no error of its own; a failed one keeps what went wrong.
        statuses = [(s["result"] or {}).get("status") for s in solvers]
        self.assertEqual(statuses, [None, None, "infrastructure_error", "ok"])
        self.assertEqual(solvers[2]["result"]["error"], "exited 1")
        errors = [(j["error"] or {}).get("error") for j in judges]
        self.assertEqual(errors, [None, None, "failed", None])
        self.assertEqual([len(j["attempts"]) for j in judges], [1, 1, 2, 1])
        self.assertEqual(
            [j["attempts"][-1]["state"] for j in judges], ["unfinished"] * 2 + ["ok"] * 2
        )
        self.assertEqual(judges[3]["result"]["category"], "PASS")
        # Without the run folder, the drawer still shows the evaluation itself.
        self.assertEqual(scan.evaluation_detail(cell)["judges"], [])

    def interrupt(self, command, directory):
        """Ctrl-C while run.py waits for a process: runtime.execute records it and passes it on."""

        def cut(process, *arguments, **named):
            process.stdin.close()
            raise KeyboardInterrupt

        waiting = mock.patch.object(runtime.subprocess.Popen, "communicate", cut)
        with waiting, self.assertRaises(KeyboardInterrupt):
            runtime.execute(command, directory, cwd=self.root)

    @needs_runner
    def test_what_run_py_writes_when_stopped_or_cancelled_is_recognised(self):
        """run.py's and runtime's own functions write the files here; nothing is solved or judged."""
        cancel = threading.Event()
        cancel.set()
        candidate, cell = self.round_in_evaluation()
        students = [{"backend": "codex", "command": ["codex"], "model": "m", "effort": "max"}]
        limits = {"max_calls": 0, "problem_timeout_seconds": 0, "max_parallel_calls": 1}
        harness = candidate / "src" / "harness.py"
        options = {"sandbox_root": self.root / "sandbox", "sandbox": False}

        # 1. A parallel round is cancelled before this harness run starts.
        outcome = runtime.run_harness(
            harness,
            "Prove p1.",
            students,
            limits,
            cell / "solver-001",
            cancel_event=cancel,
            **options,
        )
        self.assertEqual((outcome["status"], outcome["error"]), ("infrastructure_error", CANCELLED))
        self.assert_interrupted("solving")
        self.assertTrue(scan.evaluation_detail(cell)["solvers"][0]["interrupted"])

        # 2. Ctrl-C during a harness run, and during a proposal.
        stop = mock.patch.object(runtime.Episode, "loop", side_effect=KeyboardInterrupt)
        with stop, self.assertRaises(KeyboardInterrupt):
            runtime.run_harness(
                harness, "Prove p1.", students, limits, cell / "solver-002", **options
            )
        self.assertEqual(read(cell / "solver-002" / "result.json")["error"], "Interrupted")
        self.assert_interrupted("solving")
        sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
        self.interrupt(sleeper, candidate / "proposal-002")
        self.assertEqual(scan.proposal_state(candidate / "proposal-002", True), "interrupted")

        # 3. The review of a cancelled evaluation: run.judge_proof records why it stopped.
        self.solved(cell, 3)
        settings = {
            "command": [sys.executable, "-B", str(FAKE_JUDGE), "--fake-judge=exit"],
            "model": "fake-judge",
            "effort": "max",
            "reasoning_summary": "auto",
            "timeout_seconds": 30,
            "web_search": "live",
        }
        judges = self.judges(cell)
        cut = mock.patch.object(
            run.critic, "review", side_effect=runtime.InfrastructureError(CANCELLED)
        )
        with cut, self.assertRaises(runtime.InfrastructureError):
            run.judge_proof(settings, "Prove p1.", "QED", judges, sandbox=False)
        self.assertEqual(read(judges / "judge-001" / "error.json")["error"], CANCELLED)
        self.assert_interrupted("judging")
        self.assertTrue(scan.evaluation_detail(cell, judges)["judges"][0]["interrupted"])

        # 4. A judge that really fails twice is not mistaken for a stopped one.
        with self.assertRaisesRegex(runtime.InfrastructureError, "Judge failed"):
            run.judge_proof(settings, "Prove p1.", "QED", judges, sandbox=False)
        self.assertFalse(scan.stopped(read(judges / "judge-002" / "error.json")))
        found = self.the_cell(True)
        self.assertEqual(
            (found["state"], found["judge_runs"], found["judge_attempts"]), ("judge_error", 2, 2)
        )


class SourceTests(Layout):
    def test_every_round_says_whether_its_harness_source_exists(self):
        self.begin(iterations=4)
        self.whole_round(1)
        candidate = self.allocate(2)
        self.sample(candidate)
        self.proposal(candidate, ended=False, response=False)
        state = self.state(live=True)
        self.assert_no_marks(state)
        rounds = state["rounds"]
        self.assertEqual([entry["has_source"] for entry in rounds], [True, False, False, False])
        self.assertEqual(
            [entry["state"] for entry in rounds], ["complete", "proposing", "pending", "pending"]
        )
        self.assertEqual(scan.harness_names(self.memory), ["harness1", "harness2"])
        self.assertEqual([h["has_source"] for h in scan.scan_harnesses(self.memory)], [True, False])
        shutil.rmtree(self.memory)
        self.assertEqual([entry["has_source"] for entry in self.state()["rounds"]], [False] * 4)
        self.assertEqual(scan.harness_names(self.memory), [])

    def link(self, target, path):
        try:
            os.symlink(str(target), str(path))
        except (OSError, NotImplementedError) as error:
            self.skipTest(f"cannot create a symbolic link here: {error}")

    def test_a_broken_link_in_a_bundle_is_left_out_and_reported(self):
        self.begin(iterations=1)
        candidate = self.whole_round(1)
        self.assertTrue(scan.harness_detail(self.memory, "harness1")["integrity"]["ok"])
        self.link("/nonexistent/target", candidate / "src" / "notes.md")
        scan.forget()
        self.assertEqual(self.state()["rounds"][0]["files"], ["harness.py"])
        self.assertEqual(scan.scan_harnesses(self.memory)[0]["files"], ["harness.py"])
        detail = scan.harness_detail(self.memory, "harness1")
        self.assertEqual([item["name"] for item in detail["files"]], ["harness.py"])
        # run.py accepts no link in a bundle, so this one is no longer what was frozen.
        integrity = detail["integrity"]
        self.assertEqual((integrity["ok"], integrity["links"]), (False, ["notes.md"]))
        # A link that does lead somewhere is not followed either: that file is not the bundle's.
        self.link(
            write(self.root / "outside.md", "not part of the bundle"), candidate / "src" / "a.md"
        )
        detail = scan.harness_detail(self.memory, "harness1")
        self.assertEqual([item["name"] for item in detail["files"]], ["harness.py"])
        self.assertEqual(detail["integrity"]["links"], ["a.md", "notes.md"])
        other = self.root / "other"
        write(other / "harness.py", CODE)
        changes = scan.diff_bundles(candidate / "src", other, "a", "b")
        self.assertEqual(
            [(change["file"], change["status"]) for change in changes],
            [("harness.py", "unchanged")],
        )

    def test_a_bundle_is_its_regular_files_and_no_link_is_followed(self):
        source = self.root / "src"
        write(source / "harness.py", CODE)
        write(source / "prompts" / "critic.md", "be strict")
        write(source / "__pycache__" / "harness.cpython-311.pyc", "bytes")
        write(self.root / "elsewhere" / "a.md", "a file outside the bundle")
        self.link(self.root / "elsewhere" / "a.md", source / "linked.md")
        self.link(self.root / "elsewhere", source / "folder")
        self.link("missing", source / "prompts" / "gone.md")
        links = []
        names = [item["name"] for item in scan.source_files(source, links)]
        self.assertEqual(names, ["harness.py", "prompts/critic.md"])
        self.assertEqual(sorted(links), ["folder", "linked.md", "prompts/gone.md"])
        self.assertEqual([item["name"] for item in scan.source_files(source)], names)
        if runtime:  # run.py refuses such a bundle outright.
            with self.assertRaisesRegex(ValueError, "Links are not supported"):
                runtime.source_hashes(source)

    def test_the_bundle_check_hashes_what_run_py_hashes(self):
        self.begin(iterations=1)
        candidate = self.whole_round(1)
        write(candidate / "src" / "prompts" / "critic.md", "be strict")
        write(candidate / "src" / "prompts" / ".gitkeep", "")
        write(candidate / "src" / "__pycache__" / "harness.cpython-311.pyc", "bytes")
        frozen = {"harness.py": digest(CODE), "prompts/critic.md": digest("be strict")}
        if runtime:
            self.assertEqual(runtime.source_hashes(candidate / "src"), frozen)
        write_json(candidate / "source.json", {"files": frozen})
        integrity = scan.harness_detail(self.memory, "harness1")["integrity"]
        self.assertEqual((integrity["ok"], integrity["links"]), (True, []))
        write(candidate / "src" / "prompts" / "critic.md", "be lenient")
        self.assertFalse(scan.harness_detail(self.memory, "harness1")["integrity"]["ok"])


class HarnessTests(Layout):
    def test_a_harness_record_counts_each_problem_once(self):
        """A harness evaluated again on a problem (search.reevaluate_incumbent) is counted with the
        evaluation run.py would reuse: its own round's first."""
        self.begin(iterations=2)
        self.whole_round(1, verdicts={"p2": "PASS_WITH_FIX"})
        candidate = self.allocate(2)
        self.sample(candidate, ("p1", "p2", "p3"))
        self.proposal(candidate)
        self.source(candidate)
        held = self.memory / "harness1"
        for problem, verdict in (("p1", "REJECT"), ("p3", "HARNESS_FAILURE")):
            self.score(self.cell(held, "harness2", "incumbent", problem), verdict)
        first = scan.scan_harnesses(self.memory)[0]
        stats = first["stats"]
        self.assertEqual(
            (stats["evaluations"], stats["problems"], stats["solved"], stats["failures"]),
            (4, 3, 2, 1),
        )
        self.assertEqual((stats["pass"], stats["pass_with_fix"], stats["reject"]), (1, 1, 0))
        self.assertAlmostEqual(stats["cost_usd_solved"], 0.04)
        counted = [
            (row["problem"], row["role"]) for row in first["evaluations"] if row.get("counted")
        ]
        self.assertEqual(
            sorted(counted), [("p1", "challenger"), ("p2", "challenger"), ("p3", "incumbent")]
        )
        self.assertEqual(
            (first["origin"], first["run_id"], first["iteration"]), ("proposed", "r1", 1)
        )

    def test_the_detail_holds_the_verdicts_and_what_the_proposer_was_shown(self):
        self.begin(iterations=2, seed=SEED)
        self.whole_round(1, seeded=True, verdicts={"p1": "REJECT", "p2": "PASS_WITH_FIX"})
        candidate = self.allocate(2)
        self.sample(candidate)
        workspace = self.run_dir / "workspace"
        write_json(workspace / "memory_index.json", {"run_id": "r1", "harness": "harness2"})
        write(workspace / "memory_index.md", "# Memory index\n")
        self.proposal(candidate, ended=False, response=False)
        seeded = scan.harness_detail(self.memory, "harness1", run_id="r1", run_dir=self.run_dir)
        self.assertEqual(
            (seeded["kind"], seeded["seed"], seeded["seed_files"]), ("seeded", SEED, ["harness.py"])
        )
        self.assertEqual(seeded["decision"]["rule"], "first")
        rows = {row["problem"]: row for row in seeded["evaluations"]}
        self.assertEqual(rows["p1"]["bugs"], "The bound fails for n = 1.")
        self.assertEqual((rows["p2"]["edits"], rows["p2"]["fixed"]), ("applied", True))
        self.assertIsNone(seeded["memory_index"])  # Written for harness2, not for it.
        detail = scan.harness_detail(
            self.memory, "harness2", True, run_id="r1", run_dir=self.run_dir
        )
        self.assertEqual(
            (detail["kind"], detail["memory_index"]["text"]), ("proposed", "# Memory index\n")
        )
        self.assertEqual(detail["proposals"][0]["state"], "running")
        # A memory index of another run is not this harness's.
        write_json(workspace / "memory_index.json", {"run_id": "r0", "harness": "harness2"})
        self.assertIsNone(
            scan.harness_detail(self.memory, "harness2", run_dir=self.run_dir)["memory_index"]
        )

    def test_the_evaluation_detail_holds_the_trajectory(self):
        self.begin(iterations=1)
        self.whole_round(1, problems=("p1",), verdicts={"p1": "PASS_WITH_FIX"})
        cell = self.memory / "harness1" / "problem_p1" / "evaluation_harness1_challenger"
        write(cell / "solver-001" / "work" / "notes" / "draft.md", "a first draft")
        write(cell / "solver-001" / "harness.log", "author turn 1\n")
        detail = scan.evaluation_detail(cell, self.judges(cell))
        solver = detail["solvers"][0]
        self.assertEqual(
            [item["name"] for item in solver["work"]], ["notes/draft.md", "problem.md"]
        )
        self.assertEqual((solver["log"], solver["sandbox"]), ("author turn 1\n", "codex"))
        self.assertEqual(
            [(call["name"], call["model"], call["state"]) for call in solver["calls"]],
            [("call-001", STUDENTS[0], "unfinished")],
        )
        self.assertEqual(
            (detail["verdict"]["edits"], detail["fixed_proof"]), ("applied", "QED, fixed")
        )
        review = detail["judges"][0]
        self.assertEqual(
            (review["result"]["category"], review["attempts"][0]["state"]), ("PASS_WITH_FIX", "ok")
        )
        self.assertNotIn("solution", review["result"])  # The fixed proof is judge-fixed-proof.md.


class PauseTests(unittest.TestCase):
    """paused.json, .lock and run.json's soft settings, as scan_run reads them for /api/state."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-scan-")
        self.addCleanup(holder.cleanup)
        self.run_dir = Path(holder.name).resolve() / "run"
        self.run_dir.mkdir()

    def test_only_a_pause_record_run_py_writes_counts(self):
        good = {
            "after_round": 1,
            "next_round": 2,
            "iterations": 3,
            "at": "2026-10-03T20:38:31+00:00",
        }
        write(self.run_dir / "paused.json", json.dumps(dict(good, reason="requested")))
        self.assertEqual(scan.paused(self.run_dir), dict(good, reason="requested"))
        for odd in (
            {"after_round": 0, "next_round": 1},
            {"after_round": 1, "next_round": 3},
            {"after_round": True, "next_round": 2},
            {"after_round": "1", "next_round": 2},
            [],
        ):
            with self.subTest(odd=odd):
                write(self.run_dir / "paused.json", json.dumps(odd))
                self.assertIsNone(scan.paused(self.run_dir))
        write(
            self.run_dir / "paused.json", json.dumps({"after_round": 2, "next_round": 3, "at": 7})
        )
        self.assertEqual(
            scan.paused(self.run_dir),
            {"after_round": 2, "next_round": 3, "iterations": None, "at": None, "reason": None},
        )
        (self.run_dir / "paused.json").unlink()
        self.assertIsNone(scan.paused(self.run_dir))

    def test_an_unreadable_run_record_is_reported_not_hidden(self):
        state = scan.scan_run(self.run_dir, "", 3, False)
        self.assertEqual((state["exists"], state["unreadable"]), (False, None))
        write(self.run_dir / "run.json", '{"id": "r1", "identi')
        state = scan.scan_run(self.run_dir, "", 3, False)
        self.assertFalse(state["exists"])
        self.assertIn("cannot be read", state["unreadable"])

    def test_the_lock_names_a_pid_or_nothing(self):
        self.assertIsNone(scan.lock_holder(self.run_dir))
        for text, expected in (
            ("4242\n", 4242),
            ("", None),
            ("x", None),
            ("-1", None),
            ("9" * 30, None),
        ):
            with self.subTest(text=text):
                write(self.run_dir / ".lock", text)
                self.assertEqual(scan.lock_holder(self.run_dir), expected)

    def test_the_settings_join_the_identity_and_what_may_change_between_rounds(self):
        identity = {"config": {"search": {"run_dir": "r", "seed_harness": ""}, "storage": {}}}
        soft = {"proposer": {"model": "p2"}, "iterations": 5, "evaluation_workers": 6}
        record = {"id": "r1", "identity": identity, "soft": soft, "stop_after": 2}
        write(self.run_dir / "run.json", json.dumps(record))
        state = scan.scan_run(self.run_dir, "", 9, False)
        self.assertEqual(state["config"]["proposer"], {"model": "p2"})
        self.assertEqual(state["config"]["search"]["iterations"], 5)
        self.assertEqual(state["config"]["search"]["evaluation_workers"], 6)
        self.assertEqual((state["iterations"], state["stop_after"], state["paused"]), (5, 2, None))
        # An older run.json holds everything in its identity; one without iterations takes the YAML's.
        record = {
            "id": "r1",
            "identity": {"config": {"search": {"iterations": 2}, "proposer": {"model": "p"}}},
        }
        write(self.run_dir / "run.json", json.dumps(record))
        state = scan.scan_run(self.run_dir, "", 9, False)
        self.assertEqual((state["iterations"], state["config"]["proposer"]["model"]), (2, "p"))
        write(
            self.run_dir / "run.json",
            json.dumps({"id": "r1", "identity": {"config": {}}, "stop_after": True}),
        )
        state = scan.scan_run(self.run_dir, "", 9, False)
        self.assertEqual((state["iterations"], state["stop_after"]), (9, None))


class RetryCellTests(unittest.TestCase):
    """A failed student call that runtime tries again, as an evaluation cell of the Overview shows it."""

    def test_failed_attempts_waits_and_retries_are_counted(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-scan-")
        self.addCleanup(holder.cleanup)
        folder = Path(holder.name).resolve() / "evaluation_harness1_challenger"
        solver = folder / "solver-001"
        write(solver / "launch.json", "{}")
        failure = {"type": "InfrastructureError", "error": "Codex did not complete successfully"}
        write(solver / "call-001" / "error.json", json.dumps(failure))
        write(solver / "call-001" / "request.json", json.dumps({"model": {"model": "m"}}))

        def cell(live=True):
            return scan.scan_cell(folder, "p1", "challenger", "harness1", None, live)

        waiting = cell()
        self.assertEqual(
            (waiting["state"], waiting["failed_calls"], waiting["retrying"]), ("solving", 1, True)
        )
        self.assertEqual(waiting["activity"], "waiting to retry after call-001 failed")
        self.assertNotIn("retrying", cell(live=False))  # Nothing waits once the search has stopped.
        write(solver / "call-002" / "request.json", json.dumps({"model": {"model": "m"}}))
        retried = cell()
        self.assertEqual((retried["failed_calls"], retried.get("retrying")), (1, None))
        # A stopped call is no failure.
        write(
            solver / "call-002" / "error.json",
            json.dumps({"type": "KeyboardInterrupt", "error": ""}),
        )
        self.assertEqual((cell()["failed_calls"], cell().get("retrying")), (1, None))
        # A refused request is never tried again: no "waiting to retry" for it.
        write(solver / "call-003" / "request.json", json.dumps({"model": {"model": "m"}}))
        write(solver / "call-003" / "error.json", json.dumps(failure))
        self.assertTrue(cell().get("retrying"))
        refusal = {"type": "error", "message": json.dumps({"type": "error", "status": 400,
                   "error": {"type": "invalid_request_error", "message": "not supported"}})}  # fmt: skip
        write(solver / "call-003" / "stdout.jsonl", json.dumps(refusal) + "\n")
        self.assertIsNone(cell().get("retrying"))
        timeout = {"type": "TimeoutExpired", "error": "timed out after 60 s"}
        write(solver / "call-003" / "stdout.jsonl", "")
        write(solver / "call-003" / "error.json", json.dumps(timeout))
        self.assertIsNone(cell().get("retrying"))
        warning = "call-001 failed (attempt 1 of 7); retrying in 60 s: Codex did not complete successfully"
        write(
            solver / "result.json",
            json.dumps({"status": "ok", "warnings": [warning, "OS sandbox disabled"]}),
        )
        write(folder / "result.json", json.dumps({"score": 1, "category": "PASS", "calls": 2}))
        scored = cell()
        self.assertEqual((scored["state"], scored["retries"]), ("scored", 1))


class ShapeTests(Layout):
    """Files that hold something other than what run.py writes must not fail a page."""

    ODD = (b"", b"[1, 2]", b"null", b'"x"', b"7", b"{}", b"\xff\xfe\x00garbage", b'{"a": ')
    VALUES = (None, "x", [1], {"a": 1}, 7, True, 10**400, "../../outside")

    def build(self):
        """Two finished rounds and a third in evaluation, with one of everything the pages read."""
        self.begin(iterations=3, seed=SEED)
        self.whole_round(1, problems=("p1",), seeded=True)
        # harness1 meets p2 as the incumbent; harness2 wins and is the incumbent of round 3.
        self.whole_round(
            2, incumbent=1, problems=("p1", "p2"), verdicts={"p2": "PASS_WITH_FIX"}, winner=2
        )
        candidate = self.allocate(3)
        self.sample(candidate, ("p1", "p3"))
        folder = self.proposal(candidate, 1, error={"error": "Proposer did not create harness.py"})
        sources = {
            "reported_sources": [{"line": 1, "record": {"kind": "paper", "title": "T"}}],
            "web_events": [{"line": 3, "record": {}}],
        }
        write_json(folder / "research-sources.json", sources)
        self.proposal(candidate, 2)
        self.source(candidate)
        workspace = self.run_dir / "workspace"
        write_json(workspace / "memory_index.json", {"run_id": "r1", "harness": "harness3"})
        write(workspace / "memory_index.md", "# Memory index\n")
        first, second = (self.cell(candidate, "harness3", "challenger", p) for p in ("p1", "p3"))
        self.solved(first)
        self.judge(first, error={"type": "InfrastructureError", "error": "failed twice"})
        self.solver(second, calls=2)
        # The incumbent reuses its p1 from round 2 and meets p3 for the first time.
        third = self.cell(self.memory / "harness2", "harness3", "incumbent", "p3")
        failed = {"status": "infrastructure_error", "error": "call-001 failed"}
        self.solver(third, result=failed)

    def read_all(self, near=None):
        """Every entry point a page polls or opens. With `near`, the path of the one file that
        was changed, only the detail views that read that file are opened."""
        found = [scan.scan_run(self.run_dir, self.memory, 9, True)]
        if near is None:
            found.append(scan.scan_run(self.run_dir, self.memory, 9, False))
        found += [scan.scan_harnesses(self.memory), scan.run_index([self.run_dir])]
        parts = near.relative_to(self.root).parts if near else ()
        for name in ("harness1", "harness2", "harness3"):
            if near is None or name in parts[:2] or "workspace" in parts:
                found.append(scan.harness_detail(self.memory, name, True, "r1", self.run_dir))
        for cell in sorted(self.memory.glob("harness*/problem_*/evaluation_*")):
            judges = self.judges(cell)
            if near is None or cell in near.parents or judges in near.parents:
                found.append(scan.evaluation_detail(cell, judges))
        json.dumps(found)  # The server sends all of it as JSON.
        return found

    def marks(self, value):
        """How often the last-resort marker for an unreadable folder was needed."""
        if isinstance(value, dict):
            return (value.get("unreadable") is True) + sum(self.marks(v) for v in value.values())
        return sum(self.marks(v) for v in value) if isinstance(value, list) else 0

    def test_a_well_formed_run_needs_no_marker(self):
        self.build()
        self.assertEqual(self.marks(self.read_all()), 0)
        state = self.state(live=True)
        self.assert_no_marks(state)
        self.assertEqual(state["current"], {"round": 3, "stage": "evaluate", "seeded": False})
        cells = state["rounds"][2]["cells"]
        self.assertEqual([c["state"] for c in cells["challenger"]], ["judge_error", "solving"])
        self.assertEqual([c["state"] for c in cells["incumbent"]], ["scored", "solver_error"])
        self.assertEqual([bool(c.get("reused")) for c in cells["incumbent"]], [True, False])

    def shapes(self, original):
        """The file emptied, cut short or holding another type; then every value in it replaced."""
        value = json.loads(original.decode("utf-8"))
        found = list(self.ODD)
        for odd in self.VALUES:
            if isinstance(value, dict):
                found.append(json.dumps(dict.fromkeys(value, odd)).encode())
            else:
                found.append(json.dumps([odd for _ in value]).encode())
        return found

    def test_no_json_file_of_the_wrong_shape_fails_a_read(self):
        self.build()
        kinds = {}  # One file of each kind is enough: the same code reads the others.
        for path in sorted(p for p in self.root.rglob("*.json") if p.is_file()):
            kind = path.relative_to(self.root).as_posix()
            for name in ("harness1", "harness2", "harness3", "p1", "p3", "challenger", "incumbent"):
                kind = kind.replace(name, "N")
            kinds[kind.replace("001", "N").replace("002", "N").replace("003", "N")] = path
        self.assertGreater(len(kinds), 25)
        for path in kinds.values():
            original = path.read_bytes()
            for shape in self.shapes(original):
                path.write_bytes(shape)
                scan.forget()
                where = f"{path.relative_to(self.root)} holding {shape[:60]!r}"
                try:
                    found = self.read_all(path)
                except Exception as error:  # noqa: BLE001 -- name the file and the shape.
                    self.fail(f"{where}: {error!r}")
                self.assertEqual(self.marks(found), 0, where)
            path.write_bytes(original)

    def test_a_run_file_of_any_shape_still_gives_an_answer(self):
        self.begin()
        self.whole_round(1)
        good = read(self.run_dir / "run.json")
        config = good["identity"]["config"]

        def with_config(**changes):
            return dict(good, identity={"config": dict(config, **changes)})

        cases = [
            (dict(good, identity=[1]), 9, "complete"),
            (dict(good, identity={"config": [1]}), 9, "complete"),
            (with_config(search=[1]), 9, "complete"),
            (with_config(search={"iterations": "many"}), 9, "complete"),
            (with_config(search={"iterations": True}), 9, "complete"),
            (with_config(search={"iterations": -3}), 9, "complete"),
            (with_config(search={"iterations": 2.5}), 9, "complete"),
            (with_config(search={"iterations": 2, "seed_harness": ["x"]}), 2, "complete"),
            (with_config(search={"iterations": 2, "reevaluate_incumbent": "yes"}), 2, "complete"),
            (with_config(storage=[1]), 2, "complete"),
            (with_config(storage={"memory_dir": ["x"]}), 2, "complete"),
            (dict(good, id={"a": 1}), 2, None),
            (dict(good, id=7), 2, None),
        ]
        for saved, iterations, first in cases:
            with self.subTest(saved=saved):
                write_json(self.run_dir / "run.json", saved)
                scan.forget()
                state = self.state()
                # What the run file does not say comes from the workflow file: 9 rounds, the folder.
                self.assertEqual((state["exists"], state["iterations"]), (True, iterations))
                self.assertEqual(
                    (state["seed_harness"], state["reevaluate_incumbent"]), (None, False)
                )
                if first:
                    self.assertEqual(state["rounds"][0]["state"], first)
                else:  # Without a usable run id nothing in memory can be this run's.
                    self.assertTrue(state["rounds"][0]["missing"])
                names = [value["name"] for value in scan.run_index([self.run_dir]).values()]
                self.assertEqual(names, ["run"] if isinstance(saved["id"], str) else [])

    def test_a_result_cannot_point_the_scanner_outside_the_memory_folder(self):
        self.begin()
        self.whole_round(1)
        candidate = self.whole_round(2, incumbent=1)
        result = read(candidate / "result.json")
        for name in ("../../outside", "/etc", ["harness1"], 7):
            with self.subTest(name=name):
                changed = dict(result, incumbent_harness=name, winner_harness=name)
                write_json(candidate / "result.json", changed)
                state = self.state()
                entry = state["rounds"][1]
                self.assertEqual(
                    (entry["state"], entry["incumbent"], entry["cells"]["incumbent"]),
                    ("complete", None, []),
                )
                self.assertEqual(state["incumbent"], "harness1")  # The last usable winner.

    def test_a_round_result_cannot_name_evaluations_outside_their_place(self):
        """challenger_evaluations and incumbent_evaluations name folders relative to memory. A
        folder that is not where run.py puts such an evaluation is not read."""
        self.begin()
        self.whole_round(1)
        candidate = self.whole_round(2, incumbent=1)
        decoy = self.root / "outside" / "evaluation_harness1_challenger"
        write_json(decoy / "result.json", {"score": 1, "category": "DECOY"})
        other = self.cell(self.memory / "harness2", "harness2", "incumbent", "p1")
        write_json(other / "result.json", {"score": 1, "category": "WRONG HARNESS"})
        result = read(candidate / "result.json")
        for value in (
            "../outside/evaluation_harness1_challenger",
            str(decoy),
            "harness1/../../outside/evaluation_harness1_challenger",
            "harness1/problem_p1/../../../outside/evaluation_harness1_challenger",
            "harness1/problem_p2/evaluation_harness1_challenger",
            self.relative(other),
            ["harness1"],
            None,
        ):
            with self.subTest(value=value):
                maps = {"p1": value, "p2": result["incumbent_evaluations"]["p2"]}
                write_json(candidate / "result.json", dict(result, incumbent_evaluations=maps))
                write_json(
                    candidate / "result.json",
                    dict(read(candidate / "result.json"), challenger_evaluations={"p1": value}),
                )
                entry = self.state()["rounds"][1]
                categories = {c.get("category") for role in entry["cells"].values() for c in role}
                self.assertFalse(categories & {"DECOY", "WRONG HARNESS"}, categories)
                held = entry["cells"]["incumbent"][0]
                own = Path(held["dir"])
                self.assertEqual(
                    (own.parent.parent.name, own.name),
                    ("harness1", "evaluation_harness2_incumbent"),
                )

    def test_one_unreadable_folder_does_not_hide_the_others(self):
        self.build()
        real_cell, real_files, real_evaluation = scan.scan_cell, scan.source_files, scan._evaluation

        def broken_cell(folder, problem, role, harness, *rest):
            if role == "challenger" and harness == "harness2":
                raise RuntimeError("cannot read this round")
            return real_cell(folder, problem, role, harness, *rest)

        def broken_files(directory, *rest):
            if os.path.basename(os.path.dirname(str(directory))) == "harness2":
                raise RuntimeError("cannot read this bundle")
            return real_files(directory, *rest)

        def broken_evaluation(folder, problem):
            if "harness3" in os.path.basename(folder):
                raise RuntimeError("cannot read this evaluation")
            return real_evaluation(folder, problem)

        with mock.patch.object(scan, "scan_cell", broken_cell):
            state = self.state(live=True)
        rounds = state["rounds"]
        self.assertEqual([bool(entry.get("unreadable")) for entry in rounds], [False, True, False])
        self.assertEqual(rounds[1]["reason"], "RuntimeError: cannot read this round")
        # Its verdict is still known from the run's own record, so the run reads on from there.
        self.assertEqual(
            (rounds[1]["state"], rounds[1]["result"]["winner_harness"], rounds[1]["missing"]),
            ("complete", "harness2", False),
        )
        self.assertEqual(rounds[1]["totals"]["challenger"]["solved"], 2)
        self.assertEqual(
            (state["current"]["stage"], state["incumbent"], rounds[0]["scored"]),
            ("evaluate", "harness2", 1),
        )

        with mock.patch.object(scan, "source_files", broken_files):
            harnesses = scan.scan_harnesses(self.memory)
        self.assertEqual([h["name"] for h in harnesses], ["harness1", "harness2", "harness3"])
        self.assertEqual([bool(h.get("unreadable")) for h in harnesses], [False, True, False])
        self.assertEqual(harnesses[1]["reason"], "RuntimeError: cannot read this bundle")
        self.assertEqual(
            (harnesses[1]["evaluations"], harnesses[1]["stats"]["evaluations"]), ([], 0)
        )
        self.assertEqual(harnesses[0]["stats"]["problems"], 2)

        # harness2's evaluation of p3, made in the round of harness3, cannot be read.
        with mock.patch.object(scan, "_evaluation", broken_evaluation):
            second = scan.scan_harnesses(self.memory)[1]
        self.assertEqual((len(second["evaluations"]), second["stats"]["problems"]), (3, 2))
        marked = [bool(e.get("unreadable")) for e in second["evaluations"]]
        self.assertEqual(marked, [False, False, True])
        self.assertIn("cannot read this evaluation", second["evaluations"][2]["reason"])


@needs_runner
class RunnerTests(unittest.TestCase):
    """A whole search by run.py with the offline stand-ins in tests/, read back by the scanner."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-scan-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        scan.forget()
        self.addCleanup(scan.forget)

    def search(self, rounds=2, seed=True, reevaluate=False, verdict="pass", stop_after=None):
        write(self.root / "jobs" / "edges.md", "Prove that a connected graph has n - 1 edges.\n")
        write(self.root / "jobs" / "halting.txt", "Prove that halting is undecidable.\n")
        write(self.root / "jobs" / "README.md", "Not a problem.\n")
        fake = [sys.executable, "-B", str(FAKE)]
        workflow = {
            "workflow": ["sample", "propose", "evaluate", "select"],
            "benchmark": {"path": "jobs"},
            "search": {
                "iterations": rounds,
                "run_dir": "run",
                "seed_harness": str(ROOT / "seeds" / "tcs_prover") if seed else "",
                "reevaluate_incumbent": reevaluate,
                "sandbox": False,
            },
            "storage": {"memory_dir": "memory", "answers_dir": "answers"},
            "proposer": {
                "command": fake,
                "model": "fake-proposer",
                "timeout_seconds": 30,
                "papers_dir": "",
                "web_search": "disabled",
                "network": False,
            },
            "target": {"command": fake, "model": "fake-student", "timeout_seconds": 30},
            "limits": {"max_calls": 14},
            "judge": {
                "command": [sys.executable, "-B", str(FAKE_JUDGE), f"--fake-judge={verdict}"],
                "model": "fake-judge",
                "timeout_seconds": 30,
            },
        }
        path = write(self.root / "workflow.yaml", yaml.safe_dump(workflow))
        config = run.load_config(path)
        with contextlib.redirect_stdout(io.StringIO()):
            run.search(config, stop_after=stop_after)
        self.run_dir, self.memory = (
            Path(config["search"]["run_dir"]),
            Path(config["storage"]["memory_dir"]),
        )
        return config

    def test_a_search_reads_back_as_run_py_recorded_it(self):
        self.search(verdict="fix")
        recorded = read(self.run_dir / "rounds.json")
        state = scan.scan_run(self.run_dir, self.memory, 9, False)
        self.assertEqual((state["iterations"], state["current"]["stage"]), (2, "done"))
        self.assertEqual(state["seed_harness"], str(ROOT / "seeds" / "tcs_prover"))
        first, second = state["rounds"]
        for entry, result in zip(state["rounds"], recorded):
            self.assertEqual((entry["state"], entry["decision"]), ("complete", result["decision"]))
            for role, scores in (
                ("challenger", result["challenger_scores"]),
                ("incumbent", result["incumbent_scores"]),
            ):
                if scores is None:
                    self.assertNotIn(role, entry["totals"])
                    continue
                self.assertEqual(
                    {key: entry["totals"][role][key] for key in scan.SCORES},
                    {key: scores[key] for key in scan.SCORES},
                )
                for cell in entry["cells"][role]:
                    named = result[f"{role}_evaluations"][cell["problem"]]
                    self.assertEqual(Path(cell["dir"]), self.memory / named)
                    self.assertEqual(
                        (cell["state"], cell["category"], cell["judge_runs"]),
                        ("scored", "PASS_WITH_FIX", 1),
                    )
        self.assertEqual((first["seeded"], first["proposals"]), (True, []))
        self.assertEqual(
            (second["seeded"], [p["state"] for p in second["proposals"]]), (False, ["ok"])
        )
        self.assertEqual(
            [cell.get("reused") for cell in second["cells"]["incumbent"]], [True, True]
        )
        # Calls and cost per student, priced at the default prices of the Codex backend.
        newest = second["cells"]["challenger"][0]
        self.assertEqual(list(newest["models"]), ["fake-student"])
        self.assertEqual(newest["models"]["fake-student"]["calls"], 2)
        self.assertAlmostEqual(newest["models"]["fake-student"]["cost_usd"], newest["cost_usd"])
        self.assertGreater(newest["cost_usd"], 0)

        cell = Path(second["cells"]["challenger"][0]["dir"])
        detail = scan.evaluation_detail(cell, scan.judge_folder(self.run_dir, cell))
        review = detail["judges"][0]
        self.assertEqual(
            (review["result"]["category"], [a["state"] for a in review["attempts"]]),
            ("PASS_WITH_FIX", ["ok"]),
        )
        self.assertTrue(detail["fixed_proof"].startswith(detail["solution"].strip()))
        solver = detail["solvers"][0]
        self.assertEqual(
            ([c["name"] for c in solver["calls"]], solver["result"]["status"]),
            (["call-001", "call-002"], "ok"),
        )
        self.assertIn("problem.md", [item["name"] for item in solver["work"]])
        judges = Path(scan.judge_folder(self.run_dir, cell))
        self.assertEqual(Path(detail["result"]["judge_dir"]).parent, judges)

        harnesses = scan.scan_harnesses(self.memory)
        self.assertEqual(
            [(h["origin"], h["iteration"]) for h in harnesses], [("seeded", 1), ("proposed", 2)]
        )
        self.assertEqual([h["stats"]["solved"] for h in harnesses], [2, 2])
        detail = scan.harness_detail(
            self.memory, "harness2", run_id=state["id"], run_dir=self.run_dir
        )
        self.assertIn("Generated before the proposal of harness2", detail["memory_index"]["text"])
        self.assertEqual(detail["decision"], recorded[1]["decision"])

    def test_a_paused_run_reads_back_as_paused_and_continues(self):
        """`run.py search --stop-after 1`, then `--resume`: what /api/state's run.paused shows."""
        config = self.search(rounds=3, stop_after=1)
        state = scan.scan_run(self.run_dir, self.memory, 9, False)
        record = read(self.run_dir / "paused.json")
        self.assertEqual(
            state["paused"],
            {
                key: record[key]
                for key in ("after_round", "next_round", "iterations", "at", "reason")
            },
        )
        self.assertEqual((state["paused"]["after_round"], state["paused"]["next_round"]), (1, 2))
        # The number of rounds and the proposer are the run's own (run.json soft), not the YAML's 9.
        self.assertEqual(
            (state["iterations"], state["current"]),
            (3, {"round": 2, "stage": "sample", "seeded": False}),
        )
        self.assertEqual(state["completed_rounds"], 1)
        self.assertEqual(state["config"]["proposer"]["model"], "fake-proposer")
        self.assertEqual(state["config"]["search"]["iterations"], 3)
        self.assertNotIn("proposer", read(self.run_dir / "run.json")["identity"]["config"])
        self.assertIsNone(state["stop_after"])  # The pause has happened: nothing is pending.
        self.assertEqual(state["lock_pid"], os.getpid())  # run.search ran in this process.
        self.assertEqual(state["best"]["harness"], "harness1")
        # A pause asked for and not reached yet is in run.json until it happens.
        with contextlib.redirect_stdout(io.StringIO()):
            run.search(config, resume=True, stop_after=2)
        state = scan.scan_run(self.run_dir, self.memory, 9, False)
        self.assertEqual((state["paused"]["after_round"], state["completed_rounds"]), (2, 2))
        with contextlib.redirect_stdout(io.StringIO()):
            run.search(config, resume=True)
        state = scan.scan_run(self.run_dir, self.memory, 9, False)
        self.assertEqual((state["paused"], state["current"]["stage"]), (None, "done"))

    def test_with_reevaluate_incumbent_nothing_is_reused(self):
        self.search(seed=False, reevaluate=True)
        second = scan.scan_run(self.run_dir, self.memory, 9, False)["rounds"][1]
        held = second["cells"]["incumbent"]
        self.assertEqual(
            [Path(cell["dir"]).name for cell in held], ["evaluation_harness2_incumbent"] * 2
        )
        self.assertFalse(any(cell.get("reused") for cell in held))
        self.assertEqual(second["reused"], 0)


if __name__ == "__main__":
    unittest.main()
