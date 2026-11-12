"""Offline tests of the runner's extensions for a benchmark-like evaluation: the formula functions
get, read_text, read_json and points_in (and `is none`), summary by:/per:, index.md without mapping
values, a harness told its limits (tell_limits), toolchain roots (tool_roots), the ask step's
`valid`, the Codex settings a harness may now give, a Claude ask session's system_prompt, the
work folder at a fixed path (work_mount), and a call's request.json in a folder a model reads,
without the folders its session may not read. No model call: fake CLIs, and for work_mount the real
bubblewrap and (when installed) the real Codex 0.160.0 against a local stand-in of the Responses
API."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import threading
import tomllib
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import cli_episode
import engine
import runtime
import steps
import workflow
from cli_policy import DISABLE_ONLY_FEATURES, SAFE_FEATURES, FixedPolicy
from test_cli_episode import METER, CliFolder
from test_runtime import Folder, ask_session, base_session, claude_student, codex_student

REAL_WHICH = shutil.which
# The features a benchmark's Codex command disables (MathArena's agentic harness, Codex 0.159.0).
BENCHMARK_DISABLES = (
    "apps", "auth_elicitation", "computer_use", "goals", "hooks", "image_generation",
    "in_app_updates", "mentions_v2", "multi_agent", "multi_agent_v2", "personality",
    "plugin_sharing", "plugins", "recommended_plugins", "remote_plugin", "shell_snapshot",
    "skill_mcp_dependency_install", "skill_search", "tool_call_mcp_elicitation", "tool_suggest",
    "view_image", "workspace_dependencies", "browser_use", "browser_use_external",
    "browser_use_full_cdp_access", "in_app_browser", "standalone_web_search")


def runs_folder(case):
    """A folder of the test's own outside /tmp (runs/ of the repository, as test_cli_episode's
    real-sandbox test): a work_mount namespace shows the episode's temp folder at /tmp, so its
    Codex cannot see what lies under the host's /tmp."""
    runs = runtime.ROOT / "runs"
    runs.mkdir(exist_ok=True)
    folder = Path(tempfile.mkdtemp(prefix="test-runner-extensions-", dir=runs)).resolve()
    case.addCleanup(shutil.rmtree, folder, True)
    return folder


def bwrap_works():
    """Whether bubblewrap runs here (Linux, bwrap on PATH, user namespaces allowed)."""
    if sys.platform != "linux" or REAL_WHICH("bwrap") is None:
        return False
    done = subprocess.run([REAL_WHICH("bwrap"), "--bind", "/", "/", "--", "/bin/true"],
                          capture_output=True)
    return done.returncode == 0


# --- C1, C7: formula functions --------------------------------------------------------------------
class FormulaTests(unittest.TestCase):
    def test_get_reads_a_key_that_is_not_a_name(self):
        names = {"m": {"answer-01": 7}, "problem": {"base": "answer-01"}}
        self.assertEqual(workflow.formula("get(m, problem.base, 0) * 2", names), 14)
        self.assertEqual(workflow.formula("get(m, 'x', 3)", names), 3)
        self.assertIsNone(workflow.formula("get(m, 'x')", names))
        self.assertEqual(workflow.formula("get(none, 'x', 3)", names), 3)
        for wrong in ("get(5, 'x')", "get(m, 1)"):
            with self.subTest(wrong=wrong), self.assertRaises(workflow.FormulaError):
                workflow.formula(wrong, names)

    def test_round_gives_a_whole_number_or_n_decimals(self):
        # A cap of cap_factor x a seed's mean cost, without float noise (899994.4500000001).
        names = {"seed_cost": {"answer-01": 299998.15}, "problem": {"base": "answer-01"},
                 "limits": {"problem_token_limit": 5e7}}
        cap = "round(limits.problem_token_limit if round == 1 else 3 * get(seed_cost, problem.base))"
        for number, expected in ((1, 50000000), (2, 899994)):
            with self.subTest(round=number):
                found = workflow.formula(cap, {**names, "round": number})
                self.assertEqual((found, type(found)), (expected, int))
        self.assertEqual([workflow.formula(f"round({x})", {}) for x in ("2.5", "3.5", "-1.5", "7")],
                         [2, 4, -2, 7])  # as Python rounds: a half to the even neighbour
        self.assertEqual(workflow.formula("round(x, 2)", {"x": 0.12345}), 0.12)
        for wrong in ("round(none)", "round('1')", "round(true)", "round(1, -1)", "round(1, 0.5)",
                      "round(x)"):
            with self.subTest(wrong=wrong), self.assertRaises(workflow.FormulaError):
                workflow.formula(wrong, {"x": float("inf")})

    def test_read_text_is_the_files_text_exactly(self):
        with tempfile.TemporaryDirectory(prefix="mh-read-text-") as folder:
            path = Path(folder) / "reference.md"
            path.write_bytes(b"\xc3\xa9t\xc3\xa9\r\nline 2\n\n")  # CRLF, two final line breaks
            names = {"folders": {"answers": folder}}
            self.assertEqual(workflow.formula('read_text(folders.answers + "/reference.md")', names),
                             "été\r\nline 2\n\n")
            (Path(folder) / "latin.md").write_bytes(b"\xe9t\xe9")
            for wrong, words in (('read_text("reference.md")', "absolute path"),
                                 ('read_text(folders.answers + "/missing.md")', "missing.md"),
                                 ('read_text(folders.answers + "/latin.md")', "not UTF-8"),
                                 ("read_text(1)", "needs a path")):
                with self.subTest(wrong=wrong):
                    with self.assertRaises(workflow.FormulaError) as caught:
                        workflow.formula(wrong, names)
                    self.assertIn(words, str(caught.exception))

    def test_read_json_gives_a_files_value_for_items_with_fields_of_their_own(self):
        with tempfile.TemporaryDirectory(prefix="mh-read-json-") as folder:
            items = [{"id": "a-r0", "base": "a", "points": 2, "text": "été {x} \\boxed{1}\r\n"}]
            (Path(folder) / "items.json").write_text(json.dumps({"items": items}), encoding="utf-8")
            names = {"folders": {"calibration": folder}}
            self.assertEqual(workflow.formula('read_json(folders.calibration + "/items.json").items', names),
                             items)
            self.assertEqual(workflow.formula('len(read_json(folders.calibration + "/items.json").items)',
                                              names), 1)
            (Path(folder) / "broken.json").write_text('{"items": [', encoding="utf-8")
            (Path(folder) / "latin.json").write_bytes(b'"\xe9t\xe9"')
            for wrong, words in (('read_json("items.json")', "absolute path"),
                                 ('read_json(folders.calibration + "/missing.json")', "missing.json"),
                                 ('read_json(folders.calibration + "/broken.json")', "is not JSON"),
                                 ('read_json(folders.calibration + "/latin.json")', "not UTF-8"),
                                 ("read_json(none)", "needs a path")):
                with self.subTest(wrong=wrong):
                    with self.assertRaises(workflow.FormulaError) as caught:
                        workflow.formula(wrong, names)
                    self.assertIn(words, str(caught.exception))

    def test_points_in_reads_a_judges_points_as_the_benchmarks_parser_does(self):
        cases = (
            ("<points>1</points>\n<assessment>Equivalent.</assessment>", 1, 1),
            ("<POINTS> Final score: 2 </Points>", 3, 2),
            ("<points>\n3\n</points>", 3, 3),
            ("<points>007</points>", 3, None),  # 7 is over the maximum
            ("<points>4</points>", 3, None),
            ("<points>2</points>", 1, None),
            ("<points>1</points> and again <points>1</points>", 1, None),  # exactly one tag
            ("no tag at all", 1, None),
            ("<points>1.0</points>", 1, None),
            ("<points>-1</points>", 1, None),
            ("<points>one</points>", 1, None),
            ("<points>１</points>", 1, None),  # a fullwidth digit is not [0-9]
            ("<think><points>0</points></think><points>1</points>", 1, 1),
            ("<thought>maybe <points>0</points></thought>\n<points>1</points>", 1, 1),
            ("<points>0</points></think> <points>1</points>", 1, 1),  # only an end tag: from the start
            ("<think>never closed <points>1</points>", 1, 1),  # MathArena's cut drops the tag only
            ("<think>a</think> <points>1</points> <think>b</think>", 1, None),  # one span, first to last
            ("", 1, None),
        )
        for text, maximum, expected in cases:
            with self.subTest(text=text, maximum=maximum):
                self.assertEqual(workflow.points_in(text, maximum), expected)
        self.assertEqual(workflow.points_in("<points>007</points>", 9), 7)
        for wrong in ((None, 1), ("x", -1), ("x", True), ("x", 1.5)):
            with self.subTest(wrong=wrong), self.assertRaises(workflow.FormulaError):
                workflow.points_in(*wrong)
        valid = "points_in(reply, 3 if setup.proof else 1) is not none"
        for reply, proof, expected in (("<points>3</points>", True, True),
                                       ("<points>3</points>", False, False),
                                       ("<points>0</points>", False, True), ("none", True, False)):
            with self.subTest(reply=reply, proof=proof):
                self.assertIs(workflow.formula(valid, {"reply": reply, "setup": {"proof": proof}}),
                              expected)

    def test_without_thinking_is_the_benchmarks_normalisation_of_a_final_message(self):
        # MathArena's normalize_conversation (utils.py:271-291): <thought> read as <think>, one cut
        # from the first <think> (the start, with only an end tag) to the last </think>, and only
        # then stripped; its judge sees that text (review of 2026-10-21: strip() alone kept a span).
        cases = (("<think>maybe 7</think>\n\\boxed{3}\n", "\\boxed{3}"),
                 ("<thought>a</thought> The statement fails. ", "The statement fails."),
                 ("scratch </think> Answer", "Answer"),
                 ("<think>a</think> b <think>c</think> d", "d"),
                 ("  no tags: kept exactly \n", "  no tags: kept exactly \n"),
                 ("x <think> y", "x <think> y"[:2] + "x <think> y"[7:]))  # its quirk, kept
        for text, expected in cases:
            with self.subTest(text=text):
                self.assertEqual(workflow.formula("without_thinking(t)", {"t": text}), expected)
        for wrong in ("without_thinking(none)", "without_thinking(1)"):
            with self.subTest(wrong=wrong), self.assertRaises(workflow.FormulaError):
                workflow.formula(wrong, {})

    def test_is_compares_with_none_true_or_false_only(self):
        self.assertIs(workflow.formula("x is none", {"x": None}), True)
        self.assertIs(workflow.formula("x is not none", {"x": 0}), True)
        self.assertIs(workflow.formula("x is true", {"x": 1}), False)  # identity, not ==
        self.assertIs(workflow.formula("x is not False", {"x": False}), False)
        for wrong in ("x is 1", "x is y", "x is 'a'", "x is not []"):
            with self.subTest(wrong=wrong), self.assertRaises(workflow.FormulaError):
                workflow.parse(wrong)


