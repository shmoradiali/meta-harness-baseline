"""Token views of any scope (GET /api/tokens): the calls of a run that a round, a problem and a
role pick, their totals exactly as the ledger counts them (ledger.usage_totals), the calls in time
order, and the tokens used over time per role.

The curve of a call is made from the finest timestamped record it has:

* a Codex goal session: appserver.jsonl, every app-server message with the time it arrived ("t").
  thread/tokenUsage/updated gives the thread's running total. A resumed session goes on in the same
  thread, and the total goes on with it (it does not start again), so what a call spent is the
  growth of the total during the call, counted as runner/goal.py's Meter counts it: a report about
  a turn this call did not start (the total the server repeats when it resumes a thread) only sets
  the starting point. Every thread of the log counts, so a sub-agent's thread is in the call's
  curve too. Without appserver.jsonl: the usage.updated events of its stdout.jsonl (what the call
  had spent so far, with "at").
* Claude Code: the usage of each message of its stdout.jsonl (main agent and sub-agents alike), at
  the time of its newest assistant event ("timestamp"); the final count of a message comes with
  its message_delta event. A message without a time is not drawn: no time is made up.
* anything else (codex exec: its stream has no times, and its tokens come when its turn ends):
  one step at the end of the call.

A finished call ends exactly at its ledger figures: when its records hold fewer tokens than its
totals (a sub-agent its stream does not show, say), the rest is a step at its end; a kind of token
above its total is scaled down to it. Both are said in `notes`. A call that is still running adds
what it has reported so far (a goal session's running total is exact). Its live estimate is never
drawn. Weighted tokens use each call's weights, as the ledger does.

Each file is read once per version (path, size, mtime), and a growing file from where the last read
stopped; only the lines that can matter are parsed. Nothing is written.
"""

from __future__ import annotations

import calendar
import os
import re
import threading
import time
from urllib.parse import unquote

import ledger

# A call's inclusive counts, as codex exec names them (input holds the cached input and the cache
# writes; output holds the reasoning).
EXEC_KEYS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)
ZERO = (0, 0, 0, 0, 0)
# What a curve adds up: fresh input, cached input, cache writes and the whole output (visible and
# reasoning, which weigh the same).
PARTS = ("fresh_input", "cached_input", "cache_write", "output")
ROLE_ORDER = ("proposer", "base_model", "judge", "researcher")
ROLE_WORDS = {
    "proposer": "Proposer",
    "base_model": "Base model",
    "judge": "Judge",
    "researcher": "Researcher",
}
POINTS = 240  # At most about this many points per series: plenty for a chart 560 units wide.
CHUNK = 8 << 20  # A large file is read in pieces of this size.
LIMIT = 4000  # Files followed at once; the least recently used is forgotten first.
ISO = re.compile(r"(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d):(\d\d)(\.\d+)?(Z|[+-]\d\d:?\d\d)?$")

_lock = threading.Lock()
_traces = {}  # path -> Trace, which follows that file as it grows
READS = {"files": 0, "bytes": 0}  # how much was read from disk (the tests and the timings look)


# ---------------------------------------------------------------------------- reading the records
def iso_time(text):
    """Epoch seconds of an ISO 8601 time as Claude Code writes it (2026-10-08T14:04:50.192Z); a time
    without a zone is local time. None when it is no such time."""
    match = ISO.match(text.strip()) if isinstance(text, str) else None
    if not match:
        return None
    parts = tuple(int(match.group(index)) for index in range(1, 7)) + (0, 0, -1)
    zone = match.group(8)
    try:
        if zone:
            value = calendar.timegm(parts)
            if zone != "Z":
                digits = zone[1:].replace(":", "")
                offset = int(digits[:2]) * 3600 + int(digits[2:]) * 60
                value -= offset if zone[0] == "+" else -offset
        else:
            value = time.mktime(parts)
    except (ValueError, OverflowError):
        return None
    value += float(match.group(7) or 0)
    return value if value > 0 else None


def _parsed(raw):
    try:
        event = ledger.loads(raw.decode("utf-8", errors="replace"))
    except ValueError:
        return None
    return event if isinstance(event, dict) else None


