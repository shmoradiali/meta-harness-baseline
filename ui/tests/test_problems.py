"""Offline tests for the Problems page: ui/problems.py and its endpoints in ui/server.py.

    python -m unittest discover -s ui/tests -p test_problems.py -v

The listing must say what run.py says about the same folder, so the comparison tests ask run.py
itself (they need the runner's Python, 3.11+). Every write goes to a temporary folder.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
sys.path.insert(0, str(ROOT))
sys.path.append(str(UI))

from test_server import ServerCase, write

import problems
import server

try:
    import run
    import storage
except Exception:  # noqa: BLE001 -- an interpreter older than run.py supports.
    run = storage = None

needs_runner = unittest.skipUnless(run, "needs the Python that can import run.py (3.11+)")
WORKFLOW = (
    "workflow: [sample, propose, evaluate, select]\n"
    "benchmark: {path: jobs}\n"
    "search: {iterations: 1, run_dir: run}\n"
    "storage: {memory_dir: memory, answers_dir: answers}\n"
)


def case_insensitive(folder):
    probe = Path(folder) / "CaSe-probe"
    probe.mkdir()
    try:
        return (Path(folder) / "case-PROBE").exists()
    finally:
        probe.rmdir()


@needs_runner
class SameAsRunPyTests(unittest.TestCase):
    """The listing and run.problem_files/load_problems/storage.answer_files on the same folders."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-problems-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.jobs = self.root / "jobs"
        self.answers = self.root / "answers"
        self.jobs.mkdir()
        self.answers.mkdir()

    def runs(self, path, batch=0, id_column="id", problem_column="problem_statement"):
        config = {
            "path": str(path),
            "id_column": id_column,
            "problem_column": problem_column,
            "batch_size": batch,
        }
        return run.load_problems(config)

    def test_a_valid_folder_lists_exactly_what_run_py_loads(self):
        write(self.jobs / "p1.md", "Prove that 1 + 1 = 2.\n")
        write(self.jobs / "graph-cut.tex", "\\textbf{Claim.} Every cut...\n")
        write(self.jobs / "P3.TXT", "upper-case suffix\n")
        (self.jobs / "bom.md").write_bytes("﻿# Title\n\nWith a byte order mark.".encode())
        for name in ("README.md", "readme.v2.md", "_parked.md", ".hidden.md", "notes.pdf"):
            write(self.jobs / name, "not a problem")
        write(self.jobs / "sub" / "p9.md", "subfolders are not read")
        (self.jobs / "folder.md").mkdir()
        write(self.answers / "p1.md", "answer")
        write(self.answers / "p1" / "proof.md", "more")
        write(self.answers / "p1" / ".hidden", "skipped")
        write(self.answers / storage.problem_folder("graph-cut") / "old.md", "legacy")
        write(self.answers / "P3.pdf", "binary answer")
        found = problems.listing(str(self.jobs), answers=str(self.answers))
        self.assertEqual((found["mode"], found["error"], found["errors"]), ("folder", "", []))
        expected = self.runs(self.jobs)
        self.assertEqual(
            [(row["id"], row["statement"], row["file"]) for row in found["problems"]],
            [(p["id"], p["problem_statement"], p["source"]) for p in expected],
        )
        self.assertEqual(
            {row["id"]: Path(row["path"]) for row in found["problems"]},
            dict(run.problem_files(self.jobs)),
        )
        for row in found["problems"]:
            self.assertEqual(row["answers"], storage.answer_files(self.answers, row["id"]))
        self.assertEqual(
            sorted(entry["name"] for entry in found["ignored"]),
            sorted(
                ["README.md", "readme.v2.md", "_parked.md", ".hidden.md", "notes.pdf", "sub"]
                + ["folder.md"]
            ),
        )
        self.assertEqual(found["readme"]["name"], "README.md")
        self.assertEqual(
            next(row for row in found["problems"] if row["id"] == "bom")["first_line"], "Title"
        )

    def test_every_refusal_is_reported_in_run_py_s_own_words(self):
        def link(folder):
            write(self.root / "outside.md", "elsewhere")
            os.symlink(self.root / "outside.md", folder / "linked.md")

        cases = {
            "empty folder": lambda folder: None,
            "only ignored files": lambda folder: write(folder / "_p.md", "parked"),
            "two files, one id": lambda folder: (
                write(folder / "p1.md", "a"),
                write(folder / "p1.txt", "b"),
            ),
            "empty statement": lambda folder: write(folder / "p1.md", " \n\t\n"),
            "ids that differ in case": lambda folder: (
                write(folder / "Cut.md", "a"),
                write(folder / "cut.tex", "b"),
            ),
            "not UTF-8": lambda folder: (folder / "p1.md").write_bytes(b"caf\xe9"),
            "a link": link,
        }
        for name, make in cases.items():
            with self.subTest(case=name):
                folder = self.root / name.replace(" ", "-").replace(",", "")
                folder.mkdir()
                make(folder)
                with self.assertRaises((ValueError, TypeError)) as raised:
                    self.runs(folder)
                found = problems.listing(str(folder), answers=str(self.answers))
                self.assertEqual(found["error"], str(raised.exception))
        if case_insensitive(self.root):
            return
        folder = self.root / "case-sensitive"
        folder.mkdir()
        write(folder / "P1.md", "a")
        write(folder / "p1.md", "b")
        with self.assertRaises(ValueError) as raised:
            self.runs(folder)
        self.assertEqual(problems.listing(str(folder))["error"], str(raised.exception))

    def test_every_problem_with_a_flaw_is_marked_not_only_the_first(self):
        write(self.jobs / "a.md", "")
        write(self.jobs / "b.md", "fine")
        write(self.jobs / "c.md", "x")
        write(self.jobs / "c.tex", "y")
        found = problems.listing(str(self.jobs))
        flaws = {row["file"]: row["error"] for row in found["problems"]}
        self.assertEqual(flaws["b.md"], "")
        self.assertTrue(flaws["a.md"] and flaws["c.md"] and flaws["c.tex"], flaws)
        self.assertEqual(len(found["errors"]), 2)

    def test_files_without_an_extension_and_leftovers_are_read_like_run_py_reads_them(self):
        """The user's layout: extensionless problems whose ids start with digits, next to the
        names run.problem_id passes over (editor backups, macOS's Icon\\r, other extensions)."""
        ids = ["01_det_par_reach", "02_steiner_lower", "03_dirmincut", "04_stream_MCF_lower"]
        for number, identifier in enumerate(ids, 1):
            write(self.jobs / identifier, f"Problem {number}.\n")
        write(self.jobs / "05_ran_par_reach.TEX", "Upper-case suffix.\n")
        leftovers = ["01_det_par_reach~", "#02_steiner_lower#", "Icon\r", "p1.v2", "x.pdf"]
        leftovers += ["README", "readme.txt", "_parked", ".hidden"]
        for name in leftovers:
            write(self.jobs / name, "not a problem")
        (self.jobs / "folder").mkdir()
        found = problems.listing(str(self.jobs), answers=str(self.answers))
        self.assertEqual((found["error"], found["errors"]), ("", []))
        expected = self.runs(self.jobs)
        self.assertEqual(
            [(row["id"], row["statement"], row["file"]) for row in found["problems"]],
            [(p["id"], p["problem_statement"], p["source"]) for p in expected],
        )
        self.assertEqual(
            {row["id"]: Path(row["path"]) for row in found["problems"]},
            dict(run.problem_files(self.jobs)),
        )
        self.assertEqual(
            sorted(entry["name"] for entry in found["ignored"]), sorted(leftovers + ["folder"])
        )
        for name in leftovers + ["folder", *ids, "05_ran_par_reach.TEX"]:
            self.assertEqual(problems.problem_id(name), run.problem_id(name), name)

    def test_refusals_of_files_without_an_extension_are_run_py_s_own(self):
        cases = {
            "the same id with and without an extension": lambda folder: (
                write(folder / "p1", "a"),
                write(folder / "p1.md", "b"),
            ),
            "ids that differ in case": lambda folder: (
                write(folder / "P1", "a"),
                write(folder / "p1.tex", "b"),
            ),
            "NUL bytes": lambda folder: (folder / "p1").write_bytes(b"\x00\x01binary"),
            "not UTF-8 without an extension": lambda folder: (folder / "p1").write_bytes(b"\xff"),
            # run.py reads every file before it looks at any statement.
            "an empty file before an unreadable one": lambda folder: (
                write(folder / "a", ""),
                (folder / "b.md").write_bytes(b"caf\xe9"),
            ),
            "a whitespace id": lambda folder: write(folder / "  ", "statement"),
        }
        for name, make in cases.items():
            with self.subTest(case=name):
                folder = self.root / name.replace(" ", "-")
                folder.mkdir()
                make(folder)
                if name == "ids that differ in case" and len(os.listdir(folder)) < 2:
                    continue  # A disk that ignores case cannot hold both.
                with self.assertRaises((ValueError, TypeError)) as raised:
                    self.runs(folder)
                found = problems.listing(str(folder), answers=str(self.answers))
                self.assertEqual(found["error"], str(raised.exception))
                self.assertTrue(any(row["error"] for row in found["problems"]), found["problems"])

    def test_answers_are_matched_like_storage_matches_them(self):
        """.tex, .txt and extensionless answers, folders, and a digits-only suffix that is part of
        the id (answers/1.5 belongs to problem 1.5 only)."""
        for identifier in ("01_det_par_reach", "02_steiner_lower", "03_dirmincut", "1"):
            write(self.jobs / identifier, f"{identifier}\n")
        write(self.jobs / "1.5.md", "one and a half\n")
        write(self.jobs / "p4.md", "four\n")
        write(self.answers / "01_det_par_reach.tex", "\\begin{proof}...\\end{proof}")
        write(self.answers / "02_steiner_lower.txt", "notes")
        write(self.answers / "02_steiner_lower.pdf", "read-only here")
        write(self.answers / "03_dirmincut", "no extension")
        write(self.answers / "1.5", "belongs to 1.5")
        write(self.answers / "1.tex", "belongs to 1")
        write(self.answers / "p4" / "proof.md", "a folder")
        write(self.answers / ".DS_Store", "hidden")
        found = problems.listing(str(self.jobs), answers=str(self.answers))
        rows = {row["id"]: row for row in found["problems"]}
        for identifier, row in rows.items():
            self.assertEqual(row["answers"], storage.answer_files(self.answers, identifier))
        self.assertEqual(
            {identifier: row["answer_file"] for identifier, row in rows.items()},
            {
                "01_det_par_reach": "01_det_par_reach.tex",
                "02_steiner_lower": "02_steiner_lower.txt",
                "03_dirmincut": "03_dirmincut",
                "1": "1.tex",
                "1.5": "1.5",
                "p4": None,
            },
        )
        self.assertEqual(rows["02_steiner_lower"]["answers"][0], "02_steiner_lower.pdf")
        self.assertFalse(problems.answer_editable("02_steiner_lower", "02_steiner_lower.pdf"))
        self.assertTrue(problems.answer_editable("p1", "p1.MD"))
        self.assertFalse(problems.answer_editable("p4", "p4/proof.md"))

    def test_csv_and_jsonl_files_are_read_like_run_py_reads_them(self):
        table = self.root / "set.csv"
        table.write_text(
            "key,text\np1,First statement\np2,Second\n", encoding="utf-8-sig", newline=""
        )
        lines = self.root / "set.jsonl"
        lines.write_text(
            json.dumps({"id": 7, "problem_statement": "Seven"})
            + "\n\n"
            + json.dumps({"id": "q", "problem_statement": "Queue"})
            + "\n",
            encoding="utf-8",
        )
        for path, columns in ((table, ("key", "text")), (lines, ("id", "problem_statement"))):
            with self.subTest(path=path.name):
                found = problems.listing(str(path), id_column=columns[0], problem_column=columns[1])
                expected = self.runs(path, 0, *columns)
                self.assertEqual((found["mode"], found["error"]), ("file", ""))
                self.assertEqual(
                    [(row["id"], row["statement"]) for row in found["problems"]],
                    [(p["id"], p["problem_statement"]) for p in expected],
                )
        broken = self.root / "broken.jsonl"
        broken.write_text('{"id": "a", "problem_statement": "A"}\n{oops\n', encoding="utf-8")
        with self.assertRaises(ValueError) as raised:
            self.runs(broken)
        self.assertEqual(problems.listing(str(broken))["error"], str(raised.exception))
        with self.assertRaises(ValueError) as raised:
            self.runs(table, 5, "key", "text")
        self.assertEqual(
            problems.listing(str(table), id_column="key", problem_column="text", batch=5)["error"],
            str(raised.exception),
        )

    def test_the_run_check_uses_the_hashes_run_py_records(self):
        write(self.jobs / "p1.md", "one")
        write(self.jobs / "README.md", "not part of the identity")
        write(self.answers / "p1.md", "answer")
        write(self.jobs / "p3", "an extensionless problem")
        identity = {
            "benchmark_sha256": run.benchmark_hash(self.jobs),
            "config": {"benchmark": {"path": str(self.jobs)}},
        }
        write(self.root / "run" / "run.json", json.dumps({"id": "r1", "identity": identity}))

        def changes():
            found = problems.listing(str(self.jobs), answers=str(self.answers))
            check = problems.run_check(
                str(self.root / "run"), str(self.jobs), found["problems"], "folder"
            )
            return check["changes"]

        self.assertEqual(changes(), [])
        write(self.jobs / "README.md", "edited: still not part of it")
        write(self.jobs / "p3~", "an editor's backup: not part of it either")
        self.assertEqual(changes(), [])
        write(self.jobs / "p2.md", "two")
        write(self.jobs / "p3", "changed")
        # The answers may change between rounds: they are not part of the identity.
        write(self.answers / "p1.md", "a better answer")
        self.assertEqual(changes(), ["problem p2.md was added", "problem p3 was changed"])
        self.assertIsNone(problems.run_check(str(self.root / "none"), "", [], "folder"))


