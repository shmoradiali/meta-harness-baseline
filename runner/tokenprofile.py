#!/usr/bin/env python3
"""Token profiles: where the weighted tokens of a harness run (a solver-NNN/ folder) went, request
by request, and the round table of many runs. Python 3.11, standard library only.

The runner calls it at the end of every harness run (runtime.Episode.record; a pause writes the
profile so far) and at the end of a for_each step (engine.write_token_profiles):

    profile_episode(solver_dir, codex_home=None, top=10) -> summary
        writes token_profile.json (every request) and token_profile.md (the digest the proposer
        reads first) into solver_dir, and returns
        {"ok": true, "weighted_real", "weighted_all", "weighted_counted", "compaction_weighted",
         "interruption_weighted", "interruptions", "requests", "compactions", "calls",
         "shares": {"reasoning", "output", "web", "shell", "tool_outputs", "turn_inputs",
         "system_prefix", "compaction", "cache_misses", "other"}, "routes", "sources"}.
        It never raises: on a failure it returns {"ok": false, "error": "..."}.
    aggregate([(label, profile[, group]), ...]) -> the round table (aggregate_digest: its page)

It can also be run by hand (read only, the files go where --out says):

    tokenprofile.py SOLVER_DIR... [--out DIR] [--codex-home DIR]
                    [--source auto|rollout|appserver|usage] [--top N] [--name NAME]
    tokenprofile.py --aggregate --out DIR [--name STEM] PROFILE.json...

The figures:
  weighted_real      weighted_all without interruption_weighted: what the harness itself spent, the
                     cost a run is judged by (the cost-opt gate counts it)
  interruption_weighted  what the run's interruptions cost on top: a call that the runner resumed
                     (Continue after a pause, or a retry after a provider failure) re-reads its
                     context fresh once the provider's prompt cache has expired. For each resumed
                     call: its first request (a compaction request included), billed at the cache
                     rate for what it would have found cached without the interruption, that is
                     what the thread's previous request had sent (up to its own size), or right
                     after a compaction the system prefix that such requests of the thread find.
                     From its next request on the cache works as usual, so nothing else is taken
                     out. The profile's "interruptions" list has one row per resumed call
  interruptions      how many calls of the run were resumed
  weighted_all       every model request of the run counted once (by its response, so that a call
                     resumed after a pause counts nothing twice), Codex's compaction requests
                     included: what the run cost, interruptions included
  weighted_counted   the same requests without the compaction requests: what Codex reports, and
                     what the runner's tokens.weighted and the token limit count (runs made
                     before this branch could count a resumed call twice; the reconciliation
                     shows any difference)
  compaction_weighted  the compaction requests: Codex makes them and does not report them
  complete           true when every call that ran was read from its session file (rollout), so
                     that its compaction requests are counted; false when a call was counted from
                     the server log or usage.json, which do not have them (sources says which),
                     or sub-agent usage is available only as totals
  reported_usage_reconciled  the profile agrees with the saved usage and runtime totals. This
                     verifies client records, not the provider's bill.
  usage_may_be_missing  an active/failed/partial call, missing rollout, or a reconciliation
                     difference prevents treating this as a complete measurement. A disconnected
                     request can consume tokens without returning usage to any client log.
  pause_stopped_calls  Codex CLI processes the run's pause stopped whose observer accounts for
                     every response up to the stop (not usage_may_be_missing): a request in
                     flight at the stop may be unrecorded. A process stopped at the token cap,
                     whose grace the run went on in, counts as one (its observer.json's
                     stopped_by_pause kind is token_cap).
  provider_failed_turns  turns of such certified processes that Codex gave up on for a transient
                     provider error (observer.json "provider_failures"; not
                     usage_may_be_missing): the failed request in flight may be unrecorded.
  retries            Codex's own retries of a request (willRetry, "Reconnecting..."): notes;
                     the session files still decide coverage.
  interruption_adjustment_estimated  weighted_real subtracts an estimated cache re-warm cost;
                     weighted_all retains every observed request's reported cost.
  shares             the parts of weighted_all, every key always present (0 when empty); they add
                     up to 1 (rounding aside)
  routes             where the calls sent their model requests: each distinct openai_base_url
                     ("built-in": Codex's own endpoint), or another provider's name, from
                     launch.json "route"; older exec calls use their command and recorded
                     environment. Runs whose calls
                     went different ways do not measure the same thing. Each call row also has
                     plan_usage_readings: how many of its token counts carried the account's
                     usage limits (none comes back through some proxies)

Sources, for each Codex thread of the run, the first that has its requests:
  1. rollout.jsonl in the thread's call folders: the copy of Codex's session file that the runner
     keeps at the end of every base model call (runtime.keep_rollout; the largest copy, the one
     of the thread's latest call, wins). One token_usage_record per model request, compaction
     requests included, and every item the model saw with its full text.
  2. Codex's own session file in $CODEX_HOME/sessions (codex_home), when no copy has it.
  3. appserver.jsonl of a goal call: the server's token reports (per request) and its items; web
     results are not recorded there (their size is inferred) and compaction requests report
     nothing.
  4. usage.json (or the journal's usage): totals only, split into reasoning, visible output and
     input (the "other" part).

Weighted tokens = fresh input * 1 + cached input * w_cached + cache writes * w_write + (output +
reasoning) * w_out, the weights being the call's price_* ratios (request.json "model"), as
runtime.token_weights and weighted_tokens compute them (gpt-6.1-sol: 1, 1/20, 1.25, 5).

Attribution model (per model request k of a thread; Codex counts are inclusive: input includes
cached, output includes reasoning):
  fresh(k) = input(k) - cached(k)
           = [input(k-1) - cached(k)]           prefix miss: earlier context billed fresh again
           + reasoning(k-1) + visible(k-1)      the previous request's output, fed back as input
           + new content                        tool outputs, turn inputs, framing (by characters)
  cached(k) is split over the context ledger (what the context holds, by source) in proportion.
  output(k) is split over the request's visible items by characters; reasoning is reasoning.
The first request of a thread is the system prefix (instructions, tools) plus the prompt; the first
request after a compaction re-reads the summary. Every category is then billed in up to three ways:
as output (x w_out), as fresh input (x1, once) and as cached input carried along (x w_cached per
later request until the next compaction). Each request's parts add up to its weighted tokens
exactly; only the split among items that came in together is an estimate (by characters).

First built as the prototype of the cost-opt study (archive/costopt-understand/token_profile/
profile.py of the v3 working folder), verified there on 92 recorded episodes.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tomllib
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

VERSION = 5  # 5: passive CLI observer's per-thread request ownership
CHARS_PER_TOKEN = 3.7  # measured on prompts of these runs (first-request input vs prompt length)
DEFAULT_WEIGHTS = {"fresh_input": 1.0, "cached_input": 0.1, "cache_write": 1.25, "output": 5.0}
EXCERPT = 140
DIGEST_TOP = 6  # rows of the digest's top lists (the JSON keeps `top`)
FILE_STEM = "token_profile"  # token_profile.json and token_profile.md in the run's folder
ROLLOUT_COPY = "rollout.jsonl"  # the runner's copy of a call's Codex session file
TOKEN_KEYS = ("fresh_input", "cached_input", "cache_write", "output", "reasoning")

# --- Categories -------------------------------------------------------------------------------

REASONING = "reasoning"
OUT_MESSAGE = "output: agent messages"
OUT_FINAL = "output: final answer"
OUT_PATCH = "output: file writes (apply_patch)"
OUT_SHELL = "output: shell commands and scripts"
OUT_WEB = "output: web queries"
OUT_CODE = "output: other tool-call code"
OUT_OTHER = "output: unattributed"
SH_COMPUTE = "shell: python/compute runs"
SH_READ = "shell: file reads/search (cat/sed/grep/rg)"
SH_LIST = "shell: listings (ls/find)"
SH_WRITE = "shell: file writes/moves"
SH_OTHER = "shell: other commands"
WEB = "web results"
TOOL_ACK = "tool: file-write acks"
TOOL_OTHER = "tool: get_goal/clock/other tools"
TOOL_FRAME = "tool: script headers and errors"
IN_PROMPT = "turn input: prompt"
IN_RESUME = "turn input: resume/continue"
IN_GOAL = "turn input: goal continuation (auto turn)"
IN_NOTICE = "turn input: environment and notices"
SYSTEM = "system prefix (instructions, tools)"
COMPACT_REQ = "compaction: summary request"  # counted by Codex on an API route, not on the login
COMPACT_READ = "compaction: summary re-read"
MISS = "cache miss (earlier context re-read fresh)"
UNKNOWN_INPUT = "input without a session file (not attributed)"
UNATTRIBUTED = "unattributed"

# (name in the digest, key of the summary's shares, categories)
GROUPS = [
    ("reasoning", "reasoning", [REASONING]),
    ("visible output", "output", [OUT_FINAL, OUT_MESSAGE, OUT_PATCH, OUT_SHELL, OUT_WEB, OUT_CODE,
                                  OUT_OTHER]),
    ("web results", "web", [WEB]),
    ("shell outputs", "shell", [SH_COMPUTE, SH_READ, SH_LIST, SH_WRITE, SH_OTHER]),
    ("other tool outputs", "tool_outputs", [TOOL_ACK, TOOL_OTHER, TOOL_FRAME]),
    ("turn inputs", "turn_inputs", [IN_PROMPT, IN_RESUME, IN_GOAL, IN_NOTICE]),
    ("system prefix", "system_prefix", [SYSTEM]),
    ("compaction", "compaction", [COMPACT_READ, COMPACT_REQ]),
    ("cache misses", "cache_misses", [MISS]),
    ("other", "other", [UNKNOWN_INPUT, UNATTRIBUTED]),
]
SHARE_KEYS = tuple(key for _, key, _ in GROUPS)
GROUP_NAME = {key: name for name, key, _ in GROUPS}
ORDER = [category for _, _, members in GROUPS for category in members]
GROUP_OF = {category: key for _, key, members in GROUPS for category in members}
MODES = ("output", "fresh", "cached", "write")
# What acts on each part (the digest's first table): the harness's own choices, and the Codex
# settings it may set (cli_policy.py; the older llm(..., codex={...}) options name the same ones:
# verbosity, web_context, compact_tokens, tool_output_tokens, shell). The model, its reasoning
# effort and the service tier are fixed, so no lever names them. The effects are candidates for
# the proposer to test, not measured ones.
LEVERS = {
    "reasoning": "fewer model requests (each one reasons again); prompts that ask for less "
                 "deliberation where a step is routine (the reasoning effort itself is fixed)",
    "output": "model_verbosity; write the solution once and edit it with small patches; shorter "
              "notes and scripts (developer_instructions, the prompt)",
    "web": "web_search (disabled, cached, live) and tools.web_search.context_size (low, medium, "
           "high); fewer whole-page opens; facts kept in a file instead of pages kept in the "
           "context",
    "shell": "tool_output_token_limit (what one tool output keeps in the history) and "
             "features.shell_tool (false: no shell); reading parts of files, printing less",
    "tool_outputs": "goal or plain turns (get_goal echoes the whole objective); "
                    "tool_output_token_limit",
    "turn_inputs": "the length of the harness's prompts, and how many processes, threads and "
                   "turns: each goal turn Codex starts itself adds a continuation text",
    "system_prefix": "fewer new sessions, sub-agents included (about 9.7k tokens each); "
                     "base_instructions (replaces Codex's own instructions), features.shell_tool "
                     "and web_search (fewer tools)",
    "compaction": "model_auto_compact_token_limit: a lower limit makes every request cheaper but "
                  "compacts more often (each compaction is a request over the whole context: "
                  "see its cost in the compaction row)",
    "cache_misses": "a smaller context (model_auto_compact_token_limit) and fewer requests; the "
                    "misses are the provider's",
    "other": "nothing known: calls without a session file are counted, not attributed",
}

SOLUTION_NAME = re.compile(r"(^|/)(solution|answer|proof|final|result|writeup)[^/]*$", re.I)


# --- Small helpers ----------------------------------------------------------------------------


def read_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as stream:
            return json.load(stream)
    except (OSError, ValueError):
        return default


def read_jsonl(path):
    try:
        stream = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return
    with stream:
        for line in stream:
            try:
                value = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if isinstance(value, dict):
                yield value


def count(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return 0
    return int(value)


def moment(text):
    try:
        found = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return (found if found.tzinfo else found.replace(tzinfo=timezone.utc)).timestamp()


def excerpt(text, limit=EXCERPT):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def est_part(p):
    """Estimated tokens of a part: characters over its kind's ratio. Measured on tcs3 round 7
    (requests where one kind of content came in): web results 3.0 characters per token (p10-p90
    2.5-4.0), shell outputs 4.15 (3.2-4.7); the rest (prompts, messages, code) 3.7. Only the
    split of a request's measured new tokens among the items that came in together uses this."""
    chars = p.get("chars") or 0
    if not chars:
        return 0.0
    category = p.get("cat") or ""
    if category == WEB:
        return chars / 3.0
    if category.startswith("shell:"):
        return chars / 4.15
    return chars / CHARS_PER_TOKEN


def mtime(path):
    try:
        return os.stat(path).st_mtime
    except OSError:
        return None


def weights_of(model):
    """runtime.token_weights: the price_* ratios of a model profile, or the defaults."""
    model = model if isinstance(model, dict) else {}

    def rate(key):
        value = model.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
            return 0.0
        return float(value)

    base = rate("price_input")
    if base <= 0:
        return dict(DEFAULT_WEIGHTS)
    return {
        "fresh_input": 1.0,
        "cached_input": rate("price_cached_input") / base,
        "cache_write": rate("price_cache_write") / base,
        "output": rate("price_output") / base,
    }


def categories_of(usage):
    """{fresh_input, cached_input, cache_write, output, reasoning} of inclusive Codex counts."""
    cached, written = count(usage.get("cached")), count(usage.get("cache_write"))
    reasoning = count(usage.get("reasoning"))
    return {
        "fresh_input": max(count(usage.get("input")) - cached - written, 0),
        "cached_input": cached,
        "cache_write": written,
        "output": max(count(usage.get("output")) - reasoning, 0),
        "reasoning": reasoning,
    }


def weigh(tokens, weights):
    return (tokens["fresh_input"] * weights["fresh_input"]
            + tokens["cached_input"] * weights["cached_input"]
            + tokens["cache_write"] * weights["cache_write"]
            + (tokens["output"] + tokens["reasoning"]) * weights["output"])


def codex_usage(raw):
    """Inclusive counts of a Codex usage object, in either naming."""
    raw = raw if isinstance(raw, dict) else {}

    def pick(*names):
        for name in names:
            if name in raw:
                return count(raw.get(name))
        return 0

    return {
        "input": pick("input_tokens", "inputTokens"),
        "cached": pick("cached_input_tokens", "cachedInputTokens"),
        "cache_write": pick("cache_write_input_tokens", "cacheWriteInputTokens"),
        "output": pick("output_tokens", "outputTokens"),
        "reasoning": pick("reasoning_output_tokens", "reasoningOutputTokens"),
    }


def add_usage(total, usage):
    for key, value in usage.items():
        total[key] = total.get(key, 0) + value
    return total


def zero_tokens():
    return {key: 0 for key in TOKEN_KEYS}


# --- Code mode: the `exec` tool's JavaScript --------------------------------------------------

TOOL_CALL = re.compile(r"tools\.([A-Za-z_][A-Za-z_0-9]*)\s*\(")
QUOTES = "\"'`"


def closing(text, start):
    """Index of the bracket that closes the one before `start` (strings and escapes skipped)."""
    depth, index, quote = 1, start, None
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                quote = None
        elif char in QUOTES:
            quote = char
        elif char in "([{":
            depth += 1
        elif char in ")]}":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return len(text)


def js_calls(code):
    """[(tool name, argument text)] of the tools.NAME(...) calls of a code-mode script."""
    calls = []
    for match in TOOL_CALL.finditer(code or ""):
        end = closing(code, match.end())
        calls.append((match.group(1), code[match.end():end]))
    return calls


def js_string(text, index):
    """The JS string literal at text[index:], decoded as well as JSON allows, or None."""
    if index >= len(text) or text[index] not in QUOTES:
        return None
    quote, end = text[index], index + 1
    while end < len(text):
        if text[end] == "\\":
            end += 2
            continue
        if text[end] == quote:
            break
        end += 1
    body = text[index + 1:end]
    if quote == "`":
        return body
    if quote == "'":
        body = body.replace("\\'", "'").replace('"', '\\"')
    try:
        return json.loads('"' + body + '"')
    except ValueError:
        return body


def js_field(argument, name):
    """The string value of `name: "..."` in a JS object literal, or None."""
    match = re.search(r"(?:^|[{,\s])[\"']?" + re.escape(name) + r"[\"']?\s*:\s*", argument or "")
    return js_string(argument, match.end()) if match else None


def patch_paths(patch):
    return re.findall(r"\*\*\* (?:Add|Update|Delete) File: ([^\n\\]+)", patch or "")


