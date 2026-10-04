"""Selection: solved first, then cost, then time; incumbent reuse; the round's result.json."""

import unittest
from unittest.mock import patch

import test_baseline
from test_baseline import review

import run
import runtime


def scores(solved, cost_solved=1.0, seconds_solved=100.0, cost=None, seconds=None, problems=5):
    return {
        "problems": problems,
        "solved": solved,
        "cost_usd_solved": cost_solved,
        "seconds_solved": seconds_solved,
        "cost_usd": cost_solved if cost is None else cost,
        "seconds": seconds_solved if seconds is None else seconds,
    }


def solver(costs):
    """run_harness stand-in: costs maps a harness name to {problem statement: (cost, seconds)}."""

    def run_harness(source, problem, students, limits, directory, **options):
        name = source.parent.parent.name
        cost, seconds = costs.get(name, {}).get(problem, (1.0, 10.0))
        directory.mkdir(parents=True, exist_ok=True)
        (directory / "proof.md").write_text(f"{name}: proof of {problem}")
        result = {
            "status": "ok",
            "calls": 1,
            "seconds": seconds,
            "usage": {students[0]["model"]: {"calls": 1, "cost_usd": cost}},
            "cost_usd": cost,
            "sandbox": "none",
        }
        runtime.write_json(directory / "result.json", result)
        return result

    return run_harness


class SelectTests(unittest.TestCase):
    def test_first_valid_harness(self):
        decision = run.select(scores(0), None)
        self.assertEqual((decision["winner"], decision["rule"]), ("challenger", "first"))
        self.assertIn("solved 0 of 5", decision["reason"])

    def test_more_solved_wins_whatever_it_costs(self):
        decision = run.select(scores(3, cost_solved=50.0, seconds_solved=900.0), scores(2))
        self.assertEqual((decision["winner"], decision["rule"]), ("challenger", "solved"))
        self.assertIn("solved 3 of 5 problems and the incumbent 2", decision["reason"])
        decision = run.select(scores(1, cost_solved=0.01), scores(2))
        self.assertEqual((decision["winner"], decision["rule"]), ("incumbent", "solved"))

    def test_cost_beyond_the_margin_decides(self):
        decision = run.select(scores(2, cost_solved=0.85), scores(2, cost_solved=1.0))
        self.assertEqual((decision["winner"], decision["rule"]), ("challenger", "cost"))
        self.assertIn("$0.85", decision["reason"])
        self.assertIn("$1 ", decision["reason"])
        self.assertIn("more than 10% lower", decision["reason"])
        decision = run.select(scores(2, cost_solved=1.2), scores(2, cost_solved=1.0))
        self.assertEqual((decision["winner"], decision["rule"]), ("incumbent", "cost"))
        # Within the margin, cost decides nothing: a slower challenger does not win on 5% less.
        decision = run.select(
            scores(2, cost_solved=0.95, seconds_solved=120), scores(2, cost_solved=1.0)
        )
        self.assertEqual((decision["winner"], decision["rule"]), ("incumbent", "time"))
        decision = run.select(
            scores(2, cost_solved=0.95), scores(2, cost_solved=1.0), cost_margin=0.01
        )
        self.assertEqual((decision["winner"], decision["rule"]), ("challenger", "cost"))

    def test_time_beyond_the_margin_decides_when_cost_is_within_its_margin(self):
        decision = run.select(
            scores(2, cost_solved=1.05, seconds_solved=80), scores(2, cost_solved=1.0)
        )
        self.assertEqual((decision["winner"], decision["rule"]), ("challenger", "time"))
        self.assertIn("80.0 s", decision["reason"])
        decision = run.select(scores(2, seconds_solved=95), scores(2, seconds_solved=100))
        self.assertEqual((decision["winner"], decision["rule"]), ("incumbent", "tie"))
        decision = run.select(
            scores(2, seconds_solved=95), scores(2, seconds_solved=100), time_margin=0.02
        )
        self.assertEqual((decision["winner"], decision["rule"]), ("challenger", "time"))

    def test_tie_keeps_the_incumbent(self):
        decision = run.select(scores(4), scores(4))
        self.assertEqual((decision["winner"], decision["rule"]), ("incumbent", "tie"))
        self.assertIn("within the 10% cost and 10% time margins", decision["reason"])
        zero = run.select(scores(2, 0, 0), scores(2, 0, 0))
        self.assertEqual((zero["winner"], zero["rule"]), ("incumbent", "tie"))
        free = run.select(scores(2, 0, 100), scores(2, 0.5, 100))
        self.assertEqual((free["winner"], free["rule"]), ("challenger", "cost"))

    def test_both_solving_nothing_keeps_the_incumbent_however_cheap(self):
        decision = run.select(scores(0, cost_solved=0, cost=0.01, seconds=1), scores(0, cost=9))
        self.assertEqual((decision["winner"], decision["rule"]), ("incumbent", "tie"))
        self.assertIn("solves nothing", decision["reason"])
        decision = run.select(scores(0, cost=0.01), scores(0, cost=9), cost_scope="all")
        self.assertEqual(decision["winner"], "incumbent")

    def test_cost_scope_all_compares_every_problem(self):
        # Cheaper on what it solved, dearer on the problems it failed.
        challenger = scores(2, cost_solved=0.5, seconds_solved=50, cost=5.0, seconds=500)
        incumbent = scores(2, cost_solved=1.0, seconds_solved=100, cost=1.5, seconds=150)
        solved = run.select(challenger, incumbent)
        self.assertEqual((solved["winner"], solved["rule"]), ("challenger", "cost"))
        self.assertIn("on the problems each solved", solved["reason"])
        everything = run.select(challenger, incumbent, cost_scope="all")
        self.assertEqual((everything["winner"], everything["rule"]), ("incumbent", "cost"))
        self.assertIn("on all problems", everything["reason"])

    def test_summary_counts_and_sums(self):
        records = [
            {"score": 1, "category": "PASS", "calls": 2, "cost_usd": 1.0, "seconds": 10},
            {"score": 1, "category": "PASS_WITH_FIX", "calls": 4, "cost_usd": 2.0, "seconds": 20},
            {"score": 0, "category": "REJECT", "calls": 6, "cost_usd": 4.0, "seconds": 40},
            {"score": 0, "category": "HARNESS_FAILURE", "calls": 0, "cost_usd": 0, "seconds": 5},
        ]
        self.assertEqual(
            run.summarize(records),
            {
                "problems": 4,
                "solved": 2,
                "pass": 1,
                "pass_with_fix": 1,
                "reject": 1,
                "harness_failures": 1,
                "mean_score": 0.5,
                "cost_usd": 7.0,
                "seconds": 75,
                "cost_usd_solved": 3.0,
                "seconds_solved": 30,
                "calls": 12,
                "mean_calls": 3.0,
            },
        )


