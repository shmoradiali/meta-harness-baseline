"""Live measures of a running search that are not tokens: the weekly limit and the memory (RAM).

Standard library only, Python 3.8+, like the rest of the server. Nothing here makes a model call.

* The Codex weekly limit is read from `codex app-server` (JSON-RPC over stdio: initialize, then
  account/rateLimits/read), which answers from the account's own state in a second or two and does
  not count against the limit. One reading is cached for CODEX_TTL seconds; it is taken in a
  background thread, so a request never waits for it longer than the caller allows.
* Claude Code reports its 5-hour and 7-day utilization in a `rate_limit_event` once per call; the
  newest one in the run's Claude call streams is used.
* <records>/monitor.jsonl (written every ~10 s by run.py's monitor thread) holds
  per sample the Codex reading, the run's total resident memory and every running episode's;
  <records>/limits_baseline.json the reading from before the run started. Each episode's
  solver-NNN/resources.jsonl holds its samples by role, and resources.json its summary once it has
  ended. Those files only grow while a search runs, so they are followed: each byte is read once.

Both providers' figures are account-wide: they include everything else the account does.
"""

from __future__ import annotations

import json
import math
import os
import shutil
import subprocess
import threading
import time

CODEX_TTL = 30.0  # seconds a Codex reading is reused before a new one is taken
CODEX_TIMEOUT = 20.0  # seconds one `codex app-server` reading may take
CODEX_COMMAND = ("codex", "app-server")
BURN_WINDOW = 3 * 3600  # seconds of history the burn rate is measured over (at most)
BURN_MINIMUM = 8 * 60  # a shorter stretch of history is not used for a rate
POINTS = 300  # at most this many points per chart series
# The roles memory is sampled by (resources.py); "student" is a base model's CLI process.
ROLES = ("harness", "sandbox", "student", "tool")
MAX_ROWS = 60000  # rows kept per followed file (about a week of samples every 10 s)


# ---------------------------------------------------------------------------- small helpers
def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def _object(value):
    return value if isinstance(value, dict) else {}