# --- C2, C3: summary by:/per:, index.md -----------------------------------------------------------
def item(base, rep, score, cost, discarded=False):
    return {"problem": {"id": f"{base}-r{rep}", "base": base},
            "result": {"score": score, "spent": cost, "discarded": discarded}}


class SummaryTests(unittest.TestCase):
    def test_by_gives_a_figure_per_group_and_per_the_mean_of_the_groups_means(self):
        items = [item("a", 1, 1, 100), item("a", 2, 1, 300), item("a", 3, 0, 0, True),
                 item("b", 1, 0, 50), item("b", 2, 1 / 3, 70), item("b", 3, 2 / 3, 90),
                 {"problem": {"id": "c-r1", "base": None}, "result": {"score": 1, "spent": 5,
                                                                       "discarded": False}}]
        summary = {
            "runs_mean": {"mean": "result.score", "where": "not result.discarded"},
            "expected_performance": {"mean": "result.score", "per": "problem.base",
                                     "where": "not result.discarded"},
            "cost_by_problem": {"mean": "result.spent", "by": "problem.base",
                                "where": "not result.discarded"},
            "runs_by_problem": {"count": "true", "by": "problem.base"},
            "solved_by_problem": {"count": "result.score == 1", "by": "problem.base"},
        }
        found = steps.aggregate(summary, items)
        self.assertEqual(found["runs_mean"], round((1 + 1 + 0 + 1 / 3 + 2 / 3 + 1) / 6, 3))
        self.assertEqual(found["expected_performance"], 0.667)  # a: 1, b: 1/3; c's group is none
        self.assertEqual(found["cost_by_problem"], {"a": 200.0, "b": 70.0})
        self.assertEqual(found["runs_by_problem"], {"a": 3, "b": 3})
        self.assertEqual(found["solved_by_problem"], {"a": 2, "b": 0})
        # per rounds once, at the end: (1/3 + 1/3 + 1/3) / 3 groups, not 0.333 * 3 / 3
        thirds = [item(base, 1, 1 / 3, 0) for base in "xyz"]
        self.assertEqual(steps.aggregate({"p": {"mean": "result.score", "per": "problem.base"}},
                                         thirds)["p"], 0.333)
        self.assertIsNone(steps.aggregate({"p": {"mean": "result.score", "per": "problem.base",
                                                 "where": "false"}}, items)["p"])

    def test_by_and_per_exclude_each_other_and_per_takes_mean_only(self):
        for rule in ({"mean": "result.score", "by": "problem.base", "per": "problem.base"},
                     {"sum": "result.score", "per": "problem.base"}):
            with self.subTest(rule=rule), self.assertRaises(workflow.FormulaError):
                steps.aggregate({"x": rule}, [item("a", 1, 1, 1)])
        warnings = []
        step = {"kind": "for_each", "items": "[]", "summary": {
            "both": {"mean": "result.score", "by": "problem.base", "per": "problem.base"},
            "sum_per": {"sum": "result.score", "per": "problem.base"},
            "fine": {"mean": "result.score", "per": "problem.base", "where": "true"},
            "other": {"mean": "result.score", "group": "problem.base"}}}
        workflow.check_for_each(SimpleNamespace(sections={}, steps={}),
                                lambda text, where: warnings.append((where, text)), "steps.e", step)
        places = {where.rsplit(".", 1)[-1] for where, _ in warnings if ".summary." in where}
        self.assertEqual(places, {"both", "sum_per", "other"})

    def test_index_md_leaves_mapping_values_out_of_the_rounds_table(self):
        index = {"records": "/x/records", "rounds_folder": "/x/records/rounds",
                 "written": "2026-10-21T10:00:00", "state": {"state": "finished", "round": 1},
                 "warnings": 0, "tables": {}, "other": {},
                 "rounds": [{"round": 1, "steps": {"evaluation": "01/evaluation"},
                             "summary": {"evaluation": {"expected_performance": 0.5,
                                                        "cost_by_problem": {"answer-01": 10.0}}},
                             "set": {"seed_cost": {"answer-01": 10.0}, "seed_cost_default": 10.0}}]}
        text = engine.index_markdown(index, ["evaluation"], None, "search")
        header = next(line for line in text.splitlines() if line.startswith("| round"))
        self.assertIn("expected_performance", header)
        self.assertIn("set seed_cost_default", header)
        self.assertNotIn("cost_by_problem", header)
        self.assertNotIn("set seed_cost |", header + " ")
        self.assertNotIn("answer-01", text)


# --- The workflow file: new keys and their checks -------------------------------------------------
CHECKED = """\
version: 2
folders: {run: runs/main}
models:
  judge: {backend: claude, command: [claude], model: m, effort: high, web_search: disabled,
          system_prompt: SYSTEM}
flows:
  main:
    records: folders.run
    start: evaluate
    nodes:
      evaluate: {title: Evaluate, steps: [evaluation], next: end}
steps:
  evaluation:
    kind: for_each
    items: '[]'
    as: problem
    do:
    - id: setup
      kind: compute
      compute: {proof: '"proof-" in problem.id'}
    - id: judge
      kind: ask
      model: judge
      prompt: '"Grade it."'
      valid: 'points_in(reply, 3 if setup.proof else 1) is not none'
      attempts: 2
      retry_prompt: '"{prompt}"'
    - id: verdict
      kind: compute
      compute: {points: 'points_in(judge.text, 1)', echo: REPLY}
"""


class WorkflowKeyTests(unittest.TestCase):
    def check(self, system='"You grade."', reply="judge.text"):
        with tempfile.TemporaryDirectory(prefix="mh-keys-") as folder:
            path = Path(folder) / "workflow.yaml"
            path.write_text(CHECKED.replace("SYSTEM", system).replace("REPLY", reply))
            loaded, notes = workflow.load(path)
            return [note.text for note in list(notes) + list(workflow.check(loaded))]

    def test_valid_reads_reply_and_the_steps_names_and_only_valid_has_reply(self):
        self.assertFalse([text for text in self.check() if "reply" in text or "valid" in text])
        found = [text for text in self.check(reply="reply") if "unknown name `reply`" in text]
        self.assertEqual(len(found), 1, found)
        self.assertIn("verdict", found[0])

    def test_system_prompt_must_be_a_text_and_is_claudes_only(self):
        self.assertFalse([text for text in self.check() if "system_prompt" in text])
        self.assertTrue([text for text in self.check(system='"  "') if "system_prompt" in text])
        warnings = []
        entry = {"backend": "codex", "command": ["codex"], "model": "m", "effort": "max",
                 "web_search": "disabled", "system_prompt": "x"}
        workflow.check_model(SimpleNamespace(models={"base": entry}, data={}),
                             lambda t, w: warnings.append(t), "base", entry, False, False)
        self.assertTrue([text for text in warnings if "system_prompt applies only to Claude Code" in text])

    def test_the_valid_and_tell_limits_keys_are_checked(self):
        warnings = []
        warn = lambda text, where: warnings.append((where, text))  # noqa: E731
        model = {"backend": "codex", "model": "m", "effort": "max"}
        files = SimpleNamespace(models={"base": model}, texts={}, sections={})
        for number, step in enumerate((
                {"kind": "run_harness", "api": "codex-cli-v1", "models": ["base"], "tell_limits": "yes"},
                {"kind": "run_harness", "api": "legacy", "models": ["base"], "tell_limits": True},
                {"kind": "run_harness", "api": "codex-cli-v1", "models": ["base"], "tell_limits": True})):
            workflow.check_run_harness(files, warn, f"steps.s{number}", step)
        self.assertEqual([text for _, text in warnings],
                         ["steps.s0.tell_limits must be true or false",
                          "steps.s1.tell_limits applies only to codex-cli-v1 harnesses: ignored"])
        warnings.clear()
        for step in ({"kind": "ask", "model": "judge", "prompt": "'p'", "valid": ["x"]},
                     {"kind": "ask", "model": "judge", "prompt": "'p'", "valid": "true",
                      "schema": '"{}"'}):
            workflow.check_ask(files, warn, "steps.a", step)
        texts = [text for _, text in warnings]
        self.assertTrue(any("valid must be a formula" in text for text in texts), texts)
        self.assertTrue(any("valid applies only to a step without a schema" in text for text in texts), texts)

    def test_work_mount_is_one_folder_under_the_root_that_is_not_the_systems(self):
        for value, problem in (("/work", None), ("/w_2.x", None), ("work", "one folder"),
                               ("/a/b", "one folder"), ("/", "one folder"), ("/..", "one folder"),
                               ("/tmp", "system folder"), ("/home", "system folder"),
                               ("/codex-home", "system folder"), (5, "one folder")):
            with self.subTest(value=value):
                found = workflow.work_mount_problem(value)
                if problem is None:
                    self.assertIsNone(found)
                else:
                    self.assertIn(problem, found)
        warnings = []
        entry = {"backend": "claude", "command": ["claude"], "model": "m", "effort": "high",
                 "web_search": "disabled", "work_mount": "/work"}
        workflow.check_model(SimpleNamespace(models={"j": entry}), lambda t, w: warnings.append(t),
                             "j", entry, False, False)
        self.assertTrue([text for text in warnings if "work_mount applies only to Codex" in text])


