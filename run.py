"""Run the YAML-configured TCS meta-harness workflow."""

from __future__ import annotations

import argparse
import ast
import csv
import json
import math
import os
import random
import shlex
import shutil
import subprocess
import sys
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event

import yaml

import research
import storage
from judge import critic
from research import digest
from runtime import (
    ROOT,
    Access,
    InfrastructureError,
    bundle_hashes,
    check_claude_target,
    claude_call,
    codex_call,
    read_json,
    run_harness,
    sandbox_available,
    source_hashes,
    write_json,
)

EFFORTS = ("low", "medium", "high", "xhigh", "max")
SUMMARIES = ("auto", "concise", "detailed", "none")
DEFAULT_MODELS = {"codex": "gpt-6.1-sol", "claude": "claude-opus-5-5"}
PRICES = ("price_input", "price_cached_input", "price_cache_write", "price_output")
# USD per million tokens (input, cached input, cache write, output) of the default models.
# Placeholders: the real prices of gpt-6.1-sol and claude-opus-5-5 are not set yet.
DEFAULT_PRICES = {"codex": (10.0, 1.0, 12.5, 50.0), "claude": (10.0, 0.25, 12.5, 50.0)}
PROBLEM_SUFFIXES = {".md", ".txt", ".tex"}
# The runner code in a run's identity; --resume refuses a change (--accept-runner-changes
# accepts one). The proposer's code and prompts (SOFT_SOURCES) may change between rounds.
SOURCES = ("run.py", "runtime.py", "storage.py")
SOFT_SOURCES = ("research.py", "prompts/proposer.md", "prompts/research.md")
SOFT_SEARCH_KEYS = ("iterations", "evaluation_workers")
LOCK_FILE = ".lock"  # <run_dir>/.lock: held by the search running there
# identity key -> (part name, the words its differences are listed under)
IDENTITY_PARTS = {
    "config": ("config", "settings"),
    "benchmark_sha256": ("benchmark", "problem set"),
    "judge_sha256": ("judge", "judge"),
    "seed_sha256": ("seed", "seed harness"),
    "source_sha256": ("source", "runner code"),
}
PART_NAMES = tuple(part for part, _ in IDENTITY_PARTS.values())
PART_LABELS = dict(IDENTITY_PARTS.values())
MISSING = object()
STUDENT = {
    "backend",
    "command",
    "model",
    "effort",
    "reasoning_summary",
    "timeout_seconds",
    "windows_sandbox",
    "tools",
    "shell",
    "web_search",
    "compact_tokens",
    *PRICES,
}
SECTIONS = {
    "benchmark": {"path", "id_column", "problem_column", "batch_size", "seed"},
    "search": {
        "iterations",
        "run_dir",
        "evaluation_workers",
        "seed_harness",
        "reevaluate_incumbent",
        "cost_scope",
        "cost_margin",
        "time_margin",
        "sandbox",
    },
    "storage": {"memory_dir", "answers_dir"},
    "proposer": {
        "backend",
        "command",
        "model",
        "effort",
        "reasoning_summary",
        "timeout_seconds",
        "windows_sandbox",
        "papers_dir",
        "web_search",
        "network",
        "ultracode",
    },
    "target": STUDENT,
    "target2": STUDENT,
    "limits": {"max_calls", "problem_timeout_seconds", "max_parallel_calls"},
    "judge": {"command", "model", "effort", "reasoning_summary", "timeout_seconds", "web_search"},
}


def number(value, name, *, integer=False, minimum=0, below=None):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < minimum
        or (integer and not isinstance(value, int))
        or (below is not None and value >= below)
    ):
        bound = f">= {minimum}" + (f" and < {below}" if below is not None else "")
        raise ValueError(f"{name} must be a finite {'integer' if integer else 'number'} {bound}")


def flag(value, name):
    if not isinstance(value, bool):
        raise TypeError(f"{name} must be true or false")


def choice(value, name, options):
    if not isinstance(value, str) or value not in options:
        raise ValueError(f"{name} must be one of: {', '.join(options)}")


def check_model(role, model, resolve):
    """Fill in the defaults of one model section and validate it."""
    student = role in ("target", "target2")
    if student or role == "proposer":
        model.setdefault("backend", "claude" if role == "target2" else "codex")
        choice(model["backend"], f"{role}.backend", ("codex", "claude"))
    backend = model.get("backend", "codex")
    model.setdefault("model", DEFAULT_MODELS[backend])
    model.setdefault("effort", "max")
    for key in ("model", "effort"):
        if not isinstance(model[key], str) or not model[key].strip():
            raise ValueError(f"Set {role}.{key}")
    if model["effort"] not in EFFORTS:
        # Codex's ultra adds automatic delegation on top of max; tcs-prover leaves it out too.
        raise ValueError(f"{role}.effort must be one of: {', '.join(EFFORTS)}")
    model.setdefault("command", [backend])
    command = model["command"]
    if (
        not isinstance(command, list)
        or not command
        or any(not isinstance(part, str) or not part for part in command)
    ):
        raise ValueError(f"{role}.command must be a nonempty argument array")
    if "/" in command[0] or "\\" in command[0]:
        command[0] = resolve(command[0], f"{role}.command")
    model.setdefault("timeout_seconds", 3600 if role == "judge" else 0)
    number(model["timeout_seconds"], f"{role}.timeout_seconds")
    model.setdefault("reasoning_summary", "auto")
    choice(
        model["reasoning_summary"],
        f"{role}.reasoning_summary",
        SUMMARIES if backend == "codex" else ("auto", "none"),
    )
    model.setdefault("web_search", "live")
    choice(model["web_search"], f"{role}.web_search", ("disabled", "live"))
    if backend == "claude":
        for key in ("windows_sandbox", "compact_tokens"):
            if key in model:
                raise ValueError(f"{role}.{key} applies only to the Codex backend")
        if role == "proposer":
            # The Claude proposer always has a shell (inside Claude Code's Bash sandbox).
            model.setdefault("ultracode", False)
            flag(model["ultracode"], f"{role}.ultracode")
        else:
            model.setdefault("shell", False)
            flag(model["shell"], f"{role}.shell")
    else:
        if "shell" in model:
            raise ValueError(f"{role}.shell applies only to the Claude backend")
        if "ultracode" in model:
            raise ValueError(
                f"{role}.ultracode needs {role}.backend: claude "
                "(backend defaults to codex when omitted)"
            )
        if role != "judge":
            model.setdefault("windows_sandbox", "unelevated")
            choice(model["windows_sandbox"], f"{role}.windows_sandbox", ("unelevated", "elevated"))
    if student:
        model.setdefault("tools", True)
        flag(model["tools"], f"{role}.tools")
        if backend == "codex":
            model.setdefault("compact_tokens", 150000)
            number(model["compact_tokens"], f"{role}.compact_tokens", integer=True)
        for key, default in zip(PRICES, DEFAULT_PRICES[backend], strict=True):
            model.setdefault(key, default)
            number(model[key], f"{role}.{key}")


