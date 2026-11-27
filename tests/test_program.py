"""The code search's evaluator (runner/program.py, launch_timed.py), its checker
(datasets/negsssp/check.cpp) and a plain Bellman-Ford-Moore program (ui/demo/program, the UI
demo's first program), offline.

They need bubblewrap and the toolchain (toolchain/install.sh); a test that lacks them is skipped.
The checker and that program are compiled here, in a temporary folder.
"""
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import types
import unittest
from pathlib import Path

import machine
import program
import runtime
import steps
import workflow

REPOSITORY = Path(__file__).resolve().parent.parent
TOOLCHAIN = Path(os.environ.get("MHC_TOOLCHAIN", "~/.local/share/mhc-toolchain")).expanduser()
GXX = TOOLCHAIN / "bin" / "g++"
HAVE_TOOLS = GXX.is_file() and shutil.which("bwrap") is not None

# Small graphs and their answers: (text, the correct output, wrong outputs with why).
PATHS = "p sp 4 4\nn 1\na 1 2 -1\na 2 3 2\na 1 3 5\na 3 3 0\n"  # node 4 is not reachable
NEGATIVE = "p sp 3 3\nn 1\na 1 2 1\na 2 3 -2\na 3 2 1\n"     # 2 -> 3 -> 2 has length -1
ZERO = "p sp 3 3\nn 1\na 1 2 1\na 2 3 -1\na 3 2 1\n"         # 2 -> 3 -> 2 has length 0


def compile_cpp(source, target, *flags):
    subprocess.run([str(GXX), "-O2", "-std=c++17", *flags, "-o", str(target), str(source)],
                   check=True)


@unittest.skipUnless(HAVE_TOOLS, "needs bubblewrap and the toolchain (toolchain/install.sh)")
class CheckerTests(unittest.TestCase):
    """The checker accepts an answer exactly when it proves itself."""

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp(prefix="mhc-check-"))
        cls.check = cls.folder / "check"
        compile_cpp(REPOSITORY / "datasets" / "negsssp" / "check.cpp", cls.check)
        cls.bellman_ford = cls.folder / "solver"
        compile_cpp(REPOSITORY / "ui" / "demo" / "program" / "solver.cpp", cls.bellman_ford)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def verdict(self, graph, output):
        (self.folder / "g.sp").write_text(graph)
        (self.folder / "out.txt").write_text(output)
        return program.check(self.check, self.folder / "g.sp", self.folder / "out.txt")

    def test_distances_are_accepted_only_when_exact(self):
        self.assertTrue(self.verdict(PATHS, "distances\n0\n-1\n1\ninf\n")["correct"])
        cases = {
            "distances\n0\n-1\n5\ninf\n": "would lower",          # arc 2->3 lowers node 3
            "distances\n0\n-1\n0\ninf\n": "below its distance",  # no path is that short
            "distances\n0\n-1\n1\n7\n": "not reachable",
            "distances\n0\n-1\ninf\ninf\n": "reachable but",
            "distances\n1\n-1\n1\ninf\n": "source",
            "distances\n0\n-1\n1\n": "fewer than N",
            "distances\n0\n-1\n1\ninf\n9\n": "more than N",
            "distances\n0\n-1\none\ninf\n": "neither an integer",
            "": "starts neither",
        }
        for output, words in cases.items():
            found = self.verdict(PATHS, output)
            self.assertFalse(found["correct"], output)
            self.assertIn(words, found["reason"], output)

    def test_a_negative_cycle_must_be_one(self):
        self.assertTrue(self.verdict(NEGATIVE, "negative-cycle\n2 3\n")["correct"])
        self.assertTrue(self.verdict(NEGATIVE, "negative-cycle\n3 2\n")["correct"])
        self.assertEqual(self.verdict(NEGATIVE, "negative-cycle\n2 3\n")["cycle_length"], -1)
        for output, words in {"negative-cycle\n2\n": "no arc 2->2",
                              "negative-cycle\n2 3 2\n": "twice",
                              "negative-cycle\n": "no nodes",
                              "distances\n0\n1\n-1\n": "would lower"}.items():
            found = self.verdict(NEGATIVE, output)
            self.assertFalse(found["correct"], output)
            self.assertIn(words, found["reason"], output)
        # A zero cycle is no negative cycle; the distances are the answer.
        self.assertFalse(self.verdict(ZERO, "negative-cycle\n2 3\n")["correct"])
        self.assertTrue(self.verdict(ZERO, "distances\n0\n1\n0\n")["correct"])

    def test_a_verdict_that_quotes_bytes_that_are_not_utf8_is_a_wrong_answer(self):
        (self.folder / "g.sp").write_text(PATHS)
        # (not a pause: the reason quotes the token, which is not UTF-8, or holds U+2028, a line
        # end to Python; the checker prints such bytes as '?')
        for token in (b"\xff\x80", "x y".encode()):
            (self.folder / "out.txt").write_bytes(b"distances\n0\n" + token + b"\n1\ninf\n")
            done = subprocess.run([str(self.check), str(self.folder / "g.sp"), str(self.folder / "out.txt")],
                                  capture_output=True, check=True)
            self.assertTrue(done.stdout.isascii(), done.stdout)
            found = program.check(self.check, self.folder / "g.sp", self.folder / "out.txt")
            self.assertFalse(found["correct"], token)
            self.assertIn("neither an integer", found["reason"], token)

    def test_bellman_ford_solves_the_small_graphs(self):
        for graph in (PATHS, NEGATIVE, ZERO):
            (self.folder / "g.sp").write_text(graph)
            subprocess.run([str(self.bellman_ford), str(self.folder / "g.sp"), str(self.folder / "out.txt")],
                           check=True)
            found = program.check(self.check, self.folder / "g.sp", self.folder / "out.txt")
            self.assertTrue(found["correct"], (graph, found))

    def test_bellman_ford_solves_the_small_instances(self):
        data = REPOSITORY / "data"
        for name in ("bad-gor-1e4-1", "planted-long-1e4-1", "planted-zero-1e4-2", "rand-nc-1e4-1",
                     "grid-nhard-1e4-1", "aug-rd-1e4-1"):
            graph = data / f"{name}.sp"
            if not graph.is_file():
                self.skipTest("data/*.sp are not built (datasets/negsssp/build.py)")
            subprocess.run([str(self.bellman_ford), str(graph), str(self.folder / "out.txt")], check=True)
            found = program.check(self.check, graph, self.folder / "out.txt")
            self.assertTrue(found["correct"], (name, found))


