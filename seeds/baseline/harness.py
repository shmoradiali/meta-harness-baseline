#!/usr/bin/env python3
"""One `codex exec` turn per problem: the problem as the only message, the model's shell as its only
tool, nothing else (Python standard library only).

The message is problem.md as it is, then a time-limit block. Codex gets one line of base
instructions, a model catalog that fixes the model's metadata (catalog.json: the shell tools, no
other) and no other context, with the flags of a benchmark's minimal-context Codex command. It
works in the harness's working directory (the model's empty /work); the problem, the output and the
checkpoint are in the output's folder, which the model's commands cannot reach. The answer is the
turn's last completed agent message, unless a tool call follows it, written as soon as the turn
completes. A turn that completes without one ends the run without an answer. A failed attempt
(a nonzero exit, or an error that no answer came after) is resumed in the same session with one
fixed sentence, 60 seconds later; after 3 failed attempts in a row for a problem that asks for its
final answer in \\boxed{}, 10 for any other, counted afresh after an attempt in which the model made
progress, the harness gives up. When the evaluator stops a call at the token cap and gives the run
its grace (the limit file, MH_LIMIT_FILE), the session is resumed with the file's message, and that
turn's answer is the run's. See README.md.
"""

import argparse
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HARNESS_API = "codex-cli-v1"
HERE = Path(__file__).resolve().parent
INSTRUCTIONS = "Use the available shell tools to solve the user's task."
# The message of every resumed attempt, in the same session.
CONTINUE = "Continue the interrupted task from where it stopped."
TIME_LIMIT = (
    "## Time limit\n"
    "You have at the very most {hours} hours to finish this question, including tool use and any "
    "continuations.\n"
    "This attempt started at {started}. Your deadline is {deadline}.\n"
    "These timestamps are in UTC. You can check the current time with `date -u`; submit your final "
    "answer before the deadline.\n"
    "Exceeding the time limit counts as incorrect.\n"
)
TIME_LIMIT_SECONDS = 43200  # when MH_TIME_LIMIT_SECONDS gives none
RETRY_SECONDS = 60  # the wait after every failed attempt
# Failed attempts in a row, with no progress in between, that are resumed before the harness gives
# up: ANSWER_RECOVERIES for a problem that asks for its final answer in \boxed{} (ANSWER_FORMAT),
# RECOVERIES for any other (a proof, say).
RECOVERIES = 10
ANSWER_RECOVERIES = 3
ANSWER_FORMAT = re.compile(r"\\boxed\{")
STOP_SECONDS = 60  # after Ctrl-C or SIGTERM: how long Codex may take to end its interrupted turn
SAVE_SECONDS = 60  # while Codex runs: how often, at most, its events save the active time
# A line of Codex's stderr that reports an error ("Error: ...", "ERROR ...", maybe after a time).
ERROR_LINE = re.compile(r"^\s*(?:\[?\d{4}-\d\d-\d\dT\S+\]?\s+)?error\b", re.IGNORECASE)
# An absolute path in Codex's words for a failure (a file it could not read): the checkpoint keeps
# "<path>" instead, as it keeps no path of the machine (the records copy it where others read it).
# A URL's path stays.
ABSOLUTE_PATH = re.compile(r"(?<![^\s\"'`=(\[{,])/[^\s\"'`)\]},;:]+")
# The flags of a benchmark's minimal-context Codex command: Codex's own config.toml and rules left
# out, an unknown setting refused.
FLAGS = ("--ignore-user-config", "--ignore-rules", "--strict-config")
# -c settings. The catalog gives the model its shell tools and context/reasoning metadata from
# the evaluator's selected account model; the rest leaves out texts and tools Codex would add.
SETTINGS = (
    ("project_doc_max_bytes", 0),  # no AGENTS.md
    ("project_doc_fallback_filenames", []),
    ("personality", "none"),
    ("mcp_servers", {}),
    ("agents.enabled", False),  # no sub-agents
    ("tools.update_plan.enabled", False),
    ("skills.include_instructions", False),
    ("skills.bundled.enabled", False),
    ("include_permissions_instructions", False),  # no permissions text
    ("include_apps_instructions", False),
    ("include_collaboration_mode_instructions", False),  # no collaboration-mode text
    ("include_environment_context", False),  # no environment context (folder, shell, date, zone)
    ("memories.use_memories", False),
    ("memories.generate_memories", False),
    ("orchestrator.skills.enabled", False),
    ("orchestrator.mcp.enabled", False),
    ("tools.experimental_request_user_input.enabled", False),  # no request_user_input tool
    ("allow_login_shell", False),  # commands run in a non-login shell
)
# code_mode_host only keeps code mode's executor (code mode stays off: no tool of its own).
ENABLE = ("code_mode_host", "shell_tool", "unified_exec")
# Every other feature that could add a tool, a text or a shell snapshot (which would source a login
# shell's environment into the model's commands).
DISABLE = (
    "apps", "auth_elicitation", "computer_use", "goals", "hooks", "image_generation",
    "in_app_updates", "mentions_v2", "multi_agent", "multi_agent_v2", "personality",
    "plugin_sharing", "plugins", "recommended_plugins", "remote_plugin", "shell_snapshot",
    "skill_mcp_dependency_install", "skill_search", "tool_call_mcp_elicitation", "tool_suggest",
    "view_image", "workspace_dependencies", "browser_use", "browser_use_external",
    "browser_use_full_cdp_access", "in_app_browser", "standalone_web_search",
)


