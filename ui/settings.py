"""Everything the UI knows about adjustable settings: the workflow YAML, the editable prompt files
and the UI's own small preferences file.

The help strings below are the single source for the explanations shown in the browser. They
describe what run.py and the judge (judge/critic.py) do with each value; authoritative validation
is always delegated to run.py itself (see bridge.py).
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import secrets
import time
import unicodedata
from pathlib import Path

import yaml

import ledger  # run.py's default token weights (ledger.DEFAULT_PRICES)

UI_DIR = Path(__file__).resolve().parent
ROOT = UI_DIR.parent
# MH_UI_STATE moves the UI's own state (token, jobs, exports) elsewhere, e.g. for tests or a second instance.
STATE_DIR = Path(os.environ.get("MH_UI_STATE") or UI_DIR / ".state")
WORKFLOWS = ROOT / "workflows"
TEMPLATES = ("workflow.yaml", "workflow.smoke.yaml")
STAGES = ["sample", "propose", "evaluate", "select"]

EFFORTS = ["low", "medium", "high", "xhigh", "max"]
SUMMARIES = ["auto", "concise", "detailed", "none"]
CLAUDE_SUMMARIES = ["auto", "none"]
BACKENDS = ["codex", "claude"]
PRICES = ["price_input", "price_cached_input", "price_cache_write", "price_output"]
STUDENTS = ("target", "target2")
# The sections that choose a backend: the proposer picks one like the base models do.
MODELED = ("proposer", *STUDENTS)
# What run.py fills in for a setting of these sections that the file leaves out, by backend
# (run.DEFAULT_MODELS and run.DEFAULT_PRICES); the proposer takes only the command and model. The page
# also offers these when the backend of a section is switched.
STUDENT_DEFAULTS = {
    backend: {
        "command": [backend],
        "model": {"codex": "gpt-6.1-sol", "claude": "claude-opus-5-5"}[backend],
        **dict(zip(PRICES, ledger.DEFAULT_PRICES[backend])),
    }
    for backend in ("codex", "claude")
}
MODELS = ["gpt-6.1-sol", "claude-opus-5-5"]
CLAUDE_MODELS = ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-1", "claude-haiku-4-5-20251001"]


def _codex_models():
    """The models this machine's Codex lists as available (its models_cache.json); the code default if unreadable."""
    cache = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "models_cache.json"
    try:
        found = [m["slug"] for m in json.loads(cache.read_text(encoding="utf-8"))["models"] if m.get("visibility") == "list"]
    except (OSError, ValueError, KeyError, TypeError):
        found = []
    return found or MODELS[:1]


# Names the page offers in the dropdown of a model setting (any name the CLI accepts works, through "Other").
SUGGESTED = [*_codex_models(), *CLAUDE_MODELS]
INTEGER = re.compile(r"[+-]?[0-9]+")


def _ratios(defaults):
    """'1 : 0.05 : 1.25 : 5', the ratios of some price_* settings to price_input."""
    base = defaults["price_input"] or 1.0
    return " : ".join(f"{defaults[key] / base:g}" for key in PRICES)


def _student(role):
    """The fields of one base model's section. target defaults to Codex, target2 to Claude Code."""
    backend = "claude" if role == "target2" else "codex"
    defaults = STUDENT_DEFAULTS[backend]
    second = role == "target2"
    prices = {
        "price_input": "What one fresh input token (neither read from nor written to the cache) "
        "counts: the base of the other three weights.",
        "price_cached_input": "Weight of an input token read from the cache.",
        "price_cache_write": "Weight of an input token written to the cache.",
        "price_output": "Weight of an output token, reasoning included.",
    }
    labels = {
        "price_input": "Token weight: input",
        "price_cached_input": "Token weight: cached input",
        "price_cache_write": "Token weight: cache write",
        "price_output": "Token weight: output",
    }
    fields = [
        {
            "key": "backend",
            "label": "CLI",
            "type": "choice",
            "default": backend,
            "choices": BACKENDS,
            "help": "codex: the Codex CLI, which sends to OpenAI. claude: Claude Code, which sends to "
            "Anthropic.",
        },
        {
            "key": "command",
            "label": "CLI command",
            "type": "argv",
            "by_backend": True,
            "default": list(defaults["command"]),
            "help": "The program that starts this base model's CLI, one argument per line; by "
            "default the backend's name. A first argument with a slash is a path, resolved against "
            "the folder of this file; a bare name is looked up on PATH.",
        },
        {
            "key": "model",
            "label": "Model",
            "type": "text",
            "required": not second,
            "by_backend": True,
            "default": defaults["model"],
            "suggest": SUGGESTED,
            "help": (
                "The model this base model runs. A harness calls it with llm(prompt, model=<this "
                "name>), so it must differ from the default base model's model. Blank turns the "
                "second base model off, as does leaving the whole section out."
                if second
                else "The model this base model runs; a harness calls it with llm(prompt). A "
                "second base model, when on, is reached by its own model name, so the two must "
                "differ."
            ),
        },
        {
            "key": "effort",
            "label": "Reasoning effort",
            "type": "choice",
            "default": "max",
            "choices": EFFORTS,
            "help": "The effort of a call that does not choose one; a harness may pass "
            "llm(prompt, effort=...) per call.",
        },
        {
            "key": "reasoning_summary",
            "label": "Reasoning capture",
            "type": "choice",
            "default": "auto",
            "choices": SUMMARIES,
            "help": "Codex: auto, concise, detailed or none. Claude Code: auto (save the thinking it "
            "exposes to reasoning.md) or none.",
        },
        {
            "key": "timeout_seconds",
            "label": "Timeout per call (s)",
            "type": "number",
            "min": 0,
            "default": 0,
            "help": "Wall-clock limit of one llm() call; 0 = unlimited. A timeout is an "
            "infrastructure failure and is not retried: that evaluation stays unscored, the other "
            "evaluations of the round finish, the run stops, and Resume repeats it. It does not "
            "bound a goal session (goal=True): the per-problem limits below do. (A call that "
            "fails for a transient reason is tried again for up to 15 minutes; after that, or when "
            "the usage limit is reached, the whole run is paused with everything saved.)",
        },
        {
            "key": "windows_sandbox",
            "label": "Windows sandbox",
            "type": "choice",
            "default": "unelevated",
            "choices": ["unelevated", "elevated"],
            "when": {"backend": "codex"},
            "help": "Codex only: the sandbox flavour on native Windows. Ignored on macOS and Linux.",
        },
        {
            "key": "tools",
            "label": "Tools",
            "type": "bool",
            "default": True,
            "help": "Codex: shell and file tools inside the episode's working folder, without "
            "network. Claude Code: file tools there (Read, Write, Edit, Glob, Grep). Off = text only.",
        },
        {
            "key": "shell",
            "label": "Shell (Bash tool)",
            "type": "bool",
            "default": False,
            "when": {"backend": "claude"},
            "help": "Claude Code only: also allow the Bash tool, so this base model can run code. "
            "Off by default. Needs Tools.",
        },
        # The second base model only (the Claude Code one): run.py accepts it for either.
        *(
            [
                {
                    "key": "ultracode",
                    "label": "Ultracode",
                    "type": "bool",
                    "default": False,
                    "when": {"backend": "claude"},
                    "help": "Sub-agents (Claude Code's Agent and Workflow tools) for this base "
                    "model: each call is sent with the line `ultracode` first. They run inside "
                    "the same sandbox and their tokens count.",
                }
            ]
            if second
            else []
        ),
        {
            "key": "web_search",
            "label": "Hosted web search",
            "type": "choice",
            "default": "live",
            "choices": ["disabled", "live"],
            "help": "live lets this base model use the provider's hosted web search. Search "
            "queries leave your machine.",
        },
        {
            "key": "compact_tokens",
            "label": "Compact after (tokens)",
            "type": "int",
            "min": 0,
            "default": 150000,
            "when": {"backend": "codex"},
            "help": "Codex only: the session's context is compacted automatically once it holds "
            "this many tokens (a goal session too). 0 = Codex's own default.",
        },
    ]
    for key in PRICES:
        fields.append(
            {
                "key": key,
                "label": labels[key],
                "type": "number",
                "min": 0,
                "by_backend": True,
                "default": defaults[key],
                "help": prices[key]
                + " Only the ratios matter: what one cached, cache-write or output token counts "
                "compared with one fresh input token. Each call's tokens are added up with these "
                "weights into its weighted tokens, which the selection rule compares. run.py's "
                f"defaults for this backend count {_ratios(defaults)}; with an input "
                "weight of 0, 1 : 0.1 : 1.25 : 5 apply. The pages weigh every call, earlier ones "
                "too, with the values in this file now.",
            }
        )
    return fields


