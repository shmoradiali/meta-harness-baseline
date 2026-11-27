"""The code search's evaluator: a candidate program is built once a round, then run on each
instance, timed, checked and profiled (README.md, "A round"). Two step kinds:

    build        program: F (the frozen candidate folder), timeout_seconds: F (0: none),
                 produces: the file the build must make (default solver), env: {NAME: F} (more
                 environment variables for build.sh), reads: [F] (more folders it may read)
    run_program  program: F (the build's folder), executable: (default solver), input: F (the
                 instance file), limits: {timeout_seconds, memory_gib} (0: none), cpus: F (cores,
                 default 1), check: F (the checker program; none: no check), profile: F (true: a
                 profiled run instead of a timed one), env: {NAME: F} (more environment
                 variables for the program), timing_report: NAME (below)

timing_report names an environment variable that the run gets, set to a file the program may
write: a report of its own timing (one JSON object, at most 64 KiB), such as a driver that times
only the algorithm's part of the run writes. The run's outputs give it as report (none
without one) and report_error (why there is none, or none). The workflow's formulas decide what
it counts for.

Both run in a bubblewrap sandbox: no network, the system's /usr and /etc and the tool roots
(runner.program.tool_roots) read-only, the program folder read-only for a run (writable for a
build), the instance read-only under a neutral name (/input/graph.sp, mounted from a copy in the
run's scratch folder, so that not even /proc/self/mountinfo names the instance), a fresh working
folder on a local disk (runner.program.scratch) and nothing else of the host. What a run leaves
where its output, logs and profile belong is read only when it is a regular file (never through
a link the program made, nor from a FIFO). launch_timed.py runs the program inside it: it pins
it to its cores (a pool of the machine's cores, runner.program.cpus, one run per core at a
time), holds it while the rest of the machine is busy (runner.program.machine_watch, machine.py),
first keeps the cores busy until they run at speed (runner.program.warmup_mhz, untimed),
times it from the fork to the end of the last process it started, and sums the CPU time of all
of them. A run that used more CPU time than its cores give (cpus_exceeded) broke the
rules.

The program is run as `<program>/<executable> /input/graph.sp <output>`; the checker (trusted,
outside the sandbox) as `<check> <input> <output>`, and prints one JSON object with "correct". The output is
kept only as its first bytes (output_head.txt).

A profiled run (profile: true) records where the time goes: with perf (perf record, when the
kernel allows it: perf_event_paranoid <= 2) or else gperftools' CPU profiler (preloaded; it needs
no privilege), at runner.program.profile_frequency samples per second of CPU time, symbolized with
addr2line (inlined functions apart, with source lines). profile.json holds the shares by function
(self and total), by source line and by call path; profile.txt the same as a table.
"""
import bisect
import json
import os
import shutil
import stat
import struct
import subprocess
import sys
import threading
import time
from collections import Counter
from pathlib import Path

import engine
import machine
import runtime
import steps
from workflow import formula

LAUNCHER = Path(__file__).resolve().parent / "launch_timed.py"
INPUT_PATH = "/input/graph"  # where a run sees its instance (with the instance's suffix)
SYSTEM_FOLDERS = ("usr", "etc", "bin", "sbin", "lib", "lib32", "lib64", "libx32")
FINAL = ("ok", "limit", "crash", "failed")  # a try with one of these in result.json is finished
LOG_TAIL_BYTES = 20_000
CHECK_TIMEOUT_SECONDS = 1800
PROFILE_ROWS = 40
REPORT_MAX_BYTES = 64 * 1024


# --- Settings ---------------------------------------------------------------------------------------

def settings(workflow):
    """runner.program with its defaults (workflow.RUNNER_KEYS["program"])."""
    return engine.runner_value(workflow, "program") or {}


def tool_roots(workflow):
    """The tool roots that exist, resolved."""
    roots = []
    for root in settings(workflow).get("tool_roots") or []:
        path = Path(os.path.expanduser(str(root)))
        if path.exists():
            roots.append(path.resolve())
    return roots


def scratch_root(workflow):
    root = Path(os.path.expanduser(str(settings(workflow).get("scratch") or "/tmp")))
    folder = root / f"mhc-scratch-{os.getuid()}"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def program_path(workflow):
    """The PATH of a build or a run: each tool root's bin/, then the system's."""
    found = [str(root / "bin") for root in tool_roots(workflow) if (root / "bin").is_dir()]
    return ":".join([*found, "/usr/local/bin", "/usr/bin", "/bin"])


# --- The cores ------------------------------------------------------------------------------------

class CorePool:
    """The cores runs are pinned to (runner.program.cpus): one run per core at a time."""

    def __init__(self):
        self.condition = threading.Condition()
        self.cores = None
        self.busy = set()

    def configure(self, wanted):
        with self.condition:
            if self.cores is not None:
                return
            usable = sorted(os.sched_getaffinity(0))
            if isinstance(wanted, list) and wanted:
                cores = [core for core in wanted if core in usable]
            else:
                # auto: every core this process may use but the first two (the system, the runner)
                cores = usable[2:] if len(usable) > 2 else usable
            self.cores = cores or usable

    def take(self, count, cancel=None):
        count = max(1, min(count, len(self.cores)))
        with self.condition:
            while True:
                free = [core for core in self.cores if core not in self.busy]
                if len(free) >= count:
                    taken = free[:count]
                    self.busy.update(taken)
                    return taken
                if cancel is not None and cancel.is_set() or runtime.INTERRUPT.is_set():
                    return None
                self.condition.wait(0.5)

    def give(self, cores):
        with self.condition:
            self.busy.difference_update(cores or [])
            self.condition.notify_all()


