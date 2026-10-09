"""Start, watch and stop the processes the UI launches (run.py check/search/research, tests, setup).

The UI is a window onto the project and a remote control for it, never a part of it. Three details
matter:

* A job must not die with the browser tab, nor with the UI. Every job runs in a session of its
  own, reads nothing, writes to a log file rather than a pipe, and starts with the usual signal
  handling whatever the UI had: closing the UI (Ctrl-C, its terminal window, a kill, a crash)
  leaves it running. A UI started again on the same state folder finds it by PID and start time,
  follows its log and can stop it. On macOS a `caffeinate -i -w PID` helper keeps the Mac from
  idle sleep while a long job runs; it is not part of the job and ends with it.
* A search or a research is paused by the UI, never stopped: Pause sends it one SIGINT, which
  run.py takes as "save everything and exit by yourself", and that is all.
  The UI does not wait for it, freeze it or kill it, however long the saving takes: a second
  SIGINT would make run.py exit at once, and a frozen goal session could not be paused. The job
  is shown as stopping until its process has ended; past PAUSE_GRACE_SECONDS the page says that it
  is still saving and offers Force stop, and only that click (force_stop) ever ends it by force.
* A stop that is a kill (Force stop, and the Stop of every other kind of job) must not leave
  anything spending. run.py starts every model CLI in its own session, and the harness worker's
  CLI is a grandchild that run.py does not kill itself. So the UI keeps a list of every
  descendant it has seen, on disk, and terminates that whole list. Nothing may be started while a
  job is being killed: that sequence suspends the whole tree before it kills what is left, so no
  process can appear between being listed and being killed.
"""

from __future__ import annotations

import calendar
import json
import os
import re
import secrets
import selectors
import shlex
import signal
import subprocess
import sys
import threading
import time
import traceback
from pathlib import Path

POSIX = os.name != "nt"


def _command(name):
    """`python [options] [folder/]run.py <name>` at the start of a command line as `ps` prints it.
    The interpreter and the script may be absolute paths that contain spaces, but nothing that
    looks like the next argument of another program (" /..." or " -...") may be part of them, so
    neither `time python run.py search` nor `python other.py /x/run.py search` counts."""
    return re.compile(
        r"^(?:\S*|/(?:(?!\s[-/]).)*?/)[Pp]ython[\d.]*\s+"
        r"(?:-[WX]\s+\S+\s+|-\S+\s+)*"
        r"(?P<script>(?:\S*/)?run\.py|/(?:(?!\s[-/]).)*?/run\.py)\s+" + re.escape(name) + r"\b"
    )


SEARCH = _command("search")  # a search, started here or in a terminal
RESEARCH = _command("research")  # a research session, started here or in a terminal
# --config as run.py's argument parser accepts it: any prefix down to --c, then "=" or a space.
CONFIG = re.compile(r"\s--c(?:o(?:n(?:f(?:ig?)?)?)?)?(?:=|\s+)(?P<rest>.*)", re.DOTALL)
# An exclusivity key that names a folder: an optional label, then a path or a "path:" folder_key.
KEY = re.compile(r"^(?P<label>(?:\w+:)??)(?:path:)?(?P<folder>(?:/|[A-Za-z]:[\\/]).*)$", re.DOTALL)
POLL_SECONDS = 1.0
STOP_GRACE_SECONDS = 6.0
# What a pause normally takes at most: run.py saves everything (goal threads included) on its first
# SIGINT and exits, and bounds that at the workflow file's runner.retries.pause_grace_seconds
# (90 s as shipped). The UI never acts on this time. It only tells the page when to stop saying
# "pausing" and say "still pausing", with a Force stop button to offer: the user's click, never the
# UI's own decision. This many seconds on top of that number is the page's "late"; a job started
# here records the number it was given (meta pause_grace_seconds), this is the default.
PAUSE_LATE_SECONDS = 60.0
PAUSE_GRACE_SECONDS = 150.0
# The jobs that are `run.py search` or `run.py research` (the demo is a search with stand-ins):
# their Stop is a pause, one SIGINT.
PAUSING_KINDS = ("search", "demo", "research")
# How old the shared process table may be for callers that only look. A little more than the
# monitor's period, so that while a job runs the monitor's listing serves every page.
TABLE_SECONDS = 1.25
LAUNCH_SECONDS = 15.0
SHUTDOWN_SECONDS = 10.0  # On top of the grace period: listing, suspending and killing a large tree.
CWD_RETRY_SECONDS = 30.0
# macOS: while a job of one of these kinds runs, `caffeinate -i -w PID` keeps the Mac from idle sleep.
CAFFEINATE = "/usr/bin/caffeinate"
KEEP_AWAKE = sys.platform == "darwin"
AWAKE_KINDS = ("search", "demo", "research", "tests", "ui-tests")
ENDED_UNSEEN = (
    "This job ended while no UI was running, so its exit code is unknown. "
    "The end of its log shows how it ended."
)
ENDED_ADOPTED = (
    "This job ended on its own. It was started by an earlier run of the UI, "
    "so its exit code is unknown. The end of its log shows how it ended."
)
CHECKING = "The UI was restarted; checking whether this job is still running."
FOUND = "Found still running after the UI was restarted."
FINISHING_STOP = "A Pause or Stop was under way when the UI last exited. This UI is finishing it."
FORCED = (
    "Force-stopped on request: whatever the run had not saved is lost. "
    "Continue resumes from the last saved state."
)
# A research session is continued: the CLI's session id was saved before it started.
FORCED_RESEARCH = (
    "Force-stopped on request: whatever the research had not saved is lost. The papers folder "
    "keeps what was downloaded, and Continue research resumes the session."
)
STOPPED_ADOPTED = (
    "Stopped after the UI was restarted. It was started by an earlier run of the UI, "
    "so its exit code is unknown."
)
STOPPED_UNSEEN = (
    "A Pause or Stop was under way when the UI exited, and the job ended while no UI was "
    "running, so its exit code is unknown."
)
# Notes that only describe a job found again after a restart while it runs: replaced when it ends.
PASSING_NOTES = (CHECKING, FOUND, FINISHING_STOP)
# Kept in memory only, never in job.json or the API.
TRANSIENT = ("unconfirmed", "unfinished_stop")
# How far the start time `ps` lists for a job's process may be from the job's started_at, in
# seconds, when the start time was never recorded (the UI went away first): the process is forked
# a moment after started_at, and `ps` gives whole seconds.
BEGAN_WINDOW = (-2.0, 5.0)
# Beside the job folders: which searches started outside the UI it has asked to pause.
RELAYS_FILE = "relays.json"
# How run.py says that a flow ended, at the start of a line (engine.pause and engine.finish print
# them), and how much of the end of a job's log is read for it: a search that paused by itself also
# exits with code 0.
ENDINGS = ("Paused", "Blocked:", "Finished:")
ENDING_BYTES = 8192

# The first program of every job on POSIX, run by the UI's own Python. A UI that was started in the
# background (`python ui/web_ui.py &` in a script) has SIGINT ignored, one under nohup SIGHUP, and a
# child inherits both: run.py would never see Stop's interrupt. This puts the signals back to their
# defaults, blocks none, and then becomes the real command, so a job behaves the same whatever the UI
# that started it had. If the command cannot be started, it says why on the pipe it was given.
LAUNCHER = """\
import os, signal, sys
for name in ("SIGINT", "SIGHUP", "SIGTERM", "SIGQUIT", "SIGPIPE", "SIGXFSZ", "SIGXFZ"):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), signal.SIG_DFL)
if hasattr(signal, "pthread_sigmask"):
    signal.pthread_sigmask(signal.SIG_SETMASK, [])
report = int(sys.argv[1])
os.set_inheritable(report, False)
try:
    os.execvp(sys.argv[2], sys.argv[2:])
except OSError as error:
    signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    try:
        os.write(report, str(error).encode("utf-8", "replace"))
    except OSError:  # Nobody reads the pipe any more: say it in the job's log instead.
        print("Could not start:", error, file=sys.stderr, flush=True)
    os._exit(127)
"""

