"""The matharena branch's shipped workflow file, prompts and data, offline: a clean `run.py check`
with 70 problems and 280 runs a round; the base model's fixed settings, and the seed against them;
the proposer (Claude Code) and what its prompt says of the rules the evaluator enforces; the judge
(MathArena's prompts byte for byte, rendered as MathArena rendered them, its parse and its
attempts); the verdict, result and summary formulas (fractional scores, categories, the fixed
reasons, the cap's grace and the restarts after a failed model request); the audit of the proof
answers' verdicts; each round's caps and MathArena's grace message; the calibrate flow, also
end to end with a stand-in judge; what the proposer may read, and that nothing it reads names the
benchmark, the records of an end-to-end run included. No model call."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cli_episode
import engine
import runtime
import steps
import workflow
import yamledit
from cli_policy import FixedPolicy
from workflow import SKIPPED

ROOT = Path(__file__).resolve().parents[1]
SHIPPED = ROOT / "workflows" / "workflow.yaml"
DATA = ROOT / "datasets" / "matharena"
SEPTEMBER = DATA / "0926"
JOBS = ROOT / "jobs-0926"
REFERENCES = SEPTEMBER / "references"
CALIBRATION = SEPTEMBER / "calibration" / "items.json"
MANIFEST = SEPTEMBER / "MANIFEST.json"
TOOLCHAIN = Path("~/.local/share/mh-toolchain").expanduser()
BUILT = REFERENCES.is_dir() and CALIBRATION.is_file()
NOT_BUILT = "the references and calibration items are built locally (datasets/matharena/build.py)"
SEARCHED = "openai/gpt-61-sol"  # the historical Sol (max) runs in the September calibration
# The September edition's references and calibration items (build.py --edition 0926), where the
# judge prompts' examples below are.
SEPTEMBER_BUILT = (SEPTEMBER / "references").is_dir() and (SEPTEMBER / "calibration" / "items.json").is_file()
NOT_BUILT_0926 = "the September references and calibration items are built locally (build.py --edition 0926)"
# MathArena's judge templates (configs/judges/answer_judge.yaml, arxiv_judge_gemini_38_flash.yaml)
# as MathArena's code renders them, and two prompts MathArena's judge received for recorded runs of
# the September sets (the same judges and templates as August's): the run, and the sha256 and size
# of the prompt.
TEMPLATES = {"judge_answer.md": "4bccb45b732c75c0433782104368643b040710e6e971c78341bbbe55cba77b0e",
             "judge_proof.md": "bf66baabfe6715e96de6891796b454d037a5788d0171eb0bc0654f9be7b68053"}
EXAMPLES = {"answer-28-r0": ("e2f68997f4b7bbc51c10855bf3af1879134ab27942b330cbb998a074d8d17f52", 2875),
            "proof-50-r0": ("169f770ef3f469e2eb9aadc44dad37b302ff9f9a9d81cbf65123580f5da07b9a", 14175)}
# The benchmark's names and MathArena's headline figures: nothing the proposer, a harness or the
# base model reads may hold them.
NAMES = re.compile(r"math\s*arena|arxiv\s*math|broken\s*arxiv|gemini", re.IGNORECASE)
FIGURES = ("0.8396", "83.96", "0.7427", "87.00%", "0.9386", "469,306", "469306", "82.00%", "0.847152", "84,715",
           "84715")
# The runtime settings engine.run takes from the file (engine.configure_runtime): restored after it.
RUNTIME_SETTINGS = ("RETRY_DELAYS", "TRANSIENT_WINDOW_SECONDS", "STARTUP_WATCHDOG", "CODEX_TRIMS",
                    "CODEX_SUB_AGENTS", "NETWORK_SITES", "CLAUDE_ENV", "COPY_LIMIT", "SANDBOX",
                    "CLI_TRANSPORT_SANDBOX")


def shipped():
    return workflow.load(SHIPPED)[0]


def inner(loaded, step, ident):
    return next(s for s in loaded.steps[step]["do"] if s.get("id") == ident)


def compute(step, names):
    """A compute step's values as steps.compute_values works them out: each formula sees the names
    above it."""
    names, values = dict(names), {}
    for key, text in step["compute"].items():
        values[key] = names[key] = workflow.formula(text, names)
    return values


def load_seed():
    spec = importlib.util.spec_from_file_location("baseline_seed_for_workflow", ROOT / "seeds/baseline/harness.py")
    seed = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(seed)
    return seed


def covered(path, hidden):
    path = Path(path).resolve()
    return any(path == Path(h) or Path(h) in path.parents for h in hidden)


class ShippedCheckTests(unittest.TestCase):
    def test_run_py_check_is_clean_with_70_problems_and_280_runs_a_round(self):
        loaded, notes = workflow.load(SHIPPED)
        result = engine.check(loaded, list(notes) + list(workflow.check(loaded)))
        self.assertTrue(result["ok"], result.get("error"))

        def machine(warning):
            """What depends on the machine, not the file: the CLIs on PATH, bubblewrap,
            systemd-run, the toolchain, and the calibrate flow's items before build.py made them."""
            where = warning["where"]
            return (where.endswith(".command") or where == "runner.sandbox"
                    or (where == "models.base_model.tool_roots" and not TOOLCHAIN.is_dir())
                    or (where == "models.base_model.work_mount" and shutil.which("bwrap") is None)
                    or (where == "models.base_model.cgroup_limits" and shutil.which("systemd-run") is None)
                    or (where == "steps.calibration.items" and not CALIBRATION.is_file()))
        self.assertEqual([w["text"] for w in result["warnings"] if not machine(w)], [])
        self.assertEqual(result["problems"]["count"], 70)
        calls = {entry["step"]: entry for entry in result["calls"]["per_round"]}
        self.assertEqual(calls["evaluation.solver"]["count"], 280)  # 70 selected problems x k = 4
        self.assertEqual((calls["evaluation.judge"]["per_item"], calls["evaluation.judge"]["model"]), (3, "judge"))
        search = loaded.flows["search"]["variables"]
        self.assertEqual((search["k"], search["rounds"], search["seed_harness"]), (4, 10, "../seeds/baseline"))
        # No bound on the cost, nothing judged that a stopped run left, and no token cap (the
        # user's choice for this run, 2026-10-28: CapTests).
        for name in ("draft_counts", "cost_ratio", "cap_factor", "cap_from_round"):
            self.assertNotIn(name, search)
        self.assertNotIn("draft_counts", loaded.flows["calibrate"]["variables"])
        self.assertEqual(loaded.sections["limits"], {"problem_timeout_seconds": 21600,
                                                    "problem_token_limit": 0,
                                                    "cap_grace_seconds": 300, "max_parallel_calls": 4})
        self.assertEqual(loaded.steps["evaluation"]["parallel"], 64)  # the user's choice, 2026-10-27
        self.assertEqual(set(loaded.steps["evaluation"]["set"]), {"seed_cost", "seed_cost_default"})
        self.assertEqual(Path(loaded.folders["run"]), (SHIPPED.parent / "../runs/search-20261112-fable-0926").resolve())
        self.assertEqual(Path(loaded.folders["problems"]), JOBS)
        self.assertEqual(Path(loaded.folders["answers"]), REFERENCES)
        self.assertEqual(Path(loaded.folders["calibration"]), CALIBRATION.parent)
        self.assertEqual(loaded.flows["research"]["variables"]["source_month"], "September 2026")
        # A failed model request restarts the run from scratch, with no limit (the user's choice,
        # 2026-10-25; a busy backend's restarts would never count toward one).
        self.assertEqual((loaded.runner["restart_on_model_failure"], loaded.runner["max_model_failure_restarts"]),
                         (True, None))
        # The evaluation's runs at once, up to its parallel of 64 (the user's choice, 2026-10-27),
        # reached step by step (the user's choice, 2026-10-28): 4 to start, 4 more a minute; at a
        # busy backend back to the level before the last growth, and no growth for an hour.
        self.assertEqual(loaded.runner["adaptive_parallel"], {"enabled": True, "start": 4, "step": 4,
                                                              "step_seconds": 60, "probe_seconds": 60,
                                                              "on_busy": "step_back", "hold_seconds": 3600})
        # The web UI's reference figures: a variable of the calibrate flow, never of the search flow,
        # whose variables rounds/index.json records for the proposer to read.
        self.assertNotIn("scoring_reference", search)
        reference = loaded.flows["calibrate"]["variables"]["scoring_reference"]
        self.assertEqual(reference, "../datasets/matharena/0926/reference.json")
        self.assertTrue((SHIPPED.parent / reference).resolve().is_file())

    def test_the_legacy_texts_and_solver_keys_are_gone(self):
        loaded = shipped()
        solver = inner(loaded, "evaluation", "solver")
        for key in ("goal_session", "continue_prompt", "lost_prompt"):
            self.assertNotIn(key, solver)
        self.assertEqual([name for name in loaded.texts if re.match(r"(goal|call)_", name)], [])
        self.assertTrue(solver["tell_limits"])
        self.assertEqual(solver["limits"]["problem_token_limit"], "setup.cap")
        self.assertEqual(inner(loaded, "evaluation", "setup")["compute"]["cap"], "limits.problem_token_limit")
        self.assertEqual(solver["limits"]["cap_grace_seconds"], "limits.cap_grace_seconds")
        self.assertEqual(solver["cap_grace_message"], "texts.cap_grace_message")
        for name in ("judge.md", "judge_schema.json", "research_costopt.md"):
            self.assertFalse((ROOT / "prompts" / name).exists(), name)
        # A lost proposer session pauses the flow (session_scope run): no lost_prompt is ever sent.
        proposal = loaded.steps["proposal"]
        self.assertEqual((proposal["session_scope"], proposal["resume_session"]), ("run", True))
        self.assertNotIn("lost_prompt", proposal)
        self.assertNotIn("proposer_lost", loaded.texts)


