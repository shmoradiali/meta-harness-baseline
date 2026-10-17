# TCS meta-harness

This project searches for a better proof-writing harness. In the current CLI contract, a harness
is a standalone Python program that invokes the installed Codex CLI, manages its own sessions,
and writes a solution to a requested output file. A proposer writes and improves that program;
the evaluator runs it on the problems and a judge reviews the resulting proofs. The proposer of
each later round continues in the same CLI conversation, reads the allowed evaluation records,
and writes a better harness.

The current shipped workflows require `HARNESS_API = "codex-cli-v1"` in `harness.py`. The older
`solve(problem, llm)` interface remains available for historical workflows, with its behavior
clearly scoped below. New CLI harnesses receive no `llm` callback and need no repository imports.

One YAML file, the workflow file, selects the models, outer workflow, limits and proposer/judge
prompts. The candidate Python program owns the base model's prompts and orchestration.
`runner/run.py` reads the workflow and evaluates that candidate.

**Version 3** (`workflows/workflow.v3.yaml`, in git history since 2026-10-17, explained in [META_HARNESS_V3.md](META_HARNESS_V3.md))
is a search that measures what it changes. It has three tiers of problems: search problems scored
by repeated runs, campaign problems graded against their answers with a dossier carried from round
to round, and held-out test problems. A run stopped at its limit has its `ANSWER.md` judged. An
incumbent harness is kept, and a gate decides whether each candidate replaces it.

## Current harness contract: standalone Codex CLI

A harness folder contains `harness.py`, whose module declares the literal
`HARNESS_API = "codex-cli-v1"`, plus any permitted supporting source or prompt files. The evaluator
starts it as a command with exactly four arguments:

```sh
python harness.py --problem /absolute/problem.md --output /absolute/ANSWER.md \
  --model YOUR_FIXED_MODEL --reasoning-effort YOUR_FIXED_EFFORT
```

The seed's optional `--codex /path/to/codex` selects the executable, and its optional
`--sub-agents true --agent-threads N` (defaults `false` and 1) its sub-agents. Copying
[seeds/goal/harness.py](seeds/goal/harness.py) outside this repository works with Python's standard
library and an installed, authenticated Codex CLI; it was implemented against CLI 0.160.0.
The complete seed is linked below rather than embedded here.

The proposer owns the orchestration: CLI subprocesses, `exec` or app-server sessions, prompts,
context, continuations, retry logic, helpers, and permitted CLI settings. The seed visibly runs
`subprocess.Popen([codex, "app-server", "--stdio", ...])`, initializes JSON-RPC, starts or resumes
its persistent thread, sets a goal, starts turns, and reads events. There is no hidden `run_goal`
behind the current interface. A proposer can replace that loop. Each CLI process may open one root thread;
additional roots use separate processes within `max_parallel_calls`. Native subagents are
threads of their root's process: their events, server requests and usage pass and count with
it, while the candidate's own requests address only the root.

Fixed for the run: the model, the reasoning effort, the service tier (`fast`), the provider,
approvals, the sandbox and permissions, and the subagents' model and effort. The first three are
frozen in `fixed-base-model.json` (an earlier run's file that also lists `sub_agents` and
`agent_threads` is still accepted; those are no longer frozen); changing them requires a new run
folder. Subagents get `agents.default_subagent_model` and `agents.default_subagent_reasoning_effort`
= the fixed model and effort, `features.multi_agent_v2.expose_spawn_agent_model_overrides=false`
hides `spawn_agent`'s model and effort fields (Codex 0.160.0 still applies them if a call passes
them), and the legacy `features.multi_agent` stays off; the transport applies these last. A
subagent whose thread or spawn call reports another model, effort or provider stops its CLI
process at once (a missing field is unknown, not a mismatch); one whose rollout shows another
model or effort makes the call's usage partial. Either way the run fails with all its usage kept.
These are experiment inputs, not model or proposer decisions; a request to change one is refused.

Free for the harness: subagents on or off and the agent thread counts, `agents.enabled`,
`agents.max_threads`, `features.multi_agent_v2.enabled` and
`features.multi_agent_v2.max_concurrent_threads_per_session` (integers 1 to 16), as `-c` flags or
in a thread's `config` on `thread/start`, `thread/resume` and `thread/fork`. The workflow's
`models.base_model.sub_agents` and `agent_threads` (the total concurrent agents, root included)
are only the defaults the transport applies before the candidate's settings; a new thread
inherits its process's `-c` choices. Filesystem/network permissions, authentication, protected
records, and measurement settings stay outside candidate control.

[runner/cli_episode.py](runner/cli_episode.py) supplies a transparent CLI transport: it validates
the candidate's command and RPC settings, applies evaluation isolation, and forwards the real
CLI's stdout/stderr. It does not choose prompts, set goals, start turns, or continue a goal for
the candidate. The harness runs in its `mh_harness` sandbox; the real CLI it asks for runs with
the evaluator's own rights (its private Codex home, `cli-inputs/`, `cli-outputs/`), in no outer
sandbox: macOS refuses a nested `sandbox_apply`, so inside one every shell command of the model
failed with exit 71 (round 1 of `cost-opt-top10-20261014`). Codex confines the model's commands
itself with the `mh_base_model` permission profile (the working folder and the episode's temp
folder writable, no network unless the step's `network` is true), given as `-c` flags and as
`permissions` in `thread/start`,
`thread/resume` and `thread/fork`. `runner.cli_transport_sandbox: true` puts the outer profile
(`mh_cli_transport`) back, with a warning: the model then has no working shell. Codex 0.160.0
keeps the `-c` flags of one command level only, the last that has any (`codex -c a=1 exec -c b=2`
drops `a`), so every `-c` flag goes after the subcommand (`exec`, `exec resume|fork`,
`app-server`): the run's defaults first (`runner.codex_settings`, the base model's
`reasoning_summary`, `web_search`, sub-agent defaults and `compact_tokens` as
`model_auto_compact_token_limit`), the candidate's own next (those it gave before the subcommand
too), the fixed ones last. Until 2026-10-15 the defaults stood before the subcommand and Codex
dropped every one: round 1 of `cost-opt-top10-20261014` ran with reasoning summary `none` (empty
`reasoning.md`), Codex's own personality text and compactions at 200-450k tokens
(archive/costopt-fixes-20261015/review-fixes/ shows both layouts offline, for `exec` and
`app-server`, against a local stand-in model). An app-server thread inherits its process's
settings, but its own config replaces whole tables of them, so `thread/start`, `thread/resume` and
`thread/fork` get a config that starts from the process's settings (a file setting excepted), then
the candidate's thread config, the protected settings last (a protected table whole).
[runner/cli_policy.py](runner/cli_policy.py) defines the permitted options;
[runner/cli_observer.py](runner/cli_observer.py) passively observes the real event stream and
reconciles saved session usage, including subagents, compaction and interrupted/retried work.
Missing or inconsistent usage stays marked partial and prevents an unverified low cost from
being accepted as complete accounting. Codex's own retries (an app-server `error` with
`willRetry: true`, an exec `Reconnecting...` notice) are notes (`observer.json` "retries"), not
partial: the rollout still decides coverage. A pause (Pause, a usage limit, an outage) stops the
running CLI processes; each one's journal entry (state `paused`) and `observer.json`
("stopped_by_pause", "stop_effects") record it. After Continue such a call counts only when that
pause is the episode's recorded one and its observer accounts for every response up to the stop:
the stop explains its exit code, a turn or model-work request in flight, and the account's refusal
that caused a usage-limit pause, nothing else. The token profile counts these calls as
`pause_stopped_calls` (a request in flight at the stop may be unrecorded), not
`usage_may_be_missing`. A turn that Codex itself gives up on with a transient provider error (the
legacy rule, `goal.classify`: not the usage limit and not a permanent error) is settled the same
way when the call is otherwise certified (its rollout covers every response reported live, no RPC
error, model/effort mismatch or interrupt the harness asked for): the failed turn, its error, and
for `exec` its exit code 1 are `observer.json` "provider_effects", the turn is listed in
"provider_failures", and the profile counts `provider_failed_turns` (the failed request may be
unrecorded), not `usage_may_be_missing`. The harness's retry then completes the run. Permanent
errors and a usage limit outside a recorded pause still fail. The profile's summary and the round
table also show `retries`. A process that asked for no model work (no `turn/start`, `turn/steer` or
`thread/compact/start`; every `exec` asks) and exited cleanly has a certain zero, but a run still
needs a paid call. So has a thread whose session file holds neither a request nor a counter (a
pause before its first response): a resumed thread starts from zero, and the profile counts the
certified thread from its session file. The profile is not a substitute for a provider invoice. The native launcher preserves the
configured provider in a private Codex home and disables project configuration overrides.
Unknown executable wrappers fail visibly; configure a native Codex executable in that case.

The seed checkpoints the thread next to the requested output and retries connection/provider
failures or app-server crashes every 600 seconds indefinitely, using the same saved thread.
Only a complete root goal, a successful completed root turn, and its nonempty final message
publish the answer. A failed call's error text, a child's answer, or a goal that remains active
does not satisfy this completion check. The judge separately checks completeness and mathematical
correctness of the claimed solution.

Offline tests use an actual subprocess with a scripted fake CLI to check standalone execution,
fixed settings, continuations, reconnection and final-output handling. These checks do not claim
a live paid model validation.