@unittest.skipUnless(HAVE_TOOLS, "needs bubblewrap and the toolchain (toolchain/install.sh)")
class LaunchTests(unittest.TestCase):
    """launch_timed.py in the sandbox: what it times, what it stops, what the program sees."""

    def setUp(self):
        self.folder = Path(tempfile.mkdtemp(prefix="mhc-launch-"))
        self.work, self.logs = self.folder / "work", self.folder / "logs"
        self.work.mkdir()
        self.logs.mkdir()
        self.core = sorted(os.sched_getaffinity(0))[-1]

    def tearDown(self):
        shutil.rmtree(self.folder, ignore_errors=True)

    def launch(self, script, timeout=60, **more):
        report = program.launch(["/bin/sh", "-c", script], self.work, {"PATH": "/usr/bin:/bin"},
                                [], [self.work, self.logs], cpus=[self.core], timeout=timeout,
                                memory_bytes=0, file_bytes=more.get("file_bytes", 0),
                                stdout=self.logs / "out", stderr=self.logs / "err",
                                warmup=more.get("warmup"))
        return report, (self.logs / "out").read_text(), (self.logs / "err").read_text()

    def test_the_warm_up_is_not_timed(self):
        # A target no core reaches: the warm-up spins its whole half second, none of it timed.
        report, _, _ = self.launch("true", warmup={"mhz": 10 ** 6, "max_seconds": 0.5})
        self.assertEqual(report["exit_code"], 0)
        self.assertGreaterEqual(report["warmup_seconds"], 0.5)
        self.assertLess(report["user_seconds"] + report["sys_seconds"], 0.2)
        self.assertLess(report["wall_seconds"], 0.3)
        self.assertEqual(report["processes"], 1)  # the warm-up's helpers are not the program's
        cpufreq = Path(f"/sys/devices/system/cpu/cpu{self.core}/cpufreq/scaling_cur_freq")
        if cpufreq.is_file():
            self.assertGreater(report["warmup_mhz"], 0)
            # A target every busy core reaches: the warm-up ends early.
            report, _, _ = self.launch("true", warmup={"mhz": 100, "max_seconds": 5})
            self.assertLess(report["warmup_seconds"], 1)
        report, _, _ = self.launch("true")
        self.assertNotIn("warmup_seconds", report)

    def test_the_automatic_warm_up_waits_for_the_clock_to_stop_rising(self):
        report, _, _ = self.launch("true", warmup={"mhz": "auto", "max_seconds": 2})
        self.assertEqual(report["exit_code"], 0)
        cpufreq = Path(f"/sys/devices/system/cpu/cpu{self.core}/cpufreq/scaling_cur_freq")
        if not cpufreq.is_file():
            self.assertEqual(report["warmup_seconds"], 0)  # nothing to read: no warm-up
            return
        self.assertLess(report["warmup_seconds"], 1.5)
        base = program.base_clock_khz(self.core)
        if base:
            self.assertGreater(report["warmup_mhz"] * 1000, base)

    def test_the_time_covers_work_left_to_a_background_process(self):
        report, _, _ = self.launch("(sleep 0.6; echo late > late.txt) & echo started")
        self.assertGreaterEqual(report["wall_seconds"], 0.6)
        self.assertEqual(report["exit_code"], 0)
        self.assertEqual(report["processes"], 2)
        self.assertEqual((self.work / "late.txt").read_text(), "late\n")

    def test_the_time_limit_stops_the_whole_tree(self):
        report, _, _ = self.launch("sleep 30 & sleep 30", timeout=1)
        self.assertTrue(report["timed_out"])
        self.assertLess(report["wall_seconds"], 5)
        self.assertEqual(report["signal"], 9)

    def test_the_program_sees_its_core_no_network_no_secrets_and_little_of_the_host(self):
        os.environ["MHC_TEST_SECRET"] = "do-not-show"
        try:
            script = ("grep Cpus_allowed_list /proc/self/status; cat /proc/1/environ /proc/2/environ"
                      " | tr '\\0' ' '; echo; ls " + str(REPOSITORY / "workflows") + " 2>&1; "
                      "python3 -c \"import socket; socket.create_connection(('1.1.1.1', 80), 3)\" "
                      "2>&1 | tail -1")
            report, out, _ = self.launch(script)
        finally:
            del os.environ["MHC_TEST_SECRET"]
        self.assertIn(f"Cpus_allowed_list:\t{self.core}", out)
        self.assertNotIn("do-not-show", out)
        self.assertIn("No such file or directory", out)  # the repository is not there (only the
        # launcher, runner/launch_timed.py, is)
        self.assertIn("unreachable", out)

    def test_an_output_past_the_file_limit_stops_the_program(self):
        report, _, _ = self.launch("head -c 3000000 /dev/zero > big", file_bytes=1 << 20)
        self.assertNotEqual(report["exit_code"], 0)
        self.assertLessEqual((self.work / "big").stat().st_size, 1 << 20)