def load_config(path):
    path = path.resolve()
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise TypeError("Workflow YAML must be a mapping")
    # This is intentionally not a general workflow engine.
    if config.pop("workflow", None) != ["sample", "propose", "evaluate", "select"]:
        raise ValueError("workflow must be [sample, propose, evaluate, select], in that order")
    if config.get("limits") is None:
        config["limits"] = {}
    if config.get("target2") is None:
        config["target2"] = {"model": ""}
    if set(config) != set(SECTIONS):
        raise ValueError(
            f"Expected configuration sections: {', '.join(SECTIONS)} (target2 and limits optional)"
        )
    for section, keys in SECTIONS.items():
        if not isinstance(config[section], dict):
            raise TypeError(f"[{section}] must be a mapping")
        unknown = set(config[section]) - keys
        if unknown:
            raise ValueError(
                f"Unknown setting in [{section}]: {', '.join(sorted(map(str, unknown)))}"
            )

    def resolve(value, name):
        if not isinstance(value, str):
            raise TypeError(f"{name} must be a path")
        return str((path.parent / value).resolve()) if value.strip() else ""

    for section, key in (
        ("search", "run_dir"),
        ("storage", "memory_dir"),
        ("storage", "answers_dir"),
    ):
        config[section][key] = resolve(config[section].get(key, ""), f"{section}.{key}")
        if not config[section][key]:
            raise ValueError(f"Set {section}.{key}")
    benchmark, search, proposer = config["benchmark"], config["search"], config["proposer"]
    # Checked by preflight, so that a template with no problem set still loads.
    benchmark["path"] = resolve(benchmark.get("path", ""), "benchmark.path")
    search["seed_harness"] = resolve(search.get("seed_harness", ""), "search.seed_harness")
    proposer["papers_dir"] = resolve(proposer.get("papers_dir", ""), "proposer.papers_dir")
    if config["target2"].get("model") == "":
        config["target2"] = None
    for role in ("proposer", "target", "target2", "judge"):
        if config[role] is not None:
            check_model(role, config[role], resolve)
    if config["target2"] and config["target2"]["model"] == config["target"]["model"]:
        raise ValueError(
            "target2.model must differ from target.model: llm(prompt, model=...) picks a student "
            "by its model name"
        )
    proposer.setdefault("network", True)
    flag(proposer["network"], "proposer.network")
    number(search.get("iterations"), "search.iterations", integer=True, minimum=1)
    search.setdefault("evaluation_workers", 1)
    number(search["evaluation_workers"], "search.evaluation_workers", integer=True, minimum=1)
    search.setdefault("reevaluate_incumbent", False)
    flag(search["reevaluate_incumbent"], "search.reevaluate_incumbent")
    search.setdefault("cost_scope", "solved")
    choice(search["cost_scope"], "search.cost_scope", ("solved", "all"))
    for key in ("cost_margin", "time_margin"):
        search.setdefault(key, 0.1)
        number(search[key], f"search.{key}", below=1)
    search.setdefault("sandbox", True)
    flag(search["sandbox"], "search.sandbox")
    for key, default, integer, minimum in (
        ("max_calls", 0, True, 0),
        ("problem_timeout_seconds", 0, False, 0),
        ("max_parallel_calls", 2, True, 1),
    ):
        config["limits"].setdefault(key, default)
        number(config["limits"][key], f"limits.{key}", integer=integer, minimum=minimum)
    for key, default in (("id_column", "id"), ("problem_column", "problem_statement")):
        benchmark.setdefault(key, default)
        if not isinstance(benchmark[key], str) or not benchmark[key]:
            raise ValueError(f"benchmark.{key} must be a column name")
    benchmark.setdefault("batch_size", 0)
    number(benchmark["batch_size"], "benchmark.batch_size", integer=True)
    benchmark.setdefault("seed", 42)
    number(benchmark["seed"], "benchmark.seed", integer=True)
    storage.validate_paths(config)
    return config


def problem_id(name):
    """The problem id a file name in a problem folder stands for, or None if it is not a problem
    file: a name without any "." (the whole name) or a .md/.txt/.tex file (its stem; the suffix in
    any case). Names starting with "." or "_" and READMEs (any case, any extension) are not, nor
    editor and system leftovers: names ending in "~", starting with "#" or holding a control
    character (macOS's "Icon\\r")."""
    if (
        name.startswith((".", "_", "#"))
        or name.endswith("~")
        or any(ord(character) < 32 or ord(character) == 127 for character in name)
        or name.lower() == "readme"
        or name.lower().startswith("readme.")
    ):
        return None
    if "." not in name:
        return name
    path = Path(name)
    return path.stem if path.suffix.lower() in PROBLEM_SUFFIXES else None


def problem_files(folder):
    """A problem folder's files by id: .md/.txt/.tex files and files without an extension.

    Not READMEs, hidden or _ names, other extensions or subfolders; links are refused.
    """
    files, folded = {}, set()
    for path in sorted(Path(folder).iterdir()):
        identifier = problem_id(path.name)
        if identifier is None:
            continue
        if path.is_symlink():
            raise ValueError(f"Links are not supported in the problem folder: {path}")
        if not path.is_file():
            continue
        if identifier in files:
            raise ValueError(
                f"Two problem files have the id {identifier!r}: {files[identifier].name} and "
                f"{path.name}"
            )
        if identifier.casefold() in folded:
            # The words load_problems uses for the same clash in a CSV or JSONL set.
            raise ValueError(f"Problem IDs collide on a case-insensitive filesystem: {identifier}")
        files[identifier] = path
        folded.add(identifier.casefold())
    return dict(sorted(files.items()))


def read_problem(file):
    """A problem file's statement: UTF-8 text (a byte-order mark is dropped)."""
    try:
        text = file.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError as error:
        raise ValueError(
            f"Problem file is not UTF-8 text: {file.name} (byte {error.start}); a problem file "
            "must hold the statement as plain text (Markdown or LaTeX)"
        ) from None
    if "\x00" in text:
        raise ValueError(
            f"Problem file is not text (it contains NUL bytes): {file.name}; a problem file must "
            "hold the statement as plain text (Markdown or LaTeX)"
        )
    return text


def load_problems(config):
    if not config["path"]:
        raise ValueError("Set benchmark.path in your workflow YAML before running")
    path = Path(config["path"])
    folder = path.is_dir()
    if folder:
        rows = [
            {
                "id": identifier,
                "problem_statement": read_problem(file),
                "file": file,
            }
            for identifier, file in problem_files(path).items()
        ]
        columns = ("id", "problem_statement")
    elif not path.exists():
        raise ValueError(f"Problem set not found: {path}")
    elif path.suffix.lower() in (".csv", ".jsonl"):
        with path.open(encoding="utf-8-sig", newline="") as stream:
            if path.suffix.lower() == ".csv":
                rows = list(csv.DictReader(stream))
            else:
                rows = [json.loads(line) for line in stream if line.strip()]
        columns = (config["id_column"], config["problem_column"])
    else:
        raise ValueError("benchmark.path must be a folder of problem files, or a CSV or JSONL file")
    problems, seen, folders = [], set(), set()
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError("Each benchmark row must be an object")
        identifier, statement = row.get(columns[0]), row.get(columns[1])
        if (
            isinstance(identifier, bool)
            or not isinstance(identifier, (str, int))
            or not str(identifier).strip()
            or str(identifier) in seen
        ):
            raise ValueError(f"Missing or duplicate problem ID: {identifier}")
        if not isinstance(statement, str) or not statement.strip():
            where = f" ({row['file'].name})" if folder else ""
            raise ValueError(f"Empty problem statement: {identifier}{where}")
        name = storage.problem_folder(str(identifier)).casefold()
        if name in folders:
            raise ValueError(f"Problem IDs collide on a case-insensitive filesystem: {identifier}")
        folders.add(name)
        seen.add(str(identifier))
        problem = {"id": str(identifier), "problem_statement": statement}
        if folder:
            problem["source"] = row["file"].name
        problems.append(problem)
    if not problems:
        raise ValueError(
            f"No problems found in {path}"
            + (
                ": add one file per problem (.md, .txt, .tex or no extension; the file name "
                "without its extension is the id)"
                if folder
                else ""
            )
        )
    if config["batch_size"] > len(problems):
        raise ValueError("benchmark.batch_size exceeds the number of benchmark problems")
    return problems


def sample_batch(problems, config, iteration):
    if not config["batch_size"]:
        # The whole set, the same list in id order, every round.
        return sorted(problems, key=lambda problem: problem["id"])
    # A separate deterministic draw per round; overlap across rounds is allowed.
    return random.Random(f"{config['seed']}:{iteration}").sample(problems, config["batch_size"])


def benchmark_hash(path):
    path = Path(path)
    if path.is_dir():
        return {file.name: digest(file) for file in problem_files(path).values()}
    return digest(path)


def describe_batches(config):
    size = config["benchmark"]["batch_size"]
    return "whole set each round" if not size else f"a fresh random sample of {size} each round"


def students(config):
    """The harness's models, default first: llm(prompt), then llm(prompt, model=target2)."""
    return [config["target"]] + ([config["target2"]] if config.get("target2") else [])


