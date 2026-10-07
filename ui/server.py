"""The local web server: static files, a token-protected JSON API and job control.

Standard library plus PyYAML only, and written for Python 3.8+, because it has to start on
whatever `python` the user has. Everything that needs the real runner (Python 3.11+) is
delegated to a child process: bridge.py for questions, run.py for work.
"""

from __future__ import annotations

import calendar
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
from jobs import Jobs
from settings import ROOT, STATE_DIR, UI_DIR

VERSION = "1.0"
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
SEARCH_KINDS = ("search", "resume", "demo")
# The offline demo's problems (ui/demo/jobs), in the order a smaller demo keeps them.
DEMO_PROBLEMS = ("tournament-path", "tree-edges", "pigeonhole-divisors", "nonregular-language")
STOPPED = (
    "The run was paused or stopped. Completed evaluations are kept, and so is the work that was in "
    "flight when run.py could save it; Resume (Continue) goes on from the last saved state."
)
STOPPED_ADDED = (
    "The evaluation of the added problems was paused or stopped. Finished evaluations are kept; "
    "start it again to evaluate the rest (only what is missing is redone). The run's own search is "
    "not affected."
)
STOPPED_RESEARCH = (
    "The research was paused or stopped. The papers folder keeps what was downloaded so far and "
    "its records keep the session. A research is not continued: Start research again to redo it "
    "(it first moves the papers folder's contents to the Trash)."
)
FROZEN = (
    "A harness this run had already frozen was changed afterwards: a file in its src folder in the memory "
    "folder was edited, added or removed (a stray file such as .DS_Store counts). Put that folder back as it "
    "was, or start a new run in a new run folder."
)

NEW_PROBLEMS = (
    "Problems were added to the problem folder after this run started, and nothing else (but "
    "possibly the runner code) changed. Continue on the Overview offers to include them after a "
    "confirmation: round 1 then also evaluates them, and every evaluation that exists is reused. "
    "Evaluate the added problems now (Overview) does that work meanwhile, in a process of its own."
)
PROBLEM_SET = (
    "run.py refuses a file of the problem set. The Problems page marks it and says why; fix or delete it there "
    "(a leading _ parks a problem file without deleting it)."
)
NO_PROBLEMS = (
    "The problem set is empty. Add problems on the Problems page: one file per problem (.md, .txt, .tex or no "
    "extension) in the problem set (jobs/ unless benchmark.path names another folder)."
)

