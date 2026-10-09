"""Offline stand-in for `codex exec` as the judge. Never imports or calls a model service.

Judge command: [sys.executable, "-B", "<abs path>/tests/fake_codex_judge.py", "--fake-judge=MODE"].
It reads the prompt (the judge's prompt, prompts/judge.md filled in; v1's judge/prompts/
critic_input.md gave the same text) from stdin, accepts and ignores every other flag, writes its
final message to the --output-last-message (or -o) path and prints `codex exec --json` events:
thread.started, turn.started, a reasoning item, an agent_message item and turn.completed with
usage. The proof it fixes or copies is read from the prompt. tests/fake_codex.py hands it every
call that has --output-schema, so a workflow whose models all run fake_codex.py has a judge.

--fake-judge=MODE (default pass):
  pass        {"verdict": "pass", "edits": "none"}                          -> PASS, score 1
  fix         pass, edits applied, solution = the proof + FIX               -> PASS_WITH_FIX, score 1
  reject      reject with bugs = BUG                                        -> REJECT, score 0
  short-fix   pass, edits applied, a quarter of the proof, empty bugs       -> REJECT, score 0
              (normalization rejects a fix shorter than half the proof)
  copy        pass, edits none, the proof copied back (CRLF line ends and
              trailing spaces, which normalization ignores)                 -> PASS, score 1
  invalid     a final message that is not JSON
  bad-schema  JSON with verdict "maybe" and no bugs field
  empty       an empty final message (codex_call fails: no final response)
  slow        sleeps --fake-sleep seconds (default 30) first, then answers pass
  exit        an error event and turn.failed, then exit code 1, no answer
  A-then-B    mode A on the first call for a judge folder, B on later calls, e.g. invalid-then-pass,
              exit-then-fix. Calls are counted in fake-judge-state.json in the judge folder (the
              parent of the attempt folder that holds the output file).
--fake-by-proof=JSON  {"text": MODE, ...}: the first text found in the reviewed proof picks the
                      mode, e.g. {"fake proof 2": "pass"} with --fake-judge=reject passes only
                      proofs containing "fake proof 2"; --fake-judge applies when none is found.
--fake-echo=PATH      also write the prompt to PATH (each call overwrites it; codex_call keeps
                      every prompt in <attempt folder>/prompt.txt anyway).
--fake-sleep=SECONDS  how long slow sleeps.
--fake-record=DIR     write DIR/<pid>.json: {"pid", "start", "end" (on completion)}.
--fake-limits=K       the first K calls for a judge folder end as Codex does at the account's usage
                      limit (an error event and turn.failed, "You've hit your usage limit...", exit
                      code 1, an empty output file); counted in fake-limits.txt in the judge folder.

Sessions, as tests/fake_codex.py keeps them (tests/fake_sessions.py): a call without --ephemeral
keeps its thread (a new uuid, recorded in fake-sessions.json in its working folder) and `codex exec
... resume <id> -` resumes one, answering about the proof its thread was given (a continue text
holds none); an id that is not recorded ends with "thread/resume failed: no rollout found for
thread id <id>" and exit code 1. A kept thread's turn.completed has the thread's total. An
--ephemeral call prints the thread id 0199a213-81c0-7800-8aa1-bbab2a035a53.
"""

import json
import os
import sys
import time
import uuid
from pathlib import Path

import fake_sessions

if "app-server" in sys.argv[1:]:
    raise SystemExit(0)  # No rate-limit reader here (tests/fake_codex.py has one).

FIX = "\nFix: the case n = 0 holds by direct substitution."
BUG = 'The step "clearly the bound holds" is unjustified; it fails for n = 1.'
arguments = sys.argv[1:]
started = time.time()


def option(name, default=None):
    prefix = f"--{name}="
    return next((a[len(prefix) :] for a in arguments if a.startswith(prefix)), default)


def output_path():
    for index, argument in enumerate(arguments):
        if argument in ("--output-last-message", "-o") and index + 1 < len(arguments):
            return Path(arguments[index + 1])
        if argument.startswith("--output-last-message="):
            return Path(argument.split("=", 1)[1])
    return None


def note(**fields):
    if option("fake-record"):
        path = Path(option("fake-record")) / f"{os.getpid()}.json"
        previous = json.loads(path.read_text()) if path.exists() else {}
        path.write_text(json.dumps({**previous, "pid": os.getpid(), "start": started, **fields}))


def emit(event):
    print(json.dumps(event), flush=True)


def kept_count(path, limit):
    """Whether this call is one of the first `limit` counted in the file at path."""
    done = int(path.read_text()) if path.exists() else 0
    if done >= limit:
        return False
    path.write_text(str(done + 1))
    return True


note()
prompt = sys.stdin.read()
output = output_path()
if option("fake-echo"):
    Path(option("fake-echo")).write_text(prompt, encoding="utf-8")