def read_object(path):
    try:
        with open(path, encoding="utf-8") as stream:
            value = json.load(stream)
    except (OSError, ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def downsample(points, limit=POINTS):
    """At most `limit` points of a series, evenly spaced, the first and the last always kept. A
    series of samples keeps its shape (each kept point is a real sample), and a peak between two
    kept points is kept too, so a chart never hides the highest value."""
    points = list(points)
    if len(points) <= limit or limit < 3:
        return points
    step = (len(points) - 1) / (limit - 1)
    chosen = sorted({round(index * step) for index in range(limit)})
    return [points[index] for index in chosen]


def downsample_peak(points, key, limit=POINTS):
    """downsample(), but each bucket is represented by its sample with the highest `key`."""
    points = list(points)
    if len(points) <= limit:
        return points
    size = len(points) / limit
    found = []
    for index in range(limit):
        bucket = points[int(index * size) : max(int((index + 1) * size), int(index * size) + 1)]
        if bucket:
            found.append(max(bucket, key=lambda row: row.get(key) or 0))
    return found


# ---------------------------------------------------------------------------- followed files
class Follower:
    """The rows of a JSON-lines file that only grows, read incrementally. `keep(row)` reduces a
    row to what is kept (None drops it). A file that was replaced or cut is read again."""

    def __init__(self, keep):
        self.keep = keep
        self.rows = []
        self.offset = 0
        self.inode = None
        self.seen = None
        self.lock = threading.Lock()

    def read(self, path):
        try:
            info = os.stat(path)
        except OSError:
            with self.lock:
                self.rows, self.offset, self.inode, self.seen = [], 0, None, None
            return []
        with self.lock:
            if info.st_ino != self.inode or info.st_size < self.offset:
                self.rows, self.offset, self.inode = [], 0, info.st_ino
            if self.seen != (info.st_size, info.st_mtime_ns):
                try:
                    self._read(path)
                except OSError:
                    return list(self.rows)
                self.seen = (info.st_size, info.st_mtime_ns)
            return list(self.rows)

    def _read(self, path):
        with open(path, "rb") as stream:
            stream.seek(self.offset)
            rest = b""
            while True:
                chunk = stream.read(1 << 20)
                if not chunk:
                    break
                lines = (rest + chunk).split(b"\n")
                rest = lines.pop()
                for raw in lines:
                    self.offset += len(raw) + 1
                    try:
                        row = json.loads(raw.decode("utf-8", errors="replace"))
                    except (ValueError, RecursionError):
                        continue
                    kept = self.keep(row) if isinstance(row, dict) else None
                    if kept is not None:
                        self.rows.append(kept)
        if len(self.rows) > MAX_ROWS:
            del self.rows[: len(self.rows) - MAX_ROWS]


_followers = {}
_followers_lock = threading.Lock()


def follow(path, keep):
    """The kept rows of a followed file, newest last."""
    path = str(path)
    key = (path, keep)
    with _followers_lock:
        follower = _followers.get(key)
        if follower is None:
            if len(_followers) > 400:
                _followers.clear()
            follower = _followers[key] = Follower(keep)
    return follower.read(path)


def _codex_row(value):
    """A monitor.jsonl codex_weekly reading, checked: {used_percent, window_minutes, resets_at,
    plan}, or None."""
    value = _object(value)
    used = _number(value.get("used_percent"))
    if used is None:
        return None
    # The account's credit balance (`credits`) is left out: the pages show no money (their one
    # exception is a round's expected cost, from the run index: static/figures.js).
    return {
        "used_percent": used,
        "window_minutes": _number(value.get("window_minutes")),
        "resets_at": _number(value.get("resets_at")),
        "plan": value.get("plan") if isinstance(value.get("plan"), str) else None,
    }


def _monitor_row(row):
    t = _number(row.get("t"))
    if t is None:
        return None
    episodes = {}
    for name, value in _object(row.get("episodes")).items():
        mb = _number(value)
        if isinstance(name, str) and mb is not None:
            episodes[name] = mb
    return {
        "t": t,
        "codex": _codex_row(row.get("codex_weekly")),
        "episodes": episodes,
        "controller_mb": _number(row.get("controller_mb")),
        "run_total_mb": _number(row.get("run_total_mb")),
    }


def _resource_row(row):
    t = _number(row.get("t"))
    total = _number(row.get("total_mb"))
    if t is None or total is None:
        return None
    roles = {}
    for name, value in _object(row.get("by_role")).items():
        mb = _number(value)
        if isinstance(name, str) and mb is not None:
            roles[name] = mb
    top = []
    for item in row.get("top") if isinstance(row.get("top"), list) else []:
        if isinstance(item, dict) and _number(item.get("mb")) is not None:
            top.append(
                {
                    "pid": item.get("pid") if isinstance(item.get("pid"), int) else None,
                    "name": str(item.get("name") or "")[:80],
                    "role": str(item.get("role") or "")[:20],
                    "mb": _number(item.get("mb")),
                }
            )
    processes = row.get("processes")
    return {
        "t": t,
        "total_mb": total,
        "by_role": roles,
        "processes": processes if isinstance(processes, int) else None,
        "top": top[:6],
    }


def monitor_rows(run_dir):
    """The samples of <run_dir>/monitor.jsonl, oldest first ([] when there is none)."""
    if not run_dir:
        return []
    return follow(os.path.join(str(run_dir), "monitor.jsonl"), _monitor_row)


def resource_rows(solver):
    """The samples of one episode's solver-NNN/resources.jsonl, oldest first."""
    return follow(os.path.join(str(solver), "resources.jsonl"), _resource_row)


# ---------------------------------------------------------------------------- the Codex weekly limit
def _codex_reading(command=None, timeout=None):
    """One reading of the account's rate limits through `codex app-server`: {used_percent,
    window_minutes, resets_at, plan, t} of the weekly window (weekly_window) or {"error": ...}. It
    starts no model call, kills the app-server it started and never raises."""
    command = list(command or CODEX_COMMAND)
    timeout = CODEX_TIMEOUT if timeout is None else timeout
    found = shutil.which(command[0])
    if not found:
        return {"error": f"{command[0]} is not on PATH", "missing": True}
    argv = [found] + command[1:]
    if os.name == "nt" and found.lower().endswith((".cmd", ".bat")):
        argv = ["cmd", "/c"] + argv  # CreateProcess does not start a batch file (npm's codex.cmd).
    try:
        process = subprocess.Popen(
            argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            start_new_session=os.name != "nt",
        )
    except OSError as error:
        return {"error": f"could not start {' '.join(command)}: {error}"}
    replies = {}
    arrived = threading.Condition()

    def reader():
        # A thread rather than select(): pipes cannot be selected on Windows.
        try:
            for raw in process.stdout:
                try:
                    message = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if isinstance(message, dict) and "id" in message:
                    with arrived:
                        replies[message["id"]] = message
                        arrived.notify_all()
        except (OSError, ValueError):
            pass
        with arrived:
            replies["eof"] = True
            arrived.notify_all()

    def send(message):
        process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        process.stdin.flush()

    def wait(identifier, until):
        with arrived:
            while identifier not in replies and "eof" not in replies:
                left = until - time.monotonic()
                if left <= 0:
                    return None
                arrived.wait(min(left, 1.0))
            return replies.get(identifier)

    thread = threading.Thread(target=reader, name="codex-limits-reader", daemon=True)
    thread.start()
    until = time.monotonic() + timeout
    try:
        send(
            {
                "id": 1,
                "method": "initialize",
                "params": {"clientInfo": {"name": "meta-harness-ui", "version": "1"}},
            }
        )
        if wait(1, until) is None:
            return {"error": "codex app-server did not answer initialize"}
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read", "params": None})
        reply = wait(2, until)
        if reply is None:
            return {"error": "codex app-server did not report the rate limits"}
        limits = _object(_object(reply.get("result")).get("rateLimits"))
        window = weekly_window(limits)
        used = _number(window.get("usedPercent"))
        if used is None:
            error = _object(reply.get("error")).get("message")
            return {"error": str(error or "the reply holds no weekly window")[:300]}
        resets = _object(limits.get("rateLimitResetCredits"))
        return {
            "used_percent": used,
            "window_minutes": _number(window.get("windowDurationMins")),
            "resets_at": _number(window.get("resetsAt")),
            "plan": limits.get("planType") if isinstance(limits.get("planType"), str) else None,
            # Free "full reset"s of the window the account holds, when the CLI reports them.
            "full_resets": _number(resets.get("availableCount")),
            "t": time.time(),
        }
    except (OSError, ValueError) as error:
        return {"error": f"reading the limits failed: {error}"}
    finally:
        try:
            process.kill()
        except OSError:
            pass
        try:
            process.wait(timeout=5)
        except (OSError, subprocess.SubprocessError):
            pass
        for stream in (process.stdin, process.stdout):
            try:
                stream.close()
            except (OSError, ValueError):
                pass


def weekly_window(limits):
    """limits.weekly_window: of the rate-limit windows (primary, secondary) the weekly one (10080
    minutes), else the primary one; {} when there is none."""
    windows = [_object(limits.get(name)) for name in ("primary", "secondary")]
    for window in windows:
        if _number(window.get("windowDurationMins")) == 10080:
            return window
    return windows[0]


class CodexLimits:
    """The newest Codex reading, refreshed in the background at most every CODEX_TTL seconds."""

    def __init__(self):
        self.lock = threading.Lock()
        self.done = threading.Condition(self.lock)
        self.reading = None  # The last successful reading.
        self.error = None
        self.missing = False
        self.at = 0.0  # When the last attempt ended (monotonic).
        self.busy = False

    def _refresh(self):
        found = _codex_reading()
        with self.lock:
            if "error" in found:
                self.error = found["error"]
                self.missing = bool(found.get("missing"))
            else:
                self.reading, self.error, self.missing = found, None, False
            self.at = time.monotonic()
            self.busy = False
            self.done.notify_all()

    def get(self, wait=0.0):
        """{reading, error, missing, busy, age}: starts a new reading when the last one is older than
        CODEX_TTL, and waits for it at most `wait` seconds (the caller's choice, at most ~25 s)."""
        with self.lock:
            stale = time.monotonic() - self.at >= CODEX_TTL
            if stale and not self.busy:
                self.busy = True
                threading.Thread(target=self._refresh, name="codex-limits", daemon=True).start()
            if wait > 0 and self.busy:
                self.done.wait(min(wait, CODEX_TIMEOUT + 5))
            reading = dict(self.reading) if self.reading else None
            return {
                "reading": reading,
                "error": self.error,
                "missing": self.missing,
                "busy": self.busy,
                "age": time.time() - reading["t"] if reading else None,
            }


codex = CodexLimits()


# ---------------------------------------------------------------------------- Claude Code's own report
_claude = {}  # stdout.jsonl path -> ((size, mtime), the newest event or None)
_claude_lock = threading.Lock()


def claude_from_stream(path):
    """The newest rate_limit_event of one Claude Code event stream, reduced as limits.claude_from_stream
    reduces it: {five_hour, seven_day (fractions), resets_at (the 7-day window's), five_hour_resets_at,
    status, t (the stream's last change)}; None when it has none."""
    path = str(path)
    try:
        info = os.stat(path)
    except OSError:
        return None
    mark = (info.st_size, info.st_mtime_ns)
    with _claude_lock:
        cached = _claude.get(path)
    if cached and cached[0] == mark:
        return cached[1]
    found = None
    try:
        with open(path, "rb") as stream:
            for raw in stream:
                if b"rate_limit_event" not in raw:
                    continue
                try:
                    event = json.loads(raw.decode("utf-8", errors="replace"))
                except ValueError:
                    continue
                if not isinstance(event, dict) or event.get("type") != "rate_limit_event":
                    continue
                info_ = _object(event.get("rate_limit_info"))
                windows = _object(info_.get("unifiedWindows"))
                seven, five = _object(windows.get("seven_day")), _object(windows.get("five_hour"))
                found = {
                    "five_hour": _number(five.get("utilization")),
                    "seven_day": _number(seven.get("utilization")),
                    # As limits.claude_from_stream: the 7-day window's reset.
                    "resets_at": _number(seven.get("resetsAt")) or _number(info_.get("resetsAt")),
                    "five_hour_resets_at": _number(five.get("resetsAt")),
                    "status": info_.get("status") if isinstance(info_.get("status"), str) else None,
                    "t": info.st_mtime,
                }
    except OSError:
        return None
    with _claude_lock:
        if len(_claude) > 2000:
            _claude.clear()
        _claude[path] = (mark, found)
    return found


def claude_limits(streams):
    """The newest rate_limit_event among some Claude Code streams (newest file first is fastest)."""
    best = None
    for path in streams:
        found = claude_from_stream(path)
        if (
            found
            and found.get("seven_day") is not None
            and (best is None or found["t"] > best["t"])
        ):
            best = found
    if best:
        best = dict(best, age=max(0.0, time.time() - best["t"]))
    return best


# ---------------------------------------------------------------------------- the weekly-limit panel
def _same_window(first, second):
    """Two readings of the same weekly window: the same reset time (within a minute)."""
    a, b = first.get("resets_at"), second.get("resets_at")
    return a is None or b is None or abs(a - b) < 60


def burn_rate(history, now, window=BURN_WINDOW, minimum=BURN_MINIMUM):
    """(points of the weekly limit used per hour, basis in words), or None.

    The window is read in whole points, which step every few minutes at most, so the rate is
    measured from a step: from the earliest step of the newest reading's window within the last
    `window` seconds of `history` ([(t, reading)], oldest first) until `now`. When the value turned
    to u_a at t_a and is u now, the true rise since t_a lies between u - u_a and u - u_a + 1; the
    middle of that is used. So a stretch without a step lowers the rate but never makes it 0. None
    when no step is that old (at least `minimum` seconds) in the window."""
    if not history:
        return None
    last_t, last = history[-1]
    stretch = []
    for t, reading in reversed(history):
        if not _same_window(reading, last):
            break  # A reset of the window (by hand or at its end) starts the history anew.
        stretch.append((t, reading))
    stretch.reverse()
    steps = [
        (t, reading)
        for (t, reading), (_, before) in zip(stretch[1:], stretch)
        if reading["used_percent"] > before["used_percent"]
    ]
    steps = [(t, reading) for t, reading in steps if t >= now - window and now - t >= minimum]
    if not steps:
        return None
    first_t, first = steps[0]
    span = max(now, last_t) - first_t
    rise = last["used_percent"] - first["used_percent"] + 0.5
    count = len(steps)
    basis = (
        f"{count} step{'s' if count != 1 else ''} of the window in the last "
        f"{_duration(span)}, from {first['used_percent']:g}%"
    )
    return max(0.0, rise / (span / 3600.0)), basis


def _duration(seconds):
    minutes = round(seconds / 60.0)
    return f"{minutes // 60}h{minutes % 60:02d}m" if minutes >= 60 else f"{minutes}m"


def weekly(run_dir, deadlines=(), now=None):
    """Everything the weekly-limit panel shows for a run folder (see the module docstring)."""
    now = time.time() if now is None else now
    state = codex.get()
    reading = state["reading"]
    rows = monitor_rows(run_dir)
    history = [(row["t"], row["codex"]) for row in rows if row["codex"]]
    baseline = read_object(os.path.join(str(run_dir), "limits_baseline.json")) if run_dir else None
    base = _codex_row(_object(baseline).get("codex_weekly")) if baseline else None
    current, source = None, None
    if reading:
        current, source = dict(reading), "live"
    if history and (current is None or history[-1][0] > current.get("t", 0) + 120):
        # The monitor read it more recently than this server (or this server cannot read it).
        current, source = dict(history[-1][1], t=history[-1][0]), "monitor"
    if current is not None and (not history or current.get("t", 0) > history[-1][0]):
        history = history + [(current.get("t") or now, current)]
    started = _number(_object(baseline).get("run_started")) if baseline else None
    if started is None and rows:
        started = rows[0]["t"]
    result = {
        "codex": None,
        "available": current is not None,
        "error": state["error"],
        "missing": state["missing"],
        "reading_age": (now - current["t"]) if current and current.get("t") else None,
        "source": source,
        "baseline": None,
        "spent_since_start": None,
        "spent_note": None,
        "burn_per_hour": None,
        "burn_basis": None,
        "projected_full_at": None,
        "warnings": [],
        "history": [],
        "claude": None,
        "account_wide": True,
        "run_started": started,
        "attribution": None,
        "now": now,
    }
    if current is None:
        return result
    result["codex"] = current
    if base:
        result["baseline"] = dict(
            base,
            t=_number(_object(baseline).get("t")),
            estimated=bool(_object(baseline).get("estimated")),
            source=str(_object(baseline).get("source") or ""),
            run_started=started,
        )
        if _same_window(base, current):
            result["spent_since_start"] = max(0.0, current["used_percent"] - base["used_percent"])
        else:
            # The window was reset (or reset by hand) since the run started: count this window only.
            first = next((r for _, r in history if _same_window(r, current)), None)
            if first is not None:
                result["spent_since_start"] = max(
                    0.0, current["used_percent"] - first["used_percent"]
                )
            result["spent_note"] = (
                "the weekly window was reset since the run started; counted from the reset"
            )
    rate = burn_rate(history, now)
    if rate is not None:
        result["burn_per_hour"], result["burn_basis"] = rate
    elif (
        started
        and result["spent_since_start"] is not None
        and result["spent_note"] is None  # After a reset the points since the start are unknown.
        and now - started >= BURN_MINIMUM
    ):
        result["burn_per_hour"] = result["spent_since_start"] / ((now - started) / 3600.0)
        result["burn_basis"] = "since the run started"
    used = current["used_percent"]
    if result["burn_per_hour"] and result["burn_per_hour"] > 0 and used < 100:
        result["projected_full_at"] = now + (100 - used) / result["burn_per_hour"] * 3600
    full = result["projected_full_at"]
    resets = current.get("resets_at")
    if used >= 100:
        result["warnings"].append(
            "The weekly limit is used up: Codex calls fail until it resets or is reset by hand."
        )
    elif full and resets and full < resets:
        result["warnings"].append(
            "At this rate the weekly limit runs out before the window resets."
        )
    later = [deadline for deadline in deadlines if deadline and deadline > now]
    if full and later and full < max(later):
        result["warnings"].append(
            "At this rate the weekly limit runs out before the running problems reach their time "
            "limit."
        )
    points = [{"t": t, "used_percent": r["used_percent"]} for t, r in history]
    result["history"] = downsample(points)
    return result


# ---------------------------------------------------------------------------- who used the weekly limit
_core = {}


def core_limits():
    """runner/limits.py (Python 3.8-compatible, standard library only) loaded as a module of its own,
    for its credit rate card and its reader of the Codex session files; None when it is missing or
    lacks them. Loaded once."""
    if "module" not in _core:
        module = None
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runner", "limits.py"
        )
        try:
            import importlib.util

            spec = importlib.util.spec_from_file_location("mh_core_limits", path)
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            for name in ("RATE_CARD", "credits", "credits_per_point", "codex_sessions"):
                if not hasattr(module, name):
                    module = None
                    break
        except Exception:  # noqa: BLE001 -- without it the panel shows no attribution.
            module = None
        _core["module"] = module
    return _core["module"]


