"""Offline tests for the settings helpers and the bridge to run.py.

    python -m unittest discover -s ui/tests -v

No model, provider or network is involved: where a search runs, its models are the stand-in
programs in tests/ (fake_codex.py, fake_codex_judge.py). The bridge tests need the interpreter
that runs run.py (Python 3.11+ with the requirements) and are skipped on an older one.
"""

import contextlib
import io
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(UI) not in sys.path:
    sys.path.append(str(UI))

import yaml

import bridge
import settings

try:
    import run
except Exception:  # noqa: BLE001 -- an interpreter older than run.py supports.
    run = None

needs_runner = unittest.skipUnless(run, "needs the Python that can import run.py (3.11+)")
needs_sh = unittest.skipIf(os.name == "nt", "the marker programs here are shell scripts")
GOOD = (ROOT / "workflows" / "workflow.yaml").read_text(encoding="utf-8")
SHIPPED = yaml.safe_load(GOOD)
# The usual macOS and Windows disks ignore letter case in file names; Linux disks do not.
CASE_BLIND = (ROOT / "WORKFLOWS" / "WORKFLOW.YAML").exists()
FAKE_CODEX = ROOT / "tests" / "fake_codex.py"
FAKE_JUDGE = ROOT / "tests" / "fake_codex_judge.py"


