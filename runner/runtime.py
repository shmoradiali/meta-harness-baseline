"""Logged Codex/Claude Code calls, OS sandboxes, and sandboxed harness episodes. Stdlib only.

Two kinds of model call go through this module, and a Session (below) says what one may do:
  - an `ask` session: one session of a model for an `ask` step of the workflow (the judge, the
    proposer, the researcher, ...): ask_call(model, prompt, call folder, working folder, session);
  - a base model call: an llm() call of a harness, made by the harness episode (run_harness).
Nothing here knows the names of the workflow's steps or models: a Session carries what a call may
use (tools, sub-agents, folders, network, a session to keep or resume), and the workflow file's
`runner` section sets this module's settings through configure(). What the module does by itself
(the CLIs' fixed isolation flags, the Claude Code settings, retries and pauses, the records) is
listed in README.md, "What the runner does by itself"; every call keeps what it ran with in its
folder (prompt.txt, launch.json, request.json)."""

from __future__ import annotations

import glob
import hashlib
import json
import math
import os
import queue
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import uuid
from collections import deque
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path

import leftovers
import resources
import tokenprofile

ROOT = Path(__file__).resolve().parent.parent  # the repository: this file is in runner/
GOAL_NEEDS_CODEX = "goal mode needs a Codex base model"
# The Codex permission profile of every base model call (exec and goal sessions alike).
BASE_PROFILE = "mh_base_model"
# Package managers and developer tools outside Codex's ":minimal" set: Python and the shell
# tools installed there fail to start in a sandbox that cannot read them.
TOOL_ROOTS = (
    "/opt/homebrew",
    "/opt/local",
    "/usr/local",
    "/Library/Developer/CommandLineTools",
    "/Applications/Xcode.app/Contents/Developer",
)
# The settings below are the workflow file's `runner` section: configure() sets them when a flow
# starts (the shipped files hold these same values). The defaults written here are v1's, so that
# code that never calls configure() (a test, a script) gets the same calls as before.
#
# runner.codex_settings: `-c key=value` for every Codex call and goal session; each switches off
# a part of Codex's own instructions or tools (prefix trims from tcs-prover's cheap workflow). The
# calls of a model with `sub_agents: true` get runner.codex_sub_agents after them
# (CODEX_SUB_AGENTS).
CODEX_TRIMS = {
    "agents.enabled": False,
    "features.multi_agent": False,
    "features.hooks": False,
    "features.memories": False,
    "features.apps": False,
    "features.plugins": False,
    "features.remote_plugin": False,
    "features.skill_mcp_dependency_install": False,
    "features.tool_suggest": False,
    "features.image_generation": False,
    "features.view_image": False,
    "personality": "none",
    "skills.include_instructions": False,
    "tools.update_plan.enabled": False,
}
# runner.codex_sub_agents: `-c key=value` for every call (exec and goal session) of a Codex model
# whose `sub_agents` is true (codex_sub_agents), given after runner.codex_settings so that it wins:
# Codex's sub-agents on (agents.enabled; features.multi_agent_v2.enabled, which also gives them to
# a goal thread resumed from a session without them). The shipped files add Codex's own proactive
# delegation text; this module has no text of its own, and a file without the section gives only
# these two switches (and the sub-agents' effort, sub_agent_settings).
CODEX_SUB_AGENTS = {"agents.enabled": True, "features.multi_agent_v2.enabled": True}
# runner.copy_limit_mb: larger work files are not copied into the episode's records (bytes here).
COPY_LIMIT = 20 * 1024 * 1024
FAILURE_GRACE = 30  # seconds a harness may go on after a failed call (the episode is unscored)
DONE_GRACE = 10  # seconds between the harness's result and its process exit
START_GRACE = 60  # seconds for the sandboxed interpreter to start (normally well under one)
EXIT_GRACE = 5  # seconds a harness interpreter may be gone or exiting before it counts as crashed
REAP_GRACE = 30  # seconds to wait for a killed process to be reaped (some get stuck exiting)
# Pause, never kill. A call (a base model's or an ask session's, either backend) that fails for a
# transient reason (the provider unavailable or overloaded, 5xx, 429, the network, a broken
# stream, a startup stall, an unexplained exit) is tried again after RETRY_DELAYS[i] seconds (retry
# i + 1; the last delay repeats). TRANSIENT_WINDOW_SECONDS=None retries indefinitely; otherwise
# all its waiting must stay within that window. A failure that lasts longer is an outage: the
# call raises Interruption("outage"). Everything
# else that stops model work is an Interruption at once (a reached usage limit, a signed-out CLI,
# the user's Stop), and an Interruption pauses the whole run with everything saved until a person
# resumes it (see Interrupt, Episode and run.py).
# Waiting does not count against the problem's time limit, nor in the episode's active time
# ("seconds"; result.json has "paused_seconds" and "waits"). A permanent failure (the provider's
# 400/404/422 refusal, a policy or validation error, a cancel, the call's own timeout) fails at
# once.
# runner.retries.waits_seconds and runner.retries.give_up_after_seconds:
RETRY_DELAYS = (30, 60, 120, 300)
TRANSIENT_WINDOW_SECONDS = 900
# Failures a retry cannot fix: the same request would fail again the same way. (What the CLIs
# report about a call that still answered, such as a denied tool, an unexpected tool or an MCP
# server, is a warning, not a failure: see claude_once and codex_once.)
PERMANENT_FAILURES = (
    "Evaluation cancelled",
    "for Claude Code before running",
    "may not contain parentheses",
    "Sandbox paths must be absolute",
    "Refusing to reuse model output",
    "Unknown backend",
    "the provider refused the request",
)
# HTTP statuses of a request the provider itself refuses (an unsupported model, an invalid
# request): waiting does not change them. 401, 403, 408, 409, 425, 429 and 5xx may pass. 403 is
# not a refusal here: Codex's websocket connection has answered "403 Forbidden" from the provider's
# edge network for minutes at a time (10 times on 2026-10-05), so a 403 is waited out like any
# outage: tried again according to runner.retries, indefinitely when its window is null.
CLIENT_ERRORS = (400, 404, 422)
# The CLIs' own words for a reached usage limit (case-insensitive), looked for only in the error
# events of a failed call and in its stderr error lines (paths left out), never in what the model
# wrote. Codex: "You've hit your usage limit. ...", error code usage_limit_reached, "You're out of
# credits"; Claude Code: "Usage limit reached", "You've hit your fast limit", "You've reached your
# <model> limit", "... weekly usage limit", "You're out of extra usage". A bare "limit reached" is
# not one: the CLIs also say "Context limit reached" or "retry limit reached". An ordinary rate
# limit (HTTP 429 without these words) is a transient failure. A reached usage limit is account
# wide (every call would fail the same way), so it is an Interruption at once, with no retrying.
USAGE_LIMIT_PATTERNS = (
    r"usage[ _-]limit",
    r"\b(?:hit|reached) your (?!context\b)(?:[\w'-]+ ){0,3}(?:limit|budget)\b",
    r"\b(?:weekly|5-hour|five[ -]hour|7-day|seven[ -]day) (?:usage |rate )?limit\b",
    r"\bout of (?:extra )?usage\b",
    r"\bout of credits\b",
)
# Words that mention a limit without being one; removed before USAGE_LIMIT_PATTERNS are tried.
NOT_A_USAGE_LIMIT = (
    r"not (?:your|a) usage[ _-]limit",
    r"context(?: window)? limit",
)
# The CLIs' words when they are signed out (case-insensitive), looked for where the usage limit
# words are. Codex (as goal.LOGIN_WORDS): "... because you have since logged out or signed in to
# another account. Please sign in again.", "... Please log out and sign in again.", and "Run codex
# login ..." when it has no login at all. Claude Code 2.1.289 with --print (its messages with the
# error code authentication_failed): "Not logged in · Please run /login", "Authentication
# required · Sign in again to continue", "Failed to authenticate: OAuth token revoked. Please log
# in again or contact your administrator." (an HTTP 403), "Failed to authenticate: OAuth session
# expired and could not be refreshed", "Failed to authenticate. API Error: 401 ...", "Login
# expired · Run /login ...". Not its "Failed to refresh OAuth token: another Claude Code process is
# refreshing it ... retry in a minute ... or sign in again" (hence "(?<!or )"): that one passes by
# itself. Only signing in again helps, and meanwhile every call fails the same way, so like a
# reached usage limit it pauses the whole run at once (Interruption "usage_limit", as goal.py does
# for a signed-out goal session).
SIGNED_OUT = re.compile(
    r"logged out|signed in to another account|(?<!or )sign in again|log in again|run /login|"
    r"not logged in|failed to authenticate|login expired|run codex login",
    re.IGNORECASE,
)
# A stderr line that reports an error: "ERROR ...", "Error: ...", "error: ...", possibly after a
# log timestamp. Warnings and notices (which may name a file whose path says "usage_limit") are not.
ERROR_LINE = re.compile(r"^\s*(?:\[?\d{4}-\d\d-\d\dT\S+\]?\s+)?error\b", re.IGNORECASE)
PATH_WORD = re.compile(r"\S*[/\\]\S*")
# Words of a failure that say the provider or the connection was unavailable (waiting.json's
# reason "provider_unavailable"; anything else transient is "unknown").
UNAVAILABLE = re.compile(
    r"\b(?:5\d\d|429|403)\b|overloaded|capacity|unavailable|temporarily|network|connection|"
    r"disconnect|reconnect|stream|timed? ?out|startup stall",
    re.IGNORECASE,
)
# A CLI call that prints nothing at all (not even its first event) for this many seconds after it
# started has stalled at startup (seen with `codex exec`): its process group is killed and the
# call counts as a transient failure. 0 turns the watchdog off.
# (runner.retries.silent_start_seconds)
STARTUP_WATCHDOG = 120
# runner.sandbox: Codex calls get a permission profile (ask sessions; run_harness takes its own).
SANDBOX = True
# runner.cli_transport_sandbox: a codex-cli-v1 harness's Codex CLI runs inside an outer `codex
# sandbox` too (profile mh_cli_transport). Off: macOS refuses the nested sandbox_apply, so in it
# every shell command of the model fails (cli_episode.CliEpisode.command; run.py check warns).
CLI_TRANSPORT_SANDBOX = False
# runner.network_sites: hosts added to the list of hosts a Claude Code shell may reach in a session
# with network (a name also covers its subdomains). It limits nothing: the WebFetch(domain:*) rule
# of such a session opens every host to its shell too (checked with Claude Code 2.1.289), so the
# shipped files give none.
NETWORK_SITES = []
# runner.claude_env: environment variables of every Claude Code process (see the notes above
# CLAUDE_FILE_TOOLS): the CLI's own API retries at their maximum, no self-update, and a web search
# budget of 2000 per session (200 by default, then nothing).
CLAUDE_ENV = {
    "CLAUDE_CODE_MAX_RETRIES": "15",
    "DISABLE_AUTOUPDATER": "1",
    "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION": "2000",
}


def configure(
    retries,
    codex_settings,
    network_sites,
    claude_env,
    copy_limit_mb,
    sandbox=True,
    codex_sub_agents=None,
    cli_transport_sandbox=False,
):
    """Take the workflow file's `runner` section (engine.py calls this when a flow starts):
    retries {waits_seconds, give_up_after_seconds, silent_start_seconds} (pause_grace_seconds is
    the engine's), codex_settings, network_sites, claude_env, copy_limit_mb, sandbox,
    codex_sub_agents (laid over the two switches of CODEX_SUB_AGENTS; None: those alone) and
    cli_transport_sandbox. A key that is missing from `retries` keeps the value it has."""
    global RETRY_DELAYS, TRANSIENT_WINDOW_SECONDS, STARTUP_WATCHDOG, CODEX_TRIMS, CODEX_SUB_AGENTS
    global NETWORK_SITES, CLAUDE_ENV, COPY_LIMIT, SANDBOX, CLI_TRANSPORT_SANDBOX
    retries = retries or {}
    RETRY_DELAYS = tuple(retries.get("waits_seconds", RETRY_DELAYS))
    TRANSIENT_WINDOW_SECONDS = retries.get("give_up_after_seconds", TRANSIENT_WINDOW_SECONDS)
    STARTUP_WATCHDOG = retries.get("silent_start_seconds", STARTUP_WATCHDOG)
    CODEX_TRIMS = dict(codex_settings or {})
    CODEX_SUB_AGENTS = {
        "agents.enabled": True,
        "features.multi_agent_v2.enabled": True,
        **dict(codex_sub_agents or {}),
    }
    NETWORK_SITES = list(network_sites or [])
    CLAUDE_ENV = {str(key): str(value) for key, value in (claude_env or {}).items()}
    COPY_LIMIT = int(float(copy_limit_mb) * 1024 * 1024)
    SANDBOX = bool(sandbox)
    CLI_TRANSPORT_SANDBOX = cli_transport_sandbox is True


def default_warn(text, where):
    """What WARN does until the engine replaces it: print the warning."""
    note(f"Warning: {text}")


# WARN(text, where) receives every warning this module finds (a CLI's findings about a call that
# still answered, a goal session's, a run_harness setting): where = {"source": "call", "where":
# the call folder}. The engine replaces it, so that the flow's warnings.jsonl keeps them too.
WARN = default_warn


def warn(text, where):
    """WARN(text, where), which must never stop the caller."""
    try:
        WARN(text, where)
    except Exception:  # noqa: BLE001 -- recording a warning must not fail a call.
        note(f"Warning: {text}")


def digest(path):
    """The sha256 of a file's bytes."""
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


class InfrastructureError(RuntimeError):
    """An invocation failed; do not treat it as mathematical failure."""


class PermanentError(InfrastructureError):
    """A failure that trying again cannot fix (retryable() says no): the same request would fail
    the same way. goal.py's failures of this kind are of this class too."""

    permanent = True


class SessionMissing(PermanentError):
    """The CLI no longer has the session that a call was asked to resume (Claude Code: "No
    conversation found with session ID", Codex: "no rollout found ..."). The caller may start a
    new session with the full prompt instead."""


class SessionFull(SessionMissing):
    """The context window of a kept session is full (CONTEXT_FULL): resuming it would fail the
    same way, so the caller treats it as a session that is gone and starts a new one in its
    place (steps.ask_until_answered, Episode.failed_attempt)."""


class StartupStall(InfrastructureError):
    """A CLI call printed nothing within STARTUP_WATCHDOG seconds of its start."""


class Interruption(Exception):
    """Model work cannot go on, for a reason that has nothing to do with the problem: the account's
    usage limit is reached ("usage_limit"), the provider or the network keeps failing past the
    transient window ("outage"), the user stopped the run ("stopped"), or a safety guard of a goal
    session found what only a person can fix ("blocked": the user's Codex rules, an MCP server left
    on, ...; goal.py). It is not a failure and not an InfrastructureError (the judge's retry must
    not swallow it): the whole run pauses with everything saved, and Continue goes on from there."""

    def __init__(self, kind, detail=""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind
        self.detail = detail


class Interrupt:
    """The run-wide request to pause. The first request(kind, detail) wins. Every loop that waits
    (an episode, a call, an ask session, a goal session) looks at is_set() at least every
    half second and stops cleanly when it is set. Thread-safe, and safe to use from a signal
    handler (its lock can be taken again by the thread that holds it)."""

    def __init__(self):
        self.lock = threading.RLock()
        self.event = threading.Event()
        self.first = None
        self.listeners = []

    def listen(self, callback):
        """callback(reason) is called when the first request comes, by the thread that asks (a
        signal handler included), so that a run can tell the world at once that it is pausing."""
        self.listeners.append(callback)

    def unlisten(self, callback):
        if callback in self.listeners:
            self.listeners.remove(callback)

    def request(self, kind, detail=""):
        """Ask the whole run to pause; False when someone asked before (the first reason stays)."""
        with self.lock:
            if self.first is not None:
                return False
            at = datetime.now(UTC).isoformat(timespec="seconds")
            self.first = {"kind": kind, "detail": str(detail), "at": at}
            self.event.set()
            reason, listeners = dict(self.first), list(self.listeners)
        for callback in listeners:  # outside the lock: they write files
            try:
                callback(reason)
            except Exception:  # noqa: BLE001, S110 -- announcing the pause must not stop it.
                pass
        return True

    def is_set(self):
        return self.event.is_set()

    def reason(self):
        """{"kind", "detail", "at" (ISO 8601, UTC)} of the first request, or None."""
        with self.lock:
            return dict(self.first) if self.first is not None else None

    def check(self):
        """Raise the Interruption that was requested, if any: new work must not start meanwhile."""
        reason = self.reason()
        if reason is not None:
            raise Interruption(reason["kind"], reason["detail"])

    def clear(self):
        """Forget the request (a search that has paused starts clean when it is resumed)."""
        with self.lock:
            self.first = None
            self.event.clear()


INTERRUPT = Interrupt()


def interruption(kind, detail=""):
    """The Interruption to raise (`raise interruption("outage", words)`): it first tells every
    other part of the process to pause, so that the others stop even when the exception is caught
    far from them."""
    INTERRUPT.request(kind, detail)
    return Interruption(kind, detail)


def retryable(error):
    """Whether a failed call is worth another attempt: an InfrastructureError that is not a
    cancellation, not the call's own timeout (the model's timeout_seconds), not marked permanent
    (PermanentError, or a goal session's: the context window is full, the sandbox failed ...) and
    not one of the PERMANENT_FAILURES (validation errors). When in doubt, retry."""
    if not isinstance(error, InfrastructureError):
        return False
    causes = error_causes(error)
    if any(
        isinstance(cause, subprocess.TimeoutExpired) or getattr(cause, "permanent", False)
        for cause in causes
    ):
        return False
    text = " ".join(str(cause) for cause in causes)
    return not any(marker in text for marker in PERMANENT_FAILURES)


def foreign_plugins(plugins):
    """The plugins an init event lists that are not built into Claude Code itself. Since 2.1.289
    it reports its own (path "builtin", source "<name>@builtin"); anything else, or a value we
    cannot read, is not ours and not allowed."""
    if not plugins:
        return []
    if not isinstance(plugins, list):
        return [plugins]
    return [
        plugin
        for plugin in plugins
        if not (
            isinstance(plugin, dict)
            and plugin.get("path") == "builtin"
            and str(plugin.get("source", "")).endswith("@builtin")
        )
    ]


def stream_status(text):
    """The HTTP status in a provider error message (a JSON body or plain text), or None."""
    try:
        body = json.loads(text)
    except ValueError:
        body = None
    if isinstance(body, dict):
        status = body.get("status")
        if isinstance(status, int):
            return status
    match = re.search(r'"status"\s*:\s*(\d{3})\b', text) or re.search(
        r"\b(?:HTTP|API Error:?|status(?: code)?)[ :=]+(\d{3})\b", text
    )
    return int(match.group(1)) if match else None


def final_error(directory):
    """(status, words) of the error that ended a failed call, as its event stream (stdout.jsonl)
    reports it, or None: the last Claude Code result with is_error (its api_error_status, else the
    status its text names) or the last Codex turn.failed or top-level error event (the status its
    message names; the words are the message of the JSON body when it holds one). Codex's
    "Reconnecting..." notices do not count: they say that Codex is trying again by itself (it did
    so on the 403s of 2026-10-05), not how the call ended, and a reconnect that recovered must not
    make a later, unrelated failure the provider's refusal. Item errors do not count either.
    status is None when the event names none; the words are cut to 300 characters."""
    try:
        lines = (Path(directory) / "stdout.jsonl").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    found = None
    for line in lines.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        kind = event.get("type")
        if kind == "result" and event.get("is_error"):
            status, text = event.get("api_error_status"), str(event.get("result") or "")
            if not isinstance(status, int):
                status = stream_status(text)
            found = (status, text[:300] or f"HTTP {status}")
        elif kind in ("error", "turn.failed"):
            nested = event.get("error")
            message = event.get("message") or (
                nested.get("message") if isinstance(nested, dict) else ""
            )
            if not isinstance(message, str) or not message or message.startswith("Reconnecting"):
                continue
            try:
                words = json.loads(message)["error"]["message"]
            except (ValueError, KeyError, TypeError):
                words = message
            found = (stream_status(message), str(words)[:300])
    return found


def client_rejection(directory):
    """The provider's own words when it refused a failed call's request outright, or None: the
    error that ended the call (final_error) carries one of the CLIENT_ERRORS statuses (an
    unsupported model, an invalid request). Codex reports it as a turn.failed or error event whose
    message is the JSON body; Claude Code as a result event with is_error and api_error_status."""
    found = final_error(directory)
    return found[1] if found and found[0] in CLIENT_ERRORS else None


def failure_text(error, directory):
    """'<type>: <error> (<what the provider answered>); see <directory>', naming the folder once
    (execute's errors already end with it).

    The error that ended the call (final_error) is named when it carries an HTTP status, because
    the CLI's exit code alone says nothing: the provider's refusal (CLIENT_ERRORS) as "the
    provider refused the request: <its words>", which makes the failure permanent, and any other
    status (a 403, 429 or 5xx, which the transient window waits out) as "the provider answered
    HTTP <status>: <its words>", so that the waiting line, waiting.json and the reason of an outage
    say what the provider said (unless the error already does: a goal session's)."""
    found = final_error(directory)
    text = f"{type(error).__name__}: {str(error).removesuffix(f'; see {directory}')}"
    if found and found[0] in CLIENT_ERRORS:
        text += f" (the provider refused the request: {found[1]})"
    elif found and found[0] is not None and found[1] not in text:
        text += f" (the provider answered HTTP {found[0]}: {found[1]})"
    return f"{text}; see {directory}"


def limit_words(text):
    """The text (up to 300 characters) when it says the usage limit is reached, else None."""
    if not isinstance(text, str):
        return None
    plain = text
    for pattern in NOT_A_USAGE_LIMIT:
        plain = re.sub(pattern, " ", plain, flags=re.IGNORECASE)
    for pattern in USAGE_LIMIT_PATTERNS:
        if re.search(pattern, plain, re.IGNORECASE):
            return text.strip()[:300]
    return None


def error_words(event):
    """The CLI's own error texts in one event of a call's stream, never the model's text: the
    message of a Codex error or turn.failed event, a Claude Code result with is_error, and the API
    error of Claude Code's own message (not a sub-agent's) with that message's text."""
    kind, texts = event.get("type"), []
    if kind in ("error", "turn.failed"):
        nested = event.get("error")
        texts.append(event.get("message"))
        texts.append(nested.get("message") if isinstance(nested, dict) else nested)
    elif kind == "result" and event.get("is_error"):
        texts.append(event.get("result"))
    elif kind == "assistant" and event.get("error") and not event.get("parent_tool_use_id"):
        message = event.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        texts.append(str(event.get("error")))
        for block in content if isinstance(content, list) else []:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(block.get("text"))
    return [text for text in texts if isinstance(text, str)]


def error_lines(directory):
    """The error lines of a call's stderr.txt ("ERROR ...", "Error: ..."), not Codex's tool log."""
    try:
        stderr = (Path(directory) / "stderr.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    return [
        line
        for line in stderr.splitlines()
        if "codex_core::tools" not in line and ERROR_LINE.match(line)
    ]


def usage_limit(directory):
    """The CLI's own message when a call failed because the account's usage limit is reached, or
    None. Read from the error events of stdout.jsonl (Codex: error and turn.failed; Claude Code: a
    result with is_error, an assistant message that carries an API error, a rate_limit_event with
    status "rejected") and from the error lines of stderr.txt (not tool-log lines, paths left out);
    never from the model's text."""
    directory = Path(directory)
    events = read_events(directory / "stdout.jsonl")
    for position, event in enumerate(events):
        if event.get("type") == "rate_limit_event":
            info = event.get("rate_limit_info")
            if isinstance(info, dict) and info.get("status") == "rejected":
                return rejected_words(info, events[position + 1:])
        for text in error_words(event):
            found = limit_words(text)
            if found:
                return found
    for line in error_lines(directory):
        # Without the paths it names (a problem folder may be called so).
        if limit_words(PATH_WORD.sub(" ", line)):
            return line.strip()[:300]
    return None


# The windows of Claude Code's rate_limit_event (rateLimitType), in words.
LIMIT_WINDOWS = {"seven_day": "weekly", "five_hour": "5-hour"}


def rejected_words(info, later):
    """A rejected rate_limit_event in words: the CLI's own sentence when a later result with
    is_error says the limit is reached (limit_words), else "Claude Code's weekly limit is used up
    (it resets 13 Oct 18:00)", the reset in local time when the event has it. Never empty: the
    callers test the words as true or false."""
    for event in later:
        if event.get("type") == "result" and event.get("is_error"):
            found = limit_words(event.get("result"))
            if found:
                return found
    window = LIMIT_WINDOWS.get(info.get("rateLimitType"), "usage")
    words = f"Claude Code's {window} limit is used up"
    resets = info.get("resetsAt")
    if isinstance(resets, (int, float)) and not isinstance(resets, bool) and resets > 0:
        try:
            moment = datetime.fromtimestamp(resets).astimezone()
            words += f" (it resets {moment.day} {moment.strftime('%b %H:%M')})"
        except (OverflowError, OSError, ValueError):
            pass
    return words


def signed_out(directory):
    """The words "the CLI is signed out: <its words>" when a failed call says so (SIGNED_OUT),
    else None; read where usage_limit reads (error events, and stderr error lines without their
    paths)."""
    directory = Path(directory)
    for event in read_events(directory / "stdout.jsonl"):
        for text in error_words(event):
            if SIGNED_OUT.search(text):
                return f"the CLI is signed out: {text.strip()[:300]}"
    for line in error_lines(directory):
        if SIGNED_OUT.search(PATH_WORD.sub(" ", line)):
            return f"the CLI is signed out: {line.strip()[:300]}"
    return None


def error_causes(error):
    causes, cause = [], error
    while cause is not None and len(causes) < 10:
        causes.append(cause)
        cause = cause.__cause__ or cause.__context__
    return causes


def limit_wait_reason(error, directory):
    """The CLI's words when a failed call hit the account's usage limit or found the CLI signed
    out (signed_out), or None: only a retryable() failure (not a cancellation, a timeout or a
    permanent failure) that is not a startup stall, whose call the provider did not refuse
    outright (HTTP 400/404/422 stay permanent), with such words in its errors. Such a call is not
    retried: it interrupts the run (kind "usage_limit")."""
    if not retryable(error) or startup_stall(error):
        return None
    if client_rejection(directory):
        return None
    return usage_limit(directory) or signed_out(directory)


def wait_kind(error, directory):
    """What a retryable failure is: "usage_limit" (the usage limit or a signed-out CLI: an
    interruption at once, nothing waits), "provider_unavailable" (a startup stall, 5xx, 429, 403,
    overload, network or stream words in the error, which names the provider's HTTP status
    (failure_text), or in the call's stderr) or "unknown"; the last two are transient, retried
    within the transient window (waiting.json's reason)."""
    if limit_wait_reason(error, directory):
        return "usage_limit"
    if startup_stall(error):
        return "provider_unavailable"
    text = " ".join(str(cause) for cause in error_causes(error))
    try:
        stderr = (Path(directory) / "stderr.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        stderr = ""
    text += " " + " ".join(
        line for line in stderr[-4000:].splitlines() if "codex_core::tools" not in line
    )
    # Without paths: a problem folder may be named "..._stream_..." or "..._timeout_...".
    return "provider_unavailable" if UNAVAILABLE.search(PATH_WORD.sub(" ", text)) else "unknown"


def waits_out(error, kind):
    """Whether a failure of an ask session is retried in the transient window or interrupts the
    run (the usage limit): the provider or the connection unavailable (a startup stall included),
    or the CLI exiting non-zero for no permanent reason. A call that completed with an unusable
    answer (malformed events, no completed turn) fails to its caller: an ask step with a schema
    tries again with its retry prompt."""
    return kind != "unknown" or any("Process exited" in str(c) for c in error_causes(error))


def startup_stall(error):
    """Whether a failed call stalled at startup (StartupStall anywhere in its causes)."""
    return any(isinstance(cause, StartupStall) for cause in error_causes(error))


# A failed attempt's records, moved aside before an ask session starts again in the same folder.
# response.txt too: a failed `codex exec --output-last-message` leaves an empty one ("no last agent
# message; wrote empty content"), which the next attempt would refuse to overwrite. Its prompt and
# request are copied there (ATTEMPT_COPIES) and stay for the next attempt, which writes its own: an
# attempt that resumes the session is sent the step's continue text.
ATTEMPT_COPIES = ("prompt.txt", "request.json")
ATTEMPT_RECORDS = (
    "launch.json",
    "stdout.jsonl",
    "stderr.txt",
    "process.json",
    "error.json",
    "usage.json",
    "reasoning.json",
    "reasoning.md",
    "warnings.json",
    "response.txt",
)


def set_aside(directory, label="failed"):
    """Move a failed attempt's records into directory/<label>-NN/ (copies of its prompt and
    request: ATTEMPT_COPIES); return that folder."""
    number = 1
    while (directory / f"{label}-{number:02d}").exists():
        number += 1
    folder = directory / f"{label}-{number:02d}"
    folder.mkdir(parents=True)
    for name in ATTEMPT_COPIES:
        if (directory / name).is_file():
            shutil.copyfile(directory / name, folder / name)
    for name in ATTEMPT_RECORDS:
        if (directory / name).exists():
            (directory / name).replace(folder / name)
    return folder


# --- Waiting calls: the transient window ------------------------------------------------------

RETRY_NOW = "retry-now"  # <run_dir>/retry-now: every waiting call tries again at once
WAITING_FILE = "waiting.json"  # <run_dir>/waiting.json: the calls waiting now (removed when none)


def retry_delay(failures, waited=0.0):
    """Seconds to wait before retry number `failures` (1 = the first) of a transient failure, or
    None when waiting that long would take the call's waiting (`waited`, so far) past
    TRANSIENT_WINDOW_SECONDS: the window is over, and the failure is an outage. A null window
    retries indefinitely at the configured delays (the last delay repeats). With no waits
    configured (runner.retries.waits_seconds: []) nothing is tried again: the first failure is an
    outage."""
    if not RETRY_DELAYS:
        return None
    delay = RETRY_DELAYS[min(max(failures, 1) - 1, len(RETRY_DELAYS) - 1)]
    if TRANSIENT_WINDOW_SECONDS is None:
        return delay
    return delay if waited + delay <= TRANSIENT_WINDOW_SECONDS else None


def problem_label(directory):
    """The problem_* folder a call's folder lies in, or None."""
    return next((part for part in Path(directory).parts if part.startswith("problem_")), None)


class Waits:
    """The calls of this process that wait to be tried again: <run_dir>/waiting.json, one console
    line when a call starts waiting and one when its wait is over, the run monitor's "waiting"
    figure, and <run_dir>/retry-now. The run directory is set by the search (configure()); without
    one nothing is written and retry-now is not looked for. Thread-safe."""

    def __init__(self):
        self.lock = threading.Lock()
        self.run_dir = None
        self.calls = {}
        self.serial = 0
        self.generation = 0

    def configure(self, run_dir):
        """Use run_dir (None: none) for waiting.json and retry-now; a stale waiting.json that a
        stopped process left is removed."""
        with self.lock:
            self.run_dir = Path(run_dir) if run_dir else None
            self.write()

    def begin(self, who, directory, reason, kind, plan, quiet=False):
        """A call starts waiting; returns its key. `who` names the call in plain words, as the
        records and the console show it: the model's name for an ask session ("judge"),
        "base model" for a harness's llm() call. quiet: no console line (the caller writes its
        own, as machine.py's hold does)."""
        with self.lock:
            self.serial += 1
            key = self.serial
            self.calls[key] = {
                "role": who,  # the key the web UI reads (waiting.json)
                "problem": problem_label(directory),
                "call": str(directory),
                "reason": kind,
                "attempts": 1,
                "last_error": str(reason)[:500],
                "since": round(time.time(), 1),
                "next_check": None,
                "state": "waiting",
            }
            self.write()
            retry = (
                f" Create {self.run_dir / RETRY_NOW} to try again at once." if self.run_dir else ""
            )
        if quiet:
            return key
        # As much of the reason as waiting.json keeps: a goal session's ends with "(HTTP <status>)".
        policy = (
            "and retries continue until the call succeeds or is stopped"
            if TRANSIENT_WINDOW_SECONDS is None else
            f"and the whole run pauses after {TRANSIENT_WINDOW_SECONDS / 60:g} minutes of waiting"
        )
        note(
            f"Waiting: the {who} call {directory} failed "
            f"({KIND_WORDS.get(kind, kind)}: {str(reason)[:500]}); it is tried again ({plan}), "
            f"{policy}.{retry}"
        )
        return key

    def update(self, key, **fields):
        with self.lock:
            if key in self.calls:
                self.calls[key].update(fields)
                self.write()

    def end(self, key, outcome, quiet=False):
        """A call's wait is over (outcome: "succeeded", "failed: ...", "cancelled"); quiet: no
        console line."""
        with self.lock:
            entry = self.calls.pop(key, None)
            self.write()
        if entry is not None and not quiet:
            waited = time.time() - entry["since"]
            who = entry["role"]
            note(
                f"Waiting over: the {who} call {entry['call']} {outcome} after "
                f"{waited:.0f} s and {entry['attempts']} attempts."
            )

    def write(self):
        """waiting.json as self.calls stands (under self.lock); never raises."""
        if self.run_dir is None:
            return
        path = self.run_dir / WAITING_FILE
        try:
            if not self.calls:
                path.unlink(missing_ok=True)
                return
            calls = list(self.calls.values())
            checks = [entry["next_check"] for entry in calls if entry["next_check"] is not None]
            write_json(
                path,
                {
                    "since": min(entry["since"] for entry in calls),
                    "reason": waiting_reason(calls),
                    "calls": calls,
                    "next_check": min(checks) if checks else None,
                    "retry_now_file": str(self.run_dir / RETRY_NOW),
                },
            )
        except OSError:
            pass

    def summary(self):
        """For monitor.jsonl: None, or {"calls", "reason", "since"} of the waiting calls."""
        with self.lock:
            if not self.calls:
                return None
            calls = list(self.calls.values())
        return {
            "calls": len(calls),
            "reason": waiting_reason(calls),
            "since": min(entry["since"] for entry in calls),
        }

    def retry_requested(self, generation):
        """Whether retry-now was asked for since `generation` (the file is consumed here)."""
        with self.lock:
            if self.run_dir is not None:
                try:
                    (self.run_dir / RETRY_NOW).unlink()
                except OSError:
                    pass
                else:
                    self.generation += 1
                    note(f"Found {self.run_dir / RETRY_NOW}: every waiting call tries again now.")
            return self.generation != generation


def waiting_reason(calls):
    """waiting.json's reason for these waiting calls: "provider_unavailable" when any of them is,
    else "unknown"."""
    kinds = {entry["reason"] for entry in calls}
    return "provider_unavailable" if "provider_unavailable" in kinds else "unknown"


WAITS = Waits()
KIND_WORDS = {
    "provider_unavailable": "the provider or the connection is unavailable",
    "machine_busy": "the machine is busy with other work (machine.py)",
    "unknown": "a transient failure",
}


def wait_plan(delay):
    """The words for how a call waits (console and warnings)."""
    return f"next attempt in {delay:g} s"


def retry_pause(delay, *, cancel_event=None, ended=None, key=None):
    """Wait `delay` seconds before a failed call is tried again: True to try it now, False when the
    call is no longer wanted: INTERRUPT or cancel_event is set, or ended() says so. <run_dir>/
    retry-now ends the wait at once. All of them are looked at every 0.2 s."""
    generation = WAITS.generation
    due = time.monotonic() + delay
    if key is not None:
        WAITS.update(key, next_check=round(time.time() + delay, 1), state="waiting")
    while True:
        stopped = cancel_event is not None and cancel_event.is_set()
        if INTERRUPT.is_set() or stopped or (ended is not None and ended()):
            return False
        if WAITS.retry_requested(generation):
            return True
        remaining = due - time.monotonic()
        if remaining <= 0:
            return True
        step = min(0.2, remaining)
        if cancel_event is not None:
            cancel_event.wait(step)
        else:
            time.sleep(step)


def stopped_record(directory, kind, detail):
    """error.json of a call that was stopped, not failed: by a pause, the account's usage limit or
    an outage (an Interruption). As goal.error_record writes it for a goal session: {"type":
    "Interruption", "kind", "detail", "error"}, with the record the call itself had written
    ("cause"). Never raises."""
    path = Path(directory) / "error.json"
    try:
        cause = read_json(path)
    except (OSError, ValueError):
        cause = None
    if isinstance(cause, dict) and cause.get("type") == "Interruption" and "cause" in cause:
        cause = cause["cause"]  # stopped twice (an outage, then the pause it asked for)
    record = {"type": "Interruption", "kind": kind, "detail": str(detail or "")}
    record["error"] = f"{kind}: {detail}" if detail else kind
    if cause is not None:
        record["cause"] = cause
    try:
        write_json(path, record)
    except OSError:
        pass


def interrupted_record(directory):
    """stopped_record with the reason of the run's pause (INTERRUPT), when one was asked for."""
    reason = INTERRUPT.reason()
    if reason is not None:
        stopped_record(directory, reason["kind"], reason["detail"])


def waiting_call(once, directory, who, cancel_event=None, *, on_retry=None):
    """An ask session that survives a short outage: a transient failure is tried again, in the
    same folder, as long as the transient window allows (retry_delay), each failed attempt's
    records first moved into the call's failed-NN/ folder (on_retry(that folder) can clear what the
    attempt left elsewhere: an ask step's move_aside names). `who` names the call in the waiting
    log (Waits.begin). It raises Interruption, and asks the whole run to pause, when the usage
    limit is reached, when the outage outlasts the window, and when INTERRUPT is set meanwhile;
    any other failure (permanent, or an unusable answer: waits_out) goes to the caller. Base model
    calls retry in Episode.call instead (new call-NNN folders, the episode's time accounting)."""
    failures, waited, key, attempts, outcome = 0, 0.0, None, 1, "failed"
    try:
        while True:
            INTERRUPT.check()
            try:
                result = once()
                outcome = "succeeded"
                return result
            except InfrastructureError as error:
                kind = wait_kind(error, directory) if retryable(error) else None
                if kind is None or not waits_out(error, kind):
                    outcome = f"failed: {str(error)[:200]}"
                    raise
                if INTERRUPT.is_set():  # a pause under way: this call is stopped, not failed
                    interrupted_record(directory)
                    INTERRUPT.check()
                if kind == "usage_limit":
                    outcome = "interrupted (usage limit)"
                    words = limit_wait_reason(error, directory) or str(error)
                    stopped_record(directory, "usage_limit", words)
                    raise interruption("usage_limit", words) from error
                failures += 1
                delay = retry_delay(failures, waited)
                if delay is None:
                    outcome = "interrupted (outage)"
                    words = outage_words(error, failures - 1, waited)
                    stopped_record(directory, "outage", words)
                    raise interruption("outage", words) from error
                kept = set_aside(directory)
                if on_retry is not None:
                    on_retry(kept)
                if key is None:
                    key = WAITS.begin(who, directory, str(error), kind, wait_plan(delay))
                else:
                    WAITS.update(key, attempts=attempts, last_error=str(error)[:500], reason=kind)
                if not retry_pause(delay, cancel_event=cancel_event, key=key):
                    outcome = "was cancelled"
                    INTERRUPT.check()
                    raise InfrastructureError("Evaluation cancelled") from error
                waited += delay
                attempts += 1
                WAITS.update(key, attempts=attempts, state="trying", next_check=None)
    finally:
        if key is not None:
            WAITS.end(key, outcome)


def outage_words(error, retries, waited):
    """The detail of an outage Interruption: what kept failing, and for how long it was tried."""
    return (
        f"the provider or the connection is still failing after {retries} retries over "
        f"{waited / 60:.0f} minutes: {str(error)[:300]}"
    )


def note(message):
    """A line on stderr; a closed or full log must not stop the caller."""
    try:
        print(message, file=sys.stderr, flush=True)
    except (OSError, ValueError, RuntimeError):  # RuntimeError: a signal handler printing
        pass


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    if temporary.is_symlink():  # a link a session left in its working folder: never written through
        temporary.unlink()
    temporary.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    temporary.replace(path)


# What a call's request.json may not show where a model reads it: the folders its session may not
# read (hidden, deny_read and access.hidden), which name the machine's other data and projects (a
# folder of `folders` such as the judge's references, Claude Code's project folders of other runs).
HIDDEN_FIELDS = ("hidden", "deny_read")


def private_request(directory):
    """Where a call's whole request.json goes when its folder is one a model may read: the same
    place under the records folder's private/ (RUN_TAG: the flow that runs; steps.private_path's
    rule), as <records>/private/<call folder>/request.json. None for a call folder already under
    private/ (a private step's) or outside the records folder (no flow runs: a direct call)."""
    if not RUN_TAG:
        return None
    records = Path(RUN_TAG).resolve()
    try:
        relative = Path(directory).resolve().relative_to(records)
    except ValueError:
        return None
    if relative.parts[:1] == ("private",):
        return None
    return records / "private" / relative / "request.json"


def write_request(directory, request):
    """A call's request.json. In a folder a model may read (rounds/: the next proposer reads every
    call's), without the folders its session may not read (HIDDEN_FIELDS, access.hidden), and
    naming the whole record under private/ instead (hidden_record: its path below the records
    folder); the session's sandbox is the same either way (launch.json)."""
    private = private_request(directory)
    if private is None:
        write_json(Path(directory) / "request.json", request)
        return
    write_json(private, request)
    public = {key: value for key, value in request.items() if key not in HIDDEN_FIELDS}
    if isinstance(request.get("access"), dict):
        public["access"] = {key: value for key, value in request["access"].items() if key != "hidden"}
    public["hidden_record"] = private.relative_to(Path(RUN_TAG).resolve()).as_posix()
    write_json(Path(directory) / "request.json", public)


# --- The processes a call starts: their environment, their tags, what they leave behind ---------
#
# Every CLI process (Codex, Claude Code, a goal session's app-server) gets of run.py's own
# environment only what the programs need (CLI_VARIABLES), as a harness gets only its own
# (child_environment): nothing of the program that started run.py (a terminal, the web UI, a Claude
# Code session), so no SSH agent socket and no messaging or session token. The runner's own
# variables come after it: the tags (process_tags), runner.claude_env, the model's env. A variable
# a CLI needs beyond these goes into the model's env (or runner.claude_env) in the workflow file.
CLI_VARIABLES = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "LANGUAGE", "TZ", "TERM", "TMPDIR",
    "CODEX_HOME", "CLAUDE_CONFIG_DIR",
    "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_RUNTIME_DIR",
    "__CF_USER_TEXT_ENCODING",
    # A machine that reaches the providers through a proxy, or with its own certificates.
    "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
    "http_proxy", "https_proxy", "all_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    # A CLI signed in with an API key or a token (`claude setup-token`), or pointed at another
    # endpoint, instead of an account in its own store.
    "ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_OAUTH_TOKEN",
    "OPENAI_API_KEY", "OPENAI_BASE_URL", "CODEX_API_KEY",
    # Windows.
    "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TEMP", "TMP", "USERPROFILE", "APPDATA",
    "LOCALAPPDATA", "PROGRAMDATA", "PROGRAMFILES", "SYSTEMDRIVE", "HOMEDRIVE", "HOMEPATH",
})
CLI_PREFIXES = ("LC_",)
# MH_RUN of the processes this run.py starts: the records folder of the flow it runs (engine.run
# sets it; None outside a flow). With MH_EPISODE (an episode's solver-NNN folder) and MH_CALL (one
# attempt of one call, or one launch of a harness) it tags every process the runner starts, and
# everything those start (Codex passes its environment on to every command): leftovers.py finds
# what they left running by these tags.
RUN_TAG = None
LEFTOVERS_FILE = "leftovers.json"  # what a sweep found, in the call's or the episode's folder