def student_settings(model):
    backend, tools = model.get("backend", "codex"), model.get("tools", True)
    return {
        "name": model["model"],
        "backend": backend,
        "effort": model["effort"],
        "efforts": list(EFFORTS),
        "tools": tools,
        # Codex students get the shell with their tools; Claude students only when shell is set.
        "shell": tools and (backend == "codex" or model.get("shell", False)),
        "web_search": model.get("web_search", "live"),
        "timeout_seconds": model.get("timeout_seconds", 0),
        "prices": {key.removeprefix("price_"): model.get(key) for key in PRICES},
    }


def check_commands(config, roles):
    for role in roles:
        model = config.get(role)
        if not model:
            continue
        if model.get("backend") == "claude":
            check_claude_target(model, role)
        if not shutil.which(model["command"][0]):
            raise ValueError(f"Executable not found for {role}: {model['command'][0]}")
    if config["search"]["sandbox"] and os.name != "nt" and not sandbox_available():
        raise ValueError(
            "search.sandbox needs the codex command on PATH (it provides `codex sandbox` and the "
            "permission profiles); install Codex or set search.sandbox: false"
        )


def seed_folder(path):
    path = Path(path)
    if path.is_dir() and (path / "harness.py").is_file():
        return path
    if path.is_file() and path.name == "harness.py":
        return path.parent
    raise ValueError(
        f"search.seed_harness must be a folder containing harness.py, or a harness.py file: {path}"
    )


def check_seed(path):
    """The seed's files and hashes, after the checks its round-1 copy has to pass."""
    folder = seed_folder(path)
    files = storage.seed_files(folder)
    for name in files:
        (folder / name).read_text(encoding="utf-8")
    validate_candidate(folder / "harness.py")
    return files


def exposed_folders(config):
    """Private folders under /tmp, which macOS lets every sandboxed process read and write."""
    shared = {Path("/tmp").resolve(), Path("/private/tmp")}
    return [
        folder
        for folder in hidden_folders(config)
        if any(folder.resolve().is_relative_to(root) for root in shared)
    ]


def preflight(config, *, judge=True):
    """No model calls. judge=False checks only what `solve` needs."""
    if judge and not config["benchmark"]["path"]:
        raise ValueError("Set benchmark.path in your workflow YAML before running")
    check_commands(
        config, ("proposer", "target", "target2", "judge") if judge else ("target", "target2")
    )
    if config["search"]["sandbox"]:
        for folder in exposed_folders(config):
            print(
                f"Warning: {folder} is under /tmp, where sandboxed harnesses can read and write "
                "it; keep the run, memory, answers, problems and papers under your home folder.",
                file=sys.stderr,
            )
    if judge:
        if config["search"]["seed_harness"]:
            check_seed(config["search"]["seed_harness"])
        load_problems(config["benchmark"])
        papers = Path(config["proposer"]["papers_dir"] or ".")
        if papers.exists() and not papers.is_dir():
            raise ValueError(f"proposer.papers_dir is not a folder: {papers}")


def fresh_attempt(parent, prefix):
    number = 1
    while (parent / f"{prefix}-{number:03d}").exists():
        number += 1
    directory = parent / f"{prefix}-{number:03d}"
    directory.mkdir(parents=True)
    return directory


def validate_candidate(source, *, bundle=False):
    if bundle:
        for name in source_hashes(source.parent):
            if name != "harness.py" and Path(name).suffix.lower() not in {".md", ".txt"}:
                raise ValueError("src must contain only harness.py and UTF-8 .md/.txt prompt files")
            (source.parent / name).read_text(encoding="utf-8")
    tree = ast.parse(source.read_text(encoding="utf-8"))
    solve = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "solve"), None
    )
    if (
        solve is None
        or len(solve.args.posonlyargs) + len(solve.args.args) != 2
        or solve.args.vararg
        or solve.args.kwarg
        or solve.args.kwonlyargs
    ):
        raise ValueError(
            "Candidate must define synchronous solve(problem, llm) with exactly two arguments"
        )


def judge_proof(settings, statement, proof, directory, *, sandbox=True, cancel_event=None):
    """One critic review in a new directory/judge-NNN; a failure leaves the proof unscored."""
    if cancel_event is not None and cancel_event.is_set():
        raise InfrastructureError("Evaluation cancelled")
    attempt = fresh_attempt(directory, "judge")
    try:
        review = critic.review(
            statement, proof, attempt, settings, sandbox=sandbox, cancel_event=cancel_event
        )
    except (OSError, ValueError, KeyError, InfrastructureError) as error:
        if not (attempt / "error.json").exists():
            write_json(attempt / "error.json", {"type": type(error).__name__, "error": str(error)})
        raise InfrastructureError(
            f"Judge failed; resume to retry. See {attempt}: {error}"
        ) from error
    return {**review, "judge_dir": str(attempt)}


def evaluate_problem(source, problem, config, directory, *, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        raise InfrastructureError("Evaluation cancelled")
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / "result.json").exists():
        return read_json(directory / "result.json")
    statement = problem["problem_statement"]
    (directory / "problem.md").write_text(statement, encoding="utf-8")
    run_dir = Path(config["search"]["run_dir"])
    sandbox = config["search"]["sandbox"]
    if (directory / "solver.json").exists():
        solver = read_json(directory / "solver.json")
    else:
        attempt = fresh_attempt(directory, "solver")
        solver = run_harness(
            source,
            statement,
            students(config),
            config["limits"],
            attempt,
            sandbox_root=run_dir / "sandbox",
            sandbox=sandbox,
            cancel_event=cancel_event,
            deny_read=hidden_folders(config),
        )
        if solver["status"] == "infrastructure_error":
            raise InfrastructureError(f"Target failed; resume to retry. {solver.get('error')}")
        # Checkpoint: a judge failure is retried on resume without solving again.
        solver = {**solver, "solver_dir": attempt.name}
        write_json(directory / "solver.json", solver)
    result = {"id": problem["id"]}
    usage = {
        "calls": solver.get("calls", 0),
        "seconds": solver.get("seconds", 0),
        "cost_usd": solver.get("cost_usd", 0),
        "usage": solver.get("usage", {}),
        "solver_dir": solver["solver_dir"],
    }
    if solver["status"] == "ok":
        proof = (directory / solver["solver_dir"] / "proof.md").read_text(encoding="utf-8")
        (directory / "solution.md").write_text(proof, encoding="utf-8")
        # The judge's records stay in the run folder, which the proposer cannot read.
        review = judge_proof(
            config["judge"],
            statement,
            proof,
            run_dir / "judge" / Path(*directory.parts[-3:]),
            sandbox=sandbox,
            cancel_event=cancel_event,
        )
        result |= {"score": review["score"], "category": review["category"], **usage}
        result["judge_dir"] = review.get("judge_dir")
        # Only the judge's feedback goes to memory, for the proposer to learn from.
        write_json(
            directory / "verdict.json",
            {key: review.get(key) for key in ("score", "category", "verdict", "edits", "bugs")},
        )
        if review.get("edits") == "applied" and review.get("solution"):
            (directory / "judge-fixed-proof.md").write_text(review["solution"], encoding="utf-8")
    else:
        result |= {"score": 0, "category": "HARNESS_FAILURE", **usage, "error": solver.get("error")}
    write_json(directory / "result.json", result)
    return result


def summarize(records):
    solved = [r for r in records if r["score"] == 1]

    def total(rows, key):
        return sum(r.get(key) or 0 for r in rows)

    def count(category):
        return sum(r.get("category") == category for r in records)

    calls = total(records, "calls")
    return {
        "problems": len(records),
        "solved": len(solved),
        "pass": count("PASS"),
        "pass_with_fix": count("PASS_WITH_FIX"),
        "reject": count("REJECT"),
        "harness_failures": count("HARNESS_FAILURE"),
        "mean_score": len(solved) / len(records),
        "cost_usd": total(records, "cost_usd"),
        "seconds": total(records, "seconds"),
        "cost_usd_solved": total(solved, "cost_usd"),
        "seconds_solved": total(solved, "seconds"),
        "calls": calls,
        "mean_calls": calls / len(records),
    }