class IdTests(unittest.TestCase):
    def test_names_run_py_would_skip_or_refuse_are_not_ids(self):
        for bad in (
            "",
            " p1",
            "p1 ",
            "a/b",
            "a\\b",
            ".hidden",
            "_parked",
            "README",
            "readme.v2",
            "tab\there",
            "x" * 300,
            "\ud800",
        ):
            with self.subTest(bad=bad):
                self.assertTrue(problems.check_id(bad))
        for good in ("p1", "graph-cut", "Lemma 3.2", "sparse_cut", "a.b", "théorème"):
            with self.subTest(good=good):
                self.assertEqual(problems.check_id(good), "")
        for bad in ("#draft", "draft~"):
            with self.subTest(bad=bad):
                self.assertTrue(problems.check_id(bad))
        # Without an extension the name is the whole id, so it cannot hold a "." (run.py would
        # take the part after it for an extension and skip the file).
        self.assertEqual(problems.check_id("01_det_par_reach", ""), "")
        self.assertIn("cannot have a '.'", problems.check_id("Lemma 3.2", ""))
        if run:
            self.assertIsNone(run.problem_id("Lemma 3.2"))
            self.assertEqual(run.problem_id("01_det_par_reach"), "01_det_par_reach")


class ProblemApiTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.config = str(write(self.root / "w.yaml", WORKFLOW))
        self.jobs = self.root / "jobs"
        self.answers = self.root / "answers"
        self.jobs.mkdir()

    def listing(self):
        status, found = self.get("/api/problems", config=self.config)
        self.assertEqual(status, 200, found)
        return found

    def change(self, endpoint, expected=200, **body):
        status, answer = self.post(endpoint, config=self.config, **body)
        self.assertEqual(status, expected, answer)
        return answer

    def test_problems_are_added_edited_renamed_and_deleted_in_the_folder(self):
        found = self.listing()
        self.assertEqual((found["mode"], found["problems"], found["read_only"]), ("folder", [], ""))
        self.assertIn("No problems found", found["error"])
        added = self.change("/api/problem/add", id="p1", suffix=".tex", text="Prove $x$.\n")
        self.assertEqual((self.jobs / "p1.tex").read_text(encoding="utf-8"), "Prove $x$.\n")
        self.assertEqual([row["id"] for row in added["problems"]], ["p1"])
        self.assertEqual(added["error"], "")
        row = added["problems"][0]
        self.change("/api/problem/save", file="p1.tex", text="Prove $y$.", sha256=row["sha256"])
        self.assertEqual((self.jobs / "p1.tex").read_text(encoding="utf-8"), "Prove $y$.")
        # An edit made on disk meanwhile is not overwritten by the page's older copy.
        answer = self.change(
            "/api/problem/save", 409, file="p1.tex", text="stale", sha256=row["sha256"]
        )
        self.assertIn("changed on disk", answer["error"])
        self.change("/api/answer/save", id="p1", text="The reference answer.")
        self.assertEqual(
            (self.answers / "p1.md").read_text(encoding="utf-8"), "The reference answer."
        )
        renamed = self.change("/api/problem/rename", file="p1.tex", id="cut-lemma")
        self.assertEqual(sorted(os.listdir(self.jobs)), ["cut-lemma.tex"])
        self.assertEqual(renamed["answer_moved"], "cut-lemma.md")
        self.assertEqual(os.listdir(self.answers), ["cut-lemma.md"])
        self.assertEqual(renamed["problems"][0]["answers"], ["cut-lemma.md"])
        status, detail = self.get("/api/problem", config=self.config, file="cut-lemma.tex")
        self.assertEqual(status, 200, detail)
        self.assertEqual(detail["problem"]["statement"], "Prove $y$.")
        self.assertEqual(
            [(a["path"], a["editable"], a["text"]) for a in detail["answers"]],
            [("cut-lemma.md", True, "The reference answer.")],
        )
        deleted = self.change("/api/problem/delete", file="cut-lemma.tex")
        self.assertEqual((os.listdir(self.jobs), deleted["answers_left"]), ([], ["cut-lemma.md"]))

    def test_a_nul_character_is_refused_before_anything_is_written(self):
        """run.py refuses a problem file with a NUL byte, and with it the whole folder."""
        answer = self.change("/api/problem/add", 400, id="p1", suffix=".md", text="a\x00b")
        self.assertIn("NUL", answer["error"])
        self.assertEqual(os.listdir(self.jobs), [])
        row = self.change("/api/problem/add", id="p1", suffix=".md", text="ok")["problems"][0]
        self.change("/api/problem/save", 400, file="p1.md", text="x\x00y", sha256=row["sha256"])
        self.change("/api/answer/save", 400, id="p1", text="x\x00y")
        self.assertEqual((self.jobs / "p1.md").read_text(encoding="utf-8"), "ok")

    def test_a_long_id_can_be_edited_as_well_as_created(self):
        identifier = "p" * 240
        row = self.change("/api/problem/add", id=identifier, suffix=".tex", text="a")["problems"][0]
        self.change("/api/problem/save", file=identifier + ".tex", text="b", sha256=row["sha256"])
        self.assertEqual((self.jobs / (identifier + ".tex")).read_text(encoding="utf-8"), "b")

    def test_extensionless_problems_and_their_answers_are_managed_too(self):
        added = self.change("/api/problem/add", id="01_det_par_reach", suffix="", text="Prove it.")
        self.assertEqual(os.listdir(self.jobs), ["01_det_par_reach"])
        row = added["problems"][0]
        self.assertEqual(
            (row["id"], row["file"], row["answer_file"]),
            ("01_det_par_reach", "01_det_par_reach", None),
        )
        # A file without an extension cannot have a "." in its name: run.py would skip it.
        answer = self.change("/api/problem/add", 400, id="Lemma 3.2", suffix="", text="x")
        self.assertIn("cannot have a '.'", answer["error"])
        answer = self.change("/api/problem/add", 400, id="p2", suffix=".pdf", text="x")
        self.assertIn("no extension", answer["error"])
        # A new answer, with the extension chosen; then edited by name, which keeps the extension.
        saved = self.change(
            "/api/answer/save", id="01_det_par_reach", suffix=".tex", text="\\begin{proof}"
        )
        self.assertEqual(saved["problems"][0]["answer_file"], "01_det_par_reach.tex")
        self.assertIsNone(saved["run"])
        # A second new answer of the same name never replaces the one the page has not shown.
        answer = self.change(
            "/api/answer/save", 409, id="01_det_par_reach", suffix=".tex", text="x"
        )
        self.assertIn("already exists", answer["error"])
        status, detail = self.get("/api/problem", config=self.config, file="01_det_par_reach")
        self.assertEqual(status, 200, detail)
        entry = detail["answers"][0]
        self.assertEqual((entry["path"], entry["editable"]), ("01_det_par_reach.tex", True))
        self.change(
            "/api/answer/save",
            id="01_det_par_reach",
            file="01_det_par_reach.tex",
            text="\\begin{proof}QED",
            sha256=entry["sha256"],
        )
        self.assertEqual(
            (self.answers / "01_det_par_reach.tex").read_text(encoding="utf-8"), "\\begin{proof}QED"
        )
        # A file the page does not edit is refused by name.
        write(self.answers / "01_det_par_reach.pdf", "binary")
        answer = self.change(
            "/api/answer/save", 400, id="01_det_par_reach", file="01_det_par_reach.pdf", text="x"
        )
        self.assertIn("not an answer file the page edits", answer["error"])
        self.change("/api/answer/save", id="01_det_par_reach", suffix="", text="no extension")
        # A rename keeps the problem without an extension and moves the editable answers along.
        renamed = self.change("/api/problem/rename", file="01_det_par_reach", id="01_par_reach")
        self.assertEqual(os.listdir(self.jobs), ["01_par_reach"])
        self.assertEqual(renamed["answers_moved"], ["01_par_reach", "01_par_reach.tex"])
        self.assertEqual(renamed["answer_moved"], "01_par_reach")
        self.assertEqual(renamed["answers_left"], ["01_det_par_reach.pdf"])
        self.assertEqual(
            sorted(os.listdir(self.answers)),
            ["01_det_par_reach.pdf", "01_par_reach", "01_par_reach.tex"],
        )
        answer = self.change("/api/problem/rename", 400, file="01_par_reach", id="0.1")
        self.assertIn("cannot have a '.'", answer["error"])
        self.change("/api/answer/delete", id="01_par_reach", file="01_par_reach.tex")
        self.change("/api/answer/delete", id="01_par_reach", file="01_par_reach")
        self.assertEqual(os.listdir(self.answers), ["01_det_par_reach.pdf"])
        # Without an extension an answer for an id with a "." would also be another problem's.
        self.change("/api/problem/add", id="a.b", suffix=".md", text="x")
        answer = self.change("/api/answer/save", 400, id="a.b", suffix="", text="x")
        self.assertIn("would also be read as the answer of problem 'a'", answer["error"])

    def test_what_run_py_would_skip_or_refuse_is_not_written(self):
        write(self.jobs / "p1.md", "one")
        for body, expected, words in (
            ({"id": "_p2", "text": "x"}, 400, "parks"),
            ({"id": "README", "text": "x"}, 400, "README"),
            ({"id": "../escape", "text": "x"}, 400, "/"),
            ({"id": "p2", "text": "  \n"}, 400, "empty"),
            ({"id": "p2", "suffix": ".pdf", "text": "x"}, 400, ".md, .txt or .tex"),
            ({"id": "p2~", "text": "x"}, 400, "backups"),
            ({"id": "P1", "suffix": ".txt", "text": "x"}, 409, "p1.md"),
            ({"id": "p1", "suffix": ".tex", "text": "x"}, 409, "already"),
        ):
            with self.subTest(body=body):
                answer = self.change("/api/problem/add", expected, **body)
                self.assertIn(words, answer["error"])
        self.assertEqual(os.listdir(self.jobs), ["p1.md"])
        write(self.jobs / "p2.md", "two")
        answer = self.change("/api/problem/rename", 409, file="p2.md", id="P1")
        self.assertIn("p1.md", answer["error"])
        self.change("/api/problem/rename", 400, file="p2.md", id=".p2")
        self.change("/api/problem/save", 409, file="gone.md", text="x")
        self.assertEqual(sorted(os.listdir(self.jobs)), ["p1.md", "p2.md"])

    @unittest.skipIf(os.name == "nt", "symbolic links need extra rights on Windows")
    def test_links_are_never_written_through(self):
        outside = write(self.root / "outside.md", "keep me")
        os.symlink(outside, self.jobs / "linked.md")
        found = self.listing()
        self.assertTrue(found["problems"][0]["link"])
        self.assertIn("Links are not supported", found["error"])
        answer = self.change("/api/problem/save", 400, file="linked.md", text="overwritten?")
        self.assertIn("link", answer["error"])
        self.change("/api/problem/rename", 400, file="linked.md", id="renamed")
        self.change("/api/problem/delete", file="linked.md")
        self.assertEqual((os.listdir(self.jobs), outside.read_text()), ([], "keep me"))
        self.answers.mkdir()
        write(self.jobs / "p1.md", "one")
        os.symlink(outside, self.answers / "p1.md")
        answer = self.change("/api/answer/save", 400, id="p1", text="through the link?")
        self.assertIn("link", answer["error"])
        self.assertEqual(outside.read_text(), "keep me")
        status, detail = self.get("/api/problem", config=self.config, file="p1.md")
        self.assertEqual(status, 200, detail)
        self.assertIn("outside the answers folder", detail["answers"][0]["note"])
        self.assertEqual(detail["answers"][0]["text"], "")

    def test_a_csv_problem_set_is_listed_read_only(self):
        write(self.root / "set.csv", "id,problem_statement\np1,First\n")
        self.config = str(
            write(self.root / "w.yaml", WORKFLOW.replace("path: jobs", "path: set.csv"))
        )
        found = self.listing()
        self.assertEqual(
            (found["mode"], [row["id"] for row in found["problems"]]), ("file", ["p1"])
        )
        self.assertIn("read-only", found["read_only"])
        answer = self.change("/api/problem/add", 400, id="p2", text="x")
        self.assertIn("CSV or JSONL", answer["error"])
        # Answers live in their own folder, so a CSV problem can still get one.
        self.change("/api/answer/save", id="p1", text="answer")
        self.assertEqual(self.listing()["problems"][0]["answers"], ["p1.md"])
        self.change("/api/answer/delete", id="p1")
        self.assertEqual(os.listdir(self.answers), [])

    def test_folders_of_the_repository_other_than_jobs_answers_and_runs_are_not_written(self):
        repository = self.root / "repo"
        (repository / "prompts").mkdir(parents=True)
        write(repository / "prompts" / "proposer.md", "the proposer prompt")
        self.swap(server, "ROOT", repository)
        text = WORKFLOW.replace("path: jobs", f"path: {json.dumps(str(repository / 'prompts'))}")
        self.config = str(write(self.root / "w.yaml", text))
        found = self.listing()
        self.assertIn("only in jobs/, answers/ and runs/", found["read_only"])
        for endpoint, body in (
            ("/api/problem/add", {"id": "p2", "text": "x"}),
            ("/api/problem/save", {"file": "proposer.md", "text": "replaced"}),
            ("/api/problem/delete", {"file": "proposer.md"}),
        ):
            self.change(endpoint, 403, **body)
        self.assertEqual(os.listdir(repository / "prompts"), ["proposer.md"])
        self.assertEqual(
            (repository / "prompts" / "proposer.md").read_text(), "the proposer prompt"
        )
        (repository / "jobs").mkdir()
        text = WORKFLOW.replace("path: jobs", f"path: {json.dumps(str(repository / 'jobs'))}")
        self.config = str(write(self.root / "w.yaml", text))
        self.change("/api/problem/add", id="p1", text="fine")
        self.assertEqual(os.listdir(repository / "jobs"), ["p1.md"])

    def test_a_missing_problem_folder_is_created_by_the_first_problem(self):
        self.jobs.rmdir()
        found = self.listing()
        self.assertEqual((found["mode"], found["read_only"]), ("missing", ""))
        self.change("/api/problem/add", id="p1", text="first")
        self.assertEqual(os.listdir(self.jobs), ["p1.md"])

    def test_a_run_that_started_with_these_problems_is_reported_with_what_changed(self):
        write(self.jobs / "p1.md", "one")
        self.assertIsNone(self.listing()["run"])
        digest = problems.digest(self.jobs / "p1.md")
        identity = {
            "benchmark_sha256": {"p1.md": digest},
            "config": {"benchmark": {"path": str(self.jobs)}},
        }
        write(self.root / "run" / "run.json", json.dumps({"id": "r1", "identity": identity}))
        check = self.listing()["run"]
        self.assertEqual((check["run_id"], check["changes"], check["live"]), ("r1", [], False))
        changed = self.change("/api/problem/add", id="p2", text="two")
        self.assertEqual(changed["run"]["changes"], ["problem p2.md was added"])
        # An answer is not part of the run's identity: it changes nothing here.
        answered = self.change("/api/answer/save", id="p1", text="a reference proof")
        self.assertEqual(answered["run"]["changes"], ["problem p2.md was added"])


if __name__ == "__main__":
    unittest.main()