def cli_environment():
    """The part of run.py's environment that a CLI process gets (CLI_VARIABLES)."""
    windows = os.name == "nt"
    return {
        key: value
        for key, value in os.environ.items()
        if (key.upper() if windows else key) in CLI_VARIABLES or key.startswith(CLI_PREFIXES)
    }


def process_tags(episode=None, call=None):
    """The MH_ variables of a process the runner starts (see RUN_TAG)."""
    tags = {"MH_RUN": str(RUN_TAG)} if RUN_TAG else {}
    if episode:
        tags["MH_EPISODE"] = str(episode)
    if call:
        tags["MH_CALL"] = str(call)
    return tags


def new_tag():
    """A new MH_CALL: one attempt of one call, or one launch of a harness."""
    return uuid.uuid4().hex


def note_leftovers(directory, swept, what, when, where, to=None):
    """What a sweep found (leftovers.sweep's answer): kept in `directory`/leftovers.json when it
    found anything, with a warning only when something had to be stopped (or could not be): to
    WARN, at `where`, or appended to the list `to` (an episode's warnings, which result.json
    keeps). A process stuck while exiting is said to be stuck, never stopped. Returns the
    warning's text, or None. Never raises."""
    if not swept or not (swept.get("found") or swept.get("errors")):
        return None
    try:
        write_json(Path(directory) / LEFTOVERS_FILE, {"at": datetime.now().astimezone().isoformat(
            timespec="seconds"), "when": when, **swept})
    except OSError:
        pass
    if not (swept.get("killed") or swept.get("errors")):
        return None
    text = (
        f"{what} left processes running, found at {when}: {leftovers.stopped_words(swept)}; see "
        f"{Path(directory) / LEFTOVERS_FILE}"
    )
    if to is not None:
        to.append(text)
    else:
        warn(text, where)
    return text


def end_of_call(tag, directory, *, process=None, folders=(), since=None, left=False):
    """The end of one call attempt (execute; a goal session's shutdown). The CLI's own process, if
    it still runs (the call is stopped: a pause, a cancel, a limit, its timeout), is frozen and
    killed with everything below it, whatever session each is in (leftovers.stop_tree): the call's
    work in progress. Then what still carries the attempt's tag (MH_CALL), or was left behind in
    `folders` (an ask session's own working and temp folders, which no other call uses), is what
    the call left running: leftovers.sweep stops it, from `since` (epoch seconds) on, and
    note_leftovers keeps it in the call folder. `left`: what stop_tree found below the CLI counts
    as left running too (a goal session whose goal was complete). Returns the sweep's answer, or
    None where processes cannot be listed (Windows). Never raises."""
    if not leftovers.supported() or not (tag or folders):
        return None
    try:
        stopped = leftovers.empty()
        if process is not None and process.poll() is None:
            stopped = leftovers.stop_tree(process.pid)
        swept = leftovers.sweep(call=tag, folders=folders, since=since)
        if left:
            below = {key: [item for item in stopped[key] if item.get("why") != ["root"]]
                     for key in ("found", "killed", "stuck", "gone")}
            for key, items in below.items():
                swept[key] = items + swept[key]
    except Exception as error:  # noqa: BLE001 -- the end of a call must never fail it.
        swept = {**leftovers.empty(), "errors": [f"the sweep failed: {error!r}"]}
    note_leftovers(directory, swept, f"The call {directory}", "the end of the call",
                   {"source": "call", "where": str(directory)})
    return swept


