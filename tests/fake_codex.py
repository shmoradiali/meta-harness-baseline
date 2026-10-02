"""Offline CLI stand-in. Never imports or calls a model service."""

import json
import re
import sys
import time
from pathlib import Path

arguments = sys.argv[1:]
mode = next((a.split("=", 1)[1] for a in arguments if a.startswith("--fake-mode=")), "ok")
output = Path(arguments[arguments.index("--output-last-message") + 1])
prompt = sys.stdin.read()
workspace = Path.cwd()

if "--fake-reasoning" in arguments and 'model_reasoning_summary="none"' not in arguments:
    for event_type, text in (
        ("item.started", "Starting a fake summary."),
        ("item.updated", "Checking the fake argument."),
        ("item.completed", "Checked the fake argument; ready to answer."),
    ):
        if mode == "slow" and event_type == "item.completed":
            break
        print(
            json.dumps(
                {
                    "type": event_type,
                    "item": {"id": "reasoning_1", "type": "reasoning", "text": text},
                }
            ),
            flush=True,
        )

if "--fake-policy-warning" in arguments:
    print(
        "codex_core::tools::router: error=exec_command failed: cleanup rejected: blocked by policy",
        file=sys.stderr,
    )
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
    print(json.dumps({"type": "turn.failed", "error": {"message": "fake failure"}}))
    raise SystemExit(0)
if mode == "malformed":
    print("[]")
    raise SystemExit(0)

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
    print(json.dumps({"type": "item.completed", "item": {"type": "mcp_tool_call"}}))
if mode == "tools":
    for item_type in ("command_execution", "file_change", "web_search"):
        print(json.dumps({"type": "item.completed", "item": {"id": item_type, "type": item_type}}))
if mode != "no_response":
    output.write_text("" if mode == "empty_response" else response, encoding="utf-8")
print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": response}}))
if mode != "no_completion":
    print(json.dumps({"type": "turn.completed", "usage": {"input_tokens": 1, "output_tokens": 1}}))