SCHEMA = [
    {
        "section": "benchmark",
        "title": "Problem set",
        "summary": "The problems every round is scored on: by default the folder jobs/, one file per "
        "problem.",
        "fields": [
            {
                "key": "path",
                "label": "Problem folder or file",
                "type": "path",
                "pick": "either",
                "needed": True,
                "default": "",
                "placeholder": "../jobs",
                "help": "A folder with one file per problem: <id>.md, .txt, .tex, or a file without "
                "an extension (<id>). The file name without its extension is the problem's ID; README "
                "files, names starting with ., _ or #, names ending in ~, other extensions and "
                "subfolders are skipped. Or a CSV or JSONL file with one problem per row. Relative "
                "paths are resolved against the folder of this file. The problems are part of a run's "
                "identity: changing or removing one blocks Continue (Resume) of a run that has "
                "already started; a problem added before round 2 starts can be included (Continue "
                "asks first).",
            },
            {
                "key": "id_column",
                "label": "ID column (CSV/JSONL)",
                "type": "text",
                "default": "id",
                "help": "Only for a CSV or JSONL file: the column or field that holds each problem's "
                "unique ID. IDs become folder names (memory/harnessN/problem_<ID>/), so they must stay "
                "unique when letter case is ignored.",
            },
            {
                "key": "problem_column",
                "label": "Statement column (CSV/JSONL)",
                "type": "text",
                "default": "problem_statement",
                "help": "Only for a CSV or JSONL file: the column or field that holds the full "
                "statement. In a folder, a file's text is the statement. This exact text is given to "
                "the harness and to the judge.",
            },
            {
                "key": "batch_size",
                "label": "Problems per round",
                "type": "int",
                "min": 0,
                "default": 0,
                "help": "0 = the whole set every round, in ID order. N > 0 = a fresh random sample of "
                "N problems each round (at most the number of problems). The challenger runs on each "
                "of them and the judge reviews every proof it returns.",
            },
            {
                "key": "seed",
                "label": "Sampling seed",
                "type": "int",
                "min": 0,
                "default": 42,
                "help": "Used only when Problems per round is above 0: round i draws its sample with "
                'random.Random(f"{seed}:{i}"), so the same seed gives the same samples in every run. '
                "Samples of different rounds may overlap.",
            },
        ],
    },
    {
        "section": "search",
        "title": "Search",
        "summary": "How many rounds, where the run keeps its checkpoints, what round 1 starts from and "
        "how a round picks its winner.",
        "fields": [
            {
                "key": "iterations",
                "label": "Rounds",
                "type": "int",
                "min": 1,
                "required": True,
                "default": 4,
                "help": "Number of rounds. With a seed harness, round 1 evaluates the seed and makes "
                "no proposer call; every other round makes one proposer call and evaluates the "
                "challenger it writes. It may change between rounds: raise it, and Continue runs the "
                "extra rounds of the same run (also after the last one).",
            },
            {
                "key": "run_dir",
                "label": "Run folder",
                "type": "path",
                "pick": "dir",
                "required": True,
                "default": "../runs/tcs",
                "help": "This run's checkpoints and records: run.json, rounds.json, the proposer's "
                "workspace, the judge's records (judge/) and the exported best/ harness. A new search "
                "needs a new or empty folder; reuse one only with Resume. It must be separate from "
                "(not inside or around) the memory, answers, papers and problem-set paths.",
            },
            {
                "key": "evaluation_workers",
                "label": "Parallel evaluations",
                "type": "int",
                "min": 0,
                "default": 1,
                "help": "How many (harness, problem) evaluations run at once. Each one is a harness "
                "run on one problem followed by one judge call. 1 = one at a time; 0 = all of them at "
                "once, however many problems there are. It may change "
                "between rounds of a run.",
            },
            {
                "key": "seed_harness",
                "label": "Seed harness (round 1)",
                "type": "path",
                "pick": "dir",
                "default": "",
                "placeholder": "../seeds/goal",
                "help": "Round 1 runs this harness without a proposer call: its harness.py and its .md "
                "and .txt files are copied into the first candidate (with seed.json and the rationale "
                "'Seeded from ...'), evaluated, and it becomes the first incumbent, so every later "
                "proposal has to beat it. A folder that holds harness.py, or the harness.py file "
                "itself: the shipped seed is ../seeds/goal (one goal run of the problem), and the "
                "best/ folder of an earlier run works too. Blank = the proposer writes round 1 as "
                "well. The seed's files are part of a run's identity.",
            },
            {
                "key": "reevaluate_incumbent",
                "label": "Re-evaluate the incumbent",
                "type": "bool",
                "default": False,
                "help": "Off: the incumbent's earlier scored evaluation of each problem is reused, so "
                "a round runs and judges only the challenger. On: the incumbent is run and judged "
                "again on every problem of the round, which uses about twice as many tokens but measures "
                "both harnesses under the same conditions.",
            },
            {
                "key": "cost_scope",
                "label": "Tokens, time and memory counted on",
                "type": "choice",
                "default": "solved",
                "choices": ["solved", "all"],
                "help": "The selection rule: the harness that solves more problems wins. With equally "
                "many solved (more than zero), the challenger wins if its weighted tokens are lower by "
                "more than the cost margin; with tokens within that margin, if its time is lower by "
                "more than the time margin; with both within their margins, if its memory (RAM) is "
                "lower by more than the memory margin; otherwise the incumbent stays. solved: each "
                "harness's tokens, time and memory are counted over the problems it solved. all: "
                "over every problem of the round.",
            },
            {
                "key": "cost_margin",
                "label": "Token margin (cost_margin)",
                "type": "number",
                "min": 0,
                "below": 1,
                "default": 0.1,
                "help": "Relative difference in weighted tokens that counts as a tie: 0.1 means a "
                "harness must use more than 10% fewer weighted tokens to win on them; within the "
                "margin, time decides. Weighted tokens: the base models' tokens of every kind, "
                "each counted with its base model's token weights (below).",
            },
            {
                "key": "time_margin",
                "label": "Time margin",
                "type": "number",
                "min": 0,
                "below": 1,
                "default": 0.1,
                "help": "Relative time difference that counts as a tie when the weighted tokens are "
                "within their margin: 0.1 means more than 10% faster wins; within the margin, memory "
                "decides. Time is the wall clock of each harness run.",
            },
            {
                "key": "memory_margin",
                "label": "Memory margin",
                "type": "number",
                "min": 0,
                "below": 1,
                "default": 0.1,
                # Written to the file only when it differs from run.py's default, so that a file saved
                # here stays readable by a run.py that predates the setting.
                "omit_default": True,
                "help": "The last tie-breaker: relative difference in memory (RAM) that counts as a "
                "tie when weighted tokens and time are both within their margins. 0.1 means a harness "
                "must use more than 10% less memory to win on it; within the margin the incumbent "
                "stays. Memory is each problem's peak resident memory of the harness run (its "
                "program, its sandbox and the base model CLIs), averaged over the problems; when "
                "either side has no memory figure this step is skipped.",
            },
            {
                "key": "sandbox",
                "label": "OS sandboxes",
                "type": "bool",
                "default": True,
                "help": "On: the proposer, the base models, the judge and the harness code run in "
                "OS sandboxes (Codex permission profiles and codex sandbox; needs the codex "
                "command on PATH, tested on macOS, not available on native Windows). The proposer "
                "reads memory, answers, the problem set and the papers folder and writes only its "
                "workspace; a harness and its base models see only their own episode folder; "
                "the judge sees nothing but an empty scratch folder. Off: only Codex's own sandbox "
                "modes and the prompts' rules apply. A Claude Code proposer or base model keeps "
                "its own sandbox and permission settings (judge files denied, network by the "
                "proposer's Shell network) either way.",
            },
        ],
    },
    {
        "section": "storage",
        "title": "Storage",
        "summary": "Long-lived folders, kept across runs.",
        "fields": [
            {
                "key": "memory_dir",
                "label": "Memory folder",
                "type": "path",
                "pick": "dir",
                "required": True,
                "default": "../memory",
                "help": "Kept across runs and never cleared automatically: every harness (source, "
                "rationale, proposals) and every evaluation (trajectory, proof, verdict.json, "
                "judge-fixed-proof.md, tokens, time and memory). The proposer reads all of it. Let only one "
                "search write to a memory folder at a time.",
            },
            {
                "key": "answers_dir",
                "label": "Answers folder",
                "type": "path",
                "pick": "dir",
                "required": True,
                "default": "../answers",
                "help": "Your reference answers, all optional: answers/<id>.md, .txt, .tex (any "
                "extension works), answers/<id> without an extension, or files under answers/<id>/. "
                "Only the proposer reads them; harnesses, base models and the judge never see "
                "them. They may change between rounds: the proposer reads them as they are at "
                "each proposal.",
            },
        ],
    },
    {
        "section": "proposer",
        "title": "Proposer (writes each challenger)",
        "summary": "The model that studies memory, answers and the research library and writes each "
        "challenger harness, through the Codex CLI or Claude Code, in the run's workspace folder. "
        "These settings may change between the rounds of a run (for example while it is paused).",
        "fields": [
            {
                "key": "backend",
                "label": "CLI",
                "type": "choice",
                "default": "codex",
                "choices": BACKENDS,
                "help": "codex: the Codex CLI, which sends to OpenAI. claude: Claude Code, which sends to "
                "Anthropic; its file tools and shell run inside Claude Code's own sandbox, with the "
                "judge's files denied. The shipped workflow.yaml uses claude; a file that leaves this "
                "key out gets codex.",
            },
            {
                "key": "command",
                "label": "CLI command",
                "type": "argv",
                "by_backend": True,
                "default": ["codex"],
                "help": "The program that starts the proposer's CLI, one argument per line; by default "
                "the backend's name. The runner adds the arguments itself (exec --json ... for Codex; "
                "--print with stream-json output for Claude Code) and sends the prompt on standard "
                "input. A first argument with a slash is a path, resolved against the folder of this "
                "file; a bare name is looked up on PATH.",
            },
            {
                "key": "model",
                "label": "Model",
                "type": "text",
                "required": True,
                "by_backend": True,
                "default": "gpt-6.1-sol",
                "suggest": SUGGESTED,
                "help": "Passed to the CLI as --model. Your login for that CLI must have access to it.",
            },
            {
                "key": "effort",
                "label": "Reasoning effort",
                "type": "choice",
                "default": "max",
                "choices": EFFORTS,
                "help": "Codex's model_reasoning_effort, or Claude Code's --effort, for the proposer.",
            },
            {
                "key": "ultracode",
                "label": "Ultracode",
                "type": "bool",
                "default": False,
                "when": {"backend": "claude"},
                "help": "Claude Code only: start the prompt with the keyword ultracode, which lets the "
                "proposer orchestrate sub-agents with the Agent and Workflow tools. Not tried against "
                "the real CLI here: the run uses --safe-mode, which the CLI says disables workflows, "
                "so check the proposal's warnings.json (ultracode_unavailable, ultracode_unused) "
                "after a first short run. It can multiply the tokens and time of every proposal. Off = "
                "one agent.",
            },
            {
                "key": "reasoning_summary",
                "label": "Reasoning capture",
                "type": "choice",
                "default": "auto",
                "choices": SUMMARIES,
                "help": "Codex: auto, concise, detailed or none. Claude Code: auto (save the thinking it "
                "exposes) or none. What is captured is saved with every call (reasoning.md) and later "
                "proposers can read it. none turns it off.",
            },
            {
                "key": "timeout_seconds",
                "label": "Timeout per proposal (s)",
                "type": "number",
                "min": 0,
                "default": 0,
                "help": "Wall-clock limit of one proposer call; 0 = unlimited. A timeout stops the run "
                "unscored, and Resume asks for the proposal again.",
            },
            {
                "key": "windows_sandbox",
                "label": "Windows sandbox",
                "type": "choice",
                "default": "unelevated",
                "choices": ["unelevated", "elevated"],
                "when": {"backend": "codex"},
                "help": "Codex only: the sandbox flavour on native Windows. Ignored on macOS and Linux.",
            },
            {
                "key": "papers_dir",
                "label": "Research library",
                "type": "path",
                "pick": "dir",
                "default": "",
                "placeholder": "../papers",
                "help": "The proposer's research library, shared across runs: index.md (a ranked "
                "summary of papers and open-source libraries) and the downloaded papers. Start "
                "research (Overview) moves everything in it but .gitkeep to the Trash and fills it "
                "anew; the proposer only reads it (read-only, index.md first), and a search "
                "creates nothing in it but the folder itself. While it is set, or web search is "
                "live, prompts/proposer_research.md is added to the proposer prompt. Blank = no "
                "library. It is not part of a run's identity, so it may change during a run.",
            },
            {
                "key": "web_search",
                "label": "Hosted web search",
                "type": "choice",
                "default": "live",
                "choices": ["disabled", "live"],
                "help": "live lets the proposer use the provider's hosted web search (Codex's, or "
                "Claude Code's WebSearch), for papers and methods. Search queries leave your machine.",
            },
            {
                "key": "network",
                "label": "Shell network",
                "type": "bool",
                "default": True,
                "help": "Network access for the proposer's shell commands, to download papers and "
                "clone open-source repositories; with Claude Code it also allows the WebFetch tool. "
                "Off: only hosted web search reaches the network.",
            },
        ],
    },
    {
        "section": "target",
        "title": "Base model (default model)",
        "summary": "The model a harness calls with llm(prompt). Each call is a fresh CLI session in "
        "the episode's working folder.",
        "fields": _student("target"),
    },
    {
        "section": "target2",
        "title": "Second base model (optional)",
        "summary": "A second model a harness can call with llm(prompt, model=<its model>). It is off "
        "while its model is blank.",
        "fields": _student("target2"),
    },
    {
        "section": "limits",
        "title": "Per-problem limits",
        "summary": "Budgets for one harness run on one problem. The proposer is told them too. The "
        "time and token limits are the workflow's, not the harness's: a problem over one is "
        "stopped at once with no output, scored 0 (LIMIT_EXCEEDED) and never shown to the judge.",
        "fields": [
            {
                "key": "max_calls",
                "label": "Max llm() calls per problem",
                "type": "int",
                "min": 0,
                "default": 0,
                "help": "Both base models together; 0 = unlimited. A goal session is one call. The "
                "call after the limit raises an error inside the harness; unless the harness "
                "handles it, the problem scores 0 (HARNESS_FAILURE).",
            },
            {
                "key": "problem_timeout_seconds",
                "label": "Time limit per problem (s)",
                "type": "number",
                "min": 0,
                "default": 0,
                "help": "Active time of one whole harness run on one problem (time spent paused or "
                "waiting to retry a call does not count); 0 = no limit. Over it, the problem is "
                "stopped with no output and rejected without the judge (LIMIT_EXCEEDED, score 0), "
                "and the search goes on.",
            },
            {
                "key": "problem_token_limit",
                "label": "Token limit per problem (weighted tokens)",
                "type": "int",
                "min": 0,
                "default": 0,
                "help": "Weighted tokens (the number the Overview shows: each kind of token "
                "counted with the base model's token weight) of all the base model calls of one "
                "harness run on one problem; 0 = no limit. Over it, the problem is stopped with no "
                "output and rejected without the judge (LIMIT_EXCEEDED, score 0), and the search "
                "goes on. A goal session reports its tokens as it goes, so it is stopped at the "
                "limit.",
            },
            {
                "key": "max_parallel_calls",
                "label": "Parallel llm() calls",
                "type": "int",
                "min": 1,
                "default": 2,
                "help": "How many llm() calls one harness run may have in flight at once, for "
                "example from threads.",
            },
        ],
    },
    {
        "section": "judge",
        "title": "Judge (critic)",
        "summary": "One Codex call per proof with tcs-prover's critic prompt (judge/prompts/): PASS "
        "and PASS_WITH_FIX score 1, REJECT scores 0. A harness that fails, or a problem over a "
        "limit, scores 0 without a judge call.",
        "fields": [
            {
                "key": "command",
                "label": "Codex command",
                "type": "argv",
                "default": ["codex"],
                "help": "The program that starts the Codex CLI for the judge, one argument per line. "
                "The judge has no tools: it sees only the statement and the proof in its prompt, in an "
                "empty scratch folder.",
            },
            {
                "key": "model",
                "label": "Model",
                "type": "text",
                "required": True,
                "default": "gpt-6.1-sol",
                "suggest": _codex_models(),
                "help": "Passed to codex exec --model.",
            },
            {
                "key": "effort",
                "label": "Reasoning effort",
                "type": "choice",
                "default": "max",
                "choices": EFFORTS,
                "help": "Codex's model_reasoning_effort for the judge.",
            },
            {
                "key": "reasoning_summary",
                "label": "Reasoning summaries",
                "type": "choice",
                "default": "auto",
                "choices": SUMMARIES,
                "help": "Which reasoning summaries Codex writes for each judge attempt "
                "(reasoning.md). none turns them off.",
            },
            {
                "key": "timeout_seconds",
                "label": "Timeout per attempt (s)",
                "type": "number",
                "min": 0,
                "default": 3600,
                "help": "Wall-clock limit of one judge attempt; 0 = unlimited. An empty, malformed or "
                "failed answer is retried once; a second failure stops the run unscored, and Resume "
                "judges the same proof again without running the harness again.",
            },
            {
                "key": "web_search",
                "label": "Hosted web search",
                "type": "choice",
                "default": "live",
                "choices": ["disabled", "live"],
                "help": "live lets the judge use hosted web search, meant only for confirming the "
                "exact statement of a result the proof cites. Search queries leave your machine.",
            },
        ],
    },
]
SECTIONS = [group["section"] for group in SCHEMA]
# Path settings run.py leaves blank when the file leaves them out (no seed, no library, no problem set
# yet). Their default here is blank too, so that saving such a file keeps its meaning; the value the
# shipped workflow.yaml uses is the field's placeholder.
BLANK_PATHS = (("benchmark", "path"), ("search", "seed_harness"), ("proposer", "papers_dir"))