def write(path, text):
    """Exactly these bytes (text as UTF-8), with no newline translation on any platform."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return path


def program(path, text):
    write(path, text)
    os.chmod(path, 0o755)
    return path


def run_workflow():
    return ["sample", "propose", "evaluate", "select"]


def link(target, path):
    """A symbolic link, or None where the platform does not allow one."""
    try:
        os.symlink(str(target), str(path))
    except (OSError, NotImplementedError):
        return None
    return path


def fields(section):
    return next(group for group in settings.SCHEMA if group["section"] == section)["fields"]


def field(section, key):
    return next(item for item in fields(section) if item["key"] == key)


class Temporary(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-settings-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()


class YamlTests(Temporary):
    def test_a_file_that_is_not_utf8_is_shown_and_explained(self):
        path = write(self.root / "w.yaml", ("# r\u00e9glages\n" + GOOD).encode("cp1252"))
        text, values, error = settings.load_yaml(path)
        self.assertIn("not UTF-8", error)
        self.assertIn("line 1", error)
        self.assertIn("0xe9", error)
        self.assertIn("\ufffd", text.splitlines()[0])
        self.assertEqual(values["search"]["run_dir"], "../runs/tcs")  # Still usable for repair.
        later = write(self.root / "later.yaml", GOOD.encode() + "x: caf\xe9\n".encode("latin-1"))
        self.assertIn(f"line {GOOD.count(chr(10)) + 1} ", settings.load_yaml(later)[2])

    def test_utf16_is_recognised(self):
        text, values, error = settings.load_yaml(write(self.root / "w.yaml", GOOD.encode("utf-16")))
        self.assertIn("UTF-16", error)
        self.assertIn("run_dir: ../runs/tcs", text)
        self.assertEqual(values["benchmark"]["seed"], 42)

    def test_a_byte_order_mark_is_not_an_error(self):
        path = write(self.root / "w.yaml", b"\xef\xbb\xbf" + GOOD.encode())
        _, values, error = settings.load_yaml(path)
        self.assertEqual((error, values["benchmark"]["seed"]), ("", 42))

    def test_values_yaml_cannot_build_are_reported_not_raised(self):
        dated = write(self.root / "date.yaml", GOOD.replace("seed: 42", "seed: 2026-99-99"))
        text, values, error = settings.load_yaml(dated)
        self.assertEqual(values, {})
        self.assertIn("month must be in 1..12", error)
        self.assertIn("quotes", error)
        self.assertIn("seed: 2026-99-99", text)
        deep = write(self.root / "deep.yaml", "a: " + "[" * 5000 + "]" * 5000 + "\n")
        self.assertIn("RecursionError", settings.load_yaml(deep)[2])

    def test_a_file_that_cannot_be_opened_is_reported_not_raised(self):
        for path in (self.root / "missing.yaml", self.root, "a\0b.yaml"):
            with self.subTest(path=str(path)):
                text, values, error = settings.load_yaml(path)
                self.assertEqual((text, values), ("", {}))
                self.assertIn("could not be opened", error)

    def test_ordinary_problems_keep_their_messages(self):
        cases = {
            "": "empty",
            "- a\n- b\n": "must contain a YAML mapping",
            "a: [\n": "YAML syntax error",
            GOOD + "\x00": "YAML syntax error",
        }
        for content, expected in cases.items():
            with self.subTest(expected=expected):
                text, values, error = settings.load_yaml(write(self.root / "w.yaml", content))
                self.assertEqual((text, values), (content, {}))
                self.assertIn(expected, error)
        self.assertEqual(settings.load_yaml(write(self.root / "w.yaml", GOOD))[2], "")

    def test_a_path_that_cannot_be_resolved_is_left_blank(self):
        values = {
            "search": {"run_dir": "ru\0n", "seed_harness": 7},
            "storage": {"memory_dir": "memory", "answers_dir": ["a"]},
            "benchmark": "not a mapping",
        }
        paths = settings.resolve_paths(values, self.root / "w.yaml")
        self.assertEqual(paths["run_dir"], "")
        self.assertEqual(paths["memory_dir"], str(self.root / "memory"))
        self.assertEqual((paths["answers_dir"], paths["benchmark"]), ("", ""))
        self.assertEqual((paths["seed_harness"], paths["papers_dir"]), ("", ""))
        self.assertEqual(settings.resolve_paths(None, self.root / "w.yaml")["run_dir"], "")


class SchemaTests(Temporary):
    """The form offers what run.py v2 accepts, starts from the shipped values and says what they do."""

    @needs_runner
    def test_the_form_offers_exactly_the_settings_run_py_accepts(self):
        offered = {
            group["section"]: {item["key"] for item in group["fields"]} for group in settings.SCHEMA
        }
        # run.py accepts ultracode for either base model; the form offers it for the second one
        # (the Claude Code one) only.
        self.assertEqual(offered, {**run.SECTIONS, "target": run.STUDENT - {"ultracode"}})
        self.assertEqual(offered["target"], run.STUDENT - {"ultracode"})
        self.assertEqual(offered["target2"], run.STUDENT)
        self.assertEqual(settings.SECTIONS, list(SHIPPED)[1:])  # The shipped order, after workflow.
        self.assertEqual(settings.PRICES, list(run.PRICES))
        self.assertEqual(settings.EFFORTS, list(run.EFFORTS))
        self.assertEqual(settings.SUMMARIES, list(run.SUMMARIES))
        for role in ("proposer", "target", "target2", "judge"):
            self.assertEqual(field(role, "effort")["choices"], list(run.EFFORTS), role)
        for backend, defaults in settings.STUDENT_DEFAULTS.items():
            self.assertEqual(defaults["model"], run.DEFAULT_MODELS[backend])
            self.assertEqual(
                [defaults[key] for key in run.PRICES], list(run.DEFAULT_PRICES[backend])
            )
            self.assertEqual(defaults["command"], [backend])
        # The judge's settings are the critic's own: nothing of the v1 judge is left.
        from judge import critic

        self.assertEqual({item["key"] for item in fields("judge")}, set(critic.DEFAULTS))
        self.assertEqual(
            {item["key"]: item["default"] for item in fields("judge")},
            {**critic.DEFAULTS, "command": ["codex"]},
        )
        for name in ("JUDGE_SCHEMA", "JUDGE_FLAGS", "JUDGE_EXAMPLE", "SERVICE_TIERS"):
            self.assertFalse(hasattr(settings, name), name)

    # What the shipped workflow.yaml sets on purpose and run.py does not fill in for a key the file
    # leaves out (the models of the roles, the second base model's effort and ultracode), and the
    # shipped proposer's keys: it runs Claude Code, so it has ultracode and no windows_sandbox.
    CHOSEN = frozenset(
        {
            ("proposer", "backend"),
            ("proposer", "command"),
            ("proposer", "model"),
            ("target", "model"),
            ("target2", "model"),
            ("target2", "effort"),
            ("target2", "ultracode"),
        }
    )

    def test_defaults_are_the_shipped_values(self):
        """Except the three paths run.py leaves blank when they are left out (their value is the hint)
        and what CHOSEN lists: the form starts from what run.py fills in, not from the shipped models."""
        defaults = settings.field_defaults()
        blank = set(settings.BLANK_PATHS)
        for section, values in defaults.items():
            for key, value in values.items():
                if field(section, key).get("omit_default") and key not in SHIPPED[section]:
                    continue  # Left out of a file at its default (search.memory_margin).
                if (section, key) in self.CHOSEN or (section, key) == (
                    "proposer",
                    "windows_sandbox",
                ):
                    continue
                with self.subTest(setting=f"{section}.{key}"):
                    if (section, key) in blank:
                        self.assertEqual(value, "")
                        self.assertEqual(field(section, key)["placeholder"], SHIPPED[section][key])
                    else:
                        self.assertEqual(value, SHIPPED[section][key])
                        self.assertEqual(type(value), type(SHIPPED[section][key]))
            expected = set(SHIPPED[section]) | {
                key for key in values if field(section, key).get("omit_default")
            }
            if section == "proposer":
                expected = expected - {"ultracode"} | {
                    "windows_sandbox"
                }  # The form's proposer is Codex.
            if section == "target2":
                expected |= {"ultracode"}  # Claude Code's, whether or not the file sets it.
            self.assertEqual(set(values), expected, section)

    @needs_runner
    def test_the_form_starts_from_what_run_py_fills_in_for_a_key_left_out(self):
        """For every role, the defaults of a section the file leaves empty are check_model's."""
        path = write(
            self.root / "w.yaml",
            "workflow: [sample, propose, evaluate, select]\n"
            "benchmark: {path: jobs}\nsearch: {iterations: 4, run_dir: run}\n"
            "storage: {memory_dir: memory, answers_dir: answers}\n"
            "proposer: {}\ntarget: {}\ntarget2: {model: other}\njudge: {}\n",
        )
        config = run.load_config(path)
        form = settings.field_defaults()
        for role in ("proposer", "target", "target2"):
            for key, value in form[role].items():
                if (role, key) == ("target2", "model"):
                    continue  # The file names the second base model's model; off is its default.
                with self.subTest(setting=f"{role}.{key}"):
                    self.assertEqual(config[role][key], value)
            self.assertEqual(set(config[role]), set(form[role]), role)
        self.assertEqual(config["proposer"]["backend"], "codex")
        self.assertNotIn("ultracode", config["proposer"])

    def test_every_role_offers_the_same_efforts_and_the_students_their_backends(self):
        for role in ("proposer", "target", "target2", "judge"):
            self.assertEqual(field(role, "effort")["choices"], settings.EFFORTS)
            self.assertNotIn("ultra", field(role, "effort")["choices"])
        self.assertEqual(settings.EFFORTS, ["low", "medium", "high", "xhigh", "max"])
        self.assertEqual(field("target", "backend")["default"], "codex")
        self.assertEqual(field("target2", "backend")["default"], "claude")
        self.assertEqual(field("target", "shell")["when"], {"backend": "claude"})
        for key in ("windows_sandbox", "compact_tokens"):
            self.assertEqual(field("target2", key)["when"], {"backend": "codex"})
        # The proposer chooses its CLI like a base model; windows_sandbox is Codex's, ultracode Claude Code's.
        self.assertEqual(field("proposer", "backend")["default"], "codex")
        self.assertEqual(field("proposer", "backend")["choices"], settings.BACKENDS)
        self.assertEqual(field("proposer", "windows_sandbox")["when"], {"backend": "codex"})
        self.assertEqual(field("proposer", "ultracode")["when"], {"backend": "claude"})
        self.assertIs(field("proposer", "ultracode")["default"], False)
        self.assertNotIn("when", field("proposer", "network"))
        self.assertFalse(field("target2", "model").get("required"))  # Blank turns it off.

    def test_the_help_describes_what_the_runner_does_now(self):
        cases = {
            ("benchmark", "path"): ["one file per problem", "CSV or JSONL", "Resume"],
            ("benchmark", "batch_size"): ["0 = the whole set every round"],
            ("search", "seed_harness"): [
                "without a proposer call",
                "harness.py",
                "identity",
                "../seeds/goal",
                "one goal run of the problem",
            ],
            ("search", "cost_scope"): [
                "solves more problems",
                "cost margin",
                "time margin",
                "memory margin",
            ],
            ("search", "sandbox"): ["OS sandboxes", "codex sandbox", "empty scratch folder"],
            ("search", "reevaluate_incumbent"): ["reused"],
            ("proposer", "papers_dir"): ["research library", "index.md", "only reads it"],
            ("proposer", "network"): ["shell", "WebFetch"],
            ("proposer", "backend"): ["Codex", "Claude Code", "judge's files denied"],
            ("proposer", "ultracode"): ["ultracode", "sub-agents", "multiply", "Not tried"],
            ("target", "price_input"): [
                "Only the ratios matter",
                "fresh input token",
                "weighted tokens",
            ],
            ("target2", "price_output"): [
                "Weight of an output token",
                "reasoning included",
                "selection rule",
            ],
            ("search", "cost_margin"): ["weighted tokens", "time decides"],
            ("search", "memory_margin"): ["last tie-breaker", "memory (RAM)", "skipped"],
            ("target2", "model"): ["Blank turns the second base model off", "must differ"],
            ("limits", "max_parallel_calls"): ["in flight at once"],
            ("limits", "max_calls"): ["goal session is one call"],
            ("limits", "problem_timeout_seconds"): [
                "Active time",
                "paused or waiting to retry",
                "0 = no limit",
                "stopped with no output",
                "without the judge",
                "LIMIT_EXCEEDED",
            ],
            ("limits", "problem_token_limit"): [
                "Weighted tokens",
                "the number the Overview shows",
                "0 = no limit",
                "stopped with no output",
                "without the judge",
                "LIMIT_EXCEEDED",
                "goal session",
            ],
            ("target", "timeout_seconds"): ["goal session", "tried again for up to 15 minutes"],
            ("target", "compact_tokens"): ["compacted"],
            ("judge", "timeout_seconds"): ["retried once"],
            ("judge", "web_search"): ["confirming the exact statement"],
        }
        for (section, key), phrases in cases.items():
            for phrase in phrases:
                with self.subTest(setting=f"{section}.{key}", phrase=phrase):
                    self.assertIn(phrase, field(section, key)["help"])
        text = json.dumps(settings.SCHEMA)
        for old in ("judge.example", "judge YAML", "repair", "0.5", "pydantic", "snapshot"):
            self.assertFalse(old in text, f"{old!r} is a v1 notion")

    def test_the_limits_section_has_both_per_problem_limits_with_whole_number_fields(self):
        group = next(group for group in settings.SCHEMA if group["section"] == "limits")
        keys = [item["key"] for item in group["fields"]]
        self.assertEqual(
            keys,
            ["max_calls", "problem_timeout_seconds", "problem_token_limit", "max_parallel_calls"],
        )
        found = {item["key"]: item for item in group["fields"]}
        token = found["problem_token_limit"]
        self.assertEqual((token["type"], token["min"], token["default"]), ("int", 0, 0))
        self.assertIn("never shown to the judge", group["summary"])
        self.assertNotIn("student", json.dumps(group).lower())
        # A form with the limit set round-trips; a negative or fractional one is refused.
        form = settings.to_form({"limits": {"problem_token_limit": 3000000}})
        values = settings.from_form(form)[0]
        self.assertEqual(values["limits"]["problem_token_limit"], 3000000)
        for bad in (-1, 1.5, "lots"):
            form = settings.to_form({"limits": {"problem_token_limit": 1}})
            form["limits"]["problem_token_limit"] = bad
            self.assertIn("limits.problem_token_limit", settings.from_form(form)[1])

    def test_no_text_of_the_form_calls_a_base_model_a_student(self):
        """The sections keep run.py's names (target, target2) and the role keeps the name it is
        recorded under, but every title, label, hint and message of the form says base model."""
        self.assertNotIn("student", json.dumps(settings.SCHEMA).lower())
        titles = {group["section"]: group["title"] for group in settings.SCHEMA}
        self.assertEqual(titles["target"], "Base model (default model)")
        self.assertEqual(titles["target2"], "Second base model (optional)")
        off = settings.from_form(settings.to_form({"target2": {"model": ""}}))[0]
        written = settings.emit_workflow_yaml(off)
        self.assertIn("# Base model (default model): ", written)
        self.assertIn("blank: the second base model is off", written)
        self.assertNotIn("student", written.lower())
        same = settings.to_form({"target": {"model": "m"}, "target2": {"model": "m"}})
        blank = settings.to_form({"target": {"model": "m"}, "target2": {"model": "n"}})
        blank["target2"]["model"] = "  "
        for form in (same, blank):
            message = settings.from_form(form)[1]["target2.model"]
            self.assertIn("base model", message)
            self.assertNotIn("student", message.lower())

    def test_the_prompt_files_are_the_research_proposer_and_judge_files(self):
        self.assertEqual(
            [item["path"] for item in settings.PROMPT_FILES],
            [
                "prompts/research.md",
                "prompts/research_task.md",
                "prompts/proposer.md",
                "prompts/proposer_research.md",
                "judge/prompts/critic.md",
                "judge/prompts/critic_input.md",
            ],
        )
        files = {item["path"]: item for item in settings.PROMPT_FILES}
        for item in settings.PROMPT_FILES:
            self.assertTrue((ROOT / item["path"]).is_file(), item["path"])
            self.assertIn(item["identity"], settings.IDENTITY)
            self.assertIn(item["identity"], settings.BLOCKS_RESUME)
            if item.get("placeholders"):  # Who fills them in, named on the page.
                self.assertTrue(item["filled_by"], item["path"])
        template = files["judge/prompts/critic_input.md"]
        self.assertEqual(template["placeholders"], ["{instructions}", "{statement}", "{solution}"])
        self.assertIs(template["strict"], True)  # A save without one of them is refused.
        shipped = (ROOT / template["path"]).read_text(encoding="utf-8")
        self.assertEqual(settings.missing_placeholders(template, shipped), [])
        self.assertEqual(
            settings.missing_placeholders(template, "{statement} only"),
            ["{instructions}", "{solution}"],
        )
        self.assertEqual(settings.missing_placeholders(files["prompts/proposer.md"], ""), [])
        # The research prompt: run.py research fills in four names; a missing one is a warning.
        research = files["prompts/research.md"]
        self.assertEqual(
            research["placeholders"], ["{task}", "{keep_top}", "{papers_dir}", "{date}"]
        )
        self.assertNotIn("strict", research)
        self.assertEqual(research["identity"], "research")
        self.assertIs(settings.BLOCKS_RESUME["research"], False)
        shipped = (ROOT / research["path"]).read_text(encoding="utf-8")
        self.assertEqual(settings.missing_placeholders(research, shipped), [])
        for name in ("{task}", "{keep_top}", "{papers_dir}", "{date}"):
            self.assertIn(name, research["placeholders_help"])
        # The help texts name the proposer's research instructions by their new file.
        text = json.dumps([settings.SCHEMA, settings.PROMPT_FILES, settings.HOW_IT_RUNS])
        self.assertIn("prompts/proposer_research.md", text)
        self.assertNotIn("prompts/research.md is added", text)
        self.assertNotIn("prompts/research.md when", text)

    @needs_runner
    def test_the_placeholders_are_the_ones_the_critic_fills_in(self):
        from judge import critic

        files = {item["path"]: item for item in settings.PROMPT_FILES}
        template = files["judge/prompts/critic_input.md"]
        self.assertEqual(
            sorted(template["placeholders"]),
            sorted("{" + name + "}" for name in critic.PLACEHOLDER.pattern[3:-3].split("|")),
        )
        self.assertEqual(critic.PROMPTS, ROOT / "judge" / "prompts")