def stop_process(process):
    """Kill a process with its process group (its tree on Windows), then reap it."""
    if os.name == "nt":
        if process.poll() is None:
            subprocess.run(
                ["taskkill", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
    else:
        # Our own group: the process was started with start_new_session and is not reaped yet.
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except OSError:
            pass
    if process.poll() is None:
        process.kill()
    try:
        process.wait(timeout=REAP_GRACE)
    except subprocess.TimeoutExpired:
        pass  # Killed but stuck exiting (macOS can hold a process in state UE); do not hang.


def execute(
    command,
    directory,
    *,
    cwd,
    timeout=0,
    stdin="",
    cancel_event=None,
    env=None,
    on_start=None,
    startup_timeout=0,
    watch=None,
    folders=(),
    route=None,
):
    """0 means unlimited. Always retain launch details, output, and failure details.

    The child's environment is cli_environment(), then the tags (process_tags: MH_RUN, and an
    MH_CALL of its own, which launch.json keeps as "tag"), then `env` (Claude Code's settings, a
    model's env, a base model's MH_EPISODE). `on_start(process)` is called once the process runs
    (the episode's memory sampler registers its pid). startup_timeout > 0: raise StartupStall
    (after killing the process) when the process has written nothing to stdout.jsonl that many
    seconds after its start. watch(), if given, is called about every 0.2 s while the process runs
    (a Codex session reads its thread id there). The call is stopped (the CLI killed with
    everything below it) within 0.2 s of cancel_event being set (InfrastructureError "Evaluation
    cancelled") or of INTERRUPT being set (Interruption: the run is pausing). However the call
    ends, end_of_call then stops what it left running: what carries its MH_CALL, and what was left
    behind in `folders` (an ask session's own folders)."""
    INTERRUPT.check()  # Nothing starts while the run pauses.
    directory.mkdir(parents=True, exist_ok=True)
    started, begun, tag = time.monotonic(), time.time(), new_tag()
    launch = {"command": command, "cwd": str(cwd), "timeout_seconds": timeout, "tag": tag}
    if route is not None:
        launch["route"] = route
    write_json(directory / "launch.json", launch)
    process = feeder = None
    try:
        with (
            (directory / "stdout.jsonl").open("w", encoding="utf-8") as out,
            (directory / "stderr.txt").open("w", encoding="utf-8") as err,
        ):
            if cancel_event is not None and cancel_event.is_set():
                raise InfrastructureError("Evaluation cancelled")
            process = subprocess.Popen(
                command,
                cwd=cwd,
                stdin=subprocess.PIPE,
                stdout=out,
                stderr=err,
                text=True,
                encoding="utf-8",
                start_new_session=os.name != "nt",
                env={
                    **cli_environment(),
                    "PYTHONIOENCODING": "utf-8",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    **process_tags(call=tag),
                    **(env or {}),
                },
            )
            # The process, by pid and start time (its own process group), so that a later call
            # can stop it when this process is gone and the CLI is still running (stop_leftovers).
            launch.update(pid=process.pid, started=process_start(process.pid))
            write_json(directory / "launch.json", launch)
            if on_start is not None:
                try:
                    on_start(process)
                except Exception:  # noqa: BLE001, S110 -- bookkeeping must not fail the call.
                    pass
            # Poll, so that INTERRUPT and cancel_event work with unlimited deadlines too, and so
            # that a call that never prints its first event is noticed. The prompt is written by
            # a thread of its own: communicate() cannot resume writing a prompt larger than the
            # pipe buffer after a timeout (it refuses the input a second time), so the CLI would
            # wait for the rest of it forever.
            feeder = threading.Thread(
                target=feed, args=(process.stdin, stdin), name="stdin", daemon=True
            )
            feeder.start()
            spoke = not startup_timeout
            while True:
                INTERRUPT.check()
                if cancel_event is not None and cancel_event.is_set():
                    raise InfrastructureError("Evaluation cancelled")
                if watch is not None:
                    watch()
                if not spoke:
                    spoke = os.fstat(out.fileno()).st_size > 0
                    if not spoke and time.monotonic() - started > startup_timeout:
                        raise StartupStall(
                            f"The CLI printed nothing within {startup_timeout:g} s of its "
                            f"start (a startup stall); see {directory}"
                        )
                remaining = timeout - (time.monotonic() - started) if timeout else 0.2
                if remaining <= 0:
                    raise subprocess.TimeoutExpired(command, timeout)
                try:
                    process.wait(timeout=min(0.2, remaining))
                    break
                except subprocess.TimeoutExpired:
                    pass
        if process.returncode:
            raise InfrastructureError(f"Process exited {process.returncode}; see {directory}")
    except BaseException as error:
        record = {"type": type(error).__name__, "error": str(error)}
        if isinstance(error, Interruption):  # stopped, not failed: what stopped it
            record.update(kind=error.kind, detail=error.detail)
        write_json(directory / "error.json", record)
        raise
    finally:
        if process is not None:
            # The CLI, if it still runs, with everything below it, then what the call left
            # running: tools must not outlive it, writing into the folder a retry or the next call
            # uses (end_of_call). Then its own group, and on Windows its tree.
            end_of_call(tag, directory, process=process, folders=folders, since=begun - 2)
            if process.poll() is None:
                stop_process(process)
        if feeder is not None:
            feeder.join(timeout=5)  # The child has exited or was killed: the write has ended.
        if process is not None and os.name != "nt":
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except OSError:
                pass
        write_json(
            directory / "process.json",
            {
                "elapsed_seconds": time.monotonic() - started,
                "exit_code": process.returncode if process else None,
            },
        )


def process_start(pid):
    """A running process's start time as `ps` gives it ("Fri Oct  9 14:36:02 2026"), or None (no
    such process, `ps` failed, or Windows). A pid alone is reused; pid and start time are not."""
    if os.name == "nt" or not isinstance(pid, int):
        return None
    try:
        found = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    words = found.stdout.split()
    return " ".join(words) if found.returncode == 0 and words else None


def stop_leftovers(folders, directory):
    """Before a step or an episode goes on after a stop (whether its next call resumes a session,
    starts a new one in the same folder, or is never asked for): a CLI of one of its earlier
    calls (`folders`) that still runs is stopped with its process group (SIGKILL), with a warning.
    That happens when the runner was killed during the call (an outside kill, the system ending it
    for memory): execute() never stopped the CLI, which runs in its own process group, and it
    would go on working in the same session and working folder. A call whose execute() ended has a
    process.json; the process is matched by pid and start time (launch.json)."""
    for folder in folders:
        folder = Path(folder)
        if (folder / "process.json").exists():
            continue
        try:
            launch = read_json(folder / "launch.json")
        except (OSError, ValueError):
            continue
        pid, started = launch.get("pid"), launch.get("started")
        if not isinstance(pid, int) or not started or process_start(pid) != started:
            continue
        for kill in (os.killpg, os.kill):
            try:
                kill(pid, signal.SIGKILL)
                break
            except OSError:
                continue
        deadline = time.monotonic() + 5  # not our child: it cannot be waited for
        while time.monotonic() < deadline and process_start(pid) == started:
            time.sleep(0.1)
        warn(
            f"The CLI of {folder} (pid {pid}) was still running, although its call had ended "
            f"without it (the runner was stopped from outside): it was stopped with its process "
            f"group before {directory} goes on.",
            {"source": "call", "where": str(directory)},
        )


def feed(stream, text):
    """Write a prompt to a child's stdin and close it; a child that is gone ends the write."""
    try:
        if text:
            stream.write(text)
    except (OSError, ValueError):
        pass
    finally:
        try:
            stream.close()
        except (OSError, ValueError):
            pass


def record_reasoning(directory, *, backend="codex", enabled=True):
    """Extract exposed summaries from CLI events, including interrupted calls."""
    try:
        summaries, warnings = {}, []
        claude_message, claude_blocks = None, {}
        with (directory / "stdout.jsonl").open(encoding="utf-8", errors="replace") as stream:
            for line_number, line in enumerate(stream, 1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    warnings.append(f"Skipped malformed JSON at stdout.jsonl:{line_number}")
                    continue
                if not enabled:
                    continue
                if backend == "claude":
                    try:
                        claude_message = capture_claude_reasoning(
                            event, line_number, summaries, claude_message, claude_blocks
                        )
                    except (TypeError, AttributeError):
                        warnings.append(
                            f"Skipped malformed reasoning at stdout.jsonl:{line_number}"
                        )
                    continue
                if not isinstance(event, dict) or event.get("type") not in (
                    "item.started",
                    "item.updated",
                    "item.completed",
                ):
                    continue
                item = event.get("item")
                if not isinstance(item, dict) or item.get("type") != "reasoning":
                    continue
                text = item.get("text")
                if not isinstance(text, str) or not text.strip():
                    # An app-server item (a codex-cli-v1 call's stdout.jsonl) has no text, but
                    # its summary parts: texts, or {text} (goal.exec_item joins them the same way).
                    parts = item.get("summary") if isinstance(item.get("summary"), list) else []
                    parts = [part.get("text") if isinstance(part, dict) else part for part in parts]
                    text = "\n\n".join(
                        part for part in parts if isinstance(part, str) and part.strip()
                    )
                if not text.strip():
                    continue
                identifier = item.get("id")
                identifier = identifier if isinstance(identifier, str) else None
                # CLI updates are snapshots, not deltas. Retain the latest text per item.
                key = ("id", identifier) if identifier else ("line", line_number)
                summaries[key] = {
                    "item_id": identifier,
                    "event": event["type"],
                    "line": line_number,
                    "text": text,
                }
        records = list(summaries.values())
        write_json(
            directory / "reasoning.json",
            {
                "source": "stdout.jsonl",
                "backend": backend,
                "summaries": records,
                "warnings": warnings,
            },
        )
        blocks = [
            "# Reasoning summaries",
            (
                "Model-provided reasoning text exposed by the CLI, not hidden internal reasoning. "
                "These may be incomplete; no additional model call generated this report."
            ),
        ]
        if not records:
            blocks.append(
                "No reasoning summaries were emitted in the captured events. "
                "This does not mean the model did not reason."
            )
        if not enabled:
            blocks.append("Derived reasoning capture disabled. The raw event stream is retained.")
        for index, record in enumerate(records, 1):
            state = (
                "completed item"
                if record["event"] in {"item.completed", "assistant"}
                else "partial item"
            )
            blocks += [
                f"## Summary {index} ({state}; stdout.jsonl:{record['line']})",
                record["text"],
            ]
        if warnings:
            blocks += ["## Capture warnings", "\n".join(warnings)]
        (directory / "reasoning.md").write_text("\n\n".join(blocks) + "\n", encoding="utf-8")
    except (OSError, ValueError, TypeError, AttributeError) as error:
        # Bookkeeping must not hide the invocation's original result or exception.
        print(f"Warning: reasoning report incomplete in {directory}: {error}", file=sys.stderr)


def capture_claude_reasoning(event, line, summaries, message_id, blocks):
    """Keep exposed thinking blocks, including partial deltas; never decode redacted blocks."""
    if not isinstance(event, dict) or event.get("parent_tool_use_id"):
        return message_id
    if event.get("type") == "stream_event":
        part = event.get("event", {})
        if not isinstance(part, dict):
            return message_id
        kind, index = part.get("type"), part.get("index")
        if kind == "message_start":
            message_id = part.get("message", {}).get("id") or f"line-{line}"
            blocks.clear()
        elif (
            kind == "content_block_start"
            and part.get("content_block", {}).get("type") == "thinking"
        ):
            thinking = part["content_block"].get("thinking", "")
            if isinstance(thinking, str):
                blocks[index] = thinking
        elif (
            kind == "content_block_delta" and part.get("delta", {}).get("type") == "thinking_delta"
        ):
            thinking = part["delta"].get("thinking", "")
            if isinstance(thinking, str):
                blocks[index] = blocks.get(index, "") + thinking
        if blocks.get(index):
            summaries[(message_id, index)] = {
                "item_id": f"{message_id}:{index}",
                "event": "stream_event",
                "line": line,
                "text": blocks[index],
            }
    elif event.get("type") == "assistant":
        message = event.get("message", {})
        for index, block in enumerate(message.get("content", [])):
            if (
                isinstance(block, dict)
                and block.get("type") == "thinking"
                and isinstance(block.get("thinking"), str)
                and block["thinking"].strip()
            ):
                identifier = message.get("id") or f"line-{line}"
                summaries[(identifier, index)] = {
                    "item_id": f"{identifier}:{index}",
                    "event": "assistant",
                    "line": line,
                    "text": block["thinking"],
                }
    return message_id


# --- OS sandboxes -------------------------------------------------------------------------


@dataclass(frozen=True)
class Access:
    """What a sandboxed process may touch beyond the system minimum and its working folder. temp:
    a temp folder of its own (its TMPDIR; Claude Code's CLAUDE_CODE_TMPDIR), read and written like
    its working folder, made before the call and emptied after it (call_temp); None: none."""

    read: tuple = ()
    write: tuple = ()
    network: bool = False
    temp: object = None

    def describe(self):
        found = {
            "read": [str(path) for path in self.read],
            "write": [str(path) for path in self.write],
            "network": bool(self.network),
        }
        if self.temp:
            found["temp"] = str(self.temp)
        return found


def sandbox_available():
    """Whether OS sandboxes work here: `codex` on PATH (profiles, `codex sandbox`), not Windows."""
    return os.name != "nt" and shutil.which("codex") is not None


def real(path):
    return Path(os.path.realpath(path))


def link_folders(path):
    """Folders that hold each symlink met while resolving path: exec needs to read them."""
    folders, parts = [], list(Path(os.path.abspath(path)).parts)
    current, hops = Path(parts.pop(0)), 0
    while parts:
        candidate = current / parts.pop(0)
        if candidate.is_symlink() and hops < 40:
            hops += 1
            folders.append(real(current))
            target = Path(os.readlink(candidate))
            parts = [*target.parts[1:], *parts] if target.is_absolute() else [*target.parts, *parts]
            current = Path(target.anchor) if target.is_absolute() else current
        else:
            current = candidate
    return folders


def codex_roots(executable="codex"):
    """Codex re-runs its own binary inside the sandbox: its PATH folder, links and package."""
    found = shutil.which(executable)
    if not found:
        return []
    roots = [real(Path(found).parent), *link_folders(found), real(found).parent.parent]
    return list(dict.fromkeys(roots))


def base_roots(executable="codex"):
    """Readable in every profile: tool roots that exist, this Python, and the Codex install."""
    roots = [real(path) for path in TOOL_ROOTS if Path(path).exists()]
    roots += [real(sys.base_prefix), *codex_roots(executable)]
    return list(dict.fromkeys(roots))


def granted(paths):
    """Absolute paths of an Access field; '' and '.' (a disabled setting) grant nothing."""
    result = []
    for path in paths:
        if path is None or str(path).strip() in ("", "."):
            continue
        if not Path(path).is_absolute():
            raise ValueError(f"Sandbox paths must be absolute: {path}")
        result.append(Path(path))
    return result


# Codex 0.160.0 adds /private/tmp and /private/var/tmp, readable and writable, to every permission
# profile, also to one that writes nothing (the judge's), though no flag asks for them: every
# session would read and write the temp folders of the whole machine (other Claude Code sessions'
# scratch files, copies of a run's records). Every profile denies them instead (TMP_DENIED), and
# $TMPDIR (":tmpdir") unless the call has a temp folder of its own (Access.temp: its TMPDIR,
# granted "write"; ":tmpdir" would deny it too). A deeper entry wins over these denials: a working
# folder under /private/tmp stays writable (all checked with `codex sandbox`, 2026-10-09). A path
# that this machine does not have (/private/var/tmp off macOS) is left out.
TMP_DENIED = {":slash_tmp": "deny", "/private/var/tmp": "deny"}
# The resolver's files: a profile with network reads where they lead. On Ubuntu /etc/resolv.conf
# is a link to /run/systemd/resolve/stub-resolv.conf, which :minimal leaves out, so with network
# no host name resolved (curl: "Could not resolve host"; checked with `codex sandbox`, 2026-10-17).
RESOLVER_FILES = ("/etc/resolv.conf", "/etc/hosts", "/etc/nsswitch.conf")


def profile_entries(access, *, workspace=None, executable="codex"):
    """The filesystem table of a Codex permission profile; paths are real and must exist (a
    folder to write, or the temp folder, is made). Every profile denies the machine's temp folders
    (TMP_DENIED); its own temp folder, a deeper entry, stays writable. A profile with network also
    reads the resolver's files (RESOLVER_FILES), wherever their links lead."""
    entries = {":minimal": "read"}
    for path in base_roots(executable):
        entries[str(path)] = "read"
    for path in granted(access.read):
        if path.exists():
            entries[str(real(path))] = "read"
    if access.network:
        for path in RESOLVER_FILES:
            if Path(path).exists():
                entries[str(real(path))] = "read"
    writes = granted(access.write)
    for path in writes:
        path.mkdir(parents=True, exist_ok=True)
        entries[str(real(path))] = "write"
    if access.temp:
        Path(access.temp).mkdir(parents=True, exist_ok=True)
        entries[str(real(access.temp))] = "write"
    if workspace:
        entries[":workspace_roots"] = {".": workspace}
    entries.update({path: mode for path, mode in TMP_DENIED.items()
                    if path.startswith(":") or Path(path).is_dir()})
    if not access.temp:
        entries[":tmpdir"] = "deny"
    return entries


def inherited_openai_base_url_arguments(command=(), overrides=None, environment=None):
    """Inherit only the built-in OpenAI URL while ignoring other user settings."""
    selected = {}
    for index, argument in enumerate(command):
        value = None
        if argument in ("-c", "--config") and index + 1 < len(command):
            value = command[index + 1]
        elif argument.startswith("--config="):
            value = argument.split("=", 1)[1]
        elif argument.startswith("-c") and len(argument) > 2:
            value = argument[2:]
        if value is not None:
            key, separator, literal = value.partition("=")
            if separator:
                try:
                    parsed = (
                        tomllib.loads("value=" + literal)["value"]
                        if tomllib else literal.strip()
                    )
                except ValueError:
                    parsed = literal.strip()
                selected[key.strip()] = parsed
    selected.update(overrides or {})
    explicit_openai = any(
        key == "model_providers.openai" or key.startswith("model_providers.openai.")
        for key in selected
    )
    providers = selected.get("model_providers")
    explicit_openai |= isinstance(providers, dict) and "openai" in providers
    if (selected.get("model_provider", "openai") != "openai"
            or "openai_base_url" in selected or explicit_openai):
        return []
    effective = {**os.environ, **(environment or {})}
    if effective.get("OPENAI_BASE_URL", "").strip() or tomllib is None:
        return []
    user_home = Path(effective.get("HOME") or Path.home())
    configured_home = effective.get("CODEX_HOME")
    if configured_home == "~" or (configured_home or "").startswith("~/"):
        home = user_home / configured_home[2:]
    else:
        home = Path(configured_home).expanduser() if configured_home else user_home / ".codex"
    try:
        with (home / "config.toml").open("rb") as stream:
            value = tomllib.load(stream).get("openai_base_url")
    except (OSError, ValueError):
        return []
    if not isinstance(value, str) or not value.strip():
        return []
    quoted = json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    return ["-c", "openai_base_url=" + quoted]


def toml_value(value):
    """TOML for a -c override: JSON-style quoted strings, inline tables, arrays, numbers."""
    if isinstance(value, dict):
        return (
            "{" + ", ".join(f"{toml_value(str(k))}={toml_value(v)}" for k, v in value.items()) + "}"
        )
    if isinstance(value, (list, tuple)):
        return "[" + ", ".join(toml_value(item) for item in value) + "]"
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")
    return json.dumps(value)


def toml_key(name):
    """A table name as part of a -c key: bare when TOML allows it, else quoted."""
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else toml_value(name)


def profile_arguments(name, entries, network=False):
    """`-c` flags that define permission profile `name` and make it the default."""
    key = toml_key(name)
    arguments = ["-c", f"permissions.{key}.filesystem={toml_value(entries)}"]
    if network:
        arguments += ["-c", f"permissions.{key}.network={{enabled=true}}"]
    return arguments + ["-c", f"default_permissions={toml_value(name)}"]


def hidden_paths(paths, workspace, kept=()):
    """Paths to hide from a session: `paths`, except that a path which holds the working folder
    or one of the `kept` folders (what the session may read or write) is replaced, level by level,
    by its other entries, so that those folders stay reachable."""
    keep = [real(workspace), *(real(path) for path in granted(kept))]
    hidden = set()
    for path in granted(paths):
        path = real(path)
        inside = [folder for folder in keep if folder == path or path in folder.parents]
        if not inside:
            hidden.add(path)
        elif path not in inside:  # an ancestor of what is kept: open it up
            hidden.update(open_up(path, inside))
    return sorted(hidden)


def open_up(folder, kept):
    """The entries of `folder`, and of its folders on the way down to the `kept` folders inside
    it, that lead to none of them."""
    hidden = []
    for child in folder.iterdir():
        inside = [path for path in kept if path == child or child in path.parents]
        if not inside:
            hidden.append(child)
        elif child not in inside:
            hidden += open_up(child, inside)
    return hidden


# --- Model calls --------------------------------------------------------------------------


@dataclass
class Session:
    """What one CLI call may do. steps.ask builds it from an ask step; an episode builds a base
    model's. Nothing in runtime.py looks at a step's or a model's name: they are only recorded.

    kind        "ask" (a session of an ask step) or "base_model" (an llm() call of a harness)
    step        what the call is for, recorded in request.json: "rounds/02/proposal", or for a base
                model the episode's call ("solver-001/call-003")
    model_name  the models entry's name ("proposer", "judge", "base_model"), recorded
    tools       ask: file tools and a shell in the working folder (Claude: Read, Write, Edit, Glob,
                Grep, Bash; Codex: its shell and file edits); without, none and the working folder
                is read-only. Base models use their entry's own tools and shell settings.
    ultracode   Claude only: the sub-agent tools (Agent, Workflow, TaskOutput, TaskStop,
                ToolSearch), enableWorkflows and --forward-subagent-text. (A base model's
                sub-agents are its entry's ultracode setting: see uses_ultracode)
    access      the folders it may read and write besides its working folder, and the network
    hidden      paths it may not read (SPEC 5.9, computed by steps.hidden_paths): Claude gets
                deny rules for those its file tools could reach (in_reach) and its shell's
                denyRead, Codex profiles are allowlists anyway
    profile     the Codex permission profile's name: mh_<model name> for ask, mh_base_model
    schema      the JSON Schema file of an answer (Codex: --output-schema)
    session_id  Claude: the id of a kept session (--session-id) or of the session to resume
                (--resume); Codex: the thread to resume
    resume      True: resume session_id (Claude --resume, `codex exec resume`)
    keep        True (the default): the CLI keeps the session, so that it can be resumed (Claude:
                --session-id, with a new id when there is none; Codex: no --ephemeral, and its
                thread id is reported). False only for an ask step with resume_session: false
                (Claude: --no-session-persistence; Codex: --ephemeral)
    resumed_from  the call folder of the session this call resumes (request.json)
    replaces    the call folder of a session that could not be resumed (the CLI no longer had it,
                or never kept it), for the new session that takes its place (request.json)
    earlier     the call folders of the session's earlier calls, oldest first, for a call that
                resumes it: the CLIs report the running total of a resumed session, and what the
                last of these reported is taken off (session_totals)
    env         environment variables added to the CLI's process after runner.claude_env and the
                model's env
    record      more fields for request.json (steps.ask: template, template_sha256, values)
    shell_reads what a Claude Code session's shell may read besides its folders, and its file
                tools may not (runner.repository_readable: the repository's .venv)
    """

    kind: str = "ask"
    step: str = ""
    model_name: str = ""
    tools: bool = False
    ultracode: bool = False
    access: Access = field(default_factory=Access)
    hidden: tuple = ()
    profile: str = BASE_PROFILE
    schema: Path | None = None
    session_id: str | None = None
    resume: bool = False
    keep: bool = True
    resumed_from: str | None = None
    replaces: str | None = None
    earlier: tuple = ()
    env: dict = field(default_factory=dict)
    record: dict = field(default_factory=dict)
    shell_reads: tuple = ()

    def kept(self):
        """Whether the CLI keeps this session (it can be resumed later)."""
        return self.keep or self.resume or self.session_id is not None

    def label(self):
        """The call in plain words, for the waiting log and warnings."""
        return self.model_name or ("base model" if self.kind == "base_model" else self.kind)


def uses_ultracode(model, session):
    """Whether a Claude Code call has the sub-agent tools: an ask session's own setting
    (Session.ultracode, from its step), a base model's its entry's `ultracode` setting (as its
    tools and shell are). Never for Codex, which has no ultracode: a Codex call has sub-agents
    when its model's `sub_agents` is true (codex_sub_agents)."""
    if model.get("backend") != "claude":
        return False
    return bool(session.ultracode) if session.kind == "ask" else bool(model.get("ultracode", False))


# A Codex model's `sub_agents: true` (the workflow file): Codex's sub-agents for every call of that
# model, exec calls and goal sessions alike (an ask session's or a base model's).
# runner.codex_settings switches them off (agents.enabled false) for every other call; the calls of
# this model get runner.codex_sub_agents (CODEX_SUB_AGENTS) after it, so that it wins. In Codex
# 0.160.0 the model then has the collaboration tools (spawn_agent, wait_agent, send_message,
# followup_task, interrupt_agent, list_agents). A sub-agent runs at
# agents.default_subagent_reasoning_effort, which these calls get as the model's own effort (max:
# every agent at max), unless spawn_agent names another effort or model (the shipped files take
# both out of the tool: expose_spawn_agent_model_overrides false); the effort ultra stays Codex's
# own (xhigh per agent for gpt-6.1-sol and gpt-6-astra). Codex reports a sub-agent's tokens apart
# from the call's: they are added from Codex's session files (sub_agent_usage), and a goal session
# also counts the sub-agents' own token reports as they come (goal.py).


def codex_sub_agents(model):
    """Whether the Codex calls of a model run with Codex's sub-agents: its `sub_agents` is true
    (any other value is false; run.py check warns about one that is not true or false).
    request.json records it (sub_agents) with the settings given (sub_agent_settings)."""
    return model.get("sub_agents") is True


def sub_agent_settings(model):
    """The -c settings a call of `model` gets after runner.codex_settings: when its sub_agents is
    true, the sub-agents' default effort (the model's own) and runner.codex_sub_agents, which may
    set another; else none."""
    if not codex_sub_agents(model):
        return {}
    effort = model.get("effort")
    if not isinstance(effort, str):
        return dict(CODEX_SUB_AGENTS)
    return {"agents.default_subagent_reasoning_effort": effort, **CODEX_SUB_AGENTS}


# A model's `fast: true` (the workflow file). Codex: the service tier "priority", which Codex calls
# Fast (~/.codex/models_cache.json: about 1.5-2x speed for more usage; for a model that does not
# offer it, Codex leaves the tier out of its requests and says so in its log). Claude Code: the
# fastMode setting in --settings, the opt-in a --print session needs (Opus models only, where the
# account has fast mode; elsewhere the CLI keeps it off and the call goes on as usual). The model
# is told nothing.
CODEX_FAST_TIER = "priority"


def fast_mode(model):
    """Whether a call runs in fast mode: its model's `fast` is true. Any other value is false
    (run.py check warns about one that is not true or false). request.json records it."""
    return model.get("fast") is True


# A call's own Codex options: llm(prompt, model=None, goal=False, codex={...}). A harness may set,
# call by call, the named options below, as far as the workflow file offers them for the base model
# (models.<name>.call_options: an option and what it may be: a list of values, {min, max} for a
# whole number, or text; a missing option is not offered; Codex base models only). The controller
# checks every option before the call (Episode.invalid: a bad one is a ValueError in the harness,
# and no call is made) and then sets exactly one Codex setting for each, in the exec call and in
# the goal session alike (codex_once, goal.config_overrides and the goal thread's config). Nothing
# else of Codex can be set: not the sandbox, the approvals, the model, the service tier, the
# sub-agents, nor any path (a path-valued setting is read by the Codex process, outside the
# sandbox: base_instructions is a text, which the controller writes into the call folder). The
# goal token budget is not offered: goal.py takes a goal stopped at its budget (budgetLimited) for
# a permanent failure. workflow.py has the same table (CALL_OPTIONS), for run.py check.
#   option: (the Codex setting, its kind, the values it may take: a choice's values, a whole
#   number's bounds, a text's length in characters)
CALL_OPTIONS = {
    "effort": ("model_reasoning_effort", "choice", ("low", "medium", "high", "xhigh", "max")),
    "verbosity": ("model_verbosity", "choice", ("low", "medium", "high")),
    "web_search": ("web_search", "choice", ("disabled", "cached", "live")),
    "web_context": ("tools.web_search.context_size", "choice", ("low", "medium", "high")),
    "compact_tokens": ("model_auto_compact_token_limit", "number", (20000, 400000)),
    "tool_output_tokens": ("tool_output_token_limit", "number", (500, 50000)),
    "shell": ("features.shell_tool", "choice", (True, False)),
    "developer_instructions": ("developer_instructions", "text", (0, 16000)),
    "base_instructions": ("model_instructions_file", "text", (200, 60000)),
}
# The options that are settings of the model's own (with_call_options lays them over its profile,
# so that what follows from them follows: the sub-agents' effort, the items a call may show,
# request.json's "model").
PROFILE_OPTIONS = {"effort": "effort", "web_search": "web_search",
                   "compact_tokens": "compact_tokens"}
# How open web search is: a call's web_search is never more open than its model's own.
WEB_SEARCH_RANK = {"disabled": 0, "cached": 1, "indexed": 2, "live": 3}
# The profile key of a call's own Codex settings (with_call_options). A workflow file's model
# entry never brings it: Episode leaves it out of its models, and only a base model's call reads it.
CALL_SETTINGS = "call_settings"
BASE_INSTRUCTIONS_FILE = "base_instructions.md"  # in the call folder: model_instructions_file


def same_value(value, allowed):
    """Whether value is one of `allowed` with its type too (True is not 1, "1" is not 1)."""
    return any(value == item and type(value) is type(item) for item in allowed)


def whole_number(value):
    return isinstance(value, int) and not isinstance(value, bool)


def offered_options(model):
    """What a base model offers a harness (llm.options), as the controller honours it: its
    call_options without what it cannot take (an unknown option, a value outside CALL_OPTIONS, a
    spec of the wrong kind, web_search more open than the model's own, shell when the model has no
    tools), each range held to the hard bounds. {} for a model that is not Codex's. run.py check
    warns about each of these (workflow.check_call_options)."""
    offer = model.get("call_options")
    if model.get("backend") != "codex" or not isinstance(offer, dict):
        return {}
    own = WEB_SEARCH_RANK.get(model.get("web_search", "live"), 0)
    found = {}
    for name, spec in offer.items():
        if name not in CALL_OPTIONS:
            continue
        _, kind, allowed = CALL_OPTIONS[name]
        if kind == "choice" and isinstance(spec, list):
            values = []
            for value in spec:
                if same_value(value, allowed) and not same_value(value, values):
                    values.append(value)
            if name == "web_search":
                values = [value for value in values if WEB_SEARCH_RANK[value] <= own]
            if name == "shell" and model.get("tools", True) is not True:
                values = [value for value in values if value is False]
            if values:
                found[name] = values
        elif kind == "number" and isinstance(spec, dict) and spec and set(spec) <= {"min", "max"}:
            low, high = spec.get("min", allowed[0]), spec.get("max", allowed[1])
            if whole_number(low) and whole_number(high):
                low, high = max(low, allowed[0]), min(high, allowed[1])
                if low <= high:
                    found[name] = {"min": low, "max": high}
        elif kind == "text" and spec == "text":
            found[name] = "text"
    return found


def option_value_problem(name, value, spec, model, label):
    """Why `value` is not one that the offer `spec` (offered_options) allows for the option
    `name` of the base model `label`, or None."""
    _, kind, allowed = CALL_OPTIONS[name]
    if kind == "choice":
        if not same_value(value, spec):
            why = ""
            if name == "web_search":
                own = model.get("web_search", "live")
                why = f" (never more open than its own web_search, {own})"
            elif name == "shell" and model.get("tools", True) is not True:
                why = " (it has no tools: never a shell)"
            return f"llm codex {name} is {value!r}; {label} offers {spec}{why}"
        return None
    if kind == "number":
        if not whole_number(value) or not spec["min"] <= value <= spec["max"]:
            return (f"llm codex {name} must be a whole number from {spec['min']} to "
                    f"{spec['max']}, not {value!r}")
        return None
    low, high = allowed
    if not isinstance(value, str):
        return f"llm codex {name} must be a text, not {type(value).__name__}"
    if not low <= len(value) <= high:
        return (f"llm codex {name} must have {low} to {high} characters, not {len(value)}")
    if name == "developer_instructions" and "\x00" in value:
        return f"llm codex {name} must not hold a NUL character"
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return f"llm codex {name} is not valid Unicode text"
    return None


def call_option_problem(codex, model, label):
    """Why the Codex options of an llm() call are not ones that its base model (`model`, named
    `label`) offers, or None. `codex` is what the harness gave: None or a dict of named options; a
    None value leaves that option to the model's own setting. The harness gets a ValueError with
    these words, and no call is made."""
    if codex is None:
        return None
    if not isinstance(codex, dict):
        return "llm codex must be a dict of named Codex options, or None"
    offered = offered_options(model)
    for name, value in codex.items():
        if not isinstance(name, str) or name not in CALL_OPTIONS:
            return (f"Unknown Codex option {name!r}: the options are {', '.join(CALL_OPTIONS)}; "
                    f"llm.options[{label!r}] is {offered}")
        if value is None:
            continue
        if model.get("backend", "claude") != "codex":
            return f"llm codex options need a Codex base model; {label} is not one"
        if name not in offered:
            return (f"llm codex {name} is not offered for {label}: llm.options[{label!r}] is "
                    f"{offered}")
        problem = option_value_problem(name, value, offered[name], model, label)
        if problem:
            return problem
    return None


def normal_options(codex):
    """A call's options as they are journaled, keyed and recorded: the given ones without the None
    values; None when none is left (a call with no options of its own)."""
    if not isinstance(codex, dict):
        return None
    kept = {name: value for name, value in codex.items() if value is not None}
    return kept or None


def with_call_options(profile, options):
    """The settings one call runs with: its model's (`profile`) with its own options laid over
    them. Without options, the very same dict: an old harness's call is unchanged. effort,
    web_search and compact_tokens replace the model's own settings (PROFILE_OPTIONS); every option
    also becomes a Codex setting in profile[CALL_SETTINGS], which codex_once and
    goal.config_overrides apply after every other setting (call_settings). web_context is not
    applied when the call's web search is disabled (a note in request.json)."""
    if not options:
        return profile
    model = dict(profile)
    settings, notes = {}, []
    for name, value in options.items():
        if name in PROFILE_OPTIONS:
            model[PROFILE_OPTIONS[name]] = value
        if name != "base_instructions":
            settings[CALL_OPTIONS[name][0]] = value
    if "web_context" in options and model.get("web_search", "live") == "disabled":
        del settings[CALL_OPTIONS["web_context"][0]]
        notes.append("web_context is not applied: web search is disabled for this call")
    own = {"settings": settings}
    if "base_instructions" in options:
        own["base_instructions"] = options["base_instructions"]
    if notes:
        own["notes"] = notes
    model[CALL_SETTINGS] = own
    return model


def call_settings(model, directory=None):
    """(settings, record) of a base model call with options of its own (with_call_options): the
    Codex settings to apply after every other setting of the call, and what request.json keeps of
    them: applied_settings (each setting as the call has it; the base instructions as their file,
    sha256 and length) and call_option_notes. ({}, {}) for a call without options. The base
    instructions are model_instructions_file = the call folder's base_instructions.md
    (write_call_files writes it): never a path the harness gave."""
    own = model.get(CALL_SETTINGS)
    if not isinstance(own, dict):
        return {}, {}
    allowed = {setting for setting, _, _ in CALL_OPTIONS.values()} - {"model_instructions_file"}
    given = own.get("settings") if isinstance(own.get("settings"), dict) else {}
    settings = {key: value for key, value in given.items() if key in allowed}
    applied = dict(settings)
    text = own.get("base_instructions")
    if isinstance(text, str) and directory is not None:
        path = Path(directory).resolve() / BASE_INSTRUCTIONS_FILE
        settings["model_instructions_file"] = str(path)
        applied["model_instructions_file"] = {
            "file": str(path),
            "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
            "length": len(text),
        }
    record = {"applied_settings": applied}
    if own.get("notes"):
        record["call_option_notes"] = list(own["notes"])
    return settings, record


def write_call_files(model, directory):
    """The files a call's own options need in its folder, written before the CLI starts: the base
    instructions (base_instructions.md). A retried or resumed call writes the same text again, in
    its own folder."""
    own = model.get(CALL_SETTINGS)
    text = own.get("base_instructions") if isinstance(own, dict) else None
    if isinstance(text, str):
        Path(directory).mkdir(parents=True, exist_ok=True)
        (Path(directory) / BASE_INSTRUCTIONS_FILE).write_text(text, encoding="utf-8", newline="")


def recorded_model(model):
    """A call's settings as request.json keeps them ("model"): its CALL_SETTINGS are recorded
    apart (applied_settings), so that a long text is not kept twice. An api_key is never kept,
    neither the key nor the file that holds it (PRIVATE)."""
    if CALL_SETTINGS not in model and not model.get("api_key"):
        return model
    kept = {key: value for key, value in model.items() if key != CALL_SETTINGS}
    if kept.get("api_key"):
        kept["api_key"] = PRIVATE
    return kept


# A Codex model reached with an API key instead of the Codex login (models.<name>.api_key, api_url
# and api_header; the user's option, 2026-10-16): Codex's provider API_PROVIDER, an OpenAI-style
# Responses endpoint, the header on every request. The key is read as a call starts and goes into
# the CLI process's environment only (API_KEY_VARIABLE): never into a record or a command line, nor
# to the model's commands (a base model's get an explicit environment, cli_episode's
# security_settings; an ask session's leave out every *KEY* variable, codex_once).
API_PROVIDER = "mh_api"
API_KEY_VARIABLE = "MH_CODEX_API_KEY"
API_DEFAULT_URL = "https://api.openai.com"
API_SOURCE_HEADER = "X-CLIProxy-Source"  # a bare api_header is its value (CLIProxyAPI's caller)
API_KEY_FILE = "file:"  # api_key: file:PATH, a file that holds the key
API_SCRUB = "shell_environment_policy.ignore_default_excludes"  # false: no *KEY* variable
API_HEADER_LINE = re.compile(r"([A-Za-z0-9-]+):\s+(\S.*)")  # `Name: value`, a space after :
PRIVATE = "<private>"
# The account's model catalog for an API route (Codex 0.160.0's model_catalog_json): without it Codex
# uses the catalog built into the binary, whose gpt-6.1-sol has a 272k context window (258.4k
# effective) where the account's has 500k (475k), as the login route gets it; Codex refuses the
# account's models_cache.json for another provider ("provider or auth identity mismatch"). A run's
# first call copies the trusted Codex home's models_cache.json into <records>/private/API_CATALOG, and
# every later call of the run, a Continue's too, uses that copy: a catalog refreshed meanwhile (base
# instructions, windows) never makes two rounds differ.
API_CATALOG = "codex-models.json"


class ApiRoute:
    """A model's API route (api_route): its key (never in a repr), Codex's base URL, its headers,
    and the model catalog its calls get (api_catalog; None: Codex's built-in one)."""

    def __init__(self, key, base_url, headers, catalog=None):
        self.key, self.base_url, self.headers = key, base_url, dict(headers)
        self.catalog = catalog

    def __repr__(self):
        return f"ApiRoute(base_url={self.base_url!r}, headers={self.headers!r}, key={PRIVATE})"

    def definition(self):
        """Its entry of Codex's model_providers: the key is read from API_KEY_VARIABLE. Its web search
        is Codex's standalone one (<base URL>/alpha/search, which CLIProxyAPI serves), as the login's:
        without supports_standalone_web_search Codex declares no web tool at all for a provider of its
        own, whatever web_search says (the pre-launch audit, 2026-10-16: 0 searches on the API route,
        1,967 on the login in the first round 1)."""
        found = {"name": "API key", "base_url": self.base_url, "env_key": API_KEY_VARIABLE,
                 "wire_api": "responses", "supports_standalone_web_search": True}
        if self.headers:
            found["http_headers"] = dict(self.headers)
        return found

    def settings(self):
        """The settings its calls get besides the provider: the run's model catalog."""
        return {"model_catalog_json": str(self.catalog)} if self.catalog else {}

    def route(self):
        """launch.json's "route" (goal.provider_route's shape), as the token profile lists it, with
        the model catalog the call got (its file and sha256, or "built-in")."""
        catalog = {"catalog": str(self.catalog), "catalog_sha256": digest(self.catalog)} \
            if self.catalog else {"catalog": "built-in"}
        return {"provider": API_PROVIDER, "openai_base_url": self.base_url, "from": "api_key", **catalog}


def api_route(model, environment=None):
    """The API route of a Codex model whose api_key is set, else None. api_key is the key itself
    or file:PATH (a file that holds it; workflow.load makes PATH absolute, else ~ is expanded);
    api_url the endpoint (API_DEFAULT_URL when not set), to which Codex's base URL adds /v1 unless
    it ends in /v1 (Codex posts to <base URL>/responses; a URL ending in /responses is cut there);
    api_header one more request header (not a secret: records and the judge's command line show
    it), `Name: value` with a space after the colon, else a value of API_SOURCE_HEADER (which may
    hold a colon, not ": ": team:alpha). PermanentError when a value cannot be
    used (the key file unreadable, the key empty, the URL or the header malformed): no retry
    fixes it, and Continue goes on once the workflow file or the key file has it right."""
    written = model.get("api_key")
    if written is None or written == "":
        return None
    name = model.get("name") or "<name>"
    where = f"models.{name}"
    if not isinstance(written, str):
        raise PermanentError(f"{where}.api_key must be the key, or file:PATH (a file that holds it)")
    key = written.strip()
    if key.startswith(API_KEY_FILE):
        path = Path(os.path.expanduser(key[len(API_KEY_FILE):].strip()))
        try:
            key = path.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError) as error:
            reason = error.strerror if isinstance(error, OSError) and error.strerror else "not UTF-8"
            raise PermanentError(f"{where}.api_key: the key file {path} cannot be read "
                                 f"({reason})") from None
    if not key or len(key) > 4096 or any(ch.isspace() or ord(ch) < 32 or ord(ch) == 127
                                         for ch in key):
        raise PermanentError(f"{where}.api_key: the key is empty or not one word")
    url = model.get("api_url") or API_DEFAULT_URL
    if not isinstance(url, str) or not re.fullmatch(r"https?://[^\s/?#]+(/[^\s?#]*)?", url.strip()):
        raise PermanentError(f"{where}.api_url must be an http(s) URL, e.g. {API_DEFAULT_URL}")
    base_url = url.strip().rstrip("/")
    if base_url.endswith("/responses"):
        base_url = base_url[:-len("/responses")]
    if not base_url.endswith("/v1"):
        base_url += "/v1"
    headers = {}
    header = model.get("api_header")
    if header is not None and header != "":
        if not isinstance(header, str) or any(ord(ch) < 32 or ord(ch) == 127 for ch in header):
            raise PermanentError(f"{where}.api_header must be one line: `Name: value`, or a value "
                                 f"of {API_SOURCE_HEADER}")
        line = API_HEADER_LINE.fullmatch(header.strip())
        label, value = (line[1], line[2].strip()) if line else (API_SOURCE_HEADER, header.strip())
        if not line and (": " in header or header.strip().endswith(":")):
            value = ""  # meant as a header line, but not one: Bad Name: v, X-A:
        if not value:
            raise PermanentError(f"{where}.api_header must be `Name: value` (a name of letters, "
                                 f"digits and -), or a value of {API_SOURCE_HEADER}")
        headers[label] = value
    # the catalog of the Codex home the CLI gets: `environment` (cli_environment.resolve's), else
    # run.py's CLI variables and the model's env, as execute gives them
    if environment is None:
        environment = {**cli_environment(), **text_values(model.get("env"))}
    return ApiRoute(key, base_url, headers, api_catalog(model, environment))


def api_catalog(model, environment=None):
    """The model catalog file of an API route's calls (API_CATALOG), or None (Codex's built-in one).
    In a flow: the run's frozen copy in <records>/private/, made once from the trusted Codex home's
    models_cache.json (codex_home(environment)) and accepted only when it is a whole catalog that
    lists the call's model and that this run's own Codex parses (codex_parses_catalog: `codex debug
    models`, offline). The source is rewritten in place by any Codex of the account, every few
    minutes (a read may find it empty or cut), so a bad copy is taken again, up to CATALOG_TRIES
    times, and a frozen file that is not a catalog is replaced. Outside a flow (check, tests): the
    source itself. A call that gets no catalog, or a frozen one without its model, uses Codex's
    built-in catalog, with a warning. Never raises."""
    slug = model.get("model")
    try:
        if environment is None:
            environment = {**cli_environment(), **text_values(model.get("env"))}
        source = codex_home(environment) / "models_cache.json"
        if not RUN_TAG:
            return source if slug in catalog_models(source) else None
        frozen = Path(RUN_TAG) / "private" / API_CATALOG
        with CATALOG_LOCK:  # the episodes and judges of one run.py start in its threads
            found = catalog_models(frozen)
            if found:
                if slug in found:
                    return frozen
                catalog_warning(f"the run's model catalog {frozen} has no {slug}: its calls use "
                                "Codex's built-in catalog", frozen)
                return None
            command = (model.get("command") or ["codex"])[0]
            frozen.parent.mkdir(parents=True, exist_ok=True)
            for attempt in range(CATALOG_TRIES):
                temporary = frozen.with_name(f".{API_CATALOG}.{uuid.uuid4().hex}")
                try:
                    shutil.copyfile(source, temporary)
                    if slug in catalog_models(temporary) and codex_parses_catalog(command, temporary):
                        os.replace(temporary, frozen)
                        return frozen
                finally:
                    temporary.unlink(missing_ok=True)
                time.sleep(CATALOG_WAIT * (attempt + 1))
        catalog_warning(f"no usable model catalog in {source} (not a whole catalog, without {slug}, "
                        "or not one this Codex parses): the calls use Codex's built-in catalog "
                        "(for gpt-6.1-sol a 258.4k window instead of the account's 475k)", frozen)
    except Exception as error:  # noqa: BLE001 -- no catalog is Codex's built-in one, never a failed call
        catalog_warning(f"the model catalog could not be prepared ({type(error).__name__}: {error}): "
                        "the calls use Codex's built-in catalog", RUN_TAG or "")
    return None


CATALOG_LOCK = threading.Lock()
CATALOG_TRIES = 6
CATALOG_WAIT = 0.5  # seconds, times the attempt
CATALOG_WARNED = set()  # (records folder, text): each warning once per run


def catalog_models(path):
    """The model slugs a catalog file lists ({"models": [{"slug": ...}, ...]}), or an empty set when
    it is not one (missing, empty, cut, not JSON)."""
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return set()
    models = data.get("models") if isinstance(data, dict) else None
    if not isinstance(models, list):
        return set()
    return {entry["slug"] for entry in models if isinstance(entry, dict) and isinstance(entry.get("slug"), str)}


def catalog_file(path):
    """Whether `path` holds a model catalog that lists at least one model."""
    return bool(catalog_models(path))


def codex_parses_catalog(command, path):
    """Whether this Codex parses the catalog file: `codex debug models` with it renders the catalog
    (Codex 0.160.0 refuses a catalog with a value it does not know, as a newer Codex may write, and
    then every call would fail at its start). Offline: a throwaway home, a provider at a closed local
    port, a dummy key. A command that is not a native `codex` executable (a test's fake CLI, run by
    Python) is not checked."""
    command = shutil.which(command) or command  # a bare name, as the CLI is found on PATH
    if not Path(command).name.startswith("codex"):
        return True
    try:
        with Path(command).open("rb") as stream:
            native = stream.read(4).startswith((b"\x7fELF", b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf",
                                                b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca", b"MZ"))
    except OSError:
        return False
    if not native:
        return True
    provider = {"name": "catalog check", "base_url": "http://127.0.0.1:9/v1", "env_key": API_KEY_VARIABLE,
                "wire_api": "responses"}
    with tempfile.TemporaryDirectory(prefix="mh-catalog-check-") as home:
        try:
            done = subprocess.run(
                [command, "debug", "models", "-c", f"model_provider={toml_value(API_PROVIDER)}",
                 "-c", f"model_providers.{API_PROVIDER}={toml_value(provider)}",
                 "-c", f"model_catalog_json={toml_value(str(path))}"],
                env={"HOME": os.environ.get("HOME", home), "PATH": "/usr/bin:/bin", "CODEX_HOME": home,
                     API_KEY_VARIABLE: "catalog-check"},
                capture_output=True, timeout=60, check=False)
        except (OSError, subprocess.SubprocessError):
            return False
    try:
        rendered = json.loads(done.stdout.decode("utf-8", "replace"))
    except ValueError:
        return False
    return done.returncode == 0 and isinstance(rendered, dict) and bool(rendered.get("models"))


def catalog_warning(text, where):
    """A warning about an API route's model catalog, once per run (warn: the run's warnings)."""
    key = (str(RUN_TAG), text)
    if key in CATALOG_WARNED:
        return
    CATALOG_WARNED.add(key)
    warn(f"API route: {text}", {"source": "api_catalog", "where": str(where)})


# What a call's own settings may never change, set again after them: codex_once's and
# goal.config_overrides' (the call options cannot name any of them; this keeps it so).
PROTECTED_EXEC = {"approval_policy": "never", "history.persistence": "none",
                  "check_for_update_on_startup": False}
PROTECTED_GOAL = {"approval_policy": "never", "check_for_update_on_startup": False, "notify": []}
ROLLOUT_COPY = "rollout.jsonl"  # a base model call's copy of Codex's session file (keep_rollout)


def claude_warnings(model, shell):
    """What looks wrong in a Claude Code model, as warnings (SPEC 7.2 row 54): a gpt- model, and a
    shell on native Windows, where Claude Code cannot sandbox it (a `command` that starts with wsl
    runs the Linux CLI, whose sandbox works). The call is still made as written."""
    found = []
    if str(model.get("model", "")).startswith("gpt-"):
        found.append(
            f"Claude Code is asked for the model {model['model']!r}, which is not a Claude model"
        )
    wsl = Path(model["command"][0]).name.lower() in {"wsl", "wsl.exe"}
    if shell and sys.platform == "win32" and not wsl:
        found.append(
            "Claude Code cannot sandbox its shell on native Windows: the shell runs unsandboxed. "
            "Use a WSL2 Claude command, or no shell"
        )
    return found


# Claude Code 2.1.269, as documented by the CLI itself (`claude --help`, the settings and
# sandboxing reference at code.claude.com/docs, and the strings of the binary); the notes marked
# (2.1.289) were checked in the strings of 2.1.289. Nothing below was run against a live model;
# the stand-ins in tests/ pin the command line and settings only.
#   permissions.allow/deny rules: Read(...) and Edit(...) take gitignore patterns. `//abs/path` is
#     an absolute path (`/path` is relative to the settings source, so it is NOT absolute). A deny
#     rule beats an allow rule. A Read deny also blocks Write and Edit on that path; Edit rules
#     cover Write and every built-in editing tool. WebFetch(domain:*) allows every fetch AND opens
#     every host to the Bash sandbox's network; a bare `WebFetch` deny removes the tool.
#   sandbox.filesystem.{allowWrite,denyWrite,denyRead,allowRead}: plain paths ("/abs", "~/x",
#     "./rel"; no `//`). The Bash sandbox reads most of the machine by default and writes only the
#     working folder, the temp folder and --add-dir folders; denyWrite beats allowWrite. Read deny
#     and Edit rules are merged into denyRead/denyWrite, but only for settings sources that load:
#     we pass --settings (flag source), which --setting-sources '' does not exclude.
#   sandbox.network: allowedDomains rejects a bare "*" (and "*.com"); deniedDomains accepts "*".
#     In dontAsk mode a host outside the allowed domains is refused. strictAllowlist (accepted
#     from --settings) refuses it in every mode. A name that resolves only to a local address
#     (loopback, link-local such as the cloud metadata address) is refused after the allowlist.
#   --restricted confines the file tools (Read, Write, Edit, Glob, Grep) to the working folder and
#     --add-dir folders; --add-dir also lets the Bash sandbox write there.
#   Tool names: Agent (sub-agents; Task is its old name), Workflow (the ultracode orchestration
#     tool), TaskOutput and TaskStop (its background task), StructuredOutput (a sub-agent's forced
#     result), ToolSearch, WebSearch, WebFetch, Bash.
#   ultracode: including the keyword "ultracode" in a prompt opts that turn into the Workflow
#     tool (the keyword trigger is on by default). The `ultracode` settings key would instead
#     switch the session to xhigh effort, below the max we want, so it is not used. Claude Code
#     2.1.301 differs (checked 2026-10-17 on the requests it sends): in --print the keyword alone
#     adds nothing (the Workflow tool is there, the system prompt says nothing of ultracode), and
#     the settings key adds "Ultracode is on: ... Use the Workflow tool on every substantive
#     task" while the request keeps output_config.effort max. So a session with ultracode gets
#     both the key and the keyword.
#   fastMode (2.1.289): a non-interactive session is in fast mode only when the flag settings
#     (--settings) have "fastMode": true, the model has it (Opus) and the account allows it;
#     otherwise the CLI keeps it off (its result says fast_mode_state) and the call goes on.
#     --effort takes low, medium, high, xhigh or max (no ultra).
#   CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1 strips most environment variables from Bash subprocesses.
#   CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS: in --print mode, once the session's turn has ended, the
#     CLI waits for its background sub-agents and workflows (and the session wakes again when they
#     finish), but only this long (600000 ms by default); then it kills them, writes "Background
#     tasks still running after 600s; terminating." to stderr and still ends with a success
#     result. 0 waits for as long as they run (2.1.289). The Pause and the call's timeout still
#     end everything: execute kills the CLI's whole process group.
#   CLAUDE_CODE_MAX_RETRIES: how often the CLI itself retries a failed API request (overloaded,
#     5xx, a dropped connection) before the whole --print session ends with an API error. The
#     runner then resumes the session (every call keeps it, see the sessions below); only one
#     that was not kept (--no-session-persistence) starts again from nothing.
#     10 by default, about 160 s of waiting (0.5 s, then doubling up to 32 s); 15 is the most it
#     accepts (a larger value is clamped to 15), about 320 s. Even then it ends sooner after 3
#     overloaded (529) answers in a row for an Opus model, or when the server asks to wait more
#     than 60 s. CLAUDE_CODE_RETRY_WATCHDOG=1 would retry far longer, but it would also wait out a
#     reached usage limit inside the call (up to 6 h) instead of failing, so the run would not
#     pause; it is not used (2.1.289).
#   DISABLE_AUTOUPDATER=1: the runner's own calls never update Claude Code (a --print session
#     probably never did: 2.1.289 checks for updates in its interactive screens, the doctor and
#     `claude update`). Another Claude Code session on this machine still can, between two calls
#     of a run: `claude` on PATH is a link that an update moves to the new version, whose defaults
#     may differ. request.json's cli_path names the file each call ran (the version's folder); a
#     `command:` that names a version's file (~/.local/share/claude/versions/<version>) pins it.
#   CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION: WebSearch calls per session, shared by all its
#     sub-agents and workflows: 200 by default. After that every search returns, as an ordinary
#     result, "Web search was not performed: this session has used its web search budget ...":
#     the research stops without any error (2.1.289). The runner allows 2000, still a cap: such
#     results are counted in the call's warnings.json (web_search_budget_hit), but only those in
#     the event stream, i.e. the main thread's: the tool results of workflow agents and sub-agents
#     are not in it (the research of 2026-10-06 21:30 ran 188 tasks, none of them in the stream).
#     The session's last result counts every web search request (modelUsage, webSearchRequests,
#     sub-agents included), but one WebSearch call makes up to 8 of them (max_uses 8).
#   With `command: [wsl, claude]` these variables reach the Windows side only: WSL passes a
#     variable to the Linux CLI only when WSLENV names it, which the runner does not set, although
#     request.json records them (CLAUDE_CODE_SUBPROCESS_ENV_SCRUB included).
#   CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1 (and the settings key includeGitInstructions: false):
#     without it Claude Code (2.1.301) puts a gitStatus block into the first message of a session
#     whose working folder is in a git repository: its branch, the first 2,000 characters of `git
#     status --short` and its last commits. A run's folders lie in this repository, so that block
#     named its branch and its private data folders (a local stand-in of the Messages API,
#     2026-10-21); only a session with a system prompt of its own left it out. Every session goes
#     without it now, and without the git instructions of the agent prompt.
#   The variables above come from runner.claude_env (CLAUDE_ENV) and a model's own env (the
#     shipped proposer and researcher set CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS); runtime.py adds
#     CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1 to every session, and CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1
#     to an ask session with tools.
#   Sessions (2.1.289, checked in its binary): --no-session-persistence keeps nothing;
#     --session-id <uuid> keeps the session under that id ("Error: Session ID <id> is already in
#     use." when one has it already); --resume <id> continues a kept session with the prompt as
#     its next message ("No conversation found with session ID: <id>" when there is none, before
#     any request). Run with this module's command line against a local stand-in of the Messages
#     API (2026-10-09): a --session-id session is saved as it goes (CLAUDE_CONFIG_DIR/projects/
#     <working folder>/<id>.jsonl), also when the run ends at HTTP 429 or is killed (a Pause), and
#     the first request of a --resume run holds the whole conversation (the prompt, every tool
#     call and its result, the answers), then the new message. The result of a resumed run counts
#     its own requests in `usage`, but its modelUsage and total_cost_usd go on from the totals
#     the session kept at the end of its last run that was not killed (a cost-state record in
#     the session's file, also written on SIGTERM: claude_kept_totals).
CLAUDE_FILE_TOOLS = ["Read", "Write", "Edit", "Glob", "Grep"]
# ToolSearch loads the schemas of tools the CLI defers (the Workflow tool may be one of them);
# it can only load tools that are allowed, so it opens nothing else.
ULTRACODE_TOOLS = ["Agent", "Workflow", "TaskOutput", "TaskStop", "ToolSearch"]
# The keyword that opens Claude Code's sub-agent tools for a turn: on its own first line of the
# prompt, followed by a blank line. steps.ask puts it before an ask step's prompt; base_call before
# a Claude base model's with ultracode (prompt.txt records what was sent).
ULTRACODE_KEYWORD = "ultracode"
# Tools the CLI itself may use whatever we allow.
CLAUDE_INTERNAL_TOOLS = {"EndConversation", "StructuredOutput"}


def rule_path(path):
    """A Read/Edit permission rule path: `//abs/path` is absolute. The rule is a gitignore
    pattern, so the pattern characters of a folder name are escaped (a backslash)."""
    text = re.sub(r"([*?\[\]\\])", r"\\\1", Path(path).as_posix())
    # A name that starts with # or ! would be read as a comment or a negation.
    return "/" + re.sub(r"(?<=/)([#!])", r"\\\1", text)


def check_rule_paths(paths):
    """A parenthesis in a path would end a permission rule early, so the session could not be
    confined as its step says: the call is not made (SPEC 7.2 row 74). Never guess."""
    for path in paths:
        if "(" in str(path) or ")" in str(path):
            raise PermanentError(
                f"A folder name of a Claude Code session may not contain parentheses: {path}. "
                "Rename it, then Continue."
            )


def path_forms(path):
    """A path as given and as the filesystem resolves it (a link or /tmp -> /private/tmp)."""
    return list(dict.fromkeys([Path(os.path.abspath(path)), real(path)]))


def claude_paths(session, workspace, temp=None, results=None):
    """The folders a Claude Code ask session is confined by, resolved (a link both as given and as
    resolved): hidden (no access at all), read_only (its `reads`, and its own tool outputs
    `results`: it reads but cannot change them), writable (its `writes`, made when missing, and its
    temp folder `temp`), add_dirs (the extra folders its file tools may open). A hidden folder
    that holds the working folder or a granted one is opened up level by level (hidden_paths): the
    Claude Code folder (~/.claude, hidden by runner.never_readable) down to `results`. Claude
    Code's own temp folder of this user, which every Claude Code session shares, is hidden too
    (claude_shared_temp)."""
    access = session.access
    kept = [*granted(access.read), *granted(access.write), *(p for p in (temp, results) if p)]
    hidden = [
        form
        for path in hidden_paths([*session.hidden, *claude_shared_temp()], workspace, kept)
        for form in path_forms(path)
    ]
    read_only = [form for path in granted(access.read) for form in path_forms(path)]
    if results is not None:
        read_only += path_forms(results)
    writable = []
    for path in [*granted(access.write), *([temp] if temp else [])]:
        path.mkdir(parents=True, exist_ok=True)
        writable += path_forms(path)
    add_dirs = [path for path in read_only if path.is_dir()] + writable
    return {
        "hidden": list(dict.fromkeys(hidden)),
        "read_only": list(dict.fromkeys(read_only)),
        "writable": list(dict.fromkeys(writable)),
        "add_dirs": list(dict.fromkeys(real(path) for path in add_dirs)),
    }


def in_reach(hidden, folders):
    """The hidden paths that lie inside one of `folders` (the working folder and the --add-dir
    folders: all that --restricted lets the file tools open). Only those get Read and Edit deny
    rules: the file tools cannot open a path outside them anyway ("... is outside ...", checked
    against the CLI), and a rule for each other entry of an opened-up folder (every project
    folder of ~/.claude/projects) would make the command grow without limit."""
    reach = [real(folder) for folder in folders]
    return [
        path
        for path in hidden
        if any(real(path) == folder or folder in real(path).parents for folder in reach)
    ]


# The temp folders of the machine. A Claude Code session's shell reads none of them, only its own
# temp folder (Access.temp): Claude Code's per-user temp folder (/tmp/claude-<uid>, which every
# Claude Code session on the machine shares) holds other sessions' scratch files and task outputs,
# copies of runs' records and judges' prompts among them.
TEMP_ROOTS = ("/tmp", "/private/tmp", "/var/folders", "/private/var/folders", "/var/tmp",
              "/private/var/tmp")
# Claude Code (2.1.289) keeps its own temp files in <CLAUDE_CODE_TMPDIR, else /tmp>/claude-<uid>
# and gives a sandboxed command that folder as $TMPDIR, but only while CLAUDE_CODE_TMPDIR is short
# enough for the Unix sockets it makes there: past it the CLI falls back to the shared
# /tmp/claude-<uid> ("too long for AF_UNIX sockets; child-process $TMPDIR falls back ... Shorten
# CLAUDE_CODE_TMPDIR to <=~30 bytes"). Hence the short temp folders (session_temp, call_temp), named
# by their resolved path (/private/tmp on macOS): the Bash sandbox denies /tmp, and it refuses a
# file made through the /tmp link even where it lets the session write the folder.
CLAUDE_TEMP_MAX = 30
# bashOutputMaxChars of an ask session with a shell: the most a command's output may have and still
# reach the model whole (Claude Code takes 4,000 to 128,000; 30,000 by default). Past it the CLI
# saves the output in the session's tool_results folder and sends a preview with the path.
BASH_OUTPUT_MAX = 128000


def claude_shared_temp():
    """Claude Code's per-user temp folder that every session of this user shares
    (/private/tmp/claude-<uid>), as given and resolved; [] on Windows."""
    if os.name == "nt" or not hasattr(os, "getuid"):
        return []
    return path_forms(Path("/tmp") / f"claude-{os.getuid()}")


def claude_config(environment=None):
    """Claude Code's own folder for a process with this environment (added to run.py's):
    CLAUDE_CONFIG_DIR, else HOME/.claude."""
    merged = {**os.environ, **(environment or {})}
    home = merged.get("HOME") or os.path.expanduser("~")
    return Path(merged.get("CLAUDE_CONFIG_DIR") or os.path.join(home, ".claude"))


def project_name(workspace):
    """The name Claude Code 2.1.289 gives a working folder in <its folder>/projects/: every
    character that is not a letter or a digit as "-" (a longer name than 200 characters is cut
    and gets a hash of the CLI's own: such a folder is found by its first 200 characters)."""
    return re.sub(r"[^A-Za-z0-9]", "-", str(workspace))


def tool_results(environment, workspace, session_id):
    """Where Claude Code 2.1.289 saves what a session's tools gave that is too long to send whole
    (a shell command's output past bashOutputMaxChars: the model gets a preview and the path) and
    the files WebFetch fetched (PDFs): <its folder>/projects/<working folder's name>/<session
    id>/tool-results/, the same for the session's sub-agents and for every run that resumes it. The
    session may read this folder, and nothing else of Claude Code's own."""
    projects = claude_config(environment) / "projects"
    name = project_name(workspace)
    if len(name) > 200:
        found = sorted(projects.glob(glob.escape(name[:200]) + "-*")) if projects.is_dir() else []
        name = found[0].name if found else name[:200]
    return projects / name / str(session_id) / "tool-results"


def temp_root():
    """Where the short temp folders are made: /tmp as it resolves (/private/tmp on macOS); a temp
    folder of the system on Windows."""
    return Path(tempfile.gettempdir()) if os.name == "nt" else Path(os.path.realpath("/tmp"))


def short_hash(path, length):
    return hashlib.sha256(str(Path(path).resolve()).encode("utf-8")).hexdigest()[:length]


def run_prefix(records):
    """The start of the names of a run's temp folders: mh-[<run>-]<4 hex>, where <run> is the
    records folder's name (its letters and digits) when it fits (CLAUDE_TEMP_MAX)."""
    label = re.sub(r"[^A-Za-z0-9]", "", Path(records).name)
    room = CLAUDE_TEMP_MAX - len(f"{temp_root()}/mh-") - len("-") - 4 - 4
    label = f"{label}-" if label and len(label) <= room else ""
    return f"mh-{label}{short_hash(records, 4)}"


def session_temp(records, workspace):
    """The temp folder of an ask session with tools (Access.temp): <temp_root>/<run_prefix><4
    hex>, the hex the start of the sha256 of the working folder: two runs of one name, and two
    sessions of one run, never share one; one session's calls (a Continue, a retry) find the
    same. Short enough for Claude Code (CLAUDE_TEMP_MAX)."""
    return temp_root() / f"{run_prefix(records)}{short_hash(workspace, 4)}"


def run_temps(records):
    """The temp folders of a run's sessions (session_temp) that exist now."""
    return sorted(temp_root().glob(f"{glob.escape(run_prefix(records))}????"))


def call_temp(directory):
    """A temp folder of one call of its own: <temp_root>/mh-c<8 hex of the call folder>, short
    enough for Claude Code (CLAUDE_TEMP_MAX): a Claude base model's, whose episode folder is too
    long for it."""
    return temp_root() / f"mh-c{short_hash(directory, 8)}"


def fresh_temp(path, directory):
    """Make a call's temp folder `path` empty and private to this user (0700), before the call;
    the folder that takes its place, or None when none can be made (a warning at `directory`).
    Something that is not this user's own folder at that path (a link, a file, another user's
    folder) is left alone and a new folder with a random name is used."""
    path = Path(path)
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        info = None
    except OSError:
        info = False
    mine = info is not None and info is not False and stat.S_ISDIR(info.st_mode)
    mine = mine and not stat.S_ISLNK(info.st_mode) and info.st_uid == getattr(os, "getuid", int)()
    try:
        if info is None:
            path.mkdir(mode=0o700)
            return path
        if mine:
            shutil.rmtree(path)
            path.mkdir(mode=0o700)
            return path
        other = Path(tempfile.mkdtemp(prefix=f"{path.name[:12]}-", dir=str(path.parent)))
    except OSError as error:
        warn(f"The temp folder {path} of {directory} could not be made ({error}): the call has "
             "none of its own", {"source": "call", "where": str(directory)})
        return None
    warn(f"{path} is not a folder of this user's own (a link, a file or another user's): the call "
         f"{directory} uses {other} as its temp folder instead",
         {"source": "call", "where": str(directory)})
    return other


def clear_temp(path):
    """After a call: its temp folder is removed (fresh_temp makes it again for the next call)."""
    if path:
        shutil.rmtree(path, ignore_errors=True)


def shell_filesystem(workspace, plan, read_only, shell_reads=()):
    """The Bash sandbox's filesystem of a Claude Code session (sandbox.filesystem): its reads are
    an allowlist. Denied: the home folder, the machine's temp folders (TEMP_ROOTS) and the hidden
    paths; opened again within them (allowRead): the working folder, the session's read-only and
    writable folders (its temp folder and its own tool outputs among them) and `shell_reads` (the
    repository's .venv: runner.repository_readable). Writes: its writable folders (Claude Code adds
    the working folder); never the read-only or hidden ones. System folders (/usr, /opt,
    /Library, ...) stay readable. (Checked with Claude Code 2.1.289 against a local stand-in of
    the Messages API: README.md, "What the runner does by itself".)"""
    roots = [*path_forms(Path.home()), *(Path(p) for p in TEMP_ROOTS if Path(p).exists())]
    allowed = [*path_forms(workspace), *plan["writable"], *read_only]
    allowed += [form for path in shell_reads for form in path_forms(path)]

    def within(path, folders):
        return any(path == folder or folder in path.parents for folder in folders)

    # A hidden path inside a denied root is denied with it, unless an allowed folder holds it (a
    # deeper denial wins there: checked): only those are named, which keeps the list short.
    hidden = [
        path
        for path in plan["hidden"]
        if path.exists() and (not within(path, roots) or within(path, allowed))
    ]
    # Writes are an allowlist too: what may not be written is named where a folder it may write
    # (its working folder, its writable ones, the --add-dir ones, which the CLI makes writable)
    # holds it.
    writable = [*path_forms(workspace), *plan["writable"], *read_only]
    unwritable = [
        path
        for path in (*plan["hidden"], *read_only)
        if path.exists() and within(path, writable)
    ]
    return {
        "denyRead": [str(path) for path in dict.fromkeys([*roots, *hidden])],
        "allowRead": [str(path) for path in dict.fromkeys(allowed)],
        "denyWrite": [str(path) for path in dict.fromkeys(unwritable)],
        "allowWrite": [str(path) for path in plan["writable"]],
    }


# What Claude Code writes to stderr when it kills the background work of a session whose turn has
# ended (CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS, see the notes above).
BACKGROUND_ENDED = "Background tasks still running after"


def ended_tasks(events, status):
    """The tasks (sub-agents, workflows, background shells) that a Claude Code event stream reports
    ended with `status`, i.e. a task_updated event whose patch has that status: "killed" (stopped
    before it finished, e.g. at the CLI's background wait ceiling) or "failed" (a sub-agent or
    workflow that died, e.g. one that ultracode aborted after 600 s without progress, "Agent
    stalled: no progress for 600s ..."). Each as "<task id> (<description>)", followed by
    ": <error>" when the event carries the CLI's error. A background command (task_type local_bash
    in its task_started event) is "failed" when it exits with an error (2.1.289): the model gets
    its exit code and output as for any command and nothing was lost, so it is not counted then."""
    started = {
        event.get("task_id"): event
        for event in events
        if event["type"] == "system" and event.get("subtype") == "task_started"
    }
    found = []
    for event in events:
        change = event.get("patch")
        if (
            event["type"] == "system"
            and event.get("subtype") == "task_updated"
            and isinstance(change, dict)
            and change.get("status") == status
        ):
            task = event.get("task_id")
            begun = started.get(task, {})
            if status == "failed" and begun.get("task_type") == "local_bash":
                continue
            text = f"{task} ({begun['description']})" if begun.get("description") else str(task)
            found.append(f"{text}: {change['error']}" if change.get("error") else text)
    return found


# The start of Claude Code's result for a WebSearch past the session's budget
# (CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION, see the notes above), an ordinary tool result.
SEARCH_BUDGET_USED = "Web search was not performed: this session has used its web search budget"


def searches_refused(events):
    """How many tool results in a Claude Code event stream are a WebSearch the CLI did not perform
    because the session's budget was used up (SEARCH_BUDGET_USED)."""
    count = 0
    for event in events:
        message = event.get("message") if event["type"] == "user" else None
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_result"
                and SEARCH_BUDGET_USED in json.dumps(block.get("content"))
            ):
                count += 1
    return count


def cli_path(command):
    """The file a CLI command runs, links resolved, for request.json: `claude` on PATH is a link to
    ~/.local/share/claude/versions/<version>, which an update of the CLI moves (and `codex` one to
    its current release). None when it is not found."""
    found = shutil.which(command[0])
    return os.path.realpath(found) if found else None


# Words of a CLI that no longer has the session a call asked it to resume: Claude Code 2.1.289's,
# and Codex 0.160.0's (exec and app-server; checked in the strings of both binaries).
MISSING_SESSION = (
    "No conversation found with session ID",
    "No saved session found",
    "no rollout found",
    "thread not found",
)
# Words of a CLI whose session's context window is full, so that the session cannot go on: Codex
# 0.160.0's ("Codex ran out of room in the model's context window. Start a new thread or clear
# earlier history before retrying.", in its binary; `exec` printed the provider's own error, code
# context_length_exceeded, when a local stand-in refused a resumed thread so, 2026-10-09) and
# Claude Code 2.1.289's ("Prompt is too long", which it printed then; the API's "Input is too long
# for requested model" is in its binary). goal.py knows a goal session's from Codex's error codes.
CONTEXT_FULL = (
    "ran out of room in the model's context window",
    "context_length_exceeded",
    "Prompt is too long",
    "Input is too long for requested model",
)
# Claude Code's words (2.1.289) when --session-id names a session it has already.
SESSION_IN_USE = "is already in use"
# What a CLI reports about a call that still answered and that is no cause for a warning of the
# flow (it stays in the call's warnings.json): Codex's error items and its notices that it
# reconnects by itself (retries: "Reconnecting... 2/5"), the cost of each result of a session that
# woke again, that ultracode was not used, and the calls of a tool the session does not have that
# the CLI answered itself ("No such tool available": nothing ran, and the model was told).
QUIET_FINDINGS = ("errors", "retries", "result_events", "ultracode_unused", "refused_tools")


def text_values(mapping):
    """An env mapping with every key and value as text (a YAML may write 0 for "0")."""
    if not isinstance(mapping, dict):
        return {}
    return {str(key): str(value) for key, value in mapping.items()}


def session_missing(directory):
    """The CLI's words when it says that it has no session to resume (MISSING_SESSION), or None:
    read from its stderr and the error events of its stream."""
    directory = Path(directory)
    try:
        lines = (directory / "stderr.txt").read_text(encoding="utf-8", errors="replace")
        lines = lines.splitlines()
    except OSError:
        lines = []
    for event in read_events(directory / "stdout.jsonl"):
        lines += error_words(event)
    for line in lines:
        if any(words.lower() in line.lower() for words in MISSING_SESSION):
            return line.strip()[:300]
    return None


def session_full(directory):
    """The CLI's words when a call failed because its session's context window is full
    (CONTEXT_FULL), or None: read from the error events of its stream and its stderr's error
    lines, never from what the model wrote."""
    directory = Path(directory)
    lines = list(error_lines(directory))
    for event in read_events(directory / "stdout.jsonl"):
        lines += error_words(event)
    for line in lines:
        if any(words.lower() in line.lower() for words in CONTEXT_FULL):
            return line.strip()[:300]
    return None


def session_started(directory, backend, session_id=None):
    """The id of the kept session that a (failed) attempt had started, or None: from its stream
    (Claude Code's init event, Codex's thread.started), or, for Claude Code, session_id when the
    CLI said that it has that session already (SESSION_IN_USE)."""
    directory = Path(directory)
    started, named = stream_session(directory / "stdout.jsonl", backend)
    if named or backend != "claude" or not session_id:
        return named
    if started:
        return session_id  # an init event without its id
    try:
        stderr = (directory / "stderr.txt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        stderr = ""
    return session_id if SESSION_IN_USE in stderr else None


def session_event(event, backend):
    """Whether an event is the one that starts a session in a call's stream: Claude Code's init
    event, Codex's thread.started."""
    if backend == "claude":
        return event.get("type") == "system" and event.get("subtype") == "init"
    return event.get("type") == "thread.started"


def named_session(events, backend):
    """The session that a call's events name first (session_event); None when they name none."""
    for event in events:
        if session_event(event, backend):
            return event.get("session_id" if backend == "claude" else "thread_id")
    return None


def stream_session(path, backend):
    """(whether the stream at path has the event that starts a session, the id it names): read
    line by line up to that event, the first or nearly the first of a stream, however long the
    stream is (a proposer's runs to many megabytes)."""
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if '"init"' not in line and '"thread.started"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and session_event(event, backend):
                    return True, named_session([event], backend)
    except OSError:
        pass
    return False, None


def session_totals(folders, backend, session_id):
    """What a CLI restores when it resumes the session `session_id`: the running total that the
    last of `folders` (the session's earlier calls, oldest first) reported, or None. A resumed
    session reports its figures from there on, so the resumed call counts only what it adds
    (claude_totals, codex_once). Checked with Claude Code 2.1.289 and Codex 0.160.0 against local
    stand-ins of their providers (2026-10-09):
      - Claude Code keeps the totals of each run in the session when the run ends, and the result
        of a resumed run has the session's modelUsage and total_cost_usd: the last result event's
        are taken. A run that was killed kept none (what it spent is counted from its stream).
        This is the fallback: claude_kept_totals reads what the CLI kept from the session's file,
        which also knows a run that SIGTERM ended (it keeps its totals, with no result event).
      - Codex: `exec --json`'s turn.completed has the thread's total: the last one is taken. A
        turn that was killed reported none, so the next total also has what it spent, and the
        resumed call counts it."""
    found = None
    for folder in folders:
        events = read_events(Path(folder) / "stdout.jsonl")
        if named_session(events, backend) != session_id:
            continue  # another session's call, or one that never started
        completed = False
        for event in events:
            if backend == "claude" and event.get("type") == "result":
                models = event.get("modelUsage")
                if isinstance(models, dict):
                    found = {"modelUsage": models, "total_cost_usd": event.get("total_cost_usd")}
            elif backend == "codex" and event.get("type") == "turn.completed":
                if isinstance(event.get("usage"), dict):
                    found, completed = dict(event["usage"]), True
        if backend == "codex" and not completed:
            # A call that was stopped: what its thread had then, from its usage.json (what the
            # session file held of its requests, stopped_usage), so that the next call counts only
            # its own.
            total = stopped_total(folder)
            found = total if total is not None else found
    return found


def claude_kept_totals(session_id, environment):
    """What Claude Code 2.1.289 restores when it resumes the session `session_id`, read from the
    session's own file: (True, the totals of its last cost-state record, or None when it has
    none), or (False, None) when no file is found (the CLI keeps its sessions elsewhere: the
    caller falls back on session_totals). The CLI writes a cost-state record ({"modelUsage",
    "totalCostUSD", ...}) at the end of every run that ends by itself, also on SIGTERM (a
    shutdown, a `kill`), and none for a run that is killed (SIGKILL: the runner's Pause); a resumed
    run's modelUsage and total_cost_usd go on from the last one (checked against a local stand-in
    of the Messages API, 2026-10-09). The file is CLAUDE_CONFIG_DIR (else HOME/.claude)
    /projects/<working folder, as a name>/<session id>.jsonl."""
    merged = {**os.environ, **(environment or {})}
    config = merged.get("CLAUDE_CONFIG_DIR") or os.path.join(
        merged.get("HOME") or os.path.expanduser("~"), ".claude"
    )
    projects = Path(config) / "projects"
    path = None
    if isinstance(session_id, str) and re.fullmatch(r"[0-9A-Za-z-]+", session_id):
        try:
            path = next(projects.glob(f"*/{session_id}.jsonl"), None)
        except OSError:
            path = None
    if path is None:
        return False, None
    found = None
    try:
        with open(path, encoding="utf-8", errors="replace") as lines:
            for line in lines:
                if '"cost-state"' not in line:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if (
                    isinstance(event, dict)
                    and event.get("type") == "cost-state"
                    and event.get("sessionId") in (None, session_id)
                    and isinstance(event.get("modelUsage"), dict)
                ):
                    found = {
                        "modelUsage": event["modelUsage"],
                        "total_cost_usd": event.get("totalCostUSD"),
                    }
    except OSError:
        return False, None
    return True, found


def taken_off(value, earlier):
    """value - earlier for a running count or cost (never below 0); other values as they are."""
    numbers = all(
        isinstance(item, (int, float)) and not isinstance(item, bool) for item in (value, earlier)
    )
    if not numbers:
        return value
    rest = value - earlier
    return max(round(rest, 6) if isinstance(rest, float) else rest, 0)


def thread_of(path):
    """The thread id of a Codex stream's thread.started event (its first event), or None."""
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            head = stream.read(65536)
    except OSError:
        return None
    for line in head.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "thread.started":
            thread = event.get("thread_id")
            return thread if isinstance(thread, str) and thread else None
    return None


def tell(on_session, session_id, directory):
    """on_session(session_id), whose failure (a full disk, say) must not stop the call: the
    session goes on, and only Continue may not find it later (a warning)."""
    if on_session is None or not session_id:
        return
    try:
        on_session(session_id)
    except Exception as error:  # noqa: BLE001 -- bookkeeping must not fail a call.
        warn(
            f"The session id {session_id} of {directory} could not be saved ({error!r}): if the "
            "run pauses now, Continue starts a new session",
            {"source": "call", "where": str(directory)},
        )


def session_record(session, session_id, kept, restored):
    """request.json's "session" of a call: its id (Claude: given before the CLI starts; Codex: the
    thread to resume, else null: a new thread's id is in its thread.started event), whether it is
    resumed and kept, the call folder it continues, the call folder whose lost session a new one
    replaces, and the running total that the CLI restores for it (session_totals; null when it
    starts new)."""
    return {
        "id": session_id,
        "resume": session.resume,
        "kept": kept,
        "resumed_from": session.resumed_from,
        "replaces": session.replaces,
        "restored": restored,
    }


# Claude Code's words (2.1.289) in the result of a call of a tool the session does not have: the
# CLI answers it itself, "<tool_use_error>Error: No such tool available: SendMessage. ...".
NO_SUCH_TOOL = "No such tool available"
REFUSALS = ("permission_denials", "permission_events")


def denial_findings(results, events):
    """The refusals of a Claude Code call, each once: the permission_denials of its result events
    ({tool_name, tool_use_id, tool_input}), each with the message, decision_reason and agent_id of
    the permission_denied event about the same tool call; and, as permission_events, the events
    about a call that no denial names. {} when there is none."""
    merged, by_id = [], {}
    for result in results:
        for denial in result.get("permission_denials") or []:
            key = denial.get("tool_use_id") if isinstance(denial, dict) else None
            if key is not None and key in by_id:
                continue  # the same denial in a later result of the session
            entry = dict(denial) if isinstance(denial, dict) else denial
            merged.append(entry)
            if key is not None:
                by_id[key] = entry
    rest = []
    for event in events:
        if event.get("subtype") != "permission_denied":
            continue
        entry = by_id.get(event.get("tool_use_id"))
        if entry is None:
            rest.append(event)
            continue
        for name in ("message", "decision_reason", "decision_reason_type", "agent_id"):
            if name in event and name not in entry:
                entry[name] = event[name]
    found = {}
    if merged:
        found["permission_denials"] = merged
    if rest:
        found["permission_events"] = rest
    return found


def refused_calls(events, calls):
    """The ids among `calls` ({tool_use_id: ...}) whose tool_result the CLI gave itself with an
    error saying it has no such tool (NO_SUCH_TOOL): those calls never ran."""
    found = set()
    for event in events:
        message = event.get("message") if event.get("type") == "user" else None
        content = message.get("content") if isinstance(message, dict) else None
        for block in content if isinstance(content, list) else []:
            if (
                isinstance(block, dict)
                and block.get("type") == "tool_result"
                and block.get("is_error")
                and block.get("tool_use_id") in calls
                and NO_SUCH_TOOL in json.dumps(block.get("content"))
            ):
                found.add(block["tool_use_id"])
    return found


def keep_refusals(directory, warnings):
    """The findings of a Claude Code call that failed, for its warnings.json: what was found
    before it failed, with the refusals of the result events its stream has (denial_findings)."""
    kept = dict(warnings)
    if not any(key in kept for key in REFUSALS):
        events = read_events(Path(directory) / "stdout.jsonl")
        results = [event for event in events if event.get("type") == "result"]
        if results:
            kept.update(denial_findings(results, events))
    return kept


def folders_to_make(path):
    """The folders that path.mkdir(parents=True) makes: `path` and each parent that is missing,
    deepest first."""
    found = []
    for folder in (Path(path), *Path(path).parents):
        if folder.exists() or folder.is_symlink():
            break
        found.append(folder)
    return found


def remove_if_empty(folders):
    """After a call: the folders it made only to grant them (folders_to_make), deepest first, as
    long as they are still empty. A folder that holds anything stays, and so do its parents."""
    for folder in folders:
        try:
            folder.rmdir()
        except FileNotFoundError:
            continue
        except OSError:
            break


def remove_cc_writes(folders):
    """The empty .claude/.cc-writes folders that Claude Code (2.1.289) makes in every folder where
    a shell command runs, also where the session may only read: removed from these folders after
    the call, with the .claude folder when nothing else is in it. Nothing else is touched."""
    for folder in folders:
        for current, names, _ in os.walk(folder):
            if ".claude" in names:
                claude = Path(current) / ".claude"
                try:
                    marks = claude / ".cc-writes"
                    if marks.is_dir() and not marks.is_symlink() and not any(marks.iterdir()):
                        marks.rmdir()
                    if claude.is_dir() and not claude.is_symlink() and not any(claude.iterdir()):
                        claude.rmdir()
                except OSError:
                    pass
            names[:] = [name for name in names if name != ".claude"]


def refusal_place(denial):
    """Where a refused action reached, in words: its file's folder (the session's own saved
    outputs and Claude Code's folder named as such, the temp folders cut short); "" for a shell
    command or an action without a path."""
    tool = str(denial.get("tool_name") or "")
    given = denial.get("tool_input") if isinstance(denial.get("tool_input"), dict) else {}
    path = given.get("file_path") or given.get("path") or given.get("notebook_path")
    if tool == "Bash" or not isinstance(path, str) or not path:
        return ""
    config = str(claude_config())
    if path.startswith(config + os.sep) or path == config:
        if f"{os.sep}tool-results{os.sep}" in path:
            return "~/.claude/…/tool-results (its own saved output)"
        return "~/.claude/…"
    for root in ("/private/tmp/", "/tmp/", "/private/var/folders/", "/var/folders/"):
        if path.startswith(root):
            return f"{root}…"
    folder = os.path.dirname(path)
    home = os.path.expanduser("~")
    return "~" + folder[len(home):] if folder.startswith(home + os.sep) else folder


def refusal_words(warnings, label):
    """The refusals of a call in words, each counted once (one per tool call), grouped by tool
    and place: "Claude Code refused 4 actions of the proposer: 2 Read of ~/.claude/…/tool-results
    (its own saved output), 1 Read of /tmp/…, 1 Bash command"; None when there is none."""
    entries = list(warnings.get("permission_denials") or [])
    entries += list(warnings.get("permission_events") or [])
    seen, groups = set(), {}
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        key = entry.get("tool_use_id") or id(entry)
        if key in seen:
            continue
        seen.add(key)
        tool, place = str(entry.get("tool_name") or ""), refusal_place(entry)
        groups[(tool, place)] = groups.get((tool, place), 0) + 1
    if not groups:
        return None
    parts = [
        f"{count} {tool} command{'s' if count > 1 else ''}" if tool == "Bash" and not place
        else f"{count} {tool}" + (f" of {place}" if place else "")
        for (tool, place), count in sorted(groups.items(), key=lambda item: -item[1])
        if tool  # an event that names no tool is counted only
    ]
    total = sum(groups.values())
    words = f"Claude Code refused {total} action{'s' if total > 1 else ''} of the {label}"
    return f"{words}: {', '.join(parts)}" if parts else words


def report(directory, warnings, session):
    """Keep a call's findings in its warnings.json, and tell WARN about those that look wrong:
    Claude Code's refusals in plain words (refusal_words), any other finding by its key and count
    ("unexpected_tools (1)"; Codex's findings too)."""
    if not warnings:
        return
    write_json(directory / "warnings.json", warnings)
    found = [key for key in warnings if key not in QUIET_FINDINGS]
    if not found:
        return
    refused = refusal_words(warnings, session.label()) if set(found) & set(REFUSALS) else None
    others = [key for key in found if not (refused and key in REFUSALS)]
    words = ", ".join(
        f"{key} ({len(warnings[key])})" if isinstance(warnings[key], list) else key
        for key in others
    )
    see = directory / "warnings.json"
    if refused:
        also = f"; it also reported {words}" if words else ""
        text = f"{refused}{also}. The session went on; see {see}"
    else:
        text = f"The {session.label()} call {directory} ended with these findings of its CLI: "
        text += f"{words}; see {see}"
    warn(text, {"source": "call", "where": str(directory)})


def claude_once(
    model,
    prompt,
    directory,
    workspace,
    session,
    *,
    cancel_event=None,
    on_start=None,
    on_session=None,
):
    """One non-interactive Claude Code session; retain the full JSONL trajectory. Returns
    {"text", "session_id", "warnings", "usage"} (see ask_call).

    What it may use follows the session. An ask session gets file tools and a Bash sandbox when
    session.tools (Bash allowed outright, with its environment scrubbed), the sub-agent tools with
    session.ultracode, WebFetch and shell network (every host) with session.access.network, its
    reads (read-only) and writes as extra folders, and no access to session.hidden; without tools
    its working folder is read-only. A base model gets file tools in
    its working folder (its entry's tools) and a shell only with its entry's shell, which may not
    read session.hidden; with its entry's ultracode setting also the sub-agent tools, which run
    inside the same confinement (uses_ultracode; the caller puts the keyword first in the prompt:
    base_call does). Both get WebSearch when the model's web_search is live, and the environment
    runner.claude_env, then the model's env.

    What the CLI reports about a call that still answered (denied tools, an unexpected tool or
    sub-agent, MCP servers or plugins, killed or failed background tasks, an ask session's empty
    answer, ...) is a warning: warnings.json, and WARN (SPEC 7.2 rows 56-61). The call fails
    (InfrastructureError) when it gave no usable answer, and, as v1 did, a base model's call also
    when its main turn reported an error event or an API error or ended without a final message:
    the episode tries such a call again. A session with sub-agents (ultracode) may end more than
    one turn (a background workflow wakes it again), so for it, as for every ask session, more
    than one result event is accepted (the last carries its totals) and a permission event is a
    warning. Its tokens (usage.json) are those of the whole process, sub-agents and the web search
    model included (claude_totals)."""
    ask = session.kind == "ask"
    directory, workspace = Path(directory).resolve(), Path(workspace).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    output = directory / "response.txt"
    if output.exists():
        raise InfrastructureError(f"Refusing to reuse model output: {output}")
    access = session.access
    file_tools = session.tools if ask else model.get("tools", True)
    shell = session.tools if ask else (file_tools and model.get("shell", False))
    network = bool(access.network)
    ultracode = uses_ultracode(model, session)
    # Sessions whose sub-agents and background work may go wrong without spoiling the session:
    # an ask session's, and a base model's with ultracode.
    lenient = ask or ultracode
    # An ask session with tools: its environment is scrubbed, so Claude Code runs it in its
    # default mode, whatever mode is asked for (it says "Permission mode forced to default"): it
    # is asked for that mode, and its Bash is allowed outright (it runs only in the sandbox). A
    # base model's sandboxed Bash is approved by autoAllowBashIfSandboxed in dontAsk mode.
    scrubbed = ask and session.tools
    mode = "default" if scrubbed else "dontAsk"
    web = model.get("web_search", "disabled" if ask else "live")
    # The session: kept under its id (a new one unless given), resumed, or not kept at all
    # (keep false: an ask step with resume_session: false).
    new = session.keep and not session.resume  # a resume needs the id of its session
    session_id = session.session_id or (str(uuid.uuid4()) if new else None)
    # Environment variables added to the CLI's own (request.json records them; see the notes
    # above): runner.claude_env, then the model's env and the session's.
    environment = {**CLAUDE_ENV, **text_values(model.get("env")), **text_values(session.env)}
    if scrubbed:
        environment["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] = "1"
    # Never the git status of the repository that holds the working folder (see the notes above).
    environment["CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS"] = "1"
    # A shell's temp folder of its own (Claude Code's CLAUDE_CODE_TMPDIR, which its commands get
    # as $TMPDIR), made empty now and removed when the call ends: the step's (Access.temp), or one
    # of the call's own when that path is too long for Claude Code (a base model's episode).
    temp = Path(access.temp) if shell and access.temp else None
    if temp is not None and len(str(temp).encode("utf-8")) > CLAUDE_TEMP_MAX:
        temp = call_temp(directory)
    if temp is not None:
        temp = fresh_temp(temp, directory)
    if temp is not None:
        environment["CLAUDE_CODE_TMPDIR"] = str(temp)
    # The session's own saved tool outputs and fetched files, which it may read (tool_results):
    # made now, so that it can be granted, and removed after the call while it is still empty.
    saved, made = None, []
    if file_tools and (shell or network) and session_id:
        saved = tool_results(environment, workspace, session_id)
        made = folders_to_make(saved)
        saved.mkdir(parents=True, exist_ok=True)
    allowed = list(CLAUDE_FILE_TOOLS) if file_tools else []
    if shell:
        allowed.append("Bash")
    if web == "live":
        allowed.append("WebSearch")
    if network:
        allowed.append("WebFetch")
    if ultracode:
        allowed += ULTRACODE_TOOLS
    # WebFetch is allowed for every domain, which also opens the shell sandbox's network to every
    # host (the workflow file's comments say so).
    rules = ["WebFetch(domain:*)" if tool == "WebFetch" else tool for tool in allowed]
    denied = ["mcp__*", "Skill", "PowerShell"]
    if not network:
        denied.append("WebFetch")
    if not ultracode:
        denied += ["Agent", "Task"]
    plan = {"hidden": [], "read_only": [], "writable": [], "add_dirs": []}
    filesystem = None
    if ask:
        plan = claude_paths(session, workspace, temp, saved)
        add_dirs = plan["add_dirs"] if file_tools else []
        # Rules only for the hidden paths the file tools could reach (in_reach).
        fenced = in_reach(plan["hidden"], [workspace, *add_dirs])
        for path in fenced:
            denied += [
                f"{kind}({rule_path(path)}{tail})"
                for kind in ("Read", "Edit")
                for tail in ("", "/**")
            ]
        # Without tools the working folder is read-only too.
        read_only = plan["read_only"] + ([] if session.tools else path_forms(workspace))
        for path in read_only:
            denied += [f"Edit({rule_path(path)}{tail})" for tail in ("", "/**")]
        if shell:
            filesystem = shell_filesystem(workspace, plan, read_only, session.shell_reads)
        else:
            # The sandbox mounts what exists; the rules above name paths that may not yet.
            filesystem = {
                "denyRead": [str(path) for path in fenced if path.exists()],
                "denyWrite": [str(p) for p in (*fenced, *read_only) if p.exists()],
                "allowWrite": [str(path) for path in plan["writable"]],
            }
        rule_paths = [*fenced, *read_only, *plan["writable"]]
    else:
        # --restricted confines the file tools to the working folder (and its own tool outputs);
        # these rules also keep the sandboxed Bash out of the hidden folders.
        if shell:
            plan["hidden"] = hidden_paths([*session.hidden, *claude_shared_temp()], workspace,
                                          [p for p in (temp, saved) if p])
        reach = [workspace, *(path for path in (temp, saved) if path is not None)]
        fenced = in_reach(plan["hidden"], reach)  # (in_reach: only those get rules)
        for path in fenced:
            denied += [f"Read({rule_path(path)})", f"Read({rule_path(path)}/**)"]
        if temp is not None:
            plan["writable"] = path_forms(temp)
        if saved is not None:
            plan["read_only"] = path_forms(saved)
            for path in plan["read_only"]:
                denied += [f"Edit({rule_path(path)}{tail})" for tail in ("", "/**")]
        if shell:
            filesystem = shell_filesystem(workspace, plan, plan["read_only"])
        rule_paths = [*fenced, *plan["read_only"], *plan["writable"]]
        add_dirs = [real(path) for path in (temp, saved) if path is not None and path.is_dir()]
    if network:
        net = {"allowedDomains": list(NETWORK_SITES)}
    else:
        net = {"allowedDomains": [], "deniedDomains": ["*"]}
        if ask:
            net["strictAllowlist"] = True
    net |= {"allowAllUnixSockets": False, "allowUnixSockets": [], "allowLocalBinding": False}
    settings = {
        "disableAllHooks": True,
        "autoMemoryEnabled": False,
        "disableClaudeAiConnectors": True,
        "includeGitInstructions": False,
        "permissions": {
            "defaultMode": mode,
            "allow": [rule for rule in rules if rule != "Bash" or ask],
            "deny": denied,
        },
        "sandbox": {
            "enabled": shell,
            "failIfUnavailable": shell,
            "autoAllowBashIfSandboxed": True,
            "allowUnsandboxedCommands": False,
            "excludedCommands": [],
            **({"filesystem": filesystem} if filesystem is not None else {}),
            "network": net,
        },
    }
    if ask and shell:
        # A command's output up to this many characters reaches the model whole (the CLI's most;
        # 30,000 by default); a longer one is saved in `saved`, which the session may read.
        settings["bashOutputMaxChars"] = BASH_OUTPUT_MAX
    if ultracode:
        settings["enableWorkflows"] = True
        settings["ultracode"] = True  # the mode itself; the keyword alone does not open it (2.1.301)
    fast = fast_mode(model)
    if fast:
        settings["fastMode"] = True
    if session.resume:
        session_flags = ["--resume", session_id]
    elif session_id:
        session_flags = ["--session-id", session_id]
    else:
        session_flags = ["--no-session-persistence"]
    # What the CLI restores for a resumed session (its figures go on from there): the session
    # file's last cost-state, else what the session's earlier calls reported.
    restored = None
    if session.resume:
        stop_leftovers(session.earlier, directory)
        known, restored = claude_kept_totals(session_id, environment)
        if not known:
            restored = session_totals(session.earlier, "claude", session_id)
    # Safe mode preserves subscription authentication; --bare would require API-key auth.
    command = [
        *model["command"],
        "--print",
        "--output-format",
        "stream-json",
        "--verbose",
        "--include-partial-messages",
        *session_flags,
        "--safe-mode",
        "--restricted",
        *(["--add-dir", *map(str, add_dirs)] if add_dirs else []),
        *(["--forward-subagent-text"] if ultracode else []),
        "--setting-sources",
        "",
        "--settings",
        json.dumps(settings),
        "--strict-mcp-config",
        "--mcp-config",
        '{"mcpServers":{}}',
        "--disable-slash-commands",
        "--no-chrome",
        "--permission-mode",
        mode,
        "--permission-prompts",
        "none",
        "--tools",
        ",".join(allowed),
        "--model",
        str(model.get("model") or ""),
        "--effort",
        str(model.get("effort") or ""),
    ]
    # models.<name>.system_prompt (claude, ask sessions only): the session's system prompt in place
    # of Claude Code's agent prompt, which 2.1.301 then sends with only its billing header and one
    # line of identity before it (160 characters with a 24-character prompt, against 3,535 without;
    # a local stand-in of the Messages API, 2026-10-21): a judge without tools gets its prompt alone.
    system_prompt = model.get("system_prompt") if ask else None
    if isinstance(system_prompt, str) and system_prompt.strip():
        command += ["--system-prompt", system_prompt]
    (directory / "prompt.txt").write_text(prompt, encoding="utf-8")
    hidden = [str(path) for path in plan["hidden"]]
    writes = [str(workspace)] if file_tools and (session.tools or not ask) else []
    request = {
        "model": recorded_model(model),
        "kind": session.kind,
        "step": session.step,
        "model_name": session.model_name,
        "backend": "claude",
        "cli_path": cli_path(model["command"]),
        "tools": allowed,
        "ultracode": ultracode,
        "fast": fast,
        "environment": environment,
        "session": session_record(session, session_id, session_id is not None, restored),
        "resumed_from": session.resumed_from,
        "hidden": hidden,
        "deny_read": hidden,  # the name older readers of these records know
        "deny_rules": denied,
        "access": {
            "sandbox": "claude",
            "network": network,
            "writable_roots": [*writes, *map(str, plan["writable"])],
            "add_dirs": [str(path) for path in add_dirs],
            "read_only": [str(path) for path in plan["read_only"]],
            "hidden": hidden,
            "temp": str(temp) if temp is not None else None,
            "tool_results": str(saved) if saved is not None else None,
            "requested": access.describe(),
        },
        "requested_overrides": settings,
        "note": "Requested settings; managed policy may impose additional restrictions.",
        **session.record,
    }
    write_request(directory, request)
    warnings = {}
    found = claude_warnings(model, shell)
    if found:
        warnings["model"] = found
    try:
        for key in ("model", "effort"):
            if not str(model.get(key) or "").strip():
                raise PermanentError(
                    f"Choose models.{session.model_name or '<name>'}.{key} for Claude Code before "
                    "running"
                )
        if session.resume and not session_id:
            raise PermanentError("A Claude Code session to resume needs its session id")
        check_rule_paths(rule_paths)
        tell(on_session, session_id, directory)
        # What the call leaves running is looked for in its own folders too: an ask session's
        # working folder and the temp folder of the call (no other call uses them). Not the
        # folders it writes: one may be shared (papers/, which other runs read and search).
        own = [workspace] if ask else []
        execute(
            command,
            directory,
            cwd=workspace,
            timeout=model.get("timeout_seconds") or 0,
            stdin=prompt,
            cancel_event=cancel_event,
            on_start=on_start,
            startup_timeout=STARTUP_WATCHDOG,
            env=environment,
            folders=[*own, *([temp] if temp is not None else [])],
        )
        events = []
        # Read line by line: an ultracode stream (sub-agent text, partial messages) is large. The
        # partial-message events (type stream_event, nearly all of it) are checked and left out of
        # the list: what is read below is in the other events, and the reasoning and the usage of
        # a call that did not end read the file again (record_reasoning, stream_usage).
        with open(directory / "stdout.jsonl", encoding="utf-8") as stream:
            for line in stream:
                if not line.strip():
                    continue
                event = json.loads(line)
                if not isinstance(event, dict) or not isinstance(event.get("type"), str):
                    raise ValueError("Malformed Claude Code event")
                if event["type"] != "stream_event":
                    events.append(event)
        results = [e for e in events if e["type"] == "result"]
        # An ultracode run may end more than one turn (a background workflow wakes the session
        # again); the last result carries the session's totals (of a resumed session: from what
        # its earlier calls reported, which is taken off).
        counted = results[-1:] if lenient else results
        usage = [claude_totals(result, restored) for result in counted]
        write_json(directory / "usage.json", usage)
        if (
            not results
            or (not lenient and len(results) != 1)
            or results[-1].get("subtype") != "success"
            or results[-1].get("is_error") is not False
        ):
            raise InfrastructureError("Claude Code did not complete successfully")
        result = results[-1]
        # A denied action is part of the trajectory; the answer is used. Each denial once, with
        # the words of its permission_denied event (merged_denials).
        warnings.update(denial_findings(results if lenient else [result], events))
        if len(results) > 1:
            # usage.json keeps the last result; whether its token counts are cumulative or per
            # turn is unverified, so the cost of every result is recorded for comparison.
            warnings["result_events"] = [
                {key: each.get(key) for key in ("usage", "total_cost_usd", "num_turns")}
                for each in results
            ]
        used, failure = set(), None  # failure: what fails a base model's call (v1's rules)
        others = {}  # tool_use_id -> (name, a sub-agent's): calls of tools it was not given
        for event in events:
            if event["type"] == "error":
                warnings.setdefault("error_events", []).append(event)
                failure = failure or "Claude Code reported an invocation or permission error"
            if event.get("subtype") == "permission_denied":
                # An action that was denied is part of the trajectory of a base model's session
                # with sub-agents (they try things): a warning only (denial_findings keeps it).
                # For a plain base model it fails the call (v1's rule), and for an ask session it
                # is what the failure names when the session gave no answer.
                if ask or not ultracode:
                    failure = failure or "Claude Code reported an invocation or permission error"
            if event["type"] == "system" and event.get("subtype") == "init":
                if event.get("mcp_servers"):
                    warnings.setdefault("mcp_servers", []).extend(event["mcp_servers"])
                if foreign_plugins(event.get("plugins")):
                    warnings.setdefault("plugins", []).extend(foreign_plugins(event["plugins"]))
                tools = event.get("tools")
                if ultracode and isinstance(tools, list) and not {"Workflow", "Agent"} & set(tools):
                    warnings["ultracode_unavailable"] = (
                        "The session's tool list has neither Workflow nor Agent; "
                        "ultracode cannot run sub-agents."
                    )
            if event["type"] == "assistant":
                nested = bool(event.get("parent_tool_use_id"))
                if nested and not ultracode:
                    parents = warnings.setdefault("unexpected_subagents", [])
                    if event.get("parent_tool_use_id") not in parents:
                        parents.append(event.get("parent_tool_use_id"))
                if event.get("error"):
                    if nested:
                        # A sub-agent that died on an API error is that agent's failure only.
                        warnings.setdefault("subagent_errors", []).append(event["error"])
                    else:
                        warnings.setdefault("api_errors", []).append(event["error"])
                        failure = failure or "Claude Code reported an API error"
                for block in event.get("message", {}).get("content", []):
                    if block.get("type") != "tool_use":
                        continue
                    used.add(block.get("name"))
                    if block.get("name") not in {*allowed, *CLAUDE_INTERNAL_TOOLS}:
                        others[block.get("id")] = (block.get("name"), nested)
        # A tool this session was not given: when the CLI answered the call itself with "No such
        # tool available" (it never ran; the model then knows), refused_tools, which is no cause
        # for a warning of the flow; else (it ran: --tools and the deny rules should have refused
        # it) unexpected_tools, or subagent_unexpected_tools for a sub-agent's: a warning, and the
        # answer is used.
        refused = refused_calls(events, others)
        for identifier, (name, nested) in others.items():
            if identifier in refused:
                warnings.setdefault("refused_tools", []).append(name)
            else:
                key = "subagent_unexpected_tools" if nested else "unexpected_tools"
                warnings.setdefault(key, []).append(name)
        if failure and not ask:
            raise InfrastructureError(failure)
        if ultracode and not used & {"Workflow", "Agent"}:
            warnings["ultracode_unused"] = (
                "The session never called the Workflow or Agent tool; the ultracode keyword may "
                "not have taken effect."
            )
        # Background work that was killed before it finished (by the CLI's wait ceiling, or
        # otherwise): what it had not done is lost, although the result says success.
        path = directory / "stderr.txt"
        stderr = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
        ended = [line for line in stderr.splitlines() if BACKGROUND_ENDED in line]
        if ended:
            warnings["background_tasks_ended"] = ended
        killed = ended_tasks(events, "killed")
        if killed:
            warnings["killed_tasks"] = killed
        # Sub-agents and workflows that failed (ultracode aborts a sub-agent after 600 s without
        # progress): their work is lost, although the session goes on and may end with a success.
        failed = ended_tasks(events, "failed")
        if failed:
            warnings["failed_tasks"] = failed
        if "WebSearch" in allowed:
            # Searches past the session's budget: the model got "Web search was not performed"
            # as an ordinary result (see the notes above).
            refused = searches_refused(events)
            if refused:
                warnings["web_search_budget_hit"] = refused
        response = result.get("result")
        if not isinstance(response, str) or not response.strip():
            if not ask:
                raise InfrastructureError("Claude Code returned no final response")
            if failure:
                raise InfrastructureError(f"{failure}, and it gave no final response")
            # An ask session's deliverable may be its files: must_exist or the schema decide.
            warnings["empty_final_response"] = True
            response = ""
        output.write_text(response, encoding="utf-8")
        report(directory, warnings, session)
        return {"text": response, "session_id": session_id, "warnings": warnings, "usage": usage}
    except (
        OSError,
        ValueError,
        TypeError,
        AttributeError,
        InfrastructureError,
        subprocess.TimeoutExpired,
    ) as error:
        write_json(directory / "error.json", {"type": type(error).__name__, "error": str(error)})
        # What the CLI refused before the call failed is kept all the same (warnings.json), but
        # it is no warning of the flow: the failure says what happened (no report()).
        kept = keep_refusals(directory, warnings)
        if kept:
            write_json(directory / "warnings.json", kept)
        missing = session_missing(directory) if session.resume else None
        if missing:
            raise SessionMissing(
                f"Claude Code no longer has the session {session_id} ({missing}); see {directory}"
            ) from error
        full = session_full(directory) if session_id else None
        if full:
            raise SessionFull(
                f"The context window of the session {session_id} is full ({full}); see {directory}"
            ) from error
        raise InfrastructureError(failure_text(error, directory)) from error
    finally:
        record_reasoning(
            directory, backend="claude", enabled=model.get("reasoning_summary", "auto") != "none"
        )
        clear_temp(temp)
        if ask:
            remove_cc_writes(dict.fromkeys(real(path) for path in plan["read_only"]))
        remove_if_empty(made)


# --- The tokens of Codex's sub-agents -----------------------------------------------------------
#
# Codex reports what the main agent of a call spent (`codex exec --json`'s turn.completed, a goal
# session's token reports on its own thread), never what its sub-agents spent (Codex 0.160.0). Each
# sub-agent is a thread of its own, saved in the Codex home like every thread that is not
# --ephemeral: sessions/YYYY/MM/DD/rollout-<local time>-<thread id>.jsonl. In such a file:
#  - the first line (session_meta) names the thread that started it (parent_thread_id: the call's
#    thread, or for a sub-agent's own sub-agent that sub-agent);
#  - SubAgentActivity items name the sub-agents the thread started or spoke to (agent_thread_id);
#  - each request of the thread is a token_usage_record: its thread_id, the root turn it served
#    (root_turn_id) and its counts in turn.completed's keys (a forked sub-agent's file also holds
#    copies of its parent's lines, whose thread_id is the parent's);
#  - turn_context lines give the thread's model and effort, and a turn that ended at the account's
#    usage limit has a task_complete whose error is usage_limit_exceeded.
# After a call, the files written since it began give the tree of threads under the call's thread,
# and each sub-agent counts the requests it made for the call: those of the call's root turns (a
# goal session knows them), else those made since the call began.
SUB_AGENT_KEYS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)
SESSION_SLACK = 60  # seconds: a session file written at the call's start is still the call's
PLAIN_THREAD = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")  # a thread id that is safe in a glob


def codex_home(environment):
    """The Codex home of a CLI process with this environment: its CODEX_HOME, else ~/.codex."""
    if environment.get("CODEX_HOME"):
        return Path(environment["CODEX_HOME"]).expanduser()
    return Path(environment.get("HOME") or Path.home()) / ".codex"


def moment(text):
    """Epoch seconds of a timestamp of a Codex session file ("2026-10-08T20:36:29.161Z"), or
    None."""
    try:
        found = datetime.fromisoformat(text)
    except (TypeError, ValueError):
        return None
    return (found if found.tzinfo else found.replace(tzinfo=UTC)).timestamp()


def session_meta(path):
    """The session_meta of a Codex session file (its first line), or None."""
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            line = json.loads(stream.readline())
    except (OSError, ValueError):
        return None
    if not isinstance(line, dict) or line.get("type") != "session_meta":
        return None
    payload = line.get("payload")
    return payload if isinstance(payload, dict) and isinstance(payload.get("id"), str) else None


def spawned_by(meta):
    """The thread that started the thread of a session_meta (a sub-agent's parent), or None."""
    parent = meta.get("parent_thread_id")
    source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
    spawn = source.get("subagent") if isinstance(source.get("subagent"), dict) else {}
    spawn = spawn.get("thread_spawn") if isinstance(spawn.get("thread_spawn"), dict) else {}
    parent = parent or spawn.get("parent_thread_id")
    return parent if isinstance(parent, str) and parent else None


def agent_path(meta):
    """A sub-agent's place in the tree of agents ("/root/helper"), as its session_meta says."""
    path = meta.get("agent_path")
    source = meta.get("source") if isinstance(meta.get("source"), dict) else {}
    spawn = source.get("subagent") if isinstance(source.get("subagent"), dict) else {}
    spawn = spawn.get("thread_spawn") if isinstance(spawn.get("thread_spawn"), dict) else {}
    path = path or spawn.get("agent_path")
    return path if isinstance(path, str) else None


def recent_sessions(home, started, ended):
    """{thread id: (path, session_meta)} of the session files of a Codex home that were written
    from `started` on: those in the folders of the days around the call (Codex names a folder by
    the local date when the thread began)."""
    days, at = [], started - 86400
    while at <= ended + 86400:
        day = time.strftime("%Y/%m/%d", time.localtime(at))
        if day not in days:
            days.append(day)
        at += 43200
    found = {}
    for day in days:
        try:
            entries = list(os.scandir(Path(home) / "sessions" / day))
        except OSError:
            continue
        for entry in entries:
            if not (entry.name.startswith("rollout-") and entry.name.endswith(".jsonl")):
                continue
            try:
                if entry.stat().st_mtime < started - SESSION_SLACK:
                    continue
            except OSError:
                continue
            meta = session_meta(entry.path)
            if meta is not None:
                found[meta["id"]] = (Path(entry.path), meta)
    return found


def session_file(home, thread):
    """(path, session_meta) of a thread's session file in a Codex home, whatever its day; None
    when there is none (a thread of an earlier call can be older than recent_sessions looks)."""
    if not isinstance(thread, str) or not PLAIN_THREAD.fullmatch(thread):
        return None
    for path in sorted(Path(home, "sessions").glob(f"*/*/*/rollout-*-{thread}.jsonl")):
        meta = session_meta(path)
        if meta is not None and meta["id"] == thread:
            return path, meta
    return None


@dataclass
class Spending:
    """What session_spending reads in the session file of one thread."""

    spent: dict  # the counts of its requests that are the call's (turn.completed's keys)
    named: list  # the sub-agents it started or spoke to during the call
    model: str | None  # its model and effort (its last turn_context)
    effort: str | None
    limit: str | None  # Codex's words when a turn of it ended at the usage limit during the call
    total: dict | None = None  # counted=True: Codex's last saved token_count (exec resume baseline)
    recovered_total: dict | None = None  # that counter plus unique requests persisted after it
    total_current: bool = False  # the snapshot was written during this call (may reflect a reset)


SPENDING_MARKS = ('"token_usage_record"', '"SubAgentActivity"', '"turn_context"', '"task_complete"')
COUNTED_MARKS = (*SPENDING_MARKS, '"compacted"', '"token_count"')


def session_spending(path, own, since, turns=None, counted=False):
    """What the thread `own` of a session file did for a call that began at `since` (a Spending;
    None when the file cannot be read): its own token_usage_records of the call's root turns
    (`turns`; None: of the requests made from `since` on), the sub-agents its SubAgentActivity items
    name, its model and effort, and the words of a turn that ended at the usage limit. counted:
    as Codex counts (stopped_usage): its compaction requests (named by its compacted records) are
    left out, as Codex's totals leave them out. Spending.total is the last token_count, while
    recovered_total also includes unique requests persisted after that snapshot (whose usage
    notification may have been lost)."""
    found = Spending({key: 0 for key in SUB_AGENT_KEYS}, [], None, None, None)
    requests, compactions = [], set()  # (response id, usage) of the call's own requests
    seen_requests, after_total = set(), []
    try:
        stream = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return None
    with stream:
        for line in stream:
            if not any(mark in line for mark in (COUNTED_MARKS if counted else SPENDING_MARKS)):
                continue  # only these lines matter, and a long session's file is large
            try:
                event = json.loads(line)
            except ValueError:
                continue
            payload = event.get("payload") if isinstance(event, dict) else None
            if not isinstance(payload, dict):
                continue
            at = moment(event.get("timestamp"))
            recent = at is None or at >= since
            if event.get("type") == "token_usage_record" and payload.get("thread_id") == own:
                usage = payload.get("usage")
                response = payload.get("response_id")
                if isinstance(response, str) and response:
                    if response in seen_requests:
                        continue
                    seen_requests.add(response)
                mine = payload.get("root_turn_id") in turns if turns is not None else recent
                if mine and isinstance(usage, dict):
                    requests.append((response, usage))
                if counted and isinstance(usage, dict):
                    after_total.append((response, usage))
            elif counted and event.get("type") == "compacted":
                if isinstance(payload.get("compaction_response_id"), str):
                    compactions.add(payload["compaction_response_id"])
            elif counted and payload.get("type") == "token_count":
                info = payload.get("info") if isinstance(payload.get("info"), dict) else {}
                total = info.get("total_token_usage")
                if isinstance(total, dict):
                    found.total = {key: count(total.get(key)) for key in SUB_AGENT_KEYS}
                    found.total_current = recent
                    after_total.clear()
            elif event.get("type") == "turn_context":
                found.model = text_or(payload.get("model"), found.model)
                found.effort = text_or(payload.get("effort"), found.effort)
            elif recent and payload.get("type") == "task_complete":
                error = payload.get("error") if isinstance(payload.get("error"), dict) else {}
                if error.get("codex_error_info") == "usage_limit_exceeded":
                    found.limit = str(error.get("message") or "usage_limit_exceeded")
            item = payload.get("item")
            if recent and isinstance(item, dict) and item.get("type") == "SubAgentActivity":
                thread = item.get("agent_thread_id")
                if isinstance(thread, str) and thread not in found.named:
                    found.named.append(thread)
    for response, usage in requests:
        if counted and response is not None and response in compactions:
            continue
        for key in SUB_AGENT_KEYS:
            found.spent[key] += count(usage.get(key))
    if found.total is not None:
        found.recovered_total = dict(found.total)
        for response, usage in after_total:
            if response is not None and response in compactions:
                continue
            for key in SUB_AGENT_KEYS:
                found.recovered_total[key] += count(usage.get(key))
    return found


def text_or(value, default):
    return value if isinstance(value, str) and value else default


def sub_agent_usage(home, root, started, turns=None):
    """The sub-agents of the thread `root` (and theirs) in a call that began at `started`, from the
    session files of the Codex home `home` (`turns`: the call's root turns, see session_spending):
    ({thread id: {"spent", "parent", "path", "model", "effort"}}, in the order of the tree; what
    could not be counted, in words; the words of each sub-agent that hit the usage limit)."""
    files = recent_sessions(home, started, time.time())
    if root not in files:
        found = session_file(home, root)
        if found is None:
            return {}, [
                f"Codex's session file of the call's thread {root} is not in "
                f"{Path(home) / 'sessions'}: its sub-agents' tokens are not counted"
            ], []
        files[root] = found
    children = {}
    for thread, (_, meta) in files.items():
        children.setdefault(spawned_by(meta), []).append(thread)
    agents, missing, limits, queue_, seen = {}, [], [], [root], {root}
    while queue_:
        thread = queue_.pop(0)
        path, meta = files[thread]
        read = session_spending(path, thread, started, turns)
        if read is None:
            missing.append(f"Codex's session file {path} cannot be read: its tokens are not "
                           "counted")
            continue
        if thread != root:
            agents[thread] = {"spent": read.spent, "parent": spawned_by(meta),
                              "path": agent_path(meta), "model": read.model, "effort": read.effort}
            if read.limit:
                limits.append(f"{agent_path(meta) or thread}: {read.limit}")
        for child in [*children.get(thread, []), *read.named]:
            if child in seen:
                continue
            seen.add(child)
            if child not in files:
                found = session_file(home, child)
                if found is None:
                    missing.append(
                        f"The sub-agent {child} (of {thread}) has no session file in "
                        f"{Path(home) / 'sessions'}: its tokens are not counted"
                    )
                    continue
                files[child] = found
            queue_.append(child)
    return agents, missing, limits


def sub_agent_record(thread, agent):
    """A sub-agent's record in usage.json: its counts (turn.completed's keys), and which agent it
    is: {"sub_agent": {thread_id, agent_path, parent_thread_id, model, effort}}."""
    return {
        **agent["spent"],
        "sub_agent": {
            "thread_id": thread,
            "agent_path": agent.get("path"),
            "parent_thread_id": agent.get("parent"),
            "model": agent.get("model"),
            "effort": agent.get("effort"),
        },
    }


def other_sub_agents(agents, model):
    """Warnings for the sub-agents that ran another model or effort than the call's (spawn_agent
    can name them): their tokens are weighed with the call's model's prices all the same. Codex
    sends ultra as xhigh or max."""
    efforts = {model.get("effort")}
    if model.get("effort") == "ultra":
        efforts |= {"xhigh", "max"}
    found = []
    for thread, agent in agents.items():
        other_model = agent.get("model") and agent["model"] != model.get("model")
        other_effort = agent.get("effort") and agent["effort"] not in efforts
        if other_model or other_effort:
            found.append(
                f"The sub-agent {agent.get('path') or thread} ran {agent.get('model')} at "
                f"{agent.get('effort')}, not {model.get('model')} at {model.get('effort')}: its "
                "tokens are weighed with the call's model's prices"
            )
    return found


def with_sub_agents(usage, root, home, started, model):
    """A call's usage records (its turn.completed usage) and after them one record per sub-agent
    that spent tokens (sub_agent_usage, sub_agent_record); and the warnings for warnings.json: what
    could not be counted (sub_agent_tokens), sub-agents of another model or effort
    (sub_agent_models), sub-agents that hit the usage limit (sub_agent_usage_limit). Reading
    Codex's files never fails the call: what goes wrong there is a warning."""
    if not root:
        return usage, {}  # Codex named no thread: it started no sub-agent either
    try:
        agents, missing, limits = sub_agent_usage(home, root, started)
    except Exception as error:  # noqa: BLE001 -- counting must never fail a call
        return usage, {"sub_agent_tokens": [f"The sub-agents' tokens could not be read "
                                            f"({error!r}): not counted"]}
    records = [sub_agent_record(thread, agent) for thread, agent in agents.items()
               if any(agent["spent"].values())]
    notes = {"sub_agent_tokens": missing, "sub_agent_models": other_sub_agents(agents, model),
             "sub_agent_usage_limit": limits}
    return usage + records, {key: value for key, value in notes.items() if value}


def stopped_usage(directory, model, environment, started, restored):
    """usage.json of a kept Codex exec call that ended before its turn.completed (a pause, a
    usage limit, a failure): what its thread's requests since the call began spent, as Codex's
    session file holds them (one token_usage_record per request) and as Codex counts them (its
    compaction requests left out, as its totals leave them out), marked "partial", with the
    thread's total then ("thread_total": Codex's own running total, its file's last token_count;
    without one, what the session had before, `restored`, and this), and a record per sub-agent as
    with_sub_agents gives them. So the episode's tokens and the problem's token limit count it at
    once, and a call that resumes the thread counts only its own (session_totals): the
    turn.completed of the resumed thread goes on from that same running total, so a compaction of
    the stopped call can no longer make it look smaller than the total taken off it, when
    codex_own kept the whole total, counting the stopped call twice. Nothing when the session file
    cannot be found or read. Never raises."""
    try:
        thread = thread_of(directory / "stdout.jsonl")
        home = codex_home({**os.environ, **(environment or {})})
        found = session_file(home, thread) if thread else None
        spent = session_spending(found[0], thread, started, counted=True) if found else None
        if spent is None or not any(spent.spent.values()):
            return
        record = {**spent.spent, "partial": True, "source": str(found[0])}
        total = dict(restored or {})
        for key in CODEX_COUNTS:
            total[key] = count(total.get(key)) + count(spent.spent.get(key))
        own = spent.total
        if own and count(own.get("input_tokens")) >= count((restored or {}).get("input_tokens")):
            total = {**total, **own}
        record["thread_total"] = total
        usage, _ = with_sub_agents([record], thread, home, started, model)
        write_json(directory / "usage.json", usage)
    except Exception:  # noqa: BLE001, S110 -- counting must never fail a call.
        pass


# What a rollout copy leaves out (keep_rollout): the account's ids and the repository's git state
# in the session header, and the plan's rate-limit details but the primary window (the records are
# read by the proposer, which has the network).
ROLLOUT_HIDDEN = {"session_meta": ("creator_account_id", "creator_user_id", "git")}


def redacted_rollout_line(line):
    """One line of a session file as the records keep it (ROLLOUT_HIDDEN). A line that is not a
    JSON object is kept as it is."""
    try:
        record = json.loads(line)
    except (ValueError, RecursionError):
        return line
    if not isinstance(record, dict) or not isinstance(record.get("payload"), dict):
        return line
    payload, changed = record["payload"], False
    for key in ROLLOUT_HIDDEN.get(record.get("type"), ()):
        if key in payload:
            del payload[key]
            changed = True
    limits = payload.get("rate_limits")
    if payload.get("type") == "token_count" and isinstance(limits, dict):
        payload["rate_limits"] = {"primary": limits.get("primary")}
        changed = True
    if not changed:
        return line
    return json.dumps(record, ensure_ascii=False) + "\n"


def keep_rollout(directory, thread, home, named=None):
    """Copy Codex's session file of a base model call's thread (its rollout: one record per model
    request, compaction requests included, and every item the model saw) into the call folder as
    rollout.jsonl, at the end of the call, however it ended, without what ROLLOUT_HIDDEN names.
    The proposer's sandbox cannot read the Codex home, and Codex may prune it, so the records must
    hold every request (tokenprofile.py reads the copies and the Codex home, the largest first).
    `named`: the path the server gave for the thread (a goal session), used when its file name
    names the thread; else the thread's file in the Codex home `home`. A thread with no session
    file (the stand-ins of the tests) is no warning; a file that cannot be copied is one. Never
    raises. Returns the copy's path, or None."""
    if not isinstance(thread, str) or not PLAIN_THREAD.fullmatch(thread):
        return None
    source = None
    try:
        if isinstance(named, str) and named:
            path = Path(named)
            if path.name.endswith(f"-{thread}.jsonl") and path.is_file():
                source = path
        if source is None and home is not None:
            found = session_file(home, thread)
            source = found[0] if found else None
        if source is None:
            return None
        target = Path(directory) / ROLLOUT_COPY
        temporary = target.with_name(target.name + ".tmp")
        with open(source, encoding="utf-8", errors="replace") as reading, \
                open(temporary, "w", encoding="utf-8") as writing:
            for line in reading:
                writing.write(redacted_rollout_line(line))
        temporary.replace(target)
        return target
    except Exception as error:  # noqa: BLE001 -- a copy for the records must not fail a call
        warn(f"Codex's session file of the call {directory} ({source}) could not be copied into "
             f"its folder ({error!r}): its token profile reads the Codex home instead",
             {"source": "call", "where": str(directory)})
        return None


def stopped_total(folder):
    """The thread's total that a stopped Codex call's usage.json holds (stopped_usage), or None."""
    try:
        records = read_json(Path(folder) / "usage.json")
    except (OSError, ValueError):
        return None
    for record in records if isinstance(records, list) else []:
        if isinstance(record, dict) and isinstance(record.get("thread_total"), dict):
            return dict(record["thread_total"])
    return None


def codex_once(
    model,
    prompt,
    directory,
    workspace,
    session,
    *,
    sandbox=None,
    cancel_event=None,
    on_start=None,
    on_session=None,
):
    """One `codex exec` session; retain the full JSON trajectory. Returns {"text", "session_id",
    "warnings", "usage"} (see ask_call).

    It may use a shell and file edits when session.tools (an ask session) or its entry's tools (a
    base model), and hosted web search as the model's web_search says. Its folders are
    session.access's, under the Codex permission profile session.profile (sandbox on and not
    Windows; sandbox None means runner.sandbox), or Codex's own --sandbox modes otherwise; a
    profile is an allowlist, so session.hidden needs no rule. session.schema is passed as
    --output-schema, also when it resumes a thread (Codex 0.160.0 holds the resumed turn to it). A
    kept session (Session.kept: every call but those of an ask step with resume_session: false)
    runs without --ephemeral and reports its thread id (on_session, as soon as Codex prints it,
    also when the CLI fails at once, and the result's session_id); session.resume continues the
    thread session.session_id (`codex exec ... resume <id> -`), whose turn.completed then has the
    thread's total: what the earlier calls reported (session_totals) is taken off, so usage.json
    has what this call spent. A model with sub_agents: true gets Codex's sub-agents
    (runner.codex_sub_agents after runner.codex_settings) and no --ephemeral either: a sub-agent
    forks the call's saved thread, and its own session file holds its tokens. Its collab_tool_call
    items are its own tools, and
    usage.json gets a record for each sub-agent besides the main agent's turns (with_sub_agents):
    Codex's turn.completed counts the main agent only (Codex 0.160.0). A sub-agent that hit the
    account's usage limit pauses the whole run, as the main agent's would (the call keeps its
    answer).

    What Codex reports about a call that still completed (an unexpected tool item, its error
    notices, tool actions the sandbox denied, an ask session's empty final message, a sub-agent
    whose tokens cannot be found) is a warning (warnings.json, and WARN). The call fails when it did
    not complete, and a base model's call also when its final message is empty (v1's rule: the
    episode tries it again)."""
    ask = session.kind == "ask"
    sandbox = SANDBOX if sandbox is None else sandbox
    directory, workspace = Path(directory).resolve(), Path(workspace).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    output = directory / "response.txt"
    if output.exists():
        raise InfrastructureError(f"Refusing to reuse model output: {output}")
    access = session.access
    local_tools = session.tools if ask else model.get("tools", True)
    web = model.get("web_search", "disabled" if ask else "live")
    sub_agents = codex_sub_agents(model)
    sub_settings = sub_agent_settings(model)
    # An ask session's commands get no *KEY*, *SECRET* or *TOKEN* variable of the Codex process (the
    # provider credentials of CLI_VARIABLES), which Codex 0.160.0 passes on otherwise: as
    # CLAUDE_CODE_SUBPROCESS_ENV_SCRUB for Claude. runner.codex_settings may change it.
    scrubbed = ask and local_tools
    overrides = {
        "approval_policy": "never",
        "history.persistence": "none",
        "check_for_update_on_startup": False,
        "features.shell_tool": local_tools,
        **({"shell_environment_policy.ignore_default_excludes": False} if scrubbed else {}),
        **CODEX_TRIMS,
        **sub_settings,  # sub_agents: true: after runner.codex_settings, so that it wins
        "web_search": web,
        "model_reasoning_effort": model["effort"],
        "model_reasoning_summary": model.get("reasoning_summary", "auto"),
        "hide_agent_reasoning": False,
    }
    # A model with an api_key reaches its endpoint with that key (api_route): the provider is
    # defined on the command line, its key goes into the CLI's environment at launch only.
    api = api_route({"name": session.model_name, **model})
    if api is not None:
        overrides["model_provider"] = API_PROVIDER
        overrides[f"model_providers.{API_PROVIDER}"] = api.definition()
        overrides.update(api.settings())
    fast = fast_mode(model)
    if fast:
        overrides["service_tier"] = CODEX_FAST_TIER
    if (model.get("compact_tokens") or 0) > 0:
        overrides["model_auto_compact_token_limit"] = model["compact_tokens"]
    if sys.platform == "win32":
        overrides["windows.sandbox"] = model.get("windows_sandbox", "unelevated")
    # A base model call's own options (llm(..., codex=...)): after every other setting, so that
    # they win, and the settings they may never change set again after them.
    own, option_records = call_settings(model, directory) if not ask else ({}, {})
    if own:
        write_call_files(model, directory)
        overrides.update(own)
        overrides.update(PROTECTED_EXEC)
    if api is not None:
        # The model's commands never get the key (*KEY* names are left out): last of all, so
        # that no table of runner.codex_settings (shell_environment_policy = {...}) undoes it.
        overrides.pop(API_SCRUB, None)
        overrides[API_SCRUB] = False
    environment = {**text_values(model.get("env")), **text_values(session.env)}
    # the variables its commands need (shell_env: this machine's CPLUS_INCLUDE_PATH), which they
    # inherit from the CLI here
    environment.update(text_values(model.get("shell_env")))
    kept = session.kept()
    command = [
        *model["command"],
        "exec",
        *([] if kept or sub_agents else ["--ephemeral"]),
        "--ignore-user-config",
        "--ignore-rules",
        "--skip-git-repo-check",
        "--json",
        "--color",
        "never",
    ]
    command += inherited_openai_base_url_arguments(command, overrides, environment)
    arguments = []
    if sandbox and os.name != "nt":
        name = session.profile
        entries = profile_entries(
            access,
            workspace="write" if local_tools or not ask else "read",
            executable=model["command"][0],
        )
        arguments = profile_arguments(name, entries, access.network)
        resolved = {
            "sandbox": "permission_profile",
            "profile": name,
            "filesystem": entries,
            "network": bool(access.network),
        }
    else:
        mode = "workspace-write" if local_tools else "read-only"
        writable = []
        for path in granted(access.write):
            path.mkdir(parents=True, exist_ok=True)
            if real(path) != workspace:
                writable.append(str(real(path)))
        overrides["sandbox_workspace_write.network_access"] = bool(access.network)
        if writable:
            overrides["sandbox_workspace_write.writable_roots"] = writable
        command += ["--sandbox", mode]
        resolved = {
            "sandbox": mode,
            "writable_roots": [str(workspace), *writable] if mode != "read-only" else [],
            "network": bool(access.network) and mode != "read-only",
        }
    command += [
        "--model",
        model["model"],
        "--cd",
        str(workspace),
        "--output-last-message",
        str(output),
    ]
    if session.schema:
        command += ["--output-schema", str(Path(session.schema).resolve())]
    for key, value in overrides.items():
        command += ["-c", f"{key}={toml_value(value)}"]
    command += arguments
    if session.resume:
        command += ["resume", str(session.session_id)]
    command.append("-")
    # The call's temp folder of its own (Access.temp: granted in the profile above), its TMPDIR,
    # which Codex passes on to its commands. An ask session's is emptied now and removed when the
    # call ends; a base model's is its episode's, which the harness and the episode's other calls
    # share (it goes with the episode).
    temp = Path(access.temp) if access.temp else None
    if temp is not None and ask:
        temp = fresh_temp(temp, directory)
    if temp is not None:
        temp.mkdir(parents=True, exist_ok=True)
        environment["TMPDIR"] = str(temp)
        # zsh (the shell Codex runs commands in) writes a here-document's file at $TMPPREFIX*,
        # /tmp/zsh unless set, which the sandbox denies (`cat <<EOF` fails): the call's temp.
        environment["TMPPREFIX"] = str(temp / "zsh")
    restored = None
    if session.resume:
        stop_leftovers(session.earlier, directory)
        restored = session_totals(session.earlier, "codex", session.session_id)
    (directory / "prompt.txt").write_text(prompt, encoding="utf-8")
    write_request(
        directory,
        {
            "model": recorded_model(model),
            "kind": session.kind,
            "step": session.step,
            "model_name": session.model_name,
            "backend": "codex",
            "cli_path": cli_path(model["command"]),
            "fast": fast,
            "sub_agents": sub_agents,
            "sub_agent_settings": sub_settings or None,
            "access": {**resolved, "requested": access.describe()},
            "hidden": [str(path) for path in session.hidden],
            "output_schema": str(session.schema) if session.schema else None,
            "environment": environment,
            "session": session_record(
                session, session.session_id if session.resume else None, kept, restored
            ),
            "resumed_from": session.resumed_from,
            "requested_overrides": overrides,
            "note": "Requested settings; managed policy can further restrict permissions.",
            **session.record,
            **option_records,
        },
    )
    warnings = {}
    if session.ultracode:
        warnings["ultracode_unavailable"] = (
            "Codex has no ultracode: it is ignored (a Codex model's sub-agents are its sub_agents "
            "setting)."
        )
    told = []  # the kept session's thread id, once on_session has heard it
    started = time.time()  # when the call began: the sub-agents' session files are newer

    def watch():
        if kept and not told and on_session is not None:
            thread = session.session_id if session.resume else thread_of(directory / "stdout.jsonl")
            if thread:
                told.append(thread)
                tell(on_session, thread, directory)

    try:
        if session.resume and not session.session_id:
            raise PermanentError("A Codex session to resume needs its thread id")
        from goal import provider_route

        execute(
            command,
            directory,
            cwd=workspace,
            timeout=model.get("timeout_seconds") or 0,
            stdin=prompt,
            cancel_event=cancel_event,
            on_start=on_start,
            startup_timeout=STARTUP_WATCHDOG,
            # the API key only here: request.json keeps `environment` without it
            env={**environment, API_KEY_VARIABLE: api.key} if api is not None
            else environment or None,
            watch=watch,
            route=provider_route(command, {**cli_environment(), **environment}),
            # (as claude_once: an ask session's own folders, not the ones it writes; a base
            # model's temp folder is its episode's, which the episode's sweep covers)
            folders=[workspace, *([temp] if temp is not None else [])] if ask else [],
        )
        watch()
        events = [
            json.loads(line)
            for line in (directory / "stdout.jsonl").read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if any(not isinstance(event, dict) for event in events):
            raise ValueError("Malformed Codex event: expected an object")
        if any(not isinstance(event.get("type"), str) for event in events):
            raise ValueError("Malformed Codex event: expected a string type")
        completed = [e for e in events if e["type"] == "turn.completed"]
        usage = codex_own([e.get("usage", {}) for e in completed], restored)
        if sub_agents:  # the sub-agents' tokens, from Codex's session files
            home = codex_home({**os.environ, **environment})
            usage, notes = with_sub_agents(
                usage, thread_of(directory / "stdout.jsonl"), home, started, model
            )
            warnings.update(notes)
            if notes.get("sub_agent_usage_limit"):
                # As for the main agent: the account's limit stops every call, so the whole run
                # pauses (this call keeps its answer). Codex says so only in the sub-agent's file.
                words = notes["sub_agent_usage_limit"][0]
                INTERRUPT.request("usage_limit", f"A sub-agent reached the usage limit: {words}")
        write_json(directory / "usage.json", usage)
        if not completed or any(e["type"] == "turn.failed" for e in events):
            raise InfrastructureError("Codex did not complete successfully")
        allowed = {"agent_message", "reasoning", "todo_list", "error"}
        if local_tools:
            allowed |= {"command_execution", "file_change"}
        if web != "disabled":
            allowed |= {"web_search", "web_search_call"}
        if sub_agents:  # Codex's collaboration tools (spawn_agent, wait_agent, ...)
            allowed.add("collab_tool_call")
        # A top-level error event or an error item is not fatal when the turn completes: kept
        # (errors). Codex's notices that it reconnects by itself ("Reconnecting... 2/5 (HTTP
        # 503)": the provider was busy for a moment) are kept apart (retries): no warning.
        errors, unexpected, retries = [], [], []
        for event in events:
            if event["type"] == "error":
                message = event.get("message")
                reconnect = isinstance(message, str) and message.startswith("Reconnecting")
                (retries if reconnect else errors).append(event)
            elif event["type"].startswith("item."):
                item = event.get("item")
                if not isinstance(item, dict) or item.get("type") not in allowed:
                    kind = item.get("type") if isinstance(item, dict) else "(not an object)"
                    if kind not in unexpected:
                        unexpected.append(kind)
                elif item["type"] == "error" and event["type"] == "item.completed":
                    errors.append(item)
        if errors:
            warnings["errors"] = errors
        if retries:
            warnings["retries"] = retries
        if unexpected:
            # Codex used a tool this session was not given: the answer is used, with a warning.
            warnings["unexpected_tools"] = unexpected
        stderr = (directory / "stderr.txt").read_text(encoding="utf-8", errors="replace")
        policy_denials = [
            line
            for line in stderr.splitlines()
            if "codex_core::tools::" in line
            and "error=" in line
            and any(
                marker in line
                for marker in (
                    "blocked by policy",
                    "writing is blocked by read-only",
                    "rejected by user approval settings",
                )
            )
        ]
        if policy_denials:
            # A sandboxed tool action that was denied is part of the trajectory, not a failure.
            warnings["policy_denials"] = policy_denials
        text = output.read_text(encoding="utf-8") if output.is_file() else ""
        if not text.strip():
            if not ask:
                raise InfrastructureError("Codex returned no final response")
            warnings["empty_final_response"] = True
            text = ""
        session_id = (told[0] if told else thread_of(directory / "stdout.jsonl")) if kept else None
        report(directory, warnings, session)
        return {"text": text, "session_id": session_id, "warnings": warnings, "usage": usage}
    except (OSError, ValueError, InfrastructureError, subprocess.TimeoutExpired) as error:
        write_json(directory / "error.json", {"type": type(error).__name__, "error": str(error)})
        missing = session_missing(directory) if session.resume else None
        if missing:
            raise SessionMissing(
                f"Codex no longer has the session {session.session_id} ({missing}); "
                f"see {directory}"
            ) from error
        full = session_full(directory) if kept else None
        if full:
            thread = thread_of(directory / "stdout.jsonl") or session.session_id
            raise SessionFull(
                f"The context window of the Codex thread {thread} is full ({full}); see {directory}"
            ) from error
        raise InfrastructureError(failure_text(error, directory)) from error
    finally:
        try:
            # A CLI that died at once, or that a Pause stopped before watch() looked again, still
            # named its thread: it is told, so that Continue resumes it.
            watch()
        except OSError:
            pass
        if kept and not (directory / "usage.json").exists():
            stopped_usage(directory, model, environment, started, restored)
        if ask:
            clear_temp(temp)
        else:  # a base model call, however it ended: Codex's file of its thread, for the records
            thread = (told[0] if told else None) or thread_of(directory / "stdout.jsonl")
            thread = thread or (session.session_id if session.resume else None)
            keep_rollout(directory, thread, codex_home({**os.environ, **environment}))
        record_reasoning(directory)


CLI_WORDS = {"claude": "Claude Code", "codex": "Codex"}


def check_settings(model, session, directory):
    """A model entry without what a call cannot be made without (its command, model or effort:
    SPEC 7.2 row 54, for both backends) is a failure that no retry fixes, which says what to
    choose: the step is blocked, or the episode ends, with these words, and Continue goes on once
    the workflow file has the setting. The CLI is not started."""
    cli = CLI_WORDS.get(model.get("backend"), "the CLI")
    for key in ("command", "model", "effort"):
        value = model.get(key)
        if value if isinstance(value, list) else str(value or "").strip():
            continue
        error = PermanentError(
            f"Choose models.{session.model_name or '<name>'}.{key} for {cli} before running"
        )
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        write_json(directory / "error.json", {"type": type(error).__name__, "error": str(error)})
        raise error


def call_once(model, prompt, directory, workspace, session, **options):
    """One attempt of a call on the model's backend (claude_once or codex_once)."""
    backend = model.get("backend")
    if backend in CLI_WORDS:
        check_settings(model, session, directory)
    if backend == "claude":
        return claude_once(model, prompt, directory, workspace, session, **options)
    if backend == "codex":
        return codex_once(model, prompt, directory, workspace, session, **options)
    raise PermanentError(f"Unknown backend: {backend!r} (the model's backend is codex or claude)")


def ask_call(
    model,
    prompt,
    call_dir,
    workspace,
    session,
    *,
    output_schema=None,
    cancel_event=None,
    on_retry=None,
    on_session=None,
    resume_prompt=None,
):
    """One session of an `ask` step (steps.ask builds the Session): `model` answers `prompt` in
    the working folder `workspace`, recorded in the call folder `call_dir` (prompt.txt,
    request.json, launch.json, stdout.jsonl, stderr.txt, response.txt, usage.json, reasoning.md,
    warnings.json, error.json). output_schema (or session.schema) is the answer's JSON Schema file.

    Returns {"text": the final message ("" when there was none: a warning), "session_id": the id
    of a kept session (Claude's session, Codex's thread; else None), "warnings": the CLI's
    findings (warnings.json), "usage": the records of usage.json}.

    A failure that may pass (the provider unavailable, the network, a stall, an exit for no
    permanent reason) is tried again in the same folder within runner.retries (waiting_call): the
    failed attempt's files go to call_dir/failed-NN/, and on_retry(that folder) runs first
    (steps.ask moves its move_aside names there). A kept session that the failed attempt had
    started (or resumed) is resumed by the next attempt, which is sent resume_prompt (steps.ask:
    the step's continue text; None: the same prompt). on_session(id) hears a kept session's id as
    soon as it is known (Claude: before the CLI starts; Codex: when it prints it).

    Raises Interruption (the whole run pauses) for a reached usage limit, a sign-out, an outage
    longer than the retry window, or a Pause; SessionMissing when the CLI no longer has a session
    that was to be resumed; InfrastructureError when the call failed."""
    if output_schema is not None:
        session = replace(session, schema=Path(output_schema))
    call_dir = Path(call_dir).resolve()
    current = [session, prompt]  # the session and the prompt of the next attempt

    def once():
        return call_once(
            model,
            current[1],
            call_dir,
            workspace,
            current[0],
            cancel_event=cancel_event,
            on_session=on_session,
        )

    def before_retry(failed):
        attempt = current[0]
        if attempt.kept():
            started = attempt.session_id if attempt.resume else None
            started = started or session_started(failed, model.get("backend"), attempt.session_id)
            if started:
                current[0] = replace(
                    attempt,
                    session_id=started,
                    resume=True,
                    resumed_from=f"{call_dir.name}/{failed.name}",
                    earlier=(*attempt.earlier, failed),
                )
                current[1] = resume_prompt or prompt
        if on_retry is not None:
            on_retry(failed)

    return waiting_call(once, call_dir, session.label(), cancel_event, on_retry=before_retry)


def base_call(
    model,
    prompt,
    directory,
    workspace,
    session,
    *,
    sandbox=True,
    cancel_event=None,
    on_start=None,
    goal=False,
    goal_texts=None,
    on_usage=None,
    on_thread=None,
    resume_thread=None,
    resumed_from=None,
    on_session=None,
):
    """One base model call (an llm() call of a harness) on either backend: its final message.
    goal=True makes it a Codex goal session with the step's goal_texts; the four keywords after
    goal_texts belong to a goal session alone (see codex_goal_once). A call without a usable
    answer fails (InfrastructureError), and the episode tries it again within runner.retries.

    A plain call (goal=False) keeps its session as session says (Episode.model_call: always),
    and on_session(id) hears its id as soon as it is known (Claude: before the CLI starts; Codex:
    when it prints it); session.resume continues an earlier call's session, and `prompt` is then
    what that session is told (the step's continue text).

    A Claude base model with the ultracode setting is sent ULTRACODE_KEYWORD and a blank line
    before the prompt, and may use the sub-agent tools (inside the same confinement); prompt.txt
    records the text sent, while the episode's journal still keys the call by the harness's own
    prompt (what a replay matches)."""
    backend = model.get("backend", "claude")
    if goal and backend != "codex":
        raise ValueError(GOAL_NEEDS_CODEX)
    if backend in CLI_WORDS:
        check_settings(model, session, directory)
    if goal:
        return codex_goal_once(
            model,
            prompt,
            directory,
            workspace,
            session,
            goal_texts=goal_texts,
            sandbox=sandbox,
            cancel_event=cancel_event,
            on_start=on_start,
            on_usage=on_usage,
            on_thread=on_thread,
            resume_thread=resume_thread,
            resumed_from=resumed_from,
        )
    if backend == "claude":
        sent = f"{ULTRACODE_KEYWORD}\n\n{prompt}" if uses_ultracode(model, session) else prompt
        reply = claude_once(
            model,
            sent,
            directory,
            workspace,
            session,
            cancel_event=cancel_event,
            on_start=on_start,
            on_session=on_session,
        )
        return reply["text"]
    if backend == "codex":
        reply = codex_once(
            model,
            prompt,
            directory,
            workspace,
            session,
            sandbox=sandbox,
            cancel_event=cancel_event,
            on_start=on_start,
            on_session=on_session,
        )
        return reply["text"]
    raise PermanentError(f"Unknown backend: {backend!r} (the model's backend is codex or claude)")


def codex_goal_once(
    model,
    prompt,
    directory,
    workspace,
    session,
    *,
    goal_texts,
    sandbox=True,
    cancel_event=None,
    on_start=None,
    on_usage=None,
    on_thread=None,
    resume_thread=None,
    resumed_from=None,
):
    """A Codex goal session, the call behind llm(prompt, goal=True): goal.run_goal runs it through
    `codex app-server` with the step's texts (goal_texts, a goal.GoalTexts) and writes the call
    folder (the files of an exec call, plus goal.json and turns.jsonl); the return value is the
    final answer. It has the base model's sandbox, session.access and `sandbox` exactly as
    codex_once takes them, and it stops as soon as INTERRUPT or cancel_event is set. The model's
    timeout_seconds (an exec call's own timeout) does not apply: a goal ends by completion, by a
    limit of its episode or by a pause, never by running long.

    The hooks tie it to its episode (Episode.model_call gives them): on_usage(tokens) reports what
    this call has spent so far, on_thread(thread_id) names its Codex thread as soon as there is
    one, and resume_thread continues the thread of an earlier call folder (resumed_from) instead
    of starting a new goal. Failures are as codex_once's: a transient one is an
    InfrastructureError that the episode retries (the thread goes on), one that trying again
    cannot fix has `permanent = True` among its causes (see retryable), and an Interruption (the
    usage limit, a pause of the run, a safety guard that found what a person must fix) is raised
    as it is."""
    import goal  # not at the top: goal.py imports this module

    directory = Path(directory).resolve()
    if goal_texts is None:
        directory.mkdir(parents=True, exist_ok=True)
        error = PermanentError(
            "llm(..., goal=True) needs the goal session texts of its step (goal_session in the "
            "workflow file), and this step has none"
        )
        write_json(directory / "error.json", {"type": type(error).__name__, "error": str(error)})
        raise error
    record = {
        "kind": session.kind,
        "step": session.step,
        "model_name": session.model_name,
        "hidden": [str(path) for path in session.hidden],
        **session.record,
    }
    # The server's environment gets the session's (the episode's MH_EPISODE) and, as an exec
    # call's, TMPDIR: the call's temp folder (Access.temp), which its profile grants.
    environment = text_values(session.env)
    if session.access.temp:
        Path(session.access.temp).mkdir(parents=True, exist_ok=True)
        environment["TMPDIR"] = str(session.access.temp)
    try:
        outcome = goal.run_goal(
            model,
            prompt,
            directory,
            workspace,
            texts=goal_texts,
            access=session.access,
            sandbox=sandbox,
            cancel_event=cancel_event,
            interrupt=INTERRUPT,
            on_start=on_start,
            on_usage=on_usage,
            on_thread=on_thread,
            resume_thread=resume_thread,
            resumed_from=resumed_from,
            record=record,
            env=environment,
        )
    except InfrastructureError as error:
        # As codex_once does: name the folder and the provider's refusal (a permanent failure).
        raise InfrastructureError(failure_text(error, directory)) from error
    return outcome.text


# --- Usage and cost -----------------------------------------------------------------------


def count(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        return 0
    return int(value)


def read_events(path):
    events = []
    try:
        with path.open(encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict):
                    events.append(event)
    except OSError:
        pass
    return events


def stream_usage(directory, backend, restored=None):
    """Usage records rebuilt from stdout.jsonl, for a call that ended before usage.json.
    `restored`: what a resumed session had before this call (request.json's session.restored)."""
    events = read_events(directory / "stdout.jsonl")
    if backend == "codex":
        # A goal session reports what the call has spent so far (usage.updated), also in the turn
        # that was running when it was killed; turn.completed only has the turns that ended.
        reports = [e.get("usage") for e in events if e.get("type") == "usage.updated"]
        if reports and isinstance(reports[-1], dict):
            return [reports[-1]]
        completed = [e.get("usage") or {} for e in events if e.get("type") == "turn.completed"]
        return codex_own(completed, restored)
    results = [e for e in events if e.get("type") == "result"]
    if results:
        return [claude_totals(results[-1], restored)]
    # No final result: sum each message's latest counts (snapshots only grow).
    messages, current = {}, None
    for event in events:
        usage, kind = None, event.get("type")
        if kind == "assistant" and isinstance(event.get("message"), dict):
            current = event["message"].get("id", current)
            usage = event["message"].get("usage")
        elif kind == "stream_event" and isinstance(event.get("event"), dict):
            part = event["event"]
            if part.get("type") == "message_start" and isinstance(part.get("message"), dict):
                current = part["message"].get("id")
                usage = part["message"].get("usage")
            elif part.get("type") == "message_delta":
                usage = part.get("usage")
        if isinstance(usage, dict):
            merged = messages.setdefault(current, {})
            thinking = claude_thinking(usage)
            for key, value in usage.items():
                if not isinstance(value, dict):
                    merged[key] = max(count(merged.get(key)), count(value))
            if thinking:
                merged["thinking_tokens"] = max(count(merged.get("thinking_tokens")), thinking)
    return [{"usage": usage} for usage in messages.values()]


# The keys of a Claude Code result's modelUsage (per model) and the keys of its usage they count.
MODEL_USAGE_KEYS = (
    ("inputTokens", "input_tokens"),
    ("cacheReadInputTokens", "cache_read_input_tokens"),
    ("cacheCreationInputTokens", "cache_creation_input_tokens"),
    ("outputTokens", "output_tokens"),
)
# The running figures of each model in a Claude Code result's modelUsage: those of a resumed
# session go on from what the session had (claude_own).
MODEL_USAGE_COUNTS = (
    "inputTokens",
    "outputTokens",
    "thinkingTokens",
    "cacheReadInputTokens",
    "cacheCreationInputTokens",
    "webSearchRequests",
    "costUSD",
)
# The counts of a Codex turn.completed usage (inclusive): a resumed thread reports its total.
CODEX_COUNTS = (
    "input_tokens",
    "cached_input_tokens",
    "cache_write_input_tokens",
    "output_tokens",
    "reasoning_output_tokens",
)


def claude_own(result, restored):
    """A resumed run's result with what its session had before (`restored`, session_totals) taken
    off the running figures of its modelUsage and its total_cost_usd: what this run spent. A
    result whose cost is below the restored one did not go on from it (its session kept no
    totals): it is taken as it is."""
    cost, earlier = result.get("total_cost_usd"), restored.get("total_cost_usd")
    numbers = [value for value in (cost, earlier) if isinstance(value, (int, float))]
    if len(numbers) == 2 and cost < earlier:
        return result
    before = restored.get("modelUsage") if isinstance(restored.get("modelUsage"), dict) else {}
    own = dict(result)
    models = result.get("modelUsage")
    if isinstance(models, dict):
        own["modelUsage"] = {}
        for name, entry in models.items():
            earlier = before.get(name)
            if isinstance(entry, dict) and isinstance(earlier, dict):
                entry = {
                    key: taken_off(value, earlier.get(key)) if key in MODEL_USAGE_COUNTS else value
                    for key, value in entry.items()
                }
            own["modelUsage"][name] = entry
    own["total_cost_usd"] = taken_off(result.get("total_cost_usd"), restored.get("total_cost_usd"))
    return own


def codex_own(records, restored):
    """The usage records of a Codex exec call's turn.completed events, as the call spent them. A
    call that resumed a thread reports the thread's total: what the session had before
    (`restored`, session_totals) is taken off its last total, its one record then (an exec call
    has one turn), which keeps `restored`. Without it, the records as they are."""
    if not restored or not records:
        return records
    last = records[-1] if isinstance(records[-1], dict) else {}
    if count(last.get("input_tokens")) < count(restored.get("input_tokens")):
        return records  # a total that did not go on from the restored one
    own = {
        key: taken_off(value, restored.get(key)) if key in CODEX_COUNTS else value
        for key, value in last.items()
    }
    return [{**own, "restored": restored}]


def claude_totals(result, restored=None):
    """The usage record of a Claude Code result event, {usage, modelUsage, total_cost_usd,
    num_turns}, with the token counts of the whole session.

    A result's `usage` counts the main conversation of the turn that just ended: a session that
    ends several turns reports another `usage` in each (no running total), and nothing that its
    sub-agents, workflow agents and web searches spent. Its `modelUsage` and `total_cost_usd` are
    the process's totals over every model, the same in each result of a session. The research
    sessions of 2026-10-06 and 07 (ultracode, three results each): the last result's usage said
    67,000 output tokens, its modelUsage 1.75 million for the main model alone and 0.4 million for
    the web search model, with a cost of 122 USD in every result. So each count of `usage` is
    raised to the sum of modelUsage's where that is more (the main model's prices weigh the other
    models' tokens too); the CLI's own `usage` is kept as `reported_usage`. Without modelUsage,
    or with the same counts, the record is what the CLI reported.

    A resumed session's modelUsage and total_cost_usd go on from what its earlier runs had
    (Claude Code 2.1.289): `restored` (session_totals) is taken off them first (claude_own), so
    the record has what this run spent, and keeps `restored`."""
    if restored:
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
    thinking = sum(count(entry.get("thinkingTokens")) for entry in entries)
    if thinking > claude_thinking(reported):
        merged["output_tokens_details"] = {
            **(reported.get("output_tokens_details") or {}),
            "thinking_tokens": thinking,
        }
    record = {"usage": merged}
    record.update({key: result.get(key) for key in ("modelUsage", "total_cost_usd", "num_turns")})
    if merged != reported:
        record["reported_usage"] = reported
    if restored:
        record["restored"] = restored
    return record


def claude_thinking(usage, model_usage=None):
    """Claude's thinking tokens where the CLI reports them: usage.output_tokens_details.
    thinking_tokens (or a flattened thinking_tokens), else the sum of modelUsage[*].thinkingTokens;
    0 when neither is there. They are part of output_tokens."""
    usage = usage if isinstance(usage, dict) else {}
    details = usage.get("output_tokens_details")
    if isinstance(details, dict) and count(details.get("thinking_tokens")):
        return count(details.get("thinking_tokens"))
    if count(usage.get("thinking_tokens")):
        return count(usage.get("thinking_tokens"))
    if isinstance(model_usage, dict):
        return sum(
            count(entry.get("thinkingTokens"))
            for entry in model_usage.values()
            if isinstance(entry, dict)
        )
    return 0


def usage_of(directory):
    """Token counts of one recorded call, in one shape for both backends.

    Codex counts are inclusive (input includes cached and cache-write tokens, output includes
    reasoning); Claude reports them separately, so input is their sum here. Claude's reasoning is
    its thinking tokens where the CLI reports them (part of its output_tokens), else 0.
    token_breakdown() splits these into categories.
    """
    directory = Path(directory)
    try:
        request = read_json(directory / "request.json")
    except (OSError, ValueError):
        request = {}
    backend = request.get("backend") or (
        "claude" if isinstance(request.get("tools"), list) else "codex"
    )
    profile = request.get("model") if isinstance(request.get("model"), dict) else {}
    usage = {
        "backend": backend,
        "model": profile.get("model"),
        "input": 0,
        "cached": 0,
        "cache_write": 0,
        "output": 0,
        "reasoning": 0,
        "reported_cost_usd": None,
    }
    if (directory / "error.json").is_file():
        # A failed/interrupted request may have spent tokens the provider never reported.
        # Keep every observed token, but do not label this attempt's usage as complete merely
        # because shutdown successfully wrote a usage.json (goal sessions always do).
        usage["partial"] = True
    try:
        records = read_json(directory / "usage.json")
    except (OSError, ValueError):
        records = None
    if not isinstance(records, list) or not records:
        # The call ended before reporting its usage (killed, timed out, no final event).
        session = request.get("session") if isinstance(request.get("session"), dict) else {}
        restored = session.get("restored") if isinstance(session.get("restored"), dict) else None
        records = stream_usage(directory, backend, restored)
        usage["partial"] = True
    for record in records:
        if not isinstance(record, dict):
            continue
        if record.get("partial"):
            usage["partial"] = True
        if backend == "codex":
            usage["input"] += count(record.get("input_tokens"))
            usage["cached"] += count(record.get("cached_input_tokens"))
            usage["cache_write"] += count(record.get("cache_write_input_tokens"))
            usage["output"] += count(record.get("output_tokens"))
            usage["reasoning"] += count(record.get("reasoning_output_tokens"))
            continue
        tokens = record.get("usage") if isinstance(record.get("usage"), dict) else {}
        cached = count(tokens.get("cache_read_input_tokens"))
        written = count(tokens.get("cache_creation_input_tokens"))
        usage["input"] += count(tokens.get("input_tokens")) + cached + written
        usage["cached"] += cached
        usage["cache_write"] += written
        usage["output"] += count(tokens.get("output_tokens"))
        usage["reasoning"] += min(
            claude_thinking(tokens, record.get("modelUsage")), count(tokens.get("output_tokens"))
        )
        cost = record.get("total_cost_usd")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool) and cost >= 0:
            usage["reported_cost_usd"] = (usage["reported_cost_usd"] or 0) + cost
    return usage


def price(usage, profile):
    """USD for a usage_of() record; Claude Code's own reported cost wins when present."""
    if usage["backend"] == "claude" and usage.get("reported_cost_usd") is not None:
        return float(usage["reported_cost_usd"])

    def rate(key):
        value = profile.get(key, 0)
        return float(value) if isinstance(value, (int, float)) else 0.0

    fresh = max(usage["input"] - usage["cached"] - usage["cache_write"], 0)
    return (
        fresh * rate("price_input")
        + usage["cached"] * rate("price_cached_input")
        + usage["cache_write"] * rate("price_cache_write")
        + usage["output"] * rate("price_output")
    ) / 1e6


def cost_of(directory, profile):
    """USD cost of one recorded call, priced with that call's profile (legacy, not displayed)."""
    return price(usage_of(directory), profile)


# --- Tokens by category, and weighted tokens (the token limit's and the handover's unit) ------

TOKEN_KEYS = ("fresh_input", "cached_input", "cache_write", "output", "reasoning")
# Weights when a base model's price_input is not above 0: fresh input 1, cached input 0.1, cache
# write 1.25, output (visible and reasoning) 5.
DEFAULT_WEIGHTS = {"fresh_input": 1.0, "cached_input": 0.1, "cache_write": 1.25, "output": 5.0}


def token_breakdown(usage):
    """{"fresh_input", "cached_input", "cache_write", "output" (visible output, without
    reasoning), "reasoning", "total"} of a usage_of() record or of an older result.json's
    per-model usage ({input, cached, cache_write, output, reasoning}, inclusive counts as
    usage_of has them). A block that already has these keys (it has "fresh_input") is read as is.
    """
    usage = usage if isinstance(usage, dict) else {}
    if "fresh_input" in usage:
        values = {key: count(usage.get(key)) for key in TOKEN_KEYS}
    else:
        cached, written = count(usage.get("cached")), count(usage.get("cache_write"))
        reasoning = count(usage.get("reasoning"))
        values = {
            "fresh_input": max(count(usage.get("input")) - cached - written, 0),
            "cached_input": cached,
            "cache_write": written,
            "output": max(count(usage.get("output")) - reasoning, 0),
            "reasoning": reasoning,
        }
    values["total"] = sum(values[key] for key in TOKEN_KEYS)
    return values


def token_weights(profile):
    """What one token of each category counts, relative to one fresh input token: the base model's
    price_* settings divided by its price_input (only the ratios matter). A price_input that is
    not above 0 gives DEFAULT_WEIGHTS."""
    profile = profile if isinstance(profile, dict) else {}

    def rate(key):
        value = profile.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return 0.0
        return float(value) if math.isfinite(value) and value > 0 else 0.0

    base = rate("price_input")
    if base <= 0:
        return dict(DEFAULT_WEIGHTS)
    return {
        "fresh_input": 1.0,
        "cached_input": rate("price_cached_input") / base,
        "cache_write": rate("price_cache_write") / base,
        "output": rate("price_output") / base,
    }


def weighted_tokens(usage, profile):
    """fresh_input * w_in + cached_input * w_cached + cache_write * w_write + (output +
    reasoning) * w_out, with token_weights(profile); computed from token counts for both
    backends (Claude Code's reported cost is not used)."""
    tokens, weights = token_breakdown(usage), token_weights(profile)
    value = (
        tokens["fresh_input"] * weights["fresh_input"]
        + tokens["cached_input"] * weights["cached_input"]
        + tokens["cache_write"] * weights["cache_write"]
        + (tokens["output"] + tokens["reasoning"]) * weights["output"]
    )
    return round(value, 1)


def tokens_block(usage, profile):
    """token_breakdown(usage) with its "weighted" figure."""
    return {**token_breakdown(usage), "weighted": weighted_tokens(usage, profile)}


def add_tokens(total, block):
    """Add a tokens block into total (in place); return total."""
    for key in (*TOKEN_KEYS, "total"):
        total[key] = total.get(key, 0) + count((block or {}).get(key))
    weighted = (block or {}).get("weighted")
    if isinstance(weighted, (int, float)) and not isinstance(weighted, bool):
        total["weighted"] = round(total.get("weighted", 0) + weighted, 1)
    else:
        total.setdefault("weighted", 0)
    return total


def empty_tokens():
    return {**{key: 0 for key in TOKEN_KEYS}, "total": 0, "weighted": 0}


def profile_for(name, block, profiles):
    """The base model profile whose prices weigh a model's tokens: by model name, else the first
    profile of the same backend, else none (DEFAULT_WEIGHTS)."""
    profiles = profiles if isinstance(profiles, dict) else {}
    if name in profiles:
        return profiles[name]
    backend = (block or {}).get("backend") if isinstance(block, dict) else None
    return next(
        (p for p in profiles.values() if isinstance(p, dict) and p.get("backend") == backend), {}
    )


def usage_tokens(usage, profiles):
    """The tokens block of a whole result.json "usage" ({model: per-model usage}), weighed with
    the CURRENT weights: per model its token categories (stored ones, or split from the inclusive
    counts of older records) times that model's weights from `profiles` ({model name: base model
    profile}). A stored "weighted" figure is never reused, so that changing the price_* ratios
    between rounds changes every figure alike."""
    total = empty_tokens()
    if not isinstance(usage, dict):
        return total
    for name, block in usage.items():
        if isinstance(block, dict):
            add_tokens(total, tokens_block(block, profile_for(name, block, profiles)))
    return total


# --- Harness episodes ---------------------------------------------------------------------

# The child bootstrap. runtime.py writes it into the episode folder, so the child never needs
# to read the repository; __SETTINGS__ becomes a JSON string literal.
BOOT = r'''"""Harness bootstrap written by runtime.py: runs solve(problem, llm) for the parent."""

import importlib.util
import json
import os
import sys
import threading
import traceback

SETTINGS = json.loads(__SETTINGS__)


class Connection:
    """JSON lines to the parent; replies come back in any order, so each call waits on its id."""

    def __init__(self):
        # Private copies of the pipes; the harness and its subprocesses print to stderr
        # (harness.log) and read an empty stdin, so nothing they do can corrupt the protocol.
        self.reader = os.fdopen(os.dup(0), "r", encoding="utf-8")
        self.writer = os.fdopen(os.dup(1), "w", encoding="utf-8")
        empty = os.open(os.devnull, os.O_RDONLY)
        os.dup2(empty, 0)
        os.close(empty)
        os.dup2(2, 1)
        sys.stdin = open(os.devnull, encoding="utf-8")
        sys.stderr.reconfigure(encoding="utf-8", errors="backslashreplace", line_buffering=True)
        sys.stdout = sys.stderr
        self.lock = threading.Lock()
        self.pending = {}
        self.last = 0
        self.closed = False
        threading.Thread(target=self.receive, daemon=True).start()

    def send(self, message):
        with self.lock:
            self.writer.write(json.dumps(message) + "\n")
            self.writer.flush()

    def receive(self):
        try:
            for line in self.reader:
                reply = json.loads(line)
                with self.lock:
                    slot = self.pending.pop(reply.get("id"), None)
                if slot is not None:
                    slot.append(reply)
                    slot[0].set()
        except (OSError, ValueError, AttributeError):
            pass
        with self.lock:
            self.closed = True
            slots, self.pending = list(self.pending.values()), {}
        for slot in slots:
            slot.append({"error": "The controller closed the connection", "kind": "infrastructure"})
            slot[0].set()

    def call(self, prompt, model, goal, codex=None):
        if not isinstance(prompt, str) or not prompt.strip():
            raise ValueError("llm expects a nonempty string prompt")
        if model is not None and not isinstance(model, str):
            raise ValueError("llm model must be a string or None")
        if not isinstance(goal, bool):
            raise ValueError("llm goal must be True or False")
        if codex is not None and not isinstance(codex, dict):
            raise ValueError("llm codex must be a dict of named Codex options, or None")
        if codex:
            try:
                json.dumps(codex)
            except (TypeError, ValueError) as error:
                raise ValueError(f"llm codex must hold JSON values only: {error}") from None
        slot = [threading.Event()]
        with self.lock:
            if self.closed:
                raise RuntimeError("The controller closed the connection")
            self.last += 1
            self.pending[self.last] = slot
            request = {"type": "call", "id": self.last, "prompt": prompt}
            request.update(model=model, goal=goal)
            if codex:  # only then: the message of a call without options is as it always was
                request["codex"] = codex
            self.writer.write(json.dumps(request) + "\n")
            self.writer.flush()
        slot[0].wait()
        reply = slot[1]
        if "error" not in reply:
            return reply["text"]
        if reply.get("kind") == "invalid":
            raise ValueError(reply["error"])
        raise RuntimeError(reply["error"])

    def budget(self):
        slot = [threading.Event()]
        with self.lock:
            if self.closed:
                raise RuntimeError("The controller closed the connection")
            self.last += 1
            self.pending[self.last] = slot
            self.writer.write(json.dumps({"type": "budget", "id": self.last}) + "\n")
            self.writer.flush()
        slot[0].wait()
        reply = slot[1]
        if "error" in reply:
            raise RuntimeError(reply["error"])
        return json.loads(reply["text"])


def main():
    connection = Connection()
    connection.send({"type": "ready", "pid": os.getpid()})

    def llm(prompt, model=None, goal=False, codex=None):
        return connection.call(prompt, model, goal, codex)

    llm.models = list(SETTINGS["models"])
    # What each base model offers llm(..., codex=...): {model: {option: values, {min, max} or
    # "text"}}; the controller checks every call's options against it.
    llm.options = {name: dict(offer) for name, offer in (SETTINGS.get("options") or {}).items()}
    llm.budget = connection.budget
    try:
        with open("problem.md", encoding="utf-8", newline="") as stream:
            problem = stream.read()
        source = os.path.abspath(sys.argv[1])
        sys.path.insert(0, os.path.dirname(source))
        spec = importlib.util.spec_from_file_location("harness", source)
        harness = importlib.util.module_from_spec(spec)
        sys.modules["harness"] = harness
        spec.loader.exec_module(harness)
        proof = harness.solve(problem, llm)
        if not isinstance(proof, str) or not proof.strip():
            raise ValueError("Harness returned an empty or non-string proof")
        done = {"type": "done", "status": "ok", "proof": proof}
    except BaseException as error:  # noqa: BLE001 -- generated code can raise SystemExit too.
        traceback.print_exc()
        done = {"type": "done", "status": "candidate_error"}
        done["error"] = f"{type(error).__name__}: {error}"
    connection.send(done)
    sys.stderr.flush()
    # The result is sent; threads the harness left running must not keep the process alive.
    os._exit(0)


main()
'''


def copy_files(source, target, limit=None, single_links=False):
    """Copy regular files of at most limit bytes (default COPY_LIMIT: runner.copy_limit_mb);
    return the skipped ones (links, special files, larger or unreadable files; with single_links
    also files with more than one hard link). Only a failure to write the copy raises."""
    limit = COPY_LIMIT if limit is None else limit
    skipped = []
    for folder, folders, files in os.walk(source):
        here = Path(folder)
        relative = here.relative_to(source)
        (target / relative).mkdir(parents=True, exist_ok=True)
        for name in list(folders):
            try:
                link = (here / name).is_symlink()
            except OSError:
                link = True  # cannot be looked at: left out like a link
            if link:
                folders.remove(name)
                skipped.append((relative / name).as_posix())
        for name in files:
            try:
                info = (here / name).lstat()
                if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
                    raise OSError("not copied")
                if single_links and info.st_nlink > 1:
                    raise OSError("a hard link: not copied")
                stream = (here / name).open("rb")
            except OSError:
                skipped.append((relative / name).as_posix())
                continue
            with stream, (target / relative / name).open("wb") as copy:
                shutil.copyfileobj(stream, copy)
    return skipped


def size_words(size):
    """A file's size in MB: "37 MB", "0.3 MB" (one decimal below 10 MB)."""
    megabytes = size / 1024 / 1024
    return f"{megabytes:.1f} MB" if megabytes < 10 else f"{megabytes:.0f} MB"


def skipped_words(work, names):
    """The work files copy_files left out, each with its size or why: "big.npz (37 MB), link (a
    link)", read before the folder is deleted."""
    words = []
    for name in names:
        try:
            info = (Path(work) / name).lstat()
        except OSError:
            words.append(f"{name} (unreadable)")
            continue
        if stat.S_ISLNK(info.st_mode):
            words.append(f"{name} (a link)")
        elif not stat.S_ISREG(info.st_mode):
            words.append(f"{name} (a special file)" if not stat.S_ISDIR(info.st_mode)
                         else f"{name} (a folder)")
        elif info.st_size <= COPY_LIMIT and info.st_nlink > 1:
            words.append(f"{name} (a hard link)")
        else:
            words.append(f"{name} ({size_words(info.st_size)})")
    return ", ".join(words)


def harness_command(python, boot, harness, work, sandbox, temp=None):
    """The command of a harness episode: the interpreter runs boot.py on the bundle's harness.py,
    under `codex sandbox` with the profile mh_harness when `sandbox` (it reads the bundle and
    boot.py, reads and writes its working folder and its temp folder `temp`, and has no network;
    the machine's temp folders are denied: TMP_DENIED)."""
    command = [python, "-I", "-B", "-X", "utf8", str(boot), str(harness)]
    if not sandbox:
        return command
    codex = shutil.which("codex")
    access = Access(read=(Path(harness).parent, boot), write=(work,), temp=temp)
    profile = profile_arguments("mh_harness", profile_entries(access, executable=codex))
    return [codex, "sandbox", "-P", "mh_harness", "-C", str(work), *profile, "--", *command]


def child_environment():
    """The harness child gets no API keys or tokens from the controller's environment (its
    TMPDIR, the episode's temp folder, and its tags are added by Episode.launch)."""
    names = {
        "PATH",
        "HOME",
        "USER",
        "LOGNAME",
        "SHELL",
        "LANG",
        "LC_ALL",
        "LC_CTYPE",
        "TZ",
        "CODEX_HOME",
        "SYSTEMROOT",
        "WINDIR",
        "COMSPEC",
        "PATHEXT",
        "TEMP",
        "TMP",
        "USERPROFILE",
    }
    environment = {key: value for key, value in os.environ.items() if key.upper() in names}
    return {**environment, "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}


# --- Saving and resuming an episode ---------------------------------------------------------

# <solver-NNN>/state.json is what a paused (or killed) episode leaves for its resume. It is written
# (atomically) when the episode starts, whenever a call starts or ends, every STATE_EVERY seconds
# while it runs, and when it pauses or ends:
#   {"version": 1,
#    "status": "running" | "paused" | "done" | "limit",
#    "work": the sandbox work folder (absolute; kept while the episode is unfinished),
#    "launched_at": epoch seconds of its first launch,
#    "active_seconds": its active time so far (what problem_timeout_seconds counts),
#    "tokens_weighted": weighted tokens of all its calls so far (what problem_token_limit counts),
#    "paused_seconds", "waits": its waits for failed calls (result.json has them too),
#    "calls": [the journal: one entry per call folder, in call order],
#    "budgets": [the llm.budget() answers, in the order asked: replayed in order on a resume],
#    "warnings": the episode's warnings so far (they survive a pause: result.json gets them all),
#    "resumed": [{"kind", "detail", "at"} of each pause it was resumed after] (a note, not a
#               warning; result.json has it too),
#    "pause": {"kind", "detail", "at"}     (only while "paused")}
# A journal entry: {"number", "dir" ("call-003"), "model" (the llm() model name), "goal" (a goal
#   session), "prompt_sha256" (of the harness's own prompt), "state", "thread_id" (the session the
#   call works in: a goal session's Codex thread, a plain call's Codex thread or Claude Code
#   session; null until it is known), "usage" (token categories spent so far), "resumed_from" (the
#   call folder it continues), "lost" (true: the session it was to resume was gone, or its context
#   window was full), "full" (true: the latter), "codex" (only a call with options of its own:
#   llm(..., codex={...}), as normal_options keeps them)}. (Entries of older records may also have
#   an "effort", which nothing reads: a call sets its effort only through its "codex" options; and
#   older plain calls have no thread_id: their sessions were not kept.)
# Its state: "running" (started, not ended: a call that a pause or a crash stopped stays so),
# "done" (its answer is in its response.txt), "failed" (a permanent failure) or "replaced" (a
# later call continues it: a retry after a transient failure, or a call recorded before a pause).
#
# A resumed episode (run_harness(..., resume=True)) restarts the harness, whose solve() runs again
# from the top. Each llm() call is matched to the journal by (model, goal, prompt hash, and its
# options when it has some: call_key), each entry used once: a "done" entry answers at once from
# its response.txt (no new call, no new cost); a "running" one is continued in a new call folder
# (a goal session resumes its thread, a plain call resumes its session: Episode.plain_session);
# anything else is an ordinary new call.
#
# What a call type needs from its episode (Episode.call passes the journal entry along):
#  * entry["thread_id"] and entry["resumed_from"] tell a call what to continue;
#  * Episode.set_thread(number, thread_id) saves its resumable state (a goal's thread, a plain
#    call's session) at once;
#  * Episode.add_usage(number, usage) reports the tokens it has spent so far, as they are spent
#    (the token limit is checked on every report);
#  * cancel_event (the episode's stop) is set when a limit is reached or the episode ends: stop as
#    a cancelled exec call does (pause the goal, interrupt the turn, kill the process group) and
#    raise InfrastructureError("Evaluation cancelled"). A limit is detected by the episode, never
#    by a call: the token limit in Episode.add_usage (it sets the stop at once), the time limit
#    in Episode.limit_ending (looked at every 0.2 s by the loop, which then ends the episode with
#    status "limit"), so a call only has to honour cancel_event;
#  * INTERRUPT.is_set(), looked at least every 0.5 s: the run is pausing; stop the same way but
#    raise Interruption (INTERRUPT.check() does), so that the call stays "running" in the journal;
#  * a call that cannot go on for a reason outside the evaluation's control raises
#    Interruption("usage_limit" | "outage", words) (interruption() also tells the rest of the
#    process). A failure that may pass raises InfrastructureError: Episode.call retries it within
#    the transient window, in a new call folder, with the same thread or session to resume;
#  * a plain call that was to resume a session the CLI no longer has raises SessionMissing: the
#    next attempt starts a new session at once, in a new call folder (CallTexts).
STATE_FILE = "state.json"
STATE_EVERY = 60  # seconds between two saves of state.json while an episode runs
UNFINISHED = ("running", "paused")  # the state.json statuses of an episode that did not end


def work_folder(state, sandbox_root):
    """The work folder that a saved state names, if it still is where an episode keeps it
    (<sandbox_root>/<episode>/work), else None. A state.json is only trusted this far."""
    try:
        work = Path(state["work"]).resolve()
    except (KeyError, TypeError, OSError, ValueError):
        return None
    inside = work.name == "work" and work.parent.parent == Path(sandbox_root).resolve()
    return work if inside and work.is_dir() else None


@dataclass
class Request:
    """One llm() call of the harness, from its message to its reply."""

    id: int
    name: str  # the base model's name (llm(model=...); its "model" setting)
    profile: dict  # the settings this call runs with: its model's, its own options laid over them
    prompt: str
    goal: bool = False  # a goal session
    recorded: dict | None = None  # the journal entry of this call from before a pause, if any
    codex: dict | None = None  # its own options (llm(..., codex=...), normal_options); None: none


@dataclass(frozen=True)
class CallTexts:
    """What a plain llm() call (goal=False) is sent when it does not start from nothing, from the
    workflow file (the run_harness step's continue_prompt and lost_prompt): `continuing` when it
    resumes the session of an attempt before it (after a pause, a usage limit, an outage, a crash,
    or a failure that passes), `lost` when that session is gone and a new one takes its place.
    "{prompt}" in either is replaced by the harness's prompt (which is not searched again); None
    sends the harness's prompt itself."""

    continuing: str | None = None
    lost: str | None = None

    def resumed(self, prompt):
        return self.continuing.replace("{prompt}", prompt) if self.continuing else prompt

    def replaced(self, prompt):
        return self.lost.replace("{prompt}", prompt) if self.lost else prompt


@dataclass
class Retry:
    """What one llm() request has been through so far, across its attempts (Episode.call)."""

    first: int  # the number of its first attempt: the loop knows the request by it
    attempts: int = 1
    failures: int = 0  # the transient failures so far
    waited: float = 0.0  # seconds waited between attempts: the transient window bounds them
    key: int | None = None  # its entry in WAITS, once it has had to wait
    outcome: str = "failed"  # how it ended, for the waiting log
    reply: tuple | None = None  # (first, number, attempts, text, error): what the loop is told


def parallel_calls(limits):
    """How many llm() calls of one episode may be in flight at once: limits.max_parallel_calls;
    2 when the limits have none (SPEC 2.4); None, no cap, for 0 (or less)."""
    value = limits.get("max_parallel_calls", 2)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        value = 2
    return int(value) if value >= 1 else None


def prompt_hash(prompt):
    """The prompt as the journal records it: a resumed harness's call is matched by this hash."""
    return hashlib.sha256(prompt.encode("utf-8")).hexdigest()


def call_key(entry):
    """What makes two calls the same call when a resumed harness repeats them: the model, whether
    it is a goal session, the exact prompt, and the call's own Codex options when it has some (as
    canonical JSON: another option is another call). A call without options keeps the key it
    always had, and an older entry's "effort" is not part of it."""
    key = (entry["model"], bool(entry["goal"]), entry["prompt_sha256"])
    options = entry.get("codex")
    if options:
        key += (json.dumps(options, sort_keys=True, separators=(",", ":")),)
    return key


# llm.budget() answers journaled in state.json, at most (a harness that polls it in a loop would
# make state.json grow without end; past this its answers are live: Episode.budget).
BUDGET_JOURNAL_MAX = 1000

# Carried folders (run_harness `carry`): one lock per kept folder, so that two episodes never
# write the same one at once, and the checks that keep a carried folder inside the working folder.
CARRY_LOCKS = {}
CARRY_GUARD = threading.Lock()


def carry_lock(keeper):
    """The lock of one kept folder: every episode that carries it in or out holds it."""
    with CARRY_GUARD:
        return CARRY_LOCKS.setdefault(str(keeper), threading.Lock())


def carry_name_ok(name):
    """A carried folder's name: one plain folder name inside the working folder (the check of
    run_harness `carry` in workflow.py warns about the same names)."""
    return (isinstance(name, str) and bool(name) and name not in (".", "..")
            and "/" not in name and "\\" not in name and not name.startswith(".")
            and name != "problem.md")


def carry_history(keeper):
    """The earlier versions of a kept folder: <keeper>.history/NNN/, oldest first."""
    history = keeper.with_name(keeper.name + ".history")
    if not history.is_dir():
        return []
    return sorted((entry for entry in history.iterdir()
                   if entry.name.isdecimal() and entry.name.isascii() and entry.is_dir()
                   and not entry.is_symlink()), key=lambda entry: int(entry.name))


def holds_file(folder):
    """Whether a folder holds a regular file anywhere below it (links are not followed)."""
    for here, _, files in os.walk(folder):
        for name in files:
            try:
                if stat.S_ISREG(os.lstat(os.path.join(here, name)).st_mode):
                    return True
            except OSError:
                continue
    return False


class Episode:
    """One harness run on one problem: a sandboxed child process, and the model calls it asks
    for, which this process makes, counts, limits and kills. Its base models are `models` (model
    entries, the default first; llm(model=...) names one by its "model"), and a goal call gets the
    step's goal session texts (`goal_texts`, a goal.GoalTexts).

    It ends in one of five ways (run() returns the record): the harness returns ("ok" or
    "candidate_error"), a call fails for good ("infrastructure_error"), the problem's time or token
    limit is reached ("limit": stopped, no output), or the run is interrupted (INTERRUPT):
    "paused", with everything saved in state.json for a later Episode with resume=True. A
    codex-cli-v1 episode (cli_episode.CliEpisode) may also end "discarded": it failed for a reason
    that is not the harness's (its measurement cannot be certified, the evaluator's telemetry or
    the provider failed), and the evaluation leaves it out of every average."""

    def __init__(self, source, problem, models, limits, directory, **options):
        self.source = Path(source).resolve()
        self.problem = problem
        if not models:
            raise ValueError("run_harness needs one or more base models")
        self.warnings = []
        self.directory = Path(directory).resolve()
        # llm(model=...) reaches a base model by its "model"; when two have the same, the first
        # one wins (SPEC 7.2 row 63: a warning in result.json, which the step passes on to the
        # flow's warnings, not a refusal).
        self.models = {}
        for model in models:
            if not isinstance(model.get("model"), str) or not model["model"].strip():
                raise ValueError(
                    f"Choose models.{model.get('name') or '<name>'}.model: a base model needs the "
                    "name that llm(model=...) reaches it by"
                )
            if model["model"] in self.models:
                self.warnings.append(
                    f"Two base models of this step are both {model['model']!r}: "
                    "llm(model=...) reaches the first one"
                )
            else:  # (a call's own settings come from its options alone: with_call_options)
                self.models[model["model"]] = {
                    key: value for key, value in model.items() if key != CALL_SETTINGS
                }
        self.names = list(self.models)
        # There is no limit on the number of llm() calls (the harness decides how many it needs).
        self.limits = dict(limits)
        self.timeout = limits.get("problem_timeout_seconds", 0)
        self.token_limit = limits.get("problem_token_limit", 0)
        self.parallel = parallel_calls(limits)  # None: no cap
        self.sandbox_root = Path(options["sandbox_root"]).resolve()
        self.sandbox = options.get("sandbox", True) and sandbox_available()
        self.cancel_event = options.get("cancel_event")
        self.resume = options.get("resume", False)
        self.goal_texts = options.get("goal_texts")
        self.call_texts = options.get("call_texts") or CallTexts()
        self.deny_read = [*options.get("deny_read", ()), ROOT, self.sandbox_root]
        # Folders carried from run to run of one problem (run_harness `carry`): name in the working
        # folder -> the folder that keeps it between runs. A new episode starts with a copy (an
        # empty folder the first time); a run that ends scored (ok, limit, candidate_error) puts
        # its version back, every version before it kept in <folder>.history/NNN/.
        self.carry_folders = {str(name): Path(path) for name, path in
                              (options.get("carry") or {}).items()}
        if options.get("sandbox", True) and not self.sandbox:
            self.warnings.append(
                "No OS sandbox: codex is not on PATH or this is Windows; the harness ran "
                "unsandboxed"
            )
        elif not options.get("sandbox", True):
            self.warnings.append("OS sandbox disabled (runner.sandbox: false)")
        self.events = queue.Queue()
        self.outbox = queue.Queue()
        self.stop = threading.Event()
        self.process = self.episode = self.work = None
        # A codex-cli-v1 episode's harness-only folder beside the work folder (cli_episode.CliEpisode:
        # its problem, its output, its checkpoint), which the records keep as io/; None: none.
        self.io = None
        self.threads = []
        self.waiting = deque()  # Requests that wait for a free slot
        self.running = {}  # first attempt's number -> (child id, thread), until its reply
        self.failure = None
        self.failed_at = None
        self.ready = False
        self.outcome = None
        self.done_at = None
        self.broken = None
        self.launched_at = None  # monotonic time of this run's launch
        self.child_pid = None  # the harness interpreter, from its ready message
        self.next_check = 0.0
        self.gone_at = None
        self.crashed = False
        self.tracker = None  # the memory sampler's view of this episode's processes
        # Time spent waiting to try a failed call again (some call waits): it is not part of the
        # episode's active time, which the time limit counts. waits: [{from, to, reason, calls}].
        # (The records call this time "paused_seconds"; it is not the pause of the whole run.)
        self.wait_lock = threading.Lock()
        self.waiters = 0
        self.wait_since = None
        self.waited = 0.0
        self.waits = []
        # The journal of the calls (state.json "calls"), the token meter and state.json itself,
        # all guarded by state_lock (call threads and the loop use them).
        self.state_lock = threading.RLock()
        self.journal = {}  # call number -> entry, in call order
        self.last_number = 0
        self.spent = {}  # call number -> its weighted tokens so far
        self.limit_hit = None  # {"limit", "limit_value", "used"} once a limit stopped the episode
        self.save_due = 0.0
        self.save_failed = False
        # What an earlier run of this episode left (resume): its first launch, active time and
        # waits, and its calls that this run's harness has not repeated yet.
        self.first_launch = None
        self.carried = 0.0
        self.waited_before = 0.0
        self.recorded = []
        self.differs = False
        self.resumed = []  # the pauses it was resumed after: {kind, detail, at} each
        # llm.budget() answers, in the order the harness asked (state.json "budgets"): a resumed
        # harness gets the recorded ones again, in the same order, so that what it does next is
        # what it did before; asked beyond them, it gets the live figures.
        self.budgets = []
        self.budgets_asked = 0
        self.temp = None  # the episode's temp folder: TMPDIR of the harness and its Codex calls
        self.harness_tag = None  # MH_CALL of the harness's launch

    def run(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        interrupted, ending = None, None
        if self.cancel_event is not None and self.cancel_event.is_set():
            return self.record(("infrastructure_error", "Evaluation cancelled"), started)
        try:
            if self.resume:
                self.restore()
                # A pause can leave an episode at its limit (the last reports came while it was
                # stopping): it ends as the limit says, without starting the harness again.
                ending = self.limit_ending()
            if ending is None:
                self.prepare()
                self.launch()
                ending = self.loop()
        except KeyboardInterrupt as error:
            # Stop pressed again while the run pauses: no more waiting, but a paused episode is
            # kept (it can be resumed), as an "Interrupted" one could not be.
            interrupted = error
            ending = ("infrastructure_error", "Interrupted")
            if INTERRUPT.is_set():
                ending = ("paused", "")
        except (OSError, ValueError) as error:
            ending = ("infrastructure_error", f"{type(error).__name__}: {error}")
        finally:
            self.shutdown()
        if ending is None or (
            ending[0] == "limit" and (self.failure or (not self.ready and not self.resume))
        ):
            # A failed call or a harness that never started leaves the episode unscored, even
            # when the limit was reached afterwards (a resumed harness did start, before).
            ending = self.ending()
        result = self.record(ending, started)
        if interrupted is not None:
            raise interrupted
        return result

    # --- State: the journal, the token meter, state.json ---

    def active_seconds(self):
        """The episode's active time: what its earlier runs spent plus this run's time, without
        the waits for failed calls. The time limit counts it."""
        if self.launched_at is None:
            return self.carried
        return self.carried + time.monotonic() - self.launched_at - self.waited_seconds()

    def save_state(self, status="running", pause=None):
        """Write state.json (see STATE_FILE). A failed write is a warning, not a failure."""
        with self.state_lock:
            if self.work is None:
                return
            with self.wait_lock:
                waits = [{**wait, "calls": list(wait["calls"])} for wait in self.waits]
            state = {
                "version": 1,
                "status": status,
                "work": str(self.work),
                "launched_at": self.first_launch,
                "active_seconds": round(self.active_seconds(), 3),
                "tokens_weighted": round(sum(self.spent.values()), 1),
                "paused_seconds": round(self.waited_before + self.waited_seconds(), 3),
                "waits": waits,
                "calls": list(self.journal.values()),
                "budgets": list(self.budgets),
                "warnings": list(self.warnings),
                "resumed": list(self.resumed),
            }
            if pause is not None:
                state["pause"] = pause
            state.update(self.state_extras())
            try:
                write_json(self.directory / STATE_FILE, state)
            except OSError as error:
                if not self.save_failed:
                    self.save_failed = True
                    self.warnings.append(f"state.json could not be written ({error})")

    def restore(self):
        """Resume: take over what an earlier run of this episode saved in state.json: its work
        folder, the journal of its calls, the active time and the tokens it spent. ValueError
        when there is nothing to go on from."""
        try:
            state = read_json(self.directory / STATE_FILE)
            if state["status"] not in UNFINISHED:
                raise ValueError(f"it has ended ({state['status']})")
            work = work_folder(state, self.sandbox_root)
            if work is None:
                raise ValueError("its work folder is gone")
            journal = {entry["number"]: entry for entry in state["calls"]}
            self.carried = float(state["active_seconds"])
            self.first_launch = state["launched_at"]
            self.waited_before = float(state.get("paused_seconds", 0))
            self.waits = list(state.get("waits", []))
            self.budgets = [entry for entry in state.get("budgets") or []
                            if isinstance(entry, dict)]
            for entry in journal.values():
                self.recount(entry)
        except (OSError, ValueError, KeyError, TypeError) as error:
            raise ValueError(f"Cannot resume {self.directory.name}: {error}") from error
        self.work, self.episode, self.journal = work, work.parent, journal
        # A CLI that the earlier run left running (it was killed during the call) is stopped now,
        # whether the harness asks for its call again or not.
        calls = sorted(p for p in self.directory.glob("call-*") if p.name[5:].isdigit())
        stop_leftovers(calls, self.directory)
        folders = [int(p.name[5:]) for p in calls]
        self.last_number = max([*journal, *folders], default=0)
        self.recorded = [e for e in journal.values() if e["state"] in ("running", "done")]
        used = round(sum(self.spent.values()), 1)
        if self.token_limit and used >= self.token_limit:  # limit_ending() ends the episode
            self.limit_hit = {"limit": "tokens", "limit_value": self.token_limit, "used": used}
        # The warnings of its earlier runs (a call's retry note among them) are its own still.
        earlier = [str(text) for text in state.get("warnings") or []]
        self.warnings = list(dict.fromkeys([*earlier, *self.warnings]))
        self.resumed = [entry for entry in state.get("resumed") or [] if isinstance(entry, dict)]
        pause = state.get("pause")
        if isinstance(pause, dict) and pause:
            # A recorded pause: a note (result.json "resumed"), not a warning.
            self.resumed.append({key: pause.get(key) for key in ("kind", "detail", "at")})
        else:
            self.warnings.append(
                "Resumed (it did not end properly): the harness was started again; finished "
                "calls were reused, goal sessions went on in their threads, and a plain call that "
                "was running went on in its session"
            )

    def state_extras(self):
        """What an episode type adds to state.json (cli_episode.CliEpisode: its cap's grace)."""
        return {}

    def recount(self, entry):
        """Resume: what a call of the earlier run has spent. The journal says, but it is saved only
        every STATE_EVERY seconds, so a call that was still running (the process was killed) is
        also counted from its own folder, where a goal session writes every report of its tokens
        at once."""
        usage = entry["usage"]
        if entry["state"] == "running":
            found = token_breakdown(usage_of(self.directory / entry["dir"]))
            usage = {key: max(count(usage.get(key)), found[key]) for key in TOKEN_KEYS}
            entry["usage"] = usage
        self.spent[entry["number"]] = weighted_tokens(usage, self.models[entry["model"]])

    def begin_call(self, request, again=None):
        """Open the journal entry of a call that starts now, in the next call-NNN folder, and
        save it. `again` is the entry it continues (a retry after a transient failure, or a call
        recorded before a pause): a goal session resumes the thread saved there."""
        with self.state_lock:
            self.last_number += 1
            number = self.last_number
            entry = {
                "number": number,
                "dir": f"call-{number:03d}",
                "model": request.name,
                "goal": request.goal,
                "prompt_sha256": prompt_hash(request.prompt),
                "state": "running",
                "thread_id": again["thread_id"] if again else None,
                "usage": {},
            }
            if request.codex:  # only a call with options of its own (call_key)
                entry["codex"] = request.codex
            if again is not None:
                entry["resumed_from"] = again["dir"]
                if again["state"] == "running":
                    again["state"] = "replaced"
            self.journal[number] = entry
            self.save_state()
            return entry

    def end_call(self, entry, state=None):
        """A call attempt is over: what it spent counts (its folder says), and the journal entry
        takes `state` ("done", "failed"); None leaves it "running" (a pause stopped the call: the
        resume goes on with it)."""
        self.add_usage(entry["number"], usage_of(self.directory / entry["dir"]))
        with self.state_lock:
            if state is not None:
                entry["state"] = state
            self.save_state()

    def set_thread(self, number, thread_id):
        """Hook for goal sessions: register the resumable state of call `number` (the id of the
        Codex thread it works in). It is saved at once, so that a pause or a crash after this can
        go on with the same thread."""
        with self.state_lock:
            self.journal[number]["thread_id"] = thread_id
            self.save_state()

    def add_usage(self, number, usage):
        """Hook for calls: report the tokens call `number` has spent so far, as they are spent. A
        usage_of() record or a tokens block (token_breakdown); of this call only (a goal session
        that resumes a thread reports what it spent itself, not the thread's lifetime total); and
        cumulative, so a lower figure than an earlier one is ignored per category. When the
        weighted tokens of all the episode's calls reach problem_token_limit the episode stops at
        once: every call's cancel_event is set and the loop ends the episode with status
        "limit". Thread-safe."""
        tokens = token_breakdown(usage)
        with self.state_lock:
            entry = self.journal[number]
            entry["usage"] = {
                key: max(count(entry["usage"].get(key)), tokens[key]) for key in TOKEN_KEYS
            }
            self.spent[number] = weighted_tokens(entry["usage"], self.models[entry["model"]])
            total = round(sum(self.spent.values()), 1)
            if (
                self.token_limit
                and total >= self.token_limit
                and self.limit_hit is None
                and self.outcome is None
            ):
                self.reach_cap(total)

    def reach_cap(self, total):
        """The weighted tokens reached problem_token_limit (add_usage, under state_lock): the episode
        stops at once (cli_episode.CliEpisode may grant a grace instead)."""
        self.limit_hit = {"limit": "tokens", "limit_value": self.token_limit, "used": total}
        self.stop.set()

    # --- Starting ---

    def prepare(self):
        self.sandbox_root.mkdir(parents=True, exist_ok=True)
        fresh = self.episode is None
        if self.episode is None:  # a resumed episode keeps its folder (see restore)
            self.episode = Path(
                tempfile.mkdtemp(prefix=f"{self.directory.name}-", dir=self.sandbox_root)
            ).resolve()
        bundle = self.episode / "bundle"
        shutil.rmtree(bundle, ignore_errors=True)  # a resume starts from a fresh copy
        shutil.copytree(
            self.source.parent,
            bundle,
            ignore=shutil.ignore_patterns(".work", "__pycache__"),
            symlinks=True,
        )
        self.work = self.episode / "work"
        self.work.mkdir(exist_ok=True)
        if fresh:
            self.carry_in()
        # The temp folder of the harness and its Codex calls (their TMPDIR; the machine's temp
        # folders are denied to them), next to the working folder: it goes with the episode.
        self.temp = self.episode / "tmp"
        self.temp.mkdir(exist_ok=True)
        self.write_problem()
        # llm.models, and llm.options: what each base model offers llm(..., codex=...)
        offers = {name: offered_options(model) for name, model in self.models.items()}
        settings = json.dumps({"models": self.names, "options": offers})
        boot = self.episode / "boot.py"
        boot.write_text(BOOT.replace("__SETTINGS__", repr(settings)), encoding="utf-8")
        self.save_state()

    def write_problem(self):
        """problem.md, which a legacy harness reads in its working folder (cli_episode.CliEpisode
        writes it in its harness-only folder instead)."""
        (self.work / "problem.md").write_text(self.problem, encoding="utf-8", newline="")

    def launch(self):
        boot, harness = self.episode / "boot.py", self.episode / "bundle" / self.source.name
        python = os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable)
        command = harness_command(python, boot, harness, self.work, self.sandbox, self.temp)
        self.harness_tag = new_tag()
        write_json(
            self.directory / "launch.json",
            {
                "command": command,
                "cwd": str(self.work),
                "episode": str(self.episode),
                "sandbox": "codex" if self.sandbox else "none",
                # The base models ("students" is the key the web UI reads), each with what it
                # offers llm(..., codex=...) (llm.options).
                "students": [
                    {**{key: model.get(key) for key in ("model", "backend", "effort")},
                     "call_options": offered_options(model)}
                    for model in self.models.values()
                ],
                "limits": {
                    "problem_timeout_seconds": self.timeout,
                    "problem_token_limit": self.token_limit,
                    "max_parallel_calls": self.parallel or 0,
                },
                "tag": self.harness_tag,
            },
        )
        self.launched_at = time.monotonic()
        self.save_due = self.launched_at + STATE_EVERY
        self.first_launch = self.first_launch or time.time()
        self.process = subprocess.Popen(
            command,
            cwd=self.work,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=os.name != "nt",
            env={
                **child_environment(),
                "TMPDIR": str(self.temp),
                **process_tags(episode=self.directory, call=self.harness_tag),
            },
        )
        try:
            # The harness program: the codex sandbox wrapper, or the interpreter itself.
            role = "sandbox" if self.sandbox else "harness"
            self.tracker = resources.track(
                self.directory, self.episode.name, [(self.process.pid, role)]
            )
        except Exception as error:  # noqa: BLE001 -- the sampler must never fail an episode.
            self.tracker = None
            self.warnings.append(f"Memory (RAM) not sampled: {type(error).__name__}: {error}")
        log = (self.directory / "harness.log").open("ab" if self.resume else "wb")
        if self.resume:
            log.write(b"--- the harness was started again after a pause ---\n")
        # Each pipe belongs to one thread, which closes it when done.
        for target, arguments in (
            (self.read_child, ()),
            (self.write_child, ()),
            (self.copy_log, (log,)),
        ):
            thread = threading.Thread(target=target, args=arguments, daemon=True)
            thread.start()
            self.threads.append(thread)

    def read_child(self):
        with self.process.stdout as stream:
            for line in stream:
                self.events.put(("line", line))
        self.events.put(("eof", None))

    def write_child(self):
        with self.process.stdin as stream:
            while (message := self.outbox.get()) is not None:
                try:
                    stream.write((json.dumps(message) + "\n").encode("utf-8"))
                    stream.flush()
                except OSError:
                    return  # The child is gone.

    def copy_log(self, log):
        # A pipe, not an inherited file: the sandbox may refuse writes to files it cannot open.
        with log, self.process.stderr as stream:
            for chunk in iter(lambda: stream.read1(65536), b""):
                log.write(chunk)
                log.flush()

    # --- Serving the harness ---

    def limit_ending(self):
        """The ending that a reached limit gives (the time limit is checked here, the token limit
        by add_usage), or None. While the harness's result is in, nothing changes it."""
        if self.outcome is not None:
            return None
        if self.limit_hit is None and self.timeout:
            used = self.active_seconds()
            if used >= self.timeout:
                self.limit_hit = {
                    "limit": "time",
                    "limit_value": self.timeout,
                    "used": round(used, 1),
                }
        if self.limit_hit is None:
            return None
        words = "time" if self.limit_hit["limit"] == "time" else "token"
        # A limit is a scored result, also while a call is retrying: the time a call waits is not
        # counted, so the limit is reached only by work, and a fresh attempt must not get a fresh
        # budget (run() leaves the episode unscored only when a call failed for good).
        return "limit", f"Whole-problem {words} limit exceeded"

    def loop(self):
        """Serve the child until it exits; return an ending that overrides its own result."""
        while True:
            now = time.monotonic()
            stopped = self.limit_ending()
            if stopped:
                return stopped
            if INTERRUPT.is_set() and self.outcome is None:
                return "paused", (INTERRUPT.reason() or {}).get("detail", "")
            if self.cancel_event is not None and self.cancel_event.is_set():
                return "infrastructure_error", "Evaluation cancelled"
            if self.failure and now - self.failed_at > FAILURE_GRACE:
                return None
            if not self.ready and now - self.launched_at > START_GRACE:
                return None  # A sandbox that blocks the interpreter can leave it hanging.
            if self.broken or (self.outcome and now - self.done_at > DONE_GRACE):
                return None
            if self.ready and self.outcome is None and now >= self.next_check:
                # A crashed interpreter can sit in "exiting" for good while its pipes stay
                # open, so the end of the output never comes; without a deadline the episode
                # would wait forever.
                self.next_check = now + 2
                if not self.child_alive():
                    self.gone_at = self.gone_at or now
                elif self.gone_at is not None:
                    self.gone_at = None
            if self.gone_at is not None and now - self.gone_at > EXIT_GRACE:
                self.crashed = True
                return None
            if now >= self.save_due:
                self.save_due = now + STATE_EVERY
                self.save_state()
            try:
                kind, value = self.events.get(timeout=0.2)
            except queue.Empty:
                continue
            if kind == "eof":
                return None
            if kind == "line":
                self.receive(value)
            else:
                self.finish(*value)

    def receive(self, line):
        try:
            message = json.loads(line)
            kind = message["type"]
        except (ValueError, TypeError, KeyError):
            self.broken = "The harness process broke the llm protocol"
            return
        if kind == "ready":
            self.ready = True
            pid = message.get("pid")
            self.child_pid = pid if isinstance(pid, int) and pid > 0 else None
            if self.tracker is not None and self.child_pid is not None:
                self.tracker.add(self.child_pid, "harness")
        elif kind == "done" and self.outcome is None:
            self.outcome, self.done_at = message, time.monotonic()
        elif kind == "call" and isinstance(message.get("id"), int):
            self.request(message)
        elif kind == "budget" and isinstance(message.get("id"), int):
            self.budget(message["id"])
        elif kind != "done":
            self.broken = "The harness process broke the llm protocol"

    def child_alive(self):
        """False once the harness interpreter has exited or is stuck exiting."""
        if self.process.poll() is not None:
            return False
        if self.child_pid is None or os.name == "nt":
            return True
        try:
            state = subprocess.run(
                ["ps", "-o", "stat=", "-p", str(self.child_pid)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            ).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return True  # Cannot tell; the deadline, if any, still applies.
        return bool(state) and "E" not in state and "Z" not in state

    def budget(self, identifier):
        """Answer llm.budget(): the weighted tokens counted so far (goal sessions as they go, a
        plain call when it ends), the problem's token limit and what is left of it, and the active
        seconds and the time limit (None: no limit). Journaled: see self.budgets. The journal is not
        written at every answer: a call the harness starts afterwards writes state.json first, so
        an answer is saved before anything is done with it (a pause saves it too). Past
        BUDGET_JOURNAL_MAX answers, the answers are live and not journaled (a warning)."""
        with self.state_lock:
            number = self.budgets_asked
            self.budgets_asked += 1
            if number < len(self.budgets) and not self.differs:
                answer = self.budgets[number]  # a resumed harness asks what it asked before
            else:
                del self.budgets[number:]  # its calls differ from the recorded ones: live from here
                used = round(sum(self.spent.values()), 1)
                answer = {
                    "used": used,
                    "limit": self.token_limit or None,
                    "remaining": round(max(self.token_limit - used, 0), 1)
                    if self.token_limit else None,
                    "seconds": round(self.active_seconds(), 1),
                    "time_limit": self.timeout or None,
                    "plain_calls_running": sum(
                        1 for entry in self.journal.values()
                        if entry.get("state") == "running" and not entry.get("goal")
                    ),
                }
                if len(self.budgets) < BUDGET_JOURNAL_MAX:
                    self.budgets.append(answer)
                else:
                    text = (f"llm.budget() was asked more than {BUDGET_JOURNAL_MAX} times: later "
                            "answers are not kept, so a resumed run gets the live figures for "
                            "them")
                    if text not in self.warnings:
                        self.warnings.append(text)
        self.reply(identifier, text=json.dumps(answer))

    def carry_in(self):
        """A new episode's copies of the carried folders, in its working folder: the kept
        version, else (it is missing) the latest of its history, else an empty folder. What the
        run gets is also recorded in its folder, carried/<name>/ (what it started with)."""
        for name, keeper in self.carry_folders.items():
            if not carry_name_ok(name):
                self.warnings.append(f"Carried folder {name!r}: not a plain folder name, nothing "
                                     "carried")
                continue
            target, record = self.work / name, self.directory / "carried" / name
            skipped, source = [], None
            try:
                with carry_lock(keeper):
                    if keeper.is_dir() and not keeper.is_symlink():
                        source = keeper
                    elif carry_history(keeper):
                        source = carry_history(keeper)[-1]
                        self.warnings.append(f"Carried folder {name}: {keeper} is missing; this "
                                             f"run starts from its latest earlier version, {source}")
                    if source is None:
                        target.mkdir(parents=True, exist_ok=True)
                        record.mkdir(parents=True, exist_ok=True)
                        continue
                    skipped = copy_files(source, target, single_links=True)
                    try:
                        copy_files(source, record, single_links=True)
                    except OSError as problem:
                        self.warnings.append(f"Carried folder {name}: what the run got is not "
                                             f"recorded in carried/ ({problem})")
            except OSError as problem:
                self.warnings.append(f"Carried folder {name} not carried in ({problem}): the run "
                                     "starts without it")
                target.mkdir(parents=True, exist_ok=True)
                continue
            if skipped:
                self.warnings.append(f"Carried folder {name}: not copied in: "
                                     f"{skipped_words(source, skipped)}")

    def carry_out(self):
        """Put the run's version of each carried folder back where it is kept; the version
        before it goes to <folder>.history/NNN/. Never carried: a link, or anything that is not a
        folder inside the working folder (whatever it points to stays where it is), and a version
        in which no file could be kept (links, hard-linked files and files over
        runner.copy_limit_mb are skipped) in place of a kept one that holds files. A failure is a
        warning: the kept version stays, and the run's records keep a copy in work/."""
        kept = {}
        for name, keeper in self.carry_folders.items():
            if not carry_name_ok(name):
                continue  # said in carry_in
            source = self.work / name
            try:
                with carry_lock(keeper):
                    # Partial copies a crash left behind (one run.py per records folder, and this
                    # lock: none is in use now).
                    for old in keeper.parent.glob(glob.escape(keeper.name) + ".partial-*"):
                        shutil.rmtree(old, ignore_errors=True)
                    if (source.is_symlink() or not source.is_dir()
                            or source.resolve().parent != self.work.resolve()):
                        self.warnings.append(f"Carried folder {name} is not a folder in the "
                                             "working folder at the end (a link is never "
                                             f"carried): {keeper} keeps its earlier version")
                        continue
                    keeper.parent.mkdir(parents=True, exist_ok=True)
                    partial = Path(tempfile.mkdtemp(prefix=f"{keeper.name}.partial-",
                                                    dir=keeper.parent))
                    try:
                        skipped = copy_files(source, partial, single_links=True)
                        if (not holds_file(partial) and keeper.is_dir()
                                and holds_file(keeper)):
                            self.warnings.append(f"Carried folder {name}: no file of it could be "
                                                 f"kept: {keeper} keeps its earlier version")
                            continue
                        if keeper.exists() or keeper.is_symlink():
                            history = keeper.with_name(keeper.name + ".history")
                            history.mkdir(exist_ok=True)
                            earlier = carry_history(keeper)
                            number = int(earlier[-1].name) + 1 if earlier else 1
                            keeper.rename(history / f"{number:03d}")
                        partial.rename(keeper)
                        partial = None
                        kept[name] = str(keeper)
                    finally:
                        if partial is not None:
                            shutil.rmtree(partial, ignore_errors=True)
                    if skipped:
                        self.warnings.append(f"Carried folder {name}: not kept: "
                                             f"{skipped_words(source, skipped)}")
            except OSError as problem:
                self.warnings.append(f"Carried folder {name} not kept ({problem}): {keeper} keeps "
                                     "its earlier version")
        return kept

    def reply(self, identifier, text=None, error=None, kind=None):
        message = {"type": "reply", "id": identifier}
        message.update({"text": text} if error is None else {"error": error, "kind": kind})
        self.outbox.put(message)

    def invalid(self, prompt, name, goal=False, codex=None):
        """Why an llm() request is not one (the harness gets a ValueError with these words), or
        None. This is the check that counts (the harness's own, in BOOT, only makes the errors
        early): a Codex option is one its model offers (call_option_problem)."""
        if not isinstance(prompt, str) or not prompt.strip():
            return "llm expects a nonempty string prompt"
        try:
            prompt.encode("utf-8")
        except UnicodeEncodeError:
            return "llm prompt is not valid Unicode text"
        if name is not None and (not isinstance(name, str) or name not in self.models):
            return f"Unknown model {name!r}; llm.models is {self.names}"
        if not isinstance(goal, bool):
            return "llm goal must be True or False"
        model = self.models[name or self.names[0]]
        if goal and model.get("backend", "claude") != "codex":
            return GOAL_NEEDS_CODEX
        return call_option_problem(codex, model, name or self.names[0])

    def request(self, message):
        identifier = message["id"]
        if self.failure or self.outcome is not None:
            error = self.failure or "The harness has already returned"
            self.reply(identifier, error=error, kind="infrastructure")
            return
        prompt, name, goal = message.get("prompt"), message.get("model"), message.get("goal", False)
        codex = message.get("codex")
        problem = self.invalid(prompt, name, goal, codex)
        if problem:
            self.reply(identifier, error=problem, kind="invalid")
            return
        name = name or self.names[0]
        options = normal_options(codex)
        profile = with_call_options(self.models[name], options)
        request = Request(identifier, name, profile, prompt, goal, codex=options)
        request.recorded = self.match(request)
        if request.recorded is not None and request.recorded["state"] == "done":
            answer = self.recorded_answer(request.recorded)
            if answer is not None:
                self.reply(identifier, text=answer)  # made before the pause: not made again
                return
            request.recorded = None  # its answer is lost: a new call makes it again
        self.waiting.append(request)
        self.start_waiting()

    def match(self, request):
        """After a resume: the recorded call (from before the pause, not yet used by a call of
        this run) that this call repeats, or None. The first call that matches none, while
        recorded calls are left, is where the harness's calls differ from the recorded ones: a
        warning, and it and the calls after it are new."""
        wanted = call_key({"model": request.name, "goal": request.goal,
                           "prompt_sha256": prompt_hash(request.prompt), "codex": request.codex})
        with self.state_lock:
            for entry in self.recorded:
                if call_key(entry) == wanted:
                    self.recorded.remove(entry)
                    return entry
            if self.recorded and not self.differs:
                self.differs = True
                options = (f" (with the Codex options {', '.join(sorted(request.codex))})"
                           if request.codex else "")
                self.warnings.append(
                    f"The harness's call to {request.name}{options} is not one of the calls "
                    "recorded before the pause: it and the calls after it are new calls"
                )
            # A new call while recorded llm.budget() answers are left: those answers were given
            # on another path, so they are dropped now (the next state.json write drops them too)
            # and the next llm.budget() is answered live.
            del self.budgets[self.budgets_asked:]
        return None

    def recorded_answer(self, entry):
        """The answer of a recorded call that was done: its response.txt. None (and the call is
        marked failed, so that it is made again) when that file cannot be read."""
        try:
            return (self.directory / entry["dir"] / "response.txt").read_text(encoding="utf-8")
        except OSError:
            with self.state_lock:
                entry["state"] = "failed"
            self.warnings.append(f"{entry['dir']} was done but its response.txt is unreadable")
            return None

    def start_waiting(self):
        while (
            self.waiting
            and (self.parallel is None or len(self.running) < self.parallel)
            and not self.stop.is_set()
            and self.outcome is None
            and not INTERRUPT.is_set()
        ):
            request = self.waiting.popleft()
            entry = self.begin_call(request, again=request.recorded)
            thread = threading.Thread(target=self.call, args=(request, entry))
            self.running[entry["number"]] = (request.id, thread)
            thread.start()

    def call(self, request, entry):
        """One llm() request: its first attempt (journal `entry`) and, after a transient failure,
        more attempts, each in a new call-NNN folder, as long as the transient window allows
        (retry_delay). Runs in its own thread; the loop gets exactly one reply when the request
        is settled, whatever happens here (the harness's llm() blocks until then), except when
        the run is interrupted: the call then just stops, its entry stays "running" in the
        journal and a resume goes on with it. A reached usage limit, an outage that outlasts the
        window or an Interruption from the call itself interrupts the run (INTERRUPT); a permanent
        failure, a cancel, or the end of the episode (its harness returned, a limit, another
        call's failure) settles the request without an answer. The waits follow retry_pause; they
        do not count against the problem's time limit or the episode's active time."""
        retry = Retry(first=entry["number"])
        try:
            while self.attempt(request, entry, retry):  # True: it failed, and the wait is over
                if self.stop.is_set() or self.outcome is not None:
                    retry.outcome = "stopped waiting (the episode ended)"
                    return
                entry = self.begin_call(request, again=entry)
                retry.attempts += 1
                folder = str(self.directory / entry["dir"])
                WAITS.update(
                    retry.key, attempts=retry.attempts, state="trying", next_check=None, call=folder
                )
        except BaseException as error:  # noqa: BLE001 -- e.g. a failed write while waiting.
            if retry.reply is None:
                retry.reply = (retry.first, entry["number"], retry.attempts, None, repr(error))
        finally:
            self.settle(retry, entry)

    def attempt(self, request, entry, retry):
        """One attempt of the request, in the call-NNN folder of journal `entry`. True: it failed
        for a transient reason and the wait before the next attempt is over. False: the request is
        settled; `retry` says how (outcome) and what the harness is told (reply)."""
        folder, pids = self.directory / entry["dir"], []
        try:
            text = self.model_call(request, entry, folder, pids)
            self.end_call(entry, "done")
            retry.reply = (retry.first, entry["number"], retry.attempts, text, None)
            retry.outcome = "succeeded"
            return False
        except BaseException as error:  # noqa: BLE001 -- every outcome reaches the loop.
            return self.failed_attempt(entry, folder, error, retry)
        finally:
            if self.tracker is not None:
                for pid in pids:
                    self.tracker.discard(pid)

    def failed_attempt(self, entry, folder, error, retry):
        """What a failed attempt leads to: False when the request is settled (a pause, or a failure
        for good), else what wait_to_retry says; True at once when the session the attempt was to
        resume is gone (SessionMissing), or its context window is full (SessionFull): the next
        attempt starts a new one (plain_session). A request gets one new session in place of a
        full one: when that one fills up too, the call fails."""
        if isinstance(error, Interruption):
            INTERRUPT.request(error.kind, error.detail)
        if INTERRUPT.is_set():
            # A pause is under way: this call is stopped, not failed. Its entry stays "running"
            # (with its thread or session), and the harness, which is about to be stopped too,
            # gets no answer. Its error.json says what stopped it.
            if not isinstance(error, Interruption):
                interrupted_record(folder)
            self.end_call(entry)
            retry.outcome, retry.reply = "interrupted", None
            return False
        full = isinstance(error, SessionFull)
        if isinstance(error, SessionMissing) and not (
            full and any(item.get("full") for item in self.attempts_before(entry))
        ):
            with self.state_lock:
                entry["lost"] = True
                if full:
                    entry["full"] = True
            self.end_call(entry)
            return True
        detail = str(error) if isinstance(error, InfrastructureError) else repr(error)
        retry.reply = (retry.first, entry["number"], retry.attempts, None, detail)
        if not retryable(error):
            self.end_call(entry, "failed")
            retry.outcome = f"failed: {detail[:200]}"
            return False
        self.end_call(entry)
        return self.wait_to_retry(entry, folder, error, detail, retry)

    def wait_to_retry(self, entry, folder, error, detail, retry):
        """Wait before the next attempt of a request whose attempt failed for a transient reason:
        True when the wait is over. False when the request is settled instead: the usage limit, or
        an outage that outlasts the transient window, interrupts the run; or the episode ended."""
        kind = wait_kind(error, folder)
        if kind == "usage_limit":
            # Account wide: every call would fail the same way. Pause the run.
            words = limit_wait_reason(error, folder) or detail
            stopped_record(folder, "usage_limit", words)
            INTERRUPT.request("usage_limit", words)
            retry.reply, retry.outcome = None, "interrupted (usage limit)"
            return False
        retry.failures += 1
        delay = retry_delay(retry.failures, retry.waited)
        if delay is None:
            words = outage_words(error, retry.failures - 1, retry.waited)
            stopped_record(folder, "outage", words)
            INTERRUPT.request("outage", words)
            retry.reply, retry.outcome = None, "interrupted (outage)"
            return False
        self.note_retry(entry, folder, kind, delay, detail, retry)
        if not self.wait(entry["number"], kind, delay, retry.key):
            retry.reply = None if INTERRUPT.is_set() else retry.reply
            retry.outcome = "stopped waiting (the episode ended)"
            return False
        retry.waited += delay
        return True

    def note_retry(self, entry, folder, kind, delay, detail, retry):
        """Say, in the waiting log (waiting.json, the console) and the warnings, that the attempt
        failed and will be tried again."""
        plan = wait_plan(delay)
        if retry.key is None:
            retry.key = WAITS.begin("base model", folder, detail, kind, plan)
        else:
            WAITS.update(retry.key, attempts=retry.attempts, last_error=detail[:500], reason=kind)
        self.warnings.append(
            f"call-{entry['number']:03d} failed (attempt {retry.attempts}); retrying "
            f"{plan.removeprefix('next attempt ')}: {detail}"
        )

    def settle(self, retry, entry):
        """The request is over: close its waiting log and give the loop the reply, if there is
        one (`entry` is its last attempt)."""
        if retry.key is not None:
            WAITS.end(retry.key, retry.outcome)
            if retry.outcome == "succeeded":
                self.warnings.append(
                    f"call-{entry['number']:03d} succeeded after waiting out transient "
                    f"failures ({retry.attempts} attempts)"
                )
        if retry.reply is not None:
            self.events.put(("reply", retry.reply))

    def model_call(self, request, entry, folder, pids):
        """One attempt of a call, in `folder`: the base model's answer. A goal session also gets
        the hooks that tie it to this episode: it reports the tokens it spends and its Codex thread
        as they come, and it continues the thread that journal `entry` holds (a retry after a
        transient failure, or a call that a pause stopped). A plain call keeps its session (its id
        goes to the journal as soon as it is known) and resumes the session of the attempt it
        continues (plain_session)."""
        number, hooks = entry["number"], {}
        model = request.profile
        session = Session(
            kind="base_model",
            step=f"{self.directory.name}/{entry['dir']}",
            model_name=model.get("name") or request.name,
            tools=bool(model.get("tools", True)),
            access=Access(write=(self.work,), temp=self.temp),
            hidden=tuple(self.deny_read),
            profile=BASE_PROFILE,
            env={"MH_EPISODE": str(self.directory)},  # (leftovers.py)
            # what the harness asked (its options; request.json also has what they set)
            record={"call_options": request.codex} if request.codex else {},
        )
        prompt = request.prompt
        if request.goal:
            hooks = {
                "goal_texts": self.goal_texts,
                "on_usage": lambda tokens: self.add_usage(number, tokens),
                "on_thread": lambda thread: self.set_thread(number, thread),
                "resume_thread": entry["thread_id"],
                "resumed_from": entry.get("resumed_from"),
            }
        else:
            hooks = {"on_session": lambda found: self.set_thread(number, found)}
            session, prompt = self.plain_session(request, entry, session, folder)
        return base_call(
            request.profile,
            prompt,
            folder,
            self.work,
            session,
            sandbox=self.sandbox,
            cancel_event=self.stop,
            on_start=lambda process: self.model_started(process, pids),
            goal=request.goal,
            **hooks,
        )

    def plain_session(self, request, entry, session, folder):
        """The session of one attempt of a plain llm() call (goal=False), and what it is sent.

        The attempts before it (the journal's resumed_from leads back through them: retries after
        a failure that passes, a call that a pause or a crash stopped) are looked at from the
        newest: the first whose stream shows the session it ran (the CLI started it) is resumed,
        with the step's continue text (CallTexts.resumed). An attempt that found its session gone
        (its "lost") ends the search: a new session takes the place of that one, in the same
        working folder, with the step's lost text (CallTexts.replaced) and a warning. Without
        either (the first attempt, or attempts whose CLI never started), a new session gets the
        harness's prompt: nothing had been done."""
        backend = request.profile.get("backend", "claude")
        chain = self.attempts_before(entry)
        gone = None
        for position in range(len(chain) - 1, -1, -1):
            earlier = chain[position]
            if earlier.get("lost"):
                gone = position
                break
            found = session_started(
                self.directory / earlier["dir"], backend, earlier.get("thread_id")
            )
            if found:
                resumed = replace(
                    session,
                    session_id=found,
                    resume=True,
                    resumed_from=earlier["dir"],
                    earlier=tuple(self.directory / item["dir"] for item in chain),
                )
                return resumed, self.call_texts.resumed(request.prompt)
        with self.state_lock:
            entry["thread_id"] = None  # a new session: its id comes when the CLI has it
        if gone is None:
            return session, request.prompt
        # The call whose session is gone: the newest up to the attempt that found it so (that
        # attempt itself when its session's context window was full).
        source = next(
            (
                item
                for item in reversed(chain[: gone + 1])
                if session_started(self.directory / item["dir"], backend, item.get("thread_id"))
            ),
            chain[gone],
        )
        if gone == len(chain) - 1:
            last = self.directory / chain[gone]["dir"]
            full = session_full(last) if chain[gone].get("full") else None
            words = (
                f"its context window is full: {full}" if full else session_missing(last)
            ) or "it was not kept"
            sent = "the step's lost_prompt" if self.call_texts.lost else "the harness's prompt"
            warn(
                f"The base model call {folder} starts a new session: the session of "
                f"{source['dir']} cannot be resumed ({words}). It runs in the same working "
                f"folder, sent {sent}.",
                {"source": "call", "where": str(folder)},
            )
        return replace(session, replaces=source["dir"]), self.call_texts.replaced(request.prompt)

    def attempts_before(self, entry):
        """The journal entries of the attempts before `entry` of the same request, oldest first:
        its resumed_from leads back through them."""
        with self.state_lock:
            by_dir = {item["dir"]: item for item in self.journal.values()}
        chain, current = [], entry
        while current.get("resumed_from") in by_dir and len(chain) < len(by_dir):
            current = by_dir[current["resumed_from"]]
            chain.insert(0, current)
        return chain

    def model_started(self, process, pids):
        """execute()'s on_start: the base model CLI's pid joins the episode's memory sampling (a
        goal session's `codex app-server` is that CLI process, and its tools are below it). The
        sampler's role name for it is "student" (a record key, resources.py)."""
        pids.append(process.pid)
        if self.tracker is not None:
            self.tracker.add(process.pid, "student")

    def wait(self, number, kind, delay, key):
        """retry_pause for one failed attempt, its time counted as waited; False if the call is no
        longer wanted: the run is interrupted or the episode ends meanwhile (a cancel, the
        harness's return, a limit, another call's failure)."""
        self.wait_begin(number, kind)
        try:
            return retry_pause(
                delay, cancel_event=self.stop, ended=lambda: self.outcome is not None, key=key
            )
        finally:
            self.wait_end()

    def wait_begin(self, number, kind):
        with self.wait_lock:
            name = f"call-{number:03d}"
            if self.waiters == 0:
                self.wait_since = time.monotonic()
                self.waits.append(
                    {"from": round(time.time(), 1), "to": None, "reason": kind, "calls": [name]}
                )
            else:
                record = self.waits[-1]
                if name not in record["calls"]:
                    record["calls"].append(name)
            self.waiters += 1

    def wait_end(self):
        with self.wait_lock:
            self.waiters -= 1
            if self.waiters == 0 and self.wait_since is not None:
                self.waited += time.monotonic() - self.wait_since
                self.wait_since = None
                self.waits[-1]["to"] = round(time.time(), 1)

    def waited_seconds(self):
        """Seconds during which some call of this run waited to be tried again."""
        with self.wait_lock:
            running = time.monotonic() - self.wait_since if self.wait_since is not None else 0.0
            return self.waited + running

    def finish(self, first, number, attempts, text, error):
        identifier, _ = self.running.pop(first)
        if self.outcome is not None or self.limit_hit is not None:
            return  # The harness returned without this answer, or a limit ended the episode.
        if error is None and not self.failure:
            self.reply(identifier, text=text)
        else:
            if not self.failure:
                # The episode is an infrastructure error now: stop paying for the others.
                tried = f" (after {attempts} attempts)" if attempts > 1 else ""
                self.failure = f"call-{number:03d} failed: {error}{tried}"
                self.failed_at = time.monotonic()
                self.stop.set()
                while self.waiting:
                    self.reply(self.waiting.popleft().id, error=self.failure, kind="infrastructure")
            self.reply(identifier, error=self.failure, kind="infrastructure")
        self.start_waiting()

    def shutdown(self):
        """Stop the harness (its process with everything below it, whatever session each is in:
        leftovers.stop_tree, then its process group) and every in-flight CLI call, then wait for
        them. What they left running is swept when the episode ends or pauses (sweep)."""
        if self.process is not None:
            if self.process.poll() is None and leftovers.supported():
                leftovers.stop_tree(self.process.pid)
            stop_process(self.process)
        self.stop.set()
        for _, thread in list(self.running.values()):
            thread.join()
        self.outbox.put(None)
        for thread in self.threads:
            # A process the harness detached from its group may hold the log pipe open; its
            # (daemon) thread then finishes the log later instead of holding up the result.
            thread.join(timeout=5)

    def ending(self):
        """Status and error when the child ended on its own."""
        if self.failure:
            return "infrastructure_error", self.failure
        code = self.process.returncode
        if not self.ready:
            return (
                "infrastructure_error",
                f"The harness process did not start (exit code {code}); see harness.log",
            )
        if self.broken:
            return "candidate_error", self.broken
        if self.outcome is None and self.crashed:
            return "candidate_error", "The harness process died without a result; see harness.log"
        if self.outcome is None:
            return (
                "candidate_error",
                f"The harness process exited without a result (exit code {code}); see harness.log",
            )
        proof = self.outcome.get("proof")
        if self.outcome.get("status") == "ok" and isinstance(proof, str) and proof.strip():
            return "ok", None
        return "candidate_error", str(self.outcome.get("error") or "The harness returned no proof")

    # --- Ending ---

    def usage(self):
        totals = {
            name: {
                "backend": model.get("backend", "claude"),
                "calls": 0,
                "input": 0,
                "cached": 0,
                "cache_write": 0,
                "output": 0,
                "reasoning": 0,
                "cost_usd": 0.0,
                "partial": False,
            }
            for name, model in self.models.items()
        }
        tokens = {name: empty_tokens() for name in totals}
        for entry in self.journal.values():
            name = entry["model"]
            profile = self.models[name]
            directory = self.directory / entry["dir"]
            if (
                not (directory / "reasoning.json").is_file()
                and (directory / "stdout.jsonl").exists()
            ):
                record_reasoning(directory, backend=totals[name]["backend"])
            usage, total = usage_of(directory), totals[name]
            total["calls"] += 1
            for key in ("input", "cached", "cache_write", "output", "reasoning"):
                total[key] += usage[key]
            total["cost_usd"] += price(usage, profile)  # Legacy; not displayed or compared.
            total["partial"] = total["partial"] or bool(usage.get("partial"))
            add_tokens(tokens[name], tokens_block(usage, profile))
        for name, total in totals.items():
            total["cost_usd"] = round(total["cost_usd"], 6)
            # The token categories (output = visible output, without reasoning) and weighted.
            total.update(tokens[name])
        return totals

    def stop_sampling(self):
        """The memory summary of the episode (resources.json is written), or None."""
        try:
            memory = resources.finish(self.tracker)
        except Exception:  # noqa: BLE001 -- the sampler must never fail an episode.
            return None
        if memory is not None and self.resume:
            # The samples of every run of a resumed episode are in resources.jsonl.
            memory = resources.summarize_file(self.directory / "resources.jsonl") or memory
            try:
                resources.write_summary(self.directory, memory)
            except OSError:
                pass  # result.json still carries the summary.
        return memory

    def sweep(self, when, to=None):
        """What the episode left running: processes that carry its MH_EPISODE (its harness, its
        calls and what they started), or were left behind in its folder in the sandbox, are
        stopped before that folder is kept, copied or deleted (leftovers.sweep); leftovers.json in
        its records folder, and a warning when something had to be stopped (note_leftovers: to
        WARN, or to the list `to`)."""
        if not leftovers.supported():
            return None
        folders = [self.episode] if self.episode is not None else []
        try:
            swept = leftovers.sweep(episode=str(self.directory), folders=folders)
        except Exception as error:  # noqa: BLE001 -- the end of an episode must never fail it.
            swept = {**leftovers.empty(), "errors": [f"the sweep failed: {error!r}"]}
        note_leftovers(self.directory, swept, f"The harness run {self.directory}", when,
                       {"source": "step", "where": str(self.directory)}, to=to)
        return swept

    def record_pause(self):
        """An interrupted episode is not over: state.json says "paused" and keeps the journal, the
        work folder stays where it is (in the sandbox), and there is no result.json. What it left
        running is stopped first (sweep): a resumed episode works in the same folder."""
        self.sweep("its pause")
        self.stop_sampling()
        reason = INTERRUPT.reason() or {"kind": "stopped", "detail": "", "at": ""}
        pause = {key: reason[key] for key in ("kind", "detail", "at")}
        self.save_state("paused", pause)
        self.profile()  # the token profile so far (its files; the end writes it again)
        return {
            "status": "paused",
            "pause": pause,
            "calls": len(self.journal),
            "seconds": round(self.active_seconds(), 3),
            "warnings": self.warnings,
        }

    def record(self, ending, started):
        status, error = ending
        if status == "paused":
            return self.record_pause()
        elapsed = time.monotonic() - started
        waited = min(self.waited_seconds(), elapsed)
        # The episode's active time: its earlier runs' (a resume) plus this run's, without waits.
        active = self.carried + elapsed - waited
        self.sweep("its end", to=self.warnings)  # before its folder is copied and deleted
        copied = self.episode is None
        if self.work is not None and self.work.is_dir():
            try:
                skipped = copy_files(self.work, self.directory / "work")
                copied = True
                if skipped:
                    limit = f"{COPY_LIMIT / 1024 / 1024:g} MB"
                    self.warnings.append(
                        "Work files not kept, deleted with the harness's temporary folder (over "
                        f"runner.copy_limit_mb = {limit}; links and special files are never "
                        f"kept): {skipped_words(self.work, skipped)}"
                    )
            except OSError as problem:
                self.warnings.append(f"Work folder not copied ({problem}); kept {self.episode}")
        if copied and self.io is not None and self.io.is_dir():
            # The harness-only folder (its problem, output and checkpoint), as the work folder.
            try:
                skipped = copy_files(self.io, self.directory / "io")
                if skipped:
                    limit = f"{COPY_LIMIT / 1024 / 1024:g} MB"
                    self.warnings.append(
                        "Harness files not kept, deleted with the harness's temporary folder (over "
                        f"runner.copy_limit_mb = {limit}; links and special files are never "
                        f"kept): {skipped_words(self.io, skipped)}"
                    )
            except OSError as problem:
                copied = False
                self.warnings.append(f"Harness folder not copied ({problem}); kept {self.episode}")
        carried = {}
        if (self.carry_folders and status in ("ok", "limit", "candidate_error")
                and self.work is not None and self.work.is_dir()):
            try:
                carried = self.carry_out()
            except Exception as problem:  # noqa: BLE001 -- result.json must be written
                self.warnings.append(f"Carried folders not kept ({type(problem).__name__}: "
                                     f"{problem})")
        if status == "ok":
            (self.directory / "proof.md").write_text(self.outcome["proof"], encoding="utf-8")
        usage = self.usage()
        tokens = empty_tokens()
        for total in usage.values():
            add_tokens(tokens, total)
        memory = self.stop_sampling()  # resources.json, before result.json
        result = {"status": status, **({"error": error} if error else {})}
        if status == "limit":
            result.update(self.limit_hit)
        result.update(self.result_extras(status))
        result.update(
            calls=len(self.journal),
            # The episode's active time: without the waits for failed calls (paused_seconds).
            seconds=round(active, 3),
            paused_seconds=round(self.waited_before + waited, 3),  # the record keeps its name
            waits=self.waits,
            usage=usage,
            cost_usd=round(sum(total["cost_usd"] for total in usage.values()), 6),
            tokens=tokens,
            memory_peak_mb=resources.peak_of(memory),
            memory=memory,
            sandbox="codex" if self.sandbox else "none",
        )
        if self.warnings:
            result["warnings"] = self.warnings
        if self.resumed:
            result["resumed"] = self.resumed  # the pauses it went on after: a note
        if carried:
            result["carried"] = carried
        write_json(self.directory / "result.json", result)
        # The token profile (token_profile.json and .md), which reads result.json: its summary
        # goes into result.json too. It can never fail the episode: a failure is a warning.
        result["profile"] = self.profile()
        if not result["profile"].get("ok"):
            self.warnings.append(f"The token profile of {self.directory.name} was not written: "
                                 f"{result['profile'].get('error')}")
            result["warnings"] = self.warnings
        write_json(self.directory / "result.json", result)
        self.save_state("limit" if status == "limit" else "done")
        if copied and self.episode is not None:
            shutil.rmtree(self.episode, ignore_errors=True)
        return result

    def result_extras(self, status):
        """What an episode type adds to result.json (cli_episode.CliEpisode: its cap's grace)."""
        return {}

    def profile(self):
        """The token profile of the episode so far (tokenprofile.profile_episode: its files in
        the episode's folder) and its summary; {"ok": false, "error"} when it failed. Never
        raises."""
        try:
            return tokenprofile.profile_episode(self.directory)
        except Exception as error:  # noqa: BLE001 -- the profile must never fail an episode
            return {"ok": False, "error": f"{type(error).__name__}: {error}"}


def run_harness(
    source,
    problem,
    models,
    limits,
    directory,
    *,
    sandbox_root,
    sandbox=True,
    goal_texts=None,
    call_texts=None,
    cancel_event=None,
    deny_read=(),
    resume=False,
    carry=None,
    api="auto",
    network=False,
    tell_limits=False,
    cap_grace_message=None,
    restart_on_model_failure=False,
):
    """Run a frozen harness in a sandboxed child process, with trusted accounting.

    codex-cli-v1 runs a standalone script with immutable model parameters and a transparent
    Codex CLI transport (cli_episode.py); the script owns its prompts and session loop. `auto`
    selects it when HARNESS_API declares that contract. `legacy` retains the historical
    callback behavior described below for old frozen harnesses.

    In legacy mode, llm is llm(prompt, model=None, goal=False, codex=None) -> str: a new session of
    a base model that returns its final message. Every call runs with that model's settings
    (effort, tools, shell, web_search, ultracode, env ...), but for what its own Codex options set
    (codex: a dict of named options, CALL_OPTIONS, as far as the model offers them: llm.options;
    the controller checks them, and a bad one is a ValueError in the harness). There is no limit
    on how many calls it makes. At the end (and at a pause) the episode's token profile is written
    in `directory` (token_profile.json and .md), and result.json has its summary ("profile").

    models (the base models): model entries, the default first; llm's model names are their
    "model" (an entry may carry its name in the workflow file as "name", for the records).
    limits: problem_timeout_seconds (active seconds), problem_token_limit (weighted tokens) and
    max_parallel_calls (calls in flight at once; 0: no cap; missing: 2); at a time or token limit
    the episode is stopped and returns status "limit" (no proof). directory: the solver-NNN
    folder. goal_texts: the step's goal.GoalTexts for llm(..., goal=True) (without them such a
    call fails for good). call_texts: the step's CallTexts for a plain call that resumes a session
    or replaces one that is gone (None: the harness's prompt is sent). deny_read: folders a Claude
    base model's shell must not read (ROOT and sandbox_root are always added). Only this process
    writes result.json, so a harness cannot forge its result. llm.budget() tells the harness
    what it has spent and what is left (Episode.budget). carry: {name: folder}: folders carried
    from run to run of a problem (Episode.carry_folders). network (the step's `network`): a
    codex-cli-v1 harness process and its base model's commands reach the network; a legacy
    episode ignores it. tell_limits (the step's `tell_limits`): a codex-cli-v1 harness process
    gets its limits in MH_TOKEN_LIMIT, MH_TIME_LIMIT_SECONDS and MH_TOKEN_WEIGHTS
    (cli_episode.CliEpisode.launch); a legacy harness has llm.budget() instead. limits'
    cap_grace_seconds and cap_grace_message (the step's): a codex-cli-v1 harness at its token cap
    gets that long to give its answer (cli_episode.CliEpisode.reach_cap). restart_on_model_failure
    (runner.restart_on_model_failure): a codex-cli-v1 episode stops at its first failed model
    request and ends "model_failure" (cli_episode.CliEpisode.model_failed); the step starts it
    again from scratch (steps.run_harness).

    When INTERRUPT is set the episode saves its state in directory/state.json and returns status
    "paused" (no result.json); resume=True continues such an episode (or one whose process was
    killed) in the same folder: see STATE_FILE."""
    # Frozen historical bundles keep their old callback entry point. New workflows require
    # the standalone process API explicitly, so a proposer cannot opt back into its overrides.
    from cli_episode import CliEpisode, is_cli_harness
    direct = is_cli_harness(source)
    if api not in ("auto", "codex-cli-v1", "legacy"):
        raise ValueError(f"Unknown harness API: {api}")
    if api == "codex-cli-v1" and not direct:
        raise ValueError('Standalone harness.py must declare HARNESS_API = "codex-cli-v1"')
    episode_type = CliEpisode if direct and api != "legacy" else Episode
    episode = episode_type(
        source,
        problem,
        models,
        limits,
        directory,
        sandbox_root=sandbox_root,
        sandbox=sandbox,
        goal_texts=goal_texts,
        call_texts=call_texts,
        cancel_event=cancel_event,
        deny_read=deny_read,
        resume=resume,
        carry=carry,
        network=network,
        tell_limits=tell_limits,
        cap_grace_message=cap_grace_message,
        restart_on_model_failure=restart_on_model_failure,
    )
    return episode.run()
