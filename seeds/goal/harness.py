#!/usr/bin/env python3
"""Standalone persistent-goal client for Codex CLI 0.160.0 (Python standard library only)."""

import argparse
from collections import deque
import errno
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import signal
import subprocess
import sys
import threading
import time

HARNESS_API = "codex-cli-v1"
RETRY_SECONDS = 600
REQUEST_SECONDS = 120
IDLE_SECONDS = 30
ERROR_SECONDS = 120  # after an error that Codex does not retry, the wait for its failed turn to end
CLOSE_SECONDS = 60  # a clean exit after stdin closes; a killed Codex leaves its usage uncertain
OBJECTIVE = (
    "Resolve the mathematical problem supplied in the user message completely. "
    "Check every requirement and give the full rigorous solution in your final message. "
    "Mark the goal complete only when that full solution is ready."
)
PROMPT = """Solve the following problem: give a complete, rigorous solution.

Resolve the problem, not merely report on it. An open-problem claim, partial result, plan, or
reduction to an unproved claim is not a solution. A well-established complexity assumption is
allowed only where the problem permits it, and must be stated explicitly. If stuck, try another
approach. Use the persistent goal to keep working. Mark it complete only when the problem is
fully resolved, then give the full solution in your final message. Do not publish an answer file:
the client will save your final message after the goal and its turn are both complete.

PROBLEM:
{problem}"""
CONTINUE = (
    "Continue the existing goal from your work so far. Check all requirements. "
    "If complete, mark the goal complete and provide the full solution as your final message; "
    "otherwise keep working."
)
# Streaming deltas: the completed items carry everything, and every delta would be logged.
SUPPRESSED = [
    "item/agentMessage/delta", "item/reasoning/textDelta", "item/reasoning/summaryTextDelta",
    "item/reasoning/summaryPartAdded", "item/commandExecution/outputDelta",
    "item/fileChange/outputDelta",
]


class Retryable(Exception):
    """A process, transport, or provider failure; keep the thread and reconnect."""


class Stopped(Exception):
    """Invalid configuration, explicit stop, or exhausted budget; never an answer."""


def atomic_write(path, text):
    temporary = path.with_name(path.name + f".tmp-{os.getpid()}")
    with temporary.open("w", encoding="utf-8") as stream:
        stream.write(text)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def failure(error):
    error = error if isinstance(error, dict) else {"message": str(error)}
    code = error.get("code")
    kind = error.get("codexErrorInfo")
    if isinstance(kind, dict):
        kind = next(iter(kind), None)
    message = error.get("message") or repr(error)
    if code in (-32600, -32601, -32602) or kind in {
        "badRequest", "contextWindowExceeded", "sessionBudgetExceeded", "cyberPolicy",
        "misalignmentPolicyViolation", "tooManyDenials", "sandboxError",
    }:
        return Stopped(message)
    return Retryable(message)


