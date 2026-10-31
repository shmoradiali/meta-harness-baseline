"""Offline stand-in for the Codex CLI (`codex exec --json`), used by the UI's demo and by offline
end-to-end checks of a workflow: as the base model of a codex-cli-v1 harness, as the researcher and,
when a workflow file chooses Codex for them, the proposer and the judge.

It never opens a network connection and never contacts a model provider. A workflow file names it
as a Codex model's command with `stand_in: true` (cli_environment.resolve then takes this script as
the model's Codex, and gives it no login). It reads the prompt from stdin and prints the JSON events
of `codex exec --json`. Which part it plays:

* base model - no inputs.json in its working folder: `codex exec --json ... -- -` and
               `codex exec resume --json ... <thread> -- -` as Codex 0.160.0 runs them for a
               codex-cli-v1 harness (seeds/baseline): thread.started, turn.started, item.started
               and item.completed for reasoning, command_execution and agent_message items, then
               turn.completed with the turn's usage (a resumed thread's: its lifetime total), and
               the thread's session file (rollout) in $CODEX_HOME/sessions, written before the
               turn ends: session_meta, turn_context, task_started, response items, one
               token_usage_record per model request, token_count and task_complete. So the
               evaluator meters it as it meters Codex (cli_observer.Observer, tokenprofile).
               What a run does is stand_in.run_plan's (a script file, MH_DEMO_SCRIPT, can set it
               per problem and run): its weighted tokens, the grade the judge stand-in gives its
               answer, whether it keeps a draft ANSWER.md in its working folder (when the
               harness's base instructions ask for one), and how long it lingers after its turn
               (a run past its cap is stopped there by the evaluator);
* judge      - local tools are disabled: stand_in.judge_reply for a points judge, canned text
               for another plain ask (the proof audit); --output-schema uses stand_in.judged;
* proposer   - inputs.json in the working folder has the step "proposal": stand_in.proposal;
* checker    - the step "guarantee" (the code search's review of a program): stand_in.review;
* researcher - the step "find_papers": stand_in.research writes a library into
               values["papers_dir"].

Sessions of the ask parts: a call without --ephemeral keeps its thread, a new id recorded in
fake-sessions.json in the working folder; `resume <id> -` resumes one, and an id that is not
recorded ends with "thread/resume failed: no rollout found for thread id <id>" (exit code 1), as
the real CLI does. A base model's thread is the session file in $CODEX_HOME, as Codex keeps it.

MH_DEMO_SPEED scales the pauses (0 = none). MH_DEMO_STATE names a folder where it counts the runs of
each problem (and the judge stand-in its invalid replies). MH_DEMO_SCENARIO may hold failproposeN,
invalidN, crashN, researchlimit and noindex, as for fake_claude.py (see stand_in.py).
"""

import fcntl
import hashlib
import json
import os
import re
import sys
import time
import uuid
from pathlib import Path

import stand_in

USAGE_LIMIT = (
    "You've hit your usage limit. Try again later (offline demo: simulated, not your account)."
)
# The flags of `codex exec` that take a value: the session id of `exec resume` is the last word that
# is none of their values.
VALUE_FLAGS = {"-c", "--config", "-m", "--model", "-C", "--cd", "--enable", "--disable", "-o",
               "--output-last-message", "--output-schema", "-p", "--profile", "-s", "--sandbox",
               "-i", "--image", "--add-dir", "-a", "--ask-for-approval", "--color",
               "--remote", "--remote-auth-token-env", "--local-provider"}
CLI_VERSION = "0.160.0"


def emit(event):
    print(json.dumps(event, ensure_ascii=False), flush=True)


def fail(words, code=1):
    print(words, file=sys.stderr, flush=True)
    raise SystemExit(code)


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
                "item": dict(started, aggregated_output="", exit_code=None, status="in_progress"),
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
    return f"/bin/bash -c {json.dumps(command)}"


