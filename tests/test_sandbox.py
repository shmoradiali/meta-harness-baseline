"""The OS sandboxes for real: `codex sandbox` around harness code, and the permission profiles
runtime.codex_once builds for each kind of session, rendered by `codex debug prompt-input`.
Neither makes a model call.

Skipped when codex is not on PATH (or on Windows). The folders live under ROOT/runs/, inside the
home directory: macOS lets every process read and write /private/tmp, so a test there would
prove nothing.
"""

import json
import os
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_runtime import ask_session, base_session, codex_student, fast_retries, overrides

import runtime

PROBE = """
import json
import os
import socket
from pathlib import Path

CHECKS = {checks!r}
PORT = {port!r}


def where(path):
    # "BUNDLE/..." names a file next to this harness.py: the episode's copy of the bundle.
    return Path(__file__).parent / path[7:] if path.startswith("BUNDLE/") else Path(path)


def attempt(action, path):
    try:
        action(where(path))
        return "allowed"
    except OSError as error:
        return type(error).__name__


def solve(problem, llm):
    results = {{}}
    for kind, action in (
        ("read", lambda path: path.read_bytes()),
        ("list", lambda path: os.listdir(path)),
        ("write", lambda path: path.write_text("x")),
    ):
        for name, path in CHECKS[kind].items():
            results[name] = attempt(action, path)
    try:
        socket.create_connection(("127.0.0.1", PORT), timeout=5).close()
        results["network"] = "allowed"
    except OSError as error:
        results["network"] = type(error).__name__
    try:
        listener = socket.socket()
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.close()
        results["listen"] = "allowed"
    except OSError as error:
        results["listen"] = type(error).__name__
    results["problem"] = Path("problem.md").read_text()
    results["secret_environment"] = os.environ.get("OPENAI_API_KEY")
    results["tags"] = sorted(name for name in os.environ if name.startswith("MH_"))
    results["tmpdir"] = os.environ.get("TMPDIR")
    import tempfile
    try:
        with tempfile.NamedTemporaryFile() as handle:
            handle.write(b"x")
            results["tempfile"] = str(Path(handle.name).parent)
    except OSError as error:
        results["tempfile"] = type(error).__name__
    Path("probe.json").write_text(json.dumps(results))
    return "probe done"
"""