class Sessions:
    """limits.codex_sessions(since), refreshed in the background at most every SESSIONS_TTL seconds:
    the first read of a day's session files can take a few seconds."""

    def __init__(self):
        self.lock = threading.Lock()
        self.found = {}  # since -> (monotonic time, result or None)
        self.busy = set()

    def _refresh(self, since):
        module = core_limits()
        try:
            result = module.codex_sessions(since) if module else None
        except Exception:  # noqa: BLE001 -- a damaged session file must not fail the page.
            result = None
        with self.lock:
            if len(self.found) > 8:
                self.found.clear()
            self.found[since] = (time.monotonic(), result)
            self.busy.discard(since)

    def get(self, since):
        with self.lock:
            at, result = self.found.get(since, (None, None))
            stale = at is None or time.monotonic() - at >= SESSIONS_TTL
            if stale and since not in self.busy:
                self.busy.add(since)
                threading.Thread(
                    target=self._refresh, args=(since,), name="codex-sessions", daemon=True
                ).start()
            return result


sessions = Sessions()
SESSIONS_TTL = 60.0
ORIGINS = {
    "codex_work_desktop": "the Codex desktop app",
    "codex_exec": "codex exec (a terminal or another tool)",
    "codex_cli_rs": "the Codex CLI in a terminal",
    "codex_vscode": "the Codex editor extension",
}


