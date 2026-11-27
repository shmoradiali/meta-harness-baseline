"""Runs one candidate program, timed, inside the evaluator's sandbox (runner/program.py).

    python3 -I -S launch_timed.py '<json>'

The JSON gives argv, cwd, env, cpus (the cores the program may use), timeout (seconds; 0: none),
memory_bytes (an address-space limit; 0: none), file_bytes (the largest file it may write; 0:
none), stdout and stderr (files), report_fd (an inherited pipe) and warmup (optional: {mhz,
max_seconds, files, floor_khz}, below). The launcher pins itself to the cores, becomes the subreaper of
everything the program starts, warms the cores up, and forks the program.

The warm-up: an idle core runs at a low clock (1 GHz on stiefel), and once it is busy the
processor takes tens to hundreds of milliseconds to raise the clock, which the program's first
milliseconds would otherwise pay for. The launcher keeps every core of the run busy, reading the
cores' cpufreq files (warmup.files, scaling_cur_freq, in kHz; the slowest core counts) every 5
ms, for warmup.max_seconds at most, until three readings in a row are
- with warmup.mhz a number: at least that clock. Without the files it spins max_seconds.
- with warmup.mhz "auto": above warmup.floor_khz (the core's base clock) and within 3% of the
  highest reading so far, that is, the clock has risen and stopped rising, whatever the machine.
  Without the files there is no warm-up.
The spin is the launcher's own and ends before the program starts: it is not timed.

The time runs from just before the fork to the end of the last process of the program's tree:
work left to a background process is timed too. At the
timeout every process of the sandbox's PID namespace but this one is killed. The report (one JSON
object on report_fd, which the program never holds) gives wall_seconds, user_seconds and
sys_seconds (all its processes), max_rss_kb (its largest process), exit_code or signal (of the
program itself), timed_out, processes (how many ended), monotonic ([start, end] of the timed
span on CLOCK_MONOTONIC, in seconds, the same clock as the host's), and with a warm-up
warmup_seconds and warmup_mhz (the slowest core's last reading; none without the files).
"""
import ctypes
import json
import os
import resource
import signal
import sys
import time

PR_SET_CHILD_SUBREAPER = 36
WARMUP_STEP_NS = 5_000_000  # 5 ms of spinning between readings of the clock
WARMUP_READINGS = 3         # readings in a row at the target
WARMUP_PLATEAU = 0.97       # auto: a reading within 3% of the highest so far


def spin(nanoseconds):
    end = time.perf_counter_ns() + nanoseconds
    while time.perf_counter_ns() < end:
        pass


def clock_khz(path):
    try:
        descriptor = os.open(path, os.O_RDONLY)
        try:
            return int(os.read(descriptor, 64))
        finally:
            os.close(descriptor)
    except (OSError, ValueError):
        return None


def warm_up(cores, settings):
    """Keep `cores` busy until they run at speed (the module's docstring): (seconds, the slowest
    core's last reading in MHz or None). One helper process spins on each core but the first,
    the launcher on the first; the helpers are killed and reaped before the program starts."""
    auto = settings.get("mhz") == "auto"
    target = 0.0 if auto else float(settings.get("mhz") or 0) * 1000
    floor = float(settings.get("floor_khz") or 0)
    limit = int(float(settings.get("max_seconds") or 0) * 1e9)
    files = list(settings.get("files") or [])
    if auto and not files:
        return 0.0, None
    begin = time.perf_counter_ns()
    helpers = []
    for core in cores[1:]:
        pid = os.fork()
        if pid == 0:
            try:
                os.sched_setaffinity(0, {core})
                while True:
                    pass
            finally:
                os._exit(0)
        helpers.append(pid)
    lowest = highest = None
    try:
        os.sched_setaffinity(0, {cores[0]})
        in_a_row = 0
        while time.perf_counter_ns() - begin < limit:
            spin(WARMUP_STEP_NS)
            if not files:
                continue
            readings = [clock_khz(path) for path in files]
            if None in readings:
                files, lowest = [], None
                continue
            lowest = min(readings)
            highest = max(highest or 0, lowest)
            if auto:
                there = lowest > floor and lowest >= WARMUP_PLATEAU * highest
            else:
                there = lowest >= target
            in_a_row = in_a_row + 1 if there else 0
            if in_a_row >= WARMUP_READINGS:
                break
    finally:
        for pid in helpers:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
        os.sched_setaffinity(0, set(cores))
    return (time.perf_counter_ns() - begin) / 1e9, (round(lowest / 1000) if lowest else None)


def main():
    args = json.loads(sys.argv[1])
    report_fd = args["report_fd"]
    os.set_inheritable(report_fd, False)
    if args.get("cpus"):
        os.sched_setaffinity(0, set(args["cpus"]))
    libc = ctypes.CDLL(None, use_errno=True)
    libc.prctl(PR_SET_CHILD_SUBREAPER, 1, 0, 0, 0)
    stdout = os.open(args["stdout"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    stderr = os.open(args["stderr"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
    timed_out = []

    def expire(signum, frame):
        timed_out.append(True)
        try:
            os.kill(-1, signal.SIGKILL)  # every process of the namespace but this one and its init
        except ProcessLookupError:
            pass

    signal.signal(signal.SIGALRM, expire)
    warmup = None
    if args.get("warmup") and args.get("cpus"):
        warmup = warm_up(sorted(args["cpus"]), args["warmup"])
    start = time.perf_counter_ns()
    child = os.fork()
    if child == 0:
        try:
            os.dup2(stdout, 1)
            os.dup2(stderr, 2)
            os.close(stdout)
            os.close(stderr)
            os.close(report_fd)
            stdin = os.open(os.devnull, os.O_RDONLY)
            os.dup2(stdin, 0)
            if args.get("memory_bytes"):
                limit = int(args["memory_bytes"])
                resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
            if args.get("file_bytes"):
                limit = int(args["file_bytes"])
                resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))
            signal.signal(signal.SIGALRM, signal.SIG_DFL)
            os.chdir(args["cwd"])
            os.execve(args["argv"][0], args["argv"], args["env"])
        except BaseException as error:  # noqa: BLE001 -- the child must never return
            os.write(2, f"cannot start {args['argv'][0]}: {error}\n".encode())
        os._exit(127)
    os.close(stdout)
    os.close(stderr)
    if args.get("timeout"):
        signal.setitimer(signal.ITIMER_REAL, float(args["timeout"]))
    user = system = 0.0
    max_rss = 0
    processes = 0
    status = None
    while True:
        try:
            pid, code, usage = os.wait4(-1, 0)
        except ChildProcessError:
            break
        processes += 1
        user += usage.ru_utime
        system += usage.ru_stime
        max_rss = max(max_rss, usage.ru_maxrss)
        if pid == child:
            status = code
    end = time.perf_counter_ns()
    signal.setitimer(signal.ITIMER_REAL, 0)
    report = {
        "wall_seconds": (end - start) / 1e9,
        "user_seconds": user,
        "sys_seconds": system,
        "max_rss_kb": max_rss,
        "exit_code": os.waitstatus_to_exitcode(status) if status is not None and os.WIFEXITED(status) else None,
        "signal": os.WTERMSIG(status) if status is not None and os.WIFSIGNALED(status) else None,
        "timed_out": bool(timed_out),
        "processes": processes,
        "monotonic": [start / 1e9, end / 1e9],
    }
    if warmup is not None:
        report["warmup_seconds"], report["warmup_mhz"] = round(warmup[0], 4), warmup[1]
    with os.fdopen(report_fd, "w") as stream:
        stream.write(json.dumps(report))


if __name__ == "__main__":
    main()
