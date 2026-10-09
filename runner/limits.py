"""Usage limits of the CLI accounts: the Codex weekly window, Claude Code's rate-limit events, and
what the Codex sessions on this account consumed.

Standard library only and Python 3.8-compatible (the UI server may import it). Nothing here makes
a model call: `codex app-server` answers `account/rateLimits/read` from the account's state, Claude
Code writes a `rate_limit_event` into each call's stream (stdout.jsonl), and the Codex session
files (~/.codex/sessions) are only read.

Credits: OpenAI's credit rate card counts tokens in credits per million, by model (RATE_CARD). The
weekly limit of a ChatGPT plan is spent in points (percent of the window); how many credits make a
point depends on the plan and is only known roughly (credits_per_point). Every figure derived from
them is an estimate, and the window is account-wide: it includes everything else the account does
(the Codex desktop app, other terminals), not only this run.
"""

import calendar
import json
import os
import queue
import signal
import subprocess
import threading
import time

WEEKLY_MINUTES = 10080  # a 7-day window, as `codex app-server` reports it

# Credits per million tokens (fresh input, cached input, cache write, output with reasoning), from
# OpenAI's rate card. Prompts over 272K input tokens cost twice the input rates and 1.5 times the
# output rate, and Fast mode twice everything; neither is applied here (the session files do not
# say), so the figures are lower bounds for such requests. The included limits of a plan use
# their own multipliers: credits only approximate how fast the weekly window fills.
RATE_CARD = {
    "gpt-6.1-sol": (50.0, 2.5, 62.5, 250.0),
    "gpt-6-sol": (50.0, 5.0, 62.5, 250.0),
    "gpt-6-astra": (250.0, 25.0, 312.5, 1250.0),
    "gpt-6-luna": (2.5, 0.25, 3.125, 12.5),
    "gpt-5.6-sol": (100.0, 10.0, 125.0, 500.0),
}
# Credits per point (1% of the weekly window) by plan; measured from the user's own runs (edu_pro
# 157 credits per point; pro about 2.1 times larger). credits_per_point() refines them.
POINT_CREDITS = {"pro": 330.0, "edu_pro": 157.0}
REFINE_POINTS = 5  # points of the window a refinement needs at least


def kill_tree(process):
    """Kill a process and everything in its group (it was started in a session of its own)."""
    try:
        if os.name == "nt":
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (OSError, ValueError):
        pass
    try:
        process.kill()
    except OSError:
        pass


def codex_rate_limits(command=("codex",), timeout=20, stop=None, env=None):
    """The `rateLimits` object of `codex app-server`'s account/rateLimits/read, or None; never
    raises. One app-server session over stdio (initialize, initialized, the read), started in a
    process group of its own and killed with it when done, so a wrapper (the npm `codex` shim)
    leaves nothing behind. `stop` (a threading.Event) ends the wait early. `env`: the server's
    environment (run.py gives the cleaned one of every CLI, runtime.cli_environment); None: this
    process's."""
    try:
        process = subprocess.Popen(
            list(command) + ["app-server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            start_new_session=os.name != "nt",
            env=env,
        )
    except (OSError, ValueError, TypeError):
        return None
    lines = queue.Queue()

    def pump():
        # This thread alone reads and closes stdout: closing it from the caller would block while
        # a read is in progress (a child that holds the pipe open keeps it so).
        try:
            for line in process.stdout:
                lines.put(line)
        except (OSError, ValueError):
            pass
        lines.put(None)
        try:
            process.stdout.close()
        except (OSError, ValueError):
            pass

    threading.Thread(target=pump, name="app-server", daemon=True).start()
    deadline = time.monotonic() + timeout

    def send(message):
        process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

    def reply(wanted):
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or (stop is not None and stop.is_set()):
                return None
            try:
                line = lines.get(timeout=min(remaining, 0.5))
            except queue.Empty:
                continue
            if line is None:
                return None
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict) and message.get("id") == wanted:
                return message

    try:
        send(
            {
                "id": 1,
                "method": "initialize",
                "params": {"clientInfo": {"name": "mh", "version": "0"}},
            }
        )
        if reply(1) is None:
            return None
        send({"method": "initialized"})
        send({"id": 2, "method": "account/rateLimits/read", "params": None})
        found = ((reply(2) or {}).get("result") or {}).get("rateLimits")
        return found if isinstance(found, dict) else None
    except Exception:  # noqa: BLE001 -- a reader of the account's state must never fail a run.
        return None
    finally:
        kill_tree(process)
        try:
            process.stdin.close()
        except Exception:  # noqa: BLE001, S110
            pass
        try:
            process.wait(timeout=5)
        except Exception:  # noqa: BLE001, S110
            pass