def option(arguments, flag, default=""):
    """The value after a flag that takes one (--cd DIR), or `default`; the last one counts."""
    found = default
    for index, argument in enumerate(arguments[:-1]):
        if argument == flag:
            found = arguments[index + 1]
    return found


def settings_of(arguments):
    """The `-c key=value` settings of the command line, as {key: value} (values keep their TOML
    quotes: web_search="live"); a later one wins, as in Codex."""
    return dict(
        arguments[index + 1].partition("=")[::2]
        for index, argument in enumerate(arguments[:-1])
        if argument in ("-c", "--config")
    )


def unquoted(value):
    """A -c value as text: a TOML string's quotes taken off."""
    try:
        found = json.loads(value)
    except (TypeError, ValueError):
        return value
    return found if isinstance(found, str) else value


def positionals(arguments):
    """The words of the command line before `--` that are neither flags nor flag values."""
    words, index = [], 0
    end = arguments.index("--") if "--" in arguments else len(arguments)
    while index < end:
        argument = arguments[index]
        if argument in VALUE_FLAGS:
            index += 2
            continue
        if not argument.startswith("-") or argument == "-":
            words.append(argument)
        index += 1
    return words


# --------------------------------------------------------------------------------- the ask parts
def open_thread(arguments, workspace, prompt):
    """The thread id of an ask session. A call that is not --ephemeral keeps its thread: it is
    recorded in <workspace>/fake-sessions.json, and `resume <id>` needs an id that is there."""
    resumed = arguments[arguments.index("resume") + 1] if "resume" in arguments else None
    record = Path(workspace) / "fake-sessions.json"
    known = stand_in.read_json(record) or []
    if resumed is not None:
        ids = {entry.get("session_id") for entry in known if isinstance(entry, dict)}
        if resumed not in ids:
            words = f"thread/resume failed: no rollout found for thread id {resumed}"
            emit({"type": "error", "message": words})
            fail(f"Error: {words}")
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
    if output is not None:
        output.write_text("", encoding="utf-8")
    raise SystemExit(1)


