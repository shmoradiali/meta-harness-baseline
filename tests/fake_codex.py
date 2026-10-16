"""Offline `codex exec` stand-in. Never imports or calls a model service.

It accepts and ignores every flag runtime.py builds (unknown -c values included), reads the prompt
from stdin, writes the final message to --output-last-message and prints `codex exec --json`
events. Which session it is, it learns as tests/fake_claude.py does (the stand-in protocol of
SPEC_v2 8.8): inputs.json in its working folder ({"step": ..., "values": {...}}) with step
"proposal" writes src/harness.py and rationale.md, with step "find_papers" a library in
values["papers_dir"] (index.md with a table of values["keep_top"] rows and one <slug>.pdf per row);
the older runner's context.json and research.json still work. A call with --output-schema is the
judge: tests/fake_codex_judge.py answers it, with the same flags (--fake-judge=MODE, default pass).
Any other run answers "fake proof N", counting calls in counter.txt in its working folder.

Sessions: every run prints thread.started with a thread id. A call without --ephemeral keeps its
session: a new id (a uuid) recorded in fake-sessions.json in the working folder, a list of
{"session_id", "resumed", "prompt_sha256", "pid"} (tests/fake_sessions.py). `codex exec ... resume
<id> -` resumes one: the same id again, recorded with resumed true; an id that is not recorded (or
mode resume-missing) ends with an error event "thread/resume failed: no rollout found for thread
id <id>" and exit 1. A call with --ephemeral prints the id "fake-thread" and records nothing. As
the real CLI's, a kept thread's turn.completed has the thread's total: a resumed thread's goes on
from what its earlier turns reported (fake-totals.json).

--fake-mode=MODE (default ok):
  ok              a normal completion
  slow            sleeps 30 s before completing (with --fake-reasoning: no completed summary)
  hang            starts a grandchild sleeper process, then sleeps 60 s (never completes)
  exit            exit code 7 with a message on stderr
  fail-then-ok    the first --fake-failures=K (default 1) runs in a working folder report their
                  usage, then exit 7 (a transient failure); later runs complete normally. The
                  failures are counted in fake-failures.txt in the working folder. With
                  --fake-status=N the failures are the provider's HTTP N refusal instead (error
                  and turn.failed events, no usage, exit code 1): 400 is permanent, 429 passes.
                  403 prints what Codex printed while the provider's edge network refused its
                  websocket (2026-10-05): "unexpected status 403 Forbidden ..."; it passes too.
  failed          turn.failed
  malformed       a JSON line that is not an object
  error-event     a top-level error event ("Reconnecting..."), then a normal completion
  error-item      an error item, then a normal completion
  todo            a todo_list item, then a normal completion
  collab          a collab_tool_call item (a tool no session may use: a warning)
  mcp             an mcp_tool_call item (a tool no session may use: a warning)
  tools           command_execution, file_change and web_search items
  policy          a "blocked by read-only policy" line on stderr
  no_response / empty_response / no_completion
  missing, missing_second, cheaper_second, invalid, invalid_first, invalid_second: proposer runs
  too-many, no-index, usage-limit (the first run in the working folder fails at the usage limit,
  counted in fake-usage-limit.txt), resume-missing: researcher runs (see fake_claude.py)
--fake-reasoning        reasoning item snapshots (unless model_reasoning_summary="none")
--fake-policy-warning   a "blocked by policy" line on stderr
--fake-echo-prompt      answer with the prompt itself
--fake-sleep=SECONDS    wait this long before answering
--fake-record=DIR       write DIR/<pid>.json: {"pid", "child" (hang), "start", "end" (when done)}
--fake-usage=JSON       the turn.completed usage (default USAGE below)
--fake-limits=K         the first K runs in a working folder fail as Codex does when the account's
                        usage limit is reached (an error event and turn.failed saying "You've hit
                        your usage limit...", exit code 1, an empty --output-last-message file as
                        the real CLI leaves it); counted in fake-limits.txt there
--fake-stalls=K         the first K runs in a working folder print nothing and sleep 60 s (a
                        startup stall); counted in fake-stalls.txt there
--fake-full=WHICH       runs that fail as Codex does when the thread's context window is full (an
                        error event and turn.failed: "Codex ran out of room in the model's context
                        window. ...", exit code 1), after thread.started: WHICH is resume (every
                        `resume` run; a new thread works) or all
--fake-signed-out       every run fails as Codex does when it cannot refresh its login (an error
                        event and turn.failed: "... you have since logged out or signed in to
                        another account. Please sign in again.", exit code 1)
--fake-child-mb=MB      start a child process holding about MB of memory while answering
--fake-session-file     (a kept thread, CODEX_HOME set) as soon as the thread starts, its session file
                        in CODEX_HOME holds one request of the call (PARTIAL), which the thread's
                        total includes from then on, as Codex keeps a request that a killed turn made
--fake-env              write fake-env.json in the working folder: the environment variables this
                        process got, among VISIBLE (the tags, TMPDIR, HOME, PATH, and names that must
                        never reach a CLI: SSH_AUTH_SOCK, CLAUDE_CODE_MESSAGING_TOKEN, CLAUDECODE)
--fake-detach           start stand-ins that outlive the call (tests/fake_detach.py: a background
                        child, a setsid one, a nohup one, a double-forked daemon), then answer
--fake-sub-agents=KIND  Codex's sub-agents, as Codex 0.160.0 shows them for a call without
                        --ephemeral: a collab_tool_call item (wait_agent) in the stream, and session
                        files in $CODEX_HOME/sessions/<local date>/ (only when CODEX_HOME is set,
                        so that a test never writes the user's Codex home): the call's thread names
                        its sub-agent /root/helper (SubAgentActivity), helper (SUB_AGENT_USAGE, two
                        token_usage_records) has its own sub-agent /root/helper/grand, and a thread
                        of another session lies next to them. KIND:
                          tree      as above
                          missing   the call's thread also names a sub-agent that has no file
                          earlier   helper is a thread of an earlier call: its file also holds a
                                    request from an hour ago (EARLIER), which is not this call's
                          limit     helper's second request hit the account's usage limit (its
                                    task_complete has the error usage_limit_exceeded); no grand
                          other     the sub-agents ran at the effort low (their turn_context)
                          none      the call's thread started no sub-agent
                          no-files  no session file at all

`codex app-server` stand-in (the word app-server among the arguments): JSON-RPC lines on stdio;
answers initialize and account/rateLimits/read with a weekly window --fake-used=PERCENT (default
12) used, plan "pro". --fake-app-server=silent never answers; =exit exits at once. With
`--enable goals` among the arguments (a goal session) it is the goal-capable stand-in of
tests/fake_appserver.py instead, which takes its own --fake-goal=... options.
"""