def run_credits(calls):
    """(credits of this run's finished Codex calls, a lower bound of its calls in flight, the calls
    whose model the rate card does not list) at the rate card of limits.py; None without it."""
    module = core_limits()
    if module is None:
        return None
    done = flight = 0.0
    unpriced = 0
    for call in calls:
        if call.get("backend") != "codex" or call.get("fake"):
            continue
        model = call.get("model")
        if call.get("status") == "running":
            live = _object(_object(call.get("live")).get("tokens"))
            # Input of unknown kind counts at the cached rate, the cheapest: a lower bound.
            value = module.credits(
                {
                    "fresh_input": 0,
                    "cached_input": _number(live.get("input")) or 0,
                    "cache_write": 0,
                    "output": _number(live.get("output")) or 0,
                    "reasoning": _number(live.get("reasoning")) or 0,
                },
                model,
            )
            flight += value or 0.0
            continue
        tokens = call.get("tokens")
        if not isinstance(tokens, dict):
            continue
        value = module.credits(tokens, model)
        if value is None:
            unpriced += 1
            continue
        done += value
    return round(done, 1), round(flight, 1), unpriced


def attribute(result, calls, now=None):
    """Add to a weekly() result what used the account's weekly window since the run started (AM3):
    this run (its Codex calls at the rate card: exact for finished calls, a lower bound for those in
    flight), the other Codex sessions of the account (its session files: the desktop app, other
    terminals) and what neither explains, in credits and in points (credits_per_point of the plan),
    with this run's own pace and when it alone would use up the window. Everything is an estimate."""
    now = time.time() if now is None else now
    module = core_limits()
    started = result.get("run_started")
    current = result.get("codex")
    if module is None or not started or current is None:
        return result
    mine = run_credits(calls)
    others = sessions.get(started)
    plan = current.get("plan")
    try:
        rate = module.credits_per_point(plan)
    except Exception:  # noqa: BLE001
        return result
    per_point = _number(_object(rate).get("credits_per_point"))
    if not per_point or mine is None:
        return result
    done, flight, unpriced = mine
    found = {
        "estimated": True,
        "credits_per_point": per_point,
        "basis": str(_object(rate).get("basis") or "plan default"),
        "plan": plan,
        "run_credits": done,
        "run_points": round(done / per_point, 2),
        "run_in_flight_credits": flight,
        "run_in_flight_points": round(flight / per_point, 2),
        "run_unpriced_calls": unpriced,
        "other": None,
        "unexplained_points": None,
        "measured_credits_per_point": None,
        "burn_run_per_hour": None,
        "projected_full_at_run": None,
        "pending": others is None,
    }
    spent = result.get("spent_since_start")
    if others is not None:
        groups = {}
        for thread in others.get("threads") or []:
            key = (
                thread.get("originator") or "",
                thread.get("model") or "",
                thread.get("effort") or "",
            )
            entry = groups.setdefault(
                key,
                {
                    "where": ORIGINS.get(key[0], key[0] or "unknown"),
                    "model": key[1] or None,
                    "effort": key[2] or None,
                    "folders": [],  # where they run (cwd), at most 3
                    "threads": 0,
                    "subagents": 0,
                    "requests": 0,
                    "credits": 0.0,
                    "last": None,
                },
            )
            entry["threads"] += 1
            folder = thread.get("cwd")
            if isinstance(folder, str) and folder and folder not in entry["folders"]:
                if len(entry["folders"]) < 3:
                    entry["folders"].append(folder)
                else:
                    entry["more_folders"] = entry.get("more_folders", 0) + 1
            entry["subagents"] += int(bool(thread.get("subagent")))
            entry["requests"] += int(_number(thread.get("requests")) or 0)
            entry["credits"] = round(entry["credits"] + (_number(thread.get("credits")) or 0), 1)
            last = _number(thread.get("last"))
            if last is not None and (entry["last"] is None or last > entry["last"]):
                entry["last"] = last
        other = round(_number(others.get("total_credits")) or 0.0, 1)
        found["other"] = {
            "credits": other,
            "points": round(other / per_point, 2),
            "threads": sum(group["threads"] for group in groups.values()),
            "groups": sorted(groups.values(), key=lambda group: -group["credits"])[:8],
        }
        if spent is not None:
            found["unexplained_points"] = round(
                spent - found["run_points"] - found["run_in_flight_points"] - other / per_point, 2
            )
            if spent >= 5 and (other + done + flight) > 0:
                found["measured_credits_per_point"] = round((other + done + flight) / spent, 1)
    hours = (now - started) / 3600.0
    if hours * 3600 >= BURN_MINIMUM and done + flight > 0:
        pace = (done + flight) / per_point / hours
        found["burn_run_per_hour"] = round(pace, 3)
        used = current.get("used_percent")
        if used is not None and used < 100 and pace > 0:
            found["projected_full_at_run"] = now + (100 - used) / pace * 3600
    result["attribution"] = found
    return result