class BaseModelTests(unittest.TestCase):
    """models.base_model: the seed's protocol with the shell; no web search whatever a harness asks
    (cli_policy.FixedPolicy), and the rest the harness's choice; the toolchain at /work."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mh-shipped-policy-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name).resolve()
        self.model = shipped().models["base_model"]

    def test_the_fixed_settings_hold_whatever_a_harness_asks(self):
        policy = FixedPolicy(self.model)
        self.assertEqual(policy.fixed_settings, {"web_search": "disabled"})
        for argv in (["exec", "-c", 'web_search="live"', "-"], ["exec", "-c", 'web_search="cached"', "-"],
                     ["app-server", "-c", 'web_search="live"']):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                FixedPolicy(self.model).validate_argv(argv, self.work, self.work)
        for config in ({"web_search": "live"}, {"web_search": "cached"}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                FixedPolicy(self.model).validate_rpc({"id": 1, "method": "thread/start", "params": {"config": config}})
        # The shell, a login shell, its snapshot and Codex's texts and tools are the harness's choice.
        for argv in (["exec", "--enable", "shell_tool", "--enable", "unified_exec", "-c", "allow_login_shell=true", "-"],
                     ["exec", "--enable", "shell_snapshot", "-c", "include_environment_context=true", "-"],
                     ["exec", "-c", "tools.experimental_request_user_input.enabled=true", "--enable", "sleep_tool", "-"],
                     ["app-server", "-c", "features={shell_snapshot=true,sleep_tool=true}"]):
            with self.subTest(argv=argv):
                self.assertEqual(FixedPolicy(self.model).validate_argv(argv, self.work, self.work), argv)
        for config in ({"allow_login_shell": True}, {"features": {"shell_snapshot": True}},
                       {"include_permissions_instructions": True}):
            with self.subTest(config=config):
                FixedPolicy(self.model).validate_rpc({"id": 1, "method": "thread/start", "params": {"config": config}})

    def test_the_model_its_toolchain_and_its_working_folder(self):
        model = self.model
        self.assertEqual((model["model"], model["effort"], model["fast"], model["sub_agents"], model["agent_threads"]),
                         ("gpt-6-luna", "max", False, False, 1))
        self.assertEqual((model["tool_roots"], model["work_mount"]), (["~/.local/share/mh-toolchain"], "/work"))
        self.assertNotIn("compact_tokens", model)  # Codex compacts where it would, as MathArena's did
        # MathArena's container: docker run --cpus 4 --memory 12g --pids-limit 768.
        self.assertEqual(model["cgroup_limits"], {"cpus": 4, "memory_gib": 12, "pids": 768})
        # GPT-6 Luna's prices give the weights 1, 0.1, 1.25 and 5.
        self.assertEqual([model[key] for key in workflow.PRICES], [0.1, 0.01, 0.125, 0.5])
        self.assertNotIn("shell_env", model)
        # Codex's context texts and its sleep and request_user_input tools: Codex's defaults for
        # every call; a harness sets them itself (the seed turns them off, as MathArena did).
        settings = shipped().runner["codex_settings"]
        for key in ("include_permissions_instructions", "include_collaboration_mode_instructions",
                    "include_environment_context", "features.sleep_tool",
                    "tools.experimental_request_user_input.enabled"):
            self.assertNotIn(key, settings)

    def test_every_command_of_the_seed_passes_the_shipped_policy(self):
        seed = load_seed()
        self.assertEqual((SHIPPED.parent / shipped().flows["search"]["variables"]["seed_harness"]).resolve(),
                         ROOT / "seeds" / "baseline")
        run = object.__new__(seed.Run)  # only its command: no problem file, no checkpoint
        run.args = SimpleNamespace(model=self.model["model"], reasoning_effort=self.model["effort"])
        run.catalog = seed.model_catalog(self.model["model"], "")
        # Its files beside the output, in the harness-only folder; Codex in the work folder.
        io, work = self.work / "io", self.work / "work"
        run.folder = io / ".ANSWER.md.harness"
        for session in (None, "019a3c1e-6f2b-7c40-9d0e-5b8a1f2c3d4e"):
            with self.subTest(session=session):
                argv = run.command("codex", session)[1:]
                policy = FixedPolicy(self.model)  # one per Codex process, as the launcher builds it
                self.assertEqual(policy.validate_argv(argv, work, work, io=io), argv)
                self.assertEqual((policy.command, policy.subcommand), ("exec", "resume" if session else None))
                for flag in ("--ignore-user-config", "--ignore-rules", "--strict-config"):
                    self.assertIn(flag, argv)
                self.assertEqual(argv[argv.index("code_mode_host") - 1], "--enable")
                self.assertNotIn("--dangerously-bypass-approvals-and-sandbox", argv)

    def test_changing_only_the_model_selects_its_price_policy(self):
        loaded = shipped()
        changes = {f"folders.{name}": str(path) for name, path in loaded.folders.items()}
        changes.update({f"texts.{name}.file": str(path) for name, path in loaded.text_files.items()})
        changes["models.base_model.model"] = "gpt-6-astra"
        path = self.work / "workflow.yaml"
        path.write_text(yamledit.splice(SHIPPED.read_text(encoding="utf-8"), changes), encoding="utf-8")
        switched, _ = workflow.load(path)
        model = switched.models["base_model"]
        self.assertEqual((model["model"], model["effort"]), ("gpt-6-astra", "max"))
        self.assertEqual([model[key] for key in workflow.PRICES], [10, 1, 12.5, 50])


class ProposerModelTests(unittest.TestCase):
    """The proposer: Claude Fable 5.2 at effort max in Claude Code (the user's choice, 2026-11-12, in
    place of GPT-6 Astra; everything else as in search-20261027-luna-max-0926), through the user's
    API endpoint with a request label of this run: a shell and file edits in its working folder,
    the web (live web search, WebFetch and the network), Claude Code's Workflow tool and sub-agents
    (ultracode), one session across rounds, the same folders to read and the same prompt, and
    nothing of Codex's in its settings."""

    LABEL = "X-CLIProxy-Source: stiefel.inf.ethz.ch meta-harness-baseline/math-search-20261112-0926 proposer"

    def test_the_model(self):
        loaded = shipped()
        model = loaded.models["proposer"]
        self.assertEqual({key: model.get(key) for key in ("backend", "command", "model", "effort", "reasoning_summary",
                                                          "timeout_seconds", "web_search", "fast", "system_prompt")},
                         {"backend": "claude", "command": ["claude"], "model": "claude-fable-5-2", "effort": "max",
                          "reasoning_summary": "auto", "timeout_seconds": 0, "web_search": "live", "fast": None,
                          "system_prompt": None})
        # The proxy's address and this run's request label; the key is run.py's ANTHROPIC_API_KEY
        # (runtime.CLI_VARIABLES), never in the file.
        self.assertEqual(model["env"], {"CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS": "0",
                                        "ANTHROPIC_BASE_URL": "https://pebblefield.uk",
                                        "ANTHROPIC_CUSTOM_HEADERS": self.LABEL})
        self.assertIn("ANTHROPIC_API_KEY", runtime.CLI_VARIABLES)
        # Nothing of Codex's: its sub-agents, its API route and its other keys.
        for key in ("sub_agents", "agent_threads", "api_key", "api_url", "api_header", "provider", "ultracode"):
            self.assertNotIn(key, model, key)

    def test_the_step(self):
        loaded = shipped()
        step = loaded.steps["proposal"]
        self.assertEqual((step["model"], step["tools"], step["ultracode"], step["network"], step["session_scope"],
                          step["resume_session"], step["writes"]), ("proposer", True, False, True, "run", True, []))
        # Ultracode off from round 3 (the user's choice, 2026-11-13): no Workflow tool, no sub-agents.
        self.assertFalse(runtime.uses_ultracode(loaded.models["proposer"], SimpleNamespace(kind="ask", ultracode=False)))
        self.assertEqual(step["reads"], ['folders.run + "/rounds"', "folders.problems", "folders.papers",
                                         "folders.runner",
                                         "folders.answers if proposer_access.answers else folders.problems"])
        self.assertEqual(step["prompt"], "texts.proposer_prompt")
        # Claude Code's own texts name tools the session does not have (2.1.322's Bash tool names
        # Monitor): the environment text says so, as for the earlier Claude Code proposer.
        self.assertEqual(loaded.texts["proposer_environment"].splitlines()[:3],
                         ["About this session:", "- There are no SendMessage or Monitor tools.",
                          "- {temp} is your temp folder; it is emptied when the session ends, so keep what matters "
                          "in your working folder."])
        for name in ("proposer_prompt", "proposer_continue", "proposer_incomplete"):
            with self.subTest(text=name):
                self.assertNotRegex(loaded.texts[name], r"SendMessage|Monitor|WebFetch|WebSearch|Claude|"
                                                        r"ultracode|\bAgent\b|Workflow tool|ANTHROPIC|spawn_agent")

    def test_the_session_claude_code_runs(self):
        """steps.ask_plan, steps.ask_once and the command runtime.claude_once builds for them (the
        CLI not run: a stand-in result): a kept session (--session-id), Claude Fable 5.2 at effort
        max, the file tools, Bash, live web search, WebFetch with the network, no Workflow tool or
        sub-agents (ultracode off), the proxy's address and request label, and the environment
        text after the prompt."""
        temporary = tempfile.TemporaryDirectory(prefix="mh-shipped-proposer-")
        self.addCleanup(temporary.cleanup)
        temp = Path(temporary.name).resolve()
        loaded = shipped()
        changes = {f"folders.{name}": str(path) for name, path in loaded.folders.items()}
        changes["folders.run"] = str(temp / "run")
        for name, file in loaded.text_files.items():
            changes[f"texts.{name}.file"] = str(file)
        path = temp / "workflow.yaml"
        path.write_text(yamledit.splice(SHIPPED.read_text(encoding="utf-8"), changes), encoding="utf-8")
        loaded, _ = workflow.load(path)
        run = Path(loaded.folders["run"])
        place = engine.Place(folder=run / "rounds" / "02" / "proposal", marker=run / "m.json", private=False,
                             round=2, visit=1)
        context = steps.Context(workflow=loaded, flow="search", records=run, place=place,
                                names={**loaded.flows["search"]["variables"], "round": 2}, outputs={},
                                step_name="proposal")
        place.folder.mkdir(parents=True)
        model = {**loaded.models["proposer"], "name": "proposer"}
        plan = steps.ask_plan(loaded.steps["proposal"], context, "proposal", place.folder, "proposer", model)
        self.assertTrue(plan.tools and plan.network and plan.resume_session and not plan.ultracode and plan.claude)
        self.assertEqual(plan.session_scope, "run")
        captured = {}

        def execute(command, directory, **kwargs):
            captured.update(command=command, stdin=kwargs["stdin"], env=kwargs["env"])
            session = command[command.index("--session-id") + 1]
            events = [{"type": "system", "subtype": "init", "session_id": session, "tools": ["Agent", "Workflow"]},
                      {"type": "result", "subtype": "success", "is_error": False, "result": "done",
                       "session_id": session, "usage": {"input_tokens": 1, "output_tokens": 1}, "num_turns": 1}]
            (directory / "stdout.jsonl").write_text("".join(json.dumps(event) + "\n" for event in events))
            return 0
        with patch.object(runtime, "execute", side_effect=execute), patch.object(runtime, "WARN", lambda *a, **k: None):
            reply = steps.ask_once(plan, context, place.folder / "call-001", plan.prompt, None, False)
        self.assertEqual(reply["text"], "done")
        command = captured["command"]
        self.assertEqual(command[0], "claude")
        self.assertIn("--session-id", command)
        self.assertEqual((command[command.index("--model") + 1], command[command.index("--effort") + 1]),
                         ("claude-fable-5-2", "max"))
        self.assertEqual(command[command.index("--tools") + 1].split(","),
                         ["Read", "Write", "Edit", "Glob", "Grep", "Bash", "WebSearch", "WebFetch"])
        settings = json.loads(command[command.index("--settings") + 1])
        self.assertFalse(settings.get("ultracode", False))
        self.assertFalse(settings.get("enableWorkflows", False))
        self.assertIn("WebFetch(domain:*)", settings["permissions"]["allow"])
        self.assertTrue({"Agent", "Task"} <= set(settings["permissions"]["deny"]))  # no sub-agents
        self.assertNotIn("--forward-subagent-text", command)  # no sub-agents
        self.assertEqual(captured["env"]["ANTHROPIC_BASE_URL"], "https://pebblefield.uk")
        self.assertEqual(captured["env"]["ANTHROPIC_CUSTOM_HEADERS"], self.LABEL)
        self.assertEqual(captured["env"]["CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS"], "0")
        self.assertNotIn("ANTHROPIC_API_KEY", captured["env"])  # run.py's own, added by execute
        sent = captured["stdin"]
        self.assertTrue(sent.startswith("Round 2. Your task:"), sent[:80])
        self.assertIn("\n\nAbout this session:\n- There are no SendMessage or Monitor tools.\n", sent)
        self.assertNotIn("{", sent.split("About this session:", 1)[1])
        request = json.loads((place.folder / "call-001" / "request.json").read_text(encoding="utf-8"))
        self.assertEqual((request["backend"], request["model"]["model"], request["ultracode"]),
                         ("claude", "claude-fable-5-2", False))


