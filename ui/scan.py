"""Read a run's progress, and the harness memory, from the files run.py writes.

Nothing here keeps its own state about a run: where the search is, what it has done
and what is left are all derived from the checkpoints on disk, so a run started from
a terminal looks exactly like one started from the UI.

The folders can also hold what run.py never wrote: files edited or copied by hand, a
broken link, a memory folder that was emptied and filled again by another run. Values
are therefore checked before they are used, and a folder that cannot be read is marked
as such instead of failing the whole page.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import math
import os
import re
from stat import S_ISLNK, S_ISREG
from urllib.parse import quote

import live as measures  # The module; `live` is the flag of a search running now.
from ledger import (
    RETRIED,
    batch_ids,
    book_mark,
    current_book,
    evaluation_tokens,
    final_failure,
    last_activity,
    read_json,
    read_text,
    refusal,
    solver_weights,
    stat,
)

HARNESS = re.compile(r"harness[1-9][0-9]*")
LOCK_FILE = ".lock"  # run.LOCK_FILE: held by the `run.py search` running in a run folder
ADDED_LOCK_FILE = ".added.lock"  # run.ADDED_LOCK_FILE: held by `run.py add-problems` working there
ADDED_FILE = "added_problems.json"  # run.ADDED_FILE: what add-problems did in a run folder
SOFT_SEARCH_KEYS = ("iterations", "evaluation_workers")  # run.SOFT_SEARCH_KEYS
# The folder run.py gives one evaluation: evaluation_<harness of the round>_<role>.
EVALUATION = re.compile(r"evaluation_(harness[1-9][0-9]*)_(challenger|incumbent)")
# What a harness run records when it was stopped (Stop, Ctrl-C) or cancelled with its round.
STOPPED = ("Interrupted", "Evaluation cancelled")
# The "type" of an error.json whose call was stopped, or interrupted by a pause
# (runtime.Interruption).
STOPPED_TYPES = ("KeyboardInterrupt", "Interruption", "RunInterrupted")
# The most of a harness.log the evaluation detail carries; the page offers the file for the rest.
LOG_LIMIT = 64 * 1024
# A harness.log larger than this is not read through to count its lines.
LOG_COUNT_LIMIT = 32 * 1024 * 1024
# A role's totals as run.summarize records them in a round's result. Older rounds hold their cost in
# dollars too (cost_usd), which is not read: harnesses are compared in weighted tokens.
SCORES = (
    "problems",
    "solved",
    "pass",
    "pass_with_fix",
    "reject",
    "harness_failures",
    "limit_exceeded",
    "seconds",
    "seconds_solved",
    "calls",
    "tokens_total",
    "tokens_weighted",
    "tokens_total_solved",
    "tokens_weighted_solved",
    "memory_peak_mb",
    "memory_peak_mb_max",
)
# What the newer rounds record and older ones lack: filled in from the evaluations themselves.
BACKFILLED = (
    "tokens_total",
    "tokens_weighted",
    "tokens_total_solved",
    "tokens_weighted_solved",
    "memory_peak_mb",
    "memory_peak_mb_max",
)
SOLVER = re.compile(r"solver-[0-9]+")
# The reason an older version of run.py gave when it compared cost in dollars, in words without the
# amounts (the rule and the winner are what it decided).
LEGACY_REASONS = {
    "cost": "Both solved as many problems; this round was decided by an older version of run.py, "
    "which compared cost instead of weighted tokens: the {winner} was lower by more than the cost "
    "margin.",
    "time": "Both solved as many problems; this round was decided by an older version of run.py, "
    "which compared cost instead of weighted tokens: the cost was within its margin and the "
    "{winner} was faster by more than the time margin.",
    "tie": "Both solved as many problems; this round was decided by an older version of run.py, "
    "which compared cost instead of weighted tokens: cost and time were within their margins, so "
    "the incumbent stayed.",
}
# candidate folder and run folder -> (identity of the files it was read from, scanned round), for
# finished rounds
_complete = {}
# base model call folder -> (identity of its request.json, the model it asked for)
_requested = {}


def problem_folder(identifier):
    """Same mapping as storage.problem_folder; a lookup that misses falls back to a directory scan."""
    name = quote(identifier, safe="-_").replace(".", "%2E")
    if len(name) > 100:
        name = name[:60] + "-" + hashlib.sha256(identifier.encode()).hexdigest()[:32]
    return "problem_" + name


def _folders(path, prefix):
    try:
        return sorted(e.name for e in os.scandir(path) if e.is_dir() and e.name.startswith(prefix))
    except (OSError, ValueError, TypeError):
        return []


def _numbered(path, prefix):
    """The numbered folders run.py creates (solver-001, call-002, judge-003, attempt-1), in order.
    Anything else with the same prefix, such as a copy made in a file manager, is left out."""
    size = len(prefix)
    found = [name for name in _folders(path, prefix) if re.fullmatch("[0-9]+", name[size:])]
    return sorted(found, key=lambda name: (int(name[size:]), name))


def _mtime(path):
    info = stat(path)
    return info[1] if info else None


def _record(*parts):
    """A JSON file that should hold an object: that object, or None when the file is missing or
    holds anything else."""
    value = read_json(os.path.join(*parts))
    return value if isinstance(value, dict) else None


def _object(value):
    return value if isinstance(value, dict) else {}


def _number(value):
    """A number found in a JSON file, or None for anything that cannot be used as one."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return value if math.isfinite(value) else None
    except OverflowError:  # A whole number too large to be a score, a count or a duration.
        return None


def _count(value):
    """A positive whole number, or 0 for anything else."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _text(value):
    return value if value is None or isinstance(value, str) else str(value)


def _named(value):
    """A harness name found inside a result file, or None: it becomes part of a path."""
    return value if isinstance(value, str) and HARNESS.fullmatch(value) else None


def _mark(*paths):
    """(inode, size, modification time) of each file, None for a missing one. A folder that was
    deleted and written again, as a new run in the same place does, never gives the same mark."""
    found = []
    for path in paths:
        try:
            info = os.stat(path)
            found.append((info.st_ino, info.st_size, info.st_mtime_ns))
        except (OSError, ValueError):
            found.append(None)
    return tuple(found)


def _unreadable(error):
    """Marks the entry shown in place of a folder that could not be read, and says why."""
    return {"unreadable": True, "reason": f"{type(error).__name__}: {error}"[:300]}


def _origin_of(memory, harness):
    return [os.path.join(str(memory), harness, "origin.json")] if harness else []


def _activity(path, backend):
    try:
        return last_activity(path, backend)
    except Exception:  # noqa: BLE001 -- an odd event in a stream must not hide the round.
        return ""


def source_files(directory, links=None):
    """Files of a harness bundle (code and prompts).

    Links are left out, broken or not: run.py accepts none in a bundle, so a link is never
    part of what was frozen and evaluated. A list passed as `links` receives their names.
    """
    root = str(directory)
    found = []
    for folder, directories, files in os.walk(root):
        directories[:] = [name for name in directories if name != "__pycache__"]
        for name in sorted(directories + files):
            path = os.path.join(folder, name)
            relative = os.path.relpath(path, root).replace(os.sep, "/")
            try:
                info = os.lstat(path)
            except OSError:
                continue  # Removed while the folder was being listed.
            if S_ISLNK(info.st_mode):
                if links is not None:
                    links.append(relative)
            elif S_ISREG(info.st_mode):
                found.append({"name": relative, "size": info.st_size, "path": path})
    return sorted(found, key=lambda item: (item["name"] != "harness.py", item["name"]))


def stopped(record):
    """True for what run.py leaves behind when work was stopped rather than failed: Ctrl-C or
    Stop (a call records a KeyboardInterrupt, a harness run 'Interrupted'), a pause (a call
    records an Interruption: the usage limit, an outage that lasted, Stop), and the other
    evaluations of a parallel round, which run.py cancels as soon as one of them fails or the
    search is stopped ('Evaluation cancelled')."""
    return isinstance(record, dict) and (
        record.get("type") in STOPPED_TYPES
        or record.get("error") in STOPPED
        or record.get("status") == "paused"
    )


def proposal_state(folder, live, newest=True):
    """running, ok, error or interrupted: one answer for the Overview and the Harnesses page.

    An attempt without process.json was cut off before run.py could record its end. It can
    only be running now if the search is live and no later attempt has replaced it.
    """
    folder = str(folder)
    if not os.path.isfile(os.path.join(folder, "process.json")):
        return "running" if live and newest else "interrupted"
    failure = os.path.join(folder, "error.json")
    if stopped(read_json(failure)):
        return "interrupted"
    if os.path.isfile(failure) or not os.path.isfile(os.path.join(folder, "response.txt")):
        return "error"
    return "ok"


def _proposal(base, name, attempt, live, newest):
    """What the Overview and the Harnesses page both show for one proposal attempt."""
    folder = os.path.join(base, attempt)
    state = proposal_state(folder, live, newest)
    return {
        "name": attempt,
        "id": f"m:{name}/{attempt}",
        "state": state,
        "started": _mtime(os.path.join(folder, "launch.json"))
        or _mtime(os.path.join(folder, "prompt.txt")),
        "seconds": _number((_record(folder, "process.json") or {}).get("elapsed_seconds")),
        "error": _text((_record(folder, "error.json") or {}).get("error"))
        if state == "error"
        else None,
    }


def _solver_of(folder, record):
    """The harness run (solver-NNN) an evaluation's result or checkpoint names, else its newest."""
    if not folder:
        return None
    name = record.get("solver_dir")
    if isinstance(name, str) and SOLVER.fullmatch(name):
        return os.path.join(str(folder), name)
    found = _numbered(folder, "solver-")
    return os.path.join(str(folder), found[-1]) if found else None


