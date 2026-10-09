"""Leftover processes: what the model calls and the harness runs of a run left running, found and
stopped. Standard library only and Python 3.8-compatible. The web UI's "Stop leftovers" runs this
sweep in a child process of the runner's Python (ui/server.py, SWEEP), never in its own process.

Why there are leftovers. Codex starts every command a model runs in a session of its own (setsid),
so stopping the CLI with its process group does not stop them; a command can also detach by itself
(nohup, a double fork). When the CLI ends, such a process is handed to launchd and runs on, in the
folder where the next call works.

The tags. The runner sets three environment variables in every process it starts (runtime.py: the
model CLIs, a Codex goal session's app-server, the harness), and a child inherits them, so the
tools a model starts carry them too (Codex passes its environment on to every command):
  MH_RUN      the run's records folder, absolute and resolved (engine.run)
  MH_EPISODE  the harness run's records folder (its solver-NNN), absolute and resolved
  MH_CALL     one attempt of one call (a unique id; launch.json "tag"), or one launch of a harness
macOS does not show the environment of Apple's own programs (zsh, bash, perl, sleep) to another
process: such a process is found as the child of a tagged one, or by its folder.

    sweep(*, run=None, episode=None, call=None, folders=(), dry_run=False, since=None)

finds every process of this user that carries MH_RUN == run, MH_EPISODE == episode or MH_CALL ==
call, or that was left behind in one of `folders` (its working folder or its program is inside
one, and launchd is its parent: whoever started it is gone; never one that carries MH_ tags and
none of the sweep's, which is another run's or another call's), and every child of those. Never
this process, nor one of its ancestors. `since` (epoch seconds) leaves out what started before it.
Unless dry_run, it freezes them (SIGSTOP), lists again until nothing new appears (a frozen process
cannot start another), kills them (SIGKILL) and checks. It never raises. It returns

    {"found": [...], "killed": [...], "stuck": [...], "gone": [...], "errors": [...]}

  found   every process that matched: {pid, command, cwd, started, state, tag, why}; started is
          the local time it started (ISO 8601), state as `ps` showed it when it was found, before
          the sweep froze it ("Ss", "R", "UE", ...),
          tag its MH_ variables ({} when it has none, None when they cannot be read), why the
          reasons it matched ("tag", "folder", "child")
  killed  those that were running and are gone after SIGKILL
  stuck   those stuck while exiting (state UE: blocked in the kernel after their exit began): no
          signal reaches them, they use no CPU, and only a restart of the computer clears them.
          Never counted as killed.
  gone    those that ended by themselves before they were signalled
  errors  what went wrong, in words: a listing that failed, a process that SIGKILL did not end

Do not sweep a run while its run.py works (its live calls carry the same MH_RUN): runtime.py
sweeps one call attempt by its MH_CALL, a harness run by its MH_EPISODE and its folder, and a run
by its MH_RUN only when run.py starts, before anything runs.
"""

from __future__ import annotations

import ctypes
import os
import signal
import struct
import subprocess
import sys
import time
from datetime import datetime

TAGS = ("MH_RUN", "MH_EPISODE", "MH_CALL")
ROUNDS = 25  # listings at most while frozen processes are looked for (each finds more, or ends)
SETTLE_SECONDS = 3.0  # how long killed processes may take to be gone
POLL_SECONDS = 0.05
COMMAND_LIMIT = 400  # characters of a command line kept in an entry
LAUNCHD = 1  # the parent of a process whose own parent is gone (launchd; init on Linux)


class Proc(object):
    """One process as a listing sees it. started: an exact start time (whatever this system gives:
    (seconds, microseconds), or clock ticks since boot), with `epoch` the same in seconds; state:
    the kernel's status letter, "E" added while its exit has begun (exiting)."""

    __slots__ = ("pid", "ppid", "uid", "started", "epoch", "state", "exiting", "zombie", "name",
                 "env", "cwd", "exe", "argv", "read")

    def __init__(self, pid, ppid, uid, started, epoch, state, exiting, zombie, name):
        self.pid, self.ppid, self.uid = pid, ppid, uid
        self.started, self.epoch, self.state = started, epoch, state
        self.exiting, self.zombie, self.name = exiting, zombie, name
        self.env = self.cwd = self.exe = self.argv = None
        self.read = False  # env, cwd, exe and argv were looked up


# --- macOS: libproc and sysctl (read only, no root needed for this user's processes) --------------

