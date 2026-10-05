"""Goal sessions: one `llm(prompt, goal=True)` call, run as a Codex goal through `codex app-server`.

A goal is a Codex feature: the model keeps working, turn after turn, until it marks the goal
complete and gives its final answer. This module starts one `codex app-server`, one persistent
thread and one goal, watches the events until the goal is complete, and keeps the books (tokens,
the call folder). Limits, pauses and retries are not decided here: they come from the caller.

Entry point (runtime.py imports this module inside the function that calls it, because this
module imports runtime at its top):

    outcome = run_goal(model, prompt, directory, workspace, *, access=None, sandbox=True,
                       objective=None, cancel_event=None, interrupt=None, on_start=None,
                       on_usage=None, on_thread=None, resume_thread=None, resumed_from=None)

  model         the base model's profile, the dict codex_once takes: command (the Codex command,
                a list), model, effort, reasoning_summary, web_search, compact_tokens and the
                price_* settings that turn tokens into weighted tokens. Its timeout_seconds does
                not apply: a goal runs until it is complete (limits belong to the episode).
  prompt        the input of the first turn; the same for every attempt (prompt.txt)
  directory     the call folder (call-NNN); the files listed below are written there
  workspace     the working folder: the session's cwd and the only place it may write
  access        a runtime.Access, and sandbox: as for codex_once. The permission profile
                of the base model (runtime.profile_name("student"), mh_base_model) is defined on
                the app-server's command line exactly as for an exec call, so a goal session
                sees what an exec call sees.
  objective     the goal's text; default objective_for(prompt)
  cancel_event  a threading.Event. When set, the session pauses the goal, interrupts the turn,
                kills the server and raises InfrastructureError("Evaluation cancelled") (a few
                seconds at most)
  interrupt     the pause of the whole run: runtime.INTERRUPT (a runtime.Interrupt). When it
                is set, the session stops as above and raises runtime.Interruption(kind, detail)
                with a thread_id attribute added. A session that meets the usage limit calls
                interrupt.request itself, so the other sessions stop at once. Without this
                argument nothing pauses a session.
  on_start      on_start(process): the app-server's Popen, for the RAM tracker
  on_usage      on_usage(tokens): every time the session has spent more, with what this call
                spent so far in the repo's categories: runtime.tokens_block(...), i.e. fresh_input,
                cached_input, cache_write, output, reasoning, total and weighted (weighted with the
                price_* ratios of `model`; this is what the problem's token limit counts)
  on_thread     on_thread(thread_id): once, as soon as the thread exists, so it can be saved
  resume_thread a thread id from an earlier attempt: the session resumes that thread (and
                says so to the model) instead of starting a new one. If Codex no longer has the
                thread, a new one starts. resumed_from names the earlier call (goal.json only).

Returns a GoalOutcome: text (the final answer), thread_id, usage (the same tokens block),
status (the goal's last status, "complete"), turns, seconds. It never returns early. It raises:

  Interruption (runtime.Interruption, with .thread_id)   the whole run should pause and be
      resumed later: the usage limit is reached (kind "usage_limit", at once, no waiting), or
      `interrupt` was set
  runtime.StartupStall                   the handshake took longer than runtime.STARTUP_WATCHDOG
  runtime.InfrastructureError            a transient failure (the provider, the network, the
      server crashed): the caller may retry after a wait, with resume_thread=thread_id_of(directory)
  goal.PermanentError (an InfrastructureError, with permanent = True)   trying again cannot help:
      the provider refused the request, an unexpected tool, an MCP server that is not disabled,
      the context window or a budget is exhausted ...
In every case the goal is left paused and the server (with the model's tool processes) is gone.

The call folder has the files of an exec call: prompt.txt, request.json ("transport":
"app-server" and "goal": {"objective", "mode"} added), launch.json, stdout.jsonl, stderr.txt,
process.json, error.json (on failure), usage.json, response.txt, reasoning.json/md, warnings.json
(if any); and goal.json (thread id and Codex's own rollout file of it, objective, goal statuses,
turns, compactions, tokens, resumed_from) and appserver.jsonl (every message to and from the
server; appserver.LOG_LIMIT cuts a huge one).

stdout.jsonl is written in the dialect of `codex exec --json` (thread.started, turn.started,
item.completed with agent_message / reasoning / command_execution / file_change / web_search,
turn.completed, error, turn.failed), so runtime.usage_of, record_reasoning, usage_limit and
ui/ledger.py read it unchanged. New events: usage.updated (what the call spent so far, exact),
turn.input, goal.updated, context.compacted, rate_limits, turn.interrupted, server.request,
warning. turn.completed's usage is what was spent since the previous turn.completed; usage.json
holds the same records plus the rest (what a turn that did not complete had spent).
"""

import json
import os
import re
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

import appserver
import runtime