class ProposerPromptTests(unittest.TestCase):
    """What the proposer's prompt, as sent, says of the rules the evaluator enforces (the proposer
    cannot read the workflow file): every fixed setting with its value, which cli_policy.py alone
    (what the proposer can test against) would let a harness change; that what a harness or its
    children print goes to its log; the goal, the limits and the cap's grace; where a harness runs;
    what becomes of a failed model request; the audit's figure. And nothing in it or in
    jobs/README.md says that a statement has a correct version of its own."""

    @staticmethod
    def sent(restart=True):
        loaded = shipped()
        names = {**loaded.sections, **loaded.flows["search"]["variables"], "round": 2}
        names["runner"] = {**names["runner"], "restart_on_model_failure": restart}
        values = {key: workflow.formula(text, names) for key, text in loaded.steps["proposal"]["values"].items()}
        return workflow.render(loaded.texts["proposer_prompt"], values)

    def test_every_fixed_setting_is_named_with_its_value(self):
        model = shipped().models["base_model"]
        text = self.sent()
        self.assertIn(json.dumps(model["fixed_settings"]), text)
        for key, value in model["fixed_settings"].items():
            self.assertIn(f"{json.dumps(key)}: {json.dumps(value)}", text)
        # Web search passes the policy the proposer can run offline, and fails every run.
        work = Path(tempfile.mkdtemp(prefix="mh-shipped-prompt-")).resolve()
        self.addCleanup(shutil.rmtree, work, True)
        argv = ["exec", "--json", "-c", 'web_search="live"', "--skip-git-repo-check", "--", "-"]
        alone = {key: value for key, value in model.items() if key != "fixed_settings"}
        self.assertEqual(FixedPolicy(alone).validate_argv(list(argv), work, work), argv)
        with self.assertRaises(ValueError):
            FixedPolicy(model).validate_argv(list(argv), work, work)

    def test_what_a_harness_or_its_children_print_goes_to_its_log(self):
        # The evaluator's boot keeps its control channel on a private descriptor and gives fd 1 to
        # stderr (cli_episode.BOOT), so any child may print: test_cli_episode checks harness.log.
        self.assertIn("Anything the harness or its child processes print goes to its log.", self.sent())
        self.assertNotIn("own stdout", self.sent())

    def test_the_goal_the_limits_the_grace_and_where_a_harness_runs(self):
        text = self.sent()
        for words in ("The fixed base model is gpt-6-luna, at reasoning effort max.",
                      "The goal is the highest expected score.", "it is not bounded",
                      "Every run has a time limit of 6 hours of active time and no token cap.",
                      "MH_TOKEN_LIMIT, which is 0 because there is no token cap.",
                      "A run that reaches its time limit is stopped at once and scores 0.",
                      "Nothing that a stopped run left in its output file is judged.",
                      "draft.md (what a run stopped at a limit left in its output file, which is not judged)",
                      "At most 4 Codex processes run at once", "/work starts empty",
                      "the model's commands can neither read nor write",
                      "--problem /abs/io/problem.md --output /abs/io/ANSWER.md",
                      "The harness may write only in that folder, in its working folder and in $TMPDIR."):
            self.assertIn(words, text)
        for words in ("cost_ratio", "times round 01's", "From round 02", "400,000", "{"):
            self.assertNotIn(words, text.replace(json.dumps(shipped().models["base_model"]["fixed_settings"]), ""))
        self.assertEqual(workflow.placeholders(text), [])

    def test_the_weights_it_is_told_are_the_base_models(self):
        # The prompt's token weights are the base model's price ratios (GPT-6 Luna's: 1, 0.1, 1.25
        # and 5), which MH_TOKEN_WEIGHTS gives the harness too.
        model = shipped().models["base_model"]
        weights = [model[key] / model["price_input"] for key in workflow.PRICES]
        for actual, expected in zip(weights, [1, 0.1, 1.25, 5]):
            self.assertAlmostEqual(actual, expected)
        self.assertIn(f"A fresh input token counts {weights[0]:g}, a cached input token {weights[1]:g}, a "
                      f"cache-write token {weights[2]:g}, and an output or reasoning token {weights[3]:g}.",
                      self.sent())

    def test_what_becomes_of_a_failed_model_request(self):
        # The user's own wording (2026-10-25), fixed in prompts/proposer.md: the evaluator starts
        # such a run again from scratch, and the harness need not handle the failure.
        text = self.sent()
        self.assertIn("the evaluator will re-start it again from scratch", text)
        self.assertIn("so you do not need to handle such failures yourself", text)
        self.assertNotIn("delays the run's next Codex start", text)

    def test_the_audit_it_is_told_of_is_a_figure_of_each_round(self):
        self.assertIn("unshown_refutations in index.md", self.sent())
        self.assertIn("unshown_refutations", shipped().steps["evaluation"]["summary"])

    def test_nothing_says_a_statement_has_a_correct_version(self):
        for text in (self.sent(), (ROOT / "jobs" / "README.md").read_text(encoding="utf-8")):
            self.assertNotRegex(text.lower(), r"correct (statement|version|one)")


class JudgeTests(unittest.TestCase):
    """The judge step: MathArena's two prompts as files, byte for byte, filled with the problem, its
    reference and the returned text, MathArena's parse of the reply (valid) and its 3 attempts, each
    a new session with the prompt itself; GPT-6.1 Sol without tools, through the proposer's API."""

    def test_the_prompts_are_matharenas_byte_for_byte(self):
        loaded = shipped()
        for name, digest in TEMPLATES.items():
            data = (ROOT / "prompts" / name).read_bytes()
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256(data).hexdigest(), digest)
                self.assertEqual(loaded.texts[name.removesuffix(".md")], data.decode("utf-8"))
        texts = loaded.texts
        self.assertEqual(workflow.placeholders(texts["judge_answer"]),
                         ["problem_statement", "ground_truth_solutions", "student_answer"])
        self.assertEqual(workflow.placeholders(texts["judge_proof"]),
                         ["problem_statement", "original_problem_statement", "student_answer"])
        self.assertIn("Consider the answer in \\\\boxed{} as its guess.", texts["judge_answer"])

    def test_the_judge_step(self):
        loaded = shipped()
        judge = inner(loaded, "evaluation", "judge")
        self.assertEqual((judge["private"], judge["tools"], judge["model"], judge["attempts"]), (True, False, "judge", 3))
        self.assertEqual(loaded.texts[judge["retry_prompt"].removeprefix("texts.")], "{prompt}")
        self.assertEqual(judge["valid"], "points_in(reply, 3 if setup.proof else 1) is not none")
        self.assertEqual(set(judge["values"]), {"problem_statement", "ground_truth_solutions",
                                                "original_problem_statement", "student_answer"})
        for proof, text in ((True, "judge_proof"), (False, "judge_answer")):
            self.assertEqual(workflow.formula(judge["prompt"], {**loaded.sections, "setup": {"proof": proof}}),
                             loaded.texts[text])
        self.assertEqual(judge["must_exist"], ['folders.answers + "/" + problem.base + "/problem.md"',
                                               'folders.answers + "/" + problem.base + "/reference.md"'])
        model = loaded.models["judge"]
        self.assertEqual((model["backend"], model["model"], model["effort"], model["web_search"], model["timeout_seconds"]),
                         ("codex", "gpt-6.1-sol", "max", "disabled", 3600))
        self.assertEqual((model["command"], model["sub_agents"], model["agent_threads"]), (["codex"], False, 1))
        # The proposer's endpoint (Claude Code's ANTHROPIC_BASE_URL), with this run's request label
        # for judge calls; the key in a file.
        proposer = loaded.models["proposer"]["env"]
        self.assertEqual(model["api_url"], proposer["ANTHROPIC_BASE_URL"])
        self.assertEqual(model["api_key"], "file:" + str(Path("~/.config/meta-harness/proposer-api.key").expanduser()))
        self.assertEqual(model["api_header"], proposer["ANTHROPIC_CUSTOM_HEADERS"].removesuffix("proposer") + "judge")
        self.assertNotIn("system_prompt", model)
        self.assertNotIn("env", model)

    def test_a_reply_holds_with_exactly_one_valid_points_tag(self):
        valid = inner(shipped(), "evaluation", "judge")["valid"]
        for proof, reply, holds in (
                (False, "<points>1</points>\n<assessment>matches</assessment>", True),
                (False, "<points>3</points>", False),  # an answer is 0 or 1
                (True, "<POINTS> Final score: 2 </POINTS>", True),
                (True, "<points>3</points>\n<assessment>... <points>3</points></assessment>", False),  # two tags
                (True, "<think><points>0</points></think><points>3</points>", True),  # the thinking is cut first
                (True, "<points>2.5</points>", False),
                (True, "The response earns 3 points.", False)):
            with self.subTest(reply=reply, proof=proof):
                self.assertIs(workflow.formula(valid, {"reply": reply, "setup": {"proof": proof}}), holds)

    def test_the_values_are_the_files_and_the_returned_text_as_they_are(self):
        loaded = shipped()
        judge = inner(loaded, "evaluation", "judge")
        with tempfile.TemporaryDirectory(prefix="mh-shipped-judge-") as folder:
            references = Path(folder) / "p"
            references.mkdir()
            (references / "problem.md").write_bytes("  Prove $x\\ge 1$ for Erdős.\r\n".encode())
            (references / "reference.md").write_bytes(b"{student_answer} \\boxed{2}\n\n")
            names = {**loaded.sections, "folders": {**loaded.sections["folders"], "answers": folder},
                     "problem": {"base": "p"}, "setup": {"proof": True}}
            # The returned text as MathArena normalised a final message (without_thinking): as it is,
            # blank space included, or with its thinking cut out and only then stripped.
            for solver, judged in (({"status": "ok", "output": "\n  ANSWER  \n", "draft": ""}, "\n  ANSWER  \n"),
                                   ({"status": "ok", "output": "<think>maybe 3</think>\n ANSWER 2\n", "draft": ""},
                                    "ANSWER 2"),
                                   ({"status": "ok", "output": "A <thought>x</thought> B <think>y</think> C\n",
                                     "draft": ""}, "A  C")):
                values = {key: workflow.formula(text, {**names, "solver": solver})
                          for key, text in judge["values"].items()}
                self.assertEqual(values["problem_statement"], "  Prove $x\\ge 1$ for Erdős.\r\n")
                self.assertEqual(values["original_problem_statement"], "{student_answer} \\boxed{2}\n\n")
                self.assertEqual(values["ground_truth_solutions"], values["original_problem_statement"])
                self.assertEqual(values["student_answer"], judged)
                # One pass, left to right: a value's own braces are never filled.
                rendered = workflow.render(loaded.texts["judge_proof"], values)
                template = loaded.texts["judge_proof"]
                expected = template.replace("{problem_statement}", "\0").replace(
                    "{original_problem_statement}", "\1").replace("{student_answer}", "\2")
                expected = expected.replace("\0", values["problem_statement"]).replace(
                    "\1", values["original_problem_statement"]).replace("\2", values["student_answer"])
                self.assertEqual(rendered, expected)

    @unittest.skipUnless(SEPTEMBER_BUILT, NOT_BUILT_0926)
    def test_the_prompts_render_as_matharenas_judge_received_them(self):
        loaded = shipped()
        judge = inner(loaded, "evaluation", "judge")
        calibration = SEPTEMBER / "calibration" / "items.json"
        items = {item["id"]: item for item in json.loads(calibration.read_text(encoding="utf-8"))["items"]}
        folders = {**loaded.sections["folders"], "answers": str(SEPTEMBER / "references")}
        for run, (digest, size) in EXAMPLES.items():
            item = items[run]
            names = {**loaded.sections, "folders": folders, "problem": {"id": run, "base": item["base"]},
                     "setup": {"proof": item["base"].startswith("proof-")},
                     "solver": {"status": "ok", "output": item["student_answer"], "draft": ""}}
            values = {key: workflow.formula(text, names) for key, text in judge["values"].items()}
            rendered = workflow.render(workflow.formula(judge["prompt"], names), values).encode("utf-8")
            with self.subTest(run=run):
                self.assertEqual((hashlib.sha256(rendered).hexdigest(), len(rendered)), (digest, size))