# ---------------------------------------------------------------------------- waiting calls (runtime)
def waiting(run_dir):
    """<run_dir>/waiting.json, which the runner keeps while calls wait to be tried again (a failure
    that may pass: the provider, the network; it removes the file when none waits): {since, reason,
    calls [{role, problem, call, reason, attempts, last_error, since, next_check, state}],
    next_check, retry_now_file}, or None."""
    if not run_dir:
        return None
    found = read_object(os.path.join(str(run_dir), "waiting.json"))
    if not found:
        return None
    calls = []
    for item in found.get("calls") if isinstance(found.get("calls"), list) else []:
        if isinstance(item, dict):
            calls.append(
                {
                    "role": str(item.get("role") or "")[:40],
                    "problem": str(item.get("problem") or "")[:200],
                    "call": str(item.get("call") or "")[:1000],
                    "reason": str(item.get("reason") or "")[:40],
                    "attempts": _number(item.get("attempts")),
                    "last_error": str(item.get("last_error") or "")[:500],
                    "since": _number(item.get("since")),
                    "next_check": _number(item.get("next_check")),
                    "state": str(item.get("state") or "")[:20],
                }
            )
    return {
        "since": _number(found.get("since")),
        "reason": str(found.get("reason") or "unknown")[:40],
        "calls": calls[:200],
        "next_check": _number(found.get("next_check")),
        # The runner names the file that makes the waiting calls try again at once, when it
        # offers one.
        "can_retry_now": bool(found.get("retry_now_file")),
        "retry_now": os.path.isfile(os.path.join(str(run_dir), "retry-now")),
    }


