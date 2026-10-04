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

from ledger import RETRIED, final_failure, last_activity, read_json, read_text, refusal, stat

HARNESS = re.compile(r"harness[1-9][0-9]*")
LOCK_FILE = ".lock"  # run.LOCK_FILE: held by the `run.py search` running in a run folder
SOFT_SEARCH_KEYS = ("iterations", "evaluation_workers")  # run.SOFT_SEARCH_KEYS
# The folder run.py gives one evaluation: evaluation_<harness of the round>_<role>.
EVALUATION = re.compile(r"evaluation_(harness[1-9][0-9]*)_(challenger|incumbent)")
# What a harness run records when it was stopped (Stop, Ctrl-C) or cancelled with its round.
STOPPED = ("Interrupted", "Evaluation cancelled")
# A role's totals as run.summarize records them in a round's result.
SCORES = (
    "problems",
    "solved",
    "pass",
    "pass_with_fix",
    "reject",
    "harness_failures",
    "cost_usd",
    "seconds",
    "cost_usd_solved",
    "seconds_solved",
    "calls",
)
# candidate folder and run folder -> (identity of the files it was read from, scanned round), for
# finished rounds
_complete = {}
# student call folder -> (identity of its request.json, the model it asked for)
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
    Stop (a call records a KeyboardInterrupt, a harness run 'Interrupted'), and the other
    evaluations of a parallel round, which run.py cancels as soon as one of them fails or the
    search is stopped ('Evaluation cancelled')."""
    return isinstance(record, dict) and (
        record.get("type") == "KeyboardInterrupt" or record.get("error") in STOPPED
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


def _models(usage):
    """Calls and cost per student model, from the usage a harness run recorded."""
    found = {}
    for name, entry in _object(usage).items():
        if isinstance(name, str) and isinstance(entry, dict):
            found[name] = {
                "calls": _count(entry.get("calls")),
                "cost_usd": _number(entry.get("cost_usd")),
            }
    return found


def _spent(record):
    """What a harness run cost: from an evaluation's result.json or its solver.json checkpoint."""
    models = _models(record.get("usage"))
    calls = _number(record.get("calls"))
    return {
        "cost_usd": _number(record.get("cost_usd")),
        "seconds": _number(record.get("seconds")),
        "calls": sum(entry["calls"] for entry in models.values()) if calls is None else calls,
        "models": models,
    }


def _outcome(result):
    """A finished evaluation (its result.json): the verdict and what the harness run cost."""
    score = _number(result.get("score"))
    return dict(
        _spent(result),
        state="scored",
        score=score if score in (0, 1) else None,  # Older records with 0.5 are not a v2 score.
        category=_text(result.get("category")),
        error=_text(result.get("error")),
    )


def _call_model(folder):
    """The model a student call asked for (its request.json), read once per version of the file."""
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
        cell.update(_outcome(result))
        _retries(cell, folder, solvers)
        return cell
    checkpoint = _record(folder, "solver.json")
    if checkpoint is not None:
        # The harness has returned: run.py judges its proof now, or scores its failure 0.
        cell.update(_spent(checkpoint), state="judging")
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
            models.setdefault(name, {"calls": 0, "cost_usd": None})["calls"] += 1
        failures = [read_json(os.path.join(latest, call, "error.json")) for call in calls]
        failed = [error for error in failures if error is not None and not stopped(error)]
        cell.update(
            state="solving",
            calls=len(calls),
            models=models,
            solver_started=_mtime(os.path.join(latest, "launch.json")),
        )
        if failed:
            # Failed attempts of a request runtime tries again (up to 6 times): not yet a failure.
            cell["failed_calls"] = len(failed)
        outcome = _record(latest, "result.json")
        if outcome is not None:
            # The harness run ended and run.py did not take it further: it was stopped or
            # cancelled (Resume runs it again), or the infrastructure failed.
            if stopped(outcome):
                cell["interrupted"] = True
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
            # (60 s to 30 min), unless the episode is about to end with that failure. A refusal, the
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
    """How many student calls the newest harness run tried again, from the warnings runtime
    records in its result.json ("call-NNN failed (attempt k of n); retrying in ...")."""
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


def _summary(cells):
    """What run.summarize records for one role, over the evaluations scored so far."""
    scored = [cell for cell in cells if cell["state"] == "scored"]
    solved = [cell for cell in scored if cell.get("score") == 1]

    def total(rows, key):
        return sum(cell.get(key) or 0 for cell in rows)

    def count(category):
        return sum(cell.get("category") == category for cell in scored)

    return {
        "problems": len(cells),
        "scored": len(scored),
        "solved": len(solved),
        "pass": count("PASS"),
        "pass_with_fix": count("PASS_WITH_FIX"),
        "reject": count("REJECT"),
        "harness_failures": count("HARNESS_FAILURE"),
        "cost_usd": total(scored, "cost_usd"),
        "seconds": total(scored, "seconds"),
        "cost_usd_solved": total(solved, "cost_usd"),
        "seconds_solved": total(solved, "seconds"),
        "calls": total(scored, "calls"),
        "recorded": False,
    }