# The prompt files Settings edits, in the order a person meets them: Start research (before a run),
# the proposer, the judge. `placeholders` are the names the program in `filled_by` replaces with
# their values; `strict` refuses a save without one of them (the judge would lose the statement or
# the proof), while for the others a missing one is only a warning on the page.
PROMPT_FILES = [
    {
        "path": "prompts/research.md",
        "title": "Research prompt (Start research)",
        "identity": "research",
        "placeholders": ["{task}", "{keep_top}", "{papers_dir}", "{date}"],
        "filled_by": "run.py research",
        "placeholders_help": "run.py research replaces {task} with the task of the Start research "
        "dialog, {keep_top} with its Keep the top number, {papers_dir} with the papers folder and "
        "{date} with today's date, in one pass; nothing else in the text changes. A placeholder "
        "you take out is not filled in, so that value does not reach the researcher.",
        "help": "The whole prompt of Start research (Overview): one session of the researcher, the "
        "proposer's model, which searches for papers and open-source libraries on the task, keeps "
        "the top ones in the papers folder and writes index.md there. With ultracode on, the line "
        "ultracode comes first. Each research keeps the exact prompt it sent in its records "
        "(call-001/prompt.txt).",
    },
    {
        "path": "prompts/research_task.md",
        "title": "Research task (the dialog's default)",
        "identity": "research",
        "help": "The task the Start research dialog starts with, without its outer blank lines; it "
        "takes the place of {task} in the research prompt. What you type in the dialog is used for "
        "that research only and is not saved here.",
    },
    {
        "path": "prompts/proposer.md",
        "title": "Proposer instructions",
        "identity": "proposer",
        "help": "Sent at the start of every proposer call, followed by the research instructions "
        "(prompts/proposer_research.md, when the library or web search is on), the base model "
        "settings and the per-problem limits. The main lever for what kind of harness gets "
        "designed.",
    },
    {
        "path": "prompts/proposer_research.md",
        "title": "Proposer: research instructions",
        "identity": "proposer",
        "help": "Added to the proposer prompt while the research library (papers folder) is set or "
        "hosted web search is live: how to read the library (read-only, index.md first), cite "
        "it and keep the journal of sources.",
    },
    {
        "path": "judge/prompts/critic.md",
        "title": "Judge: critic instructions",
        "identity": "judge",
        "help": "The critic's instructions (tcs-prover's critic prompt). They are put in place of "
        "{instructions} in the judge's input template, with outer blank lines removed.",
    },
    {
        "path": "judge/prompts/critic_input.md",
        "title": "Judge: input template",
        "identity": "judge",
        "placeholders": ["{instructions}", "{statement}", "{solution}"],
        "filled_by": "The judge",
        "strict": True,
        "help": "The judge's whole prompt. {instructions} becomes the critic instructions, "
        "{statement} the problem statement and {solution} the proof, all in one pass.",
    },
]
# What a change to each kind of prompt file means for a run: the research files are read only by
# Start research (run.py research), never by a search; the proposer's prompts may change between
# rounds (run.json keeps their hashes under "soft", for information); the judge's files are part of
# a run's identity (judge_sha256: its .py files, schema.json and judge/prompts/).
IDENTITY = {
    "research": "Start research only (run.py research): no search reads it",
    "proposer": "what may change between the rounds of a run (run.json soft)",
    "judge": "the judge in a run's identity (judge_sha256: judge/*.py, schema.json, judge/prompts/)",
}
# Whether a change to each kind of prompt file keeps a started run from being continued.
BLOCKS_RESUME = {"research": False, "proposer": False, "judge": True}


