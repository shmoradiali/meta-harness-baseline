"""Resident memory (RAM) of a search's processes, from one shared `ps` sampler. Stdlib only.

An episode registers a Tracker with the root processes it starts: the harness program (or the
`codex sandbox` wrapper that runs it) and each base model CLI call (a goal session's root is its
`codex app-server`, with the model's tool processes below it). One process-wide thread takes a
single `ps` snapshot every RESOURCE_INTERVAL seconds, finds every tracker's process trees in it,
appends a line to the tracker's `resources.jsonl` and keeps the running summary that becomes
`resources.json` when the episode ends. Listeners (the run's monitor) get each shared tick.

A sample line: {"t", "total_mb", "by_role": {"harness", "sandbox", "student", "tool": MB},
"processes", "top": [{"pid", "name", "role", "mb"}, ...]}. Roles: "sandbox" the `codex sandbox`
wrapper (and helpers it starts), "harness" the harness interpreter and what it starts, "student"
a base model CLI process (the records keep that older name for the base model's role), "tool"
everything a base model CLI starts (its tool commands and helpers).

Memory is resident memory (RSS) as `ps` reports it (KB on macOS and Linux): pages shared between
processes are counted in each, so a sum is an upper bound. A sampler that cannot run `ps` (Windows,
a missing `ps`) records nothing and never fails an episode.
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import threading
import time
from pathlib import Path

RESOURCE_INTERVAL = 10.0  # seconds between samples (patchable; read at every tick)
TOP = 6  # processes listed in a sample
ROLES = ("harness", "sandbox", "student", "tool")
SOURCE = "run.py (resident memory, RSS, from ps; pages shared between processes count in each)"


def snapshot():
    """{pid: (ppid, rss_kb, command)} of every process, or None when `ps` cannot run."""
    if os.name == "nt":
        return None
    try:
        done = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,rss=,command="],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    table = {}
    for line in done.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) >= 3 and all(part.isdigit() for part in parts[:3]):
            command = parts[3] if len(parts) == 4 else ""
            table[int(parts[0])] = (int(parts[1]), int(parts[2]), command)
    return table or None


def children_of(table):
    """{parent pid: [child pids]} of a snapshot."""
    children = {}
    for pid, (parent, _, _) in table.items():
        children.setdefault(parent, []).append(pid)
    return children


def descendants(children, root):
    """root and every process below it (root included, whether or not it still exists)."""
    found, stack = {root}, [root]
    while stack:
        for child in children.get(stack.pop(), []):
            if child not in found:
                found.add(child)
                stack.append(child)
    return found


def short(command):
    """A readable process name: the program and, for an interpreter, its script."""
    words = command.split()
    names = [Path(word).name for word in words[:4] if not word.startswith("-")]
    return " ".join(names[:2])[:60] or command[:60]


def line_for(items, now):
    """A sample line from [(mb, role, pid, name)]."""
    by_role = {role: 0.0 for role in ROLES}
    for mb, role, _, _ in items:
        by_role[role] = by_role.get(role, 0.0) + mb
    by_role = {role: round(value, 1) for role, value in by_role.items()}
    top = sorted(items, key=lambda item: (-item[0], item[2]))[:TOP]
    return {
        "t": round(now, 1),
        "total_mb": round(sum(item[0] for item in items), 1),
        "by_role": by_role,
        "processes": len(items),
        "top": [{"pid": p, "name": n, "role": r, "mb": round(mb, 1)} for mb, r, p, n in top],
    }


class Stats:
    """The running summary of an episode's samples (resources.json)."""

    def __init__(self):
        self.samples = 0
        self.peak = None
        self.sum = 0.0
        self.mb_seconds = 0.0
        self.first = self.last = None
        self.previous = None
        self.role_max = {}

    def add(self, row):
        try:
            mb, at = float(row.get("total_mb") or 0), float(row["t"])
        except (KeyError, TypeError, ValueError):
            return
        if self.previous is not None:
            self.mb_seconds += self.previous[1] * max(at - self.previous[0], 0.0)
        self.previous = (at, mb)
        self.samples += 1
        self.sum += mb
        self.first = at if self.first is None else self.first
        self.last = at
        if self.peak is None or mb > float(self.peak.get("total_mb") or 0):
            self.peak = row
        for role, value in (row.get("by_role") or {}).items():
            if isinstance(value, (int, float)):
                self.role_max[role] = max(self.role_max.get(role, 0.0), float(value))

    def summary(self, source=SOURCE):
        if not self.samples:
            return None
        return {
            "peak_mb": round(float(self.peak.get("total_mb") or 0), 1),
            "peak_at": self.peak.get("t"),
            "peak_by_role": self.peak.get("by_role") or {},
            "peak_top": self.peak.get("top") or [],
            "average_mb": round(self.sum / self.samples, 1),
            "mb_seconds": round(self.mb_seconds, 1),
            "samples": self.samples,
            "first": self.first,
            "last": self.last,
            "peak_by_role_max": {role: round(v, 1) for role, v in sorted(self.role_max.items())},
            "source": source,
        }