## Layout

The root holds six files and these folders:

| Path | What it holds |
| --- | --- |
| `README.md`, `META_HARNESS_V3.md`, `COST_OPT.md`, `pyproject.toml`, `requirements.txt`, `.gitignore` | the six files (`META_HARNESS_V3.md` explains version 3, `COST_OPT.md` the cost-opt search) |
| `runner/` | the runner. `run.py` is the command line. `workflow.py` reads the YAML, `yamledit.py` edits it without losing comments, `engine.py` walks a flow, `steps.py` has the step kinds, `trash.py` archives a folder's contents (or moves them to the macOS Trash). `cli_episode.py`, `cli_policy.py` and `cli_observer.py` provide the current CLI transport and accounting. `runtime.py`, `goal.py` and `appserver.py` also support managed ask sessions and legacy callbacks. `tokenprofile.py` writes the token profiles of harness runs. `resources.py`, `limits.py` measure memory and the weekly limit. `import_v1_run.py` imports a run of the old format |
| `ui/` | the web UI (`python ui/web_ui.py`) |
| `prompts/` | the long texts the YAML refers to: `proposer.md`, `research.md`, `research_task.md`, `judge.md`, `judge_retry.md`, `judge_schema.json`; for v3 also `proposer_v3.md`, `grader.md`, `grader_retry.md`, `grader_schema.json`; for cost-opt also `proposer_costopt.md`, `judge_costopt.md`, `research_costopt.md`, `research_task_costopt.md` |
| `workflows/` | the workflow file. `workflow.yaml` is the only one shipped: the cost-opt top-eight run (it was `workflow.costopt-top10.yaml`; the other workflow files were removed on 2026-10-17 and are in git history, e.g. `git show e038b8b:workflows/workflow.v3.yaml`). `workflow.local.yaml` is yours (git-ignored) |
| `datasets/`, `papers-evolution/` | v3's data set (`datasets/v3/`: search, campaign, test, answers), the cost-opt data set (`datasets/costopt/`: problems, test, answers, `MANIFEST.json`) and the harness-evolution library (git-ignored, like `jobs/`) |
| `seeds/` | the standalone starting harness: `seeds/goal/` (also used by v3; see The seed harness) |
| `jobs/` | your problems, one file each (see [jobs/README.md](jobs/README.md)) |
| `answers/` | reference answers, read by the proposer only |
| `papers/` | the research library: `index.md` and the papers it keeps |
| `runs/` | the records of runs: one folder per search run, named by you (`runs/tcs2/`; `folders.run` names the current one), and `runs/research/` (one folder per research session). See Runs below |
| `tests/` | offline tests |
| `archive/` | old material, and the runs you deleted (`archive/deleted-runs/`) |

Git tracks the code, prompts, shipped workflows, documentation, `seeds/goal/`, and selected
regression tests. Private jobs, answers, papers, runs, other seeds, datasets, and archives remain
ignored (an empty `.gitkeep` file keeps most of them as folders).

## Quick start

You need Python 3.11 or newer, and the Codex and Claude Code command line programs, logged in.
Claude Code runs the proposer and the researcher. Codex runs the base model and the judge, and it
also sets up the sandboxes. The seed uses Codex's goal feature through
`codex app-server`.

```bash
python3.11 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
```

Put each problem in `jobs/<id>.md` (`.txt` and `.tex` work too, and so does a file without an
extension). Put a reference answer, if you have one, in `answers/`. Copy `workflows/workflow.yaml`
to `workflows/workflow.local.yaml` and change what you want. Then:

```bash
.venv/bin/python -B runner/run.py check    --config workflows/workflow.local.yaml
.venv/bin/python -B runner/run.py search   --config workflows/workflow.local.yaml [--pause-after N]
.venv/bin/python -B runner/run.py research --config workflows/workflow.local.yaml [--new]
.venv/bin/python -B runner/run.py render   --config workflows/workflow.local.yaml --text NAME [--values JSON]
python ui/web_ui.py
```

- `check` makes no model call and writes nothing. It prints the file's warnings, the path each flow
  would walk, the problems it finds, the state of each records folder and what Continue would do
  next. `--json` prints the same for the web UI.
- `search` and `research` run the flow of that name. The same command starts a flow and continues
  it. `search --pause-after N` pauses once round N is over. `research` continues the newest
  session that has not finished. `research --new` starts a new one.
- `render` prints a text of the file with its `{placeholders}` filled from `--values`.
- Without `--config`, the command reads `workflows/workflow.yaml`.
- Exit code 0 means the flow finished, paused or is blocked. The console says which, and how to
  go on. Exit code 1 means the YAML file cannot be read, another `run.py` works in the same
  records folder, or there is a bug. Exit code 2 is a wrong command line. Exit code 130 is a
  second Ctrl+C.
- The web UI is a window onto the records and a remote control: start, pause, continue, edit the
  workflow file and its prompts, start research. A run never needs it. A run started in a terminal
  looks the same in the UI as one the UI started. See [ui/README.md](ui/README.md).

## The workflow file

This section is the summary of every key. The commented reference file that was
`workflows/workflow.yaml` until 2026-10-17 is in git history (`git show e038b8b:workflows/workflow.yaml`),
as are `workflow.smoke.yaml` and `workflow.v3.yaml`; where this README describes what those files
do, it means the versions in that commit. `run.py check` lists every default it used, so no value
is hidden.

**Sections.** `version: 2`, then:

| Section | What it holds |
| --- | --- |
| `folders` | names for paths: `run` (the search's records), `problems`, `answers`, `papers`, `research`. A relative path is relative to the folder of the YAML file |
| `models` | the fixed model policy and how managed model sessions are called: `backend` (`codex` or `claude`), `command`, `model`, `effort` (`low` to `max`; Codex also `ultra` on the models that offer it: `xhigh` per agent for gpt-6.1-sol and gpt-6-astra, `max` for the others, handing work to sub-agents only with `sub_agents: true`), `reasoning_summary`, `timeout_seconds`, `web_search`, `env`, `fast`, and for Codex `sub_agents` and `agent_threads` (total concurrent agents, root included; default 1). The current CLI interface freezes model, effort and `fast` per run; for it `sub_agents` and `agent_threads` are only defaults the harness may change. A base model also has `tools`, `shell`, `ultracode`, `compact_tokens` and the four `price_*` token weights. A Codex model may reach its model with an API key instead of the Codex login: `api_key` (the key, or `file:PATH`, a file that holds it, which keeps it out of git and the records; a relative PATH is from the workflow file's folder), `api_url` (the endpoint, default `https://api.openai.com`; Codex posts to `<api_url>/v1/responses`, `/v1` not added twice, a trailing `/responses` cut) and `api_header` (one more request header, not a secret: `Name: value` with a space after the colon, or a bare value of CLIProxyAPI's `X-CLIProxy-Source`); the key goes into the CLI's environment only, never a record, a command line or the model's commands, and the route (provider and base URL) is in each call's launch.json. The endpoint must also serve Codex's standalone web search (`<api_url>/v1/alpha/search`, as CLIProxyAPI does), and the calls get the account's model catalog (the trusted Codex home's `models_cache.json`, frozen into `<records>/private/codex-models.json` at the run's first call) so that windows and model settings are the login's. `shell_env` names variables the model's commands get (a base model's commands have only PATH, HOME, TMPDIR, TMPPREFIX and LANG besides): never a secret, since the CLI's command line and the records show them. `call_options` belongs only to the legacy callback API described below; it does not authorize changing the current fixed policy |
| `limits` | the limits of one harness run: `problem_timeout_seconds`, `problem_token_limit`, `max_parallel_calls` (0 means no cap). There is no limit on the number of calls |
| `flows` | the graphs: `search` and `research` |
| `steps` | what the nodes do |
| `texts` | every text a model is given |
| `runner` | the runner's own mechanics: sandbox (and `cli_transport_sandbox`, off: see the current harness contract), retries, goal sessions, the Claude environment, Codex settings (and Codex's sub-agent settings), what no model may read |

Any other top-level key is plain data that formulas can read.

**Flows.** A flow is a small graph. It starts at `start`. A node runs its `steps` in order and then
follows `next`: a node name, `end`, or a list of choices `{if, go, label}` of which the first whose
`if` holds is taken. `variables` are the flow's values. A node with `new_round: round` starts a
new round: first a planned pause may pause the flow there, then `round` goes up by one. `run.py
check` walks each flow without running anything and prints the path, for example "Propose and
Evaluate for rounds 1-9, then Propose, Evaluate and Final evaluate for round 10".

The search flow, in the order the user asked for:

```
        +-----------+              +------------+   last round   +------------------+
  ----> |  Propose  | -----------> |  Evaluate  | -------------> |  Final evaluate  | --> end
        +-----------+ <----------- +------------+                +------------------+
                        next round
```

A round is one Propose and one Evaluate.

- Propose, round 1, with a seed (`seed_harness` is set): the step `use_seed` copies the seed
  harness. Nothing is proposed.
- Propose, every other case: the step `proposal` continues one proposer session across the run
  (`resume_session: true`, `session_scope: run`). Each round supplies its full current prompt
  and writes new `src/harness.py` and `rationale.md` in the workspace. With no seed, round 1
  starts this conversation too.
- Evaluate: the step `harness` copies the harness into the round's records (the frozen copy), and
  the step `evaluation` runs it on every problem.
