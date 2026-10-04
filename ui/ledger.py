"""The LLM ledger: every model call this project has made, read back from its own records.

runtime.py records every call in a folder of its own, whoever makes it:

* proposer: memory/harnessN/proposal-NNN, one Codex or Claude Code session that writes the challenger
  (with ultracode, a Claude Code proposal also holds the events of its sub-agents);
* students: memory/harnessN/problem_<id>/evaluation_*/solver-NNN/call-NNN, the calls a harness
  makes through llm() during one episode, on one or two student models and possibly in parallel;
* judge: <run_dir>/judge/harnessN/problem_<id>/evaluation_*/judge-NNN/attempt-K, the critic's
  Codex call and its one retry, kept in the run folder because the proposer must not read them;
* single solves and judge runs started from the UI write the same records into its state folder.

This module only reads those folders, so the ledger is complete even for runs that were started
from a terminal. Each folder holds prompt.txt (the exact text piped to the CLI), request.json
(role, model and effort, tools, the sandbox the call ran in), launch.json, stdout.jsonl (the whole
event stream: tool calls and results, web searches, reasoning summaries, errors), stderr.txt,
process.json, usage.json, response.txt or error.json, reasoning.md and warnings.json (a Codex call or a
Claude Code proposer that was refused something).

Tokens and cost are counted the way runtime.usage_of and runtime.price count them, re-implemented
here because the UI server runs on Python 3.8 and cannot import runtime.py: Codex counts are
inclusive (input includes cached and cache-write tokens, output includes reasoning), Claude Code's
are added up, the cost Claude Code reports wins, and a call that ended without usage.json is read
from its event stream and marked partial. A student call carries its student's prices in
request.json. Proposer and judge calls have no prices of their own: they are priced like the
student with the same model and backend, else at run.py's default for their backend. A Claude Code
proposal reports its own cost, which wins like a Claude student's.

What cannot be recorded: the system prompt and tool definitions the CLIs add to each request
themselves. They are counted in the token usage but never written to disk.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import threading
import time

TEXT_LIMIT = 6000
FILE_LIMIT = 3_000_000
# The files that say how a call went. A cached row is reused only while none of them has changed.
CALL_FILES = (
    "request.json",
    "process.json",
    "usage.json",
    "response.txt",
    "error.json",
    "warnings.json",
    "stdout.jsonl",
)
HARNESS = re.compile(r"harness[1-9][0-9]*")
PYTHON = re.compile(r"(python|pypy)w?[0-9.]*(\.exe)?|py(\.exe)?", re.IGNORECASE)
PLAIN_OPTION = re.compile(r"-([bBdEiIOPqsSuvx]+|[23](\.[0-9]+)?)")  # Interpreter options, no value.
# run.py's DEFAULT_PRICES and DEFAULT_MODELS: USD per million tokens of input, cached input,
# cache writes and output, for a student whose workflow entry names no price.
DEFAULT_PRICES = {"codex": (10.0, 1.0, 12.5, 50.0), "claude": (10.0, 0.25, 12.5, 50.0)}
DEFAULT_MODELS = {"codex": "gpt-6.1-sol", "claude": "claude-opus-5-5"}
PRICE_KEYS = ("price_input", "price_cached_input", "price_cache_write", "price_output")
PRICE_NAMES = ("input", "cached_input", "cache_write", "output")
# A line of a stream is parsed for its token figures only if it holds one of these.
USAGE_MARKS = {
    "claude": (
        b'"message_start"',
        b'"message_delta"',
        b'"result"',
        b'"type":"assistant"',
        b'"type": "assistant"',
    ),
    "codex": (b'"turn.completed"',),
}
# How a partial-message event of Claude Code begins, as the CLI and as the stand-ins write it.
STREAM_EVENT = ('{"type":"stream_event"', '{"type": "stream_event"')
LONE_SURROGATE = re.compile("[\ud800-\udfff]")
# What reading an event with an unexpected shape can raise (a list for an object, absurd nesting).
ODD_SHAPE = (AttributeError, KeyError, TypeError, ValueError, ArithmeticError, RecursionError)
# What runtime writes in error.json when a call was stopped rather than failed: Ctrl-C or Stop, and
# the calls an episode or a round cancels when it ends (time limit, a failed call, Stop).
STOPPED = ("Evaluation cancelled",)
# runtime.CLIENT_ERRORS: HTTP statuses of a request the provider itself refuses. runtime does not
# retry such a call and names the refusal in the error it raises (not in error.json).
CLIENT_ERRORS = (400, 403, 404, 422)
# runtime.Episode.retry_wait's warning in a harness run's result.json: this call failed and the
# request was tried again in a later call-NNN.
RETRIED = re.compile(r"call-([0-9]+) failed \(attempt [0-9]+ of [0-9]+\); retrying")
# Failures runtime never retries (runtime.retryable): a cancellation, the call's own time limit, a
# refusal by the provider and the policy and validation errors of runtime.PERMANENT_FAILURES.
FINAL_FAILURES = (
    "Evaluation cancelled",
    "unexpected tool",
    "denied by policy",
    "unexpected MCP servers",
    "requires a Claude model",
    "for Claude Code before running",
    "sandboxing is unavailable",
    "may not contain parentheses",
    "Sandbox paths must be absolute",
    "Refusing to reuse model output",
    "Unknown target backend",
    "Unknown Claude role",
    "Unknown Codex role",
)

_lock = threading.Lock()
_usage_lock = threading.Lock()
_final = {}  # folder or file -> (signature of the files it was read from, what was read)
_streams = {}  # (path, size, mtime) -> parsed stream, small LRU
_readers = {}  # stdout.jsonl path -> UsageReader, which follows the stream as it grows
_books = {}  # run.json path or workflow text -> (signature, price book)


# ---------------------------------------------------------------------------- small helpers
def clean(value):
    """The same value with lone surrogates replaced, so that it can always be sent to the page."""
    if isinstance(value, str):
        return LONE_SURROGATE.sub("�", value) if LONE_SURROGATE.search(value) else value
    if isinstance(value, list):
        return [clean(item) for item in value]
    if isinstance(value, dict):
        return {clean(name): clean(item) for name, item in value.items()}
    return value


def _finite(text):
    value = float(text)
    return value if math.isfinite(value) else None


# Python's JSON reader also accepts NaN, Infinity and numbers too large for a float. None of them
# can be sent to the page as JSON, so they are read as "no value".
_decoder = json.JSONDecoder(parse_float=_finite, parse_constant=lambda name: None)


def loads(text):
    """json.loads for text that came from a model CLI or from disk, made safe to pass on.

    JSON can carry half of a surrogate pair as an escape (a CLI may cut a string in the middle of
    an emoji). Such a string cannot be encoded as UTF-8, so one event would make a whole response
    to the page fail: the half is replaced."""
    try:
        value = _decoder.decode(text)
        return clean(value) if "\\ud" in text or "\\uD" in text else value
    except RecursionError as error:
        raise ValueError("JSON is nested too deeply") from error


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as stream:
            return loads(stream.read())
    except (OSError, ValueError):
        return default


def read_object(path):
    """A JSON file that should hold an object: {} when it is missing, damaged or another shape."""
    value = read_json(path)
    return value if isinstance(value, dict) else {}


def read_text(path, limit=FILE_LIMIT):
    """Returns (text, truncated, size). Missing files give ('', False, 0)."""
    try:
        size = os.path.getsize(path)
        with open(path, "rb") as stream:
            data = stream.read(limit)
    except OSError:
        return "", False, 0
    return data.decode("utf-8", errors="replace"), size > limit, size


def stat(path):
    try:
        result = os.stat(path)
        return result.st_size, result.st_mtime
    except OSError:
        return None


def signature(directory, names):
    """What identifies the files a record was built from: (inode, size, mtime_ns), None if missing.

    runtime writes a call's files one after another (process.json before usage.json, response.txt
    and error.json), and a deleted folder can be created again by a later run, so a cached record
    is reused only while this is unchanged."""
    found, base = [], os.path.join(str(directory), "")
    for name in names:
        try:
            info = os.stat(base + name)
            found.append((info.st_ino, info.st_size, info.st_mtime_ns))
        except OSError:
            found.append(None)
    return tuple(found)


def measure(value):
    """A duration, a cost or a count, which may be absent: None unless it is a number from 0 up
    to anything that could be real (not NaN, not infinite, not a damaged file's 400 digits)."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return value if 0 <= value < 1e18 else None


def number(value):
    """A count that may be anything on disk: 0 unless it is such a number."""
    return measure(value) or 0


def whole(value):
    """A count that may be absent: None unless it is such a number and an integer."""
    return measure(value) if isinstance(value, int) else None


def as_text(value):
    return value if isinstance(value, str) else ""


def clip(text, limit=TEXT_LIMIT):
    text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, indent=2)
    return text if limit is None or len(text) <= limit else text[:limit]


def is_fake(command):
    """True for the offline stand-ins (the UI demo and the repository's own test fakes).

    Only the program that runs decides: the executable, or the script a Python interpreter is
    given. No other argument does, so `codex --profile not-fake` is the real CLI."""
    parts = [str(part) for part in command] if isinstance(command, (list, tuple)) else []
    if not parts:
        return False

    def name(part):
        return re.split(r"[\\/]", part)[-1].lower()

    at = 0
    if PYTHON.fullmatch(name(parts[0])):
        for index in range(1, len(parts)):
            if not PLAIN_OPTION.fullmatch(parts[index]):
                # An option with a value (-c, -m, -X ...) leaves no script to judge by.
                at = 0 if parts[index].startswith("-") else index
                break
    # The stand-ins are named fake_codex.py, fake_claude.py, fake_codex_judge.py and fake-codex[.cmd];
    # a real CLI behind a wrapper that merely has "fake" in its name (faketime, fakeroot) is not one.
    return bool(re.match(r"fake[-_](codex|claude)", name(parts[at])))


def stopped(error):
    """True for the error runtime records when a call was stopped rather than failed: Ctrl-C or Stop
    (KeyboardInterrupt), or the cancellation of the calls still running when an episode or a round
    ended (its time limit, another call that failed, Stop)."""
    return isinstance(error, dict) and (
        error.get("type") == "KeyboardInterrupt" or error.get("error") in STOPPED
    )


def _message(error):
    """The text of an error.json: runtime writes {"type": ..., "error": ...}, run.py only {"error": ...}."""
    if isinstance(error, dict):
        text = error.get("error")
        return text if text is None or isinstance(text, str) else json.dumps(text)
    return None if error is None else str(error)[:2000]


# ---------------------------------------------------------------------------- tokens and cost
def count(value):
    """A token count as runtime reads one: 0 unless it is a number from 0 up, cut to a whole number."""
    value = measure(value)
    return int(value) if value is not None else 0


def backend_of(request):
    """The backend of a call as runtime.usage_of decides it: request.json says so, or Claude Code's
    request names its tools."""
    backend = request.get("backend")
    if backend in ("codex", "claude"):
        return backend
    return "claude" if isinstance(request.get("tools"), list) else "codex"


