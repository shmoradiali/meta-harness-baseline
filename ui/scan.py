"""Read what a v2 run has written, for the web UI: the records folders of run.py (SPEC_v2 6).

A run's records folder is the run's own record. now.json says where the flow is, rounds/NN/<step>/
hold the work and rounds/NN/<step>.json the markers that say it is done (a folder has finished
when its marker is next to it), rounds/index.json is the run index, warnings.jsonl lists what looked
wrong, private/ holds the judge's records. A research session has a folder of its own (now.json,
find_papers/, ...), and papers/ is the library it builds. The runs folder (the folder that holds
the search's records folder) keeps every run, each under its own name: the History page lists them.

Nothing here keeps state about a run and nothing is written: everything is read from the files, so a
run started in a terminal looks the same as one started from the UI. The files are written by
another process at any moment, so each one is read defensively: a missing, half-written or odd
file means "nothing there" for that one value, never an error (the next poll reads it again).
The UI never imports the runner: the shapes read here are the files' shapes, not its code.
"""

import hashlib
import json
import math
import os
import re
import threading
import time
from datetime import datetime
from urllib.parse import quote, unquote

import ledger  # The calls of one folder with their sessions linked (ledger.chain).
import live as measures  # The module: a harness run's memory samples (resources.json, .jsonl).

LOCK_FILE = ".lock"  # Held (an flock) by the run.py that works in a folder; its pid is inside.
NOW, RUN = "now.json", "run.json"  # Where the flow is; what the folder holds (version, id, flow).
PAUSING, PAUSE_AFTER = "pausing.json", "pause-after.json"  # A pause in progress; a planned one.
WARNINGS = "warnings.jsonl"  # Every warning of the folder, one JSON object per line.
ABANDONED = "abandoned.json"  # A paused research session that `--new` left behind.
CANCELLED = "cancelled.json"  # Cancel (web UI): the run is over for good; its folder stays.
OLD_ROUNDS, OLD_PAUSED = "rounds.json", "paused.json"  # A run of the old format (v1).
# The ids of the shipped workflow's steps that the live cells and the evaluation read: the harness
# run and the judge inside a problem, and the researcher's session. Another workflow file that
# names them otherwise still has its rounds and tables; only these details need the names.
SOLVER, JUDGE, FIND_PAPERS = "solver", "judge", "find_papers"
EVALUATION = "evaluation"  # The shipped workflow's evaluation step (a round's figures).
USE_SEED = "use_seed"  # Copies the seed in round 1 (the base of a program's speedups).
HANDOVER = "handover"  # The code search's last step: a copy of the last round's program.
# What a run of a program (runner/program.py's run_program: a timed run, then the checker or the
# profiler) leaves in its try folder (solver-001, profile-001) besides result.json; a harness run
# leaves launch.json and state.json instead.
PROGRAM_FILES = ("check.json", "output_head.txt", "profile.json", "profile.txt", "stdout.txt",
                 "stderr.txt")
HARNESS_FILES = ("launch.json", "state.json", "harness.log")
PROFILE_ROWS = 40  # The most rows of each table of a profile.json the evaluation detail carries.
# A try of an inner ask step (judge-001) has ended when it holds one: its answer, or why every
# attempt failed.
ENDED = ("result.json", "error.json")
# The figures of a round that the History page shows (the evaluation's summary in the run index;
# challenger_scores in a run of the old format): the counts, and the expected performance (overall
# and per kind of problem) and expected cost (weighted tokens and US dollars per problem) that the
# matharena workflow's summary gives, or the figures of a program's round that the code search's
# gives (its speedup over the seed, none in round 1; its correct rate; its mean time per instance of
# the correct runs; its runs and their categories). A figure the summary does not give, or gives as
# a mapping (one value per problem), is None.
FIGURES = (
    "problems",
    "solved",
    "pass",
    "pass_with_fix",
    "partial",
    "reject",
    "harness_failures",
    "discarded",
    "limit_exceeded",
    "tokens_weighted",
    "seconds",
    "expected_performance",
    "performance_answer",
    "performance_proof",
    "expected_cost",
    "expected_cost_usd",
    "runs",
    "speedup",
    "correct_rate",
    "expected_seconds",
    "expected_wall_seconds",
    "geomean_seconds",
    "seconds_total",
    "wrong",
    "crashes",
    "cpu_rule",
    "build_failures",
)
WARNINGS_SHOWN = 50  # How many warnings /api/state carries (newest first).
# A note about a pause among a harness run's warnings, as runners before this version wrote it:
# "Resumed (stopped: ...)" in result.json, and "solver-001: Resumed (stopped: ...)" in warnings.jsonl
# (with the problem in front once steps.run_harness names it). It only repeats that the run was
# paused. "Resumed (it did not end properly)" says that run.py was killed: that one is a warning.
PAUSE_NOTE = re.compile(r"^(?:\S+/)?(?:solver-\d+: )?Resumed \((?!it did not end properly\))")
# The sources of warnings.jsonl rows that every start records again while they hold (the notes
# about the workflow file): only those of the latest start still apply. Not "flow": the runner
# also writes those during a run (another run.py at a step, the run index not written), and no
# start records them again.
STARTED_SOURCES = ("file",)
LEFTOVERS = "leftovers.json"  # What the runner found still running when a call or a harness run ended.
# How runner/leftovers.py names, among its errors, a process that SIGKILL did not end.
STILL_RUNNING = re.compile(r"^process (\d+) \(.*\) is still running after SIGKILL$", re.DOTALL)
LOG_LIMIT = 64 * 1024  # The most of a harness.log the evaluation detail carries.
TEXT_LIMIT = 400_000  # The most of a text file (index.md, problem.md) the answers carry.
PROOF_LIMIT = 1_000_000  # The most of a proof (solution.md) the evaluation detail carries.
READ_LIMIT = 32 * 1024 * 1024  # A JSON file larger than this is not read.
STREAM_LIMIT = 64 * 1024 * 1024  # Of a longer event stream, only the end is counted.
# What a harness run records when it was stopped (Pause, Ctrl-C) or cancelled with its problem.
STOPPED = ("Interrupted", "Evaluation cancelled")
STOPPED_TYPES = ("KeyboardInterrupt", "Interruption", "RunInterrupted")
# What reading an event with an unexpected shape can raise (a list for an object, absurd nesting).
ODD_SHAPE = (AttributeError, KeyError, TypeError, ValueError, ArithmeticError, RecursionError)
SEPARATOR = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$")  # |---|---|
WEB_WORDS = re.compile(rb"WebSearch|WebFetch|web_search")

_streams = {}  # event stream path -> what has been counted of it so far (_web_use)
_streams_lock = threading.Lock()  # The server answers several requests at once.
_markers = {}  # a finished item's marker path -> ((mtime, size), its _figures) (_marker_figures)
_markers_lock = threading.Lock()
_replaced = set()  # the `where` of warnings about a try that a later try replaced (replaced_try)


def forget():
    """Drop what was kept for the next read (the answers are read again from the files)."""
    with _streams_lock:
        _streams.clear()
    with _markers_lock:
        _markers.clear()
    _replaced.clear()
    measures.forget()


