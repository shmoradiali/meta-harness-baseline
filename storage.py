"""Plain filesystem memory: immutable source bundles, append-only evaluations, and an index."""

import hashlib
import os
import re
from pathlib import Path
from urllib.parse import quote

import resources
from runtime import (
    ROOT,
    STATE_FILE,
    UNFINISHED,
    bundle_hashes,
    empty_tokens,
    read_json,
    source_hashes,
    tokens_block,
    usage_tokens,
    write_json,
)

HARNESS = re.compile(r"harness([1-9][0-9]*)")
TOKEN_COLUMNS = ("fresh_input", "cached_input", "cache_write", "output", "reasoning")
# A round decided by an older run.py compared cost in dollars; its reason is shown in these words
# instead (the same wording as the UI's), by the rule it was decided on.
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


def validate_paths(config):
    paths = [Path(config["search"]["run_dir"])]
    paths += [Path(config["storage"][key]) for key in ("memory_dir", "answers_dir")]
    if config["proposer"]["papers_dir"]:
        paths.append(Path(config["proposer"]["papers_dir"]))
    # The proposer may read the problem set, so it must not reach the runner (and its judge).
    if config["benchmark"]["path"]:
        paths.append(Path(config["benchmark"]["path"]))
    for index, path in enumerate(paths):
        if ROOT.is_relative_to(path):
            raise ValueError(
                "Run, storage, paper and problem-set paths cannot contain the runner repository"
            )
        for other in paths[:index]:
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise ValueError(
                    "Run, memory, answers, papers and problem-set paths must be separate and "
                    "non-nested"
                )


def problem_folder(identifier):
    # Preserve ordinary IDs; encode separators, dots, and Windows-invalid characters.
    name = quote(identifier, safe="-_").replace(".", "%2E")
    if len(name) > 100:
        name = name[:60] + "-" + hashlib.sha256(identifier.encode()).hexdigest()[:32]
    return "problem_" + name


def candidate(config, iteration):
    pointer = Path(config["search"]["run_dir"]) / "rounds" / f"{iteration:03d}.json"
    name = read_json(pointer)["harness"]
    if not HARNESS.fullmatch(name):
        raise ValueError(f"Invalid memory reference: {name}")
    return Path(config["storage"]["memory_dir"]) / name


def allocate(config, iteration, run_id):
    run_dir = Path(config["search"]["run_dir"])
    pointer = run_dir / "rounds" / f"{iteration:03d}.json"
    memory = Path(config["storage"]["memory_dir"])
    origin = {"run_id": run_id, "iteration": iteration}
    if pointer.exists():
        directory = candidate(config, iteration)
        if read_json(directory / "origin.json") != origin:
            raise ValueError("Harness origin does not match this run/round")
        return directory
    # Also recover a crash between writing origin.json and writing the round pointer.
    for path in memory.glob("harness*/origin.json"):
        if read_json(path) == origin:
            write_json(pointer, {"harness": path.parent.name})
            return path.parent
    numbers = [int(p.name[7:]) for p in memory.iterdir() if HARNESS.fullmatch(p.name)]
    number = max(numbers, default=0) + 1
    while True:
        directory = memory / f"harness{number}"
        try:
            directory.mkdir()
            break
        except FileExistsError:
            number += 1
    write_json(directory / "origin.json", origin)
    write_json(pointer, {"harness": directory.name})
    return directory


def verify_source(directory):
    expected = read_json(directory / "source.json")["files"]
    if source_hashes(directory / "src") != expected:
        raise ValueError(f"Candidate source or prompts changed since frozen: {directory}")


def reference_hashes(directory):
    return bundle_hashes(directory) if directory.is_dir() else {}