def missing_placeholders(item, text):
    """The placeholders of a prompt file that `text` lacks: the program in item["filled_by"]
    (critic.render_prompt for the judge, run.py research for the research prompt) fills each in."""
    return [name for name in item.get("placeholders", ()) if name not in text]


def _backend(section, data):
    """A section's backend as run.py reads it; the section's own default when it is not usable."""
    default = "claude" if section == "target2" else "codex"
    value = data.get("backend") if isinstance(data, dict) else None
    return value if value in BACKENDS else default


def _default(section, field, backend):
    value = STUDENT_DEFAULTS[backend][field["key"]] if field.get("by_backend") else field["default"]
    return copy.deepcopy(value)


def _applies(section, field, backend):
    """run.py rejects shell or ultracode with Codex, and windows_sandbox or compact_tokens with Claude Code."""
    return section not in MODELED or field.get("when", {}).get("backend", backend) == backend


def field_defaults():
    """A complete workflow as the form starts it: the shipped values, without the blank paths' values."""
    found = {}
    for group in SCHEMA:
        section = group["section"]
        backend = _backend(section, {})
        found[section] = {
            field["key"]: _default(section, field, backend)
            for field in group["fields"]
            if _applies(section, field, backend)
        }
    return found


def target2_on(form):
    """Whether the second base model is on: its section is there and its model is not blank."""
    data = form.get("target2") if isinstance(form, dict) else None
    return isinstance(data, dict) and data.get("model") != ""