def tally(records, backend):
    """runtime.usage_of's sums over a call's usage records (usage.json, or what its stream holds).

    Codex reports each turn inclusively: input_tokens contains the cached and the cache-write tokens,
    output_tokens the reasoning tokens. Claude Code reports cache reads and writes apart from
    input_tokens, so input is their sum, and it reports its own cost."""
    totals = {
        "input": 0,
        "cached": 0,
        "cache_write": 0,
        "output": 0,
        "reasoning": 0,
        "reported_cost_usd": None,
    }
    for record in records:
        if not isinstance(record, dict):
            continue
        if backend == "codex":
            totals["input"] += count(record.get("input_tokens"))
            totals["cached"] += count(record.get("cached_input_tokens"))
            totals["cache_write"] += count(record.get("cache_write_input_tokens"))
            totals["output"] += count(record.get("output_tokens"))
            totals["reasoning"] += count(record.get("reasoning_output_tokens"))
            continue
        tokens = record.get("usage") if isinstance(record.get("usage"), dict) else {}
        cached = count(tokens.get("cache_read_input_tokens"))
        written = count(tokens.get("cache_creation_input_tokens"))
        totals["input"] += count(tokens.get("input_tokens")) + cached + written
        totals["cached"] += cached
        totals["cache_write"] += written
        totals["output"] += count(tokens.get("output_tokens"))
        cost = measure(record.get("total_cost_usd"))
        if cost is not None:
            totals["reported_cost_usd"] = (totals["reported_cost_usd"] or 0) + cost
    return totals


def figures(totals):
    """The token figures of a row: runtime's counts, plus the new input (neither read from nor
    written to the cache) and the total."""
    usage = {key: totals[key] for key in ("input", "cached", "cache_write", "output", "reasoning")}
    usage["fresh"] = max(usage["input"] - usage["cached"] - usage["cache_write"], 0)
    usage["total"] = usage["input"] + usage["output"]
    return usage


def _turns(records, backend):
    """(turns, hosted web searches) of a call's usage records, None where nothing says."""
    if backend == "codex":
        return len(records), None
    turns = searches = None
    for record in records:
        if not isinstance(record, dict):
            continue
        found = whole(record.get("num_turns"))
        if found is not None:
            turns = (turns or 0) + found
        usage = record.get("usage") if isinstance(record.get("usage"), dict) else {}
        tools = usage.get("server_tool_use")
        found = whole(tools.get("web_search_requests")) if isinstance(tools, dict) else None
        if found is not None:
            searches = (searches or 0) + found
    return turns, searches


def rate(value):
    """A price as runtime.price reads one: USD per million tokens, 0 when it is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0.0
    return float(value)


def cost_of(usage, prices, backend, reported=None):
    """runtime.price: USD for a call's figures at `prices` ({input, cached_input, cache_write,
    output}, USD per million). The cost Claude Code reports for its own call wins."""
    if backend == "claude" and reported is not None:
        return float(reported)
    fresh = max(usage["input"] - usage["cached"] - usage["cache_write"], 0)
    return (
        fresh * prices["input"]
        + usage["cached"] * prices["cached_input"]
        + usage["cache_write"] * prices["cache_write"]
        + usage["output"] * prices["output"]
    ) / 1e6


class StreamUsage:
    """Usage records rebuilt from an event stream, as runtime.stream_usage rebuilds them for a call
    that ended before usage.json: Codex's turn.completed records; Claude Code's last result event,
    or, without one, the latest counts of each message (snapshots only grow)."""

    def __init__(self, backend):
        self.backend = backend
        self.completed = []  # Codex: the usage of each completed turn.
        self.result = None  # Claude Code: the last result event.
        self.messages = {}  # Claude Code: message id -> the highest count seen per key.
        self.current = None

    def feed(self, event):
        kind = event.get("type")
        if self.backend == "codex":
            if kind == "turn.completed":
                self.completed.append(event.get("usage") or {})
            return
        if kind == "result":
            self.result = event
            return
        usage = None
        if kind == "assistant" and isinstance(event.get("message"), dict):
            self.current = event["message"].get("id", self.current)
            usage = event["message"].get("usage")
        elif kind == "stream_event" and isinstance(event.get("event"), dict):
            part = event["event"]
            if part.get("type") == "message_start" and isinstance(part.get("message"), dict):
                self.current = part["message"].get("id")
                usage = part["message"].get("usage")
            elif part.get("type") == "message_delta":
                usage = part.get("usage")
        if isinstance(usage, dict):
            name = (
                self.current
                if self.current is None or isinstance(self.current, str)
                else repr(self.current)
            )
            merged = self.messages.setdefault(name, {})
            for key, value in usage.items():
                merged[key] = max(count(merged.get(key)), count(value))

    def records(self):
        if self.backend == "codex":
            return list(self.completed)
        if self.result is not None:
            return [{key: self.result.get(key) for key in ("usage", "total_cost_usd", "num_turns")}]
        return [{"usage": usage} for usage in self.messages.values()]

    def final(self):
        """True when the stream holds the session's own totals, not only what each request reported."""
        return bool(self.completed) if self.backend == "codex" else self.result is not None

    def found(self):
        """True when the stream says anything at all about tokens."""
        return bool(self.completed) or self.result is not None or bool(self.messages)


# ---------------------------------------------------------------------------- prices
def default_prices(backend):
    """run.py's default prices for a backend, as {input, cached_input, cache_write, output}."""
    return dict(zip(PRICE_NAMES, DEFAULT_PRICES.get(backend, DEFAULT_PRICES["codex"])))


def students(config):
    """The students a workflow names, first one first: [{student: 1 or 2, slot: target or target2,
    model, backend, effort, prices: {input, cached_input, cache_write, output}}].

    `config` is a run's saved configuration (run.json identity) or a workflow file's YAML mapping;
    what the YAML leaves out is filled in as run.load_config fills it in."""
    found = []
    if not isinstance(config, dict):
        return found
    for index, slot in enumerate(("target", "target2"), 1):
        entry = config.get(slot)
        if not isinstance(entry, dict) or (slot == "target2" and entry.get("model") == ""):
            continue  # target2 is off when absent, null or with model ''.
        backend = entry.get("backend", "claude" if slot == "target2" else "codex")
        backend = backend if backend in DEFAULT_PRICES else "codex"
        model = entry.get("model", DEFAULT_MODELS[backend])
        if not isinstance(model, str) or not model.strip():
            continue
        defaults = DEFAULT_PRICES[backend]
        prices = {}
        for name, key, default in zip(PRICE_NAMES, PRICE_KEYS, defaults):
            value = entry.get(key, default)
            prices[name] = float(value) if measure(value) is not None else float(default)
        found.append(
            {
                "student": index,
                "slot": slot,
                "model": model,
                "backend": backend,
                "effort": as_text(entry.get("effort")) or "max",
                "prices": prices,
            }
        )
    return found


def _book(entries):
    return {entry["model"]: entry for entry in entries}


def run_students(run_dir):
    """The students of a run as its run.json saved them, read again only when the file changes."""
    path = os.path.join(str(run_dir), "run.json")
    mark = signature(str(run_dir), ("run.json",))
    with _lock:
        cached = _books.get(path)
    if cached is None or cached[0] != mark:
        saved = read_object(path)
        identity = saved.get("identity") if isinstance(saved.get("identity"), dict) else {}
        cached = (mark, students(identity.get("config")))
        with _lock:
            _books[path] = cached
    return cached[1]


def workflow_students(text):
    """The students a workflow file names, from its YAML text."""
    if not isinstance(text, str) or not text:
        return []
    with _lock:
        cached = _books.get(text)
    if cached is None:
        try:
            import yaml  # The UI server's one dependency besides the standard library.

            values = yaml.safe_load(text)
        except Exception:  # noqa: BLE001 -- a file that does not parse names no student.
            values = None
        cached = (None, students(values))
        with _lock:
            if len(_books) > 200:
                _books.clear()
            _books[text] = cached
    return cached[1]


def price_books(runs, workflow_text=None):
    """{run id: {model: student}} for each run, from its saved configuration, and under None the
    students of the workflow file, for calls of no known run (single solves and judge runs)."""
    books = {None: _book(workflow_students(workflow_text))}
    for run_id, run_dir in (runs or {}).items():
        if run_id and run_dir:
            books[run_id] = _book(run_students(run_dir))
    return books


def _price(record, books, offered):
    """Settle which prices apply to a call and what it cost.

    A student call carries its student's prices in request.json (`offered`), which are the prices
    runtime used. A proposer or judge call has none: it is priced like the student with the same
    model and backend in its run's workflow, else at run.py's default for its backend. Either way
    the cost a Claude Code call reports for itself wins."""
    run_id = record.get("run_id")
    book = books.get(run_id) if run_id in books else books.get(None) or {}
    student = book.get(record.get("model")) if isinstance(record.get("model"), str) else None
    if student and student["backend"] != record.get("backend"):
        student = None  # The same model name on another backend is another price list.
    if offered:
        prices = {name: rate(offered.get(key, 0)) for name, key in zip(PRICE_NAMES, PRICE_KEYS)}
        source = "call"
    elif student:
        prices, source = dict(student["prices"]), "workflow"
    else:
        prices, source = default_prices(record.get("backend")), "default"
    if record.get("kind") == "student" and record.get("student") is None and student:
        record["student"] = student["student"]
    record.update(price=prices, price_source=source)
    _cost(record)


def _cost(record):
    usage, prices = record.get("usage"), record.get("price")
    if usage is None or not isinstance(prices, dict):
        record.update(cost=None, cost_source="")
        return
    reported = record.get("reported_cost") if record.get("backend") == "claude" else None
    record["cost"] = cost_of(usage, prices, record.get("backend"), reported)
    record["cost_source"] = "reported" if reported is not None else "prices"


