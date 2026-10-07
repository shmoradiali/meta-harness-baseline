"""A small client for `codex app-server`: JSON-RPC over stdio, one JSON object per line.

The server prints three kinds of message:
  - a response to one of our requests (an "id" and a "result" or an "error"),
  - a notification (a "method" and no "id"),
  - a request from the server (an "id" and a "method"): an approval, a question, a tool call.
Nothing here ever approves anything: a request from the server is answered with an error at once,
and then handed on like a notification, so the caller can note that it happened.

One thread reads the server's output into a queue. `request` sends a request and waits for its own
response; the notifications that arrive meanwhile are kept, in order, for `next_message`. The caller
is one thread that sends requests and reads notifications, so nothing is lost or reordered.

The server starts in a process group of its own (its tools are children of it): `close` kills the
whole group. Standard library and limits.py only: this file knows nothing about goals.
"""

import collections
import json
import os
import queue
import subprocess
import threading
import time

import limits

POLL_SECONDS = 0.2  # how often a wait looks at its stop condition
REAP_SECONDS = 10  # how long a killed server may take to exit
LOG_LIMIT = 100_000  # characters of one message kept in the log (a huge output is cut)
REFUSED = {"code": -32601, "message": "This client answers no request from the server."}
# What of an account's rate limits is kept: the usage windows. (The rest is the account's plan and
# its credit balance: nobody who reads a run's files needs it.)
WINDOW_KEYS = ("limitId", "limitName", "primary", "secondary", "rateLimitReachedType")


class RpcError(Exception):
    """The server answered one of our requests with an error."""

    def __init__(self, method, error):
        error = error if isinstance(error, dict) else {"message": str(error)}
        self.method = method
        self.code = error.get("code")
        self.message = str(error.get("message", ""))
        super().__init__(f"{method} failed: {self.message}")


class ServerExited(Exception):
    """The server process ended (its output is closed). `code` is its exit code, or None."""

    def __init__(self, code):
        super().__init__(f"The app-server exited with code {code}")
        self.code = code


