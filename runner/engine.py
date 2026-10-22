"""The general runner of a workflow file (SPEC_v2 5 and 6): it walks one flow of the YAML.

A flow is a small graph of nodes. A node runs its steps in order, then follows the first of its
arrows whose `if` holds. Every step keeps its records in its own folder, and the moment its work
is done a marker <step>.json next to that folder says so and holds its outputs: "a folder X/ has
finished when X.json exists next to it". Continue walks the flow again from its start: a step
with a marker is not run again (its outputs and what it set are read back), and the first step
without one goes on from its own records.

What this module does by itself, for every flow:
  - the lock of a records folder (the one stop besides a YAML that cannot be read);
  - now.json (where the flow is: running, paused and why, or finished) and pause-after.json;
  - a copy of the workflow file (and the prompt files it names) in <records>/private/workflow/,
    and a note listing what changed since the newest copy;
  - warnings.jsonl (every warning: printed, recorded, shown by the web UI; never a refusal);
  - the run index rounds/index.md and index.json (a flow with rounds);
  - the table of the token profiles of a for_each step's harness runs (token_profiles.md, .json);
  - the memory and weekly-limit monitor (monitor.jsonl) and the signals that pause a run.
It contains no workflow: no loop, order or decision that is not written in the YAML.
"""

import json
import os
import shutil
import signal
import threading
import time
import uuid
from collections import Counter
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import yaml

import cli_environment
import leftovers
import limits
import resources
import runtime
import steps
import tokenprofile
import workflow as workflow_file
from cli_policy import FixedPolicy
from workflow import SKIPPED, FormulaError, formula

NOW = "now.json"  # where the flow is
RUN = "run.json"  # what the records folder holds: written once
PAUSE_AFTER = "pause-after.json"  # a planned "Pause after round N"
PAUSING = "pausing.json"  # a pause in progress
WARNINGS = "warnings.jsonl"  # every warning, one JSON object per line
LOCK = ".lock"  # held while a run.py works in the folder
ABANDONED = "abandoned.json"  # a session that `--new` left paused
CANCELLED = "cancelled.json"  # the web UI's Cancel: the run is over (the engine only reads it)
# The runner's own files in a records folder that holds no run yet (the web UI may plan a pause
# before the first start; the monitor and the waits write theirs): not "other files".
STATE_FILES = (LOCK, PAUSING, PAUSE_AFTER, WARNINGS, "monitor.jsonl", "limits_baseline.json",
               "waiting.json", "retry-now")
LIMITS_EVERY = 60  # seconds between two readings of the Codex weekly limit
OLD_FORMAT = (
    "{folder} holds a run of the old format{state}. run.py cannot continue it: started there, it "
    "begins a new run from round 1 beside the old run's files, which stay as they are. For a new "
    "run, set {setting} to a new folder instead (the web UI's Start asks for a name). To continue "
    "the old run, import it (import_v1_run.py, README) and point {setting} at the copy."
)
OLD_NEXT_TO_IT = (
    "{old} next to it holds a run of the old format{state}: Start begins a new run in {folder}, "
    "from round 1. To continue that run instead, import it first: .venv/bin/python -B "
    "runner/import_v1_run.py --config {config} --from-run {old} --from-memory memory --to {folder}"
)
CANCELLED_RUN = (
    "This run was cancelled{at} (cancelled.json). run.py continues it as asked; for a new run, set "
    "{setting} to a new folder (the web UI's Start asks for a name)."
)
STOPPING = (
    "Pausing: the work in progress is being saved, so that Continue goes on from here. To stop at "
    "once instead: Ctrl+C again in a terminal, or Force stop in the web UI."
)


class Locked(Exception):
    """Another run.py holds the lock of the records folder (the one stop of SPEC_v2 7.1)."""


def now():
    """The local time with its offset (2026-10-07T09:12:03+02:00)."""
    return datetime.now().astimezone().isoformat(timespec="seconds")


# --- Records: places, markers, warnings -----------------------------------------------------------


@dataclass
class Place:
    """Where a step keeps its records (SPEC_v2 5.3): its folder and its marker next to it."""

    folder: Path
    marker: Path
    private: bool
    round: Optional[int]
    visit: int


round_variable = workflow_file.round_variable  # the variable new_round nodes raise, or None


def round_name(number):
    return f"{int(number):02d}"


def round_folders(records):
    """The round numbers that have a folder in <records>/rounds/, in order."""
    folder = Path(records) / "rounds"
    if not folder.is_dir():
        return []
    return sorted(int(path.name) for path in folder.iterdir() if path.is_dir() and path.name.isdigit())


def step_place(records, flow, names, step_name, visit, step):
    """A step's folder and marker: <records>/rounds/NN/<step>/ and <step>.json in a flow with
    rounds, <records>/<step>/ otherwise; <step>-2 for a second visit in one round; the same paths
    under <records>/private/ for a private step."""
    counter = round_variable(flow)
    number = names.get(counter) if counter else None
    base = Path(records) / "rounds" / round_name(number) if counter else Path(records)
    private = bool(step.get("private"))
    if private:
        base = Path(records) / "private" / base.relative_to(records)
    stem = step_name if visit == 1 else f"{step_name}-{visit}"
    return Place(folder=base / stem, marker=base / f"{stem}.json", private=private, round=number, visit=visit)


def read_marker(path):
    """A marker's record, or None when there is none (or it cannot be read)."""
    try:
        record = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def write_marker(path, record):
    """Write a marker atomically (a temporary file and a rename); returns the record."""
    runtime.write_json(Path(path), record)
    return record


def last_done(records, flow, counter, number, step_name, workflow):
    """(marker, folder) of the last finished visit of a step in round `number`, or None."""
    step = workflow.steps.get(step_name) or {}
    found, visit = None, 1
    while True:
        place = step_place(records, flow, {counter: number}, step_name, visit, step)
        marker = read_marker(place.marker)
        if marker is None:
            return found
        if marker.get("status") == "done":
            found = (marker, place.folder)
        visit += 1


WARN_LOCK = threading.Lock()


def warn(records, text, *, source, where="", **position):
    """A warning (SPEC_v2 7.4): printed as "Warning: <text>" and appended to the records folder's
    warnings.jsonl with where it came from. It never stops anything."""
    runtime.note(f"Warning: {text}")
    if records is None:
        return
    entry = {"at": now(), "source": source, "where": str(where or "")}
    for key in ("line", "round", "node", "step", "item"):
        entry[key] = position.get(key)
    entry["text"] = text
    try:
        with WARN_LOCK, open(Path(records) / WARNINGS, "a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        pass  # a warning must never stop the run


def count_warnings(records):
    try:
        with open(Path(records) / WARNINGS, encoding="utf-8") as stream:
            return sum(1 for line in stream if line.strip())
    except OSError:
        return 0


def runner_value(workflow, *keys):
    """A runner setting (SPEC_v2 2.8), or its default when the file does not give it."""
    value = workflow_file.runner_settings(workflow)
    for key in keys:
        value = value.get(key) if isinstance(value, dict) else None
    return value


def as_path(workflow, value, what="a path"):
    return steps.as_path(workflow, value, what)


# --- The lock (SPEC_v2 7.1) -----------------------------------------------------------------------


def try_lock(handle):
    """Take the exclusive lock of an open file without waiting; False when another holds it."""
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def lock_holder(folder):
    """The pid (and since when) of the run.py that holds a folder's lock, or None. The lock is
    only probed: taken and let go at once."""
    path = Path(folder) / LOCK
    if not path.is_file():
        return None
    try:
        with open(path, "a+", encoding="utf-8") as handle:
            if try_lock(handle):
                return None
            handle.seek(0)
            lines = handle.read().split()
    except OSError:
        return None
    return {"pid": lines[0] if lines else "?", "since": lines[1] if len(lines) > 1 else "?"}


@contextmanager
def lock(records):
    """Hold <records>/.lock while this run.py works there. Two run.py processes on one records
    folder would write the same files and pay twice for the same calls, so a second one stops
    (raises Locked). The operating system lets the lock go when the process ends."""
    records.mkdir(parents=True, exist_ok=True)
    handle = open(records / LOCK, "a+", encoding="utf-8")  # noqa: SIM115 -- held until the end
    try:
        if not try_lock(handle):
            handle.seek(0)
            lines = handle.read().split()
            pid = lines[0] if lines else "?"
            since = lines[1] if len(lines) > 1 else "?"
            raise Locked(f"Another run.py works in {records} (pid {pid}, since {since}). Pause it there, or wait.")
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()}\n{now()}\n")
        handle.flush()
        yield
    finally:
        handle.close()  # the lock goes with the handle; the file stays (removing it would race)


# --- The flow's records folder ---------------------------------------------------------------------


def records_folder(workflow, flow, *, new=False):
    """The records folder of a start of `flow`: its `records` folder; with new_folder_each_start,
    the newest session that has not finished (a new one with --new, or when there is none)."""
    spec = workflow.flows[flow]
    base = as_path(workflow, formula(spec.get("records"), dict(workflow.sections)), f"flows.{flow}.records")
    if not spec.get("new_folder_each_start"):
        return base
    unfinished = [folder for folder in sessions(base) if session_state(folder) not in ("finished", "abandoned")]
    if new:
        for folder in unfinished:
            if lock_holder(folder) is None:
                runtime.write_json(folder / ABANDONED, {"at": now(), "by": "run.py --new"})
        return new_session(base)
    if unfinished:
        return unfinished[-1]
    return new_session(base)


