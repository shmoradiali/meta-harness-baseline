"""The workflow file: reading it, checking it, its formula language and its texts.

A workflow file (workflows/workflow.yaml and its copies) is the whole method: folders, models, the
limits, flows, steps, texts and the runner's settings (README.md, "The workflow file"). This module
reads one and knows its format; engine.py walks its flows and steps.py runs its steps.

Python 3.8 with the standard library and PyYAML only: the web UI loads this file by path and never
imports the runner, so nothing newer is used here.

What is here, top to bottom:
  ParseError, Note, Missing        what reading the file can give besides values
  load, Workflow                   reading the file: its values, the line of each, texts from files
  check, defaults_used             every warning about the file (nothing is ever refused)
  flow_notes                       the warnings that a start of one flow keeps
  parse, formula, FUNCTIONS        the small formula language (README.md, "Formulas")
  render, placeholders             texts and their {placeholders}
  problems_in, item_folder_name    the problems of a folder; the folder name of a for_each item
  flow_variables, dry_walk         a flow's starting values; its path without running any step
  outline                          what the web UI's Settings page draws
"""

import ast
import functools
import hashlib
import json
import math
import os
import re
import shutil
import sys
from datetime import date
from pathlib import Path
from typing import Callable, Dict, NamedTuple, Optional
from urllib.parse import quote

import yaml

VERSION = 2
REPOSITORY = Path(__file__).resolve().parent.parent  # the repository folder (this file is in runner/)

# Top-level keys that are not sections. Every other top-level key is a section, which formulas read
# by its key (folders.run, limits, texts.judge_prompt).
STRUCTURE = ("version", "flows", "steps")
ENGINE_SECTIONS = ("folders", "models", "texts", "runner")  # sections with a meaning for run.py

BACKENDS = ("codex", "claude")
EFFORTS = ("low", "medium", "high", "xhigh", "max")  # Claude Code's --effort
# The efforts each CLI takes: Codex also ultra (the models that offer it; ~/.codex/models_cache.json
# lists each model's), Claude Code low to max. Codex sends ultra as the model's multi-agent effort
# (Codex 0.160.0: xhigh for gpt-6.1-sol and gpt-6-astra, max for the others), one agent; with the
# model's sub_agents: true (runtime.codex_sub_agents) it also gets the sub-agents and the delegation
# text, and every other effort can have them too (max: every agent at max).
BACKEND_EFFORTS = {"codex": EFFORTS + ("ultra",), "claude": EFFORTS}
SUMMARIES = {"codex": ("auto", "concise", "detailed", "none"), "claude": ("auto", "none")}
WEB_SEARCH = ("live", "disabled")
PRICES = ("price_input", "price_cached_input", "price_cache_write", "price_output")
# Standard USD per million tokens. Omitted prices follow the model identity; a workflow may
# still give explicit prices for a custom provider or a model not registered here. Cache writes
# use the evaluator's existing 1.25 x input accounting convention.
MODEL_PRICES = {
    # https://developers.openai.com/api/docs/models/<model>, checked 2026-10-27; standard
    # context and service tier, as in the evaluator's existing token accounting.
    "gpt-6-luna": dict(zip(PRICES, (0.1, 0.01, 0.125, 0.5))),
    "gpt-6.1-sol": dict(zip(PRICES, (2.0, 0.1, 2.5, 10.0))),
    "gpt-6-astra": dict(zip(PRICES, (10.0, 1.0, 12.5, 50.0))),
}
KINDS = ("copy", "for_each", "run_harness", "build", "run_program", "ask", "compute", "choose",
         "trash")
INNER_KINDS = ("run_harness", "run_program", "ask", "compute", "copy")  # a for_each runs these per item
AGGREGATES = ("count", "sum", "mean", "geomean", "max", "min", "distinct")
# Names formulas give a meaning of their own.
RESERVED = ("step", "true", "false", "none", "True", "False", "None")
WALK_LIMIT = 1000  # nodes a dry walk visits before it says the flow may never end


class Required:
    """The default of a key that has none: the file must give it."""

    def __repr__(self):
        return "required"


REQUIRED = Required()

# Every key of each part of the file, with its default (README.md, "The workflow file").
MODEL_KEYS = {
    "backend": REQUIRED,
    "command": REQUIRED,
    "model": REQUIRED,
    "effort": REQUIRED,
    "reasoning_summary": "auto",
    "timeout_seconds": 0,
    "web_search": REQUIRED,
    "env": {},
    "fast": False,  # codex: the service tier Fast (priority); claude: Claude Code's fast mode
    "sub_agents": False,  # codex only: Codex's sub-agents in every call (runner.codex_sub_agents)
    "agent_threads": 1,  # default total concurrent Codex agents, root included; harness may change
    "tools": True,  # base models only
    "shell": False,  # base models only, claude only
    "windows_sandbox": "unelevated",  # codex only
    "compact_tokens": 0,  # codex only
    # codex only: reach the model with an API key instead of the Codex login (runtime.api_route):
    # the key itself or file:PATH, the endpoint, and one more request header
    "api_key": None,
    "api_url": None,
    "api_header": None,
    # codex only, without api_key: the Codex provider its calls use: openai, Codex's own endpoint
    # with the account's login (auth.json), or a provider the trusted home's config.toml defines;
    # none: that config.toml's model_provider, which changes with the account's own Codex setup
    # (cli_environment.resolve)
    "provider": None,
    # codex only: variables the model's commands get (a base model's have only PATH, HOME,
    # TMPDIR, TMPPREFIX and LANG besides): on the CLI's command line and in the records
    "shell_env": {},
    # base models only, codex only: toolchain folders (absolute or ~) the model's commands may read
    # and run; their bin/ folders go first on the commands' PATH, before the system's
    # (cli_episode.CliEpisode.security_settings)
    "tool_roots": [],
    # base models only, codex only: e.g. /work: a codex-cli-v1 harness's Codex runs in a mount
    # namespace where the work folder is that path and the episode's temp folder is /tmp, and the
    # model's commands work there (cli_episode.CliEpisode.mounted_command); none: the host's paths
    "work_mount": None,
    # base models only, codex only: {cpus, memory_gib, pids}: every Codex CLI process a
    # codex-cli-v1 harness starts runs, with the model's commands, in a cgroup of its own with
    # these limits (systemd-run --user --scope), as a container's (docker run --cpus 4 --memory 12g
    # --pids-limit 768: {cpus: 4, memory_gib: 12, pids: 768}); with work_mount its /sys/fs/cgroup
    # shows them (cli_episode.CliEpisode.limited_command); none: the machine's
    "cgroup_limits": None,
    # ask sessions only, claude only: the session's system prompt (--system-prompt) in place of
    # Claude Code's own; none: Claude Code's
    "system_prompt": None,
    # codex only: the command is an offline stand-in program (the web UI's demo, ui/demo/
    # fake_codex.py; tests), which a codex-cli-v1 run takes as its Codex without the native-
    # executable check and without the account's login (cli_environment.resolve); never for a
    # real run
    "stand_in": False,
    "ultracode": False,  # base models only, claude only: the sub-agent tools in its sessions
    # base models only, codex only: what a harness may set per call (llm(..., codex={...})):
    # {option: a list of values, {min, max} (a whole number) or text}; a missing option is not
    # offered (CALL_OPTIONS, check_call_options)
    "call_options": {},
    # base models only, codex only: the run's own choices among the Codex settings a codex-cli-v1
    # harness could otherwise give ({dotted setting: a text, true/false or a whole number}, e.g.
    # web_search: disabled): the launcher sets them on every Codex process and thread after the
    # harness's own, and a harness that asks for another value is refused (cli_policy.FixedPolicy)
    "fixed_settings": {},
    "price_input": None,  # required for a model a run_harness step lists
    "price_cached_input": None,
    "price_cache_write": None,
    "price_output": None,
}
ONLY_FOR = {"shell": "claude", "windows_sandbox": "codex", "compact_tokens": "codex",
            "ultracode": "claude", "sub_agents": "codex", "agent_threads": "codex", "call_options": "codex",
            "api_key": "codex", "api_url": "codex", "api_header": "codex", "provider": "codex", "shell_env": "codex",
            "tool_roots": "codex", "work_mount": "codex", "cgroup_limits": "codex",
            "system_prompt": "claude", "fixed_settings": "codex", "stand_in": "codex"}
API_KEY_FILE = "file:"  # api_key: file:PATH (runtime.API_KEY_FILE)
API_DEFAULT_URL = "https://api.openai.com"  # runtime.API_DEFAULT_URL
BASE_MODEL_KEYS = ("tools", "shell", "compact_tokens", "ultracode", "call_options",
                   "fixed_settings", "tool_roots", "work_mount", "cgroup_limits") + PRICES
# The named options of llm(..., codex={...}) (README.md, "What llm() does"): the Codex setting
# each one sets, its kind and what it may be (a choice's values, a whole number's bounds, a
# text's length in characters). runtime.CALL_OPTIONS is the same table (this file cannot import
# the runner; tests/test_costopt_runtime.py checks that they agree); the controller holds every
# offer to it, whatever call_options says.
CALL_OPTIONS = {
    "effort": ("model_reasoning_effort", "choice", ("low", "medium", "high", "xhigh", "max")),
    "verbosity": ("model_verbosity", "choice", ("low", "medium", "high")),
    "web_search": ("web_search", "choice", ("disabled", "cached", "live")),
    "web_context": ("tools.web_search.context_size", "choice", ("low", "medium", "high")),
    "compact_tokens": ("model_auto_compact_token_limit", "number", (20000, 400000)),
    "tool_output_tokens": ("tool_output_token_limit", "number", (500, 50000)),
    "shell": ("features.shell_tool", "choice", (True, False)),
    "developer_instructions": ("developer_instructions", "text", (0, 16000)),
    "base_instructions": ("model_instructions_file", "text", (200, 60000)),
}
WEB_SEARCH_RANK = {"disabled": 0, "cached": 1, "indexed": 2, "live": 3}  # how open web search is
# Options that are not offered, and why (their warning says so).
NOT_OFFERED = {
    "goal_token_budget": "the goal token budget is not offered: goal.py takes a goal stopped at "
                         "its budget for a permanent failure",
    "fast": "never offered: what the Fast tier costs (the plan's usage) is not in the weighted "
            "tokens",
    "service_tier": "never offered: what the Fast tier costs (the plan's usage) is not in the "
                    "weighted tokens",
    "model": "never offered: llm(model=...) chooses the base model",
}
FLOW_KEYS = {
    "title": None,
    "records": REQUIRED,
    "new_folder_each_start": False,
    "variables": {},
    "start": REQUIRED,
    "nodes": REQUIRED,
}
NODE_KEYS = {"title": None, "steps": [], "new_round": None, "next": REQUIRED}
ARROW_KEYS = {"if": None, "go": REQUIRED, "label": None}
STEP_KEYS = {"kind": REQUIRED, "id": None, "title": None, "if": None, "let": {}, "set": {},
             "save": {}, "private": False}
KIND_KEYS = {
    "copy": {"from": REQUIRED, "only": None},
    "for_each": {"items": REQUIRED, "as": "item", "parallel": 1, "lockstep": False, "do": REQUIRED,
                 "summary": {}, "index": {}},
    "run_harness": {"harness": REQUIRED, "problem": REQUIRED, "models": REQUIRED,
                    "api": "auto", "network": False, "tell_limits": False,
                    "limits": REQUIRED, "goal_session": None, "continue_prompt": None,
                    "lost_prompt": None, "draft": None, "carry": {}, "cap_grace_message": None},
    "ask": {"model": REQUIRED, "prompt": REQUIRED, "values": {}, "tools": False, "ultracode": False,
            "network": False, "workspace": None, "reads": [], "writes": [], "move_aside": [],
            "move_aside_if": None,
            "must_exist": [], "keep": [], "schema": None, "valid": None, "attempts": 1,
            "retry_prompt": None, "optional": False,
            "retry_previous": None, "resume_session": True, "session_scope": "step", "continue_prompt": None,
            "lost_prompt": None, "incomplete_prompt": None, "environment_prompt": None},
    "compute": {"compute": REQUIRED, "outputs": None},
    # The code search's program steps (program.py): a build of the candidate, and one run of it.
    "build": {"program": REQUIRED, "timeout_seconds": 0, "produces": "solver", "env": {},
              "reads": []},
    "run_program": {"program": REQUIRED, "executable": "solver", "input": REQUIRED, "limits": {},
                    "cpus": 1, "check": None, "profile": False, "env": {}, "timing_report": None},
    "choose": {"candidates": REQUIRED, "order": REQUIRED, "copy": None},
    "trash": {"folder": REQUIRED, "keep": [], "to": None},
}
# What a default of None means where run.py works it out itself.
WORKED_OUT = {
    "workspace": "<step folder>/workspace",
    "continue_prompt": "the prompt",
    "lost_prompt": "the prompt",
    "incomplete_prompt": "the continue_prompt",
    "environment_prompt": "none",
    "only": "every file",
    "outputs": "every name it computes",
    "move_aside_if": "always",
    "copy": "nothing is copied",
    "goal_session": "none (llm(..., goal=True) then pauses the step)",
    "draft": "none (the output draft is empty)",
    "cap_grace_message": "none (the limit file's message is empty)",
    "retry_prompt": "none",
    "retry_previous": "none",
    "schema": "none",
    "valid": "none (every reply holds)",
    "api_key": "none (the Codex login)",
    "api_url": f"{API_DEFAULT_URL} (with an api_key)",
    "api_header": "none",
    "work_mount": "none (the model's commands see the host's paths)",
    "cgroup_limits": "none (the machine's CPUs, memory and processes)",
    "system_prompt": "none (Claude Code's own)",
}
# models.<base>.work_mount: one folder name under / that is none of these (the namespace keeps the
# host's own; /tmp is the episode's temp folder there, /codex-home its Codex home).
WORK_MOUNT_REFUSED = ("bin", "boot", "dev", "etc", "home", "lib", "lib32", "lib64", "libx32",
                      "opt", "proc", "root", "run", "sbin", "srv", "sys", "tmp", "usr", "var",
                      "codex-home")


def work_mount_problem(value):
    """What is wrong with a models.<base>.work_mount value, in words, or None (cli_episode uses it
    too): one folder under / (/work), so that the namespace makes it on its own root, never inside
    a folder of the host's."""
    if not isinstance(value, str) or not re.fullmatch(r"/[A-Za-z0-9_][A-Za-z0-9_.-]*", value):
        return "it must be one folder under /, e.g. /work"
    if value[1:] in WORK_MOUNT_REFUSED:
        return f"{value} is a system folder"
    return None


# models.<base>.cgroup_limits: what each limit may be (a number > 0; pids a whole number).
CGROUP_LIMITS = ("cpus", "memory_gib", "pids")


def cgroup_limits_problem(value):
    """What is wrong with a models.<base>.cgroup_limits value, in words, or None (cli_episode
    uses it too): a mapping of at least one of CGROUP_LIMITS to a number above 0 (pids a whole
    number, memory_gib at least 1/64, cpus at least 0.01)."""
    if not isinstance(value, dict) or not value:
        return "it must map cpus, memory_gib and pids to their limits, e.g. {cpus: 4, memory_gib: 12, pids: 768}"
    for key, limit in value.items():
        if key not in CGROUP_LIMITS:
            return f"{key} is not a limit (cpus, memory_gib or pids)"
        if isinstance(limit, bool) or not isinstance(limit, (int, float)) or not limit > 0 \
                or limit == float("inf"):
            return f"{key} must be a number above 0"
        if key == "pids" and not isinstance(limit, int):
            return "pids must be a whole number"
        if key == "memory_gib" and limit < 1 / 64:
            return "memory_gib must be at least 1/64 (16 MiB)"
        if key == "cpus" and limit < 0.01:
            return "cpus must be at least 0.01"
    return None
GOAL_SESSION_KEYS = ("long_prompt_objective", "resume", "resume_long_prompt", "continue")
RETRY_PREVIOUS_KEYS = ("when_empty", "max_chars", "cut")
# What run.py fills in an ask step's lost_prompt besides the step's values: the prompt as a first
# session gets it, and the call folders of the earlier sessions (steps.lost_text).
LOST_FILLED = ("prompt", "calls")
# What run.py fills in an ask step's incomplete_prompt besides the step's values: the must_exist
# paths that are missing (steps.unfinished_text).
INCOMPLETE_FILLED = ("missing",)
# What run.py fills in an ask step's environment_prompt besides the step's values: the session's
# temp folder (steps.with_environment).
ENVIRONMENT_FILLED = ("temp",)
# The limits of one harness run (a run_harness step's `limits`); 0 = none. There is no limit on
# the number of calls (the user's decision of 2026-10-07). cap_grace_seconds: a codex-cli-v1
# harness at its token cap gets that long (at most its time left) to give its answer, told by the
# limit file (MH_LIMIT_FILE) with the step's cap_grace_message (cli_episode.CliEpisode.reach_cap).
LIMIT_KEYS = {"problem_timeout_seconds": 0, "problem_token_limit": 0, "max_parallel_calls": 2,
              "cap_grace_seconds": 0}
# What the runner fills in a run_harness step's cap_grace_message (a benchmark's names): the grace
# in minutes and its deadline (UTC).
GRACE_FILLED = ("cost_limit_grace_minutes", "cost_limit_deadline_at")
RUNNER_KEYS = {
    "sandbox": True,
    # true: a codex-cli-v1 harness's Codex CLI in an outer `codex sandbox` too (no model shell)
    "cli_transport_sandbox": False,
    "retries": {"waits_seconds": [30, 60, 120, 300], "give_up_after_seconds": 900,
                "silent_start_seconds": 120, "pause_grace_seconds": 90},
    "goal_sessions": {"objective_max_chars": 3900, "idle_restart_seconds": 120},
    "copy_limit_mb": 20,
    # A codex-cli-v1 run whose model request fails (the provider's or the network's failure, a
    # Codex reconnect included) is stopped at once and run again from scratch (steps.run_harness);
    # false: the harness sees the failure and handles it. After max_model_failure_restarts
    # restarts for another reason than a busy backend (a 429, the model at capacity, ...: those
    # never count) the run is discarded; null: no limit (the user's choice, 2026-10-25).
    "restart_on_model_failure": True,
    "max_model_failure_restarts": None,
    # A for_each step whose items run a harness with a Codex base model starts `start` items at
    # once, allows `step` more every `step_seconds` without a backend-busy failure up to its
    # `parallel`, and halves what it allows at such a failure, starting nothing until a probe
    # (one tiny request with the base model) succeeds: the first after `probe_seconds`, then with
    # a wait that doubles up to 10 minutes (throttle.py). Off: the fixed `parallel`.
    # on_busy step_back (the user's rule, 2026-10-28) instead: a busy backend takes back what the
    # last growth added and stops the growth for hold_seconds; no probe, no hold on starts.
    # brake_on any: every failed model request does so too; min_available_gib: no growth while the
    # machine's available memory is below it (0: off).
    "adaptive_parallel": {"enabled": False, "start": 4, "step": 2, "step_seconds": 60,
                          "probe_seconds": 60, "on_busy": "halve", "hold_seconds": 3600,
                          "brake_on": "busy", "min_available_gib": 0},
    "claude_env": {},
    "codex_settings": {},
    # for the models with sub_agents: true (run.py adds agents.default_subagent_reasoning_effort)
    "codex_sub_agents": {"agents.enabled": True, "features.multi_agent_v2.enabled": True},
    "network_sites": [],
    # The program steps (program.py): the read-only folders a build and a run see, whose bin/
    # goes first on PATH (the toolchain); the cores runs are pinned to, one run per core (auto:
    # every core but the first two); the profiler of a profiled run (auto: perf when the kernel
    # allows it, else gperftools; perf, gperftools or none); its samples per second of CPU time;
    # where a run's working folder is made (a local disk); how much of an output is kept; the
    # largest file a program may write (GiB; 0: no limit); the clock a run's core must reach
    # before the run starts (auto: until it has risen above the core's base clock and stopped
    # rising; a number of MHz; 0: no warm-up) and the longest the warm-up may take (seconds).
    "program": {"tool_roots": [], "cpus": "auto", "profiler": "auto", "profile_frequency": 1000,
                "scratch": "/tmp", "keep_output_bytes": 4096, "max_output_gib": 0,
                "warmup_mhz": "auto", "warmup_seconds": 1,
                # machine.py: hold timed runs while everything else on the machine keeps more
                # than hold_above_cores busy (0: no watch)
                "machine_watch": {"hold_above_cores": 0, "window_seconds": 30,
                                  "calm_seconds": 60, "reruns": 3}},
    "repository_readable": [],
    "never_readable": [],
}
# The outputs of each kind of step (a for_each outputs its summary, a compute step its names, an
# ask step with a schema also the schema's fields). Formulas read them as <step>.<output>.
OUTPUTS = {
    "copy": ("folder", "from", "files"),
    "run_harness": ("status", "output", "calls", "seconds", "paused_seconds", "waits", "tokens",
                    "memory_peak_mb", "memory", "usage", "limit", "limit_value", "used", "error",
                    "folder", "draft", "profile", "grace", "model_failures", "restarts",
                    "busy_restarts", "other_restarts", "restart_reasons", "wasted_tokens",
                    "wasted_seconds"),
    "build": ("status", "folder", "seconds", "error", "log"),
    "run_program": ("status", "correct", "verdict", "seconds", "user_seconds", "sys_seconds",
                    "cpu_seconds", "max_rss_mb", "exit_code", "signal", "cpus_exceeded", "cores",
                    "processes", "report", "report_error", "error", "folder", "profile"),
    "ask": ("text", "attempts", "failed_attempts", "workspace", "folder", "calls", "session",
            "model", "effort"),
    "choose": ("round", "folder", "files", "ranking"),
    "trash": ("moved", "trash_name", "in_trash"),
}
ITEM_FIELDS = ("id", "file", "sha256", "text")  # an item of problems_in(...)
# Item lists made with repeat() or assign() have fields of their own (base, rep, and whatever
# assign sets): when an items formula calls one of them, the names check lets any field through.
OPEN_ITEM_CALLS = ("repeat(", "assign(")
# The fields of a step that hold formulas (README.md, "Formulas"); lists and mappings of them too.
FORMULA_FIELDS = ("if", "items", "from", "harness", "problem", "limits", "workspace", "folder",
                  "program", "input", "check", "profile", "cpus", "timeout_seconds", "move_aside_if",
                  "prompt", "continue_prompt", "lost_prompt", "incomplete_prompt",
                  "environment_prompt", "schema", "retry_prompt", "draft", "cap_grace_message")