@unittest.skipUnless(HAVE_TOOLS, "needs bubblewrap and the toolchain (toolchain/install.sh)")
class ExecuteTests(unittest.TestCase):
    """execute(): what a run sees of its instance, and what the runner reads of what it left."""

    @classmethod
    def setUpClass(cls):
        cls.folder = Path(tempfile.mkdtemp(prefix="mhc-execute-"))
        cls.check = cls.folder / "check"
        compile_cpp(REPOSITORY / "datasets" / "negsssp" / "check.cpp", cls.check)
        cls.workflow, _ = workflow.load(REPOSITORY / "workflows" / "workflow.yaml")
        cls.instance = cls.folder / "instance-with-a-telling-name.sp"
        cls.instance.write_text(PATHS)
        cls.secret = cls.folder / "host-file.txt"  # outside the sandbox
        cls.secret.write_text("a host file the program cannot read\n")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.folder, ignore_errors=True)

    def execute(self, body, more_env=None, reporting=None):
        """Run a shell script as the program (`$2` is its output), checked: (record, try folder)."""
        base = Path(tempfile.mkdtemp(dir=self.folder))
        (base / "program").mkdir()
        (base / "try").mkdir()
        solver = base / "program" / "solver"
        solver.write_text("#!/bin/sh\n" + body)
        solver.chmod(0o755)
        context = types.SimpleNamespace(workflow=self.workflow, cancel_event=threading.Event())
        record = program.execute(context, program.settings(self.workflow), base / "try", solver,
                                 self.instance, 60, 0, 1, self.check, False, more_env, reporting)
        return record, base / "try"

    def test_the_timing_report_and_env_reach_the_record(self):
        answer = "printf 'distances\\n0\\n-1\\n1\\ninf\\n' > \"$2\"\n"
        record, _ = self.execute(answer + 'printf \'{"solve_cpu_seconds": 0.25, "who": "%s"}\' '
                                 '"$WHO" > "$MCM_TIMING"\n', {"WHO": "the step"}, "MCM_TIMING")
        self.assertTrue(record["correct"], record)
        self.assertEqual(record["report"], {"solve_cpu_seconds": 0.25, "who": "the step"})
        self.assertIsNone(record["report_error"])
        for body, why in (("", "wrote no timing report"), ('echo nope > "$MCM_TIMING"\n', "not JSON"),
                          ('echo [1] > "$MCM_TIMING"\n', "not a JSON object"),
                          (f'ln -s {self.secret} "$MCM_TIMING"\n', "wrote no timing report")):
            record, _ = self.execute(answer + body, reporting="MCM_TIMING")
            self.assertIsNone(record["report"], body)
            self.assertIn(why, record["report_error"], body)
        record, _ = self.execute(answer)
        self.assertNotIn("report", record)

    def test_the_mounts_do_not_name_the_instance(self):
        record, folder = self.execute("cat /proc/self/mountinfo >&2\n"
                                      "printf 'distances\\n0\\n-1\\n1\\ninf\\n' > \"$2\"\n")
        self.assertTrue(record["correct"], record)
        mounts = (folder / "stderr.txt").read_text()
        self.assertIn("/input/graph.sp", mounts)
        self.assertNotIn("telling-name", mounts)

    def test_a_link_or_fifo_where_the_output_belongs_is_a_wrong_answer_and_is_not_read(self):
        for body in (f"ln -s {self.secret} \"$2\"\n", "mkfifo \"$2\"\n"):
            record, folder = self.execute(body)
            self.assertEqual(record["status"], "ok", body)
            self.assertFalse(record["correct"], body)
            self.assertIn("not a regular file", record["verdict"]["reason"], body)
            self.assertIsNone(record["output_bytes"], body)
            self.assertFalse((folder / "output_head.txt").exists(), body)

    def test_a_log_replaced_by_a_link_is_not_read(self):
        record, folder = self.execute("log=$(readlink /proc/self/fd/2); rm -f \"$log\"\n"
                                      f"ln -s {self.secret} \"$log\"\n"
                                      "printf 'distances\\n0\\n-1\\n1\\ninf\\n' > \"$2\"\n")
        self.assertTrue(record["correct"], record)
        self.assertNotIn("host file", (folder / "stderr.txt").read_text())

    def test_keep_and_write_json_follow_no_link(self):
        work, target = self.folder / "session", self.folder / "kept"
        work.mkdir()
        target.mkdir()
        (work / "rationale.md").symlink_to(self.secret)
        steps.keep_entry(work / "rationale.md", target / "rationale.md")
        self.assertFalse(os.path.lexists(target / "rationale.md"))
        (work / "inputs.json.tmp").symlink_to(self.secret)
        runtime.write_json(work / "inputs.json", {"step": "proposal"})
        self.assertEqual(json.loads((work / "inputs.json").read_text()), {"step": "proposal"})
        self.assertEqual(self.secret.read_text(), "a host file the program cannot read\n")