def web_options(argument):
    """What a web__run call asked for: counts of searches, opens, finds, clicks; response_length."""
    found = {"search": len(re.findall(r"\bq\s*:", argument or "")),
             "open": 0, "find": 0, "click": 0, "length": None}
    for key in ("open", "find", "click"):
        match = re.search(r"\b" + key + r"\s*:\s*\[", argument or "")
        if match:
            end = closing(argument, match.end())
            found[key] = len(re.findall(r"\{", argument[match.end():end])) or 1
    length = re.search(r"response_length\s*:\s*[\"']([a-z]+)", argument or "")
    found["length"] = length.group(1) if length else "default"
    return found


# --- Classification ---------------------------------------------------------------------------

COMPUTE = re.compile(
    r"(^|[\s;&|(/])(python3?(\.\d+)?|pypy3?|sage|julia|node|ruby|perl|Rscript|gp|z3|gap|magma|"
    r"gcc|g\+\+|clang\+?\+?|cc|c\+\+|rustc|cargo|make|cmake|javac|java|go|ghc|lean|coqc|"
    r"maxima|octave|timeout|time)\b|(^|[\s;&|])\./[\w.-]+"
)
WRITE = re.compile(r"(^|[\s;&|])(mkdir|cp|mv|rm|touch|tee|ln|chmod)\b|[^<>2&]>\s*[\w./~-]|<<")
LIST = re.compile(r"(^|[\s;&|])(ls|find|tree|du|fd|stat)\b|\brg\s+--files\b")
READ = re.compile(r"(^|[\s;&|])(cat|sed|head|tail|nl|less|more|awk|grep|egrep|rg|ag|wc|diff|cmp|"
                  r"jq|sort|uniq|cut|tr|column|file|xxd|od|strings)\b")


def shell_command_text(command):
    """The script of a shell invocation (/bin/zsh -lc '...' or a list of arguments)."""
    if isinstance(command, list):
        command = command[-1] if command else ""
    command = str(command or "")
    match = re.match(r"^\s*/bin/(?:ba|z)?sh\s+-l?c\s+(.*)$", command, re.S)
    if match:
        body = match.group(1).strip()
        if len(body) >= 2 and body[0] == body[-1] and body[0] in "'\"":
            body = body[1:-1]
        return body
    return command


def shell_kind(command, parsed=None):
    """The shell-output category of a command (Codex's parsed_cmd types decide when they can)."""
    types = {part.get("type") for part in parsed or [] if isinstance(part, dict)}
    text = shell_command_text(command)
    if COMPUTE.search(text):
        return SH_COMPUTE
    if types and types <= {"read", "search"} and not WRITE.search(text):
        return SH_READ
    if types and types <= {"list_files", "listFiles"}:
        return SH_LIST
    if WRITE.search(text):
        return SH_WRITE
    if LIST.search(text):
        return SH_LIST
    if READ.search(text):
        return SH_READ
    return SH_OTHER


def message_text(content):
    if isinstance(content, str):
        return content
    parts = []
    for part in content or []:
        if isinstance(part, dict) and isinstance(part.get("text"), str):
            parts.append(part["text"])
    return "".join(parts)


def turn_input_kind(text, role, resume_texts):
    """The category of a user or developer message that entered the context after the start."""
    stripped = (text or "").lstrip()
    if stripped.startswith('<codex_internal_context source="goal"'):
        return IN_GOAL
    if role == "developer" or stripped.startswith(("<environment_context", "<turn_aborted",
                                                   "<collaboration_mode", "<permissions")):
        return IN_NOTICE
    if stripped.startswith(("# AGENTS.md", "<user_instructions", "<INSTRUCTIONS")):
        return SYSTEM
    if any(stripped.startswith(t[:60]) for t in resume_texts if t) or stripped.startswith(
            "This session was interrupted"):
        return IN_RESUME
    return IN_PROMPT


# --- Normalized events ------------------------------------------------------------------------
#
# Each source becomes one ordered list of events of one thread:
#   {"ev": "turn", "t", "turn", "trigger"}                  a turn began
#   {"ev": "model", "t", "turn", "parts", "reasoning_items"} the model produced items (output of
#                                                            the request whose usage comes next)
#   {"ev": "input", "t", "turn", "parts", "not_before"}     an item entered the context (the input
#                                                            of the next request; not_before: the
#                                                            usage count it must wait for)
#   {"ev": "usage", "t", "turn", "usage", "kind", "counted", "response"}  one model request
#   {"ev": "compacted", "t", "turn"}                         the context was replaced
# A part: {"cat", "chars", "excerpt", optional "tool", "info", "solution", "unknown_size"}.


def part(category, chars, text="", **extra):
    found = {"cat": category, "chars": int(chars or 0), "excerpt": excerpt(text)}
    found.update({key: value for key, value in extra.items() if value is not None})
    return found


def produced_parts_of_code(code):
    """The visible-output parts of a code-mode `exec` call's script, split by tool."""
    parts, used = [], 0
    tools = Counter()
    for name, argument in js_calls(code):
        tools[name] += 1
        used += len(argument)
        if name == "apply_patch":
            paths = patch_paths(js_string(argument.strip(), 0) or argument)
            parts.append(part(OUT_PATCH, len(argument), "apply_patch " + ", ".join(paths),
                              tool=name, info={"paths": paths},
                              solution=any(SOLUTION_NAME.search(p.strip()) for p in paths) or None))
        elif name in ("exec_command", "write_stdin"):
            command = js_field(argument, "cmd") or ""
            target = re.search(r"(?:>|tee)\s*([\w./-]+)", command)
            solution = bool(target and SOLUTION_NAME.search(target.group(1)))
            parts.append(part(OUT_SHELL, len(argument), command or argument, tool=name,
                              solution=solution or None))
        elif name == "web__run":
            parts.append(part(OUT_WEB, len(argument), argument, tool=name,
                              info=web_options(argument)))
        else:
            parts.append(part(OUT_CODE, len(argument), argument, tool=name))
    rest = max(len(code or "") - used, 0)
    if rest:
        parts.append(part(OUT_CODE, rest, code))
    return parts, tools


WEB_MARK = re.compile(r"cite|\[wordlim:|Crawled: |Content type: |Source: (?:open|find|search)"
                      r"\(|(?:^|\\n)L\d+(?:@P\d+)?: ", re.M)
WRAPPERS = ("value", "text", "tail", "result", "content")
TRUNCATED = re.compile(r"^Warning: truncated output \(original token count: (\d{1,18})\)\n"
                       r"(?:Total output lines: \d+\n)?\n?")


def shell_calls_of(calls, sessions):
    """[command or None] of the script's exec_command and write_stdin calls, in order (a
    write_stdin call's command is the one that started its session, when known)."""
    found = []
    for name, argument in calls:
        if name == "exec_command":
            found.append(js_field(argument, "cmd"))
        elif name == "write_stdin":
            match = re.search(r"session_id\s*:\s*(\d+)", argument)
            found.append(sessions.get(match.group(1)) if match else None)
    return found


class Sniffer:
    """Classifies the outputs of one code-mode script by their content: Codex prints one text()
    output per chunk, or (when the script's output exceeded the code-mode limit) all of them as
    lines of one chunk that starts with "Warning: truncated output". Shell results are JSON with
    chunk_id; web results carry citation marks (\\ue200cite, [wordlim:, Crawled:) or numbered
    page lines (L123:); scripts wrap results ({"status","value"}, {"batch","value"},
    {"i","text"}, {"key","tail"}); load() reads back results stored by an earlier script."""

    def __init__(self, code, sessions):
        calls = js_calls(code)
        self.names = {name for name, _ in calls}
        self.loads = "load(" in (code or "")
        self.sessions = sessions
        self.shell = shell_calls_of(calls, sessions)
        self.kinds = {shell_kind(c) for c in self.shell if c}
        self.order = 0

    def shell_category(self, value):
        session = value.get("session_id")
        command = self.sessions.get(str(session)) if session is not None else None
        if command is None and self.order < len(self.shell):
            command = self.shell[self.order]
        self.order += 1
        if session is not None and command:
            self.sessions.setdefault(str(session), command)
        if command:
            return shell_kind(command), command
        if len(self.kinds) == 1:
            return next(iter(self.kinds)), None
        return SH_OTHER, None

    def text_category(self, text):
        """A plain-text output: web results by their marks; else a command's printed output
        (`(await tools.exec_command(...)).output`), taken in order; else web results when the
        script searched; else another tool's."""
        if WEB_MARK.search(text):
            return WEB
        if self.shell:
            command = self.shell[self.order] if self.order < len(self.shell) else None
            self.order += 1
            if command:
                return shell_kind(command)
            return next(iter(self.kinds)) if len(self.kinds) == 1 else SH_OTHER
        if "web__run" in self.names:
            return WEB
        return TOOL_OTHER

    def classify(self, text, depth=0):
        """(category, command or None, the text to excerpt) of one output."""
        stripped = text.strip()
        if not stripped:
            return TOOL_FRAME, None, text
        try:
            value = json.loads(stripped)
        except (ValueError, RecursionError):  # model-written text: anything can come
            return self.text_category(text), None, text
        if isinstance(value, dict):
            if "chunk_id" in value or "original_token_count" in value:
                category, command = self.shell_category(value)
                return category, command, value.get("output") or text
            if "current_time" in value or "goal" in value:
                return TOOL_OTHER, None, text
            if not value:
                return (TOOL_ACK if "apply_patch" in self.names else TOOL_OTHER), None, text
            for key in WRAPPERS:
                inner = value.get(key)
                if depth < 4 and isinstance(inner, str) and inner.strip():
                    return self.classify(inner, depth + 1)
                if depth < 4 and isinstance(inner, (dict, list)):
                    return self.classify(json.dumps(inner), depth + 1)
        if isinstance(value, str) and depth < 4:
            return self.classify(value, depth + 1)
        if WEB_MARK.search(text):
            return WEB, None, text
        if value == [] or value == {}:
            return (TOOL_ACK if "apply_patch" in self.names else TOOL_OTHER), None, text
        return TOOL_OTHER, None, text


def output_parts_of_code(chunks, code, sessions):
    """The input parts of a code-mode `exec` call's output chunks: shell output by the kind of
    its command, web results, acks, framing. `sessions`: {process/session id: command}, which
    this updates when a command keeps running (its output then carries a session_id)."""
    sniffer = Sniffer(code, sessions)
    parts = []
    for index, text in enumerate(chunks):
        if not text:
            continue
        if index == 0 and re.match(r"Script (completed|failed)", text):
            parts.append(part(TOOL_FRAME, len(text), text))
            continue
        truncated = TRUNCATED.match(text)
        if truncated:  # the outputs as lines of one chunk, cut to the code-mode limit
            parts.append(part(TOOL_FRAME, truncated.end(), text[:truncated.end()],
                              info={"truncated_from_tokens": int(truncated.group(1))}))
            segments, plain = [], []
            for line in text[truncated.end():].split("\n"):
                if line.startswith(("{", "[")):
                    if plain:
                        segments.append("\n".join(plain))
                        plain = []
                    segments.append(line)
                else:
                    plain.append(line)
            if plain:
                segments.append("\n".join(plain))
            for segment in segments:
                if segment.strip():
                    category, command, shown = sniffer.classify(segment)
                    parts.append(part(category, len(segment) + 1, shown,
                                      tool="shell" if category.startswith("shell:") else None,
                                      info={"command": excerpt(command, 100)} if command
                                      else None))
            continue
        category, command, shown = sniffer.classify(text)
        parts.append(part(category, len(text), shown,
                          tool="shell" if category.startswith("shell:") else None,
                          info={"command": excerpt(command, 100)} if command else None))
    return parts


def rollout_events(path, thread, resume_texts=()):
    """Normalized events of a Codex session file (rollout), and facts about the session."""
    records = list(read_jsonl(path))
    compaction_ids = set()
    processes = {}  # process id -> command (CommandExecution items)
    for record in records:
        payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
        if record.get("type") == "compacted" and payload.get("compaction_response_id"):
            compaction_ids.add(payload["compaction_response_id"])
        item = payload.get("item") if record.get("type") == "event_msg" else None
        if isinstance(item, dict) and item.get("type") == "CommandExecution":
            pid = item.get("process_id")
            if pid is not None:
                processes.setdefault(str(pid), item.get("command"))
    info = {"source": "rollout", "path": str(path), "turn_contexts": [], "base_instructions": None,
            "token_count_total": None, "turns": {}, "rate_limit_last": None,
            "limit_readings": []}
    events, codes, turn, before_first_usage = [], {}, None, True
    seen_responses = {}
    info.update(duplicate_usage_records=0, conflicting_usage_records=0)
    sessions = {key: shell_command_text(value) for key, value in processes.items()}
    for record in records:
        kind = record.get("type")
        payload = record.get("payload") if isinstance(record.get("payload"), dict) else {}
        at = moment(record.get("timestamp"))
        if kind == "session_meta":
            base = payload.get("base_instructions")
            info["base_instructions"] = len(json.dumps(base)) if base is not None else None
            info["cli_version"] = payload.get("cli_version")
            info["originator"] = payload.get("originator")
        elif kind == "turn_context":
            info["turn_contexts"].append({key: payload.get(key) for key in
                                          ("turn_id", "model", "effort", "summary")})
        elif kind == "compacted":
            events.append({"ev": "compacted", "t": at, "turn": turn})
        elif kind == "token_usage_record":
            if payload.get("thread_id") not in (None, thread):
                continue
            response = payload.get("response_id")
            usage = codex_usage(payload.get("usage"))
            if response and response in seen_responses:
                info["duplicate_usage_records"] += 1
                if seen_responses[response] != usage:
                    info["conflicting_usage_records"] += 1
                continue
            if response:
                seen_responses[response] = usage
            events.append({"ev": "usage", "t": at, "turn": payload.get("turn_id") or turn,
                           "usage": usage, "response": response,
                           "kind": "compaction" if response in compaction_ids else "model",
                           "counted": response not in compaction_ids})
            before_first_usage = False
        elif kind == "event_msg":
            event = payload.get("type")
            if event == "task_started":
                turn = payload.get("turn_id")
                events.append({"ev": "turn", "t": at, "turn": turn, "trigger": None})
                info["turns"].setdefault(turn, {"started": at})
            elif event in ("task_complete", "turn_aborted"):
                done = info["turns"].setdefault(payload.get("turn_id"), {})
                done.update(ended=at, status="aborted" if event == "turn_aborted" else "completed",
                            duration_ms=payload.get("duration_ms"))
            elif event == "token_count":
                found = (payload.get("info") or {}).get("total_token_usage")
                if isinstance(found, dict):
                    info["token_count_total"] = codex_usage(found)
                limits = payload.get("rate_limits")
                if isinstance(limits, dict):
                    info["rate_limit_last"] = limits.get("primary")
                if at is not None:  # did the account's usage limits come back with it
                    info["limit_readings"].append(
                        (at, isinstance(limits, dict) and any(limits.values())))
        elif kind == "response_item":
            item_type = payload.get("type")
            if item_type == "reasoning":
                events.append({"ev": "model", "t": at, "turn": turn, "parts": [],
                               "reasoning_items": 1,
                               "reasoning_chars": len(payload.get("encrypted_content") or "")})
            elif item_type == "message":
                role, text = payload.get("role"), message_text(payload.get("content"))
                if role == "assistant":
                    category = OUT_FINAL if payload.get("phase") == "final_answer" else OUT_MESSAGE
                    events.append({"ev": "model", "t": at, "turn": turn,
                                   "parts": [part(category, len(text), text)]})
                else:
                    if before_first_usage and role == "developer":
                        category = SYSTEM
                    elif before_first_usage and text.lstrip().startswith("<environment_context"):
                        category = SYSTEM
                    else:
                        category = turn_input_kind(text, role, resume_texts)
                    events.append({"ev": "input", "t": at, "turn": turn,
                                   "parts": [part(category, len(text), text, role=role)]})
            elif item_type in ("custom_tool_call", "function_call", "local_shell_call"):
                code = payload.get("input") if item_type == "custom_tool_call" else \
                    payload.get("arguments") or json.dumps(payload.get("action") or {})
                codes[payload.get("call_id")] = code or ""
                if item_type == "custom_tool_call" and payload.get("name") == "exec":
                    parts, tools = produced_parts_of_code(code)
                else:
                    name = payload.get("name") or item_type
                    parts, tools = [part(OUT_CODE, len(code or ""), code, tool=name)], {name: 1}
                events.append({"ev": "model", "t": at, "turn": turn, "parts": parts,
                               "tools": dict(tools)})
            elif item_type in ("custom_tool_call_output", "function_call_output",
                               "local_shell_call_output"):
                output = payload.get("output")
                if isinstance(output, list):
                    chunks = [c.get("text", "") for c in output if isinstance(c, dict)]
                elif isinstance(output, dict):
                    chunks = [json.dumps(output)]
                else:
                    chunks = [str(output or "")]
                code = codes.get(payload.get("call_id"), "")
                if item_type == "custom_tool_call_output":
                    parts = output_parts_of_code(chunks, code, sessions)
                else:
                    parts = [part(TOOL_OTHER, sum(map(len, chunks)), "".join(chunks))]
                events.append({"ev": "input", "t": at, "turn": turn, "parts": parts})
            elif item_type in ("web_search_call",):
                events.append({"ev": "model", "t": at, "turn": turn,
                               "parts": [part(OUT_WEB, len(json.dumps(payload.get("action"))),
                                              json.dumps(payload.get("action")))]})
                events.append({"ev": "input", "t": at, "turn": turn,
                               "parts": [part(WEB, 0, "", unknown_size=True)]})
    return events, info