import json
import os
import re
import runpy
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
           "SSH_AUTH_SOCK", "CLAUDE_CODE_MESSAGING_TOKEN", "CLAUDECODE", "PYTHONPATH",
           "MH_CODEX_API_KEY", "TMPPREFIX", "CPLUS_INCLUDE_PATH")

# Inclusive counts, as Codex reports them: input includes cached and cache-write tokens, output
# includes reasoning. At 10 / 1 / 12.5 / 50 USD per million: 0.003 + 0.0008 + 0.00125 + 0.015.
USAGE = {
    "input_tokens": 1200,
    "cached_input_tokens": 800,
    "cache_write_input_tokens": 100,
    "output_tokens": 300,
    "reasoning_output_tokens": 200,
}
# Codex's words for its websocket refused at the provider's edge network (its log, 2026-10-05).
FORBIDDEN = (
    "unexpected status 403 Forbidden: Unknown error, url: "
    "wss://chatgpt.com/backend-api/codex/responses, cf-ray: 8f0c1d2e3a4b5c6d-SJC"
)
LIMIT_WORDS = (
    "You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit "
    "https://chatgpt.com/codex/settings/usage to purchase more credits or try again in 3 days."
)
# What each sub-agent of --fake-sub-agents spends (Codex's names, inclusive counts), and what helper
# had spent in an earlier call (--fake-sub-agents=earlier).
SUB_AGENT_USAGE = {
    "helper": {
        "input_tokens": 52000,
        "cached_input_tokens": 2000,
        "cache_write_input_tokens": 0,
        "output_tokens": 520,
        "reasoning_output_tokens": 20,
    },
    "grand": {
        "input_tokens": 63000,
        "cached_input_tokens": 3000,
        "cache_write_input_tokens": 300,
        "output_tokens": 630,
        "reasoning_output_tokens": 30,
    },
}
# What --fake-session-file's request spent (it lies in the session file before the turn ends).
PARTIAL = {
    "input_tokens": 5000,
    "cached_input_tokens": 1000,
    "cache_write_input_tokens": 0,
    "output_tokens": 500,
    "reasoning_output_tokens": 200,
}
EARLIER = {
    "input_tokens": 9000,
    "cached_input_tokens": 900,
    "cache_write_input_tokens": 0,
    "output_tokens": 90,
    "reasoning_output_tokens": 9,
}

