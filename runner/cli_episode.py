"""Standalone harness processes, with a transparent, evaluator-owned Codex CLI transport.

The candidate owns its argv, prompts, JSON-RPC, goals, checkpoints and retries. The transport
only validates the immutable model policy, adds isolation, forwards bytes and observes usage.
It never calls solve(), invents a prompt, or decides when a goal is complete. Outside evaluation
harness.py uses the installed Codex executable with exactly the same CLI/protocol.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath

import runtime
import goal
import cli_environment
from cli_policy import FixedPolicy, DISABLE_ONLY_FEATURES, FILE_SETTINGS, VALUE_FLAGS, _leaves
from cli_observer import Observer
from workflow import cgroup_limits_problem, work_mount_problem

CLI_FINISH_SECONDS = 300  # shutdown: how long stopped CLI calls may take to write their records
METER_SECONDS = 1  # how often a running exec process's rollouts are read for its usage (poll)
# The PATH of the model's commands when the base model has tool_roots or a work_mount: those
# roots' bin/ folders, then these (never run.py's own PATH, which holds ~/.local/bin).
SYSTEM_PATH = '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin'
# models.<base>.work_mount: the model's HOME, a folder in the work folder (made before each launch).
HARNESS_HOME = '.harness-home'
# The episode's harness-only folder, beside the work folder: the problem, the output and whatever
# the harness keeps there (its checkpoint, the files it gives Codex). The harness process reads and
# writes it; no permission profile of the model's commands grants it (base_entries), and the
# records keep it as io/, as they keep work/.
IO_FOLDER = 'io'
# The file in that folder that tells the harness its token cap's grace began (MH_LIMIT_FILE):
# {limit, limit_value, used, grace_seconds, deadline, message} (CliEpisode.reach_cap).
LIMIT_FILE = 'limit.json'
# What cap_grace_message's placeholders become (a benchmark's names): the grace in minutes (as that
# benchmark writes them, f"{seconds / 60:g}") and its deadline (UTC, ISO, to the second).
GRACE_PLACEHOLDERS = ('{cost_limit_grace_minutes}', '{cost_limit_deadline_at}')
# The observer's stop record of a call that the token cap stopped (cap_stop), which a run that goes
# on in its grace accepts as it accepts a recorded pause's (uncertainty).
CAP_STOP = {'kind': 'token_cap', 'detail': 'stopped at the token cap; the grace began'}
# runner.restart_on_model_failure: a model request that failed for the provider's or the
# network's sake, in Codex's words (exec's events carry no codes) or its codes (codexErrorInfo,
# PROVIDER_ERRORS below, in app-server's errors): the model at capacity or the service busy, a rate
# limit, HTTP 429 or 5xx, a dropped or failed stream or connection, a timeout, and every one of
# Codex's own reconnects ("Reconnecting... 1/5"), a compaction request's included. The first one
# stops the run, which the step starts again from scratch (CliEpisode.model_failed). Not the
# account's (a usage limit, a signed-out CLI: account_failure pauses the whole run), and not a
# failure the request itself causes (its context window exceeded, a bad request, a setting the
# provider refuses): that stays the harness's to handle, as a harness could otherwise make its
# runs vanish from the averages by failing on purpose. Paths are left out before it is matched.
MODEL_FAILURE = re.compile(
    r"reconnecting|at capacity|capacity unavailable|overloaded|high demand|rate limit|retry limit|"
    r"too many requests|internal server error|bad gateway|service unavailable|gateway timeout|"
    r"status:? (?:429|5\d\d)\b|stream disconnected|stream closed|server response|"
    r"connection (?:failed|refused|reset|closed|lost)|error sending request|timed? ?out|"
    r"responseStreamDisconnected|responseStreamConnectionFailed|httpConnectionFailed|"
    r"internalServerError|serverOverloaded|responseTooManyFailedAttempts", re.IGNORECASE)
# Of those, a failed model request that the backend refused for its load or the request rate (a
# backend-busy failure): HTTP 429 or "Too Many Requests", the model at capacity, overloaded or in
# high demand (serverOverloaded among Codex's codes), a rate limit, and the 403 Forbidden that
# Codex's WebSocket reconnect met in the same burst. A usage limit is never one: it is the
# account's, and account_failure pauses the whole run before a model failure is looked for. When
# 50 runs started at once on 2026-10-25 (archive/search-20261025-aborted-start-1356 and
# runs/search-20261025), every stopped try said one of two things: "exceeded retry limit, last
# status: 429 Too Many Requests" (136 tries) or "Reconnecting... 2/5 (unexpected status 403
# Forbidden: Unknown error, url: wss://chatgpt.com/backend-api/codex/responses, cf-ray: ...)" (39).
# Such a failure halves how many runs go at once (runner.adaptive_parallel: throttle.py), and its
# restart never counts toward runner.max_model_failure_restarts (steps.run_harness). Matched on the
# words as the failure recorded them, the URL included.
BACKEND_BUSY = re.compile(
    r"\b429\b|too many requests|at capacity|capacity unavailable|overloaded|high demand|"
    r"rate[ _-]?limit|serverOverloaded|"
    r"\b403\b.*(?:wss://|websocket)|(?:wss://|websocket).*\b403\b", re.IGNORECASE)
# models.<base>.work_mount: where the namespace shows the episode's private Codex home, which is
# CODEX_HOME there. Codex lets the model's commands read a folder of it (its helper programs), so
# at its host path the commands would see the folders that lead to it (the run's, the repository's).
CODEX_HOME_MOUNT = '/codex-home'
# The observer's uncertainty that is the evaluator's or Codex's own, never the harness's: its
# records of the requests (the session file missing, unreadable or behind the live total, a
# request without identity or owner). A run whose only uncertainty is these is discarded; any
# other (an interrupted, unfinished or refused turn, a stopped CLI, an unanswered request, no
# paid work, another model or effort, a malformed message) is the harness's failure, so that no
# harness can make its expensive runs vanish (CliEpisode.ending).
# Codex's own names (codexErrorInfo) of a provider or network failure: a failed run counts as
# discarded only when it ended in one of these (CliEpisode.provider_ended), never after a bare
# message, nor after a failure the harness went on from.
PROVIDER_ERRORS = frozenset({'responseStreamDisconnected', 'responseStreamConnectionFailed',
                             'httpConnectionFailed', 'internalServerError', 'serverOverloaded',
                             'responseTooManyFailedAttempts'})
# models.<base>.cgroup_limits with work_mount: between systemd-run and bwrap, CGROUP_SHIM puts the
# folder of the cgroup systemd-run made (its /proc/self/cgroup) in place of CGROUP_PLACEHOLDER,
# which bwrap then shows as the namespace's /sys/fs/cgroup (CliEpisode.limited_command).
CGROUP_PLACEHOLDER = '@mh-cgroup@'
CGROUP_SHIM = ("import os,sys\n"
               "own=[line[3:] for line in open('/proc/self/cgroup').read().splitlines()"
               " if line.startswith('0::/')]\n"
               "if len(own)!=1: sys.exit('cgroup_limits: no cgroup of its own in a cgroup v2 hierarchy')\n"
               "argv=['/sys/fs/cgroup'+own[0].rstrip('/') if word=='" + CGROUP_PLACEHOLDER + "' else word"
               " for word in sys.argv[1:]]\n"
               "os.execv(argv[0],argv)\n")
SCOPE_CHECKS = set()  # what scope_problem found to work: (systemd-run, limits, user bus)
# The marks of a gap in the request records (the live total above them, no session file).
COVERAGE_GAPS = ('live usage exceeds persisted request coverage', 'no request-level rollout coverage')
EVALUATOR_UNCERTAINTY = ('live usage exceeds persisted request coverage',
                         'no request-level rollout coverage', 'rollout could not be read',
                         'malformed rollout record', 'request has no response identity',
                         'conflicting replay of response', 'request ownership cannot be established',
                         'incomplete token-usage snapshot')

# A CLI-compatible byte relay. No model/session orchestration or project imports. Responses
# live outside the writable workspace, so candidates cannot rewrite the transport's output.
SHIM = r'''#!__PYTHON__
import json, os, signal, sys, threading, time, uuid
from pathlib import Path
reqroot = Path(os.environ["MH_CLI_REQUESTS"])
responses = Path(os.environ["MH_CLI_RESPONSES"])
key = uuid.uuid4().hex
request = reqroot / key
request.mkdir()
(request / "stdin").touch()
(request / "request.tmp").write_text(json.dumps({"argv":sys.argv[1:],"cwd":os.getcwd()}))
(request / "request.tmp").replace(request / "request.json")
def feed():
    try:
        with (request / "stdin").open("ab", buffering=0) as out:
            while True:
                chunk = os.read(0, 65536)
                if not chunk: break
                out.write(chunk)
    finally:
        (request / "eof").touch()
threading.Thread(target=feed,daemon=True).start()
def stop(sig, frame):
    (request / "cancel").touch()
    raise SystemExit(128+sig)
for sig in (signal.SIGTERM, signal.SIGINT): signal.signal(sig,stop)
positions = {"stdout":0,"stderr":0}
while True:
    done = responses / key / "result.json"
    complete = done.is_file()
    for name,fd in (("stdout",1),("stderr",2)):
        try:
            with (responses/key/name).open("rb") as stream:
                stream.seek(positions[name]); data = stream.read()
            positions[name] += len(data)
            while data:
                size=os.write(fd,data);data=data[size:]
        except FileNotFoundError: pass
    if complete:
        raise SystemExit(json.loads(done.read_text())["returncode"])
    time.sleep(.02)
'''

# The harness's control channel (ready, done) is a copy of its stdout that no child inherits
# (os.dup); fd 1 itself becomes stderr, so what the harness or any program it starts writes to
# stdout lands in harness.log, never in the channel. Until 2026-10-22 a child that wrote to the
# stdout it inherited broke the protocol and failed the run.
BOOT = r'''import contextlib,json,os,runpy,sys,traceback
settings=json.loads(__SETTINGS__)
os.environ.pop('CODEX_HOME',None)
control=os.fdopen(os.dup(1),"w",encoding="utf-8")
os.dup2(2,1)
print(json.dumps({"type":"ready","pid":os.getpid()}),file=control,flush=True)
try:
    sys.argv=[settings["source"],*settings["argv"]]
    sys.path.insert(0,os.path.dirname(settings["source"]))
    with contextlib.redirect_stdout(sys.stderr):
        try: runpy.run_path(settings["source"],run_name="__main__")
        except SystemExit as e:
            if e.code not in (None,0): raise RuntimeError("harness exited with code "+str(e.code))
    path=settings["output"]
    if os.path.islink(path): raise ValueError("output must be a regular file")
    with open(path,encoding="utf-8") as stream: proof=stream.read()
    if not proof.strip(): raise ValueError("harness produced no answer")
    result={"type":"done","status":"ok","proof":proof}
except BaseException as e:
    traceback.print_exc()
    result={"type":"done","status":"candidate_error","error":type(e).__name__+": "+str(e)}
for stream in (sys.stdout,sys.stderr):
    try: stream.flush()
    except BaseException: pass
print(json.dumps(result),file=control,flush=True)
os._exit(0)
'''


def stamp():
    """Now, UTC, ISO, to the second (a grace's start and deadline, a model failure's time)."""
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def safe_read(path: Path, root: Path, maximum=4_000_000) -> bytes:
    """Never let candidate symlinks trick the trusted controller into reading another file."""
    path, root = Path(os.path.abspath(path)), root.resolve()
    try: parts = path.relative_to(root).parts
    except ValueError: raise ValueError("CLI transport input escapes its workspace") from None
    if not parts or any(part in (".", "..") for part in parts):
        raise ValueError("Invalid transport path")
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in parts[:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            os.close(fd); fd = child
        leaf = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd)
        with os.fdopen(leaf, 'rb') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError("CLI transport inputs must be regular, singly linked files")
            if info.st_size > maximum:
                raise ValueError("CLI transport request is too large")
            data = stream.read(maximum + 1)
            if len(data) > maximum:
                raise ValueError("CLI transport input grew beyond its size limit")
            return data
    finally:
        os.close(fd)


def actual_error_words(message):
    """Only provider/protocol error fields, never generated message text."""
    if not isinstance(message,dict): return []
    if message.get('type') in ('error','turn.failed'):
        return [json.dumps(message.get('error') or message.get('message') or '')]
    params=message.get('params') or {}
    if not isinstance(params,dict): return []
    if message.get('method')=='error':
        return [json.dumps(params.get('error') or params)]
    if message.get('method')=='turn/completed':
        turn=params.get('turn') or {}
        if isinstance(turn,dict) and turn.get('status')=='failed':
            return [json.dumps(turn.get('error') or '')]
    if 'id' in message and 'method' not in message and 'error' in message:
        return [json.dumps(message['error'])]
    return []


def account_failure(words):
    for text in words:
        found=runtime.limit_words(text)
        if found: return found
        if 'usageLimitExceeded' in text: return 'Codex usage limit: '+text[:300]  # the camel-case code
        if runtime.SIGNED_OUT.search(text): return 'Codex is signed out: '+text[:300]
    return None


def error_words(directory, code):
    words=[]
    try:
        lines=(directory/'raw-events.jsonl').read_text(errors='replace').splitlines()
    except OSError:
        lines=[]
    for line in lines:
        try: message=json.loads(line)
        except ValueError: continue
        words.extend(actual_error_words(message))
    if code!=0: words.extend(runtime.PATH_WORD.sub(' ',x) for x in runtime.error_lines(directory))
    return words


def connection_failure(directory, code):
    return bool(runtime.UNAVAILABLE.search('\n'.join(error_words(directory,code))))


def model_failure_words(words):
    """The first of Codex's error words that tells of a failed model request (MODEL_FAILURE, its
    paths left out), cut to 300 characters; None when none does, or when they are the account's."""
    if account_failure(words):
        return None
    for text in words:
        if MODEL_FAILURE.search(runtime.PATH_WORD.sub(' ', text)):
            return text[:300]
    return None


