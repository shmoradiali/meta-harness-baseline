"""Plain filesystem memory: immutable source bundles and append-only evaluations."""

import hashlib
import re
from pathlib import Path
from urllib.parse import quote

from runtime import ROOT, bundle_hashes, read_json, source_hashes, write_json


def validate_paths(config):
    paths = [Path(config["search"]["run_dir"])]
    paths += [Path(config["storage"][key]) for key in ("memory_dir", "answers_dir")]
    if config["proposer"]["papers_dir"]:
        paths.append(Path(config["proposer"]["papers_dir"]))
    for index, path in enumerate(paths):
        if ROOT.is_relative_to(path):
            raise ValueError("Storage/run directories cannot contain the runner repository")
        for other in paths[:index]:
            if path.is_relative_to(other) or other.is_relative_to(path):
                raise ValueError(
                    "Run, memory, answers, and paper directories must be separate and non-nested"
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
    if not re.fullmatch(r"harness[1-9][0-9]*", name):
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
    numbers = [
        int(p.name[7:]) for p in memory.iterdir() if re.fullmatch(r"harness[1-9][0-9]*", p.name)
    ]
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
