"""Passive accounting for real Codex CLI subprocesses.

The caller owns process launch, raw transport logging, retries and policy. Call
register_request before forwarding every app-server request, register_resume
before launching ``exec resume`` and register_fork before launching ``exec
fork``. feed only accepts messages read from the real
CLI. Call poll every second or so while an exec process runs (exec reports usage
only when its turn ends). Call stopping before the caller stops the process for
the run's pause. The directory and Codex home must be evaluator-owned;
candidate-written usage files are never read. This module never starts a process
or a model turn.
"""

import json
import threading
import time
from datetime import UTC, datetime
from functools import wraps
from pathlib import Path

import goal
import runtime


KEYS = runtime.SUB_AGENT_KEYS
# App-server requests that ask the model for work; every exec process does.
MODEL_WORK = ("turn/start", "turn/steer", "thread/compact/start")
# The rollout lines poll reads (any other line is skipped unparsed): a request of the thread, the
# counter Codex saves after each response (token_count), a sub-agent the thread started.
LIVE_MARKS = (b'"token_usage_record"', b'"token_count"', b'"SubAgentActivity"')


def zero():
    return dict.fromkeys(KEYS, 0)


def counted(value):
    """A rollout counter's inclusive counts (turn.completed's keys), or None when it is none."""
    if not isinstance(value, dict):
        return None
    found = {key: value.get(key, 0) for key in KEYS}
    if any(isinstance(number, bool) or not isinstance(number, int) or number < 0
           for number in found.values()):
        return None
    return found


def words(error):
    """An error's own text, at most 300 characters."""
    if isinstance(error, dict):
        error = error.get("message") or error
    return (error if isinstance(error, str) else json.dumps(error))[:300]


def refused(error):
    """The account refused the request (usage limit, signed out): nothing was generated, and
    the run pauses for it (cli_episode.account_failure reads the same words)."""
    text = error if isinstance(error, str) else json.dumps(error)
    if isinstance(error, dict):  # the code as goal.classify reads it (camel or snake case)
        name, _ = goal.error_info(error.get("codexErrorInfo") or error.get("codex_error_info"))
        if name in ("usageLimitExceeded", "usage_limit_exceeded", "unauthorized"):
            return True
    return bool(runtime.limit_words(text) or runtime.SIGNED_OUT.search(text))


def turn_error(error):
    """A failed turn's error as goal.classify (the legacy rule) reads it: the rollout names
    codex_error_info in snake case ("context_window_exceeded"), the app-server in camel case."""
    if not isinstance(error, dict):
        return {"message": error if isinstance(error, str) else None}
    def camel(name):
        head, *rest = name.split("_")
        return head + "".join(part[:1].upper() + part[1:] for part in rest)
    info = error.get("codexErrorInfo", error.get("codex_error_info"))
    if isinstance(info, str):
        info = camel(info)
    elif isinstance(info, dict) and info:
        name, detail = next(iter(info.items()))
        info = {camel(name): {camel(key): value for key, value in detail.items()}
                if isinstance(detail, dict) else detail}
    return {"message": error.get("message"), "codexErrorInfo": info}


def inclusive(raw, model=None, partial=False):
    return {"backend": "codex", "model": (model or {}).get("model"),
            "input": raw["input_tokens"], "cached": raw["cached_input_tokens"],
            "cache_write": raw["cache_write_input_tokens"], "output": raw["output_tokens"],
            "reasoning": raw["reasoning_output_tokens"], "partial": partial,
            "reported_cost_usd": None}


def camel(raw):
    return {key: raw[name] for key, name in goal.USAGE_KEYS}