class RoundTests(unittest.TestCase):
    setUp = test_baseline.BaselineTests.setUp
    file = test_baseline.BaselineTests.file
    config = test_baseline.BaselineTests.config
    candidate = test_baseline.BaselineTests.candidate
    search = test_baseline.BaselineTests.search

    def run_search(self, config, costs=None, verdicts=None):
        with (
            patch.object(run, "run_harness", side_effect=solver(costs or {})) as solving,
            patch.object(
                run,
                "judge_proof",
                **({"side_effect": verdicts} if verdicts else {"return_value": review(1)}),
            ),
        ):
            self.search(config)
        return [(call.args[0].parent.parent.name, call.args[1]) for call in solving.call_args_list]

    def rounds(self):
        return runtime.read_json(self.root / "run" / "rounds.json")

    def test_incumbent_is_not_evaluated_again_on_problems_it_already_ran(self):
        config = self.config()
        config["search"]["iterations"] = 3
        calls = self.run_search(config)
        self.assertEqual(
            calls,
            [(f"harness{n}", f"Problem {p}") for n in (1, 2, 3) for p in ("A", "B")],
        )
        rounds = self.rounds()
        self.assertEqual([r["winner"] for r in rounds], [1, 1, 1])
        for result in rounds[1:]:
            self.assertEqual(
                result["incumbent_evaluations"],
                {
                    "a": "harness1/problem_a/evaluation_harness1_challenger",
                    "b": "harness1/problem_b/evaluation_harness1_challenger",
                },
            )
            self.assertEqual(result["incumbent_scores"]["solved"], 2)
        self.assertEqual(
            list(self.root.glob("memory/harness1/problem_*/evaluation_*_incumbent")), []
        )

    def test_reevaluate_incumbent_runs_it_again(self):
        config = self.config()
        config["search"].update(iterations=3, reevaluate_incumbent=True)
        calls = self.run_search(config)
        self.assertEqual(
            calls,
            [("harness1", "Problem A"), ("harness1", "Problem B")]
            + [
                (name, f"Problem {p}")
                for n in (2, 3)
                for name in (f"harness{n}", "harness1")
                for p in ("A", "B")
            ],
        )
        rounds = self.rounds()
        self.assertEqual(
            rounds[2]["incumbent_evaluations"]["b"],
            "harness1/problem_b/evaluation_harness3_incumbent",
        )

    def test_incumbent_runs_only_on_problems_it_has_not_seen(self):
        config = self.config()
        config["search"]["iterations"] = 3
        config["benchmark"]["batch_size"] = 1
        batches = {1: "a", 2: "b", 3: "a"}

        def draw(problems, settings, iteration):
            return [p for p in problems if p["id"] == batches[iteration]]

        with patch.object(run, "sample_batch", side_effect=draw):
            calls = self.run_search(config)
        self.assertEqual(
            calls,
            [
                ("harness1", "Problem A"),
                ("harness2", "Problem B"),
                ("harness1", "Problem B"),
                ("harness3", "Problem A"),
            ],
        )
        rounds = self.rounds()
        self.assertEqual(
            rounds[1]["incumbent_evaluations"],
            {"b": "harness1/problem_b/evaluation_harness2_incumbent"},
        )
        self.assertEqual(
            rounds[2]["incumbent_evaluations"],
            {"a": "harness1/problem_a/evaluation_harness1_challenger"},
        )

    def test_cheaper_challenger_wins_on_cost_and_faster_one_on_time(self):
        for name, challenger, rule in (
            ("cost", {"Problem A": (0.4, 10.0), "Problem B": (0.4, 10.0)}, "cost"),
            ("time", {"Problem A": (0.95, 4.0), "Problem B": (0.95, 4.0)}, "time"),
            ("tie", {"Problem A": (0.95, 9.5), "Problem B": (0.95, 9.5)}, "tie"),
        ):
            with self.subTest(case=name):
                self.setUp()
                config = self.config()
                self.run_search(config, {"harness2": challenger})
                decision = self.rounds()[1]["decision"]
                self.assertEqual(decision["rule"], rule)
                self.assertEqual(decision["winner"], "incumbent" if rule == "tie" else "challenger")
                best = runtime.read_json(self.root / "run" / "best" / "manifest.json")
                self.assertEqual(best["harness"], "harness1" if rule == "tie" else "harness2")

    def test_cost_scope_decides_which_problems_count(self):
        # harness2 solves only a, cheaply; its failed run on b is expensive.
        costs = {"harness2": {"Problem A": (0.2, 5.0), "Problem B": (9.0, 90.0)}}
        verdicts = [review(1), review(0), review(1), review(0)]
        for scope, winner in (("solved", 2), ("all", 1)):
            with self.subTest(cost_scope=scope):
                self.setUp()
                config = self.config()
                config["search"]["cost_scope"] = scope
                self.run_search(config, costs, list(verdicts))
                second = self.rounds()[1]
                self.assertEqual((second["winner"], second["decision"]["rule"]), (winner, "cost"))
                self.assertEqual(second["challenger_scores"]["cost_usd_solved"], 0.2)
                self.assertEqual(second["challenger_scores"]["cost_usd"], 9.2)

    def test_round_result_fields(self):
        config = self.config()
        config["search"]["iterations"] = 3
        propose = run.codex_call

        def invalid_second(model, prompt, directory, workspace, **options):
            response = propose(model, prompt, directory, workspace, **options)
            if directory.parent.name == "harness2":
                (workspace / "src" / "harness.py").write_text("this is not Python !!!")
            return response

        with patch.object(run, "codex_call", side_effect=invalid_second):
            self.run_search(config)
        first, second, third = self.rounds()
        self.assertEqual(
            list(first),
            [
                "iteration",
                "harness",
                "seeded",
                "status",
                "incumbent",
                "winner",
                "incumbent_harness",
                "winner_harness",
                "challenger_scores",
                "incumbent_scores",
                "mean_difference",
                "decision",
                "challenger_evaluations",
                "incumbent_evaluations",
            ],
        )
        self.assertEqual(
            (first["iteration"], first["harness"], first["status"], first["seeded"]),
            (1, "harness1", "complete", False),
        )
        self.assertEqual((first["incumbent"], first["incumbent_harness"]), (None, None))
        self.assertEqual((first["winner"], first["winner_harness"]), (1, "harness1"))
        self.assertIsNone(first["incumbent_scores"])
        self.assertIsNone(first["mean_difference"])
        self.assertEqual(set(first["decision"]), {"winner", "rule", "reason"})
        self.assertEqual(first["incumbent_evaluations"], {})
        self.assertEqual(
            first["challenger_evaluations"],
            {
                "a": "harness1/problem_a/evaluation_harness1_challenger",
                "b": "harness1/problem_b/evaluation_harness1_challenger",
            },
        )
        self.assertEqual(
            set(first["challenger_scores"]),
            {
                "problems",
                "solved",
                "pass",
                "pass_with_fix",
                "reject",
                "harness_failures",
                "mean_score",
                "cost_usd",
                "seconds",
                "cost_usd_solved",
                "seconds_solved",
                "calls",
                "mean_calls",
            },
        )
        self.assertEqual(second["status"], "invalid")
        self.assertEqual(
            list(second),
            [
                "iteration",
                "harness",
                "seeded",
                "status",
                "error",
                "incumbent",
                "winner",
                "incumbent_harness",
                "winner_harness",
                "decision",
                "challenger_evaluations",
                "incumbent_evaluations",
            ],
        )
        self.assertIsNone(second["decision"])
        self.assertEqual((second["winner"], second["winner_harness"]), (1, "harness1"))
        self.assertEqual(third["mean_difference"], 0)
        self.assertEqual(third["decision"]["rule"], "tie")
        for path in third["incumbent_evaluations"].values():
            self.assertTrue((self.root / "memory" / path / "result.json").is_file())
        self.assertEqual(
            runtime.read_json(self.candidate(3) / "result.json"), third
        )  # rounds.json mirrors each harness's result.json.


if __name__ == "__main__":
    unittest.main()
