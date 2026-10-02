"""Run the YAML-configured TCS meta-harness workflow."""

from __future__ import annotations

import argparse
import ast
import csv
import json
import math
import os
import random
import shutil
import subprocess
import sys
import uuid
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from threading import Event

import yaml

import research
import storage
from research import digest
from runtime import (
    ROOT,
    InfrastructureError,
    bundle_hashes,
    check_claude_target,
    codex_call,
    execute,
    read_json,
    run_harness,
    source_hashes,
    write_json,
)


def number(value, name, *, integer=False, minimum=0):
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value < minimum
        or (integer and not isinstance(value, int))
    ):
        raise ValueError(
            f"{name} must be a finite {'integer' if integer else 'number'} >= {minimum}"
        )


def load_config(path):
    path = path.resolve()
    config = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(config, dict):
        raise TypeError("Workflow YAML must be a mapping")
    # This is intentionally not a general workflow engine.
    if config.pop("workflow", None) != ["sample", "propose", "evaluate", "select"]:
        raise ValueError("workflow must be [sample, propose, evaluate, select], in that order")
    allowed = {
        "benchmark": {
            "path",
            "id_column",
            "problem_column",
            "batch_size",
            "seed",
        },
        "search": {"iterations", "run_dir", "evaluation_workers"},
        "storage": {"memory_dir", "answers_dir"},
        "proposer": {
            "command",
            "model",
            "effort",
            "reasoning_summary",
            "timeout_seconds",
            "windows_sandbox",
            "papers_dir",
            "web_search",
        },
        "target": {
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
        },
        "limits": {"max_calls", "problem_timeout_seconds"},
        "judge": {"python", "config", "backend", "timeout_seconds", "args"},
    }
    if config.get("limits") is None:
        config["limits"] = {}
    if set(config) != set(allowed):
        raise ValueError(f"Expected configuration sections: {', '.join(allowed)}")
    for section, keys in allowed.items():
        if not isinstance(config[section], dict) or set(config[section]) - keys:
            raise ValueError(f"Unknown setting in [{section}]")

    def resolve(value):
        return str((path.parent / value).resolve()) if value else ""

    for section, key in (
        ("benchmark", "path"),
        ("search", "run_dir"),
        ("judge", "config"),
        ("storage", "memory_dir"),
        ("storage", "answers_dir"),
    ):
        config[section][key] = resolve(config[section][key])
    for role in ("proposer", "target"):
        model = config[role]
        backend = model.setdefault("backend", "claude") if role == "target" else "codex"
        if backend not in {"codex", "claude"}:
            raise ValueError("target.backend must be claude or codex")
        if backend == "claude":
            model.setdefault("model", "claude-opus-5-5")
            model.setdefault("effort", "high")
        for key in ("model", "effort"):
            if not isinstance(model.get(key), str) or not model[key].strip():
                raise ValueError(f"Set {role}.{key}")
        if backend == "claude" and model["effort"] not in {
            "low",
            "medium",
            "high",
            "xhigh",
            "max",
        }:
            raise ValueError("Claude effort must be low, medium, high, xhigh, or max")
        model.setdefault("command", [backend])
        if (
            not isinstance(model["command"], list)
            or not model["command"]
            or any(not isinstance(p, str) or not p for p in model["command"])
        ):
            raise ValueError(f"{role}.command must be a nonempty argument array")
        if "/" in model["command"][0] or "\\" in model["command"][0]:
            model["command"][0] = resolve(model["command"][0])
        model.setdefault("timeout_seconds", 0)
        number(model["timeout_seconds"], f"{role}.timeout_seconds")
        model.setdefault("reasoning_summary", "auto")
        if model["reasoning_summary"] not in ("auto", "concise", "detailed", "none"):
            raise ValueError(f"{role}.reasoning_summary must be auto, concise, detailed, or none")
        if backend == "claude":
            if "windows_sandbox" in model:
                raise ValueError("target.windows_sandbox applies only to the Codex backend")
            if model["reasoning_summary"] not in ("auto", "none"):
                raise ValueError("Claude reasoning_summary supports auto or none (capture only)")
            model.setdefault("shell", False)
            if not isinstance(model["shell"], bool):
                raise TypeError("target.shell must be true or false")
        else:
            if "shell" in model:
                raise ValueError("target.shell applies only to the Claude backend")
            model.setdefault("windows_sandbox", "unelevated")
            if model["windows_sandbox"] not in ("unelevated", "elevated"):
                raise ValueError(f"Invalid {role}.windows_sandbox")
        model.setdefault("web_search", "disabled" if role == "proposer" else "live")
        if model["web_search"] not in ("disabled", "live"):
            raise ValueError(f"{role}.web_search must be disabled or live")
    config["target"].setdefault("tools", True)
    if not isinstance(config["target"]["tools"], bool):
        raise TypeError("target.tools must be true or false")
    proposer = config["proposer"]
    proposer.setdefault("papers_dir", "")
    if not isinstance(proposer["papers_dir"], str):
        raise TypeError("proposer.papers_dir must be a path or empty string")
    proposer["papers_dir"] = (
        resolve(proposer["papers_dir"]) if proposer["papers_dir"].strip() else ""
    )
    number(config["search"]["iterations"], "search.iterations", integer=True, minimum=1)
    config["search"].setdefault("evaluation_workers", 1)
    number(
        config["search"]["evaluation_workers"], "search.evaluation_workers", integer=True, minimum=1
    )
    for key in ("max_calls", "problem_timeout_seconds"):
        config["limits"].setdefault(key, 0)
        number(config["limits"][key], f"limits.{key}", integer=key == "max_calls")
    benchmark = config["benchmark"]
    benchmark.setdefault("id_column", "id")
    benchmark.setdefault("problem_column", "problem_statement")
    benchmark.setdefault("seed", 42)
    number(benchmark["seed"], "benchmark.seed", integer=True)
    number(benchmark["batch_size"], "benchmark.batch_size", integer=True, minimum=1)
    judge = config["judge"]
    judge["python"] = resolve(judge["python"]) if judge.get("python") else sys.executable
    if judge["backend"] not in ("codex", "openai"):
        raise ValueError("judge.backend must be codex or openai")
    judge.setdefault("timeout_seconds", 0)
    number(judge["timeout_seconds"], "judge.timeout_seconds")
    judge.setdefault("args", [])
    flags = {
        "--model",
        "--reasoning-effort",
        "--correctness-model",
        "--correctness-reasoning-effort",
        "--scope-model",
        "--scope-reasoning-effort",
        "--timeout-seconds",
        "--correctness-timeout-seconds",
        "--scope-timeout-seconds",
        "--max-repair-rounds",
        "--codex-executable",
    }
    if (
        not isinstance(judge["args"], list)
        or any(not isinstance(a, str) for a in judge["args"])
        or len(judge["args"]) % 2
        or any(a not in flags for a in judge["args"][::2])
    ):
        raise ValueError(
            "judge.args must contain supported model/effort/timeout/repair/executable flag-value pairs"
        )
    # Otherwise the external YAML's short model timeout would silently remain active.
    if "--timeout-seconds" not in judge["args"][::2]:
        judge["args"] += ["--timeout-seconds", "none"]
    storage.validate_paths(config)
    return config