# ---------------------------------------------------------------------------- event streams
def _flatten(content):
    """Tool-result content is a string or a list of typed blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif isinstance(block, dict):
                parts.append(f"[{block.get('type', 'block')}]")
            else:
                parts.append(str(block))
        return "\n".join(parts)
    return "" if content is None else json.dumps(content, ensure_ascii=False)


class Timeline:
    def __init__(self, limit=TEXT_LIMIT, only=None):
        self.entries = []
        self.tools = {}
        self.queries = []
        self.sent = 0
        self.received = 0
        self.errors = []
        self.limit = limit  # Characters kept per entry; None keeps everything.
        self.only = only  # Keep entries of one direction only ("out": what the model was given).

    def add(self, line, direction, kind, title, text="", **extra):
        text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False, indent=2)
        if direction == "out":
            self.sent += len(text)
        elif direction == "in":
            self.received += len(text)
        if self.only and direction != self.only:
            return None
        entry = {
            "line": line,
            "dir": direction,
            "kind": kind,
            "title": title,
            "text": clip(text, self.limit),
            "len": len(text),
        }
        entry.update(extra)
        self.entries.append(entry)
        return entry

    def tool(self, name):
        self.tools[name] = self.tools.get(name, 0) + 1


def _events(lines, timeline, skip=None):
    """(line number, event) for every JSON object of a stream.

    A line that is not JSON is noted in the timeline. The exception is a last line without its
    line ending: the CLI is still writing it (or was stopped while writing it), and that is not
    an error of the session. Lines for which `skip` is true are not even parsed."""
    held = None  # An unparseable line without a line ending; reported only if another line follows.
    for line_number, raw in enumerate(lines, 1):
        if held:
            timeline.add(held[0], "meta", "note", "Unparseable line", held[1][:400])
            held = None
        if not raw.strip() or (skip and skip(raw)):
            continue
        try:
            event = loads(raw)
        except ValueError:
            if raw.endswith("\n"):
                timeline.add(line_number, "meta", "note", "Unparseable line", raw[:400])
            else:
                held = (line_number, raw)
            continue
        if isinstance(event, dict):
            yield line_number, event


def _odd(timeline, line_number, error):
    """One event with an unexpected shape must not hide the rest of the session."""
    timeline.add(
        line_number,
        "meta",
        "note",
        "Event with an unexpected shape",
        f"{type(error).__name__}: {error}. The raw line is in stdout.jsonl.",
    )


def _text_delta(raw):
    """True for a partial-message event without token figures. With --include-partial-messages
    these are nearly all of a stream, and the timeline shows the finished messages instead."""
    return (
        raw.startswith(STREAM_EVENT)
        and '"message_start"' not in raw
        and '"message_delta"' not in raw
    )


def parse_claude(lines, limit=TEXT_LIMIT, only=None):
    timeline = Timeline(limit, only)
    names = {}
    model = session = None
    for line_number, event in _events(lines, timeline, _text_delta):
        first = len(timeline.entries)
        try:
            kind = event.get("type")
            if kind == "stream_event":
                continue  # Token figures only; the finished message follows as an assistant event.
            if kind == "system":
                if event.get("subtype") == "init":
                    model = event.get("model") or model
                    session = event.get("session_id") or session
                    tools = event.get("tools") if isinstance(event.get("tools"), list) else []
                    timeline.add(
                        line_number,
                        "meta",
                        "init",
                        "Session started",
                        f"model: {model}\ntools offered to the model: {', '.join(map(str, tools)) or 'none'}\n"
                        f"working directory: {event.get('cwd', '')}",
                    )
                else:
                    timeline.add(
                        line_number, "meta", "note", f"System: {event.get('subtype')}", event
                    )
            elif kind == "assistant":
                message = event.get("message") if isinstance(event.get("message"), dict) else {}
                content = message.get("content")
                for block in content if isinstance(content, list) else []:
                    if not isinstance(block, dict):
                        continue
                    block_type = block.get("type")
                    if block_type == "thinking":
                        timeline.add(
                            line_number,
                            "in",
                            "reasoning",
                            "Thinking (exposed by the CLI)",
                            block.get("thinking") or "",
                        )
                    elif block_type == "redacted_thinking":
                        timeline.add(
                            line_number,
                            "in",
                            "reasoning",
                            "Thinking (redacted by the provider)",
                            "",
                        )
                    elif block_type == "text":
                        timeline.add(
                            line_number, "in", "message", "Assistant text", block.get("text") or ""
                        )
                    elif block_type in ("tool_use", "server_tool_use"):
                        name = str(block.get("name") or "tool")
                        if isinstance(block.get("id"), str):
                            names[block["id"]] = name
                        timeline.tool(name)
                        tool_input = block.get("input")
                        tool_input = tool_input if isinstance(tool_input, dict) else {}
                        if name == "WebSearch" and tool_input.get("query"):
                            timeline.queries.append(str(tool_input["query"]))
                        timeline.add(
                            line_number,
                            "in",
                            "tool_call",
                            f"Tool call: {name}",
                            tool_input,
                            tool=name,
                        )
                    else:
                        timeline.add(
                            line_number, "in", "note", f"Content block: {block_type}", block
                        )
                if event.get("error"):
                    timeline.errors.append(str(event["error"]))
                    timeline.add(line_number, "meta", "error", "Error", event["error"])
            elif kind == "user":
                message = event.get("message") if isinstance(event.get("message"), dict) else {}
                content = message.get("content")
                if isinstance(content, str):
                    timeline.add(line_number, "out", "tool_result", "User message", content)
                for block in content if isinstance(content, list) else []:
                    if isinstance(block, dict) and block.get("type") == "tool_result":
                        identifier = block.get("tool_use_id")
                        name = (
                            names.get(identifier, "tool") if isinstance(identifier, str) else "tool"
                        )
                        timeline.add(
                            line_number,
                            "out",
                            "tool_result",
                            f"Result of {name} (returned to the model)",
                            _flatten(block.get("content")),
                            tool=name,
                            failed=bool(block.get("is_error")),
                        )
                    elif isinstance(block, dict) and isinstance(block.get("text"), str):
                        timeline.add(line_number, "out", "tool_result", "User text", block["text"])
            elif kind == "result":
                failed = event.get("is_error") or event.get("subtype") != "success"
                if failed:
                    timeline.errors.append(f"result: {event.get('subtype')}")
                if event.get("permission_denials"):
                    timeline.errors.append(
                        "permission denials: " + json.dumps(event["permission_denials"])[:300]
                    )
                timeline.add(
                    line_number,
                    "meta",
                    "error" if failed else "result",
                    "Session finished" + (" with an error" if failed else ""),
                    f"subtype: {event.get('subtype')}\nturns: {event.get('num_turns')}\n"
                    f"duration: {event.get('duration_ms')} ms (API: {event.get('duration_api_ms')} ms)",
                )
            elif kind == "error":
                timeline.errors.append(json.dumps(event)[:400])
                timeline.add(line_number, "meta", "error", "Error event", event)
            else:
                timeline.add(line_number, "meta", "note", f"Event: {kind}", event)
            if event.get("parent_tool_use_id") and kind in ("assistant", "user"):
                # An ultracode proposer's sub-agent: its messages and tool calls share the stream.
                for entry in timeline.entries[first:]:
                    entry["sub_agent"] = True
                    entry["title"] += " (sub-agent)"
        except ODD_SHAPE as error:
            _odd(timeline, line_number, error)
    return {"timeline": timeline, "model": model, "session": session}


def _codex_item(timeline, item, line_number, limit, only):
    """The timeline entries of one Codex item, from its newest snapshot."""
    item_type = str(item.get("type"))
    holder = Timeline(limit, only)
    if item_type == "reasoning":
        holder.add(line_number, "in", "reasoning", "Reasoning summary", item.get("text") or "")
    elif item_type == "agent_message":
        holder.add(line_number, "in", "message", "Assistant message", item.get("text") or "")
    elif item_type == "command_execution":
        timeline.tool("shell")
        output = item.get("aggregated_output") or ""
        holder.add(
            line_number,
            "in",
            "tool_call",
            "Shell command",
            str(item.get("command") or ""),
            tool="shell",
            exit_code=item.get("exit_code"),
        )
        holder.add(
            line_number,
            "out",
            "tool_result",
            f"Command output (returned to the model), exit code {item.get('exit_code')}",
            output,
            tool="shell",
            failed=item.get("exit_code") not in (0, None),
        )
    elif item_type == "file_change":
        timeline.tool("file_change")
        changes = item.get("changes") if isinstance(item.get("changes"), list) else []
        text = "\n".join(
            f"{c.get('kind', 'change')}: {c.get('path', '')}"
            for c in changes
            if isinstance(c, dict)
        )
        holder.add(line_number, "in", "tool_call", "File change", text, tool="file_change")
    elif item_type in ("web_search", "web_search_call"):
        timeline.tool("web_search")
        action = item.get("action") if isinstance(item.get("action"), dict) else {}
        query = item.get("query") or action.get("query") or action.get("url")
        if query:
            timeline.queries.append(str(query))
        holder.add(
            line_number,
            "in",
            "tool_call",
            "Hosted web search",
            str(query or json.dumps(item)),
            tool="web_search",
        )
        if isinstance(item.get("results"), list):
            # Newer Codex versions also record what the search gave the model; older ones only the query.
            holder.add(
                line_number,
                "out",
                "tool_result",
                "Search results (returned to the model)",
                json.dumps(item["results"], ensure_ascii=False, indent=2),
                tool="web_search",
            )
    elif item_type == "todo_list":
        items = item.get("items") if isinstance(item.get("items"), list) else []
        text = "\n".join(
            ("[x] " if entry.get("completed") else "[ ] ") + str(entry.get("text", ""))
            for entry in items
            if isinstance(entry, dict)
        ) or str(item.get("text") or "")
        holder.add(line_number, "in", "note", "To-do list", text)
    elif item_type == "error":
        timeline.errors.append(str(item.get("message"))[:400])
        holder.add(line_number, "meta", "error", "Error item", str(item.get("message") or item))
    else:
        # runtime refuses any other item (an MCP or collaboration tool) and fails the call.
        timeline.tool(item_type)
        holder.add(line_number, "in", "tool_call", f"Tool call: {item_type}", item, tool=item_type)
    return holder


def parse_codex(lines, limit=TEXT_LIMIT, only=None):
    timeline = Timeline(limit, only)
    slots, latest = {}, {}
    model = session = None
    for line_number, event in _events(lines, timeline):
        try:
            kind = str(event.get("type"))
            if kind == "thread.started":
                session = event.get("thread_id") or session
                model = event.get("model") or model
                timeline.add(line_number, "meta", "init", "Session started", f"thread: {session}")
            elif kind.startswith("item."):
                item = event.get("item") if isinstance(event.get("item"), dict) else {}
                identifier = item.get("id")
                if not isinstance(identifier, str) or not identifier:
                    identifier = f"line-{line_number}"
                if identifier not in slots:
                    # CLI updates are snapshots: keep the position, show the newest.
                    slots[identifier] = len(timeline.entries)
                    timeline.entries.append(None)
                latest[identifier] = (item, kind, line_number)
            elif kind == "turn.completed":
                usage = event.get("usage") or {}
                timeline.add(line_number, "meta", "result", "Turn completed", usage)
            elif kind in ("turn.failed", "error"):
                detail = event.get("error") if kind == "turn.failed" else event.get("message")
                timeline.errors.append(json.dumps(detail, ensure_ascii=False)[:400])
                timeline.add(
                    line_number,
                    "meta",
                    "error",
                    "Turn failed" if kind == "turn.failed" else "Error event",
                    detail,
                )
            elif kind != "turn.started":
                timeline.add(line_number, "meta", "note", f"Event: {kind}", event)
        except ODD_SHAPE as error:
            _odd(timeline, line_number, error)

    for identifier, slot in slots.items():
        item, kind, line_number = latest[identifier]
        try:
            holder = _codex_item(timeline, item, line_number, limit, only)
        except ODD_SHAPE as error:
            holder = Timeline(limit, only)
            _odd(holder, line_number, error)
        for entry in holder.entries:
            entry["partial"] = kind != "item.completed"
        timeline.sent += holder.sent
        timeline.received += holder.received
        timeline.entries[slot] = holder.entries
    flat = []
    for entry in timeline.entries:
        flat += entry if isinstance(entry, list) else [entry] if entry else []
    timeline.entries = flat
    return {"timeline": timeline, "model": model, "session": session}


def parse_stream(path, backend):
    """Full parse of one stdout.jsonl, cached for as long as the file is unchanged."""
    info = stat(path)
    if not info:
        return None
    key = (str(path), info[0], info[1])
    with _lock:
        if key in _streams:
            return _streams[key]
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            parsed = (parse_claude if backend == "claude" else parse_codex)(stream)
    except OSError:
        return None
    timeline = parsed.pop("timeline")
    parsed.update(
        entries=timeline.entries,
        stats={
            "tools": timeline.tools,
            "tool_calls": sum(timeline.tools.values()),
            "web_queries": timeline.queries,
            "sent_chars": timeline.sent,
            "received_chars": timeline.received,
            "errors": timeline.errors,
            "bytes": info[0],
        },
    )
    with _lock:
        _streams[key] = parsed
        while len(_streams) > 12:
            _streams.pop(next(iter(_streams)))
    return parsed


class UsageReader:
    """Follows one event stream as it grows and keeps its usage records up to date.

    A stream can be tens of megabytes and a session may still be writing it, so only the bytes
    added since the last look are read, and only lines that can carry usage are parsed."""

    def __init__(self, backend, inode):
        self.backend, self.inode = backend, inode
        self.usage = StreamUsage(backend)
        self.marks = USAGE_MARKS[backend]
        self.offset = self.line = 0
        self.seen = None  # (size, mtime_ns) of the file at the last look.

    def read(self, path):
        with open(path, "rb") as stream:
            stream.seek(self.offset)
            rest = b""
            while True:
                chunk = stream.read(1 << 22)
                if not chunk:
                    break
                lines = (rest + chunk).split(b"\n")
                rest = lines.pop()
                for raw in lines:
                    self.offset += len(raw) + 1
                    self.line += 1
                    self.count(raw)
        # What is left has no line ending. Unless it is already a whole event it is still being
        # written, and is read again next time.
        if rest.strip() and self.count(rest, tail=True):
            self.offset += len(rest)
            self.line += 1

    def count(self, raw, tail=False):
        """Count one line. False for an unfinished last line."""
        relevant = any(mark in raw for mark in self.marks)
        if not relevant and not tail:
            return True
        try:
            event = loads(raw.decode("utf-8", errors="replace"))
        except ValueError:
            return not tail
        if relevant and isinstance(event, dict):
            try:
                self.usage.feed(event)
            except ODD_SHAPE:
                pass
        return True

    def totals(self):
        """What the stream says so far: {records, final, found}, as plain values."""
        return {
            "records": self.usage.records(),
            "final": self.usage.final(),
            "found": self.usage.found(),
        }


def stream_usage(path, backend):
    """{records, final, found} of an event stream (see StreamUsage), or None if it is unreadable."""
    path = str(path)
    backend = "claude" if backend == "claude" else "codex"
    try:
        info = os.stat(path)
    except OSError:
        return None
    with _usage_lock:
        reader = _readers.pop(path, None)
        if (
            reader is None
            or reader.backend != backend
            or reader.inode != info.st_ino
            or info.st_size < reader.offset
        ):
            reader = UsageReader(backend, info.st_ino)  # A new file, or one that was replaced.
        if reader.seen != (info.st_size, info.st_mtime_ns):
            try:
                reader.read(path)
            except OSError:
                return None
            reader.seen = (info.st_size, info.st_mtime_ns)
        _readers[path] = reader
        while len(_readers) > 2000:
            _readers.pop(next(iter(_readers)))
        return reader.totals()


def _from_stream(fields, backend):
    """Fill a row's figures from its event stream, as runtime.usage_of does for a call that ended
    before usage.json was written. They are partial; without the session's own totals in the
    stream they are also a lower bound. Nothing is filled when the stream says nothing."""
    found = stream_usage(os.path.join(fields["path"], "stdout.jsonl"), backend)
    if not found or not found["found"]:
        return
    totals = tally(found["records"], backend)
    turns, searches = _turns(found["records"], backend)
    fields.update(
        usage=figures(totals),
        usage_partial=True,
        usage_lower_bound=not found["final"],
        reported_cost=totals["reported_cost_usd"] if backend == "claude" else None,
        turns=turns if fields.get("turns") is None else fields["turns"],
        web_searches=searches if fields.get("web_searches") is None else fields["web_searches"],
    )


def _activity(event, backend):
    found = _activity_of(event, backend)
    if found and backend == "claude" and event.get("parent_tool_use_id"):
        return "sub-agent: " + found  # An ultracode proposer's sub-agent.
    return found


def _activity_of(event, backend):
    kind = event.get("type")
    if backend == "claude":
        if kind == "stream_event":
            delta = ((event.get("event") or {}).get("delta") or {}).get("type")
            if delta == "thinking_delta":
                return "thinking"
            if delta == "text_delta":
                return "writing its answer"
            if delta == "input_json_delta":
                return "preparing a tool call"
        elif kind == "assistant":
            for block in reversed((event.get("message") or {}).get("content") or []):
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    detail = block.get("input") or {}
                    hint = (
                        detail.get("query")
                        or detail.get("file_path")
                        or detail.get("pattern")
                        or detail.get("command")
                        or detail.get("description")
                        or detail.get("url")
                        or ""
                    )
                    return f"tool {block.get('name')}: {str(hint)[:80]}".rstrip(": ")
                if isinstance(block, dict) and block.get("type") == "text":
                    return "wrote a message"
        elif kind == "user":
            return "received a tool result"
        elif kind == "result":
            return "finished"
        return ""
    item = event.get("item") if isinstance(event.get("item"), dict) else {}
    if kind == "turn.completed":
        return "finished"
    if item.get("type") == "command_execution":
        return "shell: " + str(item.get("command") or "")[:90]
    if item.get("type") == "reasoning":
        first = (str(item.get("text") or "").strip().splitlines() or [""])[0].strip("* ")
        return ("reasoning: " + first[:90]) if first else "reasoning"
    if item.get("type") in ("web_search", "web_search_call"):
        return "web search: " + str(item.get("query") or "")[:80]
    if item.get("type") == "file_change":
        return "editing files"
    if item.get("type") == "agent_message":
        return "writing its final message"
    return ""


def last_activity(path, backend):
    """One line describing what a running call is doing, from the end of its event stream."""
    info = stat(path)
    if not info or not info[0]:
        return ""
    try:
        with open(path, "rb") as stream:
            stream.seek(max(0, info[0] - 160_000))
            tail = stream.read().decode("utf-8", errors="replace").splitlines()
    except OSError:
        return ""
    for raw in reversed(tail):
        try:
            event = loads(raw)
            found = _activity(event, backend) if isinstance(event, dict) else ""
        except ODD_SHAPE:
            continue  # The cut first line of the tail, an unfinished last line, or an odd event.
        if found:
            return found
    return ""


# ---------------------------------------------------------------------------- call records
def provider_of(backend, fake):
    if fake:
        return "offline demo", "local stand-in (nothing sent)"
    if backend == "claude":
        return "Anthropic", "Claude Code CLI"
    return "OpenAI", "Codex CLI"


def _fields(**known):
    """One ledger row with every field the page and the export read; `known` fills in the rest."""
    fields = {
        "id": "",
        "kind": "",  # proposer, student or judge: the role the call was made for
        "sub": "",  # proposal-001, solver-001/call-002, judge-001/attempt-1 (call-001 / attempt-1)
        "run_id": None,
        "iteration": None,
        "harness": "",
        "comparison": "",  # The challenger of the round the call belongs to.
        "role": "",  # challenger or incumbent: which side of that round the evaluation is
        "problem": "",
        "attempt": None,  # proposal-N, solver-N (the harness run) or the judge's attempt-N
        "call": None,  # call-N of a harness run
        "judge": "",  # judge-NNN of a judge call
        "student": None,  # 1 or 2: which of the workflow's students made a student call
        "backend": "",
        "provider": "",
        "via": "",
        "fake": False,
        "model": "",
        "effort": "",
        "status": "ok",
        "error": None,
        "error_type": None,  # The exception's type in error.json (TimeoutExpired: the call's time limit).
        "refused": None,  # The provider's own words when it refused the request (not retried).
        "retry_pending": False,  # The newest failed call of an episode that has not ended (see retries).
        "note": "",  # A remark that is no failure of the call itself.
        "verdict": "",  # The judge's category, on the attempt that gave it.
        "started": None,
        "ended": None,
        "seconds": None,
        "usage": None,
        "usage_partial": False,  # Read from the event stream: runtime never wrote usage.json.
        "usage_lower_bound": False,  # The stream holds no final totals either.
        "cost": None,  # USD
        "cost_source": "",  # reported (by Claude Code) or prices
        "reported_cost": None,  # What Claude Code reported for its own call, USD.
        "price": None,  # {input, cached_input, cache_write, output}, USD per million tokens
        "price_source": "",  # call, workflow or default
        "turns": None,
        "web_searches": None,
        "warnings": 0,  # Non-fatal errors and policy denials in warnings.json.
        "sandbox": "",  # mh_<role> (a permission profile), workspace-write, read-only or claude
        "network": None,
        "tools": False,
        "web": "disabled",
        "prompt_bytes": None,
        "response_bytes": None,
        "stream_bytes": 0,
        "path": "",
        "unreadable": False,  # The folder could not be parsed.
    }
    fields.update(known)
    return fields


def _closed(key):
    """A folder that exists but may not be opened would look like a call with no files at all:
    say what is wrong instead (see _guarded)."""
    if os.path.isdir(key) and not os.access(key, os.R_OK | os.X_OK):
        raise PermissionError("no permission to open it")


def _warning_count(value):
    if not isinstance(value, dict):
        return 0
    counted = sum(
        len(value.get(key))
        # Codex: errors and policy_denials. A Claude Code proposer: permission_denials, permission_events,
        # the API errors of its sub-agents and the tools they used that were not allowed.
        for key in (
            "errors",
            "policy_denials",
            "permission_denials",
            "permission_events",
            "subagent_errors",
            "subagent_unexpected_tools",
        )
        if isinstance(value.get(key), list)
    )
    # One note each: ultracode could not run sub-agents or never did, or the proposer ended
    # without a final message.
    notes = ("ultracode_unavailable", "ultracode_unused", "empty_final_response")
    return counted + sum(1 for key in notes if value.get(key))


def stream_status(text):
    """runtime.stream_status: the HTTP status in a provider error message, or None."""
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    if isinstance(body, dict):
        status = body.get("status")
        if isinstance(status, int) and not isinstance(status, bool):
            return status
    match = re.search(r'"status"\s*:\s*(\d{3})\b', text) or re.search(
        r"\b(?:HTTP|API Error:?|status(?: code)?)[ :=]+(\d{3})\b", text
    )
    return int(match.group(1)) if match else None


def refusal(directory, limit=FILE_LIMIT):
    """runtime.client_rejection: the provider's own words when it refused a failed call's request
    (an unsupported model, an invalid request, no access), found in the call's event stream; None
    otherwise. Codex reports it as an error or turn.failed event whose message is the JSON body,
    Claude Code as a result event with is_error and api_error_status."""
    text = read_text(os.path.join(str(directory), "stdout.jsonl"), limit)[0]
    for line in text.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "result" and event.get("is_error"):
            status = event.get("api_error_status")
            words = str(event.get("result") or "")
            if status in CLIENT_ERRORS or (
                status is None and stream_status(words) in CLIENT_ERRORS
            ):
                return words[:300] or f"HTTP {status}"
        elif kind in ("error", "turn.failed"):
            nested = event.get("error")
            message = event.get("message") or (
                nested.get("message") if isinstance(nested, dict) else ""
            )
            if isinstance(message, str) and stream_status(message) in CLIENT_ERRORS:
                try:
                    detail = json.loads(message)["error"]["message"]
                except (ValueError, KeyError, TypeError):
                    detail = message
                return str(detail)[:300]
    return None


def final_failure(record):
    """Whether runtime gives up on a failed call at once instead of trying it again: a refusal by
    the provider, the call's own time limit, a cancellation, or a policy or validation error."""
    text = str(record.get("error") or "")
    return (
        bool(record.get("refused"))
        or record.get("error_type") == "TimeoutExpired"
        or any(marker in text for marker in FINAL_FAILURES)
    )


