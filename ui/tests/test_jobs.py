"""Offline tests for process control: starting, watching and stopping jobs, and the UI's own exit.

    python -m unittest discover -s ui/tests -v

Every process here is a small Python script that sleeps; nothing calls a model or run.py.
"""

import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

UI = Path(__file__).resolve().parents[1]
sys.path.append(str(UI))

import jobs
import web_ui

NAP = "import time; time.sleep(300)"
SLEEP = [sys.executable, "-c", NAP]
# The process shape of run.py. runner.py is run.py: it starts a worker in its own session and, on an
# interrupt or when the file `timeout` appears (a problem timeout), kills that worker and nothing
# else. worker.py is the harness worker: it starts a model session in its own session every `pause`
# seconds and notes the PID. Those sessions are what keeps spending when nobody ends them.
SCRIPTS = {
    "worker.py": (
        "import subprocess, sys, time\n"
        "marker, pause = sys.argv[1], float(sys.argv[2])\n"
        "while True:\n"
        f"    child = subprocess.Popen([sys.executable, '-c', {NAP!r}], start_new_session=True)\n"
        "    with open(marker, 'a') as log:\n"
        "        log.write(f'{child.pid}\\n')\n"
        "    time.sleep(pause)\n"
    ),
    "runner.py": (
        "import os, signal, subprocess, sys, time\n"
        "marker, pause, timeout = sys.argv[1:4]\n"
        "script = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'worker.py')\n"
        "command = [sys.executable, script, marker, pause]\n"
        "worker = subprocess.Popen(command, start_new_session=True)\n"
        "try:\n"
        "    while not os.path.exists(timeout):\n"
        "        time.sleep(0.05)\n"
        "    os.killpg(worker.pid, signal.SIGKILL)\n"
        "    worker.wait()\n"
        "    time.sleep(300)\n"
        "except KeyboardInterrupt:\n"
        "    if worker.poll() is None:\n"
        "        os.killpg(worker.pid, signal.SIGKILL)\n"
        "    worker.wait()\n"
        "    print('Interrupted.', flush=True)\n"
        "    raise SystemExit(130)\n"
    ),
    # A job that does not react to the interrupt and keeps starting sessions until it is killed.
    # The marker is its last argument, so that it also works as `run.py search ...` in a terminal.
    "stubborn.py": (
        "import signal, subprocess, sys, time\n"
        "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
        "while True:\n"
        f"    child = subprocess.Popen([sys.executable, '-c', {NAP!r}], start_new_session=True)\n"
        "    with open(sys.argv[-1], 'a') as log:\n"
        "        log.write(f'{child.pid}\\n')\n"
        "    time.sleep(0.05)\n"
    ),
    # What run.py does on its first SIGINT: it takes its time to save (a beat every 0.1 s, which a
    # frozen process could not write), ends the session it started when it is told to (mode
    # "clean"), and exits 0. A second SIGINT makes it exit at once, as run.py does. It reads its
    # last three arguments, so it also works as `run.py search ...` in a terminal: marker, mode,
    # seconds of pause.
    "pauser.py": (
        "import os, signal, subprocess, sys, time\n"
        "marker, mode, pause = sys.argv[-3:]\n"
        "here = os.path.dirname(os.path.abspath(__file__))\n"
        f"child = subprocess.Popen([sys.executable, '-c', {NAP!r}], start_new_session=True)\n"
        "with open(marker, 'a') as log:\n"
        "    log.write(f'{child.pid}\\n')\n"
        "seen = []\n"
        "def interrupted(number, frame):\n"
        "    seen.append(time.time())\n"
        "    with open(os.path.join(here, 'interrupts.txt'), 'a') as log:\n"
        "        log.write('x')\n"
        "    if len(seen) > 1:\n"
        "        os._exit(130)\n"
        "signal.signal(signal.SIGINT, interrupted)\n"
        "print('ready', flush=True)\n"
        "while not seen:\n"
        "    time.sleep(0.05)\n"
        "print('pausing', flush=True)\n"
        "end = time.time() + float(pause)\n"
        "while time.time() < end:\n"
        "    with open(os.path.join(here, 'beats.txt'), 'a') as log:\n"
        "        log.write(f'{time.time()}\\n')\n"
        "    time.sleep(0.1)\n"
        "if mode == 'clean':\n"
        "    os.killpg(child.pid, signal.SIGKILL)\n"
        "print('paused', flush=True)\n"
        "raise SystemExit(0)\n"
    ),
    # What a terminal search looks like in the process list: `python -B run.py search ...`.
    "run.py": (
        "import subprocess, sys, time\n"
        "if len(sys.argv) > 2 and sys.argv[-1].endswith('.txt'):\n"
        f"    child = subprocess.Popen([sys.executable, '-c', {NAP!r}], start_new_session=True)\n"
        "    with open(sys.argv[-1], 'a') as log:\n"
        "        log.write(f'{child.pid}\\n')\n"
        "time.sleep(300)\n"
    ),
}

posix = unittest.skipUnless(jobs.POSIX, "process groups and signals are POSIX mechanisms")


def typed(argv):
    """The command as a terminal would start it: reacting to an interrupt, even when these tests
    themselves run in the background with interrupts ignored."""
    reset = "import os, signal, sys; signal.signal(signal.SIGINT, signal.SIG_DFL); "
    return [sys.executable, "-c", reset + "os.execvp(sys.argv[1], sys.argv[1:])", *argv]


def write(path, text=""):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def free_port():
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class Scratch(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-jobs-")
        self.addCleanup(self.sweep, holder)  # Runs after the folder is removed.
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()
        self.used_a_manager = False
        self.marker = self.root / "sessions.txt"
        self.addCleanup(self.reap)
        for name, text in SCRIPTS.items():
            write(self.root / name, text)
        self.patch(jobs, "POLL_SECONDS", 0.2)
        # What a search is given to pause. A short one bounds a test whose process ignores SIGINT
        # (as a process started from a background shell does); PauseTests set their own.
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 5.0)

    def patch(self, target, name, value):
        patcher = mock.patch.object(target, name, value)
        patcher.start()
        self.addCleanup(patcher.stop)

    def manager(self, name="jobs"):
        manager = jobs.Jobs(self.root / name)
        self.addCleanup(manager.shutdown)
        self.used_a_manager = True
        return manager

    def sweep(self, holder):
        """A thread of a manager that was shut down (the one that waits for a process, the monitor) may save a
        record one more time as the folder goes, and that makes the folder again: remove what it made."""
        if self.used_a_manager:
            time.sleep(0.25)  # A little more than one poll of the monitor, which the tests set to 0.2 s.
        shutil.rmtree(holder.name, ignore_errors=True)

    def abandon(self, manager):
        """As if the UI process that owned this manager were gone: it does nothing any more."""
        manager.closing = True
        manager._save = lambda job: True

    def runner(self, pause=300):
        script, timeout = self.root / "runner.py", self.root / "timeout"
        return [sys.executable, str(script), str(self.marker), str(pause), str(timeout)]

    def orphan(self, manager, job):
        """Let the runner end its worker, once the monitor knows the session the worker started."""
        self.until(lambda: manager.get(job["id"])["descendants"] >= 2, "the session to be seen")
        write(self.root / "timeout")
        return self.until(lambda: manager.get(job["id"]).get("orphans"), "the orphan to show")

    def sessions(self):
        if not self.marker.exists():
            return []
        return [int(line) for line in self.marker.read_text().split()]

    def live_sessions(self):
        table = jobs.fresh_table()
        return [pid for pid in self.sessions() if pid in table and NAP in table[pid]["command"]]

    def reap(self):
        for pid in self.live_sessions():
            os.kill(pid, signal.SIGKILL)

    def until(self, check, what, seconds=20):
        deadline = time.time() + seconds
        while time.time() < deadline:
            value = check()
            if value:
                return value
            time.sleep(0.05)
        self.fail(f"waited {seconds} s in vain for: {what}")

    def wait_for(self, manager, job_id, statuses, seconds=30):
        self.until(
            lambda: manager.get(job_id)["status"] in statuses,
            f"job to become {statuses}, it stayed {manager.get(job_id)['status']}",
            seconds,
        )
        return manager.get(job_id)

    def record(self, manager, job_id):
        return json.loads((manager.directory / job_id / "job.json").read_text(encoding="utf-8"))

    @staticmethod
    def outside(manager, process):
        """The entry of one process in the manager's list of searches started outside the UI (the
        list holds every such search on this machine, the tests' and anyone's)."""
        found = [entry for entry in manager.external_searches() if entry["pid"] == process.pid]
        return found[0] if found else None

    def keep_clean(self, pid):
        """A process that a test leaves running (a search that ignores the interrupt, which the UI
        does not kill) does not outlive the test."""
        self.addCleanup(lambda: jobs.alive(pid) and os.killpg(pid, signal.SIGKILL))

    def state_of(self, pid):
        """The process state `ps` shows: a letter, T for a process that is suspended."""
        command = ["ps", "-o", "state=", "-p", str(pid)]
        return subprocess.run(command, capture_output=True, text=True, check=False).stdout.strip()