def load_problems(config):
    path = Path(config["path"])
    with path.open(encoding="utf-8-sig", newline="") as stream:
        if path.suffix.lower() == ".csv":
            rows = list(csv.DictReader(stream))
        elif path.suffix.lower() == ".jsonl":
            rows = [json.loads(line) for line in stream if line.strip()]
        else:
            raise ValueError("Benchmark must be CSV or JSONL")
    problems, seen, folders = [], set(), set()
    for row in rows:
        if not isinstance(row, dict):
            raise TypeError("Each benchmark row must be an object")
        identifier, statement = row.get(config["id_column"]), row.get(config["problem_column"])
        if (
            isinstance(identifier, bool)
            or not isinstance(identifier, (str, int))
            or not str(identifier).strip()
            or str(identifier) in seen
        ):
            raise ValueError(f"Missing or duplicate problem ID: {identifier}")
        if not isinstance(statement, str) or not statement.strip():
            raise ValueError(f"Empty problem statement: {identifier}")
        folder = storage.problem_folder(str(identifier)).casefold()
        if folder in folders:
            raise ValueError(f"Problem IDs collide on a case-insensitive filesystem: {identifier}")
        folders.add(folder)
        seen.add(str(identifier))
        problems.append({"id": str(identifier), "problem_statement": statement})
    if not problems:
        raise ValueError("Benchmark is empty")
    if config["batch_size"] > len(problems):
        raise ValueError("benchmark.batch_size exceeds the number of benchmark problems")
    return problems


