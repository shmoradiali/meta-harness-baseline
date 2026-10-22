"""Offline tests for the records scanner (ui/scan.py). No model, provider or network is involved.

    PYTHONPATH=runner MH_UI_STATE=$(mktemp -d) .venv/bin/python -B -m unittest discover
        -s ui/tests -p test_scan.py -v   (one command line, run in the repository's folder)

The scanner reads what run.py writes. Most records here are written by run.py itself, on the
repository's stand-ins for the model CLIs (ui/tests/fakerun.py), so the tests also notice when the
runner changes what it writes: a finished search, a search paused on request, blocked and
interrupted, a research session finished, blocked and interrupted. A real run cannot be caught in
the middle of a problem, so those states are made by copying a finished run and editing its files
the way the runner leaves them: a lock held by this process stands for the run.py that works, and
files cut short or of the wrong shape stand for what another process may be writing.
"""

import json
import os
import shutil
import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

try:
    import fcntl
except ImportError:  # Windows has no flock; the tests that hold one are skipped there.
    fcntl = None

UI = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(UI))
sys.path.insert(0, str(UI / "tests"))

import fakerun  # noqa: E402  (adds the runner's folder to the path as well)
import scan  # noqa: E402

needs_flock = unittest.skipUnless(fcntl, "holds an flock, which Windows does not have")
FIXTURES = UI / "tests" / "js" / "fixtures"
# The start of the shipped research task (prompts/research_task.md), which a research of the tests sends.
TASK = (fakerun.ROOT / "prompts" / "research_task.md").read_text(encoding="utf-8").strip()[:40]


def write(path, text):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def write_json(path, value):
    """Through a temporary file and a rename, as the runner does: a new file every time."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(value), encoding="utf-8")
    temporary.replace(path)
    return path


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


class Holder:
    """What a running run.py does with <folder>/.lock: an exclusive flock, and its pid inside."""

    def __init__(self, folder, name=".lock"):
        self.handle = open(Path(folder) / name, "a+", encoding="utf-8")
        fcntl.flock(self.handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.handle.seek(0)
        self.handle.truncate()
        self.handle.write("%d\n2026-10-07T09:12:03+02:00\n" % os.getpid())
        self.handle.flush()

    def close(self):
        self.handle.close()


# ----------------------------------------------------------------------- records of real runs
def build_finished(folder):
    """Two rounds on four problems: round 1 copies the seed, round 2 is a proposal; the last
    round also hands a harness over."""
    fakerun.search(folder, rounds=2, problems=4)


def build_paused(folder):
    fakerun.search(folder, rounds=2, problems=2, pause_after=1)


def build_blocked(folder):
    """The seed harness is not there: the step use_seed cannot run."""
    config = fakerun.write(
        folder, rounds=1, problems=1, **{"flows.search.variables.seed_harness": "../seeds/missing"}
    )
    fakerun.run(config, "search")


def build_interrupted(folder):
    """Round 2's proposer meets the usage limit."""
    command = fakerun.stand_in("tests", "fake_claude.py", "--fake-mode=usage-limit")
    config = fakerun.write(folder, rounds=2, problems=1, **{"models.proposer.command": command})
    fakerun.run(config, "search")


def build_research(folder):
    fakerun.run(fakerun.write(folder), "research")


def build_research_blocked(folder):
    """The researcher ends without writing index.md."""
    command = fakerun.stand_in("tests", "fake_claude.py", "--fake-mode=no-index")
    fakerun.run(fakerun.write(folder, **{"models.researcher.command": command}), "research")


def build_research_interrupted(folder):
    command = fakerun.stand_in("tests", "fake_claude.py", "--fake-mode=usage-limit")
    fakerun.run(fakerun.write(folder, **{"models.researcher.command": command}), "research")


def shared(name, build):
    return fakerun.shared("scan-" + name, build)


def search_of(name, build, copy=False):
    """The records folder of a built search (or of a private copy of it)."""
    folder = shared(name, build)
    return (fakerun.copy_of(folder) if copy else folder) / "runs" / "search"


def research_of(name, build, copy=False):
    """(base folder of the sessions, papers folder, newest session folder) of a built research."""
    folder = shared(name, build)
    folder = fakerun.copy_of(folder) if copy else folder
    sessions = sorted((folder / "runs" / "research").iterdir())
    return folder / "runs" / "research", folder / "papers", sessions[-1]


def item_ids(records, number="02"):
    return [item["id"] for item in read(records / "rounds" / number / "evaluation" / "items.json")]


def make_v1(folder, after=1, rounds=10):
    """A run of the old format: a run.json without "version", and its paused.json."""
    write_json(folder / "run.json", {"id": "5b87c5353d4c469ea8e8c1ba567d2f85", "identity": {}})
    write_json(
        folder / "paused.json",
        {
            "after_round": after,
            "next_round": after + 1,
            "iterations": rounds,
            "reason": "stop_after",
        },
    )
    return folder


def running_copy():
    """A copy of the finished run with round 2 put back in the middle of its evaluation, as the
    runner leaves a problem at each of these places: the first problem is done, the second is in
    its harness run, the third is being judged, the fourth has not started. now.json says running,
    and the step has no marker. Returns (records, ids of the four problems)."""
    records = search_of("finished", build_finished, copy=True)
    ids = item_ids(records)
    step = records / "rounds" / "02" / "evaluation"
    private = records / "private" / "rounds" / "02" / "evaluation"
    _, solving, judging, queued = ids
    for identifier in (solving, judging, queued):
        for marker in (
            step / ("problem_%s.json" % identifier),
            private / ("problem_%s.json" % identifier),
        ):
            marker.unlink()
    for identifier in (solving, judging):  # what the steps after the harness run saved
        for leaf in ("verdict.json", "result.json", "judge-fixed-proof.md"):
            (step / ("problem_" + identifier) / leaf).unlink(missing_ok=True)
    # The second problem: its harness run is still going; no judge yet.
    shutil.rmtree(private / ("problem_" + solving))
    solver = step / ("problem_" + solving) / "solver-001"
    for leaf in ("result.json", "proof.md", "resources.json"):
        (solver / leaf).unlink(missing_ok=True)
    state = read(solver / "state.json")
    write_json(solver / "state.json", dict(state, status="running"))
    # The third: the harness has returned, the judge has made its call and not answered.
    (private / ("problem_" + judging) / "judge-001" / "result.json").unlink()
    # The fourth: nothing yet.
    shutil.rmtree(step / ("problem_" + queued))
    shutil.rmtree(private / ("problem_" + queued))
    (records / "rounds" / "02" / "evaluation.json").unlink()
    (records / "rounds" / "02" / "handover.json").unlink()
    shutil.rmtree(records / "rounds" / "02" / "handover")
    write_json(
        records / "now.json",
        {
            "state": "running",
            "flow": "search",
            "round": 2,
            "node": "evaluate",
            "step": "evaluation",
            "since": "2026-10-07T09:12:03+02:00",
            "pid": os.getpid(),
        },
    )
    return records, ids


LOOPS = [("evaluation", "problem")]