def evaluate_round(sources, batch, config, directory, *, incumbent_reuse=None):
    """One bounded pool for all (harness, problem) pairs, with separate artifacts.

    Returns (scores per role, {role: {problem id: evaluation folder}}). The incumbent's earlier
    evaluation of a problem is reused unless search.reevaluate_incumbent is set.
    """
    if incumbent_reuse is None:
        incumbent_reuse = not config["search"]["reevaluate_incumbent"]
    expected = {
        role: read_json(source.parent.parent / "source.json")["files"]
        for role, source in sources.items()
    }
    if any(source_hashes(source.parent) != expected[role] for role, source in sources.items()):
        raise ValueError("Candidate source changed since it was frozen")
    results = {role: [None] * len(batch) for role in sources}
    folders = {role: {} for role in sources}
    jobs = []
    for role, source in sources.items():
        harness = source.parent.parent
        for index, problem in enumerate(batch):
            if role == "incumbent" and incumbent_reuse:
                previous = storage.scored_evaluation(harness, problem["id"])
                if previous is not None:
                    print(
                        f"  incumbent problem {index + 1}/{len(batch)}: {problem['id']} "
                        f"(reusing {previous.name})",
                        flush=True,
                    )
                    results[role][index] = read_json(previous / "result.json")
                    folders[role][problem["id"]] = previous
                    continue
            # A new record for every comparison, even when this problem was seen before.
            episode = (
                harness
                / storage.problem_folder(problem["id"])
                / f"evaluation_{directory.name}_{role}"
            )
            folders[role][problem["id"]] = episode
            jobs.append((role, index, problem, episode))

    def evaluate(job, cancel_event=None):
        role, index, problem, episode = job
        print(f"  {role} problem {index + 1}/{len(batch)}: {problem['id']}", flush=True)
        identity = episode.parent / "problem.json"
        if identity.exists() and read_json(identity) != {"id": problem["id"]}:
            raise ValueError("Problem directory belongs to a different ID")
        write_json(identity, {"id": problem["id"]})
        write_json(
            episode / "evaluation.json",
            {
                "harness": sources[role].parent.parent.name,
                "comparison": directory.name,
                "role": role,
                "problem_id": problem["id"],
            },
        )
        return evaluate_problem(
            sources[role],
            problem,
            config,
            episode,
            cancel_event=cancel_event,
        )

    workers = config["search"]["evaluation_workers"]
    if workers == 1 or len(jobs) <= 1:
        for job in jobs:
            results[job[0]][job[1]] = evaluate(job)
    else:
        # A failed evaluation stops new ones from starting, but the ones in flight (hours of paid
        # work) finish and are saved; then the first error is raised, and --resume redoes only
        # the failed ones. An interrupt (or any non-Exception) cancels everything at once.
        cancel = Event()
        pool = ThreadPoolExecutor(max_workers=min(workers, len(jobs)))
        pending, remaining, failures = {}, iter(jobs), []
        try:
            while True:
                # Submit only available slots: a failure must not start a queued backlog.
                while not failures and len(pending) < workers:
                    job = next(remaining, None)
                    if job is None:
                        break
                    pending[pool.submit(evaluate, job, cancel)] = job
                if not pending:
                    break
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    role, index, problem, _ = pending.pop(future)
                    try:
                        results[role][index] = future.result()
                    except Exception as error:  # noqa: BLE001 -- raised below, after the rest.
                        failures.append(error)
                        try:
                            print(
                                f"  {role} problem {problem['id']} failed: {error}"
                                + (
                                    f"; waiting for {len(pending)} running evaluation(s) to finish"
                                    if pending
                                    else ""
                                ),
                                file=sys.stderr,
                                flush=True,
                            )
                        except (OSError, ValueError):
                            pass  # A closed log must not turn the drain into a cancel.
            if failures:
                raise failures[0]
        except BaseException:
            cancel.set()
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
    if any(source_hashes(source.parent) != expected[role] for role, source in sources.items()):
        raise ValueError("Candidate source changed during evaluation")
    return {role: summarize(records) for role, records in results.items()}, folders


def money(value):
    return "$" + f"{value:.6f}".rstrip("0").rstrip(".")


def duration(value):
    return f"{value:.1f} s"


def percent(value):
    return f"{value * 100:g}%"


def select(challenger, incumbent, *, cost_scope="solved", cost_margin=0.1, time_margin=0.1):
    """Who holds the round: more solved problems, then lower cost, then lower time. Pure.

    Cost and time count only beyond their margins, and only when both solved the same number of
    problems, more than zero. cost_scope 'solved' compares each harness's cost and time on the
    problems it solved; 'all' on every problem. Anything else keeps the incumbent.
    """
    total = challenger["problems"]
    if incumbent is None:
        return {
            "winner": "challenger",
            "rule": "first",
            "reason": f"First valid harness of the run (solved {challenger['solved']} of {total} "
            "problems); it becomes the incumbent.",
        }
    solved, held = challenger["solved"], incumbent["solved"]
    if solved != held:
        winner = "challenger" if solved > held else "incumbent"
        return {
            "winner": winner,
            "rule": "solved",
            "reason": f"The challenger solved {solved} of {total} problems and the incumbent "
            f"{held}; the {winner} solved more"
            + (", so it wins." if winner == "challenger" else ", so it stays."),
        }
    if not solved:
        return {
            "winner": "incumbent",
            "rule": "tie",
            "reason": f"Neither harness solved any of the {total} problems; a harness that solves "
            "nothing cannot win on cost or time, so the incumbent stays.",
        }
    if cost_scope == "solved":
        suffix, scope = "_solved", "on the problems each solved"
    else:
        suffix, scope = "", "on all problems"
    both = f"Both solved {solved} of {total} problems"
    measures = []
    for key, margin, label, show in (
        ("cost_usd", cost_margin, "cost", money),
        ("seconds", time_margin, "time", duration),
    ):
        new, old = challenger[key + suffix], incumbent[key + suffix]
        compared = (
            f"the challenger's {label} was {show(new)} and the incumbent's {show(old)} {scope}"
        )
        if new < old * (1 - margin):
            return {
                "winner": "challenger",
                "rule": label,
                "reason": f"{both}; {compared}, more than {percent(margin)} lower, so the "
                "challenger wins.",
            }
        if old < new * (1 - margin):
            return {
                "winner": "incumbent",
                "rule": label,
                "reason": f"{both}; {compared}, more than {percent(margin)} higher, so the "
                "incumbent stays.",
            }
        measures.append(f"{label} {show(new)} against {show(old)}")
    return {
        "winner": "incumbent",
        "rule": "tie",
        "reason": f"{both}; the challenger's {' and '.join(measures)} {scope} are within the "
        f"{percent(cost_margin)} cost and {percent(time_margin)} time margins, so the incumbent "
        "stays.",
    }


def selection_text(config):
    search = config["search"]
    scope = "the problems each solved" if search["cost_scope"] == "solved" else "all problems"
    return (
        f"Each round evaluates the challenger on the problem set ({describe_batches(config)}); "
        + (
            "the incumbent is evaluated again on the same problems. "
            if search["reevaluate_incumbent"]
            else "the incumbent's earlier evaluations of the same problems are reused. "
        )
        + "The challenger replaces the incumbent if it solves more problems (judge pass, with or "
        f"without fixes); with equally many solved (more than zero), if its cost on {scope} is "
        f"more than {percent(search['cost_margin'])} lower; with cost within that margin, if its "
        f"time is more than {percent(search['time_margin'])} lower. Otherwise the incumbent "
        "stays. See rounds.json; no held-out evaluation."
    )


