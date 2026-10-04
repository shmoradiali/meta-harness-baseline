"""The problem set: a jobs/ folder (one file per problem) or a CSV/JSONL file; the round's batch."""

import contextlib
import io
import os
import unittest
from unittest.mock import patch

import test_baseline
from test_baseline import review

import run
import runtime
import storage


class ProblemSetTests(unittest.TestCase):
    setUp = test_baseline.BaselineTests.setUp
    file = test_baseline.BaselineTests.file
    config = test_baseline.BaselineTests.config
    candidate = test_baseline.BaselineTests.candidate

    def folder(self, files, name="jobs"):
        for file_name, text in files.items():
            self.file(f"{name}/{file_name}", text)
        return {"path": str(self.root / name), "batch_size": 0, "seed": 42}

    def test_folder_problems_by_file_stem_in_id_order(self):
        settings = self.folder(
            {
                "p2.md": "Second problem\n",
                "p1.txt": "﻿First problem",
                "lower-bound.tex": "\\begin{theorem}x\\end{theorem}",
                "UPPER.MD": "Upper-case suffix",
            }
        )
        problems = run.load_problems(settings)
        self.assertEqual(
            problems,
            [
                {"id": "UPPER", "problem_statement": "Upper-case suffix", "source": "UPPER.MD"},
                {
                    "id": "lower-bound",
                    "problem_statement": "\\begin{theorem}x\\end{theorem}",
                    "source": "lower-bound.tex",
                },
                # A byte-order mark is not part of the statement.
                {"id": "p1", "problem_statement": "First problem", "source": "p1.txt"},
                {"id": "p2", "problem_statement": "Second problem\n", "source": "p2.md"},
            ],
        )

    def test_readme_hidden_underscore_other_suffixes_and_subfolders_are_skipped(self):
        settings = self.folder(
            {
                "README.md": "How to add problems",
                "readme.txt": "Also a readme",
                ".hidden.md": "Hidden",
                "_parked.md": "Parked problem",
                "notes.pdf": "Not a problem file",
                "data.json": "{}",
                "sub/inner.md": "Not recursive",
                "real.md": "The only problem",
            }
        )
        problems = run.load_problems(settings)
        self.assertEqual([p["id"] for p in problems], ["real"])
        self.assertEqual(
            set(run.benchmark_hash(settings["path"])), {"real.md"}
        )  # Only problem files count.

    def test_editor_and_system_leftovers_are_not_problems(self):
        settings = self.folder(
            {
                "p1": "A problem",
                "p1~": "An editor backup",
                "#p1#": "An Emacs autosave",
                "Icon\r": "",  # macOS's folder icon file
                "tab\tname": "A control character",
            }
        )
        self.assertEqual([p["id"] for p in run.load_problems(settings)], ["p1"])
        self.assertEqual(set(run.benchmark_hash(settings["path"])), {"p1"})
        for name in ("p1~", "#p1#", "Icon\r", "x\x7f"):
            self.assertIsNone(run.problem_id(name), repr(name))
        self.assertEqual(run.problem_id("p#1"), "p#1")

    def test_same_stem_empty_file_and_case_collision_are_errors(self):
        cases = (
            ({"a.md": "One", "a.txt": "Two"}, "Two problem files have the id 'a'"),
            ({"a.md": "One", "b.md": " \n\t"}, r"Empty problem statement: b \(b.md\)"),
            ({"Graph.md": "One", "graph.txt": "Two"}, "collide on a case-insensitive filesystem"),
            (
                {"README.md": "Only a readme"},
                r"No problems found .*add one file per problem \(.md, .txt, .tex or no extension",
            ),
        )
        for index, (files, message) in enumerate(cases):
            with self.subTest(files=sorted(files)):
                settings = self.folder(files, name=f"jobs{index}")
                with self.assertRaisesRegex(ValueError, message):
                    run.load_problems(settings)

    def test_files_without_an_extension_are_problems(self):
        # The user's layout: ids that start with digits and contain underscores, no extension.
        settings = self.folder(
            {
                "01_det_par_reach": "Deterministic parallel reachability\n",
                "04_stream_MCF_lower": "\ufeffA streaming lower bound",
                "p2.md": "A Markdown problem",
                "README": "How to add problems (no extension)",
                "Readme.TXT": "Also a readme",
                "readme.tex": "And this one",
                "_parked": "Parked problem",
                ".hidden": "Hidden",
                "p1.v2": "Another extension: not a problem",
                "p.pdf": "Not a problem file",
                "sub/inner": "Not recursive",
            }
        )
        (self.root / "jobs" / "emptydir").mkdir()  # A folder without a dot is still skipped.
        problems = run.load_problems(settings)
        self.assertEqual(
            problems,
            [
                {
                    "id": "01_det_par_reach",
                    "problem_statement": "Deterministic parallel reachability\n",
                    "source": "01_det_par_reach",
                },
                {
                    "id": "04_stream_MCF_lower",
                    "problem_statement": "A streaming lower bound",
                    "source": "04_stream_MCF_lower",
                },
                {"id": "p2", "problem_statement": "A Markdown problem", "source": "p2.md"},
            ],
        )
        self.assertEqual(
            list(run.problem_files(settings["path"])),
            ["01_det_par_reach", "04_stream_MCF_lower", "p2"],
        )
        self.assertEqual(
            set(run.benchmark_hash(settings["path"])),
            {"01_det_par_reach", "04_stream_MCF_lower", "p2.md"},
        )
        for name, identifier in (
            ("p1", "p1"),
            ("p1.md", "p1"),
            ("p1.TeX", "p1"),
            ("a.b.txt", "a.b"),
            ("p1.v2", None),
            ("p1.", None),
            ("README", None),
            ("readme", None),
            ("ReadMe.md", None),
            ("_p1", None),
            (".p1", None),
        ):
            with self.subTest(name=name):
                self.assertEqual(run.problem_id(name), identifier)

    def test_extensionless_duplicates_links_and_non_text_are_errors(self):
        cases = (
            ({"p1": "One", "p1.md": "Two"}, "Two problem files have the id 'p1': p1 and p1.md"),
            ({"Graph": "One", "graph.md": "Two"}, "collide on a case-insensitive filesystem"),
            ({"p1": " \n"}, r"Empty problem statement: p1 \(p1\)"),
        )
        for index, (files, message) in enumerate(cases):
            with self.subTest(files=sorted(files)):
                settings = self.folder(files, name=f"dup{index}")
                with self.assertRaisesRegex(ValueError, message):
                    run.load_problems(settings)
        settings = self.folder({"ok": "Fine"}, name="binary")
        (self.root / "binary" / "blob").write_bytes(b"\x89PNG\r\n\x1a\n\xff\xfe\x00")
        with self.assertRaisesRegex(ValueError, "Problem file is not UTF-8 text: blob"):
            run.load_problems(settings)
        settings = self.folder({"ok": "Fine"}, name="nul")
        (self.root / "nul" / "zeros").write_bytes(b"text\x00more")
        with self.assertRaisesRegex(ValueError, "Problem file is not text .*: zeros"):
            run.load_problems(settings)
        settings = self.folder({"real": "Real"}, name="links")
        os.symlink(self.file("elsewhere/problem", "Linked"), self.root / "links" / "linked")
        with self.assertRaisesRegex(ValueError, "Links are not supported"):
            run.load_problems(settings)
        settings = self.folder({"real": "Real"}, name="dirlinks")
        os.symlink(self.root / "elsewhere", self.root / "dirlinks" / "folder")
        with self.assertRaisesRegex(ValueError, "Links are not supported"):
            run.problem_files(settings["path"])

    def test_links_unset_and_missing_paths(self):
        target = self.file("elsewhere/problem.md", "Linked")
        settings = self.folder({"real.md": "Real"})
        os.symlink(target, self.root / "jobs" / "linked.md")
        with self.assertRaisesRegex(ValueError, "Links are not supported"):
            run.load_problems(settings)
        with self.assertRaisesRegex(ValueError, "Set benchmark.path"):
            run.load_problems({**settings, "path": ""})
        with self.assertRaisesRegex(ValueError, "not found"):
            run.load_problems({**settings, "path": str(self.root / "missing")})
        with self.assertRaisesRegex(ValueError, "folder of problem files, or a CSV or JSONL"):
            run.load_problems({**settings, "path": str(self.file("problems.yaml", "x"))})

    def test_csv_and_jsonl_still_work(self):
        config = self.config()["benchmark"]
        self.assertEqual(
            run.load_problems(config),
            [
                {"id": "a", "problem_statement": "Problem A"},
                {"id": "b", "problem_statement": "Problem B"},
            ],
        )
        config["path"] = str(self.file("p.jsonl", '{"id":7,"problem_statement":"P"}\n\n'))
        self.assertEqual(run.load_problems(config), [{"id": "7", "problem_statement": "P"}])
        config.update(
            path=str(self.file("custom.csv", "name,text,source\nx,Statement X,ignored\n")),
            id_column="name",
            problem_column="text",
        )
        self.assertEqual(
            run.load_problems(config), [{"id": "x", "problem_statement": "Statement X"}]
        )
        config.update(id_column="id", problem_column="problem_statement")
        for text in ("id,problem_statement\na,P\na,Q\n", "id,problem_statement\na,\n"):
            config["path"] = str(self.file("bad.csv", text))
            with self.subTest(text=text), self.assertRaises(ValueError):
                run.load_problems(config)

    def test_batch_size_zero_is_the_whole_set_in_id_order_every_round(self):
        settings = self.folder({"c.md": "C", "a.md": "A", "b.md": "B"})
        problems = run.load_problems(settings)
        for iteration in (1, 2, 7):
            self.assertEqual(
                [p["id"] for p in run.sample_batch(problems, settings, iteration)], ["a", "b", "c"]
            )
        csv = self.config()["benchmark"]
        csv["path"] = str(self.file("unordered.csv", "id,problem_statement\nz,Z\ny,Y\n"))
        self.assertEqual(
            [p["id"] for p in run.sample_batch(run.load_problems(csv), csv, 3)], ["y", "z"]
        )

    def test_fresh_sampling_is_repeatable_and_unique_within_each_batch(self):
        config = self.config()["benchmark"]
        config["path"] = str(
            self.file(
                "many.csv",
                "id,problem_statement\n" + "".join(f"{i},Problem {i}\n" for i in range(20)),
            )
        )
        config["batch_size"] = 4
        problems = run.load_problems(config)
        first = run.sample_batch(problems, config, 1)
        self.assertEqual(first, run.sample_batch(problems, config, 1))
        self.assertEqual(len({p["id"] for p in first}), 4)
        self.assertNotEqual(first, run.sample_batch(problems, config, 2))
        self.assertNotEqual(first, run.sample_batch(problems, {**config, "seed": 43}, 1))
        config["batch_size"] = 21
        with self.assertRaisesRegex(ValueError, "exceeds"):
            run.load_problems(config)

    def test_search_on_a_jobs_folder_evaluates_every_problem_every_round(self):
        config = self.config()
        config["benchmark"]["path"] = str(self.root / "jobs")
        self.folder({"README.md": "ignored", "q2.md": "Problem Q2", "q1.md": "Problem Q1"})
        with (
            patch.object(run, "judge_proof", return_value=review(1)),
            contextlib.redirect_stdout(io.StringIO()) as output,
        ):
            run.search(config)
        self.assertIn("Problem set: 2 problems; whole set each round", output.getvalue())
        expected = [
            {"id": "q1", "problem_statement": "Problem Q1", "source": "q1.md"},
            {"id": "q2", "problem_statement": "Problem Q2", "source": "q2.md"},
        ]
        for iteration in (1, 2):
            self.assertEqual(runtime.read_json(self.candidate(iteration) / "batch.json"), expected)
        workspace = self.root / "run" / "workspace"
        self.assertEqual(runtime.read_json(workspace / "current_batch.json"), expected)
        identity = runtime.read_json(self.root / "run" / "run.json")["identity"]
        self.assertEqual(set(identity["benchmark_sha256"]), {"q1.md", "q2.md"})
        # The README is not part of the set: editing it does not block resume; a problem does.
        self.file("jobs/README.md", "edited")
        with patch.object(run, "judge_proof", return_value=review(1)):
            test_baseline.BaselineTests.search(self, config, resume=True)
        self.file("jobs/q3.md", "Problem Q3")
        with self.assertRaisesRegex(
            ValueError, "Resume requires unchanged problem set: problem set: q3.md was added"
        ):
            test_baseline.BaselineTests.search(self, config, resume=True)

    def test_search_on_the_users_layout_extensionless_problems_and_tex_answers(self):
        config = self.config()
        config["search"]["iterations"] = 1
        config["benchmark"]["path"] = str(self.root / "jobs")
        ids = ["01_det_par_reach", "02_steiner_lower", "03_dirmincut"]
        self.folder({identifier: f"Statement of {identifier}\n" for identifier in ids})
        self.file("jobs/README.md", "ignored")
        self.file("answers/01_det_par_reach.tex", "\\begin{proof}...\\end{proof}")
        self.file("answers/02_steiner_lower.txt", "A text answer")
        self.file("answers/03_dirmincut", "An answer without an extension")
        with (
            patch.object(run, "judge_proof", return_value=review(1)),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            run.search(config)
        batch = runtime.read_json(self.candidate(1) / "batch.json")
        self.assertEqual([(p["id"], p["source"]) for p in batch], [(i, i) for i in ids])
        for identifier in ids:
            folder = self.candidate(1) / f"problem_{identifier}"
            result = runtime.read_json(folder / "evaluation_harness1_challenger" / "result.json")
            self.assertEqual(result["id"], identifier)
            self.assertEqual(
                (folder / "evaluation_harness1_challenger" / "problem.md").read_text(),
                f"Statement of {identifier}\n",
            )
        identity = runtime.read_json(self.root / "run" / "run.json")["identity"]
        self.assertEqual(set(identity["benchmark_sha256"]), set(ids))
        index = storage.memory_index(
            config, run_id="x", current="harness2", incumbent=None, problems=batch
        )
        self.assertEqual(
            [problem["answers"] for problem in index["problems"]],
            [["01_det_par_reach.tex"], ["02_steiner_lower.txt"], ["03_dirmincut"]],
        )


if __name__ == "__main__":
    unittest.main()
