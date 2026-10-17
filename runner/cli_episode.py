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
from pathlib import Path

import runtime
import goal
import cli_environment
from cli_policy import FixedPolicy, DISABLE_ONLY_FEATURES, FILE_SETTINGS, VALUE_FLAGS, _leaves
from cli_observer import Observer

CLI_FINISH_SECONDS = 300  # shutdown: how long stopped CLI calls may take to write their records
# The observer's uncertainty that is the evaluator's or Codex's own, never the harness's: its
# records of the requests (the session file missing, unreadable or behind the live total, a
# request without identity or owner). A run whose only uncertainty is these is discarded; any
# other (an interrupted, unfinished or refused turn, a stopped CLI, an unanswered request, no
# paid work, another model or effort, a malformed message) is the harness's failure, so that no
# harness can make its expensive runs vanish (CliEpisode.ending).
# Codex's own names (codexErrorInfo) of a provider or network failure: a failed run counts as
# discarded only after one of these (CliEpisode.provider_failed), never after a bare message.
PROVIDER_ERRORS = frozenset({'responseStreamDisconnected', 'responseStreamConnectionFailed',
                             'httpConnectionFailed', 'internalServerError', 'serverOverloaded',
                             'responseTooManyFailedAttempts'})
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

BOOT = r'''import contextlib,json,os,runpy,sys,traceback
settings=json.loads(__SETTINGS__)
os.environ.pop('CODEX_HOME',None)
print(json.dumps({"type":"ready","pid":os.getpid()}),flush=True)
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
print(json.dumps(result),flush=True)
os._exit(0)
'''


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
        self.cli_environment=cli_environment.resolve(self.model)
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
        self.request_root = self.work / '.mh-cli-requests'
        # Old transport requests are never replayed; the candidate owns checkpoint recovery.
        if self.request_root.is_symlink():
            self.request_root.unlink()
        elif self.request_root.exists():
            shutil.rmtree(self.request_root)
        self.request_root.mkdir()
        self.response_root = self.episode / 'cli-responses'
        self.response_root.mkdir(exist_ok=True)
        self.home = self.episode / 'codex-home'
        self.cli_environment.install_home(self.home,self.work)
        binary = self.episode / 'cli-bin'
        binary.mkdir(exist_ok=True)
        python = os.path.realpath(getattr(sys, '_base_executable', None) or sys.executable)
        (binary / 'codex').write_text(SHIM.replace('__PYTHON__', python), encoding='utf-8')
        (binary / 'codex').chmod(0o755)
        parameters = self.policy.public_parameters()
        runtime.write_json(self.directory / 'fixed-model.json', parameters)
        output = self.work / 'ANSWER.md'
        # A previous finished file is not evidence that this invocation has finished.
        if output.is_file() or output.is_symlink(): output.unlink()
        # Exactly four arguments: sub-agents and thread counts are the harness's own choice.
        arguments = ['--problem', str(self.work / 'problem.md'), '--output', str(output),
                     '--model', parameters['model'], '--reasoning-effort', parameters['reasoning_effort']]
        settings = {'source': str(self.episode / 'bundle' / self.source.name),
                    'argv': arguments, 'output': str(output)}
        (self.episode / 'boot.py').write_text(BOOT.replace('__SETTINGS__', repr(json.dumps(settings))), encoding='utf-8')

    def launch(self):
        # Keep Episode's resource tracking and controller protocol; only its boot/environment
        # and harness sandbox grants differ. No callback is injected into the candidate.
        # Do not monkeypatch globals: this launch is independent of simultaneous episodes.
        boot = self.episode / 'boot.py'
        source = self.episode / 'bundle' / self.source.name
        python = os.path.realpath(getattr(sys, '_base_executable', None) or sys.executable)
        command = [python, '-I', '-B', '-X', 'utf8', str(boot)]
        if self.sandbox:
            executable = self.sandbox_command[0]
            access = runtime.Access(read=(source.parent, boot, self.episode/'cli-bin', self.response_root),
                                    write=(self.work,), temp=self.temp, network=self.network)
            profile = runtime.profile_arguments('mh_harness',runtime.profile_entries(access,executable=executable),
                                                self.network)
            command = [*self.sandbox_command,'sandbox','-P','mh_harness','-C',str(self.work),*profile,'--',*command]
        self.harness_tag = runtime.new_tag()
        runtime.write_json(self.directory/'launch.json',{'command':command,'cwd':str(self.work),
            'episode':str(self.episode),'sandbox':'codex' if self.sandbox else 'none',
            'interface':'codex-cli-v1','fixed_parameters':self.policy.public_parameters(),
            'agent_defaults':self.policy.agent_settings(),
            'students':[self.recorded_model()],'tag':self.harness_tag})
        self.launched_at = time.monotonic()
        self.save_due = self.launched_at + runtime.STATE_EVERY
        self.first_launch = self.first_launch or time.time()
        environment = runtime.child_environment()
        # The native sandbox launcher itself must not load the user's full config.
        # BOOT removes this path again before executing candidate Python.
        environment['CODEX_HOME']=str(self.home)
        environment.update(PATH=str(self.episode/'cli-bin')+os.pathsep+environment.get('PATH',''),
            TMPDIR=str(self.temp),MH_CLI_REQUESTS=str(self.request_root),MH_CLI_RESPONSES=str(self.response_root),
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

    def receive(self, line):
        # Legacy RPC is deliberately unavailable, even if a candidate writes it to stdout.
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
            request=json.loads(safe_read(input_folder/'request.json',self.work))
            policy=FixedPolicy(self.model,self.parallel or 1)
            argv=policy.validate_argv(request['argv'],Path(request['cwd']),self.work)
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
            self.cli_environment.ensure_untrusted(self.home,cwd)
            environment={**self.cli_environment.for_home(self.home),'TMPDIR':str(self.temp),
                **runtime.process_tags(episode=self.directory,call=runtime.new_tag())}
            argv,outputs=self.snapshot_argv(argv,cwd,directory)
            command,settings=self.command(argv,cwd,directory,transport=transport)
            runtime.write_json(directory/'request.json',{'kind':'base_model','model':self.recorded_model(),
                'backend':'codex','transport':transport,'candidate_argv':argv,'applied_settings':settings,
                'interface':'codex-cli-v1','fixed_parameters':policy.public_parameters(),
                'agent_settings':policy.agent_settings()})
            route=self.cli_environment.route()  # the provider and base URL, never a key
            runtime.write_json(directory/'launch.json',{'command':command,'cwd':str(cwd),'tag':environment.get('MH_CALL'),
                'route':route})
            observer=Observer(directory,self.model,self.home,time.time(),
                              on_usage=lambda u:self.add_usage(number,u),transport=transport)
            with self.cli_lock: self.cli_observers[number]=observer
            if transport=='exec' and policy.subcommand=='resume':
                observer.register_resume(policy.session_id)
            process=subprocess.Popen(command,cwd=cwd,env=environment,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,start_new_session=os.name!='nt',bufsize=0)
            with self.cli_lock: self.cli_processes[number]=process
            self.model_started(process,[])
            self.observed_calls+=1
            runtime.write_json(directory/'launch.json',{'command':command,'cwd':str(cwd),'pid':process.pid,
                'started':runtime.process_start(process.pid),'tag':environment.get('MH_CALL'),'route':route})
            errors=[]
            pending={};rpc_lock=threading.RLock();root_session=RootSession()
            def feed():
                position=0;buffer=b''
                try:
                    while process.poll() is None and not self.stop.is_set():
                        data=safe_read(input_folder/'stdin',self.work,64_000_000)
                        chunk=data[position:];position=len(data)
                        if chunk:
                            if transport=='exec': process.stdin.write(chunk);process.stdin.flush()
                            else:
                                buffer+=chunk
                                while b'\n' in buffer:
                                    line,buffer=buffer.split(b'\n',1)
                                    if not line.strip(): continue
                                    message=policy.validate_rpc(json.loads(line))
                                    with rpc_lock: root_session.request(message)
                                    rpc_cwd=policy._rpc_cwd or cwd
                                    self.cli_environment.ensure_untrusted(self.home,rpc_cwd)
                                    message=self.rpc_isolation(message,cwd=rpc_cwd,policy=policy)
                                    message=self.snapshot_rpc(message,rpc_cwd,directory)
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
                            if transport=='app-server' and 'id' in message and 'method' not in message:
                                with rpc_lock: sent=pending.pop(str(message['id']),None)
                                if sent:
                                    self.check_reply(sent,message,policy)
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
            while process.poll() is None:
                if self.stop.wait(.05) or runtime.INTERRUPT.is_set() or (input_folder/'cancel').exists():
                    self.pause_stop(number);cancelled=True;runtime.stop_process(process);break
            code=process.wait()
            for t in read_threads: t.join(timeout=5)
            if errors: raise ValueError('; '.join(errors))
            account=account_failure(error_words(directory,code))
            if account: runtime.INTERRUPT.request('usage_limit',account)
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
            if stopped:  # stopped, not failed (as a paused goal session's error.json says)
                runtime.stopped_record(directory,stopped['kind'],stopped['detail'])
            self.end_call(entry,'paused' if stopped else 'done' if code==0 else 'failed')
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
        access=runtime.Access(write=(self.work,),temp=self.temp,network=self.network)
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
        # Defaults first, candidate's non-fixed options after; immutable/security flags last.
        # Sub-agents and thread caps are the candidate's; their model and effort are not.
        defaults=[]
        for k,v in settings.items(): defaults+=['-c',f'{k}={runtime.toml_value(v)}']
        fixed_keys=('model','model_reasoning_effort','model_provider','service_tier','approval_policy',
            'features.multi_agent','features.multi_agent_v2.expose_spawn_agent_model_overrides',
            'agents.default_subagent_reasoning_effort','agents.default_subagent_model',
            *self.security_settings())
        fixed=[]
        for k in fixed_keys: fixed+=['-c',f'{k}={runtime.toml_value(settings[k])}']
        entries=runtime.profile_entries(access,executable=self.cli_environment.command[0])
        isolation=runtime.profile_arguments(runtime.BASE_PROFILE,entries,self.network)
        extras=[]
        if transport is None:
            parsed=FixedPolicy(self.model,self.parallel or 1)
            parsed.validate_argv(argv,cwd,self.work)
            transport=parsed.command
        if transport=='exec':
            given=argv[:argv.index('--')] if '--' in argv else argv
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
        head,moved,tail=split_at_subcommand(argv[:boundary])
        command=[*self.cli_environment.command,*head,*defaults,*moved,*tail,*fixed,*isolation,*extras,
                 *argv[boundary:]]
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
        return command,settings

    def recorded_model(self):
        return runtime.recorded_model({key:value for key,value in self.model.items() if key!='env'})

    def snapshot_file(self,value,cwd,directory):
        source=Path(value)
        if not source.is_absolute(): source=cwd/source
        data=safe_read(source,self.work,64_000_000)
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
                value=self.snapshot_file(value,cwd,directory)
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

    def copy_outputs(self,outputs):
        for source,target in outputs:
            if not source.is_file(): continue
            relative=Path(os.path.abspath(target)).relative_to(self.work)
            # Walk by directory descriptors; a concurrent symlink cannot redirect a write.
            fd=os.open(self.work,os.O_RDONLY|os.O_DIRECTORY)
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
        shell={'PATH':runtime.child_environment().get('PATH','/usr/bin:/bin'),
               'HOME':str(self.work),'TMPDIR':str(self.temp),'TMPPREFIX':str(Path(self.temp)/'zsh'),
               'LANG':'en_US.UTF-8'}
        for name,value in runtime.text_values(self.model.get('shell_env')).items():
            shell.setdefault(name,value)
        return {**{'features.'+key:False for key in DISABLE_ONLY_FEATURES},
            'skills.include_instructions':False,'notify':[],'mcp_servers':{},
            'include_apps_instructions':False,
            'shell_environment_policy':{'inherit':'none','set':shell}}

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
                protected={**self.security_settings(),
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
                normalized.update(cli_environment.untrusted_project(cwd or self.work))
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
    def check_reply(sent,message,policy):
        """Fail before forwarding a thread configured differently by the real server."""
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
            policy._rpc_cwd=Path(policy._path(result['cwd']))

    def provider_failed(self):
        """Whether Codex gave up on a turn of this episode's CLI calls for a provider error that
        Codex itself names (PROVIDER_ERRORS: its codexErrorInfo), not a bare message, which an
        exec event can carry whatever the cause."""
        for entry in self.journal.values():
            try: observed=json.loads((self.directory/entry['dir']/'observer.json').read_text())
            except (OSError,ValueError): continue
            for failure in (observed.get('provider_failures') or []) if isinstance(observed,dict) else []:
                if isinstance(failure,dict) and set(failure.get('codes') or ())&PROVIDER_ERRORS: return True
        return False

    def uncertainty(self):
        """What leaves a call of this episode uncertain: "harness" when one call's uncertainty is
        not all the evaluator's own (EVALUATOR_UNCERTAINTY; no observer.json), "evaluator" when
        it is, "pause" when a pause this episode did not record stopped a call that is otherwise
        certified (nothing in its records says so: the profile would count it), else None."""
        paused=[(p.get('kind'),p.get('detail'),p.get('at')) for p in self.resumed]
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
        # Unlike a callback result, candidate completion can race an independently
        # observed CLI's last usage notification. Recheck after shutdown has joined it.
        if self.token_limit and self.limit_hit is None:
            total=round(sum(self.spent.values()),1)
            if total>=self.token_limit:
                self.limit_hit={'limit':'tokens','limit_value':self.token_limit,'used':total}
        if self.limit_hit:
            words='time' if self.limit_hit['limit']=='time' else 'token'
            return 'limit',f'Whole-problem {words} limit exceeded'
        if runtime.INTERRUPT.is_set():
            return 'paused',(runtime.INTERRUPT.reason() or {}).get('detail','')
        if self.cli_errors: return 'candidate_error','; '.join(self.cli_errors)
        # A run that fails for a reason that is not the harness's is discarded (the user's rule,
        # 2026-10-16): left out of every average, counted apart; it scores nothing and costs
        # nothing. Only what is clearly not the candidate's: the evaluator's own telemetry, a turn
        # Codex gave up on for a provider error before the harness failed, and (below) a
        # measurement the evaluator cannot certify. A harness that crashes, breaks the policy or
        # returns no answer stays a candidate_error.
        if self.cli_failures: return 'discarded','evaluator: '+'; '.join(self.cli_failures)
        status,error=super().ending()
        uncertain=self.uncertainty()
        if status=='candidate_error':
            if uncertain!='harness' and self.provider_failed():
                return 'discarded',f'provider: Codex gave up on a turn for a provider error, then the harness failed ({error})'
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