def seed_files(folder):
    """The files a seed harness contributes: harness.py and every .md/.txt file, by relative name.

    Hidden names (.work included) and __pycache__ are skipped; links are refused.
    """
    folder = Path(folder)
    hashes = {}
    for directory, folders, files in os.walk(folder):
        parent = Path(directory)
        for name in folders + files:
            if (parent / name).is_symlink():
                raise ValueError(f"Links are not supported in a seed harness: {parent / name}")
        folders[:] = sorted(n for n in folders if not n.startswith(".") and n != "__pycache__")
        for name in files:
            path = parent / name
            relative = path.relative_to(folder).as_posix()
            if name.startswith(".") or not (
                relative == "harness.py" or path.suffix.lower() in {".md", ".txt"}
            ):
                continue
            hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
    if "harness.py" not in hashes:
        raise ValueError(f"Seed harness folder has no harness.py: {folder}")
    return dict(sorted(hashes.items()))


def answer_files(answers, identifier):
    """Reference files for one problem, relative to answers_dir.

    answers/<id>.<ext> (any extension, e.g. .md, .txt or .tex; a suffix of digits only such as
    the ".5" of "1.5" is not one), answers/<id> (a file without an extension), any file in
    answers/<id>/, or the older answers/problem_<encoded id>/.
    """
    answers = Path(answers)
    if not answers.is_dir():
        return []
    found = []
    for entry in sorted(answers.iterdir()):
        if entry.name.startswith("."):
            continue
        # A digits-only suffix is part of the name, not an extension: answers/1.5 is problem 1.5's.
        extension = entry.suffix and not entry.suffix[1:].isdigit()
        if entry.is_file() and (
            entry.name == identifier or (extension and entry.stem == identifier)
        ):
            found.append(entry.name)
        elif entry.is_dir() and entry.name in {identifier, problem_folder(identifier)}:
            for path in sorted(entry.rglob("*")):
                relative = path.relative_to(answers)
                if path.is_file() and not any(p.startswith(".") for p in relative.parts):
                    found.append(relative.as_posix())
    return found


def harness_number(path):
    match = HARNESS.fullmatch(Path(path).name)
    return int(match.group(1)) if match else 0


def evaluation_order(path):
    # evaluation_harness10_x sorts after evaluation_harness9_x.
    match = re.fullmatch(r"evaluation_harness([0-9]+)_(.*)", Path(path).name)
    return (int(match.group(1)), match.group(2)) if match else (0, Path(path).name)


def scored_evaluation(harness, identifier):
    """A finished evaluation of this harness on this problem, its own challenger round first."""
    folder = Path(harness) / problem_folder(identifier)
    if not folder.is_dir():
        return None
    if (folder / "problem.json").exists() and read_json(folder / "problem.json") != {
        "id": identifier
    }:
        raise ValueError("Problem directory belongs to a different ID")
    own = folder / f"evaluation_{Path(harness).name}_challenger"
    if (own / "result.json").is_file():
        return own
    for evaluation in sorted(folder.glob("evaluation_*"), key=evaluation_order):
        if (evaluation / "result.json").is_file():
            return evaluation
    return None