class AppServer:
    """One running `codex app-server` (or a stand-in).

    command: the whole command line. cwd, env: as for subprocess. stderr_path: where its stderr
    goes (default: nowhere). log_path: every message in both directions is appended there, one
    {"t", "dir", "msg"} JSON line each. on_start(process) is called once the process runs."""

    def __init__(self, command, *, cwd, env=None, stderr_path=None, log_path=None, on_start=None):
        self.number = 0  # the last request id we used
        self.inbox = queue.Queue()  # what the reader thread read; None marks the end of the output
        self.stash = collections.deque()  # notifications read while a request waited
        self.ended = False
        self.write_lock = threading.Lock()
        self.log_lock = threading.Lock()
        self.errors = open(stderr_path, "w", encoding="utf-8") if stderr_path else None
        self.log = open(log_path, "a", encoding="utf-8") if log_path else None
        try:
            self.process = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=self.errors or subprocess.DEVNULL,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                start_new_session=os.name != "nt",
            )
        except BaseException:
            self.close_files()
            raise
        if on_start is not None:
            try:
                on_start(self.process)
            except Exception:  # noqa: BLE001, S110 -- bookkeeping must not fail the session.
                pass
        self.reader = threading.Thread(target=self.read_output, name="app-server", daemon=True)
        self.reader.start()

    # --- Reading ---------------------------------------------------------------------------

    def read_output(self):
        """The reader thread: one message per line, until the server closes its output. It alone
        reads and closes stdout (closing it from another thread would block during a read)."""
        try:
            with self.process.stdout as stream:
                for line in stream:
                    message = parse(line)
                    self.record("in", message)
                    if "id" in message and "method" in message:
                        self.refuse(message)
                    self.inbox.put(message)
        except (OSError, ValueError):
            pass
        finally:
            self.inbox.put(None)  # whatever went wrong, the caller must learn that the end came

    def refuse(self, message):
        try:
            self.send({"id": message["id"], "error": REFUSED})
        except ServerExited:
            pass

    def take(self, timeout):
        """The next message the server printed, None when `timeout` seconds pass without one.
        Raises ServerExited once everything it printed has been taken and its output is closed."""
        if self.ended:
            raise ServerExited(self.exit_code())
        try:
            message = self.inbox.get(timeout=timeout)
        except queue.Empty:
            return None
        if message is None:
            self.ended = True
            raise ServerExited(self.exit_code())
        return message

    def next_message(self, timeout=POLL_SECONDS):
        """The next notification (or request from the server), in the order it was printed; None
        after `timeout` seconds. Raises ServerExited at the end of the output."""
        if self.stash:
            return self.stash.popleft()
        return self.take(timeout)

    # --- Writing ---------------------------------------------------------------------------

    def send(self, message):
        self.record("out", message)
        with self.write_lock:
            try:
                self.process.stdin.write(json.dumps(message) + "\n")
                self.process.stdin.flush()
            except (OSError, ValueError) as error:
                raise ServerExited(self.process.poll()) from error

    def notify(self, method, params=None):
        self.send({"method": method, **({"params": params} if params is not None else {})})

    def request(self, method, params, timeout=None, poll=None):
        """Send a request and return its result (a dict). `timeout` (seconds, None = no limit)
        raises TimeoutError; `poll()` is called every POLL_SECONDS while waiting, so the caller
        can stop the wait by raising; an error answer raises RpcError; a server that ends raises
        ServerExited."""
        self.number += 1
        number = self.number
        self.send({"id": number, "method": method, "params": params})
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if poll is not None:
                poll()
            message = self.take(POLL_SECONDS)
            if message is None:
                if deadline is not None and time.monotonic() >= deadline:
                    raise TimeoutError(f"No answer to {method} within {timeout:g} s")
            elif message.get("id") == number and "method" not in message:
                if "error" in message:
                    raise RpcError(method, message["error"])
                return message.get("result") or {}
            else:
                self.stash.append(message)

    # --- The process -----------------------------------------------------------------------

    def alive(self):
        return self.process.poll() is None

    def exit_code(self):
        """The exit code; the output closes just before a server exits, so wait a moment."""
        try:
            return self.process.wait(timeout=1)
        except subprocess.TimeoutExpired:
            return self.process.poll()

    def close(self):
        """Kill the server and everything it started, wait for it, close the files."""
        limits.kill_tree(self.process)
        try:
            self.process.wait(timeout=REAP_SECONDS)
        except subprocess.TimeoutExpired:
            pass  # Killed but stuck exiting (macOS can hold a process so); do not hang.
        with self.write_lock:
            try:
                self.process.stdin.close()
            except (OSError, ValueError):
                pass
        self.reader.join(timeout=2)
        self.close_files()

    def close_files(self):
        for stream in (self.errors, self.log):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def record(self, direction, message):
        if self.log is None:
            return
        message = without_account(message)
        text = json.dumps(message)
        if len(text) > LOG_LIMIT:
            message = {"cut_after": LOG_LIMIT, "length": len(text), "start": text[:LOG_LIMIT]}
        line = json.dumps({"t": round(time.time(), 3), "dir": direction, "msg": message})
        with self.log_lock:
            try:
                self.log.write(line + "\n")
                self.log.flush()
            except (OSError, ValueError):
                pass  # a closed or full log must not stop the session


def usage_windows(rate_limits):
    """The usage windows of a `rateLimits` object (percent used, length, reset time), without the
    account's plan and credit balance."""
    if not isinstance(rate_limits, dict):
        return {}
    return {key: rate_limits[key] for key in WINDOW_KEYS if key in rate_limits}


def without_account(message):
    """The message as the log keeps it: a rate-limit notice loses the account's plan and credits."""
    params = message.get("params")
    if message.get("method") == "account/rateLimits/updated" and isinstance(params, dict):
        windows = usage_windows(params.get("rateLimits"))
        return {**message, "params": {**params, "rateLimits": windows}}
    return message


def parse(line):
    """A line as a message (a dict); anything else is kept as {"unparsed": <start of the line>}."""
    try:
        message = json.loads(line)
    except ValueError:
        message = None
    return message if isinstance(message, dict) else {"unparsed": line[:500]}