def ask_session(arguments, settings, prompt, workspace, step, values):
    """The judge, the proposer and the researcher: one turn of a session."""
    target = option(arguments, "--output-last-message") or option(arguments, "-o")
    output = Path(target) if target else None
    thread = open_thread(arguments, workspace, prompt)
    stream = Stream()
    emit({"type": "thread.started", "thread_id": thread})
    emit({"type": "turn.started"})
    if option(arguments, "--output-schema"):
        stream.reasoning("**Checking the proof**\n\nEvery step against the statement.", 1.8)
        response = stand_in.judged(prompt)
        usage = {"input_tokens": len(prompt) // 4 + 600, "cached_input_tokens": 1024}
        usage.update(output_tokens=2600, reasoning_output_tokens=2000)
    elif step is None:
        response = stand_in.judge_reply(prompt, os.environ.get("MH_DEMO_STATE"))
        if response is None:
            problem = stand_in.problem_of(stand_in.without_ultracode(prompt))
            response = stand_in.answer_text(stand_in.run_plan(problem, stand_in.problem_key(problem), 1))
        stream.reasoning("**Checking the response**\n\nReading the supplied text.", 1.8)
        usage = {"input_tokens": len(prompt) // 4 + 600, "cached_input_tokens": 1024}
        usage.update(output_tokens=2600, reasoning_output_tokens=2000)
    elif step == "guarantee":
        stream.reasoning("**Checking the bound**\n\nEvery phase of the program against the guarantee.", 1.2)
        response = stand_in.review(values, os.environ.get("MH_DEMO_STATE"))
        usage = {"input_tokens": len(prompt) // 4 + 9000, "cached_input_tokens": 1024}
        usage.update(output_tokens=1800, reasoning_output_tokens=1400)
    elif step == "proposal":
        if stand_in.outage(workspace, int(values.get("round") or 1)):
            body = {"type": "error", "status": 502, "error": {"message": "Bad gateway (demo)"}}
            end_with(json.dumps(body), output)
        steps, response = stand_in.proposal(values, workspace, False)
        play(stream, steps, settings, output)
        usage = {"input_tokens": 60000 + len(prompt) // 4, "cached_input_tokens": 52000}
        usage.update(output_tokens=7400, reasoning_output_tokens=5100)
    else:
        steps, response = stand_in.research(values, workspace)
        play(stream, steps, settings, output)
        usage = {"input_tokens": 80000 + len(prompt) // 4, "cached_input_tokens": 70000}
        usage.update(output_tokens=9000, reasoning_output_tokens=6000)
    usage.setdefault("cache_write_input_tokens", 0)
    stand_in.pause(0.4)
    stream.item("agent_message", text=response)
    if output is not None:
        output.write_text(response, encoding="utf-8")
    emit({"type": "turn.completed", "usage": usage})


# ------------------------------------------------------------------------------ the base model
KEYS = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens",
        "reasoning_output_tokens")


def stamp(moment=None):
    """A timestamp of a Codex session file: UTC, milliseconds, Z."""
    moment = time.time() if moment is None else moment
    millis = int(moment * 1000) % 1000
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(moment)) + f".{millis:03d}Z"


def added(total, usage):
    return {key: total.get(key, 0) + usage.get(key, 0) for key in KEYS}


def requests_of(weighted):
    """Two model requests (the one before the turn's command and the one after) whose counts, as
    Codex reports them (inclusive: input holds cached input, output holds reasoning), weigh
    `weighted` tokens at the weights 1 (fresh input), 0.05 (cached input) and 5 (output): input
    20 s, cached 15 s, output 2 s (reasoning 1.5 s), 15.75 s weighted."""
    size = max(1, round(weighted / 15.75))
    total = {"input_tokens": 20 * size, "cached_input_tokens": 15 * size,
             "cache_write_input_tokens": 0, "output_tokens": 2 * size,
             "reasoning_output_tokens": 3 * size // 2}
    first = {key: value * 2 // 5 for key, value in total.items()}
    second = {key: total[key] - first[key] for key in KEYS}
    return [first, second]


class Rollout:
    """The session file of one thread, as Codex 0.160.0 writes it: sessions/<local date>/
    rollout-<local time>-<thread>.jsonl in its home, its first line the session_meta; a resumed
    thread's turns are appended to the same file."""

    def __init__(self, home, thread, path=None):
        self.home, self.thread = Path(home), thread
        if path is None:
            now = time.time()
            folder = self.home / "sessions" / time.strftime("%Y/%m/%d", time.localtime(now))
            folder.mkdir(parents=True, exist_ok=True)
            name = f"rollout-{time.strftime('%Y-%m-%dT%H-%M-%S', time.localtime(now))}-{thread}.jsonl"
            path = folder / name
        self.path = Path(path)

    def line(self, kind, payload):
        with self.path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps({"timestamp": stamp(), "type": kind, "payload": payload},
                                    ensure_ascii=False) + "\n")

    def event(self, payload):
        self.line("event_msg", payload)

    def item(self, payload):
        self.line("response_item", payload)


class Thread:
    """What the stand-in keeps of a base model's thread beside its session file
    ($CODEX_HOME/stand-in-threads/<thread>.json): the problem, the run's plan and the thread's
    lifetime total, which a resumed thread's turn.completed goes on from."""

    def __init__(self, home, thread):
        self.file = Path(home) / "stand-in-threads" / f"{thread}.json"

    def load(self):
        return stand_in.read_json(self.file)

    def save(self, record):
        self.file.parent.mkdir(parents=True, exist_ok=True)
        self.file.write_text(json.dumps(record), encoding="utf-8")


def run_number(key):
    """This problem's run number (1, 2, ...): counted in MH_DEMO_STATE/runs-<key> across every run
    of the search, under a lock; 1 without a state folder."""
    folder = os.environ.get("MH_DEMO_STATE")
    if not folder:
        return 1
    Path(folder).mkdir(parents=True, exist_ok=True)
    with (Path(folder) / f"runs-{key}").open("a+", encoding="utf-8") as stream:
        fcntl.flock(stream.fileno(), fcntl.LOCK_EX)
        stream.seek(0)
        number = len(stream.read().split()) + 1
        stream.write(f"{number}\n")
        stream.flush()
    return number


def instructions_of(settings):
    """The base instructions the harness gave (model_instructions_file, as the evaluator snapshot
    it), or ""."""
    path = settings.get("model_instructions_file")
    if not path:
        return ""
    try:
        return Path(unquoted(path)).read_text(encoding="utf-8")
    except OSError:
        return ""


def base_model(arguments, settings, prompt):
    """One `codex exec` process of a codex-cli-v1 harness: a new thread, or `exec resume` of one."""
    home = os.environ.get("CODEX_HOME")
    if not home:
        fail("Error: the Codex stand-in needs CODEX_HOME (the evaluator gives it one)", 1)
    words = positionals(arguments)
    resume = words[:2] == ["exec", "resume"]
    model = unquoted(settings.get("model", "")) or option(arguments, "--model") or option(arguments, "-m")
    effort = unquoted(settings.get("model_reasoning_effort", "")) or None
    instructions = instructions_of(settings)
    cwd = Path(option(arguments, "--cd") or option(arguments, "-C") or os.getcwd())
    if resume:
        thread = words[-1] if len(words) > 2 else ""
        record = Thread(home, thread).load() if stand_in.PLAIN_THREAD.fullmatch(thread) else None
        if record is None:
            fail(f"Error: thread/resume failed: no rollout found for thread id {thread}", 1)
        rollout = Rollout(home, thread, record["rollout"])
    else:
        thread = str(uuid.uuid4())
        # What the stand-in got: the names of its MH_ variables (the evaluator's tags and the
        # stand-ins' own; a harness's MH_TOKEN_LIMIT and the like never reach Codex), in its
        # session_meta, which the records keep (call-NNN/threads/<thread>/rollout.jsonl).
        told = sorted(name for name in os.environ if name.startswith("MH_"))
        problem = stand_in.problem_of(prompt)
        key = stand_in.problem_key(problem)
        plan = stand_in.run_plan(problem, key, run_number(key), instructions)
        rollout = Rollout(home, thread)
        record = {"rollout": str(rollout.path), "key": key, "plan": plan, "turns": 0,
                  "total": dict.fromkeys(KEYS, 0)}
        print(f"stand-in: problem {key}, run {plan['number']}", file=sys.stderr, flush=True)
        rollout.line("session_meta", {
            "id": thread, "timestamp": stamp(), "cwd": str(cwd), "originator": "codex_exec",
            "cli_version": CLI_VERSION, "source": "exec", "thread_source": "user",
            "model_provider": "openai", "base_instructions": {"text": instructions},
            "stand_in_environment": told})
    Thread(home, thread).save(record)
    plan = record["plan"]
    stream = Stream()
    emit({"type": "thread.started", "thread_id": thread})
    emit({"type": "turn.started"})
    turn = str(uuid.uuid4())
    rollout.line("turn_context", {"turn_id": turn, "cwd": str(cwd), "model": model,
                                  "effort": effort, "summary": "auto"})
    rollout.event({"type": "task_started", "turn_id": turn, "model_context_window": 258400})
    rollout.item({"type": "message", "role": "user",
                  "content": [{"type": "input_text", "text": prompt}]})
    first, second = requests_of(plan["weighted"] if record["turns"] == 0 else plan["weighted"] / 4)
    total = record["total"]

    def request(usage):
        nonlocal total
        total = added(total, usage)
        rollout.line("token_usage_record", {
            "thread_id": thread, "turn_id": turn, "session_id": thread, "root_turn_id": turn,
            "response_id": f"resp_{uuid.uuid4().hex}", "usage": {
                **usage, "total_tokens": usage["input_tokens"] + usage["output_tokens"]}})
        last = {**usage, "total_tokens": usage["input_tokens"] + usage["output_tokens"]}
        whole = {**total, "total_tokens": total["input_tokens"] + total["output_tokens"]}
        rollout.event({"type": "token_count", "info": {
            "total_token_usage": whole, "last_token_usage": last, "model_context_window": 258400},
            "rate_limits": None})

    thought = "**Reading the problem**\n\nFix the notation, then test small cases."
    stream.reasoning(thought, 0.8)
    rollout.item({"type": "reasoning", "summary": [{"type": "summary_text", "text": thought}],
                  "encrypted_content": "gAAAA" + "x" * 40})
    request(first)
    call = f"call_{uuid.uuid4().hex[:12]}"
    command = "python3 -c 'print(sum(range(1, 11)))'"
    rollout.item({"type": "function_call", "name": "exec_command", "call_id": call,
                  "arguments": json.dumps({"cmd": command})})
    stream.command(shell(command), "55\n", 0.5)
    rollout.item({"type": "function_call_output", "call_id": call, "output": "55\n"})
    if plan.get("draft") and "ANSWER.md" in instructions:
        # As the instructions ask: the best answer so far, kept in the working folder.
        draft = stand_in.answer_text(plan, draft=True)
        (cwd / "ANSWER.md").write_text(draft, encoding="utf-8")
        write = "cat > ANSWER.md <<'EOF'\n" + draft + "\nEOF"
        stream.command(shell(write), "", 0.3)
    request(second)
    if record["turns"] < int(plan.get("no_answer_turns") or 0):
        # A turn that ends with a command and no message after it: no answer (the harness's
        # recovery resumes the thread).
        note = "Checking one more case before I answer."
        stream.item("agent_message", text=note)
        rollout.item({"type": "message", "role": "assistant", "phase": "commentary",
                      "content": [{"type": "output_text", "text": note}]})
        stream.command(shell("python3 -c 'print(2 ** 10)'"), "1024\n", 0.3)
        answer = None
    else:
        answer = stand_in.answer_text(plan, resumed=resume)
        stand_in.pause(0.4)
        stream.item("agent_message", text=answer)
        rollout.item({"type": "message", "role": "assistant", "phase": "final_answer",
                      "content": [{"type": "output_text", "text": answer}]})
    rollout.event({"type": "task_complete", "turn_id": turn, "last_agent_message": answer})
    record.update(total=total, turns=record["turns"] + 1)
    Thread(home, thread).save(record)
    emit({"type": "turn.completed", "usage": dict(total)})
    # A run past its cap: the evaluator stops it here, as it stops Codex once a turn's usage is in.
    lingering = float(plan.get("linger") or 0)
    if lingering > 0:
        time.sleep(lingering)


def main():
    arguments = sys.argv[1:]
    while arguments[:1] == ["--no-daemon"]:
        arguments = arguments[1:]
    if arguments[:1] == ["app-server"]:
        fail("Error: the offline Codex stand-in has no app-server (goal sessions): use a "
             "harness that runs `codex exec`, such as seeds/baseline", 2)
    if arguments[:1] != ["exec"]:
        fail(f"Error: the offline Codex stand-in plays `codex exec` only, not {arguments[:1]}", 2)
    settings = settings_of(arguments)
    prompt = sys.stdin.read()
    workspace = Path(option(arguments, "--cd") or option(arguments, "-C") or os.getcwd())
    step, values = stand_in.read_inputs(workspace)
    if step or option(arguments, "--output-schema") or settings.get("features.shell_tool") == "false":
        return ask_session(arguments, settings, prompt, workspace, step, values)
    return base_model(arguments, settings, prompt)


if __name__ == "__main__":
    sys.exit(main())