def _spent(record, folder=None):
    """What a harness run used: from an evaluation's result.json or its solver.json checkpoint.
    tokens: the breakdown with weighted tokens (recorded by the new runtime, else backfilled from
    the usage per model at the weights its calls carried); memory_peak_mb: the peak resident
    memory of the episode (recorded, else its resources.json or samples)."""
    solver = _solver_of(folder, record)
    weights = solver_weights(solver) if solver and not current_book() else {}
    tokens, by_model = evaluation_tokens(record, weights, current_book())
    usage = _object(record.get("usage"))
    models = {}
    for name, entry in usage.items():
        if isinstance(name, str) and isinstance(entry, dict):
            models[name] = {"calls": _count(entry.get("calls")), "tokens": by_model.get(name)}
    calls = _number(record.get("calls"))
    memory = _number(record.get("memory_peak_mb"))
    if memory is None and solver:
        memory = measures.peak_of(solver)
    return {
        "tokens": tokens,
        "seconds": _number(record.get("seconds")),
        "calls": sum(entry["calls"] for entry in models.values()) if calls is None else calls,
        "models": models,
        "memory_peak_mb": memory,
        "memory_late": _late_sampling(solver) if solver else None,
    }


def _waits(value):
    """The waits of an episode's result.json: [{from, to, reason, calls}], checked."""
    found = []
    for item in value if isinstance(value, list) else []:
        if isinstance(item, dict):
            found.append(
                {
                    "from": _number(item.get("from")),
                    "to": _number(item.get("to")),
                    "reason": _text(item.get("reason")) or "",
                    "calls": [str(call)[:80] for call in item.get("calls") or []][:20]
                    if isinstance(item.get("calls"), list)
                    else [],
                }
            )
    return found[:200]


def _late_sampling(solver):
    """Seconds between an episode's start (its launch.json) and its first memory sample, when that
    is more than a minute: its peak may then have come before the sampling began (a monitor that was
    started after the run). None otherwise."""
    rows = measures.resource_rows(solver)
    summary = measures.read_object(os.path.join(str(solver), "resources.json")) or {}
    first = _number(summary.get("first")) or (rows[0]["t"] if rows else None)
    started = _mtime(os.path.join(str(solver), "launch.json"))
    if first is None or started is None or first - started <= 60:
        return None
    return round(first - started)


def _limit(record):
    """The limit a problem was stopped at (result.json of an evaluation or of its harness run:
    limit "time" or "tokens", the limit's value and what was used), or None."""
    kind = record.get("limit")
    if kind not in ("time", "tokens"):
        return None
    return {
        "limit": kind,
        "limit_value": _number(record.get("limit_value")),
        "used": _number(record.get("used")),
    }


def _outcome(result, folder=None):
    """A finished evaluation (its result.json): the verdict and what the harness run used."""
    score = _number(result.get("score"))
    return dict(
        _spent(result, folder),
        state="scored",
        score=score if score in (0, 1) else None,  # Older records with 0.5 are not a v2 score.
        category=_text(result.get("category")),
        error=_text(result.get("error")),
        stopped_at=_limit(result),
    )


def attempt_state(base):
    """state.json of a harness run (solver-NNN), as run.py saves it: {status (running, paused,
    done or limit), active_seconds, tokens_weighted, pause {kind, detail, at}, calls}; None when
    there is none (an older run) or it is not such a record. Only what a page shows is kept."""
    record = _record(base, "state.json")
    if record is None or record.get("status") not in ("running", "paused", "done", "limit"):
        return None
    pause = _object(record.get("pause"))
    calls = [item for item in record.get("calls") or [] if isinstance(item, dict)]
    return {
        "status": record["status"],
        "active_seconds": _number(record.get("active_seconds")),
        "tokens_weighted": _number(record.get("tokens_weighted")),
        "pause": {key: _text(pause.get(key)) for key in ("kind", "detail", "at")}
        if pause
        else None,
        "calls": len(calls),
        "goal_calls": sum(bool(item.get("goal")) for item in calls),
    }


def _call_model(folder):
    """The model a base model call asked for (its request.json), read once per file version."""
    path = os.path.join(folder, "request.json")
    mark = _mark(path)
    cached = _requested.get(path)
    if cached is not None and cached[0] == mark:
        return cached[1]
    model = _object((_record(path) or {}).get("model")).get("model")
    name = model if isinstance(model, str) and model else "unknown"
    if len(_requested) > 20000:
        _requested.clear()
    _requested[path] = (mark, name)
    return name


def judge_folder(run_dir, evaluation):
    """Where run.py keeps the judge's records of an evaluation folder in memory:
    run_dir/judge/<harness>/<problem folder>/<evaluation folder>, one judge-NNN per review."""
    if not run_dir:
        return None
    return os.path.join(
        str(run_dir), "judge", *os.path.normpath(str(evaluation)).split(os.sep)[-3:]
    )


def scan_cell(folder, problem, role, harness, judges, live):
    """One (harness, problem) evaluation of a round. `judges` is the folder of its judge runs in
    the run folder (judge_folder), or None when that is not known."""
    folder = str(folder)
    cell = {
        "problem": problem,
        "role": role,
        "harness": harness,
        "dir": folder,
        "state": "queued",
        "calls": 0,
    }
    if not os.path.isdir(folder):
        return cell
    solvers = _numbered(folder, "solver-")
    reviews = _numbered(judges, "judge-") if judges else []
    cell["solver_attempts"] = len(solvers)
    if reviews:
        latest = os.path.join(judges, reviews[-1])
        attempts = _numbered(latest, "attempt-")
        cell.update(judge_runs=len(reviews), judge_attempts=len(attempts))
    result = _record(folder, "result.json")
    if result is not None:
        cell.update(_outcome(result, folder))
        _retries(cell, folder, solvers)
        return cell
    checkpoint = _record(folder, "solver.json")
    if checkpoint is not None:
        # The harness has returned: run.py judges its proof now, or scores its failure 0.
        cell.update(_spent(checkpoint, folder), state="judging")
        _retries(cell, folder, solvers)
        if reviews:
            cell["judge_started"] = _mtime(os.path.join(latest, "schema.json")) or _mtime(latest)
            failure = read_json(os.path.join(latest, "error.json"))
            # A review that was stopped or cancelled runs again on resume: not a failure.
            if stopped(failure):
                cell["interrupted"] = True
            elif failure is not None:
                cell.update(state="judge_error", error=_text(_object(failure).get("error")))
            elif live and attempts:
                stream = os.path.join(latest, attempts[-1], "stdout.jsonl")
                cell["activity"] = _activity(stream, "codex")
    elif solvers:
        latest = os.path.join(folder, solvers[-1])
        calls = _numbered(latest, "call-")
        models = {}
        for call in calls:
            name = _call_model(os.path.join(latest, call))
            models.setdefault(name, {"calls": 0, "tokens": None})["calls"] += 1
        failures = [read_json(os.path.join(latest, call, "error.json")) for call in calls]
        failed = [error for error in failures if error is not None and not stopped(error)]
        cell.update(
            state="solving",
            calls=len(calls),
            models=models,
            solver_started=_mtime(os.path.join(latest, "launch.json")),
            solver_dir=latest,
        )
        samples = measures.resource_rows(latest)
        if samples:
            # The episode's memory so far: its newest sample and its peak.
            cell.update(
                memory_mb=samples[-1]["total_mb"],
                memory_peak_mb=max(row["total_mb"] for row in samples),
            )
        if failed:
            # Failed attempts of a request runtime tries again (for about 15 minutes): not yet a
            # failure.
            cell["failed_calls"] = len(failed)
        saved = attempt_state(latest)
        if saved:
            cell["active_seconds"] = saved["active_seconds"]
            if saved["status"] == "paused" and not live:
                # Saved by a pause: Resume goes on with this very attempt (a goal on its thread).
                cell.update(interrupted=True, paused=saved["pause"] or {})
        outcome = _record(latest, "result.json")
        if outcome is not None:
            # The harness run ended and run.py did not take it further: it was stopped or
            # cancelled (Resume runs it again), or the infrastructure failed.
            if stopped(outcome):
                cell["interrupted"] = True
            elif outcome.get("status") == "limit":
                cell["stopped_at"] = _limit(outcome)  # The evaluation's own result follows at once.
            elif outcome.get("status") == "infrastructure_error":
                cell.update(state="solver_error", error=_text(outcome.get("error")))
        elif (
            calls
            and live
            and failures[-1] is not None
            and not stopped(failures[-1])
            and not _gives_up(os.path.join(latest, calls[-1]), failures[-1])
        ):
            # The newest call failed and nothing has started since: runtime waits to try it again
            # (30 s to 5 min), unless the episode is about to end with that failure. A refusal, the
            # call's own time limit or a policy error is never tried again.
            cell["retrying"] = True
            cell["activity"] = f"waiting to retry after {calls[-1]} failed"
        elif calls and live:
            newest = os.path.join(latest, calls[-1])
            backend = (_record(newest, "request.json") or {}).get("backend")
            cell["activity"] = _activity(
                os.path.join(newest, "stdout.jsonl"), backend if backend == "claude" else "codex"
            )
            cell["call_started"] = _mtime(os.path.join(newest, "launch.json"))
    else:
        cell["state"] = "starting"
    if not live and cell["state"] in ("solving", "judging", "starting"):
        cell["interrupted"] = True
    return cell


