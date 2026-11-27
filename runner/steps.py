"""The seven step kinds of a workflow file (SPEC_v2 2.6 and 5.5).

engine.py walks a flow and, for every step whose work is not done yet, calls
KINDS[kind](step, context): `step` is the step as written in the YAML file, `context` says where
it runs (the records folder, its place, the names its formulas see). A kind returns the step's
outputs (a dict that the step's marker keeps) or raises:

  Blocked                the step cannot run at all (no harness.py, no items, a failed session):
                         the flow pauses with the reason, and Continue runs the step again
  FormulaError           a formula could not be worked out: the same
  runtime.Interruption   Pause, a usage limit, an outage: the flow pauses, Continue goes on

The kinds:
  copy         copy a folder into the step's records
  for_each     run a list of inner steps for every item of a list, `parallel` at a time (at
               most, with runner.adaptive_parallel: throttle.py); lockstep: in fixed groups of
               `parallel`, one group after another
  run_harness  run a standalone CLI harness under fixed policy, or a legacy callback harness
  ask          one session of a model with a prompt from the YAML's texts
  compute      named values from formulas
  choose       pick one round by ordered figures, and copy one of its folders
  trash        move a folder's contents to the macOS Trash (trash.py)

The current codex-cli-v1 candidate owns its subprocesses, prompts, sessions and goals. This
module selects the episode, freezes model policy and exposes results; CLI transport and usage
accounting live in cli_episode/cli_policy/cli_observer. Historical solve(problem, llm) harnesses
remain supported separately. Nothing here selects a particular workflow or problem category.
"""

import ast
import fnmatch
import hashlib
import json
import math
import os
import shutil
import threading
import time
import traceback
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import dataclass, field
from functools import cmp_to_key
from pathlib import Path
from typing import Any, Dict, List, Optional

import engine
import goal
import cli_environment
import runtime
import throttle
import tokenprofile
import trash
from workflow import SKIPPED, FormulaError, formula, item_folder_name, one_line, render

ULTRACODE_LINE = "ultracode"  # U2: the first line of a prompt that opens Claude Code's sub-agents
HARNESS_FILES = (".md", ".txt")  # what may sit next to harness.py in a harness folder


class Blocked(Exception):
    """A step that cannot run at all. `message` says what it needs and what Continue does; `items`
    lists the items of a for_each that could not finish ({step, item, message} each)."""

    def __init__(self, message, items=()):
        super().__init__(message)
        self.message = message
        self.items = list(items)


class AttemptsFailed(Blocked):
    """Every attempt of an ask step failed (ask_until_answered): its calls failed for good, or no
    reply held its schema or `valid`. `failures`: [{attempt, error}], as error.json keeps them.
    An `optional: true` step goes on with an empty text instead (ask_failed)."""

    def __init__(self, message, failures):
        super().__init__(message)
        self.failures = list(failures)


@dataclass
class Context:
    """Where a step runs and what its formulas see (SPEC_v2 3.3). engine.py makes one for every
    node-level step; for_each makes one for every inner step of every item."""

    workflow: Any  # workflow.Workflow
    flow: str
    records: Path
    place: Any  # engine.Place
    names: Dict[str, Any]  # the flow's variables
    outputs: Dict[str, Any]  # this round's step outputs (SKIPPED for skipped ones)
    item: Any = None
    item_name: Optional[str] = None  # the for_each's `as`
    item_folder: Optional[Path] = None
    cancel_event: Optional[threading.Event] = None
    # Beyond the contract of SPEC_v2 14.2 (all with defaults):
    node: Optional[str] = None  # the node the step runs in
    step_name: Optional[str] = None  # the node-level step's name (an inner step has an `id`)
    item_id: Optional[str] = None  # the item's id, for warnings
    item_outputs: Dict[str, Any] = field(default_factory=dict)  # the item's earlier inner steps
    warnings: List[str] = field(default_factory=list)  # the warnings this step recorded
    shared: Dict[str, Any] = field(default_factory=dict)  # one per walk: what was warned already
    # runner.adaptive_parallel: the for_each's throttle.Throttle that its items' run_harness steps
    # tell of a backend-busy failure and ask before a stopped run starts again (None: none)
    throttle: Any = None

    def scope(self, step, own=None):
        """The names a formula of `step` sees, the innermost first (SPEC_v2 3.3): the step's own
        outputs (own, in set/save/must_exist), the item's earlier inner steps, the item itself,
        this round's earlier steps, the flow's variables, the file's sections and `step`."""
        names = {"step": step}
        names.update(self.workflow.sections)
        names.update(self.names)
        names.update(self.outputs)
        if self.item_name:
            names[self.item_name] = self.item
        names.update(self.item_outputs)
        if own is not None:
            names[own_name(step, self)] = own  # proposal.workspace ...
            names.update(own)  # ... and the outputs by their own names, which win: step verdict's `verdict`
        return names

    def warn(self, text, **where):
        """A warning of this step: printed, kept in the records folder's warnings.jsonl."""
        self.warnings.append(text)
        engine.warn(
            self.records,
            text,
            source=where.pop("source", "step"),
            where=where.pop("where", ""),
            round=self.place.round if self.place is not None else None,
            node=self.node,
            step=self.step_name,
            item=self.item_id,
            **where,
        )

    def warn_once(self, key, text, **where):
        """The same warning only once per walk (a harness that 20 problems run, for example)."""
        lock = self.shared.setdefault("lock", threading.Lock())
        with lock:
            warned = self.shared.setdefault("warned", set())
            if key in warned:
                return
            warned.add(key)
        self.warn(text, **where)


def own_name(step, context):
    """The name a step's outputs go by: an inner step's id, else the node-level step's name."""
    return step.get("id") or context.step_name


# --- Small helpers --------------------------------------------------------------------------------


def as_path(workflow, value, what="a path"):
    """A value used as a path (SPEC_v2 2.1): `~` expanded, a relative path taken from the folder
    of the YAML file, then resolved (links followed)."""
    if value is None or (isinstance(value, str) and not value.strip()):
        raise Blocked(f"{what} is empty: a path is needed")
    if not isinstance(value, (str, Path)):
        raise Blocked(f"{what} is not a path: {value!r}")
    path = Path(os.path.expanduser(str(value)))
    if not path.is_absolute():
        path = Path(os.path.abspath(workflow.path)).parent / path
    return path.resolve()


def read_json_file(path):
    """A JSON file's value, or None when it is missing or unreadable."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write_text(path, text):
    """A text file written exactly (no line-end translation), atomically."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with open(temporary, "w", encoding="utf-8", newline="") as stream:
        stream.write(text)
    temporary.replace(path)


def sha256_text(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def numbered(parent, name):
    """The folders <name>-NNN in parent, in order (call-001, solver-002, judge-001, ...)."""
    found = []
    if parent.is_dir():
        for path in parent.iterdir():
            prefix, _, number = path.name.rpartition("-")
            if prefix == name and number.isdigit() and path.is_dir():
                found.append((int(number), path))
    return [path for _, path in sorted(found)]


def next_number(parent, name):
    """NNN of the next free <name>-NNN in parent: "001", "002", ..."""
    tries = numbered(parent, name)
    last = int(tries[-1].name.rpartition("-")[2]) if tries else 0
    return f"{last + 1:03d}"


def next_folder(parent, name):
    """The next free <name>-NNN in parent (not created)."""
    return parent / f"{name}-{next_number(parent, name)}"


def file_hashes(folder):
    """sha256 of every regular file of a folder, by its relative name."""
    hashes = {}
    for current, folders, names in os.walk(folder):
        folders.sort()
        for name in sorted(names):
            path = Path(current) / name
            if path.is_file() and not path.is_symlink():
                relative = path.relative_to(folder).as_posix()
                hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    return dict(sorted(hashes.items()))


def with_lets(step, names):
    """The names of a step's set and save with its `let` values added: each let formula, in order,
    sees the names and the let values above it (a let value of the same name as an output hides
    it there)."""
    lets = step.get("let") or {}
    if not lets:
        return names
    names = dict(names)
    for key, text in lets.items():
        names[key] = formula(text, names)
    return names


def save_files(step, folder, names):
    """The step's `save`: each file written in `folder` from its formula (SPEC_v2 2.6). A text
    goes in as it is (an empty text, or none, writes no file); anything else as JSON."""
    for file_name, value_formula in (step.get("save") or {}).items():
        value = formula(value_formula, names)
        if value is None or (isinstance(value, str) and value == ""):
            continue
        path = folder / file_name
        if isinstance(value, str):
            write_text(path, value)
        else:
            runtime.write_json(path, value)


def private_path(records, path):
    """The same place under <records>/private/, which no model may read (SPEC_v2 2.6 `private`)."""
    relative = Path(path).relative_to(records)
    if relative.parts[:1] == ("private",):
        return Path(path)
    return records / "private" / relative


def make_access(read, write, network, temp=None):
    return runtime.Access(
        read=tuple(str(path) for path in read),
        write=tuple(str(path) for path in write),
        network=bool(network),
        temp=str(temp) if temp else None,
    )


def cancelled(context):
    """Whether the step was asked to stop (Pause, or a for_each that cancels its items)."""
    stopped = context.cancel_event is not None and context.cancel_event.is_set()
    return stopped or runtime.INTERRUPT.is_set()


# --- copy ---------------------------------------------------------------------------------------


def copy(step, context):
    """Copy a folder into the step's records, through <folder>.partial/ and one rename (SPEC_v2
    2.6.1). Outputs: folder (the copy), from (the source), files (relative name -> sha256)."""
    scope = context.scope(step)
    source = as_path(context.workflow, formula(step.get("from"), scope), f"from: {step.get('from')}")
    if context.item_folder is not None:
        target = context.place.folder / own_name(step, context)
    else:
        target = context.place.folder
    return copy_folder(source, target, step.get("only"), context, step.get("from"))


def copy_folder(source, target, only, context, label):
    if target.is_dir():
        # Found whole from an earlier start (it ended between the rename and the marker): kept.
        return {"folder": str(target), "from": str(source), "files": file_hashes(target)}
    if not source.is_dir():
        raise Blocked(f"{label} names {source}, which does not exist (or is not a folder)")
    partial = target.with_name(target.name + ".partial")
    if partial.exists():
        shutil.rmtree(partial)  # an interrupted copy of our own: it is made again
    partial.mkdir(parents=True)
    for current, folders, names in os.walk(source):
        here = Path(current)
        kept = []
        for name in sorted(folders):
            path = here / name
            if name.startswith(".") or name == "__pycache__":
                continue
            if path.is_symlink():
                context.warn(f"{path} is a link: it is not copied")
                continue
            kept.append(name)
        folders[:] = kept
        for name in sorted(names):
            path = here / name
            relative = path.relative_to(source).as_posix()
            if name.startswith("."):
                continue
            if only and not any(fnmatch.fnmatch(relative, pattern) for pattern in only):
                continue
            if path.is_symlink():
                context.warn(f"{path} is a link: it is not copied")
                continue
            if not path.is_file():
                continue
            (partial / relative).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, partial / relative)
    partial.rename(target)
    return {"folder": str(target), "from": str(source), "files": file_hashes(target)}


# --- for_each -----------------------------------------------------------------------------------


