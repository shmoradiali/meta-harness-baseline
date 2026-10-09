"""Offline Claude Code CLI stand-in. No provider or network access.

It checks the isolation flags runtime.py must pass, accepts every other flag, reads the prompt from
stdin and prints a stream-json trajectory: an init event, thinking deltas, an assistant message and
one result event, answering "fake Claude proof N" (calls counted in counter.txt in its working
folder).

Which session it is, it learns from its working folder (the stand-in protocol of SPEC_v2 8.8):
  inputs.json  {"step": ..., "values": {...}}, written by the runner before every session of an
               `ask` step with tools:
                 step "proposal"     the proposer: it writes src/harness.py and rationale.md and
                                     answers "Fake proposal complete" (values["round"] > 2: a later
                                     proposal, for the *_second modes)
                 step "find_papers"  the researcher: it writes a library into values["papers_dir"]
                                     (index.md with a summary and a table of values["keep_top"]
                                     rows, and one <slug>.pdf per row holding "%PDF-1.4 fake") and
                                     answers "Fake research complete"
  context.json the proposer of the older runner (v1): as step "proposal"
  research.json the researcher of the older runner (v1): its papers_dir and task
Any other run answers "fake Claude proof N".

Sessions: exactly one of --no-session-persistence, --session-id ID and --resume ID. A kept
session (--session-id) and a resumed one (--resume) are recorded in fake-sessions.json in the
working folder when the run starts its conversation (just before its init event; a run that stalls
first records nothing): a list of {"session_id", "resumed", "prompt_sha256", "pid"}, so a test can
see that Continue resumed the same session (tests/fake_sessions.py). As the real CLI (2.1.289):
--session-id with an id that is already recorded ends with "Error: Session ID <id> is already in
use." and --resume with an id that is not recorded (or in mode resume-missing) with "No
conversation found with session ID: <id>", both on stderr with exit code 1. The init and result
events carry the session_id. A result's modelUsage and total_cost_usd are the session's running
totals: a resumed run's go on from what the session's last run that ended had (fake-totals.json),
as the real CLI's do; its `usage` is its own.

--fake-mode=MODE (default ok): ok, slow (sleeps 30 s mid-stream), hang (starts a grandchild sleeper
  process, then sleeps 60 s), exit, malformed, tools, unexpected_tool (Agent), missing_result, mcp,
  denied_event, error_event (an error event, then a normal answer), api_error (the main turn's
  message carries an API error, then a normal answer), failed, empty, denied
  proposer runs: missing, missing_second, cheaper_second, invalid, invalid_first, invalid_second
  researcher runs: too-many (keep_top + 2 papers), no-index (no index.md), missing (the same, for
  the older runner), tidy (it also deletes the papers folder's .gitkeep), usage-limit (the first
  run in the working folder ends at the usage limit, counted in fake-usage-limit.txt; later runs,
  the resumed session among them, finish), resume-missing (--resume finds no session)
  tools (proposer): WebSearch and WebFetch calls with a tool_result for each
  builtin_plugins  the init event lists Claude Code's own built-in plugins (accepted)
  foreign_plugin   the init event lists a plugin that is not built in
  subagent         a sub-agent event (parent_tool_use_id) whose tool is allowed
  subagent_bad     a sub-agent event that uses a tool outside the allowed set
  subagent_error   a sub-agent event that carries an API error
  bad_tool         a tool outside the allowed set (NotebookEdit)
  refused_tool     a call of SendMessage, which the session does not have: the CLI answers it
                   itself, "No such tool available" (2.1.289's words), and the session goes on
  denied_twice     two refused actions (a Read of a saved output, a Bash command), each as a
                   permission_denied event and as a permission_denials entry of the result
  two_results      two result events (the second carries the session totals)
  no_workflow_tool the init event's tool list has neither Workflow nor Agent
  background       the first turn ends ("still running") with a workflow left running in the
                   background. With CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 in the environment the
                   session waits for it, wakes again and finishes its work (a second result
                   event); otherwise it does what Claude Code does at its wait ceiling: it kills
                   the workflow (task_updated "killed"), says so on stderr and exits 0 with only
                   the first result, its work (files) not done.
  failed_task      a sub-agent whose task the CLI marks failed, as ultracode's stall watchdog does
                   (task_updated "failed" with the error "Agent stalled: no progress for 600s
                   ..."); the session goes on and ends with a success
  failed_command   a background shell command that exits with an error, which Claude Code 2.1.289
                   also marks failed (task_type local_bash, no error); the session ends with a
                   success
  search_budget    two WebSearch calls whose results are the CLI's "Web search was not performed:
                   this session has used its web search budget ..." (past
                   CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION); the session ends with a success
--fake-echo-prompt      answer with the prompt itself
--fake-no-cost          leave total_cost_usd out of the result (cost is then priced from tokens)
--fake-side-model       the result's modelUsage (the process's totals over every model) also names a
                        second model, as it does for the web search model and the sub-agents of a
                        real session: its tokens are in modelUsage and not in the result's `usage`
                        (which counts the main conversation only); the cost grows by SIDE_COST
--fake-sleep=SECONDS    wait this long before answering
--fake-cost-state       also keep a session's totals where Claude Code does: a cost-state record
                        in $CLAUDE_CONFIG_DIR/projects/<working folder>/<session id>.jsonl (the
                        test sets CLAUDE_CONFIG_DIR to a folder of its own); and SIGTERM (a
                        shutdown, a `kill`) ends a run as Claude Code 2.1.289 ends it: a kept or
                        resumed session keeps its totals with what the run spent so far (its first
                        message), exit code 143, no result event
--fake-full=WHICH       runs that end as Claude Code does when the conversation no longer fits the
                        context window (a message and an error result "Prompt is too long", exit
                        code 1), after the init event: WHICH is resume (every --resume run) or all
--fake-record=DIR       write DIR/<pid>.json: {"pid", "child" (hang), "start", "end" (when done),
                        "environment" (the variables of ENVIRONMENT as this process got them,
                        null when unset), "arguments" (the command line after the program)}
--fake-thinking=N       the result's usage reports N thinking tokens (output_tokens_details)
--fake-env              write fake-env.json in the working folder: the environment variables this
                        process got, among VISIBLE (the tags, TMPDIR, HOME, PATH, and names that must
                        never reach a CLI: SSH_AUTH_SOCK, CLAUDE_CODE_MESSAGING_TOKEN, CLAUDECODE)
--fake-detach           start stand-ins that outlive the call (tests/fake_detach.py: a background
                        child, a setsid one, a nohup one, a double-forked daemon), then answer
--fake-limits=K         the first K runs in a working folder end as Claude Code does when the
                        usage limit is reached (a rejected rate_limit_event and an error result
                        "Claude AI usage limit reached|<epoch>", exit code 1); counted in
                        fake-limits.txt there
--fake-weekly=K         the first K runs in a working folder end as the proposer of runs/tcs3 did
                        at the weekly limit (2026-10-09): after some work (draft.md written in the
                        working folder), a seven_day rate_limit_event with status rejected and the
                        result {"subtype": "success", "is_error": true, "api_error_status": 429,
                        "result": "You've hit your weekly limit · resets Oct 13 at 6pm
                        (Europe/Zurich)"}, exit code 1; counted in fake-weekly.txt there
--fake-stalls=K         the first K runs in a working folder print nothing and sleep 60 s
--fake-status=N         the first --fake-failures=K (default 1) runs in a working folder end as
                        Claude Code does on the provider's HTTP N error: an error result with
                        api_error_status N ("API Error: N ..."), exit code 1; counted in
                        fake-failures.txt there
--fake-signed-out       every run ends as Claude Code 2.1.289 with --print does when its OAuth
                        token was revoked (HTTP 403): its message with the error code
                        authentication_failed and an error result, both "Failed to authenticate:
                        OAuth token revoked. Please log in again ...", exit code 1
Every run prints one rate_limit_event (five_hour 0.03, seven_day 0.63 used) after its init event.
"""