arguments = sys.argv[1:]


def option(name, default=None):
    prefix = f"--{name}="
    return next((a[len(prefix) :] for a in arguments if a.startswith(prefix)), default)


def emit(event):
    print(json.dumps(event), flush=True)


def read_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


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


def stamp(moment):
    """A timestamp of a Codex session file: UTC, milliseconds, Z."""
    millis = int(moment * 1000) % 1000
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(moment)) + f".{millis:03d}Z"


def write_session(home, thread, meta, events, moment):
    """A session file as Codex writes it: sessions/<local date>/rollout-<local time>-<id>.jsonl,
    its first line the session_meta."""
    folder = Path(home) / "sessions" / time.strftime("%Y/%m/%d", time.localtime(moment))
    folder.mkdir(parents=True, exist_ok=True)
    name = f"rollout-{time.strftime('%Y-%m-%dT%H-%M-%S', time.localtime(moment))}-{thread}.jsonl"
    first = {"timestamp": stamp(moment), "type": "session_meta", "payload": {"id": thread, **meta}}
    lines = [first, *events]
    (folder / name).write_text("".join(json.dumps(line) + "\n" for line in lines), "utf-8")


def session_line(moment, kind, payload):
    """One line of a Codex session file."""
    return {"timestamp": stamp(moment), "type": kind, "payload": payload}


def token_count(moment, total):
    """A token_count event: the thread's running total."""
    total = {**total, "total_tokens": total["input_tokens"] + total["output_tokens"]}
    info = {"total_token_usage": total, "last_token_usage": total, "model_context_window": 258400}
    payload = {"type": "token_count", "info": info, "rate_limits": None}
    return session_line(moment, "event_msg", payload)


def usage_record(moment, thread, root, turn, usage):
    """The token_usage_record of one request of `thread` (root_turn_id: the call's turn)."""
    usage = {**usage, "total_tokens": usage["input_tokens"] + usage["output_tokens"]}
    payload = {"thread_id": thread, "turn_id": f"turn-{thread[:8]}", "session_id": root,
               "root_turn_id": turn, "response_id": f"resp_{uuid.uuid4().hex[:8]}",
               "usage": usage}
    return session_line(moment, "token_usage_record", payload)


def turn_context(moment, thread, model, effort):
    payload = {"turn_id": f"turn-{thread[:8]}", "model": model, "effort": effort}
    return session_line(moment, "turn_context", payload)


def task_complete(moment, thread, error=None):
    payload = {"type": "task_complete", "turn_id": f"turn-{thread[:8]}",
               "last_agent_message": None if error else "done"}
    if error:
        payload["error"] = error
    return session_line(moment, "event_msg", payload)


def activity(moment, thread, child, path, kind="started"):
    """A SubAgentActivity item of `thread` about its sub-agent `child`."""
    item = {"type": "SubAgentActivity", "id": f"call_{child[:8]}", "kind": kind,
            "agent_thread_id": child, "agent_path": path}
    payload = {"type": "item_completed", "thread_id": thread, "turn_id": "turn-1", "item": item}
    return session_line(moment, "event_msg", payload)


