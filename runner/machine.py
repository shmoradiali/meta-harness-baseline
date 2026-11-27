"""Other users' load on the machine, for timed runs (runner.program.machine_watch).

Runs at once on a shared machine slow each other: they share the last-level cache, the memory
bandwidth and the chip's power budget (EXPERIMENT-NOTES.md). This module measures how many cores
everything else on the machine keeps busy, and holds timed runs while that is more than
machine_watch.hold_above_cores:

- "Everything else" is the machine's CPU time (the root cgroup's cpu.stat) less this runner's own
  (the cgroup /proc/self/cgroup names), both from cgroup v2 accounting, which needs no privilege
  and counts short-lived processes too. Start the runner in a cgroup of its own (systemd-run
  --user --scope ...), or its cgroup also holds what else its login session runs.
- A sampler thread reads both once a second.
- Before a run starts, hold() waits while the others' average over the last window_seconds is
  above the limit, until it has stayed at or below it for calm_seconds. Every run that would
  start waits for the same hold. The console says when a hold starts and ends, and waiting.json
  lists it (the web UI shows it as a waiting call).
- After a run, others_during() gives the others' average over the run's span (and the samples
  around it): the run's record keeps it, and a timed run during which it was above the limit is
  run again, at most machine_watch.reruns times (program.py; a profiled run is kept as it is).

Without cgroup v2 accounting the watch is off, with one note."""
import os
import threading
import time
from collections import deque
from pathlib import Path

import runtime

CGROUP_ROOT = Path("/sys/fs/cgroup")
SAMPLE_SECONDS = 1.0
DEFAULTS = {"hold_above_cores": 0, "window_seconds": 30, "calm_seconds": 60, "reruns": 3}


def settings(config):
    """runner.program.machine_watch with its defaults (hold_above_cores 0: no watch)."""
    found = dict(DEFAULTS)
    found.update((config or {}).get("machine_watch") or {})
    return found


def own_cgroup_stat():
    """This process's cgroup's cpu.stat (cgroup v2), or None."""
    try:
        lines = Path("/proc/self/cgroup").read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        if line.startswith("0::"):
            path = CGROUP_ROOT / line[3:].lstrip("/") / "cpu.stat"
            return path if path.is_file() else None
    return None


def usage_usec(path):
    with open(path, encoding="ascii") as stream:
        for line in stream:
            if line.startswith("usage_usec "):
                return int(line.split()[1])
    raise ValueError(f"{path} has no usage_usec")


class Watch:
    """The sampler: (monotonic time, the machine's usage_usec, this runner's usage_usec), once a
    second, for the last hour. Thread-safe."""

    def __init__(self):
        self.lock = threading.Lock()  # the samples
        self.start_lock = threading.Lock()
        self.samples = deque(maxlen=3600)
        self.started = False
        self.own = None
        self.error = None
        self.hold_lock = threading.Lock()
        self.holding = threading.Event()

    def start(self):
        """Start sampling (once); whether the watch works here."""
        with self.start_lock:
            if not self.started:
                self.own = own_cgroup_stat()
                root = CGROUP_ROOT / "cpu.stat"
                if self.own is None or not root.is_file():
                    self.error = "this machine has no cgroup v2 CPU accounting that the runner can read"
                    runtime.note(f"Machine watch: off ({self.error}).")
                else:
                    self.sample()
                    threading.Thread(target=self.loop, name="machine-watch", daemon=True).start()
                self.started = True
            return self.error is None

    def sample(self):
        try:
            entry = (time.monotonic(), usage_usec(CGROUP_ROOT / "cpu.stat"), usage_usec(self.own))
        except (OSError, ValueError):
            return
        with self.lock:
            self.samples.append(entry)

    def loop(self):
        while True:
            time.sleep(SAMPLE_SECONDS)
            self.sample()

    def others(self, start, end):
        """Everything else's average busy cores from the last sample at or before `start` to the
        first at or after `end` (monotonic seconds), or None without two samples."""
        with self.lock:
            samples = list(self.samples)
        before = [entry for entry in samples if entry[0] <= start]
        after = [entry for entry in samples if entry[0] >= end]
        first = before[-1] if before else (samples[0] if samples else None)
        last = after[0] if after else (samples[-1] if samples else None)
        if first is None or last is None or last[0] - first[0] < SAMPLE_SECONDS / 2:
            return None
        machine, own = last[1] - first[1], last[2] - first[2]
        return max(0.0, (machine - own) / 1e6 / (last[0] - first[0]))

    def hold(self, config, cancel=None):
        """Wait while everything else keeps more than hold_above_cores busy (the module's
        docstring). Returns the seconds held (0.0: none), or None when a pause or a cancel
        ended the wait."""
        rules = settings(config)
        limit = float(rules["hold_above_cores"] or 0)
        if not limit or not self.start():
            return 0.0
        window, calm = float(rules["window_seconds"]), float(rules["calm_seconds"])
        with self.hold_lock:  # one hold at a time: every run that would start waits for it
            now = time.monotonic()
            busy = self.others(now - window, now)
            if busy is None or busy <= limit:
                return 0.0
            began = now
            runtime.note(f"Machine watch: holding the timed runs: everything else on the machine "
                         f"keeps {busy:.1f} cores busy (more than {limit:g}). They start again "
                         f"once it has stayed at or below {limit:g} for {calm:g} s.")
            key = runtime.WAITS.begin("timed runs", Path("."), f"everything else keeps {busy:.1f} "
                                      f"cores busy, more than {limit:g}", "machine_busy",
                                      f"once it stays at or below {limit:g} for {calm:g} s",
                                      quiet=True)
            self.holding.set()
            try:
                while True:
                    if runtime.INTERRUPT.is_set() or (cancel is not None and cancel.is_set()):
                        runtime.WAITS.end(key, "cancelled", quiet=True)
                        return None
                    time.sleep(5)
                    now = time.monotonic()
                    recent = self.others(now - calm, now)
                    if now - began >= calm and recent is not None and recent <= limit:
                        break
                held = time.monotonic() - began
                runtime.WAITS.end(key, "succeeded", quiet=True)
                runtime.note(f"Machine watch: the timed runs go on after {held:.0f} s (everything "
                             f"else kept {recent:.1f} cores busy over the last {calm:g} s).")
                return held
            finally:
                self.holding.clear()


WATCH = Watch()


def main():
    """python3 runner/machine.py [SECONDS]: print every SECONDS (default 5) how many cores the
    machine keeps busy, this process's cgroup apart (its login session, unless it runs in a
    scope of its own), until interrupted."""
    import sys
    interval = float(sys.argv[1]) if len(sys.argv) > 1 else 5.0
    if not WATCH.start():
        raise SystemExit(f"machine.py: {WATCH.error}")
    print(f"Everything else on the machine (all of it but {WATCH.own.parent}), every {interval:g} s:",
          flush=True)
    try:
        while True:
            start = time.monotonic()
            time.sleep(interval)
            busy = WATCH.others(start, time.monotonic())
            stamp = time.strftime("%H:%M:%S")
            print(f"{stamp}  {busy:5.2f} cores busy" if busy is not None else f"{stamp}  (no figure)",
                  flush=True)
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