_REFUSALS = {}  # call folder -> (stdout.jsonl's (size, mtime), refusal words or None)


def _gives_up(call, error):
    """ledger.final_failure for a failed call folder: runtime does not try this one again."""
    error = _object(error)
    mark = stat(os.path.join(call, "stdout.jsonl"))
    cached = _REFUSALS.get(call)
    if cached is None or cached[0] != mark:
        if len(_REFUSALS) > 500:
            _REFUSALS.clear()
        cached = (mark, refusal(call) if mark else None)
        _REFUSALS[call] = cached
    record = {
        "error": _text(error.get("error")),
        "error_type": error.get("type"),
        "refused": cached[1],
    }
    return final_failure(record)


def _retries(cell, folder, solvers):
    """How many base model calls the newest harness run tried again, from the warnings runtime
    records in its result.json ("call-NNN failed (attempt k); retrying in ...")."""
    if not solvers:
        return
    outcome = _record(folder, solvers[-1], "result.json") or {}
    warnings = outcome.get("warnings") if isinstance(outcome.get("warnings"), list) else []
    retried = sum(1 for text in warnings if isinstance(text, str) and RETRIED.search(text))
    if retried:
        cell["retries"] = retried


def _evaluation_order(name):
    """storage.evaluation_order: evaluation_harness10_x sorts after evaluation_harness9_x."""
    match = re.fullmatch(r"evaluation_harness([0-9]+)_(.*)", name)
    return (int(match.group(1)), match.group(2)) if match else (0, name)


def reusable(harness_dir, problem):
    """The finished evaluation run.py reuses for an incumbent (storage.scored_evaluation): the
    harness's own challenger evaluation of the problem first, otherwise its earliest one."""
    base = os.path.join(str(harness_dir), problem_folder(problem))
    own = f"evaluation_{os.path.basename(str(harness_dir))}_challenger"
    names = sorted(_folders(base, "evaluation_"), key=lambda n: (n != own, _evaluation_order(n)))
    for name in names:
        if os.path.isfile(os.path.join(base, name, "result.json")):
            return os.path.join(base, name)
    return None


def _named_folder(memory, value, harness, problem):
    """An evaluation folder named in a round's result (relative to memory), when it is one run.py
    can have written for this harness and problem. Anything else gives None, so that a hand-edited
    value cannot lead the scanner out of the memory folder."""
    if not isinstance(value, str):
        return None
    parts = value.split("/")
    if len(parts) != 3 or parts[0] != harness or parts[1] != problem_folder(problem):
        return None
    return os.path.join(str(memory), *parts) if EVALUATION.fullmatch(parts[2]) else None


def _reused_from(folder):
    """{harness, role} of the round an evaluation folder was made in, from its name."""
    match = EVALUATION.fullmatch(os.path.basename(folder))
    return {"harness": match.group(1), "role": match.group(2)} if match else None


def _summary(cells, scope="solved"):
    """What run.summarize records for one role, over the evaluations scored so far. The memory is
    the mean over the problems in `scope` (search.cost_scope: solved or all) of each one's peak."""
    scored = [cell for cell in cells if cell["state"] == "scored"]
    solved = [cell for cell in scored if cell.get("score") == 1]

    def total(rows, key):
        return sum(cell.get(key) or 0 for cell in rows)

    def tokens(rows, key):
        return sum(_number(_object(cell.get("tokens")).get(key)) or 0 for cell in rows)

    def count(category):
        return sum(cell.get("category") == category for cell in scored)

    found = {
        "problems": len(cells),
        "scored": len(scored),
        "solved": len(solved),
        "pass": count("PASS"),
        "pass_with_fix": count("PASS_WITH_FIX"),
        "reject": count("REJECT"),
        "harness_failures": count("HARNESS_FAILURE"),
        "limit_exceeded": count("LIMIT_EXCEEDED"),
        "seconds": total(scored, "seconds"),
        "seconds_solved": total(solved, "seconds"),
        "calls": total(scored, "calls"),
        "tokens_total": tokens(scored, "total"),
        "tokens_weighted": tokens(scored, "weighted"),
        "tokens_total_solved": tokens(solved, "total"),
        "tokens_weighted_solved": tokens(solved, "weighted"),
        "recorded": False,
    }
    found.update(memory_figures(solved if scope == "solved" else scored, scored))
    return found


def memory_figures(cells, every=None):
    """run.summarize's memory figures: memory_peak_mb, the mean of the evaluations' peaks in
    `cells`, None unless every one of them has a figure; memory_peak_mb_max, the highest peak of
    `every` evaluation (default: the same ones), None when none has a figure."""
    peaks = [_number(cell.get("memory_peak_mb")) for cell in cells]
    known = [_number(cell.get("memory_peak_mb")) for cell in (cells if every is None else every)]
    known = [peak for peak in known if peak is not None]
    return {
        "memory_peak_mb": round(sum(peaks) / len(peaks), 1)
        if peaks and all(peak is not None for peak in peaks)
        else None,
        "memory_peak_mb_max": max(known) if known else None,
    }


def _scores(value, computed=None):
    """A role's totals as the round's result recorded them; None when there are none. What an older
    round did not record (tokens, memory) is taken from `computed`, the sum over its evaluations."""
    if not isinstance(value, dict):
        return None
    found = {key: _number(value.get(key)) for key in SCORES}
    for key in BACKFILLED:
        if key not in value and computed:
            found[key] = computed.get(key)
    found.update(scored=found["problems"], recorded=True)
    return found


def _decision(result):
    """The round's decision {winner, rule, reason}, as text; None when it has none. A reason an older
    version of run.py wrote in dollars is replaced by the same decision in words (legacy: true)."""
    value = (result or {}).get("decision")
    if not isinstance(value, dict):
        return None
    found = {key: _text(value.get(key)) for key in ("winner", "rule", "reason")}
    reason = found.get("reason") or ""
    if "$" in reason or "USD" in reason or "dollar" in reason.lower():
        template = LEGACY_REASONS.get(found.get("rule") or "")
        found["reason"] = (
            template.format(winner=found.get("winner") or "incumbent")
            if template
            else "Decided by an older version of run.py, which compared cost instead of weighted "
            "tokens."
        )
        found["legacy"] = True
    return found


def _seeded(candidate, result, seed):
    """(seeded, seed folder) of a round: its harness is a copy of the seed harness, which run.py
    makes in round 1 when search.seed_harness is set (`seed`), instead of calling the proposer."""
    record = _record(candidate, "seed.json")
    if record is not None:
        return True, _text(record.get("seed")) if isinstance(record.get("seed"), str) else seed
    if (result or {}).get("seeded") is True or seed:
        return True, seed or None
    return False, None