class Stopped(Exception):
    """No answer: a configuration error, a checkpoint that is refused, or a run that failed."""


def atomic_write(path, data):
    temporary = path.with_name(path.name + f".tmp-{os.getpid()}")
    with temporary.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def toml(value):
    """A -c value: JSON spells these values (text, numbers, booleans, [] and {}) as TOML does."""
    return json.dumps(value)


def model_catalog(model, metadata_path=None):
    """Adapt the generic shell-only template to the requested model and public account metadata."""
    entry = json.loads((HERE / "catalog.json").read_text(encoding="utf-8"))["models"][0]
    path = metadata_path if metadata_path is not None else os.environ.get("MH_MODEL_CATALOG")
    if path:
        try:
            catalog = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            raise Stopped("Cannot read the evaluator's model metadata") from error
        if not isinstance(catalog, dict) or not isinstance(catalog.get("models"), list):
            raise Stopped("The evaluator's model metadata is not a catalog")
        allowed = {"context_window", "max_context_window", "effective_context_window_percent",
                   "supported_reasoning_levels", "default_reasoning_level",
                   "supports_reasoning_summary_parameter", "default_reasoning_summary"}
        for candidate in catalog["models"]:
            if isinstance(candidate, dict) and candidate.get("slug") == model:
                entry.update({key: candidate[key] for key in allowed if key in candidate})
                break
    entry.update(slug=model, display_name=model)
    return {"models": [entry]}


def context_window(catalog):
    """Use the account's maximum when offered, otherwise the catalog's default context."""
    entry = catalog["models"][0]
    for key in ("max_context_window", "context_window"):
        value = entry.get(key)
        if type(value) is int and value > 0:
            return value
    return None


def time_limit_seconds():
    try:
        seconds = int(os.environ.get("MH_TIME_LIMIT_SECONDS") or TIME_LIMIT_SECONDS)
    except ValueError:
        seconds = TIME_LIMIT_SECONDS
    return seconds if seconds > 0 else TIME_LIMIT_SECONDS


def recovery_limit(problem):
    """The failed attempts in a row a problem gets: ANSWER_RECOVERIES when it asks for its final
    answer in \\boxed{}, else RECOVERIES."""
    return ANSWER_RECOVERIES if ANSWER_FORMAT.search(problem) else RECOVERIES