def for_each(step, context):
    """Run the inner steps `do` for every item of `items`, `parallel` at a time (SPEC_v2 2.6.2,
    5.4). An item whose marker exists is done. An item that cannot finish writes failed.json and
    does not stop the others; when every item has ended, the step pauses the flow with the list
    (Blocked), or raises Interruption when a pause came. Outputs: the `summary` values."""
    folder = context.place.folder
    folder.mkdir(parents=True, exist_ok=True)
    as_name = step.get("as") or "item"
    items = for_each_items(step, context, folder, as_name)
    entries = item_entries(items, as_name, context)
    outcomes = run_items(step, context, entries, as_name)
    interrupted = [entry for entry, (state, _) in zip(entries, outcomes) if state == "interrupted"]
    failed = [(entry, why) for entry, (state, why) in zip(entries, outcomes) if state == "failed"]
    if interrupted:
        reason = runtime.INTERRUPT.reason() or {"kind": "stopped", "detail": ""}
        raise runtime.Interruption(reason["kind"], reason["detail"])
    if failed:
        listed = "; ".join(f"{entry[2]} ({why})" for entry, why in failed)
        raise Blocked(
            f"{len(failed)} of {len(entries)} items of step {context.step_name} could not finish: "
            f"{listed}. Continue runs only those again.",
            items=[{"step": context.step_name, "item": entry[2], "message": why} for entry, why in failed],
        )
    names = [item_names(context, folder, entry, as_name, step) for entry in entries]
    return aggregate(step.get("summary") or {}, names)


def for_each_items(step, context, folder, as_name):
    """The list of items: items.json when the step started before, else worked out now and kept
    in items.json (and compared with the latest earlier round's list)."""
    path = folder / "items.json"
    items = read_json_file(path)
    if isinstance(items, list) and items:
        return items
    notes = []
    items = formula(step.get("items"), context.scope(step), notes)
    for note in notes:
        context.warn(note.text, where=getattr(note, "where", "") or "")
    if not isinstance(items, list):
        raise Blocked(f"items: {step.get('items')} is not a list")
    if not items:
        raise Blocked(f"no items: {step.get('items')} found none")
    runtime.write_json(path, items)
    warn_changed_items(step, context, items, as_name)
    return items


def warn_changed_items(step, context, items, as_name):
    """One warning when the items differ from the same step's items.json of the latest earlier
    round that has one (SPEC_v2 5.4 point 2): ids added, removed, and changed (by sha256). Items
    made by repeat() are compared by their problem (base), so that more or fewer runs of the same
    problems, or runs of another harness, are not a change of problems."""
    current = context.place.round
    if current is None:
        return
    earlier = None
    for found in sorted(engine.round_folders(context.records), reverse=True):
        if found >= current:
            continue
        place = engine.step_place(
            context.records,
            context.workflow.flows[context.flow],
            {engine.round_variable(context.workflow.flows[context.flow]): found},
            context.step_name,
            1,
            step,
        )
        earlier = read_json_file(place.folder / "items.json")
        if isinstance(earlier, list):
            break
        earlier = None
    if earlier is None:
        return

    def keyed(listed):
        return {
            item.get("base", item["id"]): item.get("sha256", json.dumps(item, sort_keys=True))
            for item in listed
            if isinstance(item, dict) and "id" in item
        }

    old, new = keyed(earlier), keyed(items)
    added = [key for key in new if key not in old]
    removed = [key for key in old if key not in new]
    changed = [key for key in new if key in old and new[key] != old[key]]
    if added or removed or changed:
        parts = [
            f"{label} {', '.join(map(str, keys))}"
            for label, keys in (("added", added), ("removed", removed), ("changed", changed))
            if keys
        ]
        context.warn(f"the {as_name}s changed since round {found}: " + "; ".join(parts))


def item_entries(items, as_name, context):
    """(item, folder name, id) for every item; a folder name that another item has already
    (case aside) is left out, with a warning."""
    entries, seen = [], {}
    for position, item in enumerate(items, 1):
        name = item_folder_name(as_name, item, position)
        item_id = item["id"] if isinstance(item, dict) and "id" in item else f"{position:03d}"
        if name.lower() in seen:
            context.warn(
                f"{as_name} {item_id} would have the folder {name}, which {as_name} "
                f"{seen[name.lower()]} has (case aside): it is left out"
            )
            continue
        seen[name.lower()] = item_id
        entries.append((item, name, str(item_id)))
    return entries


def run_items(step, context, entries, as_name):
    """Run the items without a marker in a pool of `parallel` threads, in list order. Returns one
    (state, why) per entry: done, failed or interrupted. With lockstep, the items run in fixed
    groups: items 1..parallel of the list, then the next `parallel`, and so on; a group starts
    when the one before it has ended, so an item always runs beside the same items (a resumed
    group runs only its unfinished items). A pause starts no new item; the running
    ones get runner.retries.pause_grace_seconds to save themselves, then they are cancelled.
    runner.adaptive_parallel (make_throttle): `parallel` is the ceiling, and an item starts only
    when the step's throttle gives it a slot (throttle.py)."""
    folder = context.place.folder
    outcomes = [("done", None)] * len(entries)
    todo = [
        index
        for index, (_, name, _) in enumerate(entries)
        if not (folder / f"{name}.json").is_file()
    ]
    if not todo:
        return outcomes
    parallel = formula(step.get("parallel", 1), context.scope(step))
    workers = len(todo) if not parallel else max(1, min(int(parallel), len(todo)))
    grace = float(engine.runner_value(context.workflow, "retries", "pause_grace_seconds"))
    cancel = threading.Event()
    limiter = make_throttle(step, context, workers)
    pool = ThreadPoolExecutor(max_workers=workers)
    pending, waiting, asked = {}, deque(todo), None
    lockstep = bool(formula(step.get("lockstep", False), context.scope(step)))
    # with lockstep: the groups' size (the step's parallel, whatever is left to run) and the
    # group running
    size = max(1, int(parallel)) if parallel else max(1, len(entries))
    group = None
    try:
        while True:
            while not runtime.INTERRUPT.is_set() and len(pending) < workers and waiting:
                index = waiting[0]
                if lockstep:
                    if not pending:
                        group = index // size
                    elif index // size != group:
                        break
                # A slot of the throttle, by the item's folder name (run_harness gives it back
                # while a stopped run waits to start again).
                if limiter is not None and not limiter.try_take(entries[index][1]):
                    break
                waiting.popleft()
                future = pool.submit(run_item, step, context, entries[index], as_name, cancel,
                                     limiter)
                pending[future] = index
            if not pending and (not waiting or runtime.INTERRUPT.is_set()):
                break
            if pending:
                done, _ = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
            else:
                # Nothing runs, and the throttle holds the next item until a probe succeeds.
                done = set()
                runtime.INTERRUPT.event.wait(0.5)
            if limiter is not None:
                limiter.tick()
            if runtime.INTERRUPT.is_set():
                if asked is None:
                    asked = time.monotonic()
                    runtime.note(f"  Pausing: {len(pending)} running item(s) are saving their state")
                if time.monotonic() - asked > grace and not cancel.is_set():
                    runtime.note(
                        f"  {len(pending)} item(s) did not stop in {grace:g} s: they are cancelled "
                        "and run again on Continue"
                    )
                    cancel.set()
            for future in done:
                index = pending.pop(future)
                if limiter is not None:
                    limiter.give_back(entries[index][1])
                outcomes[index] = future.result()
        # Items that never started because of a pause count as interrupted.
        for index in todo:
            if outcomes[index] == ("done", None) and not (folder / f"{entries[index][1]}.json").is_file():
                outcomes[index] = ("interrupted", "not started")
    except BaseException:
        cancel.set()
        raise
    finally:
        if limiter is not None:
            # Its waits end and a probe that runs stops; the items still running end below.
            limiter.close("paused" if runtime.INTERRUPT.is_set() else "the step ended")
        pool.shutdown(wait=True, cancel_futures=True)
    return outcomes


def make_throttle(step, context, ceiling):
    """runner.adaptive_parallel for a for_each step whose items run a harness with a Codex base
    model (throttle.probe_model): its throttle.Throttle, with `ceiling` (the step's parallel, at
    most its items) at most at once and its probes made with that model (throttle.codex_probe,
    their records in <records>/throttle-probes/probe-NNN); None when the setting is off or the
    step's items run no such harness (a fixed `parallel`, as before)."""
    settings = throttle.settings_of(context.workflow)
    if settings is None:
        return None
    model = throttle.probe_model(step, context.workflow)
    if model is None:
        return None
    records = context.records
    sandbox_root = records / "sandbox"

    def probe(stop):
        folder = next_folder(records / throttle.PROBES, "probe")
        return throttle.codex_probe(model, sandbox_root, folder, stop)

    return throttle.Throttle(settings, ceiling, records=records, step=context.step_name,
                             round_=context.place.round, probe=probe)


def run_item(step, context, entry, as_name, cancel, limiter=None):
    """One item: its inner steps in order, then its markers (the private one, then the item's:
    the commit point). Returns (state, why); never raises but for a second Ctrl+C. `limiter`: the
    step's throttle (runner.adaptive_parallel), which its run_harness steps see as
    context.throttle."""
    item, name, item_id = entry
    folder = context.place.folder / name
    marker = context.place.folder / f"{name}.json"
    if cancel.is_set() or runtime.INTERRUPT.is_set():
        return ("interrupted", "not started")
    inner_name = None
    try:
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "failed.json").unlink(missing_ok=True)  # an earlier failure that is tried again
        started = engine.now()
        item_outputs, skipped, private = {}, [], []
        for inner in step.get("do") or []:
            inner_name = inner.get("id")
            hidden = bool(inner.get("private"))
            place = engine.Place(
                folder=private_path(context.records, folder) if hidden else folder,
                marker=marker,
                private=hidden,
                round=context.place.round,
                visit=context.place.visit,
            )
            inner_context = Context(
                workflow=context.workflow,
                flow=context.flow,
                records=context.records,
                place=place,
                names=context.names,
                outputs=context.outputs,
                item=item,
                item_name=as_name,
                item_folder=folder,
                cancel_event=cancel,
                node=context.node,
                step_name=context.step_name,
                item_id=item_id,
                item_outputs=dict(item_outputs),
                warnings=context.warnings,
                shared=context.shared,
                throttle=limiter,
            )
            if "if" in inner and not formula(inner["if"], inner_context.scope(inner)):
                item_outputs[inner_name] = SKIPPED
                skipped.append(inner_name)
                continue
            if inner.get("kind") == "compute":
                values = compute_values(inner, inner_context)
                result = kept_outputs(inner, values)
                own = values
            else:
                kind = KINDS.get(inner.get("kind"))
                if kind is None or inner.get("kind") in ("for_each", "choose", "trash"):
                    raise Blocked(f"inner step {inner_name}: kind {inner.get('kind')} cannot run in a for_each")
                result = kind(inner, inner_context)
                own = result
            item_outputs[inner_name] = result
            if hidden:
                private.append(inner_name)
            save_files(inner, place.folder, with_lets(inner, inner_context.scope(inner, own=own)))
        public = {
            key: value
            for key, value in item_outputs.items()
            if key not in private and value is not SKIPPED
        }
        # In a private for_each the item's marker is private already: it is written once and
        # keeps every output (a separate private marker would be the same file).
        whole = private_path(context.records, marker) == marker
        if private and not whole:
            engine.write_marker(
                private_path(context.records, marker),
                {
                    "status": "done",
                    "id": item_id,
                    "outputs": {key: item_outputs[key] for key in private},
                },
            )
        engine.write_marker(
            marker,
            {
                "status": "done",
                "id": item_id,
                "started": started,
                "ended": engine.now(),
                "skipped": skipped,
                "private": [] if whole else private,
                "outputs": {key: value for key, value in item_outputs.items()
                            if value is not SKIPPED} if whole else public,
            },
        )
        return ("done", None)
    except runtime.Interruption as stop:
        runtime.INTERRUPT.request(stop.kind, stop.detail)
        return ("interrupted", str(stop))
    except Exception as error:  # noqa: BLE001 -- one item's failure must not stop the others
        if cancel.is_set() or runtime.INTERRUPT.is_set():
            return ("interrupted", str(error))
        if isinstance(error, Blocked):
            why = error.message
        elif isinstance(error, (FormulaError, runtime.InfrastructureError)):
            why = str(error)
        else:
            why = f"{type(error).__name__}: {error}"  # a bug: failed.json keeps the traceback
        if inner_name:
            why = f"{inner_name}: {why}"
        record = {"step": inner_name, "error": why, "at": engine.now()}
        if not isinstance(error, (Blocked, FormulaError, runtime.InfrastructureError)):
            record["traceback"] = traceback.format_exc()
        try:
            runtime.write_json(folder / "failed.json", record)
        except OSError:
            pass
        runtime.note(f"  {as_name} {item_id} could not finish: {why}")
        return ("failed", f"{why} (see {folder / 'failed.json'})")