def sub_agent_meta(root, parent, path, depth):
    """The session_meta of a sub-agent's thread (Codex 0.160.0's fields)."""
    spawn = {"parent_thread_id": parent, "depth": depth, "agent_path": path,
             "agent_nickname": "Erdos", "agent_role": None}
    return {"session_id": root, "forked_from_id": parent, "parent_thread_id": parent,
            "source": {"subagent": {"thread_spawn": spawn}}, "thread_source": "subagent",
            "agent_path": path, "originator": "codex_exec", "cli_version": "0.160.0"}


def halves(usage):
    """Two requests that together spend `usage`."""
    first = {key: value // 2 for key, value in usage.items()}
    return first, {key: value - first[key] for key, value in usage.items()}


def sub_agent_files(root, kind):
    """The session files of --fake-sub-agents (see the top of this file), as Codex 0.160.0 writes
    them: a sub-agent's file begins with its own session_meta, then copies of its parent's
    session_meta and turn_context (it is a fork), then its own turn_context and one
    token_usage_record per request."""
    home = os.environ.get("CODEX_HOME")
    if not home or kind == "no-files":
        return
    now = time.time()
    model = arguments[arguments.index("--model") + 1] if "--model" in arguments else None
    effort = config.get("model_reasoning_effort", "").strip('"') or None
    turn = f"turn-{root[:8]}"
    helper, grand, lost, stranger = (str(uuid.uuid4()) for _ in range(4))
    root_meta = {"session_id": root, "source": "exec", "thread_source": "user"}
    root_lines = [turn_context(now, root, model, effort),
                  usage_record(now, root, root, turn, USAGE)]
    if kind != "none":
        root_lines.append(activity(now, root, helper, "/root/helper"))
    if kind == "missing":
        root_lines.append(activity(now, root, lost, "/root/lost"))
    root_lines += [token_count(now, USAGE), task_complete(now, root)]
    write_session(home, root, root_meta, root_lines, now)
    other = {"session_id": stranger, "source": "vscode", "thread_source": "user"}
    lines = [usage_record(now, stranger, stranger, "turn-other", SUB_AGENT_USAGE["helper"])]
    write_session(home, stranger, other, lines, now)
    if kind == "none":
        return
    usage = SUB_AGENT_USAGE["helper"]
    forked = [session_line(now, "session_meta", {"id": root, **root_meta}), root_lines[0]]
    meta = sub_agent_meta(root, root, "/root/helper", 1)
    own = "low" if kind == "other" else effort
    if kind == "earlier":  # begun an hour ago by an earlier call of the same thread
        then = now - 3600
        lines = [*forked, turn_context(then, helper, model, own),
                 usage_record(then, helper, root, "turn-earlier", EARLIER),
                 task_complete(then, helper), turn_context(now, helper, model, own),
                 usage_record(now, helper, root, turn, usage), task_complete(now, helper)]
        return write_session(home, helper, meta, lines, then)
    first, second = halves(usage)
    lines = [*forked, turn_context(now, helper, model, own),
             usage_record(now, helper, root, turn, first)]
    if kind == "limit":  # its next request hit the account's usage limit
        error = {"message": LIMIT_WORDS, "codex_error_info": "usage_limit_exceeded"}
        lines.append(task_complete(now, helper, error))
        return write_session(home, helper, meta, lines, now)
    lines += [activity(now, helper, grand, "/root/helper/grand"),
              usage_record(now, helper, root, turn, second), token_count(now, usage),
              task_complete(now, helper)]
    write_session(home, helper, meta, lines, now)
    meta = sub_agent_meta(root, helper, "/root/helper/grand", 2)
    parent = {"id": helper, **sub_agent_meta(root, root, "/root/helper", 1)}
    lines = [session_line(now, "session_meta", parent), turn_context(now, grand, model, own),
             usage_record(now, grand, root, turn, SUB_AGENT_USAGE["grand"]),
             task_complete(now, grand)]
    write_session(home, grand, meta, lines, now)


mode = option("fake-mode", "ok")
if "app-server" in arguments:
    if "goals" in arguments:  # `--enable goals`: a goal session, see fake_appserver.py
        import fake_appserver

        raise SystemExit(fake_appserver.main(arguments))
    behaviour = option("fake-app-server", "ok")
    if behaviour == "exit":
        raise SystemExit(0)
    for line in sys.stdin:
        if behaviour == "silent":
            continue
        message = json.loads(line)
        if message.get("method") == "initialize":
            emit({"id": message["id"], "result": {"userAgent": "fake-codex"}})
        elif message.get("method") == "account/rateLimits/read":
            emit({"method": "account/updated", "params": {}})  # a notification comes first
            window = {
                "usedPercent": float(option("fake-used", "12")),
                "windowDurationMins": 10080,
                "resetsAt": 1791649763,
            }
            emit(
                {
                    "id": message["id"],
                    "result": {
                        "rateLimits": {
                            "primary": window,
                            "secondary": None,
                            "credits": {"hasCredits": True, "unlimited": False, "balance": "10"},
                            "planType": "pro",
                        }
                    },
                }
            )
    raise SystemExit(0)
assert "exec" in arguments and "--json" in arguments, "expected codex exec --json"
if "--output-schema" in arguments:  # the judge: tests/fake_codex_judge.py answers it
    runpy.run_path(str(Path(__file__).with_name("fake_codex_judge.py")), run_name="__main__")
    raise SystemExit(0)
config = {}
for index, argument in enumerate(arguments[:-1]):
    if argument == "-c":
        key, _, value = arguments[index + 1].partition("=")
        config[key] = value  # Unknown keys and values are accepted and ignored.
output = Path(arguments[arguments.index("--output-last-message") + 1])
prompt = sys.stdin.read()
workspace = Path.cwd()
started = time.time()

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

# The session: a resumed one (`resume <id>`), a kept one (no --ephemeral) or neither.
resumed = arguments[arguments.index("resume") + 1] if "resume" in arguments else None
if resumed is not None:
    if mode == "resume-missing" or resumed not in fake_sessions.known(workspace):
        words = f"thread/resume failed: no rollout found for thread id {resumed}"
        emit({"type": "error", "message": words})
        print(f"Error: {words}", file=sys.stderr)
        raise SystemExit(1)
thread = resumed or ("fake-thread" if "--ephemeral" in arguments else str(uuid.uuid4()))
if "--ephemeral" not in arguments:
    fake_sessions.record(workspace, thread, resumed is not None, prompt)


def completed(usage):
    """turn.completed as Codex prints it: a kept thread's total (what its earlier turns reported,
    and this one), which the thread keeps; an ephemeral call's own usage."""
    if "--ephemeral" not in arguments:
        usage = fake_sessions.added(fake_sessions.total(workspace, thread) or {}, usage)
        fake_sessions.keep_total(workspace, thread, usage)
    emit({"type": "turn.completed", "usage": usage})


def note(**fields):
    if option("fake-record"):
        path = Path(option("fake-record")) / f"{os.getpid()}.json"
        previous = json.loads(path.read_text()) if path.exists() else {}
        record = {**previous, "pid": os.getpid(), "start": started, **fields}
        path.write_text(json.dumps({**record, "arguments": arguments}))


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
memory_child = None
if option("fake-child-mb"):
    # A tool process holding memory while the call runs (the sampler counts it as "tool").
    megabytes = int(option("fake-child-mb"))
    memory_child = subprocess.Popen(
        [sys.executable, "-c", f"b = bytearray({megabytes} << 20); import time; time.sleep(60)"]
    )
    time.sleep(0.5)
emit({"type": "thread.started", "thread_id": thread})
if "--fake-session-file" in arguments and os.environ.get("CODEX_HOME") and "--ephemeral" not in arguments:
    moment = time.time()
    meta = {"session_id": thread, "source": "exec", "thread_source": "user"}
    lines = [usage_record(moment, thread, thread, f"turn-{uuid.uuid4().hex[:8]}", PARTIAL)]
    write_session(os.environ["CODEX_HOME"], f"{thread}", meta, lines, moment)
    fake_sessions.keep_total(workspace, thread,
                             fake_sessions.added(fake_sessions.total(workspace, thread) or {}, PARTIAL))
limited = mode == "usage-limit" and first_runs("fake-usage-limit.txt", 1)
if limited or (option("fake-limits") and first_runs("fake-limits.txt", int(option("fake-limits")))):
    emit({"type": "turn.started"})
    emit({"type": "error", "message": LIMIT_WORDS})
    emit({"type": "turn.failed", "error": {"message": LIMIT_WORDS}})
    # As the real CLI does on a failed turn: "no last agent message; wrote empty content".
    output.write_text("", encoding="utf-8")
    print(f"Warning: no last agent message; wrote empty content to {output}", file=sys.stderr)
    raise SystemExit(1)
full = option("fake-full")
if full == "all" or (full == "resume" and resumed is not None):
    # Codex 0.160.0's words when the thread's history no longer fits the model's context window.
    words = (
        "Codex ran out of room in the model's context window. Start a new thread or clear earlier "
        "history before retrying."
    )
    emit({"type": "turn.started"})
    emit({"type": "error", "message": words})
    emit({"type": "turn.failed", "error": {"message": words}})
    output.write_text("", encoding="utf-8")
    raise SystemExit(1)
if "--fake-signed-out" in arguments:
    words = (
        "Your access token could not be refreshed because you have since logged out or signed in "
        "to another account. Please sign in again."
    )
    emit({"type": "turn.started"})
    emit({"type": "error", "message": words})
    emit({"type": "turn.failed", "error": {"message": words}})
    output.write_text("", encoding="utf-8")
    raise SystemExit(1)
emit({"type": "turn.started"})
if "--fake-reasoning" in arguments and config.get("model_reasoning_summary") != '"none"':
    for event_type, text in (
        ("item.started", "Starting a fake summary."),
        ("item.updated", "Checking the fake argument."),
        ("item.completed", "Checked the fake argument; ready to answer."),
    ):
        if mode == "slow" and event_type == "item.completed":
            break
        emit({"type": event_type, "item": {"id": "reasoning_1", "type": "reasoning", "text": text}})

if "--fake-policy-warning" in arguments:
    print(
        "codex_core::tools::router: error=exec_command failed: cleanup rejected: blocked by policy",
        file=sys.stderr,
    )
if mode == "fail-then-ok":
    failures = workspace / "fake-failures.txt"
    failed = int(failures.read_text()) if failures.exists() else 0
    if failed < int(option("fake-failures", "1")):
        write_count(failures, failed + 1)
        status = option("fake-status")
        if status == "403":
            # What Codex printed while the provider's edge network refused its websocket
            # (2026-10-05): its own reconnects, then the failed turn; exit code 1.
            emit({"type": "error", "message": f"Reconnecting... 1/5 ({FORBIDDEN})"})
            emit({"type": "error", "message": FORBIDDEN})
            emit({"type": "turn.failed", "error": {"message": FORBIDDEN}})
            note(end=time.time())
            raise SystemExit(1)
        if status:
            # The provider's own refusal, as the real CLI prints it (a JSON body in an error
            # event and in turn.failed), then exit code 1; no tokens were spent.
            body = json.dumps(
                {
                    "type": "error",
                    "status": int(status),
                    "error": {"type": "invalid_request_error", "message": "fake provider refusal"},
                }
            )
            emit({"type": "error", "message": body})
            emit({"type": "turn.failed", "error": {"message": body}})
            note(end=time.time())
            raise SystemExit(1)
        # Tokens were spent before the failure: the run's tokens must include them.
        completed(USAGE)
        output.write_text("", encoding="utf-8")  # as the real CLI leaves it on a failure
        print("fake transient provider failure", file=sys.stderr)
        note(end=time.time())
        raise SystemExit(7)
if mode == "hang":
    # A tool process in the same process group, as a shell command would be.
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    note(child=child.pid)
    time.sleep(60)
if option("fake-sleep"):
    time.sleep(float(option("fake-sleep")))
if mode == "slow":
    time.sleep(30)
if mode == "exit":
    print("fake provider unavailable", file=sys.stderr)
    raise SystemExit(7)
if mode == "policy":
    print(
        "codex_core::tools::context: error=writing is blocked by read-only policy", file=sys.stderr
    )
if mode == "failed":
    emit({"type": "turn.failed", "error": {"message": "fake failure"}})
    raise SystemExit(0)
if mode == "malformed":
    print("[]")
    raise SystemExit(0)
if mode == "error-event":
    emit(
        {"type": "error", "message": "Reconnecting... 1/5 (stream disconnected before completion)"}
    )
if mode == "error-item":
    emit(
        {
            "type": "item.completed",
            "item": {"id": "item_error", "type": "error", "message": "fake tool warning"},
        }
    )
if mode == "todo":
    todo = {
        "id": "item_todo",
        "type": "todo_list",
        "items": [{"text": "Check", "completed": False}],
    }
    emit({"type": "item.started", "item": todo})
    emit(
        {
            "type": "item.completed",
            "item": {**todo, "items": [{"text": "Check", "completed": True}]},
        }
    )

if research is not None:
    # The researcher's work: the papers it keeps, and index.md (unless no-index or missing).
    papers = Path(research["papers_dir"])
    papers.mkdir(parents=True, exist_ok=True)
    keep = int(research.get("keep_top") or 1)
    count = keep + 2 if mode == "too-many" else keep
    rows = []
    for number in range(1, count + 1):
        name = f"doe-2026-fake-paper-{number}.pdf"
        (papers / name).write_bytes(b"%PDF-1.4 fake\n")
        rows.append(f"| {number} | Fake paper {number} | 8 | 9 | 10 | 37 | {name} |")
    if mode not in ("no-index", "missing"):
        table = "| rank | title | quality | relevance | date | total | file |\n" + "|---" * 7
        (papers / "index.md").write_text(
            f"# Research library\n\nTask: {research.get('task')}\n\nA fake summary.\n\n"
            + table
            + "|\n"
            + "\n".join(rows)
            + "\n",
            encoding="utf-8",
        )
    response = "Fake research complete"
elif proposal is not None:
    second = proposal["later"]
    if mode != "missing" and not (mode == "missing_second" and second):
        source = "def solve(problem, llm):\n    return llm(problem)\n"
        if second != (mode == "cheaper_second"):
            source = "def solve(problem, llm):\n    draft = llm(problem)\n    return llm(draft)\n"
        if (
            mode == "invalid"
            or (mode == "invalid_first" and not second)
            or (mode == "invalid_second" and second)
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
    response = "Fake proposal complete"
else:
    response = f"fake proof {fake_sessions.next_count(workspace / 'counter.txt')}"

if "--fake-echo-prompt" in arguments:
    response = prompt

if mode == "mcp":
    emit({"type": "item.completed", "item": {"type": "mcp_tool_call"}})
if mode == "collab":
    emit(
        {
            "type": "item.completed",
            "item": {"id": "item_collab", "type": "collab_tool_call", "tool": "spawn_agent"},
        }
    )
if mode == "tools":
    for item_type in ("command_execution", "file_change", "web_search"):
        emit({"type": "item.completed", "item": {"id": item_type, "type": item_type}})
if option("fake-sub-agents"):
    # The wait for the sub-agents, as `codex exec --json` shows it; spawn_agent shows nothing.
    wait = {"id": "item_wait", "type": "collab_tool_call", "tool": "wait",
            "sender_thread_id": thread, "receiver_thread_ids": [], "prompt": None,
            "agents_states": {}, "status": "completed"}
    emit({"type": "item.started", "item": {**wait, "status": "in_progress"}})
    emit({"type": "item.completed", "item": wait})
    sub_agent_files(thread, option("fake-sub-agents"))
if mode != "no_response":
    output.write_text("" if mode == "empty_response" else response, encoding="utf-8")
emit({"type": "item.completed", "item": {"type": "agent_message", "text": response}})
if mode != "no_completion":
    completed(json.loads(option("fake-usage")) if option("fake-usage") else USAGE)
if memory_child is not None:
    memory_child.kill()
note(end=time.time())
