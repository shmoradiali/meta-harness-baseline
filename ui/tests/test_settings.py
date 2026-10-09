"""Offline tests for ui/settings.py: reading a workflow file through the runner's own modules, the
edit that keeps every byte it does not change, texts kept in prompt files, rendering, the list of
workflow files and the UI's preferences.

    python -m unittest discover -s ui/tests -p test_settings.py -v

Nothing here starts a run or calls a model. Files are written in temporary folders only.
"""

import json
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path

UI = Path(__file__).resolve().parents[1]
ROOT = UI.parent
sys.path.insert(0, str(ROOT / "runner"))
sys.path.append(str(UI))
sys.path.append(str(UI / "tests"))

import fakerun
import settings

SHIPPED = ROOT / "workflows" / "workflow.yaml"


class Temporary(unittest.TestCase):
    def setUp(self):
        holder = tempfile.TemporaryDirectory(prefix="mh-ui-settings-")
        self.addCleanup(holder.cleanup)
        self.root = Path(holder.name).resolve()

    def swap(self, owner, name, value):
        original = getattr(owner, name)
        setattr(owner, name, value)
        self.addCleanup(setattr, owner, name, original)

    def copy_of_shipped(self):
        """A workflow file of its own with its prompt files, next to a prompts/ folder, as the repository has."""
        config = fakerun.write(self.root, "tests", rounds=2, problems=1)
        return config