def sessions(base):
    """The session folders of a flow with new_folder_each_start: those with a now.json, in order
    (a folder without one, such as a session of the old format, is left alone)."""
    if not base.is_dir():
        return []
    return sorted(path for path in base.iterdir() if path.is_dir() and (path / NOW).is_file())


def session_state(folder):
    if (folder / ABANDONED).is_file():
        return "abandoned"
    return (read_marker(folder / NOW) or {}).get("state")


def new_session(base):
    """<base>/<YYYYMMDD-HHMMSS>/ (a -2 suffix when it is taken); not created."""
    name = datetime.now().strftime("%Y%m%d-%H%M%S")
    folder, number = base / name, 1
    while folder.exists():
        number += 1
        folder = base / f"{name}-{number}"
    return folder


def old_format(folder):
    """The words for a records folder that holds a run of the old format (a run.json without
    version 2 and no now.json), or None."""
    run = read_marker(Path(folder) / RUN)
    if run is None or run.get("version") == 2 or (Path(folder) / NOW).exists():
        return None
    paused = read_marker(Path(folder) / "paused.json") or {}
    state = ""
    if isinstance(paused.get("after_round"), int):
        state = f" (paused after round {paused['after_round']}"
        state += f" of {paused['iterations']})" if isinstance(paused.get("iterations"), int) else ")"
    return state


def shown_path(path):
    """A path as the console shows it: relative to the repository when it lies inside."""
    try:
        return Path(path).resolve().relative_to(steps.REPOSITORY.resolve()).as_posix()
    except ValueError:
        return str(path)


def old_runs_next_to(records):
    """(folder, state words) of the runs of the old format next to a records folder, but for those
    that a run of this version beside them was imported from: their import is done."""
    found = []
    parent = Path(records).parent
    if parent.is_dir():
        sources = imported_from(parent)
        for folder in sorted(parent.iterdir()):
            if folder.is_dir() and folder != Path(records):
                state = old_format(folder)
                if state is not None and not any(same_folder(folder, source) for source in sources):
                    found.append((folder, state))
    return found


def imported_from(parent):
    """The folders that the runs of this version in `parent` were imported from: the
    imported.from_run of their run.json, which import_v1_run.py writes."""
    found = []
    for folder in sorted(Path(parent).iterdir()):
        if folder.is_dir() and holds_run(folder):
            imported = (read_marker(folder / RUN) or {}).get("imported")
            source = imported.get("from_run") if isinstance(imported, dict) else None
            if isinstance(source, str) and source:
                found.append(Path(source))
    return found


def same_folder(first, second):
    """Whether two paths name one folder on disk, however each is spelled."""
    try:
        return os.path.samefile(first, second)
    except (OSError, ValueError):
        return False


def holds_run(records):
    """Whether a records folder holds a run of this runner (a now.json)."""
    return (Path(records) / NOW).is_file()


def cancel_marker(records):
    """The marker of a run that the web UI's Cancel ended for good (cancelled.json: at, by,
    after_round, state), or None. A new run then needs a new records folder. The engine never
    writes or removes the marker: a run.py started there continues the run, with a warning."""
    return read_marker(Path(records) / CANCELLED)


def records_setting(workflow, flow):
    """What names a flow's records folder in the workflow file, the setting to change for a new
    folder: the flow's `records` (folders.run for the search)."""
    text = workflow.flows[flow].get("records")
    return text if isinstance(text, str) and text.strip() else f"flows.{flow}.records"


def rounds_over(state):
    """The last round that is over, from now.json, as the web UI counts it: a paused flow says so
    (after_round), a finished one is over in its last round, a stopped one in the round before
    the one at work; None when now.json does not tell."""
    after, number = state.get("after_round"), state.get("round")
    if isinstance(after, int):
        return after
    if not isinstance(number, int):
        return None
    if state.get("state") == "finished":
        return number
    return max(number - 1, 0) if state.get("state") == "running" else None


# --- The copy of the workflow file, and what changed (SPEC_v2 7.3; U1) ------------------------------


def snapshot_folder(records):
    return Path(records) / "private" / "workflow"


def snapshot_order(path):
    """Copies in the order they were made: <stamp>.yaml, then <stamp>-2.yaml, ... (two starts in
    one second)."""
    parts = path.stem.split("-")  # ["20261007", "184014"], or with a third part: "2", "3", ...
    number = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 1
    return ("-".join(parts[:2]), number)


def newest_snapshot(records):
    folder = snapshot_folder(records)
    if not folder.is_dir():
        return None
    copies = sorted((path for path in folder.glob("*.yaml") if path.is_file()), key=snapshot_order)
    return copies[-1] if copies else None


def file_texts(workflow):
    """The texts that the workflow file takes from files ({file: ...}) and could be read:
    name -> (file, text)."""
    return {
        name: (str(file), workflow.texts[name])
        for name, file in (workflow.text_files or {}).items()
        if name in (workflow.texts or {})
    }


def changes_since(workflow, copy):
    """The lines of the change note: what differs between the copy and the file as it is now."""
    try:
        old = yaml.safe_load(copy.read_text(encoding="utf-8")) or {}
    except (OSError, yaml.YAMLError) as error:
        return [f"(the copy {copy.name} cannot be read: {error})"]
    new = workflow.data or {}
    lines = []
    compare(
        {key: value for key, value in old.items() if key != "texts"},
        {key: value for key, value in new.items() if key != "texts"},
        "",
        lines,
    )
    old_texts, new_texts = old.get("texts") or {}, new.get("texts") or {}
    prompts = copy.with_suffix(".prompts")
    for name in list(dict.fromkeys([*old_texts, *new_texts])):
        path = f"texts.{name}"
        if name not in new_texts:
            lines.append(f"{path}: removed")
            continue
        if name not in old_texts:
            lines.append(f"{path}: added")
            continue
        before, after = old_texts[name], new_texts[name]
        if isinstance(before, dict) or isinstance(after, dict):
            if before != after:
                lines.append(f"{path}: {shown(before)} -> {shown(after)}")
                continue
            saved = sorted(prompts.glob(f"{name}.*")) if prompts.is_dir() else []
            if not saved:
                continue  # an older copy without the prompt files: nothing to compare with
            before = saved[0].read_text(encoding="utf-8")
            after = (workflow.texts or {}).get(name)
        if isinstance(before, str) and isinstance(after, str) and before != after:
            lines.append(
                f"{path}: changed ({len(before.encode('utf-8')):,} -> {len(after.encode('utf-8')):,} bytes)"
            )
        elif before != after:
            lines.append(f"{path}: {shown(before)} -> {shown(after)}")
    return lines


def shown(value, path=""):
    """A value in a change note: short ones as they are, long texts by their size; a model's
    api_key never, but a file:PATH that holds it."""
    if path.split(".")[-1] == "api_key" and not (isinstance(value, str)
                                                  and value.strip().startswith("file:")):
        return runtime.PRIVATE
    if isinstance(value, str):
        if len(value) <= 60 and "\n" not in value:
            return value
        return f"a text of {len(value.encode('utf-8')):,} bytes"
    text = json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 80 else f"{text[:77]}..."


def compare(old, new, prefix, lines):
    if isinstance(old, dict) and isinstance(new, dict):
        for key in list(dict.fromkeys([*old, *new])):
            path = f"{prefix}.{key}" if prefix else str(key)
            if key not in new:
                lines.append(f"{path}: removed")
            elif key not in old:
                lines.append(f"{path}: added ({shown(new[key], path)})")
            else:
                compare(old[key], new[key], path, lines)
    elif old != new or type(old) is not type(new):
        if isinstance(old, str) and isinstance(new, str) and (len(old) > 60 or len(new) > 60):
            lines.append(f"{prefix}: changed ({len(old.encode('utf-8')):,} -> {len(new.encode('utf-8')):,} bytes)")
        else:
            lines.append(f"{prefix}: {shown(old, prefix)} -> {shown(new, prefix)}")


def take_snapshot(workflow, records):
    """At every start: when the workflow file (or a prompt file it names) differs from the newest
    copy, keep a new copy, <stamp>.yaml and <stamp>.prompts/. Returns (newest copy before, the
    change lines); a first copy has no change lines."""
    previous = newest_snapshot(records)
    lines = changes_since(workflow, previous) if previous is not None else []
    if previous is not None:
        same = previous.read_text(encoding="utf-8") == workflow.text
        prompts = previous.with_suffix(".prompts")
        for name, (_, text) in file_texts(workflow).items():
            saved = sorted(prompts.glob(f"{name}.*")) if prompts.is_dir() else []
            if not saved or saved[0].read_text(encoding="utf-8") != text:
                same = False
        if same:
            return previous, []
    folder = snapshot_folder(records)
    folder.mkdir(parents=True, exist_ok=True)
    stamp, number = datetime.now().strftime("%Y%m%d-%H%M%S"), 1
    name = stamp
    while (folder / f"{name}.yaml").exists():
        number += 1
        name = f"{stamp}-{number}"
    steps.write_text(folder / f"{name}.yaml", workflow.text)
    for text_name, (file, text) in file_texts(workflow).items():
        steps.write_text(folder / f"{name}.prompts" / f"{text_name}{Path(file).suffix}", text)
    return previous, lines