class FormTests(Temporary):
    def test_a_file_of_any_shape_becomes_a_complete_form(self):
        shapes = [
            "benchmark: [1]\nsearch: [2]\nstorage: [3]\nproposer: [4]\ntarget: [5]\nlimits: [6]\njudge: [7]\n",
            "benchmark: x\nsearch: y\nstorage: z\nproposer: p\ntarget: t\ntarget2: u\njudge: j\n",
            "benchmark:\nsearch:\nstorage:\nproposer:\ntarget:\ntarget2:\nlimits:\njudge:\n",
            "benchmark: 1\nsearch: 2.5\nstorage: true\nproposer: 2026-01-01\ntarget: ~\n",
            "1: a\n2.5: b\ntrue: c\nnull: d\n2026-01-01: e\nsearch: {1: 2, null: 3, run_dir: run}\n",
            "target: {backend: [claude], command: codex, model: {a: 1}}\ntarget2: {backend: x}\n",
            "judge: {args: {a: b}, config: j.yaml}\nworkflow: sample\n",
        ]
        keys = {
            group["section"]: {item["key"] for item in group["fields"]} for group in settings.SCHEMA
        }
        for text in shapes:
            with self.subTest(text=text):
                form = settings.to_form(yaml.safe_load(text))
                self.assertEqual({section: set(form[section]) for section in keys}, keys)
                self.assertTrue(all(isinstance(name, str) for name in form["_unknown"]))
                json.dumps(form, default=str)
                typed, _ = settings.from_form(form)
                settings.emit_workflow_yaml(typed)  # A preview must not fail either.
        defaults = settings.field_defaults()
        for odd in (None, [], "text", 3):
            self.assertEqual(settings.to_form(odd)["search"], defaults["search"])
        form = settings.to_form(yaml.safe_load(shapes[4]))
        self.assertEqual(
            sorted(form["_unknown"]), ["1", "2.5", "2026-01-01", "None", "search.1", "search.None"]
        )
        # The settings of the old judge are unknown now, like any other key run.py rejects.
        self.assertEqual(
            sorted(settings.to_form(yaml.safe_load(shapes[6]))["_unknown"]),
            ["judge.args", "judge.config"],
        )

    def test_a_malformed_form_gives_field_errors_not_exceptions(self):
        for odd in (None, [], "text", {"target": [1], "target2": "x", "benchmark": "x"}):
            with self.subTest(form=odd):
                values, errors = settings.from_form(odd)
                self.assertEqual(values["target"]["backend"], "codex")
                self.assertEqual(values["target2"]["backend"], "claude")
                self.assertEqual(errors, {}, odd)
        form = settings.to_form({})
        form["search"]["iterations"] = 10**400
        form["proposer"]["command"] = 5
        form["target"]["price_input"] = "a lot"
        form["search"]["cost_margin"] = 1
        form["benchmark"]["batch_size"] = -1
        values, errors = settings.from_form(form)
        self.assertEqual(
            set(errors),
            {
                "search.iterations",
                "proposer.command",
                "target.price_input",
                "search.cost_margin",
                "benchmark.batch_size",
            },
        )
        self.assertIn("below 1", errors["search.cost_margin"])
        self.assertIn("command: [5]", settings.emit_workflow_yaml(values))
        form["target"]["effort"] = "ultra"
        self.assertIn("target.effort", settings.from_form(form)[1])

    def test_numbers_are_kept_as_typed(self):
        form = settings.to_form({})
        form["target"].update(price_input="12.0", price_output="60", timeout_seconds=" 30 ")
        form["benchmark"]["batch_size"] = "0"
        values, errors = settings.from_form(form)
        self.assertEqual(errors, {})
        self.assertEqual(
            [type(values["target"][key]) for key in ("price_input", "price_output")], [float, int]
        )
        self.assertEqual(
            (values["target"]["timeout_seconds"], values["benchmark"]["batch_size"]), (30, 0)
        )
        loaded = yaml.safe_load(settings.emit_workflow_yaml(values))
        self.assertEqual(loaded["target"]["price_input"], 12.0)
        self.assertIsInstance(loaded["target"]["price_input"], float)

    def test_a_student_follows_its_backend(self):
        form = settings.to_form(
            {"target": {"backend": "claude"}, "target2": {"backend": "codex", "model": "m"}}
        )
        self.assertEqual(form["target"]["model"], "claude-opus-5-5")
        self.assertEqual(form["target"]["command"], ["claude"])
        # run.py's defaults: the official rates of claude-opus-5-5 and gpt-6.1-sol.
        self.assertEqual(form["target"]["price_cached_input"], 0.2)
        self.assertEqual(form["target2"]["command"], ["codex"])
        self.assertEqual(form["target2"]["price_cached_input"], 0.1)
        values, errors = settings.from_form(form)
        self.assertEqual(errors, {})
        self.assertIn("shell", values["target"])
        self.assertNotIn("windows_sandbox", values["target"])
        self.assertNotIn("compact_tokens", values["target"])
        self.assertNotIn("shell", values["target2"])
        self.assertEqual(values["target2"]["compact_tokens"], 150000)
        form["target"]["reasoning_summary"] = "detailed"
        self.assertIn("auto or none", settings.from_form(form)[1]["target.reasoning_summary"])
        form["target"]["backend"] = "openai"
        values, errors = settings.from_form(form)
        self.assertIn("target.backend", errors)
        self.assertFalse({"shell", "windows_sandbox", "compact_tokens"} & set(values["target"]))

    def test_the_proposer_follows_its_backend(self):
        form = settings.to_form({"proposer": {"backend": "claude"}})
        self.assertEqual(form["proposer"]["command"], ["claude"])
        self.assertEqual(form["proposer"]["model"], "claude-opus-5-5")
        values, errors = settings.from_form(form)
        self.assertEqual(errors, {})
        self.assertIs(values["proposer"]["ultracode"], False)
        self.assertNotIn("windows_sandbox", values["proposer"])
        self.assertEqual(list(values["proposer"])[:3], ["backend", "command", "model"])
        form["proposer"]["ultracode"] = "true"
        self.assertIs(settings.from_form(form)[0]["proposer"]["ultracode"], True)
        form["proposer"]["ultracode"] = "maybe"
        self.assertIn("proposer.ultracode", settings.from_form(form)[1])
        form["proposer"]["ultracode"] = True
        form["proposer"]["reasoning_summary"] = "detailed"
        self.assertIn("auto or none", settings.from_form(form)[1]["proposer.reasoning_summary"])
        # Codex: the other way round.
        codex = settings.to_form({"proposer": {"ultracode": True}})
        values, errors = settings.from_form(codex)
        self.assertEqual((errors, values["proposer"]["backend"]), ({}, "codex"))
        self.assertIn("windows_sandbox", values["proposer"])
        self.assertNotIn("ultracode", values["proposer"])
        codex["proposer"]["reasoning_summary"] = "detailed"
        self.assertEqual(settings.from_form(codex)[1], {})
        codex["proposer"]["backend"] = "openai"
        values, errors = settings.from_form(codex)
        self.assertIn("proposer.backend", errors)
        self.assertFalse({"ultracode", "windows_sandbox"} & set(values["proposer"]))

    @needs_runner
    def test_the_second_base_models_ultracode_is_kept_and_read_by_run_py(self):
        self.assertEqual(field("target2", "ultracode")["when"], {"backend": "claude"})
        self.assertIs(field("target2", "ultracode")["default"], False)
        second = {**SHIPPED["target2"], "effort": "max", "ultracode": True}
        form = settings.to_form({**SHIPPED, "target2": second})
        self.assertEqual(form["_unknown"], [])
        values, errors = settings.from_form(form)
        self.assertEqual(errors, {})
        text = settings.emit_workflow_yaml(values)
        self.assertIn("\n  ultracode: true\n", text.split("\ntarget2:")[1].split("\nlimits:")[0])
        config = run.load_config(write(self.root / "workflows" / "w.yaml", text))
        loaded = config["target2"]
        self.assertEqual((loaded["effort"], loaded["ultracode"]), ("max", True))
        # Not written for a Codex second base model: run.py refuses it there.
        form["target2"].update(backend="codex", model="gpt-other")
        self.assertNotIn("ultracode", settings.from_form(form)[0]["target2"])

    def test_the_shipped_workflow_goes_through_the_form_unchanged(self):
        """Claude Code as the proposer, with ultracode: every shipped key survives to_form and from_form."""
        values, errors = settings.from_form(settings.to_form(SHIPPED))
        self.assertEqual(errors, {})
        self.assertEqual(
            (
                values["proposer"]["backend"],
                values["proposer"]["model"],
                values["proposer"]["ultracode"],
            ),
            ("claude", "claude-opus-5-5", True),
        )
        for section in ("proposer", "target", "target2"):
            expected = dict(SHIPPED[section])
            if section == "target2":
                expected.setdefault("ultracode", False)  # The form writes its default if left out.
            self.assertEqual(values[section], expected, section)
        text = settings.emit_workflow_yaml(values)
        self.assertEqual(yaml.safe_load(text)["proposer"], SHIPPED["proposer"])
        self.assertNotIn("windows_sandbox", text.split("target:")[0])

    def test_the_second_student_is_off_while_its_model_is_blank(self):
        for text in ("{}", "{target2: null}", "{target2: [1]}", "{target2: {model: ''}}"):
            with self.subTest(file=text):
                form = settings.to_form(yaml.safe_load(text))
                self.assertFalse(settings.target2_on(form))
                self.assertEqual(form["target2"]["model"], "")
        form = settings.to_form({"target2": {}})  # Present without a model: run.py's default model.
        self.assertTrue(settings.target2_on(form))
        self.assertEqual(form["target2"]["model"], "claude-opus-5-5")
        # Off: what run.py does not read cannot hold up a save.
        off = settings.to_form({"target2": {"model": "", "backend": "openai", "price_input": -1}})
        values, errors = settings.from_form(off)
        self.assertEqual((errors, values["target2"]["model"]), ({}, ""))
        self.assertIn("blank: the second base model is off", settings.emit_workflow_yaml(values))
        on = settings.to_form({"target": {"model": "same"}, "target2": {"model": "same"}})
        self.assertIn("must differ", settings.from_form(on)[1]["target2.model"])
        on["target2"]["model"] = "  "
        self.assertIn("turn the second base model off", settings.from_form(on)[1]["target2.model"])

    @needs_runner
    def test_what_the_form_writes_run_py_reads_the_same_way(self):
        for second in ("", "claude-opus-5-5"):
            with self.subTest(target2=second or "off"):
                form = settings.to_form(SHIPPED)
                form["target2"]["model"] = second
                form["target"].update(backend="claude", model="claude-other", command=["claude"])
                del form["target"]["shell"]  # Not in the file: the default applies.
                values, errors = settings.from_form(form)
                self.assertEqual(errors, {})
                path = write(
                    self.root / "workflows" / "w.yaml", settings.emit_workflow_yaml(values)
                )
                config = run.load_config(path)
                self.assertEqual(config["target"]["backend"], "claude")
                self.assertEqual(config["target"]["shell"], False)
                self.assertEqual(config["target2"] and config["target2"]["model"], second or None)

    @needs_runner
    def test_a_claude_code_proposer_written_by_the_form_is_read_by_run_py(self):
        form = settings.to_form(SHIPPED)
        values, errors = settings.from_form(form)
        self.assertEqual(errors, {})
        path = write(self.root / "workflows" / "w.yaml", settings.emit_workflow_yaml(values))
        config = run.load_config(path)
        self.assertEqual(config["proposer"]["backend"], "claude")
        self.assertIs(config["proposer"]["ultracode"], True)
        self.assertNotIn("windows_sandbox", config["proposer"])
        form["proposer"]["backend"] = "codex"
        values, errors = settings.from_form(form)
        path = write(self.root / "workflows" / "x.yaml", settings.emit_workflow_yaml(values))
        self.assertNotIn("ultracode", run.load_config(path)["proposer"])

    def test_strings_with_quotes_and_backslashes_round_trip(self):
        typed, _ = settings.from_form(settings.to_form({}))
        typed["benchmark"]["path"] = 'C:\\data\\"odd" name: #1.jsonl'
        typed["search"]["seed_harness"] = "seeds/it's here"
        typed["judge"]["command"] = ["codex", "--flag=a b"]
        typed["proposer"]["timeout_seconds"] = 0.00001
        loaded = yaml.safe_load(settings.emit_workflow_yaml(typed))
        self.assertEqual(loaded["benchmark"]["path"], typed["benchmark"]["path"])
        self.assertEqual(loaded["search"]["seed_harness"], "seeds/it's here")
        self.assertEqual(loaded["judge"]["command"], typed["judge"]["command"])
        self.assertEqual(loaded["proposer"]["timeout_seconds"], 0.00001)
        self.assertEqual(loaded["workflow"], ["sample", "propose", "evaluate", "select"])