def item_names(context, folder, entry, as_name, step):
    """One finished item's names for the summary: the item under `as`, and its inner steps'
    outputs from its markers, private ones included (a skipped step is SKIPPED)."""
    item, name, _ = entry
    marker = engine.read_marker(folder / f"{name}.json") or {}
    hidden = engine.read_marker(private_path(context.records, folder / f"{name}.json")) or {}
    names = {as_name: item}
    names.update(marker.get("outputs") or {})
    names.update(hidden.get("outputs") or {})
    for inner in step.get("do") or []:
        if inner.get("kind") == "compute" and "discarded" in (inner.get("outputs") or []):
            output = names.get(inner.get("id"))
            if isinstance(output, dict) and "discarded" not in output:
                # A marker from before a run could be discarded (2026-10-16) discarded none: an
                # in-memory view for the newer summaries, as for the profile below.
                names[inner["id"]] = {**output, "discarded": False}
        if inner.get("kind") != "run_harness":
            continue
        output = names.get(inner.get("id"))
        profile = output.get("profile") if isinstance(output, dict) else None
        if isinstance(profile, dict) and profile.get("ok") and "weighted_real" not in profile:
            # Finished items are not run again on Continue. Their older summaries have no
            # interruption accounting: keep the cost they recorded (and their already computed
            # outputs) while supplying the fields that newer for_each summaries read. This is
            # only an in-memory compatibility view; no historical marker is rewritten.
            names[inner["id"]] = {**output, "profile": {
                **profile, "weighted_real": profile.get("weighted_all", 0.0),
                "interruption_weighted": 0.0, "interruptions": 0,
            }}
    for skipped in marker.get("skipped") or []:
        names[skipped] = SKIPPED
    return names


def aggregate(summary, items):
    """The `summary` of a for_each (SPEC_v2 2.6.2) over its items' names ({as name: item, step
    id: outputs, ...}). Each line has one of count (the items for which the formula holds), sum,
    mean, max, min, distinct (how many different values the formula has, e.g. the problems
    solved at least once: {distinct: problem.base, where: result.score == 1}), and optionally where
    (only the items for which it holds) and one of by: G (a mapping: the figure of each value of
    G, e.g. a mean cost per problem) or per: G (mean only: the mean of the means of each value of
    G, so that every group weighs the same however many items it has). A value that is none is
    left out, and so is an item whose G is none; a sum of nothing is 0, a mean, max or min of
    nothing is none; sums and means are rounded to 3 decimals (per: once, at the end). geomean is
    the geometric mean of values above 0 (with per: of the groups' geometric means), rounded to 4
    decimals. digits: N rounds a sum, mean or geomean to N decimals instead (e.g. 9 for times of
    milliseconds, of which 3 or 4 decimals keep too little). The import of a v1 run uses this
    same function."""
    result = {}
    for name, rule in summary.items():
        how = next((key for key in ("count", "sum", "mean", "geomean", "max", "min", "distinct")
                    if key in rule), None)
        if how is None:
            raise FormulaError(f"summary {name}: it needs one of count, sum, mean, geomean, max, "
                               "min, distinct")
        if "by" in rule and "per" in rule:
            raise FormulaError(f"summary {name}: by and per exclude each other")
        if "per" in rule and how not in ("mean", "geomean"):
            raise FormulaError(f"summary {name}: per goes with mean or geomean only")
        group = rule.get("by", rule.get("per"))
        digits = rule.get("digits")
        groups = {}  # the group's name (a text) -> its values; None: no by or per
        for names in items:
            if "where" in rule and not formula(rule["where"], names):
                continue
            value = formula(rule[how], names)
            if value is None:
                continue
            key = None
            if group is not None:
                key = formula(group, names)
                if key is None:
                    continue
                key = key if isinstance(key, str) else json.dumps(key, sort_keys=True)
            values = groups.setdefault(key, [])
            if how == "count":
                if value:
                    values.append(1)
            else:
                values.append(value)
        if group is None:
            result[name] = summed(how, groups.get(None, []), True, digits)
        elif "per" in rule and how == "geomean":
            means = [summed(how, values, False) for values in groups.values() if values]
            result[name] = summed(how, means, True, digits) if means else None
        elif "per" in rule:
            means = [summed(how, values, False) for values in groups.values() if values]
            result[name] = (round(sum(means) / len(means), 3 if digits is None else digits)
                            if means else None)
        else:
            result[name] = {key: summed(how, groups[key], True, digits) for key in sorted(groups)}
    return result


def summed(how, values, rounded, digits=None):
    """One summary figure of a list of values (aggregate): when `rounded`, sums and means rounded
    to 3 decimals and a geomean to 4, or all three to `digits` decimals when given."""
    if how == "count":
        return len(values)
    if how == "sum":
        return (round(sum(values), 3 if digits is None else digits) if rounded
                else sum(values)) if values else 0
    if how == "mean":
        if not values:
            return None
        mean = sum(values) / len(values)
        return round(mean, 3 if digits is None else digits) if rounded else mean
    if how == "geomean":
        if not values:
            return None
        if any(value <= 0 for value in values):
            raise FormulaError("geomean needs values above 0")
        mean = math.exp(sum(math.log(value) for value in values) / len(values))
        return round(mean, 4 if digits is None else digits) if rounded else mean
    if how == "distinct":
        return len({json.dumps(float(value) if isinstance(value, int)
                               and not isinstance(value, bool) else value,
                               sort_keys=True) for value in values})
    if how == "max":
        return max(values) if values else None
    return min(values) if values else None


# --- run_harness --------------------------------------------------------------------------------


# A draft file (run_harness `draft`) larger than this is not read: the output draft is empty.
DRAFT_MAX_BYTES = 400_000