# --------------------------------------------------------------------------------- small readers
def read_json(path):
    """The value in a JSON file, None when it is missing, too large or not JSON."""
    try:
        if os.path.getsize(path) > READ_LIMIT:
            return None
        with open(path, "rb") as stream:
            return json.loads(stream.read().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return None


def _record(*parts):
    """A JSON file that should hold an object: that object, or None when the file is missing or
    holds anything else. An empty first part (no folder) finds nothing."""
    value = read_json(os.path.join(*parts)) if parts[0] else None
    return value if isinstance(value, dict) else None


def _json_lines(path):
    """The objects of a JSON lines file, oldest first (a line that is not one, or is still being
    written, is left out)."""
    found = []
    try:
        with open(path, "rb") as stream:
            lines = stream.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return found
    for line in lines:
        try:
            entry = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(entry, dict):
            found.append(entry)
    return found


def _text_file(path, limit):
    """(text, truncated, size) of a text file; ('', False, 0) when it is not there."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as stream:
            data = stream.read(limit)
    except (OSError, ValueError):
        return "", False, 0
    return data.decode("utf-8", errors="replace"), size > limit, size


def _object(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, list) else []


def _pick(source, keys):
    """{key: its value as text} for the keys of a mapping that may not be one."""
    return {key: _text(_object(source).get(key)) for key in keys}


def _number(value):
    """A number found in a JSON file, None for anything that cannot be used as one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:  # A whole number too large to be a count or a duration.
        return None


def _whole(value):
    """A whole number (0 included), None for anything else."""
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _text(value):
    return value if value is None or isinstance(value, str) else str(value)


def _names(folder):
    try:
        return sorted(os.listdir(folder))
    except (OSError, ValueError, TypeError):
        return []


def _folders(path, prefix=""):
    """Names of the folders in `path` that start with `prefix`, sorted."""
    names = (n for n in _names(path) if n.startswith(prefix))
    return [n for n in names if os.path.isdir(os.path.join(path, n))]


def _numbered(path, prefix):
    """The numbered folders the runner creates (solver-001, call-002, judge-001, attempt-1), in
    order. Anything else with the same prefix (a copy made in a file manager) is left out."""
    size = len(prefix)
    found = [name for name in _folders(path, prefix) if name[size:].isdecimal()]
    return sorted(found, key=lambda name: (int(name[size:]), name))


def _mtime(path):
    try:
        return os.stat(path).st_mtime
    except (OSError, ValueError):
        return None


def _iso(seconds):
    """A time as the runner writes it: 2026-10-07T09:12:03+02:00."""
    return datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds")


def _relative(path, base):
    return os.path.relpath(path, base).replace(os.sep, "/")


def _size(path):
    try:
        return os.lstat(path).st_size
    except OSError:
        return 0


def _tree_size(folder):
    """The size in bytes of the files below a folder."""
    walk = os.walk(folder)
    return sum(_size(os.path.join(current, name)) for current, _, names in walk for name in names)


def _encoded(identifier):
    """An item id as the runner puts it in a folder name: URL quoting with - and _ kept, "." as
    %2E, a name over 100 characters shortened with a hash (the names v1 gave problem folders)."""
    name = quote(identifier, safe="-_").replace(".", "%2E")
    if len(name) > 100:
        name = name[:60] + "-" + hashlib.sha256(identifier.encode()).hexdigest()[:32]
    return name


def problem_folder(identifier):
    """The folder of a problem: problem_<encoded id>."""
    return "problem_" + _encoded(identifier)


def _item_folder(prefix, item, position):
    """The folder of one for_each item (`prefix` is the step's `as`): <prefix>_<encoded id> for an
    item with an id, else <prefix>_<NNN>, its position counted from 1."""
    if isinstance(item, dict) and item.get("id") is not None:
        return prefix + "_" + _encoded(str(item["id"]))
    return "%s_%03d" % (prefix, position)


# ---------------------------------------------------------------------------------------- locks
def lock_holder(folder, name=LOCK_FILE):
    """The process id, as text, written in <folder>/<name>: the run.py that holds the folder's lock
    writes its pid there, then the time. None when there is none. The file stays after the run.py
    ends, so the pid is only a hint: lock_held says whether anyone holds the lock now."""
    try:
        with open(os.path.join(str(folder), name), "rb") as stream:
            words = stream.read(64).decode("ascii", "replace").split()
    except (OSError, ValueError, TypeError):
        return None
    text = words[0] if words else ""
    return str(int(text)) if text.isdecimal() and 0 < int(text) < 2**31 else None


def lock_time(folder, name=LOCK_FILE):
    """(text, epoch seconds) of when the run.py that last took <folder>/<name> started: the second
    line engine.lock writes there. The file stays after a pause, so this is the latest start.
    (None, None) when there is no such file or its time cannot be read."""
    try:
        with open(os.path.join(str(folder), name), "rb") as stream:
            words = stream.read(256).decode("utf-8", "replace").split()
    except (OSError, ValueError, TypeError):
        return None, None
    seconds = _seconds(words[1]) if len(words) > 1 else None
    return (words[1], seconds) if seconds is not None else (None, None)


def lock_held(path):
    """Whether a process holds an flock on this file now: asked by trying a lock without waiting
    and letting go of it at once, but with a shared lock, so that two UIs looking at once never
    take each other for the holder. A file that is not there is not held, and nothing is ever
    created or changed. Without flock (Windows) the pid inside the file tells, and a file another
    process has locked cannot be read at all."""
    path = str(path)
    if os.name == "nt":
        try:
            with open(path, "rb") as stream:
                text = stream.read(64).decode("ascii", "replace").strip()
        except PermissionError:
            return True
        except (OSError, ValueError):
            return False
        import jobs

        return text.isdecimal() and jobs.alive(int(text))
    import fcntl

    descriptor = None
    for mode in (os.O_RDWR, os.O_RDONLY):  # flock needs neither, but some file systems do
        try:
            descriptor = os.open(path, mode)
            break
        except FileNotFoundError:
            return False
        except (OSError, ValueError):
            continue
    if descriptor is None:
        return False
    try:
        fcntl.flock(descriptor, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(descriptor)  # Also lets go of the lock this call took.
    return False


# --------------------------------------------------------------------------------- the run (state)
def _is_old_run(folder):
    """A folder that holds a run of the old format: a run.json without "version": 2 and no
    now.json (the runner cannot continue it; the import copies it into a new records folder)."""
    run = _record(folder, RUN)
    if run is None or run.get("version") == 2:
        return False
    return not os.path.isfile(os.path.join(folder, NOW))


def _old_run_next_to(records):
    """{folder, after_round, rounds} of the first run of the old format in the folder that holds
    `records`, None when there is none. A run of the old format that a run beside it was imported
    from does not count: its import is done. The numbers come from its paused.json (after_round,
    iterations), None where it has none."""
    parent = os.path.dirname(records.rstrip("/\\"))
    for name in _folders(parent):
        folder = os.path.join(parent, name)
        if os.path.abspath(folder) == os.path.abspath(records) or not _is_old_run(folder):
            continue
        if _imported_as(folder) is None:
            paused = _record(folder, OLD_PAUSED) or {}
            return {
                "folder": folder,
                "after_round": _whole(paused.get("after_round")),
                "rounds": _whole(paused.get("iterations")),
            }
    return None


def _imported_as(folder):
    """The name of the run of this version beside a run of the old format that was imported from
    it (runner/import_v1_run.py writes imported.from_run into the copy's run.json), None when no
    run beside it was."""
    folder = str(folder)
    parent = os.path.dirname(folder.rstrip("/\\"))
    for name in _folders(parent):
        other = os.path.join(parent, name)
        if not os.path.isfile(os.path.join(other, NOW)):
            continue
        source = _object(_object(_record(other, RUN)).get("imported")).get("from_run")
        if isinstance(source, str) and source and _same(source, folder):
            return name
    return None


def _after_round(now):
    """The last round that is over. A paused flow says so in now.json (after_round); a finished
    one is over in its last round, a running one in the round before the one at work."""
    now = _object(now)
    found, number = _whole(now.get("after_round")), _whole(now.get("round"))
    if found is not None or number is None:
        return found
    if now.get("state") == "finished":
        return number
    return max(number - 1, 0) if now.get("state") == "running" else None


def _handover(records):
    """{round, in_round, folder, ranking} of the newest finished `choose` step, None when there
    is none: the harness chosen to hand over (round), the round the step ran in (in_round), the
    step's folder and every candidate's figures, best first. Found by the kind in its marker. A
    flow without a choose step that hands over the last round's program by a copy (the code
    search's handover step) has instead that copy's, with copied: true and no ranking
    (_copied_handover)."""
    rounds = os.path.join(records, "rounds")
    for number in sorted((n for n in _folders(rounds) if n.isdecimal()), key=int, reverse=True):
        found = []
        for name in _names(os.path.join(rounds, number)):
            marker = _record(rounds, number, name) if name.endswith(".json") else None
            if marker and marker.get("kind") == "choose" and marker.get("status") == "done":
                found.append((_whole(marker.get("visit")) or 0, name, marker))
        if found:
            _, name, marker = max(found, key=lambda item: item[:2])  # the latest visit
            outputs = _object(marker.get("outputs"))
            # The folder here: the marker holds the path it was made at, which a copy keeps.
            copy = (
                os.path.join(rounds, number, name[: -len(".json")])
                if outputs.get("folder")
                else None
            )
            return {
                "round": _whole(outputs.get("round")),
                "in_round": int(number),
                "folder": copy,
                "ranking": _list(outputs.get("ranking")),
            }
    return _copied_handover(rounds)


def _copied_handover(rounds):
    """The newest finished copy step named HANDOVER that copied a round's folder of this run
    (rounds/NN/<step>): {round (that round), in_round, folder (the copy), ranking: [], copied:
    true}; None when there is none."""
    for number in sorted((n for n in _folders(rounds) if n.isdecimal()), key=int, reverse=True):
        marker = _record(rounds, number, HANDOVER + ".json")
        if not marker or marker.get("kind") != "copy" or marker.get("status") != "done":
            continue
        source = str(_object(marker.get("outputs")).get("from") or "").replace("\\", "/")
        parent = os.path.basename(os.path.dirname(source.rstrip("/")))
        if not parent.isdecimal():
            continue
        return {
            "round": int(parent),
            "in_round": int(number),
            "folder": os.path.join(rounds, number, HANDOVER),
            "ranking": [],
            "copied": True,
        }
    return None


def pause_note(entry):
    """Whether a row of warnings.jsonl is a note about a pause (see PAUSE_NOTE), not a warning."""
    return entry.get("source") == "step" and bool(PAUSE_NOTE.match(str(entry.get("text") or "")))


def replaced_try(entry):
    """Whether a row of warnings.jsonl is about a try of a harness run that a later try replaced:
    its `where` is that try's folder (<item>/solver-NNN, or a path in it), and the next try's folder
    (solver-NNN+1, as the runner numbers them) is next to it: the runner started the item again (a
    failed model request, a paused try that could not go on). Such a row no longer applies to its
    item. A replaced try stays replaced: those found are kept (_replaced), the others looked at again."""
    where = entry.get("where")
    if not isinstance(where, str) or not os.path.isabs(where):
        return False
    if where in _replaced:
        return True
    parts = os.path.normpath(where).split(os.sep)
    prefix = SOLVER + "-"
    for index in range(len(parts) - 1, 0, -1):
        digits = parts[index][len(prefix):] if parts[index].startswith(prefix) else ""
        if digits.isdecimal():
            following = f"{prefix}{int(digits) + 1:0{len(digits)}d}"
            if os.path.isdir(os.path.join(os.sep.join(parts[:index]) or os.sep, following)):
                _replaced.add(where)
                return True
            return False
    return False


def _grouped(entries):
    """Rows that say the same (source, where, text) as one: the newest row of each group with
    `count` (its rows), `first` and `last` (their times), newest group first."""
    groups = {}
    for position, entry in enumerate(entries):
        key = (_text(entry.get("source")), _text(entry.get("where")), _text(entry.get("text")))
        group = groups.setdefault(key, {"count": 0, "first": entry.get("at")})
        group.update(entry=entry, count=group["count"] + 1, last=entry.get("at"), at=position)
    ordered = sorted(groups.values(), key=lambda group: group["at"], reverse=True)
    return [
        dict(group["entry"], count=group["count"], first=group["first"], last=group["last"])
        for group in ordered
    ]


def warnings_state(records, entries):
    """The `warnings` of a run: which rows of warnings.jsonl still apply, grouped.

    A row still applies when it is about the flow, a step, a call or an import (and is no pause
    note), or when it is a note about the workflow file that the latest start recorded (its time
    is at or after the second line of <records>/.lock; without a readable .lock every such row
    applies). A row about a try that a later try replaced (replaced_try) no longer applies.
    {count: groups that apply, total: rows in the file, since: the latest start (as .lock says
    it), newest: the groups that apply (at most 50, newest first), earlier: {count (rows), newest}
    of the file notes of earlier starts, notes: {count (rows), newest} of the pause notes,
    replaced: {count (rows), newest} of the rows about replaced tries}.
    Every group carries count, first and last (see _grouped)."""
    since, moment = lock_time(records)
    current, earlier, notes, replaced = [], [], [], []
    for entry in entries:
        seconds = _seconds(entry.get("at"))
        if pause_note(entry):
            notes.append(entry)
        elif replaced_try(entry):
            replaced.append(entry)
        elif (
            moment is not None
            and entry.get("source") in STARTED_SOURCES
            and seconds is not None
            and seconds < moment
        ):
            earlier.append(entry)
        else:
            current.append(entry)
    groups = _grouped(current)
    return {
        "count": len(groups),
        "total": len(entries),
        "since": since,
        "newest": groups[:WARNINGS_SHOWN],
        "earlier": {"count": len(earlier), "newest": _grouped(earlier)[:WARNINGS_SHOWN]},
        "notes": {"count": len(notes), "newest": _grouped(notes)[:WARNINGS_SHOWN]},
        "replaced": {"count": len(replaced), "newest": _grouped(replaced)[:WARNINGS_SHOWN]},
    }


def run_state(records):
    """The `run` of /api/state, from the records folder of the search:
    {exists, format, folder, flow, now, after_round, rounds, handover, warnings, pausing,
    pause_after, cancelled, old_format_next_to_it, lock_pid}.

    exists is true for a run of this version (a now.json), format is 2 for it, 1 for a run of the
    old format (then exists is false and after_round comes from its paused.json), None for an empty
    or missing folder. now is now.json; rounds the run index's list of rounds; warnings the rows of
    warnings.jsonl that still apply, grouped (see warnings_state); pausing and pause_after the
    files of those names; cancelled the marker Cancel wrote (cancelled.json), None when the run was
    not cancelled; lock_pid the pid (as text) of the run.py that holds the folder's lock now, else
    None."""
    records = str(records or "")
    mine = bool(records) and os.path.isfile(os.path.join(records, NOW))
    old = bool(records) and not mine and _is_old_run(records)
    now, run = _record(records, NOW), _record(records, RUN)
    index = _object(_record(records, "rounds", "index.json"))
    entries = _json_lines(os.path.join(records, WARNINGS)) if mine else []
    held = bool(records) and lock_held(os.path.join(records, LOCK_FILE))
    state = {
        "exists": mine,
        "format": 2 if mine else (1 if old else None),
        "folder": records,
        "flow": (run or now or {}).get("flow"),
        "now": now,
        "after_round": _after_round(now),
        "rounds": [entry for entry in _list(index.get("rounds")) if isinstance(entry, dict)],
        "handover": _handover(records) if mine else None,
        "warnings": warnings_state(records, entries),
        "pausing": _record(records, PAUSING),
        "pause_after": _record(records, PAUSE_AFTER),
        "cancelled": cancelled(records),
        "old_format_next_to_it": None if mine or old or not records else _old_run_next_to(records),
        "lock_pid": lock_holder(records) if held else None,
    }
    if old:
        state["after_round"] = _whole(_object(_record(records, OLD_PAUSED)).get("after_round"))
    return state


def step_folder(records, now):
    """The folder of the step that now.json names in its round, where its calls are: rounds/NN/<step>
    (<step>-N for a later visit in the round; under private/ for a private step), the newest visit
    that holds a call-NNN; None when no such folder holds one (a for_each step keeps its calls in
    its items' folders)."""
    now, records = _object(now), str(records or "")
    number, step = _whole(now.get("round")), now.get("step")
    if not records or number is None or not isinstance(step, str) or not step:
        return None
    found = []
    for base in (os.path.join(records, "rounds", "%02d" % number),
                 os.path.join(records, "private", "rounds", "%02d" % number)):  # fmt: skip
        for name in _folders(base, step):
            visit = 1 if name == step else name[len(step) + 1 :]
            if name != step and not (name[len(step)] == "-" and visit.isdecimal()):
                continue
            if _numbered(os.path.join(base, name), "call-"):
                found.append((int(visit), os.path.join(base, name)))
    return max(found)[1] if found else None


def run_index(records):
    """{run id: {dir, flow, format}} for the run.json of a records folder, {} when there is none:
    the ledger keys its price books by the run's id."""
    run = _record(str(records or ""), RUN)
    if run is None or not isinstance(run.get("id"), str) or not run["id"]:
        return {}
    version = 2 if run.get("version") == 2 else 1
    return {run["id"]: {"dir": str(records), "flow": _text(run.get("flow")), "format": version}}


# ---------------------------------------------------------------------- the runs folder (History)
# A run is one search, in a records folder of its own; its name is the folder's name. The runs
# folder is the folder that holds folders.run (the current run). Cancel leaves a run where it is,
# with a cancelled.json; only Delete (server.py) moves a run out of the runs folder.
def is_run(folder):
    """Whether a folder holds a run: a now.json (a run of this version) or a run of the old format.
    Anything else (an empty folder, the research flow's sessions, a log file) is not one."""
    folder = str(folder or "")
    return bool(folder) and (os.path.isfile(os.path.join(folder, NOW)) or _is_old_run(folder))


def cancelled(records):
    """The marker Cancel wrote into a run's folder (cancelled.json): {at, by, after_round, state};
    None when the run was not cancelled."""
    return _record(str(records or ""), CANCELLED)


def _same(first, second):
    """Whether two paths are one folder on disk, however each is spelled."""
    try:
        return os.path.samefile(str(first), str(second))
    except (OSError, ValueError):
        return os.path.abspath(str(first)) == os.path.abspath(str(second))


def _listed(parent, name, skip=()):
    """Whether the entry `name` of the runs folder `parent` is one of its runs: a folder (not a
    link) that holds a run and is none of `skip` (the research flow's records folder)."""
    folder = os.path.join(parent, name)
    if os.path.islink(folder) or not os.path.isdir(folder) or not is_run(folder):
        return False
    return not any(other and _same(folder, other) for other in skip)


def run_folder(parent, name, skip=()):
    """The folder of the run `name` of the runs folder `parent`, None when `name` is not one of its
    runs (see runs). Only a name that the folder itself lists counts, never a path, so nothing
    outside the runs folder can be reached this way."""
    parent, name = str(parent or ""), str(name or "")
    if not parent or not name or name not in _names(parent) or not _listed(parent, name, skip):
        return None
    return os.path.join(parent, name)


def runs(parent, current="", skip=()):
    """/api/runs' list: every run of the runs folder `parent`, as run_entry shows it, newest first:
    by when it was created, then by name (both from the end; a run whose creation is unknown comes
    last). `current` is the folder that folders.run names; `skip` holds the folders that are never
    runs of it (the research flow's records)."""
    parent = str(parent or "")
    found = []
    for name in _folders(parent):
        if _listed(parent, name, skip):
            folder = os.path.join(parent, name)
            found.append(run_entry(folder, bool(current) and _same(folder, current)))

    def newest(entry):
        seconds = _seconds(entry["created"])
        return (seconds is not None, seconds or 0, entry["name"])

    return sorted(found, key=newest, reverse=True)


def run_entry(folder, current=False):
    """One run as the History page shows it:
    {name, folder, current, format, state, now, cancelled, created, last, after_round, rounds,
    lock_pid, workflow}.

    format is 2 for a run of this version (a now.json), 1 for a run of the old format; state is one
    word (see _state_word); now is now.json (None for the old format); cancelled the marker Cancel
    wrote, else None. created is run.json's "created", else when the folder was made; last the
    newest change of now.json, the run index, paused.json or rounds.json. after_round is the last
    round that is over; rounds the figures of each round that has them ({round} and FIGURES).
    lock_pid is the pid (as text) of the run.py that holds the folder's lock now, else None;
    workflow the workflow file that run.json names, else None."""
    folder = str(folder)
    mine = os.path.isfile(os.path.join(folder, NOW))
    now = _record(folder, NOW) if mine else None
    run = _object(_record(folder, RUN))
    marker = cancelled(folder)
    held = lock_held(os.path.join(folder, LOCK_FILE))
    if mine:
        after, rounds = _after_round(now), _index_rounds(folder)
    else:
        after = _whole(_object(_record(folder, OLD_PAUSED)).get("after_round"))
        rounds = _old_rounds(folder)
    workflow = run.get("workflow")
    return {
        "name": os.path.basename(os.path.normpath(folder)),
        "folder": folder,
        "current": bool(current),
        "format": 2 if mine else 1,
        "state": _state_word(now, mine, marker, held),
        "now": now,
        "cancelled": marker,
        "created": _created(folder, run),
        "last": _last_change(folder),
        "after_round": after,
        "rounds": rounds,
        "lock_pid": lock_holder(folder) if held else None,
        "workflow": workflow if isinstance(workflow, str) else None,
    }


def _state_word(now, mine, marker, held):
    """running (a run.py holds the folder's lock), cancelled (Cancel wrote its marker), old (a run
    of the old format), finished, blocked or interrupted (paused for that reason), paused (as
    planned, or for a reason the runner does not name) or stopped (now.json says running, but no
    run.py holds the lock: its process was killed)."""
    if held:
        return "running"
    if marker is not None:
        return "cancelled"
    if not mine:
        return "old"
    now = _object(now)
    if now.get("state") == "finished":
        return "finished"
    if now.get("state") == "running":
        return "stopped"
    if now.get("state") == "paused" and now.get("reason") in ("blocked", "interrupted"):
        return now["reason"]
    return "paused"


def _created(folder, run):
    """When a run was made: run.json's "created", else when its folder was made (its birth time
    where the file system keeps one, else its last change); None when neither can be read."""
    created = run.get("created")
    if isinstance(created, str) and created:
        return created
    try:
        info = os.stat(folder)
    except (OSError, ValueError):
        return None
    return _iso(getattr(info, "st_birthtime", None) or info.st_mtime)


def _last_change(folder):
    """The last activity of a run: the newest change of its now.json, run index, paused.json or
    rounds.json (the folder's own when it holds none of them); None when nothing can be read."""
    names = ((NOW,), ("rounds", "index.json"), (OLD_PAUSED,), (OLD_ROUNDS,))
    found = [_mtime(os.path.join(folder, *parts)) for parts in names]
    found = [seconds for seconds in found if seconds is not None]
    if not found:
        found = [seconds for seconds in (_mtime(folder),) if seconds is not None]
    return _iso(max(found)) if found else None


def _seconds(text):
    """The moment an ISO time names (2026-10-07T09:12:03+02:00; Z for UTC; a time without an offset
    is local time), in seconds since the epoch. None for anything else."""
    if not isinstance(text, str) or not text.strip():
        return None
    text = text.strip()
    if text[-1:] in ("Z", "z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text).timestamp()
    except (ValueError, OverflowError, OSError):
        return None


def _index_rounds(folder):
    """The figures of each round of a run of this version that has them: the summary of the round's
    evaluation in the run index (in a workflow that names that step otherwise, the first summary of
    the round, as the Overview takes it), and `seed`: whether the round copied the seed (its
    use_seed step ran), which the page names as the base of a program's speedups."""
    rows = []
    for entry in _list(_object(_record(folder, "rounds", "index.json")).get("rounds")):
        summary = _object(_object(entry).get("summary"))
        figures = summary.get(EVALUATION)
        if not isinstance(figures, dict):
            figures = next((value for value in summary.values() if isinstance(value, dict)), None)
        if figures:
            row = _round_figures(_object(entry).get("round"), figures)
            row["seed"] = USE_SEED in _object(_object(entry).get("steps"))
            rows.append(row)
    return rows


def _old_rounds(folder):
    """The same of a run of the old format: rounds.json, one entry per round (its "iteration"), with
    the figures of the harness that round evaluated (challenger_scores)."""
    rows = []
    for entry in _list(read_json(os.path.join(folder, OLD_ROUNDS))):
        figures = _object(entry).get("challenger_scores")
        if isinstance(figures, dict) and figures:
            rows.append(_round_figures(_object(entry).get("iteration"), figures))
    return rows


def _round_figures(number, figures):
    """{round, problems, solved, ...}: each of FIGURES as a number, None where it is missing."""
    row = {"round": _whole(number)}
    for key in FIGURES:
        row[key] = _number(figures.get(key))
    return row


def where_it_stands(records):
    """{after_round, state} of a run, for the marker Cancel writes: the last round that is over,
    and now.json's state and reason in a few words ("paused (interrupted)", "finished"); for a
    run of the old format, the round its paused.json names and "old format"."""
    records = str(records or "")
    if not records or not os.path.isfile(os.path.join(records, NOW)):
        paused = _object(_record(records, OLD_PAUSED))
        return {"after_round": _whole(paused.get("after_round")), "state": "old format"}
    now = _object(_record(records, NOW))
    words = _text(now.get("state")) or "unknown"
    if now.get("reason"):
        words += " (%s)" % _text(now.get("reason"))
    return {"after_round": _after_round(now), "state": words}


def run_view(folder, label):
    """/api/runs/view: {format, markdown} of one run. For a run of this version the markdown is its
    run index as the runner wrote it (rounds/index.md; '' while there is none), for a run of the old
    format a short text made from its rounds.json and paused.json. `label` names the folder."""
    folder = str(folder)
    if os.path.isfile(os.path.join(folder, NOW)):
        text, cut, size = _text_file(os.path.join(folder, "rounds", "index.md"), TEXT_LIMIT)
        if cut:
            text += "\n\n(index.md has %d bytes; the first %d are shown.)\n" % (size, TEXT_LIMIT)
        return {"format": 2, "markdown": text}
    return {"format": 1, "markdown": _old_run_text(folder, label)}


def _old_run_text(folder, label):
    """A run of the old format in a few lines of Markdown: where it paused, its rounds' figures,
    and the run beside it that was imported from it, if there is one."""
    imported = _imported_as(folder)
    if imported:
        how = "It was imported as **%s**: `runner/import_v1_run.py` copied it into that run of " % imported
        how += "this version."
    else:
        how = "`runner/import_v1_run.py` copies it into a records folder of this version."
    lines = ["# A run of the old format: %s" % label, "", "run.py cannot continue it. " + how]
    paused = _record(folder, OLD_PAUSED)
    if paused is not None:
        after, planned = _whole(paused.get("after_round")), _whole(paused.get("iterations"))
        words = "Paused after round %s" % ("?" if after is None else after)
        if planned is not None:
            words += " of %d" % planned
        if paused.get("reason"):
            words += " (%s)" % _text(paused["reason"])
        if paused.get("at"):
            words += ", %s" % _text(paused["at"])
        lines += ["", words + "."]
    lines += ["", "## Rounds"]
    keys = ("round", "problems", "solved", "pass", "reject", "limit_exceeded")
    rows = _old_rounds(folder)
    if rows:
        lines.append("| " + " | ".join(keys) + " |")
        lines.append("|" + "---|" * len(keys))
        for row in rows:
            cells = ("-" if row[key] is None else str(row[key]) for key in keys)
            lines.append("| " + " | ".join(cells) + " |")
    else:
        lines.append("rounds.json lists no round.")
    return "\n".join(lines) + "\n"


# -------------------------------------------------------------------------------- the rounds view
def rounds_view(records, loops=(), programs=None):
    """/api/rounds: rounds/index.json as the runner wrote it, plus "exists" and "live".

    The index holds the rounds, the problems x rounds tables and the other steps' figures; it is
    written after every step of the flow, so it lags behind the problems being worked on. "live"
    is None, or {round, step, folder, items} for the round at work: one cell per item of its
    for_each step, {state, folder, ...} (see _item_cell). `loops` is [(step name, "as" name)] of
    the flow's for_each steps; none given, the index's tables name them. `programs` is {for_each
    step: {inner step: profiled}} of the inner steps that run a program (kind run_program; profiled
    when the step's `profile` is true), from the workflow file; without it a program's run is told
    by its files (_program_try). A cell of a table carries
    "warnings" (a count) when the item's records hold warnings. A cell, of a table or live, carries
    "base" when its item is one run of a problem with another id (see _item_problems). records and
    rounds_folder are the folder read, whatever the index says (a copied run keeps the old paths in
    its files).

    Without an index (nothing has finished yet) the answer is built from what exists: no rounds.
    exists is false only when the folder holds neither an index nor a now.json."""
    records = str(records or "")
    index = _record(records, "rounds", "index.json")
    now = _record(records, NOW)
    view = dict(index) if index else {}
    view.setdefault("flow", (_record(records, RUN) or now or {}).get("flow"))
    view.update(records=records, rounds_folder=os.path.join(records, "rounds") if records else "")
    for key, empty in (("rounds", []), ("tables", {}), ("other", {})):
        if not isinstance(view.get(key), type(empty)):
            view[key] = empty
    view["exists"] = bool(index) or now is not None
    warned = _warning_counts(records) if view["exists"] else {}
    view["tables"] = _shown_tables(view["tables"], warned, view["rounds_folder"])
    if not loops:
        tables = view["tables"]
        loops = [(step, _object(tables[step]).get("as") or "item") for step in tables]
    held = bool(records) and lock_held(os.path.join(records, LOCK_FILE))
    view["live"] = _live(records, now, loops, held, warned, _object(programs))
    return view


def _warning_counts(records):
    """{(round, item id): how many warnings} for the warnings that name an item. A note about a
    pause (pause_note) is no warning, and a warning about a try that a later try replaced
    (replaced_try) no longer applies: neither marks a cell."""
    counts = {}
    for entry in _json_lines(os.path.join(records, WARNINGS)):
        if pause_note(entry) or replaced_try(entry):
            continue
        if entry.get("item") is not None and _whole(entry.get("round")) is not None:
            key = (entry["round"], str(entry["item"]))
            counts[key] = counts.get(key, 0) + 1
    return counts


def _shown_tables(tables, warned, rounds_folder):
    """The index's tables with "warnings" added to the cells whose item has warnings, and "base" to
    the cells whose item is a run of a problem with another id. The index has no base: it is read
    from the items.json next to the cell's folder (rounds/NN/<step>/), once per folder. A finished
    cell also gets what its item's marker says and the index's columns leave out (_figures: its
    time, its cost in dollars, its restarts), for the Rounds view's time and cost."""
    found, problems = {}, {}
    for step, table in tables.items():
        items = {}
        for item_id, cells in _object(_object(table).get("items")).items():
            items[item_id] = {}
            for number, cell in _object(cells).items():
                count = warned.get((int(number) if number.isdecimal() else None, str(item_id)), 0)
                shown = dict(cell, warnings=count) if count and isinstance(cell, dict) else cell
                place = _object(cell).get("folder")
                if isinstance(place, str) and rounds_folder:
                    parent = os.path.dirname(place)
                    if parent not in problems:
                        problems[parent] = _item_problems(rounds_folder, parent)
                    if str(item_id) in problems[parent]:
                        shown = dict(shown, base=problems[parent][str(item_id)])
                    if not shown.get("state"):
                        added = {key: value for key, value in _marker_figures(rounds_folder, place).items()
                                 if value is not None and key not in shown}
                        shown = dict(shown, **added) if added else shown
                items[item_id][number] = shown
        found[step] = dict(_object(table), items=items)
    return found


def _marker_figures(rounds_folder, place):
    """What the marker of a finished item says (_figures), its folder `place` relative to rounds/;
    {} for a marker that is missing, not done, or outside rounds/. A marker does not change once
    its item is done: each one is read again only when its time or size changes."""
    parts = place.replace("\\", "/").split("/")
    if not place or os.path.isabs(place) or ".." in parts:
        return {}
    path = os.path.join(rounds_folder, *parts) + ".json"
    try:
        info = os.stat(path)
    except OSError:
        return {}
    stamp = (info.st_mtime_ns, info.st_size)
    with _markers_lock:
        kept = _markers.get(path)
    if kept and kept[0] == stamp:
        return kept[1]
    marker = _record(path)
    figures = _figures(marker.get("outputs")) if marker and marker.get("status") == "done" else {}
    with _markers_lock:
        _markers[path] = (stamp, figures)
    return figures


def _item_problems(rounds_folder, step_folder):
    """{item id: base} of a for_each's items.json (`step_folder` is relative to rounds/), for the
    items that are runs of a problem with another id: repeat() gives each copy of a problem the id
    <id>-<tag><n> and base, the problem's id (workflow.v3.yaml runs every problem k times). {} for
    an item list without such items, a missing file, or a folder outside rounds/."""
    parts = step_folder.replace("\\", "/").split("/")
    if not step_folder or os.path.isabs(step_folder) or ".." in parts:
        return {}
    found = {}
    for item in _list(read_json(os.path.join(rounds_folder, *parts, "items.json"))):
        if _base_of(item) is not None:
            found[str(item["id"])] = _base_of(item)
    return found


def _base_of(item):
    """The problem an item of items.json is a run of, when that is not its own id: its base (see
    _item_problems). None otherwise."""
    if not isinstance(item, dict) or "id" not in item or item.get("base") is None:
        return None
    return str(item["base"]) if str(item["base"]) != str(item["id"]) else None


def _live(records, now, loops, held, warned, programs=None):
    """The cells of the round at work: for the for_each step that has an items.json but no marker
    yet, in the round now.json names (a flow that runs, or one paused in the middle of it).
    `programs`: see rounds_view."""
    if not isinstance(now, dict) or now.get("state") not in ("running", "paused"):
        return None
    number = _whole(now.get("round"))
    if number is None:
        return None
    folder = os.path.join(records, "rounds", "%02d" % number)
    # With several loops in a round, the step now.json names is the one at work.
    for step, as_name in sorted(loops, key=lambda loop: loop[0] != now.get("step")):
        items = read_json(os.path.join(folder, step, "items.json"))
        finished = _object(_record(folder, step + ".json")).get("status") == "done"
        if not isinstance(items, list) or not items or finished:
            continue
        cells, taken = {}, set()
        for position, item in enumerate(items, 1):
            name = _item_folder(as_name or "item", item, position)
            has_id = isinstance(item, dict) and "id" in item
            item_id = str(item["id"]) if has_id else "%03d" % position
            if name.lower() in taken:  # The runner leaves out an item whose folder name is taken.
                continue
            taken.add(name.lower())
            try:
                count = warned.get((number, item_id), 0)
                cells[item_id] = _item_cell(records, os.path.join(folder, step), name, held, count,
                                            _object(_object(programs).get(step)))
            except Exception as error:  # noqa: BLE001 -- one odd item must not blank the page.
                cells[item_id] = {"state": "unreadable", "folder": None, "error": str(error)[:300]}
            if _base_of(item) is not None:
                cells[item_id]["base"] = _base_of(item)
        return {"round": number, "step": step, "folder": "%02d/%s" % (number, step), "items": cells}
    return None


def _item_cell(records, step_folder, name, held, warnings, programs=None):
    """One item of the for_each step at work, from its folder and its markers:
      scored       its marker says it is done: category, score, tokens_weighted, seconds, calls
                   (a program's run: seconds and speedup, see _figures)
      queued       listed in items.json, no folder yet
      starting     a folder, no harness run yet
      solving      a harness run (solver-NNN) whose state.json says running: calls, started,
                   active_seconds, activity
      judging      the harness returned; the judge, or the scoring, has not finished
      running      a program's timed run is at work (see _program_run)
      profiling    a program's profiled run is at work
      checking     a program's run ended: the checker, or the item's last steps, at work
      paused       the harness run saved itself for a pause: Continue resumes that very run
      waiting      such a run while a run.py holds the lock again: it waits to be resumed (with
                   runner.adaptive_parallel, until the step allows one more run)
      interrupted  it was working, but no run.py holds the lock now (or it was cancelled)
      failed       failed.json: the item could not finish (error says why); Continue tries again
    folder is relative to rounds/ (None for a queued item). An item whose inner steps run a
    program (`programs`: {inner step: profiled}, see rounds_view) carries program: true."""
    folder = os.path.join(step_folder, name)
    relative = _relative(folder, os.path.join(records, "rounds"))
    marker = _record(step_folder, name + ".json")
    if marker is not None and marker.get("status") == "done":
        figures = _figures(marker.get("outputs"))
        return dict(figures, state="scored", folder=relative, warnings=warnings)
    if not os.path.isdir(folder):
        return {"state": "queued", "folder": None}
    cell = {"state": "starting", "folder": relative, "warnings": warnings}
    failure = _record(folder, "failed.json")
    if failure is not None:
        return dict(cell, state="failed", error=_text(failure.get("error")))
    tries = _numbered(folder, SOLVER + "-")
    programs = _object(programs) or _program_steps(folder)
    if programs:
        cell.update(_program_run(folder, programs))
    elif tries:
        cell.update(_harness_run(os.path.join(folder, tries[-1]), folder, records, held))
    at_work = ("starting", "solving", "judging", "running", "profiling", "checking")
    if not held and cell["state"] in at_work:
        cell["state"] = "interrupted"
    elif held and cell["state"] == "paused":
        cell["state"] = "waiting"  # The run goes on: this paused try resumes when it gets a slot.
    return cell


def _figures(outputs):
    """What a finished item's marker says: category and score (the inner step whose output has a
    category; a later one wins), its cost in dollars (cost_usd, where an output gives one), weighted
    tokens, seconds and calls (the step that ran the harness: its output has tokens), and the tries
    a failed model request stopped before it (restarts) with the time and weighted tokens they
    used (wasted_seconds, wasted_tokens: in no time, cost or cap of the run). A program's run (the
    code search: the output with its category also gives a speedup, None in round 1) has speedup,
    and its seconds are that output's (the time scored, its CPU time; the time limit for a run that
    is not correct); only such a run has the key speedup, and wall_seconds, the wall-clock time of
    its first run of a program (an output with cpu_seconds and cpus_exceeded: the timed run)."""
    found = dict.fromkeys(("category", "score", "cost_usd", "tokens_weighted", "seconds", "calls",
                           "restarts", "wasted_seconds", "wasted_tokens"))
    for output in _object(outputs).values():
        output = _object(output)
        if "category" in output:
            found["category"] = _text(output["category"])
            found["score"] = _number(output.get("score"))
            if "speedup" in output:
                found["speedup"] = _number(output["speedup"])
                if found["seconds"] is None:
                    found["seconds"] = _number(output.get("seconds"))
        if "cpu_seconds" in output and "cpus_exceeded" in output and "wall_seconds" not in found:
            found["wall_seconds"] = _number(output.get("seconds"))
        if "cost_usd" in output:
            found["cost_usd"] = _number(output["cost_usd"])
        if isinstance(output.get("tokens"), dict):
            found.update(
                tokens_weighted=_number(output["tokens"].get("weighted")),
                seconds=_number(output.get("seconds")),
                calls=_whole(output.get("calls")),
                restarts=_whole(output.get("restarts")),
                wasted_seconds=_number(output.get("wasted_seconds")),
                wasted_tokens=_number(output.get("wasted_tokens")),
            )
    return found


def _harness_run(latest, folder, records, held):
    """The state of an item from its newest harness run (solver-NNN), see _item_cell."""
    saved = attempt_state(latest)
    outcome = _record(latest, "result.json")
    found = {
        "calls": saved["calls"] if saved else len(_numbered(latest, "call-")),
        "started": (saved or {}).get("launched_at") or _mtime(os.path.join(latest, "launch.json")),
        "active_seconds": saved["active_seconds"] if saved else None,
        "activity": "",
    }
    if outcome is not None and stopped(outcome):
        found["state"] = "interrupted"  # Cancelled or stopped before it returned: it runs again.
    elif outcome is not None:
        found.update(state="judging", activity=_judging_words(folder, records, outcome))
    elif saved and saved["status"] == "paused":
        found["state"] = "paused"
    else:
        found.update(state="solving", activity=_solving_words(latest, held))
    return found


def _program_try(base):
    """Whether a try folder (solver-001) is a run of a program rather than a harness run: it holds
    none of a harness run's records (HARNESS_FILES) and a program run's files (PROGRAM_FILES), or a
    result.json in a program run's shape (it says whether the run was profiled, or that there was
    no built program to run). A program's timed run that is still at work has an empty folder:
    the workflow file says what its steps are (rounds_view's `programs`)."""
    if any(os.path.exists(os.path.join(base, name)) for name in HARNESS_FILES):
        return False
    if any(os.path.isfile(os.path.join(base, name)) for name in PROGRAM_FILES):
        return True
    result = _object(_record(base, "result.json"))
    return "profiled" in result or "exit_code" in result or (
        result.get("status") == "failed" and "built program" in str(result.get("error")))


def _program_steps(folder):
    """{inner step: profiled} of the program runs an item folder holds, told by their files
    (_program_try): the timed runs' steps first, then the profiled ones' (a profiled run follows
    the timed one it explains), each in the order the item ran them; {} for an item that holds
    none (a harness run's, or one that has not begun)."""
    found = []
    for name in _names(folder):
        step, _, number = name.rpartition("-")
        path = os.path.join(folder, name)
        if not (step.isidentifier() and number.isdecimal() and os.path.isdir(path)):
            continue
        if _program_try(path):
            result = _object(_record(path, "result.json"))
            profiled = result.get("profiled") is True or os.path.isfile(
                os.path.join(path, "profile.json"))
            found.append((profiled, _mtime(path) or 0.0, step))
    steps = {}
    for profiled, _, step in sorted(found):
        steps[step] = steps.get(step, False) or profiled
    return steps


def _program_run(folder, programs):
    """The state of an item whose inner steps run a program (`programs`: {inner step: profiled}, in
    their order), see _item_cell: running while its newest timed run has no result.json yet
    (checking once what it printed is saved: the checker reads its output then), profiling while
    a profiled one has none, else checking (its last steps, until its marker is written)."""
    found = {"program": True, "state": "starting", "activity": "", "calls": 0}
    for step, profiled in programs.items():
        tries = _numbered(folder, step + "-")
        if not tries:
            continue
        latest = os.path.join(folder, tries[-1])
        if _record(latest, "result.json") is not None:
            found.update(state="checking", activity="scoring")
        elif profiled:
            return dict(found, state="profiling", activity="profiled run")
        elif os.path.isfile(os.path.join(latest, "stdout.txt")):
            return dict(found, state="checking", activity="checking its output")
        else:
            return dict(found, state="running", activity="timed run")
    return found


def _judging_words(folder, records, outcome):
    """What an item does after its harness run returned: the newest try of a private ask step in
    its private folder (see _newest_try: the judge, or workflow.v3.yaml's grader after it), in a
    few words that name the step."""
    private = os.path.join(records, "private", _relative(folder, records))
    found = _newest_try(private)
    if found is None:
        if outcome.get("status") != "ok":
            return "scoring"  # No proof (and no draft being judged), so no judge.
        return "starting the " + JUDGE
    step, newest = found
    attempts = len(_numbered(newest, "call-")) or len(_numbered(newest, "attempt-"))
    # A call that resumed the step's session goes on with the attempt it was cut off in.
    clock = ledger.session_clock(newest) if attempts else None
    linked = _object((clock or {}).get("session"))
    if linked.get("attempt"):
        attempts = linked["attempt"]
    words = "%s attempt %d" % (step, attempts) if attempts else "starting the " + step
    return words + (" (resumed)" if linked.get("resumed") else "")


def _newest_try(private):
    """(step, folder) of the newest try in an item's private folder, or None: of the folders
    <step>-NNN that the runner makes there for each private ask step (judge-001, grader-001, ...),
    the latest of each step, and of those the one at work (no result.json, no error.json yet),
    else the one changed last."""
    latest = {}
    for name in _folders(private):
        step, _, number = name.rpartition("-")
        if step.isidentifier() and number.isdecimal():
            if step not in latest or int(number) > latest[step][0]:
                latest[step] = (int(number), os.path.join(private, name))

    def order(step):
        path = latest[step][1]
        ended = any(os.path.exists(os.path.join(path, end)) for end in ENDED)
        return (not ended, _mtime(path) or 0.0, step)

    if not latest:
        return None
    step = max(latest, key=order)
    return step, latest[step][1]


def _solving_words(latest, held):
    """What a harness run is doing: its newest call's goal turn, or the end of its event stream."""
    calls = _numbered(latest, "call-")
    if not calls:
        return ""
    newest = os.path.join(latest, calls[-1])
    failure = read_json(os.path.join(newest, "error.json"))
    if failure is not None and held and not stopped(failure):
        return "%s failed; waiting to try again" % calls[-1]  # runtime tries a failed call again.
    goal = _record(newest, "goal.json")
    if goal is not None and isinstance(goal.get("turns"), list):
        return "goal turn %d" % len(goal["turns"]) if goal["turns"] else "goal starting"
    return _doing(os.path.join(newest, "stdout.jsonl")) if held else ""


# ---------------------------------------------------------------------------- event streams
def _doing(path):
    """One line on what a running call does, from the end of its event stream ('' if unknown)."""
    try:
        with open(path, "rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(0, stream.tell() - 65536))
            tail = stream.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for line in reversed(tail):
        try:
            event = json.loads(line)
            found = _describe(event) if isinstance(event, dict) else ""
        except ODD_SHAPE:
            continue  # The cut first line of the tail, a line still being written, an odd event.
        if found:
            return found
    return ""


def _describe(event):
    """An event of a Claude Code or a Codex stream in a few words ('' when it says nothing)."""
    kind, item = event.get("type"), _object(event.get("item"))
    if kind == "assistant":
        for block in reversed(_object(event.get("message")).get("content") or []):
            if block.get("type") in ("tool_use", "server_tool_use"):
                use = _object(block.get("input"))
                hint = use.get("query") or use.get("file_path") or use.get("command") or ""
                return ("tool %s: %s" % (block.get("name"), str(hint)[:80])).rstrip(": ")
            if block.get("type") == "text":
                return "wrote a message"
    elif kind == "user":
        return "received a tool result"
    elif kind in ("result", "turn.completed"):
        return "finished"
    elif item.get("type") == "command_execution":
        return "shell: " + str(item.get("command") or "")[:90]
    elif item.get("type") in ("web_search", "web_search_call"):
        return "web search: " + str(item.get("query") or "")[:80]
    return ""


def _web_use(path):
    """(web searches, page fetches) an event stream records so far. A research session's stream
    only grows, so it is read once, each byte once: where the last look ended is kept, and a line
    still being written waits for the next look. A stream longer than STREAM_LIMIT is counted from
    its last STREAM_LIMIT bytes (the counts are then a lower bound)."""
    try:
        info = os.stat(path)
    except OSError:
        return 0, 0
    with _streams_lock:
        seen = _streams.get(path)
        if seen is None or seen["inode"] != info.st_ino or info.st_size < seen["offset"]:
            seen = {"inode": info.st_ino, "offset": 0, "ids": set(), "searches": 0, "fetches": 0}
        seen["offset"] = max(seen["offset"], info.st_size - STREAM_LIMIT)
        try:
            with open(path, "rb") as stream:
                stream.seek(seen["offset"])
                for line in stream:
                    if not line.endswith(b"\n"):
                        break
                    seen["offset"] += len(line)
                    if WEB_WORDS.search(line):
                        _count_web(line, seen)
        except OSError:
            pass
        _streams[path] = seen
        return seen["searches"], seen["fetches"]


def _count_web(line, seen):
    """Add the web searches and fetches of one event line (a Claude Code `assistant` event with
    tool_use blocks, or a Codex `item.completed` event with a web_search item) to `seen`; a tool
    call is counted once, by its id."""
    try:
        event = json.loads(line)
        if event.get("type") == "assistant":
            blocks = _object(event.get("message")).get("content") or []
        elif event.get("type") == "item.completed":
            blocks = [event.get("item")]
        else:
            return
        for block in blocks:
            key = block.get("id") if isinstance(block, dict) else None
            if not isinstance(block, dict) or (key is not None and key in seen["ids"]):
                continue
            seen["ids"].add(key)
            name = block.get("name") or block.get("type")
            if name in ("WebSearch", "web_search", "web_search_call"):
                seen["searches"] += 1
            elif name == "WebFetch":
                seen["fetches"] += 1
    except ODD_SHAPE:
        pass


# ---------------------------------------------------------------------------- research sessions
def _index_name(names):
    """The library's index among the names in papers/: index.md, else INDEX.md (the older
    library's), else None."""
    return next((name for name in ("index.md", "INDEX.md") if name in names), None)


def _papers(folder):
    """What the papers folder holds: {folder, items, bytes, names}: its entries but .gitkeep, the
    size of everything below it, and the first 12 names (index.md first)."""
    entries = [name for name in _names(folder) if name != ".gitkeep"]
    entries.sort(key=lambda name: (name.lower() != "index.md", name.lower()))
    size = _tree_size(folder)
    return {"folder": folder, "items": len(entries), "bytes": size, "names": entries[:12]}


def _paper_files(folder):
    """How many files the papers folder holds, at any depth, apart from its index and .gitkeep."""
    count = 0
    for current, _, names in os.walk(folder):
        top = os.path.abspath(current) == os.path.abspath(folder)
        count += sum(1 for n in names if n != ".gitkeep" and not (top and n.lower() == "index.md"))
    return count


def _table_rows(text):
    """How many data rows the first markdown table of a text has (the rows after its header and
    its |---|---| line)."""
    lines = text.splitlines()
    for start in range(len(lines) - 1):
        if lines[start].lstrip().startswith("|") and SEPARATOR.match(lines[start + 1]):
            rows = 0
            for line in lines[start + 2 :]:
                if not line.lstrip().startswith("|"):
                    break
                rows += 1
            return rows
    return 0


def _session_folders(base):
    """[(name, format)] of the research sessions in `base`, oldest first. A folder with a now.json
    is a session of this version (2); one with a request.json and no now.json is a session of the
    old format (1); other folders are not sessions."""
    found = []
    for name in _folders(base):
        if os.path.isfile(os.path.join(base, name, NOW)):
            found.append((name, 2))
        elif os.path.isfile(os.path.join(base, name, "request.json")):
            found.append((name, 1))
    return found


def _session_state(folder, now):
    """running, paused, finished (now.json), abandoned (a newer session replaced a paused one) or
    stopped (now.json says running, but no run.py holds the session's lock: it was killed)."""
    if os.path.isfile(os.path.join(folder, ABANDONED)):
        return "abandoned"
    state = now.get("state")
    if state == "running" and not lock_held(os.path.join(folder, LOCK_FILE)):
        return "stopped"
    return state if state in ("running", "paused", "finished") else "paused"


def _given(folder, now, calls):
    """(task, keep_top) of a session: what the researcher was given (inputs.json), else what its
    first call recorded, else the flow's variables (a finished session keeps them in now.json)."""
    step = os.path.join(folder, FIND_PAPERS)
    first = _record(step, calls[0], "request.json") if calls else None
    sources = [_record(step, "workspace", "inputs.json"), first, {"values": now.get("variables")}]
    found = []
    for key in ("task", "keep_top"):
        values = [_object(_object(source).get("values")).get(key) for source in sources]
        value = next((v for v in values if v is not None), None)
        found.append(value.get("text") if isinstance(value, dict) else value)
    return found


def _session(base, name, papers):
    """The research session `name` of `base` as /api/state shows it (SPEC_v2 6.2):
    {folder, format, state, started, ended, task, keep_top, model, call, reason, message,
    interruption, result, live, warnings, findings}. result is {index, sources, files} once it has
    finished, live {web_searches, fetches, files} while it runs; both None otherwise. warnings are
    the texts of its warnings.jsonl; findings only those about its step or its calls (what it found
    while it worked, such as background work that was lost): the notes about the workflow file that
    a session records when it starts are history once it has finished."""
    folder = os.path.join(base, name)
    now = _record(folder, NOW) or {}
    state = _session_state(folder, now)
    step = os.path.join(folder, FIND_PAPERS)
    calls = _numbered(step, "call-")
    task, keep_top = _given(folder, now, calls)
    request = _record(step, calls[-1], "request.json") if calls else None
    marker = _object(_record(folder, FIND_PAPERS + ".json")).get("outputs")
    model = _object(_object(request).get("model")).get("model") or _object(marker).get("model")
    warnings = _json_lines(os.path.join(folder, WARNINGS))
    abandoned = _record(folder, ABANDONED) or {}
    reason = message = ended = result = live = None
    if state == "paused":
        reason, message = now.get("reason"), now.get("message")
    if state in ("paused", "finished"):
        ended = now.get("at")
    elif state == "abandoned":
        ended = abandoned.get("at")
        by = abandoned.get("by") or "run.py"
        message = "Abandoned at %s by %s: a newer session replaced it." % (ended or "?", by)
    elif state == "stopped":
        ended = _iso(_mtime(os.path.join(folder, NOW)) or time.time())
        message = "The run.py of this session ended without pausing (now.json still says running)."
    if state == "finished":
        names = _names(papers)
        index = _index_name(names)
        text = _text_file(os.path.join(papers, index), TEXT_LIMIT)[0] if index else ""
        result = {"index": bool(index), "sources": _table_rows(text), "files": _paper_files(papers)}
    elif state == "running" and calls:
        searches, fetches = _web_use(os.path.join(step, calls[-1], "stdout.jsonl"))
        live = {"web_searches": searches, "fetches": fetches, "files": _paper_files(papers)}
    return {
        "folder": folder,
        "format": 2,
        "state": state,
        "started": _text((_record(folder, RUN) or {}).get("created") or now.get("since")),
        "ended": _text(ended),
        "task": _text(task),
        "keep_top": _whole(keep_top),
        "model": _text(model),
        "call": "research:%s/%s/%s" % (name, FIND_PAPERS, calls[-1]) if calls else None,
        "reason": _text(reason),
        "message": _text(message),
        "interruption": now.get("interruption") if state == "paused" else None,
        "result": result,
        "live": live,
        "warnings": [str(w.get("text")) for w in warnings][-WARNINGS_SHOWN:],
        "findings": [
            str(w.get("text")) for w in warnings if w.get("source") in ("step", "call")
        ][-WARNINGS_SHOWN:],
    }


def _old_session(base, name):
    """A research session of the old format, shown read only: what its request.json says."""
    folder = os.path.join(base, name)
    request = _record(folder, "request.json") or {}
    shown = dict.fromkeys(("ended", "call", "reason", "message", "interruption", "result", "live"))
    return dict(
        shown,
        folder=folder,
        format=1,
        state="v1",
        started=request["started_at"] if isinstance(request.get("started_at"), str) else None,
        task=_text(request.get("task")),
        keep_top=_whole(request.get("keep_top")),
        model=_text(_object(request.get("researcher")).get("model")),
        warnings=[],
        findings=[],
    )


def restored_library(archive, session):
    """The library that the Library page's Restore put back into papers/ after `session` (a
    session as _session shows it) ended, else None: {at, from, kept_as}. Restore writes
    archived.json, "by": "restore of <name>", into the folder that keeps what papers/ held before
    (kept_as): the session's own library, when that is the newest such restore and it is dated
    after the session ended. from is the archived library that came back."""
    ended = _seconds(_object(session).get("ended"))
    if not archive or ended is None:
        return None
    found = None
    for name in _folders(str(archive)):
        marker = _record(archive, name, "archived.json") or {}
        by, at = marker.get("by"), _seconds(marker.get("at"))
        if not isinstance(by, str) or not by.startswith("restore of ") or at is None or at < ended:
            continue
        if found is None or at > found[0]:
            found = (at, {"at": marker.get("at"), "from": by[len("restore of ") :], "kept_as": name})
    return found[1] if found else None


def research_state(base, papers, archive=None):
    """The `research` of /api/state: {papers, session, sessions, restored}.

    papers is {folder, items, bytes, names} (see _papers); session the newest session in `base`
    (<folders.research>, one folder per Start research) as _session shows it, or the newest of the
    old format ({format: 1, state: "v1", ...}) when there is none of this version, else None;
    sessions every session folder as {folder, format, state}, oldest first; restored the library
    Restore brought back into papers/ after that session ended (see restored_library; `archive` is
    folders.papers_archive), else None."""
    base, papers = str(base or ""), str(papers or "")
    found = _session_folders(base)
    sessions = []
    for name, version in found:
        folder = os.path.join(base, name)
        state = _session_state(folder, _record(folder, NOW) or {}) if version == 2 else "v1"
        sessions.append({"folder": folder, "format": version, "state": state})
    newest = _newest_session(base, papers, found)
    return {
        "papers": _papers(papers),
        "session": newest,
        "sessions": sessions,
        "restored": restored_library(archive, newest),
    }


def _newest_session(base, papers, found=None):
    """The newest session of `base` (one of this version if there is any), None without one."""
    found = _session_folders(base) if found is None else found
    new = [name for name, version in found if version == 2]
    try:
        if new:
            return _session(base, new[-1], papers)
        return _old_session(base, found[-1][0]) if found else None
    except Exception:  # noqa: BLE001 -- one odd session folder must not blank the page.
        return None


def library(papers, base=None, archive=None):
    """/api/library: papers/ as the proposer reads it. {folder, exists, index, files, older,
    session, restored}: index is {name, text (at most 400,000 bytes), bytes} of index.md (else
    INDEX.md), None without one; files every entry of the folder but .gitkeep as {name, size,
    dir}, with the files one level down named "sub/name"; older is true for the library of the old
    version (INDEX.md or a notes/ folder and no index.md); session the newest research session
    (read from `base`, <folders.research>), None without one; restored the library that Restore
    brought back after that session ended (restored_library, from `archive`), else None: papers/
    then holds that library, not the session's own."""
    papers = str(papers or "")
    names = _names(papers)
    index, name = None, _index_name(names)
    if name is not None:
        text, _, size = _text_file(os.path.join(papers, name), TEXT_LIMIT)
        index = {"name": name, "text": text, "bytes": size}
    files = []
    for entry in sorted((n for n in names if n != ".gitkeep"), key=str.lower)[:2000]:
        path = os.path.join(papers, entry)
        if os.path.isdir(path):
            files.append({"name": entry, "size": _tree_size(path), "dir": True})
            below = [n for n in _names(path) if os.path.isfile(os.path.join(path, n))]
            for n in sorted(below, key=str.lower):
                files.append(_file_entry(entry + "/" + n, os.path.join(path, n)))
        else:
            files.append(_file_entry(entry, path))
    session = _newest_session(str(base), papers) if base else None
    return {
        "folder": papers,
        "exists": os.path.isdir(papers),
        "index": index,
        "files": files,
        "older": "index.md" not in names and ("INDEX.md" in names or "notes" in names),
        "session": session,
        "restored": restored_library(archive, session),
    }


def research_sessions(base):
    """The folders of the research sessions of this version in `base`, oldest first."""
    return [os.path.join(base, name) for name, version in _session_folders(base or "") if version == 2]


def unfinished_research_sessions(base):
    """The folders of the research sessions in `base` that are not finished or abandoned (a running
    one holds its lock): the sessions that may be working on the papers folder."""
    found = []
    for name, version in _session_folders(base or ""):
        folder = os.path.join(base, name)
        now = _record(folder, NOW) or {}
        if version == 2 and now.get("state") != "finished" and not os.path.isfile(os.path.join(folder, ABANDONED)):
            found.append(folder)
    return found


def papers_archive(archive):
    """/api/library/archive: the folders Start research archived, newest first: {folder, items}.
    An item is {name, at, from, names, size, index}: archived.json's time, source folder and names
    (from the folder when it has none), the size in bytes, and the first lines of its index.md."""
    archive = str(archive or "")
    items = []
    for name in sorted(_folders(archive), reverse=True):
        folder = os.path.join(archive, name)
        marker = _record(folder, "archived.json") or {}
        names = [n for n in _names(folder) if n != "archived.json"]
        index = next((n for n in names if n.lower() == "index.md"), None)
        head = ""
        if index:
            head = _text_file(os.path.join(folder, index), 1500)[0]
        items.append({
            "name": name,
            "at": marker.get("at"),
            "from": marker.get("from"),
            "names": names,
            "size": _tree_size(folder),
            "index": head,
        })
    return {"folder": archive, "exists": os.path.isdir(archive), "items": items}


def _file_entry(name, path):
    return {"name": name, "size": _size(path), "dir": False}


# --------------------------------------------------------------------------- one evaluation
def stopped(record):
    """True for what the runner leaves behind when work was stopped rather than failed: Ctrl-C or
    Pause (a call records a KeyboardInterrupt or an Interruption, a harness run "Interrupted"),
    and the problems of a parallel step that it cancels when one cannot finish or the run pauses
    ("Evaluation cancelled")."""
    if not isinstance(record, dict):
        return False
    return (
        record.get("type") in STOPPED_TYPES
        or record.get("error") in STOPPED
        or record.get("status") == "paused"
    )


def attempt_state(base):
    """state.json of a harness run (solver-NNN), as the runner saves it: {status (running, paused,
    done or limit), launched_at, active_seconds, pause {kind, detail, at}, calls (how many)}; None
    when there is none or it is not such a record."""
    record = _record(base, "state.json")
    if record is None or record.get("status") not in ("running", "paused", "done", "limit"):
        return None
    pause = _object(record.get("pause"))
    return {
        "status": record["status"],
        "launched_at": _number(record.get("launched_at")),
        "active_seconds": _number(record.get("active_seconds")),
        "pause": _pick(pause, ("kind", "detail", "at")) if pause else None,
        "calls": len([item for item in _list(record.get("calls")) if isinstance(item, dict)]),
    }


def _where(folder):
    """(records folder, round) of an item folder <records>/rounds/NN/<step>/<item>, None for a
    folder that is not one."""
    number = os.path.dirname(os.path.dirname(folder))
    rounds = os.path.dirname(number)
    if os.path.basename(rounds) != "rounds" or not os.path.basename(number).isdecimal():
        return None
    return os.path.dirname(rounds), int(os.path.basename(number))


def _journal(base):
    """{call folder name: its state in the harness run's journal} (state.json "calls": running,
    done, failed or replaced; see runtime's STATE_FILE), {} without one."""
    found = {}
    for entry in _list(_object(_record(base, "state.json")).get("calls")):
        if isinstance(entry, dict) and isinstance(entry.get("dir"), str):
            found[entry["dir"]] = _text(entry.get("state"))
    return found


def _call(folder, name, records, journal=None, held=False):
    """One model call: who was asked, how long it took, how it ended, and its id (run: and its
    path in the records folder; the ledger and the call page use the same). `journal` is the
    harness run's (see _journal) and `held` whether a run.py works on the records: a call the
    journal says is running is "running" while one does; a failed call it says a later call
    replaced is "retried" (runtime tried it again)."""
    path = os.path.join(folder, name)
    request = _record(path, "request.json") or {}
    model, backend = _object(request.get("model")), request.get("backend")
    failure = read_json(os.path.join(path, "error.json"))
    marked = (journal or {}).get(name)
    if not os.path.isfile(os.path.join(path, "process.json")):
        state = "running" if held and marked == "running" else "unfinished"
    elif stopped(failure):
        state = "interrupted"
    elif failure is not None or not os.path.isfile(os.path.join(path, "response.txt")):
        state = "retried" if failure is not None and marked == "replaced" else "error"
    else:
        state = "ok"
    return {
        "name": name,
        "id": "run:" + _relative(path, records),
        "model": model["model"] if isinstance(model.get("model"), str) else None,
        "effort": model["effort"] if isinstance(model.get("effort"), str) else None,
        "backend": backend if backend in ("codex", "claude") else None,
        "seconds": _number((_record(path, "process.json") or {}).get("elapsed_seconds")),
        "state": state,
    }


def _sessions(base, records, calls, held):
    """The calls of one harness run or review with their sessions (ledger.chain): each call gets
    "session" (which call of its CLI session it is: resumed_from, before, new_after, ...) and
    "stopped_by" (the usage limit's words when the limit stopped it: it was stopped, not failed).
    `held`: a run.py works on the records, so a call without an end may still be running."""
    try:
        rows = ledger.chain(base, "run:" + _relative(base, records) + "/", settle=not held)
    except Exception:  # noqa: BLE001 -- the calls are still listed without their sessions.
        rows = []
    linked = {row.get("id"): row for row in rows}
    for call in calls:
        row = linked.get(call["id"]) or {}
        call.update(session=row.get("session"), stopped_by=row.get("stopped_by"))
        if call["stopped_by"] and call["state"] in ("error", "retried"):
            call["state"] = "interrupted"
    return calls


def _work_files(folder, limit=300):
    """The files a harness left in its work folder (solver-NNN/work): its trajectory, as
    {name, size, path}. Links are left out."""
    found = []
    for current, folders, names in os.walk(folder):
        folders[:] = [n for n in folders if n != "__pycache__"]
        for name in names:
            path = os.path.join(current, name)
            if not os.path.islink(path):
                found.append({"name": _relative(path, folder), "size": _size(path), "path": path})
    return sorted(found, key=lambda item: item["name"])[:limit]


def _resumes(done, base):
    """(resumed, notes) of a harness run: the pauses it was resumed after, [{kind, detail, at}]
    (result.json's "resumed", or state.json's while it runs), and the pause notes that older
    runners kept among its warnings (see PAUSE_NOTE)."""
    resumed = _list(done.get("resumed")) or _list(_object(_record(base, "state.json")).get("resumed"))
    resumed = [_pick(item, ("kind", "detail", "at")) for item in resumed if isinstance(item, dict)]
    notes = [str(text) for text in _list(done.get("warnings")) if PAUSE_NOTE.match(str(text))]
    return resumed, notes


def stuck_state(state):
    """Whether a process state as `ps` shows it says stuck while exiting: U (a wait in the kernel
    that no signal interrupts) with E (its exit has begun), or a zombie (Z)."""
    state = str(state or "")
    return state[:1] == "Z" or (state[:1] == "U" and "E" in state[1:])


def _process(item):
    """One process of a sweep's answer as the pages show it: {pid, command, cwd, started, state,
    tag, why}, each as the record gives it (a bare pid is a process of which only that is known)."""
    if isinstance(item, dict):
        shown = {key: item.get(key) for key in ("pid", "cwd", "started", "state", "tag", "why")}
        shown["command"] = _text(item.get("command"))
        return shown
    if _whole(item) is not None:
        return dict(dict.fromkeys(("command", "cwd", "started", "state", "tag", "why")), pid=item)
    return None


def sweep_shape(record):
    """A sweep's answer (runner/leftovers.py: {found, killed, stuck, gone, errors}) in the shape
    the pages read: those lists of processes (see _process), at most 200 each, errors as texts,
    and `running`: what was found and is in none of the others (not stopped, after a sweep that
    stops). at and when are kept when the record names them (leftovers.json)."""
    record = _object(record)
    found = {"at": _text(record.get("at")), "when": _text(record.get("when"))}
    for key in ("found", "killed", "stuck", "gone"):
        found[key] = [shown for shown in map(_process, _list(record.get(key))) if shown][:200]
    found["errors"] = [
        _text(item) if not isinstance(item, dict) else json.dumps(item)[:400]
        for item in _list(record.get("errors"))
    ][:50]
    dealt = {item["pid"] for key in ("killed", "stuck", "gone") for item in found[key]}
    found["running"] = [item for item in found["found"] if item["pid"] not in dealt]
    # The sweep names a process that SIGKILL did not end among its errors too: it is said once, as
    # not stopped.
    running = {str(item["pid"]) for item in found["running"]}
    said = [(text, STILL_RUNNING.match(str(text))) for text in found["errors"]]
    found["errors"] = [text for text, match in said if not (match and match.group(1) in running)]
    return found


def leftovers(folder):
    """What the runner found still running when a call or a harness run ended: its leftovers.json
    in the shape of sweep_shape. None when there is no such record or it cannot be read."""
    record = read_json(os.path.join(str(folder), LEFTOVERS))
    return sweep_shape(record) if isinstance(record, dict) else None


def _solver_entry(base, records, held=False):
    """One harness run (solver-NNN) of an evaluation, in full."""
    result = _record(base, "result.json")
    done = _object(result)
    launch = _record(base, "launch.json") or {}
    saved = attempt_state(base)
    halted = stopped(result)  # Stopped or cancelled before it returned: it runs again, no failure.
    resumed, notes = _resumes(done, base)
    journal = _journal(base)
    log_path = os.path.join(base, "harness.log")
    log, cut, size = _text_file(log_path, LOG_LIMIT)
    has_log = os.path.isfile(log_path)
    try:
        memory = measures.episode_memory(base)
    except Exception:  # noqa: BLE001 -- damaged samples must not hide the rest of the run.
        memory = None
    # The base models of the harness run: launch.json keeps them under the key "students".
    models = [_pick(m, ("model", "backend", "effort")) for m in _list(launch.get("students"))]
    stopped_at = {key: done.get(key) for key in ("limit", "limit_value", "used")}
    calls = [_call(base, name, records, journal, held) for name in _numbered(base, "call-")]
    return {
        "name": os.path.basename(base),
        "dir": base,
        "result": None if halted else result,
        "interrupted": halted,
        # At work now: its state.json says running and a run.py works on the records.
        "running": bool(held and result is None and saved and saved["status"] == "running"),
        "state": saved,
        "stopped_at": stopped_at if done.get("limit") in ("time", "tokens") else None,
        "warnings": [str(w) for w in _list(done.get("warnings")) if not PAUSE_NOTE.match(str(w))],
        # The pauses it was resumed after: not warnings (see _resumes).
        "resumed": resumed,
        "notes": notes,
        "leftovers": leftovers(base),
        # Time spent waiting to try failed calls again (not counted in its seconds or its limit).
        "paused_seconds": _number(done.get("paused_seconds")),
        "waits": [w for w in _list(done.get("waits")) if isinstance(w, dict)][:200],
        "students": models,
        "sandbox": _text(launch.get("sandbox")),
        "limits": {key: _number(value) for key, value in _object(launch.get("limits")).items()},
        "started": (saved or {}).get("launched_at") or _mtime(os.path.join(base, "launch.json")),
        "calls": _sessions(base, records, calls, held),
        "work": _work_files(os.path.join(base, "work")),
        # A codex-cli-v1 run's harness-only folder (its problem, output, checkpoint, limit file).
        "io": _work_files(os.path.join(base, "io")),
        "tokens": done["tokens"] if isinstance(done.get("tokens"), dict) else None,
        "memory": memory,
        "log": log,
        "log_truncated": cut,
        "log_bytes": size if has_log else None,
        # The lines of a log that was read whole; the page names the bytes of a longer one.
        "log_lines": len(log.splitlines()) if has_log and not cut else None,
        "log_path": log_path,
    }


def _judge_entry(base, records, held=False):
    """One review of the proof (judge-NNN), in full: its answer as the judge gave it (result.json;
    an imported round's holds a category), why it failed (error.json) and its calls (call-NNN, or
    the attempt-K of an imported round)."""
    failure = read_json(os.path.join(base, "error.json"))
    attempts = []
    for name in _numbered(base, "call-") + _numbered(base, "attempt-"):
        call = _call(base, name, records)
        failed = _object(read_json(os.path.join(base, name, "error.json")))
        call["error"] = _text(failed.get("error"))
        attempts.append(call)
    return {
        "name": os.path.basename(base),
        "dir": base,
        "result": _record(base, "result.json"),
        "error": None if stopped(failure) else failure,
        "interrupted": stopped(failure),
        "attempts": _sessions(base, records, attempts, held),
    }


def _program_text(base, name):
    """{text, truncated, bytes, path} of a text file a program's run left (at most LOG_LIMIT of
    it), None when it is not there."""
    path = os.path.join(base, name)
    if not os.path.isfile(path):
        return None
    text, cut, size = _text_file(path, LOG_LIMIT)
    return {"text": text, "truncated": cut, "bytes": size, "path": path}


def _program_entry(base, held=False):
    """One run of a program (a try folder of a run_program step: solver-001, profile-001), in
    full: result.json as the runner wrote it (status ok, limit, crash or failed; seconds,
    user_seconds, sys_seconds, cpu_seconds, max_rss_mb, exit_code, signal, cores, cpus_exceeded,
    timeout_seconds, input, profiled, error, output_bytes; the checker's verdict and correct, or a
    profiled run's profile summary), the checker's verdict (check.json), the end of what it
    printed (stdout, stderr: the runner keeps their last 20 KB), the first bytes of its output
    (output_head), and for a profiled run where its CPU time went: profile.json (each table cut to
    PROFILE_ROWS rows: self and total by function, by source line, by call path) and profile.txt
    (profile_text, the same as a table). running: no result.json yet while a run.py works."""
    result = _record(base, "result.json")
    profile = _record(base, "profile.json")
    if profile is not None:
        profile = {key: value[:PROFILE_ROWS] if isinstance(value, list) else value
                   for key, value in profile.items()}
    name = os.path.basename(base)
    return {
        "name": name,
        "step": name.rpartition("-")[0],
        "dir": base,
        "result": result,
        "running": bool(held and result is None),
        "profiled": _object(result).get("profiled") is True or profile is not None,
        "verdict": _record(base, "check.json") or _object(_object(result).get("verdict")) or None,
        "stdout": _program_text(base, "stdout.txt"),
        "stderr": _program_text(base, "stderr.txt"),
        "output_head": _program_text(base, "output_head.txt"),
        "profile": profile,
        "profile_text": _program_text(base, "profile.txt"),
    }


def _program_runs(folder, held, programs=None):
    """The runs of a program in an item folder (_program_entry), the inner steps in the order the
    workflow file gives them (`programs`, see rounds_view; else in the order they ran), the tries
    of each in order."""
    steps = list(_object(programs)) or list(_program_steps(folder))
    runs = []
    for step in steps:
        for name in _numbered(folder, step + "-"):
            path = os.path.join(folder, name)
            if _object(programs) or _program_try(path):
                runs.append(_program_entry(path, held))
    return runs


def _profiled_sibling(folder, base, held):
    """(id, its newest profiled run) of another item of the same step that is a run of the same
    problem `base` and was profiled (the shipped workflow profiles the first of the k runs of each
    problem only), None when there is none."""
    step_folder, prefix = os.path.dirname(folder), os.path.basename(folder).partition("_")[0]
    for position, item in enumerate(_list(read_json(os.path.join(step_folder, "items.json"))), 1):
        if not isinstance(item, dict) or str(item.get("base", item.get("id"))) != base:
            continue
        other = os.path.join(step_folder, _item_folder(prefix, item, position))
        if os.path.normcase(other) == os.path.normcase(folder) or not os.path.isdir(other):
            continue
        profiled = [run for run in _program_runs(other, held) if run["profile"] is not None]
        if profiled:
            return str(item.get("id")), profiled[-1]
    return None


def _program_detail(folder, records, held, identifier, result, programs=None, problems=None):
    """What /api/evaluation adds for an item whose inner steps run a program (the code search):
    {runs, profile, profile_of, problem, card, input}, None for an item without such a run. runs
    are its program's runs (_program_runs); profile the newest profiled one with a profile, else
    that of another run of the same problem in the round (profile_of names its item, see
    _profiled_sibling); problem the problem it is a run of (result.json's problem, else the base
    items.json gives it, else its id); card the problem's card in the problems folder
    (`problems`: <problem>.md, as _program_text gives it), input the file the program read."""
    runs = _program_runs(folder, held, programs)
    if not runs and not _object(programs):
        return None
    rounds = os.path.join(records, "rounds")
    bases = _item_problems(rounds, _relative(os.path.dirname(folder), rounds))
    base = _text(_object(result).get("problem")) or bases.get(identifier) or identifier
    profiled = [run for run in runs if run["profile"] is not None]
    borrowed = None if profiled else _profiled_sibling(folder, base, held)
    inputs = [_object(run["result"]).get("input") for run in runs]
    return {
        "runs": runs,
        "profile": profiled[-1] if profiled else borrowed[1] if borrowed else None,
        "profile_of": borrowed[0] if borrowed else None,
        "problem": base,
        # (a problem id names a file of the problems folder, never a path)
        "card": _program_text(str(problems), base + ".md")
        if problems and base and os.path.basename(base) == base else None,
        "input": next((value for value in inputs if isinstance(value, str)), None),
    }


def evaluation_detail(folder, programs=None, problems=None):
    """/api/evaluation for one problem of a round: its folder rounds/NN/<step>/<item> (the item's
    marker is next to it, the judge's records are in the same place under private/). None for a
    folder that is not such a place. The answer:
    {dir, kind, evaluation {problem_id, round}, result, tokens, memory_peak_mb, verdict, problem,
    solution, draft, fixed_proof, solvers, judge_dir, judge_hidden, judges, program}. result and
    verdict are the item's result.json and verdict.json; the texts are '' when missing
    (fixed_proof None). draft is draft.md: the file a run that returned no text left (a
    run_harness step's `draft`, workflow.v3.yaml's ANSWER.md, which its judge reviews when the
    limit stopped the run). solvers and judges hold one entry per try (_solver_entry,
    _judge_entry); judge_dir is the newest review's folder. kind is "program" for an item whose
    inner steps run a program (the code search: `programs`, see rounds_view, else told by its
    files), and program then holds its runs, its profile and its problem's card (_program_detail,
    the card from the problems folder `problems`); solvers and judges are then empty. Else kind
    is "harness" and program None."""
    folder = os.path.abspath(str(folder)) if folder else ""
    place = _where(folder)
    if place is None:
        return None
    records, number = place
    name = os.path.basename(folder)
    result = _record(folder, "result.json")
    marker = _record(os.path.dirname(folder), name + ".json")
    identifier = (marker or {}).get("id") or (result or {}).get("id")
    if identifier is None:
        identifier = unquote(name.partition("_")[2])  # the folder's name, when nothing else says
    held = lock_held(os.path.join(records, LOCK_FILE))
    program = _program_detail(folder, records, held, str(identifier), result, programs, problems)
    if program is not None:
        return {
            "dir": folder,
            "kind": "program",
            "evaluation": {"problem_id": str(identifier), "round": number,
                           "problem": program["problem"]},
            "result": result,
            "tokens": None,
            "memory_peak_mb": None,
            "verdict": None,
            "problem": program["card"]["text"] if program["card"] else "",
            "solution": "",
            "draft": "",
            "fixed_proof": None,
            "solvers": [],
            "judge_dir": None,
            "judge_hidden": None,
            "judges": [],
            "program": program,
        }
    solvers = _numbered(folder, SOLVER + "-")
    # The weighted tokens are kept in result.json; before it is there, the harness run's own.
    newest = _record(folder, solvers[-1], "result.json") if solvers else None
    tokens = _object(result).get("tokens") or _object(newest).get("tokens")
    private = os.path.join(records, "private", _relative(folder, records))
    reviews = _numbered(private, JUDGE + "-")
    fixed = os.path.join(folder, "judge-fixed-proof.md")
    return {
        "dir": folder,
        "kind": "harness",
        "evaluation": {"problem_id": str(identifier), "round": number},
        "result": result,
        "tokens": tokens if isinstance(tokens, dict) else None,
        "memory_peak_mb": _number(_object(result).get("memory_peak_mb")),
        "verdict": _record(folder, "verdict.json"),
        "problem": _text_file(os.path.join(folder, "problem.md"), TEXT_LIMIT)[0],
        "solution": _text_file(os.path.join(folder, "solution.md"), PROOF_LIMIT)[0],
        "draft": _text_file(os.path.join(folder, "draft.md"), PROOF_LIMIT)[0],
        "fixed_proof": _text_file(fixed, PROOF_LIMIT)[0] if os.path.isfile(fixed) else None,
        "solvers": [_solver_entry(os.path.join(folder, n), records, held) for n in solvers],
        "judge_dir": os.path.join(private, reviews[-1]) if reviews else None,
        "judge_hidden": None,
        "judges": [_judge_entry(os.path.join(private, n), records, held) for n in reviews],
        "program": None,
    }


TIME_FUNCTIONS = 30  # The most functions the time breakdown of a round lists.


def _geomean(values):
    found = [value for value in values if value is not None and value > 0]
    return math.exp(sum(math.log(value) for value in found) / len(found)) if found else None


def _full_profile(folder):
    """(item id's folder name, profile.json in full) of the newest profiled run in an item folder
    with a readable profile, None when it has none."""
    for run in reversed(_program_runs(folder, False)):
        profile = _record(run["dir"], "profile.json")
        if profile is not None and profile.get("ok") is not False:
            return run["name"], profile
    return None


def round_time(step_folder, prefix="problem"):
    """/api/round/time: where a program's round spent its running time (the code search), from a
    for_each step's folder rounds/NN/<step> (`prefix`: the step's `as`, which names its item
    folders). None when that is not a step of a round, or it has no items yet.
    {round, step, dir, instances, functions, profiled, runs, seconds}:
    instances, one per problem (the items of one base, its k runs): runs, correct, categories
    ({category: count}), seconds (the geometric mean of the scored times, as the summary takes it:
    a run that is not correct counts at the time limit), cpu_seconds and wall_seconds (the means of
    the measured ones), speedup (the geometric mean of the runs' speedups), max_rss_mb, share (its
    seconds over the sum of all instances' seconds), folder (the run whose profile is read, else
    its first run), profile ({tool, samples, seconds, top: the 3 functions with the most self
    time}, None when no run was profiled); functions, the TIME_FUNCTIONS functions with the most
    self time over the profiled instances: self and total (the mean over the profiled instances of
    their shares of each one's samples, every instance weighing the same, as in the geometric
    mean), seconds (the self time added up), where (a source place), instances (how many profiles
    have it) and top (in how many it has the most self time); profiled, how many instances have a
    profile; runs, the runs; seconds, the sum of the instances' seconds."""
    folder = os.path.abspath(str(step_folder)) if step_folder else ""
    place = _where(os.path.join(folder, "item")) if folder else None
    items = _list(read_json(os.path.join(folder, "items.json"))) if folder else []
    if place is None or not items:
        return None
    _, number = place
    groups = {}
    for position, item in enumerate(items, 1):
        if not isinstance(item, dict):
            continue
        base = str(item.get("base", item.get("id")))
        path = os.path.join(folder, _item_folder(prefix, item, position))
        groups.setdefault(base, []).append(path)
    instances, profiles, runs = [], [], 0
    for base, paths in groups.items():
        results = [result for result in (_record(path, "result.json") for path in paths) if result]
        if not results and not any(_program_runs(path, False) for path in paths if os.path.isdir(path)):
            continue
        runs += len(results)
        categories = {}
        for result in results:
            category = str(result.get("category") or "?")
            categories[category] = categories.get(category, 0) + 1
        numbers = lambda key: [value for value in (_number(r.get(key)) for r in results) if value is not None]
        cpu, wall, rss = numbers("cpu_seconds"), numbers("wall_seconds"), numbers("max_rss_mb")
        found = next((pair for pair in (_full_profile(path) for path in paths if os.path.isdir(path)) if pair), None)
        profile = None
        shown = paths[0]
        if found:
            name, full = found
            shown = next(path for path in paths if os.path.isdir(os.path.join(path, name)))
            profiles.append(full)
            profile = {"tool": full.get("tool"), "samples": _number(full.get("samples")),
                       "seconds": _number(full.get("seconds")),
                       "top": [{"function": row.get("function"), "share": _number(row.get("share"))}
                               for row in _list(full.get("self"))[:3] if isinstance(row, dict)]}
        instances.append({
            "problem": base,
            "runs": len(results),
            "correct": sum(1 for result in results if result.get("correct") is True),
            "categories": categories,
            "seconds": _geomean(numbers("seconds")),
            "cpu_seconds": sum(cpu) / len(cpu) if cpu else None,
            "wall_seconds": sum(wall) / len(wall) if wall else None,
            "speedup": _geomean(numbers("speedup")),
            "max_rss_mb": max(rss) if rss else None,
            "folder": shown,
            "profile": profile,
        })
    total = sum(entry["seconds"] or 0 for entry in instances)
    for entry in instances:
        entry["share"] = entry["seconds"] / total if total and entry["seconds"] is not None else None
    functions, totals = {}, {}
    for full in profiles:
        rows = [row for row in _list(full.get("self")) if isinstance(row, dict) and row.get("function")]
        for rank, row in enumerate(rows):
            entry = functions.setdefault(row["function"], {"function": row["function"], "self": 0.0,
                                                          "total": 0.0, "seconds": 0.0,
                                                          "where": row.get("where"), "instances": 0,
                                                          "top": 0})
            entry["self"] += _number(row.get("share")) or 0.0
            entry["seconds"] += _number(row.get("seconds")) or 0.0
            entry["instances"] += 1
            entry["top"] += 1 if rank == 0 else 0
        for row in _list(full.get("total")):
            if isinstance(row, dict) and row.get("function"):
                totals[row["function"]] = totals.get(row["function"], 0.0) + (_number(row.get("share")) or 0.0)
    ranked = sorted(functions.values(), key=lambda entry: -entry["self"])[:TIME_FUNCTIONS]
    for entry in ranked:
        entry["self"] = round(entry["self"] / len(profiles), 4)
        entry["total"] = round(totals.get(entry["function"], 0.0) / len(profiles), 4)
        entry["seconds"] = round(entry["seconds"], 3)
    return {"round": number, "step": os.path.basename(folder), "dir": folder, "instances": instances,
            "functions": ranked, "profiled": len(profiles), "runs": runs, "seconds": total or None}