# --- The policy: settings a harness may now give --------------------------------------------------
class PolicyTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mh-policy-ext-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name).resolve() / "work"
        self.work.mkdir()
        self.model = {"model": "gpt-6.1-sol", "effort": "max", "web_search": "disabled"}

    def argv(self, *arguments, model=None):
        return FixedPolicy(model or self.model).validate_argv(list(arguments), self.work, self.work)

    def test_a_model_catalog_and_the_login_shell_switch(self):
        self.argv("exec", "-c", "model_catalog_json=catalog.json", "-c", "allow_login_shell=false", "-")
        for arguments in (["exec", "-c", "model_catalog_json=/etc/hosts", "-"],
                          ["exec", "-c", 'allow_login_shell="no"', "-"]):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.argv(*arguments)

    def test_every_feature_a_benchmark_command_disables_may_be_disabled(self):
        self.argv("exec", *[part for name in BENCHMARK_DISABLES for part in ("--disable", name)], "-")
        # The harness's choice either way (the user's decision of 2026-10-22): goals, and the
        # features the launcher no longer fixes off; the rest stays disable-only.
        chosen = {"goals", "auth_elicitation", "in_app_updates", "mentions_v2", "personality",
                  "plugin_sharing", "recommended_plugins", "shell_snapshot", "skill_search",
                  "tool_call_mcp_elicitation", "workspace_dependencies", "browser_use_external",
                  "browser_use_full_cdp_access", "standalone_web_search"}
        for name in BENCHMARK_DISABLES:
            with self.subTest(name=name):
                if name in chosen:
                    self.argv("exec", "--enable", name, "-")
                else:
                    with self.assertRaises(ValueError):
                        self.argv("exec", "--enable", name, "-")
        self.assertLessEqual(chosen | {"sleep_tool"}, SAFE_FEATURES)
        self.assertFalse(SAFE_FEATURES & DISABLE_ONLY_FEATURES)
        self.assertEqual(DISABLE_ONLY_FEATURES, {
            "hooks", "memories", "apps", "plugins", "remote_plugin", "skill_mcp_dependency_install",
            "tool_suggest", "image_generation", "view_image", "computer_use", "browser_use",
            "in_app_browser"})
        self.assertNotIn("multi_agent_v2", DISABLE_ONLY_FEATURES)  # the harness's sub-agent switch

    def test_disabling_multi_agent_v2_is_sub_agents_off(self):
        policy = FixedPolicy({**self.model, "sub_agents": True, "agent_threads": 4})
        policy.validate_argv(["exec", "--disable", "multi_agent_v2", "-"], self.work, self.work)
        self.assertEqual(policy.agent_settings(), {"agents.enabled": True,
                                                   "features.multi_agent_v2.enabled": False})
        self.argv("exec", "-c", "features.multi_agent_v2.enabled=true", "-")  # still the harness's
        with self.assertRaises(ValueError):
            self.argv("exec", "-c", "features.multi_agent_v2=true", "-")

    def test_the_run_may_fix_the_login_shell_and_the_shell_snapshot(self):
        model = {**self.model, "fixed_settings": {"web_search": "disabled", "allow_login_shell": False,
                                                  "features.shell_snapshot": False}}
        self.argv("exec", "--disable", "shell_snapshot", "-c", "allow_login_shell=false", "-", model=model)
        for arguments in (["exec", "-c", "allow_login_shell=true", "-"],
                          ["exec", "--enable", "shell_snapshot", "-"]):
            with self.subTest(arguments=arguments), self.assertRaises(ValueError):
                self.argv(*arguments, model=model)


# --- C4, C5, the -C fix, C8 (unit): the CLI transport -------------------------------------------
# (told.json beside its output: in the harness-only folder, io/)
TELL = '''HARNESS_API = "codex-cli-v1"
import json, os, pathlib, subprocess, sys
out = sys.argv[sys.argv.index("--output") + 1]
seen = {key: value for key, value in os.environ.items() if key.startswith(("MH_TOKEN", "MH_TIME"))}
pathlib.Path(os.path.dirname(out), "told.json").write_text(json.dumps(seen))
result = subprocess.run(ARGV, input="Solve", text=True, capture_output=True)
if result.returncode: raise RuntimeError(result.stderr)
pathlib.Path(out).write_text("Complete proof.")
'''
# A Codex stand-in that keeps what it saw in the folder it was started in (the work folder).
SEEING = r'''
import json,os,pathlib,sys
''' + METER + r'''
view={'cwd':os.getcwd(),'argv':sys.argv[1:],'TMPDIR':os.environ.get('TMPDIR'),
      'CODEX_HOME':os.environ.get('CODEX_HOME'),
      'told':sorted(k for k in os.environ if k.startswith(('MH_TOKEN','MH_TIME'))),
      'root':sorted(os.listdir('/')),'tmp':sorted(os.listdir('/tmp')),
      'work':sorted(os.listdir('/work')) if os.path.isdir('/work') else None,
      'pid1':open('/proc/1/cmdline','rb').read().split(b'\0')[0].decode() if os.path.exists('/proc/1/cmdline') else ''}
pathlib.Path('view.json').write_text(json.dumps(view))
sys.stdin.read()
print(json.dumps({'type':'thread.started','thread_id':'root-thread'}),flush=True)
print(json.dumps({'type':'turn.started'}),flush=True)
usage=meter()
print(json.dumps({'type':'item.completed','item':{'type':'agent_message','text':'Complete proof.'}}),flush=True)
print(json.dumps({'type':'turn.completed','usage':usage}),flush=True)
'''


def fake_codex(root, source=SEEING):
    """A base model whose CLI is the Codex stand-in `source`, kept under `root`."""
    executable = root / "fake-bin" / "fake-codex"
    executable.parent.mkdir(parents=True, exist_ok=True)
    executable.write_text(f"#!{sys.executable}\n" + textwrap.dedent(source))
    executable.chmod(0o755)
    return {**codex_student(), "command": [str(executable)], "env": {"CODEX_HOME": str(root / "auth")},
            "agent_threads": 1, "sub_agents": False, "price_input": 2, "price_cached_input": 0.1,
            "price_cache_write": 2.5, "price_output": 10}