_table_lock = threading.Lock()
_shared = {
    "table": None,
    "began": float("-inf"),
    "worked": False,
    "refusals": 0,
    "first_refusal": None,
}
NO_PS_SECONDS = 10.0  # How long `ps` must keep refusing before this system counts as having none.


def _list_processes():
    """One run of `ps`: the table, None when it failed, {} when this system has no usable `ps`."""
    try:
        completed = subprocess.run(
            ["ps", "axo", "pid=,ppid=,pgid=,stat=,lstart=,command="],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=15,
            check=False,
            # A start time identifies a process together with its PID, so it has to read the same
            # in every language and time zone, and across a change to summer time.
            env=dict(os.environ, LC_ALL="C", TZ="UTC"),
        )
    except (FileNotFoundError, PermissionError):
        return {}
    except (OSError, subprocess.SubprocessError):
        return None
    table = {}
    for line in completed.stdout.splitlines():
        parts = line.split(None, 9)  # lstart is five tokens: "Fri Oct  2 18:26:19 2026"
        if len(parts) < 10:
            continue
        try:
            pid, ppid, pgid = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            continue
        table[pid] = {
            "ppid": ppid,
            "pgid": pgid,
            "stat": parts[3],
            "started": " ".join(parts[4:9]),
            "command": parts[9],
        }
    if table and completed.returncode == 0:
        _shared.update(worked=True, refusals=0, first_refusal=None)
        return table
    # A `ps` that has never worked here and keeps refusing these options for a while (BusyBox has no
    # start-time column) is as good as none. A few refusals in a row are a failure that may pass: concluding
    # "no ps" too early would mark every running job lost at start-up.
    if completed.returncode > 0:
        _shared["refusals"] += 1
        if _shared["first_refusal"] is None:
            _shared["first_refusal"] = time.monotonic()
    lasting = (
        _shared["first_refusal"] is not None
        and time.monotonic() - _shared["first_refusal"] >= NO_PS_SECONDS
    )
    return {} if _shared["refusals"] >= 3 and lasting and not _shared["worked"] else None


def _same_instant(local, utc):
    """Whether a start time written in local time (as the UI did before it listed processes in UTC) is the
    same instant as one listed in UTC. Both read like "Fri Oct  2 18:26:19 2026"."""
    if not isinstance(local, str) or not isinstance(utc, str):
        return False
    try:
        mine = time.mktime(time.strptime(" ".join(local.split()), "%a %b %d %H:%M:%S %Y"))
        theirs = calendar.timegm(time.strptime(" ".join(utc.split()), "%a %b %d %H:%M:%S %Y"))
    except (ValueError, OverflowError):
        return False
    return abs(mine - theirs) < 1


def process_table(fresh=False):
    """pid -> {ppid, pgid, started, command}, or None when `ps` could not be run or read.

    None means "unknown", never "nothing is running": a caller skips what it was about to do. One
    table is shared and reused while it is about a second old, so pages that only look do not each
    run `ps`. Pass fresh=True before signalling a process or declaring one gone. Start times are
    UTC. Where processes cannot be listed at all (native Windows, a system without a full `ps`)
    the table is empty: jobs are then followed by their handle only and not found again after a
    UI restart.
    """
    if not POSIX:
        return {}
    asked = time.monotonic()
    with _table_lock:
        # A listing that began after this call was made is fresh enough for it, failed or not.
        if _shared["began"] >= (asked if fresh else time.monotonic() - TABLE_SECONDS):
            return _shared["table"]
        _shared["began"] = time.monotonic()
        _shared["table"] = _list_processes()
        return _shared["table"]


def fresh_table(tries=3):
    """A new process table, asking again a few times when `ps` fails. None when it keeps failing."""
    for attempt in range(tries):
        table = process_table(fresh=True)
        if table is not None:
            return table
        if attempt + 1 < tries:
            time.sleep(0.2)
    return None


def descendants(table, *roots):
    """Every process below the given ones, however deep."""
    children = {}
    for pid, info in table.items():
        children.setdefault(info["ppid"], []).append(pid)
    found, queue, known = [], list(roots), set(roots)
    while queue:
        for pid in children.get(queue.pop(), []):
            if pid not in known:
                known.add(pid)
                found.append(pid)
                queue.append(pid)
    return found


def alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if not POSIX:
        try:
            output = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            ).stdout
            return str(pid) in output
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _signal(pid, info, signum):
    """Signal one process, or its whole process group when it leads one. True when it was sent."""
    if pid <= 1 or pid == os.getpid():
        return False
    try:
        if info and info.get("pgid") == pid and pid != os.getpgrp():
            os.killpg(pid, signum)
        else:
            os.kill(pid, signum)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def kill_process(pid, table=None):
    """Force-stop one process, and its process group when it leads one."""
    if not POSIX:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        return
    _signal(pid, (table or {}).get(pid), signal.SIGKILL)


def _defunct(info):
    """A process that has ended and only waits for its parent to collect its exit status."""
    return info["command"].endswith("<defunct>")


def stuck(info):
    """Whether a process is stuck while exiting: `ps` state U (a wait inside the kernel that no
    signal interrupts) together with E (its exit has begun), or a zombie (Z). It uses no CPU, and
    no signal can end it: on macOS only a reboot clears it."""
    state = str((info or {}).get("stat") or "")
    return state[:1] == "Z" or (state[:1] == "U" and "E" in state[1:])


def _is(table, pid, started):
    """Whether this PID still is the process that started at that time, and has not ended.

    PIDs are reused, so a PID alone never identifies a process that is about to be signalled.
    """
    info = table.get(pid) if isinstance(pid, int) else None
    return bool(info and started and info["started"] == started and not _defunct(info))


def freeze(targets, spare=None):
    """Suspend these processes ({pid: start time}) and everything below them.

    A suspended process cannot start another one, so afterwards the list is complete: nothing can
    appear between being listed and being signalled. `spare` names one process that is left
    running while everything below it is suspended. Returns {pid: its row of the process table}
    for everything suspended, or None when the process list could not be read at all.
    """
    frozen = {}
    for _ in range(25):  # Each pass can only find what was started before the previous one.
        table = process_table(fresh=True) if frozen else fresh_table()
        if not table:
            return frozen or None
        tops = [pid for pid, started in targets.items() if _is(table, pid, started)]
        tops += [pid for pid, row in frozen.items() if _is(table, pid, row["started"])]
        wave = [pid for pid in tops + descendants(table, *tops) if pid not in frozen]
        wave = [pid for pid in wave if pid != spare]
        if not wave:
            break
        for pid in wave:
            _signal(pid, table[pid], signal.SIGSTOP)
            frozen[pid] = table[pid]
    return frozen


def kill_tree(targets):
    """Force-stop these processes ({pid: start time}) and everything below them.

    Everything is suspended first (see freeze), then killed. Returns {pid: row} for what is still
    running a moment later, which is normally nothing, or None when the process list could not be
    read, in which case nothing was signalled.
    """
    if not POSIX:
        for pid in targets:
            kill_process(pid)
        return {}
    frozen = freeze(targets)
    if frozen is None:
        return None
    for pid, row in frozen.items():
        _signal(pid, row, signal.SIGKILL)
    left = dict(frozen)
    for pause in (0.05, 0.1, 0.2, 0.3, 0.4):
        if not left:
            break
        time.sleep(pause)
        table = process_table(fresh=True)
        if table is None:
            continue
        left = {pid: row for pid, row in left.items() if _is(table, pid, row["started"])}
    return left


def _ignores_case(folder):
    """Whether names in this existing folder are found whatever their letter case."""

    def same(first, second):
        try:
            return os.path.samefile(first, second)
        except OSError:
            return False

    try:
        with os.scandir(folder) as entries:
            for entry in entries:
                if entry.name.swapcase() != entry.name:
                    return same(entry.path, os.path.join(folder, entry.name.swapcase()))
    except OSError:
        pass
    head, name = os.path.split(folder)
    return name.swapcase() != name and same(folder, os.path.join(head, name.swapcase()))