class ReadingTests(Temporary):
    def test_the_shipped_file_is_read_with_its_outline_and_no_warning(self):
        found = settings.read_config(SHIPPED)
        self.assertIsNone(found["error"])
        self.assertEqual(found["warnings"] if "warnings" in found else [], [])
        self.assertEqual(found["outline"]["warnings"], [])
        flows = found["outline"]["flows"]
        self.assertEqual(sorted(flows), ["research", "search"])
        self.assertEqual(flows["search"]["start"], "propose")
        self.assertEqual([node["id"] for node in flows["search"]["nodes"]], ["propose", "evaluate", "final_evaluate"])
        self.assertEqual(found["sha256"], settings.sha256(found["text"]))

    def test_a_flow_node_has_the_comment_of_its_own_and_none_borrowed_from_the_next_section(self):
        flows = settings.read_config(SHIPPED)["outline"]["flows"]
        nodes = {(flow, node["id"]): node for flow, entry in flows.items() for node in entry["nodes"]}
        # No node of the shipped file has a comment right above its key; a continuation of the comment of a value,
        # the lines inside a node and the header of the next section are nobody's comment of a node.
        self.assertEqual({place: node["comment"] for place, node in nodes.items()}, {
            ("search", "propose"): "", ("search", "evaluate"): "", ("search", "final_evaluate"): "", ("research", "research"): ""})
        # Written inside final_evaluate, above its steps: the comment of that field, up to the rule that ends it.
        steps = next(item for item in nodes[("search", "final_evaluate")]["fields"] if item["key"] == "steps")
        self.assertTrue(steps["comment"].startswith("PROVISIONAL, to be designed later"), steps["comment"])
        self.assertNotIn("RESEARCH", steps["comment"])
        self.assertNotRegex(steps["comment"], r"-{5,}")

    def test_the_comment_right_above_a_node_is_its_comment(self):
        text = (
            "flows:\n  f:\n    nodes:\n"
            "      # Above the first node.\n      a:\n        title: A\n        steps: [x]  # not a comment of a\n"
            "                    #   of the node\n        next: b\n\n"
            "      b:\n        # Inside b, above its title.\n        title: B\n        next: end\n\n"
            "# The next section.\nsteps: {}\n"
        )
        path = self.root / "w.yaml"
        path.write_text(text, encoding="utf-8")
        nodes = {node["id"]: node for node in settings.read_config(path)["outline"]["flows"]["f"]["nodes"]}
        self.assertEqual({name: node["comment"] for name, node in nodes.items()}, {"a": "Above the first node.", "b": ""})
        # A comment inside a node is the comment of the field below it.
        self.assertEqual([item["comment"] for item in nodes["b"]["fields"] if item["key"] == "title"], ["Inside b, above its title."])

    def test_the_folders_are_the_files_own_resolved_against_its_folder(self):
        folders = settings.folders_of(settings.read_config(SHIPPED)["workflow"])
        self.assertEqual(Path(folders["run"]), ROOT / "runs" / "search")
        self.assertEqual(Path(folders["problems"]), ROOT / "jobs")
        records = settings.records_of(settings.read_config(SHIPPED)["workflow"], "search")
        self.assertEqual(Path(records), ROOT / "runs" / "search")
        self.assertEqual(settings.records_of(settings.read_config(SHIPPED)["workflow"], "nothing"), "")

    def test_a_file_that_is_not_yaml_gives_its_line_and_column(self):
        bad = self.root / "bad.yaml"
        bad.write_text("version: 2\nfolders: [unclosed\n", encoding="utf-8")
        found = settings.read_config(bad)
        self.assertIsNone(found["workflow"])
        self.assertTrue(found["error"]["message"])
        self.assertIsInstance(found["error"]["line"], int)
        self.assertEqual(found["outline"]["flows"], {})

    def test_a_file_that_is_not_utf8_is_described_and_still_returned(self):
        bad = self.root / "latin.yaml"
        bad.write_bytes(b"version: 2\n# caf\xe9\n")
        found = settings.read_config(bad)
        self.assertIn("not UTF-8", found["error"]["message"])
        self.assertIn("version: 2", found["text"])

    def test_a_missing_file_is_an_error_not_an_exception(self):
        found = settings.read_config(self.root / "nothing.yaml")
        self.assertIn("could not be opened", found["error"]["message"])

    def test_the_pause_grace_is_the_files_own(self):
        self.assertEqual(settings.pause_grace(settings.read_config(SHIPPED)["workflow"]), 90.0)
        config = self.copy_of_shipped()
        text = config.read_text(encoding="utf-8")
        edited = settings.runner_module("yamledit").splice(text, {"runner.retries.pause_grace_seconds": 200})
        config.write_text(edited, encoding="utf-8")
        self.assertEqual(settings.pause_grace(settings.read_config(config)["workflow"]), 200.0)

    def test_the_model_dropdown_offers_this_machines_codex_models_and_the_claude_ones(self):
        home = self.root / "codex"
        home.mkdir()
        (home / "models_cache.json").write_text(
            json.dumps({"models": [{"slug": "gpt-x", "visibility": "list"}, {"slug": "hidden", "visibility": "hide"}]}),
            encoding="utf-8",
        )
        old = os.environ.get("CODEX_HOME")
        os.environ["CODEX_HOME"] = str(home)
        self.addCleanup(lambda: os.environ.pop("CODEX_HOME") if old is None else os.environ.update(CODEX_HOME=old))
        suggestions = settings.model_suggestions()
        self.assertEqual(suggestions["codex"], ["gpt-x"])
        self.assertIn("claude-opus-5-5", suggestions["claude"])
        os.environ["CODEX_HOME"] = str(self.root / "no-codex")
        self.assertEqual(settings.model_suggestions()["codex"], settings.CODEX_MODELS)

    def test_every_program_offers_low_to_max_and_each_codex_model_the_ones_this_machine_lists_for_it(self):
        """Codex also takes ultra, which run.py accepts in a workflow file with a warning; the pages never offer it."""
        self.assertEqual(settings.EFFORTS_BY_BACKEND["claude"], ["low", "medium", "high", "xhigh", "max"])
        self.assertEqual(settings.EFFORTS_BY_BACKEND["codex"], ["low", "medium", "high", "xhigh", "max"])
        self.assertEqual(settings.EFFORTS, ["low", "medium", "high", "xhigh", "max"])
        home = self.root / "codex"
        home.mkdir()

        def levels(*names):
            return [{"effort": name, "description": "..."} for name in names]

        models = [
            {"slug": "gpt-x", "visibility": "list",
             "supported_reasoning_levels": levels("low", "medium", "high", "xhigh", "max", "ultra")},
            # Hidden models count too (a file may name one); a level the pages do not offer (ultra, or one run.py does
            # not know) is left out.
            {"slug": "gpt-y", "visibility": "hide", "supported_reasoning_levels": levels("minimal", "max", "low")},
            {"slug": "gpt-z", "visibility": "list"},
            {"slug": "gpt-w", "visibility": "list", "supported_reasoning_levels": [{"effort": ["odd"]}, "low"]},
            "not a model",
        ]
        (home / "models_cache.json").write_text(json.dumps({"models": models}), encoding="utf-8")
        old = os.environ.get("CODEX_HOME")
        os.environ["CODEX_HOME"] = str(home)
        self.addCleanup(lambda: os.environ.pop("CODEX_HOME") if old is None else os.environ.update(CODEX_HOME=old))
        self.assertEqual(
            settings.model_efforts(),
            {"gpt-x": ["low", "medium", "high", "xhigh", "max"], "gpt-y": ["low", "max"]},
        )
        self.assertEqual(settings.model_suggestions()["codex"], ["gpt-x", "gpt-z", "gpt-w"])
        for broken in ("{", json.dumps({"models": {"gpt-x": {}}}), json.dumps(["gpt-x"])):
            with self.subTest(cache=broken):
                (home / "models_cache.json").write_text(broken, encoding="utf-8")
                self.assertEqual(settings.model_efforts(), {})
                self.assertEqual(settings.model_suggestions()["codex"], settings.CODEX_MODELS)
        os.environ["CODEX_HOME"] = str(self.root / "no-codex")
        self.assertEqual(settings.model_efforts(), {})


