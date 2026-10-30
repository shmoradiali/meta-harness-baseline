"""runner.adaptive_parallel (runner/throttle.py) and the restart accounting of a backend-busy
failure (steps.run_harness): growth from `start` to the step's `parallel`, the halving and the hold
at a 429-type failure, the probe gate (no start while probes fail, the start again after one
succeeds), a pause during a hold, the setting off; a backend-busy restart that no cap counts, and a
null cap. No model call: a fake clock and probe for the throttle alone, and a scripted fake Codex
(tests/test_cli_episode.py's helpers) for the for_each steps, whose probe is the same fake."""

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cli_episode
import engine
import runtime
import steps
import test_cli_episode
import throttle
import workflow
from test_cli_episode import METER, GraceHelpers

BUSY = "exceeded retry limit, last status: 429 Too Many Requests"
WEBSOCKET_403 = ("Reconnecting... 2/5 (unexpected status 403 Forbidden: Unknown error, url: "
                 "wss://chatgpt.com/backend-api/codex/responses, cf-ray: a501638c5e5e142e-ZRH)")
OTHER = "Reconnecting... 1/5 (stream disconnected before completion: idle timeout waiting for websocket)"
SETTINGS = {"enabled": True, "start": 4, "step": 2, "step_seconds": 60, "probe_seconds": 60}


class Clock:
    """Monotonic seconds that a test moves on."""

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