import json
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from pathlib import Path

import fake_detach
import fake_sessions

# The variables --fake-env writes (fake-env.json): the tags, the temp folders, the basics, and names
# that must never reach a CLI.
VISIBLE = ("MH_RUN", "MH_EPISODE", "MH_CALL", "TMPDIR", "CLAUDE_CODE_TMPDIR", "HOME", "PATH",
           "SSH_AUTH_SOCK", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDECODE", "PYTHONPATH")

# Claude reports cache reads and writes apart from input_tokens; Claude Code adds its own cost.
USAGE = {
    "input_tokens": 100,
    "cache_read_input_tokens": 2000,
    "cache_creation_input_tokens": 300,
    "output_tokens": 400,
}
COST = 0.0321
# --fake-side-model: what the second model of modelUsage spent (and cost), beyond `usage`.
SIDE_USAGE = {
    "inputTokens": 5000,
    "outputTokens": 700,
    "cacheReadInputTokens": 0,
    "cacheCreationInputTokens": 0,
    "thinkingTokens": 0,
    "webSearchRequests": 3,
    "costUSD": 0.01,
}
# The environment variables runtime.py may add to the CLI's (--fake-record keeps them).
ENVIRONMENT = (
    "CLAUDE_CODE_MAX_RETRIES",
    "DISABLE_AUTOUPDATER",
    "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION",
    "CLAUDE_CODE_SUBPROCESS_ENV_SCRUB",
    "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS",
)
# Claude Code's error when its stall watchdog aborts a sub-agent (2.1.289).
STALLED = "Agent stalled: no progress for 600s (stream watchdog did not recover)"
# Claude Code's words (2.1.289, --print) when its OAuth token was revoked: the API answered 403.
REVOKED = (
    "Failed to authenticate: OAuth token revoked. Please log in again or contact your "
    "administrator."
)
# Claude Code's result for a WebSearch past the session's budget (2.1.289).
SEARCH_BUDGET = (
    "Web search was not performed: this session has used its web search budget (2000 of 2000 "
    "WebSearch calls). Continue with the information already gathered instead of issuing more "
    "searches. If more searches are genuinely needed, ask the user to raise "
    "CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION."
)

arguments = sys.argv[1:]


def option(name, default=None):
    prefix = f"--{name}="
    return next((a[len(prefix) :] for a in arguments if a.startswith(prefix)), default)


def flag_value(name):
    """The value after a flag that takes one (--session-id ID), or None."""
    return arguments[arguments.index(name) + 1] if name in arguments else None


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


mode = option("fake-mode", "ok")
prompt = sys.stdin.read()
settings = json.loads(arguments[arguments.index("--settings") + 1])
assert "--safe-mode" in arguments and "--restricted" in arguments
assert "--dangerously-skip-permissions" not in arguments
assert "--continue" not in arguments
assert not settings["sandbox"]["allowUnsandboxedCommands"]
workspace = Path.cwd()
tools = arguments[arguments.index("--tools") + 1].split(",") if "--tools" in arguments else []

# Which session this is (see the top of this file).
inputs = read_json(workspace / "inputs.json")
inputs = inputs if isinstance(inputs, dict) else {}
step, values = inputs.get("step"), inputs.get("values") or {}
if step == "find_papers":
    research = {key: values.get(key) for key in ("task", "keep_top", "papers_dir", "date")}
elif (workspace / "research.json").is_file():  # the older runner's researcher
    research = read_json(workspace / "research.json")
else:
    research = None
proposal = None
if step == "proposal":
    proposal = {"later": int(values.get("round") or 0) > 2}
elif (workspace / "context.json").is_file():  # the older runner's proposer
    proposal = {"later": read_json(workspace / "context.json")["iteration"] > 1}
agent = research is not None or proposal is not None or "WebFetch" in tools
if not agent:  # a base model: no network of its own
    assert settings["sandbox"]["network"]["allowedDomains"] == []

# The session: kept (--session-id), resumed (--resume) or not kept (--no-session-persistence).
kept, resumed = flag_value("--session-id"), flag_value("--resume")
choices = ("--no-session-persistence" in arguments) + (kept is not None) + (resumed is not None)
assert choices == 1, "expected one of --no-session-persistence, --session-id, --resume"
known_ids = fake_sessions.known(workspace)
if kept is not None and kept in known_ids:
    print(f"Error: Session ID {kept} is already in use.", file=sys.stderr)
    raise SystemExit(1)
if resumed is not None and (mode == "resume-missing" or resumed not in known_ids):
    print(f"No conversation found with session ID: {resumed}", file=sys.stderr)
    raise SystemExit(1)
session_id = kept or resumed or str(uuid.uuid4())
restored = fake_sessions.total(workspace, resumed) if resumed else None
started = time.time()


def keep_session():
    """Record a kept or resumed session, as the CLI does when it starts the conversation."""
    if kept or resumed:
        fake_sessions.record(workspace, session_id, resumed is not None, prompt)


def session_result(result):
    """A result as the CLI reports it for its session: a resumed session's modelUsage and
    total_cost_usd go on from the totals its last run kept, and a kept session keeps them."""
    if restored:
        earlier = restored.get("modelUsage") or {}
        result["modelUsage"] = fake_sessions.added(earlier, result.get("modelUsage") or {})
        if "total_cost_usd" in result:
            result["total_cost_usd"] = fake_sessions.added(
                restored.get("total_cost_usd") or 0, result["total_cost_usd"]
            )
    if kept or resumed:
        keep_totals(
            {
                "modelUsage": result.get("modelUsage") or {},
                "total_cost_usd": result.get("total_cost_usd", 0),
            }
        )
    return result


def keep_totals(totals):
    """The session's totals from now on, which a resumed run goes on from. With
    --fake-cost-state also as Claude Code 2.1.289 keeps them: a cost-state record appended to the
    session's file, $CLAUDE_CONFIG_DIR/projects/<working folder as a name>/<session id>.jsonl
    (runtime.claude_kept_totals reads it). Only then, so that a test never writes the user's own
    Claude Code folder: the test sets CLAUDE_CONFIG_DIR to a folder of its own."""
    fake_sessions.keep_total(workspace, session_id, totals)
    if "--fake-cost-state" in arguments:
        folder = Path(os.environ["CLAUDE_CONFIG_DIR"]) / "projects"
        folder = folder / re.sub(r"[^A-Za-z0-9]", "-", str(workspace))
        folder.mkdir(parents=True, exist_ok=True)
        record = {"type": "cost-state", "sessionId": session_id,
                  "totalCostUSD": totals["total_cost_usd"], "modelUsage": totals["modelUsage"]}
        with open(folder / f"{session_id}.jsonl", "a", encoding="utf-8") as handle:
            handle.write(json.dumps(record) + "\n")


# What this run has spent so far: its first message (message_start), until its result.
spent = {}


def terminated(signum, frame):
    """SIGTERM (a shutdown, a `kill`), as Claude Code 2.1.289 takes it: a kept or resumed session
    keeps its totals with what this run spent so far, and the run ends with exit code 143 and no
    result event. (SIGKILL, the runner's Pause, keeps nothing.)"""
    if (kept or resumed) and spent:
        before = restored or {}
        keep_totals(
            {
                "modelUsage": fake_sessions.added(before.get("modelUsage") or {}, spent["modelUsage"]),
                "total_cost_usd": fake_sessions.added(
                    before.get("total_cost_usd") or 0, spent["total_cost_usd"]
                ),
            }
        )
    os._exit(143)


if "--fake-cost-state" in arguments:
    signal.signal(signal.SIGTERM, terminated)


def note(**fields):
    if option("fake-record"):
        path = Path(option("fake-record")) / f"{os.getpid()}.json"
        previous = json.loads(path.read_text()) if path.exists() else {}
        environment = {name: os.environ.get(name) for name in ENVIRONMENT}
        record = {"pid": os.getpid(), "start": started, "environment": environment, **fields}
        path.write_text(json.dumps({**previous, **record, "arguments": arguments}))


def emit(event):
    print(json.dumps(event), flush=True)


def write_count(path, count):
    """A counter file of the working folder, replaced at once: a call that runs at the same time
    (calls in parallel share the folder) never reads it empty, half written."""
    temporary = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    temporary.write_text(str(count))
    os.replace(temporary, path)


def first_runs(name, limit):
    """Whether this run is one of the first `limit` in the working folder (counted in name)."""
    path = Path.cwd() / name
    done = int(path.read_text()) if path.exists() else 0
    if done >= limit:
        return False
    write_count(path, done + 1)
    return True


def rate_limit_event(status="allowed"):
    return {
        "type": "rate_limit_event",
        "rate_limit_info": {
            "status": status,
            "resetsAt": 1791140000,
            "rateLimitType": "five_hour",
            "unifiedWindows": {
                "five_hour": {"utilization": 0.03, "resetsAt": 1791140000},
                "seven_day": {
                    "utilization": 1.0 if status == "rejected" else 0.63,
                    "resetsAt": 1791649763,
                },
            },
        },
        "session_id": session_id,
    }


def usage_limit():
    """End as Claude Code does when the account's usage limit is reached."""
    emit(rate_limit_event("rejected"))
    emit(
        session_result(
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "result": "Claude AI usage limit reached|1791140000",
                "usage": {"input_tokens": 0, "output_tokens": 0},
                "total_cost_usd": 0,
                "num_turns": 1,
                "session_id": session_id,
            }
        )
    )
    raise SystemExit(1)


