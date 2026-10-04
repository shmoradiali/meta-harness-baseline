"""Start a search from a harness you already have.

Put this in front of the real proposer command, naming this file by its absolute path:

    proposer:
      command: [python, /absolute/path/to/ui/seed_proposer.py, path/to/seed, --, codex]

The script path has to be absolute because run.py starts the proposer inside <run_dir>/workspace
and resolves only the first element of the command against the workflow file's folder: a relative
`ui/seed_proposer.py` would be looked up in the workspace, not found, and round 1 would fail.
Running this file without arguments prints the line above with this checkout's path filled in.

In round 1 no model is called: the seed (harness.py and its .md/.txt prompt files) is copied
into the proposer workspace, so run.py freezes it, evaluates it and makes it the first
incumbent. From round 2 on this program steps aside and runs the real command (everything
after `--`) with the arguments run.py appended, unchanged. Every later proposal therefore
has to beat your harness, and its trajectories and verdicts are in memory for the proposer
to read.

This speaks the Codex protocol (codex exec --json, --output-last-message), so it only fronts a
Codex proposer. run.py's own search.seed_harness setting does the same for any backend, a Claude
Code proposer included, and is what the UI offers.

`path/to/seed` is a folder holding harness.py (for example runs/<name>/best from an earlier
run, which chains runs together) or the harness.py file itself. A relative seed path is resolved
against the repository root by this program, so it does not depend on the working directory.
"""

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEPT = (".md", ".txt")


def emit(event):
    print(json.dumps(event), flush=True)


def seed_files(seed):
    """harness.py plus prompt files, the only things run.py accepts in a candidate bundle."""
    files = [seed / "harness.py"]
    for path in sorted(seed.rglob("*")):
        inside = path.relative_to(seed).parts
        if path.is_file() and path.suffix.lower() in KEPT and ".work" not in inside:
            files.append(path)
    return files


def run_real(command):
    """Hand over to the real proposer, with stdin and stdout untouched."""
    try:
        if os.name == "nt":
            # os.execvp does not replace the process on Windows: it starts a second one and this one
            # exits at once, so run.py would stop waiting while the proposer was still working.
            return subprocess.call(command)
        os.execvp(command[0], command)
    except OSError as error:
        print(f"seed_proposer: cannot start {command[0]}: {error}", file=sys.stderr)
    return 127


def main(argv):
    if "--" not in argv or argv.index("--") != 1 or len(argv) < 3:
        here = str(Path(__file__).resolve())
        if not all(character.isalnum() or character in "_./-" for character in here):
            here = json.dumps(here)  # YAML reads a JSON string as written: spaces, backslashes.
        print(__doc__.replace("/absolute/path/to/ui/seed_proposer.py", here), file=sys.stderr)
        return 2
    seed, command = Path(argv[0]).expanduser(), argv[2:]
    if not seed.is_absolute():
        seed = ROOT / seed
    if seed.is_file():
        seed = seed.parent

    def value(flag):
        return command[command.index(flag) + 1] if flag in command[:-1] else ""

    workspace = Path(value("--cd") or os.getcwd())
    try:
        iteration = json.loads((workspace / "context.json").read_text(encoding="utf-8"))[
            "iteration"
        ]
    except (OSError, ValueError, KeyError, TypeError):
        iteration = None
    if iteration != 1:
        return run_real(command)

    sys.stdin.read()  # run.py pipes the proposer prompt; nothing here needs it.
    output = value("--output-last-message")
    marker = Path(output).with_name("seeded.json") if output else None

    def failed(reason):
        # From here on no model is called, also when the copy fails: the marker says so to the ledger.
        if marker is not None:
            try:
                marker.write_text(
                    json.dumps({"seed": str(seed), "files": {}, "error": reason}, indent=2) + "\n",
                    encoding="utf-8",
                )
            except OSError:
                pass
        print(f"seed_proposer: {reason}", file=sys.stderr)
        return 1

    if not (seed / "harness.py").is_file() or not output:
        return failed(f"no harness.py in {seed}")
    try:
        files = seed_files(seed)
        destination = workspace / "src"
        destination.mkdir(exist_ok=True)
        hashes = {}
        for path in files:
            target = destination / path.relative_to(seed)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
            hashes[path.relative_to(seed).as_posix()] = hashlib.sha256(
                path.read_bytes()
            ).hexdigest()
    except OSError as error:
        return failed(f"could not copy the seed from {seed}: {error}")
    (workspace / "rationale.md").write_text(
        "# Seed harness\n\n"
        f"Round 1 was not proposed by a model. It is a copy of `{seed}`, used as the starting "
        "incumbent that later proposals must beat.\n\n"
        + "".join(f"- `{name}` sha256 `{digest}`\n" for name, digest in hashes.items()),
        encoding="utf-8",
    )
    message = f"Seeded round 1 from {seed} ({len(files)} file{'s' if len(files) != 1 else ''}). No model was called."
    # The marker of a seeded round, written into the proposal folder next to run.py's own records.
    # ui/ledger.py looks for seeded.json there and lists the row as provider "none", "seed copied
    # locally (no model call)", not as a proposer call that sent this prompt to a provider.
    Path(output).with_name("seeded.json").write_text(
        json.dumps({"seed": str(seed), "files": hashes}, indent=2) + "\n", encoding="utf-8"
    )
    emit({"type": "thread.started", "thread_id": "seed"})
    emit({"type": "turn.started"})
    emit(
        {
            "type": "item.completed",
            "item": {"id": "item_0", "type": "agent_message", "text": message},
        }
    )
    Path(output).write_text(message, encoding="utf-8")
    emit(
        {
            "type": "turn.completed",
            "usage": {
                "input_tokens": 0,
                "cached_input_tokens": 0,
                "output_tokens": 0,
                "reasoning_output_tokens": 0,
            },
        }
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