class EditingTests(Temporary):
    def test_a_change_replaces_exactly_its_value_and_keeps_every_comment(self):
        text = SHIPPED.read_text(encoding="utf-8")
        found = settings.edit(SHIPPED, text, {"flows.search.variables.rounds": 7, "limits.problem_timeout_seconds": 600}, {})
        self.assertEqual(found["files"], [])
        old, new = text.splitlines(), found["text"].splitlines()
        self.assertEqual(len(old), len(new))
        changed = [(a, b) for a, b in zip(old, new) if a != b]
        self.assertEqual(len(changed), 2)
        self.assertIn("rounds: 7", changed[0][1] + changed[1][1])
        self.assertEqual(sum(1 for line in new if line.lstrip().startswith("#")), sum(1 for line in old if line.lstrip().startswith("#")))
        self.assertIn("--- a/workflows/workflow.yaml", found["diff"])
        self.assertEqual(found["outline"]["warnings"], [])

    def test_an_unchanged_value_changes_no_byte(self):
        text = SHIPPED.read_text(encoding="utf-8")
        found = settings.edit(SHIPPED, text, {"flows.search.variables.rounds": 4, "models.judge.effort": "max"}, {})
        self.assertEqual(found["text"], text)
        self.assertEqual(found["diff"], "")

    def test_the_sub_agents_switch_and_the_research_dialog_s_saves(self):
        # The Settings switch (models.<codex model>.sub_agents, not in the shipped file) adds the key to its entry; the
        # outline then has it as a switch, and runner.codex_sub_agents is a mapping as runner.codex_settings is.
        text = SHIPPED.read_text(encoding="utf-8")
        before = settings.read_config(SHIPPED)["outline"]
        self.assertNotIn("sub_agents", before["models"]["base_model"])
        runner = {item["path"]: item for item in before["sections"]["runner"]["fields"]}
        self.assertEqual(runner["runner.codex_sub_agents"]["kind"], "mapping")
        self.assertEqual(runner["runner.codex_settings"]["kind"], "mapping")
        self.assertIs(runner["runner.codex_sub_agents"]["value"]["agents.enabled"], True)
        found = settings.edit(SHIPPED, text, {"models.base_model.sub_agents": True}, {})
        changed = [line for line in found["text"].splitlines() if line not in text.splitlines()]
        self.assertEqual([line.strip() for line in changed], ["sub_agents: true"])
        model = found["outline"]["models"]["base_model"]
        self.assertIs(model["sub_agents"], True)
        self.assertEqual([item["kind"] for item in model["fields"] if item["key"] == "sub_agents"], ["bool"])
        self.assertEqual(found["outline"]["warnings"], [])
        # The research dialog with Codex: the researcher's program, model and sub-agents, and the step's ultracode as false.
        codex = {"models.researcher.backend": "codex", "models.researcher.command": ["codex"],
                 "models.researcher.model": "gpt-6.1-sol", "models.researcher.effort": "max",
                 "models.researcher.sub_agents": True, "steps.find_papers.ultracode": False}  # fmt: skip
        found = settings.edit(SHIPPED, text, codex, {})
        outline = found["outline"]
        self.assertIs(outline["models"]["researcher"]["sub_agents"], True)
        step = next(step for step in outline["steps"] if step["id"] == "find_papers")
        self.assertEqual([item["value"] for item in step["fields"] if item["key"] == "ultracode"], [False])
        words = " ".join(warning["text"] for warning in outline["warnings"])
        self.assertNotIn("ultracode", words)
        self.assertNotIn("sub_agents", words)
        # A Claude Code model with sub_agents: run.py check warns (it is ignored), and nothing stops.
        found = settings.edit(SHIPPED, text, {"models.researcher.sub_agents": True}, {})
        self.assertIn("models.researcher.sub_agents applies only to Codex",
                      " ".join(warning["text"] for warning in found["outline"]["warnings"]))

    def test_a_text_kept_in_a_prompt_file_is_edited_in_that_file_exactly_as_typed(self):
        config = self.copy_of_shipped()
        text = config.read_text(encoding="utf-8")
        typed = "Line one\r\nLine two with pi π and {task}\n\nlast line without a break"
        found = settings.edit(config, text, {"texts.research_prompt": typed}, {})
        self.assertEqual(found["text"], text, "a text kept in a file does not touch the YAML")
        self.assertEqual([file["name"] for file in found["files"]], ["research_prompt"])
        self.assertEqual(found["files"][0]["new"], typed)
        self.assertIn("prompts/research.md", found["diff"])
        self.assertEqual(Path(found["files"][0]["path"]), self.root / "prompts" / "research.md")
        settings.write_file(found["files"][0]["path"], found["files"][0]["new"])
        self.assertEqual((self.root / "prompts" / "research.md").read_bytes(), typed.encode("utf-8"))

    def test_a_short_text_written_in_the_yaml_is_spliced_there(self):
        text = SHIPPED.read_text(encoding="utf-8")
        found = settings.edit(SHIPPED, text, {"texts.research_continue": "Carry on from {papers_dir}.\n"}, {})
        self.assertEqual(found["files"], [])
        self.assertIn("Carry on from {papers_dir}.", found["text"])
        self.assertEqual(settings.read_config(SHIPPED)["workflow"].texts["research_continue"][:5], "Your ")

    def test_a_block_is_replaced_with_its_comments_and_the_rest_stays(self):
        text = SHIPPED.read_text(encoding="utf-8")
        block = settings.runner_module("yamledit").block_text(text, "flows.search")
        self.assertIn("records: folders.run", block)
        self.assertIn("# PROVISIONAL, to be designed later", block, "the comments inside the block come with it")
        edited = block.replace("label: next round", "label: another round")
        found = settings.edit(SHIPPED, text, {}, {"flows.search": edited})
        self.assertEqual(len(found["text"].splitlines()), len(text.splitlines()))
        self.assertIn("another round", found["text"])
        self.assertEqual(found["outline"]["flows"]["search"]["nodes"][1]["next"][0]["label"], "another round")

    def test_an_edit_that_cannot_be_made_exactly_says_why(self):
        text = SHIPPED.read_text(encoding="utf-8")
        with self.assertRaises(settings.EditError):
            settings.edit(SHIPPED, text, {"flows.search.variables.rounds.nope.deeper": 1}, {})
        with self.assertRaises(settings.EditError):
            settings.edit(SHIPPED, text, {"texts.research_prompt": 5}, {})
        with self.assertRaises(settings.EditError):
            settings.edit(SHIPPED, text, {}, {"flows.search": "start: [unclosed"})

    def test_every_text_of_the_shipped_file_survives_an_edit_with_itself(self):
        text = SHIPPED.read_text(encoding="utf-8")
        workflow = settings.read_config(SHIPPED)["workflow"]
        same = {f"texts.{name}": value for name, value in workflow.texts.items()}
        found = settings.edit(SHIPPED, text, same, {})
        self.assertEqual(found["text"], text)
        self.assertEqual(found["files"], [])

    def test_a_file_is_written_byte_for_byte_through_a_rename(self):
        target = self.root / "prompt.md"
        target.write_bytes(b"old")
        os.chmod(target, 0o640)
        settings.write_file(target, "a\r\nb\nπ")
        self.assertEqual(target.read_bytes(), b"a\r\nb\n\xcf\x80")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o640)
        self.assertEqual([p.name for p in self.root.iterdir()], ["prompt.md"], "no temporary file is left")

    def test_prompt_files_are_written_only_inside_the_repository_or_next_to_the_workflow(self):
        self.assertEqual(settings.file_writable(ROOT / "prompts" / "judge.md", []), "")
        outside = self.root / "elsewhere" / "x.md"
        self.assertIn("elsewhere", settings.file_writable(outside, []))
        self.assertEqual(settings.file_writable(outside, [self.root]), "")

    def test_a_name_for_save_as_is_plain(self):
        self.assertEqual(settings.safe_name("workflow.mine.yaml"), "workflow.mine.yaml")
        for bad in ("", "../x.yaml", "a/b.yaml", ".hidden.yaml", "x.txt", "x y.yaml"):
            self.assertEqual(settings.safe_name(bad), "", bad)