def export_incumbent(run_dir, config):
    candidates = [
        storage.candidate(config, int(p.stem)) for p in sorted((run_dir / "rounds").glob("*.json"))
    ]
    rounds = [read_json(p / "result.json") for p in candidates if (p / "result.json").exists()]
    rounds.sort(key=lambda r: r["iteration"])
    write_json(run_dir / "rounds.json", rounds)
    if not rounds or rounds[-1]["winner"] is None:
        return
    winner = rounds[-1]["winner"]
    candidate = storage.candidate(config, winner)
    source = candidate / "src" / "harness.py"
    source_hash = read_json(candidate / "source.json")["files"]
    if source_hashes(source.parent) != source_hash:
        raise ValueError("Selected candidate changed since evaluation")
    destination = run_dir / "best"
    manifest = destination / "manifest.json"
    if (
        manifest.exists()
        and read_json(manifest).get("selected_after_round") == rounds[-1]["iteration"]
    ):
        actual = source_hashes(destination)
        actual.pop("manifest.json", None)
        if actual != source_hash:
            raise ValueError("Exported harness or prompts changed")
        return
    # Replace the complete bundle, so prompts from a previous winner cannot linger.
    if destination.exists():
        archive = fresh_attempt(run_dir / "exports", "previous")
        destination.rename(archive / "best")
    shutil.copytree(
        source.parent,
        destination,
        ignore=lambda directory, names: (
            [n for n in names if n in {".work", "__pycache__"}]
            if Path(directory) == source.parent
            else [n for n in names if n == "__pycache__"]
        ),
    )
    write_json(
        destination / "manifest.json",
        {
            "iteration": winner,
            "harness": candidate.name,
            "files": source_hash,
            "selected_after_round": rounds[-1]["iteration"],
            "target": config["target"],
            "target2": config.get("target2"),
            "limits": config["limits"],
            "selection": selection_text(config),
        },
    )


def research_report(run_dir, workspace, attempt=None, status=None):
    # Reporting failures should not hide the model failure we are trying to diagnose.
    try:
        if attempt:
            research.finish(attempt, workspace, status)
        research.report(run_dir, workspace)
    except (OSError, ValueError, KeyError) as error:
        print(f"Warning: research report incomplete: {error}", file=sys.stderr, flush=True)


def hidden_folders(config):
    """What a harness and its students must not read (runtime adds the runner and the sandbox)."""
    folders = [config["storage"]["memory_dir"], config["storage"]["answers_dir"]]
    folders += [config["benchmark"]["path"], config["proposer"]["papers_dir"]]
    return [Path(folder) for folder in folders if folder] + [Path(config["search"]["run_dir"])]


def proposer_access(config):
    """The proposer's sandbox: memory, answers and the problem set to read; papers to write.

    Neither the judge's folder nor the run's judge records are readable. Without the OS sandbox,
    Codex's own sandbox still gets the papers folder as a writable root and the network setting.
    A Claude proposer gets the same Access, with proposer_hidden() as its no-access list: memory,
    answers and the problems become read-only folders, papers the only writable one.
    """
    papers = config["proposer"]["papers_dir"]
    return Access(
        read=(
            config["storage"]["memory_dir"],
            config["storage"]["answers_dir"],
            config["benchmark"]["path"],
        ),
        write=(papers,) if papers else (),
        network=config["proposer"]["network"],
    )


# ROOT entries a Claude proposer's shell must not read: the judge (its prompts), the controller's
# code, the UI, and the git history (it still holds earlier copies of the judge's files). The
# Codex proposer cannot reach ROOT at all.
HIDDEN_FROM_PROPOSER = (
    "judge",
    "ui",
    "run.py",
    "runtime.py",
    "research.py",
    "storage.py",
    ".git",
)
ULTRACODE_NOTE = (
    "\nUltracode is on: you may use the Workflow and Agent tools to run sub-agents, for example "
    "to research several designs in parallel or to review your harness independently before you "
    "finish. They obey the same file and network rules as you, and their cost counts. You still "
    "write src/harness.py and rationale.md yourself.\n"
)


def proposer_hidden(config):
    """Folders a Claude proposer gets no access to: the judge, this run's judge records and
    sandbox, and those of every other run folder next to it that has them when the call starts."""
    run_dir = Path(config["search"]["run_dir"])
    hidden = [ROOT / name for name in HIDDEN_FROM_PROPOSER]
    hidden += [run_dir / "judge", run_dir / "sandbox"]
    for other in sorted(run_dir.parent.glob("*")):
        if other != run_dir:
            hidden += [other / name for name in ("judge", "sandbox") if (other / name).exists()]
    return hidden


def proposer_context(config, problems, *, iteration, harness, incumbent, run_id):
    search = config["search"]
    answers = Path(config["storage"]["answers_dir"])
    return {
        "iteration": iteration,
        "harness": harness,
        "incumbent": incumbent,
        "run_id": run_id,
        "memory_dir": config["storage"]["memory_dir"],
        "answers_dir": config["storage"]["answers_dir"],
        "papers_dir": config["proposer"]["papers_dir"],
        "problems_path": config["benchmark"]["path"],
        "answers": {p["id"]: storage.answer_files(answers, p["id"]) for p in problems},
        "students": [student_settings(model) for model in students(config)],
        "limits": config["limits"],
        "selection": {
            "order": ["solved", "cost_usd", "seconds"],
            "cost_scope": search["cost_scope"],
            "cost_margin": search["cost_margin"],
            "time_margin": search["time_margin"],
        },
        "sandbox": search["sandbox"],
    }


def prepare_workspace(config, workspace, candidate, batch, problems, *, incumbent, run_id):
    """What the proposer reads first: the round's problems, context.json and the memory index."""
    write_json(workspace / "current_batch.json", batch)
    iteration = read_json(candidate / "origin.json")["iteration"]
    write_json(
        workspace / "context.json",
        proposer_context(
            config,
            problems,
            iteration=iteration,
            harness=candidate.name,
            incumbent=incumbent,
            run_id=run_id,
        ),
    )
    index = storage.memory_index(
        config, run_id=run_id, current=candidate.name, incumbent=incumbent, problems=problems
    )
    write_json(workspace / "memory_index.json", index)
    (workspace / "memory_index.md").write_text(storage.index_markdown(index), encoding="utf-8")


def propose(config, candidate, workspace, instructions):
    attempt = fresh_attempt(candidate, "proposal")
    prompt = instructions
    researching = research.enabled(config["proposer"])
    if researching:
        prompt += research.begin(attempt, workspace, config["proposer"])
    prompt += (
        f"\nStudent settings: {json.dumps([student_settings(m) for m in students(config)])}\n"
        f"Per-problem limits: {json.dumps(config['limits'])}\n"
    )
    status = "failed_or_interrupted"
    try:
        for name in ("src", "rationale.md"):
            if (workspace / name).exists():
                (workspace / name).replace(attempt / f"previous-{name}")
        (workspace / "src").mkdir()
        if config["proposer"].get("backend", "codex") == "claude":
            # search.sandbox only governs the Codex sandboxes (and the harness episodes): the
            # Claude settings below apply whatever it says.
            ultracode = config["proposer"].get("ultracode", False)
            claude_call(
                config["proposer"],
                # The keyword on its own first line is what turns ultracode on for the turn.
                f"ultracode\n\n{prompt}{ULTRACODE_NOTE}" if ultracode else prompt,
                attempt,
                workspace,
                role="proposer",
                access=proposer_access(config),
                deny_read=proposer_hidden(config),
                ultracode=ultracode,
            )
        else:
            codex_call(
                config["proposer"],
                prompt,
                attempt,
                workspace,
                role="proposer",
                access=proposer_access(config),
                sandbox=config["search"]["sandbox"],
            )
        if not (workspace / "src" / "harness.py").is_file():
            raise InfrastructureError("Proposer did not create harness.py")
        if (workspace / "rationale.md").is_file():
            shutil.copyfile(workspace / "rationale.md", candidate / "rationale.md")
        bundle_hashes(workspace / "src")  # Reject links before copying.
        temporary = attempt / "frozen-src"
        shutil.copytree(workspace / "src", temporary, ignore=shutil.ignore_patterns("__pycache__"))
        # Commit last: an interrupted copy must not become an evaluated candidate.
        temporary.rename(candidate / "src")
        status = "completed"
    except (OSError, ValueError, InfrastructureError) as error:
        write_json(attempt / "error.json", {"error": str(error)})
        raise InfrastructureError(
            f"Proposal failed (unscored); resume to retry. See {attempt}: {error}"
        ) from error
    finally:
        if researching:
            research_report(Path(config["search"]["run_dir"]), workspace, attempt, status)