def run_harness(step, context):
    """Run one input in a recorded episode within the step's limits (SPEC_v2 2.6.3, 5.5.2).

    codex-cli-v1 requires its literal API marker and freezes one Codex model's policy. The
    candidate receives CLI arguments and owns its subprocess/session/goal loop; the evaluator
    provides transport, isolation and accounting. Historical callbacks retain their separate
    compatibility path. A finished try is reused; unfinished work can be restarted from its
    retained folder so the candidate can recover its own checkpoint.

    runner.restart_on_model_failure (on unless the file says otherwise): a codex-cli-v1 try that a
    failed model request stopped (status "model_failure", cli_episode.CliEpisode.model_failed) is
    followed by a new try from scratch (solver-NNN: fresh work and harness-only folders, Codex
    home, limits; nothing carried over), after the first of runner.retries.waits_seconds. A
    backend-busy failure (cli_episode.backend_busy: a 429, the model at capacity, ...) never counts
    toward runner.max_model_failure_restarts (null: no limit); past that many other restarts the
    step's status is "discarded". In a for_each with runner.adaptive_parallel, a backend-busy
    failure halves the step's allowed concurrency and holds it until a probe succeeds, and the new
    try waits for a slot of the step's throttle (context.throttle). The stopped tries stay beside
    it for audit, and the outputs count them (restarts, of them busy_restarts and other_restarts,
    model_failures, restart_reasons) and what they spent (wasted_tokens, wasted_seconds), which no
    score, cost or cap counts.
    """
    workflow = context.workflow
    scope = context.scope(step)
    harness = as_path(workflow, formula(step.get("harness"), scope), f"harness: {step.get('harness')}")
    problem = formula(step.get("problem"), scope)
    if not isinstance(problem, str):
        raise Blocked(f"problem: {step.get('problem')} is not a text")
    limits = formula(step.get("limits"), scope)
    if not isinstance(limits, dict):
        raise Blocked(f"limits: {step.get('limits')} is not a mapping")
    models = []
    for model_name in step.get("models") or []:
        model = workflow.models.get(model_name)
        if not isinstance(model, dict):
            raise Blocked(f"models: {model_name} is not under models:")
        models.append({**model, "name": model_name})
    if not models:
        raise Blocked("models: a run_harness step needs one base model or more")
    if not (harness / "harness.py").is_file():
        raise Blocked(f"{harness} has no harness.py")
    carry = {}
    for carry_name, carry_formula in (step.get("carry") or {}).items():
        target = formula(carry_formula, scope)
        if target is None or target == "":
            continue  # none: nothing is carried for this item
        carry[carry_name] = as_path(workflow, target, f"carry.{carry_name}: {carry_formula}")
    draft_name = formula(step["draft"], scope) if step.get("draft") is not None else None
    if draft_name is not None and (not isinstance(draft_name, str) or not draft_name.strip()
                                   or Path(draft_name).is_absolute()
                                   or ".." in Path(draft_name).parts):
        raise Blocked(f"draft: {step.get('draft')} is not a file name in the working folder")
    grace_message = None
    if step.get("cap_grace_message") is not None:
        grace_message = formula(step["cap_grace_message"], scope)
        if not isinstance(grace_message, str):
            raise Blocked(f"cap_grace_message: {step.get('cap_grace_message')} is not a text")
    restart = engine.runner_value(workflow, "restart_on_model_failure") is True
    cap = engine.runner_value(workflow, "max_model_failure_restarts")
    # None (null, or what is not a whole number >= 0, which run.py check warns of): no limit.
    cap = cap if isinstance(cap, int) and not isinstance(cap, bool) and cap >= 0 else None
    api = step.get("api", "auto")
    from cli_episode import is_cli_harness
    direct = is_cli_harness(harness / "harness.py")
    if api == "codex-cli-v1" and not direct:
        raise Blocked('The standalone harness must declare HARNESS_API = "codex-cli-v1"')
    check_harness(harness, context)
    if direct:
        freeze_model_policy(context.records, models)
    goal_texts = make_goal_texts(step, context, scope)
    call_texts = make_call_texts(step, scope)
    records = context.records
    sandbox_root = records / "sandbox"
    parent, name = context.place.folder, own_name(step, context)
    limiter = context.throttle  # runner.adaptive_parallel's throttle of the for_each, or None
    slot = context.item_folder.name if context.item_folder is not None else None
    login = current_login(models[0])
    while True:
        folder, state = harness_try(parent, name, sandbox_root, context, restart, cap, login)
        if state == "finished":
            record = read_json_file(folder / "result.json")
            found = record.get("profile") if isinstance(record, dict) else None
            if isinstance(record, dict) and ("profile" not in record or (
                    isinstance(found, dict) and found.get("ok") and "weighted_real" not in found)):
                # The run ended before its token profile was added (the process was killed
                # between the two writes of result.json), or an older runner profiled it (no
                # weighted_real, which the workflow's formulas read): profile it now (it never
                # raises).
                record["profile"] = tokenprofile.profile_episode(folder)
                try:
                    runtime.write_json(folder / "result.json", record)
                except OSError:
                    pass
        else:
            record = runtime.run_harness(
                harness / "harness.py",  # the episode copies its folder (the bundle) and runs it
                problem,
                models,
                limits,
                folder,
                sandbox_root=sandbox_root,
                sandbox=bool(engine.runner_value(workflow, "sandbox")),
                goal_texts=goal_texts,
                call_texts=call_texts,
                cancel_event=context.cancel_event,
                deny_read=base_model_hidden(context),
                resume=state == "resume",
                api=api,
                network=step.get("network") is True,
                tell_limits=step.get("tell_limits") is True,
                cap_grace_message=grace_message,
                restart_on_model_failure=restart,
                **({"carry": carry} if carry else {}),
            )
        if state == "finished" or record.get("status") != "model_failure":
            break
        # A failed model request stopped this try: the next starts from scratch (harness_try),
        # unless no restart is left, or the run is pausing or cancelled meanwhile (Continue then
        # starts it).
        busy = busy_failure(record)
        again = restart_left(parent, name, restart, cap)
        runtime.note(f"  {context.item_id}/{folder.name}: {record.get('error')}"
                     + (" (the backend is busy)" if busy else ""))
        if limiter is not None:
            # A backend-busy failure halves the step's allowed concurrency and holds it until a
            # probe succeeds; the stopped try's slot is free while the new one waits, which keeps
            # its place before new items.
            words = (record.get("model_failure") or {}).get("error") or record.get("error")
            if busy:
                limiter.busy(slot, words)
            else:
                limiter.failure(slot, words)  # (only with brake_on any: throttle.py)
            limiter.give_back(slot, restarting=again)
        if not again:
            break
        # Wait before the new try, as after any failed request (the first of
        # runner.retries.waits_seconds, 60 s here, as the reference pipeline waits), so that a backend
        # that refused many runs at once is not hit again at once by all of them (the user's
        # choice, 2026-10-25). A pause or a cancel cuts the wait short.
        waits = engine.runner_value(workflow, "retries", "waits_seconds") or [60]
        deadline = time.monotonic() + float(waits[0])
        while time.monotonic() < deadline and not (
                context.cancel_event is not None and context.cancel_event.is_set()):
            if runtime.INTERRUPT.event.wait(min(.5, max(0., deadline - time.monotonic()))):
                break
        # Then, with the throttle, a slot: none while the step is held (until a probe succeeds),
        # nor while as many items as it allows run.
        given = True
        if limiter is not None and not runtime.INTERRUPT.is_set():
            given = limiter.wait_for_slot(slot, context.cancel_event)
        if runtime.INTERRUPT.is_set():
            reason = runtime.INTERRUPT.reason() or {}
            raise runtime.Interruption(reason.get("kind", "stopped"), reason.get("detail", ""))
        if context.cancel_event is not None and context.cancel_event.is_set():
            raise Blocked(f"the harness run in {folder} was stopped by a model failure and the "
                          "evaluation was cancelled; Continue starts a new try")
        if not given:
            raise Blocked(f"the harness run in {folder} was stopped by a model failure and its "
                          "step ended before it could start again; Continue starts a new try")
    # The tries a failed model request stopped (this one too, when no restart was left), and of
    # them those a new try followed: a backend-busy failure's apart from any other's.
    stopped = stopped_tries(parent, name)
    restart_reasons = [{"try": earlier.name, "error": found.get("error"),
                        "backend_busy": busy_failure(found),
                        "tokens_weighted": (found.get("tokens") or {}).get("weighted", 0),
                        "seconds": found.get("seconds", 0)} for earlier, found in stopped]
    followed = restart_reasons[:-1] if record.get("model_failure") else restart_reasons
    busy_restarts = sum(1 for reason in followed if reason["backend_busy"])
    status = record.get("status")
    if status == "model_failure":
        # No restart left (or runner.restart_on_model_failure was turned off meanwhile): the run
        # failed for a reason that is not the harness's, and is discarded.
        record = {**record, "status": "discarded",
                  "error": f"model failure, no restart left ({len(stopped)} tries): {record.get('error')}"}
        status = "discarded"
    if status == "paused":
        pause = record.get("pause") or {}
        raise runtime.Interruption(pause.get("kind", "stopped"), pause.get("detail", ""))
    if status not in ("ok", "limit", "candidate_error", "discarded"):
        raise Blocked(
            f"the harness run in {folder} ended with {status}: {record.get('error')}; Continue "
            "starts a new try"
        )
    if state != "finished":
        for text in record.get("warnings") or []:
            # The same words from every episode (a disabled sandbox) are recorded once per walk.
            context.warn_once(("episode", text), f"{context.item_id}/{folder.name}: {text}", where=str(folder))
    output = ""
    if status == "ok":
        with open(folder / "proof.md", encoding="utf-8", newline=None) as stream:
            output = stream.read()  # line ends made LF
    draft = ""
    if draft_name and status != "ok":
        # The file as the run left it: in the harness-only folder, kept in io/ (a codex-cli-v1
        # run's output is there), else in the working folder, kept in work/.
        base = folder / ("io" if (folder / "io").is_dir() else "work")
        path = base / draft_name
        inside = base.resolve() in path.resolve().parents
        if inside and path.is_file() and not path.is_symlink():
            if path.stat().st_size > DRAFT_MAX_BYTES:
                context.warn_once(("draft", str(path)), f"{context.item_id}/{folder.name}: "
                                  f"{draft_name} is over {DRAFT_MAX_BYTES} bytes: not read (the "
                                  "output draft is empty)",
                                  where=str(path))
            else:
                with open(path, encoding="utf-8", errors="replace", newline=None) as stream:
                    draft = stream.read()
    return {
        "status": status,
        "output": output,
        "calls": record.get("calls", 0),
        "seconds": record.get("seconds", 0),
        "paused_seconds": record.get("paused_seconds", 0),
        "waits": record.get("waits") or [],
        "tokens": record.get("tokens") or {},
        "memory_peak_mb": record.get("memory_peak_mb"),
        "memory": record.get("memory"),
        "usage": record.get("usage") or {},
        "limit": record.get("limit"),
        "limit_value": record.get("limit_value"),
        "used": record.get("used"),
        "error": record.get("error"),
        "folder": str(folder),
        "draft": draft,
        # the run's token profile (tokenprofile.py: weighted_real, weighted_all, its parts as
        # shares, ...); a run recorded without one (an older runner) has {"ok": false}
        "profile": record.get("profile") or {"ok": False, "error": "no profile"},
        # the token cap's grace (cli_episode.CliEpisode.result_extras), or None: none was reached
        "grace": record.get("grace"),
        # runner.restart_on_model_failure: the tries a failed model request stopped, how many of
        # them a new try followed (those after a backend-busy failure, which no cap counts, and the
        # others), why each stopped, and what they spent (in no score or cap)
        "model_failures": len(stopped),
        "restarts": len(followed),
        "busy_restarts": busy_restarts,
        "other_restarts": len(followed) - busy_restarts,
        "restart_reasons": restart_reasons,
        "wasted_tokens": round(sum(reason["tokens_weighted"] or 0 for reason in restart_reasons), 1),
        "wasted_seconds": round(sum(reason["seconds"] or 0 for reason in restart_reasons), 3),
    }


def stopped_tries(parent, name):
    """The tries of a run_harness step that a failed model request stopped, in order: [(folder,
    its result.json)]."""
    found = []
    for earlier in numbered(parent, name):
        result = read_json_file(earlier / "result.json")
        if isinstance(result, dict) and result.get("status") == "model_failure":
            found.append((earlier, result))
    return found


def busy_failure(result):
    """Whether a try that a failed model request stopped (its result.json) met a backend-busy
    failure (cli_episode.backend_busy): its record says so, or, for a try recorded before records
    said so, its words do."""
    from cli_episode import backend_busy

    failure = result.get("model_failure") if isinstance(result, dict) else None
    failure = failure if isinstance(failure, dict) else {}
    if isinstance(failure.get("backend_busy"), bool):
        return failure["backend_busy"]
    return backend_busy(failure.get("error") or (result or {}).get("error"))


def current_login(model):
    """The ChatGPT account the base model's trusted Codex home is logged in with now (harness_try),
    or None: not a Codex model, an API key, an offline stand-in, or no login."""
    if model.get("backend") != "codex" or model.get("stand_in") is True or model.get("api_key") not in (None, ""):
        return None
    environment = {**runtime.cli_environment(), **(model.get("env") or {})}
    return cli_environment.login_account(runtime.codex_home(environment))


def restart_left(parent, name, restart, cap):
    """Whether a run whose latest try a failed model request stopped starts again: with
    runner.restart_on_model_failure on (`restart`), while no more than `cap` of its stopped tries
    (runner.max_model_failure_restarts; None: no limit) failed for another reason than a busy
    backend (busy_failure), which never counts."""
    if not restart:
        return False
    if cap is None:
        return True
    return sum(1 for _, result in stopped_tries(parent, name) if not busy_failure(result)) <= cap


def harness_try(parent, name, sandbox_root, context, restart=False, cap=None, login=None):
    """The try folder of a run_harness step (SPEC_v2 5.5.2 point 1) and what to do with it:
    "finished" (its result.json says ok, limit, candidate_error or discarded), "resume"
    (unfinished, and its work folder is still in the sandbox) or "new". A try that a failed model
    request stopped (model_failure) is followed by a new one while a restart is left (restart_left:
    runner.restart_on_model_failure, `restart`, and runner.max_model_failure_restarts, `cap`), else
    it is "finished". `login`: the ChatGPT account the trusted Codex home is logged in with now
    (cli_environment.login_account; None: no such login). An unfinished try whose own Codex home
    holds another account's login (the user switched accounts, as after a usage limit, which ends
    the old login's session) is not resumed: its sessions belong to that account. A new try starts
    with the current login, and the old one stays for audit (the user's rule, 2026-10-29)."""
    tries = numbered(parent, name)
    if tries:
        latest = tries[-1]
        result = read_json_file(latest / "result.json")
        if isinstance(result, dict) and result.get("status") in ("ok", "limit", "candidate_error",
                                                                  "discarded"):
            return latest, "finished"
        if isinstance(result, dict) and result.get("status") == "model_failure":
            if not restart_left(parent, name, restart, cap):
                return latest, "finished"
            folder = next_folder(parent, name)
            folder.mkdir(parents=True)
            return folder, "new"
        state = read_json_file(latest / runtime.STATE_FILE)
        if result is None and isinstance(state, dict) and state.get("status") in ("running", "paused"):
            work = runtime.work_folder(state, sandbox_root)
            held = None if work is None or login is None else cli_environment.login_account(work.parent / "codex-home")
            if work is not None and (held is None or held == login):
                return latest, "resume"
            if work is not None:
                context.warn(
                    f"{latest} did not end, and it was working with another Codex login than the "
                    "current one (the account was switched since): its sessions cannot go on with "
                    "the new login, so a new try starts with it",
                    where=str(latest),
                )
                folder = next_folder(parent, name)
                folder.mkdir(parents=True)
                return folder, "new"
            context.warn(
                f"{latest} did not end, but its work folder is gone, so it cannot be continued; "
                "a new try starts",
                where=str(latest),
            )
    folder = next_folder(parent, name)
    folder.mkdir(parents=True)
    return folder, "new"


def make_goal_texts(step, context, scope):
    """The texts and numbers of a goal session: the step's goal_session and runner.goal_sessions
    (SPEC_v2 2.6.3). None when the step has no goal_session."""
    session = step.get("goal_session")
    if not session:
        return None
    workflow = context.workflow
    fields = {
        "objective_max_chars": int(engine.runner_value(workflow, "goal_sessions", "objective_max_chars")),
        "long_prompt_objective": formula(session.get("long_prompt_objective"), scope),
        "resume": formula(session.get("resume"), scope),
        "resume_long_prompt": formula(session.get("resume_long_prompt"), scope),
        "continue_text": formula(session.get("continue"), scope),
        "idle_restart_seconds": float(engine.runner_value(workflow, "goal_sessions", "idle_restart_seconds")),
    }
    return goal.GoalTexts(**fields)