- After `rounds` rounds (10 in `workflow.local.yaml`, 4 in `workflow.yaml`) comes Final evaluate. It is provisional and
  runs no new evaluation. It only chooses the harness to hand over: the round with the most solved
  problems, then the fewest weighted tokens on the problems it solved, then the later round. The
  chosen round's frozen harness is copied to `rounds/NN/handover/`.
- "Pause after round N" pauses after round N's evaluation, before round N+1's Propose.

The research flow has one node with two steps. `clear_papers` moves everything in `papers/`
except `.gitkeep` into `folders.papers_archive` (`archive/papers/<date and time>/`). Nothing is deleted:
the web UI's Library page lists the archived libraries and has a Restore button that brings one back. `find_papers` is one researcher session that downloads papers
and writes `papers/index.md`. Each research session has its own folder in `runs/research/`.

**Steps and kinds.** Every step has a `kind`, and may have `title`, `if` (when it does not hold,
the step is skipped), `let` (named values worked out in order, each seeing the ones above it, for
`set` and `save` to read; a step with a marker keeps them in it; a let named like a section, a
step, the for_each's item, an output of its step or a flow variable hides that name, and is a
warning), `set` (flow variables to change: every `set` formula sees the variables as they were
before the step), `save` (files to write) and `private` (everything it writes goes under
`private/`, which no model can read).