def scan_round(
    candidate, memory, incumbent, live, run_dir=None, reevaluate=False, seed=None, scope="solved"
):
    """One round: its problems, how its harness came about, its evaluations and, once it is over,
    the decision. `seed`: the seed folder this round copies (round 1 of a seeded run), if any.
    `reevaluate`: search.reevaluate_incumbent; unless it is set, the incumbent's earlier
    evaluations are reused, and they are shown in place of new ones while the round runs. `scope`:
    search.cost_scope, the problems the memory figure is a mean over."""
    key = str(candidate)
    outcome, origin = os.path.join(key, "result.json"), os.path.join(key, "origin.json")
    store = (key, str(run_dir or ""), scope, book_mark())
    cached = _complete.get(store)
    if cached is not None:
        behind = cached[1]["incumbent"]
        # The incumbent's evaluations live in the incumbent's own folder, so that one counts too.
        if cached[0] == _mark(outcome, origin, *_origin_of(memory, behind)):
            return cached[1]
        _complete.pop(store, None)
    # Taken before anything is read, so that a change made meanwhile is noticed the next time.
    mark = _mark(outcome, origin)
    name = os.path.basename(key)
    data = {"harness": name, "dir": key}
    batch = read_json(os.path.join(key, "batch.json"))
    problems = []
    for item in batch if isinstance(batch, list) else []:
        if isinstance(item, dict) and "id" in item:
            statement = str(item.get("problem_statement") or "")
            problems.append(
                {
                    "id": str(item["id"]),
                    "statement": statement[:600],
                    "length": len(statement),
                    "source": _text(item.get("source")),
                }
            )
    data["batch"] = problems
    data["sampled_at"] = _mtime(os.path.join(key, "batch.json"))

    source = os.path.join(key, "src", "harness.py")
    data["has_source"] = os.path.isfile(source)
    data["frozen"] = os.path.isfile(os.path.join(key, "source.json"))
    data["files"] = (
        [f["name"] for f in source_files(os.path.join(key, "src"))] if data["has_source"] else []
    )
    data["rationale"] = os.path.isfile(os.path.join(key, "rationale.md"))
    result = _record(outcome) or None
    data["result"] = result
    if result:
        incumbent = _named(result.get("incumbent_harness"))
    data["incumbent"] = incumbent
    data["seeded"], data["seed"] = _seeded(key, result, seed)
    data["decision"] = _decision(result)
    invalid = bool(result) and result.get("status") == "invalid"

    # An attempt can be running only while the round is still waiting for its harness.
    proposing = bool(live) and not result and not data["has_source"]
    attempts = _numbered(key, "proposal-")
    proposals = []
    for attempt in attempts:
        entry = _proposal(key, name, attempt, proposing, attempt == attempts[-1])
        folder = os.path.join(key, attempt)
        entry["research"] = os.path.isfile(os.path.join(folder, "research-session.json"))
        if entry["state"] == "running":
            # A Claude Code proposer writes a stream-json stream; request.json says which kind it is.
            backend = (_record(folder, "request.json") or {}).get("backend")
            entry["activity"] = _activity(
                os.path.join(folder, "stdout.jsonl"), backend if backend == "claude" else "codex"
            )
        proposals.append(entry)
    data["proposals"] = proposals

    mark += _mark(*_origin_of(memory, incumbent))
    cells = {"challenger": [], "incumbent": []}
    if data["has_source"] and not invalid:
        # The challenger is always evaluated anew, in its own folder (challenger_evaluations
        # names those). The incumbent's evaluation can be an earlier one, from another round.
        recorded = _object((result or {}).get("incumbent_evaluations"))
        held = os.path.join(str(memory), incumbent) if incumbent else None
        for problem in problems:
            identifier = problem["id"]
            folder = os.path.join(key, problem_folder(identifier), f"evaluation_{name}_challenger")
            cell = scan_cell(
                folder, identifier, "challenger", name, judge_folder(run_dir, folder), live
            )
            cells["challenger"].append(cell)
            if not held:
                continue
            own = os.path.join(held, problem_folder(identifier), f"evaluation_{name}_incumbent")
            if result:
                named = recorded.get(identifier)
                folder = _named_folder(memory, named, incumbent, identifier) or own
            else:
                # Not decided yet: run.py reuses what it finds when the round's evaluation starts.
                folder = (None if reevaluate else reusable(held, identifier)) or own
            cell = scan_cell(
                folder, identifier, "incumbent", incumbent, judge_folder(run_dir, folder), live
            )
            if folder != own:
                cell.update(reused=True, reused_from=_reused_from(folder))
            cells["incumbent"].append(cell)
    data["cells"] = cells
    everything = cells["challenger"] + cells["incumbent"]
    data["scored"] = sum(cell["state"] == "scored" for cell in everything)
    data["evaluations"] = len(everything)
    data["reused"] = sum(bool(cell.get("reused")) for cell in everything)
    # What the round recorded once it is over; until then, a sum over what is scored so far.
    totals = {}
    for role in ("challenger", "incumbent") if incumbent and not invalid else ("challenger",):
        computed = _summary(cells[role], scope)
        recorded_scores = _scores((result or {}).get(f"{role}_scores"), computed)
        if recorded_scores or cells[role]:
            totals[role] = recorded_scores or computed
    data["totals"] = totals

    if result:
        data["state"] = "invalid" if invalid else "complete"
        data["finished_at"] = _mtime(outcome)
    elif data["has_source"]:
        data["state"] = (
            "selecting" if everything and data["scored"] == len(everything) else "evaluating"
        )
    elif proposals:
        data["state"] = "proposing"
    elif problems:
        data["state"] = "sampled"
    else:
        data["state"] = "allocated"
    # Only a round with nothing left to change is kept; anything else is read again every time.
    if result and mark[0] is not None and data["scored"] == len(everything):
        _complete[store] = (mark, data)
    return data


def _recorded(run_dir):
    """The run's own record of its finished rounds (rounds.json), by round number."""
    saved = read_json(os.path.join(run_dir, "rounds.json"))
    found = {}
    for item in saved if isinstance(saved, list) else []:
        number = item.get("iteration") if isinstance(item, dict) else None
        if isinstance(number, int) and not isinstance(number, bool):
            found[number] = item
    return found


def _outline(name, folder, result, incumbent):
    """A round whose folder in memory cannot be used: all that is known about it is what the
    run recorded in its own rounds.json when the round finished (nothing, if it never did)."""
    result = result or None
    if result:
        incumbent = _named(result.get("incumbent_harness"))
    totals = {}
    for role in ("challenger", "incumbent"):
        scores = _scores((result or {}).get(f"{role}_scores"))
        if scores:
            totals[role] = scores
    return {
        "harness": name,
        "dir": folder,
        "batch": [],
        "sampled_at": None,
        "proposals": [],
        "has_source": False,
        "frozen": False,
        "files": [],
        "rationale": False,
        "result": result,
        "incumbent": incumbent,
        "seeded": bool(result) and result.get("seeded") is True,
        "seed": None,
        "decision": _decision(result),
        "cells": {"challenger": [], "incumbent": []},
        "scored": 0,
        "evaluations": 0,
        "reused": 0,
        "totals": totals,
        "state": ("invalid" if result.get("status") == "invalid" else "complete")
        if result
        else "allocated",
    }


def _interruption(value):
    """What an interrupted run records in paused.json: {kind (usage_limit, outage or stopped),
    detail, at, paused: [ids of the problems that were saved mid-way]}; None for a pause on
    request."""
    record = _object(value)
    if not record:
        return None
    return {
        "kind": _text(record.get("kind")),
        "detail": _text(record.get("detail")),
        "at": _text(record.get("at")),
        "paused": [str(item)[:200] for item in record.get("paused") or []][:200]
        if isinstance(record.get("paused"), list)
        else [],
    }


def paused(run_dir):
    """paused.json, written when run.py paused on request (`search --stop-after N`) or because it
    was interrupted (reason "interrupted": the usage limit, an outage that lasted, Stop), and
    deleted when a search starts running rounds again: {after_round, next_round, iterations, at,
    reason, interruption}, or None for a run that is not paused (or a file that does not hold such
    a record). For an interrupted run `next_round` is the round that was in progress: resume goes
    on with it."""
    record = _record(run_dir, "paused.json")
    if record is None:
        return None
    after, following = record.get("after_round"), record.get("next_round")
    # A pause on request (--stop-after) follows a finished round. An interruption can come in the
    # first round, and run.py then writes after_round 0: that round resumes from where it stopped.
    first = record.get("reason") == "interrupted" and after == 0 and not isinstance(after, bool)
    if not (_count(after) or first) or following != after + 1:
        return None
    return {
        "after_round": after,
        "next_round": following,
        "iterations": _count(record.get("iterations")) or None,
        "at": record.get("at") if isinstance(record.get("at"), str) else None,
        "reason": record.get("reason") if isinstance(record.get("reason"), str) else None,
        "interruption": _interruption(record.get("interruption")),
    }