PROC_PIDTBSDINFO = 3
PROC_PIDVNODEPATHINFO = 9
CTL_KERN, KERN_ARGMAX, KERN_PROCARGS2 = 1, 8, 49
FLAG_INEXIT = 0x4  # proc_bsdinfo.pbi_flags: the exit has begun
STATUS = {1: "I", 2: "R", 3: "S", 4: "T", 5: "Z"}  # SIDL, SRUN, SSLEEP, SSTOP, SZOMB


class BSDInfo(ctypes.Structure):
    _fields_ = [("pbi_flags", ctypes.c_uint32), ("pbi_status", ctypes.c_uint32),
                ("pbi_xstatus", ctypes.c_uint32), ("pbi_pid", ctypes.c_uint32),
                ("pbi_ppid", ctypes.c_uint32), ("pbi_uid", ctypes.c_uint32),
                ("pbi_gid", ctypes.c_uint32), ("pbi_ruid", ctypes.c_uint32),
                ("pbi_rgid", ctypes.c_uint32), ("pbi_svuid", ctypes.c_uint32),
                ("pbi_svgid", ctypes.c_uint32), ("rfu_1", ctypes.c_uint32),
                ("pbi_comm", ctypes.c_char * 16), ("pbi_name", ctypes.c_char * 32),
                ("pbi_nfiles", ctypes.c_uint32), ("pbi_pgid", ctypes.c_uint32),
                ("pbi_pjobc", ctypes.c_uint32), ("e_tdev", ctypes.c_uint32),
                ("e_tpgid", ctypes.c_uint32), ("pbi_nice", ctypes.c_int32),
                ("pbi_start_tvsec", ctypes.c_uint64), ("pbi_start_tvusec", ctypes.c_uint64)]


_LIB = None


def libproc():
    """libSystem with the calls this file needs, or None (not macOS, or it cannot be loaded)."""
    global _LIB
    if _LIB is None:
        _LIB = False
        if sys.platform == "darwin":
            try:
                lib = ctypes.CDLL("/usr/lib/libSystem.B.dylib", use_errno=True)
                lib.proc_listallpids.restype = ctypes.c_int
                lib.proc_listallpids.argtypes = [ctypes.c_void_p, ctypes.c_int]
                lib.proc_pidinfo.restype = ctypes.c_int
                lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                             ctypes.c_void_p, ctypes.c_int]
                lib.proc_pidpath.restype = ctypes.c_int
                lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
                lib.sysctl.restype = ctypes.c_int
                lib.sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                                       ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p,
                                       ctypes.c_size_t]
                _LIB = lib
            except (OSError, AttributeError):
                _LIB = False
    return _LIB or None


def mac_pids(lib):
    count = lib.proc_listallpids(None, 0)
    if count <= 0:
        return []
    buffer = (ctypes.c_int * (count + 512))()
    count = lib.proc_listallpids(buffer, ctypes.sizeof(buffer))
    return [buffer[i] for i in range(max(count, 0)) if buffer[i] > 0]


def mac_describe(lib, pid):
    info = BSDInfo()
    if lib.proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, ctypes.byref(info), ctypes.sizeof(info)) <= 0:
        return None
    exiting = bool(info.pbi_flags & FLAG_INEXIT)
    letter = STATUS.get(info.pbi_status, "?")
    started = (int(info.pbi_start_tvsec), int(info.pbi_start_tvusec))
    epoch = started[0] + started[1] / 1e6
    return Proc(pid, int(info.pbi_ppid), int(info.pbi_uid), started, epoch,
                letter + ("E" if exiting and letter != "Z" else ""), exiting, letter == "Z",
                info.pbi_comm.decode("utf-8", "replace"))


def mac_details(lib, proc, buffer):
    """The environment, working folder, program and arguments of a process (None for what the
    kernel does not give: another user's, an exiting one, an Apple program's environment)."""
    path = ctypes.create_string_buffer(4096)
    if lib.proc_pidpath(proc.pid, path, 4096) > 0:
        proc.exe = path.value.decode("utf-8", "replace")
    # struct proc_vnodepathinfo: vnode_info_path pvi_cdir (a vnode_info of 152 bytes, then
    # char vip_path[1024]), then pvi_rdir.
    vnode = ctypes.create_string_buffer(2 * (152 + 1024))
    if lib.proc_pidinfo(proc.pid, PROC_PIDVNODEPATHINFO, 0, vnode, len(vnode)) > 0:
        proc.cwd = vnode.raw[152:152 + 1024].split(b"\0", 1)[0].decode("utf-8", "replace") or None
    size = ctypes.c_size_t(len(buffer))
    mib = (ctypes.c_int * 3)(CTL_KERN, KERN_PROCARGS2, proc.pid)
    if lib.sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) != 0 or size.value < 4:
        return
    raw = buffer.raw[:size.value]
    argc = struct.unpack_from("i", raw, 0)[0]
    rest = raw[4:]
    end = rest.find(b"\0")
    parts = rest[end:].lstrip(b"\0").split(b"\0") if end >= 0 else []
    proc.argv = [part.decode("utf-8", "replace") for part in parts[:argc]]
    env = {}
    for part in parts[argc:]:
        if not part:
            break
        key, _, value = part.decode("utf-8", "replace").partition("=")
        env.setdefault(key, value)
    proc.env = env