class TransportTests(CliFolder):
    def fake(self, source=SEEING, root=None):
        return fake_codex(root or self.root, source)

    def test_launch_json_records_the_limits_and_tell_limits_tells_the_harness_only(self):
        argv = repr(["codex", "exec", "--json", "-"])
        for tell in (False, True):
            with self.subTest(tell=tell):
                name = f"solver-{2 if tell else 1:03d}"
                result = self.harness(TELL.replace("ARGV", argv), [self.fake()], sandbox=False, name=name,
                                      problem_token_limit=123456.7, problem_timeout_seconds=43200,
                                      tell_limits=tell)
                self.assertEqual(result["status"], "ok", result)
                told = json.loads(self.solver("io", "told.json", name=name).read_text())
                if tell:
                    self.assertEqual(told, {"MH_TOKEN_LIMIT": "123456", "MH_TIME_LIMIT_SECONDS": "43200",
                                            "MH_TOKEN_WEIGHTS": json.dumps({
                                                "input": 1.0, "cached_input": 0.05, "cache_write": 1.25,
                                                "output": 5.0})})
                else:
                    self.assertEqual(told, {})
                launch = json.loads(self.solver("launch.json", name=name).read_text())
                self.assertEqual(launch["limits"], {"problem_timeout_seconds": 43200,
                                                    "problem_token_limit": 123456.7,
                                                    "max_parallel_calls": 2})
                view = json.loads(self.solver("work", "view.json", name=name).read_text())
                self.assertEqual(view["told"], [])  # the Codex CLI never gets them

    def test_a_relative_cd_is_given_to_codex_as_the_folder_it_starts_in(self):
        # Codex resolves -C from the folder it starts in, which validate_argv already made the -C
        # folder: `-C inner` from inner/ fails in Codex 0.160.0 ("No such file or directory").
        argv = repr(["codex", "exec", "-C", "inner", "--json", "-"])
        source = TELL.replace("ARGV", argv).replace("result = ", 'pathlib.Path("inner").mkdir()\nresult = ')
        result = self.harness(source, [self.fake()], sandbox=False)
        self.assertEqual(result["status"], "ok", result)
        view = json.loads(self.solver("work", "inner", "view.json").read_text())
        work = Path(view["cwd"])
        self.assertEqual(work.name, "inner")
        self.assertEqual(view["argv"][view["argv"].index("-C") + 1], str(work))

    def episode(self, model, root=None):
        root = root or self.root
        source = root / "bundle" / "harness.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text('HARNESS_API = "codex-cli-v1"\n')
        bwrap = lambda name, *args, **kwargs: (  # noqa: E731
            "/usr/bin/bwrap" if name == "bwrap" else REAL_WHICH(name, *args, **kwargs))
        with patch.object(cli_episode.shutil, "which", side_effect=bwrap), \
                patch.object(cli_episode.sys, "platform", "linux"):
            episode = cli_episode.CliEpisode(source, "Problem", [model], {}, root / "solver",
                                            sandbox_root=root / "sandbox", sandbox=False)
        episode.directory.mkdir(exist_ok=True)
        episode.prepare()
        return episode

    def test_tool_roots_are_readable_and_their_bins_first_on_the_systems_path(self):
        tools = self.root / "toolchain"
        (tools / "bin").mkdir(parents=True)
        plain = self.episode(self.fake())
        self.assertEqual(plain.security_settings()["shell_environment_policy"]["set"]["PATH"],
                         runtime.child_environment().get("PATH", "/usr/bin:/bin"))
        episode = self.episode({**self.fake(), "tool_roots": [str(tools), str(self.root / "missing-root-q7")]})
        call = self.root / "call"
        call.mkdir()
        command, settings = episode.command(["exec", "-"], episode.work, call)
        self.assertIn(f'"{tools.resolve()}"="read"', " ".join(command))
        self.assertNotIn("missing-root-q7", " ".join(command))
        self.assertEqual(settings["shell_environment_policy"]["set"]["PATH"],
                         f"{tools.resolve() / 'bin'}:{cli_episode.SYSTEM_PATH}")

    def test_work_mount_runs_codex_in_a_namespace_with_the_work_folder_at_the_mount(self):
        root = runs_folder(self)
        model = {**self.fake(root=root), "work_mount": "/work", "tool_roots": [str(root)]}
        episode = self.episode(model, root)
        (episode.work / "sub").mkdir()
        call = root / "call"
        call.mkdir()
        command, settings = episode.command(["exec", "-C", "sub", "--json", "-"], episode.work / "sub", call)
        self.assertEqual(command[:3], ["/usr/bin/bwrap", "--die-with-parent", "--unshare-pid"])
        outer = command[:command.index("--")]
        pairs = list(zip(outer, outer[1:], outer[2:]))
        for expected in (("--bind", str(episode.work), "/work"), ("--bind", str(episode.temp), "/tmp"),
                         ("--bind", str(episode.home), cli_episode.CODEX_HOME_MOUNT),
                         ("--dev-bind", "/dev", "/dev"), ("0700", "--tmpfs", f"/tmp/codex-daemon-{os.geteuid()}")):
            self.assertIn(expected, pairs)
        self.assertEqual(outer[outer.index("--chdir") + 1], "/work/sub")
        self.assertEqual(outer[outer.index("--proc") + 1], "/proc")
        mirrored = {outer[i + 2] for i, word in enumerate(outer) if word in ("--bind", "--symlink")}
        self.assertNotIn("/tmp", {outer[i + 1] for i, word in enumerate(outer) if word == "--bind"})
        for entry in os.listdir("/"):
            path = "/" + entry
            if entry not in ("proc", "dev", "tmp") and (os.path.isdir(path) or os.path.islink(path)):
                self.assertIn(path, mirrored)
        codex = command[command.index("--") + 1:]
        self.assertEqual(codex[0], episode.cli_environment.command[0])
        self.assertEqual(codex[codex.index("-C") + 1], "/work/sub")
        table = next(word for word in codex if word.startswith("permissions.mh_base_model.filesystem="))
        self.assertIn('"/work"="write"', table)
        self.assertIn('"/tmp"="write"', table)
        for absent in (str(episode.work), str(episode.temp), ":slash_tmp", ":tmpdir"):
            self.assertNotIn(f'"{absent}"=', table)
        shell = settings["shell_environment_policy"]["set"]
        self.assertEqual((shell["HOME"], shell["TMPDIR"], shell["TMPPREFIX"]),
                         ("/work/.harness-home", "/tmp", "/tmp/zsh"))
        self.assertEqual(shell["PATH"], cli_episode.SYSTEM_PATH)  # the root has no bin/
        # Codex's project trust and an app-server's paths, in the namespace's spelling too.
        trusted = tomllib.loads((episode.home / "config.toml").read_text())["projects"]
        self.assertEqual(trusted["/work"], {"trust_level": "untrusted"})
        self.assertIn(str(episode.work), trusted)
        config = episode.rpc_isolation({"id": 1, "method": "thread/start", "params": {}},
                                       cwd=episode.work / "sub")["params"]["config"]
        self.assertEqual(set(config["projects"]), {str(episode.work / "sub"), "/work/sub"})
        message = episode.mounted_rpc({"id": 2, "method": "turn/start",
                                       "params": {"threadId": "t", "cwd": str(episode.work / "sub")}})
        self.assertEqual(message["params"]["cwd"], "/work/sub")
        # A harness that gives back the cwd a reply named: the host's spelling before the policy.
        given = episode.mounted_rpc({"id": 3, "method": "turn/start",
                                     "params": {"threadId": "t", "cwd": "/work/sub"}}, host=True)
        self.assertEqual(given["params"]["cwd"], str(episode.work / "sub"))
        self.assertEqual(episode.mounted_rpc(["not", "a", "request"], host=True), ["not", "a", "request"])
        policy = FixedPolicy(model)
        policy.validate_argv(["app-server"], episode.work, episode.work)
        reply = {"result": {"cwd": "/work/sub"}}
        cli_episode.CliEpisode.check_reply({"method": "thread/start"}, reply, policy, host=episode.unmounted)
        self.assertEqual(policy._rpc_cwd, episode.work / "sub")
        with self.assertRaises(ValueError):  # the host never names /work
            cli_episode.CliEpisode.check_reply({"method": "thread/start"}, reply, policy)
        self.assertEqual(episode.unmounted("/elsewhere/x"), "/elsewhere/x")

    def test_work_mount_refuses_what_its_codex_could_not_see(self):
        root = runs_folder(self)
        for model, where, words in (
                ({**self.fake(root=root), "work_mount": "/tmp"}, root, "system folder"),
                ({**self.fake(root=root), "work_mount": "/work"}, self.root, "under /tmp"),
                ({**self.fake(root=root), "work_mount": "work"}, root, "one folder")):
            with self.subTest(words=words), self.assertRaises(ValueError) as caught:
                self.episode(model, where)
            self.assertIn(words, str(caught.exception))
        with patch.object(runtime, "CLI_TRANSPORT_SANDBOX", True), self.assertRaises(ValueError):
            self.episode({**self.fake(root=root), "work_mount": "/work"}, root)


# --- C8 for real: bubblewrap around a Codex stand-in --------------------------------------------
@unittest.skipUnless(bwrap_works(), "needs Linux and a working bubblewrap")
class WorkMountLaunchTests(CliFolder):
    """The real launcher (bwrap) around the Codex stand-in: what the Codex process sees, and that
    the run is metered from its rollout as without the namespace."""

    def test_codex_runs_in_the_work_folder_at_the_mount_with_its_temp_folder_at_tmp(self):
        self.root = runs_folder(self)
        argv = repr(["codex", "exec", "--json", "-"])
        model = {**fake_codex(self.root), "work_mount": "/work"}
        result = self.harness(TELL.replace("ARGV", argv), [model], sandbox=False, tell_limits=True)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(result["usage"]["fake-codex"]["input"], 100)
        self.assertFalse(json.loads(self.solver("call-001", "observer.json").read_text())["partial"])
        view = json.loads(self.solver("work", "view.json").read_text())
        self.assertEqual((view["cwd"], view["TMPDIR"], view["CODEX_HOME"]),
                         ("/work", "/tmp", cli_episode.CODEX_HOME_MOUNT))
        self.assertEqual(view["told"], [])
        # /work holds the model's HOME alone: the problem and the output are in io/ beside it.
        self.assertEqual(view["work"], [".harness-home"])
        self.assertIn(f"codex-daemon-{os.geteuid()}", view["tmp"])
        self.assertTrue(view["pid1"].endswith("bwrap"), view["pid1"])  # a PID namespace of its own
        self.assertIn("work", view["root"])
        launch = json.loads(self.solver("call-001", "launch.json").read_text())
        self.assertTrue(launch["command"][0].endswith("bwrap"))


# --- models.<base>.cgroup_limits: a container's CPU, memory and process limits -------------------
LIMITS = {"cpus": 4, "memory_gib": 12, "pids": 768}  # docker run --cpus 4 --memory 12g --pids-limit 768
SHOWN = {"memory.max": "12884901888", "cpu.max": "400000 100000", "pids.max": "768"}


def scopes_work():
    """Whether systemd-run --user --scope applies LIMITS here (Linux, a systemd user manager with
    the cpu, memory and pids controllers)."""
    found = REAL_WHICH("systemd-run")
    if sys.platform != "linux" or found is None:
        return False
    return cli_episode.scope_problem(found, LIMITS, runtime.cli_environment()) is None


# The Codex stand-in that keeps what its cgroup shows: its own (/proc/self/cgroup), the limits in
# its cgroup's folder, and what /sys/fs/cgroup shows.
CGROUP_SEEING = SEEING.replace("pathlib.Path('view.json')", r'''def shown(path):
    try: return open(path).read().strip()
    except OSError as error: return type(error).__name__
own=[line[3:] for line in open('/proc/self/cgroup').read().splitlines() if line.startswith('0::')][0]
view['cgroup']=own
view['own']={name:shown('/sys/fs/cgroup'+own.rstrip('/')+'/'+name) for name in ('memory.max','cpu.max','pids.max')}
view['shown']={name:shown('/sys/fs/cgroup/'+name) for name in ('memory.max','cpu.max','pids.max','memory.swap.max')}
pathlib.Path('view.json')''')