def to_form(values):
    """Raw YAML mapping -> a fully explicit form (every key of every section present).

    A key the file leaves out gets what run.py would use: the model, command and token weights of a
    base model follow its backend. A missing or empty target2 section is the second base model
    switched off.
    """
    values = values if isinstance(values, dict) else {}
    form, unknown = {}, []
    for group in SCHEMA:
        section = group["section"]
        raw = values.get(section)
        raw = raw if isinstance(raw, dict) else {}
        backend = _backend(section, raw)
        known = {field["key"] for field in group["fields"]}
        form[section] = {
            field["key"]: raw[field["key"]]
            if field["key"] in raw
            else _default(section, field, backend)
            for field in group["fields"]
        }
        unknown += [f"{section}.{key}" for key in raw if key not in known]
    if not isinstance(values.get("target2"), dict):
        form["target2"]["model"] = ""  # Absent or null: run.py runs without a second base model.
    for section in values:
        if section != "workflow" and section not in SECTIONS:
            unknown.append(str(section))  # YAML keys can be numbers, dates or null.
    form["_unknown"] = unknown
    form["_workflow_ok"] = values.get("workflow") == STAGES
    return form


def _coerce(field, value):
    kind = field["type"]
    if kind == "int":
        if isinstance(value, bool):
            raise ValueError("expected a whole number")
        if isinstance(value, str):
            value = value.strip()
            if value == "":
                raise ValueError("required")
        number = float(value)
        if not math.isfinite(number) or number != int(number):
            raise ValueError("expected a whole number")
        return int(number)
    if kind == "number":
        if isinstance(value, bool):
            raise ValueError("expected a number")
        if isinstance(value, str):
            value = value.strip()
            if not value:
                raise ValueError("required")
            # As typed: 10 stays a whole number and 10.0 a decimal, the way YAML would read them.
            value = int(value) if INTEGER.fullmatch(value) else float(value)
        if not isinstance(value, (int, float)):
            raise ValueError("expected a number")
        if not math.isfinite(value):
            raise ValueError("expected a finite number")
        return value
    if kind == "bool":
        if isinstance(value, bool):
            return value
        if isinstance(value, str) and value.lower() in ("true", "false"):
            return value.lower() == "true"
        raise ValueError("expected true or false")
    if kind == "argv":
        if isinstance(value, str):
            value = [line for line in value.splitlines() if line.strip()]
        if (
            not isinstance(value, list)
            or not value
            or any(not isinstance(v, str) or not v for v in value)
        ):
            raise ValueError("expected at least one argument, one per line")
        return value
    return "" if value is None else str(value)


