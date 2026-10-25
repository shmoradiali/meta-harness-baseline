"""Validate candidate CLI traffic before the trusted launcher reaches Codex.

This is an argument/protocol policy, not a sandbox. The launcher must keep credentials,
provider environment, telemetry, and the real executable outside the candidate sandbox;
append its own permission flags; and scope session IDs to the episode's isolated Codex
home. Never forward a candidate environment or execute candidate shell command strings.
RPC fields are based on the installed Codex 0.160.0 experimental JSON schema.
"""

from __future__ import annotations

import copy
import json
import re
import tomllib
from pathlib import Path


# These affect prompts/context management, not the fixed model or access policy. New
# settings require review rather than implicitly acquiring trusted-process capabilities.
TEXT_SETTINGS = {
    "developer_instructions", "base_instructions", "compact_prompt", "model_verbosity",
    "model_reasoning_summary", "personality", "commit_attribution", "review_prompt",
}
NUMBER_SETTINGS = {
    "model_auto_compact_token_limit", "model_context_window", "tool_output_token_limit",
    "project_doc_max_bytes", "background_terminal_max_output", "background_terminal_max_time",
}
# The harness's choice either way: a login shell for the model's commands, and Codex's
# permissions, collaboration-mode and environment texts (the environment context tells the model
# the working folder, the shell, the date and the time zone).
BOOL_SETTINGS = {"hide_agent_reasoning", "show_raw_agent_reasoning", "allow_login_shell",
                 "include_permissions_instructions", "include_collaboration_mode_instructions",
                 "include_environment_context"}
# model_catalog_json: a static model catalog (the model's tools, reasoning, truncation, context)
# that Codex then never fetches; like the others, a file in the work folder or the harness-only
# folder (FixedPolicy._file), snapshotted.
FILE_SETTINGS = {"model_instructions_file", "experimental_compact_prompt_file", "model_catalog_json"}
# Codex's texts and stores that a benchmark's minimal-context command turns off: a harness may
# turn them off too, never on. skills.include_instructions and include_apps_instructions the
# launcher also pins off (cli_episode security_settings); Codex 0.160.0 knows every one of them
# (it accepts them under --strict-config, 2026-10-25).
FALSE_ONLY_SETTINGS = {"skills.include_instructions", "include_apps_instructions",
                       "skills.bundled.enabled", "memories.use_memories",
                       "memories.generate_memories", "orchestrator.skills.enabled",
                       "orchestrator.mcp.enabled"}
# Features the harness may turn on or off (`--enable`, `--disable`, `-c features.<name>=`). The
# second group is what else a benchmark's Codex command disables, all known to Codex 0.160.0
# (`codex features list`), and the sleep tool; Codex's defaults apply where a harness sets nothing.
# shell_snapshot sources a login-shell snapshot into the model's commands. standalone_web_search
# adds no tool while web_search stays fixed off (models.<name>.fixed_settings), and
# browser_use_external and browser_use_full_cdp_access only qualify browser_use, which stays off.
# code_mode_host (on by default in Codex 0.160.0) runs code mode's JavaScript in a host process of
# its own (codex-code-mode-host): with code_mode off it changes nothing (the same request, no host
# process); with code_mode on, that JavaScript has no file system, process or network of its own
# and reaches the shell only through Codex's tools, under the permission profile; off, code mode
# is unavailable (offline checks against a mock server, 2026-10-25). A remote host
# (app-server --code-mode-host URL) stays refused.
SAFE_FEATURES = {"goals", "undo", "apply_patch_freeform", "request_permissions_tool",
                 "default_mode_request_user_input", "enable_request_compression",
                 "shell_tool", "unified_exec", "code_mode", "code_mode_host",
                 "auth_elicitation", "in_app_updates", "mentions_v2", "personality",
                 "plugin_sharing", "recommended_plugins", "shell_snapshot", "skill_search",
                 "tool_call_mcp_elicitation", "workspace_dependencies", "browser_use_external",
                 "browser_use_full_cdp_access", "standalone_web_search", "sleep_tool"}