def pausing(run_dir):
    """pausing.json, which run.py writes when it is asked to pause (Ctrl+C in a terminal, Stop, a
    usage limit that a call met) and removes once paused.json is written: {kind, detail, at}, or
    None when there is none, or the run is paused already (paused.json is there). A search that
    was killed in the middle of a pause leaves one behind: the caller shows it only for a run that
    is live."""
    if os.path.isfile(os.path.join(str(run_dir), "paused.json")):
        return None
    record = _record(run_dir, "pausing.json")
    if record is None:
        return None
    return {
        "kind": _text(record.get("kind")),
        "detail": _text(record.get("detail")),
        "at": record.get("at") if isinstance(record.get("at"), str) else None,
    }


def lock_holder(run_dir, name=LOCK_FILE):
    """The process id in <run_dir>/.lock, which a running `run.py search` holds (an flock) and
    writes its pid into; None when there is none. The file stays after the search ends, so the
    pid is only a hint: whether that process still runs a search is for the caller to check.
    `name` is another lock file kept the same way (ADDED_LOCK_FILE, of `run.py add-problems`)."""
    try:
        with open(os.path.join(str(run_dir), name), "rb") as stream:
            text = stream.read(64).decode("ascii", "replace").strip()
    except (OSError, ValueError, TypeError):
        return None
    return int(text) if text.isdigit() and 0 < int(text) < 2**31 else None


def lock_held(path):
    """Whether a process holds an flock on this file now: asked as run.added_running asks (a lock
    tried without waiting, let go of at once), but with a shared lock, so that two UIs looking at
    once never take each other for the holder. A file that is not there is not held, and nothing
    is ever created or changed. Without flock (Windows) the pid inside the file tells, and a file
    another process has locked cannot be read at all."""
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

        return text.isdigit() and jobs.alive(int(text))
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


def added_state(run_dir):
    """What `run.py add-problems` is doing or did in a run folder, for the Overview: None when it
    never ran there; else {status, problems, harness, pid, started, ended, error, scores, running}.

    The record is added_problems.json ({pid, started, harness, problems, status running, done,
    paused or failed, ended, error, interruption, scores}); a paused one was interrupted (the
    usage limit, an outage that lasted, Stop) and saved what it had; `running` is true only while
    a live process holds .added.lock. A record that says running while nothing holds the lock
    belongs to a process that died or was killed: its status is "stopped" (start it again; what
    it finished is kept). While a process holds the lock the status is "running", whatever an
    earlier attempt left in the record (the new one rewrites it as soon as it has the lock).
    `scores` is {problems, solved} of a finished evaluation."""
    run_dir = str(run_dir)
    held = lock_held(os.path.join(run_dir, ADDED_LOCK_FILE))
    record = _record(run_dir, ADDED_FILE)
    if record is not None and record.get("status") not in ("running", "done", "failed", "paused"):
        record = None  # Not what run.py writes: nothing to say about it.
    if record is None and not held:
        return None
    # An earlier attempt's record, while a new process already holds the lock but has not yet
    # written its own: it describes nothing that is happening now.
    current = record if record is not None and (record["status"] == "running" or not held) else None
    record = current or {}
    status = "running" if held else record.get("status")
    if status == "running" and not held:
        status = "stopped"
    problems = record.get("problems")
    pid = lock_holder(run_dir, ADDED_LOCK_FILE) if held else None
    if pid is None:
        pid = record.get("pid") if _count(record.get("pid")) else None
    scores = _object(_object(record.get("scores")).get("challenger"))
    scored = _count(scores.get("problems"))
    return {
        "status": status,
        "running": held,
        "problems": [item for item in problems if isinstance(item, str)]
        if isinstance(problems, list)
        else [],
        "harness": record.get("harness") if _named(record.get("harness")) else None,
        "pid": pid,
        "started": record.get("started") if isinstance(record.get("started"), str) else None,
        "ended": record.get("ended") if isinstance(record.get("ended"), str) else None,
        "error": _text(record.get("error")) if status == "failed" else None,
        "interruption": _interruption(record.get("interruption")) if status == "paused" else None,
        "scores": {"problems": scored, "solved": _count(scores.get("solved"))}
        if status == "done" and scored
        else None,
    }


def _same_folder(first, second):
    """Whether two paths name one folder on disk, however each is spelled (also before it exists)."""
    try:
        return os.path.samefile(str(first), str(second))
    except (OSError, ValueError):
        return os.path.normcase(os.path.realpath(str(first))) == os.path.normcase(
            os.path.realpath(str(second))
        )


def research_folders(root):
    """The records folders `run.py research` left in <root>, oldest first: one per Start research,
    named by its local time, with a request.json. Anything else there (a log file someone put
    beside them, a folder without a request.json) is not a record."""
    try:
        return sorted(
            entry.name
            for entry in os.scandir(str(root))
            if entry.is_dir() and os.path.isfile(os.path.join(entry.path, "request.json"))
        )
    except (OSError, ValueError, TypeError):
        return []


def research_record(root, papers):
    """The newest record `run.py research` left in <root> (<parent of search.run_dir>/research/)
    for the papers folder `papers`: one folder per Start research, named by its time, holding
    request.json (task, keep_top, papers_dir, researcher, started_at, pid), trash.json (what went
    to the Trash: moved, destination, error), call-001/ (the researcher's call: prompt.txt is the
    exact prompt sent, response.txt its answer, stderr.txt what the CLI said besides,
    reasoning.md its reasoning summary, warnings.json what went wrong without failing it), work/
    and, once it has ended, result.json (status "complete", "paused" with a reason or "failed"
    with an error, warnings, the final message, files, finished_at). A record of another papers
    folder (two workflow files may share the runs folder) is not this one's; None when there is
    none, or no papers folder. `status` is None while result.json is missing: the research is
    running, or its process ended before writing it. `written` is when request.json was written
    (epoch seconds), which tells whether a record belongs to a job that started at a known time.
    `call` is the ledger id of its call (ledger.scan_research)."""
    if not papers:
        return None
    folder = request = None
    for name in reversed(research_folders(root)):  # The names are times: the newest first.
        found = _record(str(root), name, "request.json") or {}
        if isinstance(found.get("papers_dir"), str) and _same_folder(found["papers_dir"], papers):
            folder, request = os.path.join(str(root), name), found
            break
    if folder is None:
        return None
    result = _record(folder, "result.json") or {}
    files = None
    if isinstance(result.get("files"), list):
        # The names of the files now in the papers folder (an entry may be an object with a name).
        files = [item.get("name") if isinstance(item, dict) else item for item in result["files"]]
        files = [name for name in files if isinstance(name, str)]
    call = os.path.join(folder, "call-001")

    def when(value):
        """A time as run.py wrote it: ISO text or epoch seconds."""
        return value if isinstance(value, str) or _number(value) is not None else None

    def existing(name):
        """A file of the call that holds something, or None."""
        path = os.path.join(call, name)
        try:
            return path if os.path.isfile(path) and os.path.getsize(path) > 0 else None
        except OSError:
            return None

    def texts(value):
        return [item for item in value if isinstance(item, str)] if isinstance(value, list) else []

    try:
        written = os.path.getmtime(os.path.join(folder, "request.json"))
    except OSError:
        written = None
    researcher = _object(request.get("researcher"))
    trash = _record(folder, "trash.json")
    return {
        "dir": folder,
        "written": written,
        "task": _text(request.get("task")),
        "keep_top": _count(request.get("keep_top")) or None,
        "papers_dir": request["papers_dir"],
        "pid": _count(request.get("pid")) or None,
        "researcher": {
            key: researcher.get(key)
            for key in ("backend", "model", "effort", "ultracode")
            if isinstance(researcher.get(key), (str, bool))
        },
        "started": when(request.get("started_at")),
        # What was moved to the Trash before the session started (trash.json), when it says.
        "trash": {
            "moved": texts(trash.get("moved")),
            "destination": _text(trash.get("destination")),
            "error": _text(trash.get("error")),
        }
        if trash is not None
        else None,
        "status": result.get("status") if isinstance(result.get("status"), str) else None,
        "reason": _text(result.get("reason")),  # why it paused
        "error": _text(result.get("error")),  # why it failed
        "warnings": texts(result.get("warnings")),
        "final_message": _text(result.get("final_message")),  # the session's last words
        "files": files,
        "finished": when(result.get("finished_at")),
        "prompt": existing("prompt.txt"),
        "response": existing("response.txt"),
        "stderr": existing("stderr.txt"),
        "reasoning": existing("reasoning.md"),
        "call_warnings": existing("warnings.json"),
        "call": f"r:{os.path.basename(folder)}/call-001" if os.path.isdir(call) else None,
    }