def first_message(problem, seconds, started=None):
    """The problem as it is, then the time-limit block from `started` (now if none; UTC, to the
    second)."""
    started = started or datetime.now(timezone.utc)
    return problem + "\n\n" + TIME_LIMIT.format(
        hours=f"{seconds / 3600:g}", started=started.isoformat(timespec="seconds"),
        deadline=(started + timedelta(seconds=seconds)).isoformat(timespec="seconds"))


def final_answer(text):
    """The final message as it is judged: its thinking block (from the first <think> or <thought>,
    or the start, to the last closing tag) taken out, then stripped."""
    text = text.replace("<thought>", "<think>").replace("</thought>", "</think>")
    if "<think>" in text or "</think>" in text:
        start = max(text.find("<think>"), 0)
        text = text[:start] + text[text.rfind("</think>") + len("</think>"):]
    return text.strip()


def grace_message():
    """The message of the token cap's grace when the evaluator gave one: the limit file's
    (MH_LIMIT_FILE: JSON with "message"), else None. A file that is not there yet, or not yet
    whole, gives none."""
    path = os.environ.get("MH_LIMIT_FILE")
    if not path:
        return None
    try:
        found = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    message = found.get("message") if isinstance(found, dict) else None
    return message if isinstance(message, str) and message.strip() else CONTINUE


class Turn:
    """What one `codex exec --json` process reports: its session, its answer (the last agent message
    of the turn that no tool call follows, at turn.completed), the errors no answer came after, how
    the turn ended and how many items the model gave (reasoning, messages, commands)."""

    def __init__(self):
        self.session = None
        self.final = ""
        self.answer = None
        self.errors = []
        self.completed = False  # turn.completed
        self.failure = None  # turn.failed's words: Codex's last word on the turn
        self.items = 0

    def read(self, event):
        kind = event.get("type")
        item = event.get("item") if isinstance(event.get("item"), dict) else {}
        if kind == "thread.started":
            self.session = event.get("thread_id") or self.session
            self.final = ""
        elif kind == "turn.started":
            self.final = ""
        elif kind in ("item.started", "item.updated", "item.completed"):
            if item.get("type") == "agent_message":
                if kind == "item.completed" and item.get("phase") != "commentary":
                    self.final = str(item.get("text") or "")
            elif item.get("type") in ("command_execution", "mcp_tool_call", "web_search"):
                self.final = ""  # text before a tool call is progress, not the answer
            elif item.get("type") == "error":
                self.errors.append(str(item.get("message")))
            if kind == "item.completed" and item.get("type") != "error":
                self.items += 1
        elif kind == "turn.completed":
            self.completed = True
            answer = final_answer(self.final)
            if answer:
                self.answer, self.errors = answer, []
            self.final = ""
        elif kind in ("error", "turn.failed"):
            error = event.get("error") if kind == "turn.failed" else event
            text = error.get("message") if isinstance(error, dict) else error
            text = text if isinstance(text, str) else json.dumps(text, ensure_ascii=False)
            self.errors.append(text)
            if kind == "turn.failed":
                self.failure = text


def outcome(turn, code, stderr):
    """What an attempt came to, as a benchmark's Codex harness takes it, with Codex's words for a
    failure: "answered" (exit 0 with an answer no error came after); "empty" (exit 0, the turn
    completed and no error came after, but without an answer: the run's answer is empty);
    "failed" (a nonzero exit, an error that no answer came after, or no completed turn)."""
    if code == 0 and turn.answer is not None and not turn.errors:
        return "answered", None
    if code == 0 and turn.completed and not turn.errors:
        return "empty", None
    if turn.failure is not None:  # Codex's retries ("Reconnecting...") before it do not count
        words = [turn.failure]
    else:
        lines = [line for line in stderr.splitlines() if ERROR_LINE.match(line)
                 and "codex_core::tools" not in line] if code else []  # not its tool log
        words = turn.errors + lines
    return "failed", words[-1] if words else None