CORES = CorePool()


def warmup_settings(config):
    """The warm-up of a run's core before it starts (launch_timed.py): runner.program.warmup_mhz
    (auto, the default: until the clock has risen above the core's base clock and stopped rising;
    a number: until it reaches that many MHz; 0: none) and warmup_seconds (default 1, the longest
    it may take)."""
    mhz = config.get("warmup_mhz", "auto")
    if mhz != "auto":
        mhz = number(mhz, "warmup_mhz")
    seconds = number(config.get("warmup_seconds", 1), "warmup_seconds")
    return {"mhz": mhz, "max_seconds": seconds} if mhz and seconds else None


def base_clock_khz(core):
    """A core's base (non-turbo) clock in kHz, from cpufreq (base_frequency, which intel_pstate
    gives; else the middle of cpuinfo_min_freq and cpuinfo_max_freq); 0 if there is none."""
    folder = Path(f"/sys/devices/system/cpu/cpu{core}/cpufreq")
    try:
        return int((folder / "base_frequency").read_text())
    except (OSError, ValueError):
        pass
    try:
        return (int((folder / "cpuinfo_min_freq").read_text())
                + int((folder / "cpuinfo_max_freq").read_text())) // 2
    except (OSError, ValueError):
        return 0


# --- The sandbox ----------------------------------------------------------------------------------

def bwrap():
    found = shutil.which("bwrap")
    if not found:
        raise steps.Blocked("bwrap (bubblewrap) is not on PATH: programs cannot be run")
    return found


def sandbox_words(read, write, network=False, mounts=()):
    """bwrap's words for a sandbox that sees the system's folders and `read` read-only, `write`
    writable, each (host path, path inside) of `mounts` read-only at its path inside, a private
    /tmp, /proc and /dev, and no network unless `network`."""
    # --clearenv: the runner's environment (API keys among it) stays outside; the program could
    # read the launcher's from /proc otherwise.
    words = [bwrap(), "--die-with-parent", "--new-session", "--clearenv",
             "--setenv", "PATH", "/usr/bin:/bin", "--unshare-user", "--unshare-ipc",
             "--unshare-pid", "--unshare-uts", "--unshare-cgroup-try"]
    if not network:
        words.append("--unshare-net")
    for entry in sorted(os.listdir("/")):
        path = "/" + entry
        if entry not in SYSTEM_FOLDERS:
            continue
        if os.path.islink(path):
            words += ["--symlink", os.readlink(path), path]
        elif os.path.isdir(path):
            words += ["--ro-bind", path, path]
    words += ["--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp"]
    for path in read:
        words += ["--ro-bind", str(path), str(path)]
    for path in write:
        words += ["--bind", str(path), str(path)]
    for host, inside in mounts:
        words += ["--ro-bind", str(host), str(inside)]
    return words


def launch(argv, cwd, env, read, write, *, cpus, timeout, memory_bytes, file_bytes, stdout,
           stderr, network=False, cancel=None, mounts=(), warmup=None):
    """`argv` in the sandbox under launch_timed.py: its report (launch_timed.py), or a report with
    "stopped" when a pause or a cancel stopped it. `warmup` ({mhz, max_seconds}; none: no
    warm-up) has the launcher bring `cpus` up to speed first; their cpufreq files are bound
    read-only into the sandbox for it."""
    reader, writer = os.pipe()
    request = {"argv": [str(word) for word in argv], "cwd": str(cwd), "env": env,
               "cpus": cpus, "timeout": timeout, "memory_bytes": memory_bytes,
               "file_bytes": file_bytes, "stdout": str(stdout), "stderr": str(stderr),
               "report_fd": writer}
    if warmup and cpus:
        files = [Path(f"/sys/devices/system/cpu/cpu{core}/cpufreq/scaling_cur_freq") for core in cpus]
        files = [path for path in files if path.is_file()]
        request["warmup"] = {**warmup, "files": [str(path) for path in files],
                             "floor_khz": max(base_clock_khz(core) for core in cpus)}
        read = [*read, *files]
    python = os.path.realpath(sys.executable)
    words = [*sandbox_words([*read, LAUNCHER, Path(python).parent], write, network, mounts),
             "--", python, "-I", "-S", str(LAUNCHER), json.dumps(request)]
    # bwrap itself (the namespace's PID 1, whose /proc/1/environ the program can read) gets no
    # more of the runner's environment than the program does.
    process = subprocess.Popen(words, pass_fds=(writer,), stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                               start_new_session=True, env={"PATH": "/usr/bin:/bin"})
    os.close(writer)
    chunks = []
    collector = threading.Thread(target=lambda: chunks.append(os.read(reader, 1 << 20) or b""),
                                 daemon=True)
    collector.start()
    deadline = time.monotonic() + timeout + 60 if timeout else None
    stopped = None
    while process.poll() is None:
        if runtime.INTERRUPT.is_set():
            stopped = "paused"
        elif cancel is not None and cancel.is_set():
            stopped = "cancelled"
        elif deadline is not None and time.monotonic() > deadline:
            stopped = "the launcher did not stop the program at its time limit"
        if stopped:
            try:
                os.killpg(process.pid, 9)
            except ProcessLookupError:
                pass
            process.wait()
            break
        time.sleep(0.05)
    collector.join(5)
    os.close(reader)
    with process.stderr:
        errors = process.stderr.read().decode(errors="replace")
    if stopped:
        return {"stopped": stopped}
    data = b"".join(chunks)
    try:
        return json.loads(data.decode())
    except ValueError:
        raise steps.Blocked(f"the sandbox gave no report (exit {process.returncode}): "
                            f"{errors.strip()[-500:] or 'no message'}") from None