FORMULA_LISTS = ("reads", "writes", "must_exist")
FORMULA_MAPS = ("values", "let", "set", "compute", "save", "index", "carry")
# An ask step's formulas that are worked out on each answer, with `reply` (its text) besides the
# step's names: `valid` (steps.ask_until_answered).
REPLY_FORMULAS = ("valid",)


# ==================================================================================================
# Errors, warnings and missing values
# ==================================================================================================
class ParseError(Exception):
    """The file cannot be read as YAML (or is not a mapping): the one error load() raises."""

    def __init__(self, path, line, column, message):
        self.path, self.line, self.column, self.message = str(path), line, column, message
        where = self.path + ("" if line is None else f":{line}:{column}")
        super().__init__(f"{where}: {message}")


class Note(NamedTuple):
    """A warning about the file: what looks wrong, the dotted path of the value, and its line."""

    text: str
    where: str = ""
    line: Optional[int] = None


class Missing:
    """A value the file does not give in a usable form: a text whose file cannot be read, a folder
    that is not set, a flow variable whose formula fails. A formula that reads it raises
    FormulaError with the reason, so the step that needs it pauses with that reason."""

    def __init__(self, reason):
        self.reason = reason

    def __repr__(self):
        return f"Missing({self.reason!r})"


# ==================================================================================================
# Reading the file
# ==================================================================================================
class Workflow:
    """A workflow file as load() read it.

    path       the file, resolved (relative paths in it are relative to path.parent)
    given      the file as it was named (made absolute, links not followed)
    text, data the file's text and its parsed values, as written (texts' {file: ...} included)
    sections   every section; folders resolved to absolute paths (texts), texts read from their
               files, the first word of a model's command resolved when it is a relative path
    folders    name -> Path of every folder that is set; models, texts, runner, flows, steps
    text_files name -> the file (resolved) of every text given as {file: ...}
    notes      the warnings found while reading (check() adds the others)
    """

    def __init__(self, path, given, text, root, data, sections, text_files, notes):
        self.path, self.given, self.text, self.data = path, given, text, data
        self.sections, self.text_files, self.notes = sections, text_files, notes
        self._root = root
        folders = sections.get("folders") if isinstance(sections.get("folders"), dict) else {}
        self.folders = {name: Path(value) for name, value in folders.items()
                        if isinstance(value, str)}
        models = sections.get("models")
        self.models = models if isinstance(models, dict) else {}
        texts = sections.get("texts") if isinstance(sections.get("texts"), dict) else {}
        self.texts = {name: value for name, value in texts.items() if isinstance(value, str)}
        runner = sections.get("runner")
        self.runner = runner if isinstance(runner, dict) else {}
        self.flows = data.get("flows") if isinstance(data.get("flows"), dict) else {}
        self.steps = data.get("steps") if isinstance(data.get("steps"), dict) else {}

    def line(self, dotted):
        """The line (from 1) where the value at a dotted path is written, or None."""
        key, value = find_node(self._root, dotted)
        node = key if key is not None else value
        return None if node is None else node.start_mark.line + 1

    def near_line(self, dotted):
        """The line of a dotted path, or of the nearest enclosing value that is written."""
        parts = dotted.split(".") if dotted else []
        while parts:
            found = self.line(".".join(parts))
            if found is not None:
                return found
            parts.pop()
        return None

    def node(self, dotted):
        """The YAML node of the value at a dotted path, or None (for outline and yamledit)."""
        return find_node(self._root, dotted)[1]

    def step(self, name):
        """A step by name: "evaluation", or an inner step of a for_each by its id,
        "evaluation.judge". KeyError when there is none."""
        first, _, rest = name.partition(".")
        step = self.steps[first]
        while rest:
            inner, _, rest = rest.partition(".")
            found = [item for item in (step.get("do") or []) if isinstance(item, dict)
                     and item.get("id") == inner]
            if not found:
                raise KeyError(name)
            step = found[0]
        return step


def load(path, text=None):
    """Read a workflow file: (Workflow, notes). With `text`, that text is read as the file at `path`
    (a preview of an edit); the texts it names in files are read from disk either way.

    ParseError is the only error: the file cannot be read, is not YAML, or is not a mapping. Every
    other problem is a Note (here: keys written twice, YAML 1.1 words such as `on`, text files that
    cannot be read; check() finds the rest), and a value that cannot be used is Missing."""
    given = Path(os.path.abspath(str(path)))
    resolved = given.resolve()
    if text is None:
        try:
            text = resolved.read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError) as error:
            raise ParseError(given, None, None, f"cannot read the file: {error}") from None
    root, data = compose(text, given)
    if not isinstance(data, dict):
        raise ParseError(given, 1, 1, "the file must be a mapping: version, folders, models, "
                         "flows, steps, texts, runner, ...")
    notes = []
    duplicate_keys(root, "", notes)
    yes_and_no(root, "", notes)
    base = resolved.parent
    sections, text_files = {}, {}
    for key, value in data.items():
        if isinstance(key, str) and key not in STRUCTURE:
            sections[key] = value
    if isinstance(data.get("folders"), dict):
        sections["folders"] = {name: folder_path(base, value, name)
                               for name, value in data["folders"].items()}
    if isinstance(data.get("models"), dict):
        sections["models"] = {name: model_entry(base, entry)
                              for name, entry in data["models"].items()}
    if isinstance(data.get("texts"), dict):
        texts = {}
        for name, value in data["texts"].items():
            if isinstance(value, dict) and set(value) == {"file"} \
                    and isinstance(value["file"], str):
                file = text_file(base, value["file"])
                text_files[name] = file
                texts[name] = read_text_file(file, value["file"], name, notes, root)
            elif isinstance(value, str):
                texts[name] = value
            else:
                texts[name] = Missing(f"texts.{name} must be a text or {{file: <path>}}")
        sections["texts"] = texts
    workflow = Workflow(resolved, given, text, root, data, sections, text_files, notes)
    return workflow, notes


def compose(text, path="<text>"):
    """(root node, data) of a YAML text, with PyYAML's safe constructors. ParseError if it is not
    YAML. The nodes know where each value is written (start_mark, end_mark)."""
    loader = None
    try:
        loader = yaml.SafeLoader(text)  # it may already refuse a character it cannot read
        root = loader.get_single_node()
        data = loader.construct_document(root) if root is not None else None
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark or error.context_mark
        message = error.problem or str(error)
        if error.context:
            message = f"{message} ({error.context})"
        if mark is None:
            raise ParseError(path, None, None, message) from None
        raise ParseError(path, mark.line + 1, mark.column + 1, message) from None
    except yaml.reader.ReaderError as error:
        index = error.position
        line = text.count("\n", 0, index) + 1
        column = index - (text.rfind("\n", 0, index) + 1) + 1
        raise ParseError(path, line, column, str(error).splitlines()[0]) from None
    except yaml.YAMLError as error:
        raise ParseError(path, None, None, str(error)) from None
    finally:
        if loader is not None:
            loader.dispose()
    return root, data


def folder_path(base, value, name):
    """A folder of `folders`: the absolute, resolved path as a text, or Missing when not set."""
    if not isinstance(value, str) or not value.strip():
        return Missing(f"folders.{name} is not set: write the path of a folder")
    return str((base / os.path.expanduser(value)).resolve())


def model_entry(base, entry):
    """A copy of a model entry whose command's first word, a path relative to the file's folder
    (it holds a /), is made absolute (links are not followed: a virtual environment's python is a
    link that must stay as named)."""
    if not isinstance(entry, dict):
        return entry
    entry = dict(entry)
    if entry.get("backend") == "codex" and isinstance(entry.get("model"), str):
        for key, value in MODEL_PRICES.get(entry.get("model"), {}).items():
            entry.setdefault(key, value)
    command = entry.get("command")
    if isinstance(command, list) and command and isinstance(command[0], str):
        first = os.path.expanduser(command[0])
        if ("/" in first or "\\" in first) and not os.path.isabs(first):
            entry["command"] = [os.path.normpath(str(base / first))] + list(command[1:])
    key = entry.get("api_key")
    if isinstance(key, str) and key.strip().startswith(API_KEY_FILE):
        # api_key: file:PATH, relative to the file's folder like a folder (the key is read when a
        # call starts, never here)
        written = os.path.expanduser(key.strip()[len(API_KEY_FILE):].strip())
        if written:
            entry["api_key"] = API_KEY_FILE + os.path.normpath(str(base / written))
    return entry


def text_file(base, name):
    """The file a text names ({file: ...}): relative to the workflow file's folder, resolved."""
    return (base / os.path.expanduser(name)).resolve()


def read_text_file(file, written, name, notes, root):
    """A text file's text exactly as stored (UTF-8; nothing changed), or Missing with a Note."""
    try:
        return file.read_bytes().decode("utf-8")
    except (OSError, UnicodeDecodeError) as error:
        reason = error.strerror if isinstance(error, OSError) and error.strerror else str(error)
        text = (f"texts.{name}: the file {written} ({file}) cannot be read ({reason}): a step "
                "that sends this text will pause")
        key, _ = find_node(root, f"texts.{name}")
        notes.append(Note(text, f"texts.{name}", None if key is None else key.start_mark.line + 1))
        return Missing(text)


# --- The YAML node tree: finding a value by its dotted path ---------------------------------------
def key_text(node):
    """The text of a mapping key as written, or None for a key that is not a plain value."""
    return node.value if isinstance(node, yaml.ScalarNode) else None


def find_node(root, dotted):
    """(key node, value node) of the value at a dotted path, or (None, None).

    Each part names a key of a mapping (a key may hold dots itself: in runner.codex_settings the
    path `runner.codex_settings.agents.enabled` finds the key `agents.enabled`; the longest key
    that fits wins), or an item of a list by its position (from 0) or by its `id` (an inner step:
    `steps.evaluation.do.judge`). The empty path is the whole file (key None)."""
    if root is None:
        return None, None
    parts = dotted.split(".") if dotted else []
    key, node, index = None, root, 0
    while index < len(parts):
        if isinstance(node, yaml.MappingNode):
            found = None
            for end in range(len(parts), index, -1):
                wanted = ".".join(parts[index:end])
                for key_node, value_node in node.value:  # the later of two equal keys wins
                    if key_text(key_node) == wanted:
                        found = (key_node, value_node, end)
                if found:
                    break
            if not found:
                return None, None
            key, node, index = found
        elif isinstance(node, yaml.SequenceNode):
            part, item = parts[index], None
            if part.isdigit() and int(part) < len(node.value):
                item = node.value[int(part)]
            else:
                for candidate in node.value:
                    if isinstance(candidate, yaml.MappingNode) and any(
                        key_text(k) == "id" and isinstance(v, yaml.ScalarNode) and v.value == part
                        for k, v in candidate.value
                    ):
                        item = candidate
            if item is None:
                return None, None
            key, node, index = None, item, index + 1
        else:
            return None, None
    return key, node


def child_path(parent, part):
    return f"{parent}.{part}" if parent else str(part)


def item_part(node, position):
    """How a dotted path names an item of a list: its id when it is a mapping with one."""
    if isinstance(node, yaml.MappingNode):
        for key_node, value_node in node.value:
            if key_text(key_node) == "id" and isinstance(value_node, yaml.ScalarNode):
                return value_node.value
    return str(position)


def walk_nodes(node, where=""):
    """Every (dotted path, key node, value node) below a node, in file order."""
    if isinstance(node, yaml.MappingNode):
        for key_node, value_node in node.value:
            name = key_text(key_node)
            if name is None:
                continue
            path = child_path(where, name)
            yield path, key_node, value_node
            yield from walk_nodes(value_node, path)
    elif isinstance(node, yaml.SequenceNode):
        for position, item in enumerate(node.value):
            path = child_path(where, item_part(item, position))
            yield path, None, item
            yield from walk_nodes(item, path)


def duplicate_keys(node, where, notes):
    """A key written twice in one mapping: PyYAML keeps the later value; say so."""
    for path, _, value in [(where, None, node)] + list(walk_nodes(node, where)):
        if not isinstance(value, yaml.MappingNode):
            continue
        seen = {}
        for key_node, _ in value.value:
            name = key_text(key_node)
            if name is None:
                continue
            if name in seen:
                notes.append(Note(
                    f"{child_path(path, name)} is written twice (lines {seen[name]} and "
                    f"{key_node.start_mark.line + 1}): the later one is used",
                    child_path(path, name), key_node.start_mark.line + 1))
            seen[name] = key_node.start_mark.line + 1


def yes_and_no(root, where, notes):
    """YAML 1.1 reads the plain words yes, no, on and off as true and false."""
    for path, key_node, value_node in walk_nodes(root, where):
        for node in (key_node, value_node):
            if (isinstance(node, yaml.ScalarNode) and node.style is None
                    and node.tag == "tag:yaml.org,2002:bool"
                    and node.value.lower() in ("yes", "no", "on", "off")):
                meaning = "true" if node.value.lower() in ("yes", "on") else "false"
                notes.append(Note(
                    f"`{node.value}` reads as {meaning} (YAML 1.1): write {meaning}, or quote the "
                    "word if you mean it", path, node.start_mark.line + 1))


# ==================================================================================================
# Checking the file: every warning (none of them stops anything)
# ==================================================================================================
def check(workflow):
    """Every warning about the file besides those load() returned: the sections, folders, models,
    runner settings, flows (with a dry walk of each) and steps; texts and their placeholders; and
    the names check: every formula is in the language, every name it reads exists where it is
    read, and every <step>.<output> is an output of that step. Nothing here stops anything."""
    notes = []

    def warn(text, where):
        notes.append(Note(text, where, workflow.near_line(where)))

    check_top(workflow, warn)
    check_folders(workflow, warn)
    check_models(workflow, warn)
    check_runner(workflow, warn)
    check_flows(workflow, warn, notes)
    check_steps(workflow, warn)
    check_names(workflow, warn)
    return notes


def is_name(value, names):
    """True when a value written as a name (a node, a step, a model) is one of `names`."""
    return isinstance(value, str) and value in names


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def is_text_list(value):
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def kind_of(value):
    """A value's kind in plain words, for warnings."""
    if value is None:
        return "none"
    if isinstance(value, bool):
        return "true/false"
    if isinstance(value, (int, float)):
        return "a number"
    if isinstance(value, str):
        return "a text"
    if isinstance(value, list):
        return "a list"
    if isinstance(value, dict):
        return "a mapping"
    return type(value).__name__


def check_keys(value, known, where, warn, what):
    """Unknown keys (ignored) and missing required ones (a step that needs them pauses)."""
    for key in value:
        if key not in known:
            warn(f"{child_path(where, key)} is not a setting of {what}: ignored",
                 child_path(where, key))
    for key, default in known.items():
        if default is REQUIRED and key not in value:
            warn(f"{child_path(where, key)} is missing: {what} needs it (a step that needs it "
                 "pauses)", where)


def check_top(workflow, warn):
    data = workflow.data
    if data.get("version") != VERSION:
        shown = "not set" if "version" not in data else repr(data.get("version"))
        warn(f"version is {shown}: this runner reads version {VERSION} files", "version")
    for key in ("flows", "steps"):
        if key not in data:
            warn(f"{key} is missing: the file has no {key}", "")
        elif not isinstance(data[key], dict):
            warn(f"{key} must be a mapping, not {kind_of(data[key])}", key)
    for key in data:
        if not isinstance(key, str):
            warn(f"the top-level key {key!r} is not a name: ignored", "")
    for name in ENGINE_SECTIONS:
        if name in data and not isinstance(data[name], dict):
            warn(f"{name} must be a mapping, not {kind_of(data[name])}", name)
    texts = data.get("texts") if isinstance(data.get("texts"), dict) else {}
    for name, value in texts.items():
        if not (isinstance(value, str) or (isinstance(value, dict) and set(value) == {"file"}
                                           and isinstance(value["file"], str))):
            warn(f"texts.{name} must be a text or {{file: <path>}}, not {kind_of(value)}",
                 f"texts.{name}")
    read = names_read(workflow)
    for name in workflow.sections:
        if name not in ENGINE_SECTIONS and name not in read:
            warn(f"section `{name}` is not used by any formula: a typo?", name)
    texts_read = attributes_read(workflow, "texts")
    for name in texts:
        if name not in texts_read:
            warn(f"texts.{name} is not used by any step or formula: a typo?", f"texts.{name}")


def inside(path, folder):
    """True when `path` is `folder` or lies in it (Path.is_relative_to is Python 3.9)."""
    try:
        Path(path).relative_to(folder)
        return True
    except ValueError:
        return False


def check_folders(workflow, warn):
    folders = workflow.sections.get("folders")
    if "folders" not in workflow.data:
        warn("folders is missing: the steps that use a folder will pause", "")
        return
    if not isinstance(folders, dict):
        return
    usable = []
    for name, value in folders.items():
        where = f"folders.{name}"
        if isinstance(value, Missing):
            warn(f"{value.reason} (a step that uses it pauses)", where)
            continue
        path = Path(value)
        if path.exists() and not path.is_dir():
            warn(f"{where} is not a folder: {path}", where)
        if inside(REPOSITORY, path):
            warn(f"{where} ({path}) holds the runner's repository: keep the folders apart from "
                 "the runner", where)
        usable.append((name, path))
    for index, (name, path) in enumerate(usable):
        for other, other_path in usable[:index]:
            if path == other_path:
                warn(f"folders.{name} and folders.{other} are the same folder ({path})",
                     f"folders.{name}")
            elif inside(path, other_path) or inside(other_path, path):
                inner, outer = (name, other) if inside(path, other_path) else (other, name)
                warn(f"folders.{inner} is inside folders.{outer}: keep the folders separate",
                     f"folders.{name}")
    if workflow.runner.get("sandbox", True) is True:
        shared = (Path("/tmp").resolve(), Path("/private/tmp"))
        for name, path in usable:
            if any(inside(path, root) for root in shared):
                warn(f"folders.{name} ({path}) is under /tmp, which every program of this machine "
                     "shares (and the sessions' shells may not read): keep the folders under your "
                     "home folder", f"folders.{name}")


def used_models(workflow):
    """model name -> the steps that use it (an ask's model, a run_harness's models)."""
    used = {}
    for where, step in every_step(workflow):
        if step.get("kind") == "ask" and isinstance(step.get("model"), str):
            used.setdefault(step["model"], []).append(where)
        if step.get("kind") == "run_harness" and isinstance(step.get("models"), list):
            for name in step["models"]:
                if isinstance(name, str):
                    used.setdefault(name, []).append(where)
    return used