def appserver_events(paths, thread, turn_sources):
    """Normalized events of a goal call's appserver.jsonl files (in order, one thread): the
    fallback when the session file is gone. Meter's rule (runner/goal.py Meter.update): a request
    is the growth of the thread's running total; a report before a turn of these sessions only
    sets the starting point, and so does a first report that repeats exactly the total the
    session before it last heard, even with a turn of its own (GoalSession.seed_meter). Web
    results are not recorded (their parts have unknown_size), and a compaction request reports
    nothing."""
    events, seen, earlier, ran, starts, usage_count = [], None, None, set(), {}, 0
    info = {"source": "appserver", "paths": [str(p) for p in paths]}
    for path in paths:
        # each server session has its own meter and its own turns (GoalSession.session_turns): a
        # resumed thread first repeats its last known total, which is not spent. A retry that
        # ended before any report must not erase that baseline for the next retry.
        if seen is not None:
            earlier = seen
        seen, ran = None, set()
        for record in read_jsonl(path):
            message = record.get("msg") if isinstance(record.get("msg"), dict) else {}
            method, at = message.get("method"), record.get("t")
            params = message.get("params") if isinstance(message.get("params"), dict) else {}
            if record.get("dir") != "in" or params.get("threadId") not in (None, thread):
                continue
            if method == "turn/started":
                turn = (params.get("turn") or {}).get("id")
                ran.add(turn)
                source = turn_sources.get(turn)
                events.append({"ev": "turn", "t": at, "turn": turn,
                               "trigger": "explicit" if source else "auto"})
            elif method == "thread/tokenUsage/updated":
                usage = params.get("tokenUsage") or {}
                total, last = codex_usage(usage.get("total")), codex_usage(usage.get("last"))
                if not any(total.values()):
                    continue
                if seen is None:
                    if params.get("turnId") not in ran or total == earlier:
                        seen = total
                        continue
                    seen = {key: max(total[key] - last[key], 0) for key in total}
                if any(total[key] < seen[key] for key in total):
                    seen = {key: 0 for key in total}
                new = {key: total[key] - seen[key] for key in total}
                seen = total
                if not any(new.values()):
                    continue
                events.append({"ev": "usage", "t": at, "turn": params.get("turnId"),
                               "usage": new, "kind": "model", "counted": True,
                               "response": None})
                usage_count += 1
            elif method in ("item/started", "item/completed"):
                item = params.get("item") if isinstance(params.get("item"), dict) else {}
                kind, turn = item.get("type"), params.get("turnId")
                if method == "item/started":
                    starts[item.get("id")] = usage_count
                    if kind == "commandExecution":
                        command = shell_command_text(item.get("command"))
                        events.append({"ev": "model", "t": at, "turn": turn, "parts": [
                            part(OUT_SHELL, len(command), command, tool="exec_command")]})
                    continue
                producer = starts.get(item.get("id"), usage_count)
                if kind == "reasoning":
                    events.append({"ev": "model", "t": at, "turn": turn, "parts": [],
                                   "reasoning_items": 1})
                elif kind == "agentMessage":
                    text = item.get("text") or ""
                    category = OUT_FINAL if item.get("phase") == "final_answer" else OUT_MESSAGE
                    events.append({"ev": "model", "t": at, "turn": turn,
                                   "parts": [part(category, len(text), text)]})
                elif kind == "commandExecution":
                    output = item.get("aggregatedOutput") or ""
                    actions = [{"type": {"listFiles": "list_files"}.get(a.get("type"),
                                                                        a.get("type"))}
                               for a in item.get("commandActions") or [] if isinstance(a, dict)]
                    category = shell_kind(item.get("command"), actions)
                    events.append({"ev": "input", "t": at, "turn": turn,
                                   "not_before": producer + 1, "parts": [
                                       part(category, len(output), output, tool="shell",
                                            info={"command": excerpt(shell_command_text(
                                                item.get("command")), 100)})]})
                elif kind == "webSearch":
                    action = item.get("action") or {}
                    query = json.dumps(action)
                    options = {"search": len(action.get("queries") or []) or
                               (1 if action.get("type") == "search" else 0),
                               "open": 1 if action.get("type") == "openPage" else 0,
                               "find": 1 if action.get("type") == "findInPage" else 0,
                               "click": 0, "length": "unknown"}
                    events.append({"ev": "model", "t": at, "turn": turn, "parts": [
                        part(OUT_WEB, len(query), item.get("query") or query, tool="web__run",
                             info=options)]})
                    events.append({"ev": "input", "t": at, "turn": turn,
                                   "not_before": producer + 1, "parts": [
                                       part(WEB, 0, item.get("query") or "", tool="web__run",
                                            unknown_size=True)]})
                elif kind == "fileChange":
                    changes = item.get("changes") or []
                    paths_ = [c.get("path", "") for c in changes if isinstance(c, dict)]
                    size = sum(len(c.get("diff") or "") for c in changes if isinstance(c, dict))
                    events.append({"ev": "model", "t": at, "turn": turn, "parts": [
                        part(OUT_PATCH, size, "apply_patch " + ", ".join(paths_),
                             tool="apply_patch", info={"paths": paths_},
                             solution=any(SOLUTION_NAME.search(p) for p in paths_) or None)]})
                    events.append({"ev": "input", "t": at, "turn": turn,
                                   "not_before": producer + 1,
                                   "parts": [part(TOOL_ACK, 60, "Success. Updated the following "
                                                                "files")]})
                elif kind == "userMessage":
                    text = message_text(item.get("content"))
                    category = turn_input_kind(text, "user", [])
                    if turn_sources.get(turn) == "resume":
                        category = IN_RESUME
                    events.append({"ev": "input", "t": at, "turn": turn,
                                   "parts": [part(category, len(text), text)]})
                elif kind == "contextCompaction":
                    events.append({"ev": "compacted", "t": at, "turn": turn})
    return events, info


def has_requests(events):
    return any(event["ev"] == "usage" for event in events)


# --- The engine: requests, attribution, carry -------------------------------------------------


class Profile:
    """Attribution of one thread's requests (see the module docstring).

    The ledger is what the context holds, by category, in tokens. A request's cached input is
    split over the ledger as it was before the request; what the request newly read is then added
    (and the ledger rescaled to the request's input, which is exact). factor_sum adds up, over a
    window's requests, the weighted cost of one cached token in context, so that an item that
    entered at request k and stayed until the window ended was carried for
    tokens * (factor_sum_end - factor_sum_k). Each request keeps its own attribution (`raw`, not
    rounded): the episode's books are the sum over its own requests."""

    def __init__(self, weights, call_of):
        self.w = weights
        self.call_of = call_of  # (turn id, time) -> call name or None
        self.requests = []
        self.items = []  # tool outputs and things the model wrote, with their lifetime cost
        self.markers = []
        self.cat_tokens = Counter()  # category -> fresh tokens it put into the context
        self.cat_chars = Counter()
        self.cat_count = Counter()
        self.web = Counter()
        self.web_lengths = Counter()
        self.shell = defaultdict(Counter)
        self.tools = Counter()
        self.window_requests = 0
        self.last_call = None
        self.previous = None  # the previous model request (its dict), for produced items

    def run(self, events):
        ledger, prev, window, factor_sum = Counter(), None, 0, 0.0
        produced, reasoning_items, pending, deferred, usage_count = [], 0, [], [], 0
        live, last_produced, first_request = [], [], True
        last_usage_t = last_input_t = None
        for event in events:
            kind = event["ev"]
            if kind == "turn":
                continue
            if kind == "model":
                produced.extend(event.get("parts") or [])
                reasoning_items += event.get("reasoning_items", 0)
                for name, n in (event.get("tools") or {}).items():
                    self.tools[name] += n
                continue
            if kind == "input":
                if event.get("t") is not None:
                    last_input_t = event["t"]
                if (event.get("not_before") or 0) > usage_count:
                    deferred.append(event)
                else:
                    pending.extend(event["parts"])
                continue
            if kind == "compacted":
                self.markers.append({"t": event["t"], "kind": "compaction",
                                     "label": "context compacted",
                                     "call": self.call_of(event.get("turn"), event.get("t"))})
                self.close_window(live, factor_sum)
                live, factor_sum, prev, last_produced = [], 0.0, None, []
                ledger = Counter()
                window += 1
                self.window_requests = 0
                if pending:  # what came in before the compaction is in the summary now
                    self.count_activity([], pending, {"t": event["t"], "call": None})
                pending = []
                continue
            usage = event["usage"]
            tokens = categories_of(usage)
            request = {
                "i": len(self.requests) + 1,
                "call": (event["observed_call"] if "observed_call" in event else
                         self.call_of(event.get("turn"), event.get("t"))),
                "turn": event.get("turn"),
                "t": event.get("t"),
                "kind": event.get("kind", "model"),
                "counted": bool(event.get("counted", True)),
                "window": window,
                "context": usage["input"],
                **tokens,
                "weighted": round(weigh(tokens, self.w), 1),
                "reasoning_items": reasoning_items,
            }
            at = event.get("t")
            if at is not None and last_usage_t is not None:
                # gap: since the previous request ended; idle: the part of it before the last
                # input arrived (tools running, the harness between calls), when no request
                # was in flight: what lets the provider's prompt cache expire
                request["gap"] = round(at - last_usage_t, 1)
                if last_input_t is not None and last_input_t > last_usage_t:
                    request["idle"] = round(min(last_input_t, at) - last_usage_t, 1)
                else:
                    request["idle"] = 0.0
            if at is not None:
                last_usage_t = at
            if request["call"] != self.last_call:
                self.markers.append({"t": request["t"], "kind": "call_start",
                                     "label": f"{request['call']} starts",
                                     "call": request["call"]})
                self.last_call = request["call"]
            attribution = defaultdict(float)
            if request["kind"] == "compaction":
                w = self.w
                attribution[(COMPACT_REQ, "fresh")] += tokens["fresh_input"] * w["fresh_input"]
                attribution[(COMPACT_REQ, "cached")] += tokens["cached_input"] * w["cached_input"]
                attribution[(COMPACT_REQ, "write")] += tokens["cache_write"] * w["cache_write"]
                attribution[(COMPACT_REQ, "output")] += ((tokens["output"] + tokens["reasoning"])
                                                         * w["output"])
                request["fresh_parts"] = {COMPACT_REQ: tokens["fresh_input"]}
                request["came_in"] = summarize_parts(pending)
                request["excerpt_in"] = best_excerpt(pending)
                self.count_activity(produced, pending, request)
                pending, produced, reasoning_items = [], [], 0
            else:
                parts, factor_sum = self.attribute(request, tokens, prev, ledger, produced,
                                                   last_produced, pending, attribution,
                                                   first_request, live, factor_sum)
                request["fresh_parts"] = {c: round(v) for c, v in parts.items() if round(v)}
                request["came_in"] = summarize_parts(pending)
                for row in request["came_in"]:  # the measured share (tokens_est: by characters)
                    row["tokens_fresh"] = round(parts.get(row["cat"], 0.0))
                request["produced"] = summarize_parts(produced, top=4)
                request["excerpt_out"] = best_excerpt(produced)
                request["excerpt_in"] = best_excerpt(pending)
                self.count_activity(produced, pending, request)
                prev = {"input": usage["input"], "reasoning": tokens["reasoning"],
                        "visible": tokens["output"]}
                self.previous = request
                last_produced = [p for p in produced if p.get("chars")]
                pending, produced, reasoning_items = [], [], 0
                first_request = False
            request["raw"] = attribution
            request["attribution"] = {f"{c}|{m}": round(v, 1) for (c, m), v in attribution.items()
                                      if abs(v) >= 0.05}
            self.requests.append(request)
            usage_count += 1
            still = []
            for waiting in deferred:
                if (waiting.get("not_before") or 0) <= usage_count:
                    pending.extend(waiting["parts"])
                else:
                    still.append(waiting)
            deferred = still
        self.close_window(live, factor_sum)
        return self

    def attribute(self, request, tokens, prev, ledger, produced, last_produced, came_in,
                  attribution, first_request, live, factor_sum):
        """Fill `attribution` for one model request and update the ledger and the live items.
        Returns ({category: fresh tokens}, the window's factor_sum after this request)."""
        w = self.w
        fresh, cached = tokens["fresh_input"], tokens["cached_input"]
        written, visible, reasoning = tokens["cache_write"], tokens["output"], tokens["reasoning"]
        context = request["context"]
        parts = defaultdict(float)  # category -> fresh tokens
        # Output: reasoning as reasoning; the visible tokens over the visible items by size.
        attribution[(REASONING, "output")] += reasoning * w["output"]
        shares = split(visible, [(p["cat"], est_part(p)) for p in produced if p.get("chars")])
        if visible and not shares:
            shares = {OUT_OTHER: visible}
        for category, value in shares.items():
            attribution[(category, "output")] += value * w["output"]
        if prev is None:
            news = defaultdict(float)
            if first_request:  # the thread's first request: the system prefix and the prompt
                inputs = [p for p in came_in if p["cat"] != SYSTEM]
                prompt = min(sum(est_part(p) for p in inputs), context)
                system = context - prompt
                cached_system = min(cached, system)
                parts[SYSTEM] += max(system - cached_system, 0)
                rest = max(fresh - parts[SYSTEM], 0)
                for category, value in split(rest, [(p["cat"], est_part(p))
                                                    for p in inputs]).items():
                    parts[category] += value
                    news[category] += value
                if rest and not inputs:
                    parts[SYSTEM] += rest
                attribution[(SYSTEM, "cached")] += cached_system * w["cached_input"]
                attribution[(IN_PROMPT, "cached")] += (cached - cached_system) * w["cached_input"]
                ledger.clear()
                ledger[SYSTEM] = system
                for category, value in news.items():
                    ledger[category] += value
                ledger[IN_PROMPT] += max(cached - cached_system, 0)
                request["start"] = "session"
                request["system_prefix"] = round(system)
                self.markers.append({"t": request["t"], "kind": "session_start",
                                     "label": f"session start ({request['call']})",
                                     "call": request["call"]})
            else:  # the first request after a compaction: the summary is read again
                known = min(sum(est_part(p) for p in came_in), fresh)
                for category, value in split(known, [(p["cat"], est_part(p))
                                                     for p in came_in]).items():
                    parts[category] += value
                    news[category] += value
                parts[COMPACT_READ] += fresh - known
                attribution[(SYSTEM, "cached")] += cached * w["cached_input"]
                ledger.clear()
                ledger[SYSTEM] = cached
                for category, value in parts.items():
                    ledger[category] += value
                request["start"] = "after compaction"
            self.enter_items(came_in, news, live, factor_sum, request, [], 0.0, 1.0)
        else:
            growth = context - prev["input"]
            miss = prev["input"] - cached
            refed_reasoning, refed_visible = float(prev["reasoning"]), float(prev["visible"])
            new = growth - refed_reasoning - refed_visible
            note = []
            if new < 0:  # the previous output did not all come back as input
                total = refed_reasoning + refed_visible
                scale = max(growth, 0) / total if total else 0.0
                refed_reasoning *= scale
                refed_visible *= scale
                new = 0.0
                note.append("previous output not fully fed back")
            # What entered the context (the ledger gets all of it) ...
            entered = defaultdict(float)
            entered[REASONING] += refed_reasoning
            refed = split(refed_visible, [(p["cat"], est_part(p)) for p in last_produced])
            for category, value in refed.items():
                entered[category] += value
            if refed_visible and not refed:
                entered[OUT_OTHER] += refed_visible
            news = distribute(new, came_in)
            for category, value in news.items():
                entered[category] += value
            # ... and what of it was billed fresh: all of it, unless the cache already held part
            # of it (miss < 0: a resumed thread whose interrupted last request was never
            # reported, or content the server had read before).
            scale = 1.0
            if miss < 0:
                mass = sum(entered.values())
                scale = max(mass + miss, 0) / mass if mass else 0.0
                miss = 0
                note.append("the cache covered part of the new content")
            for category, value in entered.items():
                parts[category] += value * scale
            # The re-read is part of this request's fresh input, so no more than what is left of
            # it: more would be booked when the context shrank (a resumed thread whose context
            # Codex rebuilt), and "unattributed" would go negative by as much.
            room = max(fresh - sum(value * scale for value in entered.values()), 0.0)
            if miss > room + 0.5:
                note.append("the context shrank: the re-read is at most the fresh input")
                miss = room
            parts[MISS] += miss
            # Carry: the cached tokens over what the context held before this request.
            total = sum(ledger.values())
            factor = 0.0
            if total > 0 and cached:
                factor = cached * w["cached_input"] / total
                for category, held in ledger.items():
                    attribution[(category, "cached")] += held * factor
            elif cached:
                attribution[(UNATTRIBUTED, "cached")] += cached * w["cached_input"]
            factor_sum += factor
            for category, value in entered.items():
                ledger[category] += value
            request["growth"] = growth
            request["miss"] = round(miss)  # the earlier context this request re-read fresh
            if note:
                request["note"] = "; ".join(note)
            self.enter_items(came_in, news, live, factor_sum, request, last_produced,
                             refed_visible, scale)
        # The ledger holds exactly the request's input now.
        total = sum(ledger.values())
        if total > 0 and context > 0:
            scale = context / total
            for category in list(ledger):
                ledger[category] *= scale
        self.window_requests += 1
        assigned = sum(parts.values())
        if abs(assigned - fresh) > 0.5:
            parts[UNATTRIBUTED] += fresh - assigned
        for category, value in parts.items():
            attribution[(category, "fresh")] += value * w["fresh_input"]
            self.cat_tokens[category] += max(value, 0)
        if written:
            attribution[(UNATTRIBUTED, "write")] += written * w["cache_write"]
        return parts, factor_sum

    def enter_items(self, came_in, news, live, factor_sum, request, produced_before, refed,
                    scale):
        """The items that entered the context with this request, for the lifetime lists: each
        tool output or turn input with its share of its category's new tokens; each visible item
        of the previous request with its share of the re-fed visible tokens. `scale`: the part
        of them billed fresh (below 1 when the cache already held some)."""
        by_category = defaultdict(list)
        for p in came_in:
            if p["cat"] != SYSTEM:
                by_category[p["cat"]].append(p)
        for category, members in by_category.items():
            tokens = news.get(category, 0.0)
            sizes = [est_part(p) or 1.0 for p in members]
            mass = sum(sizes)
            for p, size in zip(members, sizes):
                share = tokens * size / mass if mass else 0.0
                item = {"kind": "input", "cat": category, "chars": p["chars"],
                        "tokens": round(share), "excerpt": p.get("excerpt", ""),
                        "request": request["i"], "ref": request,
                        "call": request["call"], "t": request["t"],
                        "fresh_w": share * scale * self.w["fresh_input"], "output_w": 0.0,
                        "info": p.get("info")}
                self.items.append(item)
                live.append([item, factor_sum, share, self.window_requests])
        mass = sum(est_part(p) for p in produced_before)
        if not (produced_before and refed and mass):
            return
        for p in produced_before:
            if p["cat"] not in (OUT_PATCH, OUT_FINAL, OUT_SHELL, OUT_MESSAGE, OUT_WEB):
                continue
            share = refed * est_part(p) / mass
            item = {"kind": "produced", "cat": p["cat"], "chars": p["chars"],
                    "tokens": round(share), "excerpt": p.get("excerpt", ""),
                    "request": request["i"] - 1, "ref": self.previous or request,
                    "call": request["call"], "t": request["t"],
                    "fresh_w": share * scale * self.w["fresh_input"],
                    "output_w": share * self.w["output"], "info": p.get("info"),
                    "solution": p.get("solution")}
            self.items.append(item)
            live.append([item, factor_sum, share, self.window_requests])

    def close_window(self, live, factor_sum):
        for item, entry, tokens, requests in live:
            item["carry_w"] = tokens * max(factor_sum - entry, 0.0)
            item["requests_carried"] = max(self.window_requests - requests, 0)
            item["total_w"] = item["fresh_w"] + item["output_w"] + item["carry_w"]

    def count_activity(self, produced, came_in, request):
        for p in came_in:
            self.cat_chars[p["cat"]] += p["chars"]
            self.cat_count[p["cat"]] += 1
            if p["cat"] in (IN_GOAL, IN_RESUME):
                self.markers.append({"t": request["t"], "call": request["call"],
                                     "kind": "auto_turn" if p["cat"] == IN_GOAL else "resume",
                                     "label": excerpt(p.get("excerpt"), 60)})
            if p["cat"].startswith("shell:"):
                self.shell[p["cat"]]["outputs"] += 1
                self.shell[p["cat"]]["chars"] += p["chars"]
            if p["cat"] == WEB:
                self.web["result_chunks"] += 1
                self.web["result_chars"] += p["chars"]
                if p.get("unknown_size"):
                    self.web["results_unknown_size"] += 1
        for p in produced:
            self.cat_chars[p["cat"]] += p["chars"]
            self.cat_count[p["cat"]] += 1
            if p["cat"] == OUT_WEB:
                options = p.get("info") or {}
                self.web["calls"] += 1
                for key in ("search", "open", "find", "click"):
                    self.web[key] += options.get(key, 0)
                self.web_lengths[options.get("length") or "default"] += 1
                self.markers.append({"t": request["t"], "kind": "web", "call": request["call"],
                                     "label": excerpt(p.get("excerpt"), 80)})
            if p.get("solution"):
                self.markers.append({"t": request["t"], "kind": "solution_write",
                                     "call": request["call"],
                                     "label": excerpt(p.get("excerpt"), 80)})
            if p["cat"] == OUT_FINAL:
                self.markers.append({"t": request["t"], "kind": "final_answer",
                                     "call": request["call"],
                                     "label": excerpt(p.get("excerpt"), 80)})