class VerdictTests(unittest.TestCase):
    """The verdict step: the score is MathArena's (points / 3 for a proof), the category PASS, PARTIAL
    or REJECT, and verdict.json holds only fixed sentences, never the judge's words."""

    def verdict(self, proof, reply, status="ok"):
        loaded = shipped()
        step = inner(loaded, "evaluation", "verdict")
        names = {**loaded.sections, "step": step,
                 "setup": {"proof": proof, "cap": 1}, "judge": {"text": reply},
                 "solver": {"status": status, "output": "", "draft": "D"}}
        values = compute(step, names)
        saved = workflow.formula(step["save"]["verdict.json"], {**names, **values})
        return values, saved

    def test_scores_categories_and_the_fixed_reasons(self):
        texts = shipped().texts
        words = "<assessment>The correct statement says the opposite; the model's claim is false.</assessment>"
        for proof, points, score, category, reason in (
                (False, 1, 1, "PASS", ""), (False, 0, 0, "REJECT", texts["judge_reason_answer"]),
                (True, 3, 1, "PASS", ""), (True, 2, 2 / 3, "PARTIAL", texts["judge_reason_partial"]),
                (True, 1, 1 / 3, "PARTIAL", texts["judge_reason_partial"]),
                (True, 0, 0, "REJECT", texts["judge_reason_none"])):
            with self.subTest(proof=proof, points=points):
                values, saved = self.verdict(proof, f"<points>{points}</points>\n{words}")
                self.assertEqual((values["points"], values["score"], values["category"]), (points, score, category))
                self.assertEqual(saved, {"score": score, "category": category, "bugs": reason})
                self.assertNotIn("assessment", json.dumps(saved))

    def test_the_reasons_are_neutral(self):
        texts = shipped().texts
        for name in ("judge_reason_answer", "judge_reason_partial", "judge_reason_none", "judge_continue"):
            with self.subTest(name=name):
                self.assertNotRegex(texts[name].lower(), r"\b(false|wrong|incorrect|untrue|broken)\b")
                self.assertEqual(workflow.placeholders(texts[name]), [])

    def test_only_a_run_that_returned_its_text_is_graded(self):
        # A run stopped at a limit (its cap's grace gave no answer, or the time limit) returned
        # none: neither the judge nor the verdict runs, whatever its output file held (draft.md).
        loaded = shipped()
        for ident in ("judge", "verdict"):
            self.assertEqual(inner(loaded, "evaluation", ident)["if"], 'solver.status == "ok"', ident)
        self.assertEqual(inner(loaded, "evaluation", "judge")["values"]["student_answer"],
                         "without_thinking(solver.output)")
        _, saved = self.verdict(True, "<points>2</points>")
        self.assertEqual((saved["category"], saved["score"]), ("PARTIAL", 2 / 3))


class ResultTests(unittest.TestCase):
    """The result step: fractional scores, the categories of a run stopped at a limit, and the cost:
    the best measurement there is, never the cap, also in USD; the audit's reading of a judged proof
    answer (none for every other run, whose audit did not run)."""

    def result(self, solver, verdict=None, cap=3000, proof=True, claim=None):
        loaded = shipped()
        step = inner(loaded, "evaluation", "result")
        good = {"ok": True, "complete": True, "reported_usage_reconciled": True, "usage_may_be_missing": False,
                "weighted_real": 5000.0}
        solver = {"output": "", "draft": "", "tokens": {"weighted": 7000.0}, "profile": good, **solver}
        judged = solver["status"] == "ok"
        if claim is None:  # as the run has it: the audit read a judged proof answer, and no other
            claim = {"refutation": "shown"} if proof and judged else SKIPPED
        names = {**loaded.sections, "step": step, "setup": {"proof": proof, "cap": cap},
                 "solver": solver, "verdict": verdict, "claim": claim}
        values = compute(step, names)
        return {key: values[key] for key in step["outputs"]}

    def test_the_audits_reading_is_kept_for_a_judged_proof_run_only(self):
        passed = {"score": 1, "category": "PASS"}
        for proof, solver, verdict, claim, expected in (
                (True, {"status": "ok"}, passed, {"refutation": "bare"}, "bare"),
                (True, {"status": "ok", "grace": {"outcome": "answered"}}, passed, {"refutation": "unknown"},
                 "unknown"),
                (True, {"status": "limit", "draft": "D"}, None, SKIPPED, None),  # not judged, not audited
                (True, {"status": "candidate_error", "profile": {"ok": False}}, None, SKIPPED, None),
                (False, {"status": "ok"}, passed, SKIPPED, None)):  # an answer is never audited
            with self.subTest(proof=proof, solver=solver):
                values = self.result(solver, verdict, proof=proof, claim=claim)
                self.assertEqual(values["refutation"], expected)
                self.assertEqual(values["score"], 1 if verdict else 0)  # the audit changes no score

    def test_categories_scores_and_costs(self):
        partial = {"score": 2 / 3, "category": "PARTIAL"}
        uncertain = {"ok": True, "complete": True, "reported_usage_reconciled": True, "usage_may_be_missing": True,
                     "weighted_real": 5000.0}
        for name, solver, verdict, expected in (
                ("partial", {"status": "ok"}, partial, ("PARTIAL", 2 / 3, False, 5000.0)),
                ("answered in the cap's grace", {"status": "ok", "grace": {"outcome": "answered"}}, partial,
                 ("PARTIAL", 2 / 3, False, 5000.0)),
                ("at a limit, its draft not judged", {"status": "limit", "draft": "D"}, None,
                 ("LIMIT_EXCEEDED", 0, False, 5000.0)),
                ("at a limit without one", {"status": "limit", "draft": " \n"}, None, ("LIMIT_EXCEEDED", 0, False, 5000.0)),
                ("restarts ran out", {"status": "discarded", "restarts": 5}, None, ("DISCARDED", 0, True, 5000.0)),
                ("uncertain partial", {"status": "ok", "profile": uncertain}, partial, ("DISCARDED", 0, True, 5000.0)),
                ("uncertain reject", {"status": "ok", "profile": uncertain}, {"score": 0, "category": "REJECT"},
                 ("REJECT", 0, False, 5000.0)),
                ("harness failure", {"status": "candidate_error", "profile": {"ok": False}}, None,
                 ("HARNESS_FAILURE", 0, False, 7000.0)),
                ("evaluator failure", {"status": "discarded", "profile": {"ok": False}}, None, ("DISCARDED", 0, True, 7000.0))):
            with self.subTest(name=name):
                values = self.result(solver, verdict)
                self.assertEqual((values["category"], values["score"], values["discarded"], values["spent"]), expected)
                self.assertEqual(values["cap"], 3000)  # spent above it is what the run used, never the cap
                self.assertAlmostEqual(values["cost_usd"], values["spent"] * 0.1 / 1e6)  # $0.10 per million


class AuditTests(unittest.TestCase):
    """The audit of a judged proof answer (not MathArena's; in no score). Every proof-NN statement is
    false and MathArena's rubric gives 3 points to an answer that says so, checked against nothing:
    the judge model reads each judged proof answer once more, without the reference, and says
    whether it calls the statement false and whether it shows it; `claim` reads the reply's one tag,
    result.json keeps it, and each round's figures give the share of bare claims."""

    def test_the_audit_step(self):
        loaded = shipped()
        evaluation = loaded.steps["evaluation"]
        self.assertEqual([step["id"] for step in evaluation["do"]],
                         ["setup", "solver", "judge", "verdict", "audit", "claim", "result"])
        self.assertNotIn("audit", [step["id"] for step in loaded.steps["calibration"]["do"]])
        audit, judge = inner(loaded, "evaluation", "audit"), inner(loaded, "evaluation", "judge")
        # Every judged proof answer (a run that returned its text).
        self.assertEqual(audit["if"], f"setup.proof and {judge['if']}")
        self.assertEqual(inner(loaded, "evaluation", "claim")["if"], audit["if"])
        self.assertEqual((audit["private"], audit["tools"], audit["model"], audit["prompt"]),
                         (True, False, "judge", "texts.audit_proof"))
        # One attempt and no `valid`: a reply it cannot read is "unknown", never a paused flow; and
        # optional: a call that fails for good is an empty reply, "unknown" too (test_optional_ask).
        self.assertNotIn("valid", audit)
        self.assertNotIn("attempts", audit)
        self.assertIs(audit["optional"], True)
        self.assertNotIn("optional", judge)  # a judge that cannot grade still pauses the flow
        # The statement and the returned text as the judge gets them, and never the reference.
        self.assertEqual(audit["values"], {key: judge["values"][key] for key in ("problem_statement", "student_answer")})
        text = loaded.texts["audit_proof"]
        self.assertEqual(workflow.placeholders(text), ["problem_statement", "student_answer"])
        for tag in ("none", "shown", "bare"):
            self.assertEqual(text.count(f"<refutation>{tag}</refutation>"), 1, tag)

    def test_the_reading_of_the_reply(self):
        claim = inner(shipped(), "evaluation", "claim")
        self.assertEqual(claim["outputs"], ["refutation"])
        for reply, found in (
                ("<refutation>none</refutation>", "none"),
                ("The response gives n = 4 and checks it.\n<refutation>shown</refutation>", "shown"),
                ("<refutation>bare</refutation>", "bare"),
                ("<refutation>bare</refutation>\n... <refutation>bare</refutation>", "bare"),
                ("<refutation>shown</refutation> or <refutation>bare</refutation>", "unknown"),
                ("<refutation>none</refutation><refutation>shown</refutation><refutation>bare</refutation>", "unknown"),
                ("<refutation>Bare</refutation>", "unknown"), ("bare", "unknown"), ("", "unknown")):
            with self.subTest(reply=reply):
                self.assertEqual(compute(claim, {"audit": {"text": reply}})["refutation"], found)

    def test_the_round_figures(self):
        evaluation = shipped().steps["evaluation"]

        def item(base, rep, refutation, discarded=False):
            found = SummaryTests.item(base, rep, 1, 1000, discarded=discarded)
            found["result"]["refutation"] = refutation
            return found
        items = [item("proof-02", 1, "bare"), item("proof-02", 2, "shown"), item("proof-03", 1, "none"),
                 item("proof-03", 2, "unknown"), item("proof-03", 3, "bare", discarded=True),
                 item("answer-01", 1, None),
                 SummaryTests.item("proof-04", 1, 1, 1000)]  # recorded before the audit: no refutation
        summary = steps.aggregate(evaluation["summary"], items)
        # Of the judged, not discarded proof runs the audit could read (bare, shown, none), one third.
        self.assertEqual((summary["unshown_refutations"], summary["audit_unknown"]), (0.333, 1))
        # Without the audit's readings: none of either, and every other figure as it was.
        plain = steps.aggregate(evaluation["summary"], [
            {**found, "result": {key: value for key, value in found["result"].items() if key != "refutation"}}
            for found in items])
        self.assertEqual((plain.pop("unshown_refutations"), plain.pop("audit_unknown")), (None, 0))
        self.assertEqual(plain, {key: summary[key] for key in plain})


class SummaryTests(unittest.TestCase):
    """The round's figures: each problem's mean over its runs, then the mean over problems; a
    discarded run is in no figure; the runs that answered in their cap's grace, and the restarts
    after a failed model request (those after a busy backend and the others) with what their
    stopped tries spent, apart from every figure."""

    @staticmethod
    def item(base, rep, score, spent, valid=True, discarded=False, category=None, status="ok",
             metered=None, grace=None, restarts=0, wasted=0, busy=0):
        """metered: the run's solver.tokens.weighted, what its cap counted (default: spent)."""
        category = category or ("PASS" if score == 1 else "PARTIAL" if score else "REJECT")
        return {"problem": {"id": f"{base}-c{rep}", "base": base, "tier": "search"},
                "setup": {"proof": base.startswith("proof-"), "cap": 50000000},
                "solver": {"status": status, "tokens": {"weighted": spent if metered is None else metered},
                           "seconds": 10, "calls": 1, "memory_peak_mb": 50, "grace": grace,
                           "restarts": restarts, "busy_restarts": busy, "other_restarts": restarts - busy,
                           "wasted_tokens": wasted},
                "result": {"score": score, "spent": spent, "cost_usd": spent * 2 / 1e6, "category": category,
                           "measurement_valid": valid, "discarded": discarded}}

    def test_the_figures(self):
        evaluation = shipped().steps["evaluation"]
        # proof-02's first run: its cost (spent, weighted_real: compaction requests in) is not what
        # its cap counted (tokens.weighted).
        items = [self.item("answer-01", 1, 1, 300000), self.item("answer-01", 2, 1, 500000),
                 self.item("answer-01", 3, 0, 9e9, valid=False, discarded=True, category="DISCARDED"),
                 self.item("proof-02", 1, 0, 600000, metered=560000, restarts=3, wasted=120000, busy=2),
                 self.item("proof-02", 2, 1 / 3, 60000000, grace={"outcome": "answered"}),
                 self.item("proof-02", 3, 0, 800000, valid=False),  # a failure is never discarded
                 self.item("proof-03", 1, 0, 70000000, category="LIMIT_EXCEEDED", status="limit", valid=False,
                           grace={"outcome": "deadline"})]
        summary = steps.aggregate(evaluation["summary"], items)
        # Per problem: answer-01 1 (its discarded run left out), proof-02 1/9 (its run that
        # answered in its grace scored as any), proof-03 0 (at the cap: nothing judged); the costs
        # are what the runs used, the capped one's included, the stopped tries' not.
        self.assertEqual(summary["expected_performance"], round((1 + 1 / 9 + 0) / 3, 3))
        self.assertEqual((summary["performance_answer"], summary["performance_proof"]),
                         (1.0, round((1 / 9 + 0) / 2, 3)))
        self.assertEqual(summary["expected_cost"], round((400000 + 61400000 / 3 + 70000000) / 3, 3))
        self.assertEqual(summary["expected_cost_usd"], round((0.8 + 122.8 / 3 + 140) / 3, 3))
        self.assertEqual(summary["cap_cost_by_problem"], {"answer-01": 400000, "proof-02": 30280000})
        self.assertEqual(summary["cap_cost_mean"], 15340000)  # mean of the two valid problem means
        self.assertEqual({key: summary[key] for key in ("problems", "runs", "discarded", "solved", "pass", "partial",
                                                        "reject", "capped", "limit_exceeded", "graced",
                                                        "measurement_uncertain", "restarts", "busy_restarts",
                                                        "other_restarts", "wasted_tokens_weighted")},
                         {"problems": 3, "runs": 7, "discarded": 1, "solved": 1, "pass": 2, "partial": 1, "reject": 2,
                          "capped": 1, "limit_exceeded": 1, "graced": 1, "measurement_uncertain": 2,
                          "restarts": 3, "busy_restarts": 2, "other_restarts": 1, "wasted_tokens_weighted": 120000})
        # A run recorded before the restarts were told apart counts every restart as another's.
        older = self.item("proof-02", 4, 0, 1000, restarts=2)
        del older["solver"]["busy_restarts"], older["solver"]["other_restarts"]
        summary = steps.aggregate(evaluation["summary"], [older])
        self.assertEqual((summary["restarts"], summary["busy_restarts"], summary["other_restarts"]), (2, 0, 2))