def step_changes(workflow, flow, previous, records):
    """Warnings about the steps of the flow's nodes that differ from the copy `previous` (SPEC_v2
    5.6 rule 5): a step added to a node runs in every round the walk replays; a removed one keeps
    its records."""
    if previous is None:
        return []
    try:
        old = yaml.safe_load(previous.read_text(encoding="utf-8")) or {}
        old_nodes = ((old.get("flows") or {}).get(flow) or {}).get("nodes") or {}
    except (OSError, yaml.YAMLError, AttributeError):
        return []
    numbers = round_folders(records)
    done = f"rounds {numbers[0]}-{numbers[-1]}" if len(numbers) > 1 else f"round {numbers[0]}" if numbers else "no round yet"
    texts = []
    for node, spec in (workflow.flows[flow].get("nodes") or {}).items():
        before = list(((old_nodes.get(node) or {}) if isinstance(old_nodes.get(node), dict) else {}).get("steps") or [])
        after = list((spec or {}).get("steps") or [])
        if node not in old_nodes:
            continue
        for name in after:
            if name not in before:
                texts.append(
                    f"step {name} is new in node {node}: Continue runs it in every round the walk "
                    f"replays ({done} so far)"
                )
        for name in before:
            if name not in after:
                texts.append(f"step {name} is no longer in node {node}: its records stay")
    return texts


def change_note(previous, lines):
    """The note of SPEC_v2 7.3: printed, never a warning."""
    stamp = previous.stem if previous is not None else ""
    return "\n".join(
        [f"Note: the workflow file changed since the copy {stamp} (private/workflow/):"]
        + [f"  {line}" for line in lines]
        + ["Finished steps keep what they ran with; the steps still to run use the file as it is now."]
    )


# --- The walk (SPEC_v2 5.1) ------------------------------------------------------------------------


def start_values(workflow, flow_name):
    """The flow's variables at its start (workflow.flow_variables: a text that is a formula over
    the file's sections, such as strip(texts.research_task), is worked out; one that fails is
    Missing, and a step that reads it pauses with the reason)."""
    return workflow_file.flow_variables(workflow, flow_name)


def plain(value):
    """A value as a record keeps it: a Missing value (workflow.Missing) is none."""
    if isinstance(value, workflow_file.Missing):
        return None
    if isinstance(value, dict):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [plain(item) for item in value]
    return value


def scope_of(workflow, names, outputs):
    """What the `if` of an arrow sees: the round's step outputs, the variables, the sections."""
    scope = {}
    scope.update(workflow.sections)
    scope.update(names)
    scope.update(outputs)
    return scope


def next_node(node, spec, workflow, names, outputs):
    """Where the walk goes after a node: its `next`, or the first choice whose `if` holds."""
    arrows = spec.get("next")
    if isinstance(arrows, str):
        return arrows
    for choice in arrows or []:
        if not isinstance(choice, dict):
            continue
        if "if" not in choice or formula(choice["if"], scope_of(workflow, names, outputs)):
            return choice.get("go") or "end"
    raise steps.Blocked(f"no arrow of node {node} holds")


def run(workflow, flow, *, pause_after=None, new=False, notes=None):
    """Start or continue a flow (SPEC_v2 5.1). Returns {"state": "finished" | "paused", "reason":
    None | "requested" | "interrupted" | "blocked", "message": str, "records": str}. Raises Locked
    when another run.py holds the records folder's lock (nothing is written then)."""
    records = records_folder(workflow, flow, new=new)
    with lock(records):
        records = records.resolve()
        (records / PAUSING).unlink(missing_ok=True)  # one that a killed run.py left behind
        start_records(workflow, flow, records, notes or [])
        previous_tag, runtime.RUN_TAG = runtime.RUN_TAG, str(records)
        sweep_start(records)
        if pause_after is not None:
            runtime.write_json(records / PAUSE_AFTER, {"round": pause_after, "at": now()})
        monitor = RunMonitor(records, limits_command(workflow, flow))
        announce = announce_pausing(records)
        runtime.WAITS.configure(records)
        runtime.INTERRUPT.listen(announce)
        previous_warn = runtime.WARN
        runtime.WARN = call_warner(records)
        configure_runtime(workflow)
        monitor.start()
        try:
            if runtime.INTERRUPT.is_set():  # a Ctrl+C that came before the walk began
                announce(runtime.INTERRUPT.reason())
            return walk(workflow, flow, records)
        finally:
            monitor.stop()
            runtime.WAITS.configure(None)
            runtime.INTERRUPT.unlisten(announce)
            runtime.WARN = previous_warn
            runtime.RUN_TAG = previous_tag
            (records / PAUSING).unlink(missing_ok=True)
            runtime.INTERRUPT.clear()  # a later run in this process starts clean


def sweep_start(records):
    """At every start of run.py, before anything runs (this also covers a run.py that crashed or
    was killed, and a Force stop): what an earlier run.py of this run left running is stopped
    (leftovers.sweep: what carries the run's MH_RUN, or was left behind in its records folder or
    in its sessions' temp folders, runtime.run_temps), and those temp folders are removed;
    leftovers.json in the records folder, with a warning when something had to be stopped."""
    temps = runtime.run_temps(records)
    if leftovers.supported():
        try:
            swept = leftovers.sweep(run=str(records), folders=[records, *temps])
        except Exception as error:  # noqa: BLE001 -- a start must never fail on a sweep.
            swept = {**leftovers.empty(), "errors": [f"the sweep failed: {error!r}"]}
        found = []  # (before runtime.WARN reaches the records: this file's warn writes them)
        runtime.note_leftovers(records, swept, "An earlier run.py of this run",
                               "the start of run.py", None, to=found)
        for text in found:
            warn(records, text, source="flow", where=str(records))
    for folder in temps:
        runtime.clear_temp(folder)


def walk(workflow, flow_name, records):
    """The walker: from the start node to `end`, step by step; a pause returns its record."""
    flow = workflow.flows[flow_name]
    counter = round_variable(flow)
    names, outputs, visits = {}, {}, Counter()
    node, name, shared = flow.get("start"), None, {}
    try:
        names = start_values(workflow, flow_name)
        if counter and not isinstance(names.get(counter), int):
            if counter in names:  # (a variable that is not there: the file's check said so)
                warn(records, f"flows.{flow_name}.variables.{counter} is not a whole number: it starts at 0 "
                              "(the first node with new_round makes round 1)", source="flow")
            names[counter] = 0  # the first node with new_round makes round 1
        while node != "end":
            spec = (flow.get("nodes") or {}).get(node)
            if not isinstance(spec, dict):
                raise steps.Blocked(f"flows.{flow_name}: the node {node} does not exist")
            name = None
            raise_round = spec.get("new_round")
            if raise_round:
                if planned_pause_due(records, names.get(raise_round)):
                    return pause(workflow, flow_name, records, "requested", names, node, None)
                names[raise_round] = int(names.get(raise_round) or 0) + 1
                outputs, visits = {}, Counter()
            for name in spec.get("steps") or []:
                step = workflow.steps.get(name)
                if not isinstance(step, dict):
                    raise steps.Blocked(f"node {node} names the step {name}, which is not under steps:")
                visits[name] += 1
                place = step_place(records, flow, names, name, visits[name], step)
                outputs[name] = run_step(workflow, records, flow_name, node, name, step, place, names, outputs, shared)
            name = None
            node = next_node(node, spec, workflow, names, outputs)
    except (steps.Blocked, FormulaError, OSError) as reason:
        return pause(workflow, flow_name, records, "blocked", names, node, name, reason)
    except runtime.InfrastructureError as reason:
        kind = "interrupted" if runtime.INTERRUPT.is_set() else "blocked"
        return pause(workflow, flow_name, records, kind, names, node, name, reason)
    except runtime.Interruption as reason:
        if reason.kind == "blocked":  # a safety guard found what only a person can fix (U3)
            return pause(workflow, flow_name, records, "blocked", names, node, name, steps.Blocked(reason.detail))
        return pause(workflow, flow_name, records, "interrupted", names, node, name, reason)
    except KeyboardInterrupt:
        # A second Ctrl+C: the process ends at once; what was saved stays, and now.json says so.
        pause(workflow, flow_name, records, "interrupted", names, node, name, None)
        raise
    return finish(workflow, flow_name, records, names, counter)


def run_step(workflow, records, flow_name, node, name, step, place, names, outputs, shared):
    """One step's outputs: read back from its marker when its work was done before, else run now.
    The marker is the commit point of the work: it is written the moment the kind returns, before
    `set` and `save`; a marker without `set` makes Continue work out only those again."""
    context = steps.Context(
        workflow=workflow,
        flow=flow_name,
        records=records,
        place=place,
        names=names,
        outputs=outputs,
        node=node,
        step_name=name,
        shared=shared,
    )
    kind = step.get("kind")
    if kind == "compute":  # pure: worked out at every visit, no marker
        if "if" in step and not formula(step["if"], context.scope(step)):
            return SKIPPED
        values = steps.compute_values(step, context)
        result = steps.kept_outputs(step, values)
        own = steps.with_lets(step, context.scope(step, own=values))
        changed = {key: formula(text, own) for key, text in (step.get("set") or {}).items()}
        if step.get("save"):
            place.folder.mkdir(parents=True, exist_ok=True)
            steps.save_files(step, place.folder, own)
        names.update(changed)
        return result
    marker = read_marker(place.marker)
    if marker is None:
        if "if" in step and not formula(step["if"], context.scope(step)):
            write_marker(
                place.marker,
                {
                    "status": "skipped",
                    "flow": flow_name,
                    "node": node,
                    "step": name,
                    "kind": kind,
                    "round": place.round,
                    "visit": place.visit,
                    "reason": f"if: {step['if']}",
                },
            )
            return SKIPPED
        if kind not in steps.KINDS:
            raise steps.Blocked(f"step {name}: {kind!r} is not a step kind ({', '.join(steps.KINDS)})")
        write_now(records, flow_name, names, node, name, place.round)
        write_index(records, workflow, flow_name)  # the run index says where the run is now
        started = now()
        result = steps.KINDS[kind](step, context)
        if kind == "for_each":  # before the marker: a Continue after a crash writes it again
            write_token_profiles(context, step)
        marker = write_marker(
            place.marker,
            {
                "status": "done",
                "flow": flow_name,
                "node": node,
                "step": name,
                "kind": kind,
                "round": place.round,
                "visit": place.visit,
                "started": started,
                "ended": now(),
                "outputs": result,
                "warnings": len(context.warnings),
            },
        )
    elif marker.get("status") == "skipped":
        return SKIPPED
    else:
        result = marker.get("outputs") or {}
        if "set" in marker:  # set and save were applied before
            names.update(marker["set"])
            return result
    own = steps.with_lets(step, context.scope(step, own=result))
    changed = {key: formula(text, own) for key, text in (step.get("set") or {}).items()}
    if step.get("save"):
        place.folder.mkdir(parents=True, exist_ok=True)
        steps.save_files(step, place.folder, own)
    names.update(changed)
    lets = {key: own[key] for key in (step.get("let") or {})}
    write_marker(place.marker, {**marker, "set": changed, **({"let": lets} if lets else {})})
    write_index(records, workflow, flow_name)
    return result