class ThrottleTests(unittest.TestCase):
    """The throttle alone, on a fake clock, with a probe whose answers the test gives."""

    def setUp(self):
        runtime.INTERRUPT.clear()
        self.addCleanup(runtime.INTERRUPT.clear)
        folder = tempfile.TemporaryDirectory(prefix="mh-throttle-test-")
        self.addCleanup(folder.cleanup)
        self.records = Path(folder.name)
        self.clock = Clock()
        self.answers = []  # what the next probes find: True (answered) or False
        self.probed = []

    def probe(self, stop):
        ok = self.answers.pop(0) if self.answers else False
        self.probed.append(ok)
        return {"ok": ok, "seconds": 0.1, "error": None if ok else BUSY}

    def make(self, ceiling=10, **settings):
        made = throttle.Throttle({**SETTINGS, **settings}, ceiling, records=self.records,
                                 step="evaluation", round_=1, probe=self.probe, clock=self.clock)
        self.addCleanup(made.close)
        return made

    def log(self):
        return [json.loads(line) for line in (self.records / throttle.LOG).read_text().splitlines()]

    def take(self, made, count, prefix="item"):
        return [made.try_take(f"{prefix}-{index}") for index in range(count)]

    def wait_probe(self, made, count):
        deadline = time.monotonic() + 10
        while (len(self.probed) < count or made.probe_thread is not None) and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertEqual(len(self.probed), count)

    def test_growth_from_start_to_the_ceiling(self):
        made = self.make(ceiling=9)
        self.assertEqual(made.allowed, 4)
        self.assertEqual(self.take(made, 5), [True, True, True, True, False])
        for seconds, allowed in ((59, 4), (60, 6), (119, 6), (120, 8), (180, 9), (240, 9), (600, 9)):
            self.clock.now = 1000 + seconds
            made.tick()
            self.assertEqual(made.allowed, allowed, seconds)
        self.assertEqual(self.take(made, 6, "more"), [True] * 5 + [False])
        self.assertEqual([(entry["event"], entry["allowed"]) for entry in self.log()],
                         [("start", 4), ("grow", 6), ("grow", 8), ("grow", 9)])
        state = json.loads((self.records / throttle.STATE).read_text())
        self.assertEqual((state["allowed"], state["ceiling"], state["running"], state["held"]), (9, 9, 9, False))
        made.close()
        self.assertFalse((self.records / throttle.STATE).exists())
        self.assertEqual(self.log()[-1]["event"], "end")

    def test_a_start_above_the_ceiling_is_the_ceiling(self):
        self.assertEqual(self.make(ceiling=3).allowed, 3)

    def test_a_busy_backend_halves_and_holds(self):
        made = self.make(ceiling=10, start=10)
        self.take(made, 8)
        made.busy("item-0", BUSY)
        self.assertEqual(made.allowed, 4)  # half of the 8 running (fewer than the 10 allowed)
        self.assertIsNotNone(made.held)
        # Held: no new item, even with free slots, and the growth stops.
        for key in ("item-0", "item-1", "item-2", "item-3", "item-4", "item-5"):
            made.give_back(key)
        self.assertEqual(made.running, 2)
        self.assertFalse(made.try_take("new"))
        self.clock.now += 59
        made.tick()
        self.assertEqual((made.allowed, self.probed), (4, []))
        # More failures while held (the rest of the burst) do not halve again: once per hold.
        made.busy("item-6", WEBSOCKET_403)
        self.assertEqual(made.allowed, 4)
        made.busy("item-7", BUSY)
        self.assertEqual(made.allowed, 4)
        busy = [entry for entry in self.log() if entry["event"] == "busy"]
        self.assertEqual([(entry["allowed_before"], entry["allowed"], entry["running"], entry["item"])
                          for entry in busy], [(10, 4, 8, "item-0"), (4, 4, 2, "item-6"), (4, 4, 2, "item-7")])
        # A hold that starts with fewer running halves from those (never below 1).
        lone = self.make(ceiling=10, start=10)
        self.take(lone, 1)
        lone.busy("item-0", BUSY)
        self.assertEqual(lone.allowed, 1)
        self.assertEqual(busy[0]["reason"], BUSY)
        self.assertEqual(busy[0]["next_probe_seconds"], 60)
        self.assertEqual(busy[1]["next_probe_seconds"], 1)  # the probes' schedule is kept

    def test_step_back_takes_back_the_last_growth_and_stops_growing(self):
        # The user's rule (2026-10-28): at a busy backend, back to the level before the last
        # growth, no growth for hold_seconds (from the latest failure), no probe and no hold on
        # starts; runs already running go on.
        made = self.make(ceiling=20, start=4, step=4, on_busy="step_back", hold_seconds=3600)
        self.take(made, 4)
        made.busy("item-0", WEBSOCKET_403)  # before any growth: nothing to take back
        self.assertEqual((made.allowed, made.held), (4, None))
        made.give_back("item-0", restarting=True)
        self.assertTrue(made.wait_for_slot("item-0"))  # no probe gate: the stopped run starts again
        self.clock.now += 3600
        made.tick()
        self.assertEqual(made.allowed, 8)  # the hour without a failure is over: it grows again
        self.assertEqual(self.take(made, 4, "more"), [True] * 4)
        self.clock.now += 60
        made.tick()
        self.assertEqual(made.allowed, 12)
        self.take(made, 2, "late")
        made.busy("late-0", WEBSOCKET_403)
        self.assertEqual(made.allowed, 8)  # the 4 the last growth added are taken back
        self.assertEqual(made.running, 10)  # nothing that runs is stopped
        made.busy("late-1", BUSY)  # the rest of the burst: no growth to take back; the hour starts again
        self.assertEqual(made.allowed, 8)
        self.clock.now += 3599
        made.tick()
        self.assertEqual(made.allowed, 8)
        self.clock.now += 1
        made.tick()
        self.assertEqual(made.allowed, 12)
        self.assertEqual(self.probed, [])
        events = [(entry["event"], entry["allowed"], entry.get("taken_back")) for entry in self.log()]
        self.assertEqual(events, [("start", 4, None), ("busy", 4, 0), ("hold_end", 4, None), ("grow", 8, None),
                                  ("grow", 12, None), ("busy", 8, 4), ("busy", 8, 0), ("hold_end", 8, None),
                                  ("grow", 12, None)])
        busy = [entry for entry in self.log() if entry["event"] == "busy"]
        self.assertEqual([(entry["running"], entry["growth_held_seconds"]) for entry in busy],
                         [(4, 3600), (10, 3600), (10, 3600)])
        self.assertIn("back by 4 to 8", throttle.words(busy[1]))
        state = json.loads((self.records / throttle.STATE).read_text())
        self.assertEqual((state["on_busy"], state["held"], state["growth_held_until"]), ("step_back", False, None))

    def test_brake_on_any_failure_and_on_low_memory(self):
        # The user's trial (2026-10-29): growth past 64 that any failed model request stops, and
        # that waits while the machine's available memory is low; nothing that runs is stopped.
        made = self.make(ceiling=100, start=4, step=4, on_busy="step_back", hold_seconds=864000,
                         brake_on="any", min_available_gib=64)
        free = [500 * 1024 ** 3]
        original = throttle.available_memory
        throttle.available_memory = lambda: free[0]
        self.addCleanup(setattr, throttle, "available_memory", original)
        self.take(made, 4)
        self.clock.now += 60
        made.tick()
        self.assertEqual(made.allowed, 8)
        free[0] = 10 * 1024 ** 3
        self.clock.now += 60
        made.tick()
        made.tick()
        self.assertEqual(made.allowed, 8)  # low memory: no growth
        free[0] = 200 * 1024 ** 3
        made.tick()
        self.assertEqual(made.allowed, 12)
        made.failure("item-1", "stream disconnected before completion: stream closed before response.completed")
        self.assertEqual(made.allowed, 8)  # not a busy backend's failure, and it steps back all the same
        self.clock.now += 86400
        made.tick()
        self.assertEqual(made.allowed, 8)  # held for the rest of the step
        events = [(entry["event"], entry["allowed"]) for entry in self.log()]
        self.assertEqual(events, [("start", 4), ("grow", 8), ("memory", 8), ("memory", 8), ("grow", 12), ("failure", 8)])
        self.assertIn("a model request failed", throttle.words(self.log()[-1]))
        # brake_on busy (the default): such a failure changes nothing.
        quiet = self.make(ceiling=100, start=4, step=4, on_busy="step_back")
        self.clock.now += 60
        quiet.tick()
        quiet.failure("item-1", "stream disconnected")
        self.assertEqual(quiet.allowed, 8)

    def test_the_probe_gate(self):
        made = self.make(ceiling=10, start=8)
        self.take(made, 8)
        made.busy("item-0", BUSY)
        for index in range(8):
            made.give_back(f"item-{index}")
        self.assertEqual((made.allowed, made.running), (4, 0))
        # The first probe probe_seconds after the failure: it fails, so no item starts, and the
        # next waits twice as long.
        self.answers = [False, True]
        self.clock.now += 59.9
        made.tick()
        self.assertEqual(self.probed, [])
        self.clock.now += 0.1
        made.tick()
        self.wait_probe(made, 1)
        self.assertIsNotNone(made.held)
        self.assertFalse(made.try_take("new"))
        self.clock.now += 119
        made.tick()
        self.assertEqual(len(self.probed), 1)
        self.clock.now += 1
        made.tick()
        self.wait_probe(made, 2)
        # Answered: items start again, up to the halved level, and it grows from there.
        self.assertIsNone(made.held)
        self.assertEqual(self.take(made, 5, "new"), [True] * 4 + [False])
        self.clock.now += 60
        made.tick()
        self.assertEqual(made.allowed, 6)
        events = [(entry["event"], entry["allowed"]) for entry in self.log()]
        self.assertEqual(events, [("start", 8), ("busy", 4), ("probe", 4), ("resume", 4), ("grow", 6)])
        failed = self.log()[2]
        self.assertEqual((failed["probe"]["ok"], failed["next_probe_seconds"]), (False, 120))

    def test_the_probes_back_off_up_to_ten_minutes(self):
        made = self.make(probe_seconds=200)
        made.try_take("item")
        made.busy("item", BUSY)
        waits = []
        for count in range(1, 5):
            due = made.probe_due
            waits.append(round(due - self.clock.now))
            self.clock.now = due
            made.tick()
            self.wait_probe(made, count)
        self.assertEqual(waits, [200, 400, 600, 600])

    def test_a_stopped_run_waits_for_a_slot_and_goes_first(self):
        made = self.make(ceiling=4, start=2)
        self.take(made, 2)
        # A stopped run in its wait before the new try keeps its place: no new item takes it.
        made.give_back("item-1", restarting=True)
        self.assertEqual((made.running, made.try_take("new")), (1, False))
        self.assertTrue(made.wait_for_slot("item-1"))
        self.assertEqual(made.holders, {"item-0", "item-1"})
        # Held after a busy backend (1 allowed now): the restart waits for the probe, then for a
        # free slot, which it gets before any new item.
        made.busy("item-0", BUSY)
        made.give_back("item-0", restarting=True)
        got = []
        waiter = threading.Thread(target=lambda: got.append(made.wait_for_slot("item-0")))
        waiter.start()
        time.sleep(0.2)
        self.assertEqual(got, [])  # held
        self.answers = [True]
        self.clock.now = made.probe_due
        made.tick()
        self.wait_probe(made, 1)
        time.sleep(0.2)
        self.assertEqual(got, [])  # item-1 runs, and 1 is allowed
        made.give_back("item-1")
        self.assertFalse(made.try_take("new"))  # the restart goes first
        waiter.join(5)
        self.assertEqual(got, [True])
        self.assertEqual((made.holders, made.restarting, made.try_take("new")), ({"item-0"}, set(), False))
        # A restart that a pause stopped is forgotten when its item ends.
        made.give_back("item-0", restarting=True)
        made.give_back("item-0")
        self.assertEqual((made.restarting, made.try_take("new")), (set(), True))

    def test_a_pause_or_a_cancel_ends_the_wait(self):
        made = self.make(ceiling=2, start=2)
        self.take(made, 2)
        made.busy("item-0", BUSY)
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        self.assertFalse(made.wait_for_slot("item-0", cancel))
        threading.Timer(0.3, runtime.INTERRUPT.request, ("stopped", "test")).start()
        started = time.monotonic()
        self.assertFalse(made.wait_for_slot("item-0"))
        self.assertLess(time.monotonic() - started, 5)

    def test_the_settings_and_their_checks(self):
        loaded = SimpleNamespace(runner={"adaptive_parallel": {"enabled": True, "start": 0, "step": 3,
                                                               "probe_seconds": "soon"}})
        self.assertEqual(workflow.adaptive_parallel(loaded),
                         {"enabled": True, "start": 4, "step": 3, "step_seconds": 60, "probe_seconds": 60,
                          "on_busy": "halve", "hold_seconds": 3600, "brake_on": "busy", "min_available_gib": 0})
        found = []
        workflow.check_adaptive_parallel({"adaptive_parallel": {"on_busy": "pause", "hold_seconds": 0}},
                                         lambda text, where: found.append(text))
        self.assertEqual(found, ["runner.adaptive_parallel.on_busy must be halve or step_back: taken as halve",
                                 "runner.adaptive_parallel.hold_seconds must be a number of seconds > 0: "
                                 "taken as 3600"])
        self.assertIsNone(throttle.settings_of(SimpleNamespace(runner={})))  # off unless the file says
        found = []
        workflow.check_adaptive_parallel({"adaptive_parallel": {"enabled": "yes", "start": 0, "steps": 1,
                                                                "step_seconds": 0}},
                                         lambda text, where: found.append(text))
        self.assertEqual(found, ["runner.adaptive_parallel.enabled must be true or false: taken as false",
                                 "runner.adaptive_parallel.start must be a whole number >= 1: taken as 4",
                                 "runner.adaptive_parallel.steps is not a setting: ignored",
                                 "runner.adaptive_parallel.step_seconds must be a number of seconds > 0: "
                                 "taken as 60"])

    def test_what_counts_as_a_busy_backend(self):
        for words in (BUSY, WEBSOCKET_403, "Selected model is at capacity. Please try a different model.",
                      "Rate limit reached for gpt-6.1-sol", '{"codexErrorInfo": {"serverOverloaded": null}}',
                      "The model is overloaded", "unexpected status 429 Too Many Requests"):
            with self.subTest(words=words):
                self.assertTrue(cli_episode.backend_busy(words))
                self.assertEqual(cli_episode.model_failure_words([words]), words)
        # Other failures restart a run but are not the backend's load: a dropped stream (its words
        # name a websocket, without a 403), a 5xx, a timeout.
        for words in (OTHER, "unexpected status 503 Service Unavailable: busy", "request timed out",
                      "unexpected status 403 Forbidden: Unknown error"):
            with self.subTest(words=words):
                self.assertFalse(cli_episode.backend_busy(words))


