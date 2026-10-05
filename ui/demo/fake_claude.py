"""Offline stand-in for the Claude Code CLI (`claude --print --output-format stream-json`), used
only by the UI's demo, as the proposer and as the second base model.

It never opens a network connection and never contacts a model provider. It accepts every flag
runtime.claude_call passes, reads the prompt from stdin and prints the same kind of stream-json
events as the real CLI: thinking deltas, assistant messages, tool calls with their results, and one
result event with usage and a cost. It plays two parts:

* proposer - the working folder holds context.json: a new harness in src/ and rationale.md, written
  with Write tool calls after Read and Bash calls, like the Claude Code proposer of the shipped
  workflow. A prompt that starts with the line `ultracode` also gets a sub-agent (Agent tool call
  and events that carry parent_tool_use_id) and the tools it may use are only those in --tools;
* base model - anything else: an answer that follows the prompt's protocol (see stand_in.student).

Every answer is canned text. MH_DEMO_SPEED scales the pauses (0 = none). MH_DEMO_SCENARIO may
contain failproposeN, invalidN or crashN for the proposer, as for fake_codex.py.
"""

import json
import os
import sys
import uuid
from pathlib import Path

import stand_in

# Made-up demo usage, priced like the shipped claude-opus-5-5 settings (USD per million tokens).
PRICES = {"input": 10.0, "cache_read": 0.25, "cache_write": 12.5, "output": 50.0}


def emit(event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


def shell(command):
    return {"command": command, "description": "demo"}


class Proposal:
    """The events of one proposer session. Ids are numbered; `parent` marks a sub-agent's events."""

    def __init__(self, session, model, tools):
        self.session, self.model, self.tools = session, model, set(tools)
        self.count = 0
        self.turns = 0
        self.output = 0

    def message(self, content, parent=None):
        self.turns += 1
        self.output += 400
        stand_in.pause(0.5)
        emit(
            {
                "type": "assistant",
                "session_id": self.session,
                "parent_tool_use_id": parent,
                "message": {
                    "id": f"msg_demo_{self.turns}",
                    "model": self.model,
                    "content": content,
                    "usage": {"input_tokens": 20000, "output_tokens": 400},
                },
            }
        )

    def call(self, name, tool_input, output, parent=None, thinking=""):
        """One tool call and its result, when the session may use the tool."""
        if name not in self.tools:
            return
        self.count += 1
        identifier = f"toolu_demo_{self.count}"
        content = [{"type": "thinking", "thinking": thinking}] if thinking else []
        self.message(
            content + [{"type": "tool_use", "id": identifier, "name": name, "input": tool_input}],
            parent,
        )
        stand_in.pause(0.3)
        emit(
            {
                "type": "user",
                "session_id": self.session,
                "parent_tool_use_id": parent,
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": identifier, "content": output}
                    ],
                },
            }
        )
        return identifier

    def delegate(self, description, work):
        """A sub-agent (the Agent tool) that reads and searches, then reports."""
        self.count += 1
        identifier = f"toolu_demo_{self.count}"
        self.message(
            [
                {
                    "type": "tool_use",
                    "id": identifier,
                    "name": "Agent",
                    "input": {
                        "description": description,
                        "prompt": "Summarise what the judge rejected.",
                    },
                }
            ]
        )
        for name, tool_input, output in work:
            self.call(name, tool_input, output, parent=identifier)
        report = "Sub-agent report (offline demo): the rejections cite unjustified key steps."
        emit(
            {
                "type": "user",
                "session_id": self.session,
                "parent_tool_use_id": None,
                "message": {
                    "role": "user",
                    "content": [
                        {"type": "tool_result", "tool_use_id": identifier, "content": report}
                    ],
                },
            }
        )


def propose(prompt, work, model, tools, session):
    """A proposer session in `work`: its final message and the Proposal that holds the counts."""
    context = json.loads((work / "context.json").read_text(encoding="utf-8"))
    iteration = context["iteration"]
    scenario = os.environ.get("MH_DEMO_SCENARIO", "")
    if stand_in.outage(work, iteration, scenario):
        print("demo: simulated provider outage", file=sys.stderr)
        raise SystemExit(7)
    ultracode = prompt.startswith("ultracode")
    run = Proposal(session, model, tools)
    run.message(
        [
            {
                "type": "thinking",
                "thinking": "Reading the task: the round's context and the memory index first.",
            }
        ]
    )
    run.call(
        "Read", {"file_path": str(work / "context.json")}, json.dumps(context, indent=2)[:6000]
    )
    index = work / "memory_index.md"
    if index.is_file():
        lines = index.read_text(encoding="utf-8").splitlines()[:80]
        run.call("Bash", shell("sed -n '1,80p' memory_index.md"), "\n".join(lines))
    memory = Path(context.get("memory_dir") or "")
    incumbent = context.get("incumbent")
    source = memory / str(incumbent) / "src" / "harness.py" if incumbent else None
    if source and source.is_file():
        run.call(
            "Read",
            {"file_path": str(source)},
            source.read_text(encoding="utf-8")[:6000],
            thinking=f"{incumbent} is the harness to beat: its code first, then the judge's verdicts.",
        )
        verdicts = sorted((memory / incumbent).glob("problem_*/evaluation_*/verdict.json"))[:3]
        reads = [
            ("Read", {"file_path": str(path)}, path.read_text(encoding="utf-8")[:3000])
            for path in verdicts
        ]
        if ultracode:
            if "WebSearch" in run.tools:
                reads.append(
                    (
                        "WebSearch",
                        {"query": "verification and revision loops for LLM proof writing"},
                        "demo search results",
                    )
                )
            run.delegate("Study the judge's verdicts", reads)
        else:
            for name, tool_input, output in reads:
                run.call(name, tool_input, output)
    if "WebSearch" in run.tools and not ultracode:
        run.call(
            "WebSearch",
            {"query": "verification and revision loops for LLM proof writing"},
            "demo search results",
        )
    stand_in.journal(work, prompt)
    files, rationale = stand_in.design(iteration, scenario)
    written = []
    (work / "src").mkdir(exist_ok=True)
    for name, text in files.items():
        written.append(stand_in.write(work / "src" / name, text))
    written.append(
        stand_in.write(
            work / "rationale.md",
            f"# Round {iteration} (offline demo)\n\n{rationale}\n\n"
            f"Incumbent when this was written: {incumbent or 'none'}.\n",
        )
    )
    written += stand_in.library(context.get("papers_dir"))
    for path in written:
        run.call(
            "Write",
            {"file_path": path, "content": Path(path).read_text(encoding="utf-8")},
            f"File written: {path}",
        )
    run.call("Bash", shell("python3 -m py_compile src/harness.py"), "")
    return f"Wrote src/ ({', '.join(sorted(files))}) and rationale.md.", run


