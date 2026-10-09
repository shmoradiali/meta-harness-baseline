"""Stand-ins for what a model's commands leave running, for the fakes and the leftovers tests.

    start(folder, label)   start four processes that outlive their parent and sleep 120 s: a plain
                           background child, one in a session of its own (setsid), one that ignores
                           SIGHUP (as nohup does) and a double-forked daemon that leaves the folder
                           (cd /); a launcher starts them and exits, so that launchd adopts them.
                           Their pids are appended to <folder>/fake-detached.json once each runs
                           (the daemon writes its own). Each carries `label` in its command line,
                           and the environment it was started with (the tags among it).
    pids(folder)           the pids written so far

The fakes start them with --fake-detach; a test starts them itself (tests/test_leftovers.py) and
kills only these pids when it ends.
"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

RECORD = "fake-detached.json"
SECONDS = 120

# Each stand-in writes its own pid (after it has detached), then sleeps.
CHILD = """
import json, os, sys, time
from pathlib import Path
kind, folder, seconds = sys.argv[1], Path(sys.argv[2]), float(sys.argv[3])
if kind == "setsid":
    os.setsid()
elif kind == "nohup":
    import signal
    signal.signal(signal.SIGHUP, signal.SIG_IGN)
elif kind == "daemon":
    if os.fork():
        os._exit(0)
    os.setsid()
    if os.fork():
        os._exit(0)
    os.chdir("/")
path = folder / "fake-detached.json"
for _ in range(100):
    try:
        lock = os.open(str(path) + ".lock", os.O_CREAT | os.O_EXCL)
    except FileExistsError:
        time.sleep(0.02)
        continue
    try:
        found = json.loads(path.read_text()) if path.exists() else []
        found.append({"kind": kind, "pid": os.getpid()})
        path.write_text(json.dumps(found))
    finally:
        os.close(lock)
        os.unlink(str(path) + ".lock")
    break
time.sleep(seconds)
"""


# Starts each stand-in and exits at once, so that none has a parent that waits for it (as the
# commands a CLI left running when it ended).
LAUNCH = """
import subprocess, sys
child, folder, seconds, label, *kinds = sys.argv[1:]
for kind in kinds:
    subprocess.Popen([sys.executable, "-c", child, kind, folder, seconds, label],
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
"""


def start(folder, label, kinds=("background", "setsid", "nohup", "daemon"), seconds=SECONDS):
    """Start the stand-ins (see the top) in `folder`; returns once they are on their own (their
    launcher has exited; fake_detach.pids waits for them to be there)."""
    folder = Path(folder)
    launcher = subprocess.Popen(
        [sys.executable, "-c", LAUNCH, CHILD, str(folder), str(seconds), label, *kinds],
        cwd=folder,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    launcher.wait(timeout=60)


def pids(folder, count=None, wait=10.0):
    """The pids the stand-ins wrote in `folder`; with `count`, waits until that many are there."""
    path = Path(folder) / RECORD
    deadline = time.monotonic() + wait
    while True:
        try:
            found = [entry["pid"] for entry in json.loads(path.read_text())]
        except (OSError, ValueError):
            found = []
        if count is None or len(found) >= count or time.monotonic() > deadline:
            return found
        time.sleep(0.05)


def alive(pid):
    """Whether a process runs (a zombie, which only waits for its parent, does not count)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True,
                               text=True, timeout=10).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(state) and not state.startswith("Z")


def kill(pids_):
    """Kill these pids (a test's own stand-ins) when they still run."""
    import signal

    for pid in pids_:
        try:
            os.kill(pid, signal.SIGKILL)
        except OSError:
            pass