@unittest.skipUnless(HAVE_TOOLS and (TOOLCHAIN / "libprofiler.so").exists(),
                     "needs the toolchain with gperftools (toolchain/install.sh)")
class ProfileTests(unittest.TestCase):
    """A gperftools profile, read and symbolized: functions, inlined ones, lines and paths."""

    def test_the_hot_function_and_its_line_are_named(self):
        folder = Path(tempfile.mkdtemp(prefix="mhc-profile-"))
        try:
            (folder / "hot.cpp").write_text(
                "#include <cstdio>\n#include <cstdint>\n"
                "__attribute__((noinline)) uint64_t hot(uint64_t n) {\n"
                "  uint64_t s = 0;\n"
                "  for (uint64_t i = 0; i < n; i++) s += i * i % 7;\n"
                "  return s;\n}\n"
                "int main(int, char** argv) { std::FILE* f = std::fopen(argv[2], \"w\");\n"
                "  std::fprintf(f, \"%lu\\n\", (unsigned long)hot(1500000000)); return 0; }\n")
            compile_cpp(folder / "hot.cpp", folder / "hot", "-g")
            (folder / "work").mkdir()
            (folder / "logs").mkdir()
            env = {"PATH": "/usr/bin:/bin", "LD_PRELOAD": str((TOOLCHAIN / "libprofiler.so").resolve()),
                   "CPUPROFILE": str(folder / "logs" / "cpu.prof"),
                   "TCMALLOC_STACKTRACE_METHOD": "libunwind"}
            report = program.launch([folder / "hot", folder / "hot.cpp", folder / "work" / "out"],
                                    folder / "work", env, [TOOLCHAIN.resolve(), folder],
                                    [folder / "work", folder / "logs"], cpus=None, timeout=120,
                                    memory_bytes=0, file_bytes=0, stdout=folder / "logs" / "o",
                                    stderr=folder / "logs" / "e")
            self.assertEqual(report["exit_code"], 0)
            found = program.gperftools_profile(folder / "logs" / "cpu.prof", folder / "hot",
                                               str(TOOLCHAIN / "bin" / "addr2line"))
            self.assertTrue(found["ok"], found)
            self.assertGreater(found["samples"], 20)
            self.assertTrue(found["self"][0]["function"].startswith("hot("), found["self"][:3])
            self.assertGreater(found["self"][0]["share"], 0.8)
            self.assertTrue(found["self"][0]["where"].startswith("hot.cpp:"), found["self"][0])
            self.assertTrue(any(row["path"].startswith("main > hot") for row in found["paths"]),
                            found["paths"][:3])
            text = program.profile_text(found, folder / "hot")
            self.assertIn("Self time by function", text)
            self.assertIn("hot.cpp:", text)
        finally:
            shutil.rmtree(folder, ignore_errors=True)

    def test_a_missing_profile_says_why(self):
        found = program.gperftools_profile(Path("/nonexistent/cpu.prof"), Path("/bin/true"), "addr2line")
        self.assertFalse(found["ok"])
        self.assertIn("left no profile", program.profile_text(found, Path("/bin/true")))