def _check(field, value):
    """The checks run.py makes on one value, in the words the page shows next to the field."""
    if field["type"] in ("int", "number"):
        if "min" in field and value < field["min"]:
            raise ValueError(f"must be at least {field['min']}")
        if "below" in field and value >= field["below"]:
            raise ValueError(f"must be below {field['below']}")
    if field.get("required") and not str(value).strip():
        raise ValueError("required")
    if field["type"] == "choice" and value not in field["choices"]:
        raise ValueError("choose one of: " + ", ".join(field["choices"]))


def from_form(form):
    """Form -> typed values in YAML order. Returns (values, errors); errors maps 'section.key' -> text.

    Only the keys run.py accepts for each section's backend are written. The settings of a second
    base model that is off are written as they are, without field errors: run.py does not read
    them.
    """
    values, errors = {}, {}
    form = form if isinstance(form, dict) else {}
    for group in SCHEMA:
        section = group["section"]
        data = form.get(section) if isinstance(form.get(section), dict) else {}
        backend = _backend(section, data)
        if section in MODELED and data.get("backend") not in (None, *BACKENDS):
            backend = str(data.get("backend"))  # Reported below as a field error.
        out = {}
        for field in group["fields"]:
            key = field["key"]
            if not _applies(section, field, backend):
                continue
            value = data.get(key, _default(section, field, _backend(section, data)))
            try:
                value = _coerce(field, value)
                _check(field, value)
            except (TypeError, ValueError, OverflowError) as error:
                errors[f"{section}.{key}"] = str(error)
            out[key] = value
        values[section] = out
    for section in MODELED:
        student = values[section]
        if (
            student.get("backend") == "claude"
            and student.get("reasoning_summary") not in CLAUDE_SUMMARIES
        ):
            errors.setdefault(
                f"{section}.reasoning_summary", "Claude Code supports only auto or none"
            )
    second = values["target2"]
    if second.get("model") == "":
        for key in [key for key in errors if key.startswith("target2.")]:
            del errors[key]
    elif not str(second.get("model", "")).strip():
        errors["target2.model"] = "blank; leave it empty to turn the second base model off"
    elif second.get("model") == values["target"].get("model"):
        errors.setdefault(
            "target2.model",
            "must differ from the default base model's model: a harness picks a base model by its "
            "model name",
        )
    return values, errors


def _scalar(value):
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return repr(value)
    if isinstance(value, float):
        text = repr(value)
        if "e" in text and "." not in text.split("e")[0]:
            text = text.replace("e", ".0e", 1)  # YAML 1.1 reads '1e-05' as a string.
        return text
    return json.dumps("" if value is None else str(value), ensure_ascii=False)


# Comments the emitted YAML starts with: the order of the model calls and where each prompt lives.
HOW_IT_RUNS = [
    "# " + "-" * 94,
    "# HOW A RUN WORKS (these comments only explain; the settings below choose models, limits, paths)",
    "#",
    "# A run is search.iterations rounds. Each round runs the four steps of `workflow:` in this order:",
    "#",
    "#  1. sample    Choose the round's problems from benchmark.path: all of them (batch_size 0) or a",
    "#               random draw of batch_size.",
    "#  2. propose   Round 1 has no model call: it starts from the seed harness, search.seed_harness.",
    "#               Later rounds: the PROPOSER (section proposer) reads memory/, answers/ and papers/",
    "#               and writes a new challenger harness. Its prompt: prompts/proposer.md (plus",
    "#               prompts/proposer_research.md when it may research).",
    "#  3. evaluate  Every problem of the round is solved by the challenger harness, and by the",
    "#               incumbent (the best harness so far) too when search.reevaluate_incumbent is true;",
    "#               otherwise the incumbent's earlier results are reused. All problems run at once",
    "#               when search.evaluation_workers is 0. For one problem, in this order:",
    "#                 a. The harness's solve(problem, llm) runs. The seed makes ONE call,",
    "#                    llm(PROMPT, goal=True): a Codex goal session of the BASE MODEL (section",
    "#                    target) that works until it marks the goal complete. Its prompt is the",
    "#                    PROMPT text in <search.seed_harness>/harness.py. A harness the proposer",
    "#                    writes may make several calls, with its own prompts; llm(prompt, model=...)",
    "#                    reaches the second base model (section target2).",
    "#                 b. From outside the harness, section limits is enforced: a problem over",
    "#                    problem_timeout_seconds or problem_token_limit is stopped with no output and",
    "#                    scores 0 (LIMIT_EXCEEDED); it is never shown to the judge.",
    "#                 c. The text the harness returns goes to the JUDGE (section judge): one Codex",
    "#                    call whose prompt is judge/prompts/critic_input.md, filled with the problem",
    "#                    statement, the text and the instructions in judge/prompts/critic.md.",
    "#                    PASS and PASS_WITH_FIX score 1, REJECT scores 0.",
    "#  4. select    The challenger replaces the incumbent if it solves more problems. With equally",
    "#               many solved: if it used more than cost_margin fewer weighted tokens; then more",
    "#               than time_margin less time; then less memory. Otherwise the incumbent stays.",
    "#",
    "# Any interruption (usage limit, outage, Stop) saves everything, including the Codex thread ids,",
    "# and pauses the whole run until you press Continue. search.iterations and the pause-after-round",
    "# setting of the Start dialog decide where the run stops.",
    "# " + "-" * 94,
]
# The step of HOW_IT_RUNS each section is used in.
USED_IN = {
    "benchmark": "step 1 (sample)",
    "search": "every step",
    "storage": "step 2 (propose) and the memory the proposer reads",
    "proposer": "step 2 (propose)",
    "target": "step 3a (the harness's llm() calls)",
    "target2": "step 3a (llm(prompt, model=...))",
    "limits": "step 3b (limits)",
    "judge": "step 3c (judge)",
}