def every_step(workflow):
    """(dotted path, step) of every step, inner steps of a for_each included, in file order."""
    found = []
    for name, step in workflow.steps.items():
        if not isinstance(step, dict):
            continue
        found.append((f"steps.{name}", step))
        if step.get("kind") == "for_each" and isinstance(step.get("do"), list):
            for position, inner in enumerate(step["do"]):
                if isinstance(inner, dict):
                    part = inner.get("id") if isinstance(inner.get("id"), str) else str(position)
                    found.append((f"steps.{name}.do.{part}", inner))
    return found


def flow_notes(workflow, flow, notes):
    """The notes that a start of `flow` keeps in its records (warnings.jsonl): those about the
    flow itself, the steps its nodes name (inner steps included) and the models those steps
    call, and those about the rest of the file that are about no flow, step or model (folders,
    texts, runner, ...). The notes about another flow, or about a step or a model that only
    another flow uses, are left out; `run.py check` lists every note."""
    spec = workflow.flows.get(flow)
    nodes = spec.get("nodes") if isinstance(spec, dict) else None
    steps = set()
    for node in (nodes.values() if isinstance(nodes, dict) else ()):
        if isinstance(node, dict) and isinstance(node.get("steps"), list):
            steps.update(name for name in node["steps"] if isinstance(name, str))
    models = {name for name, places in used_models(workflow).items()
              if any(place.split(".")[1] in steps for place in places)}
    kept = []
    for note in notes:
        section, _, rest = (getattr(note, "where", "") or "").partition(".")
        name = rest.split(".")[0]
        if rest and ((section == "flows" and name != flow)
                     or (section == "steps" and name not in steps)
                     or (section == "models" and name not in models)):
            continue
        kept.append(note)
    return kept


def check_models(workflow, warn):
    models = workflow.data.get("models")
    if not isinstance(models, dict):
        if "models" not in workflow.data:
            warn("models is missing: no step can call a model", "")
        return
    used = used_models(workflow)
    priced = set()
    for _, step in every_step(workflow):
        if step.get("kind") == "run_harness" and isinstance(step.get("models"), list):
            priced.update(name for name in step["models"] if isinstance(name, str))
    for name, entry in models.items():
        where = f"models.{name}"
        if not isinstance(entry, dict):
            warn(f"{where} must be a mapping of settings, not {kind_of(entry)}", where)
            continue
        check_model(workflow, warn, name, entry, name in used, name in priced)
    for name, places in used.items():
        if name not in models:
            for place in places:
                warn(f"{place} names the model `{name}`, which is not under models: the step will "
                     "pause", place)


def efforts_of(backend):
    """The efforts the CLI of a backend takes (BACKEND_EFFORTS); for a backend that is not one,
    Codex's, which hold Claude Code's."""
    return BACKEND_EFFORTS.get(backend if isinstance(backend, str) else "codex",
                               BACKEND_EFFORTS["codex"])


def check_model(workflow, warn, name, entry, used, priced):
    where = f"models.{name}"
    for key in entry:
        if key not in MODEL_KEYS:
            warn(f"{where}.{key} is not a setting of a model: ignored", f"{where}.{key}")
    backend = entry.get("backend")
    if backend not in BACKENDS:
        shown = "missing" if "backend" not in entry else f"{backend!r}"
        warn(f"{where}.backend is {shown}: write codex or claude", where)
    for key, only in ONLY_FOR.items():
        if key in entry and backend in BACKENDS and backend != only:
            if key == "sub_agents":
                warn(f"{where}.sub_agents applies only to Codex; Claude Code's sub-agents are "
                     "ultracode", f"{where}.sub_agents")
                continue
            words = "Codex" if only == "codex" else "Claude Code"
            warn(f"{where}.{key} applies only to {words}: ignored", f"{where}.{key}")
    command = entry.get("command")
    if "command" not in entry:
        warn(f"{where}.command is missing: write the program, e.g. [{backend or 'codex'}]", where)
    elif not is_text_list(command) or not command:
        warn(f"{where}.command must be a list of words, e.g. [codex]", f"{where}.command")
    elif used and shutil.which(workflow.models[name]["command"][0]) is None:
        warn(f"{where}.command: `{command[0]}` is not found (not on PATH): the steps that use "
             "this model will pause", f"{where}.command")
    for key in ("model", "effort"):
        value = entry.get(key)
        if not isinstance(value, str) or not value.strip():
            if used or key not in entry:
                shown = "missing" if key not in entry else "empty"
                warn(f"{where}.{key} is {shown}: a step that uses this model will pause",
                     child_path(where, key) if key in entry else where)
        elif key == "effort" and value not in efforts_of(backend):
            if backend == "claude":
                why = "; ultra is for Codex models" if value == "ultra" else ""
                warn(f"{where}.effort `{value}` is not an effort of Claude Code (Claude Code "
                     f"accepts {', '.join(EFFORTS)}{why}): the CLI gets it as written",
                     f"{where}.effort")
            else:
                warn(f"{where}.effort `{value}` is not one of {', '.join(efforts_of(backend))}: "
                     "the CLI gets it as written", f"{where}.effort")
    if "fast" in entry and not isinstance(entry["fast"], bool):
        warn(f"{where}.fast must be true or false: it counts as false", f"{where}.fast")
    if backend == "codex":
        check_sub_agents(workflow, warn, where, entry)
        if "call_options" in entry:
            check_call_options(warn, where, entry, priced)
        if "fixed_settings" in entry:
            check_fixed_settings(warn, where, entry, priced)
    allowed = SUMMARIES.get(backend if isinstance(backend, str) else "codex", SUMMARIES["codex"])
    if "reasoning_summary" in entry and entry["reasoning_summary"] not in allowed:
        warn(f"{where}.reasoning_summary must be one of {', '.join(allowed)}",
             f"{where}.reasoning_summary")
    if "timeout_seconds" in entry and not (is_number(entry["timeout_seconds"])
                                           and entry["timeout_seconds"] >= 0):
        warn(f"{where}.timeout_seconds must be a number of seconds (0 = no limit)",
             f"{where}.timeout_seconds")
    if entry.get("web_search") not in WEB_SEARCH:
        shown = "missing" if "web_search" not in entry else repr(entry.get("web_search"))
        warn(f"{where}.web_search is {shown}: write live or disabled",
             f"{where}.web_search" if "web_search" in entry else where)
    env = entry.get("env", {})
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                            for k, v in env.items()):
        warn(f"{where}.env must map names to texts (quote numbers: \"0\")", f"{where}.env")
    shell_env = entry.get("shell_env", {})
    if not isinstance(shell_env, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                  for k, v in shell_env.items()):
        warn(f"{where}.shell_env must map names to texts (quote numbers: \"0\")",
             f"{where}.shell_env")
    else:
        for variable in shell_env:
            if re.search(r"KEY|SECRET|TOKEN|PASSWORD|CREDENTIAL", variable, re.IGNORECASE):
                warn(f"{where}.shell_env.{variable} looks like a secret: the model's commands get "
                     "it, and the records keep it (the CLI's command line)",
                     f"{where}.shell_env.{variable}")
    roots = entry.get("tool_roots", [])
    if not is_text_list(roots):
        warn(f"{where}.tool_roots must be a list of folders", f"{where}.tool_roots")
    else:
        for root in roots:
            folder = Path(os.path.expanduser(root))
            if not folder.is_absolute() or not folder.is_dir():
                warn(f"{where}.tool_roots: {root} is not an absolute folder that exists",
                     f"{where}.tool_roots")
    if entry.get("work_mount") is not None and backend == "codex":
        problem = work_mount_problem(entry["work_mount"])
        if problem is not None:
            warn(f"{where}.work_mount: {problem} (not a system folder): every codex-cli-v1 run "
                 "of this model fails as it starts", f"{where}.work_mount")
        elif shutil.which("bwrap") is None or sys.platform != "linux":
            warn(f"{where}.work_mount needs Linux and bubblewrap (bwrap on PATH): every "
                 "codex-cli-v1 run of this model fails as it starts", f"{where}.work_mount")
    if entry.get("cgroup_limits") is not None and backend == "codex":
        problem = cgroup_limits_problem(entry["cgroup_limits"])
        if problem is not None:
            warn(f"{where}.cgroup_limits: {problem}: every codex-cli-v1 run of this model fails as "
                 "it starts", f"{where}.cgroup_limits")
        elif shutil.which("systemd-run") is None or sys.platform != "linux":
            warn(f"{where}.cgroup_limits needs Linux and systemd-run (a systemd user manager): "
                 "every codex-cli-v1 run of this model fails as it starts", f"{where}.cgroup_limits")
    prompt = entry.get("system_prompt")
    if prompt is not None and backend == "claude" and (not isinstance(prompt, str)
                                                        or not prompt.strip()):
        warn(f"{where}.system_prompt must be a text (or none: Claude Code's own)",
             f"{where}.system_prompt")
    for key in ("tools", "shell", "ultracode", "stand_in"):
        if key in entry and not isinstance(entry[key], bool):
            warn(f"{where}.{key} must be true or false", f"{where}.{key}")
    if "windows_sandbox" in entry and entry["windows_sandbox"] not in ("unelevated", "elevated"):
        warn(f"{where}.windows_sandbox must be unelevated or elevated", f"{where}.windows_sandbox")
    if "compact_tokens" in entry and not (isinstance(entry["compact_tokens"], int)
                                          and not isinstance(entry["compact_tokens"], bool)
                                          and entry["compact_tokens"] >= 0):
        warn(f"{where}.compact_tokens must be a whole number >= 0", f"{where}.compact_tokens")
    if backend == "codex":
        check_api(warn, where, entry, workflow.models.get(name, entry))
    effective = workflow.models.get(name, entry)
    for key in PRICES:
        if key in effective and not (is_number(effective[key]) and effective[key] > 0):
            warn(f"{where}.{key} must be a number > 0", f"{where}.{key}")
        elif key not in effective and priced:
            warn(f"{where}.{key} is missing: no registered price for {entry.get('model')!r}; "
                 "set all four price_* values or register the model's prices before running", where)


def check_api(warn, where, entry, resolved):
    """A Codex model's API route (MODEL_KEYS api_key, api_url, api_header; runtime.api_route makes
    it when a call starts, and a value it cannot use blocks the call's step): what looks wrong, as
    warnings. A key written in the file itself is in every copy of the file, the run's records
    included (engine.take_snapshot): file:PATH keeps it out."""
    key = entry.get("api_key")
    given = [name for name in ("api_url", "api_header") if entry.get(name) not in (None, "")]
    provider = entry.get("provider")
    if provider not in (None, ""):
        if key not in (None, ""):
            warn(f"{where}.provider applies only without an api_key: ignored (the api_key's route "
                 "is used)", f"{where}.provider")
        elif not (isinstance(provider, str) and re.fullmatch(r"[A-Za-z0-9_-]+", provider)):
            warn(f"{where}.provider must be a Codex provider's name, e.g. openai (the Codex "
                 "login): a call of this model blocks its step", f"{where}.provider")
    if key in (None, ""):
        for name in given:
            warn(f"{where}.{name} applies only with an api_key: ignored (the Codex login is used)",
                 f"{where}.{name}")
        return
    if not isinstance(key, str):
        warn(f"{where}.api_key must be the key, or file:PATH (a file that holds it)",
             f"{where}.api_key")
        return
    written = resolved.get("api_key") if isinstance(resolved.get("api_key"), str) else key
    if written.strip().startswith(API_KEY_FILE):
        path = written.strip()[len(API_KEY_FILE):].strip()
        if not path:
            warn(f"{where}.api_key: file: names no file", f"{where}.api_key")
        elif not os.path.isfile(os.path.expanduser(path)):
            warn(f"{where}.api_key: the key file {path} is not found: a call of this model "
                 "blocks its step", f"{where}.api_key")
        else:
            try:
                with open(os.path.expanduser(path), encoding="utf-8") as stream:
                    content = stream.read().strip()
            except (OSError, UnicodeError):
                content = None
            if not content:
                warn(f"{where}.api_key: the key file {path} cannot be read or is empty: a call "
                     "of this model blocks its step", f"{where}.api_key")
            elif any(ch.isspace() for ch in content):
                warn(f"{where}.api_key: the key file {path} holds more than one word: a call of "
                     "this model blocks its step", f"{where}.api_key")
    else:
        warn(f"{where}.api_key is the key itself, written in this file: every copy of the file "
             "has it (the run's records keep one, and git if the file is tracked); file:PATH "
             "keeps it in a file of its own", f"{where}.api_key")
    url = entry.get("api_url")
    if url in (None, "") and entry.get("web_search", "live") != "disabled":
        warn(f"{where}.api_url is not set, so the calls go to {API_DEFAULT_URL}, which has no Codex "
             "standalone web search (<api_url>/v1/alpha/search, as CLIProxyAPI serves it): every web "
             "search of this model would fail; set its web_search: disabled or an api_url that serves "
             "it", f"{where}.api_key")
    if url not in (None, "") and not (isinstance(url, str)
                                      and re.fullmatch(r"https?://[^\s/?#]+(/[^\s?#]*)?", url.strip())):
        warn(f"{where}.api_url must be an http(s) URL, e.g. {API_DEFAULT_URL}: a call of this "
             "model blocks its step", f"{where}.api_url")
    header = entry.get("api_header")
    if header not in (None, ""):
        # as runtime.api_route: `Name: value` (a space after the colon), else a value of
        # X-CLIProxy-Source without ": "; no control character
        text = header.strip() if isinstance(header, str) else ""
        line = re.fullmatch(r"([A-Za-z0-9-]+):\s+(\S.*)", text)
        if (not text or any(ord(ch) < 32 or ord(ch) == 127 for ch in header)
                or (not line and (": " in header or text.endswith(":")))):
            warn(f"{where}.api_header must be `Name: value`, or a value of X-CLIProxy-Source: a "
                 "call of this model blocks its step", f"{where}.api_header")
        elif line and re.search(r"AUTH|KEY|TOKEN|SECRET|COOKIE|PASSWORD", line[1], re.IGNORECASE):
            warn(f"{where}.api_header {line[1]} looks like a credential: the records and the "
                 "judge's command line show the header; put the key in api_key",
                 f"{where}.api_header")


def check_sub_agents(workflow, warn, where, entry):
    """A Codex model's sub-agents (runtime.codex_sub_agents): `sub_agents` is true or false; the
    effort ultra without them is one agent at xhigh on the models whose ultra is xhigh (Codex
    0.160.0), below max; and with them, a file without runner.codex_sub_agents gives only the two
    switches and the sub-agents' effort (no delegation text: Codex's own text for the effort
    applies)."""
    value = entry.get("sub_agents", False)
    threads = entry.get("agent_threads", 1)
    if type(threads) is not int or threads < 1:
        warn(f"{where}.agent_threads must be a positive integer (root included)",
             f"{where}.agent_threads")
    if not isinstance(value, bool):
        warn(f"{where}.sub_agents must be true or false: it counts as false",
             f"{where}.sub_agents")
    if entry.get("effort") == "ultra" and value is not True:
        warn(f"{where}.effort ultra with sub_agents off: Codex sends xhigh for gpt-6.1-sol and "
             "gpt-6-astra (one agent, below max); for the most reasoning per agent use max; for "
             "delegation set sub_agents: true", f"{where}.effort")
    runner = workflow.data.get("runner")
    if value is True and not (isinstance(runner, dict) and "codex_sub_agents" in runner):
        warn(f"runner.codex_sub_agents is missing: {where} gets only agents.enabled=true and "
             "features.multi_agent_v2.enabled=true; Codex's own mode text then applies (at max "
             "and xhigh it tells the model not to delegate unless asked)", f"{where}.sub_agents")


def yaml_word(value):
    """A value as the workflow file writes it: true, false, a word, a number."""
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def same_value(value, allowed):
    """Whether value is one of `allowed` with its type too (true is not 1, "1" is not 1)."""
    return any(value == item and type(value) is type(item) for item in allowed)


def whole_number(value):
    return isinstance(value, int) and not isinstance(value, bool)


def check_fixed_settings(warn, where, entry, priced):
    """A Codex base model's fixed_settings: a mapping of dotted Codex settings to plain values (a
    text, true or false, or a whole number). A finding is a warning; which settings a harness
    could give at all, and so may be fixed, cli_policy decides when a harness run starts (one it
    does not take fails that run's start). Only a run_harness step's base model reads them."""
    path = f"{where}.fixed_settings"
    given = entry.get("fixed_settings")
    if not isinstance(given, dict):
        warn(f"{path} must map Codex settings to their values, e.g. web_search: disabled", path)
        return
    if not priced:
        warn(f"{path}: {where} is not a base model of any run_harness step, so no harness call "
             "gets it: ignored", path)
        return
    flat = {}
    pending = [("", given)]
    while pending:
        prefix, table = pending.pop()
        for key, value in table.items():
            name = f"{prefix}{key}"
            if not isinstance(key, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.-]*", key):
                warn(f"{path}: {key!r} is not a Codex setting's name", path)
            elif isinstance(value, dict) and value:
                pending.append((name + ".", value))
            elif isinstance(value, (dict, list)) or value is None or isinstance(value, float):
                warn(f"{path}.{name} must be a text, true or false, or a whole number", path)
            else:
                flat[name] = value
    if "web_search" in flat and "web_search" in entry and flat["web_search"] != entry["web_search"]:
        warn(f"{path}.web_search ({flat['web_search']}) differs from {where}.web_search "
             f"({entry['web_search']}): every codex-cli-v1 harness call gets the fixed one", path)


def check_call_options(warn, where, entry, priced):
    """A Codex model's call_options: what a harness may set per call (llm(..., codex={...})).
    Every finding is a warning, and what it names is not offered (runtime.offered_options leaves
    it out; a range beyond the hard bounds is held to them): a call_options that is not a
    mapping; an option that is not one of CALL_OPTIONS (NOT_OFFERED says why some never are); a
    spec that is not the option's kind (a list of values, {min, max} of whole numbers, or text); a
    value the option cannot take (effort ultra among them); a range beyond the hard bounds, or
    empty; web_search more open than the model's own; shell true on a model without tools; and an
    offer on a model that no run_harness step lists."""
    path = f"{where}.call_options"
    offer = entry.get("call_options")
    if not isinstance(offer, dict):
        warn(f"{path} must be a mapping of option: what a harness may give: nothing is offered",
             path)
        return
    if offer and not priced:
        warn(f"{path}: {where} is not a base model of any run_harness step, so no harness calls it",
             path)
    own = entry.get("web_search", "live")
    for name, spec in offer.items():
        place = f"{path}.{name}"
        if name not in CALL_OPTIONS:
            why = NOT_OFFERED.get(name, f"the options are {', '.join(CALL_OPTIONS)}")
            warn(f"{place} is not an option of llm(..., codex=...) ({why}): ignored", place)
            continue
        _, kind, allowed = CALL_OPTIONS[name]
        if kind == "choice":
            if not isinstance(spec, list) or not spec:
                warn(f"{place} must be a list of the values a harness may give (of "
                     f"{', '.join(yaml_word(v) for v in allowed)}): not offered", place)
                continue
            for value in spec:
                if not same_value(value, allowed):
                    extra = " (ultra is never offered)" if value == "ultra" else ""
                    warn(f"{place}: {yaml_word(value)} is not one of "
                         f"{', '.join(yaml_word(v) for v in allowed)}{extra}: not offered", place)
                elif name == "web_search" and WEB_SEARCH_RANK[value] > WEB_SEARCH_RANK.get(own, 0):
                    warn(f"{place}: {value} is more open than {where}.web_search ({own}): a call "
                         "never searches more than its model: not offered", place)
                elif name == "shell" and value is True and entry.get("tools", True) is not True:
                    warn(f"{place}: true, but {where}.tools is not true: a call never gets a shell "
                         "its model has not: not offered", place)
        elif kind == "number":
            low, high = allowed
            if not (isinstance(spec, dict) and spec and set(spec) <= {"min", "max"}
                    and all(whole_number(value) for value in spec.values())):
                warn(f"{place} must be {{min, max}}, whole numbers from {low} to {high}: not "
                     "offered", place)
                continue
            given_low, given_high = spec.get("min", low), spec.get("max", high)
            if given_low < low:
                warn(f"{place}: min {given_low} is below {low}, the lowest a harness may give: "
                     f"{low} is used", place)
            if given_high > high:
                warn(f"{place}: max {given_high} is above {high}, the highest a harness may give: "
                     f"{high} is used", place)
            if max(given_low, low) > min(given_high, high):
                warn(f"{place}: no whole number is left between min and max: not offered", place)
        elif spec != "text":
            warn(f"{place} must be text (a harness gives a text of {allowed[0]} to {allowed[1]} "
                 "characters): not offered", place)