# The session: a resumed thread (`resume <id>`), a kept one (no --ephemeral) or neither.
workspace = Path.cwd()
judge_folder = output.parent.parent if output else workspace
resumed = arguments[arguments.index("resume") + 1] if "resume" in arguments else None
if resumed is not None and resumed not in fake_sessions.known(workspace):
    words = f"thread/resume failed: no rollout found for thread id {resumed}"
    emit({"type": "error", "message": words})
    print(f"Error: {words}", file=sys.stderr)
    raise SystemExit(1)
kept = "--ephemeral" not in arguments
thread = resumed or (str(uuid.uuid4()) if kept else "0199a213-81c0-7800-8aa1-bbab2a035a53")
if kept:
    fake_sessions.record(workspace, thread, resumed is not None, prompt)

# The reviewed proof sits between these two lines of the judge's prompt; a retry prompt repeats it.
# A resumed thread was given it before (its first prompt, kept in fake-totals.json).
original = prompt.split("\n\nSTRUCTURED OUTPUT RECOVERY RETRY\n", 1)[0]
start = original.find("SUBMITTED TEXT:\n")
end = original.rfind("\n\nDECISION: ")
proof = original[start + len("SUBMITTED TEXT:\n") : end] if 0 <= start < end else ""
earlier = (fake_sessions.total(workspace, thread) or {}) if kept else {}
if resumed is not None and not proof:
    proof = earlier.get("proof", "")

modes = json.loads(option("fake-by-proof", "{}"))
mode = next((m for text, m in modes.items() if text in proof), option("fake-judge", "pass"))
if "-then-" in mode:
    first, later = mode.split("-then-", 1)
    state = (output.parent.parent if output else Path.cwd()) / "fake-judge-state.json"
    calls = json.loads(state.read_text(encoding="utf-8"))["calls"] if state.exists() else 0
    state.write_text(json.dumps({"calls": calls + 1}), encoding="utf-8")
    mode = first if calls == 0 else later

emit({"type": "thread.started", "thread_id": thread})
if kept:  # what the thread was given, for a later `exec resume` of it
    fake_sessions.keep_total(workspace, thread, {**earlier, "proof": proof})
emit({"type": "turn.started"})
limits = option("fake-limits")
if limits and kept_count(judge_folder / "fake-limits.txt", int(limits)):
    words = (
        "You've hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit "
        "https://chatgpt.com/codex/settings/usage to purchase more credits or try again in 3 days."
    )
    emit({"type": "error", "message": words})
    emit({"type": "turn.failed", "error": {"message": words}})
    if output is not None:
        output.write_text("", encoding="utf-8")  # as the real CLI leaves it
    raise SystemExit(1)
emit(
    {
        "type": "item.completed",
        "item": {
            "id": "item_0",
            "type": "reasoning",
            "text": "**Checking the proof**\n\nVerifying each step against the statement.",
        },
    }
)
if mode == "slow":
    time.sleep(float(option("fake-sleep", "30")))
    mode = "pass"
if mode == "exit":
    print("fake judge provider unavailable", file=sys.stderr, flush=True)
    emit({"type": "error", "message": "fake judge provider unavailable"})
    emit({"type": "turn.failed", "error": {"message": "fake judge provider unavailable"}})
    raise SystemExit(1)

answers = {
    "pass": {"verdict": "pass", "edits": "none", "solution": "", "bugs": ""},
    "fix": {"verdict": "pass", "edits": "applied", "solution": proof.rstrip() + FIX, "bugs": ""},
    "reject": {"verdict": "reject", "edits": "none", "solution": "", "bugs": BUG},
    "short-fix": {
        "verdict": "pass",
        "edits": "applied",
        "solution": proof.strip()[: len(proof.strip()) // 4],
        "bugs": "",
    },
    "copy": {
        "verdict": "pass",
        "edits": "none",
        "solution": "\r\n".join(line + "  " for line in proof.split("\n")),
        "bugs": "",
    },
    "bad-schema": {"verdict": "maybe", "edits": "none", "solution": ""},
}
if mode in answers:
    message = json.dumps(answers[mode], ensure_ascii=False)
elif mode == "invalid":
    message = "I checked the proof and it looks correct."
elif mode == "empty":
    message = ""
else:
    print(f"fake_codex_judge.py: unknown mode {mode!r}", file=sys.stderr)
    raise SystemExit(2)

if output is not None:
    output.write_text(message, encoding="utf-8")
emit({"type": "item.completed", "item": {"id": "item_1", "type": "agent_message", "text": message}})
# Inclusive counts, as Codex reports them: input includes cached tokens, output includes reasoning.
# A kept thread's turn.completed has the thread's total, which the thread keeps.
usage = {
    "input_tokens": 2000 + len(prompt) // 4,
    "cached_input_tokens": min(1024, len(prompt) // 8),
    "cache_write_input_tokens": 0,
    "output_tokens": 1500 + len(message) // 4,
    "reasoning_output_tokens": 1500,
}
if kept:
    before = fake_sessions.total(workspace, thread) or {}
    usage = fake_sessions.added(before.get("usage") or {}, usage)
    fake_sessions.keep_total(workspace, thread, {**before, "usage": usage})
emit({"type": "turn.completed", "usage": usage})
note(end=time.time())