def _run_config(saved):
    """The settings a run records, in one mapping: run.json's identity holds the settings that
    must not change between rounds (without the proposer, search.iterations and
    search.evaluation_workers), and "soft" those that may, as they were at its last start or
    resume. An older run.json holds them all in its identity."""
    config = _object(saved.get("identity")).get("config")
    if not isinstance(config, dict):
        return None
    config = json.loads(json.dumps(config))
    soft = _object(saved.get("soft"))
    if isinstance(soft.get("proposer"), dict):
        config["proposer"] = soft["proposer"]
    search = config.get("search")
    if isinstance(search, dict):
        for key in SOFT_SEARCH_KEYS:
            if _count(soft.get(key)):
                search[key] = soft[key]
    # The base models' token weights (price_*), soft since they are always applied anew.
    for role, prices in _object(soft.get("token_weights")).items():
        if role in ("target", "target2") and isinstance(config.get(role), dict):
            for key, value in _object(prices).items():
                if key.startswith("price_") and _number(value) is not None:
                    config[role][key] = value
    return config


def scan_run(run_dir, memory_dir, iterations, live):
    """Where a run stands. `iterations` and `memory_dir` come from the YAML until run.json exists
    (or, for `iterations`, as long as run.json records none)."""
    run_dir = str(run_dir)
    saved = _record(run_dir, "run.json")
    run = {
        "dir": run_dir,
        "name": os.path.basename(run_dir.rstrip("/\\")),
        "exists": saved is not None,
        "folder_exists": os.path.isdir(run_dir),
        "id": None,
        "config": None,
        "paused": None,
        "pausing": None,
        "stop_after": None,
        "lock_pid": lock_holder(run_dir),
        # What `run.py add-problems` does for the problems added after the run started (or None).
        "added": added_state(run_dir),
        "unreadable": None,
    }
    if saved is None and os.path.isfile(os.path.join(run_dir, "run.json")):
        # run.py refuses both to continue this run and to start a new one over it.
        run["unreadable"] = (
            "run.json is in this run folder but cannot be read (it is cut short or not a JSON object)"
        )
    search = {}
    if run["exists"]:
        config = _run_config(saved)
        run["id"] = saved.get("id") if isinstance(saved.get("id"), str) else None
        run["started_at"] = _mtime(os.path.join(run_dir, "run.json"))
        # A pause asked for with --stop-after and not reached yet: a bare --resume still pauses there.
        run["stop_after"] = _count(saved.get("stop_after")) or None
        run["paused"] = paused(run_dir)
        run["pausing"] = pausing(run_dir)
        if isinstance(config, dict):
            run["config"] = config
            search = _object(config.get("search"))
            iterations = _count(search.get("iterations")) or iterations
            folder = _object(config.get("storage")).get("memory_dir")
            memory_dir = folder if isinstance(folder, str) and folder else memory_dir
    run["iterations"] = _count(iterations)
    run["memory_dir"] = str(memory_dir or "")
    seed = search.get("seed_harness")
    run["seed_harness"] = seed if isinstance(seed, str) and seed else None
    run["reevaluate_incumbent"] = search.get("reevaluate_incumbent") is True
    run["cost_scope"] = "all" if search.get("cost_scope") == "all" else "solved"

    rounds, incumbent = [], None
    recorded = _recorded(run_dir)
    for index in range(1, run["iterations"] + 1):
        planted = run["seed_harness"] if index == 1 else None
        entry = {
            "iteration": index,
            "state": "pending",
            "harness": None,
            "incumbent": incumbent,
            "has_source": False,
            "missing": False,
            "seeded": bool(planted),
            "seed": planted,
        }
        name = (_record(run_dir, "rounds", f"{index:03d}.json") or {}).get("harness")
        if _named(name):
            candidate = os.path.join(run["memory_dir"], name)
            # The same test run.py makes (storage.allocate): the folder must be this run's round.
            # Once the memory folder was emptied, the name can belong to another run or to nothing.
            mine = bool(run["memory_dir"]) and read_json(
                os.path.join(candidate, "origin.json")
            ) == {"run_id": run["id"], "iteration": index}
            if mine:
                try:
                    entry.update(
                        scan_round(
                            candidate,
                            run["memory_dir"],
                            incumbent,
                            live,
                            run_dir=run_dir,
                            reevaluate=run["reevaluate_incumbent"],
                            seed=planted,
                            scope=run["cost_scope"],
                        )
                    )
                except Exception as error:  # noqa: BLE001 -- one folder must not blank the page.
                    entry.update(_outline(name, candidate, recorded.get(index), incumbent))
                    entry.update(_unreadable(error))
            else:
                entry.update(_outline(name, candidate, recorded.get(index), incumbent))
                entry["missing"] = True
            entry["iteration"] = index
            if entry.get("result"):
                incumbent = _named(entry["result"].get("winner_harness")) or incumbent
        rounds.append(entry)
    run["rounds"] = rounds
    run["incumbent"] = incumbent

    current = {"round": None, "stage": "idle"}
    if run["exists"]:
        current = {"round": run["iterations"], "stage": "done"}
        for entry in rounds:
            state = entry["state"]
            if state in ("complete", "invalid"):
                continue
            stage = {
                "pending": "sample",
                "allocated": "sample",
                "sampled": "propose",
                "proposing": "propose",
                "evaluating": "evaluate",
                "selecting": "select",
            }[state]
            # In a seeded round the propose stage is a copy of the seed harness: no model call.
            current = {"round": entry["iteration"], "stage": stage, "seeded": entry["seeded"]}
            break
    run["current"] = current
    run["completed_rounds"] = sum(entry["state"] in ("complete", "invalid") for entry in rounds)

    manifest = _record(run_dir, "best", "manifest.json")
    if manifest is not None:
        run["best"] = {
            "harness": manifest.get("harness"),
            "iteration": manifest.get("iteration"),
            "selected_after_round": manifest.get("selected_after_round"),
            "dir": os.path.join(run_dir, "best"),
            "files": sorted(_object(manifest.get("files"))),
        }
    else:
        run["best"] = None
    return run


def run_index(run_dirs):
    """run id -> folder name, for labelling ledger rows and harnesses that came from other runs."""
    index = {}
    for run_dir in run_dirs:
        parent = os.path.dirname(str(run_dir).rstrip("/\\"))
        candidates = [str(run_dir)]
        try:
            candidates += [entry.path for entry in os.scandir(parent) if entry.is_dir()]
        except (OSError, ValueError):
            pass
        for folder in candidates:
            saved = _record(folder, "run.json") or {}
            if isinstance(saved.get("id"), str) and saved["id"]:
                index[saved["id"]] = {"name": os.path.basename(folder.rstrip("/\\")), "dir": folder}
    return index


def harness_names(memory_dir):
    """The harnessN folders now in a memory folder, whichever run wrote them, in numeric order."""
    names = (n for n in _folders(str(memory_dir), "harness") if HARNESS.fullmatch(n))
    return sorted(names, key=lambda n: int(n[7:]))


def _problem_id(folder):
    """The problem id of a problem_<encoded id> folder: problem.json, else the folder name."""
    identifier = (_record(folder, "problem.json") or {}).get("id")
    if isinstance(identifier, str) and identifier:
        return identifier
    return os.path.basename(folder)[8:]


def _evaluation(folder, problem):
    """One evaluation folder of a harness, as a row of that harness's record."""
    details = _record(folder, "evaluation.json") or {}
    outcome = _record(folder, "result.json")
    entry = {
        "problem": _text(details.get("problem_id")) or problem,
        "comparison": _text(details.get("comparison")) or "",
        "role": _text(details.get("role")) or "",
        "dir": folder,
        "scored": outcome is not None,
    }
    if outcome is not None:
        found = _outcome(outcome, folder)
        del found["state"]
        entry.update(found, fixed=os.path.isfile(os.path.join(folder, "judge-fixed-proof.md")))
    return entry