class IdentityTests(Temporary):
    def test_shipped_files_are_recognised_under_any_spelling(self):
        workflows = ROOT / "workflows"
        for name in ("workflow.yaml", "Workflow.yaml", "WORKFLOW.SMOKE.YAML"):
            self.assertTrue(settings.is_template(workflows / name), name)
            self.assertTrue(settings.is_template(str(workflows / name)), name)
        self.assertTrue(
            settings.is_template(ROOT / "workflows" / ".." / "workflows" / "workflow.yaml")
        )
        self.assertFalse(settings.is_template(workflows / "workflow.local.yaml"))
        self.assertFalse(settings.is_template(workflows / "workflow.yaml.bak"))
        self.assertFalse(settings.is_template("a\0b"))

    def test_the_disk_decides_when_both_files_exist(self):
        """On a disk that tells letter case apart, an existing Workflow.yaml is the user's own file."""
        namesake = ROOT / "workflows" / "Workflow.yaml"

        def exact(first, second):  # What such a disk answers for two files that both exist.
            return os.path.abspath(first) == os.path.abspath(second)

        with mock.patch.object(settings.os.path, "samefile", side_effect=exact):
            self.assertFalse(settings.is_template(namesake))
            self.assertTrue(settings.is_template(namesake.with_name("workflow.yaml")))
            self.assertEqual(settings.writable_config(namesake), "")
        # Not there yet: writing it could create the template's file, so it stays protected.
        with mock.patch.object(settings.os.path, "samefile", side_effect=FileNotFoundError):
            self.assertTrue(settings.is_template(namesake))
            self.assertFalse(settings.is_template(namesake.with_name("mine.yaml")))

    def test_a_copy_is_not_the_template_but_a_link_to_it_is(self):
        copy = write(self.root / "workflows" / "workflow.yaml", GOOD)
        self.assertFalse(settings.is_template(copy))
        alias = link(ROOT / "workflows" / "workflow.yaml", self.root / "mine.yaml")
        if alias is None:
            self.skipTest("this platform does not allow symbolic links here")
        self.assertTrue(settings.is_template(alias))
        self.assertIn("read-only", settings.writable_config(alias, [str(alias)]))
        folder = link(ROOT / "workflows", self.root / "elsewhere")
        self.assertTrue(settings.is_template(folder / "workflow.smoke.yaml"))
        self.assertTrue(settings.same_file(folder, ROOT / "workflows"))
        self.assertFalse(settings.same_file(self.root, ROOT / "workflows"))

    def test_a_template_cannot_be_saved_under_another_letter_case(self):
        reason = settings.writable_config(ROOT / "workflows" / "Workflow.yaml")
        self.assertIn("read-only", reason)
        self.assertIn("workflow.yaml", reason)  # Says which shipped file the name stands for.
        self.assertIn("Workflow.yaml", reason)
        self.assertIn(
            "read-only", settings.writable_config(ROOT / "workflows" / "WORKFLOW.SMOKE.yaml")
        )
        self.assertEqual(settings.writable_config(ROOT / "workflows" / "Workflow.local.yaml"), "")

    def test_folders_are_allowed_by_identity(self):
        opened = write(self.root / "real" / "mine.yaml", "workflow: []\n")
        self.assertEqual(settings.writable_config(opened.with_name("copy.yaml"), [str(opened)]), "")
        self.assertNotEqual(settings.writable_config(self.root / "other.yaml", [str(opened)]), "")
        alias = link(self.root / "real", self.root / "alias")
        if alias is not None:
            self.assertEqual(settings.writable_config(alias / "copy.yaml", [str(opened)]), "")
        if CASE_BLIND:
            self.assertEqual(settings.writable_config(ROOT / "WORKFLOWS" / "mine.local.yaml"), "")
        # Entries that are not usable paths allow nothing and break nothing.
        self.assertNotEqual(settings.writable_config(self.root / "x.yaml", [None, 5, "a\0b"]), "")
        self.assertNotEqual(settings.writable_config("a\0b.yaml"), "")

    def test_the_list_of_workflow_files_marks_templates_by_identity(self):
        listed = settings.list_configs([None, 5, "a\0b.yaml", str(self.root / "missing.yaml")])
        flags = {
            Path(entry["path"]).name: entry["template"]
            for entry in listed
            if entry["kind"] == "workflow"
        }
        self.assertTrue(flags["workflow.yaml"] and flags["workflow.smoke.yaml"])
        self.assertFalse(any(entry["kind"] == "recent" for entry in listed))
        mine = write(self.root / "mine.yaml", "workflow: []\n")
        recent = [str(mine)]
        alias = link(ROOT / "workflows" / "workflow.yaml", self.root / "alias.yaml")
        if CASE_BLIND:
            recent.append(str(ROOT / "workflows" / "WORKFLOW.yaml"))
        listed = settings.list_configs(recent + ([str(alias)] if alias else []))
        by_path = {entry["path"]: entry for entry in listed}
        self.assertFalse(by_path[str(mine)]["template"])
        if CASE_BLIND:
            self.assertTrue(by_path[str(ROOT / "workflows" / "WORKFLOW.yaml")]["template"])

    def test_the_kind_of_problem_set_follows_the_disk(self):
        self.assertEqual(settings.benchmark_kind(""), "")
        self.assertEqual(settings.benchmark_kind(str(self.root / "jobs")), "missing")
        (self.root / "jobs").mkdir()
        self.assertEqual(settings.benchmark_kind(str(self.root / "jobs")), "folder")
        self.assertEqual(settings.benchmark_kind(str(write(self.root / "p.csv", "id\n"))), "file")
        self.assertEqual(settings.benchmark_kind("a\0b"), "missing")


