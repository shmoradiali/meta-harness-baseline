"""Goal sessions: one `llm(prompt, goal=True)` call, run as a Codex goal through `codex app-server`.

A goal is a Codex feature: the model keeps working, turn after turn, until it marks the goal
complete and gives its final answer. This module starts one `codex app-server`, one persistent
thread and one goal, watches the events until the goal is complete, and keeps the books (tokens,
the call folder). Limits, pauses and retries are not decided here: they come from the caller.

Entry point (runtime.py imports this module inside the function that calls it, because this
module imports runtime at its top):

    outcome = run_goal(model, prompt, directory, workspace, *, texts, access=None, sandbox=True,
                       objective=None, cancel_event=None, interrupt=None, on_start=None,
                       on_usage=None, on_thread=None, resume_thread=None, resumed_from=None,
                       record=None, env=None)

  model         the base model's entry, the dict codex_once takes: command (the Codex command,
                a list), model, effort, reasoning_summary, web_search, tools, compact_tokens, env,
                fast and the price_* settings that turn tokens into weighted tokens, with the
                call's own options laid over it (runtime.with_call_options: llm(..., codex=...);
                their Codex settings come after every other one, in the flags and in the thread's
                config). Its timeout_seconds does not apply: a goal runs until it is complete
                (limits belong to the episode).
  prompt        the input of the first turn; the same for every attempt (prompt.txt)
  directory     the call folder (call-NNN); the files listed below are written there
  workspace     the working folder: the session's cwd and the only place it may write
  texts         a GoalTexts: the texts this module sends a goal of its own, and its two numbers,
                all from the workflow file (the step's goal_session and runner.goal_sessions):
                  objective_max_chars    the prompt is the goal's objective up to this length
                  long_prompt_objective  the objective of a longer prompt
                  resume                 the first turn of a resumed thread (the prompt is the
                                         objective)
                  resume_long_prompt     the same when it is not; "{prompt}" in it is replaced by
                                         the prompt, once
                  continue_text          a turn of our own when the goal is blocked, complete
                                         without an answer, or quiet for idle_restart_seconds
  access        a runtime.Access, and sandbox: as for codex_once. The permission profile of a base
                model (runtime.BASE_PROFILE, mh_base_model) is defined on the app-server's command
                line exactly as for an exec call, so a goal session sees what an exec call sees.
  objective     the goal's text; default objective_for(prompt, texts)
  cancel_event  a threading.Event. When set, the session pauses the goal, interrupts the turn,
                kills the server and raises InfrastructureError("Evaluation cancelled") (a few
                seconds at most)
  interrupt     the pause of the whole run: runtime.INTERRUPT (a runtime.Interrupt). When it
                is set, the session stops as above and raises runtime.Interruption(kind, detail)
                with a thread_id attribute added. A session that meets the usage limit, or a
                safety guard below, calls interrupt.request itself, so the other sessions stop at
                once. Without this argument nothing pauses a session.
  on_start      on_start(process): the app-server's Popen, for the RAM tracker
  on_usage      on_usage(tokens): every time the session has spent more, with what this call
                spent so far in the repo's categories: runtime.tokens_block(...), i.e. fresh_input,
                cached_input, cache_write, output, reasoning, total and weighted (weighted with the
                price_* ratios of `model`; this is what the problem's token limit counts)
  on_thread     on_thread(thread_id): once, as soon as the thread exists, so it can be saved
  resume_thread a thread id from an earlier attempt: the session resumes that thread (and
                says so to the model) instead of starting a new one. If Codex no longer has the
                thread, or the saved id is not one, a new one starts, with a warning.
                resumed_from names the earlier call (goal.json only).
  record        more fields for request.json (runtime: kind, step, model_name, hidden)
  env           more variables of the server's environment (runtime: the episode's MH_EPISODE,
                and TMPDIR, the episode's temp folder, which Access.temp grants)

Returns a GoalOutcome: text (the final answer), thread_id, usage (the same tokens block),
status (the goal's last status, "complete"), turns, seconds. It never returns early. It raises:

  Interruption (runtime.Interruption, with .thread_id)   the whole run should pause and be
      resumed later: the usage limit is reached (kind "usage_limit", at once, no waiting), a
      safety guard found what only a person can fix (kind "blocked", see below), or `interrupt`
      was set
  runtime.StartupStall                   the handshake took longer than runtime.STARTUP_WATCHDOG
  runtime.InfrastructureError            a transient failure (the provider, the network, the
      server crashed): the caller may retry after a wait, with resume_thread=thread_id_of(directory)
  goal.PermanentError (a runtime.PermanentError)   trying again cannot help: the provider refused
      the request, the context window or a budget is exhausted ...
In every case the goal is left paused and the server is gone, with everything below it and every
process that carries the session's MH_CALL (runtime.end_of_call: Codex starts each command in a
session of its own, which the server's process group does not hold).

The safety guards. `codex exec` is started with --ignore-user-config and --ignore-rules; an
app-server cannot be, so a goal session checks what would open its sandbox, and when it finds
something the session does not run and the whole run pauses (kind "blocked", SPEC_v2_UPDATES U3)
with a message that says what was found and how to fix it; Continue then tries again: a .codex
folder in the working folder, the user's Codex exec-policy rules (rules/*.rules of the Codex home
the server reads), a sandbox the server reports other than the one asked for (another permission
profile, or a network not asked for), and an MCP server that is not disabled. A saved thread id
that is not an id, and an item that is not one of the model's own tools, are warnings
(warnings.json, and runtime.WARN): a new thread starts, and the session goes on.

The call folder has the files of an exec call: prompt.txt, request.json ("transport":
"app-server" and "goal": {"objective", "mode"} added), launch.json, stdout.jsonl, stderr.txt,
process.json, error.json (on failure), usage.json, response.txt, reasoning.json/md, warnings.json
(if any); and goal.json (thread id and Codex's own rollout file of it, objective, goal statuses,
turns, compactions, tokens, resumed_from), turns.jsonl (the full input of every turn: one JSON
object per line, {"at", "turn_id", "trigger" ("explicit": ours, "auto": Codex's own), "source"
("prompt", "resume", "continue", or "codex" for an input Codex echoed in a turn of its own),
"text"}), appserver.jsonl (every message to and from the server; appserver.LOG_LIMIT cuts a
huge one) and rollout.jsonl (Codex's own session file of the thread, copied when the session
ends, however it ends: runtime.keep_rollout). A call with options of its own also has
base_instructions.md (its base instructions, which model_instructions_file names), and
request.json its call_options, applied_settings and call_option_notes.

stdout.jsonl is written in the dialect of `codex exec --json` (thread.started, turn.started,
item.completed with agent_message / reasoning / command_execution / file_change / web_search,
turn.completed, error, turn.failed), so runtime.usage_of, record_reasoning, usage_limit and
ui/ledger.py read it unchanged. New events: usage.updated (what the call spent so far, exact),
turn.input (a turn's input, cut to INPUT_LIMIT characters: turns.jsonl has it whole), goal.updated,
context.compacted, rate_limits, turn.interrupted, server.request, warning. turn.completed's usage is
what was spent since the previous turn.completed; usage.json holds the same records plus the rest
(what a turn that did not complete had spent). thread.started also has the model and service_tier,
the tier the server answered for the thread ("priority" when the model's fast is true; another one
is a warning).

Sub-agents. A model with sub_agents: true (runtime.codex_sub_agents) gets runner.codex_sub_agents
after runner.codex_settings (runtime.sub_agent_settings), as -c flags and in the thread's config
as nested tables (thread_config). Each sub-agent is a thread of the same server (Codex 0.160.0):
the session's thread shows its subAgentActivity items (started, interacted, interrupted,
completed) and the collabAgentToolCall of a wait, and the sub-agent's own thread sends its turns,
items, token reports and errors, which are not the session's (only a sub-agent at the usage limit
pauses the run, as the session's thread would; its session file can tell it too). Its tokens count
for the call: usage.updated, on_usage and the outcome hold what the session's thread and every
sub-agent reported; once the server is gone the sub-agents' session files are read too
(count_sub_agents: per sub-agent the larger count wins), since a report comes only after a
request's tool calls end; turn.completed holds the session's thread alone;
usage.json has one more record per sub-agent that spent tokens (runtime.sub_agent_record: the
counts and "sub_agent": {thread_id, agent_path, parent_thread_id, model, effort}); goal.json
lists the sub-agents ("sub_agents"). A message with delivery "async" (a question to the user) is
never the answer (collect).
"""