def _evaluations(base, keep=None):
    """Every evaluation of a harness folder. `keep(folder, entry)` may add to each row. A row is
    marked `outside_round` when its problem is not in the batch of the round it was made for (the
    problems added after a run started, which add-problems evaluates in round 1's folder until the
    run is continued with them)."""
    found, batches = [], {}
    for problem in _folders(base, "problem_"):
        place = os.path.join(base, problem)
        identifier = _problem_id(place)
        for evaluation in sorted(_folders(place, "evaluation_"), key=_evaluation_order):
            folder = os.path.join(place, evaluation)
            try:
                entry = _evaluation(folder, identifier)
                if keep is not None:
                    keep(folder, entry)
                round_of = entry["comparison"]
                if HARNESS.fullmatch(round_of):
                    if round_of not in batches:
                        batches[round_of] = batch_ids(os.path.join(os.path.dirname(base), round_of))
                    listed = batches[round_of]
                    if listed is not None and entry["problem"] not in listed:
                        entry["outside_round"] = True
            except Exception as error:  # noqa: BLE001 -- keep the other evaluations.
                row = {"problem": identifier, "comparison": "", "role": "", "dir": folder}
                entry = dict(row, scored=False, **_unreadable(error))
            found.append(entry)
    return found


def _stats(name, evaluations):
    """A harness's record over its problems. A problem it met more than once counts once, with
    the evaluation run.py would reuse for it: its own round's first, otherwise the earliest."""
    own = f"evaluation_{name}_challenger"
    chosen = {}
    for entry in evaluations:
        if not entry.get("scored"):
            continue
        rank = (
            os.path.basename(entry["dir"]) != own,
            _evaluation_order(os.path.basename(entry["dir"])),
        )
        if entry["problem"] not in chosen or rank < chosen[entry["problem"]][0]:
            chosen[entry["problem"]] = (rank, entry)
    for _, entry in chosen.values():
        entry["counted"] = True
    rows = [entry for _, entry in chosen.values()]
    solved = [row for row in rows if row.get("score") == 1]

    def total(items, key):
        return sum(_number(item.get(key)) or 0 for item in items)

    def tokens(items, key):
        return sum(_number(_object(item.get("tokens")).get(key)) or 0 for item in items)

    def count(category):
        return sum(row.get("category") == category for row in rows)

    return {
        "evaluations": len(evaluations),
        "problems": len(rows),
        "solved": len(solved),
        "pass": count("PASS"),
        "pass_with_fix": count("PASS_WITH_FIX"),
        "reject": count("REJECT"),
        "failures": count("HARNESS_FAILURE"),
        "limit_exceeded": count("LIMIT_EXCEEDED"),
        "seconds": total(rows, "seconds"),
        "seconds_solved": total(solved, "seconds"),
        "calls": total(rows, "calls"),
        "tokens_total": tokens(rows, "total"),
        "tokens_weighted": tokens(rows, "weighted"),
        "tokens_total_solved": tokens(solved, "total"),
        "tokens_weighted_solved": tokens(solved, "weighted"),
        # Mean peak memory over all problems and over the solved ones (a run's cost_scope picks one).
        "memory_peak_mb": memory_figures(rows)["memory_peak_mb"],
        "memory_peak_mb_max": memory_figures(rows)["memory_peak_mb_max"],
        "memory_peak_mb_solved": memory_figures(solved, rows)["memory_peak_mb"],
    }


def _kind(base, origin):
    """seeded (a copy of a seed harness), proposed (written by a run's proposer) or external
    (placed in memory by hand), as storage.memory_index tells them apart; and the seed folder."""
    seed = _record(base, "seed.json")
    if seed is not None:
        return "seeded", seed.get("seed") if isinstance(seed.get("seed"), str) else None
    return ("proposed" if origin else "external"), None


def _harness(memory, name):
    base = os.path.join(memory, name)
    entry = {
        "name": name,
        "number": int(name[7:]),
        "dir": base,
        "run_id": None,
        "iteration": None,
        "origin": "external",
        "seed": None,
        "has_source": False,
        "files": [],
        "status": None,
        "result": None,
        "decision": None,
        "faced": None,
        "proposals": 0,
        "evaluations": [],
        "stats": _stats(name, []),
        "created": None,
    }
    try:
        origin = _record(base, "origin.json") or {}
        result = _record(base, "result.json") or None
        evaluations = _evaluations(base)
        source = os.path.join(base, "src")
        run_id = origin.get("run_id")
        kind, seed = _kind(base, origin)
        entry.update(
            run_id=run_id if isinstance(run_id, str) else None,
            iteration=_count(origin.get("iteration")) or None,
            origin=kind,
            seed=seed,
            has_source=os.path.isfile(os.path.join(source, "harness.py")),
            files=[f["name"] for f in source_files(source)] if os.path.isdir(source) else [],
            status=_text(result.get("status")) if result is not None else None,
            result=result,
            decision=_decision(result),
            faced=_named((result or {}).get("incumbent_harness")),
            proposals=len(_numbered(base, "proposal-")),
            evaluations=evaluations,
            stats=_stats(name, evaluations),
            created=_mtime(os.path.join(base, "origin.json")) or _mtime(base),
        )
    except Exception as error:  # noqa: BLE001 -- one folder must not hide the other harnesses.
        entry.update(_unreadable(error))
    return entry


def scan_harnesses(memory_dir):
    """Every harness in memory with all of its evaluations, across rounds and runs."""
    memory = str(memory_dir)
    return [_harness(memory, name) for name in harness_names(memory)]


def _memory_index(run_dir, name, run_id):
    """The memory index run.py wrote for the proposer before this harness was proposed
    (workspace/memory_index.md): what the proposer was shown. run.py writes it again before
    every proposal, so only the newest one is kept."""
    if not run_dir or not run_id:
        return None
    workspace = os.path.join(str(run_dir), "workspace")
    index = _record(workspace, "memory_index.json") or {}
    if index.get("harness") != name or index.get("run_id") != run_id:
        return None
    path = os.path.join(workspace, "memory_index.md")
    text, truncated, _ = read_text(path, 400_000)
    return {"text": text, "truncated": truncated, "path": path, "written": _mtime(path)}


def _verdict(folder, entry):
    """The judge's feedback that run.py keeps in memory (verdict.json), for one evaluation row."""
    verdict = _record(folder, "verdict.json") or {}
    entry.update(
        verdict=_text(verdict.get("verdict")),
        edits=_text(verdict.get("edits")),
        bugs=(_text(verdict.get("bugs")) or "")[:4000],
        solution=os.path.isfile(os.path.join(folder, "solution.md")),
    )


def harness_detail(memory_dir, name, live=False, run_id=None, run_dir=None):
    """One harness in full. `live` says that a search is writing to this memory folder now:
    only then can its last proposal attempt be running. With `run_id`, the id of the run that
    search belongs to, that holds only for a harness of that run. `run_dir`, that run's folder,
    holds the memory index its proposer was shown."""
    if not HARNESS.fullmatch(name or ""):
        raise ValueError("Unknown harness")
    base = os.path.join(str(memory_dir), name)
    if not os.path.isdir(base):
        raise ValueError(f"{name} is not in this memory folder")
    source = os.path.join(base, "src")
    files, links = [], []
    for item in source_files(source, links) if os.path.isdir(source) else []:
        text, truncated, _ = read_text(item["path"], 400_000)
        files.append(dict(item, text=text, truncated=truncated))
    frozen = (_record(base, "source.json") or {}).get("files")
    integrity = None
    if isinstance(frozen, dict):
        current = {}
        for item in files:
            if os.path.basename(item["name"]) == ".gitkeep":
                continue  # run.py leaves these out of the frozen hashes.
            try:
                with open(item["path"], "rb") as stream:
                    current[item["name"]] = hashlib.sha256(stream.read()).hexdigest()
            except OSError:
                current[item["name"]] = None
        # A link added to the bundle is a change too: run.py refuses a bundle that holds one.
        integrity = {
            "ok": current == frozen and not links,
            "frozen": sorted(frozen),
            "current": sorted(current),
            "links": sorted(links),
        }
    rationale, _, _ = read_text(os.path.join(base, "rationale.md"), 400_000)
    origin, result = _record(base, "origin.json"), _record(base, "result.json") or None
    kind, seed = _kind(base, origin)
    batch = read_json(os.path.join(base, "batch.json"))
    batch = batch if isinstance(batch, list) else []
    mine = run_id is None or _object(origin).get("run_id") == run_id
    # As in scan_round: an attempt can be running only while the round still waits for its harness.
    proposing = (
        bool(live)
        and result is None
        and not os.path.isfile(os.path.join(source, "harness.py"))
        and mine
    )
    attempts = _numbered(base, "proposal-")
    proposals = []
    for attempt in attempts:
        entry = _proposal(base, name, attempt, proposing, attempt == attempts[-1])
        folder = os.path.join(base, attempt)
        sources = _record(folder, "research-sources.json") or {}
        reported, events = sources.get("reported_sources"), sources.get("web_events")
        notes, _, _ = read_text(os.path.join(folder, "research.md"), 200_000)
        entry.update(
            finished=entry["state"] in ("ok", "error"),  # Ran to its own end, well or badly.
            sources=[
                s["record"]
                for s in (reported if isinstance(reported, list) else [])
                if isinstance(s, dict) and isinstance(s.get("record"), dict)
            ],
            web_events=len(events) if isinstance(events, list) else 0,
            research_notes=notes,
        )
        proposals.append(entry)
    evaluations = _evaluations(base, _verdict)
    owner = _object(origin).get("run_id")
    return {
        "name": name,
        "dir": base,
        "origin": origin,
        "kind": kind,
        "seed": seed,
        "seed_files": sorted(_object((_record(base, "seed.json") or {}).get("files"))),
        "result": result,
        "decision": _decision(result),
        "faced": _named((result or {}).get("incumbent_harness")),
        "batch": [str(p.get("id")) for p in batch if isinstance(p, dict)],
        "files": files,
        "integrity": integrity,
        "rationale": rationale,
        "proposals": proposals,
        "evaluations": evaluations,
        "stats": _stats(name, evaluations),
        "memory_index": _memory_index(run_dir, name, owner if isinstance(owner, str) else None)
        if mine
        else None,
    }


