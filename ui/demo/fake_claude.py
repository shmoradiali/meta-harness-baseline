"""Offline stand-in for the Claude Code CLI (`claude --print --output-format stream-json`), used
by the UI's demo and by offline end-to-end checks of a workflow: as the proposer, the judge, the
researcher and (when a workflow file chooses Claude Code for it) the base model.

It never opens a network connection and never contacts a model provider. It accepts every flag
runtime.claude_once passes, reads the prompt from stdin and prints the same kind of stream-json
events as the real CLI: thinking, assistant messages, tool calls with their results, sub-agent
events (parent_tool_use_id) with ultracode, and one result event with its usage by kind of token.
Which part it plays, it learns from inputs.json in its working folder (see stand_in.py):

* step "proposal": the proposer. It reads the paper library, the run index, the harness and the
  verdicts of the last round with Read and Bash calls, and writes src/ and rationale.md with Write
  calls, like the Claude Code proposer of the shipped workflow. A prompt that starts with the
  line `ultracode` also gets sub-agents (the Agent tool), and only the tools of --tools show;
* step "find_papers": the researcher. It searches, downloads one small PDF per source into
  values["papers_dir"] and writes index.md there;
* no inputs.json and a judge prompt (the answer judge's or the proof judge's text, without tools):
  the judge. It answers <points>N</points><assessment>...</assessment> with the points the
  judged response states for itself (stand_in.judge_reply), once an invalid reply when the
  response asks for one (MH_DEMO_STATE remembers it);
* no inputs.json otherwise: a call of a harness to a base model, answered with canned text.

Sessions: exactly one of --no-session-persistence, --session-id ID and --resume ID, as the real
CLI needs. A kept or resumed session is recorded in fake-sessions.json in the working folder (a
list of {"session_id", "resumed", "prompt_sha256", "pid"}), so that a Continue of a paused research
can be seen to resume the same session. A --session-id that is recorded already ends with "Error:
Session ID <id> is already in use." and a --resume of an id that is not recorded with "No
conversation found with session ID: <id>", both on stderr with exit code 1, as the real CLI does.

Every answer is canned text. MH_DEMO_SPEED scales the pauses (0 = none). MH_DEMO_SCENARIO may
hold failproposeN (the proposer of round N ends once with the provider's HTTP 529 error: the runner
waits and tries again, or pauses when the outage lasts), invalidN and crashN (round N's harness is
broken), researchlimit (the researcher's first session ends at the usage limit) and noindex (its
first session ends without index.md); see stand_in.py.
"""

import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

import stand_in