TOKEN_PROFILES = "token_profiles"  # <step folder>/token_profiles.md and .json: the round table


def write_token_profiles(context, step):
    """At the end of a for_each step whose items ran harnesses: <step folder>/token_profiles.md
    and token_profiles.json, the table of every run's token profile (tokenprofile.aggregate: per
    run its weighted tokens in all and their parts, per problem the spread of its runs). A run is
    the latest try of an inner run_harness step (the scored one), when it has a
    token_profile.json; items made by repeat() are grouped by their problem (base), and by
    problem and tag (base-c, base-i) when the step's items carry more than one repeat() tag (runs
    of different harnesses, such as a candidate's and an incumbent's). A private inner step's
    runs are left out of a step that is not private (its table would show them); a private
    for_each's table is in private/ with its folder. Best effort: a failure is a warning."""
    folder, private = context.place.folder, context.place.private
    try:
        harnesses = [inner.get("id") for inner in step.get("do") or []
                     if isinstance(inner, dict) and inner.get("kind") == "run_harness"
                     and isinstance(inner.get("id"), str)
                     and (private or not inner.get("private"))]
        items = steps.read_json_file(folder / "items.json")
        if not harnesses or not isinstance(items, list):
            return
        as_name = step.get("as") or "item"
        tags = {repeat_tag(item) for item in items}
        profiles, seen = [], set()
        for position, item in enumerate(items, 1):
            name = workflow_file.item_folder_name(as_name, item, position)
            if name.lower() in seen:
                continue  # left out of the for_each as well (steps.item_entries)
            seen.add(name.lower())
            group = item.get("base") if isinstance(item, dict) else None
            if isinstance(group, str) and len(tags) > 1 and repeat_tag(item):
                group = f"{group}-{repeat_tag(item)}"
            for harness in harnesses:
                tries = steps.numbered(folder / name, harness)
                if not tries or not (tries[-1] / "token_profile.json").is_file():
                    continue  # only the scored try: an older try's profile is not this run's
                profile = steps.read_json_file(tries[-1] / "token_profile.json")
                if isinstance(profile, dict) and "totals" in profile:
                    profiles.append((f"{name}/{tries[-1].name}", profile,
                                     group if isinstance(group, (str, int)) else None))
        if not profiles:
            return
        title = folder.relative_to(context.records).as_posix()
        tokenprofile.write_aggregate(profiles, folder, TOKEN_PROFILES, title)
    except Exception as error:  # noqa: BLE001 -- a table for the records must not stop the flow
        context.warn(f"The table of the token profiles ({folder / (TOKEN_PROFILES + '.md')}) was "
                     f"not written: {type(error).__name__}: {error}", where=str(folder))


def repeat_tag(item):
    """The tag of an item that repeat() made (id <base>-<tag><n>), else ""."""
    if not isinstance(item, dict) or not isinstance(item.get("base"), str):
        return ""
    identifier = str(item.get("id", ""))
    prefix = item["base"] + "-"
    return identifier[len(prefix):].rstrip("0123456789") if identifier.startswith(prefix) else ""


def planned_pause_due(records, number):
    """A planned "Pause after round N" (pause-after.json) is due at a round boundary of round
    `number` when number >= N and the next round has not begun (SPEC_v2 5.2): then the file is
    removed. A boundary that the walk replays never pauses."""
    planned = read_marker(records / PAUSE_AFTER)
    if not planned or not isinstance(planned.get("round"), int) or not isinstance(number, int):
        return False
    if number < planned["round"]:
        return False
    if (records / "rounds" / round_name(number + 1)).exists():
        return False
    (records / PAUSE_AFTER).unlink(missing_ok=True)
    return True


def write_now(records, flow, names, node, step, number):
    """now.json while a step works: running, with the round, node and step, and since when."""
    runtime.write_json(
        records / NOW,
        {
            "state": "running",
            "flow": flow,
            "round": number,
            "node": node,
            "step": step,
            "since": now(),
            "pid": os.getpid(),
        },
    )


def pause(workflow, flow, records, reason, names, node, step, error=None):
    """Pause the flow: now.json says why and what Continue does (SPEC_v2 5.7)."""
    counter = round_variable(workflow.flows[flow])
    number = names.get(counter) if counter else None
    after = None
    if isinstance(number, int):
        after = number if reason == "requested" else number - 1
    interruption, blocked = None, []
    if reason == "requested":
        message = f"Paused after round {after}, as planned. Continue goes on with round {after + 1}."
    elif reason == "interrupted":
        why = runtime.INTERRUPT.reason() or {}
        if isinstance(error, runtime.Interruption):
            why = {"kind": error.kind, "detail": error.detail, "at": why.get("at", now())}
        interruption = {"kind": why.get("kind", "stopped"), "detail": why.get("detail", ""), "at": why.get("at", now())}
        detail = f": {interruption['detail']}" if interruption["detail"] else ""
        message = f"Paused ({interruption['kind']}{detail}). Continue goes on from the records."
    else:
        words = getattr(error, "message", None) or str(error)
        message = f"Blocked: {words}"
        if not message.rstrip().endswith("."):
            message += "."
        if "Continue" not in message:
            message += " Fix it, then Continue runs that step again."
        items = getattr(error, "items", None) or []
        blocked = items or [{"step": step, "item": None, "message": words}]
    record = {
        "state": "paused",
        "reason": reason,
        "at": now(),
        "flow": flow,
        "round": number,
        "node": node,
        "step": step,
        "after_round": after,
        "message": message,
        "interruption": interruption,
        "blocked": blocked,
    }
    runtime.write_json(records / NOW, record)
    (records / PAUSING).unlink(missing_ok=True)
    try:
        write_index(records, workflow, flow)
    except (OSError, FormulaError, ValueError) as problem:
        warn(records, f"the run index was not written: {problem}", source="flow")
    print(f"{message} ({records})", flush=True)
    return {"state": "paused", "reason": reason, "message": message, "records": str(records)}


def finish(workflow, flow, records, names, counter):
    number = names.get(counter) if counter else None
    if isinstance(number, int):
        for later in round_folders(records):
            if later > number:
                warn(
                    records,
                    f"rounds/{round_name(later)} holds records of a round this walk did not reach "
                    f"(it ended with round {number}; was rounds lowered?): they stay",
                    source="flow",
                    where=str(records / "rounds" / round_name(later)),
                )
    runtime.write_json(
        records / NOW,
        {"state": "finished", "at": now(), "flow": flow, "round": number, "variables": plain(names)},
    )
    try:
        write_index(records, workflow, flow)
    except (OSError, FormulaError, ValueError) as problem:
        warn(records, f"the run index was not written: {problem}", source="flow")
    message = f"Finished: the flow {flow} reached its end" + (f" (round {number})." if number is not None else ".")
    print(f"{message} ({records})", flush=True)
    return {"state": "finished", "reason": None, "message": message, "records": str(records)}


# --- What a start does first ------------------------------------------------------------------------


def start_records(workflow, flow, records, notes):
    """now.json says running; run.json is written once; the copy of the workflow file and its
    note; the file's warnings that concern this flow (workflow.flow_notes); the warnings about the
    folder (a run of the old format, files that are not a run's, a run the web UI cancelled) and
    about other running flows."""
    spec = workflow.flows[flow]
    old = old_format(records)
    cancelled = cancel_marker(records)
    if old is not None:
        words = dict(folder=shown_path(records), state=old, setting=records_setting(workflow, flow))
        warn(records, OLD_FORMAT.format(**words), source="flow")
    elif not holds_run(records):
        others = sorted(path.name for path in records.iterdir() if path.name not in STATE_FILES)
        if others:
            shown_names = ", ".join(others[:10]) + (", ..." if len(others) > 10 else "")
            warn(
                records,
                f"{shown_path(records)} holds files that are not the records of a run ({shown_names}): "
                "the run starts there, and they stay as they are",
                source="flow",
            )
    elif cancelled is not None and not spec.get("new_folder_each_start"):
        # Cancel ended this run for good, but run.py was asked to continue it: it does, and says so.
        at = f" at {cancelled['at']}" if cancelled.get("at") else ""
        text = CANCELLED_RUN.format(at=at, setting=records_setting(workflow, flow))
        warn(records, text, source="flow")
    if old is None and not holds_run(records) and not spec.get("new_folder_each_start"):
        for folder, state in old_runs_next_to(records):
            warn(
                records,
                OLD_NEXT_TO_IT.format(
                    old=shown_path(folder), state=state, folder=shown_path(records), config=shown_path(workflow.path)
                ),
                source="flow",
            )
    runtime.write_json(
        records / NOW,
        {
            "state": "running",
            "flow": flow,
            "round": None,
            "node": spec.get("start"),
            "step": None,
            "since": now(),
            "pid": os.getpid(),
        },
    )
    if old is None and not (records / RUN).exists():
        runtime.write_json(
            records / RUN,
            {
                "version": 2,
                "id": uuid.uuid4().hex,
                "flow": flow,
                "workflow": str(Path(os.path.abspath(workflow.path))),
                "created": now(),
            },
        )
    previous, lines = take_snapshot(workflow, records)
    if lines:
        runtime.note(change_note(previous, lines))
    for text in step_changes(workflow, flow, previous, records):
        warn(records, text, source="flow")
    seen = set()
    # The file's warnings about what this flow uses, and the file-wide ones (run.py check lists
    # them all): not those about another flow's steps and models.
    for note in workflow_file.flow_notes(workflow, flow, notes):
        key = (note.text, getattr(note, "where", ""), getattr(note, "line", None))
        if key in seen:
            continue
        seen.add(key)
        warn(records, note.text, source="file", where=getattr(note, "where", "") or "", line=getattr(note, "line", None))
    # (Another run.py that uses the same folders is warned about when a step that uses them
    # starts: steps.get_ready and steps.trash_step.)
    write_index(records, workflow, flow)