# ---------------------------------------------------------------------------- adaptive parallel
def throttle(run_dir):
    """<run_dir>/throttle.json, which the runner keeps while a for_each step runs with
    runner.adaptive_parallel (runner/throttle.py; it removes the file when the step ends): how many
    of the step's runs may go at once now and how many run, and whether a busy backend holds new
    runs until a probe succeeds. {step, round, allowed, ceiling, running, restarting (stopped runs
    that will start again), held, held_since, reason, probing, next_probe, probes, updated}, or
    None."""
    if not run_dir:
        return None
    found = read_object(os.path.join(str(run_dir), "throttle.json"))
    if not found or _number(found.get("allowed")) is None:
        return None
    return {
        "step": str(found.get("step") or "")[:100],
        "round": _number(found.get("round")),
        "allowed": _number(found.get("allowed")),
        "ceiling": _number(found.get("ceiling")),
        "running": _number(found.get("running")),
        "restarting": _number(found.get("restarting")),
        "held": bool(found.get("held")),
        "held_since": _number(found.get("held_since")),
        "reason": str(found.get("reason") or "")[:300],
        "probing": bool(found.get("probing")),
        "next_probe": _number(found.get("next_probe")),
        "probes": _number(found.get("probes")),
        "updated": _number(found.get("updated")),
    }