def folder_key(path):
    """One name per folder, however it is spelled.

    A link to the folder, a path through "..", and another letter case on a disk that ignores case
    (macOS and Windows disks usually do) all give the same key. A folder that exists is named by
    its identity on disk; one that is not there yet by its real path. Compare two keys with
    same_key(), which allows for the folder having been created in between.
    """
    real = os.path.realpath(os.path.expanduser(str(path)))
    try:
        info = os.stat(real)
        if info.st_ino:
            return f"inode:{info.st_dev}:{info.st_ino}"
    except OSError:
        pass
    parent = os.path.dirname(real)
    while not os.path.isdir(parent) and os.path.dirname(parent) != parent:
        parent = os.path.dirname(parent)
    return "path:" + (real.casefold() if _ignores_case(parent) else os.path.normcase(real))


def same_key(first, second):
    """Whether two exclusivity keys of jobs name the same thing.

    A key that names a folder ("run:" plus a path, or plus its folder_key) is compared as the
    folder it is now: the key of a search that started before run.py created its records folder
    spells the folder by path, and a later key for the same folder by its identity on disk.
    """

    def current(key):
        match = KEY.match(str(key))
        return match.group("label") + folder_key(match.group("folder")) if match else str(key)

    return bool(first and second) and (first == second or current(first) == current(second))


def working_directories(pids):
    """{pid: working directory} for those of the given processes that can be asked (your own)."""
    found = {}
    if os.path.isdir("/proc/self"):  # Linux
        for pid in pids:
            try:
                found[pid] = os.readlink(f"/proc/{pid}/cwd")
            except OSError:
                pass
        return found
    for program in ("lsof", "/usr/sbin/lsof"):  # macOS
        try:
            output = subprocess.run(
                [program, "-a", "-d", "cwd", "-Fn", "-p", ",".join(str(pid) for pid in pids)],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=10,
                check=False,
            ).stdout
        except FileNotFoundError:
            continue
        except (OSError, subprocess.SubprocessError):
            break
        current = None
        for line in output.splitlines():
            if line.startswith("p"):
                current = int(line[1:]) if line[1:].isdigit() else None
            elif line.startswith("n") and current is not None:
                found.setdefault(current, line[1:])
        break
    return found


def _same_file(first, second):
    try:
        return os.path.samefile(first, second)
    except OSError:  # One of them is not there (any more): compare where they would be.
        real = [os.path.normcase(os.path.realpath(path)) for path in (first, second)]
        return real[0] == real[1]


def workflow_candidates(entry):
    """The absolute paths an outside search's workflow file can have (one entry of
    Jobs.external_searches or Jobs.external_research).

    The path after --config is resolved against that process's working directory, as run.py
    does. `ps` joins the arguments with spaces, so a path that contains spaces cannot be told
    from the arguments after it: every prefix that ends where an argument could end is a
    candidate. Without --config, run.py uses workflows/workflow.yaml of the repository, next to
    the runner/ folder it is in.
    """
    cwd = entry.get("cwd")

    def absolute(path):
        if os.path.isabs(path):
            return path
        return os.path.join(cwd, path) if cwd else None

    text = (entry.get("config") or "").strip()
    if text:
        words = text.split(" ")[:60]
        candidates = [" ".join(words[: count + 1]) for count in range(len(words))]
    else:
        command = entry.get("command") or ""
        match = SEARCH.search(command) or RESEARCH.search(command)
        script = absolute(match.group("script")) if match else None
        if not script:
            return []
        folder = os.path.dirname(os.path.realpath(script))
        candidates = [os.path.join(os.path.dirname(folder), "workflows", "workflow.yaml")]
    return [path for path in (absolute(candidate) for candidate in candidates) if path]


def same_workflow(entry, workflow_path):
    """Whether an outside search (one entry of Jobs.external_searches) runs this workflow file.

    Decided by the file, never by its name alone: see workflow_candidates for how the path is read.
    """
    return any(_same_file(path, str(workflow_path)) for path in workflow_candidates(entry))


def _stray(pid, info):
    """A process a job left running, as its record and the page list it: `state` is what `ps` shows
    (Ss, R+, UE, ...), `stuck` whether it is stuck while exiting (see stuck)."""
    return {
        "pid": pid,
        "started": info["started"],
        "command": (info.get("command") or "")[:400],
        "state": info.get("stat") or info.get("state") or "",
        "stuck": stuck(info) if "stat" in info else bool(info.get("stuck")),
    }