import copy
import json
import os
import re
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path

import appserver
import runtime

PROFILE = runtime.BASE_PROFILE  # the permission profile of a base model, as for exec
CANCELLED = "Evaluation cancelled"  # the message of a cancelled call, as for an exec call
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
# What the model may do: think, answer, run commands, change files, search the web, keep a plan,
# and with sub_agents: true use Codex's sub-agents (SUB_AGENT_ITEMS below).
# Anything else (an MCP tool, a dynamic tool, a subagent ...) is a warning: its item is written to
# stdout.jsonl, and the session goes on (SPEC 7.2 row 53). The other items are not tools that
# reach anything: two echo what we said and what Codex did to the context, and `sleep` (the
# sleep_tool feature, on by default) only waits for a background command. `codex exec` does not
# report it, so it is no warning either. (If a Codex version sends another harmless item, add it
# there.)
TOOL_ITEMS = {"agentMessage", "reasoning", "commandExecution", "fileChange", "webSearch", "plan"}
QUIET_ITEMS = {"userMessage", "contextCompaction", "sleep"}
# The items of Codex's sub-agents (a model with sub_agents: true: runtime.codex_sub_agents), as
# Codex 0.160.0 sends them on the thread of the agent that uses its collaboration tools (the
# session's, or a sub-agent's for its own sub-agents): subAgentActivity when it starts, speaks to,
# interrupts or hears the end of a sub-agent (spawn_agent, send_message, followup_task,
# interrupt_agent), collabAgentToolCall for wait_agent (list_agents sends none). A sub-agent's own
# items, turns and token reports come on the sub-agent's thread (on_sub_agent).
SUB_AGENT_ITEMS = {"collabAgentToolCall", "subAgentActivity"}
# Failures that trying again cannot fix; the others are transient ("when in doubt, retry").
PERMANENT_ERRORS = {
    "badRequest",
    "cyberPolicy",
    "misalignmentPolicyViolation",
    "tooManyDenials",
    "sandboxError",
    "contextWindowExceeded",
    "sessionBudgetExceeded",
}
REFUSALS = {"badRequest", "cyberPolicy", "misalignmentPolicyViolation"}
# Logged out, or signed in to another account: nothing is wrong with the request. The whole run
# pauses at once (the thread is saved) and goes on when the user has signed in and resumed.
LOGIN_WORDS = ("logged out", "sign in again", "signed in to another account", "log in again")
# The words of the server's error when the thread to resume is not there. Only those: a transient
# failure ("service unavailable") must not make the session start a new thread, which would give
# up everything paid for so far and pay again.
MISSING_THREAD = (
    "not found",
    "unknown thread",
    "does not exist",
    "no rollout",
    "failed to load rollout",
    "could not find",
)
# A saved thread id comes from a file (state.json) that a person may have edited: only a plain id
# is sent to the server. (Codex's are UUIDs; the stand-ins of the tests use words and digits.)
THREAD_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,99}")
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


class PermanentError(runtime.PermanentError):
    """A failure of a goal session that trying again cannot fix."""


@dataclass(frozen=True)
class GoalTexts:
    """What a goal session is told by this module, and its two numbers: the workflow file's texts
    (the step's goal_session: long_prompt_objective, resume, resume_long_prompt, continue) and
    runner.goal_sessions (objective_max_chars, idle_restart_seconds). See the top of this file."""

    objective_max_chars: int
    long_prompt_objective: str
    resume: str
    resume_long_prompt: str
    continue_text: str
    idle_restart_seconds: float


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
    record: object = None
    env: object = None


@dataclass
class Setup:
    """How the app-server is launched and what its threads are told."""

    command: list
    overrides: dict  # the -c settings (for request.json)
    sandbox_param: dict  # a thread parameter: {"permissions": ...} or {"sandbox": ...}
    access: dict  # the access record of request.json
    thread: dict | None = None  # a call's own settings (runtime.call_settings): thread_config's own
    records: dict | None = None  # what request.json keeps of them (applied_settings, notes)


def objective_for(prompt, texts):
    """The goal's objective: the prompt itself when it has at most texts.objective_max_chars
    characters (the server refuses more than 4000), else texts.long_prompt_objective."""
    return prompt if len(prompt) <= texts.objective_max_chars else texts.long_prompt_objective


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


