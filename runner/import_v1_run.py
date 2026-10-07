"""Import a run of the old format (v1) into the records folder of a v2 search (SPEC_v2 9, U14).

A one-off script, outside run.py. From the repository folder:

    .venv/bin/python -B runner/import_v1_run.py --config workflows/workflow.local.yaml \\
        --from-run runs/tcs --from-memory memory [--to runs/tcs2] [--dry-run] \\
        [--keep-unfinished-round]

It copies every COMPLETE round of the old run (runs/tcs, with memory/harness1 .. harnessN) into a
NEW records folder, laid out as a v2 search leaves it after round N, and leaves that run paused
after round N: `run.py search` then goes on with round N+1, Propose. The originals are only read.

  round 1, seeded    rounds/01/use_seed/ (the seed, as round 1 evaluated it) + use_seed.json;
                     proposal.json says "skipped"
  round k, proposed  rounds/0k/proposal/: every old proposal-NNN/ as call-NNN/, and rationale.md;
                     proposal.json (the last proposal without an error.json counts); use_seed.json
                     says "skipped"
  every round        rounds/0k/harness/ + harness.json; rounds/0k/evaluation/: items.json, one
                     folder per problem (the old files as they are; result.json in v2's shape), one
                     item marker per problem, and evaluation.json (the workflow's summary)
  private/           the judge's records (every judge-NNN/ of every problem; the one the old
                     result.json names counts), the markers of the judge's answers, the first copy
                     of the workflow file, and the old run's own files (imported-v1/)
  workspace/         the old proposer's workspace (the files the old runner wrote for the old
                     proposer are put in private/imported-v1/workspace/ instead)
  run.json, now.json, warnings.jsonl, monitor.jsonl, limits_baseline.json, rounds/index.md|json

A round that the old run was stopped in (its harness is frozen, its evaluation is not over) is
not complete and is left out, with a warning. With --keep-unfinished-round it is imported as far as
it got: its proposal (the proposer's session is not paid for twice), its harness and the problems
that had finished; the run is then paused inside that round's evaluation and Continue evaluates the
other problems (a harness run the old run had paused starts a new try; its old folder stays).

Nothing is refused that can be done: what is left out (a round that did not finish, a link, a file
that is missing) is a warning, printed and kept in the new run's warnings.jsonl. The new folder is
built in <to>.importing/ and renamed at the end; when <to> exists and is not empty, the result goes
to <to>-<YYYYMMDD-HHMMSS> instead and the report says so. --dry-run prints the plan and writes
nothing.
"""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import engine
import runtime
import steps
import workflow as workflow_file
from workflow import SKIPPED, FormulaError

ROOT = Path(__file__).resolve().parent.parent  # the repository: this file is in runner/
FLOW = "search"
SEED_STEP, PROPOSAL_STEP, HARNESS_STEP, EVALUATION_STEP = (
    "use_seed",
    "proposal",
    "harness",
    "evaluation",
)
# The nodes of those steps in the shipped search, for a file that does not name them.
NODES = {
    SEED_STEP: "propose",
    PROPOSAL_STEP: "propose",
    HARNESS_STEP: "evaluate",
    EVALUATION_STEP: "evaluate",
}
# What the old runner wrote into the old proposer's workspace for the old proposer (they speak of
# an incumbent, a memory folder and a research journal that no longer exist): put aside in
# private/imported-v1/workspace/ instead of staying in the proposer's folder.
OLD_WORKSPACE_FILES = (
    "context.json",
    "current_batch.json",
    "memory_index.json",
    "memory_index.md",
    "research.md",
    "source_access",
)
# The old files of a problem's evaluation that v2 does not use as they are: result.json is written
# again in v2's shape; all three are kept in private/imported-v1/.
OLD_PROBLEM_FILES = ("result.json", "solver.json", "evaluation.json")
# What a harness folder of the old memory holds besides the problems and the proposals.
KNOWN_HARNESS_FILES = (
    "origin.json",
    "seed.json",
    "source.json",
    "batch.json",
    "result.json",
    "rationale.md",
    "src",
    ".claude",
)
# Float differences with the old totals that are no difference (SPEC_v2 9.2): the old run summed
# the seconds unrounded and kept the mean memory to one decimal. Counts and token sums: exact.
TOLERANCE = {
    "seconds": 0.001,
    "seconds_solved": 0.001,
    "memory_peak_mb": 0.05,
    "memory_peak_mb_max": 0.05,
}
FLOAT_TOLERANCE = 0.0005
LEFT_OUT = (
    "the old run's .lock, sandbox/ and waiting files",
    "problem_<id>/problem.json of the old memory (bookkeeping)",
    "names that start with '.' and __pycache__ in the frozen harnesses (the engine's own rule)",
    "empty .claude/ folders that Claude Code left in the old folders",
)


class Stop(Exception):
    """The import cannot go on (the message says why): exit code 1."""


class Incomplete(Exception):
    """A round of the old run did not finish: it is not imported."""


def say(text=""):
    print(text, flush=True)


def stamp(seconds):
    """A file's modification time as the records write times (local time with its offset)."""
    return datetime.fromtimestamp(seconds).astimezone().isoformat(timespec="seconds")