def keep_awake(pid):
    """macOS: keep the Mac from idle sleep until process `pid` has ended. Returns the helper's PID.

    `caffeinate -w PID` ends by itself when that process ends. It is started beside the job, not
    in front of it (the job's command line stays its own, and the helper is never below the job,
    so it is never one of its leftovers), in a session of its own and with nothing of the UI's
    open, so it outlives the UI as the job does. None when there is no caffeinate or it fails to
    start: the job runs all the same.
    """
    if not KEEP_AWAKE or not os.access(CAFFEINATE, os.X_OK):
        return None
    try:
        helper = subprocess.Popen(
            [CAFFEINATE, "-i", "-w", str(pid)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            cwd="/",
            start_new_session=True,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    # Collected when it ends while this UI runs; after the UI is gone, the system collects it.
    threading.Thread(target=helper.wait, name="keep-awake", daemon=True).start()
    return helper.pid


class Jobs:
    def __init__(self, directory):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.jobs = {}
        self.processes = {}
        self.stoppers = {}  # job id -> the thread that is stopping that job right now
        self.helpers = []  # threads that finish a stop or a sweep for the UI's exit to wait for
        self.relaying = set()  # ids of the jobs whose pause is being sent right now
        self.closing = False
        self.outside_lock = threading.Lock()
        self.outside = {"found": [], "places": {}}  # outside searches, and where each one runs
        self.outside_research = {"found": [], "places": {}}  # the same for research sessions
        self.ended_unseen = set()  # ids of the jobs this UI found to have ended while none ran
        # Stop leftovers also sweeps the run a job worked on: sweeper(job) gives what the sweep of
        # runner/leftovers.py did ({found, killed, stuck, gone, errors}), or None when the job has
        # no run to sweep. The server sets it (see App.sweep_job); without it only what the job
        # was seen to start is stopped.
        self.sweeper = None
        # Searches started outside the UI that this UI asked to pause: (pid, start time) -> when.
        # Only what this UI did; whether the run is paused is read from the run's own files.
        self.relay_lock = threading.Lock()
        self.relays = self._load_relays()
        self._load()
        threading.Thread(target=self._watch, name="job-monitor", daemon=True).start()

    # ------------------------------------------------------------------ persistence
    def _path(self, job_id):
        return self.directory / job_id

    def _save(self, job):
        """Write the job's record. Call it with the lock held.

        A record that cannot be written (the state folder was removed, the disk is full) must not
        get in the way of controlling the process, so this answers False instead of raising.
        """
        path = self._path(job["id"]) / "job.json"
        record = {key: value for key, value in job.items() if key not in TRANSIENT}
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(".tmp")
            temporary.write_text(
                json.dumps(record, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
            )
            temporary.replace(path)
        except OSError:
            return False
        return True

    def _load_relays(self):
        try:
            listed = json.loads((self.directory / RELAYS_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        relays = {}
        for item in listed if isinstance(listed, list) else []:
            try:
                relays[(int(item["pid"]), str(item["started"]))] = float(item["at"])
            except (TypeError, KeyError, ValueError):
                continue
        return relays

    def _save_relays(self):
        """Write what the relays say. Call it with relay_lock held; a failure is not an error."""
        listed = [{"pid": pid, "started": s, "at": at} for (pid, s), at in self.relays.items()]
        try:
            temporary = (self.directory / RELAYS_FILE).with_suffix(".tmp")
            temporary.write_text(json.dumps(listed, indent=2) + "\n", encoding="utf-8")
            temporary.replace(self.directory / RELAYS_FILE)
        except OSError:
            pass

    def _load(self):
        pending = False
        for record in sorted(self.directory.glob("*/job.json")):
            try:
                job = json.loads(record.read_text(encoding="utf-8"))
                written = record.stat().st_mtime
            except (OSError, ValueError):
                continue
            if not isinstance(job, dict) or "id" not in job:
                continue
            job["id"] = record.parent.name
            for name, default in (("kind", ""), ("title", job["id"]), ("status", "lost")):
                job.setdefault(name, default)
            job.setdefault("stop_requested", False)
            self._tidy(job)
            if job["status"] in ("running", "stopping"):
                # Counted as running until the process list says otherwise. `unconfirmed` is when
                # the record was last written: the best guess for when a job that turns out to be
                # gone has ended. A Stop the last UI did not finish is finished by this one once
                # the job is confirmed (see _confirm): the user asked for it, and the UI may have
                # gone while the job's processes were suspended, which they would stay for good.
                # A pause whose SIGINT was sent is not unfinished: the project saves by itself,
                # and the job stays "stopping" (pausing) until its process has ended.
                unfinished = job["status"] == "stopping" or job.get("stop_requested") is True
                pausing = job.get("kind") in PAUSING_KINDS and job.get("interrupted_at") is not None
                job.update(
                    status="stopping" if pausing else "running",
                    adopted=True,
                    stop_requested=pausing,
                    unconfirmed=written,
                    note=CHECKING,
                )
                if unfinished and (job.get("forced") or not pausing):
                    job["unfinished_stop"] = True
                pending = True
            self.jobs[job["id"]] = job
        if pending:
            self._confirm(fresh_table())

    @staticmethod
    def _tidy(job):
        """Keep only well-formed entries in the lists of processes a saved record carries."""

        def sound(info):
            return isinstance(info, dict) and isinstance(info.get("started"), str)

        seen = job.get("seen") if isinstance(job.get("seen"), dict) else {}
        job["seen"] = {key: info for key, info in seen.items() if key.isdigit() and sound(info)}
        for name in ("strays", "orphans"):
            listed = job.get(name) if isinstance(job.get(name), list) else []
            job[name] = [
                info for info in listed if sound(info) and isinstance(info.get("pid"), int)
            ]

    def _confirm(self, table):
        """For jobs that were running when the UI last exited: are they still?"""
        if table is None:
            return  # `ps` failed: the monitor asks again; until then they count as running.
        resume, sweep = [], []
        with self.lock:
            for job in self.jobs.values():
                written = job.pop("unconfirmed", None)
                if written is None:
                    continue
                unfinished = job.pop("unfinished_stop", False)
                listed = table.get(job.get("pid")) if isinstance(job.get("pid"), int) else None
                # A job recorded by an earlier version of the UI, which wrote start times in local time.
                if (
                    listed
                    and not _is(table, job.get("pid"), job.get("process_started"))
                    and _same_instant(job.get("process_started"), listed.get("started"))
                ):
                    job["process_started"] = listed.get("started")
                if not job.get("process_started"):
                    # The UI went away before `ps` had told it the start time, or even the PID.
                    self._recognise(job, table)
                if _is(table, job.get("pid"), job.get("process_started")):
                    # What it was seen to start stays in `seen`; the monitor sorts that into
                    # descendants and orphans again.
                    job["note"] = FOUND
                    if unfinished:
                        job["note"] = FINISHING_STOP
                        resume.append(job["id"])
                else:
                    halted = unfinished or job.get("stop_requested")
                    job.pop("adopted", None)
                    job.update(
                        status="stopped" if halted else "ended",
                        stop_requested=bool(halted),
                        exit_code=None,
                        ended_at=job.get("ended_at") or self._last_sign(job, written),
                        strays=self._leftovers(job, table),
                        seen={},
                        orphans=[],
                        note=STOPPED_UNSEEN if halted else ENDED_UNSEEN,
                    )
                    if not halted:
                        self.ended_unseen.add(job["id"])
                    if halted and job["strays"] and self._kills(job):
                        # Asked to stop: none of it may go on, suspended or not.
                        sweep.append(job["id"])
                self._save(job)
        for job_id in resume:
            if self.jobs[job_id].get("forced"):
                self.force_stop(job_id)
            else:
                self.stop(job_id)
        for job_id in sweep:
            self._sweep(job_id)

    @staticmethod
    def _kills(job):
        """Whether the UI ends the processes a stopped job left behind by itself. It does not for a
        search or a research that was only paused (the page lists them, and the user stops
        them), since the run's own code ends what it started when it pauses."""
        return job.get("kind") not in PAUSING_KINDS or bool(job.get("forced"))

    def _sweep(self, job_id):
        """End what a job that was being stopped left behind, without holding up the caller."""

        def sweep():
            try:
                self.kill_strays(job_id)
            except ValueError:
                pass  # `ps` failed: they stay listed, and the page offers to stop them.

        helper = threading.Thread(target=sweep, name="sweep", daemon=True)
        with self.lock:  # shutdown() waits for these, as for a stop.
            helper.start()
            self.helpers = [thread for thread in self.helpers if thread.is_alive()] + [helper]

    def _recognise(self, job, table):
        """Fill in the PID and start time of a job whose UI went away before it had both.

        The process listed under the recorded PID (or, without one, the only process that leads a
        session of its own) counts only when it started together with the job and runs the job's
        command. A PID can be reused within seconds, and a process found this way can be stopped.
        """
        pid = job.get("pid")
        if isinstance(pid, int):
            candidates = [pid] if pid in table else []
        else:
            taken = {other.get("pid") for other in self.jobs.values() if other is not job}
            candidates = [
                number
                for number, info in table.items()
                if info["pgid"] == number and number not in taken
            ]
        found = [
            number
            for number in candidates
            if self._began_with(job, table[number]) and self._runs(job, table[number])
        ]
        if len(found) == 1:
            job.update(pid=found[0], process_started=table[found[0]]["started"])

    @staticmethod
    def _began_with(job, listed):
        """Whether a process listed under the job's PID started when the job was started."""
        try:
            began = calendar.timegm(
                time.strptime(" ".join(listed["started"].split()), "%a %b %d %H:%M:%S %Y")
            )
            started_at = float(job.get("started_at"))
        except (TypeError, ValueError, OverflowError, KeyError):
            return False
        early, late = BEGAN_WINDOW
        return started_at + early <= began <= started_at + late and not _defunct(listed)

    @staticmethod
    def _runs(job, listed):
        """Whether a listed process runs the job's command, or LAUNCHER on its way to it.

        `ps` joins the arguments with spaces and shows a line break as \\012. The program itself may
        be listed under another name (macOS's framework Python runs as .../Python.app/.../Python),
        so the arguments after it decide: the listed command must end with them.
        """
        argv = job.get("argv")
        if not isinstance(argv, list) or not argv:
            return False
        words = [" ".join(str(part).split()) for part in argv]
        command = " ".join(listed["command"].split())
        rest = " ".join(word for word in words[1:] if word)
        if not rest:
            return command == words[0]
        return command == " ".join(words) or command.endswith(" " + rest)

    def _last_sign(self, job, written):
        """The best guess for when a job that ended unseen did so: its last line of output, or the
        last time its record was written, whichever is later."""
        try:
            return max(written, self._log(job).stat().st_mtime)
        except OSError:
            return written

    def _log(self, job):
        """The file the job writes its output to.

        That is console.log in its folder here, unless this state folder is a copy: then the job
        still writes to the file it was started with, which its record names.
        """
        local = self._path(job["id"]) / "console.log"
        named = job.get("log") if isinstance(job, dict) else None
        if (
            isinstance(named, str)
            and os.path.isabs(named)
            and os.path.basename(named) == "console.log"
            and os.path.basename(os.path.dirname(named)) == job["id"]
            and os.path.isfile(named)
        ):
            return Path(named)
        return local

    @staticmethod
    def _leftovers(job, table):
        """What this job was seen to start and is still running: [{pid, started, command}].

        Without a process table nothing can be checked, and everything it had started is listed.
        """
        tracked = {int(key): info for key, info in (job.get("seen") or {}).items()}
        for info in (job.get("orphans") or []) + (job.get("strays") or []):
            tracked.setdefault(info["pid"], info)
        if table is None:
            return [_stray(pid, info) for pid, info in tracked.items()]
        return [
            _stray(pid, table[pid])
            for pid, info in tracked.items()
            if _is(table, pid, info["started"])
        ]

    # ------------------------------------------------------------------ queries
    def public(self, job):
        view = {key: value for key, value in job.items() if key != "seen" and key not in TRANSIENT}
        view["descendants"] = len(job.get("seen") or {})
        return view

    def list(self, limit=60):
        with self.lock:
            ordered = sorted(
                self.jobs.values(), key=lambda job: job.get("started_at", 0), reverse=True
            )
            return [self.public(job) for job in ordered[:limit]]

    def get(self, job_id):
        with self.lock:
            job = self.jobs.get(job_id)
            return self.public(job) if job else None

    def running(self, kinds=None):
        with self.lock:
            return [
                self.public(job)
                for job in self.jobs.values()
                if job["status"] in ("running", "stopping")
                and (kinds is None or job["kind"] in kinds)
            ]

    def tail(self, job_id, offset=0, limit=262144):
        if not re.fullmatch(r"[A-Za-z0-9_.-]+", job_id or ""):
            return {"text": "", "offset": 0, "size": 0}
        with self.lock:
            job = self.jobs.get(job_id)
            path = self._log(job) if job else self._path(job_id) / "console.log"
        if not path.is_file():
            return {"text": "", "offset": 0, "size": 0}
        size = path.stat().st_size
        offset = max(0, min(int(offset), size))
        if size - offset > limit:  # A late reader gets the newest part, not megabytes of history.
            offset = size - limit
        with path.open("rb") as stream:
            stream.seek(offset)
            data = stream.read(limit)
        return {
            "text": data.decode("utf-8", errors="replace"),
            "offset": offset + len(data),
            "size": size,
        }

    # ------------------------------------------------------------------ lifecycle
    def start(self, kind, argv, *, title, cwd, env=None, meta=None, key=None):
        with self.lock:
            if self.closing:
                raise ValueError("The UI is shutting down, so nothing new can be started.")
            if key:
                for other in self.jobs.values():
                    if other["status"] in ("running", "stopping") and same_key(
                        other.get("key"), key
                    ):
                        only = {
                            "research": "research may rebuild a papers folder",
                        }.get(kind, "search may write to a records folder")
                        raise ValueError(
                            f"'{other['title']}' is still running and uses the same folders. "
                            f"Stop it first: only one {only} at a time."
                        )
            job_id = time.strftime("%Y%m%d-%H%M%S") + f"-{kind}-" + secrets.token_hex(2)
            directory = self._path(job_id)
            directory.mkdir(parents=True)
            job = {
                "id": job_id,
                "kind": kind,
                "title": title,
                "argv": [str(part) for part in argv],
                "command_line": " ".join(shlex.quote(str(part)) for part in argv),
                "cwd": str(cwd),
                "key": key,
                "started_at": time.time(),
                "ended_at": None,
                "status": "running",
                "exit_code": None,
                "stop_requested": False,
                "strays": [],
                "seen": {},
                # The file the job writes to, wherever this state folder is later copied.
                "log": os.path.abspath(str(directory / "console.log")),
                "pid": None,
                "process_started": None,
            }
            job.update(meta or {})
            environment = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONIOENCODING="utf-8")
            environment.update(env or {})
            with (directory / "console.log").open("wb") as log:
                log.write(("$ " + job["command_line"] + "\n").encode("utf-8"))
                log.flush()
                # On record before the process exists: a UI that goes away in the middle of the
                # launch leaves a record by which the next one finds the job (see _recognise).
                self._save(job)
                try:
                    process = self._launch(job["argv"], cwd, log, environment)
                except (OSError, ValueError, subprocess.SubprocessError) as error:
                    log.write(f"Could not start: {error}\n".encode())
                    job.update(
                        status="failed", ended_at=time.time(), note=f"Could not start: {error}"
                    )
                    self.jobs[job_id] = job
                    self._save(job)
                    raise ValueError(f"Could not start {argv[0]}: {error}") from error
            job["pid"] = process.pid
            if kind in AWAKE_KINDS:
                job["caffeinate_pid"] = keep_awake(process.pid)
            self.jobs[job_id] = job
            self.processes[job_id] = process
            self._save(job)
        # The start time is half of the job's identity after a UI restart. When `ps` keeps failing
        # right now, the monitor fills it in later.
        self._identify(job, process, fresh_table())
        threading.Thread(target=self._wait, args=(job_id, process), daemon=True).start()
        return self.public(job)

    @staticmethod
    def _launch(argv, cwd, log, environment):
        options = {
            "cwd": str(cwd),
            "stdin": subprocess.DEVNULL,
            "stdout": log,
            "stderr": subprocess.STDOUT,
            "env": environment,
        }
        if not POSIX:
            return subprocess.Popen(
                argv, creationflags=subprocess.CREATE_NEW_PROCESS_GROUP, **options
            )
        if not sys.executable:
            return subprocess.Popen(argv, start_new_session=True, **options)
        # Through LAUNCHER rather than preexec_fn, which is not safe in a process with threads.
        reader, writer = os.pipe()
        try:
            process = subprocess.Popen(
                [sys.executable, "-S", "-c", LAUNCHER, str(writer), *argv],
                start_new_session=True,
                pass_fds=(writer,),
                **options,
            )
        except BaseException:
            os.close(reader)
            raise
        finally:
            os.close(writer)
        try:
            # The pipe closes without a word once the real command has taken over.
            with selectors.DefaultSelector() as waiter:
                waiter.register(reader, selectors.EVENT_READ)
                problem = os.read(reader, 4096) if waiter.select(LAUNCH_SECONDS) else b""
        except (OSError, ValueError):
            problem = b""  # It is running all the same; a failed start then shows in its log.
        finally:
            os.close(reader)
        if problem:
            process.wait()
            raise OSError(problem.decode("utf-8", "replace"))
        return process

    def _identify(self, job, process, table):
        info = (table or {}).get(job.get("pid"))
        with self.lock:
            if info and not job.get("process_started") and process.poll() is None:
                job["process_started"] = info["started"]
                self._save(job)

    def _wait(self, job_id, process):
        code = process.wait()
        try:
            self._ended(job_id, code)
        except Exception:  # noqa: BLE001 -- whatever went wrong, the job must not stay "running".
            traceback.print_exc()
            self._finish(job_id, code, [])

    def _ended(self, job_id, code, table=None):
        """The job's own process is gone and nobody asked for that: note what it left running."""
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job["status"] not in ("running", "stopping") or job_id in self.stoppers:
                return  # Already recorded, or a stop is under way and its thread records the end.
            tracked = {"seen": dict(job.get("seen") or {})}
        strays = self._leftovers(tracked, table or fresh_table())
        self._finish(job_id, code, strays)

    def _finish(self, job_id, code, strays):
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job["status"] not in ("running", "stopping") or job_id in self.stoppers:
                return
            self.processes.pop(job_id, None)
            if job.get("note") in PASSING_NOTES:
                job.pop("note")  # About finding it running after a restart: over now.
            if job["stop_requested"]:
                job["status"] = "stopped"
                if job.get("adopted") and code is None:
                    job["note"] = STOPPED_ADOPTED
            elif code is None:
                job["status"] = "ended"
                if job.get("adopted"):
                    job["note"] = ENDED_ADOPTED
            else:
                job["status"] = "finished" if code == 0 else "failed"
                # A search or a research that paused by itself (Pause after round, a usage limit,
                # a step that cannot run) also exits with 0: its last words say so.
                line = self._ending(job) if code == 0 and job.get("kind") in PAUSING_KINDS else ""
                if line.startswith(("Paused", "Blocked:")):
                    job.update(status="paused", pause_line=line)
            job.pop("pausing_until", None)
            job.update(exit_code=code, ended_at=time.time(), strays=strays, seen={}, orphans=[])
            self._save(job)

    def _ending(self, job):
        """The last line of the job's log that says how run.py ended its flow ("Paused ...",
        "Blocked: ..." or "Finished: ..."), from the last 8 KB; '' when there is none. Not now.json:
        a later Continue from a terminal may have written it again."""
        try:
            with self._log(job).open("rb") as stream:
                stream.seek(0, os.SEEK_END)
                stream.seek(max(0, stream.tell() - ENDING_BYTES))
                lines = stream.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return ""
        return next((line.strip() for line in reversed(lines) if line.startswith(ENDINGS)), "")

    def _watch(self):
        """Remember each running job's descendants, and notice when an adopted job exits.

        It looks once a second. A process whose parent is killed within a second of starting it
        is therefore never seen below the job and cannot be reported as left behind; Stop does
        not depend on this list alone (see _halt).
        """
        while not self.closing:
            time.sleep(POLL_SECONDS)
            with self.lock:
                active = [
                    job for job in self.jobs.values() if job["status"] in ("running", "stopping")
                ]
            if not active:
                continue
            table = process_table(fresh=True)
            if table is None:
                continue  # `ps` failed: learn nothing this second rather than believe all exited.
            self._confirm(table)
            for job in active:
                try:
                    self._track(job, table)
                except Exception:  # noqa: BLE001 -- one job's trouble must not end the monitor.
                    traceback.print_exc()

    def _track(self, job, table):
        pid = job.get("pid")
        with self.lock:
            if job["status"] not in ("running", "stopping"):
                return
            process = self.processes.get(job["id"])
            ended = process is None and not _is(table, pid, job.get("process_started"))
        if ended:  # An adopted job has no handle to wait on: its end shows in the process list.
            self._ended(job["id"], None, table)
            return
        if process is not None and not job.get("process_started"):
            self._identify(job, process, table)
        with self.lock:
            if job["status"] not in ("running", "stopping"):
                return
            seen = job.setdefault("seen", {})
            before = {key: info["started"] for key, info in seen.items()}
            current = set(descendants(table, pid))
            for child in current:
                info = table[child]
                seen[str(child)] = {
                    "started": info["started"],
                    "command": info["command"][:400],
                }
            gone = [key for key, info in seen.items() if not _is(table, int(key), info["started"])]
            for key in gone:
                del seen[key]
            # Still alive but no longer below the job: its parent was killed (a timeout or a
            # cancelled evaluation) and it now runs on its own - possibly still spending, unless
            # it is stuck while exiting (see stuck), which it says.
            orphans = [
                {
                    "pid": int(key),
                    "started": info["started"],
                    "command": info["command"],
                    "stuck": stuck(table.get(int(key))),
                }
                for key, info in seen.items()
                if int(key) not in current
            ]
            changed = orphans != job.get("orphans", [])
            job["orphans"] = orphans
            # On disk as well: after a UI restart this list is the only way to find the orphans.
            if changed or before != {key: info["started"] for key, info in seen.items()}:
                self._save(job)

    def stop(self, job_id):
        """Stop a job. A search or a research is only asked to pause (see pause); any other job
        is interrupted, and then it and all it started are killed (see _halt).

        Asking again while a job is "stopping" is allowed: when the thread that was stopping it is
        gone (it failed, or `ps` could not be read), a new one takes over.
        """
        with self.lock:
            job = self.jobs.get(job_id)
            pauses = bool(job) and POSIX and job.get("kind") in PAUSING_KINDS
        return self.pause(job_id) if pauses else self._begin_stop(job_id)

    def pause(self, job_id):
        """Ask a search (or a research) to pause itself.

        It gets one SIGINT, which run.py takes as "save everything and exit by yourself", and that
        is all this does, now or later: nothing is waited for, frozen or killed. The job is
        "stopping" until its process has ended, which it does by itself. A second SIGINT would make
        run.py exit at once, before it has finished saving, so it is never sent: the record keeps
        `interrupted_at`, and a UI that was restarted does not send it again either. A pause that
        takes too long is for the user to end, with force_stop.
        """
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job["status"] not in ("running", "stopping"):
                return self.public(job) if job else None
            if job.get("interrupted_at") is not None or job_id in self.relaying:
                return self.public(job)
            job.update(stop_requested=True, status="stopping")
            self.relaying.add(job_id)
            # On record before the signal: a UI that goes away in between sends it when it is back
            # (see _load and _confirm). A record that cannot be written does not hold it up.
            self._save(job)
        try:
            self._relay(job)
        finally:
            with self.lock:
                self.relaying.discard(job_id)
        return self.get(job_id)

    def _relay(self, job):
        """Send the one SIGINT of a pause, and note when."""
        process = self.processes.get(job["id"])  # None for a job found again after a UI restart.
        self._identified(job, process)
        self._look(job)
        delivered = self._interrupt(job.get("pid"), job.get("process_started"), process)
        with self.lock:
            if job["status"] != "stopping":
                return  # It ended while this looked: nothing more to say about its pause.
            if delivered is None:
                # `ps` failed, so it is not known which process is the job's: nothing was sent.
                job.update(stop_requested=False, status="running")
                self._save(job)
                raise ValueError(
                    "The list of running processes could not be read, so nothing was sent. "
                    "Try again."
                )
            if delivered:
                now = time.time()
                late = job.get("pause_late_after_seconds") or PAUSE_GRACE_SECONDS
                job.update(interrupted_at=now, pausing_until=now + late)
            self._save(job)

    def force_stop(self, job_id):
        """Kill a job and everything it started, at once. A click on Force stop asks for this; the
        UI never does it on its own.

        For a search or a research it is the way out of a pause that does not end: it
        needs a pause that was asked for (see pause), and whatever the run had not saved is lost.
        Any other job is stopped as stop() does.
        """
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job["status"] not in ("running", "stopping"):
                return self.public(job) if job else None
            if POSIX and job.get("kind") in PAUSING_KINDS:
                if job.get("interrupted_at") is None:
                    raise ValueError(
                        "Force stop is for a run that was asked to pause and has not finished "
                        "saving. Pause it first."
                    )
                # On record before anything is suspended: a UI that goes away in the middle of
                # the kill has it finished by the next one (see _load and _confirm).
                job.update(
                    forced=True, note=FORCED_RESEARCH if job.get("kind") == "research" else FORCED
                )
        return self._begin_stop(job_id)

    def _begin_stop(self, job_id):
        """Start the thread that stops a job (see _halt), unless one is stopping it already."""
        with self.lock:
            job = self.jobs.get(job_id)
            if not job or job["status"] not in ("running", "stopping"):
                return self.public(job) if job else None
            if job_id not in self.stoppers:
                job["stop_requested"] = True
                job["status"] = "stopping"
                worker = threading.Thread(target=self._stop, args=(job_id,), daemon=True)
                self.stoppers[job_id] = worker
                # On record before anything is suspended: if this UI goes away in the middle of
                # the stop, the next one finishes it (see _confirm). A record that cannot be
                # written does not hold up the stop.
                self._save(job)
                worker.start()
            return self.public(job)

    def _identified(self, job, process):
        """Before a job's process is signalled, make sure it is known by PID and start time: a
        record loaded while `ps` failed, or a start `ps` had not listed yet, is looked at again."""
        if "unconfirmed" in job or (process is not None and not job.get("process_started")):
            table = fresh_table()
            self._confirm(table)
            if process is not None:
                self._identify(job, process, table)

    def _stop(self, job_id):
        gone, strays = False, None
        try:
            gone, strays = self._halt(job_id)
        finally:
            with self.lock:
                self.stoppers.pop(job_id, None)
                process = self.processes.get(job_id)
                if process is not None:  # Ours by handle: the handle knows whether it has ended.
                    gone = process.poll() is not None
                if gone and strays is None:
                    strays = self._leftovers(self.jobs[job_id], fresh_table())
                if gone:
                    self._finish(
                        job_id, process.returncode if process is not None else None, strays
                    )
                # Otherwise the job stays "stopping", and Stop can be asked for again.

    def _halt(self, job_id):
        """Interrupt a job, give it a moment to end, then force-stop it and all it started. A
        search or a research is not interrupted again: it was asked to pause already, and
        the user has chosen to kill it (see force_stop).

        Returns (whether the job's own process is known to be gone, what is still running of the
        processes it had started). The second is normally an empty list.
        """
        job = self.jobs[job_id]
        pid = job["pid"]
        process = self.processes.get(job_id)  # None for a job found again after a UI restart.
        if not POSIX:
            kill_process(pid)
            if process is not None:
                try:
                    process.wait(timeout=STOP_GRACE_SECONDS)
                except subprocess.TimeoutExpired:
                    pass
            return True, []
        self._identified(job, process)
        self._look(job)
        with self.lock:
            if job["status"] != "stopping":
                return False, []  # Found to be gone already while the UI was not running.
            tracked = {int(key): dict(info) for key, info in (job.get("seen") or {}).items()}
        # The job's own process first, then all it was seen to start. Each is that process only
        # while PID and start time both still match.
        targets = {pid: job.get("process_started")}
        for child, info in tracked.items():
            targets.setdefault(child, info["started"])
        asked = job.get("kind") in PAUSING_KINDS  # Its pause was asked for: no second interrupt.
        # Suspend the whole tree first. Otherwise a harness worker could start one more model
        # session between the listing and its own end, and that session would be nobody's child.
        frozen = freeze(targets)
        if frozen is None:
            return self._halt_blind(pid, process, tracked, asked)
        known = dict(targets)
        known.update((child, row["started"]) for child, row in frozen.items())
        if pid in frozen and not asked:
            # run.py gets the interrupt the moment it runs again; what is below it stays
            # suspended. It prints its resume hint, ends its workers and exits 130.
            _signal(pid, frozen[pid], signal.SIGINT)
            _signal(pid, frozen[pid], signal.SIGCONT)
            self._await(process, pid, frozen[pid]["started"])
        # Whatever is left: the model sessions run.py does not end itself, and run.py too if the
        # interrupt did not end it. Suspended again and listed again before the kill.
        left = kill_tree(known)
        if process is not None:
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass
        if left is None:  # `ps` failed just now: what the job had started could not be checked.
            return False, [_stray(child, info) for child, info in tracked.items()]
        return pid not in left, [_stray(child, row) for child, row in left.items() if child != pid]

    def _look(self, job):
        """Add everything the job has started that exists right now to what it was seen to start:
        the monitor looks once a second, and a search that is paused is not suspended first, so a
        process it started in the last second would otherwise go unlisted if it is left running
        when the search exits."""
        table = fresh_table()
        pid = job.get("pid")
        if table is None or not _is(table, pid, job.get("process_started")):
            return
        with self.lock:
            seen = job.setdefault("seen", {})
            for child in descendants(table, pid):
                seen[str(child)] = {
                    "started": table[child]["started"],
                    "command": table[child]["command"][:400],
                }

    @staticmethod
    def _interrupt(pid, started, process):
        """Send SIGINT to the job's own process, and to it alone: True when it was sent, False when
        that process is gone, None when that cannot be told."""
        if process is not None:  # Our child: the handle knows whether it still is that process.
            if process.poll() is not None:
                return False
            try:
                process.send_signal(signal.SIGINT)
            except (ProcessLookupError, PermissionError):
                return False
            return True
        table = fresh_table()
        if table is None:
            return None
        if not _is(table, pid, started):
            return False
        return _signal(pid, None, signal.SIGINT)

    @staticmethod
    def _await(process, pid, started):
        """Wait until the job's own process has ended, at most the grace period."""
        deadline = time.time() + STOP_GRACE_SECONDS
        if process is not None:
            try:
                process.wait(timeout=max(0.0, deadline - time.time()))
            except subprocess.TimeoutExpired:
                pass
            return
        while time.time() < deadline:
            table = process_table(fresh=True)
            if table is not None and not _is(table, pid, started):
                return
            time.sleep(0.2)

    @staticmethod
    def _halt_blind(pid, process, tracked, pausing=False):
        """Stop a job while `ps` is failing: only its own process, and only if ours by handle.

        A job found again after a restart is known by PID and start time, which cannot be checked
        now, so it is left alone; Stop can be asked for again. A search was interrupted already
        (it was asked to pause) when it comes here, so it is killed at once.
        """
        for signum in (signal.SIGKILL,) if pausing else (signal.SIGINT, signal.SIGKILL):
            if process is None or process.poll() is not None:
                break
            try:
                os.killpg(pid, signum)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                process.wait(timeout=STOP_GRACE_SECONDS)
            except subprocess.TimeoutExpired:
                pass
        # What it had started could not be checked either, so all of it is listed as left behind.
        return False, [_stray(child, info) for child, info in tracked.items()]

    def kill_strays(self, job_id):
        """Stop leftovers: the processes a job left behind (after it ended) or orphaned (while it
        runs). First the sweep of the run it worked on (`sweeper`: runner/leftovers.py, which finds
        what carries the run's tag or works in its folders, also what a run.py of a terminal left),
        then what it was seen to start that is still running (see kill_tree). A process stuck while
        exiting cannot be stopped: it stays listed, marked stuck.

        Returns the job with `stopped`, what really happened: {killed, stuck, gone, running,
        errors, swept}. killed, stuck, gone (had ended already) and running (could not be stopped)
        list {pid, command, state, ...}; swept is what the sweep said it did ({found, killed, stuck,
        gone, errors}), None when there was no sweep."""
        unreadable = "The list of running processes could not be read, so nothing was stopped. Try again."
        with self.lock:
            job = self.jobs.get(job_id)
            if not job:
                return None
            listed = (job.get("strays") or []) + (job.get("orphans") or [])
            copy = dict(job)
        result = {"killed": [], "stuck": [], "gone": [], "running": [], "errors": [], "swept": None}
        if self.sweeper is not None:
            try:
                swept = self.sweeper(copy)
            except ValueError as error:  # The sweep could not run; what was listed is still stopped.
                result["errors"].append(str(error))
                swept = None
            if isinstance(swept, dict):
                result["swept"] = swept
                # running: what the sweep found and could not stop (still there after SIGKILL).
                for key in ("killed", "stuck", "gone", "running", "errors"):
                    result[key] += [item for item in swept.get(key) or [] if item]
        if not POSIX:
            kill_tree({item["pid"]: item["started"] for item in listed})
            result["killed"] += [_stray(item["pid"], item) for item in listed]
            return self._stopped(job, {}, result)
        table = fresh_table()
        if not table:
            if result["swept"] is None:
                raise ValueError(unreadable)
            result["errors"].append(
                "The list of running processes could not be read: what the job was seen to start "
                "was not stopped. Try again."
            )
            return self._stopped(job, None, result)
        # What the sweep has dealt with is not looked at again.
        done = {
            item.get("pid") for key in ("killed", "stuck", "gone", "running") for item in result[key] if isinstance(item, dict)
        }
        targets = {}
        for item in listed:
            pid = item["pid"]
            if pid in done or pid in targets:
                continue
            if not _is(table, pid, item["started"]):
                result["gone"].append(dict(_stray(pid, item), stuck=False))
            elif stuck(table[pid]):
                result["stuck"].append(_stray(pid, table[pid]))
            else:
                targets[pid] = item["started"]
        left = kill_tree(targets) if targets else {}
        if left is None:
            raise ValueError(unreadable)
        after = fresh_table()
        for pid, started in targets.items():
            row = left.get(pid)  # Still there a moment after the kill: as kill_tree saw it.
            if row is not None and after is not None:
                row = after[pid] if _is(after, pid, started) else None
            if row is None:
                result["killed"].append(_stray(pid, table[pid]))
            elif stuck(row):
                result["stuck"].append(_stray(pid, row))
            else:
                result["running"].append(_stray(pid, row))
        return self._stopped(job, after, result)

    def _stopped(self, job, table, result):
        """The end of kill_strays: the job's lists keep what is still there (with `table`, the
        processes it lists; without, as they were), and its answer says what happened."""
        with self.lock:
            if table is not None:
                for name in ("strays", "orphans"):
                    job[name] = [
                        _stray(item["pid"], table[item["pid"]])
                        for item in job.get(name) or []
                        if _is(table, item["pid"], item["started"])
                    ]
            self._save(job)
            return dict(self.public(job), stopped=result)

    def refresh_strays(self, job):
        """Drop strays that have since exited on their own, and say which of the others are stuck
        while exiting (see stuck)."""
        if not job.get("strays"):
            return
        table = process_table()
        if table is None:
            return
        with self.lock:
            remaining = [
                dict(item, state=table[item["pid"]].get("stat", ""), stuck=stuck(table[item["pid"]]))
                for item in job["strays"]
                if _is(table, item["pid"], item["started"])
            ]
            before = [(item["pid"], bool(item.get("stuck"))) for item in job["strays"]]
            job["strays"] = remaining
            if [(item["pid"], item["stuck"]) for item in remaining] != before:
                self._save(job)

    def external_searches(self):
        """`run.py search` processes that this UI did not start (for example from a terminal;
        also the `run.py search` of an older run, which is read the same way).

        Each is {pid, started, command, config, cwd, interrupted_at, pausing_until}: `config` is
        everything after --config on its command line ("" without one) and `cwd` its working
        directory (None when that cannot be read). same_workflow() uses both to tell which workflow
        file a search runs. The last two say when this UI asked it to pause, and until when the
        pause normally takes (both None when it did not).
        """
        return self._outside(SEARCH, self.outside)

    def external_research(self):
        """`run.py research` processes that this UI did not start: the same entries as
        external_searches() gives, for a research session started in a terminal."""
        return self._outside(RESEARCH, self.outside_research)

    def _outside(self, pattern, record):
        table = process_table()
        with self.outside_lock:
            if table is None:  # `ps` failed: what was true a moment ago.
                return [dict(entry) for entry in record["found"]]
            ours = set()
            with self.lock:
                for job in self.jobs.values():
                    if job["status"] in ("running", "stopping") and job.get("pid"):
                        ours.add(job["pid"])
            ours.update(descendants(table, *ours))
            found = []
            for pid, info in table.items():
                command = info["command"]
                match = "run.py" in command and pid not in ours and pattern.search(command)
                if match:
                    config = CONFIG.search(command, match.end())
                    found.append(
                        {
                            "pid": pid,
                            "started": info["started"],
                            "command": command[:500],
                            "config": config.group("rest").strip() if config else "",
                            "cwd": None,
                        }
                    )
            self._locate(found, record)
            self._relayed(found, table)
            record["found"] = found
            return [dict(entry) for entry in found]

    def _locate(self, found, record):
        """Fill in each outside process's working directory, asked once per process."""
        now = time.monotonic()
        names = {(entry["pid"], entry["started"]): entry for entry in found}
        places = {name: place for name, place in record["places"].items() if name in names}
        unknown = [
            name
            for name in names
            if name not in places
            or (places[name][0] is None and now - places[name][1] > CWD_RETRY_SECONDS)
        ]
        if unknown:
            answers = working_directories([pid for pid, _ in unknown])
            for name in unknown:
                places[name] = (answers.get(name[0]), now)
        for name, entry in names.items():
            entry["cwd"] = places[name][0]
        record["places"] = places

    def _relayed(self, found, table):
        """Note on each outside process when this UI asked it to pause (the page says "pausing"
        from then on), and forget the processes that have ended."""
        with self.relay_lock:
            kept = {key: at for key, at in self.relays.items() if _is(table, key[0], key[1])}
            if kept != self.relays:
                self.relays = kept
                self._save_relays()
            for entry in found:
                at = kept.get((entry["pid"], entry["started"]))
                entry["interrupted_at"] = at
                entry["pausing_until"] = None if at is None else at + PAUSE_GRACE_SECONDS

    def _ours(self, pid):
        """The id of this UI's own running job that is process `pid`, or None."""
        with self.lock:
            for job in self.jobs.values():
                if job["status"] in ("running", "stopping") and job.get("pid") == pid:
                    return job["id"]
        return None

    def _outside_search(self, pid, started):
        """The command of a search (or a research) that runs as process `pid`, which
        started at `started`. Raises ValueError when it is none."""
        table = fresh_table()
        if table is None:
            raise ValueError("The list of running processes could not be read. Try again.")
        command = table[pid]["command"] if _is(table, pid, started) else ""
        if not (SEARCH.search(command) or RESEARCH.search(command)):
            raise ValueError("That process is no longer running.")
        return command

    def stop_external(self, pid, started):
        """Pause a search (or a research) started outside the UI: the one SIGINT that
        pause() sends, and nothing else. The UI notes that it asked (see _relayed), so that the
        page says "pausing" until the process has ended; that the run is paused is read from the
        run's own files."""
        job_id = self._ours(pid)
        if job_id:
            self.stop(job_id)
            return
        self._outside_search(pid, started)
        with self.relay_lock:
            if (pid, started) in self.relays:
                return  # Asked already: a second SIGINT would end run.py at once, mid-save.
            try:
                os.kill(pid, signal.SIGINT)
            except PermissionError as error:
                raise ValueError(f"Could not signal process {pid}: {error}") from error
            except ProcessLookupError:
                return  # It ended just now.
            self.relays[(pid, started)] = time.time()
            self._save_relays()

    def force_stop_external(self, pid, started):
        """Kill a search (or a research) started outside the UI, with everything it
        started: what a click on Force stop asks for, never done by the UI on its own. It needs a
        pause that this UI asked for (stop_external), and whatever the run had not saved is lost."""
        job_id = self._ours(pid)
        if job_id:
            self.force_stop(job_id)
            return
        self._outside_search(pid, started)
        with self.relay_lock:
            asked = (pid, started) in self.relays
        if not asked:
            raise ValueError(
                "Force stop is for a run that was asked to pause and has not finished saving. "
                "Pause it first."
            )
        # Suspended whole before it is killed (see kill_tree). In a thread that shutdown() waits
        # for, so that the UI cannot exit between the two and leave it suspended.
        helper = threading.Thread(target=kill_tree, args=({pid: started},), daemon=True)
        with self.lock:
            helper.start()
            self.helpers = [thread for thread in self.helpers if thread.is_alive()] + [helper]

    def shutdown(self, keep=False):
        """Called when the UI exits.

        A stop that is under way is always finished: its thread would die with the UI and leave
        the kill half done. Jobs that are running are stopped too, unless `keep`, which is what
        the UI does by default (web_ui.py --stop-jobs-on-exit asks for the stop): they go on in
        the background and the next UI on this state folder finds them again. A search or an
        research that is stopped is only asked to pause (see pause): that is one signal,
        which the UI does not wait for, and the run saves by itself. Returns the ids of the jobs
        this was about: stopped or asked to stop now, or with `keep` left running.
        """
        with self.lock:
            self.closing = True  # Nothing can be started from here on.
            running = [job["id"] for job in self.jobs.values() if job["status"] == "running"]
            stopping = [job["id"] for job in self.jobs.values() if job["status"] == "stopping"]
        wanted = stopping + ([] if keep else running)
        for job_id in wanted:
            try:
                self.stop(job_id)
            except ValueError:
                pass  # `ps` failed: the pause was not sent, and the job still runs.
        with self.lock:
            workers = [self.stoppers.get(job_id) for job_id in wanted] + list(self.helpers)
        deadline = time.time() + STOP_GRACE_SECONDS + SHUTDOWN_SECONDS
        for worker in workers:
            if worker is not None:
                worker.join(max(0.0, deadline - time.time()))
        return running if keep else wanted
