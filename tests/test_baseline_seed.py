"""The baseline seed (seeds/baseline/harness.py) speaks real subprocess stdio to a deterministic fake
`codex exec --json` that prints Codex 0.160.0's events: the message it sends, the flags it gives
(MathArena's minimal-context command, which the launcher's policy accepts), where Codex works (the
harness's working folder) and where the harness keeps its files (beside the output, in a folder of
its own), the answer it takes and when it publishes it, its failed attempts in a row and when it
gives up, the token cap's grace, its checkpoint and what it publishes. No model call.
seeds/baseline/request_probe.py checks the same seed against the real Codex CLI and a mock
server."""
import ast
import contextlib
from datetime import datetime, timedelta
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
import sysconfig
import tempfile
import time
import unittest
from unittest import mock

from cli_policy import FixedPolicy

ROOT = Path(__file__).resolve().parents[1]
SEED = ROOT / "seeds/baseline"
INSTRUCTIONS = "Use the available shell tools to solve the user's task."
CONTINUE = "Continue the interrupted task from where it stopped."
# A problem as the evaluator writes problem.md: outer spaces, LaTeX, non-ASCII text, a CRLF inside
# and the final line break; the message keeps every byte.
QUESTION = "  Let $f(n)=\\sum_{k\\le n}\\binom{n}{k}$ for Erdős' $n\\ge 1$.\r\nCompute $f(10)$.\n"
BOXED = "So $f(10)=1024$.\n\n\\boxed{1024}"
# The same question asking for its final answer in \boxed{} (as the answer problems do): 3
# recoveries in a row, where QUESTION (as a proof) gets 10.
ANSWER_QUESTION = QUESTION + "Put the final answer you find within \\boxed{}.\n"
# Codex 0.160.0's own words in a failed turn (turn.failed, after its own retries), as it printed
# them against a local stand-in of the provider: the provider's or the connection's failures ...
CAPACITY = "Selected model is at capacity. Please try a different model."
PROVIDER_WORDS = [
    CAPACITY,  # HTTP 503 with server_is_overloaded, or the stream's response.failed
    "We’re currently experiencing high demand, which may cause temporary errors.",  # HTTP 500
    "exceeded retry limit, last status: 429 Too Many Requests",
    "unexpected status 503 Service Unavailable: Service Unavailable, url: "
    "http://127.0.0.1:43641/v1/responses",
    "unexpected status 502 Bad Gateway: <html>Bad gateway</html>, url: "
    "http://127.0.0.1:43641/v1/responses",
    "rate limit exceeded: Rate limit reached for requests",
    "stream disconnected before completion: stream closed before response.completed",
    "stream disconnected before completion: The server had an error",
    "You’ve hit your usage limit. Visit https://chatgpt.com/codex/settings/usage to purchase more "
    "credits or try again at Jan 1st, 2030 1:00 AM.",
    # (and, in its source, these)
    "Connection failed: error sending request for url (https://chatgpt.com/backend-api/codex)",
    "Error while reading the server response: error decoding response body, request id: req_1",
    "request timed out",
    "Flex capacity unavailable.",
]
# ... and other failures.
CONTEXT = ("Codex ran out of room in the model's context window. Start a new thread or clear "
           "earlier history before retrying.")
OTHER_WORDS = [
    CONTEXT,
    "unexpected status 401 Unauthorized: Incorrect API key provided, url: "
    "http://127.0.0.1:43641/v1/responses",
    "{\"error\": {\"message\": \"Invalid value for 'input'.\"}}",  # HTTP 400
    "unexpected status 403 Forbidden: Access denied, url: https://chatgpt.com/backend-api/codex",
    "Your access token could not be refreshed. Please log out and sign in again.",
    "internal error; agent loop died unexpectedly",
    "turn failed",
]
# The base model of the shipped design (models.base_model): the launcher pins web search off; the
# login shell, its snapshot and Codex's texts and extra tools are the harness's choice (the seed's
# own settings).
MODEL = {"backend": "codex", "model": "gpt-6-luna", "effort": "low", "fast": False,
         "sub_agents": False, "agent_threads": 1, "fixed_settings": {"web_search": "disabled"}}
# The flags and switches of MathArena's minimal-context Codex command (harness_wrapper's codex_cli
# adapter) that the seed gives besides its own.
MINIMAL = ["--ignore-user-config", "--ignore-rules", "--strict-config"]
DISABLED = ["apps", "auth_elicitation", "computer_use", "goals", "hooks", "image_generation",
            "in_app_updates", "mentions_v2", "multi_agent", "multi_agent_v2", "personality",
            "plugin_sharing", "plugins", "recommended_plugins", "remote_plugin", "shell_snapshot",
            "skill_mcp_dependency_install", "skill_search", "tool_call_mcp_elicitation",
            "tool_suggest", "view_image", "workspace_dependencies", "browser_use",
            "browser_use_external", "browser_use_full_cdp_access", "in_app_browser",
            "standalone_web_search"]