def _inclusive(raw):
    """(input, cached, cache_write, output, reasoning) of a usage record, in any of the names Codex
    gives them (ledger.exec_usage)."""
    found = ledger.exec_usage(raw) if isinstance(raw, dict) else {}
    return tuple(found.get(key, 0) for key in EXEC_KEYS)


class Trace:
    """Follows one file as it grows. Only the bytes added since the last read are read, and only
    the lines that hold one of `marks` are parsed (they are found with a byte search, so a large
    file costs little more than reading it)."""

    marks = ()

    def __init__(self, path, inode, hint=None):
        self.path, self.inode, self.hint = path, inode, hint
        self.offset = 0
        self.seen = None  # (size, mtime_ns) at the last read

    def follow(self):
        READS["files"] += 1
        with open(self.path, "rb") as stream:
            stream.seek(self.offset)
            rest = b""
            while True:
                chunk = stream.read(CHUNK)
                if not chunk:
                    break
                READS["bytes"] += len(chunk)
                data = rest + chunk
                cut = data.rfind(b"\n") + 1
                if cut:
                    self.scan(data[:cut])
                    self.offset += cut
                rest = data[cut:]
        # The last line has no line end yet: unless it is a whole event already, it is still being
        # written and is read again next time.
        if rest.strip() and any(mark in rest for mark in self.marks):
            event = _parsed(rest)
            if event is not None:
                self.take(event)
                self.offset += len(rest)

    def scan(self, block):
        """Parse the lines of `block` (whole lines) that hold a mark, in their order."""
        starts = set()
        for mark in self.marks:
            at = block.find(mark)
            while at >= 0:
                starts.add(block.rfind(b"\n", 0, at) + 1)
                end = block.find(b"\n", at)
                at = block.find(mark, end) if end >= 0 else -1
        for start in sorted(starts):
            end = block.find(b"\n", start)
            event = _parsed(block[start : end if end >= 0 else len(block)])
            if event is not None:
                self.take(event)

    def take(self, event):
        try:
            self.event(event)
        except ledger.ODD_SHAPE:
            pass  # A line of an unexpected shape says nothing about tokens.

    def event(self, event):
        raise NotImplementedError


class AppServerTrace(Trace):
    """appserver.jsonl of a goal session: what the call had spent by when, from the threads'
    running totals (`hint`: the call's own thread, from goal.json; else the first one the log
    names). Another thread is a sub-agent's, counted as runner/goal.py counts it: from its first
    report when the call started it (a subAgentActivity item "started") or started the turn the
    report is about, else from the total it reported first (a sub-agent of an earlier call)."""

    marks = (b"thread/tokenUsage/updated", b"turn/started", b'"subAgentActivity"')
    METHODS = ("turn/started", "thread/tokenUsage/updated", "item/started", "item/completed")

    def __init__(self, path, inode, hint=None):
        super().__init__(path, inode, hint)
        self.main = hint
        self.turns = set()  # the turns started during this call
        self.spawned = set()  # the sub-agents' threads started during this call
        self.meters = {}  # thread id -> [the total at its last report, what it spent in this call]
        self.points = []  # (t, inclusive counts): what the call had spent by then, all threads

    def event(self, event):
        message = event.get("msg") if isinstance(event.get("msg"), dict) else {}
        params = message.get("params") if isinstance(message.get("params"), dict) else {}
        method = message.get("method")
        if event.get("dir", "in") != "in" or method not in self.METHODS:
            return
        thread = params.get("threadId") if isinstance(params.get("threadId"), str) else ""
        if method in ("item/started", "item/completed"):
            item = params.get("item") if isinstance(params.get("item"), dict) else {}
            started = item.get("type") == "subAgentActivity" and item.get("kind") == "started"
            if started and isinstance(item.get("agentThreadId"), str):
                self.spawned.add(item["agentThreadId"])
            return
        if self.main is None and thread:
            self.main = thread
        if method == "turn/started":
            turn = params.get("turn") if isinstance(params.get("turn"), dict) else {}
            if isinstance(turn.get("id"), str):
                self.turns.add(turn["id"])
            return
        usage = params.get("tokenUsage") if isinstance(params.get("tokenUsage"), dict) else {}
        total, last = _inclusive(usage.get("total")), _inclusive(usage.get("last"))
        ran_here = params.get("turnId") in self.turns or (thread != self.main and thread in self.spawned)
        if self.update(thread, total, last, ran_here):
            t = ledger.measure(event.get("t"))
            if t is not None:
                spent = [meter[1] for meter in self.meters.values()]
                self.points.append((t, tuple(sum(values) for values in zip(*spent))))

    def update(self, thread, total, last, ran_here):
        """runner/goal.py's Meter.update for one thread: True when the call spent something new."""
        if not any(total):  # a marker without usage
            return False
        meter = self.meters.get(thread)
        if meter is None:
            if not ran_here:  # The total before this call: where its spending starts.
                self.meters[thread] = [total, ZERO]
                return False
            meter = self.meters[thread] = [tuple(max(a - b, 0) for a, b in zip(total, last)), ZERO]
        seen = meter[0]
        if any(a < b for a, b in zip(total, seen)):  # the counts started again
            seen = ZERO
        new = tuple(a - b for a, b in zip(total, seen))
        meter[0] = total
        if not any(new):
            return False
        meter[1] = tuple(a + b for a, b in zip(meter[1], new))
        return True

    def timed(self):
        return list(self.points)