def argmax_buffer(lib):
    value, size = ctypes.c_int(0), ctypes.c_size_t(ctypes.sizeof(ctypes.c_int))
    mib = (ctypes.c_int * 2)(CTL_KERN, KERN_ARGMAX)
    lib.sysctl(mib, 2, ctypes.byref(value), ctypes.byref(size), None, 0)
    return ctypes.create_string_buffer(max(value.value, 0) or 1 << 20)


# --- Linux: /proc ---------------------------------------------------------------------------------

def linux_boot():
    try:
        with open("/proc/stat", encoding="ascii", errors="replace") as stream:
            for line in stream:
                if line.startswith("btime "):
                    return float(line.split()[1])
    except OSError:
        pass
    return 0.0


def linux_describe(pid, boot, ticks):
    try:
        with open(f"/proc/{pid}/stat", encoding="utf-8", errors="replace") as stream:
            text = stream.read()
        uid = os.stat(f"/proc/{pid}").st_uid
    except OSError:
        return None
    name = text[text.find("(") + 1:text.rfind(")")]
    fields = text[text.rfind(")") + 2:].split()
    try:
        letter, ppid, start = fields[0], int(fields[1]), int(fields[19])
    except (IndexError, ValueError):
        return None
    zombie = letter in ("Z", "X")
    exiting = letter == "X"
    return Proc(pid, ppid, uid, start, boot + start / ticks, letter, exiting, zombie, name)


def linux_details(proc):
    base = f"/proc/{proc.pid}"
    for name in ("cwd", "exe"):
        try:
            setattr(proc, name, os.readlink(f"{base}/{name}"))
        except OSError:
            pass
    try:
        with open(f"{base}/cmdline", "rb") as stream:
            parts = stream.read().split(b"\0")
            proc.argv = [part.decode("utf-8", "replace") for part in parts if part]
        with open(f"{base}/environ", "rb") as stream:
            env = {}
            for part in stream.read().split(b"\0"):
                key, _, value = part.decode("utf-8", "replace").partition("=")
                if key:
                    env.setdefault(key, value)
            proc.env = env
    except OSError:
        pass


# --- One listing ----------------------------------------------------------------------------------

class Listing(object):
    """Every process of this user, read now; details (environment, folder, program) on demand."""

    def __init__(self):
        self.uid = os.getuid() if hasattr(os, "getuid") else None
        self.lib = libproc()
        self.buffer = None
        self.table = {}
        if self.lib is not None:
            for pid in mac_pids(self.lib):
                proc = mac_describe(self.lib, pid)
                if proc is not None and proc.uid == self.uid:
                    self.table[pid] = proc
        elif os.path.isdir("/proc"):
            boot, ticks = linux_boot(), float(os.sysconf("SC_CLK_TCK") or 100)
            for name in os.listdir("/proc"):
                if name.isdigit():
                    proc = linux_describe(int(name), boot, ticks)
                    if proc is not None and proc.uid == self.uid:
                        self.table[int(name)] = proc
        else:
            raise OSError("this system has neither libproc nor /proc")

    def details(self, proc):
        if proc.read:
            return proc
        proc.read = True
        try:
            if self.lib is not None:
                if self.buffer is None:
                    self.buffer = argmax_buffer(self.lib)
                mac_details(self.lib, proc, self.buffer)
            else:
                linux_details(proc)
        except (OSError, ValueError, struct.error):
            pass
        return proc


def supported():
    """Whether processes can be listed here (macOS or Linux; not Windows)."""
    return os.name != "nt" and (libproc() is not None or os.path.isdir("/proc"))