| Kind | What it does | Outputs |
| --- | --- | --- |
| `copy` | copies a folder into the step's records | `folder`, `from`, `files` (name to sha256) |
| `for_each` | runs inner steps (`do`) for each item of `items`, `parallel` items at a time (0 means all), and sums them up with `summary` | the `summary` values |
| `run_harness` | runs a harness on one problem. With `api: codex-cli-v1`, it requires the literal API marker and runs the standalone CLI program with the fixed model policy. Legacy configurations can still run `solve(problem, llm)`. Optional: `network` (default false; true: the codex-cli-v1 harness process and its base model's commands reach the network, through the `mh_harness` and `mh_base_model` profiles; what outside services they use is not metered; a legacy harness stays offline), `draft` (a file name in the working folder, or none: when the run returned no text, the output `draft` is that file as the run left it, a limit included, read from the records' copy of `work/`; over 400,000 bytes it is not read, with a warning), `carry` (`{name: folder}`: a folder carried from run to run of a problem; a new run starts with a copy in its working folder (the kept version, else the latest of its history, else an empty folder), and its records keep that copy in `solver-NNN/carried/<name>/`; a run that ends scored puts its version back, every earlier version kept in `<folder>.history/NNN/`; links, hard-linked files and files over `runner.copy_limit_mb` are never carried, and a version in which no file is left never replaces a kept one that holds files; partial copies a crash left behind are removed; an error is a warning, and `result.json` is always written; a formula giving none carries nothing; give each problem its own folder) | `status` (`ok`, `limit`, `candidate_error`, or `discarded`: a codex-cli-v1 run that failed for a reason that is not the harness's, its own telemetry or a provider failure Codex names, which the evaluation leaves out of every average; a passing run whose measurement the evaluator cannot certify is discarded by the workflow's formulas), `output`, `draft`, `calls`, `seconds`, `tokens`, `memory_peak_mb`, `usage`, `limit`, `error`, `folder`, `profile` (the summary of the run's token profile: `ok`, `complete` (every call read from its session file, so its compaction requests are counted), `weighted_all`, `weighted_counted`, `compaction_weighted`, `weighted_real`, `interruption_weighted`, `interruptions`, `requests`, `compactions`, `calls`, `routes`, `shares` with `reasoning`, `output`, `web`, `shell`, `tool_outputs`, `turn_inputs`, `system_prefix`, `compaction`, `cache_misses`, `other`, and `sources`; a formula reads `solver.profile.weighted_all` or `solver.profile.shares.reasoning`; `{ok: false, error}` when there is none) |
| `ask` | one session of a model with a prompt from `texts`: a single call (the judge) or an agent with tools and folders (the proposer, the researcher). A `schema` holds the answer to a JSON object | `text` or the fields of the answer, `attempts`, `workspace`, `folder`, `calls`, `session` |
| `compute` | named values from formulas | the names it computes |
| `choose` | picks one round by ordered figures and copies one of its folders | `round`, `folder`, `files`, `ranking` |
| `trash` | moves a folder's contents to the macOS Trash, or with `to:` into an archive folder | `moved`, `trash_name`, `in_trash` |

In the search flow, the evaluation of one problem is four inner steps: `solver` (`run_harness`),
`judge` (`ask`, private), `verdict` (`compute`) and `result` (`compute`). The judge runs only when
the harness returned a proof. A problem that goes over a limit is `LIMIT_EXCEEDED` and is not
judged (in `workflow.yaml`; `workflow.v3.yaml` judges the `ANSWER.md` such a run left).

**Formulas.** Every value that is worked out is a formula: `if`, `items`, `values`, `set`,
`compute`, `save`, `summary`, `index`, `from`, `harness`, `problem`, `limits`, `prompt` and more.
The language is small: names, numbers, `"texts"`, `true`, `false`, `none`, `== != < <= > >=`, `in`,
`and`, `or`, `not`, `+ - * /` (`+` also joins two texts or two lists), `A if CONDITION else B`,
lists, and the functions `len`, `strip`, `same_text`, `first`, `problems_in`, `today`,
`repeat(list, k, tag)` (each item k times as `<id>-<tag><n>`, with `base` = the first id and
`rep` = n: independent runs of one problem) and `assign(list, name, value, ...)` (each item with
fields set, e.g. a tier or the harness to run). A `summary` line is `count`, `sum`, `mean`, `max`,
`min` or `distinct` (how many different values, e.g. problems solved at least once), with an
optional `where`. A name is a section (`folders.run`), a flow
variable (`round`), the current item (`problem.id`), `step` (the step's own fields), or the output
of an earlier step of the same round or problem (`solver.status`). Reading the outputs of a step that
did not run is an error. Anything else is refused when the file is read.

**Texts.** `texts.<name>` is a string, or `{file: ../prompts/x.md}` for a long text. The path is
relative to the YAML file's folder, and the file is used exactly as stored, its final line break
included. A step sends a text with `prompt: texts.<name>` and fills its `{placeholders}` from
`values`. Each `{name}` is replaced once, left to right. Inserted text is never searched again.
Every other brace stays as written, so LaTeX and JSON are safe. A value that is not a text goes in
as JSON. A prompt file that cannot be read is a warning, and the step that needs it pauses.

The runner adds one line to a prompt, only when a step or a Claude base model has `ultracode:
true`: the line `ultracode` and a blank line before the prompt. That is the keyword that turns on
Claude Code's sub-agent tools. The call's `prompt.txt` is exactly what was sent. Such a session's
`--settings` also have `"ultracode": true`: in `--print`, Claude Code 2.1.301 adds nothing for the
keyword alone, and the setting is what puts "Ultracode is on" in the session's instructions (its
`--effort` stays as given; checked 2026-10-17).

| Text | Used by | Placeholders |
| --- | --- | --- |
| `proposer_prompt` (`prompts/proposer.md`) | step `proposal` | `round`, `records`, `problems`, `answers`, `papers`, `web_search`, `network`, `base_models`, `limits`, `objective_max_chars` |
| `proposer_continue`, `proposer_incomplete`, `proposer_lost` | step `proposal`: a same-round interruption, an incomplete output, or the legacy step-scope lost-session fallback (run scope blocks instead); a new round sends its full current `proposer_prompt` | none; `proposer_incomplete` has `missing` and the step's values, `proposer_lost` `prompt`, `calls` and the step's values |
| `research_prompt`, `research_task`, `research_continue`, `research_incomplete`, `research_lost` | step `find_papers`: the prompt, the Start research dialog's task, a resumed session, a session resumed because it ended without `index.md`, a new session in place of a lost one | `task`, `keep_top`, `papers_dir`, `date`; `research_incomplete` also `missing`, `research_lost` also `prompt` |
| `judge_prompt`, `judge_schema`, `judge_retry`, `judge_previous_*`, `judge_blank_bugs`, `judge_continue` | steps `judge` and `verdict` | `statement`, `solution`; the retry has `prompt`, `schema`, `previous` |
| `grader_prompt`, `grader_schema`, `grader_retry`, `grader_continue` (`workflow.v3.yaml`) | step `grader` (campaign items) | `statement`, `reference`, `work`, `inherited` (the dossier the run started with), `status`; the retry has `prompt`, `schema`, `previous` (it is `judge_retry` without web search) |
| `goal_*` | the goal sessions of step `solver` | `prompt` in `goal_resume_long_prompt` |
| `call_continue`, `call_lost` | the plain `llm()` calls of step `solver`: a resumed session, a new session in place of a lost one | `prompt` (the harness's prompt) |

## Records

Everything a flow writes goes in its records folder (`folders.run`, for example `runs/tcs2/`).

```
runs/tcs2/
  run.json            {version: 2, id, flow, workflow, created, imported}
  now.json            where the flow is: running, paused (and why) or finished
  pause-after.json    a planned pause (only while planned)
  cancelled.json      the web UI's Cancel ended this run (only then; see Runs below)
  warnings.jsonl      every warning, one JSON object per line
  .lock               held while a run.py works in this folder
  workspace/          the proposer's working folder, kept from round to round
  rounds/
    index.md, index.json     the run index
    01/
      use_seed/, use_seed.json      the seed copy (round 1 with a seed)
      proposal/, proposal.json      the proposer's session (every other round): call-NNN/
                                    for each CLI call (call-002 resumes call-001's session after
                                    a pause), session.json (the session's id), set-aside-001/
                                    (the previous round's src/ and rationale.md), rationale.md
      harness/, harness.json        the frozen harness the round evaluated
      evaluation/                   items.json, one folder per problem, and token_profiles.md
                                    and .json: the round table of the runs' token profiles
      evaluation.json               the round's totals
    10/handover/, handover.json     the harness chosen at the end
  private/            no model can read this folder
    rounds/01/evaluation/problem_<id>/judge-NNN/   the judge's records
    workflow/                       a copy of the workflow file (and its prompt files) per change
  sandbox/            the running harness episodes (removed when each ends)
```

**Markers.** A folder `X/` has finished when `X.json` exists next to it. Nothing else marks
progress. A step's marker holds its outputs and what it set. Continue reads markers: a finished
step never runs again. An item of a `for_each` has its own folder and marker
(`problem_<id>.json`). The marker of a private step's outputs is in `private/` at the same path.
An item of a private `for_each` (v3's test) has one marker, in `private/`, with every output.

**A problem's folder** (`rounds/NN/evaluation/problem_<id>/`): `problem.md` (the statement),
`solution.md` (what the harness returned; none when it returned nothing), `verdict.json` (the
judge's decision: score, category, verdict, edits, bugs), `judge-fixed-proof.md` (a repaired proof,
for `PASS_WITH_FIX`), `result.json` (score, category, calls, seconds, tokens, memory, usage, limit,
error, `solver_dir`, `judge_dir`) and `solver-NNN/`: the trajectory, with `harness.log`, `work/`
(what the base models left in their working folder), `result.json` (the run's own: status, tokens,
usage, ..., and `profile`, the summary of its token profile), `token_profile.md` and
`token_profile.json` (Token profiles, below) and `call-NNN/` records. In the current CLI interface these record actual CLI processes; in legacy runs they record `llm()` calls. A Codex call's
folder also holds `rollout.jsonl`, a copy of Codex's own session file of the call's thread, and a
call with options of its own `base_instructions.md` (What `llm()` does). A problem that was run
again has several `solver-NNN/` folders. The last one is the scored run.

**Token profiles.** The current CLI observer includes reported retries and compaction in its accounting and rejects incomplete coverage; see the current contract above. The descriptions of older `tokens.weighted` values and excluded compaction below explain historical records. At the end of every harness run (and at its pause: the profile so far) the
runner writes `solver-NNN/token_profile.md` and `token_profile.json` (runner/tokenprofile.py; it
never fails a run: a failure is a warning). They say where the run's weighted tokens went, request
by request:
- `weighted_all` counts every model request of the run once, Codex's compaction requests included
  (Codex does not report them, so `tokens.weighted` and the token limit leave them out);
  `weighted_counted` is the same without them (what Codex reports), `compaction_weighted` the
  difference. Each request is counted once, by its own record, also across a pause and its resume;
  the reconciliation at the end of `token_profile.md` compares the result with what each call's
  `usage.json`, `state.json` and `result.json` say (runs recorded before 2026-10-12 can show two
  faults of the runner's own counting of resumed calls there, fixed since).
- `weighted_real` is `weighted_all` without what interruptions added (`interruption_weighted`):
  when the runner resumes a call (Continue after a pause, a retry after a provider failure), the
  call's first request re-reads fresh what the provider's cache held; that request is billed at
  the cache rate for what it would have found cached without the interruption. The "Interruptions"
  table of `token_profile.md` shows each resumed call. The profile also lists each call's route
  (the endpoint or built-in provider recorded in `launch.json`; unknown for some older calls)
  and whether its token counts came back with the account's usage limits. Both goal and exec calls
  inherit `OPENAI_BASE_URL`; a goal session also reads the Codex home's provider configuration.
- The parts (`shares`, of `weighted_all`): reasoning, visible output (file writes, commands,
  messages, the final answer), web results, shell outputs, other tool outputs, turn inputs (the
  prompts, the goal's continuations), the system prefix (Codex's own instructions and tools), the
  compaction (its requests and the summaries read back), cache misses, other. Each part is split
  into what it cost as output, as fresh input when first read, and as cached input carried along
  by every later request until the next compaction.
- `token_profile.md` begins with that table and, for each part, the harness choices and the call
  options that act on it; then what stands out, the calls (with their own options), web and
  shell, the costliest requests and tool outputs with excerpts, the timeline and the
  reconciliation. `token_profile.json` has every request.
- Its sources, for each Codex thread, the first that has the requests: the call folders'
  `rollout.jsonl`, Codex's session file in the Codex home (`CODEX_HOME`, else `~/.codex`:
  `sessions/`), a goal call's `appserver.jsonl` (no compaction requests, no web result sizes),
  then `usage.json` (totals only, split by token kind: input is "other"). `sources` in the
  summary says how many calls came from each, and `complete` is true when every call came
  from a session file (a copy or the Codex home's), so that its compaction requests are counted.

At the end of a `for_each` step whose items ran harnesses, the step's folder gets
`token_profiles.md` and `token_profiles.json`: one row per run (the latest try of each item), the
pooled parts, and, for items made by `repeat()`, the mean, lowest and highest per problem (per
problem and `repeat()` tag, such as `<id>-c` and `<id>-i`, when the step's items have several
tags). A private step's table is in `private/` with its records; a private inner step's runs are
left out of a public step's table. `tokenprofile.py SOLVER_DIR` and `tokenprofile.py --aggregate`
write the same files by hand.

**Categories.** `PASS` and `PASS_WITH_FIX` score 1. `REJECT` scores 0. `LIMIT_EXCEEDED` (over the
time or token limit) and `HARNESS_FAILURE` (the harness raised, crashed or returned no text) score
0 too. `workflow.v3.yaml` adds `LIMIT_PASS`, `LIMIT_PASS_WITH_FIX` and `LIMIT_REJECT`: the limit
stopped the run and its `ANSWER.md` was judged (kept as `draft.md`). A `LIMIT_PASS` scores 1 when
the flow variable `draft_counts` is true, else 0.

**The run index** (`rounds/index.md` and `index.json`) is written at every start and after every
step. It is built from the YAML and the markers only. It holds, for each round, the folders of the
steps that finished and the totals of each `for_each` (problems, solved, the count of each
category, tokens, weighted tokens, seconds, calls). It also holds a table of problems against
rounds (category, weighted tokens and seconds, with a mark where a statement changed), the state of
the flow and what Continue does next. The proposer reads it first.

**now.json** is rewritten whenever the flow starts, pauses or ends. `state` is `running`, `paused`
or `finished`. A pause has a `reason` (`requested`, `interrupted`, `blocked`), a `message`,
`after_round` (the last round whose every step finished) and, when a step is blocked, what blocks it.

## Pause, continue and warnings

**Warnings, not refusals.** A check that fails is a warning: printed as `Warning: ...`, kept in
`warnings.jsonl` with where it came from, and shown in the web UI. The flow goes on. Examples: a
problem file that cannot be read, problems that changed since the last round, a harness that breaks
its contract, a CLI finding such as a denied tool. Only two things stop a command at once: the
YAML file cannot be read, or another `run.py` already works in the same records folder (its
`.lock`). A start keeps the file's warnings about what its flow uses (its steps, their models)
and the file-wide ones; `run.py check` lists every warning of the file, each on a line
`Warning: <text> (<place>)`, and `check --json` names the flows each concerns (`flows`). Another
`run.py` that runs a flow touching the same folders is a warning where it matters: when a step
that uses those folders starts, one line per other run, naming its steps.

**A step that cannot run** pauses the flow with the reason, and Continue runs it again after you
fix it. Examples: no `harness.py`, no problems, a CLI that is not installed, the judge failing every
attempt, a prompt file that is missing. One failed problem does not stop the others. When all have
ended, the flow pauses with the list, and Continue runs only those.

**What pauses the flow and saves everything:** Ctrl+C, SIGTERM or a closed terminal; Pause in the
web UI (one SIGINT); a reached usage limit; a CLI that is signed out; an outage that lasts longer
than `runner.retries.give_up_after_seconds` (unless it is `null`); `--pause-after N`. Running problems get
`runner.retries.pause_grace_seconds` to save themselves. A second Ctrl+C ends the process at once.
What was saved stays.

The cost-optimization workflow uses `waits_seconds: [600]` and `give_up_after_seconds: null`:
transient server and connection failures retry every ten minutes indefinitely. Failed attempts
keep their records and token usage, and retry waiting is excluded from problem time limits.
Pause, cancellation, usage limits, sign-outs and permanent request errors still take effect.

**Continue** is the same command: `run.py search --config FILE`. The runner walks the flow from its
start and uses the markers:

1. A step or item with a marker never runs again, whatever the YAML now says. Finished work is
   not paid for twice. The marker is written the moment the work is done, before `set` and `save`.
2. `compute` steps are worked out again whenever they are reached.
3. A copy is made once. A later change to its source does not change it.
4. The YAML is read again at every start. A changed definition applies to every step that has not
   finished. The runner keeps a copy of the file in `private/workflow/` and prints a note listing
   what changed. An edit is never refused.
5. A step added to a node runs when the walk reaches it, also in earlier rounds, with a warning.
6. `rounds` can be raised or lowered while the flow is paused.

**Retries.** A call that fails for a passing reason (the provider is unavailable, the network, a
stall, an unexplained exit) is tried again after 30, 60, 120 and then 300 seconds, for 900 seconds
of waiting at most (`runner.retries`). Then the flow pauses. A reached usage limit, or a signed-out
CLI, pauses at once. HTTP 400, 404 and 422 (the provider refuses the request) fail at once. Waiting
does not count against a problem's time limit. A retry goes on in the session of the attempt that
failed. A paused harness run resumes: its finished `llm()` calls are answered from the records at
no cost, and a call that was running goes on in its own session (Sessions, in "What the runner
does by itself"). Its `result.json` lists the pauses it went on after (`resumed`): a note, not a
warning. A harness run whose run.py did not end properly is a warning. A call stopped by a pause,
the usage limit or an outage says so in its `error.json` (`type` Interruption, with what it failed
with as `cause`).

**Limits of one problem.** `limits.problem_timeout_seconds` is active time (a pause or a retry wait
does not count). `limits.problem_token_limit` is weighted tokens over all its calls. When either
is exceeded the harness run is stopped at once and returns no text: in `workflow.yaml` the
problem is `LIMIT_EXCEEDED`. A `run_harness` step with `draft` reads one file the run left in
its working folder, and a workflow may judge it (`workflow.v3.yaml` judges `ANSWER.md`). A
harness can see what it has spent (`llm.budget()`, in "What the runner does by itself"), but it
cannot catch the stop.

## Runs: names, Cancel, History, Delete

A run is one search, kept in its own records folder. `folders.run` names the folder of the
current run, for example `../runs/tcs2`. The folder that holds it, `runs/`, is the runs folder. A
run's name is its folder's name. A folder there is a run when it holds `now.json`, or a run of the
old format. Anything else, such as `runs/research/`, is not a run.

- **Cancel** (web UI) ends the current run for good. It writes `cancelled.json` in the run's
  folder: when, by whom, the last round that was over, and the state. Nothing is moved or deleted.
  The run stays in `runs/` with all its records.
- **Start a new run** (web UI). When the current run is cancelled, is of the old format, or there
  is none yet, Start asks for the run's name. It sets `folders.run` to that name in the same runs
  folder (`../runs/` and `tcs3` make `../runs/tcs3`) and keeps the rest of the workflow file as it
  is. Round 1 runs in the new folder.
- **History** (web UI) lists every run of the runs folder, newest first: its name, whether it is
  the current one, its state (running, paused, blocked, interrupted, stopped, finished, cancelled
  or old format), when it was created and last active, its rounds, and the problems solved in each
  round. **View** shows the run's index, or a summary of an old run's rounds.
- **Delete** (web UI) is the only way a run leaves `runs/`. It moves the run's folder to
  `archive/deleted-runs/<name>-<YYYYMMDD-HHMMSS>/`, with a `deleted.json` that says when and from
  where. Nothing is erased. To bring a run back, move its folder back to `runs/<name>/`.
- While a `run.py` works in a run's folder (it holds the `.lock`), the run cannot be cancelled or
  deleted: pause it first. This is the lock rule, the same one that stops a second `run.py`.

From a terminal:

```bash
.venv/bin/python -B runner/run.py check  --config workflows/workflow.local.yaml
.venv/bin/python -B runner/run.py search --config workflows/workflow.local.yaml
```

- `check` says of a cancelled run: `cancelled <when> (after round N of M); a new run needs a new
  records folder (folders.run)`. `check --json` gives the marker as `cancelled` (null for a run
  that was not cancelled), and `next` still says what Continue would run.
- `search` on a cancelled run continues it, as asked, with a warning. The runner never writes or
  removes `cancelled.json`.
- To undo a Cancel, delete `cancelled.json` from the run's folder (and set `folders.run` back to
  that folder if a new run was started since). The web UI then offers Continue again.
- For a new run, set `folders.run` in the workflow file to a new folder (`run: ../runs/tcs3`), then
  run `search`. Round 1 runs there.

## Managed ask sessions and legacy callback compatibility

The following mechanics describe the runner-managed proposer, researcher and judge sessions,
and historical `solve(problem, llm)` harnesses. They do not insert a callback or a hidden goal
loop into a `codex-cli-v1` harness. For that interface the current CLI contract above and
`runner/cli_episode.py` apply. Each managed call keeps its exact prompt (`prompt.txt`),
command (`launch.json`) and settings (`request.json`).

**Fixed flags.**

- `codex exec`: no `--ephemeral` (the session is kept, see Sessions below; only an ask step with
  `resume_session: false` gets it, unless its model has `sub_agents: true`),
  `--ignore-user-config`, `--ignore-rules`, `--skip-git-repo-check`, `--json`, `--output-schema`
  when the step has a schema (also on `exec resume`), and `-c` settings: `approval_policy="never"`,
  no history, no update check, the model's effort and web search, `runner.codex_settings`. With
  `runner.sandbox: true`, a Codex permission profile gives the call the folders it may read and
  write. Without it, Codex's own `--sandbox` mode. A resumed session ends with `resume <thread> -`.
- A Codex model's `sub_agents: true`: every call of the model (exec or goal session) gets
  `agents.default_subagent_reasoning_effort` = the model's effort, then `runner.codex_sub_agents`,
  after `runner.codex_settings` so that they win: `agents.enabled=true`,
  `features.multi_agent_v2.enabled=true` and, in the shipped files, spawn_agent without its model
  and effort arguments and Codex's own delegation text for the effort `ultra`, word for word. So
  each sub-agent runs at the model's effort. A goal session's thread gets them as nested tables of
  its config (Codex refuses a dotted key there, and its tables replace the flags'). Such an exec
  call runs without `--ephemeral` (a sub-agent forks the call's saved thread), so Codex keeps the
  call's threads in its home (`~/.codex/sessions`, or the call's `CODEX_HOME`). Codex reports a
  call's tokens without its sub-agents, so the runner adds them from Codex's session files: each
  names the thread that started it, and holds one record per request with the root turn it served.
  A goal session also counts the token reports of the sub-agents' own threads as they come (for
  the token limit), and after the session takes a sub-agent's file where it holds more (a report
  comes only after a request's tool calls end). `usage.json` then has one more record per
  sub-agent (its counts and `"sub_agent": {thread_id, agent_path, parent_thread_id, model,
  effort}`), and the token limit and the weighted tokens count them all, weighed with the model's
  prices. A sub-agent whose tokens cannot be found, or that ran another model or effort, is a
  warning of the call; it never fails the call. A sub-agent that hits the account's usage limit
  pauses the run, as the main agent would (an exec call keeps its answer). `request.json`
  records `sub_agents` and the settings given (`sub_agent_settings`).
- `codex app-server` (goal sessions): the same settings, `--enable goals`, no MCP server of your
  Codex configuration (each is switched off by name), `approvalPolicy` never. When the server asks
  the runner something, the runner answers with the error "This client answers no request from
  the server.", which Codex may show to the model. A goal thread also gets `features.goals`,
  `notify=[]` and `include_apps_instructions=false`.
- `claude -p`: `--print --output-format stream-json --verbose --include-partial-messages`,
  `--session-id <a new id>` or `--resume <id>` (see Sessions below; `--no-session-persistence`
  only for an ask step with `resume_session: false`), `--safe-mode --restricted`, `--add-dir` for
  the folders a step reads or writes, its temp folder and its saved tool outputs,
  `--strict-mcp-config` with no server, `--permission-mode` (`default` for an ask session with
  tools: its environment is scrubbed, and Claude Code then runs it in that mode whatever is asked;
  `dontAsk` for a base model), `--tools`, `--model`, `--effort`, and a `--settings` JSON.
  The settings turn off hooks, memory and connectors; allow only the step's tools; deny MCP,
  Skill and, unless the step has `ultracode`, Agent; deny reading the hidden paths; enable the
  Bash sandbox with its filesystem rules ("How, for Claude Code" below); and give an ask
  session's shell `bashOutputMaxChars` 128,000 (the CLI's most; 30,000 by default). A step with
  `network: true` reaches every host: WebSearch, WebFetch (allowed as `WebFetch(domain:*)`) and
  the shell alike, since Claude Code's rule for WebFetch opens every host to the shell's proxy too
  (checked with 2.1.289). `runner.network_sites` would add hosts to that list and limits nothing;
  the shipped files have none. A step without network has none: its shell reaches no host.
- A model's `fast: true`: Codex gets `-c service_tier="priority"` (its Fast tier; a goal thread's
  config too, and a thread that the server does not put in that tier is a warning), Claude Code
  `"fastMode": true` in `--settings` (Opus models only; it draws on the account's usage credits,
  extra usage, and stays off where they are off); `request.json` records `fast`.
- A harness runs as `codex sandbox -P mh_harness -C <work> python -I -B -X utf8 boot.py harness.py`:
  it reads its bundle, writes its working folder and its temp folder (its `TMPDIR`), has no
  network (unless the step's `network` is true) and sees only a few variables of the environment.
- Every CLI process (Codex, Claude Code, a goal session's app-server) gets of run.py's own
  environment only what the programs need, as a harness gets only its own: `PATH`, `HOME`, the
  user and locale, `TMPDIR`, `CODEX_HOME` and `CLAUDE_CONFIG_DIR`, the XDG folders, proxies and
  certificates, and the variables that sign a CLI in with a key or a token or point it at another
  endpoint (`ANTHROPIC_API_KEY`, `CLAUDE_CODE_OAUTH_TOKEN`, `OPENAI_API_KEY`, ...;
  `runtime.CLI_VARIABLES`). Nothing else of the program that started run.py (a terminal, the web
  UI, a Claude Code session) reaches it: no SSH agent socket, no messaging or session token. A
  variable a CLI needs beyond these goes into the model's `env` in the workflow file.

**Sessions.** Every model call keeps its session: Claude Code's (`--session-id`, given before the
CLI starts) and Codex's thread (no `--ephemeral`; its id is saved as soon as Codex prints it), and
its working folder. Nothing in a working folder is moved or removed before a call resumes (an ask
step's `move_aside` works only when the step starts: the proposer's last `src/` and `rationale.md`
go to `set-aside-001/` when a round's proposal begins, never on a Continue). Whatever stops a call
(a Pause, a usage limit, an outage longer than the retry window, the CLI or run.py killed, the
machine asleep), it goes on in that same session: Continue resumes it in the next call folder
(`claude --resume <id>`, `codex exec resume <id>`), sent the step's `continue_prompt`, and its
final message is the call's answer. A retry after a failure that passes resumes the session of the
failed attempt too. Every kind of call does so:

- an ask step (the proposer, the researcher, the judge, any other): `resume_session` (true by
  default) keeps the session; `session.json` in the step's folder (an inner step's: its try folder,
  `judge-NNN/`) names it. A judge stopped in the middle of an attempt resumes that attempt's
  thread, still held to its schema; an unusable answer still gets a new session with
  `retry_prompt`. A session that ended by itself without a `must_exist` path pauses the flow, and
  Continue resumes it with `incomplete_prompt` (the proposer's names what is missing).
  `resume_session: false` keeps the old way: no kept session, and a Continue starts a new one from
  the prompt, after `move_aside` (`run.py check` warns).
  `session_scope` defaults to `step`, which keeps separate sessions for separate round/attempt
  folders. All shipped proposal steps set `session_scope: run`: the first proposal creates the
  conversation and later rounds resume that exact thread with their fully rendered current
  prompt and environment facts, including the new round, incumbent and record paths.
  Same-round interruptions append `continue_prompt` to that round's full prompt; missing outputs
  append `incomplete_prompt`. Each round still has its own prompt, call and usage records;
  `rounds/NN/proposal/session.json` records the shared thread id, and `move_aside` still runs once
  at that round's start.
  A missing thread or exhausted context blocks run-scoped sessions instead of silently creating
  a replacement. The CLI may compact the existing conversation. A new run folder starts a new
  proposer conversation. Run scope requires `resume_session: true`, an explicit stable
  workspace, and a node-level ask step. Judges and researchers retain their default step scope.
- a harness's plain `llm()` call: the episode's journal (`state.json`) keeps each call's session id;
  when the harness, started again, asks for a call that had not finished, that call's session is
  resumed with the run_harness step's `continue_prompt`.
- a goal session (`llm(..., goal=True)`): its Codex thread, as `goal_session` says.

For step-scoped sessions and legacy callbacks, a replacement session starts when the old one
is unavailable: the CLI says it has no such session, its
context window is full (Codex: `context_length_exceeded`, "ran out of room in the model's context
window"; Claude Code: "Prompt is too long"), or it was never kept (records of an earlier runner
version). A call gets one new session in place of a full one; when that one fills up too, the call
fails. The new session runs in the same working folder, is sent the step's `lost_prompt` (the
prompt with a note that a session was cut off, and for the proposer where its records are; a step
without one, such as the judge, sends its prompt), and a warning names the call. A call whose CLI
never started (it printed nothing) is simply made again. If run.py itself was killed during a
call, its CLI (in a process group of its own) may still be running: the next start of run.py
stops it (What a call leaves running, below), and before the step or the harness run goes on
(whether its next call resumes that session, replaces it, or is never asked for again), the runner
checks again (`launch.json` names its pid and start time), with a warning.

Each call's `request.json` has `session: {id, resume, kept, resumed_from, replaces, restored}`:
the call it resumed or the lost one it replaces, and the running total the CLI restored. Both CLIs
report a resumed session's figures as running totals (Claude Code its result's `modelUsage` and
`total_cost_usd`, Codex its `turn.completed`), so the runner takes off what the CLI restored: for
Claude Code the last `cost-state` of the session's own file (written when a run ends by itself or
by SIGTERM, not when it is killed), else what the session's earlier calls had reported. Each
call's `usage.json` counts what that call spent, once. The CLIs keep the sessions in their homes
(`~/.claude/projects`, `~/.codex/sessions`, or the `CLAUDE_CONFIG_DIR` and `CODEX_HOME` of a
model's `env`), and nothing removes them. The weekly-limit view, which reads `~/.codex/sessions`
for what the rest of the account used, leaves out the run's own threads by their working folder
(under `runs/`).

**What a call leaves running.** A model's commands may start processes that outlive the call: a
server in the background, a `nohup` or `setsid` job, a daemon. Every process the runner starts
carries tags in its environment, and passes them on to everything it starts: `MH_RUN` (the run's
records folder), `MH_EPISODE` (a harness run's `solver-NNN` folder) and `MH_CALL` (one attempt of
one call, or one launch of a harness; `launch.json` keeps it as `tag`). The runner sweeps for them
(runner/leftovers.py):

- at the end of each call attempt, also one that failed, hit a limit or was paused: the CLI
  itself when it still runs (with everything below it), then what still carries the attempt's
  `MH_CALL`, or was left behind in an ask session's own working and temp folders (a folder counts
  only for a process whose parent has ended);
- at the end of each harness run and at its pause, before its folders are copied or deleted: what
  carries its `MH_EPISODE`, or was left behind in its folder in the sandbox;
- at every start of run.py: what carries the run's `MH_RUN`, or was left behind in its records
  folder or its sessions' temp folders (a run.py that crashed, was killed, or was force stopped).

A sweep freezes what it finds (SIGSTOP), lists again, kills it (SIGKILL) and checks that it is
gone. It touches only processes of this user whose tag or folder is the run's. What it found is
kept in `leftovers.json` in the call's, the harness run's or the records folder (`{at, when, found,
killed, stuck, gone, errors}`, each process with its pid, command, folder, start, the state it was
found in and tags). A warning is written only when something had to be killed (or could not be).
A process stuck while exiting (state
`UE`: no signal can end it, a restart clears it) is reported as stuck, never as killed. The web UI's
leftover check uses the same code.

**Who can see what.** For every session the runner computes the paths it may not read and records
them in the call's `request.json` (`hidden`).

| Who | Reads | Writes | Network |
| --- | --- | --- | --- |
| Harness code | its bundle, `problem.md` | the episode's working folder | none |
| Base models | the working folder | the working folder | web search only |
| Proposer | the run's `rounds/`, `jobs/`, `answers/`, `papers/`, `runner/` (read only) | its workspace and its temp folder | web search; every host for its shell and WebFetch when the step has `network: true` |
| Researcher | nothing of this project | `papers/`, its working folder and its temp folder | web search; every host for its shell and WebFetch |
| Judge | the statement and the proof in its prompt | nothing | web search |

Hidden from every session: inside the repository, everything off the way to the folders the step
may use (the runner's code but from the proposer, `ui/`, `tests/`, `workflows/` with the YAML,
`prompts/` with the judge's prompt, `seeds/`, `.git`); the `private/` and `sandbox/` folders of the
records folder and of every folder next to it; the YAML file and the prompt files it names; every
folder of `folders` the step does not use; `runner.never_readable` (credentials such as `~/.ssh`
and `~/.codex`). A Claude session cannot use a folder whose name has `(` or `)` (a deny rule
cannot name it): the step pauses and says which.

**How, for Claude Code.** A session's file tools and its shell get the same places. The file
tools reach only the working folder and the `--add-dir` folders (`--restricted`): the step's
folders, the session's temp folder and its saved tool outputs; deny rules keep them out of the
hidden paths inside those folders and keep the read-only folders unchanged. A hidden path outside
them gets no rule: the file tools cannot open it anyway, and a rule for each project folder of
`~/.claude/projects` would make the command too long to start. The shell runs in Claude Code's sandbox,
whose reads are an allowlist: the home folder and the machine's temp folders (`/tmp`,
`/var/folders`, `/var/tmp`) are denied, and only the working folder, the step's folders, the temp
folder, the saved outputs and `runner.repository_readable` (`.venv`) are opened again; a hidden
path inside an opened folder is denied again by name. The system's folders (`/usr`, `/opt`,
`/Library`, ...) stay readable. It writes only the working folder and the folders the step may
write.