# A fake Codex for a for_each's runs and the throttle's probes. Each process logs its start and end
# (FAKE_ROOT/log.jsonl). A run answers after FAKE_SECONDS; the first FAKE_FAILURES runs report
# FAKE_FAILURE first (the evaluator stops them). A probe (its prompt, throttle.PROBE_PROMPT) logs its
# Codex home and that home's auth.json; the first FAKE_PROBE_FAILURES fail with a 429 after
# FAKE_PROBE_SECONDS.
FAKE_THROTTLE_EXEC = r'''
import json,os,pathlib,sys,time
''' + METER + r'''
root=pathlib.Path(os.environ['FAKE_ROOT']);root.mkdir(parents=True,exist_ok=True)
argv=sys.argv[1:]
def log(**entry):
 with (root/'log.jsonl').open('a') as stream: stream.write(json.dumps({'t':time.time(),'pid':os.getpid(),**entry})+'\n')
def number(name):
 n=1
 while True:
  try:
   os.close(os.open(str(root/(name+'-'+str(n))),os.O_CREAT|os.O_EXCL));return n
  except FileExistsError: n+=1
def say(**event): print(json.dumps(event),flush=True)
if 'Reply with the single word OK.' in argv:
 n=number('probe');home=pathlib.Path(os.environ['CODEX_HOME'])
 auth=(home/'auth.json').read_text() if (home/'auth.json').is_file() else None
 log(kind='probe',event='start',n=n,home=str(home),auth=auth,argv=argv,cwd=os.getcwd())
 if n<=int(os.environ.get('FAKE_PROBE_FAILURES','0')):
  time.sleep(float(os.environ.get('FAKE_PROBE_SECONDS','0')))
  say(type='error',message='exceeded retry limit, last status: 429 Too Many Requests')
  log(kind='probe',event='end',n=n,ok=False);sys.exit(1)
 say(type='thread.started',thread_id='probe-thread');say(type='turn.started')
 say(type='item.completed',item={'type':'agent_message','text':'OK'})
 say(type='turn.completed',usage={'input_tokens':40,'cached_input_tokens':0,'output_tokens':2})
 log(kind='probe',event='end',n=n,ok=True);sys.exit(0)
n=number('run');log(kind='run',event='start',n=n)
sys.stdin.read()
say(type='thread.started',thread_id='root-thread');say(type='turn.started')
usage=meter()
if n<=int(os.environ.get('FAKE_FAILURES','0')):
 say(type='error',message=os.environ['FAKE_FAILURE']);time.sleep(30)
time.sleep(float(os.environ.get('FAKE_SECONDS','0')))
say(type='item.completed',item={'type':'agent_message','text':'Complete proof.'})
say(type='turn.completed',usage=usage)
log(kind='run',event='end',n=n)
'''