class GoalStreamTrace(Trace):
    """stdout.jsonl of a goal session without appserver.jsonl: its usage.updated events, each what
    the call had spent so far, with the time it was written ("at")."""

    marks = (b'"usage.updated"',)

    def __init__(self, path, inode, hint=None):
        super().__init__(path, inode, hint)
        self.points = []

    def event(self, event):
        if event.get("type") != "usage.updated":
            return
        t = ledger.measure(event.get("at"))
        counts = _inclusive(event.get("usage"))
        if t is not None and any(counts):
            self.points.append((t, counts))

    def timed(self):
        return list(self.points)


class ClaudeTrace(Trace):
    """stdout.jsonl of Claude Code: the usage of each message (the highest count of each kind that
    any of its events gave), at the time of its newest assistant event. A sub-agent's events carry
    the tool use that started it (parent_tool_use_id): its partial-message events are kept apart."""

    marks = (b'"type":"assistant"', b'"type": "assistant"', b'"message_start"', b'"message_delta"')
    NAMES = (
        "input_tokens",
        "cache_read_input_tokens",
        "cache_creation_input_tokens",
        "output_tokens",
    )

    def __init__(self, path, inode, hint=None):
        super().__init__(path, inode, hint)
        self.messages = {}  # message id -> {count name: highest}
        self.times = {}  # message id -> epoch seconds
        self.current = {}  # parent_tool_use_id ('' for the main agent) -> the message streamed now

    def event(self, event):
        kind = event.get("type")
        parent = event.get("parent_tool_use_id")
        agent = parent if isinstance(parent, str) else ""
        identifier = usage = None
        if kind == "assistant" and isinstance(event.get("message"), dict):
            message = event["message"]
            identifier, usage = message.get("id"), message.get("usage")
            t = iso_time(event.get("timestamp"))
            if isinstance(identifier, str) and t is not None:
                self.times[identifier] = max(self.times.get(identifier, t), t)
        elif kind == "stream_event" and isinstance(event.get("event"), dict):
            part = event["event"]
            if part.get("type") == "message_start" and isinstance(part.get("message"), dict):
                identifier, usage = part["message"].get("id"), part["message"].get("usage")
                if isinstance(identifier, str):
                    self.current[agent] = identifier
            elif part.get("type") == "message_delta":
                identifier, usage = self.current.get(agent), part.get("usage")
        if not isinstance(identifier, str) or not isinstance(usage, dict):
            return
        merged = self.messages.setdefault(identifier, {})
        for name in self.NAMES:
            merged[name] = max(merged.get(name, 0), ledger.count(usage.get(name)))
        details = usage.get("output_tokens_details")
        if isinstance(details, dict):
            thought = ledger.count(details.get("thinking_tokens"))
            merged["thinking"] = max(merged.get("thinking", 0), thought)

    def timed(self):
        found, spent = [], ZERO
        for t, identifier in sorted((t, i) for i, t in self.times.items() if i in self.messages):
            m = self.messages[identifier]
            cached, written = m["cache_read_input_tokens"], m["cache_creation_input_tokens"]
            output = m["output_tokens"]
            reasoning = min(m.get("thinking", 0), output)
            # As ledger.tally adds Claude Code's figures: input with the cache reads and writes.
            counts = (m["input_tokens"] + cached + written, cached, written, output, reasoning)
            spent = tuple(a + b for a, b in zip(spent, counts))
            found.append((t, spent))
        return found