def provider_route(command, environment):
    """Where a Codex server started with this command and environment sends its model requests,
    as far as can be told before it starts (launch.json "route"): an openai_base_url on the
    command line (-c), else OPENAI_BASE_URL in its environment, else the openai_base_url of the
    Codex home's config.toml (CODEX_HOME, default ~/.codex: the app-server reads that config),
    else Codex's own endpoint (None). A model_provider other than openai is named as well. The
    token profile lists every call's route: calls that went different ways (a proxy switched on
    in the middle of a run) are not one measurement."""
    command = command or []
    overrides = {}
    for index, argument in enumerate(command or []):
        value = None
        if argument in ("-c", "--config") and index + 1 < len(command):
            value = command[index + 1]
        elif isinstance(argument, str) and argument.startswith("--config="):
            value = argument.split("=", 1)[1]
        elif isinstance(argument, str) and argument.startswith("-c") and len(argument) > 2:
            value = argument[2:]
        if isinstance(value, str) and "=" in value:
            key, _, literal = value.partition("=")
            try:
                overrides[key.strip()] = tomllib.loads(f"value = {literal.strip()}")["value"]
            except (ValueError, KeyError):
                overrides[key.strip()] = literal.strip().strip("\"'")
    user_home = Path(environment.get("HOME") or Path.home())
    configured_home = environment.get("CODEX_HOME")
    if configured_home == "~" or (configured_home or "").startswith("~/"):
        home = user_home / configured_home[2:]
    else:
        home = Path(configured_home).expanduser() if configured_home else user_home / ".codex"
    try:
        config = ({} if "--ignore-user-config" in command else
                  tomllib.loads((home / "config.toml").read_text(encoding="utf-8")))
    except (OSError, ValueError):
        config = {}
    provider = overrides.get("model_provider", config.get("model_provider"))
    provider = provider if isinstance(provider, str) and provider else "openai"
    route = {"provider": provider, "openai_base_url": None, "from": "built-in"}
    supplied = table(overrides, "model_providers").get(provider)
    explicit = supplied.get("base_url") if isinstance(supplied, dict) else None
    if provider != "openai" or isinstance(explicit, str):
        providers = config.get("model_providers")
        configured = providers.get(provider) if isinstance(providers, dict) else None
        base = configured.get("base_url") if isinstance(configured, dict) else None
        if isinstance(explicit, str):
            base = explicit
        route.update({"openai_base_url": base if isinstance(base, str) else None,
                      "from": "command" if isinstance(explicit, str) else "config.toml"})
        return route
    for value, origin in ((overrides.get("openai_base_url"), "command"),
                          (environment.get("OPENAI_BASE_URL"), "environment"),
                          (config.get("openai_base_url"), "config.toml")):
        if isinstance(value, str) and value.strip():
            route.update({"openai_base_url": value.strip(), "from": origin})
            break
    return route


def rule_files(codex_home):
    """The exec policy files of a Codex home (rules/*.rules) that hold a rule, not only comments."""
    if not isinstance(codex_home, str) or not codex_home:
        return []  # a server that names no home (a stand-in) loads no rules
    found = []
    for path in sorted(Path(codex_home, "rules").glob("*.rules")):
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            found.append(path)  # not readable here, but Codex may read it
            continue
        if any(line.strip() and not line.strip().startswith("#") for line in lines):
            found.append(path)
    return found


def flags(settings):
    """-c flags for {key: value} settings."""
    return [
        part
        for key, value in settings.items()
        for part in ("-c", f"{key}={runtime.toml_value(value)}")
    ]


def config_overrides(model, directory=None):
    """The settings of an exec call (codex_once), as -c flags of the app-server. The user's own
    config cannot be left out (there is no --ignore-user-config): its notify hook is emptied here,
    its MCP servers are disabled one by one in make_setup. Each goal session starts its own
    app-server for its own model, so a model with sub_agents: true gets Codex's sub-agents
    (runner.codex_sub_agents, runtime.sub_agent_settings) for its sessions alone; the thread's
    config gets them too (thread_config), and only there do they reach the thread. As in an exec
    call, a call's own options (llm(..., codex=...): runtime.call_settings, `directory` being the
    call folder) come after every other setting, and the settings they may never change are set
    again after them (runtime.PROTECTED_GOAL)."""
    overrides = {
        "approval_policy": "never",
        "check_for_update_on_startup": False,
        "features.shell_tool": model.get("tools", True),  # as for exec: the shell comes with tools
        **runtime.CODEX_TRIMS,
        **runtime.sub_agent_settings(model),  # as for exec: after runner.codex_settings, to win
        "notify": [],
        "web_search": model.get("web_search", "live"),
        "model_reasoning_effort": model["effort"],
        "model_reasoning_summary": model.get("reasoning_summary", "auto"),
        "hide_agent_reasoning": False,
    }
    api = runtime.api_route(model)  # as for exec: an api_key instead of the Codex login
    if api is not None:
        overrides["model_provider"] = runtime.API_PROVIDER
        overrides[f"model_providers.{runtime.API_PROVIDER}"] = api.definition()
        overrides.update(api.settings())
    if runtime.fast_mode(model):  # as for exec: the model's fast is the service tier Fast
        overrides["service_tier"] = runtime.CODEX_FAST_TIER
    if (model.get("compact_tokens") or 0) > 0:
        overrides["model_auto_compact_token_limit"] = model["compact_tokens"]
    own, _ = runtime.call_settings(model, directory)
    if own:
        overrides.update(own)
        overrides.update(copy.deepcopy(runtime.PROTECTED_GOAL))
    if api is not None:  # as for exec: no *KEY* variable reaches the commands, set last
        overrides.pop(runtime.API_SCRUB, None)
        overrides[runtime.API_SCRUB] = False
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


def make_setup(model, workspace, access, sandbox, directory=None):
    """The server's command line and what its threads are told. `directory`: the call folder,
    where a call's own base instructions are written (runtime.write_call_files)."""
    overrides = config_overrides(model, directory)
    own, records = runtime.call_settings(model, directory)
    if own and directory is not None:
        runtime.write_call_files(model, directory)
    sandbox_flags, sandbox_param, record = sandbox_setup(model, workspace, access, sandbox)
    # A thread's own config does not stop the user's MCP servers; disabling each one does.
    disabled = {
        f"mcp_servers.{runtime.toml_key(name)}.enabled": False for name in mcp_server_names()
    }
    command = [*model["command"], "app-server", *flags(overrides), *sandbox_flags]
    command += [*flags(disabled), "--enable", "goals"]
    requested = access.describe() if access else None
    return Setup(command, overrides, sandbox_param, {**record, "requested": requested},
                 own or None, records or None)


def table(overrides, name):
    """The settings of the table `name` in the -c overrides, as one table: those written
    `name.<key>`, and a mapping given to `name` itself (runner.codex_settings may write
    `features: {multi_agent: false}`). A key with dots in it becomes a table of its own
    ({"multi_agent_v2.hint": x} is {"multi_agent_v2": {"hint": x}}): a dotted key inside a table is
    refused by Codex 0.160.0 (thread/start: "invalid type: string ..., expected a boolean in
    `features`"). Tables that meet are merged; where two values meet, the later one wins, as a
    later -c flag does."""
    prefix = f"{name}."
    found = {}
    for key, value in overrides.items():
        if key == name and isinstance(value, dict):
            for inner, item in value.items():
                put(found, str(inner), item)
        elif key.startswith(prefix):
            put(found, key[len(prefix) :], value)
    return found


def put(table_, dotted, value):
    """Set a dotted key in a nested table (see table)."""
    *heads, last = dotted.split(".")
    for head in heads:
        if not isinstance(table_.get(head), dict):
            table_[head] = {}
        table_ = table_[head]
    if isinstance(value, dict):
        if not isinstance(table_.get(last), dict):
            table_[last] = {}
        for inner, item in value.items():
            put(table_[last], str(inner), item)
    else:
        table_[last] = copy.deepcopy(value)