def make_call_texts(step, scope):
    """The texts of a plain llm() call that does not start from nothing (runtime.CallTexts): the
    step's continue_prompt (a session that is resumed) and lost_prompt (a new session in place of
    one that is gone); each None when the step has none (the harness's prompt is sent)."""
    found = {}
    for key, field_name in (("continuing", "continue_prompt"), ("lost", "lost_prompt")):
        if step.get(field_name) is None:
            continue
        text = formula(step[field_name], scope)
        if not isinstance(text, str):
            raise Blocked(f"{field_name}: {step[field_name]} is not a text")
        found[key] = text
    return runtime.CallTexts(**found)


def check_harness(harness, context):
    """Warnings, never a refusal (SPEC_v2 5.5.2 point 5): a file of the frozen copy that changed
    since it was copied, and a harness that breaks its contract. Once per harness per walk."""
    marker = engine.read_marker(harness.with_name(harness.name + ".json"))
    recorded = ((marker or {}).get("outputs") or {}).get("files")
    if isinstance(recorded, dict):
        current = file_hashes(harness)
        changed = sorted(
            name for name in set(recorded) | set(current) if recorded.get(name) != current.get(name)
        )
        if changed:
            context.warn_once(
                ("changed", str(harness), tuple(changed)),
                f"files of {harness} changed since they were copied: {', '.join(changed)}; the "
                "harness runs as it is now",
                where=str(harness),
            )
    from cli_episode import is_cli_harness
    if is_cli_harness(harness / "harness.py"):
        # Standalone programs can have helper modules, scripts, schemas and prompt files.
        # Source copy/sandbox rules still reject symlinks and confine their execution.
        return
    problems = []
    for name in file_hashes(harness):
        if name == "harness.py":
            continue
        if Path(name).suffix.lower() not in HARNESS_FILES:
            problems.append(f"{name} is neither harness.py nor a .md or .txt file")
            continue
        try:
            (harness / name).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            problems.append(f"{name} is not UTF-8 text")
    try:
        tree = ast.parse((harness / "harness.py").read_text(encoding="utf-8"))
        solve = next(
            (node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "solve"),
            None,
        )
        arguments = solve.args if solve is not None else None
        if (
            solve is None
            or len(arguments.posonlyargs) + len(arguments.args) != 2
            or arguments.vararg
            or arguments.kwarg
            or arguments.kwonlyargs
        ):
            problems.append("harness.py has no top-level def solve(problem, llm) with two arguments")
    except (OSError, UnicodeDecodeError, SyntaxError, ValueError) as error:
        problems.append(f"harness.py cannot be read as Python: {error}")
    if problems:
        context.warn_once(
            ("contract", str(harness)),
            f"the harness in {harness} breaks its contract ({'; '.join(problems)}); it runs anyway",
            where=str(harness),
        )


def frozen_policy(value):
    """A fixed-base-model.json's frozen part: an earlier run's file also lists sub_agents and
    agent_threads, which are now the harness's defaults, not frozen (ignored, never blocking)."""
    if not isinstance(value, dict):
        return value
    return {key: item for key, item in value.items() if key not in ("sub_agents", "agent_threads")}


def freeze_model_policy(records, models):
    """User-selected model settings are fixed for a run, outside proposer-writable folders:
    the model, its reasoning effort, fast (the service tier) and the model's fixed_settings (a
    model without them writes the file it always did)."""
    from cli_policy import FixedPolicy
    if len(models) != 1 or models[0].get("backend") != "codex":
        raise Blocked("A standalone CLI harness requires exactly one Codex base model")
    model = models[0]
    fixed = FixedPolicy(model)
    policy = {**fixed.public_parameters(), "fast": bool(model.get("fast"))}
    if fixed.fixed_settings:
        policy["fixed_settings"] = dict(sorted(fixed.fixed_settings.items()))
    path = Path(records) / "fixed-base-model.json"
    earlier = frozen_policy(read_json_file(path))
    if earlier is not None and earlier != policy:
        raise Blocked("The model, reasoning effort, service tier or fixed settings differ from "
                      "this run's fixed-base-model.json. Use a new run folder for a new model "
                      "policy.")
    if earlier is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        # Multiple evaluation workers all carry the same workflow policy. Exclusive creation
        # prevents a later worker from replacing an already frozen policy.
        try:
            with path.open("x", encoding="utf-8") as f:
                json.dump(policy, f, indent=2); f.write("\n")
        except FileExistsError:
            for _ in range(50):
                if frozen_policy(read_json_file(path)) == policy:
                    return
                time.sleep(.01)
            raise Blocked("Could not verify the run's frozen base-model policy")


def base_model_hidden(context):
    """What a base model's CLI must not read, by name (SPEC_v2 5.9): every folder of `folders`,
    the records folder, the YAML file and runner.never_readable. runtime adds the repository and
    the sandbox, and opens the way to the episode's working folder."""
    workflow = context.workflow
    hidden = [Path(str(path)) for path in (workflow.folders or {}).values() if path]
    hidden.append(context.records)
    hidden += yaml_paths(workflow)
    hidden += never_readable(workflow)
    return list(dict.fromkeys(hidden))


# --- ask ------------------------------------------------------------------------------------------


@dataclass
class AskPlan:
    """An ask step with every formula worked out (SPEC_v2 5.5.4 point 1): a mistake in one of them
    blocks the step before any model call."""

    name: str  # the step's name (an inner step's id)
    model_name: str  # its models entry
    model: dict
    folder: Path  # the step's folder, or an inner step's try folder <id>-NNN/
    inner: bool
    workspace: Path  # the session's working folder
    values: dict  # the placeholders' values (inputs.json; request.json)
    template_name: Optional[str]  # the prompt as the step writes it: texts.proposer_prompt
    template: str  # the prompt's text before its placeholders are filled
    prompt: str  # the rendered prompt
    continuing: str  # the rendered continue_prompt, sent when a kept session is resumed
    losing: Optional[str]  # lost_prompt's text, filled when a session that is gone is replaced
    unfinished: Optional[str]  # incomplete_prompt's text: a session that ended without must_exist
    environment: Optional[str]  # environment_prompt's text, sent after the prompt to a new session
    temp: Optional[Path]  # the session's temp folder (runtime.session_temp), with tools
    shell_reads: list  # what its shell may read besides its folders (runner.repository_readable)
    must_exist: list
    reads: list
    writes: list
    hidden: list  # what the session may not read (hidden_paths)
    schema: Optional[dict]  # the answer's JSON schema, or None
    attempts: int
    retry_template: Optional[str]
    # valid: the formula an answer's text must hold without a schema (`reply` is the text), and
    # the names it reads besides; None: every answer holds
    valid: Optional[str]
    names: dict
    previous_rules: dict  # retry_previous: when_empty, max_chars, cut
    tools: bool
    ultracode: bool
    network: bool
    resume_session: bool
    move_aside: list
    saved: Optional[dict]  # session.json of a kept session that Continue resumes, or None
    session_scope: str = "step"
    prior_folders: tuple = ()  # earlier visits/rounds, ordered; used for lifetime usage baselines
    cross_round: bool = False  # first call in a new visit gets its full new task, not continue text
    saved_from: Optional[Path] = None

    @property
    def claude(self):
        return self.model.get("backend") == "claude"


def ask(step, context):
    """One session of a model (SPEC_v2 2.6.4, 5.5.4): a single call (with a JSON schema and
    attempts) or an agent with tools and folders. Node-level: its calls are call-NNN/ in the
    step's folder. Inner: in a try folder <id>-NNN/ of the item, whose result.json a Continue of
    the item reuses. `optional: true`: when every attempt failed, an empty text (ask_failed)."""
    name = own_name(step, context)
    model_name = step.get("model")
    model = context.workflow.models.get(model_name) if isinstance(model_name, str) else None
    if not isinstance(model, dict):
        raise Blocked(f"step {name}: model {model_name!r} is not under models:")
    if context.item_folder is not None:
        folder, finished = ask_try(context.place.folder, name, step, context)
        if finished is not None:
            return finished
    else:
        folder = context.place.folder
    folder.mkdir(parents=True, exist_ok=True)
    plan = ask_plan(step, context, name, folder, model_name, model)
    get_ready(plan, context)
    try:
        answer = ask_until_answered(plan, context)
    except AttemptsFailed as failed:
        if step.get("optional") is not True:
            raise
        return ask_failed(plan, context, failed)
    return ask_outputs(plan, step, answer)


def ask_failed(plan, context, failed):
    """`optional: true`, and every attempt failed: the step goes on with an empty text instead of
    failing its item (or pausing the flow). A warning says so; error.json keeps the failures; an
    inner step's try also gets result.json (`failed`: true), which a Continue of its item reuses.
    A pause (runtime.Interruption) is never a failed attempt: it still pauses."""
    context.warn(f"step {plan.name} (optional): {failed.message}; it goes on with an empty text",
                 source="call", where=str(plan.folder))
    found = {"text": "", "attempts": plan.attempts, "failed_attempts": failed.failures,
             "model": plan.model.get("model"), "effort": plan.model.get("effort")}
    if plan.inner:
        runtime.write_json(plan.folder / "result.json", {**found, "failed": True})
    return {**found, "failed": True, "workspace": str(plan.workspace), "folder": str(plan.folder),
            "calls": len(numbered(plan.folder, "call")), "session": None}