- The temp folder: `/private/tmp/mh-<run>-<hash>`, one per session (a short path: Claude Code
  makes sockets there), made empty before each call and removed after it. Claude Code gets it as
  `CLAUDE_CODE_TMPDIR`, and the shell's `TMPDIR` is a folder in it. Claude Code's own temp folder
  `/private/tmp/claude-<uid>`, which every Claude Code session of the user shares (scratch files
  and task outputs, copies of records among them), is hidden. A Claude base model with a shell
  gets a temp folder of its own for each call.
- Saved tool outputs: a command's output longer than `bashOutputMaxChars`, and a file that
  WebFetch fetched (a PDF), are saved in `<Claude Code's folder>/projects/<working folder>/<session
  id>/tool-results/`, and the model gets a preview and the path. The session may read that folder
  (read only), also after a resume. The runner makes it before the call, to grant it, and removes
  it after the call while it is still empty.
- After each call, the empty `.claude/.cc-writes` folders that Claude Code makes where a command
  ran are removed from the folders the session may only read.
- The model is told these facts in a workflow text: an ask step's `environment_prompt`
  (`texts.proposer_environment`, `texts.research_environment`) is sent after its prompt, in the
  first message of each new session, and again at each new round for `session_scope: run`;
  run.py fills `{temp}` and the step's current values. It also says that the tools SendMessage and Monitor do not exist here (the CLI
  answers a call of one with "No such tool available": `refused_tools` in the call's
  `warnings.json`, no warning). `texts.research_environment` speaks of Claude Code's tools: a
  Codex researcher's step leaves `environment_prompt` out.