class CgroupLimitsTests(CliFolder):
    """models.<base>.cgroup_limits: every Codex CLI process of a codex-cli-v1 run, with the model's
    commands, in a systemd scope of its own with a container's limits (review of 2026-10-21: the
    model saw the machine's 24 CPUs and 503 GiB and no limit, where MathArena's container had 4
    CPUs, 12 GiB and 768 processes, which its model read in /sys/fs/cgroup)."""

    def episode(self, model, root=None):
        root = root or self.root
        source = root / "bundle" / "harness.py"
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text('HARNESS_API = "codex-cli-v1"\n')
        which = lambda name, *args, **kwargs: (  # noqa: E731
            f"/usr/bin/{name}" if name in ("bwrap", "systemd-run") else REAL_WHICH(name, *args, **kwargs))
        with patch.object(cli_episode.shutil, "which", side_effect=which), \
                patch.object(cli_episode.sys, "platform", "linux"), \
                patch.object(cli_episode, "scope_problem", return_value=None):
            episode = cli_episode.CliEpisode(source, "Problem", [model], {}, root / "solver",
                                            sandbox_root=root / "sandbox", sandbox=False)
        episode.directory.mkdir(exist_ok=True)
        episode.prepare()
        return episode

    def test_each_codex_process_gets_a_scope_with_the_limits(self):
        root = runs_folder(self)
        call = root / "call"
        call.mkdir()
        scope = ["/usr/bin/systemd-run", "--user", "--scope", "--quiet", "--collect",
                 "-p", "OOMPolicy=continue", "-p", "CPUQuota=400%", "-p", "MemoryMax=12884901888",
                 "-p", "MemorySwapMax=12884901888", "-p", "TasksMax=768", "--"]
        # Without work_mount: the scope around Codex itself; nothing of /sys is granted.
        plain = self.episode({**fake_codex(root), "cgroup_limits": LIMITS}, root)
        command, _ = plain.command(["exec", "--json", "-"], plain.work, call)
        self.assertEqual(command[:len(scope)], scope)
        self.assertEqual(command[len(scope)], plain.cli_environment.command[0])
        self.assertNotIn("/sys/fs/cgroup", plain.base_entries())
        # With work_mount: the shim names the scope's folder, which bwrap shows read-only at
        # /sys/fs/cgroup in a cgroup namespace of its own; the model's commands may read it.
        mounted = self.episode({**fake_codex(root), "cgroup_limits": LIMITS, "work_mount": "/work"},
                               root / "mounted")
        command, _ = mounted.command(["exec", "--json", "-"], mounted.work, call)
        self.assertEqual(command[:len(scope)], scope)
        rest = command[len(scope):]
        self.assertEqual(rest[1:5], ["-I", "-S", "-c", cli_episode.CGROUP_SHIM])
        outer = rest[5:rest.index("--", 5)]
        self.assertEqual(outer[:4], ["/usr/bin/bwrap", "--die-with-parent", "--unshare-pid", "--unshare-cgroup"])
        at = outer.index("--ro-bind")
        self.assertEqual(outer[at:at + 3], ["--ro-bind", cli_episode.CGROUP_PLACEHOLDER, "/sys/fs/cgroup"])
        self.assertGreater(at, outer.index("/sys"))  # over the host's /sys
        self.assertEqual(mounted.base_entries()["/sys/fs/cgroup"], "read")
        # Without cgroup_limits nothing changes.
        bare = self.episode({**fake_codex(root), "work_mount": "/work"}, root / "bare")
        command, _ = bare.command(["exec", "--json", "-"], bare.work, call)
        self.assertEqual(command[:3], ["/usr/bin/bwrap", "--die-with-parent", "--unshare-pid"])
        self.assertNotIn("--unshare-cgroup", command)
        self.assertNotIn("/sys/fs/cgroup", bare.base_entries())

    def test_a_wrong_value_or_a_machine_without_scopes_stops_the_run_as_it_starts(self):
        for value, words in (({"cpus": 0}, "above 0"), ({"pids": 7.5}, "whole number"),
                             ({"memory": 12}, "not a limit"), ({}, "must map"), ("4", "must map"),
                             ({"cpus": True}, "above 0")):
            with self.subTest(value=value), self.assertRaises(ValueError) as caught:
                self.episode({**fake_codex(self.root), "cgroup_limits": value})
            self.assertIn(words, str(caught.exception))
        source = self.root / "bundle" / "harness.py"
        which = lambda name, *args, **kwargs: (  # noqa: E731
            "/usr/bin/systemd-run" if name == "systemd-run" else REAL_WHICH(name, *args, **kwargs))
        with patch.object(cli_episode, "scope_problem", return_value="no user manager"), \
                patch.object(cli_episode.shutil, "which", side_effect=which), \
                patch.object(cli_episode.sys, "platform", "linux"), \
                self.assertRaises(ValueError) as caught:
            cli_episode.CliEpisode(source, "Problem", [{**fake_codex(self.root), "cgroup_limits": LIMITS}],
                                   {}, self.root / "solver-2", sandbox_root=self.root / "sandbox", sandbox=False)
        self.assertIn("cgroup_limits: no user manager", str(caught.exception))
        # run.py check says so too.
        warnings = []
        warn = lambda text, where: warnings.append(text)  # noqa: E731
        for value in ({"cpus": -1}, LIMITS):
            entry = {**fake_codex(self.root), "cgroup_limits": value}
            workflow.check_model(SimpleNamespace(models={"m": entry}, data={}), warn, "m", entry, False, False)
        self.assertEqual(len([text for text in warnings if "cgroup_limits" in text]),
                         1 if REAL_WHICH("systemd-run") and sys.platform == "linux" else 2, warnings)
        self.assertEqual(workflow.MODEL_KEYS["cgroup_limits"], None)
        self.assertIn("cgroup_limits", workflow.BASE_MODEL_KEYS)

    @unittest.skipUnless(bwrap_works() and scopes_work(),
                         "needs Linux, bubblewrap and systemd-run --user scopes")
    def test_codex_and_its_commands_run_in_the_scope_and_see_its_limits(self):
        self.root = runs_folder(self)
        argv = repr(["codex", "exec", "--json", "-"])
        for mount in (None, "/work"):
            with self.subTest(mount=mount):
                name = "solver-002" if mount else "solver-001"
                model = {**fake_codex(self.root, CGROUP_SEEING), "cgroup_limits": LIMITS, "work_mount": mount}
                result = self.harness(TELL.replace("ARGV", argv), [model], sandbox=False, name=name)
                self.assertEqual(result["status"], "ok", result)
                self.assertEqual(result["usage"]["fake-codex"]["input"], 100)
                view = json.loads(self.solver("work", "view.json", name=name).read_text())
                self.assertEqual(view["own"], SHOWN, view)  # its own cgroup has the limits
                self.assertTrue(view["cgroup"].endswith(".scope") or mount, view)
                if mount:  # a container's view: its cgroup is the root, /sys/fs/cgroup shows it
                    self.assertEqual(view["cgroup"], "/")
                    self.assertEqual({key: view["shown"][key] for key in SHOWN}, SHOWN)
                    self.assertEqual(view["shown"]["memory.swap.max"], SHOWN["memory.max"])
                    self.assertTrue(view["pid1"].endswith("bwrap"), view["pid1"])


# --- C8 end to end: the real Codex and its command sandbox inside the namespace ------------------
PROBE = "; ".join([
    "echo pwd=$(pwd)", "echo home=$HOME", "echo tmpdir=$TMPDIR", "echo path=$PATH",
    "touch /work/w && echo work-write=ok || echo work-write=denied",
    "touch /tmp/t && echo tmp-write=ok || echo tmp-write=denied",
    "touch $HOME/h && echo home-write=ok || echo home-write=denied",
    "ls RECORDS >/dev/null 2>&1 && echo records-read=allowed || echo records-read=denied",
    "cat SECRET >/dev/null 2>&1 && echo secret-read=allowed || echo secret-read=denied",
    "mh-hello",
    "python3 -c 'import socket; socket.create_connection((\"127.0.0.1\", PORT), timeout=3)' >/dev/null 2>&1 "
    "&& echo network=allowed || echo network=denied",
    # Nothing in /work names the host's folders (the transport's requests did: 2026-10-21).
    "grep -rqsF HOSTROOT /work && echo host-path=found || echo host-path=none",
])
ANSWERING = '''HARNESS_API = "codex-cli-v1"
import argparse, json, pathlib, subprocess
p = argparse.ArgumentParser()
for name in ("--problem", "--output", "--model", "--reasoning-effort"): p.add_argument(name)
a = p.parse_args()
result = subprocess.run(["codex", "exec", "--json", "--skip-git-repo-check", "-"], input="Probe.",
                        text=True, capture_output=True)
if result.returncode: raise RuntimeError(result.stderr[-3000:])
final = ""
for line in result.stdout.splitlines():
    event = json.loads(line) if line.startswith("{") else {}
    item = event.get("item") or {}
    if event.get("type") == "item.completed" and item.get("type") == "agent_message": final = item["text"]
pathlib.Path(a.output).write_text(final)
'''


# A harness that runs one exec turn, then forks its thread with `codex exec fork`.
FORKING = '''HARNESS_API = "codex-cli-v1"
import argparse, json, pathlib, subprocess
p = argparse.ArgumentParser()
for name in ("--problem", "--output", "--model", "--reasoning-effort"): p.add_argument(name)
a = p.parse_args()
def run(*argv):
    result = subprocess.run(["codex", "exec", *argv, "--json", "--skip-git-repo-check", "-"],
                            input="Probe.", text=True, capture_output=True)
    if result.returncode: raise RuntimeError(result.stderr[-3000:])
    return [json.loads(line) for line in result.stdout.splitlines() if line.startswith("{")]
first = run()
thread = next(event["thread_id"] for event in first if event.get("type") == "thread.started")
final = [event["item"]["text"] for event in run("fork", thread)
         if event.get("type") == "item.completed" and event["item"].get("type") == "agent_message"]
pathlib.Path(a.output).write_text(final[-1])
'''