def backend_busy(text):
    """Whether the words of a failed model request (model_failure_words) say that the backend
    refused it for its load or the request rate (BACKEND_BUSY)."""
    return isinstance(text, str) and BACKEND_BUSY.search(text) is not None


def scope_properties(limits):
    """models.<base>.cgroup_limits as the properties of a systemd scope, and the limits its cgroup
    then shows ({file: text}): CPUQuota (cpu.max), MemoryMax with as much swap again (a container's
    default: docker run --memory without --memory-swap), TasksMax (pids.max); OOMPolicy=continue:
    the kernel's OOM killer stops one process of the scope (the largest), as in a container, never
    the whole scope (systemd's default policy would stop Codex with it)."""
    properties, shown = ['OOMPolicy=continue'], {}
    if 'cpus' in limits:
        percent = max(round(limits['cpus'] * 100), 1)
        properties.append(f'CPUQuota={percent}%')
        shown['cpu.max'] = f'{percent * 1000} 100000'
    if 'memory_gib' in limits:
        memory = round(limits['memory_gib'] * 2**30)
        properties += [f'MemoryMax={memory}', f'MemorySwapMax={memory}']
        shown['memory.max'] = str(memory)
    if 'pids' in limits:
        properties.append(f'TasksMax={limits["pids"]}')
        shown['pids.max'] = str(limits['pids'])
    return properties, shown


def scope_command(systemd_run, limits):
    """The words that start a program in a transient systemd scope of its own with these limits:
    `systemd-run --user --scope` keeps the process (its pid, group and session), so stop_process
    and the sweep find it as before; --collect: a failed scope is not kept."""
    words = [systemd_run, '--user', '--scope', '--quiet', '--collect']
    for item in scope_properties(limits)[0]:
        words += ['-p', item]
    return [*words, '--']


def scope_problem(systemd_run, limits, environment):
    """Why a cgroup_limits scope cannot be made here, in words, or None: a program that
    scope_command starts reads the limits of its own cgroup (a user manager without the cpu,
    memory or pids controller leaves a limit out). Once it worked, not tried again."""
    key = (systemd_run, json.dumps(limits, sort_keys=True), environment.get('XDG_RUNTIME_DIR'),
           environment.get('DBUS_SESSION_BUS_ADDRESS'))
    if key in SCOPE_CHECKS:
        return None
    python = os.path.realpath(getattr(sys, '_base_executable', None) or sys.executable)
    probe = ("import json\n"
             "own=[line[3:] for line in open('/proc/self/cgroup').read().splitlines()"
             " if line.startswith('0::/')][0]\n"
             "here='/sys/fs/cgroup'+own.rstrip('/')\n"
             "print(json.dumps({name:open(here+'/'+name).read().strip()"
             " for name in ('cpu.max','memory.max','pids.max')}))\n")
    expected = scope_properties(limits)[1]
    try:
        done = subprocess.run([*scope_command(systemd_run, limits), python, '-I', '-S', '-c', probe],
                              env=environment, capture_output=True, text=True, timeout=60)
        if done.returncode != 0:
            problem = (f'systemd-run --user --scope failed ({done.stderr.strip()[-300:] or done.returncode}); '
                       'it needs a systemd user manager (and XDG_RUNTIME_DIR)')
        else:
            found = json.loads(done.stdout.strip().splitlines()[-1])
            wrong = {name: found.get(name) for name, value in expected.items() if found.get(name) != value}
            problem = (None if not wrong else f'the scope did not get them ({wrong}): the user '
                       'manager needs the cpu, memory and pids controllers delegated')
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as error:
        problem = f'systemd-run --user --scope could not be tried ({type(error).__name__}: {error})'
    if problem is None:
        SCOPE_CHECKS.add(key)
    return problem


def split_at_subcommand(tokens):
    """A validated argv (cli_policy.FixedPolicy.validate_argv) before its -- as: its tokens up to
    its last subcommand (exec, exec resume|fork or app-server) without their -c flags; those -c
    flags; the tokens after it."""
    positional,i=[],0
    while i<len(tokens):
        if tokens[i]=='-' or not tokens[i].startswith('-'): positional.append(i)
        elif tokens[i] in VALUE_FLAGS: i+=1  # its value is the next token
        i+=1
    end=positional[0]+1 if positional else len(tokens)
    if positional[1:] and tokens[positional[0]]=='exec' and tokens[positional[1]] in ('resume','fork'):
        end=positional[1]+1
    head,moved,i=[],[],0
    while i<end:
        size=2 if tokens[i] in VALUE_FLAGS else 1
        flag=tokens[i] in ('-c','--config') or tokens[i].startswith(('-c','--config='))
        (moved if flag else head).extend(tokens[i:i+size])
        i+=size
    return head,moved,tokens[end:]


class RootSession:
    """One candidate-controlled root per CLI process. Its native sub-agent threads stream
    through the same process: their notifications, server requests and the candidate's
    answers to those pass; only the candidate's own requests must address the root."""
    def __init__(self):
        self.claimed=False
        self.thread=None

    def request(self,message):
        method=message.get('method')
        params=message.get('params') or {}
        if method in ('thread/start','thread/resume','thread/fork'):
            if self.claimed:
                raise ValueError('Only one root thread may be opened per CLI process')
            self.claimed=True
            # A fork's source is not the newly created thread.
            if method=='thread/resume': self.thread=params.get('threadId')
        elif method and method not in ('initialize','initialized','thread/loaded/list'):
            if not self.thread or params.get('threadId')!=self.thread:
                raise ValueError('RPC work must address this CLI process root thread')

    def reply(self,sent,message):
        if sent.get('method') in ('thread/start','thread/resume','thread/fork') and 'result' in message:
            result=message.get('result') or {}
            thread=(result.get('thread') or {}).get('id')
            if not isinstance(thread,str) or not runtime.PLAIN_THREAD.fullmatch(thread):
                raise ValueError('Server did not identify the opened root thread')
            if self.thread and thread!=self.thread:
                raise ValueError('Server resumed a different root thread')
            self.thread=thread



def is_cli_harness(source):
    """Explicit process marker; old frozen solve(problem,llm) artifacts remain replayable."""
    import ast
    try:
        tree = ast.parse(Path(source).read_text(encoding='utf-8'))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'HARNESS_API' for t in node.targets):
                return isinstance(node.value, ast.Constant) and node.value.value == 'codex-cli-v1'
    except (OSError, ValueError, SyntaxError):
        pass
    return False