class Run:
    """The checkpoint (state.json in the hidden folder beside the output) keeps the first message
    and its deadline, the active time, the sessions (the current one, and every one opened), the
    failed attempts in a row and their limit, each attempt, the token cap's grace, the answer and
    what the output holds (published: the last answer a turn completed with), and no path of the
    machine (the output's path only as its hash). A restart resumes the session (or, with none,
    sends the first message again), without counting a failed attempt."""

    def __init__(self, args):
        self.clock = time.monotonic()  # this start's
        self.args = args
        self.catalog = model_catalog(args.model)
        # Codex works in the harness's working directory (the evaluator's work folder, the
        # model's /work); the output's folder is the harness's own.
        self.work = Path.cwd()
        self.output = Path(args.output).resolve()
        self.folder = self.output.with_name("." + self.output.name + ".harness")
        self.folder.mkdir(parents=True, exist_ok=True)
        self.path = self.folder / "state.json"
        # The problem as given, never stripped or re-encoded.
        with Path(args.problem).resolve().open(encoding="utf-8", newline="") as stream:
            self.problem = stream.read()
        if not self.problem.strip():
            raise Stopped("The problem file is empty")
        identity = {"problem_sha256": hashlib.sha256(self.problem.encode("utf-8")).hexdigest(),
                    "model": args.model, "reasoning_effort": args.reasoning_effort,
                    "output_sha256": hashlib.sha256(str(self.output).encode("utf-8")).hexdigest()}
        if self.path.exists():
            self.state = json.loads(self.path.read_text(encoding="utf-8"))
            if self.state.get("identity") != identity:
                raise Stopped("Checkpoint belongs to a different problem, model or output")
            # (one an earlier version of this harness wrote has neither)
            session = self.state.get("session_id")
            self.state.setdefault("sessions", [session] if session else [])
            self.state.setdefault("recovery_limit", recovery_limit(self.problem))
        else:
            seconds = time_limit_seconds()
            started = datetime.now(timezone.utc)
            self.state = {
                "identity": identity, "message": first_message(self.problem, seconds, started),
                "time_limit_seconds": seconds,
                # The time block's, as the model reads them.
                "started_at": started.isoformat(timespec="seconds"),
                "deadline_at": (started + timedelta(seconds=seconds)).isoformat(timespec="seconds"),
                # The time the harness has run, all its starts (each up to its last save), and
                # not the time between a stop and the next start (a pause), as the evaluator's
                # time limit counts. Recorded only: the evaluator stops the run at its limit.
                "active_seconds": 0,
                # Recorded only: this harness does not budget itself.
                "limits": {name: os.environ.get(name) for name in
                           ("MH_TOKEN_LIMIT", "MH_TIME_LIMIT_SECONDS", "MH_TOKEN_WEIGHTS")},
                # Every session the run opened, in order (a new one only when Codex lost the last).
                "session_id": None, "sessions": [],
                # Failed attempts since the last one in which the model made progress or the
                # session's start, and how many the problem gets.
                "recoveries": 0, "recovery_limit": recovery_limit(self.problem),
                # The token cap's grace once it began: when (the evaluator's limit file).
                "grace": None,
                "attempts": [], "answer": None, "published": None, "status": "running"}
        # An output this harness published before a pause is its own; any other is not.
        published = self.state.get("published")
        if self.output.exists() and self.state["status"] != "complete" and (
                published is None or self.output.read_bytes() != published.encode("utf-8")):
            raise Stopped("Output already exists and is not what this checkpoint published; "
                          "choose a new output")
        self.carried = float(self.state.get("active_seconds") or 0)  # the earlier starts'
        self.save()

    def active_seconds(self):
        return self.carried + time.monotonic() - self.clock

    def save(self):
        self.state["active_seconds"] = round(self.active_seconds(), 3)
        self.saved = time.monotonic()
        text = json.dumps(self.state, indent=2, ensure_ascii=False) + "\n"
        atomic_write(self.path, text.encode("utf-8"))

    def command(self, codex, session):
        command = [codex, "exec", *(["resume"] if session else []), "--json",
                   "--model", self.args.model, *FLAGS,
                   "-c", "model_reasoning_effort=" + toml(self.args.reasoning_effort),
                   "-c", "web_search=" + toml("disabled"),
                   "-c", "model_instructions_file=" + toml(str(self.folder / "instructions.md")),
                   "-c", "model_catalog_json=" + toml(str(self.folder / "catalog.json"))]
        window = context_window(self.catalog)
        if window is not None:
            command += ["-c", "model_context_window=" + toml(window)]
        for key, value in SETTINGS:
            command += ["-c", f"{key}={toml(value)}"]
        for feature in ENABLE:
            command += ["--enable", feature]
        for feature in DISABLE:
            command += ["--disable", feature]
        command.append("--skip-git-repo-check")
        command += [session] if session else ["--cd", "."]
        return command + ["--", "-"]  # the message on stdin

    def attempt(self, codex, kind, message):
        """One Codex process with this message, left to end by itself: its answer, or None (no
        answer). Its record says what it came to (outcome)."""
        session = self.state["session_id"]
        record = {"kind": kind, "session_id": session, "started_at": now()}
        self.state["attempts"].append(record)
        self.save()
        turn = Turn()
        errors = self.folder / "stderr.log"
        offset = errors.stat().st_size if errors.exists() else 0
        with tempfile.TemporaryFile() as stdin, errors.open("ab") as log, \
                (self.folder / "events.jsonl").open("ab") as events:
            stdin.write(message.encode("utf-8"))
            stdin.seek(0)
            # Codex works in the working directory; its events come on its own stdout.
            process = subprocess.Popen(self.command(codex, session), cwd=self.work,
                                       stdin=stdin, stdout=subprocess.PIPE, stderr=log)
            try:
                for line in process.stdout:
                    events.write(line)
                    events.flush()
                    if time.monotonic() - self.saved >= SAVE_SECONDS:
                        self.save()  # the active time so far: a pause may kill this process
                    try:
                        event = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(event, dict):
                        continue
                    turn.read(event)
                    if turn.session and not self.state["session_id"]:
                        self.state["session_id"] = turn.session
                        self.state["sessions"].append(turn.session)
                        self.save()
                    if turn.answer and self.state["answer"] != turn.answer:
                        # Kept, then published at once, before Codex exits: a restart from here
                        # needs no call.
                        self.state.update(answer=turn.answer, published=turn.answer)
                        self.save()
                        atomic_write(self.output, turn.answer.encode("utf-8"))
                code = process.wait()
            except KeyboardInterrupt:
                if process.poll() is None and os.name != "nt":
                    # As a terminal's Ctrl-C: Codex ends the turn as interrupted and keeps the
                    # session, which the next start resumes.
                    process.send_signal(signal.SIGINT)
                    try:
                        process.wait(timeout=STOP_SECONDS)
                    except subprocess.TimeoutExpired:
                        pass
                record.update(ended_at=now(), outcome="stopped")
                self.save()
                raise
            finally:
                process.stdout.close()
        with errors.open("rb") as log:
            log.seek(offset)
            stderr = log.read().decode("utf-8", "replace")
        result, words = outcome(turn, code, stderr)
        # Progress: its turn completed or the model gave an item (a reasoning summary, a message, a
        # command), that is, the provider answered the model's requests at least once.
        record.update(ended_at=now(), exit_code=code, answered=result == "answered",
                      outcome=result, model_items=turn.items,
                      progress=turn.completed or turn.items > 0)
        if words:
            record["error"] = ABSOLUTE_PATH.sub("<path>", words)[:300]
        if result != "answered":
            # A failure after the answer fails the attempt: the session is resumed. The answer
            # stays published until a later turn's replaces it.
            self.state["answer"] = None
            if (session and turn.session is None
                    and "no rollout found for thread id" in "\n".join([stderr, *turn.errors])):
                self.state["session_id"] = None  # Codex never saved the session: start afresh
        self.save()
        return turn.answer if result == "answered" else None

    def finish(self):
        self.state.update(status="complete", published=self.state["answer"])
        self.save()
        atomic_write(self.output, self.state["answer"].encode("utf-8"))

    def fail(self, reason):
        """The run ends without an answer, for good."""
        self.state.update(status="failed", failure=reason)
        self.save()
        raise Stopped(f"No answer: {reason} (see {self.path})")

    def next_attempt(self):
        """After a failed attempt, the next one's kind ("recovery"); it starts RETRY_SECONDS later
        and resumes the session. An attempt in which the model made progress starts the count of
        failed attempts in a row afresh; with recovery_limit of them used, the harness gives up
        (a benchmark's Codex harness then leaves the run to be done again)."""
        if self.state["attempts"][-1].get("progress"):
            self.state["recoveries"] = 0
        if self.state["recoveries"] >= self.state["recovery_limit"]:
            self.fail(f"{self.state['recoveries'] + 1} failed attempts in a row "
                      f"({self.state['attempts'][-1].get('error') or 'no error reported'})")
        self.state["recoveries"] += 1
        self.save()
        return "recovery"

    def message(self):
        """What an attempt sends: the first message, or the fixed sentence in a session."""
        return CONTINUE if self.state["session_id"] else self.state["message"]

    def turns(self, codex, kind, first, grace):
        """Attempts until one answers (finish), the first one with `first`, each failed one
        resumed RETRY_SECONDS later. Outside the cap's grace, the grace's limit file stops them
        after any attempt (grace)."""
        message = first
        while True:
            answer = self.attempt(codex, kind, message)
            if not grace and grace_message() is not None:
                return self.grace(codex)
            if answer is not None:
                return self.finish()
            if self.state["attempts"][-1]["outcome"] == "empty":
                self.fail("the turn completed without a final message")
            kind = self.next_attempt()
            time.sleep(RETRY_SECONDS)
            message = self.message()

    def grace(self, codex, kind="grace"):
        """The token cap's grace: the evaluator stopped the call, and the session is resumed at
        once with the limit file's message; that turn's answer is the run's. With no session to
        resume there is none."""
        if not self.state["session_id"]:
            self.fail("the token cap was reached before Codex opened a session")
        if not self.state.get("grace"):
            self.state.update(grace={"started_at": now()}, recoveries=0)
        self.state["answer"] = None
        self.save()
        return self.turns(codex, kind, grace_message() or CONTINUE, grace=True)

    def run(self):
        if self.state["status"] == "complete" or self.state["answer"]:
            self.finish()
            return
        if self.state["status"] == "failed":
            raise Stopped(f"No answer: {self.state.get('failure')} (see {self.path})")
        codex = shutil.which(self.args.codex)
        if codex is None:
            raise Stopped(f"Codex binary not found: {self.args.codex}")
        # Codex reads only paths that the evaluator allows: its two files are copied beside the
        # output.
        atomic_write(self.folder / "instructions.md", (INSTRUCTIONS + "\n").encode())
        atomic_write(self.folder / "catalog.json", (json.dumps(self.catalog, indent=2) + "\n").encode())
        if self.state.get("published") is not None and not self.output.exists():
            # Deleted before this start (as the evaluator does): published again.
            atomic_write(self.output, self.state["published"].encode("utf-8"))
        kind = "restart" if self.state["attempts"] else "start"
        if grace_message() is not None:  # a restart in the cap's grace: its message again
            return self.grace(codex, kind)
        self.turns(codex, kind, self.message(), grace=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--problem", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--reasoning-effort", required=True)
    parser.add_argument("--codex", default="codex")
    args = parser.parse_args(argv)

    def stop(signum, frame):
        raise KeyboardInterrupt

    previous_term = signal.signal(signal.SIGTERM, stop)
    try:
        Run(args).run()
    except KeyboardInterrupt:
        print("Interrupted; checkpoint retained. No incomplete answer published.", file=sys.stderr)
        return 130
    except (Stopped, ValueError, OSError) as error:
        print(f"Run did not complete: {error}", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_term)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