def summarize_file(path, source=SOURCE):
    """The summary of a resources.jsonl file (unreadable lines skipped), or None."""
    stats = Stats()
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            for text in stream:
                try:
                    row = json.loads(text)
                except ValueError:
                    continue
                if isinstance(row, dict):
                    stats.add(row)
    except OSError:
        return None
    return stats.summary(source)


def write_summary(folder, summary):
    path = Path(folder) / "resources.json"
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(summary, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


def read_summary(folder):
    """A solver folder's resources.json (the episode writes it when it ends; in a run of the old
    format, v1's separate memory monitor may have written it), or None."""
    if folder is None:
        return None
    try:
        summary = json.loads((Path(folder) / "resources.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(summary, dict) or not isinstance(summary.get("peak_mb"), (int, float)):
        return None
    return summary


def episode_summary(folder):
    """The memory summary of an ended episode's solver folder: its resources.json, else one made
    from its resources.jsonl samples (an episode stopped before it wrote the summary, or a run of
    the old format whose memory monitor stopped first), else None. Nothing is written."""
    if folder is None:
        return None
    summary = read_summary(folder)
    if summary is None:
        summary = summarize_file(
            Path(folder) / "resources.jsonl", "resources.jsonl (summarized when read)"
        )
    return summary


def peak_of(summary):
    """The peak MB of a summary, or None."""
    value = (summary or {}).get("peak_mb") if isinstance(summary, dict) else None
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return None
    return float(value)


class Tracker:
    """One episode's processes: root pids and their roles; samples go to <folder>/resources.jsonl.

    Roots are registered by pid as the episode starts them (never found by command-line text);
    every process below a root belongs to it. Thread-safe."""

    def __init__(self, folder, name=None):
        self.folder = Path(folder)
        self.name = name or self.folder.name
        self.lock = threading.Lock()
        self.roots = {}  # pid -> role
        self.stats = Stats()
        self.latest = None  # (row, pids) of the newest sample
        self.error = None
        self.closed = False
        self.due = 0.0

    def add(self, pid, role):
        if isinstance(pid, int) and pid > 0:
            with self.lock:
                self.roots[pid] = role

    def discard(self, pid):
        with self.lock:
            self.roots.pop(pid, None)

    def measure(self, table, children, now=None):
        """(row, pids) for this episode in a snapshot; (None, set()) when none of it runs."""
        with self.lock:
            roots = dict(self.roots)
        found = set()
        for root in roots:
            if root in table:
                found |= descendants(children, root) & table.keys()
        items = []
        for pid in found:
            cursor, hops = pid, 0
            while cursor not in roots and cursor in table and hops < 64:
                cursor, hops = table[cursor][0], hops + 1
            owner = roots.get(cursor, "tool")
            role = owner if cursor == pid else {"student": "tool"}.get(owner, owner)
            items.append((table[pid][1] / 1024, role, pid, short(table[pid][2])))
        if not items:
            return None, set()
        return line_for(items, time.time() if now is None else now), found

    def record(self, row, pids):
        with self.lock:
            if self.closed:
                return
            self.latest = (row, pids)
            with open(self.folder / "resources.jsonl", "a", encoding="utf-8") as stream:
                stream.write(json.dumps(row) + "\n")
            self.stats.add(row)

    def close(self):
        """Stop recording; the summary (None without samples)."""
        with self.lock:
            self.closed = True
            return self.stats.summary()


class Sampler:
    """One thread for the whole process: a `ps` snapshot per tick, shared by every tracker.

    A new tracker is sampled at once, then on the shared ticks (multiples of RESOURCE_INTERVAL on
    the monotonic clock). The thread runs while there is a tracker or a listener."""

    def __init__(self):
        self.lock = threading.Lock()
        self.trackers = []
        self.listeners = []
        self.thread = None
        self.wake = threading.Event()
        self.listen_due = 0.0

    def add(self, tracker):
        with self.lock:
            tracker.due = 0.0
            self.trackers.append(tracker)
            self.start()
        self.wake.set()

    def remove(self, tracker):
        with self.lock:
            if tracker in self.trackers:
                self.trackers.remove(tracker)
        self.settle()

    def listen(self, callback):
        with self.lock:
            self.listeners.append(callback)
            self.listen_due = 0.0
            self.start()
        self.wake.set()

    def unlisten(self, callback):
        with self.lock:
            if callback in self.listeners:
                self.listeners.remove(callback)
        self.settle()

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self.run, name="resources", daemon=True)
            self.thread.start()

    def settle(self):
        """With nothing left to sample, let the thread end now rather than at its next tick."""
        with self.lock:
            thread = None if self.trackers or self.listeners else self.thread
        if thread is not None and thread is not threading.current_thread():
            self.wake.set()
            thread.join(timeout=5)

    def run(self):
        try:
            while self.step():
                pass
        finally:
            # However the loop ended (an unexpected error included), a later add() or listen()
            # starts a new thread instead of finding this one recorded but gone.
            with self.lock:
                if self.thread is threading.current_thread():
                    self.thread = None

    def step(self):
        """One pass of the loop; False when there is nothing left to sample."""
        # Cleared before the lists are copied: a tracker added meanwhile sets it again, so its
        # first sample is not put off until the next tick.
        self.wake.clear()
        with self.lock:
            if not self.trackers and not self.listeners:
                self.thread = None  # Under the lock: an add() from now on starts a new thread.
                return False
            trackers, listeners = list(self.trackers), list(self.listeners)
        try:
            interval = max(float(RESOURCE_INTERVAL), 0.05)
        except (TypeError, ValueError):
            interval = 10.0
        try:
            now = time.monotonic()
            tick = math.floor(now / interval) * interval
            due = [tracker for tracker in trackers if tracker.due <= now]
            hear = bool(listeners) and self.listen_due <= now
            if due or hear:
                self.tick(due, trackers if hear else [], listeners if hear else [])
                for tracker in due:
                    tracker.due = tick + interval
                if hear:
                    self.listen_due = tick + interval
            waits = [tracker.due for tracker in trackers]
            if listeners:
                waits.append(self.listen_due)
        except Exception:  # noqa: BLE001 -- the sampler must never stop; try again next tick.
            waits = []
        self.wake.wait(max(min(waits) - time.monotonic(), 0.01) if waits else interval)
        return True

    def tick(self, due, trackers, listeners):
        try:
            table = snapshot()
        except Exception:  # noqa: BLE001 -- the sampler must never stop an episode.
            table = None
        children = children_of(table) if table else {}
        now = time.time()
        for tracker in due:
            try:
                if table is None:
                    tracker.error = "ps is unavailable"
                    continue
                row, pids = tracker.measure(table, children, now)
                if row is not None:
                    tracker.record(row, pids)
            except Exception as error:  # noqa: BLE001
                tracker.error = f"{type(error).__name__}: {error}"
        for callback in listeners:
            try:
                callback(now, table, children, trackers)
            except Exception:  # noqa: BLE001, S110 -- a listener's failure is its own.
                pass


SAMPLER = Sampler()


def track(folder, name=None, roots=()):
    """Start sampling an episode: a registered Tracker for <folder> with roots [(pid, role)]."""
    tracker = Tracker(folder, name)
    for pid, role in roots:
        tracker.add(pid, role)
    SAMPLER.add(tracker)
    return tracker


def finish(tracker):
    """Stop sampling an episode; write <folder>/resources.json and return its summary, or None
    when nothing was sampled (no `ps`, or an episode shorter than one sample)."""
    if tracker is None:
        return None
    SAMPLER.remove(tracker)
    summary = tracker.close()
    if summary is not None:
        try:
            write_summary(tracker.folder, summary)
        except OSError:
            pass  # result.json still carries the summary.
    return summary
