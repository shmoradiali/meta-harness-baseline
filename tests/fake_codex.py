"""Offline `codex exec` stand-in. Never imports or calls a model service.

It accepts and ignores every flag codex_call builds (unknown -c values included), reads the prompt
from stdin, writes the final message to --output-last-message and prints `codex exec --json`
events. A run in a proposer workspace (context.json present) writes src/harness.py; any other run
answers "fake proof N", counting calls in counter.txt in its working folder.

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
  failed          turn.failed
  malformed       a JSON line that is not an object
  error-event     a top-level error event ("Reconnecting..."), then a normal completion
  error-item      an error item, then a normal completion
  todo            a todo_list item, then a normal completion
  collab          a collab_tool_call item (codex_call must reject it)
  mcp             an mcp_tool_call item (codex_call must reject it)
  tools           command_execution, file_change and web_search items
  policy          a "blocked by read-only policy" line on stderr
  no_response / empty_response / no_completion
  missing, missing_second, cheaper_second, invalid, invalid_first, invalid_second: proposer runs
--fake-reasoning        reasoning item snapshots (unless model_reasoning_summary="none")
--fake-policy-warning   a "blocked by policy" line on stderr
--fake-echo-prompt      answer with the prompt itself
--fake-sleep=SECONDS    wait this long before answering
--fake-record=DIR       write DIR/<pid>.json: {"pid", "child" (hang), "start", "end" (when done)}
--fake-usage=JSON       the turn.completed usage (default USAGE below)
"""

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

# Inclusive counts, as Codex reports them: input includes cached and cache-write tokens, output
# includes reasoning. At 10 / 1 / 12.5 / 50 USD per million: 0.003 + 0.0008 + 0.00125 + 0.015.
USAGE = {
    "input_tokens": 1200,
    "cached_input_tokens": 800,
    "cache_write_input_tokens": 100,
    "output_tokens": 300,
    "reasoning_output_tokens": 200,
}

arguments = sys.argv[1:]


def option(name, default=None):
    prefix = f"--{name}="
    return next((a[len(prefix) :] for a in arguments if a.startswith(prefix)), default)


def emit(event):
    print(json.dumps(event), flush=True)


mode = option("fake-mode", "ok")
assert "exec" in arguments and "--json" in arguments, "expected codex exec --json"
config = {}
for index, argument in enumerate(arguments[:-1]):
    if argument == "-c":
        key, _, value = arguments[index + 1].partition("=")
        config[key] = value  # Unknown keys and values are accepted and ignored.
output = Path(arguments[arguments.index("--output-last-message") + 1])
prompt = sys.stdin.read()
workspace = Path.cwd()
started = time.time()


def note(**fields):
    if option("fake-record"):
        path = Path(option("fake-record")) / f"{os.getpid()}.json"
        previous = json.loads(path.read_text()) if path.exists() else {}
        path.write_text(json.dumps({**previous, "pid": os.getpid(), "start": started, **fields}))


note()

emit({"type": "thread.started", "thread_id": "fake-thread"})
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
        failures.write_text(str(failed + 1))
        status = option("fake-status")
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
        # Tokens were spent before the failure: the run's cost must include them.
        emit({"type": "turn.completed", "usage": USAGE})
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

if (workspace / "context.json").is_file():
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
    response = "Fake proposal complete"
else:
    scratch = workspace / "counter.txt"
    count = int(scratch.read_text()) + 1 if scratch.exists() else 1
    scratch.write_text(str(count))
    response = f"fake proof {count}"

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
if mode != "no_response":
    output.write_text("" if mode == "empty_response" else response, encoding="utf-8")
emit({"type": "item.completed", "item": {"type": "agent_message", "text": response}})
if mode != "no_completion":
    usage = json.loads(option("fake-usage")) if option("fake-usage") else USAGE
    emit({"type": "turn.completed", "usage": usage})
note(end=time.time())