PROFILE = runtime.profile_name("student")  # the permission profile of a base model, as for exec
CANCELLED = "Evaluation cancelled"  # the message of a cancelled call, as for an exec call
GENERIC_OBJECTIVE = (
    "Complete the task described in the first message of this thread. When it is complete, "
    "mark the goal complete and give the full result as the final message of that same turn."
)
OBJECTIVE_LIMIT = 3900  # the server refuses an objective of more than 4000 characters
RESUME_TEXT = (
    "This session was interrupted and resumed. Continue working toward the goal; "
    "your files are in the working folder."
)
CONTINUE_TEXT = "Continue working toward the goal. Do not stop until the solution is complete."
IDLE_RESTART_SECONDS = 120  # Codex starts the next turn of an active goal at once; else we do
REQUEST_SECONDS = 120  # how long the server may take to answer one request
PAUSE_SECONDS = 1  # how long the last pause of the goal and the interrupt may take
INTERRUPT_GRACE_SECONDS = 5  # how long an interrupted turn may take to end
OUTPUT_LIMIT = 200_000  # characters of a command's output kept in stdout.jsonl
INPUT_LIMIT = 600  # characters of a turn's input kept in stdout.jsonl
# The streaming deltas are not needed (the finished items carry everything) and would make the
# log huge: the server does not send them.
SUPPRESSED = [
    "item/agentMessage/delta",
    "item/reasoning/textDelta",
    "item/reasoning/summaryTextDelta",
    "item/reasoning/summaryPartAdded",
    "item/commandExecution/outputDelta",
    "item/fileChange/outputDelta",
    "command/exec/outputDelta",
    "process/outputDelta",
]
INITIALIZE = {
    "clientInfo": {"name": "mh_goal", "title": "meta-harness goal session", "version": "1"},
    "capabilities": {"experimentalApi": True, "optOutNotificationMethods": SUPPRESSED},
}
# What the model may do: think, answer, run commands, change files, search the web, keep a plan.
# Anything else (an MCP tool, a dynamic tool, a subagent ...) ends the call: its item is written
# to stdout.jsonl first. The other two items are not the model's doing: they echo what we said and
# what Codex did to the context. (If a Codex version sends another harmless item, add it there.)
TOOL_ITEMS = {"agentMessage", "reasoning", "commandExecution", "fileChange", "webSearch", "plan"}
QUIET_ITEMS = {"userMessage", "contextCompaction"}
# Failures that trying again cannot fix; the others are transient ("when in doubt, retry").
PERMANENT_ERRORS = {
    "badRequest",
    "unauthorized",
    "cyberPolicy",
    "misalignmentPolicyViolation",
    "tooManyDenials",
    "sandboxError",
    "contextWindowExceeded",
    "sessionBudgetExceeded",
}
REFUSALS = {"badRequest", "unauthorized", "cyberPolicy", "misalignmentPolicyViolation"}
# The words of the server's error when the thread to resume is not there (tcs-prover reads these).
MISSING_THREAD = (
    "not found",
    "unknown thread",
    "does not exist",
    "no rollout",
    "failed to load",
    "could not find",
    "unavailable",
)
# The server's token counts (camelCase) and the same counts as `codex exec --json` names them.
USAGE_KEYS = (
    ("inputTokens", "input_tokens"),
    ("cachedInputTokens", "cached_input_tokens"),
    ("cacheWriteInputTokens", "cache_write_input_tokens"),
    ("outputTokens", "output_tokens"),
    ("reasoningOutputTokens", "reasoning_output_tokens"),
)


# Model work cannot go on and the whole run should pause: runtime.Interruption(kind, detail), one
# class for every model call. The one raised here also has a thread_id (the goal's thread, or None).
Interruption = runtime.Interruption


class PermanentError(runtime.InfrastructureError):
    """A failure that trying again cannot fix: the run fails and the user resumes it later."""

    permanent = True


@dataclass
class GoalOutcome:
    text: str  # the final answer
    thread_id: str
    usage: dict  # the tokens block of what this call spent
    status: str  # the goal's last status
    turns: int
    seconds: float


@dataclass
class Options:
    """What the caller gives a session besides the model and the prompt (all optional)."""

    cancel_event: object = None
    interrupt: object = None
    on_start: object = None
    on_usage: object = None
    on_thread: object = None
    resume_thread: object = None
    resumed_from: object = None


@dataclass
class Setup:
    """How the app-server is launched and what its threads are told."""

    command: list
    overrides: dict  # the -c settings (for request.json)
    sandbox_param: dict  # a thread parameter: {"permissions": ...} or {"sandbox": ...}
    access: dict  # the access record of request.json


def objective_for(prompt):
    """The goal's objective: the prompt itself when the server accepts it, else a generic one."""
    return prompt if len(prompt) <= OBJECTIVE_LIMIT else GENERIC_OBJECTIVE


def thread_id_of(directory):
    """The thread id a goal call saved in its folder (goal.json), or None."""
    try:
        return runtime.read_json(Path(directory) / "goal.json").get("thread_id")
    except (OSError, ValueError, AttributeError):
        return None


# --- How the server is launched -----------------------------------------------------------------


def mcp_server_names():
    """The MCP servers of the user's Codex config (CODEX_HOME/config.toml, default ~/.codex)."""
    path = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "config.toml"
    try:
        servers = tomllib.loads(path.read_text(encoding="utf-8")).get("mcp_servers")
    except (OSError, ValueError):
        return []
    return sorted(servers) if isinstance(servers, dict) else []


def toml_key(name):
    """A table name as part of a -c key: bare when TOML allows it, else quoted."""
    return name if re.fullmatch(r"[A-Za-z0-9_-]+", name) else runtime.toml_value(name)


def flags(settings):
    """-c flags for {key: value} settings."""
    return [
        part
        for key, value in settings.items()
        for part in ("-c", f"{key}={runtime.toml_value(value)}")
    ]