def split(total, weights):
    """total split over [(category, weight)] in proportion (merged by category)."""
    found = defaultdict(float)
    weights = [(c, w) for c, w in weights if w > 0]
    mass = sum(w for _, w in weights)
    if not total or mass <= 0:
        return found
    for category, weight in weights:
        found[category] += total * weight / mass
    return found


def distribute(total, parts):
    """New-content tokens over the parts that came in: parts of known size in proportion to their
    estimated tokens (scaled down if they exceed the total), the rest to parts of unknown size
    (web results the app-server does not record), else to the known parts."""
    found = defaultdict(float)
    if total <= 0:
        return found
    known = [(p["cat"], est_part(p)) for p in parts if not p.get("unknown_size")]
    unknown = [p["cat"] for p in parts if p.get("unknown_size")]
    mass = sum(w for _, w in known)
    if unknown:
        given = min(mass, total)
        for category, value in split(given, known).items():
            found[category] += value
        rest = total - given
        for category in unknown:
            found[category] += rest / len(unknown)
        return found
    if mass <= 0:
        found[UNATTRIBUTED] += total
        return found
    for category, value in split(total, known).items():
        found[category] += value
    return found


def summarize_parts(parts, top=6):
    by = defaultdict(lambda: [0, 0])
    for p in parts:
        by[p["cat"]][0] += 1
        by[p["cat"]][1] += p["chars"]
    ranked = sorted(by.items(), key=lambda kv: -kv[1][1])
    return [{"cat": c, "n": n, "chars": chars, "tokens_est": round(est_part({"cat": c,
                                                                              "chars": chars}))}
            for c, (n, chars) in ranked[:top]]


def best_excerpt(parts):
    best = max((p for p in parts if p.get("chars")), key=lambda p: p["chars"], default=None)
    if best is None:
        return ""
    return f"[{best['cat']}] {best.get('excerpt', '')}"


# --- The episode ------------------------------------------------------------------------------

THREAD_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")  # as runtime.PLAIN_THREAD


def codex_home_of(codex_home):
    """The Codex home whose sessions are read when a call folder has no copy: the given one, else
    $CODEX_HOME, else ~/.codex."""
    if codex_home:
        return Path(codex_home).expanduser()
    if os.environ.get("CODEX_HOME"):
        return Path(os.environ["CODEX_HOME"]).expanduser()
    return Path.home() / ".codex"


def rollout_candidates(members, thread, codex_home):
    """The session files of a thread, the largest first: the runner's copies in its call folders
    (rollout.jsonl) and the thread's file in the Codex home (sessions/, then archived_sessions/),
    ranked together (a copy made when an earlier call of the thread ended holds less than the
    file the thread's latest call left). Each is ("copy" | "codex_home", path)."""
    sized = []
    for call in members:
        path = Path(call["folder"]) / ROLLOUT_COPY
        if path.is_file():
            sized.append((path.stat().st_size, 1, str(path), "copy", path))
    if thread and THREAD_NAME.fullmatch(thread):
        home = codex_home_of(codex_home)
        for pattern, where in ((f"*/*/*/rollout-*-{thread}.jsonl", "sessions"),
                               (f"rollout-*-{thread}.jsonl", "archived_sessions")):
            try:
                found = sorted(Path(home, where).glob(pattern))
            except OSError:
                continue
            for path in found:
                if path.is_file():
                    sized.append((path.stat().st_size, 0, str(path), "codex_home", path))
    # Largest first; at an equal size the call folder's copy (the records) before the home.
    return [(where, path) for _, _, _, where, path in sorted(sized, reverse=True)]


def own_usage(call_dir):
    """(the main agent's counts, the sub-agents' counts, partial) of a call's usage.json, in the
    profile's inclusive names; Claude Code's records are read too."""
    records = read_json(Path(call_dir) / "usage.json", [])
    total = {key: 0 for key in ("input", "cached", "cache_write", "output", "reasoning")}
    sub = dict(total)
    partial = False
    for record in records if isinstance(records, list) else []:
        if not isinstance(record, dict):
            continue
        partial = partial or bool(record.get("partial"))
        if isinstance(record.get("usage"), dict):  # Claude Code: {"usage": {...}, ...}
            usage = record["usage"]
            cached = count(usage.get("cache_read_input_tokens"))
            written = count(usage.get("cache_creation_input_tokens"))
            details = usage.get("output_tokens_details")
            thinking = count(details.get("thinking_tokens")) if isinstance(details, dict) else 0
            add_usage(total, {"input": count(usage.get("input_tokens")) + cached + written,
                              "cached": cached, "cache_write": written,
                              "output": count(usage.get("output_tokens")),
                              "reasoning": min(thinking, count(usage.get("output_tokens")))})
            continue
        add_usage(sub if record.get("sub_agent") else total, codex_usage(record))
    return total, sub, partial


def journal_tokens(entry):
    """The token categories the runner's journal (state.json) holds for a call, or None."""
    usage = entry.get("usage") if isinstance(entry, dict) else None
    if not isinstance(usage, dict) or not any(count(usage.get(k)) for k in TOKEN_KEYS):
        return None
    return {key: count(usage.get(key)) for key in TOKEN_KEYS}


def load_calls(solver):
    state = read_json(solver / "state.json", {}) or {}
    state = state if isinstance(state, dict) else {}
    calls = []
    listed = {c.get("dir"): c for c in state.get("calls") or [] if isinstance(c, dict)}
    folders = sorted(p.name for p in solver.glob("call-*") if p.is_dir())
    for name in sorted({*folders, *(key for key in listed if isinstance(key, str))}):
        folder = solver / name
        entry = listed.get(name, {})
        request = read_json(folder / "request.json", {}) or {}
        request = request if isinstance(request, dict) else {}
        goal = read_json(folder / "goal.json", {}) or {}
        goal = goal if isinstance(goal, dict) else {}
        turns = list(read_jsonl(folder / "turns.jsonl"))
        model = request.get("model") if isinstance(request.get("model"), dict) else {}
        session = request.get("session") if isinstance(request.get("session"), dict) else {}
        thread = entry.get("thread_id") or goal.get("thread_id") or session.get("id")
        if not thread:
            for event in read_jsonl(folder / "stdout.jsonl"):
                if event.get("type") == "thread.started":
                    thread = event.get("thread_id")
                    break
        start = mtime(folder / "request.json") or mtime(folder / "prompt.txt")
        end = max(filter(None, [mtime(folder / n) for n in ("usage.json", "process.json",
                                                              "stdout.jsonl")]), default=None)
        process = read_json(folder / "process.json", {}) or {}
        call = {
            "call": name, "folder": folder, "entry": entry, "request": request, "goal": goal,
            "turns": turns, "model": model, "thread": thread if isinstance(thread, str) else None,
            "is_goal": bool(entry.get("goal", bool(goal))),
            "start": start, "end": end,
            "process": process if isinstance(process, dict) else {},
            "weights": weights_of(model),
        }
        observed = read_json(folder / "observer.json", {}) or {}
        observed = observed if isinstance(observed, dict) else {}
        observed_threads = observed.get("threads")
        if observed.get("version") == 1:
            # The observer's verdict on its whole process: partial (not certified), or stopped by
            # the run's pause and certified up to the stop (a request in flight may be missing),
            # the turns Codex gave up on for a transient provider error, and Codex's retries.
            failures, retries = observed.get("provider_failures"), observed.get("retries")
            call.update(observed=True, observer_partial=observed.get("partial") is not False,
                        pause_stopped=isinstance(observed.get("stopped_by_pause"), dict),
                        provider_failures=[f for f in failures if isinstance(f, dict)]
                        if isinstance(failures, list) else [],
                        retries=len(retries) if isinstance(retries, list) else 0,
                        model_work=observed.get("model_work"))
        if observed.get("version") == 1 and isinstance(observed_threads, list) and observed_threads:
            # A real CLI process can serve several roots and their descendants. Its usage.json
            # is the process aggregate; the observer's private per-thread records replace it
            # here, so children and their compactions are neither omitted nor counted twice.
            expanded = []
            for about in observed_threads:
                if not isinstance(about, dict) or not isinstance(about.get("id"), str):
                    continue
                thread_id = about["id"]
                relative = about.get("folder")
                if (not isinstance(relative, str) or relative != f"threads/{thread_id}"
                        or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}", thread_id)):
                    continue
                thread_folder = folder / relative
                thread_request = read_json(thread_folder / "request.json", {}) or {}
                thread_goal = read_json(thread_folder / "goal.json", {}) or {}
                expanded.append({**call, "call": f"{name}/{thread_id}", "folder": thread_folder,
                    "thread": thread_id, "entry": {"state": entry.get("state")},
                    "request": thread_request, "goal": thread_goal, "turns": [],
                    "start": about.get("started", start), "end": about.get("ended", end),
                    "observed_response_ids": about.get("response_ids") or [],
                    "observer_call": name, "launch_folder": folder})
            calls.extend(expanded or [call])
        else:
            calls.append(call)
    return state, calls


def call_options(call):
    """What a call ran with: its model's settings as request.json has them (with the call's own
    options laid over them), the options the harness asked for (call_options) and the Codex
    settings they set (applied_settings)."""
    model, request = call["model"], call["request"]
    overrides = request.get("requested_overrides") or {}
    applied = request.get("applied_settings") if isinstance(request.get("applied_settings"),
                                                            dict) else None
    return {
        "model": model.get("model"),
        "effort": model.get("effort"),
        "reasoning_summary": model.get("reasoning_summary"),
        "web_search": model.get("web_search"),
        "compact_tokens": model.get("compact_tokens"),
        "tools": model.get("tools"),
        "transport": request.get("transport") or ("app-server" if call["is_goal"] else "exec"),
        "fast": request.get("fast"),
        "call_options": shown_options(request.get("call_options")),
        "applied_settings": applied,
        "overrides": {k: v for k, v in overrides.items() if isinstance(k, str)
                      and k.startswith(("model_", "web_search", "features.", "tools.", "agents",
                                        "tool_output", "developer_instructions"))},
    }


def shown_options(options):
    """A call's own options for the records: long texts as their length."""
    if not isinstance(options, dict) or not options:
        return None
    return {key: (f"<text, {len(value)} characters>" if isinstance(value, str)
                  and len(value) > 80 else value) for key, value in options.items()}


def options_words(options):
    """The options of a call in a few words: "effort low, verbosity low" (texts by length)."""
    shown = shown_options(options) or {}
    return ", ".join(f"{key} {value}" for key, value in sorted(shown.items())) or "-"


BUILT_IN = "built-in"  # a route: Codex's own endpoint (no openai_base_url)


def resumed_from_of(call):
    """The call this one resumed, as the runner recorded it (state.json, request.json or goal.json
    "resumed_from": a Continue after a pause, or a retry after a provider failure), or None."""
    for record in (call["entry"], call["request"], call["goal"]):
        value = record.get("resumed_from") if isinstance(record, dict) else None
        if isinstance(value, str) and value:
            return value
    return None


def override_value(text):
    """The value of a -c key=value override (TOML: a quoted string, mostly), as text."""
    try:
        return str(tomllib.loads(f"value = {text.strip()}")["value"])
    except (tomllib.TOMLDecodeError, KeyError):
        return text.strip().strip("\"'")