class Responses:
    """A local stand-in of the Responses API: a turn's first request gets one call of the shell
    tool the request offers (PROBE), the next one a final message; every request is kept."""

    def __init__(self):
        self.requests, self.script = [], None
        owner = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                self.send_response(404)
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                owner.requests.append(body)
                number = len(owner.requests)
                answered = any(isinstance(entry, dict) and entry.get("type") == "function_call_output"
                               for entry in body.get("input") or [])
                tools = [tool.get("name") for tool in body.get("tools") or [] if isinstance(tool, dict)]
                if answered:
                    item = {"type": "message", "role": "assistant", "id": f"msg_{number}",
                            "content": [{"type": "output_text", "text": "FINAL ANSWER"}]}
                elif "exec_command" in tools:
                    item = {"type": "function_call", "name": "exec_command", "call_id": f"call_{number}",
                            "arguments": json.dumps({"cmd": owner.script})}
                else:
                    item = {"type": "function_call", "name": "shell", "call_id": f"call_{number}",
                            "arguments": json.dumps({"command": ["bash", "-c", owner.script]})}
                usage = {"input_tokens": 100, "input_tokens_details": {"cached_tokens": 20},
                         "output_tokens": 30, "output_tokens_details": {"reasoning_tokens": 10},
                         "total_tokens": 130}
                events = [{"type": "response.created", "response": {"id": f"resp_{number}"}},
                          {"type": "response.output_item.done", "item": item},
                          {"type": "response.completed", "response": {"id": f"resp_{number}", "usage": usage}}]
                data = "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events).encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()

    def tool_output(self):
        return "\n".join(entry.get("output") if isinstance(entry.get("output"), str) else json.dumps(entry.get("output"))
                         for body in self.requests for entry in body.get("input") or []
                         if isinstance(entry, dict) and entry.get("type") == "function_call_output")


def real_codex():
    """The native Codex 0.160 on PATH, or None."""
    found = REAL_WHICH("codex")
    if not found or not cli_episode.cli_environment._native(os.path.realpath(found)):
        return None
    version = subprocess.run([found, "--version"], capture_output=True, text=True).stdout
    return os.path.realpath(found) if "codex-cli 0.160." in version else None


@unittest.skipUnless(bwrap_works() and real_codex(), "needs Linux, bubblewrap and the native Codex 0.160")
class WorkMountCodexTests(Folder):
    """A codex-cli-v1 run with work_mount against a local stand-in of the Responses API (no model,
    no credentials: a private Codex home of the test's own): the harness in `codex sandbox`, the
    real Codex exec in the namespace, and the model's one command in Codex's own sandbox there."""

    def setUp(self):
        super().setUp()
        runtime.INTERRUPT.clear()
        self.addCleanup(runtime.INTERRUPT.clear)
        self.root = runs_folder(self)
        self.responses = Responses()
        self.addCleanup(self.responses.close)

    def codex_run(self, harness, script="echo nothing", **changes):
        """A run of `harness` with the real Codex against the stand-in, its model's one command
        `script` (RECORDS, HOSTROOT, PORT and SECRET filled in): its result."""
        tools = self.root / "tools"
        (tools / "bin").mkdir(parents=True, exist_ok=True)
        (tools / "bin" / "mh-hello").write_text("#!/bin/sh\necho hello-from-tool-root\n")
        (tools / "bin" / "mh-hello").chmod(0o755)
        auth = self.root / "auth"
        auth.mkdir(exist_ok=True)
        (auth / "config.toml").write_text(
            'model_provider = "stand_in"\n[model_providers.stand_in]\nname = "stand-in"\n'
            f'base_url = "http://127.0.0.1:{self.responses.port}/v1"\nwire_api = "responses"\n'
            'env_key = "STAND_IN_KEY"\nrequest_max_retries = 0\nstream_max_retries = 0\n'
            'supports_websockets = false\n')
        self.responses.script = (script.replace("RECORDS", str(self.root / "solver-001"))
                                 .replace("HOSTROOT", str(self.root))
                                 .replace("PORT", str(self.responses.port))
                                 .replace("SECRET", str(auth / "config.toml")))
        model = {"backend": "codex", "command": [real_codex()], "model": "stand-in-model", "effort": "high",
                 "reasoning_summary": "auto", "web_search": "disabled", "name": "base_model",
                 "env": {"CODEX_HOME": str(auth), "STAND_IN_KEY": "not-a-key"}, "tool_roots": [str(tools)],
                 "work_mount": "/work", "price_input": 2, "price_cached_input": 0.1, "price_cache_write": 2.5,
                 "price_output": 10,
                 "fixed_settings": {"web_search": "disabled", "allow_login_shell": False,
                                    "features.shell_snapshot": False}, **changes}
        source = self.file("bundle/harness.py", harness)
        environment = {key: value for key, value in os.environ.items()
                       if key not in ("OPENAI_API_KEY", "CODEX_API_KEY", "OPENAI_BASE_URL")}
        with patch.dict(os.environ, environment, clear=True):
            return runtime.run_harness(source, "Problem", [model], {"problem_timeout_seconds": 300},
                                       self.root / "solver-001", sandbox_root=self.root / "sandbox",
                                       sandbox=True)

    def run_probe(self, script, **changes):
        """ANSWERING's run, its model's one command `script`: (its result, what the command
        printed as name=value lines)."""
        result = self.codex_run(ANSWERING, script, **changes)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual((self.root / "solver-001" / "proof.md").read_text(), "FINAL ANSWER")
        self.assertEqual(len(self.responses.requests), 2)
        self.assertEqual(result["usage"]["stand-in-model"]["input"], 200)
        observer = json.loads((self.root / "solver-001" / "call-001" / "observer.json").read_text())
        self.assertFalse(observer["partial"], observer)
        return result, dict(line.split("=", 1) for line in self.responses.tool_output().splitlines() if "=" in line)

    def test_an_exec_fork_is_metered_from_its_sources_total(self):
        # The real Codex: an exec turn (a command, then the answer: 2 requests of 100 input
        # tokens), then `exec fork` of its thread (one request, its history answered already):
        # the fork reports 300, its source's 200 and its own 100. Only the 100 is its spending.
        result = self.codex_run(FORKING)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(len(self.responses.requests), 3)
        self.assertEqual(result["usage"]["stand-in-model"]["input"], 300)
        for call in ("call-001", "call-002"):
            observer = json.loads((self.root / "solver-001" / call / "observer.json").read_text())
            self.assertFalse(observer["partial"], observer)
        events = [json.loads(line) for line in
                  (self.root / "solver-001" / "call-002" / "raw-events.jsonl").read_text().splitlines()]
        self.assertEqual([event["usage"]["input_tokens"] for event in events
                          if event.get("type") == "turn.completed"], [300])

    def test_the_models_command_works_in_the_mount_and_sees_no_host_path(self):
        _, seen = self.run_probe(PROBE)
        tools = self.root / "tools"
        self.assertEqual((seen["pwd"], seen["home"], seen["tmpdir"]), ("/work", "/work/.harness-home", "/tmp"))
        self.assertTrue(seen["path"].endswith(f"{tools / 'bin'}:{cli_episode.SYSTEM_PATH}"), seen["path"])
        for key, value in (("work-write", "ok"), ("tmp-write", "ok"), ("home-write", "ok"),
                           ("records-read", "denied"), ("secret-read", "denied"), ("network", "denied"),
                           ("host-path", "none")):
            self.assertEqual(seen.get(key), value, key)
        self.assertIn("hello-from-tool-root", self.responses.tool_output())
        work = self.root / "solver-001" / "work"
        self.assertTrue((work / "w").is_file())
        self.assertTrue((work / ".harness-home" / "h").is_file())

    @unittest.skipUnless(scopes_work(), "needs systemd-run --user scopes")
    def test_the_models_command_reads_its_containers_limits(self):
        # As a container's model read them: cat /sys/fs/cgroup/memory.max, cpu.max, pids.max.
        script = "; ".join([f"echo {name}=$(cat /sys/fs/cgroup/{name} 2>&1)" for name in SHOWN]
                           + ["echo cgroup=$(cat /proc/self/cgroup)",
                              "touch /sys/fs/cgroup/x 2>/dev/null && echo cgroup-write=ok || echo cgroup-write=denied"])
        _, seen = self.run_probe(script, cgroup_limits=LIMITS)
        self.assertEqual({name: seen.get(name) for name in SHOWN}, SHOWN, seen)
        self.assertEqual(seen["cgroup"], "0::/")
        self.assertEqual(seen["cgroup-write"], "denied")


# --- C6: the ask step's valid ---------------------------------------------------------------------
class ValidTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mh-valid-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        runtime.INTERRUPT.clear()
        self.context = SimpleNamespace(cancel_event=None, warn=lambda *a, **k: None, records=self.root)

    def plan(self, **changes):
        fields = dict(name="judge", model_name="judge", model={"backend": "claude", "model": "m"},
                      folder=self.root / "judge-001", inner=True, workspace=self.root / "ws", values={},
                      template_name="texts.judge", template="Grade.", prompt="Grade.", continuing="Grade.",
                      losing=None, unfinished=None, environment=None, temp=None, shell_reads=[],
                      must_exist=[], reads=[], writes=[], hidden=[], schema=None, attempts=3,
                      retry_template="{prompt}", valid="points_in(reply, 3 if setup.proof else 1) is not none",
                      names={"setup": {"proof": True}}, previous_rules={}, tools=False, ultracode=False,
                      network=False, resume_session=True, move_aside=[], saved=None)
        fields.update(changes)
        plan = steps.AskPlan(**fields)
        plan.folder.mkdir(parents=True, exist_ok=True)
        return plan

    def answered(self, plan, replies):
        sent = []

        def ask_once(plan, context, call, text, session_id, resume, replaces=None):
            sent.append((text, session_id, resume))
            return {"text": replies[len(sent) - 1], "session_id": f"session-{len(sent)}"}

        with patch.object(steps, "ask_once", side_effect=ask_once):
            return steps.ask_until_answered(plan, self.context), sent

    def test_a_reply_that_does_not_hold_valid_is_a_failed_attempt_and_the_next_a_new_session(self):
        answer, sent = self.answered(self.plan(), ["I think it holds.", "<points>3</points>"])
        self.assertEqual((answer["text"], answer["attempt"]), ("<points>3</points>", 2))
        self.assertEqual(len(answer["failures"]), 1)
        self.assertIn("does not hold valid", answer["failures"][0]["error"])
        self.assertEqual(sent, [("Grade.", None, False), ("Grade.", None, False)])

    def test_valid_reads_the_steps_names_and_every_attempt_may_fail(self):
        plan = self.plan(names={"setup": {"proof": False}}, attempts=2)
        with self.assertRaises(steps.Blocked):
            self.answered(plan, ["<points>3</points>", "<points>2</points>"])
        failed = json.loads((plan.folder / "error.json").read_text())["failed_attempts"]
        self.assertEqual([entry["attempt"] for entry in failed], [1, 2])

    def test_a_valid_formula_that_cannot_be_worked_out_blocks_the_step(self):
        with self.assertRaises(steps.Blocked) as caught:
            self.answered(self.plan(valid="points_in(reply, nothing)"), ["<points>1</points>"])
        self.assertIn("valid:", str(caught.exception))

    def test_without_valid_every_reply_holds(self):
        answer, _ = self.answered(self.plan(valid=None), [""])
        self.assertEqual((answer["text"], answer["attempt"]), ("", 1))