class RenderingTests(Temporary):
    def test_the_research_prompt_is_filled_by_the_runner_with_the_step_s_own_values(self):
        workflow = settings.read_config(SHIPPED)["workflow"]
        shown = settings.render_text(workflow, "research_prompt", {"task": "find proofs", "keep_top": 7})
        self.assertIn("find proofs", shown)
        self.assertIn(str(ROOT / "papers"), shown, "{papers_dir} comes from the step's values")
        self.assertRegex(shown, r"20\d\d-\d\d-\d\d", "{date} comes from the step's values")
        self.assertNotIn("{task}", shown)
        self.assertNotIn("{keep_top}", shown)

    def test_a_draft_is_rendered_instead_of_the_saved_text(self):
        workflow = settings.read_config(SHIPPED)["workflow"]
        shown = settings.render_text(workflow, "research_prompt", {"task": "T"}, template="Draft for {task}")
        self.assertEqual(shown, "Draft for T")

    def test_an_unknown_text_is_a_key_error(self):
        workflow = settings.read_config(SHIPPED)["workflow"]
        with self.assertRaises(KeyError):
            settings.render_text(workflow, "no_such_text", {})

    def test_braces_in_data_are_not_placeholders(self):
        workflow = settings.read_config(SHIPPED)["workflow"]
        shown = settings.render_text(workflow, "research_prompt", {"task": "prove {x} = {y}", "keep_top": 3})
        self.assertIn("prove {x} = {y}", shown)