def diff_bundles(first, second, first_label, second_label):
    """Unified diffs between two harness bundles, file by file."""

    def load(directory):
        bundle = {}
        for item in source_files(directory) if os.path.isdir(str(directory)) else []:
            bundle[item["name"]] = read_text(item["path"], 400_000)[0]
        return bundle

    before, after = load(first), load(second)
    changes = []
    for name in sorted(set(before) | set(after), key=lambda n: (n != "harness.py", n)):
        old, new = before.get(name), after.get(name)
        if old == new:
            status, text = "unchanged", ""
        else:
            status = "added" if old is None else "removed" if new is None else "changed"
            text = "".join(
                difflib.unified_diff(
                    (old or "").splitlines(keepends=True),
                    (new or "").splitlines(keepends=True),
                    fromfile=f"{first_label}/{name}",
                    tofile=f"{second_label}/{name}",
                )
            )
        changes.append({"file": name, "status": status, "diff": text})
    return changes


def _call_state(folder):
    """ok, error, interrupted or unfinished, for one call record (runtime's call folder)."""
    if not os.path.isfile(os.path.join(folder, "process.json")):
        return "unfinished"
    failure = os.path.join(folder, "error.json")
    if stopped(read_json(failure)):
        return "interrupted"
    if os.path.isfile(failure) or not os.path.isfile(os.path.join(folder, "response.txt")):
        return "error"
    return "ok"


def _call(folder, name):
    """One model call of an evaluation: who was asked, how long it took and how it ended."""
    path = os.path.join(folder, name)
    request = _record(path, "request.json") or {}
    model = _object(request.get("model"))
    return {
        "name": name,
        "dir": path,
        "model": _text(model.get("model")) if isinstance(model.get("model"), str) else None,
        "effort": _text(model.get("effort")) if isinstance(model.get("effort"), str) else None,
        "backend": request.get("backend")
        if request.get("backend") in ("codex", "claude")
        else None,
        "seconds": _number((_record(path, "process.json") or {}).get("elapsed_seconds")),
        "state": _call_state(path),
    }


def _work_files(folder, limit=300):
    """The files a harness left in its work folder (solver-NNN/work): its trajectory."""
    found = []
    for item in source_files(folder) if os.path.isdir(folder) else []:
        found.append({"name": item["name"], "size": item["size"], "path": item["path"]})
        if len(found) >= limit:
            break
    return sorted(found, key=lambda item: item["name"])


def _strings(value):
    return [str(item) for item in value] if isinstance(value, list) else []


def _count_lines(path, size):
    """How many lines a text file has, or None when it is too large to read through."""
    if size > LOG_COUNT_LIMIT:
        return None
    lines, last = 0, b"\n"
    try:
        with open(path, "rb") as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                lines += chunk.count(b"\n")
                last = chunk[-1:]
    except OSError:
        return None
    return lines + (0 if last == b"\n" else 1)


def harness_log(base):
    """What the harness printed (solver-NNN/harness.log), for the evaluation's Harness run tab: the
    start of the text (at most LOG_LIMIT bytes) with whether it was cut, the file's size and line
    count. A harness run without the file has `log_bytes` None (the page leaves the block out).
    Read only."""
    path = os.path.join(base, "harness.log")
    if not os.path.isfile(path):
        return {
            "log": "",
            "log_truncated": False,
            "log_bytes": None,
            "log_lines": None,
            "log_path": path,
        }
    text, truncated, size = read_text(path, LOG_LIMIT)
    return {
        "log": text,
        "log_truncated": truncated,
        "log_bytes": size,
        "log_lines": _count_lines(path, size),
        "log_path": path,
    }


def evaluation_detail(folder, judges=None):
    """One evaluation: problem, proof, verdict, every harness run with its trajectory and calls,
    and the judge's reviews. `judges`: the folder of its judge-NNN runs, when the UI may read it."""
    folder = str(folder)
    result = _record(folder, "result.json")
    spent = _spent(result, folder) if result else None
    detail = {
        "dir": folder,
        "evaluation": _record(folder, "evaluation.json"),
        "result": result,
        "tokens": spent["tokens"] if spent else None,
        "models": spent["models"] if spent else {},
        "memory_peak_mb": spent["memory_peak_mb"] if spent else None,
        "verdict": _record(folder, "verdict.json"),
        "problem": read_text(os.path.join(folder, "problem.md"), 400_000)[0],
        "solution": read_text(os.path.join(folder, "solution.md"), 1_000_000)[0],
        "fixed_proof": read_text(os.path.join(folder, "judge-fixed-proof.md"), 1_000_000)[0],
        "solvers": [],
        "judge_dir": str(judges) if judges else None,
        "judges": [],
    }
    for name in _numbered(folder, "solver-"):
        base = os.path.join(folder, name)
        result = _record(base, "result.json")
        launch = _record(base, "launch.json") or {}
        # A run that was stopped or cancelled runs again on resume. It is reported as interrupted,
        # without the error recorded for it: it is not a failure.
        halted = stopped(result)
        students = []
        for student in launch.get("students") if isinstance(launch.get("students"), list) else []:
            if isinstance(student, dict):
                students.append(
                    {key: _text(student.get(key)) for key in ("model", "backend", "effort")}
                )
        weights = {} if current_book() else solver_weights(base)
        tokens, by_model = evaluation_tokens(result or {}, weights, current_book())
        try:
            memory = measures.episode_memory(base)
        except Exception:  # noqa: BLE001 -- damaged samples must not hide the rest of the run.
            memory = None
        detail["solvers"].append(
            {
                "name": name,
                "dir": base,
                "tokens": tokens,
                "model_tokens": by_model,
                "memory": memory,
                "memory_late": _late_sampling(base),
                # Time the episode spent waiting to retry failed calls (not counted in its seconds
                # or against its time limit), and each wait.
                "paused_seconds": _number((result or {}).get("paused_seconds")),
                "waits": _waits((result or {}).get("waits")),
                "result": None if halted else result,
                "interrupted": halted,
                "started": _mtime(os.path.join(base, "launch.json")),
                "sandbox": _text(launch.get("sandbox")),
                "students": students,
                "limits": {
                    key: _number(value) for key, value in _object(launch.get("limits")).items()
                },
                "warnings": _strings((result or {}).get("warnings")),
                "calls": [_call(base, call) for call in _numbered(base, "call-")],
                # What run.py saved when it paused this harness run; the limit it was stopped at.
                "state": attempt_state(base),
                "stopped_at": _limit(result or {}),
                **harness_log(base),
                "work": _work_files(os.path.join(base, "work")),
            }
        )
    for name in _numbered(judges, "judge-") if judges else []:
        base = os.path.join(str(judges), name)
        result = _record(base, "result.json")
        failure = read_json(os.path.join(base, "error.json"))
        if result is not None:
            # The judge-fixed proof is in memory as judge-fixed-proof.md; the rest is the verdict.
            result = {key: value for key, value in result.items() if key != "solution"}
        attempts = []
        for attempt in _numbered(base, "attempt-"):
            entry = _call(base, attempt)
            entry["error"] = _text(
                _object(read_json(os.path.join(entry["dir"], "error.json"))).get("error")
            )
            attempts.append(entry)
        detail["judges"].append(
            {
                "name": name,
                "dir": base,
                "result": result,
                "error": None if stopped(failure) else failure,
                "interrupted": stopped(failure),
                "attempts": attempts,
            }
        )
    return detail


def forget():
    _complete.clear()
    _requested.clear()
    measures.forget()