@posix
class ProcessTableTests(Scratch):
    def setUp(self):
        super().setUp()
        self.addCleanup(jobs._shared.update, table=None, began=float("-inf"))

    def test_a_listing_that_fails_is_unknown_not_empty(self):
        self.assertIn(os.getpid(), jobs.process_table(fresh=True))
        refused = subprocess.CompletedProcess([], 1, stdout="", stderr="ps: cannot allocate")
        with mock.patch.object(jobs.subprocess, "run", side_effect=OSError("cannot fork")):
            self.assertIsNone(jobs.process_table(fresh=True))
        with mock.patch.object(jobs.subprocess, "run", return_value=refused):
            self.assertIsNone(jobs.process_table(fresh=True))
            self.assertIsNone(jobs.fresh_table(tries=2))
        self.assertIn(os.getpid(), jobs.process_table(fresh=True))

    def test_a_system_without_a_usable_ps_has_an_empty_table(self):
        """As on Windows: jobs are followed by handle only. Not the same as a listing that fails."""
        self.addCleanup(
            jobs._shared.update, worked=jobs._shared["worked"], refusals=0, first_refusal=None
        )
        with mock.patch.object(jobs.subprocess, "run", side_effect=FileNotFoundError("ps")):
            self.assertEqual(jobs.process_table(fresh=True), {})
        jobs._shared["worked"] = False  # A UI process in which `ps` has never produced a table.
        busybox = subprocess.CompletedProcess([], 1, stdout="", stderr="ps: bad -o argument")
        with mock.patch.object(jobs.subprocess, "run", return_value=busybox):
            self.assertIsNone(jobs.process_table(fresh=True))  # Once could be a passing failure.
            # Three refusals in a fraction of a second are still a failure that may pass: concluding
            # "no ps" then would mark every re-attached job lost at start-up.
            self.assertIsNone(jobs.fresh_table())
            jobs._shared["first_refusal"] -= (
                jobs.NO_PS_SECONDS
            )  # ... but refusing for that long is not.
            self.assertEqual(jobs.fresh_table(), {})  # Every time is a `ps` that cannot do this.
            self.assertEqual(jobs.process_table(fresh=True), {})
            manager = self.manager()
            job = manager.start("search", SLEEP, title="t", cwd=self.root)
            manager.stop(job["id"])  # Still stopped, through its handle.
            stopped = self.wait_for(manager, job["id"], ("stopped",))
            self.assertEqual(stopped["exit_code"], -signal.SIGINT)
            manager.jobs[job["id"]]["strays"] = [{"pid": 1, "started": "s", "command": "c"}]
            with self.assertRaisesRegex(ValueError, "could not be read"):
                manager.kill_strays(job["id"])

    def test_the_state_of_each_process_is_listed_and_one_stuck_while_exiting_is_known(self):
        """`ps` state UE (an uninterruptible wait while the exit has begun) is a process no signal can end."""
        listing = (
            "  101     1   101 Rs   Thu Oct  9 14:28:49 2026 /usr/bin/python3 -c pass\n"
            " 2123     1  2123 UEs  Thu Oct  9 00:42:00 2026 ./y2_h_search 8\n"
            " 2124     1  2124 Z    Thu Oct  9 00:42:01 2026 (y2_h_search)\n"
        )
        done = subprocess.CompletedProcess([], 0, stdout=listing, stderr="")
        with mock.patch.object(jobs.subprocess, "run", return_value=done):
            table = jobs.process_table(fresh=True)
        self.assertEqual(
            table[2123],
            {"ppid": 1, "pgid": 2123, "stat": "UEs", "started": "Thu Oct 9 00:42:00 2026", "command": "./y2_h_search 8"},
        )  # fmt: skip
        self.assertEqual([jobs.stuck(table[pid]) for pid in (101, 2123, 2124)], [False, True, True])
        self.assertFalse(jobs.stuck(None))
        self.assertEqual(jobs._stray(2123, table[2123])["state"], "UEs")
        self.assertTrue(jobs._stray(2123, table[2123])["stuck"])

    def test_start_times_do_not_depend_on_the_time_zone(self):
        utc = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(os.getpid())],
            capture_output=True,
            text=True,
            env=dict(os.environ, LC_ALL="C", TZ="UTC"),
            check=True,
        ).stdout.split()
        for zone in ("Asia/Tokyo", "America/Los_Angeles"):
            with mock.patch.dict(os.environ, {"TZ": zone, "LC_ALL": "de_DE.UTF-8"}):
                started = jobs.process_table(fresh=True)[os.getpid()]["started"]
            self.assertEqual(started, " ".join(utc))

    def test_one_listing_serves_everyone_who_only_looks(self):
        real, runs = jobs._list_processes, []
        self.patch(jobs, "_list_processes", lambda: runs.append(1) or real())
        first = jobs.process_table(fresh=True)
        self.assertIs(jobs.process_table(), first)
        self.assertIs(jobs.process_table(), first)
        self.assertEqual(len(runs), 1)
        self.assertIsNot(jobs.process_table(fresh=True), first)  # About to signal: read again.
        self.assertEqual(len(runs), 2)
        jobs._shared["began"] -= jobs.TABLE_SECONDS  # A moment later it is too old to share.
        jobs.process_table()
        self.assertEqual(len(runs), 3)

    def test_everything_below_several_processes_is_found(self):
        table = {
            pid: {"ppid": ppid, "pgid": pid, "started": "s", "command": "c"}
            for pid, ppid in ((10, 1), (11, 10), (12, 11), (20, 1), (21, 20), (30, 1))
        }
        self.assertEqual(sorted(jobs.descendants(table, 10)), [11, 12])
        self.assertEqual(sorted(jobs.descendants(table, 10, 20, 11)), [12, 21])
        self.assertEqual(jobs.descendants(table, 99), [])