def config_overrides(model):
    """The settings of an exec call (codex_once), as -c flags of the app-server. The user's own
    config cannot be left out (there is no --ignore-user-config): its notify hook is emptied here,
    its MCP servers are disabled one by one in make_setup."""
    overrides = {
        "approval_policy": "never",
        "check_for_update_on_startup": False,
        "features.shell_tool": model.get("tools", True),  # as for exec: the shell comes with tools
        **runtime.CODEX_TRIMS,
        "notify": [],
        "web_search": model.get("web_search", "live"),
        "model_reasoning_effort": model["effort"],
        "model_reasoning_summary": model.get("reasoning_summary", "auto"),
        "hide_agent_reasoning": False,
    }
    if (model.get("compact_tokens") or 0) > 0:
        overrides["model_auto_compact_token_limit"] = model["compact_tokens"]
    return overrides


def sandbox_setup(model, workspace, access, sandbox):
    """The sandbox of the session, chosen as codex_once chooses it for an exec call:
    (-c flags, the thread's sandbox parameter, the access record of request.json)."""
    network = bool(access and access.network)
    if sandbox and access is not None and os.name != "nt":
        entries = runtime.profile_entries(access, workspace="write", executable=model["command"][0])
        arguments = runtime.profile_arguments(PROFILE, entries, network)
        record = {
            "sandbox": "permission_profile",
            "profile": PROFILE,
            "filesystem": entries,
            "network": network,
        }
        return arguments, {"permissions": PROFILE}, record
    # No OS sandbox (not available, or switched off): Codex's own workspace-write mode.
    writable = []
    for path in runtime.granted(access.write) if access else ():
        path.mkdir(parents=True, exist_ok=True)
        if runtime.real(path) != workspace:
            writable.append(str(runtime.real(path)))
    settings = {"sandbox_workspace_write.network_access": network}
    if writable:
        settings["sandbox_workspace_write.writable_roots"] = writable
    record = {
        "sandbox": "workspace-write",
        "writable_roots": [str(workspace), *writable],
        "network": network,
    }
    return flags(settings), {"sandbox": "workspace-write"}, record


def make_setup(model, workspace, access, sandbox):
    overrides = config_overrides(model)
    sandbox_flags, sandbox_param, record = sandbox_setup(model, workspace, access, sandbox)
    # A thread's own config does not stop the user's MCP servers; disabling each one does.
    disabled = {f"mcp_servers.{toml_key(name)}.enabled": False for name in mcp_server_names()}
    command = [*model["command"], "app-server", *flags(overrides), *sandbox_flags]
    command += [*flags(disabled), "--enable", "goals"]
    requested = access.describe() if access else None
    return Setup(command, overrides, sandbox_param, {**record, "requested": requested})


def table(overrides, name):
    """The settings `name.<key>` of the -c overrides, as one table {key: value}."""
    prefix = f"{name}."
    return {k[len(prefix) :]: v for k, v in overrides.items() if k.startswith(prefix)}


def thread_config(overrides):
    """The thread's own config. Codex replaces whole tables here, so features and agents carry
    every setting of theirs (the -c flags alone would be dropped)."""
    config = {
        "model_reasoning_effort": overrides["model_reasoning_effort"],
        "model_reasoning_summary": overrides["model_reasoning_summary"],
        "web_search": overrides["web_search"],
        "features": {**table(overrides, "features"), "goals": True},
        "agents": table(overrides, "agents") or {"enabled": False},
        "notify": [],
        "include_apps_instructions": False,
    }
    if "model_auto_compact_token_limit" in overrides:
        config["model_auto_compact_token_limit"] = overrides["model_auto_compact_token_limit"]
    return config


# --- Tokens -------------------------------------------------------------------------------------


def counts(raw):
    """The token counts of a server report, named as `codex exec --json` names them."""
    raw = raw if isinstance(raw, dict) else {}
    return {name: runtime.count(raw.get(key)) for key, name in USAGE_KEYS}


class Meter:
    """What this session spent, from the server's token reports. The server reports the thread's
    running total (and what its last request cost). Spending is the growth of that total, so a
    report that repeats, and the total a resumed thread starts from, cost nothing."""

    def __init__(self):
        self.seen = None  # the thread's total at the last report
        self.spent = counts(None)  # what this session spent
        self.taken = counts(None)  # what turn.completed events and usage.json carry already

    def update(self, total, last, ran_here):
        """Take one report; True when the session spent something new. `ran_here` says that the
        report is about a turn of this session: a report before that (the server may repeat the
        total of an earlier session when it resumes a thread) only sets the starting point."""
        total, last = counts(total), counts(last)
        if not any(total.values()):  # a marker without usage
            return False
        if self.seen is None:
            if not ran_here:
                self.seen = total
                return False
            # The total before this request (a new thread: nothing; a resumed one: its history).
            self.seen = {key: max(total[key] - last[key], 0) for key in total}
        if any(total[key] < self.seen[key] for key in total):  # the counts started again
            self.seen = counts(None)
        new = {key: total[key] - self.seen[key] for key in total}
        self.seen = total
        if not any(new.values()):
            return False
        for key, value in new.items():
            self.spent[key] += value
        return True

    def take(self):
        """What was spent since the last take()."""
        delta = {key: self.spent[key] - self.taken[key] for key in self.spent}
        self.taken = dict(self.spent)
        return delta

    def block(self, model):
        """What was spent, as runtime.tokens_block gives it (with the weighted figure)."""
        spent = self.spent
        usage = {
            "input": spent["input_tokens"],
            "cached": spent["cached_input_tokens"],
            "cache_write": spent["cache_write_input_tokens"],
            "output": spent["output_tokens"],
            "reasoning": spent["reasoning_output_tokens"],
        }
        return runtime.tokens_block(usage, model)