def adaptive_value_problem(key, value):
    """What is wrong with a value of runner.adaptive_parallel (throttle.py), in words, or None:
    enabled true or false, start a whole number >= 1, step a whole number >= 0, step_seconds,
    probe_seconds and hold_seconds numbers > 0, on_busy halve or step_back, brake_on busy or any,
    min_available_gib a number >= 0."""
    if key == "enabled":
        return None if isinstance(value, bool) else "must be true or false"
    if key == "start":
        return None if whole_number(value) and value >= 1 else "must be a whole number >= 1"
    if key == "step":
        return None if whole_number(value) and value >= 0 else "must be a whole number >= 0"
    if key in ("step_seconds", "probe_seconds", "hold_seconds"):
        return None if is_number(value) and value > 0 else "must be a number of seconds > 0"
    if key == "on_busy":
        return None if value in ("halve", "step_back") else "must be halve or step_back"
    if key == "brake_on":
        return None if value in ("busy", "any") else "must be busy or any"
    if key == "min_available_gib":
        return None if is_number(value) and value >= 0 else "must be a number of GiB >= 0"
    return "is not a setting"


def adaptive_parallel(workflow):
    """runner.adaptive_parallel with its defaults, a value that is not taken
    (adaptive_value_problem) replaced by its default, as check_adaptive_parallel's warnings say."""
    given = workflow.runner.get("adaptive_parallel") if isinstance(workflow.runner, dict) else None
    settings = dict(RUNNER_KEYS["adaptive_parallel"])
    for key, value in (given if isinstance(given, dict) else {}).items():
        if key in settings and adaptive_value_problem(key, value) is None:
            settings[key] = value
    return settings


def check_adaptive_parallel(runner, warn):
    """runner.adaptive_parallel: a mapping of its settings (adaptive_value_problem); a value that
    is not taken is a warning, and its default is used (enabled: false)."""
    where = "runner.adaptive_parallel"
    part = runner.get("adaptive_parallel", {})
    if not isinstance(part, dict):
        warn(f"{where} must be a mapping of enabled, start, step, step_seconds, probe_seconds, "
             "on_busy, hold_seconds, brake_on and min_available_gib: it is off", where)
        return
    for key, value in part.items():
        problem = adaptive_value_problem(key, value)
        if problem == "is not a setting":
            warn(f"{where}.{key} is not a setting: ignored", f"{where}.{key}")
        elif problem is not None:
            default = RUNNER_KEYS["adaptive_parallel"][key]
            warn(f"{where}.{key} {problem}: taken as {yaml_word(default)}", f"{where}.{key}")


def check_runner(workflow, warn):
    runner = workflow.data.get("runner")
    if runner is None:
        return
    if not isinstance(runner, dict):
        return
    for key in runner:
        if key not in RUNNER_KEYS:
            warn(f"runner.{key} is not a setting of the runner: ignored", f"runner.{key}")
    for key in ("retries", "goal_sessions"):
        part = runner.get(key, {})
        if not isinstance(part, dict):
            warn(f"runner.{key} must be a mapping", f"runner.{key}")
            continue
        for inner in part:
            if inner not in RUNNER_KEYS[key]:
                warn(f"runner.{key}.{inner} is not a setting: ignored", f"runner.{key}.{inner}")
        for inner, value in part.items():
            where = f"runner.{key}.{inner}"
            if inner == "waits_seconds":
                if not (isinstance(value, list) and value
                        and all(is_number(item) and item >= 0 for item in value)):
                    warn(f"{where} must be a list of seconds, e.g. [30, 60, 120, 300]", where)
            elif key == "retries" and inner == "give_up_after_seconds" and value is None:
                pass  # an explicit null retries transient failures indefinitely
            elif inner in RUNNER_KEYS[key] and not (is_number(value) and value >= 0):
                warn(f"{where} must be a number >= 0", where)
    sandbox = runner.get("sandbox", True)
    if not isinstance(sandbox, bool):
        warn("runner.sandbox must be true or false", "runner.sandbox")
    elif sandbox is False:
        warn("runner.sandbox is false: harness runs and Codex calls have no OS sandbox",
             "runner.sandbox")
    elif os.name != "nt" and shutil.which("codex") is None:
        warn("runner.sandbox needs the codex command on PATH (it gives `codex sandbox` and the "
             "permission profiles): harness runs pause until it is installed, or set sandbox: "
             "false", "runner.sandbox")
    outer = runner.get("cli_transport_sandbox", False)
    if not isinstance(outer, bool):
        warn("runner.cli_transport_sandbox must be true or false: taken as false",
             "runner.cli_transport_sandbox")
    elif outer and sandbox is not False:
        warn("runner.cli_transport_sandbox is true: the Codex CLI of a codex-cli-v1 harness runs "
             "in an outer `codex sandbox` (mh_cli_transport), where macOS refuses Codex's own "
             "sandbox for each command (sandbox_apply: Operation not permitted, exit 71): every "
             "shell command of the base model fails. Leave it out to give the model its shell",
             "runner.cli_transport_sandbox")
    if "copy_limit_mb" in runner and not (is_number(runner["copy_limit_mb"])
                                          and runner["copy_limit_mb"] >= 0):
        warn("runner.copy_limit_mb must be a number of MB >= 0", "runner.copy_limit_mb")
    if not isinstance(runner.get("restart_on_model_failure", True), bool):
        warn("runner.restart_on_model_failure must be true or false: taken as false",
             "runner.restart_on_model_failure")
    restarts = runner.get("max_model_failure_restarts")
    if restarts is not None and not (isinstance(restarts, int) and not isinstance(restarts, bool)
                                     and restarts >= 0):
        warn("runner.max_model_failure_restarts must be a whole number >= 0, or null (no limit): "
             "taken as null", "runner.max_model_failure_restarts")
    check_adaptive_parallel(runner, warn)
    claude_env = runner.get("claude_env", {})
    if not isinstance(claude_env, dict) or not all(isinstance(k, str) and isinstance(v, str)
                                                   for k, v in claude_env.items()):
        warn("runner.claude_env must map names to texts (quote numbers: \"15\")",
             "runner.claude_env")
    for key in ("codex_settings", "codex_sub_agents"):
        if not isinstance(runner.get(key, {}), dict):
            warn(f"runner.{key} must be a mapping of key: value", f"runner.{key}")
    if isinstance(runner.get("network_sites"), list) and runner["network_sites"]:
        warn("runner.network_sites limits nothing: a step with network: true reaches every host, "
             "with WebSearch, WebFetch and its shell alike (Claude Code's WebFetch(domain:*) opens "
             "every host to the shell too). The list can go", "runner.network_sites")
    for key in ("network_sites", "repository_readable", "never_readable"):
        if key in runner and not (isinstance(runner[key], list)
                                  and all(isinstance(item, str) for item in runner[key])):
            warn(f"runner.{key} must be a list of texts", f"runner.{key}")


def runner_settings(workflow):
    """The runner section with every default filled in (README.md, "RUNNER")."""
    runner = workflow.runner
    settings = {}
    for key, default in RUNNER_KEYS.items():
        if isinstance(default, dict):
            given = runner.get(key) if isinstance(runner.get(key), dict) else {}
            settings[key] = {**default, **given}
        else:
            settings[key] = runner.get(key, default)
    return settings


# --- Flows ----------------------------------------------------------------------------------------
def arrows(node):
    """A node's `next` as a list of choices {if, go, label}."""
    following = node.get("next")
    if isinstance(following, list):
        return [arrow for arrow in following if isinstance(arrow, dict)]
    if isinstance(following, str):
        return [{"go": following}]
    return []


def round_variable(flow):
    """The variable a flow's `new_round` nodes count rounds with, or None (no rounds)."""
    nodes = flow.get("nodes") if isinstance(flow, dict) else None
    for node in nodes.values() if isinstance(nodes, dict) else []:
        if isinstance(node, dict) and isinstance(node.get("new_round"), str):
            return node["new_round"]
    return None


def check_flows(workflow, warn, notes):
    for name, flow in workflow.flows.items():
        where = f"flows.{name}"
        if not isinstance(flow, dict):
            warn(f"{where} must be a mapping", where)
            continue
        if name in ("check", "render"):
            warn(f"a flow named {name} cannot be started (run.py {name} is a command of its own): "
                 "rename it", where)
        check_keys(flow, FLOW_KEYS, where, warn, "a flow")
        variables = flow.get("variables", {})
        if not isinstance(variables, dict):
            warn(f"{where}.variables must be a mapping of names to values", f"{where}.variables")
            variables = {}
        for key, value in variables.items():
            if isinstance(value, str) and not variable_formula(value, workflow.sections) \
                    and looks_like_formula(value, workflow.sections):
                warn(f"{where}.variables.{key} looks like a formula but is taken as the text "
                     f"{short(value)}: a formula of a variable may read only the sections and "
                     "call the functions", f"{where}.variables.{key}")
        nodes = flow.get("nodes")
        if not isinstance(nodes, dict):
            if "nodes" in flow:
                warn(f"{where}.nodes must be a mapping of nodes", f"{where}.nodes")
            continue
        if "start" in flow and not is_name(flow["start"], nodes):
            warn(f"{where}.start names `{flow['start']}`, which is not one of its nodes",
                 f"{where}.start")
        counters = set()
        for node_name, node in nodes.items():
            place = f"{where}.nodes.{node_name}"
            if node_name == "end":
                warn(f"{place}: a node cannot be named end (it is where a flow stops)", place)
            if not isinstance(node, dict):
                warn(f"{place} must be a mapping", place)
                continue
            check_keys(node, NODE_KEYS, place, warn, "a node")
            steps = node.get("steps", [])
            if not isinstance(steps, list):
                warn(f"{place}.steps must be a list of step names", f"{place}.steps")
                steps = []
            for step_name in steps:
                if not is_name(step_name, workflow.steps):
                    warn(f"{place}.steps names `{step_name}`, which is not under steps: the flow "
                         "pauses there", f"{place}.steps")
            counter = node.get("new_round")
            if counter is not None:
                if not isinstance(counter, str):
                    warn(f"{place}.new_round must name a flow variable (new_round: round)",
                         f"{place}.new_round")
                else:
                    counters.add(counter)
                    if counter not in variables:
                        warn(f"{place}.new_round names `{counter}`, which is not a variable of "
                             "the flow: it starts at 0", f"{place}.new_round")
            check_arrows(warn, place, node, nodes)
        if len(counters) > 1:
            warn(f"the nodes of {where} count rounds with different variables "
                 f"({', '.join(sorted(counters))}): name the same one", where)
        start = flow.get("start")
        reached, waiting = set(), [start] if is_name(start, nodes) else []
        while waiting:
            current = waiting.pop()
            if not is_name(current, nodes) or current in reached:
                continue
            reached.add(current)
            node = nodes[current]
            if isinstance(node, dict):
                waiting.extend(arrow.get("go") for arrow in arrows(node))
        for node_name in nodes:
            if is_name(start, nodes) and node_name not in reached:
                warn(f"{where}.nodes.{node_name} cannot be reached from the start node",
                     f"{where}.nodes.{node_name}")
        _, walk_notes = dry_walk(workflow, name)
        notes.extend(walk_notes)


def looks_like_formula(text, sections):
    """A text that reads like a formula (a call, or <section>.<name>) though it is not one."""
    if re.match(r"\s*[A-Za-z_]\w*\s*\(", text):
        return True
    return any(re.search(r"\b" + re.escape(name) + r"\.\w", text) for name in sections)


def check_arrows(warn, place, node, nodes):
    following = node.get("next")
    if following is None:
        return
    if isinstance(following, str):
        choices = [{"go": following}]
    elif isinstance(following, list):
        choices = following
    else:
        warn(f"{place}.next must be a node, end, or a list of choices {{if, go, label}}",
             f"{place}.next")
        return
    for position, arrow in enumerate(choices):
        where = f"{place}.next" if isinstance(following, str) else f"{place}.next.{position}"
        if not isinstance(arrow, dict):
            warn(f"{where} must be a choice {{if, go, label}}", where)
            continue
        check_keys(arrow, ARROW_KEYS, where, warn, "an arrow")
        target = arrow.get("go")
        if "go" in arrow and target != "end" and not is_name(target, nodes):
            warn(f"{where} goes to `{target}`, which is not a node of the flow (nor end)", where)
        if "if" not in arrow and position < len(choices) - 1:
            warn(f"{where} has no `if`, so the choices after it are never taken", where)


# --- Steps ----------------------------------------------------------------------------------------
def text_name(value):
    """NAME when a formula is exactly texts.NAME, else None."""
    if isinstance(value, str):
        found = re.fullmatch(r"\s*texts\.([A-Za-z_][A-Za-z0-9_]*)\s*", value)
        if found:
            return found.group(1)
    return None


def check_steps(workflow, warn):
    sections = set(workflow.sections)
    variables = set()
    for flow in workflow.flows.values():
        if isinstance(flow, dict) and isinstance(flow.get("variables"), dict):
            variables.update(flow["variables"])
    for name, step in workflow.steps.items():
        where = f"steps.{name}"
        if not isinstance(step, dict):
            warn(f"{where} must be a mapping", where)
            continue
        check_step(workflow, warn, where, step, inner=False)
        for word, group in (("a section", sections), ("a flow variable", variables),
                            ("a name formulas give a meaning", set(RESERVED))):
            if name in group:
                warn(f"the step name `{name}` is also {word}: formulas read the innermost one",
                     where)
    for name in variables & sections:
        warn(f"`{name}` is both a flow variable and a section: formulas read the variable", "flows")
    check_sources(workflow, warn)


def harness_runners(workflow):
    """copy step -> the run_harness steps that run what it copies: directly (harness: <copy>.folder),
    or through a flow variable (the step's `set` puts its folder in V, and the copy that a
    run_harness step runs says `from: V`: use_seed and harness in the shipped files)."""
    runs = {}
    for where, step in every_step(workflow):
        found = re.fullmatch(r"\s*([A-Za-z_]\w*)\.folder\s*", str(step.get("harness", "")))
        if step.get("kind") == "run_harness" and found:
            runs.setdefault(found.group(1), []).append(where)
    copies = {name: step for name, step in workflow.steps.items()
              if isinstance(step, dict) and step.get("kind") == "copy"}
    for name, step in copies.items():
        variable = step.get("from")
        for other, other_step in copies.items():
            if name in runs and isinstance(variable, str) and variable.strip() in (other_step.get("set") or {}):
                runs.setdefault(other, []).extend(runs[name])
    return runs


def check_sources(workflow, warn):
    """The folder a copy step copies, as the flow starts (the seed harness of round 1): it must
    exist, and hold harness.py when a run_harness step runs the copy. A blank source is no
    source (no seed: the proposer writes the first harness)."""
    users = flows_of(workflow)
    runs = harness_runners(workflow)
    for name, step in workflow.steps.items():
        if not isinstance(step, dict) or step.get("kind") != "copy" or "from" not in step:
            continue
        for flow in users.get(name, []):
            names = {**workflow.sections, **flow_variables(workflow, flow)}
            try:
                source = formula(step["from"], names)
            except FormulaError:
                continue  # it reads what only a running flow has; the names check covers typos
            if not isinstance(source, str) or not source.strip():
                continue
            folder = (workflow.path.parent / os.path.expanduser(source)).resolve()
            where = f"steps.{name}.from"
            if not folder.is_dir():
                warn(f"{where} names {source} ({folder}) as flow {flow} starts, which is not a "
                     "folder: the step pauses when it runs", where)
            elif runs.get(name) and not (folder / "harness.py").is_file():
                warn(f"{where}: {source} ({folder}) has no harness.py, which "
                     f"{', '.join(runs[name])} runs: those steps pause when they run", where)


def check_step(workflow, warn, where, step, inner, item=None):
    """One step's keys and values. An inner step of a for_each gets the item's name (`as`)."""
    kind = step.get("kind")
    if kind not in KINDS:
        shown = "missing" if "kind" not in step else f"`{kind}`"
        warn(f"{where}.kind is {shown}: one of {', '.join(KINDS)} (the step pauses when it runs)",
             where)
        return
    if inner and kind not in INNER_KINDS:
        warn(f"{where}: a for_each runs only {', '.join(INNER_KINDS)} steps for an item", where)
    known = {**STEP_KEYS, **KIND_KEYS[kind]}
    check_keys(step, known, where, warn, f"a {kind} step")
    if inner and "set" in step:
        warn(f"{where}.set: set is not allowed inside a for_each (its items run at the same "
             "time): ignored", f"{where}.set")
    if not inner and "id" in step:
        warn(f"{where}.id: a step under steps: is named by its key: ignored", f"{where}.id")
    if "private" in step and not isinstance(step["private"], bool):
        warn(f"{where}.private must be true or false", f"{where}.private")
    for key in ("let", "set", "save"):
        if key in step and not isinstance(step[key], dict):
            warn(f"{where}.{key} must be a mapping", f"{where}.{key}")
    if isinstance(step.get("let"), dict):
        for key in step["let"]:
            if not isinstance(key, str) or not key.isidentifier() or key.startswith("_"):
                warn(f"{where}.let.{key}: a let value needs a name (letters, digits, _)",
                     f"{where}.let.{key}")
            elif key in RESERVED:
                warn(f"{where}.let.{key}: {key} is a word of the formula language: the let value "
                     "cannot be read", f"{where}.let.{key}")
            elif key in workflow.sections:
                warn(f"{where}.let.{key}: the name is also a section: the let value hides it in "
                     "set and save", f"{where}.let.{key}")
            elif key in workflow.steps or (item is not None and key == item):
                what = "a step" if key in workflow.steps else "the item of the for_each"
                warn(f"{where}.let.{key}: the name is also {what}: the let value hides it in set "
                     "and save", f"{where}.let.{key}")
            elif key in (step_outputs(workflow, step) or ()):
                warn(f"{where}.let.{key}: the name is also an output of this step: the let value "
                     "hides it in set and save", f"{where}.let.{key}")
            elif any(isinstance(flow, dict) and isinstance(flow.get("variables"), dict)
                     and key in flow["variables"] for flow in workflow.flows.values()):
                warn(f"{where}.let.{key}: the name is also a flow variable: the let value hides "
                     "it in set and save", f"{where}.let.{key}")
        if not step.get("set") and not step.get("save"):
            warn(f"{where}.let: only set and save read let values, and this step has neither",
                 f"{where}.let")
    CHECKS[kind](workflow, warn, where, step)


def check_for_each(workflow, warn, where, step):
    name = step.get("as", "item")
    if not isinstance(name, str) or not name.isidentifier() or name.startswith("_"):
        warn(f"{where}.as must be a name, e.g. problem", f"{where}.as")
    elif name in workflow.sections or name in workflow.steps or name in RESERVED:
        warn(f"{where}.as: the item's name `{name}` is also a section or a step: formulas read "
             "the item", f"{where}.as")
    parallel = step.get("parallel", 1)
    if isinstance(parallel, bool) or not isinstance(parallel, int) or parallel < 0:
        warn(f"{where}.parallel must be a whole number >= 0 (0 = all at once)",
             f"{where}.parallel")
    inner_steps = step.get("do")
    if not isinstance(inner_steps, list) or not inner_steps:
        if "do" in step:
            warn(f"{where}.do must be a list of steps", f"{where}.do")
        inner_steps = []
    seen = set()
    for position, inner in enumerate(inner_steps):
        if not isinstance(inner, dict):
            warn(f"{where}.do.{position} must be a step (a mapping)", f"{where}.do.{position}")
            continue
        identifier = inner.get("id")
        place = f"{where}.do.{identifier if isinstance(identifier, str) else position}"
        if not isinstance(identifier, str) or not identifier.isidentifier():
            warn(f"{where}.do.{position}.id is missing: an inner step needs a name (id)", place)
        elif identifier in seen:
            warn(f"{place}: two inner steps are named {identifier}", place)
        else:
            seen.add(identifier)
            if identifier == name:
                warn(f"{place}: the inner step's id is also the item's name ({name})", place)
        check_step(workflow, warn, place, inner, inner=True,
                   item=name if isinstance(name, str) else None)
    summary = step.get("summary", {})
    if not isinstance(summary, dict):
        warn(f"{where}.summary must be a mapping of names to aggregates", f"{where}.summary")
        summary = {}
    for key, rule in summary.items():
        place = f"{where}.summary.{key}"
        kinds = [word for word in AGGREGATES if isinstance(rule, dict) and word in rule]
        extra = [word for word in (rule if isinstance(rule, dict) else {})
                 if word not in AGGREGATES and word not in ("where", "by", "per", "digits")]
        digits = rule.get("digits") if isinstance(rule, dict) else None
        if len(kinds) != 1 or extra:
            warn(f"{place} must be one of {{count: F}}, {{sum: F}}, {{mean: F}}, {{geomean: F}}, "
                 "{max: F}, {min: F}, {distinct: F}, with an optional where: F, an optional by: G "
                 "(one figure per value of G) or per: G (mean or geomean only: the mean of the "
                 "groups' means) and an optional digits: N (the decimals a sum, mean or geomean "
                 "is rounded to)", place)
        elif digits is not None and (isinstance(digits, bool) or not isinstance(digits, int)
                                     or not 0 <= digits <= 15):
            warn(f"{place}.digits must be a whole number from 0 to 15", place)
        elif isinstance(rule, dict) and "by" in rule and "per" in rule:
            warn(f"{place}: by and per exclude each other", place)
        elif isinstance(rule, dict) and "per" in rule and kinds not in (["mean"], ["geomean"]):
            warn(f"{place}: per goes with mean or geomean only", place)
    if not isinstance(step.get("index", {}), dict):
        warn(f"{where}.index must be a mapping of columns to formulas", f"{where}.index")