def codex_weekly(command=("codex",), timeout=20, stop=None, env=None):
    """The Codex account's weekly window, or None when it cannot be read; never raises.

    {"used_percent", "window_minutes", "resets_at" (epoch seconds), "plan", "credits"}. The figure
    is account-wide: it includes everything else the account does. `env` as for
    codex_rate_limits."""
    return weekly_window(codex_rate_limits(command, timeout, stop, env))


def windows_of(limits):
    if not isinstance(limits, dict):
        return []
    windows = [limits.get(key) for key in ("primary", "secondary")]
    return [window for window in windows if isinstance(window, dict)]


def weekly_window(limits):
    """The monitor's codex_weekly record from an account/rateLimits/read result, or None."""
    windows = windows_of(limits)
    weekly = [w for w in windows if w.get("windowDurationMins") == WEEKLY_MINUTES]
    window = (weekly or windows or [None])[0]
    if window is None or not isinstance(window.get("usedPercent"), (int, float)):
        return None
    credits = limits.get("credits")
    return {
        "used_percent": window["usedPercent"],
        "window_minutes": window.get("windowDurationMins"),
        "resets_at": window.get("resetsAt"),
        "plan": limits.get("planType"),
        "credits": credits.get("balance") if isinstance(credits, dict) else None,
    }


def claude_from_stream(path):
    """The newest rate_limit_event in a Claude Code stream (stdout.jsonl), or None.

    {"five_hour", "seven_day" (utilization, a fraction of the window), "resets_at" (the 7-day
    window's reset, epoch seconds, or None), "five_hour_resets_at", "status", "t" (the file's
    mtime)}. The figures are account-wide."""
    newest = None
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if "rate_limit_event" not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and event.get("type") == "rate_limit_event":
                    newest = event
        mtime = os.path.getmtime(path)
    except OSError:
        return None
    if newest is None:
        return None
    info = newest.get("rate_limit_info")
    info = info if isinstance(info, dict) else {}
    windows = info.get("unifiedWindows")
    windows = windows if isinstance(windows, dict) else {}

    def window(name):
        value = windows.get(name)
        return value if isinstance(value, dict) else {}

    def fraction(name):
        value = window(name).get("utilization")
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        return float(value)

    five, seven = fraction("five_hour"), fraction("seven_day")
    if five is None and seven is None and info.get("status") is None:
        return None
    # The event's own resetsAt belongs to its rateLimitType (usually the five-hour window).
    weekly_reset = window("seven_day").get("resetsAt")
    if weekly_reset is None and info.get("rateLimitType") == "seven_day":
        weekly_reset = info.get("resetsAt")
    return {
        "five_hour": five,
        "seven_day": seven,
        "resets_at": weekly_reset,
        "five_hour_resets_at": window("five_hour").get("resetsAt"),
        "status": info.get("status"),
        "t": mtime,
    }


# --- Credits -------------------------------------------------------------------------------

CATEGORIES = ("fresh_input", "cached_input", "cache_write", "output", "reasoning")