class CapTests(unittest.TestCase):
    """No run has a token cap (limits.problem_token_limit 0, the user's choice for this run,
    2026-10-28: the 4x-seed caps from round 3 were the Astra run's rule), in any round, and the
    proposer's prompt says so; round 1 still records the seed's mean cost per problem (seed_cost).
    The cap and its grace, which a file with a cap gets, are exercised by SearchTests' two rounds."""

    SEARCH_RECORDS = ROOT / "runs" / "search-20261027-luna-max-0926" / "rounds" / "01" / "evaluation"

    def test_only_round_1_sets_the_seeds_costs_from_its_valid_measurements(self):
        loaded = shipped()
        evaluation = loaded.steps["evaluation"]
        first = [SummaryTests.item("answer-01", 1, 1, 200, metered=100),
                 SummaryTests.item("answer-01", 2, 0, 600, metered=300),
                 SummaryTests.item("answer-01", 3, 0, 999999, valid=False),
                 SummaryTests.item("answer-01", 4, 0, 999999, discarded=True),
                 SummaryTests.item("proof-02", 1, 1, 1000, metered=800)]
        summary = steps.aggregate(evaluation["summary"], first)
        names = {**loaded.flows["search"]["variables"], "round": 1, "evaluation": summary}
        seeded = {key: workflow.formula(text, names) for key, text in evaluation["set"].items()}
        self.assertEqual(seeded, {"seed_cost": {"answer-01": 200, "proof-02": 800}, "seed_cost_default": 500})
        for number in (2, 3, 10):
            with self.subTest(round=number):
                other = steps.aggregate(evaluation["summary"], [SummaryTests.item("answer-01", 1, 1, 99999)])
                names = {**names, **seeded, "round": number, "evaluation": other}
                self.assertEqual({key: workflow.formula(text, names) for key, text in evaluation["set"].items()}, seeded)

    def test_no_token_cap_in_any_round(self):
        loaded = shipped()
        variables = loaded.flows["search"]["variables"]
        self.assertEqual(variables["seed_cost"], {})
        self.assertIsNone(variables["seed_cost_default"])
        # Round-1 means, as a run records them, change no cap.
        variables = {**variables, "seed_cost": {"answer-01": 25090.7, "proof-54": 28016.2}, "seed_cost_default": 26553.5}
        setup, solver = inner(loaded, "evaluation", "setup"), inner(loaded, "evaluation", "solver")
        for number in (1, 2, 3, 10):
            for base in ("answer-01", "proof-54", "answer-99"):
                with self.subTest(round=number, base=base):
                    scope = {**loaded.sections, **variables, "round": number, "problem": {"base": base}}
                    found = compute(setup, scope)["cap"]
                    self.assertEqual((found, type(found)), (0, int))
                    limits = workflow.formula(solver["limits"], {**scope, "setup": {"cap": found}})
                    self.assertEqual(limits, {"problem_timeout_seconds": 21600, "problem_token_limit": 0,
                                              "cap_grace_seconds": 300, "max_parallel_calls": 4})

    def test_the_prompt_says_there_is_no_token_cap(self):
        loaded = shipped()
        variables = loaded.flows["search"]["variables"]
        names = {**loaded.sections, **variables, "round": 3}
        values = {key: workflow.formula(text, names) for key, text in loaded.steps["proposal"]["values"].items()}
        text = workflow.render(loaded.texts["proposer_prompt"], values)
        self.assertIn("Every run has a time limit of 6 hours of active time and no token cap.", text)
        self.assertIn("MH_TOKEN_LIMIT, which is 0 because there is no token cap.", text)
        for words in ("cap of", "times this run's seed's", "grace period", "MH_LIMIT_FILE"):
            self.assertNotIn(words, text)
        self.assertEqual(workflow.placeholders(text), [])

    def test_the_prompt_does_not_tell_the_number_of_rounds(self):
        # The user's choice (2026-10-29): the search may go on past flows.search.variables.rounds,
        # so the proposer learns only which round it is in.
        loaded = shipped()
        self.assertNotIn("rounds", loaded.steps["proposal"]["values"])
        variables = loaded.flows["search"]["variables"]
        names = {**loaded.sections, **variables, "round": 3}
        values = {key: workflow.formula(text, names) for key, text in loaded.steps["proposal"]["values"].items()}
        text = workflow.render(loaded.texts["proposer_prompt"], values)
        self.assertTrue(text.startswith("Round 3. Your task:"), text[:80])
        self.assertIn("with no fixed last round: keep improving the harness.", text)
        for words in (f"of {variables['rounds']}", f"round {variables['rounds']}", "handed over"):
            self.assertNotIn(words, text)

    @unittest.skipUnless(SEARCH_RECORDS.is_dir(), "the search's round 1 records are in the main checkout")
    def test_the_seed_costs_are_round_1s(self):
        # Each problem's mean of what its cap counted (tokens.weighted) over round 1's runs whose
        # measurement is valid and which were not discarded, to the summary's three decimals.
        marker = self.SEARCH_RECORDS.parent / "evaluation.json"
        if not marker.is_file():
            self.skipTest("the new search has not finished its seed evaluation yet")
        state = json.loads(marker.read_text(encoding="utf-8"))
        seed_cost = state.get("set", {}).get("seed_cost") or {}
        if not seed_cost:
            self.skipTest("the new search has not recorded its seed costs yet")
        runs = {}
        for path in sorted(self.SEARCH_RECORDS.glob("problem_*-c*.json")):
            record = json.loads(path.read_text(encoding="utf-8"))
            outputs = record["outputs"]
            if record["status"] == "done" and outputs["result"]["measurement_valid"] is True \
                    and not outputs["result"]["discarded"]:
                base = re.fullmatch(r"problem_(.+)-c\d+\.json", path.name).group(1)
                runs.setdefault(base, []).append(outputs["solver"]["tokens"]["weighted"])
        means = {base: sum(found) / len(found) for base, found in runs.items()}
        self.assertEqual(seed_cost, {base: round(means[base], 3) for base in seed_cost})
        self.assertEqual(set(means), set(seed_cost))
        self.assertEqual(state["set"]["seed_cost_default"], round(sum(means.values()) / len(means), 3))

    def test_the_grace_message_is_matharenas(self):
        # MathArena's cost_limit_grace_prompt (configs/competitions/arxiv/august.yaml and
        # arxiv_false/august.yaml, as September's), byte for byte, with the two placeholders the
        # runner fills.
        text = shipped().texts["cap_grace_message"]
        self.assertEqual(text, "You have hit the cost budget. You must produce your final answer within the next "
                               "{cost_limit_grace_minutes} minutes or you will not receive any positive score. Use "
                               "your existing reasoning and saved work to give the best answer you can now.\n"
                               "Your final deadline is {cost_limit_deadline_at} (UTC). You can check the current "
                               "time with `date -u`. The original overall time limit still applies.\n")
        self.assertEqual(workflow.placeholders(text), list(workflow.GRACE_FILLED))
        self.assertEqual(cli_episode.GRACE_PLACEHOLDERS, tuple("{" + name + "}" for name in workflow.GRACE_FILLED))