def route_of(call):
    """Where a call sent its model requests: its base URL, other provider's name, or BUILT_IN.
    Prefer launch.json's recorded route. Older exec calls ignore user config and use their
    command or recorded environment. None when unknown: no launch record, or a goal call
    launched before routes were recorded (its server read config.toml, which may have changed)."""
    # a thread of a real CLI process (cli_calls): its process's launch.json, in the call's folder
    launch = read_json((call.get("launch_folder") or call["folder"]) / "launch.json", None)
    if not isinstance(launch, dict):
        return None
    if isinstance(launch.get("route"), dict):
        route = launch["route"]
        base = route.get("openai_base_url")
        if isinstance(base, str) and base.strip():
            return base.strip()
        provider = route.get("provider")
        return str(provider) if provider and provider != "openai" else BUILT_IN
    if call["is_goal"]:
        return None
    command = launch.get("command") if isinstance(launch.get("command"), list) else []
    overrides = {}
    for index, argument in enumerate(command):
        value = None
        if argument in ("-c", "--config") and index + 1 < len(command):
            value = command[index + 1]
        elif isinstance(argument, str) and argument.startswith("--config="):
            value = argument.split("=", 1)[1]
        if isinstance(value, str):
            key, _, literal = value.partition("=")
            if literal.strip():
                overrides[key.strip()] = override_value(literal)
    provider = overrides.get("model_provider")
    if provider and provider != "openai":
        return overrides.get(f"model_providers.{provider}.base_url") or provider
    if overrides.get("openai_base_url"):
        return overrides["openai_base_url"]
    request = call.get("request") or {}
    environment = request.get("environment") if isinstance(request, dict) else None
    base = environment.get("OPENAI_BASE_URL") if isinstance(environment, dict) else None
    if isinstance(base, str) and base.strip():
        return base.strip()
    return BUILT_IN


def plan_readings(call, info):
    """How many of a call's token counts came back with the account's usage limits and how many
    without ({"with", "without"}), from its thread's session file; None without one."""
    readings = info.get("limit_readings") if isinstance(info, dict) else None
    if readings is None:
        return None
    begin, end = (call["start"] or 0) - 5, (call["end"] or 9e12) + 5
    inside = [flag for at, flag in readings if begin <= at <= end]
    return {"with": sum(1 for flag in inside if flag),
            "without": sum(1 for flag in inside if not flag)}