# --- stdout.jsonl -------------------------------------------------------------------------------


def shorten(text, limit):
    text = text if isinstance(text, str) else ""
    if len(text) <= limit:
        return text
    return f"{text[:limit]} ... [{len(text) - limit} more characters]"


def exec_item(item):
    """A thread item of the app-server, as `codex exec --json` prints the same item."""
    kind, out = item.get("type"), {"id": item.get("id")}
    if kind == "agentMessage":
        text, phase = item.get("text") or "", item.get("phase")
        return {**out, "type": "agent_message", "text": text, "phase": phase}
    if kind == "reasoning":
        return {**out, "type": "reasoning", "text": "\n\n".join(item.get("summary") or [])}
    if kind == "commandExecution":
        status = item.get("status")
        return {
            **out,
            "type": "command_execution",
            "command": item.get("command"),
            "aggregated_output": shorten(item.get("aggregatedOutput"), OUTPUT_LIMIT),
            "exit_code": item.get("exitCode"),
            "status": "in_progress" if status == "inProgress" else status,
        }
    if kind == "fileChange":
        changes = [
            {"path": change.get("path"), "kind": (change.get("kind") or {}).get("type")}
            for change in item.get("changes") or []
        ]
        return {**out, "type": "file_change", "changes": changes, "status": item.get("status")}
    if kind == "webSearch":
        found = {key: item.get(key) for key in ("query", "action", "results")}
        return {**out, "type": "web_search", **found}
    if kind == "plan":
        return {**out, "type": "todo_list", "items": [], "text": item.get("text") or ""}
    return dict(item)  # not something the model may use: kept as it came


class StreamLog:
    """stdout.jsonl: one JSON event per line, flushed at once (the UI reads it while we write)."""

    def __init__(self, path):
        self.file = open(path, "w", encoding="utf-8")

    def event(self, kind, **fields):
        event = {"type": kind, "at": round(time.time(), 3), **fields}
        for escape in (False, True):  # text that UTF-8 cannot hold (a lone surrogate) is escaped
            try:
                self.file.write(json.dumps(event, ensure_ascii=escape) + "\n")
                self.file.flush()
                return
            except UnicodeEncodeError:
                continue
            except (OSError, ValueError):
                return  # a closed or full log must not stop the session

    def close(self):
        try:
            self.file.close()
        except OSError:
            pass


# --- Errors -------------------------------------------------------------------------------------


def error_info(info):
    """(name, HTTP status or None) of a TurnError's codexErrorInfo: "badRequest", or
    {"httpConnectionFailed": {"httpStatusCode": 502}}."""
    if isinstance(info, str):
        return info, None
    if isinstance(info, dict) and info:
        name, detail = next(iter(info.items()))
        return name, detail.get("httpStatusCode") if isinstance(detail, dict) else None
    return "other", None


def classify(error):
    """(kind, name, text) of a turn's error: kind is "usage_limit", "permanent" or "transient";
    text is the CLI's own words, with the HTTP status when there is one."""
    error = error if isinstance(error, dict) else {"message": str(error)}
    name, status = error_info(error.get("codexErrorInfo"))
    text = str(error.get("message") or name) + (f" (HTTP {status})" if status else "")
    if name == "usageLimitExceeded" or runtime.limit_words(text):
        return "usage_limit", name, text
    return ("permanent" if name in PERMANENT_ERRORS else "transient"), name, text


def error_record(error):
    """error.json: as execute writes it, with the fields of an Interruption added."""
    record = {"type": type(error).__name__, "error": str(error)}
    if isinstance(error, Interruption):
        record.update(kind=error.kind, detail=error.detail)
        record["thread_id"] = getattr(error, "thread_id", None)
    return record


# --- The session --------------------------------------------------------------------------------