class RebaseTests(Temporary):
    def values(self):
        values, errors = settings.from_form(settings.to_form({}))
        self.assertEqual(errors, {})
        values["benchmark"]["path"] = "jobs"
        values["search"].update(run_dir="../runs/tcs", seed_harness="seeds/mine")
        values["storage"].update(memory_dir="memory", answers_dir="./answers")
        values["proposer"].update(papers_dir="../papers", command=["tools/codex", "tools/keep.me"])
        values["target"]["command"] = ["./bin/codex", "--flag=a/b"]
        values["target2"]["command"] = ["bin/claude"]
        values["judge"]["command"] = ["tools/judge-codex"]
        return values

    def test_a_moved_file_reaches_the_same_places(self):
        old = self.root / "a" / "first.yaml"
        new = self.root / "b" / "c" / "second.yaml"
        new.parent.mkdir(parents=True)
        old.parent.mkdir()
        values = self.values()
        before = json.dumps(values, sort_keys=True)
        moved = settings.rebase_paths(values, old, new)
        self.assertEqual(json.dumps(values, sort_keys=True), before)  # The input is not changed.
        self.assertEqual(settings.resolve_paths(moved, new), settings.resolve_paths(values, old))
        self.assertEqual(moved["search"]["run_dir"], "../../runs/tcs")
        self.assertEqual(moved["search"]["seed_harness"], "../../a/seeds/mine")
        self.assertEqual(moved["benchmark"]["path"], "../../a/jobs")
        self.assertEqual(moved["storage"]["memory_dir"], "../../a/memory")
        self.assertEqual(moved["proposer"]["command"], ["../../a/tools/codex", "tools/keep.me"])
        self.assertEqual(moved["target"]["command"], ["../../a/bin/codex", "--flag=a/b"])
        self.assertEqual(moved["target2"]["command"], ["../../a/bin/claude"])
        self.assertEqual(moved["judge"]["command"], ["../../a/tools/judge-codex"])
        # The folders work as well as the files in them, and the same folder changes nothing.
        self.assertEqual(settings.rebase_paths(values, old.parent, new.parent), moved)
        self.assertEqual(settings.rebase_paths(values, old, old.with_name("other.yaml")), values)

    def test_absolute_blank_and_path_lookups_are_left_alone(self):
        values = self.values()
        absolute = str(self.root / "elsewhere" / "memory")
        values["storage"]["memory_dir"] = absolute
        values["proposer"].update(papers_dir="", command=["codex", "exec"])
        values["target"]["command"] = [str(self.root / "bin" / "codex")]
        values["judge"]["command"] = ["codex"]
        values["search"]["seed_harness"] = "  "
        (self.root / "new").mkdir()
        moved = settings.rebase_paths(values, self.root / "old", self.root / "new")
        self.assertEqual(moved["storage"]["memory_dir"], absolute)
        self.assertEqual(moved["proposer"]["papers_dir"], "")
        self.assertEqual(moved["proposer"]["command"], ["codex", "exec"])
        self.assertEqual(moved["target"]["command"], values["target"]["command"])
        self.assertEqual(moved["judge"]["command"], ["codex"])
        self.assertEqual(moved["search"]["seed_harness"], "  ")
        # From a folder next to the old one this already means the same place.
        self.assertEqual(moved["search"]["run_dir"], "../runs/tcs")
        self.assertEqual(moved["benchmark"]["path"], "../old/jobs")

    def test_odd_shapes_are_passed_through(self):
        for odd in (None, [], "text", {"search": [1], "proposer": {"command": []}, "judge": None}):
            self.assertEqual(settings.rebase_paths(odd, self.root, self.root / "x"), odd)
        values = {"search": {"run_dir": 5}, "storage": {"memory_dir": "m\0m"}}
        self.assertEqual(settings.rebase_paths(values, self.root / "a", self.root / "b"), values)
        form = {"judge": {"command": "tools/codex\nexec\n"}}  # A form may hold text.
        moved = settings.rebase_paths(form, self.root / "a", self.root / "b")
        self.assertEqual(moved["judge"]["command"], ["../a/tools/codex", "exec"])

    def test_a_linked_folder_is_followed_the_way_the_runner_follows_it(self):
        far = self.root / "disk" / "deep" / "store"
        far.mkdir(parents=True)
        (self.root / "a").mkdir()
        (self.root / "b").mkdir()
        if link(far, self.root / "a" / "store") is None:
            self.skipTest("this platform does not allow symbolic links here")
        values = {"storage": {"memory_dir": "store", "answers_dir": "store/../answers"}}
        moved = settings.rebase_paths(values, self.root / "a", self.root / "b")
        new, old = self.root / "b" / "w.yaml", self.root / "a" / "w.yaml"
        self.assertEqual(settings.resolve_paths(moved, new), settings.resolve_paths(values, old))
        self.assertEqual(moved["storage"]["memory_dir"], "../a/store")  # The link's name is kept.
        # "store/.." is the folder above the link's target, not the folder holding the link.
        self.assertEqual(
            settings.resolve_paths(moved, new)["answers_dir"], str(far.parent / "answers")
        )

    def test_windows_paths_follow_the_same_rule(self):
        """The same arithmetic under Windows path rules (drive letters, backslashes), tried on ntpath."""
        import ntpath

        values = {
            "benchmark": {"path": "D:\\bench\\jobs"},
            "search": {"run_dir": "..\\runs\\tcs", "seed_harness": "..\\seeds\\goal"},
            "storage": {"memory_dir": "../memory", "answers_dir": ""},
            "proposer": {"command": ["tools\\codex.cmd", "exec"]},
            "target": {"command": ["claude"]},
        }
        old, new = "C:\\repo\\workflows\\a.yaml", "C:\\repo\\elsewhere\\deep\\b.yaml"
        with mock.patch.object(settings.os, "path", ntpath), mock.patch.object(
            settings.os, "sep", "\\"
        ):
            near = settings.rebase_paths(values, old, new)
            far = settings.rebase_paths(values, "C:\\repo\\workflows", "E:\\work")
        self.assertEqual(near["search"]["run_dir"], "..\\..\\runs\\tcs")
        self.assertEqual(near["search"]["seed_harness"], "..\\..\\seeds\\goal")
        self.assertEqual(near["storage"]["memory_dir"], "../../memory")  # The file's own style.
        self.assertEqual(near["storage"]["answers_dir"], "")
        self.assertEqual(near["benchmark"]["path"], "D:\\bench\\jobs")
        self.assertEqual(
            near["proposer"]["command"], ["..\\..\\workflows\\tools\\codex.cmd", "exec"]
        )
        self.assertEqual(near["target"]["command"], ["claude"])
        # On another drive only an absolute path reaches the old places.
        self.assertEqual(far["search"]["run_dir"], "C:\\repo\\runs\\tcs")
        self.assertEqual(far["storage"]["memory_dir"], "C:\\repo\\memory")
        self.assertEqual(far["proposer"]["command"][0], "C:\\repo\\workflows\\tools\\codex.cmd")

    @needs_runner
    def test_run_py_reads_the_moved_file_as_the_same_configuration(self):
        old = self.root / "one" / "workflows" / "first.yaml"
        new = self.root / "two" / "second.yaml"
        new.parent.mkdir(parents=True)
        write(
            old.parent / "seeds" / "mine" / "harness.py",
            "def solve(problem, llm):\n    return ''\n",
        )
        values = self.values()
        values["target2"]["model"] = "claude-other"
        write(old, settings.emit_workflow_yaml(values))
        moved = settings.rebase_paths(values, old, new)
        write(new, settings.emit_workflow_yaml(moved))
        self.assertEqual(run.load_config(new), run.load_config(old))
        config = run.load_config(new)
        self.assertEqual(config["proposer"]["command"][0], str(old.parent / "tools" / "codex"))
        self.assertEqual(config["judge"]["command"][0], str(old.parent / "tools" / "judge-codex"))
        self.assertEqual(config["target2"]["command"][0], str(old.parent / "bin" / "claude"))
        self.assertEqual(config["search"]["seed_harness"], str(old.parent / "seeds" / "mine"))
        self.assertEqual(config["benchmark"]["path"], str(old.parent / "jobs"))