def count(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return 0
    return int(value)


def categories(usage):
    """Token categories of a usage record: a tokens block (fresh_input, cached_input, cache_write,
    output without reasoning, reasoning) or Codex's inclusive counts (input_tokens with cached and
    cache-write tokens, output_tokens with reasoning; or input/cached/cache_write/output/reasoning
    as runtime.usage_of has them)."""
    usage = usage if isinstance(usage, dict) else {}
    if "fresh_input" in usage:
        return {key: count(usage.get(key)) for key in CATEGORIES}
    cached = count(usage.get("cached_input_tokens", usage.get("cached")))
    written = count(usage.get("cache_write_input_tokens", usage.get("cache_write")))
    reasoning = count(usage.get("reasoning_output_tokens", usage.get("reasoning")))
    inputs = count(usage.get("input_tokens", usage.get("input")))
    output = count(usage.get("output_tokens", usage.get("output")))
    return {
        "fresh_input": max(inputs - cached - written, 0),
        "cached_input": cached,
        "cache_write": written,
        "output": max(output - reasoning, 0),
        "reasoning": reasoning,
    }


def credits(usage, model):
    """Credits of a usage record at RATE_CARD for `model` (reasoning counts as output), or None for
    a model the card does not list."""
    card = RATE_CARD.get(model) if isinstance(model, str) else None
    if card is None:
        return None
    tokens = categories(usage)
    value = (
        tokens["fresh_input"] * card[0]
        + tokens["cached_input"] * card[1]
        + tokens["cache_write"] * card[2]
        + (tokens["output"] + tokens["reasoning"]) * card[3]
    ) / 1e6
    return round(value, 3)


def credits_per_point(plan, history=None):
    """How many credits make one point (1%) of the weekly window: {"credits_per_point", "plan",
    "basis", "estimated": True}.

    The default is POINT_CREDITS[plan] (330 for any plan it does not list). history = {"credits":
    the credits consumed in a period, this run's and other sessions' together, "points": the
    points the window rose meanwhile}: with at least REFINE_POINTS points it gives the measured
    ratio instead. Always an estimate."""
    default = POINT_CREDITS.get(plan, POINT_CREDITS["pro"])
    result = {
        "credits_per_point": default,
        "plan": plan,
        "basis": "plan default",
        "estimated": True,
    }
    if isinstance(history, dict):
        spent, points = history.get("credits"), history.get("points")
        if (
            isinstance(spent, (int, float))
            and isinstance(points, (int, float))
            and not isinstance(points, bool)
            and points >= REFINE_POINTS
            and spent > 0
        ):
            result.update(
                credits_per_point=round(spent / points, 1),
                basis=f"measured: {spent:,.0f} credits over {points:g} points",
            )
    return result


# --- Codex sessions on this account ----------------------------------------------------------

SESSIONS = os.path.join(os.path.expanduser("~"), ".codex", "sessions")
# The originator of the goal sessions that this runner starts through `codex app-server` (its
# initialize clientInfo name). They are persisted threads, so they appear in the session files,
# but they are this run's own work, not what the rest of the account does.
OWN_ORIGINATORS = ("mh_goal",)
# Where this runner's own `codex exec` calls work. They keep their threads too (since 2026-10-09,
# so that Continue resumes them), as `codex exec` (originator codex_exec), and a thread's session
# file names its working folder (cwd): the proposer's workspace, a judge's folder under private/,
# a harness episode's under sandbox/, a researcher's: in a run's or a research session's records,
# under runs/ in the shipped layout. codex_sessions(own=...) names other folders.
OWN_FOLDERS = (os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "runs"),)
_SESSION_CACHE = {}  # path -> per-file state (read incrementally)
_SESSION_LOCK = threading.Lock()


def session_files(root, since):
    """rollout-*.jsonl files under root modified at or after `since` (epoch seconds)."""
    found = []
    for folder, _, names in os.walk(root):
        for name in names:
            if name.startswith("rollout-") and name.endswith(".jsonl"):
                path = os.path.join(folder, name)
                try:
                    info = os.stat(path)
                except OSError:
                    continue
                if info.st_mtime >= since:
                    found.append((path, info.st_size, info.st_mtime))
    return found


