"""The local web server: static files, a token-protected JSON API and job control.

Standard library plus PyYAML only, and written for Python 3.8+, because it has to start on
whatever `python` the user has. The UI is a window and a remote control: it never imports the
runner. What the workflow file says it reads through runner/workflow.py and runner/yamledit.py,
loaded by path (settings.py), and what needs the runner itself (`run.py check --json`) is a child
process of the runner's Python. Jobs (a search, a research) are detached `runner/run.py` processes
(jobs.py): the UI never kills one on its own.
"""

from __future__ import annotations

import calendar
import contextlib
import csv
import io
import json
import math
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import jobs
import ledger
import live as measures
import problems
import scan
import settings
import tokenviews
from jobs import Jobs
from settings import ROOT, STATE_DIR, UI_DIR

try:
    import fcntl  # the folder's lock is an flock (not on Windows)
except ImportError:
    fcntl = None

VERSION = "2.0"
STATIC = UI_DIR / "static"
MIME = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}
SEARCH_KINDS = ("search", "demo")
# What `python -c` runs to find out whether an interpreter can run run.py (cwd runner/): its version,
# the packages the UI shows on System, and whether the runner's modules import.
PROBE = """
import json, sys
def version_of(distribution):
    try:
        from importlib import metadata
        return {"ok": True, "version": str(metadata.version(distribution))}
    except Exception as error:
        return {"ok": False, "error": "not installed (%s)" % type(error).__name__}
result = {
    "executable": sys.executable,
    "version": ".".join(str(part) for part in sys.version_info[:3]),
    "version_ok": sys.version_info[:2] >= (3, 11),
    "modules": {"yaml": version_of("PyYAML"), "pytest": version_of("pytest")},
    "judge": {"ok": False, "error": "not checked"},
}
if not result["version_ok"]:
    result["judge"]["error"] = "needs Python 3.11 or newer"
elif not result["modules"]["yaml"]["ok"]:
    result["judge"]["error"] = "yaml: " + result["modules"]["yaml"]["error"]
else:
    try:
        import engine, steps, runtime, goal
        result["judge"] = {"ok": True}
    except Exception as error:
        result["judge"] = {"ok": False, "error": ("%s: %s" % (type(error).__name__, error))[-600:]}
print(json.dumps(result))
"""
# The offline demo's instances, copied from the repository's data/ (each one's card and graph), in the
# order a smaller demo keeps them: the smallest scale (m about 10^4) of three families, which the seed
# solves in about a second each.
DEMO_PROBLEMS = ("planted-long-1e4-1", "grid-nhard-1e4-1", "bad-gor-1e4-1")


def _object_of(value):
    """A mapping, or {} for anything else (a part of a workflow file that may be missing or odd)."""
    return value if isinstance(value, dict) else {}
STOPPED = (
    "The run was paused or stopped. Everything that finished is kept, and so is every session that was in "
    "flight (its CLI session and its working folder); Continue goes on from the records and resumes them."
)
STOPPED_RESEARCH = (
    "The research was paused or stopped. The papers folder keeps what was downloaded so far, and "
    "the session id was saved before the CLI started: Continue research resumes the session."
)
YAML_ERROR = (
    "The workflow file cannot be read as YAML, so nothing started. The YAML tab of Settings shows "
    "the line and column; fix it there and start again."
)
# Cancel and Delete change a run's folder only while no run.py works there (the folder's lock).
BUSY = "A run.py works in this records folder: pause it first."
# Where Delete moves a run (below the repository's ROOT): nothing is ever erased.
DELETED_RUNS = ("archive", "deleted-runs")
# Stop leftovers: the sweep of runner/leftovers.py, run by the runner's Python in a child process (the UI never
# imports the runner). It reads a list of sweeps ({run, folders, dry_run}) as JSON on stdin and prints the list of
# their answers ({found, killed, stuck, gone, errors}). The folders of a run get the temp folders of its sessions
# (runtime.run_temps), so that the UI asks what run.py's start sweeps (engine.sweep_start). The sweep never touches its
# caller or the caller's ancestors: this UI among them.
SWEEP = """
import json, pathlib, sys
import leftovers
try:
    import runtime
    missing = None
except Exception as error:
    runtime, missing = None, "%s: %s" % (type(error).__name__, error)
answers = []
for asked in json.loads(sys.stdin.read()):
    try:
        if asked.get("run") and runtime is not None:
            temps = [str(path) for path in runtime.run_temps(pathlib.Path(asked["run"]))]
            asked["folders"] = list(asked.get("folders") or []) + temps
        answer = leftovers.sweep(**asked)
        if asked.get("run") and runtime is None and isinstance(answer, dict):
            answer["errors"] = list(answer.get("errors") or []) + [
                "the temp folders of the run's sessions were not looked into (%s)" % missing]
        answers.append(answer)
    except Exception as error:
        answers.append({"errors": ["%s: %s" % (type(error).__name__, error)]})
print(json.dumps(answers, default=str))
"""
SWEEP_SECONDS = 120
SWEEP_FOLDER = None  # Where leftovers.py is: runner/ (settings.RUNNER) unless a test names another folder.
LIVE_LEFTOVERS = (
    "A run.py works on this run: what it started is its own, not left over, and the runner ends each call's "
    "leftovers itself. Pause it first to stop leftovers from here."
)
# What /api/usage tells of each call in flight (its session: the time of its earlier calls).
FLYING = ("id", "kind", "model_name", "step", "sub", "model", "backend", "student", "problem", "round",
          "iteration", "started", "activity", "live", "session")

# (text to look for at the end of a failed job's console, what to tell the user). {python} and {module} in a
# hint are filled in with the interpreter that ran the job and the package it missed.
HINTS = [
    (
        "Another run.py works in",
        (
            "Another `run.py` is working in the same records folder (it holds the folder's .lock): one started "
            "from a terminal, another UI, or a Continue pressed twice. Wait for it to end, or pause it (the "
            "Overview shows a run started outside the UI with a Pause button), then continue."
        ),
    ),
    ("Cannot start the flow", "The flow's records folder could not be worked out from the workflow file: see the line above, fix it in Settings."),
    ("No module named", (
        "The Python that runs run.py ({python}) is missing a required package{module}. Open System and use "
        "'Create environment', or pick an interpreter where requirements.txt is installed."
    )),
    (
        "not supported when using Codex with a ChatGPT account",
        (
            "The provider refused the model: the Codex CLI cannot use it with the ChatGPT account it is signed in "
            "to. Choose another model in Settings (for the models entry named in the error), or sign Codex in with "
            "an account that has it. ~/.codex/models_cache.json lists the models the CLI knows, which can include "
            "ones this account cannot use."
        ),
    ),
    (
        "does not support this model",
        (
            "The installed Claude Code is too old for this model. Update Claude Code with `claude update` (System "
            "lists the installed version), then continue: finished work is kept."
        ),
    ),
    (
        "the provider refused the request",
        (
            "The provider refused the request itself (its own words are in the error above): usually a model "
            "this account or CLI version cannot use, or a setting the model does not accept. Sending the same "
            "request again would not help. Fix the setting in Settings (or update the CLI), then continue: "
            "finished work is kept."
        ),
    ),
    ("Interrupted.", STOPPED),
]


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


def one(query, name, default=None):
    value = query.get(name)
    if isinstance(value, list):
        value = value[0] if value else None
    return default if value is None else value


def number(value, name, default, integer=True):
    """A numeric request value. Anything else is the caller's mistake (400), not a server error."""
    if isinstance(value, list):
        value = value[0] if value else None
    if value is None or value == "":
        return default
    try:
        if isinstance(value, bool):
            raise TypeError(value)
        if integer and isinstance(value, int):
            return value
        result = float(value)
        if not math.isfinite(result) or (integer and result != int(result)):
            raise ValueError(value)
    except (TypeError, ValueError, OverflowError):
        raise ApiError(400, f"'{name}' must be a {'whole ' if integer else ''}number.") from None
    return int(result) if integer else result


def clean(value):
    """Path text from a request. A NUL character is never part of a path, and the os functions raise on it."""
    text = "" if value is None else str(value)
    if "\x00" in text:
        raise ApiError(400, "That is not a valid path.")
    return text


def utf8(text):
    """The bytes to store for a text the page sent; a broken character is the request's fault."""
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise ApiError(400, "The text contains a character that cannot be stored as UTF-8.") from None


def csv_cell(value):
    """Spreadsheet programs run a cell that starts with = + - @, a tab or a carriage return as a formula.
    A leading apostrophe makes them show the text instead; numbers are left alone."""
    if isinstance(value, str) and value[:1] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + value
    return value


def dump(value):
    return json.dumps(value, ensure_ascii=False, default=str)


def json_line(value):
    """One JSON document on one line, with non-ASCII text kept readable. A text holding a broken character
    (a lone surrogate, which UTF-8 cannot store) is written with \\u escapes instead, so nothing is lost."""
    text = json.dumps(value, ensure_ascii=False, default=str)
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        return json.dumps(value, ensure_ascii=True, default=str).encode("ascii")


def within(path, root):
    try:
        return os.path.commonpath([str(path), str(root)]) == str(root)
    except ValueError:
        return False


def holds(folder, target):
    """True when `target` is `folder` or lies below it, decided by identity on disk: another letter case, a link
    or macOS's /System/Volumes/Data spelling of the same folder does not slip past a comparison of strings."""
    parts = Path(target).parts[1:]
    for cut in range(len(parts) + 1):
        try:
            if os.path.samefile(os.path.join(folder, *parts[cut:]), target):
                return True
        except (OSError, ValueError):
            continue
    return False


def same_place(first, second):
    """True when two paths are one file or folder on disk, however each is spelled."""
    try:
        return os.path.samefile(str(first), str(second))
    except (OSError, ValueError):
        return os.path.normcase(os.path.realpath(str(first))) == os.path.normcase(
            os.path.realpath(str(second))
        )


def shown(path):
    """A path the way the console shows it: relative to the repository when it lies inside."""
    try:
        return Path(path).resolve().relative_to(ROOT.resolve()).as_posix()
    except (OSError, ValueError):
        return str(path)


def now_text():
    """The local time with its offset, as the runner writes it (2026-10-07T09:12:03+02:00)."""
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")[:-2] + ":" + time.strftime("%z")[-2:]


def write_marker(path, value):
    """A small JSON file that a person may read (cancelled.json, deleted.json), written through a
    temporary file and a rename, so that a reader never sees half of it."""
    try:
        data = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    except UnicodeEncodeError:  # A folder name with a broken character: written with \u escapes.
        data = (json.dumps(value, indent=2) + "\n").encode("ascii")
    temporary = str(path) + ".tmp"
    try:
        with open(temporary, "wb") as stream:
            stream.write(data)
        os.replace(temporary, str(path))
    except OSError:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


@contextlib.contextmanager
def folder_lock(folder):
    """Hold <folder>/.lock the way run.py does (an exclusive flock, taken without waiting) while the
    UI changes a run's folder; 409 when a run.py works there. A run.py that starts meanwhile finds
    the folder locked and stops before it does anything. Without flock (Windows) the pid in the
    file says whether a run.py works there."""
    path = os.path.join(folder, scan.LOCK_FILE)
    if fcntl is None:
        if scan.lock_held(path):
            raise ApiError(409, BUSY)
        yield
        return
    handle = open(path, "a+", encoding="utf-8")  # noqa: SIM115 -- held while the folder changes
    try:
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ApiError(409, BUSY) from None
        yield
    finally:
        handle.close()


class FileAnswer:
    """What an endpoint returns to have a file's bytes sent as they are, not as JSON."""

    def __init__(self, path):
        self.path = path


def where(error):
    """`file.py:line` of the innermost frame of an exception, for a one-line report."""
    frames = traceback.extract_tb(error.__traceback__)
    return (
        f"{os.path.basename(frames[-1].filename)}:{frames[-1].lineno}"
        if frames
        else "unknown place"
    )


# A rejected request's body up to this size is read off the connection before it is closed.
DRAIN_BYTES = 1_000_000
DRAIN_SECONDS = 1.0
# One scan of a workflow file's records answers the page's requests for this long (App.records).
RECORDS_SECONDS = 10.0
# The same unexpected error is said again in the terminal after this long at the earliest.
REPORT_AGAIN_SECONDS = 600
_reported = {}  # what went wrong where -> when the terminal last said so
_reported_lock = threading.Lock()


def report(what, error):
    """One line in the terminal for an unexpected error, and not again for every poll that hits the same one.
    Set MH_UI_DEBUG=1 to get the traceback as well."""
    key = (what, type(error).__name__, where(error))
    with _reported_lock:
        fresh = time.time() - _reported.get(key, 0) > REPORT_AGAIN_SECONDS
        if fresh:
            if len(_reported) > 500:
                _reported.clear()
            _reported[key] = time.time()
    if not fresh:
        return
    try:
        if os.environ.get("MH_UI_DEBUG"):
            traceback.print_exception(type(error), error, error.__traceback__)
        text = " ".join(str(error).split())[:300]
        print(f"UI error in {what}: {key[1]}: {text} ({key[2]})", file=sys.stderr, flush=True)
    except (OSError, ValueError):
        pass  # The terminal is gone; the page still shows the error.