def synchronized(method):
    @wraps(method)
    def guarded(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return guarded


class Observer:
    """Observe one actual CLI process, including all its roots and descendants.

    on_usage receives cumulative inclusive runtime.usage_of-shaped counts as
    they grow (app-server reports them; poll reads an exec process's rollouts).
    finish returns the same shape, with ``partial`` if coverage is uncertain.
    observer.json explains that flag. Each thread gets its own profile source;
    response identities, rather than overlapping wall-clock windows, assign a
    resumed thread's requests to its actual CLI invocation. A process stopped
    for the run's pause keeps ``partial`` false when only the stop cut it short
    (observer.json "stopped_by_pause", "stop_effects"): a request in flight at
    the stop may be unrecorded. Codex's own retries are notes ("retries"). So
    is a turn that Codex gave up on for a transient provider error (the legacy
    rule, goal.classify), once its failure is all that is uncertain
    ("provider_failures", "provider_effects"): its failed request may be
    unrecorded. A sub-agent that reports another model, effort or provider is
    an error at once (``mismatch``: the caller stops the process).
    """

    def __init__(self, directory, model, home, started, on_usage=None, transport=None):
        self.directory = Path(directory)
        self.directory.mkdir(parents=True, exist_ok=True)
        # Provider authentication may be supplied explicitly in model.env, or as an api_key. It
        # is irrelevant to accounting and must never enter per-thread request logs.
        self.model = runtime.recorded_model({key: value for key, value in model.items()
                                             if key != "env"})
        self.home, self.started = Path(home), float(started)
        self.on_usage = on_usage
        self._lock = threading.RLock()
        self.threads, self.pending, self.errors = {}, {}, []
        self.retries = []  # Codex tried a request again by itself: notes, not errors
        self.refusals = []  # the account refused (usage limit, signed out): the pause's cause
        self.stopped = None  # the run's pause that stopped this process (stopping)
        self.uncertain = []  # (text, at, key) that a pause stop or a provider failure explains (_cut)
        self.effects = []  # what that stop cut short: explained, not errors
        self.failed = {}  # (thread, turn): how Codex said the turn failed (_failure)
        self.provider = []  # turns Codex gave up on for a transient provider error (_settle)
        self.explained = []  # what those failures explain: not errors
        self.mismatch = None  # a sub-agent reported another model, effort or provider (_fixed)
        self.work = False  # a MODEL_WORK request was sent
        self.interrupts = set()  # turns the harness asked to interrupt: never a stop effect
        self.transport = transport  # exec or app-server, when the caller knows it at launch
        self.forking = None  # `exec fork`: its source's counter, for the thread it starts (register_fork)
        self.completed_at = None  # when a turn of this process last completed (_completed)
        self.current = None
        self.answer = None
        self.finished = False
        self._last_published = None
        self._stream = (self.directory / "stdout.jsonl").open("w", encoding="utf-8")

    def _error(self, text):
        if text not in self.errors:
            self.errors.append(text)

    def _completed(self, at):
        """A turn of this process (any thread's) completed at `at` (seconds): observer.json's
        "last_completed_at", which tells a provider failure the harness went on from from one that
        ended its run (CliEpisode.provider_ended)."""
        if at is not None and (self.completed_at is None or at > self.completed_at):
            self.completed_at = at

    def _cut(self, text, at=None, key=None):
        """An uncertainty that a pause stop explains if it arose once the pause began (`at`: a
        rollout timestamp, or when it was seen; None: the end of the process shows it), or a
        transient provider failure of `key` (_provider). finish decides: an effect, or an error."""
        self.uncertain.append((text, at, key))

    def _failure(self, thread, turn, error, at, ended=False):
        """Codex says `turn` of `thread` failed (`ended`: the turn is over) with `error`; the legacy
        rule (goal.classify) says whether trying again can fix it. Returns the turn's key."""
        if not thread or not turn:
            return None
        kind, name, text = goal.classify(turn_error(error))
        found = self.failed.setdefault((thread, turn), {"kinds": set(), "ended": None,
                                                        "message": words(text), "codes": set()})
        found["kinds"].add(kind)
        if isinstance(name, str) and name:
            found["codes"].add(name)
        if ended and found["ended"] is None:
            found["ended"] = at
        return thread, turn

    def _provider(self, key):
        """A turn that Codex gave up on for a transient provider error explains `key`'s
        uncertainty: (thread, turn) that turn's, (thread, None) the thread's, (None, None) the
        process's (its zero usage; exec's exit code 1)."""
        if key is None:
            return False
        thread, turn = key
        return any(found["ended"] is not None and found["kinds"] == {"transient"}
                   for (t, u), found in self.failed.items()
                   if thread in (None, t) and turn in (None, u))

    def _fixed(self, thread, about):
        """A sub-agent's thread or spawn call that names its model, effort or provider (null:
        unknown, never a mismatch) must name the fixed ones; the rollout check stays final."""
        for key, name in (("model", "model"), ("reasoningEffort", "effort"),
                          ("modelProvider", "model_provider")):
            value, expected = about.get(key), self.model.get(name)
            if value is not None and expected is not None and value != expected:
                text = f"{thread}: sub-agent reported {key} {value!r}, not the fixed {expected!r}"
                self._error(text)
                self.mismatch = self.mismatch or text

    def _refused(self, where, error):
        text = f"{where}: the account refused the request ({words(error)})"
        if text not in self.refusals:
            self.refusals.append(text)

    def _retry(self, where, error):
        # Codex reconnects and sends again by itself: a note; the rollout still decides coverage.
        self.retries.append(f"{where}: {words(error)}")

    def _thread(self, thread, *, new=False, parent=None, fork=False):
        if not isinstance(thread, str) or not runtime.PLAIN_THREAD.fullmatch(thread):
            self._error("CLI did not identify a valid thread")
            return None
        if thread not in self.threads:
            meter = goal.Meter()
            if new and not fork:
                meter.earlier = zero()
            self.threads[thread] = {
                "id": thread, "meter": meter, "new": new, "resume": False, "fork": fork,
                "forked": False,  # started by `exec fork` (register_fork)
                "before": set(), "turns": set(), "active": set(), "ended": set(),
                "parent": parent, "answer": None, "response_ids": [],
                "usage": zero(), "snapshot_seen": False, "path": None,
                "rollout_turns": set(),  # turns its rollout shows during this process
                # poll: where its rollout was read up to, and whether a request of its own was
                # saved during this process (its counters from then on are its own)
                "tail": {"path": None, "file": None, "offset": 0}, "own": False,
            }
        state = self.threads[thread]
        if parent:
            state["parent"] = parent
        if fork:
            state["fork"] = True
        if new:
            state["new"] = True
            if state["meter"].earlier is None and state["meter"].seen is None and not state["fork"]:
                state["meter"].earlier = zero()
        return state

    def _emit(self, kind, **fields):
        self._stream.write(json.dumps({"type": kind, **fields}, ensure_ascii=False) + "\n")
        self._stream.flush()

    def _raw(self, value, label):
        if not isinstance(value, dict):
            self._error(f"{label}: missing token usage")
            return zero()
        raw = {}
        for key in KEYS:
            number = value.get(key, 0)
            if isinstance(number, bool) or not isinstance(number, int) or number < 0:
                self._error(f"{label}: invalid {key}")
                number = 0
            raw[key] = number
        if (raw["cached_input_tokens"] + raw["cache_write_input_tokens"] > raw["input_tokens"]
                or raw["reasoning_output_tokens"] > raw["output_tokens"]):
            self._error(f"{label}: inconsistent inclusive token categories")
        return raw

    def _rows(self, thread):
        found = runtime.session_file(self.home, thread)
        if not found:
            return None, []
        path, _ = found
        rows = []
        try:
            with path.open(encoding="utf-8") as stream:
                for line in stream:
                    try:
                        row = json.loads(line)
                    except ValueError:
                        self._error(f"{thread}: malformed rollout record")
                        continue
                    if isinstance(row, dict):
                        rows.append(row)
        except OSError:
            self._error(f"{thread}: rollout could not be read")
            return None, []
        return path, rows

    @property
    def thread_ids(self):
        """A snapshot for the evaluator's thread-ownership checks."""
        with self._lock:
            return frozenset(self.threads)

    def _counter(self, thread_id):
        """What a thread's session file holds before this process uses it: (its path, its
        requests' response ids, the lifetime counter Codex goes on from or None when it cannot be
        known, the last counter Codex saved)."""
        path, rows = self._rows(thread_id)
        records = [row["payload"].get("response_id") for row in rows
                   if row.get("type") == "token_usage_record"
                   and isinstance(row.get("payload"), dict)
                   and row["payload"].get("thread_id") == thread_id]
        found = runtime.session_spending(path, thread_id, 0, counted=True) if path else None
        baseline = (found.recovered_total or found.total) if found else None
        if baseline is None and found is not None and not records:
            # Codex saves its first counter with the thread's first response: a session file
            # with neither (a pause before that response) has a certain zero.
            baseline = zero()
        reported = dict(found.total or baseline) if baseline is not None else None
        return path, records, baseline, reported

    @synchronized
    def register_resume(self, thread_id):
        """Capture the existing lifetime counter BEFORE the CLI resumes this thread."""
        state = self._thread(thread_id)
        if state is None or state["resume"]:
            return
        if state["turns"] or state["snapshot_seen"]:
            # Reopening a thread already used by this same process must not reset its meter.
            if state["meter"].earlier is None:
                self._error(f"{thread_id}: resume baseline registered after model activity")
            return
        state["resume"] = True
        path, records, baseline, reported = self._counter(thread_id)
        if path is not None:  # poll reads only what this process adds to the thread's history
            try:
                info = path.stat()
            except OSError:
                pass
            else:
                state["tail"] = {"path": path, "file": (info.st_dev, info.st_ino),
                                 "offset": info.st_size}
        state["before"] = set(records)
        if None in state["before"] or "" in state["before"]:
            self._error(f"{thread_id}: existing requests lack response identities")
        if baseline is None:
            # Request records alone do not establish the CLI's current counter after resets.
            self._error(f"{thread_id}: no persisted resume counter baseline")
        else:
            state["meter"].earlier = dict(baseline)
            state["meter"].earlier_reported = reported

    @synchronized
    def register_fork(self, thread_id):
        """Capture the lifetime counter of the thread `thread_id` BEFORE the CLI forks it (`exec
        fork <id>`): Codex starts the new thread's running total at its source's (Codex 0.160.0:
        a fork of a thread that had spent 1000 input tokens reports 3000 for its own first request
        of 2000, in turn.completed and in its rollout's counter). The next new thread this process
        starts is the fork; its meter counts only the growth from that counter, as a resumed
        thread's does, and its source's requests are never its own."""
        if not isinstance(thread_id, str) or not runtime.PLAIN_THREAD.fullmatch(thread_id):
            self._error("CLI did not identify a valid thread to fork")
            return
        _, records, baseline, reported = self._counter(thread_id)
        if None in records or "" in records:
            self._error(f"{thread_id}: existing requests lack response identities")
        if baseline is None:
            self._error(f"{thread_id}: no persisted fork counter baseline")
        self.forking = {"source": thread_id, "before": set(records) - {None, ""},
                        "earlier": baseline, "reported": reported}

    def _forked(self, state):
        """A thread exec started for `exec fork`: its source's counter is where it starts."""
        fork, self.forking = self.forking, None
        state["fork"] = state["forked"] = True
        state["before"] |= fork["before"]
        if fork["earlier"] is not None:
            state["meter"].earlier = dict(fork["earlier"])
            state["meter"].earlier_reported = dict(fork["reported"])

    @synchronized
    def register_request(self, message):
        """Observe an outgoing app-server request before it can cause model work."""
        if not isinstance(message, dict):
            self._error("Malformed outgoing app-server message")
            return
        method, params = message.get("method"), message.get("params") or {}
        if not isinstance(params, dict):
            self._error("Malformed outgoing app-server parameters")
            return
        if method == "thread/resume":
            self.register_resume(params.get("threadId"))
        if method in MODEL_WORK:
            self.work = True
        if method == "turn/interrupt":
            self.interrupts.add(params.get("turnId"))
        if "id" in message and isinstance(method, str):
            self.pending[str(message["id"])] = (method, params)

    @synchronized
    def stopping(self, pause):
        """The caller stops this process for the run's pause ({kind, detail, at}), or found it
        ended while the run pauses. What the stop cuts short (the exit code, a turn in flight,
        a failure from the moment the pause began on) is then a stop effect (_settle)."""
        if self.stopped is None and isinstance(pause, dict):
            self.stopped = {**{key: pause.get(key) for key in ("kind", "detail", "at")},
                            "stopped_at": time.time()}

    @synchronized
    def poll(self):
        """Meter a running exec process from its threads' rollouts: exec reports usage only when
        its turn ends, but Codex saves a counter after each model response (a token_count: the
        thread's running total and that response's counts). Each new one meets the thread's meter
        as app-server's thread/tokenUsage/updated does, so the run's token limit can stop the
        process mid-turn. Only what this process added counts: lines from its start on, from the
        thread's first request of its own (a fork's file begins with copies of its parent's
        counters), and only a counter that grows; turn.completed and finish's request records
        stay the measurement. Lines are read by byte offset (a line still being written waits);
        a rollout that appears late is found, one replaced or cut short is read from its start
        again. A file it cannot read waits for the next poll."""
        if self.finished or self.transport != "exec":
            return
        changed = False
        for state in list(self.threads.values()):  # a sub-agent found now is read next time
            for row in self._tail(state):
                changed = self._live(state, row) or changed
        if changed:
            self._publish()

    def _tail(self, state):
        """The rows of a thread's rollout written whole since the last poll (LIVE_MARKS only)."""
        tail = state["tail"]
        try:
            info = tail["path"].stat() if tail["path"] else None
        except OSError:
            info = None
        if info is None or (info.st_dev, info.st_ino) != tail["file"] or info.st_size < tail["offset"]:
            found = runtime.session_file(self.home, state["id"])  # not yet there, moved or replaced
            try:
                info = found[0].stat() if found else None
            except OSError:
                info = None
            if info is None:
                return []
            if (info.st_dev, info.st_ino) != tail["file"] or info.st_size < tail["offset"]:
                tail["offset"] = 0  # another file, or this one rewritten: _live skips what counted
            tail["path"], tail["file"] = found[0], (info.st_dev, info.st_ino)
        if info.st_size <= tail["offset"]:
            return []
        try:
            with tail["path"].open("rb") as stream:
                stream.seek(tail["offset"])
                data = stream.read(info.st_size - tail["offset"])
        except OSError:
            return []
        data = data[:data.rfind(b"\n") + 1]  # a partial last line is read whole next time
        tail["offset"] += len(data)
        rows = []
        for line in data.split(b"\n"):
            if not any(mark in line for mark in LIVE_MARKS):
                continue
            try:
                row = json.loads(line)
            except (ValueError, RecursionError):
                continue  # finish reads the whole file and says so
            if isinstance(row, dict):
                rows.append(row)
        return rows

    def _live(self, state, row):
        """One rollout row for the thread's live meter (poll): True when the thread spent more."""
        at = runtime.moment(row.get("timestamp"))
        payload = row.get("payload")
        if at is None or at < self.started or not isinstance(payload, dict):
            return False  # the thread's history: an earlier process's
        item = payload.get("item")
        if isinstance(item, dict) and item.get("type") == "SubAgentActivity":
            child = item.get("agent_thread_id")
            if isinstance(child, str) and child and child not in self.threads:
                self._thread(child, parent=state["id"])  # as _recover finds it, now
            return False
        if row.get("type") == "token_usage_record":
            response = payload.get("response_id")
            if (payload.get("thread_id") == state["id"] and isinstance(response, str)
                    and response not in state["before"]):
                state["own"] = True
            return False
        info = payload.get("info")
        if payload.get("type") != "token_count" or not state["own"] or not isinstance(info, dict):
            return False
        total, last = counted(info.get("total_token_usage")), counted(info.get("last_token_usage"))
        seen = state["meter"].seen
        if total is None or last is None or (
                seen is not None and any(total[key] < seen[key] for key in KEYS)):
            return False  # no counter, or one counted before (a file read again from its start)
        state["snapshot_seen"] = True
        return state["meter"].update(camel(total), camel(last), True)

    @synchronized
    def feed(self, message, transport="exec"):
        if self.finished:
            raise RuntimeError("Cannot feed a finished CLI observer")
        if not isinstance(message, dict):
            self._error("Malformed CLI output message")
            return
        if transport not in ("exec", "app-server"):
            raise ValueError("transport must be exec or app-server")
        if self.transport is not None and self.transport != transport:
            self._error("One CLI process changed its event transport")
        self.transport = transport
        if transport == "exec":
            self._exec(message)
        else:
            self._rpc(message)

    def _exec(self, message):
        kind = message.get("type")
        if kind == "thread.started":
            thread = message.get("thread_id")
            new = thread not in self.threads
            fork = new and self.forking is not None and thread != self.forking["source"]
            state = self._thread(thread, new=new, fork=fork)
            if state:
                self.current = thread
                if fork:
                    self._forked(state)
        else:
            state = self.threads.get(message.get("thread_id") or self.current)
        # Keep the actual exec dialect, never a candidate-supplied output file.
        self._emit(kind or "unknown", **{k: v for k, v in message.items() if k != "type"})
        turn = message.get("turn_id") or "exec"
        if kind in ("error", "turn.failed"):
            error = message.get("error") or message.get("message")
            if kind == "error" and words(error).startswith("Reconnecting"):
                self._retry("exec", error)  # exec's notice of Codex's own retry
            elif refused(error):
                self._refused("exec", error)
            else:
                key = self._failure(state and state["id"], turn, error, time.time(),
                                    ended=kind == "turn.failed")
                self._cut(f"CLI reported {kind}", time.time(), key)
        if state is None:
            if kind in ("turn.started", "turn.completed", "item.completed"):
                self._error("CLI activity has no identified thread")
            return
        if kind == "turn.failed":
            state["active"].discard(turn)  # over; why it failed decides (above)
        if kind == "turn.started":
            state["turns"].add(turn)
            state["active"].add(turn)
        elif kind == "turn.completed":
            raw = self._raw(message.get("usage"), "exec completion")
            if (state["resume"] or state["forked"]) and state["meter"].earlier is None:
                # exec reports a lifetime total, not its last request. Without the saved
                # counter, count current response records at finish rather than charge history.
                self._error(f"{state['id']}: exec total has no known "
                            f"{'resume' if state['resume'] else 'fork'} baseline")
            else:
                state["meter"].update(camel(raw), camel(raw), True)
            state["snapshot_seen"] = True
            state["active"].discard(turn)
            state["ended"].add(turn)
            self._completed(time.time())
            self._publish()
        elif kind == "item.completed":
            self._item(state, message.get("item") or {})

    def _rpc(self, message):
        if "id" in message and "method" not in message:
            request = self.pending.pop(str(message["id"]), None)
            if "error" in message:
                if refused(message["error"]):
                    self._refused("RPC", message["error"])
                else:
                    # Even a transport failure during turn/start can have accepted paid work.
                    self._error("App-server returned an RPC error")
            if request:
                method, params = request
                result = message.get("result") or {}
                if method in ("thread/start", "thread/resume", "thread/fork") and isinstance(result, dict):
                    about = result.get("thread") or {}
                    thread = about.get("id") if isinstance(about, dict) else None
                    # A fork's first usage report replays its parent's lifetime total on the
                    # parent's turn: a starting point, not spending (ran_here below).
                    state = self._thread(thread, new=method != "thread/resume",
                                         fork=method == "thread/fork")
                    if state:
                        self.current = thread
                        self._emit("thread.started", thread_id=thread)
                elif method == "turn/start" and isinstance(result, dict):
                    turn = result.get("turn") or {}
                    state = self._thread(params.get("threadId"))
                    if state and isinstance(turn, dict) and turn.get("id"):
                        state["turns"].add(turn["id"])
                        if turn["id"] not in state["ended"]:
                            state["active"].add(turn["id"])
            return
        method, params = message.get("method"), message.get("params") or {}
        if not isinstance(params, dict):
            self._error("Malformed app-server notification parameters")
            return
        if method == "thread/started":
            about = params.get("thread") or {}
            thread = about.get("id") if isinstance(about, dict) else None
            # A sub-agent: Codex names its parent, or it is no root this process opened.
            child = isinstance(about, dict) and (about.get("parentThreadId") or (
                thread not in self.threads or self.threads[thread]["parent"]))
            if self._thread(thread, new=thread not in self.threads) and child:
                self._fixed(thread, about)
            return
        if method == "error":
            where = params.get("threadId") or "app-server"
            if params.get("willRetry") is True:
                self._retry(where, params.get("error"))
            elif refused(params.get("error")):
                self._refused(where, params.get("error"))
            else:
                key = self._failure(params.get("threadId"), params.get("turnId"),
                                    params.get("error"), time.time())
                self._cut("App-server reported an error; unacknowledged usage may be missing",
                          time.time(), key)
        thread = params.get("threadId")
        if not thread:
            return
        state = self._thread(thread)
        if state is None:
            return
        turn = params.get("turnId") or (params.get("turn") or {}).get("id")
        if method == "turn/started":
            if turn:
                state["turns"].add(turn)
                state["active"].add(turn)
            self._emit("turn.started", thread_id=thread, turn_id=turn)
        elif method == "thread/tokenUsage/updated":
            usage = params.get("tokenUsage") or {}
            total, last = usage.get("total"), usage.get("last")
            if not isinstance(total, dict) or not isinstance(last, dict):
                self._error(f"{thread}: incomplete token-usage snapshot")
                return
            raw_total = self._raw({name: total.get(key, 0) for key, name in goal.USAGE_KEYS},
                                  "app-server total")
            raw_last = self._raw({name: last.get(key, 0) for key, name in goal.USAGE_KEYS},
                                 "app-server last")
            state["meter"].update(camel(raw_total), camel(raw_last),
                                  (state["new"] and not state["fork"]) or turn in state["turns"])
            state["snapshot_seen"] = True
            self._publish()
        elif method == "turn/completed":
            about = params.get("turn") or {}
            state["active"].discard(turn)
            if about.get("status") == "completed":
                state["ended"].add(turn)
                self._completed(time.time())
            elif about.get("status") == "failed" and refused(about.get("error")):
                self._refused(thread, about.get("error"))
            elif turn in self.interrupts:
                self._error(f"{thread}: the harness interrupted a turn")
            else:
                key = (self._failure(thread, turn, about.get("error"), time.time(), ended=True)
                       if about.get("status") == "failed" else None)
                self._cut(f"{thread}: turn did not complete successfully", time.time(), key)
            for item in about.get("items") or []:
                self._item(state, item)
            self._emit("turn.completed" if about.get("status") == "completed" else "turn.failed",
                       thread_id=thread, turn_id=turn, usage=state["meter"].take())
        elif method in ("item/started", "item/completed"):
            item = params.get("item") or {}
            self._item(state, item)
            if method == "item/completed":
                self._emit("item.completed", thread_id=thread, item=item)

    def _item(self, state, item):
        if not isinstance(item, dict):
            return
        if item.get("type") in ("subAgentActivity", "SubAgentActivity"):
            thread = item.get("agentThreadId") or item.get("agent_thread_id")
            self._thread(thread, new=item.get("kind") == "started", parent=state["id"])
        if item.get("type") == "collabAgentToolCall":  # what a spawn asked for its sub-agent
            self._fixed(state["id"], item)
        if item.get("type") in ("agentMessage", "agent_message") and isinstance(item.get("text"), str):
            state["answer"] = item["text"]
            if not state["parent"]:
                self.answer = item["text"]

    def _publish(self, final=False):
        # At the end only errors leave usage uncertain (finish settles the rest); a process
        # that asked for no model work and opened no thread has a certain zero.
        partial = bool(self.errors) or (not final and not self.threads)
        records, total = [], zero()
        for state in self.threads.values():
            raw = state["usage"] if final else state["meter"].spent
            record = dict(raw)
            if state["parent"]:
                record["sub_agent"] = {"thread_id": state["id"],
                                       "parent_thread_id": state["parent"]}
            if partial:
                record["partial"] = True
            records.append(record)
            for key in KEYS:
                total[key] += raw[key]
        if not records:
            records = [{**zero(), **({"partial": True} if partial else {})}]
        runtime.write_json(self.directory / "usage.json", records)
        usage = inclusive(total, self.model, partial)
        if self.on_usage is not None and usage != self._last_published:
            self.on_usage(dict(usage))
        self._last_published = usage
        return usage

    def _discover(self):
        # Descendants can finish without sending their usage notification to the root CLI.
        files = runtime.recent_sessions(self.home, self.started, time.time())
        changed = True
        while changed:
            changed = False
            for thread, (_, meta) in files.items():
                parent = runtime.spawned_by(meta)
                if parent in self.threads and thread not in self.threads:
                    self._thread(thread, parent=parent)
                    changed = True

    def _recover(self, state):
        thread = state["id"]
        path, rows = self._rows(thread)
        state["path"] = path
        if path is None:
            if not (state["turns"] or state["rollout_turns"] or state["snapshot_seen"]
                    or state["response_ids"] or self.transport == "exec"):
                # Codex writes a thread's session file before its first model request (a new
                # thread's at its first goal/set): a thread without one and with no activity of
                # its own (no turn, report or response, whatever its process's other threads
                # did) spent nothing, a certain zero.
                state["usage"] = zero()
                return
            self._error(f"{thread}: no request-level rollout coverage")
            state["usage"] = dict(state["meter"].spent)
            return
        compact = {row["payload"].get("compaction_response_id") for row in rows
                   if row.get("type") == "compacted" and isinstance(row.get("payload"), dict)}
        seen, selected, total, compacted = {}, [], zero(), zero()
        rollout_active, rollout_ended, rollout_failed = set(), set(), set()
        for row in rows:
            payload = row.get("payload") or {}
            if not isinstance(payload, dict):
                continue
            if row.get("type") == "turn_context":
                at = runtime.moment(row.get("timestamp"))
                if at is not None and at >= self.started:
                    if payload.get("model") and payload["model"] != self.model.get("model"):
                        self._error(f"{thread}: observed model differs from fixed model")
                    if payload.get("effort") and payload["effort"] != self.model.get("effort"):
                        self._error(f"{thread}: observed effort differs from fixed effort")
            item = payload.get("item")
            item_at = runtime.moment(row.get("timestamp"))
            recent = item_at is not None and item_at >= self.started
            if row.get("type") == "event_msg" and recent:
                event, turn = payload.get("type"), payload.get("turn_id")
                if event in ("task_started", "task_complete", "turn_aborted"):
                    state["rollout_turns"].add(turn)
                if event == "task_started":
                    rollout_active.add(turn)
                elif event in ("task_complete", "turn_aborted"):
                    rollout_active.discard(turn)
                    failed = event == "task_complete" and payload.get("error")
                    if failed:
                        rollout_failed.add(turn)  # over, not unfinished: why decides (below)
                    if event == "task_complete" and not failed:
                        rollout_ended.add(turn)
                        self._completed(item_at)
                    elif failed and refused(payload.get("error")):
                        self._refused(thread, payload.get("error"))
                    elif turn in self.interrupts:
                        self._error(f"{thread}: the harness interrupted a turn")
                    else:
                        key = (self._failure(thread, turn, payload.get("error"), item_at,
                                             ended=True) if failed else None)
                        self._cut(f"{thread}: rollout reports a failed or interrupted turn",
                                  item_at, key)
            if (isinstance(item, dict) and item.get("type") == "SubAgentActivity"
                    and recent):
                child = item.get("agent_thread_id")
                if child and child not in self.threads:
                    self._thread(child, parent=thread)
            if row.get("type") != "token_usage_record" or payload.get("thread_id") != thread:
                continue
            response = payload.get("response_id")
            raw = self._raw(payload.get("usage"), f"{thread} request")
            if not isinstance(response, str) or not response:
                self._error(f"{thread}: request has no response identity")
                continue
            if response in seen:
                if seen[response] != raw:
                    self._error(f"{thread}: conflicting replay of response {response}")
                continue
            seen[response] = raw
            if response in state["before"]:
                continue
            at = runtime.moment(row.get("timestamp"))
            mine = state["new"] or state["resume"] or (at is not None and at >= self.started)
            if not mine:
                if at is None:
                    self._error(f"{thread}: request ownership cannot be established")
                continue
            selected.append(response)
            if response not in compact:
                for key in KEYS:
                    total[key] += raw[key]
            else:
                for key in KEYS:
                    compacted[key] += raw[key]
        state["response_ids"] = selected
        reported = {key: total[key] + compacted[key] for key in KEYS}
        if (any(state["meter"].spent[key] > total[key] for key in KEYS) and any(compacted.values())
                and all(state["meter"].spent[key] == reported[key] for key in KEYS)):
            # Codex of a provider of its own (an API route) compacts with an ordinary request and
            # counts it in the thread's running total, which the login's Codex leaves out: the
            # persisted requests, its compaction requests included, cover that total exactly
            # (2026-10-16: every compacting run of the fresh top-eight run was otherwise uncertain).
            total = reported
        elif (any(state["meter"].spent[key] > total[key] for key in KEYS) and any(compacted.values())
              and all(total[key] <= state["meter"].spent[key] <= reported[key] for key in KEYS)):
            # Between the requests without and with the compaction ones: the API route's Codex
            # counts them all, and a stop can lose the last request's live report. Its persisted
            # requests are the count; only a pause's stop explains the gap (_settle: a stop
            # effect), anything else stays uncertain.
            self._cut(f"{thread}: live total between its requests without and with compaction",
                      None, (thread, None))
            total = reported
        elif any(state["meter"].spent[key] > total[key] for key in KEYS):
            self._error(f"{thread}: live usage exceeds persisted request coverage")
            # Never erase reported spending merely because a rollout is incomplete.
            total = {key: max(total[key], state["meter"].spent[key]) for key in KEYS}
        state["usage"] = total
        unfinished = state["active"] - rollout_ended - rollout_failed
        if unfinished == {"exec"} and rollout_ended:
            unfinished.clear()  # exec --json does not always name its turn
        if unfinished or rollout_active:
            self._cut(f"{thread}: unfinished turn may have unreported usage")
        if any(total.values()) and not state["ended"] and not rollout_ended:
            self._cut(f"{thread}: no completed turn observed for its paid requests",
                      key=(thread, None))

    def _settle(self):
        """What the run's pause explains (stop_effects) and what it does not (errors): an
        uncertainty from the moment the pause began on (its "at", to the second, or the stop
        if earlier), and the account's refusals, which caused the pause and generated nothing.
        Without a stop all of them are errors, but for what a turn that Codex gave up on for a
        transient provider error explains (provider_effects; _provider)."""
        since = None
        if self.stopped:
            began = runtime.moment(self.stopped.get("at"))
            since = min(self.stopped["stopped_at"], began if began is not None else float("inf"))
        for text, at, key in self.uncertain:
            if since is not None and (at is None or at >= since):
                if text not in self.effects:
                    self.effects.append(text)
            elif self._provider(key):
                if text not in self.explained:
                    self.explained.append(text)
            else:
                self._error(text)
        for text in self.refusals:
            if since is not None:
                self.effects.append(text)
            else:
                self._error(text)
        listed = sorted(key for key, found in self.failed.items()
                        if found["ended"] is not None and found["kinds"] == {"transient"})
        for thread, turn in listed:
            if turn == "exec" and any(t == thread and u != "exec" for t, u in listed):
                continue  # exec names no turn; its rollout names the same one
            found = self.failed[(thread, turn)]
            self.provider.append({
                "thread": thread, "turn": turn, "message": found["message"],
                "codes": sorted(found.get("codes") or ()),
                "at": datetime.fromtimestamp(found["ended"], UTC).isoformat(timespec="milliseconds")})

    @synchronized
    def finish(self, returncode=0):
        if self.finished:
            return dict(self._last_published)
        self._discover()
        processed = set()
        while len(processed) < len(self.threads):
            for thread, state in list(self.threads.items()):
                if thread not in processed:
                    self._recover(state)
                    processed.add(thread)
        if returncode != 0:
            # exec ends with 1 after a failed turn: a transient provider failure explains that.
            self._cut(f"CLI exited with code {returncode}; server usage may be unreported",
                      key=(None, None) if self.transport == "exec" and returncode == 1 else None)
        if any(method in ("turn/start", "thread/start", "thread/resume", "thread/fork")
               for method, _ in self.pending.values()):
            # Under a pause stop as uncertain as a turn in flight, which the rollout bounds.
            self._cut("CLI ended with an unanswered model-work request")
        # Model work: a MODEL_WORK request, any exec process, or a turn seen (Codex continues
        # an active goal by itself). Without any, a clean zero is certain.
        work = self.work or self.transport == "exec" or any(
            state["turns"] or state["rollout_turns"] for state in self.threads.values())
        if work and not any(any(state["usage"].values()) for state in self.threads.values()):
            self._cut("No observed paid model usage; cannot certify a zero-cost success",
                      key=(None, None))
        self._settle()
        usage = self._publish(final=True)
        ended = time.time()
        threads = []
        for thread, state in self.threads.items():
            folder = self.directory / "threads" / thread
            folder.mkdir(parents=True, exist_ok=True)
            request = {"backend": "codex", "model": self.model,
                       "transport": self.transport, "session": {"id": thread},
                       "observed_cli": True}
            runtime.write_json(folder / "request.json", request)
            raw = {**state["usage"], "partial": bool(self.errors)}
            runtime.write_json(folder / "usage.json", [raw])
            runtime.write_json(folder / "goal.json", {
                "thread_id": thread, "turns": [{"id": turn} for turn in sorted(state["turns"])],
                "ended": "failed" if self.errors else "stopped" if self.stopped else "complete"})
            runtime.write_json(folder / "process.json", {"exit_code": returncode,
                                                        "elapsed_seconds": ended - self.started})
            if state["answer"]:
                (folder / "response.txt").write_text(state["answer"], encoding="utf-8")
            runtime.keep_rollout(folder, thread, self.home)
            if self.errors:
                runtime.write_json(folder / "error.json", {"kind": "accounting_uncertain",
                                                           "errors": self.errors})
            threads.append({"id": thread, "folder": f"threads/{thread}",
                            "parent": state["parent"], "response_ids": state["response_ids"],
                            "started": self.started, "ended": ended})
        stopped = ({"stopped_by_pause": self.stopped, "stop_effects": self.effects}
                   if self.stopped else {})
        def stamp(at):
            return None if at is None else datetime.fromtimestamp(at, UTC).isoformat(
                timespec="milliseconds")
        runtime.write_json(self.directory / "observer.json", {
            "version": 1, "transport": self.transport, "threads": threads,
            "partial": bool(self.errors), "errors": self.errors, **stopped,
            "retries": self.retries, "provider_failures": self.provider,
            "provider_effects": self.explained, "model_work": bool(work),
            # when a turn last completed, and when the process had ended (CliEpisode.provider_ended)
            "last_completed_at": stamp(self.completed_at), "ended_at": stamp(ended),
            "measurement_basis": "observed CLI events and evaluator-owned Codex rollouts"})
        if self.retries:  # as a goal session keeps them: a quiet finding, not a warning
            runtime.write_json(self.directory / "warnings.json", {"retries": self.retries})
        if self.errors and not (self.directory / "error.json").exists():
            runtime.write_json(self.directory / "error.json", {"kind": "accounting_uncertain",
                                                               "errors": self.errors})
        if self.answer:
            (self.directory / "response.txt").write_text(self.answer, encoding="utf-8")
        self._stream.close()
        self.finished = True
        return usage
