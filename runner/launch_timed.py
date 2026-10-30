"""Runs one candidate program, timed, inside the evaluator's sandbox (runner/program.py).

    python3 -I -S launch_timed.py '<json>'

The JSON gives argv, cwd, env, cpus (the cores the program may use), timeout (seconds; 0: none),
memory_bytes (an address-space limit; 0: none), file_bytes (the largest file it may write; 0:
none), stdout and stderr (files) and report_fd (an inherited pipe). The launcher pins itself to the cores, becomes the subreaper of everything the
program starts, and forks the program. The time runs from just before the fork to the end of the
last process of the program's tree: work left to a background process is timed too. At the
timeout every process of the sandbox's PID namespace but this one is killed. The report (one JSON
object on report_fd, which the program never holds) gives wall_seconds, user_seconds and
sys_seconds (all its processes), max_rss_kb (its largest process), exit_code or signal (of the
program itself), timed_out and processes (how many ended).
"""
import ctypes
import json
import os
import resource
import signal
import sys
import time

PR_SET_CHILD_SUBREAPER = 36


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
    }
    with os.fdopen(report_fd, "w") as stream:
        stream.write(json.dumps(report))


if __name__ == "__main__":
    main()