def open_regular(path):
    """A binary reader of `path` when it is a regular file, else None: a program's output, logs
    and profile are read outside its sandbox, where a link it left would lead to a host file and
    a FIFO would block (O_NOFOLLOW, O_NONBLOCK, then fstat)."""
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        regular = stat.S_ISREG(os.fstat(descriptor).st_mode)
    except OSError:
        regular = False
    if not regular:
        os.close(descriptor)
        return None
    return os.fdopen(descriptor, "rb")


def is_regular(path):
    """Whether `path` is a regular file itself (not a link to one)."""
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def tail(path, size=LOG_TAIL_BYTES):
    """The last `size` bytes of a file as text ('' when there is none, or it is not a regular
    file)."""
    stream = open_regular(path)
    if stream is None:
        return ""
    try:
        with stream:
            stream.seek(0, os.SEEK_END)
            length = stream.tell()
            stream.seek(max(0, length - size))
            data = stream.read()
    except OSError:
        return ""
    text = data.decode("utf-8", errors="replace")
    return (f"[... {length - size} bytes before]\n" if length > size else "") + text


def head(path, size):
    stream = open_regular(path)
    if stream is None:
        return ""
    try:
        with stream:
            return stream.read(size).decode("utf-8", errors="replace")
    except OSError:
        return ""


# --- Tries ----------------------------------------------------------------------------------------

def current_try(parent, name):
    """(folder, finished record or None): the latest try when it finished, else a new one (an
    unfinished try stays for audit)."""
    tries = steps.numbered(parent, name)
    if tries:
        record = steps.read_json_file(tries[-1] / "result.json")
        if isinstance(record, dict) and record.get("status") in FINAL:
            return tries[-1], record
    folder = steps.next_folder(parent, name)
    folder.mkdir(parents=True)
    return folder, None


def interrupted(report):
    """Raise for a run that a pause or a cancel stopped: Continue runs it again."""
    if report.get("stopped") == "paused":
        reason = runtime.INTERRUPT.reason() or {}
        raise runtime.Interruption(reason.get("kind", "stopped"), reason.get("detail", ""))
    raise steps.Blocked(f"the run was stopped ({report.get('stopped')}); Continue runs it again")


def extra_env(step, scope):
    """A step's env: {NAME: formula}, each value a string."""
    found = {}
    for name, value in (step.get("env") or {}).items():
        value = formula(value, scope)
        if not isinstance(name, str) or not name or "=" in name or value is None:
            raise steps.Blocked(f"env: {name!r} is not a variable name with a value")
        found[name] = str(value)
    return found


def number(value, what, default=0):
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise steps.Blocked(f"{what} must be a number >= 0, not {value!r}")
    return value


# --- build ----------------------------------------------------------------------------------------

def build_step(step, context):
    """Copy the candidate folder and run its build.sh there, in the sandbox (network off, the
    tool roots' bin/ on PATH, at most timeout_seconds). Outputs: status (ok, or failed: the build
    failed or made no `produces`; limit: it ran out of time), folder (the built program's folder),
    seconds, error, log (the end of build.log)."""
    workflow = context.workflow
    scope = context.scope(step)
    source = steps.as_path(workflow, formula(step.get("program"), scope), f"program: {step.get('program')}")
    if not (source / "build.sh").is_file():
        raise steps.Blocked(f"{source} has no build.sh")
    timeout = number(formula(step.get("timeout_seconds", 0), scope), "timeout_seconds")
    produces = step.get("produces") or "solver"
    more_reads = []
    for entry in step.get("reads") or []:
        path = steps.as_path(workflow, formula(entry, scope), f"reads: {entry}")
        if not path.exists():
            raise steps.Blocked(f"reads: {path} does not exist")
        more_reads.append(path.resolve())
    folder, record = current_try(context.place.folder, steps.own_name(step, context))
    if record is None:
        program = folder / "program"
        shutil.copytree(source, program, symlinks=True)
        for leftover in (program / produces,):
            if leftover.exists() or leftover.is_symlink():
                leftover.unlink()  # the build must make it
        scratch = scratch_root(workflow) / f"build-{os.getpid()}-{threading.get_ident()}-{time.time_ns()}"
        home, logs = scratch / "home", scratch / "logs"
        home.mkdir(parents=True)
        logs.mkdir()
        env = {"PATH": program_path(workflow), "HOME": str(home), "TMPDIR": "/tmp",
               "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", **extra_env(step, scope)}
        runtime.note(f"  building {source} in {program}")
        try:
            report = launch(["/bin/sh", "build.sh"], program, env,
                            [*tool_roots(workflow), *more_reads], [program, home, logs], cpus=None,
                            timeout=timeout, memory_bytes=0,
                            file_bytes=0, stdout=logs / "stdout.txt", stderr=logs / "stderr.txt",
                            cancel=context.cancel_event)
            if report.get("stopped"):
                interrupted(report)
            steps.write_text(folder / "build.log", tail(logs / "stdout.txt", 200_000)
                             + tail(logs / "stderr.txt", 200_000))
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        built = program / produces
        if report["timed_out"]:
            status, error = "limit", f"the build ran past its {timeout:g} s"
        elif report["exit_code"] != 0:
            status, error = "failed", (f"build.sh exited with {report['exit_code']}"
                                       if report["exit_code"] is not None
                                       else f"build.sh was killed by signal {report['signal']}")
        elif not built.is_file() or not os.access(built, os.X_OK):
            status, error = "failed", f"build.sh made no executable {produces}"
        else:
            status, error = "ok", None
        record = {"status": status, "error": error, "seconds": round(report["wall_seconds"], 3),
                  "folder": str(program), "produces": produces, "source": str(source)}
        runtime.write_json(folder / "result.json", record)
    return {"status": record["status"], "folder": record["folder"], "seconds": record["seconds"],
            "error": record["error"], "log": tail(folder / "build.log", 4000)}