EVALUATION_FILE = """\
version: 2
folders: {run: runs/main}
models:
  base_model: {backend: codex, command: [FAKE], model: fake-codex, effort: max, web_search: disabled,
               reasoning_summary: auto, env: ENV}
limits: {problem_timeout_seconds: 120, problem_token_limit: 0, max_parallel_calls: 2}
flows:
  main: {records: folders.run, start: evaluate, nodes: {evaluate: {steps: [evaluation], next: end}}}
steps:
  evaluation:
    kind: for_each
    items: read_json("ITEMS").items
    as: problem
    parallel: PARALLEL
    do:
    - {id: solver, kind: run_harness, api: codex-cli-v1, harness: '"HARNESS"', problem: '"Prove it."',
       models: [base_model], limits: limits}
runner: {sandbox: false, restart_on_model_failure: true, max_model_failure_restarts: MAXIMUM,
         retries: {waits_seconds: [0.05], pause_grace_seconds: 20},
         adaptive_parallel: ADAPTIVE}
"""


class AdaptiveParallelTests(GraceHelpers):
    """A for_each step whose items run a codex-cli-v1 harness, with the throttle (or without it),
    on the fake Codex: what runs at once, the hold and the probes, and a pause during a hold."""

    def evaluation(self, adaptive, items=6, parallel=4, maximum="null", during=None, **environment):
        """The step's run: (outputs or the exception, records, the throttle's changes [(time,
        event, allowed, running)], the fake's log). `during(timeline)` runs in a thread beside it."""
        fake = self.fake(FAKE_THROTTLE_EXEC, FAKE_ROOT=str(self.root / "fake-state"), **environment)
        auth = self.root / "fake-auth"
        auth.mkdir(exist_ok=True)
        (auth / "auth.json").write_text('{"tokens": "the login of the fake account"}')
        harness = self.root / "harness"
        harness.mkdir(exist_ok=True)
        (harness / "harness.py").write_text(self.candidate())
        listed = self.root / "items.json"
        listed.write_text(json.dumps({"items": [{"id": f"p{index}"} for index in range(items)]}))
        path = self.root / "workflow.yaml"
        path.write_text(EVALUATION_FILE.replace("FAKE", fake["command"][0]).replace("ENV", json.dumps(fake["env"]))
                        .replace("HARNESS", str(harness)).replace("ITEMS", str(listed))
                        .replace("PARALLEL", str(parallel)).replace("MAXIMUM", maximum)
                        .replace("ADAPTIVE", json.dumps(adaptive)))
        loaded, notes = workflow.load(path)
        self.assertEqual([note.text for note in [*notes, *workflow.check(loaded)]
                          if "runner." in note.text and "runner.sandbox" not in note.text], [])
        records = self.root / "records"
        folder = records / "evaluation"
        context = steps.Context(workflow=loaded, flow="main", records=records,
                                place=engine.Place(folder=folder, marker=records / "evaluation.json",
                                                   private=False, round=None, visit=1),
                                names={}, outputs={}, step_name="evaluation")
        timeline = []
        original = throttle.Throttle.log

        def log(made, event, write=True, **fields):
            timeline.append((time.time(), event, made.allowed, made.running))
            return original(made, event, write=write, **fields)

        side = threading.Thread(target=during, args=(timeline,), daemon=True) if during else None
        with patch.object(throttle.Throttle, "log", log):
            if side:
                side.start()
            try:
                outputs = steps.for_each(loaded.steps["evaluation"], context)
            except (runtime.Interruption, steps.Blocked) as error:
                outputs = error
        if side:
            side.join(30)
        return outputs, records, timeline, self.fake_log()

    def fake_log(self):
        path = self.root / "fake-state" / "log.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.is_file() else []

    @staticmethod
    def runs(entries, until):
        """The fake's runs: [(start, end)], a run the evaluator stopped ending at `until`."""
        starts = {entry["n"]: entry["t"] for entry in entries if entry["kind"] == "run" and entry["event"] == "start"}
        ends = {entry["n"]: entry["t"] for entry in entries if entry["kind"] == "run" and entry["event"] == "end"}
        return [(start, ends.get(number, until)) for number, start in sorted(starts.items())]

    @staticmethod
    def allowed_at(timeline, moment):
        allowed = None
        for when, _, level, _ in timeline:
            if when <= moment:
                allowed = level
        return allowed

    def log(self, records):
        return [json.loads(line) for line in (records / throttle.LOG).read_text().splitlines()]

    def test_growth_from_start_to_the_ceiling(self):
        adaptive = {"enabled": True, "start": 1, "step": 1, "step_seconds": 0.5, "probe_seconds": 0.5}
        outputs, records, timeline, entries = self.evaluation(adaptive, items=6, parallel=3, FAKE_SECONDS="3")
        self.assertEqual(outputs, {})
        events = [(event, allowed) for _, event, allowed, _ in timeline]
        self.assertEqual(events[0], ("start", 1))
        self.assertEqual([allowed for event, allowed in events if event == "grow"], [2, 3])  # to the ceiling
        self.assertEqual(events[-1][0], "end")
        # Whenever a run started, no more ran than the throttle allowed then; at first one alone.
        spans = self.runs(entries, until=float("inf"))
        self.assertEqual(len(spans), 6)
        for start, _ in spans:
            running = sum(1 for other, end in spans if other <= start < end)
            self.assertLessEqual(running, self.allowed_at(timeline, start), (start, spans, timeline))
        self.assertGreaterEqual(spans[1][0], timeline[1][0] - 0.05)  # the second after the first growth
        self.assertEqual(max(sum(1 for other, end in spans if other <= start < end) for start, _ in spans), 3)
        self.assertFalse((records / throttle.STATE).exists())
        self.assertEqual(self.log(records)[0]["ceiling"], 3)

    def test_off_the_step_has_its_fixed_parallel(self):
        adaptive = {"enabled": False, "start": 1, "step": 1, "step_seconds": 60, "probe_seconds": 60}
        outputs, records, timeline, entries = self.evaluation(adaptive, items=6, parallel=3, FAKE_SECONDS="2")
        self.assertEqual((outputs, timeline), ({}, []))
        self.assertFalse((records / throttle.LOG).exists())
        spans = self.runs(entries, until=float("inf"))
        self.assertEqual(max(sum(1 for other, end in spans if other <= start < end) for start, _ in spans), 3)
        self.assertLess(spans[2][0] - spans[0][0], 1.5)  # three at once from the start

    def test_a_busy_backend_halves_holds_and_probes(self):
        adaptive = {"enabled": True, "start": 4, "step": 1, "step_seconds": 30, "probe_seconds": 0.5}
        outputs, records, timeline, entries = self.evaluation(
            adaptive, items=6, parallel=4, FAKE_FAILURES="1", FAKE_FAILURE=BUSY, FAKE_SECONDS="2",
            FAKE_PROBE_FAILURES="2")
        self.assertEqual(outputs, {})
        events = [(event, allowed) for _, event, allowed, _ in timeline]
        self.assertEqual(events, [("start", 4), ("busy", 2), ("probe", 2), ("probe", 2), ("resume", 2), ("end", 2)])
        busy = next(when for when, event, _, _ in timeline if event == "busy")
        resumed = next(when for when, event, _, _ in timeline if event == "resume")
        logged = self.log(records)
        self.assertEqual((logged[1]["allowed_before"], logged[1]["running"], logged[1]["reason"]),
                         (4, 4, json.dumps(BUSY)))  # Codex's words as the run's record keeps them
        self.assertTrue(logged[1]["item"].startswith("problem_p"))
        # No run started while held: the restart and the two items left waited for the third
        # probe, the first that was answered, and then no more than 2 ran at once.
        spans = self.runs(entries, until=busy)
        self.assertEqual(len(spans), 7)  # 6 items and one restart
        self.assertEqual([start for start, _ in spans if busy <= start < resumed], [])
        later = [span for span in spans if span[0] >= resumed]
        self.assertEqual(len(later), 3)
        for start, _ in later:
            self.assertLessEqual(sum(1 for other, end in spans if other <= start < end), 2)
        # The probes: the base model's model at effort low through the runs' Codex, each in a
        # private home made as a run's is (the login's auth.json copied, never the account's own
        # home), gone afterwards; their records keep the command, the events and stderr.
        probes = [entry for entry in entries if entry["kind"] == "probe" and entry["event"] == "start"]
        self.assertEqual(len(probes), 3)
        for probe in probes:
            self.assertEqual(probe["auth"], '{"tokens": "the login of the fake account"}')
            home = Path(probe["home"])
            self.assertNotEqual(home, self.root / "fake-auth")
            self.assertEqual(home.name, "codex-home")
            self.assertEqual(home.parent.parent, records / "sandbox")
            self.assertFalse(home.parent.exists())
            argv = probe["argv"]
            self.assertEqual(argv[:2], ["exec", "--json"])
            self.assertIn("--ephemeral", argv)
            self.assertIn('model="fake-codex"', argv)
            self.assertIn('model_reasoning_effort="low"', argv)
            self.assertIn("features.shell_tool=false", argv)
            self.assertEqual(argv[-1], throttle.PROBE_PROMPT)
        self.assertEqual([logged[index]["probe"]["ok"] for index in (2, 3, 4)], [False, False, True])
        self.assertEqual(logged[2]["probe"]["error"], BUSY)
        self.assertEqual(logged[4]["probe"]["reply"], "OK")
        self.assertEqual(logged[4]["probe"]["tokens"]["input_tokens"], 40)
        kept = records / throttle.PROBES / "probe-003"
        self.assertEqual(sorted(path.name for path in kept.iterdir()), ["launch.json", "raw-events.jsonl", "stderr.txt"])
        self.assertNotIn("the login of the fake account", (kept / "launch.json").read_text())
        # The run met by the busy backend went on in a new try; its restart counts apart.
        restarted = [json.loads(path.read_text()) for path in (records / "evaluation").glob("problem_*.json")]
        solvers = [marker["outputs"]["solver"] for marker in restarted]
        self.assertEqual(sorted((solver["busy_restarts"], solver["other_restarts"]) for solver in solvers),
                         [(0, 0)] * 5 + [(1, 0)])
        (reason,) = [solver for solver in solvers if solver["restarts"]][0]["restart_reasons"]
        self.assertEqual((reason["backend_busy"], reason["error"]),
                         (True, f'A model request failed (call-001): "{BUSY}"; the run starts again from scratch'))

    def test_a_pause_during_a_hold(self):
        adaptive = {"enabled": True, "start": 2, "step": 1, "step_seconds": 30, "probe_seconds": 0.3}

        def pause_once_a_probe_runs(timeline):
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if any(entry["kind"] == "probe" for entry in self.fake_log()):
                    break
                time.sleep(0.05)
            runtime.INTERRUPT.request("stopped", "the user's Ctrl+C (test)")

        started = time.monotonic()
        outputs, records, timeline, entries = self.evaluation(
            adaptive, items=4, parallel=2, during=pause_once_a_probe_runs, FAKE_FAILURES="1", FAKE_FAILURE=BUSY,
            FAKE_SECONDS="1", FAKE_PROBE_FAILURES="9", FAKE_PROBE_SECONDS="60")
        self.assertIsInstance(outputs, runtime.Interruption)
        self.assertEqual(outputs.kind, "stopped")
        self.assertLess(time.monotonic() - started, 45)  # the probe's 60 s did not hold the pause
        events = [event for _, event, _, _ in timeline]
        self.assertEqual(events[:2], ["start", "busy"])
        self.assertEqual(events[-1], "end")
        self.assertEqual(self.log(records)[-1]["reason"], "paused")
        # The probe that ran was stopped (its process is gone), and no run started after the
        # failure: the restart and the items left start on Continue.
        busy = next(when for when, event, _, _ in timeline if event == "busy")
        (probe,) = [entry for entry in entries if entry["kind"] == "probe"]
        with self.assertRaises(ProcessLookupError):
            os.kill(probe["pid"], 0)
        self.assertEqual([start for start, _ in self.runs(entries, until=busy) if start >= busy], [])
        self.assertFalse((records / throttle.STATE).exists())
        self.assertFalse(any((records / "sandbox").glob("throttle-probe-*")))