def ask_plan(step, context, name, folder, model_name, model):
    """The step's formulas, worked out: its working folder, values, prompts, paths and schema."""
    workflow, scope = context.workflow, context.scope(step)
    workspace = ask_workspace(step, context, folder, scope)
    values = {key: formula(value, scope) for key, value in (step.get("values") or {}).items()}
    template = formula(step.get("prompt"), scope)
    if not isinstance(template, str):
        raise Blocked(f"step {name}: prompt: {step.get('prompt')} is not a text")
    prompt = render(template, values)
    continuing = prompt
    if step.get("continue_prompt") is not None:
        continuing = render(formula(step["continue_prompt"], scope), values)
    losing, unfinished = None, None
    if step.get("lost_prompt") is not None:
        losing = formula(step["lost_prompt"], scope)
        if not isinstance(losing, str):
            raise Blocked(f"step {name}: lost_prompt: {step.get('lost_prompt')} is not a text")
    if step.get("incomplete_prompt") is not None:
        unfinished = formula(step["incomplete_prompt"], scope)
        if not isinstance(unfinished, str):
            raise Blocked(f"step {name}: incomplete_prompt: {step.get('incomplete_prompt')} is not a text")
    environment = None
    if step.get("environment_prompt") is not None:
        environment = formula(step["environment_prompt"], scope)
        if not isinstance(environment, str):
            raise Blocked(f"step {name}: environment_prompt: {step.get('environment_prompt')} is not a text")
    tools = bool(step.get("tools", False))
    own = {"workspace": str(workspace), "folder": str(folder)}  # what must_exist may read
    must_exist = [
        as_path(workflow, formula(path, context.scope(step, own=own)), f"must_exist: {path}")
        for path in step.get("must_exist") or []
    ]
    reads = [as_path(workflow, formula(path, scope), f"reads: {path}") for path in step.get("reads") or []]
    writes = [as_path(workflow, formula(path, scope), f"writes: {path}") for path in step.get("writes") or []]
    schema = None
    if step.get("schema") is not None:
        schema = formula(step["schema"], scope)
        if isinstance(schema, str):
            try:
                schema = json.loads(schema)
            except ValueError as error:
                raise Blocked(f"step {name}: schema is not JSON: {error}") from error
    attempts = max(1, int(formula(step.get("attempts", 1), scope) or 1))
    retry_template, previous_rules = None, {}
    if attempts > 1:
        if step.get("retry_prompt") is None:
            raise Blocked(f"step {name}: attempts is {attempts}, but there is no retry_prompt")
        retry_template = formula(step["retry_prompt"], scope)
        previous_rules = formula(step.get("retry_previous") or {}, scope)
    resume_session = bool(step.get("resume_session", True))
    session_scope = step.get("session_scope", "step")
    if session_scope not in ("step", "run"):
        raise Blocked(f"step {name}: session_scope must be step or run")
    if session_scope == "run" and (context.item_folder is not None
                                   or step.get("resume_session", True) is not True
                                   or not step.get("workspace")):
        raise Blocked(f"step {name}: session_scope run requires a node-level ask, "
                      "resume_session: true, and an explicit stable workspace")
    prior_folders = tuple(ask_history(context, name)) if session_scope == "run" else ()
    saved = read_json_file(folder / "session.json") if resume_session else None
    cross_round = False
    saved_from = folder
    if session_scope == "run":
        if (folder / "session.json").exists() and (not isinstance(saved, dict) or not saved.get("id")):
            raise Blocked(f"step {name}: invalid saved session in {folder}; cannot preserve its thread")
        if not saved and numbered(folder, "call"):
            raise Blocked(f"step {name}: current calls have no saved session; "
                          "refusing to resume an older thread or start a new one")
        if not saved:
            for previous in reversed(prior_folders):
                saved = read_json_file(previous / "session.json")
                if isinstance(saved, dict) and saved.get("id"):
                    cross_round = True
                    saved_from = previous
                    break
                if (previous / "session.json").exists() or numbered(previous, "call"):
                    raise Blocked(f"step {name}: {previous} has proposal calls but no valid saved "
                                  "session; refusing to start a different thread")
        if saved:
            expected = {"backend": model.get("backend"), "model": model.get("model"),
                        "workspace": str(workspace.resolve()), "flow": context.flow, "step": name}
            for key, value in expected.items():
                # Older per-round records only stored backend/id/call. They can be adopted;
                # new records carry the remaining identity for subsequent continuations.
                if key in saved and saved[key] != value:
                    raise Blocked(f"step {name}: saved session {key} differs from this run; "
                                  "cannot resume it with different model/workspace settings")
    return AskPlan(
        name=name,
        model_name=model_name,
        model=model,
        folder=folder,
        inner=context.item_folder is not None,
        workspace=workspace,
        values=values,
        template_name=step.get("prompt") if isinstance(step.get("prompt"), str) else None,
        template=template,
        prompt=prompt,
        continuing=continuing,
        losing=losing,
        unfinished=unfinished,
        environment=environment,
        temp=runtime.session_temp(context.records, workspace) if tools else None,
        shell_reads=[REPOSITORY / str(name) for name in engine.runner_value(workflow, "repository_readable") or []],
        must_exist=must_exist,
        reads=reads,
        writes=writes,
        hidden=hidden_paths(context, reads, writes, workspace),
        schema=schema,
        attempts=attempts,
        retry_template=retry_template,
        valid=step.get("valid") if schema is None else None,  # with a schema: the schema checks
        names=scope,
        previous_rules=previous_rules,
        tools=tools,
        ultracode=bool(step.get("ultracode", False)),
        network=bool(step.get("network", False)),
        resume_session=resume_session,
        # move_aside_if: the names go aside only when it holds (a revision of the same work in
        # the same session keeps them).
        move_aside=list(step.get("move_aside") or [])
        if step.get("move_aside_if") is None or formula(step["move_aside_if"], scope) else [],
        saved=saved if isinstance(saved, dict) and saved.get("id") else None,
        session_scope=session_scope,
        prior_folders=prior_folders,
        cross_round=cross_round,
        saved_from=saved_from,
    )


def ask_history(context, name):
    """Earlier visits of this node-level step in this run/flow, never future replay records.

    Session identity stays in each visit's session.json; no proposer-writable global pointer
    is needed. Prior call folders also supply the baseline for cumulative CLI usage.
    """
    root = context.records / "private" if context.place.private else context.records
    current_round, current_visit = context.place.round, context.place.visit
    rounds = engine.round_folders(root) if current_round is not None else [None]
    found = []
    for number in rounds:
        if number is not None and number > current_round:
            continue
        parent = root / "rounds" / engine.round_name(number) if number is not None else root
        if not parent.is_dir():
            continue
        for path in parent.iterdir():
            suffix = path.name.removeprefix(name + "-")
            visit = 1 if path.name == name else int(suffix) if (
                path.name.startswith(name + "-") and suffix.isdigit()) else None
            if visit is None or not path.is_dir():
                continue
            if number == current_round and visit >= current_visit:
                continue
            marker = read_json_file(path.parent / (path.name + ".json"))
            saved = read_json_file(path / "session.json")
            owner = marker.get("flow") if isinstance(marker, dict) else (
                saved.get("flow") if isinstance(saved, dict) else None)
            if owner is not None and owner != context.flow:
                continue
            found.append(((number or 0, visit), path))
    return [path for _, path in sorted(found)]


def get_ready(plan, context):
    """Before the session: a path a Claude rule cannot name blocks (row 74 of SPEC_v2 7.2); the
    folders are made; the move_aside names go aside when the step starts (no call-NNN/ yet; with
    resume_session: false, before every new session), never on a Continue that goes on with the
    step's work; inputs.json; the warning about other flows that use the same folders (8.6)."""
    if plan.claude:
        for path in [*plan.reads, *plan.writes, plan.workspace, *plan.hidden]:
            if "(" in str(path) or ")" in str(path):
                raise Blocked(
                    f"step {plan.name}: the folder name {path} holds a parenthesis, which would end a "
                    "Claude Code permission rule early; rename it and Continue"
                )
    plan.workspace.mkdir(parents=True, exist_ok=True)
    for path in plan.writes:
        if path.exists() and not path.is_dir():
            raise Blocked(f"step {plan.name}: writes: {path} is not a folder")
        path.mkdir(parents=True, exist_ok=True)  # a folder the session writes (papers/) may not exist yet
    if plan.tools and (not plan.resume_session or not numbered(plan.folder, "call")):
        set_aside(plan.workspace, plan.move_aside, plan.folder / f"set-aside-{next_number(plan.folder, 'call')}")
    if plan.tools:
        runtime.write_json(plan.workspace / "inputs.json", {"step": plan.name, "values": plan.values})
    if plan.schema is not None:
        runtime.write_json(plan.folder / "schema.json", plan.schema)
    if not plan.inner:
        for text in engine.running_elsewhere_warnings(context.workflow, context.flow, context.records, plan.name):
            context.warn(text, source="flow")


def ask_until_answered(plan, context):
    """The session (SPEC_v2 5.5.4 points 2-4): one answer asked for at most `attempts` times,
    each attempt in a new call folder. With a schema, an answer that cannot be decoded or checked
    gets the next attempt with retry_prompt, in a new session; so does a call that failed. A kept
    session (session.json) is resumed with continue_prompt; one that had ended without a
    must_exist path, with incomplete_prompt (unfinished_text). A session that cannot be resumed is
    replaced by a new one in the same working folder (nothing in it is moved), sent lost_prompt
    (else the prompt) and with a warning: when the CLI no longer has it, when its context window
    is full (runtime.SessionFull), or when an earlier call of the step ran a session that no
    session.json names (it was not kept). When no call had started the session (the CLI was
    stopped first), a new one gets the prompt.
    Returns {text, fields, attempt, failures, call, session}; every attempt failed: AttemptsFailed
    (a Blocked)."""
    resuming = plan.saved is not None
    session = plan.saved["id"] if resuming else None
    replacing = None  # the call whose session cannot be resumed, which a new session replaces
    if not resuming and plan.resume_session and session_calls(plan):
        if plan.session_scope == "run":
            raise Blocked(f"step {plan.name}: existing calls have no saved session; "
                          "refusing to start a different proposer thread")
        replacing = session_calls(plan)[-1]
        context.warn(
            f"step {plan.name}: the session of {replacing} cannot be resumed: no session.json names "
            f"it (it was not kept); {replacement_words(plan)}",
            source="call",
            where=str(replacing),
        )
    unfinished = unfinished_text(plan) if resuming else None  # (before a new call-NNN/ is made)
    # A CLI that a killed runner left running is stopped first, whatever the next call does: it
    # must not go on in the same working folder beside a new session.
    runtime.stop_leftovers(attempt_folders(plan.folder), plan.folder)
    text, failures, attempt, lost = "", [], 0, False
    while attempt < plan.attempts:
        attempt += 1
        stop_if_cancelled(context)
        call = plan.folder / f"call-{next_number(plan.folder, 'call')}"
        call.mkdir(parents=True)
        first = attempt == 1
        if not first:
            sent = retry_text(plan, text)
        elif resuming:
            sent = with_environment(plan, plan.prompt) if plan.cross_round else (
                unfinished or plan.continuing)
            if plan.session_scope == "run" and not plan.cross_round:
                sent += "\n\nCurrent task instructions:\n\n" + plan.prompt
        elif replacing is not None:
            sent = lost_text(plan)
        else:
            sent = plan.prompt
        try:
            reuse = resuming and (first or plan.session_scope == "run")
            reply = ask_once(plan, context, call, sent, session if reuse else None,
                             resume=reuse, replaces=replacing if first else None)
        except runtime.SessionMissing as error:
            stop_if_cancelled(context)
            if plan.session_scope == "run":
                raise Blocked(f"step {plan.name}: the persistent proposer session {session} "
                              f"cannot be resumed ({error}); no replacement thread was started") from error
            if lost:  # a second time in a row: an attempt that failed
                text = ""
                failures.append({"attempt": attempt, "error": str(error)})
                continue
            earlier = session_calls(plan)
            replacing = earlier[-1] if earlier else None
            if isinstance(error, runtime.SessionFull):
                words = (f"step {plan.name}: the context window of the session of {replacing or call} "
                         f"is full, so it cannot go on (see {call}): {replacement_words(plan)}")
            elif replacing is None:  # the CLI was stopped before it started the session: nothing was done
                words = (f"step {plan.name}: the CLI has no session {session} (see {call}), which no call "
                         "of the step had started: a new session starts with the prompt")
            else:
                words = (f"step {plan.name}: the CLI no longer has the session of {replacing} (see "
                         f"{call}): {replacement_words(plan)}")
            context.warn(words, source="call", where=str(call))
            lost, resuming, session, attempt = True, False, None, 0
            continue
        except runtime.InfrastructureError as error:
            stop_if_cancelled(context)
            text = ""
            failures.append({"attempt": attempt, "error": str(error)})
            if plan.session_scope == "run" and plan.saved:
                session, resuming = plan.saved["id"], True
            continue
        text = reply.get("text") or ""  # (the CLI's findings reach warnings.jsonl through runtime.WARN)
        if plan.resume_session and reply.get("session_id"):
            session = reply["session_id"]
            if plan.session_scope == "run":
                resuming = True
        answer = {"text": text, "fields": None, "attempt": attempt, "failures": failures, "call": call,
                  "session": session if plan.resume_session else None}
        if plan.schema is None and plan.valid is not None:
            try:
                holds = formula(plan.valid, {**plan.names, "reply": text})
            except FormulaError as error:
                raise Blocked(f"step {plan.name}: valid: {error}") from error
            if not holds:  # as an answer that fails its schema: the next attempt, a new session
                failures.append({"attempt": attempt, "error": "the answer does not hold valid: "
                                 + one_line(plan.valid)})
                continue
        if plan.schema is None:
            return answer  # (an empty text is not a failure here; runtime has warned about it)
        try:
            answer["fields"] = check_answer(decode_answer(text), plan.schema)
        except (TypeError, ValueError) as error:
            failures.append({"attempt": attempt, "error": str(error)})
            continue
        return answer
    message = "; ".join(f"attempt {failure['attempt']}: {failure['error']}" for failure in failures)
    runtime.write_json(
        plan.folder / "error.json",
        {"type": "InfrastructureError", "error": message, "failed_attempts": failures},
    )
    raise AttemptsFailed(f"every attempt of step {plan.name} failed (see {plan.folder / 'error.json'}): "
                         f"{message}", failures)