def load(path):
    """A JSON object from memory, or None: memory may hold hand-edited or older records."""
    try:
        value = read_json(path)
    except (OSError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def unfinished_attempt(evaluation):
    """The newest solver-NNN folder of an evaluation if its episode did not end: it has a state.json
    that says "running" (the process was killed) or "paused" (a pause saved it), and no
    result.json. That attempt is resumed instead of being replaced by a new one. Else None."""
    attempts = sorted(Path(evaluation).glob("solver-*"))
    if not attempts or (attempts[-1] / "result.json").exists():
        return None
    state = load(attempts[-1] / STATE_FILE)
    return attempts[-1] if state and state.get("status") in UNFINISHED else None


def solver_folder(evaluation, record):
    if isinstance(record.get("solver_dir"), str) and record["solver_dir"]:
        return evaluation / record["solver_dir"]
    attempts = sorted(evaluation.glob("solver-*"))
    return attempts[-1] if attempts else None


def calls_per_model(record, solver):
    usage = record.get("usage")
    if isinstance(usage, dict) and usage:
        return {name: u.get("calls", 0) for name, u in usage.items() if isinstance(u, dict)}
    # Older records: count the calls by the model named in each request.
    calls = {}
    for request in sorted(solver.glob("call-*/request.json")) if solver else []:
        model = (load(request) or {}).get("model")
        name = model.get("model") if isinstance(model, dict) else None
        name = name if isinstance(name, str) and name else "unknown"
        calls[name] = calls.get(name, 0) + 1
    return calls


def number(value):
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else 0


def student_profiles(config):
    """{model name: base model profile} of the configured base models: their price_* settings
    weigh the token categories of older records that carry no "tokens" block."""
    return {
        model["model"]: model
        for model in (config.get("target"), config.get("target2"))
        if isinstance(model, dict) and model.get("model")
    }


def figures(record, evaluation, profiles):
    """(tokens block, memory peak MB or None) of an evaluation record. Tokens: from its per-model
    "usage" (runtime.usage_tokens), weighed with the CURRENT `profiles` (a stored "weighted" figure
    is never reused); a record without one weighs its stored "tokens" categories with the first
    profile. Memory: the stored peak, else the solver folder's resources.json (run.py's or
    monitor.py's), else its resources.jsonl samples."""
    usage, stored = record.get("usage"), record.get("tokens")
    if isinstance(usage, dict) and usage:
        tokens = usage_tokens(usage, profiles)
    elif isinstance(stored, dict) and "fresh_input" in stored:
        first = next(iter(profiles.values()), {}) if isinstance(profiles, dict) else {}
        tokens = tokens_block(stored, first)
    else:
        tokens = empty_tokens()
    peak = resources.peak_of({"peak_mb": record.get("memory_peak_mb")})
    if peak is None and evaluation is not None:
        peak = resources.peak_of(resources.episode_summary(solver_folder(Path(evaluation), record)))
    return tokens, peak


def decision_words(decision):
    """A round's decision as the proposer reads it: a reason an older run.py wrote in dollars is
    replaced by the same decision in words."""
    if not isinstance(decision, dict):
        return decision
    reason = str(decision.get("reason") or "")
    if "$" not in reason and "USD" not in reason and "dollar" not in reason.lower():
        return decision
    template = LEGACY_REASONS.get(str(decision.get("rule") or ""))
    words = (
        template.format(winner=decision.get("winner") or "incumbent")
        if template
        else "Decided by an older version of run.py, which compared cost instead of weighted "
        "tokens."
    )
    return {**decision, "reason": words, "legacy": True}


def with_figures(record, evaluation, config):
    """A copy of an evaluation's result.json record with "tokens" and "memory_peak_mb" filled in
    (figures()); nothing is written."""
    if not isinstance(record, dict):
        return record
    tokens, peak = figures(record, evaluation, student_profiles(config))
    return {**record, "tokens": tokens, "memory_peak_mb": peak}


def evaluation_rows(harness, memory, profiles=None):
    def relative(path):
        return path.relative_to(memory).as_posix() if path and path.exists() else None

    rows = []
    for problem in sorted(harness.glob("problem_*")):
        identifier = (load(problem / "problem.json") or {}).get("id", problem.name)
        for evaluation in sorted(problem.glob("evaluation_*"), key=evaluation_order):
            record = load(evaluation / "result.json")
            if record is None:
                continue
            meta = load(evaluation / "evaluation.json") or {}
            solver = solver_folder(evaluation, record)
            tokens, peak = figures(record, evaluation, profiles or {})
            rows.append(
                {
                    "problem": identifier,
                    "evaluation": relative(evaluation),
                    "round": meta.get("comparison"),
                    "role": meta.get("role"),
                    "category": record.get("category"),
                    "score": record.get("score"),
                    "tokens_weighted": tokens["weighted"],
                    "tokens_total": tokens["total"],
                    "tokens": {key: tokens[key] for key in TOKEN_COLUMNS},
                    "seconds": record.get("seconds"),
                    "memory_peak_mb": peak,
                    "calls": calls_per_model(record, solver),
                    "solution": relative(evaluation / "solution.md"),
                    "work": relative(solver / "work") if solver else None,
                    "verdict": relative(evaluation / "verdict.json"),
                    "judge_fixed_proof": relative(evaluation / "judge-fixed-proof.md"),
                    "error": record.get("error"),
                }
            )
    return rows


def describe_harness(folder, memory, run_id, incumbent, profiles=None):
    origin = load(folder / "origin.json") or {}
    result = load(folder / "result.json") or {}
    rows = evaluation_rows(folder, memory, profiles)
    solved = [row for row in rows if row["score"] == 1]
    if (folder / "seed.json").is_file():
        kind = "seeded"
    elif origin:
        kind = "proposed"
    else:
        kind = "external"  # Placed in memory by hand, not by a run.
    return {
        "harness": folder.name,
        "this_run": origin.get("run_id") == run_id,
        "run_id": origin.get("run_id"),
        "round": origin.get("iteration"),
        "origin": kind,
        "incumbent": folder.name == incumbent,
        "status": result.get("status"),
        "decision": decision_words(result.get("decision")),
        "error": result.get("error"),
        "rationale": f"{folder.name}/rationale.md" if (folder / "rationale.md").is_file() else None,
        "source": f"{folder.name}/src" if (folder / "src").is_dir() else None,
        "evaluations": rows,
        "totals": {
            "evaluations": len(rows),
            "solved": len(solved),
            "tokens_weighted": round(sum(number(row["tokens_weighted"]) for row in rows), 1),
            "tokens_total": sum(number(row["tokens_total"]) for row in rows),
            "seconds": sum(number(row["seconds"]) for row in rows),
            "memory_peak_mb_max": max(
                (row["memory_peak_mb"] for row in rows if row["memory_peak_mb"] is not None),
                default=None,
            ),
            "calls": sum(sum(row["calls"].values()) for row in rows),
        },
    }


def newest_first(harness):
    """This run's harnesses first, latest round first; then the rest, highest number first."""
    if harness["this_run"]:
        return (0, -(harness["round"] or 0), 0)
    return (1, 0, -harness_number(harness["harness"]))


def memory_index(config, *, run_id, current, incumbent, problems):
    """What memory holds, for the proposer: per problem, then per harness (newest first).

    Paths are relative to memory_dir; answer paths are relative to answers_dir.
    """
    memory = Path(config["storage"]["memory_dir"])
    answers = Path(config["storage"]["answers_dir"])
    folders = [
        p
        for p in memory.iterdir()
        if HARNESS.fullmatch(p.name) and p.is_dir() and p.name != current
    ]
    profiles = student_profiles(config)
    harnesses = [
        describe_harness(folder, memory, run_id, incumbent, profiles) for folder in folders
    ]
    harnesses.sort(key=newest_first)
    entries = []
    for problem in problems:
        solves = [
            (harness, row)
            for harness in harnesses
            for row in harness["evaluations"]
            if row["problem"] == problem["id"] and row["score"] == 1
        ]
        cheapest = min(
            solves,
            key=lambda pair: (number(pair[1]["tokens_weighted"]), number(pair[1]["seconds"])),
            default=None,
        )
        entries.append(
            {
                "id": problem["id"],
                "answers": answer_files(answers, problem["id"]),
                "solved_by": sorted({h["harness"] for h, _ in solves}, key=harness_number),
                "cheapest_solve": {
                    "harness": cheapest[0]["harness"],
                    "evaluation": cheapest[1]["evaluation"],
                    "tokens_weighted": cheapest[1]["tokens_weighted"],
                    "tokens_total": cheapest[1]["tokens_total"],
                    "seconds": cheapest[1]["seconds"],
                    "memory_peak_mb": cheapest[1]["memory_peak_mb"],
                }
                if cheapest
                else None,
            }
        )
    return {
        "note": "Generated before each proposal. Paths are relative to memory_dir; answer files "
        "are relative to answers_dir. Solved means the judge passed the proof (score 1). "
        "tokens_weighted weighs each token category by the base models' current price_* ratios "
        "(the selection's second criterion; earlier rounds are weighed again with them); "
        "tokens_total is the raw count and tokens the count by category; memory_peak_mb is the "
        "peak resident memory (RAM) of the evaluation's processes (null when not measured); "
        "the cheapest solve is the one with the fewest weighted tokens.",
        "memory_dir": str(memory),
        "answers_dir": str(answers),
        "run_id": run_id,
        "harness": current,
        "incumbent": incumbent,
        "problems": entries,
        "harnesses": harnesses,
    }


def cell(value):
    if value is None or value == "" or value == {} or value == []:
        return "-"
    if isinstance(value, float):
        value = f"{value:.6f}".rstrip("0").rstrip(".")
    elif isinstance(value, dict):
        value = ", ".join(f"{k}: {v}" for k, v in value.items())
    elif isinstance(value, list):
        value = ", ".join(str(v) for v in value)
    return str(value).replace("|", "\\|").replace("\n", " ")


def table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "| " + " | ".join("---" for _ in header) + " |"]
    lines += ["| " + " | ".join(cell(v) for v in row) + " |" for row in rows]
    return lines


