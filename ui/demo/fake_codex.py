"""Offline stand-in for the Codex CLI (`codex exec --json`), used only by the UI's demo.

It never opens a network connection and never contacts a model provider. It accepts every flag
runtime.codex_call passes, reads the prompt from stdin, prints the CLI's JSON events and writes its
final message to --output-last-message. Started as `app-server`, which is how a goal session starts
the CLI, it is the stand-in server of fake_appserver.py instead. Run as `exec` it plays three parts:

* judge      - an --output-schema is given: the critic's JSON verdict (see stand_in.judged);
* proposer   - the working folder holds context.json: a new harness in src/ and rationale.md;
* base model - anything else: an answer that follows the prompt's protocol (see stand_in.student).

MH_DEMO_SPEED scales the pauses (0 = none). MH_DEMO_SCENARIO may contain failproposeN (the proposer
fails once in round N), invalidN (round N's harness has the wrong signature) or crashN (round N's
harness raises), to rehearse how a run reports failures.
"""

import json
import os
import sys
import uuid
from pathlib import Path

import stand_in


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


def propose(workspace, prompt, settings, stream):
    context = json.loads((workspace / "context.json").read_text(encoding="utf-8"))
    iteration = context["iteration"]
    scenario = os.environ.get("MH_DEMO_SCENARIO", "")
    if stand_in.outage(workspace, iteration, scenario):
        print("demo: simulated provider outage", file=sys.stderr)
        raise SystemExit(7)
    stream.reasoning("**Reading the task**\n\nFirst the round's context and the memory index.")
    stream.command(shell("cat context.json"), json.dumps(context, indent=2)[:6000])
    index = workspace / "memory_index.md"
    if index.is_file():
        lines = index.read_text(encoding="utf-8").splitlines()[:80]
        stream.command(shell("sed -n '1,80p' memory_index.md"), "\n".join(lines))
    memory = Path(context.get("memory_dir") or "")
    incumbent = context.get("incumbent")
    if incumbent and (memory / incumbent / "src" / "harness.py").is_file():
        stream.reasoning(
            f"**Studying the incumbent**\n\n{incumbent} is the harness to beat: its code first, then "
            "the judge's verdicts on its proofs."
        )
        source = memory / incumbent / "src" / "harness.py"
        stream.command(shell(f"cat {source}"), source.read_text(encoding="utf-8")[:6000])
        for verdict in sorted((memory / incumbent).glob("problem_*/evaluation_*/verdict.json"))[:3]:
            stream.command(shell(f"cat {verdict}"), verdict.read_text(encoding="utf-8")[:3000])
    if settings.get("web_search") == '"live"':
        stand_in.pause(0.4)
        stream.item("web_search", query="verification and revision loops for LLM proof writing")
    stand_in.journal(workspace, prompt)
    files, rationale = stand_in.design(iteration, scenario)
    stream.reasoning("**Writing the candidate**\n\n" + rationale.split("\n\n")[0])
    written = []
    (workspace / "src").mkdir(exist_ok=True)
    for name, text in files.items():
        written.append(stand_in.write(workspace / "src" / name, text))
    written.append(
        stand_in.write(
            workspace / "rationale.md",
            f"# Round {iteration} (offline demo)\n\n{rationale}\n\n"
            f"Incumbent when this was written: {incumbent or 'none'}.\n",
        )
    )
    written += stand_in.library(context.get("papers_dir"))
    stand_in.pause(1.0)
    stream.changes(written)
    stream.command(shell("python3 -m py_compile src/harness.py"), "")
    return f"Wrote src/ ({', '.join(sorted(files))}) and rationale.md."


def main():
    arguments = sys.argv[1:]
    if arguments[:1] == ["app-server"]:
        import fake_appserver

        return fake_appserver.main(arguments[1:])

    def value(flag):
        return arguments[arguments.index(flag) + 1] if flag in arguments[:-1] else ""

    settings = dict(
        arguments[index + 1].partition("=")[::2]
        for index, argument in enumerate(arguments[:-1])
        if argument == "-c"
    )
    prompt = sys.stdin.read()
    output = Path(value("--output-last-message"))
    workspace = Path(value("--cd") or os.getcwd())
    stream = Stream()
    emit({"type": "thread.started", "thread_id": str(uuid.uuid4())})
    emit({"type": "turn.started"})
    if value("--output-schema"):
        stream.reasoning("**Checking the proof**\n\nEvery step against the statement.", 1.8)
        response = stand_in.judged(prompt)
        usage = {
            "input_tokens": len(prompt) // 4 + 600,
            "cached_input_tokens": 1024,
            "output_tokens": 2600,
        }
        usage["reasoning_output_tokens"] = 2000
    elif (workspace / "context.json").is_file():
        response = propose(workspace, prompt, settings, stream)
        usage = {"input_tokens": 60000 + len(prompt) // 4, "cached_input_tokens": 52000}
        usage.update(output_tokens=7400, reasoning_output_tokens=5100)
    else:
        response, heavy, written = stand_in.student(prompt, workspace)
        stream.reasoning(
            "**Working**\n\nFix the notation, find the invariant, then write it up.",
            2.4 if heavy else 1.0,
        )
        if written:
            stream.changes(written)
        size = len(prompt) // 4 + (6000 if heavy else 400)
        usage = {"input_tokens": size, "cached_input_tokens": size * 7 // 10}
        usage.update(
            output_tokens=9000 if heavy else 1500, reasoning_output_tokens=7000 if heavy else 900
        )
    usage.setdefault("cache_write_input_tokens", 0)
    stand_in.pause(0.4)
    stream.item("agent_message", text=response)
    output.write_text(response, encoding="utf-8")
    emit({"type": "turn.completed", "usage": usage})


if __name__ == "__main__":
    main()