def check_run_harness(workflow, warn, where, step):
    api = step.get("api", "auto")
    if api not in ("auto", "codex-cli-v1", "legacy"):
        warn(f"{where}.api must be auto, codex-cli-v1 or legacy", f"{where}.api")
    if api == "codex-cli-v1":
        selected = step.get("models")
        if (not isinstance(selected, list) or len(selected) != 1
                or not isinstance(selected[0], str)
                or not isinstance(workflow.models.get(selected[0]), dict)
                or workflow.models[selected[0]].get("backend") != "codex"):
            warn(f"{where}: codex-cli-v1 needs exactly one fixed Codex model", f"{where}.models")
        # Its sub_agents and agent_threads are only defaults: the harness may change both.
    # network: the harness process and its base model's commands reach the network (codex-cli-v1
    # only; a legacy harness and its calls stay offline).
    if "network" in step and not isinstance(step["network"], bool):
        warn(f"{where}.network must be true or false", f"{where}.network")
    elif step.get("network") is True and api == "legacy":
        warn(f"{where}.network applies only to codex-cli-v1 harnesses: a legacy harness and its "
             "calls stay offline", f"{where}.network")
    # tell_limits: the codex-cli-v1 harness process gets its run's limits (MH_TOKEN_LIMIT,
    # MH_TIME_LIMIT_SECONDS, MH_TOKEN_WEIGHTS); a legacy harness has llm.budget().
    if "tell_limits" in step and not isinstance(step["tell_limits"], bool):
        warn(f"{where}.tell_limits must be true or false", f"{where}.tell_limits")
    elif step.get("tell_limits") is True and api == "legacy":
        warn(f"{where}.tell_limits applies only to codex-cli-v1 harnesses: ignored",
             f"{where}.tell_limits")
    names = step.get("models")
    if "models" in step and not is_text_list(names):
        warn(f"{where}.models must be a list of model names", f"{where}.models")
    elif isinstance(names, list):
        seen = {}
        for name in names:
            entry = workflow.models.get(name)
            if isinstance(entry, dict) and isinstance(entry.get("model"), str):
                if entry["model"] in seen:
                    warn(f"{where}.models: {seen[entry['model']]} and {name} have the same model "
                         f"`{entry['model']}`: llm(model=...) reaches the first", f"{where}.models")
                seen.setdefault(entry["model"], name)
    session = step.get("goal_session")
    if session is not None:
        if not isinstance(session, dict):
            warn(f"{where}.goal_session must be a mapping", f"{where}.goal_session")
        else:
            for key in session:
                if key not in GOAL_SESSION_KEYS:
                    warn(f"{where}.goal_session.{key} is not a goal-session text: ignored",
                         f"{where}.goal_session.{key}")
            for key in GOAL_SESSION_KEYS:
                if key not in session:
                    warn(f"{where}.goal_session.{key} is missing: a goal session pauses without "
                         "it", f"{where}.goal_session")
                    continue
                name = text_name(session[key])
                text = workflow.texts.get(name) if name else None
                allowed = ("prompt",) if key == "resume_long_prompt" else ()
                for word in placeholders(text or ""):
                    if word not in allowed:
                        warn(f"texts.{name} has {{{word}}}, which nothing fills: it is sent as "
                             "written", f"{where}.goal_session.{key}")
    for key in ("continue_prompt", "lost_prompt"):  # a plain llm() call's (runtime.CallTexts)
        name = text_name(step.get(key))
        text = workflow.texts.get(name) if name else None
        for word in placeholders(text if isinstance(text, str) else ""):
            if word != "prompt":
                warn(f"texts.{name} has {{{word}}}: a plain llm() call fills only {{prompt}} (it "
                     "is sent as written)", f"{where}.{key}")
    carry = step.get("carry", {})
    if not isinstance(carry, dict):
        warn(f"{where}.carry must be a mapping of folder names (in the working folder) to "
             "folders", f"{where}.carry")
    else:
        for key in carry:  # the names runtime.carry_name_ok accepts (keep the two in step)
            if (not isinstance(key, str) or not key or key in (".", "..") or "/" in key
                    or "\\" in key or key.startswith(".") or key == "problem.md"):
                warn(f"{where}.carry.{key}: the name of a folder inside the working folder is "
                     "expected (no /, not problem.md)", f"{where}.carry.{key}")
    if step.get("draft") is not None and not isinstance(step["draft"], str):
        warn(f"{where}.draft must be a formula giving a file name in the working folder, e.g. "
             "'\"ANSWER.md\"'", f"{where}.draft")
    # cap_grace_message: the text of the limit file at the token cap; the runner fills only
    # GRACE_FILLED.
    name = text_name(step.get("cap_grace_message"))
    text = workflow.texts.get(name) if name else None
    for word in placeholders(text if isinstance(text, str) else ""):
        if word not in GRACE_FILLED:
            warn(f"texts.{name} has {{{word}}}: the runner fills only "
                 f"{', '.join('{' + w + '}' for w in GRACE_FILLED)} (it is sent as written)",
                 f"{where}.cap_grace_message")
    limits = static_value(workflow, step.get("limits"))
    if limits is not None and not isinstance(limits, dict):
        warn(f"{where}.limits must be a mapping of {', '.join(LIMIT_KEYS)}, not {kind_of(limits)}"
             " (the step pauses when it runs)", f"{where}.limits")
    if isinstance(limits, dict):
        for key in limits:
            if key not in LIMIT_KEYS:
                warn(f"{where}.limits: `{key}` is not a limit of a harness run: ignored",
                     f"{where}.limits")
        for key, value in limits.items():
            if key in LIMIT_KEYS and not (is_number(value) and value >= 0):
                warn(f"{where}.limits: {key} must be a number >= 0", f"{where}.limits")


def check_ask(workflow, warn, where, step):
    entry = workflow.models.get(step["model"]) if is_name(step.get("model"), workflow.models) \
        else None
    if isinstance(entry, dict) and entry.get("backend") == "codex" and step.get("ultracode"):
        warn(f"{where}.ultracode applies only to Claude Code: ignored", f"{where}.ultracode")
    for key in ("tools", "ultracode", "network", "resume_session", "optional"):
        if key in step and not isinstance(step[key], bool):
            warn(f"{where}.{key} must be true or false", f"{where}.{key}")
    scope = step.get("session_scope", "step")
    if scope not in ("step", "run"):
        warn(f"{where}.session_scope must be step or run", f"{where}.session_scope")
    if scope == "run":
        if step.get("resume_session", True) is not True:
            warn(f"{where}.session_scope run requires resume_session: true", f"{where}.session_scope")
        if not step.get("workspace"):
            warn(f"{where}.session_scope run requires an explicit stable workspace", f"{where}.workspace")
        if ".do." in where:
            warn(f"{where}.session_scope run is only supported for node-level ask steps",
                 f"{where}.session_scope")
    if step.get("resume_session") is False:
        warn(f"{where}.resume_session is false: the CLI does not keep this step's session, so "
             "after a pause, a usage limit or an outage Continue starts a new session that knows "
             "nothing of the earlier one (true, the default, resumes it)",
             f"{where}.resume_session")
    for key in ("move_aside", "keep"):
        if key in step and not is_text_list(step[key]):
            warn(f"{where}.{key} must be a list of names", f"{where}.{key}")
    for key in FORMULA_LISTS:
        if key in step and not isinstance(step[key], list):
            warn(f"{where}.{key} must be a list of formulas", f"{where}.{key}")
    attempts = step.get("attempts", 1)
    if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
        warn(f"{where}.attempts must be a whole number >= 1", f"{where}.attempts")
    elif attempts > 1 and "retry_prompt" not in step:
        warn(f"{where}.retry_prompt is missing: attempts after the first need it",
             f"{where}.attempts")
    values = step.get("values", {})
    if not isinstance(values, dict):
        warn(f"{where}.values must be a mapping of placeholders to formulas", f"{where}.values")
        values = {}
    for field in ("prompt", "continue_prompt", "lost_prompt", "incomplete_prompt",
                  "environment_prompt"):
        name = text_name(step.get(field))
        if name is None or not isinstance(workflow.texts.get(name), str):
            continue
        used = placeholders(workflow.texts[name])
        filled = {"lost_prompt": (*values, *LOST_FILLED),
                  "incomplete_prompt": (*values, *INCOMPLETE_FILLED),
                  "environment_prompt": (*values, *ENVIRONMENT_FILLED)}.get(field, values)
        for word in used:
            if word not in filled:
                warn(f"texts.{name} has {{{word}}}, which step {where} does not fill: a likely "
                     "missing value (it is sent as written)", f"{where}.{field}")
        if field == "prompt":
            # A value may be there for the text sent after the prompt (environment_prompt) too.
            other = text_name(step.get("environment_prompt"))
            extra = placeholders(workflow.texts[other]) if other and isinstance(
                workflow.texts.get(other), str) else []
            for key in values:
                if key not in used and key not in extra:
                    warn(f"{where}.values.{key} is not used by texts.{name}",
                         f"{where}.values.{key}")
    retry = text_name(step.get("retry_prompt"))
    if retry and isinstance(workflow.texts.get(retry), str):
        used = placeholders(workflow.texts[retry])
        for word in used:
            if word not in ("prompt", "schema", "previous"):
                warn(f"texts.{retry} has {{{word}}}: a retry fills only {{prompt}}, {{schema}} "
                     "and {previous}", f"{where}.retry_prompt")
        if "previous" in used and "retry_previous" not in step:
            warn(f"{where}.retry_previous is missing: texts.{retry} has {{previous}}",
                 f"{where}.retry_prompt")
    previous = step.get("retry_previous")
    if previous is not None:
        if not isinstance(previous, dict):
            warn(f"{where}.retry_previous must be a mapping (when_empty, max_chars, cut)",
                 f"{where}.retry_previous")
        else:
            for key in RETRY_PREVIOUS_KEYS:
                if key not in previous:
                    warn(f"{where}.retry_previous.{key} is missing", f"{where}.retry_previous")
            for key in previous:
                if key not in RETRY_PREVIOUS_KEYS:
                    warn(f"{where}.retry_previous.{key} is not a setting: ignored",
                         f"{where}.retry_previous.{key}")
            chars = previous.get("max_chars", 1)
            if isinstance(chars, bool) or not isinstance(chars, int) or chars < 2:
                warn(f"{where}.retry_previous.max_chars must be a whole number >= 2",
                     f"{where}.retry_previous.max_chars")
    if step.get("schema") is not None:
        schema = static_value(workflow, step["schema"])
        if isinstance(schema, str):
            for problem in schema_problems(schema):
                warn(f"{where}.schema: {problem}", f"{where}.schema")
    if step.get("valid") is not None:
        if isinstance(step["valid"], (list, dict)):
            warn(f"{where}.valid must be a formula (with `reply`, the answer's text)",
                 f"{where}.valid")
        elif step.get("schema") is not None:
            warn(f"{where}.valid applies only to a step without a schema (the schema checks the "
                 "answer): ignored", f"{where}.valid")
    workspace = static_value(workflow, step.get("workspace"))
    reads = static_value(workflow, step.get("reads"))
    if isinstance(workspace, str) and isinstance(reads, list):
        for folder in reads:
            if isinstance(folder, str) and inside(Path(workspace), Path(folder)):
                warn(f"{where}.workspace lies inside a folder it reads ({folder}): Claude Code's "
                     "rules for read folders would deny it", f"{where}.workspace")


def schema_problems(text):
    """What run.py cannot check of a JSON schema (it checks only this subset): type object;
    properties of type string, number, integer or boolean with an optional enum; required;
    additionalProperties false."""
    try:
        schema = json.loads(text)
    except ValueError as error:
        return [f"the schema is not JSON ({error})"]
    if not isinstance(schema, dict):
        return ["the schema must be a JSON object"]
    problems = []
    for key in schema:
        if key not in ("type", "properties", "required", "additionalProperties", "$schema",
                       "title", "description"):
            problems.append(f"`{key}` is outside the subset run.py checks: not checked")
    if schema.get("type") != "object":
        problems.append("the schema's type must be object")
    properties = schema.get("properties", {})
    if not isinstance(properties, dict):
        problems.append("properties must be a mapping")
        properties = {}
    for name, rule in properties.items():
        if not isinstance(rule, dict) or rule.get("type") not in ("string", "number", "integer",
                                                                   "boolean"):
            problems.append(f"property {name}: only string, number, integer or boolean are "
                            "checked")
            continue
        for key in rule:
            if key not in ("type", "enum", "description"):
                problems.append(f"property {name}: `{key}` is not checked")
    required = schema.get("required", [])
    if not isinstance(required, list) or any(item not in properties for item in required):
        problems.append("required must list properties of the schema")
    if schema.get("additionalProperties", False) is not False:
        problems.append("additionalProperties other than false is not checked")
    return problems


def check_compute(workflow, warn, where, step):
    computed = step.get("compute")
    if not isinstance(computed, dict) or not computed:
        if "compute" in step:
            warn(f"{where}.compute must be a mapping of names to formulas", f"{where}.compute")
        return
    outputs = step.get("outputs")
    if outputs is not None:
        if not is_text_list(outputs):
            warn(f"{where}.outputs must be a list of names", f"{where}.outputs")
        else:
            for name in outputs:
                if name not in computed:
                    warn(f"{where}.outputs names `{name}`, which the step does not compute",
                         f"{where}.outputs")


def check_choose(workflow, warn, where, step):
    candidates = step.get("candidates")
    if "candidates" in step and not is_name(candidates, workflow.steps):
        warn(f"{where}.candidates names `{candidates}`, which is not under steps",
             f"{where}.candidates")
    if "copy" in step and not is_name(step["copy"], workflow.steps):
        warn(f"{where}.copy names `{step['copy']}`, which is not under steps", f"{where}.copy")
    order = step.get("order")
    if "order" not in step:
        return
    figures = None
    if is_name(candidates, workflow.steps) and isinstance(workflow.steps[candidates], dict):
        figures = step_outputs(workflow, workflow.steps[candidates])
    if not isinstance(order, list) or not order:
        warn(f"{where}.order must be a list of {{most: name}} or {{least: name}}",
             f"{where}.order")
        return
    for position, rule in enumerate(order):
        place = f"{where}.order.{position}"
        if not (isinstance(rule, dict) and len(rule) == 1 and next(iter(rule)) in ("most", "least")
                and isinstance(next(iter(rule.values())), str)):
            warn(f"{place} must be {{most: name}} or {{least: name}}", place)
            continue
        figure = next(iter(rule.values()))
        if figures is not None and figure != "round" and figure not in figures:
            warn(f"{place}: `{figure}` is not an output of step {candidates}", place)


def check_copy(workflow, warn, where, step):
    if "only" in step and not is_text_list(step["only"]):
        warn(f"{where}.only must be a list of file patterns", f"{where}.only")


def check_trash(workflow, warn, where, step):
    if "keep" in step and not is_text_list(step["keep"]):
        warn(f"{where}.keep must be a list of names", f"{where}.keep")


def check_build(workflow, warn, where, step):
    produces = step.get("produces", "solver")
    if not isinstance(produces, str) or not produces or "/" in produces:
        warn(f"{where}.produces must be a file name", f"{where}.produces")


def check_run_program(workflow, warn, where, step):
    executable = step.get("executable", "solver")
    if not isinstance(executable, str) or not executable or "/" in executable:
        warn(f"{where}.executable must be a file name", f"{where}.executable")
    limits = step.get("limits", {})
    if isinstance(limits, dict):
        for key in limits:
            if key not in ("timeout_seconds", "memory_gib"):
                warn(f"{where}.limits.{key} is not a limit (timeout_seconds, memory_gib)",
                     f"{where}.limits.{key}")
    elif not isinstance(limits, str):
        warn(f"{where}.limits must be a mapping of timeout_seconds and memory_gib", f"{where}.limits")


CHECKS = {
    "copy": check_copy,
    "build": check_build,
    "run_program": check_run_program,
    "for_each": check_for_each,
    "run_harness": check_run_harness,
    "ask": check_ask,
    "compute": check_compute,
    "choose": check_choose,
    "trash": check_trash,
}


def static_value(workflow, value):
    """A formula's value worked out from the sections alone (folders, texts, ...), or None when it
    reads anything else (a variable, a step's outputs) or fails. For checks only."""
    if value is None:
        return None
    try:
        return formula(value, workflow.sections)
    except FormulaError:
        return None


def step_outputs(workflow, step):
    """The outputs formulas may read of a step (a set), or None when they cannot be known."""
    kind = step.get("kind") if isinstance(step.get("kind"), str) else None
    if kind == "for_each":
        summary = step.get("summary", {})
        return set(summary) if isinstance(summary, dict) else set()
    if kind == "compute":
        computed = step.get("compute") if isinstance(step.get("compute"), dict) else {}
        outputs = step.get("outputs")
        return set(outputs) if is_text_list(outputs) else set(computed)
    if kind not in OUTPUTS:
        return None
    found = set(OUTPUTS[kind])
    if kind == "ask" and step.get("schema") is not None:
        schema = static_value(workflow, step["schema"])
        try:
            properties = json.loads(schema).get("properties") if isinstance(schema, str) else None
        except (ValueError, AttributeError):
            properties = None
        if not isinstance(properties, dict):
            return None
        found |= set(properties)
    return found


# --- The names check (README.md, "run.py check") --------------------------------------------------
class Known(NamedTuple):
    """A name a formula may read where it is read: what it is (for messages) and the names it holds
    (for <name>.<field>), or None when any field may be read."""

    what: str
    fields: Optional[frozenset]


def known(what, fields):
    return Known(what, None if fields is None else frozenset(fields))


def formula_leaves(value, where):
    """(dotted path, formula text) of every text in a value in a formula's place (a text, or a list
    or mapping of them, nested). Numbers, true/false and none are values, not formulas."""
    if isinstance(value, str):
        yield where, value
    elif isinstance(value, list):
        for position, item in enumerate(value):
            yield from formula_leaves(item, f"{where}.{position}")
    elif isinstance(value, dict):
        for key, item in value.items():
            yield from formula_leaves(item, f"{where}.{key}")


def unknown_names(text, scope):
    """The problems of one formula: not in the language, a name `scope` does not have, or a
    <name>.<field> its Known does not hold."""
    try:
        tree = parse(text)
    except FormulaError as error:
        return [error.reason]
    problems = []
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and id(node) not in called:
            if node.id not in scope and node.id not in CONSTANTS:
                problems.append(f"unknown name `{node.id}`")
        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
            entry = scope.get(node.value.id)
            if isinstance(entry, Known) and entry.fields is not None \
                    and node.attr not in entry.fields:
                problems.append(f"`{node.value.id}.{node.attr}`: {entry.what} has no "
                                f"`{node.attr}`")
    return problems


def flows_of(workflow):
    """step name -> the flows whose nodes run it."""
    found = {}
    for flow_name, flow in workflow.flows.items():
        nodes = flow.get("nodes") if isinstance(flow, dict) else None
        for node in (nodes or {}).values() if isinstance(nodes, dict) else []:
            steps = node.get("steps") if isinstance(node, dict) else None
            for step_name in steps if isinstance(steps, list) else []:
                if isinstance(step_name, str):
                    found.setdefault(step_name, []).append(flow_name)
    return found


def section_scope(workflow):
    scope = {}
    for name, value in workflow.sections.items():
        if isinstance(name, str):
            fields = set(value) if isinstance(value, dict) else None
            scope[name] = known(f"the section {name}", fields)
    return scope


