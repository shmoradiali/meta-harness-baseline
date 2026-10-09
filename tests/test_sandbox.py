"""The OS sandboxes for real: `codex sandbox` around harness code, and the permission profiles
runtime.codex_once builds for each kind of session, rendered by `codex debug prompt-input`.
Neither makes a model call.

Skipped when codex is not on PATH (or on Windows). The folders live under ROOT/runs/, inside the
home directory: macOS lets every process read and write /private/tmp, so a test there would
prove nothing.
"""

import json
import os
import shutil
import socket
import subprocess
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

    def built_command(self, name, session, work):
        """The command runtime.codex_once builds for a real gpt-6-astra call; nothing is
        executed."""
        captured = {}

        def execute(command, directory, **kwargs):
            captured["command"] = command
            (directory / "stdout.jsonl").write_text("")
            raise runtime.InfrastructureError("not run")

        model = {**codex_student(), "command": ["codex"], "model": "gpt-6-astra"}
        with (
            patch.object(runtime, "execute", side_effect=execute),
            self.assertRaises(runtime.InfrastructureError),
        ):
            runtime.codex_once(model, "Task", self.root / "calls" / name, work, session)
        return captured["command"]


if __name__ == "__main__":
    unittest.main()