def describe(pid):
    """A fresh look at one process of this user, or None (gone, or not ours)."""
    lib = libproc()
    if lib is not None:
        proc = mac_describe(lib, pid)
    elif os.path.isdir("/proc"):
        proc = linux_describe(pid, linux_boot(), float(os.sysconf("SC_CLK_TCK") or 100))
    else:
        return None
    uid = os.getuid() if hasattr(os, "getuid") else None
    return proc if proc is not None and proc.uid == uid else None


def same(proc, pid, started):
    return proc is not None and proc.pid == pid and proc.started == started


def ancestors():
    """This process and its ancestors: never swept."""
    chain, pid = set(), os.getpid()
    while pid and pid not in chain:
        chain.add(pid)
        proc = describe(pid)
        if proc is None or proc.ppid in (0, pid):
            break
        pid = proc.ppid
    if hasattr(os, "getppid"):
        chain.add(os.getppid())
    return chain


def inside(path, roots):
    if not path:
        return False
    real = os.path.realpath(path)
    return any(real == root or real.startswith(root.rstrip(os.sep) + os.sep) for root in roots)


# --- The sweep ------------------------------------------------------------------------------------

def ps_states(pids):
    """{pid: STAT as `ps` shows it} for these processes ("UE" for one stuck while exiting; ps reads
    the threads' states, which this file does not); {} when ps cannot be run."""
    if not pids:
        return {}
    try:
        done = subprocess.run(["ps", "-o", "pid=,stat=", "-p", ",".join(str(pid) for pid in pids)],
                              capture_output=True, text=True, timeout=20, check=False)
    except (OSError, subprocess.SubprocessError):
        return {}
    states = {}
    for line in done.stdout.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit():
            states[int(parts[0])] = parts[1]
    return states


def iso(epoch):
    try:
        return datetime.fromtimestamp(epoch).astimezone().isoformat(timespec="seconds")
    except (OverflowError, OSError, ValueError):
        return None


def entry(proc, why):
    """A process as the result lists it."""
    if proc.argv:
        command = " ".join(proc.argv)
    else:
        command = proc.exe or proc.name
    if proc.env is None:
        tag = None
    else:
        tag = {name: proc.env[name] for name in TAGS if name in proc.env}
    return {
        "pid": proc.pid,
        "command": (command or "")[:COMMAND_LIMIT],
        "cwd": proc.cwd,
        "started": iso(proc.epoch),
        "state": proc.state,
        "tag": tag,
        "why": list(why),
    }


def reasons(listing, proc, wanted, roots):
    """Why a process belongs to the sweep (a list, empty when it does not)."""
    why = []
    if wanted or roots:
        listing.details(proc)
    if wanted and proc.env is not None:
        if any(proc.env.get(name) == value for name, value in wanted.items()):
            why.append("tag")
    # A folder alone is not enough while the process's parent is alive: a terminal of yours, an
    # editor, the web UI may work in the same folder. Left behind means handed to launchd. Nor for
    # a process that carries tags of its own and none of the sweep's: another run's or another
    # call's, which may work in a shared folder (papers/).
    theirs = not why and proc.env is not None and any(proc.env.get(name) for name in TAGS)
    if roots and not theirs and proc.ppid == LAUNCHD and (
            inside(proc.cwd, roots) or inside(proc.exe, roots)):
        why.append("folder")
    return why


def look(listing, wanted, roots, protected, held, since):
    """The processes of `listing` that belong to the sweep and are not held yet: {pid: why}."""
    found = {}
    for pid, proc in listing.table.items():
        if pid in protected or pid in held or pid <= LAUNCHD:
            continue
        if since is not None and proc.epoch < since:
            continue
        why = reasons(listing, proc, wanted, roots)
        if why:
            found[pid] = why
    children = {}
    for pid, proc in listing.table.items():
        children.setdefault(proc.ppid, []).append(pid)
    stack = [*found, *held]
    while stack:
        for child in children.get(stack.pop(), []):
            if child in found or child in held or child in protected or child <= LAUNCHD:
                continue
            found[child] = ["child"]
            stack.append(child)
    return found


def send(pid, started, number):
    """Signal exactly the process (pid, started), looked at just before: False when it is gone,
    is another process now, or refuses."""
    if not same(describe(pid), pid, started):
        return False
    try:
        os.kill(pid, number)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def empty():
    return {"found": [], "killed": [], "stuck": [], "gone": [], "errors": []}


