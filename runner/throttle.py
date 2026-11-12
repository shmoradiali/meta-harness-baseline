"""runner.adaptive_parallel: how many items of a for_each step that runs a harness go at once.

The step's `parallel` is the ceiling. The step starts with `start` items at once, and every
`step_seconds` without a backend-busy failure (cli_episode.BACKEND_BUSY: HTTP 429, the model at
capacity or overloaded, a rate limit, the 403 Forbidden of Codex's WebSocket reconnect) it allows
`step` more, up to the ceiling. A backend-busy failure in any run halves what is allowed (from the
number of items then running, if fewer, and at least 1) and holds the step: no item starts, and no
stopped run starts again, until a probe succeeds. The probe is one tiny request of the runner's
own with the base model, through the same Codex executable, route and login the runs use
(codex_probe), counted in no run: the first `probe_seconds` after the failure, then again with a
wait that doubles up to PROBE_MAX_SECONDS. Once one succeeds, the step goes on from the halved
level and grows again. Items already running are never stopped, and a stopped run that will start
again goes before any new item. (The user's decision of 2026-10-25, after 50 runs started at once
met a burst of 429s and the account was rate-limited for about an hour.)

on_busy: step_back (the user's rule, 2026-10-28, after 64 runs starting at once met bursts of
WebSocket 403s on two accounts) does otherwise: a backend-busy failure takes back what the last
growth added (what is allowed goes back to the level before it; at `start`, before any growth, it
stays) and stops the growth for `hold_seconds`, counted again from every such failure meanwhile;
then the step grows as before. There is no probe and no hold on starts: runs and stopped runs go
on up to the level allowed, and items already running are never stopped. Every failure is a line
of the log with the runs then running, so that the backend's rule can be read from it.

brake_on: any (the user's trial of 2026-10-29, which grows past 64 runs at once) makes every
failed model request, not only a busy backend's, step back and hold the growth so: a stream that
breaks as the machine or run.py falls behind stops the growth too (event "failure").
min_available_gib (0: off) holds the growth while the machine's available memory (MemAvailable)
is below it (event "memory" when that starts and ends); nothing that runs is stopped.

Every change is a line of <records>/throttle.jsonl ({at, round, step, event, allowed, ceiling,
running, held, ...}) and a note on the console; <records>/throttle.json holds the state now, which
the web UI's Overview shows, while the step runs. steps.run_items makes a Throttle for such a step
and asks it before it starts an item (try_take); steps.run_harness tells it of a backend-busy
failure (busy), gives back the stopped try's slot and waits for one before the new try
(wait_for_slot). A pause (runtime.INTERRUPT) or a cancel ends every wait and stops a probe that
runs.
"""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from pathlib import Path

import cli_environment
import runtime
import workflow as workflow_file

# In the run's records: every change; the state now, while a step runs (the web UI reads it); and
# each probe's command, events and stderr (probe-NNN).
LOG = "throttle.jsonl"
STATE = "throttle.json"
PROBES = "throttle-probes"
PROBE_MAX_SECONDS = 600  # the probes' back-off ends at 10 minutes (the user's choice, 2026-10-25)
PROBE_TIMEOUT_SECONDS = 300  # a probe not ended by then failed (Codex retries a 429 itself first)
PROBE_PROMPT = "Reply with the single word OK."
PROBE_EFFORT = "low"
# The probe's base instructions (model_instructions_file), in place of Codex's coding-agent prompt:
# the request stays tiny.
PROBE_INSTRUCTIONS = "Answer the user's message in one word.\n"
WRITE_LOCK = threading.Lock()  # throttle.jsonl and throttle.json: one writer at a time


def settings_of(workflow):
    """runner.adaptive_parallel with its defaults (workflow.adaptive_parallel: a value run.py check
    warns of has its default), or None when it is off."""
    found = workflow_file.adaptive_parallel(workflow)
    return found if found.get("enabled") is True else None