class BusyRestartTests(GraceHelpers):
    """runner.max_model_failure_restarts counts no restart after a backend-busy failure, and null
    is no limit (steps.run_harness, without a throttle)."""

    step = test_cli_episode.ModelFailureRestartTests.step

    def test_busy_restarts_never_count_toward_the_cap(self):
        outputs, folder, _ = self.step(maximum=0, FAKE_FAILURES="2", FAKE_FAILURE=BUSY)
        self.assertEqual(outputs["status"], "ok", outputs)
        self.assertEqual((outputs["restarts"], outputs["busy_restarts"], outputs["other_restarts"]), (2, 2, 0))
        self.assertEqual([reason["backend_busy"] for reason in outputs["restart_reasons"]], [True, True])
        stopped = json.loads((folder / "solver-001" / "result.json").read_text())
        self.assertIs(stopped["model_failure"]["backend_busy"], True)

    def test_the_websockets_403_of_the_same_burst_is_the_backends_too(self):
        outputs, _, _ = self.step(maximum=0, FAKE_FAILURES="1", FAKE_FAILURE=WEBSOCKET_403)
        self.assertEqual((outputs["status"], outputs["busy_restarts"]), ("ok", 1), outputs)

    def test_other_restarts_count(self):
        outputs, _, _ = self.step(maximum=0, FAKE_FAILURES="1", FAKE_FAILURE=OTHER)
        self.assertEqual(outputs["status"], "discarded", outputs)
        self.assertEqual((outputs["restarts"], outputs["model_failures"]), (0, 1))
        self.assertEqual(outputs["restart_reasons"][0]["backend_busy"], False)

    def test_a_null_cap_is_no_limit(self):
        outputs, folder, _ = self.step(maximum="null", FAKE_FAILURES="3", FAKE_FAILURE=OTHER)
        self.assertEqual(outputs["status"], "ok", outputs)
        self.assertEqual((outputs["restarts"], outputs["busy_restarts"], outputs["other_restarts"]), (3, 0, 3))
        self.assertEqual(Path(outputs["folder"]).name, "solver-004")

    def test_an_older_record_is_read_from_its_words(self):
        self.assertTrue(steps.busy_failure({"status": "model_failure", "error": f'A model request failed '
                                            f'(call-001): "{BUSY}"; the run starts again from scratch',
                                            "model_failure": {"call": "call-001", "error": f'"{BUSY}"'}}))
        self.assertFalse(steps.busy_failure({"status": "model_failure",
                                             "model_failure": {"call": "call-001", "error": OTHER}}))