def retried_later(place, calls, number):
    """Whether a later call of the episode in `place` is runtime's retry of call-<number>: it sent
    the same prompt and started only once call-<number> had failed (runtime writes error.json before
    it waits, and the retry's prompt.txt after). A call that merely runs alongside, or a later call
    with another prompt, is not one."""
    failed = os.path.join(place, f"call-{number:03d}")
    ended = stat(os.path.join(failed, "error.json"))
    prompt = stat(os.path.join(failed, "prompt.txt"))
    if ended is None or prompt is None:
        return False
    text = None
    for call in calls:
        if not call.startswith("call-") or not call[5:].isdigit() or int(call[5:]) <= number:
            continue
        other = stat(os.path.join(place, call, "prompt.txt"))
        if other is None or other[0] != prompt[0] or other[1] < ended[1]:
            continue
        if text is None:
            text = read_text(os.path.join(failed, "prompt.txt"))[0]
        if read_text(os.path.join(place, call, "prompt.txt"))[0] == text:
            return True
    return False


def retries(record, number, later, warned, over):
    """A failed student call (call-<number>) that runtime tried again is "retried": a later call of
    the episode is its retry (`later`, see retried_later), and once the episode has ended its
    warnings must also say so. A warning alone is not enough: a search stopped while runtime waited
    to retry leaves the warning but no retry. The newest failed call of an episode that has not
    ended gets retry_pending unless runtime gives up on it at once: runtime may be waiting to try
    it again, which only the caller can tell (a search still writes the memory folder). A failed
    attempt of a request that later succeeded is a normal part of an episode, not its failure."""
    if record.get("status") != "error" or record.get("unreadable"):
        return record
    if over:
        return dict(record, status="retried") if number in warned and later else record
    if final_failure(record):
        return record
    return dict(record, status="retried") if later else dict(record, retry_pending=True)