# The launcher sets every one false on every process and thread (cli_episode security_settings);
# a harness may only disable them. multi_agent_v2 is not here: it is the harness's sub-agent switch
# (AGENT_SETTINGS), which `--disable multi_agent_v2` may still turn off (_setting).
DISABLE_ONLY_FEATURES = {"hooks", "memories", "apps", "plugins", "remote_plugin",
                         "skill_mcp_dependency_install", "tool_suggest", "image_generation",
                         "view_image", "computer_use", "browser_use", "in_app_browser"}
# request_permissions_tool merely exposes a request, but the trusted launcher must still
# reject approvals. Do not allow features that install tools or change the execution host.
# The harness chooses sub-agents and their thread caps (the user's decision): the run's
# sub_agents/agent_threads are only defaults. Sub-agents keep the fixed model and effort.
AGENT_SETTINGS = {"agents.enabled": bool, "agents.max_threads": int,
                  "features.multi_agent_v2.enabled": bool,
                  "features.multi_agent_v2.max_concurrent_threads_per_session": int}
MAX_AGENT_THREADS = 16
# The CLI options that take a value (the next token, unless it is attached); the launcher splits
# a validated argv by them too (cli_episode.split_at_subcommand).
VALUE_FLAGS = frozenset({"-c", "--config", "-m", "--model", "-C", "--cd", "-o",
                         "--output-last-message", "--output-schema", "-i", "--image",
                         "--color", "--enable", "--disable", "--listen", "--thread-source"})

THREAD_CONFIG_FIELDS = {
    "model", "modelProvider", "serviceTier", "cwd", "config", "baseInstructions",
    "developerInstructions", "approvalPolicy", "approvalsReviewer", "permissions",
    "sandbox", "runtimeWorkspaceRoots",
}
TURN_CONFIG_FIELDS = {
    "model", "effort", "summary", "serviceTier", "cwd", "approvalPolicy",
    "approvalsReviewer", "permissions", "sandboxPolicy", "collaborationMode", "personality",
    "multiAgentMode", "disabledPluginIds",
}
RPC_FIELDS = {
    "initialize": {"clientInfo", "capabilities"},
    "initialized": set(),
    "thread/start": THREAD_CONFIG_FIELDS | {
        "experimentalRawEvents", "ephemeral", "historyMode", "threadSource", "sessionStartSource",
        "allowProviderModelFallback", "personality", "multiAgentMode", "environments",
        "dynamicTools", "selectedCapabilityRoots", "serviceName", "projectId", "daybreakEnabled",
    },
    "thread/resume": THREAD_CONFIG_FIELDS | {
        "threadId", "excludeTurns", "initialTurnsPage", "path", "history", "personality",
    },
    "thread/fork": THREAD_CONFIG_FIELDS | {
        "threadId", "excludeTurns", "path", "beforeTurnId", "lastTurnId", "ephemeral",
        "deferGoalContinuation", "threadSource",
    },
    "thread/read": {"threadId", "includeTurns"},
    "thread/turns/list": {"threadId", "cursor", "limit", "sortDirection", "itemsView"},
    "thread/items/list": {"threadId", "turnId", "cursor", "limit", "sortDirection"},
    "thread/loaded/list": {"cursor", "limit"},
    "thread/name/set": {"threadId", "name"},
    "thread/goal/get": {"threadId"},
    "thread/goal/set": {"threadId", "objective", "status", "tokenBudget"},
    "thread/goal/clear": {"threadId"},
    "thread/compact/start": {"threadId"},
    "thread/settings/update": TURN_CONFIG_FIELDS | {"threadId"},
    "turn/settings/update": {"threadId", "turnId", "model", "serviceTier", "summary",
                             "approvalsReviewer", "effort"},
    "turn/start": TURN_CONFIG_FIELDS | {
        "threadId", "input", "additionalContext", "clientUserMessageId", "turnTrigger",
        "environments", "toolOutput", "cyberAccessProgram", "runtimeWorkspaceRoots",
        "outputSchema", "responsesapiClientMetadata", "serviceTierForTurn",
    },
    "turn/steer": {"threadId", "input", "expectedTurnId", "additionalContext",
                   "clientUserMessageId", "responsesapiClientMetadata"},
    "turn/interrupt": {"threadId", "turnId"},
}
PROTECTED_RPC = {
    "approvalsReviewer", "permissions", "sandbox", "sandboxPolicy", "runtimeWorkspaceRoots",
    "environments", "dynamicTools", "selectedCapabilityRoots", "serviceName", "projectId",
    "daybreakEnabled", "multiAgentMode", "disabledPluginIds", "cyberAccessProgram", "history",
    "historyMode", "path",
}