def check_names(workflow, warn):
    sections = section_scope(workflow)
    steps = {}
    for name, step in workflow.steps.items():
        if isinstance(step, dict):
            steps[name] = known(f"step {name} ({step.get('kind')})", step_outputs(workflow, step))
    users = flows_of(workflow)

    def report(where, text, scope):
        for problem in unknown_names(text, scope):
            warn(f"{where}: {problem} (formula: {one_line(text)})", where)

    for flow_name, flow in workflow.flows.items():
        if not isinstance(flow, dict):
            continue
        variables = flow.get("variables") if isinstance(flow.get("variables"), dict) else {}
        for name, value in variables.items():
            if isinstance(value, str) and variable_formula(value, workflow.sections):
                report(f"flows.{flow_name}.variables.{name}", value, sections)
        scope = {**sections, **{name: known(f"the variable {name}", None) for name in variables},
                 **steps}
        if isinstance(flow.get("records"), str):
            report(f"flows.{flow_name}.records", flow["records"], scope)
        nodes = flow.get("nodes") if isinstance(flow.get("nodes"), dict) else {}
        for node_name, node in nodes.items():
            if not isinstance(node, dict):
                continue
            for position, arrow in enumerate(arrows(node)):
                if isinstance(arrow.get("if"), str):
                    where = f"flows.{flow_name}.nodes.{node_name}.next"
                    if isinstance(node.get("next"), list):
                        where = f"{where}.{position}.if"
                    report(where, arrow["if"], scope)
    for name, step in workflow.steps.items():
        if not isinstance(step, dict):
            continue
        variables = {}
        for flow_name in users.get(name, []):
            flow_variables_ = workflow.flows[flow_name].get("variables")
            if isinstance(flow_variables_, dict):
                variables.update({key: known(f"the variable {key}", None)
                                  for key in flow_variables_})
        scope = {**sections, **variables, **steps}
        check_step_names(workflow, report, f"steps.{name}", name, step, scope)


def check_step_names(workflow, report, where, name, step, scope):
    """The names check of one step; for a for_each, of its inner steps, summary and index too."""
    outputs = step_outputs(workflow, step)
    plain = {**scope, "step": known(f"step ({where})", set(step))}
    own = {key: known(f"the output {key}", None) for key in (outputs or ())}
    after = {**plain, name: known(f"step {name} ({step.get('kind')})", outputs), **own}
    if step.get("kind") == "compute" and isinstance(step.get("compute"), dict):
        working = dict(plain)
        for key, text in step["compute"].items():
            for path, leaf in formula_leaves(text, f"{where}.compute.{key}"):
                report(path, leaf, working)
            working[key] = known(f"the value {key}", None)
        after = {**working, name: after[name], **own}
    for key in FORMULA_FIELDS + ("values", "reads", "writes", "goal_session", "carry"):
        if key not in step:
            continue
        for path, leaf in formula_leaves(step[key], f"{where}.{key}"):
            report(path, leaf, plain)
    for key in REPLY_FORMULAS:
        for path, leaf in formula_leaves(step.get(key), f"{where}.{key}"):
            report(path, leaf, {**plain, "reply": known("the reply", None)})
    previous = step.get("retry_previous")
    if isinstance(previous, dict):
        for key in ("when_empty", "cut"):
            if isinstance(previous.get(key), str):
                report(f"{where}.retry_previous.{key}", previous[key], plain)
    for path, leaf in formula_leaves(step.get("must_exist", {}), f"{where}.must_exist"):
        report(path, leaf, after)  # must_exist does not see let values
    lets = step.get("let") if isinstance(step.get("let"), dict) else {}
    for key, text in lets.items():  # each let sees the ones above it (steps.with_lets)
        for path, leaf in formula_leaves(text, f"{where}.let.{key}"):
            report(path, leaf, after)
        after = {**after, key: known(f"the let value {key}", None)}
    for key in ("set", "save"):
        for path, leaf in formula_leaves(step.get(key, {}), f"{where}.{key}"):
            report(path, leaf, after)
    if step.get("kind") == "for_each" and isinstance(step.get("do"), list):
        item = step.get("as", "item") if isinstance(step.get("as", "item"), str) else "item"
        items = step.get("items")
        fields = (ITEM_FIELDS if isinstance(items, str) and "problems_in(" in items
                  and not any(call in items for call in OPEN_ITEM_CALLS) else None)
        item_scope = {**scope, item: known(f"the item {item}", fields)}
        inner_known = {}
        for position, inner in enumerate(step["do"]):
            if not isinstance(inner, dict):
                continue
            inner_name = inner.get("id") if isinstance(inner.get("id"), str) else str(position)
            check_step_names(workflow, report, f"{where}.do.{inner_name}", inner_name, inner,
                             {**item_scope, **inner_known})
            inner_known[inner_name] = known(f"step {inner_name} ({inner.get('kind')})",
                                            step_outputs(workflow, inner))
        every = {**item_scope, **inner_known}
        for key in ("summary", "index"):
            value = step.get(key)
            if isinstance(value, dict):
                for path, leaf in formula_leaves(value, f"{where}.{key}"):
                    report(path, leaf, every)


def formula_places(workflow):
    """(dotted path, text) of every formula of the file: the flows' records, arrows and formula
    variables, and every formula field of every step (inner steps included)."""
    places = []
    for flow_name, flow in workflow.flows.items():
        if not isinstance(flow, dict):
            continue
        where = f"flows.{flow_name}"
        variables = flow.get("variables") if isinstance(flow.get("variables"), dict) else {}
        for name, value in variables.items():
            if isinstance(value, str) and variable_formula(value, workflow.sections):
                places.append((f"{where}.variables.{name}", value))
        if isinstance(flow.get("records"), str):
            places.append((f"{where}.records", flow["records"]))
        nodes = flow.get("nodes") if isinstance(flow.get("nodes"), dict) else {}
        for node_name, node in nodes.items():
            if not isinstance(node, dict):
                continue
            for position, arrow in enumerate(arrows(node)):
                if isinstance(arrow.get("if"), str):
                    places.append((f"{where}.nodes.{node_name}.next.{position}.if", arrow["if"]))
    for where, step in every_step(workflow):
        for key in FORMULA_FIELDS + FORMULA_LISTS + FORMULA_MAPS + REPLY_FORMULAS + (
                "goal_session", "summary"):
            if key == "do":
                continue
            places += list(formula_leaves(step.get(key), f"{where}.{key}"))
        previous = step.get("retry_previous")
        if isinstance(previous, dict):
            places += [(f"{where}.retry_previous.{key}", previous[key])
                       for key in ("when_empty", "cut") if isinstance(previous.get(key), str)]
    return places


def names_read(workflow):
    """The names every formula of the file reads (to find sections no formula reads)."""
    found = set()
    for _, text in formula_places(workflow):
        try:
            tree = parse(text)
        except FormulaError:
            continue
        found.update(node.id for node in ast.walk(tree) if isinstance(node, ast.Name))
    return found


def attributes_read(workflow, section):
    """name -> the dotted paths of the formulas that read section.name (texts.judge_prompt)."""
    found = {}
    for where, text in formula_places(workflow):
        try:
            tree = parse(text)
        except FormulaError:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) \
                    and node.value.id == section:
                found.setdefault(node.attr, [])
                if where not in found[node.attr]:
                    found[node.attr].append(where)
    return found


def defaults_used(workflow):
    """(dotted path, default) of every optional key the file leaves out, for `run.py check`: no
    value is hidden. A default that run.py works out itself is given in words."""
    found = []

    def missing(where, value, keys):
        for key, default in keys.items():
            if key in value or default is REQUIRED or key in ("id", "title", "if", "label"):
                continue
            found.append((child_path(where, key),
                          WORKED_OUT.get(key, "none") if default is None else default))

    base_models = set()
    for _, step in every_step(workflow):
        if step.get("kind") == "run_harness" and isinstance(step.get("models"), list):
            base_models.update(name for name in step["models"] if isinstance(name, str))
    for name, entry in workflow.models.items():
        if isinstance(entry, dict):
            keys = {key: default for key, default in MODEL_KEYS.items()
                    if (key not in ONLY_FOR or ONLY_FOR[key] == entry.get("backend"))
                    and (key not in BASE_MODEL_KEYS or name in base_models)}
            missing(f"models.{name}", entry, keys)
            written = (workflow.data.get("models") or {}).get(name, {})
            for key in PRICES:
                if key not in written and key in entry:
                    found.append((f"models.{name}.{key}", entry[key]))
    for name, flow in workflow.flows.items():
        if isinstance(flow, dict):
            missing(f"flows.{name}", flow, FLOW_KEYS)
    for where, step in every_step(workflow):
        if is_name(step.get("kind"), KIND_KEYS):
            missing(where, step, {**{"private": False}, **KIND_KEYS[step["kind"]]})
    runner = workflow.runner
    for key, default in RUNNER_KEYS.items():
        if isinstance(default, dict):
            given = runner.get(key) if isinstance(runner.get(key), dict) else {}
            missing(f"runner.{key}", given, default)
        elif key not in runner:
            found.append((f"runner.{key}", default))
    return found


# ==================================================================================================
# Formulas (README.md, "Formulas"): one Python expression, read by ast, worked out by a small walker
# that knows only the forms below.
# ==================================================================================================
class FormulaError(ValueError):
    """A formula that cannot be read or worked out: the formula and the reason."""

    def __init__(self, reason, text=None):
        self.reason, self.formula = reason, text
        super().__init__(reason if text is None else f"{reason} (formula: {one_line(text)})")


class Skipped(FormulaError):
    """Reading the outputs of a step that did not run (its `if` did not hold)."""


class SkippedStep:
    """The value of a step that did not run: reading any of its outputs raises Skipped."""

    def __repr__(self):
        return "SKIPPED"


SKIPPED = SkippedStep()
CONSTANTS = {"true": True, "false": False, "none": None, "True": True, "False": False,
             "None": None}
COMPARE = {
    ast.Eq: ("==", lambda a, b: a == b),
    ast.NotEq: ("!=", lambda a, b: a != b),
    ast.Lt: ("<", lambda a, b: a < b),
    ast.LtE: ("<=", lambda a, b: a <= b),
    ast.Gt: (">", lambda a, b: a > b),
    ast.GtE: (">=", lambda a, b: a >= b),
    ast.In: ("in", None),
    ast.NotIn: ("not in", None),
    # only with none, true or false on the right (refused_form): `points_in(reply, 1) is not none`
    ast.Is: ("is", lambda a, b: a is b),
    ast.IsNot: ("is not", lambda a, b: a is not b),
}
ARITHMETIC = {ast.Add: "+", ast.Sub: "-", ast.Mult: "*", ast.Div: "/"}
# What the language refuses, in words (anything else not allowed is named by its ast type).
REFUSED = {
    "Subscript": "a subscript such as a[0] (use a mapping's names: a.b)",
    "ListComp": "a comprehension", "SetComp": "a comprehension", "DictComp": "a comprehension",
    "GeneratorExp": "a comprehension", "Lambda": "a lambda", "JoinedStr": "an f-string",
    "FormattedValue": "an f-string", "Dict": "a mapping {...}", "Set": "a set {...}",
    "Tuple": "a tuple (use a list [...])", "Starred": "a starred argument", "keyword":
    "a keyword argument", "NamedExpr": "an assignment (:=)", "Pow": "**", "FloorDiv": "//",
    "Mod": "%", "MatMult": "@", "BitAnd": "&", "BitOr": "|", "BitXor": "^", "LShift": "<<",
    "RShift": ">>", "Invert": "~", "UAdd": "unary +",
    "Await": "await", "Yield": "yield", "YieldFrom": "yield", "Slice": "a slice",
}