def configure_runtime(workflow):
    """runtime's mechanics from the YAML's runner section."""
    runtime.configure(
        runner_value(workflow, "retries"),
        runner_value(workflow, "codex_settings"),
        list(runner_value(workflow, "network_sites")),
        dict(runner_value(workflow, "claude_env")),
        float(runner_value(workflow, "copy_limit_mb")),
        sandbox=bool(runner_value(workflow, "sandbox")),
        codex_sub_agents=runner_value(workflow, "codex_sub_agents"),
        cli_transport_sandbox=runner_value(workflow, "cli_transport_sandbox"),
    )


def call_place(where):
    """The round, step and item that a call's folder names: .../rounds/NN/<step>/call-NNN, or
    .../rounds/NN/<step>/problem_<item>/... (under private/ too); {} when it names none."""
    parts = Path(str(where or "")).parts
    for index in range(len(parts) - 2, -1, -1):
        if parts[index] == "rounds" and parts[index + 1].isdigit():
            place = {"round": int(parts[index + 1])}
            rest = parts[index + 2:]
            if rest:
                place["step"] = rest[0].split("-")[0] if rest[0][-1:].isdigit() else rest[0]
            if len(rest) > 1 and rest[1].startswith("problem_"):
                place["item"] = rest[1][len("problem_"):]
            return place
    return {}


def call_warner(records):
    """runtime.WARN while a flow runs: a finding of a CLI call becomes a flow warning, placed in
    its round, step and item by its folder when the finding does not say (call_place)."""

    def warner(text, where=None):
        position = where if isinstance(where, dict) else {}
        place = {key: position.get(key) for key in ("line", "round", "node", "step", "item")}
        if place["round"] is None:
            found = call_place(position.get("where"))
            place.update({key: value for key, value in found.items() if place.get(key) is None})
        warn(
            records,
            text,
            source=position.get("source", "call"),
            where=position.get("where", "") or "",
            **place,
        )

    return warner


# --- Other flows that run at the same time (SPEC_v2 8.6) --------------------------------------------


def step_folders(workflow, flow, sections):
    """{step: (reads, writes)} of the steps of a flow that touch folders: an ask's reads, writes
    and working folder, a trash step's folder. Formulas that need more than the sections are
    left out."""
    found = {}
    for node in (workflow.flows[flow].get("nodes") or {}).values():
        for name in (node or {}).get("steps") or []:
            step = workflow.steps.get(name) or {}
            reads, writes = [], []

            def paths(values):
                result = []
                for value in values:
                    try:
                        result.append(as_path(workflow, formula(value, sections)))
                    except (FormulaError, steps.Blocked):
                        pass
                return result

            if step.get("kind") == "ask":
                reads = paths(step.get("reads") or [])
                writes = paths(step.get("writes") or [])
                if step.get("workspace") is not None:
                    writes += paths([step["workspace"]])
            elif step.get("kind") == "trash":
                writes = paths([step.get("folder")])
            if reads or writes:
                found[name] = (reads, writes)
    return found


def overlaps(one, other):
    one, other = Path(one), Path(other)
    return one == other or one in other.parents or other in one.parents


def running_elsewhere_warnings(workflow, flow, records, step_name=None):
    """Warnings about other running flows (another run.py holds their lock) that write a folder
    this flow (or this step) reads or writes, or read one it writes (SPEC_v2 8.1, 8.6): one per
    other run and step of mine, naming every step of the other flow that touches it."""
    sections = dict(workflow.sections)
    mine = step_folders(workflow, flow, sections)
    if step_name is not None:
        mine = {step_name: mine[step_name]} if step_name in mine else {}
    if not mine:
        return []
    texts = []
    for other in workflow.flows:
        spec = workflow.flows[other]
        try:
            base = as_path(workflow, formula(spec.get("records"), sections))
        except (FormulaError, steps.Blocked):
            continue
        folders = sessions(base) if spec.get("new_folder_each_start") else [base]
        theirs = step_folders(workflow, other, sections)
        for folder in folders:
            if Path(folder).resolve() == Path(records).resolve():
                continue
            holder = lock_holder(folder)
            if holder is None:
                continue
            for my_step, (my_reads, my_writes) in mine.items():
                steps_found, paths = [], []
                for their_step, (their_reads, their_writes) in theirs.items():
                    touched = [
                        path
                        for path in their_writes
                        if any(overlaps(path, mine_path) for mine_path in my_reads + my_writes)
                    ]
                    touched += [
                        path
                        for path in their_reads
                        if any(overlaps(path, mine_path) for mine_path in my_writes)
                    ]
                    if touched:
                        steps_found.append(their_step)
                        paths += [path for path in touched if path not in paths]
                if steps_found:
                    named = (f"its steps {', '.join(steps_found[:-1])} and {steps_found[-1]}"
                             if len(steps_found) > 1 else f"its step {steps_found[0]}")
                    texts.append(
                        f"another run.py (pid {holder['pid']}) runs the flow {other} in "
                        f"{shown_path(folder)}: {named} read or write {shown_path(paths[0])}, "
                        f"which the step {my_step} here also uses: if they overlap, it may see "
                        "the other's half-done work"
                    )
    return list(dict.fromkeys(texts))


# --- The run index (SPEC_v2 6.4) -------------------------------------------------------------------


def nodes_in_order(flow):
    """The flow's nodes in the order a walk from `start` first meets them, then the others."""
    nodes = flow.get("nodes") or {}
    order, waiting = [], [flow.get("start")]
    while waiting:
        node = waiting.pop(0)
        if node in order or node not in nodes:
            continue
        order.append(node)
        arrows = (nodes[node] or {}).get("next")
        if isinstance(arrows, str):
            waiting.append(arrows)
        else:
            waiting += [choice.get("go") for choice in arrows or [] if isinstance(choice, dict)]
    return order + [node for node in nodes if node not in order]


def flow_steps(workflow, flow):
    """The node-level step names of a flow, in walk order (each once)."""
    names = []
    spec = workflow.flows[flow]
    for node in nodes_in_order(spec):
        for name in (spec["nodes"][node] or {}).get("steps") or []:
            if name not in names:
                names.append(name)
    return names


def item_index(step, names):
    """The `index` values of one item (its public outputs only: the index is readable by every
    session); a value that cannot be worked out is none."""
    values = {}
    for column, text in (step.get("index") or {}).items():
        try:
            values[column] = formula(text, names)
        except FormulaError:
            values[column] = None
    return values


def write_index(records, workflow, flow):
    """rounds/index.json and rounds/index.md of a flow with rounds: per round, the folders of its
    finished steps, the summaries of its for_each steps and what its steps set; per item of a
    for_each with `index`, its values in every round. Built from the YAML and the markers only."""
    spec = workflow.flows[flow]
    counter = round_variable(spec)
    if not counter:
        return
    rounds_folder = records / "rounds"
    rounds_folder.mkdir(parents=True, exist_ok=True)
    names = [name for name in flow_steps(workflow, flow) if not (workflow.steps.get(name) or {}).get("private")]
    rows, tables, other, first_sha = [], {}, {}, {}
    for number in round_folders(records):
        row = {"round": number, "steps": {}, "summary": {}, "set": {}}
        for name in names:
            step = workflow.steps.get(name) or {}
            visit = 1
            while True:
                place = step_place(records, spec, {counter: number}, name, visit, step)
                marker = read_marker(place.marker)
                if marker is None:
                    break
                visit += 1
                if marker.get("status") != "done":
                    continue
                stem = place.folder.name
                row["steps"][stem] = place.folder.relative_to(rounds_folder).as_posix()
                row["set"].update(marker.get("set") or {})
                outputs = marker.get("outputs") or {}
                if step.get("kind") == "for_each":
                    row["summary"][stem] = outputs
                else:
                    short = {}
                    for key, value in outputs.items():
                        if isinstance(value, str) and value.startswith(str(rounds_folder) + os.sep):
                            value = Path(value).relative_to(rounds_folder).as_posix()  # 10/handover
                        if isinstance(value, (int, float, bool)) or (isinstance(value, str) and len(value) <= 100):
                            short[key] = value
                    if short:
                        other.setdefault(stem, {})[str(number)] = short
                if step.get("kind") == "for_each" and step.get("index"):
                    table = tables.setdefault(
                        stem, {"columns": list(step["index"]), "as": step.get("as") or "item", "items": {}}
                    )
                    index_round(records, place.folder, rounds_folder, step, number, table, first_sha)
        if row["steps"]:  # a round with no finished step yet (its first is running) has no row
            rows.append(row)
    now_record = read_marker(records / NOW) or {}
    plan = plan_next(workflow, flow, records)
    index = {
        "flow": flow,
        "records": str(records),
        "rounds_folder": str(rounds_folder),
        "written": now(),
        "state": {**now_record, "next": plan.get("next")},
        "rounds": rows,
        "tables": tables,
        "other": other,
        "warnings": count_warnings(records),
    }
    runtime.write_json(rounds_folder / "index.json", index)
    steps.write_text(rounds_folder / "index.md", index_markdown(index, names, workflow, flow))