class GoalSession:
    """One goal: the server, the thread, the turns. run() does everything in order: launch,
    handshake, open the thread, start the first turn, then loop on the server's events until the
    goal is complete. Whatever happens, the thread is left paused and the server is killed."""

    def __init__(self, model, prompt, objective, directory, workspace, setup, options):
        self.model, self.prompt, self.objective = model, prompt, objective
        self.directory, self.workspace = directory, workspace
        self.setup, self.options = setup, options
        self.summary = model.get("reasoning_summary", "auto")
        self.server = self.stream = self.thread_id = self.agent = self.rollout = None
        self.resumed = False
        self.goal_status, self.reported, self.statuses = None, None, []
        self.turn, self.running = None, False  # the turn now (or the last one) ...
        self.answers = []  # ... and the answers of the model in it
        self.our_turns = set()  # the turns we started; any other turn Codex started itself
        self.session_turns = set()  # the turns of this session
        self.turn_records = {}
        self.meter, self.records = Meter(), []
        self.compaction_counts, self.compactions = {"notice": 0, "item": 0}, 0
        self.percent = None  # the last whole percent of the account's window written
        self.warnings, self.refused, self.hook_failed = [], [], False
        self.started = self.idle_since = time.monotonic()
        self.ending, self.closing = "running", False

    def run(self):
        self.write_inputs()
        try:
            self.check_stop()
            self.launch()
            self.handshake()
            self.open_thread()
            self.start_turn(RESUME_TEXT if self.resumed else self.prompt)
            outcome = self.loop()
            self.ending = "complete"
            return outcome
        except BaseException as error:
            self.ending = "interrupted" if isinstance(error, Interruption) else "failed"
            if str(error) == CANCELLED:
                self.ending = "cancelled"
            runtime.write_json(self.directory / "error.json", error_record(error))
            raise
        finally:
            self.shut_down()
            self.write_records()

    # --- Start ---------------------------------------------------------------------------

    def write_inputs(self):
        """The records of what this call asked for: the same files as an exec call."""
        (self.directory / "prompt.txt").write_text(self.prompt, encoding="utf-8")
        request = {
            "model": self.model,
            "role": "student",
            "proposer": False,
            "backend": "codex",
            "transport": "app-server",
            "access": self.setup.access,
            "goal": {"objective": self.objective, "mode": True},
            "output_schema": None,
            "requested_overrides": self.setup.overrides,
            "note": "Requested settings; managed policy can further restrict permissions.",
        }
        runtime.write_json(self.directory / "request.json", request)
        launch = {"command": self.setup.command, "cwd": str(self.workspace), "timeout_seconds": 0}
        runtime.write_json(self.directory / "launch.json", launch)
        self.stream = StreamLog(self.directory / "stdout.jsonl")

    def launch(self):
        environment = {**os.environ, "RUST_LOG": "error", "PYTHONDONTWRITEBYTECODE": "1"}
        try:
            self.server = appserver.AppServer(
                self.setup.command,
                cwd=self.workspace,
                env=environment,
                stderr_path=self.directory / "stderr.txt",
                log_path=self.directory / "appserver.jsonl",
                on_start=self.options.on_start,
            )
        except OSError as error:
            raise runtime.InfrastructureError(
                f"Cannot start the Codex app-server: {error}; see {self.directory}"
            ) from error

    def handshake(self):
        seconds = runtime.STARTUP_WATCHDOG or None
        try:
            result = self.server.request(
                "initialize", INITIALIZE, timeout=seconds, poll=self.check_stop
            )
        except TimeoutError as error:
            raise runtime.StartupStall(
                f"The CLI printed nothing within {seconds:g} s of its start (a startup stall); "
                f"see {self.directory}"
            ) from error
        except appserver.RpcError as error:
            raise self.rpc_failure(error) from error
        except appserver.ServerExited as error:
            raise self.process_exited(error) from error
        self.agent = result.get("userAgent")
        self.server.notify("initialized")

    def thread_params(self, resume=None):
        params = {
            "model": self.model["model"],
            "cwd": str(self.workspace),
            "runtimeWorkspaceRoots": [str(self.workspace)],
            **self.setup.sandbox_param,
            "approvalPolicy": "never",
            "config": thread_config(self.setup.overrides),
        }
        if resume:
            return {**params, "threadId": resume, "excludeTurns": True}
        return {**params, "ephemeral": False}  # a goal needs a thread that is saved

    def open_thread(self):
        result = self.resume() if self.options.resume_thread else None
        if result is None:
            result = self.request("thread/start", self.thread_params())
        thread = (result.get("thread") or {}).get("id")
        if not thread:
            raise PermanentError("Codex returned no thread id; inspect appserver.jsonl")
        self.thread_id = thread
        self.rollout = result["thread"].get("path")  # Codex's own record: `codex resume <id>`
        self.stream.event("thread.started", thread_id=thread, model=self.model["model"])
        self.save()
        self.call_hook(self.options.on_thread, thread)
        self.check_mcp()

    def resume(self):
        """thread/resume of the saved thread; None when Codex no longer has it."""
        saved = self.options.resume_thread

        def missing(error):
            return any(words in error.message.lower() for words in MISSING_THREAD)

        result = self.request("thread/resume", self.thread_params(saved), tolerate=missing)
        if result is None:
            self.warn(f"Thread {saved} is gone: a new thread starts instead")
            return None
        self.resumed = True
        return result

    def check_mcp(self):
        """Fail closed: an MCP server that is running would give the model a tool that is outside
        the sandbox. Every server must be reported as disabled (see config_overrides)."""
        params = {"threadId": self.thread_id, "detail": "toolsAndAuthOnly"}
        while True:
            listing = self.request("mcpServerStatus/list", params)
            for server in listing.get("data") or []:
                if server.get("runtimeStatus") != "disabled":
                    raise PermanentError(
                        "Codex used an unexpected tool setup: the MCP server "
                        f"{server.get('name')!r} is {server.get('runtimeStatus')}, not disabled; "
                        f"inspect {self.directory}"
                    )
            if not listing.get("nextCursor"):
                return
            params = {**params, "cursor": listing["nextCursor"]}

    # --- Requests to the server ------------------------------------------------------------

    def request(self, method, params, timeout=REQUEST_SECONDS, tolerate=None):
        """One request; the server's failures become the exceptions of run_goal's contract.
        `tolerate(error)` may accept an error answer: the result is then None."""
        try:
            return self.server.request(method, params, timeout=timeout, poll=self.check_stop)
        except appserver.RpcError as error:
            if tolerate is not None and tolerate(error):
                return None
            raise self.rpc_failure(error) from error
        except appserver.ServerExited as error:
            raise self.process_exited(error) from error
        except TimeoutError as error:
            raise runtime.InfrastructureError(
                f"The app-server did not answer {method} within {timeout:g} s; see {self.directory}"
            ) from error

    def rpc_failure(self, error):
        """The exception for an error answer to one of our requests."""
        if runtime.limit_words(error.message):
            return self.pause_run("usage_limit", error.message)
        if error.code in (-32600, -32601, -32602):  # invalid request, method or parameters
            return PermanentError(f"Codex refused {error.method}: {error.message}")
        return runtime.InfrastructureError(f"The app-server failed {error.method}: {error.message}")

    def process_exited(self, error):
        return runtime.InfrastructureError(f"Process exited {error.code}; see {self.directory}")

    def set_goal(self, **fields):
        result = self.request("thread/goal/set", {"threadId": self.thread_id, **fields})
        self.update_status((result.get("goal") or {}).get("status"))  # the answer, not a notice

    def start_turn(self, text):
        """A turn of our own: the goal is paused, the turn starts, the goal is set active. In this
        order (as tcs-prover does) Codex does not open a turn of its own first."""
        self.set_goal(objective=self.objective, status="paused")
        params = {
            "threadId": self.thread_id,
            "cwd": str(self.workspace),
            "input": [{"type": "text", "text": text}],
            "summary": self.summary,
        }
        started = self.request("turn/start", params)
        self.turn = (started.get("turn") or {}).get("id")
        if not self.turn:
            raise PermanentError("Codex returned no turn id; inspect appserver.jsonl")
        self.our_turns.add(self.turn)
        self.session_turns.add(self.turn)
        self.running, self.answers = True, []
        self.set_goal(status="active")

    def call_hook(self, hook, *arguments):
        """A callback of the caller; its failure must not stop the session (noted once)."""
        if hook is None:
            return
        try:
            hook(*arguments)
        except Exception as error:  # noqa: BLE001
            if not self.hook_failed:
                self.hook_failed = True
                self.warn(f"A callback failed: {error!r}")

    # --- The loop --------------------------------------------------------------------------

    def check_stop(self):
        """Raise when the run must pause (interrupt) or this call must end (cancel). Not while
        shutting down: the pause that follows a stop is made with the same requests."""
        interrupt, cancel = self.options.interrupt, self.options.cancel_event
        if self.closing:
            return
        if interrupt is not None and interrupt.is_set():
            reason = interrupt.reason() or {}
            kind, detail = reason.get("kind") or "stopped", reason.get("detail") or ""
            raise self.make_interruption(kind, detail)
        if cancel is not None and cancel.is_set():
            raise runtime.InfrastructureError(CANCELLED)

    def make_interruption(self, kind, detail):
        error = Interruption(kind, detail)
        error.thread_id = self.thread_id  # what the caller needs to resume this goal
        return error

    def pause_run(self, kind, detail):
        """An Interruption of this session. The run is asked to pause at once, so that the other
        sessions stop spending while this one shuts down."""
        if self.options.interrupt is not None:
            self.options.interrupt.request(kind, detail)
        return self.make_interruption(kind, detail)

    def loop(self):
        while True:
            self.check_stop()
            message = self.next_message()
            if message is None:
                self.when_quiet()
                continue
            self.handle(message)
            outcome = self.decide()
            if outcome is not None:
                return outcome

    def next_message(self):
        try:
            return self.server.next_message()
        except appserver.ServerExited as error:
            raise self.process_exited(error) from error

    def when_quiet(self):
        """Codex starts the next turn of an active goal by itself within moments. If nothing has
        happened for IDLE_RESTART_SECONDS, something is stuck: start a turn ourselves."""
        if not self.running and time.monotonic() - self.idle_since > IDLE_RESTART_SECONDS:
            self.start_turn(CONTINUE_TEXT)

    def decide(self):
        """After a message: the outcome when the goal is complete and answered; a turn of our own
        when the goal gave up or was completed without an answer (as tcs-prover does)."""
        if self.running:
            return None
        if self.finished():
            return self.outcome()
        if self.goal_status in ("blocked", "complete"):
            self.start_turn(CONTINUE_TEXT)
        return None

    def finished(self):
        return self.goal_status == "complete" and bool(self.answers)

    def outcome(self):
        return GoalOutcome(
            text=self.answers[-1],
            thread_id=self.thread_id,
            usage=self.meter.block(self.model),
            status=self.goal_status,
            turns=len(self.turn_records),
            seconds=round(time.monotonic() - self.started, 3),
        )

    # --- What the server tells us ------------------------------------------------------------

    def handle(self, message):
        if "id" in message and "method" in message:  # a request from the server, refused already
            self.refused.append({"method": message["method"], "id": message["id"]})
            self.stream.event("server.request", method=message["method"], answered="error")
            return
        params = message.get("params") or {}
        if params.get("threadId") not in (None, self.thread_id):
            return  # another thread of the server (there should be none)
        handlers = {
            "turn/started": self.on_turn_started,
            "turn/completed": self.on_turn_completed,
            "item/started": self.on_item_started,
            "item/completed": self.on_item_completed,
            "thread/goal/updated": self.on_goal_updated,
            "thread/tokenUsage/updated": self.on_token_usage,
            "thread/compacted": self.on_compacted,
            "account/rateLimits/updated": self.on_rate_limits,
            "error": self.on_error,
        }
        handler = handlers.get(message.get("method"))
        if handler is not None:
            handler(params)

    def on_turn_started(self, params):
        self.turn = (params.get("turn") or {}).get("id")
        self.running, self.answers = True, []
        self.session_turns.add(self.turn)
        trigger = "explicit" if self.turn in self.our_turns else "auto"
        self.stream.event("turn.started", turn_id=self.turn, trigger=trigger)
        self.turn_records[self.turn] = {"id": self.turn, "trigger": trigger, "at": time.time()}
        self.save()

    def on_turn_completed(self, params):
        turn = params.get("turn") or {}
        if turn.get("id") != self.turn:
            return  # the end of an older turn
        self.running, self.idle_since = False, time.monotonic()
        for item in turn.get("items") or []:
            self.collect(item)
        status = turn.get("status")
        record = self.turn_records.setdefault(self.turn, {"id": self.turn})
        record.update(ended=time.time(), status=status)
        if status == "completed":
            self.stream.event("turn.completed", turn_id=self.turn, usage=self.take_usage())
        elif status == "failed":
            self.fail_turn(turn.get("error"))
        else:  # interrupted
            self.stream.event("turn.interrupted", turn_id=self.turn)
            if not self.closing:
                raise runtime.InfrastructureError(f"Codex interrupted a turn; see {self.directory}")
        self.save()

    def fail_turn(self, error):
        if self.closing or self.finished():  # nothing left to fail: the goal is complete
            return
        raise self.failure(error)

    def on_error(self, params):
        error = params.get("error") or {}
        if params.get("willRetry"):  # Codex retries by itself: a note, not a failure
            text = classify(error)[2]
            self.warnings.append(text)
            self.stream.event("error", message=text)
        elif not self.closing and not self.finished():
            raise self.failure(error)

    def failure(self, error):
        """The exception for a turn that failed, after writing it in the CLI's way (an error event
        and turn.failed, with the CLI's own words, so the readers of an exec stream understand)."""
        kind, name, text = classify(error)
        self.running = False  # the turn is over: there is nothing to interrupt
        self.stream.event("error", message=text)
        self.stream.event("turn.failed", error={"message": text})
        if kind == "usage_limit":
            return self.pause_run("usage_limit", text)
        message = f"Codex failed: {name}: {text}"
        if kind == "transient":
            return runtime.InfrastructureError(message)
        if name in REFUSALS:
            message += " (the provider refused the request)"
        return PermanentError(f"{message}; trying again cannot fix this")

    def on_goal_updated(self, params):
        goal = params.get("goal") or {}
        status = goal.get("status")
        if status and status != self.reported:  # the server's own account of the goal's course
            self.reported = status
            self.statuses.append({"at": time.time(), "status": status})
            self.stream.event("goal.updated", status=status, tokens_used=goal.get("tokensUsed"))
            self.save()
        self.update_status(status)

    def update_status(self, status):
        """What the goal's status is now: from a notice or from the answer to a request of ours."""
        if not status:
            return
        self.goal_status = status
        if self.closing:  # shutting down: only the record matters now
            return
        if status == "usageLimited":
            raise self.pause_run("usage_limit", "Codex says the goal reached the usage limit")
        if status == "budgetLimited":
            raise PermanentError("Codex stopped the goal at its token budget (budgetLimited)")

    def on_token_usage(self, params):
        usage = params.get("tokenUsage") or {}
        ran_here = params.get("turnId") in self.session_turns
        if self.meter.update(usage.get("total"), usage.get("last"), ran_here):
            spent = dict(self.meter.spent)
            self.stream.event("usage.updated", thread_id=self.thread_id, usage=spent)
            self.call_hook(self.options.on_usage, self.meter.block(self.model))

    def take_usage(self):
        record = self.meter.take()
        self.records.append(record)
        return record

    def on_item_started(self, params):
        item = params.get("item") or {}
        self.check_item(item, "item.started")
        if item.get("type") == "commandExecution":
            self.stream.event("item.started", item=exec_item(item))

    def on_item_completed(self, params):
        item = params.get("item") or {}
        self.check_item(item, "item.completed")
        kind = item.get("type")
        if kind == "contextCompaction":
            self.compacted("item")
        elif kind == "userMessage":
            text = " ".join(part.get("text", "") for part in item.get("content") or [])
            text = shorten(text, INPUT_LIMIT)
            self.stream.event("turn.input", turn_id=params.get("turnId"), text=text)
        else:
            self.collect(item)
            self.stream.event("item.completed", item=exec_item(item))

    def check_item(self, item, event):
        """Fail closed on an item that is not the model thinking, answering or using its sandbox."""
        allowed = TOOL_ITEMS | QUIET_ITEMS
        if self.model.get("web_search", "live") == "disabled":
            allowed -= {"webSearch"}
        if not self.model.get("tools", True):  # no shell, no file edits (tools: false)
            allowed -= {"commandExecution", "fileChange"}
        if item.get("type") not in allowed:
            self.stream.event(event, item=exec_item(item))
            raise PermanentError("Codex used an unexpected tool; inspect stdout.jsonl")

    def collect(self, item):
        """Keep an answer of the model: the last one of the last turn is the call's result."""
        text = item.get("text")
        if (
            item.get("type") == "agentMessage"
            and item.get("phase") in (None, "final_answer")
            and isinstance(text, str)
            and text.strip()
        ):
            self.answers.append(text.encode("utf-8", "replace").decode("utf-8"))  # it is written

    def on_compacted(self, params):
        self.compacted("notice")

    def compacted(self, source):
        """Codex says a compaction happened as a notice and as an item: count it once."""
        self.compaction_counts[source] += 1
        total = max(self.compaction_counts.values())
        if total > self.compactions:
            self.compactions = total
            self.stream.event("context.compacted", turn_id=self.turn, count=total)

    def on_rate_limits(self, params):
        """The account's usage window: noted whenever its whole percent changes."""
        rate_limits = params.get("rateLimits") or {}
        used = (rate_limits.get("primary") or {}).get("usedPercent")
        if isinstance(used, (int, float)) and int(used) != self.percent:
            self.percent = int(used)
            self.stream.event("rate_limits", rate_limits=rate_limits)

    def warn(self, text):
        self.warnings.append(text)
        self.stream.event("warning", message=text)

    # --- The end ---------------------------------------------------------------------------

    def shut_down(self):
        """Leave the thread paused (so that it can be resumed), then kill the server and with it
        everything the model started."""
        self.closing = True
        if self.server is None:
            return
        if self.goal_status not in (None, "complete") and self.server.alive():
            self.pause()
        self.server.close()

    def pause(self):
        """Best effort, a few seconds at most: pause the goal, interrupt the running turn, and
        let the turn end so that its last token report arrives."""
        try:
            paused = {"threadId": self.thread_id, "status": "paused"}
            self.request("thread/goal/set", paused, PAUSE_SECONDS)
            if self.running and self.turn:
                interrupt = {"threadId": self.thread_id, "turnId": self.turn}
                self.request("turn/interrupt", interrupt, PAUSE_SECONDS)
                self.wait_for_turn_end()
        except Exception:  # noqa: BLE001, S110 -- the server is killed next either way
            pass

    def wait_for_turn_end(self):
        end = time.monotonic() + INTERRUPT_GRACE_SECONDS
        while self.running and time.monotonic() < end:
            message = self.server.next_message()
            if message is not None:
                self.handle(message)

    def save(self):
        """goal.json: what is needed to resume, and a record of the goal's course."""
        if self.thread_id is not None:
            runtime.write_json(self.directory / "goal.json", self.record())

    def record(self):
        return {
            "version": 1,
            "thread_id": self.thread_id,
            "rollout": self.rollout,
            "objective": self.objective,
            "mode": True,
            "status": self.goal_status,
            "statuses": self.statuses,
            "turns": list(self.turn_records.values()),
            "compactions": self.compactions,
            "resumed": self.resumed,
            "resumed_from": self.options.resumed_from,
            "model": self.model["model"],
            "server": self.agent,
            "tokens": dict(self.meter.spent),
            "ended": self.ending,
            "seconds": round(time.monotonic() - self.started, 3),
        }

    def write_records(self):
        """The files that say what the call cost and how it went: usage.json (the usage of every
        turn, and the rest), process.json, goal.json, warnings.json, the reasoning summaries."""
        self.stream.close()
        rest = self.meter.take()
        records = [*self.records, *([rest] if any(rest.values()) else [])]
        runtime.write_json(self.directory / "usage.json", records)
        code = self.server.process.returncode if self.server is not None else None
        process = {"elapsed_seconds": time.monotonic() - self.started, "exit_code": code}
        runtime.write_json(self.directory / "process.json", process)
        self.save()
        if self.warnings or self.refused:
            warnings = {"errors": self.warnings, "refused_requests": self.refused}
            runtime.write_json(self.directory / "warnings.json", warnings)
        runtime.record_reasoning(self.directory)


def run_goal(
    model,
    prompt,
    directory,
    workspace,
    *,
    access=None,
    sandbox=True,
    objective=None,
    cancel_event=None,
    interrupt=None,
    on_start=None,
    on_usage=None,
    on_thread=None,
    resume_thread=None,
    resumed_from=None,
):
    """Run one goal session to its end and return its GoalOutcome. See the top of this file."""
    if model.get("backend", "claude") != "codex":
        raise ValueError(runtime.GOAL_NEEDS_CODEX)
    directory, workspace = Path(directory).resolve(), Path(workspace).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    workspace.mkdir(parents=True, exist_ok=True)
    output = directory / "response.txt"
    if output.exists():
        raise runtime.InfrastructureError(f"Refusing to reuse model output: {output}")
    options = Options(
        cancel_event, interrupt, on_start, on_usage, on_thread, resume_thread, resumed_from
    )
    session = GoalSession(
        model,
        prompt,
        objective or objective_for(prompt),
        directory,
        workspace,
        make_setup(model, workspace, access, sandbox),
        options,
    )
    outcome = session.run()
    output.write_text(outcome.text, encoding="utf-8")
    return outcome