# --- run_program ----------------------------------------------------------------------------------

def run_program_step(step, context):
    """One run of the built program on one input: timed, then checked; or profiled. Outputs:
    status (ok: it exited 0 in time; limit: it ran past its time limit; crash: it exited with
    another code or a signal; failed: the build had failed, nothing ran), correct (the checker's
    verdict: true, false, or none when nothing was checked), verdict (the checker's report),
    seconds (wall-clock), user_seconds, sys_seconds, cpu_seconds, max_rss_mb, exit_code, signal,
    cpus_exceeded, cores, processes (how many ended), report and report_error (timing_report),
    error, folder, profile (a profiled run's summary, else none)."""
    workflow = context.workflow
    scope = context.scope(step)
    program = steps.as_path(workflow, formula(step.get("program"), scope), f"program: {step.get('program')}")
    executable = program / (step.get("executable") or "solver")
    source = steps.as_path(workflow, formula(step.get("input"), scope), f"input: {step.get('input')}")
    if not source.is_file():
        raise steps.Blocked(f"input: {source} is not a file")
    limits = formula(step.get("limits") or {}, scope)
    if not isinstance(limits, dict):
        raise steps.Blocked(f"limits: {step.get('limits')} is not a mapping")
    timeout = number(limits.get("timeout_seconds"), "limits.timeout_seconds")
    memory = number(limits.get("memory_gib"), "limits.memory_gib")
    cpus = int(number(formula(step.get("cpus", 1), scope), "cpus", 1)) or 1
    checker = formula(step.get("check"), scope) if step.get("check") is not None else None
    checker = steps.as_path(workflow, checker, "check") if checker else None
    profiling = bool(formula(step.get("profile", False), scope))
    more_env = extra_env(step, scope)
    reporting = step.get("timing_report")
    if reporting is not None and (not isinstance(reporting, str) or not reporting or "=" in reporting):
        raise steps.Blocked(f"timing_report: {reporting!r} is not a variable name")
    config = settings(workflow)
    folder, record = current_try(context.place.folder, steps.own_name(step, context))
    if record is None:
        if not executable.is_file():
            record = {"status": "failed", "error": f"there is no built program ({executable})"}
        else:
            record = execute(context, config, folder, executable, source, timeout, memory, cpus,
                             checker, profiling, more_env, reporting)
        runtime.write_json(folder / "result.json", record)
    return {
        "status": record["status"],
        "correct": record.get("correct"),
        "verdict": record.get("verdict"),
        "seconds": record.get("seconds"),
        "user_seconds": record.get("user_seconds"),
        "sys_seconds": record.get("sys_seconds"),
        "cpu_seconds": record.get("cpu_seconds"),
        "max_rss_mb": record.get("max_rss_mb"),
        "exit_code": record.get("exit_code"),
        "signal": record.get("signal"),
        "cpus_exceeded": record.get("cpus_exceeded", False),
        "cores": record.get("cores"),
        "processes": record.get("processes"),
        "report": record.get("report"),
        "report_error": record.get("report_error"),
        "error": record.get("error"),
        "folder": str(folder),
        "profile": record.get("profile"),
    }