def emit_workflow_yaml(values, *, note=""):
    """Write an explicit, commented YAML. Strings use JSON quoting, which YAML reads unchanged."""
    lines = [
        "# Meta-harness workflow settings, written by the web UI (python ui/web_ui.py).",
        "# Paths may be absolute or relative to the folder of this file.",
    ]
    if note:
        lines.append("# " + note)
    lines += ["", *HOW_IT_RUNS, "workflow: [sample, propose, evaluate, select]"]
    for group in SCHEMA:
        section = group["section"]
        lines += ["", f"# {group['title']}: {group['summary']}"]
        if section in USED_IN:
            lines.append(f"# Used in: {USED_IN[section]}. See HOW A RUN WORKS above.")
        lines.append(f"{section}:")
        data = values.get(section, {}) if isinstance(values.get(section), dict) else {}
        for field in group["fields"]:
            key = field["key"]
            if key not in data:
                continue
            value = data[key]
            if field.get("omit_default") and value == field["default"]:
                continue  # run.py fills in its default for a key the file leaves out.
            if field["type"] == "argv":
                # A value that failed its field check can still reach a preview: show it, do not fail.
                items = value if isinstance(value, list) else [value]
                rendered = "[" + ", ".join(_scalar(v) for v in items) + "]"
            else:
                rendered = _scalar(value)
            if section == "target2" and key == "model" and value == "":
                rendered += "  # blank: the second base model is off"
            lines.append(f"  {key}: {rendered}")
    return "\n".join(lines) + "\n"


def load_yaml(path):
    """Returns (text, mapping, error) and never raises.

    A file that cannot be opened, is not UTF-8, is not valid YAML or is not a mapping is described in
    `error`. Text that is not UTF-8 is still returned (with the unreadable bytes replaced), together
    with whatever settings can be read from it, so the file can be opened and repaired here.
    """
    try:
        data = Path(path).read_bytes()
    except (OSError, ValueError) as error:  # ValueError: a NUL character in the path.
        return "", {}, f"The file could not be opened: {error}"
    not_utf8 = ""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as error:
        if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
            text = data.decode("utf-16", errors="replace")
            not_utf8 = "The file is saved as UTF-16."
        else:
            text = data.decode("utf-8", errors="replace")
            line = data.count(b"\n", 0, error.start) + 1
            not_utf8 = (
                f"The file is not UTF-8 text: line {line} holds the byte 0x{data[error.start]:02x}, "
                "shown here as �."
            )
        not_utf8 += " run.py reads these files as UTF-8 and rejects this one; saving it from here writes UTF-8."
    try:
        loaded = yaml.safe_load(text)
    except yaml.YAMLError as error:
        return text, {}, not_utf8 or f"YAML syntax error: {error}"
    except Exception as error:  # noqa: BLE001 -- PyYAML lets ValueError (the date 2026-99-99), RecursionError and others through.
        hint = (
            " Put quotes around a value that looks like a date or a number but is not a valid one."
            if isinstance(error, ValueError)
            else ""
        )
        problem = f"YAML cannot read a value in this file ({type(error).__name__}: {error}).{hint}"
        return text, {}, not_utf8 or problem
    if not_utf8:
        return text, loaded if isinstance(loaded, dict) else {}, not_utf8
    if loaded is None:
        return text, {}, "The file is empty."
    if not isinstance(loaded, dict):
        return text, {}, "The file must contain a YAML mapping."
    return text, loaded, ""


RESOLVED = (  # The settings run.load_config resolves against the folder of the workflow file.
    ("benchmark", "path"),
    ("search", "run_dir"),
    ("search", "seed_harness"),
    ("storage", "memory_dir"),
    ("storage", "answers_dir"),
    ("proposer", "papers_dir"),
)
# Context name of each resolved setting (context["paths"]).
PLACES = {
    ("benchmark", "path"): "benchmark",
    ("search", "run_dir"): "run_dir",
    ("search", "seed_harness"): "seed_harness",
    ("storage", "memory_dir"): "memory_dir",
    ("storage", "answers_dir"): "answers_dir",
    ("proposer", "papers_dir"): "papers_dir",
}
COMMANDS = ("proposer", "target", "target2", "judge")


def resolve_paths(values, yaml_path):
    """Mirror run.load_config's path resolution so the UI can read artifacts without launching Python 3.11."""
    base = Path(yaml_path).resolve().parent

    def resolve(section, key):
        value = (
            (values.get(section) or {}).get(key) if isinstance(values.get(section), dict) else None
        )
        if not isinstance(value, str) or not value.strip():
            return ""
        try:
            return str((base / value).resolve())
        except (OSError, ValueError, RuntimeError):
            return ""  # For example a NUL character: run.py cannot resolve it either, and says so.

    values = values if isinstance(values, dict) else {}
    return {place: resolve(section, key) for (section, key), place in PLACES.items()}


def benchmark_kind(path):
    """'folder', 'file' or 'missing' for a resolved problem-set path; '' when none is set."""
    if not path:
        return ""
    try:
        if os.path.isdir(path):
            return "folder"
        return "file" if os.path.isfile(path) else "missing"
    except (OSError, ValueError):
        return "missing"


def _folder(base):
    """The folder relative paths start from: `base`, or the folder holding it when it is a workflow file."""
    base = os.path.abspath(str(base))
    if base.lower().endswith((".yaml", ".yml")) or os.path.isfile(base):
        base = os.path.dirname(base)
    return os.path.realpath(base)