@posix
class StartTests(Scratch):
    def test_a_job_can_be_interrupted_even_when_the_ui_ignores_interrupts(self):
        """A UI started with `&` from a script has SIGINT ignored, and children inherit that."""
        previous = signal.signal(signal.SIGINT, signal.SIG_IGN)
        self.addCleanup(signal.signal, signal.SIGINT, previous)
        manager = self.manager()
        script = (
            "import signal, time\n"
            "usual = signal.getsignal(signal.SIGINT) is signal.default_int_handler\n"
            "print('handler:', usual, flush=True)\n"
            "time.sleep(300)\n"
        )
        job = manager.start("search", [sys.executable, "-c", script], title="t", cwd=self.root)
        self.until(lambda: "handler: True" in manager.tail(job["id"])["text"], "the job's output")
        began = time.time()
        manager.stop(job["id"])
        stopped = self.wait_for(manager, job["id"], ("stopped",))
        self.assertLess(time.time() - began, jobs.STOP_GRACE_SECONDS - 1)
        self.assertEqual(stopped["exit_code"], -signal.SIGINT)  # Interrupted, not killed.

    def test_the_command_itself_runs_with_its_arguments_unchanged(self):
        manager = self.manager()
        arguments = ["two words", "", "it's", "line\nbreak", "-c", "--config", "$HOME *"]
        script = "import json, os, sys; print(json.dumps([os.getpid(), sys.argv[1:]])); sys.exit(7)"
        job = manager.start(
            "check", [sys.executable, "-c", script, *arguments], title="t", cwd=self.root
        )
        done = self.wait_for(manager, job["id"], ("failed",))
        self.assertEqual(done["exit_code"], 7)
        self.assertEqual(
            json.loads(manager.tail(job["id"])["text"].splitlines()[-1]), [job["pid"], arguments]
        )
        self.assertEqual(done["argv"][3:], arguments)

    def test_a_command_that_cannot_start_is_reported_at_once(self):
        manager = self.manager()
        text_file = write(self.root / "notes.txt", "not a program")
        for program in (self.root / "missing-program", text_file):
            with self.assertRaisesRegex(ValueError, "Could not start .*" + program.name):
                manager.start("check", [str(program)], title="t", cwd=self.root)
        self.assertEqual([job["status"] for job in manager.list()], ["failed", "failed"])
        self.assertEqual(manager.running(), [])
        with self.assertRaises(ValueError):
            manager.start("check", SLEEP, title="t", cwd=self.root / "no-such-folder")

    def test_the_launcher_says_so_in_the_log_when_nobody_reads_its_pipe(self):
        reader, writer = os.pipe()
        os.close(reader)
        self.addCleanup(os.close, writer)
        result = subprocess.run(
            [sys.executable, "-S", "-c", jobs.LAUNCHER, str(writer), str(self.root / "missing")],
            pass_fds=(writer,),
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(result.returncode, 127)
        self.assertIn("Could not start: [Errno 2]", result.stderr)

    def test_the_start_time_is_filled_in_later_when_the_listing_failed(self):
        manager = self.manager()
        with mock.patch.object(jobs, "_list_processes", return_value=None):
            job = manager.start("check", SLEEP, title="t", cwd=self.root)
            self.assertIsNone(job["process_started"])
        started = self.until(
            lambda: manager.get(job["id"])["process_started"], "the monitor to fill it in"
        )
        self.assertEqual(self.record(manager, job["id"])["process_started"], started)
        self.assertEqual(started, jobs.fresh_table()[job["pid"]]["started"])

    def test_a_search_is_a_long_job_that_keeps_the_mac_awake(self):
        self.assertIn("search", jobs.AWAKE_KINDS)
        manager = self.manager()
        with mock.patch.object(jobs, "keep_awake", return_value=4242) as helper:
            job = manager.start("search", SLEEP, title="t", cwd=self.root)
            short = manager.start("check", SLEEP, title="t", cwd=self.root)
        self.assertEqual(job["caffeinate_pid"], 4242)
        helper.assert_called_once_with(job["pid"])
        self.assertNotIn("caffeinate_pid", short)

    def test_a_research_is_a_long_job_that_keeps_the_mac_awake_too(self):
        self.assertIn("research", jobs.AWAKE_KINDS)
        manager = self.manager()
        with mock.patch.object(jobs, "keep_awake", return_value=4343) as helper:
            job = manager.start("research", SLEEP, title="t", cwd=self.root)
        self.assertEqual(job["caffeinate_pid"], 4343)
        helper.assert_called_once_with(job["pid"])


@posix
class StopTests(Scratch):
    def test_a_worker_cannot_start_a_session_while_the_job_is_being_stopped(self):
        """The worker starts a session every 30 ms. One started between the listing and the
        worker's end would be nobody's child any more, so the tree is suspended first. (A search is
        not suspended: it is asked to pause first, see PauseTests.)"""
        manager = self.manager()
        job = manager.start("solve", self.runner(pause=0.03), title="t", cwd=self.root)
        self.until(lambda: len(self.sessions()) >= 5, "the worker to start sessions")
        manager.stop(job["id"])
        stopped = self.wait_for(manager, job["id"], ("stopped",))
        self.assertEqual((stopped["exit_code"], stopped["strays"]), (130, []))
        self.assertIn("Interrupted.", manager.tail(job["id"])["text"])
        self.assertEqual(self.live_sessions(), [])

    def test_a_job_that_ignores_the_interrupt_is_killed_with_all_it_started_meanwhile(self):
        """It keeps starting sessions for the whole grace period. Before the kill everything is
        suspended and listed again, so the ones started last do not escape either."""
        self.patch(jobs, "STOP_GRACE_SECONDS", 1.0)
        manager = self.manager()
        argv = [sys.executable, str(self.root / "stubborn.py"), str(self.marker)]
        job = manager.start("solve", argv, title="t", cwd=self.root)
        self.until(lambda: len(self.sessions()) >= 3, "the job to start sessions")
        before = len(self.sessions())
        manager.stop(job["id"])
        stopped = self.wait_for(manager, job["id"], ("stopped",))
        self.assertEqual((stopped["exit_code"], stopped["strays"]), (-signal.SIGKILL, []))
        # It did go on during the grace period.
        self.assertGreater(len(self.sessions()), before + 5)
        self.assertEqual(self.live_sessions(), [])

    def test_stop_can_be_asked_again_when_the_first_attempt_did_not_finish(self):
        manager = self.manager()
        job = manager.start("search", SLEEP, title="t", cwd=self.root)
        with manager.lock:  # What is left when the thread of a Stop died half-way.
            manager.jobs[job["id"]].update(status="stopping", stop_requested=True)
        self.assertTrue(jobs.alive(job["pid"]))
        self.assertEqual(manager.stop(job["id"])["status"], "stopping")
        self.wait_for(manager, job["id"], ("stopped",))
        self.assertFalse(jobs.alive(job["pid"]))

    def test_stop_does_not_depend_on_the_record_on_disk(self):
        manager = self.manager("state/jobs")
        job = manager.start("search", SLEEP, title="t", cwd=self.root)
        shutil.rmtree(self.root / "state")  # `git clean -xfd`, or tidying up by hand.
        manager.stop(job["id"])
        self.wait_for(manager, job["id"], ("stopped",))
        self.assertFalse(jobs.alive(job["pid"]))
        self.assertEqual(self.record(manager, job["id"])["status"], "stopped")
        other = manager.start("search", SLEEP, title="t", cwd=self.root)
        with mock.patch.object(manager, "_save", return_value=False):  # A full disk.
            manager.stop(other["id"])
            self.wait_for(manager, other["id"], ("stopped",))
        self.assertFalse(jobs.alive(other["pid"]))

    def test_orphans_can_be_ended_while_the_search_goes_on(self):
        manager = self.manager()
        job = manager.start("search", self.runner(), title="t", cwd=self.root)
        self.orphan(manager, job)
        cleaned = manager.kill_strays(job["id"])
        self.assertEqual((cleaned["status"], cleaned["orphans"]), ("running", []))
        self.assertEqual(self.live_sessions(), [])
        time.sleep(3 * jobs.POLL_SECONDS)
        self.assertEqual(manager.get(job["id"])["orphans"], [])
        self.assertTrue(jobs.alive(job["pid"]))
        self.assertIsNone(manager.kill_strays("no-such-job"))

    def test_leftovers_that_have_exited_are_dropped_from_the_list(self):
        manager = self.manager()
        job = manager.start("check", [sys.executable, "-c", "pass"], title="t", cwd=self.root)
        self.wait_for(manager, job["id"], ("finished",))
        leftover = subprocess.Popen(SLEEP)
        self.addCleanup(leftover.wait)
        self.addCleanup(leftover.kill)
        started = jobs.fresh_table()[leftover.pid]["started"]
        record = manager.jobs[job["id"]]
        record["strays"] = [
            {"pid": leftover.pid, "started": started, "command": "still there"},
            {"pid": leftover.pid, "started": "Thu Jan 1 00:00:00 1970", "command": "PID reused"},
        ]
        manager.refresh_strays(record)
        self.assertEqual(
            [stray["command"] for stray in manager.get(job["id"])["strays"]], ["still there"]
        )
        leftover.kill()
        leftover.wait()

        def dropped():
            manager.refresh_strays(record)
            return not manager.get(job["id"])["strays"]

        self.until(dropped, "the list to notice that it has exited")
        self.assertEqual(self.record(manager, job["id"])["strays"], [])

    def test_stop_leftovers_says_what_really_happened(self):
        """A process stuck while exiting is never said to be stopped: it stays listed, marked stuck. One that had ended
        already is said to be gone. The sweep of the job's run (sweeper) is part of the answer, and when it cannot run
        what the job was seen to start is still stopped."""
        manager = self.manager()
        job = manager.start("check", [sys.executable, "-c", "pass"], title="t", cwd=self.root)
        self.wait_for(manager, job["id"], ("finished",))
        leftover = subprocess.Popen(SLEEP)
        self.addCleanup(leftover.wait)
        self.addCleanup(leftover.kill)
        table = jobs.fresh_table()
        started = table[leftover.pid]["started"]
        stuck_row = {"ppid": 1, "pgid": 2123, "stat": "UE", "started": "Thu Oct  9 00:42:00 2026", "command": "./search 8"}
        ended = next(pid for pid in range(90000, 99999) if pid not in table and pid != 2123)
        manager.jobs[job["id"]]["strays"] = [
            {"pid": leftover.pid, "started": started, "command": "sleep"},
            {"pid": 2123, "started": stuck_row["started"], "command": "./search 8"},
            {"pid": ended, "started": "Thu Jan  1 00:00:00 1970", "command": "ended long ago"},
        ]
        real = jobs.fresh_table

        def with_stuck(tries=3):
            found = real(tries)
            return None if found is None else {**found, 2123: stuck_row}

        swept = {"found": [], "killed": [{"pid": 4242, "command": "python3 tool.py"}], "stuck": [], "gone": [], "errors": []}
        manager.sweeper = lambda job: swept
        with mock.patch.object(jobs, "fresh_table", with_stuck):
            answer = manager.kill_strays(job["id"])
        stopped = answer["stopped"]
        self.assertEqual([item["pid"] for item in stopped["killed"]], [4242, leftover.pid])
        self.assertEqual([(item["pid"], item["state"], item["stuck"]) for item in stopped["stuck"]], [(2123, "UE", True)])
        self.assertEqual([item["command"] for item in stopped["gone"]], ["ended long ago"])
        self.assertEqual((stopped["running"], stopped["errors"], stopped["swept"]), ([], [], swept))
        self.assertIsNotNone(leftover.wait(timeout=10))
        # The stuck one stays listed, marked stuck (it is not running for the page's banner).
        with mock.patch.object(jobs, "fresh_table", with_stuck):
            answer = manager.kill_strays(job["id"])
        self.assertEqual([(item["pid"], item["stuck"]) for item in answer["strays"]], [(2123, True)])
        self.assertEqual([item["pid"] for item in answer["stopped"]["stuck"]], [2123])
        # A sweep that cannot run says why; what was listed is looked at all the same.
        def broken(job):
            raise ValueError("runner/leftovers.py is not there, so nothing was looked for.")

        manager.sweeper = broken
        with mock.patch.object(jobs, "fresh_table", with_stuck):
            answer = manager.kill_strays(job["id"])
        self.assertEqual(answer["stopped"]["errors"], ["runner/leftovers.py is not there, so nothing was looked for."])
        self.assertEqual([item["pid"] for item in answer["stopped"]["stuck"]], [2123])
        # A process the sweep could not stop (still there after SIGKILL: scan.sweep_shape's running) is said to be still
        # running, never left out; one the sweep dealt with is not looked at again.
        survivors = [{"pid": 999991, "command": "python3 tool.py", "state": "R"}, {"pid": 2123, "command": "./search 8", "state": "R"}]
        manager.sweeper = lambda job: {"found": survivors, "killed": [], "stuck": [], "gone": [], "running": survivors,
                                       "errors": []}  # fmt: skip
        with mock.patch.object(jobs, "fresh_table", with_stuck):
            answer = manager.kill_strays(job["id"])
        stopped = answer["stopped"]
        self.assertEqual([item["pid"] for item in stopped["running"]], [999991, 2123])
        self.assertEqual((stopped["killed"], stopped["stuck"], stopped["errors"]), ([], [], []))

    def test_a_search_that_paused_by_itself_is_paused_not_finished(self):
        """run.py exits with 0 when it pauses by itself (Pause after round, the usage limit, a step that cannot run): its
        last words say so. Not now.json: a later Continue from a terminal may have written it again."""
        manager = self.manager()
        cases = [
            ("search", "Paused after round 1, as planned. Continue goes on with round 2. (/r/runs/tcs3)", "paused"),
            ("research", "Blocked: the researcher wrote no papers/index.md. Fix it, then Continue runs that step again.", "paused"),
            ("demo", "Finished: the flow search reached its end (round 3). (/r/runs/tcs3)", "finished"),
            ("check", "Paused (usage_limit). Continue goes on from the records.", "finished"),
        ]  # fmt: skip
        for kind, line, status in cases:
            with self.subTest(kind=kind):
                script = f"print('Warning: a note'); print({line!r}); print('To continue: run.py search')"
                job = manager.start(kind, [sys.executable, "-c", script], title=kind, cwd=self.root)
                done = self.wait_for(manager, job["id"], ("finished", "paused"))
                self.assertEqual((done["status"], done["exit_code"]), (status, 0))
                self.assertEqual(done.get("pause_line"), line if status == "paused" else None)
                self.assertEqual(self.record(manager, job["id"])["status"], status)

    def test_shutdown_finishes_a_stop_that_is_under_way(self):
        self.patch(jobs, "STOP_GRACE_SECONDS", 1.0)
        manager = self.manager()
        deaf = (
            "import signal, time\n"
            "signal.signal(signal.SIGINT, signal.SIG_IGN)\n"
            "print('deaf', flush=True)\n"
            "time.sleep(300)\n"
        )
        slow = manager.start("solve", [sys.executable, "-c", deaf], title="slow", cwd=self.root)
        other = manager.start("search", SLEEP, title="other", cwd=self.root)
        self.until(
            lambda: manager.tail(slow["id"])["text"].endswith("deaf\n"), "the job to be ready"
        )
        manager.stop(slow["id"])  # Takes the whole grace period: the job ignores the interrupt.
        # The default exit: what runs is left, the stop that is under way is finished.
        kept = manager.shutdown(keep=True)
        self.assertEqual(kept, [other["id"]])
        self.assertEqual(manager.get(slow["id"])["status"], "stopped")
        self.assertFalse(jobs.alive(slow["pid"]))
        self.assertTrue(jobs.alive(other["pid"]))
        with self.assertRaisesRegex(ValueError, "shutting down"):
            manager.start("check", SLEEP, title="late", cwd=self.root)
        # --stop-jobs-on-exit: the search is asked to pause, once, and answers by itself.
        self.assertEqual(manager.shutdown(), [other["id"]])
        self.wait_for(manager, other["id"], ("stopped",))
        self.assertFalse(jobs.alive(other["pid"]))

    def test_shutdown_neither_waits_for_a_pause_nor_ends_one(self):
        """--stop-jobs-on-exit asks a search to pause and leaves it to save by itself, however
        long that takes: the UI exits at once and does not freeze or kill it."""
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 1.0)
        manager = self.manager()
        argv = [sys.executable, str(self.root / "stubborn.py"), str(self.marker)]
        job = manager.start("search", argv, title="deaf", cwd=self.root)
        self.keep_clean(job["pid"])
        self.until(lambda: len(self.sessions()) >= 2, "the search to start sessions")
        began = time.time()
        self.assertEqual(manager.shutdown(), [job["id"]])  # --stop-jobs-on-exit
        # Waiting for the pause would take STOP_GRACE_SECONDS (6 s) and more.
        self.assertLess(time.time() - began, 4.0)
        time.sleep(2 * 1.0 + 0.5)  # Twice the time a pause normally takes.
        pausing = manager.get(job["id"])
        self.assertEqual(pausing["status"], "stopping")
        self.assertTrue(jobs.alive(job["pid"]))
        before = len(self.sessions())
        time.sleep(0.5)
        self.assertGreater(len(self.sessions()), before)  # Not frozen: it goes on working.
        self.assertNotEqual(self.state_of(job["pid"])[:1], "T")