def attempt_folders(folder):
    """Every attempt of an ask step's calls so far, oldest first: each call-NNN/ after its failed
    attempts (call-NNN/failed-NN/, which runtime set aside before it tried the call again)."""
    found = []
    for call in numbered(folder, "call"):
        found += [*numbered(call, "failed"), call]
    return found


def session_calls(plan):
    """The step's call folders whose CLI started a session (in the call itself or in one of its
    failed attempts), oldest first: the earlier sessions' records."""
    backend = plan.model.get("backend")
    return [
        call
        for folder in (*plan.prior_folders, plan.folder)
        for call in numbered(folder, "call")
        if any(runtime.session_started(folder, backend) for folder in [*numbered(call, "failed"), call])
    ]


def lost_text(plan):
    """What a new session that replaces one that is gone is sent: lost_prompt with the step's
    values, {prompt} (the prompt, as a first session gets it) and {calls} (the call folders of the
    earlier sessions, their records); without lost_prompt, the prompt."""
    if plan.losing is None:
        return plan.prompt
    calls = ", ".join(str(call) for call in session_calls(plan))
    return render(plan.losing, {**plan.values, "prompt": plan.prompt, "calls": calls})


def unfinished_text(plan):
    """What a resumed session is sent when it had ended (its newest call has response.txt and no
    error.json) and a must_exist path is still missing: incomplete_prompt with the step's values
    and {missing} (those paths); None otherwise (a session that was cut off: continue_prompt)."""
    calls = numbered(plan.folder, "call")
    if plan.unfinished is None or not calls:
        return None
    newest = calls[-1]
    if not (newest / "response.txt").is_file() or (newest / "error.json").exists():
        return None
    missing = [str(path) for path in plan.must_exist if not os.path.lexists(path)]
    if not missing:
        return None
    return render(plan.unfinished, {**plan.values, "missing": ", ".join(missing)})


def replacement_words(plan):
    """The end of the warning about a session that is replaced."""
    sent = "the step's lost_prompt" if plan.losing is not None else "the full prompt"
    return f"a new session starts in the same working folder, sent {sent}"


def retry_text(plan, previous):
    """The prompt of attempt 2 and later (SPEC_v2 4.3): retry_prompt with {prompt} (attempt 1's,
    exactly), {schema} (on one line, keys sorted) and {previous} (the earlier answer)."""
    rules = plan.previous_rules
    return render(
        plan.retry_template,
        {
            "prompt": plan.prompt,
            "schema": json.dumps(plan.schema, ensure_ascii=False, sort_keys=True) if plan.schema is not None else "",
            "previous": previous_text(
                previous, rules.get("when_empty", ""), int(rules.get("max_chars", 12000)), rules.get("cut", "")
            ),
        },
    )


def ask_once(plan, context, call, text, session_id, resume, replaces=None):
    """One CLI call in the call folder: the line `ultracode` first when the step asks for it
    (U2; Claude only), the schema file next to it, and the Session that says what it may do. A
    resumed session names the newest earlier call that ran it (resumed_from) and every earlier
    attempt (earlier: runtime takes what they reported off the session's running total); a new
    session that replaces a lost one names that call (replaces)."""
    def first_line(words):
        return f"{ULTRACODE_LINE}\n\n{words}" if plan.ultracode and plan.claude else words

    sent = first_line(text if resume else with_environment(plan, text))
    schema_file = None
    if plan.schema is not None:
        schema_file = call / "schema.json"
        runtime.write_json(schema_file, plan.schema)
    resumed_from, earlier = None, ()
    if resume:
        earlier = tuple(attempt for folder in (*plan.prior_folders, plan.folder)
                        for attempt in attempt_folders(folder) if attempt != call)
        backend = plan.model.get("backend")
        ran = [folder for folder in earlier if runtime.session_started(folder, backend) == session_id]
        newest = ran[-1] if ran else None
        if newest is None and plan.saved.get("call"):
            source = plan.saved_from or plan.folder
            newest = source / plan.saved["call"]
        resumed_from = relative_to(newest, context.records) if newest is not None else None
    session = runtime.Session(
        kind="ask",
        step=relative_to(plan.folder, context.records),
        model_name=plan.model_name,
        tools=plan.tools,
        ultracode=plan.ultracode and plan.claude,
        access=make_access(plan.reads, plan.writes, plan.network, plan.temp),
        hidden=tuple(str(path) for path in plan.hidden),
        shell_reads=tuple(str(path) for path in plan.shell_reads if path.exists()),
        profile=f"mh_{plan.model_name}",
        schema=schema_file,
        session_id=session_id,
        resume=resume,
        keep=plan.resume_session,
        resumed_from=resumed_from,
        replaces=relative_to(replaces, context.records) if replaces is not None else None,
        earlier=earlier,
        record={
            "template": plan.template_name,
            "template_sha256": sha256_text(plan.template),
            "values": {key: shown_value(value) for key, value in plan.values.items()},
        },
    )

    def retry_hook(failed):
        """Before a retry of a call that failed for a passing reason: what the failed attempt
        wrote of the move_aside names goes with its records (call-NNN/failed-NN/). Not with
        resume_session: the retry resumes the session that attempt ran (runtime.ask_call), or,
        when the CLI had not started it, starts one in the folder as the step's sessions left it."""
        if not plan.resume_session:
            set_aside(plan.workspace, plan.move_aside, Path(failed))

    def remember(found):
        """session.json: the kept session's id, as soon as the CLI has it (Claude: before it
        starts), so that even a Force stop leaves it for Continue to resume."""
        if plan.session_scope == "run" and resume and found != session_id:
            raise Blocked(f"step {plan.name}: the CLI reported a different persistent session ID")
        record = {"backend": plan.model.get("backend"), "id": found,
                  "created": engine.now(), "call": call.name}
        if plan.session_scope == "run":
            record.update(model=plan.model.get("model"), workspace=str(plan.workspace.resolve()),
                          flow=context.flow, step=plan.name)
        runtime.write_json(plan.folder / "session.json", record)
        if plan.session_scope == "run":
            plan.saved, plan.saved_from = record, plan.folder

    if resume and plan.session_scope == "run":
        remember(session_id)  # Save the inherited ID before a pause/crash can interrupt launch.

    reply = runtime.ask_call(
        plan.model,
        sent,
        call,
        plan.workspace,
        session,
        output_schema=schema_file if not plan.claude else None,
        cancel_event=context.cancel_event,
        on_retry=retry_hook,
        on_session=remember if plan.resume_session and (not resume or plan.session_scope == "run") else None,
        resume_prompt=first_line(plan.continuing + ("\n\nCurrent task instructions:\n\n" + plan.prompt
                                                   if plan.session_scope == "run" else "")),
    )
    if plan.session_scope == "run":
        found = reply.get("session_id")
        if not found or (resume and found != session_id):
            raise Blocked(f"step {plan.name}: the CLI did not preserve its persistent session ID")
        remember(found)
    return reply


def with_environment(plan, text):
    """The first message of a new session: `text`, then environment_prompt's text (when the step
    has one) after a blank line, with the step's values and {temp} (the session's temp folder)
    filled. A resumed session has had it already: it is sent only the continue text."""
    if plan.environment is None:
        return text
    facts = render(plan.environment, {**plan.values, "temp": str(plan.temp or "")})
    return f"{text.rstrip()}\n\n{facts}"


def ask_outputs(plan, step, answer):
    """After the session (SPEC_v2 5.5.4 point 5): every must_exist path must exist (else
    Blocked); keep copies names into the step's folder; an inner step's try writes result.json."""
    missing = [path for path in plan.must_exist if not os.path.lexists(path)]
    if missing:
        then = "Continue resumes the session" if plan.resume_session else "Continue runs the step again"
        raise Blocked(f"the session ended without {missing[0]} (see {answer['call']}); {then}")
    for entry in step.get("keep") or []:
        keep_entry(plan.workspace / entry, plan.folder / entry)
    outputs = {"text": "" if plan.schema is not None else answer["text"]}
    outputs.update(answer["fields"] or {})
    outputs.update(
        attempts=answer["attempt"],
        failed_attempts=answer["failures"],
        workspace=str(plan.workspace),
        folder=str(plan.folder),
        calls=len(numbered(plan.folder, "call")),
        session=answer["session"],
        model=plan.model.get("model"),
        effort=plan.model.get("effort"),
    )
    if plan.inner:
        result = dict(answer["fields"] or {})
        if plan.schema is None:
            result["text"] = answer["text"]
        result.update(
            attempts=answer["attempt"],
            failed_attempts=answer["failures"],
            model=plan.model.get("model"),
            effort=plan.model.get("effort"),
        )
        runtime.write_json(plan.folder / "result.json", result)
    return outputs


def stop_if_cancelled(context):
    """A step asked to stop (Pause, or a for_each that cancels its items) starts no call."""
    if cancelled(context):
        runtime.INTERRUPT.check()
        raise runtime.InfrastructureError("Evaluation cancelled")


def ask_workspace(step, context, folder, scope):
    if step.get("workspace") is None:
        return folder / "workspace"
    return as_path(context.workflow, formula(step["workspace"], scope), f"workspace: {step['workspace']}")


def ask_try(parent, name, step, context):
    """The try folder of an inner ask step: the latest <id>-NNN with a result.json is reused (its
    outputs are returned); one whose calls were cut off (a pause, a usage limit, an outage, a
    crash: it has a call-NNN/ or a session.json, and no error.json, which says that every attempt
    failed) goes on, and its session is resumed; else a new one is made (also after the records
    of the first version, which have no call-NNN/)."""
    tries = numbered(parent, name)
    if tries:
        result = read_json_file(tries[-1] / "result.json")
        if isinstance(result, dict):
            folder = tries[-1]
            outputs = {"text": result.get("text", "")}
            outputs.update({key: value for key, value in result.items() if key != "text"})
            outputs.update(
                workspace=str(ask_workspace(step, context, folder, context.scope(step))),
                folder=str(folder),
                calls=len(numbered(folder, "call")),
                session=None,
            )
            return folder, outputs
        latest = tries[-1]
        cut_off = numbered(latest, "call") or (latest / "session.json").is_file()
        if cut_off and not (latest / "error.json").exists():
            return latest, None
    folder = next_folder(parent, name)
    folder.mkdir(parents=True)
    return folder, None


def set_aside(workspace, names, target):
    """move_aside: the names go from the working folder into `target`, made only when something
    moves: <step folder>/set-aside-NNN/ when the step starts (NNN: the call about to start), or,
    with resume_session: false, a failed attempt's call-NNN/failed-NN/ before its retry. Nothing
    is made in their place."""
    for entry in names:
        source = workspace / entry
        if os.path.lexists(source):
            target.mkdir(parents=True, exist_ok=True)
            os.rename(source, target / entry)


def keep_entry(source, target):
    """`keep`: a file or folder of the working folder copied into the step's folder. A link is
    not followed (it is left out, and a folder's links are copied as links): the session could
    point one at a file it may not read, which the records would then show it."""
    if not os.path.lexists(source) or source.is_symlink():
        return
    if source.is_dir():
        if target.exists():
            shutil.rmtree(target)
        shutil.copytree(source, target, symlinks=True, ignore=shutil.ignore_patterns("__pycache__"))
    elif source.is_file():
        shutil.copy2(source, target)


def relative_to(path, records):
    try:
        return Path(path).relative_to(records).as_posix()
    except ValueError:
        return str(path)