class ListingTests(Temporary):
    def test_the_shipped_files_are_templates_and_say_so(self):
        self.assertTrue(settings.is_template(SHIPPED))
        self.assertTrue(settings.is_template(ROOT / "workflows" / "WORKFLOW.YAML") or sys.platform == "linux")
        self.assertIn("shipped", settings.shipped_note(SHIPPED))
        self.assertEqual(settings.shipped_note(self.root / "mine.yaml"), "")
        self.assertEqual(settings.writable_config(SHIPPED), "", "a shipped file is confirmed, not refused")

    def test_the_selector_lists_workflows_demos_and_recent_files(self):
        self.swap(settings, "ROOT", self.root)
        self.swap(settings, "WORKFLOWS", self.root / "workflows")
        self.swap(settings, "DEMO_PARENT", self.root / "runs" / "ui-demo")
        (self.root / "workflows").mkdir()
        for name in ("workflow.yaml", "workflow.smoke.yaml", "workflow.local.yaml"):
            (self.root / "workflows" / name).write_text("version: 2\n", encoding="utf-8")
        demo = self.root / "runs" / "ui-demo" / "2026-10-07_10-00-00"
        demo.mkdir(parents=True)
        (demo / "workflow.yaml").write_text("version: 2\n", encoding="utf-8")
        elsewhere = self.root / "other" / "mine.yaml"
        elsewhere.parent.mkdir()
        elsewhere.write_text("version: 2\n", encoding="utf-8")
        listed = settings.list_configs([str(elsewhere), str(self.root / "gone.yaml")])
        self.assertEqual(
            [(item["label"], item["kind"], item["template"]) for item in listed],
            [
                ("workflows/workflow.local.yaml", "workflow", False),
                ("workflows/workflow.smoke.yaml", "workflow", True),
                ("workflows/workflow.yaml", "workflow", True),
                ("runs/ui-demo/2026-10-07_10-00-00/workflow.yaml", "demo", False),
                ("other/mine.yaml", "recent", False),
            ],
        )

    def test_writes_stay_in_known_folders(self):
        self.swap(settings, "ROOT", self.root)
        self.swap(settings, "WORKFLOWS", self.root / "workflows")
        self.swap(settings, "DEMO_PARENT", self.root / "runs" / "ui-demo")
        (self.root / "workflows").mkdir()
        self.assertEqual(settings.writable_config(self.root / "workflows" / "mine.yaml"), "")
        self.assertIn("only writes workflow files", settings.writable_config(self.root / "mine.yaml"))
        self.assertEqual(settings.writable_config(self.root / "mine.yaml", [str(self.root / "x.yaml")]), "")
        self.assertIn("must end in .yaml", settings.writable_config(self.root / "workflows" / "mine.txt"))
        self.assertIn("does not exist", settings.writable_config(self.root / "no" / "such" / "mine.yaml"))

    def test_the_runner_modules_load_by_path_and_compile_for_python_3_8(self):
        import ast

        for name in ("workflow", "yamledit", "limits"):
            source = (ROOT / "runner" / f"{name}.py").read_text(encoding="utf-8")
            ast.parse(source, feature_version=(3, 8))
            self.assertTrue(settings.runner_module(name))


class PreferencesTests(Temporary):
    def test_a_token_is_made_once_and_the_recent_files_are_remembered(self):
        first = settings.Preferences(self.root / "state")
        token = first.get("token")
        self.assertGreaterEqual(len(token), 32)
        again = settings.Preferences(self.root / "state")
        self.assertEqual(again.get("token"), token)
        for index in range(15):
            again.remember_config(f"/x/{index}.yaml")
        self.assertEqual(len(again.get("recent_configs")), 12)
        self.assertEqual(again.get("last_config"), "/x/14.yaml")
        self.assertEqual(settings.Preferences(self.root / "state").get("last_config"), "/x/14.yaml")
        self.assertEqual(stat.S_IMODE((self.root / "state" / "preferences.json").stat().st_mode), 0o600)

    def test_a_damaged_preferences_file_is_replaced_not_fatal(self):
        folder = self.root / "state"
        folder.mkdir()
        (folder / "preferences.json").write_text("{not json", encoding="utf-8")
        self.assertGreaterEqual(len(settings.Preferences(folder).get("token")), 32)


if __name__ == "__main__":
    unittest.main()