def interruptions_of(calls, requests):
    """One row per call that resumed an earlier call (see weighted_real at the top of this file),
    with what its first request cost on top because of the interruption: the tokens it re-read
    fresh that it would have found cached without it, at the fresh minus the cached weight.
    `requests`: the episode's numbered requests (build's `mine`). Thread order comes from the
    engine's `i`, since timestamps may be missing. Returns (rows, the exact weighted total)."""
    rows, total = [], 0.0
    for call in calls:
        source = resumed_from_of(call)
        if not source:
            continue
        own = sorted((r for r in requests if r["call"] == call["call"]), key=lambda r: r["i"])
        row = {"call": call["call"], "resumed_from": source, "requests": len(own),
               "request": None, "weighted": 0.0}
        rows.append(row)
        if not own:  # a retry that failed, or was paused, before its first request
            continue
        first = own[0]
        thread = sorted((r for r in requests if r.get("thread") == first.get("thread")),
                        key=lambda r: r["i"])
        before = [r for r in thread if r["i"] < first["i"]]
        if first.get("start") == "session":
            # A new session (the thread was gone): nothing cached was lost. (The work of the
            # earlier session is lost with it; that is not counted out.)
            expected = first["cached_input"]
            row["note"] = "a new session"
        elif first.get("start") == "after compaction":
            # Right after a compaction a request finds only the system prefix cached: what the
            # thread's other such requests found.
            usual = sorted(r["cached_input"] for r in thread
                           if r is not first and r.get("start") == "after compaction")
            expected = usual[len(usual) // 2] if usual else first["cached_input"]
        elif before:
            expected = min(first["context"], before[-1]["context"])
        else:
            expected = first["cached_input"]
        extra = min(max(expected - first["cached_input"], 0), first["fresh_input"])
        w = weights_for(first, calls)
        weighted = extra * (w["fresh_input"] - w["cached_input"])
        total += weighted
        row.update(request=first["n"], kind=first["kind"], t=first["t"],
                   gap_seconds=first.get("gap"), context=first["context"],
                   cached=first["cached_input"], expected_cached=round(expected),
                   extra_tokens=round(extra), weighted=round(weighted, 1))
    return rows, total


def build(solver, codex_home=None, source="auto", top=10):
    """The whole profile of one episode (a dict; token_profile.json holds it). Raises on what it
    cannot read at all: profile_episode turns that into {"ok": false}."""
    solver = Path(solver)
    state, calls = load_calls(solver)
    result = read_json(solver / "result.json", {}) or {}
    result = result if isinstance(result, dict) else {}
    threads = defaultdict(list)
    for call in calls:
        if call["thread"]:
            threads[call["thread"]].append(call)
    requests, items, markers, notes = [], [], [], []
    cat_tokens, cat_chars, cat_count = Counter(), Counter(), Counter()
    web, web_lengths, shell, tools = Counter(), Counter(), defaultdict(Counter), Counter()
    sources = {}
    for thread, members in threads.items():
        members.sort(key=lambda c: c["start"] or 0)
        turn_owner = {}
        for call in members:
            for turn in call["goal"].get("turns") or []:
                if isinstance(turn, dict) and turn.get("id"):
                    turn_owner[turn["id"]] = call["call"]
            for turn in call["turns"]:
                if turn.get("turn_id"):
                    turn_owner.setdefault(turn["turn_id"], call["call"])
        windows = [(c["call"], (c["start"] or 0) - 5, (c["end"] or 9e12) + 5) for c in members]

        claimed = [0]  # requests that no call's time window held

        def call_of(turn, at, owner=turn_owner, windows=windows, members=members,
                    claimed=claimed):
            if turn in owner:
                return owner[turn]
            if len(members) == 1:
                return members[0]["call"]
            for name, begin, end in windows:
                if at is not None and begin <= at <= end:
                    return name
            # No window holds it: the latest call that had started by then (a request before
            # the thread's first call of this episode stays out: it belongs to an earlier one).
            earlier = [name for name, begin, _ in windows if at is not None and begin <= at]
            if earlier:
                claimed[0] += 1
                return earlier[-1]
            return None

        resume_texts = [t.get("text", "") for c in members for t in c["turns"]
                        if t.get("source") == "resume"]
        events, info, empty = [], {"source": "usage"}, None
        if source in ("auto", "rollout"):
            for where, path in rollout_candidates(members, thread, codex_home):
                found, found_info = rollout_events(path, thread, resume_texts)
                if has_requests(found):
                    events, info = found, {**found_info, "where": where}
                    break
                empty = empty or {**found_info, "where": where}
        if not events and source in ("auto", "appserver"):
            paths = [c["folder"] / "appserver.jsonl" for c in members
                     if (c["folder"] / "appserver.jsonl").is_file()]
            if paths:
                turn_sources = {t.get("turn_id"): t.get("source") for c in members
                                for t in c["turns"]}
                found, found_info = appserver_events(paths, thread, turn_sources)
                if has_requests(found):
                    events, info = found, found_info
        if not events and empty and all(c.get("observed") and not c.get("observer_partial")
                                        for c in members):
            # Its CLI observers certified the thread, whose session file holds no request (a
            # pause or a failure before its first response): a certain zero, not missing usage.
            info = empty
        elif not events:
            notes.append(f"thread {thread[:8]}: no session file and no server log with its "
                         "requests: its calls are counted from usage.json, not attributed")
        observed_members = [c for c in members if "observed_response_ids" in c]
        if observed_members:
            owners = {}
            for member in observed_members:
                for response in member["observed_response_ids"]:
                    if response in owners and owners[response] != member["call"]:
                        notes.append(f"response {response}: two CLI invocations claim its usage")
                        member["observer_partial"] = True
                        for other in observed_members:
                            if other["call"] == owners[response]:
                                other["observer_partial"] = True
                    else:
                        owners[response] = member["call"]
            for event in events:
                if event.get("ev") == "usage":
                    event["observed_call"] = owners.get(event.get("response"))
        engine = Profile(members[0]["weights"], call_of).run(events)
        if claimed[0]:
            notes.append(f"thread {thread[:8]}: {claimed[0]} request(s) outside every call's "
                         "time window were given to the latest call that had started by then")
        sources[thread] = info
        for request in engine.requests:
            request["thread"] = thread
        requests.extend(engine.requests)
        items.extend(engine.items)
        markers.extend(engine.markers)
        cat_tokens.update(engine.cat_tokens)
        cat_chars.update(engine.cat_chars)
        cat_count.update(engine.cat_count)
        web.update(engine.web)
        web_lengths.update(engine.web_lengths)
        tools.update(engine.tools)
        for key, value in engine.shell.items():
            shell[key].update(value)
    # The requests of the episode: those of its calls (a thread's history before an episode's
    # first call, if any, only fed the ledger).
    names = {c["call"] for c in calls}
    mine = [r for r in requests if r["call"] in names]
    mine.sort(key=lambda r: (r["t"] or 0))
    for index, request in enumerate(mine, 1):
        request["n"] = index
    launched = state.get("launched_at") or (mine[0]["t"] if mine else None)
    # The books: each request's own attribution (exact: it adds up to its weighted tokens), and
    # for a call without requests (no session file) its usage.json split by token kind.
    books = defaultdict(float)
    for request in mine:
        for key, value in request["raw"].items():
            books[key] += value
    call_rows, usage_only = [], []
    for call in calls:
        own = [r for r in mine if r["call"] == call["call"]]
        counted = [r for r in own if r["counted"]]
        compaction = [r for r in own if r["kind"] == "compaction"]
        weights = call["weights"]
        total = {k: sum(r[k] for r in counted) for k in TOKEN_KEYS}
        hidden_tokens = {k: sum(r[k] for r in compaction) for k in TOKEN_KEYS}
        usage_json, sub, partial = own_usage(call["folder"])
        expected = categories_of(usage_json)
        # Codex of a provider of its own (an API route) compacts with an ordinary request and
        # reports it with the others (the login's Codex leaves its compaction requests out): when
        # what it reported is exactly these requests, its compaction requests included, they are
        # counted (weighted_counted, the token limit), not hidden; weighted_all is the same.
        reported = bool(any(hidden_tokens.values()) and all(
            expected.get(k, 0) == total[k] + hidden_tokens[k] for k in TOKEN_KEYS))
        if reported:
            total = {k: total[k] + hidden_tokens[k] for k in TOKEN_KEYS}
            reported_compaction = weigh(hidden_tokens, weights)
            hidden_tokens = {k: 0 for k in TOKEN_KEYS}
        else:
            reported_compaction = 0.0
        thread_info = sources.get(call["thread"], {}) if call["thread"] else {}
        source_name = thread_info.get("source", "usage") if call["thread"] else "none"
        if not own and source_name not in ("usage", "none") and any(expected.values()):
            notes.append(f"{call['call']}: none of its requests is in its thread's "
                         f"{source_name} source, but its usage.json has tokens: counted from "
                         "usage.json")
        if (source_name in ("usage", "none") or (not own and thread_info.get("source") is None)
                or (not own and any(expected.values()))):
            source_name = "usage" if call["thread"] else "none"
            fallback = expected if any(expected.values()) else (
                journal_tokens(call["entry"]) or zero_tokens())
            total = dict(fallback)
            usage_only.append((call, total))
            if (source_name == "usage" and call.get("observed") and not call.get("observer_partial")
                    and call.get("model_work") is False
                    and "observed_response_ids" in call and not call["observed_response_ids"]
                    and not any(total.values())):
                # Its CLI observer certified the process, which asked for no model work, and saw
                # no response on this thread: the thread was opened but stopped (a pause) before
                # its first request, so Codex had not written its session file yet (0.160.0
                # writes it at the first goal/set). A certain zero with nothing to cover, as when
                # that file exists but holds no request. With model work it stays uncertain.
                source_name = "none"
        contexts = [r["context"] for r in counted]
        row = {
            "call": call["call"],
            "goal": call["is_goal"],
            "state": call["entry"].get("state"),
            "resumed_from": resumed_from_of(call),
            "thread": call["thread"],
            "options": call_options(call),
            "route": route_of(call),
            "plan_usage_readings": plan_readings(call, thread_info),
            "source": source_name,
            "requests": len(counted),
            "compactions": len(compaction) or sum(
                1 for m in markers if m["kind"] == "compaction" and m.get("call") == call["call"]),
            "goal_json_compactions": call["goal"].get("compactions"),
            "turns": len(call["goal"].get("turns") or []) or None,
            "auto_turns": sum(1 for t in call["goal"].get("turns") or []
                              if isinstance(t, dict) and t.get("trigger") == "auto"),
            "tokens": {**total, "weighted": round(weigh(total, weights), 1)},
            "weighted_exact": weigh(total, weights),
            "compaction_requests_not_counted": {**hidden_tokens,
                                                "weighted": round(weigh(hidden_tokens,
                                                                        weights), 1)},
            "compaction_exact": weigh(hidden_tokens, weights),
            "compaction_reported_weighted": round(reported_compaction, 1),
            "usage_json": {**expected, "weighted": round(weigh(expected, weights), 1),
                           "partial": partial},
            "sub_agents": categories_of(sub) if any(sub.values()) else None,
            "wall_seconds": round(call["process"].get("elapsed_seconds") or 0, 1) or None,
            "mean_context": round(sum(contexts) / len(contexts)) if contexts else None,
            "max_context": max(contexts) if contexts else None,
            "cache_hit": round(total["cached_input"] / max(sum(r["context"] for r in counted), 1),
                               3) if counted else None,
        }
        if row["sub_agents"]:
            row["sub_agents"]["weighted"] = round(weigh(row["sub_agents"], weights), 1)
            usage_only.append((call, row["sub_agents"]))
        call_rows.append(row)
    for call, tokens in usage_only:  # what has no requests: split by token kind only
        w = call["weights"]
        books[(REASONING, "output")] += tokens["reasoning"] * w["output"]
        books[(OUT_OTHER, "output")] += tokens["output"] * w["output"]
        books[(UNKNOWN_INPUT, "fresh")] += tokens["fresh_input"] * w["fresh_input"]
        books[(UNKNOWN_INPUT, "cached")] += tokens["cached_input"] * w["cached_input"]
        books[(UNKNOWN_INPUT, "write")] += tokens["cache_write"] * w["cache_write"]
    # Totals.
    counted_weighted = sum(r["weighted_exact"] for r in call_rows) + sum(
        weigh(r["sub_agents"], next(c["weights"] for c in calls if c["call"] == r["call"]))
        for r in call_rows if r["sub_agents"])
    compaction_weighted = sum(r["compaction_exact"] for r in call_rows)
    reported_compaction_total = sum(r.get("compaction_reported_weighted") or 0.0 for r in call_rows)
    weighted_all = counted_weighted + compaction_weighted
    attributed = sum(books.values())
    categories = {}
    for category in ORDER:
        modes = {m: books.get((category, m), 0.0) for m in MODES}
        value = sum(modes.values())
        if abs(value) < 0.05 and not cat_tokens.get(category):
            continue
        categories[category] = {
            "weighted": round(value, 1),
            "share": round(value / weighted_all, 4) if weighted_all else None,
            **{m: round(v, 1) for m, v in modes.items() if abs(v) >= 0.05},
            "tokens_entered": round(cat_tokens.get(category, 0)),
            "items": cat_count.get(category, 0),
            "chars": cat_chars.get(category, 0),
            "counted_by_codex": category != COMPACT_REQ or reported_compaction_total > 0,
        }
    groups = {}
    for name, key, members in GROUPS:
        modes = {m: sum(books.get((c, m), 0.0) for c in members) for m in MODES}
        value = sum(modes.values())
        groups[key] = {"name": name, "weighted": round(value, 1),
                       "share": round(value / weighted_all, 4) if weighted_all else 0.0,
                       **{m: round(v, 1) for m, v in modes.items() if abs(v) >= 0.05}}
    usage_total = {k: sum(r["tokens"][k] + (r["sub_agents"] or {}).get(k, 0)
                         for r in call_rows) for k in TOKEN_KEYS}
    interruptions, interruption_weighted = interruptions_of(calls, mine)
    totals = {
        **usage_total,
        "weighted_real": round(weighted_all - interruption_weighted, 1),
        "interruption_weighted": round(interruption_weighted, 1),
        "interruptions": len(interruptions),
        "weighted_all": round(weighted_all, 1),
        "weighted": round(counted_weighted, 1),  # = weighted_counted
        "compaction_requests_not_counted_weighted": round(compaction_weighted, 1),
        # the compaction requests Codex reported (an API route), counted in "weighted" already
        "compaction_reported_weighted": round(reported_compaction_total, 1),
        "attributed_weighted": round(attributed, 1),
        "requests": sum(r["requests"] for r in call_rows),
        "compactions": sum(r["compactions"] for r in call_rows),
        "calls": len(calls),
        "active_seconds": state.get("active_seconds") or result.get("seconds"),
    }
    counted_requests = [r for r in mine if r["counted"]]
    if counted_requests:
        totals["mean_context"] = round(sum(r["context"] for r in counted_requests)
                                       / len(counted_requests))
        totals["max_context"] = max(r["context"] for r in counted_requests)
        totals["weighted_per_request"] = round(
            sum(weigh(categories_of({"input": r["context"], "cached": r["cached_input"],
                                     "cache_write": r["cache_write"],
                                     "output": r["output"] + r["reasoning"],
                                     "reasoning": r["reasoning"]}), weights_for(r, calls))
                for r in counted_requests) / len(counted_requests), 1)
        totals["cache_hit"] = round(sum(r["cached_input"] for r in counted_requests)
                                    / max(sum(r["context"] for r in counted_requests), 1), 3)
    # Effective weight of a reasoning token: everything reasoning cost / reasoning tokens.
    reasoning_tokens = sum(r["reasoning"] for r in mine)
    if reasoning_tokens and REASONING in categories:
        reasoning_cost = sum(value for (category, _), value in books.items()
                             if category == REASONING) - sum(
            tokens["reasoning"] * call["weights"]["output"] for call, tokens in usage_only)
        totals["reasoning_effective_weight"] = round(reasoning_cost / reasoning_tokens, 2)
    # Top requests and items.
    top_requests = sorted(counted_requests, key=lambda r: -r["weighted"])[:top]
    for item in items:
        item.setdefault("carry_w", 0.0)
        item.setdefault("total_w", item["fresh_w"] + item["output_w"] + item["carry_w"])
    inputs = sorted((i for i in items if i["kind"] == "input" and i["call"] in names),
                    key=lambda i: -i["total_w"])[:top]
    produced = sorted((i for i in items if i["kind"] == "produced" and i["call"] in names),
                      key=lambda i: -i["total_w"])[:top]
    # Timeline.
    cumulative, cumulative_all, timeline = 0.0, 0.0, []
    for request in mine:
        if request["counted"]:
            cumulative += request["weighted"]
        cumulative_all += request["weighted"]
        timeline.append([round((request["t"] or 0) - (launched or 0), 1), round(cumulative),
                         round(cumulative_all), request["context"], request["n"],
                         request["kind"][0]])
    marks = []
    for marker in sorted(markers, key=lambda m: m["t"] or 0):
        if marker.get("call") not in names and marker["kind"] != "compaction":
            continue
        before = [r for r in mine if r["counted"] and (r["t"] or 0) <= (marker["t"] or 0)]
        marks.append({"t": round((marker["t"] or 0) - (launched or 0), 1), "kind": marker["kind"],
                      "call": marker.get("call"), "label": marker["label"],
                      "cum_weighted": round(sum(r["weighted"] for r in before))})
    # Which call's answer the harness returned, and each call's share.
    returned = returned_call(solver, calls)
    for row in call_rows:
        whole = row["weighted_exact"] + row["compaction_exact"]
        row["share"] = round(whole / weighted_all, 4) if weighted_all else None
        row["returned"] = row["call"] == returned
    reconciliation = reconcile(state, result, call_rows, sources, counted_weighted)
    for row in call_rows:
        del row["weighted_exact"], row["compaction_exact"]
    profile = {
        "version": VERSION,
        "episode": str(solver),
        "status": result.get("status") or state.get("status"),
        "launched_at": launched,
        "weights": {c["call"]: c["weights"] for c in calls},
        "chars_per_token": CHARS_PER_TOKEN,
        "sources": {thread[:8]: {k: v for k, v in info.items()
                                 if k not in ("turns", "limit_readings")}
                    for thread, info in sources.items()},
        "totals": totals,
        "groups": groups,
        "categories": categories,
        "calls": call_rows,
        "interruptions": interruptions,
        "routes": dict(Counter(row["route"] or "not recorded" for row in call_rows)),
        "web": {**dict(web), "response_length": dict(web_lengths),
                "weighted": round(categories.get(WEB, {}).get("weighted", 0.0)
                                  + categories.get(OUT_WEB, {}).get("weighted", 0.0), 1)},
        "shell": {k: dict(v, weighted=categories.get(k, {}).get("weighted", 0.0))
                  for k, v in shell.items()},
        "tools_called": dict(tools),
        "top_requests": [request_row(r) for r in top_requests],
        "top_inputs": [item_row(i) for i in inputs],
        "top_produced": [item_row(i) for i in produced],
        "timeline": {"columns": ["t_seconds", "cum_weighted_counted", "cum_weighted_all",
                                 "context", "request", "kind"],
                     "rows": timeline, "markers": marks},
        "requests": [request_row(r, full=True) for r in mine],
        "reconciliation": reconciliation,
        "notes": notes,
        "returned_call": returned,
    }
    profile["accounting"] = accounting_of(profile, calls)
    profile["summary"] = summary_of(profile)
    profile["highlights"] = highlights(profile)
    return profile


def weights_for(request, calls):
    """The weights of the call a request belongs to (the first call's when it has none)."""
    for call in calls:
        if call["call"] == request.get("call"):
            return call["weights"]
    return calls[0]["weights"] if calls else dict(DEFAULT_WEIGHTS)


def accounting_of(profile, calls):
    """Separate source coverage and reconciled client telemetry from billing certainty.

    The session file cannot recover usage a disconnected provider never reported. Keep the
    measured totals, and identify the calls that need that qualification instead of silently
    treating an empty failed attempt as a verified zero-cost request.
    """
    reconciliation = profile["reconciliation"]
    run = reconciliation["run"]
    reconciled = reconciliation["all_calls_match"] and all(
        value is None or abs(value) < 0.15 for value in
        (run["profile_minus_state"], run["profile_minus_result"]))
    reconciled = reconciled and all(
        not any((row["state_json_minus_usage_json"] or {}).values())
        for row in reconciliation["calls"])
    by_name = {row["call"]: row for row in profile["calls"]}
    mismatches = {row["call"] for row in reconciliation["calls"] if not row["match"]}
    uncertain, pause_stopped, provider_failed, retries = [], set(), set(), {}
    for call in calls:
        row = by_name[call["call"]]
        reasons = []
        # A CLI whose observer certified it (a pause may have stopped it, or Codex may have given
        # up on a turn for a transient provider error: then every response up to the stop or the
        # failure, and these are counted apart, pause_stopped_calls and provider_failed_turns).
        certified = call.get("observed") and not call.get("observer_partial")
        process = call.get("observer_call") or call["call"]  # its threads share its observer
        retries[process] = call.get("retries") or 0
        if certified and call.get("pause_stopped"):
            pause_stopped.add(process)
        if certified:
            provider_failed.update(f"{process}: {failure.get('thread')}/{failure.get('turn')}"
                                   for failure in call.get("provider_failures") or [])
        if row["state"] in ("running", "started", "starting"):
            reasons.append("call still running; usage is a snapshot")
        if not (certified and (call.get("pause_stopped") or call.get("provider_failures"))) and (
                read_json(call["folder"] / "error.json") or row["state"] in (
                    "failed", "interrupted", "cancelled", "paused")):
            reasons.append("failed or interrupted request may have unreported server usage")
        if row["usage_json"]["partial"]:
            reasons.append("usage record is marked partial")
        if call.get("observer_partial"):
            reasons.append("CLI observer could not certify complete request coverage")
        # A certified CLI without a thread had nothing to cover: no source is needed.
        if row["source"] != "rollout" and not (certified and row["source"] == "none"):
            reasons.append("no request-level rollout coverage, including compaction")
        if row["sub_agents"]:
            reasons.append("sub-agent totals lack request-level rollout coverage")
        if call["call"] in mismatches:
            reasons.append("request totals differ from saved usage")
        source = profile["sources"].get((call["thread"] or "")[:8], {})
        if source.get("conflicting_usage_records"):
            reasons.append("duplicate response IDs have conflicting usage records")
        if reasons:
            uncertain.append({"call": call["call"], "reasons": reasons})
    running = profile.get("status") in ("running", "paused", "waiting")
    return {
        "reported_usage_reconciled": reconciled,
        "usage_may_be_missing": bool(uncertain or running or not reconciled),
        "uncertain_calls": uncertain,
        # Not usage_may_be_missing: certified up to the stop (the failure), though a request in
        # flight at the stop (the failed request) may be unrecorded (the digest says so).
        "pause_stopped_calls": len(pause_stopped),
        "pause_stopped": sorted(pause_stopped),
        "provider_failed_turns": len(provider_failed),
        "provider_failed": sorted(provider_failed),
        "retries": sum(retries.values()),  # Codex's own retries: notes
        "interruption_adjustment_estimated": bool(
            profile["totals"].get("interruption_weighted")),
        "measurement_basis": "provider-reported client telemetry; not a verified provider bill",
    }


def summary_of(profile):
    """What run_harness's output `profile` and result.json's "profile" hold (see the top)."""
    t, groups = profile["totals"], profile["groups"]
    total = t.get("weighted_all") or 0
    shares = {key: round(groups[key]["weighted"] / total, 4) if total else 0.0
              for key in SHARE_KEYS}
    counted = Counter(row["source"] for row in profile["calls"])
    complete = all(row["source"] == "rollout" and not row.get("sub_agents")
                   for row in profile["calls"]
                   if row["source"] != "none")
    accounting = profile.get("accounting") or {}
    return {
        "ok": True,
        "complete": complete,
        "reported_usage_reconciled": accounting.get("reported_usage_reconciled", False),
        "usage_may_be_missing": accounting.get("usage_may_be_missing", True),
        "pause_stopped_calls": accounting.get("pause_stopped_calls", 0),
        "provider_failed_turns": accounting.get("provider_failed_turns", 0),
        "retries": accounting.get("retries", 0),
        "interruption_adjustment_estimated": bool(t.get("interruption_weighted")),
        "weighted_real": t.get("weighted_real", t.get("weighted_all", 0.0)),
        "interruption_weighted": t.get("interruption_weighted", 0.0),
        "interruptions": t.get("interruptions", 0),
        "weighted_all": t.get("weighted_all", 0.0),
        "weighted_counted": t.get("weighted", 0.0),
        "compaction_weighted": t.get("compaction_requests_not_counted_weighted", 0.0),
        "requests": t.get("requests", 0),
        "compactions": t.get("compactions", 0),
        "calls": t.get("calls", 0),
        "shares": shares,
        "routes": sorted(profile.get("routes") or {}),
        "sources": dict(counted),
    }


def normalized(text):
    return " ".join((text or "").split())


def returned_call(solver, calls):
    """The call whose final message is the text the harness returned (proof.md, or the run's
    solution.md), when one matches it exactly or contains it, else None."""
    for candidate in (solver / "proof.md", solver.parent / "solution.md"):
        try:
            answer = normalized(candidate.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if not answer:
            continue
        found = None
        for call in calls:
            try:
                text = normalized((call["folder"] / "response.txt").read_text(
                    encoding="utf-8", errors="replace"))
            except OSError:
                continue
            if text and (text == answer or (len(answer) > 200 and answer in text)):
                found = call["call"]  # the last such call
        return found
    return None


def highlights(profile):
    """What stands out, in a few sentences with numbers, each with the levers that act on it.
    The levers are candidates for the proposer to test, not measured effects."""
    t, cats = profile["totals"], profile["categories"]
    total = t.get("weighted_all") or 0
    if not total:
        return []

    def weight(category, mode=None):
        row = cats.get(category, {})
        return row.get(mode, 0.0) if mode else row.get("weighted", 0.0)

    def share(*categories):
        return sum(weight(c) for c in categories) / total

    found = []
    requests = max(t.get("requests") or 0, 1)
    if t.get("interruption_weighted"):
        rows = [row for row in profile.get("interruptions") or [] if row.get("request")]
        found.append(
            f"Interruptions: {t['interruptions']} call(s) resumed after a pause or a provider "
            f"failure. Their first requests re-read {k(sum(r['extra_tokens'] for r in rows))} "
            f"tokens fresh that the cache would have held without the interruption: "
            f"{k(t.get('interruption_weighted'))} weighted "
            f"({pct((t.get('interruption_weighted') or 0) / total)}), not the harness's doing. "
            f"The run's cost, weighted_real = {k(t.get('weighted_real'))}, leaves them out.")
    routes = [r for r in profile.get("routes") or {} if r != "not recorded"]
    if len(routes) > 1:
        found.append(
            "Routes: the calls sent their requests different ways (" + ", ".join(
                f"{route}: {profile['routes'][route]} call(s)" for route in sorted(routes))
            + "). The cache, the limits and the account may differ between routes: these calls "
            "are not one measurement.")
    silent = [row["call"] for row in profile.get("calls") or []
              if (row.get("plan_usage_readings") or {}).get("without")
              and not row["plan_usage_readings"].get("with")]
    if silent:
        found.append(
            f"No usage limits came back with the token counts of {', '.join(silent)} (a proxy "
            "that does not pass them on?): while they ran, neither Codex nor the runner could "
            "see the account's usage limits.")
    if t.get("reasoning"):
        found.append(
            f"Reasoning: {pct(share(REASONING))} of the weighted tokens. {k(t['reasoning'])} "
            f"reasoning tokens over {t['requests']} requests ({k(t['reasoning'] / requests)} per "
            f"request); with its re-feeding as fresh input and its carrying, one reasoning token "
            f"cost {t.get('reasoning_effective_weight')}x a fresh input token. Levers: "
            f"{LEVERS['reasoning']}.")
    web = profile.get("web") or {}
    if web.get("calls") or web.get("result_chunks"):
        lengths = web.get("response_length") or {}
        per = web.get("result_chars", 0) / max(web.get("result_chunks", 1), 1)
        found.append(
            f"Web search: {pct(share(WEB, OUT_WEB))}. {web.get('calls', 0)} web__run calls "
            f"({web.get('search', 0)} queries, {web.get('open', 0)} page opens, "
            f"{web.get('find', 0)} finds; response_length " + (", ".join(
                f"{key} {value}" for key, value in lengths.items()) or "-") +
            f"); {web.get('result_chunks', 0)} results of {k(per)} characters on average, read "
            f"fresh once ({k(weight(WEB, 'fresh'))}) and carried in the context until the next "
            f"compaction ({k(weight(WEB, 'cached'))}). Levers: {LEVERS['web']}; the tool's "
            f"default response_length is \"short\".")
    interrupted_requests = {row["request"] for row in profile.get("interruptions") or []
                            if row.get("request") and row.get("extra_tokens", 0) > 0}
    other_requests = [r for r in profile.get("requests", [])
                      if r.get("n") not in interrupted_requests]
    interruption_misses = sum((r.get("attribution") or {}).get(f"{MISS}|fresh", 0.0)
                              for r in profile.get("requests", [])
                              if r.get("n") in interrupted_requests)
    miss_share = max(weight(MISS) - interruption_misses, 0.0) / total
    big = [r for r in other_requests if r.get("kind") == "model"
           and (r.get("miss") or 0) >= 5000]
    if big or miss_share >= 0.01:
        largest = max(big, key=lambda r: r["miss"], default=None)
        idle = max((r.get("idle") or 0 for r in big), default=0)
        found.append(
            f"Cache misses: {pct(miss_share)}" + (
                " outside interruption requests" if interrupted_requests else "") +
            f". {len(big)} requests re-read 5k or more tokens "
            f"of earlier context at the fresh price" + (
                f" (largest: request {largest['n']}, {k(largest['miss'])} tokens; the longest "
                f"idle before such a miss was {idle:.0f} s)" if largest else "") +
            f". Levers: {LEVERS['cache_misses']}.")
    if t.get("compactions"):
        hidden = t.get("compaction_requests_not_counted_weighted") or 0
        reported = t.get("compaction_reported_weighted") or 0
        cost = weight(COMPACT_REQ) or hidden + reported
        if reported and not hidden:
            counted = ("which Codex reports with the other requests (an API route: the token limit "
                       "counts them, as weighted_all does)")
        elif hidden and not reported:
            counted = ("which Codex does not report (the token limit does not count them; "
                       "weighted_all does)")
        else:
            counted = (f"{k(reported)} of them reported by Codex (counted by the token limit), "
                       f"{k(hidden)} not (weighted_all counts them all)")
        found.append(
            f"Compaction: {t['compactions']} compaction(s); reading the summaries back cost "
            f"{k(weight(COMPACT_READ))} ({pct(share(COMPACT_READ))}). The compaction requests "
            f"themselves cost {k(cost)} ({pct(cost / total)}), {counted}. Levers: "
            f"{LEVERS['compaction']}.")
    starts = [r["system_prefix"] for r in profile.get("requests", []) if r.get("system_prefix")]
    sessions = len(starts)
    if weight(SYSTEM):
        found.append(
            f"System prefix (Codex's instructions and tool definitions, about "
            f"{k(sum(starts) / max(sessions, 1))} tokens per new session, read fresh unless "
            f"another session had just cached it): "
            f"{pct(share(SYSTEM))} over {sessions} session(s) and {t['requests']} requests. "
            f"Levers: {LEVERS['system_prefix']}.")
    carried = sum(row.get("cached", 0.0) for row in cats.values())
    found.append(
        f"Carrying the context: cached input is {pct(carried / total)} of the weighted tokens "
        f"(mean context {k(t.get('mean_context'))} tokens, {k(t.get('weighted_per_request'))} "
        f"weighted per request). Everything that enters the context is paid again at the cached "
        f"price per later request until the next compaction.")
    writes = share(OUT_PATCH, OUT_FINAL, OUT_MESSAGE, OUT_SHELL, OUT_CODE)
    if writes >= 0.05:
        found.append(
            f"Visible output: {pct(writes)} (file writes {pct(share(OUT_PATCH))}, final answer "
            f"{pct(share(OUT_FINAL))}, commands and scripts {pct(share(OUT_SHELL))}, messages "
            f"{pct(share(OUT_MESSAGE))}). Output costs 5x; a file written and then read back "
            f"costs it twice. Levers: {LEVERS['output']}.")
    shell = share(SH_COMPUTE, SH_READ, SH_LIST, SH_WRITE, SH_OTHER)
    if shell >= 0.02:
        found.append(
            f"Shell outputs: {pct(shell)} (file reads {pct(share(SH_READ))}, python/compute "
            f"{pct(share(SH_COMPUTE))}). Levers: {LEVERS['shell']}; the max_output_tokens the "
            f"model gives exec_command.")
    if share(TOOL_OTHER) >= 0.01:
        found.append(
            f"get_goal/clock and other tool outputs: {pct(share(TOOL_OTHER))} (get_goal returns "
            f"the whole objective every time).")
    if share(UNKNOWN_INPUT) >= 0.01:
        found.append(
            f"Not attributed: {pct(share(UNKNOWN_INPUT))} is the input of calls whose session "
            f"file was not found (their reasoning and output are still counted as such).")
    marks = profile["timeline"]["markers"]
    first = next((m for m in marks if m["kind"] == "solution_write"), None)
    final = [m for m in marks if m["kind"] == "final_answer"]
    if first:
        found.append(
            f"The first write of a solution file came at {clock(first['t'])}, after "
            f"{k(first['cum_weighted'])} weighted ({pct(first['cum_weighted'] / total)} of the "
            f"run).")
    if profile.get("returned_call") and len(profile["calls"]) > 1:
        before = sum(c["tokens"]["weighted"] for c in profile["calls"]
                     if c["call"] < profile["returned_call"])
        own = next(c for c in profile["calls"] if c["call"] == profile["returned_call"])
        found.append(
            f"The returned text is {profile['returned_call']}'s final message; that call cost "
            f"{k(own['tokens']['weighted'])} ({pct(own.get('share'))}), the calls before it "
            f"{k(before)} ({pct(before / total)}).")
    elif final and len(profile["calls"]) > 1:
        found.append("No call's final message matches the returned text exactly.")
    return found


def request_row(r, full=False):
    row = {key: r.get(key) for key in ("n", "call", "kind", "t", "gap", "idle", "context",
                                        "fresh_input", "cached_input", "cache_write", "output",
                                        "reasoning", "weighted", "counted", "window", "growth",
                                        "miss", "reasoning_items", "start", "system_prefix",
                                        "note")
           if r.get(key) is not None}
    row["turn"] = (r.get("turn") or "")[-6:]
    row["fresh_parts"] = r.get("fresh_parts")
    row["came_in"] = r.get("came_in")
    if full:
        row["produced"] = r.get("produced")
        row["attribution"] = r.get("attribution")
    row["excerpt_out"] = r.get("excerpt_out")
    row["excerpt_in"] = r.get("excerpt_in")
    return row


def item_row(i):
    """An item of the lifetime lists; "request" is the episode's request number (the one that
    read it, or for a produced item the one that wrote it)."""
    ref = i.get("ref") or {}
    return {"kind": i["kind"], "cat": i["cat"], "call": ref.get("call") or i["call"],
            "request": ref.get("n", i["request"]),
            "requests_carried": i.get("requests_carried"),
            "chars": i["chars"], "tokens": i["tokens"], "total_w": round(i["total_w"], 1),
            "output_w": round(i["output_w"], 1), "fresh_w": round(i["fresh_w"], 1),
            "carry_w": round(i["carry_w"], 1), "excerpt": i["excerpt"],
            "info": i.get("info"), "solution": i.get("solution")}


def reconcile(state, result, call_rows, sources, counted_weighted):
    """Do the profile's per-call and per-run totals agree with usage.json, state.json and
    result.json? Differences are reported, never hidden: the runner counts a call from what
    Codex reported to it, the profile each request once (runs made before this branch could
    count a resumed call twice)."""
    rows, ok = [], True
    listed = {c.get("dir"): c for c in state.get("calls") or [] if isinstance(c, dict)}
    for row in call_rows:
        mine, expected = row["tokens"], row["usage_json"]
        diff = {k: mine.get(k, 0) - expected.get(k, 0) for k in TOKEN_KEYS}
        stated = (listed.get(row["call"]) or {}).get("usage") or {}
        state_diff = {k: count(stated.get(k)) - expected.get(k, 0) for k in TOKEN_KEYS} \
            if stated else None
        same = not any(diff.values())
        ok = ok and same
        rows.append({"call": row["call"], "source": row["source"],
                     "profile_minus_usage_json": diff, "match": same,
                     "state_json_minus_usage_json": state_diff,
                     "compaction_requests_not_counted": row["compaction_requests_not_counted"]})
    summed = round(counted_weighted, 1)
    usage_summed = round(sum(r["usage_json"]["weighted"]
                             + (r["sub_agents"] or {}).get("weighted", 0.0)
                             for r in call_rows), 1)
    stated = state.get("tokens_weighted")
    resulted = (result.get("tokens") or {}).get("weighted") if isinstance(
        result.get("tokens"), dict) else None
    number = (int, float)
    run = {
        "profile_weighted": summed,
        "usage_json_weighted": usage_summed,
        "state_json_tokens_weighted": stated,
        "result_json_tokens_weighted": resulted,
        "profile_minus_state": round(summed - stated, 1) if isinstance(stated, number)
        and not isinstance(stated, bool) else None,
        "profile_minus_result": round(summed - resulted, 1) if isinstance(resulted, number)
        and not isinstance(resulted, bool) else None,
    }
    token_counts = {}
    for thread, info in sources.items():
        total = info.get("token_count_total")
        if total:
            token_counts[thread[:8]] = categories_of(total)
    return {"calls": rows, "all_calls_match": ok, "run": run,
            "rollout_running_totals": token_counts or None}


# --- The digest -------------------------------------------------------------------------------


def k(value):
    if value is None:
        return "-"
    value = float(value)
    if abs(value) >= 1e6:
        return f"{value / 1e6:.2f}M"
    if abs(value) >= 1e4:
        return f"{value / 1e3:.0f}k"
    if abs(value) >= 1e3:
        return f"{value / 1e3:.1f}k"
    return f"{value:.0f}"


def pct(value):
    return "-" if value is None else f"{100 * value:.1f}%"


def clock(seconds):
    if seconds is None:
        return "-"
    seconds = float(seconds)
    if seconds >= 3600:
        return f"{seconds / 3600:.1f} h"
    return f"{seconds / 60:.1f} min"


def cell(text):
    return str(text or "").replace("|", "/").replace("\n", " ")


def digest(profile, name):
    """token_profile.md: first where the tokens went and what acts on each part, then the details
    (what stands out, the sources, the calls, web and shell, the costliest requests and items,
    the timeline, the reconciliation)."""
    t = profile["totals"]
    lines = [f"# Token profile: {name}", ""]
    hidden = t.get("compaction_requests_not_counted_weighted") or 0
    if t.get("interruption_weighted"):
        lines += [
            f"**The run's cost: {k(t.get('weighted_real'))} weighted (weighted_real)** = "
            f"{k(t['weighted_all'])} in all minus {k(t.get('interruption_weighted'))} that "
            f"{t['interruptions']} interruption(s) added (see Interruptions below).", ""]
    elif t.get("interruptions"):
        lines += [f"**The run's cost: {k(t.get('weighted_real'))} weighted (weighted_real)**: "
                  f"its {t['interruptions']} interruption(s) added nothing (the cache still "
                  "held the context when the call resumed).", ""]
    else:
        lines += [f"**The run's cost: {k(t.get('weighted_real', t['weighted_all']))} weighted "
                  "(weighted_real)**: it was not interrupted.", ""]
    lines.append(
        f"**{k(t['weighted_all'])} weighted tokens in all** (weighted_all: every request once, "
        f"Codex's compaction requests included) = {k(t['weighted'])} that Codex reports (the "
        f"unit of the token limit" + (f"; {k(t['compaction_reported_weighted'])} of them its "
                                      f"compaction requests, which it reports on an API route"
                                      if t.get("compaction_reported_weighted") else "") +
        f") + {k(hidden)} of compaction requests that it does not. "
        f"{t['calls']} call(s), {t['requests']} model requests, {t['compactions']} "
        f"compaction(s), {clock(t.get('active_seconds'))} active; the run ended "
        f"{profile.get('status') or 'unknown'}.")
    lines += ["", "## Where the tokens went, and what acts on each part", "",
              "| part | weighted | share | as output | read fresh | carried (cached) | "
              "what acts on it |",
              "|---|---:|---:|---:|---:|---:|---|"]
    for key, row in sorted(profile["groups"].items(), key=lambda kv: -kv[1]["weighted"]):
        if not row["weighted"]:
            continue
        lines.append(f"| {row['name']} | {k(row['weighted'])} | {pct(row['share'])} | "
                     f"{k(row.get('output'))} | {k(row.get('fresh'))} | {k(row.get('cached'))} | "
                     f"{LEVERS[key]} |")
    lines += ["", "Output costs 5 fresh input tokens a token, and what a request writes is read "
              "again by the next one, then carried at the cached price until the next "
              "compaction."]
    if t.get("reasoning_effective_weight"):
        lines.append(
            f"A reasoning token cost {t['reasoning_effective_weight']}x a fresh input token in "
            "all (as output, then re-fed fresh once, then carried cached).")
    options = [(row["call"], row["options"]) for row in profile["calls"]]
    asked = [(call, o.get("call_options")) for call, o in options if o.get("call_options")]
    lines.append("")
    if asked:
        lines.append("The calls' own options (llm(..., codex=...)): " + "; ".join(
            f"{call} {options_words(found)}" for call, found in asked) + ".")
    else:
        lines.append("No call set options of its own (llm(..., codex=...)): every call ran with "
                     "its model's settings.")
    if profile.get("highlights"):
        lines += ["", "## What stands out", ""]
        lines += [f"- {text}" for text in profile["highlights"]]
    lines += ["", "## The sources in detail", "",
              "| source | weighted | share | as output | as fresh input | carried (cached) |",
              "|---|---:|---:|---:|---:|---:|"]
    ranked = sorted(profile["categories"].items(), key=lambda kv: -kv[1]["weighted"])
    floor = 0.005 * max(t["weighted_all"], 1)
    small = [row for _, row in ranked if row["weighted"] < floor]
    for category, row in ranked:
        if row["weighted"] < floor:
            continue
        lines.append(f"| {category} | {k(row['weighted'])} | {pct(row.get('share'))} | "
                     f"{k(row.get('output'))} | {k(row.get('fresh'))} | {k(row.get('cached'))} |")
    if small:
        lines.append(f"| {len(small)} smaller sources | {k(sum(r['weighted'] for r in small))} | "
                     f"{pct(sum(r['weighted'] for r in small) / max(t['weighted_all'], 1))} "
                     "| | | |")
    lines += ["", "## Calls", "",
              "| call | kind | model, effort | own options | requests | compactions | fresh | "
              "cached | output | reasoning | weighted | share | wall | source |",
              "|---|---|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---|"]
    for row in profile["calls"]:
        o, tk = row["options"], row["tokens"]
        lines.append(
            f"| {row['call']} | {'goal' if row['goal'] else 'plain'} | {o.get('model')}, "
            f"{o.get('effort')} | {cell(options_words(o.get('call_options')))} | "
            f"{row['requests']} | {row['compactions']} | "
            f"{k(tk['fresh_input'])} | {k(tk['cached_input'])} | {k(tk['output'])} | "
            f"{k(tk['reasoning'])} | {k(tk['weighted'])} | {pct(row.get('share'))} | "
            f"{clock(row.get('wall_seconds'))} | {row['source']}"
            f"{' (returned)' if row.get('returned') else ''} |")
    if profile.get("interruptions"):
        lines += ["", "## Interruptions (not the harness's cost)", "",
                  "A call the runner resumed (Continue after a pause, a retry after a provider "
                  "failure) re-reads fresh what the provider's cache held before. Its first "
                  "request is billed here at the cache rate for what it would have found cached "
                  "without the interruption; weighted_real leaves the difference out.", "",
                  "| call | resumed | request | kind | after | context | cached | would have "
                  "been cached | re-read | weighted |",
                  "|---|---|---:|---|---:|---:|---:|---:|---:|---:|"]
        for row in profile["interruptions"]:
            if not row.get("request"):
                lines.append(f"| {row['call']} | {row['resumed_from']} | - | no request | | | | "
                             "| | 0 |")
                continue
            lines.append(
                f"| {row['call']} | {row['resumed_from']} | {row['request']} | "
                f"{row['kind']}{' (' + row['note'] + ')' if row.get('note') else ''} | "
                f"{clock(row.get('gap_seconds'))} | {k(row['context'])} | {k(row['cached'])} | "
                f"{k(row['expected_cached'])} | {k(row['extra_tokens'])} | "
                f"{k(row['weighted'])} |")
    routes = profile.get("routes") or {}
    if routes:
        lines += ["", "Routes (where the calls sent their requests): " + "; ".join(
            f"{route} {count} call(s)" for route, count in sorted(routes.items())) + "."]
    web = profile["web"]
    if web.get("calls") or web.get("result_chunks"):
        lengths = ", ".join(f"{v} {key}" for key, v in web.get("response_length", {}).items())
        per = web.get("result_chars", 0) / max(web.get("result_chunks", 1), 1)
        lines += ["", "## Web search", "",
                  f"{web.get('calls', 0)} web__run calls ({web.get('search', 0)} queries, "
                  f"{web.get('open', 0)} page opens, {web.get('find', 0)} finds, "
                  f"{web.get('click', 0)} clicks; response_length: {lengths or '-'}); "
                  f"{web.get('result_chunks', 0)} results of {k(per)} characters on average "
                  f"({k(web.get('result_chars', 0))} in all). Weighted cost including carrying: "
                  f"{k(web.get('weighted'))} "
                  f"({pct(web.get('weighted', 0) / max(t['weighted_all'], 1))})."]
        if web.get("results_unknown_size"):
            lines.append("Result sizes were not recorded (app-server source): inferred from "
                         "context growth.")
    if profile["shell"]:
        lines += ["", "Shell outputs by kind: " + "; ".join(
            f"{category.split(': ', 1)[1]} {row.get('outputs', 0)} outputs, "
            f"{k(row.get('chars', 0))} chars, {k(row['weighted'])} weighted"
            for category, row in sorted(profile["shell"].items(),
                                        key=lambda kv: -kv[1]["weighted"])) + "."]
    if profile["top_requests"]:
        lines += ["", f"## The {min(len(profile['top_requests']), DIGEST_TOP)} most expensive "
                  "requests", "",
                  "| # | call | at | context | fresh | output+reasoning | weighted | produced | "
                  "came in before it |",
                  "|---:|---|---:|---:|---:|---:|---:|---|---|"]
        launched = profile.get("launched_at") or 0
        for r in profile["top_requests"][:DIGEST_TOP]:
            lines.append(
                f"| {r['n']} | {r['call']} | {clock((r.get('t') or 0) - launched)} | "
                f"{k(r['context'])} | {k(r['fresh_input'])} | "
                f"{k(r['output'])}+{k(r['reasoning'])} | {k(r['weighted'])} | "
                f"{cell(excerpt(r.get('excerpt_out'), 70))} | "
                f"{cell(excerpt(r.get('excerpt_in'), 70))} |")
    if profile["top_inputs"]:
        lines += ["", "## The most expensive tool outputs (first read + carried until "
                  "compaction)", "", "| request | call | kind | chars | tokens | weighted | "
                  "excerpt |", "|---:|---|---|---:|---:|---:|---|"]
        for i in profile["top_inputs"][:DIGEST_TOP]:
            lines.append(f"| {i['request']} | {i['call']} | {i['cat']} | {k(i['chars'])} | "
                         f"{k(i['tokens'])} | {k(i['total_w'])} | "
                         f"{cell(excerpt(i['excerpt'], 80))} |")
    if profile["top_produced"]:
        lines += ["", "## The most expensive things the model wrote (output + re-fed + carried)",
                  "", "| request | call | kind | chars | weighted | excerpt |",
                  "|---:|---|---|---:|---:|---|"]
        for i in profile["top_produced"][:4]:
            flag = " (solution file)" if i.get("solution") else ""
            lines.append(f"| {i['request']} | {i['call']} | {i['cat']}{flag} | {k(i['chars'])} | "
                         f"{k(i['total_w'])} | {cell(excerpt(i['excerpt'], 80))} |")
    rows = profile["timeline"]["rows"]
    if rows:
        lines += ["", "## Timeline", ""]
        marks = profile["timeline"]["markers"]
        steps = []
        last = None
        for fraction in (0.1, 0.25, 0.5, 0.75, 0.9, 1.0):
            target = fraction * rows[-1][1]
            row = next((r for r in rows if r[1] >= target), rows[-1])
            if row is not last:
                steps.append(f"{k(row[1])} by {clock(row[0])} (request {row[4]})")
                last = row
        lines.append("Cumulative weighted (as Codex counts): " + "; ".join(steps) + ".")
        kinds = Counter(m["kind"] for m in marks)
        shown = [m for m in marks if m["kind"] in ("solution_write", "final_answer", "call_start")]
        shown += [m for m in marks if m["kind"] == "compaction"][:5]
        shown.sort(key=lambda m: m["t"])
        lines.append("Markers: " + ", ".join(f"{v} {key}" for key, v in kinds.items()) + ". "
                     + "; ".join(f"{m['kind']} {m.get('call') or ''} at {clock(m['t'])} "
                                 f"({k(m.get('cum_weighted'))} spent)" for m in shown[:14]) + ".")
    rec = profile["reconciliation"]
    lines += ["", "## Reconciliation", ""]
    lines.append(
        "Per call, profile minus usage.json: "
        + ("; ".join(f"{r['call']} {'exact' if r['match'] else r['profile_minus_usage_json']}"
                     for r in rec["calls"]) or "no call")
        + f". Run: profile {k(rec['run']['profile_weighted'])}, state.json "
        f"{k(rec['run']['state_json_tokens_weighted'])}, result.json "
        f"{k(rec['run']['result_json_tokens_weighted'])} (differences "
        f"{rec['run']['profile_minus_state']}, {rec['run']['profile_minus_result']}).")
    if profile.get("notes"):
        lines += ["", "Notes: " + "; ".join(profile["notes"]) + "."]
    accounting = profile.get("accounting") or {}
    if accounting:
        lines += ["", "These are provider-reported client records, not a verified provider "
                  "bill. `complete` describes rollout coverage. A disconnected request can "
                  "consume tokens without returning a usage record."]
        if accounting["usage_may_be_missing"]:
            lines.append("Usage may be missing: " + ("; ".join(
                row["call"] + ": " + ", ".join(row["reasons"])
                for row in accounting["uncertain_calls"]) or
                "the run is still open or its totals do not reconcile") + ".")
        if accounting.get("pause_stopped_calls"):
            lines.append(
                f"Stopped by the run's pause: {', '.join(accounting['pause_stopped'])}. Each "
                "accounts for every response recorded up to the stop, but a request in flight "
                "at the stop may be unrecorded (pause_stopped_calls; not usage_may_be_missing).")
        if accounting.get("provider_failed_turns"):
            lines.append(
                "Turns Codex gave up on for a transient provider error: "
                f"{', '.join(accounting['provider_failed'])}. Each call accounts for every "
                "response recorded up to the failure, but the failed request in flight may be "
                "unrecorded (provider_failed_turns; not usage_may_be_missing).")
        if accounting.get("retries"):
            lines.append(
                f"Codex retried a request by itself {accounting['retries']} time(s) (willRetry, "
                "\"Reconnecting...\"; retries): notes, the session files still decide coverage, "
                "though a request that disconnected may have used tokens it never reported.")
        if accounting["interruption_adjustment_estimated"]:
            lines.append("weighted_real subtracts an estimated cache re-warm cost. "
                         "weighted_all keeps the observed cost, including that overhead.")
    lines += ["", "Measured: token counts present in Codex's records. Estimated: the "
              "split of a request's new input among the items that came in together (by "
              "characters: web results 3.0, shell outputs 4.15, other text 3.7 per token), the "
              "split of its output among its visible items, and the carrying of cached input (in "
              "proportion to what the context holds). token_profile.json has every request."]
    return "\n".join(lines) + "\n"


def write_profile(profile, out, stem=FILE_STEM, title=None):
    """<out>/<stem>.json (the whole profile) and <out>/<stem>.md (its digest)."""
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    episode = Path(profile.get("episode") or out)
    title = title or f"{episode.parent.name}/{episode.name}"
    write_text(out / f"{stem}.json", json.dumps(profile, indent=1, ensure_ascii=False) + "\n")
    write_text(out / f"{stem}.md", digest(profile, title))


def write_text(path, text):
    """Write a file at once (a temporary file, then a rename): a reader never sees half of it."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(text, encoding="utf-8")
    temporary.replace(path)


def profile_episode(solver_dir, codex_home=None, top=10):
    """Profile one harness run: token_profile.json and token_profile.md in solver_dir, and the
    summary (see the top of this file). Never raises: {"ok": false, "error"} on a failure."""
    try:
        solver = Path(solver_dir)
        if not solver.is_dir():
            return {"ok": False, "error": f"{solver} is not a folder"}
        # An earlier profile (a pause's) must not outlive a failure of this one.
        for name in (f"{FILE_STEM}.json", f"{FILE_STEM}.md"):
            (solver / name).unlink(missing_ok=True)
        found = build(solver, codex_home, "auto", top)
        write_profile(found, solver)
        return found["summary"]
    except Exception as error:  # noqa: BLE001 -- the profiler must never fail its caller
        return {"ok": False, "error": f"{type(error).__name__}: {error}"}


# --- The round table ------------------------------------------------------------------------


def aggregate(profiles):
    """One table over several runs (a round's runs, a problem's repeats): `profiles` is a list of
    (label, profile) or (label, profile, group), a group being the run's problem when one
    problem runs several times. Per run its weighted_all and its parts, how much it carried, its
    web use and the call options its calls set; per group the mean, the lowest and the highest;
    then the pooled shares (each part over all the runs) and the costliest categories."""
    rows, pooled, total, counted, hidden, carried = [], Counter(), 0.0, 0.0, 0.0, 0.0
    total_real, interrupted = 0.0, 0.0
    by_category, by_group = Counter(), defaultdict(list)
    for entry in profiles:
        label, found = entry[0], entry[1]
        group = entry[2] if len(entry) > 2 else None
        t = found.get("totals") or {}
        groups = found.get("groups") or {}
        weighted = t.get("weighted_all", t.get("weighted")) or 0.0
        total += weighted
        counted += t.get("weighted") or 0.0
        hidden += t.get("compaction_requests_not_counted_weighted") or 0.0
        cached = sum(row.get("cached", 0.0) for row in (found.get("categories") or {}).values())
        carried += cached
        for key in SHARE_KEYS:
            pooled[key] += (groups.get(key) or {}).get("weighted", 0.0)
        for name, row in (found.get("categories") or {}).items():
            by_category[name] += row.get("weighted", 0.0)
        web = found.get("web") or {}
        efforts = sorted({str((c.get("options") or {}).get("effort"))
                          for c in found.get("calls") or []})
        asked = [options_words((c.get("options") or {}).get("call_options"))
                 for c in found.get("calls") or []
                 if (c.get("options") or {}).get("call_options")]
        real = t.get("weighted_real", weighted) or 0.0
        total_real += real
        interrupted += t.get("interruption_weighted") or 0.0
        accounted = found.get("accounting") or {}
        row = {
            # Certified despite a pause stop or a transient provider failure, and Codex's own
            # retries: visible, not invalid (accounting_of).
            **{key: accounted.get(key) or 0
               for key in ("pause_stopped_calls", "provider_failed_turns", "retries")},
            "run": label, "group": group, "status": found.get("status"),
            "weighted_real": round(real, 1),
            "interruption_weighted": t.get("interruption_weighted") or 0.0,
            "interruptions": t.get("interruptions") or 0,
            "routes": sorted(found.get("routes") or {}),
            "weighted_all": round(weighted, 1), "weighted_counted": t.get("weighted"),
            "compaction_weighted": t.get("compaction_requests_not_counted_weighted"),
            "requests": t.get("requests"), "calls": t.get("calls"),
            "compactions": t.get("compactions"),
            "shares": {key: (groups.get(key) or {}).get("share", 0.0) for key in SHARE_KEYS},
            "carried_share": round(cached / weighted, 4) if weighted else None,
            "web_calls": web.get("calls", 0),
            "web_long": (web.get("response_length") or {}).get("long", 0),
            "efforts": efforts,
            "call_options": sorted(set(asked)),
            "reasoning_effective_weight": t.get("reasoning_effective_weight"),
            "returned_call": found.get("returned_call"),
        }
        rows.append(row)
        if group is not None:
            by_group[group].append(row)
    summary = {
        "runs": len(rows), "weighted_real": round(total_real, 1),
        "interruption_weighted": round(interrupted, 1),
        "interrupted_runs": sum(1 for row in rows if row["interruptions"]),
        "mean_weighted_real": round(total_real / len(rows), 1) if rows else None,
        "routes": sorted({route for row in rows for route in row["routes"]
                          if route != "not recorded"}),
        "weighted_all": round(total, 1), "weighted_counted": round(counted, 1),
        "compaction_weighted": round(hidden, 1),
        "mean_weighted_all": round(total / len(rows), 1) if rows else None,
        "pooled_shares": {key: round(pooled[key] / total, 4) if total else 0.0
                          for key in SHARE_KEYS},
        "carried_share": round(carried / total, 4) if total else None,
        "top_categories": [(c, round(v, 1), round(v / total, 4) if total else None)
                           for c, v in by_category.most_common(8)],
    }
    groups = []
    for group, members in by_group.items():
        values = [m["weighted_all"] for m in members]
        real = [m["weighted_real"] for m in members]
        mass = sum(values)
        shares = {key: round(sum(m["shares"][key] * m["weighted_all"] for m in members) / mass, 4)
                  if mass else 0.0 for key in SHARE_KEYS}
        groups.append({"group": group, "runs": len(members),
                       "mean_weighted_real": round(sum(real) / len(members), 1),
                       "min_weighted_real": min(real), "max_weighted_real": max(real),
                       "mean_weighted_all": round(mass / len(members), 1),
                       "min_weighted_all": min(values), "max_weighted_all": max(values),
                       "statuses": dict(Counter(str(m["status"]) for m in members)),
                       "pooled_shares": shares})
    return {"summary": summary, "groups": groups, "runs": rows}


AGGREGATE_HEADS = {"reasoning": "reasoning", "output": "output", "web": "web",
                   "shell": "shell", "tool_outputs": "tool outputs",
                   "turn_inputs": "turn inputs", "system_prefix": "system prefix",
                   "compaction": "compaction", "cache_misses": "cache misses", "other": "other"}


def aggregate_digest(found, title):
    """The round table's page (token_profiles.md)."""
    s = found["summary"]
    heads = " | ".join(AGGREGATE_HEADS[key] for key in SHARE_KEYS)
    lines = [f"# Token profiles: {title}", ""]
    if s.get("interruption_weighted"):
        lines += [f"**The runs' cost: {k(s['weighted_real'])} weighted (weighted_real, "
                  f"{k(s['mean_weighted_real'])} per run)**: {k(s['weighted_all'])} in all "
                  f"minus {k(s['interruption_weighted'])} that interruptions added in "
                  f"{s['interrupted_runs']} run(s).", ""]
    if len(s.get("routes") or []) > 1:
        lines += ["**The runs' calls went different ways to the provider** ("
                  + ", ".join(s["routes"]) + "): they are not one measurement.", ""]
    lines += [f"{s['runs']} runs, **{k(s['weighted_all'])} weighted in all** "
             f"({k(s['mean_weighted_all'])} per run), every request once: "
             f"{k(s['weighted_counted'])} that Codex reports + {k(s['compaction_weighted'])} of "
             f"compaction requests that it does not. Cached carrying: "
             f"{pct(s['carried_share'])}.", "",
             "## Where the tokens went, pooled over the runs", "",
             "| part | share | what acts on it |", "|---|---:|---|"]
    for key in sorted(SHARE_KEYS, key=lambda key: -s["pooled_shares"].get(key, 0.0)):
        if s["pooled_shares"].get(key):
            lines.append(f"| {GROUP_NAME[key]} | {pct(s['pooled_shares'][key])} | "
                         f"{LEVERS[key]} |")
    lines += ["", "Costliest categories in all: " + "; ".join(
        f"{c} {pct(sh)}" for c, _, sh in s["top_categories"]) + "."]
    if found.get("groups"):
        lines += ["", "## By problem (the cost: weighted_real)", "",
                  "| problem | runs | ended | mean | lowest | highest | " + heads + " |",
                  "|---|---:|---|---:|---:|---:|" + "---:|" * len(SHARE_KEYS)]
        for group in found["groups"]:
            ended = ", ".join(f"{n} {status}" for status, n in sorted(group["statuses"].items()))
            lines.append(
                f"| {group['group']} | {group['runs']} | {ended} | "
                f"{k(group['mean_weighted_real'])} | {k(group['min_weighted_real'])} | "
                f"{k(group['max_weighted_real'])} | "
                + " | ".join(pct(group["pooled_shares"][key]) for key in SHARE_KEYS) + " |")
    lines += ["", "## Every run", "",
              "| run | ended | cost (weighted_real) | interruptions | weighted (all) | "
              "compaction requests | requests | calls | compactions | " + heads
              + " | carried | web calls (long) | efforts | own options | routes "
              "| pause-stopped / provider-failed / retries |",
              "|---|---|---:|---:|---:|---:|---:|---:|---:|" + "---:|" * len(SHARE_KEYS)
              + "---:|---:|---|---|---|---|"]
    for row in found["runs"]:
        interrupted = (f"{row['interruptions']}: {k(row['interruption_weighted'])}"
                       if row["interruptions"] else "-")
        noted = [row.get(key) or 0
                 for key in ("pause_stopped_calls", "provider_failed_turns", "retries")]
        lines.append(
            f"| {row['run']} | {row['status']} | {k(row['weighted_real'])} | {interrupted} | "
            f"{k(row['weighted_all'])} | "
            f"{k(row['compaction_weighted'])} | {row['requests']} | {row['calls']} | "
            f"{row['compactions']} | "
            + " | ".join(pct(row["shares"][key]) for key in SHARE_KEYS)
            + f" | {pct(row['carried_share'])} | {row['web_calls']} ({row['web_long']}) | "
            f"{', '.join(row['efforts'])} | {cell('; '.join(row['call_options']) or '-')} | "
            f"{cell(', '.join(row['routes']) or '-')} | "
            f"{' / '.join(map(str, noted)) if any(noted) else '-'} |")
    lines += ["", "Each run's own token_profile.md (in its solver-NNN folder) has the requests, "
              "tool outputs and timeline behind its row, and token_profile.json every request."]
    return "\n".join(lines) + "\n"


def write_aggregate(profiles, out, stem="token_profiles", title=None):
    """<out>/<stem>.json and <out>/<stem>.md of aggregate(profiles); the table."""
    found = aggregate(profiles)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    write_text(out / f"{stem}.json", json.dumps(found, indent=1, ensure_ascii=False) + "\n")
    write_text(out / f"{stem}.md", aggregate_digest(found, title or stem))
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("solver", nargs="+", help="an episode folder (…/solver-NNN); with "
                        "--aggregate, token_profile.json files")
    parser.add_argument("--out", default=".", help="folder for token_profile.json/.md")
    parser.add_argument("--codex-home", default=None,
                        help="the Codex home whose sessions are read when a call folder has no "
                        "rollout.jsonl (default: $CODEX_HOME, else ~/.codex)")
    parser.add_argument("--source", default="auto",
                        choices=("auto", "rollout", "appserver", "usage"))
    parser.add_argument("--top", type=int, default=10)
    parser.add_argument("--name", default=None, help="file name stem (default token_profile)")
    parser.add_argument("--aggregate", action="store_true",
                        help="aggregate the given token_profile.json files into one table")
    args = parser.parse_args(argv)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    if args.aggregate:
        profiles = []
        for path in args.solver:
            found = read_json(path)
            if isinstance(found, dict) and "totals" in found:
                episode = Path(found.get("episode") or path)
                profiles.append((f"{episode.parent.name}/{episode.name}", found))
        stem = args.name or "token_profiles"
        result = write_aggregate(profiles, out, stem, stem)
        print(f"{stem}: {result['summary']['runs']} runs aggregated")
        return 0
    for folder in args.solver:
        solver = Path(folder)
        profile = build(solver, args.codex_home, args.source, args.top)
        where = out / solver.parent.name if len(args.solver) > 1 else out
        write_profile(profile, where, args.name or FILE_STEM,
                      f"{solver.parent.name}/{solver.name}")
        rec = profile["reconciliation"]
        print(f"{solver.parent.name}/{solver.name}: {profile['totals']['weighted_all']} weighted "
              f"in all ({profile['totals']['weighted']} counted by Codex), "
              f"{profile['totals']['requests']} requests; calls match usage.json: "
              f"{rec['all_calls_match']}; run diff vs state/result: "
              f"{rec['run']['profile_minus_state']}/{rec['run']['profile_minus_result']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