def index_round(records, folder, rounds_folder, step, number, table, first_sha):
    """One round of a for_each's items x rounds table, from its items.json and item markers."""
    items = steps.read_json_file(folder / "items.json")
    if not isinstance(items, list):
        return
    as_name = step.get("as") or "item"
    for position, item in enumerate(items, 1):
        name = workflow_file.item_folder_name(as_name, item, position)
        item_id = str(item["id"]) if isinstance(item, dict) and "id" in item else f"{position:03d}"
        marker = read_marker(folder / f"{name}.json")
        cell = {"folder": (folder / name).relative_to(rounds_folder).as_posix()}
        sha = item.get("sha256") if isinstance(item, dict) else None
        if sha:
            cell["sha256"] = sha
            first_sha.setdefault(item_id, sha)
            if first_sha[item_id] != sha:
                cell["text_changed"] = True
        if marker is not None and marker.get("status") == "done":
            names = {as_name: item}
            names.update(marker.get("outputs") or {})
            for skipped in marker.get("skipped") or []:
                names[skipped] = SKIPPED
            cell.update(item_index(step, names))
        elif (folder / name / "failed.json").is_file():
            cell["state"] = "could not finish"
        else:
            cell["state"] = "not finished"
        table["items"].setdefault(item_id, {})[str(number)] = cell


def index_markdown(index, names, workflow, flow):
    """index.md: the same as index.json, as tables a person (or a model) reads."""
    records = Path(index["records"])
    state = index["state"]
    lines = [f"# Run index: {shown_path(records)} (flow {flow})", ""]
    lines.append(f"Written {index['written'][:16].replace('T', ' ')}. {state_words(state, workflow, flow)}")
    lines.append(f"Paths are relative to {index['rounds_folder']}. Warnings: {index['warnings']} (see the web UI).")
    lines += ["", "## Rounds"]
    summary_keys = []
    for row in index["rounds"]:
        for stem, outputs in row["summary"].items():
            for key in outputs:
                if isinstance(outputs[key], dict):
                    continue  # a by: figure (one per problem): in index.json, too wide for the table
                label = key if len(row["summary"]) == 1 else f"{stem}.{key}"
                if label not in summary_keys:
                    summary_keys.append(label)
    step_columns = []
    for row in index["rounds"]:
        for stem in row["steps"]:
            if stem not in step_columns:
                step_columns.append(stem)
    set_keys = []
    for row in index["rounds"]:
        for key in row["set"]:
            if isinstance(row["set"][key], dict):
                continue  # a mapping (the seed's cost per problem): in index.json only
            if key not in set_keys:
                set_keys.append(key)
    header = ["round", *step_columns, *summary_keys, *[f"set {key}" for key in set_keys]]
    lines.append("| " + " | ".join(header) + " |")
    lines.append("|" + "---|" * len(header))
    for row in index["rounds"]:
        cells = [str(row["round"])]
        cells += [row["steps"].get(stem, "-") for stem in step_columns]
        for label in summary_keys:
            stem, _, key = label.rpartition(".") if "." in label and len(row["summary"]) > 1 else ("", "", label)
            outputs = row["summary"].get(stem) if stem else next(iter(row["summary"].values()), {})
            value = (outputs or {}).get(key, "-")
            cells.append(table_value(value))
        cells += [table_value(row["set"].get(key, "-")) for key in set_keys]
        lines.append("| " + " | ".join(cells) + " |")
    numbers = [row["round"] for row in index["rounds"]]
    for stem, table in index["tables"].items():
        lines += ["", f"## {stem}: {', '.join(table['columns'])}"]
        lines.append("| " + " | ".join([table["as"], *[f"round {n}" for n in numbers]]) + " |")
        lines.append("|" + "---|" * (1 + len(numbers)))
        for item_id in sorted(table["items"]):
            cells = [item_id]
            for number in numbers:
                cell = table["items"][item_id].get(str(number))
                if cell is None:
                    cells.append("-")
                    continue
                if "state" in cell:
                    text = f"({cell['state']})"
                else:
                    text = ", ".join(table_value(cell.get(column)) for column in table["columns"])
                if cell.get("text_changed"):
                    text += " (text changed)"
                cells.append(text)
            lines.append("| " + " | ".join(cells) + " |")
    if index["other"]:
        lines += ["", "## Other steps"]
        for stem, by_round in index["other"].items():
            for number, values in by_round.items():
                shown_values = "; ".join(f"{key}: {table_value(value)}" for key, value in values.items())
                lines.append(f"- round {number}, {stem}: {shown_values}")
    return "\n".join(lines) + "\n"


def table_value(value):
    if value is None:
        return "none"
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value).replace("|", "\\|").replace("\n", " ")


def where_words(workflow, flow, place):
    """A place of the flow in words: "round 2, Propose (proposal)" ({round, node, step}; the
    round and the step may be missing)."""
    nodes = workflow.flows[flow].get("nodes") or {}
    title = (nodes.get(place.get("node")) or {}).get("title") or place.get("node") or ""
    step = f" ({place['step']})" if place.get("step") else ""
    head = f"round {place['round']}, " if place.get("round") is not None else ""
    return f"{head}{title}{step}"


def state_words(state, workflow, flow):
    """The flow's state in one sentence, for the index and the console."""
    then = f"; next: {where_words(workflow, flow, state['next'])}" if state.get("next") else ""
    if state.get("state") == "paused":
        if state.get("after_round") is not None:
            return f"Paused after round {state['after_round']}{then}."
        return f"Paused{then}."
    if state.get("state") == "running":
        return f"Running {where_words(workflow, flow, state)}.".replace("Running .", "Running.")
    if state.get("state") == "finished":
        return f"Finished (round {state.get('round')})."
    return f"Not started{then}."


# --- What Continue does next (a dry replay of the records) -----------------------------------------


def plan_next(workflow, flow_name, records):
    """Where Continue would begin real work: the walk replayed over the markers without running
    anything. {"next": {round, node, step} or None, "end": bool, "error": None or text}."""
    flow = workflow.flows[flow_name]
    counter = round_variable(flow)
    try:
        names = start_values(workflow, flow_name)
        if counter and not isinstance(names.get(counter), int):
            names[counter] = 0
        outputs, visits = {}, Counter()
        node = flow.get("start")
        for _ in range(100000):
            if node == "end":
                return {"next": None, "end": True, "error": None}
            spec = (flow.get("nodes") or {})[node]
            if spec.get("new_round"):
                names[spec["new_round"]] = int(names.get(spec["new_round"]) or 0) + 1
                outputs, visits = {}, Counter()
            for name in spec.get("steps") or []:
                step = workflow.steps[name]
                visits[name] += 1
                place = step_place(records, flow, names, name, visits[name], step)
                context = steps.Context(
                    workflow=workflow, flow=flow_name, records=records, place=place, names=names,
                    outputs=outputs, node=node, step_name=name,
                )
                if step.get("kind") == "compute":
                    if "if" in step and not formula(step["if"], context.scope(step)):
                        outputs[name] = SKIPPED
                        continue
                    values = steps.compute_values(step, context)
                    own = steps.with_lets(step, context.scope(step, own=values))
                    names.update({key: formula(text, own) for key, text in (step.get("set") or {}).items()})
                    outputs[name] = steps.kept_outputs(step, values)
                    continue
                marker = read_marker(place.marker)
                if marker is None:
                    if "if" in step and not formula(step["if"], context.scope(step)):
                        outputs[name] = SKIPPED
                        continue
                    return {"next": {"round": place.round, "node": node, "step": name}, "end": False, "error": None}
                if marker.get("status") == "skipped":
                    outputs[name] = SKIPPED
                    continue
                if "set" not in marker and step.get("set"):
                    return {"next": {"round": place.round, "node": node, "step": name}, "end": False, "error": None}
                outputs[name] = marker.get("outputs") or {}
                names.update(marker.get("set") or {})
            node = next_node(node, spec, workflow, names, outputs)
    except (steps.Blocked, FormulaError, KeyError, TypeError, ValueError) as error:
        return {"next": None, "end": False, "error": getattr(error, "message", None) or str(error)}
    return {"next": None, "end": False, "error": "the walk does not reach end"}


# --- run.py check (SPEC_v2 5.8, 11.9) ---------------------------------------------------------------