def execute(context, config, folder, executable, source, timeout, memory, cpus, checker, profiling,
            more_env=None, reporting=None):
    """Run the program once (launch), then check its output or read its profile: result.json's
    record."""
    workflow = context.workflow
    CORES.configure(config.get("cpus"))
    scratch = scratch_root(workflow) / f"run-{os.getpid()}-{threading.get_ident()}-{time.time_ns()}"
    work, logs = scratch / "work", scratch / "logs"
    work.mkdir(parents=True)
    logs.mkdir()
    output = work / "output.txt"
    env = {"PATH": program_path(workflow), "HOME": str(work), "TMPDIR": "/tmp",
           "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", **(more_env or {})}
    if reporting:
        env[reporting] = str(logs / "timing.json")
    # The instance under a neutral name: a program cannot tell which one it is by its path. It is
    # mounted from a copy in the scratch folder, because /proc/self/mountinfo shows where a mount
    # comes from (the instance's own path otherwise). The copy also leaves it in the page cache.
    inside = INPUT_PATH + source.suffix
    neutral = scratch / "input" / ("graph" + source.suffix)
    argv = [executable, inside, output]
    tool = None
    if profiling:
        tool = profiler(config, workflow)
        frequency = int(config.get("profile_frequency") or 1000)
        if tool == "perf":
            argv = [shutil.which("perf"), "record", "-q", "-F", str(frequency), "-g",
                    "-o", str(logs / "perf.data"), "--", *argv]
        elif tool == "gperftools":
            # libunwind: whole call stacks (gperftools' default walks frame pointers, which
            # optimized code does not keep, and loses the callers of a leaf function).
            env.update({"LD_PRELOAD": str(gperftools_library(workflow)),
                        "CPUPROFILE": str(logs / "cpu.prof"),
                        "CPUPROFILE_FREQUENCY": str(frequency),
                        "TCMALLOC_STACKTRACE_METHOD": "libunwind"})
    try:
        neutral.parent.mkdir()
        shutil.copyfile(source, neutral)
        watch = machine.settings(config)
        limit = float(number(watch["hold_above_cores"], "machine_watch.hold_above_cores"))
        held, reruns = 0.0, 0
        while True:
            # The machine watch (machine.py): wait while everything else keeps the machine busy;
            # a run during which it did is run again.
            waited = machine.WATCH.hold(config, context.cancel_event)
            if waited is None:
                interrupted({"stopped": "paused" if runtime.INTERRUPT.is_set() else "cancelled"})
            held += waited
            cores = CORES.take(cpus, context.cancel_event)
            if cores is None:
                interrupted({"stopped": "paused" if runtime.INTERRUPT.is_set() else "cancelled"})
            try:
                report = launch(argv, work, env, [*tool_roots(workflow), executable.parent],
                                [work, logs], cpus=cores, timeout=timeout, mounts=[(neutral, inside)],
                                memory_bytes=int(memory * 2**30),
                                file_bytes=int(number(config.get("max_output_gib"), "max_output_gib") * 2**30),
                                stdout=logs / "stdout.txt", stderr=logs / "stderr.txt",
                                cancel=context.cancel_event, warmup=warmup_settings(config))
            finally:
                CORES.give(cores)
            if report.get("stopped"):
                interrupted(report)
            others = (machine.WATCH.others(*report["monotonic"])
                      if limit and machine.WATCH.error is None and report.get("monotonic") else None)
            # (a profiled run is not timed for the score: it is kept as it is)
            if (others is not None and others > limit and not report["timed_out"]
                    and not profiling and reruns < int(watch["reruns"])):
                reruns += 1
                runtime.note(f"  Machine watch: everything else kept {others:.1f} cores busy during "
                             f"{folder} (more than {limit:g}): it runs again ({reruns} of "
                             f"{int(watch['reruns'])})")
                for place in (work, logs):
                    shutil.rmtree(place, ignore_errors=True)
                    place.mkdir()
                continue
            break
        steps.write_text(folder / "stdout.txt", tail(logs / "stdout.txt"))
        steps.write_text(folder / "stderr.txt", tail(logs / "stderr.txt"))
        cpu = report["user_seconds"] + report["sys_seconds"]
        record = {
            "status": ("limit" if report["timed_out"] else "ok" if report["exit_code"] == 0
                       else "crash"),
            "seconds": round(report["wall_seconds"], 6),
            "user_seconds": round(report["user_seconds"], 6),
            "sys_seconds": round(report["sys_seconds"], 6),
            "cpu_seconds": round(cpu, 6),
            "max_rss_mb": round(report["max_rss_kb"] / 1024, 1),
            "exit_code": report["exit_code"],
            "signal": report["signal"],
            "processes": report["processes"],
            "cores": cores,
            "cpus_exceeded": cpu > len(cores) * report["wall_seconds"] * 1.1 + 0.05,
            "timeout_seconds": timeout,
            "input": str(source),
            "profiled": profiling,
            "error": None,
        }
        if "warmup_seconds" in report:
            record["warmup"] = {"seconds": report["warmup_seconds"], "mhz": report["warmup_mhz"]}
        if limit:
            # everything else's busy cores during the run (none: not measured), the runs again
            # because of it, and the seconds held before the run started
            record["machine"] = {"other_cores": None if others is None else round(others, 2),
                                 "reruns": reruns, "held_seconds": round(held, 1)}
        if record["status"] == "limit":
            record["error"] = f"the program ran past its time limit ({timeout:g} s)"
        elif record["status"] == "crash":
            record["error"] = (f"the program exited with {report['exit_code']}"
                               if report["exit_code"] is not None
                               else f"the program was killed by signal {report['signal']}")
        if reporting:
            record["report"], record["report_error"] = timing_report(logs / "timing.json")
        regular = is_regular(output)
        record["output_bytes"] = os.lstat(output).st_size if regular else None
        keep = int(config.get("keep_output_bytes") or 0)
        if keep and regular:
            steps.write_text(folder / "output_head.txt", head(output, keep))
        if profiling:
            record["profile"] = read_profile(tool, logs, executable, folder,
                                             binutil("addr2line", workflow))
        elif checker is not None and record["status"] == "ok":
            if os.path.lexists(output) and not regular:
                # A link, FIFO or folder where the output belongs: a wrong answer, which the
                # trusted checker (outside the sandbox) must not open.
                record["verdict"] = {"correct": False,
                                     "reason": "the output is not a regular file"}
            else:
                record["verdict"] = check(checker, source, output)
            record["correct"] = record["verdict"].get("correct") is True
            runtime.write_json(folder / "check.json", record["verdict"])
        return record
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def timing_report(path):
    """(the program's timing report, none) or (none, why there is none): timing_report's file,
    a regular file of one JSON object."""
    stream = open_regular(path)
    if stream is None:
        return None, "the program wrote no timing report"
    with stream:
        data = stream.read(REPORT_MAX_BYTES + 1)
    if len(data) > REPORT_MAX_BYTES:
        return None, f"the timing report is larger than {REPORT_MAX_BYTES} bytes"
    try:
        found = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None, "the timing report is not JSON"
    if not isinstance(found, dict):
        return None, "the timing report is not a JSON object"
    return found, None