def real_codex():
    """The native Codex 0.160 on PATH, or None."""
    found = shutil.which("codex")
    if not found or not cli_episode.cli_environment._native(os.path.realpath(found)):
        return None
    version = subprocess.run([found, "--version"], capture_output=True, text=True).stdout
    return os.path.realpath(found) if "codex-cli 0.160." in version else None


class StandIn:
    """A local stand-in of the Responses API that answers every request with the message "OK", or
    refuses it with `status` (429: Too Many Requests); every request is kept."""

    def __init__(self, status=200):
        self.requests, self.status = [], status
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                owner.requests.append({"path": self.path, "body": body})
                if owner.status != 200:
                    data = json.dumps({"error": {"message": "Too Many Requests", "type": "rate_limit"}}).encode()
                    self.send_response(owner.status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                item = {"type": "message", "role": "assistant", "id": "msg_1",
                        "content": [{"type": "output_text", "text": "OK"}]}
                usage = {"input_tokens": 60, "input_tokens_details": {"cached_tokens": 0},
                         "output_tokens": 2, "output_tokens_details": {"reasoning_tokens": 0}, "total_tokens": 62}
                events = [{"type": "response.created", "response": {"id": "resp_1"}},
                          {"type": "response.output_item.done", "item": item},
                          {"type": "response.completed", "response": {"id": "resp_1", "usage": usage}}]
                data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


@unittest.skipUnless(real_codex(), "needs the native Codex 0.160")
class RealCodexProbeTests(unittest.TestCase):
    """The probe's command with the real Codex 0.160 against a local stand-in of the Responses API
    (no model, no credentials: a trusted Codex home of the test's own, whose provider the probe's
    private home gets as a run's does): Codex takes every flag, sends one request with the fixed
    model at effort low and no shell, and a 429 is a failed probe."""

    def probe(self, status):
        runtime.INTERRUPT.clear()
        self.addCleanup(runtime.INTERRUPT.clear)
        folder = Path(tempfile.mkdtemp(prefix="mh-probe-test-")).resolve()
        self.addCleanup(shutil.rmtree, folder, True)
        stand_in = StandIn(status)
        self.addCleanup(stand_in.close)
        auth = folder / "auth"
        auth.mkdir()
        (auth / "config.toml").write_text(
            'model_provider = "stand_in"\n[model_providers.stand_in]\nname = "stand-in"\n'
            f'base_url = "http://127.0.0.1:{stand_in.port}/v1"\nwire_api = "responses"\n'
            'env_key = "STAND_IN_KEY"\nrequest_max_retries = 0\nstream_max_retries = 0\n'
            'supports_websockets = false\n')
        model = {"backend": "codex", "command": [real_codex()], "model": "stand-in-model", "effort": "max",
                 "name": "base_model", "env": {"CODEX_HOME": str(auth), "STAND_IN_KEY": "not-a-key"}}
        environment = {key: value for key, value in os.environ.items()
                       if key not in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL")}
        with patch.dict(os.environ, environment, clear=True):
            found = throttle.codex_probe(model, folder / "sandbox", folder / "probe-001", lambda: False,
                                         timeout=120)
        self.assertEqual(list((folder / "sandbox").iterdir()), [])  # its private home is gone
        return found, stand_in.requests, folder / "probe-001"

    def test_an_answered_probe(self):
        found, requests, kept = self.probe(200)
        self.assertTrue(found["ok"], found)
        self.assertEqual((found["exit_code"], found["reply"]), (0, "OK"))
        self.assertEqual(found["tokens"]["input_tokens"], 60)
        (request,) = requests
        body = request["body"]
        self.assertEqual(request["path"], "/v1/responses")
        self.assertEqual(body["model"], "stand-in-model")
        self.assertEqual((body.get("reasoning") or {}).get("effort"), "low")
        names = [tool.get("name") or tool.get("type") for tool in body.get("tools") or []]
        self.assertFalse({"shell", "exec_command", "local_shell", "web_search"} & set(names), names)
        self.assertIn("Answer the user's message in one word.", json.dumps(body))
        self.assertIn(throttle.PROBE_PROMPT, json.dumps(body["input"]))
        launch = json.loads((kept / "launch.json").read_text())
        self.assertEqual(launch["route"]["provider"], "stand_in")
        self.assertNotIn("not-a-key", (kept / "launch.json").read_text())

    def test_a_refused_probe(self):
        found, requests, _ = self.probe(429)
        self.assertFalse(found["ok"], found)
        self.assertIn("429", found["error"])
        self.assertGreaterEqual(len(requests), 1)


if __name__ == "__main__":
    unittest.main()