class SummaryTests(unittest.TestCase):
    """The summary's geomean, alone and per group."""

    def test_geomean(self):
        items = [{"r": {"x": value, "g": group}} for value, group in
                 ((1.0, "a"), (4.0, "a"), (9.0, "b"), (None, "b"))]
        found = steps.aggregate({"all": {"geomean": "r.x"},
                                 "per": {"geomean": "r.x", "per": "r.g"},
                                 "by": {"geomean": "r.x", "by": "r.g"}}, items)
        self.assertAlmostEqual(found["all"], (1 * 4 * 9) ** (1 / 3), places=3)
        self.assertAlmostEqual(found["per"], (2.0 * 9.0) ** 0.5, places=3)
        self.assertEqual(found["by"], {"a": 2.0, "b": 9.0})
        with self.assertRaises(Exception):
            steps.aggregate({"bad": {"geomean": "r.x"}}, [{"r": {"x": 0}}])


if __name__ == "__main__":
    unittest.main()


class LockstepTests(unittest.TestCase):
    """for_each's lockstep: fixed groups of `parallel` items, one group after another."""

    def test_a_group_starts_when_the_one_before_it_has_ended(self):
        folder = Path(tempfile.mkdtemp(prefix="mhc-lockstep-"))
        self.addCleanup(shutil.rmtree, folder, ignore_errors=True)
        loaded, _ = workflow.load(REPOSITORY / "workflows" / "workflow.yaml")
        context = types.SimpleNamespace(place=types.SimpleNamespace(folder=folder),
                                        workflow=loaded, scope=lambda step: {})
        spans, lock = {}, threading.Lock()
        durations = [0.3, 0.1, 0.2, 0.05, 0.3, 0.1, 0.2]

        def fake_run_item(step, context, entry, as_name, cancel, limiter=None):
            index = entry[0]
            start = time.monotonic()
            time.sleep(durations[index])
            with lock:
                spans[index] = (start, time.monotonic())
            return ("done", None)

        entries = [(index, f"item-{index}", f"item {index}") for index in range(len(durations))]
        original = steps.run_item
        steps.run_item = fake_run_item
        try:
            steps.run_items({"parallel": 3, "lockstep": True}, context, entries, "item")
        finally:
            steps.run_item = original
        groups = [[0, 1, 2], [3, 4, 5], [6]]
        for before, after in zip(groups, groups[1:]):
            self.assertGreaterEqual(min(spans[i][0] for i in after),
                                    max(spans[i][1] for i in before))
        # the items of a group run at the same time
        self.assertLess(max(spans[i][0] for i in groups[0]), min(spans[i][1] for i in groups[0]))