def check(checker, source, output):
    """The checker's verdict ({"correct": ..., "reason": ...}); an evaluator failure pauses."""
    try:
        done = subprocess.run([str(checker), str(source), str(output)], capture_output=True,
                              timeout=CHECK_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        raise steps.Blocked(f"the checker {checker} ran past {CHECK_TIMEOUT_SECONDS} s") from None
    if done.returncode != 0:
        raise steps.Blocked(f"the checker {checker} failed ({done.returncode}): "
                            f"{done.stderr.decode(errors='replace').strip()[-400:]}")
    try:
        # (errors="replace" and lines split at "\n" alone: the checker's reason may quote bytes of
        # the output that are not UTF-8, or that Python counts as line ends, such as U+2028;
        # that must give a wrong answer, not a pause)
        verdict = json.loads(done.stdout.decode("utf-8", errors="replace").strip().split("\n")[-1])
    except (ValueError, IndexError):
        raise steps.Blocked(f"the checker {checker} printed no JSON verdict") from None
    if not isinstance(verdict, dict) or not isinstance(verdict.get("correct"), bool):
        raise steps.Blocked(f"the checker {checker}'s verdict has no correct: true or false")
    return verdict


# --- Profiles -------------------------------------------------------------------------------------

PERF_PROBE = {}


def perf_allowed():
    """Whether perf can sample this user's programs here (once per process)."""
    if "allowed" not in PERF_PROBE:
        allowed = False
        perf = shutil.which("perf")
        try:
            level = int(Path("/proc/sys/kernel/perf_event_paranoid").read_text().strip())
        except (OSError, ValueError):
            level = 4
        if perf and level <= 2:
            try:
                done = subprocess.run([perf, "record", "-q", "-o", "/dev/null", "--", "true"],
                                      capture_output=True, timeout=60)
                allowed = done.returncode == 0
            except (OSError, subprocess.SubprocessError):
                allowed = False
        PERF_PROBE["allowed"] = allowed
    return PERF_PROBE["allowed"]


def gperftools_library(workflow):
    for root in tool_roots(workflow):
        for candidate in (root / "libprofiler.so", root / "lib" / "libprofiler.so"):
            if candidate.exists():
                return candidate.resolve()
    return None


def profiler(config, workflow):
    """The profiler a profiled run uses: runner.program.profiler, auto: perf when the kernel lets
    this user sample, else gperftools; none when neither is there."""
    wanted = config.get("profiler") or "auto"
    if wanted == "none":
        return None
    if wanted in ("auto", "perf") and perf_allowed():
        return "perf"
    if wanted in ("auto", "gperftools") and gperftools_library(workflow) is not None:
        return "gperftools"
    return None


def read_profile(tool, logs, executable, folder, addr2line):
    """profile.json and profile.txt in the try folder; the summary that result.json keeps."""
    try:
        if tool == "gperftools":
            found = gperftools_profile(logs / "cpu.prof", executable, addr2line)
        elif tool == "perf":
            found = perf_profile(logs / "perf.data", executable, addr2line)
        else:
            found = {"ok": False, "error": "no profiler: perf is not allowed here and gperftools' "
                     "libprofiler.so is in no tool root"}
    except Exception as error:  # noqa: BLE001 -- a profile is information, never a failure
        found = {"ok": False, "tool": tool, "error": f"{type(error).__name__}: {error}"}
    runtime.write_json(folder / "profile.json", found)
    steps.write_text(folder / "profile.txt", profile_text(found, executable))
    keys = ("ok", "tool", "error", "samples", "seconds")
    summary = {key: found[key] for key in keys if key in found}
    if found.get("self"):
        summary["top"] = [{"function": row["function"], "share": row["share"]}
                          for row in found["self"][:5]]
    return summary


def gperftools_profile(path, executable, addr2line):
    """A gperftools CPU profile (its legacy binary format: a header of words, then for each stack
    its count, depth and program counters, leaf first, then the text of /proc/self/maps)."""
    stream = open_regular(path)
    if stream is None:
        return {"ok": False, "tool": "gperftools", "error": "the program left no profile (it "
                "ended without exit(), was killed, or is linked statically)"}
    with stream:
        data = stream.read()
    words = len(data) // 8
    word = lambda i: struct.unpack_from("<Q", data, 8 * i)[0]  # noqa: E731
    period = word(3) or 1000
    at, stacks = 5, []
    while at + 3 <= words:
        count, depth = word(at), word(at + 1)
        if count == 0 and depth == 1 and word(at + 2) == 0:
            at += 3
            break
        stacks.append((count, [word(at + 2 + i) for i in range(depth)]))
        at += 2 + depth
    maps = data[8 * at:].decode("utf-8", errors="replace")
    return aggregate_stacks(stacks, maps, executable, "gperftools", period / 1e6, addr2line)


def perf_profile(path, executable, addr2line):
    """A perf.data file's samples (perf script: the call chains, leaf first, with their
    addresses and objects), aggregated as a gperftools profile is."""
    if not is_regular(path):
        return {"ok": False, "tool": "perf", "error": "perf wrote no perf.data"}
    done = subprocess.run([shutil.which("perf"), "script", "-i", str(path), "-F", "ip,dso,period",
                           "--show-mmap-events"], capture_output=True, timeout=600)
    if done.returncode != 0:
        return {"ok": False, "tool": "perf",
                "error": done.stderr.decode(errors="replace").strip()[-400:]}
    stacks, maps, current, weights = [], [], [], 0
    for line in done.stdout.decode(errors="replace").splitlines():
        if "PERF_RECORD_MMAP" in line:
            maps.append(perf_mmap(line))
            continue
        fields = line.split()
        if not fields:
            if current:
                stacks.append((1, current))
            current = []
            continue
        if len(fields) >= 1 and all(c in "0123456789abcdef" for c in fields[0]) and line[:1] in " \t":
            current.append(int(fields[0], 16))
        elif fields[0].isdigit():
            weights += 1  # a sample's header line (its period)
    if current:
        stacks.append((1, current))
    text = "\n".join(entry for entry in maps if entry)
    return aggregate_stacks(stacks, text, executable, "perf", None, addr2line)


def perf_mmap(line):
    """A PERF_RECORD_MMAP(2) line as a /proc/self/maps line (start-end perms offset dev inode
    path), or ''."""
    try:
        inside = line[line.index("[") + 1:line.index("]")]
        start, rest = inside.split("(")
        length, pgoff = rest.rstrip(")").split(") @ ") if ") @ " in rest else (rest.rstrip(")"), "0")
        path = line.rsplit(" ", 1)[-1]
        begin = int(start, 16)
        end = begin + int(length, 16)
        offset = int(pgoff.split()[0], 16)
        return f"{begin:x}-{end:x} r-xp {offset:x} 00:00 0 {path}"
    except (ValueError, IndexError):
        return ""


class Modules:
    """The executable mappings of a process (/proc/self/maps lines), to find each address's
    object and its address as the object's symbols know it."""

    def __init__(self, maps):
        self.ranges = []
        for line in maps.splitlines():
            parts = line.split(maxsplit=5)
            if len(parts) < 6 or "x" not in parts[1] or not parts[5].startswith("/"):
                continue
            start, end = (int(value, 16) for value in parts[0].split("-"))
            self.ranges.append((start, end, int(parts[2], 16), parts[5].strip()))
        self.ranges.sort()
        self.starts = [entry[0] for entry in self.ranges]
        self.loads = {}

    def find(self, address):
        """(object path, the address in the object's own terms), or (None, address)."""
        at = bisect.bisect_right(self.starts, address) - 1
        if at < 0 or address >= self.ranges[at][1]:
            return None, address
        start, _, offset, path = self.ranges[at]
        return path, self.virtual(path, address - start + offset, address)

    def virtual(self, path, file_offset, address):
        """The address in the ELF's terms: the absolute one for a fixed-address executable, else
        the file offset moved by its LOAD segment."""
        if path not in self.loads:
            self.loads[path] = elf_loads(path)
        kind, loads = self.loads[path]
        if kind == 2:  # ET_EXEC
            return address
        for offset, vaddr, size in loads:
            if offset <= file_offset < offset + size:
                return vaddr + file_offset - offset
        return file_offset


def elf_loads(path):
    """(e_type, [(p_offset, p_vaddr, p_filesz)] of the PT_LOAD segments) of a 64-bit ELF file."""
    try:
        with open(path, "rb") as stream:
            header = stream.read(64)
            if header[:4] != b"\x7fELF" or header[4] != 2:
                return 0, []
            kind = struct.unpack_from("<H", header, 16)[0]
            phoff = struct.unpack_from("<Q", header, 32)[0]
            phentsize, phnum = struct.unpack_from("<HH", header, 54)
            stream.seek(phoff)
            table = stream.read(phentsize * phnum)
    except OSError:
        return 0, []
    loads = []
    for i in range(phnum):
        p_type, _, p_offset, p_vaddr, _, p_filesz = struct.unpack_from("<IIQQQQ", table, i * phentsize)
        if p_type == 1:
            loads.append((p_offset, p_vaddr, p_filesz))
    return kind, loads


def binutil(name, workflow):
    """A binutils program: the tool roots' first (the system may have none), else PATH's."""
    for root in tool_roots(workflow):
        if (root / "bin" / name).is_file():
            return str(root / "bin" / name)
    return shutil.which(name) or name


def symbolize(objects, executable, addr2line):
    """{(object, address): [(function, place), ...] innermost first} with addr2line (inlined
    functions apart); a place is file:line, relative to the program's folder when inside it."""
    found = {}
    root = str(executable.parent) + "/"
    for path, addresses in objects.items():
        addresses = sorted(addresses)
        frames = {}
        try:
            done = subprocess.run([addr2line, "-a", "-f", "-C", "-i", "-e", path],
                                  input="\n".join(f"{a:x}" for a in addresses).encode(),
                                  capture_output=True, timeout=600)
            lines = done.stdout.decode(errors="replace").splitlines()
        except (OSError, subprocess.SubprocessError):
            lines = []
        current = None
        i = 0
        while i < len(lines):
            line = lines[i]
            if line.startswith("0x") and (i + 1 >= len(lines) or not lines[i + 1].startswith("0x")):
                current = int(line, 16)
                frames[current] = []
                i += 1
                continue
            if current is not None and i + 1 < len(lines):
                function, place = line, lines[i + 1].split(" (discriminator")[0]
                # A file of the program by its path in the program's folder, any other by its name.
                place = place[len(root):] if place.startswith(root) else os.path.basename(place)
                frames[current].append((function, place))
                i += 2
                continue
            i += 1
        name = os.path.basename(path)
        for address in addresses:
            chain = [(function if function != "??" else f"[{name}]", place)
                     for function, place in frames.get(address) or []]
            found[(path, address)] = chain or [(f"[{name}]", "??:0")]
    return found


def aggregate_stacks(stacks, maps, executable, tool, period_seconds, addr2line):
    """Shares of the samples by function (self: where the CPU was; total: anywhere on the stack),
    by source line (self) and by call path, from [(count, [address, leaf first])]."""
    modules = Modules(maps)
    objects = {}
    located = []
    for count, addresses in stacks:
        frames = []
        for depth, address in enumerate(addresses):
            # A return address points after its call: one byte back is the call itself.
            path, own = modules.find(address if depth == 0 else address - 1)
            frames.append((path, own))
            if path is not None:
                objects.setdefault(path, set()).add(own)
        located.append((count, frames))
    names = symbolize(objects, executable, addr2line)
    total_samples = sum(count for count, _ in stacks) or 1
    self_functions, self_lines, totals, paths = Counter(), Counter(), Counter(), Counter()
    where = {}
    for count, frames in located:
        chain = []  # innermost first
        for path, own in frames:
            if path is None:
                chain.append(("[unknown]", "??:0"))
            else:
                chain.extend(names[(path, own)])
        if not chain:
            continue
        leaf_function, leaf_place = chain[0]
        self_functions[leaf_function] += count
        self_lines[f"{leaf_place}  {leaf_function}"] += count
        for function, place in chain:
            where.setdefault(function, place)
        for function in dict.fromkeys(function for function, _ in chain):
            totals[function] += count
        outer = [function for function, _ in reversed(chain)]
        while outer and outer[0].startswith(("_start", "__libc_start", "__libc_init_first", "[libc")):
            outer.pop(0)
        paths[" > ".join(short(function) for function in outer[-8:])] += count

    def rows(counter, place=True):
        found = []
        for key, count in counter.most_common(PROFILE_ROWS):
            row = {"function" if place else "line": key, "samples": count,
                   "share": round(count / total_samples, 4)}
            if period_seconds:
                row["seconds"] = round(count * period_seconds, 3)
            if place:
                row["where"] = where.get(key, "??:0")
            found.append(row)
        return found

    result = {"ok": True, "tool": tool, "samples": total_samples,
              "self": rows(self_functions), "total": rows(totals),
              "lines": rows(self_lines, place=False),
              "paths": [{"path": key, "samples": count, "share": round(count / total_samples, 4)}
                        for key, count in paths.most_common(PROFILE_ROWS // 2)]}
    if period_seconds:
        result["seconds"] = round(total_samples * period_seconds, 3)
        result["sample_seconds"] = period_seconds
    return result


def short(function):
    """A function's name without its parameters: read_graph(char const*, Graph&) -> read_graph."""
    depth, cut = 0, len(function)
    for i, character in enumerate(function):
        if character in "<(":
            if character == "(" and depth == 0:
                cut = i
                break
            depth += character == "<"
        elif character == ">":
            depth -= 1
    return function[:cut] or function


def profile_text(found, executable):
    """profile.json as tables."""
    if not found.get("ok"):
        return f"No profile: {found.get('error')}\n"
    seconds = f", {found['seconds']:.3f} s of CPU time" if found.get("seconds") else ""
    lines = [f"Where {executable.name}'s time went ({found['tool']}: {found['samples']} samples{seconds}).",
             ""]

    def table(title, rows, key):
        lines.append(title)
        for row in rows:
            share = f"{100 * row['share']:6.2f}%"
            secs = f"{row['seconds']:9.3f} s" if "seconds" in row else ""
            place = f"   {row['where']}" if "where" in row else ""
            lines.append(f"  {share}{secs}  {row[key]}{place}")
        lines.append("")

    table("Self time by function (where the CPU was; inlined functions apart):", found["self"], "function")
    table("Total time by function (the function and everything it called):", found["total"], "function")
    table("Self time by source line:", found["lines"], "line")
    table("Call paths (outermost first):", found["paths"], "path")
    return "\n".join(lines)