def finish(session, model, usage, reply, turns):
    """The result event of a session, with the cost its usage comes to at the demo's prices."""
    cost = (
        usage["input_tokens"] * PRICES["input"]
        + usage["cache_read_input_tokens"] * PRICES["cache_read"]
        + usage["cache_creation_input_tokens"] * PRICES["cache_write"]
        + usage["output_tokens"] * PRICES["output"]
    ) / 1e6
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "duration_ms": 2400,
            "num_turns": turns,
            "result": reply,
            "session_id": session,
            "total_cost_usd": round(cost, 6),
            "usage": usage,
            "modelUsage": {
                model: {
                    "inputTokens": usage["input_tokens"],
                    "outputTokens": usage["output_tokens"],
                    "cacheReadInputTokens": usage["cache_read_input_tokens"],
                    "cacheCreationInputTokens": usage["cache_creation_input_tokens"],
                    "costUSD": round(cost, 6),
                }
            },
            "permission_denials": [],
        }
    )


def main():
    arguments = sys.argv[1:]

    def value(flag, default=""):
        return arguments[arguments.index(flag) + 1] if flag in arguments[:-1] else default

    prompt = sys.stdin.read()
    model = value("--model", "claude")
    tools = [name for name in value("--tools").split(",") if name]
    session = str(uuid.uuid4())
    work = Path.cwd()
    proposing = (work / "context.json").is_file()
    emit(
        {
            "type": "system",
            "subtype": "init",
            "cwd": str(work),
            "session_id": session,
            "model": model,
            "tools": tools,
            "mcp_servers": [],
            "plugins": [],
            "permissionMode": "dontAsk",
            "claude_code_version": "demo",
        }
    )
    if proposing:
        reply, run = propose(prompt, work, model, tools, session)
        run.message([{"type": "text", "text": reply}])
        usage = {
            "input_tokens": 4000,
            "cache_read_input_tokens": 60000 + len(prompt) // 4,
            "cache_creation_input_tokens": 9000,
            "output_tokens": 6000 + run.output,
        }
        return finish(session, model, usage, reply, run.turns)
    usage = {
        "input_tokens": 300 + len(prompt) // 4,
        "cache_read_input_tokens": 2000,
        "cache_creation_input_tokens": 300,
        "output_tokens": 600,
    }
    message = f"msg_demo_{uuid.uuid4().hex[:8]}"
    emit(
        {
            "type": "stream_event",
            "session_id": session,
            "event": {
                "type": "message_start",
                "message": {"id": message, "model": model, "usage": dict(usage, output_tokens=1)},
            },
        }
    )
    emit(
        {
            "type": "stream_event",
            "session_id": session,
            "event": {
                "type": "content_block_start",
                "index": 0,
                "content_block": {"type": "thinking", "thinking": ""},
            },
        }
    )
    for words in ("Read the statement, ", "find the step most likely to fail, ", "then answer."):
        stand_in.pause(0.25)
        emit(
            {
                "type": "stream_event",
                "session_id": session,
                "event": {
                    "type": "content_block_delta",
                    "index": 0,
                    "delta": {"type": "thinking_delta", "thinking": words},
                },
            }
        )
    reply, heavy, written = stand_in.student(prompt, work)
    stand_in.pause(1.8 if heavy else 0.8)
    content = [{"type": "thinking", "thinking": "Read the statement, then answer."}]
    if "Write" in tools:
        content += [
            {
                "type": "tool_use",
                "id": f"toolu_demo_{index}",
                "name": "Write",
                "input": {"file_path": path, "content": Path(path).read_text(encoding="utf-8")},
            }
            for index, path in enumerate(written)
        ]
    content.append({"type": "text", "text": reply})
    emit(
        {
            "type": "assistant",
            "session_id": session,
            "message": {"id": message, "model": model, "content": content, "usage": usage},
        }
    )
    emit(
        {
            "type": "stream_event",
            "session_id": session,
            "event": {"type": "message_delta", "usage": {"output_tokens": usage["output_tokens"]}},
        }
    )
    finish(session, model, usage, reply, 1)


if __name__ == "__main__":
    main()