def _same(value, expected):
    return type(value) is type(expected) and value == expected


def _leaves(value, prefix=""):
    """Flatten tables as well as dotted keys, including dotted keys inside inline tables."""
    if not isinstance(value, dict):
        raise ValueError("Codex config must be an object")
    if not value and prefix:
        yield prefix, value
    for key, item in value.items():
        if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", key):
            raise ValueError(f"Unsupported Codex configuration key: {key!r}")
        name = f"{prefix}.{key}" if prefix else key
        if isinstance(item, dict):
            yield from _leaves(item, name)
        else:
            yield name, item


def _config_pair(text):
    key, separator, literal = text.partition("=")
    if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", key):
        raise ValueError("--config needs a plain dotted key=value assignment")
    try:
        parsed = tomllib.loads("value = " + literal)
    except tomllib.TOMLDecodeError:
        # Codex accepts unquoted string values. Multiline malformed TOML is not
        # forwarded, so a second assignment cannot evade validation.
        if "\n" in literal or "\r" in literal:
            raise ValueError("Malformed multiline --config value") from None
        value = literal
    else:
        if set(parsed) != {"value"}:
            raise ValueError("--config must contain exactly one assignment")
        value = parsed["value"]
    return key, value


class FixedPolicy:
    """One immutable model policy, with a work directory bound by validate_argv.

    max_parallel_calls limits separate CLI processes in the owning launcher. It is
    deliberately not the Codex agent thread count. A policy instance belongs to one
    CLI process; the launcher additionally checks ownership of referenced threads.
    sub_agents/agent_threads are the defaults of AGENT_SETTINGS, which the harness may change.
    """

    def __init__(self, model: dict, max_parallel_calls: int = 1):
        self._io = None  # the episode's harness-only folder (validate_argv), where files may lie too
        self.model = copy.deepcopy(model)
        # Without a model or an effort: the shipped base model's (workflows/workflow.yaml).
        self.model_name = model.get("model", "gpt-6-astra")
        self.effort = model.get("effort", model.get("reasoning_effort", "low"))
        self.sub_agents = model.get("sub_agents", False)
        self.agent_threads = model.get("agent_threads", 1)
        self.provider = model.get("model_provider", model.get("provider", "openai"))
        self.service_tier = model.get("service_tier", "priority" if model.get("fast") else "default")
        self.fixed_settings = {}
        if not isinstance(self.model_name, str) or not self.model_name:
            raise ValueError("The fixed model must be a nonempty string")
        if not isinstance(self.effort, str) or not self.effort:
            raise ValueError("The fixed reasoning effort must be a nonempty string")
        if type(self.sub_agents) is not bool:
            raise ValueError("The default sub_agents setting must be boolean")
        for name, value in (("agent_threads", self.agent_threads),
                            ("max_parallel_calls", max_parallel_calls)):
            if type(value) is not int or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        self.max_parallel_calls = max_parallel_calls
        # The run's own choices among the settings a harness could otherwise give
        # (models.<name>.fixed_settings): the launcher sets them on every Codex process and thread
        # after the candidate's own, and a candidate that asks for another value is refused.
        given = model.get("fixed_settings") or {}
        if not isinstance(given, dict):
            raise ValueError("fixed_settings must map Codex settings to their values")
        for name, value in _leaves(given):
            if name in FILE_SETTINGS or isinstance(value, (dict, list)):
                raise ValueError(f"fixed_settings: {name} cannot be fixed (only a plain value can)")
            self._setting(name, value)  # one a harness could give itself
            self.fixed_settings[name] = value
        self._work = None
        self._cwd = None
        self._rpc_cwd = None
        self._configs = []
        self.command = self.subcommand = self.session_id = None

    def public_parameters(self):
        return {"model": self.model_name, "reasoning_effort": self.effort}

    def agent_settings(self):
        """AGENT_SETTINGS as this CLI process has them: the run's defaults, then the validated
        -c choices in order (a table given whole replaces the earlier keys under it, as Codex
        does). A new thread inherits these unless its own config sets them."""
        found = {"agents.enabled": self.sub_agents,
                 "features.multi_agent_v2.enabled": self.sub_agents,
                 "features.multi_agent_v2.max_concurrent_threads_per_session": self.agent_threads}
        for key, value in self._configs:
            for name in [name for name in found if name == key or name.startswith(key + ".")]:
                del found[name]
            if key == "features.multi_agent_v2" and value is False:  # --disable multi_agent_v2
                found["features.multi_agent_v2.enabled"] = False
            found.update((name, item) for name, item in _leaves({key: value})
                         if name in AGENT_SETTINGS)
        return found

    def _fixed(self, name, value, expected):
        if not _same(value, expected):
            raise ValueError(f"{name} is fixed at {expected!r}; requested {value!r}")

    def _path(self, value, *, cwd=None, work=None):
        cwd = Path(cwd) if cwd is not None else self._cwd
        work = Path(work) if work is not None else self._work
        if cwd is None or work is None:
            raise ValueError("Bind the CLI working directory before passing RPC paths")
        if not isinstance(value, str) or not value or "\x00" in value:
            raise ValueError("A path must be a nonempty string")
        path = Path(value)
        target = (path if path.is_absolute() else cwd / path).resolve()
        root = work.resolve()
        if target != root and root not in target.parents:
            raise ValueError(f"Path is outside the episode work directory: {value}")
        return str(target)

    def _file(self, value, *, cwd=None, work=None):
        """A file the harness gives Codex (a file setting, -o, -i, --output-schema, a turn's local
        image): in the work folder, or in the episode's harness-only folder (validate_argv's
        `io`), which the model's commands cannot reach. Codex's working directory stays in the
        work folder (_path)."""
        try:
            return self._path(value, cwd=cwd, work=work)
        except ValueError:
            if self._io is None:
                raise
        try:
            return self._path(value, cwd=cwd, work=self._io)
        except ValueError:
            raise ValueError(f"Path is outside the episode work directory and its harness-only "
                             f"folder: {value}") from None

    def _setting(self, name, value, *, cwd=None, work=None):
        if name in self.fixed_settings:
            self._fixed(name, value, self.fixed_settings[name])
            return
        fixed = {
            "model": self.model_name,
            "model_reasoning_effort": self.effort,
            "model_provider": self.provider,
            "service_tier": self.service_tier,
            "agents.default_subagent_reasoning_effort": self.effort,
            "agents.default_subagent_model": self.model_name,
            # Legacy v1: its spawn tool's model/effort pins are unverified; v2 is pinned below.
            "features.multi_agent": False,
            "features.multi_agent_v2.expose_spawn_agent_model_overrides": False,
            "approval_policy": "never",
        }
        if name in fixed:
            self._fixed(name, value, fixed[name])
        elif name in AGENT_SETTINGS:
            top = max(MAX_AGENT_THREADS, self.agent_threads)
            if AGENT_SETTINGS[name] is bool and type(value) is not bool:
                raise ValueError(f"{name} must be boolean")
            if AGENT_SETTINGS[name] is int and (type(value) is not int or not 1 <= value <= top):
                raise ValueError(f"{name} must be an integer from 1 to {top}")
        elif name == "features.multi_agent_v2":
            # --disable multi_agent_v2: sub-agents off (the harness's choice); switching them on
            # goes through features.multi_agent_v2.enabled, under the launcher's pinned sub-keys.
            self._fixed(name, value, False)
        elif name == "agents.expose_spawn_agent_model_overrides":
            # Codex 0.160.0 reads an unknown agents.* key as an agent role and refuses to start.
            raise ValueError(f"{name} is not a Codex setting (Codex reads it as an agent role and "
                             "refuses to start); the launcher pins "
                             "features.multi_agent_v2.expose_spawn_agent_model_overrides=false")
        elif name in TEXT_SETTINGS:
            if not isinstance(value, str):
                raise ValueError(f"{name} must be text")
        elif name in NUMBER_SETTINGS:
            if type(value) is not int or value < 0:
                raise ValueError(f"{name} must be a nonnegative integer")
        elif name in BOOL_SETTINGS or name in {f"features.{x}" for x in SAFE_FEATURES}:
            if type(value) is not bool:
                raise ValueError(f"{name} must be boolean")
        elif name in {f"features.{x}" for x in DISABLE_ONLY_FEATURES}:
            self._fixed(name, value, False)
        elif name in ("notify", "mcp_servers", "hooks") and value in ([], {}):
            # Empty hooks cannot execute anything in the trusted CLI process.
            pass
        elif name in FALSE_ONLY_SETTINGS:
            self._fixed(name, value, False)
        elif name == "web_search":
            if value not in ("disabled", "cached", "live"):
                raise ValueError("web_search must be disabled, cached, or live")
        elif name in FILE_SETTINGS:
            self._file(value, cwd=cwd, work=work)
        elif name == "project_doc_fallback_filenames":
            if not isinstance(value, list) or not all(
                isinstance(x, str) and x not in ("", ".", "..") and "/" not in x and "\\" not in x
                for x in value
            ):
                raise ValueError("project_doc_fallback_filenames must contain simple filenames")
        elif name == "tools.web_search.context_size":
            if value not in ("low", "medium", "high"):
                raise ValueError("Invalid web context size")
        elif name in ("tools.update_plan.enabled",
                      "tools.experimental_request_user_input.enabled"):
            # The plan tool and Codex's request_user_input tool: the harness's choice either way.
            if type(value) is not bool:
                raise ValueError(f"{name} must be boolean")
        else:
            raise ValueError(f"Codex setting {name!r} is protected or not supported by this launcher")

    def _config(self, config, *, cwd=None, work=None):
        for name, value in _leaves(config):
            self._setting(name, value, cwd=cwd, work=work)

    def validate_argv(self, argv: list[str], cwd: Path, work: Path, io: Path | None = None):
        """Accept arguments after the executable, returning a defensive copy.

        Explicit fixed settings may repeat the configured value, but may not change it.
        Protected CLI options are rejected, never silently rewritten. All unrecognized
        options fail closed; prompts after -- are ordinary data, not parsed as settings.
        `io`: the episode's harness-only folder, where the files given to Codex may lie too
        (_file); the working directory must lie in `work`.
        """
        if not isinstance(argv, list) or not all(isinstance(x, str) and "\x00" not in x for x in argv):
            raise ValueError("Codex argv must be a list of strings without NUL bytes")
        self._io = Path(io).resolve() if io is not None else None
        root, here = Path(work).resolve(), Path(cwd).resolve()
        self._path(str(here), cwd=here, work=root)
        tokens = list(argv)
        command = None
        subcommand = None
        positionals = []
        configs = []
        files = []
        i = 0
        while i < len(tokens):
            token = tokens[i]
            if token == "--":
                positionals.extend(tokens[i + 1:])
                break
            if token == "-" or not token.startswith("-"):
                if command is None:
                    if token not in ("exec", "app-server"):
                        raise ValueError("Only codex exec and codex app-server are allowed")
                    command = token
                elif command == "exec" and not positionals and subcommand is None and token in ("resume", "fork"):
                    subcommand = token
                else:
                    positionals.append(token)
                i += 1
                continue
            # Clap accepts attached short values; normalize for validation without
            # forwarding any different semantics to the real CLI.
            if token[:2] in ("-c", "-m", "-C", "-o", "-i") and len(token) > 2:
                name, value, equals = token[:2], token[2:].removeprefix("="), "="
            else:
                name, equals, value = token.partition("=")
            # --ignore-user-config (exec only): Codex leaves out the private home's config.toml,
            # whose settings (the provider, the login's store, the folders' trust) the launcher
            # then gives as -c flags (cli_episode.CliEpisode.home_flags); the login stays.
            boolean_flags = {"--json", "--skip-git-repo-check", "--ignore-rules",
                             "--strict-config", "--stdio", "--ignore-user-config"}
            if name in VALUE_FLAGS:
                if not equals:
                    i += 1
                    # Clap's rule: a separate value may not be "--" or another option
                    # ("-" alone is a value), else Codex and this split argv differently.
                    if i >= len(tokens) or (tokens[i].startswith("-") and tokens[i] != "-"):
                        raise ValueError(f"Missing value for {name}")
                    value = tokens[i]
                if name in ("-c", "--config"):
                    configs.append(_config_pair(value))
                elif name in ("-m", "--model"):
                    self._fixed("model", value, self.model_name)
                elif name in ("-C", "--cd"):
                    here = Path(self._path(value, cwd=Path(cwd).resolve(), work=root))
                elif name in ("-o", "--output-last-message", "--output-schema", "-i", "--image"):
                    files.append(value)
                elif name in ("--enable", "--disable"):
                    configs.append(("features." + value, name == "--enable"))
                elif name == "--listen" and value != "stdio://":
                    raise ValueError("The app-server transport must be stdio")
                elif name == "--color" and value not in ("always", "auto", "never"):
                    raise ValueError("Invalid color mode")
            elif name in boolean_flags and not equals:
                pass
            else:
                raise ValueError(f"CLI option {name!r} is protected or unsupported")
            i += 1
        if command is None:
            raise ValueError("Missing exec or app-server command")
        given = tokens[:tokens.index("--")] if "--" in tokens else tokens
        if command != "exec" and "--ignore-user-config" in given:
            raise ValueError("--ignore-user-config is an option of codex exec only")
        if command == "app-server" and (subcommand or positionals):
            raise ValueError("app-server subcommands are not allowed")
        if command == "exec" and len(positionals) > (2 if subcommand else 1):
            raise ValueError("Unexpected exec positional arguments")
        if subcommand and positionals and ("/" in positionals[0] or "\\" in positionals[0]):
            raise ValueError("Resume/fork needs an episode session ID, not a path")
        if subcommand and (not positionals or not re.fullmatch(r"[A-Za-z0-9_-]+", positionals[0])):
            raise ValueError("Resume/fork requires an explicit episode session ID")
        for key, value in configs:
            self._config({key: value}, cwd=here, work=root)
        for value in files:
            self._file(value, cwd=here, work=root)
        self._configs = configs
        self._work, self._cwd = root, here
        self.command, self.subcommand = command, subcommand
        self.session_id = positionals[0] if subcommand else None
        return list(argv)

    def validate_rpc(self, message: dict):
        """Validate candidate-to-server requests/notifications; return a fresh object.

        Only negative responses to server approval requests are accepted. No
        auth/config-write/process/fs operation is permitted.
        Omitted/null ordinary overrides inherit the launcher's pinned thread settings.
        """
        if not isinstance(message,dict):
            raise ValueError('Expected a JSON-RPC object')
        if ('id' in message and type(message['id']) not in (str,int)) or message.get('jsonrpc','2.0')!='2.0':
            raise ValueError('Invalid JSON-RPC envelope')
        if "method" not in message:
            return self._negative_response(message)
        if not isinstance(message, dict) or set(message) - {"jsonrpc", "id", "method", "params"}:
            raise ValueError("Expected a JSON-RPC request or notification")
        method = message.get("method")
        if not isinstance(method, str) or method not in RPC_FIELDS:
            raise ValueError(f"RPC method {method!r} is not allowed")
        params = message.get("params", {})
        if params is None and method == "initialized":
            params = {}
        if not isinstance(params, dict) or set(params) - RPC_FIELDS[method]:
            raise ValueError(f"Unsupported parameters for {method}")
        if method!='initialized' and 'id' not in message:
            raise ValueError('Operational RPC requests require an id')
        rpc_cwd=self._rpc_cwd or self._cwd
        if params.get('cwd') is not None:
            rpc_cwd=Path(self._path(params['cwd']))
        for key, value in params.items():
            if value is None:
                continue
            if key in PROTECTED_RPC:
                raise ValueError(f"RPC field {key} is controlled by the trusted launcher")
            if key in ("model", "modelProvider", "effort", "serviceTier", "serviceTierForTurn"):
                expected = {"model": self.model_name, "modelProvider": self.provider,
                            "effort": self.effort, "serviceTier": self.service_tier,
                            "serviceTierForTurn": self.service_tier}[key]
                self._fixed(key, value, expected)
            elif key == "config":
                self._config(value,cwd=rpc_cwd)
            elif key == 'capabilities':
                self._capabilities(value)
            elif key in ("ephemeral", "allowProviderModelFallback"):
                self._fixed(key, value, False)
            elif key == "approvalPolicy":
                self._fixed(key, value, "never")
            elif key == "cwd":
                self._path(value)
            elif key in ("threadId", "turnId", "expectedTurnId", "beforeTurnId", "lastTurnId"):
                if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", value):
                    raise ValueError(f"Invalid {key}")
            elif key == "collaborationMode":
                if not isinstance(value, dict) or set(value) - {"mode", "settings"}:
                    raise ValueError("Invalid collaborationMode")
                settings = value.get("settings", {})
                if not isinstance(settings, dict) or set(settings) - {"model", "reasoning_effort", "developer_instructions"}:
                    raise ValueError("Unsupported collaborationMode settings")
                for field, expected in (("model", self.model_name), ("reasoning_effort", self.effort)):
                    # Null/omission can select mode defaults, so require both fixed
                    # values explicitly whenever a collaboration mode is supplied.
                    self._fixed("collaborationMode." + field, settings.get(field), expected)
            elif key == "input":
                self._input(value,cwd=rpc_cwd)
            elif key == "additionalContext":
                # This is inline client context, not permission to read a local path.
                if not isinstance(value, dict):
                    raise ValueError("additionalContext must be an object")
        result=copy.deepcopy(message)
        if params.get('cwd') is not None:
            result['params']['cwd']=str(rpc_cwd)
            self._rpc_cwd=rpc_cwd
        return result

    @staticmethod
    def _capabilities(value):
        if not isinstance(value,dict) or set(value)-{
            'experimentalApi','optOutNotificationMethods','explicitGatewayOauth',
            'mcpServerOpenaiFormElicitation','requestAttestation','extensions'}:
            raise ValueError('Unsupported initialize capabilities')
        required={'thread/started','thread/tokenUsage/updated','turn/started','turn/completed',
                  'item/started','item/completed','error'}
        for key,item in value.items():
            if key=='experimentalApi':
                if type(item) is not bool: raise ValueError('experimentalApi must be boolean')
            elif key=='optOutNotificationMethods':
                if item is None: continue
                if not isinstance(item,list) or not all(isinstance(x,str) for x in item):
                    raise ValueError('optOutNotificationMethods must be a list of names')
                if required.intersection(item):
                    raise ValueError('Token accounting and lifecycle notifications may not be suppressed')
            elif key=='extensions':
                if item not in (None,{}): raise ValueError('MCP extensions are evaluator-controlled')
            elif item is not False:
                raise ValueError(f'Authentication capability {key} is evaluator-controlled')

    @staticmethod
    def _negative_response(message):
        if "id" not in message or set(message) - {"jsonrpc", "id", "result", "error"}:
            raise ValueError("Expected a JSON-RPC request or a negative approval response")
        if set(message) >= {"result", "error"}:
            raise ValueError("A response cannot have both result and error")
        if "error" in message:
            error = message["error"]
            if (isinstance(error, dict) and not set(error) - {"code", "message", "data"}
                    and type(error.get("code")) is int and isinstance(error.get("message"), str)):
                return copy.deepcopy(message)
        result = message.get("result")
        if isinstance(result, dict) and set(result) == {"decision"}:
            decision = result["decision"]
            if isinstance(decision, str) and decision in ("decline", "cancel", "abort", "timed_out"):
                return copy.deepcopy(message)
            if (isinstance(decision, dict) and set(decision) == {"denied"}
                    and isinstance(decision["denied"], dict)
                    and set(decision["denied"]) == {"rejection"}
                    and isinstance(decision["denied"]["rejection"], str)):
                return copy.deepcopy(message)
        if (isinstance(result, dict) and "permissions" in result and result["permissions"] == {}
                and not set(result) - {"permissions", "scope", "strictAutoReview"}
                and result.get("scope", "turn") in ("turn", "session")
                and result.get("strictAutoReview", True) is True):
            return copy.deepcopy(message)
        raise ValueError("Only negative server approval responses are allowed")

    def check_catalog(self, data: bytes):
        """A model catalog (model_catalog_json) that a harness gives, as the launcher snapshots it:
        what the harness may tune of its model's metadata (its instructions, truncation, context
        window, shell type, ...), never what this policy's feature gates decide: tool_mode (code
        mode alone, as `--enable code_mode_only` would), experimental_supported_tools (tools such
        as request_user_input_async or clock: what each adds is not reviewed),
        use_responses_lite (no tools and no instructions in the request), the sub-agents' version
        and effort, a default service tier other than the fixed one. Every model in it is checked;
        and a fixed tier other than the default must be in the fixed model's entry (Codex leaves
        out a tier that the entry does not advertise). Raises ValueError."""
        try:
            catalog = json.loads(data)
        except (ValueError, UnicodeDecodeError, RecursionError):
            raise ValueError("model_catalog_json must be a JSON model catalog") from None
        models = catalog.get("models") if isinstance(catalog, dict) else None
        if not isinstance(models, list) or not all(isinstance(entry, dict) for entry in models):
            raise ValueError("model_catalog_json must hold a list of models")
        for entry in models:
            where = f"model_catalog_json: model {entry.get('slug')!r}"
            for key, allowed in (("tool_mode", (None, "direct")),
                                 ("experimental_supported_tools", (None, [])),
                                 ("use_responses_lite", (None, False)),
                                 ("multi_agent_version", (None,)),
                                 ("multi_agent_reasoning_effort", (None,)),
                                 ("default_service_tier", (None, self.service_tier))):
                if not any(_same(entry.get(key), value) for value in allowed):
                    raise ValueError(f"{where}: {key} is controlled by the launcher "
                                     f"(requested {entry.get(key)!r})")
        if self.service_tier not in ("default", "flex") and not any(
                entry.get("slug") == self.model_name and isinstance(entry.get("service_tiers"), list)
                and any(isinstance(tier, dict) and tier.get("id") == self.service_tier
                        for tier in entry["service_tiers"]) for entry in models):
            raise ValueError(f"model_catalog_json: model {self.model_name!r} must be in it with the "
                             f"fixed service tier {self.service_tier!r} in its service_tiers (Codex "
                             "leaves out a tier the model's entry does not advertise)")

    def _input(self, items, *, cwd=None):
        if not isinstance(items, list):
            raise ValueError("turn input must be a list")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("Invalid turn input")
            kind = item.get("type")
            if kind == "text":
                if set(item) - {"type", "text", "text_elements"} or not isinstance(item.get("text"), str):
                    raise ValueError("Invalid text input")
            elif kind in ("localImage", "localAudio"):
                if set(item) - {"type", "path", "detail"}:
                    raise ValueError("Invalid local media input")
                self._file(item.get("path"),cwd=cwd)
            else:
                raise ValueError(f"Input type {kind!r} is not supported by this isolated launcher")