def pauses_supported(run_dir=None):
    """Whether the runner next to the UI pauses the whole run when the usage limit is reached
    (everything saved, Continue resumes): True when runner/runtime.py has the pause protocol
    (runtime.Interruption), False when it does not; None when it cannot be read."""
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    try:
        with open(os.path.join(root, "runner", "runtime.py"), "rb") as stream:
            return b"class Interruption" in stream.read()
    except OSError:
        return None


# ---------------------------------------------------------------------------- memory (RAM)
def summary_of(rows):
    """A resources.json-like summary of an episode's samples (for one that has not ended yet)."""
    if not rows:
        return None
    peak = max(rows, key=lambda row: row["total_mb"])
    roles = sorted({name for row in rows for name in row["by_role"]})
    mb_seconds = sum(a["total_mb"] * (b["t"] - a["t"]) for a, b in zip(rows, rows[1:]))
    return {
        "peak_mb": peak["total_mb"],
        "peak_at": peak["t"],
        "peak_by_role": dict(peak["by_role"]),
        "peak_top": list(peak["top"]),
        "average_mb": round(sum(row["total_mb"] for row in rows) / len(rows), 1),
        "mb_seconds": round(mb_seconds, 1),
        "samples": len(rows),
        "first": rows[0]["t"],
        "last": rows[-1]["t"],
        "peak_by_role_max": {
            name: max(row["by_role"].get(name, 0) for row in rows) for name in roles
        },
        "source": "resources.jsonl, so far",
        "current_mb": rows[-1]["total_mb"],
    }