def _call_fields(key, files, abandoned):
    """The fields of one call folder that only its own files decide; cached while they are unchanged."""
    _closed(key)
    request = read_json(os.path.join(key, "request.json")) if files["request.json"] else None
    unreadable = request is not None and not isinstance(request, dict)
    request = request if isinstance(request, dict) else {}
    settings = request.get("model") if isinstance(request.get("model"), dict) else {}
    overrides = request.get("requested_overrides")
    overrides = overrides if isinstance(overrides, dict) else {}
    backend = backend_of(request)
    launch = read_object(os.path.join(key, "launch.json"))
    process = read_json(os.path.join(key, "process.json")) if files["process.json"] else None
    error = read_json(os.path.join(key, "error.json")) if files["error.json"] else None
    fake = is_fake(launch.get("command") or settings.get("command"))
    provider, via = provider_of(backend, fake)
    # Only a failed call can have been refused; its event stream is read once (the row is cached).
    refused = refusal(key) if files["error.json"] and files["stdout.jsonl"] else None
    message = _message(error)
    if refused and message is not None:
        message += f" (the provider refused the request: {refused})"
    prompt = stat(os.path.join(key, "prompt.txt"))
    stream = files["stdout.jsonl"]
    started = (stat(os.path.join(key, "launch.json")) or prompt or (0, None))[1]

    # runtime.execute writes process.json as soon as the CLI exits, and the files that say how the
    # call went (usage.json, then response.txt or error.json) only after it has read the whole
    # event stream. Until one of the last two exists the call is still being finished, not failed.
    if not files["process.json"] or not (files["error.json"] or files["response.txt"]):
        status = "running"
    elif stopped(error):
        status = "interrupted"
    elif files["error.json"]:
        status = "error"
    else:
        status = "ok"

    access = request.get("access") if isinstance(request.get("access"), dict) else {}
    if backend == "claude":
        tools = request.get("tools") if isinstance(request.get("tools"), list) else []
        # A Claude Code proposer's shell may have network (access.network); a student's never does.
        sandbox, network = "claude", bool(request.get("proposer") and access.get("network") is True)
        has_tools = any(tool != "WebSearch" for tool in tools)
        web = "live" if "WebSearch" in tools else as_text(settings.get("web_search")) or "disabled"
    else:
        sandbox = as_text(access.get("profile")) or as_text(access.get("sandbox"))
        network = access.get("network") if isinstance(access.get("network"), bool) else None
        shell = overrides.get("features.shell_tool")
        has_tools = shell if isinstance(shell, bool) else bool(request.get("proposer"))
        web = as_text(overrides.get("web_search")) or as_text(settings.get("web_search"))
    offered = {key_: settings[key_] for key_ in PRICE_KEYS if key_ in settings}
    fields = _fields(
        backend=backend,
        provider=provider,
        via=via,
        fake=fake,
        model=as_text(settings.get("model")),
        effort=as_text(settings.get("effort")),
        status=status,
        error=message,
        error_type=error.get("type") if isinstance(error, dict) else None,
        refused=refused,
        started=started,
        ended=files["process.json"][2] / 1e9 if files["process.json"] else None,
        seconds=measure(process.get("elapsed_seconds")) if isinstance(process, dict) else None,
        prompt_bytes=prompt[0] if prompt else None,
        response_bytes=files["response.txt"][1] if files["response.txt"] else None,
        stream_bytes=stream[1] if stream else 0,
        warnings=_warning_count(read_json(os.path.join(key, "warnings.json")))
        if files["warnings.json"]
        else 0,
        sandbox=sandbox,
        network=network,
        tools=bool(has_tools),
        web=web or "disabled",
        path=key,
        unreadable=unreadable,
        _offered=offered,  # The prices request.json carries (student calls).
    )
    stored = read_json(os.path.join(key, "usage.json")) if files["usage.json"] else None
    if isinstance(stored, list) and stored:
        totals = tally(stored, backend)
        turns, searches = _turns(stored, backend)
        fields.update(
            usage=figures(totals),
            reported_cost=totals["reported_cost_usd"] if backend == "claude" else None,
            turns=turns,
            web_searches=searches,
        )
    elif status != "running" and stream and stream[1]:
        # No usage.json: the call failed or was stopped before runtime could write it.
        _from_stream(fields, backend)
    if unreadable and not fields["error"]:
        fields["error"] = (
            "request.json does not hold a JSON object, so the settings of this call are unknown."
        )
    return interrupted(fields) if abandoned else fields


def call_row(directory, identifier, context, abandoned=False, books=None):
    """One call: its own fields (cached) with the context the folders around it give.

    `abandoned` is what those folders say: the episode, the judge or the proposal that made the
    call has ended, or a later attempt replaced it. A call without an end of its own is then not
    in flight but was cut short (run.py itself was killed)."""
    key = str(directory)
    mark = (bool(abandoned),) + signature(key, CALL_FILES)
    with _lock:
        cached = _final.get(key)
    if cached is None or cached[0] != mark:
        cached = (mark, _call_fields(key, dict(zip(CALL_FILES, mark[1:])), abandoned))
        with _lock:
            _final[key] = cached
    record = {name: value for name, value in cached[1].items() if name[0] != "_"}
    record.update(context, id=identifier)
    _price(record, books or {}, cached[1].get("_offered"))
    return record


def interrupted(record):
    """A row that says "running" although nothing is running any more: the same row, interrupted.

    Only the caller can know that: the folder above the call shows that what made it has ended,
    or the search has stopped altogether. The tokens of the session are then read from its event
    stream, as runtime.usage_of reads them."""
    if record.get("status") != "running":
        return record
    record = dict(record, status="interrupted")
    path = str(record.get("path") or "")
    info = stat(os.path.join(path, "stdout.jsonl"))
    if not info or not info[0]:
        return record
    if record.get("usage") is None:
        _from_stream(record, record.get("backend"))
        if "price" in record:
            _cost(record)
    if record.get("ended") is None:
        # Without a process record, the last thing the session wrote marks when it ended.
        record["ended"] = info[1]
        if record.get("seconds") is None and measure(record.get("started")) is not None:
            record["seconds"] = max(0.0, info[1] - record["started"])
    return record


def _directories(path, prefix=""):
    try:
        return sorted(
            e.name
            for e in os.scandir(path)
            if e.name.startswith(prefix) and e.is_dir() and not LONE_SURROGATE.search(e.name)
        )
    except OSError:
        return []


def _numbered(names, prefix):
    """The numbered folders runtime and run.py create (proposal-001, solver-002, call-003, judge-001,
    attempt-2), oldest first. Anything else with the same prefix, such as a copy made in a file
    manager, is not a call."""
    size = len(prefix)
    found = [n for n in names if n.startswith(prefix) and re.fullmatch("[0-9]+", n[size:])]
    return sorted(found, key=lambda name: (int(name[size:]), name))


def _attempts(path, prefix):
    return _numbered(_directories(path, prefix), prefix)


def _steady(folder, name, seen):
    """read_object for a small file that every scan needs: parsed again only when it has changed."""
    path = os.path.join(folder, name)
    mark = signature(folder, (name,))
    with _lock:
        cached = _final.get(path)
    if cached is None or cached[0] != mark:
        cached = (mark, read_object(path))
        with _lock:
            _final[path] = cached
    seen.add(path)
    return cached[1]


def _guarded(directory, identifier, context, abandoned, books):
    """The row of one call folder.

    Files that were edited by hand or damaged can hold anything. A folder that cannot be read
    gives one row that says so, instead of an error that would blank the whole ledger."""
    try:
        return call_row(directory, identifier, context, abandoned, books)
    except Exception as error:  # noqa: BLE001 -- see above.
        row = _fields(
            provider="unknown",
            via="unknown",
            status="error",
            error=f"This folder could not be read ({type(error).__name__}: {error}).",
            started=(stat(os.path.join(str(directory), "launch.json")) or (0, None))[1],
            path=str(directory),
            unreadable=True,
        )
        row.update(context, id=identifier)
        return row