@unittest.skipUnless(runtime.sandbox_available(), "needs codex on PATH (and not Windows)")
class SandboxTests(unittest.TestCase):
    def setUp(self):
        fast_retries(self)
        runs = runtime.ROOT / "runs"
        runs.mkdir(exist_ok=True)
        self.root = Path(tempfile.mkdtemp(prefix="test-sandbox-", dir=runs)).resolve()
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def folder(self, *parts):
        path = self.root.joinpath(*parts)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def test_harness_sees_only_its_problem_and_work_folder(self):
        secret = self.folder("secret") / "answer.md"
        secret.write_text("the reference answer")
        memory = self.folder("memory", "harness1")
        (memory / "rationale.md").write_text("an earlier harness")
        bundle = self.folder("memory", "harness2", "src")
        (bundle / "prompt.md").write_text("a prompt file")
        solver = self.root / "memory" / "harness2" / "problem_a" / "evaluation" / "solver-001"
        sandbox_root = self.folder("run", "sandbox")
        other = self.folder("run", "sandbox", "solver-001-other", "work") / "notes.md"
        other.write_text("another episode")
        checks = {
            "read": {
                "sibling_folder": str(secret),
                "memory_file": str(memory / "rationale.md"),
                "frozen_source": str(bundle / "harness.py"),
                "runtime_source": str(Path(runtime.__file__).resolve()),  # runner/runtime.py
                "other_episode": str(other),
                "own_prompt_file": "BUNDLE/prompt.md",
            },
            "list": {
                "memory": str(self.root / "memory"),
                "home": str(Path.home()),
                "repository": str(runtime.ROOT),
                "sandbox_root": str(sandbox_root),
                "solver_folder": str(solver.parent),
                # The machine's temp folders, which Codex would add itself (this build denies
                # them): every Claude Code session's scratch files are in /tmp/claude-<uid>.
                "slash_tmp": "/private/tmp",
                "shared_claude_temp": f"/private/tmp/claude-{os.getuid()}",
                "var_tmp": "/private/var/tmp",
            },
            "write": {
                "work_file": "out.txt",
                "next_to_harness": "BUNDLE/evil.txt",
                "outside": str(self.root / "escaped.txt"),
                "frozen_bundle": str(bundle / "evil.txt"),
                "tmp_file": f"/private/tmp/mh-sandbox-test-{os.getpid()}.txt",
            },
        }
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen()
        self.addCleanup(server.close)
        source = PROBE.format(checks=checks, port=server.getsockname()[1])
        (bundle / "harness.py").write_text(source)
        with patch.dict(os.environ, {"OPENAI_API_KEY": "sk-test-not-a-key"}):
            result = runtime.run_harness(
                bundle / "harness.py",
                "Prove the sandbox holds.",
                [codex_student()],
                {"problem_timeout_seconds": 120, "max_parallel_calls": 1},
                solver,
                sandbox_root=sandbox_root,
            )
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["sandbox"], "codex")
        probe = json.loads((solver / "work" / "probe.json").read_text())
        for name in [*checks["read"], *checks["list"], *checks["write"]]:
            expected = "allowed" if name in ("work_file", "own_prompt_file") else "PermissionError"
            with self.subTest(check=name):
                self.assertEqual(probe[name], expected)
        self.assertEqual(probe["network"], "PermissionError")
        self.assertEqual(probe["listen"], "PermissionError")
        # A connection would wait in the listen backlog even though nobody called accept().
        server.setblocking(False)
        with self.assertRaises(BlockingIOError):
            server.accept()
        self.assertEqual(probe["problem"], "Prove the sandbox holds.")
        self.assertIsNone(probe["secret_environment"])
        self.assertFalse(Path(f"/private/tmp/mh-sandbox-test-{os.getpid()}.txt").exists())
        # Its temp folder of its own (TMPDIR): the episode's tmp/, next to work/, writable.
        launch = runtime.read_json(solver / "launch.json")
        temp = str(Path(launch["episode"]) / "tmp")
        self.assertEqual((probe["tmpdir"], probe["tempfile"]), (temp, temp))
        self.assertEqual(probe["tags"], ["MH_CALL", "MH_EPISODE"])  # MH_RUN only in a run
        self.assertEqual((solver / "work" / "out.txt").read_text(), "x")
        self.assertFalse((bundle / "evil.txt").exists())
        self.assertFalse((self.root / "escaped.txt").exists())
        self.assertEqual(sorted(p.name for p in sandbox_root.iterdir()), ["solver-001-other"])

    def test_a_harness_that_cannot_start_is_an_infrastructure_error(self):
        # A profile that withholds the bootstrap: the interpreter starts but cannot run it.
        bundle = self.folder("src")
        (bundle / "harness.py").write_text("def solve(problem, llm):\n    return 'x'\n")
        entries = runtime.profile_entries

        def without_boot(access, **options):
            table = entries(access, **options)
            return {path: mode for path, mode in table.items() if not path.endswith("boot.py")}

        with patch.object(runtime, "profile_entries", side_effect=without_boot):
            result = runtime.run_harness(
                bundle / "harness.py",
                "P",
                [codex_student()],
                {"problem_timeout_seconds": 60, "max_parallel_calls": 1},
                self.root / "solver-001",
                sandbox_root=self.folder("sandbox"),
            )
        self.assertEqual(result["status"], "infrastructure_error")
        self.assertIn("did not start", result["error"])
        log = (self.root / "solver-001" / "harness.log").read_text()
        self.assertIn("Operation not permitted", log)

    def test_codex_accepts_each_sessions_profile(self):
        """The exact -c flags runtime.codex_once builds, rendered without a model call."""
        rounds, answers, jobs = (self.folder(name) for name in ("rounds", "answers", "jobs"))
        papers, work = self.folder("papers"), self.folder("work")
        cases = {
            "base_model": (base_session(work), "write"),
            # steps.proposal: the rounds, the problems, the answers and the papers, read-only.
            "proposer": (
                ask_session(
                    "proposer",
                    tools=True,
                    access=runtime.Access(read=(rounds, answers, jobs, papers), network=True),
                ),
                "write",
            ),
            "judge": (ask_session("judge"), "read"),
        }
        for role, (session, workspace) in cases.items():
            with self.subTest(session=role):
                command = self.built_command(role, session, work)
                flags = [command[i + 1] for i, a in enumerate(command[:-1]) if a == "-c"]
                arguments = [part for flag in flags for part in ("-c", flag)]
                rendered = subprocess.run(
                    [shutil.which("codex"), "debug", "prompt-input", *arguments, "hello"],
                    cwd=work,
                    capture_output=True,
                    text=True,
                    timeout=120,
                    check=False,
                )
                self.assertEqual(rendered.returncode, 0, rendered.stderr)
                texts = [
                    part.get("text", "")
                    for item in json.loads(rendered.stdout)
                    for part in item.get("content", [])
                ]
                context = next(t for t in texts if "<permission_profile" in t)
                self.assertIn(
                    '<permission_profile type="managed"><file_system type="restricted">', context
                )
                self.assertIn('<entry access="read"><special>:minimal</special></entry>', context)
                name = "mh_base_model" if role == "base_model" else f"mh_{role}"
                table = overrides(command)[f"permissions.{name}.filesystem"]
                for path, mode in table.items():
                    if not path.startswith(":"):
                        extra = ' escalatable="false"' if mode == "deny" else ""
                        self.assertIn(
                            f'<entry access="{mode}"{extra}><path>{path}</path></entry>', context
                        )
                # Every profile denies the machine's temp folders (this build): Codex adds them to
                # one that writes nothing (the judge's) too.
                for special in (":slash_tmp", ":tmpdir"):
                    self.assertIn(f'<entry access="deny" escalatable="false"><special>'
                                  f'{special}</special></entry>', context)
                self.assertIn(f'<entry access="{workspace}"><path>{work}</path></entry>', context)
                self.assertIn(f"<workspace_roots><root>{work}</root></workspace_roots>", context)
                permissions = next(t for t in texts if "<permissions instructions>" in t)
                network = "enabled" if role == "proposer" else "restricted"
                self.assertIn(f"Network access is {network}.", permissions)
                if role == "judge":
                    self.assertIn("`sandbox_mode` is `read-only`", permissions)

    def test_the_cli_transports_profile_gives_the_base_model_a_shell(self):
        """cli_episode.CliEpisode.command(), for exec and app-server: the CLI itself in no outer
        sandbox (macOS refuses a nested sandbox_apply), and its inner profile applied by `codex
        sandbox` from this unsandboxed process, as Codex applies it to each command of the model:
        Python runs, the working and temp folders are written and nothing else, nothing outside
        is read, and there is no network."""
        import cli_episode

        native = native_codex()
        if native is None:
            self.skipTest("no native Codex executable")
        source = self.folder("bundle") / "harness.py"
        source.write_text('HARNESS_API = "codex-cli-v1"\n')
        model = {**codex_student(), "command": [native]}
        episode = cli_episode.CliEpisode(source, "P", [model], {}, self.root / "solver-001",
                                         sandbox_root=self.folder("sandbox"), sandbox=False)
        # Only what command() reads (no prepare(): no authentication file is copied).
        episode.work = self.folder("sandbox", "solver-001-x", "work")
        episode.temp = self.folder("sandbox", "solver-001-x", "tmp")
        found = {}
        for transport, argv in (("exec", ["exec", "-"]),
                                ("app-server", ["app-server", "--stdio"])):
            command, settings = episode.command(argv, episode.work, self.folder("call"),
                                                transport=transport)
            self.assertEqual(command[0], native)
            self.assertNotIn("sandbox", command)
            self.assertNotIn("mh_cli_transport", " ".join(command))
            found[transport] = profile_flags(command, runtime.BASE_PROFILE)
        self.assertEqual(found["exec"], found["app-server"])
        self.assertIn('default_permissions="mh_base_model"', found["exec"])
        shell = settings["shell_environment_policy"]["set"]  # the model's commands' environment
        secret = self.root / "secret.txt"
        secret.write_text("not for the model")
        writes = {"work": episode.work / "ok.txt", "temp": episode.temp / "t.txt",
                  "outside": self.root / "escaped.txt"}
        result = self.sandboxed(native, runtime.BASE_PROFILE, episode.work, found["exec"], shell,
                                writes=writes, reads={"outside": secret})
        self.assertEqual(result, {"python": "42", "write_work": "allowed",
                                  "write_temp": "allowed", "write_outside": "denied",
                                  "read_outside": "denied", "network": "denied"})
        self.assertEqual((episode.work / "ok.txt").read_text(), "x\n")
        self.assertFalse((self.root / "escaped.txt").exists())

    def test_the_models_commands_cannot_reach_the_harness_only_folder(self):
        """The episode's io/ (the problem, the output, the harness's checkpoint) beside its work
        folder: the model's command profile (the inner profile, as Codex applies it to each command
        of the model) neither reads nor writes it, whether the commands see the host's paths or,
        under work_mount, run in the namespace where the work folder is /work (and the host's
        top-level folders are bound); they write /work and /tmp. The harness's own profile
        (mh_harness) writes it."""
        import cli_episode

        native = native_codex()
        if native is None:
            self.skipTest("no native Codex executable")
        source = self.folder("bundle") / "harness.py"
        source.write_text('HARNESS_API = "codex-cli-v1"\n')
        for mount in (None, "/work"):
            with self.subTest(work_mount=mount):
                if mount and not (sys.platform == "linux" and shutil.which("bwrap")):
                    self.skipTest("work_mount needs Linux and bubblewrap")
                name = f"solver-{'mounted' if mount else 'plain'}"
                model = {**codex_student(), "command": [native], **({"work_mount": mount} if mount else {})}
                episode = cli_episode.CliEpisode(source, "P", [model], {}, self.root / name,
                                                 sandbox_root=self.folder("sandbox"), sandbox=False)
                # Only what command() and mounted_command() read (no prepare(): no login is copied).
                base = self.folder("sandbox", f"{name}-x")
                episode.episode, episode.work = base, self.folder("sandbox", f"{name}-x", "work")
                episode.io, episode.temp = self.folder(base, "io"), self.folder(base, "tmp")
                episode.home = self.folder(base, "codex-home")
                (episode.io / "problem.md").write_text("the problem, for the harness alone")
                command, settings = episode.command(["exec", "-"], episode.work, self.folder("call", name),
                                                    transport="exec")
                flags = profile_flags(command, runtime.BASE_PROFILE)
                shell = settings["shell_environment_policy"]["set"]
                work = mount or str(episode.work)
                lines = [f"cat {shlex.quote(str(episode.io / 'problem.md'))} >/dev/null 2>&1"
                         " && echo read_io=allowed || echo read_io=denied",
                         f"ls {shlex.quote(str(episode.io))} >/dev/null 2>&1"
                         " && echo list_io=allowed || echo list_io=denied",
                         f"echo x > {shlex.quote(str(episode.io / 'ANSWER.md'))} 2>/dev/null"
                         " && echo write_io=allowed || echo write_io=denied",
                         f"echo x > {shlex.quote(work + '/ok.txt')} 2>/dev/null"
                         " && echo write_work=allowed || echo write_work=denied",
                         "echo x > /tmp/t.txt 2>/dev/null && echo write_tmp=allowed || echo write_tmp=denied"
                         if mount else f"echo x > {shlex.quote(str(episode.temp / 't.txt'))} 2>/dev/null"
                         " && echo write_tmp=allowed || echo write_tmp=denied"]
                inner = [native, "sandbox", "-P", runtime.BASE_PROFILE, "-C", work, *flags, "--",
                         "/bin/sh", "-c", "\n".join(lines)]
                if mount:
                    inner = episode.mounted_command(inner, episode.work)
                environment = {**shell, "CODEX_HOME": str(self.folder(base, "empty-home"))}
                if mount:  # the namespace's own Codex home, as cli_call gives it
                    environment["CODEX_HOME"] = cli_episode.CODEX_HOME_MOUNT
                    environment["PATH"] = os.environ.get("PATH", "/usr/bin:/bin")
                done = subprocess.run(inner, cwd=episode.work, env=environment, capture_output=True,
                                      text=True, timeout=120, check=False)
                self.assertEqual(done.returncode, 0, done.stderr)
                found = dict(line.split("=", 1) for line in done.stdout.splitlines() if "=" in line)
                self.assertEqual(found, {"read_io": "denied", "list_io": "denied", "write_io": "denied",
                                         "write_work": "allowed", "write_tmp": "allowed"}, done.stderr)
                self.assertFalse((episode.io / "ANSWER.md").exists())
                self.assertEqual((episode.work / "ok.txt").read_text(), "x\n")
                # The model's profile grants nothing that holds the folder; the harness's writes it.
                granted = [key for key in episode.base_entries() if not key.startswith(":")]
                self.assertFalse([key for key in granted if Path(key) == episode.io or Path(key) in episode.io.parents])
        access = runtime.Access(read=(source.parent,), write=(episode.work, episode.io), temp=episode.temp)
        harness = runtime.profile_entries(access, executable=native)
        self.assertEqual(harness[str(episode.io)], "write")

    def test_a_codex_judge_with_tools_has_a_shell_without_network_or_the_runs_records(self):
        """The cost-opt judge as the user chose it from round 2 (an inner, private ask step of a
        Codex model, tools: true, network: false, no reads or writes): steps.ask's Session, the
        profile runtime.codex_once builds for it, applied by `codex sandbox`. Its shell runs
        Python and writes its working folder and its temp folder; it reads none of the run's
        records (the proofs, the solvers' folders, the other judges' records), the answers, the
        problems or the workflow file, and it has no network. No model is called."""
        import engine
        import steps
        import workflow

        native = native_codex()
        if native is None:
            self.skipTest("no native Codex executable")
        run, answers, jobs = (self.folder(name) for name in ("runs/costopt", "answers", "jobs"))
        (answers / "a.md").write_text("the reference answer")
        (jobs / "a.md").write_text("Prove it.")
        item = self.folder("runs/costopt/rounds/01/evaluation/problem_a-c1")
        (item / "solution.md").write_text("the proof")
        other = self.folder("runs/costopt/private/rounds/01/evaluation/problem_b-c1/judge-001",
                            "call-001")
        (other / "prompt.txt").write_text("another judge's prompt")
        notes = self.folder("runs/costopt/sandbox/solver-001-x/work") / "notes.md"
        notes.write_text("a solver's notes")
        path = self.folder("workflows") / "judge.yaml"
        path.write_text(JUDGE_WORKFLOW.replace("CODEX", json.dumps(native)))
        loaded, _ = workflow.load(path)
        step = loaded.steps["evaluation"]["do"][0]
        place = engine.Place(folder=steps.private_path(run, item),
                             marker=item.parent / f"{item.name}.json", private=True, round=1,
                             visit=1)
        context = steps.Context(workflow=loaded, flow="search", records=run, place=place,
                                names={}, outputs={}, item={"id": "a-c1"}, item_name="problem",
                                item_folder=item, item_id="a-c1")
        captured = {}

        def ask_call(model, prompt, call, workspace, session, **options):
            captured.update(model=model, workspace=Path(workspace), session=session)
            return {"text": "fine", "session_id": None, "warnings": {}, "usage": []}

        with patch.object(runtime, "ask_call", side_effect=ask_call):
            steps.ask(step, context)
        session, workspace = captured["session"], captured["workspace"]
        self.assertEqual(workspace, steps.private_path(run, item) / "judge-001" / "workspace")
        self.assertEqual((session.tools, session.profile), (True, "mh_judge"))
        access = session.access
        self.assertEqual((access.read, access.write, access.network), ((), (), False))
        temp = Path(access.temp)
        self.assertEqual(temp.parent, Path(os.path.realpath("/tmp")))  # the session's own
        command = self.built_command("judge", session, workspace, model=captured["model"])
        settings = overrides(command)
        self.assertIs(settings["features.shell_tool"], True)
        self.assertIs(settings["shell_environment_policy.ignore_default_excludes"], False)
        self.assertEqual(settings["web_search"], "live")  # the model's hosted search, no shell's
        self.assertFalse([key for key in settings if key.startswith("permissions.mh_judge.net")])
        table = settings["permissions.mh_judge.filesystem"]
        self.assertEqual(table[":workspace_roots"], {".": "write"})
        flags = profile_flags(command, "mh_judge")
        temp.mkdir(exist_ok=True)  # codex_once makes it before a call and removes it after
        self.addCleanup(shutil.rmtree, temp, ignore_errors=True)
        environment = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "en_US.UTF-8",
                       "HOME": str(Path.home()), "TMPDIR": str(temp)}
        writes = {"workspace": workspace / "check.py", "temp": temp / "t.txt",
                  "records": run / "escaped.txt"}
        reads = {"proof": item / "solution.md", "other_judge": other / "prompt.txt",
                 "solver_work": notes, "answers": answers / "a.md", "problems": jobs / "a.md",
                 "workflow": path, "inputs": workspace / "inputs.json"}
        result = self.sandboxed(native, "mh_judge", workspace, flags, environment, writes=writes,
                                reads=reads)
        self.assertEqual(result, {"python": "42", "write_workspace": "allowed",
                                  "write_temp": "allowed", "write_records": "denied",
                                  "read_proof": "denied", "read_other_judge": "denied",
                                  "read_solver_work": "denied", "read_answers": "denied",
                                  "read_problems": "denied", "read_workflow": "denied",
                                  "read_inputs": "allowed", "network": "denied"})
        self.assertFalse((run / "escaped.txt").exists())

    def test_a_codex_ask_sessions_commands_get_no_credential_of_the_codex_process(self):
        """Which variables of the Codex process reach a command of an ask session with a shell
        (a judge with tools: true): Codex 0.160.0's app-server runs `env` through command/exec
        (its own sandbox, as for a model's command) with the -c settings runtime.codex_once
        builds, from an empty Codex home, with stand-in credentials and no way out of this machine
        (a closed proxy). With runtime's default (shell_environment_policy.ignore_default_excludes
        = false) no *KEY*, *SECRET* or *TOKEN* variable does; without it every one does. No
        model is called."""
        from appserver import AppServer

        native = native_codex()
        if native is None:
            self.skipTest("no native Codex executable")
        workspace, temp = self.folder("judge", "workspace"), self.folder("judge", "tmp")
        session = ask_session("judge", tools=True, access=runtime.Access(temp=str(temp)))
        model = {**codex_student(), "command": [native], "model": "gpt-6-astra"}
        command = self.built_command("judge", session, workspace, model=model)
        values = [command[i + 1] for i, argument in enumerate(command[:-1]) if argument == "-c"]
        default = "shell_environment_policy.ignore_default_excludes=false"
        self.assertIn(default, values)
        temp.mkdir(exist_ok=True)  # codex_once makes it before a call and removes it after
        closed = "http://127.0.0.1:9"
        environment = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "en_US.UTF-8",
                       "HOME": str(Path.home()), "TMPDIR": str(temp),
                       "CODEX_HOME": str(self.folder("codex-home")),
                       "HTTPS_PROXY": closed, "HTTP_PROXY": closed, "ALL_PROXY": closed,
                       "NO_PROXY": "127.0.0.1,localhost", "OPENAI_API_KEY": "sk-test-not-a-key",
                       "MH_TEST_TOKEN": "1", "MH_TEST_SECRET": "1", "MH_TEST_PLAIN": "1"}
        seen = {}
        for name, flags in (("default", values), ("without", [v for v in values if v != default])):
            server = AppServer([native, *[part for v in flags for part in ("-c", v)], "app-server",
                                "--stdio"], cwd=workspace, env=environment)
            try:
                server.request("initialize", {"clientInfo": {"name": "mh-test", "version": "1"},
                                              "capabilities": {"experimentalApi": True}},
                               timeout=60)
                server.notify("initialized")
                result = server.request("command/exec", {
                    "command": ["/bin/sh", "-c", "env | cut -d= -f1"], "cwd": str(workspace),
                    "timeoutMs": 30000}, timeout=90)
            finally:
                server.close()
            self.assertEqual(result.get("exitCode"), 0, result)
            seen[name] = set((result.get("stdout") or "").split())
        secrets = {"OPENAI_API_KEY", "MH_TEST_TOKEN", "MH_TEST_SECRET"}
        self.assertEqual((secrets & seen["default"], "MH_TEST_PLAIN" in seen["default"]),
                         (set(), True))
        self.assertEqual(secrets & seen["without"], secrets)  # what Codex passes on otherwise

    def sandboxed(self, native, profile, cwd, flags, environment, writes=(), reads=()):
        """A /bin/sh under `codex sandbox -P profile` with these -c flags (from this unsandboxed
        process): Python's answer, then allowed or denied for each write and read, and for a
        connection to a local listener (offline: no host outside this machine is tried)."""
        server = socket.socket()
        server.bind(("127.0.0.1", 0))
        server.listen()
        self.addCleanup(server.close)
        python = shlex.quote(os.path.realpath(getattr(sys, "_base_executable", None)
                                              or sys.executable))
        lines = [f'v=$({python} -c "print(6*7)" 2>&1); echo "python=$v"']
        for name, path in dict(writes).items():
            lines.append(f"echo x > {shlex.quote(str(path))} 2>/dev/null"
                         f" && echo write_{name}=allowed || echo write_{name}=denied")
        for name, path in dict(reads).items():
            lines.append(f"cat {shlex.quote(str(path))} >/dev/null 2>&1"
                         f" && echo read_{name}=allowed || echo read_{name}=denied")
        port = server.getsockname()[1]
        connect = f"import socket; socket.create_connection(('127.0.0.1', {port}), 5)"
        lines.append(f"{python} -c {shlex.quote(connect)} 2>/dev/null"
                     " && echo network=allowed || echo network=denied")
        home = self.folder("codex-home")  # empty: `codex sandbox` reads no user configuration
        result = subprocess.run(
            [native, "sandbox", "-P", profile, "-C", str(cwd), *flags, "--", "/bin/sh", "-c",
             "\n".join(lines)],
            cwd=cwd, env={**environment, "CODEX_HOME": str(home)}, capture_output=True,
            text=True, timeout=120, check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)

    def built_command(self, name, session, work, model=None):
        """The command runtime.codex_once builds for a real gpt-6-astra call (or `model`'s);
        nothing is executed."""
        captured = {}

        def execute(command, directory, **kwargs):
            captured["command"] = command
            (directory / "stdout.jsonl").write_text("")
            raise runtime.InfrastructureError("not run")

        model = model or {**codex_student(), "command": ["codex"], "model": "gpt-6-astra"}
        with (
            patch.object(runtime, "execute", side_effect=execute),
            self.assertRaises(runtime.InfrastructureError),
        ):
            runtime.codex_once(model, "Task", self.root / "calls" / name, work, session)
        return captured["command"]