def flow_status(workflow, flow, records, plan, rounds):
    """One line about a flow's records folder: its state and what Continue does next. For a run
    that the web UI cancelled, when no run.py works on it: when it was cancelled, how far it got,
    and that a new run needs a new records folder."""
    label = shown_path(records)
    old = old_format(records)
    if old is not None:
        setting = records_setting(workflow, flow)
        return f"{label}: " + OLD_FORMAT.format(folder=label, state=old, setting=setting)
    state = read_marker(records / NOW)
    nodes = workflow.flows[flow].get("nodes") or {}
    nxt = plan.get("next")
    words = ""
    if nxt:
        title = (nodes.get(nxt["node"]) or {}).get("title") or nxt["node"]
        if nxt.get("round") is not None:
            words = f"Continue runs round {nxt['round']}: {title} ({nxt['step']})"
        else:
            words = f"Continue runs {title} ({nxt['step']})"
    of = f" of {rounds}" if rounds else ""
    if state is None:
        return f"{label}: no run yet; Start begins with {words.replace('Continue runs ', '')}" if words else f"{label}: no run yet"
    holder = lock_holder(records)
    if state.get("state") == "running" and holder is not None:
        return f"{label}: running (pid {holder['pid']}): round {state.get('round')}, {state.get('node')} ({state.get('step')})"
    cancelled = cancel_marker(records)
    if cancelled is not None:
        at = f" {cancelled['at']}" if cancelled.get("at") else ""
        over = rounds_over(state)
        after = f" (after round {over}{of})" if over is not None else ""
        setting = records_setting(workflow, flow)
        return f"{label}: cancelled{at}{after}; a new run needs a new records folder ({setting})"
    if state.get("state") == "finished" and plan.get("end"):
        return f"{label}: finished (round {state.get('round')}{of})"
    if state.get("state") == "paused" and state.get("after_round") is not None:
        head = f"{label}: paused after round {state['after_round']}{of}"
    elif state.get("state") == "paused":
        head = f"{label}: paused ({state.get('reason')})"
    elif state.get("state") == "running":
        head = f"{label}: stopped while running (no run.py holds it now)"
    else:
        head = f"{label}: {state.get('state')}"
    if plan.get("error"):
        return f"{head}; Continue is blocked: {plan['error']}"
    if plan.get("end"):
        return f"{head}; Continue reaches the end"
    return f"{head}; {words}" if words else head


def warning_dict(text, where="", line=None, flows=None):
    """A warning as `check --json` lists it: `flows`, the flows it concerns (check fills it)."""
    return {"text": text, "where": where, "line": line, "flows": list(flows or [])}


class StepPlaceholder(dict):
    """The outputs of a step that has not run, as `check` counts items: every output is the text
    <step>.<output> (an items formula may pass, say, the frozen harness's folder to its items:
    what it is does not change how many there are)."""

    def __init__(self, name):
        super().__init__()
        self.name = name

    def __contains__(self, key):
        return True

    def __getitem__(self, key):
        return f"<{self.name}.{key}>"

    def get(self, key, default=None):
        return self[key]


def items_count(workflow, flow, warnings):
    """{step: {count, formula, folder}} of the flow's for_each steps, as the problem folders are
    now; what could not be worked out is a warning. An earlier step's outputs are placeholders
    (StepPlaceholder)."""
    found = {}
    try:
        names = {**workflow.sections, **start_values(workflow, flow)}
    except FormulaError:
        return found
    for step_name in workflow.steps:
        names.setdefault(step_name, StepPlaceholder(step_name))
    for name in flow_steps(workflow, flow):
        step = workflow.steps.get(name) or {}
        if step.get("kind") != "for_each":
            continue
        notes = []
        try:
            items = formula(step.get("items"), names, notes)
        except FormulaError as error:
            warnings.append(warning_dict(f"step {name}: items: {error}", f"steps.{name}.items"))
            continue
        warnings.extend(warning_dict(*note) for note in notes)
        first = items[0] if isinstance(items, list) and items and isinstance(items[0], dict) else {}
        folder = str(Path(first["file"]).parent) if first.get("file") else None
        count = len(items) if isinstance(items, list) else None
        # The problems among them: an item made by repeat() stands for its base; only the items
        # of the first item's folder count (assign() may join lists of several folders).
        problems = None
        if isinstance(items, list):
            problems = len({
                item.get("base", item.get("id")) for item in items
                if isinstance(item, dict)
                and (folder is None or str(Path(item.get("file") or "").parent) == folder)
            })
        found[name] = {"count": count, "problems": problems, "formula": step.get("items"),
                       "folder": folder}
    return found


def calls_per_round(workflow, flow, counts):
    """The model calls one round of the flow makes, from its steps (for the Start dialog)."""
    calls = []
    for name in flow_steps(workflow, flow):
        step = workflow.steps.get(name) or {}
        if step.get("kind") == "ask":
            what = "session" if step.get("tools") else "call"
            calls.append({"step": name, "model": step.get("model"),
                          "count": int(step.get("attempts", 1) or 1), "what": what})
        if step.get("kind") != "for_each":
            continue
        items = (counts.get(name) or {}).get("count") or 0
        for inner in step.get("do") or []:
            label = f"{name}.{inner.get('id')}"
            if inner.get("kind") == "run_harness":
                calls.append({"step": label, "models": list(inner.get("models") or []),
                              "count": items, "what": "harness run"})
            elif inner.get("kind") == "ask":
                attempts = int(inner.get("attempts", 1) or 1)
                entry = {"step": label, "model": inner.get("model"), "count": items * attempts,
                         "what": "call"}
                if attempts > 1:
                    entry.update(up_to=True, per_item=attempts)
                calls.append(entry)
    return calls


def flow_entry(workflow, flow, warnings):
    """What `check --json` says of one flow (flows.<name>): its dry walk, its records folder's
    state, `cancelled` (the marker of the web UI's Cancel, or None) and what Continue does next,
    for a cancelled run too (run.py can still continue it). Warnings it finds are added to
    `warnings`."""
    spec = workflow.flows[flow]
    walk, walk_notes = workflow_file.dry_walk(workflow, flow)
    warnings.extend(warning_dict(*note) for note in walk_notes)
    numbers = [number for _, number in walk if isinstance(number, int)]
    entry = {
        "records": None,
        "new_folder_each_start": bool(spec.get("new_folder_each_start")),
        "state": None,
        "cancelled": None,
        "format": None,
        "rounds": max(numbers) if numbers else None,
        "next": None,
        "walk": [[node, number] for node, number in walk],
        "summary": workflow_file.walk_text(workflow, flow, walk),
        "status": "",
        "changed_since_last_start": [],
        "sessions": [],
        "old_format_next_to_it": None,
        "items": {},
    }
    try:
        formula_text = spec.get("records")
        base = as_path(workflow, formula(formula_text, dict(workflow.sections)), f"flows.{flow}.records")
    except (FormulaError, steps.Blocked) as error:
        entry["status"] = f"its records folder cannot be worked out: {getattr(error, 'message', error)}"
        return entry
    entry["records"] = str(base)
    folder = base
    if spec.get("new_folder_each_start"):
        found = sessions(base)
        entry["sessions"] = [{"folder": str(path), "state": session_state(path)} for path in found]
        unfinished = [path for path in found if session_state(path) not in ("finished", "abandoned")]
        folder = unfinished[-1] if unfinished else None
    if folder is None:
        entry["status"] = f"{shown_path(base)}: no unfinished session; `run.py {flow}` starts a new one"
        return entry
    plan = plan_next(workflow, flow, folder)
    old = old_format(folder)
    entry["state"] = read_marker(folder / NOW)
    entry["cancelled"] = cancel_marker(folder)
    entry["format"] = 2 if holds_run(folder) else (1 if old is not None else None)
    entry["next"] = plan.get("next")
    entry["status"] = flow_status(workflow, flow, folder, plan, entry["rounds"])
    previous = newest_snapshot(folder)
    if previous is not None:
        entry["changed_since_last_start"] = changes_since(workflow, previous)
        for words in step_changes(workflow, flow, previous, folder):
            warnings.append(warning_dict(words, f"flows.{flow}.nodes"))
    where = f"flows.{flow}.records"
    if old is not None:
        words = dict(folder=shown_path(folder), state=old, setting=records_setting(workflow, flow))
        warnings.append(warning_dict(OLD_FORMAT.format(**words), where))
    elif not holds_run(folder) and not spec.get("new_folder_each_start"):
        for other, state in old_runs_next_to(folder):
            entry["old_format_next_to_it"] = str(other)
            warnings.append(warning_dict(OLD_NEXT_TO_IT.format(
                old=shown_path(other), state=state, folder=shown_path(folder),
                config=shown_path(workflow.path)), where))
    return entry


def codex_notes(workflow):
    """check's warnings about the Codex of codex-cli-v1 harness runs: each base model of a
    run_harness step with api codex-cli-v1, resolved as cli_episode.CliEpisode resolves it when a
    run starts, its Codex (cli_environment.resolve) and, with the OS sandbox, the harness's
    `codex sandbox` launcher (cli_environment.sandbox_command). What fails would stop every run of
    the step as it starts: a warning, never a refusal. Nothing is started, no model is called.
    (2026-10-16: a Continue from a web UI whose PATH named a Codex shell wrapper failed every run
    of round 2, after a check without a warning.)"""
    places = {}
    for where, step in workflow_file.every_step(workflow):
        names = step.get("models")
        if (step.get("kind") == "run_harness" and step.get("api") == "codex-cli-v1"
                and isinstance(names, list) and len(names) == 1 and isinstance(names[0], str)):
            places.setdefault(names[0], []).append(where)
    sandbox = bool(runner_value(workflow, "sandbox")) and runtime.sandbox_available()
    found = []
    for name, steps_using in places.items():
        model = (workflow.models or {}).get(name)
        if isinstance(model, dict) and isinstance(model.get("fixed_settings"), dict):
            where = f"models.{name}"
            try:
                FixedPolicy({**model, "fixed_settings": {}})  # the model's own settings first
                where = f"models.{name}.fixed_settings"
                FixedPolicy(model)  # as cli_episode.CliEpisode builds it when a run starts
            except Exception as error:  # noqa: BLE001 -- a warning, never a failure of the check
                found.append(workflow_file.Note(
                    f"{where}: a codex-cli-v1 harness run cannot take it ({error}): every run of "
                    f"{', '.join(steps_using)} fails as it starts", where,
                    workflow.near_line(where)))
        command = model.get("command") if isinstance(model, dict) else None
        if (not isinstance(model, dict) or model.get("backend") != "codex"
                or not workflow_file.is_text_list(command) or not command
                or shutil.which(command[0]) is None):
            continue  # workflow.check warns about these (check_run_harness, check_model)
        what = "its Codex"
        try:
            resolved = cli_environment.resolve({**model, "name": name})
            if sandbox:
                what = "the harness's `codex sandbox` launcher"
                cli_environment.sandbox_command(resolved)
        except Exception as error:  # noqa: BLE001 -- a warning, never a failure of the check
            where = f"models.{name}.command"
            found.append(workflow_file.Note(
                f"{where}: a codex-cli-v1 harness run cannot resolve {what} "
                f"({type(error).__name__}: {error}): every run of {', '.join(steps_using)} "
                "fails as it starts and the step blocks; give the native Codex executable's path",
                where, workflow.near_line(where)))
    return found