def epoch(text):
    """Epoch seconds of an ISO timestamp such as 2026-10-04T15:24:13.083Z, or None."""
    if not isinstance(text, str) or len(text) < 19:
        return None
    try:
        parsed = time.strptime(text[:19], "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    seconds = float(calendar.timegm(parsed))
    if len(text) > 20 and text[19] == ".":
        digits = "".join(c for c in text[20:26] if c.isdigit())
        seconds += float("0." + digits) if digits else 0.0
    return seconds


def _read_session(path, size, mtime):
    """Bring the cached state of one session file up to date, reading only what was appended."""
    state = _SESSION_CACHE.get(path)
    if state is None or size < state["offset"]:
        state = {"offset": 0, "partial": "", "meta": None, "turns": {}, "requests": []}
        _SESSION_CACHE[path] = state
    if state.get("size") == size and state.get("mtime") == mtime:
        return state
    try:
        with open(path, "rb") as stream:
            stream.seek(state["offset"])
            data = stream.read()
    except OSError:
        return state
    state["offset"] += len(data)
    state["size"], state["mtime"] = size, mtime
    text = state["partial"] + data.decode("utf-8", "replace")
    lines = text.split("\n")
    state["partial"] = lines.pop()  # an unfinished last line, completed by a later read
    for line in lines:
        if state["meta"] is None and '"session_meta"' in line:
            record = _json(line)
            payload = record.get("payload") if isinstance(record, dict) else None
            if isinstance(payload, dict):
                source = payload.get("source")
                state["meta"] = {
                    "id": payload.get("id"),
                    "cwd": payload.get("cwd"),
                    "originator": payload.get("originator"),
                    "subagent": isinstance(source, dict) and "subagent" in source,
                    "parent": payload.get("parent_thread_id"),
                }
            continue
        if '"turn_context"' in line:
            record = _json(line)
            payload = record.get("payload") if isinstance(record, dict) else None
            if isinstance(payload, dict) and payload.get("turn_id"):
                state["turns"][payload["turn_id"]] = (payload.get("model"), payload.get("effort"))
                state["last_turn"] = payload["turn_id"]
            continue
        if '"token_usage_record"' in line:
            record = _json(line)
            payload = record.get("payload") if isinstance(record, dict) else None
            if not isinstance(payload, dict) or not isinstance(payload.get("usage"), dict):
                continue
            state["requests"].append(
                (
                    epoch(record.get("timestamp")),
                    payload.get("turn_id"),
                    payload.get("root_turn_id"),
                    payload.get("thread_id"),
                    categories(payload["usage"]),
                )
            )
    return state


def _json(line):
    try:
        return json.loads(line)
    except ValueError:
        return None


def own_folder(cwd, folders):
    """Whether a thread's working folder lies in one of `folders` (real paths)."""
    if not isinstance(cwd, str) or not cwd:
        return False
    real = os.path.realpath(cwd)
    return any(real == folder or real.startswith(folder + os.sep) for folder in folders)


def codex_sessions(since_epoch, root=None, own=None):
    """What the Codex sessions in the session files consumed since `since_epoch`, per thread.

    {"threads": [{"id", "model", "effort", "cwd", "originator", "subagent", "requests", "first",
    "last", "tokens" (by category), "credits"}], "total_credits", "by_model": {model: {"requests",
    "tokens", "credits"}}, "files"}. Only files modified since then are read, and each only from
    where the previous call stopped (the state is kept per file by size and mtime), so a refresh
    every 30-60 s stays cheap. A run's own calls keep their threads, so they are in the session
    files too, and are skipped: its goal sessions by their originator (OWN_ORIGINATORS), its exec
    calls by their working folder (`own`: folders, by default OWN_FOLDERS). The threads are
    everything else on this machine's Codex account (the desktop app, other terminals).
    Credits are RATE_CARD estimates; a model the card does not list has "credits": None in
    by_model."""
    root = root or SESSIONS
    folders = [os.path.realpath(folder) for folder in (OWN_FOLDERS if own is None else own)]
    threads = {}
    by_model = {}
    total = 0.0
    with _SESSION_LOCK:
        files = session_files(root, since_epoch) if os.path.isdir(root) else []
        for path, size, mtime in files:
            state = _read_session(path, size, mtime)
            meta = state.get("meta") or {}
            if meta.get("originator") in OWN_ORIGINATORS or own_folder(meta.get("cwd"), folders):
                continue
            for at, turn, root_turn, thread, tokens in state["requests"]:
                if at is None or at < since_epoch:
                    continue
                model, effort = (
                    state["turns"].get(turn)
                    or state["turns"].get(root_turn)
                    or (state["turns"].get(state.get("last_turn")) or (None, None))
                )
                key = thread or meta.get("id") or path
                entry = threads.get(key)
                if entry is None:
                    entry = threads[key] = {
                        "id": key,
                        "model": model,
                        "effort": effort,
                        "cwd": meta.get("cwd"),
                        "originator": meta.get("originator"),
                        "subagent": bool(meta.get("subagent")),
                        "requests": 0,
                        "first": at,
                        "last": at,
                        "tokens": {name: 0 for name in CATEGORIES},
                        "credits": 0.0,
                    }
                entry["requests"] += 1
                entry["first"], entry["last"] = min(entry["first"], at), max(entry["last"], at)
                entry["model"], entry["effort"] = model or entry["model"], effort or entry["effort"]
                for name in CATEGORIES:
                    entry["tokens"][name] += tokens[name]
                value = credits(tokens, model)
                shared = by_model.setdefault(
                    model or "unknown",
                    {"requests": 0, "tokens": {name: 0 for name in CATEGORIES}, "credits": 0.0},
                )
                shared["requests"] += 1
                for name in CATEGORIES:
                    shared["tokens"][name] += tokens[name]
                if value is None:
                    # A model the rate card does not list: its tokens are counted, not credited.
                    entry["unpriced_requests"] = entry.get("unpriced_requests", 0) + 1
                    shared["credits"] = None
                    continue
                entry["credits"] = round(entry["credits"] + value, 3)
                if shared["credits"] is not None:
                    shared["credits"] = round(shared["credits"] + value, 3)
                total += value
    rows = sorted(threads.values(), key=lambda entry: -(entry["last"] or 0))
    return {
        "threads": rows,
        "total_credits": round(total, 3),
        "by_model": by_model,
        "files": len(files),
    }