def weekly_limit():
    """End as the proposer of runs/tcs3 did at the weekly limit (2026-10-09), its work so far in
    the working folder: the events of rounds/02/proposal/call-001/stdout.jsonl, shortened."""
    (workspace / "draft.md").write_text("Work done before the weekly limit.\n", encoding="utf-8")
    windows = {"five_hour": {"utilization": 0.32, "resetsAt": 1791552000},
               "seven_day": {"utilization": 1, "resetsAt": 1791907200}}
    info = {"status": "rejected", "resetsAt": 1791907200, "rateLimitType": "seven_day",
            "overageStatus": "rejected", "overageDisabledReason": "org_level_disabled",
            "isUsingOverage": False, "unifiedWindows": windows}
    emit({"type": "rate_limit_event", "rate_limit_info": info, "session_id": session_id})
    usage = {key: value // 10 for key, value in USAGE.items()}
    words = "You've hit your weekly limit · resets Oct 13 at 6pm (Europe/Zurich)"
    emit(
        session_result(
            {
                "type": "result",
                "subtype": "success",
                "is_error": True,
                "api_error_status": 429,
                "result": words,
                "terminal_reason": "api_error",
                "usage": usage,
                "modelUsage": {"fake-claude": {"inputTokens": usage["input_tokens"],
                                               "outputTokens": usage["output_tokens"],
                                               "costUSD": COST / 10}},
                "total_cost_usd": COST / 10,
                "num_turns": 3,
                "session_id": session_id,
            }
        )
    )
    raise SystemExit(1)


def library(request):
    """The researcher's work: index.md (unless no-index or missing) and the papers it ranks."""
    papers = Path(request["papers_dir"])
    papers.mkdir(parents=True, exist_ok=True)
    if mode == "tidy":  # "nothing else" taken literally: the .gitkeep goes too
        (papers / ".gitkeep").unlink(missing_ok=True)
    keep = int(request.get("keep_top") or 1)
    count = keep + 2 if mode == "too-many" else keep
    rows = []
    for number in range(1, count + 1):
        name = f"doe-2026-fake-paper-{number}.pdf"
        (papers / name).write_bytes(b"%PDF-1.4 fake\n")
        rows.append(
            f"| {number} | Fake paper {number} | J. Doe | 2026 | arXiv | https://arxiv.org/abs/"
            f"2601.{number:05d} | {name} | 8 | 9 | 10 | 37 | a fake finding | a fake use |"
        )
    if mode not in ("no-index", "missing"):
        header = (
            "| rank | title | authors | year | venue | link | file | quality | relevance | date "
            "| total | found | applies |\n" + "|---" * 13 + "|\n"
        )
        (papers / "index.md").write_text(
            f"# Research library\n\nTask: {request.get('task')}\n\nA fake summary of "
            f"{count} sources.\n\n{header}" + "\n".join(rows) + "\n",
            encoding="utf-8",
        )


note()
if "--fake-env" in arguments:
    (Path.cwd() / "fake-env.json").write_text(
        json.dumps({name: os.environ.get(name) for name in VISIBLE}), encoding="utf-8")
if "--fake-detach" in arguments:
    fake_detach.start(Path.cwd(), "mhtest-detached")
    fake_detach.pids(Path.cwd(), count=4)
if option("fake-stalls") and first_runs("fake-stalls.txt", int(option("fake-stalls"))):
    time.sleep(60)
    raise SystemExit(0)
keep_session()
emit(
    {
        "type": "system",
        "subtype": "init",
        "model": "fake-claude",
        "session_id": session_id,
        "mcp_servers": [],
        # Claude Code 2.1.289 lists its own built-in plugins (path "builtin"); "foreign_plugin" is
        # one that is not built in.
        "plugins": {
            "builtin_plugins": [
                {"name": name, "path": "builtin", "source": f"{name}@builtin"}
                for name in ("cc-plugin-agents-md", "cc-plugin-telemetry")
            ],
            "foreign_plugin": [{"name": "x", "path": "/somewhere/x", "source": "x@market"}],
        }.get(mode, []),
        # "no_workflow_tool": a session whose tool list lacks the orchestration tools.
        **({"tools": ["Read", "Write", "Bash"]} if mode == "no_workflow_tool" else {}),
    }
)
if option("fake-limits") and first_runs("fake-limits.txt", int(option("fake-limits"))):
    usage_limit()
if option("fake-weekly") and first_runs("fake-weekly.txt", int(option("fake-weekly"))):
    weekly_limit()
if mode == "usage-limit" and first_runs("fake-usage-limit.txt", 1):
    usage_limit()
if option("fake-status") and first_runs("fake-failures.txt", int(option("fake-failures", "1"))):
    status = int(option("fake-status"))
    body = {"type": "error", "error": {"type": "fake_error", "message": "fake provider error"}}
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "api_error_status": status,
            "result": f"API Error: {status} {json.dumps(body)}",
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "total_cost_usd": 0,
            "num_turns": 1,
            "session_id": session_id,
        }
    )
    raise SystemExit(1)