def _prune(root, seen):
    """Forget what is cached for folders that are no longer below a scanned root."""
    prefix = os.path.join(str(root), "")
    with _lock:
        for key in [k for k in _final if k.startswith(prefix) and k not in seen]:
            del _final[key]
    with _usage_lock:
        for key in [k for k in _readers if k.startswith(prefix) and os.path.dirname(k) not in seen]:
            del _readers[key]


def _slots(solver, seen):
    """{model: 1 or 2}: which of the episode's students each model is, from its launch.json."""
    listed = _steady(solver, "launch.json", seen).get("students")
    slots = {}
    for index, student in enumerate(listed if isinstance(listed, list) else [], 1):
        if isinstance(student, dict) and isinstance(student.get("model"), str):
            slots.setdefault(student["model"], index)
    return slots


def _same(first, second):
    if os.path.normcase(os.path.normpath(first)) == os.path.normcase(os.path.normpath(second)):
        return True
    try:
        return os.path.realpath(first) == os.path.realpath(second)
    except (OSError, ValueError):
        return False


def _judge_parents(evaluation, relative, run_dirs, seen):
    """Where the judge kept its records for one evaluation: <run_dir>/judge/<relative>, in the run
    that made the evaluation, and the folder its result.json names (a run that is not next to the
    selected one)."""
    parents = [os.path.join(str(run_dir), "judge", *relative) for run_dir in run_dirs if run_dir]
    named = _steady(evaluation, "result.json", seen).get("judge_dir")
    if isinstance(named, str) and named and os.path.isabs(named):
        parent = os.path.dirname(os.path.normpath(named))
        if not any(_same(parent, known) for known in parents):
            parents.append(parent)
    return [parent for parent in parents if os.path.isdir(parent)]


def _judge_rows(parent, prefix, shared, books, seen):
    """The critic's calls for one evaluation: attempt-K of each judge-NNN, with what the judge made
    of them (the verdict on the attempt that gave it, an answer it could not use)."""
    rows = []
    judges = _numbered(_directories(parent, "judge-"), "judge-")
    for judge in judges:
        folder = os.path.join(parent, judge)
        outcome = _steady(folder, "result.json", seen)
        failure = _steady(folder, "error.json", seen)
        failed = outcome.get("failed_attempts") if outcome else failure.get("failed_attempts")
        failed = {
            item.get("attempt"): item.get("error")
            for item in (failed if isinstance(failed, list) else [])
            if isinstance(item, dict)
        }
        attempts = _attempts(folder, "attempt-")
        # The judge has ended once it wrote its result or its error, or a later run replaced it.
        settled = judge != judges[-1] or bool(outcome) or bool(failure)
        for attempt in attempts:
            target = os.path.join(folder, attempt)
            seen.add(target)
            number_ = int(attempt[8:])
            context = dict(
                shared, kind="judge", sub=f"{judge}/{attempt}", judge=judge, attempt=number_
            )
            row = _guarded(
                target,
                f"{prefix}/{judge}/{attempt}",
                context,
                settled or attempt != attempts[-1],
                books,
            )
            if outcome and outcome.get("attempts") == number_:
                row["verdict"] = as_text(outcome.get("category"))
            reason = failed.get(number_)
            if reason and row.get("status") == "ok":
                row["note"] = (
                    f"The judge could not use this answer ({str(reason)[:300]}), so it asked again."
                    if number_ < 2
                    else f"The judge could not use this answer either ({str(reason)[:300]})."
                )
            rows.append(row)
    return rows


def scan_memory(memory_dir, key="m", runs=None, books=None):
    """Every call of the runs that write one memory folder, with the round, harness and problem it
    belongs to: proposer sessions and student calls below the memory folder, and the critic's calls,
    which run.py keeps in the run folder of the run that made each evaluation.

    runs: {run id: run folder}, where the judge records of each run are. books: price_books()."""
    memory = str(memory_dir)
    runs = runs or {}
    records, origins, seen, parents = [], {}, set(), set()
    harnesses = sorted(
        (name for name in _directories(memory, "harness") if HARNESS.fullmatch(name)),
        key=lambda name: int(name[7:]),
    )
    for name in harnesses:
        origin = _steady(os.path.join(memory, name), "origin.json", seen)
        origins[name] = {
            "iteration": whole(origin.get("iteration")),
            "run_id": origin.get("run_id") if isinstance(origin.get("run_id"), str) else None,
        }
    for name in harnesses:
        base = os.path.join(memory, name)
        origin = origins[name]
        inside = _directories(base)
        proposals = _numbered(inside, "proposal-")
        for proposal in proposals:
            context = {
                "kind": "proposer",
                "sub": proposal,
                "harness": name,
                "comparison": name,
                "role": "",
                "problem": "",
                "attempt": int(proposal[9:]),
                "iteration": origin["iteration"],
                "run_id": origin["run_id"],
            }
            folder = os.path.join(base, proposal)
            seen.add(folder)
            # A later attempt exists, or the proposal was committed as src: this one is over.
            over = proposal != proposals[-1] or "src" in inside
            records.append(_guarded(folder, f"{key}:{name}/{proposal}", context, over, books))
        for problem in (item for item in inside if item.startswith("problem_")):
            for evaluation in _directories(os.path.join(base, problem), "evaluation_"):
                folder = os.path.join(base, problem, evaluation)
                details = _steady(folder, "evaluation.json", seen)
                comparison = as_text(details.get("comparison")) or name
                round_origin = origins.get(comparison) or {}
                shared = {
                    "harness": name,
                    "comparison": comparison,
                    "role": as_text(details.get("role")),
                    "problem": as_text(details.get("problem_id")) or problem[8:],
                    "iteration": round_origin.get("iteration"),
                    "run_id": round_origin.get("run_id"),
                }
                prefix = f"{key}:{name}/{problem}/{evaluation}"
                solvers = _attempts(folder, "solver-")
                for solver in solvers:
                    # The episode wrote result.json after it had stopped and recorded every call it
                    # made; a newer attempt (after Resume) also means this one is over.
                    place = os.path.join(folder, solver)
                    over = solver != solvers[-1] or os.path.isfile(
                        os.path.join(place, "result.json")
                    )
                    slots = _slots(place, seen)
                    calls = _attempts(place, "call-")
                    # The calls the episode tried again, as its result.json lists them.
                    episode = _steady(place, "result.json", seen) if over else {}
                    warned = {
                        int(match.group(1))
                        for text in episode.get("warnings") or []
                        if isinstance(text, str)
                        for match in [RETRIED.search(text)]
                        if match
                    }
                    for call in calls:
                        context = dict(
                            shared,
                            kind="student",
                            sub=f"{solver}/{call}",
                            attempt=int(solver[7:]),
                            call=int(call[5:]),
                        )
                        target = os.path.join(place, call)
                        seen.add(target)
                        row = _guarded(target, f"{prefix}/{solver}/{call}", context, over, books)
                        number = int(call[5:])
                        later = row.get("status") == "error" and retried_later(place, calls, number)
                        row = retries(row, number, later, warned, over)
                        if row.get("model") in slots:
                            row["student"] = slots[row["model"]]
                        records.append(row)
                # The run that made the evaluation keeps its judge records; when its origin.json
                # cannot say which run that was, each known run folder is looked in.
                run_id = shared["run_id"]
                places = [runs[run_id]] if run_id in runs else list(runs.values())
                for parent in _judge_parents(folder, (name, problem, evaluation), places, seen):
                    parents.add(parent)
                    records += _judge_rows(parent, prefix, shared, books, seen)
    _prune(memory, seen)
    for parent in parents:
        _prune(parent, seen)
    return records


def scan_loose(root, key, label, books=None):
    """Calls outside memory: single solves (`run.py solve`) and single judge runs (`run.py judge`)
    started from the UI, each in a folder of its own, its records in it or in its out/ folder."""
    records, seen = [], set()
    for name in _directories(root):
        base = os.path.join(str(root), name)
        shared = {
            "harness": label,
            "comparison": "",
            "role": "",
            "problem": name,
            "iteration": None,
            "run_id": None,
        }
        for folder in (base, os.path.join(base, "out")):
            # The episode of `run.py solve` writes result.json when it is over; so does the judge.
            ended = any(
                os.path.isfile(os.path.join(folder, done))
                for done in ("result.json", "error.json", "process.json")
            )
            slots = _slots(folder, seen)
            for call in _attempts(folder, "call-"):
                target = os.path.join(folder, call)
                seen.add(target)
                relative = os.path.relpath(target, str(root)).replace(os.sep, "/")
                context = dict(shared, kind="student", sub=call, attempt=1, call=int(call[5:]))
                row = _guarded(target, f"{key}:{relative}", context, ended, books)
                if row.get("model") in slots:
                    row["student"] = slots[row["model"]]
                records.append(row)
            attempts = _attempts(folder, "attempt-")
            for attempt in attempts:
                target = os.path.join(folder, attempt)
                seen.add(target)
                relative = os.path.relpath(target, str(root)).replace(os.sep, "/")
                context = dict(shared, kind="judge", sub=attempt, attempt=int(attempt[8:]))
                over = ended or attempt != attempts[-1]
                records.append(_guarded(target, f"{key}:{relative}", context, over, books))
    _prune(root, seen)
    return records


# ---------------------------------------------------------------------------- spend
SPEND_COUNTS = ("calls", "running", "failed", "interrupted", "unreported", "partial", "lower_bound")
SPEND_TOKENS = ("input", "fresh", "cached", "cache_write", "output", "reasoning", "total")


def spend_entry():
    entry = {name: 0 for name in SPEND_COUNTS + SPEND_TOKENS}
    entry.update(seconds=0.0, cost=None, reported_cost=None)
    return entry


def add_spend(entry, call):
    """Add one call to a total. `unreported`: the call is over and nothing recorded its usage;
    `partial`: its figures were read from its event stream; `lower_bound`: they are at most a lower
    bound. The true totals are higher whenever either of the first and the last is not 0."""
    status = call.get("status")
    usage = call.get("usage") if isinstance(call.get("usage"), dict) else None
    entry["calls"] += 1
    entry["running"] += int(status == "running")
    entry["failed"] += int(status == "error")
    entry["interrupted"] += int(status == "interrupted")
    entry["unreported"] += int(status != "running" and usage is None)
    entry["partial"] += int(usage is not None and bool(call.get("usage_partial")))
    entry["lower_bound"] += int(usage is not None and bool(call.get("usage_lower_bound")))
    for name in SPEND_TOKENS:
        entry[name] += number((usage or {}).get(name))
    entry["seconds"] += number(call.get("seconds"))
    for name, value in (("cost", call.get("cost")), ("reported_cost", call.get("reported_cost"))):
        if measure(value) is not None:
            entry[name] = (entry[name] or 0) + value


def spend(calls):
    """Totals of some calls: overall, by role (proposer, student, judge) and by model."""
    total, roles, models = spend_entry(), {}, {}
    for call in calls:
        kind = call.get("kind") or "other"
        model = call.get("model") or "(model unknown)"
        add_spend(total, call)
        add_spend(roles.setdefault(kind, spend_entry()), call)
        entry = models.setdefault(
            model, dict(spend_entry(), backend=call.get("backend") or "", student=None, roles={})
        )
        add_spend(entry, call)
        entry["roles"][kind] = entry["roles"].get(kind, 0) + 1
        if call.get("student") and kind == "student":
            entry["student"] = call["student"]
    return {"total": total, "roles": roles, "models": models}


