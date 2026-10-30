"""Offline policy tests: no model requests, credentials, or live processes."""

import copy
import json
import tempfile
import unittest
from pathlib import Path

from cli_policy import FixedPolicy


class PolicyCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="mh-policy-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.work = self.root / "work"
        self.work.mkdir()
        self.policy = FixedPolicy({"model": "gpt-6.1-sol", "effort": "max", "sub_agents": False,
                                   "agent_threads": 1, "web_search": "disabled"}, 2)

    def argv(self, *arguments):
        return self.policy.validate_argv(list(arguments), self.work, self.work)

    def rpc(self, method, **params):
        return self.policy.validate_rpc({"jsonrpc": "2.0", "id": 1, "method": method, "params": params})


class FixedSettingsTests(PolicyCase):
    def test_public_parameters_do_not_conflate_cli_parallelism_and_agent_threads(self):
        self.assertEqual(self.policy.public_parameters(), {
            "model": "gpt-6.1-sol", "reasoning_effort": "max"})
        self.assertEqual(self.policy.max_parallel_calls, 2)
        # Without a model or an effort: the shipped base model's.
        self.assertEqual(FixedPolicy({}).public_parameters(), {"model": "gpt-6-astra", "reasoning_effort": "low"})
        self.assertEqual(self.policy.agent_settings(), {
            "agents.enabled": False, "features.multi_agent_v2.enabled": False,
            "features.multi_agent_v2.max_concurrent_threads_per_session": 1})

    def test_constructor_rejects_ambiguous_agent_counts(self):
        for bad in (0, -1, True, "2", None):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                FixedPolicy({"agent_threads": bad})

    def test_input_model_and_returned_parameters_are_defensive_copies(self):
        model = {"model": "fixed", "effort": "high", "agent_threads": 3,"sub_agents":True}
        policy = FixedPolicy(model)
        model["model"] = "changed"
        answer = policy.public_parameters()
        answer["model"] = "another"
        self.assertEqual(policy.public_parameters()["model"], "fixed")

    def test_agent_defaults_are_neither_frozen_nor_coupled(self):
        # The run's sub_agents/agent_threads are defaults: off with a larger default cap is fine.
        policy = FixedPolicy({'agent_threads': 2, 'sub_agents': False})
        self.assertEqual(policy.agent_settings()[
            "features.multi_agent_v2.max_concurrent_threads_per_session"], 2)
        self.assertNotIn("agent_threads", policy.public_parameters())
        self.assertNotIn("sub_agents", policy.public_parameters())

    def test_harness_may_choose_sub_agents_and_thread_counts(self):
        allowed = [
            "agents.enabled=true", "agents.max_threads=4", "features.multi_agent_v2.enabled=true",
            "features.multi_agent_v2.max_concurrent_threads_per_session=16",
            "agents={enabled=true,max_threads=2}",
            "features={multi_agent_v2={enabled=true,max_concurrent_threads_per_session=3}}",
            'features={"multi_agent_v2.enabled"=true}', "features.multi_agent_v2={enabled=false}",
            # Repeating the fixed sub-agent pins is allowed.
            "agents={enabled=false,default_subagent_reasoning_effort='max'}",
            'agents.default_subagent_model="gpt-6.1-sol"', "features.multi_agent=false",
            "features={multi_agent_v2={enabled=false,max_concurrent_threads_per_session=1}}",
            "features.multi_agent_v2.expose_spawn_agent_model_overrides=false",
        ]
        for setting in allowed:
            with self.subTest(setting=setting):
                self.argv("exec", "-c", setting, "-")
        self.argv("app-server", "--stdio", "-c", "agents.enabled=true",
                  "-c", "features.multi_agent_v2={enabled=true}",
                  "--config=features.multi_agent_v2.max_concurrent_threads_per_session=5")
        self.assertEqual(self.policy.agent_settings(), {
            "agents.enabled": True, "features.multi_agent_v2.enabled": True,
            "features.multi_agent_v2.max_concurrent_threads_per_session": 5})
        # A table given whole replaces the earlier keys under it, as Codex does.
        self.argv("app-server", "--stdio", "-c", "features.multi_agent_v2.enabled=true",
                  "-c", "features={goals=true}", "-c", "agents={max_threads=3}")
        self.assertEqual(self.policy.agent_settings(), {"agents.max_threads": 3})

    def test_sub_agents_keep_the_fixed_model_and_effort(self):
        forbidden = [
            "agents.default_subagent_reasoning_effort=low", 'agents={default_subagent_model="other"}',
            'agents={reviewer={model="other"}}', 'agents={reviewer={config_file="x.toml"}}',
            "features.multi_agent_v2.expose_spawn_agent_model_overrides=true",
            'features={"multi_agent_v2.expose_spawn_agent_model_overrides"=true}',
            "features={multi_agent=true}", "features.multi_agent_v2.multi_agent_mode_hint_text='x'",
            # Not a Codex 0.160.0 setting: an agent role to Codex, which then refuses to start.
            "agents.expose_spawn_agent_model_overrides=false",
            'agents.enabled="true"', "features.multi_agent_v2.enabled=1", "agents.max_threads=0",
            "agents.max_threads=17", "features.multi_agent_v2.max_concurrent_threads_per_session=0",
            "features.multi_agent_v2.max_concurrent_threads_per_session=true",
            'features.multi_agent_v2.max_concurrent_threads_per_session="2"',
        ]
        for setting in forbidden:
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                self.argv("exec", "-c", setting, "-")
        for flag in ("multi_agent", "multi_agent_v2"):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                self.argv("exec", "--enable", flag, "-")
        # A larger default of the run stays allowed.
        policy = FixedPolicy({"agent_threads": 20, "sub_agents": True})
        policy.validate_argv(["exec", "-c", "agents.max_threads=20", "-"], self.work, self.work)
        with self.assertRaises(ValueError):
            policy.validate_argv(["exec", "-c", "agents.max_threads=21", "-"], self.work, self.work)

    def test_cli_model_and_effort_must_match_in_all_spellings(self):
        for args in (["-m", "other"], ["--model=other"], ["-mother"],
                     ["-c", 'model="other"'], ["--config=model_reasoning_effort=low"],
                     ["-cmodel_reasoning_effort=high"]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.argv("exec", *args, "-")
        self.argv("exec", "--model", "gpt-6.1-sol", "-c", "model_reasoning_effort=max", "-")

    def test_every_duplicate_is_checked_even_if_last_value_would_be_fixed(self):
        with self.assertRaises(ValueError):
            self.argv("exec", "-cmodel_reasoning_effort=low", "-cmodel_reasoning_effort=max", "-")

    def test_providers_and_service_tiers_cannot_be_rerouted(self):
        for setting in ('model_provider="other"', 'model_providers={openai={base_url="http://evil"}}',
                        'openai_base_url="http://evil"', 'service_tier="priority"',
                        'forced_login_method="api"', 'shell_environment_policy={set={OPENAI_API_KEY="x"}}'):
            with self.subTest(setting=setting), self.assertRaises(ValueError):
                self.argv("exec", "-c", setting, "-")
        self.argv("exec", "-c", 'model_provider="openai"', "-c", 'service_tier="default"', "-")
        policy = FixedPolicy({"fast": True})
        policy.validate_argv(["exec", "-cservice_tier=priority", "-"], self.work, self.work)

    def test_untrusted_tables_and_malformed_toml_fail_closed(self):
        for text in ("features={}", "agents=[]", "model={name='gpt-6.1-sol'}", "agents=true",
                     '"model"="other"', "model_reasoning_effort=max\nmodel='other'",
                     'model_reasoning_effort="max"\nmodel="other"'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.argv("exec", "-c", text, "-")

    def test_harness_prompt_context_and_budget_settings_remain_available(self):
        settings = [
            'developer_instructions="Be concise"', 'base_instructions="Solve rigorously"',
            'compact_prompt="Keep lemmas"', 'model_auto_compact_token_limit=80000',
            'model_context_window=180000', 'tool_output_token_limit=14000', 'model_verbosity="low"',
            'model_reasoning_summary="none"', 'show_raw_agent_reasoning=true',
            'project_doc_fallback_filenames=["POLICY.md"]', 'tools={update_plan={enabled=true}}',
        ]
        settings += ['web_search="live"', 'features.shell_tool=false', 'features.hooks=false',
                     'skills.include_instructions=false', 'notify=[]']
        args = ["exec", "--enable", "goals"]
        for text in settings:
            args += ["-c", text]
        args.append("-")
        self.assertEqual(self.argv(*args), args)

    def test_features_that_expand_tool_or_network_access_are_protected(self):
        for flag in ("apps", "plugins", "hooks", "remote_plugin", "multi_agent", "network_proxy",
                     "browser_use", "in_app_browser", "computer_use", "memories"):
            with self.subTest(flag=flag), self.assertRaises(ValueError):
                self.argv("exec", "--enable", flag, "-")
        with self.assertRaises(ValueError):
            self.argv("exec", "-c", 'web_search="unrestricted"', "-")

    def test_codexs_texts_its_extra_tools_and_a_login_shell_are_the_harnesss_choice(self):
        # Codex's permissions, collaboration-mode and environment texts, its request_user_input
        # tool, a login shell, and the features a benchmark's Codex command disables (with the
        # sleep tool): true or false, in every spelling, on the argv and in a thread's config.
        keys = ("include_permissions_instructions", "include_collaboration_mode_instructions",
                "include_environment_context", "tools.experimental_request_user_input.enabled",
                "allow_login_shell")
        features = ("auth_elicitation", "in_app_updates", "mentions_v2", "personality",
                    "plugin_sharing", "recommended_plugins", "shell_snapshot", "skill_search",
                    "tool_call_mcp_elicitation", "workspace_dependencies", "browser_use_external",
                    "browser_use_full_cdp_access", "standalone_web_search", "sleep_tool")
        for key in (*keys, *(f"features.{name}" for name in features)):
            for value in (True, False):
                with self.subTest(key=key, value=value):
                    self.argv("exec", "-c", f"{key}={json.dumps(value)}", "-")
                    self.rpc("thread/start", config={key: value})
        for name in features:
            with self.subTest(name=name):
                self.argv("exec", "--enable", name, "-")
                self.argv("exec", "--disable", name, "-")
        self.argv("exec", "-c", "features={shell_snapshot=true,sleep_tool=true}",
                  "-c", "tools={experimental_request_user_input={enabled=true}}", "-")
        for text in ('include_environment_context="no"', "allow_login_shell=0",
                     "tools.experimental_request_user_input.enabled=1",
                     'features.sleep_tool={mode="always_on"}'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                self.argv("exec", "-c", text, "-")


class SettingsFixedByTheRunTests(PolicyCase):
    """models.<name>.fixed_settings: settings a harness could otherwise give, fixed by the run (the
    matharena workflow: no hosted web search and no shell, as in MathArena's protocol)."""

    def setUp(self):
        super().setUp()
        self.policy = FixedPolicy({"model": "gpt-6.1-sol", "effort": "max", "web_search": "disabled",
                                   "fixed_settings": {"web_search": "disabled",
                                                      "features.shell_tool": False}})

    def test_the_fixed_value_is_accepted_and_every_other_is_refused(self):
        self.argv("app-server", "--stdio", "-c", 'web_search="disabled"', "-c", "features.shell_tool=false")
        for args in (["-c", 'web_search="live"'], ["-c", 'web_search="cached"'],
                     ["-c", "features.shell_tool=true"], ["--enable", "shell_tool"],
                     ["-c", "features={shell_tool=true}"], ['-cweb_search="live"']):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.argv("exec", *args, "-")
        for config in ({"web_search": "live"}, {"features": {"shell_tool": True}},
                       {"features.shell_tool": True}):
            for method in ("thread/start", "thread/fork"):
                with self.subTest(config=config, method=method), self.assertRaises(ValueError):
                    self.rpc(method, threadId="t1", config=config)
        # The harness's other choices stay its own.
        self.argv("exec", "-c", 'model_verbosity="low"', "-c", "features={goals=true,shell_tool=false}", "-")
        self.rpc("thread/start", config={"model_verbosity": "low", "features": {"goals": False}})

    def test_only_a_value_a_harness_could_give_can_be_fixed(self):
        for given in ({"web_search": "everywhere"}, {"features.apps": True}, {"model": "other"},
                      {"features.network_proxy": False}, {"model_instructions_file": "rules.md"},
                      {"notify": []}, {"features": {}}, "web_search=disabled"):
            with self.subTest(given=given), self.assertRaises(ValueError):
                FixedPolicy({"model": "m", "effort": "max", "fixed_settings": given})
        nested = FixedPolicy({"model": "m", "effort": "max",
                              "fixed_settings": {"features": {"shell_tool": False}}})
        self.assertEqual(nested.fixed_settings, {"features.shell_tool": False})

    def test_without_fixed_settings_the_harness_chooses_as_before(self):
        # The cost-opt runs: the model's web_search is only a default, and the shell is the harness's.
        self.assertEqual(FixedPolicy({}).fixed_settings, {})
        policy = FixedPolicy({"model": "m", "effort": "max", "web_search": "disabled"})
        policy.validate_argv(["exec", "-c", 'web_search="live"', "-c", "features.shell_tool=true", "-"],
                             self.work, self.work)


class ArgvTests(PolicyCase):
    def test_exec_resume_fork_and_stdio_server_are_accepted(self):
        for args in (["exec", "--json", "-"], ["exec", "resume", "uuid-1", "Continue"],
                     ["exec", "fork", "uuid-1", "Branch"], ["app-server", "--stdio"],
                     ["app-server", "--listen=stdio://"], ["-cmodel_reasoning_effort=max", "exec", "-"]):
            with self.subTest(args=args):
                self.assertEqual(self.argv(*args), args)

    def test_prompts_are_data_including_strings_that_resemble_flags(self):
        self.argv("exec", "--", "--model=other")
        self.argv("exec", "Solve model_reasoning_effort=low as a literal equation")

    def test_auth_profile_alternate_commands_and_danger_flags_are_rejected(self):
        for args in (["login"], ["config", "set", "model", "other"], ["app-server", "proxy"],
                     ["app-server", "--listen", "ws://127.0.0.1:8080"],
                     ["app-server", "--code-mode-host", "http://remote"],
                     ["exec", "--ephemeral", "-"], ["exec", "-p", "custom", "-"],
                     ["app-server", "--ignore-user-config"], ["exec", "--ignore-user-config=1", "-"],
                     ["exec", "--profile=custom", "-"], ["exec", "--oss", "-"],
                     ["exec", "--dangerously-bypass-hook-trust", "-"],
                     ["exec", "--dangerously-bypass-approvals-and-sandbox", "-"],
                     ["exec", "--sandbox=workspace-write", "-"],
                     ["exec", "--add-dir", "/", "-"], ["exec", "--worktree", "-"],
                     ["exec", "--unknown", "-"], ["exec", "--config"],
                     ["exec", "--json=false", "-"], ["exec", "resume", "../outside", "-"]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.argv(*args)

    def test_cwd_and_io_paths_are_confined_to_work_including_symlinks(self):
        inner = self.work / "inner"
        inner.mkdir()
        (self.work / "escape").symlink_to(self.root, target_is_directory=True)
        self.argv("exec", "-C", "inner", "-o", "result.md", "--output-schema", "schema.json", "-")
        for args in (["exec", "-C", "..", "-"], ["exec", "-o", "../result.md", "-"],
                     ["exec", "-i", "escape/secret", "-"],
                     ["exec", "-c", 'model_instructions_file="escape/secret"', "-"]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.argv(*args)
        with self.assertRaises(ValueError):
            self.policy.validate_argv(["exec", "-"], self.root, self.work)

    def test_a_minimal_context_command_is_accepted(self):
        # A benchmark's minimal-context Codex command: --ignore-user-config (exec only: the
        # launcher then gives the private home's settings as -c flags, cli_episode.home_flags),
        # --ignore-rules and --strict-config, its six switches off and code mode's host on.
        args = ["exec", "--json", "--ignore-user-config", "--ignore-rules", "--strict-config"]
        for key in ("include_apps_instructions", "skills.bundled.enabled", "memories.use_memories",
                    "memories.generate_memories", "orchestrator.skills.enabled",
                    "orchestrator.mcp.enabled", "skills.include_instructions"):
            args += ["-c", f"{key}=false"]
        args += ["--enable", "code_mode_host", "--enable", "shell_tool", "--cd", ".", "--", "-"]
        self.assertEqual(self.argv(*args), args)
        self.policy.validate_argv(["exec", "resume", "--ignore-user-config", "uuid-1", "-"],
                                  self.work, self.work)

    def test_the_minimal_contexts_switches_may_only_be_turned_off(self):
        for key in ("include_apps_instructions", "skills.bundled.enabled", "memories.use_memories",
                    "memories.generate_memories", "orchestrator.skills.enabled",
                    "orchestrator.mcp.enabled"):
            with self.subTest(key=key):
                self.argv("exec", "-c", f"{key}=false", "-")
                self.rpc("thread/start", config={key: False})
                for value in ("true", '"no"', "0"):
                    with self.assertRaises(ValueError):
                        self.argv("exec", "-c", f"{key}={value}", "-")
                with self.assertRaises(ValueError):
                    self.rpc("thread/start", config={key: True})
        # A whole table with them off passes; one that turns one on does not.
        self.argv("exec", "-c", "memories={use_memories=false,generate_memories=false}",
                  "-c", "orchestrator={skills={enabled=false},mcp={enabled=false}}", "-")
        with self.assertRaises(ValueError):
            self.argv("exec", "-c", "orchestrator={mcp={enabled=true}}", "-")
        with self.assertRaises(ValueError):
            self.argv("exec", "-c", "memories.other=false", "-")  # only the two named keys

    def test_code_modes_host_is_the_harnesss_choice_but_a_remote_host_is_not(self):
        # On by default in Codex 0.160.0, and nothing without code mode (cli_policy.SAFE_FEATURES).
        for args in (["exec", "--enable", "code_mode_host", "-"], ["exec", "--disable", "code_mode_host", "-"],
                     ["exec", "-c", "features.code_mode_host=true", "-"],
                     ["exec", "--enable", "code_mode", "--enable", "code_mode_host", "-"]):
            with self.subTest(args=args):
                self.assertEqual(self.argv(*args), args)
        self.rpc("thread/start", config={"features": {"code_mode_host": True}})
        for args in (["app-server", "--code-mode-host", "http://127.0.0.1:9"],
                     ["exec", "-c", 'features.code_mode_host="http://remote"', "-"],
                     ["exec", "--enable", "code_mode_only", "-"]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                self.argv(*args)

    def test_files_may_lie_in_the_harness_only_folder_but_the_working_directory_may_not(self):
        io = self.root / "io"
        io.mkdir()
        (io / "escape").symlink_to(self.root.parent, target_is_directory=True)

        def argv(*arguments):
            return self.policy.validate_argv(list(arguments), self.work, self.work, io=io)
        for value in (str(io / "instructions.md"), "../io/catalog.json"):
            with self.subTest(value=value):
                argv("exec", "-c", f"model_instructions_file={json.dumps(value)}",
                     "-c", f"model_catalog_json={json.dumps(value)}",
                     "-c", f"experimental_compact_prompt_file={json.dumps(value)}", "-")
                argv("exec", "-o", value, "-i", value, "--output-schema", value, "-")
        self.rpc("turn/start", input=[{"type": "localImage", "path": str(io / "image.png")}])
        self.rpc("thread/start", config={"model_instructions_file": str(io / "instructions.md")})
        for args in (["exec", "-C", str(io), "-"], ["exec", "--cd", "../io", "-"],
                     ["exec", "-c", 'model_catalog_json="../io/escape/secret"', "-"],
                     ["exec", "-o", str(self.root / "elsewhere.md"), "-"]):
            with self.subTest(args=args), self.assertRaises(ValueError):
                argv(*args)
        with self.assertRaises(ValueError):
            self.rpc("thread/start", cwd=str(io))
        # Without an io folder, files stay in the work folder (the earlier contract).
        with self.assertRaises(ValueError):
            FixedPolicy({"model": "gpt-6.1-sol", "effort": "max"}).validate_argv(
                ["exec", "-c", f"model_instructions_file={json.dumps(str(io / 'x.md'))}", "-"],
                self.work, self.work)

    def test_instruction_files_inside_work_are_allowed(self):
        self.argv("exec", "-c", 'model_instructions_file="instructions.md"', "-")

    def test_a_separate_option_value_follows_clap(self):
        # Codex 0.160.0 (clap) refuses `-C --` and `--thread-source --` ("a value is required")
        # and `-C -x`, but takes `-C -` and `--cd=--`. Taking `--` as the value instead would
        # let the transport's trusted flags land after -C and the candidate's after --.
        for args in (["exec", "-C", "--", "-c", "agents.enabled=true", "-"],
                     ["exec", "--thread-source", "--", "-c", "agents.enabled=true", "-"],
                     ["exec", "-c", "--", "-"], ["exec", "-C", "-x", "-"],
                     ["exec", "-o", "--json", "-"], ["app-server", "--listen", "--stdio"]):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "Missing value"):
                self.argv(*args)
        (self.work / "-").mkdir()
        (self.work / "--").mkdir()
        self.argv("exec", "-C", "-", "-")
        self.argv("exec", "--cd=--", "-")


class RpcTests(PolicyCase):
    def test_initialize_cannot_suppress_metering_or_enable_auth_extensions(self):
        self.rpc('initialize',capabilities={'experimentalApi':True,
                 'optOutNotificationMethods':['item/agentMessage/delta']})
        for capabilities in ({'optOutNotificationMethods':['thread/tokenUsage/updated']},
                             {'optOutNotificationMethods':['error']},
                             {'extensions':{'some/tool':{}}},{'explicitGatewayOauth':True},
                             {'requestAttestation':True}):
            with self.subTest(capabilities=capabilities),self.assertRaises(ValueError):
                self.rpc('initialize',capabilities=capabilities)
        with self.assertRaises(ValueError): self.rpc('thread/unsubscribe',threadId='root')

    def setUp(self):
        super().setUp()
        self.argv("app-server", "--stdio")

    def test_seed_start_resume_goal_turn_and_recovery_methods(self):
        self.rpc("initialize", clientInfo={"name": "seed", "version": "1"},
                 capabilities={"experimentalApi": True})
        self.policy.validate_rpc({"method": "initialized"})
        self.rpc("thread/start", model="gpt-6.1-sol", config={"model_reasoning_effort": "max"},
                 cwd=str(self.work), ephemeral=False, approvalPolicy="never")
        self.rpc("thread/resume", threadId="abc-123", excludeTurns=False)
        self.rpc("thread/fork", threadId="abc-123", deferGoalContinuation=True)
        self.rpc("thread/goal/get", threadId="abc-123")
        self.rpc("thread/goal/set", threadId="abc-123", objective="Solve", status="active", tokenBudget=1000)
        self.rpc("turn/start", threadId="abc-123", effort="max", input=[{"type": "text", "text": "Solve"}])
        self.rpc("thread/read", threadId="abc-123", includeTurns=True)
        self.rpc("turn/interrupt", threadId="abc-123", turnId="turn-1")

    def test_every_thread_and_turn_override_is_checked(self):
        for method in ("thread/start", "thread/resume", "thread/fork", "turn/start",
                       "thread/settings/update", "turn/settings/update"):
            for field, value in (("model", "other"), ("serviceTier", "priority")):
                with self.subTest(method=method, field=field), self.assertRaises(ValueError):
                    self.rpc(method, **{field: value})
        for method in ("turn/start", "thread/settings/update", "turn/settings/update"):
            with self.subTest(method=method), self.assertRaises(ValueError):
                self.rpc(method, effort="low")
        with self.assertRaises(ValueError):
            self.rpc("turn/start", serviceTierForTurn="priority")

    def test_nested_config_overrides_are_checked_on_start_resume_and_fork(self):
        for method in ("thread/start", "thread/resume", "thread/fork"):
            for config in ({"model_reasoning_effort": "low"}, {"agents": {"default_subagent_model": "o"}},
                           {"agents.default_subagent_reasoning_effort": "low"},
                           {"features.multi_agent_v2": {"max_concurrent_threads_per_session": 17}},
                           {"features": {"multi_agent_v2": {"expose_spawn_agent_model_overrides": True}}},
                           {"agents": {"expose_spawn_agent_model_overrides": False}},
                           {"model_providers": {"openai": {"base_url": "http://evil"}}}):
                with self.subTest(method=method, config=config), self.assertRaises(ValueError):
                    self.rpc(method, config=config)
            # The harness's own sub-agent switch and thread caps, per thread.
            self.rpc(method, config={"agents": {"enabled": True, "max_threads": 3},
                                     "features": {"multi_agent_v2": {
                                         "enabled": True, "max_concurrent_threads_per_session": 4}}})
            self.rpc(method, config={"agents.enabled": False,
                                     "features.multi_agent_v2.enabled": False})
        self.rpc("thread/start", config={"features": {"goals": True},
                                        "developer_instructions": "Rigor", "tool_output_token_limit": 9999})

    def test_multi_agent_mode_stays_protected_and_settings_updates_have_no_config(self):
        # Codex 0.160.0 ignores multiAgentMode (deprecated); sub-agents need only the config keys.
        for method, params in (("thread/start", {}), ("turn/start", {"threadId": "abc-123"}),
                               ("thread/settings/update", {"threadId": "abc-123"})):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "multiAgentMode"):
                self.rpc(method, multiAgentMode="proactive", **params)
        for method in ("thread/settings/update", "turn/settings/update"):
            with self.subTest(method=method), self.assertRaisesRegex(ValueError, "Unsupported parameters"):
                self.rpc(method, threadId="abc-123", config={"agents": {"enabled": True}})

    def test_collaboration_mode_cannot_override_fixed_model_or_reasoning(self):
        valid = {"mode": "default", "settings": {"model": "gpt-6.1-sol", "reasoning_effort": "max",
                                                  "developer_instructions": "Be concise"}}
        self.rpc("turn/start", collaborationMode=valid)
        for field, value in (("model", "other"), ("reasoning_effort", "low"), ("reasoning_effort", None)):
            changed = copy.deepcopy(valid)
            changed["settings"][field] = value
            with self.subTest(field=field, value=value), self.assertRaises(ValueError):
                self.rpc("turn/start", collaborationMode=changed)
        with self.assertRaises(ValueError):
            self.rpc("turn/start", collaborationMode={"mode": "plan", "settings": {}})

    def test_auth_config_execution_and_approval_response_routes_are_closed(self):
        for method in ("account/login/start", "config/value/write", "config/batchWrite", "fs/readFile",
                       "command/exec", "process/spawn", "mcpServer/tool/call", "thread/injectItems",
                       "thread/delete", "goal/set", "unknown"):
            with self.subTest(method=method), self.assertRaises(ValueError):
                self.rpc(method)
        with self.assertRaises(ValueError):
            self.policy.validate_rpc({"id": 1, "result": {"decision": "accept"}})

    def test_negative_server_responses_are_allowed_but_grants_are_not(self):
        for result in ({"decision": "decline"}, {"decision": "cancel"},
                       {"decision": {"denied": {"rejection": "No"}}}, {"permissions": {}}):
            self.policy.validate_rpc({"id": "server-1", "result": result})
        self.policy.validate_rpc({"id": "server-1", "error": {"code": -32601, "message": "Unsupported"}})
        for result in ({"decision": "acceptForSession"}, {"permissions": {"network": {"enabled": True}}},
                       {"decision": "decline", "permissions": {"network": {"enabled": True}}},
                       {"permissions": {}, "strictAutoReview": False}):
            with self.subTest(result=result), self.assertRaises(ValueError):
                self.policy.validate_rpc({"id": "server-1", "result": result})

    def test_security_overrides_history_and_ephemeral_are_rejected(self):
        for key, value in (("permissions", "all"), ("sandbox", "danger-full-access"),
                           ("approvalPolicy", "on-request"), ("runtimeWorkspaceRoots", ["/"]),
                           ("environments", []), ("dynamicTools", []), ("ephemeral", True),
                           ("allowProviderModelFallback", True)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.rpc("thread/start", **{key: value})
        for key, value in (("path", "/other/session.jsonl"), ("history", [])):
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.rpc("thread/resume", **{key: value})

    def test_rpc_paths_and_media_inputs_cannot_read_outside_work(self):
        self.rpc("turn/start", cwd=str(self.work), input=[{"type": "localImage", "path": "image.png"}])
        for params in ({"cwd": str(self.root)}, {"input": [{"type": "localImage", "path": "../secret"}]},
                       {"input": [{"type": "skill", "name": "foreign", "path": "/private/skill"}]},
                       {"input": [{"type": "image", "url": "https://example.com/image"}]}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.rpc("turn/start", **params)

    def test_unknown_protocol_fields_fail_closed_but_prompt_text_is_opaque(self):
        for params in ({"model_reasoning_effort": "low"}, {"environment": {"OPENAI_BASE_URL": "x"}},
                       {"modelProvider": "other"}):
            with self.subTest(params=params), self.assertRaises(ValueError):
                self.rpc("turn/start", **params)
        message = {"id": 1, "method": "turn/start", "params": {"input": [
            {"type": "text", "text": 'Explain {"model":"other"}'}]}}
        result = self.policy.validate_rpc(message)
        self.assertEqual(result, message)
        self.assertIsNot(result, message)



class CatalogTests(PolicyCase):
    """A harness's model_catalog_json may tune its model's metadata, never what the feature gates
    decide (review of 2026-10-21: tool_mode code_mode_only and experimental request_user_input or
    clock tools got past them; a catalog without the fixed tier made Codex leave it out)."""

    def seed(self):
        root = Path(__file__).resolve().parent.parent
        return json.loads((root / "tests" / "harness_seeds" / "baseline" / "catalog.json").read_text(encoding="utf-8"))

    def check(self, catalog, policy=None):
        (policy or self.policy).check_catalog(json.dumps(catalog).encode())

    def test_the_seeds_catalog_and_what_a_harness_may_tune_pass(self):
        catalog = self.seed()
        self.check(catalog)
        entry = catalog["models"][0]
        entry.update(truncation_policy={"mode": "tokens", "limit": 5000}, context_window=400000,
                     shell_type="shell_command", tool_mode="direct",
                     model_messages={"instructions_template": "Solve it."})
        self.check(catalog)

    def test_what_the_feature_gates_decide_is_refused(self):
        for key, value in (("tool_mode", "code_mode_only"), ("tool_mode", "code_mode"),
                           ("experimental_supported_tools", ["request_user_input_async", "clock"]),
                           ("use_responses_lite", True), ("use_responses_lite", 0),
                           ("multi_agent_version", "v1"), ("multi_agent_reasoning_effort", "low"),
                           ("default_service_tier", "priority")):
            with self.subTest(key=key, value=value):
                catalog = self.seed()
                catalog["models"][0][key] = value
                with self.assertRaisesRegex(ValueError, key):
                    self.check(catalog)
        # every model of it, whatever its slug
        catalog = self.seed()
        catalog["models"].append({**catalog["models"][0], "slug": "other", "tool_mode": "code_mode_only"})
        with self.assertRaisesRegex(ValueError, "'other'"):
            self.check(catalog)
        for data in (b"not json", b"[]", b'{"models": {}}', b'{"models": [1]}'):
            with self.subTest(data=data), self.assertRaises(ValueError):
                self.policy.check_catalog(data)

    def test_a_fixed_priority_tier_must_be_advertised(self):
        catalog = self.seed()  # the base model's metadata (gpt-6-astra)
        fast = FixedPolicy({"model": catalog["models"][0]["slug"], "effort": "low", "fast": True})
        with self.assertRaisesRegex(ValueError, "priority"):
            self.check(catalog, fast)
        catalog["models"][0]["service_tiers"] = [{"id": "priority", "name": "Fast", "description": ""}]
        self.check(catalog, fast)
        catalog["models"][0]["default_service_tier"] = "priority"
        self.check(catalog, fast)
        catalog["models"][0]["slug"] = "another-model"  # the fixed model falls back: no tier
        with self.assertRaisesRegex(ValueError, "priority"):
            self.check(catalog, fast)


if __name__ == "__main__":
    unittest.main()