@posix
class PauseTests(Scratch):
    """Stop on a search is a request to pause: one SIGINT, and nothing else until the user asks for
    more (Force stop). The UI never freezes, kills or signals a search by itself."""

    def pauser(self, mode, pause):
        return [sys.executable, str(self.root / "pauser.py"), str(self.marker), mode, str(pause)]

    def deaf(self):
        """A search that does not answer the interrupt and goes on starting sessions."""
        return [sys.executable, str(self.root / "stubborn.py"), str(self.marker)]

    def ready(self, manager, job):
        self.until(lambda: "ready" in manager.tail(job["id"])["text"], "the job to be ready")

    def beats(self, folder=None):
        return [float(line) for line in ((folder or self.root) / "beats.txt").read_text().split()]

    def interrupts(self, folder=None):
        path = (folder or self.root) / "interrupts.txt"
        return len(path.read_text()) if path.exists() else 0

    def test_a_search_is_interrupted_once_and_not_frozen_while_it_pauses(self):
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 30.0)
        manager = self.manager()
        job = manager.start("search", self.pauser("clean", 2.0), title="t", cwd=self.root)
        self.ready(manager, job)
        began = time.time()
        shown = manager.stop(job["id"])
        # Shown as pausing at once, until when run.py has to save and exit.
        self.assertEqual(shown["status"], "stopping")
        self.assertGreater(shown["pausing_until"], began + 25)
        self.assertGreaterEqual(shown["interrupted_at"], began)
        self.until(lambda: "pausing" in manager.tail(job["id"])["text"], "it to start pausing")
        self.assertEqual(manager.get(job["id"])["status"], "stopping")
        stopped = self.wait_for(manager, job["id"], ("stopped",))
        self.assertGreaterEqual(time.time() - began, 1.5)  # It was given the time it took.
        self.assertEqual((stopped["exit_code"], stopped["strays"]), (0, []))
        self.assertNotIn("note", stopped)
        self.assertNotIn("pausing_until", stopped)
        self.assertEqual(self.interrupts(), 1)  # One SIGINT: a second would end it at once.
        beats = self.beats()
        self.assertGreater(len(beats), 10)
        # Nothing was suspended meanwhile: it wrote a beat every 0.1 s all along.
        self.assertLess(max(later - earlier for earlier, later in zip(beats, beats[1:])), 0.8)
        self.assertIn("paused", manager.tail(job["id"])["text"])
        self.assertEqual(self.live_sessions(), [])

    def test_asking_again_sends_no_second_interrupt(self):
        """A second SIGINT makes run.py exit at once without saving: Pause pressed twice, or by two
        pages, or after a restart of the UI, is still one interrupt."""
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 30.0)
        manager = self.manager()
        job = manager.start("search", self.pauser("clean", 1.5), title="t", cwd=self.root)
        self.ready(manager, job)
        first = manager.stop(job["id"])
        again = manager.stop(job["id"])
        manager.pause(job["id"])
        self.assertEqual(again["interrupted_at"], first["interrupted_at"])
        self.assertEqual(manager.get(job["id"])["interrupted_at"], first["interrupted_at"])
        self.wait_for(manager, job["id"], ("stopped",))
        self.assertEqual(self.interrupts(), 1)

    def test_what_a_paused_search_leaves_running_is_listed_and_not_ended_by_the_ui(self):
        """The run's own code ends what it started when it pauses. When something is left, the UI
        lists it (the page offers to stop it) and does nothing by itself."""
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 30.0)
        manager = self.manager()
        job = manager.start("search", self.pauser("leave", 0.3), title="t", cwd=self.root)
        self.ready(manager, job)
        self.until(lambda: manager.get(job["id"])["descendants"] >= 1, "the session to be seen")
        self.assertEqual(len(self.live_sessions()), 1)
        manager.stop(job["id"])
        stopped = self.wait_for(manager, job["id"], ("stopped",))
        self.assertEqual(stopped["exit_code"], 0)
        self.assertEqual([stray["pid"] for stray in stopped["strays"]], self.sessions())
        time.sleep(1.0)
        self.assertEqual(len(self.live_sessions()), 1)  # Nobody ended it.
        cleaned = manager.kill_strays(job["id"])  # The user's click.
        self.assertEqual((cleaned["strays"], self.live_sessions()), ([], []))
        # What it did, as the page says it: each process it stopped, nothing stuck, nothing that could not be stopped.
        stopped = cleaned["stopped"]
        self.assertEqual([item["pid"] for item in stopped["killed"]], self.sessions())
        self.assertEqual((stopped["stuck"], stopped["running"], stopped["errors"], stopped["swept"]), ([], [], [], None))

    def test_the_demo_and_a_research_are_paused_too(self):
        self.assertEqual(sorted(jobs.PAUSING_KINDS), ["demo", "research", "search"])
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 30.0)
        manager = self.manager()
        for kind in ("demo", "research"):
            job = manager.start(kind, self.pauser("clean", 0.5), title=kind, cwd=self.root)
            self.ready(manager, job)
            manager.stop(job["id"])
            self.assertGreater(manager.get(job["id"])["pausing_until"], time.time() + 20)
            self.assertEqual(self.wait_for(manager, job["id"], ("stopped",))["exit_code"], 0)
            (self.root / "interrupts.txt").unlink()

    def test_a_job_records_how_long_its_pause_may_take_by_the_workflow_file(self):
        """The page calls a pause late after runner.retries.pause_grace_seconds plus a minute, the
        number the job was started with (meta), not the UI's default."""
        manager = self.manager()
        job = manager.start(
            "search",
            self.pauser("clean", 0.5),
            title="t",
            cwd=self.root,
            meta={"pause_late_after_seconds": 321.0},
        )
        self.ready(manager, job)
        before = time.time()
        manager.stop(job["id"])
        asked = manager.get(job["id"])
        self.assertAlmostEqual(asked["pausing_until"] - asked["interrupted_at"], 321.0)
        self.assertGreaterEqual(asked["interrupted_at"], before - 1)
        self.wait_for(manager, job["id"], ("stopped",))

    def test_a_search_that_does_not_pause_is_never_frozen_or_killed_by_the_ui(self):
        """The usual time to pause passes, and then three times that: the job is still stopping,
        still alive and still working. What the UI does about it is up to the user."""
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 1.0)
        self.patch(jobs, "STOP_GRACE_SECONDS", 1.0)
        manager = self.manager()
        job = manager.start("search", self.deaf(), title="t", cwd=self.root)
        self.keep_clean(job["pid"])
        self.until(lambda: len(self.sessions()) >= 3, "the job to start sessions")
        shown = manager.stop(job["id"])
        self.assertEqual(shown["status"], "stopping")
        time.sleep(3.5)
        waiting = manager.get(job["id"])
        self.assertEqual((waiting["status"], jobs.alive(job["pid"])), ("stopping", True))
        self.assertLess(waiting["pausing_until"], time.time())  # The page says "still pausing".
        self.assertNotIn("note", waiting)
        self.assertNotEqual(self.state_of(job["pid"])[:1], "T")
        before = len(self.sessions())
        time.sleep(0.5)
        self.assertGreater(len(self.sessions()), before)  # Not frozen: it goes on working.
        # Only the user's click ends it: Force stop kills it and all it started, and says so.
        manager.force_stop(job["id"])
        stopped = self.wait_for(manager, job["id"], ("stopped",))
        self.assertEqual((stopped["exit_code"], stopped["strays"]), (-signal.SIGKILL, []))
        self.assertEqual((stopped["forced"], stopped["note"]), (True, jobs.FORCED))
        self.assertEqual(self.live_sessions(), [])

    def test_a_research_that_does_not_pause_is_ended_only_by_force_stop_and_says_how_to_go_on(self):
        """Pause is one SIGINT; only the click on Force stop kills a research, and its note says
        that Continue research resumes the session (its id was saved before the CLI started)."""
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 1.0)
        manager = self.manager()
        job = manager.start("research", self.deaf(), title="t", cwd=self.root)
        self.keep_clean(job["pid"])
        self.until(lambda: len(self.sessions()) >= 2, "the job to start sessions")
        with self.assertRaisesRegex(ValueError, "Pause it first"):
            manager.force_stop(job["id"])
        self.assertEqual(manager.stop(job["id"])["status"], "stopping")
        time.sleep(1.5)  # Past the usual time to pause: still left alone.
        waiting = manager.get(job["id"])
        self.assertEqual((waiting["status"], jobs.alive(job["pid"])), ("stopping", True))
        manager.force_stop(job["id"])
        stopped = self.wait_for(manager, job["id"], ("stopped",))
        self.assertEqual((stopped["forced"], stopped["note"]), (True, jobs.FORCED_RESEARCH))
        self.assertIn("Continue research resumes the session", stopped["note"])
        self.assertFalse(jobs.alive(job["pid"]))
        self.assertEqual(self.live_sessions(), [])

    def test_force_stop_is_for_a_pause_that_was_asked_for(self):
        manager = self.manager()
        job = manager.start("search", SLEEP, title="t", cwd=self.root)
        with self.assertRaisesRegex(ValueError, "Pause it first"):
            manager.force_stop(job["id"])
        self.assertEqual(manager.get(job["id"])["status"], "running")
        self.assertTrue(jobs.alive(job["pid"]))
        self.assertIsNone(manager.force_stop("no-such-job"))
        # Any other kind of job is simply stopped.
        solve = manager.start("solve", SLEEP, title="s", cwd=self.root)
        manager.force_stop(solve["id"])
        self.wait_for(manager, solve["id"], ("stopped",))
        self.assertFalse(jobs.alive(solve["pid"]))
        # A job that has ended is left as it is.
        self.assertEqual(manager.force_stop(solve["id"])["status"], "stopped")

    def test_the_other_jobs_keep_the_short_grace_and_are_suspended_first(self):
        self.patch(jobs, "STOP_GRACE_SECONDS", 1.0)
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 120.0)  # A test that used it would time out.
        manager = self.manager()
        for kind in ("solve", "judge", "check", "tests", "ui-tests"):
            job = manager.start(kind, self.deaf(), title=kind, cwd=self.root)
            self.until(lambda: len(self.sessions()) >= 3, "the job to start sessions")
            began = time.time()
            shown = manager.stop(job["id"])
            self.assertNotIn("pausing_until", shown)
            stopped = self.wait_for(manager, job["id"], ("stopped",), 20)
            self.assertLess(time.time() - began, 15, kind)
            self.assertEqual((stopped["exit_code"], stopped["strays"]), (-signal.SIGKILL, []), kind)
            self.assertNotIn("note", stopped)
            self.assertEqual(self.live_sessions(), [], kind)

    def test_a_ui_that_comes_back_during_a_pause_does_not_interrupt_again(self):
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 30.0)
        first = self.manager()
        job = first.start("search", self.pauser("clean", 3.0), title="t", cwd=self.root)
        self.ready(first, job)
        first.stop(job["id"])
        record = self.until(
            lambda: self.record(first, job["id"]).get("interrupted_at"), "the interrupt on record"
        )
        self.assertEqual(self.record(first, job["id"])["pausing_until"], record + 30.0)
        self.abandon(first)  # The UI process is gone: it records nothing and sends nothing more.
        second = self.manager()
        again = second.get(job["id"])
        # Still a pause that is under way, as the page showed it before the restart.
        self.assertEqual((again["status"], again["interrupted_at"]), ("stopping", record))
        self.assertEqual(again["pausing_until"], record + 30.0)
        second.stop(job["id"])  # Asked again: nothing more is sent.
        stopped = self.wait_for(second, job["id"], ("stopped",))
        self.assertEqual(stopped["note"], jobs.STOPPED_ADOPTED)
        self.assertEqual(self.interrupts(), 1)
        self.assertEqual(self.live_sessions(), [])

    def test_a_ui_that_comes_back_to_a_pause_that_does_not_end_goes_on_waiting(self):
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 1.0)
        first = self.manager()
        job = first.start("search", self.deaf(), title="t", cwd=self.root)
        self.keep_clean(job["pid"])
        self.until(lambda: len(self.sessions()) >= 2, "the job to start sessions")
        first.stop(job["id"])
        self.abandon(first)
        second = self.manager()
        time.sleep(3.0)
        waiting = second.get(job["id"])
        self.assertEqual((waiting["status"], waiting["adopted"]), ("stopping", True))
        self.assertTrue(jobs.alive(job["pid"]))
        self.assertNotEqual(self.state_of(job["pid"])[:1], "T")
        self.assertEqual(waiting["strays"], [])
        second.force_stop(job["id"])  # What the page offers by then, and only on a click.
        stopped = self.wait_for(second, job["id"], ("stopped",))
        self.assertEqual((stopped["forced"], stopped["strays"]), (True, []))
        self.assertFalse(jobs.alive(job["pid"]))
        self.assertEqual(self.live_sessions(), [])

    def test_a_pause_that_could_not_be_sent_is_not_shown_as_under_way(self):
        first = self.manager()
        job = first.start("search", SLEEP, title="t", cwd=self.root)
        self.abandon(first)
        second = self.manager()
        with mock.patch.object(jobs, "_list_processes", return_value=None):
            jobs._shared["began"] = float("-inf")  # The shared table has gone stale.
            with self.assertRaisesRegex(ValueError, "could not be read"):
                second.stop(job["id"])
        shown = second.get(job["id"])
        self.assertEqual((shown["status"], shown["stop_requested"]), ("running", False))
        self.assertNotIn("interrupted_at", shown)
        self.assertTrue(jobs.alive(job["pid"]))  # Nothing was sent.
        second.stop(job["id"])  # Asked again, with `ps` back.
        self.wait_for(second, job["id"], ("stopped",))
        self.assertFalse(jobs.alive(job["pid"]))

    def test_a_search_of_a_terminal_gets_the_time_to_pause_too(self):
        folder = self.root / "term dir"
        folder.mkdir()
        shutil.copy(self.root / "pauser.py", folder / "run.py")
        argv = [sys.executable, "-B", "run.py", "search", "--config", "w.yaml"]
        outside = subprocess.Popen(
            typed([*argv, str(self.marker), "clean", "2"]),
            cwd=folder,
            stdout=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.addCleanup(outside.wait)
        self.addCleanup(outside.kill)
        manager = self.manager()
        self.until(
            lambda: [e for e in manager.external_searches() if e["pid"] == outside.pid],
            "the search to show in the process list",
        )
        self.until(self.sessions, "the search to start its session")
        entry = jobs.fresh_table()[outside.pid]
        self.assertIsNone(self.outside(manager, outside)["interrupted_at"])
        began = time.time()
        manager.stop_external(outside.pid, entry["started"])
        # The page says "pausing" from now on, from what the UI itself did.
        asked = self.outside(manager, outside)
        self.assertGreaterEqual(asked["interrupted_at"], began)
        self.assertEqual(asked["pausing_until"], asked["interrupted_at"] + jobs.PAUSE_GRACE_SECONDS)
        manager.stop_external(outside.pid, entry["started"])  # Asked again: nothing is sent.
        self.assertEqual(outside.wait(timeout=20), 0)  # It paused and exited by itself.
        self.assertGreaterEqual(time.time() - began, 1.5)
        self.assertEqual(self.interrupts(folder), 1)
        beats = self.beats(folder)
        self.assertLess(max(later - earlier for earlier, later in zip(beats, beats[1:])), 0.8)
        self.until(lambda: not self.live_sessions(), "its session to be ended")  # By itself.
        self.assertIsNone(self.outside(manager, outside))
        self.assertEqual(manager.relays, {})  # Forgotten with the process.

    def test_a_search_of_a_terminal_that_does_not_pause_is_left_alone_until_force_stop(self):
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 1.0)
        folder = self.root / "term dir"
        folder.mkdir()
        shutil.copy(self.root / "stubborn.py", folder / "run.py")
        argv = [sys.executable, "-B", "run.py", "search", "--config", "w.yaml"]
        outside = subprocess.Popen(
            typed([*argv, str(self.marker)]),
            cwd=folder,
            stdout=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.addCleanup(outside.wait)
        self.addCleanup(outside.kill)
        manager = self.manager()
        self.until(
            lambda: [e for e in manager.external_searches() if e["pid"] == outside.pid],
            "the search to show in the process list",
        )
        self.until(lambda: len(self.sessions()) >= 2, "the search to start sessions")
        started = jobs.fresh_table()[outside.pid]["started"]
        with self.assertRaisesRegex(ValueError, "Pause it first"):
            manager.force_stop_external(outside.pid, started)
        manager.stop_external(outside.pid, started)
        time.sleep(3.5)
        self.assertIsNone(outside.poll())  # Three times the usual time later: alone, not killed.
        self.assertNotEqual(self.state_of(outside.pid)[:1], "T")
        before = len(self.sessions())
        time.sleep(0.5)
        self.assertGreater(len(self.sessions()), before)
        manager.force_stop_external(outside.pid, started)  # The user's click.
        self.assertEqual(outside.wait(timeout=20), -signal.SIGKILL)
        self.until(lambda: not self.live_sessions(), "the sessions it started to be ended")

    def test_a_pause_asked_of_a_terminal_search_is_remembered_by_the_next_ui(self):
        self.patch(jobs, "PAUSE_GRACE_SECONDS", 30.0)
        folder = self.root / "term dir"
        folder.mkdir()
        shutil.copy(self.root / "stubborn.py", folder / "run.py")
        argv = [sys.executable, "-B", "run.py", "search", "--config", "w.yaml"]
        outside = subprocess.Popen(
            typed([*argv, str(self.marker)]),
            cwd=folder,
            stdout=subprocess.DEVNULL,
            start_new_session=True,
        )
        self.addCleanup(outside.wait)
        self.addCleanup(outside.kill)
        first = self.manager()
        self.until(
            lambda: [e for e in first.external_searches() if e["pid"] == outside.pid], "the search"
        )
        started = jobs.fresh_table()[outside.pid]["started"]
        first.stop_external(outside.pid, started)
        asked = self.outside(first, outside)["interrupted_at"]
        self.abandon(first)
        second = self.manager()
        self.assertEqual(self.outside(second, outside)["interrupted_at"], asked)
        # And the next UI does not send it again either.
        second.stop_external(outside.pid, started)
        self.assertEqual(
            json.loads((second.directory / "relays.json").read_text(encoding="utf-8")),
            [{"pid": outside.pid, "started": started, "at": asked}],
        )


@posix
class RestartTests(Scratch):
    def test_start_times_written_in_local_time_by_an_earlier_version_still_match(self):
        listed = time.strftime("%a %b %d %H:%M:%S %Y", time.gmtime(1_790_000_000))
        local = time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(1_790_000_000))
        self.assertTrue(jobs._same_instant(local, listed))
        later = time.strftime("%a %b %d %H:%M:%S %Y", time.localtime(1_790_000_060))
        self.assertFalse(jobs._same_instant(later, listed))
        self.assertFalse(jobs._same_instant(None, listed))
        self.assertFalse(jobs._same_instant("not a time", listed))

    def test_orphaned_sessions_are_still_known_after_a_ui_restart(self):
        first = self.manager()
        job = first.start("search", self.runner(), title="t", cwd=self.root)
        orphans = self.orphan(first, job)
        self.assertEqual([orphan["pid"] for orphan in orphans], self.sessions())
        # The UI exits (its jobs keep running) or crashes, and is started again.
        first.shutdown(keep=True)
        self.abandon(first)
        second = self.manager()
        again = second.get(job["id"])
        self.assertEqual((again["status"], again["adopted"]), ("running", True))
        self.assertEqual([orphan["pid"] for orphan in again["orphans"]], self.sessions())
        time.sleep(3 * jobs.POLL_SECONDS)  # The monitor of the new UI keeps it on the list.
        self.assertEqual(
            [orphan["pid"] for orphan in second.get(job["id"])["orphans"]], self.sessions()
        )
        second.stop(job["id"])
        stopped = self.wait_for(second, job["id"], ("stopped",))
        # A search is paused, not killed: the orphan it left is listed, and the user ends it.
        self.assertEqual([stray["pid"] for stray in stopped["strays"]], self.sessions())
        self.assertEqual(len(self.live_sessions()), 1)
        self.assertEqual(second.kill_strays(job["id"])["strays"], [])
        self.assertEqual(self.live_sessions(), [])

    def test_a_job_that_ended_without_the_ui_still_shows_what_it_left_running(self):
        first = self.manager()
        job = first.start("search", self.runner(), title="t", cwd=self.root)
        self.until(
            lambda: [int(pid) for pid in self.record(first, job["id"])["seen"]][1:],
            "worker and session to be on record",
        )
        self.abandon(first)
        os.killpg(job["pid"], signal.SIGKILL)  # run.py dies without cleaning up; nobody watches.
        self.until(lambda: not jobs.alive(job["pid"]), "the runner to be gone")
        second = self.manager()
        lost = second.get(job["id"])
        self.assertEqual((lost["status"], lost["exit_code"]), ("ended", None))
        self.assertEqual(lost["note"], jobs.ENDED_UNSEEN)
        self.assertEqual(len(lost["strays"]), 2)  # The worker and the session it started.
        self.assertIn(self.sessions()[0], [stray["pid"] for stray in lost["strays"]])
        cleaned = second.kill_strays(job["id"])
        self.assertEqual(cleaned["strays"], [])
        self.assertEqual(self.live_sessions(), [])
        self.assertEqual(self.record(second, job["id"])["strays"], [])

    def test_a_stop_the_last_ui_did_not_finish_is_finished_by_the_next(self):
        first = self.manager()
        job = first.start("search", SLEEP, title="t", cwd=self.root)
        with first.lock:  # Stop was pressed, then the UI process died before acting on it.
            first.jobs[job["id"]].update(status="stopping", stop_requested=True)
            first._save(first.jobs[job["id"]])
        self.abandon(first)
        second = self.manager()
        stopped = self.wait_for(second, job["id"], ("stopped",))
        self.assertEqual((stopped["stop_requested"], stopped["note"]), (True, jobs.STOPPED_ADOPTED))
        self.assertFalse(jobs.alive(job["pid"]))
        self.assertEqual(self.record(second, job["id"])["status"], "stopped")

    def test_a_damaged_relay_file_does_not_keep_the_ui_from_starting(self):
        """jobs/relays.json says which searches of a terminal this UI asked to pause."""
        write(self.root / "jobs" / "relays.json", "{not json")
        self.assertEqual(self.manager().relays, {})
        listed = [{"pid": "x"}, 7, {"pid": 5, "started": "s", "at": "soon"}]
        listed.append({"pid": 6, "started": "t", "at": 1.5})
        write(self.root / "jobs" / "relays.json", json.dumps(listed))
        self.assertEqual(self.manager().relays, {(6, "t"): 1.5})

    def test_a_damaged_record_does_not_keep_the_ui_from_starting(self):
        folder = self.root / "jobs"
        write(folder / "a" / "job.json", "{not json")
        write(folder / "c" / "job.json", json.dumps(["a", "list"]))
        damaged = {"id": "x", "status": "running", "pid": [1], "seen": [1, 2], "orphans": {"a": 1}}
        write(folder / "b" / "job.json", json.dumps(dict(damaged, strays=[{"pid": "x"}, 7])))
        manager = self.manager()
        self.assertEqual([job["id"] for job in manager.list()], ["b"])
        job = manager.get("b")
        self.assertEqual((job["status"], job["strays"], job["descendants"]), ("ended", [], 0))
        self.assertEqual(manager.running(), [])
        self.assertIsNotNone(manager.kill_strays("b"))

    def test_a_failed_listing_does_not_end_or_forget_anything(self):
        first = self.manager()
        job = first.start("search", self.runner(), title="t", cwd=self.root)
        self.orphan(first, job)
        with mock.patch.object(jobs, "_list_processes", return_value=None):
            time.sleep(4 * jobs.POLL_SECONDS)  # Several rounds of the monitor without a list.
            watched = first.get(job["id"])
            self.assertEqual([orphan["pid"] for orphan in watched["orphans"]], self.sessions())
            self.assertEqual(watched["descendants"], 1)
            first.shutdown(keep=True)
            self.abandon(first)
            second = self.manager()  # Started while `ps` fails: the job is not written off.
            self.assertEqual(second.get(job["id"])["status"], "running")
            time.sleep(4 * jobs.POLL_SECONDS)
            self.assertEqual(second.get(job["id"])["status"], "running")
            self.assertEqual(self.record(first, job["id"])["status"], "running")
            with self.assertRaisesRegex(ValueError, "could not be read"):
                second.kill_strays(job["id"])
        self.until(
            lambda: "still running" in second.get(job["id"])["note"], "the job to be confirmed"
        )
        self.assertEqual(second.get(job["id"])["status"], "running")
        second.stop(job["id"])
        stopped = self.wait_for(second, job["id"], ("stopped",))
        self.assertEqual([stray["pid"] for stray in stopped["strays"]], self.sessions())
        self.assertEqual(second.kill_strays(job["id"])["strays"], [])
        self.assertEqual(self.live_sessions(), [])