def check(workflow, notes):
    """What `run.py check --json` prints (the web UI's /api/plan): the warnings, what changed
    since the last start, every flow's dry walk, its records folder's state and what Continue
    does next, the items of today and the calls of a round. Writes nothing, calls no model. Each
    warning names the flows it concerns: a note about the file, those whose start records it
    (workflow.flow_notes: every flow for a file-wide one); a warning about a flow's walk, folder or
    items, that flow. The notes include codex_notes: Codex as a codex-cli-v1 harness run resolves
    it."""
    notes = [*notes, *codex_notes(workflow)]
    kept = {
        flow: {
            (note.text, getattr(note, "where", ""), getattr(note, "line", None))
            for note in workflow_file.flow_notes(workflow, flow, notes)
        }
        for flow in workflow.flows
    }
    warnings = [
        warning_dict(*note, flows=[flow for flow in workflow.flows if tuple(note) in kept[flow]])
        for note in notes
    ]
    result = {
        "ok": True,
        "error": None,
        "workflow": str(Path(os.path.abspath(workflow.path))),
        "version": (workflow.data or {}).get("version"),
        "warnings": warnings,
        "changed_since_last_start": [],
        "flows": {},
        "problems": {"count": None, "folder": None},
        "calls": {"per_round": []},
    }
    for flow in workflow.flows:
        found = []
        entry = flow_entry(workflow, flow, found)
        result["flows"][flow] = entry
        result["changed_since_last_start"] = result["changed_since_last_start"] or entry["changed_since_last_start"]
        if entry["records"] is not None:
            counts = items_count(workflow, flow, found)
            entry["items"] = counts
        warnings.extend({**warning, "flows": [flow]} for warning in found)
        if entry["records"] is None:
            continue
        if counts and result["problems"]["count"] is None:
            first = next(iter(counts.values()))
            # The problems (an item made by repeat() stands for its base): the items of each
            # step are in flows.<flow>.items.
            result["problems"] = {"count": first.get("problems", first["count"]),
                                  "folder": first["folder"]}
        result["calls"]["per_round"] = result["calls"]["per_round"] or calls_per_round(workflow, flow, counts)
    unique = {}
    for warning in warnings:  # one entry per warning, with every flow it concerns
        key = (warning["text"], warning["where"], warning["line"])
        if key in unique:
            flows = unique[key]["flows"]
            unique[key]["flows"] = flows + [flow for flow in warning["flows"] if flow not in flows]
        else:
            unique[key] = dict(warning)
    result["warnings"] = list(unique.values())
    return result


# --- The monitor and the limits command (moved from v1 run.py) --------------------------------------


def limits_command(workflow, flow):
    """The Codex command whose app-server reads the weekly limit: the first Codex model the flow
    uses (its steps' models, in walk order); None without one."""
    for name in flow_steps(workflow, flow):
        step = workflow.steps.get(name) or {}
        found = []
        if step.get("kind") == "ask":
            found.append(step.get("model"))
        for inner in [step, *(step.get("do") or [])]:
            if inner.get("kind") == "run_harness":
                found += list(inner.get("models") or [])
            elif inner.get("kind") == "ask" and inner is not step:
                found.append(inner.get("model"))
        for model_name in found:
            model = (workflow.models or {}).get(model_name)
            if isinstance(model, dict) and model.get("backend") == "codex" and model.get("command"):
                return list(model["command"])
    return None


class RunMonitor:
    """<records>/monitor.jsonl while a flow runs: a line per memory sample (every
    resources.RESOURCE_INTERVAL seconds) with the run's resident memory per running episode, the
    controller's, their sum, the newest Codex weekly-limit reading (refreshed every LIMITS_EVERY
    seconds; null once it is stale) and the calls that wait to be tried again. Also writes
    <records>/limits_baseline.json from the first reading when there is none. Never fails a run."""

    def __init__(self, records, command):
        self.records = Path(records)
        self.command = command
        self.started = time.time()
        self.limit = None
        self.limit_at = None
        self.halt = threading.Event()
        self.thread = None

    def start(self):
        try:
            self.thread = threading.Thread(target=self.read_limits, name="limits", daemon=True)
            self.thread.start()
            resources.SAMPLER.listen(self.sample)
        except Exception as error:  # noqa: BLE001 -- a monitor must never stop the run
            runtime.note(f"Warning: run monitor not started: {error}")

    def stop(self):
        try:
            resources.SAMPLER.unlisten(self.sample)
            self.halt.set()
            if self.thread is not None:
                self.thread.join(timeout=3)
        except Exception:  # noqa: BLE001, S110
            pass

    def read_limits(self):
        while not self.halt.is_set():
            reading = None
            if self.command:
                reading = limits.codex_weekly(self.command, stop=self.halt,
                                              env=runtime.cli_environment())
            if reading is not None:
                self.limit, self.limit_at = reading, time.time()
                self.baseline(reading)
            self.halt.wait(max(float(LIMITS_EVERY), 1.0))

    def current_limit(self, moment):
        limit, at = self.limit, self.limit_at
        if limit is None or at is None or moment - at > 3 * max(float(LIMITS_EVERY), 1.0):
            return None, None
        return limit, round(at, 1)

    def baseline(self, reading):
        path = self.records / "limits_baseline.json"
        if path.exists():
            return
        try:
            runtime.write_json(
                path,
                {
                    "t": round(time.time(), 1),
                    "codex_weekly": reading,
                    "estimated": False,
                    "source": "codex app-server: the first reading of the run started at "
                    + datetime.fromtimestamp(self.started, timezone.utc).isoformat(timespec="seconds"),
                    "run_started": round(self.started, 1),
                },
            )
        except OSError:
            pass

    def sample(self, moment, table, children, trackers):
        episodes, owned = {}, set()
        for tracker in trackers:
            latest = tracker.latest
            if latest is not None:
                episodes[tracker.name] = latest[0]["total_mb"]
                owned |= latest[1]
        controller = None
        if table:
            family = resources.descendants(children, os.getpid()) & table.keys()
            controller = round(sum(table[pid][1] for pid in family - owned) / 1024, 1)
        limit, limit_at = self.current_limit(moment)
        record = {
            "t": round(moment, 1),
            "codex_weekly": limit,
            "codex_weekly_at": limit_at,
            "episodes": episodes,
            "controller_mb": controller,
            "run_total_mb": round(controller + sum(episodes.values()), 1) if controller is not None else None,
            "waiting": runtime.WAITS.summary(),
            "source": "run.py",
        }
        with open(self.records / "monitor.jsonl", "a", encoding="utf-8") as stream:
            stream.write(json.dumps(record) + "\n")


# --- Signals (moved from v1 run.py, unchanged behaviour) --------------------------------------------


def announce_pausing(records):
    """The INTERRUPT listener of a run: pausing.json at the first request to pause, from wherever
    it comes (a signal, a call that met the usage limit), so a UI can show "Pausing: <detail>"."""
    path = Path(records) / PAUSING

    def write(reason):
        runtime.write_json(path, {key: reason[key] for key in ("kind", "detail", "at")})

    return write


@contextmanager
def stop_on_signals(message=STOPPING):
    """While a flow runs, Ctrl+C (SIGINT, also the web UI's Pause), SIGTERM and a closed terminal
    (SIGHUP) ask it to pause: runtime.INTERRUPT is requested ("stopped"), the work in progress is
    saved, and the process ends normally; Continue goes on from there. A second Ctrl+C or SIGTERM
    stops at once, as a KeyboardInterrupt does."""
    pressed = []
    hangup = getattr(signal, "SIGHUP", None)

    def handler(number, frame):
        if pressed and number == hangup:
            return  # a closed terminal says it twice: the kernel, then its shell
        if pressed:
            raise KeyboardInterrupt
        pressed.append(number)
        runtime.INTERRUPT.request("stopped", "you paused the run (Ctrl+C, Pause, SIGTERM or a closed terminal)")
        runtime.note(message)

    numbers = [signal.SIGINT, signal.SIGTERM]
    if hangup is not None and signal.getsignal(hangup) != signal.SIG_IGN:
        numbers.append(hangup)
    previous = {}
    try:
        for number in numbers:
            previous[number] = signal.signal(number, handler)
    except (ValueError, OSError):
        pass  # not the main thread: no handlers
    try:
        yield
    finally:
        for number, before in previous.items():
            signal.signal(number, before)