def _summary_file(solver):
    found = read_object(os.path.join(str(solver), "resources.json"))
    if not found or _number(found.get("peak_mb")) is None:
        return None
    return found


def episode_memory(solver, series=True):
    """One episode's memory: {summary, series (by role, at most POINTS samples), roles, ended}.
    resources.json (the summary written when it ended) wins; until then it is computed from
    resources.jsonl. None when the episode has no sample at all."""
    rows = resource_rows(solver)
    summary = _summary_file(solver)
    ended = summary is not None
    if summary is None:
        summary = summary_of(rows)
    if summary is None:
        return None
    found = {"summary": summary, "ended": ended, "roles": list(ROLES), "series": []}
    if series:
        found["series"] = [
            {
                "t": row["t"],
                "total_mb": row["total_mb"],
                **{name: row["by_role"].get(name, 0) for name in ROLES},
            }
            for row in downsample_peak(rows, "total_mb")
        ]
        extra = sorted({name for row in rows for name in row["by_role"]} - set(ROLES))
        if extra:
            found["roles"] = list(ROLES) + extra
            for point, row in zip(found["series"], downsample_peak(rows, "total_mb")):
                for name in extra:
                    point[name] = row["by_role"].get(name, 0)
    return found


def peak_of(solver):
    """The peak resident memory of one episode in MB, as the selection counts it
    (resources.episode_summary): its resources.json, else the highest of its resources.jsonl
    samples (a monitor may have stopped before it wrote the summary), else None."""
    summary = _summary_file(solver)
    if summary is not None:
        return _number(summary.get("peak_mb"))
    rows = resource_rows(solver)
    return max(row["total_mb"] for row in rows) if rows else None


def run_memory(run_dir, names=None):
    """The run's memory from monitor.jsonl: the newest sample (run total, controller and every
    running episode), the peak so far, and the series of the run total and of each episode (at most
    POINTS samples each). `names` maps an episode folder name to what the page calls it."""
    rows = monitor_rows(run_dir)
    if not rows:
        return None
    names = names or {}
    last = rows[-1]
    totals = [row for row in rows if row["run_total_mb"] is not None]
    peak = max(totals, key=lambda row: row["run_total_mb"]) if totals else None
    episodes = {}
    for row in rows:
        for name, mb in row["episodes"].items():
            entry = episodes.setdefault(
                name,
                {"name": name, "label": names.get(name), "peak_mb": 0.0, "first": row["t"]},
            )
            entry["peak_mb"] = max(entry["peak_mb"], mb)
            entry["last"] = row["t"]
    for entry in episodes.values():
        entry["current_mb"] = last["episodes"].get(entry["name"])
        entry["running"] = entry["name"] in last["episodes"]
    # One row per kept sample: the run total, the controller and every episode's total at that time.
    series = [
        dict(
            {
                "t": row["t"],
                "run_total_mb": row["run_total_mb"],
                "controller_mb": row["controller_mb"],
            },
            **row["episodes"],
        )
        for row in downsample_peak(totals, "run_total_mb")
    ]
    return {
        "t": last["t"],
        "age": max(0.0, time.time() - last["t"]),
        "run_total_mb": last["run_total_mb"],
        "controller_mb": last["controller_mb"],
        "current": [
            {"name": name, "label": names.get(name), "mb": mb}
            for name, mb in sorted(last["episodes"].items())
        ],
        "peak_mb": peak["run_total_mb"] if peak else None,
        "peak_at": peak["t"] if peak else None,
        "series": series,
        "episodes": sorted(episodes.values(), key=lambda entry: entry["first"]),
        "samples": len(rows),
    }


def forget():
    with _followers_lock:
        _followers.clear()
    with _claude_lock:
        _claude.clear()
