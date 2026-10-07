"""Offline Claude Code CLI stand-in. No provider or network access.

It checks the isolation flags claude_call must pass, accepts every other flag, reads the prompt
from stdin and prints a stream-json trajectory: thinking deltas, an assistant message and one
result event, answering "fake Claude proof N" (calls counted in counter.txt in its working folder).

A run in a proposer workspace (context.json present) acts as the proposer: it writes
src/harness.py and rationale.md like tests/fake_codex.py (the research journal line included) and
answers "Fake proposal complete". A run in a research session's working folder (research.json
present, written by `run.py research`) acts as the researcher, with the proposer's isolation: it
writes a fake paper and index.md into the papers folder research.json names (mode missing: no
index.md; mode tidy: it also deletes the folder's .gitkeep) and answers "Fake research complete".
Any other run answers "fake Claude proof N".

--fake-mode=MODE (default ok): ok, slow (sleeps 30 s mid-stream), hang (starts a grandchild sleeper
  process, then sleeps 60 s), exit, malformed, tools, unexpected_tool (Agent), missing_result, mcp,
  denied_event, failed, empty, denied
  proposer runs: missing, missing_second, cheaper_second, invalid, invalid_first, invalid_second
  tools (proposer): WebSearch and WebFetch calls with a tool_result for each
  builtin_plugins  the init event lists Claude Code's own built-in plugins (accepted)
  foreign_plugin   the init event lists a plugin that is not built in (refused)
  subagent         a sub-agent event (parent_tool_use_id) whose tool is allowed
  subagent_bad     a sub-agent event that uses a tool outside the allowed set
  subagent_error   a sub-agent event that carries an API error
  bad_tool         a tool outside the allowed set (NotebookEdit)
  two_results      two result events (the second carries the session totals)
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
--fake-sleep=SECONDS    wait this long before answering
--fake-record=DIR       write DIR/<pid>.json: {"pid", "child" (hang), "start", "end" (when done),
                        "environment" (the variables of ENVIRONMENT as this process got them,
                        null when unset)}
--fake-thinking=N       the result's usage reports N thinking tokens (output_tokens_details)
--fake-limits=K         the first K runs in a working folder end as Claude Code does when the
                        usage limit is reached (a rejected rate_limit_event and an error result
                        "Claude AI usage limit reached|<epoch>", exit code 1); counted in
                        fake-limits.txt there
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
import subprocess
import sys
import time
from pathlib import Path

# Claude reports cache reads and writes apart from input_tokens; Claude Code adds its own cost.
USAGE = {
    "input_tokens": 100,
    "cache_read_input_tokens": 2000,
    "cache_creation_input_tokens": 300,
    "output_tokens": 400,
}
COST = 0.0321
# The environment variables runtime.claude_once may add to the CLI's (--fake-record keeps them).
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


mode = option("fake-mode", "ok")
prompt = sys.stdin.read()
settings = json.loads(arguments[arguments.index("--settings") + 1])
assert "--safe-mode" in arguments and "--restricted" in arguments
assert "--no-session-persistence" in arguments
assert "--dangerously-skip-permissions" not in arguments
workspace = Path.cwd()
researcher = (workspace / "research.json").is_file()
# The researcher runs as the proposer role does (the same settings and isolation).
proposer = (workspace / "context.json").is_file() or researcher
if not proposer:
    assert settings["sandbox"]["network"]["allowedDomains"] == []
assert not settings["sandbox"]["allowUnsandboxedCommands"]
assert "--continue" not in arguments and "--resume" not in arguments
started = time.time()


def note(**fields):
    if option("fake-record"):
        path = Path(option("fake-record")) / f"{os.getpid()}.json"
        previous = json.loads(path.read_text()) if path.exists() else {}
        environment = {name: os.environ.get(name) for name in ENVIRONMENT}
        record = {"pid": os.getpid(), "start": started, "environment": environment, **fields}
        path.write_text(json.dumps({**previous, **record}))


def emit(event):
    print(json.dumps(event), flush=True)


def first_runs(name, limit):
    """Whether this run is one of the first `limit` in the working folder (counted in name)."""
    path = Path.cwd() / name
    done = int(path.read_text()) if path.exists() else 0
    if done >= limit:
        return False
    path.write_text(str(done + 1))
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
    }


note()
if option("fake-stalls") and first_runs("fake-stalls.txt", int(option("fake-stalls"))):
    time.sleep(60)
    raise SystemExit(0)
emit(
    {
        "type": "system",
        "subtype": "init",
        "model": "fake-claude",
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
    emit(rate_limit_event("rejected"))
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "result": "Claude AI usage limit reached|1791140000",
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "total_cost_usd": 0,
            "num_turns": 1,
        }
    )
    raise SystemExit(1)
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
    names = ("Read", "WebSearch", "WebFetch") if proposer else ("Read", "WebSearch")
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
emit({"type": "assistant", "message": {"id": "msg_1", "content": content, "usage": USAGE}})
if mode == "search_budget":
    # As the CLI returns them: one result as text, one as a list of text blocks.
    results = [
        {"type": "tool_result", "tool_use_id": "search1", "content": f'Web search results for query: "q1"\n\n{SEARCH_BUDGET}'},  # fmt: skip
        {"type": "tool_result", "tool_use_id": "search2", "content": [{"type": "text", "text": SEARCH_BUDGET}]},  # fmt: skip
    ]
    emit({"type": "user", "message": {"content": results}})
if mode == "tools" and proposer:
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
    agent = {"type": "system", "task_id": "agent1", "tool_use_id": "toolu_agent1"}
    started = {"subtype": "task_started", "description": "Fake proof check"}
    emit({**agent, **started, "task_type": "local_agent"})
    emit({**agent, "subtype": "task_updated", "patch": {"status": "running"}})
    emit({**agent, "subtype": "task_updated", "patch": {"status": "failed", "error": STALLED}})
    emit({**agent, "subtype": "task_notification", "status": "failed", "summary": STALLED})
if mode == "failed_command":
    shell = {"type": "system", "task_id": "bash1", "tool_use_id": "toolu_bash1"}
    emit({**shell, "subtype": "task_started", "description": "Run the tests", "task_type": "local_bash"})  # fmt: skip
    emit({**shell, "subtype": "task_updated", "patch": {"status": "failed"}})
    emit({**shell, "subtype": "task_notification", "status": "failed", "summary": "exit code 1"})
counter = Path("counter.txt")
count = int(counter.read_text()) + 1 if counter.exists() else 1
if researcher:
    request = json.loads((workspace / "research.json").read_text(encoding="utf-8"))
    papers = Path(request["papers_dir"])
    if mode == "tidy":  # "nothing else" taken literally: the .gitkeep goes too
        (papers / ".gitkeep").unlink(missing_ok=True)
    (papers / "doe-2026-fake-paper.pdf").write_bytes(b"%PDF-1.4 fake paper\n")
    if mode != "missing":
        (papers / "index.md").write_text(
            f"# Fake research\n\nTask: {request['task']}\n\n"
            "| rank | title | quality | relevance | date | sum |\n|---|---|---|---|---|---|\n"
            "| 1 | Fake paper | 8 | 9 | 10 | 27 |\n",
            encoding="utf-8",
        )
    response = "Fake research complete"
elif proposer:
    response = "Fake proposal complete"
    second = json.loads((workspace / "context.json").read_text())["iteration"] > 1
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
        (workspace / "src" / "harness.py").write_text(source, encoding="utf-8")
        (workspace / "rationale.md").write_text("Fake rationale", encoding="utf-8")
    journal = re.search(r"This proposal's journal: ([^\n]+)\.\n", prompt)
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
    counter.write_text(str(count))
    response = f"fake Claude proof {count}"
result = {
    "type": "result",
    "subtype": "success" if mode != "failed" else "error_max_turns",
    "is_error": mode == "failed",
    "result": (
        "" if mode == "empty" else prompt if "--fake-echo-prompt" in arguments else response
    ),
    "permission_denials": [{"tool_name": "Read"}] if mode == "denied" else [],
    "usage": USAGE,
    "modelUsage": {"fake-claude": {"inputTokens": 100, "outputTokens": 400, "costUSD": COST}},
    "total_cost_usd": COST,
    "num_turns": 1,
}
if "--fake-no-cost" in arguments:
    del result["total_cost_usd"]
if option("fake-thinking"):
    result["usage"] = {
        **USAGE,
        "output_tokens_details": {"thinking_tokens": int(option("fake-thinking"))},
    }
if mode == "two_results":
    # An ultracode session can end a turn, wake again on a finished workflow and end another.
    emit({**result, "result": "first turn", "total_cost_usd": COST, "num_turns": 1})
    result["total_cost_usd"] = COST * 3
    result["num_turns"] = 3
emit(result)
note(end=time.time())