# (text to look for at the end of a failed job's console, what to tell the user). {python} and {module} in a
# hint are filled in with the interpreter that ran the job and the package it missed.
HINTS = [
    (
        "Run directory is not empty",
        "This run folder already holds a run. Use Resume to continue it, or choose a new run folder in Settings.",
    ),
    (
        "Resume requires unchanged",
        (
            "Something that keeps the rounds of this run comparable changed since it started: a setting other than "
            "the proposer, the number of rounds and the parallelism; the problem set; the judge; the seed harness; or "
            "the runner code (run.py, runtime.py, storage.py). Settings > Validate lists exactly what differs, and the "
            "Problems page what changed in the problems. Undo that change, or start a new run in a new run folder "
            "(search.run_dir). The proposer's settings and prompts, the answers, the number of rounds and the "
            "parallelism may change between rounds. Problems added to the problem folder since "
            "the run started can be included before round 2 starts (Continue asks first; "
            "--accept-new-problems), but an edited or removed problem cannot."
        ),
    ),
    (
        "add --accept-runner-changes",
        (
            "The runner code (run.py, runtime.py, storage.py) changed. Continue on the Overview "
            "offers to accept that after a confirmation; the earlier rounds stay as the old code "
            "evaluated them."
        ),
    ),
    ("add --accept-new-problems", NEW_PROBLEMS),
    ("and --accept-new-problems", NEW_PROBLEMS),
    (
        "add-problems is running in",
        (
            "The evaluation of the added problems (`run.py add-problems`) is still working on this "
            "run folder (it holds .added.lock): a search cannot start until it ends. Wait for it, "
            "or stop it (the Overview shows it with a Stop button, also when it was started "
            "outside the UI). It saves what it finished; Continue is available afterwards."
        ),
    ),
    (
        "add-problems is already running",
        (
            "Another `run.py add-problems` is already working on this run folder: one started from "
            "a terminal, another UI, or the button pressed twice. Wait for it to end or stop it, "
            "then start it again if something is missing: it redoes only what is missing."
        ),
    ),
    (
        "Problems can be added only before round 2 starts",
        (
            "Round 2 already exists, and its candidate was written for the problem set of round 1, "
            "so problems added to the problem folder since cannot be included in this run. Take "
            "the added files out of the problem folder to go on with this run, or start a new run "
            "in a new run folder (search.run_dir)."
        ),
    ),
    (
        "No run to add problems to",
        "There is no run in this run folder yet: the problems of the folder are all evaluated when "
        "a search starts.",
    ),
    (
        "has not started round 1",
        "Round 1 has no harness yet. Wait until it has started: the added problems join its "
        "evaluations then, or Continue includes them.",
    ),
    (
        "needs benchmark.batch_size: 0",
        (
            "With a random sample per round (benchmark.batch_size above 0) there is nothing to "
            "evaluate ahead: the added problems simply enter the draws of the later rounds."
        ),
    ),
    (
        "would not be comparable",
        (
            "A setting, the judge or the seed harness changed since the run started, so "
            "evaluations made now would not be comparable with the run's own. Undo that change "
            "(Settings > Validate lists it), or start a new run in a new run folder."
        ),
    ),
    (
        "No problem was added",
        (
            "The problem folder holds no problem the run does not list, or its problem set differs "
            "in another way (a problem was edited or removed): only added files can be evaluated "
            "this way. The Problems page lists what changed."
        ),
    ),
    (
        "Another search is running in",
        (
            "Another `run.py search` is working on this run folder (it holds the run's .lock file): one started from "
            "a terminal, another UI, or a Continue pressed twice. Wait for it to end, or stop it (the Overview shows "
            "a search started outside the UI with a Stop button), then continue."
        ),
    ),
    (
        "Pre-existing memory changed",
        (
            "A file that was already in the memory folder when this run started was modified or removed. "
            "Restore it, or start a new run folder."
        ),
    ),
    ("changed since frozen", FROZEN),
    ("Candidate source changed", FROZEN),
    ("Selected candidate changed since evaluation", FROZEN),
    (
        "Exported harness or prompts changed",
        (
            "The exported best/ folder in the run folder no longer matches the winning harness: a file in it was "
            "edited, added or removed (a stray file such as .DS_Store counts). Undo that change, or move best/ out "
            "of the run folder; Resume then exports the winner again."
        ),
    ),
    (
        "Harness origin does not match",
        (
            "A harness folder this run uses in the memory folder now belongs to another run: the memory folder was "
            "cleared and used again after this run started. This run cannot be continued. Start a new run in a new "
            "run folder."
        ),
    ),
    (
        "The seed harness changed",
        (
            "The seed harness (search.seed_harness) was edited after this run started; its files are part of the "
            "run's identity. Undo the change, or start a new run in a new run folder."
        ),
    ),
    (
        "search.seed_harness must be a folder",
        (
            "search.seed_harness must name a folder that holds harness.py, or a harness.py file. Fix it in Settings, "
            "or set it to '' so that the proposer writes round 1 too."
        ),
    ),
    (
        "Set benchmark.path",
        (
            "No problem set is configured. Set benchmark.path in Settings (the shipped workflows "
            "use ../jobs), then add problems on the Problems page."
        ),
    ),
    ("No problems found in", NO_PROBLEMS),
    (
        "Problem set not found",
        (
            "The problem set that benchmark.path names does not exist. Fix the path in Settings, or add problems on the "
            "Problems page, which creates the folder."
        ),
    ),
    ("Links are not supported in the problem folder", PROBLEM_SET),
    ("Two problem files have the id", PROBLEM_SET),
    ("Problem IDs collide", PROBLEM_SET),
    ("Problem file is not UTF-8 text", PROBLEM_SET),
    ("Problem file is not text", PROBLEM_SET),
    ("Empty problem statement", PROBLEM_SET),
    ("Missing or duplicate problem ID", PROBLEM_SET),
    (
        "benchmark.batch_size exceeds",
        (
            "benchmark.batch_size asks for more problems than the problem set holds. Lower it in Settings (0 = every "
            "problem), or add problems on the Problems page."
        ),
    ),
    (
        "paths must be separate",
        (
            "The run, memory, answers, papers and problem-set folders must be separate: none may lie inside another. "
            "Fix the paths in Settings."
        ),
    ),
    (
        "cannot contain the runner repository",
        (
            "A run, memory, answers, papers or problem-set path is this repository or a folder above it. Choose folders "
            "inside it (such as jobs/ and runs/) or elsewhere."
        ),
    ),
    (
        "Unknown setting in",
        (
            "The workflow file has a setting run.py does not know, perhaps one from an older version such as "
            "judge.python, judge.config or judge.args. Remove it; Settings > Validate shows what run.py accepts."
        ),
    ),
    (
        "target2.model must differ",
        (
            "The two base models need different model names, because llm(prompt, model=...) picks a base model by name. "
            "Change target2.model in Settings, or set it to '' to turn the second base model off."
        ),
    ),
    (
        "search.sandbox needs the codex command",
        (
            "The OS sandbox needs the Codex CLI on PATH: `codex sandbox` runs every harness, and Codex permission "
            "profiles confine the model roles. Install Codex, or set search.sandbox: false in Settings (harnesses "
            "then run unconfined, as your user)."
        ),
    ),
    (
        "Executable not found",
        (
            "A CLI named in a command setting (proposer, base model or judge) is not on PATH. Install it and sign in, or "
            "fix the command in Settings."
        ),
    ),
    (
        "No module named",
        (
            "The Python that runs run.py ({python}) is missing a required package{module}. Open System and use "
            "'Create environment', or pick an interpreter where requirements.txt is installed."
        ),
    ),
    (
        "not supported when using Codex with a ChatGPT account",
        (
            "The provider refused the model: the Codex CLI cannot use it with the ChatGPT account it is signed in "
            "to. Choose another model in Settings (for the role named in the error), or sign Codex in with an "
            "account that has it. ~/.codex/models_cache.json lists the models the CLI knows, which can include "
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
            "request again would not help (a base model call is not retried; the judge asks once more at "
            "most). Fix the setting in Settings (or update the CLI), then continue: finished work is kept."
        ),
    ),
    (
        "Codex used an unexpected tool",
        (
            "A Codex session produced an item its role may not use, such as an MCP or collaboration tool call. Open "
            "the failed call in the LLM ledger to see it. Resume repeats this step from the start."
        ),
    ),
    (
        "Codex did not complete successfully",
        (
            "A Codex session ended without finishing its turn: a 'turn.failed' event, a non-zero exit or no "
            "'turn.completed'. Check your Codex login and model access in a terminal, then Resume, which repeats "
            "this step."
        ),
    ),
    (
        "Claude Code did not complete successfully",
        (
            "The Claude Code session ended without a successful result (for example a usage limit or an API "
            "error). The call's stderr and event stream are in the LLM ledger. Continue (Resume) runs the "
            "failed step again: the proposal, or the evaluation."
        ),
    ),
    (
        "denied by policy",
        "A tool the session tried to use was blocked by the CLI's permission policy. The call's event stream shows which.",
    ),
    (
        "Proposer did not create harness.py",
        "The proposer finished without writing src/harness.py. Read its final message in the LLM ledger; Resume asks again.",
    ),
    (
        "Proposal failed",
        (
            "The proposer call failed (a provider error, a timeout, or no harness.py) and nothing was scored. The "
            "call is in the LLM ledger; Resume asks the proposer again."
        ),
    ),
    (
        "Judge failed",
        (
            "The judge could not return a verdict in two attempts (provider error, timeout or malformed output). "
            "Resume judges the same proof again without running the harness again."
        ),
    ),
    (
        "The harness process did not start",
        (
            "The sandboxed harness process did not start. The System page checks the OS sandbox; harness.log in the "
            "solver folder holds the startup error."
        ),
    ),
    (
        "Target failed",
        (
            "A base model call failed for good (a configuration problem, or the provider refused "
            "the request), or the harness process could not start, so that evaluation was not "
            "scored. The other evaluations of the round were allowed to finish and are kept; "
            "Resume repeats only the failed ones. The failed calls are in the LLM ledger. (A "
            "failure that may pass, such as an outage or the usage limit, does not end up here: "
            "it pauses the whole run, and Continue resumes it.)"
        ),
    ),
    ("Interrupted.", STOPPED),
    (
        "No valid candidate completed evaluation",
        "Every candidate in this run was invalid, so there is nothing to export. Look at the round results below.",
    ),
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


def form_of(body):
    """The settings form of a request: a mapping, or nothing."""
    form = body.get("form")
    if form is None:
        return {}
    if not isinstance(form, dict):
        raise ApiError(400, "'form' must be an object.")
    return form


def utf8(text):
    """The bytes to store for a text the page sent; a broken character is the request's fault."""
    try:
        return text.encode("utf-8")
    except UnicodeEncodeError:
        raise ApiError(
            400, "The text contains a character that cannot be stored as UTF-8."
        ) from None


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
        self.run_folders = {}  # workflow file -> ((mtime, size), the run folder it names)
        self.plans = {}
        self.probes = {}
        self.tool_versions = None
        self.index = {}
        self.roots = {str(ROOT.resolve()), str(STATE_DIR.resolve())}
        self.files = set()
        self.port = None
        # The workflow file chosen in this UI session (web_ui's --config, or a pick in the page). A shipped
        # template chosen this way is not replaced by workflow.local.yaml on the next bootstrap.
        self.explicit_config = None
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
            path = os.path.abspath(
                name
            )  # Not realpath: a venv's python is a link that must stay a link.
            if path not in unique and os.path.isfile(path):
                unique.append(path)
        return unique

    def probe(self, python, fresh=False):
        with self.lock:
            cached = self.probes.get(python)
            if cached and not fresh and time.time() - cached[0] < 300:
                return cached[1]
        try:
            completed = subprocess.run(
                [python, "-B", str(UI_DIR / "bridge.py"), "probe"],
                capture_output=True,
                text=True,
                errors="replace",
                timeout=120,
                check=False,
                cwd=str(ROOT),
            )
            lines = [line for line in completed.stdout.splitlines() if line.startswith("{")]
            result = (
                json.loads(lines[-1])
                if lines
                else {"error": (completed.stderr or "no output").strip()[-400:]}
            )
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            result = {"error": str(error)}
        result["python"] = python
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
            if result.get(
                "version_ok"
            ):  # New enough but missing packages: prefer the one that has PyYAML.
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
                    completed = subprocess.run(
                        [path, "--version"],
                        capture_output=True,
                        text=True,
                        errors="replace",
                        timeout=20,
                        check=False,
                    )
                    entry["version"] = (
                        (completed.stdout or completed.stderr).strip().splitlines()[0][:120]
                    )
                except (OSError, IndexError, subprocess.SubprocessError) as error:
                    entry["version"] = f"could not run: {error}"
            found[name] = entry
        with self.lock:
            self.tool_versions = (time.time(), found)
        return found

    def bridge_plan(self, config_path, fresh=False, preflight=False):
        """Ask run.py (through bridge.py) what a workflow file means. Without `preflight` the bridge makes
        run.py's preflight checks while refusing to start any program, because a file is asked about as soon
        as it is selected; with it (after an explicit click) run.py's preflight runs as `run.py check` runs
        it."""
        python = self.runner()
        if not python:
            return {
                "ok": False,
                "error": "No Python 3.11+ interpreter was found. Open System to choose or create one.",
            }
        preflight = bool(preflight)
        try:
            key = (str(config_path), os.stat(config_path).st_mtime_ns, python, preflight)
        except OSError as error:
            return {"ok": False, "error": str(error)}
        # The resume part depends on the run folder too: a run started, paused or ended since.
        folder = self.run_folder_of(str(config_path))
        if folder:
            marks = []
            for name in ("run.json", "paused.json", ".lock"):
                try:
                    info = os.stat(os.path.join(folder, name))
                    marks.append((info.st_mtime_ns, info.st_size))
                except OSError:
                    marks.append(None)
            key += tuple(marks)
        with self.lock:
            cached = self.plans.get(key)
            if cached and not fresh and time.time() - cached[0] < 12:
                return cached[1]
        argv = [python, "-B", str(UI_DIR / "bridge.py"), "plan", "--config", str(config_path)]
        if preflight:
            argv.append("--preflight")
        try:
            completed = subprocess.run(
                argv,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=240,
                check=False,
                cwd=str(ROOT),
            )
            lines = [line for line in completed.stdout.splitlines() if line.startswith("{")]
            if lines:
                result = json.loads(lines[-1])
            else:
                result = {
                    "ok": False,
                    "error": (completed.stderr or "The runner printed nothing.").strip()[-800:],
                }
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            result = {"ok": False, "error": f"Could not ask the runner: {error}"}
        result["runner"] = python
        if result.get("ok") and not isinstance(result.get("preflight"), dict):
            result["preflight"] = {"ok": None}  # Not run: nothing the file names was started.
        with self.lock:
            self.plans[key] = (time.time(), result)
            for old in [k for k, v in self.plans.items() if time.time() - v[0] > 600]:
                del self.plans[old]
        return result

    # ------------------------------------------------------------------ configurations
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
        path = self.config_path(value)
        if not path.is_file():
            raise ApiError(404, f"Workflow file not found: {path}")
        signature = path.stat().st_mtime_ns
        with self.lock:
            cached = self.contexts.get(str(path))
        if not cached or cached[0] != signature:
            cached = (signature, self._read_context(path))
            with self.lock:
                self.contexts[str(path)] = cached
        # The problem folder and the seed can appear or change without the workflow file changing, so
        # what they are on disk is looked up every time.
        paths = cached[1]["paths"]
        for folder in (paths["benchmark"], self._seed_folder(paths["seed_harness"])):
            if folder and os.path.isdir(folder):
                self.allow(folder)
        # Every figure this request weighs is weighed with this workflow file's token weights as they
        # are now (each request has a thread of its own).
        ledger.use_workflow(cached[1].get("text"))
        return dict(cached[1], benchmark_kind=settings.benchmark_kind(paths["benchmark"]))

    def _read_context(self, path):
        text, values, error = settings.load_yaml(path)
        form = settings.to_form(values)
        paths = settings.resolve_paths(values, path)
        iterations = (
            (values.get("search") or {}).get("iterations")
            if isinstance(values.get("search"), dict)
            else None
        )
        label = settings.short_label(path)
        recent = self.prefs.get("recent_configs", [])
        second = settings.target2_on(form)
        # Which roles are offline stand-in programs, by the program each command starts. Each role is judged
        # on its own: one stand-in does not make the other calls free. A second base model that is off is
        # never called, so it is no stand-in and does not stop the rest from being the offline demo.
        stand_ins = {
            role: isinstance(form[role].get("command"), list)
            and bool(ledger.is_fake(form[role]["command"]))
            and (role != "target2" or second)
            for role in ("proposer", "target", "target2", "judge")
        }
        used = [role for role in stand_ins if role != "target2" or second]
        context = {
            "path": str(path),
            "label": label,
            "text": text,
            "error": error,
            "form": form,
            "paths": paths,
            "iterations": iterations
            if isinstance(iterations, int) and not isinstance(iterations, bool)
            else None,
            "template": settings.is_template(path),
            "read_only": settings.writable_config(path, recent + [str(path)]),
            "target2_on": second,
            "stand_ins": stand_ins,
            # A workflow is the offline demo only when nothing in it reaches a provider, wherever the file lives.
            "demo": all(stand_ins[role] for role in used),
            "modified": path.stat().st_mtime,
        }
        for key in ("run_dir", "memory_dir", "answers_dir", "papers_dir"):
            self.allow(paths[key])
        self.allow(str(path.parent))
        # Of a problem set that is one file, only a CSV or JSONL file is readable, so that naming a file
        # in a workflow cannot open any file. A problem folder is allowed like the other folders.
        if paths["benchmark"].lower().endswith((".csv", ".jsonl")):
            with self.lock:
                self.files.add(paths["benchmark"])
        return context

    @staticmethod
    def _seed_folder(value):
        """The folder that holds the seed's harness.py, as run.seed_folder finds it; '' for none."""
        if not value:
            return ""
        if os.path.basename(value) == "harness.py" and os.path.isfile(value):
            return os.path.dirname(value)
        return value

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

    def memory_for(self, context):
        """A started run keeps using the memory folder recorded in its run.json."""
        paths = context["paths"]
        saved = (
            ledger.read_json(os.path.join(paths["run_dir"], "run.json"))
            if paths["run_dir"]
            else None
        )
        memory = saved
        for key in ("identity", "config", "storage", "memory_dir"):
            memory = memory.get(key) if isinstance(memory, dict) else None
        if isinstance(memory, str) and memory:
            self.allow(memory)
            return memory
        return paths["memory_dir"]

    def live(self, context, outside=None):
        """True while a search works on this workflow: one started here on its run folder, or one started
        outside the UI with this very workflow file (`outside`: those, when the caller already has them)."""
        run_dir = context["paths"]["run_dir"]
        for job in self.jobs.running(SEARCH_KINDS):
            if job.get("run_dir") == run_dir:
                return True
        return bool(self.outside(context) if outside is None else outside)

    def adding(self, context):
        """True while the evaluation of added problems works on this run folder: a job of this UI,
        or a process that holds <run_dir>/.added.lock (a terminal, another UI). It is no search, so
        it does not make the run live, but its calls are in flight and its waits are the run's."""
        run_dir = context["paths"]["run_dir"]
        if not run_dir:
            return False
        for job in self.jobs.running(("add_problems",)):
            if job.get("run_dir") == run_dir:
                return True
        return scan.lock_held(os.path.join(run_dir, scan.ADDED_LOCK_FILE))

    def outside_added(self, context):
        """The add-problems processes started outside the UI that work on this run (the process
        table is read now: one that has not yet taken the lock is found here, not by adding())."""
        return [
            entry
            for entry in self.jobs.external_added()
            if self.ours(entry, context, scan.ADDED_LOCK_FILE)
        ]

    def outside(self, context, entries=None):
        """Searches started outside the UI (a terminal, another UI) that work on this run: they use this very
        workflow file, or another file whose run folder is this one (Save as writes such copies). A search on
        another run never counts, whatever its file is called."""
        found = self.jobs.external_searches() if entries is None else entries
        return [entry for entry in found if self.ours(entry, context)]

    def ours(self, entry, context, lock=scan.LOCK_FILE):
        """Whether an outside process (an entry of Jobs.external_searches, or of external_added with
        the lock file of add-problems) works on this workflow's run."""
        if jobs.same_workflow(entry, context["path"]):
            return True
        run_dir = context["paths"]["run_dir"]
        if not run_dir:
            return False
        if self.holds_lock(entry, run_dir, lock):
            return True
        for candidate in jobs.workflow_candidates(entry):
            other = self.run_folder_of(candidate)
            if other and same_place(other, run_dir):
                return True
        return False

    @staticmethod
    def holds_lock(entry, run_dir, lock=scan.LOCK_FILE):
        """Whether an outside search (one entry of Jobs.external_searches) is the one holding <run_dir>/.lock,
        whatever workflow file it names: run.py writes its pid there once it has the lock. The file stays when
        the search ends, so a later process that got the same pid does not count: the holder started before
        the file was last written. The same for an add-problems process and <run_dir>/.added.lock
        (`lock`)."""
        pid = scan.lock_holder(run_dir, lock)
        if pid is None or entry.get("pid") != pid:
            return False
        try:
            written = os.stat(os.path.join(run_dir, lock)).st_mtime
            started = calendar.timegm(
                time.strptime(" ".join(str(entry.get("started")).split()), "%a %b %d %H:%M:%S %Y")
            )
        except (OSError, ValueError, OverflowError):
            return False
        return started <= written + 1

    def run_folder_of(self, path):
        """The run folder a workflow file names, cached by the file's size and mtime; None for anything else."""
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
        values = settings.load_yaml(Path(path))[1]
        try:
            folder = settings.resolve_paths(values, Path(path)).get("run_dir") or None
        except (OSError, ValueError, TypeError, AttributeError):
            folder = None
        with self.lock:
            if len(self.run_folders) > 200:
                self.run_folders.clear()
            self.run_folders[path] = (mark, folder)
        return folder

    # ------------------------------------------------------------------ GET handlers
    def api_bootstrap(self, query):
        recent = self.prefs.get("recent_configs", [])
        configs = settings.list_configs(recent)
        last = self.prefs.get("last_config")
        selected = last if last and os.path.isfile(last) else None
        local = settings.WORKFLOWS / "workflow.local.yaml"
        chosen = bool(
            selected
            and self.explicit_config
            and os.path.abspath(selected) == os.path.abspath(self.explicit_config)
        )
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
            "schema": settings.SCHEMA,
            "student_defaults": settings.STUDENT_DEFAULTS,
            "efforts": settings.EFFORTS,
            "configs": configs,
            "selected": selected,
            "pid": os.getpid(),
        }

    def api_configs(self, query):
        return {"configs": settings.list_configs(self.prefs.get("recent_configs", []))}

    def api_config(self, query):
        context = self.context(one(query, "path"))
        self.prefs.remember_config(context["path"])
        # A file the user chose in the page, not the page restoring its last one.
        if one(query, "pick") == "1":
            self.explicit_config = context["path"]
        return context

    def api_plan(self, query):
        """What run.py makes of the file. Selecting a file asks this, so by default nothing the file names is
        started; `preflight=1` (sent after an explicit Start, Resume or Check) runs run.py's preflight as
        `run.py check` does."""
        context = self.context(one(query, "path"))
        return self.bridge_plan(
            context["path"],
            fresh=one(query, "fresh") == "1",
            preflight=one(query, "preflight") == "1",
        )

    def api_state(self, query):
        context = self.context(one(query, "config"))
        paths = context["paths"]
        # One look at the process table per request. `here` marks the searches that use this workflow file:
        # only those make the run live, and only those may be stopped from its page.
        external = [
            dict(entry, here=bool(self.ours(entry, context)))
            for entry in self.jobs.external_searches()
        ]
        live = self.live(context, [entry for entry in external if entry["here"]])
        # The same for the processes that evaluate problems added to the run (`run.py
        # add-problems`): not searches, so they never make the run live; the page has a card.
        external_added = [
            dict(entry, here=bool(self.ours(entry, context, scan.ADDED_LOCK_FILE)))
            for entry in self.jobs.external_added()
        ]
        job = added_job = research_job = None
        for candidate in self.jobs.list(200):
            if candidate["kind"] == "research":
                # Found by its papers folder, which the workflow files of other runs may share.
                if research_job is None and self.same_papers(candidate, paths["papers_dir"]):
                    research_job = candidate
                continue
            if candidate.get("run_dir") != paths["run_dir"]:
                continue
            if job is None and candidate["kind"] in SEARCH_KINDS:
                job = candidate
            elif added_job is None and candidate["kind"] == "add_problems":
                added_job = candidate
        run = None
        memory = paths["memory_dir"]
        if paths["run_dir"]:
            run = scan.scan_run(paths["run_dir"], paths["memory_dir"], context["iterations"], live)
            if not live:
                # .lock stays after a search ends: its pid only means something while one runs.
                run["lock_pid"] = None
            if run.get("memory_dir"):
                memory = run["memory_dir"]
                self.allow(memory)
        state = {
            "now": time.time(),
            "live": live,
            "job": job,
            "running": self.jobs.running(),
            "external": external,
            # What add-problems did in the run folder and whether it works now (the same as
            # run.added), the newest job of this UI for it, and the processes started outside the UI.
            "added": (run or {}).get("added"),
            "added_job": added_job,
            "external_added": external_added,
            # Start research: this UI's newest research job on the papers folder, the newest record.
            "research": self.research_state(context, research_job),
            "run": run,
            "memory_harnesses": self.harness_count(memory),
            "config_modified": context["modified"],
            # Read on every request, so the page follows edits made to the files after it selected them.
            "stand_ins": context.get("stand_ins"),
        }
        # A search that paused or completed while no UI watched it ended with an unknown exit code:
        # that is no failure to explain.
        settled = bool(
            run and (run.get("paused") or (run.get("current") or {}).get("stage") == "done")
        )
        ended = job and job["status"] in ("failed", "lost", "ended", "stopped")
        if ended and not (job["status"] == "ended" and settled):
            state["diagnosis"] = self.diagnose(job, context)
        # An add-problems job that ended without leaving a record of its own (run.py refused it):
        # the record explains every other end.
        if added_job and added_job["status"] in ("failed", "lost", "ended", "stopped"):
            if not self.described(added_job, (run or {}).get("added")):
                state["added_diagnosis"] = self.diagnose(added_job, context)
        return state

    @staticmethod
    def research_folder(paths):
        """Where `run.py research` keeps one folder of records per research: <parent of
        search.run_dir>/research ('' without a run folder)."""
        run_dir = paths.get("run_dir")
        if not run_dir:
            return ""
        return os.path.join(os.path.dirname(run_dir.rstrip("/\\")), "research")

    def research_state(self, context, job):
        """What the Overview shows of Start research: `job`, the newest research job of this UI on
        this workflow's papers folder; the newest record run.py research left for that papers
        folder (scan.research_record, the job's own or an earlier one); index.md when the papers
        folder holds one; and, for a job that ended without a result of its own, why (from the end
        of its log)."""
        paths = context["paths"]
        folder = (job or {}).get("records_dir") or self.research_folder(paths)
        self.allow(folder)  # The page reads the prompt sent and the answer from there.
        record = scan.research_record(folder, paths["papers_dir"]) if folder else None
        # The job's own record was written when the job started or later; an older one is an
        # earlier research's. Without a job, the newest record is the one to show.
        began = (job or {}).get("started_at") or 0
        own = bool(record) and (record["written"] or 0) + 1 >= began
        index = os.path.join(paths["papers_dir"], "index.md") if paths["papers_dir"] else ""
        state = {
            "job": job,
            "record": record,
            "own": own,
            "papers_dir": paths["papers_dir"],
            "records_dir": folder,
            "index": index if index and os.path.isfile(index) else None,
        }
        # A job that ended without a result of its own (run.py refused it, it failed before the
        # end, or it was killed) is explained from the end of its log.
        ended = job and job["status"] in ("failed", "lost", "ended", "stopped")
        if ended and not (own and record["status"]):
            state["diagnosis"] = self.diagnose(job, context)
        return state

    @staticmethod
    def same_papers(job, papers):
        """Whether a research job works on this papers folder, however each spells it."""
        return bool(papers and job.get("papers_dir")) and same_place(job["papers_dir"], papers)

    @staticmethod
    def research_alive(folder):
        """Whether the run.py research whose records are in `folder` still runs: it has written no
        result.json yet, and the PID its request.json names is a live `run.py research` process
        (a job of this UI or one started in a terminal). True when the processes cannot be listed:
        a research is never called over on a guess."""
        if os.path.isfile(os.path.join(folder, "result.json")):
            return False
        pid = ledger.read_object(os.path.join(folder, "request.json")).get("pid")
        table = jobs.process_table()
        if table is None:
            return True
        info = table.get(pid) if isinstance(pid, int) else None
        command = (info or {}).get("command") or ""
        return "run.py" in command and " research" in command and "<defunct>" not in command

    def api_research(self, query):
        """What the Start research dialog shows before anything starts: the default task
        (prompts/research_task.md without its outer blank space), the researcher (the proposer's
        settings, which run.py research uses), the papers folder with what it holds now (all of it
        but .gitkeep goes to the Trash), where the records go, and `running`: a research on this
        papers folder that runs now (also one started in a terminal, which this UI has no job of),
        for the dialog to warn about; it is no reason to refuse."""
        context = self.context(one(query, "config"))
        papers = context["paths"]["papers_dir"]
        task = ledger.read_text(ROOT / "prompts" / "research_task.md")[0]
        try:
            held = sorted(name for name in os.listdir(papers) if name != ".gitkeep")
        except (OSError, ValueError):
            held = []  # No papers folder, or not there yet: nothing to move.
        proposer = context["form"]["proposer"]
        keys = ("backend", "model", "effort", "ultracode", "web_search", "network")
        folder = self.research_folder(context["paths"])
        record = scan.research_record(folder, papers) if folder else None
        running = None
        if record and not record["status"] and self.research_alive(record["dir"]):
            running = {key: record.get(key) for key in ("dir", "pid", "started")}
        return {
            "error": context["error"],
            "task": task.strip(),
            "keep_top": 10,
            "papers_dir": papers,
            "papers": {"count": len(held), "names": held[:12]},
            "researcher": {key: proposer.get(key) for key in keys},
            "records_dir": folder,
            "running": running,
            "searches": self.searches_on(papers) if papers else [],
        }

    def searches_on(self, papers):
        """The workflow files of the searches running now (this UI's jobs and ones started in a
        terminal) whose proposer uses this papers folder: it reads it (read-only)."""
        configs = [job.get("config") for job in self.jobs.running(SEARCH_KINDS)]
        for entry in self.jobs.external_searches():
            found = [path for path in jobs.workflow_candidates(entry) if os.path.isfile(path)]
            configs.append(found[0] if found else None)
        using = []
        for config in dict.fromkeys(path for path in configs if path):
            values = settings.load_yaml(config)[1]
            other = settings.resolve_paths(values, config)["papers_dir"]
            if other and same_place(other, papers):
                using.append(config)
        return using

    @staticmethod
    def described(job, record):
        """Whether the record add-problems kept (run.added) says how this job ended: it is the job's
        own (it began after the job did) and it was finished (done or failed), not left at running by
        a process that was killed."""
        try:
            began = calendar.timegm(time.strptime(str(record["started"])[:19], "%Y-%m-%dT%H:%M:%S"))
            finished = record["status"] in ("done", "failed")
        except (TypeError, KeyError, ValueError, OverflowError):
            return False
        # The record's clock has whole seconds; the process starts a moment after the job does.
        return finished and began + 1 >= (job.get("started_at") or 0)

    @staticmethod
    def harness_count(memory):
        """How many harness folders the memory folder holds right now, whichever run made them."""
        if not isinstance(memory, str) or not memory:
            return 0
        try:
            return sum(
                1
                for entry in os.scandir(memory)
                if scan.HARNESS.fullmatch(entry.name) and entry.is_dir()
            )
        except (OSError, ValueError):
            return 0

    def diagnose(self, job, context=None):
        """Turn the end of a failed job's console into a plain explanation and a next step."""
        kind = job.get("kind")
        stopped = {"add_problems": STOPPED_ADDED, "research": STOPPED_RESEARCH}.get(kind, STOPPED)
        if job.get("stop_requested"):
            # A search that was force-stopped (the user's click, after a pause that took too
            # long) saved nothing more: Continue goes on from what was last saved. (A research is
            # not continued: STOPPED_RESEARCH says what to do.)
            killed = [jobs.FORCED] if job.get("forced") and kind != "research" else []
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

    def records(self, context, index=None):
        """Every call the ledger lists for a workflow file, with "running" settled against what runs now.
        `index` is scan.run_index of the selected run folder, when the caller has it already: the runs next
        to it keep the judge records of the runs that share its memory folder."""
        memory = self.memory_for(context)
        live = self.live(context)
        run_dir = context["paths"]["run_dir"]
        if index is None:
            index = scan.run_index([run_dir]) if run_dir else {}
        runs = {
            run_id: entry.get("dir") for run_id, entry in index.items() if isinstance(entry, dict)
        }
        books = ledger.price_books(runs, context.get("text"))
        calls = []
        if memory:
            calls += ledger.scan_memory(memory, runs=runs, books=books)
        calls += ledger.scan_loose(STATE_DIR / "solve", "s", "(single solve)", books=books)
        calls += ledger.scan_loose(STATE_DIR / "judge", "u", "(single judge)", books=books)
        # The researcher's calls of Start research, next to the run folder (not part of any run).
        research = self.research_folder(context["paths"])
        if research:
            calls += ledger.scan_research(research, books=books)
        busy = {
            os.path.basename(job.get("solve_dir") or job.get("judge_dir") or "")
            for job in self.jobs.running()
        }
        # The memory folder may be shared: a search of another workflow that writes it keeps its calls running.
        key = self._memory_key(memory)
        writing = (
            live
            or bool(
                key
                and any(
                    jobs.same_key(job.get("key"), key) for job in self.jobs.running(SEARCH_KINDS)
                )
            )
            or self.adding(context)  # Added problems are evaluated by a process of their own.
        )
        result = []
        for call in calls:
            if call.get("retry_pending") and writing:
                call = dict(call, status="retrying")  # runtime waits to try that request again.
            if call.get("status") == "running":
                identifier = str(call.get("id") or "")
                loose = identifier[:2] in ("s:", "u:")
                if identifier.startswith("r:"):
                    # A research runs while its run.py research does (scan_research).
                    name = identifier[2:].split("/")[0]
                    active = self.research_alive(os.path.join(research, name))
                else:
                    active = (
                        (identifier.split(":", 1)[1].split("/")[0] in busy) if loose else writing
                    )
                if not active:
                    # Nothing that could still record this call runs any more (run.py itself was killed):
                    # the ledger reads what its event stream holds instead.
                    call = ledger.interrupted(call)
                else:
                    # In flight: what its event stream says so far (a lower bound, never a bare 0).
                    stream = os.path.join(call["path"], "stdout.jsonl")
                    call = dict(
                        call,
                        activity=ledger.last_activity(stream, call["backend"])
                        if call.get("stream_bytes")
                        else "",
                        live=ledger.live_estimate(
                            stream, call["backend"], call.get("prompt_bytes") or 0
                        ),
                    )
            result.append(call)
        with self.lock:
            self.index[context["path"]] = {call.get("id"): call for call in result}
        return result, live

    @staticmethod
    def ledger_students(context):
        """The base models whose weights the ledger applies: the workflow file's as it is now (see
        ledger.weights_for), or the run's saved ones (run.json) when the file names none."""
        run_dir = context["paths"]["run_dir"]
        found = ledger.workflow_students(context.get("text"))
        return found or (ledger.run_students(run_dir) if run_dir else [])

    def record(self, query, fresh=False):
        context = self.context(one(query, "config"))
        identifier = one(query, "id", "")
        with self.lock:
            found = None if fresh else (self.index.get(context["path"]) or {}).get(identifier)
        if not found:
            self.records(context)
            with self.lock:
                found = (self.index.get(context["path"]) or {}).get(identifier)
        if not found:
            raise ApiError(404, "That call is no longer on disk.")
        return found

    def api_ledger(self, query):
        context = self.context(one(query, "config"))
        run_dir = context["paths"]["run_dir"]
        index = scan.run_index([run_dir]) if run_dir else {}
        calls, live = self.records(context, index)
        saved = ledger.read_json(os.path.join(run_dir, "run.json")) if run_dir else None
        return {
            "calls": calls,
            "live": live,
            "runs": index,
            "current_run": saved.get("id") if isinstance(saved, dict) else None,
            "memory_dir": self.memory_for(context),
            "students": self.ledger_students(context),
            "default_weights": {
                name: ledger.default_weights(name) for name in ledger.DEFAULT_PRICES
            },
            "now": time.time(),
        }

    def run_calls(self, context):
        """(the calls of the selected run, run id, run folder, live): the ledger's rows of this run only."""
        calls, live = self.records(context)
        run_dir = context["paths"]["run_dir"]
        saved = ledger.read_json(os.path.join(run_dir, "run.json")) if run_dir else None
        run_id = saved.get("id") if isinstance(saved, dict) else None
        mine = [call for call in calls if run_id is not None and call.get("run_id") == run_id]
        return mine, run_id, run_dir, live

    @staticmethod
    def episodes_of(calls):
        """{solver folder: launch.json} of the harness runs the base model calls belong to."""
        found = {}
        for call in calls:
            if call.get("kind") != "student" or not call.get("path"):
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
        """{episode folder name (monitor.jsonl's key): "problem, role of harness"} for the run's harness runs."""
        names = {}
        rows = {os.path.dirname(str(call.get("path") or "")): call for call in calls}
        for solver, launch in episodes.items():
            folder = launch.get("episode")
            call = rows.get(solver) or {}
            if isinstance(folder, str) and folder:
                label = f"{call.get('problem') or '?'} · {call.get('harness') or ''} {call.get('role') or ''}".strip()
                names[os.path.basename(folder.rstrip("/\\"))] = {"label": label, "solver": solver}
        return names

    def limits_of(self, calls, run_dir, episodes, live, wait=0.0):
        """The weekly-limit panel: the Codex reading with its history and projection, and the 7-day
        utilization Claude Code reported last in one of the run's Claude Code calls. The running
        problems' time limits count only while a search (or add-problems) runs."""
        deadlines = self.deadlines(calls, episodes) if live else []
        found = measures.weekly(run_dir, deadlines, wait=wait)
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
        found = measures.run_memory(
            run_dir, {name: entry["label"] for name, entry in names.items()}
        )
        if found:
            for entry in found["current"] + found["episodes"]:
                known = names.get(entry["name"])
                entry["solver"] = known["solver"] if known else None
        return found

    def api_usage(self, query):
        """What the selected run has used so far, small enough to poll from the Overview every ~10 s:
        `totals` (overall, by role, by model, by harness and by problem: exact tokens by kind of the calls
        that have figures, and apart from them `in_flight`, the live estimate of the calls still running),
        the calls in flight one by one, the weekly limit (see api_limits) and the memory (RAM) of the run.
        `unreported` counts calls that ended with no usage on record, `partial` those whose figures were
        read from their event stream and `lower_bound` those whose figures are only a lower bound."""
        context = self.context(one(query, "config"))
        calls, run_id, run_dir, live = self.run_calls(context)
        episodes = self.episodes_of(calls)
        names = self.episode_names(calls, episodes)
        flying = []
        now = time.time()
        for call in calls:
            if call.get("status") != "running":
                continue
            flying.append(
                {
                    key: call.get(key)
                    for key in (
                        "id",
                        "kind",
                        "sub",
                        "model",
                        "backend",
                        "student",
                        "harness",
                        "role",
                        "problem",
                        "iteration",
                        "started",
                        "activity",
                        "live",
                    )
                }
            )
            flying[-1]["elapsed"] = max(0.0, now - call["started"]) if call.get("started") else None
        # A search, or the evaluation of added problems, makes calls that wait and have time limits.
        working = live or self.adding(context)
        limits = self.limits_of(calls, run_dir, episodes, working)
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
            # a search (or add-problems) that runs now can have them.
            "waiting": measures.waiting(run_dir) if working else None,
            "students": self.ledger_students(context),
            "series": not trimmed,
            "now": now,
        }

    def post_retry_now(self, body):
        """Ask the search that runs a workflow file to try every waiting call again at once: create
        <run_dir>/retry-now, which the runner looks for while calls wait (and deletes)."""
        context = self.context(body.get("config") if isinstance(body, dict) else None)
        run_dir = context["paths"]["run_dir"]
        if not run_dir or not os.path.isfile(os.path.join(run_dir, "run.json")):
            raise ApiError(404, "This workflow file has no run yet.")
        if not (self.live(context) or self.adding(context)):
            raise ApiError(409, "No search of this run is running now: nothing waits.")
        if measures.waiting(run_dir) is None:
            raise ApiError(409, "No call of this run is waiting now.")
        path = os.path.join(run_dir, "retry-now")
        with open(path, "a", encoding="utf-8"):
            pass
        return {"created": path}

    def api_limits(self, query):
        """The weekly limit: the Codex account's reading (`codex app-server`, cached for 30 s and taken in the
        background; `wait=1` waits up to 25 s for a fresh one), the run's history of readings (monitor.jsonl)
        and the reading before it started (limits_baseline.json), the points spent since, the burn rate, when
        the limit would be reached at that rate, and Claude Code's own 7-day utilization. Account-wide."""
        context = self.context(one(query, "config"))
        calls, _, run_dir, live = self.run_calls(context)
        wait = 25.0 if one(query, "wait") == "1" else 0.0
        episodes = self.episodes_of(calls)
        return self.limits_of(calls, run_dir, episodes, live or self.adding(context), wait=wait)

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
        return ledger.call_timeline(
            self.record(query), max(0, number(query.get("offset"), "offset", 0))
        )

    def api_call_line(self, query):
        return {"text": ledger.call_line(self.record(query), number(query.get("line"), "line", 0))}

    def api_harnesses(self, query):
        context = self.context(one(query, "config"))
        memory = self.memory_for(context)
        run_dir = context["paths"]["run_dir"]
        saved = ledger.read_json(os.path.join(run_dir, "run.json")) if run_dir else None
        best = ledger.read_json(os.path.join(run_dir, "best", "manifest.json")) if run_dir else None
        harnesses = scan.scan_harnesses(memory) if memory else []
        current = saved.get("id") if isinstance(saved, dict) else None
        winner = best.get("harness") if isinstance(best, dict) else None
        # The exported winner is offered as "best" only while the memory folder still holds that harness
        # of this run: the folder may have been cleared, or reused by another run, since the export.
        if not any(
            isinstance(entry, dict)
            and entry.get("name") == winner
            and entry.get("run_id") == current
            for entry in harnesses
        ):
            winner = None
        return {
            "memory_dir": memory,
            "harnesses": harnesses,
            "runs": scan.run_index([run_dir]) if run_dir else {},
            "current_run": current,
            "best": winner,
        }

    def api_harness(self, query):
        context = self.context(one(query, "config"))
        run_dir = context["paths"]["run_dir"]
        saved = ledger.read_json(os.path.join(run_dir, "run.json")) if run_dir else None
        try:
            # A proposal attempt can be running only in a harness of the run that is live right now.
            # The run folder holds the memory index its proposer was shown last.
            return scan.harness_detail(
                self.memory_for(context),
                str(one(query, "name", "")),
                live=self.live(context),
                run_id=saved.get("id") if isinstance(saved, dict) else None,
                run_dir=run_dir or None,
            )
        except ValueError as error:
            raise ApiError(404, str(error)) from error

    def api_diff(self, query):
        context = self.context(one(query, "config"))
        memory = self.memory_for(context)
        first, second = one(query, "a", ""), one(query, "b", "")
        for name in (first, second):
            if not scan.HARNESS.fullmatch(name):
                raise ApiError(400, "Choose two harnesses to compare.")
        return {
            "a": first,
            "b": second,
            "changes": scan.diff_bundles(
                os.path.join(memory, first, "src"),
                os.path.join(memory, second, "src"),
                first,
                second,
            ),
        }

    def api_evaluation(self, query):
        context = self.context(one(query, "config"))
        folder = self.allowed(one(query, "dir", ""))
        if not os.path.isfile(os.path.join(folder, "evaluation.json")):
            raise ApiError(404, "No evaluation is recorded in that folder yet.")
        judges, hidden = self.judge_records(context, folder)
        return dict(scan.evaluation_detail(folder, judges), judge_hidden=hidden)

    def judge_records(self, context, folder):
        """(the folder of an evaluation's judge records, where they are if this UI may not read them).

        run.py keeps them in the run folder, at run_dir/judge/<harness>/<problem>/<evaluation>; the
        evaluation's result.json names the review it used (judge_dir). Before there is a result, the
        place is taken from this workflow's run folder. A folder is used only when it mirrors the
        evaluation's place in memory and lies where this UI may read, so that a result.json edited
        by hand cannot show other files as judge records."""
        record = ledger.read_json(os.path.join(folder, "result.json"))
        named = record.get("judge_dir") if isinstance(record, dict) else None
        tail = os.path.normpath(folder).split(os.sep)[-3:]
        candidates = [os.path.dirname(named)] if isinstance(named, str) and named.strip() else []
        if context["paths"]["run_dir"]:
            candidates.append(scan.judge_folder(context["paths"]["run_dir"], folder))
        usable, hidden = [], None
        for candidate in candidates:
            parts = os.path.normpath(os.path.realpath(candidate)).split(os.sep)
            if len(parts) < 5 or parts[-3:] != tail or parts[-4] != "judge":
                continue
            try:
                usable.append(self.allowed(candidate))
            except ApiError:
                hidden = hidden or candidate
        for path in usable:
            if os.path.isdir(path):
                return path, None
        # Not written yet (the proof is still being solved), or kept where this UI may not read.
        return (usable[0] if usable else None), hidden

    # ------------------------------------------------------------------ the problem set (Problems page)
    def problem_set(self, context):
        """The selected workflow's problem set as problems.listing reads it, with its answer files."""
        form = context.get("form") if isinstance(context.get("form"), dict) else {}
        benchmark = form.get("benchmark") if isinstance(form.get("benchmark"), dict) else {}
        batch = benchmark.get("batch_size")
        return problems.listing(
            context["paths"].get("benchmark") or "",
            answers=context["paths"].get("answers_dir") or "",
            id_column=str(benchmark.get("id_column") or "id"),
            problem_column=str(benchmark.get("problem_column") or "problem_statement"),
            batch=batch if isinstance(batch, int) and not isinstance(batch, bool) else 0,
        )

    def problems_answer(self, context):
        found = self.problem_set(context)
        if found["mode"] == "folder":
            self.allow(found["path"])
        found["read_only"] = self._problems_read_only(context, found)
        found["answers_read_only"] = self._writable(found["answers_dir"], "answers")
        check = problems.run_check(
            context["paths"]["run_dir"], found["path"], found["problems"], found["mode"]
        )
        if check is not None:
            check["live"] = self.live(context)
        found["run"] = check
        return found

    def api_problems(self, query):
        """The problem set of the selected workflow: every problem with its file, statement and answer files,
        what run.py would refuse, and whether the run in the run folder would still accept it. The Solve
        page and the Scoreboard read the ids and statements from here too."""
        return self.problems_answer(self.context(one(query, "config")))

    def _writable(self, folder, what):
        """Why the Problems page may not write in this folder ('' when it may). Inside the repository only
        jobs/, answers/ and runs/ are written; elsewhere any folder an opened workflow may name (see allow)."""
        if not folder:
            return f"No {what} folder is set in this workflow."
        real = os.path.realpath(folder)
        try:
            inside = os.path.relpath(real, os.path.realpath(str(ROOT)))
        except ValueError:  # Another drive on Windows.
            inside = os.pardir
        top = inside.split(os.sep)[0]
        if top != os.pardir and top not in ("jobs", "answers", "runs"):
            return (
                f"For safety the UI writes {what} inside this repository only in jobs/, answers/ and runs/; "
                f"{real} is elsewhere in it."
            )
        if not self.allow(real):
            return (
                f"For safety the UI does not write {what} in {real}: it is the top of a disk, your home folder "
                "or a folder that holds this repository."
            )
        return ""

    def _problems_read_only(self, context, found):
        """Why problem files cannot be added or changed here ('' when they can)."""
        if found["mode"] == "unset":
            return "No problem set is configured. Set benchmark.path in Settings; the shipped workflows use ../jobs."
        if found["mode"] == "file":
            return (
                f"This workflow reads its problems from {os.path.basename(found['path'])}, a CSV or JSONL file, so "
                "they are listed here read-only. Point benchmark.path at a folder (the shipped workflows use "
                "../jobs) to add and edit problem files here."
            )
        path = found["path"]
        if found["mode"] == "missing" and (
            path.lower().endswith((".csv", ".jsonl")) or not os.path.isdir(os.path.dirname(path))
        ):
            return f"The problem set {path} does not exist."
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
        answers = context["paths"].get("answers_dir") or ""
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
            raise ApiError(
                409,
                f"{name or 'That problem'} is no longer in the problem folder. Refresh the page.",
            )
        return row

    @staticmethod
    def _statement_data(body, what):
        text = body.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError(
                400,
                f"The {what} is empty. run.py refuses an empty problem file; write the text first.",
            )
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
        wanted = {identifier.casefold(), scan.problem_folder(identifier).casefold()}
        for other in found["problems"]:
            if other is row or (row is not None and other["file"] == row["file"]):
                continue
            if {other["id"].casefold(), scan.problem_folder(other["id"]).casefold()} & wanted:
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
        row = next(
            (
                r
                for r in found["problems"]
                if (r["file"] == name if name else r["id"] == identifier)
            ),
            None,
        )
        if row is None:
            raise ApiError(404, "That problem is no longer in the problem set. Refresh the page.")
        answers = []
        root = os.path.realpath(found["answers_dir"]) if found["answers_dir"] else ""
        for relative in row["answers"]:
            path = os.path.join(root, relative)
            entry = {
                "path": relative,
                "editable": problems.answer_editable(row["id"], relative),
                "text": "",
                "size": None,
            }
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
        return {
            "problem": row,
            "answers": answers,
            "answers_dir": found["answers_dir"],
            "mode": found["mode"],
        }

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
            raise ApiError(
                409, f"There is already a problem with the id {other['id']} ({other['file']})."
            )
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
            raise ApiError(
                409, f"There is already a problem with the id {other['id']} ({other['file']})."
            )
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
            answer_moved=moved[0] if moved else None,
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
        """Write a reference answer only the proposer reads: an existing editable answer file (`file`), or a new
        answers/<id><suffix>."""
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

    @staticmethod
    def _tail(path, limit):
        """(the last `limit` bytes of a file as text, its size); ('', 0) when it is missing."""
        try:
            size = os.path.getsize(path)
            with open(path, "rb") as stream:
                stream.seek(max(0, size - limit))
                return stream.read(limit).decode("utf-8", errors="replace"), size
        except OSError:
            return "", 0

    def _job_of(self, key, folder):
        """The newest job started for this solve or judge folder (meta `solve_dir` or `judge_dir`)."""
        return next((job for job in self.jobs.list(200) if job.get(key) == folder), None)

    def _ended_without(self, key, folder):
        """When the job for a folder has ended without writing its result: what it said and why."""
        job = self._job_of(key, folder)
        if not job or job["status"] in ("running", "stopping", "finished"):
            return None
        return dict(self.diagnose(job), status=job["status"], job=job["id"])

    def api_solves(self, query):
        """Single-problem runs started from the Solve page, newest first, each with the judge runs on its proof.

        A solve folder (ui state/solve/<name>) holds solve.json, problem.md, src/ (the private copy of the harness)
        and out/, the folder `run.py solve` wrote: result.json, proof.md, harness.log, call-NNN/ and work/. A judge
        folder (ui state/judge/<name>) holds judge.json and out/, the folder `run.py judge` wrote: result.json,
        schema.json and one attempt-K/ per critic call (error.json when both attempts failed)."""
        busy = {
            str(job.get("judge_dir") or job.get("solve_dir") or "") for job in self.jobs.running()
        }
        judged = {}
        folder = STATE_DIR / "judge"
        for name in sorted(os.listdir(folder)) if folder.is_dir() else []:
            base = folder / name
            info = ledger.read_object(base / "judge.json")
            result = ledger.read_json(base / "out" / "result.json")
            error = ledger.read_object(base / "out" / "error.json")
            seconds = 0.0  # The judge's time: the sum over its attempts, each a Codex call record.
            for attempt in sorted((base / "out").glob("attempt-*")):
                value = ledger.read_object(attempt / "process.json").get("elapsed_seconds")
                if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
                    seconds += value if math.isfinite(value) else 0
            entry = {
                "name": name,
                "dir": str(base),
                "result": result if isinstance(result, dict) else None,
                "error": error.get("error") or None,
                "seconds": seconds,
                "finished": isinstance(result, dict),
                "running": str(base) in busy,
            }
            if not entry["finished"] and not entry["running"]:
                entry["ended"] = self._ended_without("judge_dir", str(base))
            judged.setdefault(str(info.get("solve_dir") or ""), []).append(entry)
        solves = []
        folder = STATE_DIR / "solve"
        for name in sorted(os.listdir(folder), reverse=True)[:60] if folder.is_dir() else []:
            base = folder / name
            result = ledger.read_json(base / "out" / "result.json")
            proof, _, size = ledger.read_text(base / "out" / "proof.md", 1_000_000)
            log, log_size = self._tail(base / "out" / "harness.log", 40_000)
            entry = {
                "name": name,
                "dir": str(base),
                "info": ledger.read_object(base / "solve.json"),
                "result": result if isinstance(result, dict) else None,
                "proof": proof,
                "proof_bytes": size,
                "log": log,
                "log_bytes": log_size,
                "problem": ledger.read_text(base / "problem.md", 200_000)[0],
                "judges": judged.get(str(base), []),
                "running": str(base) in busy,
            }
            if entry["result"] is None and not entry["running"]:
                entry["ended"] = self._ended_without("solve_dir", str(base))
            # Tokens by kind and weighted, per base model: at the workflow file's weights now,
            # else at those its calls carried.
            tokens, by_model = ledger.evaluation_tokens(
                entry["result"], ledger.solver_weights(base / "out"), ledger.current_book()
            )
            entry.update(tokens=tokens, model_tokens=by_model)
            try:
                entry["memory"] = measures.episode_memory(base / "out", series=False)
            except Exception:  # noqa: BLE001 -- damaged samples must not hide the solve.
                entry["memory"] = None
            solves.append(entry)
        return {"solves": solves}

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
        return {"jobs": listed, "external": self.jobs.external_searches(), "now": time.time()}

    def api_job_log(self, query):
        return self.jobs.tail(
            str(one(query, "id", "")), max(0, number(query.get("offset"), "offset", 0))
        )

    def api_prompts(self, query):
        """The prompt files Settings edits: text, which part of a run's identity they belong to, and what
        git knows about them (`changed` since the last commit, and whether a `committed` version exists)."""
        prompts = []
        for item in settings.PROMPT_FILES:
            text, _, size = ledger.read_text(ROOT / item["path"])
            prompts.append(
                dict(
                    item,
                    text=text,
                    size=size,
                    identity_text=settings.IDENTITY[item["identity"]],
                    blocks_resume=settings.BLOCKS_RESUME[item["identity"]],
                    changed=self._git_changed(item["path"]),
                    committed=self._git_committed(item["path"]),
                )
            )
        return {"prompts": prompts}

    @staticmethod
    def _git(*arguments):
        """A read-only git command in the repository: (exit code, output), or None when git cannot run."""
        try:
            completed = subprocess.run(
                ["git", *arguments],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
                cwd=str(ROOT),
            )
        except (OSError, subprocess.SubprocessError):
            return None
        return completed.returncode, completed.stdout

    def _git_changed(self, relative):
        """True/False when git can tell whether the file differs from the last commit; None otherwise (no git,
        no repository, or a file git does not track yet)."""
        answer = self._git("status", "--porcelain", "--", relative)
        if not answer or answer[0] != 0 or answer[1].startswith("??"):
            return None
        return bool(answer[1].strip())

    def _git_committed(self, relative):
        """Whether the last commit holds this file, so that Restore has a version to go back to."""
        answer = self._git("cat-file", "-e", "HEAD:./" + relative)
        return bool(answer) and answer[0] == 0

    # ------------------------------------------------------------------ POST handlers
    def post_config_preview(self, body):
        values, errors = settings.from_form(form_of(body))
        return {"yaml": settings.emit_workflow_yaml(values), "errors": errors}

    def _write_config(self, path, body):
        """(YAML text, field errors) for a save or a check of `path`. Text is taken exactly as typed. A form
        is written out; when it was loaded from a workflow file in another folder (`rebase_from`), its
        relative paths are rewritten first so that the new file resolves to the same places."""
        if "text" in body and body["text"] is not None:
            text, errors = str(body["text"]), {}
        else:
            values, errors = settings.from_form(form_of(body))
            if body.get("rebase_from"):
                source = self.config_path(body["rebase_from"])
                values = settings.rebase_paths(values, source, path)
            text = settings.emit_workflow_yaml(values)
        utf8(text)  # Refused here, before any file is touched, when it cannot be stored.
        return text, errors

    def post_config_validate(self, body):
        """Check unsaved settings with run.py itself: write them beside the target file, ask, delete. This
        follows an explicit click on Validate, so it includes run.py's preflight."""
        path = self.config_path(body.get("path"))
        text, errors = self._write_config(path, body)
        temporary = path.with_name(f".{path.stem}.ui-check-{secrets.token_hex(4)}.yaml")
        try:
            temporary.write_text(text, encoding="utf-8")
            plan = self.bridge_plan(temporary, fresh=True, preflight=True)
        except OSError as error:
            raise ApiError(
                400, f"Could not write a temporary file next to {path.name}: {error}"
            ) from error
        finally:
            try:
                temporary.unlink()
            except OSError:
                pass
        return {"plan": plan, "errors": errors, "yaml": text}

    def post_config_save(self, body):
        path = self.config_path(body.get("path"))
        reason = settings.writable_config(path, self.prefs.get("recent_configs", []))
        if reason:
            raise ApiError(403, reason)
        if path.exists() and not body.get("overwrite") and not body.get("existing"):
            raise ApiError(409, f"{path.name} already exists. Confirm to replace it.")
        text, errors = self._write_config(path, body)
        if errors and not body.get("force"):
            return {"saved": False, "errors": errors}
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_text(text, encoding="utf-8")
        temporary.replace(path)
        self.prefs.remember_config(str(path))
        return {"saved": True, "errors": errors, "context": self.context(path)}

    def post_prompt_save(self, body):
        relative = body.get("path")
        item = next((i for i in settings.PROMPT_FILES if i["path"] == relative), None)
        if not item:
            raise ApiError(403, "Only the prompt files listed in Settings can be edited here.")
        text = str(body.get("text") or "")
        if not text.strip():
            raise ApiError(400, "A prompt file cannot be empty.")
        # Only a strict file (the judge's template) must keep every placeholder; for the others the
        # page warns about a missing one, and the text is saved as typed.
        missing = settings.missing_placeholders(item, text)
        if missing and item.get("strict"):
            names = ", ".join(item["placeholders"])
            raise ApiError(
                400,
                f"{item['filled_by']} fills in the placeholders {names} of this file, so each must "
                f"stay in it. Missing: {', '.join(missing)}.",
            )
        data = utf8(text)  # Bytes, so that the text is stored exactly as typed on every platform.
        path = ROOT / relative
        temporary = path.with_name(f".{path.name}.tmp")
        temporary.write_bytes(data)
        temporary.replace(path)
        return self.api_prompts({})

    def post_prompt_restore(self, body):
        relative = body.get("path")
        if not any(item["path"] == relative for item in settings.PROMPT_FILES):
            raise ApiError(403, "Unknown prompt file.")
        if not self._git_committed(relative):
            raise ApiError(
                400,
                f"git has no committed version of {relative} to restore: the last commit does not "
                "hold this file, or this folder is not a git repository.",
            )
        completed = subprocess.run(
            ["git", "checkout", "HEAD", "--", relative],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            cwd=str(ROOT),
        )
        if completed.returncode:
            raise ApiError(
                400, "git could not restore the file: " + completed.stderr.strip()[-300:]
            )
        return self.api_prompts({})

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
            raise ApiError(
                400, f"That file did not behave like a Python interpreter: {result['error']}"
            )
        self.prefs.set("runner", python)
        with self.lock:
            self.plans.clear()
        return self.api_doctor({})

    def _require_runner(self):
        python = self.runner()
        if not python:
            raise ApiError(
                400,
                "No Python 3.11+ interpreter is available for run.py. Open System to choose or create one.",
            )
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

    def _stand_in_env(self, context, *roles):
        """MH_DEMO_SPEED paces the offline stand-in programs, so it is passed whenever one of the roles a job
        uses is a stand-in, also in a workflow that mixes stand-ins with real CLIs."""
        stand_ins = context.get("stand_ins") or {}
        if any(stand_ins.get(role) for role in roles):
            return {"MH_DEMO_SPEED": str(self.prefs.get("demo_speed", 1))}
        return None

    @staticmethod
    def _memory_key(memory):
        """The key under which the job manager lets only one search write to a memory folder. It names the
        folder by what it is on disk (jobs.folder_key), not by how a workflow file spells it: another letter
        case, a link or a path through `..` is the same folder and gets the same key."""
        return "memory:" + jobs.folder_key(memory) if memory else None

    @staticmethod
    def _added_key(run_dir):
        """The key under which the job manager lets only one add-problems job work on a run folder.
        It has a label of its own, so it never collides with the memory key of a search: they are
        meant to run side by side."""
        return "added:" + jobs.folder_key(run_dir)

    def _start_added(self, python, context, meta):
        """`run.py add-problems`: evaluate round 1's harness on the problems added to the problem
        folder since the run started, in a process of its own, while the run's search goes on, is
        paused or stopped. run.py checks the rest (round 1, round 2, batch_size, what changed) and
        says why not."""
        run_dir = context["paths"]["run_dir"]
        if not run_dir or not os.path.isfile(os.path.join(run_dir, "run.json")):
            raise ApiError(
                409,
                "No run to add problems to: this run folder holds no run.json. Start a search "
                "instead.",
            )
        jobs.process_table(fresh=True)  # One started a moment ago must be seen.
        if self.adding(context) or self.outside_added(context):
            raise ApiError(
                409,
                "The evaluation of the added problems is already running on this run (add-problems "
                "is already running). Wait for it to end or stop it; it saves what it finished.",
            )
        argv = [python, "-B", "run.py", "add-problems", "--config", context["path"]]
        return self._start(
            "add_problems",
            argv,
            title="Evaluate added problems " + os.path.basename(run_dir.rstrip("/\\")),
            cwd=ROOT,
            meta=meta,
            env=self._stand_in_env(context, "target", "target2", "judge"),
            key=self._added_key(run_dir),
        )

    def _start_research(self, python, context, body, meta):
        """`run.py research`: the papers folder's contents go to the Trash, then one session of the
        researcher (the proposer's model) collects papers and writes index.md, for the task and the
        number to keep that were typed in the dialog (left out, run.py takes the task from
        prompts/research_task.md and keeps 10). A search running meanwhile is no reason to refuse:
        the dialog warns that its proposer reads the papers folder."""
        argv = [python, "-B", "run.py", "research", "--config", context["path"]]
        task = body.get("task")
        if task is not None:
            if not isinstance(task, str) or not task.strip():
                raise ApiError(400, "'task' must be the text of the task, and not empty.")
            # One argument, so that a task that starts with "-" cannot be taken for an option.
            argv.append("--task=" + task)
        keep = number(body.get("keep_top"), "keep_top", None)
        if keep is not None:
            if keep < 1:
                raise ApiError(400, "'keep_top' must be a whole number, 1 or more.")
            argv += ["--keep-top", str(keep)]
        paths = context["paths"]
        papers = paths["papers_dir"]
        return self._start(
            "research",
            argv,
            title="Research " + (os.path.basename(papers.rstrip("/\\")) or "papers"),
            cwd=ROOT,
            meta=dict(meta, papers_dir=papers, records_dir=self.research_folder(paths)),
            env=self._stand_in_env(context, "proposer"),
            # One research per papers folder at a time: two would move each other's papers to the
            # Trash. A search has another key, so the two may run side by side.
            key="papers:" + jobs.folder_key(papers) if papers else None,
        )

    def post_job_start(self, body):
        kind = body.get("kind")
        if kind == "setup":
            return self._start_setup()
        if kind == "demo":
            return self._start_demo(body)
        python = self._require_runner()
        if kind in ("tests", "ui-tests"):
            argv = [python, "-B", "-m", "unittest", "discover", "-s", "tests", "-v"]
            if kind == "tests":
                return self._start(kind, argv, title="Offline tests (runner)", cwd=ROOT)
            # The UI's tests start servers and jobs of their own: never with this UI's state folder.
            state = STATE_DIR / "ui-tests"
            return self._start(
                kind, argv, title="Offline tests (UI)", cwd=UI_DIR, env={"MH_UI_STATE": str(state)}
            )
        context = self.context(body.get("config"))
        if context["error"]:
            raise ApiError(400, context["error"])
        paths = context["paths"]
        meta = {
            "config": context["path"],
            "run_dir": paths["run_dir"],
            "memory_dir": paths["memory_dir"],
        }
        if kind == "check":
            argv = [python, "-B", "run.py", "check", "--config", context["path"]]
            return self._start(kind, argv, title=f"Check {context['label']}", cwd=ROOT, meta=meta)
        if kind == "add_problems":
            return self._start_added(python, context, meta)
        if kind == "research":
            return self._start_research(python, context, body, meta)
        if kind in ("search", "resume"):
            argv = [python, "-B", "run.py", "search", "--config", context["path"]]
            if kind == "resume":
                argv.append("--resume")
            stop_after = body.get("stop_after")
            if not isinstance(stop_after, (type(None), str, int, float)):
                raise ApiError(400, "'stop_after' must be a whole number of rounds, 1 or more.")
            accept = body.get("accept_runner_changes")
            if accept is not None and not isinstance(accept, bool):
                raise ApiError(400, "'accept_runner_changes' must be true or false.")
            accept_new = body.get("accept_new_problems")
            if accept_new is not None and not isinstance(accept_new, bool):
                raise ApiError(400, "'accept_new_problems' must be true or false.")
            if stop_after not in (None, ""):
                # Pause once round N has completed (run.py search --stop-after N). On a resume, N at or above
                # search.iterations cancels a pause asked for earlier.
                stop_after = number(stop_after, "stop_after", None)
                if stop_after is None or stop_after < 1:
                    raise ApiError(400, "'stop_after' must be a whole number of rounds, 1 or more.")
                argv += ["--stop-after", str(stop_after)]
            if accept:
                if kind != "resume":
                    raise ApiError(
                        400, "Runner changes can only be accepted when a run is continued."
                    )
                argv.append("--accept-runner-changes")
            if accept_new:
                if kind != "resume":
                    raise ApiError(
                        400, "New problems can only be accepted when a run is continued."
                    )
                argv.append("--accept-new-problems")
            saved = bool(paths["run_dir"]) and os.path.isfile(
                os.path.join(paths["run_dir"], "run.json")
            )
            if kind == "resume" and paths["run_dir"] and not saved:
                raise ApiError(
                    409,
                    "Nothing to resume: this run folder holds no run.json. Start a search instead.",
                )
            if kind == "search" and saved:
                raise ApiError(
                    409,
                    "This run folder already holds a run: continue it, or set a new run folder in Settings.",
                )
            title = ("Continue " if kind == "resume" else "Search ") + os.path.basename(
                paths["run_dir"] or "run"
            )
            jobs.process_table(fresh=True)  # A search started a moment ago must be seen.
            if self.outside(context):
                raise ApiError(
                    409,
                    "A 'run.py search' started outside the UI is still running on this run. Stop it first.",
                )
            if self.adding(context) or self.outside_added(context):
                # run.py refuses it too: add-problems and a search would share the round's folders.
                raise ApiError(
                    409,
                    "The evaluation of the added problems (run.py add-problems) is still running "
                    "on this run: a search cannot start until it ends. It saves what it finished; "
                    "stop it on the Overview or wait.",
                )
            return self._start(
                kind,
                argv,
                title=title,
                cwd=ROOT,
                meta=meta,
                env=self._stand_in_env(context, "proposer", "target", "judge"),
                key=self._memory_key(self.memory_for(context)),
            )
        if kind == "solve":
            return self._start_solve(python, context, body, meta)
        if kind == "judge":
            return self._start_judge(python, context, body, meta)
        raise ApiError(400, f"Unknown job kind: {kind}")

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
        parent = ROOT / "runs" / "ui-demo"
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
    def _write_demo(base, python, *, rounds=4, problems=3, workers=3, sandbox=None):
        """Write the offline demo into the folder `base` and return its workflow file.

        Next to workflow.yaml: its own problem set (jobs/, the first `problems` of ui/demo/jobs in
        DEMO_PROBLEMS order), one reference answer, and the folders for memory and papers. Every
        model is a stand-in from ui/demo: fake_claude.py for the proposer (a Claude Code proposer
        with ultracode) and for the second base model, fake_codex.py for the first base model (a
        goal session of the seed talks to its app-server stand-in, fake_appserver.py) and the
        judge. Round 1 runs the real seed harness (seeds/goal). The OS sandbox is on when the codex
        CLI is on PATH (sandbox=None): `codex sandbox` itself calls no model."""
        base = Path(base)
        demo = UI_DIR / "demo"
        (base / "jobs").mkdir(parents=True, exist_ok=True)
        for name in ("answers", "memory", "papers"):
            (base / name).mkdir(exist_ok=True)
        chosen = DEMO_PROBLEMS[: max(1, min(problems, len(DEMO_PROBLEMS)))]
        for identifier in chosen:
            shutil.copyfile(demo / "jobs" / f"{identifier}.md", base / "jobs" / f"{identifier}.md")
            answer = demo / "answers" / f"{identifier}.md"
            if answer.is_file():
                shutil.copyfile(answer, base / "answers" / answer.name)
        if sandbox is None:
            sandbox = os.name != "nt" and bool(shutil.which("codex"))
        codex = json.dumps([python, "-B", str(demo / "fake_codex.py")])
        claude = json.dumps([python, "-B", str(demo / "fake_claude.py")])
        text = f"""# OFFLINE DEMO, written by the web UI. Every model is a local stand-in program from ui/demo:
# nothing is sent to a provider and nothing is billed; the proofs and verdicts are canned text.
# Round 1 runs the real seed harness; later rounds evaluate what the stand-in proposer writes.
workflow: [sample, propose, evaluate, select]

benchmark:
  path: jobs                 # this demo's own problem set: one file per problem
  batch_size: 0              # every problem, every round

search:
  iterations: {int(rounds)}
  run_dir: run
  evaluation_workers: {int(workers)}
  seed_harness: {json.dumps(str(ROOT / "seeds" / "goal"))}
  sandbox: {"true " if sandbox else "false"}             # on when codex is on PATH; `codex sandbox` calls no model

storage:
  memory_dir: memory
  answers_dir: answers

proposer:
  backend: claude            # the Claude Code stand-in, with ultracode: the path the shipped workflow takes
  command: {claude}
  model: claude-opus-5-5
  effort: max
  ultracode: true
  timeout_seconds: 600
  papers_dir: papers
  web_search: live
  network: true

target:
  backend: codex
  command: {codex}
  model: gpt-6.1-sol
  effort: max
  timeout_seconds: 600

target2:
  backend: claude
  command: {claude}
  model: claude-opus-5-5
  effort: max
  timeout_seconds: 600

limits:
  max_calls: 20
  problem_timeout_seconds: 900
  max_parallel_calls: 2

judge:
  command: {codex}
  model: gpt-6.1-sol
  effort: max
  timeout_seconds: 600
"""
        config = base / "workflow.yaml"
        config.write_text(text, encoding="utf-8")
        return config

    def _start_demo(self, body):
        python = self._require_runner()
        rounds = max(1, min(number(body.get("rounds"), "rounds", 4) or 4, 12))
        # The dialog's "problems per round": every round evaluates the demo's whole problem set.
        count = max(1, min(number(body.get("batch"), "batch", 3) or 3, len(DEMO_PROBLEMS)))
        workers = max(1, min(number(body.get("workers"), "workers", 3) or 3, 8))
        speed = max(0.0, min(number(body.get("speed"), "speed", 1.0, integer=False), 20.0))
        base = self._demo_folder()
        config = self._write_demo(base, python, rounds=rounds, problems=count, workers=workers)
        self.prefs.set("demo_speed", speed)
        self.prefs.remember_config(str(config))
        context = self.context(config)
        job = self._start(
            "demo",
            [python, "-B", "run.py", "search", "--config", str(config)],
            title="Offline demo search",
            cwd=ROOT,
            env={"MH_DEMO_SPEED": str(speed)},
            meta={
                "config": str(config),
                "run_dir": context["paths"]["run_dir"],
                "memory_dir": context["paths"]["memory_dir"],
            },
            key=self._memory_key(context["paths"]["memory_dir"]),
        )
        return dict(job, config=str(config))

    def _seed_harness(self, context):
        """The workflow's search.seed_harness as run.py resolves it ('' when none is set)."""
        known = context["paths"].get("seed_harness")
        if known is not None:
            return known or ""
        form = context.get("form") if isinstance(context.get("form"), dict) else {}
        search = form.get("search") if isinstance(form.get("search"), dict) else {}
        value = search.get("seed_harness")
        if not isinstance(value, str) or not value.strip():
            return ""
        return os.path.realpath(os.path.join(os.path.dirname(context["path"]), value))

    def _harness_source(self, context, harness):
        """The folder of the harness a solve runs: the run's best/, a harness in memory, the workflow's seed
        harness, or any harness.py on disk."""
        harness = harness if isinstance(harness, dict) else {}
        kind = harness.get("kind")
        if kind == "best":
            source = os.path.join(context["paths"]["run_dir"], "best")
        elif kind == "memory":
            name = str(harness.get("name") or "")
            if not scan.HARNESS.fullmatch(name):
                raise ApiError(400, "Choose a harness.")
            source = os.path.join(self.memory_for(context), name, "src")
        elif kind == "seed":
            source = self._seed_harness(context)
            if not source:
                raise ApiError(400, "This workflow sets no seed harness (search.seed_harness).")
        else:
            source = os.path.abspath(os.path.expanduser(clean(harness.get("path"))))
        if os.path.isfile(source):
            source = os.path.dirname(source)
        if not os.path.isfile(os.path.join(source, "harness.py")):
            raise ApiError(400, f"No harness.py in {source}")
        return source

    @staticmethod
    def _copy_harness(source, target):
        """Copy what a harness bundle may hold, as run.py takes a seed: harness.py and every .md or .txt file,
        without hidden files, __pycache__ or links. A folder far larger than a harness is refused."""
        files, total = [], 0
        for folder, folders, names in os.walk(source):
            folders[:] = sorted(n for n in folders if not n.startswith(".") and n != "__pycache__")
            for name in names:
                path = os.path.join(folder, name)
                relative = os.path.relpath(path, source)
                if name.startswith(".") or not (
                    relative == "harness.py" or name.lower().endswith((".md", ".txt"))
                ):
                    continue
                if os.path.islink(path):
                    raise ApiError(400, f"Links are not supported in a harness folder: {path}")
                files.append(relative)
                total += os.path.getsize(path)
            if len(files) > 2000 or total > 50_000_000:
                raise ApiError(
                    400,
                    f"{source} holds far more than a harness (over 2000 prompt files or 50 MB). Choose the "
                    "folder that holds only harness.py and its prompt files.",
                )
        for relative in files:
            destination = os.path.join(str(target), relative)
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            shutil.copyfile(os.path.join(source, relative), destination)
        return sorted(files)

    def _problem_text(self, context, problem):
        """(statement, label) of the problem a solve is for: one of the problem set, or a typed statement."""
        problem = problem if isinstance(problem, dict) else {}
        if problem.get("kind") == "benchmark":
            wanted = str(problem.get("id"))
            for row in self.problem_set(context)["problems"]:
                if row["id"] == wanted and row["statement"].strip() and not row.get("truncated"):
                    return row["statement"], row["id"]
            raise ApiError(400, f"The problem set has no usable problem with the id {wanted}.")
        text = str(problem.get("text") or "")
        if not text.strip():
            raise ApiError(400, "Enter a problem statement.")
        return text, "typed statement"

    def _start_solve(self, python, context, body, meta):
        """`run.py solve`: one harness on one problem with the workflow's base models, limits and sandbox. The
        harness runs from a private copy, because run.py refuses an output folder inside the harness's own."""
        source = self._harness_source(context, body.get("harness"))
        statement, label = self._problem_text(context, body.get("problem"))
        base = STATE_DIR / "solve" / (settings.stamp() + "-" + secrets.token_hex(2))
        files = self._copy_harness(source, base / "src")
        with open(base / "problem.md", "w", encoding="utf-8", newline="") as stream:
            stream.write(statement)
        (base / "solve.json").write_text(
            json.dumps(
                {
                    "harness": body.get("harness"),
                    "source": source,
                    "files": files,
                    "problem": label,
                    "config": context["path"],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        argv = [
            python,
            "-B",
            "run.py",
            "solve",
            "--config",
            context["path"],
            "--harness",
            str(base / "src" / "harness.py"),
            "--problem",
            str(base / "problem.md"),
            "--output",
            str(base / "out"),
        ]
        job = self._start(
            "solve",
            argv,
            title=f"Solve {label}",
            cwd=ROOT,
            env=self._stand_in_env(context, "target", "target2"),
            meta=dict(meta, solve_dir=str(base)),
        )
        return dict(job, solve_dir=str(base))

    def _start_judge(self, python, context, body, meta):
        """`run.py judge` on the proof of one solve, with the workflow's judge settings: one critic call, a
        second only when the first answer is unusable (paid unless the judge is a stand-in)."""
        solve_dir = self.allowed(body.get("solve_dir") or "")
        if not same_place(os.path.dirname(solve_dir), STATE_DIR / "solve"):
            raise ApiError(400, "Only the proof of a solve from this page can be judged here.")
        proof = os.path.join(solve_dir, "out", "proof.md")
        problem = os.path.join(solve_dir, "problem.md")
        if not (os.path.isfile(proof) and os.path.isfile(problem)):
            raise ApiError(400, "That solve has no proof to judge.")
        base = STATE_DIR / "judge" / (settings.stamp() + "-" + secrets.token_hex(2))
        base.mkdir(parents=True)
        argv = [
            python,
            "-B",
            "run.py",
            "judge",
            "--config",
            context["path"],
            "--problem",
            problem,
            "--proof",
            proof,
            "--output",
            str(base / "out"),
        ]
        (base / "judge.json").write_text(
            json.dumps(
                {
                    "solve_dir": solve_dir,
                    "problem": problem,
                    "proof": proof,
                    "config": context["path"],
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        job = self._start(
            "judge",
            argv,
            title="Judge one proof",
            cwd=ROOT,
            env=self._stand_in_env(context, "judge"),
            meta=dict(meta, judge_dir=str(base)),
        )
        return dict(job, judge_dir=str(base))

    def post_job_stop(self, body):
        """Pause a search or an add-problems run (one SIGINT, which it answers by saving everything
        and exiting by itself); stop any other job and what it started."""
        job = self._managed(self.jobs.stop, str(body.get("id") or ""))
        if not job:
            raise ApiError(404, "Unknown job.")
        return job

    def post_job_force_stop(self, body):
        """Kill a search or an add-problems run that was asked to pause and has not finished: the
        user's own decision, taken in a dialog on the page. The UI does not take it by itself."""
        job = self._managed(self.jobs.force_stop, str(body.get("id") or ""))
        if not job:
            raise ApiError(404, "Unknown job.")
        return job

    def post_job_kill_strays(self, body):
        job = self._managed(self.jobs.kill_strays, str(body.get("id") or ""))
        if not job:
            raise ApiError(404, "Unknown job.")
        return job

    def outside_target(self, body):
        """(pid, start time) of the search or add-problems process of a request to pause or force
        stop a process started outside the UI. `config` names the workflow whose page asked: a
        process that is not one on that workflow file is refused and not signalled."""
        pid = number(body.get("pid"), "pid", None)
        if pid is None:
            raise ApiError(400, "'pid' is missing.")
        started = str(body.get("started") or "")
        if body.get("config"):
            path = self.config_path(body["config"])
            entry = next(
                (
                    found
                    for found in self.jobs.external_searches() + self.jobs.external_added()
                    if found.get("pid") == pid and found.get("started") == started
                ),
                None,
            )
            if entry is None:
                raise ApiError(400, "That process is no longer running.")
            adding = bool(jobs.ADDING.search(entry.get("command") or ""))
            lock = scan.ADDED_LOCK_FILE if adding else scan.LOCK_FILE
            if not self.ours(entry, self.context(str(path)), lock):
                what = "an add-problems process" if adding else "a search"
                raise ApiError(
                    409,
                    f"Process {pid} is {what} on another workflow file, not on {path.name} in "
                    f"{path.parent}. It was not stopped.",
                )
        return pid, started

    def post_external_stop(self, body):
        """Pause a search (or an add-problems process) that was started outside the UI: the same
        one SIGINT as for a job of the UI, which it answers by saving everything and exiting."""
        self._managed(self.jobs.stop_external, *self.outside_target(body))
        return {"ok": True}

    def post_external_force_stop(self, body):
        """Kill a search (or an add-problems process) started outside the UI that was asked to
        pause (post_external_stop) and has not finished: the user's own decision, never the UI's."""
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
    "/api/config": App.api_config,
    "/api/plan": App.api_plan,
    "/api/state": App.api_state,
    "/api/ledger": App.api_ledger,
    "/api/usage": App.api_usage,
    "/api/limits": App.api_limits,
    "/api/memory": App.api_memory,
    "/api/call": App.api_call,
    "/api/call/timeline": App.api_call_timeline,
    "/api/call/line": App.api_call_line,
    "/api/harnesses": App.api_harnesses,
    "/api/harness": App.api_harness,
    "/api/diff": App.api_diff,
    "/api/evaluation": App.api_evaluation,
    "/api/problems": App.api_problems,
    "/api/problem": App.api_problem,
    "/api/solves": App.api_solves,
    "/api/file": App.api_file,
    "/api/fs": App.api_fs,
    "/api/doctor": App.api_doctor,
    "/api/jobs": App.api_jobs,
    "/api/job/log": App.api_job_log,
    "/api/prompts": App.api_prompts,
    "/api/research": App.api_research,
}
POST_ROUTES = {
    "/api/config/preview": App.post_config_preview,
    "/api/config/validate": App.post_config_validate,
    "/api/config/save": App.post_config_save,
    "/api/prompt/save": App.post_prompt_save,
    "/api/prompt/restore": App.post_prompt_restore,
    "/api/runner": App.post_runner,
    "/api/job/start": App.post_job_start,
    "/api/job/stop": App.post_job_stop,
    "/api/job/force-stop": App.post_job_force_stop,
    "/api/job/kill-strays": App.post_job_kill_strays,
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
}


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

    def _hosts(self):
        port = self.server.server_port
        return {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _trusted(self):
        """Only this machine's browser, on the address we printed: blocks DNS-rebinding and cross-site calls."""
        if self.headers.get("Host") not in self._hosts():
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin in {"http://" + host for host in self._hosts()}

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
            status, text = 200, dump(route(self.app, argument))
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
