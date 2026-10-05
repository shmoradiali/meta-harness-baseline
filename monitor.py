"""Sample a running search from outside: the memory (RAM) of its processes and the weekly limit.

    python3 monitor.py --run-dir runs/tcs --memory-dir memory [--interval 10] [--once]
                       [--codex codex]

For a search started by older code, which does not record these itself: run.py now samples its
own episodes (resources.py) and writes <run_dir>/monitor.jsonl (limits.py), and this script stops
at once when it finds such fresh lines there. Standard library only (with resources.py and
limits.py next to it). It never starts a model call and never touches the search's own files
except by adding new ones, in the formats run.py writes: per episode `solver-NNN/resources.jsonl`
(one line per sample) and, when the episode has ended, `solver-NNN/resources.json` (peak, average
and who held the memory at the peak); per run `<run_dir>/monitor.jsonl` (a line per sample: the
run's total, every episode's total and the Codex weekly limit). It stops when the search that holds
`<run_dir>/.lock` has ended.

Memory is resident memory (RSS) as `ps` reports it: pages shared between processes are counted in
each, so the sum is an upper bound. From outside, the processes of an episode are found through
the process tree and the episode folder named on their command lines.
"""

import argparse
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path

import limits
import resources

LIMIT_EVERY = 60  # seconds between Codex weekly-limit readings
SOURCE = "monitor.py (resident memory, RSS; shared pages counted per process)"


def role_of(command, is_root):
    """The base model's own process, in the role the records call "student": a `codex exec` call, a
    goal session's `codex app-server` (its tools run below it) or `claude`, when it is the root of
    an episode's processes; the harness and the sandbox wrapper have theirs; anything else is a
    tool."""
    if "codex sandbox" in command or " sandbox -P " in command:
        return "sandbox"
    if "boot.py" in command:
        return "harness"
    exec_call = "codex exec" in command or " exec --" in command
    if is_root and (exec_call or " app-server" in command or "claude" in command):
        return "student"
    return "tool"


def read_pid(lock):
    try:
        return int("".join(c for c in Path(lock).read_text() if c.isdigit()))
    except (OSError, ValueError):
        return None


def alive(pid):
    """Whether pid is a running search: the process exists and its command line runs run.py (a
    number the system gave to another process since is not the search). The lock itself is not
    tried: taking it, even for a moment, could make a search that starts then refuse to run."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError:
        return False
    if os.name == "nt":
        return True
    try:
        command = subprocess.run(
            ["ps", "-o", "command=", "-p", str(pid)],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return True  # Cannot tell: assume it is.
    return "run.py" in command


def episodes(memory_dir):
    """{episode folder: solver folder} of every solver folder's launch.json."""
    found = {}
    for launch in Path(memory_dir).glob("harness*/problem_*/evaluation_*/solver-*/launch.json"):
        try:
            episode = json.loads(launch.read_text()).get("episode")
        except (OSError, ValueError):
            continue
        if episode:
            found[episode] = launch.parent
    return found


def sample(table, root, memory_dir):
    """One sample: the run's processes grouped by episode, and the rest (the controller)."""
    children = resources.children_of(table)
    family = resources.descendants(children, root) & table.keys()
    known = episodes(memory_dir)
    owner = {}  # pid -> (episode, is the episode's root process)
    for pid in sorted(family):
        for episode in known:
            if episode in table[pid][2]:
                owner[pid] = (episode, True)
                break
    for pid in sorted(family):
        if pid in owner:
            continue
        cursor, hops = table[pid][0], 0
        while cursor in table and hops < 40:
            if cursor in owner:
                owner[pid] = (owner[cursor][0], False)
                break
            cursor, hops = table[cursor][0], hops + 1
    groups = {}
    for pid, (episode, is_root) in owner.items():
        _, rss, command = table[pid]
        groups.setdefault(episode, []).append(
            (rss / 1024, role_of(command, is_root), pid, resources.short(command))
        )
    other = [table[pid][1] / 1024 for pid in family - owner.keys()]
    return groups, other, known


def summarize(solver):
    """resources.json from resources.jsonl once the episode has ended."""
    summary = resources.summarize_file(solver / "resources.jsonl", SOURCE)
    if summary is not None:
        resources.write_summary(solver, summary)


def append(path, value):
    with open(path, "a", encoding="utf-8") as stream:
        stream.write(json.dumps(value) + "\n")


def native(run_dir, interval):
    """Whether run.py itself writes this run's monitor.jsonl now (a fresh line of its own)."""
    try:
        with open(run_dir / "monitor.jsonl", "rb") as stream:
            stream.seek(0, os.SEEK_END)
            stream.seek(max(stream.tell() - 4096, 0))
            last = stream.read().decode("utf-8", "replace").strip().splitlines()[-1]
        record = json.loads(last)
    except (OSError, ValueError, IndexError):
        return False
    return (
        isinstance(record, dict)
        and record.get("source") == "run.py"
        and time.time() - float(record.get("t") or 0) < 3 * max(interval, 10)
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-dir", required=True)
    parser.add_argument("--memory-dir", required=True)
    parser.add_argument("--interval", type=float, default=10)
    parser.add_argument("--once", action="store_true")
    parser.add_argument(
        "--codex", default="codex", help="the codex command, split like a shell line (app-server)"
    )
    args = parser.parse_args(argv)
    run_dir, memory_dir = Path(args.run_dir).resolve(), Path(args.memory_dir).resolve()
    last_limit, limit = 0.0, None
    summarized = set()
    while True:
        if native(run_dir, args.interval):
            print("The search records its own memory and limits (run.py); monitor stops.")
            return 0
        root = read_pid(run_dir / ".lock")
        now = time.time()
        if root is None or not alive(root):
            for solver in memory_dir.glob("harness*/problem_*/evaluation_*/solver-*"):
                if (solver / "result.json").exists() and not (solver / "resources.json").exists():
                    summarize(solver)
            if not args.once:
                print("The search has ended; monitor stops.", flush=True)
            return 0
        if now - last_limit >= LIMIT_EVERY:
            limit, last_limit = limits.codex_weekly(shlex.split(args.codex)), now
        table = resources.snapshot() or {}
        groups, other, known = sample(table, root, memory_dir)
        record = {"t": round(now, 1), "codex_weekly": limit, "episodes": {}}
        everything = sum(other)
        for episode, items in groups.items():
            row = resources.line_for(items, now)
            append(known[episode] / "resources.jsonl", row)
            record["episodes"][Path(episode).name] = row["total_mb"]
            everything += row["total_mb"]
        record["controller_mb"] = round(sum(other), 1)
        record["run_total_mb"] = round(everything, 1)
        record["source"] = "monitor.py"
        append(run_dir / "monitor.jsonl", record)
        # An episode that has ended gets its summary once.
        for solver in known.values():
            if (solver / "result.json").exists() and solver not in summarized:
                summarize(solver)
                summarized.add(solver)
        if args.once:
            print(json.dumps(record, indent=1))
            return 0
        time.sleep(args.interval)


if __name__ == "__main__":
    sys.exit(main())