def emit(event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


def flag_value(arguments, flag, default=None):
    """The value after a flag that takes one (--model M), or `default`."""
    return arguments[arguments.index(flag) + 1] if flag in arguments[:-1] else default


def fail(words, code=1):
    print(words, file=sys.stderr, flush=True)
    raise SystemExit(code)


def open_session(arguments, work, prompt):
    """The id of this session, after the checks the real CLI makes. A kept or resumed session is
    recorded in <work>/fake-sessions.json."""
    kept, resumed = flag_value(arguments, "--session-id"), flag_value(arguments, "--resume")
    choices = ("--no-session-persistence" in arguments) + (kept is not None) + (resumed is not None)
    if choices != 1:
        fail("expected one of --no-session-persistence, --session-id ID and --resume ID", 2)
    record = Path(work) / "fake-sessions.json"
    known = stand_in.read_json(record) or []
    ids = {entry.get("session_id") for entry in known if isinstance(entry, dict)}
    if kept is not None and kept in ids:
        fail(f"Error: Session ID {kept} is already in use.")
    if resumed is not None and resumed not in ids:
        fail(f"No conversation found with session ID: {resumed}")
    session = kept or resumed or str(uuid.uuid4())
    if kept or resumed:
        digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        entry = {"session_id": session, "resumed": resumed is not None, "prompt_sha256": digest}
        record.write_text(json.dumps([*known, {**entry, "pid": os.getpid()}]), encoding="utf-8")
    return session


class Conversation:
    """The events of one session that uses tools. Tool calls are numbered; `parent` is the id of
    the Agent call that a sub-agent's events belong to."""

    def __init__(self, session, model, tools):
        self.session, self.model, self.tools = session, model, set(tools)
        self.calls = 0
        self.turns = 0
        self.output = 0  # made-up output tokens, 400 a message
        self.thought = ""  # goes into the next message as a thinking block

    def message(self, content, parent=None):
        if self.thought and parent is None:
            content = [{"type": "thinking", "thinking": self.thought}, *content]
            self.thought = ""
        self.turns += 1
        self.output += 400
        stand_in.pause(0.35)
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

    def result(self, identifier, output, parent=None):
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

    def tool(self, name, tool_input, output, parent=None):
        """One tool call and its result, when the session may use the tool."""
        if name not in self.tools:
            return
        self.calls += 1
        identifier = f"toolu_demo_{self.calls}"
        use = {"type": "tool_use", "id": identifier, "name": name, "input": tool_input}
        self.message([use], parent)
        stand_in.pause(0.15)
        self.result(identifier, output, parent)

    def delegate(self, step):
        """A sub-agent (the Agent tool): it does its steps, then reports. Without the tool the
        session does the steps itself."""
        if "Agent" not in self.tools:
            return self.play(step["steps"])
        self.calls += 1
        identifier = f"toolu_demo_{self.calls}"
        tool_input = {"description": step["description"], "prompt": step["prompt"]}
        use = {"type": "tool_use", "id": identifier, "name": "Agent", "input": tool_input}
        self.message([use])
        self.play(step["steps"], parent=identifier)
        # --forward-subagent-text: the sub-agent's last words are in the stream, then its result.
        self.message([{"type": "text", "text": step["report"]}], parent=identifier)
        self.result(identifier, step["report"])

    def play(self, steps, parent=None):
        """Turn the steps of a script (stand_in.py) into Claude Code events."""
        for step in steps:
            kind = step["kind"]
            if kind == "think":
                self.thought = step["text"]
            elif kind == "read":
                self.thought = step["why"] or self.thought
                self.tool("Read", {"file_path": step["path"]}, step["text"], parent)
            elif kind == "shell":
                command = {"command": step["command"], "description": "demo"}
                self.tool("Bash", command, step["output"], parent)
            elif kind == "search":
                self.tool("WebSearch", {"query": step["query"]}, step["results"], parent)
            elif kind == "fetch":
                fetched = {"url": step["url"], "prompt": "Summarise the page."}
                self.tool("WebFetch", fetched, step["text"], parent)
            elif kind == "download":
                stand_in.write(step["path"], step["data"])
                command = f"curl -sL -o {step['path']} {step['url']}"
                download = {"command": command, "description": "Download a paper"}
                self.tool("Bash", download, "", parent)
            elif kind == "write":
                stand_in.write(step["path"], step["text"])
                content = {"file_path": step["path"], "content": step["text"]}
                self.tool("Write", content, f"File created successfully at: {step['path']}", parent)
            elif kind == "agent":
                self.delegate(step)
            elif kind == "limit":
                end_at_the_limit(self.session)


def end_at_the_limit(session):
    """End as Claude Code does when the account's usage limit is reached: a rejected rate limit
    event, an error result, exit code 1."""
    resets = int(time.time()) + 3600
    info = {"status": "rejected", "resetsAt": resets, "rateLimitType": "five_hour"}
    emit({"type": "rate_limit_event", "rate_limit_info": info, "session_id": session})
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "result": f"Claude AI usage limit reached|{resets}",
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "num_turns": 1,
            "session_id": session,
        }
    )
    raise SystemExit(1)


def end_with_outage(session):
    """End as Claude Code does when the provider is unavailable (HTTP 529): an error result that
    names the status, exit code 1."""
    body = {"type": "error", "error": {"type": "overloaded_error", "message": "Overloaded (demo)"}}
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": True,
            "api_error_status": 529,
            "result": f"API Error: 529 {json.dumps(body)}",
            "usage": {"input_tokens": 0, "output_tokens": 0},
            "num_turns": 1,
            "session_id": session,
        }
    )
    raise SystemExit(1)