# ---------------------------------------------------------------------------- export
EXPORT_COLUMNS = (
    "started",
    "ended",
    "seconds",
    "kind",
    "sub",
    "run_id",
    "iteration",
    "harness",
    "comparison",
    "role",
    "problem",
    "attempt",
    "call",
    "judge",
    "student",
    "provider",
    "via",
    "backend",
    "model",
    "effort",
    "status",
    "error",
    "note",
    "verdict",
    "input",
    "fresh",
    "cached",
    "cache_write",
    "output",
    "reasoning",
    "total",
    "usage_partial",
    "usage_lower_bound",
    "cost_usd",
    "cost_source",
    "reported_cost_usd",
    "price_input",
    "price_cached_input",
    "price_cache_write",
    "price_output",
    "price_source",
    "turns",
    "web_searches",
    "warnings",
    "sandbox",
    "network",
    "prompt_bytes",
    "response_bytes",
    "path",
    "id",
)


def export_row(call):
    """One call as a flat row of the export: where it belongs, its figures, the prices applied
    (USD per million tokens) and its cost in USD."""
    usage = call.get("usage") if isinstance(call.get("usage"), dict) else {}
    prices = call.get("price") if isinstance(call.get("price"), dict) else {}
    row = {key: call.get(key) for key in EXPORT_COLUMNS}
    row.update({key: usage.get(key) for key in SPEND_TOKENS})
    row.update(
        usage_partial=bool(call.get("usage_partial")),
        usage_lower_bound=bool(call.get("usage_lower_bound")),
        cost_usd=call.get("cost"),
        reported_cost_usd=call.get("reported_cost"),
    )
    for name in PRICE_NAMES:
        row["price_" + name] = prices.get(name)
    for key in ("started", "ended"):
        if measure(call.get(key)) is not None:
            row[key] = time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(call[key]))
    return row


def quoted(call):
    """What one call sent and received, for the export with content: the prompt, the sandbox and
    settings it ran with, every tool result returned to the model during the session, the reply,
    and the files that say how it went. What the CLIs add themselves never reaches disk."""
    detail = call_detail(call)
    launch = detail.get("launch")
    access = detail.get("access")
    return {
        "sent": {
            "prompt": detail.get("prompt"),
            "prompt_truncated": detail.get("prompt_truncated"),
            "launch_command": launch.get("command") if isinstance(launch, dict) else None,
            "requested_settings": detail.get("request"),
            "access": access.get("summary") if isinstance(access, dict) else None,
            # The full text of every tool result in the session's event stream.
            "tool_results": tool_results(call),
        },
        "received": detail.get("response"),
        "reasoning": detail.get("reasoning"),
        "warnings_raw": detail.get("warnings"),
        "error_raw": detail.get("error"),
        "event_stream": os.path.join(str(call.get("path") or ""), "stdout.jsonl"),
        "usage_raw": detail.get("usage_raw"),
    }


# ---------------------------------------------------------------------------- one call in detail
def access_of(request, launch):
    """Where a call could read and write, and whether it had the network, in plain words.

    runtime records the sandbox it resolved for each Codex call in request.json: a permission
    profile (enforced by the operating system) with its filesystem table, or Codex's own legacy
    sandbox mode when the OS sandbox was off. A Claude Code call records its tools and the folders
    its shell must not read; a Claude Code proposer also its folders (read-only and writable) and
    its network."""
    workspace = as_text(launch.get("cwd"))
    found = {
        "mode": "",
        "profile": "",
        "workspace": workspace,
        "workspace_access": "",
        "read": [],
        "write": [],
        "read_only": [],
        "system": [],
        "hidden": [],
        "network": None,
        "summary": [],
    }
    if backend_of(request) == "claude" and request.get("proposer"):
        return _claude_proposer_access(request, found)
    if backend_of(request) == "claude":
        tools = [str(tool) for tool in request.get("tools") or [] if isinstance(tool, str)]
        files = [tool for tool in tools if tool in ("Read", "Write", "Edit", "Glob", "Grep")]
        writes = any(tool in ("Write", "Edit") for tool in files)
        hidden = request.get("deny_read") if isinstance(request.get("deny_read"), list) else []
        found.update(
            mode="claude",
            workspace_access="write" if writes else "read" if files else "",
            read=[workspace] if files and workspace else [],
            write=[workspace] if writes and workspace else [],
            hidden=[str(path) for path in hidden],
            network=False,
        )
        lines = [
            "Claude Code with restricted file tools ("
            + ", ".join(files)
            + "): they work only inside its working folder."
            if files
            else "Claude Code without file tools: it can neither read nor write files."
        ]
        if "Bash" in tools:
            lines.append(
                "Shell (Bash) in Claude Code's own sandbox, without network"
                + (
                    f"; it may not read the {len(hidden)} folders listed as hidden."
                    if hidden
                    else "."
                )
            )
        else:
            lines.append("No shell.")
        lines.append(
            "Network: none, apart from the hosted web search, which runs on the provider's side."
            if "WebSearch" in tools
            else "Network: none."
        )
        found["summary"] = lines
        return found
    access = request.get("access") if isinstance(request.get("access"), dict) else None
    if access is None:
        found["summary"] = ["request.json does not record the sandbox of this call."]
        return found
    requested = access.get("requested") if isinstance(access.get("requested"), dict) else {}
    network = bool(access.get("network"))
    mode = as_text(access.get("sandbox"))
    found.update(mode=mode, network=network)
    asked = [str(path) for path in requested.get("read") or [] if isinstance(path, str)]
    if mode == "permission_profile":
        table = access.get("filesystem") if isinstance(access.get("filesystem"), dict) else {}
        roots = table.get(":workspace_roots")
        workspace_access = as_text(roots.get(".")) if isinstance(roots, dict) else ""
        reads = [str(p) for p, v in table.items() if v == "read" and not str(p).startswith(":")]
        writes = [str(p) for p, v in table.items() if v == "write" and not str(p).startswith(":")]
        wanted = set()
        for path in asked:
            wanted.update((path, os.path.realpath(path)))
        granted = [path for path in reads if path in wanted]
        found.update(
            profile=as_text(access.get("profile")),
            workspace_access=workspace_access,
            read=granted,
            write=writes,
            system=[path for path in reads if path not in wanted],
        )
        readable = ["its working folder"] if workspace_access in ("read", "write") else []
        writable = ["its working folder"] if workspace_access == "write" else []
        readable += granted
        writable += [path for path in writes if not (workspace and _same(path, workspace))]
        found["summary"] = [
            (
                f"Codex permission profile {found['profile'] or '(unnamed)'}, enforced by the "
                "operating system."
            ),
            "Reads: "
            + ", ".join(readable + ["the system minimum and the installed tools listed below"])
            + ".",
            "Writes: " + (", ".join(writable) if writable else "nothing") + ".",
            "Network: " + ("on." if network else "off."),
        ]
        return found
    roots = [str(path) for path in access.get("writable_roots") or [] if isinstance(path, str)]
    found.update(workspace_access="write" if roots else "read", write=roots)
    found["summary"] = [
        (
            f"No permission profile: Codex's own sandbox in {mode or 'an unknown'} mode (the "
            "OS sandbox was off for this call)."
        ),
        "Reads: every file this user account can read.",
        "Writes: "
        + (
            ", ".join(
                "its working folder" if workspace and _same(root, workspace) else root
                for root in roots
            )
            or "nothing"
        )
        + ".",
        "Network: " + ("on." if network else "off."),
    ]
    return found


def _claude_proposer_access(request, found):
    """access_of for a Claude Code proposer: file tools in the workspace and the folders added to
    it, a Bash sandbox, the judge's folders hidden, the network as the proposer's setting says."""
    tools = [str(tool) for tool in request.get("tools") or [] if isinstance(tool, str)]
    access = request.get("access") if isinstance(request.get("access"), dict) else {}

    def paths(value):
        return [str(path) for path in value or [] if isinstance(path, str)]

    workspace = found["workspace"]
    added, writable = paths(access.get("add_dirs")), paths(access.get("writable_roots"))
    read_only = paths(access.get("read_only"))
    hidden = paths(access.get("hidden") or request.get("deny_read"))
    network = access.get("network") is True
    files = [tool for tool in tools if tool in ("Read", "Write", "Edit", "Glob", "Grep")]
    found.update(
        mode="claude",
        workspace_access="write" if "Write" in files or "Edit" in files else "read",
        read=[path for path in added if path not in read_only],
        write=[path for path in writable if not (workspace and _same(path, workspace))],
        read_only=read_only,
        hidden=hidden,
        network=network,
    )
    lines = [
        "Claude Code with restricted file tools ("
        + ", ".join(files)
        + "): they work in its working folder and in the folders added to it; its permission rules "
        "deny what is hidden below, and make the read-only folders read-only."
    ]
    if "Bash" in tools:
        lines.append(
            "Shell (Bash) in Claude Code's own sandbox: it may not read the hidden folders or "
            "write the read-only ones."
        )
    lines.append(
        "Network: "
        + (
            "on, for the shell and the WebFetch tool"
            if network
            else "off for the shell and WebFetch"
        )
        + ("; the hosted web search runs on the provider's side." if "WebSearch" in tools else ".")
    )
    if request.get("ultracode"):
        lines.append(
            "Ultracode: it may start sub-agents (Agent and Workflow tools); their tool calls appear "
            "in the timeline marked sub-agent."
        )
    found["summary"] = lines
    return found


def _settings(request, kind):
    """The settings of a call, from request.json, for the drawer and the export."""
    model = request.get("model") if isinstance(request.get("model"), dict) else {}
    overrides = request.get("requested_overrides")
    overrides = overrides if isinstance(overrides, dict) else {}
    backend = backend_of(request)
    if backend == "claude":
        tools = request.get("tools") if isinstance(request.get("tools"), list) else []
    else:
        shell = overrides.get("features.shell_tool")
        tools = ["shell", "file changes"] if shell is True else []
    return {
        "role": as_text(request.get("role")) or kind,
        "backend": backend,
        "model": as_text(model.get("model")),
        "effort": as_text(model.get("effort")),
        "reasoning_summary": as_text(model.get("reasoning_summary")),
        "timeout_seconds": measure(model.get("timeout_seconds")),
        "tools": [str(tool) for tool in tools],
        "ultracode": request.get("ultracode")
        if isinstance(request.get("ultracode"), bool)
        else None,
        "web_search": as_text(overrides.get("web_search")) or as_text(model.get("web_search")),
        "compact_tokens": measure(overrides.get("model_auto_compact_token_limit")),
        "output_schema": as_text(request.get("output_schema")),
    }