class App:
    def __init__(self, preferences):
        self.prefs = preferences
        self.jobs = Jobs(STATE_DIR / "jobs")
        self.lock = threading.RLock()
        self.setting_up = threading.Lock()  # Only one "create the environment" job may be started.
        self.contexts = {}
        self.run_folders = {}  # workflow file -> ((mtime, size), the records folder of its search)
        self.plans = {}  # run.py check's answers, a few seconds each
        self.probes = {}
        self.tool_versions = None
        self.index = {}
        self.records_kept = {}  # (workflow file, its text) -> (when, records()'s answer): see RECORDS_SECONDS
        self.roots = {str(ROOT.resolve()), str(STATE_DIR.resolve())}
        self.files = set()
        self.port = None
        # The workflow file chosen in this UI session (web_ui's --config, or a pick in the page). A shipped
        # template chosen this way is not replaced by workflow.local.yaml on the next bootstrap.
        self.explicit_config = None
        # Stop leftovers of a job also sweeps the run it worked on (see sweep_job).
        self.jobs.sweeper = self.sweep_job
        threading.Thread(target=self._warm, name="warm-up", daemon=True).start()
        # A "Create .venv" job that outlived the last UI: its result is applied here instead.
        for job in self.jobs.list(200):
            if job["kind"] == "setup" and (
                job["status"] in ("running", "stopping") or job["id"] in self.jobs.ended_unseen
            ):
                threading.Thread(target=self._adopt_setup, args=(job["id"],), daemon=True).start()

    # ------------------------------------------------------------------ interpreters
    def _warm(self):
        try:
            self.runner()
            self.tools()
        except (OSError, ValueError, subprocess.SubprocessError):
            return  # Warm-up only; the real calls report their own errors.

    def candidates(self):
        names = []
        if self.prefs.get("runner"):
            names.append(self.prefs.get("runner"))
        venv = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        if venv.is_file():
            names.append(str(venv))
        names.append(sys.executable)
        for name in ("python3.13", "python3.12", "python3.11", "python3", "python"):
            found = shutil.which(name)
            if found:
                names.append(found)
        unique = []
        for name in names:
            path = os.path.abspath(name)  # Not realpath: a venv's python is a link that must stay a link.
            if path not in unique and os.path.isfile(path):
                unique.append(path)
        return unique

    def probe(self, python, fresh=False):
        with self.lock:
            cached = self.probes.get(python)
            if cached and not fresh and time.time() - cached[0] < 300:
                return cached[1]
        try:
            # Run in runner/, where the modules of run.py are, so that "can this Python start the
            # runner" is asked of the runner's own imports.
            completed = subprocess.run([python, "-B", "-c", PROBE], capture_output=True, text=True,
                                       errors="replace", timeout=120, check=False, cwd=str(settings.RUNNER))
            lines = [line for line in completed.stdout.splitlines() if line.startswith("{")]
            result = json.loads(lines[-1]) if lines else {"error": (completed.stderr or "no output").strip()[-400:]}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            result = {"error": str(error)}
        result["python"] = python
        # "judge" keeps its v1 name in the answer: it says whether this Python imports the runner.
        result["usable"] = bool(result.get("version_ok") and (result.get("judge") or {}).get("ok"))
        with self.lock:
            self.probes[python] = (time.time(), result)
        return result

    def runner(self):
        """The interpreter used for run.py: the user's choice, else the first one that fully works."""
        chosen = self.prefs.get("runner")
        if chosen and os.path.isfile(chosen):
            return chosen
        partial = []
        for python in self.candidates():
            result = self.probe(python)
            if result.get("usable"):
                return python
            if result.get("version_ok"):  # New enough but missing packages: prefer the one that has PyYAML.
                has_yaml = ((result.get("modules") or {}).get("yaml") or {}).get("ok")
                partial.append((0 if has_yaml else 1, len(partial), python))
        return min(partial)[2] if partial else None

    def ready(self):
        python = self.runner()
        return bool(python and self.probe(python).get("usable"))

    def tools(self, fresh=False):
        with self.lock:
            if self.tool_versions and not fresh and time.time() - self.tool_versions[0] < 600:
                return self.tool_versions[1]
        found = {}
        for name in ("codex", "claude", "pdftotext", "git"):
            path = shutil.which(name)
            entry = {"path": path, "version": ""}
            if path and name != "pdftotext":
                try:
                    completed = subprocess.run([path, "--version"], capture_output=True, text=True,
                                               errors="replace", timeout=20, check=False)
                    entry["version"] = (completed.stdout or completed.stderr).strip().splitlines()[0][:120]
                except (OSError, IndexError, subprocess.SubprocessError) as error:
                    entry["version"] = f"could not run: {error}"
            found[name] = entry
        with self.lock:
            self.tool_versions = (time.time(), found)
        return found

    # ------------------------------------------------------------------ the workflow file
    def config_path(self, value):
        value = clean(value)
        if not value:
            raise ApiError(400, "No workflow file selected.")
        path = Path(os.path.expanduser(value))
        if not path.is_absolute():
            path = ROOT / path
        path = Path(os.path.realpath(str(path)))
        if path.suffix.lower() not in (".yaml", ".yml"):
            raise ApiError(400, "Workflow files must end in .yaml or .yml.")
        return path

    def context(self, value):
        """The workflow file as the server uses it (see _read_context), read again when the file changes."""
        path = self.config_path(value)
        if not path.is_file():
            raise ApiError(404, f"Workflow file not found: {path}")
        info = path.stat()
        signature = (info.st_mtime_ns, info.st_size)
        with self.lock:
            cached = self.contexts.get(str(path))
        # The prompt files the file names count too: an edit of one changes the figures of its text.
        if not cached or cached[0] != signature or cached[2] != self.marks(cached[1]["prompt_files"]):
            context = self._read_context(path)
            cached = (signature, context, self.marks(context["prompt_files"]))
            with self.lock:
                self.contexts[str(path)] = cached
        context = cached[1]
        # A folder can appear without the file changing, so it is looked up every time.
        for folder in context["paths"].values():
            if folder and os.path.isdir(folder):
                self.allow(folder)
        # Every figure this request weighs is weighed with this workflow file's token weights as they
        # are now (each request has a thread of its own).
        ledger.use_workflow(context["text"])
        return context

    @staticmethod
    def marks(files):
        """(modified time, size) of each file, or None for one that is not there: what tells a changed file."""
        found = []
        for name in files:
            try:
                info = os.stat(name)
                found.append((info.st_mtime_ns, info.st_size))
            except OSError:
                found.append(None)
        return found

    def _read_context(self, path):
        """What the server keeps of a workflow file: its text and outline (settings.read_config), the
        folders it names, which models entries are stand-ins, and whether the file is the offline demo."""
        found = settings.read_config(path)
        workflow = found["workflow"]
        folders = settings.folders_of(workflow)
        outline = found["outline"] or {}
        paths = {
            "run": settings.records_of(workflow, "search"),
            "research": settings.records_of(workflow, "research"),
            "problems": folders.get("problems", ""),
            "answers": folders.get("answers", ""),
            "papers": folders.get("papers", ""),
            "papers_archive": folders.get("papers_archive", ""),
        }
        # Which models entries are offline stand-in programs, by the program each command starts.
        # Each is judged on its own: one stand-in does not make the other calls free.
        entries = (workflow.models if workflow else {}) or {}
        stand_ins = {
            name: bool(ledger.is_fake(entry.get("command"))) if isinstance(entry, dict) else False
            for name, entry in entries.items()
        }
        used = [name for name, entry in (outline.get("models") or {}).items() if entry.get("used_by")]
        in_demo = settings.same_file(path.parent.parent, settings.DEMO_PARENT)
        context = {
            "path": str(path),
            "label": settings.short_label(path),
            "text": found["text"],
            "sha256": found["sha256"],
            "error": found["error"],
            "outline": outline,
            "warnings": outline.get("warnings") or [],
            "workflow": workflow,
            "prompt_files": [str(file) for file in (workflow.text_files.values() if workflow else [])],
            "paths": paths,
            "stand_ins": stand_ins,
            # The offline demo: nothing in the flows reaches a provider, wherever the file lives.
            "demo": bool(in_demo or (used and all(stand_ins.get(name) for name in used))),
            "template": settings.is_template(path),
            "read_only": settings.shipped_note(path),
            "modified": found["modified"],
            "pause_late_after_seconds": settings.pause_grace(workflow) + jobs.PAUSE_LATE_SECONDS,
        }
        for folder in (*paths.values(), str(path.parent)):
            self.allow(folder)
        return context

    @staticmethod
    def public(context):
        """What /api/workflow tells the page: no text (the page asks for it by key), no objects."""
        keys = ("path", "label", "sha256", "read_only", "error", "outline", "warnings", "stand_ins", "demo", "modified")
        return {key: context[key] for key in keys}

    def plan(self, context, fresh=False):
        """run.py check --json of the file (the flows, their warnings, what changed since the last start, what
        Continue does next, the calls of a round): a child process of the runner's Python; no model call,
        nothing written. Cached for a few seconds."""
        python = self.runner()
        if not python:
            return {"ok": False, "error": "No Python 3.11+ interpreter was found. Open System to choose or create one."}
        path = context["path"]
        marks = [python, path, context["modified"]]
        for folder in (context["paths"]["run"], context["paths"]["research"]):
            for name in ("now.json", "run.json", "rounds/index.json", scan.CANCELLED):
                try:
                    info = os.stat(os.path.join(folder, name))
                    marks.append((info.st_mtime_ns, info.st_size))
                except (OSError, TypeError, ValueError):
                    marks.append(None)
        key = str(marks)
        with self.lock:
            cached = self.plans.get(key)
            if cached and not fresh and time.time() - cached[0] < 12:
                return cached[1]
        argv = [python, "-B", str(settings.RUNNER / "run.py"), "check", "--config", path, "--json"]
        try:
            completed = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=240,
                                       check=False, cwd=str(ROOT))
            start = completed.stdout.find("{")
            if start >= 0:
                result = json.loads(completed.stdout[start:])
            else:
                result = {"ok": False, "error": (completed.stderr or "The runner printed nothing.").strip()[-800:]}
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            result = {"ok": False, "error": f"Could not ask the runner: {error}"}
        result["runner"] = python
        with self.lock:
            self.plans[key] = (time.time(), result)
            for old in [k for k, v in self.plans.items() if time.time() - v[0] > 600]:
                del self.plans[old]
        return result

    def allow(self, folder):
        """Let the API read below a folder that an opened workflow names, unless that would open up far more
        than a run's files: the filesystem root, the home folder, or a folder that contains the home folder
        or the repository."""
        if not isinstance(folder, str) or not folder:
            return False
        try:
            real = os.path.realpath(folder)
            home = os.path.realpath(os.path.expanduser("~"))
        except (OSError, ValueError):
            return False
        if (
            os.path.dirname(real) == real
            or within(home, real)
            or within(str(ROOT.resolve()), real)
            or holds(real, home)
            or holds(real, str(ROOT.resolve()))
        ):
            return False
        with self.lock:
            self.roots.add(real)
        return True

    def allowed(self, value):
        """Files the API may read: the repository, the UI state, and folders named by an opened workflow."""
        path = os.path.realpath(clean(value))
        with self.lock:
            if path in {os.path.realpath(f) for f in self.files}:
                return path
            for root in self.roots:
                if within(path, os.path.realpath(root)):
                    return path
        raise ApiError(403, "That path is outside the folders this UI is allowed to read.")

    # ------------------------------------------------------------------ who works on a run now
    def live(self, context, outside=None):
        """True while a search works on this workflow: one started here on its records folder, or one started
        outside the UI with this very workflow file (`outside`: those, when the caller already has them)."""
        run = context["paths"]["run"]
        for job in self.jobs.running(SEARCH_KINDS):
            if job.get("run_dir") == run:
                return True
        return bool(self.outside(context) if outside is None else outside)

    def outside(self, context, entries=None):
        """Searches started outside the UI (a terminal, another UI) that work on this run: they use this very
        workflow file, or another file whose records folder is this one (Save as writes such copies). A search
        on another run never counts, whatever its file is called."""
        found = self.jobs.external_searches() if entries is None else entries
        return [entry for entry in found if self.ours(entry, context)]

    def ours(self, entry, context):
        """Whether an outside process (an entry of Jobs.external_searches) works on this workflow's run."""
        if jobs.same_workflow(entry, context["path"]):
            return True
        run = context["paths"]["run"]
        if not run:
            return False
        if self.holds_lock(entry, run):
            return True
        for candidate in jobs.workflow_candidates(entry):
            other = self.run_folder_of(candidate)
            if other and same_place(other, run):
                return True
        return False

    @staticmethod
    def holds_lock(entry, folder, lock=scan.LOCK_FILE):
        """Whether an outside process (one entry of Jobs.external_searches) is the one holding <folder>/.lock,
        whatever workflow file it names: run.py writes its pid there once it has the lock. The file stays when
        the process ends, so a later process that got the same pid does not count: the holder started before
        the file was last written."""
        pid = scan.lock_holder(folder, lock)
        if pid is None or str(entry.get("pid")) != str(pid):
            return False
        try:
            written = os.stat(os.path.join(folder, lock)).st_mtime
            started = calendar.timegm(
                time.strptime(" ".join(str(entry.get("started")).split()), "%a %b %d %H:%M:%S %Y")
            )
        except (OSError, ValueError, OverflowError):
            return False
        return started <= written + 1

    def run_folder_of(self, path):
        """The records folder of the search that a workflow file names, cached by the file's size and mtime;
        None for anything else."""
        try:
            if not path.lower().endswith((".yaml", ".yml")) or not os.path.isfile(path):
                return None
            info = os.stat(path)
        except (OSError, ValueError):
            return None
        if info.st_size > 1_000_000:
            return None
        mark = (info.st_mtime_ns, info.st_size)
        with self.lock:
            cached = self.run_folders.get(path)
        if cached and cached[0] == mark:
            return cached[1]
        try:
            folder = settings.records_of(settings.read_config(path)["workflow"], "search") or None
        except (OSError, ValueError, TypeError, AttributeError):
            folder = None
        with self.lock:
            if len(self.run_folders) > 200:
                self.run_folders.clear()
            self.run_folders[path] = (mark, folder)
        return folder

    # ------------------------------------------------------------------ leftover processes
    def sweep(self, asked):
        """Run the sweep of runner/leftovers.py once for each entry of `asked` ({run, folders, dry_run}), in a child
        process of the runner's Python: the list of its answers (scan.sweep_shape). ValueError (in words for the page)
        when it cannot run."""
        python = self.runner()
        if not python:
            raise ValueError("No Python for run.py is set (System page): the sweep is the runner's, so nothing was looked for.")
        folder = Path(SWEEP_FOLDER or settings.RUNNER)
        if not (folder / "leftovers.py").is_file():
            raise ValueError("runner/leftovers.py is not there, so nothing was looked for.")
        try:
            completed = subprocess.run([python, "-B", "-c", SWEEP], input=json.dumps(asked), capture_output=True,
                                       text=True, errors="replace", timeout=SWEEP_SECONDS, check=False,
                                       cwd=str(folder))  # fmt: skip
        except (OSError, subprocess.SubprocessError) as error:
            raise ValueError(f"The sweep of runner/leftovers.py could not run: {error}") from error
        lines = [line for line in completed.stdout.splitlines() if line.startswith("[")]
        try:
            answers = json.loads(lines[-1])
        except (IndexError, ValueError):
            answers = None
        if not isinstance(answers, list) or len(answers) != len(asked):
            said = (completed.stderr or completed.stdout or "no output").strip().splitlines()[-1:] or ["no output"]
            raise ValueError(f"The sweep of runner/leftovers.py failed: {said[0][:400]}")
        return [scan.sweep_shape(answer) for answer in answers]

    @staticmethod
    def leftover_target(kind, folder):
        """A run whose leftovers can be looked for: {kind (search or research), name, folder, live, lock_pid, run,
        folders}, as run.py sweeps it when it starts. run is the tag the runner gives its processes (MH_RUN: the
        records folder, absolute and resolved); folders where a process that was left behind (launchd is its parent)
        belongs to the run whatever its tag says: the records folder (SWEEP adds the temp folders of its sessions)."""
        held = scan.lock_held(os.path.join(folder, scan.LOCK_FILE))
        real = os.path.realpath(folder)
        return {
            "kind": kind,
            "name": os.path.basename(folder.rstrip("/\\")),
            "folder": folder,
            "live": held,
            "lock_pid": scan.lock_holder(folder) if held else None,
            "run": real,
            "folders": [real],
        }

    def leftover_targets(self, context):
        """Every run of the runs folder (the search's) and every research session of the workflow file, as
        leftover_target gives them: a run started from a terminal is one of them too, and so is a run of the old
        format, whose leftovers carry no tag but were left behind in its folder."""
        found = []
        current, research = context["paths"]["run"], context["paths"]["research"]
        if current:
            for entry in scan.runs(os.path.dirname(current), current, skip=[research]):
                found.append(self.leftover_target("search", entry["folder"]))
        for folder in scan.research_sessions(research):
            found.append(self.leftover_target("research", folder))
        # A job of this UI that is still starting has not taken its folder's lock yet: its run is live too (a
        # research job: every session of its folder).
        for job in self.jobs.running(SEARCH_KINDS + ("research",)):
            research_job = job["kind"] == "research"
            folder = job.get("research_dir" if research_job else "run_dir")
            for target in found:
                place = os.path.dirname(target["folder"]) if research_job else target["folder"]
                if folder and target["kind"] == ("research" if research_job else "search") and same_place(folder, place):
                    target["live"] = True
        return found

    @staticmethod
    def sweep_of(target, dry_run):
        """The arguments of runner/leftovers.py's sweep for one target."""
        return {"run": target["run"], "folders": target["folders"], "dry_run": dry_run}

    def sweep_job(self, job):
        """What Stop leftovers of a job also does (Jobs.kill_strays): the sweep of the run the job worked on (a
        search's records folder; a research job's sessions). Not while the job runs, nor for a run a run.py works
        on now: the runner ends that run's leftovers itself. The answers put together ({found, killed, stuck, gone,
        errors}), None when there is nothing to sweep."""
        if job.get("status") in ("running", "stopping"):
            return None
        kind = job.get("kind")
        if kind in SEARCH_KINDS and job.get("run_dir"):
            targets = [self.leftover_target("search", job["run_dir"])] if os.path.isdir(job["run_dir"]) else []
        elif kind == "research" and job.get("research_dir"):
            targets = [self.leftover_target("research", folder) for folder in scan.research_sessions(job["research_dir"])]
        else:
            return None
        asked = [self.sweep_of(target, False) for target in targets if not target["live"]]
        if not asked:
            return None
        together = {key: [] for key in ("found", "killed", "stuck", "gone", "errors", "running")}
        for answer in self.sweep(asked):
            for key in together:
                together[key] += answer.get(key) or []
        return together

    def api_leftovers(self, query):
        """Leftover processes of the runs of this workflow file (see leftover_targets), looked for without stopping
        anything: {runs: [target + {found, stuck, error}], checked}. found is what a sweep would stop, stuck what
        is stuck while exiting (no signal ends it; a reboot clears it). A run that a run.py works on now is listed,
        not looked into (live)."""
        context = self.context(one(query, "config"))
        targets = self.leftover_targets(context)
        asked = [(target, self.sweep_of(target, True)) for target in targets if not target["live"]]
        failure = None
        try:
            answers = self.sweep([arguments for _, arguments in asked]) if asked else []
        except ValueError as error:
            failure, answers = str(error), []
        by_folder = {target["folder"]: answer for (target, _), answer in zip(asked, answers)}
        runs = []
        for target in targets:
            answer = by_folder.get(target["folder"])
            listed = (answer or {}).get("found") or []
            entry = dict(target, found=[], stuck=[], error=None)
            entry["stuck"] = [item for item in listed if scan.stuck_state(item.get("state"))]
            entry["found"] = [item for item in listed if not scan.stuck_state(item.get("state"))]
            if answer and answer.get("errors"):
                entry["error"] = "; ".join(answer["errors"])
            elif failure and not target["live"]:
                entry["error"] = failure
            runs.append(entry)
        return {"runs": runs, "checked": time.time(), "live_words": LIVE_LEFTOVERS}

    def post_leftovers_stop(self, body):
        """Stop leftovers of one run of this workflow file ({config, kind, name}: a run of the runs folder or a research
        session): runner/leftovers.py's sweep, which freezes, lists again, kills and checks. The answer says what
        really happened: {kind, name, folder, result: {found, killed, stuck, gone, running, errors}}; a process stuck
        while exiting stays (stuck), and one that could not be stopped is `running`. Not while a run.py works on that
        run (409)."""
        context = self.context(body.get("config"))
        kind, name = str(body.get("kind") or ""), clean(body.get("name") or "")
        target = next((t for t in self.leftover_targets(context) if t["kind"] == kind and t["name"] == name), None)
        if target is None:
            raise ApiError(404, f'There is no {kind or "run"} "{name}" of this workflow file.')
        if target["live"]:
            raise ApiError(409, LIVE_LEFTOVERS)
        try:
            result = self.sweep([self.sweep_of(target, False)])[0]
        except ValueError as error:
            raise ApiError(503, str(error)) from error
        return {"kind": kind, "name": name, "folder": target["folder"], "result": result}

    # ------------------------------------------------------------------ GET handlers
    def api_bootstrap(self, query):
        recent = self.prefs.get("recent_configs", [])
        configs = settings.list_configs(recent)
        last = self.prefs.get("last_config")
        selected = last if last and os.path.isfile(last) else None
        local = settings.WORKFLOWS / "workflow.local.yaml"
        chosen = bool(selected and self.explicit_config
                      and os.path.abspath(selected) == os.path.abspath(self.explicit_config))
        if local.is_file() and not chosen and (not selected or settings.is_template(selected)):
            # The workflow file for real runs: a shipped template left from an earlier session does not hide
            # it, but one asked for in this session (--config, or picked in the page) stays selected.
            selected = str(local.resolve())
        if not selected:
            mine = [c for c in configs if not c["template"] and c["kind"] == "workflow"]
            selected = (mine or configs or [{"path": None}])[0]["path"]
        return {
            "version": VERSION,
            "root": str(ROOT),
            "state_dir": str(STATE_DIR),
            "platform": sys.platform,
            "ui_python": {"executable": sys.executable, "version": sys.version.split()[0]},
            "efforts": settings.EFFORTS,
            # The efforts the pages offer for each program (low to max), and each Codex model's own
            # among them (Codex's sub-agents come with a model's sub_agents switch, not with an effort).
            "efforts_by_backend": settings.EFFORTS_BY_BACKEND,
            "model_efforts": settings.model_efforts(),
            "model_suggestions": settings.model_suggestions(),
            "configs": configs,
            "selected": selected,
            "pid": os.getpid(),
        }

    def api_configs(self, query):
        return {"configs": settings.list_configs(self.prefs.get("recent_configs", []))}

    def api_workflow(self, query):
        """The workflow file: its outline (every value with its line and the comment above it, every text with
        its figures, the flows), warnings, the models that are stand-ins. The texts themselves are not in it."""
        context = self.context(one(query, "path"))
        self.prefs.remember_config(context["path"])
        # A file the user chose in the page, not the page restoring its last one.
        if one(query, "pick") == "1":
            self.explicit_config = context["path"]
        return self.public(context)

    def api_workflow_text(self, query):
        """One text of the file by its key: texts.<name> (a text kept in a prompt file: that file, exactly),
        any other dotted path (a block, comments included: Edit as YAML), or no key: the whole file."""
        context = self.context(one(query, "path"))
        key = clean(one(query, "key", ""))
        workflow = context["workflow"]
        if not key:
            text = context["text"]
        elif key.startswith("texts.") and "." not in key[len("texts.") :]:
            found = (workflow.texts if workflow else {}).get(key[len("texts.") :])
            if not isinstance(found, str):
                raise ApiError(404, f"The file has no readable {key}.")
            text = found
        else:
            try:
                text = settings.runner_module("yamledit").block_text(context["text"], key)
            except settings.runner_module("yamledit").EditError as error:
                raise ApiError(404, str(error)) from error
        return {"text": text, "sha256": settings.sha256(text)}

    def api_plan(self, query):
        """What run.py makes of the file (`run.py check --json`): warnings, what changed since the last start,
        each flow's state and what Continue does next, the calls of a round. No model call, nothing written."""
        context = self.context(one(query, "path"))
        return self.plan(context, fresh=one(query, "fresh") == "1")

    def api_state(self, query):
        context = self.context(one(query, "config"))
        paths = context["paths"]
        late = context["pause_late_after_seconds"]
        # One look at the process table per request. `here` marks the processes that use this workflow file:
        # only those make the run live, and only those may be stopped from its page.
        external = [dict(entry, here=bool(self.ours(entry, context))) for entry in self.jobs.external_searches()]
        research_outside = [dict(entry, here=jobs.same_workflow(entry, context["path"]))
                            for entry in self.jobs.external_research()]
        for entry in external + research_outside:
            # The page calls a pause late after the workflow file's own number, not the UI's default.
            if entry.get("interrupted_at"):
                entry["pausing_until"] = entry["interrupted_at"] + late
        live = self.live(context, [entry for entry in external if entry["here"]])
        job = research_job = None
        for candidate in self.jobs.list(200):
            if candidate["kind"] == "research":
                if research_job is None and candidate.get("research_dir") == paths["research"]:
                    research_job = candidate
            elif job is None and candidate["kind"] in SEARCH_KINDS and candidate.get("run_dir") == paths["run"]:
                job = candidate
        run = None
        if paths["run"]:
            run = scan.run_state(paths["run"])
            if run.get("old_format_next_to_it"):
                run["old_format_next_to_it"]["command"] = self.import_command(
                    run["old_format_next_to_it"]["folder"], paths["run"], context["path"]
                )
            if run.get("format") == 1:
                # The records folder itself holds the old run: its copy goes to a new folder beside it.
                run["import_command"] = self.import_command(run["folder"], None, context["path"])
            run["at_work"] = self.at_work(paths["run"], run, live or bool(run.get("lock_pid")))
            if not live:
                # .lock stays after a search ends: its pid only means something while one runs.
                run["lock_pid"] = None
        research = scan.research_state(paths["research"], paths["papers"], paths["papers_archive"])
        session = research.get("session")
        if isinstance(session, dict) and session.get("format") == 2 and session.get("folder"):
            name = os.path.basename(session["folder"].rstrip("/\\"))
            session["clock"] = self.clock(
                os.path.join(session["folder"], scan.FIND_PAPERS),
                f"research:{name}/{scan.FIND_PAPERS}/",
                session.get("state") == "running",
            )
        state = {
            "now": time.time(),
            "live": live,
            "job": job,
            "running": self.jobs.running(),
            "external": external,
            "run": run,
            "pause_late_after_seconds": late,
            "research": research,
            "research_job": research_job,
            "external_research": research_outside,
            # Read on every request, so the page follows edits made to the files after it selected them.
            "stand_ins": context["stand_ins"],
        }
        # A search that paused or finished while no UI watched it ended with an unknown exit code: that is no
        # failure to explain.
        now_state = ((run or {}).get("now") or {}).get("state")
        settled = now_state in ("paused", "finished")
        ended = job and job["status"] in ("failed", "lost", "ended", "stopped")
        if ended and not (job["status"] == "ended" and settled):
            state["diagnosis"] = self.diagnose(job, context)
        return state

    @staticmethod
    def clock(folder, prefix, writing):
        """The newest call of a step's folder and its CLI session (ledger.session_clock): the clock of the
        step counts on from the time of the session's earlier calls (session.before). `writing`: a run.py
        works there, so a call without an end is still running. None when the folder holds no call, or
        its calls cannot be read."""
        try:
            return ledger.session_clock(folder, prefix, settle=not writing)
        except Exception as error:  # noqa: BLE001 -- the page goes on without the clock.
            report(f"the calls of {folder}", error)
            return None

    def at_work(self, records, run, writing):
        """The `at_work` of /api/state's run: the step that now.json names in its round (at work, or where
        the flow stopped) when it is an ask step with calls (scan.step_folder): its folder, the round and
        the step, and the clock of its newest call (see clock). None for any other step."""
        now = run.get("now") if isinstance(run.get("now"), dict) else {}
        folder = scan.step_folder(records, now) if run.get("exists") else None
        if not folder:
            return None
        relative = os.path.relpath(folder, records).replace(os.sep, "/")
        found = self.clock(folder, f"run:{relative}/", writing)
        if found is None:
            return None
        return dict(found, folder=folder, round=now.get("round"), step=now.get("step"))

    @staticmethod
    def import_command(old, new, config):
        """The command that imports a run of the old format into a new records folder of this version (the
        UI never runs it: it writes a new run folder, which the user chooses). Without `new` the importer
        puts the copy beside a records folder that is not empty, under a name that says when."""
        to = f" --to {shown(new)}" if new else ""
        return (
            f".venv/bin/python -B runner/import_v1_run.py --config {shown(config)} "
            f"--from-run {shown(old)} --from-memory memory{to}"
        )

    def api_rounds(self, query):
        """The problems x rounds view: rounds/index.json plus the live cells of the running round,
        and `reference`: the workflow file's scoring reference (settings.scoring_reference)."""
        context = self.context(one(query, "config"))
        run = context["paths"]["run"]
        if not run:
            raise ApiError(404, "This workflow file names no records folder for its search.")
        outline = context["outline"] or {}
        loops = [
            (step["id"], next((f["value"] for f in step["fields"] if f["key"] == "as"), None) or "item")
            for step in outline.get("steps") or []
            if step.get("kind") == "for_each"
        ]
        view = scan.rounds_view(run, loops, self.program_steps(context))
        view["reference"] = settings.scoring_reference(context["workflow"])
        return view

    @staticmethod
    def program_steps(context):
        """{for_each step: {inner step: profiled}} of the inner steps of the workflow file's for_each
        steps that run a program (kind run_program, profiled when its `profile` is true): the code
        search's runs, which the live cells and the evaluation detail read as such (scan.rounds_view)."""
        found = {}
        workflow = context.get("workflow")
        for name, step in (getattr(workflow, "steps", None) or {}).items():
            if not isinstance(step, dict) or step.get("kind") != "for_each":
                continue
            inner = {}
            for each in step.get("do") or []:
                if isinstance(each, dict) and each.get("kind") == "run_program" and isinstance(each.get("id"), str):
                    profile = each.get("profile")
                    inner[each["id"]] = profile is True or str(profile).strip().lower() == "true"
            if inner:
                found[name] = inner
        return found

    def api_library(self, query):
        """papers/ as the proposer reads it: index.md, the files, and the research session it came from."""
        context = self.context(one(query, "config"))
        papers = context["paths"]["papers"]
        if not papers:
            raise ApiError(404, "This workflow file names no papers folder.")
        return scan.library(papers, context["paths"]["research"], context["paths"]["papers_archive"])

    def api_library_archive(self, query):
        """The archived libraries (folders.papers_archive): the old contents of papers/ that Start
        research put away, newest first: {folder, items: [{name, at, from, names, size, index}]}."""
        context = self.context(one(query, "config"))
        return scan.papers_archive(context["paths"]["papers_archive"])

    def post_library_restore(self, body):
        """Bring an archived library back into papers/. What papers/ holds now (but .gitkeep) goes
        to the archive first, so nothing is lost; then the archived folder's files move in, and the
        emptied archive folder goes. papers/.gitkeep (tracked by git) stays as it is: an archived
        .gitkeep moves in only when papers/ has none. Not while a research works on the papers
        folder (409)."""
        context = self.context(body.get("config"))
        papers, archive = context["paths"]["papers"], context["paths"]["papers_archive"]
        name = clean(body.get("name") or "")
        if not papers or not archive:
            raise ApiError(404, "This workflow file names no papers folder or no papers_archive folder.")
        source = os.path.join(archive, name)
        if not name or "/" in name or "\\" in name or name.startswith(".") or not os.path.isdir(source):
            raise ApiError(404, "That archived library does not exist.")
        research = context["paths"]["research"]
        for session in scan.unfinished_research_sessions(research):
            if scan.lock_held(os.path.join(session, scan.LOCK_FILE)):
                raise ApiError(409, "A research session is running: pause it first.")
        os.makedirs(papers, exist_ok=True)
        swapped = None
        current = [n for n in os.listdir(papers) if n != ".gitkeep"]
        if current:
            swapped = time.strftime("%Y-%m-%d %H.%M.%S")
            while os.path.exists(os.path.join(archive, swapped)):
                swapped += "+"
            target = os.path.join(archive, swapped)
            os.makedirs(target)
            for entry in current:
                os.rename(os.path.join(papers, entry), os.path.join(target, entry))
            with open(os.path.join(target, "archived.json"), "w", encoding="utf-8") as stream:
                stream.write(json.dumps({"from": papers, "at": now_text(), "names": current, "by": "restore of " + name}) + "\n")
        for entry in os.listdir(source):
            if entry == "archived.json" or (entry == ".gitkeep" and os.path.lexists(os.path.join(papers, entry))):
                os.unlink(os.path.join(source, entry))
            else:
                os.rename(os.path.join(source, entry), os.path.join(papers, entry))
        os.rmdir(source)
        return {"restored": name, "archived_current_as": swapped}

    def api_library_file(self, query):
        """One file of papers/, as bytes (the page opens it as a blob)."""
        context = self.context(one(query, "config"))
        papers = context["paths"]["papers"]
        name = clean(one(query, "name", ""))
        path = os.path.realpath(os.path.join(papers, name)) if papers and name else ""
        if not path or not within(path, os.path.realpath(papers)) or not os.path.isfile(path):
            raise ApiError(404, "That file is not in the papers folder.")
        return FileAnswer(path)

    def post_run_pause_after(self, body):
        """Plan (round N) or clear (round null) "Pause after round N": <records>/pause-after.json, which the
        running flow reads at every round boundary (so it can be set, moved or cleared while it runs)."""
        context = self.context(body.get("config"))
        run = context["paths"]["run"]
        if not run:
            raise ApiError(404, "This workflow file names no records folder for its search.")
        file = os.path.join(run, "pause-after.json")
        wanted = body.get("round")
        if wanted in (None, ""):
            try:
                os.unlink(file)
            except FileNotFoundError:
                pass
            return {"round": None}
        wanted = number(wanted, "round", None)
        if wanted is None or wanted < 1:
            raise ApiError(400, "'round' must be a whole number of rounds, 1 or more.")
        os.makedirs(run, exist_ok=True)
        temporary = file + ".tmp"
        with open(temporary, "w", encoding="utf-8") as stream:
            stream.write(json.dumps({"round": wanted, "at": now_text()}) + "\n")
        os.replace(temporary, file)
        return {"round": wanted}

    # ------------------------------------------------------------ the runs: History, Cancel, Delete
    # A run is one search in a records folder of its own, named by the folder. folders.run names the
    # current run; the folder that holds it is the runs folder, where every run stays until Delete.
    def runs_folder(self, context):
        """(the runs folder, the current run's folder): the folder that holds folders.run, and the
        folder folders.run names (which need not exist yet)."""
        current = context["paths"]["run"]
        if not current:
            raise ApiError(404, "This workflow file names no records folder for its search.")
        return os.path.dirname(current), current

    def run_named(self, context, name):
        """The folder of the run `name` of the runs folder: a folder right inside it that holds a
        run; never the research flow's records, a link, or a path that leads anywhere else (404)."""
        parent, _ = self.runs_folder(context)
        folder = scan.run_folder(parent, name, skip=[context["paths"]["research"]])
        if folder is None:
            raise ApiError(404, f'There is no run "{name}" in {shown(parent)}.')
        return folder

    def api_runs(self, query):
        """The History page: every run of the runs folder, newest first (scan.runs), with the runs
        folder (parent) and the folder that folders.run names now (current)."""
        context = self.context(one(query, "config"))
        parent, current = self.runs_folder(context)
        found = scan.runs(parent, current, skip=[context["paths"]["research"]])
        return {"parent": parent, "current": current, "runs": found}

    def api_runs_view(self, query):
        """One run of the History page as Markdown: its run index (rounds/index.md), or for a run of
        the old format a short table made from its rounds.json and paused.json."""
        context = self.context(one(query, "config"))
        name = clean(one(query, "name", ""))
        folder = self.run_named(context, name)
        view = scan.run_view(folder, shown(folder))
        return {"name": name, "folder": folder, **view}

    def post_run_cancel(self, body):
        """Cancel the current run for good: <records>/cancelled.json says when, by whom, after which
        round and in what state. Nothing is moved or deleted: the run stays in the runs folder
        (History lists it; only Delete moves it out), and the page's next Start asks for a new run
        name, that is a new records folder. Cancelling again changes nothing: the marker that is
        there is the answer. Not while a run.py works in the folder, or a search on it is starting
        (409): the marker is written holding the folder's lock."""
        context = self.context(body.get("config"))
        run = context["paths"]["run"]
        if not run or not scan.is_run(run):
            raise ApiError(404, "There is no run to cancel.")
        self._not_while_live(context)
        with folder_lock(run):
            marker = scan.cancelled(run)
            if marker is None:
                marker = {"at": now_text(), "by": "web UI", **scan.where_it_stands(run)}
                write_marker(os.path.join(run, scan.CANCELLED), marker)
        return {"cancelled": marker, "folder": run}

    def post_run_delete(self, body):
        """Delete a run: its folder is moved, whole, to the repository's
        archive/deleted-runs/<name>-<YYYYMMDD-HHMMSS>/, with a deleted.json there (when, from where,
        by whom). Nothing is erased, and this is the only way a run leaves the runs folder. Not
        while a run.py works there, or a search on the current run is starting (409): the move
        holds the folder's lock. The current run may be deleted too: folders.run then names a
        folder that is not there, and the next Start begins a new run in it."""
        context = self.context(body.get("config"))
        name = clean(body.get("name"))
        folder = self.run_named(context, name)
        was_current = same_place(folder, context["paths"]["run"])
        if was_current:
            self._not_while_live(context)
        place = ROOT.joinpath(*DELETED_RUNS)
        with folder_lock(folder):
            place.mkdir(parents=True, exist_ok=True)
            stamp = f"{name}-{time.strftime('%Y%m%d-%H%M%S')}"
            target, number = place / stamp, 1
            while os.path.lexists(str(target)):  # Two runs of one name deleted in the same second.
                number += 1
                target = place / f"{stamp}-{number}"
            shutil.move(folder, str(target))
        note = {"at": now_text(), "from": folder, "by": "web UI"}
        try:
            write_marker(target / "deleted.json", note)
        except OSError as error:
            message = f"The run was moved to {target}, but its deleted.json was not written: {error}"
            raise ApiError(500, message) from None
        return {"moved_to": str(target), "was_current": was_current}

    def _not_while_live(self, context):
        """409 while a search works on the current run, as for Start: one this UI started a moment
        ago has not taken the folder's lock yet (the lock alone would let Cancel or Delete in), and
        one started outside the UI is found in a fresh process table."""
        jobs.process_table(fresh=True)  # A search started a moment ago must be seen.
        if self.live(context):
            raise ApiError(409, BUSY)

    def diagnose(self, job, context=None):
        """Turn the end of a failed job's console into a plain explanation and a next step."""
        kind = job.get("kind")
        stopped = STOPPED_RESEARCH if kind == "research" else STOPPED
        if job.get("stop_requested"):
            # A run that was force-stopped (the user's click, after a pause that took too long) saved
            # nothing more: Continue goes on from what was last saved.
            killed = [jobs.FORCED_RESEARCH if kind == "research" else jobs.FORCED] if job.get("forced") else []
            return {
                "summary": "Stopped on request.",
                "hints": [stopped, *killed],
                "exit_code": job.get("exit_code"),
            }
        tail = self.jobs.tail(job["id"], 0)["text"]
        lines = [line.strip() for line in tail.splitlines() if line.strip()]
        summary = ""
        for line in reversed(lines):
            if line.startswith(("Error:", "Interrupted")) or "Error" in line[:40]:
                summary = line
                break
        recent = tail[-6000:]
        hints = []
        for marker, hint in HINTS:
            if marker not in recent:
                continue
            if "{python}" in hint:
                hint = self._python_hint(hint, job, recent)
            if hint is STOPPED:
                hint = stopped
            if hint not in hints:
                hints.append(hint)
        if re.search(r"\.ya?ml:\d+:\d+: ", recent) and YAML_ERROR not in hints:
            hints.insert(0, YAML_ERROR)  # run.py's one stop besides the lock: path:line:column: message
        if not summary:
            # Nothing that reads like an error: say how the process ended, not just what it printed last.
            code = job.get("exit_code")
            if isinstance(code, int) and code < 0:
                try:
                    name = signal.Signals(-code).name
                except ValueError:
                    name = f"signal {-code}"
                summary = f"The process was ended from outside ({name}) and printed no error."
                hints = hints or [stopped]
            elif code is None:
                summary = (
                    "Its exit status is unknown: it was started by an earlier run of the UI, and this one can "
                    "see that it ended, but not how."
                    if job.get("status") == "ended"
                    else "How the process ended was not recorded: the UI was not watching it then."
                )
            else:
                summary = f"The process exited with code {code} and printed no error."
            if lines:
                summary += f" The last line it printed: {lines[-1]}"
        return {"summary": summary[:1200], "hints": hints[:3], "exit_code": job.get("exit_code")}

    def _python_hint(self, hint, job, recent):
        """Name the interpreter that failed (the one the job ran: run.py's) and the package it missed."""
        argv = job.get("argv") or []
        python = (argv[0] if argv else "") or self.runner() or "python"
        modules = re.findall(r"No module named '?([\w.]+)", recent)
        return hint.format(python=python, module=f" ({modules[-1]})" if modules else "")

    def warm(self):
        """Read the last workflow file's records once, in the background when the UI starts: the first
        scan reads every call's files, which takes a while on a network file system."""
        try:
            last = self.prefs.get("last_config")
            if last:
                self.records(self.context(last))
        except Exception:  # noqa: BLE001 -- a warm-up that fails leaves the first page to do it.
            pass

    def records(self, context, fresh=False):
        """Every call the ledger lists for a workflow file (the search's calls, then the research sessions'),
        with "running" settled against what runs now. A page asks for several views at once: one scan
        answers every request of the next RECORDS_SECONDS, unless fresh."""
        key = (context["path"], context["text"])
        with self.lock:
            kept = self.records_kept.get(key)
        if not fresh and kept and time.monotonic() - kept[0] < RECORDS_SECONDS:
            return kept[1]
        answer = self._records(context)
        with self.lock:
            self.records_kept = {key: (time.monotonic(), answer)}
        return answer

    def _records(self, context):
        paths = context["paths"]
        live = self.live(context) or scan.lock_held(os.path.join(paths["run"], scan.LOCK_FILE))
        books = ledger.price_books({}, context["text"])
        calls = []
        if paths["run"]:
            calls += ledger.scan_run(paths["run"], books=books)
        if paths["research"]:
            calls += ledger.scan_research(paths["research"], books=books)
        result = []
        for call in calls:
            identifier = str(call.get("id") or "")
            if identifier.startswith("research:"):
                # A research session works while the run.py that holds its folder's lock does.
                session = identifier[len("research:") :].split("/")[0]
                writing = scan.lock_held(os.path.join(paths["research"], session, scan.LOCK_FILE))
            else:
                writing = live
            if call.get("retry_pending") and writing:
                call = dict(call, status="retrying")  # runtime waits to try that request again.
            if call.get("status") == "running":
                if not writing:
                    # Nothing that could still record this call runs any more (run.py itself was killed):
                    # the ledger reads what its event stream holds instead.
                    call = ledger.interrupted(call)
                else:
                    # In flight: what its event stream says so far (a lower bound, never a bare 0).
                    stream = os.path.join(call["path"], "stdout.jsonl")
                    activity = ledger.last_activity(stream, call["backend"]) if call.get("stream_bytes") else ""
                    live_estimate = ledger.live_estimate(stream, call["backend"], call.get("prompt_bytes") or 0)
                    call = dict(call, activity=activity, live=live_estimate)
            result.append(call)
        # The calls of one session again, with the times of the calls that were settled just now.
        ledger.link_sessions(result)
        with self.lock:
            self.index[context["path"]] = {call.get("id"): call for call in result}
        return result, live

    def record(self, query, fresh=False):
        context = self.context(one(query, "config"))
        identifier = one(query, "id", "")
        with self.lock:
            found = None if fresh else (self.index.get(context["path"]) or {}).get(identifier)
        if not found:
            self.records(context, fresh=True)
            with self.lock:
                found = (self.index.get(context["path"]) or {}).get(identifier)
        if not found:
            raise ApiError(404, "That call is no longer on disk.")
        return found

    def api_ledger(self, query):
        context = self.context(one(query, "config"))
        run = context["paths"]["run"]
        calls, live = self.records(context)
        runs = {
            run_id: dict(entry, name=os.path.basename(run.rstrip("/\\")))
            for run_id, entry in (scan.run_index(run) if run else {}).items()
        }
        return {
            "calls": calls,
            "live": live,
            "runs": runs,
            "current_run": next(iter(runs), None),
            "records": run,
            "students": ledger.workflow_students(context["text"]),
            "now": time.time(),
        }

    def run_calls(self, context):
        """(the calls of the search of the selected workflow file, run id, records folder, live): the
        ledger's rows of this run only, not the research sessions'."""
        calls, live = self.records(context)
        run = context["paths"]["run"]
        run_id = next(iter(scan.run_index(run) if run else {}), None)
        return [call for call in calls if call.get("records") == "run"], run_id, run, live

    @staticmethod
    def episodes_of(calls):
        """{solver folder: launch.json} of the harness runs the base model calls belong to."""
        found = {}
        for call in calls:
            if call.get("kind") not in ("base_model", "student") or not call.get("path"):
                continue
            solver = os.path.dirname(str(call["path"]))
            if solver not in found:
                found[solver] = ledger.read_object(os.path.join(solver, "launch.json"))
        return found

    @staticmethod
    def deadlines(calls, episodes):
        """When each harness run that has not ended reaches its whole-problem time limit (epoch
        seconds): the limit is on active time, so run.py's state.json (its active seconds as of its
        last write) says how much is left, and a run that is paused or ended has no deadline. A run
        without a state.json (an older one) counts from its launch.json's start. Runs without a
        limit are left out."""
        found = []
        for solver, launch in episodes.items():
            if os.path.isfile(os.path.join(solver, "result.json")):
                continue
            limit = ledger.measure((launch.get("limits") or {}).get("problem_timeout_seconds"))
            if not limit:
                continue
            state = ledger.read_object(os.path.join(solver, "state.json"))
            if state.get("status") in ("paused", "done", "limit"):
                continue
            written = (ledger.stat(os.path.join(solver, "state.json")) or (0, None))[1]
            active = ledger.measure(state.get("active_seconds"))
            if written and active is not None:
                found.append(written + max(0.0, limit - active))
                continue
            started = (ledger.stat(os.path.join(solver, "launch.json")) or (0, None))[1]
            if started:
                found.append(started + limit)
        return found

    @staticmethod
    def episode_names(calls, episodes):
        """{episode folder name (monitor.jsonl's key): "problem, round"} for the run's harness runs."""
        names = {}
        rows = {os.path.dirname(str(call.get("path") or "")): call for call in calls}
        for solver, launch in episodes.items():
            folder = launch.get("episode")
            call = rows.get(solver) or {}
            if isinstance(folder, str) and folder:
                label = f"{call.get('problem') or '?'} · round {call.get('round') or '?'}"
                names[os.path.basename(folder.rstrip("/\\"))] = {"label": label, "solver": solver}
        return names

    def limits_of(self, calls, run_dir, episodes, live):
        """The weekly-limit panel: the Codex reading with its history and projection, and the 7-day
        utilization Claude Code reported last in one of the run's Claude Code calls. The running
        problems' time limits count only while a search runs."""
        deadlines = self.deadlines(calls, episodes) if live else []
        found = measures.weekly(run_dir, deadlines)
        streams = [
            os.path.join(str(call["path"]), "stdout.jsonl")
            for call in sorted(calls, key=lambda c: c.get("started") or 0, reverse=True)
            if call.get("backend") == "claude" and call.get("path")
        ]
        found["claude"] = measures.claude_limits(streams[:40])
        # What used the window since the run started: this run, the account's other Codex sessions,
        # and what neither explains (estimates at the rate card of limits.py).
        measures.attribute(found, calls)
        found["pauses_supported"] = measures.pauses_supported(run_dir)
        return found

    def memory_of(self, run_dir, names):
        found = measures.run_memory(run_dir, {name: entry["label"] for name, entry in names.items()})
        if found:
            for entry in found["current"] + found["episodes"]:
                known = names.get(entry["name"])
                entry["solver"] = known["solver"] if known else None
        return found

    def api_usage(self, query):
        """What the selected run has used so far, small enough to poll from the Overview every ~10 s:
        `totals` (overall, by role, by model, by harness and by problem: exact tokens by kind of the calls
        that have figures, and apart from them `in_flight`, the live estimate of the calls still running),
        the calls in flight one by one, the weekly limit (limits_of) and the memory (RAM) of the run.
        `unreported` counts calls that ended with no usage on record, `partial` those whose figures were
        read from their event stream and `lower_bound` those whose figures are only a lower bound.
        `throttle`: how many runs of the running for_each step may go at once
        (runner.adaptive_parallel)."""
        context = self.context(one(query, "config"))
        calls, run_id, run_dir, live = self.run_calls(context)
        episodes = self.episodes_of(calls)
        names = self.episode_names(calls, episodes)
        flying = []
        now = time.time()
        for call in calls:
            if call.get("status") != "running":
                continue
            flying.append({key: call.get(key) for key in FLYING})
            flying[-1]["elapsed"] = max(0.0, now - call["started"]) if call.get("started") else None
        # A search makes calls that wait and have time limits.
        limits = self.limits_of(calls, run_dir, episodes, live)
        memory = self.memory_of(run_dir, names)
        # The series of the charts change little between two polls: `series=0` leaves them out (the
        # page asks for them about once a minute).
        trimmed = one(query, "series", "1") == "0"
        if trimmed:
            limits["history"] = None
            if memory:
                memory["series"] = None
        return {
            "run_id": run_id,
            "live": live,
            "totals": ledger.usage_totals(calls),
            "in_flight": sorted(flying, key=lambda item: item.get("started") or 0),
            "limits": limits,
            "memory": memory,
            # Calls waiting to be tried again after a short outage (the runner's waiting.json); only
            # a search that runs now can have them.
            "waiting": measures.waiting(run_dir) if live else None,
            # How many runs of the running for_each step may go at once now (the runner's
            # throttle.json, runner.adaptive_parallel); only a search that runs now has one.
            "throttle": measures.throttle(run_dir) if live else None,
            "students": ledger.workflow_students(context["text"]),
            "series": not trimmed,
            "now": now,
        }

    def api_tokens(self, query):
        """The tokens of a part of the selected run (tokenviews.answer): the calls that `round`,
        `problem` (or `dir`, an evaluation's folder) and `role` pick, every filter optional (none:
        the whole run, what /api/usage counts). `totals` are ledger.usage_totals of those calls,
        `calls` the calls in time order (calls=0 leaves them out), `series` the weighted tokens
        and the tokens used over time per role (series=0 leaves it out). A filter that matches no
        call gives an empty scope, never an error; there is a note only when the filter itself is
        malformed (a round that is not a whole number, a folder that is no evaluation of this run)."""
        context = self.context(one(query, "config"))
        calls, run_id, run_dir, live = self.run_calls(context)
        return tokenviews.answer(
            calls,
            run_dir=run_dir,
            live=live,
            run_id=run_id,
            round_=clean(one(query, "round", "")),
            problem=clean(one(query, "problem", "")),
            role=clean(one(query, "role", "")),
            folder=clean(one(query, "dir", "")),
            series=one(query, "series", "1") != "0",
            with_calls=one(query, "calls", "1") != "0",
        )

    def post_retry_now(self, body):
        """Ask the search that runs a workflow file to try every waiting call again at once: create
        <records>/retry-now, which the runner looks for while calls wait (and deletes)."""
        context = self.context(body.get("config") if isinstance(body, dict) else None)
        run_dir = context["paths"]["run"]
        if not run_dir or not os.path.isfile(os.path.join(run_dir, "now.json")):
            raise ApiError(404, "This workflow file has no run yet.")
        if not self.live(context):
            raise ApiError(409, "No search of this run is running now: nothing waits.")
        if measures.waiting(run_dir) is None:
            raise ApiError(409, "No call of this run is waiting now.")
        path = os.path.join(run_dir, "retry-now")
        with open(path, "a", encoding="utf-8"):
            pass
        return {"created": path}

    def api_memory(self, query):
        """The memory (RAM) of the run (monitor.jsonl: total, each episode, peak so far, series), or with
        `episode` (a solver-NNN folder) that episode's samples by role and its summary."""
        context = self.context(one(query, "config"))
        episode = one(query, "episode", "")
        if episode:
            folder = self.allowed(episode)
            found = measures.episode_memory(folder)
            if found is None:
                raise ApiError(404, "No memory sample is recorded for that harness run.")
            return found
        calls, _, run_dir, _ = self.run_calls(context)
        episodes = self.episodes_of(calls)
        return {"memory": self.memory_of(run_dir, self.episode_names(calls, episodes))}

    def api_call(self, query):
        # Opened from any page: read the rows again so the header is not an earlier poll's.
        return ledger.call_detail(self.record(query, fresh=True))

    def api_call_timeline(self, query):
        return ledger.call_timeline(self.record(query), max(0, number(query.get("offset"), "offset", 0)))

    def api_call_line(self, query):
        return {"text": ledger.call_line(self.record(query), number(query.get("line"), "line", 0))}

    def api_evaluation(self, query):
        """One problem of one round: the solver's tries and calls, the judge's tries and its answer as
        given, the verdict; of a program's run (the code search), its timed and profiled runs, the
        checker's verdict, the profile and the problem's card (scan.evaluation_detail). `dir` is the
        problem's folder, rounds/NN/evaluation/problem_<id>."""
        context = self.context(one(query, "config"))  # (the folders it names are the ones `dir` may be in)
        folder = self.allowed(one(query, "dir", ""))
        if not os.path.isdir(folder):
            raise ApiError(404, "No evaluation is recorded in that folder yet.")
        # The for_each step whose item it is: rounds/NN/<step>/<item> (<step>-N for a later visit).
        step = os.path.basename(os.path.dirname(os.path.abspath(folder)))
        programs = self.program_steps(context)
        inner = programs.get(step) or programs.get(step.rpartition("-")[0] if step.rpartition("-")[2].isdecimal() else step)
        found = scan.evaluation_detail(folder, inner, context["paths"].get("problems") or None)
        if found is None:
            raise ApiError(404, "That folder is not a problem of a round's evaluation.")
        return found

    def api_round_time(self, query):
        """Where one round's program spent its running time (scan.round_time): per instance and by
        function over the instances' profiles. `round` is its number, `step` the for_each step whose
        runs it reads (by default the first that runs a program); its newest visit counts."""
        context = self.context(one(query, "config"))
        run = context["paths"]["run"]
        if not run:
            raise ApiError(404, "This workflow file names no records folder for its search.")
        try:
            number = int(one(query, "round", ""))
        except ValueError:
            raise ApiError(400, "round must be a round's number.") from None
        loops = dict(
            (step["id"], next((f["value"] for f in step["fields"] if f["key"] == "as"), None) or "item")
            for step in (context["outline"] or {}).get("steps") or []
            if step.get("kind") == "for_each"
        )
        step = one(query, "step", "") or next((name for name in self.program_steps(context) if name in loops), "")
        if step not in loops:
            raise ApiError(404, f"{step} is not a for_each step of this workflow file." if step
                           else "This workflow file has no for_each step that runs a program.")
        base = os.path.join(run, "rounds", f"{number:02d}")
        visits = [name for name in (os.listdir(base) if os.path.isdir(base) else [])
                  if name == step or (name.startswith(step + "-") and name[len(step) + 1:].isdecimal())]
        visits.sort(key=lambda name: int(name.rpartition("-")[2]) if name != step else 1)
        found = scan.round_time(os.path.join(base, visits[-1]), loops[step]) if visits else None
        if found is None:
            raise ApiError(404, f"Round {number} has no runs of {step} recorded yet.")
        return found

    # ------------------------------------------------------------------ the problem set (Problems page)
    def problem_set(self, context):
        """The selected workflow's problem set as problems.listing reads it, with its answer files."""
        return problems.listing(context["paths"].get("problems") or "", answers=context["paths"].get("answers") or "")

    def problems_answer(self, context):
        found = self.problem_set(context)
        if found["mode"] == "folder":
            self.allow(found["path"])
        found["read_only"] = self._problems_read_only(context, found)
        found["answers_read_only"] = self._writable(found["answers_dir"], "answers")
        # Only the problems the run read from this folder are compared (a step may read others too).
        run = context["paths"]["run"]
        found["run"] = problems.run_check(run, found["problems"], found["path"] or None)
        if found["run"] is not None:
            found["run"]["live"] = self.live(context)
        # Each problem's figures in the scoring reference, for the tooltip of its row (None without one).
        found["reference"] = settings.scoring_reference(context["workflow"])
        return found

    def api_problems(self, query):
        """The problem set of the selected workflow: every problem with its file, statement and answer files,
        what run.py would refuse, and whether the run in the run folder would still accept it."""
        return self.problems_answer(self.context(one(query, "config")))

    def _writable(self, folder, what):
        """Why the Problems page may not write in this folder ('' when it may). Inside the repository only
        train/, data/, jobs/, answers/ and runs/ are written; elsewhere any folder an opened workflow may name (see allow)."""
        if not folder:
            return f"No {what} folder is set in this workflow."
        real = os.path.realpath(folder)
        try:
            inside = os.path.relpath(real, os.path.realpath(str(ROOT)))
        except ValueError:  # Another drive on Windows.
            inside = os.pardir
        top = inside.split(os.sep)[0]
        if top != os.pardir and top not in ("jobs", "train", "data", "answers", "runs"):
            return (f"For safety the UI writes {what} inside this repository only in train/, data/, jobs/, answers/ "
                    f"and runs/; "
                    f"{real} is elsewhere in it.")
        if not self.allow(real):
            return (
                f"For safety the UI does not write {what} in {real}: it is the top of a disk, your home folder "
                "or a folder that holds this repository."
            )
        return ""

    def _problems_read_only(self, context, found):
        """Why problem files cannot be added or changed here ('' when they can)."""
        if found["mode"] == "unset":
            return "No problem folder is set. Set folders.problems in Settings; the shipped workflow uses ../train."
        path = found["path"]
        if found["mode"] == "missing" and not os.path.isdir(os.path.dirname(path)):
            return f"The problem folder {path} does not exist."
        return self._writable(path, "problems")

    def _problem_folder(self, context, create=False):
        """The problem folder a change is made in, created when `create` and only its last part is missing."""
        found = self.problem_set(context)
        reason = self._problems_read_only(context, found)
        if reason:
            raise ApiError(403 if "safety" in reason else 400, reason)
        folder = os.path.realpath(found["path"])
        if not os.path.isdir(folder):
            if not create:
                raise ApiError(400, f"The problem folder {folder} does not exist.")
            os.mkdir(folder)
        return folder, found

    def _answers_folder(self, context, create=False):
        answers = context["paths"].get("answers") or ""
        reason = self._writable(answers, "answers")
        if reason:
            raise ApiError(403 if "safety" in reason else 400, reason)
        folder = os.path.realpath(answers)
        if not os.path.isdir(folder):
            if not create or not os.path.isdir(os.path.dirname(folder)):
                raise ApiError(400, f"The answers folder {folder} does not exist.")
            os.mkdir(folder)
        return folder

    @staticmethod
    def _changing(action, *arguments, **options):
        """Make one change on disk; a refusal or a failed write is the user's to read."""
        try:
            return action(*arguments, **options)
        except problems.Refused as error:
            raise ApiError(error.status, str(error)) from error
        except OSError as error:
            raise ApiError(400, f"The change was not made: {error.strerror or error}") from error

    def _problem_row(self, found, body):
        name = str(body.get("file") or "")
        row = next((row for row in found["problems"] if row["file"] == name), None)
        if row is None:
            raise ApiError(409, f"{name or 'That problem'} is no longer in the problem folder. Refresh the page.")
        return row

    @staticmethod
    def _statement_data(body, what):
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, f"The {what} is empty. run.py refuses an empty problem file; write the text first.")
        if "\x00" in text:
            # run.py refuses a problem file with a NUL byte, and with it the whole problem folder.
            raise ApiError(
                400,
                f"The {what} contains a NUL character (often pasted from a binary file). "
                "These files must be plain text; remove it and save again.",
            )
        return utf8(text)

    @staticmethod
    def _id_clash(found, identifier, row=None):
        """A listed problem whose id equals `identifier` when letter case is ignored (run.py refuses that)."""
        wanted = {identifier.casefold(), problems.problem_folder(identifier).casefold()}
        for other in found["problems"]:
            if other is row or (row is not None and other["file"] == row["file"]):
                continue
            if {other["id"].casefold(), problems.problem_folder(other["id"]).casefold()} & wanted:
                return other
        return None

    def _problems_changed(self, context, **details):
        with self.lock:
            self.plans.clear()  # run.py's view of the problem set has changed.
        return dict(self.problems_answer(context), **details)

    def api_problem(self, query):
        """One problem in full: its statement, and its answer files with their text. The page can edit
        answers/<id>.md, .txt, .tex and answers/<id> (problems.answer_editable); others are read-only."""
        context = self.context(one(query, "config"))
        found = self.problem_set(context)
        name, identifier = str(one(query, "file", "")), str(one(query, "id", ""))
        row = next((r for r in found["problems"] if (r["file"] == name if name else r["id"] == identifier)), None)
        if row is None:
            raise ApiError(404, "That problem is no longer in the problem set. Refresh the page.")
        answers = []
        root = os.path.realpath(found["answers_dir"]) if found["answers_dir"] else ""
        for relative in row["answers"]:
            path = os.path.join(root, relative)
            editable = problems.answer_editable(row["id"], relative)
            entry = {"path": relative, "editable": editable, "text": "", "size": None}
            if not within(os.path.realpath(path), root):
                entry["note"] = "a link to a file outside the answers folder: not shown"
            else:
                try:
                    entry["text"], entry["size"], binary = problems.text_of(path)
                    entry["sha256"] = problems.digest(path)
                    if binary:
                        entry["note"] = "not a text file: not shown"
                except OSError as error:
                    entry["note"] = f"cannot be read ({error.strerror or error})"
            answers.append(entry)
        return {"problem": row, "answers": answers, "answers_dir": found["answers_dir"], "mode": found["mode"]}

    def post_problem_add(self, body):
        """A new problem file <id><suffix> in the problem folder: suffix .md (when left out), .txt, .tex,
        or "" for a file without an extension."""
        context = self.context(body.get("config"))
        folder, found = self._problem_folder(context, create=True)
        identifier = body.get("id")
        suffix = body.get("suffix")
        suffix = ".md" if suffix is None else str(suffix).lower()
        if suffix not in problems.EXTENSIONS:
            raise ApiError(400, "A problem file ends in .md, .txt or .tex, or has no extension.")
        reason = problems.check_id(identifier, suffix)
        if reason:
            raise ApiError(400, reason)
        data = self._statement_data(body, "statement")
        other = self._id_clash(found, identifier)
        if other:
            raise ApiError(409, f"There is already a problem with the id {other['id']} ({other['file']}).")
        self._changing(problems.write_text, folder, identifier + suffix, data, replace=False)
        return self._problems_changed(context, saved=identifier + suffix)

    def post_problem_save(self, body):
        """New text for an existing problem file. `sha256`, the text the page started from, keeps an edit made
        on disk in the meantime from being overwritten."""
        context = self.context(body.get("config"))
        folder, found = self._problem_folder(context)
        row = self._problem_row(found, body)
        if row["link"]:
            raise ApiError(400, f"{row['file']} is a link. The UI does not write through links.")
        expected = body.get("sha256")
        if expected and row.get("sha256") and expected != row["sha256"]:
            raise ApiError(
                409,
                f"{row['file']} was changed on disk after you opened it. Copy your text, refresh the page and "
                "make your edit again.",
            )
        data = self._statement_data(body, "statement")
        self._changing(problems.write_text, folder, row["file"], data, replace=True)
        return self._problems_changed(context, saved=row["file"])

    def post_problem_rename(self, body):
        """Give a problem file another id (its extension stays); its editable answer files (answers/<id>.md,
        .txt, .tex or answers/<id>) move along with it, keeping their extensions."""
        context = self.context(body.get("config"))
        folder, found = self._problem_folder(context)
        row = self._problem_row(found, body)
        identifier = body.get("id")
        extension = row["file"][len(row["id"]) :]
        reason = problems.check_id(identifier, extension)
        if reason:
            raise ApiError(400, reason)
        if identifier == row["id"]:
            raise ApiError(400, f"{row['file']} already has the id {identifier}.")
        other = self._id_clash(found, identifier, row)
        if other:
            raise ApiError(409, f"There is already a problem with the id {other['id']} ({other['file']}).")
        name = identifier + extension
        self._changing(problems.rename, folder, row["file"], name)
        movable = [path for path in row["answers"] if problems.answer_editable(row["id"], path)]
        left = [path for path in row["answers"] if path not in movable]
        moved = []
        for path in movable:
            target = identifier + path[len(row["id"]) :]
            try:
                reason = problems.answer_name(identifier, path[len(row["id"]) :].lower())
                if reason:
                    raise ApiError(400, reason)
                answers = self._answers_folder(context)
                self._changing(problems.rename, answers, path, target)
                moved.append(target)
            except ApiError as error:
                left.insert(0, f"{path} ({error.message})")
        return self._problems_changed(
            context,
            saved=name,
            answers_moved=moved,
            answers_left=left,
        )

    def post_problem_delete(self, body):
        """Delete a problem file. Its answer files stay; the answer lists them."""
        context = self.context(body.get("config"))
        folder, found = self._problem_folder(context)
        row = self._problem_row(found, body)
        self._changing(problems.remove, folder, row["file"])
        return self._problems_changed(context, deleted=row["file"], answers_left=row["answers"])

    def _answer_name(self, context, body):
        """The answer file a save or delete is about: `file` (an answer the problem has, which the page may
        edit), else <id><suffix> for a new one (suffix .md when left out, .txt, .tex or "")."""
        identifier = body.get("id")
        found = self.problem_set(context)
        row = next(
            (row for row in found["problems"] if row["id"] == identifier),
            None,
        )
        if not isinstance(identifier, str) or row is None:
            raise ApiError(409, "That problem is no longer in the problem set. Refresh the page.")
        name = body.get("file")
        if name:
            if not isinstance(name, str) or not problems.answer_editable(identifier, name):
                raise ApiError(
                    400,
                    f"{name} is not an answer file the page edits: only answers/{identifier}.md, .txt, .tex "
                    f"or answers/{identifier} without an extension.",
                )
            return name
        suffix = body.get("suffix")
        suffix = ".md" if suffix is None else str(suffix).lower()
        reason = problems.answer_name(identifier, suffix)
        if reason:
            raise ApiError(400, reason)
        return identifier + suffix

    def post_answer_save(self, body):
        """Write a reference answer: an existing editable answer file (`file`), or a new
        answers/<id><suffix>. Who reads the answers is up to the workflow file: the shipped one gives
        them to the judge's step only, never to the proposer, the harness or the base model."""
        context = self.context(body.get("config"))
        name = self._answer_name(context, body)
        data = self._statement_data(body, "answer")
        folder = self._answers_folder(context, create=True)
        path = os.path.join(folder, name)
        exists = os.path.lexists(path)
        expected = body.get("sha256")
        if exists and expected and os.path.isfile(path) and problems.digest(path) != expected:
            raise ApiError(
                409,
                f"{name} was changed on disk after you opened it. Copy your text, refresh the page and make your "
                "edit again.",
            )
        if not exists and expected:
            raise ApiError(409, f"{name} was removed after you opened it. Refresh the page.")
        if exists and not os.path.islink(path) and not expected and not body.get("file"):
            # A new answer never replaces a file the page has not shown.
            raise ApiError(409, f"{name} already exists. Refresh the page and edit it instead.")
        self._changing(problems.write_text, folder, name, data, replace=exists)
        return self._problems_changed(context, saved=name)

    def post_answer_delete(self, body):
        context = self.context(body.get("config"))
        name = self._answer_name(context, body)
        folder = self._answers_folder(context)
        self._changing(problems.remove, folder, name)
        return self._problems_changed(context, deleted=name)

    def api_file(self, query):
        path = self.allowed(one(query, "path", ""))
        if not os.path.isfile(path):
            raise ApiError(404, "File not found.")
        limit = min(max(0, number(query.get("limit"), "limit", 400000)), 3_000_000)
        offset = max(0, number(query.get("offset"), "offset", 0))
        size = os.path.getsize(path)
        with open(path, "rb") as stream:
            stream.seek(offset)
            data = stream.read(limit)
        return {
            "path": path,
            "size": size,
            "offset": offset,
            "text": data.decode("utf-8", errors="replace"),
            "more": offset + len(data) < size,
        }

    def resolved(self, value, relative_to=None):
        """Absolute form of a path the page sends. With `relative_to` (a workflow file) the value is one written
        in that file, and it is resolved against the file's folder exactly as run.py does. Otherwise `~` is
        expanded and a relative path is taken from the repository folder."""
        text = clean(value)
        if relative_to:
            return os.path.realpath(os.path.join(str(self.config_path(relative_to).parent), text))
        text = os.path.expanduser(text)
        return os.path.abspath(text if os.path.isabs(text) else os.path.join(str(ROOT), text))

    def api_fs(self, query):
        """Folder listing for the path picker. Names only; file contents stay behind `allowed`. `dir` may be a
        value as written in a workflow file when `relative_to` names that file."""
        start = clean(one(query, "dir"))
        if start.startswith("~"):
            # The picker is for finding things, so "~" is the home folder here; run.py itself leaves it alone.
            start = os.path.expanduser(start)
        folder = self.resolved(start, one(query, "relative_to")) if start else str(ROOT)
        if os.name != "nt" and folder.startswith("//"):
            # POSIX keeps a leading "//" as it is, and it is the same folder.
            folder = "/" + folder.lstrip("/")
        if os.path.isfile(folder):
            folder = os.path.dirname(folder)
        # A folder that is not there yet (a run folder before its first run): show where it will be.
        while not os.path.isdir(folder):
            parent = os.path.dirname(folder)
            if parent == folder:
                folder = str(ROOT)
                break
            folder = parent
        entries = []
        try:
            for entry in os.scandir(folder):
                if entry.name.startswith("."):
                    continue
                try:
                    is_dir = entry.is_dir()
                    entries.append(
                        {
                            "name": entry.name,
                            "dir": is_dir,
                            "size": None if is_dir else entry.stat().st_size,
                        }
                    )
                except OSError:
                    continue
        except OSError as error:
            raise ApiError(403, f"Cannot list {folder}: {error}") from error
        entries.sort(key=lambda item: (not item["dir"], item["name"].lower()))
        parent = os.path.dirname(folder)
        return {
            "dir": folder,
            "parent": parent if parent != folder else None,
            "entries": entries[:2000],
            "home": os.path.expanduser("~"),
            "root": str(ROOT),
        }

    def api_doctor(self, query):
        fresh = one(query, "fresh") == "1"
        chosen = self.prefs.get("runner")
        candidates = [self.probe(python, fresh) for python in self.candidates()]
        venv = ROOT / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
        runner = self.runner()
        if runner and runner not in [c["python"] for c in candidates]:
            candidates.insert(0, self.probe(runner, fresh))
        return {
            "runner": runner,
            "ready": self.ready(),
            "chosen": chosen if chosen and os.path.isfile(chosen) else None,
            "candidates": candidates,
            "tools": self.tools(fresh),
            "environment": {"OPENAI_API_KEY": bool(os.environ.get("OPENAI_API_KEY"))},
            "venv": {"path": str(venv), "exists": venv.is_file()},
            "ui_python": {"executable": sys.executable, "version": sys.version.split()[0]},
            "platform": sys.platform,
        }

    def api_jobs(self, query):
        listed = self.jobs.list()
        for job in list(self.jobs.jobs.values()):
            self.jobs.refresh_strays(job)
        # `now` is the clock the jobs' times are on: the page compares it with pausing_until.
        external = self.jobs.external_searches() + self.jobs.external_research()
        return {"jobs": listed, "external": external, "now": time.time()}

    def api_job_log(self, query):
        return self.jobs.tail(str(one(query, "id", "")), max(0, number(query.get("offset"), "offset", 0)))

    # ------------------------------------------------------------------ POST handlers
    def _edit(self, context, body):
        """What saving the page's edits would write (settings.edit), nothing written: its answer, with the
        whole new text when the page sent the raw YAML tab instead (saved exactly as typed)."""
        path = context["path"]
        if isinstance(body.get("text"), str):
            text = body["text"]
            utf8(text)
            outline = settings.runner_module("workflow").outline(text, path)
            diff = settings.diff_of(context["text"], text, settings.short_label(path))
            return {"text": text, "files": [], "diff": diff, "outline": outline,
                    "warnings": outline.get("warnings") or []}
        try:
            found = settings.edit(path, context["text"], body.get("changes"), body.get("blocks"))
        except settings.EditError as error:
            raise ApiError(400, str(error)) from error
        utf8(found["text"])
        for file in found["files"]:
            utf8(file["new"])
        return found

    def post_workflow_preview(self, body):
        """What saving would write, nothing written: the new text, its unified diff (the YAML's and each
        changed prompt file's), the outline of the new text and its warnings."""
        context = self.context(body.get("path"))
        found = self._edit(context, body)
        return {
            "text": found["text"],
            "diff": found["diff"],
            "outline": found["outline"],
            "warnings": found["warnings"],
            "files": [{"name": file["name"], "path": file["path"]} for file in found["files"]],
        }

    def post_workflow_save(self, body):
        """Write the page's edits: each change replaces exactly the span of its one value (comments and
        every other byte stay), a text kept in a prompt file is written to that file exactly as typed.
        Only when the file still has the sha256 the page read (else 409: it changed on disk). A shipped
        file is written only with confirm_shipped; `save_as` writes workflows/<name> instead."""
        context = self.context(body.get("path"))
        path = Path(context["path"])
        current, _ = settings.read_text(path)
        target = path
        save_as = body.get("save_as")
        if save_as:
            name = settings.safe_name(save_as)
            if not name:
                raise ApiError(400, "Choose a name made of letters, digits, . - _ and ending in .yaml.")
            target = settings.WORKFLOWS / name
            if target.exists() and not body.get("overwrite"):
                raise ApiError(409, f"{settings.short_label(target)} exists already. Choose another name.")
        elif body.get("base_sha256") != settings.sha256(current):
            raise ApiError(409, "The workflow file changed on disk since this page read it: reload it. Nothing was written.")
        if settings.is_template(target) and not body.get("confirm_shipped"):
            raise ApiError(409, settings.shipped_note(target) + " Confirm to write it.")
        recent = self.prefs.get("recent_configs", [])
        reason = settings.writable_config(target, recent + [str(path)])
        if reason:
            raise ApiError(403, reason)
        found = self._edit(context, body)
        for file in found["files"]:
            reason = settings.file_writable(file["path"], [path.parent, path.parent.parent])
            if reason:
                raise ApiError(403, reason)
        self._changing_files(found["files"], target, found["text"])
        with self.lock:
            self.contexts.pop(str(target), None)
            self.contexts.pop(str(path), None)
        return {
            "saved": True,
            "path": str(target),
            "sha256": settings.sha256(found["text"]),
            "warnings": found["warnings"],
            "files": [file["name"] for file in found["files"]],
        }

    @staticmethod
    def _changing_files(files, target, text):
        """Write the prompt files, then the workflow file (each through a temporary file and a rename)."""
        try:
            for file in files:
                settings.write_file(file["path"], file["new"])
            settings.write_file(target, text)
        except OSError as error:
            raise ApiError(500, f"The change was not written completely: {error.strerror or error}") from error

    def post_workflow_render(self, body):
        """A text of the file with its placeholders filled in by the runner's own function: the page never
        fills them itself. `template` is an unsaved draft of the text; `values` the dialog's values; the
        step that sends the text supplies the others (the research prompt's papers folder and date)."""
        context = self.context(body.get("path"))
        workflow = context["workflow"]
        if workflow is None:
            raise ApiError(400, "The workflow file cannot be read as YAML.")
        name = clean(body.get("text") or "")
        name = name[len("texts.") :] if name.startswith("texts.") else name
        values = body.get("values")
        if values is not None and not isinstance(values, dict):
            raise ApiError(400, "'values' must be an object.")
        template = body.get("template")
        if template is not None and not isinstance(template, str):
            raise ApiError(400, "'template' must be a text.")
        try:
            text = settings.render_text(workflow, name, values, template=template)
        except KeyError:
            raise ApiError(404, f"The workflow file has no text {name}.") from None
        return {"text": text, "bytes": len(text.encode("utf-8", errors="replace")), "sha256": settings.sha256(text)}

    def post_runner(self, body):
        python = body.get("python")
        if not python:
            self.prefs.set("runner", None)
            return self.api_doctor({})
        python = os.path.abspath(os.path.expanduser(clean(python)))
        if not os.path.isfile(python):
            raise ApiError(400, f"No such file: {python}")
        result = self.probe(python, fresh=True)
        if "error" in result and "version" not in result:
            raise ApiError(400, f"That file did not behave like a Python interpreter: {result['error']}")
        self.prefs.set("runner", python)
        with self.lock:
            self.plans.clear()
        return self.api_doctor({})

    def _require_runner(self):
        python = self.runner()
        if not python:
            raise ApiError(400, "No Python 3.11+ interpreter is available for run.py. Open System to choose or create one.")
        return python

    @staticmethod
    def _managed(action, *arguments, **options):
        """Ask the job manager for something. What it refuses (the folders are in use, the program cannot be
        started, the process list cannot be read) is for the user to read, so it is passed on in its own
        words."""
        try:
            return action(*arguments, **options)
        except ValueError as error:
            raise ApiError(400, str(error)) from error

    def _start(self, kind, argv, **options):
        return self._managed(self.jobs.start, kind, argv, **options)

    def _stand_in_env(self, context, *models):
        """The environment of a job that may call stand-ins. MH_DEMO_SPEED paces the offline stand-in programs,
        so it is passed whenever one of the models a job uses is a stand-in (also in a workflow that mixes
        stand-ins with real CLIs); a runner that gives a model's CLI only the model's env of the file reads it
        there instead (the demo writes it: _write_demo). In the offline demo the Trash is a folder of the demo
        too: a trash step without `to` moves a folder's contents to the macOS Trash, and a demo must not touch
        the user's."""
        env = {}
        stand_ins = context.get("stand_ins") or {}
        if any(stand_ins.get(name) for name in models):
            env["MH_DEMO_SPEED"] = str(self.prefs.get("demo_speed", 1))
        if context.get("demo"):
            env["MH_TRASH_DIR"] = str(Path(context["path"]).parent / "trash")
        return env or None

    @staticmethod
    def _run_key(records):
        """The key under which the job manager lets only one search work in a records folder (run.py's own
        lock stops a second one too: this says so before it starts). It names the folder by what it is on
        disk (jobs.folder_key), not by how a workflow file spells it."""
        return "run:" + jobs.folder_key(records) if records else None

    @staticmethod
    def _meta(context):
        """What every job of a workflow file records about it (the page finds its jobs by these)."""
        return {
            "config": context["path"],
            "run_dir": context["paths"]["run"],
            "research_dir": context["paths"]["research"],
            # The page calls a pause late after the file's pause_grace_seconds plus this: it is
            # read when the job starts, so that a raised grace never makes a pause that is still saving look late.
            "pause_late_after_seconds": context["pause_late_after_seconds"],
        }

    def _models_of(self, context, flow):
        """The models entries the steps of a flow use (for the stand-in pacing)."""
        found = []
        for name, model in (context["outline"].get("models") or {}).items():
            if any(path.startswith(("steps.", f"flows.{flow}")) for path in model.get("used_by") or []):
                found.append(name)
        return found

    def post_job_start(self, body):
        kind = body.get("kind")
        if kind == "setup":
            return self._start_setup()
        if kind == "demo":
            return self._start_demo(body)
        python = self._require_runner()
        if kind in ("tests", "ui-tests"):
            argv = [python, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"]
            runner = {"PYTHONPATH": str(settings.RUNNER)}
            if kind == "tests":
                return self._start(kind, argv, title="Offline tests (runner)", cwd=ROOT, env=runner)
            # The UI's tests start servers and jobs of their own: never with this UI's state folder.
            state = STATE_DIR / "ui-tests"
            return self._start(
                kind,
                argv,
                title="Offline tests (UI)",
                cwd=UI_DIR,
                env=dict(runner, MH_UI_STATE=str(state)),
            )
        context = self.context(body.get("config"))
        if context["error"]:
            raise ApiError(400, context["error"]["message"])
        run_py = str(settings.RUNNER / "run.py")
        if kind == "check":
            argv = [python, "-B", run_py, "check", "--config", context["path"]]
            return self._start(
                kind, argv, title=f"Check {context['label']}", cwd=ROOT, meta=self._meta(context)
            )
        if kind == "research":
            return self._start_research(python, context, body)
        if kind == "search":
            return self._start_search(python, context, body)
        raise ApiError(400, f"Unknown job kind: {kind}")

    def _start_search(self, python, context, body):
        """`run.py search`: starts the search in the records folder, or continues it (the same command: the
        markers say what is done). Nothing is refused because of what the records or the file hold: that
        is a warning in the dialog and in the run's records. Only a run.py that is working in the folder
        right now stops a second one (its lock)."""
        records = context["paths"]["run"]
        argv = [python, "-B", str(settings.RUNNER / "run.py"), "search", "--config", context["path"]]
        pause_after = body.get("pause_after")
        if pause_after not in (None, ""):
            pause_after = number(pause_after, "pause_after", None)
            if pause_after is None or pause_after < 1:
                raise ApiError(400, "'pause_after' must be a whole number of rounds, 1 or more.")
            argv += ["--pause-after", str(pause_after)]
        jobs.process_table(fresh=True)  # A search started a moment ago must be seen.
        if self.live(context) or (records and scan.lock_held(os.path.join(records, scan.LOCK_FILE))):
            raise ApiError(
                409,
                "A search is already working in this records folder: a second run.py would stop at its "
                "lock. Pause it first (the Overview shows it, also when it was started outside the UI).",
            )
        return self._start(
            "search",
            argv,
            title="Search " + (os.path.basename(records.rstrip("/\\")) if records else "run"),
            cwd=ROOT,
            meta=self._meta(context),
            env=self._stand_in_env(context, *self._models_of(context, "search")),
            key=self._run_key(records),
        )

    def _start_research(self, python, context, body):
        """`run.py research`: continues the newest research session that has not finished, or with `new`
        starts one (its first step moves the papers folder's contents into folders.papers_archive). The
        dialog has saved the task, keep_top and the researcher's model into the workflow file first, so
        that the file says what ran. A search or another session running meanwhile is a warning in the
        dialog, not a refusal."""
        argv = [python, "-B", str(settings.RUNNER / "run.py"), "research", "--config", context["path"]]
        if body.get("new") not in (None, False):
            if not isinstance(body.get("new"), bool):
                raise ApiError(400, "'new' must be true or false.")
            argv.append("--new")
        papers = context["paths"]["papers"]
        return self._start(
            "research",
            argv,
            title="Research " + (os.path.basename(papers.rstrip("/\\")) or "papers"),
            cwd=ROOT,
            meta=self._meta(context),
            env=self._stand_in_env(context, *self._models_of(context, "research")),
        )

    def _setup_free(self):
        """Two installations into the same .venv at once would overwrite each other's files."""
        if self.jobs.running(("setup",)):
            raise ApiError(
                409,
                "The environment is already being created. Wait for that job to finish; "
                "its output is on the System page.",
            )

    def _start_setup(self):
        self._setup_free()
        base = None
        for python in self.candidates():
            if ".venv" not in Path(python).parts and self.probe(python).get("version_ok"):
                base = python
                break
        if not base:
            raise ApiError(
                400,
                "Creating the environment needs an installed Python 3.11 or newer, and none was found on PATH.",
            )
        target = ROOT / ".venv"
        inner = "Scripts/python.exe" if os.name == "nt" else "bin/python"
        script = (
            "import subprocess, sys\n"
            f"target = {str(target)!r}\n"
            f"python = {str(target / inner)!r}\n"
            "print('Creating', target, 'with', sys.executable, flush=True)\n"
            "subprocess.check_call([sys.executable, '-m', 'venv', target])\n"
            "print('Installing requirements.txt (PyYAML)...', flush=True)\n"
            "subprocess.check_call([python, '-m', 'pip', 'install', '--disable-pip-version-check', '-r', 'requirements.txt'])\n"
            "print('Done. The UI now uses', python, flush=True)\n"
        )
        with self.setting_up:
            self._setup_free()  # Again, now that no other request can start one in between.
            job = self._start(
                "setup",
                [base, "-c", script],
                title="Create .venv and install requirements",
                cwd=ROOT,
            )

        threading.Thread(target=self._adopt_setup, args=(job["id"],), daemon=True).start()
        return job

    def _adopt_setup(self, job_id):
        """Make the new .venv the runner once the job creating it has succeeded. A job that outlived
        an earlier UI has no exit code here: its last line of output tells instead."""
        while (self.jobs.get(job_id) or {}).get("status") in ("running", "stopping"):
            time.sleep(0.5)
        job = self.jobs.get(job_id) or {}
        lines = [line for line in self.jobs.tail(job_id, 0)["text"].splitlines() if line.strip()]
        if job.get("exit_code") == 0 or (
            job.get("status") == "ended"
            and job.get("exit_code") is None
            and lines[-1:]
            and lines[-1].startswith("Done. The UI now uses")
        ):
            inner = "Scripts/python.exe" if os.name == "nt" else "bin/python"
            self.prefs.set("runner", str(ROOT / ".venv" / inner))
            with self.lock:
                self.probes.clear()
                self.plans.clear()

    @staticmethod
    def _demo_folder():
        """A new folder under runs/ui-demo/ named after the time. Two demos started within the same second
        each get their own."""
        parent = settings.DEMO_PARENT
        parent.mkdir(parents=True, exist_ok=True)
        stamp = settings.stamp()
        for attempt in range(1, 200):
            base = parent / (stamp if attempt == 1 else f"{stamp}-{attempt}")
            try:
                base.mkdir()
                return base
            except FileExistsError:
                continue
        raise ApiError(409, "Could not create a new demo folder under runs/ui-demo/. Try again.")

    @staticmethod
    def _write_demo(base, python, *, rounds=4, problems=3, workers=3, sandbox=None, speed=None):
        """Write the offline demo into the folder `base` and return its workflow file.

        The shipped workflows/workflow.yaml, copied and changed with the Settings splice (every byte that
        is not changed stays, comments included), so the demo shows the real flows and texts: the code
        search, which builds a C++ program each round and runs it, timed, checked and profiled, on every
        instance. Every model's command is the stand-in program of its backend in ui/demo (fake_codex.py
        for a Codex model, with `stand_in: true`; fake_claude.py for a Claude Code one): the proposer
        (stand_in.proposal: the last round's program built with other optimization flags) and the
        researcher (a canned library). A stand-in calls no provider, so a model's api_key, api_url and
        api_header are left out, nor has it sub-agents (sub_agents is off but at the effort ultra), and
        every call times out after 600 s. The folders are the demo's own:
        jobs/ and data/ (the first `problems` of DEMO_PROBLEMS, the cards and graphs of the repository's
        data/, and its README.md), run/, papers/, papers-archive/ and research/ inside `base`; every other folder
        (the checker, the programs' toolchain, the runner) stays the repository's or the machine's, as an
        absolute path. A seed variable (seed_program, seed_harness), where a workflow has one, names
        the stand-in's own first program, ui/demo/program; a round runs every instance twice
        (k = 2), `workers` at once, with a 60 s time limit. The program steps keep their sandbox and the
        real toolchain (runner.program); the OS sandbox of the stand-ins' sessions is on when the codex
        CLI is on PATH (sandbox=None): `codex sandbox` itself calls no model. A model's work_mount,
        cgroup_limits and tool_roots, where one names them, are left out where this machine lacks what
        they need. The prompt files are copied to base/prompts/, so that editing a prompt in the demo
        never changes the repository's. Every model's env gets MH_DEMO_STATE (base/stand-in-state) and
        `speed` (MH_DEMO_SPEED): the runner gives a model's CLI the model's env of the file, not run.py's
        whole environment. An ApiError (409) says what to build first when the repository's instances
        or checker are not built (datasets/negsssp/build.py)."""
        import yaml

        base = Path(base)
        demo = UI_DIR / "demo"
        shipped = settings.WORKFLOWS / "workflow.yaml"
        text, trouble = settings.read_text(shipped)
        if trouble:
            raise ApiError(500, f"The shipped workflow file cannot be read: {trouble}")
        loaded = settings.runner_module("workflow").load(shipped)[0]
        written = _object_of(yaml.safe_load(text))
        jobs_folder = Path(loaded.folders.get("data") or ROOT / "data")
        chosen = DEMO_PROBLEMS[: max(1, min(problems, len(DEMO_PROBLEMS)))]
        missing = [str(jobs_folder / f"{identifier}{suffix}") for identifier in chosen for suffix in (".md", ".sp")
                   if not (jobs_folder / f"{identifier}{suffix}").is_file()]
        checker = loaded.folders.get("checker")
        if checker is not None and not (Path(checker) / "check").is_file():
            missing.append(str(Path(checker) / "check"))
        if missing:
            raise ApiError(409, "The demo copies the repository's instances and runs its checker, and these are not built yet: "
                           f"{', '.join(missing)}. Build them once with `python3 datasets/negsssp/build.py` (from the repository folder).")
        for name in ("jobs", "data", "papers", "papers-archive", "run", "research", "prompts", "stand-in-state"):
            (base / name).mkdir(parents=True, exist_ok=True)
        for name in [f"{identifier}{suffix}" for identifier in chosen for suffix in (".md", ".sp")] + ["README.md"]:
            if (jobs_folder / name).is_file():
                # The demo evaluates them (jobs/) and gives them as its collection too (data/).
                shutil.copyfile(jobs_folder / name, base / "jobs" / name)
                shutil.copyfile(jobs_folder / name, base / "data" / name)
        if sandbox is None:
            sandbox = os.name != "nt" and bool(shutil.which("codex"))
        codex = [python, "-B", str(demo / "fake_codex.py")]
        claude = [python, "-B", str(demo / "fake_claude.py")]
        delete = settings.runner_module("yamledit").DELETE
        # The demo's own folders; any other folder stays where the shipped file puts it (a relative path written as the
        # absolute one, since the demo's file lives elsewhere; one under ~ or absolute as written).
        own = {"run": "run", "problems": "jobs", "data": "data", "papers": "papers", "papers_archive": "papers-archive",
               "research": "research"}
        changes = {}
        for name, folder in loaded.folders.items():
            raw = str(_object_of(written.get("folders")).get(name) or "")
            if name in own:
                changes[f"folders.{name}"] = own[name]
            elif not (raw.startswith("~") or os.path.isabs(raw)):
                changes[f"folders.{name}"] = str(folder)
        search = _object_of(loaded.flows.get("search"))
        variables = _object_of(search.get("variables"))
        changes["flows.search.variables.rounds"] = int(rounds)
        if "k" in variables:
            changes["flows.search.variables.k"] = 2
        for name in ("seed_program", "seed_harness"):
            if name in variables:
                changes[f"flows.search.variables.{name}"] = str(UI_DIR / "demo" / "program")
        if "evaluation" in loaded.steps:
            changes["steps.evaluation.parallel"] = int(workers)
        if "problem_timeout_seconds" in _object_of(loaded.sections.get("limits")):
            changes["limits.problem_timeout_seconds"] = 60
        changes["runner.sandbox"] = bool(sandbox)
        for name, model in loaded.models.items():  # every model: the stand-in of its backend
            stand_in_env = {"MH_DEMO_STATE": str(base / "stand-in-state")}
            if speed is not None:
                stand_in_env["MH_DEMO_SPEED"] = str(speed)
            if model.get("backend") == "claude":
                changes[f"models.{name}.command"] = claude
            else:
                changes[f"models.{name}.command"] = codex
                changes[f"models.{name}.stand_in"] = True
            changes[f"models.{name}.timeout_seconds"] = 600
            for key in ("api_key", "api_url", "api_header"):  # a stand-in calls no provider
                if model.get(key) is not None:
                    changes[f"models.{name}.{key}"] = delete
            # A stand-in has no sub-agents, and its session leaves no Codex session file to count theirs from (the
            # runner would warn of every call). At the effort ultra they stay on: without them it warns of that.
            if model.get("sub_agents") is True and model.get("effort") != "ultra":
                changes[f"models.{name}.sub_agents"] = False
            if isinstance(model.get("env"), dict):  # kept, with the stand-ins' values added
                for key, value in stand_in_env.items():
                    changes[f"models.{name}.env.{key}"] = value
            else:
                changes[f"models.{name}.env"] = stand_in_env
            if model.get("work_mount") is not None and (sys.platform != "linux" or not shutil.which("bwrap")):
                changes[f"models.{name}.work_mount"] = delete
            if model.get("cgroup_limits") is not None and (
                    sys.platform != "linux" or not shutil.which("systemd-run")
                    or not os.environ.get("XDG_RUNTIME_DIR")):
                changes[f"models.{name}.cgroup_limits"] = delete
            roots = model.get("tool_roots")
            if isinstance(roots, list) and roots and not all(
                    Path(os.path.expanduser(str(root))).is_dir() for root in roots):
                changes[f"models.{name}.tool_roots"] = delete
        for name, file in loaded.text_files.items():
            shutil.copyfile(file, base / "prompts" / file.name)
            changes[f"texts.{name}.file"] = f"prompts/{file.name}"
        demo_text = (
            "# OFFLINE DEMO, written by the web UI: workflows/workflow.yaml with every model changed to a\n"
            "# local stand-in program of ui/demo, and the folders to this folder's own. Nothing is sent to a\n"
            "# provider and no usage limit is used; the proposer's programs and the papers are canned. The\n"
            "# programs are really built, run, checked and profiled.\n"
            "# Everything below is the shipped file's own text.\n"
        )
        edited = settings.runner_module("yamledit").splice(text, changes)
        config = base / "workflow.yaml"
        config.write_bytes((demo_text + edited).encode("utf-8"))
        return config

    def _start_demo(self, body):
        python = self._require_runner()
        rounds = max(1, min(number(body.get("rounds"), "rounds", 4) or 4, 12))
        # The dialog's "problems per round": every round evaluates the demo's whole problem set.
        count = max(1, min(number(body.get("batch"), "batch", 3) or 3, len(DEMO_PROBLEMS)))
        workers = max(1, min(number(body.get("workers"), "workers", 3) or 3, 8))
        speed = max(0.0, min(number(body.get("speed"), "speed", 1.0, integer=False), 20.0))
        base = self._demo_folder()
        config = self._write_demo(base, python, rounds=rounds, problems=count, workers=workers, speed=speed)
        self.prefs.set("demo_speed", speed)
        self.prefs.remember_config(str(config))
        context = self.context(config)
        job = self._start(
            "demo",
            [python, "-B", str(settings.RUNNER / "run.py"), "search", "--config", str(config)],
            title="Offline demo search",
            cwd=ROOT,
            env={"MH_DEMO_SPEED": str(speed), "MH_TRASH_DIR": str(base / "trash")},
            meta=self._meta(context),
            key=self._run_key(context["paths"]["run"]),
        )
        return dict(job, config=str(config))

    def post_job_stop(self, body):
        """Pause a search or a research (one SIGINT, which it answers by saving everything and exiting by
        itself); stop any other job and what it started."""
        job = self._managed(self.jobs.stop, str(body.get("id") or ""))
        if not job:
            raise ApiError(404, "Unknown job.")
        return job

    def post_job_force_stop(self, body):
        """Kill a search or a research that was asked to pause and has not finished: the user's own
        decision, taken in a dialog on the page. The UI does not take it by itself."""
        job = self._managed(self.jobs.force_stop, str(body.get("id") or ""))
        if not job:
            raise ApiError(404, "Unknown job.")
        return job

    def post_job_kill_strays(self, body):
        """Stop leftovers of a job (Jobs.kill_strays): the sweep of its run, then what it was seen to start. The job,
        with `stopped`: what really happened (killed, stuck, gone, running, errors)."""
        job = self._managed(self.jobs.kill_strays, str(body.get("id") or ""))
        if not job:
            raise ApiError(404, "Unknown job.")
        return job

    def outside_target(self, body):
        """(pid, start time) of the search or research process of a request to pause or force stop a
        process started outside the UI. `config` names the workflow whose page asked: a process that is
        not one on that workflow file is refused and not signalled."""
        pid = number(body.get("pid"), "pid", None)
        if pid is None:
            raise ApiError(400, "'pid' is missing.")
        started = str(body.get("started") or "")
        if body.get("config"):
            path = self.config_path(body["config"])
            entry = next(
                (
                    found
                    for found in self.jobs.external_searches() + self.jobs.external_research()
                    if found.get("pid") == pid and found.get("started") == started
                ),
                None,
            )
            if entry is None:
                raise ApiError(400, "That process is no longer running.")
            research = bool(jobs.RESEARCH.search(entry.get("command") or ""))
            context = self.context(str(path))
            if not (jobs.same_workflow(entry, context["path"]) if research else self.ours(entry, context)):
                what = "a research" if research else "a search"
                raise ApiError(
                    409,
                    f"Process {pid} is {what} on another workflow file, not on {path.name} in "
                    f"{path.parent}. It was not stopped.",
                )
        return pid, started

    def post_external_stop(self, body):
        """Pause a search (or a research) that was started outside the UI: the same one SIGINT as for a
        job of the UI, which it answers by saving everything and exiting."""
        self._managed(self.jobs.stop_external, *self.outside_target(body))
        return {"ok": True}

    def post_external_force_stop(self, body):
        """Kill a search (or a research) started outside the UI that was asked to pause
        (post_external_stop) and has not finished: the user's own decision, never the UI's."""
        self._managed(self.jobs.force_stop_external, *self.outside_target(body))
        return {"ok": True}

    def post_export(self, body):
        """Write the ledger to a file in the UI's state folder. CSV: one row per call, with where it belongs,
        its tokens by kind, its weighted tokens and the weights applied (ledger.EXPORT_COLUMNS). JSONL: the same row and, with
        `content`, what was sent for the call and the reply (ledger.quoted): the prompt, its settings and
        sandbox, and every tool result in the session's event stream. Not in either: what the CLIs add
        themselves (system prompt, tool definitions), which never reaches disk, and what a hosted web
        search returned where the CLI does not record it."""
        context = self.context(body.get("config"))
        calls, _ = self.records(context)
        wanted = body.get("ids")
        if isinstance(wanted, list):
            chosen = {item for item in wanted if isinstance(item, str)}
            calls = [call for call in calls if call.get("id") in chosen]
        folder = STATE_DIR / "exports"
        folder.mkdir(parents=True, exist_ok=True)
        name = "llm-ledger-" + settings.stamp()
        if body.get("format") == "csv":
            path = folder / (name + ".csv")
            buffer = io.StringIO()
            writer = csv.DictWriter(buffer, fieldnames=ledger.EXPORT_COLUMNS)
            writer.writeheader()
            for call in calls:
                row = ledger.export_row(call)
                writer.writerow({key: csv_cell(value) for key, value in row.items()})
            path.write_bytes(buffer.getvalue().encode("utf-8", errors="replace"))
        else:
            path = folder / (name + ".jsonl")
            with path.open("wb") as stream:
                for call in calls:
                    row = ledger.export_row(call)
                    if body.get("content", True):
                        try:
                            row.update(ledger.quoted(call))
                        except Exception as error:  # noqa: BLE001 -- one damaged folder must not stop the export.
                            row["content_error"] = (
                                f"The files of this call could not be read ({type(error).__name__}: {error})."
                            )
                    stream.write(json_line(row) + b"\n")
        size = path.stat().st_size
        return {"path": str(path), "bytes": size, "calls": len(calls)}


GET_ROUTES = {
    "/api/bootstrap": App.api_bootstrap,
    "/api/configs": App.api_configs,
    "/api/workflow": App.api_workflow,
    "/api/workflow/text": App.api_workflow_text,
    "/api/plan": App.api_plan,
    "/api/state": App.api_state,
    "/api/rounds": App.api_rounds,
    "/api/runs": App.api_runs,
    "/api/runs/view": App.api_runs_view,
    "/api/library": App.api_library,
    "/api/library/file": App.api_library_file,
    "/api/library/archive": App.api_library_archive,
    "/api/ledger": App.api_ledger,
    "/api/usage": App.api_usage,
    "/api/tokens": App.api_tokens,
    "/api/memory": App.api_memory,
    "/api/call": App.api_call,
    "/api/call/timeline": App.api_call_timeline,
    "/api/call/line": App.api_call_line,
    "/api/evaluation": App.api_evaluation,
    "/api/round/time": App.api_round_time,
    "/api/problems": App.api_problems,
    "/api/problem": App.api_problem,
    "/api/file": App.api_file,
    "/api/fs": App.api_fs,
    "/api/doctor": App.api_doctor,
    "/api/jobs": App.api_jobs,
    "/api/job/log": App.api_job_log,
    "/api/leftovers": App.api_leftovers,
}
POST_ROUTES = {
    "/api/workflow/preview": App.post_workflow_preview,
    "/api/workflow/save": App.post_workflow_save,
    "/api/workflow/render": App.post_workflow_render,
    "/api/runner": App.post_runner,
    "/api/job/start": App.post_job_start,
    "/api/job/stop": App.post_job_stop,
    "/api/job/force-stop": App.post_job_force_stop,
    "/api/job/kill-strays": App.post_job_kill_strays,
    "/api/leftovers/stop": App.post_leftovers_stop,
    "/api/external/stop": App.post_external_stop,
    "/api/external/force-stop": App.post_external_force_stop,
    "/api/problem/add": App.post_problem_add,
    "/api/problem/save": App.post_problem_save,
    "/api/problem/rename": App.post_problem_rename,
    "/api/problem/delete": App.post_problem_delete,
    "/api/answer/save": App.post_answer_save,
    "/api/answer/delete": App.post_answer_delete,
    "/api/export": App.post_export,
    "/api/run/retry-now": App.post_retry_now,
    "/api/run/pause-after": App.post_run_pause_after,
    "/api/run/cancel": App.post_run_cancel,
    "/api/library/restore": App.post_library_restore,
    "/api/run/delete": App.post_run_delete,
}


LOOPBACK_NAMES = ("127.0.0.1", "localhost", "[::1]")


def loopback_port(host):
    """The port of a Host header (or of an Origin after its "http://") that names this machine: a
    loopback name with any port ("" without one), else None. Any port, because a port forward (VS
    Code's, ssh -L) brings the server to the browser at a local port of its own when the server's is
    taken there; a name (a DNS-rebinding page's own) is never this machine's."""
    host = host or ""
    name, colon, port = host.rpartition(":")
    if not colon or not port.isdigit():
        name, port = host, ""
    return port if name.lower() in LOOPBACK_NAMES else None


class Handler(BaseHTTPRequestHandler):
    server_version = "MetaHarnessUI/" + VERSION
    protocol_version = "HTTP/1.1"
    # How much of the current request's body is still on the connection: a number of bytes, 0 when there is
    # none, -1 when the request does not say (a chunked body, or no usable Content-Length).
    unread = 0

    def log_message(self, format, *args):
        return

    @property
    def app(self):
        return self.server.app

    def _trusted(self):
        """Only a browser on this machine, or on one that forwards a port to it: blocks DNS-rebinding (a Host
        that is not a loopback name) and cross-site calls (an Origin on another port or machine)."""
        port = loopback_port(self.headers.get("Host"))
        if port is None:
            return False
        origin = self.headers.get("Origin")
        return origin is None or (origin.startswith("http://") and loopback_port(origin[len("http://"):]) == port)

    def _authorized(self):
        token = self.headers.get("X-MH-Token", "")
        return bool(token) and secrets.compare_digest(token, self.server.token)

    def _announced(self):
        """The size of the body this request says it carries (see `unread`)."""
        if self.headers.get("Transfer-Encoding"):
            return -1
        try:
            return max(int(self.headers.get("Content-Length") or "0"), -1)
        except ValueError:
            return -1

    def _drain(self):
        """Take what is left of a small request body off a connection that is about to be closed. Closing with
        unread data resets the connection, and a reset can reach the sender before the answer does."""
        if 0 < self.unread <= DRAIN_BYTES:
            try:
                self.connection.settimeout(DRAIN_SECONDS)
                self.rfile.read(self.unread)
            except (OSError, ValueError):
                pass

    def _send(self, status, body, content_type="application/json; charset=utf-8", close=False):
        """Answer the request. The connection ends with the answer when the request was turned away (`close`)
        or its body is still unread: what remains in the connection must never be taken for a second request,
        because that one would not have passed the checks the first one failed."""
        data = body if isinstance(body, bytes) else body.encode("utf-8", errors="replace")
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header(
                "Content-Security-Policy",
                "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; base-uri 'none'; "
                "form-action 'none'; frame-ancestors 'none'",
            )
            if close or self.unread:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)
            if self.close_connection:
                self._drain()
        except (ConnectionError, socket.timeout):
            self.close_connection = True  # The browser has gone; there is nobody left to answer.

    def _json(self, status, value, close=False):
        self._send(status, dump(value), close=close)

    def _api(self, routes, argument):
        path = urlsplit(self.path).path
        route = routes.get(path)
        if route is None:
            return self._json(404, {"error": "Unknown API endpoint."})
        if not self._authorized():
            return self._json(
                401,
                {
                    "error": "This page is not signed in to the running UI. Open the address printed in the terminal."
                },
                close=True,
            )
        # A kept-alive connection serves several requests in one thread: no weights carry over.
        ledger.use_workflow(None)
        try:
            answer = route(self.app, argument)
            if isinstance(answer, FileAnswer):
                with open(answer.path, "rb") as stream:
                    return self._send(200, stream.read(), "application/octet-stream")
            status, text = 200, dump(answer)
        except ApiError as error:
            status, text = error.status, dump({"error": error.message})
        except OSError as error:
            status, text = 500, dump({"error": f"File error: {error}"})
        except Exception as error:  # noqa: BLE001 -- answer in JSON; one line in the terminal, not a traceback per poll.
            report(f"{self.command} {path}", error)
            detail = " ".join(str(error).split())[:200]
            message = (
                f"The UI server hit an unexpected problem: {type(error).__name__}: {detail} "
                f"({where(error)}). The terminal that runs the UI has a line about it."
            )
            status, text = 500, dump({"error": message})
        self._send(status, text)

    def do_GET(self):
        # A GET needs no body. One that was sent anyway stays unread, so its connection ends with the answer.
        self.unread = self._announced()
        if not self._trusted():
            return self._send(403, "Forbidden", "text/plain; charset=utf-8", close=True)
        url = urlsplit(self.path)
        if url.path.startswith("/api/"):
            return self._api(GET_ROUTES, parse_qs(url.query))
        name = "index.html" if url.path in ("/", "/index.html") else url.path.lstrip("/")
        if name.startswith("static/"):
            name = name[len("static/") :]
        try:
            path = (STATIC / name).resolve()
            inside = within(path, STATIC.resolve()) and path.is_file()
            data = path.read_bytes() if inside else None
        except (OSError, ValueError):
            data = None
        if data is None:
            return self._send(404, "Not found", "text/plain; charset=utf-8")
        self._send(200, data, MIME.get(path.suffix.lower(), "application/octet-stream"))

    do_HEAD = do_GET

    def do_POST(self):
        # Until the body has been read, any answer also ends the connection.
        self.unread = length = self._announced()
        if not self._trusted():
            return self._send(403, "Forbidden", "text/plain; charset=utf-8", close=True)
        if self.headers.get_content_type() != "application/json":
            return self._json(415, {"error": "Requests must be JSON."}, close=True)
        if self.headers.get("Transfer-Encoding"):
            return self._json(411, {"error": "Requests must state their length."}, close=True)
        if not 0 <= length <= 16_000_000:
            return self._json(413, {"error": "Request too large."}, close=True)
        data = self.rfile.read(length)
        self.unread = length - len(data)
        try:
            body = json.loads(data.decode("utf-8") or "{}")
        except (ValueError, RecursionError):
            return self._json(400, {"error": "Malformed JSON."})
        if not isinstance(body, dict):
            return self._json(400, {"error": "Expected a JSON object."})
        self._api(POST_ROUTES, body)


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, app, token):
        super().__init__(address, Handler)
        self.app = app
        self.token = token
        app.port = self.server_port

    def handle_error(self, request, client_address):
        """A browser that closes its connection in the middle of an answer is not worth a traceback, and
        anything else gets one line."""
        error = sys.exc_info()[1]
        if error is None or isinstance(error, (ConnectionError, socket.timeout)):
            return
        report("a request", error)

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.server_port}"