# ----------------------------------------------------------------------------------- the locks
class LockTests(unittest.TestCase):
    def setUp(self):
        self.folder = fakerun.temporary("mh-scan-lock-")

    def test_the_lock_names_a_pid_or_nothing(self):
        self.assertIsNone(scan.lock_holder(self.folder))
        for text, expected in (
            ("4242\n", "4242"),
            (
                "4242\n2026-10-07T09:12:03+02:00\n",
                "4242",
            ),  # what the runner writes: the pid, the time
            ("", None),
            ("x", None),
            ("-1", None),
            ("9" * 30, None),
        ):
            with self.subTest(text=text):
                write(self.folder / ".lock", text)
                self.assertEqual(scan.lock_holder(self.folder), expected)

    def test_another_lock_file_can_be_named(self):
        write(self.folder / "other.lock", "77\n")
        self.assertEqual(scan.lock_holder(self.folder, "other.lock"), "77")
        self.assertIsNone(scan.lock_holder(self.folder))
        self.assertIsNone(scan.lock_holder(self.folder / "missing"))

    @needs_flock
    def test_a_lock_is_held_while_a_process_holds_the_flock(self):
        path = self.folder / ".lock"
        self.assertFalse(scan.lock_held(path))  # not there
        write(path, "4242\n")
        self.assertFalse(scan.lock_held(path))  # there, held by nobody: the file stays after a run
        holder = Holder(self.folder)
        self.assertTrue(scan.lock_held(path))
        self.assertEqual(scan.lock_holder(self.folder), str(os.getpid()))
        # Looking changed nothing about the file, and let go of the lock at once.
        before = os.stat(path)
        scan.lock_held(path)
        after = os.stat(path)
        self.assertEqual((before.st_mtime_ns, before.st_size), (after.st_mtime_ns, after.st_size))
        holder.close()
        self.assertFalse(scan.lock_held(path))

    @needs_flock
    def test_looking_never_takes_the_lock_or_blocks_another_look(self):
        holder = Holder(self.folder)
        results = []

        def look():
            for _ in range(50):
                results.append(scan.lock_held(self.folder / ".lock"))

        threads = [threading.Thread(target=look) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(set(results), {True})
        holder.close()
        results.clear()
        threads = [threading.Thread(target=look) for _ in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        # at the same time, they never take each other for the holder
        self.assertEqual(set(results), {False})

    def test_without_flock_the_pid_in_the_file_tells(self):
        """What Windows does (it has no flock; run.py holds a byte-range lock there): a file another
        process has locked cannot be read at all, else the pid inside says whether it still runs."""
        try:
            import jobs
        except Exception as error:  # noqa: BLE001 -- jobs is another module's: skip, not fail.
            self.skipTest("ui/jobs.py cannot be imported here: %s" % error)
        if not hasattr(jobs, "alive"):
            self.skipTest("ui/jobs.py has no alive()")
        windows = types.SimpleNamespace(name="nt")
        lock = write(self.folder / ".lock", "%d\n" % os.getpid())
        with mock.patch.object(scan, "os", windows):
            self.assertTrue(scan.lock_held(lock))  # a process with that pid runs
        write(lock, "999999999\n")
        with mock.patch.object(scan, "os", windows):
            self.assertFalse(scan.lock_held(lock))  # none does
        write(lock, "not a pid")
        with mock.patch.object(scan, "os", windows):
            self.assertFalse(scan.lock_held(lock))
            self.assertFalse(scan.lock_held(self.folder / "missing.lock"))
            with mock.patch("builtins.open", side_effect=PermissionError("locked")):
                self.assertTrue(scan.lock_held(lock))
            with mock.patch("builtins.open", side_effect=OSError("odd")):
                self.assertFalse(scan.lock_held(lock))


# ------------------------------------------------------------------------------- the small helpers
class HelperTests(unittest.TestCase):
    def test_problem_folder_is_the_name_the_runner_gives(self):
        self.assertEqual(scan.problem_folder("07_Naskrecki"), "problem_07_Naskrecki")
        self.assertEqual(scan.problem_folder("a.b c/d"), "problem_a%2Eb%20c%2Fd")
        long_name = scan.problem_folder("x" * 150)
        self.assertEqual(len(long_name), len("problem_") + 60 + 1 + 32)
        # Every problem folder the real runner made is the one this says (ids of the stand-in set).
        records = search_of("finished", build_finished)
        for identifier in item_ids(records):
            self.assertTrue(
                (
                    records / "rounds" / "02" / "evaluation" / scan.problem_folder(identifier)
                ).is_dir()
            )

    def test_forget_drops_what_was_kept(self):
        stream = fakerun.temporary("mh-scan-forget-") / "stdout.jsonl"
        write(
            stream,
            json.dumps(
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {"type": "tool_use", "id": "t1", "name": "WebSearch", "input": {}}
                        ]
                    },
                }
            )
            + "\n",
        )
        self.assertEqual(scan._web_use(str(stream)), (1, 0))
        self.assertTrue(scan._streams)
        scan.forget()
        self.assertFalse(scan._streams)
        self.assertEqual(scan._web_use(str(stream)), (1, 0))  # read again from its start
        records = search_of("paused", build_paused)
        self.assertEqual(scan.run_state(records)["now"]["state"], "paused")

    def test_many_lookers_at_one_stream_count_it_once(self):
        stream = fakerun.temporary("mh-scan-lookers-") / "stdout.jsonl"
        event = {"type": "assistant", "message": {"content": [{"type": "tool_use", "id": "t%d"}]}}
        lines = []
        for number, name in enumerate(("WebSearch", "WebFetch", "WebSearch")):
            event["message"]["content"] = [{"type": "tool_use", "id": "t%d" % number, "name": name}]
            lines.append(json.dumps(event))
        write(stream, "\n".join(lines) + "\n")
        found = []

        def look():
            for _ in range(30):
                found.append(scan._web_use(str(stream)))

        threads = [threading.Thread(target=look) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(set(found), {(2, 1)})

    def test_a_file_written_again_is_read_again(self):
        folder = fakerun.temporary("mh-scan-again-")
        write_json(folder / "now.json", {"state": "running", "round": 1})
        self.assertEqual(scan.run_state(folder)["now"]["round"], 1)
        write_json(folder / "now.json", {"state": "running", "round": 2})  # same size, a new file
        self.assertEqual(scan.run_state(folder)["now"]["round"], 2)


# ------------------------------------------------------------------------------------ run_state
class RunStateTests(unittest.TestCase):
    def test_a_finished_search(self):
        records = search_of("finished", build_finished)
        state = scan.run_state(records)
        self.assertEqual(
            sorted(state),
            sorted(
                [
                    "exists",
                    "format",
                    "folder",
                    "flow",
                    "now",
                    "after_round",
                    "rounds",
                    "handover",
                    "warnings",
                    "pausing",
                    "pause_after",
                    "cancelled",
                    "old_format_next_to_it",
                    "lock_pid",
                ]
            ),
        )
        self.assertIsNone(state["cancelled"])
        self.assertEqual((state["exists"], state["format"], state["flow"]), (True, 2, "search"))
        self.assertEqual(state["folder"], str(records))
        self.assertEqual(state["now"]["state"], "finished")
        self.assertEqual(state["after_round"], 2)  # now.json has none once finished: the last round
        self.assertEqual([entry["round"] for entry in state["rounds"]], [1, 2])
        self.assertEqual(
            sorted(state["rounds"][1]["steps"]), ["evaluation", "handover", "harness", "proposal"]
        )
        self.assertEqual(state["rounds"][0]["summary"]["evaluation"]["problems"], 4)
        self.assertEqual(
            (state["pausing"], state["pause_after"], state["lock_pid"]), (None, None, None)
        )
        self.assertIsNone(state["old_format_next_to_it"])
        json.dumps(state)

    def test_the_handover_is_the_choose_step_of_the_last_round(self):
        records = search_of("finished", build_finished)
        handover = scan.run_state(records)["handover"]
        self.assertEqual(sorted(handover), ["folder", "in_round", "ranking", "round"])
        self.assertEqual(handover["in_round"], 2)
        self.assertEqual(handover["folder"], str(records / "rounds" / "02" / "handover"))
        self.assertTrue((Path(handover["folder"]) / "harness.py").is_file())
        ranking = handover["ranking"]
        self.assertEqual(sorted(entry["round"] for entry in ranking), [1, 2])
        self.assertEqual(handover["round"], ranking[0]["round"])  # best first
        self.assertIn("tokens_weighted_solved", ranking[0])
        self.assertIsNone(scan.run_state(search_of("paused", build_paused))["handover"])

    def test_the_handover_is_found_by_the_kind_of_the_marker_not_by_its_name(self):
        records = fakerun.temporary("mh-scan-handover-")
        write_json(records / "now.json", {"state": "finished", "round": 3})
        marker = {
            "status": "done",
            "round": 3,
            "visit": 1,
            "kind": "choose",
            "outputs": {
                "round": 1,
                "folder": "/x/rounds/03/pick",
                "files": {},
                "ranking": [{"round": 1}],
            },
        }
        write_json(records / "rounds" / "03" / "pick.json", marker)
        # A marker that is not a choose step never counts, whatever its outputs hold.
        write_json(records / "rounds" / "03" / "other.json", dict(marker, kind="ask"))
        found = scan.run_state(records)["handover"]
        self.assertEqual((found["round"], found["in_round"]), (1, 3))
        self.assertEqual(found["folder"], str(records / "rounds" / "03" / "pick"))
        # Not finished (or a step that copied nothing): no handover, or no folder.
        write_json(records / "rounds" / "03" / "pick.json", dict(marker, status="skipped"))
        self.assertIsNone(scan.run_state(records)["handover"])
        write_json(
            records / "rounds" / "03" / "pick.json",
            dict(marker, outputs={"round": 2, "folder": None}),
        )
        self.assertEqual(scan.run_state(records)["handover"]["folder"], None)

    def test_a_search_paused_on_request(self):
        records = search_of("paused", build_paused)
        state = scan.run_state(records)
        self.assertEqual((state["now"]["state"], state["now"]["reason"]), ("paused", "requested"))
        self.assertEqual(state["after_round"], 1)
        self.assertEqual([entry["round"] for entry in state["rounds"]], [1])
        # round 2 has not begun: Continue starts it
        self.assertEqual(state["now"]["node"], "propose")

    def test_a_blocked_search(self):
        state = scan.run_state(search_of("blocked", build_blocked))
        now = state["now"]
        self.assertEqual(
            (now["state"], now["reason"], now["step"]), ("paused", "blocked", "use_seed")
        )
        self.assertTrue(now["message"].startswith("Blocked:"))
        self.assertEqual([item["step"] for item in now["blocked"]], ["use_seed"])
        self.assertEqual((state["after_round"], state["rounds"]), (0, []))
        self.assertTrue(state["exists"])

    def test_an_interrupted_search(self):
        state = scan.run_state(search_of("interrupted", build_interrupted))
        now = state["now"]
        self.assertEqual((now["state"], now["reason"]), ("paused", "interrupted"))
        self.assertEqual(now["interruption"]["kind"], "usage_limit")
        self.assertEqual((state["after_round"], now["round"], now["step"]), (1, 2, "proposal"))

    def test_the_warnings_are_grouped_and_the_newest_come_first(self):
        records = search_of("finished", build_finished)
        lines = [json.loads(line) for line in (records / "warnings.jsonl").read_text().splitlines()]
        found = scan.run_state(records)["warnings"]
        self.assertEqual(found["total"], len(lines))
        self.assertGreaterEqual(found["count"], 2)
        # One start: every row still applies, and rows that say the same are one group.
        groups = {(w["source"], w["where"], w["text"]) for w in lines}
        self.assertEqual((found["count"], found["earlier"]["count"], found["notes"]["count"]), (len(groups), 0, 0))
        self.assertEqual(sum(group["count"] for group in found["newest"]), len(lines))
        self.assertEqual(found["since"], (records / ".lock").read_text().split()[1])
        newest = lines[-1]
        self.assertEqual(
            {key: found["newest"][0][key] for key in newest}, newest, "the newest row heads the list"
        )
        for key in ("at", "source", "where", "round", "node", "step", "item", "text", "count", "first", "last"):
            self.assertIn(key, found["newest"][0])

    def test_at_most_fifty_warnings_and_lines_that_are_not_complete_objects_are_left_out(self):
        folder = fakerun.temporary("mh-scan-warnings-")
        write_json(folder / "now.json", {"state": "running"})
        lines = [json.dumps({"at": "t", "text": "w%d" % number}) for number in range(120)]
        write(
            folder / "warnings.jsonl",
            "\n".join(lines[:60] + ["[1, 2]", "not json", ""] + lines[60:]) + "\n",
        )
        with open(folder / "warnings.jsonl", "a", encoding="utf-8") as stream:
            stream.write('{"at": "t", "text": "being writt')  # a line the runner is writing now
        found = scan.run_state(folder)["warnings"]
        self.assertEqual((found["count"], found["total"]), (120, 120))
        self.assertEqual(len(found["newest"]), 50)
        self.assertEqual([entry["text"] for entry in found["newest"][:2]], ["w119", "w118"])
        self.assertEqual(found["newest"][-1]["text"], "w70")

    def test_only_the_warnings_that_still_apply_are_counted(self):
        """Every start records its notes about the workflow file again: those of earlier starts (before the time .lock
        names) are folded away, a note about a pause is no warning, and rows that say the same are one group. A note about
        the flow is written during a run too, and no start records it again: it still applies. Without a readable .lock
        every row but the pause notes still applies."""
        folder = fakerun.temporary("mh-scan-apply-")
        write_json(folder / "now.json", {"state": "paused"})
        write(folder / ".lock", "4242\n2026-10-09T13:49:00+02:00\n")

        def row(at, source, text, **more):
            entry = dict.fromkeys(("line", "round", "node", "step", "item"))
            entry.update(at=at, source=source, where="", text=text)
            entry.update(more)
            return entry

        work = "solver-001: Work files not copied (links, special or > 20 MB): ['ff_13_5.npz']"
        rows = [
            row("2026-10-08T20:23:55+02:00", "file", "models.researcher.effort ultra ...", where="models.researcher.effort", line=144),
            row("2026-10-09T08:00:00+02:00", "step", "solver-001: Resumed (stopped: you paused the run (Ctrl+C, Pause, SIGTERM "
                "or a closed terminal)): the harness was started again", round=1, item="13", step="evaluation"),
            row("2026-10-09T08:25:28+02:00", "step", work, round=1, item="07", step="evaluation"),
            row("2026-10-09T10:00:00+02:00", "flow", "another run.py (pid 51773) runs the flow research"),
            row("2026-10-09T13:27:46+02:00", "call", "The proposer call ended with these findings of its CLI", where="/r/rounds/02/proposal/call-002"),
            row("2026-10-09T13:49:00+02:00", "file", "steps.find_papers.ultracode applies only to Claude Code: ignored",
                where="steps.find_papers.ultracode", line=680),
        ]
        write(folder / "warnings.jsonl", "".join(json.dumps(item) + "\n" for item in rows))
        found = scan.run_state(folder)["warnings"]
        self.assertEqual(
            (found["count"], found["total"], found["earlier"]["count"], found["notes"]["count"]), (4, 6, 1, 1)
        )
        self.assertEqual(found["since"], "2026-10-09T13:49:00+02:00")
        self.assertEqual([group["source"] for group in found["newest"]], ["file", "call", "flow", "step"])
        self.assertEqual([group["source"] for group in found["earlier"]["newest"]], ["file"])
        self.assertEqual(found["notes"]["newest"][0]["item"], "13")
        # The same row again: one group, counted once, with when it was first and last recorded.
        rows.append(row("2026-10-09T14:00:00+02:00", "step", work, round=1, item="07", step="evaluation"))
        # A harness run that was resumed after run.py was killed: that is a warning.
        rows.append(row("2026-10-09T14:01:00+02:00", "step", "solver-001: Resumed (it did not end properly): the harness was "
                        "started again", round=2, item="03", step="evaluation"))
        write(folder / "warnings.jsonl", "".join(json.dumps(item) + "\n" for item in rows))
        found = scan.run_state(folder)["warnings"]
        self.assertEqual((found["count"], found["total"], found["notes"]["count"]), (5, 8, 1))
        repeated = next(group for group in found["newest"] if group["text"] == work)
        self.assertEqual(
            (repeated["count"], repeated["first"], repeated["last"], repeated["at"]),
            (2, "2026-10-09T08:25:28+02:00", "2026-10-09T14:00:00+02:00", "2026-10-09T14:00:00+02:00"),
        )
        self.assertEqual(found["newest"][0]["text"][:30], "solver-001: Resumed (it did no")
        # Without a .lock (or with one whose time cannot be read) the notes of every start apply.
        for lock in (None, "4242\n"):
            with self.subTest(lock=lock):
                if lock is None:
                    (folder / ".lock").unlink(missing_ok=True)
                else:
                    write(folder / ".lock", lock)
                found = scan.run_state(folder)["warnings"]
                self.assertEqual((found["count"], found["earlier"]["count"], found["since"]), (6, 0, None))

    def test_an_empty_or_missing_folder_holds_no_run(self):
        for folder in (
            fakerun.temporary("mh-scan-empty-"),
            fakerun.temporary("mh-scan-none-") / "gone",
            "",
            None,
        ):
            with self.subTest(folder=folder):
                state = scan.run_state(folder)
                self.assertEqual(
                    (state["exists"], state["format"], state["now"], state["flow"]),
                    (False, None, None, None),
                )
                self.assertEqual(
                    (state["after_round"], state["rounds"], state["handover"]), (None, [], None)
                )
                self.assertEqual(
                    state["warnings"],
                    {
                        "count": 0,
                        "total": 0,
                        "since": None,
                        "newest": [],
                        "earlier": {"count": 0, "newest": []},
                        "notes": {"count": 0, "newest": []},
                    },
                )
                self.assertEqual(
                    (state["pausing"], state["pause_after"], state["lock_pid"]), (None, None, None)
                )
                self.assertEqual(state["folder"], str(folder or ""))

    def test_a_run_of_the_old_format_is_not_a_run_of_this_one(self):
        folder = make_v1(fakerun.temporary("mh-scan-v1-"), after=1, rounds=10)
        state = scan.run_state(folder)
        self.assertEqual((state["exists"], state["format"]), (False, 1))
        self.assertEqual((state["after_round"], state["rounds"], state["now"]), (1, [], None))
        self.assertIsNone(state["old_format_next_to_it"])  # it is itself the old run
        # With a now.json it is a run of this version, whatever else is in the folder.
        write_json(folder / "now.json", {"state": "paused", "after_round": 3})
        state = scan.run_state(folder)
        self.assertEqual((state["exists"], state["format"], state["after_round"]), (True, 2, 3))
        # A run.json that says version 2 is no old run either.
        other = fakerun.temporary("mh-scan-v2only-")
        write_json(other / "run.json", {"version": 2, "id": "x"})
        self.assertEqual(
            (scan.run_state(other)["exists"], scan.run_state(other)["format"]), (False, None)
        )

    def test_a_run_of_the_old_format_next_to_an_empty_folder_is_named(self):
        parent = fakerun.temporary("mh-scan-next-")
        make_v1(parent / "tcs", after=2, rounds=10)
        make_v1(parent / "tcs-later", after=5, rounds=10)
        (parent / "notes").mkdir()
        for records in (parent / "tcs2", parent / "tcs2" / ""):
            self.assertEqual(
                scan.run_state(records)["old_format_next_to_it"],
                {"folder": str(parent / "tcs"), "after_round": 2, "rounds": 10},
            )
        (parent / "tcs2").mkdir()
        self.assertEqual(scan.run_state(parent / "tcs2")["old_format_next_to_it"]["after_round"], 2)
        # Not when the folder holds a run of its own, nor when it is itself the old run.
        write_json(parent / "tcs2" / "now.json", {"state": "paused"})
        self.assertIsNone(scan.run_state(parent / "tcs2")["old_format_next_to_it"])
        self.assertIsNone(scan.run_state(parent / "tcs")["old_format_next_to_it"])
        # A neighbour without a paused.json has no figures.
        (parent / "tcs" / "paused.json").unlink()
        (parent / "tcs-later" / "paused.json").unlink()
        shutil.rmtree(parent / "tcs2")
        self.assertEqual(
            scan.run_state(parent / "tcs2")["old_format_next_to_it"],
            {"folder": str(parent / "tcs"), "after_round": None, "rounds": None},
        )

    @needs_flock
    def test_a_search_that_runs_and_one_that_was_killed(self):
        records, _ = running_copy()
        holder = Holder(records)
        try:
            state = scan.run_state(records)
        finally:
            holder.close()
        self.assertEqual(state["now"]["state"], "running")
        self.assertEqual(state["lock_pid"], str(os.getpid()))
        # round 2 is at work: round 1 is the last that is over
        self.assertEqual(state["after_round"], 1)
        # now.json still says running, but no run.py holds the lock
        killed = scan.run_state(records)
        self.assertEqual((killed["now"]["state"], killed["lock_pid"]), ("running", None))

    def test_after_round_is_now_jsons_else_worked_out(self):
        expected = [
            ({"state": "paused", "after_round": 4, "round": 5}, 4),
            ({"state": "paused", "after_round": 0, "round": 1}, 0),
            ({"state": "paused", "round": 1}, None),
            ({"state": "running", "round": 3}, 2),
            ({"state": "running", "round": 1}, 0),
            ({"state": "running", "round": None}, None),
            ({"state": "finished", "round": 4}, 4),
            ({"state": "finished", "round": None}, None),
            ({"state": "running", "round": True}, None),
        ]
        folder = fakerun.temporary("mh-scan-after-")
        for now, after in expected:
            with self.subTest(now=now):
                write_json(folder / "now.json", now)
                self.assertEqual(scan.run_state(folder)["after_round"], after)

    def test_a_planned_pause_and_a_pause_in_progress_are_passed_on(self):
        records = search_of("paused", build_paused)
        folder = fakerun.copy_of(shared("paused", build_paused)) / "runs" / "search"
        write_json(folder / "pause-after.json", {"round": 3, "at": "2026-10-07T09:12:03+02:00"})
        write_json(folder / "pausing.json", {"kind": "stopped", "detail": "you paused", "at": "t"})
        state = scan.run_state(folder)
        self.assertEqual(state["pause_after"]["round"], 3)
        self.assertEqual(state["pausing"]["kind"], "stopped")
        self.assertIsNone(scan.run_state(records)["pause_after"])
        for odd in ("[]", "null", '"stopped"', "5", '{"kind": "stopp'):
            write(folder / "pausing.json", odd)
            self.assertIsNone(scan.run_state(folder)["pausing"], odd)

    def test_damaged_files_give_nothing_instead_of_an_error(self):
        records = search_of("finished", build_finished, copy=True)
        for name in ("now.json", "run.json", "rounds/index.json", "warnings.jsonl"):
            write(records / name, '{"state": "runn')
        state = scan.run_state(records)
        self.assertEqual(
            (state["exists"], state["format"], state["now"], state["flow"]), (True, 2, None, None)
        )
        self.assertEqual((state["rounds"], state["after_round"]), ([], None))
        self.assertEqual(
            (state["warnings"]["count"], state["warnings"]["total"], state["warnings"]["newest"]), (0, 0, [])
        )
        for odd in (
            "[]",
            "null",
            "5",
            '"x"',
            '{"rounds": 5}',
            '{"rounds": [1, "a", {"round": 3}]}',
        ):
            write(records / "rounds" / "index.json", odd)
            write(records / "now.json", odd)
            self.assertTrue(
                all(isinstance(entry, dict) for entry in scan.run_state(records)["rounds"]), odd
            )


class RunIndexTests(unittest.TestCase):
    def test_the_run_json_names_the_run(self):
        records = search_of("finished", build_finished)
        run = read(records / "run.json")
        self.assertEqual(
            scan.run_index(records),
            {run["id"]: {"dir": str(records), "flow": "search", "format": 2}},
        )

    def test_a_run_of_the_old_format_has_format_1(self):
        folder = make_v1(fakerun.temporary("mh-scan-index-"))
        self.assertEqual(
            scan.run_index(folder),
            {"5b87c5353d4c469ea8e8c1ba567d2f85": {"dir": str(folder), "flow": None, "format": 1}},
        )

    def test_no_run_json_or_a_damaged_one_gives_nothing(self):
        folder = fakerun.temporary("mh-scan-noindex-")
        for odd in (None, "{", "[]", "null", '{"version": 2}', '{"id": ""}', '{"id": 5}'):
            if odd is not None:
                write(folder / "run.json", odd)
            with self.subTest(odd=odd):
                self.assertEqual(scan.run_index(folder), {})
        self.assertEqual(scan.run_index(folder / "missing"), {})
        self.assertEqual(scan.run_index(""), {})


# ------------------------------------------------------------------------- the runs folder (History)
def make_v2(folder, now, created="2001-10-01T10:00:00+00:00", **files):
    """A run of this version made by hand: its now.json, a run.json with "created", and `files`
    ({path inside the folder: JSON value})."""
    write_json(folder / "now.json", now)
    run = {"version": 2, "id": folder.name, "flow": "search", "created": created, "workflow": "/w/x.yaml"}
    write_json(folder / "run.json", run)
    for name, value in files.items():
        write_json(folder / name, value)
    return folder


class RunsFolderTests(unittest.TestCase):
    """The History page (scan.runs, run_entry, run_folder, run_view) and the facts of Cancel's marker
    (where_it_stands): every run of the runs folder, each with one word for its state, newest first,
    and nothing else of the folder."""

    def test_a_real_search_and_the_marker_cancel_wrote(self):
        records = search_of("paused", build_paused, copy=True)
        entry = scan.run_entry(records, current=True)
        self.assertEqual(
            (entry["name"], entry["format"], entry["state"], entry["current"]), ("search", 2, "paused", True)
        )
        self.assertEqual([row["round"] for row in entry["rounds"]], [1])
        self.assertEqual((entry["rounds"][0]["problems"], entry["after_round"]), (2, 1))
        self.assertEqual(entry["created"], read(records / "run.json")["created"])
        marker = {"at": "2026-10-08T18:00:00+02:00", "by": "web UI", "after_round": 1, "state": "paused (requested)"}
        self.assertEqual(scan.where_it_stands(records), {"after_round": 1, "state": "paused (requested)"})
        write_json(records / "cancelled.json", marker)
        self.assertEqual((scan.cancelled(records), scan.run_state(records)["cancelled"]), (marker, marker))
        self.assertEqual(scan.run_entry(records)["state"], "cancelled")
        for odd in ("[]", "null", "{", '"x"'):
            write(records / "cancelled.json", odd)
            self.assertIsNone(scan.run_state(records)["cancelled"], odd)
            self.assertEqual(scan.run_entry(records)["state"], "paused", odd)

    @needs_flock
    def test_each_run_has_one_word_for_its_state(self):
        parent = fakerun.temporary("mh-scan-words-")
        expected = {  # now.json -> (state, after_round)
            "finished": ({"state": "finished", "round": 3}, "finished", 3),
            "planned": ({"state": "paused", "reason": "requested", "round": 2, "after_round": 2}, "paused", 2),
            "blocked": ({"state": "paused", "reason": "blocked", "round": 2, "after_round": 1}, "blocked", 1),
            "interrupted": (
                {"state": "paused", "reason": "interrupted", "round": 2, "after_round": 1}, "interrupted", 1
            ),
            "odd-reason": ({"state": "paused", "reason": "new", "round": 1}, "paused", None),
            "killed": ({"state": "running", "round": 2}, "stopped", 1),
            "damaged": ("{", "paused", None),
        }
        for name, (now, _, _) in expected.items():
            folder = make_v2(parent / name, {} if isinstance(now, str) else now)
            if isinstance(now, str):
                write(folder / "now.json", now)
        make_v1(parent / "old", after=4)
        for name, (_, word, after) in expected.items():
            with self.subTest(run=name):
                entry = scan.run_entry(parent / name)
                self.assertEqual((entry["format"], entry["state"], entry["after_round"]), (2, word, after))
        old = scan.run_entry(parent / "old")
        self.assertEqual((old["format"], old["state"], old["now"], old["after_round"]), (1, "old", None, 4))
        # Cancelled, unless a run.py works in it again: running, whatever the files say.
        write_json(parent / "blocked" / "cancelled.json", {"at": "t", "by": "web UI"})
        self.assertEqual(scan.run_entry(parent / "blocked")["state"], "cancelled")
        for name in ("blocked", "finished", "old"):
            holder = Holder(parent / name)
            try:
                entry = scan.run_entry(parent / name)
            finally:
                holder.close()
            self.assertEqual((entry["state"], entry["lock_pid"]), ("running", str(os.getpid())), name)
        self.assertIsNone(scan.run_entry(parent / "finished")["lock_pid"])

    def test_newest_first_by_created_then_by_name_and_an_unknown_time_last(self):
        parent = fakerun.temporary("mh-scan-order-")
        now = {"state": "finished", "round": 1}
        make_v2(parent / "a", now, created="2001-01-02T00:00:00+00:00")
        make_v2(parent / "b", now, created="2001-01-02T02:00:00+02:00")  # the same moment as a
        make_v2(parent / "c", now, created="2001-01-03T00:00:00Z")
        make_v2(parent / "d", now, created="not a time")
        make_v2(parent / "e", now)
        write_json(parent / "e" / "run.json", {"version": 2, "id": "e"})  # no "created": its folder's
        found = scan.runs(parent)
        self.assertEqual([entry["name"] for entry in found], ["e", "c", "b", "a", "d"])
        self.assertEqual((found[1]["created"], found[-1]["created"]), ("2001-01-03T00:00:00Z", "not a time"))
        self.assertEqual((scan.runs(""), scan.runs(parent / "missing")), ([], []))

    def test_only_the_runs_of_the_folder_are_listed_and_reached_by_name(self):
        parent = fakerun.temporary("mh-scan-only-")
        current = make_v2(parent / "tcs3", {"state": "paused", "reason": "requested", "round": 1, "after_round": 1})
        make_v1(parent / "tcs")
        research = parent / "research"
        write_json(research / "now.json", {"state": "finished"})  # only being named keeps it out
        write_json(research / "20261008-101500" / "now.json", {"state": "finished"})
        write(parent / "notes" / "readme.txt", "notes")
        (parent / "empty").mkdir()
        write_json(parent / "v2-only" / "run.json", {"version": 2, "id": "x"})
        write(parent / "launch.log", "log")
        os.symlink(current, parent / "link")
        found = scan.runs(parent, parent / "x" / ".." / "tcs3", skip=[research])
        self.assertEqual({entry["name"]: entry["current"] for entry in found}, {"tcs": False, "tcs3": True})
        self.assertIn("research", [entry["name"] for entry in scan.runs(parent)])
        self.assertTrue(scan.is_run(current) and scan.is_run(parent / "tcs"))
        for folder in (parent / "notes", parent / "empty", parent / "v2-only", parent / "launch.log",
                       parent / "missing", "", None):
            self.assertFalse(scan.is_run(folder), folder)
        self.assertEqual(scan.run_folder(parent, "tcs3", [research]), str(current))
        self.assertEqual(scan.run_folder(parent, "tcs", [research]), str(parent / "tcs"))
        for bad in ("", ".", "..", "../%s/tcs3" % parent.name, str(current), "tcs3/", "TCS3", "research",
                    "notes", "empty", "v2-only", "launch.log", "link", "missing", None):
            self.assertIsNone(scan.run_folder(parent, bad, [research]), bad)
        self.assertIsNone(scan.run_folder("", "tcs3"))

    def test_the_figures_of_each_round_that_has_them(self):
        parent = fakerun.temporary("mh-scan-figures-")
        evaluation = {"problems": 4, "solved": 2, "pass": 1, "pass_with_fix": 1, "partial": 1, "reject": 1,
                      "harness_failures": 0, "discarded": 0, "limit_exceeded": 1, "tokens_weighted": 12.5,
                      "seconds": 30.25, "expected_performance": 0.583, "performance_answer": 0.5,
                      "performance_proof": 0.667, "expected_cost": 1000.5, "expected_cost_usd": 0.002,
                      "calls": 9, "cost_by_problem": {"p1": 1000.5}}  # a mapping: no figure of History
        figures = dict({key: evaluation[key] for key in scan.FIGURES}, round=1)
        index = {
            "rounds": [
                {"round": 1, "summary": {"evaluation": evaluation}},
                {"round": 2, "summary": {}},  # no evaluation yet: no figures
                {"round": 3, "summary": {"judge_all": {"problems": 4, "solved": "x", "pass": True}}},
                "odd",
                5,
                {"round": "a", "summary": []},
                {"summary": {"evaluation": {"problems": 1}}},
            ]
        }
        folder = make_v2(parent / "run", {"state": "paused", "after_round": 3}, **{"rounds/index.json": index})
        rows = scan.run_entry(folder)["rounds"]
        self.assertEqual([row["round"] for row in rows], [1, 3, None])
        self.assertEqual(rows[0], figures)
        self.assertEqual(sorted(rows[1]), sorted(figures))
        self.assertEqual((rows[1]["problems"], rows[1]["solved"], rows[1]["pass"], rows[1]["seconds"]), (4, None, None, None))
        # A run of the old format: rounds.json's challenger_scores, by iteration.
        old = make_v1(parent / "old")
        scores = [{"iteration": 1, "challenger_scores": evaluation}, {"iteration": 2, "challenger_scores": None},
                  "x", {"iteration": 3}]
        write_json(old / "rounds.json", scores)
        self.assertEqual(scan.run_entry(old)["rounds"], [figures])
        for odd in ("{", "[]", "null", '{"rounds": 5}', '{"rounds": [1, "a"]}', "[1, {}]"):
            write(folder / "rounds" / "index.json", odd)
            write(old / "rounds.json", odd)
            self.assertEqual((scan.run_entry(folder)["rounds"], scan.run_entry(old)["rounds"]), ([], []), odd)

    def test_created_and_the_last_activity(self):
        parent = fakerun.temporary("mh-scan-times-")
        folder = make_v2(parent / "run", {"state": "finished", "round": 1}, created="2026-10-05T19:43:00+00:00",
                         **{"rounds/index.json": {"rounds": []}})
        os.utime(folder / "now.json", (1_000_000_000, 1_000_000_000))
        os.utime(folder / "rounds" / "index.json", (1_100_000_000, 1_100_000_000))
        entry = scan.run_entry(folder)
        self.assertEqual((entry["created"], entry["workflow"]), ("2026-10-05T19:43:00+00:00", "/w/x.yaml"))
        self.assertEqual(entry["last"], scan._iso(1_100_000_000))
        old = make_v1(parent / "old")  # no "created": when its folder was made
        os.utime(old / "paused.json", (1_200_000_000, 1_200_000_000))
        entry = scan.run_entry(old)
        self.assertLess(abs(scan._seconds(entry["created"]) - time.time()), 600)
        self.assertEqual((entry["last"], entry["workflow"]), (scan._iso(1_200_000_000), None))
        (old / "paused.json").unlink()
        os.utime(old, (1_300_000_000, 1_300_000_000))
        self.assertEqual(scan.run_entry(old)["last"], scan._iso(1_300_000_000), "the folder's own")

    def test_where_a_run_stands_for_the_cancel_marker(self):
        parent = fakerun.temporary("mh-scan-stands-")
        cases = [
            ({"state": "paused", "reason": "interrupted", "round": 2, "after_round": 1}, 1, "paused (interrupted)"),
            ({"state": "finished", "round": 3}, 3, "finished"),
            ({"state": "running", "round": 2}, 1, "running"),
            ({}, None, "unknown"),
        ]
        for number, (now, after, words) in enumerate(cases):
            folder = make_v2(parent / str(number), now)
            self.assertEqual(scan.where_it_stands(folder), {"after_round": after, "state": words}, now)
        old = make_v1(parent / "old", after=2)
        self.assertEqual(scan.where_it_stands(old), {"after_round": 2, "state": "old format"})

    def test_the_view_is_the_run_index_or_a_table_of_the_old_format(self):
        records = search_of("finished", build_finished)
        index = (records / "rounds" / "index.md").read_text(encoding="utf-8")
        self.assertEqual(scan.run_view(records, "runs/search"), {"format": 2, "markdown": index})
        parent = fakerun.temporary("mh-scan-view-")
        bare = make_v2(parent / "bare", {"state": "running", "round": 1})
        self.assertEqual(scan.run_view(bare, "x"), {"format": 2, "markdown": ""})
        write(bare / "rounds" / "index.md", "# Run index\n" + "x" * 50)
        with mock.patch.object(scan, "TEXT_LIMIT", 20):
            text = scan.run_view(bare, "x")["markdown"]
        self.assertEqual(text, "# Run index\nxxxxxxxx\n\n(index.md has 62 bytes; the first 20 are shown.)\n")
        old = make_v1(parent / "tcs", after=1, rounds=10)
        scores = {"problems": 20, "solved": 10, "pass": 9, "reject": 1, "limit_exceeded": 10}
        write_json(old / "rounds.json", [{"iteration": 1, "challenger_scores": scores}])
        view = scan.run_view(old, "runs/tcs")
        self.assertEqual(view["format"], 1)
        lines = view["markdown"].splitlines()
        self.assertEqual(lines[0], "# A run of the old format: runs/tcs")
        self.assertIn("Paused after round 1 of 10 (stop_after).", lines)
        table = ["| round | problems | solved | pass | reject | limit_exceeded |", "|---|---|---|---|---|---|",
                 "| 1 | 20 | 10 | 9 | 1 | 10 |"]
        self.assertEqual(lines[-3:], table)
        (old / "paused.json").unlink()
        (old / "rounds.json").unlink()
        text = scan.run_view(old, "runs/tcs")["markdown"]
        self.assertNotIn("Paused", text)
        self.assertTrue(text.endswith("## Rounds\nrounds.json lists no round.\n"))

    def test_an_old_run_that_a_run_beside_it_was_imported_from(self):
        """A run of the old format that a run of this version beside it was imported from (its
        run.json's imported.from_run, however the path is spelled) is no run to import next to an
        empty folder any more, and its view names the run it was imported as."""
        parent = fakerun.temporary("mh-scan-imported-")
        old = make_v1(parent / "tcs", after=1, rounds=10)
        copy = make_v2(parent / "tcs2", {"state": "paused", "after_round": 1})
        write_json(copy / "cancelled.json", {"at": "2026-10-08T18:00:00+02:00", "by": "web UI"})
        run = read(copy / "run.json")
        self.assertEqual(scan.run_state(parent / "tcs3")["old_format_next_to_it"]["folder"], str(old))
        write_json(copy / "run.json", dict(run, imported={"from_run": str(parent / "tcs2" / ".." / "tcs")}))
        self.assertIsNone(scan.run_state(parent / "tcs3")["old_format_next_to_it"])
        lines = scan.run_view(old, "runs/tcs")["markdown"].splitlines()
        self.assertEqual(lines[2], "run.py cannot continue it. It was imported as **tcs2**: "
                                   "`runner/import_v1_run.py` copied it into that run of this version.")
        # Another run of the old format beside them, not imported, is still named.
        later = make_v1(parent / "tcs-later", after=5)
        self.assertEqual(scan.run_state(parent / "tcs3")["old_format_next_to_it"]["folder"], str(later))
        shutil.rmtree(later)
        # An import record that names nothing (or something else) counts for nothing, and so does
        # one in a folder that holds no run (an import that stopped half-way has no now.json).
        for odd in ("x", None, {"from_run": 5}, {"from_run": ""}, {"from_run": str(parent / "missing")}):
            write_json(copy / "run.json", dict(run, imported=odd))
            self.assertEqual(scan.run_state(parent / "tcs3")["old_format_next_to_it"]["folder"], str(old), odd)
        write_json(parent / "tcs2.importing" / "run.json", dict(run, imported={"from_run": str(old)}))
        self.assertEqual(scan.run_state(parent / "tcs3")["old_format_next_to_it"]["folder"], str(old))
        self.assertIn("copies it into a records folder", scan.run_view(old, "runs/tcs")["markdown"])


# ----------------------------------------------------------------------------------- rounds_view
class RoundsViewTests(unittest.TestCase):
    def test_a_finished_search_is_its_index_plus_exists_and_live(self):
        records = search_of("finished", build_finished)
        index = read(records / "rounds" / "index.json")
        view = scan.rounds_view(records, LOOPS)
        self.assertEqual(view.pop("exists"), True)
        self.assertIsNone(view.pop("live"))
        self.assertEqual(sorted(view), sorted(index))
        for key in index:
            if key != "tables":
                self.assertEqual(view[key], index[key], key)
        table = view["tables"]["evaluation"]
        self.assertEqual(table["columns"], ["category", "tokens_weighted", "seconds"])
        for identifier in item_ids(records):
            for number in ("1", "2"):
                cell = table["items"][identifier][number]
                written = index["tables"]["evaluation"]["items"][identifier][number]
                # The real run warned about some of its problems (a sandbox that is off): a count.
                self.assertEqual({k: v for k, v in cell.items() if k != "warnings"}, written)
                self.assertEqual(
                    cell["folder"], "%02d/evaluation/problem_%s" % (int(number), identifier)
                )
        self.assertEqual(view["other"]["handover"]["2"]["folder"], "02/handover")

    def test_the_folder_read_is_the_one_named_even_when_the_run_was_copied(self):
        records = search_of("finished", build_finished, copy=True)
        # old paths
        self.assertNotEqual(read(records / "rounds" / "index.json")["records"], str(records))
        view = scan.rounds_view(records)
        self.assertEqual(
            (view["records"], view["rounds_folder"]), (str(records), str(records / "rounds"))
        )

    def test_the_index_itself_is_never_changed(self):
        records = search_of("finished", build_finished, copy=True)
        warned = {
            "at": "t",
            "source": "step",
            "where": "w",
            "line": None,
            "round": 1,
            "node": "evaluate",
            "step": "evaluation",
            "item": item_ids(records)[0],
            "text": "a warning",
        }
        with open(records / "warnings.jsonl", "a", encoding="utf-8") as stream:
            stream.write(json.dumps(warned) + "\n")
        first = scan.rounds_view(records, LOOPS)
        again = scan.rounds_view(records, LOOPS)
        cell = first["tables"]["evaluation"]["items"][warned["item"]]["1"]
        self.assertGreaterEqual(cell["warnings"], 1)
        self.assertNotIn(
            "warnings",
            read(records / "rounds" / "index.json")["tables"]["evaluation"]["items"][
                warned["item"]
            ]["1"],
        )
        self.assertEqual(first, again)

    def test_a_note_about_a_pause_marks_no_cell(self):
        records = search_of("finished", build_finished, copy=True)
        first, second = item_ids(records)[:2]

        def counts():
            cells = scan.rounds_view(records, LOOPS)["tables"]["evaluation"]["items"]
            return [cells[item]["1"].get("warnings", 0) for item in (first, second)]

        before = counts()
        rows = [
            (first, "solver-001: Resumed (stopped: you paused the run (Ctrl+C, Pause, SIGTERM or a closed terminal)): the "
                    "harness was started again"),
            (first, "%s/solver-001: Resumed (stopped: the usage limit): the harness was started again" % first),
            (second, "solver-001: Work files not copied (links, special or > 20 MB): ['ff_13_5.npz']"),
        ]
        with open(records / "warnings.jsonl", "a", encoding="utf-8") as stream:
            for item, text in rows:
                entry = {"at": "2026-10-09T08:25:28+02:00", "source": "step", "where": "", "round": 1, "node": "evaluate",
                         "step": "evaluation", "item": item, "text": text}  # fmt: skip
                stream.write(json.dumps(entry) + "\n")
        self.assertEqual(counts(), [before[0], before[1] + 1])

    def test_warnings_are_counted_per_item_and_round(self):
        records = search_of("finished", build_finished, copy=True)
        first, second = item_ids(records)[:2]

        def counts():
            cells = scan.rounds_view(records, LOOPS)["tables"]["evaluation"]["items"]
            return [
                cells[item][number].get("warnings", 0)
                for item in (first, second)
                for number in ("1", "2")
            ]

        before = counts()
        entries = [
            (1, first),
            (1, first),
            (2, first),
            (2, second),
            (3, first),
            (2, None),
            (None, first),
        ]
        with open(records / "warnings.jsonl", "a", encoding="utf-8") as stream:
            for number, item in entries:
                stream.write(
                    json.dumps({"at": "t", "round": number, "item": item, "text": "w"}) + "\n"
                )
        # first/round 1: two more, first/round 2: one, second/round 2: one; round 3 is no column.
        self.assertEqual([after - was for after, was in zip(counts(), before)], [2, 1, 0, 1])

    def test_without_an_index_the_answer_is_built_from_what_exists(self):
        folder = fakerun.temporary("mh-scan-noindex-")
        write_json(
            folder / "now.json",
            {"state": "running", "flow": "search", "round": None, "node": "propose"},
        )
        view = scan.rounds_view(folder)
        self.assertEqual(
            view,
            {
                "flow": "search",
                "records": str(folder),
                "rounds_folder": str(folder / "rounds"),
                "rounds": [],
                "tables": {},
                "other": {},
                "exists": True,
                "live": None,
            },
        )
        write_json(folder / "run.json", {"version": 2, "id": "a", "flow": "other"})
        self.assertEqual(scan.rounds_view(folder)["flow"], "other")  # run.json names the flow first
        for folder in (fakerun.temporary("mh-scan-nowhere-"), "", None):
            view = scan.rounds_view(folder, LOOPS)
            self.assertEqual(
                (view["exists"], view["rounds"], view["live"]), (False, [], None), folder
            )
            self.assertEqual(view["tables"], {})

    def test_a_search_that_began_has_a_view_of_no_rounds(self):
        view = scan.rounds_view(search_of("blocked", build_blocked), LOOPS)
        self.assertEqual(
            (view["exists"], view["rounds"], view["tables"], view["live"]), (True, [], {}, None)
        )
        self.assertEqual(view["state"]["reason"], "blocked")

    def test_an_index_of_the_wrong_shape_is_the_empty_view(self):
        records = search_of("finished", build_finished, copy=True)
        for odd in ("[]", "null", "{", '{"rounds": 5, "tables": [], "other": "x"}'):
            write(records / "rounds" / "index.json", odd)
            view = scan.rounds_view(records, LOOPS)
            self.assertEqual((view["rounds"], view["tables"], view["other"]), ([], {}, {}), odd)

    # --- the round that is at work
    @needs_flock
    def test_a_round_at_work_has_a_cell_per_problem(self):
        records, ids = running_copy()
        scored, solving, judging, queued = ids
        holder = Holder(records)
        try:
            view = scan.rounds_view(records, LOOPS)
        finally:
            holder.close()
        live = view["live"]
        self.assertEqual(
            (live["round"], live["step"], live["folder"]), (2, "evaluation", "02/evaluation")
        )
        self.assertEqual(list(live["items"]), ids)  # in the order of items.json
        cells = live["items"]
        table = view["tables"]["evaluation"]["items"][scored][
            "2"
        ]  # the index still holds the old figures
        marker = read(records / "rounds" / "02" / "evaluation" / ("problem_%s.json" % scored))
        self.assertEqual(
            cells[scored],
            {
                "state": "scored",
                "folder": "02/evaluation/problem_" + scored,
                "category": table["category"],
                "score": marker["outputs"]["result"]["score"],  # the step that gives the category
                "tokens_weighted": table["tokens_weighted"],
                "seconds": table["seconds"],
                "calls": 1,
                "warnings": 0,
            },
        )
        cell = cells[solving]
        self.assertEqual(
            (cell["state"], cell["folder"]), ("solving", "02/evaluation/problem_" + solving)
        )
        self.assertEqual((cell["calls"], cell["warnings"]), (1, 0))
        self.assertEqual(cell["activity"], "finished")  # a plain call: the end of its event stream
        self.assertIsInstance(cell["started"], float)
        self.assertIsInstance(cell["active_seconds"], float)
        cell = cells[judging]
        self.assertEqual(
            (cell["state"], cell["activity"], cell["calls"]), ("judging", "judge attempt 1", 1)
        )
        self.assertEqual(cells[queued], {"state": "queued", "folder": None})
        json.dumps(view)

    def test_a_problem_that_was_working_when_no_run_py_holds_the_lock_is_interrupted(self):
        records, ids = running_copy()
        scored, solving, judging, queued = ids
        cells = scan.rounds_view(records, LOOPS)["live"]["items"]
        self.assertEqual(
            [cells[name]["state"] for name in ids],
            ["scored", "interrupted", "interrupted", "queued"],
        )
        self.assertEqual(cells[solving]["calls"], 1)  # what it had done stays visible
        self.assertEqual(cells[judging]["folder"], "02/evaluation/problem_" + judging)

    def test_a_problem_that_cannot_finish_a_paused_one_and_one_without_a_harness_run_yet(self):
        records, ids = running_copy()
        scored, solving, judging, queued = ids
        step = records / "rounds" / "02" / "evaluation"
        (step / ("problem_%s.json" % scored)).unlink()
        write_json(
            step / ("problem_" + scored) / "failed.json",
            {"step": "judge", "error": "judge: every attempt failed", "at": "t"},
        )
        solver = step / ("problem_" + solving) / "solver-001"
        write_json(
            solver / "state.json",
            dict(
                read(solver / "state.json"),
                status="paused",
                pause={"kind": "stopped", "detail": "you paused", "at": "t"},
            ),
        )
        shutil.rmtree(step / ("problem_" + judging) / "solver-001")  # a folder, no harness run yet
        write_json(
            records / "now.json",
            {
                "state": "paused",
                "reason": "blocked",
                "round": 2,
                "node": "evaluate",
                "step": "evaluation",
                "after_round": 1,
                "message": "m",
                "blocked": [],
            },
        )
        cells = scan.rounds_view(records, LOOPS)["live"]["items"]
        self.assertEqual(
            [cells[name]["state"] for name in ids], ["failed", "paused", "interrupted", "queued"]
        )
        self.assertEqual(cells[scored]["error"], "judge: every attempt failed")
        self.assertEqual(cells[judging]["folder"], "02/evaluation/problem_" + judging)

    def test_a_cancelled_harness_run_is_interrupted_not_failed(self):
        records, ids = running_copy()
        solver = records / "rounds" / "02" / "evaluation" / ("problem_" + ids[1]) / "solver-001"
        write_json(
            solver / "result.json",
            {"status": "infrastructure_error", "error": "Evaluation cancelled"},
        )
        write_json(
            records / "now.json",
            {"state": "paused", "reason": "interrupted", "round": 2, "step": "evaluation"},
        )
        cells = scan.rounds_view(records, LOOPS)["live"]["items"]
        self.assertEqual(cells[ids[1]]["state"], "interrupted")

    def test_the_judge_is_not_waited_for_when_the_harness_returned_no_proof(self):
        records, ids = running_copy()
        solver = records / "rounds" / "02" / "evaluation" / ("problem_" + ids[2]) / "solver-001"
        write_json(solver / "result.json", dict(read(solver / "result.json"), status="limit"))
        shutil.rmtree(records / "private" / "rounds" / "02" / "evaluation" / ("problem_" + ids[2]))
        cells = scan.rounds_view(records, LOOPS)["live"]["items"]
        self.assertEqual(cells[ids[2]]["state"], "interrupted")
        holder = Holder(records) if fcntl else None
        try:
            cells = scan.rounds_view(records, LOOPS)["live"]["items"]
        finally:
            if holder:
                holder.close()
        if holder:
            self.assertEqual(
                (cells[ids[2]]["state"], cells[ids[2]]["activity"]), ("judging", "scoring")
            )

    @needs_flock
    def test_the_words_name_the_private_step_at_work_the_judge_or_the_grader(self):
        """workflow.v3.yaml grades a campaign item with a private grader after its judge, or
        without one when the limit stopped the run and it left no ANSWER.md: the words name the
        step of the newest try in the item's private folder."""
        records, ids = running_copy()
        item = ids[2]  # its harness run returned; its judge has made a call and not answered
        private = records / "private" / "rounds" / "02" / "evaluation" / ("problem_" + item)
        solver = records / "rounds" / "02" / "evaluation" / ("problem_" + item) / "solver-001"
        holder = Holder(records)

        def words():
            return scan.rounds_view(records, LOOPS)["live"]["items"][item]["activity"]

        try:
            self.assertEqual(words(), "judge attempt 1")
            # The judge has answered and the grader works: a try with no result.json is at work.
            (private / "grader-001" / "call-001").mkdir(parents=True)
            write_json(private / "judge-001" / "result.json", {"verdict": "pass"})
            self.assertEqual(words(), "grader attempt 1")
            # Stopped at its limit with no ANSWER.md: no judge, only the grader.
            shutil.rmtree(private / "judge-001")
            write_json(solver / "result.json", dict(read(solver / "result.json"), status="limit"))
            self.assertEqual(words(), "grader attempt 1")
            shutil.rmtree(private / "grader-001")
            self.assertEqual(words(), "scoring")
        finally:
            holder.close()

    def test_a_cell_names_the_problem_its_item_is_a_run_of(self):
        """repeat() makes several runs of one problem, items <id>-<tag><n> whose base is the
        problem's id (workflow.v3.yaml): their cells carry the base, in the tables (read from each
        round's items.json, which the index does not copy) and in the round at work. An item that
        is its own problem has none."""
        records, ids = running_copy()
        for number in ("01", "02"):
            path = records / "rounds" / number / "evaluation" / "items.json"
            items = read(path)
            for entry in items:
                entry["base"] = "shared" if entry["id"] in ids[:2] else entry["id"]
            write_json(path, items)
        view = scan.rounds_view(records, LOOPS)
        expected = ["shared", "shared", None, None]
        table = view["tables"]["evaluation"]["items"]
        for number in ("1", "2"):
            self.assertEqual([table[name][number].get("base") for name in ids], expected, number)
        self.assertEqual([view["live"]["items"][name].get("base") for name in ids], expected)
        # The index itself is left as the runner wrote it.
        written = read(records / "rounds" / "index.json")["tables"]["evaluation"]["items"]
        self.assertNotIn("base", written[ids[0]]["1"])

    @needs_flock
    def test_a_failed_call_that_run_py_will_try_again_is_said_so(self):
        records, ids = running_copy()
        call = (
            records
            / "rounds"
            / "02"
            / "evaluation"
            / ("problem_" + ids[1])
            / "solver-001"
            / "call-001"
        )
        (call / "goal.json").unlink(missing_ok=True)
        write_json(
            call / "error.json", {"type": "InfrastructureError", "error": "Process exited 1"}
        )
        holder = Holder(records)
        try:
            cell = scan.rounds_view(records, LOOPS)["live"]["items"][ids[1]]
        finally:
            holder.close()
        self.assertEqual(
            (cell["state"], cell["activity"]), ("solving", "call-001 failed; waiting to try again")
        )

    @needs_flock
    def test_what_a_running_call_does_is_read_from_its_goal_or_its_event_stream(self):
        records, ids = running_copy()
        call = (
            records
            / "rounds"
            / "02"
            / "evaluation"
            / ("problem_" + ids[1])
            / "solver-001"
            / "call-001"
        )
        holder = Holder(records)

        def activity():
            return scan.rounds_view(records, LOOPS)["live"]["items"][ids[1]]["activity"]

        try:
            write_json(call / "goal.json", {"turns": [{}, {}, {}], "status": "active"})
            self.assertEqual(activity(), "goal turn 3")
            write_json(call / "goal.json", {"turns": [], "status": "active"})
            self.assertEqual(activity(), "goal starting")
            (call / "goal.json").unlink()
            events = [
                {"type": "assistant", "message": {"content": [{"type": "text", "text": "hm"}]}},
                {
                    "type": "assistant",
                    "message": {
                        "content": [
                            {
                                "type": "tool_use",
                                "id": "t1",
                                "name": "Bash",
                                "input": {"command": "pytest -x"},
                            }
                        ]
                    },
                },
            ]
            write(
                call / "stdout.jsonl",
                "".join(json.dumps(event) + "\n" for event in events) + "{not json",
            )
            # the unfinished last line is skipped
            self.assertEqual(activity(), "tool Bash: pytest -x")
            write(
                call / "stdout.jsonl",
                json.dumps(
                    {"type": "item.started", "item": {"type": "command_execution", "command": "ls"}}
                )
                + "\n",
            )
            self.assertEqual(activity(), "shell: ls")
            write(
                call / "stdout.jsonl",
                json.dumps({"type": "user"}) + "\n" + json.dumps({"type": "system"}) + "\n",
            )
            self.assertEqual(activity(), "received a tool result")
            write(call / "stdout.jsonl", "[1, 2]\n{}\n")
            self.assertEqual(activity(), "")
            (call / "stdout.jsonl").unlink()
            self.assertEqual(activity(), "")
        finally:
            holder.close()

    def test_the_loops_say_where_the_items_are(self):
        records, ids = running_copy()
        self.assertIsNone(scan.rounds_view(records, [("other", "problem")])["live"])
        # An item folder the loop's `as` does not name is a queued item.
        self.assertEqual(
            {
                cell["state"]
                for cell in scan.rounds_view(records, [("evaluation", "item")])["live"][
                    "items"
                ].values()
            },
            {"queued"},
        )
        # A loop without an `as` is the runner's default, item_<id>: none of these folders exist.
        cells = scan.rounds_view(records, [("evaluation", None)])["live"]["items"]
        self.assertEqual({cell["state"] for cell in cells.values()}, {"queued"})
        # Pairs may be lists; none given, the index's tables name the loop.
        self.assertEqual(
            scan.rounds_view(records, [["evaluation", "problem"]])["live"]["step"], "evaluation"
        )
        self.assertEqual(scan.rounds_view(records)["live"]["step"], "evaluation")
        self.assertEqual(scan.rounds_view(records, ())["live"]["items"][ids[0]]["state"], "scored")

    def test_a_round_whose_step_has_finished_has_no_live_cells(self):
        records, _ = running_copy()
        write_json(records / "rounds" / "02" / "evaluation.json", {"status": "done", "outputs": {}})
        self.assertIsNone(scan.rounds_view(records, LOOPS)["live"])
        # nor has a flow that is finished, or one with no round yet
        records, _ = running_copy()
        write_json(records / "now.json", {"state": "finished", "round": 2})
        self.assertIsNone(scan.rounds_view(records, LOOPS)["live"])
        write_json(records / "now.json", {"state": "running", "round": None})
        self.assertIsNone(scan.rounds_view(records, LOOPS)["live"])
        write_json(records / "now.json", {"state": "running", "round": 7})  # a round with no folder
        self.assertIsNone(scan.rounds_view(records, LOOPS)["live"])

    def test_the_step_now_json_names_is_the_one_at_work(self):
        records, ids = running_copy()
        copy = records / "rounds" / "02"
        shutil.copytree(copy / "evaluation", copy / "second")  # a second loop with the same items
        write_json(records / "now.json", {"state": "running", "round": 2, "step": "second"})
        self.assertEqual(
            scan.rounds_view(records, [("evaluation", "problem"), ("second", "problem")])["live"][
                "step"
            ],
            "second",
        )
        write_json(records / "now.json", {"state": "running", "round": 2, "step": "evaluation"})
        self.assertEqual(
            scan.rounds_view(records, [("second", "problem"), ("evaluation", "problem")])["live"][
                "step"
            ],
            "evaluation",
        )

    def test_an_item_without_an_id_is_named_by_its_place(self):
        records, _ = running_copy()
        step = records / "rounds" / "02" / "evaluation"
        write_json(step / "items.json", ["a text", {"file": "x"}, {"id": "same"}, {"id": "SAME"}])
        (step / "problem_001").mkdir()
        write_json(step / "problem_001.json", {"status": "done", "outputs": {}})
        cells = scan.rounds_view(records, LOOPS)["live"]["items"]
        # The runner leaves out the second of two ids whose folders differ only by case.
        self.assertEqual(list(cells), ["001", "002", "same"])
        self.assertEqual(cells["001"]["state"], "scored")
        self.assertEqual(cells["002"]["state"], "queued")

    def test_a_problem_whose_files_are_odd_is_one_unreadable_cell_not_a_blank_page(self):
        records, ids = running_copy()
        step = records / "rounds" / "02" / "evaluation"
        write(step / ("problem_%s.json" % ids[0]), '{"status": "done", "outputs": 5}')
        write(step / ("problem_" + ids[1]) / "solver-001" / "state.json", "[[[")
        write(step / ("problem_" + ids[2]) / "failed.json", "null")
        cells = scan.rounds_view(records, LOOPS)["live"]["items"]
        self.assertEqual(len(cells), 4)
        self.assertEqual(cells[ids[0]]["state"], "scored")
        self.assertIsNone(cells[ids[0]]["category"])

    def test_the_figures_of_a_scored_problem_come_from_its_marker(self):
        records, ids = running_copy()
        step = records / "rounds" / "02" / "evaluation"
        write_json(
            step / ("problem_%s.json" % ids[0]),
            {
                "status": "done",
                "id": ids[0],
                "outputs": {
                    "solver": {
                        "status": "ok",
                        "calls": 4,
                        "seconds": 12.5,
                        "tokens": {"weighted": 99.5, "total": 7},
                    },
                    "verdict": {"category": "PASS_WITH_FIX"},
                    "result": {"category": "REJECT", "score": 0},
                },
            },
        )
        cell = scan.rounds_view(records, LOOPS)["live"]["items"][ids[0]]
        # the later step's category wins: result after verdict
        self.assertEqual(
            (cell["category"], cell["tokens_weighted"], cell["seconds"], cell["calls"]),
            ("REJECT", 99.5, 12.5, 4),
        )
        write_json(
            step / ("problem_%s.json" % ids[0]),
            {"status": "done", "outputs": {"solver": {"status": "limit"}}},
        )
        cell = scan.rounds_view(records, LOOPS)["live"]["items"][ids[0]]
        self.assertEqual(
            (cell["state"], cell["category"], cell["tokens_weighted"]), ("scored", None, None)
        )

    def test_warnings_of_a_problem_at_work_are_counted_in_its_cell(self):
        records, ids = running_copy()
        with open(records / "warnings.jsonl", "a", encoding="utf-8") as stream:
            for number, item in ((2, ids[1]), (2, ids[1]), (1, ids[1]), (2, ids[0])):
                stream.write(
                    json.dumps({"at": "t", "round": number, "item": item, "text": "w"}) + "\n"
                )
        cells = scan.rounds_view(records, LOOPS)["live"]["items"]
        self.assertEqual(
            (cells[ids[1]]["warnings"], cells[ids[0]]["warnings"], cells[ids[2]]["warnings"]),
            (2, 1, 0),
        )


# ------------------------------------------------------------------------------- research
class ResearchTests(unittest.TestCase):
    def test_a_finished_session(self):
        base, papers, session = research_of("research", build_research)
        found = scan.research_state(base, papers)
        self.assertEqual(sorted(found), ["papers", "restored", "session", "sessions"])
        self.assertIsNone(found["restored"])
        self.assertEqual(
            found["sessions"], [{"folder": str(session), "format": 2, "state": "finished"}]
        )
        shown = found["session"]
        self.assertEqual(
            sorted(shown),
            sorted(
                [
                    "folder",
                    "format",
                    "state",
                    "started",
                    "ended",
                    "task",
                    "keep_top",
                    "model",
                    "call",
                    "reason",
                    "message",
                    "interruption",
                    "result",
                    "live",
                    "warnings",
                    "findings",
                ]
            ),
        )
        self.assertEqual(
            (shown["folder"], shown["format"], shown["state"]), (str(session), 2, "finished")
        )
        self.assertEqual((shown["model"], shown["keep_top"]), ("claude-opus-5-5", 10))
        self.assertTrue(shown["task"].startswith(TASK))
        self.assertEqual(shown["call"], "research:%s/find_papers/call-001" % session.name)
        self.assertEqual(shown["started"], read(session / "run.json")["created"])
        self.assertEqual(shown["ended"], read(session / "now.json")["at"])
        self.assertEqual(
            (shown["reason"], shown["message"], shown["interruption"], shown["live"]), (None,) * 4
        )
        self.assertEqual(shown["result"], {"index": True, "sources": 10, "files": 10})
        self.assertEqual(
            [text for text in shown["warnings"]],
            [
                w["text"]
                for w in map(json.loads, (session / "warnings.jsonl").read_text().splitlines())
            ],
        )
        json.dumps(found)

    def test_a_finished_session_shows_only_what_it_found_while_it_worked(self):
        """Its notes about the workflow file are history once it has finished; what it found while it worked (about its
        step or its calls, such as background work that was lost) is not."""
        base, papers, session = research_of("research", build_research, copy=True)
        rows = [
            {"at": "2026-10-08T20:17:38+02:00", "source": "file", "where": "models.researcher.effort", "line": 144,
             "text": "models.researcher.effort ultra is Codex's sub-agent mode"},
            {"at": "2026-10-08T20:30:00+02:00", "source": "call", "where": str(session / "find_papers" / "call-001"),
             "text": "2 background tasks were killed before they finished"},
            {"at": "2026-10-08T20:31:00+02:00", "source": "step", "where": "", "text": "the session wrote no index row"},
        ]  # fmt: skip
        write(session / "warnings.jsonl", "".join(json.dumps(row) + "\n" for row in rows))
        shown = scan.research_state(base, papers)["session"]
        self.assertEqual(shown["warnings"], [row["text"] for row in rows])
        self.assertEqual(shown["findings"], [rows[1]["text"], rows[2]["text"]])

    def test_a_library_restored_after_the_session_ended_is_named(self):
        """Restore (the Library page) keeps what papers/ held in the archive, with archived.json "by": "restore of
        <name>": after a session ended, papers/ then holds the library that came back, not the session's own."""
        base, papers, session = research_of("research", build_research, copy=True)
        archive = base.parent / "archive-papers"
        ended = read(session / "now.json")["at"]
        self.assertIsNone(scan.research_state(base, papers, archive)["restored"])
        write_json(archive / "2026-10-01 10.00.00" / "archived.json",
                   {"from": str(papers), "at": "2026-10-01T10:00:00+02:00", "names": ["a.pdf"], "by": "run.py research"})
        # A restore before the session ended is not about its library; one after it is, and the newest wins.
        write_json(archive / "2026-10-02 10.00.00" / "archived.json",
                   {"from": str(papers), "at": "2026-10-02T10:00:00+02:00", "names": ["b.pdf"], "by": "restore of 2026-10-01 10.00.00"})
        self.assertIsNone(scan.research_state(base, papers, archive)["restored"])
        later = scan._iso(scan._seconds(ended) + 60)
        latest = scan._iso(scan._seconds(ended) + 120)
        write_json(archive / "first" / "archived.json", {"from": str(papers), "at": later, "names": [], "by": "restore of x"})
        write_json(archive / "second" / "archived.json", {"from": str(papers), "at": latest, "names": [], "by": "restore of y"})
        expected = {"at": latest, "from": "y", "kept_as": "second"}
        self.assertEqual(scan.research_state(base, papers, archive)["restored"], expected)
        self.assertEqual(scan.library(papers, base, archive)["restored"], expected)
        self.assertIsNone(scan.library(papers, base)["restored"])  # no archive named

    def test_the_papers_the_session_left(self):
        base, papers, _ = research_of("research", build_research)
        found = scan.research_state(base, papers)["papers"]
        self.assertEqual((found["folder"], found["items"]), (str(papers), 11))
        self.assertEqual(found["bytes"], sum(path.stat().st_size for path in papers.iterdir()))
        self.assertEqual(found["names"][0], "index.md")
        self.assertEqual(len(found["names"]), 11)

    def test_the_papers_of_an_empty_or_missing_folder(self):
        folder = fakerun.temporary("mh-scan-papers-")
        empty = scan.research_state(folder / "base", folder / "papers")["papers"]
        self.assertEqual(
            empty, {"folder": str(folder / "papers"), "items": 0, "bytes": 0, "names": []}
        )
        write(folder / "papers" / ".gitkeep", "")
        self.assertEqual(
            scan.research_state(folder / "base", folder / "papers")["papers"]["items"], 0
        )
        for number in range(15):
            write(folder / "papers" / ("paper-%02d.pdf" % number), "x" * 10)
        write(folder / "papers" / "notes" / "a.md", "yy")
        write(folder / "papers" / "INDEX.md", "# old")
        found = scan.research_state(folder / "base", folder / "papers")["papers"]
        self.assertEqual((found["items"], found["bytes"]), (17, 157))
        self.assertEqual(found["names"][:3], ["INDEX.md", "notes", "paper-00.pdf"])
        self.assertEqual(len(found["names"]), 12)
        self.assertEqual(
            scan.research_state("", "")["papers"],
            {"folder": "", "items": 0, "bytes": 0, "names": []},
        )

    def test_no_session(self):
        folder = fakerun.temporary("mh-scan-nosession-")
        for base in (folder / "missing", folder, "", None):
            with self.subTest(base=base):
                found = scan.research_state(base, folder / "papers")
                self.assertEqual((found["session"], found["sessions"]), (None, []))
        (folder / "20261007-101500").mkdir()  # a folder that is not a session
        write(folder / "log.txt", "x")
        self.assertIsNone(scan.research_state(folder, folder / "papers")["session"])

    def test_a_session_that_ended_without_its_index_is_paused_blocked(self):
        base, papers, session = research_of("research-blocked", build_research_blocked)
        shown = scan.research_state(base, papers)["session"]
        self.assertEqual((shown["state"], shown["reason"]), ("paused", "blocked"))
        self.assertIn("papers/index.md", shown["message"])
        self.assertIsNone(shown["result"])
        self.assertEqual(shown["ended"], read(session / "now.json")["at"])
        self.assertEqual(shown["call"], "research:%s/find_papers/call-001" % session.name)
        self.assertTrue((shown["task"] or "").startswith(TASK))  # from inputs.json, not now.json

    def test_a_session_that_met_the_usage_limit_is_paused_interrupted(self):
        base, papers, _ = research_of("research-interrupted", build_research_interrupted)
        shown = scan.research_state(base, papers)["session"]
        self.assertEqual((shown["state"], shown["reason"]), ("paused", "interrupted"))
        self.assertEqual(shown["interruption"]["kind"], "usage_limit")
        self.assertIn("usage_limit", shown["message"])
        self.assertEqual(shown["model"], "claude-opus-5-5")

    def test_a_session_that_was_killed_is_stopped_and_one_that_was_replaced_abandoned(self):
        base, papers, session = research_of("research", build_research, copy=True)
        write_json(
            session / "now.json",
            {
                "state": "running",
                "flow": "research",
                "round": None,
                "node": "research",
                "step": "find_papers",
                "since": "t",
                "pid": 1,
            },
        )
        shown = scan.research_state(base, papers)["session"]
        # now.json says running, no run.py holds the lock
        self.assertEqual(shown["state"], "stopped")
        self.assertIsNone(shown["result"])
        self.assertIsNone(shown["live"])
        self.assertIn("without pausing", shown["message"])
        self.assertRegex(shown["ended"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d\d:\d\d$")
        write_json(
            session / "abandoned.json", {"at": "2026-10-07T12:00:00+02:00", "by": "run.py --new"}
        )
        shown = scan.research_state(base, papers)["session"]
        self.assertEqual(
            (shown["state"], shown["ended"]), ("abandoned", "2026-10-07T12:00:00+02:00")
        )
        self.assertIn("run.py --new", shown["message"])
        self.assertEqual(scan.research_state(base, papers)["sessions"][0]["state"], "abandoned")

    @needs_flock
    def test_a_session_that_works_counts_its_searches_and_files(self):
        base, papers, session = research_of("research", build_research, copy=True)
        write_json(
            session / "now.json",
            {
                "state": "running",
                "flow": "research",
                "round": None,
                "node": "research",
                "step": "find_papers",
                "since": "t",
                "pid": 1,
            },
        )
        stream = session / "find_papers" / "call-001" / "stdout.jsonl"

        def event(*tools):
            blocks = [
                {"type": "tool_use", "id": "t%d" % number, "name": name, "input": {}}
                for number, name in tools
            ]
            return json.dumps({"type": "assistant", "message": {"content": blocks}}) + "\n"

        write(stream, event((1, "WebSearch"), (2, "WebSearch"), (3, "WebFetch"), (4, "Read")))
        holder = Holder(session)
        try:
            shown = scan.research_state(base, papers)["session"]
            self.assertEqual(shown["state"], "running")
            self.assertEqual(shown["live"], {"web_searches": 2, "fetches": 1, "files": 10})
            self.assertEqual((shown["ended"], shown["result"], shown["reason"]), (None, None, None))
            # The stream grows: only the new lines are read, a line still being written waits, and
            # a call the stream names twice (the final message repeats it) is one call.
            with open(stream, "a", encoding="utf-8") as out:
                out.write(event((5, "WebSearch"), (1, "WebSearch")))
                out.write(
                    json.dumps(
                        {"type": "stream_event", "event": {"content_block": {"name": "WebSearch"}}}
                    )
                    + "\n"
                )
                out.write('{"type": "assistant", "message": {"content": [')
                out.write('{"type": "tool_use", "id": "t9", "name": "WebFe')
            shown = scan.research_state(base, papers)["session"]
            self.assertEqual((shown["live"]["web_searches"], shown["live"]["fetches"]), (3, 1))
            with open(stream, "a", encoding="utf-8") as out:
                out.write('tch", "input": {}}]}}\n')  # the line is complete now
                out.write(
                    json.dumps(
                        {
                            "type": "item.completed",
                            "item": {"id": "i1", "type": "web_search", "query": "q"},
                        }
                    )
                    + "\n"
                )
            shown = scan.research_state(base, papers)["session"]
            self.assertEqual((shown["live"]["web_searches"], shown["live"]["fetches"]), (4, 2))
            # A shorter file (written again) is counted from its start.
            write(stream, event((1, "WebSearch")))
            self.assertEqual(
                scan.research_state(base, papers)["session"]["live"]["web_searches"], 1
            )
            # No call yet: no counts, but it works.
            shutil.rmtree(session / "find_papers" / "call-001")
            shown = scan.research_state(base, papers)["session"]
            self.assertEqual(
                (shown["state"], shown["live"], shown["call"]), ("running", None, None)
            )
        finally:
            holder.close()

    def test_a_resumed_session_names_its_newest_call(self):
        base, papers, session = research_of("research", build_research, copy=True)
        shutil.copytree(session / "find_papers" / "call-001", session / "find_papers" / "call-002")
        shown = scan.research_state(base, papers)["session"]
        self.assertEqual(shown["call"], "research:%s/find_papers/call-002" % session.name)

    def test_task_and_keep_top_come_from_the_inputs_else_the_first_call_else_the_flow(self):
        base, papers, session = research_of("research", build_research, copy=True)
        inputs = session / "find_papers" / "workspace" / "inputs.json"
        write_json(
            inputs, {"step": "find_papers", "values": {"task": "from inputs", "keep_top": 3}}
        )
        shown = scan.research_state(base, papers)["session"]
        self.assertEqual((shown["task"], shown["keep_top"]), ("from inputs", 3))
        inputs.unlink()  # the call's request.json keeps the task cut to 2,000 characters
        shown = scan.research_state(base, papers)["session"]
        self.assertTrue(shown["task"].startswith(TASK))
        self.assertEqual(shown["keep_top"], 10)
        shutil.rmtree(session / "find_papers")
        shown = scan.research_state(base, papers)["session"]
        self.assertTrue(shown["task"].startswith(TASK))  # now.json
        # the marker has it
        self.assertEqual((shown["call"], shown["model"]), (None, "claude-opus-5-5"))
        write_json(session / "now.json", {"state": "paused", "reason": "blocked", "message": "m"})
        shown = scan.research_state(base, papers)["session"]
        self.assertEqual((shown["task"], shown["keep_top"], shown["state"]), (None, None, "paused"))

    def test_the_finished_result_counts_the_rows_of_the_first_table_and_the_files(self):
        base, papers, _ = research_of("research", build_research, copy=True)
        write(
            papers / "index.md",
            "# Library\n\n| a | b |\n|---|---|\n| 1 | 2 |\n| 3 | 4 |\n\n"
            "Text\n\n| c |\n|---|\n| 5 |\n",
        )
        write(papers / "notes" / "extra.md", "x")
        write(papers / ".gitkeep", "")
        result = scan.research_state(base, papers)["session"]["result"]
        # 10 papers + notes/extra.md
        self.assertEqual(result, {"index": True, "sources": 2, "files": 11})
        (papers / "index.md").unlink()
        self.assertEqual(
            scan.research_state(base, papers)["session"]["result"],
            {"index": False, "sources": 0, "files": 11},
        )
        write(papers / "INDEX.md", "| a |\n| --- |\n| 1 |\n")
        self.assertEqual(scan.research_state(base, papers)["session"]["result"]["sources"], 1)

    def test_a_session_of_the_old_format_is_shown_only_when_there_is_none_of_this_version(self):
        folder = fakerun.temporary("mh-scan-oldsession-")
        base, papers = folder / "research", folder / "papers"
        write_json(
            base / "2026-10-06_20-11-37" / "request.json",
            {
                "task": "old task",
                "keep_top": 10,
                "researcher": {"model": "claude-opus-5-5"},
                "started_at": "2026-10-06T20:11:37+02:00",
                "papers_dir": str(papers),
            },
        )
        write_json(base / "2026-10-06_21-30-45" / "request.json", {"task": "newer old task"})
        found = scan.research_state(base, papers)
        self.assertEqual(
            [(s["format"], s["state"], os.path.basename(s["folder"])) for s in found["sessions"]],
            [(1, "v1", "2026-10-06_20-11-37"), (1, "v1", "2026-10-06_21-30-45")],
        )
        shown = found["session"]
        self.assertEqual((shown["format"], shown["state"]), (1, "v1"))
        self.assertEqual(os.path.basename(shown["folder"]), "2026-10-06_21-30-45")
        self.assertEqual(
            (shown["task"], shown["started"], shown["result"], shown["live"]),
            ("newer old task", None, None, None),
        )
        # One of this version beats them, whatever the names say.
        write_json(
            base / "20261007-101500" / "now.json",
            {"state": "paused", "reason": "requested", "message": "m"},
        )
        found = scan.research_state(base, papers)
        self.assertEqual((found["session"]["format"], found["session"]["state"]), (2, "paused"))
        self.assertEqual([s["format"] for s in found["sessions"]], [1, 1, 2])  # by name
        shown = scan.research_state(base, papers)["session"]
        self.assertEqual(shown["reason"], "requested")
        self.assertEqual(shown["started"], None)

    def test_the_newest_session_wins(self):
        base, papers, session = research_of("research", build_research, copy=True)
        newer = base / "99999999-235959"
        shutil.copytree(session, newer)
        write_json(
            newer / "now.json", {"state": "paused", "reason": "requested", "message": "later"}
        )
        found = scan.research_state(base, papers)
        self.assertEqual(found["session"]["folder"], str(newer))
        self.assertEqual([s["state"] for s in found["sessions"]], ["finished", "paused"])

    def test_damaged_session_files_give_nothing_instead_of_an_error(self):
        base, papers, session = research_of("research", build_research, copy=True)
        for name in ("now.json", "run.json", "warnings.jsonl", "find_papers.json"):
            write(session / name, "{[")
        for path in (
            session / "find_papers" / "workspace" / "inputs.json",
            session / "find_papers" / "call-001" / "request.json",
        ):
            write(path, "null")
        shown = scan.research_state(base, papers)["session"]
        self.assertEqual(
            (shown["task"], shown["model"], shown["started"], shown["warnings"]),
            (None, None, None, []),
        )
        # a now.json that says nothing is no finished session
        self.assertEqual(shown["state"], "paused")
        # Unreadable shapes inside the right files.
        write_json(session / "now.json", {"state": 5, "variables": 7})
        write_json(session / "run.json", [1])
        self.assertEqual(scan.research_state(base, papers)["session"]["state"], "paused")


class LibraryTests(unittest.TestCase):
    def test_a_library_a_session_made(self):
        base, papers, session = research_of("research", build_research)
        found = scan.library(papers, base)
        self.assertEqual(
            sorted(found), ["exists", "files", "folder", "index", "older", "restored", "session"]
        )
        self.assertIsNone(found["restored"])
        self.assertEqual(
            (found["folder"], found["exists"], found["older"]), (str(papers), True, False)
        )
        text = (papers / "index.md").read_text(encoding="utf-8")
        self.assertEqual(
            found["index"], {"name": "index.md", "text": text, "bytes": len(text.encode("utf-8"))}
        )
        self.assertEqual(
            found["files"],
            sorted(
                (
                    {"name": path.name, "size": path.stat().st_size, "dir": False}
                    for path in papers.iterdir()
                ),
                key=lambda item: item["name"].lower(),
            ),
        )
        self.assertEqual(found["session"]["folder"], str(session))
        self.assertEqual(found["session"], scan.research_state(base, papers)["session"])
        json.dumps(found)

    def test_without_the_sessions_folder_there_is_no_session(self):
        _, papers, _ = research_of("research", build_research)
        self.assertIsNone(scan.library(papers)["session"])
        self.assertIsNone(scan.library(papers, None)["session"])
        self.assertIsNone(scan.library(papers, papers.parent / "nowhere")["session"])

    def test_the_library_of_the_old_version(self):
        folder = fakerun.temporary("mh-scan-library-")
        write(folder / "INDEX.md", "# Old index\n")
        write(folder / "notes" / "a.md", "aaa")
        write(folder / "notes" / "deeper" / "b.md", "b")
        write(folder / ".gitkeep", "")
        found = scan.library(folder)
        self.assertEqual((found["older"], found["exists"]), (True, True))
        self.assertEqual(found["index"], {"name": "INDEX.md", "text": "# Old index\n", "bytes": 12})
        self.assertEqual(
            found["files"],
            [
                {"name": "INDEX.md", "size": 12, "dir": False},
                {"name": "notes", "size": 4, "dir": True},
                {"name": "notes/a.md", "size": 3, "dir": False},
            ],  # one level down, not two
        )
        other = fakerun.temporary("mh-scan-newlibrary-")
        write(other / "index.md", "# New\n")
        # a notes/ folder beside an index.md: not the older library
        write(other / "notes" / "a.md", "aaa")
        found = scan.library(other)
        self.assertEqual((found["older"], found["index"]["name"]), (False, "index.md"))

    def test_a_long_index_is_cut_but_its_size_is_true(self):
        folder = fakerun.temporary("mh-scan-longindex-")
        write(folder / "index.md", "a" * 400_000 + "b" * 50)
        found = scan.library(folder)["index"]
        self.assertEqual((len(found["text"]), found["bytes"]), (400_000, 400_050))

    def test_an_empty_or_missing_folder(self):
        folder = fakerun.temporary("mh-scan-nolibrary-")
        for papers in (folder / "missing", "", None):
            found = scan.library(papers)
            self.assertEqual(
                (found["exists"], found["index"], found["files"], found["older"]),
                (False, None, [], False),
            )
        (folder / "papers").mkdir()
        write(folder / "papers" / ".gitkeep", "")
        found = scan.library(folder / "papers")
        self.assertEqual(
            (found["exists"], found["index"], found["files"], found["older"]),
            (True, None, [], False),
        )
        self.assertEqual(found["folder"], str(folder / "papers"))


# ------------------------------------------------------------------------------ one evaluation
class EvaluationTests(unittest.TestCase):
    @staticmethod
    def item(records, number="01", identifier=None):
        identifier = identifier or item_ids(records, number)[-1]
        return records / "rounds" / number / "evaluation" / ("problem_" + identifier), identifier

    def test_a_finished_problem(self):
        records = search_of("finished", build_finished)
        folder, identifier = self.item(records)
        detail = scan.evaluation_detail(folder)
        self.assertEqual(
            sorted(detail),
            sorted(
                [
                    "dir",
                    "evaluation",
                    "result",
                    "tokens",
                    "memory_peak_mb",
                    "verdict",
                    "problem",
                    "solution",
                    "draft",
                    "fixed_proof",
                    "solvers",
                    "judge_dir",
                    "judge_hidden",
                    "judges",
                ]
            ),
        )
        self.assertEqual(detail["dir"], str(folder))
        self.assertEqual(detail["evaluation"], {"problem_id": identifier, "round": 1})
        self.assertEqual(detail["result"], read(folder / "result.json"))
        self.assertEqual(detail["verdict"], read(folder / "verdict.json"))
        self.assertEqual(detail["result"]["category"], "PASS")
        self.assertEqual(detail["tokens"], detail["result"]["tokens"])
        self.assertEqual(detail["memory_peak_mb"], detail["result"]["memory_peak_mb"])
        self.assertEqual(detail["problem"], (folder / "problem.md").read_text(encoding="utf-8"))
        self.assertEqual(detail["solution"], (folder / "solution.md").read_text(encoding="utf-8"))
        self.assertEqual(detail["draft"], "")  # A run that returned its text left no draft.md.
        self.assertIsNone(detail["fixed_proof"])
        self.assertIsNone(detail["judge_hidden"])
        json.dumps(detail)

    def test_its_harness_run(self):
        records = search_of("finished", build_finished)
        folder, identifier = self.item(records)
        run = folder / "solver-001"
        if not (run / "resources.jsonl").is_file():
            # A run too short for the runner's first memory sample (it depends on the load of the machine).
            sample = {"t": 1.0, "total_mb": 50.0, "by_role": {"harness": 50.0}, "processes": 1, "top": []}
            write(run / "resources.jsonl", json.dumps(sample) + "\n")
        solver = scan.evaluation_detail(folder)["solvers"][0]
        self.assertEqual((solver["name"], solver["dir"]), ("solver-001", str(run)))
        self.assertEqual(solver["result"], read(run / "result.json"))
        self.assertEqual(
            (
                solver["interrupted"],
                solver["stopped_at"],
                solver["paused_seconds"],
                solver["waits"],
            ),
            (False, None, 0.0, []),
        )
        self.assertEqual(solver["state"]["status"], "done")
        self.assertEqual(solver["state"]["calls"], 1)
        self.assertEqual(solver["tokens"], read(run / "result.json")["tokens"])
        self.assertEqual(
            [s["model"] for s in solver["students"]], ["gpt-6.1-sol"]
        )
        self.assertEqual(sorted(solver["students"][0]), ["backend", "effort", "model"])
        self.assertEqual(solver["sandbox"], "none")
        self.assertEqual(
            sorted(solver["limits"]),
            ["max_parallel_calls", "problem_timeout_seconds", "problem_token_limit"],
        )
        self.assertEqual(solver["started"], read(run / "state.json")["launched_at"])
        self.assertTrue(any("sandbox" in text for text in solver["warnings"]))
        self.assertIsNotNone(solver["memory"])
        self.assertEqual(sorted(solver["memory"]), ["ended", "roles", "series", "summary"])
        self.assertTrue(any(file["name"] == "problem.md" for file in solver["work"]))
        self.assertEqual(sorted(solver["work"][0]), ["name", "path", "size"])
        log = (run / "harness.log").read_text(encoding="utf-8")
        self.assertEqual(
            (solver["log"], solver["log_truncated"], solver["log_bytes"]),
            (log, False, len(log.encode())),
        )
        self.assertEqual(solver["log_lines"], len(log.splitlines()))
        self.assertEqual(solver["log_path"], str(run / "harness.log"))

    def test_its_calls_carry_the_ids_the_ledger_uses(self):
        records = search_of("finished", build_finished)
        folder, identifier = self.item(records, "02")
        detail = scan.evaluation_detail(folder)
        call = detail["solvers"][0]["calls"][0]
        prefix = "run:rounds/02/evaluation/problem_%s/" % identifier
        self.assertEqual(call["id"], prefix + "solver-001/call-001")
        self.assertEqual(
            (call["name"], call["model"], call["backend"], call["state"]),
            ("call-001", "gpt-6.1-sol", "codex", "ok"),
        )
        self.assertEqual(
            call["seconds"],
            read(folder / "solver-001" / "call-001" / "process.json")["elapsed_seconds"],
        )
        judge = detail["judges"][0]
        self.assertEqual(
            judge["attempts"][0]["id"],
            "run:private/rounds/02/evaluation/problem_%s/judge-001/call-001" % identifier,
        )
        self.assertEqual(detail["evaluation"]["round"], 2)

    @needs_flock
    def test_a_harness_run_says_what_it_was_resumed_after_and_how_each_call_ended(self):
        """Pause notes of an older runner are not warnings; the pauses a run was resumed after are its own list. A call the
        journal says is running is "running" while a run.py works on the records; a failed call that a later call replaced
        is "retried". What the runner found still running when it ended is its leftovers.json."""
        records = search_of("finished", build_finished, copy=True)
        folder, _ = self.item(records)
        run = folder / "solver-001"
        result = read(run / "result.json")
        pause = "Resumed (stopped: you paused the run (Ctrl+C, Pause, SIGTERM or a closed terminal)): the harness was started again"
        killed = "Resumed (it did not end properly): the harness was started again"
        write_json(run / "result.json", dict(result, warnings=[pause, "OS sandbox disabled", killed]))
        solver = scan.evaluation_detail(folder)["solvers"][0]
        self.assertEqual((solver["warnings"], solver["notes"], solver["resumed"]), (["OS sandbox disabled", killed], [pause], []))
        self.assertIsNone(solver["leftovers"])
        self.assertFalse(solver["running"])
        resumed = [{"kind": "usage_limit", "detail": "weekly limit", "at": "2026-10-09T13:31:00+00:00"}]
        write_json(run / "result.json", dict(result, warnings=["OS sandbox disabled"], resumed=resumed))
        self.assertEqual(scan.evaluation_detail(folder)["solvers"][0]["resumed"], resumed)
        # Two more calls: one that failed and was replaced, one at work (no process.json yet).
        shutil.copytree(run / "call-001", run / "call-002")
        write_json(run / "call-002" / "error.json", {"type": "InfrastructureError", "error": "HTTP 503"})
        shutil.copytree(run / "call-001", run / "call-003")
        (run / "call-003" / "process.json").unlink()
        state = read(run / "state.json")
        journal = [{"number": 2, "dir": "call-002", "state": "replaced"}, {"number": 3, "dir": "call-003", "state": "running"}]
        write_json(run / "state.json", dict(state, calls=list(state.get("calls") or []) + journal))
        calls = {call["name"]: call["state"] for call in scan.evaluation_detail(folder)["solvers"][0]["calls"]}
        self.assertEqual(calls, {"call-001": "ok", "call-002": "retried", "call-003": "unfinished"})
        holder = Holder(records)
        try:
            calls = {call["name"]: call["state"] for call in scan.evaluation_detail(folder)["solvers"][0]["calls"]}
        finally:
            holder.close()
        self.assertEqual(calls["call-003"], "running")
        # leftovers.json as the runner writes it (the sweep's answer).
        found = {"pid": 4242, "command": "python3 search.py", "cwd": str(run / "work"), "started": "2026-10-09T13:00:00+02:00",
                 "state": "S", "tag": {"MH_EPISODE": str(run)}, "why": ["tag"]}  # fmt: skip
        stuck = dict(found, pid=2123, state="UE")
        write_json(run / "leftovers.json", {"at": "2026-10-09T14:00:00+02:00", "when": "end of the harness run",
                                            "found": [found, stuck, 99], "killed": [found], "stuck": [stuck], "gone": [99],
                                            "errors": ["kill 7: Operation not permitted"]})  # fmt: skip
        shown = scan.evaluation_detail(folder)["solvers"][0]["leftovers"]
        self.assertEqual([item["pid"] for item in shown["killed"]], [4242])
        self.assertEqual(shown["killed"][0], found)
        self.assertEqual([item["pid"] for item in shown["stuck"]], [2123])
        self.assertEqual(shown["gone"], [dict(dict.fromkeys(("command", "cwd", "started", "state", "tag", "why")), pid=99)])
        self.assertEqual((shown["errors"], shown["running"], shown["at"], shown["when"]),
                         (["kill 7: Operation not permitted"], [], "2026-10-09T14:00:00+02:00", "end of the harness run"))
        write(run / "leftovers.json", "{not json")
        self.assertIsNone(scan.evaluation_detail(folder)["solvers"][0]["leftovers"])
        json.dumps(scan.evaluation_detail(folder))

    def test_its_judge(self):
        records = search_of("finished", build_finished)
        folder, identifier = self.item(records)
        detail = scan.evaluation_detail(folder)
        private = records / "private" / "rounds" / "01" / "evaluation" / ("problem_" + identifier)
        self.assertEqual(detail["judge_dir"], str(private / "judge-001"))
        judge = detail["judges"][0]
        self.assertEqual((judge["name"], judge["dir"]), ("judge-001", str(private / "judge-001")))
        # as the judge gave it
        self.assertEqual(judge["result"], read(private / "judge-001" / "result.json"))
        self.assertEqual(
            sorted(judge["result"]),
            [
                "attempts",
                "bugs",
                "edits",
                "effort",
                "failed_attempts",
                "model",
                "solution",
                "verdict",
            ],
        )
        self.assertEqual((judge["error"], judge["interrupted"]), (None, False))
        self.assertEqual([a["name"] for a in judge["attempts"]], ["call-001"])
        self.assertEqual(judge["attempts"][0]["state"], "ok")
        self.assertIsNone(judge["attempts"][0]["error"])

    def test_the_conclusion_is_the_verdict_not_the_judges_answer(self):
        records = search_of("finished", build_finished, copy=True)
        folder, identifier = self.item(records)
        write_json(
            folder / "verdict.json",
            {"score": 0, "category": "REJECT", "verdict": "reject", "edits": "none", "bugs": "b"},
        )
        write(folder / "judge-fixed-proof.md", "A repaired proof.")
        detail = scan.evaluation_detail(folder)
        self.assertEqual(detail["verdict"]["category"], "REJECT")
        self.assertEqual(detail["judges"][0]["result"]["verdict"], "pass")
        self.assertEqual(detail["fixed_proof"], "A repaired proof.")

    def test_the_file_a_run_stopped_at_its_limit_left_is_its_draft(self):
        """workflow.v3.yaml saves the ANSWER.md of a run that returned no text as draft.md (its
        `draft`), and judges it when the limit stopped the run: there is no solution.md then."""
        records = search_of("finished", build_finished, copy=True)
        folder, identifier = self.item(records)
        (folder / "solution.md").unlink()
        write(folder / "draft.md", "The ANSWER.md the run left.")
        write(folder / "judge-fixed-proof.md", "The judge's fixed version of it.")
        write_json(
            folder / "result.json",
            dict(read(folder / "result.json"), category="LIMIT_PASS_WITH_FIX", score=1),
        )
        detail = scan.evaluation_detail(folder)
        self.assertEqual(
            (detail["solution"], detail["draft"], detail["fixed_proof"]),
            ("", "The ANSWER.md the run left.", "The judge's fixed version of it."),
        )
        self.assertEqual(detail["result"]["category"], "LIMIT_PASS_WITH_FIX")

    def test_a_folder_that_is_no_problem_of_a_round_is_none(self):
        records = search_of("finished", build_finished)
        folder, identifier = self.item(records)
        for odd in (
            records,
            records / "rounds",
            records / "rounds" / "01",
            records / "rounds" / "01" / "evaluation",
            folder / "solver-001",
            records / "private",
            records / "private" / "rounds" / "01",
            fakerun.temporary("mh-scan-odd-"),
            "",
            None,
            "/",
            records / "rounds" / "xx" / "evaluation" / "problem_a",
        ):
            with self.subTest(folder=odd):
                self.assertIsNone(scan.evaluation_detail(odd))
        # a slash at the end is fine
        self.assertEqual(scan.evaluation_detail(str(folder) + "/")["dir"], str(folder))

    def test_a_path_that_is_relative_to_the_working_folder_is_the_same_problem(self):
        records = search_of("finished", build_finished)
        folder, identifier = self.item(records)
        here = os.getcwd()
        try:
            os.chdir(str(records.parent))
            found = scan.evaluation_detail(os.path.relpath(str(folder)))
        finally:
            os.chdir(here)
        self.assertEqual(
            (found["dir"], found["evaluation"]["problem_id"]), (str(folder), identifier)
        )

    def test_a_problem_whose_files_are_missing_is_empty_not_an_error(self):
        folder = (
            fakerun.temporary("mh-scan-bare-")
            / "run"
            / "rounds"
            / "03"
            / "evaluation"
            / "problem_07_x"
        )
        folder.mkdir(parents=True)
        detail = scan.evaluation_detail(folder)
        # from the folder's name
        self.assertEqual(detail["evaluation"], {"problem_id": "07_x", "round": 3})
        self.assertEqual(
            (detail["result"], detail["verdict"], detail["tokens"], detail["memory_peak_mb"]),
            (None,) * 4,
        )
        self.assertEqual(
            (detail["problem"], detail["solution"], detail["draft"], detail["fixed_proof"]),
            ("", "", "", None),
        )
        self.assertEqual((detail["solvers"], detail["judges"], detail["judge_dir"]), ([], [], None))
        write_json(folder.parent / "problem_07_x.json", {"status": "done", "id": "07.x"})
        # the marker knows
        self.assertEqual(scan.evaluation_detail(folder)["evaluation"]["problem_id"], "07.x")

    def test_a_harness_run_that_has_not_ended(self):
        records, ids = running_copy()
        folder = records / "rounds" / "02" / "evaluation" / ("problem_" + ids[1])
        detail = scan.evaluation_detail(folder)
        self.assertEqual(
            (detail["result"], detail["verdict"], detail["tokens"], detail["judges"]),
            (None, None, None, []),
        )
        solver = detail["solvers"][0]
        self.assertEqual(
            (solver["result"], solver["interrupted"], solver["tokens"], solver["stopped_at"]),
            (None, False, None, None),
        )
        self.assertEqual((solver["state"]["status"], solver["state"]["calls"]), ("running", 1))
        self.assertEqual(len(solver["calls"]), 1)
        self.assertIsNone(detail["judge_dir"])

    def test_a_paused_harness_run(self):
        records, ids = running_copy()
        folder = records / "rounds" / "02" / "evaluation" / ("problem_" + ids[1])
        state = read(folder / "solver-001" / "state.json")
        write_json(
            folder / "solver-001" / "state.json",
            dict(state, status="paused", pause={"kind": "usage_limit", "detail": "d", "at": "t"}),
        )
        solver = scan.evaluation_detail(folder)["solvers"][0]
        self.assertEqual(solver["state"]["status"], "paused")
        self.assertEqual(
            solver["state"]["pause"], {"kind": "usage_limit", "detail": "d", "at": "t"}
        )

    def test_a_harness_run_that_was_stopped_is_interrupted_not_failed(self):
        records, ids = running_copy()
        folder = records / "rounds" / "02" / "evaluation" / ("problem_" + ids[1])
        for result in (
            {"status": "infrastructure_error", "error": "Evaluation cancelled"},
            {"status": "infrastructure_error", "error": "Interrupted"},
            {"status": "paused"},
        ):
            write_json(folder / "solver-001" / "result.json", result)
            solver = scan.evaluation_detail(folder)["solvers"][0]
            with self.subTest(result=result):
                self.assertEqual((solver["interrupted"], solver["result"]), (True, None))
        write_json(
            folder / "solver-001" / "result.json",
            {"status": "infrastructure_error", "error": "boom"},
        )
        solver = scan.evaluation_detail(folder)["solvers"][0]
        self.assertEqual((solver["interrupted"], solver["result"]["error"]), (False, "boom"))

    def test_a_problem_stopped_at_a_limit(self):
        records = search_of("finished", build_finished, copy=True)
        folder, identifier = self.item(records)
        limit = {"limit": "time", "limit_value": 43200, "used": 43200.9}
        write_json(
            folder / "solver-001" / "result.json",
            dict(read(folder / "solver-001" / "result.json"), status="limit", **limit),
        )
        write_json(
            folder / "result.json",
            dict(read(folder / "result.json"), category="LIMIT_EXCEEDED", **limit),
        )
        # never judged
        shutil.rmtree(
            records / "private" / "rounds" / "01" / "evaluation" / ("problem_" + identifier)
        )
        detail = scan.evaluation_detail(folder)
        self.assertEqual(detail["solvers"][0]["stopped_at"], limit)
        self.assertEqual(detail["result"]["limit_value"], 43200)
        self.assertEqual((detail["judges"], detail["judge_dir"]), ([], None))

    def test_a_judge_that_failed_and_one_that_was_stopped(self):
        records = search_of("finished", build_finished, copy=True)
        folder, identifier = self.item(records)
        private = records / "private" / "rounds" / "01" / "evaluation" / ("problem_" + identifier)
        (private / "judge-001" / "result.json").unlink()
        failure = {
            "type": "InfrastructureError",
            "error": "attempt 1: bad; attempt 2: worse",
            "failed_attempts": [],
        }
        write_json(private / "judge-001" / "error.json", failure)
        write_json(
            private / "judge-001" / "call-001" / "error.json",
            {"type": "InfrastructureError", "error": "Process exited 1"},
        )
        (private / "judge-001" / "call-001" / "response.txt").unlink()
        write_json(
            private / "judge-002" / "error.json", {"type": "Interruption", "error": "paused"}
        )
        (private / "judge-002" / "call-001").mkdir()
        judges = scan.evaluation_detail(folder)["judges"]
        self.assertEqual([judge["name"] for judge in judges], ["judge-001", "judge-002"])
        first, second = judges
        self.assertEqual(
            (first["result"], first["error"], first["interrupted"]), (None, failure, False)
        )
        self.assertEqual(
            (first["attempts"][0]["state"], first["attempts"][0]["error"]),
            ("error", "Process exited 1"),
        )
        self.assertEqual((second["error"], second["interrupted"]), (None, True))
        self.assertEqual(second["attempts"][0]["state"], "unfinished")
        # the newest try
        self.assertEqual(scan.evaluation_detail(folder)["judge_dir"], str(private / "judge-002"))

    def test_a_round_that_was_imported_from_the_old_format_still_shows(self):
        """The judge's result.json holds a category and its calls are attempt-K folders; the harness
        run's call folders are the ones the old runner made."""
        records = search_of("finished", build_finished, copy=True)
        folder, identifier = self.item(records)
        private = (
            records
            / "private"
            / "rounds"
            / "01"
            / "evaluation"
            / ("problem_" + identifier)
            / "judge-001"
        )
        shutil.move(str(private / "call-001"), str(private / "attempt-1"))
        write_json(
            private / "result.json",
            {
                "verdict": "pass",
                "edits": "none",
                "attempts": 1,
                "model": "gpt-6-astra",
                "effort": "max",
                "category": "PASS",
                "score": 1,
            },
        )
        detail = scan.evaluation_detail(folder)
        judge = detail["judges"][0]
        self.assertEqual(judge["result"]["category"], "PASS")
        self.assertEqual([call["name"] for call in judge["attempts"]], ["attempt-1"])
        self.assertEqual(
            judge["attempts"][0]["id"],
            "run:private/rounds/01/evaluation/problem_%s/judge-001/attempt-1" % identifier,
        )
        # Its harness run had no state.json or launch.json of this version's kind: nothing breaks.
        (folder / "solver-001" / "state.json").unlink()
        (folder / "solver-001" / "launch.json").unlink()
        solver = scan.evaluation_detail(folder)["solvers"][0]
        self.assertEqual(
            (solver["state"], solver["students"], solver["limits"], solver["sandbox"]),
            (None, [], {}, None),
        )
        self.assertIsNone(solver["started"])  # no launch.json to tell

    def test_a_long_log_is_cut_and_its_lines_counted(self):
        records = search_of("finished", build_finished, copy=True)
        folder, _ = self.item(records)
        write(folder / "solver-001" / "harness.log", "line\n" * 40_000)  # 200,000 bytes
        solver = scan.evaluation_detail(folder)["solvers"][0]
        # The start of it, with its size; the lines are counted only in a log that is carried whole.
        self.assertEqual(
            (len(solver["log"]), solver["log_truncated"], solver["log_bytes"], solver["log_lines"]),
            (64 * 1024, True, 200_000, None),
        )
        write(folder / "solver-001" / "harness.log", "one\ntwo\nthree")
        solver = scan.evaluation_detail(folder)["solvers"][0]
        self.assertEqual(
            (solver["log"], solver["log_truncated"], solver["log_bytes"], solver["log_lines"]),
            ("one\ntwo\nthree", False, 13, 3),
        )
        (folder / "solver-001" / "harness.log").unlink()
        solver = scan.evaluation_detail(folder)["solvers"][0]
        self.assertEqual(
            (solver["log"], solver["log_bytes"], solver["log_lines"]), ("", None, None)
        )

    def test_the_waits_of_a_harness_run_are_passed_on(self):
        records = search_of("finished", build_finished, copy=True)
        folder, _ = self.item(records)
        waits = [{"from": 1.0, "to": 5.5, "reason": "usage limit", "calls": ["call-001"]}, "odd", 5]
        write_json(
            folder / "solver-001" / "result.json",
            dict(read(folder / "solver-001" / "result.json"), waits=waits, paused_seconds=4.5),
        )
        solver = scan.evaluation_detail(folder)["solvers"][0]
        self.assertEqual(solver["paused_seconds"], 4.5)
        self.assertEqual(solver["waits"], waits[:1])  # what is not a wait is left out
        write_json(
            folder / "solver-001" / "result.json",
            dict(read(folder / "solver-001" / "result.json"), waits="none", paused_seconds="x"),
        )
        solver = scan.evaluation_detail(folder)["solvers"][0]
        self.assertEqual((solver["waits"], solver["paused_seconds"]), ([], None))

    def test_the_tokens_of_a_problem_without_a_result_come_from_its_harness_run(self):
        records = search_of("finished", build_finished, copy=True)
        folder, _ = self.item(records)
        (folder / "result.json").unlink()
        detail = scan.evaluation_detail(folder)
        self.assertEqual(detail["tokens"], read(folder / "solver-001" / "result.json")["tokens"])
        self.assertIsNone(detail["result"])


# ------------------------------------------------------------ the page's fixtures, the answers
class FixtureShapeTests(unittest.TestCase):
    """The page is written against ui/tests/js/fixtures/*.json, which record_fixtures.py records from the
    demo's runs. Every key those hold must be in what the scanner answers on these runs (the answers may
    hold more)."""

    def fixture(self, name):
        return read(FIXTURES / (name + ".json"))

    def has(self, shown, wanted, what):
        # "about" and "now" are the recorder's: what the fixture holds and the moment of its answer.
        missing = sorted(set(wanted) - set(shown) - {"about", "now"})
        self.assertEqual(missing, [], "%s lacks the keys the page's fixture has" % what)

    def test_the_run_of_the_state(self):
        answers = {
            "paused": search_of("paused", build_paused),
            "finished": search_of("finished", build_finished),
            "blocked": search_of("blocked", build_blocked),
        }
        for name, records in answers.items():
            with self.subTest(fixture=name):
                self.has(scan.run_state(records), self.fixture(name)["state"]["run"], "run_state")
        self.has(
            scan.run_state(answers["finished"])["handover"],
            self.fixture("finished")["state"]["run"]["handover"],
            "handover",
        )
        running = self.fixture("running")["state"]["run"]
        self.has(scan.run_state(answers["finished"]), running, "run_state (running)")
        self.has(
            scan.run_state(answers["finished"])["warnings"]["newest"][0],
            running["warnings"]["newest"][0],
            "a warning",
        )
        self.has(
            scan.run_state(make_v1(fakerun.temporary("mh-scan-shape-"))),
            self.fixture("paused")["state"]["run"],
            "old run",
        )

    def test_the_rounds_view(self):
        view = scan.rounds_view(search_of("finished", build_finished), LOOPS)
        fixture = self.fixture("finished")["rounds"]
        self.has(view, fixture, "rounds_view")
        self.has(view["rounds"][0], fixture["rounds"][0], "a round")
        self.has(view["tables"]["evaluation"], fixture["tables"]["evaluation"], "a table")

    def test_the_cells_of_the_round_at_work(self):
        records, ids = running_copy()
        fixture = self.fixture("running")["rounds"]["live"]
        live = scan.rounds_view(records, LOOPS)["live"]
        self.has(live, fixture, "live")
        by_state = {}
        for cell in fixture["items"].values():
            by_state.setdefault(cell["state"], cell)
        for identifier, state in zip(ids, ("scored", "solving", "judging", "queued")):
            if state not in by_state:
                continue  # The fixture is one moment of a real run: it holds the states that run was in.
            with self.subTest(state=state):
                self.has(live["items"][identifier], by_state[state], "a %s cell" % state)

    def test_the_research_of_the_state(self):
        base, papers, _ = research_of("research", build_research)
        answer = scan.research_state(base, papers)
        fixture = self.fixture("research")
        self.has(answer, fixture["finished"], "research_state")
        self.has(answer["papers"], fixture["finished"]["papers"], "papers")
        for name in ("running", "paused", "blocked", "finished", "abandoned"):
            self.has(answer["session"], fixture[name]["session"], "the %s session" % name)
        self.has(answer["session"]["result"], fixture["finished"]["session"]["result"], "result")
        base, papers, _ = research_of("research-blocked", build_research_blocked)
        self.assertEqual(
            scan.research_state(base, papers)["session"]["reason"],
            fixture["blocked"]["session"]["reason"],
        )

    def test_the_library(self):
        base, papers, _ = research_of("research", build_research)
        answer = scan.library(papers, base)
        fixture = self.fixture("library")
        self.has(answer, fixture, "library")
        self.has(answer["index"], fixture["index"], "index")
        self.has(answer["files"][0], fixture["files"][0], "a file")

    def test_the_evaluation(self):
        records = search_of("finished", build_finished)
        folder = records / "rounds" / "02" / "evaluation" / ("problem_" + item_ids(records)[0])
        answer = scan.evaluation_detail(folder)
        fixture = self.fixture("evaluation")["v2"]
        self.has(answer, fixture, "evaluation_detail")
        self.has(answer["solvers"][0], fixture["solvers"][0], "a harness run")
        self.has(
            answer["solvers"][0]["calls"][0], fixture["solvers"][0]["calls"][0], "a harness call"
        )
        self.has(answer["judges"][0], fixture["judges"][0], "a judge")
        self.has(
            answer["judges"][0]["attempts"][0], fixture["judges"][0]["attempts"][0], "a judge call"
        )
        self.has(answer["result"], fixture["result"], "result")
        self.has(answer["verdict"], fixture["verdict"], "verdict")


# -------------------------------------------------------------------- odd files, every function
class OddFilesTests(unittest.TestCase):
    """Whatever a file holds, no function raises: the page reads these answers every few seconds,
    and the files are written by another process at any moment."""

    ODD = (
        "",
        "{",
        "[",
        "[]",
        "null",
        "5",
        '"text"',
        '{"state": 5, "round": "x", "after_round": []}',
        '{"status": "done", "outputs": []}',
        '{"items": 5, "rounds": {"a": 1}}',
        "\x00\xff",
        "{" * 300,
    )

    @staticmethod
    def calls(records, base, papers, ids):
        folder = records / "rounds" / "02" / "evaluation" / ("problem_" + ids[1])
        return [
            lambda: scan.run_state(records),
            lambda: scan.rounds_view(records, LOOPS),
            lambda: scan.evaluation_detail(folder),
            lambda: scan.run_index(records),
            lambda: scan.research_state(base, papers),
            lambda: scan.library(papers, base),
            lambda: scan.runs(records.parent, records),
            lambda: scan.run_view(records, "runs/search"),
            lambda: scan.where_it_stands(records),
        ]

    @needs_flock
    def test_no_file_of_any_record_can_make_an_answer_fail(self):
        records, ids = running_copy()
        base, papers, session = research_of("research", build_research, copy=True)
        write_json(session / "now.json", {"state": "running", "flow": "research", "since": "t"})
        holders = [Holder(records), Holder(session)]
        try:
            files = [
                path
                for root in (records, session)
                for path in root.rglob("*")
                if path.is_file()
                and path.suffix in (".json", ".jsonl", ".md")
                and path.name != "request.json"
                or path.name == "request.json"
            ]
            files = [path for path in files if "sandbox" not in path.parts]
            self.assertGreater(len(files), 80)
            for odd in self.ODD:
                for path in files:
                    path.write_bytes(
                        odd.encode("utf-8", "surrogateescape") if isinstance(odd, str) else odd
                    )
                scan.forget()
                for call in self.calls(records, base, papers, ids):
                    with self.subTest(odd=odd[:20]):
                        json.dumps(call())
        finally:
            for holder in holders:
                holder.close()

    def test_a_folder_that_is_a_file_or_not_a_folder_at_all(self):
        folder = fakerun.temporary("mh-scan-notfolder-")
        write(folder / "file", "x")
        for path in (folder / "file", folder / "file" / "inside", "\x00", folder / ("n" * 300)):
            for call in (
                scan.run_state,
                scan.rounds_view,
                scan.evaluation_detail,
                scan.run_index,
                lambda p: scan.research_state(p, p),
                scan.library,
                scan.runs,
                scan.run_entry,
                lambda p: scan.run_view(p, "x"),
                scan.where_it_stands,
                lambda p: scan.run_folder(p, "inside"),
            ):
                try:
                    json.dumps(call(path))
                except ValueError as error:  # an embedded NUL is the one thing paths cannot hold
                    self.assertIn("null", str(error))


if __name__ == "__main__":
    unittest.main()