def thread_config(overrides, own=None):
    """The thread's own config. Codex replaces whole tables here, so features and agents carry
    every setting of theirs from the -c settings (runner.codex_settings, and runner.codex_sub_agents
    for a model with sub_agents: true; the flags alone would be dropped: Codex 0.160.0 then offers
    no sub-agent, or drops the mode text). A call's own settings (`own`: runtime.call_settings,
    llm(..., codex=...)) are mirrored here as they are in the flags: a setting of a table by its
    whole table (tools.web_search.context_size: the tools table with every tools.* setting of the
    flags, runner.codex_settings' tools.update_plan.enabled among them), any other one as it is.
    Fixed, whatever `own` says: features.goals = true, notify = [] and include_apps_instructions =
    false (the workflow file's RUNNER comment and README list them)."""
    config = {
        "model_reasoning_effort": overrides["model_reasoning_effort"],
        "model_reasoning_summary": overrides["model_reasoning_summary"],
        "web_search": overrides["web_search"],
        "features": {**table(overrides, "features"), "goals": True},
    }
    agents = table(overrides, "agents")
    if agents:
        config["agents"] = agents
    config.update(notify=[], include_apps_instructions=False)
    if "model_auto_compact_token_limit" in overrides:
        config["model_auto_compact_token_limit"] = overrides["model_auto_compact_token_limit"]
    if "service_tier" in overrides:  # the model's fast: the thread's tier, as the flag's
        config["service_tier"] = overrides["service_tier"]
    for key in own or {}:
        head = key.split(".")[0]
        if "." in key:
            config[head] = table(overrides, head) if head != "features" else config["features"]
        else:
            config[key] = copy.deepcopy(overrides.get(key, own[key]))
    if own:
        config["features"]["goals"] = True
        config.update(notify=[], include_apps_instructions=False)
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
        self.earlier = None  # a resumed thread: the total its earlier session last heard
        self.reported = None  # last live report, before any shutdown recovery
        self.earlier_reported = None  # earlier call's last live report (may precede recovered usage)

    def update(self, total, last, ran_here):
        """Take one report; True when the session spent something new. `ran_here` says that the
        report is about a turn of this session: a report before that (the server may repeat the
        total of an earlier session when it resumes a thread) only sets the starting point, and
        so does a first report that repeats exactly the saved earlier total (`earlier`,
        GoalSession.seed_meter), even with a turn of this session. When that baseline is known,
        all growth since it counts, including requests whose individual notification was lost."""
        total, last = counts(total), counts(last)
        if not any(total.values()):  # a marker without usage
            return False
        self.reported = dict(total)
        baselines = [value for value in (self.earlier, self.earlier_reported)
                     if value is not None]
        if self.seen is None:
            if not ran_here or total in baselines:
                self.seen = total
                return False
            # The total before this request (a new thread: nothing; a resumed one: its history).
            inferred = {key: max(total[key] - last[key], 0) for key in total}
            if inferred in baselines:
                self.seen = inferred
                self.earlier = dict(inferred)
            elif self.earlier is not None and all(total[key] >= self.earlier[key] for key in total):
                self.seen = dict(self.earlier)
            else:
                # The resumed thread can rebase its counters. A smaller first total is not
                # wholly new spending: infer its baseline from the reported last request.
                self.seen = {key: max(total[key] - last[key], 0) for key in total}
                self.earlier = dict(self.seen)
        elif not any(self.spent.values()) and total != self.seen:
            # An initial stale replay may precede continuation from either the old live
            # counter or the recovered counter. The first new request identifies which one.
            inferred = {key: max(total[key] - last[key], 0) for key in total}
            if inferred in baselines:
                self.seen = inferred
                self.earlier = dict(inferred)
        if any(total[key] < self.seen[key] for key in total):  # the counts started again
            self.seen = counts(None)
            self.earlier = counts(None)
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
        return block_of(self.spent, model)


def reported_total(path, thread):
    """The last running total of `thread` that a server reported in an appserver.jsonl (the
    session of an earlier call of the thread), named as counts names it; None when there is none."""
    found = None
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            for line in stream:
                if "thread/tokenUsage/updated" not in line:
                    continue  # a long session's log is large: only these lines matter
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(record, dict) or record.get("dir") != "in":
                    continue
                message = record.get("msg")
                if not isinstance(message, dict):
                    continue
                params = message.get("params") if isinstance(message.get("params"), dict) else {}
                if (message.get("method") != "thread/tokenUsage/updated"
                        or params.get("threadId") != thread):
                    continue
                usage = params.get("tokenUsage") if isinstance(params.get("tokenUsage"),
                                                               dict) else {}
                total = counts(usage.get("total"))
                if any(total.values()):
                    found = total
    except OSError:
        return None
    return found


def previous_total(directory, thread, *, reported=False):
    """The saved baseline of a resumed thread, crossing retries that reported no usage.

    A goal's thread_total includes usage recovered from its rollout on shutdown. Older records
    fall back to the app-server reports. A connection failure before thread/resume may leave
    only request.json; follow its resumed_from without allowing paths outside the call folders.
    """
    directory, seen = Path(directory), set()
    while directory not in seen:
        seen.add(directory)
        try:
            record = runtime.read_json(directory / "goal.json")
        except (OSError, ValueError):
            record = {}
        if not isinstance(record, dict):
            record = {}
        if record.get("thread_id") not in (None, thread):
            return None
        saved = record.get("reported_thread_total" if reported else "thread_total")
        if isinstance(saved, dict):
            return {key: runtime.count(saved.get(key)) for key in runtime.SUB_AGENT_KEYS}
        total = reported_total(directory / "appserver.jsonl", thread)
        if total is not None:
            return total
        earlier = record.get("resumed_from")
        if not earlier:
            try:
                request = runtime.read_json(directory / "request.json")
            except (OSError, ValueError):
                request = {}
            earlier = request.get("resumed_from") if isinstance(request, dict) else None
        if not isinstance(earlier, str) or not THREAD_ID.fullmatch(earlier):
            return None
        directory = directory.parent / earlier
    return None


def block_of(spent, model):
    """Counts named as `codex exec --json` names them, as runtime.tokens_block gives them."""
    usage = {
        "input": spent["input_tokens"],
        "cached": spent["cached_input_tokens"],
        "cache_write": spent["cache_write_input_tokens"],
        "output": spent["output_tokens"],
        "reasoning": spent["reasoning_output_tokens"],
    }
    return runtime.tokens_block(usage, model)