class Server:
    """Newline-delimited JSON-RPC, preserving notifications received during requests."""

    def __init__(self, command, workspace, event_path, stderr_path):
        self.number = 0
        self.inbox = queue.Queue()
        self.pending = deque()
        self.events = event_path.open("a", encoding="utf-8")
        self.errors = stderr_path.open("a", encoding="utf-8")
        self.lock = threading.Lock()
        try:
            self.process = subprocess.Popen(
                command, cwd=workspace, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=self.errors, text=True, encoding="utf-8", errors="replace", bufsize=1,
                start_new_session=os.name != "nt",
            )
        except OSError as error:
            self.events.close()
            self.errors.close()
            if error.errno in (errno.ENOENT, errno.EACCES, errno.ENOEXEC):
                raise Stopped(f"Cannot execute configured Codex: {error}") from error
            raise Retryable(f"Could not start Codex: {error}") from error
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def record(self, direction, message):
        with self.lock:
            self.events.write(json.dumps({"time": time.time(), "direction": direction,
                                          "message": message}, ensure_ascii=False) + "\n")
            self.events.flush()

    def read(self):
        try:
            for line in self.process.stdout:
                try:
                    message = json.loads(line)
                except ValueError:
                    message = {"unparsed": line}
                self.record("in", message)
                self.inbox.put(message)
        finally:
            self.inbox.put(None)

    def send(self, message):
        self.record("out", message)
        try:
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
        except (OSError, ValueError) as error:
            raise Retryable(f"Codex stdin closed: {error}") from error

    def receive(self, timeout):
        try:
            message = self.inbox.get(timeout=timeout)
        except queue.Empty:
            return {}
        if message is None:
            # EOF can precede waitpid by a moment. Usage/exec failures cannot be
            # repaired by reconnecting and must not loop forever as outages.
            try:
                code = self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                code = self.process.poll()
            if code in (2, 126, 127):
                raise Stopped(f"Codex rejected its command or configuration (exit {code}); see stderr log")
            raise Retryable(f"Codex app-server exited ({code})")
        if not isinstance(message, dict):
            raise Retryable("Codex emitted a non-object protocol message")
        if "method" in message and "id" in message:
            # This unattended client grants no approvals and supplies no fabricated user input.
            self.send({"id": message["id"], "error": {
                "code": -32601, "message": "Unattended client cannot answer server requests."}})
        return message

    def request(self, method, params):
        self.number += 1
        number = self.number
        self.send({"id": number, "method": method, "params": params})
        deadline = time.monotonic() + REQUEST_SECONDS
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                raise Retryable(f"Codex did not answer {method} within {REQUEST_SECONDS}s")
            message = self.receive(min(left, 1))
            if message.get("id") == number and "method" not in message:
                if "error" in message:
                    raise failure(message["error"])
                return message.get("result") or {}
            if message:
                self.pending.append(message)

    def next_event(self, timeout=1):
        return self.pending.popleft() if self.pending else self.receive(timeout)

    def close(self):
        # EOF is the app-server's normal shutdown. A successful goal must not look like
        # an interrupted model process to an external usage observer.
        try:
            self.process.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            if self.process.poll() is None:
                try:
                    self.process.wait(timeout=CLOSE_SECONDS)
                except subprocess.TimeoutExpired:
                    if os.name == "nt":
                        self.process.terminate()
                    else:
                        os.killpg(self.process.pid, signal.SIGTERM)
                    try:
                        self.process.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        if os.name == "nt":
                            self.process.kill()
                        else:
                            os.killpg(self.process.pid, signal.SIGKILL)
                        self.process.wait(timeout=5)
        except (ProcessLookupError, subprocess.TimeoutExpired):
            pass
        self.reader.join(timeout=2)
        # A reader still draining stdout retains its log until this process exits.
        if not self.reader.is_alive():
            self.process.stdout.close()
            self.events.close()
        self.errors.close()


def fixed_config(args):
    return {
        "model": args.model,
        "model_reasoning_effort": args.reasoning_effort,
        # Codex 0.160.0 reads any other agents.* key as an agent role (and refuses to start).
        "agents": {"enabled": args.sub_agents,
                   "max_threads": args.agent_threads,
                   "default_subagent_model": args.model,
                   "default_subagent_reasoning_effort": args.reasoning_effort},
        # Persistent goals (thread/goal/*) need the goals feature, in the flags and the thread.
        "features": {"goals": True, "multi_agent": False, "multi_agent_v2": {
            "enabled": args.sub_agents,
            "max_concurrent_threads_per_session": args.agent_threads,
            "expose_spawn_agent_model_overrides": False}},
    }


def config_flags(config, prefix=""):
    flags = []
    for key, value in config.items():
        key = prefix + key
        if isinstance(value, dict):
            flags.extend(config_flags(value, key + "."))
        else:
            flags.extend(["-c", key + "=" + json.dumps(value)])
    return flags