def one_line(text):
    """A formula's text with its line breaks read as spaces (a YAML block may spread it)."""
    return " ".join(str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")).strip()


@functools.lru_cache(maxsize=4096)
def parse(text):
    """The ast of a formula (its expression), after checking that it uses only the language's
    forms. FormulaError for anything else, with its name."""
    source = one_line(text)
    try:
        tree = ast.parse(source, mode="eval")
    except SyntaxError as error:
        raise FormulaError(f"cannot read the formula: {error.msg}", source) from None
    for node in ast.walk(tree):
        refused = refused_form(node)
        if refused:
            raise FormulaError(f"{refused} is not allowed in a formula", source)
    return tree.body


def singleton(node):
    """Whether a part of a formula is none, true or false as written (what `is` compares with)."""
    if isinstance(node, ast.Name):
        return node.id in CONSTANTS
    return isinstance(node, ast.Constant) and (node.value is None or isinstance(node.value, bool))


def refused_form(node):
    """Why a node is not in the language, or None when it is."""
    if isinstance(node, (ast.Expression, ast.Load, ast.And, ast.Or, ast.Not, ast.USub, ast.IfExp,
                         ast.BoolOp, ast.UnaryOp, ast.Compare, ast.List)):
        if isinstance(node, ast.UnaryOp) and not isinstance(node.op, (ast.Not, ast.USub)):
            return REFUSED.get(type(node.op).__name__, type(node.op).__name__)
        if isinstance(node, ast.Compare):
            for op, right in zip(node.ops, node.comparators):
                if type(op) not in COMPARE:
                    return REFUSED.get(type(op).__name__, type(op).__name__)
                if isinstance(op, (ast.Is, ast.IsNot)) and not singleton(right):
                    return "`is` with anything but none, true or false on its right (use == or !=)"
        return None
    if isinstance(node, tuple(COMPARE)) or isinstance(node, tuple(ARITHMETIC)):
        return None
    if isinstance(node, ast.BinOp):
        if type(node.op) not in ARITHMETIC:
            return REFUSED.get(type(node.op).__name__, type(node.op).__name__)
        return None
    if isinstance(node, ast.Constant):
        value = node.value
        if value is None or isinstance(value, (str, bool, int, float)):
            return None
        return f"the constant {value!r}"
    if isinstance(node, ast.Name):
        return "a name starting with _" if node.id.startswith("_") else None
    if isinstance(node, ast.Attribute):
        return "a name starting with _" if node.attr.startswith("_") else None
    if isinstance(node, ast.Call):
        if not isinstance(node.func, ast.Name) or node.func.id not in FUNCTIONS:
            return "a call of anything but " + ", ".join(FUNCTIONS)
        if node.keywords:
            return "a keyword argument"
        return None
    return REFUSED.get(type(node).__name__, f"the form {type(node).__name__}")


def formula(value, names, notes=None):
    """A value in a formula's place, worked out with `names` (README.md, "Formulas"):
    a number, true/false or none is itself; a list or a mapping holds formulas; a text is a
    formula. A function that warns (problems_in) adds its Notes to `notes`.
    FormulaError (Skipped is one kind) when it cannot be worked out: nothing is guessed."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, list):
        return [formula(item, names, notes) for item in value]
    if isinstance(value, dict):
        return {key: formula(item, names, notes) for key, item in value.items()}
    if not isinstance(value, str):
        raise FormulaError(f"a formula must be a text, a number, true/false, none, a list or a "
                           f"mapping, not {kind_of(value)}")
    tree = parse(value)
    walker = Walker(names, notes, one_line(value))
    try:
        result = walker.value(tree)
        walker.usable(result, "the formula")
        return result
    except FormulaError as error:
        if error.formula is not None:
            raise
        kind = Skipped if isinstance(error, Skipped) else FormulaError
        raise kind(error.reason, one_line(value)) from None


class Walker:
    """Works out one parsed formula with the names it may read."""

    def __init__(self, names, notes, source):
        self.names, self.notes, self.source = names, notes, source

    def shown(self, node):
        """The text of a part of the formula, for messages."""
        return ast.get_source_segment(self.source, node) or "?"

    def usable(self, value, what):
        """Missing values never go further: the reason they are missing is the error."""
        if isinstance(value, Missing):
            raise FormulaError(f"{what}: {value.reason}")
        if isinstance(value, list):
            for item in value:
                self.usable(item, what)
        elif isinstance(value, dict):
            for item in value.values():
                self.usable(item, what)

    def value(self, node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            if node.id in CONSTANTS:
                return CONSTANTS[node.id]
            if node.id not in self.names:
                raise FormulaError(f"unknown name `{node.id}`")
            found = self.names[node.id]
            if found is SKIPPED:
                raise Skipped(f"the step {node.id} did not run (its if did not hold): "
                              f"{node.id} cannot be read")
            if isinstance(found, Missing):
                raise FormulaError(found.reason)  # it names the value itself
            return found
        if isinstance(node, ast.Attribute):
            if isinstance(node.value, ast.Name) and self.names.get(node.value.id) is SKIPPED:
                raise Skipped(f"the step {node.value.id} did not run (its if did not hold): "
                              f"{self.shown(node)} cannot be read")
            outer = self.value(node.value)
            if not isinstance(outer, dict):
                raise FormulaError(f"{self.shown(node)}: {self.shown(node.value)} is "
                                   f"{kind_of(outer)}, not a mapping")
            if node.attr not in outer:
                raise FormulaError(f"{self.shown(node)}: {self.shown(node.value)} has no value "
                                   f"named {node.attr}")
            found = outer[node.attr]
            if isinstance(found, Missing):
                raise FormulaError(found.reason)
            return found
        if isinstance(node, ast.BoolOp):
            result = None
            for part in node.values:  # left to right, stopping early (Python's rule)
                result = self.value(part)
                if isinstance(node.op, ast.And) and not result:
                    return result
                if isinstance(node.op, ast.Or) and result:
                    return result
            return result
        if isinstance(node, ast.UnaryOp):
            operand = self.value(node.operand)
            if isinstance(node.op, ast.Not):
                return not operand
            self.number(operand, node.operand)
            return -operand
        if isinstance(node, ast.BinOp):
            return self.arithmetic(node)
        if isinstance(node, ast.Compare):
            left = self.value(node.left)
            for op, right_node in zip(node.ops, node.comparators):
                right = self.value(right_node)
                if not self.compare(op, left, right, node):
                    return False
                left = right
            return True
        if isinstance(node, ast.IfExp):  # only the chosen branch is worked out
            return self.value(node.body if self.value(node.test) else node.orelse)
        if isinstance(node, ast.List):
            return [self.value(item) for item in node.elts]
        if isinstance(node, ast.Call):
            arguments = [self.value(argument) for argument in node.args]
            for argument in arguments:
                self.usable(argument, f"{node.func.id}()")
            try:
                if node.func.id == "problems_in":
                    return problems_in(*arguments, notes=self.notes)
                return FUNCTIONS[node.func.id](*arguments)
            except FormulaError:
                raise
            except (TypeError, ValueError, OSError) as error:
                raise FormulaError(f"{self.shown(node)}: {error}") from None
        raise FormulaError(f"{type(node).__name__} is not allowed in a formula")

    def number(self, value, node):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise FormulaError(f"{self.shown(node)} is {kind_of(value)} ({short(value)}): a "
                               "number was expected")

    def arithmetic(self, node):
        left, right = self.value(node.left), self.value(node.right)
        if isinstance(node.op, ast.Add) and isinstance(left, str) and isinstance(right, str):
            return left + right  # + joins two texts
        if isinstance(node.op, ast.Add) and isinstance(left, list) and isinstance(right, list):
            return left + right  # and two lists
        self.number(left, node.left)
        self.number(right, node.right)
        if isinstance(node.op, ast.Add):
            return left + right
        if isinstance(node.op, ast.Sub):
            return left - right
        if isinstance(node.op, ast.Mult):
            return left * right
        if right == 0:
            raise FormulaError(f"{self.shown(node)}: division by zero")
        return left / right

    def compare(self, op, left, right, node):
        words, test = COMPARE[type(op)]
        if test is not None:
            try:
                return test(left, right)
            except TypeError:
                raise FormulaError(f"{self.shown(node)}: {short(left)} and {short(right)} cannot "
                                   f"be compared with {words}") from None
        if isinstance(right, str):
            if not isinstance(left, str):
                raise FormulaError(f"{self.shown(node)}: `in` a text needs a text on its left")
            found = left in right
        elif isinstance(right, (list, dict)):
            found = left in right
        else:
            raise FormulaError(f"{self.shown(node)}: `in` needs a text or a list on its right, "
                               f"not {kind_of(right)}")
        return found if isinstance(op, ast.In) else not found


def short(value):
    """A value in a few characters, for messages."""
    text = repr(value)
    return text if len(text) <= 60 else text[:57] + "..."


# --- The functions --------------------------------------------------------------------------------
def length(value):
    """len(x): the length of a text or a list."""
    if isinstance(value, (str, list, dict)):
        return len(value)
    raise FormulaError(f"len() needs a text or a list, not {kind_of(value)}")


def strip(value):
    """strip(t): t without blank space (spaces, tabs, line breaks) at its start and end."""
    if not isinstance(value, str):
        raise FormulaError(f"strip() needs a text, not {kind_of(value)}")
    return value.strip()


def tidy(text):
    """A text with LF line ends, no trailing spaces, and no blank lines at its start and end."""
    lines = [line.rstrip() for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
    while lines and not lines[0]:
        lines.pop(0)
    while lines and not lines[-1]:
        lines.pop()
    return "\n".join(lines)


def same_text(a, b):
    """same_text(a, b): equal once line ends are LF, every line's trailing spaces are removed and
    blank lines at the start and end are dropped (tcs-prover's normalized_text)."""
    if not isinstance(a, str) or not isinstance(b, str):
        raise FormulaError("same_text() needs two texts")
    return tidy(a) == tidy(b)


def first(items, count):
    """first(list, n): the first n items of a list."""
    if not isinstance(items, list):
        raise FormulaError(f"first() needs a list, not {kind_of(items)}")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise FormulaError("first() needs a whole number >= 0 as its second value")
    return items[:count]


def repeat(items, count, tag="r", order="each"):
    """repeat(list, k[, tag[, order]]): each item (a mapping with an id, such as a problem of
    problems_in) k times over, as copies whose id is <id>-<tag><n> (n = 1..k, tag "r" unless
    given), with base = the item's first id and rep = n. k = 0 gives an empty list. Each copy is
    an item of its own in a for_each: its own folder, its own run. order "each" (the default):
    an item's k copies one after another; "passes": every item's copy 1, then every item's copy
    2, and so on (in a for_each, an item's copies then run far apart in time)."""
    if not isinstance(items, list):
        raise FormulaError(f"repeat() needs a list, not {kind_of(items)}")
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise FormulaError("repeat() needs a whole number >= 0 as its second value")
    if not isinstance(tag, str) or not tag or not all(c.isalnum() or c == "_" for c in tag):
        raise FormulaError("repeat()'s third value is a tag of letters, digits and _")
    if order not in ("each", "passes"):
        raise FormulaError('repeat()\'s fourth value is "each" or "passes"')
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise FormulaError("repeat() needs items that have an id (like problems_in(...)'s)")

    def copy(item, number):
        return {**item, "id": f"{item['id']}-{tag}{number}", "base": item.get("base", item["id"]),
                "rep": number}

    if order == "passes":
        return [copy(item, number) for number in range(1, count + 1) for item in items]
    return [copy(item, number) for item in items for number in range(1, count + 1)]


def shuffle(items, seed):
    """shuffle(list, seed): the list in a pseudo-random order fixed by the whole number seed: the
    same list and seed give the same order on every machine and in every round (e.g. so that a
    lockstep for_each groups the same mixed items each time)."""
    if not isinstance(items, list):
        raise FormulaError(f"shuffle() needs a list, not {kind_of(items)}")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise FormulaError("shuffle() needs a whole number as its seed")
    keyed = []
    for position, item in enumerate(items):
        name = item.get("id") if isinstance(item, dict) else None
        label = name if isinstance(name, str) else json.dumps(item, sort_keys=True, default=str)
        digest = hashlib.sha256(f"{seed}\0{label}\0{position if name is None else ''}".encode()).hexdigest()
        keyed.append((digest, position, item))
    return [item for _, _, item in sorted(keyed)]


def assign(items, *pairs):
    """assign(list, name, value, name, value, ...): each item (a mapping) with the named fields
    set to the given values, e.g. assign(problems, "tier", "search") (a field the item has is
    replaced; its id cannot be)."""
    if not isinstance(items, list):
        raise FormulaError(f"assign() needs a list, not {kind_of(items)}")
    if not pairs or len(pairs) % 2:
        raise FormulaError("assign() needs a list, then pairs of a field name and a value")
    fields = {}
    for name, value in zip(pairs[0::2], pairs[1::2]):
        if not isinstance(name, str) or not name.isidentifier() or name.startswith("_"):
            raise FormulaError(f"assign(): {short(name)} is not a field name")
        if name == "id":
            raise FormulaError("assign() cannot change an item's id (repeat() makes new ids)")
        fields[name] = value
    changed = []
    for item in items:
        if not isinstance(item, dict):
            raise FormulaError(f"assign() needs items that are mappings, not {kind_of(item)}")
        changed.append({**item, **fields})
    return changed


def today():
    """today(): the local date, YYYY-MM-DD."""
    return date.today().isoformat()


def get(mapping, key, default=None):
    """get(m, k[, d]): the value under the text k in the mapping m, else d (none when not given);
    none for m reads as an empty mapping. For keys that are not names, such as problem ids
    (a.b reaches only names, and a subscript is not in the language)."""
    if mapping is None:
        return default
    if not isinstance(mapping, dict):
        raise FormulaError(f"get() needs a mapping, not {kind_of(mapping)}")
    if not isinstance(key, str):
        raise FormulaError(f"get() needs a text as its key, not {kind_of(key)}")
    return mapping.get(key, default)


def text_of(value, width=0):
    """text(n[, width]): the whole number n as decimal text, padded with zeros to `width`
    digits: text(7, 2) = "07", e.g. for a round's folder name."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise FormulaError(f"text() needs a whole number, not {kind_of(value)}")
    if isinstance(width, bool) or not isinstance(width, int) or not 0 <= width <= 20:
        raise FormulaError("text() needs a whole number from 0 to 20 as its second value")
    return f"{value:0{width}d}"


def round_number(value, digits=None):
    """round(x[, n]): the number x as a whole number, or with n decimals, as Python rounds (a half
    to the even neighbour): e.g. a token cap without float noise, round(3 * 299998.15) = 899994."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise FormulaError(f"round() needs a number, not {kind_of(value)}")
    if not math.isfinite(value):
        raise FormulaError(f"round() needs a finite number, not {value}")
    if digits is not None and (isinstance(digits, bool) or not isinstance(digits, int)
                               or digits < 0):
        raise FormulaError("round() needs a whole number >= 0 as its second value")
    return round(value) if digits is None else round(value, digits)


def read_text(path):
    """read_text(p): the text of the file at the absolute path p, exactly as stored (UTF-8; line
    ends and the last line break kept): a statement or a reference that a prompt quotes whole."""
    if not isinstance(path, str) or not path:
        raise FormulaError(f"read_text() needs a path (a text), not {kind_of(path)}")
    if not os.path.isabs(path):
        raise FormulaError(f"read_text() needs an absolute path (from folders.<name>), not {path}")
    try:
        with open(path, "rb") as stream:
            data = stream.read()
    except OSError as error:
        raise FormulaError(f"read_text(): {path}: {error.strerror or error}") from None
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise FormulaError(f"read_text(): {path} is not UTF-8 text ({error.reason})") from None


def read_json(path):
    """read_json(p): the value of the JSON file at the absolute path p (UTF-8): items with fields
    of their own, such as recorded runs to grade again (a for_each's items)."""
    if not isinstance(path, str) or not path:
        raise FormulaError(f"read_json() needs a path (a text), not {kind_of(path)}")
    if not os.path.isabs(path):
        raise FormulaError(f"read_json() needs an absolute path (from folders.<name>), not {path}")
    try:
        with open(path, "rb") as stream:
            data = stream.read()
    except OSError as error:
        raise FormulaError(f"read_json(): {path}: {error.strerror or error}") from None
    try:
        return json.loads(data.decode("utf-8"))
    except UnicodeDecodeError as error:
        raise FormulaError(f"read_json(): {path} is not UTF-8 text ({error.reason})") from None
    except ValueError as error:
        raise FormulaError(f"read_json(): {path} is not JSON ({error})") from None


def without_thinking(text):
    """A model's reply without its thinking: the <thought> tags read as <think>, then one span cut
    from the first <think> (the start, when only an end tag is there) to the last </think>, and the
    rest stripped."""
    if "<thought>" in text or "</thought>" in text:
        text = text.replace("<thought>", "<think>").replace("</thought>", "</think>")
    if "<think>" not in text and "</think>" not in text:
        return text
    start = max(text.find("<think>"), 0)
    end = text.rfind("</think>") + len("</think>")
    return (text[:start] + text[end:]).strip()


def without_thinking_text(text):
    """without_thinking(t): a model's reply t without its thinking, as points_in reads a judge's:
    the <thought> tags read as <think>, one span cut from the first <think> (the start, when only
    an end tag is there) to the last </think>, and then the rest stripped; a reply without those
    tags stays exactly as it is (nothing stripped). The judge's student_answer: the text a
    harness returns, as the benchmark normalises a model's final message before its judge sees it."""
    if not isinstance(text, str):
        raise FormulaError(f"without_thinking() needs a text, not {kind_of(text)}")
    return without_thinking(text)


def lower(text):
    """lower(t): the text t in lower case; none stays none (tag_in found nothing)."""
    if text is None:
        return None
    if not isinstance(text, str):
        raise FormulaError(f"lower() needs a text, not {kind_of(text)}")
    return text.lower()


def tag_in(text, name):
    """tag_in(t, n): what exactly one <n>...</n> (any case) of the text t holds, stripped, after
    the text's thinking is cut (without_thinking); else none: a reviewer's <verdict> or
    <reasons>."""
    if not isinstance(text, str):
        raise FormulaError(f"tag_in() needs a text, not {kind_of(text)}")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]*", name):
        raise FormulaError(f"tag_in() needs a tag name, not {short(name)}")
    fields = re.findall(rf"<{name}>(.*?)</{name}>", without_thinking(text), re.IGNORECASE | re.DOTALL)
    return fields[0].strip() if len(fields) == 1 else None


def points_in(text, maximum):
    """points_in(t, m): the points a judge's reply t gives: without its thinking (without_thinking),
    exactly one <points>...</points> (any case) holding a whole number (optionally after "Final
    score:") from 0 to m; else none."""
    if not isinstance(text, str):
        raise FormulaError(f"points_in() needs a text, not {kind_of(text)}")
    if isinstance(maximum, bool) or not isinstance(maximum, int) or maximum < 0:
        raise FormulaError(f"points_in() needs a whole number >= 0 as its maximum, not {short(maximum)}")
    fields = re.findall(r"<points>(.*?)</points>", without_thinking(text), re.IGNORECASE | re.DOTALL)
    found = re.fullmatch(r"\s*(?:Final\s+score:\s*)?([0-9]+)\s*", fields[0],
                         re.IGNORECASE) if len(fields) == 1 else None
    points = int(found.group(1)) if found else None
    return points if points is not None and 0 <= points <= maximum else None


# --- Problems -------------------------------------------------------------------------------------
PROBLEM_SUFFIXES = (".md", ".txt", ".tex")


def problem_id(name):
    """The problem id a file name stands for, or None when the file is not a problem: a name
    without any "." (the whole name) or a .md, .txt or .tex file in any case (the name without the
    extension). Not problems: READMEs, names starting with ".", "_" or "#", names ending in "~",
    names holding a control character (macOS's "Icon\\r")."""
    if (name.startswith((".", "_", "#")) or name.endswith("~")
            or any(ord(character) < 32 or ord(character) == 127 for character in name)
            or name.lower() == "readme" or name.lower().startswith("readme.")):
        return None
    if "." not in name:
        return name
    stem, _, suffix = name.rpartition(".")
    return stem if "." + suffix.lower() in PROBLEM_SUFFIXES and stem else None


def problems_in(folder, notes=None):
    """problems_in(folder): the problems of a folder, sorted by id, as {id, file, sha256, text}.

    One file per problem (README.md, "Problems"). The text is UTF-8 with a byte-order mark dropped
    and line ends made LF; sha256 is that of the file's bytes. A link, a file that is not UTF-8 or
    holds NUL, an empty statement, a second file with the same id, or an id that differs from
    another only in case is left out, with a Note in `notes`. These rules are the one piece of
    knowledge about problem folders in the runner."""
    notes = [] if notes is None else notes
    if not isinstance(folder, (str, Path)):
        raise FormulaError(f"problems_in() needs a folder, not {kind_of(folder)}")
    path = Path(folder)
    if not path.is_dir():
        notes.append(Note(f"problems_in: {path} is not a folder: no problems", str(path)))
        return []
    found, folded = {}, {}
    for entry in sorted(path.iterdir(), key=lambda item: item.name):
        identifier = problem_id(entry.name)
        if identifier is None:
            continue
        if entry.is_symlink():
            notes.append(Note(f"problem file {entry.name} is a link: left out", str(entry)))
            continue
        if not entry.is_file():
            continue
        data = entry.read_bytes()
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError as error:
            notes.append(Note(f"problem file {entry.name} is not UTF-8 text (byte {error.start}): "
                              "left out", str(entry)))
            continue
        if "\x00" in text:
            notes.append(Note(f"problem file {entry.name} holds NUL bytes (not text): left out",
                              str(entry)))
            continue
        text = text.replace("\r\n", "\n").replace("\r", "\n")
        if not text.strip():
            notes.append(Note(f"problem file {entry.name} is empty: left out", str(entry)))
            continue
        if identifier in found:
            notes.append(Note(f"two problem files have the id {identifier}: "
                              f"{Path(found[identifier]['file']).name} and {entry.name}; "
                              f"{entry.name} is left out", str(entry)))
            continue
        if identifier.casefold() in folded:
            notes.append(Note(f"the problem ids {folded[identifier.casefold()]} and {identifier} "
                              f"differ only in case: {entry.name} is left out", str(entry)))
            continue
        found[identifier] = {"id": identifier, "file": str(entry),
                             "sha256": hashlib.sha256(data).hexdigest(), "text": text}
        folded[identifier.casefold()] = identifier
    return [found[key] for key in sorted(found)]


FUNCTIONS: Dict[str, Callable] = {
    "len": length,
    "strip": strip,
    "same_text": same_text,
    "first": first,
    "problems_in": problems_in,
    "today": today,
    "repeat": repeat,
    "shuffle": shuffle,
    "assign": assign,
    "get": get,
    "round": round_number,
    "text": text_of,
    "read_text": read_text,
    "read_json": read_json,
    "points_in": points_in,
    "tag_in": tag_in,
    "lower": lower,
    "without_thinking": without_thinking_text,
}


def item_folder_name(prefix, item, position):
    """The folder of one for_each item: <prefix>_<encoded id> for a mapping with an id (URL
    quoting with - and _ kept, "." as %2E, a name over 100 characters shortened with a hash: the
    names v1 gave problem folders), else <prefix>_<NNN>, its position counted from 1."""
    if isinstance(item, dict) and item.get("id") is not None:
        identifier = str(item["id"])
        name = quote(identifier, safe="-_").replace(".", "%2E")
        if len(name) > 100:
            name = name[:60] + "-" + hashlib.sha256(identifier.encode()).hexdigest()[:32]
        return f"{prefix}_{name}"
    return f"{prefix}_{position:03d}"


# ==================================================================================================
# Texts and placeholders
# ==================================================================================================
def as_text(value):
    """A value as it goes into a text: a text as it is, anything else as JSON."""
    return value if isinstance(value, str) else json.dumps(value)


def render(template, values):
    """{name} -> values[name] for the names in `values`, once, left to right. Text put in is never
    searched again, and every other brace stays as written (LaTeX, JSON, {identifiers} of the
    text). A text value goes in as it is; anything else as json.dumps(value)."""
    if not values:
        return template
    pattern = re.compile(r"\{(" + "|".join(re.escape(name) for name in values) + r")\}")
    return pattern.sub(lambda found: as_text(values[found.group(1)]), template)


def placeholders(template):
    """The {names} of a text that a step could fill (plain lower-case names), each once, in the
    order they first appear."""
    found = []
    for name in re.findall(r"\{([a-z_][a-z0-9_]*)\}", template or ""):
        if name not in found:
            found.append(name)
    return found


# ==================================================================================================
# Flows: their starting values, and a walk that runs no step
# ==================================================================================================
def variable_formula(text, sections):
    """True when a flow variable's text is a formula: it parses, and it calls a function or reads
    a section of the file (`strip(texts.research_task)`). Any other text is taken as it is
    (`../seeds/goal`, `goal`, `"10"`)."""
    try:
        tree = parse(text)
    except FormulaError:
        return False
    called = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
    names = [node.id for node in ast.walk(tree)
             if isinstance(node, ast.Name) and id(node) not in called
             and node.id not in CONSTANTS]
    reads_file = any(name in sections for name in names)
    if called or reads_file:
        return all(name in sections for name in names)
    return False


def flow_variables(workflow, flow, notes=None):
    """A flow's variables as they are when it starts: each value as written (a number, a text, a
    list, ...), except a text that is a formula over the file's sections, such as
    `strip(texts.research_task)`, which is worked out now. One that fails is Missing (a step
    that reads it pauses with the reason), with a Note."""
    notes = [] if notes is None else notes
    spec = workflow.flows.get(flow)
    variables = spec.get("variables") if isinstance(spec, dict) else None
    found = {}
    for name, value in (variables or {}).items() if isinstance(variables, dict) else []:
        if isinstance(value, str) and variable_formula(value, workflow.sections):
            try:
                found[name] = formula(value, workflow.sections, notes)
            except FormulaError as error:
                where = f"flows.{flow}.variables.{name}"
                notes.append(Note(f"{where}: {error}", where, workflow.near_line(where)))
                found[name] = Missing(f"{where}: {error}")
        else:
            found[name] = value
    return found


def dry_walk(workflow, flow):
    """The path of a flow from its start, with its starting variables and no step run: [(node,
    round)] (round None for a flow without rounds), and Notes: a walk that does not reach end
    within 1,000 nodes, a node that is not there, an arrow that cannot be decided without running
    the steps, more rounds than the variable `rounds` says. Node-level compute steps are worked
    out on the way (they are pure), so a loop that counts with one is walked as it runs."""
    notes, path = [], []
    spec = workflow.flows.get(flow)
    where = f"flows.{flow}"

    def note(text):
        notes.append(Note(text, where, workflow.near_line(where)))

    if not isinstance(spec, dict) or not isinstance(spec.get("nodes"), dict):
        return path, notes
    nodes = spec["nodes"]
    names = flow_variables(workflow, flow)
    counter = round_variable(spec)
    if counter is not None and not is_number(names.get(counter)):
        names[counter] = 0  # the first node with new_round makes round 1
    scope = dict(workflow.sections)
    node, said = spec.get("start"), set()
    for _ in range(WALK_LIMIT):
        if node == "end":
            break
        if not is_name(node, nodes) or not isinstance(nodes[node], dict):
            note(f"the walk of {where} reaches `{node}`, which is not one of its nodes")
            break
        current = nodes[node]
        if isinstance(current.get("new_round"), str):
            variable = current["new_round"]
            names[variable] = (names[variable] + 1) if is_number(names.get(variable)) else 1
        path.append((node, names.get(counter) if counter else None))
        steps = current.get("steps") if isinstance(current.get("steps"), list) else []
        for step_name in steps:
            step = workflow.steps.get(step_name) if isinstance(step_name, str) else None
            if not isinstance(step, dict) or step.get("kind") != "compute":
                continue
            try:
                walk_compute(step, {**scope, **names}, names)
            except FormulaError as error:
                if step_name not in said:
                    said.add(step_name)
                    note(f"the dry walk cannot work out step {step_name} ({error.reason}): its "
                         "set is left out of the walk")
        following = None
        try:
            for arrow in arrows(current):
                if "if" not in arrow or formula(arrow["if"], {**scope, **names}):
                    following = arrow.get("go")
                    break
        except FormulaError as error:
            note(f"the dry walk stops at node {node}: its arrows depend on what the steps do "
                 f"({error.reason})")
            return path, notes
        if following is None:
            note(f"no arrow of node {node} holds at its start values: the flow would pause there")
            return path, notes
        node = following
    else:
        note(f"{where} may never end: its walk does not reach end within {WALK_LIMIT} nodes (a "
             "loop without a new_round node bounded by an if?)")
    start_rounds = (spec.get("variables") or {}).get("rounds") \
        if isinstance(spec.get("variables"), dict) else None
    reached = [entry[1] for entry in path if is_number(entry[1])]
    if counter and is_number(start_rounds) and reached and max(reached) > start_rounds:
        note(f"the walk of {where} makes {max(reached)} rounds, more than rounds: "
             f"{start_rounds} says")
    return path, notes


def walk_compute(step, scope, names):
    """A compute step during a dry walk: its formulas, then its set (on `names`)."""
    if "if" in step and not formula(step["if"], scope):
        return
    computed = dict(scope)
    for key, text in (step.get("compute") or {}).items():
        computed[key] = formula(text, computed)
    for key, text in (step.get("let") or {}).items():  # as steps.with_lets
        computed[key] = formula(text, computed)
    for key, text in (step.get("set") or {}).items():
        names[key] = formula(text, computed)


def walk_text(workflow, flow, path):
    """A dry walk in words: "Propose and Evaluate for rounds 1-2, then Propose, Evaluate and Final
    evaluate for round 3"."""
    spec = workflow.flows.get(flow)
    nodes = spec.get("nodes") if isinstance(spec, dict) else None
    nodes = nodes if isinstance(nodes, dict) else {}

    def title(name):
        node = nodes.get(name)
        given = node.get("title") if isinstance(node, dict) else None
        return given if isinstance(given, str) and given else name

    if not path:
        return "nothing"
    if all(entry[1] is None for entry in path):
        return ", then ".join(title(name) for name, _ in path)
    rounds = []  # [(round, [titles])]
    for name, number in path:
        if rounds and rounds[-1][0] == number:
            rounds[-1][1].append(title(name))
        else:
            rounds.append((number, [title(name)]))
    groups = []  # [(first round, last round, titles)]
    for number, titles in rounds:
        if groups and groups[-1][2] == titles and is_number(number) \
                and groups[-1][1] == number - 1:
            groups[-1] = (groups[-1][0], number, titles)
        else:
            groups.append((number, number, titles))
    parts = []
    for low, high, titles in groups:
        words = " and ".join([", ".join(titles[:-1]), titles[-1]] if len(titles) > 2 else titles)
        if low == high:
            parts.append(f"{words} (round {low})" if not parts else f"{words} for round {low}")
        else:
            parts.append(f"{words} for rounds {low}-{high}")
    return ", then ".join(parts)


# ==================================================================================================
# The outline: what the web UI draws (Settings, the diagrams, the Texts tab, the Guide)
# ==================================================================================================
CHOICES = {"backend": list(BACKENDS), "web_search": list(WEB_SEARCH)}
# (An effort's and a reasoning_summary's choices are the model's backend's: efforts_of, SUMMARIES.)
# Mappings whose values are fields of their own (values.round, retries.waits_seconds, ...).
FLATTENED = ("values", "compute", "set", "save", "index", "goal_session", "retry_previous",
             "retries", "goal_sessions", "variables", "adaptive_parallel")
# Runner settings whose null means "no limit": a number control all the same, that sets one.
NULL_NUMBERS = ("runner.max_model_failure_restarts",)


def outline(text, path=None):
    """What the web UI draws for a workflow text (the texts themselves are not in it: only their
    figures). `path` is the file the text is (or will be): its folder resolves folders and text
    files. A FIELD is {path, key, kind, value, line, comment, trailing, [choices], [resolved]}: the
    comment block right above the key, the comment after the value; kind is one of backend,
    effort, reasoning_summary, web_search (with choices), model, model_ref, model_refs, path (a
    folder, with resolved), number, bool, text, formula, list, mapping, other. Inner steps are named
    by their position: steps.evaluation.do.1.

    {"error": {line, column, message} or None (then nothing else is filled),
     "header": the comment at the top of the file,
     "sections": {name: {path, line, comment, [fields]}}: version, folders, limits, runner and any
                 other plain section with their fields; models, flows, steps, texts without,
     "models": {name: {path, line, comment, backend, model, effort, web_search,
                reasoning_summary, timeout_seconds, tools, shell, compact_tokens, ultracode,
                fast, sub_agents, fields, used_by}} (the settings the file gives; effort choices
                by backend),
     "flows": {name: {path, line, end_line, comment, title, records, new_folder_each_start,
               variables, start, fields, walk: [[node, round]], walk_text,
               nodes: [{id, path, title, steps, new_round, next: [{if, go, label}], line, comment,
                        fields}]}},
     "steps": [{id, path, kind, title, line, end_line, comment, model, fields, texts: [{path,
                name}], do: [the inner steps, the same shape]}],
     "texts": [{name, path, line, comment, file: None or {path, resolved, exists}, style, bytes,
                lines, final_newline, sha256, placeholders, filled, used_by, carriage_returns,
                error}],
     "warnings": [{line, path, text}]: load's and check's}"""
    path = Path(path) if path is not None else Path("workflow.yaml")
    result = {"error": None, "header": "", "sections": {}, "models": {}, "flows": {},
              "steps": [], "texts": [], "warnings": []}
    try:
        workflow, notes = load(path, text)
    except ParseError as error:
        result["error"] = {"line": error.line, "column": error.column, "message": error.message}
        return result
    notes = list(notes) + check(workflow)
    lines = text.split("\n")
    result["header"] = header_comment(lines)
    result["warnings"] = [{"line": note.line, "path": note.where, "text": note.text}
                          for note in notes]
    for key_node, value_node in workflow._root.value:
        name = key_text(key_node)
        if name is None:
            continue
        section = {"path": name, "line": key_node.start_mark.line + 1,
                   "comment": comment_above(lines, key_node.start_mark.line,
                                            key_node.start_mark.column)}
        if name not in ("models", "flows", "steps", "texts"):
            if isinstance(value_node, yaml.MappingNode):
                section["fields"] = fields(workflow, lines, value_node, name)
            else:
                section["fields"] = [field(workflow, lines, name, key_node, value_node, ())]
        result["sections"][name] = section
    used = used_models(workflow)
    for name, entry in workflow.models.items():
        key, node = find_node(workflow._root, f"models.{name}")
        if key is None or not isinstance(entry, dict) or not isinstance(node, yaml.MappingNode):
            continue
        model = {"path": f"models.{name}", "line": key.start_mark.line + 1,
                 "comment": comment_above(lines, key.start_mark.line, key.start_mark.column)}
        for setting in ("backend", "model", "effort", "web_search", "reasoning_summary",
                        "timeout_seconds", "tools", "shell", "compact_tokens", "ultracode",
                        "fast", "sub_agents", "agent_threads"):
            if setting in entry:
                model[setting] = workflow.data["models"][name][setting]
        model["fields"] = fields(workflow, lines, node, f"models.{name}",
                                 backend=entry.get("backend"))
        model["used_by"] = used.get(name, [])
        result["models"][name] = model
    for name, flow in workflow.flows.items():
        if isinstance(flow, dict):
            result["flows"][name] = outline_flow(workflow, lines, name, flow)
    text_users = {}
    for name, step in workflow.steps.items():
        key, node = find_node(workflow._root, f"steps.{name}")
        if isinstance(step, dict) and isinstance(node, yaml.MappingNode):
            entry = outline_step(workflow, lines, f"steps.{name}", name, key, node, text_users)
            result["steps"].append(entry)
    result["texts"] = outline_texts(workflow, lines, text_users)
    return result


def field_kind(workflow, path, key, node, value, parents):
    """The control the page gives a value (see outline)."""
    section = path.split(".")[0]
    if section == "models" and key in ("backend", "effort", "web_search", "reasoning_summary",
                                       "model") and len(path.split(".")) == 3:
        return key
    if section == "folders" and len(path.split(".")) == 2:
        return "path"
    if section == "steps" and key == "model":
        return "model_ref"
    if section == "steps" and key == "models":
        return "model_refs"
    if isinstance(node, yaml.MappingNode):
        return "mapping"
    if isinstance(node, yaml.SequenceNode):
        return "list" if all(isinstance(item, yaml.ScalarNode) for item in node.value) \
            else "other"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)) or (value is None and path in NULL_NUMBERS):
        return "number"
    if section == "flows" and "variables" in parents:
        return "formula" if isinstance(value, str) and variable_formula(
            value, workflow.sections) else "text"
    if section in ("steps", "flows") and (
            key in FORMULA_FIELDS + FORMULA_LISTS + REPLY_FORMULAS + ("records",)
            or (section == "flows" and key == "if")
            or any(part in parents for part in FORMULA_MAPS + ("goal_session",))
            or ("retry_previous" in parents and key in ("when_empty", "cut"))):
        return "formula"
    if key == "kind":
        return "other"
    return "text"