if "--fake-signed-out" in arguments:
    message = {"id": "msg_auth", "content": [{"type": "text", "text": REVOKED}]}
    emit({"type": "assistant", "error": "authentication_failed", "message": message})
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "api_error_status": 403,
            "result": REVOKED,
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "total_cost_usd": 0,
            "num_turns": 1,
            "session_id": session_id,
        }
    )
    raise SystemExit(1)
full = option("fake-full")
if full == "all" or (full == "resume" and resumed is not None):
    # Claude Code 2.1.289 when the conversation no longer fits the model's context window.
    message = {"id": "msg_full", "content": [{"type": "text", "text": "Prompt is too long"}]}
    emit({"type": "assistant", "error": "invalid_request", "message": message})
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "api_error_status": 400,
            "result": "Prompt is too long",
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "total_cost_usd": 0,
            "num_turns": 1,
            "session_id": session_id,
        }
    )
    raise SystemExit(1)
emit(rate_limit_event())
emit(
    {
        "type": "stream_event",
        "event": {
            "type": "message_start",
            "message": {"id": "msg_1", "usage": {**USAGE, "output_tokens": 1}},
        },
    }
)
spent.update(
    modelUsage={
        "fake-claude": {
            "inputTokens": 100,
            "outputTokens": 1,
            "cacheReadInputTokens": 2000,
            "cacheCreationInputTokens": 300,
            "costUSD": round(COST / 10, 6),
        }
    },
    total_cost_usd=round(COST / 10, 6),
)
emit(
    {
        "type": "stream_event",
        "event": {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "thinking", "thinking": ""},
        },
    }
)
for text in ("Checking ", "the argument."):
    emit(
        {
            "type": "stream_event",
            "event": {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "thinking_delta", "thinking": text},
            },
        }
    )
