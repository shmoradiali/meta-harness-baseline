"""Offline Claude Code CLI stand-in. No provider or network access."""

import json
import sys
import time
from pathlib import Path

arguments = sys.argv[1:]
mode = next((a.split("=", 1)[1] for a in arguments if a.startswith("--fake-mode=")), "ok")
prompt = sys.stdin.read()
settings = json.loads(arguments[arguments.index("--settings") + 1])
assert "--safe-mode" in arguments and "--restricted" in arguments
assert "--no-session-persistence" in arguments
assert "--dangerously-skip-permissions" not in arguments
assert settings["sandbox"]["network"]["allowedDomains"] == []
assert not settings["sandbox"]["allowUnsandboxedCommands"]
assert "--continue" not in arguments and "--resume" not in arguments


def emit(event):
    print(json.dumps(event), flush=True)


emit(
    {"type": "system", "subtype": "init", "model": "fake-claude", "mcp_servers": [], "plugins": []}
)
emit({"type": "stream_event", "event": {"type": "message_start", "message": {"id": "msg_1"}}})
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
    content += [
        {"type": "tool_use", "name": name, "id": name, "input": {}}
        for name in ("Read", "WebSearch")
    ]
if mode == "unexpected_tool":
    content.append({"type": "tool_use", "name": "Agent", "id": "agent", "input": {}})
emit({"type": "assistant", "message": {"id": "msg_1", "content": content}})
if mode == "missing_result":
    raise SystemExit(0)
if mode == "mcp":
    emit({"type": "system", "subtype": "init", "mcp_servers": [{"name": "unexpected"}]})
if mode == "denied_event":
    emit({"type": "system", "subtype": "permission_denied"})
counter = Path("counter.txt")
count = int(counter.read_text()) + 1 if counter.exists() else 1
counter.write_text(str(count))
emit(
    {
        "type": "result",
        "subtype": "success" if mode != "failed" else "error_max_turns",
        "is_error": mode == "failed",
        "result": (
            ""
            if mode == "empty"
            else prompt
            if "--fake-echo-prompt" in arguments
            else f"fake Claude proof {count}"
        ),
        "permission_denials": [{"tool_name": "Read"}] if mode == "denied" else [],
        "usage": {"input_tokens": 1, "output_tokens": 2},
        "modelUsage": {"fake-claude": {"inputTokens": 1}},
        "total_cost_usd": 0,
        "num_turns": 1,
    }
)