def seed_candidate(config, candidate, expected):
    """Round 1 from the seed harness: a copy of its files, and no proposer call."""
    folder = seed_folder(config["search"]["seed_harness"])
    files = storage.seed_files(folder)
    if files != expected:
        raise ValueError("The seed harness changed since this run started; start a new run")
    temporary = candidate / "seed-src"
    if temporary.exists():
        shutil.rmtree(temporary)
    for name in files:
        (temporary / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(folder / name, temporary / name)
    if bundle_hashes(temporary) != files:
        raise ValueError("The seed harness changed while it was copied; resume to retry")
    (candidate / "rationale.md").write_text(
        f"Seeded from {folder}; not proposed by a model.\n", encoding="utf-8"
    )
    write_json(candidate / "seed.json", {"seed": str(folder), "files": files})
    # Commit last: an interrupted copy must not become an evaluated candidate.
    temporary.rename(candidate / "src")


def relative(folders, memory):
    return {
        identifier: folder.relative_to(memory).as_posix() for identifier, folder in folders.items()
    }


def hard_settings(config):
    """The configuration without what may change between rounds of one run: the whole proposer
    section, search.iterations and search.evaluation_workers."""
    settings = json.loads(json.dumps(config))
    settings.pop("proposer", None)
    for key in SOFT_SEARCH_KEYS:
        settings.get("search", {}).pop(key, None)
    return settings


def judge_file(name):
    """Whether a file of judge/ (a relative POSIX name) is one the judge reads: its Python code,
    schema.json and judge/prompts/**. Not README.md, hidden files, editor backups (name~, #name#,
    .swp) or __pycache__, so opening judge/ in Finder or an editor does not block a resume."""
    parts = name.split("/")
    if any(
        part.startswith((".", "#")) or part.endswith("~") or part == "__pycache__" for part in parts
    ):
        return False
    if parts[-1].lower().endswith((".swp", ".swo", ".bak", ".orig", ".tmp")):
        return False
    if len(parts) == 1:
        return name.endswith(".py") or name == "schema.json"
    return parts[0] == "prompts"


def judge_hashes():
    hashes = bundle_hashes(ROOT / "judge")
    return {name: value for name, value in hashes.items() if judge_file(name)}


def identity_part(config, key):
    """One part of run_identity(config), or MISSING (a run without a seed harness has none)."""
    if key == "config":
        return hard_settings(config)
    if key == "benchmark_sha256":
        return benchmark_hash(config["benchmark"]["path"])
    if key == "judge_sha256":
        return judge_hashes()
    if key == "seed_sha256":
        seed = config["search"]["seed_harness"]
        return storage.seed_files(seed_folder(seed)) if seed else MISSING
    return {name: digest(ROOT / name) for name in SOURCES}


def run_identity(config):
    """What makes evaluations comparable across the rounds of one run; --resume requires it
    unchanged: the settings (hard_settings), the problems, the judge, the seed and the runner code
    (run.py, runtime.py, storage.py). See soft_state() for what may change between rounds."""
    identity = {}
    for key in IDENTITY_PARTS:
        value = identity_part(config, key)
        if value is not MISSING:
            identity[key] = value
    return identity


def soft_state(config):
    """What may change between the rounds of one run, as it is now; run.json keeps it under
    "soft" for information only (refreshed at every start and resume)."""
    try:
        answers = storage.reference_hashes(Path(config["storage"]["answers_dir"]))
    except (OSError, ValueError) as error:
        answers = {"error": str(error)}  # Informational: a link or unreadable file must not block.
    sources = {}
    for name in SOFT_SOURCES:
        try:
            sources[name] = digest(ROOT / name)
        except OSError as error:
            sources[name] = {"error": str(error)}
    return {
        "proposer": json.loads(json.dumps(config["proposer"])),
        **{key: config["search"][key] for key in SOFT_SEARCH_KEYS},
        "answers_sha256": answers,
        "source_sha256": sources,
    }


def comparable(identity):
    """A saved identity in today's shape: an older run.json also held the soft parts."""
    if not isinstance(identity, dict):
        return {}
    identity = json.loads(json.dumps(identity))
    if isinstance(identity.get("config"), dict):
        identity["config"] = hard_settings(identity["config"])
    if isinstance(identity.get("source_sha256"), dict):
        identity["source_sha256"] = {
            name: value for name, value in identity["source_sha256"].items() if name in SOURCES
        }
    if isinstance(identity.get("judge_sha256"), dict):
        identity["judge_sha256"] = {
            name: value for name, value in identity["judge_sha256"].items() if judge_file(name)
        }
    return {key: identity[key] for key in IDENTITY_PARTS if key in identity}


def shown(value):
    if value is MISSING:
        return "(not set)"
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return text if len(text) <= 120 else text[:117] + "..."


def setting_changes(saved, current, prefix=""):
    """'target.effort: max -> high' for every setting that differs."""
    if isinstance(saved, dict) and isinstance(current, dict):
        found = []
        for key in sorted(set(saved) | set(current), key=str):
            found += setting_changes(
                saved.get(key, MISSING), current.get(key, MISSING), f"{prefix}{key}."
            )
        return found
    if saved == current:
        return []
    return [f"{prefix[:-1] or 'settings'}: {shown(saved)} -> {shown(current)}"]


def file_changes(saved, current):
    """'03_dirmincut was changed' for every file whose hash differs ({name: sha256} or one hash)."""
    if saved == current:
        return []
    if saved is MISSING:
        return ["was not part of this run when it started"]
    if current is MISSING:
        return ["was part of this run when it started and is not set now"]
    if isinstance(saved, dict) and isinstance(current, dict):
        found = []
        for name in sorted(set(saved) | set(current)):
            if name not in current:
                found.append(f"{name} was removed")
            elif name not in saved:
                found.append(f"{name} was added")
            elif saved[name] != current[name]:
                found.append(f"{name} was changed")
        return found
    if isinstance(saved, str) and isinstance(current, str):
        return ["the file's contents changed"]
    kinds = ["a folder" if isinstance(v, dict) else "a file" for v in (saved, current)]
    return [f"was {kinds[0]} when this run started and is {kinds[1]} now"]


def identity_changes(saved, current, errors=None):
    """(parts, lines): the parts of the identity that differ, and what changed, in plain words.
    errors: {identity key: why that part of the current identity cannot be computed}."""
    saved, parts, lines, errors = comparable(saved), [], [], errors or {}
    for key, (part, label) in IDENTITY_PARTS.items():
        before, after = saved.get(key, MISSING), current.get(key, MISSING)
        if key in errors:
            found = [f"{label}: cannot be read: {errors[key]}"]
        elif key == "config":
            if isinstance(before, dict):
                found = [f"{label}: {line}" for line in setting_changes(before, after)]
            else:
                found = [f"{label}: run.json holds no readable settings"]
        else:
            found = [f"{label}: {line}" for line in file_changes(before, after)]
        if found:
            parts.append(part)
            lines += found
    return parts, lines


def resume_check(config):
    """Whether `run.py search --resume` accepts this configuration for the run in its run_dir.

    {"run_exists", "can_resume" (None without a run), "differences" (plain-language lines),
    "parts" (of "config", "benchmark", "judge", "seed", "source")}. Only the identity is compared
    here; search() also checks pre-existing memory and the run's own files as it goes.
    """
    path = Path(config["search"]["run_dir"]) / "run.json"
    if not path.is_file():
        return {"run_exists": False, "can_resume": None, "differences": [], "parts": []}
    try:
        saved = read_json(path)
        problem = None
    except ValueError as error:
        saved, problem = None, str(error)
    if not isinstance(saved, dict) or not isinstance(saved.get("identity"), dict):
        return {
            "run_exists": True,
            "can_resume": False,
            "differences": [f"run.json is unreadable: {problem or 'it holds no identity'}"],
            "parts": list(PART_NAMES),
        }
    # Part by part: a problem folder half-way through a rename is a difference, not a crash.
    current, errors = {}, {}
    for key in IDENTITY_PARTS:
        try:
            value = identity_part(config, key)
        except (OSError, ValueError) as error:
            errors[key] = str(error)
            continue
        if value is not MISSING:
            current[key] = value
    parts, lines = identity_changes(saved["identity"], current, errors)
    return {"run_exists": True, "can_resume": not parts, "differences": lines, "parts": parts}


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def resume_state(config, run_dir, *, accept_runner_changes=False):
    """run.json after the identity check of --resume; raises what blocks the resume."""
    check = resume_check(config)
    if not check["run_exists"]:
        raise ValueError(
            f"Nothing to resume: {run_dir / 'run.json'} does not exist; start without --resume"
        )
    state = read_json(run_dir / "run.json")
    current = run_identity(config)
    if not check["can_resume"]:
        if not (accept_runner_changes and check["parts"] == ["source"]):
            names = [PART_LABELS[part] for part in check["parts"]]
            listed = check["differences"][:30]
            more = len(check["differences"]) - len(listed)
            hint = ""
            if "source" in check["parts"] and len(check["parts"]) == 1:
                hint = (
                    " To continue with the new runner code anyway, add --accept-runner-changes "
                    "(earlier rounds were evaluated with the old code)."
                )
            elif "source" in check["parts"]:
                hint = " --accept-runner-changes accepts only runner code changes."
            raise ValueError(
                f"Resume requires unchanged {', '.join(names)}: "
                + "; ".join(listed)
                + (f"; and {more} more" if more > 0 else "")
                + ". Undo the change or start a new run (a new search.run_dir)."
                + hint
            )
        old = comparable(state["identity"]).get("source_sha256")
        state.setdefault("accepted_source_changes", []).append(
            {"at": now(), "old": old, "new": current["source_sha256"]}
        )
        print(
            "Warning: the runner code changed since this run started ("
            + "; ".join(check["differences"])
            + "); continuing as --accept-runner-changes asks. Earlier rounds were produced by "
            "the old code.",
            file=sys.stderr,
            flush=True,
        )
    # Equal to the saved identity once compared (or accepted); stored in today's shape.
    state["identity"] = current
    return state


def hidden_name(name):
    """Whether a relative POSIX name has a part starting with "." (.DS_Store, .gitkeep)."""
    return any(part.startswith(".") for part in name.split("/"))


def round_complete(config, iteration):
    """Whether this run already has a result for round `iteration` (nothing is created)."""
    pointer = Path(config["search"]["run_dir"]) / "rounds" / f"{iteration:03d}.json"
    return pointer.is_file() and (storage.candidate(config, iteration) / "result.json").is_file()


def pause(run_dir, after_round, iterations):
    """Write paused.json: the run stopped on request after `after_round`; --resume continues."""
    record = {
        "after_round": after_round,
        "next_round": after_round + 1,
        "iterations": iterations,
        "at": now(),
        "reason": "requested",
    }
    write_json(run_dir / "paused.json", record)
    return record


def search(config, *, resume=False, stop_after=None, accept_runner_changes=False):
    """The loop. Returns the exported best harness.py, or None when the run paused on request.

    stop_after=N pauses the run once round N has completed (the seed round is round 1), unless N
    >= search.iterations: paused.json is written and `run.py search --resume` continues with
    round N + 1. The request is kept in run.json ("stop_after") until the pause happens, so a
    --resume without stop_after (after a failed round, say) still pauses there; a stop_after >=
    search.iterations cancels it. accept_runner_changes lets --resume go on when only the runner
    code changed. One search at a time per run_dir: run_lock() refuses a second one.
    """
    if stop_after is not None and (
        isinstance(stop_after, bool) or not isinstance(stop_after, int) or stop_after < 1
    ):
        raise ValueError("--stop-after must be a positive whole number of rounds")
    storage.validate_paths(config)
    problems = load_problems(config["benchmark"])
    run_dir = Path(config["search"]["run_dir"])
    # Refuse before taking the lock, so that a refused start leaves nothing behind.
    if resume and not (run_dir / "run.json").is_file():
        raise ValueError(
            f"Nothing to resume: {run_dir / 'run.json'} does not exist; start without --resume"
        )
    if not resume and not run_dir_empty(run_dir):
        raise ValueError("Run directory is not empty; use --resume or a different run_dir")
    with run_lock(run_dir):
        return run_search(
            config,
            problems,
            run_dir,
            resume=resume,
            stop_after=stop_after,
            accept_runner_changes=accept_runner_changes,
        )


def run_dir_empty(run_dir):
    """Whether a run folder is missing or holds nothing but a lock file left by a refused start."""
    return not run_dir.exists() or all(path.name == LOCK_FILE for path in run_dir.iterdir())


@contextmanager
def run_lock(run_dir):
    """Hold <run_dir>/.lock while a search runs in run_dir: a second search there (a Continue
    clicked twice, the UI and a terminal) stops with an error instead of interleaving its rounds.
    The operating system releases the lock when the process ends, however it ends."""
    run_dir.mkdir(parents=True, exist_ok=True)
    handle = open(run_dir / LOCK_FILE, "a+", encoding="utf-8")  # noqa: SIM115 -- held until exit.
    try:
        try:
            if os.name == "nt":
                import msvcrt

                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise ValueError(
                f"Another search is running in {run_dir} (it holds {run_dir / LOCK_FILE}); wait "
                "for it to end or stop it first"
            ) from None
        # For information (the UI, a person): which process holds the lock.
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        yield
    finally:
        handle.close()  # Closing releases the lock; the file stays (removing it would race).


def run_search(config, problems, run_dir, *, resume, stop_after, accept_runner_changes):
    """search() once it holds the run's lock."""
    memory = Path(config["storage"]["memory_dir"])
    answers = Path(config["storage"]["answers_dir"])
    memory.mkdir(parents=True, exist_ok=True)
    answers.mkdir(parents=True, exist_ok=True)
    if resume:
        run_state = resume_state(config, run_dir, accept_runner_changes=accept_runner_changes)
    else:
        if not run_dir_empty(run_dir):
            raise ValueError("Run directory is not empty; use --resume or a different run_dir")
        run_state = {
            "id": uuid.uuid4().hex,
            "identity": run_identity(config),
            # Hidden files (Finder's .DS_Store) are not memory and may change.
            "initial_memory": {
                name: value
                for name, value in storage.reference_hashes(memory).items()
                if not hidden_name(name)
            },
        }
    for name, expected in run_state["initial_memory"].items():
        if hidden_name(name):
            continue  # Recorded by an older run.py.
        if not (memory / name).is_file() or digest(memory / name) != expected:
            raise ValueError(f"Pre-existing memory changed during this run: {name}")
    iterations = config["search"]["iterations"]
    if stop_after is None and resume:
        # A pause asked for earlier and not reached yet (e.g. round 1 failed and is resumed).
        stop_after = run_state.get("stop_after")
        if isinstance(stop_after, bool) or not isinstance(stop_after, int) or stop_after < 1:
            stop_after = None
        elif stop_after < iterations:
            print(
                f"Pausing after round {stop_after} as requested earlier (run.json stop_after); "
                f"pass --stop-after {iterations} to run to the end instead.",
                flush=True,
            )
    # The pause in force until it happens: a later bare --resume still honours it.
    run_state["stop_after"] = (
        stop_after if stop_after is not None and stop_after < iterations else None
    )
    # What may change between rounds, as it is now: for information only.
    run_state["soft"] = {"at": now(), **soft_state(config)}
    write_json(run_dir / "run.json", run_state)
    (run_dir / "paused.json").unlink(missing_ok=True)
    # A growing library, shared across runs: the proposer reads and adds to it.
    research.prepare_library(config["proposer"])
    workspace = run_dir / "workspace"
    workspace.mkdir(exist_ok=True)
    instructions = (ROOT / "prompts" / "proposer.md").read_text(encoding="utf-8")
    if research.enabled(config["proposer"]):
        research_report(run_dir, workspace)
    print(f"Problem set: {len(problems)} problems; {describe_batches(config)}", flush=True)
    incumbent = None
    for iteration in range(1, iterations + 1):
        if (
            run_state["stop_after"] is not None
            and iteration > run_state["stop_after"]
            and not round_complete(config, iteration)
        ):
            pause(run_dir, iteration - 1, iterations)
            # The pause has happened: a later --resume without --stop-after runs on.
            run_state["stop_after"] = None
            write_json(run_dir / "run.json", run_state)
            return None
        candidate = storage.allocate(config, iteration, run_state["id"])
        source = candidate / "src" / "harness.py"
        if (candidate / "source.json").exists():
            storage.verify_source(candidate)
        if not (candidate / "result.json").exists():
            print(f"Candidate {iteration}/{config['search']['iterations']}", flush=True)
            batch_path = candidate / "batch.json"
            if not batch_path.exists():
                write_json(batch_path, sample_batch(problems, config["benchmark"], iteration))
            batch = read_json(batch_path)
            incumbent_name = storage.candidate(config, incumbent).name if incumbent else None
            if not source.exists():
                if iteration == 1 and config["search"]["seed_harness"]:
                    seed_candidate(config, candidate, run_state["identity"].get("seed_sha256"))
                else:
                    prepare_workspace(
                        config,
                        workspace,
                        candidate,
                        batch,
                        problems,
                        incumbent=incumbent_name,
                        run_id=run_state["id"],
                    )
                    propose(config, candidate, workspace, instructions)
            # The proposer has seen the batch; freeze its candidate before evaluation.
            write_json(candidate / "source.json", {"files": source_hashes(source.parent)})
            outcome = {
                "iteration": iteration,
                "harness": candidate.name,
                "seeded": (candidate / "seed.json").is_file(),
            }
            try:
                validate_candidate(source, bundle=True)
            except (OSError, ValueError, SyntaxError) as error:
                outcome |= {
                    "status": "invalid",
                    "error": str(error),
                    "incumbent": incumbent,
                    "winner": incumbent,
                    "incumbent_harness": incumbent_name,
                    "winner_harness": incumbent_name,
                    "decision": None,
                    "challenger_evaluations": {},
                    "incumbent_evaluations": {},
                }
            else:
                sources = {"challenger": source}
                if incumbent is not None:
                    sources["incumbent"] = (
                        storage.candidate(config, incumbent) / "src" / "harness.py"
                    )
                scores, folders = evaluate_round(sources, batch, config, candidate)
                challenger_scores, incumbent_scores = scores["challenger"], scores.get("incumbent")
                decision = select(
                    challenger_scores,
                    incumbent_scores,
                    cost_scope=config["search"]["cost_scope"],
                    cost_margin=config["search"]["cost_margin"],
                    time_margin=config["search"]["time_margin"],
                )
                winner = iteration if decision["winner"] == "challenger" else incumbent
                difference = None
                if incumbent_scores is not None:
                    difference = challenger_scores["mean_score"] - incumbent_scores["mean_score"]

                outcome |= {
                    "status": "complete",
                    "incumbent": incumbent,
                    "winner": winner,
                    "incumbent_harness": incumbent_name,
                    "winner_harness": storage.candidate(config, winner).name,
                    "challenger_scores": challenger_scores,
                    "incumbent_scores": incumbent_scores,
                    "mean_difference": difference,
                    "decision": decision,
                    "challenger_evaluations": relative(folders.get("challenger", {}), memory),
                    "incumbent_evaluations": relative(folders.get("incumbent", {}), memory),
                }
            write_json(candidate / "result.json", outcome)
        result = read_json(candidate / "result.json")
        incumbent = result["winner"]
        # Artifacts already live in shared memory; no second history copy is needed.
        export_incumbent(run_dir, config)
        print(json.dumps(result), flush=True)
    if run_state["stop_after"] is not None:
        run_state["stop_after"] = None  # Every round is done: nothing is left to pause before.
        write_json(run_dir / "run.json", run_state)
    best = run_dir / "best" / "harness.py"
    if not best.is_file():
        raise ValueError(
            "No valid candidate completed evaluation; inspect memory/harness*/result.json"
        )
    print(f"Exported harness: {best}", flush=True)
    return best


def new_output(path):
    output = path.resolve()
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError("Output directory must be new or empty")
    return output


def positive(text):
    """argparse type: a positive whole number."""
    try:
        value = int(text)
    except ValueError:
        value = 0
    if value < 1:
        raise argparse.ArgumentTypeError(f"must be a positive whole number, not {text!r}")
    return value


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "search", "solve", "judge"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=Path, default=ROOT / "workflows" / "workflow.yaml")
        if name == "search":
            command.add_argument("--resume", action="store_true")
            command.add_argument(
                "--stop-after",
                type=positive,
                metavar="N",
                help="pause once round N has completed (round 1 is the seed round); "
                "continue later with --resume",
            )
            command.add_argument(
                "--accept-runner-changes",
                action="store_true",
                help="with --resume: continue although run.py, runtime.py or storage.py changed "
                "(earlier rounds were evaluated with the old code)",
            )
        if name in ("solve", "judge"):
            flags = (
                ("harness", "problem", "output")
                if name == "solve"
                else ("problem", "proof", "output")
            )
            for flag_name in flags:
                command.add_argument(f"--{flag_name}", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.command == "judge":
            check_commands(config, ("judge",))
        else:
            preflight(config, judge=args.command != "solve")
        if args.command == "check":
            problems = load_problems(config["benchmark"])
            print(
                f"Configuration OK: {len(problems)} problems in {config['benchmark']['path']}; "
                f"{describe_batches(config)}."
            )
            folder = Path(config["benchmark"]["path"])
            if folder.is_dir():
                ignored = sorted(
                    repr(path.name) if not path.name.isprintable() else path.name
                    for path in folder.iterdir()
                    if not path.name.startswith(".") and problem_id(path.name) is None
                )
                if ignored:
                    print(f"Not problems (ignored): {', '.join(ignored)}.")
            proposer = config["proposer"]
            print(
                f"Proposer: {proposer['model']} ({proposer.get('backend', 'codex')}, effort "
                f"{proposer['effort']}"
                + (", ultracode on" if proposer.get("ultracode") else "")
                + ")."
            )
            print(
                "Students: "
                + ", ".join(
                    f"{m['model']} ({m['backend']}, effort {m['effort']})" for m in students(config)
                )
                + f". Sandbox: {'on' if config['search']['sandbox'] else 'off'}. Round 1: "
                + (
                    f"the seed harness {seed_folder(config['search']['seed_harness'])}."
                    if config["search"]["seed_harness"]
                    else "written by the proposer."
                )
            )
            print(
                "No model calls were made; authentication, model access and web search are NOT "
                "tested."
            )
        elif args.command == "search":
            if args.accept_runner_changes and not args.resume:
                raise ValueError("--accept-runner-changes needs --resume")
            best = search(
                config,
                resume=args.resume,
                stop_after=args.stop_after,
                accept_runner_changes=args.accept_runner_changes,
            )
            if best is None:
                paused = read_json(Path(config["search"]["run_dir"]) / "paused.json")
                print(
                    f"Paused after round {paused['after_round']} of {paused['iterations']}. "
                    "Continue with: run.py search --resume --config "
                    + shlex.quote(str(args.config.resolve())),
                    flush=True,
                )
        elif args.command == "solve":
            harness = args.harness.resolve()
            validate_candidate(harness)
            problem = args.problem.read_text(encoding="utf-8-sig")
            if not problem.strip():
                raise ValueError("Empty problem")
            output = new_output(args.output)
            # Each run copies the harness's folder; it must not contain the output and sandbox.
            if output.is_relative_to(harness.parent):
                raise ValueError("--output must be outside the folder that holds the harness")
            result = run_harness(
                harness,
                problem,
                students(config),
                config["limits"],
                output,
                sandbox_root=output / "sandbox",
                sandbox=config["search"]["sandbox"],
                deny_read=hidden_folders(config),
            )
            print(json.dumps(result))
            if result["status"] != "ok":
                return 1
            print(f"Proof: {output / 'proof.md'}")
        else:
            output = new_output(args.output)
            result = critic.review(
                args.problem.read_text(encoding="utf-8-sig"),
                args.proof.read_text(encoding="utf-8-sig"),
                output,
                config["judge"],
                sandbox=config["search"]["sandbox"],
            )
            print(json.dumps(result, ensure_ascii=False))
            print(f"Verdict: {result['category']} (score {result['score']}); see {output}")
        return 0
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        subprocess.SubprocessError,
        yaml.YAMLError,
    ) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            "Interrupted. Completed evaluations are preserved; search supports --resume.",
            file=sys.stderr,
        )
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
