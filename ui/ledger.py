"""The LLM ledger: every model call a run has made, read back from its own records folder.

runtime.py records every CLI session in a call folder of its own (prompt.txt and request.json beside
it), whoever makes it:

* an ask step's session (the proposer, the judge, the researcher, any models entry a step names):
  <records>/rounds/NN/proposal/call-NNN, <records>/private/rounds/NN/evaluation/problem_X/judge-NNN/
  call-NNN (private: no model reads it), a research session's <session>/find_papers/call-NNN;
* a base model's call, made by a harness through llm(): <records>/rounds/NN/evaluation/problem_X/
  solver-NNN/call-NNN, possibly several in parallel;
* a retried session's failed attempts, call-NNN/failed-NN: runtime keeps only the CLI's own files
  there and tries the same request again in call-NNN, which describes them (described_by).

request.json says what a call is: "kind" (ask or base_model), "model_name" (the models entry), "step"
and, for an ask step, the text it was made from. Records of the first version name the role instead
("proposer", "judge" or "student": a base model); this module keeps that name wherever it is a field
or a value (request.json "role", a row's "student" index, launch.json "students"), and the page and
its messages say "base model".

This module only reads those folders, so the ledger is complete even for runs started from a
terminal. Each folder holds prompt.txt (the exact text piped to the CLI), request.json, launch.json,
stdout.jsonl (the whole event stream), stderr.txt, process.json, usage.json, response.txt or
error.json, reasoning.md and warnings.json; a goal session also goal.json and turns.jsonl.

Tokens are counted the way runtime.usage_of counts them, re-implemented here because the UI server
runs on Python 3.8 and cannot import runtime.py: Codex counts are inclusive (input includes cached
and cache-write tokens, output includes reasoning), Claude Code's are added up (its thinking tokens,
when it reports them, are the reasoning part of its output), and a call that ended without
usage.json is read from its event stream and marked partial. Every row carries the breakdown fresh
input / cached input / cache write / visible output / reasoning and its weighted tokens: each kind
of token counted with its weight, which is the base model's price_* setting divided by its
price_input (only the ratios matter; no money is shown anywhere). Weights come from the workflow
file's base models (the models entries a run_harness step lists); a call of another model is
weighted like the base model that runs the same model, else with the call's own price_* settings,
else with the default ratios of its backend. A call still in flight gets a live estimate from its
event stream (live_estimate): a lower bound, never an exact count.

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
from urllib.parse import unquote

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
    "goal.json",
    "observer.json",
)
# What a call folder is called: call-NNN (the first version's proposal-NNN and attempt-K too), and
# failed-NN for a failed attempt of a call that runtime tried again, inside the call's folder.
FAILED = re.compile(r"failed-[0-9]+")
CALL_NAME = re.compile(r"(call|proposal|attempt)-[0-9]+|failed-[0-9]+")
PYTHON = re.compile(r"(python|pypy)w?[0-9.]*(\.exe)?|py(\.exe)?", re.IGNORECASE)
PLAIN_OPTION = re.compile(r"-([bBdEiIOPqsSuvx]+|[23](\.[0-9]+)?)")  # Interpreter options, no value.
# The price_* settings assumed for a base model whose workflow entry names none (a workflow file
# asks for them; these keep hand-made files and older records readable), by its model (the official
# rates per million tokens: input, cached input, cache write, output), else by its backend. Only
# their ratios matter: they weight cached input, cache writes and output against one fresh input
# token (the weighted tokens of the selection rule).
MODEL_PRICES = {
    "gpt-6.1-sol": (2.0, 0.10, 2.50, 10.0),
    "gpt-6-sol": (2.0, 0.20, 2.50, 10.0),
    "gpt-6-astra": (10.0, 1.0, 12.5, 50.0),
    "gpt-6-luna": (0.10, 0.01, 0.125, 0.50),
    "gpt-5.6-sol": (4.0, 0.40, 5.0, 20.0),
    "claude-opus-5-5": (4.0, 0.20, 5.0, 20.0),
}
DEFAULT_PRICES = {
    backend: MODEL_PRICES[model]
    for backend, model in (("codex", "gpt-6.1-sol"), ("claude", "claude-opus-5-5"))
}
# The weights when a base model's price_input is not above 0 (decision D2 of the core).
FALLBACK_WEIGHTS = (1.0, 0.1, 1.25, 5.0)
WEIGHT_NAMES = ("fresh_input", "cached_input", "cache_write", "output")
# The breakdown of a call's tokens, as runtime.token_breakdown writes it in result.json "tokens":
# output is the visible output, without the reasoning.
TOKEN_KEYS = (
    "fresh_input",
    "cached_input",
    "cache_write",
    "output",
    "reasoning",
    "total",
    "weighted",
)
# A live estimate counts about this many characters per token: text is roughly 3.5-4 characters a
# token, so the estimate errs low.
CHARS_PER_TOKEN = 3.5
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
    # usage.updated: a goal session's running total (see StreamUsage).
    "codex": (b'"turn.completed"', b'"usage.updated"'),
}
# How a partial-message event of Claude Code begins, as the CLI and as the stand-ins write it.
STREAM_EVENT = ('{"type":"stream_event"', '{"type": "stream_event"')
LONE_SURROGATE = re.compile("[\ud800-\udfff]")
# What reading an event with an unexpected shape can raise (a list for an object, absurd nesting).
ODD_SHAPE = (AttributeError, KeyError, TypeError, ValueError, ArithmeticError, RecursionError)
# What runtime writes in error.json when a call was stopped rather than failed: Ctrl-C or Stop, and
# the calls an episode or a round cancels when it ends (time limit, a failed call, Stop).
STOPPED = ("Evaluation cancelled",)
# The "type" in an error.json of a call that was stopped, or interrupted by a pause (the usage
# limit, an outage that lasted, Stop): runtime.Interruption.
STOPPED_TYPES = ("KeyboardInterrupt", "Interruption", "RunInterrupted")
# A goal session's usage record (usage.updated) in the keys `codex exec` uses, and the app-server's
# own names for them.
USAGE_ALIASES = (
    ("input_tokens", ("inputTokens", "input")),
    ("cached_input_tokens", ("cachedInputTokens", "cachedInput", "cached")),
    ("cache_write_input_tokens", ("cacheWriteInputTokens", "cacheWriteInput", "cache_write")),
    ("output_tokens", ("outputTokens", "output")),
    ("reasoning_output_tokens", ("reasoningOutputTokens", "reasoningOutput", "reasoning")),
)
# runtime.CLIENT_ERRORS: HTTP statuses of a request the provider itself refuses. runtime does not
# retry such a call and names the refusal in the error it raises (not in error.json). A 403 is no
# refusal: runtime waits it out like an outage.
CLIENT_ERRORS = (400, 404, 422)
# runtime.Episode.note_retry's warning in a harness run's result.json: this call failed and the
# request was tried again in a later call-NNN. "(attempt 2)"; runs of earlier versions wrote
# "(attempt 2 of 7)".
RETRIED = re.compile(r"call-([0-9]+) failed \(attempt [0-9]+(?: of [0-9]+)?\); retrying")
# Failures runtime never retries (runtime.retryable): a cancellation, the call's own time limit, a
# refusal by the provider and the validation errors of runtime.PERMANENT_FAILURES. (What the CLIs
# report about a call that still answered, a denied tool or an MCP server, is a warning.)
FINAL_FAILURES = (
    "Evaluation cancelled",
    "for Claude Code before running",
    "may not contain parentheses",
    "Sandbox paths must be absolute",
    "Refusing to reuse model output",
    "Unknown backend",
    "the provider refused the request",
)

_lock = threading.Lock()
_usage_lock = threading.Lock()
_final = {}  # folder or file -> (signature of the files it was read from, what was read)
_streams = {}  # (path, size, mtime) -> parsed stream, small LRU
_readers = {}  # stdout.jsonl path -> UsageReader, which follows the stream as it grows
_books = {}  # workflow text -> (None, its base models with their weights)
_weights = {}  # request.json path -> (signature, (model, weights) or None)
_live = {}  # stdout.jsonl path -> LiveReader, which follows a call in flight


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
    """A duration, a size or a count, which may be absent: None unless it is a number from 0 up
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
    (KeyboardInterrupt), a pause (an Interruption: the usage limit, an outage that lasted, Stop), or
    the cancellation of the calls still running when an episode or a round ended (its time limit,
    another call that failed, Stop)."""
    return isinstance(error, dict) and (
        error.get("type") in STOPPED_TYPES or error.get("error") in STOPPED
    )


def _message(error):
    """The text of an error.json: {"type": ..., "error": ...}; a file made by hand may lack the type."""
    if isinstance(error, dict):
        text = error.get("error")
        return text if text is None or isinstance(text, str) else json.dumps(text)
    return None if error is None else str(error)[:2000]


# ---------------------------------------------------------------------------- tokens and weights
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


def thinking(record, tokens):
    """Claude Code's thinking tokens in one usage record, as runtime.claude_thinking finds them:
    usage.output_tokens_details.thinking_tokens, else a flat thinking_tokens, else the
    thinkingTokens of its modelUsage; 0 when it reports none."""
    details = tokens.get("output_tokens_details")
    if isinstance(details, dict) and count(details.get("thinking_tokens")):
        return count(details.get("thinking_tokens"))
    if count(tokens.get("thinking_tokens")):
        return count(tokens.get("thinking_tokens"))
    models = record.get("modelUsage")
    if isinstance(models, dict):
        return sum(
            count(entry.get("thinkingTokens"))
            for entry in models.values()
            if isinstance(entry, dict)
        )
    return 0


def tally(records, backend):
    """runtime.usage_of's sums over a call's usage records (usage.json, or what its stream holds).

    Codex reports each turn inclusively: input_tokens contains the cached and the cache-write tokens,
    output_tokens the reasoning tokens. A Codex call with sub-agents has one more record per
    sub-agent (marked with a "sub_agent" object, or with its parent_thread_id): each one counts.
    Claude Code reports cache reads and writes apart from input_tokens, so input is their sum; its
    thinking tokens, where it reports them, are the reasoning part of its output. A cost Claude
    Code reports is not used: calls are compared in tokens."""
    totals = {"input": 0, "cached": 0, "cache_write": 0, "output": 0, "reasoning": 0}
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
        output = count(tokens.get("output_tokens"))
        totals["input"] += count(tokens.get("input_tokens")) + cached + written
        totals["cached"] += cached
        totals["cache_write"] += written
        totals["output"] += output
        totals["reasoning"] += min(thinking(record, tokens), output)
    return totals


# runtime.MODEL_USAGE_KEYS: the keys of a Claude Code result's modelUsage (per model) and the keys
# of its usage they count.
MODEL_USAGE_KEYS = (
    ("inputTokens", "input_tokens"),
    ("cacheReadInputTokens", "cache_read_input_tokens"),
    ("cacheCreationInputTokens", "cache_creation_input_tokens"),
    ("outputTokens", "output_tokens"),
)
# runtime.MODEL_USAGE_COUNTS: the running figures of each model in a modelUsage.
MODEL_USAGE_COUNTS = (
    "inputTokens",
    "outputTokens",
    "thinkingTokens",
    "cacheReadInputTokens",
    "cacheCreationInputTokens",
    "webSearchRequests",
    "costUSD",
)
# runtime.CODEX_COUNTS: the counts of a Codex turn.completed usage (inclusive).
CODEX_COUNTS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


def taken_off(value, earlier):
    """runtime.taken_off: value - earlier for a running count or cost (never below 0); other
    values as they are."""
    numbers = all(
        isinstance(item, (int, float)) and not isinstance(item, bool) for item in (value, earlier)
    )
    if not numbers:
        return value
    rest = value - earlier
    return max(round(rest, 6) if isinstance(rest, float) else rest, 0)


def claude_own(result, restored):
    """runtime.claude_own: a resumed run's result with what its session had before (`restored`)
    taken off its modelUsage and total_cost_usd. A result whose cost is below the restored one
    did not go on from it: it is taken as it is."""
    cost, earlier = result.get("total_cost_usd"), restored.get("total_cost_usd")
    numbers = [
        value
        for value in (cost, earlier)
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    ]
    if len(numbers) == 2 and cost < earlier:
        return result
    before = restored.get("modelUsage") if isinstance(restored.get("modelUsage"), dict) else {}
    own = dict(result)
    models = result.get("modelUsage")
    if isinstance(models, dict):
        own["modelUsage"] = {}
        for name, entry in models.items():
            known = before.get(name)
            if isinstance(entry, dict) and isinstance(known, dict):
                entry = {
                    key: taken_off(value, known.get(key)) if key in MODEL_USAGE_COUNTS else value
                    for key, value in entry.items()
                }
            own["modelUsage"][name] = entry
    own["total_cost_usd"] = taken_off(cost, earlier)
    return own


def claude_totals(result, restored=None):
    """runtime.claude_totals: the usage record of a Claude Code result event, with each count of
    its `usage` (the main conversation's last turn only) raised to the sum over its modelUsage
    (every model, sub-agents and web searches too) where that is more. A resumed session's
    modelUsage goes on from what its earlier runs had: `restored` is taken off first."""
    if isinstance(restored, dict) and restored:
        result = claude_own(result, restored)
    reported = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    models = result.get("modelUsage")
    entries = list(models.values()) if isinstance(models, dict) else []
    entries = [entry for entry in entries if isinstance(entry, dict)]
    merged = dict(reported)
    for source, target in MODEL_USAGE_KEYS:
        total = sum(count(entry.get(source)) for entry in entries)
        if total > count(reported.get(target)):
            merged[target] = total
    spent = sum(count(entry.get("thinkingTokens")) for entry in entries)
    if spent > thinking({}, reported):
        details = reported.get("output_tokens_details")
        merged["output_tokens_details"] = dict(
            details if isinstance(details, dict) else {}, thinking_tokens=spent
        )
    record = {"usage": merged}
    record.update({key: result.get(key) for key in ("modelUsage", "total_cost_usd", "num_turns")})
    return record


def codex_own(records, restored):
    """runtime.codex_own: a Codex exec call that resumed a thread reports the thread's total in its
    turn.completed; what the thread had before (`restored`) is taken off its last total, its one
    record then. Without `restored`, or with a total that did not go on from it, the records as
    they are."""
    if not isinstance(restored, dict) or not restored or not records:
        return records
    last = records[-1] if isinstance(records[-1], dict) else {}
    if count(last.get("input_tokens")) < count(restored.get("input_tokens")):
        return records
    return [
        {
            key: taken_off(value, restored.get(key)) if key in CODEX_COUNTS else value
            for key, value in last.items()
        }
    ]


def exec_usage(usage):
    """The tokens of a usage.updated event (a goal session's running total for its thread) as a
    record of `codex exec`: input_tokens (with the cached and cache-write tokens),
    cached_input_tokens, cache_write_input_tokens, output_tokens (with the reasoning) and
    reasoning_output_tokens. {} when the event holds none."""
    if isinstance(usage, dict) and isinstance(usage.get("total"), dict):
        usage = usage["total"]
    if not isinstance(usage, dict):
        return {}
    found = {}
    for key, aliases in USAGE_ALIASES:
        for name in (key, *aliases):
            if measure(usage.get(name)) is not None:
                found[key] = count(usage.get(name))
                break
    return found


def figures(totals):
    """The token figures of a row: runtime's counts (input and output inclusive), plus the new input
    (neither read from nor written to the cache), the visible output (output without reasoning)
    and the total."""
    usage = {key: totals[key] for key in ("input", "cached", "cache_write", "output", "reasoning")}
    usage["fresh"] = max(usage["input"] - usage["cached"] - usage["cache_write"], 0)
    usage["visible"] = max(usage["output"] - usage["reasoning"], 0)
    usage["total"] = usage["input"] + usage["output"]
    return usage


def sub_agent_record(record):
    """Whether a Codex usage record is a sub-agent's: runtime marks it with a "sub_agent" object
    ({thread_id, agent_path, parent_thread_id, model, effort}); a record that names a
    parent_thread_id at its top level, even an unknown one, is one too."""
    return isinstance(record, dict) and ("sub_agent" in record or "parent_thread_id" in record)


def agents_of(records, record):
    """A Codex call's tokens per agent, when its usage records hold sub-agents' (sub_agent_record):
    the main agent first (the other records), then one entry per sub-agent thread in the order of
    the records, each with thread_id, agent_path, parent_thread_id, model, effort, its number of
    records and its tokens (breakdown, weighed with the call's weights). The entries add up to the
    call's tokens. None for any other call. `record` is the call's row."""
    if record.get("backend") != "codex" or not isinstance(records, list):
        return None
    marked = [item for item in records if sub_agent_record(item)]
    if not marked:
        return None
    weights = record.get("weights")
    main = [item for item in records if isinstance(item, dict) and not sub_agent_record(item)]
    agents = [{
        "agent": "main",
        "thread_id": as_text(record.get("thread_id")) or None,
        "agent_path": None,
        "parent_thread_id": None,
        "model": as_text(record.get("model")) or None,
        "effort": as_text(record.get("effort")) or None,
        "records": len(main),
        "tokens": breakdown(tally(main, "codex"), weights),
    }]
    threads = {}
    for item in marked:
        about = item.get("sub_agent") if isinstance(item.get("sub_agent"), dict) else item
        thread = as_text(about.get("thread_id")) or f"(no thread id {len(threads) + 1})"
        if thread not in threads:
            threads[thread] = {
                "agent": "sub_agent",
                "thread_id": as_text(about.get("thread_id")) or None,
                "agent_path": as_text(about.get("agent_path")) or None,
                "parent_thread_id": as_text(about.get("parent_thread_id")) or None,
                "model": as_text(about.get("model")) or None,
                "effort": as_text(about.get("effort")) or None,
                "records": [],
            }
        threads[thread]["records"].append(item)
    for entry in threads.values():
        own = entry.pop("records")
        entry["records"] = len(own)
        entry["tokens"] = breakdown(tally(own, "codex"), weights)
        agents.append(entry)
    return agents


def _turns(records, backend):
    """(turns, hosted web searches) of a call's usage records, None where nothing says. A Codex
    record of a sub-agent is no turn of the call's own."""
    if backend == "codex":
        return len([record for record in records if not sub_agent_record(record)]), None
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
    """A price_* setting as runtime reads one: 0 when it is not a number."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return 0.0
    return float(value)


def weights_of(prices):
    """{fresh_input, cached_input, cache_write, output}: what one token of each kind counts compared
    with one fresh input token, from a base model's price settings ({input, cached_input,
    cache_write, output}): each divided by the input price. Without an input price above 0,
    1 / 0.1 / 1.25 / 5."""
    prices = prices if isinstance(prices, dict) else {}
    base = rate(prices.get("input"))
    if base <= 0:
        return dict(zip(WEIGHT_NAMES, FALLBACK_WEIGHTS))
    return {
        "fresh_input": 1.0,
        "cached_input": rate(prices.get("cached_input")) / base,
        "cache_write": rate(prices.get("cache_write")) / base,
        "output": rate(prices.get("output")) / base,
    }


def default_weights(backend, model=None):
    """The weights of the default prices for a model (MODEL_PRICES), else for a backend."""
    if isinstance(model, str) and model in MODEL_PRICES:
        return weights_of(dict(zip(PRICE_NAMES, MODEL_PRICES[model])))
    return weights_of(default_prices(backend))


def weighted(usage, weights):
    """runtime.weighted_tokens: fresh input, cached input, cache writes and the whole output
    (visible and reasoning), each counted with its weight, to one decimal. `usage` holds the
    inclusive figures."""
    return breakdown(usage, weights)["weighted"]


def breakdown(usage, weights=None):
    """runtime.tokens_block: the token breakdown of the contract (result.json "tokens"):
    fresh_input, cached_input, cache_write, output (visible, without reasoning), reasoning, total
    (the sum of those five) and weighted. `usage` holds the inclusive figures of figures() or of a
    result.json usage entry."""
    usage = {
        key: count((usage or {}).get(key))
        for key in ("input", "cached", "cache_write", "output", "reasoning")
    }
    weights = weights if isinstance(weights, dict) else default_weights("codex")
    found = {
        "fresh_input": max(usage["input"] - usage["cached"] - usage["cache_write"], 0),
        "cached_input": usage["cached"],
        "cache_write": usage["cache_write"],
        "output": max(usage["output"] - usage["reasoning"], 0),
        "reasoning": usage["reasoning"],
    }
    found["total"] = sum(found.values())
    found["weighted"] = round(
        found["fresh_input"] * weights["fresh_input"]
        + found["cached_input"] * weights["cached_input"]
        + found["cache_write"] * weights["cache_write"]
        + (found["output"] + found["reasoning"]) * weights["output"],
        1,
    )
    return found


def recorded_tokens(value):
    """A "tokens" block as the new runtime writes it (result.json), checked; None when absent."""
    if not isinstance(value, dict):
        return None
    found = {}
    for key in TOKEN_KEYS:
        number_ = measure(value.get(key))
        if number_ is None:
            return None
        found[key] = number_
    return found


def add_tokens(total, tokens):
    """Add one breakdown to another (in place); returns the total."""
    for key in TOKEN_KEYS:
        total[key] = total.get(key, 0) + number((tokens or {}).get(key))
    return total


def empty_tokens():
    return {key: 0 for key in TOKEN_KEYS}


class StreamUsage:
    """Usage records rebuilt from an event stream, as runtime.stream_usage rebuilds them for a call
    that ended before usage.json: Codex's turn.completed records; Claude Code's last result event,
    or, without one, the latest counts of each message (snapshots only grow)."""

    def __init__(self, backend):
        self.backend = backend
        self.completed = []  # Codex: the usage of each completed turn.
        self.live = {}  # Codex goal session: its running total (usage.updated), exact.
        self.result = None  # Claude Code: the last result event.
        self.messages = {}  # Claude Code: message id -> the highest count seen per key.
        self.current = None

    def feed(self, event):
        kind = event.get("type")
        if self.backend == "codex":
            if kind == "turn.completed":
                self.completed.append(event.get("usage") or {})
            elif kind == "usage.updated":
                self.live = exec_usage(event.get("usage")) or self.live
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
                if key == "output_tokens_details" and isinstance(value, dict):
                    # Claude Code's thinking tokens: the reasoning part of the output.
                    known = merged.get(key) if isinstance(merged.get(key), dict) else {}
                    merged[key] = {
                        "thinking_tokens": max(
                            count(known.get("thinking_tokens")),
                            count(value.get("thinking_tokens")),
                        )
                    }
                    continue
                merged[key] = max(count(merged.get(key)), count(value))

    def unfinished_turn(self):
        """What a goal session's running total holds beyond its completed turns: the tokens of a
        turn that never completed (it was paused, stopped or killed). {} when there are none."""
        if not self.live:
            return {}
        done = tally(self.completed, "codex")
        rest = {}
        for key, name in (
            ("input", "input_tokens"),
            ("cached", "cached_input_tokens"),
            ("cache_write", "cache_write_input_tokens"),
            ("output", "output_tokens"),
            ("reasoning", "reasoning_output_tokens"),
        ):
            more = count(self.live.get(name)) - done[key]
            if more > 0:
                rest[name] = more
        return rest

    def records(self, restored=None):
        """The usage records, as runtime.stream_usage gives them. `restored`: what a resumed
        session had before this call (request.json's session.restored), taken off the running
        totals the CLI reports for it (claude_totals, codex_own)."""
        if self.backend == "codex":
            if self.live:  # A goal session's meter counts this call's own tokens already.
                rest = self.unfinished_turn()
                return list(self.completed) + ([rest] if rest else [])
            return codex_own(list(self.completed), restored)
        if self.result is not None:
            return [claude_totals(self.result, restored)]
        return [{"usage": usage} for usage in self.messages.values()]

    def final(self):
        """True when the stream holds the session's own totals, not only what each request reported."""
        if self.backend == "codex":
            return bool(self.completed) or bool(self.live)  # The server's own total counts.
        return self.result is not None

    def found(self):
        """True when the stream says anything at all about tokens."""
        return (
            bool(self.completed)
            or bool(self.live)
            or self.result is not None
            or bool(self.messages)
        )


# ---------------------------------------------------------------------------- token weights
def default_prices(backend):
    """The default price settings for a backend, as {input, cached_input, cache_write, output}.
    Only their ratios are used (weights_of)."""
    return dict(zip(PRICE_NAMES, DEFAULT_PRICES.get(backend, DEFAULT_PRICES["codex"])))


def run_harness_models(config):
    """The names in the `models:` list of every run_harness step of a workflow's YAML mapping (the
    inner steps of a for_each too), in the order the steps are written, each once."""
    names = []

    def look(step):
        if not isinstance(step, dict):
            return
        if step.get("kind") == "run_harness":
            for name in step.get("models") or []:
                if isinstance(name, str) and name not in names:
                    names.append(name)
        for inner in step.get("do") if isinstance(step.get("do"), list) else []:
            look(inner)

    steps = config.get("steps")
    for step in steps.values() if isinstance(steps, dict) else []:
        look(step)
    return names


def students(config):
    """The base models a workflow names, first one first, each as a dict: "student" (1, 2, ...),
    "slot" (its models entry), "model", "backend", "effort" and "weights" ({fresh_input,
    cached_input, cache_write, output}). The weights are the ratios of the price_* settings to
    price_input (only the ratios are used).

    `config` is a workflow file's YAML mapping: its base models are the models entries that a
    run_harness step lists. What an entry leaves out is filled in with the defaults of its model,
    else of its backend."""
    found = []
    if not isinstance(config, dict):
        return found
    models = config.get("models") if isinstance(config.get("models"), dict) else {}
    for slot in run_harness_models(config):
        entry = models.get(slot)
        if not isinstance(entry, dict):
            continue
        backend = entry.get("backend") if entry.get("backend") in DEFAULT_PRICES else "codex"
        model = entry.get("model", DEFAULT_MODELS[backend])
        if not isinstance(model, str) or not model.strip():
            continue
        defaults = MODEL_PRICES.get(model, DEFAULT_PRICES[backend])
        prices = {}
        for name, key, default in zip(PRICE_NAMES, PRICE_KEYS, defaults):
            value = entry.get(key, default)
            prices[name] = float(value) if measure(value) is not None else float(default)
        found.append(
            {
                "student": len(found) + 1,
                "slot": slot,
                "model": model,
                "backend": backend,
                "effort": as_text(entry.get("effort")) or "max",
                "weights": weights_of(prices),
            }
        )
    return found


def _book(entries):
    """{model: base model}: the first base model of each model is the one that weighs its tokens."""
    book = {}
    for entry in entries:
        book.setdefault(entry["model"], entry)
    return book


def workflow_students(text):
    """The base models a workflow file names, from its YAML text."""
    if not isinstance(text, str) or not text:
        return []
    with _lock:
        cached = _books.get(text)
    if cached is None:
        try:
            import yaml  # The UI server's one dependency besides the standard library.

            values = yaml.safe_load(text)
        except Exception:  # noqa: BLE001 -- a file that does not parse names no base model.
            values = None
        cached = (None, students(values))
        with _lock:
            if len(_books) > 200:
                _books.clear()
            _books[text] = cached
    return cached[1]


def price_books(runs, workflow_text=None):
    """{run id: {model: base model}} for each run, and under None, the base models of the workflow
    file as it is now. A run has no weights of its own: the workflow file's are the ones applied
    (weights_for), because only their ratios matter and every figure is weighed again with the
    current ones, as runtime weighs earlier evaluations."""
    book = _book(workflow_students(workflow_text))
    books = {None: book}
    for run_id in runs or {}:
        if run_id:
            books[run_id] = book
    return books


_request = threading.local()


def use_workflow(text):
    """Weigh what this thread reads next with the base models of a workflow file (its YAML text):
    the server calls it for each request, with the workflow file the request is about. Code that
    has no workflow file (tests) weighs with what each call carried."""
    _request.book = _book(workflow_students(text))


def current_book():
    """{model: base model} of the workflow file use_workflow() named in this thread, else {}."""
    return getattr(_request, "book", None) or {}


def _student_in(book, model, backend):
    student = (book or {}).get(model) if isinstance(model, str) else None
    return student if student and student.get("backend") == backend else None


def _same_backend(book, backend):
    """The first base model of a book on `backend`, or None."""
    return next((s for s in (book or {}).values() if s.get("backend") == backend), None)


def profile_weights(book, model, backend):
    """runtime.profile_for: the weights the selection gives a model's tokens with the workflow's
    base models now (`book`): its base model's by model name, else the first base model's on the
    same backend, else 1 / 0.1 / 1.25 / 5 (runtime.DEFAULT_WEIGHTS)."""
    student = (book or {}).get(model) if isinstance(model, str) else None
    student = student or _same_backend(book, backend)
    if student:
        return dict(student["weights"])
    return dict(zip(WEIGHT_NAMES, FALLBACK_WEIGHTS))


def weights_for(books, model, backend, offered=None):
    """(weights, source) for tokens of `model` on `backend`: the weights of the workflow file's
    base model on that model now, else of its first base model on that backend, as the selection
    weighs an evaluation (profile_weights: "workflow"); else the price_* settings the call itself
    carried (`offered`, from its request.json: "call"); else the default ratios for the model
    or the backend ("default")."""
    book = (books or {}).get(None)
    student = _student_in(book, model, backend) or _same_backend(book, backend)
    if student:
        return dict(student["weights"]), "workflow"
    if offered:
        prices = {name: rate(offered.get(key, 0)) for name, key in zip(PRICE_NAMES, PRICE_KEYS)}
        return weights_of(prices), "call"
    return default_weights(backend, model), "default"


def _weigh(record, books, offered):
    """Settle the weights of a call and its token breakdown (weights_for). A proposer or judge call
    carries no price_* settings: it is weighed like the base model with the same model and
    backend."""
    weights, source = weights_for(books, record.get("model"), record.get("backend"), offered)
    record.update(weights=weights, weights_source=source)
    _tokens(record)


def _tokens(record):
    usage = record.get("usage")
    record["tokens"] = breakdown(usage, record.get("weights")) if isinstance(usage, dict) else None


def reweighed(tokens, weights):
    """A breakdown with its weighted tokens worked out again from its categories with `weights`
    (runtime weighs every record with the current settings, never with a stored figure)."""
    if not isinstance(weights, dict):
        return tokens
    found = dict(tokens)
    found["weighted"] = round(
        number(found.get("fresh_input")) * weights["fresh_input"]
        + number(found.get("cached_input")) * weights["cached_input"]
        + number(found.get("cache_write")) * weights["cache_write"]
        + (number(found.get("output")) + number(found.get("reasoning"))) * weights["output"],
        1,
    )
    return found


def _model_tokens(entry, weights):
    """runtime.tokens_block: the breakdown of one model's entry of a harness run's usage
    (result.json): the categories the new runtime writes (an entry with "fresh_input" is read as
    is), else split from an older record's inclusive counts; weighted with `weights`."""
    if "fresh_input" in entry:
        found = {key: count(entry.get(key)) for key in TOKEN_KEYS[:5]}
        found["total"] = sum(found.values())
        return reweighed(found, weights)
    return breakdown(entry, weights)


def evaluation_tokens(result, weights_by_model=None, book=None):
    """(tokens, {model: tokens}) of a harness run or an evaluation (result.json, solver.json): the
    sum over its usage per model, weighed as storage.figures weighs it for the selection: with the
    workflow's base models now (`book`, profile_weights) and never with a stored "weighted" figure.
    Without a book (no workflow file: tests), each model is weighed with
    `weights_by_model` (solver_weights: what its calls carried) or the defaults. A record
    without usage per model gives its "tokens" categories, weighed with the book's first base model.
    (None, {}) when the record holds no usage at all."""
    result = result if isinstance(result, dict) else {}
    usage = result.get("usage") if isinstance(result.get("usage"), dict) else {}
    weights_by_model = weights_by_model or {}
    models = {}
    for name, entry in usage.items():
        if not isinstance(name, str) or not isinstance(entry, dict):
            continue
        backend = entry.get("backend") if entry.get("backend") in DEFAULT_PRICES else "codex"
        if book:
            weights = profile_weights(book, name, entry.get("backend"))
        else:
            weights = weights_by_model.get(name) or default_weights(backend, name)
        models[name] = _model_tokens(entry, weights)
    if models:
        return _summed(models.values()), models
    recorded = recorded_tokens(result.get("tokens"))
    if recorded is not None and book:
        recorded = reweighed(recorded, dict(next(iter(book.values()))["weights"]))
    return (recorded, {}) if recorded is not None else (None, {})


def _summed(items):
    total = empty_tokens()
    for item in items:
        add_tokens(total, item)
    total["weighted"] = round(total["weighted"], 1)
    return total


def solver_weights(solver):
    """{model: weights} of one harness run (solver-NNN): the price_* settings its base model calls
    carried in request.json, which are the ones runtime used. Read once per version of the files."""
    solver = str(solver)
    found = {}
    for call in _attempts(solver, "call-"):
        path = os.path.join(solver, call, "request.json")
        mark = signature(os.path.join(solver, call), ("request.json",))
        with _lock:
            cached = _weights.get(path)
        if cached is None or cached[0] != mark:
            request = read_object(path)
            settings = request.get("model") if isinstance(request.get("model"), dict) else {}
            model = settings.get("model")
            offered = {key: settings[key] for key in PRICE_KEYS if key in settings}
            value = None
            if isinstance(model, str) and offered:
                prices = {
                    name: rate(offered.get(key, 0)) for name, key in zip(PRICE_NAMES, PRICE_KEYS)
                }
                value = (model, weights_of(prices))
            cached = (mark, value)
            with _lock:
                if len(_weights) > 20000:
                    _weights.clear()
                _weights[path] = cached
        if cached[1] and cached[1][0] not in found:
            found[cached[1][0]] = cached[1][1]
    return found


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
        # Any other item: a sub-agent tool (collab_tool_call) of a model with sub_agents: true,
        # else a tool the call was not given, which runtime keeps as a warning (unexpected_tools).
        timeline.tool(item_type)
        holder.add(line_number, "in", "tool_call", f"Tool call: {item_type}", item, tool=item_type)
    return holder


class GoalTrace:
    """What the event stream of a goal session says about it, besides the usual events: its
    thread, its turns (each started by the meta-harness or, on its own, by Codex), the goal's status
    changes, the compactions of its context and the server's running token total
    (usage.updated)."""

    def __init__(self):
        self.thread_id = None
        self.turns = []  # {number, id, trigger, line}
        self.statuses = []  # {status, line}: only the changes
        self.compactions = 0
        self.rate_limits = 0
        self.usage = {}  # The newest usage.updated, as exec_usage gives it.
        self.updates = 0

    def turn(self, line, event):
        trigger = as_text(event.get("trigger"))
        how = {
            "auto": " (Codex continued the goal on its own)",
            "explicit": " (started by the meta-harness)",
        }.get(trigger, "")
        number = len(self.turns) + 1
        turn = {"number": number, "id": as_text(event.get("turn_id")), "trigger": trigger}
        self.turns.append(dict(turn, line=line))
        return f"Turn {number} started{how}"

    def status(self, line, event):
        """The goal's new status when this event changed it, else None."""
        goal = event.get("goal") if isinstance(event.get("goal"), dict) else {}
        status = as_text(event.get("status")) or as_text(goal.get("status"))
        if not status or (self.statuses and self.statuses[-1]["status"] == status):
            return None
        self.statuses.append({"status": status, "line": line})
        return status

    def usage_update(self, event):
        self.usage = exec_usage(event.get("usage")) or self.usage
        self.updates += 1

    def summary(self):
        """None for a stream that is no goal session's (no turn, status, usage or compaction)."""
        if not (self.turns or self.statuses or self.updates or self.compactions):
            return None
        return {
            "thread_id": self.thread_id,
            "turns": self.turns,
            "statuses": self.statuses,
            "compactions": self.compactions,
            "rate_limits": self.rate_limits,
            "usage": figures(tally([self.usage], "codex")) if self.usage else None,
            "usage_updates": self.updates,
        }


def parse_codex(lines, limit=TEXT_LIMIT, only=None):
    timeline = Timeline(limit, only)
    slots, latest = {}, {}
    model = session = None
    goal = GoalTrace()
    for line_number, event in _events(lines, timeline):
        try:
            kind = str(event.get("type"))
            if kind == "thread.started":
                session = event.get("thread_id") or session
                goal.thread_id = session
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
            elif kind == "turn.started":
                # `codex exec` marks its one turn with nothing: only a goal session's turns have
                # an id.
                if event.get("turn_id") or event.get("trigger"):
                    title = goal.turn(line_number, event)
                    turn_id = event.get("turn_id")
                    timeline.add(line_number, "meta", "turn", title, f"turn: {turn_id}")
            elif kind == "usage.updated":
                goal.usage_update(event)  # Far too many for the timeline: the summary has the last.
            elif kind == "goal.updated":
                status = goal.status(line_number, event)
                if status:
                    timeline.add(line_number, "meta", "goal", f"Goal status: {status}", event)
            elif kind == "turn.input":
                # What was sent to the model to start or continue a turn (the first is the prompt).
                text = as_text(event.get("text"))
                timeline.add(line_number, "meta", "turn_input", "Input of the turn", text)
            elif kind == "turn.interrupted":
                title = "Turn interrupted"
                timeline.add(line_number, "meta", "turn", title, f"turn: {event.get('turn_id')}")
            elif kind == "server.request":
                # The server asked for an approval or an answer; none is ever given.
                title = "The server asked for something (refused)"
                timeline.add(line_number, "meta", "note", title, event)
            elif kind == "warning":
                text = as_text(event.get("message")) or event
                timeline.add(line_number, "meta", "note", "Warning", text)
            elif kind == "context.compacted":
                goal.compactions += 1
                timeline.add(line_number, "meta", "compaction", "Context compacted", event)
            elif kind == "rate_limits":
                goal.rate_limits += 1
                timeline.add(line_number, "meta", "note", "Weekly limit reading", event)
            else:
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
    return {"timeline": timeline, "model": model, "session": session, "goal": goal.summary()}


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

    def totals(self, restored=None):
        """What the stream says so far: {records, final, found}, as plain values."""
        return {
            "records": self.usage.records(restored),
            "final": self.usage.final(),
            "found": self.usage.found(),
        }


class LiveReader:
    """Follows the event stream of a call in flight and keeps what can be said about it before the
    CLI reports any tokens (Codex reports them only when its turn ends, which can be hours later).

    What the model wrote (messages, the commands it ran without the shell around them, its
    reasoning summaries) and what tools returned to it (command output, search results) are counted
    in characters, at CHARS_PER_TOKEN characters a token. The total is a lower bound (the input,
    counted per model step, is most of it and stays well below the exact figure: 10-53% on the live
    run's finished calls); the split into input, output and reasoning is approximate (code can take
    more characters a token, so the output can come out up to ~12% high). Claude Code reports the usage of each request in
    its stream as it goes: when it does, those figures are kept too (`reported`). Only the bytes
    added since the last look are read."""

    def __init__(self, backend, inode):
        self.backend, self.inode = backend, inode
        self.offset = 0
        self.seen = None
        self.usage = StreamUsage(backend)
        self.done = set()  # Codex item ids already counted (item.completed only).
        self.chars = {"message": 0, "reasoning": 0, "command": 0, "returned": 0}
        self.steps = {"messages": 0, "reasoning": 0, "commands": 0, "searches": 0, "edits": 0}
        # Every model step is one request that sent the whole context again: the prompt and what the
        # session holds so far. `resent` adds up the session's characters at each step (the prompt
        # is added per step in estimate(), when its size is known).
        self.resent = 0
        self.requests = 0
        self.events = 0  # events read: 0 means the CLI has printed nothing yet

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
                    self.line(raw)
        # An unfinished last line is read again next time.

    def line(self, raw):
        if not raw.strip():
            return
        text = raw.decode("utf-8", errors="replace")
        if self.backend == "claude" and _text_delta(text):
            return  # A partial-message delta: the finished message follows as one event.
        try:
            event = loads(text)
        except ValueError:
            return
        if not isinstance(event, dict):
            return
        self.events += 1
        before = sum(self.steps[key] for key in ("messages", "commands", "searches", "edits"))
        held = self.chars["message"] + self.chars["command"] + self.chars["returned"]
        try:
            self.usage.feed(event)
            if self.backend == "claude":
                self.claude(event)
            else:
                self.codex(event)
        except ODD_SHAPE:
            pass
        after = sum(self.steps[key] for key in ("messages", "commands", "searches", "edits"))
        if after > before:
            # The request behind these steps sent what the session held before them.
            self.requests += after - before
            self.resent += (after - before) * held

    def codex(self, event):
        if event.get("type") != "item.completed" or not isinstance(event.get("item"), dict):
            return
        item = event["item"]
        identifier = item.get("id")
        if isinstance(identifier, str):
            if identifier in self.done:
                return
            self.done.add(identifier)
        kind = item.get("type")
        if kind == "agent_message":
            self.steps["messages"] += 1
            self.chars["message"] += len(str(item.get("text") or ""))
        elif kind == "reasoning":
            self.steps["reasoning"] += 1
            self.chars["reasoning"] += len(str(item.get("text") or ""))
        elif kind == "command_execution":
            self.steps["commands"] += 1
            self.chars["command"] += len(bare_command(item.get("command")))
            self.chars["returned"] += len(str(item.get("aggregated_output") or ""))
        elif kind in ("web_search", "web_search_call"):
            self.steps["searches"] += 1
            results = item.get("results")
            if results:
                self.chars["returned"] += len(json.dumps(results, ensure_ascii=False))
        elif kind == "file_change":
            self.steps["edits"] += 1

    def claude(self, event):
        kind = event.get("type")
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content")
        if kind == "assistant":
            for block in content if isinstance(content, list) else []:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    self.steps["messages"] += 1
                    self.chars["message"] += len(str(block.get("text") or ""))
                elif block.get("type") == "thinking":
                    self.steps["reasoning"] += 1
                    self.chars["reasoning"] += len(str(block.get("thinking") or ""))
                elif block.get("type") in ("tool_use", "server_tool_use"):
                    name = str(block.get("name") or "")
                    self.chars["command"] += len(json.dumps(block.get("input"), ensure_ascii=False))
                    if name in ("WebSearch", "web_search", "WebFetch"):
                        self.steps["searches"] += 1
                    elif name in ("Write", "Edit", "MultiEdit", "NotebookEdit"):
                        self.steps["edits"] += 1
                    else:
                        self.steps["commands"] += 1
        elif kind == "user":
            for block in content if isinstance(content, list) else []:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    self.chars["returned"] += len(_flatten(block.get("content")))

    def estimate(self, prompt_bytes=0):
        """What the stream says so far: a lower bound in tokens, the counts behind it and, for
        Claude Code, the usage its requests have reported (also a lower bound).

        Input: every model step resent the prompt and the session so far, so the input is the sum
        over the steps of (prompt + what the session held then), at CHARS_PER_TOKEN characters a
        token (most of it is read from the cache). Until the CLI has printed anything, nothing is
        known to have been sent: the input is 0 and `prompt_tokens` says how big the prompt is."""
        per = CHARS_PER_TOKEN
        prompt = number(prompt_bytes)
        requests = max(self.requests, 1) if self.events else 0
        tokens = {
            "input": int((requests * prompt + self.resent) / per) if self.events else 0,
            "output": int((self.chars["message"] + self.chars["command"]) / per),
            "reasoning": int(self.chars["reasoning"] / per),
        }
        reported = None
        if self.usage.found():
            reported = figures(tally(self.usage.records(), self.backend))
            # The requests' own counts are better than characters wherever they are higher.
            tokens["input"] = max(tokens["input"], reported["input"])
            tokens["reasoning"] = max(tokens["reasoning"], reported["reasoning"])
            tokens["output"] = max(tokens["output"], reported["output"] - reported["reasoning"])
        tokens["total"] = tokens["input"] + tokens["output"] + tokens["reasoning"]
        steps = dict(self.steps)
        steps["model_steps"] = (
            steps["messages"] + steps["commands"] + steps["searches"] + steps["edits"]
        )
        return {
            "tokens": tokens,
            "chars": dict(self.chars),
            "steps": steps,
            "reported": reported,
            "at_least": True,
            # A goal session's usage.updated: the server's own running total up to its last
            # finished request, not an estimate.
            "exact": bool(self.usage.live),
            # The CLI has printed nothing yet: its prompt is not known to be sent (a startup stall
            # looks like this too).
            "silent": not self.events,
            "prompt_tokens": int(prompt / per),
        }


SHELL_WRAPPER = re.compile(r"^\s*(?:/[^\s'\"]*/)?(?:ba|z|da|k)?sh\s+-l?c\s+")


def bare_command(command):
    """The command a model wrote, without the shell Codex runs it in: `/bin/zsh -lc "..."` (or bash,
    sh, -c) around it, with that quoting removed. A list is joined with spaces."""
    if isinstance(command, list):
        command = " ".join(str(part) for part in command)
    text = str(command or "")
    match = SHELL_WRAPPER.match(text)
    if not match:
        return text
    rest = text[match.end() :].strip()
    if len(rest) >= 2 and rest[0] == rest[-1] and rest[0] in "'\"":
        rest = rest[1:-1]
        rest = rest.replace('\\"', '"') if text[match.end()] == '"' else rest.replace("'\\''", "'")
    return rest


def live_estimate(path, backend, prompt_bytes=0):
    """The live estimate of a call in flight from its event stream (see LiveReader), with the size
    of the stream and when it last grew; None when the stream cannot be read. A call whose CLI has
    printed nothing yet is `silent`: its prompt (`prompt_tokens`) is not counted, as it is not known
    to have been sent (the page says so instead of showing 0, and warns of a startup stall)."""
    path = str(path)
    backend = "claude" if backend == "claude" else "codex"
    try:
        info = os.stat(path)
    except OSError:
        found = LiveReader(backend, None).estimate(prompt_bytes)
        return dict(found, bytes=0, last_event=None)
    with _usage_lock:
        reader = _live.pop(path, None)
        if (
            reader is None
            or reader.backend != backend
            or reader.inode != info.st_ino
            or info.st_size < reader.offset
        ):
            reader = LiveReader(backend, info.st_ino)
        if reader.seen != (info.st_size, info.st_mtime_ns):
            try:
                reader.read(path)
            except OSError:
                return None
            reader.seen = (info.st_size, info.st_mtime_ns)
        _live[path] = reader
        while len(_live) > 500:
            _live.pop(next(iter(_live)))
        found = reader.estimate(prompt_bytes)
    return dict(found, bytes=info.st_size, last_event=info.st_mtime)


def stream_usage(path, backend, restored=None):
    """{records, final, found} of an event stream (see StreamUsage), or None if it is unreadable.
    `restored`: what a resumed session had before the call (StreamUsage.records)."""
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
        return reader.totals(restored)


def restored_of(folder):
    """What a resumed session had before the call in `folder`, as runtime.usage_of reads it: its
    own request.json's session.restored (a failed-NN attempt has none), or None."""
    request = read_object(os.path.join(str(folder), "request.json"))
    session = request.get("session") if isinstance(request.get("session"), dict) else {}
    restored = session.get("restored")
    return restored if isinstance(restored, dict) and restored else None


def _from_stream(fields, backend):
    """Fill a row's figures from its event stream, as runtime.usage_of does for a call that ended
    before usage.json was written: a Claude Code result counts every model (claude_totals), and a
    resumed session's running totals lose what it had before (request.json session.restored).
    They are partial; without the session's own totals in the stream they are also a lower bound.
    Nothing is filled when the stream says nothing."""
    path = str(fields.get("path") or "")
    found = stream_usage(os.path.join(path, "stdout.jsonl"), backend, restored_of(path))
    if not found or not found["found"]:
        return
    totals = tally(found["records"], backend)
    turns, searches = _turns(found["records"], backend)
    fields.update(
        usage=figures(totals),
        usage_partial=True,
        usage_lower_bound=not found["final"],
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


# ---------------------------------------------------------------------------- a call's session
# A call is one invocation of a CLI. Every pause (a Pause, a usage limit, an outage, a crash) keeps
# the session of a call that was running (Claude Code's session, Codex's thread), and Continue
# resumes it in the next call folder (request.json: session {id, resume, kept, resumed_from}); a
# new session starts only when the old one is gone. call_session reads what a call's own records
# say of its session; link_sessions links the calls of one session.
# runtime.MISSING_SESSION: the CLIs' words when they have no session to resume.
MISSING_SESSION = (
    "No conversation found with session ID",
    "No saved session found",
    "no rollout found",
    "thread not found",
)
# runtime.USAGE_LIMIT_PATTERNS and NOT_A_USAGE_LIMIT: the CLIs' words when the account's usage
# limit is reached. A bare "limit reached" is not one ("Context limit reached").
USAGE_LIMIT = tuple(
    re.compile(pattern, re.IGNORECASE)
    for pattern in (
        r"usage[ _-]limit",
        r"\b(?:hit|reached) your (?!context\b)(?:[\w'-]+ ){0,3}(?:limit|budget)\b",
        r"\b(?:weekly|5-hour|five[ -]hour|7-day|seven[ -]day) (?:usage |rate )?limit\b",
        r"\bout of (?:extra )?usage\b",
        r"\bout of credits\b",
    )
)
NOT_A_USAGE_LIMIT = (
    re.compile(r"not (?:your|a) usage[ _-]limit", re.IGNORECASE),
    re.compile(r"context(?: window)? limit", re.IGNORECASE),
)
ERROR_LINE = re.compile(r"^\s*(?:\[?\d{4}-\d\d-\d\dT\S+\]?\s+)?error\b", re.IGNORECASE)  # runtime's
PATH_WORD = re.compile(r"\S*[/\\]\S*")
# Besides a resumed_from with resume false, what a session record may name the call a new session
# replaced because its session could not be resumed.
REPLACED_KEYS = ("replaces", "lost")
UUID7 = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-", re.IGNORECASE)


def short_id(session_id):
    """A session id in eight characters, as the pages name a session: the start of a Claude Code
    session id (a random UUID), the end of a Codex thread id (a UUID whose start is the time it
    began, the same for the threads of one minute). '' without an id."""
    text = as_text(session_id)
    if len(text) <= 12:
        return text
    return text[-8:] if UUID7.match(text) else text[:8]


def stream_session(path):
    """The session id a CLI printed first in its event stream: Claude Code's init event
    (session_id), Codex's thread.started (thread_id); None when its first 64 KB name none."""
    try:
        with open(path, "rb") as stream:
            head = stream.read(65536).decode("utf-8", errors="replace")
    except OSError:
        return None
    for line in head.splitlines():
        if '"session_id"' not in line and '"thread_id"' not in line:
            continue
        try:
            event = loads(line)
        except ValueError:
            continue  # The cut last line of the head.
        if not isinstance(event, dict):
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            found = event.get("session_id")
        elif event.get("type") == "thread.started":
            found = event.get("thread_id")
        else:
            continue
        return found if isinstance(found, str) and found else None
    return None


def call_session(request, goal, stream_id, own=True):
    """What a call's own records say of its CLI session (link_sessions links the calls by it):

    id        request.json's session id, else a goal session's thread, else the session its stream
              names first (stream_id; a failed attempt has only its stream: its request.json is the
              call's that holds it, `own` False)
    kept      whether the CLI keeps the session, so that it can be resumed (request.json
              session.kept; a goal session's thread is kept); None when nothing says
    resume    whether the call resumed an earlier call's session (request.json session.resume, a
              goal's goal.json "resumed"); None when nothing says
    from      the call it names as resumed (session.resumed_from, request.json's resumed_from,
              goal.json's), as recorded
    replaces  the call a new session names as the one whose session could not be resumed
              (REPLACED_KEYS), as recorded
    stated    whether the session record has the key "replaces" (the runner's records since
              2026-10-09 always say, also None): then no lost session is guessed (_new_sessions)
    missing   None here; _call_fields sets the CLI's words when a resume found no such session"""
    request = request if isinstance(request, dict) and own else {}
    goal = goal if isinstance(goal, dict) else {}
    record = request.get("session") if isinstance(request.get("session"), dict) else {}
    replaces = next((record[key] for key in REPLACED_KEYS if record.get(key)), None)
    if isinstance(replaces, dict):
        replaces = replaces.get("call") or replaces.get("id")
    thread = goal.get("thread_id") or goal.get("threadId")
    recorded = (record.get("resumed_from"), request.get("resumed_from"), goal.get("resumed_from"),
                goal.get("resumedFrom"))  # fmt: skip
    return {
        "id": _some_text(record.get("id"), thread, stream_id),
        "kept": True if goal else _flag(record.get("kept")),
        "resume": _flag(goal.get("resumed")) if goal else _flag(record.get("resume")),
        "from": _some_text(*recorded),
        "replaces": _some_text(replaces),
        "stated": "replaces" in record,
        "missing": None,
    }


def _some_text(*values):
    """The first of the values that is a text with something in it, else None."""
    return next((value for value in values if isinstance(value, str) and value), None)


def _flag(value):
    """A recorded true or false, None for anything else."""
    return value if isinstance(value, bool) else None


def _usage_limit_words(text):
    """runtime.limit_words: the text (up to 300 characters) when it says the usage limit is
    reached, else None."""
    if not isinstance(text, str):
        return None
    plain = text
    for pattern in NOT_A_USAGE_LIMIT:
        plain = pattern.sub(" ", plain)
    return text.strip()[:300] if any(pattern.search(plain) for pattern in USAGE_LIMIT) else None


def _error_texts(event):
    """runtime.error_words: the CLI's own error texts in one event, never the model's text."""
    kind, texts = event.get("type"), []
    if kind in ("error", "turn.failed"):
        nested = event.get("error")
        texts.append(event.get("message"))
        texts.append(nested.get("message") if isinstance(nested, dict) else nested)
    elif kind == "result" and event.get("is_error"):
        texts.append(event.get("result"))
    elif kind == "assistant" and event.get("error") and not event.get("parent_tool_use_id"):
        message = event.get("message") if isinstance(event.get("message"), dict) else {}
        content = message.get("content") if isinstance(message.get("content"), list) else []
        texts.append(str(event.get("error")))
        texts += [block.get("text") for block in content if isinstance(block, dict)]
    return [text for text in texts if isinstance(text, str)]


def _stderr_errors(directory):
    """The error lines of a call's stderr.txt (its end), without the paths they name."""
    text = tail_text(os.path.join(str(directory), "stderr.txt"), 65536)
    return [PATH_WORD.sub(" ", line) for line in text.splitlines() if ERROR_LINE.match(line)]


def limit_stop(directory, limit=FILE_LIMIT):
    """The CLI's own words when the account's usage limit stopped a call (runtime.usage_limit), else
    None: an error the CLI reported at the end of its stream (a result with is_error, its own
    message's API error, a Codex error or turn.failed event) that says the limit is reached, or a
    Claude Code rate_limit_event that rejected the request; else an error line of stderr.txt. The
    run pauses on it, and Continue resumes the session once the limit is reset."""
    said = rejected = None
    for line in tail_text(os.path.join(str(directory), "stdout.jsonl"), limit).splitlines():
        if not re.search(r"limit|usage|credits", line, re.IGNORECASE):
            continue
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        info = event.get("rate_limit_info") if event.get("type") == "rate_limit_event" else None
        if isinstance(info, dict) and info.get("status") == "rejected":
            window = as_text(info.get("rateLimitType")).replace("_", "-") or "usage"
            rejected = f"{window} limit reached"
        for text in _error_texts(event):
            said = _usage_limit_words(text) or said
    if said or rejected:
        return said or rejected
    found = (_usage_limit_words(line) for line in _stderr_errors(directory))
    return next((words for words in found if words), None)


def missing_session(directory, limit=FILE_LIMIT):
    """runtime.session_missing: the CLI's words when a call that was to resume a session found none
    (MISSING_SESSION), read from its stderr.txt and the error events at the end of its stream; else
    None."""
    lines = tail_text(os.path.join(str(directory), "stderr.txt"), 65536).splitlines()
    for line in tail_text(os.path.join(str(directory), "stdout.jsonl"), limit).splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict):
            lines += _error_texts(event)
    for line in lines:
        if any(words.lower() in line.lower() for words in MISSING_SESSION):
            return line.strip()[:300]
    return None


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
        "id": "",  # run:<path below the records folder> or research:<path below the sessions>
        "kind": "",  # ask (a session of an ask step) or base_model (an llm() call of a harness)
        "model_name": "",  # the models entry that made the call: proposer, judge, base_model, ...
        "step": "",  # the workflow step: proposal, evaluation.solver, evaluation.judge, find_papers
        "sub": "",  # where it is in its step: call-002, solver-001/call-003, judge-001/call-001
        "records": "",  # run, research, or the name of another run
        "run_id": None,
        "round": None,
        "iteration": None,  # the round again, for readers of the first version's rows
        "problem": "",
        "attempt": None,  # the harness run (solver-N) of a base model call, else the call's number
        "call": None,  # the number of the call folder (call-N)
        "student": None,  # 1, 2, ...: which of the workflow's base models made a base model call
        "goal": False,  # A goal session (llm(goal=True)): one Codex thread, many turns.
        "thread_id": None,  # Its Codex thread (goal.json).
        "resumed_from": None,  # The call whose session or goal thread this one continues (its id).
        # Its CLI session (Claude Code's session, Codex's thread): what its records say (call_session),
        # and once link_sessions has linked the calls of one session, which of them this one is.
        "session": None,
        "stopped_by": None,  # The CLI's words when the account's usage limit stopped it (limit_stop).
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
        # fresh_input, cached_input, cache_write, output (visible), reasoning, total, weighted.
        "tokens": None,
        # What one token of each kind counts against one fresh input token (the price_* ratios).
        "weights": None,
        "weights_source": "",  # call, workflow or default
        "live": None,  # A call in flight: the estimate from its event stream (live_estimate).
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


# What a call's warnings.json may list that is no finding: the turns of each result (for comparison),
# Codex reconnecting by itself (it went on), and tools the CLI refused itself (the model was told and
# went on: it is not a tool that ran outside the allowed set).
QUIET_FINDINGS = ("result_events", "retries", "refused_tools")


def _reconnect(item):
    """Whether an entry of warnings.json's "errors" is Codex reconnecting by itself."""
    text = item.get("message") if isinstance(item, dict) else item
    return isinstance(text, str) and text.startswith("Reconnecting")


def _warning_count(value):
    """How many findings a call's warnings.json lists: one for each item of a list (a denied action,
    a killed task, a sub-agent error ...) and one for each note (ultracode unavailable, an empty final
    message, web searches past the budget ...). Not counted: QUIET_FINDINGS, empty lists, and errors
    that only say Codex reconnected. A refusal of Claude Code's permissions is counted once however
    many of its records name it (permission_denials and permission_events, by tool_use_id)."""
    if not isinstance(value, dict):
        return 0
    count = 0
    refusals, unnamed = set(), 0
    for key, item in value.items():
        if key in QUIET_FINDINGS:
            continue
        if key in ("permission_denials", "permission_events"):
            for entry in item if isinstance(item, list) else []:
                named = entry.get("tool_use_id") if isinstance(entry, dict) else None
                if named:
                    refusals.add(named)
                else:
                    unnamed += 1
        elif key == "errors" and isinstance(item, list):
            count += sum(1 for entry in item if not _reconnect(entry))
        elif isinstance(item, list):
            count += len(item)
        else:
            count += int(bool(item))
    return count + len(refusals) + unnamed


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


def tail_text(path, limit=FILE_LIMIT):
    """The last `limit` bytes of a file as text ('' when it is missing): the end of an event stream
    (its first line may be cut)."""
    try:
        with open(path, "rb") as stream:
            stream.seek(max(0, os.path.getsize(path) - limit))
            return stream.read(limit).decode("utf-8", errors="replace")
    except OSError:
        return ""


def refusal(directory, limit=FILE_LIMIT):
    """runtime.client_rejection: the provider's own words when it refused a failed call's request
    outright (an unsupported model, an invalid request), None otherwise. As runtime.final_error,
    only the error that ended the call counts: the last Claude Code result with is_error (its
    api_error_status, else the status in its text), or the last Codex turn.failed or error event
    (whose message may be the JSON body) that is not a "Reconnecting..." notice, Codex trying again
    by itself. Read from the last `limit` bytes of the stream: how the call ended."""
    found = None
    for line in tail_text(os.path.join(str(directory), "stdout.jsonl"), limit).splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "result" and event.get("is_error"):
            status, words = event.get("api_error_status"), str(event.get("result") or "")
            if not isinstance(status, int):
                status = stream_status(words)
            found = (status, words[:300] or f"HTTP {status}")
        elif kind in ("error", "turn.failed"):
            nested = event.get("error")
            message = event.get("message") or (
                nested.get("message") if isinstance(nested, dict) else ""
            )
            if not isinstance(message, str) or not message or message.startswith("Reconnecting"):
                continue
            try:
                detail = json.loads(message)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                detail = message
            found = (stream_status(message), str(detail)[:300])
    return found[1] if found and found[0] in CLIENT_ERRORS else None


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
    """A failed base model call (call-<number>) that runtime tried again is "retried": a later call
    of the episode is its retry (`later`, see retried_later), and once the episode has ended its
    warnings must also say so. A warning alone is not enough: a search stopped while runtime waited
    to retry leaves the warning but no retry. The newest failed call of an episode that has not
    ended gets retry_pending unless runtime gives up on it at once: runtime may be waiting to try
    it again, which only the caller can tell (a search still writes the records folder). A failed
    attempt of a request that later succeeded is a normal part of an episode, not its failure."""
    if record.get("status") != "error" or record.get("unreadable"):
        return record
    if over:
        return dict(record, status="retried") if number in warned and later else record
    if final_failure(record):
        return record
    return dict(record, status="retried") if later else dict(record, retry_pending=True)


def _who(request, settings):
    """(kind, model name) of a call. request.json names them: "kind" (ask, or base_model for an
    llm() call of a harness) and "model_name" (the models entry). A record of the first version
    only has its "role": proposer, judge, or "student" (a base model, named by its model)."""
    kind, name, role = (as_text(request.get(key)) for key in ("kind", "model_name", "role"))
    if not kind:
        kind = "base_model" if role == "student" else "ask" if role in ("proposer", "judge") else ""
    if not name:
        name = (as_text(settings.get("model")) or "base model") if role == "student" else role
    return kind, name


def described_by(folder):
    """The folder whose prompt.txt and request.json describe a call: its own. But runtime moves only
    the CLI's own records of a failed attempt into call-NNN/failed-NN/ and tries the same request
    again in call-NNN/: such an attempt is described by the call that holds it."""
    folder = str(folder)
    if FAILED.fullmatch(os.path.basename(folder)) and not _has(folder, "request.json"):
        return os.path.dirname(folder)
    return folder


def _call_fields(key, files, abandoned):
    """The fields of one call folder that only its own files decide; cached while they are unchanged."""
    _closed(key)
    base = described_by(key)
    has_request = base != key or files["request.json"]
    request = read_json(os.path.join(base, "request.json")) if has_request else None
    unreadable = bool(files["request.json"]) and not isinstance(request, dict)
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
    goal = read_object(os.path.join(key, "goal.json")) if files["goal.json"] else {}
    asked = request.get("goal")
    is_goal = bool(goal) or (isinstance(asked, dict) and asked.get("mode") is True)
    # Only a failed call can have been refused; its event stream is read once (the row is cached).
    refused = refusal(key) if files["error.json"] and files["stdout.jsonl"] else None
    message = _message(error)
    if refused and message is not None:
        message += f" (the provider refused the request: {refused})"
    prompt = stat(os.path.join(base, "prompt.txt"))
    stream = files["stdout.jsonl"]
    started = (stat(os.path.join(key, "launch.json")) or prompt or (0, None))[1]
    named = stream_session(os.path.join(key, "stdout.jsonl")) if stream and stream[1] else None
    session = call_session(request, goal, named, own=base == key)
    # A call the account's usage limit stopped paused the run: it was stopped, not failed. The
    # runner says so in its error.json (an Interruption of kind usage_limit, with the CLI's words);
    # for the record of an older runner the CLI's own stream tells.
    if isinstance(error, dict) and error.get("type") == "Interruption" and error.get("kind") == "usage_limit":
        limited = as_text(error.get("detail")) or limit_stop(key) or "usage limit reached"
    else:
        limited = limit_stop(key) if files["error.json"] and not stopped(error) else None
    if session["resume"] and files["error.json"]:
        session["missing"] = missing_session(key)

    # runtime.execute writes process.json as soon as the CLI exits, and the files that say how the
    # call went (usage.json, then response.txt or error.json) only after it has read the whole
    # event stream. Until one of the last two exists the call is still being finished, not failed.
    # A Codex process of a codex-cli-v1 harness (cli-inputs/) has neither when its turn failed:
    # its observer's observer.json, written last, says it has ended, and its exit code how.
    cli_ended = bool(files["process.json"] and files["observer.json"]) and os.path.isdir(
        os.path.join(key, "cli-inputs"))
    if cli_ended and not (files["error.json"] or files["response.txt"]):
        status = "ok" if isinstance(process, dict) and process.get("returncode") == 0 else "error"
    elif not files["process.json"] or not (files["error.json"] or files["response.txt"]):
        status = "running"
    elif stopped(error) or limited:
        status = "interrupted"
    elif files["error.json"]:
        status = "error"
    else:
        status = "ok"

    access = request.get("access") if isinstance(request.get("access"), dict) else {}
    if backend == "claude":
        tools = request.get("tools") if isinstance(request.get("tools"), list) else []
        # The shell and WebFetch of an ask session may have network (access.network); a base
        # model's never does.
        sandbox, network = "claude", access.get("network") is True
        has_tools = any(tool != "WebSearch" for tool in tools)
        web = "live" if "WebSearch" in tools else as_text(settings.get("web_search")) or "disabled"
    else:
        sandbox = as_text(access.get("profile")) or as_text(access.get("sandbox"))
        network = access.get("network") if isinstance(access.get("network"), bool) else None
        shell = overrides.get("features.shell_tool")
        has_tools = shell if isinstance(shell, bool) else bool(request.get("proposer"))
        web = as_text(overrides.get("web_search")) or as_text(settings.get("web_search"))
    offered = {key_: settings[key_] for key_ in PRICE_KEYS if key_ in settings}
    kind, model_name = _who(request, settings)
    step = as_text(request.get("step"))  # A path (rounds/02/proposal) is told by the folder.
    fields = _fields(
        kind=kind,
        model_name=model_name,
        step="" if "/" in step else step,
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
        goal=is_goal,
        thread_id=as_text(goal.get("thread_id") or goal.get("threadId")) or None,
        resumed_from=session["from"],  # As recorded; link_sessions settles it.
        session=session,
        stopped_by=limited,
        _offered=offered,  # The price_* settings request.json carries (base model calls).
    )
    stored = read_json(os.path.join(key, "usage.json")) if files["usage.json"] else None
    if isinstance(stored, list) and stored:
        totals = tally(stored, backend)
        turns, searches = _turns(stored, backend)
        fields.update(
            usage=figures(totals),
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
    in flight but was cut short (run.py itself was killed). The fields are cached as the files
    alone decide them, so that every reader of a folder (the ledger, chain) shares them."""
    key = str(directory)
    mark = signature(key, CALL_FILES)
    with _lock:
        cached = _final.get(key)
    if cached is None or cached[0] != mark:
        cached = (mark, _call_fields(key, dict(zip(CALL_FILES, mark)), False))
        with _lock:
            _final[key] = cached
    record = {name: value for name, value in cached[1].items() if name[0] != "_"}
    if abandoned:
        record = interrupted(record)
    record.update(context, id=identifier)
    _weigh(record, books or {}, cached[1].get("_offered"))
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
        if "weights" in record:
            _tokens(record)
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
    """The numbered folders runtime and the steps create (solver-002, call-003, judge-001, and the
    first version's proposal-001 and attempt-2), oldest first. Anything else with the same prefix,
    such as a copy made in a file manager, is not a call."""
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
        for key in [k for k in _live if k.startswith(prefix) and os.path.dirname(k) not in seen]:
            del _live[key]


def _slots(solver, seen):
    """{model: 1, 2, ...}: which of the episode's base models each model is, from its launch.json."""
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


# ---------------------------------------------------------------------------- scanning the records
# The folders a scan goes into: the names the runner gives (ids are URL-quoted: no spaces, no dots).
# A copy made in a file manager ("solver-001 copy", "x.bak") would count its tokens twice. Not
# entered either: working folders, tools of a harness copy, work set aside.
ENTERED = re.compile(r"[A-Za-z0-9_%~\-]+")
SKIPPED = re.compile(r"work|workspace|sandbox|__pycache__|node_modules|site-packages|set-aside-\d+")


def natural(text):
    """A sort key that puts call-2 before call-10."""
    return [int(piece) if piece.isdigit() else piece for piece in re.split("([0-9]+)", text)]


def _has(folder, *names, every=False):
    """Whether the folder holds one of the files (all of them with every=True)."""
    found = (os.path.isfile(os.path.join(folder, name)) for name in names)
    return all(found) if every else any(found)


def _made(folder):
    """Whether a call folder holds a whole call: request.json with prompt.txt (a call the runner
    made from a prompt) or with cli-inputs/ (a Codex process a codex-cli-v1 harness started, whose
    input the runner keeps in cli-inputs/ and which has no prompt.txt)."""
    return _has(folder, "request.json") and (
        _has(folder, "prompt.txt") or os.path.isdir(os.path.join(folder, "cli-inputs")))


_SETTLED = {}  # folder -> (its marker's (inode, size, mtime_ns), the call folders below it)


def _marker(folder):
    """The marker of a finished step or item whose folder this is: <folder>.json, which the engine
    writes once all its work is done, or for a folder under the run's private/ the marker of the
    same folder outside it; None while it is not finished."""
    for candidate in (folder + ".json",
                      folder.replace(os.sep + "private" + os.sep, os.sep, 1) + ".json"):
        try:
            info = os.stat(candidate)
            return info.st_ino, info.st_size, info.st_mtime_ns
        except OSError:
            continue
    return None


def _call_folders(root, depth=7, settled=True):
    """The call folders below `root`: the folders named like a call that hold a whole call (_made)
    (or that may not be opened, so that nobody knows: _closed says so). Below a call
    only its failed-NN folders are looked at, and a failed attempt counts once it holds the CLI's
    stream (described_by); working folders are not entered. Below a finished step or item
    (_marker) nothing changes any more: its call folders are listed once and then remembered
    (settled), as listing thousands of folders again on every page load is slow on a network
    file system."""
    found, todo = [], [(str(root), 0, False)]
    while todo:
        folder, level, inside = todo.pop()
        name = os.path.basename(folder)
        call = bool(CALL_NAME.fullmatch(name)) and (
            _made(folder)
            or (inside and FAILED.fullmatch(name) and _has(folder, "stdout.jsonl"))
            or not os.access(folder, os.R_OK | os.X_OK)
        )
        if call:
            found.append(folder)
        elif settled and level and level < depth and (mark := _marker(folder)):
            kept = _SETTLED.get(folder)
            if not kept or kept[0] != mark:
                kept = (mark, _call_folders(folder, depth - level, settled=False))
                _SETTLED[folder] = kept
            found.extend(kept[1])
            continue
        for child in _directories(folder) if level < depth else ():
            if ENTERED.fullmatch(child) and not SKIPPED.fullmatch(child):
                if not call or FAILED.fullmatch(child):
                    todo.append((os.path.join(folder, child), level + 1, call))
    return found


def _step_name(folder):
    """A step's name from its folder's: a second visit in a round is <step>-2, a try <id>-NNN."""
    return re.sub(r"-[0-9]+$", "", folder)


def _number_at_end(name):
    """The number a folder's name ends with (call-003: 3), or None."""
    found = re.search(r"[0-9]+$", name)
    return int(found.group()) if found else None


def _path_labels(parts):
    """What the folders from a step's folder down to a call say about it. A step that runs for each
    item of a for_each keeps its calls in <step>/<item>/<id>-NNN/<call>: its name is then <step>.<id>
    (evaluation.judge) and the item's folder (problem_<encoded id>) names the problem."""
    failed = parts[-1] if parts and FAILED.fullmatch(parts[-1]) else ""
    inside = parts[:-1] if failed else parts
    inner = len(inside) == 4
    labels = {
        "step": _step_name(inside[0]) if len(inside) > 1 else "",
        "problem": "",
        "sub": "/".join(inside[2:] if inner else (inside[1:] or inside)),
        "call": None,
        "tried": None,
    }
    if inner:
        labels["step"] += "." + _step_name(inside[2])
        labels["problem"] = unquote(inside[1].partition("_")[2] or inside[1])
        labels["tried"] = _number_at_end(inside[2])
    labels["call"] = _number_at_end(inside[-1]) if inside else None
    if failed:
        labels["sub"] += "/" + failed
    return labels


def is_judge(record):
    """Whether a call is a judge's: made for the models entry or the step named judge."""
    step = str(record.get("step") or "").split(".")[-1]
    return record.get("model_name") == "judge" or step == "judge"


def role_of(call):
    """Who a call is for, as the page groups calls: "base_model" for the llm() calls of a harness
    (records of the first version call them "student"), else the models entry that made it."""
    kind = call.get("kind")
    if kind in ("base_model", "student"):
        return "base_model"
    return call.get("model_name") or ("" if kind == "ask" else kind) or ""


def _student_of(row, book, slots):
    """Which of the workflow's base models (1, 2, ...) made a base model call: the one whose models
    entry is the call's model_name, else the one at the place of its model in the harness run's
    launch.json (slots), else the one that runs its model."""
    for entry in (book or {}).values():
        if entry.get("slot") == row.get("model_name"):
            return entry["student"]
    return slots.get(row.get("model")) or ((book or {}).get(row.get("model")) or {}).get("student")


def _resumed_id(raw, identifier, folder):
    """The id of the call that a request's resumed_from names. runtime records a path from the
    records folder (a research session's: from the session), or a folder next to this call's
    (call-001, or call-001/failed-01 for a retry that resumed the session its failed attempt began).
    The text as recorded when no such folder is there."""
    prefix, _, relative = identifier.partition(":")
    folder = str(folder)
    parts = raw.split("/")
    if os.path.isabs(raw) or ".." in parts or not folder.replace(os.sep, "/").endswith(relative):
        return raw
    root = folder[: len(folder) - len(relative)]
    session = relative.split("/")[0] if prefix == "research" else ""
    for start in (root, os.path.join(root, session), os.path.dirname(folder)):
        target = os.path.join(start, *parts)
        if os.path.isdir(target):
            return prefix + ":" + os.path.relpath(target, root).replace(os.sep, "/")
    return raw


def _judged(calls, seen):
    """The ledger columns of one review's judge calls (`calls`, oldest first; not the failed
    attempts): the verdict of the review on the call that gave the answer (the conclusion, see
    _judge_record), and a note on each answer the review could not use.

    The call that gave the answer is the newest one: once result.json is there, no call follows.
    runtime counts the attempts of the step's calls since it last began (a Continue begins at 1
    again), so result.json's `attempts` and the attempt of each failure are matched to the calls
    by how far that count is from link_sessions's for the newest call."""

    def read(path):
        return _steady(os.path.dirname(path), os.path.basename(path), seen)

    newest = calls[-1]
    review = _judge_record(newest, newest["path"], read)
    failures = review["failed_attempts"]
    if read(os.path.join(review["folder"], "result.json")):
        newest["verdict"] = review["category"]
        counted = review["attempts"]
    else:  # Every attempt failed (error.json): the newest call is the last failure's.
        counted = whole(failures[-1].get("attempt")) if failures else None
    shift = (_attempt_of(newest) or 0) - counted if counted is not None else 0
    last = {_attempt_of(row): row for row in calls}  # the newest call of each attempt
    noted = set()
    for item in failures:
        number = whole(item.get("attempt"))
        row = last.get(number + shift) if number is not None else None
        if row is None or row.get("status") != "ok" or id(row) in noted:
            continue
        noted.add(id(row))
        why = str(item.get("error"))[:300]
        row["note"] = (
            f"The judge could not use this answer ({why}), so it asked again."
            if number + shift < 2
            else f"The judge could not use this answer either ({why})."
        )


def _rows(folders, base, prefix, books, seen, describe):
    """The rows of some call folders. A folder's path below `base`, in parts, goes to describe(),
    which gives the parts below the round or the session, and what all rows of the scan share."""
    book = (books or {}).get(None)
    rows, newest, tries = [], {}, {}

    def later(parent, name):
        """Whether a folder next to `name` has the same name with a higher number."""
        stem = name.rstrip("0123456789")
        if (parent, stem) not in newest:
            numbers = [int(other[len(stem) :]) for other in _attempts(parent, stem)]
            newest[(parent, stem)] = max(numbers, default=0)
        return newest[(parent, stem)] > int(name[len(stem) :] or 0)

    for folder in folders:
        seen.add(folder)
        failed = bool(FAILED.fullmatch(os.path.basename(folder)))
        call = os.path.dirname(folder) if failed else folder
        place = os.path.dirname(call)  # the folder of its step, or of its try (solver-001)
        relative = os.path.relpath(folder, base).replace(os.sep, "/")
        parts, context = describe(relative.split("/"))
        labels = _path_labels(parts)
        context.update(sub=labels["sub"], call=labels["call"], problem=labels["problem"])
        if labels["step"]:
            context["step"] = labels["step"]
        # Has what made the call ended, so that a call without an end of its own was cut short?
        episode = _has(place, "launch.json")  # a harness run: its calls run side by side
        if failed:
            over = True
        elif episode:
            over = (
                _has(place, "result.json")
                or _steady(place, "state.json", seen).get("status") == "paused"
                or later(os.path.dirname(place), os.path.basename(place))
            )
        else:
            over = (
                _has(place, "result.json", "error.json")
                or os.path.isfile(place + ".json")  # the marker of a step that finished
                or later(os.path.dirname(place), os.path.basename(place))
                or later(place, os.path.basename(call))
            )
        row = _guarded(folder, prefix + relative, context, over, books)
        row["kind"] = row["kind"] or ("base_model" if episode else "ask")  # The folders tell.
        row["attempt"] = labels["call"]
        if row["kind"] == "base_model":
            row["attempt"] = labels["tried"] or labels["call"]
            row["student"] = _student_of(row, book, _slots(place, seen))
        if episode and not failed:
            if place not in tries:
                result = _steady(place, "result.json", seen) if over else {}
                told = result.get("warnings") if isinstance(result.get("warnings"), list) else []
                warned = {
                    int(match.group(1))
                    for text in told
                    if isinstance(text, str)
                    for match in [RETRIED.search(text)]
                    if match
                }
                # The waits before a retry name the calls they wait for: these say so too, and
                # they are kept across a pause, which an older runner's warnings were not.
                waits = result.get("waits") if isinstance(result.get("waits"), list) else []
                for wait in waits:
                    named = wait.get("calls") if isinstance(wait, dict) else None
                    for name in named if isinstance(named, list) else []:
                        match = re.fullmatch(r"call-([0-9]+)", str(name))
                        if match:
                            warned.add(int(match.group(1)))
                tries[place] = (_attempts(place, "call-"), warned)
            calls, warned = tries[place]
            number = labels["call"] or 0
            retried = row.get("status") == "error" and retried_later(place, calls, number)
            row = retries(row, number, retried, warned, over)
        if row.get("resumed_from"):
            row["resumed_from"] = _resumed_id(row["resumed_from"], prefix + relative, folder)
        facts = row.get("session")
        if isinstance(facts, dict):  # The calls its records name, by their ids (in a copy).
            named = {key: _resumed_id(facts[key], prefix + relative, folder)
                     for key in ("from", "replaces") if facts.get(key)}  # fmt: skip
            row["session"] = dict(facts, **named)
        rows.append(row)
    return rows


def _reviews(rows, seen):
    """The ledger columns of the judge calls (_judged), review by review, once link_sessions has
    said which attempt each call works on: a call that resumed a session goes on with the attempt
    of the call before it."""
    reviews = {}
    for row in rows:
        if is_judge(row) and not _is_attempt(row):
            reviews.setdefault(os.path.dirname(str(row["path"])), []).append(row)
    for calls in reviews.values():
        calls.sort(key=lambda row: (row.get("call") or 0, _start_key(row)))
        _judged(calls, seen)


def _attempt_of(row):
    """Which attempt of its step a call works on: link_sessions's count, else its call's number."""
    linked = row.get("session") if isinstance(row.get("session"), dict) else {}
    return linked.get("attempt") or row.get("call")


def scan_run(records, books=None, label="run"):
    """Every call of one search's records folder, as ledger rows, in the order of their paths.

    A call is a folder named call-NNN below <records>/rounds/ or <records>/private/rounds/ that holds
    prompt.txt and request.json: a session of an ask step, a base model's llm() call, a judge's call;
    and a retried session's failed attempt, call-NNN/failed-NN/, which holds the CLI's own files
    (and, if runtime keeps them there, the same two: see described_by). A copy made by hand
    ("call-001 copy", "solver-001 copy") is not listed. Row id: "run:" + its path below
    `records`, e.g. run:rounds/02/proposal/call-001. The labels come from request.json (kind,
    model_name), the step from the folders (proposal, evaluation.solver, evaluation.judge) and the
    round from rounds/NN; `records` is `label`, run_id the "id" of <records>/run.json, "student" the
    place of a base model among the workflow's base models (books[None], else launch.json), and
    resumed_from the id of the call whose session this one continues. A judge call carries the
    verdict of its review when it gave the answer. Records of the first version (request.json with
    "role", judge attempt-K folders) are listed too. `books` is price_books(): the token weights.

    "running" means no end is recorded yet. When the folders show that what made the call has ended
    (its harness run, its review or its step has a result, a later call replaced it), the row says
    "interrupted". Nothing in the folders tells that run.py itself was killed, so the LAST call of an
    unfinished step is "running" until the caller settles it: the server asks whether a run.py works
    in the records folder (now.json says running and its .lock is held) and, if none does, passes
    every row that is still "running" through interrupted(row); while one does, a row with
    retry_pending is "retrying" and a running row gets last_activity() and live_estimate(). It needs
    of a row: id, status, retry_pending, path, backend, stream_bytes, prompt_bytes, usage, started,
    ended and seconds."""
    if not records:
        return []
    records, seen = str(records), set()
    run_id = _steady(records, "run.json", seen).get("id")
    run_id = run_id if isinstance(run_id, str) else None

    def describe(parts):
        parts = parts[1:] if parts[0] == "private" else parts  # the judge's records
        number = parts[1] if len(parts) > 2 and parts[0] == "rounds" and parts[1].isdigit() else None
        round_ = int(number) if number else None
        shared = {"records": label, "run_id": run_id, "round": round_, "iteration": round_}
        return (parts[2:] if number else parts), shared

    folders = []
    for top in (("rounds",), ("private", "rounds")):
        folders += _call_folders(os.path.join(records, *top))
    rows = link_sessions(_rows(sorted(folders, key=natural), records, "run:", books, seen, describe))
    _resumed_retries(rows)
    _reviews(rows, seen)
    _prune(records, seen)
    return rows


def _resumed_retries(rows):
    """A failed base model call whose session a later call resumed (or that a later call replaced
    with a new session) was tried again: "retried". retried_later does not see such a retry, whose
    prompt is the workflow file's continue text and not the call's own."""
    continued = set()
    where = {row.get("id"): row for row in rows}
    for row in rows:
        linked = row.get("session") if isinstance(row.get("session"), dict) else {}
        if linked.get("resumed") and linked.get("resumed_from"):
            continued.add(linked["resumed_from"])
        if isinstance(linked.get("new_after"), dict):
            # The new session goes on with the request of every call of the session it replaced
            # (a resume that found that session gone failed too).
            replaced = where.get(linked["new_after"].get("call")) or {}
            continued.update((replaced.get("session") or {}).get("calls") or [])
            continued.add(linked["new_after"].get("call"))
    for row in rows:
        failed = row.get("status") == "error" and not row.get("unreadable")
        if failed and row.get("kind") == "base_model" and row.get("id") in continued:
            row.update(status="retried", retry_pending=False)


def scan_research(base, books=None):
    """The calls of the research sessions in <base>/<stamp>/ (those with a now.json: their calls are
    <stamp>/find_papers/call-NNN) and of the sessions of the first version (a request.json beside
    call-001: listed, never changed), as ledger rows. Row id: "research:" + the path below `base`,
    records "research", model_name "researcher". A resumed session's later call has resumed_from:
    the id of the call whose session it continues. The server settles "running" rows as for
    scan_run (a session works while the run.py that holds its <stamp>/.lock does)."""
    if not base:
        return []
    base, seen, folders = str(base), set(), []
    for name in _directories(base):
        if _has(os.path.join(base, name), "now.json", "request.json"):
            folders += _call_folders(os.path.join(base, name), 4)

    def describe(parts):
        shared = {"records": "research", "run_id": None, "round": None, "iteration": None}
        if not _has(os.path.join(base, parts[0]), "now.json"):
            shared.update(kind="ask", model_name="researcher")  # the first version's say "proposer"
        return parts[1:], shared

    rows = _rows(sorted(folders, key=natural), base, "research:", books, seen, describe)
    _prune(base, seen)
    return link_sessions(rows)


# ---------------------------------------------------------------------------- one session's calls
# What link_sessions adds to a call's session record (call_session gives the rest).
LINKED = ("short", "resumed", "resumed_from", "number", "of", "first", "calls", "before", "seconds",
          "total", "new_after", "attempt")  # fmt: skip
# The statuses of a call that stopped before it answered: its session goes on in a later call.
CUT = ("interrupted", "running")


def _spent(row):
    """The seconds one call ran: its process record, else from its start to its end; None while
    nothing says (a call in flight)."""
    seconds = measure(row.get("seconds"))
    if seconds is not None:
        return float(seconds)
    started, ended = measure(row.get("started")), measure(row.get("ended"))
    return max(0.0, ended - started) if started is not None and ended is not None else None


def _is_attempt(row):
    """Whether a row is a failed attempt of a call that runtime tried again (call-NNN/failed-NN)."""
    return bool(FAILED.fullmatch(os.path.basename(str(row.get("path") or ""))))


def link_sessions(rows):
    """Link the calls of one CLI session (Claude Code's session, Codex's thread) and say, for each
    call, which of them it is: row["session"] (see LINKED) and row["resumed_from"] are set, in
    place; the rows are returned. Called again on the same rows (once the server has settled the
    calls that are no longer running), it gives the same links with the new figures.

    Calls are of one session when a call's records say that it resumed one (call_session: resume,
    or a resumed_from in a record that says nothing else): it joins the call its resumed_from names,
    else the newest earlier call with its session id. A failed attempt (call-NNN/failed-NN) and the
    call that holds it are of one session when they have the same id: the retry resumed it. Two
    calls with the same id are never linked on that alone (a record says so).

    The calls of a session are in the order they started. For each: number of `of`, first, calls
    (ids), resumed and resumed_from (the call before it in its session; for the first one what its
    records name), before (the seconds of the calls before it: what a clock counts on from),
    seconds (with its own; None while it runs) and total (of every call of the session so far).

    new_after {call, why} is set on a call that began a new session because the session of `call`
    could not be resumed: a new session's record names it (REPLACED_KEYS, or resumed_from with
    resume false); or, in older records that do not say (no "replaces" key) among the calls of an
    ask step's folder, the call before it was cut off (interrupted, or never ended) or found its
    session gone (missing). why: "not kept" (the CLI
    did not keep that session), "missing" (the CLI no longer had it), else None. attempt (an ask
    step's calls only): which answer a call works on; a call after one cut off before it answered
    goes on with that attempt (it resumed that session, or that call had begun none), and a new
    session after a lost one is attempt 1 again,
    as runtime counts them."""
    facts = []
    for row in rows:
        own = row.get("session") if isinstance(row.get("session"), dict) else {}
        facts.append({key: value for key, value in own.items() if key not in LINKED})
    where = {row.get("id"): position for position, row in enumerate(rows)}
    order = sorted(range(len(rows)), key=lambda position: _start_key(rows[position]))
    parent = list(range(len(rows)))

    def find(position):
        while parent[position] != position:
            parent[position] = parent[parent[position]]
            position = parent[position]
        return position

    def join(first, second):
        first, second = find(first), find(second)
        if first != second:
            parent[max(first, second)] = min(first, second)

    def resumed(position):
        # A failed attempt's own copy of its request says so too (an attempt without one says nothing).
        recorded = facts[position].get("resume")
        return recorded if isinstance(recorded, bool) else bool(facts[position].get("from"))

    newest = {}  # (records, session id) -> the newest call so far with it
    for position in order:
        key = (rows[position].get("records"), facts[position].get("id"))
        if resumed(position):
            # The call its records name; a record that names none: the newest call with its id.
            named = facts[position].get("from")
            target = where.get(named) if named else newest.get(key) if key[1] else None
            if target is not None and target != position:
                join(position, target)
        if key[1]:
            newest[key] = position
    for position, row in enumerate(rows):
        holder = where.get(str(row.get("id") or "").rsplit("/", 1)[0]) if _is_attempt(row) else None
        own_id = facts[position].get("id")
        # An attempt without its own request (older records): the retry resumed it when they have the
        # same id, unless the retry's record says it did not (the attempt never began the session).
        bare = described_by(row.get("path") or "") != str(row.get("path") or "")
        if holder is not None and bare and own_id and own_id == facts[holder].get("id") \
                and facts[holder].get("resume") is not False:
            join(position, holder)

    sessions = {}
    for position in order:
        sessions.setdefault(find(position), []).append(position)
    for members in sessions.values():
        # A later call resumed the session, so an earlier call that has no end of its own was cut off
        # (run.py was killed, or the machine stopped): its time ends with its stream.
        for member in members[:-1]:
            if rows[member].get("status") == "running":
                rows[member].update(interrupted(rows[member]))
        ids = [facts[member]["id"] for member in members if facts[member].get("id")]
        spent = [_spent(rows[member]) for member in members]
        total = round(sum(value for value in spent if value is not None), 3)
        before = 0.0
        for number, member in enumerate(members):
            own_id = facts[member].get("id") or (ids[0] if ids else None)
            # The first call of a session that says it resumed one: its records name which.
            alone = resumed(member) and not number
            linked = dict(
                facts[member],
                id=own_id,
                short=short_id(own_id),
                resumed=bool(number) or alone,
                resumed_from=rows[members[number - 1]].get("id") if number
                else facts[member].get("from") if alone else None,
                number=number + 1,
                of=len(members),
                first=rows[members[0]].get("id"),
                calls=[rows[other].get("id") for other in members],
                before=round(before, 3),
                seconds=round(before + spent[number], 3) if spent[number] is not None else None,
                total=total,
                new_after=None,
                attempt=None,
            )
            before += spent[number] or 0.0
            rows[member]["session"] = linked
            # The call it continues, as its records name it (also a new session's, which took the
            # place of that call's lost session), else the call before it in its session.
            rows[member]["resumed_from"] = facts[member].get("from") or linked["resumed_from"]
    _new_sessions(rows, facts, where)
    return rows


def _new_sessions(rows, facts, where):
    """link_sessions's new_after and attempt, from the calls of each folder of calls in order."""
    places = {}
    for position, row in enumerate(rows):
        if not _is_attempt(row):
            places.setdefault(os.path.dirname(str(row.get("path") or "")), []).append(position)
    for members in places.values():
        members.sort(key=lambda position: (rows[position].get("call") or 0, _start_key(rows[position])))
        attempt, previous = 0, None
        for position in members:
            row, linked, own = rows[position], rows[position]["session"], facts[position]
            asked = row.get("kind") != "base_model"
            cut = previous is not None and previous.get("status") in CUT
            # A resume of the call before it found no such session (the CLI said so).
            tried = bool(previous is not None and (previous.get("session") or {}).get("missing"))
            if not linked["resumed"]:
                replaced = own.get("replaces")
                if not replaced and own.get("from") and own.get("resume") is False:
                    replaced = own["from"]
                # Older records (session {id, resume, kept}) do not say: a lost session is guessed
                # from the call before. The runner's newer records say (replaces, also None).
                if not replaced and asked and (cut or tried) and not own.get("stated"):
                    replaced = previous.get("id")
                if replaced:
                    lost = facts[where[replaced]] if replaced in where else {}
                    # Gone: a resume of that session found none (a call of it, or the call just
                    # before this one), or a goal session's thread was gone (goal.json: not resumed).
                    calls = (rows[where[replaced]].get("session") or {}).get("calls") if lost else None
                    found = any(facts[where[call]].get("missing") for call in calls or () if call in where)
                    gone = found or (asked and tried) or (row.get("goal") and lost.get("id"))
                    why = "missing" if gone else "not kept" if lost.get("kept") is False else None
                    linked["new_after"] = {"call": replaced, "why": why}
            if asked:
                # A call after one cut off before it answered goes on with its attempt: it resumed
                # that session, or began one because that call had none yet.
                if linked["new_after"]:
                    attempt = 1
                elif not cut:
                    attempt += 1
                linked["attempt"] = max(attempt, 1)
            previous = row


def _start_key(row):
    """Calls in the order they started (those that do not say when, last), then by their ids."""
    started = measure(row.get("started"))
    return (started is None, started or 0, natural(str(row.get("id") or "")))


def chain(folder, prefix="", settle=False):
    """The calls of one folder (an ask step's or a review's, a harness run's, a research session's
    step: call-NNN and the first version's attempt-K, with their failed-NN), oldest first, as
    ledger rows (id: `prefix` + the call's name and, for a failed attempt, its own) with their
    sessions linked (link_sessions). settle: no run.py works there any more, so a call that has no
    end of its own was cut short (interrupted). The Overview's clock, the research card and the
    evaluation's calls read it."""
    folder, rows = str(folder), []
    names = _attempts(folder, "call-") + _attempts(folder, "attempt-")
    kind = "base_model" if _has(folder, "launch.json") else "ask"
    for name in names:
        path = os.path.join(folder, name)
        context = {"call": _number_at_end(name), "sub": name, "records": prefix.partition(":")[0]}
        inner = [os.path.join(path, other) for other in _attempts(path, "failed-")]
        for place in [path] + [other for other in inner if _has(other, "stdout.jsonl")]:
            if place == path and not _made(path):
                continue  # A folder still being made.
            label = os.path.relpath(place, folder).replace(os.sep, "/")
            row = _guarded(place, prefix + label, dict(context, sub=label), False, None)
            row["kind"] = row["kind"] or kind
            facts = row.get("session")
            if isinstance(facts, dict):
                named = {key: _sibling(facts[key], prefix, folder)
                         for key in ("from", "replaces") if facts.get(key)}  # fmt: skip
                row["session"] = dict(facts, **named)
            rows.append(interrupted(row) if settle else row)
    return link_sessions(rows)


def session_clock(folder, prefix="", settle=False):
    """The newest call of a folder (chain) as a clock of its step reads it: {id, call, status,
    started, ended, seconds, stopped_by, session}; the time of its session's earlier calls is
    session.before, so a clock of a resumed session counts on from there. None without a call."""
    rows = [row for row in chain(folder, prefix, settle) if not _is_attempt(row)]
    if not rows:
        return None
    newest = max(rows, key=lambda row: (row.get("call") or 0, _start_key(row)))
    found = {key: newest.get(key) for key in ("id", "status", "started", "ended", "seconds",
                                              "stopped_by", "session")}  # fmt: skip
    return dict(found, call=call_name(newest.get("id")))


def _sibling(raw, prefix, folder):
    """The id of the call of `folder` a recorded resumed_from names (a path from the records folder
    or the session, or a folder next to the call: its last part, or its last two for a failed
    attempt), else the text as recorded."""
    parts = [part for part in str(raw).split("/") if part]
    tail = parts[-2:] if len(parts) > 1 and FAILED.fullmatch(parts[-1]) else parts[-1:]
    name = "/".join(tail)
    return prefix + name if tail and os.path.isdir(os.path.join(folder, *tail)) else raw


# ---------------------------------------------------------------------------- token totals
USAGE_COUNTS = ("calls", "running", "failed", "interrupted", "unreported", "partial", "lower_bound")
ESTIMATE_KEYS = ("input", "output", "reasoning", "total")


def usage_entry():
    """One total: call counts, the exact tokens of the calls that have figures (TOKEN_KEYS, plus all
    input), the seconds of the calls, and apart from those the live estimate of the calls in flight
    (a lower bound: never added to the exact figures)."""
    entry = {name: 0 for name in USAGE_COUNTS}
    entry.update(empty_tokens(), input=0, seconds=0.0)
    entry["in_flight"] = dict({key: 0 for key in ESTIMATE_KEYS}, calls=0, reported=0)
    return entry


def add_usage(entry, call):
    """Add one call to a total. `unreported`: the call is over and nothing recorded its usage;
    `partial`: its figures were read from its event stream; `lower_bound`: they are at most a lower
    bound. The true totals are higher whenever either of the first and the last is not 0. A call in
    flight adds its live estimate to `in_flight` only."""
    status = call.get("status")
    usage = call.get("usage") if isinstance(call.get("usage"), dict) else None
    entry["calls"] += 1
    entry["running"] += int(status == "running")
    entry["failed"] += int(status == "error")
    entry["interrupted"] += int(status == "interrupted")
    entry["unreported"] += int(status != "running" and usage is None)
    entry["partial"] += int(usage is not None and bool(call.get("usage_partial")))
    entry["lower_bound"] += int(usage is not None and bool(call.get("usage_lower_bound")))
    if usage is not None:
        add_tokens(entry, call.get("tokens") or breakdown(usage, call.get("weights")))
        entry["input"] += number(usage.get("input"))
    entry["seconds"] += number(call.get("seconds"))
    live = call.get("live")
    if status == "running" and isinstance(live, dict):
        flight = entry["in_flight"]
        flight["calls"] += 1
        flight["reported"] += int(bool(live.get("reported")))
        for key in ESTIMATE_KEYS:
            flight[key] += number((live.get("tokens") or {}).get(key))


def usage_totals(calls):
    """Totals of some calls: overall, by role (role_of: proposer, base_model, judge, researcher ...),
    by model, by harness ("round N": what that round's proposal wrote and its evaluation ran), by
    problem and by evaluation (evaluation_of: the cells of a round)."""
    total, roles, models, harnesses, problems, evaluations = usage_entry(), {}, {}, {}, {}, {}
    for call in calls:
        role = role_of(call) or "other"
        model = call.get("model") or "(model unknown)"
        add_usage(total, call)
        add_usage(roles.setdefault(role, usage_entry()), call)
        entry = models.setdefault(
            model, dict(usage_entry(), backend=call.get("backend") or "", student=None, roles={})
        )
        add_usage(entry, call)
        entry["roles"][role] = entry["roles"].get(role, 0) + 1
        if call.get("student") and role == "base_model":
            entry["student"] = call["student"]
        round_ = call.get("round") or call.get("iteration")
        if round_:
            add_usage(harnesses.setdefault(f"round {round_}", usage_entry()), call)
        if call.get("problem"):
            add_usage(problems.setdefault(call["problem"], usage_entry()), call)
        place = evaluation_of(call)
        if place:
            add_usage(evaluations.setdefault(place, usage_entry()), call)
    return {
        "total": total,
        "roles": roles,
        "models": models,
        "harnesses": harnesses,
        "problems": problems,
        "evaluations": evaluations,
    }


def evaluation_of(call):
    """"rounds/01/evaluation/problem_x": the evaluation (a round's cell of one problem) that a call
    of a run belongs to, the first four parts of its path: the judge's calls, below private/, are
    in the same cell as the harness run's."""
    identifier = str(call.get("id") or "")
    if not call.get("problem") or not identifier.startswith("run:"):
        return None
    parts = identifier[len("run:") :].split("/")
    parts = parts[1:] if parts[0] == "private" else parts
    return "/".join(parts[:4]) if len(parts) > 4 else None


# ---------------------------------------------------------------------------- export
EXPORT_COLUMNS = (
    "started",
    "ended",
    "seconds",
    "kind",
    "model_name",
    "step",
    "sub",
    "records",
    "run_id",
    "round",
    "problem",
    "attempt",
    "call",
    "base_model",  # which of the workflow's base models (the row's "student" index)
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
    "fresh_input",
    "cached_input",
    "cache_write",
    "output",
    "reasoning",
    "total",
    "weighted",
    "usage_partial",
    "usage_lower_bound",
    "weight_cached_input",
    "weight_cache_write",
    "weight_output",
    "weights_source",
    "live_total_at_least",
    "live_model_steps",
    "live_note",
    "turns",
    "web_searches",
    "warnings",
    "sandbox",
    "network",
    "prompt_bytes",
    "response_bytes",
    "session_id",  # its CLI session (Claude Code's session, Codex's thread)
    "resumed_from",  # the call it continues
    "path",
    "id",
)


def export_row(call):
    """One call as a flat row of the export: where it belongs, its tokens by kind (output is the
    visible output; reasoning apart), its weighted tokens and the weights applied (what one token
    of each kind counts against one fresh input token)."""
    usage = call.get("usage") if isinstance(call.get("usage"), dict) else None
    tokens = call.get("tokens") if isinstance(call.get("tokens"), dict) else None
    if tokens is None and usage is not None:
        tokens = breakdown(usage, call.get("weights"))
    weights = call.get("weights") if isinstance(call.get("weights"), dict) else {}
    row = {key: call.get(key) for key in EXPORT_COLUMNS}
    row["base_model"] = call.get("student")
    session = call.get("session") if isinstance(call.get("session"), dict) else {}
    row["session_id"] = session.get("id")
    row.update({key: (tokens or {}).get(key) for key in TOKEN_KEYS})
    row.update(
        input=usage.get("input") if usage else None,
        usage_partial=bool(call.get("usage_partial")),
        usage_lower_bound=bool(call.get("usage_lower_bound")),
    )
    for name in ("cached_input", "cache_write", "output"):
        row["weight_" + name] = weights.get(name)
    # A call in flight has no figures yet: its live estimate (a lower bound) instead.
    live = call.get("live") if call.get("status") == "running" else None
    row.update(live_total_at_least=None, live_model_steps=None, live_note=None)
    if isinstance(live, dict):
        row["live_total_at_least"] = (live.get("tokens") or {}).get("total")
        row["live_model_steps"] = (live.get("steps") or {}).get("model_steps")
        row["live_note"] = (
            "in flight: the CLI has printed nothing yet"
            if live.get("silent")
            else "in flight: a lower bound estimated from its event stream"
        )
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
    sandbox mode when the OS sandbox was off. A Claude Code call records its tools, the folders it
    may use (read-only and writable), the ones its permission rules hide and its network."""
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
    if backend_of(request) == "claude":
        return _claude_access(request, found)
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


def private_request(folder, request):
    """The whole request.json of a call in a folder a model may read (rounds/): the runner leaves
    the folders its session may not read out of that one and keeps the whole record under the
    run's private/ instead (runtime.write_request; hidden_record: its path below the records
    folder, whose rest the call folder's own path ends in). None when it names none or is gone."""
    pointer = request.get("hidden_record") if isinstance(request, dict) else None
    if not isinstance(pointer, str):
        return None
    parts = pointer.split("/")
    if len(parts) < 3 or parts[0] != "private" or parts[-1] != "request.json" or ".." in parts:
        return None
    below = parts[1:-1]
    path = os.path.abspath(str(folder))
    for _ in range(2):  # the call folder, or the folder of a failed attempt in it
        pieces = path.split(os.sep)
        if pieces[-len(below):] == below:
            found = read_json(os.path.join(os.sep.join(pieces[:-len(below)]) or os.sep, *parts))
            return found if isinstance(found, dict) else None
        path = os.path.dirname(path)
    return None


def _claude_access(request, found):
    """access_of for a Claude Code call, an ask session or a base model's: file tools in its working
    folder and the folders added to it, a Bash sandbox, the hidden folders, and the network the
    session was given (request.json "access"; a record of the first version has none)."""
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
    writes = "Write" in files or "Edit" in files
    found.update(
        mode="claude",
        workspace_access="write" if writes else "read" if files else "",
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
        if files
        else "Claude Code without file tools: it can neither read nor write files."
    ]
    lines.append(
        "Shell (Bash) in Claude Code's own sandbox: it may not read the hidden folders or "
        "write the read-only ones."
        if "Bash" in tools
        else "No shell."
    )
    lines.append(
        "Network: "
        + ("on, for the shell and the WebFetch tool" if network else "off for the shell and WebFetch")
        + ("; the hosted web search runs on the provider's side." if "WebSearch" in tools else ".")
    )
    if request.get("ultracode"):
        lines.append(
            "Ultracode: it may start sub-agents (Agent and Workflow tools); their tool calls appear "
            "in the timeline marked sub-agent."
        )
    found["summary"] = lines
    return found


def _settings(request, record):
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
        "kind": as_text(record.get("kind")),
        "model_name": as_text(record.get("model_name")),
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
    """The harness run a base model call belongs to: how it ended and what it was given."""
    if role_of(record) != "base_model":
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
        "tokens": evaluation_tokens(result, solver_weights(solver), current_book())[0],
        "sandbox": as_text(result.get("sandbox") or launch.get("sandbox")),
        "warnings": [str(item) for item in result.get("warnings") or [] if isinstance(item, str)],
        "limits": launch.get("limits") if isinstance(launch.get("limits"), dict) else {},
        "configured_effort": configured.get(record.get("model"), ""),
    }


def _verdict_of(review, read):
    """The verdict.json of the problem a review (judge-NNN) is of, and its path: in the item's
    folder, which for a private review is its own folder without private/. ({}, None) when the
    problem has none yet."""
    item = os.path.dirname(review)
    parts = item.split(os.sep)
    places = [item]
    for index in range(len(parts) - 2, -1, -1):
        if parts[index] == "private" and parts[index + 1] == "rounds":
            places.append(os.sep.join(parts[:index] + parts[index + 1 :]))
            break
    for place in places:
        path = os.path.join(place, "verdict.json")
        if os.path.isfile(path):
            return read(path), path
    return {}, None


def _judge_record(record, path, read=read_object):
    """The review a judge call belongs to: what it concluded, or why it failed. `read` reads a JSON
    file as an object ({} when it is missing).

    The conclusion (category, score, verdict, edits, bugs) of a review of a run's records is the
    problem's verdict.json, the judge's answer after the workflow's rules; its result.json holds the
    answer as the judge gave it (`answer`), which can say pass where the rules made a reject. A
    result.json that has a category (the first version's, and an imported round's) is the
    conclusion itself. A problem without verdict.json has no conclusion yet."""
    if not is_judge(record):
        return None
    folder = os.path.dirname(path)
    if FAILED.fullmatch(os.path.basename(path)):
        folder = os.path.dirname(folder)
    result = read(os.path.join(folder, "result.json"))
    failure = read(os.path.join(folder, "error.json"))
    found = {"folder": folder, "category": "", "score": None, "verdict": "", "edits": "", "bugs": "",
             "attempts": None, "failed_attempts": [], "error": None, "verdict_file": None,
             "answer": None}  # fmt: skip
    if result:
        conclusion = result
        if "category" not in result:
            found["answer"] = result
            conclusion, found["verdict_file"] = _verdict_of(folder, read)
        found.update(
            category=as_text(conclusion.get("category")),
            score=measure(conclusion.get("score")),  # a fraction for a proof judged on points
            verdict=as_text(conclusion.get("verdict")),
            edits=as_text(conclusion.get("edits")),
            bugs=as_text(conclusion.get("bugs")),
            attempts=whole(result.get("attempts")),
        )
    failed = (result or failure).get("failed_attempts")
    found["failed_attempts"] = [item for item in failed or [] if isinstance(item, dict)]
    if failure:
        found["error"] = _message(failure)
    return found


def _limit_words(episode):
    """The limit an episode was stopped at, in words: "token limit (50,000 weighted tokens)" or
    "time limit (3,600 s of active time)", from the figures runtime recorded in its result.json."""
    value = episode.get("limit_value")
    number = value if isinstance(value, (int, float)) and not isinstance(value, bool) else None
    if episode.get("limit") == "tokens":
        return "token limit" + (f" ({number:,.0f} weighted tokens)" if number else "")
    return "time limit" + (f" ({number:,.0f} s of active time)" if number else "")


def call_name(identifier):
    """A call as the pages name it: the last part of its id (call-002), with the call that holds it
    for a failed attempt (call-002/failed-01)."""
    parts = str(identifier or "").split("/")
    return "/".join(parts[-2:] if len(parts) > 1 and FAILED.fullmatch(parts[-1]) else parts[-1:])


def _goes_on(record):
    """What became of the session of a call that a pause stopped, in a sentence: a later call
    resumed it; else Continue resumes it (the CLI kept it), or begins a new session (it was not
    kept)."""
    linked = record.get("session") if isinstance(record.get("session"), dict) else {}
    calls = linked.get("calls") if isinstance(linked.get("calls"), list) else []
    number = linked.get("number") if isinstance(linked.get("number"), int) else 0
    its = "Its thread" if record.get("goal") else "Its session"
    if 0 < number < len(calls):
        return f"{its} was kept: {call_name(calls[number])} resumed it."
    if linked.get("kept") is False:
        return f"{its} was not kept, so it cannot be resumed: Continue begins a new session."
    if linked.get("kept") is True:
        return f"{its} was kept: Continue resumes it in a new call."
    return "Everything was saved: Continue goes on from there."


def _cut_short(record, path):
    """In plain words, why a call has no result of its own and where its figures come from."""
    error = read_json(os.path.join(path, "error.json"))
    episode = read_json(os.path.join(os.path.dirname(path), "result.json"))
    episode = episode if role_of(record) == "base_model" and isinstance(episode, dict) else {}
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
    elif record.get("stopped_by"):
        reason = (
            f"The account's usage limit stopped this call ({record['stopped_by']}), and the run "
            "paused. " + _goes_on(record)
        )
    elif isinstance(error, dict) and error.get("type") in ("Interruption", "RunInterrupted"):
        detail = as_text(error.get("error"))
        reason = (
            "The run was paused while this call was in flight"
            + (f" ({detail})" if detail else "")
            + ". "
            + _goes_on(record)
        )
    elif isinstance(error, dict) and error.get("type") == "KeyboardInterrupt":
        reason = "The search was stopped (Stop or Ctrl-C) while this call was in flight."
    elif episode.get("status") == "timeout":
        reason = (
            "The harness run that made this call reached its whole-problem time limit, and "
            "runtime stopped the calls still in flight."
        )
    elif episode.get("status") == "limit":
        reason = (
            f"The harness run that made this call reached its whole-problem {_limit_words(episode)}"
            ", and runtime stopped the calls still in flight. Nothing this call returned is used: "
            "the problem is LIMIT_EXCEEDED, or, when the workflow judges a file the run left "
            "(run_harness draft), LIMIT_PASS, LIMIT_PASS_WITH_FIX or LIMIT_REJECT."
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
    if not record.get("usage_partial"):
        # A call that was paused wrote its usage.json (a goal session does): nothing is missing.
        return reason + " The tokens it used until then are counted."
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
    """What a reader must know about how this call went or what its folder holds."""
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
    if FAILED.fullmatch(os.path.basename(path)):
        notes.append(
            "A failed attempt: runtime kept its records here and tried the call again, in the "
            "folder of the call that holds this one."
            + (" The prompt and request shown are that call's." if described_by(path) != path else "")
        )
    if (
        record.get("status") == "interrupted"
        or record.get("usage_partial")
        or (record.get("status") == "error" and record.get("usage") is None)
        or record.get("status") in ("retried", "retrying")
    ):
        notes.append(_cut_short(record, path))
    return notes


def _about(record):
    """The explanations of what a call's record shows and does not show. They hold for every call of
    the kind, so the page keeps them apart (collapsed) from the notes about how this call went."""
    about = []
    # What a pause does to a call that was running, the same for every kind of call.
    kept = (
        " A pause (Pause, a usage limit, an outage) keeps the session of a call that was running, "
        "with its working folder: Continue resumes that session in the next call. Only a session "
        "the CLI no longer has is replaced by a new one, with a warning."
    )
    if record.get("kind") == "base_model":
        about.append(
            "A base model call is one llm() call of a harness: one session of the base model it "
            "named, in the harness run's working folder. The harness only chooses which base model "
            "answers (and whether as a goal session); every call runs with that model's settings "
            "from the workflow file." + kept
        )
    elif record.get("kind") == "ask":
        about.append(
            "An ask call is one session of the model named in the step (its entry under models in "
            "the workflow file), run with the step's settings: its tools, folders and network. "
            "Where the step has a schema, an answer that cannot be used is asked for again in a "
            "new call of the same step." + kept
        )
    if record.get("goal"):
        about.append(
            "This call ran as a Codex goal, through `codex app-server`: one thread in which Codex "
            "itself keeps starting turns until the model marks the goal complete. The response is "
            "the final message of that turn. Its tokens are what its thread (and its sub-agents' "
            "threads) spent. While it runs they are the running totals the server reports "
            "(usage.updated events). Those reports can lag, so after the session each "
            "sub-agent's count comes from Codex's session files where those hold more; "
            "the live figures can be lower until the call ends. "
            "The Timeline lists its turns, the goal's status changes and its compactions."
        )
    if not record.get("fake"):
        about.append(
            "The prompt below is the exact text piped to the CLI. The CLI wraps it with its own system prompt, "
            "tool definitions and environment context before sending; those are not written to disk and are not "
            "shown, but they are included in the token counts."
        )
        if record.get("tools"):
            about.append(
                "This call had tools. Everything a tool returned (file contents, command output) was sent back "
                "to the provider as part of the conversation: see the entries marked 'returned to the model' in the Timeline."
            )
        if record.get("web") == "live":
            about.append(
                "Hosted web search was enabled: search queries were issued through the provider."
                + (
                    ""
                    if record.get("backend") == "claude"
                    else " The Codex CLI records each query; what a search returned is in the event "
                    "stream only with newer Codex versions."
                )
            )
    return about


def _turn_inputs(path, traced):
    """Every turn's whole input, in order, from turns.jsonl: [{turn, at, trigger, source, text}].
    `turn` is the number the stream's Turns list gives the turn (turns Codex began on its own are
    in it too), else the input's place in this list; the event stream keeps only 600 characters."""
    numbers = {item.get("id"): item.get("number") for item in traced.get("turns") or []}
    found = []
    for line in read_text(os.path.join(path, "turns.jsonl"))[0].splitlines():
        try:
            item = loads(line)
        except ValueError:
            continue
        if isinstance(item, dict):
            found.append(
                {
                    "turn": numbers.get(item.get("turn_id")) or len(found) + 1,
                    "at": measure(item.get("at")),
                    "trigger": as_text(item.get("trigger")),
                    "source": as_text(item.get("source")),
                    "text": as_text(item.get("text")),
                }
            )
    return found


def _goal_detail(record, path, parsed):
    """A goal session's own record: goal.json (thread id, objective, the goal's statuses and turns
    with their times, compactions, resumed_from: read as far as it has the expected shape, and
    shown as written), what its event stream says (turns, status changes, compactions, the
    server's running token total) and the whole input of every turn (turns.jsonl)."""
    if not record.get("goal"):
        return None
    saved = read_object(os.path.join(path, "goal.json"))
    traced = (parsed or {}).get("goal") or {}
    kept = {item.get("id"): item for item in saved.get("turns") or [] if isinstance(item, dict)}
    turns = [
        dict(turn, **{key: kept.get(turn["id"], {}).get(key) for key in ("status", "at", "ended")})
        for turn in traced.get("turns") or []
    ]
    statuses = traced.get("statuses") or []
    times = [item.get("at") for item in saved.get("statuses") or [] if isinstance(item, dict)]
    if len(times) == len(statuses):  # The same changes, with the time of each.
        statuses = [dict(change, at=measure(at)) for change, at in zip(statuses, times)]
    return {
        "thread_id": record.get("thread_id") or traced.get("thread_id"),
        "objective": clip(as_text(saved.get("objective")), 4000),
        "status": as_text(saved.get("status")) or (statuses[-1]["status"] if statuses else None),
        "statuses": statuses,
        "turns": turns,
        "turn_inputs": _turn_inputs(path, traced),
        "compactions": traced.get("compactions") or whole(saved.get("compactions")) or 0,
        "usage": traced.get("usage"),
        "usage_updates": traced.get("usage_updates") or 0,
        "resumed_from": record.get("resumed_from"),
        "rollout": as_text(saved.get("rollout")) or None,
        "seconds": measure(saved.get("seconds")),
        "recorded": saved or None,
    }


def _detail(record, path):
    base = described_by(path)
    prompt, truncated, size = read_text(os.path.join(base, "prompt.txt"))
    response, response_truncated, _ = read_text(os.path.join(path, "response.txt"))
    stderr, _, stderr_size = read_text(os.path.join(path, "stderr.txt"))
    reasoning, reasoning_truncated, _ = read_text(os.path.join(path, "reasoning.md"), 1_000_000)
    request = read_json(os.path.join(base, "request.json"))
    launch = read_json(os.path.join(path, "launch.json"))
    parsed = parse_stream(os.path.join(path, "stdout.jsonl"), record.get("backend"))
    plain = request if isinstance(request, dict) else {}
    if plain.get("resumed_from") and record.get("resumed_from"):
        request = dict(request, resumed_from=record["resumed_from"])  # The id, which the page opens.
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
        "settings": _settings(plain, record),
        # The folders the session could not read: from the private copy where the call's folder
        # is one a model reads (runtime.write_request).
        "access": access_of(private_request(base, plain) or plain,
                            launch if isinstance(launch, dict) else {}),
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
        "goal": _goal_detail(record, path, parsed),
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
    detail = {
        "record": record,
        "files": files,
        "notes": _notes(record, path),
        "about": _about(record),
    }
    # What every detail carries, so that a folder that cannot be read still opens and exports.
    detail.update(
        prompt="",
        prompt_truncated=False,
        prompt_bytes=0,
        prompt_sha256=None,
        response="",
        response_truncated=False,
        request=None,
        settings=_settings({}, record),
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
        goal=None,
        stream=None,
    )
    try:
        detail.update(_detail(record, path))
    except Exception as error:  # noqa: BLE001 -- a damaged folder still opens, with what could be read.
        detail["notes"].append(
            f"The files of this call could not be read in full ({type(error).__name__}: {error})."
        )
    # A Codex call with sub-agents: its tokens per agent (None for any other call).
    detail["agents"] = agents_of(detail.get("usage_raw"), record)
    # What the runner found still running when the call ended (leftovers.json), None without it.
    import scan  # noqa: PLC0415 -- scan imports this module: imported here, once both are loaded.

    detail["leftovers"] = scan.leftovers(path) if path else None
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
        for key in [k for k in _live if prefix is None or k.startswith(str(prefix))]:
            del _live[key]