class CliEpisode(runtime.Episode):
    # models.<base>.cgroup_limits and the systemd-run that applies them (__init__), and the
    # harness-only folder (write_problem); None for an episode made without __init__
    # (seeds/baseline/request_probe.py builds one for command()).
    cgroup_limits = systemd_run = io = None

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if kwargs.get('sandbox', True) and not self.sandbox:
            raise ValueError('Standalone CLI evaluation requires an available OS sandbox')
        if len(self.models) != 1 or next(iter(self.models.values())).get('backend') != 'codex':
            raise ValueError('A standalone Codex harness requires exactly one fixed Codex base model')
        self.model = next(iter(self.models.values()))
        # The step's `network`: the harness process (mh_harness) and the model's commands (the
        # base profile) reach the network; off, both have none.
        self.network = kwargs.get('network') is True
        # The step's `tell_limits`: the harness process gets its limits (told_limits).
        self.tell_limits = kwargs.get('tell_limits') is True
        # The token cap's grace (limits.cap_grace_seconds and the step's cap_grace_message;
        # reach_cap): 0, none. `grace` is its record once the cap was reached ({limit,
        # limit_value, tokens_at_cap, reached_at, seconds, deadline, spent_seconds}); grace_until
        # its end (monotonic) and grace_clock its start, in this launch; grace_spent what earlier
        # launches used of it; the calls numbered up to grace_calls ran at the cap (stopped).
        try: self.cap_grace_seconds = max(float(self.limits.get('cap_grace_seconds') or 0), 0.0)
        except (TypeError, ValueError): self.cap_grace_seconds = 0.0
        self.cap_grace_message = str(kwargs.get('cap_grace_message') or '')
        self.grace = self.grace_until = self.grace_clock = None
        self.grace_spent = 0.0
        self.grace_calls = 0
        # runner.restart_on_model_failure: the first failed model request stops the run
        # (model_failed), which then ends "model_failure"; its record ({call, at, error}).
        self.restart_on_model_failure = kwargs.get('restart_on_model_failure') is True
        self.model_failure = None
        self.cli_stopping = set()  # calls the evaluator stops: their errors are not the model's
        self.cli_environment=cli_environment.resolve(self.model)
        # models.<base>.work_mount (/work): every Codex CLI process runs in a mount namespace where
        # the work folder is that path and the temp folder is /tmp (mounted_command).
        self.work_mount = self.model.get('work_mount') or None
        self.bwrap = None
        if self.work_mount is not None:
            problem = work_mount_problem(self.work_mount)
            if problem is None and runtime.CLI_TRANSPORT_SANDBOX:
                problem = 'runner.cli_transport_sandbox cannot be used with it'
            self.bwrap = shutil.which('bwrap') if sys.platform == 'linux' else None
            if problem is None and self.bwrap is None:
                problem = 'it needs Linux and bubblewrap (bwrap on PATH)'
            # The CLI keeps the host's paths in the namespace, but for /tmp and the mount itself.
            hidden = (os.path.realpath('/tmp'), self.work_mount)
            for path in (self.directory, self.sandbox_root, self.cli_environment.command[0]):
                real = os.path.realpath(path)
                if problem is None and any(real == top or real.startswith(top + os.sep) for top in hidden):
                    problem = f'{path} is under /tmp or {self.work_mount}, which its Codex cannot see'
            if problem is not None:
                raise ValueError(f'models.{self.model.get("name") or "<base>"}.work_mount '
                                 f'{self.work_mount!r}: {problem}')
        # models.<base>.cgroup_limits: every Codex CLI process, with the model's commands, in a
        # systemd scope with these limits, which its /sys/fs/cgroup shows under work_mount
        # (limited_command). Until 2026-10-21 none: the model saw the machine's 24 CPUs and 503
        # GiB, where a benchmark's container had 4 CPUs, 12 GiB and 768 processes (and its model
        # read them in /sys/fs/cgroup).
        self.cgroup_limits = self.model.get('cgroup_limits')
        self.systemd_run = None
        if self.cgroup_limits is not None:
            problem = cgroup_limits_problem(self.cgroup_limits)
            self.systemd_run = shutil.which('systemd-run') if sys.platform == 'linux' else None
            if problem is None and self.systemd_run is None:
                problem = 'it needs Linux and systemd-run (a systemd user manager)'
            if problem is None:
                problem = scope_problem(self.systemd_run, self.cgroup_limits,
                                        dict(self.cli_environment.environment))
            if problem is not None:
                raise ValueError(f'models.{self.model.get("name") or "<base>"}.cgroup_limits: {problem}')
        self.model['model_provider']=self.cli_environment.provider
        # `codex sandbox` of the harness: the base model's own native Codex (models.*.command), so
        # a `codex` that PATH names (a shell wrapper the resolver refuses) never matters.
        self.sandbox_command=(cli_environment.sandbox_command(self.cli_environment)
                              if self.sandbox else None)
        self.policy = FixedPolicy(self.model, self.parallel or 1)
        self.cli_lock = threading.RLock()
        self.cli_threads = []
        self.cli_processes = {}
        self.cli_observers = {}
        self.cli_seen = set()
        self.cli_errors = []
        # The evaluator's own failures (its telemetry), not the candidate's: the run is discarded.
        self.cli_failures = []
        self.cli_waiting = False
        self.cli_wait_number = None
        self.cli_retry_at = 0.0
        self.observed_calls = 0
        self.recorded_pause = None  # this run's pause, once state.json records it (save_state)
        self.response_root = self.request_root = self.home = None

    def prepare(self):
        super().prepare()
        # The shim's requests (argv, its host cwd, stdin) are kept beside the work folder, never
        # in it: the model's commands see the work folder (as /work under work_mount), and the host
        # paths in them named the repository (review of 2026-10-21). An episode of an earlier
        # build kept them in <work>/.mh-cli-requests: removed when it resumes.
        self.request_root = self.episode / 'cli-requests'
        # Old transport requests are never replayed; the candidate owns checkpoint recovery.
        for folder in (self.request_root, self.work / '.mh-cli-requests'):
            if folder.is_symlink():
                folder.unlink()
            elif folder.exists():
                shutil.rmtree(folder)
        self.request_root.mkdir()
        self.response_root = self.episode / 'cli-responses'
        self.response_root.mkdir(exist_ok=True)
        self.home = self.episode / 'codex-home'
        self.cli_environment.install_home(self.home,self.work)
        if self.work_mount:  # the work folder as its Codex sees it
            self.cli_environment.ensure_untrusted(self.home,self.work_mount)
        binary = self.episode / 'cli-bin'
        binary.mkdir(exist_ok=True)
        python = os.path.realpath(getattr(sys, '_base_executable', None) or sys.executable)
        (binary / 'codex').write_text(SHIM.replace('__PYTHON__', python), encoding='utf-8')
        (binary / 'codex').chmod(0o755)
        parameters = self.policy.public_parameters()
        runtime.write_json(self.directory / 'fixed-model.json', parameters)
        # The problem and the output are in the harness-only folder (write_problem), which the
        # model's commands cannot reach; the work folder starts with nothing of the evaluator's
        # but the model's HOME (cli_call).
        output = self.io / 'ANSWER.md'
        # A previous finished file is not evidence that this invocation has finished.
        if output.is_file() or output.is_symlink(): output.unlink()
        # The limit file is the evaluator's alone: there only while the cap's grace runs (launch).
        if self.grace is None:
            limit = self.io / LIMIT_FILE
            if limit.is_file() or limit.is_symlink(): limit.unlink()
        # Exactly four arguments: sub-agents and thread counts are the harness's own choice.
        arguments = ['--problem', str(self.io / 'problem.md'), '--output', str(output),
                     '--model', parameters['model'], '--reasoning-effort', parameters['reasoning_effort']]
        settings = {'source': str(self.episode / 'bundle' / self.source.name),
                    'argv': arguments, 'output': str(output)}
        (self.episode / 'boot.py').write_text(BOOT.replace('__SETTINGS__', repr(json.dumps(settings))), encoding='utf-8')

    def write_problem(self):
        """problem.md in the harness-only folder (IO_FOLDER), made now; a resumed episode's is its
        own still (it lies in the episode's folder, as the work folder does)."""
        self.io = self.episode / IO_FOLDER
        if self.io.is_symlink():
            raise ValueError('The harness-only folder must not be a symlink')
        self.io.mkdir(exist_ok=True)
        (self.io / 'problem.md').write_text(self.problem, encoding='utf-8', newline='')
        # Public account metadata for the selected model. The harness chooses its prompt/tools,
        # while its baseline can follow the account's context and reasoning capabilities without
        # copying model-specific constants into a candidate. Keep this episode's snapshot on resume.
        self.model_catalog = self.io / 'model-catalog.json'
        if not self.model_catalog.exists():
            metadata = self.cli_environment.model_metadata(self.model)
            runtime.write_json(self.model_catalog, {'models': [metadata] if metadata else []})

    def launch(self):
        # Keep Episode's resource tracking and controller protocol; only its boot/environment
        # and harness sandbox grants differ. No callback is injected into the candidate.
        # Do not monkeypatch globals: this launch is independent of simultaneous episodes.
        boot = self.episode / 'boot.py'
        source = self.episode / 'bundle' / self.source.name
        python = os.path.realpath(getattr(sys, '_base_executable', None) or sys.executable)
        command = [python, '-I', '-B', '-X', 'utf8', str(boot)]
        # models.<base>.tool_roots: the harness may run the model's toolchain itself (it reads
        # those folders, and their bin/ follow cli-bin on its PATH).
        tools = self.tool_roots()
        if self.sandbox:
            executable = self.sandbox_command[0]
            access = runtime.Access(read=(source.parent, boot, self.episode/'cli-bin', self.response_root, *tools),
                                    write=(self.work, self.io, self.request_root), temp=self.temp,
                                    network=self.network)
            profile = runtime.profile_arguments('mh_harness',runtime.profile_entries(access,executable=executable),
                                                self.network)
            command = [*self.sandbox_command,'sandbox','-P','mh_harness','-C',str(self.work),*profile,'--',*command]
        self.harness_tag = runtime.new_tag()
        runtime.write_json(self.directory/'launch.json',{'command':command,'cwd':str(self.work),
            'episode':str(self.episode),'sandbox':'codex' if self.sandbox else 'none',
            'interface':'codex-cli-v1','fixed_parameters':self.policy.public_parameters(),
            'agent_defaults':self.policy.agent_settings(),
            'students':[self.recorded_model()],'tag':self.harness_tag,
            'limits':{'problem_timeout_seconds':self.timeout,'problem_token_limit':self.token_limit,
                      'max_parallel_calls':self.parallel or 0}})
        self.launched_at = time.monotonic()
        self.save_due = self.launched_at + runtime.STATE_EVERY
        self.first_launch = self.first_launch or time.time()
        if self.grace is not None:
            with self.state_lock: self.begin_grace()  # a resumed run goes on in its cap's grace
        environment = runtime.child_environment()
        # The native sandbox launcher itself must not load the user's full config.
        # BOOT removes this path again before executing candidate Python.
        environment['CODEX_HOME']=str(self.home)
        bins = [str(root/'bin') for root in tools if (root/'bin').is_dir()]
        environment.update(PATH=os.pathsep.join([str(self.episode/'cli-bin'),*bins,environment.get('PATH','')]),
            TMPDIR=str(self.temp),MH_CLI_REQUESTS=str(self.request_root),MH_CLI_RESPONSES=str(self.response_root),
            MH_MODEL_CATALOG=str(self.model_catalog),
            **(self.told_limits() if self.tell_limits else {}),
            **({'MH_LIMIT_FILE':str(self.io/LIMIT_FILE)} if self.cap_grace_seconds else {}),
            **runtime.process_tags(episode=self.directory,call=self.harness_tag))
        self.process = subprocess.Popen(command,cwd=self.work,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,start_new_session=os.name!='nt',env=environment)
        try:
            self.tracker = runtime.resources.track(self.directory,self.episode.name,[(self.process.pid,'harness')])
        except Exception as error:
            self.warnings.append(f'Memory not sampled: {error}')
        log = (self.directory/'harness.log').open('ab' if self.resume else 'wb')
        for target,arguments in ((self.read_child,()),(self.write_child,()),(self.copy_log,(log,)),(self.serve_cli,())):
            thread=threading.Thread(target=target,args=arguments,daemon=True)
            thread.start();self.threads.append(thread)

    def told_limits(self):
        """The step's tell_limits: what the harness process gets to budget itself, never the
        problem's id. MH_TOKEN_LIMIT: problem_token_limit, the weighted tokens at which the
        evaluator stops the run (a whole number, rounded down; 0: none); MH_TIME_LIMIT_SECONDS:
        problem_timeout_seconds, active time (0: none); MH_TOKEN_WEIGHTS: what one token of each
        kind counts in them (JSON; reasoning tokens are output). The Codex CLI never gets them
        (cli_call gives it an environment of its own). (MH_LIMIT_FILE, the cap's grace, comes with
        cap_grace_seconds, whatever tell_limits says: launch.)"""
        weights=runtime.token_weights(self.model)
        return {'MH_TOKEN_LIMIT':str(int(self.token_limit or 0)),
                'MH_TIME_LIMIT_SECONDS':str(int(self.timeout or 0)),
                'MH_TOKEN_WEIGHTS':json.dumps({'input':weights['fresh_input'],
                    'cached_input':weights['cached_input'],'cache_write':weights['cache_write'],
                    'output':weights['output']})}

    def receive(self, line):
        # Legacy RPC is deliberately unavailable: the channel (BOOT's copy of the harness's stdout,
        # never its fd 1) carries BOOT's ready and done alone.
        try: kind=json.loads(line).get('type')
        except (ValueError,AttributeError): kind=None
        if kind not in ('ready','done'):
            self.broken='Standalone harnesses cannot use the legacy llm callback protocol'
            return
        super().receive(line)

    def serve_cli(self):
        while not self.stop.is_set():
            try:
                # Exclude only the enforced retry interval, not arbitrary candidate
                # computation/sleep after that deadline.
                if self.cli_waiting and time.monotonic() >= self.cli_retry_at:
                    self.end_retry_wait()
                requests=sorted(self.request_root.iterdir())
                for folder in requests:
                    if folder.name in self.cli_seen or not re.fullmatch(r'[0-9a-f]{32}',folder.name): continue
                    if not (folder/'request.json').exists(): continue
                    with self.cli_lock:
                        active=sum(t.is_alive() for t in self.cli_threads)
                    if active>=self.policy.max_parallel_calls: break
                    if time.monotonic()<self.cli_retry_at: break
                    self.cli_seen.add(folder.name)
                    self.end_retry_wait()
                    thread=threading.Thread(target=self.cli_call,args=(folder,),daemon=True)
                    with self.cli_lock: self.cli_threads.append(thread)
                    thread.start()
            except Exception as error:
                self.cli_errors.append(f'CLI transport: {error}')
                self.stop.set()
                self.broken=str(error)
                return
            self.stop.wait(.02)

    def end_retry_wait(self):
        with self.cli_lock:
            if self.cli_waiting:
                self.cli_waiting=False
                self.wait_end()

    def begin_retry_wait(self, number):
        with self.cli_lock:
            if not self.cli_waiting:
                self.cli_waiting=True
                self.cli_wait_number=number
                self.wait_begin(number,'provider_unavailable')
            self.cli_retry_at=time.monotonic()+runtime.RETRY_DELAYS[-1]

    def cli_call(self, input_folder):
        response=self.response_root/input_folder.name
        response.mkdir()
        process=None;observer=None;entry=None;error=None;code=1;feed_thread=None;read_threads=[]
        cancelled=False
        try:
            request=json.loads(safe_read(input_folder/'request.json',self.request_root))
            policy=FixedPolicy(self.model,self.parallel or 1)
            argv=policy.validate_argv(request['argv'],Path(request['cwd']),self.work,io=self.io)
            cwd=policy._cwd
            transport=policy.command
            with self.state_lock:
                self.last_number+=1
                number=self.last_number
                entry={'number':number,'dir':f'call-{number:03d}','model':self.model['model'],
                       'goal':transport=='app-server','state':'running','thread_id':None,'usage':{},
                       'prompt_sha256':runtime.prompt_hash(json.dumps(argv)),'interface':'codex-cli-v1'}
                self.journal[number]=entry
                self.save_state()
            directory=self.directory/entry['dir'];directory.mkdir()
            self.untrusted(cwd)
            # In the namespace (work_mount) the temp folder is /tmp; its HOME is made now (the
            # harness may have removed it; something else that is there stays as it is).
            environment={**self.cli_environment.for_home(self.home),
                **({'CODEX_HOME':CODEX_HOME_MOUNT,'TMPDIR':'/tmp'} if self.work_mount
                   else {'TMPDIR':str(self.temp)}),
                **runtime.process_tags(episode=self.directory,call=runtime.new_tag())}
            if self.work_mount and not os.path.lexists(self.work/HARNESS_HOME):
                try: (self.work/HARNESS_HOME).mkdir()
                except FileExistsError: pass
            argv,outputs=self.snapshot_argv(argv,cwd,directory)
            command,settings=self.command(argv,cwd,directory,transport=transport)
            runtime.write_json(directory/'request.json',{'kind':'base_model','model':self.recorded_model(),
                'backend':'codex','transport':transport,'candidate_argv':argv,'applied_settings':settings,
                'interface':'codex-cli-v1','fixed_parameters':policy.public_parameters(),
                'agent_settings':policy.agent_settings()})
            route=self.cli_environment.route()  # the provider and base URL, never a key
            runtime.write_json(directory/'launch.json',{'command':self.cli_environment.recorded_command(command),'cwd':str(cwd),'tag':environment.get('MH_CALL'),
                'route':route})
            observer=Observer(directory,self.model,self.home,time.time(),
                              on_usage=lambda u:self.add_usage(number,u),transport=transport)
            with self.cli_lock: self.cli_observers[number]=observer
            if transport=='exec' and policy.subcommand=='resume':
                observer.register_resume(policy.session_id)
            elif transport=='exec' and policy.subcommand=='fork':
                # Its thread's running total starts at its source's: only the growth counts.
                observer.register_fork(policy.session_id)
            process=subprocess.Popen(command,cwd=cwd,env=environment,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,start_new_session=os.name!='nt',bufsize=0)
            with self.cli_lock: self.cli_processes[number]=process
            self.model_started(process,[])
            self.observed_calls+=1
            runtime.write_json(directory/'launch.json',{'command':self.cli_environment.recorded_command(command),'cwd':str(cwd),'pid':process.pid,
                'started':runtime.process_start(process.pid),'tag':environment.get('MH_CALL'),'route':route})
            errors=[]
            pending={};rpc_lock=threading.RLock();root_session=RootSession()
            def feed():
                position=0;buffer=b''
                try:
                    while process.poll() is None and not self.stop.is_set():
                        data=safe_read(input_folder/'stdin',self.request_root,64_000_000)
                        chunk=data[position:];position=len(data)
                        if chunk:
                            if transport=='exec': process.stdin.write(chunk);process.stdin.flush()
                            else:
                                buffer+=chunk
                                while b'\n' in buffer:
                                    line,buffer=buffer.split(b'\n',1)
                                    if not line.strip(): continue
                                    message=policy.validate_rpc(self.mounted_rpc(json.loads(line),host=True))
                                    with rpc_lock: root_session.request(message)
                                    rpc_cwd=policy._rpc_cwd or cwd
                                    self.untrusted(rpc_cwd)
                                    message=self.rpc_isolation(message,cwd=rpc_cwd,policy=policy)
                                    message=self.snapshot_rpc(message,rpc_cwd,directory)
                                    message=self.mounted_rpc(message)
                                    if 'method' in message and 'id' in message:
                                        with rpc_lock:
                                            key=str(message['id'])
                                            if key in pending: raise ValueError('Duplicate in-flight RPC id')
                                            pending[key]=message
                                    observer.register_request(message)
                                    with (directory/'rpc-input.jsonl').open('a',encoding='utf-8') as f:
                                        f.write(json.dumps(message)+'\n')
                                    process.stdin.write((json.dumps(message)+'\n').encode());process.stdin.flush()
                        if (input_folder/'eof').exists():
                            if buffer.strip(): raise ValueError('Incomplete app-server JSON-RPC input')
                            break
                        time.sleep(.02)
                except (BrokenPipeError,OSError) as e:
                    if process.poll() is None: errors.append(str(e))
                except Exception as e:
                    errors.append(str(e));runtime.stop_process(process)
                finally:
                    try: process.stdin.close()
                    except OSError: pass
            def output():
                with process.stdout, (response/'stdout').open('wb',buffering=0) as out, \
                     (directory/'raw-events.jsonl').open('wb',buffering=0) as raw:
                    for line in iter(process.stdout.readline,b''):
                        raw.write(line)
                        try:
                            message=json.loads(line)
                            observer.feed(message,transport=transport)
                            # A sub-agent with another model, effort or provider: stop now, as
                            # check_reply does for the root (the rollout check stays final).
                            if observer.mismatch: raise ValueError(observer.mismatch)
                            account=account_failure(actual_error_words(message))
                            if account: runtime.INTERRUPT.request('usage_limit',account)
                            elif self.restart_on_model_failure:
                                failed=model_failure_words(actual_error_words(message))
                                if failed: self.model_failed(number,failed)
                            if transport=='app-server' and 'id' in message and 'method' not in message:
                                with rpc_lock: sent=pending.pop(str(message['id']),None)
                                if sent:
                                    self.check_reply(sent,message,policy,host=self.unmounted)
                                    with rpc_lock: root_session.reply(sent,message)
                        except Exception as e: errors.append(f'Observation error: {e}')
                        if errors:
                            runtime.stop_process(process)
                            break
                        out.write(line)
            def stderr():
                with process.stderr,(response/'stderr').open('wb',buffering=0) as out, \
                     (directory/'stderr.txt').open('wb',buffering=0) as raw:
                    buffer=b''
                    for data in iter(lambda:process.stderr.read(65536),b''):
                        raw.write(data);out.write(data)
                        buffer+=data
                        while b'\n' in buffer:
                            line,buffer=buffer.split(b'\n',1)
                            text=line.decode('utf-8','replace')
                            if 'codex_core::tools' not in text and runtime.ERROR_LINE.match(text):
                                account=account_failure([runtime.PATH_WORD.sub(' ',text)])
                                if account: runtime.INTERRUPT.request('usage_limit',account)
            for target in (feed,output,stderr):
                t=threading.Thread(target=target,daemon=True);t.start();read_threads.append(t)
            metered=0.0  # exec reports usage only when its turn ends: its rollouts meanwhile
            while process.poll() is None:
                if transport=='exec' and time.monotonic()>=metered:
                    metered=time.monotonic()+METER_SECONDS
                    try: observer.poll()
                    except Exception as exc:  # the evaluator's own: finish still measures the call
                        metered=float('inf')
                        self.warnings.append(f"{entry['dir']}: live usage metering stopped "
                                             f"({type(exc).__name__}: {exc})")
                if self.stop.wait(.05) or runtime.INTERRUPT.is_set() or (input_folder/'cancel').exists():
                    self.cli_stopping.add(number)
                    self.pause_stop(number);cancelled=True;runtime.stop_process(process);break
                if self.capped(number):  # it ran when the token cap was reached: its grace began
                    self.cli_stopping.add(number)
                    self.cap_stop(number);cancelled=True;runtime.stop_process(process);break
            code=process.wait()
            for t in read_threads: t.join(timeout=5)
            if errors: raise ValueError('; '.join(errors))
            account=account_failure(error_words(directory,code))
            if account: runtime.INTERRUPT.request('usage_limit',account)
            elif self.restart_on_model_failure and not cancelled:
                # Also what only its exit and its stderr's error lines tell (exec at startup).
                failed=model_failure_words(error_words(directory,code))
                if failed: self.model_failed(number,failed)
            self.pause_stop(number)  # also one that ended by itself while the run pauses
            runtime.end_of_call(environment.get('MH_CALL'),directory,process=process,folders=(self.work,))
            self.copy_outputs(outputs)
            try:
                result=observer.finish(returncode=code)
            except Exception as exc:  # the evaluator's own telemetry, not the candidate's failure
                self.cli_failures.append(f'Final telemetry: {type(exc).__name__}: {exc}')
                observer=None
            else:
                self.add_usage(number,result)
            stopped=entry.get('stopped_by_pause')
            capped=entry.get('stopped_by_cap')
            if stopped or capped:  # stopped, not failed (as a paused goal session's error.json says)
                runtime.stopped_record(directory,(stopped or capped)['kind'],(stopped or capped)['detail'])
            self.end_call(entry,'paused' if stopped else 'stopped' if capped else 'done' if code==0 else 'failed')
            runtime.write_json(directory/'process.json',{'returncode':code,'exit_code':code})
            # The candidate owns retries. Delay the next launch after an observed connection
            # failure so fast retry loops cannot hammer the server; account this wait separately.
            if not cancelled and connection_failure(directory,code):
                self.begin_retry_wait(number)
        except Exception as exc:
            error=f'{type(exc).__name__}: {exc}'
            self.cli_errors.append(error)
            self.broken=error
            with (response/'stderr').open('ab') as f: f.write((error+'\n').encode())
            code=78
        finally:
            if process is not None:
                runtime.stop_process(process)
            for t in read_threads: t.join(timeout=5)
            if process is not None and error is not None:
                runtime.end_of_call(environment.get('MH_CALL'),directory,process=process,folders=(self.work,))
            if observer is not None and error is not None:
                try:
                    usage=observer.finish(returncode=code)
                    self.add_usage(entry['number'],usage)
                except Exception as exc:
                    self.cli_failures.append(f'Final telemetry: {exc}')
            if entry:
                with self.cli_lock:
                    self.cli_processes.pop(entry['number'],None)
                    self.cli_observers.pop(entry['number'],None)
                if entry['state']=='running': self.end_call(entry,'failed')
            runtime.write_json(response/'result.json',{'returncode':code,'error':error})

    def command(self, argv, cwd, directory, *, transport=None):
        settings={**runtime.CODEX_TRIMS,
            'model':self.model['model'],'model_reasoning_effort':self.model['effort'],
            'model_reasoning_summary':self.model.get('reasoning_summary','auto'),
            'web_search':self.model.get('web_search','disabled'),
            'approval_policy':'never','history.persistence':'none','check_for_update_on_startup':False,
            **self.policy.agent_settings(),  # the run's defaults; the candidate's -c follow
            'features.multi_agent':False,
            'features.multi_agent_v2.expose_spawn_agent_model_overrides':False,
            'agents.default_subagent_reasoning_effort':self.model['effort'],
            'agents.default_subagent_model':self.model['model']}
        settings.update(self.security_settings())
        settings['model_provider']=self.policy.provider
        settings['service_tier']=self.policy.service_tier
        if self.model.get('compact_tokens'): settings['model_auto_compact_token_limit']=self.model['compact_tokens']
        settings.update(self.policy.fixed_settings)  # the run's fixed values win, defaults and tail alike
        # -c flags: defaults first, the candidate's after, immutable/security flags last, among them
        # the runner.codex_settings a harness may not set itself (a whole table it gives, such as
        # features={...}, replaces the defaults under it). Codex applies --enable/--disable after
        # every -c flag wherever they stand, so a fixed feature holds because validate_argv
        # refuses a toggle that asks for another value. Sub-agents and thread caps are the
        # candidate's; their model and effort are not. Codex's permissions, collaboration-mode
        # and environment texts, its sleep and request_user_input tools, the login shell and the
        # shell snapshot are the candidate's too (2026-10-22): at most a default here (the
        # shipped workflow gives none), pinned only if the run's fixed_settings name them (the
        # shipped workflow's fix web search alone).
        defaults=[]
        for k,v in settings.items(): defaults+=['-c',f'{k}={runtime.toml_value(v)}']
        fixed_keys=('model','model_reasoning_effort','model_provider','service_tier','approval_policy',
            'features.multi_agent','features.multi_agent_v2.expose_spawn_agent_model_overrides',
            'agents.default_subagent_reasoning_effort','agents.default_subagent_model',
            *self.unsettable_trims(),*self.security_settings(),*self.policy.fixed_settings)
        fixed=[]
        for k in fixed_keys: fixed+=['-c',f'{k}={runtime.toml_value(settings[k])}']
        isolation=runtime.profile_arguments(runtime.BASE_PROFILE,self.base_entries(),self.network)
        extras=[]
        if transport is None:
            parsed=FixedPolicy(self.model,self.parallel or 1)
            parsed.validate_argv(argv,cwd,self.work,io=getattr(self,'io',None))
            transport=parsed.command
        home=[]
        if transport=='exec':
            given=argv[:argv.index('--')] if '--' in argv else argv
            if '--ignore-user-config' in given: home=self.home_flags()
            for flag in ('--ignore-rules','--skip-git-repo-check','--json'):
                # Even a same-spelled prompt after -- does not count as a CLI flag. One the
                # candidate gives itself is not given again: Codex 0.160.0 refuses a repeated
                # --json ("cannot be used multiple times"; the offline API check, 2026-10-16).
                if flag not in given: extras.append(flag)
        # Put trusted flags before a candidate's -- delimiter, never in prompt data. Codex 0.160.0
        # keeps the -c flags of one command level only, the last that has any (clap's global -c):
        # those before `exec`/`app-server` (or `resume`) are dropped once one follows it, and the
        # fixed ones always do. Until 2026-10-15 the defaults stood before it, so neither transport
        # got any of them (round 1 of cost-opt-top10-20261014: reasoning summary none, Codex's
        # personality, compaction near 450k; archive/costopt-fixes-20261015/review-fixes/). So
        # every -c flag goes after the subcommand, in the order above, the candidate's own too
        # (also those it gave before the subcommand).
        boundary=argv.index('--') if '--' in argv else len(argv)
        head,moved,tail=split_at_subcommand(self.pinned_cwd(argv[:boundary],self.mounted(cwd)))
        command=[*self.cli_environment.command,*head,*home,*defaults,*moved,*tail,*fixed,*isolation,
                 *extras,*argv[boundary:]]
        # No outer `codex sandbox` around the CLI: macOS refuses a nested sandbox_apply, so inside
        # one every shell command of the model fails (exit 71, round 1 of cost-opt-top10-20261014).
        # The model's commands get Codex's own sandbox, the inner profile (isolation; `permissions`
        # in thread/start|resume|fork): work and temp writable, network only with the step's
        # `network` (self.network). The CLI process keeps
        # the evaluator's rights (its private home, cli-inputs, cli-outputs), as goal.py's had.
        # runner.cli_transport_sandbox: true brings the outer profile back, and the broken shell.
        if self.sandbox and runtime.CLI_TRANSPORT_SANDBOX:
            outer=runtime.Access(read=(directory/'cli-inputs',),
                write=(self.work,self.home,directory/'cli-outputs'),temp=self.temp,network=True)
            outer_args=runtime.profile_arguments('mh_cli_transport',
                runtime.profile_entries(outer,executable=self.cli_environment.command[0]),True)
            command=[*self.sandbox_command,'sandbox','-P','mh_cli_transport','-C',str(cwd),
                     *outer_args,'--',*command]
        if self.work_mount:
            command=self.mounted_command(command,cwd)
        if self.cgroup_limits is not None:
            command=self.limited_command(command)
        return command,settings

    def home_flags(self):
        """A harness's --ignore-user-config: what the private Codex home's config.toml holds (the
        provider and its definition, the base URL, the login's store and method, the folders'
        trust: cli_environment.Environment.install_home), as -c flags before every other, where
        config.toml would stand, so that leaving the file out changes nothing (the login is in
        auth.json, which Codex still reads; offline checks, 2026-10-25)."""
        found=getattr(self.cli_environment,'home_config',None)
        flags=[]
        for key,value in (found(self.home) if found and self.home is not None else {}).items():
            flags+=['-c',f'{runtime.toml_key(key)}={runtime.toml_value(value)}']
        return flags

    def limited_command(self, command):
        """models.<base>.cgroup_limits: `command` (the Codex CLI process, or under work_mount the
        bwrap around it) in a transient systemd scope of its own with the limits (scope_command):
        Codex and every command of the model share them, as in a container. Under work_mount
        CGROUP_SHIM runs between systemd-run and bwrap: it names the scope's cgroup folder in
        place of CGROUP_PLACEHOLDER (mounted_command)."""
        prefix=scope_command(self.systemd_run,self.cgroup_limits)
        if self.work_mount:
            python=os.path.realpath(getattr(sys,'_base_executable',None) or sys.executable)
            prefix+=[python,'-I','-S','-c',CGROUP_SHIM]
        return [*prefix,*command]

    @staticmethod
    def pinned_cwd(tokens,where):
        """A validated argv before its -- with every -C/--cd value the launch folder `where` (as
        the Codex process spells it): validate_argv resolved them from the harness's folder and
        launches Codex in the last, where Codex would resolve a relative one again (`-C inner`
        from inner/: "No such file or directory", Codex 0.160.0, 2026-10-21)."""
        result,i=[],0
        while i<len(tokens):
            token=tokens[i]
            if token in ('-C','--cd'):
                result+=[token,where];i+=2;continue
            if token in VALUE_FLAGS:  # its value is the next token, never a flag of its own
                result+=tokens[i:i+2];i+=2;continue
            if token.startswith('--cd='): token='--cd='+where
            elif token.startswith('-C'): token='-C'+where  # -Cdir, -C=dir
            result.append(token);i+=1
        return result

    def mounted(self, path):
        """A path in the work folder as the Codex CLI process sees it: under work_mount (/work/x
        for <work>/x), else as it is."""
        if not self.work_mount: return str(path)
        relative=Path(os.path.abspath(path)).relative_to(self.work)
        return str(PurePosixPath(self.work_mount,*relative.parts))

    def unmounted(self, path):
        """The inverse of mounted: a path the Codex CLI process gives (a thread's cwd) as the host
        spells it; one outside the mount stays as it is (the policy then refuses it)."""
        if not self.work_mount or not isinstance(path,str): return path
        try: relative=PurePosixPath(path).relative_to(self.work_mount)
        except ValueError: return path
        return str(self.work.joinpath(*relative.parts))

    def mounted_command(self, command, cwd):
        """models.<base>.work_mount: a Codex CLI process in a bubblewrap mount namespace of its own
        whose root mirrors the host's top-level folders and links, but /tmp, the episode's temp
        folder, and the mount path, its work folder; it starts in `cwd` there (a folder below the
        work folder is the same folder below the mount). Codex keeps the host's network, its
        private home (the same folder, as CODEX_HOME_MOUNT: cli_call) and the records (their host
        paths are the same in the namespace), so metering and the rollout reading do not change.
        The model's commands run in Codex's own sandbox inside it (base_entries: the mount and
        /tmp, never their host paths). Codex's app-server
        socket folder (/tmp/codex-daemon-<uid>) gets a tmpfs of its own: on a file system whose
        mounts all show the root / (NFS), Codex 0.160.0 takes the work folder for another view of
        a socket folder kept in the temp folder and fails to mask it there ("Can't mkdir
        /work/codex-daemon-<uid>"). --unshare-pid: what is left in the namespace ends with it, and
        --die-with-parent with the runner; runtime.stop_process kills the process group, bwrap and
        Codex alike, and Codex's sandboxes end with Codex. With cgroup_limits the namespace has a
        cgroup namespace of its own, and its /sys/fs/cgroup is the scope's cgroup folder (read
        only; limited_command names it): /proc/self/cgroup says 0::/ and memory.max, cpu.max and
        pids.max are the limits, as in a container."""
        outer=[self.bwrap,'--die-with-parent','--unshare-pid']
        if self.cgroup_limits is not None: outer.append('--unshare-cgroup')
        for entry in sorted(os.listdir('/')):
            path='/'+entry
            if entry in ('proc','dev','tmp') or path in (self.work_mount,CODEX_HOME_MOUNT): continue
            if os.path.islink(path): outer+=['--symlink',os.readlink(path),path]
            elif os.path.isdir(path): outer+=['--bind',path,path]
        outer+=['--proc','/proc','--dev-bind','/dev','/dev','--bind',str(self.temp),'/tmp',
                '--perms','0700','--tmpfs',f'/tmp/codex-daemon-{os.geteuid()}',
                '--bind',str(self.home),CODEX_HOME_MOUNT,
                '--bind',str(self.work),self.work_mount]
        if self.cgroup_limits is not None: outer+=['--ro-bind',CGROUP_PLACEHOLDER,'/sys/fs/cgroup']
        outer+=['--chdir',self.mounted(cwd),'--']
        return [*outer,*command]

    def base_entries(self):
        """The filesystem table of the model's command profile (runtime.BASE_PROFILE): Codex's
        minimum and install, this Python, the tool roots (read), the work and temp folders (write);
        under work_mount the mount and /tmp instead of their host paths, which exist only inside
        the namespace (Codex makes the table there), and none of the temp denials, /tmp being the
        episode's own temp folder there; with cgroup_limits also /sys/fs/cgroup (read), which the
        namespace makes the call's own cgroup (its limits: mounted_command)."""
        if not self.work_mount:
            access=runtime.Access(read=self.tool_roots(),write=(self.work,),temp=self.temp,
                                  network=self.network)
            return runtime.profile_entries(access,executable=self.cli_environment.command[0])
        access=runtime.Access(read=self.tool_roots(),network=self.network)
        entries=runtime.profile_entries(access,executable=self.cli_environment.command[0])
        for key in (':slash_tmp',':tmpdir'): entries.pop(key,None)
        entries.update({self.work_mount:'write','/tmp':'write'})
        if self.cgroup_limits is not None: entries['/sys/fs/cgroup']='read'
        return entries

    def untrusted(self, cwd):
        """Codex's project trust of the folder a CLI process or thread works in: untrusted, as the
        host and, under work_mount, as the namespace spell it (cli_environment.ensure_untrusted)."""
        self.cli_environment.ensure_untrusted(self.home,cwd)
        if self.work_mount:
            self.cli_environment.ensure_untrusted(self.home,self.mounted(cwd))

    def mounted_rpc(self, message, *, host=False):
        """An app-server request as the Codex process gets it under work_mount: its cwd (the policy
        checked it, as the host spells it) in the namespace's spelling. host=True: the other way,
        before the policy checks it, for a harness that gives back the cwd a reply named."""
        params=message.get('params') if isinstance(message,dict) else None
        if not self.work_mount or not isinstance(params,dict) or not isinstance(params.get('cwd'),str):
            return message
        cwd=self.unmounted(params['cwd']) if host else self.mounted(params['cwd'])
        return {**message,'params':{**params,'cwd':cwd}}

    def recorded_model(self):
        return runtime.recorded_model({key:value for key,value in self.model.items() if key!='env'})

    def snapshot_file(self,value,cwd,directory,check=None):
        """The evaluator's copy of a file the candidate names (in cli-inputs, by its hash); its
        content is what `check` accepts (a model catalog: FixedPolicy.check_catalog)."""
        source=Path(value)
        if not source.is_absolute(): source=cwd/source
        data=safe_read(source,self.file_root(source),64_000_000)
        if check is not None: check(data)
        import hashlib
        name=hashlib.sha256(data).hexdigest()+source.suffix
        folder=directory/'cli-inputs';folder.mkdir(exist_ok=True)
        target=folder/name
        target.write_bytes(data)
        return str(target)

    def snapshot_config(self,config,cwd,directory):
        from cli_policy import FILE_SETTINGS
        result={}
        for key,value in config.items():
            if key in FILE_SETTINGS:
                value=self.snapshot_file(value,cwd,directory,
                    check=self.policy.check_catalog if key=='model_catalog_json' else None)
            elif isinstance(value,dict):
                value=self.snapshot_config(value,cwd,directory)
            result[key]=value
        return result

    def snapshot_argv(self,argv,cwd,directory):
        from cli_policy import _config_pair
        result=[];outputs=[];i=0
        (directory/'cli-inputs').mkdir();(directory/'cli-outputs').mkdir()
        while i<len(argv):
            token=argv[i]
            if token=='--': result+=argv[i:];break
            if token[:2] in ('-c','-o','-i') and len(token)>2:
                key,sep,value=token[:2],'=',token[2:].removeprefix('=')
            else:
                key,sep,value=token.partition('=')
            if key in ('-c','--config','-o','--output-last-message','--output-schema','-i','--image'):
                if not sep: i+=1;value=argv[i]
                if key in ('-c','--config'):
                    name,literal=_config_pair(value)
                    literal=self.snapshot_config({name:literal},cwd,directory)[name]
                    result+=['-c',name+'='+runtime.toml_value(literal)]
                elif key in ('-o','--output-last-message'):
                    target=Path(value);target=target if target.is_absolute() else cwd/target
                    temporary=directory/'cli-outputs'/('output-'+str(len(outputs))+'.txt')
                    outputs.append((temporary,target));result+=[key,str(temporary)]
                else: result+=[key,self.snapshot_file(value,cwd,directory)]
            else: result.append(token)
            i+=1
        return result,outputs

    def snapshot_rpc(self,message,cwd,directory):
        message=dict(message);params=dict(message.get('params') or {})
        supplied=Path(params.get('cwd') or cwd)
        cwd=supplied if supplied.is_absolute() else cwd/supplied
        if isinstance(params.get('config'),dict):
            params['config']=self.snapshot_config(params['config'],cwd,directory)
        if isinstance(params.get('input'),list):
            params['input']=[{**item,'path':self.snapshot_file(item['path'],cwd,directory)}
                if item.get('type') in ('localImage','localAudio') else item for item in params['input']]
        if 'params' in message: message['params']=params
        return message

    def file_root(self,path):
        """The folder a file the harness gives Codex lies in (FixedPolicy._file): the
        harness-only folder when it is there, else the work folder."""
        path=Path(os.path.abspath(path))
        if self.io is not None and (self.io==path or self.io in path.parents): return self.io
        return self.work

    def copy_outputs(self,outputs):
        for source,target in outputs:
            if not source.is_file(): continue
            root=self.file_root(target)
            relative=Path(os.path.abspath(target)).relative_to(root)
            # Walk by directory descriptors; a concurrent symlink cannot redirect a write.
            fd=os.open(root,os.O_RDONLY|os.O_DIRECTORY)
            try:
                for part in relative.parts[:-1]:
                    child=os.open(part,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW,dir_fd=fd)
                    os.close(fd);fd=child
                try: old=os.stat(relative.name,dir_fd=fd,follow_symlinks=False)
                except FileNotFoundError: old=None
                if old and (not stat.S_ISREG(old.st_mode) or old.st_nlink!=1):
                    raise ValueError('CLI outputs must replace regular, singly linked files')
                # Replace atomically: never truncate a pre-existing inode, including
                # a hardlink that appeared after the check above.
                import uuid
                temporary='.mh-output-'+uuid.uuid4().hex
                out=os.open(temporary,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=fd)
                try:
                    with os.fdopen(out,'wb') as stream: stream.write(source.read_bytes())
                    os.replace(temporary,relative.name,src_dir_fd=fd,dst_dir_fd=fd)
                finally:
                    try: os.unlink(temporary,dir_fd=fd)
                    except FileNotFoundError: pass
            finally: os.close(fd)

    def security_settings(self):
        # Provider credentials belong to the native client only. Tool subprocesses
        # receive an explicit environment, including for nonstandard provider keys.
        # Besides PATH, HOME, TMPDIR and LANG: zsh's TMPPREFIX in the temp folder (a
        # here-document's file; /tmp/zsh is denied, so `cat <<EOF` failed), and the model's
        # shell_env (this machine's CPLUS_INCLUDE_PATH), never its env (the CLI's credentials).
        # With tool_roots or a work_mount, PATH is their bin/ folders and the system's
        # (SYSTEM_PATH), else run.py's own; under work_mount the folders are the namespace's:
        # HOME the work folder's HARNESS_HOME, TMPDIR /tmp.
        path=runtime.child_environment().get('PATH','/usr/bin:/bin')
        bins=[str(root/'bin') for root in self.tool_roots() if (root/'bin').is_dir()]
        if self.tool_roots() or self.work_mount: path=SYSTEM_PATH
        temp='/tmp' if self.work_mount else str(self.temp)
        home=str(PurePosixPath(self.work_mount,HARNESS_HOME)) if self.work_mount else str(self.work)
        shell={'PATH':os.pathsep.join([*bins,path]),
               'HOME':home,'TMPDIR':temp,'TMPPREFIX':str(Path(temp)/'zsh'),
               'LANG':'en_US.UTF-8'}
        for name,value in runtime.text_values(self.model.get('shell_env')).items():
            shell.setdefault(name,value)
        return {**{'features.'+key:False for key in DISABLE_ONLY_FEATURES},
            'skills.include_instructions':False,'notify':[],'mcp_servers':{},
            'include_apps_instructions':False,
            'shell_environment_policy':{'inherit':'none','set':shell}}

    def tool_roots(self):
        """models.<base>.tool_roots: toolchain folders the model's commands read (and run from)."""
        return tuple(Path(os.path.expanduser(str(root))).resolve()
                     for root in (self.model.get('tool_roots') or []))

    def unsettable_trims(self):
        """The runner.codex_settings a harness may not set itself (FixedPolicy refuses them as its
        own), pinned after its settings: a whole table it may give (-c skills={...}) replaces the
        defaults under it in Codex, which would bring back what they leave out. The rest are
        mere defaults, which its own flags and tables replace. Until 2026-10-22 this pinned
        Codex's texts and its sleep and request_user_input tools, now the harness's choice."""
        policy=FixedPolicy(self.model)
        found={}
        for key,value in runtime.CODEX_TRIMS.items():
            try: policy._setting(key,value)
            except ValueError: found[key]=value
        return found

    def rpc_isolation(self,message,*,cwd=None,policy=None):
        # The CLI permission profile applies to all threads. RPC fields may otherwise replace it.
        # policy: this process's (its -c choices are a new thread's defaults, thread_defaults).
        method=message.get('method')
        if method in ('thread/start','thread/resume','thread/fork','turn/start',
                      'thread/settings/update','turn/settings/update'):
            message=dict(message);params=dict(message.get('params') or {})
            for key in ('sandbox','sandboxPolicy','permissionProfile','runtimeWorkspaceRoots','environments'):
                if params.get(key) is not None: raise ValueError(f'{key} is evaluator-controlled')
            params['approvalPolicy']='never'
            params['model']=self.model['model']
            params['serviceTier']=self.policy.service_tier
            if method in ('thread/start','thread/resume','thread/fork'):
                params['permissions']=runtime.BASE_PROFILE
                params['modelProvider']=self.policy.provider
                config=dict(params.get('config') or {})
                # Codex replaces whole tables on thread operations. Merge the process's settings
                # (thread_defaults) first, candidate context settings next, and pin protected
                # settings last; a protected table replaces the whole table, as its -c does.
                protected={**self.unsettable_trims(),**self.security_settings(),**self.policy.fixed_settings,
                    'model_reasoning_effort':self.model['effort'],
                    'agents.default_subagent_reasoning_effort':self.model['effort'],
                    'agents.default_subagent_model':self.model['model'],
                    'features.multi_agent':False,
                    'features.multi_agent_v2.expose_spawn_agent_model_overrides':False,
                    'notify':[], 'include_apps_instructions':False}
                normalized={}
                for key,value in self.thread_defaults(policy or self.policy).items():
                    goal.put(normalized,key,value)
                for key,value in config.items(): goal.put(normalized,key,value)
                for key,value in protected.items():
                    if isinstance(value,dict): normalized.pop(key,None)
                    goal.put(normalized,key,value)
                projects=cli_environment.untrusted_project(cwd or self.work)
                if self.work_mount:  # the folder as the thread sees it, too
                    projects['projects'].update(
                        cli_environment.untrusted_project(self.mounted(cwd or self.work))['projects'])
                normalized.update(projects)
                params['config']=normalized
            else:
                params['effort']=self.model['effort']
                if method=='turn/settings/update': params.pop('approvalPolicy',None)
            message['params']=params
        return message

    def thread_defaults(self,policy):
        """The settings a thread of this CLI process starts from: the process's own, i.e. the run's
        defaults as command() passes them (runner.codex_settings, the model's reasoning summary,
        web search, sub-agent defaults and compact_tokens), then this process's validated -c
        choices in order, a table given whole replacing the earlier keys under it, as Codex does;
        a file setting is left out (only the launch's snapshot of it is read; a thread's own
        config may name one). A thread inherits them from its app-server, but its own config
        replaces whole tables of them (Codex 0.160.0; archive/costopt-fixes-20261015/review-fixes/
        raw_thread_probe.py), so its config starts from them and its own is merged in, as was
        done for the agent settings alone before 2026-10-15."""
        found={**runtime.CODEX_TRIMS,
            'model_reasoning_summary':self.model.get('reasoning_summary','auto'),
            'web_search':self.model.get('web_search','disabled'),
            **self.policy.agent_settings()}
        if self.model.get('compact_tokens'): found['model_auto_compact_token_limit']=self.model['compact_tokens']
        for key,value in policy._configs:
            for name in [name for name in found if name==key or name.startswith(key+'.')]: del found[name]
            found.update((name,item) for name,item in _leaves({key:value}) if name not in FILE_SETTINGS)
        return found

    @staticmethod
    def check_reply(sent,message,policy,host=None):
        """Fail before forwarding a thread configured differently by the real server. host: how
        the host spells a path the server gives (CliEpisode.unmounted under work_mount)."""
        if sent.get('method') not in ('thread/start','thread/resume','thread/fork'):
            return
        result=message.get('result')
        if not isinstance(result,dict): return
        for name,expected in (('model',policy.model_name),('modelProvider',policy.provider),
                              ('reasoningEffort',policy.effort),('serviceTier',policy.service_tier)):
            if result.get(name) is not None and result[name]!=expected:
                raise ValueError(f'Observed {name} {result[name]!r} differs from fixed {expected!r}')
        profile=result.get('activePermissionProfile')
        if isinstance(profile,dict):
            if profile.get('extends') is not None:
                raise ValueError('Server reported an unexpected inherited permission profile')
            profile=profile.get('id')
        if profile not in (None,runtime.BASE_PROFILE):
            raise ValueError('Server reported an unexpected permission profile')
        if result.get('approvalPolicy') not in (None,'never'):
            raise ValueError('Server reported an unexpected approval policy')
        if result.get('cwd') is not None:
            policy._rpc_cwd=Path(policy._path(host(result['cwd']) if host else result['cwd']))

    def provider_ended(self):
        """Whether the run ended in a turn that Codex gave up on for a provider error it names
        itself (PROVIDER_ERRORS: its codexErrorInfo), not a bare message, which an exec event can
        carry whatever the cause: the CLI call that ended last ended so (no turn of it completed
        after that failure), and no turn of any call completed after the run's last such failure
        (observer.json: provider_failures, last_completed_at, ended_at). A harness that went on
        after a provider failure, and then failed (a turn completed after it, or its last call
        failed otherwise), failed by itself: it cannot make a run vanish from the averages by
        failing on purpose once the provider has failed once (review of 2026-10-21)."""
        calls=[]
        for entry in self.journal.values():
            try: observed=json.loads((self.directory/entry['dir']/'observer.json').read_text())
            except (OSError,ValueError): observed={}
            if not isinstance(observed,dict): observed={}
            failures=[runtime.moment(failure.get('at')) for failure in observed.get('provider_failures') or []
                      if isinstance(failure,dict) and set(failure.get('codes') or ())&PROVIDER_ERRORS]
            failed=max((at for at in failures if at is not None),default=None)
            ended=runtime.moment(observed.get('ended_at'))
            calls.append((float('-inf') if ended is None else ended,entry['number'],failed,
                          runtime.moment(observed.get('last_completed_at'))))
        if not calls: return False
        _,_,failed,completed=max(calls)  # the call that ended last (by number in older records)
        if failed is None or (completed is not None and completed>=failed): return False
        latest=max(at for _,_,at,_ in calls if at is not None)
        return all(at is None or at<latest for _,_,_,at in calls)

    def uncertainty(self):
        """What leaves a call of this episode uncertain: "harness" when one call's uncertainty is
        not all the evaluator's own (EVALUATOR_UNCERTAINTY; no observer.json), "evaluator" when
        it is, "pause" when a pause this episode did not record stopped a call that is otherwise
        certified (nothing in its records says so: the profile would count it), else None."""
        paused=[(p.get('kind'),p.get('detail'),p.get('at')) for p in self.resumed]
        if self.grace is not None:  # the calls that ran at the token cap (cap_stop)
            paused.append((CAP_STOP['kind'],CAP_STOP['detail'],self.grace.get('reached_at')))
        found=None
        for entry in self.journal.values():
            try: observed=json.loads((self.directory/entry['dir']/'observer.json').read_text())
            except (OSError,ValueError): observed={}
            if not isinstance(observed,dict): observed={}
            stop=observed.get('stopped_by_pause')
            if observed.get('partial') is not False or (stop is not None and (
                    not isinstance(stop,dict)
                    or (stop.get('kind'),stop.get('detail'),stop.get('at')) not in paused)):
                errors=[str(e) for e in observed.get('errors') or []]
                if not observed or not all(any(mark in e for mark in EVALUATOR_UNCERTAINTY)
                                           for e in errors):
                    return 'harness'
                # A gap in the request records that comes with a turn Codex gave up on for a
                # failure it does not name as the provider's (a bare message, "other") may be the
                # harness's doing (a throwaway call that fails): its failure, never a discard.
                if any(mark in e for e in errors for mark in COVERAGE_GAPS) and any(
                        not set(failure.get('codes') or ())&PROVIDER_ERRORS
                        for failure in observed.get('provider_failures') or []
                        if isinstance(failure,dict)):
                    return 'harness'
                # "evaluator" (a measurement to flag) wins over "pause" (an unrecorded stop): a
                # run with both is judged and, if it passes, discarded either way.
                if observed.get('partial') is not False or found is None:
                    found='evaluator' if observed.get('partial') is not False else 'pause'
        return found

    # --- The token cap's grace, and a failed model request ---

    def reach_cap(self, total):
        """The weighted tokens reached the cap (Episode.add_usage, under state_lock). Without a
        grace (cap_grace_seconds 0) the run stops at once, as it always did. With one, the first
        time: the Codex calls that run now are stopped (capped, cap_stop: as a pause stops them),
        the harness is not, and it gets the grace, at most its time left, to give its answer
        (begin_grace: the limit file at MH_LIMIT_FILE). Its calls in that time are metered and
        recorded as any, and none is stopped at the cap again; at the deadline everything stops
        (limit_ending). With no time left the time limit ends the run."""
        if not self.cap_grace_seconds:
            return super().reach_cap(total)
        if self.grace is not None:
            return
        seconds=self.grace_seconds()
        if seconds<=0:
            self.limit_hit={'limit':'time','limit_value':self.timeout,'used':round(self.active_seconds(),1)}
            self.stop.set()
            return
        self.grace={'limit':'tokens','limit_value':self.token_limit,'tokens_at_cap':total,
                    'reached_at':stamp(),'seconds':round(seconds,3),'deadline':None}
        self.grace_calls=self.last_number
        self.begin_grace()

    def grace_seconds(self):
        """The grace a run gets now: cap_grace_seconds, at most its time left (a benchmark's rule)."""
        seconds=self.cap_grace_seconds
        if self.timeout: seconds=min(seconds,self.timeout-self.active_seconds())
        return seconds

    def grace_used(self):
        """The seconds of the grace used so far, this launch's and the earlier ones'."""
        return self.grace_spent+(time.monotonic()-self.grace_clock if self.grace_clock is not None else 0.0)

    def begin_grace(self):
        """The grace's clock in this launch (reach_cap, or the launch of a run that a pause stopped
        in its grace): what is left of the grace from now (at most the time left), its deadline
        (UTC, to the second), the limit file written with them and cap_grace_message filled in
        (GRACE_PLACEHOLDERS), and state.json saved. Under state_lock."""
        left=float(self.grace['seconds'])-self.grace_spent
        if self.timeout: left=min(left,self.timeout-self.active_seconds())
        left=max(left,0.0)
        self.grace_clock=time.monotonic()
        self.grace_until=self.grace_clock+left
        deadline=(datetime.now(timezone.utc)+timedelta(seconds=left)).isoformat(timespec='seconds')
        self.grace['deadline']=deadline
        message=self.cap_grace_message.replace(GRACE_PLACEHOLDERS[0],f'{left / 60:g}').replace(
            GRACE_PLACEHOLDERS[1],deadline)
        try:
            runtime.write_json(self.io/LIMIT_FILE,{'limit':'tokens','limit_value':self.token_limit,
                'used':self.grace['tokens_at_cap'],'grace_seconds':round(left,3),
                'deadline':deadline,'message':message})
        except OSError as error:
            self.warnings.append(f'The limit file could not be written ({error}): the harness was '
                                 'not told of its grace')
        self.save_state()

    def capped(self, number):
        """Whether CLI call `number` ran when the token cap was reached (its grace began then)."""
        return self.grace is not None and number<=self.grace_calls

    def cap_stop(self, number):
        """The token cap stops CLI call `number`: its observer (whose records up to the stop are
        certified, as a pause's: uncertainty accepts CAP_STOP) and its journal entry
        ("stopped_by_cap") say so."""
        stop={**CAP_STOP,'at':self.grace['reached_at']}
        with self.cli_lock: observer=self.cli_observers.get(number)
        if observer is not None: observer.stopping(stop)
        with self.state_lock:
            entry=self.journal.get(number)
            if entry is not None: entry.setdefault('stopped_by_cap',stop)

    def model_failed(self, number, text):
        """runner.restart_on_model_failure: CLI call `number` reported a failed model request (its
        words: MODEL_FAILURE). The first one stops the run at once, every call and the harness (as
        a limit stops them), and it ends "model_failure" (limit_ending, ending), which the step
        starts again from scratch (steps.run_harness). Not once the harness has its result or a
        limit was reached, nor while the run pauses, nor for a call the evaluator stops itself
        (what a stopped Codex says is not the model's failure). Its record says whether the backend
        refused the request for its load or the request rate (backend_busy)."""
        with self.state_lock:
            if (self.model_failure is not None or self.outcome is not None or self.limit_hit is not None
                    or number in self.cli_stopping or runtime.INTERRUPT.is_set()):
                return
            self.model_failure={'call':f'call-{number:03d}','at':stamp(),'error':text,
                                'backend_busy':backend_busy(text)}
            self.stop.set()
            self.save_state()

    def failure_words(self):
        failure=self.model_failure
        return (f"A model request failed ({failure['call']}): {failure['error']}; the run starts "
                "again from scratch")

    def limit_ending(self):
        # A failed model request (model_failed), then the end of the cap's grace (reach_cap).
        if self.model_failure is not None and self.outcome is None:
            return 'model_failure',self.failure_words()
        if (self.grace is not None and self.limit_hit is None and self.outcome is None
                and self.grace_until is not None and time.monotonic()>=self.grace_until):
            self.limit_hit={'limit':'tokens','limit_value':self.token_limit,
                            'used':round(sum(self.spent.values()),1)}
        return super().limit_ending()

    def restore(self):
        """Episode.restore, and the cap's grace of a run a pause stopped in it: the time it had
        used of it carries over (begin_grace gives the rest at the next launch), and it ends at
        its cap when none is left. A run that reached its cap while the pause stopped it (the last
        reports came then) gets its grace from the next launch."""
        super().restore()
        if not self.cap_grace_seconds:
            return
        try:
            saved=runtime.read_json(self.directory/runtime.STATE_FILE).get('grace')
        except (OSError,ValueError,AttributeError):
            saved=None
        hit=self.limit_hit if isinstance(self.limit_hit,dict) and self.limit_hit.get('limit')=='tokens' else None
        if isinstance(saved,dict) and saved.get('reached_at'):
            self.grace={key:saved.get(key) for key in ('limit','limit_value','tokens_at_cap',
                                                       'reached_at','seconds','deadline')}
            try: self.grace_spent=float(saved.get('spent_seconds') or 0)
            except (TypeError,ValueError): self.grace_spent=0.0
            self.grace_calls=self.last_number
            self.limit_hit=None
            if self.grace_spent>=float(self.grace.get('seconds') or 0):
                self.limit_hit=hit or {'limit':'tokens','limit_value':self.token_limit,
                                       'used':round(sum(self.spent.values()),1)}
        elif hit is not None:
            self.limit_hit=None
            seconds=self.grace_seconds()
            if seconds<=0:
                self.limit_hit={'limit':'time','limit_value':self.timeout,'used':round(self.active_seconds(),1)}
                return
            self.grace={'limit':'tokens','limit_value':self.token_limit,'tokens_at_cap':hit['used'],
                        'reached_at':stamp(),'seconds':round(seconds,3),'deadline':None}
            self.grace_calls=self.last_number

    def state_extras(self):
        found={}
        if self.grace is not None:
            found['grace']={**{k:v for k,v in self.grace.items() if k!='ended'},
                            'spent_seconds':round(self.grace_used(),3)}
        if self.model_failure is not None:
            found['model_failure']=dict(self.model_failure)
        return found

    def result_extras(self, status):
        """result.json's "grace" (the cap's: its record, the seconds used of it and its outcome:
        answered, deadline, failed, time_limit, or the run's own status) and "model_failure"."""
        found={}
        if self.grace is not None:
            hit=self.limit_hit or {}
            outcome=('answered' if status=='ok' else 'time_limit' if status=='limit' and hit.get('limit')=='time'
                     else self.grace.get('ended') or ('deadline' if status=='limit' else status))
            found['grace']={**{k:v for k,v in self.grace.items() if k!='ended'},
                            'spent_seconds':round(self.grace_used(),3),'outcome':outcome}
        if self.model_failure is not None:
            found['model_failure']=dict(self.model_failure)
        return found

    def pause_stop(self, number):
        """The run's pause stops CLI call `number`, or found it ended: its journal entry (then
        state "paused", "stopped_by_pause") and its observer say so (kind, detail, at), and a
        resumed run accepts what the stop cut short when its observer accounts for every
        response before it (ending)."""
        reason=runtime.INTERRUPT.reason()
        if reason is None: return
        pause={key:reason.get(key) for key in ('kind','detail','at')}
        with self.cli_lock: observer=self.cli_observers.get(number)
        if observer is not None: observer.stopping(pause)
        with self.state_lock:
            entry=self.journal.get(number)
            if entry is not None: entry.setdefault('stopped_by_pause',pause)

    def shutdown(self):
        self.stop.set()
        with self.cli_lock: processes=list(self.cli_processes.items())
        for number,process in processes:
            if process.poll() is None: self.pause_stop(number)
            runtime.stop_process(process)
        # The processes are stopped; what is left is local (the sweep, the observer's rollout
        # reading, observer.json). A pause must keep it: a call without observer.json cannot count.
        deadline=time.monotonic()+CLI_FINISH_SECONDS
        for thread in self.cli_threads: thread.join(timeout=max(deadline-time.monotonic(),0))
        self.end_retry_wait()
        super().shutdown()

    def save_state(self, status='running', pause=None):
        # A CLI call that still ends after the pause was recorded updates its journal entry,
        # but must not turn the recorded pause back into a running episode.
        if status=='paused': self.recorded_pause=pause
        elif status=='running' and self.recorded_pause:
            status,pause='paused',self.recorded_pause
        super().save_state(status,pause)

    def ending(self):
        # A failed model request stopped the run (runner.restart_on_model_failure): the step
        # starts it again from scratch, whatever else came of it.
        if self.model_failure is not None:
            return 'model_failure',self.failure_words()
        # Unlike a callback result, candidate completion can race an independently
        # observed CLI's last usage notification. Recheck after shutdown has joined it. (A run in
        # its cap's grace is past the cap already: reach_cap.)
        if self.token_limit and self.limit_hit is None and self.grace is None:
            total=round(sum(self.spent.values()),1)
            if total>=self.token_limit:
                self.limit_hit={'limit':'tokens','limit_value':self.token_limit,'used':total}
        if self.limit_hit:
            words='time' if self.limit_hit['limit']=='time' else 'token'
            return 'limit',f'Whole-problem {words} limit exceeded'
        if runtime.INTERRUPT.is_set():
            return 'paused',(runtime.INTERRUPT.reason() or {}).get('detail','')
        status,error=self.harness_ending()
        if self.grace is not None and (status=='candidate_error' or (
                status=='discarded' and str(error).startswith('provider:'))):
            # The cap's grace ended without an answer (the harness failed or gave none, or its
            # last turn failed for the provider's sake): the run is at its cap, as at the deadline.
            self.grace['ended']='failed'
            self.limit_hit={'limit':'tokens','limit_value':self.token_limit,
                            'used':round(sum(self.spent.values()),1)}
            return 'limit',f'Whole-problem token limit exceeded; its grace ended without an answer ({error})'
        return status,error

    def harness_ending(self):
        """How the run ended when the harness ended it (ending: no limit, pause or model failure)."""
        if self.cli_errors: return 'candidate_error','; '.join(self.cli_errors)
        # A run that fails for a reason that is not the harness's is discarded (the user's rule,
        # 2026-10-16): left out of every average, counted apart; it scores nothing and costs
        # nothing. Only what is clearly not the candidate's: the evaluator's own telemetry, a run
        # that ended in a turn Codex gave up on for a provider error (provider_ended: nothing
        # completed after it), and (below) a measurement the evaluator cannot certify. A harness
        # that crashes, breaks the policy or returns no answer stays a candidate_error.
        if self.cli_failures: return 'discarded','evaluator: '+'; '.join(self.cli_failures)
        status,error=super().ending()
        uncertain=self.uncertainty()
        if status=='candidate_error':
            if uncertain!='harness' and self.provider_ended():
                return 'discarded',('provider: the run ended in a turn Codex gave up on for a provider '
                                    f'error, then the harness failed ({error})')
            return status,error
        if status=='ok' and not self.journal:
            return 'candidate_error','No independently observed Codex CLI call; unmetered answers are not accepted'
        if status=='ok':
            # Every CLI's observer must certify its coverage. One that a pause cut short counts
            # only after a pause this episode recorded and went on from (restore: resumed). An
            # uncertainty that is not all the evaluator's own is the harness's failure, so that no
            # harness can make its expensive runs vanish. One that is (uncertainty "evaluator")
            # leaves the run answered: the judge sees its answer, its token profile says the
            # measurement is uncertain, and the evaluation discards it if it passes (a wrong
            # answer still scores 0 at the cap).
            if uncertain=='harness':
                return 'candidate_error','Codex CLI usage coverage is incomplete; all observed usage is retained'
            if uncertain=='pause':
                return 'discarded','measurement: a pause this episode did not record stopped a CLI call'
            if not any(runtime.count((entry.get('usage') or {}).get(key))
                       for entry in self.journal.values() for key in runtime.TOKEN_KEYS):
                return 'candidate_error',('No independently observed paid Codex CLI call; '
                                          'unmetered answers are not accepted')
        return status,error