class DifferenceTests(unittest.TestCase):
    def test_file_changes_are_named(self):
        frozen = {"harness.py": "1", "a.md": "2", "gone.md": "3"}
        actual = {"harness.py": "9", "a.md": "2", ".DS_Store": "4"}
        self.assertEqual(
            bridge.changed_files(frozen, actual),
            " (.DS_Store was added, gone.md is missing, harness.py was changed)",
        )
        self.assertEqual(bridge.changed_files(frozen, dict(frozen)), "")
        self.assertEqual(bridge.changed_files(None, actual), "")


class Starts:
    """A stand-in for the run module whose preflight starts a program, the way a later run.py might."""

    def __init__(self, argv, how="run"):
        self.argv, self.how = argv, how

    def preflight(self, config):
        print("Warning: a note on stderr", file=sys.stderr)
        if self.how == "system":
            os.system(" ".join(shlex.quote(part) for part in self.argv))
        else:
            subprocess.run(self.argv, check=False)


class Fails:
    @staticmethod
    def preflight(config):
        raise ValueError("Executable not found for judge: nowhere")


class BridgeTests(Temporary):
    def workflow(self, name="workflow.yaml", **changes):
        """A v2 workflow run.py accepts whose models are offline stand-ins (nothing is sent)."""
        write(self.root / "jobs" / "a.md", "Prove that 1 + 1 = 2.\n")
        write(self.root / "jobs" / "b.txt", "Prove that 2 + 2 = 4.\n")
        write(self.root / "jobs" / "README.md", "Not a problem.\n")
        write(
            self.root / "seed" / "harness.py", "def solve(problem, llm):\n    return llm(problem)\n"
        )
        write(self.root / "seed" / "notes.md", "A prompt file the seed brings along.\n")
        (self.root / "answers").mkdir(exist_ok=True)
        proposer = program(
            self.root / "tools" / "proposer.py",
            "import subprocess, sys\nfrom pathlib import Path\n"
            # A proposer the provider refuses (HTTP 400, permanent): the round fails at once. (An
            # exit for no stated reason is transient: a runner that waits for the provider would
            # try it again without end.)
            "extra = []\n"
            "if Path(__file__).with_name('fail-proposer').exists():\n"
            "    extra = ['--fake-mode=fail-then-ok', '--fake-failures=99', '--fake-status=400']\n"
            f"raise SystemExit(subprocess.call([sys.executable, '-B', {str(FAKE_CODEX)!r}, *sys.argv[1:], *extra]))\n",
        )
        values = settings.field_defaults()
        values["benchmark"].update(path="jobs")
        values["search"].update(iterations=2, run_dir="run", seed_harness="seed", sandbox=False)
        values["storage"].update(memory_dir="memory", answers_dir="answers")
        values["proposer"].update(
            command=[sys.executable, "-B", str(proposer)],
            model="fake-proposer",
            papers_dir="",
            web_search="disabled",
            network=False,
            timeout_seconds=60,
        )
        values["target"].update(
            command=[sys.executable, "-B", str(FAKE_CODEX)], model="fake", timeout_seconds=60
        )
        values["target2"]["model"] = ""
        values["judge"].update(
            command=[sys.executable, "-B", str(FAKE_JUDGE), "--fake-judge=pass"],
            model="fake-judge",
            timeout_seconds=60,
        )
        for setting, value in changes.items():
            section, key = setting.split("__")
            values[section][key] = value
        return write(self.root / name, settings.emit_workflow_yaml(values))

    def plan(self, path, *flags, first=(), env=None):
        """Ask the bridge the way the server does: a separate process, the last line is the answer."""
        command = [sys.executable, "-B", str(UI / "bridge.py"), "plan", *first]
        completed = subprocess.run(
            [*command, "--config", str(path), *flags],
            capture_output=True,
            text=True,
            cwd=str(ROOT),
            env=dict(os.environ, **(env or {})),
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout.splitlines()[-1])

    def said(self, check, config):
        with self.assertRaises(Exception) as caught:
            check(config)
        return str(caught.exception)

    def test_only_a_plan_with_a_config_is_accepted(self):
        for arguments in (
            ["plan"],
            ["plan", "--config"],
            ["plan", "--preflight"],
            ["plan", "a", "b"],
            [],
        ):
            with self.subTest(arguments=arguments), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(bridge.main(arguments), 2)

    @needs_runner
    def test_the_plan_names_a_claude_code_proposer_and_its_ultracode_switch(self):
        fake = ROOT / "tests" / "fake_claude.py"
        values, _ = settings.from_form(
            settings.to_form(
                dict(
                    yaml.safe_load(self.workflow().read_text(encoding="utf-8")),
                    proposer={
                        "backend": "claude",
                        "command": [sys.executable, "-B", str(fake)],
                        "model": "claude-opus-5-5",
                        "ultracode": True,
                    },
                )
            )
        )
        path = write(self.root / "claude.yaml", settings.emit_workflow_yaml(values))
        answer = self.plan(path)
        self.assertTrue(answer["ok"], answer)
        self.assertEqual(
            {key: answer["proposer"][key] for key in ("name", "backend", "effort", "ultracode")},
            {"name": "claude-opus-5-5", "backend": "claude", "effort": "max", "ultracode": True},
        )
        self.assertEqual(answer["config"]["proposer"]["backend"], "claude")
        self.assertEqual(answer["preflight"], {"ok": True})
        # Ultracode is Claude Code's: run.py rejects it for Codex, and the plan says why.
        broken = yaml.safe_load(path.read_text(encoding="utf-8"))
        broken["proposer"]["backend"] = "codex"
        answer = self.plan(
            write(self.root / "codex.yaml", yaml.safe_dump(dict(broken, workflow=run_workflow())))
        )
        self.assertFalse(answer["ok"])
        self.assertIn("proposer.ultracode needs proposer.backend: claude", answer["error"])

    @needs_runner
    def test_the_plan_says_what_run_py_makes_of_the_file(self):
        path = self.workflow()
        answer = self.plan(path)
        self.assertTrue(answer["ok"], answer)
        config = run.load_config(path)
        self.assertEqual(answer["config"], json.loads(json.dumps(config)))
        self.assertIsNone(answer["config"]["target2"])
        self.assertEqual(answer["benchmark"], {"path": str(self.root / "jobs"), "kind": "folder"})
        self.assertEqual(answer["description"], "whole set each round")
        self.assertEqual(
            answer["problems"],
            {"count": 2, "ids": ["a", "b"], "files": {"a": "a.md", "b": "b.txt"}},
        )
        self.assertEqual(answer["batches"], [["a", "b"], ["a", "b"]])
        self.assertEqual([student["name"] for student in answer["students"]], ["fake"])
        self.assertEqual(
            answer["proposer"],
            {
                "name": "fake-proposer",
                "backend": "codex",
                "effort": "max",
                "ultracode": False,
                "web_search": "disabled",
                "network": False,
                "timeout_seconds": 60,
            },
        )
        self.assertEqual(
            answer["seed"],
            {
                "path": str(self.root / "seed"),
                "folder": str(self.root / "seed"),
                "files": ["harness.py", "notes.md"],
            },
        )
        self.assertEqual(
            answer["sandbox"], {"enabled": False, "available": run.sandbox_available()}
        )
        self.assertEqual(answer["selection"], run.selection_text(config))
        self.assertEqual(answer["preflight"], {"ok": True})
        self.assertEqual(
            answer["resume"],
            {
                "run_exists": False,
                "run_dir_empty": True,
                "can_resume": None,
                "differences": [],
                "parts": [],
                "runner_only": False,
                "added_problems": [],
                "new_problems": False,
                "stop_after": None,
                "paused": None,
                "soft_changes": [],
            },
        )
        # A sample per round, a second base model, a broken seed and an empty problem folder.
        path = self.workflow(
            benchmark__batch_size=1,
            target2__model="claude-opus-5-5",
            target2__command=[sys.executable],
            search__seed_harness="nowhere",
        )
        answer = self.plan(path)
        self.assertEqual(answer["description"], "a fresh random sample of 1 each round")
        self.assertEqual([len(batch) for batch in answer["batches"]], [1, 1])
        self.assertEqual(
            [student["name"] for student in answer["students"]], ["fake", "claude-opus-5-5"]
        )
        self.assertIn("must be a folder containing harness.py", answer["seed"]["error"])
        self.assertEqual(answer["preflight"]["ok"], False)
        for name in ("a.md", "b.txt"):
            (self.root / "jobs" / name).unlink()
        answer = self.plan(self.root / "workflow.yaml")
        self.assertIn(
            "add one file per problem (.md, .txt, .tex or no extension", answer["problems_error"]
        )
        self.assertNotIn("problems", answer)
        answer = self.plan(self.workflow(benchmark__path=""))
        self.assertIn("Set benchmark.path", answer["problems_error"])
        self.assertEqual(answer["benchmark"], {"path": "", "kind": ""})
        rejected = self.plan(self.workflow(judge__effort="ultra"))
        self.assertEqual(rejected["ok"], False)
        self.assertIn("judge.effort must be one of", rejected["error"])

    @needs_runner
    @needs_sh
    def test_a_plan_starts_nothing_the_workflow_file_names(self):
        marker = self.root / "EXECUTED.txt"
        script = f'#!/bin/sh\necho "$0 $*" >> {shlex.quote(str(marker))}\nexit 0\n'
        cli = program(self.root / "tools" / "cli", script)
        path = self.workflow(
            proposer__command=["tools/cli"],
            target__command=[str(cli)],
            target2__model="claude-opus-5-5",
            target2__command=["tools/cli"],
            judge__command=["tools/cli", "--judge"],
        )
        answer = self.plan(path)
        self.assertFalse(marker.exists(), marker.read_text() if marker.exists() else "")
        self.assertTrue(answer["ok"])
        self.assertEqual(answer["preflight"], {"ok": True})
        self.assertEqual(answer["problems"]["count"], 2)
        # With the flag run.preflight runs as `run.py check` runs it, which starts nothing either.
        self.assertEqual(self.plan(path, "--preflight")["preflight"], {"ok": True})
        self.assertEqual(self.plan(path, first=["--preflight"])["preflight"], {"ok": True})
        self.assertFalse(marker.exists())

    @needs_sh
    def test_without_the_flag_a_check_that_would_start_a_program_is_not_made(self):
        marker = self.root / "EXECUTED.txt"
        cli = program(self.root / "cli", f"#!/bin/sh\necho ran >> {shlex.quote(str(marker))}\n")
        for how in ("run", "system"):
            with self.subTest(how=how):
                answer = bridge.check_preflight(Starts([str(cli)], how), {}, False)
                self.assertIsNone(answer["ok"])
                self.assertIn("would start", answer["skipped"])
                self.assertIn("Validate", answer["skipped"])
                self.assertEqual(answer["warnings"], ["Warning: a note on stderr"])
                self.assertFalse(marker.exists())
        # Asked for: the same check runs, and only now the program starts.
        self.assertEqual(
            bridge.check_preflight(Starts([str(cli)]), {}, True),
            {"ok": True, "warnings": ["Warning: a note on stderr"]},
        )
        self.assertEqual(marker.read_text(), "ran\n")
        self.assertEqual(
            bridge.check_preflight(Fails, {}, False),
            {"ok": False, "error": "Executable not found for judge: nowhere"},
        )
        # Outside the check this process starts programs as before.
        self.assertEqual(subprocess.run([str(cli)], check=False).returncode, 0)

    @needs_runner
    def test_the_answer_survives_a_stdout_that_is_not_utf8(self):
        """As on Windows, where a pipe gets the code page: IDs and paths outside it must arrive."""
        path = self.workflow()
        identifier = "\u00fcn\u00ef-\U0001f600"
        for name in ("a.md", "b.txt"):
            (self.root / "jobs" / name).unlink()
        write(self.root / "jobs" / f"{identifier}.md", "Prove that 1 + 1 = 2.\n")
        answer = self.plan(path, env={"PYTHONIOENCODING": "ascii"})
        self.assertEqual(answer["problems"]["ids"], [identifier])
        self.assertEqual(answer["problems"]["files"], {identifier: f"{identifier}.md"})

    @needs_runner
    def test_the_checks_are_run_pys_own(self):
        """Every check fails with the words run.preflight uses for the same file."""
        cases = {
            "benchmark path": {"benchmark__path": ""},
            "proposer command": {"proposer__command": ["no-such-cli-anywhere", "x"]},
            "judge command": {"judge__command": [str(self.root / "nowhere" / "codex")]},
            "second base model": {
                "target2__model": "claude-opus-5-5",
                "target2__command": ["no-such-claude"],
            },
            "seed": {"search__seed_harness": "jobs"},
            "papers folder": {"proposer__papers_dir": "papers.txt"},
            "sandbox": {"search__sandbox": True},
        }
        write(self.root / "papers.txt", "A file where the library folder should be.\n")
        for label, changes in cases.items():
            with self.subTest(case=label):
                path = self.workflow(**changes)
                config = run.load_config(path)
                printed = io.StringIO()
                try:
                    with contextlib.redirect_stderr(printed):
                        run.preflight(config)
                    expected = {"ok": True}
                except Exception as error:  # noqa: BLE001 -- whatever run.py says.
                    expected = {"ok": False, "error": str(error)}
                if printed.getvalue().strip():  # Its warnings, e.g. for folders under /tmp.
                    expected["warnings"] = printed.getvalue().strip().splitlines()
                if label != "sandbox":  # Only there does the answer depend on this computer.
                    self.assertIs(expected["ok"], False)
                self.assertEqual(bridge.check_preflight(run, config, False), expected)
                self.assertEqual(self.plan(path)["preflight"], expected)

    @needs_runner
    @needs_runner
    def test_a_changed_command_shows_the_argument_that_changed(self):
        long = "/very/long/path/" * 12
        before = {"command": ["python3.11", "-B", long + "a.py"], "model": "m", "settings": 5}
        after = {"command": ["python3.11", "-B", long + "b.py"], "model": "m", "settings": 5}
        (line,) = bridge.setting_lines(run, before, after, "proposer")
        self.assertTrue(line.startswith("proposer.command[2]: ..."), line)
        self.assertIn("/very/long/path/a.py -> ...", line)
        self.assertTrue(line.endswith("/very/long/path/b.py"), line)
        lines = bridge.setting_lines(run, ["a", "b"], ["a", "b", "c"], "proposer.command")
        self.assertEqual(lines, ["proposer.command[2]: (not set) -> c"])
        lines = bridge.setting_lines(run, list("abcdefgh"), ["x"] + list("abcdefgh"), "c")
        self.assertEqual(len(lines), 6)
        self.assertEqual(lines[-1], "c: 4 more arguments differ")
        self.assertEqual(
            bridge.setting_lines(run, 5, {"a": 1}, "proposer"), ['proposer: 5 -> {"a": 1}']
        )

    def test_the_resume_check_says_where_a_run_pauses(self):
        """What the Continue dialog shows: the pause the run is in (paused.json) and a pause asked
        for earlier that a Continue without --stop-after still honours (run.json stop_after)."""
        path = self.workflow()
        config = run.load_config(path)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(run.search(config, stop_after=1))
        check = self.plan(path)["resume"]
        record = json.loads((self.root / "run" / "paused.json").read_text(encoding="utf-8"))
        self.assertEqual(
            (check["can_resume"], check["paused"], check["stop_after"]), (True, record, None)
        )
        self.assertEqual(
            (record["after_round"], record["next_round"], record["iterations"]), (1, 2, 2)
        )
        self.assertFalse(check["run_dir_empty"])
        # A pause that is asked for and not reached yet (as after a failed round that is resumed).
        saved = self.root / "run" / "run.json"
        state = json.loads(saved.read_text(encoding="utf-8"))
        saved.write_text(json.dumps(dict(state, stop_after=1)), encoding="utf-8")
        self.assertEqual(self.plan(path)["resume"]["stop_after"], 1)
        saved.write_text(json.dumps(dict(state, stop_after=True)), encoding="utf-8")
        self.assertIsNone(self.plan(path)["resume"]["stop_after"])
        # Continue to the end: the pause is gone and the run is complete.
        saved.write_text(json.dumps(state), encoding="utf-8")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNotNone(run.search(run.load_config(path), resume=True))
        check = self.plan(path)["resume"]
        self.assertEqual(
            (check["can_resume"], check["paused"], check["stop_after"]), (True, None, None)
        )

    @needs_runner
    def test_added_problems_are_listed_and_new_problems_says_when_they_may_join(self):
        """What Continue's confirmation is built on: run.resume_check's added_problems, and
        new_problems when --accept-new-problems (with --accept-runner-changes, if the runner code
        differs too) lets the resume go on."""
        path = self.workflow()
        config = run.load_config(path)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertIsNone(run.search(config, stop_after=1))

        def check():
            found = self.plan(path)["resume"]
            return found, (found["added_problems"], found["new_problems"])

        found, listed = check()
        self.assertEqual((found["can_resume"], listed), (True, ([], False)))

        def resume(**options):
            """What run.py says when it refuses, or '' when it goes on (and pauses again)."""
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                    io.StringIO()
                ):
                    run.search(run.load_config(path), resume=True, **options)
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                return str(error)
            return ""

        jobs = self.root / "jobs"
        write(jobs / "c.md", "Prove that 3 + 3 = 6.\n")
        write(jobs / "d", "Prove that 4 + 4 = 8.\n")  # A problem file without an extension.
        found, listed = check()
        self.assertEqual((found["can_resume"], found["parts"]), (False, ["benchmark"]))
        self.assertEqual((listed, found["runner_only"]), ((["c", "d"], True), False))
        self.assertEqual(
            found["differences"], ["problem set: c.md was added", "problem set: d was added"]
        )
        refusal = resume()
        self.assertIn("add --accept-new-problems", refusal)
        self.assertIn("(c, d)", refusal)

        # An edited or a removed problem is no addition, and no problem is then listed as added.
        original = (jobs / "a.md").read_text(encoding="utf-8")
        (jobs / "a.md").write_text(original + "More.\n", encoding="utf-8")
        found, listed = check()
        self.assertEqual((found["parts"], listed), (["benchmark"], ([], False)))
        self.assertIn("Resume requires unchanged", resume(accept_new_problems=True))
        (jobs / "a.md").write_text(original, encoding="utf-8")
        (jobs / "b.txt").rename(self.root / "b.moved")
        self.assertEqual(check()[1], ([], False))
        (self.root / "b.moved").rename(jobs / "b.txt")

        # Anything else that differs keeps them from joining: still listed, never accepted.
        text = path.read_text(encoding="utf-8")
        self.assertIn("cost_margin: 0.1\n", text)
        edited = text.replace("cost_margin: 0.1\n", "cost_margin: 0.2\n")
        path.write_text(edited, encoding="utf-8")
        try:
            found, listed = check()
            self.assertEqual(set(found["parts"]), {"config", "benchmark"})
            self.assertEqual(listed, (["c", "d"], False))
            self.assertIn("Resume requires unchanged", resume(accept_new_problems=True))
        finally:
            path.write_text(text, encoding="utf-8")

        # A file of the run that is amiss (a stray file in a frozen bundle, which run.py refuses).
        memory = Path(config["storage"]["memory_dir"])
        stray = memory / "harness1" / "src" / ".DS_Store"
        stray.write_bytes(b"Bud1")
        try:
            found, listed = check()
            self.assertEqual((listed, found["parts"]), ((["c", "d"], False), ["benchmark"]))
            self.assertFalse(found["can_resume"])
            self.assertIn(".DS_Store was added", " ".join(found["differences"]))
        finally:
            stray.unlink()

        # The runner code differs too (here: the hash run.json recorded): one confirmation, and
        # both flags.
        saved_path = Path(config["search"]["run_dir"]) / "run.json"
        saved = saved_path.read_text(encoding="utf-8")
        record = json.loads(saved)
        record["identity"]["source_sha256"]["run.py"] = "0" * 64
        saved_path.write_text(json.dumps(record), encoding="utf-8")
        try:
            found, listed = check()
            self.assertEqual(set(found["parts"]), {"benchmark", "source"})
            self.assertEqual(listed, (["c", "d"], True))
            self.assertEqual((found["runner_only"], found["can_resume"]), (False, False))
            self.assertIn("add --accept-runner-changes and --accept-new-problems", resume())
        finally:
            saved_path.write_text(saved, encoding="utf-8")

        # With the flag, run.py goes on: round 1 evaluates them and the run pauses again.
        self.assertEqual(resume(accept_new_problems=True, stop_after=1), "")
        found, listed = check()
        self.assertEqual((found["can_resume"], listed), (True, ([], False)))

    @needs_runner
    def test_the_resume_check_repeats_what_run_py_checks(self):
        """Each change to an unfinished run: the plan says what run.py then says, and names the part."""
        path = self.workflow()
        stop = program(self.root / "tools" / "fail-proposer", "")

        def resume():
            """Returns what run.py says when it refuses, or '' when it goes on to finish the run."""
            try:
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                    io.StringIO()
                ):
                    run.search(run.load_config(path), resume=True)
            except (OSError, ValueError, KeyError, RuntimeError) as error:
                return str(error)
            return ""

        config = run.load_config(path)
        with contextlib.redirect_stdout(io.StringIO()), self.assertRaises(RuntimeError) as failed:
            run.search(config)  # Round 1 runs the seed; the round-2 proposal fails.
        self.assertIn("Proposal failed", str(failed.exception))
        memory, run_dir = Path(config["storage"]["memory_dir"]), Path(config["search"]["run_dir"])
        self.assertTrue((memory / "harness1" / "seed.json").is_file())
        check = self.plan(path)["resume"]
        self.assertEqual(
            (check["can_resume"], check["differences"], check["parts"]), (True, [], [])
        )

        stray = memory / "harness1" / "src" / ".DS_Store"
        exported = run_dir / "best" / ".DS_Store"
        origin = memory / "harness2" / "origin.json"
        kept = origin.read_text(encoding="utf-8")
        away = memory.with_name("memory-away")
        cases = [
            (
                "a file appeared in a frozen bundle",
                lambda: stray.write_bytes(b"Bud1"),
                stray.unlink,
                "round 1 (harness1)",
                ".DS_Store was added",
            ),
            (
                "a file appeared in the exported best harness",
                lambda: exported.write_bytes(b"Bud1"),
                exported.unlink,
                "export of the best harness",
                ".DS_Store was added",
            ),
            (
                "a harness folder belongs to another run",
                lambda: origin.write_text(
                    '{"run_id": "another", "iteration": 2}', encoding="utf-8"
                ),
                lambda: origin.write_text(kept, encoding="utf-8"),
                "round 2 (harness2)",
                "",
            ),
            (
                "the memory folder was emptied",
                lambda: (memory.rename(away), memory.mkdir()),
                lambda: (memory.rmdir(), away.rename(memory)),
                "round 1 (harness1)",
                "origin.json",
            ),
        ]
        for label, change, undo, where, detail in cases:
            with self.subTest(case=label):
                change()
                try:
                    check = self.plan(path)["resume"]
                    refusal = resume()
                finally:
                    undo()
                self.assertNotEqual(refusal, "")
                self.assertFalse(check["can_resume"])
                self.assertEqual(check["parts"], [])  # The identity is the same: run files changed.
                first = check["differences"][0]
                self.assertTrue(first.startswith(where + ": "), first)
                # run.py's own words, in full or up to the place the plan adds after a colon.
                self.assertIn(refusal.split(": /")[0], first)
                self.assertIn(detail, first)

        # A change to what the identity covers: the plan names the part in run.py's own words
        # (run.resume_check), and run.py refuses before all else.
        text = path.read_text(encoding="utf-8")
        self.assertIn("cost_margin: 0.1\n", text)
        self.assertIn('model: "fake-proposer"\n', text)
        seed = self.root / "seed" / "harness.py"
        source = seed.read_text(encoding="utf-8")
        answer = self.root / "answers" / "a.md"
        problem = self.root / "jobs" / "a.md"
        statement = problem.read_text(encoding="utf-8")

        def edit(old, new):
            return lambda: path.write_text(text.replace(old, new), encoding="utf-8")

        def restore():
            path.write_text(text, encoding="utf-8")

        identity = [
            (
                lambda: problem.write_text(statement + "More.\n", encoding="utf-8"),
                lambda: problem.write_text(statement, encoding="utf-8"),
                ["benchmark"],
                ["problem set: a.md was changed"],
            ),
            (
                lambda: seed.write_text(source + "# changed\n", encoding="utf-8"),
                lambda: seed.write_text(source, encoding="utf-8"),
                ["seed"],
                ["seed harness: harness.py was changed"],
            ),
            (
                edit("cost_margin: 0.1\n", "cost_margin: 0.2\n"),
                restore,
                ["config"],
                ["settings: search.cost_margin: 0.1 -> 0.2"],
            ),
        ]
        for change, undo, parts, lines in identity:
            with self.subTest(parts=parts):
                change()
                try:
                    check = self.plan(path)["resume"]
                    refusal = resume()
                finally:
                    undo()
                self.assertEqual((check["can_resume"], check["parts"]), (False, parts))
                self.assertEqual((check["differences"], check["runner_only"]), (lines, False))
                self.assertIn("Resume requires unchanged", refusal)
                self.assertNotIn("--accept-runner-changes", refusal)

        # What may change between rounds: the plan lists it as allowed, and run.py goes on (to the
        # proposal of round 2, which the stand-in still refuses).
        between = [
            (
                lambda: answer.write_text("A reference proof.\n", encoding="utf-8"),
                answer.unlink,
                "answers: a.md was added",
            ),
            (edit("iterations: 2\n", "iterations: 3\n"), restore, "search.iterations: 2 -> 3"),
            (
                edit('model: "fake-proposer"\n', 'model: "fake-proposer-2"\n'),
                restore,
                "proposer.model: fake-proposer -> fake-proposer-2",
            ),
        ]
        for change, undo, line in between:
            with self.subTest(allowed=line):
                change()
                try:
                    check = self.plan(path)["resume"]
                    refusal = resume()
                finally:
                    undo()
                self.assertEqual((check["can_resume"], check["parts"]), (True, []))
                self.assertIn(line, check["soft_changes"])
                self.assertIn("Proposal failed", refusal)

        # Only the runner code differs (here: the hash run.json recorded): the plan says that
        # --accept-runner-changes would let the run go on, and run.py says the same.
        saved_path = run_dir / "run.json"
        saved = saved_path.read_text(encoding="utf-8")
        record = json.loads(saved)
        record["identity"]["source_sha256"]["run.py"] = "0" * 64
        saved_path.write_text(json.dumps(record), encoding="utf-8")
        try:
            check = self.plan(path)["resume"]
            refusal = resume()
            self.assertEqual(
                (check["can_resume"], check["parts"], check["runner_only"]),
                (False, ["source"], True),
            )
            self.assertEqual(check["differences"], ["runner code: run.py was changed"])
            self.assertIn("add --accept-runner-changes", refusal)
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                io.StringIO()
            ), self.assertRaises(RuntimeError) as accepted:
                run.search(run.load_config(path), resume=True, accept_runner_changes=True)
            self.assertIn("Proposal failed", str(accepted.exception))
            changes = json.loads(saved_path.read_text(encoding="utf-8"))["accepted_source_changes"]
            self.assertEqual(changes[0]["old"]["run.py"], "0" * 64)
            self.assertEqual(self.plan(path)["resume"]["can_resume"], True)
        finally:
            saved_path.write_text(saved, encoding="utf-8")

        # With everything undone both agree again, and the run finishes once the proposer works.
        check = self.plan(path)["resume"]
        self.assertEqual((check["can_resume"], check["differences"]), (True, []))
        stop.unlink()
        self.assertEqual(resume(), "")
        check = self.plan(path)["resume"]
        self.assertEqual((check["can_resume"], check["differences"]), (True, []))


if __name__ == "__main__":
    unittest.main()
