"""Offline stand-in for the Codex CLI (`codex exec --json`), used only by the UI's demo: as the
base model, the judge, and (when a workflow file chooses Codex for them) the proposer and
the researcher.

It never opens a network connection and never contacts a model provider. It accepts every flag
runtime.codex_once passes (`-c` settings, --ephemeral, --output-schema, `resume <id> -`, ...),
reads the prompt from stdin, prints the CLI's JSON events (thread.started with a thread id, items,
turn.completed with its usage) and writes its final message to --output-last-message. Started as
`app-server`, which is how a goal session starts the CLI (the seed's llm(prompt, goal=True)), it is
the stand-in server of fake_appserver.py instead. Run as `exec` it plays four parts:

* judge       - an --output-schema is given: the judge's JSON verdict (stand_in.judged);
* proposer    - inputs.json in the working folder has the step "proposal": it reads the run index
                and the records of the earlier rounds, and writes src/ and rationale.md;
* researcher  - the step "find_papers": it writes a small library into values["papers_dir"];
* base model  - anything else: an answer that follows the prompt (stand_in.base_reply).

Sessions: a call without --ephemeral keeps its thread, a new id recorded in fake-sessions.json in
the working folder (a list of {"session_id", "resumed", "prompt_sha256", "pid"}); `resume <id> -`
resumes one, and an id that is not recorded ends with "thread/resume failed: no rollout found for
thread id <id>" (an error event, exit code 1), as the real CLI does.

MH_DEMO_SPEED scales the pauses (0 = none). MH_DEMO_SCENARIO may hold failproposeN, invalidN,
crashN, researchlimit and noindex, as for fake_claude.py (see stand_in.py), to rehearse how a run
reports failures.
"""

import hashlib
import json
import os
import sys
import time
import uuid
from pathlib import Path

import stand_in

USAGE_LIMIT = (
    "You've hit your usage limit. Try again later (offline demo: simulated, not your account)."
)