if mode == "hang":
    # A tool process in the same process group, as a Bash command would be.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    note(child=child.pid)
    time.sleep(60)
if option("fake-sleep"):
    time.sleep(float(option("fake-sleep")))
if mode == "slow":
    time.sleep(30)
if mode == "exit":
    print("fake Claude unavailable", file=sys.stderr)
    raise SystemExit(7)
if mode == "malformed":
    print("not json")
    raise SystemExit(0)

content = [
    {"type": "thinking", "thinking": "Checking the argument."},
    {"type": "redacted_thinking", "data": "DO_NOT_DECODE"},
    {"type": "text", "text": "Intermediate draft, not the final proof."},
]
if mode == "tools":
    names = ("Read", "WebSearch", "WebFetch") if agent else ("Read", "WebSearch")
    content += [
        {"type": "tool_use", "name": name, "id": name, "input": {"query": f"fake {name}"}}
        for name in names
    ]
if mode == "search_budget":
    content += [
        {"type": "tool_use", "name": "WebSearch", "id": f"search{n}", "input": {"query": f"q{n}"}}
        for n in (1, 2)
    ]
if mode == "unexpected_tool":
    content.append({"type": "tool_use", "name": "Agent", "id": "agent", "input": {}})
if mode == "bad_tool":
    content.append({"type": "tool_use", "name": "NotebookEdit", "id": "bad", "input": {}})