def sha256_of(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def first(*values):
    """The first value that is not None."""
    return next((value for value in values if value is not None), None)


# --- Warnings, counts, and the reading of the old files ----------------------------------------------


@dataclass
class Report:
    """What the import found and did. Warnings go to the new run's warnings.jsonl (source "import");
    nothing in here stops the import."""

    warnings: list = field(default_factory=list)
    notes: list = field(default_factory=list)  # lines of the report that are no warnings
    files: int = 0
    bytes: int = 0
    judge_records: int = 0

    def warn(self, text, where="", round=None, item=None):
        self.warnings.append({"text": text, "where": str(where), "round": round, "item": item})


class Reader:
    """Reads the old run. It remembers every source file it opened (with its size and modification
    time at that moment), so that the report can show that none of them changed."""

    def __init__(self):
        self.stats = {}

    def see(self, path):
        path = Path(path)
        if path not in self.stats:
            try:
                info = path.stat()
                self.stats[path] = (info.st_size, info.st_mtime_ns)
            except OSError:
                self.stats[path] = None
        return path

    def json(self, path):
        """A JSON file's value, or None when it is missing or cannot be read."""
        try:
            return json.loads(self.see(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def text(self, path):
        """A text file read with line ends made LF (as the engine reads a proof), or None."""
        try:
            with open(self.see(path), encoding="utf-8", newline=None) as stream:
                return stream.read()
        except (OSError, ValueError):
            return None

    def changed(self):
        """The sources whose size or modification time is not what it was when they were opened."""
        found = []
        for path, before in self.stats.items():
            try:
                info = path.stat()
                now = (info.st_size, info.st_mtime_ns)
            except OSError:
                now = None
            if now != before:
                found.append(path)
        return sorted(found)


class Out:
    """Where the new records are written. Every path given to it is a path in the FINAL folder (the
    markers hold final paths); it writes them under the staging folder. With dry=True it writes
    nothing and only counts."""

    def __init__(self, final, stage, dry, reader, report):
        self.final, self.stage, self.dry = Path(final), Path(stage), dry
        self.reader, self.report = reader, report
        self.copied = []  # (source, staged file): compared at the end

    def real(self, path):
        return self.stage / Path(path).relative_to(self.final)

    def mkdir(self, path):
        if not self.dry:
            self.real(path).mkdir(parents=True, exist_ok=True)

    def json(self, path, value):
        if not self.dry:
            runtime.write_json(self.real(path), value)

    def marker(self, path, record):
        if not self.dry and record is not None:
            engine.write_marker(self.real(path), record)

    def copy(self, source, path, count=True):
        """One file, as it is (its bytes and its modification time)."""
        source = self.reader.see(source)
        if count:
            self.report.files += 1
            self.report.bytes += source.stat().st_size
        if self.dry:
            return
        target = self.real(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        self.copied.append((source, target))

    def copy_log(self, source, path):
        """A log the old run may still be appending to: copied up to its last complete line."""
        source = self.reader.see(source)
        data = source.read_bytes()
        data = data[: data.rfind(b"\n") + 1]
        self.report.files += 1
        self.report.bytes += len(data)
        if not self.dry:
            target = self.real(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            shutil.copystat(source, target)

    def verify(self):
        """Every copied file has the bytes of its source: the sha256 of both are compared."""
        for source, target in self.copied:
            if sha256_of(source) != sha256_of(target):
                self.report.warn(f"the copy of {source} differs from the file", source)


def has_file(folder):
    """Whether a regular file lies anywhere below a folder."""
    return any(files for _, _, files in os.walk(folder))


def tree_files(source, report, *, frozen=False, leave=()):
    """What to copy from a folder: ([relative folders], [(relative file, file)]), in order. Links
    are left out (one warning for the folder). In a frozen harness (frozen=True) the engine's own
    rule applies: names that start with "." and __pycache__ are left out, and no folders are made
    that hold no file. Otherwise everything is copied as it is, except folders named .claude that
    hold no file (Claude Code leaves them behind). `leave`: top-level names to leave out."""
    folders, files, links = [], [], []
    source = Path(source)
    for current, names, entries in os.walk(source):
        here = Path(current)
        kept = []
        for name in sorted(names):
            path = here / name
            relative = path.relative_to(source)
            if len(relative.parts) == 1 and name in leave:
                continue
            if frozen and (name.startswith(".") or name == "__pycache__"):
                continue
            if path.is_symlink():
                links.append(path)
                continue
            if name == ".claude" and not has_file(path):
                continue
            kept.append(name)
            if not frozen:
                folders.append(relative.as_posix())
        names[:] = kept
        for name in sorted(entries):
            path = here / name
            relative = path.relative_to(source)
            if len(relative.parts) == 1 and name in leave:
                continue
            if frozen and name.startswith("."):
                continue
            if path.is_symlink():
                links.append(path)
            elif path.is_file():
                files.append((relative.as_posix(), path))
    if links:
        report.warn(
            f"{len(links)} link(s) in {source} are not copied (the first: {links[0]})", source
        )
    return folders, files


def copy_tree(out, source, target, *, frozen=False, leave=()):
    """Copy a folder to `target` (a path in the final folder). For a frozen harness it returns
    {relative file: sha256} of what was copied (the `files` of a copy step's marker)."""
    folders, files = tree_files(source, out.report, frozen=frozen, leave=leave)
    out.mkdir(target)
    for relative in folders:
        out.mkdir(Path(target) / relative)
    hashes = {}
    for relative, path in files:
        out.copy(path, Path(target) / relative)
        if frozen:
            hashes[relative] = sha256_of(path)
    return dict(sorted(hashes.items()))


def numbered(folder, prefix):
    """The sub-folders <prefix>-NNN of a folder, in order."""
    found = []
    if Path(folder).is_dir():
        for path in Path(folder).iterdir():
            head, _, number = path.name.rpartition("-")
            if head == prefix and number.isdigit() and path.is_dir():
                found.append((int(number), path))
    return [path for _, path in sorted(found)]


def times_under(*paths):
    """(earliest, latest) modification time of the files under some folders or files."""
    found = []
    for path in paths:
        path = Path(path)
        if path.is_file():
            found.append(path.stat().st_mtime)
        for current, _, names in os.walk(path):
            found += [
                os.stat(os.path.join(current, name)).st_mtime
                for name in names
                if not os.path.islink(os.path.join(current, name))
            ]
    return (min(found), max(found)) if found else (0.0, 0.0)


# --- The old run, read -------------------------------------------------------------------------------


@dataclass
class OldProblem:
    item: dict  # the item of items.json
    name: str  # problem_<id>
    folder: Path  # memory/harnessK/problem_<id>/evaluation_harnessK_challenger
    result: dict  # the old result.json
    solver: dict  # the old solver.json
    verdict: Optional[dict]  # verdict.json
    fixed_proof: str  # judge-fixed-proof.md ("" when there is none)
    output: str  # the returned proof, line ends made LF ("" unless the solver finished)
    judges: list  # the judge-NNN folders of the old run, in order
    counted: Optional[Path]  # the one the old result.json names
    answer: dict  # the counted judge's result.json
    started: float
    ended: float
    finished: bool = True  # False: the old run had not finished this problem


@dataclass
class OldRound:
    number: int
    harness: str
    folder: Path  # memory/harnessK
    seed: Optional[dict]  # seed.json: the round started from a seed harness
    proposals: list  # proposal-NNN folders, in order
    counted: Optional[Path]  # the last proposal without an error.json
    rationale: Optional[Path]
    items: list
    problems: list
    scores: dict  # challenger_scores of the old round
    unfinished: bool = False  # the old run was stopped inside this round's evaluation


@dataclass
class OldRun:
    run: Path
    memory: Path
    info: dict  # the old run.json
    id: str
    baseline: dict  # limits_baseline.json
    rounds: list = field(default_factory=list)


def read_old_run(reader, run, memory, report, items_of, keep_unfinished=False):
    """The old run's identity and its complete rounds, in order. `items_of(number, batch)` gives
    the items of a round. With keep_unfinished, a last round that was stopped inside its
    evaluation, but has its harness, is read too (OldRound.unfinished)."""
    info = reader.json(run / "run.json")
    if not isinstance(info, dict) or not info.get("id"):
        raise Stop(
            f"nothing to import: {run} holds no run.json with an id (not a run of the old format)"
        )
    baseline = reader.json(run / "limits_baseline.json")
    old = OldRun(
        run=run,
        memory=memory,
        info=info,
        id=str(info["id"]),
        baseline=baseline if isinstance(baseline, dict) else {},
    )
    number, stopped = 0, False
    while True:
        number += 1
        pointer = reader.json(run / "rounds" / f"{number:03d}.json")
        if not isinstance(pointer, dict) or not pointer.get("harness"):
            break
        harness = str(pointer["harness"])
        if stopped:
            report.warn(
                f"round {number} ({harness}) of the old run comes after a round that did not "
                "finish: it is not imported",
                memory / harness,
                round=number,
            )
            continue
        try:
            old.rounds.append(read_round(reader, old, number, harness, report, items_of))
        except Incomplete as why:
            stopped = True
            if keep_unfinished:
                again = keep_round(reader, old, number, harness, report, items_of)
                if again is None:
                    continue
                why = f"{why}; and it cannot be kept: {again}"
            keepable = (memory / harness / "src").is_dir() and (
                memory / harness / "batch.json"
            ).is_file()
            hint = (
                " Its harness is finished: --keep-unfinished-round imports it, with its proposal and the "
                "problems that finished, and Continue evaluates the rest."
                if keepable and not keep_unfinished
                else ""
            )
            report.warn(
                f"round {number} ({harness}) of the old run is not complete ({why}): it is not "
                f"imported, nor are the rounds after it; their files stay where they are.{hint}",
                memory / harness,
                round=number,
            )
    if not old.rounds:
        raise Stop(
            f"nothing to import: {run} has no complete round (rounds/001.json, and "
            "memory/harness1/result.json with status complete, are needed)"
        )
    return old


def keep_round(reader, old, number, harness, report, items_of):
    """Read the round that the old run was stopped in (its harness is frozen, its evaluation is
    not over) and add it to the run; None, or why the round cannot be kept (it has no harness)."""
    try:
        round_ = read_round(reader, old, number, harness, report, items_of, unfinished=True)
    except Incomplete as why:
        return str(why)
    old.rounds.append(round_)
    if round_.unfinished:
        done = sum(1 for problem in round_.problems if problem.finished)
        report.warn(
            f"round {number} ({harness}) of the old run was stopped inside its evaluation: its "
            f"proposal, its harness and the {done} of {len(round_.problems)} problems that had "
            "finished are imported; Continue evaluates the others",
            old.memory / harness,
            round=number,
        )
    return None


def read_round(reader, old, number, harness, report, items_of, unfinished=False):
    folder = old.memory / harness
    result = reader.json(folder / "result.json")
    if not unfinished and (not isinstance(result, dict) or result.get("status") != "complete"):
        raise Incomplete(f"{harness}/result.json does not say complete")
    batch = reader.json(folder / "batch.json")
    if not isinstance(batch, list) or not batch:
        raise Incomplete(f"{harness}/batch.json is missing")
    if not (folder / "src").is_dir():
        raise Incomplete(f"{harness}/src is missing")
    origin = reader.json(folder / "origin.json") or {}
    if origin.get("run_id") != old.id or origin.get("iteration") != number:
        report.warn(
            f"{harness}/origin.json names run {origin.get('run_id')}, round "
            f"{origin.get('iteration')}, not this run's round {number}",
            folder / "origin.json",
            round=number,
        )
    seed = reader.json(folder / "seed.json")
    seed = seed if isinstance(seed, dict) else None
    items = items_of(number, batch)
    problems = [
        read_problem(reader, old, number, harness, item, report, unfinished) for item in items
    ]
    proposals = numbered(folder, "proposal")
    counted = next(
        (path for path in reversed(proposals) if not (path / "error.json").exists()), None
    )
    if seed is None and proposals and counted is None:
        counted = proposals[-1]
        report.warn(
            f"every proposal of {harness} has an error.json: the last one ({counted.name}) counts",
            folder,
            round=number,
        )
    if seed is None and not proposals:
        report.warn(
            f"{harness} was not seeded and has no proposal-NNN/ folder: it has no proposer "
            "record",
            folder,
            round=number,
        )
    rationale = folder / "rationale.md" if (folder / "rationale.md").is_file() else None
    extra = sorted(
        path.name
        for path in folder.iterdir()
        if path.name not in KNOWN_HARNESS_FILES
        and not path.name.startswith(("problem_", "proposal-"))
    )
    if extra:
        report.warn(
            f"{folder} holds files that are not imported: {', '.join(extra)}", folder, round=number
        )
    return OldRound(
        number=number,
        harness=harness,
        folder=folder,
        seed=seed,
        proposals=proposals,
        counted=counted,
        rationale=rationale,
        items=items,
        problems=problems,
        scores=(result or {}).get("challenger_scores") or {},
        unfinished=not all(problem.finished for problem in problems),
    )


def read_problem(reader, old, number, harness, item, report, unfinished=False):
    """One problem of an old round: its records and its judge's records. Raises Incomplete when
    the problem has no finished evaluation (with `unfinished`: it is returned as it is, with
    finished=False, for a round that was stopped)."""
    identifier = item["id"]
    name = workflow_file.item_folder_name("problem", item, 0)
    evaluation = f"evaluation_{harness}_challenger"
    folder = old.memory / harness / name / evaluation
    result, solver = reader.json(folder / "result.json"), reader.json(folder / "solver.json")
    if not isinstance(result, dict) or not isinstance(solver, dict):
        if not unfinished:
            raise Incomplete(f"the problem {identifier} has no finished evaluation")
        judges = numbered(old.run / "judge" / harness / name / evaluation, "judge")
        return OldProblem(
            item=item, name=name, folder=folder, result={}, solver={}, verdict=None, fixed_proof="",
            output="", judges=judges, counted=None, answer={}, started=0.0, ended=0.0, finished=False,
        )  # fmt: skip
    others = sorted(
        path.name for path in folder.parent.glob("evaluation_*") if path.name != evaluation
    )
    if others:
        report.warn(
            f"{folder.parent} holds other evaluations ({', '.join(others)}): not imported",
            folder.parent,
            round=number,
            item=identifier,
        )
    output = ""
    if solver.get("status") == "ok":
        output = reader.text(folder / "solution.md")
        if output is None:
            output = (
                reader.text(folder / str(result.get("solver_dir") or "solver-001") / "proof.md")
                or ""
            )
            report.warn(
                f"{folder} has no solution.md: the proof is read from the solver's proof.md",
                folder,
                round=number,
                item=identifier,
            )
    judges = numbered(old.run / "judge" / harness / name / evaluation, "judge")
    counted = judge_that_counts(result, judges)
    if solver.get("status") == "ok" and counted is None:
        report.warn(
            f"the problem {identifier} was judged, but its judge record is not found in "
            f"{old.run / 'judge'}: its judge answer is not imported",
            folder,
            round=number,
            item=identifier,
        )
    answer = reader.json(counted / "result.json") if counted is not None else None
    ended = (folder / "result.json").stat().st_mtime
    started = (folder / "problem.md").stat().st_mtime if (folder / "problem.md").exists() else ended
    return OldProblem(
        item=item,
        name=name,
        folder=folder,
        result=result,
        solver=solver,
        verdict=reader.json(folder / "verdict.json"),
        fixed_proof=reader.text(folder / "judge-fixed-proof.md") or "",
        output=output,
        judges=judges,
        counted=counted,
        answer=answer if isinstance(answer, dict) else {},
        started=started,
        ended=ended,
    )


def judge_that_counts(result, judges):
    """The judge-NNN folder the old result.json names (judge_dir); else the last one that has a
    result.json; None without judge records."""
    named = result.get("judge_dir")
    if named:
        for judge in judges:
            if judge.name == Path(str(named)).name:
                return judge
    finished = [judge for judge in judges if (judge / "result.json").is_file()]
    return finished[-1] if finished else None


# --- Items: the problems of a round as it had them ---------------------------------------------------


def make_items(identity, folder, today, number, batch, report):
    """items.json of a round: {id, file, sha256, text} of every problem as the round had it. The
    sha256 is the one the old run recorded for the file (identity.benchmark_sha256)."""
    recorded = identity.get("benchmark_sha256") or {}
    items = []
    for entry in batch:
        identifier = str(entry.get("id"))
        source = entry.get("source") or next(
            (name for name in recorded if workflow_file.problem_id(name) == identifier),
            f"{identifier}.md",
        )
        text = entry.get("problem_statement") or ""
        digest = recorded.get(source)
        if digest is None:
            found = today.get(identifier)
            digest = (
                found["sha256"]
                if found and found["text"] == text
                else hashlib.sha256(text.encode("utf-8")).hexdigest()
            )
            report.warn(
                f"the old run recorded no sha256 for the problem file {source}: the one of "
                "today's file (or of the statement) is used",
                folder / source,
                round=number,
                item=identifier,
            )
        items.append(
            {"id": identifier, "file": str(folder / source), "sha256": digest, "text": text}
        )
    return items


def changed_problems(items, today):
    """Words for how today's problem folder differs from a round's items; '' for no difference."""
    before = {item["id"]: item["sha256"] for item in items}
    now = {found["id"]: found["sha256"] for found in today.values()}
    added = sorted(set(now) - set(before))
    removed = sorted(set(before) - set(now))
    changed = sorted(key for key in set(before) & set(now) if before[key] != now[key])
    parts = [
        f"{label} {', '.join(keys)}"
        for label, keys in (("added", added), ("removed", removed), ("changed", changed))
        if keys
    ]
    return "; ".join(parts)


# --- The records of one problem ----------------------------------------------------------------------


def figures(problem):
    """The numbers of one harness run, from the old result.json (the scored figures) and
    solver.json (the rest). They are the same in the step solver's outputs and in result.json."""
    result, solver = problem.result, problem.solver
    return {
        "calls": first(result.get("calls"), solver.get("calls"), 0),
        "seconds": first(result.get("seconds"), solver.get("seconds"), 0),
        "paused_seconds": first(solver.get("paused_seconds"), result.get("paused_seconds"), 0.0),
        "waits": first(solver.get("waits"), result.get("waits"), []),
        "tokens": first(result.get("tokens"), solver.get("tokens"), {}),
        "memory_peak_mb": first(result.get("memory_peak_mb"), solver.get("memory_peak_mb")),
        "memory": first(result.get("memory"), solver.get("memory")),
        "usage": first(result.get("usage"), solver.get("usage"), {}),
        "limit": first(result.get("limit"), solver.get("limit")),
        "limit_value": first(result.get("limit_value"), solver.get("limit_value")),
        "used": first(result.get("used"), solver.get("used")),
        "error": first(solver.get("error"), result.get("error")),
    }


def solver_outputs(problem, solver_folder):
    """The outputs of the step solver."""
    return {
        "status": problem.solver.get("status"),
        "output": problem.output,
        **figures(problem),
        "folder": str(solver_folder),
    }


def verdict_outputs(problem):
    """The outputs of the step verdict: what verdict.json says, and the judge's repaired proof."""
    verdict = problem.verdict
    return {
        "edits": verdict.get("edits"),
        "verdict": verdict.get("verdict"),
        "bugs": verdict.get("bugs"),
        "fixed_proof": problem.fixed_proof,
        "category": verdict.get("category"),
        "score": verdict.get("score"),
    }


def judge_outputs(problem, judge_folder):
    """The outputs of the step judge: the old judge's result.json (its figures after the old
    runner's own rules) and the place of that record in the new run."""
    answer = problem.answer
    attempts = [
        path
        for path in problem.counted.iterdir()
        if path.is_dir() and path.name.rpartition("-")[0] in ("attempt", "call")
    ]
    scratch = "scratch" if (problem.counted / "scratch").exists() else "workspace"
    return {
        "text": "",
        "verdict": answer.get("verdict"),
        "edits": answer.get("edits"),
        "solution": answer.get("solution", ""),
        "bugs": answer.get("bugs", ""),
        "attempts": answer.get("attempts", 1),
        "failed_attempts": answer.get("failed_attempts") or [],
        "workspace": str(judge_folder / scratch),
        "folder": str(judge_folder),
        "calls": len(attempts),
        "session": None,
        "model": answer.get("model"),
        "effort": answer.get("effort"),
    }


def result_json(problem, solver_folder, judge_folder):
    """result.json in v2's shape (SPEC_v2 6.5): the old fields without cost_usd, plus paused_seconds,
    waits and error from solver.json, every key present, and absolute paths in the new run."""
    return {
        "id": problem.result.get("id", problem.item["id"]),
        "score": problem.result.get("score"),
        "category": problem.result.get("category"),
        **figures(problem),
        "solver_dir": str(solver_folder),
        "judge_dir": str(judge_folder) if judge_folder else None,
    }


def check_agreement(problem, number, report):
    """verdict.json, the counted judge's result.json and result.json say the same category and
    score; a difference is a warning (SPEC_v2 9.2)."""
    seen = {"result.json": (problem.result.get("category"), problem.result.get("score"))}
    if problem.verdict:
        seen["verdict.json"] = (problem.verdict.get("category"), problem.verdict.get("score"))
    if problem.answer:
        seen["the judge's result.json"] = (
            problem.answer.get("category"),
            problem.answer.get("score"),
        )
    if len(set(seen.values())) > 1:
        said = "; ".join(f"{name}: {category} {score}" for name, (category, score) in seen.items())
        report.warn(
            f"the records of the problem {problem.item['id']} disagree ({said})",
            problem.folder,
            round=number,
            item=problem.item["id"],
        )


# --- Writing the new run -----------------------------------------------------------------------------


class Plan:
    """Where things go, by the engine's own rules (engine.step_place), and the markers of the steps."""

    def __init__(self, loaded, final):
        self.loaded, self.final = loaded, Path(final)
        self.flow = loaded.flows[FLOW]
        self.counter = engine.round_variable(self.flow)

    def place(self, step_name, number):
        step = self.loaded.steps.get(step_name) or {}
        return engine.step_place(self.final, self.flow, {self.counter: number}, step_name, 1, step)

    def node(self, step_name):
        for node, spec in (self.flow.get("nodes") or {}).items():
            if step_name in ((spec or {}).get("steps") or []):
                return node
        return NODES[step_name]

    def skipped(self, step_name, number):
        """The marker of a step that did not run in a round, as the engine writes it."""
        step = self.loaded.steps.get(step_name)
        if not isinstance(step, dict):
            return None
        return {
            "status": "skipped",
            "flow": FLOW,
            "node": self.node(step_name),
            "step": step_name,
            "kind": step.get("kind"),
            "round": number,
            "visit": 1,
            "reason": f"if: {step.get('if')}",
        }

    def done(self, step_name, number, started, ended, outputs, set_):
        step = self.loaded.steps.get(step_name)
        if not isinstance(step, dict):
            return None
        return {
            "status": "done",
            "flow": FLOW,
            "node": self.node(step_name),
            "step": step_name,
            "kind": step.get("kind"),
            "round": number,
            "visit": 1,
            "started": stamp(started),
            "ended": stamp(ended),
            "outputs": outputs,
            "warnings": 0,
            "set": set_,
        }


def write_round(out, plan, old, round_):
    """The records of one old round; returns its evaluation summary."""
    number, report = round_.number, out.report
    workspace = plan.final / "workspace"
    seed_place, proposal_place = plan.place(SEED_STEP, number), plan.place(PROPOSAL_STEP, number)
    if round_.seed is not None:  # Propose copied the seed harness
        files = copy_tree(out, round_.folder / "src", seed_place.folder, frozen=True)
        expected = round_.seed.get("files")
        if isinstance(expected, dict) and expected != files:
            report.warn(
                f"the files of {round_.harness}/src differ from the list in its seed.json",
                round_.folder,
                round=number,
            )
        written = (round_.folder / "seed.json").stat().st_mtime
        outputs = {
            "folder": str(seed_place.folder),
            "from": str(round_.seed.get("seed") or ""),
            "files": files,
        }
        out.marker(
            seed_place.marker,
            plan.done(
                SEED_STEP,
                number,
                written,
                written,
                outputs,
                {"harness_to_evaluate": str(seed_place.folder)},
            ),
        )
        out.marker(proposal_place.marker, plan.skipped(PROPOSAL_STEP, number))
        harness_source = seed_place.folder
    else:  # Propose was the proposer's session
        write_proposal(out, plan, round_, proposal_place, workspace)
        out.marker(seed_place.marker, plan.skipped(SEED_STEP, number))
        harness_source = workspace / "src"
    harness_place = plan.place(HARNESS_STEP, number)
    files = copy_tree(out, round_.folder / "src", harness_place.folder, frozen=True)
    low, high = times_under(round_.folder / "src")
    outputs = {"folder": str(harness_place.folder), "from": str(harness_source), "files": files}
    out.marker(harness_place.marker, plan.done(HARNESS_STEP, number, low, high, outputs, {}))
    return write_evaluation(out, plan, round_)


def write_proposal(out, plan, round_, place, workspace):
    """rounds/0k/proposal/: every old proposal-NNN/ as call-NNN/, rationale.md, and the marker of
    the proposal that counts."""
    for proposal in round_.proposals:
        copy_tree(out, proposal, place.folder / f"call-{proposal.name.rpartition('-')[2]}")
    out.mkdir(place.folder)
    if round_.rationale is not None:
        out.copy(round_.rationale, place.folder / "rationale.md")
    else:
        out.report.warn(f"{round_.harness} has no rationale.md", round_.folder, round=round_.number)
    text, model, effort = "", None, None
    if round_.counted is not None:
        text = out.reader.text(round_.counted / "response.txt") or ""
        request = out.reader.json(round_.counted / "request.json") or {}
        settings = request.get("model")  # the old proposer's settings, a mapping
        if isinstance(settings, dict):
            model, effort = settings.get("model"), settings.get("effort")
    started, ended = times_under(*round_.proposals) if round_.proposals else (0.0, 0.0)
    outputs = {
        "text": text,
        "attempts": 1,
        "failed_attempts": [],
        "workspace": str(workspace),
        "folder": str(place.folder),
        "calls": len(round_.proposals),
        "session": None,
        "model": model,
        "effort": effort,
    }
    out.marker(
        place.marker,
        plan.done(
            PROPOSAL_STEP,
            round_.number,
            started,
            ended,
            outputs,
            {"harness_to_evaluate": str(workspace / "src")},
        ),
    )


def write_evaluation(out, plan, round_):
    """rounds/0k/evaluation/: items.json, every problem's records and markers, and the summary
    (None for a round that was stopped inside its evaluation)."""
    number = round_.number
    place = plan.place(EVALUATION_STEP, number)
    step = plan.loaded.steps[EVALUATION_STEP]
    out.mkdir(place.folder)
    out.json(place.folder / "items.json", round_.items)
    names = [
        write_problem(out, plan, round_, place, problem, step.get("as") or "item")
        for problem in round_.problems
    ]
    if round_.unfinished:  # the step has not finished: no marker, Continue evaluates the others
        return None
    try:
        summary = steps.aggregate(step.get("summary") or {}, names)
    except FormulaError as error:
        out.report.warn(
            f"the summary of steps.{EVALUATION_STEP} could not be worked out over the "
            f"imported problems of round {number}: {error}",
            place.marker,
            round=number,
        )
        summary = {}
    started = min(problem.started for problem in round_.problems)
    ended = max(problem.ended for problem in round_.problems)
    out.marker(place.marker, plan.done(EVALUATION_STEP, number, started, ended, summary, {}))
    return summary


def write_problem(out, plan, round_, place, problem, as_name):
    """One problem: its folder, its item marker, the marker of its judge's answer (private) and
    the judge's records. Returns the names the summary reads (steps.item_names gives the same)."""
    number, item, report = round_.number, problem.item, out.report
    folder = place.folder / problem.name
    if not problem.finished:
        return copy_unfinished_problem(out, plan, round_, place, problem)
    copy_tree(out, problem.folder, folder, leave=OLD_PROBLEM_FILES)  # the records as they are
    solver_folder = folder / str(problem.result.get("solver_dir") or "solver-001")
    if not (problem.folder / solver_folder.name).is_dir():
        report.warn(
            f"{problem.folder} has no {solver_folder.name}",
            problem.folder,
            round=number,
            item=item["id"],
        )
    private_folder = steps.private_path(plan.final, folder)
    judged = problem.solver.get("status") == "ok" and problem.counted is not None
    counted_folder = None
    for judge in problem.judges:  # every judge record; the counted one is one of them
        copy_tree(out, judge, private_folder / judge.name)
        report.judge_records += 1
        if judge == problem.counted:
            counted_folder = private_folder / judge.name
    check_agreement(problem, number, report)
    out.json(
        folder / "result.json",
        result_json(problem, solver_folder, counted_folder if judged else None),
    )
    kept = plan.final / "private" / "imported-v1" / round_.harness / problem.name
    for name in OLD_PROBLEM_FILES:  # the old files v2 does not use, kept for reference
        if (problem.folder / name).is_file():
            out.copy(problem.folder / name, kept / name, count=False)
    outputs = {"solver": solver_outputs(problem, solver_folder)}
    skipped, private, judge = [], [], SKIPPED
    if problem.solver.get("status") == "ok" and problem.verdict is not None:
        outputs["verdict"] = verdict_outputs(problem)
    else:
        skipped.append("verdict")
    if judged:
        private = ["judge"]
        judge = judge_outputs(problem, counted_folder)
        out.marker(
            steps.private_path(plan.final, place.folder / f"{problem.name}.json"),
            {"status": "done", "id": item["id"], "outputs": {"judge": judge}},
        )
    else:
        skipped.insert(0, "judge")
    outputs["result"] = {
        "category": problem.result.get("category"),
        "score": problem.result.get("score"),
    }
    public = {key: value for key, value in outputs.items() if value is not SKIPPED}
    out.marker(
        place.folder / f"{problem.name}.json",
        {
            "status": "done",
            "id": item["id"],
            "started": stamp(problem.started),
            "ended": stamp(problem.ended),
            "skipped": skipped,
            "private": private,
            "outputs": public,
        },
    )
    names = {as_name: item, **public, "judge": judge}
    names.update({name: SKIPPED for name in skipped})
    return names


def copy_unfinished_problem(out, plan, round_, place, problem):
    """A problem the old run had not finished: what there is of it (its trajectory so far, its
    judge's records), as it is, and no marker. Continue evaluates it: a solver that had finished
    is not run again, one that had not starts a new try."""
    folder = place.folder / problem.name
    kept = plan.final / "private" / "imported-v1" / round_.harness / problem.name
    if problem.folder.is_dir():
        copy_tree(out, problem.folder, folder, leave=OLD_PROBLEM_FILES)
        for name in OLD_PROBLEM_FILES:
            if (problem.folder / name).is_file():
                out.copy(problem.folder / name, kept / name, count=False)
    private_folder = steps.private_path(plan.final, folder)
    for judge in problem.judges:
        copy_tree(out, judge, private_folder / judge.name)
        out.report.judge_records += 1
    return None


def copy_old_files(out, plan, old):
    """What the new run keeps for reference (private/imported-v1/): the old run's own files and
    every round's bookkeeping files (a problem's are kept by write_problem)."""
    kept = plan.final / "private" / "imported-v1"
    for name in (
        "run.json",
        "rounds.json",
        "paused.json",
        "research_sources.json",
        "research_sources.txt",
    ):
        if (old.run / name).is_file():
            out.copy(old.run / name, kept / "run" / name, count=False)
    for pointer in sorted((old.run / "rounds").glob("*.json")):
        out.copy(pointer, kept / "run" / "rounds" / pointer.name, count=False)
    if (old.run / "best" / "manifest.json").is_file():
        out.copy(
            old.run / "best" / "manifest.json", kept / "run" / "best" / "manifest.json", count=False
        )
    for round_ in old.rounds:
        for name in ("origin.json", "seed.json", "source.json", "batch.json", "result.json"):
            if (round_.folder / name).is_file():
                out.copy(round_.folder / name, kept / round_.harness / name, count=False)
        if round_.seed is not None and round_.rationale is not None:  # "Seeded from ..."
            out.copy(round_.rationale, kept / round_.harness / "rationale.md", count=False)
    if (old.run / "added_problems.json").exists():
        out.report.warn(
            f"{old.run / 'added_problems.json'} lists problems added during the old run: "
            "not imported",
            old.run,
        )


def copy_workspace(out, plan, old):
    """The old proposer's workspace becomes the new one; what the old runner wrote for the old
    proposer goes to private/imported-v1/workspace/ (they speak of things that no longer exist)."""
    source = old.run / "workspace"
    if not source.is_dir():
        return
    copy_tree(out, source, plan.final / "workspace", leave=OLD_WORKSPACE_FILES)
    moved = [name for name in OLD_WORKSPACE_FILES if (source / name).exists()]
    for name in moved:
        target = plan.final / "private" / "imported-v1" / "workspace" / name
        if (source / name).is_dir():
            copy_tree(out, source / name, target)
        else:
            out.copy(source / name, target)
    if moved:
        out.report.notes.append(
            f"The old proposer's workspace is the new one, except the files the old runner wrote for the "
            f"old proposer ({', '.join(moved)}): they are in private/imported-v1/workspace/."
        )


def write_logs(out, plan, old):
    """The memory and weekly-limit history of the old run (the web UI draws them)."""
    if (old.run / "limits_baseline.json").is_file():
        out.copy(old.run / "limits_baseline.json", plan.final / "limits_baseline.json")
    if (old.run / "monitor.jsonl").is_file():
        out.copy_log(old.run / "monitor.jsonl", plan.final / "monitor.jsonl")


def created_at(old):
    """When the old run began: the first reading of limits_baseline.json, else run.json's soft.at."""
    started = old.baseline.get("run_started")
    if isinstance(started, (int, float)):
        return datetime.fromtimestamp(started, timezone.utc).isoformat(timespec="seconds")
    return (old.info.get("soft") or {}).get("at") or stamp((old.run / "run.json").stat().st_mtime)


def write_warnings(stage, report):
    """The import's warnings, in the new run's warnings.jsonl (source "import")."""
    lines = [
        json.dumps(
            {
                "at": engine.now(),
                "source": "import",
                "where": found["where"],
                "line": None,
                "round": found["round"],
                "node": None,
                "step": None,
                "item": found["item"],
                "text": found["text"],
            },
            ensure_ascii=False,
        )
        for found in report.warnings
    ]
    if lines:
        steps.write_text(Path(stage) / engine.WARNINGS, "\n".join(lines) + "\n")


# --- The whole import --------------------------------------------------------------------------------


def target_folders(requested):
    """(final folder, staging folder, said): where the new run ends up and where it is built. An
    existing folder is never written: an empty one is used, a non-empty one gives <to>-<stamp>."""
    final, said = Path(requested), ""
    if final.exists() and (not final.is_dir() or any(final.iterdir())):
        final = final.with_name(f"{final.name}-{datetime.now().strftime('%Y%m%d-%H%M%S')}")
        said = f"{requested} exists: the new run goes to {final} instead (point folders.run at it)"
    stage, number = final.with_name(final.name + ".importing"), 1
    while stage.exists():
        number += 1
        stage = final.with_name(f"{final.name}.importing-{number}")
    return final, stage, said


def inside(path, folder):
    path, folder = Path(path).resolve(), Path(folder).resolve()
    return path == folder or folder in path.parents


def old_run_is_running(run):
    """The pid in the old run's .lock when that process is alive and is a run.py (read only: `ps`
    is asked; no signal is sent), else None."""
    try:
        pid = Path(run, ".lock").read_text(encoding="utf-8").split()[0]
        found = subprocess.run(
            ["ps", "-p", pid, "-o", "command="], capture_output=True, text=True, timeout=10
        )
    except (OSError, IndexError, subprocess.SubprocessError):
        return None
    return pid if found.returncode == 0 and "run.py" in found.stdout else None


@dataclass
class Imported:
    """What an import (or a dry run) found and wrote."""

    loaded: object
    old: OldRun
    final: Path
    stage: Path
    said: str  # why the new run is not where --to said, or ""
    totals: dict  # round -> the evaluation summary
    message: str  # now.json's message
    report: Report
    reader: Reader
    dry: bool


def run_import(args, reader, report):
    """Read the old run, then write the new one (unless --dry-run). Raises Stop."""
    try:
        loaded, _ = workflow_file.load(args.config)
    except workflow_file.ParseError as error:
        raise Stop(f"{error.path}:{error.line}:{error.column}: {error.message}") from None
    flow = loaded.flows.get(FLOW)
    if (
        not isinstance(flow, dict)
        or not isinstance(loaded.steps.get(EVALUATION_STEP), dict)
        or not engine.round_variable(flow)
    ):
        raise Stop(
            f"{loaded.path}: the file has no flow {FLOW!r} with rounds and a step {EVALUATION_STEP!r}; "
            "the import writes the records of that search"
        )
    for name in (SEED_STEP, PROPOSAL_STEP, HARNESS_STEP):
        if not isinstance(loaded.steps.get(name), dict):
            report.warn(f"the file has no step {name}: the import writes no marker for it")
    run, memory = args.from_run.resolve(), args.from_memory.resolve()
    if not any(memory.glob("harness*")) and (memory / "origin.json").is_file():
        memory = memory.parent  # the folder of one harness was given: its parent holds them
    try:
        requested = Path(args.to).resolve() if args.to else engine.records_folder(loaded, FLOW)
    except (steps.Blocked, FormulaError) as error:
        raise Stop(f"the new run's folder (folders.run) cannot be worked out: {error}") from None
    for old_folder in (run, memory):
        if inside(requested, old_folder) or inside(old_folder, requested):
            raise Stop(
                f"{requested} and {old_folder} lie inside each other: the copy would copy itself"
            )
    info = reader.json(run / "run.json") or {}
    identity = info.get("identity") or {}
    folder = Path(
        (loaded.folders or {}).get("problems")
        or ((identity.get("config") or {}).get("benchmark") or {}).get("path")
        or "jobs"
    )
    today = (
        {found["id"]: found for found in workflow_file.problems_in(folder)}
        if folder.is_dir()
        else {}
    )
    if not folder.is_dir():
        report.warn(f"the problem folder {folder} does not exist", folder)
    old = read_old_run(
        reader,
        run,
        memory,
        report,
        lambda number, batch: make_items(identity, folder, today, number, batch, report),
        keep_unfinished=args.keep_unfinished_round,
    )
    stopped_in = old.rounds[-1] if old.rounds[-1].unfinished else None
    count = len(old.rounds) - (1 if stopped_in else 0)  # the complete rounds
    holder = old_run_is_running(run)
    if holder:
        report.warn(
            f"a run.py (pid {holder}) is still running in {run}: the copy is a snapshot of files "
            "that it may still change",
            run,
        )
    last = old.rounds[-1]
    differences = changed_problems(last.items, today) if today else ""
    if differences:
        report.warn(
            f"the problems in {folder} differ from the ones round {last.number} had: {differences}; "
            "the next evaluation warns about it too",
            folder,
            round=last.number,
        )
    variables = workflow_file.flow_variables(loaded, FLOW)
    if isinstance(variables.get("rounds"), int) and variables["rounds"] <= len(old.rounds):
        report.warn(
            f"the workflow file says rounds: {variables['rounds']}, and {len(old.rounds)} rounds are "
            "imported: raise rounds in the file, or Continue goes to the end at once"
        )
    final, stage, said = target_folders(requested)
    out = Out(final, stage, args.dry_run, reader, report)
    plan = Plan(loaded, final)
    where = engine.shown_path(run)
    words = {0: "no round is complete", 1: "round 1 is complete"}.get(
        count, f"rounds 1-{count} are complete"
    )
    if stopped_in is None:
        message = f"Imported from {where}: {words}. Continue starts round {count + 1} with Propose."
    else:
        done = sum(1 for problem in stopped_in.problems if problem.finished)
        message = (
            f"Imported from {where}: {words}. Round {stopped_in.number} was stopped inside its "
            f"evaluation: its harness is imported with the {done} of {len(stopped_in.problems)} "
            "problems that had finished. Continue evaluates the others."
        )
    try:
        totals = {round_.number: write_round(out, plan, old, round_) for round_ in old.rounds}
        copy_workspace(out, plan, old)
        write_logs(out, plan, old)
        copy_old_files(out, plan, old)
        if not args.dry_run:
            finish(out, loaded, old, run, memory, count, message, stopped_in)
    except BaseException:  # (a bug, a full disk, Ctrl+C): the old folders were only read
        if not args.dry_run and stage.exists():
            print(
                f"The import stopped. The unfinished copy is in {stage}; it is no run (it has no "
                "now.json). Move it to the Trash and start again.",
                file=sys.stderr,
            )
        raise
    return Imported(loaded, old, final, stage, said, totals, message, report, reader, args.dry_run)


def finish(out, loaded, old, run, memory, count, message, stopped_in=None):
    """The last files, then the rename: warnings.jsonl, the first copy of the workflow file, run.json,
    now.json; the run index is written last, in the final folder. now.json says "paused after the
    last complete round" or, for a round stopped inside its evaluation, "interrupted there"."""
    stage, final, report = out.stage, out.final, out.report
    stage.mkdir(parents=True, exist_ok=True)
    engine.take_snapshot(loaded, stage)
    out.verify()
    write_warnings(stage, report)
    runtime.write_json(
        stage / engine.RUN,
        {
            "version": 2,
            "id": old.id,
            "flow": FLOW,
            "workflow": str(Path(os.path.abspath(loaded.path))),
            "created": created_at(old),
            "imported": {
                "from_run": str(run),
                "from_memory": str(memory),
                "v1_run_id": old.id,
                "at": engine.now(),
                "by": "import_v1_run.py",
                "rounds": count,
                "unfinished_round": stopped_in.number if stopped_in else None,
                "files": report.files,
                "bytes": report.bytes,
            },
        },
    )
    plan = Plan(loaded, final)
    if stopped_in is None:  # a requested pause, which sits at the node that begins the next round
        where = {
            "reason": "requested",
            "round": count,
            "node": plan.node(PROPOSAL_STEP),
            "step": None,
        }
        why = None
    else:  # the old run's own interruption, if it left one
        paused = out.reader.json(old.run / "paused.json")
        left = paused.get("interruption") if isinstance(paused, dict) else None
        left = left if isinstance(left, dict) else {}
        why = {key: str(left.get(key) or "") for key in ("kind", "detail", "at")}
        why["kind"] = why["kind"] or "stopped"
        why["detail"] = why["detail"] or f"the old run was stopped inside round {stopped_in.number}"
        why["at"] = why["at"] or engine.now()
        where = {
            "reason": "interrupted",
            "round": stopped_in.number,
            "node": plan.node(EVALUATION_STEP),
            "step": EVALUATION_STEP,
        }
    runtime.write_json(
        stage / engine.NOW,
        {
            "state": "paused",
            "reason": where["reason"],
            "at": engine.now(),
            "flow": FLOW,
            "round": where["round"],
            "node": where["node"],
            "step": where["step"],
            "after_round": count,
            "message": message,
            "interruption": why,
            "blocked": [],
        },
    )
    if final.exists():
        if not final.is_dir() or any(final.iterdir()):
            raise Stop(f"{final} appeared while the copy was built: the copy stays in {stage}")
        final.rmdir()  # an empty folder holds nothing: the new run takes its place
    stage.rename(final)
    try:
        engine.write_index(final, loaded, FLOW)
    except (OSError, FormulaError, ValueError) as problem:
        report.warn(f"the run index was not written: {problem} (the next start writes it)", final)


# --- What it says ------------------------------------------------------------------------------------


def category_words(round_):
    counts = {}
    for problem in round_.problems:
        if not problem.finished:
            continue
        category = problem.result.get("category")
        counts[category] = counts.get(category, 0) + 1
    shown = ("PASS", "PASS_WITH_FIX", "REJECT", "HARNESS_FAILURE", "LIMIT_EXCEEDED")
    return ", ".join(f"{counts[name]} {name}" for name in shown if name in counts)


def number_words(value):
    return f"{value:,}" if isinstance(value, (int, float)) else "none"


def round_lines(done):
    """One line per round, and how its summary compares with the old run's totals."""
    lines = []
    for round_ in done.old.rounds:
        if round_.seed is not None:
            how = f"the seed harness {round_.seed.get('seed')}"
        elif round_.proposals:
            sessions = len(round_.proposals)
            counted = round_.counted.name if round_.counted else "none"
            how = (
                f"{sessions} proposer session(s) ({', '.join(path.name for path in round_.proposals)} -> "
                f"call-NNN/ in proposal/; {counted} counts)"
            )
        else:
            how = "no proposer record"
        again = [problem.item["id"] for problem in round_.problems if len(problem.judges) > 1]
        judged = (
            f"; judged twice: {', '.join(again)} (the judge record that result.json names counts)"
            if again
            else ""
        )
        finished = sum(1 for problem in round_.problems if problem.finished)
        if round_.unfinished:
            lines.append(
                f"Round {round_.number} ({round_.harness}): stopped inside its evaluation: {how}; "
                f"{finished} of {len(round_.problems)} problems had finished"
                f"{' (' + category_words(round_) + ')' if finished else ''}; "
                f"Continue evaluates the other {len(round_.problems) - finished}{judged}."
            )
            continue
        lines.append(
            f"Round {round_.number} ({round_.harness}): {how}; {len(round_.problems)} problems: "
            f"{category_words(round_)}{judged}."
        )
        summary = done.totals[round_.number]
        different = compare_with_old(summary, round_.scores)
        if different:
            lines.append(
                "  The workflow's summary differs from the old run's totals: "
                + "; ".join(different)
            )
        elif summary:
            lines.append(
                f"  The workflow's summary: solved {summary.get('solved')}, tokens_weighted "
                f"{number_words(summary.get('tokens_weighted'))} ({number_words(summary.get('tokens_weighted_solved'))} "
                "on the solved): the counts and token sums equal the old run's totals, seconds and "
                "memory_peak_mb equal them up to its rounding."
            )
    return lines


def compare_with_old(summary, scores):
    """How the summary differs from the old round's challenger_scores, beyond the old run's own
    rounding (SPEC_v2 9.2); [] when it does not."""
    different = []
    for key, value in summary.items():
        if key not in scores or value is None or scores[key] is None:
            continue
        limit = TOLERANCE.get(key, FLOAT_TOLERANCE if isinstance(value, float) else 0)
        if abs(value - scores[key]) > limit + 1e-9:  # (504.45 and 504.4 differ by 0.05 and a bit)
            different.append(f"{key} is {value} here and {scores[key]} there")
    return different


def show(done):
    """The report (or the plan of a dry run) on stdout."""
    report = done.report
    if done.dry:
        say("Dry run: this is the plan, nothing is written.")
        say(f"Would import {done.old.run} (v1 run {done.old.id[:8]}...) into {done.final}.")
    else:
        say(f"Imported {done.old.run} (v1 run {done.old.id[:8]}...) into {done.final}.")
    if done.said:
        say(done.said)
    for line in round_lines(done):
        say(line)
    for line in report.notes:
        say(line)
    verb = "Would copy" if done.dry else "Copied"
    say(
        f"{verb} {report.files:,} files ({report.bytes / 1e6:,.0f} MB) and {report.judge_records} judge "
        "record(s) (into private/). Every problem's result.json is written in v2's shape; its old "
        "result.json, solver.json and evaluation.json are kept in private/imported-v1/."
    )
    if not done.dry:
        changed = done.reader.changed()
        if changed:
            say(
                f"{len(changed)} source file(s) changed while they were read (the old run is still writing "
                "them): "
                + ", ".join(str(path) for path in changed[:5])
                + (", ..." if len(changed) > 5 else "")
            )
        else:
            say(
                f"The originals were only read: the {len(done.reader.stats):,} files read have the size and "
                "modification time they had before."
            )
    say("Left out: " + "; ".join(LEFT_OUT) + ".")
    if report.warnings:
        say(f"Warnings ({len(report.warnings)}{'' if done.dry else ', also in warnings.jsonl'}):")
        for found in report.warnings:
            say(f"  - {found['text']}")
    if not done.dry:
        say(done.message)
        status(done)
        say(
            f"Next: .venv/bin/python -B runner/run.py check --config {engine.shown_path(done.loaded.path)}"
        )


def status(done):
    """What `run.py check` would say about the new run (the engine's own words)."""
    plan = engine.plan_next(done.loaded, FLOW, done.final)
    walk, _ = workflow_file.dry_walk(done.loaded, FLOW)
    rounds = max([number for _, number in walk if isinstance(number, int)] or [0]) or None
    say("check: " + engine.flow_status(done.loaded, FLOW, done.final, plan, rounds))


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="import_v1_run.py",
        description="Copy the complete rounds of a v1 run into the records folder of a v2 search.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=ROOT / "workflows" / "workflow.local.yaml",
        help="the workflow file (its folders.run is the default of --to)",
    )
    parser.add_argument(
        "--from-run",
        type=Path,
        required=True,
        metavar="FOLDER",
        help="the v1 run folder (runs/tcs)",
    )
    parser.add_argument(
        "--from-memory",
        type=Path,
        required=True,
        metavar="FOLDER",
        help="the v1 memory folder (the one that holds harness1 .. harnessN)",
    )
    parser.add_argument(
        "--to",
        type=Path,
        metavar="FOLDER",
        help="the new records folder (default: folders.run of the workflow file)",
    )
    parser.add_argument(
        "--keep-unfinished-round",
        action="store_true",
        help="also import the round the old run was stopped in, when its harness is finished: "
        "its proposal, its harness and the problems that finished (Continue evaluates the rest)",
    )
    parser.add_argument("--dry-run", action="store_true", help="print the plan and write nothing")
    args = parser.parse_args(argv)
    try:
        done = run_import(args, Reader(), Report())
    except Stop as why:
        print(why, file=sys.stderr)
        return 1
    show(done)
    return 0


if __name__ == "__main__":
    sys.exit(main())