@posix
class OutsideSearchTests(Scratch):
    def test_which_command_lines_are_a_search(self):
        framework = (
            "/opt/homebrew/Cellar/python@3.11/3.11.5/Frameworks/Python.framework/Versions/3.11/"
            "Resources/Python.app/Contents/MacOS/Python"
        )
        for command in (
            "/usr/bin/python3.11 -B run.py search --config a.yaml",
            "python run.py search",
            framework + " run.py search --resume",
            "/Users/me/my projects/mh/.venv/bin/python -B run.py search --config x.yaml",
            "python3 -X dev -u /Users/me/my projects/mh/run.py search",
        ):
            self.assertTrue(jobs.SEARCH.search(command), command)
        for command in (
            "grep run.py search",
            "grep python run.py search",
            "python run.py check --config a.yaml",
            "python judge/run.py judge --problem p.md",
            "python dry_run.py search",
            "python other.py /x/run.py search",
            "/usr/bin/time /usr/bin/python run.py search",
            "caffeinate -i python run.py search",
            "/bin/sh -c python run.py search",
        ):
            self.assertFalse(jobs.SEARCH.search(command), command)

    def test_which_command_lines_are_a_research(self):
        framework = (
            "/opt/homebrew/Cellar/python@3.11/3.11.5/Frameworks/Python.framework/Versions/3.11/"
            "Resources/Python.app/Contents/MacOS/Python"
        )
        for command in (
            "/usr/bin/python3.11 -B run.py research --config a.yaml",
            "python run.py research",
            framework + " -B runner/run.py research --config workflows/workflow.local.yaml --new",
            "/Users/me/my projects/mh/.venv/bin/python -B /Users/me/my projects/mh/runner/run.py research --config x.yaml",
            "python3 -X dev -u /Users/me/my projects/mh/run.py research",
        ):
            self.assertTrue(jobs.RESEARCH.search(command), command)
            self.assertFalse(jobs.SEARCH.search(command), command)  # It is not a search.
        for command in (
            "grep run.py research",
            "python run.py search --pause-after 2",
            "python run.py check --config a.yaml",
            "python dry_run.py research",
            "python other.py /x/run.py research",
            "/usr/bin/time /usr/bin/python run.py research",
            "caffeinate -i python run.py research",
            "/bin/sh -c python run.py research",
            "python run.py researchx",
        ):
            self.assertFalse(jobs.RESEARCH.search(command), command)

    def test_the_config_option_is_read_as_run_py_reads_it(self):
        for text, rest in (
            (" --config a.yaml", "a.yaml"),
            (" --resume --config=/x/my flows/w.yaml", "/x/my flows/w.yaml"),
            (" --conf b.yaml --resume", "b.yaml --resume"),
            (" --c c.yaml", "c.yaml"),
        ):
            self.assertEqual(jobs.CONFIG.search(text).group("rest"), rest)
        for text in (" --resume", " --configuration a.yaml", " x--config a.yaml"):
            self.assertIsNone(jobs.CONFIG.search(text))

    def test_a_search_belongs_to_a_workflow_by_file_never_by_name(self):
        here = write(self.root / "project" / "workflow.yaml")
        elsewhere = write(self.root / "other" / "workflow.yaml")
        spaced = write(self.root / "my project" / "w.yaml")

        def entry(config, cwd=None, command="python -B run.py search"):
            return {"pid": 1, "started": "s", "command": command, "config": config, "cwd": cwd}

        self.assertTrue(jobs.same_workflow(entry(str(here)), here))
        self.assertFalse(jobs.same_workflow(entry(str(elsewhere)), here))
        self.assertTrue(jobs.same_workflow(entry("workflow.yaml", str(here.parent)), here))
        self.assertTrue(
            jobs.same_workflow(entry("../project/workflow.yaml", str(spaced.parent)), here)
        )
        self.assertFalse(jobs.same_workflow(entry("workflow.yaml", str(elsewhere.parent)), here))
        self.assertFalse(jobs.same_workflow(entry("workflow.yaml"), here))  # Folder unknown.
        self.assertTrue(jobs.same_workflow(entry(f"{spaced} --resume"), spaced))
        self.assertTrue(
            jobs.same_workflow(entry("my project/w.yaml --resume", str(self.root)), spaced)
        )
        self.assertFalse(jobs.same_workflow(entry(f"{spaced} --resume"), here))
        os.symlink(here, self.root / "link.yaml")
        self.assertTrue(jobs.same_workflow(entry(str(self.root / "link.yaml")), here))
        gone = self.root / "project" / "deleted.yaml"
        self.assertTrue(jobs.same_workflow(entry("deleted.yaml", str(here.parent)), gone))
        # Without --config run.py uses the repository's workflows/workflow.yaml, next to the runner/
        # folder run.py is in.
        checkout = self.root / "checkout"
        default = write(checkout / "workflows" / "workflow.yaml")
        write(checkout / "runner" / "run.py")
        self.assertTrue(jobs.same_workflow(entry("", str(checkout / "runner")), default))
        in_runner = entry("", "/", command=f"python {checkout}/runner/run.py search")
        self.assertTrue(jobs.same_workflow(in_runner, default))
        self.assertFalse(jobs.same_workflow(entry("", str(checkout)), here))
        self.assertFalse(jobs.same_workflow(entry("", str(here.parent)), here))
        self.assertFalse(jobs.same_workflow(entry(""), default))

    def test_a_terminal_search_is_listed_with_its_folder_and_can_be_stopped(self):
        folder = self.root / "term dir"
        shutil.copytree(self.root, folder, ignore=shutil.ignore_patterns("term dir", "jobs"))
        workflow = write(folder / "my flows" / "w.yaml")
        same_name = write(self.root / "elsewhere" / "w.yaml")
        argv = [sys.executable, "-B", "run.py", "search", "--config", "my flows/w.yaml"]
        outside = subprocess.Popen(
            typed([*argv, str(self.marker)]),
            cwd=folder,
            stderr=subprocess.DEVNULL,  # Its traceback when it is interrupted.
            start_new_session=True,
        )
        self.addCleanup(outside.wait)
        self.addCleanup(outside.kill)
        manager = self.manager()
        ours = manager.start("search", [*argv, "--resume"], title="t", cwd=folder)

        def listed():
            return [
                e for e in manager.external_searches() if e["pid"] in (outside.pid, ours["pid"])
            ]

        found = self.until(listed, "the search to show in the process list")
        self.assertEqual([entry["pid"] for entry in found], [outside.pid])  # Not the UI's own job.
        entry = found[0]
        self.assertEqual(entry["config"], f"my flows/w.yaml {self.marker}")
        self.assertEqual(entry["cwd"], str(folder))
        self.assertEqual(entry["started"], jobs.fresh_table()[outside.pid]["started"])
        self.assertTrue(jobs.same_workflow(entry, workflow))
        self.assertFalse(jobs.same_workflow(entry, same_name))
        with mock.patch.object(jobs, "_list_processes", return_value=None):
            jobs._shared["began"] = float("-inf")  # The shared table has gone stale.
            self.assertEqual(listed(), found)  # A failed listing: what was true a moment ago.
            with self.assertRaisesRegex(ValueError, "could not be read"):
                manager.stop_external(entry["pid"], entry["started"])
        with self.assertRaisesRegex(ValueError, "no longer running"):
            manager.stop_external(entry["pid"], "Thu Jan  1 00:00:00 1970")
        self.until(self.sessions, "the search to start its session")
        manager.stop_external(entry["pid"], entry["started"])
        self.assertEqual(outside.wait(timeout=10), -signal.SIGINT)
        jobs.process_table(fresh=True)  # Not the listing from a moment ago.
        self.assertEqual(listed(), [])
        # One interrupt is all the UI sends: what the search left running is its own business.
        self.assertEqual(len(self.live_sessions()), 1)
        # Asked to stop one of the UI's own jobs this way, it is stopped as a job.
        manager.stop_external(ours["pid"], jobs.fresh_table()[ours["pid"]]["started"])
        self.assertEqual(self.wait_for(manager, ours["id"], ("stopped",))["stop_requested"], True)

    def test_a_research_of_a_terminal_is_listed_apart_from_the_searches(self):
        folder = self.root / "term dir"
        shutil.copytree(self.root, folder, ignore=shutil.ignore_patterns("term dir", "jobs"))
        workflow = write(folder / "my flows" / "w.yaml")
        same_name = write(self.root / "elsewhere" / "w.yaml")
        argv = [sys.executable, "-B", "run.py", "research", "--config", "my flows/w.yaml"]
        outside = subprocess.Popen(
            typed([*argv, str(self.marker)]),
            cwd=folder,
            stderr=subprocess.DEVNULL,  # Its traceback when it is interrupted.
            start_new_session=True,
        )
        self.addCleanup(outside.wait)
        self.addCleanup(outside.kill)
        manager = self.manager()
        ours = manager.start("research", [*argv, "--new"], title="t", cwd=folder)

        def listed(found=manager.external_research):
            return [e for e in found() if e["pid"] in (outside.pid, ours["pid"])]

        found = self.until(listed, "the process to show in the process list")
        self.assertEqual([entry["pid"] for entry in found], [outside.pid])  # Not the UI's own job.
        entry = found[0]
        self.assertEqual(entry["config"], f"my flows/w.yaml {self.marker}")
        self.assertEqual(entry["cwd"], str(folder))
        self.assertEqual(entry["started"], jobs.fresh_table()[outside.pid]["started"])
        self.assertTrue(jobs.same_workflow(entry, workflow))
        self.assertFalse(jobs.same_workflow(entry, same_name))
        # Without --config it names the repository's workflow, as a search does.
        nameless = dict(entry, config="", command=f"python {folder}/runner/run.py research", cwd="/")
        self.assertTrue(jobs.same_workflow(nameless, write(folder / "workflows" / "workflow.yaml")))
        # A research is not a search, and a search is not a research.
        self.assertEqual(listed(manager.external_searches), [])
        self.until(self.sessions, "the process to start its session")
        with mock.patch.object(jobs, "_list_processes", return_value=None):
            jobs._shared["began"] = float("-inf")  # The shared table has gone stale.
            self.assertEqual(listed(), found)  # A failed listing: what was true a moment ago.
        with self.assertRaisesRegex(ValueError, "no longer running"):
            manager.stop_external(entry["pid"], "Thu Jan  1 00:00:00 1970")
        manager.stop_external(entry["pid"], entry["started"])
        self.assertEqual(outside.wait(timeout=10), -signal.SIGINT)
        jobs.process_table(fresh=True)  # Not the listing from a moment ago.
        self.assertEqual(listed(), [])
        self.assertEqual(len(self.live_sessions()), 1)  # Left alone, as above.
        # Asked to stop one of the UI's own jobs this way, it is stopped as a job.
        manager.stop_external(ours["pid"], jobs.fresh_table()[ours["pid"]]["started"])
        self.assertEqual(self.wait_for(manager, ours["id"], ("stopped",))["stop_requested"], True)

    def test_a_process_that_is_neither_search_nor_research_is_never_stopped(self):
        manager = self.manager()
        sleeper = subprocess.Popen(SLEEP, start_new_session=True)
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)
        started = self.until(
            lambda: jobs.fresh_table().get(sleeper.pid), "the process to be listed"
        )
        with self.assertRaisesRegex(ValueError, "no longer running"):
            manager.stop_external(sleeper.pid, started["started"])
        self.assertIsNone(sleeper.poll())