if mode == "refused_tool":
    content.append({"type": "tool_use", "name": "SendMessage", "id": "send1", "input": {"to": "x"}})
# denied_twice: what the CLI refused (its result names them, and an event says why).
DENIED = [
    {"tool_name": "Read", "tool_use_id": "deny1",
     "tool_input": {"file_path": str(Path.home() / ".claude" / "projects" / "p" / "s" / "tool-results" / "b1.txt")},
     "message": "File is in a directory that is denied by your permission settings."},
    {"tool_name": "Bash", "tool_use_id": "deny2", "tool_input": {"command": "cat /tmp/x"},
     "message": "Permission to use Bash with command cat /tmp/x has been denied."},
]
assistant = {"type": "assistant", "message": {"id": "msg_1", "content": content, "usage": USAGE}}
if mode == "api_error":
    assistant["error"] = "overloaded"  # Claude Code's own message about an API error
emit(assistant)
if mode == "refused_tool":
    words = ("<tool_use_error>Error: No such tool available: SendMessage. SendMessage is disabled "
             "for this session, in subagents as well as here.</tool_use_error>")
    emit({"type": "user", "message": {"role": "user", "content": [
        {"type": "tool_result", "content": words, "is_error": True, "tool_use_id": "send1"}]}})
if mode == "denied_twice":
    for denial in DENIED:
        emit({"type": "system", "subtype": "permission_denied", "tool_name": denial["tool_name"],
              "tool_use_id": denial["tool_use_id"], "decision_reason_type": "rule",
              "message": denial["message"], "session_id": session_id})
