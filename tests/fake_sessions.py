"""The sessions of the offline CLI stand-ins (tests/fake_claude.py, fake_codex.py and
fake_codex_judge.py), kept in the working folder of the call, as the real CLIs keep theirs:

  fake-sessions.json  every run that started or resumed a kept session: a list of
                      {"session_id", "resumed", "prompt_sha256", "pid"}, so a test can see that
                      Continue resumed the same session
  fake-totals.json    {session id: its running total}: what the session's runs reported so far,
                      added up. A resumed run reports its figures from there on, as the real CLIs
                      do (checked 2026-10-09 against local stand-ins of their providers): Claude
                      Code 2.1.289 the modelUsage and total_cost_usd of its result, from the totals
                      of the session's last run that ended (a run that was killed kept none);
                      Codex 0.160.0 the usage of turn.completed, the thread's total.

Calls in parallel share a working folder (an episode's): each change is made under a lock (a file
of the temporary folder, so the working folder holds nothing more), and files are replaced at once.
"""

import fcntl
import hashlib
import json
import os
import tempfile
from contextlib import contextmanager
from pathlib import Path

SESSIONS = "fake-sessions.json"
TOTALS = "fake-totals.json"


@contextmanager
def locked(folder):
    """An exclusive lock on the sessions of the stand-ins (one lock file for every folder: what it
    guards takes a moment)."""
    with open(Path(tempfile.gettempdir()) / "fake-sessions.lock", "a", encoding="utf-8") as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


def read(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def write(path, value):
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(value), encoding="utf-8")
    os.replace(temporary, path)


def known(folder):
    """The ids of the sessions kept in the folder."""
    with locked(folder):
        entries = read(Path(folder) / SESSIONS) or []
    return {entry.get("session_id") for entry in entries if isinstance(entry, dict)}


def record(folder, session_id, resumed, prompt):
    """A run that starts (or resumes) a kept session."""
    digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
    entry = {"session_id": session_id, "resumed": resumed, "prompt_sha256": digest,
             "pid": os.getpid()}
    with locked(folder):
        path = Path(folder) / SESSIONS
        write(path, [*(read(path) or []), entry])


def total(folder, session_id):
    """The running total the session has so far, or None."""
    with locked(folder):
        return (read(Path(folder) / TOTALS) or {}).get(session_id)


def keep_total(folder, session_id, value):
    """The session's running total from now on."""
    with locked(folder):
        path = Path(folder) / TOTALS
        totals = read(path) or {}
        totals[session_id] = value
        write(path, totals)


def next_count(path):
    """The next number of a counter file (1 for the first), counted under the folder's lock: calls
    in parallel never get the same number."""
    path = Path(path)
    with locked(path.parent):
        try:
            count = int(path.read_text()) + 1
        except (OSError, ValueError):
            count = 1
        temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        temporary.write_text(str(count))
        os.replace(temporary, path)
    return count


def added(earlier, own):
    """own with earlier added: numbers are summed, mappings key by key (a model's figures), the
    rest is own's."""
    if isinstance(own, bool) or isinstance(earlier, bool):
        return own
    if isinstance(own, (int, float)) and isinstance(earlier, (int, float)):
        return round(earlier + own, 6) if isinstance(own, float) or isinstance(earlier, float) \
            else earlier + own
    if isinstance(own, dict) and isinstance(earlier, dict):
        keys = list(own) + [key for key in earlier if key not in own]
        return {key: added(earlier.get(key), own.get(key)) if key in own else earlier[key]
                for key in keys}
    return own