def trace(kind, path, hint=None):
    """What one file says, [(t, inclusive counts)], read up to its end now; None when it is not
    there."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    with _lock:
        found = _traces.pop(path, None)
        if (
            found is None
            or type(found) is not kind
            or found.hint != hint
            or found.inode != info.st_ino
            or info.st_size < found.offset
        ):
            found = kind(path, info.st_ino, hint)  # A new file, or one that was replaced.
        if found.seen != (info.st_size, info.st_mtime_ns):
            try:
                found.follow()
            except OSError:
                return None
            found.seen = (info.st_size, info.st_mtime_ns)
        _traces[path] = found
        while len(_traces) > LIMIT:
            _traces.pop(next(iter(_traces)))
        return found.timed()


def forget():
    with _lock:
        _traces.clear()


def records_of(call):
    """(how, [(t, inclusive counts)]): what a call's records say it had spent by when. `how` is
    "app-server" (a goal session's log), "stream" (Claude Code's messages, or a goal session's
    usage.updated events) or "end" (nothing timed: only its total, at its end)."""
    path = str(call.get("path") or "")
    if not path:
        return "end", []
    if call.get("backend") == "claude":
        found = trace(ClaudeTrace, os.path.join(path, "stdout.jsonl"))
        return ("stream", found) if found else ("end", [])
    if call.get("goal"):
        log = os.path.join(path, "appserver.jsonl")
        found = trace(AppServerTrace, log, call.get("thread_id") or None)
        if found is not None:
            return "app-server", found
        found = trace(GoalStreamTrace, os.path.join(path, "stdout.jsonl"))
        if found:
            return "stream", found
    return "end", []


# ---------------------------------------------------------------------------- one call's curve
def _parts(counts):
    """[fresh input, cached input, cache writes, output] of inclusive counts, as ledger.breakdown
    splits them (output here is the visible output and the reasoning together)."""
    input_, cached, written, output, reasoning = counts
    fresh = max(input_ - cached - written, 0)
    return [fresh, cached, written, max(output - reasoning, 0) + reasoning]


def _weigh(parts, weights):
    """ledger.breakdown's weighted figure of these parts, to one decimal."""
    weights = weights if isinstance(weights, dict) else ledger.default_weights("codex")
    return round(sum(value * weights[name] for value, name in zip(parts, PARTS)), 1)


def _scaled(parts, scale, goal):
    """The parts with each one whose records went above its total scaled down to it."""
    return [
        value if factor is None else min(top, round(value * factor))
        for value, factor, top in zip(parts, scale, goal)
    ]


def curve(call):
    """One call: {how, points: [(t, weighted, tokens)] cumulative, stepped, scaled, so_far}.

    A finished call with figures ends at them; one without has no curve (the ledger counts nothing
    for it). A running call's points are what it has reported so far."""
    running = call.get("status") == "running"
    final = call.get("tokens") if isinstance(call.get("tokens"), dict) else None
    found = {"how": "none", "points": [], "stepped": False, "scaled": False, "so_far": None}
    if not running and final is None:
        return found
    how, timed = records_of(call)
    weights = call.get("weights")
    rows = [(t, _parts(counts)) for t, counts in sorted(timed, key=lambda item: item[0])]
    if running:
        points = [(t, _weigh(parts, weights), sum(parts)) for t, parts in rows]
        found["how"] = how if points else "none"
        if points:
            found["so_far"] = {"weighted": points[-1][1], "total": points[-1][2]}
    else:
        goal = [ledger.number(final.get(name)) for name in PARTS]
        goal[3] += ledger.number(final.get("reasoning"))
        last = rows[-1][1] if rows else [0] * len(PARTS)
        scale = [goal[i] / last[i] if last[i] > goal[i] else None for i in range(len(PARTS))]
        if any(factor is not None for factor in scale):
            found["scaled"] = True
            rows = [(t, _scaled(parts, scale, goal)) for t, parts in rows]
            last = rows[-1][1]
        found["stepped"] = bool(rows) and any(last[i] < goal[i] for i in range(len(PARTS)))
        ended = ledger.measure(call.get("ended"))
        times = [t for t in (ended, rows[-1][0] if rows else None) if t is not None]
        end = max(times) if times else ledger.measure(call.get("started"))
        if end is None:
            return found  # Nothing says when it ran.
        points = [(t, _weigh(parts, weights), sum(parts)) for t, parts in rows]
        points.append((end, ledger.number(final.get("weighted")), sum(goal)))
        found["how"] = how if rows else "end"
    # Never down: a total only grows.
    steady, top_weighted, top_tokens = [], 0.0, 0
    for t, weighted, tokens in points:
        top_weighted, top_tokens = max(top_weighted, weighted), max(top_tokens, tokens)
        steady.append((t, top_weighted, top_tokens))
    found["points"] = steady
    return found