def emit(event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


class Stream:
    """Numbers items as the real CLI does."""

    def __init__(self):
        self.count = 0

    def item(self, kind, **fields):
        emit(
            {"type": "item.completed", "item": {"id": f"item_{self.count}", "type": kind, **fields}}
        )
        self.count += 1

    def reasoning(self, text, seconds=0.6):
        stand_in.pause(seconds)
        self.item("reasoning", text=text)

    def command(self, command, output, seconds=0.5):
        identifier = f"item_{self.count}"
        self.count += 1
        started = {"id": identifier, "type": "command_execution", "command": command}
        emit(
            {
                "type": "item.started",
                "item": dict(started, aggregated_output="", status="in_progress"),
            }
        )
        stand_in.pause(seconds)
        emit(
            {
                "type": "item.completed",
                "item": dict(started, aggregated_output=output, exit_code=0, status="completed"),
            }
        )

    def changes(self, paths):
        self.item(
            "file_change",
            changes=[{"path": path, "kind": "add"} for path in paths],
            status="completed",
        )


def shell(command):
    return f"/bin/zsh -lc {json.dumps(command)}"


def option(arguments, flag, default=""):
    """The value after a flag that takes one (--cd DIR), or `default`."""
    return arguments[arguments.index(flag) + 1] if flag in arguments[:-1] else default


def settings_of(arguments):
    """The `-c key=value` settings of the command line, as {key: value} (values keep their TOML
    quotes: web_search="live")."""
    return dict(
        arguments[index + 1].partition("=")[::2]
        for index, argument in enumerate(arguments[:-1])
        if argument == "-c"
    )


def open_thread(arguments, workspace, prompt):
    """The thread id of this call. A call that is not --ephemeral keeps its thread: it is
    recorded in <workspace>/fake-sessions.json, and `resume <id>` needs an id that is there."""
    resumed = arguments[arguments.index("resume") + 1] if "resume" in arguments else None
    record = Path(workspace) / "fake-sessions.json"
    known = stand_in.read_json(record) or []
    if resumed is not None:
        ids = {entry.get("session_id") for entry in known if isinstance(entry, dict)}
        if resumed not in ids:
            words = f"thread/resume failed: no rollout found for thread id {resumed}"
            emit({"type": "error", "message": words})
            print(f"Error: {words}", file=sys.stderr, flush=True)
            raise SystemExit(1)
    thread = resumed or str(uuid.uuid4())
    if "--ephemeral" not in arguments:
        digest = hashlib.sha256(prompt.encode("utf-8")).hexdigest()
        entry = {"session_id": thread, "resumed": resumed is not None, "prompt_sha256": digest}
        record.write_text(json.dumps([*known, {**entry, "pid": os.getpid()}]), encoding="utf-8")
    return thread


def play(stream, steps, settings, output):
    """Turn the steps of a script (stand_in.py) into Codex events. The stand-in plays no
    sub-agents (not even for sub_agents: true): the session does the steps of an agent itself.
    `output` is the final message file."""
    for step in steps:
        kind = step["kind"]
        if kind == "think":
            stream.reasoning(step["text"])
        elif kind == "read":
            if step["why"]:
                stream.reasoning(step["why"])
            stream.command(shell(f"cat {step['path']}"), step["text"])
        elif kind == "shell":
            stream.command(shell(step["command"]), step["output"])
        elif kind == "search":
            if settings.get("web_search") == '"live"':
                stand_in.pause(0.4)
                stream.item("web_search", query=step["query"])
        elif kind == "fetch":
            stream.command(shell(f"curl -sL {step['url']}"), step["text"])
        elif kind == "download":
            stand_in.write(step["path"], step["data"])
            stream.command(shell(f"curl -sL -o {step['path']} {step['url']}"), "")
        elif kind == "write":
            stand_in.write(step["path"], step["text"])
            stand_in.pause(0.5)
            stream.changes([step["path"]])
        elif kind == "agent":
            play(stream, step["steps"], settings, output)
        elif kind == "limit":
            end_with(USAGE_LIMIT, output)


def end_with(message, output):
    """End as Codex does when a turn fails: an error event, turn.failed, an empty final message
    file, exit code 1. The real CLI needs seconds to get so far; this waits a moment (whatever
    MH_DEMO_SPEED says) so that the runner, which reads the thread id of a kept session from the
    event stream every 0.2 s, has seen it."""
    time.sleep(0.4)
    emit({"type": "error", "message": message})
    emit({"type": "turn.failed", "error": {"message": message}})
    output.write_text("", encoding="utf-8")
    raise SystemExit(1)


def main():
    arguments = sys.argv[1:]
    if arguments[:1] == ["app-server"]:
        import fake_appserver

        return fake_appserver.main(arguments[1:])
    settings = settings_of(arguments)
    prompt = sys.stdin.read()
    output = Path(option(arguments, "--output-last-message"))
    workspace = Path(option(arguments, "--cd") or os.getcwd())
    step, values = stand_in.read_inputs(workspace)
    thread = open_thread(arguments, workspace, prompt)
    stream = Stream()
    emit({"type": "thread.started", "thread_id": thread})
    emit({"type": "turn.started"})
    if option(arguments, "--output-schema"):
        stream.reasoning("**Checking the proof**\n\nEvery step against the statement.", 1.8)
        response = stand_in.judged(prompt)
        usage = {"input_tokens": len(prompt) // 4 + 600, "cached_input_tokens": 1024}
        usage.update(output_tokens=2600, reasoning_output_tokens=2000)
    elif step == "proposal":
        if stand_in.outage(workspace, int(values.get("round") or 1)):
            body = {"type": "error", "status": 502, "error": {"message": "Bad gateway (demo)"}}
            end_with(json.dumps(body), output)
        steps, response = stand_in.proposal(values, workspace, False)
        play(stream, steps, settings, output)
        usage = {"input_tokens": 60000 + len(prompt) // 4, "cached_input_tokens": 52000}
        usage.update(output_tokens=7400, reasoning_output_tokens=5100)
    elif step == "find_papers":
        steps, response = stand_in.research(values, workspace)
        play(stream, steps, settings, output)
        usage = {"input_tokens": 80000 + len(prompt) // 4, "cached_input_tokens": 70000}
        usage.update(output_tokens=9000, reasoning_output_tokens=6000)
    else:
        response = stand_in.base_reply(prompt, workspace)
        stream.reasoning("**Working**\n\nFix the notation, find the invariant, write it up.", 1.0)
        size = len(prompt) // 4 + 400
        usage = {"input_tokens": size, "cached_input_tokens": size * 7 // 10}
        usage.update(output_tokens=1500, reasoning_output_tokens=900)
    usage.setdefault("cache_write_input_tokens", 0)
    stand_in.pause(0.4)
    stream.item("agent_message", text=response)
    output.write_text(response, encoding="utf-8")
    emit({"type": "turn.completed", "usage": usage})


if __name__ == "__main__":
    sys.exit(main())