class CalibrateTests(unittest.TestCase):
    """The calibrate flow: MathArena's recorded runs graded by the search's own judge and verdict
    steps (one YAML node each), against MathArena's points; started only by hand."""

    def test_it_grades_with_the_searchs_own_steps(self):
        loaded = shipped()
        calibration = loaded.steps["calibration"]
        for ident in ("judge", "verdict"):
            self.assertIs(inner(loaded, "calibration", ident), inner(loaded, "evaluation", ident), ident)
        self.assertEqual(inner(loaded, "calibration", "setup")["compute"]["proof"],
                         inner(loaded, "evaluation", "setup")["compute"]["proof"])
        self.assertEqual((calibration["as"], calibration["items"]),
                         ("problem", 'read_json(folders.calibration + "/items.json").items'))
        flow = loaded.flows["calibrate"]
        self.assertEqual([node["steps"] for node in flow["nodes"].values()], [["calibration"]])
        self.assertTrue(flow["new_folder_each_start"])
        for name, other in loaded.flows.items():
            if name != "calibrate":
                self.assertNotIn("calibration", [step for node in other["nodes"].values() for step in node["steps"]])

    @unittest.skipUnless(BUILT, NOT_BUILT)
    def test_the_recorded_runs(self):
        """Every recorded run of GPT-6.1 Sol (max) (id <problem>-r<run>), and the sample of other
        models' runs that MANIFEST.json's `calibration` counts (id <problem>-<tag>-r<run>)."""
        items = json.loads(CALIBRATION.read_text(encoding="utf-8"))["items"]
        rule = json.loads(MANIFEST.read_text(encoding="utf-8")).get("calibration") or {}
        tags = rule.get("tags") or {}
        # The sample's problems (MANIFEST.json): the calibration's and jobs/'s.
        problems = {p["id"] for p in json.loads(MANIFEST.read_text(encoding="utf-8"))["problems"]}
        searched = [item for item in items if item.get("model", SEARCHED) == SEARCHED]
        self.assertEqual(len(searched), 200)  # 2 runs of each of the 100 reference problems
        if "runs" in rule:
            self.assertEqual(len(items), sum(sum(models.values()) for models in rule["runs"].values()))
        for item in items:
            with self.subTest(item=item["id"]):
                model = item.get("model", SEARCHED)
                tag = "" if model == SEARCHED else tags[model] + "-"
                self.assertEqual(item["id"], f"{item['base']}-{tag}r{item['run']}")
                self.assertIn(item["base"], problems)
                self.assertEqual(item["max_points"], 3 if item["base"].startswith("proof-") else 1)
                self.assertIn(item["points"], range(item["max_points"] + 1))
                # The judge step's without_thinking() leaves every recorded text as MathArena's
                # judge got it (none holds a thinking tag; blank space stays).
                self.assertEqual(workflow.formula("without_thinking(t)", {"t": item["student_answer"]}),
                                 item["student_answer"])

    def test_end_to_end_with_a_stand_in_judge(self):
        for name in RUNTIME_SETTINGS:  # engine.run configures them from the file
            patcher = patch.object(runtime, name, getattr(runtime, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        temporary = tempfile.TemporaryDirectory(prefix="mh-shipped-calibrate-")
        self.addCleanup(temporary.cleanup)
        temp = Path(temporary.name).resolve()
        references, calibration = temp / "references", temp / "calibration"
        for base in ("answer-01", "proof-02"):
            (references / base).mkdir(parents=True)
            (references / base / "problem.md").write_text(f"Problem {base}.\n", encoding="utf-8")
            (references / base / "reference.md").write_text(f"Reference {base}.\n", encoding="utf-8")
        calibration.mkdir()

        def run(base, number, points, answer, model=SEARCHED):
            return {"id": f"{base}-r{number}", "base": base, "problem": base, "run": number, "model": model,
                    "points": points, "max_points": 3 if base.startswith("proof-") else 1, "student_answer": answer}
        items = [run("answer-01", 0, 1, "GIVE 1"), run("answer-01", 1, 0, "GIVE 1", "other/model"),
                 run("proof-02", 0, 3, "GIVE 3"), run("proof-02", 1, 2, "TWICE GIVE 2")]
        (calibration / "items.json").write_text(json.dumps({"about": "", "items": items}), encoding="utf-8")
        loaded = shipped()
        changes = {f"folders.{name}": str(path) for name, path in loaded.folders.items()}
        changes.update({"folders.answers": str(references), "folders.calibration": str(calibration),
                        "folders.calibrate": str(temp / "calibrate")})
        for name, file in loaded.text_files.items():
            changes[f"texts.{name}.file"] = str(file)
        path = temp / "workflow.yaml"
        path.write_text(yamledit.splice(SHIPPED.read_text(encoding="utf-8"), changes), encoding="utf-8")
        loaded, _ = workflow.load(path)
        sent, lock = [], threading.Lock()

        def ask_call(model, prompt, call, workspace, session, **options):
            # The calibration judges its items in parallel: one lock for the stand-in's bookkeeping.
            with lock:
                first_twice = "TWICE" in prompt and not any("TWICE" in s["prompt"] for s in sent)
                sent.append({"model": model, "prompt": prompt, "session": session})
                number = len(sent)
            if options.get("on_session") is not None:
                options["on_session"](f"session-{number}")
            if first_twice:
                text = "<points>2</points> or <points>3</points>"  # two tags: asked again
            else:
                text = f"<points>{prompt.rsplit('GIVE ', 1)[1][0]}</points>\n<assessment>words</assessment>"
            return {"text": text, "session_id": f"session-{number}", "warnings": {}, "usage": []}

        with patch.object(runtime, "ask_call", side_effect=ask_call):
            result = engine.run(loaded, "calibrate")
        self.assertEqual(result["state"], "finished", result)
        agreement = json.loads((Path(result["records"]) / "calibration" / "agreement.json").read_text(encoding="utf-8"))
        self.assertEqual(agreement, {
            "runs": 4, "exact": 0.75, "exact_answer": 0.5, "exact_proof": 1.0,
            "difference_answer": 0.5, "difference_proof": 0.0, "exact_by_model": {SEARCHED: 1.0, "other/model": 0.0},
            "pairs": {'["answer", 0, 1]': 1, '["answer", 1, 1]': 1, '["proof", 2, 2]': 1, '["proof", 3, 3]': 1}})
        self.assertEqual(len(sent), 5)  # the reply with two tags was asked again, in a new session
        retried = [s for s in sent if "TWICE" in s["prompt"]]
        self.assertEqual([s["prompt"] for s in retried], [retried[0]["prompt"]] * 2)
        self.assertTrue(all(s["session"].resume is False for s in sent))
        self.assertEqual({(s["model"]["backend"], s["model"]["model"]) for s in sent}, {("codex", "gpt-6.1-sol")})
        answer = next(s["prompt"] for s in sent if "answer-01" in s["prompt"])
        self.assertTrue(answer.startswith("You are a strict mathematical answer checker."))
        self.assertIn("## Question\nProblem answer-01.\n\n\n## Ground-truth answer\nReference answer-01.\n\n\n"
                      "## Model response\nGIVE 1\n", answer)


class EndToEndTests(unittest.TestCase):
    """The shipped search flow end to end, offline: `run.py search` on the shipped file (spliced: 2
    rounds of k = 2 runs of one answer and one proof problem, its records and references in a
    folder of the test's own) with the web UI demo's stand-ins as every model (ui/demo: the base
    model's Codex a `stand_in` that plays `codex exec --json` as Codex 0.160.0 does and writes its
    session files, the Codex judge, and the proposer's Claude Code, `claude` on PATH), the real seed, the real launcher (its
    `codex sandbox` and work_mount's bubblewrap where this machine has them) and the real judge,
    verdict and result steps. The stand-ins' script says what each run does: in round 2 two runs
    pass the token cap (the shipped 10,000,000 weighted tokens of rounds 1 and 2), one answers in its
    grace (the seed resumes its session with the limit file's message) and one does not; the
    judge's first reply to one run is invalid. The stand-in judge answers the audit's prompt with
    canned text (no tag): every judged proof run's audit reads "unknown". The base model's Codex
    runs in the shipped cgroup_limits' scopes where this machine makes them. Nothing in the records
    the proposer reads names the benchmark, this checkout's path aside, the references being in
    folders named as the shipped ones; and nothing in what the base model could read in /work names
    this checkout's path, nor holds the problem or the output (they are in io/)."""

    SCRIPT_RUNS = {
        "answer-01": [{"weighted": 315000, "grade": 1, "judge_invalid": True},
                      {"weighted": 504000, "grade": 0}, {"weighted": 157500, "grade": 1},
                      # past the cap: its grace's turn answers
                      {"weighted": 60000000, "grade": 1, "linger": 5}],
        "proof-01": [{"weighted": 630000, "grade": 2}, {"weighted": 787500, "grade": 3},
                     # past the cap: no turn of it answers, its grace's neither
                     {"weighted": 60000000, "grade": 3, "linger": 5, "no_answer_turns": 2},
                     {"weighted": 315000, "grade": 1}],
    }

    def setUp(self):
        for name in RUNTIME_SETTINGS:
            patcher = patch.object(runtime, name, getattr(runtime, name))
            patcher.start()
            self.addCleanup(patcher.stop)
        runs = ROOT / "runs"
        runs.mkdir(exist_ok=True)
        # Outside /tmp: a work_mount namespace shows the episode's temp folder there.
        self.base = Path(tempfile.mkdtemp(prefix="test-shipped-e2e-", dir=runs)).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)

    def environment(self):
        """run.py's environment: the test's PATH, and the user manager's bus (cgroup_limits'
        systemd-run --user)."""
        names = ("HOME", "USER", "LANG", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
        environment = {key: os.environ[key] for key in names if key in os.environ}
        environment["PATH"] = f"{self.base / 'bin'}{os.pathsep}{os.environ.get('PATH', '')}"
        environment["CODEX_HOME"] = str(self.base / "codex-home")  # no trusted provider or login for stand-ins
        return environment

    def write_run(self):
        base, demo = self.base, ROOT / "ui" / "demo"
        # The references and the calibration items in folders named as the shipped ones
        # (datasets/matharena/): no record the proposer reads may name them.
        data = base / "datasets" / "matharena"
        script = {}
        for ident, runs in self.SCRIPT_RUNS.items():
            (base / "jobs").mkdir(exist_ok=True)
            shutil.copyfile(JOBS / f"{ident}.md", base / "jobs" / f"{ident}.md")
            text = (JOBS / f"{ident}.md").read_bytes().decode("utf-8")
            script[hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]] = runs
            (data / "references" / ident).mkdir(parents=True)
            (data / "references" / ident / "problem.md").write_text(f"Problem {ident}.\n", encoding="utf-8")
            (data / "references" / ident / "reference.md").write_text(f"Reference {ident}.\n", encoding="utf-8")
        (data / "calibration").mkdir()
        (base / "script.json").write_text(json.dumps(script), encoding="utf-8")
        (base / "bin").mkdir()
        claude = base / "bin" / "claude"  # the proposer's `claude`, as PATH names it
        claude.write_text(f'#!/bin/sh\nexec "{sys.executable}" -B "{demo / "fake_claude.py"}" "$@"\n', encoding="utf-8")
        claude.chmod(0o755)
        (base / "codex-home").mkdir()
        loaded = shipped()
        state = str(base / "state")
        changes = {f"folders.{name}": str(base / name) for name in loaded.folders}
        for name in loaded.folders:
            if name not in ("answers", "calibration"):
                (base / name).mkdir(exist_ok=True)
        stand_in = [sys.executable, "-B", str(demo / "fake_codex.py")]
        changes.update({"folders.problems": str(base / "jobs"), "folders.answers": str(data / "references"),
                        "folders.calibration": str(data / "calibration"),
                        "folders.runner": str(ROOT / "runner"),
                        "flows.search.variables.rounds": 2, "flows.search.variables.k": 2,
                        # The shipped file has no token cap: this run has one, so that the cap and
                        # its grace are exercised.
                        "limits.problem_token_limit": 10000000,
                        "proposer_access.answers": False,
                        "flows.search.variables.seed_harness": str(ROOT / "seeds" / "baseline"),
                        "models.base_model.command": stand_in,
                        "models.base_model.stand_in": True,
                        "models.base_model.env": {"MH_DEMO_SPEED": "0", "MH_DEMO_STATE": state,
                                                  "MH_DEMO_SCRIPT": str(base / "script.json")},
                        "models.proposer.env.MH_DEMO_SPEED": "0",
                        "models.judge.command": stand_in,
                        "models.judge.stand_in": True,
                        "models.judge.env": {"MH_DEMO_SPEED": "0", "MH_DEMO_STATE": state}})
        for field in ("api_key", "api_url", "api_header"):
            changes[f"models.judge.{field}"] = yamledit.DELETE
        native = False
        if shutil.which("codex"):
            with Path(shutil.which("codex")).resolve().open("rb") as stream:
                native = stream.read(4) == b"\x7fELF"
        changes["runner.sandbox"] = bool(native)  # `codex sandbox`, which calls no model
        if not (sys.platform == "linux" and shutil.which("bwrap")):
            changes["models.base_model.work_mount"] = yamledit.DELETE
        if not TOOLCHAIN.is_dir():
            changes["models.base_model.tool_roots"] = yamledit.DELETE
        limits = loaded.models["base_model"].get("cgroup_limits")
        systemd_run = shutil.which("systemd-run") if sys.platform == "linux" else None
        if limits is not None and (systemd_run is None or cli_episode.scope_problem(
                systemd_run, limits, self.environment()) is not None):
            changes["models.base_model.cgroup_limits"] = yamledit.DELETE  # no user manager's scopes here
        for name, file in loaded.text_files.items():
            changes[f"texts.{name}.file"] = str(file)
        path = base / "workflow.yaml"
        path.write_text(yamledit.splice(SHIPPED.read_text(encoding="utf-8"), changes), encoding="utf-8")
        return path

    @unittest.skipUnless(os.name == "posix", "the stand-ins' launcher is a shell script")
    def test_two_rounds_of_the_search_with_the_cap_its_grace_and_the_judge(self):
        config = self.write_run()
        done = subprocess.run([sys.executable, "-B", str(ROOT / "runner" / "run.py"), "search", "--config", str(config)],
                              cwd=ROOT, env=self.environment(), capture_output=True, text=True, timeout=900)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("Finished: the flow search reached its end (round 2)", done.stdout, done.stderr)
        run = self.base / "run"
        variables = json.loads((run / "now.json").read_text(encoding="utf-8"))["variables"]
        # The engine persists round 1's seed means through round 2, whose two costly runs differ.
        self.assertEqual(variables["seed_cost"], {"answer-01": 429000, "proof-01": 742500})
        self.assertEqual(variables["seed_cost_default"], 585750)
        index = json.loads((run / "rounds" / "index.json").read_text(encoding="utf-8"))
        first, second = (row["summary"]["evaluation"] for row in index["rounds"])
        figures = ("expected_performance", "performance_answer", "performance_proof", "pass", "partial", "reject",
                   "limit_exceeded", "capped", "graced", "restarts", "busy_restarts", "other_restarts",
                   "wasted_tokens_weighted")
        self.assertEqual({key: first[key] for key in ("expected_cost", "expected_cost_usd", *figures)},
                         {"expected_performance": 0.667, "performance_answer": 0.5, "performance_proof": 0.833,
                          # The stand-in sizes its requests at a cached input weight of 0.05: at GPT-6
                          # Luna's 0.1 each run weighs 16.5 / 15.75 of its script's figure (round 1's
                          # 315,000 is 330,000), and a dollar is 10,000,000 weighted tokens.
                          "expected_cost": 585750.0, "expected_cost_usd": 0.059,
                          "pass": 2, "partial": 1, "reject": 1, "limit_exceeded": 0, "capped": 0, "graced": 0,
                          "restarts": 0, "busy_restarts": 0, "other_restarts": 0, "wasted_tokens_weighted": 0})
        # Round 2: the run that answered in its grace scores as any; the one that did not, 0.
        self.assertEqual({key: second[key] for key in figures},
                         {"expected_performance": 0.583, "performance_answer": 1.0, "performance_proof": 0.167,
                          "pass": 2, "partial": 1, "reject": 0, "limit_exceeded": 1, "capped": 1, "graced": 1,
                          "restarts": 0, "busy_restarts": 0, "other_restarts": 0, "wasted_tokens_weighted": 0})
        self.assertGreater(second["expected_cost"], 10000000 / 2)  # every capped run's tokens count
        # The audit: round 1's two proof runs and round 2's one judged proof run, none of them read.
        self.assertEqual([(row["unshown_refutations"], row["audit_unknown"]) for row in (first, second)],
                         [(None, 2), (None, 1)])
        table = (run / "rounds" / "index.md").read_text(encoding="utf-8").split("## Rounds", 1)[1].split("\n## ", 1)[0]
        head = table.strip().splitlines()[0]
        self.assertIn("| expected_cost_usd |", head)
        self.assertIn("| unshown_refutations | audit_unknown |", head)  # the audit's, next to the score
        # Every run's cap: the limit, in both rounds, as launch.json records it and the harness was
        # told it (the seed's checkpoint, beside its output in io/, records them).
        categories, graces = {}, []
        for number, folder in ((1, "01"), (2, "02")):
            for ident in self.SCRIPT_RUNS:
                for copy in (1, 2):
                    item = run / "rounds" / folder / "evaluation" / f"problem_{ident}-c{copy}"
                    launch = json.loads((item / "solver-001" / "launch.json").read_text(encoding="utf-8"))
                    self.assertEqual(launch["limits"]["problem_token_limit"], 10000000, item)
                    self.assertEqual(launch["limits"]["max_parallel_calls"], 4, item)
                    told = json.loads((item / "solver-001" / "io" / ".ANSWER.md.harness" / "state.json")
                                      .read_text(encoding="utf-8"))["limits"]
                    self.assertEqual(told["MH_TOKEN_LIMIT"], "10000000")
                    self.assertEqual(told["MH_TIME_LIMIT_SECONDS"], "21600")
                    weights = json.loads(told["MH_TOKEN_WEIGHTS"])
                    expected_weights = {"input": 1.0, "cached_input": 0.1, "cache_write": 1.25, "output": 5.0}
                    self.assertEqual(set(weights), set(expected_weights))
                    for key, expected in expected_weights.items():
                        self.assertAlmostEqual(weights[key], expected)
                    self.assertEqual((item / "solver-001" / "io" / "problem.md").read_bytes(),
                                     (JOBS / f"{ident}.md").read_bytes())
                    result = json.loads((item / "result.json").read_text(encoding="utf-8"))
                    self.assertEqual((result["cap"], result["restarts"], result["busy_restarts"],
                                      result["other_restarts"]), (10000000, 0, 0, 0))
                    categories.setdefault(number, []).append(result["category"])
                    verdict = item / "verdict.json"
                    if result["grace"] is not None:
                        graces.append((ident, result["category"], result["grace"]["outcome"]))
                        limit = json.loads((item / "solver-001" / "io" / "limit.json").read_text(encoding="utf-8"))
                        self.assertTrue(limit["message"].startswith("You have hit the cost budget. You must produce "
                                                                    "your final answer within the next 5 minutes"))
                        self.assertIn(f"Your final deadline is {limit['deadline']} (UTC).", limit["message"])
                    if result["category"] == "LIMIT_EXCEEDED":
                        # Nothing it left is judged.
                        self.assertFalse(verdict.exists())
                        self.assertIsNone(result["judge_dir"])
                        self.assertEqual((result["score"], result["limit"]), (0, "tokens"))
                        self.assertGreaterEqual(result["spent"], 10000000)
                    else:
                        found = json.loads(verdict.read_text(encoding="utf-8"))
                        self.assertEqual(set(found), {"score", "category", "bugs"})
                        self.assertIn(found["bugs"], ("", loaded_texts()["judge_reason_answer"],
                                                      loaded_texts()["judge_reason_partial"],
                                                      loaded_texts()["judge_reason_none"]))
                        self.assertTrue(Path(result["judge_dir"]).is_relative_to(run / "private"))
                    # The audit: a judged proof answer, with its statement and never its reference.
                    audit = run / "private" / "rounds" / folder / "evaluation" / item.name / "audit-001"
                    if ident.startswith("proof-") and result["category"] != "LIMIT_EXCEEDED":
                        self.assertEqual(result["refutation"], "unknown")
                        sent = (audit / "call-001" / "prompt.txt").read_text(encoding="utf-8")
                        self.assertTrue(sent.startswith(loaded_texts()["audit_proof"].split("{", 1)[0]), sent[:200])
                        self.assertIn(f"Problem {ident}.", sent)
                        self.assertNotIn(f"Reference {ident}.", sent)
                    else:
                        self.assertIsNone(result["refutation"])
                        self.assertFalse(audit.exists())
                    # The Codex stand-in never got the harness's limits (its session_meta says what it got).
                    for rollout in (item / "solver-001").glob("call-*/threads/*/rollout.jsonl"):
                        meta = json.loads(rollout.read_text(encoding="utf-8").splitlines()[0])["payload"]
                        self.assertFalse([name for name in meta["stand_in_environment"]
                                          if name in ("MH_TOKEN_LIMIT", "MH_TIME_LIMIT_SECONDS", "MH_TOKEN_WEIGHTS",
                                                      "MH_LIMIT_FILE")])
        self.assertEqual(sorted(categories[1]), ["PARTIAL", "PASS", "PASS", "REJECT"])
        self.assertEqual(sorted(categories[2]), ["LIMIT_EXCEEDED", "PARTIAL", "PASS", "PASS"])
        self.assertEqual(sorted(graces), [("answer-01", "PASS", "answered"), ("proof-01", "LIMIT_EXCEEDED", "failed")])
        # The judge: a reply without exactly one valid <points> is asked again, in a new session.
        retried = [json.loads(path.read_text(encoding="utf-8"))
                   for path in (run / "private").glob("rounds/*/evaluation/*/judge-001/result.json")]
        self.assertEqual(sorted(found["attempts"] for found in retried), [1] * 6 + [2])
        # The judge uses the requested Codex model with local tools and web search disabled.
        judged = next((run / "private").glob("rounds/*/evaluation/*/judge-001/call-001/request.json"))
        request = json.loads(judged.read_text(encoding="utf-8"))
        self.assertEqual((request["backend"], request["model"]["model"]), ("codex", "gpt-6.1-sol"))
        launch = json.loads((judged.parent / "launch.json").read_text(encoding="utf-8"))
        self.assertIn("features.shell_tool=false", launch["command"])
        self.assertEqual(request["model"]["web_search"], "disabled")
        # The proposer of round 2 (the Claude Code stand-in) reads neither the judge's records nor
        # the references. Its call's request.json, in rounds/, leaves the folders it may not read to
        # the private copy.
        call = run / "rounds" / "02" / "proposal" / "call-001"
        request = json.loads((call / "request.json").read_text(encoding="utf-8"))
        self.assertEqual((request["backend"], request["model"]["model"], request["model"]["effort"],
                          request["ultracode"]), ("claude", "claude-fable-5-2", "max", False))
        self.assertTrue((call / "prompt.txt").read_text(encoding="utf-8").startswith("Round 2."))
        # Claude Code left its git status out of the proposer's session (runner.claude_env).
        self.assertEqual(request["environment"]["CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS"], "1")
        self.assertEqual(request["hidden_record"], "private/rounds/02/proposal/call-001/request.json")
        self.assertFalse({"hidden", "deny_read"} & set(request) or "hidden" in request["access"])
        whole = json.loads((run / request["hidden_record"]).read_text(encoding="utf-8"))
        for path in (run / "private", self.base / "datasets" / "matharena" / "references", REFERENCES):
            self.assertTrue(covered(path, whole["hidden"]), path)
        # What the base model could read in /work (each run's records keep a copy of it) holds no
        # host path of this checkout, not the runner's request files, not the seed's checkpoint,
        # nor the problem or the output, which are in io/.
        works = sorted(run.glob("rounds/*/evaluation/*/solver-*/work"))
        self.assertEqual(len(works), 8)
        for path in (path for work in works for path in sorted(work.rglob("*")) if path.is_file()):
            self.assertNotIn(str(ROOT), path.read_bytes().decode("utf-8", "replace"), path)
            self.assertNotIn(path.name, ("problem.md", "state.json", "limit.json"), path)
        # (Round 2's model keeps a draft ANSWER.md in /work, as its harness asks: the model's file.)
        for work in works:
            if "/rounds/01/" in str(work):  # the seed's: the model's HOME alone, empty
                self.assertEqual([path.name for path in work.rglob("*") if path.is_file()], [], work)
        # Nothing in the records the proposer reads names the benchmark: not the request label, not
        # the flow's variables in index.json. This checkout's own path aside, in both spellings
        # (Claude Code's project folders write it with dashes): run from a checkout whose path
        # names nothing (README).
        named = []
        for path in sorted((run / "rounds").rglob("*")):
            if path.is_file():
                text = path.read_bytes().decode("utf-8", "replace")
                for spelling in (str(ROOT), str(ROOT).replace("/", "-")):
                    text = text.replace(spelling, "<repository>")
                named += [f"{path.relative_to(run)}: ...{text[max(0, found.start() - 60):found.end() + 20]}..."
                          for found in NAMES.finditer(text)]
        self.assertEqual(named, [])


def loaded_texts():
    return shipped().texts


class AccessTests(unittest.TestCase):
    """What the proposer may read: the shipped file with its records moved to a temporary folder
    (yamledit.splice changes only those values)."""

    def plan(self, enabled):
        temporary = tempfile.TemporaryDirectory(prefix="mh-shipped-access-")
        self.addCleanup(temporary.cleanup)
        temp = Path(temporary.name).resolve()
        loaded = shipped()
        changes = {f"folders.{name}": str(path) for name, path in loaded.folders.items()}
        changes.update({"folders.run": str(temp / "run"), "proposer_access.answers": enabled})
        for name, file in loaded.text_files.items():
            changes[f"texts.{name}.file"] = str(file)
        path = temp / "workflow.yaml"
        path.write_text(yamledit.splice(SHIPPED.read_text(encoding="utf-8"), changes), encoding="utf-8")
        loaded, _ = workflow.load(path)
        run = Path(loaded.folders["run"])
        step = loaded.steps["proposal"]
        place = engine.Place(folder=run / "rounds" / "02" / "proposal", marker=run / "m.json", private=False,
                             round=2, visit=1)
        names = {**loaded.flows["search"]["variables"], "round": 2}
        context = steps.Context(workflow=loaded, flow="search", records=run, place=place, names=names,
                                outputs={}, step_name="proposal")
        place.folder.mkdir(parents=True)
        plan = steps.ask_plan(step, context, "proposal", place.folder, "proposer", loaded.models["proposer"])
        return loaded, plan, temp

    def test_one_switch_controls_proposer_reference_permissions_and_prompt(self):
        self.assertIs(shipped().sections["proposer_access"]["answers"], True)
        for enabled in (True, False):
            with self.subTest(answers=enabled):
                loaded, plan, _ = self.plan(enabled)
                self.assertTrue(plan.network)
                self.assertEqual(REFERENCES in plan.reads, enabled)
                self.assertEqual(covered(REFERENCES / "answer-01" / "reference.md", plan.hidden), not enabled)
                if enabled:
                    self.assertIn(str(REFERENCES) + "/<problem-id>/reference.md", plan.prompt)
                    self.assertIn("compare failed runs", plan.prompt)
                    self.assertIn("avoiding overfitting", plan.prompt)
                else:
                    self.assertNotIn(str(REFERENCES), plan.prompt)
                    self.assertIn("not available in this session", plan.prompt)
                # Answer access grants no writes and never opens the judge's private records.
                self.assertEqual(plan.writes, [])
                self.assertTrue(covered(Path(loaded.folders["run"]) / "private", plan.hidden))

    def test_calibration_metadata_cache_and_other_checkouts_stay_hidden_in_both_modes(self):
        for enabled in (True, False):
            with self.subTest(answers=enabled):
                _, plan, temp = self.plan(enabled)
                cache = Path("~/.cache").expanduser().resolve()
                for hidden in (CALIBRATION.parent, MANIFEST, SEPTEMBER / "reference.json", ROOT / "runs" / "calibrate",
                               ROOT / "toolchain", Path("/home/jyonggang/meta-harness-backups")):
                    with self.subTest(path=hidden):
                        self.assertTrue(covered(hidden, plan.hidden))
                if cache not in ROOT.parents and cache not in temp.parents:
                    self.assertTrue(covered(cache / "matharena", plan.hidden))
                for other in (Path("/home/jyonggang/meta-harness-baseline"), Path("/home/jyonggang/meta-harness-parallel")):
                    if other != ROOT and other not in ROOT.parents:
                        with self.subTest(path=other):
                            self.assertTrue(covered(other / ".git", plan.hidden))
                for readable in (JOBS / "answer-01.md", JOBS / "proof-01.md", ROOT / "runner" / "steps.py"):
                    with self.subTest(path=readable):
                        self.assertFalse(covered(readable, plan.hidden))

    def test_proposer_reference_access_never_grants_the_base_model_reference_access(self):
        for enabled in (True, False):
            with self.subTest(answers=enabled):
                loaded, _, temp = self.plan(enabled)
                # Build the actual base command profile without launching Codex or a model call.
                episode = cli_episode.CliEpisode.__new__(cli_episode.CliEpisode)
                episode.model = loaded.models["base_model"]
                episode.cli_environment = SimpleNamespace(command=[shutil.which("codex") or sys.executable])
                episode.work_mount = episode.model.get("work_mount")
                episode.cgroup_limits = episode.model.get("cgroup_limits")
                episode.work, episode.temp, episode.network = temp / "work", temp / "tmp", False
                entries = episode.base_entries()
                granted = [Path(path) for path, mode in entries.items()
                           if path.startswith("/") and mode in ("read", "write")]
                self.assertFalse(covered(REFERENCES / "answer-01" / "reference.md", granted))


class NeutralTextTests(unittest.TestCase):
    """Nothing the proposer, a harness or the base model reads names the benchmark or quotes its
    figures: the proposer's prompt as sent, the researcher's, the problems, the seed (which the
    records copy), the runner, the library's index and the toolchain's README."""

    def files(self):
        found = [ROOT / "prompts" / name for name in ("proposer.md", "research.md", "research_task.md")]
        found += sorted(JOBS.iterdir()) + sorted((ROOT / "seeds" / "baseline").iterdir())
        found += sorted((ROOT / "runner").glob("*.py"))
        found += [path for path in (ROOT / "papers" / "index.md", TOOLCHAIN / "README.md") if path.is_file()]
        return [path for path in found if path.is_file()]

    def test_no_benchmark_names_or_figures(self):
        for path in self.files():
            text = path.read_text(encoding="utf-8", errors="replace")
            with self.subTest(path=path.relative_to(ROOT) if ROOT in path.parents else path):
                self.assertIsNone(NAMES.search(text))
                for figure in FIGURES:
                    self.assertNotIn(figure, text)

    def test_what_every_call_records(self):
        """Each call's request.json records the model's env and the runner's Claude environment, and
        rounds/index.json the search flow's variables: the proposer reads both, so neither names
        the benchmark. Claude Code leaves its git status (branch, commits, untracked files) out."""
        loaded = shipped()
        for name, model in loaded.models.items():
            for key, value in (model.get("env") or {}).items():
                with self.subTest(model=name, key=key):
                    self.assertIsNone(NAMES.search(f"{key}={value}"))
        for key, value in loaded.runner["claude_env"].items():
            self.assertIsNone(NAMES.search(f"{key}={value}"), key)
        self.assertEqual(loaded.runner["claude_env"]["CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS"], "1")
        for name, value in loaded.flows["search"]["variables"].items():
            self.assertIsNone(NAMES.search(json.dumps(value)), name)

    def test_the_prompts_as_sent(self):
        loaded = shipped()
        names = {**loaded.sections, **loaded.flows["search"]["variables"], "round": 2}
        step = loaded.steps["proposal"]
        values = {key: workflow.formula(text, names) for key, text in step["values"].items()}
        texts = [workflow.render(loaded.texts["proposer_prompt"], values),
                 workflow.render(loaded.texts["proposer_environment"], {**values, "temp": "/tmp/t"})]
        research = {**loaded.sections, **{key: workflow.formula(value, loaded.sections)
                                          if isinstance(value, str) and workflow.variable_formula(value, loaded.sections)
                                          else value for key, value in loaded.flows["research"]["variables"].items()}}
        find = loaded.steps["find_papers"]
        texts.append(workflow.render(loaded.texts["research_prompt"],
                                     {key: workflow.formula(text, research) for key, text in find["values"].items()}))
        texts += [loaded.texts[name] for name in ("judge_reason_answer", "judge_reason_partial", "judge_reason_none")]
        for text in texts:
            self.assertEqual(workflow.placeholders(text), [])
            # The repository's folder name is the checkout's, not the file's.
            # Explicitly granted reference answers can live under a provenance-named folder;
            # its path is the one permitted exception when answer access is enabled.
            text = text.replace(str(REFERENCES), "<reference-answers>")
            self.assertIsNone(NAMES.search(text.replace(str(ROOT), "<repository>")), text[:200])


class DataTests(unittest.TestCase):
    """The problem files are the manifest's; with the private files built, they are the manifest's
    too, and no tracked file of the repository holds a reference."""

    def setUp(self):
        self.manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
        self.problems = {p["id"]: p for p in self.manifest["problems"]}

    def test_the_problem_files_are_the_manifests(self):
        # The historical 35 + 35 selection is distinct from the full 100 reference problems.
        found = workflow.problems_in(JOBS)
        self.assertEqual(sorted(p["id"] for p in found), sorted(self.manifest["cut"]["kept"]))
        self.assertEqual(len(found), 70)
        self.assertEqual(sum(p["id"].startswith("proof-") for p in found), 35)
        self.assertEqual(len(self.problems), 100)
        self.assertEqual({p["set"] for p in self.problems.values()}, {"arxivmath-0926", "brokenarxiv-0926"})
        for problem in found:
            with self.subTest(problem=problem["id"]):
                self.assertEqual(problem["sha256"], self.problems[problem["id"]]["jobs_sha256"])

    def test_the_problem_files_are_what_build_py_makes(self):
        """Each of the 100 reference problems is build.py's text: the sample's ids of its set
        (sha256 order, the first 50), MathArena's instruction for its kind, "\n\n" and the dataset's problem
        (the one MANIFEST.json hashes, which references/<id>/problem.md holds when built)."""
        spec = importlib.util.spec_from_file_location("matharena_build_for_jobs", DATA / "build.py")
        build = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(build)
        build.use("0926")
        self.assertEqual((build.EDITION, build.KEEP, build.JOBS), ("0926", 50, JOBS))
        self.assertEqual(list(build.CUT), self.manifest["cut"]["kept"])
        sample = self.manifest["sample"]
        for prefix, name in build.FAMILIES.items():
            with self.subTest(set=name):
                ids = sample["kept"][name] + sample["dropped"][name]
                self.assertEqual(build.sample(ids), (sample["kept"][name], sample["dropped"][name]))
                self.assertEqual(len(sample["kept"][name]), 50)
                self.assertEqual(sorted(path.stem for path in JOBS.glob(f"{prefix}-*.md")),
                                 sorted(ident for ident in build.CUT if ident.startswith(prefix + "-")))
        self.assertEqual(self.manifest["message"]["instruction_sha256"],
                         {prefix: hashlib.sha256(text.encode("utf-8")).hexdigest()
                          for prefix, text in build.INSTRUCTIONS.items()})
        for ident, problem in self.problems.items():
            with self.subTest(problem=ident):
                path = JOBS / f"{ident}.md" if ident in build.CUT else JOBS / "cut" / f"{ident}.md"
                text = path.read_bytes().decode("utf-8")
                head = build.INSTRUCTIONS[problem["family"]] + "\n\n"
                self.assertTrue(text.startswith(head))
                self.assertEqual(hashlib.sha256(text[len(head):].encode("utf-8")).hexdigest(),
                                 problem["problem_sha256"])
                if BUILT:
                    self.assertEqual(text, head + (REFERENCES / ident / "problem.md").read_text(encoding="utf-8"))

    def test_the_september_problem_files_are_its_manifests(self):
        # jobs-0926/: the selected 70, and in cut/ the remaining 30 of the September sample.
        manifest = json.loads((SEPTEMBER / "MANIFEST.json").read_text(encoding="utf-8"))
        problems = {p["id"]: p for p in manifest["problems"]}
        used = workflow.problems_in(ROOT / "jobs-0926")
        cut = workflow.problems_in(ROOT / "jobs-0926" / "cut")
        self.assertEqual(sorted(p["id"] for p in used), sorted(manifest["cut"]["kept"]))
        self.assertEqual(sorted(p["id"] for p in used + cut), sorted(problems))
        self.assertEqual((len(used), len(cut)), (70, 30))
        for problem in used + cut:
            with self.subTest(problem=problem["id"]):
                self.assertEqual(problem["sha256"], problems[problem["id"]]["jobs_sha256"])

    @unittest.skipUnless(BUILT, NOT_BUILT)
    def test_the_private_files_are_the_manifests_and_no_tracked_file_holds_a_reference(self):
        joint = hashlib.sha256()
        references = {}
        for ident in sorted(self.problems):
            problem = (REFERENCES / ident / "problem.md").read_bytes()
            reference = (REFERENCES / ident / "reference.md").read_bytes()
            self.assertEqual(hashlib.sha256(problem).hexdigest(), self.problems[ident]["problem_sha256"], ident)
            joint.update(f"{ident}\t{hashlib.sha256(reference).hexdigest()}\n".encode("utf-8"))
            references[ident] = reference.decode("utf-8")
        self.assertEqual(joint.hexdigest(), self.manifest["references_sha256"])
        self.assertEqual(hashlib.sha256(CALIBRATION.read_bytes()).hexdigest(), self.manifest["calibration_sha256"])
        try:
            listed = subprocess.run(["git", "-C", str(ROOT), "ls-files", "--cached", "--others", "--exclude-standard"],
                                    capture_output=True, text=True)
        except OSError:
            self.skipTest("needs git")
        if listed.returncode != 0:
            self.skipTest("not a git checkout")
        texts = {}
        for name in listed.stdout.splitlines():
            path = ROOT / name
            # Not the problems: MathArena's own texts, where a short answer of one problem can
            # occur in another's statement.
            if path.is_file() and not re.fullmatch(r"jobs(-0926(/cut)?)?/(answer|proof)-\d\d\.md", name):
                texts[name] = re.sub(r"\s", "", path.read_text(encoding="utf-8", errors="replace"))
        for ident, reference in references.items():
            reference = re.sub(r"\s", "", reference)
            if len(reference) > 5:  # short answers (1, 12, n, 2^k) occur in any text
                self.assertEqual(sorted(name for name, text in texts.items() if reference in text), [], ident)


if __name__ == "__main__":
    unittest.main()