# ---------------------------------------------------------------------------- the scope
def round_of(call):
    found = call.get("round")
    return found if found is not None else call.get("iteration")


def _wanted_round(value):
    """The round asked for: a whole number, None for none, False for something that is not one."""
    if value is None or value == "":
        return None
    try:
        number = int(str(value).strip())
    except ValueError:
        return False
    return number if number >= 0 else False


def _place(folder, run_dir):
    """An evaluation's folder as ledger.evaluation_of names it (rounds/01/evaluation/problem_x), or
    False for a folder that is not an evaluation below the run's records."""
    try:
        relative = os.path.relpath(os.path.realpath(str(folder)), os.path.realpath(str(run_dir)))
    except (ValueError, TypeError, OSError):
        return False
    parts = relative.replace(os.sep, "/").split("/")
    if parts[0] == "private":  # the judge's side of the same evaluation
        parts = parts[1:]
    if len(parts) != 4 or parts[0] != "rounds":
        return False
    return "/".join(parts)


def role_words(role):
    return ROLE_WORDS.get(role) or str(role or "other").replace("_", " ").capitalize()


def roles_in(calls):
    """The roles of some calls, in the order the pages show them."""
    present = {ledger.role_of(call) or "other" for call in calls}
    return [role for role in ROLE_ORDER if role in present] + sorted(present - set(ROLE_ORDER))


def scope_of(calls, run_dir, round_=None, problem=None, role=None, folder=None):
    """(the calls a scope picks, {round, problem, role, dir, words}, notes about the filters).
    Every filter is optional. One that matches no call picks none; a malformed one (a round that is
    not a whole number, a folder that is no evaluation of this run) also gets a note."""
    notes = []
    wanted = _wanted_round(round_)
    problem = str(problem) if problem not in (None, "") else None
    role = str(role) if role not in (None, "") else None
    role = "base_model" if role == "student" else role  # The first version's word for a base model.
    if folder in (None, ""):
        place = None
    else:
        place = _place(folder, run_dir) if run_dir else False
    picked = []
    if wanted is False:
        notes.append(f"No call is of round {round_}: a round is a whole number.")
    elif place is False:
        notes.append("No call is in that folder: it is no evaluation of this run.")
    else:
        for call in calls:
            if wanted is not None and round_of(call) != wanted:
                continue
            if problem is not None and call.get("problem") != problem:
                continue
            if role is not None and (ledger.role_of(call) or "other") != role:
                continue
            if place is not None and ledger.evaluation_of(call) != place:
                continue
            picked.append(call)
    shown = wanted if wanted is not False else None
    if place:  # An evaluation's folder names its round and its problem.
        number = place.split("/")[1]
        shown = int(number) if shown is None and number.isdigit() else shown
        if problem is None:
            named = place.split("/")[3]
            problem = unquote(named.partition("_")[2] or named)
    parts = [f"round {shown}" if shown is not None else "", problem or ""]
    words = " · ".join(part for part in parts + [role_words(role) if role else ""] if part)
    if role and shown is None and not problem:
        words += " · all rounds"
    scope = {
        "round": shown,
        "problem": problem,
        "role": role,
        "dir": str(folder) if folder else None,
        "words": words or "the whole run",
    }
    return picked, scope, notes