def sample_batch(problems, config, iteration):
    # A separate deterministic draw per round; overlap across rounds is allowed.
    return random.Random(f"{config['seed']}:{iteration}").sample(problems, config["batch_size"])


def preflight(config, *, judge=True):
    if judge:
        for section, key in (("benchmark", "path"), ("judge", "config")):
            if not config[section][key]:
                raise ValueError(f"Set {section}.{key} in your workflow YAML before running")
    if config["target"]["backend"] == "claude":
        check_claude_target(config["target"])
    for role in ("proposer", "target") if judge else ("target",):
        if not shutil.which(config[role]["command"][0]):
            raise ValueError(f"Executable not found for {role}: {config[role]['command'][0]}")
    if judge:
        research.paper_hashes(config["proposer"], Path(config["search"]["run_dir"]))
        if not Path(config["judge"]["config"]).is_file():
            raise ValueError("Judge configuration not found")
        result = subprocess.run(
            [config["judge"]["python"], str(ROOT / "judge" / "run.py"), "judge", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=30,
            check=False,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        if result.returncode:
            raise ValueError(f"Judge CLI unavailable: {result.stderr}")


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


def judge_proof(config, problem, proof, directory, *, cancel_event=None):
    attempt = fresh_attempt(directory, "judge")
    artifacts = attempt / "artifacts"
    command = [
        config["python"],
        str(ROOT / "judge" / "run.py"),
        "judge",
        "--problem",
        str(problem),
        "--proof",
        str(proof),
        "--config",
        config["config"],
        "--backend",
        config["backend"],
        *config["args"],
        "--run-dir",
        str(artifacts),
    ]
    try:
        execute(
            command,
            attempt,
            cwd=directory,
            timeout=config["timeout_seconds"],
            cancel_event=cancel_event,
        )
        result = read_json(artifacts / "result.json")
        if result.get("outcome_kind") != "SCORED" or result.get("score") not in (0, 0.5, 1):
            raise ValueError("Judge did not return a valid score")
        return {
            "score": result["score"],
            "category": result["category"],
            "judge_dir": str(artifacts),
        }
    except (OSError, ValueError, KeyError, InfrastructureError, subprocess.TimeoutExpired) as error:
        write_json(attempt / "error.json", {"error": str(error)})
        raise InfrastructureError(f"Judge failed; resume to retry. See {attempt}") from error


def evaluate_problem(source, problem, config, directory, *, cancel_event=None):
    if cancel_event is not None and cancel_event.is_set():
        raise InfrastructureError("Evaluation cancelled")
    directory.mkdir(parents=True, exist_ok=True)
    if (directory / "result.json").exists():
        return read_json(directory / "result.json")
    statement = directory / "problem.md"
    statement.write_text(problem["problem_statement"], encoding="utf-8")
    if (directory / "solver.json").exists():
        solver = read_json(directory / "solver.json")
    else:
        attempt = fresh_attempt(directory, "solver")
        solver = run_harness(
            source,
            problem["problem_statement"],
            config["target"],
            config["limits"],
            attempt,
            cancel_event=cancel_event,
        )
        if solver["status"] == "infrastructure_error":
            raise InfrastructureError(f"Target failed; resume to retry. {solver['error']}")
        solver["directory"] = str(attempt)
        write_json(directory / "solver.json", solver)
    if solver["status"] == "ok":
        shutil.copyfile(Path(solver["directory"]) / "proof.md", directory / "solution.md")
        result = judge_proof(
            config["judge"],
            statement,
            Path(solver["directory"]) / "proof.md",
            directory,
            cancel_event=cancel_event,
        )
    else:
        result = {"score": 0, "category": "HARNESS_FAILURE", "error": solver.get("error")}
    result = {**result, "id": problem["id"], "calls": solver["calls"]}
    write_json(directory / "result.json", result)
    return result


def evaluate_round(sources, batch, config, directory):
    """One bounded pool for all (harness, problem) pairs, with separate artifacts."""
    expected = {
        role: read_json(source.parent.parent / "source.json")["files"]
        for role, source in sources.items()
    }
    if any(source_hashes(source.parent) != expected[role] for role, source in sources.items()):
        raise ValueError("Candidate source changed since it was frozen")
    results = {role: [None] * len(batch) for role in sources}
    jobs = [(role, index, problem) for role in sources for index, problem in enumerate(batch)]

    def evaluate(job, cancel_event=None):
        role, index, problem = job
        print(f"  {role} problem {index + 1}/{len(batch)}: {problem['id']}", flush=True)
        problem_dir = sources[role].parent.parent / storage.problem_folder(problem["id"])
        identity = problem_dir / "problem.json"
        if identity.exists() and read_json(identity) != {"id": problem["id"]}:
            raise ValueError("Problem directory belongs to a different ID")
        write_json(identity, {"id": problem["id"]})
        # A new record for every comparison, even when this problem was seen before.
        episode = problem_dir / f"evaluation_{directory.name}_{role}"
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
    if workers == 1:
        for job in jobs:
            results[job[0]][job[1]] = evaluate(job)
    else:
        cancel = Event()
        pool = ThreadPoolExecutor(max_workers=min(workers, len(jobs)))
        pending, remaining = {}, iter(jobs)
        try:
            while True:
                # Submit only available slots: a failure must not start a queued backlog.
                while len(pending) < workers:
                    job = next(remaining, None)
                    if job is None:
                        break
                    pending[pool.submit(evaluate, job, cancel)] = job
                if not pending:
                    break
                done, _ = wait(pending, return_when=FIRST_COMPLETED)
                for future in done:
                    role, index, _ = pending.pop(future)
                    results[role][index] = future.result()
        except BaseException:
            cancel.set()
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)
    if any(source_hashes(source.parent) != expected[role] for role, source in sources.items()):
        raise ValueError("Candidate source changed during evaluation")
    return {
        role: {
            "mean_score": sum(r["score"] for r in records) / len(records),
            "direct_pass_rate": sum(r["score"] == 1 for r in records) / len(records),
            "repaired_pass_rate": sum(r["score"] == 0.5 for r in records) / len(records),
            "mean_calls": sum(r["calls"] for r in records) / len(records),
            "problems": len(records),
        }
        for role, records in results.items()
    }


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
        ignore=lambda directory, names: [".work"] if Path(directory) == source.parent else [],
    )
    write_json(
        destination / "manifest.json",
        {
            "iteration": winner,
            "harness": candidate.name,
            "files": source_hash,
            "selected_after_round": rounds[-1]["iteration"],
            "target": config["target"],
            "limits": config["limits"],
            "selection": "Paired mean score on each round's fresh batch; ties keep the incumbent. See rounds.json; no held-out evaluation.",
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


def propose(config, candidate, workspace, instructions):
    attempt = fresh_attempt(candidate, "proposal")
    student = {
        key: config["target"][key]
        for key in ("backend", "model", "effort", "tools", "shell", "web_search", "timeout_seconds")
        if key in config["target"]
    }
    prompt = instructions + (
        f"\nStudent settings: {json.dumps(student)}\n"
        f"Per-problem limits: {json.dumps(config['limits'])}\n"
    )
    researching = research.enabled(config["proposer"])
    if researching:
        prompt += research.begin(attempt, workspace, config["proposer"])
    status = "failed_or_interrupted"
    try:
        for name in ("src", "rationale.md"):
            if (workspace / name).exists():
                (workspace / name).replace(attempt / f"previous-{name}")
        (workspace / "src").mkdir()
        codex_call(config["proposer"], prompt, attempt, workspace, proposer=True)
        if not (workspace / "src" / "harness.py").is_file():
            raise InfrastructureError("Proposer did not create harness.py")
        if (workspace / "rationale.md").is_file():
            shutil.copyfile(workspace / "rationale.md", candidate / "rationale.md")
        # Commit last: an interrupted copy must not become an evaluated candidate.
        if (workspace / "src" / ".work").exists() or (workspace / "src" / ".work").is_symlink():
            raise ValueError(
                "src/.work is reserved for runtime scratch; do not include it in proposals"
            )
        bundle_hashes(workspace / "src")  # Reject links before copying.
        temporary = attempt / "frozen-src"
        shutil.copytree(workspace / "src", temporary, ignore=shutil.ignore_patterns("__pycache__"))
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


def search(config, *, resume=False):
    storage.validate_paths(config)
    problems = load_problems(config["benchmark"])
    run_dir = Path(config["search"]["run_dir"])
    memory = Path(config["storage"]["memory_dir"])
    answers = Path(config["storage"]["answers_dir"])
    memory.mkdir(parents=True, exist_ok=True)
    answers.mkdir(parents=True, exist_ok=True)
    papers = research.paper_hashes(config["proposer"], run_dir)
    identity = {
        "config": config,
        "benchmark_sha256": digest(Path(config["benchmark"]["path"])),
        "judge_config_sha256": digest(Path(config["judge"]["config"])),
        "judge_sha256": {
            "runner": digest(ROOT / "judge" / "run.py"),
            "source": bundle_hashes(ROOT / "judge" / "src" / "harness_eval"),
            "prompts": bundle_hashes(ROOT / "judge" / "prompts"),
        },
        "paper_sha256": papers,
        "answers_sha256": storage.reference_hashes(answers),
        "source_sha256": {
            n: digest(ROOT / n)
            for n in (
                "run.py",
                "runtime.py",
                "research.py",
                "storage.py",
                "prompts/proposer.md",
                "prompts/research.md",
            )
        },
    }
    if resume:
        if (
            not (run_dir / "run.json").is_file()
            or read_json(run_dir / "run.json").get("identity") != identity
        ):
            raise ValueError(
                "Resume requires unchanged configuration, benchmark, answers, papers, "
                "judge source/config/prompts, and runner/prompts"
            )
    else:
        if run_dir.exists() and any(run_dir.iterdir()):
            raise ValueError("Run directory is not empty; use --resume or a different run_dir")
        run_dir.mkdir(parents=True, exist_ok=True)
        write_json(
            run_dir / "run.json",
            {
                "id": uuid.uuid4().hex,
                "identity": identity,
                "initial_memory": storage.reference_hashes(memory),
            },
        )
    run_state = read_json(run_dir / "run.json")
    for name, expected in run_state["initial_memory"].items():
        if not (memory / name).is_file() or digest(memory / name) != expected:
            raise ValueError(f"Pre-existing memory changed during this run: {name}")
    research.prepare_papers(config["proposer"], papers, run_dir)
    workspace = run_dir / "workspace"
    workspace.mkdir(exist_ok=True)
    instructions = (ROOT / "prompts" / "proposer.md").read_text(encoding="utf-8")
    if research.enabled(config["proposer"]):
        research_report(run_dir, workspace)
    print(
        f"Benchmark: {len(problems)} problems; fresh batch per round: {config['benchmark']['batch_size']}",
        flush=True,
    )
    incumbent = None
    for iteration in range(1, config["search"]["iterations"] + 1):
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
            if not source.exists():
                # Refresh the proposer copy on every attempt; evaluate the saved batch only.
                write_json(workspace / "current_batch.json", batch)
                write_json(
                    workspace / "context.json",
                    {
                        "iteration": iteration,
                        "harness": candidate.name,
                        "incumbent": storage.candidate(config, incumbent).name
                        if incumbent
                        else None,
                        **config["storage"],
                    },
                )
                if papers:
                    shutil.copytree(run_dir / "papers", workspace / "papers", dirs_exist_ok=True)
                propose(config, candidate, workspace, instructions)
            # The proposer has seen the batch; freeze its candidate before evaluation.
            write_json(candidate / "source.json", {"files": source_hashes(source.parent)})
            try:
                validate_candidate(source, bundle=True)
            except (OSError, ValueError, SyntaxError) as error:
                write_json(
                    candidate / "result.json",
                    {
                        "iteration": iteration,
                        "harness": candidate.name,
                        "status": "invalid",
                        "error": str(error),
                        "incumbent": incumbent,
                        "winner": incumbent,
                        "incumbent_harness": storage.candidate(config, incumbent).name
                        if incumbent
                        else None,
                        "winner_harness": storage.candidate(config, incumbent).name
                        if incumbent
                        else None,
                    },
                )
            else:
                sources = {"challenger": source}
                if incumbent is not None:
                    sources["incumbent"] = (
                        storage.candidate(config, incumbent) / "src" / "harness.py"
                    )
                scores = evaluate_round(sources, batch, config, candidate)
                challenger_scores, incumbent_scores = scores["challenger"], scores.get("incumbent")
                difference = None
                if incumbent_scores is not None:
                    difference = challenger_scores["mean_score"] - incumbent_scores["mean_score"]
                winner = iteration if incumbent is None or difference > 0 else incumbent
                write_json(
                    candidate / "result.json",
                    {
                        "iteration": iteration,
                        "harness": candidate.name,
                        "status": "complete",
                        "incumbent": incumbent,
                        "winner": winner,
                        "incumbent_harness": storage.candidate(config, incumbent).name
                        if incumbent
                        else None,
                        "winner_harness": storage.candidate(config, winner).name,
                        "challenger_scores": challenger_scores,
                        "incumbent_scores": incumbent_scores,
                        "mean_difference": difference,
                    },
                )
        result = read_json(candidate / "result.json")
        incumbent = result["winner"]
        # Artifacts already live in shared memory; no second history copy is needed.
        export_incumbent(run_dir, config)
        print(json.dumps(result), flush=True)
    best = run_dir / "best" / "harness.py"
    if not best.is_file():
        raise ValueError(
            "No valid candidate completed evaluation; inspect memory/harness*/result.json"
        )
    print(f"Exported harness: {best}", flush=True)
    return best


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("check", "search", "solve"):
        command = commands.add_parser(name)
        command.add_argument("--config", type=Path, default=ROOT / "workflows" / "workflow.yaml")
        if name == "search":
            command.add_argument("--resume", action="store_true")
        if name == "solve":
            for flag in ("harness", "problem", "output"):
                command.add_argument(f"--{flag}", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        preflight(config, judge=args.command != "solve")
        if args.command == "check":
            problems = load_problems(config["benchmark"])
            print(
                f"Configuration OK: {len(problems)} benchmark problems; fresh batches of {config['benchmark']['batch_size']}."
            )
            print(
                "Judge CLI imports. No model calls; authentication, model access, tools, and PDF conversion NOT tested."
            )
        elif args.command == "search":
            search(config, resume=args.resume)
        else:
            validate_candidate(args.harness)
            problem = args.problem.read_text(encoding="utf-8")
            if not problem.strip():
                raise ValueError("Empty problem")
            output = args.output.resolve()
            if output.exists() and any(output.iterdir()):
                raise ValueError("Output directory must be new or empty")
            result = run_harness(args.harness, problem, config["target"], config["limits"], output)
            print(json.dumps(result))
            if result["status"] != "ok":
                return 1
            print(f"Proof: {output / 'proof.md'}")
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