# The fake. Run N takes plan.json's entry N-1 ("UNPLANNED" answers when the plan is out). An entry
# lists items in order: ["reasoning", text], ["message", text] (an agent message), ["command",
# cmd] (a command_execution's item.started and item.completed), ["warning", text] (an error item, as
# Codex prints its warnings), ["error", text] (a top-level error event, as Codex's retries),
# ["sleep", seconds] (no event for that long); then
# `fail` (an error event and turn.failed with that text, exit 1), `die` (an error event with that
# text, then exit 1 with no turn event), else turn.completed and exit `exit` (default 0).
# `exit_at_start` exits before thread.started; `hang` waits for SIGINT (it then exits 1 without a
# turn event, as Codex ends an interrupted turn): true right after turn.started, "end" after
# turn.completed; `watch` waits after turn.completed (up to 20 s) until the harness's ANSWER.md is
# there and records it in seen-N.json; `stderr` is printed as it exits; `unsaved` keeps no rollout
# of its new session, so that resuming it fails as Codex does; `cap` plays the evaluator at the
# token cap: it writes the limit file (MH_LIMIT_FILE) with that message, then ends as a stopped
# Codex does (exit 1, no turn event). Records calls.jsonl (argv, cwd, the ANSWER.md it found at its
# start) and stdin-N.bin.
FAKE = r'''
import json, os, pathlib, signal, sys, time, uuid
root = pathlib.Path(os.environ["FAKE_ROOT"])
plan = json.loads((root / "plan.json").read_text(encoding="utf-8"))
dbpath = root / "db.json"
db = json.loads(dbpath.read_text(encoding="utf-8")) if dbpath.exists() else {"runs": 0, "sessions": []}
db["runs"] += 1
run = db["runs"]
def save(): dbpath.write_text(json.dumps(db), encoding="utf-8")
save()
argv = sys.argv[1:]
output = pathlib.Path(os.environ["FAKE_OUTPUT"])  # the harness's output, in its own folder
def found(): return output.read_text(encoding="utf-8") if output.exists() else None
(root / ("stdin-%d.bin" % run)).write_bytes(sys.stdin.buffer.read())  # `-`: the whole of stdin
with (root / "calls.jsonl").open("a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": argv, "cwd": os.getcwd(), "output": found()}) + "\n")
spec = plan[run - 1] if run <= len(plan) else {"items": [["message", "UNPLANNED"]]}
def emit(event):
    sys.stdout.write(json.dumps(event, ensure_ascii=False) + "\n")
    sys.stdout.flush()
def end(code):
    if "stderr" in spec:
        print(spec["stderr"], file=sys.stderr)
    sys.exit(code)
def hang():
    def interrupted(signum, frame):
        (root / ("interrupted-%d" % run)).write_text("SIGINT", encoding="utf-8")
        sys.exit(1)
    signal.signal(signal.SIGINT, interrupted)
    time.sleep(60)
    sys.exit(9)
if "exit_at_start" in spec:
    print("Error: the fake failed to start", file=sys.stderr)
    sys.exit(spec["exit_at_start"])
if argv[1] == "resume":
    session = argv[argv.index("--") - 1]
    if session not in db["sessions"]:
        print("Error: thread/resume failed: no rollout found for thread id " + session, file=sys.stderr)
        sys.exit(1)
else:
    session = str(uuid.UUID(int=run))
    if not spec.get("unsaved"):
        db["sessions"].append(session)
        save()
emit({"type": "thread.started", "thread_id": session})
emit({"type": "turn.started"})
if spec.get("hang") is True:
    hang()
if spec.get("cap"):
    limit = pathlib.Path(os.environ["MH_LIMIT_FILE"])
    limit.write_text(json.dumps({"limit": "tokens", "limit_value": 50, "used": 60,
                                 "grace_seconds": 300, "deadline": "2030-01-01T00:05:00+00:00",
                                 "message": spec["cap"]}), encoding="utf-8")
    for kind, text in spec.get("items", []):
        if kind == "message":
            emit({"type": "item.completed", "item": {"id": "item_0", "type": "agent_message", "text": text}})
    end(1)
number = 0
def item(kind, **fields):
    global number
    number += 1
    return {"id": "item_%d" % (number - 1), "type": kind, **fields}
for kind, text in spec.get("items", []):
    if kind == "reasoning":
        emit({"type": "item.completed", "item": item("reasoning", text=text)})
    elif kind == "message":
        emit({"type": "item.completed", "item": item("agent_message", text=text)})
    elif kind == "command":
        started = item("command_execution", command="/bin/bash -c " + json.dumps(text),
                       aggregated_output="", exit_code=None, status="in_progress")
        emit({"type": "item.started", "item": started})
        emit({"type": "item.completed", "item": {**started, "aggregated_output": "ok\n",
                                                  "exit_code": 0, "status": "completed"}})
    elif kind == "warning":
        emit({"type": "item.completed", "item": item("error", message=text)})
    elif kind == "error":
        emit({"type": "error", "message": text})
    elif kind == "sleep":
        time.sleep(text)
if spec.get("fail"):
    emit({"type": "error", "message": spec["fail"]})
    emit({"type": "turn.failed", "error": {"message": spec["fail"]}})
    end(1)
if spec.get("die"):
    emit({"type": "error", "message": spec["die"]})
    end(1)
emit({"type": "turn.completed", "usage": {"input_tokens": 1200, "cached_input_tokens": 1000,
      "cache_write_input_tokens": 0, "output_tokens": 300, "reasoning_output_tokens": 200}})
if spec.get("watch"):
    until = time.time() + 20
    while found() is None and time.time() < until:
        time.sleep(0.01)
    (root / ("seen-%d.json" % run)).write_text(json.dumps(found()), encoding="utf-8")
if spec.get("hang") == "end":
    hang()
end(spec.get("exit", 0))
'''