class FolderKeyTests(Scratch):
    def test_one_key_per_folder_however_it_is_spelled(self):
        folder = self.root / "Shared-Memory"
        other = self.root / "other"
        folder.mkdir()
        other.mkdir()
        key = jobs.folder_key(folder)
        self.assertEqual(jobs.folder_key(str(folder) + os.sep), key)
        self.assertEqual(jobs.folder_key(other / ".." / "Shared-Memory"), key)
        self.assertNotEqual(jobs.folder_key(other), key)
        if hasattr(os, "symlink"):
            try:
                os.symlink(folder, self.root / "link")
            except OSError:
                pass
            else:
                self.assertEqual(jobs.folder_key(self.root / "link"), key)
        if jobs._ignores_case(str(self.root)):  # macOS and Windows disks, usually.
            self.assertEqual(jobs.folder_key(self.root / "shared-memory"), key)
            self.assertEqual(
                jobs.folder_key(self.root / "New" / "Deep"),
                jobs.folder_key(self.root / "new" / "deep"),
            )
        else:
            self.assertNotEqual(jobs.folder_key(self.root / "shared-memory"), key)
            self.assertNotEqual(
                jobs.folder_key(self.root / "New"), jobs.folder_key(self.root / "new")
            )
        self.assertNotEqual(
            jobs.folder_key(self.root / "new-a"), jobs.folder_key(self.root / "new-b")
        )

    def test_a_key_made_before_the_folder_existed_still_matches_afterwards(self):
        folder = self.root / "memory"
        before = "run:" + jobs.folder_key(folder)
        self.assertTrue(jobs.same_key(before, "run:" + str(folder)))
        folder.mkdir()  # run.py creates the memory folder when the search starts.
        after = "run:" + jobs.folder_key(folder)
        self.assertNotEqual(before, after)
        self.assertTrue(jobs.same_key(before, after))
        self.assertTrue(jobs.same_key(before, "run:" + str(self.root / "x" / ".." / "memory")))
        self.assertFalse(jobs.same_key(before, "run:" + jobs.folder_key(self.root / "memory2")))
        self.assertFalse(jobs.same_key(before, "other:" + jobs.folder_key(folder)))
        self.assertTrue(jobs.same_key("run:m", "run:m"))
        self.assertFalse(jobs.same_key("run:m", "run:n"))
        self.assertFalse(jobs.same_key(None, None))

    def test_one_search_per_records_folder_whatever_the_spelling(self):
        manager = self.manager()
        folder = self.root / "Shared-Memory"
        manager.start(
            "search", SLEEP, title="first", cwd=self.root, key="run:" + jobs.folder_key(folder)
        )
        folder.mkdir()
        spellings = [str(folder), str(self.root / "x" / ".." / "Shared-Memory")]
        if jobs._ignores_case(str(self.root)):
            spellings.append(str(self.root / "shared-memory"))
        for spelling in spellings:
            for key in ("run:" + spelling, "run:" + jobs.folder_key(spelling)):
                with self.assertRaisesRegex(ValueError, "same folders"):
                    manager.start("search", SLEEP, title="second", cwd=self.root, key=key)
        manager.start(
            "search", SLEEP, title="third", cwd=self.root, key="run:" + str(self.root / "else")
        )

    def test_a_research_runs_beside_a_search_and_a_job_with_a_key_of_its_own_is_free_of_the_others(self):
        """A key says what a job writes to; only a job with the same key (the same folder, however it
        is spelled) is refused. A research has none: its session folders are new ones, and run.py's
        own lock stops two processes in one folder."""
        manager = self.manager()
        records = self.root / "run"
        records.mkdir()
        search = manager.start(
            "search", SLEEP, title="search", cwd=self.root, key="run:" + jobs.folder_key(records)
        )
        research = manager.start("research", SLEEP, title="first", cwd=self.root)
        again = manager.start("research", SLEEP, title="second", cwd=self.root)
        statuses = [manager.get(job["id"])["status"] for job in (search, research, again)]
        self.assertEqual(statuses, ["running", "running", "running"])
        with self.assertRaisesRegex(ValueError, "search may write to a records folder"):
            manager.start(
                "search", SLEEP, title="third", cwd=self.root, key="run:" + str(records)
            )
        with self.assertRaisesRegex(ValueError, "same folders"):
            manager.start(
                "demo",
                SLEEP,
                title="demo",
                cwd=self.root,
                key="run:" + str(self.root / "x" / ".." / "run"),
            )
        other = self.root / "run2"
        other.mkdir()
        manager.start("search", SLEEP, title="fourth", cwd=self.root, key="run:" + str(other))
        keyed = manager.start(
            "research", SLEEP, title="keyed", cwd=self.root, key="papers:" + str(self.root)
        )
        with self.assertRaisesRegex(ValueError, "research may rebuild a papers folder"):
            manager.start(
                "research", SLEEP, title="again", cwd=self.root, key="papers:" + str(self.root)
            )
        self.assertEqual(manager.get(keyed["id"])["status"], "running")