# ---------------------------------------------------------------------------- the series
def _thin(rows, limit):
    """At most about `limit` rows of a cumulative series: the last row of each of `limit` equal
    stretches of time, and always the first and the last row (each kept row is exact)."""
    if len(rows) <= limit:
        return rows
    first, last = rows[0][0], rows[-1][0]
    width = (last - first) / (limit - 1) or 1.0
    kept = {}
    for row in rows[1:-1]:
        kept[int((row[0] - first) / width)] = row
    return [rows[0]] + [kept[key] for key in sorted(kept)] + [rows[-1]]


def series_of(picked, curves, now, live):
    """{roles, weighted, tokens}: the weighted tokens and the tokens used so far, per role and in
    total, as points {t, <role>: value, total: value} oldest first (charts.js timeChart's shape)."""
    roles = roles_in(picked)
    steps = []  # (t, role, more weighted, more tokens)
    starts = []
    running = False
    for call, found in zip(picked, curves):
        if not found["points"]:
            continue
        role = ledger.role_of(call) or "other"
        before_weighted, before_tokens = 0.0, 0
        for t, weighted, tokens in found["points"]:
            if weighted > before_weighted or tokens > before_tokens:
                steps.append((t, role, weighted - before_weighted, tokens - before_tokens))
                before_weighted, before_tokens = weighted, tokens
        started = ledger.measure(call.get("started"))
        first = found["points"][0][0]
        starts.append(min(started, first) if started is not None else first)
        running = running or call.get("status") == "running"
    if not steps:
        return {"roles": roles, "weighted": [], "tokens": []}
    steps.sort(key=lambda step: step[0])
    totals = {role: [0.0, 0] for role in roles}
    rows = []
    begin = min(starts + [steps[0][0]])
    if begin < steps[0][0]:
        rows.append((begin, {role: (0.0, 0) for role in roles}))
    for t, role, weighted, tokens in steps:
        entry = totals.setdefault(role, [0.0, 0])
        entry[0] += weighted
        entry[1] += tokens
        snapshot = {name: (value[0], value[1]) for name, value in totals.items()}
        if rows and rows[-1][0] == t:
            rows[-1] = (t, snapshot)
        else:
            rows.append((t, snapshot))
    if live and running and now > rows[-1][0]:
        rows.append((now, rows[-1][1]))  # Calls still run: the curve reaches the present.
    weighted_points, token_points = [], []
    for t, snapshot in _thin(rows, POINTS):
        weighted = {"t": round(t, 3)}
        tokens = {"t": round(t, 3)}
        for role in roles:
            value = snapshot.get(role, (0.0, 0))
            weighted[role] = round(value[0], 1)
            tokens[role] = value[1]
        weighted["total"] = round(sum(value[0] for value in snapshot.values()), 1)
        tokens["total"] = sum(value[1] for value in snapshot.values())
        weighted_points.append(weighted)
        token_points.append(tokens)
    return {"roles": roles, "weighted": weighted_points, "tokens": token_points}


# ---------------------------------------------------------------------------- the answer
ROW_KEYS = ("id", "kind", "model_name", "step", "sub", "problem", "attempt", "call", "student",
            "model", "backend", "effort", "status", "verdict", "started", "ended", "seconds",
            "resumed_from", "session", "stopped_by")  # fmt: skip


def _row(call, found):
    """One call of the history: where it belongs, how it went, its tokens (the ledger's; for a call
    in flight its live estimate apart) and what its curve was made from."""
    usage = call.get("usage") if isinstance(call.get("usage"), dict) else None
    tokens = call.get("tokens") if isinstance(call.get("tokens"), dict) else None
    status = call.get("status")
    live = call.get("live") if status == "running" and isinstance(call.get("live"), dict) else None
    row = {key: call.get(key) for key in ROW_KEYS}
    row.update(
        role=ledger.role_of(call) or "other",
        round=round_of(call),
        goal=bool(call.get("goal")),
        tokens={key: tokens.get(key) for key in ledger.TOKEN_KEYS} if tokens else None,
        live={
            "tokens": live.get("tokens"),
            "exact": bool(live.get("exact")),
            "silent": bool(live.get("silent")),
            "at_least": True,
        }
        if live
        else None,
        so_far=found["so_far"],
        unreported=status != "running" and usage is None,
        partial=usage is not None and bool(call.get("usage_partial")),
        lower_bound=usage is not None and bool(call.get("usage_lower_bound")),
        curve=found["how"],
    )
    return row