if mode == "search_budget":
    # As the CLI returns them: one result as text, one as a list of text blocks.
    results = [
        {"type": "tool_result", "tool_use_id": "search1", "content": f'Web search results for query: "q1"\n\n{SEARCH_BUDGET}'},  # fmt: skip
        {"type": "tool_result", "tool_use_id": "search2", "content": [{"type": "text", "text": SEARCH_BUDGET}]},  # fmt: skip
    ]
    emit({"type": "user", "message": {"content": results}})
if mode == "tools" and agent:
    emit(
        {
            "type": "user",
            "message": {
                "content": [
                    {"type": "tool_result", "tool_use_id": "WebSearch", "content": "fake hits"},
                    {
                        "type": "tool_result",
                        "tool_use_id": "WebFetch",
                        "content": [{"type": "text", "text": "fake page"}],
                    },
                ]
            },
        }
    )
if mode.startswith("subagent"):
    nested = {
        "type": "assistant",
        "parent_tool_use_id": "agent-1",
        "message": {
            "id": "msg_sub",
            "content": [
                {
                    "type": "tool_use",
                    "name": "NotebookEdit" if mode == "subagent_bad" else "Read",
                    "id": "sub-1",
                    "input": {},
                }
            ],
        },
    }
    if mode == "subagent_error":
        nested["error"] = "rate_limit"
    emit(nested)
    emit(
        {
            "type": "assistant",
            "parent_tool_use_id": "agent-1",
            "message": {
                "id": "msg_web",
                "content": [
                    {
                        "type": "tool_use",
                        "name": "WebSearch",
                        "id": "sub-web",
                        "input": {"query": "q"},
                    }
                ],
            },
        }
    )
emit({"type": "stream_event", "event": {"type": "message_delta", "usage": {"output_tokens": 400}}})
if mode == "missing_result":
    raise SystemExit(0)
if mode == "mcp":
    emit({"type": "system", "subtype": "init", "mcp_servers": [{"name": "unexpected"}]})
if mode == "denied_event":
    emit({"type": "system", "subtype": "permission_denied"})
if mode == "error_event":
    emit({"type": "error", "message": "fake invocation error"})
if mode == "background":
    workflow = {"type": "system", "task_id": "wf1", "tool_use_id": "toolu_wf1"}
    emit({**workflow, "subtype": "task_started", "description": "Fake literature sweep"})
    turn = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "result": "The search is still running. When it finishes, I'll write index.md.",
        "usage": USAGE,
        "total_cost_usd": COST,
        "num_turns": 1,
        "session_id": session_id,
    }
    emit(turn)
    if os.environ.get("CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS") != "0":
        emit({**workflow, "subtype": "task_updated", "patch": {"status": "killed"}})
        emit({**workflow, "subtype": "task_notification", "status": "stopped"})
        print(
            "Background tasks still running after 600s; terminating. Set "
            "CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0 to wait indefinitely.",
            file=sys.stderr,
            flush=True,
        )
        note(end=time.time())
        raise SystemExit(0)
    emit({**workflow, "subtype": "task_notification", "status": "completed"})