def _scores(value):
    """A role's totals as the round's result recorded them; None when there are none."""
    if not isinstance(value, dict):
        return None
    found = {key: _number(value.get(key)) for key in SCORES}
    found.update(scored=found["problems"], recorded=True)
    return found


def _decision(result):
    """The round's decision {winner, rule, reason}, as text; None when it has none."""
    value = (result or {}).get("decision")
    if not isinstance(value, dict):
        return None
    return {key: _text(value.get(key)) for key in ("winner", "rule", "reason")}


def _seeded(candidate, result, seed):
    """(seeded, seed folder) of a round: its harness is a copy of the seed harness, which run.py
    makes in round 1 when search.seed_harness is set (`seed`), instead of calling the proposer."""
    record = _record(candidate, "seed.json")
    if record is not None:
        return True, _text(record.get("seed")) if isinstance(record.get("seed"), str) else seed
    if (result or {}).get("seeded") is True or seed:
        return True, seed or None
    return False, None


def scan_round(candidate, memory, incumbent, live, run_dir=None, reevaluate=False, seed=None):
    """One round: its problems, how its harness came about, its evaluations and, once it is over,
    the decision. `seed`: the seed folder this round copies (round 1 of a seeded run), if any.
    `reevaluate`: search.reevaluate_incumbent; unless it is set, the incumbent's earlier
    evaluations are reused, and they are shown in place of new ones while the round runs."""
    key = str(candidate)
    outcome, origin = os.path.join(key, "result.json"), os.path.join(key, "origin.json")
    store = (key, str(run_dir or ""))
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
        recorded_scores = _scores((result or {}).get(f"{role}_scores"))
        if recorded_scores or cells[role]:
            totals[role] = recorded_scores or _summary(cells[role])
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


def paused(run_dir):
    """paused.json, written when run.py paused on request (`search --stop-after N`) and deleted when
    a search starts running rounds again: {after_round, next_round, iterations, at, reason}, or None
    for a run that is not paused (or a file that does not hold such a record)."""
    record = _record(run_dir, "paused.json")
    if record is None:
        return None
    after, following = record.get("after_round"), record.get("next_round")
    if not _count(after) or following != after + 1:
        return None
    return {
        "after_round": after,
        "next_round": following,
        "iterations": _count(record.get("iterations")) or None,
        "at": record.get("at") if isinstance(record.get("at"), str) else None,
        "reason": record.get("reason") if isinstance(record.get("reason"), str) else None,
    }


def lock_holder(run_dir):
    """The process id in <run_dir>/.lock, which a running `run.py search` holds (an flock) and
    writes its pid into; None when there is none. The file stays after the search ends, so the
    pid is only a hint: whether that process still runs a search is for the caller to check."""
    try:
        with open(os.path.join(str(run_dir), LOCK_FILE), "rb") as stream:
            text = stream.read(64).decode("ascii", "replace").strip()
    except (OSError, ValueError, TypeError):
        return None
    return int(text) if text.isdigit() and 0 < int(text) < 2**31 else None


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
        "stop_after": None,
        "lock_pid": lock_holder(run_dir),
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
        found = _outcome(outcome)
        del found["state"]
        entry.update(found, fixed=os.path.isfile(os.path.join(folder, "judge-fixed-proof.md")))
    return entry


def _evaluations(base, keep=None):
    """Every evaluation of a harness folder. `keep(folder, entry)` may add to each row."""
    found = []
    for problem in _folders(base, "problem_"):
        place = os.path.join(base, problem)
        identifier = _problem_id(place)
        for evaluation in sorted(_folders(place, "evaluation_"), key=_evaluation_order):
            folder = os.path.join(place, evaluation)
            try:
                entry = _evaluation(folder, identifier)
                if keep is not None:
                    keep(folder, entry)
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
        "cost_usd": total(rows, "cost_usd"),
        "seconds": total(rows, "seconds"),
        "cost_usd_solved": total(solved, "cost_usd"),
        "seconds_solved": total(solved, "seconds"),
        "calls": total(rows, "calls"),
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


def evaluation_detail(folder, judges=None):
    """One evaluation: problem, proof, verdict, every harness run with its trajectory and calls,
    and the judge's reviews. `judges`: the folder of its judge-NNN runs, when the UI may read it."""
    folder = str(folder)
    detail = {
        "dir": folder,
        "evaluation": _record(folder, "evaluation.json"),
        "result": _record(folder, "result.json"),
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
        log, truncated, size = read_text(os.path.join(base, "harness.log"), 200_000)
        # A run that was stopped or cancelled runs again on resume. It is reported as interrupted,
        # without the error recorded for it: it is not a failure.
        halted = stopped(result)
        students = []
        for student in launch.get("students") if isinstance(launch.get("students"), list) else []:
            if isinstance(student, dict):
                students.append(
                    {key: _text(student.get(key)) for key in ("model", "backend", "effort")}
                )
        detail["solvers"].append(
            {
                "name": name,
                "dir": base,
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
                "log": log,
                "log_truncated": truncated,
                "log_bytes": size,
                "log_path": os.path.join(base, "harness.log"),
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