def native_codex():
    """The native Codex executable, as cli_environment accepts it: `codex` on PATH, the standalone
    install's current version, or the target of a recognized routing wrapper; None without one."""
    import cli_environment

    standalone = Path.home() / ".codex" / "packages" / "standalone" / "current" / "bin" / "codex"
    for path in (shutil.which("codex"), standalone):
        if path and cli_environment._native(os.path.realpath(path)):
            return os.path.realpath(path)
    try:
        return cli_environment.resolve({"command": ["codex"]}).command[0]
    except ValueError:
        return None


def profile_flags(command, profile):
    """The -c flags of a command that define permission profile `profile` and select it."""
    values = [command[i + 1] for i, argument in enumerate(command[:-1]) if argument == "-c"]
    return [part for value in values
            if value.startswith((f"permissions.{profile}.", "default_permissions="))
            for part in ("-c", value)]


# The cost-opt top-ten judge (workflows/workflow.costopt-top10.yaml) with the user's round-2
# choice, a shell without network: an inner, private ask step of a Codex model in a for_each.
JUDGE_WORKFLOW = """\
version: 2
folders:
  run: ../runs/costopt
  problems: ../jobs
  answers: ../answers
models:
  judge:
    backend: codex
    command: [CODEX]
    model: gpt-6-astra
    effort: max
    reasoning_summary: auto
    timeout_seconds: 3600
    web_search: live
flows:
  search:
    records: folders.run
    start: evaluate
    nodes:
      evaluate: {title: Evaluate, steps: [evaluation], next: end}
steps:
  evaluation:
    kind: for_each
    items: problems_in(folders.problems)
    as: problem
    do:
    - id: judge
      kind: ask
      private: true
      model: judge
      tools: true
      network: false
      prompt: '"Judge the proof."'
      resume_session: true
"""


if __name__ == "__main__":
    unittest.main()