# --- C4 through the step: run_harness passes tell_limits on ---------------------------------------
STEP_FILE = """\
version: 2
folders: {run: runs/main}
models:
  base_model: {backend: codex, command: [codex], model: gpt-test, effort: max, web_search: disabled}
limits: {problem_timeout_seconds: 60}
flows:
  main: {records: folders.run, start: evaluate, nodes: {evaluate: {steps: [solver], next: end}}}
steps:
  solver: {kind: run_harness, api: codex-cli-v1, harness: '"HARNESS"', problem: '"Prove it."',
           models: [base_model], limits: limits, tell_limits: TELL}
"""


class StepTellLimitsTests(unittest.TestCase):
    def test_the_step_passes_tell_limits_to_the_episode(self):
        for tell in (True, False):
            with self.subTest(tell=tell), tempfile.TemporaryDirectory(prefix="mh-step-tell-") as folder:
                root = Path(folder).resolve()
                harness = root / "harness"
                harness.mkdir()
                (harness / "harness.py").write_text('HARNESS_API = "codex-cli-v1"\n')
                path = root / "workflow.yaml"
                path.write_text(STEP_FILE.replace("HARNESS", str(harness)).replace("TELL", json.dumps(tell)))
                loaded, _ = workflow.load(path)
                records = root / "records"
                context = steps.Context(workflow=loaded, flow="main", records=records,
                                        place=SimpleNamespace(folder=records / "solver", round=None),
                                        names={}, outputs={}, step_name="solver")
                seen = {}

                def run_harness(*args, **kwargs):
                    seen.update(kwargs)
                    return {"status": "candidate_error", "error": "stand-in"}

                with patch.object(runtime, "run_harness", side_effect=run_harness):
                    outputs = steps.run_harness(loaded.steps["solver"], context)
                self.assertIs(seen["tell_limits"], tell)
                self.assertEqual(outputs["status"], "candidate_error")


# --- The optional Claude system_prompt -------------------------------------------------------------
class SystemPromptTests(Folder):
    def test_an_ask_session_gets_its_models_system_prompt_and_a_base_model_never(self):
        model = {**claude_student(), "effort": "high", "system_prompt": "You grade answers."}
        workspace = self.root / "ws"
        workspace.mkdir()
        runtime.claude_once(model, "P", self.root / "ask", workspace, ask_session(tools=False))
        command = runtime.read_json(self.root / "ask" / "launch.json")["command"]
        self.assertEqual(command[command.index("--system-prompt") + 1], "You grade answers.")
        runtime.claude_once({**model, "system_prompt": " "}, "P", self.root / "blank", workspace,
                            ask_session(tools=False))
        runtime.claude_once(model, "P", self.root / "base", workspace, base_session(workspace))
        for name in ("blank", "base"):
            with self.subTest(name=name):
                self.assertNotIn("--system-prompt",
                                 runtime.read_json(self.root / name / "launch.json")["command"])


# --- A call folder a model reads keeps the folders its session may not read out of request.json ---
class HiddenRecordTests(Folder):
    """Every call's request.json listed the folders its session may not read: the folders of
    `folders` it does not use (the judge's references, named after their benchmark) and Claude
    Code's project folders of other runs. The next proposer reads rounds/, so a call folder there
    keeps them out of its request.json, whose whole copy is under the records folder's private/
    (review of 2026-10-21). The session's sandbox is the same either way."""

    def test_a_call_in_rounds_leaves_its_hidden_list_to_private(self):
        records = self.root / "run"
        workspace = records / "workspace"
        workspace.mkdir(parents=True)
        secret = self.root / "datasets" / "benchmark-name" / "references"
        secret.mkdir(parents=True)
        calls = {"public": records / "rounds" / "02" / "proposal" / "call-001",
                 "private": records / "private" / "rounds" / "02" / "evaluation" / "judge-001" / "call-001",
                 "outside": self.root / "elsewhere" / "call-001"}
        model = {**claude_student(), "shell": True}
        # Not kept: no tool-results folder of its own, so the three calls' settings can be compared.
        session = ask_session("proposer", tools=True, hidden=(secret,), keep=False)
        with patch.object(runtime, "RUN_TAG", str(records)):
            for name, call in calls.items():
                runtime.claude_once(model, "P", call, workspace, session)
        whole = runtime.read_json(records / "private" / "rounds" / "02" / "proposal" / "call-001" / "request.json")
        public = runtime.read_json(calls["public"] / "request.json")
        self.assertIn(str(secret), whole["hidden"])
        self.assertEqual((whole["deny_read"], whole["access"]["hidden"]), (whole["hidden"], whole["hidden"]))
        self.assertNotIn(str(secret), json.dumps(public))
        self.assertEqual(public["hidden_record"], "private/rounds/02/proposal/call-001/request.json")
        self.assertEqual({key: value for key, value in public.items() if key not in ("access", "hidden_record")},
                         {key: value for key, value in whole.items() if key not in ("access", "hidden", "deny_read")})
        self.assertEqual(public["access"], {key: value for key, value in whole["access"].items() if key != "hidden"})
        # A private step's call, and a call outside the flow's records, keep their whole record.
        for name in ("private", "outside"):
            with self.subTest(call=name):
                kept = runtime.read_json(calls[name] / "request.json")
                self.assertIn(str(secret), kept["hidden"])
                self.assertNotIn("hidden_record", kept)
        self.assertFalse((records / "private" / "elsewhere").exists())
        # The sandbox: the same settings and folders whatever the record keeps.
        launches = [runtime.read_json(calls[name] / "launch.json")["command"] for name in calls]
        for command in launches:
            settings = json.loads(command[command.index("--settings") + 1])
            self.assertEqual(settings, json.loads(launches[0][launches[0].index("--settings") + 1]))
        with patch.object(runtime, "RUN_TAG", None):
            self.assertIsNone(runtime.private_request(calls["public"]))


# --- Claude Code never sends the git status of the repository a session works in -----------------
# Run under `bwrap --unshare-net` by GitStatusTests: the real Claude Code, called by claude_once,
# against a local stand-in of the Messages API, in a folder of a scratch git repository; a control
# call is made as claude_once makes it but for the two switches. Prints what each request showed.
GIT_STATUS_HELPER = r'''
import json, subprocess, sys, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
runner, scratch, claude = sys.argv[1], Path(sys.argv[2]), sys.argv[3]
sys.path.insert(0, runner)
import runtime
requests = []
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args): pass
    def do_GET(self):
        self.send_response(404); self.end_headers()
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        requests.append(body)
        if not self.path.startswith("/v1/messages") or "count_tokens" in self.path:
            self.send_response(404); self.end_headers(); return
        usage = {"input_tokens": 10, "output_tokens": 5}
        events = [("message_start", {"type": "message_start", "message": {"id": "msg_1", "type": "message",
                   "role": "assistant", "model": body.get("model"), "content": [], "stop_reason": None,
                   "stop_sequence": None, "usage": usage}}),
                  ("content_block_start", {"type": "content_block_start", "index": 0,
                   "content_block": {"type": "text", "text": ""}}),
                  ("content_block_delta", {"type": "content_block_delta", "index": 0,
                   "delta": {"type": "text_delta", "text": "done"}}),
                  ("content_block_stop", {"type": "content_block_stop", "index": 0}),
                  ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn",
                   "stop_sequence": None}, "usage": {"output_tokens": 5}}),
                  ("message_stop", {"type": "message_stop"})]
        data = "".join(f"event: {n}\ndata: {json.dumps(e)}\n\n" for n, e in events).encode()
        self.send_response(200); self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(data))); self.end_headers(); self.wfile.write(data)
server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
threading.Thread(target=server.serve_forever, daemon=True).start()
repository = scratch / "repository"
(repository / "private-data-folder").mkdir(parents=True)
(repository / "private-data-folder" / "notes.md").write_text("x\n")
git = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
       "GIT_COMMITTER_EMAIL": "t@t", "HOME": str(scratch), "PATH": "/usr/bin:/bin"}
subprocess.run(["git", "init", "-q", "-b", "probe-branch-name", str(repository)], check=True, env=git)
(repository / "a.txt").write_text("a\n")
subprocess.run(["git", "-C", str(repository), "add", "a.txt"], check=True, env=git)
subprocess.run(["git", "-C", str(repository), "commit", "-q", "-m", "A commit subject"], check=True, env=git)
workspace = repository / "runs" / "search" / "workspace"
workspace.mkdir(parents=True)
(scratch / "claude-config").mkdir()
model = {"backend": "claude", "command": [claude], "model": "claude-opus-5-5", "effort": "high",
         "web_search": "disabled", "timeout_seconds": 120,
         "env": {"ANTHROPIC_BASE_URL": f"http://127.0.0.1:{server.server_address[1]}",
                 "ANTHROPIC_API_KEY": "not-a-key", "CLAUDE_CONFIG_DIR": str(scratch / "claude-config"),
                 "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1"}}
original = runtime.execute
def without_the_switches(command, directory, **kwargs):
    command = list(command)
    at = command.index("--settings") + 1
    settings = json.loads(command[at]); settings.pop("includeGitInstructions", None)
    command[at] = json.dumps(settings)
    env = {k: v for k, v in (kwargs.pop("env") or {}).items() if k != "CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS"}
    return original(command, directory, env=env, **kwargs)
found = {}
for name in ("control", "claude_once"):
    requests.clear()
    runtime.execute = without_the_switches if name == "control" else original
    session = runtime.Session(kind="ask", step="probe", model_name="proposer", tools=False, keep=False)
    try: reply = runtime.claude_once(model, "Say done.", scratch / name, workspace, session)["text"]
    except Exception as error: reply = f"{type(error).__name__}: {error}"
    sent = [json.dumps(body) for body in requests]
    found[name] = {"reply": reply, "requests": len(sent),
                   "git_status": [word for word in ("Current branch", "probe-branch-name", "private-data-folder",
                                                    "A commit subject", "gitStatus")
                                  if any(word in text for text in sent)]}
server.shutdown()
print(json.dumps(found))
'''