**How, for Codex and the harness.** A Codex session and a harness run under a permission profile,
an allowlist of folders. Codex 0.160.0 adds `/private/tmp` and `/private/var/tmp` to every
profile, even one that writes nothing (the judge's), though no flag asks for them: the runner's
profiles deny them (`:slash_tmp`, `/private/var/tmp`) and the folder `TMPDIR` names (`:tmpdir`),
unless the call has a temp folder of its own (an ask session's; a harness run's, which its base
models' calls share): then `TMPDIR` is that folder, granted write. A deeper entry wins over these
denials, so a working folder under `/private/tmp` stays writable. macOS's `mktemp -t` and
`mktemp -d` write to the user's own temp folder under `/var/folders`, which no profile grants (as
before); a template in the folder `TMPDIR` names, and Python's `tempfile`, work.

These were checked on 2026-10-09 with Claude Code 2.1.289 against a local stand-in of the
Messages API on 127.0.0.1 (a temporary home and Claude Code folder; no model service was called):
a scripted session ran each command and file tool and the runner's records were read. Codex
0.160.0's profiles were checked with `codex sandbox` (tests/test_sandbox.py).

**Measured.** Tokens by category per call, per model and per problem: fresh input, cached input,
cache writes, output and reasoning. Weighted tokens are the unit of the token limit and of the
handover: `fresh + cached x w_cached + cache_write x w_write + (output + reasoning) x w_out`, with
each weight a `price_*` setting divided by `price_input` (only the ratios matter), worked out with
the prices of the model that made each call when the harness run ends. Each harness run's token
profile (Token profiles, under Records) splits them by where they went, and also counts Codex's
compaction requests, which Codex does not report (`weighted_all`). Time is active time. Memory
is the resident memory of each running episode, sampled every 10 seconds
(`solver-NNN/resources.jsonl`, peak in `resources.json`). While a flow runs, `monitor.jsonl` gets a
line every 10 seconds with the run's memory and the Codex weekly limit, read through
`codex app-server` every 60 seconds (the first Codex model the flow uses). The weekly limit covers
the whole account, other Codex sessions included.

**Timings of an episode.** A harness may go on 30 s after a call failed for good, 10 s between its
result and its exit, and has 60 s to start. `state.json` of a running episode is saved every 60 s.

**Caps of the records.** `stdout.jsonl` keeps 200,000 characters of a command's output and 600 of
a goal turn's input (`turns.jsonl` keeps every turn's input in full). `request.json` keeps the first
2,000 characters of each value. Files of a working folder larger than `runner.copy_limit_mb` (20)
are not copied into the records: they are deleted with the harness's temporary folder, and a
warning names each with its size. Symbolic links and special files are never copied; a
hard-linked file is copied like any other (a carried folder skips it). A step's `draft`, and
what a later step reads of `work/` (v3's grader), come from this copy.

**Legacy callback API: what `llm()` does.** `llm(prompt, model=None, goal=False, codex=None)` returns the final message
of one base model session. `model` names one of the step's base models by its `model` setting.
Every call runs with that model's settings from the YAML, but for what its own Codex options set.
`goal=True` runs a Codex goal session: Codex keeps starting turns until the model marks the goal
complete. It needs a Codex base model. A call that fails for good raises an error in the harness.
A harness that returns text is judged; a harness that raises, or returns nothing, is
`HARNESS_FAILURE`.

`codex` is none or a dict of named options; each sets one Codex setting of that call, in an exec
call and in a goal session alike (the app-server's `-c` flags and the thread's config). Nothing
else of Codex can be set: not the sandbox, the approvals, the model, the service tier, the
sub-agents, nor any path.

| Option | Codex setting | What it may be |
| --- | --- | --- |
| `effort` | `model_reasoning_effort` | `low`, `medium`, `high`, `xhigh`, `max` (never `ultra`) |
| `verbosity` | `model_verbosity` | `low`, `medium`, `high` |
| `web_search` | `web_search` | `disabled`, `cached`, `live`, never more open than the model's own (`disabled` < `cached` < `live`) |
| `web_context` | `tools.web_search.context_size` | `low`, `medium`, `high`; not applied when the call's web search is disabled (a note in `request.json`) |
| `compact_tokens` | `model_auto_compact_token_limit` | a whole number from 20,000 to 400,000 |
| `tool_output_tokens` | `tool_output_token_limit` | a whole number from 500 to 50,000 |
| `shell` | `features.shell_tool` | `true` or `false` (`true` only on a model with `tools: true`) |
| `developer_instructions` | `developer_instructions` | a text of at most 16,000 characters, without NUL |
| `base_instructions` | `model_instructions_file` | a text of 200 to 60,000 characters: the runner writes it to the call folder's `base_instructions.md` and names that file (never a path the harness gives); a retried or resumed call writes it again |

- **The offer.** A base model offers what its `call_options` say in the workflow file: `{option:
  spec}`, the spec a list of values, `{min, max}` for a whole number, or `text`. A missing option
  is not offered, and a Claude base model offers nothing. The table's bounds hold whatever the
  file says; `run.py check` warns about an unknown option, a value outside the table, a range
  beyond its bounds, a spec of the wrong kind and a `web_search` more open than the model's. The
  harness reads the offer as `llm.options` (`{model: offer}`), and the proposal step can give it
  to the proposer in `{base_models}`. The goal token budget is not offered: a goal stopped at its
  budget is a permanent failure in this runner.
- **The check.** The runner checks every option before the call: a bad one (not offered, a value
  outside the offer, a wrong type) is a `ValueError` in the harness, like an unknown model, and no
  call is made. A `None` value leaves that option to the model's setting, and a call with none
  (`codex=None`, `{}`) is exactly the call it always was: the same command, the same journal entry.
- **Replays.** A call's options are part of what makes it the same call after a pause (`call_key`:
  the model, goal, prompt and, when it has options, the options as canonical JSON). The same call
  with the same options is answered from the records or resumed; with other options it is a new
  call, and the "not one of the calls recorded" warning names its options.