def _episode(record, path):
    """The harness run a student call belongs to: how it ended and what it was given."""
    if record.get("kind") != "student":
        return None
    solver = os.path.dirname(path)
    result = read_json(os.path.join(solver, "result.json"))
    launch = read_object(os.path.join(solver, "launch.json"))
    if not isinstance(result, dict) and not launch:
        return None
    result = result if isinstance(result, dict) else {}
    configured = {}
    for student in launch.get("students") or []:
        if isinstance(student, dict) and isinstance(student.get("model"), str):
            configured.setdefault(student["model"], as_text(student.get("effort")))
    return {
        "folder": solver,
        "status": as_text(result.get("status")),
        "error": _message(result) if result.get("error") else None,
        "calls": whole(result.get("calls")),
        "seconds": measure(result.get("seconds")),
        "cost": measure(result.get("cost_usd")),
        "sandbox": as_text(result.get("sandbox") or launch.get("sandbox")),
        "warnings": [str(item) for item in result.get("warnings") or [] if isinstance(item, str)],
        "limits": launch.get("limits") if isinstance(launch.get("limits"), dict) else {},
        "configured_effort": configured.get(record.get("model"), ""),
    }


def _judge_record(record, path):
    """The judge run a judge call belongs to: what the critic concluded, or why it failed."""
    if record.get("kind") != "judge":
        return None
    folder = os.path.dirname(path)
    result, failure = (
        read_json(os.path.join(folder, "result.json")),
        read_json(os.path.join(folder, "error.json")),
    )
    found = {"folder": folder, "category": "", "score": None, "verdict": "", "edits": "", "bugs": "",
             "attempts": None, "failed_attempts": [], "error": None}  # fmt: skip
    if isinstance(result, dict):
        found.update(
            category=as_text(result.get("category")),
            score=whole(result.get("score")),
            verdict=as_text(result.get("verdict")),
            edits=as_text(result.get("edits")),
            bugs=as_text(result.get("bugs")),
            attempts=whole(result.get("attempts")),
        )
    source = result if isinstance(result, dict) else failure if isinstance(failure, dict) else {}
    failed = source.get("failed_attempts")
    found["failed_attempts"] = [item for item in failed or [] if isinstance(item, dict)]
    if isinstance(failure, dict):
        found["error"] = _message(failure)
    return found


def _cut_short(record, path):
    """In plain words, why a call has no result of its own and where its figures come from."""
    error = read_json(os.path.join(path, "error.json"))
    episode = read_json(os.path.join(os.path.dirname(path), "result.json"))
    episode = episode if record.get("kind") == "student" and isinstance(episode, dict) else {}
    ending = as_text(episode.get("error"))
    if record.get("status") == "retried":
        reason = (
            "This attempt failed before runtime recorded its usage; runtime then sent the same request "
            "again as a new call. The tokens this attempt used still count."
        )
    elif record.get("status") == "retrying":
        reason = (
            "This attempt failed before runtime recorded its usage; runtime is waiting to send the same "
            "request again. The tokens this attempt used still count."
        )
    elif record.get("status") == "error":
        reason = "This call failed before runtime recorded its usage."
    elif isinstance(error, dict) and error.get("type") == "KeyboardInterrupt":
        reason = "The search was stopped (Stop or Ctrl-C) while this call was in flight."
    elif episode.get("status") == "timeout":
        reason = (
            "The harness run that made this call reached its whole-problem time limit, and "
            "runtime stopped the calls still in flight."
        )
    elif ending == "Interrupted":
        reason = "The search was stopped (Stop or Ctrl-C) while this call was in flight."
    elif re.match(r"call-[0-9]+ failed", ending):
        reason = (
            f"Another call of the same harness run failed ({ending.split(':', 1)[0]}), and runtime "
            "stopped the calls still in flight: the run is unscored anyway."
        )
    elif stopped(error):
        reason = (
            "This call was cancelled while in flight: its harness run or evaluation ended (another "
            "evaluation failed, or the search was being stopped)."
        )
    else:
        reason = "run.py ended before this call finished, so nothing recorded how it ended."
    if record.get("usage") is None:
        return (
            reason + " Its event stream holds no token counts either, so what it used is unknown."
        )
    if record.get("usage_lower_bound"):
        return reason + (
            " The token counts shown were added up from the requests in its saved event stream: "
            "they are a lower bound, and runtime counts them as partial."
        )
    return reason + (
        " The token counts shown are the totals the CLI printed at the end of its saved event "
        "stream; runtime counts them as partial because usage.json was never written."
    )


def _notes(record, path):
    notes = []
    if record.get("unreadable") and not record.get("backend"):
        # Nothing at all could be read (see _guarded).
        notes.append(
            "This folder could not be read, so it is not known what was sent from it or what it "
            "used. Its files, as far as they can be listed, are under Files."
        )
        return notes
    if record.get("unreadable"):
        notes.append(
            "Some files of this call do not have the shape runtime writes, so what is shown here may "
            "be incomplete. The files themselves are listed under Files."
        )
    if record.get("fake"):
        notes.append(
            "Offline demo call: a local stand-in program produced this. Nothing was sent to any provider."
        )
    if (
        record.get("status") == "interrupted"
        or record.get("usage_partial")
        or (record.get("status") == "error" and record.get("usage") is None)
        or record.get("status") in ("retried", "retrying")
    ):
        notes.append(_cut_short(record, path))
    if record.get("kind") == "judge":
        notes.append(
            "A judge call is one Codex session of the critic: no shell, an empty scratch folder it "
            "may only read, and the hosted web search. Its answer must be one JSON object that "
            "matches the critic's schema (schema.json); an unusable answer is asked for once more."
        )
    if not record.get("fake"):
        notes.append(
            "The prompt below is the exact text piped to the CLI. The CLI wraps it with its own system prompt, "
            "tool definitions and environment context before sending; those are not written to disk and are not "
            "shown, but they are included in the token counts."
        )
        if record.get("tools"):
            notes.append(
                "This call had tools. Everything a tool returned (file contents, command output) was sent back "
                "to the provider as part of the conversation: see the entries marked 'returned to the model' in the Timeline."
            )
        if record.get("web") == "live":
            notes.append(
                "Hosted web search was enabled: search queries were issued through the provider."
                + (
                    ""
                    if record.get("backend") == "claude"
                    else " The Codex CLI records each query; what a search returned is in the event "
                    "stream only with newer Codex versions."
                )
            )
    return notes


def _detail(record, path):
    prompt, truncated, size = read_text(os.path.join(path, "prompt.txt"))
    response, response_truncated, _ = read_text(os.path.join(path, "response.txt"))
    stderr, _, stderr_size = read_text(os.path.join(path, "stderr.txt"))
    reasoning, reasoning_truncated, _ = read_text(os.path.join(path, "reasoning.md"), 1_000_000)
    request = read_json(os.path.join(path, "request.json"))
    launch = read_json(os.path.join(path, "launch.json"))
    parsed = parse_stream(os.path.join(path, "stdout.jsonl"), record.get("backend"))
    plain = request if isinstance(request, dict) else {}
    return {
        "prompt": prompt,
        "prompt_truncated": truncated,
        "prompt_bytes": size,
        "prompt_sha256": hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        if not truncated
        else None,
        "response": response,
        "response_truncated": response_truncated,
        "request": request,
        "settings": _settings(plain, record.get("kind")),
        "access": access_of(plain, launch if isinstance(launch, dict) else {}),
        "launch": launch,
        "process": read_json(os.path.join(path, "process.json")),
        "usage_raw": read_json(os.path.join(path, "usage.json")),
        "error": read_json(os.path.join(path, "error.json")),
        "warnings": read_json(os.path.join(path, "warnings.json")),
        "stderr": stderr[-30000:],
        "stderr_bytes": stderr_size,
        "reasoning": reasoning,
        "reasoning_truncated": reasoning_truncated,
        "episode": _episode(record, path),
        "judge": _judge_record(record, path),
        "stream": dict(
            parsed["stats"],
            session=parsed.get("session"),
            model=parsed.get("model"),
            entries=len(parsed["entries"]),
        )
        if parsed
        else None,
    }


def call_detail(record):
    """Everything on disk about one call, in the order a reader wants it."""
    path = str(record.get("path") or "")
    files = []
    try:
        for entry in sorted(os.scandir(path), key=lambda e: e.name):
            if entry.is_file() and not LONE_SURROGATE.search(entry.name):
                files.append({"name": entry.name, "size": entry.stat().st_size, "path": entry.path})
    except OSError:
        pass
    detail = {"record": record, "files": files, "notes": _notes(record, path)}
    # What every detail carries, so that a folder that cannot be read still opens and exports.
    detail.update(
        prompt="",
        prompt_truncated=False,
        prompt_bytes=0,
        prompt_sha256=None,
        response="",
        response_truncated=False,
        request=None,
        settings=_settings({}, record.get("kind")),
        access=access_of({}, {}),
        launch=None,
        process=None,
        usage_raw=None,
        error=None,
        warnings=None,
        stderr="",
        stderr_bytes=0,
        reasoning="",
        reasoning_truncated=False,
        episode=None,
        judge=None,
        stream=None,
    )
    try:
        detail.update(_detail(record, path))
    except Exception as error:  # noqa: BLE001 -- a damaged folder still opens, with what could be read.
        detail["notes"].append(
            f"The files of this call could not be read in full ({type(error).__name__}: {error})."
        )
    return detail


def tool_results(record):
    """Everything that was returned to the model during a session, in full.

    One {line, tool, text} per tool result, in the order of the event stream: file contents,
    command output, search results. This is the part of what a session sends to the provider that
    the prompt does not show; the timeline shows the same entries cut to a readable length."""
    parse = parse_claude if record.get("backend") == "claude" else parse_codex
    try:
        path = os.path.join(str(record.get("path") or ""), "stdout.jsonl")
        with open(path, encoding="utf-8", errors="replace") as stream:
            entries = parse(stream, limit=None, only="out")["timeline"].entries
    except OSError:
        return []
    return [
        {"line": entry["line"], "tool": entry.get("tool") or "", "text": entry["text"]}
        for entry in entries
        if not entry.get("partial")  # An unfinished command had not returned anything yet.
    ]


def call_timeline(record, offset=0, limit=400):
    parsed = parse_stream(
        os.path.join(str(record.get("path") or ""), "stdout.jsonl"), record.get("backend")
    )
    entries = parsed["entries"] if parsed else []
    offset = max(0, int(offset))
    return {"entries": entries[offset : offset + limit], "total": len(entries), "offset": offset}


def call_line(record, line):
    """The raw JSON of one event, for entries whose text was clipped in the timeline."""
    path = os.path.join(str(record.get("path") or ""), "stdout.jsonl")
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            for number_, raw in enumerate(stream, 1):
                if number_ == line:
                    try:
                        return json.dumps(loads(raw), ensure_ascii=False, indent=2)[:FILE_LIMIT]
                    except ValueError:
                        return raw[:FILE_LIMIT]
    except OSError:
        pass
    return ""


def forget(prefix=None):
    """Drop cached records (all, or those under one folder) after files were removed."""
    with _lock:
        for key in [k for k in _final if prefix is None or k.startswith(str(prefix))]:
            del _final[key]
        if prefix is None:
            _books.clear()
    with _usage_lock:
        for key in [k for k in _readers if prefix is None or k.startswith(str(prefix))]:
            del _readers[key]