def real_claude():
    """The Claude Code CLI on PATH (2.1.x), or None."""
    found = REAL_WHICH("claude")
    if not found:
        return None
    try:
        version = subprocess.run([found, "--version"], capture_output=True, text=True, timeout=60).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    return os.path.realpath(found) if "(Claude Code)" in version else None


class GitStatusTests(Folder):
    """Claude Code (2.1.301, 2.1.322) puts the git status of the repository that holds a session's
    working folder into its first message: its branch, its changed and untracked files, its last
    commits. A run's folders lie in this repository, so it named the branch and the private data
    folders to the proposer (review of 2026-10-21). Every session goes without it."""

    def test_every_session_asks_claude_code_to_leave_the_git_status_out(self):
        workspace = self.root / "ws"
        workspace.mkdir()
        model = {**claude_student(), "env": {"CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS": ""}}
        runtime.claude_once(model, "P", self.root / "ask", workspace, ask_session(tools=False))
        runtime.claude_once(model, "P", self.root / "base", workspace, base_session(workspace))
        for name in ("ask", "base"):
            with self.subTest(name=name):
                request = runtime.read_json(self.root / name / "request.json")
                # A model's env cannot switch it back on (an empty value would).
                self.assertEqual(request["environment"]["CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS"], "1")
                self.assertIs(request["requested_overrides"]["includeGitInstructions"], False)
                command = runtime.read_json(self.root / name / "launch.json")["command"]
                settings = json.loads(command[command.index("--settings") + 1])
                self.assertIs(settings["includeGitInstructions"], False)

    @unittest.skipUnless(bwrap_works() and real_claude() and REAL_WHICH("git"),
                         "needs Linux, bubblewrap, git and the Claude Code CLI")
    def test_the_real_claude_code_sends_no_git_status(self):
        helper = self.root / "helper.py"
        helper.write_text(GIT_STATUS_HELPER, encoding="utf-8")
        scratch = self.root / "scratch"
        scratch.mkdir()
        done = subprocess.run(
            [REAL_WHICH("bwrap"), "--unshare-net", "--dev-bind", "/", "/", "--", sys.executable, "-I",
             str(helper), str(runtime.ROOT / "runner"), str(scratch), real_claude()],
            capture_output=True, text=True, timeout=600)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        found = json.loads(done.stdout.strip().splitlines()[-1])
        # The control shows that the stand-in sees the block when it is sent.
        self.assertEqual(found["control"]["reply"], "done", found)
        self.assertIn("probe-branch-name", found["control"]["git_status"], found)
        self.assertEqual(found["claude_once"]["reply"], "done", found)
        self.assertGreaterEqual(found["claude_once"]["requests"], 1, found)
        self.assertEqual(found["claude_once"]["git_status"], [], found)


# --- yamledit: a block list at its key's own indentation ------------------------------------------
class YamleditTests(unittest.TestCase):
    def test_a_list_at_its_keys_indentation_is_replaced_with_valid_yaml(self):
        # The Settings page and the offline demo splice a model's `command:` written as `- claude`
        # lines at the key's indentation; the new value used to land at that indentation.
        import yaml
        import yamledit
        cases = [
            ("models:\n  a:\n    command:\n    - claude\n    model: m\n",
             ["/usr/bin/python3", "-B", "/x/fake.py"]),
            ("models:\n  a:\n    command:   # note\n    - codex\n    model: m\n", ["codex", "-x"]),
            ("models:\n  a:\n    command:\n    - claude\n    model: m\n", "two\nlines"),
            ("top:\n- a\n- b\nnext: 1\n", {"k": [1, 2]}),
        ]
        for text, value in cases:
            with self.subTest(text=text, value=value):
                dotted = "top" if text.startswith("top") else "models.a.command"
                edited = yamledit.splice(text, {dotted: value})
                data = yaml.safe_load(edited)
                found = data["top"] if dotted == "top" else data["models"]["a"]["command"]
                self.assertEqual(found, value)
                if "# note" in text:
                    self.assertIn("command:   # note\n", edited)
                if dotted == "top":
                    self.assertEqual(data["next"], 1)
                else:
                    self.assertEqual(data["models"]["a"]["model"], "m")


# --- models.<codex>.stand_in: an offline stand-in program as a codex-cli-v1 run's Codex -------------
class StandInTests(unittest.TestCase):
    """The web UI's demo (ui/demo/fake_codex.py) and offline end-to-end checks run the shipped
    workflow with a stand-in program as the base model's Codex. A codex-cli-v1 run resolves its
    Codex strictly (a native executable, or the recognized routing wrapper), which refused every
    stand-in (an interpreter with its arguments): the demo's search blocked in round 1 and `run.py
    check` warned. `stand_in: true` takes the command as it is, with Codex's built-in provider and
    nothing of the trusted Codex home: no provider definition and no login."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="mh-stand-in-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.fake = self.root / "fake_codex.py"
        self.fake.write_text("print('stand-in')\n", encoding="utf-8")
        # The trusted home: a login and a provider configuration a stand-in must never get (the
        # provider has a field resolve() refuses).
        self.auth = self.root / "auth-home"
        self.auth.mkdir()
        (self.auth / "auth.json").write_text('{"tokens": "SECRET"}', encoding="utf-8")
        (self.auth / "config.toml").write_text(
            'model_provider = "proxy"\n[model_providers.proxy]\nbase_url = "http://x"\nnot_a_field = 1\n',
            encoding="utf-8")
        self.base = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.root), "CODEX_HOME": str(self.auth)}

    def model(self, **extra):
        return {"backend": "codex", "command": [sys.executable, "-B", str(self.fake)], "model": "m",
                "effort": "max", **extra}

    def test_only_a_stand_in_is_taken_as_it_is_without_the_trusted_home(self):
        with self.assertRaisesRegex(ValueError, "extra executable arguments"):
            cli_episode.cli_environment.resolve(self.model(), self.base)
        resolved = cli_episode.cli_environment.resolve(self.model(stand_in=True), self.base)
        self.assertEqual(resolved.command, [str(Path(sys.executable).resolve()), "-B", str(self.fake)])
        self.assertTrue(resolved.stand_in)
        self.assertEqual((resolved.provider, resolved.route()["openai_base_url"]), ("openai", None))
        home = self.root / "private-home"
        resolved.install_home(home, self.root)
        self.assertFalse((home / "auth.json").exists())  # never the account's login
        config = tomllib.loads((home / "config.toml").read_text(encoding="utf-8"))
        self.assertEqual(config["model_provider"], "openai")
        self.assertNotIn("model_providers", config)
        # Only `true` counts; a native Codex is unchanged by it.
        with self.assertRaises(ValueError):
            cli_episode.cli_environment.resolve(self.model(stand_in="yes"), self.base)

    def test_the_key_is_checked_and_check_resolves_a_stand_in_without_a_warning(self):
        warnings = []
        warn = lambda text, where: warnings.append(text)  # noqa: E731
        for backend, value in (("codex", True), ("codex", "yes"), ("claude", True)):
            entry = {"backend": backend, "command": [backend], "model": "m", "effort": "high",
                     "web_search": "disabled", "stand_in": value}
            workflow.check_model(SimpleNamespace(models={"m": entry}, data={}), warn, "m", entry, False, False)
        self.assertEqual([text for text in warnings if "stand_in" in text],
                         ["models.m.stand_in must be true or false",
                          "models.m.stand_in applies only to Codex: ignored"])
        self.assertIs(workflow.MODEL_KEYS["stand_in"], False)
        files = SimpleNamespace(models={"base": self.model(env={"CODEX_HOME": str(self.auth)})}, runner={},
                                sections={"runner": {"sandbox": False}}, data={}, near_line=lambda where: None)
        step = {"kind": "run_harness", "api": "codex-cli-v1", "models": ["base"]}
        with patch.object(engine.workflow_file, "every_step", lambda _: [("steps.solver", step)]), \
                patch.object(engine, "runner_value", lambda _, key: False):
            notes = [note.text for note in engine.codex_notes(files)]
            self.assertEqual(len(notes), 1, notes)
            self.assertIn("cannot resolve its Codex", notes[0])
            files.models["base"]["stand_in"] = True
            self.assertEqual([note.text for note in engine.codex_notes(files)], [])


if __name__ == "__main__":
    unittest.main()