class SubAgent:
    """A sub-agent of the session: a thread of the same server that the session's thread (or
    another sub-agent) started. Its place in the tree of agents, the turns it began during this
    session, and what it spent then (a Meter of its own: a sub-agent of an earlier call, spoken to
    again after a resume, reports a total that holds what it spent before). Its model, its effort
    and what its session file shows come from the file, once the server is gone."""

    def __init__(self, thread):
        self.thread = thread
        self.parent = None  # the thread that started it, when an item said so
        self.path = None  # its agent path ("/root/helper")
        self.spawned = False  # started during this session: every report of it is new
        self.turns = set()
        self.meter = Meter()
        self.model = self.effort = None
        self.counted = None  # what its session file holds of this session, when it was read

    def spent(self):
        """What it spent: its token reports, or its session file where that holds more (a report
        comes only after the request's tool calls end, so the last one may never have come)."""
        live, found = self.meter.spent, self.counted
        if found and sum(found.values()) > sum(live.values()):
            return dict(found)
        return dict(live)

    def record(self):
        """Its record in usage.json: the counts, and which agent spent them (runtime's form)."""
        about = {"path": self.path, "parent": self.parent, "model": self.model,
                 "effort": self.effort, "spent": self.spent()}
        return runtime.sub_agent_record(self.thread, about)

    def summary(self):
        """Its entry in goal.json's sub_agents."""
        return {
            "thread_id": self.thread,
            "parent_thread_id": self.parent,
            "agent_path": self.path,
            "model": self.model,
            "effort": self.effort,
            "tokens": self.spent(),
            "reported": dict(self.meter.spent),
        }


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
    if name == "unauthorized" or any(words in text.lower() for words in LOGIN_WORDS):
        return "usage_limit", name, "Codex is signed out: " + text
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

    def __init__(self, model, prompt, objective, directory, workspace, setup, options, texts):
        self.model = model
        self.prompt = prompt
        self.objective = objective
        self.directory = directory
        self.workspace = workspace
        self.setup = setup
        self.options = options
        self.texts = texts  # the GoalTexts this session sends of its own
        self.summary = model.get("reasoning_summary", "auto")
        # The server and the thread: set as the session starts.
        self.server = None  # the appserver.AppServer
        self.stream = None  # the StreamLog of stdout.jsonl
        self.thread_id = None
        self.agent = None  # the server's user agent (goal.json)
        self.rollout = None  # Codex's own file of the thread
        self.resumed = False  # the thread was started by an earlier session
        # The goal.
        self.goal_status = None  # the goal's status now: from a notice or from one of our requests
        self.logged_status = None  # the last status written to the log (a repeat is not logged)
        self.statuses = []  # the log: [{at, status}], notices only
        # The turns.
        self.turn = None  # the turn now (or the last one) ...
        self.running = False  # ... whether it is running ...
        self.answers = []  # ... and the answers of the model in it
        self.our_turns = set()  # the turns we started; any other turn Codex started itself
        self.session_turns = set()  # the turns of this session
        self.turn_records = {}
        # The books.
        self.meter = Meter()  # what the session's thread spent
        self.records = []  # what each turn that ended spent
        self.agents = {}  # the sub-agents (other threads of the server): thread id -> SubAgent
        self.compaction_counts = {"notice": 0, "item": 0}
        self.compactions = 0
        self.percent = None  # the last whole percent of the account's window written
        self.warnings = []
        self.retries = []  # Codex's notices that it tries a request again by itself (willRetry)
        self.unexpected = []  # the kinds of item the model used that are not its tools
        self.findings = []  # the warnings that also go to runtime.WARN
        self.refused = []  # the requests of the server that were refused
        self.hook_failed = False
        self.codex_home = None  # the Codex home the server reads (its answer to initialize)
        self.tag = runtime.new_tag()  # MH_CALL of the server and of everything it starts
        # The clock and the end.
        self.started = time.monotonic()
        self.began = time.time()  # the wall clock of the start: Codex's session files are dated
        self.idle_since = self.started  # since when nothing happened (see when_quiet)
        self.ending = "running"
        self.closing = False  # the shutdown has begun: nothing stops or fails the session now

    def run(self):
        self.write_inputs()
        outcome = None
        try:
            self.check_stop()
            self.launch()
            self.handshake()
            self.open_thread()
            if self.resumed:
                self.start_turn(self.resume_text(), "resume")
            else:
                self.start_turn(self.prompt, "prompt")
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
            try:
                self.shut_down()
            finally:  # what the call spent is recorded even when the shutdown was cut short
                try:
                    self.write_records()
                    if outcome is not None:  # the sub-agents' session files may have held more
                        outcome.usage = block_of(self.spent(), self.model)
                finally:
                    self.keep_rollout()

    # --- Start ---------------------------------------------------------------------------

    def environment(self):
        """What is added to the server's environment (runtime.cli_environment, the part of
        run.py's own a CLI gets): quiet logs, no bytecode files, the model's env (a workflow
        file's models.<name>.env), the caller's (Options.env: the episode's tag and temp folder)
        and the tags (runtime.process_tags, with MH_CALL of this session). The model's shell_env
        too: its commands inherit the server's environment. Never an api_key (launch adds it)."""
        return {
            "RUST_LOG": "error",
            "PYTHONDONTWRITEBYTECODE": "1",
            **runtime.text_values(self.model.get("env")),
            **runtime.text_values(self.model.get("shell_env")),
            **runtime.text_values(self.options.env),
            **runtime.process_tags(call=self.tag),
        }

    def write_inputs(self):
        """The records of what this call asked for: the same files as an exec call."""
        (self.directory / "prompt.txt").write_text(self.prompt, encoding="utf-8")
        record = self.options.record or {}
        request = {
            "model": runtime.recorded_model(self.model),
            "kind": record.get("kind", "base_model"),
            "step": record.get("step", ""),
            "model_name": record.get("model_name", ""),
            "backend": "codex",
            "cli_path": runtime.cli_path(self.model["command"]),
            "fast": runtime.fast_mode(self.model),
            "sub_agents": runtime.codex_sub_agents(self.model),
            "sub_agent_settings": runtime.sub_agent_settings(self.model) or None,
            "transport": "app-server",
            "access": self.setup.access,
            "hidden": record.get("hidden", []),
            "goal": {"objective": self.objective, "mode": True},
            "output_schema": None,
            "environment": self.environment(),
            "resumed_from": self.options.resumed_from,
            "requested_overrides": self.setup.overrides,
            "note": "Requested settings; managed policy can further restrict permissions.",
            **record,
            **(self.setup.records or {}),  # a call's own options: the settings they set
        }
        runtime.write_json(self.directory / "request.json", request)
        route = provider_route(self.setup.command,
                               {**runtime.cli_environment(), **self.environment()})
        launch = {"command": self.setup.command, "cwd": str(self.workspace), "timeout_seconds": 0,
                  "tag": self.tag, "route": route}
        runtime.write_json(self.directory / "launch.json", launch)
        self.stream = StreamLog(self.directory / "stdout.jsonl")

    def guard(self, message):
        """A safety guard found what only a person can fix: the session does not run, and the
        whole run pauses (kind "blocked") with the message; Continue tries again."""
        return self.pause_run("blocked", message)

    def check_project_folder(self):
        """A `.codex` folder in the working folder would be read by Codex as the settings of a
        project (rules, hooks, MCP servers ...) when the user trusts the repository this run
        folder lies in; `codex exec` ignores that trust. Only the model can have made one (before
        a pause), and what it holds would apply outside the sandbox: the session does not start."""
        folder = self.workspace / ".codex"
        if folder.exists():
            raise self.guard(
                f"The goal session did not start: its working folder has a .codex folder "
                f"({folder}), which Codex would read as project settings (rules, hooks, MCP "
                "servers) that apply outside the sandbox; only the model can have made it. Remove "
                "that folder, then Continue."
            )

    def launch(self):
        self.check_project_folder()
        environment = {**runtime.cli_environment(), **self.environment()}
        api = runtime.api_route(self.model)
        if api is not None:  # the key only here: request.json keeps environment() without it
            environment[runtime.API_KEY_VARIABLE] = api.key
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
        self.codex_home = result.get("codexHome")
        self.check_rules(self.codex_home)
        self.server.notify("initialized")

    def config_file(self):
        """The user's Codex config, as the server reads it (for the guards' messages)."""
        home = self.codex_home or os.environ.get("CODEX_HOME") or Path.home() / ".codex"
        return Path(home) / "config.toml"

    def check_rules(self, codex_home):
        """The user's exec policy rules stop the session. `codex exec` is started with
        --ignore-rules; `codex app-server` has no such option, and a command that a rule allows
        runs outside the sandbox (that is what a rule is for). The home is the one the server says
        it reads."""
        found = rule_files(codex_home)
        if found:
            names = ", ".join(str(path) for path in found)
            raise self.guard(
                f"The goal session did not start: Codex would apply your exec-policy rules to it "
                f"({names}), and a command that a rule allows runs outside the sandbox (`codex "
                "app-server` cannot ignore rules as `codex exec --ignore-rules` does). Move these "
                f"files out of {Path(codex_home) / 'rules'} (or rename them, for example to "
                "default.rules.mh-off), then Continue."
            )

    def thread_params(self, resume=None):
        params = {
            "model": self.model["model"],
            "cwd": str(self.workspace),
            "runtimeWorkspaceRoots": [str(self.workspace)],
            **self.setup.sandbox_param,
            "approvalPolicy": "never",
            "config": thread_config(self.setup.overrides, self.setup.thread),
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
        if self.resumed:
            self.seed_meter()
        else:
            self.meter.earlier = counts(None)  # a new thread has no pre-call spending
        self.rollout = result["thread"].get("path")  # Codex's own record: `codex resume <id>`
        tier = result.get("serviceTier")  # the service tier Codex runs the thread in
        self.stream.event(
            "thread.started", thread_id=thread, model=self.model["model"], service_tier=tier
        )
        self.check_tier(tier)
        self.save()
        self.call_hook(self.options.on_thread, thread)
        self.check_sandbox(result)
        self.check_mcp()

    def seed_meter(self):
        """Restore the thread's running total, including usage recovered at shutdown and across
        attempts that received no usage reports. A repeated total costs nothing even when Codex
        attaches it to this attempt's turn; later growth counts only once."""
        earlier = self.options.resumed_from
        if not isinstance(earlier, str) or not THREAD_ID.fullmatch(earlier):
            return
        self.meter.earlier = previous_total(self.directory.parent / earlier, self.thread_id)
        self.meter.earlier_reported = previous_total(self.directory.parent / earlier,
                                                   self.thread_id, reported=True)

    def check_tier(self, tier):
        """fast: true asks for the service tier Fast ("priority", config_overrides and
        thread_config); the server's answer to thread/start or thread/resume says the tier the
        thread got. Any other tier is a warning (a Codex that renamed or dropped the tier, a model
        that does not offer it), and the session goes on."""
        if runtime.fast_mode(self.model) and tier != runtime.CODEX_FAST_TIER:
            self.warn(
                f"fast: true asked Codex for the service tier {runtime.CODEX_FAST_TIER!r} (Fast), "
                f"but it runs this thread in {tier!r}: the session goes on without Fast",
                find=True,
            )

    def check_sandbox(self, result):
        """The session stops when the server says the thread is not under the sandbox we asked
        for: a Codex that ignored our profile would fall back to the user's own settings (a
        network, say). Only what the server reports and gets wrong counts; a field it leaves out
        does not."""
        profile = result.get("activePermissionProfile")
        if "permissions" in self.setup.sandbox_param and isinstance(profile, dict):
            if profile.get("id") != PROFILE:
                raise self.guard(
                    "The goal session was stopped before the model acted: Codex runs it under the "
                    f"permission profile {profile.get('id')!r}, not {PROFILE!r}, so the folders it "
                    "may use are not the ones asked for. Check your Codex version and your Codex "
                    f"config ({self.config_file()}), then Continue. (Details: {self.directory})"
                )
        sandbox = result.get("sandbox")
        if isinstance(sandbox, dict) and sandbox.get("networkAccess") is True:
            if not self.setup.access.get("network"):
                raise self.guard(
                    "The goal session was stopped before the model acted: Codex gives it network "
                    "access that was not asked for. Check your Codex config "
                    f"({self.config_file()}: sandbox_workspace_write.network_access, permissions), "
                    f"then Continue. (Details: {self.directory})"
                )

    def resume(self):
        """thread/resume of the saved thread; None when Codex no longer has it, or when the saved
        id is not one (a warning: a new thread starts)."""
        saved = self.options.resume_thread
        if not isinstance(saved, str) or not THREAD_ID.fullmatch(saved):
            self.warn(
                f"Cannot resume {saved!r}: it is not a Codex thread id; a new thread starts",
                find=True,
            )
            return None

        def missing(error):
            return any(words in error.message.lower() for words in MISSING_THREAD)

        result = self.request("thread/resume", self.thread_params(saved), tolerate=missing)
        if result is None:
            self.warn(f"Thread {saved} is gone: a new thread starts instead", find=True)
            return None
        self.resumed = True
        return result

    def check_mcp(self):
        """An MCP server that is running would give the model a tool that is outside the sandbox:
        every server must be reported as disabled (see config_overrides), else the session stops
        before the model acts."""
        params = {"threadId": self.thread_id, "detail": "toolsAndAuthOnly"}
        while True:
            listing = self.request("mcpServerStatus/list", params)
            for server in listing.get("data") or []:
                if server.get("runtimeStatus") != "disabled":
                    raise self.guard(
                        "The goal session was stopped before the model acted: Codex reports the "
                        f"MCP server {server.get('name')!r} as {server.get('runtimeStatus')}, not "
                        "disabled, so the model could use a tool outside the sandbox. Remove it "
                        f"from your Codex config ({self.config_file()}) or disable it there "
                        f"(enabled = false), then Continue. (Details: {self.directory})"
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

    def resume_text(self):
        """What a resumed thread is told (texts.resume). A long prompt is not the goal's objective
        (the objective then points at "the first message of this thread"), and the pause may have
        come before that message was sent: the task is said again (texts.resume_long_prompt, with
        the prompt for its {prompt}), so that the thread cannot be left without it. (When the
        prompt is the objective, the thread has the task in its goal.)"""
        if self.objective == self.prompt:
            return self.texts.resume
        # One replacement, left to right: the prompt's own braces stay as they are.
        return self.texts.resume_long_prompt.replace("{prompt}", self.prompt)

    def note_turn(self, turn, trigger, source, text):
        """One line of turns.jsonl: a turn's whole input (stdout.jsonl keeps INPUT_LIMIT
        characters of it). A closed or full disk must not stop the session."""
        line = {"at": round(time.time(), 3), "turn_id": turn, "trigger": trigger}
        line.update(source=source, text=text)
        try:
            with open(self.directory / "turns.jsonl", "a", encoding="utf-8") as stream:
                stream.write(json.dumps(line, ensure_ascii=False) + "\n")
        except (OSError, UnicodeEncodeError):
            pass

    def start_turn(self, text, source):
        """A turn of our own (`source`: "prompt", "resume" or "continue"): the goal is paused, the
        turn starts, the goal is set active. In this order Codex does not open a turn of its own
        first."""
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
        self.note_turn(self.turn, "explicit", source, text)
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
                self.warn(f"A callback failed: {error!r}", find=True)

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
        happened for texts.idle_restart_seconds, something is stuck: start a turn ourselves."""
        quiet = time.monotonic() - self.idle_since
        if not self.running and quiet > self.texts.idle_restart_seconds:
            self.start_turn(self.texts.continue_text, "continue")

    def decide(self):
        """After a message: the outcome when the goal is complete and answered; a turn of our own
        when the goal gave up (blocked) or was completed without an answer."""
        if self.running:
            return None
        if self.finished():
            return self.outcome()
        if self.goal_status in ("blocked", "complete"):
            self.start_turn(self.texts.continue_text, "continue")
        return None

    def finished(self):
        return self.goal_status == "complete" and bool(self.answers)

    def outcome(self):
        return GoalOutcome(
            text=self.answers[-1],
            thread_id=self.thread_id,
            usage=block_of(self.spent(), self.model),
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
        thread = params.get("threadId")
        if thread not in (None, self.thread_id):
            # another thread of the server: a sub-agent's, whose answer, turns and goal are not
            # the session's, but whose tokens are the call's
            self.on_sub_agent(thread, message.get("method"), params)
            return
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
        if params.get("willRetry"):  # Codex retries by itself: a note, neither a failure nor a
            text = classify(error)[2]  # warning (warnings.json "retries")
            self.retries.append(text)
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
        if status and status != self.logged_status:  # the server's own account of the course
            self.logged_status = status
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
            self.spent_more()

    def spent(self):
        """What the call has spent: the session's thread and every sub-agent."""
        total = dict(self.meter.spent)
        for agent in self.agents.values():
            for key, value in agent.spent().items():
                total[key] += value
        return total

    def spent_more(self):
        """The session's thread or a sub-agent spent more: usage.updated and on_usage say what the
        call has spent so far (what the problem's token limit counts)."""
        spent = self.spent()
        self.stream.event("usage.updated", thread_id=self.thread_id, usage=spent)
        self.call_hook(self.options.on_usage, block_of(spent, self.model))

    def sub_agent(self, thread):
        """The SubAgent of a thread of the server (a new one for a thread not seen before)."""
        if thread not in self.agents:
            self.agents[thread] = SubAgent(thread)
        return self.agents[thread]

    def note_sub_agent(self, item, thread):
        """A subAgentActivity item on `thread` names a sub-agent that `thread` started or spoke
        to: its parent and its agent path, and whether it began in this session."""
        if item.get("type") != "subAgentActivity" or not isinstance(item.get("agentThreadId"), str):
            return
        agent = self.sub_agent(item["agentThreadId"])
        agent.parent = agent.parent or thread
        agent.path = agent.path or item.get("agentPath")
        agent.spawned = agent.spawned or item.get("kind") == "started"

    def on_sub_agent(self, thread, method, params):
        """A notification of a sub-agent's thread: its turns and its token reports are counted
        (each sub-agent's total as the session's own: what grew during this session), and its
        items name its own sub-agents. Nothing it sends ends, answers or changes the session's
        goal: its answer, its own goal and its errors are its parent's business, but for one: a
        sub-agent at the account's usage limit (or signed out) pauses the run, as the session's
        own thread would, since every request would now fail the same way."""
        agent = self.sub_agent(thread)
        if method == "turn/started":
            turn = (params.get("turn") or {}).get("id")
            if turn:
                agent.turns.add(turn)
        elif method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage") or {}
            ran_here = agent.spawned or params.get("turnId") in agent.turns
            if agent.meter.update(usage.get("total"), usage.get("last"), ran_here):
                self.spent_more()
        elif method in ("item/started", "item/completed"):
            self.note_sub_agent(params.get("item") or {}, thread)
        elif method == "error" and not params.get("willRetry") and not self.closing:
            kind, _, text = classify(params.get("error") or {})
            if kind == "usage_limit":
                where = agent.path or thread
                raise self.pause_run("usage_limit", f"The sub-agent {where}: {text}")

    def count_sub_agents(self):
        """Once the server is gone: what the sub-agents' session files hold of this session's
        turns (runtime.sub_agent_usage), which counts where it is more than their token reports
        said (the last report of a sub-agent whose session was cut may never have come), with the
        sub-agents only the files name; their model and effort; and warnings for what cannot be
        counted, and for a sub-agent of another model or effort. A sub-agent whose turn ended at
        the account's usage limit (its error notice may not have come) asks the run to pause, as
        in an exec call: the call keeps its answer. Never raises."""
        if self.thread_id is None or not (runtime.codex_sub_agents(self.model) or self.agents):
            return
        home = self.codex_home or os.environ.get("CODEX_HOME") or Path.home() / ".codex"
        try:
            found, missing, limits = runtime.sub_agent_usage(
                Path(home), self.thread_id, self.began, turns=set(self.session_turns)
            )
        except Exception as error:  # noqa: BLE001 -- counting must never fail a call
            self.warn(f"The sub-agents' session files could not be read ({error!r})", find=True)
            return
        for text in limits:
            self.warn(f"A sub-agent reached the usage limit: {text}", find=True)
        if limits and self.options.interrupt is not None:
            words = f"A sub-agent reached the usage limit: {limits[0]}"
            self.options.interrupt.request("usage_limit", words)
        before = self.spent()
        for thread, about in found.items():
            agent = self.sub_agent(thread)
            agent.parent = agent.parent or about["parent"]
            agent.path = agent.path or about["path"]
            agent.model, agent.effort = about["model"], about["effort"]
            agent.counted = about["spent"]
        for text in missing:
            if self.agents:  # a session without sub-agents has nothing to miss
                self.warn(text, find=True)
        for text in runtime.other_sub_agents(found, self.model):
            self.warn(text, find=True)
        if self.spent() != before:  # the files hold more than the reports: say so as they do
            self.spent_more()

    def count_own_usage(self):
        """Recover persisted requests whose live usage notification was lost on disconnect.

        As for stopped exec calls, compaction requests are excluded from Codex's running meter
        (the separate token profile includes them). Only this attempt's turns count; the saved
        baseline advances by exactly the recovered counts, so a retry cannot charge them again.
        """
        if self.thread_id is None or not self.session_turns:
            return
        home = self.codex_home or os.environ.get("CODEX_HOME") or Path.home() / ".codex"
        try:
            path = Path(self.rollout) if self.rollout else None
            if path is None or not path.is_file():
                found = runtime.session_file(home, self.thread_id)
                path = found[0] if found else None
            if path is None:
                return
            found = runtime.session_spending(path, self.thread_id, self.began,
                                             turns=self.session_turns, counted=True)
            if found is None:
                return
            extra = {key: max(found.spent[key] - self.meter.spent[key], 0)
                     for key in runtime.SUB_AGENT_KEYS}
            if not any(extra.values()):
                return
            for key, value in extra.items():
                self.meter.spent[key] += value
            # spent can span counter resets, and a pre-turn replay may advance the baseline.
            # Advance the current provider counter, rather than adding all spending to the
            # attempt's initial baseline. Its last live value is saved separately for replays.
            baseline = self.meter.seen or self.meter.earlier or dict.fromkeys(extra, 0)
            total = found.recovered_total or found.total
            if total is not None and (found.total_current or
                                      all(total[key] >= baseline[key] for key in extra)):
                # The rollout orders counter snapshots and paid request identities. Unlike
                # numerical replay inference, it distinguishes missed *first* notifications
                # (already in seen) from missing final notifications (after seen).
                self.meter.seen = dict(total)
            else:
                self.meter.seen = {key: baseline[key] + value for key, value in extra.items()}
            self.spent_more()
        except Exception as error:  # noqa: BLE001 -- counting must never fail the call
            self.warn(f"The goal's persisted token usage could not be recovered ({error!r})",
                      find=True)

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
            turn = params.get("turnId")
            if turn not in self.our_turns:  # an input of Codex's own turn: turns.jsonl keeps it
                self.note_turn(turn, "auto", "codex", text)
            self.stream.event("turn.input", turn_id=turn, text=shorten(text, INPUT_LIMIT))
        else:
            self.collect(item)
            self.stream.event("item.completed", item=exec_item(item))

    def check_item(self, item, event):
        """An item that is not the model thinking, answering or using its sandbox is a warning
        (SPEC 7.2 row 53): it is written to stdout.jsonl, and the session goes on. A sub-agent's
        item (a model with sub_agents: true) is the model's own, and it names that sub-agent."""
        allowed = TOOL_ITEMS | QUIET_ITEMS
        if self.model.get("web_search", "live") == "disabled":
            allowed -= {"webSearch"}
        if not self.model.get("tools", True):  # no shell, no file edits (tools: false)
            allowed -= {"commandExecution", "fileChange"}
        if runtime.codex_sub_agents(self.model):
            allowed |= SUB_AGENT_ITEMS
        self.note_sub_agent(item, self.thread_id)
        kind = item.get("type")
        if kind not in allowed:
            self.stream.event(event, item=exec_item(item))
            if kind not in self.unexpected:
                self.unexpected.append(kind)
                self.warn(f"Codex used an unexpected tool ({kind}); see stdout.jsonl", find=True)

    def collect(self, item):
        """Keep an answer of the model: the last one of the last turn is the call's result. A
        message with delivery "async" is no answer: it is a question the model put to the user
        (request_user_input_async, offered by Codex 0.160.0 whatever the settings), which Codex
        turns into a message of phase final_answer."""
        text = item.get("text")
        if (
            item.get("type") == "agentMessage"
            and item.get("phase") in (None, "final_answer")
            and item.get("delivery") != "async"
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
        """The account's usage window: noted whenever its whole percent changes. Only the windows
        are noted, not the account's plan or credit balance."""
        windows = appserver.usage_windows(params.get("rateLimits"))
        used = (windows.get("primary") or {}).get("usedPercent")
        if isinstance(used, (int, float)) and int(used) != self.percent:
            self.percent = int(used)
            self.stream.event("rate_limits", rate_limits=windows)

    def warn(self, text, find=False):
        """A warning of the session (warnings.json); `find`: one that looks wrong, which also
        goes to runtime.WARN when the session ends."""
        self.warnings.append(text)
        if find:
            self.findings.append(text)
        self.stream.event("warning", message=text)

    # --- The end ---------------------------------------------------------------------------

    def shut_down(self):
        """Leave the thread paused (so that it can be resumed), then stop the server with
        everything below it and every process that carries this session's MH_CALL
        (runtime.end_of_call: what the model left running; what still ran below the server of a
        goal that was complete counts as left running too), then close it."""
        self.closing = True
        if self.server is None:
            return
        try:
            if self.goal_status not in (None, "complete") and self.server.alive():
                self.pause_goal()
        finally:  # also when something that is not an Exception (a second Ctrl+C) cuts the pause
            try:
                runtime.end_of_call(self.tag, self.directory, process=self.server.process,
                                    since=self.began - 2, left=self.ending == "complete")
            finally:
                self.server.close()

    def pause_goal(self):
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

    def keep_rollout(self):
        """Codex's session file of the thread, copied into the call folder as rollout.jsonl
        (runtime.keep_rollout): the file the server named for the thread, else the thread's file
        in the Codex home the server reads. Every ending of the session does it."""
        if self.thread_id is None:
            return
        home = self.codex_home or runtime.codex_home(
            {**os.environ, **runtime.text_values(self.model.get("env"))})
        runtime.keep_rollout(self.directory, self.thread_id, home, named=self.rollout)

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
            "tokens": self.spent(),  # the session's thread and its sub-agents
            "thread_total": self.meter.seen if self.meter.seen is not None else self.meter.earlier,
            "reported_thread_total": (self.meter.reported if self.meter.reported is not None
                                      else self.meter.earlier_reported),
            "sub_agents": [agent.summary() for agent in self.agents.values()],
            "ended": self.ending,
            "seconds": round(time.monotonic() - self.started, 3),
        }

    def write_records(self):
        """The files that say what the call cost and how it went: usage.json (the usage of every
        turn, and the rest, then one record per sub-agent that spent tokens, marked "sub_agent":
        runtime.sub_agent_record), process.json, goal.json, warnings.json, the reasoning
        summaries. Persisted requests of the thread and sub-agents are reconciled first."""
        self.count_own_usage()
        self.count_sub_agents()
        self.stream.close()
        rest = self.meter.take()
        records = [*self.records, *([rest] if any(rest.values()) else [])]
        records += [agent.record() for agent in self.agents.values()
                    if any(agent.spent().values())]
        runtime.write_json(self.directory / "usage.json", records)
        code = self.server.process.returncode if self.server is not None else None
        process = {"elapsed_seconds": time.monotonic() - self.started, "exit_code": code}
        runtime.write_json(self.directory / "process.json", process)
        self.save()
        found = {"errors": self.warnings, "refused_requests": self.refused,
                 "unexpected_tools": self.unexpected, "retries": self.retries}
        warnings = {key: value for key, value in found.items() if value}  # only what it has
        if warnings:
            runtime.write_json(self.directory / "warnings.json", warnings)
        findings = self.findings + [
            f"Codex asked this client {entry['method']}; it was refused" for entry in self.refused
        ]
        if findings:
            runtime.warn(
                f"The goal session {self.directory}: " + "; ".join(findings),
                {"source": "call", "where": str(self.directory)},
            )
        runtime.record_reasoning(self.directory)


def run_goal(
    model,
    prompt,
    directory,
    workspace,
    *,
    texts,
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
    record=None,
    env=None,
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
        cancel_event, interrupt, on_start, on_usage, on_thread, resume_thread, resumed_from, record,
        env,
    )
    session = GoalSession(
        model,
        prompt,
        objective or objective_for(prompt, texts),
        directory,
        workspace,
        make_setup(model, workspace, access, sandbox, directory),
        options,
        texts,
    )
    outcome = session.run()
    output.write_text(outcome.text, encoding="utf-8")
    return outcome