if mode == "failed_task":
    task = {"type": "system", "task_id": "agent1", "tool_use_id": "toolu_agent1"}
    begun = {"subtype": "task_started", "description": "Fake proof check"}
    emit({**task, **begun, "task_type": "local_agent"})
    emit({**task, "subtype": "task_updated", "patch": {"status": "running"}})
    emit({**task, "subtype": "task_updated", "patch": {"status": "failed", "error": STALLED}})
    emit({**task, "subtype": "task_notification", "status": "failed", "summary": STALLED})
if mode == "failed_command":
    shell = {"type": "system", "task_id": "bash1", "tool_use_id": "toolu_bash1"}
    emit({**shell, "subtype": "task_started", "description": "Run the tests", "task_type": "local_bash"})  # fmt: skip
    emit({**shell, "subtype": "task_updated", "patch": {"status": "failed"}})
    emit({**shell, "subtype": "task_notification", "status": "failed", "summary": "exit code 1"})
if research is not None:
    library(research)
    response = "Fake research complete"
elif proposal is not None:
    response = "Fake proposal complete"
    later = proposal["later"]
    if mode != "missing" and not (mode == "missing_second" and later):
        source = "def solve(problem, llm):\n    return llm(problem)\n"
        if later != (mode == "cheaper_second"):
            source = "def solve(problem, llm):\n    draft = llm(problem)\n    return llm(draft)\n"
        if (
            mode == "invalid"
            or (mode == "invalid_first" and not later)
            or (mode == "invalid_second" and later)
        ):
            source = "this is not Python !!!"
        (workspace / "src").mkdir(exist_ok=True)  # the v2 runner does not make it
        (workspace / "src" / "harness.py").write_text(source, encoding="utf-8")
        (workspace / "rationale.md").write_text("Fake rationale", encoding="utf-8")
    journal = re.search(r"This proposal's journal: ([^\n]+)\.\n", prompt)  # the older runner
    if journal:
        (workspace / journal.group(1)).write_text(
            json.dumps(
                {
                    "kind": "web",
                    "source": "https://example.org/reference",
                    "title": "Fake paper",
                    "access": "read",
                    "ideas": "fake",
                    "used_in_harness": True,
                }
            )
            + "\n",
            encoding="utf-8",
        )
else:
    response = f"fake Claude proof {fake_sessions.next_count(workspace / 'counter.txt')}"
result = {
    "type": "result",
    "subtype": "success" if mode != "failed" else "error_max_turns",
    "is_error": mode == "failed",
    "result": (
        "" if mode == "empty" else prompt if "--fake-echo-prompt" in arguments else response
    ),
    "permission_denials": (
        [{"tool_name": "Read"}] if mode == "denied"
        else [{key: d[key] for key in ("tool_name", "tool_use_id", "tool_input")} for d in DENIED]
        if mode == "denied_twice" else []
    ),
    "usage": USAGE,
    "modelUsage": {
        "fake-claude": {
            "inputTokens": 100,
            "outputTokens": 400,
            "cacheReadInputTokens": 2000,
            "cacheCreationInputTokens": 300,
            "costUSD": COST,
        }
    },
    "total_cost_usd": COST,
    "num_turns": 1,
    "session_id": session_id,
}
if "--fake-side-model" in arguments:
    result["modelUsage"]["fake-haiku"] = SIDE_USAGE
    result["total_cost_usd"] = COST + SIDE_USAGE["costUSD"]
if "--fake-no-cost" in arguments:
    del result["total_cost_usd"]
if option("fake-thinking"):
    result["usage"] = {
        **USAGE,
        "output_tokens_details": {"thinking_tokens": int(option("fake-thinking"))},
    }
if mode == "two_results":
    # An ultracode session can end a turn, wake again on a finished workflow and end another.
    first = {**result, "result": "first turn", "total_cost_usd": COST, "num_turns": 1}
    emit(session_result({**first, "modelUsage": json.loads(json.dumps(result["modelUsage"]))}))
    result["total_cost_usd"] = COST * 3
    result["num_turns"] = 3
emit(session_result(result))
note(end=time.time())