def rebase_paths(values, old_base, new_base):
    """A copy of `values` (form or typed values) for a workflow file that moves to another folder.

    Every relative path run.py resolves against the workflow file's folder is rewritten so that, read
    from `new_base`, it reaches the place it reached from `old_base`: the settings in RESOLVED, and
    the first element of every role's command (proposer, both base models, judge) when it contains a
    slash (a bare name is looked up on PATH and stays). Absolute and blank values are left alone.
    Each base may be the folder or the workflow file in it.
    """
    result = copy.deepcopy(values)
    if not isinstance(result, dict):
        return result
    try:
        old, new = _folder(old_base), _folder(new_base)
    except (OSError, ValueError):
        return result

    def moved(value):
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            return value  # Blank, or not a path at all (run.py rejects a NUL character too).
        try:
            written = os.path.join(old, value)
            target = os.path.realpath(written)
            if os.path.realpath(os.path.join(new, value)) == target:
                return value  # An absolute path, or one that already means the same place.
            # The path as written first, so the name of a linked folder is kept where that is right.
            for candidate in (os.path.normpath(written), target):
                relative = os.path.relpath(candidate, new)
                if os.path.realpath(os.path.join(new, relative)) == target:
                    if os.sep != "/" and "\\" not in value:
                        relative = relative.replace(os.sep, "/")  # Keep the style the file used.
                    return relative
        except (OSError, ValueError):
            # On Windows a folder on another drive, which only an absolute path reaches.
            return os.path.normpath(os.path.join(old, value))
        return target

    for section, key in RESOLVED:
        if isinstance(result.get(section), dict) and key in result[section]:
            result[section][key] = moved(result[section][key])
    for role in COMMANDS:
        section = result.get(role)
        command = section.get("command") if isinstance(section, dict) else None
        if isinstance(command, str):  # A form may hold the command as text, one argument per line.
            command = section["command"] = [line for line in command.splitlines() if line.strip()]
        first = command[0] if isinstance(command, list) and command else None
        if isinstance(first, str) and ("/" in first or "\\" in first):
            command[0] = moved(first)
    return result


def short_label(path):
    """Repository-relative when inside it; otherwise the last three path components."""
    path = Path(path)
    try:
        return str(path.resolve().relative_to(ROOT.resolve()))
    except (OSError, ValueError, RuntimeError):
        parts = path.parts
        return str(path) if len(parts) <= 4 else ".../" + "/".join(parts[-3:])


def _spelling(path):
    """A path as text for comparing names: absolute, one Unicode form, letter case ignored."""
    return unicodedata.normalize("NFC", os.path.abspath(str(path))).casefold()


def same_file(path, known):
    """Whether `path` is the file `known`, decided by identity rather than by how it is spelled.

    When both exist the disk decides: another letter case on the usual macOS and Windows disks, a
    link, or another route to the same folder all reach one file. While one of them does not exist,
    a name that differs at most in letter case counts as the same, because on those disks writing
    it would write `known`. Never raises.
    """
    try:
        return os.path.samefile(str(path), str(known))
    except (OSError, ValueError):
        pass  # One of them does not exist (or is not a usable path).
    try:
        return _spelling(path) == _spelling(known)
    except (OSError, ValueError):
        return False


def _same_folder(path, known):
    """Strictly the same existing folder. Used where a match allows a write, so spelling is not enough."""
    try:
        return os.path.samefile(str(path), str(known))
    except (OSError, ValueError):
        return False


def is_template(path):
    """One of the shipped workflow templates, under any spelling."""
    return any(same_file(path, WORKFLOWS / name) for name in TEMPLATES)


def list_configs(extra=()):
    """Workflow files the selector offers: workflows/*.yaml, demo runs, and recently opened paths."""
    found, seen = [], set()

    def add(path, kind):
        try:
            path = Path(path)
            key = str(path.resolve())
            if key in seen or not path.is_file():
                return
            modified = path.stat().st_mtime
        except (OSError, TypeError, ValueError, RuntimeError):
            return  # Gone since it was listed, or a damaged entry in the recent list.
        seen.add(key)
        label = short_label(path)
        found.append(
            {
                "path": key,
                "label": label,
                "kind": kind,
                "template": is_template(path),
                "modified": modified,
            }
        )

    if WORKFLOWS.is_dir():
        names = sorted(WORKFLOWS.glob("*.y*ml"), key=lambda p: (is_template(p), p.name))
        for path in names:
            add(path, "workflow")
    demo = ROOT / "runs" / "ui-demo"
    if demo.is_dir():
        for path in sorted(demo.glob("*/workflow.yaml"), reverse=True):
            add(path, "demo")
    for path in extra:
        add(path, "recent")
    return found


def writable_config(path, recent=()):
    """Where the UI may save a workflow file, and why not otherwise."""
    try:
        path = Path(path).resolve()
    except (OSError, TypeError, ValueError, RuntimeError):
        return "That is not a usable file path."
    if path.suffix.lower() not in (".yaml", ".yml"):
        return "Workflow files must end in .yaml or .yml."
    template = next((name for name in TEMPLATES if same_file(path, WORKFLOWS / name)), "")
    if template == path.name:
        return (
            f"{path.name} is a shipped template and is kept read-only here. "
            "Use 'Save as' to write your own copy (for example workflows/workflow.local.yaml, which is git-ignored)."
        )
    if template:
        return (
            f"{path.name} differs from the shipped template {template} only in letter case, or is a link to it. "
            "On most disks that is the template itself, and templates are kept read-only here. Save under a "
            "different name, for example workflows/workflow.local.yaml, which is git-ignored."
        )
    if not path.parent.is_dir():
        return f"Folder does not exist: {path.parent}"
    allowed = [WORKFLOWS]
    for entry in recent:
        try:
            allowed.append(Path(entry).resolve().parent)
        except (OSError, TypeError, ValueError, RuntimeError):
            continue  # A damaged entry in the recent list allows nothing.
    demo = ROOT / "runs" / "ui-demo"
    if not any(_same_folder(path.parent, folder) for folder in allowed) and not any(
        _same_folder(parent, demo) for parent in path.parents
    ):
        return (
            "For safety the UI only writes workflow files inside workflows/ or next to a workflow file "
            "you have already opened here."
        )
    return ""


class Preferences:
    """The UI's own small state: access token, chosen interpreter, recent files."""

    def __init__(self, directory=STATE_DIR):
        self.directory = Path(directory)
        self.path = self.directory / "preferences.json"
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass
        self.data = {}
        if self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self.data = loaded
            except (OSError, ValueError):
                self.data = {}
        if not isinstance(self.data.get("token"), str) or len(self.data["token"]) < 32:
            self.data["token"] = secrets.token_hex(24)
            self.save()

    def get(self, key, default=None):
        return self.data.get(key, default)

    def set(self, key, value):
        self.data[key] = value
        self.save()

    def save(self):
        temporary = self.path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(self.data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        try:
            os.chmod(temporary, 0o600)
        except OSError:
            pass
        temporary.replace(self.path)

    def remember_config(self, path):
        recent = [p for p in self.data.get("recent_configs", []) if p != str(path)]
        self.data["recent_configs"] = ([str(path)] + recent)[:12]
        self.data["last_config"] = str(path)
        self.save()


def stamp():
    return time.strftime("%Y-%m-%d_%H-%M-%S")
