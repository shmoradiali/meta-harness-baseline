"""Offline Claude Code CLI stand-in. No provider or network access.

It checks the isolation flags claude_call must pass, accepts every other flag, reads the prompt
from stdin and prints a stream-json trajectory: thinking deltas, an assistant message and one
result event, answering "fake Claude proof N" (calls counted in counter.txt in its working folder).

A run in a proposer workspace (context.json present) acts as the proposer: it writes
src/harness.py and rationale.md like tests/fake_codex.py (the research journal line included) and
answers "Fake proposal complete"; any other run answers "fake Claude proof N".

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
--fake-echo-prompt      answer with the prompt itself
--fake-no-cost          leave total_cost_usd out of the result (cost is then priced from tokens)
--fake-sleep=SECONDS    wait this long before answering
--fake-record=DIR       write DIR/<pid>.json: {"pid", "child" (hang), "start", "end" (when done)}
--fake-thinking=N       the result's usage reports N thinking tokens (output_tokens_details)
--fake-limits=K         the first K runs in a working folder end as Claude Code does when the
                        usage limit is reached (a rejected rate_limit_event and an error result
                        "Claude AI usage limit reached|<epoch>", exit code 1); counted in
                        fake-limits.txt there
--fake-stalls=K         the first K runs in a working folder print nothing and sleep 60 s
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
proposer = (workspace / "context.json").is_file()
if not proposer:
    assert settings["sandbox"]["network"]["allowedDomains"] == []
assert not settings["sandbox"]["allowUnsandboxedCommands"]
assert "--continue" not in arguments and "--resume" not in arguments
started = time.time()


def note(**fields):
    if option("fake-record"):
        path = Path(option("fake-record")) / f"{os.getpid()}.json"
        previous = json.loads(path.read_text()) if path.exists() else {}
        path.write_text(json.dumps({**previous, "pid": os.getpid(), "start": started, **fields}))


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
if mode == "unexpected_tool":
    content.append({"type": "tool_use", "name": "Agent", "id": "agent", "input": {}})
if mode == "bad_tool":
    content.append({"type": "tool_use", "name": "NotebookEdit", "id": "bad", "input": {}})
emit({"type": "assistant", "message": {"id": "msg_1", "content": content, "usage": USAGE}})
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
counter = Path("counter.txt")
count = int(counter.read_text()) + 1 if counter.exists() else 1
if proposer:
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