def field(workflow, lines, path, key_node, value_node, parents, backend=None):
    """One FIELD of the outline."""
    key = key_text(key_node)
    value = path_value(workflow.data, path)
    kind = field_kind(workflow, path, key, value_node, value, parents)
    entry = {"path": path, "key": key, "kind": kind, "value": value,
             "line": key_node.start_mark.line + 1,
             "comment": comment_above(lines, key_node.start_mark.line, key_node.start_mark.column),
             "trailing": comment_after(lines, value_node)}
    if kind in CHOICES:
        entry["choices"] = list(CHOICES[kind])
    elif kind == "effort":
        entry["choices"] = list(efforts_of(backend))
    elif kind == "reasoning_summary":
        entry["choices"] = list(SUMMARIES.get(backend if isinstance(backend, str) else "codex",
                                              SUMMARIES["codex"]))
    elif kind in ("model_ref", "model_refs"):
        entry["choices"] = list(workflow.models)
    elif kind == "path":
        resolved = workflow.sections["folders"].get(key)
        entry["resolved"] = resolved if isinstance(resolved, str) else None
    return entry


def fields(workflow, lines, node, prefix, parents=(), backend=None, skip=()):
    """The FIELDs of a mapping, in file order: the values of FLATTENED mappings are fields of
    their own (values.round), so are the parts of a node's arrows (next.0.if, next.0.go)."""
    found = []
    for key_node, value_node in node.value:
        key = key_text(key_node)
        if key is None or key in skip:
            continue
        path = child_path(prefix, key)
        if isinstance(value_node, yaml.MappingNode) and key in FLATTENED:
            found += fields(workflow, lines, value_node, path, parents + (key,), backend)
        elif key == "next" and isinstance(value_node, yaml.SequenceNode):
            for position, arrow in enumerate(value_node.value):
                if isinstance(arrow, yaml.MappingNode):
                    found += fields(workflow, lines, arrow, f"{path}.{position}",
                                    parents + ("next",), backend)
        else:
            found.append(field(workflow, lines, path, key_node, value_node, parents, backend))
    return found


def comment_above(lines, line_index, column):
    """The comment block right above a line (from 0): the comment lines just above it whose # is
    not to the right of `column` (lines further right continue the comment of the value above),
    without their #. Rule lines of - and = are dropped, and the runs of - or = around a heading."""
    found = []
    index = line_index - 1
    while index >= 0:
        stripped = lines[index].strip()
        if not stripped.startswith("#") or lines[index].index("#") > column:
            break
        found.insert(0, stripped[1:])
        index -= 1
    text = []
    for line in found:
        words = line.strip()
        if words and set(words) <= set("-="):
            continue
        words = re.sub(r"^[-=]{3,}\s*|\s*[-=]{3,}$", "", words)
        text.append(line[1:] if line.startswith(" ") and words == line.strip() else words)
    while text and not text[0].strip():
        text.pop(0)
    while text and not text[-1].strip():
        text.pop()
    return "\n".join(text)


def comment_after(lines, node):
    """The comment written after a value on its line, with the comment lines below it that
    continue it (their # in the same column). Empty for a value written over several lines."""
    end = node.end_mark
    if end.line != node.start_mark.line or end.line >= len(lines):
        return ""
    line = lines[end.line]
    found = re.search(r"(?:^|\s)#", line[end.column:])
    if not found:
        return ""
    column = end.column + found.end() - 1
    text = [line[column + 1:].strip()]
    index = end.line + 1
    while index < len(lines) and lines[index].strip().startswith("#") \
            and lines[index].index("#") == column:
        text.append(lines[index][column + 1:].strip())
        index += 1
    return "\n".join(text)


def header_comment(lines):
    """The comment lines at the top of the file."""
    found = []
    for line in lines:
        if not line.strip().startswith("#"):
            break
        found.append(line)
    return comment_above(found + ["x"], len(found), 0) if found else ""


def path_value(data, dotted):
    """The parsed value at a dotted path of the data (lists by position or by id), or None."""
    value = data
    parts = dotted.split(".") if dotted else []
    index = 0
    while index < len(parts):
        if isinstance(value, dict):
            for end in range(len(parts), index, -1):
                key = ".".join(parts[index:end])
                if key in value:
                    value, index = value[key], end
                    break
            else:
                return None
        elif isinstance(value, list):
            part = parts[index]
            if part.isdigit() and int(part) < len(value):
                value = value[int(part)]
            else:
                matches = [item for item in value if isinstance(item, dict)
                           and str(item.get("id")) == part]
                if not matches:
                    return None
                value = matches[-1]
            index += 1
        else:
            return None
    return value


def end_line(node):
    """The last line (from 1) that holds the value of a node."""
    last = node.end_mark.line if node.end_mark.column > 0 else node.end_mark.line - 1
    return max(node.start_mark.line, last) + 1


def outline_flow(workflow, lines, name, flow):
    key, value = find_node(workflow._root, f"flows.{name}")
    walk, _ = dry_walk(workflow, name)
    nodes = []
    spec_nodes = flow.get("nodes") if isinstance(flow.get("nodes"), dict) else {}
    for node_name, node in spec_nodes.items():
        node_key, node_value = find_node(workflow._root, f"flows.{name}.nodes.{node_name}")
        if not isinstance(node, dict) or node_key is None:
            continue
        place = f"flows.{name}.nodes.{node_name}"
        # A node's comment is the comment block right above its key, else none: a comment line
        # inside the node belongs to the field below it (or continues the comment after a value),
        # and the lines after the node's last field belong to what follows it.
        above = comment_above(lines, node_key.start_mark.line, node_key.start_mark.column)
        nodes.append({
            "id": node_name,
            "path": place,
            "title": node.get("title") if isinstance(node.get("title"), str) else node_name,
            "steps": node.get("steps") if isinstance(node.get("steps"), list) else [],
            "new_round": node.get("new_round"),
            "next": [{"if": arrow.get("if"), "go": arrow.get("go"), "label": arrow.get("label")}
                     for arrow in arrows(node)],
            "line": node_key.start_mark.line + 1,
            "comment": above,
            "fields": fields(workflow, lines, node_value, place)
            if isinstance(node_value, yaml.MappingNode) else [],
        })
    return {
        "path": f"flows.{name}",
        "line": key.start_mark.line + 1 if key is not None else None,
        "end_line": end_line(value) if value is not None else None,
        "comment": comment_above(lines, key.start_mark.line, key.start_mark.column)
        if key is not None else "",
        "title": flow.get("title") if isinstance(flow.get("title"), str) else name,
        "records": flow.get("records"),
        "new_folder_each_start": flow.get("new_folder_each_start", False),
        "variables": flow.get("variables") if isinstance(flow.get("variables"), dict) else {},
        "start": flow.get("start"),
        "fields": fields(workflow, lines, value, f"flows.{name}", skip=("nodes",))
        if isinstance(value, yaml.MappingNode) else [],
        "nodes": nodes,
        "walk": [[node, number] for node, number in walk],
        "walk_text": walk_text(workflow, name, walk),
    }


def outline_step(workflow, lines, where, name, key, node, text_users):
    """One step of the outline (and its inner steps); notes in text_users the texts it reads."""
    step = workflow.data["steps"][name] if where == f"steps.{name}" else path_value(
        workflow.data, where)
    anchor = key if key is not None else node
    column = anchor.start_mark.column if key is not None else max(anchor.start_mark.column - 2, 0)
    texts = []
    for path, formula_text in formula_leaves({k: v for k, v in step.items() if k != "do"}, where):
        for text_name_ in re.findall(r"\btexts\.([A-Za-z_][A-Za-z0-9_]*)", formula_text):
            texts.append({"path": path, "name": text_name_})
            users = text_users.setdefault(text_name_, [])
            if where not in users:
                users.append(where)
    inner = []
    if step.get("kind") == "for_each" and isinstance(node, yaml.MappingNode):
        do_key, do_node = find_node(workflow._root, f"{where}.do")
        if isinstance(do_node, yaml.SequenceNode):
            for position, item in enumerate(do_node.value):
                if isinstance(item, yaml.MappingNode):
                    item_name = path_value(workflow.data, f"{where}.do.{position}.id")
                    inner.append(outline_step(workflow, lines, f"{where}.do.{position}",
                                              item_name if isinstance(item_name, str)
                                              else str(position), None, item, text_users))
    comment = comment_above(lines, anchor.start_mark.line, column)
    found = fields(workflow, lines, node, where, skip=("do",))
    if key is None and found and found[0]["line"] == anchor.start_mark.line + 1:
        found[0]["comment"] = ""  # the first key of an item: its comment is the step's
    return {
        "id": name,
        "path": where,
        "kind": step.get("kind"),
        "title": step.get("title") if isinstance(step.get("title"), str) else name,
        "line": anchor.start_mark.line + 1,
        "end_line": end_line(node),
        "comment": comment,
        "model": step.get("model") if isinstance(step.get("model"), str) else None,
        "fields": found,
        "texts": texts,
        "do": inner,
    }


def text_figures(text):
    """Size, lines, final line break, sha256, placeholders and carriage returns of a text (none
    when it is missing)."""
    if not isinstance(text, str):
        return {"bytes": None, "lines": None, "final_newline": None, "sha256": None,
                "placeholders": [], "carriage_returns": None}
    data = text.encode("utf-8")
    return {"bytes": len(data),
            "lines": text.count("\n") + (0 if text.endswith("\n") or not text else 1),
            "final_newline": text.endswith("\n"),
            "sha256": hashlib.sha256(data).hexdigest(), "placeholders": placeholders(text),
            "carriage_returns": "\r" in text}


def outline_texts(workflow, lines, text_users):
    """Every text of the file: where it is written, its file, its figures, the placeholders the
    steps that send it fill (and those run.py fills), which of those it need not use (optional:
    the names filled only where it is sent as a continue_prompt or an environment_prompt, which a
    session gets after it has had the prompt), and who reads it."""
    filled = {"judge_retry": {"prompt", "schema", "previous"},
              "goal_resume_long_prompt": {"prompt"}}  # filled by run.py
    required = {name: set(names) for name, names in filled.items()}
    for _, step in every_step(workflow):
        values = step.get("values") if isinstance(step.get("values"), dict) else {}
        plain = step.get("kind") == "run_harness"  # a plain llm() call's texts: {prompt}
        for field_name in ("prompt", "continue_prompt", "lost_prompt", "incomplete_prompt",
                           "environment_prompt"):
            name = text_name(step.get(field_name))
            if name:
                names = set({"prompt"} if plain else values)
                if field_name == "lost_prompt" and not plain:
                    names.update(LOST_FILLED)
                if field_name == "incomplete_prompt":
                    names.update(INCOMPLETE_FILLED)
                if field_name == "environment_prompt":
                    names.update(ENVIRONMENT_FILLED)
                filled.setdefault(name, set()).update(names)
                if field_name not in ("continue_prompt", "environment_prompt"):
                    required.setdefault(name, set()).update(names)
        if step.get("kind") == "ask" and text_name(step.get("retry_prompt")):
            filled.setdefault(text_name(step["retry_prompt"]), set()).update(
                {"prompt", "schema", "previous"})
        session = step.get("goal_session") if isinstance(step.get("goal_session"), dict) else {}
        if text_name(session.get("resume_long_prompt")):
            filled.setdefault(text_name(session["resume_long_prompt"]), set()).add("prompt")
    readers = attributes_read(workflow, "texts")
    found = []
    texts = workflow.data.get("texts") if isinstance(workflow.data.get("texts"), dict) else {}
    for name, written in texts.items():
        key, node = find_node(workflow._root, f"texts.{name}")
        value = workflow.sections["texts"].get(name)
        file = None
        if isinstance(written, dict) and isinstance(written.get("file"), str):
            resolved = workflow.text_files.get(name)
            file = {"path": written["file"], "resolved": str(resolved) if resolved else None,
                    "exists": bool(resolved and resolved.is_file())}
        style = "file" if file else {"|": "literal", ">": "folded", '"': "quoted", "'": "quoted"}\
            .get(getattr(node, "style", None), "plain")
        users = list(text_users.get(name, []))
        users += [where for where in readers.get(name, []) if where.startswith("flows.")
                  and where not in users]
        entry = {"name": name, "path": f"texts.{name}",
                 "line": key.start_mark.line + 1 if key is not None else None,
                 "comment": comment_above(lines, key.start_mark.line, key.start_mark.column)
                 if key is not None else "",
                 "file": file, "style": style}
        entry.update(text_figures(value))
        entry["filled"] = sorted(filled.get(name, set()))
        entry["optional"] = sorted(filled.get(name, set()) - required.get(name, set()))
        entry["used_by"] = users
        entry["error"] = value.reason if isinstance(value, Missing) else None
        found.append(entry)
    return found