- **Records.** The call's `request.json` has `call_options` (what the harness asked) and
  `applied_settings` (the Codex settings set, the base instructions as their file, sha256 and
  length), its `model` the model's settings with `effort`, `web_search` and `compact_tokens` as the
  call ran them; the journal entry in `state.json` has `codex`. Prices stay the model's: options
  change how many tokens a call spends, never what one weighs.

**Codex's session files.** At the end of every base model call, however it ended, the runner
copies Codex's session file of the call's thread (`~/.codex/sessions/.../rollout-*-<thread>.jsonl`,
or the file a goal session's server names) into the call folder as `rollout.jsonl`: one record per
model request, compaction requests included, and every item the model saw. The proposer cannot
read the Codex home, and Codex may prune it; the token profile reads these copies first. A thread
without a session file (the stand-ins of the tests) has no copy and no warning.

**What `llm.budget()` does.** It returns what the harness has spent and has left: `used` (weighted
tokens counted so far: a goal session as it goes, a plain call when it ends), `limit` and
`remaining` (the token limit and what is left of it; none without one), `seconds` and
`time_limit` (active time) and `plain_calls_running`. Ask it from the harness's main thread,
between calls. Its answers are kept in `state.json`, and a resumed run gets them again, in the
order it asked, so a harness that makes the same calls takes the same decisions. As soon as the
resumed harness makes a call that was not recorded, the answers left are dropped and the next
ones are live. Only the first 1000 answers are kept: later ones are live, with one warning.

## Limits of the CLIs

The CLIs have built-in limits that can end a long session or quietly weaken it
(an audit of 2026-10-06, Claude Code 2.1.289, Codex 0.160.0). The runner sets these in the
environment of every Claude Code process. They are in the workflow file, and each call's
`request.json` records them under `environment`.

| Variable | Set in | Why |
| --- | --- | --- |
| `CLAUDE_CODE_MAX_RETRIES=15` | `runner.claude_env` | the CLI retries a failed API request 10 times by default (about 160 s). After that the run ends, and the runner resumes its session (runner.retries) |
| `DISABLE_AUTOUPDATER=1` | `runner.claude_env` | no update during a run. Another Claude Code on this machine can still move the `claude` link. To pin the version, give `command:` the full path of one version's file |
| `CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION=2000` | `runner.claude_env` | the default is 200 per session, sub-agents included. After that every search returns "Web search was not performed" as a normal result |
| `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0` | `models.proposer.env`, `researcher` | by default the CLI ends background sub-agents 600 s after the main turn ended, and still reports success |
| `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1` | the runner, for a Claude session with tools | the session's shell does not see the CLI's environment |

For Codex, `runner.codex_settings` switches off parts of Codex's own instructions and tools that
no step uses (Codex's sub-agents too, except for a model with `sub_agents: true`). The runner gives
a Codex ask session with tools `shell_environment_policy.ignore_default_excludes = false` before
them: its shell does not see the CLI's `*KEY*`, `*SECRET*` or `*TOKEN*` variables.

A call that ends but had background tasks killed (`killed_tasks`), sub-agents or workflow agents
that failed (`failed_tasks`), or web searches past the budget is a warning, and the call's
`warnings.json` says which. What the CLI refused is one warning in words, counted by tool and
folder ("Claude Code refused 4 actions of the proposer: 2 Read of ~/.claude/…/tool-results (its
own saved output), 1 Read of /tmp/…, 1 Bash command"). Codex's own reconnects (`Reconnecting...
2/5`) are kept under `retries`, and a tool the session does not have, which the CLI answered with
"No such tool available", under `refused_tools`: neither is a warning.

What remains:

- Claude Bash: a foreground command is killed after 2 minutes by default (10 minutes at most) and a
  background one after 30 minutes.
- Claude stream watchdogs: no event for 300 s, or no byte for 180 s, cuts the stream.
- Claude ultracode: a sub-agent with no progress for 600 s is aborted. A workflow agent is rerun
  5 times at most, a workflow may make 1000 `agent()` calls, 8 workflow agents run at once and
  sub-agents nest 3 deep.
- Codex: the model sees at most about 10,000 tokens of each tool output. A turn fails after 5 stream
  retries in about 6 seconds, and the runner retries the call.
- Compaction: Codex at `compact_tokens` (150,000 for the base model in the shipped files, 244,800
  without it). Claude near its 1M-token window.
- A Codex model has sub-agents only with `sub_agents: true`. Codex runs up to 4 agents at once
  per call, the main one included (`features.multi_agent_v2.max_concurrent_threads_per_session` in
  `runner.codex_sub_agents` sets it), and their depth has no limit. They are threads of the one
  Codex process, so the memory tracking and the stop of its process group cover them. The effort
  `ultra` alone gives no sub-agents here: it is one agent at `xhigh` on gpt-6.1-sol and
  gpt-6-astra, below `max`. Sub-agents still working when a goal completes, or when the main agent
  of an exec call ends, are stopped with it, and what their last unfinished request cost is not
  known. After a pause, a sub-agent comes back only when its parent speaks to it again. A
  sub-agent can run a goal of its own, which the runner does not see. A goal thread that started
  without sub-agents gets them when it is resumed with them on (`features.multi_agent_v2.enabled`;
  `agents.enabled` alone would not, Codex 0.160.0). A Claude base model has sub-agents only with
  `ultracode: true`.
- A goal session never takes a message with delivery `async` as its answer: that is a question the
  model put to the user (`request_user_input_async`, which Codex offers whatever the settings).

## The judge

The judge is tcs-prover's critic, run as one Codex call per proof (`models.judge`, no shell, no
files, hosted web search). `prompts/judge.md` is its prompt, `prompts/judge_schema.json` the answer
format and `prompts/judge_retry.md` the prompt of a second attempt. The cost-opt workflow uses the
shorter `prompts/judge_costopt.md` with the same criteria, and its own retry text. It decides one
thing: does the text, as written, solve the exact problem? It may repair a routine gap
(`PASS_WITH_FIX`). It never
supplies the main idea. It rejects a text that says the problem is open, reduces it to an unproved
claim, reports partial progress or a plan, or leaves a gap the conclusion depends on. A result
that assumes a well-established complexity conjecture (P != NP, FPT != W[1], ETH), stated
explicitly, counts as a solution unless the problem explicitly asks for an unconditional result.

The step `verdict` makes the answer consistent, in this order: `edits` is `none` for a reject or
when the judge's text is the proof itself; a pass whose repaired text is shorter than half the
proof is a reject; a reject without bugs gets a fixed sentence. A failed call or an answer that
fails JSON decoding or schema validation gets one more attempt with `judge_retry`, in a new
session. If both attempts fail, the problem cannot finish and the flow pauses.
Continue judges the proof again; it does not solve again.

The judge's records are in `private/`. The proposer sees only `verdict.json` and
`judge-fixed-proof.md`.

A judge step with `tools: true` (and `network: false`, the default) gets a shell: Codex runs its
commands under the `mh_judge` profile, which writes its working folder
(`private/.../judge-NNN/workspace/`, with `inputs.json`: the statement and the proof) and its own
temp folder, reads only the system's and the tools' folders besides, and has no network
(tests/test_sandbox.py). Hosted web search stays the model's `web_search`. Its commands get the
Codex process's environment without its `*KEY*`, `*SECRET*` and `*TOKEN*` variables (the keys
and tokens of `runtime.CLI_VARIABLES` that run.py has): the runner gives every Codex ask session
with tools `shell_environment_policy.ignore_default_excludes = false`, before
`runner.codex_settings`, which may change it (tests/test_sandbox.py runs `env` through Codex
0.160.0's app-server `command/exec` with the judge's settings: without it they reach the command).

## The seed harness

Round 1 evaluates [seeds/goal/harness.py](seeds/goal/harness.py) with no proposer call when
`seed_harness` names that folder. Its [README](seeds/goal/README.md) gives the standalone command,
checkpoint files and recovery behavior. The source contains the full subprocess and goal loop;
it imports only Python's standard library. Set `seed_harness` blank to have the proposer write
round 1 instead.

This seed uses the `codex-cli-v1` contract above. Historical seed snapshots with
`def solve(problem, llm)` remain readable through the legacy API; they are not the current seed.

## Importing a v1 run

A run of the old format (`runs/tcs` with `memory/harness1` ... `harnessN`) cannot be continued by
`run.py`. A one-off script copies it into a new records folder:

```bash
.venv/bin/python -B runner/import_v1_run.py --config workflows/workflow.local.yaml \
    --from-run runs/tcs --from-memory memory [--to runs/tcs2] [--dry-run] [--keep-unfinished-round]
```

- It copies every complete round. A round that did not finish is left out, with a warning. It
  never writes the old folders. `--dry-run` prints the plan and writes nothing.
- A round that the old run was stopped in (its harness is frozen, its evaluation is not over) is
  not complete. `--keep-unfinished-round` imports it as far as it got: the proposer's session, the
  harness, and the problems that had finished. Continue then evaluates the others. A harness run
  that the old run had paused is not resumed: it starts a new try (its old folder stays as a
  record). `run.py check` says "Continue runs round N: Evaluate (evaluation)". Without the flag,
  Continue starts that round again at its Propose.
- `--to` defaults to `folders.run` of the YAML. The copy is built in `<to>.importing/` and renamed
  at the end. If `<to>` exists and is not empty, the result goes to `<to>-<date>-<time>` and the
  report says so. Point `folders.run` at it.
- The copy's `run.json` names the old run (`imported.from_run`). While that copy is in the same
  runs folder, `check`, a start and the web UI no longer warn about the old run next to a new
  run's empty folder: its import is done.
- Round 1 with a seed becomes `rounds/01/use_seed/`. A round the proposer wrote becomes
  `rounds/0k/proposal/`: every old `proposal-NNN/` as `call-NNN/`, and `rationale.md`. The old
  proposer's workspace becomes the new `workspace/`. The files the old runner wrote for the old
  proposer (`context.json`, `memory_index.*`, ...) go to `private/imported-v1/workspace/`.
- For each problem, the old files are kept as they are, and `result.json` is written again in v2's
  shape. Every judge record goes to `private/`. The one the old `result.json` names (`judge_dir`)
  counts. Old files that v2 does not use stay in `private/imported-v1/`.
- The run is left paused after the last complete round. `run.py check` then says "paused after
  round N of 10; Continue runs round N+1: Propose (proposal)". Run `run.py search` to go on.
- The report lists what was left out and every warning. It also compares the round totals with the
  old run's own.

## Tests

```bash
PYTHONPATH=runner .venv/bin/python -B -m unittest discover -s tests
MH_UI_STATE=<scratch folder> PYTHONPATH=runner .venv/bin/python -B -m unittest discover -s ui/tests
node ui/tests/js/test.mjs
```

The tests are offline. Stand-in `codex` and `claude` programs in `tests/` replace the real CLIs, so
the tests pin the command lines and settings the runner sends and how it handles the events, not
what the real CLIs do. `tests/fake_appserver.py` stands in for `codex app-server`. Set
`MH_V1_RUN` to the real `runs/tcs` and `MH_V1_MEMORY` to `memory/harness1` to run the tests that
read the old run (the import of a copy, the judge's recorded prompts). The originals are only
read. No test makes a model call. `tests/test_leftovers.py` and the stand-ins' `--fake-detach`
start processes that outlive their parent (a background child, `setsid`, `nohup` and a
double-forked daemon: `tests/fake_detach.py`); a test stops only the processes it started.

`workflow.py`, `yamledit.py` and the UI run on Python 3.8 and newer. The rest of the runner needs
Python 3.11.