class Output:
    """What a UI process prints, read from a pipe without blocking."""

    def __init__(self):
        self.reader, self.writer = os.pipe()
        self.text = ""

    def read(self):
        while self.reader is not None and select.select([self.reader], [], [], 0)[0]:
            data = os.read(self.reader, 65536)
            if not data:
                break
            self.text += data.decode("utf-8", "replace")
        return self.text

    def close(self):
        if self.reader is not None:
            os.close(self.reader)
            self.reader = None


@posix
class WebUiTests(Scratch):
    TOKEN = "t" * 48

    def test_an_address_nobody_answers_is_not_offered(self):
        """A UI that holds the state folder but cannot answer (suspended, hung) is not a usable address."""
        with socket.socket() as quiet:
            quiet.bind(("127.0.0.1", 0))
            quiet.listen(1)  # Accepts the connection but never answers.
            url = f"http://127.0.0.1:{quiet.getsockname()[1]}/#t={self.TOKEN}"
            began = time.monotonic()
            self.assertFalse(web_ui.answers(url, timeout=0.5))
            self.assertLess(time.monotonic() - began, 5)

    def setUp(self):
        super().setUp()
        self.state = self.root / "state"
        write(
            self.state / "preferences.json",
            json.dumps({"token": self.TOKEN, "runner": sys.executable}),
        )

    def start_ui(self, *extra, wait=True):
        output = Output()
        argv = [sys.executable, "-B", str(UI / "web_ui.py"), "--no-browser", *extra]
        process = subprocess.Popen(
            argv,
            stdout=output.writer,
            stderr=subprocess.STDOUT,
            env=dict(os.environ, MH_UI_STATE=str(self.state)),
            start_new_session=True,
        )
        os.close(output.writer)
        self.addCleanup(output.close)
        self.addCleanup(self.end, process)
        if wait:
            self.until(
                lambda: "Press Ctrl-C" in output.read() or process.poll() is not None, "the UI"
            )
        return process, output

    def end(self, process):
        if process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()

    def test_only_the_first_quit_signal_interrupts(self):
        saved = {
            getattr(signal, name): signal.getsignal(getattr(signal, name))
            for name in web_ui.QUIT_SIGNALS
        }
        self.addCleanup(setattr, sys, "unraisablehook", sys.unraisablehook)
        for number, handler in saved.items():
            self.addCleanup(signal.signal, number, handler)
            signal.signal(number, web_ui.interrupt)
        with self.assertRaises(KeyboardInterrupt):
            os.kill(os.getpid(), signal.SIGHUP)
            time.sleep(1)
        for (
            number
        ) in saved:  # The second SIGHUP of a closing terminal, an impatient Ctrl-C, a kill.
            self.assertIs(signal.getsignal(number), signal.SIG_IGN)
            os.kill(os.getpid(), number)
            time.sleep(0.05)

    def test_status_lines_do_not_fail_when_nobody_listens(self):
        reader, writer = os.pipe()
        os.close(reader)
        gone = os.fdopen(writer, "w")
        with mock.patch.object(sys, "stdout", gone):
            web_ui.say("into the void")
            web_ui.say("and again")
            self.assertIsNot(sys.stdout, gone)  # Later lines go nowhere instead of failing again.
            sys.stdout.close()
        with self.assertRaises(OSError):
            gone.close()

    def test_closing_the_terminal_stops_the_search_with_stop_jobs_on_exit(self):
        """zsh sends SIGHUP twice, 1.4 ms apart, when its terminal window closes, and by then
        printing fails. The shutdown must still run to its end. Without --stop-jobs-on-exit the
        search keeps running instead (test_detached.py)."""
        if signal.getsignal(signal.SIGHUP) is signal.SIG_IGN:
            self.skipTest("the tests were started under nohup, so a UI ignores SIGHUP on purpose")
        search = subprocess.Popen(typed(SLEEP), stderr=subprocess.DEVNULL, start_new_session=True)
        threading.Thread(target=search.wait, daemon=True).start()  # Collect it when it ends.
        self.addCleanup(lambda: search.poll() is None and search.kill())
        name = "20260101-000000-search-abcd"
        record = {
            "id": name,
            "kind": "search",
            "title": "Search before the restart",
            "status": "running",
            "pid": search.pid,
            "process_started": jobs.fresh_table()[search.pid]["started"],
            "stop_requested": False,
            "started_at": time.time(),
            "strays": [],
            "seen": {},
        }
        path = write(self.state / "jobs" / name / "job.json", json.dumps(record))
        ui, output = self.start_ui("--port", str(free_port()), "--stop-jobs-on-exit")
        self.until(lambda: "Re-attached to 1 job" in output.read(), "the UI to find the search")
        output.close()  # The terminal is gone.
        os.kill(ui.pid, signal.SIGHUP)
        os.kill(ui.pid, signal.SIGHUP)
        self.assertEqual(ui.wait(timeout=40), 0)
        # The search was asked to pause, once, and answers by itself (this one by ending): the
        # UI did not wait for it, so its record says it was pausing when the UI went.
        self.until(lambda: search.poll() is not None, "the search to end by itself")
        saved = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual((saved["status"], saved["stop_requested"]), ("stopping", True))
        self.assertIsInstance(saved["interrupted_at"], float)
        self.assertFalse((self.state / "ui.json").exists())

    def test_a_second_ui_on_the_same_state_folder_points_to_the_first(self):
        port = free_port()
        first, _ = self.start_ui("--port", str(port))
        address = f"http://127.0.0.1:{port}/#t={self.TOKEN}"
        self.assertEqual(json.loads((self.state / "ui.json").read_text())["pid"], first.pid)
        second = subprocess.run(
            [
                sys.executable,
                "-B",
                str(UI / "web_ui.py"),
                "--no-browser",
                "--port",
                str(free_port()),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
            env=dict(os.environ, MH_UI_STATE=str(self.state)),
        )
        self.assertEqual(second.returncode, 1)
        self.assertIn(address, second.stderr)
        self.assertIn(f"process {first.pid}", second.stderr)
        self.assertIn("MH_UI_STATE", second.stderr)
        self.assertNotIn("ready at", second.stdout)
        self.assertIsNone(first.poll())  # The first one is untouched and still answers.
        with socket.create_connection(("127.0.0.1", port), timeout=10):
            pass
        first.terminate()
        self.assertEqual(first.wait(timeout=30), 0)
        third, output = self.start_ui("--port", str(port))  # The lock went with the process.
        self.assertIn(address, output.read())
        self.assertIsNone(third.poll())


if __name__ == "__main__":
    unittest.main()
