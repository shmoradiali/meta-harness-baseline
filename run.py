"""Run the YAML-configured TCS meta-harness workflow."""

from __future__ import annotations

import argparse
import ast
import csv
import json
import math
import os
import random
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from threading import Event, Thread

import yaml

import limits
import research
import resources
import runtime
import storage
from judge import critic
from research import digest
from runtime import (
    ROOT,
    STATE_FILE,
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
    token_weights,
    usage_tokens,
    write_json,
)

EFFORTS = ("low", "medium", "high", "xhigh", "max")
SUMMARIES = ("auto", "concise", "detailed", "none")
DEFAULT_MODELS = {"codex": "gpt-6.1-sol", "claude": "claude-opus-5-5"}
PRICES = ("price_input", "price_cached_input", "price_cache_write", "price_output")
# The published list rates per million tokens (input, cached input, cache write, output) of the
# models this runner knows: OpenAI's API pricing (the same ratios as its credit rate card,
# limits.RATE_CARD) and Anthropic's (cache write: the 5-minute rate). They are the default price_*
# settings of a base model that runs that model; only their ratios to price_input matter: they
# weigh the token categories into the "weighted tokens" of the selection's second criterion
# (runtime.token_weights). Sol 6.1 and Opus 5.5 weigh 1 : 0.05 : 1.25 : 5, Astra 1 : 0.1 : 1.25 : 5.
MODEL_PRICES = {
    "gpt-6.1-sol": (2.0, 0.10, 2.50, 10.0),
    "gpt-6-sol": (2.0, 0.20, 2.50, 10.0),
    "gpt-6-astra": (10.0, 1.0, 12.5, 50.0),
    "gpt-6-luna": (0.10, 0.01, 0.125, 0.50),
    "gpt-5.6-sol": (4.0, 0.40, 5.0, 20.0),
    "claude-opus-5-5": (4.0, 0.20, 5.0, 20.0),
}
# A model the table does not list gets its backend's default model's rates.
DEFAULT_PRICES = {
    backend: MODEL_PRICES[model]
    for backend, model in (("codex", "gpt-6.1-sol"), ("claude", "claude-opus-5-5"))
}
# The price_* settings of target and target2 may change between the rounds of one run: weighted
# tokens are always computed again from the stored token counts with the current settings.
SOFT_STUDENT_KEYS = PRICES
# How target and target2 run may change between the rounds of one run too: their default effort and
# ultracode (the user's choice; each call's request.json records what it ran with).
SOFT_MODEL_KEYS = ("effort", "ultracode")
MEMORY_MARGIN = 0.1  # search.memory_margin's default (a run started before the key used it too)
LIMITS_EVERY = 60  # seconds between Codex weekly-limit readings while a search runs
# A paused run waits this long for its running evaluations to stop and save their state, then
# cancels them (they are lost to the resume, which redoes them).
PAUSE_GRACE_SECONDS = 90
PROBLEM_SUFFIXES = {".md", ".txt", ".tex"}
# The runner code in a run's identity; --resume refuses a change (--accept-runner-changes
# accepts one). The proposer's code and prompts (SOFT_SOURCES) may change between rounds.
SOURCES = (
    "run.py",
    "runtime.py",
    "storage.py",
    "resources.py",
    "limits.py",
    "appserver.py",
    "goal.py",
)
SOFT_SOURCES = ("research.py", "prompts/proposer.md", "prompts/proposer_research.md")
SOFT_SEARCH_KEYS = ("iterations", "evaluation_workers")
LOCK_FILE = ".lock"  # <run_dir>/.lock: held by the search running there
# <run_dir>/pausing.json {"kind", "detail", "at"}: the search has been asked to pause (Ctrl+C, a
# usage limit ...) and is saving its state; gone once paused.json is written (or the search ends)
PAUSING_FILE = "pausing.json"
ADDED_LOCK_FILE = ".added.lock"  # held by `add-problems` while it evaluates in run_dir
ADDED_FILE = "added_problems.json"  # what `add-problems` did in run_dir (information)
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
    "ultracode",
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
        "memory_margin",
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
    "limits": {"max_calls", "problem_timeout_seconds", "problem_token_limit", "max_parallel_calls"},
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
        # Ultracode: the proposer's session, or every call of a base model, starts with the keyword
        # that lets it run sub-agents.
        model.setdefault("ultracode", False)
        flag(model["ultracode"], f"{role}.ultracode")
        if role != "proposer":
            # The Claude proposer always has a shell (inside Claude Code's Bash sandbox).
            model.setdefault("shell", False)
            flag(model["shell"], f"{role}.shell")
    else:
        if "shell" in model:
            raise ValueError(f"{role}.shell applies only to the Claude backend")
        if "ultracode" in model:
            raise ValueError(
                f"{role}.ultracode needs {role}.backend: claude"
                # target2's backend defaults to claude.
                + ("" if role == "target2" else " (backend defaults to codex when omitted)")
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
        defaults = MODEL_PRICES.get(model["model"], DEFAULT_PRICES[backend])
        for key, default in zip(PRICES, defaults, strict=True):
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
            "target2.model must differ from target.model: llm(prompt, model=...) picks a base "
            "model by its model name"
        )
    proposer.setdefault("network", True)
    flag(proposer["network"], "proposer.network")
    number(search.get("iterations"), "search.iterations", integer=True, minimum=1)
    search.setdefault("evaluation_workers", 1)
    number(search["evaluation_workers"], "search.evaluation_workers", integer=True, minimum=0)
    search.setdefault("reevaluate_incumbent", False)
    flag(search["reevaluate_incumbent"], "search.reevaluate_incumbent")
    search.setdefault("cost_scope", "solved")
    choice(search["cost_scope"], "search.cost_scope", ("solved", "all"))
    for key in ("cost_margin", "time_margin", "memory_margin"):
        search.setdefault(key, MEMORY_MARGIN if key == "memory_margin" else 0.1)
        number(search[key], f"search.{key}", below=1)
    search.setdefault("sandbox", True)
    flag(search["sandbox"], "search.sandbox")
    for key, default, integer, minimum in (
        ("max_calls", 0, True, 0),
        ("problem_timeout_seconds", 0, False, 0),
        ("problem_token_limit", 0, True, 0),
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
        "tools": tools,
        # Codex base models get the shell with their tools; Claude ones only when shell is set.
        "shell": tools and (backend == "codex" or model.get("shell", False)),
        # A Claude base model with ultracode: each call starts with the keyword, so it may run
        # sub-agents (Claude Code's Agent and Workflow tools) in its own sandbox.
        **({"ultracode": model.get("ultracode", False)} if backend == "claude" else {}),
        "web_search": model.get("web_search", "live"),
        "timeout_seconds": model.get("timeout_seconds", 0),
        # The price_* settings as given (kept for older readers) and what they mean: the weight
        # of one token of each category against one fresh input token.
        "prices": {key.removeprefix("price_"): model.get(key) for key in PRICES},
        "token_weights": token_weights(model),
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
    runtime.INTERRUPT.check()  # no judge call starts while the run pauses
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


def continuable(attempt, sandbox_root):
    """Whether an unfinished solver attempt can be resumed: its sandbox work folder is there."""
    return runtime.work_folder(storage.load(attempt / STATE_FILE), sandbox_root) is not None


def run_solver(source, statement, config, directory, cancel_event):
    """The harness's run on one problem: in a new solver-NNN folder, or in the unfinished one, which
    is resumed (an episode that a pause saved or a kill left: storage.unfinished_attempt). Returns
    the episode's record, checkpointed in solver.json (a judge failure is retried on resume without
    solving again). An episode that paused raises runtime.Interruption: nothing is checkpointed,
    its state.json waits for the resume."""
    run_dir = Path(config["search"]["run_dir"])
    sandbox_root = run_dir / "sandbox"
    attempt = storage.unfinished_attempt(directory)
    if attempt is not None and not continuable(attempt, sandbox_root):
        print(
            f"Warning: {attempt} did not end, but its work folder is gone, so it cannot be "
            "continued; a new attempt starts",
            file=sys.stderr,
            flush=True,
        )
        attempt = None
    resume = attempt is not None
    if attempt is None:
        attempt = fresh_attempt(directory, "solver")
    solver = run_harness(
        source,
        statement,
        students(config),
        config["limits"],
        attempt,
        sandbox_root=sandbox_root,
        sandbox=config["search"]["sandbox"],
        cancel_event=cancel_event,
        deny_read=hidden_folders(config),
        resume=resume,
    )
    if solver["status"] == "paused":
        raise runtime.Interruption(solver["pause"]["kind"], solver["pause"]["detail"])
    if solver["status"] == "infrastructure_error":
        raise InfrastructureError(f"Target failed; resume to retry. {solver.get('error')}")
    # Checkpoint: a judge failure is retried on resume without solving again.
    solver = {**solver, "solver_dir": attempt.name}
    write_json(directory / "solver.json", solver)
    return solver


def evaluate_problem(source, problem, config, directory, *, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        raise InfrastructureError("Evaluation cancelled")
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / "result.json").exists():
        return read_json(directory / "result.json")
    runtime.INTERRUPT.check()  # nothing new starts while the run pauses
    statement = problem["problem_statement"]
    (directory / "problem.md").write_text(statement, encoding="utf-8")
    run_dir = Path(config["search"]["run_dir"])
    sandbox = config["search"]["sandbox"]
    if (directory / "solver.json").exists():
        solver = read_json(directory / "solver.json")
    else:
        solver = run_solver(source, statement, config, directory, cancel_event)
    result = {"id": problem["id"]}
    # Weighted with the current token weights; a solve checkpointed by older code has no memory
    # figure: its solver folder's resources.json (or resources.jsonl samples) gives it.
    tokens = usage_tokens(solver.get("usage"), storage.student_profiles(config))
    memory = solver.get("memory")
    if not isinstance(memory, dict):
        memory = resources.episode_summary(directory / solver["solver_dir"])
    usage = {
        "calls": solver.get("calls", 0),
        "seconds": solver.get("seconds", 0),
        "cost_usd": solver.get("cost_usd", 0),  # Legacy; not displayed or compared.
        "tokens": tokens,
        "memory_peak_mb": resources.peak_of(memory),
        "memory": memory,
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
    elif solver["status"] == "limit":
        # Stopped at a limit of the workflow (limits.problem_timeout_seconds or
        # problem_token_limit): no output, so nothing for the judge; no partial output is used.
        found = {key: solver.get(key) for key in ("limit", "limit_value", "used")}
        result |= {"score": 0, "category": "LIMIT_EXCEEDED", **found, **usage}
    else:
        result |= {"score": 0, "category": "HARNESS_FAILURE", **usage, "error": solver.get("error")}
    write_json(directory / "result.json", result)
    return result


def figure(value):
    """A finite number, or None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return value


def summarize(records, scope="solved"):
    """A harness's round on its records (evaluation result.json, with "tokens" and
    "memory_peak_mb" as storage.with_figures fills them in). memory_peak_mb is the mean of the
    per-problem peaks over `scope` ("solved" or "all", as search.cost_scope), None unless every
    problem there has a figure; memory_peak_mb_max is the highest over all problems."""
    solved = [r for r in records if r["score"] == 1]

    def total(rows, key):
        return sum(r.get(key) or 0 for r in rows)

    def tokens(rows, key):
        values = [figure((r.get("tokens") or {}).get(key)) for r in rows]
        return round(sum(value or 0 for value in values), 1)

    def count(category):
        return sum(r.get("category") == category for r in records)

    calls = total(records, "calls")
    scoped = solved if scope == "solved" else records
    peaks = [figure(r.get("memory_peak_mb")) for r in scoped]
    known = [v for v in (figure(r.get("memory_peak_mb")) for r in records) if v is not None]
    return {
        "problems": len(records),
        "solved": len(solved),
        "pass": count("PASS"),
        "pass_with_fix": count("PASS_WITH_FIX"),
        "reject": count("REJECT"),
        "harness_failures": count("HARNESS_FAILURE"),
        "limit_exceeded": count("LIMIT_EXCEEDED"),
        "mean_score": len(solved) / len(records),
        "cost_usd": total(records, "cost_usd"),  # Legacy; not displayed or compared.
        "seconds": total(records, "seconds"),
        "cost_usd_solved": total(solved, "cost_usd"),
        "seconds_solved": total(solved, "seconds"),
        "tokens_total": tokens(records, "total"),
        "tokens_weighted": tokens(records, "weighted"),
        "tokens_total_solved": tokens(solved, "total"),
        "tokens_weighted_solved": tokens(solved, "weighted"),
        "memory_peak_mb": (
            round(sum(peaks) / len(peaks), 1)
            if peaks and all(value is not None for value in peaks)
            else None
        ),
        "memory_peak_mb_max": max(known) if known else None,
        "calls": calls,
        "mean_calls": calls / len(records),
    }


class RunInterrupted(runtime.Interruption):
    """A round could not finish because the run was interrupted (runtime.INTERRUPT): `paused`
    lists the problems whose evaluations were stopped and saved. Everything that finished is kept;
    resuming goes on with the rest."""

    def __init__(self, kind, detail="", paused=()):
        super().__init__(kind, detail)
        self.paused = list(paused)


def run_jobs(jobs, evaluate, workers):
    """Run the evaluation jobs, `workers` at a time; each job is (role, index, problem, folder) and
    evaluate(job, cancel_event) keeps its record. Returns (failures, paused): the errors of the
    evaluations that failed and the ids of the problems whose evaluation paused.

    A failed evaluation stops new ones from starting, but the ones in flight (hours of paid work)
    finish and are saved; the caller raises the first error, and --resume redoes only the failed
    ones. A pause (runtime.INTERRUPT) stops new ones from starting too and asks the ones in flight
    to save their state and stop: they get PAUSE_GRACE_SECONDS, then they are cancelled. An
    interrupt of the process (KeyboardInterrupt) cancels everything at once."""
    failures, paused = [], []
    if workers == 1 or len(jobs) <= 1:
        for job in jobs:
            if runtime.INTERRUPT.is_set():
                break
            try:
                evaluate(job)
            except runtime.Interruption as stop:
                runtime.INTERRUPT.request(stop.kind, stop.detail)
                paused.append(job[2]["id"])
        return failures, paused
    cancel = Event()
    pool = ThreadPoolExecutor(max_workers=min(workers, len(jobs)))
    pending, remaining, asked = {}, iter(jobs), None
    try:
        while True:
            # Submit only available slots: a failure or a pause must not start a queued backlog.
            while not failures and not runtime.INTERRUPT.is_set() and len(pending) < workers:
                job = next(remaining, None)
                if job is None:
                    break
                pending[pool.submit(evaluate, job, cancel)] = job
            if not pending:
                break
            done, _ = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
            if runtime.INTERRUPT.is_set():
                if asked is None:
                    asked = time.monotonic()
                    why = runtime.INTERRUPT.reason()
                    runtime.note(
                        f"  Interrupted ({why['kind']}: {why['detail']}): {len(pending)} running "
                        "evaluation(s) are saving their state"
                    )
                if time.monotonic() - asked > PAUSE_GRACE_SECONDS and not cancel.is_set():
                    runtime.note(
                        f"  {len(pending)} evaluation(s) did not stop in {PAUSE_GRACE_SECONDS} s: "
                        "they are cancelled"
                    )
                    cancel.set()
            for future in done:
                role, index, problem, _ = pending.pop(future)
                try:
                    future.result()
                except runtime.Interruption as stop:
                    runtime.INTERRUPT.request(stop.kind, stop.detail)
                    paused.append(problem["id"])
                except Exception as error:  # noqa: BLE001 -- raised by the caller, after the rest.
                    failures.append(error)
                    runtime.note(
                        f"  {role} problem {problem['id']} failed: {error}"
                        + (
                            f"; waiting for {len(pending)} running evaluation(s) to finish"
                            if pending
                            else ""
                        )
                    )
    except BaseException:
        cancel.set()
        raise
    finally:
        pool.shutdown(wait=True, cancel_futures=True)
    return failures, paused


def evaluate_round(sources, batch, config, directory, *, incumbent_reuse=None):
    """One bounded pool for all (harness, problem) pairs, with separate artifacts.

    Returns (scores per role, {role: {problem id: evaluation folder}}). The incumbent's earlier
    evaluation of a problem is reused unless search.reevaluate_incumbent is set. When the run is
    interrupted (runtime.INTERRUPT) before every evaluation has finished, RunInterrupted is raised;
    the finished evaluations stay saved, and a resume redoes only the others.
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
                    results[role][index] = storage.with_figures(
                        read_json(previous / "result.json"), previous, config
                    )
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
        record = evaluate_problem(
            sources[role],
            problem,
            config,
            episode,
            cancel_event=cancel_event,
        )
        # A record finished by older code (a resumed round) gets its tokens and memory here.
        results[role][index] = storage.with_figures(record, episode, config)

    # 0 = every evaluation at once, however many problems the folder holds.
    workers = config["search"]["evaluation_workers"] or max(len(jobs), 1)
    failures, paused = run_jobs(jobs, evaluate, workers)
    unfinished = any(results[role][index] is None for role, index, _, _ in jobs)
    if unfinished and (paused or runtime.INTERRUPT.is_set()):
        # An interruption comes before a failure: the failed evaluation is redone on resume too.
        reason = runtime.INTERRUPT.reason() or {"kind": "stopped", "detail": ""}
        raise RunInterrupted(reason["kind"], reason["detail"], paused)
    if failures:
        raise failures[0]
    if any(source_hashes(source.parent) != expected[role] for role, source in sources.items()):
        raise ValueError("Candidate source changed during evaluation")
    scope = config["search"]["cost_scope"]
    return {role: summarize(records, scope) for role, records in results.items()}, folders


def weighted_text(value):
    return f"{value:,.0f} weighted tokens"


def duration(value):
    return f"{value:.1f} s"


def megabytes(value):
    return f"{value:,.1f} MB"


def percent(value):
    return f"{value * 100:g}%"


def select(
    challenger,
    incumbent,
    *,
    cost_scope="solved",
    cost_margin=0.1,
    time_margin=0.1,
    memory_margin=MEMORY_MARGIN,
):
    """Who holds the round: more solved problems, then fewer weighted tokens, then less time, then
    less memory (RAM). Pure.

    Weighted tokens, time and memory count only beyond their margins, and only when both solved
    the same number of problems, more than zero; each criterion decides only when the ones before
    it are within their margins. cost_scope 'solved' compares each harness's weighted tokens and
    time summed over the problems it solved, and the mean of its per-problem memory peaks there;
    'all' on every problem. A criterion is skipped when either side has no figure for it, and
    memory decides only when weighted tokens and time were both compared. Anything else keeps the
    incumbent. The rule "cost" names the weighted-token criterion.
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
            "nothing cannot win on tokens, time or memory, so the incumbent stays.",
        }
    if cost_scope == "solved":
        suffix, scope = "_solved", "on the problems each solved"
    else:
        suffix, scope = "", "on all problems"
    both = f"Both solved {solved} of {total} problems"
    measures, unmeasured = [], []
    for key, margin, rule in (
        ("tokens_weighted", cost_margin, "cost"),
        ("seconds", time_margin, "time"),
    ):
        new, old = figure(challenger.get(key + suffix)), figure(incumbent.get(key + suffix))
        if new is None or old is None:
            # A summary without this figure (an older or hand-made record): not compared.
            label = "weighted tokens were" if rule == "cost" else "time was"
            unmeasured.append(f"{label} not compared because {without(new, old)}")
            continue
        if rule == "cost":
            compared = (
                f"the challenger used {weighted_text(new)} and the incumbent "
                f"{weighted_text(old)} {scope}"
            )
            fewer, more = "fewer", "more"
            measures.append(f"{weighted_text(new)} against {weighted_text(old)}")
        else:
            compared = (
                f"the challenger's time was {duration(new)} and the incumbent's "
                f"{duration(old)} {scope}"
            )
            fewer, more = "lower", "higher"
            measures.append(f"{duration(new)} against {duration(old)}")
        if new < old * (1 - margin):
            return {
                "winner": "challenger",
                "rule": rule,
                "reason": f"{both}; {compared}, more than {percent(margin)} {fewer}, so the "
                "challenger wins.",
            }
        if old < new * (1 - margin):
            return {
                "winner": "incumbent",
                "rule": rule,
                "reason": f"{both}; {compared}, more than {percent(margin)} {more}, so the "
                "incumbent stays.",
            }
    if unmeasured:
        return unmeasured_decision(both, scope, measures, unmeasured)
    within = (
        f"within the {percent(cost_margin)} weighted-token and {percent(time_margin)} time margins"
    )
    new, old = figure(challenger.get("memory_peak_mb")), figure(incumbent.get("memory_peak_mb"))
    if new is not None and old is not None:
        compared = (
            f"the challenger's peak memory (RAM, mean per problem) was {megabytes(new)} and the "
            f"incumbent's {megabytes(old)} {scope}"
        )
        if new < old * (1 - memory_margin):
            return {
                "winner": "challenger",
                "rule": "memory",
                "reason": f"{both}; weighted tokens ({measures[0]}) and time ({measures[1]}) are "
                f"{within}; {compared}, more than {percent(memory_margin)} lower, so the "
                "challenger wins.",
            }
        if old < new * (1 - memory_margin):
            return {
                "winner": "incumbent",
                "rule": "memory",
                "reason": f"{both}; weighted tokens ({measures[0]}) and time ({measures[1]}) are "
                f"{within}; {compared}, more than {percent(memory_margin)} higher, so the "
                "incumbent stays.",
            }
        measures.append(f"{megabytes(new)} against {megabytes(old)}")
        return {
            "winner": "incumbent",
            "rule": "tie",
            "reason": f"{both}; the challenger's weighted tokens ({measures[0]}), time "
            f"({measures[1]}) and peak memory ({measures[2]}) {scope} are within the "
            f"{percent(cost_margin)} weighted-token, {percent(time_margin)} time and "
            f"{percent(memory_margin)} memory margins, so the incumbent stays.",
        }
    return {
        "winner": "incumbent",
        "rule": "tie",
        "reason": f"{both}; the challenger's weighted tokens ({measures[0]}) and time "
        f"({measures[1]}) {scope} are {within}; memory (RAM) was not compared because "
        f"{without(new, old)}, so the incumbent stays.",
    }


def without(new, old):
    """'the challenger has no figure', 'the incumbent ...' or 'the challenger and the incumbent
    have no figure'."""
    missing = [
        name for name, value in (("the challenger", new), ("the incumbent", old)) if value is None
    ]
    return f"{' and '.join(missing)} {'have' if len(missing) > 1 else 'has'} no figure"


def unmeasured_decision(both, scope, measures, unmeasured):
    """select() when weighted tokens or time cannot be compared: no later criterion may decide
    then (memory decides only when both are within their margins), so the incumbent stays."""
    notes = list(unmeasured)
    if measures:
        notes.append(f"the figure that was compared ({measures[0]}) {scope} is within its margin")
    return {
        "winner": "incumbent",
        "rule": "tie",
        "reason": f"{both}; {'; '.join(notes)}; the later criteria decide only when the earlier "
        "ones were compared, so the incumbent stays.",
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
        "without fixes); with equally many solved (more than zero), if it used more than "
        f"{percent(search['cost_margin'])} fewer weighted tokens on {scope}; with weighted tokens "
        f"within that margin, if its time is more than {percent(search['time_margin'])} lower; "
        "with time also within its margin, if its peak memory (RAM, the mean of its per-problem "
        f"peaks) is more than {percent(search.get('memory_margin', MEMORY_MARGIN))} lower. "
        "Otherwise the incumbent stays. Weighted tokens count each token category (fresh input, "
        "cached input, cache writes, output with reasoning) by the base model's price_* ratios to "
        "price_input. See rounds.json; no held-out evaluation."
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
    """What a harness and its base models must not read (runtime adds the runner and the
    sandbox)."""
    folders = [config["storage"]["memory_dir"], config["storage"]["answers_dir"]]
    folders += [config["benchmark"]["path"], config["proposer"]["papers_dir"]]
    return [Path(folder) for folder in folders if folder] + [Path(config["search"]["run_dir"])]


def proposer_access(config):
    """The proposer's sandbox: memory, answers, the problem set and the papers library (made by
    Start research) to read; nothing to write but its workspace.

    Neither the judge's folder nor the run's judge records are readable. Without the OS sandbox,
    Codex's own sandbox still gets the network setting (and no writable root but the workspace).
    A Claude proposer gets the same Access, with proposer_hidden() as its no-access list: memory,
    answers, the problems and papers become read-only folders.
    """
    papers = config["proposer"]["papers_dir"]
    return Access(
        read=(
            config["storage"]["memory_dir"],
            config["storage"]["answers_dir"],
            config["benchmark"]["path"],
            *((papers,) if papers else ()),
        ),
        network=config["proposer"]["network"],
    )


# ROOT entries a Claude proposer's shell must not read: the judge (its prompts), the controller's
# code, the UI, the tests (their stand-ins describe the judge's and the controller's protocol),
# the archive (old runs keep their judge records) and the git history (it still holds earlier
# copies of the judge's files). The Codex proposer cannot reach ROOT at all.
HIDDEN_FROM_PROPOSER = (
    "judge",
    "ui",
    "tests",
    "archive",
    "drafts",  # the next version's workflow and prompts, under review (its judge prompt too)
    "run.py",
    "runtime.py",
    "research.py",
    "storage.py",
    "resources.py",
    "limits.py",
    "monitor.py",
    "appserver.py",
    "goal.py",
    ".git",
)
ULTRACODE_NOTE = (
    "\nUltracode is on: you may use the Workflow and Agent tools to run sub-agents, for example "
    "to examine the trajectories of many problems in parallel, to study several designs, or to "
    "review your harness for leakage independently. They obey the same file and network rules as "
    "you, and their tokens count. You still write src/harness.py and rationale.md yourself.\n"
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


def proposer_limits(config):
    """The per-problem limits as the proposer is told them: max_calls is left out (the user wants
    no call limit; 0, its default, means none)."""
    return {key: value for key, value in config["limits"].items() if key != "max_calls"}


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
        "limits": proposer_limits(config),
        "selection": {
            "order": ["solved", "tokens", "seconds", "memory"],
            "cost_scope": search["cost_scope"],
            "cost_margin": search["cost_margin"],
            "time_margin": search["time_margin"],
            "memory_margin": search.get("memory_margin", MEMORY_MARGIN),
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
    runtime.INTERRUPT.check()  # no proposer call starts while the run pauses
    attempt = fresh_attempt(candidate, "proposal")
    prompt = instructions
    researching = research.enabled(config["proposer"])
    if researching:
        prompt += research.begin(attempt, workspace, config["proposer"])
    prompt += (
        f"\nBase model settings: {json.dumps([student_settings(m) for m in students(config)])}\n"
        f"Per-problem limits: {json.dumps(proposer_limits(config))}\n"
    )
    status = "failed_or_interrupted"

    def fresh_start(kept):
        """Before a failed proposer call starts again: what it half-wrote goes with its records."""
        for name in ("src", "rationale.md"):
            if (workspace / name).exists():
                (workspace / name).replace(kept / name)
        (workspace / "src").mkdir()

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
                on_retry=fresh_start,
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
                on_retry=fresh_start,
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


def shown_record(value):
    """A record for the console: without the legacy cost_usd fields (kept in the files for older
    readers; spend is shown in tokens)."""
    if isinstance(value, dict):
        return {k: shown_record(v) for k, v in value.items() if not str(k).startswith("cost_usd")}
    if isinstance(value, list):
        return [shown_record(item) for item in value]
    return value


def relative(folders, memory):
    return {
        identifier: folder.relative_to(memory).as_posix() for identifier, folder in folders.items()
    }


def hard_settings(config):
    """The configuration without what may change between rounds of one run: the whole proposer
    section, search.iterations, search.evaluation_workers, the base models' price_* token
    weights (weighted tokens are always computed again with the current ones) and their effort
    and ultracode (SOFT_MODEL_KEYS)."""
    settings = json.loads(json.dumps(config))
    settings.pop("proposer", None)
    for key in SOFT_SEARCH_KEYS:
        settings.get("search", {}).pop(key, None)
    for role in ("target", "target2"):
        if isinstance(settings.get(role), dict):
            for key in (*SOFT_STUDENT_KEYS, *SOFT_MODEL_KEYS):
                settings[role].pop(key, None)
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
    (SOURCES). See soft_state() for what may change between rounds."""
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
        "token_weights": {
            role: {key: config[role].get(key) for key in SOFT_STUDENT_KEYS}
            for role in ("target", "target2")
            if isinstance(config.get(role), dict)
        },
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
        search = identity["config"].get("search")
        if isinstance(search, dict):
            # A run started before search.memory_margin existed: it had today's default.
            search.setdefault("memory_margin", MEMORY_MARGIN)
        limit_settings = identity["config"].get("limits")
        if isinstance(limit_settings, dict):
            # A run started before limits.problem_token_limit existed had no token limit.
            limit_settings.setdefault("problem_token_limit", 0)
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


def added_problem_ids(saved, current):
    """The ids of the problem files that a problem folder (hashes by file name) holds now and held
    not when the run started: [] when they differ in any other way (a problem changed or removed,
    a file or CSV instead of a folder), as then nothing may be added."""
    if not (isinstance(saved, dict) and isinstance(current, dict)):
        return []
    if any(current.get(name) != value for name, value in saved.items()):
        return []
    return sorted(problem_id(name) for name in set(current) - set(saved) if problem_id(name))


def resume_check(config):
    """Whether `run.py search --resume` accepts this configuration for the run in its run_dir.

    {"run_exists", "can_resume" (None without a run), "differences" (plain-language lines),
    "parts" (of "config", "benchmark", "judge", "seed", "source")}, plus "added_problems" (the ids
    of the problem files added to the folder since the run started) when that is the only way the
    problem set differs: --accept-new-problems can include them. Only the identity is compared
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
    check = {"run_exists": True, "can_resume": not parts, "differences": lines, "parts": parts}
    if "benchmark" in parts and "benchmark_sha256" in current:
        added = added_problem_ids(
            comparable(saved["identity"]).get("benchmark_sha256"), current["benchmark_sha256"]
        )
        if added:
            check["added_problems"] = added
    return check


def now():
    return datetime.now(UTC).isoformat(timespec="seconds")


def resume_state(
    config, run_dir, *, accept_runner_changes=False, accept_new_problems=False
):
    """run.json after the identity check of --resume; raises what blocks the resume.

    accept_runner_changes accepts a change of the runner code alone; accept_new_problems accepts
    problem files added to the folder since the run started (round 1 then evaluates them too),
    only before round 2 has started. Any other change blocks the resume."""
    check = resume_check(config)
    if not check["run_exists"]:
        raise ValueError(
            f"Nothing to resume: {run_dir / 'run.json'} does not exist; start without --resume"
        )
    state = read_json(run_dir / "run.json")
    current = run_identity(config)
    added = check.get("added_problems", [])
    if not check["can_resume"]:
        parts = set(check["parts"])
        accepted = set()
        if accept_runner_changes:
            accepted.add("source")
        if accept_new_problems and added:
            accepted.add("benchmark")
        if not parts <= accepted:
            names = [PART_LABELS[part] for part in check["parts"]]
            listed = check["differences"][:30]
            more = len(check["differences"]) - len(listed)
            hint = ""
            if parts == {"source"}:
                hint = (
                    " To continue with the new runner code anyway, add --accept-runner-changes "
                    "(earlier rounds were evaluated with the old code)."
                )
            elif added and parts <= {"source", "benchmark"}:
                flags = ("--accept-runner-changes and " if "source" in parts else "") + (
                    "--accept-new-problems"
                )
                hint = (
                    f" To continue with the problems added since the run started "
                    f"({', '.join(added)}), add {flags}: round 1 evaluates them too."
                )
            elif "source" in parts:
                hint = " --accept-runner-changes accepts only runner code changes."
            raise ValueError(
                f"Resume requires unchanged {', '.join(names)}: "
                + "; ".join(listed)
                + (f"; and {more} more" if more > 0 else "")
                + ". Undo the change or start a new run (a new search.run_dir)."
                + hint
            )
        if "source" in parts:
            old = comparable(state["identity"]).get("source_sha256")
            state.setdefault("accepted_source_changes", []).append(
                {"at": now(), "old": old, "new": current["source_sha256"]}
            )
            lines = [
                line
                for line in check["differences"]
                if line.startswith(PART_LABELS["source"] + ": ")
            ]
            print(
                "Warning: the runner code changed since this run started ("
                + "; ".join(lines)
                + "); continuing as --accept-runner-changes asks. Earlier rounds were produced by "
                "the old code.",
                file=sys.stderr,
                flush=True,
            )
        if "benchmark" in parts:
            if (run_dir / "rounds" / "002.json").exists():
                raise ValueError(
                    "Problems can be added only before round 2 starts (its candidate was written "
                    f"for the problem set of round 1): {', '.join(added)} would need a new run "
                    "(a new search.run_dir)."
                )
            state.setdefault("added_problems", []).append({"at": now(), "ids": added})
            print(
                f"Adding {len(added)} problem(s) to the run as --accept-new-problems asks: "
                + ", ".join(added)
                + ".",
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


def pause(run_dir, after_round, iterations, interruption=None):
    """Write paused.json: the run stopped after `after_round`; --resume continues. Without an
    `interruption` it stopped on request (--stop-after) and next_round is the round that starts
    then. With one ({"kind", "detail", "at", "paused": [problem ids]}: see runtime.Interruption)
    it was interrupted, reason "interrupted", and next_round is the round that was in progress,
    which continues with what it had done."""
    record = {
        "after_round": after_round,
        "next_round": after_round + 1,
        "iterations": iterations,
        "at": now(),
        "reason": "requested" if interruption is None else "interrupted",
    }
    if interruption is not None:
        record["interruption"] = interruption
    write_json(run_dir / "paused.json", record)
    (run_dir / PAUSING_FILE).unlink(missing_ok=True)  # the pause is done: paused.json says so
    return record


def announce_pausing(run_dir):
    """The INTERRUPT listener of a search in run_dir: it writes pausing.json at the first request
    to pause, from wherever that comes (a signal handler, a call that met the usage limit), so that
    a UI can show "Pausing: <detail>" for a pause that only a terminal or the run itself started."""
    path = Path(run_dir) / PAUSING_FILE

    def write(reason):
        write_json(path, {key: reason[key] for key in ("kind", "detail", "at")})

    return write


def search(
    config, *, resume=False, stop_after=None, accept_runner_changes=False, accept_new_problems=False
):
    """The loop. Returns the exported best harness.py, or None when the run paused.

    stop_after=N pauses the run once round N has completed (the seed round is round 1), unless N
    >= search.iterations: paused.json is written and `run.py search --resume` continues with
    round N + 1. The request is kept in run.json ("stop_after") until the pause happens, so a
    --resume without stop_after (after a failed round, say) still pauses there; a stop_after >=
    search.iterations cancels it. The run also pauses, with everything saved, when it is
    interrupted in the middle of a round (a reached usage limit, an outage that lasts, Stop:
    runtime.INTERRUPT): paused.json then says reason "interrupted", and --resume goes on with the
    same round, redoing only the work that was not finished (see run_rounds).
    accept_runner_changes lets --resume go on when only the runner code changed;
    accept_new_problems when problem files were added since the run started (round 1 then
    evaluates them too: see add_problems(), which can do that while the run goes on). One search
    at a time per run_dir: run_lock() refuses a second one.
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
        # Not while add-problems evaluates in this run_dir: two processes would share waiting.json
        # and the round's folders; it ends by itself (and can be started again).
        if added_running(run_dir):
            raise ValueError(
                f"add-problems is running in {run_dir} (it holds {run_dir / ADDED_LOCK_FILE}): a "
                "search cannot start until it ends; it saves what it finished and can be started "
                "again"
            )
        return run_search(
            config,
            problems,
            run_dir,
            resume=resume,
            stop_after=stop_after,
            accept_runner_changes=accept_runner_changes,
            accept_new_problems=accept_new_problems,
        )


def extend_first_round(config, problems):
    """Bring round 1's frozen batch up to the problem set after problems were added to it (the
    whole-set mode: batch_size 0; --accept-new-problems has accepted them). A finished round 1 is
    reopened: its result.json stays as result.before-added-problems-N.json and the round is
    evaluated again, which reuses every evaluation that exists (the old ones and those that
    add-problems made) and runs the rest. Returns the ids put into the batch."""
    run_dir = Path(config["search"]["run_dir"])
    if config["benchmark"]["batch_size"] or not (run_dir / "rounds" / "001.json").is_file():
        return []
    candidate = storage.candidate(config, 1)
    batch_path = candidate / "batch.json"
    if not batch_path.is_file():
        return []
    batch = read_json(batch_path)
    have = {problem["id"] for problem in batch}
    extra = [problem for problem in problems if problem["id"] not in have]
    if not extra:
        return []
    write_json(batch_path, sorted(batch + extra, key=lambda problem: problem["id"]))
    result = candidate / "result.json"
    if result.is_file():
        number = 1
        while (candidate / f"result.before-added-problems-{number}.json").exists():
            number += 1
        result.replace(candidate / f"result.before-added-problems-{number}.json")
    ids = [problem["id"] for problem in extra]
    print(f"Round 1 now also evaluates: {', '.join(ids)}", flush=True)
    return ids


def add_problems(config):
    """Evaluate round 1's harness on the problems added to the problem folder since the run in
    search.run_dir started, in this process: the run's own search may be running, stopped or
    paused (it is not touched: it never reads this process's files while it goes). Every evaluation
    is written where the round's own would be (memory/harnessN/problem_ID/evaluation_..., the
    judge's records in the run folder), so `search --resume --accept-new-problems` later finds
    them done and completes round 1 over the whole set. A failure of one problem never stops the
    others; what was finished is saved, and starting this again redoes only what is missing (a
    solved problem whose judge failed is judged again, not solved again). One at a time per run
    folder. Returns the evaluated problem ids, or None when the process was interrupted (a usage
    limit, an outage that lasts, Stop): the finished evaluations are saved, the others paused with
    their state, and starting this again continues them.
    """
    run_dir = Path(config["search"]["run_dir"])
    if config["benchmark"]["batch_size"]:
        raise ValueError(
            "add-problems needs benchmark.batch_size: 0 (the whole set every round): with a "
            "random sample, added problems simply enter the later rounds' draws"
        )
    if not (run_dir / "run.json").is_file():
        raise ValueError(f"No run to add problems to: {run_dir / 'run.json'} does not exist")
    if not (run_dir / "rounds" / "001.json").is_file():
        raise ValueError(
            "The run has not started round 1: nothing to add to; the run evaluates every problem "
            "of the folder when it gets there"
        )
    if (run_dir / "rounds" / "002.json").exists():
        raise ValueError(
            "Problems can be added only before round 2 starts (its candidate was written for the "
            "problem set of round 1); a new run (a new search.run_dir) can have them"
        )
    storage.validate_paths(config)
    problems = load_problems(config["benchmark"])
    check = resume_check(config)
    elsewhere = [
        line
        for line in check["differences"]
        if not line.startswith((PART_LABELS["benchmark"] + ": ", PART_LABELS["source"] + ": "))
    ]
    if elsewhere:
        raise ValueError(
            "The run's settings, judge or seed changed since it started, so evaluations made now "
            "would not be comparable with its own: " + "; ".join(elsewhere[:10])
        )
    if not check.get("added_problems"):
        raise ValueError(
            "No problem was added to the problem folder since the run started"
            + (
                " (its problem set differs otherwise: "
                + "; ".join(
                    line
                    for line in check["differences"]
                    if line.startswith(PART_LABELS["benchmark"] + ": ")
                )
                + ")"
                if "benchmark" in check["parts"]
                else ""
            )
        )
    state = read_json(run_dir / "run.json")
    candidate = storage.allocate(config, 1, state["id"])  # the existing round 1; checks its origin
    if not (candidate / "source.json").is_file():
        raise ValueError(f"Round 1's harness is not frozen yet: {candidate}; try again shortly")
    storage.verify_source(candidate)
    source = candidate / "src" / "harness.py"
    validate_candidate(source, bundle=True)
    wanted = set(check["added_problems"])  # not empty: refused above
    batch = [problem for problem in problems if problem["id"] in wanted]
    with hold_added_lock(run_dir):
        record = {
            "pid": os.getpid(),
            "started": now(),
            "harness": candidate.name,
            "problems": [problem["id"] for problem in batch],
            "status": "running",
            "runner_sha256": {name: digest(ROOT / name) for name in SOURCES},
        }
        write_json(run_dir / ADDED_FILE, record)
        # Calls that wait to be tried again (a short outage) are listed in <run_dir>/waiting.json;
        # <run_dir>/retry-now makes them try again at once.
        runtime.WAITS.configure(run_dir)
        try:
            print(
                f"Evaluating {len(batch)} added problem(s) for {candidate.name}: "
                + ", ".join(problem["id"] for problem in batch),
                flush=True,
            )
            scores, _ = evaluate_round({"challenger": source}, batch, config, candidate)
        except runtime.Interruption as stop:
            paused = stop.paused if isinstance(stop, RunInterrupted) else []
            interruption = {"kind": stop.kind, "detail": stop.detail, "paused": paused}
            write_json(
                run_dir / ADDED_FILE,
                {**record, "status": "paused", "ended": now(), "interruption": interruption},
            )
            runtime.INTERRUPT.clear()
            return None
        except BaseException as error:
            write_json(
                run_dir / ADDED_FILE,
                {**record, "status": "failed", "ended": now(), "error": str(error)},
            )
            raise
        finally:
            runtime.WAITS.configure(None)
        write_json(
            run_dir / ADDED_FILE,
            {**record, "status": "done", "ended": now(), "scores": shown_record(scores)},
        )
    return record["problems"]


def limits_command(config):
    """The Codex command whose `app-server` reads the weekly limit: the first Codex base model, else
    the judge (always Codex), else a Codex proposer; None without one."""
    for role in ("target", "target2", "judge", "proposer"):
        model = config.get(role)
        if isinstance(model, dict) and model.get("backend", "codex") == "codex":
            return list(model["command"])
    return None


class RunMonitor:
    """<run_dir>/monitor.jsonl while a search runs: a line per shared memory tick (every
    resources.RESOURCE_INTERVAL seconds) with the run's resident memory (RSS): per running
    episode (its sandbox folder's name), the controller (this process and its other children:
    judge and proposer calls) and their sum; the newest Codex weekly-limit reading (refreshed every
    LIMITS_EVERY seconds in a thread of its own; "codex_weekly_at" is when it was read, and it is
    null once older than 3 x LIMITS_EVERY: no stale figure is passed on as current); and the calls
    that wait to be tried again ("waiting", null when none). Also writes
    <run_dir>/limits_baseline.json from the first reading when the run has none. Never fails the
    search."""

    def __init__(self, run_dir, command):
        self.run_dir = Path(run_dir)
        self.command = command
        self.started = time.time()
        self.limit = None
        self.limit_at = None
        self.halt = Event()
        self.thread = None

    def start(self):
        try:
            self.thread = Thread(target=self.read_limits, name="limits", daemon=True)
            self.thread.start()
            resources.SAMPLER.listen(self.sample)
        except Exception as error:  # noqa: BLE001 -- a monitor must never stop the search.
            print(f"Warning: run monitor not started: {error}", file=sys.stderr, flush=True)

    def stop(self):
        try:
            resources.SAMPLER.unlisten(self.sample)
            self.halt.set()  # also ends a reading in progress (its app-server is killed)
            if self.thread is not None:
                self.thread.join(timeout=3)
        except Exception:  # noqa: BLE001, S110
            pass

    def read_limits(self):
        while not self.halt.is_set():
            reading = limits.codex_weekly(self.command, stop=self.halt) if self.command else None
            if reading is not None:
                self.limit, self.limit_at = reading, time.time()
                self.baseline(reading)
            self.halt.wait(max(float(LIMITS_EVERY), 1.0))

    def current_limit(self, now):
        """The newest reading and when it was taken, or (None, None) once it is stale."""
        limit, at = self.limit, self.limit_at
        if limit is None or at is None or now - at > 3 * max(float(LIMITS_EVERY), 1.0):
            return None, None
        return limit, round(at, 1)

    def baseline(self, reading):
        path = self.run_dir / "limits_baseline.json"
        if path.exists():
            return
        try:
            write_json(
                path,
                {
                    "t": round(time.time(), 1),
                    "codex_weekly": reading,
                    "estimated": False,
                    "source": "codex app-server: the first reading of the search started at "
                    + datetime.fromtimestamp(self.started, UTC).isoformat(timespec="seconds"),
                    "run_started": round(self.started, 1),
                },
            )
        except OSError:
            pass

    def sample(self, now, table, children, trackers):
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
        limit, limit_at = self.current_limit(now)
        record = {
            "t": round(now, 1),
            "codex_weekly": limit,
            "codex_weekly_at": limit_at,
            "episodes": episodes,
            "controller_mb": controller,
            "run_total_mb": (
                round(controller + sum(episodes.values()), 1) if controller is not None else None
            ),
            "waiting": runtime.WAITS.summary(),
            "source": "run.py",
        }
        with open(self.run_dir / "monitor.jsonl", "a", encoding="utf-8") as stream:
            stream.write(json.dumps(record) + "\n")


def run_dir_empty(run_dir):
    """Whether a run folder is missing or holds nothing but a lock file left by a refused start."""
    return not run_dir.exists() or all(path.name == LOCK_FILE for path in run_dir.iterdir())


def try_lock(handle):
    """Take the exclusive lock of an open file without waiting; False when another process holds
    it. The operating system releases it when the handle (or the process) goes."""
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


@contextmanager
def run_lock(run_dir):
    """Hold <run_dir>/.lock while a search runs in run_dir: a second search there (a Continue
    clicked twice, the UI and a terminal) stops with an error instead of interleaving its rounds.
    The operating system releases the lock when the process ends, however it ends."""
    run_dir.mkdir(parents=True, exist_ok=True)
    handle = open(run_dir / LOCK_FILE, "a+", encoding="utf-8")  # noqa: SIM115 -- held until exit.
    try:
        if not try_lock(handle):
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


def added_running(run_dir):
    """Whether an add-problems process holds <run_dir>/.added.lock now (nothing is kept)."""
    path = Path(run_dir) / ADDED_LOCK_FILE
    if not path.is_file():
        return False
    with open(path, "a+", encoding="utf-8") as handle:
        return not try_lock(handle)


@contextmanager
def hold_added_lock(run_dir):
    """Hold <run_dir>/.added.lock while add-problems evaluates in run_dir: a second one (and a
    search, which would share waiting.json and the round's folders with it) is refused until it
    ends. The operating system releases the lock when the process ends, however it ends."""
    Path(run_dir).mkdir(parents=True, exist_ok=True)
    path = Path(run_dir) / ADDED_LOCK_FILE
    handle = open(path, "a+", encoding="utf-8")  # noqa: SIM115 -- held until the finally below.
    try:
        if not try_lock(handle):
            raise ValueError(
                f"add-problems is already running in {run_dir} (it holds {path}); it saves what "
                "it finished and can be started again once it has ended"
            )
        handle.seek(0)
        handle.truncate()
        handle.write(f"{os.getpid()}\n")
        handle.flush()
        yield
    finally:
        handle.close()


def run_search(
    config, problems, run_dir, *, resume, stop_after, accept_runner_changes, accept_new_problems
):
    """search() once it holds the run's lock."""
    memory = Path(config["storage"]["memory_dir"])
    answers = Path(config["storage"]["answers_dir"])
    memory.mkdir(parents=True, exist_ok=True)
    answers.mkdir(parents=True, exist_ok=True)
    if resume:
        run_state = resume_state(
            config,
            run_dir,
            accept_runner_changes=accept_runner_changes,
            accept_new_problems=accept_new_problems,
        )
        extend_first_round(config, problems)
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
    (run_dir / PAUSING_FILE).unlink(missing_ok=True)  # one that a killed search left behind
    monitor = RunMonitor(run_dir, limits_command(config))
    # Calls that wait to be tried again (a short outage) are listed in <run_dir>/waiting.json;
    # <run_dir>/retry-now makes them try again at once.
    runtime.WAITS.configure(run_dir)
    monitor.start()
    announce = announce_pausing(run_dir)
    runtime.INTERRUPT.listen(announce)
    try:
        if runtime.INTERRUPT.is_set():  # a Ctrl+C that came before the search got this far
            announce(runtime.INTERRUPT.reason())
        return run_rounds(config, problems, run_dir, run_state, memory)
    finally:
        monitor.stop()
        runtime.WAITS.configure(None)
        runtime.INTERRUPT.unlisten(announce)
        (run_dir / PAUSING_FILE).unlink(missing_ok=True)  # a Stop that came too late to pause
        runtime.INTERRUPT.clear()  # a paused run that is resumed in this process starts clean


def pause_interrupted(config, run_dir, stop):
    """Pause the run after an interruption (usage limit, outage, Stop): paused.json says so, and
    the round in progress, the first one without a result, goes on when the run is resumed."""
    iterations = config["search"]["iterations"]
    unfinished = [i for i in range(1, iterations + 1) if not round_complete(config, i)]
    in_progress = unfinished[0] if unfinished else iterations + 1
    reason = runtime.INTERRUPT.reason() or {"at": now()}
    paused = stop.paused if isinstance(stop, RunInterrupted) else []
    interruption = {"kind": stop.kind, "detail": stop.detail, "at": reason["at"], "paused": paused}
    pause(run_dir, in_progress - 1, iterations, interruption)


def run_rounds(config, problems, run_dir, run_state, memory):
    """run_search's rounds, while the run's monitor records memory and the weekly limit. When the
    run is interrupted (runtime.Interruption: a usage limit, an outage that lasts, Stop) in the
    middle of a round, everything is saved, paused.json says why, and None is returned as for a
    --stop-after pause: --resume goes on with the same round."""
    try:
        return play_rounds(config, problems, run_dir, run_state, memory)
    except runtime.Interruption as stop:
        pause_interrupted(config, run_dir, stop)
        return None
    except KeyboardInterrupt:
        # A second Stop while the run was pausing: the process still ends at once, but the
        # evaluations have saved themselves as paused (Episode.run), so the run is paused all the
        # same: paused.json says so, and --resume goes on from there.
        reason = runtime.INTERRUPT.reason()
        if reason is not None:
            stop = runtime.Interruption(reason["kind"], reason["detail"])
            pause_interrupted(config, run_dir, stop)
        raise


def play_rounds(config, problems, run_dir, run_state, memory):
    """The rounds of run_rounds."""
    iterations = config["search"]["iterations"]
    # The library Start research made, shared across runs: the proposer only reads it.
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
                    memory_margin=config["search"].get("memory_margin", MEMORY_MARGIN),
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
        print(json.dumps(shown_record(result)), flush=True)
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


STOPPING = (
    "Stopping: the work in progress is being saved so that --resume can go on from here. Stop "
    "again to stop at once."
)


@contextmanager
def stop_on_signals(message=STOPPING):
    """While a search (or add-problems, or research) runs, Ctrl+C (SIGINT, which is also the UI's
    Stop), SIGTERM and a closed terminal (SIGHUP) ask it to pause gracefully: runtime.INTERRUPT is
    requested ("stopped"), `message` is printed, the work in progress is saved, and the process
    ends normally; --resume goes on from there. A second Ctrl+C or SIGTERM stops at once, as a
    KeyboardInterrupt does."""
    pressed = []
    hangup = getattr(signal, "SIGHUP", None)  # Windows has none

    def handler(number, frame):
        if pressed and number == hangup:
            return  # a closed terminal says it twice: the kernel, then its shell
        if pressed:
            raise KeyboardInterrupt
        pressed.append(number)
        runtime.INTERRUPT.request(
            "stopped", "you stopped the run (Ctrl+C, Stop, SIGTERM or a closed terminal)"
        )
        runtime.note(message)

    numbers = [signal.SIGINT, signal.SIGTERM]
    # `nohup` ignores SIGHUP on purpose: a run started with it goes on when its terminal closes.
    if hangup is not None and signal.getsignal(hangup) != signal.SIG_IGN:
        numbers.append(hangup)
    previous = {}
    try:
        for number in numbers:
            previous[number] = signal.signal(number, handler)
    except (ValueError, OSError):
        pass  # Not the main thread (a test, a library user): no handlers, the old behaviour.
    try:
        yield
    finally:
        for number, handler_before in previous.items():
            signal.signal(number, handler_before)


# --- Start research: collect papers from scratch (run.py research) -----------------------------

# The proposer's settings that the researcher uses, as request.json records them.
RESEARCHER_KEYS = (
    "backend",
    "command",
    "model",
    "effort",
    "ultracode",
    "reasoning_summary",
    "timeout_seconds",
    "web_search",
    "network",
)
# The placeholders of prompts/research.md; nothing else in it is replaced.
RESEARCH_PLACEHOLDERS = re.compile(r"\{(task|keep_top|papers_dir|date)\}")
# macOS 15 and later: moves files to the user's Trash, from where Finder can put them back.
TRASH = "/usr/bin/trash"
RESEARCH_STOPPING = (
    "Stopping: the research session is being ended; start research again to redo it. Stop again "
    "to stop at once."
)


def research_prompt(task, keep_top, papers, date):
    """prompts/research.md with {task}, {keep_top}, {papers_dir} and {date} filled in, in one
    pass: nothing else in the template changes, and the inserted text is not searched again (a
    task that mentions {date} keeps those words)."""
    values = {"task": task, "keep_top": str(keep_top), "papers_dir": str(papers), "date": date}
    template = (ROOT / "prompts" / "research.md").read_text(encoding="utf-8")
    return RESEARCH_PLACEHOLDERS.sub(lambda found: values[found.group(1)], template)


def papers_files(papers):
    """The files now in the papers folder, as paths relative to it. Hidden files and folders (a
    name that starts with a dot: the .gitkeep, a Finder .DS_Store, a .git folder) are left out."""
    files = []
    for folder, folders, names in os.walk(papers):
        folders[:] = [name for name in folders if not name.startswith(".")]
        files += [
            (Path(folder) / name).relative_to(papers).as_posix()
            for name in names
            if not name.startswith(".")
        ]
    return sorted(files)


def papers_sources(papers):
    """The names at the top of the papers folder other than index.md and hidden ones: one per
    source kept (a paper's PDF, or a folder that holds a paper's HTML page or LaTeX source)."""
    return sorted(
        path.name
        for path in papers.iterdir()
        if not path.name.startswith(".") and path.name.lower() != "index.md"
    )


def move_to_trash(papers, records):
    """Move everything in the papers folder except .gitkeep to the macOS Trash, with one call of
    /usr/bin/trash for all of it; nothing is deleted. When the environment variable MH_TRASH_DIR
    is set (the tests, a demo), the entries go into the folder MH_TRASH_DIR/<records folder name>
    instead. records/trash.json says what was moved, and where to; it is also returned. Raises
    OSError when something could not be moved (the research must not start then)."""
    entries = sorted(path for path in papers.iterdir() if path.name != ".gitkeep")
    folder = os.environ.get("MH_TRASH_DIR")
    destination = Path(folder) / records.name if folder else None
    record = {
        "papers_dir": str(papers),
        "destination": str(destination) if folder else "the macOS Trash",
        "moved": [],
        "kept": [],
        "error": None,
        "at": now(),
    }
    try:
        if entries and folder:
            destination.mkdir(parents=True)
            for path in entries:
                shutil.move(path, destination / path.name)
        elif entries:
            # -s: an exit code that says when a move failed (without it, trash exits 0 anyway).
            done = subprocess.run(
                [TRASH, "-s", *map(str, entries)], capture_output=True, text=True, check=False
            )
            if done.returncode:
                raise OSError(f"{TRASH} exited {done.returncode}: {done.stderr.strip()}")
        left = [path.name for path in entries if os.path.lexists(path)]
        if left:
            raise OSError(f"still in the folder: {', '.join(left)}")
    except OSError as error:
        record["error"] = str(error)
        raise OSError(
            f"Could not move the contents of {papers} to the Trash ({error}); nothing was "
            "deleted, and the research did not start"
        ) from error
    finally:
        record["moved"] = [path.name for path in entries if not os.path.lexists(path)]
        record["kept"] = [".gitkeep"] if (papers / ".gitkeep").exists() else []
        write_json(records / "trash.json", record)
    return record


def researcher_hidden(config):
    """Folders a Claude researcher gets no access to: everything in this project's folder but
    .venv (the code and its compiled files, README.md, the judge, the UI, the tests, the git
    history, prompts, workflows, seeds, and the runs, memory, answers, jobs and papers folders
    there), and wherever the workflow puts them, memory, answers, the problem set, the runs folder
    (every run, and the other research records) and the proposer's hidden folders
    (proposer_hidden). It has no reason to see the problems or this project's files, and must not
    put them in a web query. .venv stays readable: a shell whose PATH starts with .venv/bin must
    still run Python. A hidden folder that holds the papers folder (this project's folder or the
    runs folder may: papers/, runs/smoke/papers) is hidden except for the papers folder, and
    claude_call keeps the session's own working folder open the same way."""
    storage_folders = (config["storage"]["memory_dir"], config["storage"]["answers_dir"])
    hidden = [path for path in ROOT.iterdir() if path.name != ".venv"]
    hidden += proposer_hidden(config)
    hidden += [Path(folder) for folder in (*storage_folders, config["benchmark"]["path"]) if folder]
    hidden.append(Path(config["search"]["run_dir"]).parent)
    return runtime.hidden_paths(hidden, config["proposer"]["papers_dir"])


def session_warnings(call):
    """What the researcher's call recorded in its warnings.json (runtime), in words for
    result.json: background work that was killed before it finished (what it had not done is lost,
    although the session ended with a success), and the names of its other warnings."""
    path = call / "warnings.json"
    recorded = runtime.read_json(path) if path.is_file() else {}
    recorded = recorded if isinstance(recorded, dict) else {}
    warnings = [
        f"the CLI ended background work that was still running ({line.strip()}); what it had not "
        "finished is lost"
        for line in recorded.get("background_tasks_ended") or []
    ]
    if recorded.get("killed_tasks"):
        killed = ", ".join(map(str, recorded["killed_tasks"]))
        warnings.append(f"background tasks were killed before they finished: {killed}")
    # result_events only says that the session woke again for its background work.
    others = sorted(set(recorded) - {"background_tasks_ended", "killed_tasks", "result_events"})
    if others:
        warnings.append(f"the session recorded these warnings too: {', '.join(others)}; see {path}")
    return warnings


def research_job(config, *, task=None, keep_top=10, config_path=None):
    """`run.py research`: collect papers from scratch before a search. One session of the
    researcher (the proposer's settings: backend, model, effort, ultracode, web search, network)
    gets prompts/research.md: search for others' work on `task`, keep the best `keep_top` sources
    in the papers folder (proposer.papers_dir) and write index.md there.

    First, everything in the papers folder except .gitkeep is moved to the Trash (move_to_trash;
    never deleted). The records are in <the folder that holds search.run_dir>/research/<local
    date and time>/: request.json (what was asked), trash.json (what was moved), call-001/ (the
    call's own records; its prompt.txt is exactly the text sent), work/ (the session's working
    folder; its research.json repeats the request) and result.json (status complete, paused or
    failed, the warnings, the session's final message and the files now in the papers folder).
    Only the papers folder is writable.

    An interruption (the usage limit, an outage that lasts, Stop) pauses it: result.json says
    why. The session cannot be continued, so starting research again redoes it; the papers folder
    keeps what was downloaded so far. A session that ends with nothing in the papers folder has
    failed; one that collected something is complete, and what looks wrong (no index.md, more
    sources than asked for, background work killed before it finished, a deleted .gitkeep, which
    is put back) is a warning. Returns the exit code: 0 when complete or paused, 1 when it failed.
    What makes it impossible to start (no papers folder set, no researcher command) raises before
    anything is moved."""
    researcher = config["proposer"]
    if not researcher["papers_dir"]:
        raise ValueError("Set proposer.papers_dir: research collects the papers into that folder")
    papers = Path(researcher["papers_dir"])
    if papers.exists() and not papers.is_dir():
        raise ValueError(f"proposer.papers_dir is not a folder: {papers}")
    if not (task or "").strip():
        task = (ROOT / "prompts" / "research_task.md").read_text(encoding="utf-8")
    task = task.strip()
    backend = researcher.get("backend", "codex")
    if backend == "claude":
        check_claude_target(researcher, "proposer")
    if not shutil.which(researcher["command"][0]):
        raise ValueError(f"Executable not found for proposer: {researcher['command'][0]}")
    folder = Path(config["search"]["run_dir"]).parent / "research"
    if folder.is_relative_to(papers):
        raise ValueError(f"The research records ({folder}) cannot be inside proposer.papers_dir")
    started = datetime.now()  # local time: the name of the records folder and the prompt's {date}
    while (folder / started.strftime("%Y-%m-%d_%H-%M-%S")).exists():
        time.sleep(0.25)  # a research started in this same second: wait for the next one
        started = datetime.now()
    date, records = started.strftime("%Y-%m-%d"), folder / started.strftime("%Y-%m-%d_%H-%M-%S")
    ultracode = researcher.get("ultracode", False)
    prompt = research_prompt(task, keep_top, papers, date)
    if ultracode:
        # The keyword on its own first line is what turns ultracode on, as for the proposer.
        prompt = f"ultracode\n\n{prompt}"
    request = {
        "task": task,
        "keep_top": keep_top,
        "papers_dir": str(papers),
        "date": date,
        "researcher": {key: researcher[key] for key in RESEARCHER_KEYS if key in researcher},
        "config": str(config_path) if config_path else None,
        "started_at": now(),
        "pid": os.getpid(),
    }
    # The papers folder first: when it cannot be made, no records folder is left without a result.
    papers.mkdir(parents=True, exist_ok=True)
    records.mkdir(parents=True)

    def finish(status, **fields):
        """result.json: how the research ended, and the files now in the papers folder."""
        result = {"status": status, **fields, "files": papers_files(papers), "finished_at": now()}
        write_json(records / "result.json", result)
        return result

    call = records / "call-001"
    runtime.WAITS.configure(records)  # waiting.json and retry-now there, as for a search
    try:
        write_json(records / "request.json", request)
        print(
            f"Research: {researcher['model']} ({backend}, effort {researcher['effort']}"
            + (", ultracode on" if ultracode else "")
            + f") keeps the top {keep_top} sources in {papers}.\nTask: {task}\nRecords: {records}",
            flush=True,
        )
        runtime.INTERRUPT.check()  # stopped already: nothing is moved
        trash = move_to_trash(papers, records)
        print(
            f"Moved to {trash['destination']}: {', '.join(trash['moved'])}."
            if trash["moved"]
            else f"Nothing to move to the Trash: {papers} is empty.",
            flush=True,
        )
        work = records / "work"
        work.mkdir()
        # The request again, in the session's working folder (the stand-ins in tests/ know a
        # research session by this file, as they know a proposer's by context.json).
        write_json(
            work / "research.json",
            {key: request[key] for key in ("task", "keep_top", "papers_dir", "date")},
        )
        print(
            f"The researcher session starts; the prompt sent: {call / 'prompt.txt'}. It runs with "
            "the proposer's settings and confinement, so the runtime's own messages below call it "
            "the proposer.",
            flush=True,
        )
        access = Access(write=(str(papers),), network=researcher["network"])
        if backend == "claude":
            claude_call(
                researcher,
                prompt,
                call,
                work,
                role="proposer",
                access=access,
                deny_read=researcher_hidden(config),
                ultracode=ultracode,
            )
        else:
            codex_call(
                researcher,
                prompt,
                call,
                work,
                role="proposer",
                access=access,
                sandbox=config["search"]["sandbox"],
            )
    except (runtime.Interruption, KeyboardInterrupt) as stop:
        if isinstance(stop, runtime.Interruption):
            kind, why = stop.kind, stop.detail or stop.kind
        else:
            kind, why = "stopped", "you stopped it at once (a second Stop)"
        finish("paused", kind=kind, reason=why)
        print(
            f"Research paused: {why}. Start research again to redo it; {papers} keeps what was "
            "downloaded so far.",
            flush=True,
        )
        return 0
    except (OSError, ValueError, subprocess.SubprocessError, InfrastructureError) as error:
        finish("failed", error=str(error))
        print(f"Research failed: {error}", file=sys.stderr, flush=True)
        return 1
    finally:
        runtime.WAITS.configure(None)
        runtime.INTERRUPT.clear()  # a later research or search in this process starts clean
    # The session's final message, in the log and in result.json: it says what the researcher did,
    # or why it stopped short.
    answer = call / "response.txt"
    message = answer.read_text(encoding="utf-8", errors="replace") if answer.is_file() else ""
    print(f"The researcher's final message ({answer}):\n{message.strip()}", flush=True)
    warnings = session_warnings(call)
    if ".gitkeep" in trash.get("kept", []) and not (papers / ".gitkeep").exists():
        papers.mkdir(parents=True, exist_ok=True)
        (papers / ".gitkeep").write_text("", encoding="utf-8")  # git keeps the empty folder by it
        warnings.append(f"the researcher deleted {papers / '.gitkeep'}; it was put back (empty)")
    index = papers / "index.md"
    files = papers_files(papers)
    others = [name for name in files if name.lower() != "index.md"]
    fields = {"final_message": message, "response": str(answer)}
    if not files:
        # Nothing at all was collected: the research did not do its work, whatever the session's
        # result said (the CLI may have ended it while its background work was still running).
        error = f"the researcher collected nothing: {papers} holds no files"
        finish("failed", error=error, warnings=warnings, **fields)
        for warning in warnings:
            print(f"Warning: {warning}.", file=sys.stderr, flush=True)
        print(f"Research failed: {error}.", file=sys.stderr, flush=True)
        return 1
    if not index.is_file():
        warnings.append(f"the researcher wrote no index.md in {papers}")
    sources = papers_sources(papers)
    if len(sources) > keep_top:
        warnings.append(
            f"{papers} holds {len(sources)} entries besides index.md, more than the top "
            f"{keep_top} asked for: {', '.join(sources)}"
        )
    index_path = str(index) if index.is_file() else None
    finish("complete", index=index_path, warnings=warnings, **fields)
    for warning in warnings:
        print(f"Warning: {warning}.", file=sys.stderr, flush=True)
    print(
        f"Research complete: {papers} holds "
        + (
            f"index.md and {len(others)} other file(s)."
            if index.is_file()
            else f"{len(others)} file(s) and no index.md."
        ),
        flush=True,
    )
    return 0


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
    for name in ("check", "search", "solve", "judge", "add-problems", "research"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=Path, default=ROOT / "workflows" / "workflow.yaml")
        if name == "research":
            command.add_argument(
                "--task", help="what to search for (default: the text of prompts/research_task.md)"
            )
            command.add_argument(
                "--keep-top",
                type=positive,
                default=10,
                metavar="N",
                help="how many sources (papers and libraries together) to keep (default 10)",
            )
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
                help="with --resume: continue although the runner code (run.py, runtime.py, "
                "storage.py, resources.py, limits.py, appserver.py, goal.py) changed (earlier "
                "rounds were evaluated with the old code)",
            )
            command.add_argument(
                "--accept-new-problems",
                action="store_true",
                help="with --resume: continue although problem files were added to the problem "
                "folder since the run started; round 1 evaluates them too (only before round 2; "
                "`add-problems` can evaluate them while the run goes on)",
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
        if args.command == "research":
            # It needs only the researcher (the proposer's settings) and the papers folder.
            with stop_on_signals(RESEARCH_STOPPING):
                return research_job(
                    config,
                    task=args.task,
                    keep_top=args.keep_top,
                    config_path=args.config.resolve(),
                )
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
                "Base models: "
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
            if args.accept_new_problems and not args.resume:
                raise ValueError("--accept-new-problems needs --resume")
            with stop_on_signals():
                best = search(
                    config,
                    resume=args.resume,
                    stop_after=args.stop_after,
                    accept_runner_changes=args.accept_runner_changes,
                    accept_new_problems=args.accept_new_problems,
                )
            if best is None:
                paused = read_json(Path(config["search"]["run_dir"]) / "paused.json")
                config_path = shlex.quote(str(args.config.resolve()))
                resume = f"run.py search --resume --config {config_path}"
                if paused["reason"] == "interrupted":
                    why = paused["interruption"]
                    print(
                        f"Paused (interrupted: {why['detail'] or why['kind']}). "
                        f"Everything is saved. Resume with: {resume}",
                        flush=True,
                    )
                else:
                    print(
                        f"Paused after round {paused['after_round']} of {paused['iterations']}. "
                        f"Continue with: {resume}",
                        flush=True,
                    )
        elif args.command == "add-problems":
            with stop_on_signals():
                evaluated = add_problems(config)
            if evaluated is None:
                added = read_json(Path(config["search"]["run_dir"]) / ADDED_FILE)
                why = added["interruption"]
                print(
                    f"Paused (interrupted: {why['detail'] or why['kind']}). Everything finished is "
                    "saved; run add-problems again to continue with the rest.",
                    flush=True,
                )
            else:
                print(
                    f"Evaluated {len(evaluated)} added problem(s): {', '.join(evaluated)}. "
                    "Continue the run with: run.py search --resume --accept-new-problems "
                    "[--accept-runner-changes] --config " + shlex.quote(str(args.config.resolve())),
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
            # A call that waits to be tried again (a short outage) is listed in
            # <output>/waiting.json; <output>/retry-now makes it try again at once.
            runtime.WAITS.configure(output)
            try:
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
            finally:
                runtime.WAITS.configure(None)
            print(json.dumps(shown_record(result)))
            if result["status"] == "paused":
                pause_reason = result["pause"]
                print(
                    f"Interrupted ({pause_reason['detail'] or pause_reason['kind']}): `solve` "
                    f"saved its state in {output} but cannot go on from it; run it again.",
                    file=sys.stderr,
                )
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
    except runtime.Interruption as error:
        # Only `judge` gets here (search, add-problems and research pause instead; solve returns
        # a record).
        print(f"Interrupted ({error}); nothing was saved to continue from.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print(
            "Interrupted. Completed evaluations are preserved; search supports --resume.",
            file=sys.stderr,
        )
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
