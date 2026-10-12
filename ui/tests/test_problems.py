"""Offline tests for the Problems page: ui/problems.py and its endpoints in ui/server.py.

    python -m unittest discover -s ui/tests -p test_problems.py -v

The listing must say what the runner says about the same folder (workflow.problems_in, loaded by path:
the one place that knows the rules), so the comparison tests ask it. Every write goes to a temporary
folder.
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
sys.path.insert(0, str(ROOT / "runner"))
sys.path.append(str(UI))
sys.path.append(str(UI / "tests"))

import problems
import server
import settings
from support import ServerCase, write

WORKFLOW = settings.runner_module("workflow")


def case_insensitive(folder):
    probe = Path(folder) / "CaSe-probe"
    probe.mkdir()
    try:
        return (Path(folder) / "case-PROBE").exists()
    finally:
        probe.rmdir()


class SameAsTheRunnerTests(unittest.TestCase):
    """The listing and workflow.problems_in on the same folders."""

    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-problems-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.jobs = self.root / "jobs"
        self.answers = self.root / "answers"
        self.jobs.mkdir()
        self.answers.mkdir()

    def runs(self, path):
        """(the problems the runner takes, its warnings for the files it leaves out)."""
        notes = []
        return WORKFLOW.problems_in(path, notes), notes

    def test_a_valid_folder_lists_exactly_what_the_runner_takes(self):
        write(self.jobs / "p1.md", "Prove that 1 + 1 = 2.\n")
        write(self.jobs / "graph-cut.tex", "\\textbf{Claim.} Every cut...\n")
        write(self.jobs / "P3.TXT", "upper-case suffix\n")
        (self.jobs / "bom.md").write_bytes("\ufeff# Title\n\nWith a byte order mark.".encode())
        (self.jobs / "crlf.md").write_bytes(b"line one\r\nline two\r\n")
        for name in ("README.md", "readme.v2.md", "_parked.md", ".hidden.md", "notes.pdf"):
            write(self.jobs / name, "not a problem")
        write(self.jobs / "sub" / "p9.md", "subfolders are not read")
        (self.jobs / "folder.md").mkdir()
        write(self.answers / "p1.md", "answer")
        write(self.answers / "p1" / "proof.md", "more")
        write(self.answers / "p1" / ".hidden", "skipped")
        write(self.answers / problems.problem_folder("graph-cut") / "old.md", "legacy")
        write(self.answers / "P3.pdf", "binary answer")
        found = problems.listing(str(self.jobs), answers=str(self.answers))
        self.assertEqual((found["mode"], found["error"], found["errors"]), ("folder", "", []))
        taken, notes = self.runs(self.jobs)
        self.assertEqual(notes, [])
        self.assertEqual(
            [(row["id"], row["statement"], str(Path(self.jobs) / row["file"]), row["sha256"]) for row in found["problems"]],
            [(item["id"], item["text"], item["file"], item["sha256"]) for item in taken],
        )
        self.assertEqual(
            {row["id"]: row["answers"] for row in found["problems"]},
            {
                "P3": ["P3.pdf"],
                "bom": [],
                "crlf": [],
                "graph-cut": ["problem_graph-cut/old.md"],
                "p1": ["p1/proof.md", "p1.md"],
            },
        )
        self.assertEqual(
            sorted(entry["name"] for entry in found["ignored"]),
            sorted(["README.md", "readme.v2.md", "_parked.md", ".hidden.md", "notes.pdf", "sub", "folder.md"]),
        )
        self.assertEqual(found["readme"]["name"], "README.md")
        self.assertEqual(next(row for row in found["problems"] if row["id"] == "bom")["first_line"], "Title")

    def test_every_file_the_runner_leaves_out_is_reported_in_its_own_words(self):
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
            "NUL bytes": lambda folder: (folder / "p1").write_bytes(b"\x00\x01binary"),
            "the same id with and without an extension": lambda folder: (
                write(folder / "p1", "a"),
                write(folder / "p1.md", "b"),
            ),
            "a link": link,
        }
        for name, make in cases.items():
            with self.subTest(case=name):
                folder = self.root / name.replace(" ", "-").replace(",", "")
                folder.mkdir()
                make(folder)
                if name == "ids that differ in case" and len(os.listdir(folder)) < 2:
                    continue  # A disk that ignores case cannot hold both.
                taken, notes = self.runs(folder)
                found = problems.listing(str(folder), answers=str(self.answers))
                words = [note.text for note in notes]
                if not taken and not words:
                    words = [found["errors"][0]]
                    self.assertIn("No problems found", words[0])
                self.assertEqual(found["errors"], words)
                self.assertEqual(found["error"], words[0])
                self.assertEqual(
                    sorted(row["file"] for row in found["problems"] if not row["error"]),
                    sorted(Path(item["file"]).name for item in taken),
                )
                self.assertEqual(
                    sorted(row["file"] for row in found["problems"] if row["error"]),
                    sorted(Path(note.where).name for note in notes),
                )

    def test_a_folder_that_is_not_there_is_missing_and_no_path_is_unset(self):
        found = problems.listing(str(self.root / "nothing"))
        self.assertEqual((found["mode"], found["problems"]), ("missing", []))
        self.assertIn("not found", found["error"])
        unset = problems.listing("")
        self.assertEqual(unset["mode"], "unset")
        self.assertIn("folders.problems", unset["error"])

    def test_files_without_an_extension_and_leftovers_are_read_like_the_runner_reads_them(self):
        """The user's layout: extensionless problems whose ids start with digits, next to the
        names the runner passes over (editor backups, macOS's Icon\\r, other extensions)."""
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
        taken, notes = self.runs(self.jobs)
        self.assertEqual(notes, [])
        self.assertEqual([row["id"] for row in found["problems"]], [item["id"] for item in taken])
        self.assertEqual(
            sorted(entry["name"] for entry in found["ignored"]), sorted(leftovers + ["folder"])
        )
        for name in leftovers + ["folder", *ids, "05_ran_par_reach.TEX", "p1.md", "a.b", "a.b.md"]:
            self.assertEqual(problems.problem_id(name), WORKFLOW.problem_id(name), name)

    def test_answers_are_matched_by_id_extension_folder_and_the_problems_folder_name(self):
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
        self.assertEqual(
            {identifier: row["answers"] for identifier, row in rows.items()},
            {
                "01_det_par_reach": ["01_det_par_reach.tex"],
                "02_steiner_lower": ["02_steiner_lower.pdf", "02_steiner_lower.txt"],
                "03_dirmincut": ["03_dirmincut"],
                "1": ["1.tex"],
                "1.5": ["1.5"],
                "p4": ["p4/proof.md"],
            },
        )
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
        self.assertFalse(problems.answer_editable("02_steiner_lower", "02_steiner_lower.pdf"))
        self.assertTrue(problems.answer_editable("p1", "p1.MD"))
        self.assertFalse(problems.answer_editable("p4", "p4/proof.md"))

    def test_the_run_check_compares_the_folder_with_the_problems_of_the_newest_round(self):
        records = self.root / "run"
        write(self.jobs / "p1.md", "one")
        write(self.jobs / "README.md", "not a problem")
        write(self.jobs / "p3", "an extensionless problem")

        def check():
            found = problems.listing(str(self.jobs), answers=str(self.answers))
            return problems.run_check(str(records), found["problems"])

        self.assertIsNone(check(), "no run in the folder")
        write(records / "now.json", json.dumps({"state": "paused"}))
        self.assertEqual(check(), {"path": str(records), "round": None, "changes": [], "more_changes": 0})
        taken, _ = self.runs(self.jobs)
        listed = [{"id": item["id"], "file": item["file"], "sha256": item["sha256"], "text": item["text"]} for item in taken]
        write(records / "rounds" / "01" / "evaluation" / "items.json", json.dumps(listed))
        self.assertEqual((check()["round"], check()["changes"]), (1, []))
        write(self.jobs / "README.md", "edited: still not a problem")
        write(self.jobs / "p3~", "an editor's backup: not a problem either")
        self.assertEqual(check()["changes"], [])
        write(self.jobs / "p2.md", "two")
        write(self.jobs / "p3", "changed")
        (self.jobs / "p1.md").unlink()
        # The answers may change between rounds: they say nothing about the problems.
        write(self.answers / "p1.md", "a better answer")
        self.assertEqual(
            check()["changes"], ["problem p1 was removed", "problem p2 was added", "problem p3 was changed"]
        )
        # A later round that kept the new problems is the one compared with.
        taken, _ = self.runs(self.jobs)
        listed = [{"id": item["id"], "sha256": item["sha256"]} for item in taken]
        write(records / "rounds" / "02" / "evaluation" / "items.json", json.dumps(listed))
        self.assertEqual((check()["round"], check()["changes"]), (2, []))

    def test_the_run_check_compares_only_the_problems_read_from_the_folder_each_once(self):
        """workflow.v3.yaml's evaluation runs each problem of folders.problems k times (repeat())
        and, in the same step, the campaign folder's problems: items.json holds both. The page
        compares its folder with the problems read from that folder, by problem (base)."""
        records = self.root / "run"
        campaign = self.root / "campaign"
        write(self.jobs / "p1.md", "one")
        write(self.jobs / "p2.md", "two")
        write(campaign / "c1.md", "a problem of the campaign tier")
        write(records / "now.json", json.dumps({"state": "paused"}))

        def items_of(round_, step="evaluation", search=True):
            """items.json as the YAML's formula makes it: the folder's problems 3 times each, then
            the campaign folder's once each (or those only)."""
            searched, _ = self.runs(self.jobs)
            carried, _ = self.runs(campaign)
            items = WORKFLOW.assign(WORKFLOW.repeat(searched, 3, "c"), "tier", "search")
            items = (items if search else []) + WORKFLOW.assign(
                WORKFLOW.repeat(carried, 1, "a"), "tier", "campaign"
            )
            write(records / "rounds" / round_ / step / "items.json", json.dumps(items))

        def check(folder):
            found = problems.listing(str(folder), answers=str(self.answers))
            return problems.run_check(str(records), found["problems"], str(folder))

        items_of("01")
        self.assertEqual((check(self.jobs)["round"], check(self.jobs)["changes"]), (1, []))
        # Were the campaign folder the page's, its own problems would be the ones compared.
        self.assertEqual((check(campaign)["round"], check(campaign)["changes"]), (1, []))
        # The folder may be named through a link: the folder it leads to is the same.
        (self.root / "jobs-link").symlink_to(self.jobs, target_is_directory=True)
        self.assertEqual(check(self.root / "jobs-link")["changes"], [])
        # A change is one change of a problem, however many runs it had.
        write(self.jobs / "p2.md", "two, edited")
        write(self.jobs / "p3.md", "three")
        (self.jobs / "p1.md").unlink()
        expected = ["problem p1 was removed", "problem p2 was changed", "problem p3 was added"]
        self.assertEqual(check(self.jobs)["changes"], expected)
        # A later list that holds none of the folder's problems is another folder's: not compared.
        items_of("02", step="campaign_only", search=False)
        self.assertEqual((check(self.jobs)["round"], check(self.jobs)["changes"]), (1, expected))
        self.assertEqual(check(campaign)["round"], 2)
        # A run made in another checkout names the folders it read there: a folder of the same name
        # is this one (and the campaign folder is still another).
        items_of("03")
        path = records / "rounds" / "03" / "evaluation" / "items.json"
        moved = path.read_text(encoding="utf-8").replace(str(self.root), "/elsewhere/checkout")
        path.write_text(moved, encoding="utf-8")
        self.assertIn('"/elsewhere/checkout/jobs/p2.md"', moved)
        self.assertEqual((check(self.jobs)["round"], check(self.jobs)["changes"]), (3, []))


class IdTests(unittest.TestCase):
    def test_names_the_runner_would_skip_or_leave_out_are_not_ids(self):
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
        self.assertIsNone(WORKFLOW.problem_id("Lemma 3.2"))
        self.assertEqual(WORKFLOW.problem_id("01_det_par_reach"), "01_det_par_reach")


class ProblemApiTests(ServerCase):
    def setUp(self):
        super().setUp()
        self.workflow = str(self.config("workflow.local.yaml", problems=1))
        self.jobs = self.root / "jobs"
        self.answers = self.root / "answers"
        for folder in (self.jobs, self.answers):
            for path in list(folder.iterdir()):
                path.unlink()  # The workflow file brings the demo's problems; these tests start empty.

    def listing(self):
        status, found = self.get("/api/problems", config=self.workflow)
        self.assertEqual(status, 200, found)
        return found

    def change(self, endpoint, expected=200, **body):
        status, answer = self.post(endpoint, config=self.workflow, **body)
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
        self.assertEqual(renamed["answers_moved"], ["cut-lemma.md"])
        self.assertEqual(os.listdir(self.answers), ["cut-lemma.md"])
        self.assertEqual(renamed["problems"][0]["answers"], ["cut-lemma.md"])
        status, detail = self.get("/api/problem", config=self.workflow, file="cut-lemma.tex")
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
        status, detail = self.get("/api/problem", config=self.workflow, file="01_det_par_reach")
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
        self.assertIn("is a link", found["error"])
        answer = self.change("/api/problem/save", 400, file="linked.md", text="overwritten?")
        self.assertIn("link", answer["error"])
        self.change("/api/problem/rename", 400, file="linked.md", id="renamed")
        self.change("/api/problem/delete", file="linked.md")
        self.assertEqual((os.listdir(self.jobs), outside.read_text()), ([], "keep me"))
        write(self.jobs / "p1.md", "one")
        os.symlink(outside, self.answers / "p1.md")
        answer = self.change("/api/answer/save", 400, id="p1", text="through the link?")
        self.assertIn("link", answer["error"])
        self.assertEqual(outside.read_text(), "keep me")
        status, detail = self.get("/api/problem", config=self.workflow, file="p1.md")
        self.assertEqual(status, 200, detail)
        self.assertIn("outside the answers folder", detail["answers"][0]["note"])
        self.assertEqual(detail["answers"][0]["text"], "")

    def test_folders_of_the_repository_other_than_jobs_answers_and_runs_are_not_written(self):
        repository = self.root / "repo"
        (repository / "prompts").mkdir(parents=True)
        write(repository / "prompts" / "proposer.md", "the proposer prompt")
        self.swap(server, "ROOT", repository)
        self.workflow = str(
            self.config("workflow.prompts.yaml", problems=1, **{"folders.problems": str(repository / "prompts")})
        )
        found = self.listing()
        self.assertIn("only in jobs/, answers/ and runs/", found["read_only"])
        for endpoint, body in (
            ("/api/problem/add", {"id": "p2", "text": "x"}),
            ("/api/problem/save", {"file": "proposer.md", "text": "replaced"}),
            ("/api/problem/delete", {"file": "proposer.md"}),
        ):
            self.change(endpoint, 403, **body)
        self.assertEqual(os.listdir(repository / "prompts"), ["proposer.md"])
        self.assertEqual((repository / "prompts" / "proposer.md").read_text(), "the proposer prompt")
        (repository / "jobs").mkdir()
        self.workflow = str(
            self.config("workflow.jobs.yaml", problems=1, **{"folders.problems": str(repository / "jobs")})
        )
        self.change("/api/problem/add", id="p1", text="fine")
        self.assertEqual(os.listdir(repository / "jobs"), ["p1.md"])

    def test_a_missing_problem_folder_is_created_by_the_first_problem(self):
        self.jobs.rmdir()
        found = self.listing()
        self.assertEqual((found["mode"], found["read_only"]), ("missing", ""))
        self.change("/api/problem/add", id="p1", text="first")
        self.assertEqual(os.listdir(self.jobs), ["p1.md"])

    def test_a_run_in_the_records_folder_is_reported_with_what_changed_since_its_last_round(self):
        write(self.jobs / "p1.md", "one")
        self.assertIsNone(self.listing()["run"])
        records = self.root / "runs" / "search"
        write(records / "now.json", json.dumps({"state": "paused", "reason": "requested"}))
        digest = settings.runner_module("workflow").problems_in(self.jobs)[0]["sha256"]
        write(
            records / "rounds" / "01" / "evaluation" / "items.json",
            json.dumps([{"id": "p1", "sha256": digest}]),
        )
        check = self.listing()["run"]
        self.assertEqual((check["round"], check["changes"], check["live"]), (1, [], False))
        changed = self.change("/api/problem/add", id="p2", text="two")
        self.assertEqual(changed["run"]["changes"], ["problem p2 was added"])
        # An answer says nothing about the problems: it changes nothing here.
        answered = self.change("/api/answer/save", id="p1", text="a reference proof")
        self.assertEqual(answered["run"]["changes"], ["problem p2 was added"])

    def test_the_problems_a_run_read_from_another_folder_are_not_compared(self):
        """workflow.v3.yaml: the evaluation's items are runs of this folder's problems (repeat())
        and of the campaign folder's, which the page does not list: none of those is 'removed'."""
        write(self.jobs / "p1.md", "one")
        write(self.root / "campaign" / "c1.md", "a problem of the campaign tier")
        records = self.root / "runs" / "search"
        write(records / "now.json", json.dumps({"state": "paused", "reason": "requested"}))
        flow = settings.runner_module("workflow")
        items = flow.assign(flow.repeat(flow.problems_in(self.jobs), 3, "c"), "tier", "search")
        others = flow.problems_in(self.root / "campaign")
        items += flow.assign(flow.repeat(others, 1, "a"), "tier", "campaign")
        write(records / "rounds" / "01" / "evaluation" / "items.json", json.dumps(items))
        check = self.listing()["run"]
        self.assertEqual((check["round"], check["changes"]), (1, []))
        changed = self.change("/api/problem/add", id="p2", text="two")
        self.assertEqual(changed["run"]["changes"], ["problem p2 was added"])


if __name__ == "__main__":
    unittest.main()