def finish(session, model, usage, reply, turns):
    """The result event of a session, with its usage by kind of token."""
    emit(
        {
            "type": "result",
            "subtype": "success",
            "is_error": False,
            "duration_ms": 2400,
            "num_turns": turns,
            "result": reply,
            "session_id": session,
            "usage": usage,
            "modelUsage": {
                model: {
                    "inputTokens": usage["input_tokens"],
                    "outputTokens": usage["output_tokens"],
                    "cacheReadInputTokens": usage["cache_read_input_tokens"],
                    "cacheCreationInputTokens": usage["cache_creation_input_tokens"],
                }
            },
            "permission_denials": [],
        }
    )


def agent_session(chat, steps, reply, prompt, extra_output):
    """Play a proposer's or researcher's script, give its final message and the result event."""
    chat.play(steps)
    chat.message([{"type": "text", "text": reply}])
    usage = {
        "input_tokens": 4000,
        "cache_read_input_tokens": 60000 + len(prompt) // 4,
        "cache_creation_input_tokens": 9000,
        "output_tokens": extra_output + chat.output,
    }
    finish(chat.session, chat.model, usage, reply, chat.turns)


def plain_session(prompt, work, model, session, reply):
    """A session without tools (the judge, or a call of a harness to a base model): partial
    thinking events, one answer, the result."""
    usage = {
        "input_tokens": 300 + len(prompt) // 4,
        "cache_read_input_tokens": 2000,
        "cache_creation_input_tokens": 300,
        "output_tokens": 600,
    }
    message = f"msg_demo_{uuid.uuid4().hex[:8]}"
    start = {"id": message, "model": model, "usage": dict(usage, output_tokens=1)}
    thinking = {"type": "thinking", "thinking": ""}
    for event in (
        {"type": "message_start", "message": start},
        {"type": "content_block_start", "index": 0, "content_block": thinking},
    ):
        emit({"type": "stream_event", "session_id": session, "event": event})
    for words in ("Read the statement, ", "find the step most likely to fail, ", "then answer."):
        stand_in.pause(0.25)
        delta = {"type": "thinking_delta", "thinking": words}
        event = {"type": "content_block_delta", "index": 0, "delta": delta}
        emit({"type": "stream_event", "session_id": session, "event": event})
    stand_in.pause(0.8)
    content = [
        {"type": "thinking", "thinking": "Read the statement, then answer."},
        {"type": "text", "text": reply},
    ]
    emit(
        {
            "type": "assistant",
            "session_id": session,
            "message": {"id": message, "model": model, "content": content, "usage": usage},
        }
    )
    delta = {"type": "message_delta", "usage": {"output_tokens": usage["output_tokens"]}}
    emit({"type": "stream_event", "session_id": session, "event": delta})
    finish(session, model, usage, reply, 1)


def main():
    arguments = sys.argv[1:]
    prompt = sys.stdin.read()
    model = flag_value(arguments, "--model", "claude")
    tools = [name for name in flag_value(arguments, "--tools", "").split(",") if name]
    work = Path.cwd()
    step, values = stand_in.read_inputs(work)
    session = open_session(arguments, work, prompt)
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
    chat = Conversation(session, model, tools)
    if step == "proposal":
        if stand_in.outage(work, int(values.get("round") or 1)):
            end_with_outage(session)
        ultracode = prompt.startswith(stand_in.ULTRACODE)
        steps, reply = stand_in.proposal(values, work, ultracode)
        agent_session(chat, steps, reply, prompt, 6000)
    elif step == "find_papers":
        steps, reply = stand_in.research(values, work)
        agent_session(chat, steps, reply, prompt, 9000)
    else:
        reply = stand_in.judge_reply(prompt, os.environ.get("MH_DEMO_STATE"))
        if reply is None:  # a base model's call: canned text, as a base model run's answer
            problem = stand_in.problem_of(stand_in.without_ultracode(prompt))
            key = stand_in.problem_key(problem)
            reply = stand_in.answer_text(stand_in.run_plan(problem, key, 1))
        plain_session(prompt, work, model, session, reply)


if __name__ == "__main__":
    main()