class Goal:
    def __init__(self, args):
        self.args = args
        self.output = Path(args.output).resolve()
        self.output.parent.mkdir(parents=True, exist_ok=True)
        self.path = self.output.with_name(self.output.name + ".state.json")
        # The model's working directory, in the harness's own (the evaluator's work folder; the
        # output's folder is the harness's alone).
        self.workspace = Path.cwd() / (self.output.name + ".work")
        self.workspace.mkdir(exist_ok=True)
        self.problem = Path(args.problem).resolve().read_text(encoding="utf-8").strip()
        if not self.problem:
            raise Stopped("The problem file is empty")
        self.config = fixed_config(args)
        self.running = False
        self.error, self.error_at = None, None  # an error whose failed turn/completed is awaited
        self.unwritten = False  # the thread was opened but Codex has not written its session file
        identity = {"problem_sha256": hashlib.sha256(self.problem.encode()).hexdigest(),
                    "config": self.config, "output": str(self.output)}
        self.state = json.loads(self.path.read_text(encoding="utf-8")) if self.path.exists() else {
            "identity": identity, "thread_id": None, "goal_status": None,
            "turn": None, "answer": None, "status": "starting"}
        if self.state.get("identity") != identity:
            raise Stopped("Checkpoint belongs to a different problem or fixed configuration")
        if self.output.exists() and self.state.get("status") != "complete":
            raise Stopped("Output already exists without a completed checkpoint; choose a new output")
        self.save()

    def save(self):
        state = self.state
        if self.unwritten:  # Codex has no session file for this thread yet: nothing to resume
            state = {**state, "thread_id": None}
        atomic_write(self.path, json.dumps(state, indent=2, ensure_ascii=False) + "\n")

    def update_goal(self, goal):
        self.state["goal_status"] = (goal or {}).get("status")
        self.save()
        # usageLimited is retried: its failed turn raises Retryable, and the next start's
        # start_turn (paused, turn/start, active) resets the goal once the limit has passed.
        if self.state["goal_status"] == "budgetLimited":
            raise Stopped("Codex goal reached " + self.state["goal_status"])

    def update_turn(self, turn):
        if not turn or not turn.get("id"):
            return
        previous = self.state.get("turn") or {}
        if previous.get("id") != turn["id"]:
            self.state["answer"] = None
        self.state["turn"] = {"id": turn["id"], "status": turn.get("status")}
        for item in turn.get("items") or []:
            self.collect(item)
        self.save()

    def collect(self, item):
        if (item.get("type") == "agentMessage" and item.get("phase") in (None, "final_answer")
                and item.get("delivery") != "async" and isinstance(item.get("text"), str)
                and item["text"].strip()):
            self.state["answer"] = item["text"]

    def event(self, message):
        params = message.get("params") or {}
        method = message.get("method")
        if method == "error" and params.get("threadId") in (None, self.state["thread_id"]):
            if params.get("willRetry"):
                return
            if not self.running:
                raise failure(params.get("error"))
            # The failed turn/completed follows: closing Codex before it would end the turn as
            # interrupted, and the thread would keep a note of that for the next request.
            if self.error_at is None:
                self.error, self.error_at = params.get("error"), time.monotonic()
            return
        if params.get("threadId") != self.state["thread_id"]:
            return  # Subagents' answers and goals never complete the root task.
        if method in ("turn/started", "turn/completed"):
            self.update_turn(params.get("turn"))
            self.running = method == "turn/started"
            if method == "turn/completed":
                status = (self.state.get("turn") or {}).get("status")
                if status != "completed":
                    raise failure((params.get("turn") or {}).get("error") or self.error or status)
        elif method == "item/completed":
            if params.get("turnId") == (self.state.get("turn") or {}).get("id"):
                self.collect(params.get("item") or {})
                self.save()
        elif method == "thread/goal/updated":
            self.update_goal(params.get("goal"))
        elif method == "error" and not params.get("willRetry"):
            raise failure(params.get("error"))

    def drain(self, server):
        while server.pending:
            self.event(server.pending.popleft())

    def finished(self):
        return (self.state.get("goal_status") == "complete"
                and (self.state.get("turn") or {}).get("status") == "completed"
                and bool(self.state.get("answer")))

    def set_goal(self, server, **fields):
        result = server.request("thread/goal/set", {"threadId": self.state["thread_id"], **fields})
        self.unwritten = False  # Codex 0.160.0 writes a new thread's session file at its first goal/set
        self.update_goal(result.get("goal"))
        self.drain(server)

    def start_turn(self, server, text):
        # Pausing prevents automatic continuation racing our explicit turn.
        self.set_goal(server, status="paused")
        result = server.request("turn/start", {
            "threadId": self.state["thread_id"], "input": [{"type": "text", "text": text}],
            "model": self.args.model, "effort": self.args.reasoning_effort,
        })
        self.update_turn(result.get("turn"))
        self.running = True
        if not (self.state.get("turn") or {}).get("id"):
            raise Stopped("Codex returned no turn id")
        self.drain(server)
        if self.state["goal_status"] != "complete":
            self.set_goal(server, status="active")

    def session(self, server):
        self.running = False
        self.error, self.error_at = None, None
        server.request("initialize", {"clientInfo": {
            "name": "standalone_goal_seed", "version": "1.0", "title": "Standalone goal seed"},
            "capabilities": {"experimentalApi": True, "optOutNotificationMethods": SUPPRESSED}})
        server.send({"method": "initialized"})
        saved = self.state["thread_id"]
        params = {"model": self.args.model, "config": self.config,
                  "cwd": str(self.workspace), "approvalPolicy": "never"}
        params.update({"threadId": saved, "excludeTurns": False} if saved else {"ephemeral": False})
        result = server.request("thread/resume" if saved else "thread/start", params)
        thread = result.get("thread") or {}
        if not thread.get("id") or (saved and thread["id"] != saved):
            raise Stopped("Codex did not return the requested persistent thread")
        self.state["thread_id"] = thread["id"]
        self.state["status"] = "working"
        # Persist before any model turn is requested. A new thread's id is kept only once Codex has
        # written its session file (first goal/set): stopped earlier, Continue opens a new thread.
        self.unwritten = not saved
        self.save()
        if thread.get("turns"):
            self.update_turn(thread["turns"][-1])
        self.drain(server)
        result = server.request("thread/goal/get", {"threadId": thread["id"]})
        self.update_goal(result.get("goal"))
        self.drain(server)
        if self.finished():
            return
        if not result.get("goal"):
            self.set_goal(server, objective=OBJECTIVE, status="paused")
        elif self.state["goal_status"] == "paused" and saved:
            # A prior crashed process can leave our pre-turn pause persisted. Continue the same
            # authorized task; explicit process interruption remains controlled by the caller.
            pass
        self.running = self.running or (thread.get("status") or {}).get("type") == "active"
        if not self.running:
            text = PROMPT.format(problem=self.problem)
            if saved:
                text = "Resume the existing thread and reuse its work.\n\n" + text
            self.start_turn(server, text)
        idle_since = time.monotonic()
        while not self.finished():
            if self.error_at is not None and time.monotonic() - self.error_at > ERROR_SECONDS:
                raise failure(self.error)
            message = server.next_event(timeout=1)
            if message:
                self.event(message)
                idle_since = time.monotonic()
            elif not self.running and time.monotonic() - idle_since >= IDLE_SECONDS:
                # Codex normally continues active goals itself; recover a quiet/blocked goal.
                self.start_turn(server, CONTINUE)
                idle_since = time.monotonic()

    def run(self):
        if self.state.get("status") == "complete" and self.finished():
            atomic_write(self.output, self.state["answer"])
            return
        binary = shutil.which(self.args.codex)
        if binary is None:
            raise Stopped(f"Codex binary not found: {self.args.codex}")
        command = [str(Path(binary).resolve()), "app-server", "--stdio", *config_flags(self.config)]
        while True:
            server = None
            try:
                server = Server(command, self.workspace,
                                self.output.with_name(self.output.name + ".events.jsonl"),
                                self.output.with_name(self.output.name + ".stderr.log"))
                self.session(server)
                self.state["status"] = "complete"
                self.save()
                atomic_write(self.output, self.state["answer"])
                return
            except Retryable as error:
                self.state.update(status="retrying", last_error=str(error), retry_at=time.time() + RETRY_SECONDS)
                self.save()
                print(f"Connection/process failure: {error}. Retrying the same thread in 600s.", file=sys.stderr)
            finally:
                if server is not None:
                    server.close()
            time.sleep(RETRY_SECONDS)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--problem", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--model", required=True)
    parser.add_argument("--reasoning-effort", required=True)
    parser.add_argument("--agent-threads", default=1, type=int)
    parser.add_argument("--sub-agents", default="false", choices=("true", "false"))
    parser.add_argument("--codex", default="codex")
    args = parser.parse_args(argv)
    args.sub_agents = args.sub_agents == "true"
    if args.agent_threads < 1 or (not args.sub_agents and args.agent_threads != 1):
        parser.error("agent-threads must be positive, and must be 1 when sub-agents is false")
    def stop(signum, frame):
        raise KeyboardInterrupt

    previous_term = signal.signal(signal.SIGTERM, stop)
    try:
        Goal(args).run()
    except KeyboardInterrupt:
        print("Interrupted; checkpoint retained. No incomplete answer published.", file=sys.stderr)
        return 130
    except (Stopped, ValueError, OSError) as error:
        print(f"Goal did not complete: {error}", file=sys.stderr)
        return 1
    finally:
        signal.signal(signal.SIGTERM, previous_term)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