class MachineWatchTests(unittest.TestCase):
    """machine.py: everything else's busy cores from cgroup samples, and the hold."""

    def watch(self):
        found = machine.Watch()
        found.started, found.own, found.error = True, Path("/nonexistent"), None
        return found

    def test_everything_else_is_the_machine_less_the_runner(self):
        found = self.watch()
        # 10 s in which the machine used 30 core-seconds and the runner 4: 2.6 cores
        found.samples.extend([(100.0, 0, 0), (105.0, 15_000_000, 2_000_000),
                              (110.0, 30_000_000, 4_000_000)])
        self.assertAlmostEqual(found.others(100.0, 110.0), 2.6)
        self.assertAlmostEqual(found.others(101.0, 104.0), 2.6)  # the samples around the span
        self.assertIsNone(machine.Watch().others(0, 1))

    def test_the_sampler_starts_and_measures_this_machine(self):
        found = machine.Watch()
        if not found.start():
            self.skipTest(found.error)
        start = time.monotonic()
        time.sleep(2.2)
        busy = found.others(start, time.monotonic())
        self.assertIsNotNone(busy)
        self.assertGreaterEqual(busy, 0)
        self.assertLess(busy, os.cpu_count() + 1)

    def test_no_limit_no_hold_and_a_busy_machine_holds_until_it_is_calm(self):
        found = self.watch()
        self.assertEqual(found.hold({}), 0.0)
        now = time.monotonic()
        # 6 cores busy over the last 40 s, against a limit of 2: a hold, which ends once the
        # machine has been calm (1 core) for calm_seconds
        found.samples.extend([(now - 40, 0, 0), (now, 240_000_000, 0)])
        stop = threading.Event()

        def calm():
            machine_usec, at = 240_000_000, now
            while not stop.is_set():
                time.sleep(0.25)
                at, machine_usec = time.monotonic(), machine_usec + 250_000
                with found.lock:
                    found.samples.append((at, machine_usec, 0))

        feeder = threading.Thread(target=calm, daemon=True)
        feeder.start()
        try:
            held = found.hold({"machine_watch": {"hold_above_cores": 2, "window_seconds": 30,
                                                 "calm_seconds": 1}})
        finally:
            stop.set()
            feeder.join()
        self.assertGreaterEqual(held, 1)


class PassFormulaTests(unittest.TestCase):
    """repeat()'s passes and shuffle(): a fixed order of an evaluation's runs."""

    def test_passes_and_a_fixed_shuffle(self):
        items = [{"id": name} for name in "abcdef"]
        each = workflow.formula('repeat(it, 2, "c")', {"it": items})
        self.assertEqual([item["id"] for item in each][:3], ["a-c1", "a-c2", "b-c1"])
        passes = workflow.formula('repeat(it, 2, "c", "passes")', {"it": items})
        self.assertEqual([item["id"] for item in passes][:7],
                         ["a-c1", "b-c1", "c-c1", "d-c1", "e-c1", "f-c1", "a-c2"])
        self.assertEqual([item["rep"] for item in passes], [1] * 6 + [2] * 6)
        once = workflow.formula("shuffle(it, 1)", {"it": items})
        self.assertEqual(once, workflow.formula("shuffle(it, 1)", {"it": list(reversed(items))}))
        self.assertEqual(sorted(item["id"] for item in once), list("abcdef"))
        self.assertNotEqual(once, workflow.formula("shuffle(it, 2)", {"it": items}))
        self.assertEqual(workflow.formula("text(7, 2)", {}), "07")

    def test_a_summary_line_keeps_the_digits_it_is_given(self):
        items = [{"t": 0.000123456789, "g": "a"}, {"t": 0.000987654321, "g": "a"},
                 {"t": 0.0005, "g": "b"}]
        found = steps.aggregate({
            "coarse": {"geomean": "t", "per": "g"},
            "fine": {"geomean": "t", "per": "g", "digits": 9},
            "by": {"mean": "t", "by": "g", "digits": 9},
            "total": {"sum": "t", "digits": 6},
        }, items)
        self.assertEqual(found["coarse"], 0.0004)
        self.assertEqual(found["fine"], 0.000417845)
        self.assertEqual(found["by"], {"a": 0.000555556, "b": 0.0005})
        self.assertEqual(found["total"], 0.001611)