def _say(number, one, many):
    """A sentence about some calls: `one` or `many` with {n} filled in."""
    return (one if number == 1 else many).format(n=number)


def _notes(picked, curves):
    """How the curve was made, where that matters, in plain words."""
    notes = []
    pairs = list(zip(picked, curves))
    ended = [(call, found) for call, found in pairs if call.get("status") != "running"]
    at_end = sum(1 for _, found in ended if found["how"] == "end")
    if at_end:
        notes.append(_say(
            at_end,
            "1 call reports its tokens only when it ends: it is one step at its end.",
            "{n} calls report their tokens only when they end: each is one step at its end.",
        ))  # fmt: skip
    stepped = sum(1 for _, found in pairs if found["stepped"])
    if stepped:
        notes.append(_say(stepped, "The records of 1 call hold", "The records of {n} calls hold") + (
            " fewer tokens than the totals (a sub-agent the stream does not show, for example): the "
            "curve steps up to each total at the call's end."
        ))  # fmt: skip
    scaled = sum(1 for _, found in pairs if found["scaled"])
    if scaled:
        notes.append(_say(scaled, "The records of 1 call hold", "The records of {n} calls hold") + (
            " more of a kind of token than the totals: those points are scaled down to the totals."
        ))  # fmt: skip
    so_far = [(call, found) for call, found in pairs if found["so_far"]]
    if so_far:
        weighted = sum(found["so_far"]["weighted"] for _, found in so_far)
        goals = any(call.get("goal") for call, _ in so_far)
        notes.append(
            _say(len(so_far), "The curve includes what 1 call", "The curve includes what {n} calls")
            + f" still running reported so far ({weighted:,.0f} weighted tokens"
            + ("; a goal session's figure is the server's running total, exact" if goals else "")
            + "). The totals count a call when it ends."
        )
    silent = sum(1 for call, found in pairs if call.get("status") == "running" and not found["points"])
    if silent:
        notes.append(_say(
            silent,
            "1 call still running reports nothing until it ends: the curve leaves it out, and its "
            "live estimate is shown apart.",
            "{n} calls still running report nothing until they end: the curve leaves them out, and "
            "their live estimate is shown apart.",
        ))  # fmt: skip
    unreported = sum(1 for call, _ in ended if not isinstance(call.get("usage"), dict))
    if unreported:
        notes.append(_say(
            unreported,
            "1 call ended with no recorded usage: neither the totals nor the curve count it.",
            "{n} calls ended with no recorded usage: neither the totals nor the curve count them.",
        ))  # fmt: skip
    return notes


def answer(calls, run_dir=None, live=False, run_id=None, round_=None, problem=None, role=None,
           folder=None, series=True, with_calls=True, now=None):  # fmt: skip
    """/api/tokens for some calls of a run (App.run_calls): see the module's text. `totals` is
    ledger.usage_totals of the calls the scope picks, the same numbers /api/usage gives for them.
    `folders` names the evaluation folder of each problem of the scope (its newest round's)."""
    now = time.time() if now is None else now
    picked, scope, notes = scope_of(calls, run_dir, round_, problem, role, folder)
    totals = ledger.usage_totals(picked)  # In the ledger's order: the same sums as /api/usage's.
    picked.sort(
        key=lambda call: (
            ledger.measure(call.get("started")) or ledger.measure(call.get("ended")) or 0,
            ledger.natural(str(call.get("id") or "")),
        )
    )
    curves = [curve(call) for call in picked]
    folders, newest = {}, {}
    for call in picked:
        place, problem_id = ledger.evaluation_of(call), call.get("problem")
        if place and run_dir and problem_id and (round_of(call) or 0) >= newest.get(problem_id, -1):
            newest[problem_id] = round_of(call) or 0
            folders[problem_id] = os.path.join(str(run_dir), *place.split("/"))
    scope.update(
        calls=len(picked),
        roles=roles_in(picked),
        rounds=sorted({round_of(call) for call in picked if round_of(call) is not None}),
    )
    return {
        "scope": scope,
        "totals": totals,
        "calls": [_row(call, found) for call, found in zip(picked, curves)] if with_calls else None,
        "series": series_of(picked, curves, now, live) if series else None,
        "folders": folders,
        "notes": notes + _notes(picked, curves),
        "run_id": run_id,
        "live": bool(live),
        "now": now,
    }