def index_markdown(index):
    lines = [
        "# Memory index",
        "",
        (
            f"Generated before the proposal of {index['harness']} (run {index['run_id']}). "
            f"Paths are relative to {index['memory_dir']}; answer files to {index['answers_dir']}. "
            f"Incumbent: {index['incumbent'] or 'none yet'}. Solved = the judge passed the proof."
        ),
        "",
        "## Problems",
        "",
    ]
    lines += table(
        [
            "problem",
            "answers",
            "solved by",
            "cheapest solve",
            "weighted tokens",
            "tokens",
            "seconds",
            "peak RAM MB",
        ],
        [
            [
                p["id"],
                p["answers"],
                p["solved_by"],
                (p["cheapest_solve"] or {}).get("evaluation"),
                (p["cheapest_solve"] or {}).get("tokens_weighted"),
                (p["cheapest_solve"] or {}).get("tokens_total"),
                (p["cheapest_solve"] or {}).get("seconds"),
                (p["cheapest_solve"] or {}).get("memory_peak_mb"),
            ]
            for p in index["problems"]
        ],
    )
    lines += ["", "## Harnesses (newest first; this run first)"]
    for harness in index["harnesses"]:
        if harness["this_run"]:
            where = f"this run, round {harness['round']}"
        elif harness["run_id"]:
            where = f"run {harness['run_id']}, round {harness['round']}"
        else:
            where = "not from a run"
        flags = [where, harness["origin"]] + (["incumbent"] if harness["incumbent"] else [])
        lines += ["", f"### {harness['harness']} ({', '.join(flags)})", ""]
        details = [
            f"Source: {harness['source'] or '-'}.",
            f"Rationale: {harness['rationale'] or '-'}.",
            f"Status: {harness['status'] or 'not finished'}.",
        ]
        if harness["decision"]:
            details.append(f"Selection: {harness['decision'].get('reason')}")
        if harness["error"]:
            details.append(f"Error: {cell(harness['error'])}")
        lines.append(" ".join(details))
        if harness["evaluations"]:
            lines.append("")
            lines += table(
                [
                    "problem",
                    "verdict",
                    "weighted tokens",
                    "tokens",
                    "seconds",
                    "peak RAM MB",
                    "calls",
                    "work folder",
                    "verdict.json",
                    "judge-fixed proof",
                ],
                [
                    [
                        row["problem"],
                        row["category"],
                        row["tokens_weighted"],
                        row["tokens_total"],
                        row["seconds"],
                        row["memory_peak_mb"],
                        row["calls"],
                        row["work"],
                        row["verdict"],
                        row["judge_fixed_proof"],
                    ]
                    for row in harness["evaluations"]
                ],
            )
            totals = harness["totals"]
            lines += [
                "",
                (
                    f"Totals: {totals['evaluations']} evaluations, {totals['solved']} solved, "
                    f"{cell(float(totals['tokens_weighted']))} weighted tokens "
                    f"({totals['tokens_total']} tokens), {cell(float(totals['seconds']))} s, "
                    f"{totals['calls']} calls, "
                    + (
                        f"peak RAM {cell(totals['memory_peak_mb_max'])} MB."
                        if totals["memory_peak_mb_max"] is not None
                        else "peak RAM not measured."
                    )
                ),
            ]
    return "\n".join(lines) + "\n"