def shown_value(value):
    """A value as request.json keeps it (SPEC_v2 4.1: how the prompt was made): a text cut to its
    first 2,000 characters, with its length and sha256; anything else as it is."""
    if isinstance(value, str):
        return {"text": value[:2000], "characters": len(value), "sha256": sha256_text(value)}
    return value


def decode_answer(text):
    """The JSON object of an answer (SPEC_v2 4.4, critic.py:96-125): the whole text; else, fenced
    with ``` on its first and last lines, the inside; else the last complete {...} object in it.
    Raises ValueError or TypeError."""
    value = (text or "").strip()
    if not value:
        raise ValueError("The model completed without a final structured response.")
    if value.startswith("```") and value.endswith("```"):
        lines = value.splitlines()
        if len(lines) >= 3:
            value = "\n".join(lines[1:-1]).strip()
    try:
        result = json.loads(value)
    except json.JSONDecodeError:
        pass
    else:
        if not isinstance(result, dict):
            raise TypeError("The model returned a structured value that is not an object.")
        return result
    decoder, objects, offset = json.JSONDecoder(), [], 0
    while True:
        start = value.find("{", offset)
        if start < 0:
            break
        try:
            candidate, length = decoder.raw_decode(value[start:])
        except json.JSONDecodeError:
            offset = start + 1
            continue
        if isinstance(candidate, dict):
            objects.append(candidate)
        offset = start + max(length, 1)
    if objects:
        return objects[-1]
    raise ValueError("The model returned malformed structured JSON.")


SCHEMA_TYPES = {
    "string": lambda value: isinstance(value, str),
    "number": lambda value: isinstance(value, (int, float)) and not isinstance(value, bool),
    "integer": lambda value: isinstance(value, int) and not isinstance(value, bool),
    "boolean": lambda value: isinstance(value, bool),
}


def check_answer(answer, schema):
    """Hold an answer to a JSON schema of the subset of SPEC_v2 4.4 (critic.py:128-141,
    generalized): an object; properties of type string, number, integer or boolean, each with an
    optional enum; required; additionalProperties: false. Raises ValueError or TypeError."""
    if not isinstance(answer, dict):
        raise TypeError("The model returned a structured value that is not an object.")
    properties = schema.get("properties") or {}
    if schema.get("additionalProperties") is False:
        extra = sorted(set(answer) - set(properties))
        if extra:
            raise ValueError(f"Structured output contains unsupported properties: {extra}")
    for name in schema.get("required") or []:
        if name not in answer:
            raise ValueError(f"Structured output field $.{name} is missing")
    for name, rule in properties.items():
        if name not in answer:
            continue
        kind = rule.get("type")
        if kind in SCHEMA_TYPES and not SCHEMA_TYPES[kind](answer[name]):
            raise TypeError(f"Structured output field $.{name} is not a {kind}")
        if "enum" in rule and answer[name] not in rule["enum"]:
            raise ValueError(f"Structured output field $.{name} is not one of {rule['enum']}")
    return answer


def previous_text(raw, when_empty, max_chars, cut):
    """{previous} of a retry prompt (SPEC_v2 4.3, critic.py:64-82): the previous answer without
    outer blank space; when_empty when there is none; when longer than max_chars, its first and
    last max_chars // 2 characters joined by cut."""
    previous = (raw or "").strip()
    if not previous:
        return when_empty
    if len(previous) > max_chars:
        half = max_chars // 2
        return previous[:half] + cut + previous[-half:]
    return previous


# --- compute --------------------------------------------------------------------------------------


def compute_values(step, context):
    """Every name of a compute step, worked out in order; each formula sees the names above it."""
    names = context.scope(step)
    values = {}
    for name, text in (step.get("compute") or {}).items():
        values[name] = names[name] = formula(text, names)
    return values


def kept_outputs(step, values):
    """The compute step's outputs: the names of `outputs` (every name when it is not given)."""
    keep = step.get("outputs")
    if keep is None:
        return dict(values)
    return {name: values[name] for name in keep if name in values}


def compute(step, context):
    """Named values from formulas (SPEC_v2 2.6.5): pure, worked out at every visit."""
    return kept_outputs(step, compute_values(step, context))


# --- choose ---------------------------------------------------------------------------------------


def choose(step, context):
    """Pick one round by ordered figures (SPEC_v2 2.6.6, 5.5.5): one candidate per round in which
    the step `candidates` finished (its outputs and `round`); the first figure on which two
    differ decides (a missing figure last); equal on every figure: the later round. The chosen
    round's folder of the step `copy` is copied into this step's folder."""
    flow = context.workflow.flows[context.flow]
    counter = engine.round_variable(flow)
    if not counter:
        raise Blocked(f"step {context.step_name}: choose needs a flow with rounds (a node with new_round)")
    wanted = step.get("candidates")
    order = step.get("order") or []
    candidates = []
    for number in engine.round_folders(context.records):
        if context.place.round is not None and number > context.place.round:
            continue
        found = engine.last_done(context.records, flow, counter, number, wanted, context.workflow)
        if found is not None:
            marker, _ = found
            candidates.append({**(marker.get("outputs") or {}), "round": number})
    if not candidates:
        raise Blocked(f"nothing to choose from: step {wanted} finished in no round")

    def compare(first, second):
        for rule in order:
            how, name = next(iter(rule.items()))
            one, other = first.get(name), second.get(name)
            if one == other:
                continue
            if one is None:
                return 1
            if other is None:
                return -1
            better = one > other if how == "most" else one < other
            return -1 if better else 1
        return second["round"] - first["round"]

    ranking = sorted(candidates, key=cmp_to_key(compare))
    chosen = ranking[0]
    result = {"round": chosen["round"], "folder": None, "files": {}, "ranking": ranking}
    if step.get("copy"):
        found = engine.last_done(
            context.records, flow, counter, chosen["round"], step["copy"], context.workflow
        )
        if found is None:
            raise Blocked(f"step {step['copy']} has no finished folder in round {chosen['round']}")
        _, source = found
        copied = copy_folder(source, context.place.folder, None, context, f"copy: {step['copy']}")
        result.update(folder=copied["folder"], files=copied["files"])
    return result


# --- trash ----------------------------------------------------------------------------------------


def trash_step(step, context):
    """Move a folder's contents to the macOS Trash, or with `to:` into an archive folder (SPEC_v2
    2.6.7, 8.2): never a delete. When the
    Trash refuses, the staged folder stays next to the folder, with a warning, and the flow goes
    on. Outputs: moved (names), trash_name, in_trash. Another run.py whose flow uses the folder
    is warned about first (engine.running_elsewhere_warnings)."""
    for text in engine.running_elsewhere_warnings(context.workflow, context.flow, context.records, context.step_name):
        context.warn(text, source="flow")
    scope = context.scope(step)
    folder = as_path(context.workflow, formula(step.get("folder"), scope), f"folder: {step.get('folder')}")
    context.place.folder.mkdir(parents=True, exist_ok=True)
    if step.get("to"):  # an archive folder instead of the Trash: the web UI's Library brings it back
        target = as_path(context.workflow, formula(step.get("to"), scope), f"to: {step.get('to')}")
        result = trash.archive_contents(folder, list(step.get("keep") or []), target, context.place.folder / "staged.json")
        if result["moved"]:
            runtime.note(f"Moved to the archive {target / result['trash_name']}: {', '.join(result['moved'])}")
        else:
            runtime.note(f"Nothing to archive: {folder} holds nothing but {list(step.get('keep') or [])}")
        return {"moved": result["moved"], "trash_name": result["trash_name"], "in_trash": True}
    result = trash.move_to_trash(folder, list(step.get("keep") or []), context.place.folder / "staged.json")
    if result["error"]:
        staged = folder.parent / result["trash_name"]
        context.warn(
            f"could not move {staged} to the Trash ({result['error']}): it stays there; move it "
            "to the Trash yourself",
            where=str(staged),
        )
    elif result["moved"]:
        runtime.note(f"Moved to the Trash, in the folder {result['trash_name']!r}: {', '.join(result['moved'])}")
    else:
        runtime.note(f"Nothing to move to the Trash: {folder} holds nothing but {list(step.get('keep') or [])}")
    return {"moved": result["moved"], "trash_name": result["trash_name"], "in_trash": result["in_trash"]}


def build(step, context):
    import program  # program imports this module

    return program.build_step(step, context)


def run_program(step, context):
    import program

    return program.run_program_step(step, context)


KINDS = {
    "copy": copy,
    "for_each": for_each,
    "run_harness": run_harness,
    "build": build,
    "run_program": run_program,
    "ask": ask,
    "compute": compute,
    "choose": choose,
    "trash": trash_step,
}


# --- What a session may not read (SPEC_v2 5.9) ----------------------------------------------------

REPOSITORY = Path(__file__).resolve().parent.parent  # the repository folder (runtime.ROOT)


def yaml_paths(workflow):
    """The workflow file as given and as resolved, and the files its texts are read from (the
    judge's prompt among them: prompts/ inside the repository is hidden anyway, but a workflow
    file elsewhere may name prompt files elsewhere)."""
    given = Path(os.path.abspath(getattr(workflow, "given", None) or workflow.path))
    files = [Path(path) for path in (getattr(workflow, "text_files", None) or {}).values()]
    return list(dict.fromkeys([given, Path(workflow.path).resolve(), *files]))


def never_readable(workflow):
    return [
        Path(os.path.expanduser(str(path)))
        for path in engine.runner_value(workflow, "never_readable") or []
        if path
    ]


def hidden_paths(context, reads, writes, workspace):
    """Every path the session may not read (SPEC_v2 5.9), recursive:
    (a) inside the repository, everything off the way to the granted folders (reads, writes, the
        working folder): in every folder on the way down to one of them, each entry that does not
        lead to one is hidden; at the top, runner.repository_readable is excepted;
    (b) the private/ and sandbox/ folders of the records folder and of every folder next to it,
        and the judge/ folder of a v1 run next to it;
    (c) the workflow file, as given and as resolved, and the prompt files its texts name;
    (d) every folder of `folders` the step neither reads nor writes;
    (e) runner.never_readable.
    A hidden folder that holds a granted folder is opened the same way, level by level."""
    workflow = context.workflow
    granted = [Path(path).resolve() for path in [*reads, *writes, workspace]]
    repository = REPOSITORY.resolve()
    readable = set(engine.runner_value(workflow, "repository_readable") or [])
    candidates = [repository]
    records = Path(context.records).resolve()
    neighbours = [records]
    if records.parent.is_dir():
        neighbours += [path for path in sorted(records.parent.iterdir()) if path.is_dir()]
    for folder in neighbours:
        for name in ("private", "sandbox", "judge"):
            path = folder / name
            if folder == records and name != "judge" or path.exists():
                candidates.append(path)
    candidates += yaml_paths(workflow)
    used = {path for path in granted}
    for path in (workflow.folders or {}).values():
        if path and Path(str(path)).resolve() not in used:
            candidates.append(Path(str(path)).resolve())
    candidates += never_readable(workflow)
    hidden = []
    for path in candidates:
        hidden += opened(path, granted, readable if path == repository else set())
    return sorted(set(hidden))


def opened(path, granted, readable):
    """`path` hidden, or, when it holds granted folders, its entries that lead to none of them,
    level by level (runtime.hidden_paths's rule, applied to every granted folder)."""
    path = Path(path)
    inside = [folder for folder in granted if folder == path or path in folder.parents]
    if not inside:
        return [path]
    if any(folder == path for folder in inside):
        return []  # the granted folder itself: everything in it may be read
    hidden = []
    try:
        entries = sorted(path.iterdir())
    except OSError:
        return []
    for entry in entries:
        if entry.name in readable:
            continue
        hidden += opened(entry, inside, set())
    return hidden