def probe_model(step, workflow):
    """The base model a for_each step's items run a harness with: the first model of its first
    run_harness step, as run_harness passes it (with its name), when that is a Codex model; else
    None (the step keeps its fixed `parallel`)."""
    for inner in step.get("do") or []:
        if isinstance(inner, dict) and inner.get("kind") == "run_harness":
            names = inner.get("models") or []
            model = workflow.models.get(names[0]) if names else None
            if isinstance(model, dict) and model.get("backend") == "codex":
                return {**model, "name": names[0]}
            return None
    return None


class Throttle:
    """The allowed concurrency of one for_each step while it runs (see the module's words). Items
    hold a slot each, by their folder's name: try_take (a new item, run_items) or wait_for_slot (a
    stopped run that starts again, run_harness), give_back when the item ends or its try stopped.
    A stopped run that will start again keeps its place meanwhile (give_back's `restarting`): a new
    item gets only what is allowed beyond the items that run and those that restart, so that a run
    in its wait before the new try never finds its slot taken by an item that may run for hours.
    Thread-safe. `probe(stop)` makes one probe and returns its record ({ok, seconds, ...}); stop()
    says when to give up (a pause, a cancel, the step's end). `clock` is monotonic seconds."""

    def __init__(self, settings, ceiling, *, records, step, round_, probe, clock=time.monotonic):
        self.ceiling = max(1, int(ceiling))
        self.allowed = max(1, min(int(settings.get("start") or 1), self.ceiling))
        self.step = max(0, int(settings.get("step") or 0))
        self.step_seconds = float(settings.get("step_seconds") or 60)
        self.probe_seconds = float(settings.get("probe_seconds") or 60)
        self.on_busy = "step_back" if settings.get("on_busy") == "step_back" else "halve"
        self.hold_seconds = float(settings.get("hold_seconds") or 3600)
        self.added = 0  # step_back: what the last growth added, which a busy backend takes back
        self.growth_held_until = None  # step_back: (clock) no growth before then
        self.brake_on = "any" if settings.get("brake_on") == "any" else "busy"
        self.min_available = float(settings.get("min_available_gib") or 0) * 1024 ** 3
        self.low_memory = False  # min_available_gib: the growth waits for memory
        self.records = Path(records)
        self.step_name = step
        self.round = round_
        self.probe = probe
        self.clock = clock
        self.lock = threading.Condition(threading.RLock())
        self.holders = set()  # the items that hold a slot now
        self.restarting = set()  # stopped runs that will start again: they go before new items
        self.held = None  # {since, reason, item} while no run may start before a probe succeeds
        self.probe_due = None  # (clock) when the next probe is made, while held
        self.probe_wait = self.probe_seconds  # the wait before the next probe (doubles, see probed)
        self.probe_thread = None
        self.probes = 0
        self.grown = self.clock()  # (clock) the last change the growth counts from
        self.closed = threading.Event()
        then = (f"; at a busy backend, back to the level before the last growth and no growth for "
                f"{self.hold_seconds:g} s" if self.on_busy == "step_back" else "")
        self.log("start", reason=f"to start; {self.step} more every {self.step_seconds:g} s "
                                 f"without a busy backend, up to {self.ceiling}{then}")

    # --- What the items ask ---

    @property
    def running(self):
        return len(self.holders)

    def try_take(self, key):
        """A slot for a new item: True (it is taken) when the step is not held and fewer items than
        allowed run or wait to start again."""
        self.tick()
        with self.lock:
            if self.closed.is_set() or self.held is not None \
                    or self.running + len(self.restarting) >= self.allowed:
                return False
            self.holders.add(key)
            self.write_state()
            return True

    def give_back(self, key, restarting=False):
        """The item's slot is free again: it ended, or its try stopped. `restarting`: a stopped run
        that will start again (wait_for_slot), which keeps its place before new items until then."""
        with self.lock:
            changed = key in self.holders or (key in self.restarting) != restarting
            self.holders.discard(key)
            if restarting:
                self.restarting.add(key)
            else:
                self.restarting.discard(key)
            if changed:
                self.write_state()
                self.lock.notify_all()

    def wait_for_slot(self, key, cancel=None):
        """A stopped run starts again: wait until the step is not held and fewer items than allowed
        run, then take a slot (True). False when a pause, a cancel or the step's end came first
        (the item's end, give_back, then forgets it)."""
        with self.lock:
            self.restarting.add(key)
            while True:
                if self.closed.is_set() or runtime.INTERRUPT.is_set() or (
                        cancel is not None and cancel.is_set()):
                    return False
                if self.held is None and self.running < self.allowed:
                    self.restarting.discard(key)
                    self.holders.add(key)
                    self.write_state()
                    return True
                self.lock.wait(0.5)
                self.tick()

    def busy(self, key, words):
        """A run's try ended in a backend-busy failure: the first of a hold halves what is allowed
        (from the number of items running now, if fewer; at least 1), and the step is held until a
        probe succeeds (the first after probe_seconds). A failure while held, such as the rest of a
        burst, neither halves again nor moves the probes' schedule (the user's choice, 2026-10-25:
        halve once per refusal episode). With on_busy step_back: see step_back."""
        if self.on_busy == "step_back":
            self.step_back(key, words)
            return
        with self.lock:
            if self.closed.is_set():
                return
            before = self.allowed
            if self.held is None:
                self.allowed = max(1, min(self.allowed, self.running) // 2)
            self.grown = self.clock()
            if self.held is None:
                self.held = {"since": time.time(), "reason": str(words or "")[:300], "item": key}
                self.probe_wait = self.probe_seconds
                self.probe_due = self.clock() + self.probe_seconds
            # None: a probe runs now (tick), and what it finds decides.
            due = (None if self.probe_due is None
                   else round(max(0.0, self.probe_due - self.clock()), 1))
            self.log("busy", item=key, reason=str(words or "")[:300], allowed_before=before,
                     next_probe_seconds=due)
            self.lock.notify_all()

    def failure(self, key, words):
        """A run's try ended in a failed model request that is not a busy backend's: with brake_on
        any and on_busy step_back, it steps back as a busy backend does (event "failure")."""
        if self.brake_on == "any" and self.on_busy == "step_back":
            self.step_back(key, words, event="failure")

    def step_back(self, key, words, event="busy"):
        """on_busy step_back: the first failure after a growth takes back what that growth added;
        any failure (stops) the growth for hold_seconds from now. Starts go on up to what is allowed."""
        with self.lock:
            if self.closed.is_set():
                return
            before = self.allowed
            self.allowed = max(1, self.allowed - self.added)
            self.added = 0
            now = self.clock()
            self.growth_held_until = now + self.hold_seconds
            self.grown = now
            self.log(event, item=key, reason=str(words or "")[:300], allowed_before=before,
                     taken_back=before - self.allowed, growth_held_seconds=self.hold_seconds,
                     restarting=len(self.restarting))
            self.lock.notify_all()

    # --- The clock: growth and probes ---

    def tick(self):
        """Grow when step_seconds passed without a backend-busy failure, or make the probe that is
        due while held. run_items calls it twice a second; every wait for a slot calls it too."""
        with self.lock:
            if self.closed.is_set():
                return
            now = self.clock()
            if self.held is not None:
                due = self.probe_due
                if self.probe_thread is None and due is not None and now >= due:
                    self.probe_due = None
                    self.probe_thread = threading.Thread(target=self.probed, daemon=True,
                                                         name=f"throttle-probe-{self.step_name}")
                    self.probe_thread.start()
                return
            if self.growth_held_until is not None:
                if now < self.growth_held_until:
                    return
                self.growth_held_until = None
                self.log("hold_end", reason=f"{self.hold_seconds:g} s without a busy backend: "
                                            "the growth goes on")
            if self.step and self.allowed < self.ceiling and now - self.grown >= self.step_seconds:
                if self.min_available:
                    available = available_memory()
                    low = available is not None and available < self.min_available
                    if low != self.low_memory:
                        self.low_memory = low
                        gib = round((available or 0) / 1024 ** 3, 1)
                        self.log("memory", available_gib=gib,
                                 reason=(f"{gib} GiB available, below {self.min_available / 1024 ** 3:g}: "
                                         "no growth" if low else f"{gib} GiB available: the growth goes on"))
                    if low:
                        return
                before = self.allowed
                self.allowed = min(self.ceiling, self.allowed + self.step)
                self.added = self.allowed - before
                self.grown = now
                self.log("grow", reason=f"{self.step_seconds:g} s without a busy backend")
                self.lock.notify_all()

    def stopped(self):
        """What makes a probe give up: the step's end, a pause."""
        return self.closed.is_set() or runtime.INTERRUPT.is_set()

    def probed(self):
        """One probe, in a thread of its own (tick), and what follows from it: success lifts the
        hold (the growth counts from now), a failure sets the next probe after a wait twice as long
        as the last, at most PROBE_MAX_SECONDS (or probe_seconds when that is longer)."""
        try:
            try:
                found = self.probe(self.stopped)
            except Exception as error:  # noqa: BLE001 -- a failed probe must not end the step
                found = {"ok": False, "error": f"{type(error).__name__}: {error}"}
            with self.lock:
                self.probes += 1
                if self.closed.is_set() or runtime.INTERRUPT.is_set():
                    self.log("probe", probe=found,
                             reason="the probe ended with the step or a pause")
                    return
                if found.get("ok"):
                    self.held = None
                    self.probe_due = None
                    self.grown = self.clock()
                    self.log("resume", probe=found,
                             reason="the probe was answered: runs start again")
                    self.lock.notify_all()
                    return
                longest = max(PROBE_MAX_SECONDS, self.probe_seconds)
                self.probe_wait = min(self.probe_wait * 2, longest)
                self.probe_due = self.clock() + self.probe_wait
                self.log("probe", probe=found, reason="the probe failed: still held",
                         next_probe_seconds=round(self.probe_wait, 1))
        finally:
            with self.lock:
                self.probe_thread = None

    def close(self, reason="the step ended"):
        """The step ends (or pauses): no slot is given any more, a probe that runs stops, and the
        state file goes (the log keeps the end)."""
        with self.lock:
            if self.closed.is_set():
                return
            self.closed.set()
            thread = self.probe_thread
            self.lock.notify_all()
        if thread is not None:
            thread.join(timeout=runtime.REAP_GRACE + 10)
        with self.lock:
            self.log("end", reason=reason, write=False)
            with WRITE_LOCK:
                try:
                    (self.records / STATE).unlink(missing_ok=True)
                except OSError:
                    pass

    # --- Records ---

    def state(self):
        """What throttle.json holds: the state now, with wall-clock times (epoch seconds)."""
        due = None
        if self.probe_due is not None:
            due = time.time() + max(0.0, self.probe_due - self.clock())
        held = self.held or {}
        until = None
        if self.growth_held_until is not None:
            until = time.time() + max(0.0, self.growth_held_until - self.clock())
        return {"round": self.round, "step": self.step_name, "on_busy": self.on_busy,
                "growth_held_until": until, "allowed": self.allowed,
                "ceiling": self.ceiling, "running": self.running,
                "restarting": len(self.restarting), "held": self.held is not None,
                "held_since": held.get("since"), "reason": held.get("reason"),
                "probing": self.probe_thread is not None, "next_probe": due,
                "probes": self.probes, "updated": time.time(), "pid": os.getpid()}

    def write_state(self):
        with WRITE_LOCK:
            try:
                runtime.write_json(self.records / STATE, self.state())
            except OSError:
                pass  # the state file is for the web UI: never a reason to stop

    def log(self, event, write=True, **fields):
        """One change: a line of throttle.jsonl, throttle.json again, and a note on the console."""
        entry = {"at": datetime.now().astimezone().isoformat(timespec="seconds"),
                 "round": self.round, "step": self.step_name, "event": event,
                 "allowed": self.allowed, "ceiling": self.ceiling, "running": self.running,
                 "held": self.held is not None, **fields}
        with WRITE_LOCK:
            try:
                self.records.mkdir(parents=True, exist_ok=True)
                with open(self.records / LOG, "a", encoding="utf-8") as stream:
                    stream.write(json.dumps(entry, ensure_ascii=False) + "\n")
            except OSError:
                pass
        if write:
            self.write_state()
        runtime.note(f"  Adaptive parallel ({self.step_name}): {words(entry)}")


def words(entry):
    """A change of throttle.jsonl in a line of the console."""
    level = f"{entry['allowed']} of {entry['ceiling']} runs at once, {entry['running']} running"
    event = entry["event"]
    if event in ("busy", "failure") and "growth_held_seconds" in entry:
        back = entry.get("taken_back") or 0
        what = (f"back by {back} to {entry['allowed']}" if back else f"stays at {entry['allowed']}")
        cause = "the backend is busy" if event == "busy" else "a model request failed"
        return (f"{cause} ({entry.get('item')}: {entry.get('reason')}): what is allowed "
                f"{what}, {entry['running']} running; no growth for {entry['growth_held_seconds']:g} s")
    if event == "busy":
        due = entry.get("next_probe_seconds")
        when = "one runs now" if due is None else f"the next in {due:g} s"
        return (f"the backend is busy ({entry.get('item')}: {entry.get('reason')}): {level}; "
                f"no run starts until a probe succeeds ({when})")
    probe = entry.get("probe") or {}
    if event == "resume":
        return f"the probe was answered in {probe.get('seconds')} s: runs start again, {level}"
    if event == "probe":
        failed = probe.get("error") or f"exit code {probe.get('exit_code')}"
        due = entry.get("next_probe_seconds")
        later = f"; the next in {due:g} s" if due is not None else ""
        return f"{entry.get('reason')} ({failed}){later}"
    return f"{level} ({entry.get('reason')})"


def available_memory():
    """The machine's available memory in bytes (MemAvailable of /proc/meminfo), None elsewhere."""
    try:
        with open("/proc/meminfo", encoding="ascii") as stream:
            for line in stream:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


# --- The probe ----------------------------------------------------------------------------------


def unquoted(text):
    """Codex's error words without the JSON quotes that cli_episode.actual_error_words gives."""
    try:
        found = json.loads(text)
    except ValueError:
        return text
    return found if isinstance(found, str) else text


def probe_command(environment, model, instructions):
    """`codex exec` of one probe: the runs' Codex executable (cli_environment's resolved command),
    the base model's fixed model at effort low, the run's Codex trims (runner.codex_settings), no
    shell, no web search, no session file, nothing of the user's rules, and the prompt."""
    settings = {**runtime.CODEX_TRIMS, "model": model["model"],
                "model_reasoning_effort": PROBE_EFFORT, "model_reasoning_summary": "none",
                "model_provider": environment.provider, "web_search": "disabled",
                "features.shell_tool": False, "approval_policy": "never",
                "history.persistence": "none", "check_for_update_on_startup": False,
                "project_doc_max_bytes": 0, "model_instructions_file": str(instructions)}
    flags = []
    for key, value in settings.items():
        flags += ["-c", f"{key}={runtime.toml_value(value)}"]
    return [*environment.command, "exec", "--json", "--ephemeral", "--skip-git-repo-check",
            "--ignore-rules", "--sandbox", "read-only", *flags, PROBE_PROMPT]


def codex_probe(model, sandbox_root, folder, stop, timeout=PROBE_TIMEOUT_SECONDS):
    """One tiny request of the runner's own with the base model, as a run's Codex reaches it: the
    model resolved as a CliEpisode resolves it (cli_environment.resolve: the same executable, route
    and environment) and a private Codex home installed as each run's is (install_home: the login's
    auth.json and the trusted provider's settings copied, never the user's own Codex home itself),
    in a scratch folder of `sandbox_root` that goes afterwards. `folder` keeps the command
    (launch.json: no key is in it), the events and stderr. Gives up when stop() says so (a pause, a
    cancel, the step's end) or after `timeout` seconds. Returns {ok, seconds, exit_code, reply,
    tokens, error, folder}: ok when Codex completed the turn and exited 0. A usage limit or a
    signed-out CLI pauses the whole run (runtime.INTERRUPT), as in a run."""
    import cli_episode

    started = time.monotonic()
    found = {"ok": False, "seconds": 0.0, "exit_code": None, "reply": "", "tokens": None,
             "error": None, "folder": str(folder)}
    scratch = process = None
    try:
        environment = cli_environment.resolve(model)
        Path(sandbox_root).mkdir(parents=True, exist_ok=True)
        scratch = Path(tempfile.mkdtemp(prefix="throttle-probe-", dir=sandbox_root)).resolve()
        home, work, temp = scratch / "codex-home", scratch / "work", scratch / "tmp"
        work.mkdir()
        temp.mkdir()
        environment.install_home(home, work)
        instructions = scratch / "instructions.md"
        instructions.write_text(PROBE_INSTRUCTIONS, encoding="utf-8")
        command = probe_command(environment, model, instructions)
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        tag = runtime.new_tag()
        runtime.write_json(folder / "launch.json", {"command": command, "cwd": str(work),
                                                    "route": environment.route(), "tag": tag})
        variables = {**environment.for_home(home), "TMPDIR": str(temp),
                     **runtime.process_tags(call=tag)}
        with open(folder / "raw-events.jsonl", "wb") as events, \
                open(folder / "stderr.txt", "wb") as errors:
            process = subprocess.Popen(command, cwd=work, env=variables, stdin=subprocess.DEVNULL,
                                       stdout=events, stderr=errors,
                                       start_new_session=os.name != "nt")
            while process.poll() is None:
                if stop():
                    found["error"] = "stopped by a pause, a cancel or the step's end"
                    break
                if time.monotonic() - started > timeout:
                    found["error"] = f"no answer in {timeout:g} s"
                    break
                time.sleep(0.2)
            runtime.end_of_call(tag, folder, process=process)
            runtime.stop_process(process)
        found["exit_code"] = process.returncode
        completed, failures = False, []
        lines = (folder / "raw-events.jsonl").read_text(encoding="utf-8", errors="replace")
        for line in lines.splitlines():
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            failures += cli_episode.actual_error_words(message)
            item = message.get("item") if isinstance(message.get("item"), dict) else {}
            if message.get("type") == "item.completed" and item.get("type") == "agent_message":
                found["reply"] = str(item.get("text") or "")[:200]
            if message.get("type") == "turn.completed":
                completed = True
                found["tokens"] = message.get("usage")
        failures += [runtime.PATH_WORD.sub(" ", line) for line in runtime.error_lines(folder)]
        account = cli_episode.account_failure(failures)
        if account:
            runtime.INTERRUPT.request("usage_limit", account)
        if found["error"] is None and not (completed and process.returncode == 0):
            found["error"] = (unquoted(failures[-1])[:300] if failures else
                              f"Codex exited with code {process.returncode} without completing "
                              "the turn")
        found["ok"] = found["error"] is None
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        found["error"] = f"{type(error).__name__}: {error}"
    finally:
        if process is not None and process.poll() is None:
            runtime.stop_process(process)
        if scratch is not None:
            shutil.rmtree(scratch, ignore_errors=True)  # its Codex home holds the login's auth
        found["seconds"] = round(time.monotonic() - started, 3)
    return found