def answer(text, *before):
    """A plan entry: a turn that ends with this agent message (after the given items)."""
    return {"items": [["reasoning", "**Working**"], *before, ["message", text]]}


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class BaselineSeedTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.work = Path(folder.name).resolve()
        # The harness as the evaluator runs it: a copy of the seed folder elsewhere, started in the
        # model's working folder (cwd), its problem and output in a folder of its own (out).
        self.bundle = self.work / "bundle"
        shutil.copytree(SEED, self.bundle, ignore=shutil.ignore_patterns("__pycache__"))
        self.copied = self.bundle / "harness.py"
        self.out = self.work / "io"
        self.out.mkdir()
        self.cwd = self.work / "work"
        self.cwd.mkdir()
        self.limit = self.out / "limit.json"
        self.problem = self.out / "problem.md"
        self.problem.write_bytes(QUESTION.encode("utf-8"))
        self.output = self.out / "ANSWER.md"
        self.kept = self.out / ".ANSWER.md.harness"
        self.metadata = self.out / "model-catalog.json"
        self.metadata.write_text(json.dumps({"models": [{"slug": "gpt-6-luna",
            "context_window": 272000, "max_context_window": 872000,
            "effective_context_window_percent": 95}]}), encoding="utf-8")
        self.binary = self.work / "bin" / "codex"
        self.binary.parent.mkdir()
        self.binary.write_text(f"#!{sys.executable}\n" + FAKE, encoding="utf-8")
        self.binary.chmod(0o755)
        self.argv = ["--problem", str(self.problem), "--output", str(self.output),
                     "--model", "gpt-6-luna", "--reasoning-effort", "low", "--codex", str(self.binary)]
        self.harness = load(self.copied, "copied_baseline_seed")

    # --- helpers ----------------------------------------------------------------------------------
    def plan(self, *runs):
        (self.work / "plan.json").write_text(json.dumps(list(runs)), encoding="utf-8")

    def run_seed(self, environment=None, pause_at=None):
        """The seed in this process; its waits (60 seconds or more) are recorded instead of slept,
        and its clock (time.monotonic) moves on by them. `pause_at`: a SIGTERM during that wait."""
        sleeps, real_sleep, real_clock = [], time.sleep, time.monotonic

        def wait(seconds):  # the time module's sleep, which subprocess uses too
            if seconds >= self.harness.RETRY_SECONDS:
                sleeps.append(seconds)
                # (a loop that never ends fails the test, not hangs it)
                if len(sleeps) in (pause_at, 41):
                    raise KeyboardInterrupt
            else:
                real_sleep(seconds)

        def expired(signum, frame):
            raise KeyboardInterrupt

        previous = signal.signal(signal.SIGALRM, expired)
        signal.alarm(90)
        try:
            with mock.patch.dict(os.environ, {"FAKE_ROOT": str(self.work), **self.told(),
                                              **(environment or {})}), \
                    contextlib.chdir(self.cwd), \
                    mock.patch.object(self.harness.time, "sleep", side_effect=wait), \
                    mock.patch.object(self.harness.time, "monotonic",
                                      side_effect=lambda: real_clock() + sum(sleeps)), \
                    contextlib.redirect_stderr(io.StringIO()):
                result = self.harness.main(self.argv)
        finally:
            signal.alarm(0)
            signal.signal(signal.SIGALRM, previous)
        return result, sleeps

    def told(self):
        """What the evaluator gives the harness besides its arguments: the limit file's path, and
        the fake's own (the output it looks for)."""
        return {"MH_LIMIT_FILE": str(self.limit), "FAKE_OUTPUT": str(self.output),
                "MH_MODEL_CATALOG": str(self.metadata)}

    def calls(self):
        path = self.work / "calls.jsonl"
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return [json.loads(x) for x in lines]

    def stdins(self):
        return [(self.work / f"stdin-{n}.bin").read_bytes().decode("utf-8")
                for n in range(1, len(self.calls()) + 1)]

    def state(self):
        return json.loads((self.kept / "state.json").read_text(encoding="utf-8"))

    def clear(self):
        for path in (self.kept, self.output, self.limit, self.work / "db.json", self.work / "calls.jsonl",
                     *self.work.glob("stdin-*"), *self.work.glob("interrupted-*"),
                     *self.work.glob("seen-*")):
            shutil.rmtree(path) if path.is_dir() else path.unlink(missing_ok=True)

    def expected_argv(self, session=None):
        """The seed's argv after `codex`: one exec, or a resume of the session."""
        flags = ["--json", "--model", "gpt-6-luna", *MINIMAL]
        for setting in ('model_reasoning_effort="low"', 'web_search="disabled"',
                        f'model_instructions_file={json.dumps(str(self.kept / "instructions.md"))}',
                        f'model_catalog_json={json.dumps(str(self.kept / "catalog.json"))}',
                        "model_context_window=872000", "project_doc_max_bytes=0",
                        "project_doc_fallback_filenames=[]", 'personality="none"', "mcp_servers={}",
                        "agents.enabled=false", "tools.update_plan.enabled=false",
                        "skills.include_instructions=false", "skills.bundled.enabled=false",
                        "include_permissions_instructions=false",
                        "include_apps_instructions=false",
                        "include_collaboration_mode_instructions=false",
                        "include_environment_context=false",
                        "memories.use_memories=false", "memories.generate_memories=false",
                        "orchestrator.skills.enabled=false", "orchestrator.mcp.enabled=false",
                        "tools.experimental_request_user_input.enabled=false",
                        "allow_login_shell=false"):
            flags += ["-c", setting]
        flags += ["--enable", "code_mode_host", "--enable", "shell_tool", "--enable", "unified_exec"]
        for feature in DISABLED:
            flags += ["--disable", feature]
        flags.append("--skip-git-repo-check")
        if session:
            return ["exec", "resume", *flags, session, "--", "-"]
        return ["exec", *flags, "--cd", ".", "--", "-"]

    def assert_protocol(self):
        """What every call sends: the fixed flags, from the harness's working folder (the model's),
        and only what the launcher's policy accepts (Codex's files in the harness's own folder)."""
        sessions = [None]
        for call in self.calls():
            argv = call["argv"]
            self.assertEqual(call["cwd"], str(self.cwd))
            session = argv[argv.index("--") - 1] if argv[1] == "resume" else None
            self.assertEqual(argv, self.expected_argv(session))
            policy = FixedPolicy(MODEL)  # one per Codex process, as the launcher builds it
            self.assertEqual(policy.validate_argv(argv, Path(call["cwd"]), self.cwd, io=self.out), argv)
            with self.assertRaises(ValueError):  # not in the working folder alone
                FixedPolicy(MODEL).validate_argv(argv, Path(call["cwd"]), self.cwd)
            self.assertEqual((policy.command, policy.subcommand, policy.session_id),
                             ("exec", "resume" if session else None, session))
            self.assertFalse(policy.agent_settings()["agents.enabled"])
            sessions.append(session)
        self.assertEqual((self.kept / "instructions.md").read_text(encoding="utf-8"),
                         INSTRUCTIONS + "\n")
        actual = json.loads((self.kept / "catalog.json").read_text())
        self.assertEqual(actual, self.harness.model_catalog("gpt-6-luna", self.metadata))
        self.assertEqual(sorted(path.name for path in self.cwd.iterdir()), [])  # nothing of the seed

    def assert_message(self, message, seconds=43200, problem=QUESTION):
        """problem.md's bytes, then the time-limit block from the run's start."""
        block = re.fullmatch(re.escape(problem + "\n\n") + (
            r"## Time limit\n"
            r"You have at the very most (\S+) hours to finish this question, including tool use "
            r"and any continuations\.\n"
            r"This attempt started at (\S+)\. Your deadline is (\S+)\.\n"
            r"These timestamps are in UTC\. You can check the current time with `date -u`; "
            r"submit your final answer before the deadline\.\n"
            r"Exceeding the time limit counts as incorrect\.\n"), message)
        self.assertIsNotNone(block, message)
        hours, started, deadline = block.groups()
        self.assertEqual(hours, f"{seconds / 3600:g}")
        start = datetime.fromisoformat(started)
        self.assertRegex(started, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00$")
        self.assertLess(abs((datetime.now(start.tzinfo) - start).total_seconds()), 120)
        self.assertEqual(deadline, (start + timedelta(seconds=seconds)).isoformat(timespec="seconds"))

    # --- the seed itself ----------------------------------------------------------------------------
    def test_the_seed_is_a_standalone_stdlib_codex_cli_harness_with_generic_texts(self):
        self.assertEqual({p.name for p in SEED.iterdir() if p.is_file()},
                         {"harness.py", "README.md", "catalog.json", "request_probe.py"})
        tree = ast.parse((SEED / "harness.py").read_text(encoding="utf-8"))
        standard = Path(sysconfig.get_path("stdlib"))
        for node in ast.walk(tree):
            names = ([a.name.split(".")[0] for a in node.names] if isinstance(node, ast.Import) else
                     [node.module.split(".")[0]] if isinstance(node, ast.ImportFrom) else [])
            for name in names:
                origin = importlib.util.find_spec(name).origin or ""
                self.assertTrue(origin in ("built-in", "frozen") or (origin.startswith(str(standard))
                                and "site-packages" not in origin), (name, origin))
        marker = next(n.value for n in tree.body if isinstance(n, ast.Assign)
                      and any(isinstance(t, ast.Name) and t.id == "HARNESS_API" for t in n.targets))
        self.assertEqual(ast.literal_eval(marker), "codex-cli-v1")
        self.assertIn("main", {n.name for n in tree.body if isinstance(n, ast.FunctionDef)})
        # The proposer and the model read these files: no benchmark's name.
        for path in (p for p in SEED.iterdir() if p.is_file()):
            text = path.read_text(encoding="utf-8").lower()
            for name in ("matharena", "math arena", "arxivmath", "brokenarxiv", "arxiv"):
                self.assertNotIn(name, text, path.name)
        readme = (SEED / "README.md").read_text(encoding="utf-8")
        for word in ("--problem", "--output", "--model", "--reasoning-effort", "standard library",
                     "60 seconds", "3 in a row", "10 in a row", "\\boxed{}", "progress",
                     "gives up", CONTINUE, INSTRUCTIONS, "catalog.json", "MH_LIMIT_FILE",
                     "request_probe.py", "exits 1", "MH_TIME_LIMIT_SECONDS", "--ignore-user-config",
                     "--strict-config", "code_mode_host", "MH_MODEL_CATALOG", "max_context_window",
                     "outcome", "before Codex exits", "active_seconds", "recovery_limit",
                     "sessions", "include_environment_context", "once a minute",
                     "model_auto_compact_token_limit", "working folder", "grace"):
            self.assertIn(word, readme)
        self.assertEqual((self.harness.INSTRUCTIONS, self.harness.CONTINUE), (INSTRUCTIONS, CONTINUE))
        self.assertEqual((self.harness.RETRY_SECONDS, self.harness.ANSWER_RECOVERIES,
                          self.harness.RECOVERIES, self.harness.SAVE_SECONDS), (60, 3, 10, 60))
        # One flat wait after every failed attempt.
        self.assertFalse(hasattr(self.harness, "MAX_RETRY_SECONDS"))
        self.assertFalse(hasattr(self.harness.Run, "provider_wait"))

    def test_the_catalog_is_a_generic_template_adapted_to_the_selected_model(self):
        template = json.loads((SEED / "catalog.json").read_text(encoding="utf-8"))["models"][0]
        self.assertNotIn("slug", template)
        self.assertNotIn("display_name", template)
        self.assertNotIn("max_context_window", template)
        catalog = self.harness.model_catalog("gpt-6-luna", self.metadata)
        (entry,) = catalog["models"]
        levels = ["low", "medium", "high", "xhigh", "max"]
        self.assertEqual([level["effort"] for level in entry["supported_reasoning_levels"]], levels)
        self.assertEqual(entry["supported_reasoning_levels"][0],
                         {"effort": "low", "description": "Fast responses with lighter reasoning"})
        self.assertNotIn("default_reasoning_level", entry)
        expected = {
            "slug": "gpt-6-luna", "display_name": "gpt-6-luna", "shell_type": "unified_exec",
            "supports_reasoning_summary_parameter": True, "default_reasoning_summary": "auto",
            "support_verbosity": False, "default_verbosity": None, "apply_patch_tool_type": None,
            "truncation_policy": {"mode": "bytes", "limit": 10000}, "context_window": 272000,
            # 872,000 (model_context_window) takes effect: Codex clamps it to this, then uses 95 %.
            "max_context_window": 872000, "effective_context_window_percent": 95,
            "experimental_supported_tools": [], "use_responses_lite": False,
            "supports_search_tool": False, "include_skills_usage_instructions": False,
            "include_plugin_usage_instructions": False, "include_apps_usage_instructions": False,
            "model_messages": {"instructions_template": INSTRUCTIONS},
        }
        self.assertEqual({key: entry.get(key) for key in expected}, expected)
        self.assertNotIn("tool_mode", entry)  # direct tools, never code mode

    def test_changing_only_model_and_account_metadata_changes_context_without_changing_tools(self):
        # The evaluator supplies one selected account profile. Its unrelated tools/instructions
        # must not undo the seed's minimal shell contract.
        self.metadata.write_text(json.dumps({"models": [{"slug": "another-model",
            "context_window": 90000, "max_context_window": 180000,
            "effective_context_window_percent": 90,
            "supported_reasoning_levels": [{"effort": "max", "description": "Maximum"}],
            "default_reasoning_level": "max", "model_messages": {"instructions_template": "unwanted"},
            "experimental_supported_tools": ["unwanted_tool"], "shell_type": "shell_command"}]}))
        catalog = self.harness.model_catalog("another-model", self.metadata)
        (entry,) = catalog["models"]
        self.assertEqual((entry["slug"], entry["display_name"]), ("another-model", "another-model"))
        self.assertEqual(self.harness.context_window(catalog), 180000)
        self.assertEqual(entry["effective_context_window_percent"], 90)
        self.assertEqual(entry["supported_reasoning_levels"], [{"effort": "max", "description": "Maximum"}])
        self.assertEqual(entry["model_messages"], {"instructions_template": INSTRUCTIONS})
        self.assertEqual(entry["experimental_supported_tools"], [])
        self.assertEqual(entry["shell_type"], "unified_exec")
        self.argv[self.argv.index("--model") + 1] = "another-model"
        self.argv[self.argv.index("--reasoning-effort") + 1] = "max"
        self.plan(answer("model-independent answer"))
        self.assertEqual(self.run_seed(), (0, []))
        argv = self.calls()[0]["argv"]
        self.assertIn("model_context_window=180000", argv)
        self.assertIn('model_reasoning_effort="max"', argv)
        self.assertEqual(self.output.read_text(), "model-independent answer")

    def test_without_account_metadata_the_template_takes_the_requested_identity(self):
        catalog = self.harness.model_catalog("future-model", "")
        (entry,) = catalog["models"]
        self.assertEqual((entry["slug"], entry["display_name"]), ("future-model", "future-model"))
        self.assertEqual(self.harness.context_window(catalog), entry["context_window"])
        self.assertNotIn("max_context_window", entry)

    def test_the_recoveries_in_a_row_follow_what_the_problem_asks_for(self):
        # A problem that asks for its final answer in \boxed{} gets 3, any other (a proof) 10: the
        # rule separates the search's 50 problems (jobs/) and the September sample's 100 (jobs-0926/
        # and its cut/) as their names do.
        limit = self.harness.recovery_limit
        paths = [path for folder in ("jobs", "jobs-0926", "jobs-0926/cut")
                 for path in sorted((ROOT / folder).glob("*-*.md"))]
        for path in paths:
            with self.subTest(problem=path.name):
                expected = {"answer": 3, "proof": 10}[path.name.split("-")[0]]
                self.assertEqual(limit(path.read_bytes().decode("utf-8")), expected)
        self.assertEqual(len(paths), 150)
        self.assertEqual((limit(QUESTION), limit(ANSWER_QUESTION)), (10, 3))
        self.assertEqual(limit("Find $x$ and put it in $\\boxed{x}$."), 3)
        self.assertEqual(limit("Prove that the boxed region is convex."), 10)

    def test_final_answer_removes_thinking_blocks_and_strips(self):
        final = self.harness.final_answer
        for text, expected in [
            ("  \\boxed{3}\n", "\\boxed{3}"),
            ("<think>scratch</think>\n\nSo \\boxed{3}.", "So \\boxed{3}."),
            ("A <thought>x</thought> B", "A  B"),
            ("only the end</think> \\boxed{7}", "\\boxed{7}"),  # from the start to the last closing tag
            ("<think>a</think> keep <think>b</think> end", "end"),  # first opening to last closing
            ("<think>unclosed", "unclosed"),  # the rule's arithmetic with no closing tag
            ("<think>only thoughts</think>", ""), ("   ", ""),
        ]:
            with self.subTest(text=text):
                self.assertEqual(final(text), expected)

    def test_what_an_attempt_came_to_is_read_in_codexs_own_words(self):
        def came_to(events, code=1, stderr=""):
            turn = self.harness.Turn()
            for event in ({"type": "thread.started", "thread_id": "t"}, {"type": "turn.started"},
                          *events):
                turn.read(event)
            return self.harness.outcome(turn, code, stderr)

        def failed(text, *before):  # as Codex ends a turn it gave up on, then exits 1
            return [*before, {"type": "error", "message": text},
                    {"type": "turn.failed", "error": {"message": text}}]

        # Every failed turn is "failed", the provider's or not, with Codex's last word on it.
        for text in PROVIDER_WORDS + OTHER_WORDS:
            with self.subTest(text=text):
                self.assertEqual(came_to(failed(text)), ("failed", text))
        retried = {"type": "error", "message": "Reconnecting... 1/5 (stream disconnected before "
                                               "completion: idle timeout waiting for websocket)"}
        self.assertEqual(came_to(failed(OTHER_WORDS[1], retried)), ("failed", OTHER_WORDS[1]))
        # A turn that completed with no error after it but without an answer: "empty", whatever
        # came before (Codex's retries), as a benchmark's Codex harness saves an empty completion.
        self.assertEqual(came_to([retried, {"type": "error", "message": "x"}, {"type": "item.completed",
                                  "item": {"id": "i", "type": "agent_message", "text": "Hm."}},
                                  {"type": "item.started", "item": {"id": "c",
                                   "type": "command_execution", "command": "ls"}},
                                  {"type": "turn.completed"}], code=0), ("failed", "x"))
        self.assertEqual(came_to([{"type": "turn.completed"}], code=0), ("empty", None))
        # Errors no answer came after, or a nonzero exit, fail it.
        self.assertEqual(came_to([retried, {"type": "turn.completed"}], code=0),
                         ("failed", retried["message"]))
        self.assertEqual(came_to([{"type": "turn.completed"}]), ("failed", None))
        # A process that ended with no turn event: its errors, then its stderr's error lines (not
        # its warnings or tool log).
        self.assertEqual(came_to([retried]), ("failed", retried["message"]))
        for stderr, expected in [
            ("WARNING: failed to clean up stale arg0 temp dirs\n"
             "Error: stream disconnected before completion: x\n",
             ("failed", "Error: stream disconnected before completion: x")),
            ("2026-10-21T14:45:50.403Z ERROR codex_api: unexpected status 502 Bad Gateway\n",
             ("failed", "2026-10-21T14:45:50.403Z ERROR codex_api: unexpected status 502 Bad "
                        "Gateway")),
            ("ERROR codex_core::tools::router: connection failed\n", ("failed", None)),
            ("WARNING: rate limit exceeded\n", ("failed", None)),
            ("", ("failed", None)),
        ]:
            with self.subTest(stderr=stderr):
                self.assertEqual(came_to([], stderr=stderr), expected)
        self.assertEqual(came_to([], code=0, stderr="Error: stream disconnected"),
                         ("failed", None))  # exit 0 with no completed turn: stderr not read
        # An answer: answered with exit 0 and no error after it; else what came after it.
        answered = [{"type": "item.completed", "item": {"id": "item_0", "type": "reasoning",
                                                        "text": "**Working**"}},
                    {"type": "item.completed", "item": {"id": "item_1", "type": "error",
                                                        "message": "Heads up"}},
                    {"type": "item.completed", "item": {"id": "item_2", "type": "agent_message",
                                                        "text": "\\boxed{2}"}},
                    {"type": "turn.completed"}]
        self.assertEqual(came_to(answered, code=0), ("answered", None))
        self.assertEqual(came_to(answered), ("failed", None))
        self.assertEqual(came_to(answered, stderr="Error: Connection reset by peer"),
                         ("failed", "Error: Connection reset by peer"))
        self.assertEqual(came_to([*answered, retried], code=0), ("failed", retried["message"]))
        turn = self.harness.Turn()
        for event in answered:
            turn.read(event)
        self.assertEqual(turn.items, 2)  # the model's items: not Codex's warnings

    # --- one run ----------------------------------------------------------------------------------
    def test_one_exec_with_the_problems_bytes_and_the_time_block(self):
        self.plan(answer(BOXED + "\n"))
        environment = {"MH_TOKEN_LIMIT": "50000000", "MH_TIME_LIMIT_SECONDS": "43200",
                       "MH_TOKEN_WEIGHTS": '{"cache_write": 1.25, "cached_input": 0.05, "input": 1, '
                                           '"output": 5}'}
        self.assertEqual(self.run_seed(environment), (0, []))
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))  # stripped
        (message,) = self.stdins()
        self.assert_message(message)
        state = self.state()
        self.assertEqual((state["message"], state["status"], state["recoveries"]),
                         (message, "complete", 0))
        self.assertEqual(state["limits"], environment)
        self.assertEqual(state["session_id"], "00000000-0000-0000-0000-000000000001")
        self.assertEqual((state["sessions"], state["recovery_limit"]), ([state["session_id"]], 10))
        self.assertEqual([a["progress"] for a in state["attempts"]], [True])
        self.assert_protocol()

    def test_the_time_block_follows_mh_time_limit_seconds(self):
        for value, seconds in (("5400", 5400), ("0", 43200), ("soon", 43200)):
            with self.subTest(value=value):
                self.clear()
                self.plan(answer(BOXED))
                self.assertEqual(self.run_seed({"MH_TIME_LIMIT_SECONDS": value}), (0, []))
                self.assert_message(self.stdins()[0], seconds)

    def test_the_evaluators_four_arguments_find_codex_on_path(self):
        # The evaluator passes exactly --problem, --output, --model and --reasoning-effort, and runs
        # the harness as `python -I -B -X utf8`.
        self.plan(answer(BOXED))
        path = str(self.binary.parent) + os.pathsep + os.environ.get("PATH", "")
        command = [sys.executable, "-I", "-B", "-X", "utf8", str(self.copied), *self.argv[:8]]
        environment = dict(os.environ, FAKE_ROOT=str(self.work), PYTHONPATH="", PATH=path, **self.told())
        result = subprocess.run(command, cwd=self.cwd, capture_output=True, timeout=60,
                                env=environment)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, b"")  # Codex's events never reach the harness's stdout
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))
        self.assert_protocol()

    def test_the_answer_is_the_last_message_after_the_last_tool_call(self):
        for plan, expected in [
            # Commentary before a tool call is progress, never the answer.
            (answer(BOXED, ["message", "Let me check \\boxed{1}."],
                    ["command", "python3 -c 'print(2**10)'"]), BOXED),
            # Two messages after the last call: the last one.
            (answer(BOXED, ["command", "true"], ["message", "Done checking."]), BOXED),
            # Codex's warnings and its retried errors come before the answer: no recovery.
            (answer(BOXED, ["warning", "Heads up: long threads can be less accurate"],
                    ["error", "Reconnecting... 1/5 (stream disconnected before completion)"]), BOXED),
            (answer("<think>scratch</think>\n" + BOXED), BOXED),
        ]:
            with self.subTest(plan=plan):
                self.clear()
                self.plan(plan)
                self.assertEqual(self.run_seed(), (0, []))
                self.assertEqual(self.output.read_text(encoding="utf-8"), expected)
                self.assertEqual(len(self.calls()), 1)

    def test_the_answer_is_written_as_soon_as_the_turn_completes(self):
        # The fake waits after turn.completed until the output is there: before Codex exits.
        self.plan({**answer(BOXED), "watch": True})
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual(json.loads((self.work / "seen-1.json").read_text(encoding="utf-8")), BOXED)
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))
        self.assertEqual(self.state()["status"], "complete")
        # A failure after it (Codex exits nonzero) fails the attempt all the same; the answer stays
        # in the output (and in the checkpoint as what it published) until the recovery's
        # replaces it.
        self.clear()
        self.plan({**answer("\\boxed{1}"), "watch": True, "exit": 1}, answer(BOXED))
        self.assertEqual(self.run_seed(), (0, [60]))
        self.assertEqual(json.loads((self.work / "seen-1.json").read_text(encoding="utf-8")),
                         "\\boxed{1}")
        self.assertEqual([call["output"] for call in self.calls()], [None, "\\boxed{1}"])
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))
        state = self.state()
        self.assertEqual((state["answer"], state["published"], state["recoveries"]),
                         (BOXED, BOXED, 1))
        self.assertEqual([(a["outcome"], a["answered"]) for a in state["attempts"]],
                         [("failed", False), ("answered", True)])
        # While the attempts after it fail (here past the time limit, which the evaluator enforces),
        # the run has no answer of its own; its output is still that last answer (the evaluator
        # judges none that a stopped run left).
        self.clear()
        failure = {"items": [], "fail": CONTEXT}
        self.plan({**answer("\\boxed{1}"), "exit": 1}, *[failure] * 4)
        self.assertEqual(self.run_seed({"MH_TIME_LIMIT_SECONDS": "150"}, pause_at=4),
                         (130, [60] * 4))
        self.assertEqual(self.output.read_text(encoding="utf-8"), "\\boxed{1}")
        state = self.state()
        self.assertEqual((state["status"], state["answer"], state["published"]),
                         ("running", None, "\\boxed{1}"))

    def test_a_restart_writes_the_published_answer_again_before_codex_starts(self):
        # A pause during the recovery that followed an answer and a failure; the output deleted
        # before the next start (as the evaluator does): it holds that answer again before Codex
        # starts, as a run stopped from then on is judged on it.
        self.plan({**answer("\\boxed{1}"), "exit": 1}, answer(BOXED))
        self.assertEqual(self.run_seed(pause_at=1), (130, [60]))
        state = self.state()
        self.assertEqual((state["status"], state["answer"], state["published"],
                          state["recoveries"]), ("running", None, "\\boxed{1}", 1))
        self.output.unlink()
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual([call["output"] for call in self.calls()], [None, "\\boxed{1}"])
        self.assertEqual(self.stdins()[1], CONTINUE)
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))
        self.assertEqual([(a["kind"], a["outcome"]) for a in self.state()["attempts"]],
                         [("start", "failed"), ("restart", "answered")])
        self.assertEqual(self.state()["recoveries"], 1)

    # --- failed attempts --------------------------------------------------------------------------
    def test_a_turn_without_a_final_message_ends_the_run(self):
        # As a benchmark's Codex harness takes it: a turn that completes, with no error after, but
        # whose last message is followed by a tool call, or that has commentary only, or no message
        # (or only thinking), has an empty answer: the run ends without one, with no other call.
        for plan in ({"items": [["message", "\\boxed{3}"], ["command", "ls"]]},
                     {"items": [["reasoning", "**Thinking**"]]},
                     {"items": [["message", "<think>nothing</think>"]]}):
            with self.subTest(plan=plan):
                self.clear()
                self.plan(plan, answer(BOXED))
                self.assertEqual(self.run_seed(), (1, []))
                self.assertFalse(self.output.exists())
                state = self.state()
                self.assertEqual((state["status"], state["failure"]),
                                 ("failed", "the turn completed without a final message"))
                self.assertEqual([(a["kind"], a["outcome"], a["progress"]) for a in state["attempts"]],
                                 [("start", "empty", True)])
                self.assertEqual(len(self.calls()), 1)
                # A restart of a failed run makes no call either.
                self.assertEqual(self.run_seed(), (1, []))
                self.assertEqual(len(self.calls()), 1)

    def test_a_failed_attempt_is_resumed_after_60_seconds_with_the_exact_sentence(self):
        # turn.failed for a reason that is not the provider's (Codex exits 1), a nonzero exit
        # after an answer, a warning that no answer came after, or a turn Codex gave up on for the
        # provider's sake: each is resumed in the session with the sentence, 60 seconds later.
        session = "00000000-0000-0000-0000-000000000001"
        for failure in ({"items": [["reasoning", "**Working**"]], "fail": CONTEXT},
                        {**answer(BOXED), "exit": 1},
                        {"items": [["warning", "Heads up"]]},
                        {"items": [], "fail": CAPACITY}):
            with self.subTest(failure=failure):
                self.clear()
                self.plan(failure, answer("\\boxed{1024}"))
                self.assertEqual(self.run_seed(), (0, [60]))
                self.assertEqual(self.output.read_text(encoding="utf-8"), "\\boxed{1024}")
                message = self.state()["message"]
                self.assertEqual(self.stdins(), [message, CONTINUE])
                self.assertEqual([c["argv"][-3] for c in self.calls()], [".", session])
                state = self.state()
                self.assertEqual(state["recoveries"], 1)
                self.assertEqual([(a["kind"], a["outcome"]) for a in state["attempts"]],
                                 [("start", "failed"), ("recovery", "answered")])
                self.assert_protocol()

    def test_with_no_recovery_left_the_harness_gives_up(self):
        # Every resume fails at once (here: the session's context is full), with no progress: an
        # answer problem's 3 failed attempts in a row are resumed, a proof's 10; the next failure
        # ends the run without an answer (a benchmark's harness leaves such a run to be done
        # again), with no fresh session; a restart of it makes no call.
        stuck = {"items": [], "fail": CONTEXT}
        for problem, limit in ((ANSWER_QUESTION, 3), (QUESTION, 10)):
            with self.subTest(limit=limit):
                self.clear()
                self.problem.write_bytes(problem.encode("utf-8"))
                self.plan(*[stuck] * (limit + 1), answer(BOXED))
                self.assertEqual(self.run_seed(), (1, [60] * limit))
                self.assertFalse(self.output.exists())
                state = self.state()
                self.assert_message(state["message"], problem=problem)
                self.assertEqual(self.stdins(), [state["message"], *[CONTINUE] * limit])
                self.assertEqual([a["kind"] for a in state["attempts"]], ["start", *["recovery"] * limit])
                self.assertEqual((state["status"], state["recovery_limit"], state["recoveries"],
                                  len(state["sessions"])), ("failed", limit, limit, 1))
                self.assertIn(f"{limit + 1} failed attempts in a row", state["failure"])
                self.assertEqual(self.run_seed(), (1, []))
                self.assertEqual(len(self.calls()), limit + 1)
                self.assert_protocol()

    def test_progress_starts_the_failed_attempts_in_a_row_afresh(self):
        # An answer problem (3 in a row). A failure after the model worked (an item) starts the
        # count afresh, a provider failure in which it did too; one with no progress counts,
        # whatever its cause (the provider's included), as a benchmark's Codex harness counts.
        self.problem.write_bytes(ANSWER_QUESTION.encode("utf-8"))
        stuck = {"items": [], "fail": CONTEXT}
        worked = {"items": [["reasoning", "**Working**"]], "fail": CONTEXT}
        busy = {"items": [], "fail": CAPACITY}
        busy_worked = {"items": [["reasoning", "**Working**"]], "fail": CAPACITY}
        self.plan(stuck, stuck, worked, stuck, busy_worked, stuck, busy, answer(BOXED))
        self.assertEqual(self.run_seed(), (0, [60] * 7))
        state = self.state()
        self.assertEqual([(a["kind"], a["outcome"], a["progress"]) for a in state["attempts"]],
                         [("start", "failed", False), ("recovery", "failed", False),
                          ("recovery", "failed", True), ("recovery", "failed", False),
                          ("recovery", "failed", True), ("recovery", "failed", False),
                          ("recovery", "failed", False), ("recovery", "answered", True)])
        self.assertEqual(state["recoveries"], 3)
        self.assertEqual(len(state["sessions"]), 1)
        self.assert_protocol()
        # Without the resets the fourth failure ends the run; a provider failure counts too.
        self.clear()
        self.plan(stuck, busy, stuck, busy, answer(BOXED))
        self.assertEqual(self.run_seed(), (1, [60] * 3))
        self.assertEqual(self.state()["status"], "failed")

    def test_what_codex_said_is_kept_for_each_failed_attempt(self):
        # Codex's last word on the turn, else its errors, else its stderr's error lines.
        busy = {"items": [], "fail": CAPACITY}
        unavailable = {"items": [], "fail": PROVIDER_WORDS[3]}
        dropped = {"items": [], "die": "Reconnecting... 3/5 (stream disconnected before "
                                       "completion: idle timeout waiting for websocket)"}
        crashed = {"items": [], "exit": 1, "stderr": "Error: the fake crashed"}
        self.plan(busy, unavailable, dropped, crashed, answer(BOXED))
        self.assertEqual(self.run_seed(), (0, [60] * 4))
        self.assertEqual([(a["outcome"], a.get("error")) for a in self.state()["attempts"]],
                         [("failed", CAPACITY), ("failed", PROVIDER_WORDS[3]), ("failed", dropped["die"]),
                          ("failed", "Error: the fake crashed"), ("answered", None)])

    def test_provider_failures_are_resumed_past_the_time_limit(self):
        # The harness does not stop at its own reading of the time limit (MH_TIME_LIMIT_SECONDS,
        # the time block's, of the run's active time): the evaluator stops the run. Here 7 minutes
        # of waits for a 5-minute limit, with a pause during the second wait: the active time
        # carries over the pause (the wait it cut short is lost).
        self.plan(*[{"items": [], "fail": CAPACITY}] * 8, answer(BOXED))
        limit = {"MH_TIME_LIMIT_SECONDS": "300"}
        self.assertEqual(self.run_seed(limit, pause_at=2), (130, [60, 60]))
        self.assertEqual(self.run_seed(limit), (0, [60] * 6))
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))
        state = self.state()
        self.assert_message(state["message"], 300)
        self.assertEqual(state["deadline_at"], (datetime.fromisoformat(state["started_at"])
                                                + timedelta(seconds=300)).isoformat())
        self.assertIn(f"Your deadline is {state['deadline_at']}.", state["message"])
        self.assertEqual((state["status"], state["recoveries"], state.get("failure")),
                         ("complete", 8, None))
        self.assertEqual([a["kind"] for a in state["attempts"]],
                         ["start", "recovery", "restart", *["recovery"] * 6])
        self.assertGreaterEqual(state["active_seconds"], 420)
        self.assertLess(state["active_seconds"], 480)
        self.assertEqual(len(self.calls()), 9)

    def test_a_restart_after_the_deadline_goes_on_and_the_pause_is_not_active_time(self):
        # The active time counts as the evaluator's time limit does: not a pause. A pause during
        # the wait after a provider failure that lasts 20 hours (the checkpoint's times dated back
        # by them: the time block's deadline has passed); the restart's resumed turn fails for the
        # provider's sake again (a restart uses no failed attempt), and the next one answers.
        busy = {"items": [], "fail": CAPACITY}
        self.plan(busy, busy, answer(BOXED))
        self.assertEqual(self.run_seed(pause_at=1), (130, [60]))
        state = self.state()
        self.assertEqual((state["status"], state["attempts"][-1]["outcome"]), ("running", "failed"))
        for record, keys in ((state, ("started_at", "deadline_at")),
                             *((attempt, ("started_at", "ended_at")) for attempt in state["attempts"])):
            for key in keys:
                earlier = (datetime.fromisoformat(record[key]) - timedelta(hours=20)).isoformat()
                if record is state:
                    state["message"] = state["message"].replace(record[key], earlier)
                record[key] = earlier
        self.assertLess(datetime.fromisoformat(state["deadline_at"]),
                        datetime.now(datetime.fromisoformat(state["started_at"]).tzinfo))
        (self.kept / "state.json").write_text(json.dumps(state), encoding="utf-8")
        self.assertEqual(self.run_seed(), (0, [60]))
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))
        state = self.state()
        self.assertEqual((state["status"], state["recoveries"], state.get("failure")),
                         ("complete", 2, None))
        self.assertEqual([(a["kind"], a["outcome"]) for a in state["attempts"]],
                         [("start", "failed"), ("restart", "failed"), ("recovery", "answered")])
        self.assertEqual(self.stdins()[1:], [CONTINUE, CONTINUE])
        # Its attempts and its waits (the one a pause cut short is lost), not the pause.
        self.assertGreaterEqual(state["active_seconds"], 60)
        self.assertLess(state["active_seconds"], 120)
        self.assert_protocol()

    def test_without_a_session_the_first_message_is_sent_again(self):
        # Codex failed before it opened a session: a new exec with the same message, same times.
        self.plan({"exit_at_start": 1}, answer(BOXED))
        self.assertEqual(self.run_seed(), (0, [60]))
        first, second = self.stdins()
        self.assertEqual(first, second)
        self.assertEqual([c["argv"][1] for c in self.calls()], ["--json", "--json"])
        # A session Codex never saved (its resume finds no rollout): the next attempt starts afresh.
        self.clear()
        self.plan({"items": [], "unsaved": True, "exit": 1}, answer(BOXED), answer("\\boxed{2}"))
        self.assertEqual(self.run_seed(), (0, [60, 60]))
        message = self.state()["message"]
        self.assertEqual(self.stdins(), [message, CONTINUE, message])
        self.assertEqual([c["argv"][1] for c in self.calls()], ["--json", "resume", "--json"])
        self.assertEqual(self.state()["sessions"], ["00000000-0000-0000-0000-000000000001",
                                                    "00000000-0000-0000-0000-000000000003"])
        self.assertEqual(self.output.read_text(encoding="utf-8"), "\\boxed{2}")
        self.assert_protocol()

    # --- the token cap's grace ----------------------------------------------------------------------
    GRACE = ("You have hit the cost budget. You must produce your final answer within the next 5 "
             "minutes or you will not receive any positive score.\n")

    def test_at_the_cap_the_session_is_resumed_with_the_limit_files_message(self):
        # The evaluator stops the call at the cap and writes the limit file: at once (no wait),
        # the session is resumed with its message, and that turn's answer is the run's.
        self.plan({"items": [["reasoning", "**Working**"]], "cap": self.GRACE}, answer(BOXED))
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))
        state = self.state()
        self.assertEqual(self.stdins(), [state["message"], self.GRACE])
        self.assertEqual([c["argv"][1] for c in self.calls()], ["--json", "resume"])
        self.assertEqual([(a["kind"], a["outcome"]) for a in state["attempts"]],
                         [("start", "failed"), ("grace", "answered")])
        self.assertEqual((state["status"], state["recoveries"]), ("complete", 0))
        self.assertIsNotNone(state["grace"]["started_at"])
        self.assert_protocol()

    def test_the_grace_follows_any_call_that_ends_once_the_limit_file_is_there(self):
        # A turn that completed with its answer while the cap was reached (its last request's
        # report): the grace's turn gives the run's answer, as a benchmark's harness takes it.
        self.plan({**answer("\\boxed{1}"), "watch": True, "cap": self.GRACE}, answer(BOXED))
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))
        self.assertEqual(self.stdins()[1], self.GRACE)

    def test_the_grace_without_an_answer_ends_the_run(self):
        # The grace's turn completes without a final message, or the cap came before Codex opened
        # a session (nothing to resume): no answer, exit 1 (the evaluator scores the run 0).
        self.plan({"items": [["reasoning", "**Working**"]], "cap": self.GRACE},
                  {"items": [["command", "ls"]]})
        self.assertEqual(self.run_seed(), (1, []))
        self.assertEqual(self.state()["failure"], "the turn completed without a final message")
        self.clear()
        self.plan(answer(BOXED))
        self.limit.write_text(json.dumps({"message": self.GRACE}), encoding="utf-8")
        self.assertEqual(self.run_seed(), (1, []))
        self.assertEqual(self.state()["failure"], "the token cap was reached before Codex opened a session")
        self.assertEqual(self.calls(), [])

    def test_a_failed_grace_turn_is_resumed_and_a_restart_goes_on_in_the_grace(self):
        # The grace's turn fails: resumed with the sentence 60 seconds later, as any (the
        # evaluator's deadline still holds). A pause in the grace: the restart resumes the session
        # with the limit file's message again (its deadline the evaluator's new one).
        self.plan({"items": [["reasoning", "**Working**"]], "cap": self.GRACE},
                  {"items": [], "fail": CONTEXT}, {"hang": True}, answer(BOXED))
        self.assertEqual(self.run_seed(pause_at=1), (130, [60]))
        state = self.state()
        self.assertEqual([a["kind"] for a in state["attempts"]], ["start", "grace"])
        later = self.GRACE.replace("5 minutes", "3 minutes")
        self.limit.write_text(json.dumps({"message": later}), encoding="utf-8")
        process = subprocess.Popen([sys.executable, "-I", str(self.copied), *self.argv], cwd=self.cwd,
                                   env=dict(os.environ, FAKE_ROOT=str(self.work), PYTHONPATH="", **self.told()),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        deadline = time.monotonic() + 20
        while len(self.calls()) < 3 and time.monotonic() < deadline:
            time.sleep(0.02)
        process.send_signal(signal.SIGTERM)
        self.assertEqual(process.communicate(timeout=60)[0], b"")
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual(self.stdins()[1:], [self.GRACE, later, later])
        self.assertEqual([(a["kind"], a["outcome"]) for a in self.state()["attempts"]],
                         [("start", "failed"), ("grace", "failed"), ("restart", "stopped"),
                          ("restart", "answered")])
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))

    # --- pause, restart and the checkpoint ---------------------------------------------------------
    def test_a_pause_keeps_the_session_and_the_restart_resumes_it_without_a_recovery(self):
        self.plan({"hang": True}, answer(BOXED))
        process = subprocess.Popen([sys.executable, "-I", str(self.copied), *self.argv], cwd=self.cwd,
                                   env=dict(os.environ, FAKE_ROOT=str(self.work), PYTHONPATH="",
                                            **self.told()),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                if self.state().get("session_id"):
                    break
            except (OSError, ValueError):
                pass
            time.sleep(0.02)
        else:
            self.fail("the seed never recorded the session")
        process.send_signal(signal.SIGTERM)
        _, error = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 130, error)
        # Codex was asked to stop as Ctrl-C asks it (it ends the turn as interrupted), not killed.
        self.assertEqual((self.work / "interrupted-1").read_text(), "SIGINT")
        self.assertFalse(self.output.exists())
        session = self.state()["session_id"]
        self.assertEqual((session, self.state()["recoveries"]),
                         ("00000000-0000-0000-0000-000000000001", 0))
        # The same command resumes the session at once, with the same sentence, as no recovery.
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual(self.stdins()[1], CONTINUE)
        self.assertEqual(self.calls()[1]["argv"][1], "resume")
        self.assertEqual([(a["kind"], a["outcome"]) for a in self.state()["attempts"]],
                         [("start", "stopped"), ("restart", "answered")])
        self.assertEqual(self.state()["recoveries"], 0)
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))
        self.assert_protocol()

    def test_a_pause_after_the_answer_keeps_it_and_the_restart_needs_no_call(self):
        # Codex has reported the answer but not exited yet when the pause comes.
        self.plan({**answer(BOXED), "hang": "end"})
        process = subprocess.Popen([sys.executable, "-I", str(self.copied), *self.argv], cwd=self.cwd,
                                   env=dict(os.environ, FAKE_ROOT=str(self.work), PYTHONPATH="",
                                            **self.told()),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.addCleanup(lambda: process.kill() if process.poll() is None else None)
        deadline = time.monotonic() + 20
        while not self.output.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        process.send_signal(signal.SIGTERM)
        _, error = process.communicate(timeout=60)
        self.assertEqual(process.returncode, 130, error)
        self.assertEqual((self.work / "interrupted-1").read_text(), "SIGINT")
        # The output is the checkpoint's answer: a run stopped here is judged on it.
        self.assertEqual(self.output.read_bytes(), BOXED.encode("utf-8"))
        state = self.state()
        self.assertEqual((state["status"], state["answer"], state["attempts"][-1]["outcome"]),
                         ("running", BOXED, "stopped"))
        # The same command with that output still there (the evaluator deletes it first) needs no
        # call either.
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual((self.state()["status"], self.output.read_bytes()),
                         ("complete", BOXED.encode("utf-8")))
        # An output that is not the checkpoint's answer is refused and left as it is.
        state = self.state()
        state.update(status="running")
        (self.kept / "state.json").write_text(json.dumps(state), encoding="utf-8")
        self.output.write_text("Something else", encoding="utf-8")
        self.assertEqual(self.run_seed(), (1, []))
        self.assertEqual(self.output.read_text(encoding="utf-8"), "Something else")
        self.assertEqual(len(self.calls()), 1)

    def test_the_active_time_is_saved_while_codex_runs(self):
        # A pause can kill the harness mid-turn, with no last save: while Codex runs, its events
        # save the active time (at most every SAVE_SECONDS; here at each one).
        self.plan(answer(BOXED, ["sleep", 0.5], ["command", "true"]))
        saved, real_save = [], self.harness.Run.save

        def save(run):
            real_save(run)
            attempts = run.state["attempts"]
            saved.append((len(attempts), bool(attempts) and "ended_at" in attempts[-1],
                          run.state["answer"], run.state["active_seconds"]))

        with mock.patch.object(self.harness, "SAVE_SECONDS", 0), \
                mock.patch.object(self.harness.Run, "save", save):
            self.assertEqual(self.run_seed(), (0, []))
        # One during the attempt, before its answer, after half a second without an event.
        self.assertTrue([s for s in saved if s[:3] == (1, False, None) and s[3] >= 0.5], saved)
        self.assertEqual(saved[-1][:3], (1, True, BOXED))

    def test_a_restart_before_codex_opened_a_session_sends_the_first_message_again(self):
        def one_attempt(run):  # a failure ends the run, as in request_probe.py
            run.fail("one attempt")

        self.plan({"exit_at_start": 1})
        with mock.patch.object(self.harness.Run, "next_attempt", one_attempt):
            self.assertEqual(self.run_seed(), (1, []))
        state = self.state()
        state.update(status="running")  # as a pause during that attempt left it
        (self.kept / "state.json").write_text(json.dumps(state), encoding="utf-8")
        self.plan({"exit_at_start": 1}, answer(BOXED))
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual(self.stdins(), [state["message"], state["message"]])
        self.assertEqual(self.calls()[1]["argv"][1], "--json")

    def test_a_checkpoint_of_an_earlier_version_is_resumed(self):
        # One written before the sessions and the recovery limit were kept.
        self.plan({"items": [], "fail": CAPACITY}, answer(BOXED))
        self.assertEqual(self.run_seed(pause_at=1), (130, [60]))
        state = self.state()
        sessions = state.pop("sessions")
        del state["recovery_limit"]
        (self.kept / "state.json").write_text(json.dumps(state), encoding="utf-8")
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual(self.stdins()[1], CONTINUE)
        state = self.state()
        self.assertEqual((state["sessions"], state["recovery_limit"], state["status"]),
                         (sessions, 10, "complete"))
        self.assertEqual(len(sessions), 1)

    def test_a_completed_checkpoint_rewrites_the_output_without_a_call(self):
        answer_text = "Réponse : \\boxed{\\tfrac{3}{2}} ≤ 2"
        self.plan(answer(answer_text))
        self.assertEqual(self.run_seed(), (0, []))
        self.output.unlink()  # the evaluator deletes the output before every start
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.output.read_bytes(), answer_text.encode("utf-8"))
        # An answer Codex reported before a pause cut its exit short needs no call either.
        state = self.state()
        state.update(status="running")
        (self.kept / "state.json").write_text(json.dumps(state), encoding="utf-8")
        self.output.unlink()
        self.assertEqual(self.run_seed(), (0, []))
        self.assertEqual(len(self.calls()), 1)
        self.assertEqual(self.output.read_bytes(), answer_text.encode("utf-8"))
        # A checkpoint of another problem is refused.
        self.problem.write_text("Another question.\n", encoding="utf-8")
        self.output.unlink()
        self.assertEqual(self.run_seed(), (1, []))
        self.assertEqual(len(self.calls()), 1)

    def test_the_checkpoint_keeps_no_path_of_the_machine(self):
        """The model's commands can read the output's folder, the checkpoint in it too: it names
        the output by its path's hash, and Codex's words for a failure without their paths."""
        failure = {"items": [], "fail": f"failed to read {self.kept / 'instructions.md'}: No such file"}
        self.plan(failure, answer(BOXED))
        self.assertEqual(self.run_seed(), (0, [60]))
        text = (self.kept / "state.json").read_text(encoding="utf-8")
        self.assertNotIn(str(self.work), text)
        self.assertNotIn(str(self.work).replace("/", "\\/"), text)
        state = json.loads(text)
        self.assertEqual(state["identity"]["output_sha256"],
                         hashlib.sha256(str(self.output).encode("utf-8")).hexdigest())
        self.assertNotIn("output", state["identity"])
        self.assertEqual([a.get("error") for a in state["attempts"]], ["failed to read <path>: No such file", None])
        # The same folder elsewhere is another output: its checkpoint is refused, with no call.
        moved = self.work / "moved"
        shutil.move(self.out, moved)
        self.output, self.kept = moved / "ANSWER.md", moved / ".ANSWER.md.harness"
        self.output.unlink()
        self.argv[self.argv.index("--problem") + 1] = str(moved / "problem.md")
        self.argv[self.argv.index("--output") + 1] = str(self.output)
        self.assertEqual(self.run_seed(), (1, []))
        self.assertEqual(len(self.calls()), 2)
        self.assertFalse(self.output.exists())

    def test_a_missing_codex_or_an_empty_problem_stops_without_a_call(self):
        self.plan(answer(BOXED))
        self.argv[-1] = str(self.work / "no-such-codex")
        self.assertEqual(self.run_seed(), (1, []))
        self.problem.write_text(" \n", encoding="utf-8")
        self.clear()
        self.argv[-1] = str(self.binary)
        self.assertEqual(self.run_seed(), (1, []))
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.output.exists())


if __name__ == "__main__":
    unittest.main()