def sweep(*, run=None, episode=None, call=None, folders=(), dry_run=False, since=None):
    """See the top of this file."""
    result = empty()
    wanted = {name: str(value) for name, value in zip(TAGS, (run, episode, call)) if value}
    roots = [os.path.realpath(str(folder)) for folder in folders or () if folder]
    if not wanted and not roots:
        result["errors"].append("nothing to look for: no run, episode, call or folder was given")
        return result
    if not supported():
        result["errors"].append("leftover processes cannot be listed on this system")
        return result

    def new(listing, protected, held):
        return look(listing, wanted, roots, protected, held, since)

    return stop(new, result, dry_run)


def stop_tree(pid):
    """Freeze and kill the process `pid` (of this user) and everything below it, whatever session
    or process group each is in: a CLI that a call stops while it runs, with every command it
    started (Codex starts each in a session of its own, which killing the CLI's process group
    misses). Listed again until nothing new appears, as sweep does; the same answer, with the
    process itself among them (why "root"). Never raises."""
    result = empty()
    root = describe(pid) if supported() else None
    if root is None or pid <= LAUNCHD:
        return result

    def new(listing, protected, held):
        if not held:
            proc = listing.table.get(pid)
            ours = same(proc, pid, root.started) and pid not in protected
            return {pid: ["root"]} if ours else {}
        return look(listing, {}, [], protected, held, None)

    return stop(new, result, False)


def stop(new, result, dry_run):
    """Freeze what `new(listing, protected, held)` finds, listing again until it finds nothing
    more, then (unless dry_run) kill it all and check: the answer of sweep and stop_tree."""
    held = {}  # pid -> (Proc, why)
    try:
        protected = ancestors()
        for _ in range(ROUNDS if not dry_run else 1):
            listing = Listing()
            found = new(listing, protected, held)
            if not found:
                break
            # The state each one was in when found, before the freeze below makes it "T".
            states = ps_states(sorted(found))
            for pid, why in found.items():
                proc = listing.details(listing.table[pid])
                proc.state = states.get(pid, proc.state)
                held[pid] = (proc, why)
                if not dry_run and not proc.exiting and not proc.zombie:
                    send(pid, proc.started, signal.SIGSTOP)
    except Exception as error:  # noqa: BLE001 -- a sweep must never fail its caller.
        words = f"{type(error).__name__}: {error}"
        result["errors"].append(f"the processes could not be listed: {words}")
    for pid, (proc, why) in held.items():
        result["found"].append(entry(proc, why))
    if dry_run or not held:
        return result
    signalled = {}
    for pid, (proc, _) in held.items():
        now = describe(pid)
        if not same(now, pid, proc.started) or now.zombie:
            result["gone"].append(entry(proc, held[pid][1]))
        elif now.exiting:
            signalled[pid] = proc  # not signalled: no signal reaches it; checked below
        elif send(pid, proc.started, signal.SIGKILL):
            signalled[pid] = proc
        else:
            result["gone"].append(entry(proc, held[pid][1]))
    deadline = time.monotonic() + SETTLE_SECONDS
    left = dict(signalled)
    while left and time.monotonic() < deadline:
        time.sleep(POLL_SECONDS)
        for pid, proc in list(left.items()):
            now = describe(pid)
            if not same(now, pid, proc.started) or now.zombie:
                del left[pid]
    states = ps_states(sorted(left))
    for pid, proc in signalled.items():
        shown = entry(proc, held[pid][1])
        if pid not in left:
            (result["gone"] if proc.exiting else result["killed"]).append(shown)
            continue
        now = describe(pid)
        shown["state"] = states.get(pid) or (now.state if now is not None else shown["state"])
        if now is not None and now.exiting:
            result["stuck"].append(shown)
        else:
            result["errors"].append(
                f"process {pid} ({shown['command'][:120]}) is still running after SIGKILL"
            )
    return result


def stopped_words(result):
    """The sweep's outcome in words for a warning: what was stopped and what is stuck; "" when
    nothing was found running."""
    parts = []
    killed, stuck = result.get("killed") or [], result.get("stuck") or []
    if killed:
        names = ", ".join(f"{item['pid']} ({os.path.basename(str(item['command']).split(' ')[0])})"
                          for item in killed[:8])
        more = f" and {len(killed) - 8} more" if len(killed) > 8 else ""
        parts.append(f"{len(killed)} stopped: {names}{more}")
    if stuck:
        names = ", ".join(str(item["pid"]) for item in stuck[:8])
        more = f" and {len(stuck) - 8} more" if len(stuck) > 8 else ""
        parts.append(
            f"{len(stuck)} stuck while exiting, which no signal can stop (no CPU; a restart of the "
            f"computer clears them): {names}{more}"
        )
    for text in result.get("errors") or []:
        parts.append(str(text))
    return "; ".join(parts)
