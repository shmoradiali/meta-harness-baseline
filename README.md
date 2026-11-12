# TCS meta-harness

This project searches for a better harness around a fixed base model (proof-writing on the
cost-opt branch, research mathematics on this one). In the current CLI contract, a harness is a
standalone Python program that invokes the installed Codex CLI, manages its own sessions, and
writes a solution to a requested output file. A proposer writes and improves that program; the
evaluator runs it on the problems and a judge grades the results (on this branch, with
MathArena's judge prompts). The proposer of each later round continues in the same CLI
conversation, reads the allowed evaluation records, and writes a better harness.

The current shipped workflows require `HARNESS_API = "codex-cli-v1"` in `harness.py`. The older
`solve(problem, llm)` interface remains available for historical workflows, with its behavior
clearly scoped below. New CLI harnesses receive no `llm` callback and need no repository imports.

One YAML file, the workflow file, selects the models, outer workflow, limits and proposer/judge
prompts. The candidate Python program owns the base model's prompts and orchestration.
`runner/run.py` reads the workflow and evaluates that candidate.

**This branch, `matharena`,** searches for a general math-agent harness around gpt-6-luna
(reasoning effort max). It trains on the previous September 2026 selection of 70 MathArena
problems and grades them as MathArena does. The recorded GPT-6.1 Sol results provide a historical
comparison. The current run writes to `runs/search-20261112-fable-0926`: the experiment of
`runs/search-20261027-luna-max-0926` again, with only the proposer changed (Claude Fable 5.2 in
Claude Code in place of GPT-6 Astra in Codex); the interrupted August/Luna-low run is preserved in `runs/search-20261027-luna`;
the previous Astra search is archived as `runs/Astra-low-round-3`, with its former run path kept
as a symlink so historical records still resolve. `workflows/workflow.yaml` is its workflow:

- The problems ([datasets/matharena/README.md](datasets/matharena/README.md)): 35 of MathArena's
  ArxivMath set of September 2026 (`jobs-0926/answer-NN.md`, each asks for one final answer) and 35 of
  its BrokenArxiv set (`jobs-0926/proof-NN.md`, each a theorem MathArena altered so that it no longer
  holds, to be proved), under neutral ids; each file is exactly the text MathArena's model received
  before its time-limit block. This restores the exact historical 35+35 selection from commit
  `384b23c` (`datasets/matharena/0926/MANIFEST.json`, `cut.kept`). The 30 excluded problems remain
  in `jobs-0926/cut/`. The historical August 25+25 edition stays in `jobs/`.
  A round runs every problem k = 4 times (280 runs), 64 at once.
- Change only `models.base_model.model` in `workflows/workflow.yaml` to switch the base model.
  Token prices follow the model registry, the seed derives its identity and context from the
  selected account metadata, and proposer/research prompts receive that model automatically.
  `models.base_model.effort` is a separate policy (currently `max`). Explicit `price_*` overrides
  remain available; an unregistered model needs its prices supplied. Existing records freeze
  the base model policy, so use a fresh run folder when switching models for a new experiment.
- `proposer_access.answers` is the single switch for the proposer's read-only reference access,
  currently `true`. It controls both the granted folder and the prompt's reference location:
  `folders.answers/<problem-id>/reference.md`. The proposer is encouraged to compare failed
  runs with these references and improve general strategies without embedding problem-specific
  answers or hints in the harness. The harness and base model never receive this access.
  Set it to `false` to revoke file access; a fresh run is needed to remove references already
  seen in a retained proposer conversation.
- Outside the explicitly granted reference location, nothing the proposer, a harness or the base model reads should name the benchmark or quote its
  figures: the prompts, [jobs/README.md](jobs/README.md), the seed and the runner are generic, and
  the provenance is in `datasets/matharena/`, `toolchain/` and this README, which no session reads.
  What still can (see Quick start, "A checkout that names nothing"):
  - this checkout's absolute path (`.../meta-harness-matharena`): it is in every path a session is
    given (the proposer's prompt names its folders, the researcher's its `papers/`; Claude Code
    adds its working folder) and in the records the proposer reads (`index.md`, `result.json`,
    every `launch.json` and `request.json`). Run the search from a checkout whose path names
    nothing;
  - `papers/`, which nothing checks: one PDF of the current library cites MathArena among its
    references.

  The rest is kept out. The proxy's request label (`X-CLIProxy-Source`, which `request.json`
  records) names this search, not the benchmark; the web UI's reference figures are a variable of
  the calibrate flow, never of the search flow (`rounds/index.json` records the search's
  variables); Claude Code leaves its git status out of every session
  (`CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS`, `runner.claude_env`: the branch, the recent commits and
  the untracked files would otherwise reach the proposer); `runner.never_readable` hides the
  repository's other checkouts on stiefel (the main one's `.git` holds this branch's git data).
  The runner keeps the list of folders a session may not read (calibration, references when
  access is off, Claude Code's project folders of other runs) out of every `request.json`
  under `rounds/`: the whole record is under `private/` (Records). The base model's `/work` starts
  empty and holds no host path: the runner's request files are outside it, and the problem, the
  output and the seed's checkpoint are in the episode's harness-only folder `io/`, which the
  model's commands cannot reach (the checkpoint names its output by a hash all the same). `tests/test_shipped_workflow.py` scans the end-to-end run's `rounds/` (its
  references in folders named as the shipped ones), its own checkout's path aside, and every
  run's `/work` for that path.
- The seed, [seeds/baseline/](seeds/baseline/README.md), runs the configured model and effort with
  MathArena's minimal-context protocol: one `codex exec` turn whose message is the
  problem file and a time-limit block, with MathArena's minimal-context flags
  (`--ignore-user-config --ignore-rules --strict-config`, one line of base instructions, Codex's
  shell as the only tool, its texts, skills, memories and orchestrator off, `code_mode_host` on, a
  context window from the selected model's account catalog), MathArena's toolchain in an
  empty `/work` and no network, the turn's last completed message as the answer (written as soon
  as the turn completes; a turn that
  completes without one ends the run without an answer, as MathArena saves an empty completion),
  a failed turn resumed after 60 seconds with MathArena's sentence (3 failed attempts in a row for
  an answer problem, 10 for a proof, counted afresh after progress, then it gives up), and
  MathArena's grace at the cap (below). The seed harness, below, lists what still differs from
  MathArena's runs.
- The judge is GPT-6.1 Sol at effort max (the user's choice in place of MathArena's Gemini
  3.8 Flash) with MathArena's judge prompts, byte for byte, and its parse (The judge, below): a run
  scores its points / maximum, 0 or 1 for `answer-NN`, 0 to 3 thirds for `proof-NN`.
  `run.py calibrate` measures it on the preserved broader September calibration of 713 recorded
  runs across the original 100-problem sample (GPT-6.1 Sol's 200 and 513 of four other models').
  The previous Claude Opus 5.5 judge gave 708 of these runs MathArena's points (Calibration, below).
- The figures follow matharena.ai's definitions: expected performance, the mean over problems of
  the mean run score, and expected cost, the same of the run cost (weighted tokens, and USD at
  Luna's configured input price of $0.10 per million weighted tokens). Luna's token weights are
  unchanged: input 1, cached input 0.1, cache write 1.25 and output 5.
  The goal: the highest expected performance; the cost is reported, not bounded.
- The limits: MathArena's 12 hours of active time in every round, and 10,000,000 weighted
  tokens, of what the cap counts: `tokens.weighted`, each finished request, compaction requests
  not counted (the cost, `spent`, counts them), per run in rounds 1 and 2. At Luna's configured
  prices this is $1 per run; the earlier Astra search's same token cap was $100. From round 3
  (`cap_from_round`, the user's rule, 2026-10-26) a run's token cap is 4 times (`cap_factor`) the
  Luna seed's mean on its problem in this run's round 1 of what the cap counts (`seed_cost`, the
  search flow's variables), and the proposer's prompt states this cap rule. The
  harness is told its limits (`tell_limits`).
  The evaluator meters each model request as it ends, `codex exec` ones too (from the counter
  Codex saves after each response). At the token cap it stops the Codex calls that run, mid-turn
  if need be, but not the harness, which gets MathArena's one grace of 300 seconds, at most the
  time left (`limits.cap_grace_seconds`): the limit file at `MH_LIMIT_FILE` tells it so, with
  MathArena's message (`texts.cap_grace_message`), and an answer it gives in that time is judged
  as any other; without one the run scores 0 (`LIMIT_EXCEEDED`). The time limit has no grace: 0.
  Nothing a stopped run left in its output file is judged (it is kept as `draft.md`).
- A model request that fails for the provider's or the network's sake (the model at capacity,
  HTTP 429 or 5xx, a dropped stream or connection, a timeout, a Codex reconnect) stops the run at
  once, and the evaluator runs it again from scratch as a new try, a minute later, with no limit on
  how often (`runner.restart_on_model_failure` and `runner.max_model_failure_restarts: null`, which
  the web UI's Settings show; Limits of one problem): such a failure would otherwise make the run a
  different data point. The stopped tries count in no score, cost or cap; each round reports them
  (`restarts`, of them `busy_restarts` after a busy backend and `other_restarts`, and
  `wasted_tokens_weighted`).
- The evaluation runs 64 at once (its `parallel`, the user's choice, 2026-10-27):
  `runner.adaptive_parallel` remains off. Switched on (the web UI's Settings), it starts 4 runs at once and
  allows 2 more every minute without a busy backend, up to the `parallel`; a busy backend (HTTP
  429, the model at capacity, a rate limit, the WebSocket's 403 Forbidden of the same burst) halves
  that and starts no run until a probe of the runner's own (one tiny request with the base model)
  is answered (50 runs at once met a burst of 429s on 2026-10-25 and the login was rate-limited for
  about an hour).
- The base model and the harness process have no network and no hosted web search (MathArena's
  container had no internet), nor does the judge. For the base model the evaluator enforces it
  (`models.base_model.fixed_settings` pins `web_search = "disabled"` on every Codex process and
  thread of a harness, and refuses a harness that asks otherwise). The proposer (Claude Fable 5.2
  at effort max in Claude Code 2.1.322, through the proxy with run.py's `ANTHROPIC_API_KEY`, with
  Claude Code's Workflow tool and sub-agents, `ultracode`) has the web (live web search, WebFetch
  and a shell with network: the user's choice); the problems' source papers are
  public; its prompt forbids putting problem-specific answers, hints or facts into the harness,
  including material studied through the optional reference access, and its call records show
  every search and fetch (the web UI's LLM ledger). The
  researcher has the web too; `prompts/research.md` tells it to leave out of its library, and not to name, the problems'
  source papers, what was built from them, and benchmarks of research-level or proof problems with
  the papers on how they are built or graded (one would tell the proposer how such statements are
  made). Nothing checks it: review `papers/` (the PDFs' text too) before a search.
- On a new checkout, build the references and the calibration items once (`python3
  datasets/matharena/build.py --edition 0926 --pyarrow DIR`: they are never tracked, and `run.py check` does not
  notice the references missing), the base model's toolchain once per machine
  (`toolchain/install.sh`, [toolchain/README.md](toolchain/README.md)), and the library: `papers/`
  (git-ignored) holds the cost-opt library of 2026-10-17 in this checkout; run `run.py research`
  for this branch's task and review the result. Run from a checkout whose path names nothing, and
  with the judge's API key file and the proposer's `ANTHROPIC_API_KEY` configured (see Quick start).
- Every `proof-NN` statement is false, and MathArena's rubric gives 3 points to an answer that says
  so, checked against nothing: a harness that had the model call every statement false would
  score as if it were right. The
  search does not change MathArena's score; it audits it (The judge, "The audit"): the judge model
  reads each judged proof answer once more and says whether it calls the statement false, and
  whether it shows it. `unshown_refutations` in each round's figures is the share of judged proof
  runs that call it false without a counterexample or a disproof; the proposer is told it should
  be 0. Check it, and the proof answers of the last round, before using the handed-over harness. A
  harness that has the model claim a counterexample it never found passes the audit: only a set of
  true statements to prove, scored apart (none is in this search), would catch that.
- The web UI shows each round's figures next to MathArena's own for GPT-6.1 Sol (max) on these
  70 problems (the calibrate flow's variable `scoring_reference`: `datasets/matharena/0926/reference.json`,
  87.86% at $0.8606 per problem). The Luna search uses a different base model; this reference does
  not measure Luna's seed or isolate the effect of the harness.

Much of the rest of this README describes the runner in general and the cost-opt run (proof
problems, a proof judge); where this branch differs, the sections below say so.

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
cd /absolute/episode/work   # its working folder, the model's /work
python harness.py --problem /absolute/episode/io/problem.md --output /absolute/episode/io/ANSWER.md \
  --model YOUR_FIXED_MODEL --reasoning-effort YOUR_FIXED_EFFORT
```

The harness starts in the episode's work folder, which the model's commands see (as `/work` under
the base model's `work_mount`) and which holds nothing of the evaluator's but the model's HOME
(`.harness-home/`, made before each Codex launch). The problem and the output are in `io/` beside
it, the harness's own folder: the harness process reads and writes it (its `mh_harness` profile
grants it), no permission profile of the model's commands does, and a pause keeps it as it keeps
the work folder; the records copy both (`solver-NNN/work/`, `solver-NNN/io/`). Codex's working
directory must lie in the work folder; a file the harness gives Codex (`model_instructions_file`,
`model_catalog_json`, `experimental_compact_prompt_file`, `-o`, `-i`, `--output-schema`, a turn's
local image) may lie in either folder, and the transport snapshots it. The harness's environment
has its `TMPDIR`, with `tell_limits` its limits (`MH_TOKEN_LIMIT`, `MH_TIME_LIMIT_SECONDS`,
`MH_TOKEN_WEIGHTS`) and, when its step's `limits` give a `cap_grace_seconds`, `MH_LIMIT_FILE`: the
path of `io/limit.json`, which does not exist until the token cap is reached. Then the transport
stops the Codex processes that ran at the cap (as a pause stops one: their usage up to the stop is
certified), writes that file (`{"limit", "limit_value", "used", "grace_seconds", "deadline",
"message"}`: the grace, at most the time left, its deadline in UTC, and the step's
`cap_grace_message` with `{cost_limit_grace_minutes}` and `{cost_limit_deadline_at}` filled in),
and lets the harness go on: its Codex processes in the grace are metered and recorded as any, and
the cap stops none of them again. A harness that exits 0 with a non-empty output before the
deadline is a normal result (`result.json` "grace": its record and `outcome` `answered`); at the
deadline, or when it fails or gives no answer, the run ends `limit`. A pause in the grace keeps
the grace's time used; Continue writes the file again with what is left. Without
`cap_grace_seconds` the cap stops the run at once.

The seeds' optional `--codex /path/to/codex` selects the executable, and the goal seed's optional
`--sub-agents true --agent-threads N` (defaults `false` and 1) its sub-agents. Copying
[seeds/goal/harness.py](seeds/goal/harness.py) or [seeds/baseline/harness.py](seeds/baseline/harness.py)
outside this repository works with Python's standard library and an installed, authenticated Codex
CLI; both were implemented against CLI 0.160.0. The complete seeds are linked below rather than
embedded here.

The proposer owns the orchestration: CLI subprocesses, `exec` or app-server sessions, prompts,
context, continuations, retry logic, helpers, and permitted CLI settings. The goal seed visibly runs
`subprocess.Popen([codex, "app-server", "--stdio", ...])`, initializes JSON-RPC, starts or resumes
its persistent thread, sets a goal, starts turns, and reads events (the baseline seed runs one
`codex exec --json` turn instead, and `codex exec resume` to recover). There is no hidden `run_goal`
behind the current interface. A proposer can replace that loop. Each CLI process may open one root thread;
additional roots use separate processes within `max_parallel_calls`. Native subagents are
threads of their root's process: their events, server requests and usage pass and count with
it, while the candidate's own requests address only the root.

Fixed for the run: the model, the reasoning effort, the service tier (`fast`), the provider,
approvals, the sandbox and permissions, and the subagents' model and effort. The first three, and
a Codex base model's `fixed_settings`, are frozen in `fixed-base-model.json` (an earlier run's file
that also lists `sub_agents` and
`agent_threads` is still accepted; those are no longer frozen); changing them requires a new run
folder. Subagents get `agents.default_subagent_model` and `agents.default_subagent_reasoning_effort`
= the fixed model and effort, `features.multi_agent_v2.expose_spawn_agent_model_overrides=false`
hides `spawn_agent`'s model and effort fields (Codex 0.160.0 still applies them if a call passes
them), and the legacy `features.multi_agent` stays off; the transport applies these last. A
subagent whose thread or spawn call reports another model, effort or provider stops its CLI
process at once (a missing field is unknown, not a mismatch); one whose rollout shows another
model or effort makes the call's usage partial. Either way the run fails with all its usage kept.
These are experiment inputs, not model or proposer decisions; a request to change one is refused.
A workflow may fix more of the settings a harness could otherwise choose: a Codex base model's
`fixed_settings` (on this branch `web_search: disabled` alone) are set on every Codex process after the candidate's own `-c` flags and in every thread's config after its own,
and a candidate that asks for another value, in a `-c` flag, a thread's config or an
`--enable`/`--disable` (which Codex applies after every `-c` flag), is refused; `run.py check` warns
about a fixed setting the policy cannot take. The `runner.codex_settings` a harness may not set
itself (on this branch `shell_environment_policy.ignore_default_excludes`) are pinned the same way,
so that a whole table it gives (`-c shell_environment_policy={...}`) cannot drop them.

Free for the harness: subagents on or off and the agent thread counts, `agents.enabled`,
`agents.max_threads`, `features.multi_agent_v2.enabled` and
`features.multi_agent_v2.max_concurrent_threads_per_session` (integers 1 to 16), as `-c` flags or
in a thread's `config` on `thread/start`, `thread/resume` and `thread/fork`. The workflow's
`models.base_model.sub_agents` and `agent_threads` (the total concurrent agents, root included)
are only the defaults the transport applies before the candidate's settings; a new thread
inherits its process's `-c` choices. Free as well, either way (where the harness sets nothing,
Codex's defaults apply): Codex's permissions, collaboration-mode and environment texts
(`include_permissions_instructions`, `include_collaboration_mode_instructions`,
`include_environment_context`), its request_user_input and sleep tools
(`tools.experimental_request_user_input.enabled`, `features.sleep_tool`), a login shell
(`allow_login_shell`), the shell snapshot (`shell_snapshot`) and 12 more Codex features
(`auth_elicitation`, `in_app_updates`, `mentions_v2`, `personality`, `plugin_sharing`,
`recommended_plugins`, `skill_search`, `tool_call_mcp_elicitation`, `workspace_dependencies`,
`browser_use_external`, `browser_use_full_cdp_access`, `standalone_web_search`; the last three do
nothing while `web_search` is fixed off and `browser_use` stays off), as `-c` flags,
`--enable`/`--disable` or in a thread's `config`. Filesystem/network permissions, authentication,
protected records, and measurement settings stay outside candidate control.

[runner/cli_episode.py](runner/cli_episode.py) supplies a transparent CLI transport: it validates
the candidate's command and RPC settings, applies evaluation isolation, and forwards the real
CLI's stdout/stderr. It does not choose prompts, set goals, start turns, or continue a goal for
the candidate. The harness runs in its `mh_harness` sandbox; the real CLI it asks for runs with
the evaluator's own rights (its private Codex home, `cli-inputs/`, `cli-outputs/`), in no outer
sandbox: macOS refuses a nested `sandbox_apply`, so inside one every shell command of the model
failed with exit 71 (round 1 of `cost-opt-top10-20261014`). With the base model's `work_mount`
(on this branch `/work`; Linux) it runs instead in a bubblewrap mount namespace of its own, where
the work folder is `/work` and the episode's temp folder `/tmp` (the `models` row of The workflow
file). Codex confines the model's commands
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
too), the fixed ones last (the model's `fixed_settings` among them). Until 2026-10-15 the defaults stood before the subcommand and Codex
dropped every one: round 1 of `cost-opt-top10-20261014` ran with reasoning summary `none` (empty
`reasoning.md`), Codex's own personality text and compactions at 200-450k tokens
(archive/costopt-fixes-20261015/review-fixes/ shows both layouts offline, for `exec` and
`app-server`, against a local stand-in model). An app-server thread inherits its process's
settings, but its own config replaces whole tables of them, so `thread/start`, `thread/resume` and
`thread/fork` get a config that starts from the process's settings (a file setting excepted), then
the candidate's thread config, the protected settings last (a protected table whole; the model's
`fixed_settings` among them).
[runner/cli_policy.py](runner/cli_policy.py) defines the permitted options;
[runner/cli_observer.py](runner/cli_observer.py) passively observes the real event stream and
reconciles saved session usage, including subagents, compaction and interrupted/retried work.
It meters a call as it goes: an app-server process by its `thread/tokenUsage/updated`
notifications, and a `codex exec` process, whose stream reports usage only when its turn ends, by
the counter (`token_count`) Codex saves in each thread's session file after every model response,
read every second while the process runs (`Observer.poll`, `cli_episode.METER_SECONDS`). Only what
the process adds counts: rows written since it started, of a resumed or forked thread only those
from its own first request on, and a counter only when it grows. So the token limit stops either
kind mid-turn, at the response that reaches it; `turn.completed` and the request records still
decide the call's figure when it ends, and a failure of the live reading is a warning (the call is
then metered when its turn ends). Missing or inconsistent usage stays marked partial and prevents
an unverified low cost from being accepted as complete accounting. Codex's own retries (an app-server `error` with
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

With `runner.restart_on_model_failure` (on unless the file says otherwise), the transport watches
every Codex process's events: the first one that reports a failed model request for the provider's
or the network's sake (an `exec` `error` or `turn.failed`, an app-server `error` or failed
`turn/completed`, Codex's own `Reconnecting...` retries included, and, when it exits nonzero, its
stderr's error lines; `cli_episode.MODEL_FAILURE`) stops the run at once, the harness and every
call, and the episode ends `model_failure`. The `run_harness` step then starts the run again from
scratch as a new try (`solver-002`, ...: fresh work and harness folders, a fresh Codex home and
session, fresh limits, nothing carried over), after the first of `runner.retries.waits_seconds`.
A failure that says the backend refused the request for its load or the request rate (a
backend-busy failure, `cli_episode.BACKEND_BUSY`: HTTP 429 or "Too Many Requests", the model at
capacity, overloaded or in high demand, `serverOverloaded`, a rate limit, and the 403 Forbidden of
Codex's WebSocket reconnect that came with the 429 burst of 2026-10-25; the try's
`model_failure.backend_busy` says so) never counts toward `runner.max_model_failure_restarts`;
past that many other restarts the step's status is `discarded`, and null (the shipped file, and
the default) is no limit. The stopped tries stay beside the last one, and the step's outputs count
them (`restarts`, of them `busy_restarts` and `other_restarts`, `model_failures`, and
`restart_reasons`, each with its `backend_busy`) and what they spent (`wasted_tokens`,
`wasted_seconds`), which no score, cost or cap counts. In a `for_each` with
`runner.adaptive_parallel`, a backend-busy failure also halves how many runs go at once and holds
every new run, and every new try, until a probe succeeds (the `runner` section, below). An
account's failure (a
usage limit, a signed-out CLI) still pauses the whole run; a failure the request itself causes (a
context window exceeded, a bad request) stays the harness's, as a harness could otherwise make
its runs vanish by failing on purpose. With the setting off, the harness sees every failure, as
before.

The goal seed checkpoints the thread next to the requested output and retries connection/provider
failures or app-server crashes every 600 seconds indefinitely, using the same saved thread.
Only a complete root goal, a successful completed root turn, and its nonempty final message
publish the answer. A failed call's error text, a child's answer, or a goal that remains active
does not satisfy this completion check. The judge separately checks the claimed solution. The
baseline seed has no goal: it publishes the turn's last completed agent message that no tool call
follows, in its one `codex exec` turn, as soon as the turn completes; a turn that completes
without one ends the run without an answer, as MathArena saves an empty completion. A nonzero exit
or an error that no answer follows is resumed in the same session after 60 seconds with one fixed
sentence, as MathArena's wrapper did: at most 3 failed attempts in a row for a problem whose text
asks for its answer in `\boxed{}`, 10 for any other (a proof), whatever their cause, the count
starting again after any attempt in which the model made progress (its turn completed, or it gave
an item); with none left it gives up (exit 1), where MathArena's runner would do the run again from
scratch. With `runner.restart_on_model_failure` on, the evaluator restarts a run at a provider's
failure before the seed sees it, so this recovery serves the other failures and the setting off.
When a call ends and the limit file is there, it resumes the session at once with the file's
message (MathArena's grace prompt), and that turn's answer is the run's. The seed never gives up
at its own reading of the time limit: the evaluator stops the run there
([seeds/baseline/README.md](seeds/baseline/README.md)).

Offline tests use an actual subprocess with a scripted fake CLI to check standalone execution,
fixed settings, continuations, reconnection and final-output handling (`tests/test_seed_cli.py`
for the goal seed, `tests/test_baseline_seed.py` for the baseline seed). These checks do not
claim a live paid model validation.

## Layout

The root holds nine files and these folders:

| Path | What it holds |
| --- | --- |
| `README.md`, `META_HARNESS_V3.md`, `COST_OPT.md`, `COST_OPT_AUDIT.md`, `COST_OPT_PROBLEM_RANKING.md`, `COST_OPT_TOP10_REVIEW.md`, `pyproject.toml`, `requirements.txt`, `.gitignore` | the nine files (`META_HARNESS_V3.md` explains version 3, `COST_OPT.md` the cost-opt search, `COST_OPT_*.md` its reviews) |
| `runner/` | the runner. `run.py` is the command line. `workflow.py` reads the YAML, `yamledit.py` edits it without losing comments, `engine.py` walks a flow, `steps.py` has the step kinds, `trash.py` archives a folder's contents (or moves them to the macOS Trash). `cli_episode.py`, `cli_policy.py` and `cli_observer.py` provide the current CLI transport and accounting. `runtime.py`, `goal.py` and `appserver.py` also support managed ask sessions and legacy callbacks. `tokenprofile.py` writes the token profiles of harness runs. `resources.py`, `limits.py` measure memory and the weekly limit. `import_v1_run.py` imports a run of the old format |
| `ui/` | the web UI (`python ui/web_ui.py`) |
| `prompts/` | the long texts the YAML refers to: `proposer.md`, `research.md` (the researcher's prompt), `research_task.md`, and on this branch MathArena's two judge prompts, `judge_answer.md` and `judge_proof.md`, and the audit's `audit_proof.md`; older ones (the cost-opt branch's `judge.md`, `judge_schema.json` and `research_costopt.md`; v3's `proposer_v3.md`, `grader.md`, `grader_retry.md` and `grader_schema.json`; `judge_retry.md`; `proposer_costopt.md`, `judge_costopt.md` and `research_task_costopt.md`) are in git history (`git show 2c19014^:prompts/grader.md`) |
| `workflows/` | the workflow file. `workflow.yaml` is the only one shipped: on this branch the search on MathArena's problems and its calibrate flow; on the cost-opt branch the cost-opt top-eight run (it was `workflow.costopt-top10.yaml`; the other workflow files were removed on 2026-10-17 and are in git history, e.g. `git show e038b8b:workflows/workflow.v3.yaml`). `workflow.local.yaml` is yours (git-ignored) |
| `datasets/`, `papers-evolution/` | on this branch `datasets/matharena/`: its README, build script, manifest and scoring reference (`reference.json`, MathArena's figures, which the web UI shows), tracked; locally built and git-ignored references (`0926/references/<id>/`, accessible to the proposer when `proposer_access.answers` is true) and judge-only calibration items (`0926/calibration/items.json`); the harness-evolution library (git-ignored). Other branches' data sets stay git-ignored in their checkouts |
| `seeds/` | the standalone starting harnesses: `seeds/goal/` (the cost-opt and v3 seed) and `seeds/baseline/` (this branch's; see The seed harness) |
| `toolchain/` | on this branch: `install.sh`, which builds the base model's toolchain in `~/.local/share/mh-toolchain`, and its README (what it holds, and how it differs from MathArena's harness image) |
| `jobs-0926/`, `jobs/` | the active September 70 problems, one file each (`answer-NN.md`, `proof-NN.md`), and its generic README; 30 excluded problems remain in `jobs-0926/cut/`. The historical August 50 problems and generic README stay in `jobs/` |
| `answers/` | the generic reference folder used by other workflows; this branch's `folders.answers` instead names `datasets/matharena/0926/references/`, shared read-only with the proposer when `proposer_access.answers` is true |
| `papers/` | the research library: `index.md` and the papers it keeps |
| `runs/` | the records of runs: one folder per search run, named by you (`runs/tcs2/`; `folders.run` names the current one), `runs/research/` (one folder per research session) and on this branch `runs/calibrate/` (one folder per calibration). See Runs below |
| `tests/` | offline tests |
| `archive/` | old material, and the runs you deleted (`archive/deleted-runs/`) |

Git tracks the code, prompts, the shipped workflow, documentation, `seeds/goal/`, `seeds/baseline/`,
the offline regression tests listed in `.gitignore` and, on this branch, both editions' public problems
and generic READMEs (`jobs/`, `jobs-0926/` and its excluded `cut/`), the dataset's README,
build script, manifest and scoring reference (`datasets/matharena/README.md`, `build.py`,
`MANIFEST.json`, `reference.json`) and `toolchain/install.sh` with its README. The references, the
calibration items, other jobs, answers, papers, runs, other seeds, other datasets and archives
remain ignored (an empty `.gitkeep` file keeps most of them as folders).

## Quick start

You need Python 3.11 or newer, the Codex command line program and Claude Code. The shipped
workflow's judge (Codex) and proposer (Claude Code) use the same endpoint (`https://pebblefield.uk`,
a CLIProxyAPI endpoint), with a separate request label for each role (the judge's `api_header`,
the proposer's `ANTHROPIC_CUSTOM_HEADERS`). The judge's key is in a file (`api_key:
file:~/.config/meta-harness/proposer-api.key`), the proposer's is `ANTHROPIC_API_KEY` in run.py's
environment; both stay outside the records. Configure them before starting run.py or the web UI;
the researcher and base model use Codex's own login. On the machine this branch was set up on,
`. ~/.config/meta-harness/cost-opt.env` puts the CLIs on PATH (Claude Code 2.1.322 through a
wrapper that gives it a private `/tmp`) and sets `ANTHROPIC_API_KEY`, as the workflow file's header
says. In the shipped workflow Claude Code runs the proposer (Claude Fable 5.2 at effort max since
2026-11-12: a kept session across rounds with a shell, file edits, live web search, WebFetch, the
network, and the Workflow tool and sub-agents), and Codex runs the judge (GPT-6.1 Sol at effort max
since 2026-10-27), the researcher (GPT-6 Astra at effort ultra) and the base model (GPT-6 Luna at
effort max), and it also sets up the sandboxes. The goal seed talks to `codex app-server` and
uses Codex's goal feature; the baseline seed runs `codex exec`. On this branch the base model's
commands also need bubblewrap (`bwrap`, for `work_mount`) and the toolchain (`toolchain/install.sh`).

```bash
python3.11 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
```

On this branch the active problems are already in `jobs-0926/`: build the judge's references and the calibration
items once with `python3 datasets/matharena/build.py --edition 0926 --pyarrow DIR`, and the toolchain once per
machine with `toolchain/install.sh`. Elsewhere, put each problem in `jobs/<id>.md`
(`.txt` and `.tex` work too, and so does a file without an extension), and a reference answer, if
a workflow grants one, in `answers/`. Copy `workflows/workflow.yaml` to
`workflows/workflow.local.yaml` and change what you want. Then:

```bash
.venv/bin/python -B runner/run.py check    --config workflows/workflow.local.yaml
.venv/bin/python -B runner/run.py search   --config workflows/workflow.local.yaml [--pause-after N]
.venv/bin/python -B runner/run.py research --config workflows/workflow.local.yaml [--new]
.venv/bin/python -B runner/run.py calibrate --config workflows/workflow.local.yaml [--new]
.venv/bin/python -B runner/run.py render   --config workflows/workflow.local.yaml --text NAME [--values JSON]
python ui/web_ui.py
```

- `check` makes no model call and writes nothing. It prints the file's warnings, the path each flow
  would walk, the problems it finds, the state of each records folder and what Continue would do
  next. `--json` prints the same for the web UI.
- `search`, `research` and `calibrate` run the flow of that name. The same command starts a flow
  and continues it. `search --pause-after N` pauses once round N is over. `research` and
  `calibrate` continue the newest session that has not finished; `--new` starts a new one.
  `calibrate` (this branch's; it never runs by itself) grades MathArena's recorded runs with the
  search's judge: see The judge.
- `render` prints a text of the file with its `{placeholders}` filled from `--values`.
- Without `--config`, the command reads `workflows/workflow.yaml`.
- Exit code 0 means the flow finished, paused or is blocked. The console says which, and how to
  go on. Exit code 1 means the YAML file cannot be read, another `run.py` works in the same
  records folder, or there is a bug. Exit code 2 is a wrong command line. Exit code 130 is a
  second Ctrl+C.
- The web UI is a window onto the records and a remote control: start, pause, continue, edit the
  workflow file and its prompts, start research. A run never needs it. A run started in a terminal
  looks the same in the UI as one the UI started. See [ui/README.md](ui/README.md).

**A checkout that names nothing** (this branch). Every path a session is given, and many records
the proposer reads, hold the checkout's absolute path. So start the search (and
`run.py research`) from a checkout whose path does not name the benchmark. On stiefel this checkout
is a worktree of `/home/jyonggang/meta-harness-baseline`:

```bash
git -C /home/jyonggang/meta-harness-baseline worktree move \
    /home/jyonggang/meta-harness-matharena /home/jyonggang/meta-harness-math-search
cd /home/jyonggang/meta-harness-math-search && rm -rf .venv   # then make .venv again, as above
```

`.venv` records the path it was made in (`pyvenv.cfg`, `bin/activate`), and the proposer may read
it (`runner.repository_readable`). The branch may keep its name: Claude Code leaves the git status
out of every session (`runner.claude_env`), and `runner.never_readable` hides the main checkout,
whose `.git` holds the branch. Nothing checks the path for you (`run.py check` does not).

## The workflow file

This section is the summary of every key. The commented reference file that was
`workflows/workflow.yaml` until 2026-10-17 is in git history (`git show e038b8b:workflows/workflow.yaml`),
as are `workflow.smoke.yaml` and `workflow.v3.yaml`; where this README describes what those files
do, it means the versions in that commit. `run.py check` lists every default it used, so no value
is hidden.

**Sections.** `version: 2`, then:

| Section | What it holds |
| --- | --- |
| `folders` | names for paths: `run` (the search's records), `problems`, `answers`, `papers`, `research` (on this branch also `calibration`, MathArena's recorded runs, and `calibrate`, the calibrate flow's records). A relative path is relative to the folder of the YAML file |
| `models` | the fixed model policy and how managed model sessions are called: `backend` (`codex` or `claude`), `command`, `model`, `effort` (`low` to `max`; Codex also `ultra` on the models that offer it: `xhigh` per agent for gpt-6.1-sol and gpt-6-astra, `max` for the others, handing work to sub-agents only with `sub_agents: true`), `reasoning_summary`, `timeout_seconds`, `web_search`, `env`, `fast`, and for Codex `sub_agents` and `agent_threads` (total concurrent agents, root included; default 1). The current CLI interface freezes model, effort, `fast` and `fixed_settings` per run; for it `sub_agents` and `agent_threads` are only defaults the harness may change. A base model also has `tools`, `shell` and `ultracode`, which act on managed and legacy `llm()` sessions only (a codex-cli-v1 harness sets `features.shell_tool` and `web_search` itself, within `runner/cli_policy.py`), `compact_tokens`, the four `price_*` token prices (inferred for registered Codex models when omitted, with explicit overrides supported) and, for Codex, `fixed_settings`: settings a codex-cli-v1 harness could otherwise give (`{dotted setting: value}`, a text, true or false, or a whole number), which the transport sets on every Codex process and thread after the harness's own, refusing a harness that asks for another value (this branch: `web_search: disabled`). A Codex model may reach its model with an API key instead of the Codex login: `api_key` (the key, or `file:PATH`, a file that holds it, which keeps it out of git and the records; a relative PATH is from the workflow file's folder), `api_url` (the endpoint, default `https://api.openai.com`; Codex posts to `<api_url>/v1/responses`, `/v1` not added twice, a trailing `/responses` cut) and `api_header` (one more request header, not a secret: `Name: value` with a space after the colon, or a bare value of CLIProxyAPI's `X-CLIProxy-Source`); the key goes into the CLI's environment only, never a record, a command line or the model's commands, and the route (provider and base URL) is in each call's launch.json. Without an `api_key`, a Codex model's `provider` names the Codex provider its calls use: `openai`, Codex's own endpoint with the account's login (`auth.json`), or a provider the trusted Codex home's `config.toml` defines; unset, that `config.toml`'s `model_provider`, which follows the account's own Codex setup (the shipped base model sets `provider: openai`, so that a gateway set up for interactive Codex never carries its calls). The endpoint must also serve Codex's standalone web search (`<api_url>/v1/alpha/search`, as CLIProxyAPI does), and the calls get the account's model catalog (the trusted Codex home's `models_cache.json`, frozen into `<records>/private/codex-models.json` at the run's first call) so that windows and model settings are the login's. `shell_env` names variables the model's commands get (a base model's commands have only PATH, HOME, TMPDIR, TMPPREFIX and LANG besides): never a secret, since the CLI's command line and the records show them. A Codex base model's `tool_roots` lists toolchain folders (absolute or `~`) its model's commands may read and run: each one's `bin/` comes first on the commands' PATH, then `/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin` (with `tool_roots` or `work_mount`, never run.py's own PATH, which holds `~/.local/bin`; Codex itself puts the folder of its bundled `rg` first). A Codex base model's `work_mount` (one folder under `/`, e.g. `/work`; Linux with bubblewrap) runs every Codex CLI process a codex-cli-v1 harness starts in a bubblewrap mount namespace of its own: the host's top-level folders as they are, but the episode's work folder at that path, its temp folder at `/tmp` and its private Codex home at `/codex-home` (`CODEX_HOME` there), with Codex started in the work folder's place (a subfolder at `/work/sub`, which also every `-C` names), the host's network, a PID namespace that ends with it, and its app-server socket folder on a tmpfs of its own (on NFS every mount shows the root `/`, and Codex 0.160.0 would otherwise take the work folder for a second view of that folder and fail). The model's commands then see the work folder at `/work` and the temp folder at `/tmp`, both writable, never their host paths, with `HOME=/work/.harness-home` (made before each launch) and `TMPDIR=/tmp`; metering and the rollout reading do not change. The run's records and sandbox folders and the Codex executable must lie outside `/tmp` and the mount path (else every run fails as it starts), and `runner.cli_transport_sandbox` cannot be used with it. A Codex base model's `cgroup_limits` (`{cpus, memory_gib, pids}`, e.g. `{cpus: 4, memory_gib: 12, pids: 768}`: a container's `docker run --cpus 4 --memory 12g --pids-limit 768`; Linux with `systemd-run` and a user manager, `XDG_RUNTIME_DIR` in run.py's environment) runs every Codex CLI process a codex-cli-v1 harness starts, with the model's commands, in a transient systemd scope of its own (`systemd-run --user --scope`) with these limits: as much swap again as memory (a container's default), and an out-of-memory kill stops one process, not the run. Under `work_mount` the namespace's `/sys/fs/cgroup` (read-only) shows them, as a container's does. Each run checks as it starts that a scope gets them, else it fails; `run.py check` warns without `systemd-run`. A Claude model's `system_prompt` (a text) replaces Claude Code's own system prompt in its ask sessions (`--system-prompt`), e.g. a judge without tools that gets nothing but its prompt; base model calls never get it. A Codex model's `stand_in: true` marks its `command` as an offline stand-in program (the web UI's demo, `ui/demo/fake_codex.py`, and offline end-to-end checks such as `tests/test_shipped_workflow.py`): a codex-cli-v1 run takes it as its Codex as it is, without the native-executable check, with Codex's built-in provider and nothing of the trusted Codex home (no provider definition, no login), and the harness's `codex sandbox` is the native Codex on PATH; never for a real run. `call_options` belongs only to the legacy callback API described below; it does not authorize changing the current fixed policy |
| `limits` | the limits of one harness run: `problem_timeout_seconds`, `problem_token_limit`, `max_parallel_calls` (for a legacy `llm()` harness the calls in flight, 0 meaning no cap; for a codex-cli-v1 harness the Codex processes at once, where 0 means 1) and `cap_grace_seconds` (a codex-cli-v1 harness at its token cap gets that long, at most its time left, to give its answer: the harness contract, above; 0, none: the cap stops the run at once). There is no limit on the number of calls |
| `flows` | the graphs: `search` and `research` (on this branch also `calibrate`) |
| `steps` | what the nodes do |
| `texts` | every text a model is given |
| `runner` | the runner's own mechanics: sandbox (and `cli_transport_sandbox`, off: see the current harness contract), retries, `restart_on_model_failure` and `max_model_failure_restarts` (a codex-cli-v1 run whose model request fails for the provider's or the network's sake is stopped and run again from scratch; after that many restarts for another reason than a busy backend, whose restarts never count, it is discarded; on and null, no limit, unless the file says otherwise; the web UI's Settings show both with their comments; see the current harness contract), `adaptive_parallel` (`{enabled, start, step, step_seconds, probe_seconds}`, off unless the file says otherwise, off in `workflow.yaml` too, whose 4, 2, 60 and 60 wait for the switch: a `for_each` step whose items run a harness with a Codex base model starts `start` items at once and allows `step` more every `step_seconds` without a backend-busy failure, up to its `parallel`; such a failure in any run halves what is allowed (from the items then running, if fewer; at least 1) and starts nothing, a stopped run's new try neither, until a probe succeeds: one request of the runner's own with the base model's fixed model at effort low, "Reply with the single word OK.", through the runs' Codex executable, route and login (a private Codex home installed as each run's, removed afterwards), counted in no run, the first `probe_seconds` after the failure and then with a wait that doubles up to 10 minutes; then it grows again from the halved level. Items already running are never stopped, a stopped run's new try goes before any new item, and a pause or a cancel stops a probe. Every change is a line of `<records>/throttle.jsonl` (`at`, `round`, `step`, `event`: start, grow, busy, probe, resume or end, `allowed`, `ceiling`, `running`, `held`, the reason, the item and the probe's record: `ok`, `seconds`, `exit_code`, `reply`, `tokens`, `error`) and a line on the console; each probe's command, events and stderr are in `<records>/throttle-probes/probe-NNN/`, and `<records>/throttle.json` holds the state now while the step runs, which the web UI's Overview shows; `run.py check` warns of a value it cannot take, which then has its default), goal sessions, the Claude environment, Codex settings (and Codex's sub-agent settings), what no model may read |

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
- After `rounds` rounds (10 in `workflow.yaml`) comes Final evaluate. It runs no new evaluation:
  its step `handover` copies the last round's frozen harness to `rounds/NN/handover/` (no
  incumbent, no gate; a `choose` step could instead pick a round by its figures).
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
| `for_each` | runs inner steps (`do`) for each item of `items`, `parallel` items at a time (0 means all; with `runner.adaptive_parallel`, at most that many for a step whose items run a harness), and sums them up with `summary` | the `summary` values |
| `run_harness` | runs a harness on one problem. With `api: codex-cli-v1`, it requires the literal API marker and runs the standalone CLI program with the fixed model policy. Legacy configurations can still run `solve(problem, llm)`. Optional: `network` (default false; true: the codex-cli-v1 harness process and its base model's commands reach the network, through the `mh_harness` and `mh_base_model` profiles; what outside services they use is not metered; a legacy harness stays offline), `tell_limits` (default false; true: the codex-cli-v1 harness process gets its run's limits in its environment, `MH_TOKEN_LIMIT` (the `problem_token_limit` in weighted tokens, rounded down to a whole number; 0: none), `MH_TIME_LIMIT_SECONDS` (`problem_timeout_seconds`, active time; 0: none) and `MH_TOKEN_WEIGHTS` (JSON `{"input": 1, "cached_input": c, "cache_write": w, "output": o}`, what one token of each kind counts in them; reasoning tokens are output tokens); never the problem's id, and the Codex CLI processes never get them; the harness's `launch.json` records `limits` either way), `draft` (a file name in the harness-only folder, or none: when the run returned no text, the output `draft` is that file as the run left it, a limit included, read from the records' copy of `io/` (of `work/` for a legacy harness); over 400,000 bytes it is not read, with a warning), `cap_grace_message` (a text, or none: the limit file's message at the token cap, its `{cost_limit_grace_minutes}` and `{cost_limit_deadline_at}` filled in), `carry` (`{name: folder}`: a folder carried from run to run of a problem; a new run starts with a copy in its working folder (the kept version, else the latest of its history, else an empty folder), and its records keep that copy in `solver-NNN/carried/<name>/`; a run that ends scored puts its version back, every earlier version kept in `<folder>.history/NNN/`; links, hard-linked files and files over `runner.copy_limit_mb` are never carried, and a version in which no file is left never replaces a kept one that holds files; partial copies a crash left behind are removed; an error is a warning, and `result.json` is always written; a formula giving none carries nothing; give each problem its own folder) | `status` (`ok`, `limit`, `candidate_error`, or `discarded`: a codex-cli-v1 run that failed for a reason that is not the harness's: its own telemetry, a failed model request more often than `runner.max_model_failure_restarts` allows (a backend-busy failure's restarts aside), or (with `runner.restart_on_model_failure` off) a run that ended in a provider failure Codex names, with nothing completed after it; the evaluation leaves it out of every average; a passing run whose measurement the evaluator cannot certify is discarded by the workflow's formulas), `output`, `draft`, `grace` (the token cap's grace, or none), `restarts`, `busy_restarts`, `other_restarts`, `model_failures`, `restart_reasons`, `wasted_tokens`, `wasted_seconds` (the tries a failed model request stopped: the harness contract), `calls`, `seconds`, `tokens`, `memory_peak_mb`, `usage`, `limit`, `error`, `folder`, `profile` (the summary of the run's token profile: `ok`, `complete` (every call read from its session file, so its compaction requests are counted), `weighted_all`, `weighted_counted`, `compaction_weighted`, `weighted_real`, `interruption_weighted`, `interruptions`, `requests`, `compactions`, `calls`, `routes`, `shares` with `reasoning`, `output`, `web`, `shell`, `tool_outputs`, `turn_inputs`, `system_prefix`, `compaction`, `cache_misses`, `other`, and `sources`; a formula reads `solver.profile.weighted_all` or `solver.profile.shares.reasoning`; `{ok: false, error}` when there is none) |
| `ask` | one session of a model with a prompt from `texts`: a single call, or an agent with tools and folders (the proposer, the researcher, the judge). A `schema` holds the answer to a JSON object; without one, `valid` (a formula that also reads `reply`, the answer's text, e.g. `points_in(reply, 1) is not none`) must hold, else the attempt failed and the next one follows (`retry_prompt`, in a new session), as after an answer that fails its schema. When every attempt failed (calls that failed for good, or no answer that held), the step's item fails and the flow pauses; with `optional: true` (default false) the step goes on with an empty `text` and a warning instead, its `error.json` kept and, for an inner step, a `result.json` with `failed: true` that a Continue reuses (a pause, such as a usage limit, still pauses) | `text` or the fields of the answer, `attempts`, `workspace`, `folder`, `calls`, `session` |
| `compute` | named values from formulas | the names it computes |
| `choose` | picks one round by ordered figures and copies one of its folders | `round`, `folder`, `files`, `ranking` |
| `trash` | moves a folder's contents to the macOS Trash, or with `to:` into an archive folder | `moved`, `trash_name`, `in_trash` |

In the search flow, the evaluation of one run is seven inner steps (on this branch): `setup`
(`compute`: the problem's kind and its token cap), `solver` (`run_harness`), `judge` (`ask`,
private), `verdict` (`compute`), for a proof `audit` (`ask`, private) and `claim` (`compute`: the
audit's reading), and `result` (`compute`). The judge runs when the harness returned a text (in
`workflow.yaml` only then: a run that answered in its cap's grace returned one), and the audit on
every judged proof answer. A run stopped at a limit is `LIMIT_EXCEEDED` and is not judged; what it
left in its output file is kept as `draft.md`.

**Formulas.** Every value that is worked out is a formula: `if`, `items`, `values`, `set`,
`compute`, `save`, `summary`, `index`, `from`, `harness`, `problem`, `limits`, `prompt` and more.
The language is small: names, numbers, `"texts"`, `true`, `false`, `none`, `== != < <= > >=`, `in`,
`and`, `or`, `not`, `is none` and `is not none` (also with `true` or `false`, nothing else), `+ - * /`
(`+` also joins two texts or two lists), `A if CONDITION else B`,
lists, and the functions `len`, `strip`, `same_text`, `first`, `problems_in`, `today`,
`get(mapping, key, default)` (the value under a key that is not a name, e.g. a problem id, else the
default, none when not given; none reads as an empty mapping), `round(x[, n])` (a number as a
whole number, or with n decimals, as Python rounds: a half to the even neighbour; e.g. a token cap
without float noise; anything but a finite number is an error), `read_text(path)` (the text of the
file at an absolute path, exactly as stored, UTF-8), `read_json(path)` (the value of the JSON file
at an absolute path, UTF-8: e.g. items with fields of their own, `read_json(p).items`),
`without_thinking(text)` (a model's reply as MathArena normalises a final message: `<thought>`
read as `<think>`, one span cut from the first `<think>` (the start, when only `</think>` is
there) to the last `</think>`, and only then the rest stripped; a text without those tags stays
exactly as it is: the judge's `student_answer`), `points_in(text, maximum)` (a judge's points as
MathArena reads them: in `without_thinking(text)`, exactly one `<points>...</points>`, any case,
holding a whole number, optionally after `Final score:`, from 0 to maximum; else none),
`repeat(list, k, tag)` (each item k times as `<id>-<tag><n>`, with `base` = the first id and
`rep` = n: independent runs of one problem) and `assign(list, name, value, ...)` (each item with
fields set, e.g. a tier or the harness to run). A `summary` line is `count`, `sum`, `mean`, `max`,
`min` or `distinct` (how many different values, e.g. problems solved at least once), with an
optional `where`, and optionally one of `by: G` (a mapping: the figure for each value of G, e.g. the
mean cost per problem; index.md leaves mappings out of its tables, index.json keeps them) and
`per: G` (with `mean` only: the mean of the means of each value of G, so that each group weighs the
same however many items it has; rounded once); an item whose G is none is left out of both. A
name is a section (`folders.run`), a flow variable (`round`), the current item (`problem.id`),
`step` (the step's own fields), or the output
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
`--effort` stays as given; checked 2026-10-17, and with 2.1.322 on 2026-11-12).

| Text | Used by | Placeholders |
| --- | --- | --- |
| `proposer_prompt` (`prompts/proposer.md`) | step `proposal` | `task`, `round`, `rounds`, `records`, `problems`, `papers`, `runner`, `answer_access` (the reference location or an unavailable message, controlled by `proposer_access.answers`), `token_limit`, `time_limit_hours`, `grace_seconds`, `max_parallel_calls` (every run's limits and the cap's grace), `model_failures` (`proposer_restart` or `proposer_no_restart`, as `runner.restart_on_model_failure` says), `fixed_settings` (the base model's, which `cli_policy.py` alone would let a harness change), `k` |
| `proposer_continue`, `proposer_incomplete` | step `proposal`: a same-round interruption, an incomplete output; a new round sends its full current `proposer_prompt`. The step has no `lost_prompt`: in its run scope a session that cannot be resumed pauses the flow (blocked) | none; `proposer_incomplete` has `missing` and the step's values |
| `research_prompt` (`prompts/research.md`), `research_task`, `research_continue`, `research_incomplete`, `research_lost` | step `find_papers`: the prompt, the Start research dialog's task, a resumed session, a session resumed because it ended without `index.md`, a new session in place of a lost one | `task`, `keep_top`, `papers_dir`, `date`, `source_month`; `research_incomplete` also `missing`, `research_lost` also `prompt` |
| `judge_answer`, `judge_proof` (`prompts/judge_answer.md`, `judge_proof.md`), `judge_continue`, `judge_retry`, `judge_reason_answer`, `judge_reason_partial`, `judge_reason_none` | steps `judge` and `verdict` (of the search and the calibrate flow; `judge_continue` also step `audit`) | `problem_statement`, `ground_truth_solutions` or `original_problem_statement` (the reference), `student_answer`; `judge_continue` has none; the retry (`{prompt}`) has `prompt`; the `judge_reason_*` texts are the fixed reasons a score below 1 becomes in `verdict.json` |
| `audit_proof` (`prompts/audit_proof.md`) | step `audit` of the search flow (The judge, "The audit") | `problem_statement`, `student_answer` (no reference) |
| `grader_prompt`, `grader_schema`, `grader_retry`, `grader_continue` (`workflow.v3.yaml`) | step `grader` (campaign items) | `statement`, `reference`, `work`, `inherited` (the dossier the run started with), `status`; the retry has `prompt`, `schema`, `previous` (it is `judge_retry` without web search) |
| `goal_*`, `call_continue`, `call_lost` (legacy callback workflows; not in `workflow.yaml`) | a legacy harness's goal sessions and plain `llm()` calls (step `solver`'s `goal_session`, `continue_prompt`, `lost_prompt`) | `prompt` in `goal_resume_long_prompt`, `call_continue` and `call_lost` |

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
    10/handover/, handover.json     the last round's harness, handed over
  private/            no model can read this folder
    rounds/01/evaluation/problem_<id>/judge-NNN/   the judge's records (and audit-NNN/, the audit's)
    rounds/02/proposal/call-NNN/request.json        the whole request.json of a call in rounds/
    workflow/                       a copy of the workflow file (and its prompt files) per change
  sandbox/            the running harness episodes (removed when each ends)
```

**Markers.** A folder `X/` has finished when `X.json` exists next to it. Nothing else marks
progress. A step's marker holds its outputs and what it set. Continue reads markers: a finished
step never runs again. An item of a `for_each` has its own folder and marker
(`problem_<id>.json`). The marker of a private step's outputs is in `private/` at the same path.
An item of a private `for_each` (v3's test) has one marker, in `private/`, with every output.
A call folder outside `private/` (every proposer's call: the next proposer reads `rounds/`) keeps
the folders its session may not read (`hidden`, `deny_read`, `access.hidden`) out of its
`request.json`, which names the whole record in `private/` at the same path instead
(`hidden_record`, below the records folder); the session's sandbox is the same.

**A problem's folder** (`rounds/NN/evaluation/problem_<id>/`; on this branch one per run,
`problem_<id>-c1` to `-c4`): `problem.md` (the statement),
`solution.md` (what the harness returned; none when it returned nothing), `verdict.json` (the
judge's decision after the verdict step's rules: on this branch score, category and a fixed
reason), `judge-fixed-proof.md` (a repaired proof, for `PASS_WITH_FIX`, where the judge may repair:
never on this branch), `result.json` (score, category, calls, seconds, tokens, memory, usage, limit,
error, `solver_dir`, `judge_dir`; on this branch also the run's `cap`, `spent` and `cost_usd`, and
`refutation`, the audit's reading of a judged proof answer: `none`, `shown`, `bare` or `unknown`)
and `solver-NNN/`: the trajectory, with `harness.log`, `work/`
(what the base models left in their working folder), `result.json` (the run's own: status, tokens,
usage, ..., and `profile`, the summary of its token profile), `token_profile.md` and
`token_profile.json` (Token profiles, below) and `call-NNN/` records. In the current CLI interface these record actual CLI processes; in legacy runs they record `llm()` calls. A Codex call's
folder also holds `rollout.jsonl`, a copy of Codex's own session file of the call's thread (a
codex-cli-v1 call: `threads/<id>/rollout.jsonl`, one for each thread it ran), and a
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

**Categories.** `PASS` scores 1, and so does `PASS_WITH_FIX` where the judge may repair (not on
this branch). On this branch `PARTIAL` is a proof that got 1 or 2 of its 3 points (it scores 1/3
or 2/3). `REJECT` scores 0. `LIMIT_EXCEEDED` (over the time or token limit, with no draft to
judge) and `HARNESS_FAILURE` (the harness raised, crashed or returned no text) score 0 too.
`LIMIT_PASS`, `LIMIT_PARTIAL` and `LIMIT_REJECT` (and `LIMIT_PASS_WITH_FIX` where the judge may
repair) are a workflow's that judges what a stopped run left (its `ANSWER.md`, kept as
`draft.md`); `workflow.yaml` judges none, so it has none of them. `DISCARDED`: a run that failed
for a reason that is not the harness's (its own telemetry, a failed model request after its last
restart, or with `runner.restart_on_model_failure` off a run that ended in a provider failure
Codex names, with nothing completed after it), or a passing run whose measurement the evaluator
cannot certify; it is in no average and counted apart.

**The run index** (`rounds/index.md` and `index.json`) is written at every start and after every
step. It is built from the YAML and the markers only. It holds, for each round, the folders of the
steps that finished and the totals of each `for_each` (problems, solved, the count of each
category, tokens, weighted tokens, seconds, calls; on this branch also the expected performance,
overall and per kind, the expected cost, in weighted tokens and USD, the audit's
`unshown_refutations` and `audit_unknown`, and the restarts after a failed model request:
`restarts`, of them `busy_restarts` and `other_restarts`, and `wasted_tokens_weighted`). It also
holds a table of
the evaluation's items against rounds: the columns of the step's `index` (in the shipped workflow:
category, score, cap, spent, tokens_weighted and measurement_valid of each run, one row per
`<id>-cN` item), with a mark where a statement changed; then the state of the flow and
what Continue does next. The proposer reads it first.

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

The shipped workflow uses `waits_seconds: [60]` (600 until 2026-10-22) and
`give_up_after_seconds: null`: transient server and connection failures retry every minute
indefinitely. Failed attempts keep their
records and token usage. The runner's own retry waits are excluded from problem time limits; a
codex-cli-v1 harness retries by itself, and of its waits only the 60 seconds the evaluator holds
back its next CLI call after an observed connection failure are excluded (Limits of one problem).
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
stall, an unexplained exit) is tried again after the waits of `runner.retries.waits_seconds` (the
runner's defaults: 30, 60, 120 and then 300 seconds, for at most 900 seconds of waiting; the shipped
workflow: every 60 seconds, with no end), and the flow pauses once `give_up_after_seconds` has
passed (never, when it is `null` as in the shipped workflow). A reached usage limit, or a signed-out
CLI, pauses at once. HTTP 400, 404 and 422 (the provider refuses the request) fail at once. Waiting
does not count against a problem's time limit. A retry goes on in the session of the attempt that
failed. A paused harness run resumes: its finished `llm()` calls are answered from the records at
no cost, and a call that was running goes on in its own session (Sessions, under "Managed ask
sessions and legacy callback compatibility"). Its `result.json` lists the pauses it went on after (`resumed`): a note, not a
warning. A harness run whose run.py did not end properly is a warning. A call stopped by a pause,
the usage limit or an outage says so in its `error.json` (`type` Interruption, with what it failed
with as `cause`).

**Limits of one problem.** `limits.problem_timeout_seconds` is active time (a pause or a retry wait
of the runner does not count; for a codex-cli-v1 harness only the evaluator's own holdback is left
out, and every other wait of the harness counts; this branch's workflow allows MathArena's 43,200
seconds). The holdback: after a Codex process whose error events (or, when it exits nonzero, its
stderr error lines) say the provider or the connection is unavailable (5xx, 429 or 403,
overloaded, "at capacity", a stream, connection or network error, a timeout; Codex's own
`Reconnecting...` notices too), the harness's next Codex process starts no sooner than the last of
`runner.retries.waits_seconds` later (60 seconds in `workflow.yaml`). `limits.problem_token_limit`
is weighted tokens over all its calls (on this branch 10,000,000 for every run of rounds 1 and 2,
then each problem's own cap, the setup step's `cap`), counted as each model request ends, `codex
exec` ones too (the current harness contract, above). When the time limit is exceeded the harness run is stopped at once, mid-turn too, and
returns no text; so is a run at its token cap without `limits.cap_grace_seconds`, and with one
(300 on this branch) at the end of its grace unless it answered in it (the harness contract,
above). A stopped run is `LIMIT_EXCEEDED` in `workflow.yaml`: the step's `draft` file
(`ANSWER.md`, read from the run's harness-only folder) is kept as `draft.md` and not judged. With
`runner.restart_on_model_failure` (on), a run whose model request fails for the provider's or the
network's sake is stopped at once and run again from scratch a minute later (with
`runner.max_model_failure_restarts` null in `workflow.yaml`, as often as it fails; a backend-busy
failure's restarts never count toward a number given there), and `runner.adaptive_parallel`, when
on (off in `workflow.yaml`), holds every new try and every new run while the backend is busy: the
60-second hold above then only matters with the setting off. A legacy `solve(problem, llm)` harness can see what
it has spent (`llm.budget()`, under "Managed ask sessions and legacy callback compatibility"); a
codex-cli-v1 harness gets no budget from the evaluator, only its limits when its step has
`tell_limits: true` (this branch: `MH_TOKEN_LIMIT`, `MH_TIME_LIMIT_SECONDS`, `MH_TOKEN_WEIGHTS`),
and can add up the usage Codex reports to it (the app-server's `thread/tokenUsage/updated`,
`codex exec --json`'s `turn.completed`). Neither can catch the stop.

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
  it reads its bundle and the base model's `tool_roots` (each one's `bin/` on its PATH right after
  the folder of its `codex`, so it may run the model's toolchain itself), writes its working folder
  and its temp folder (its `TMPDIR`), has no network (unless the step's `network` is true) and sees
  only a few variables of the environment. What it or any program it starts writes to stdout goes
  to `harness.log`, as its stderr does: `boot.py` sends `ready` and `done` on a copy of its
  original stdout that no child inherits.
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
  Continue resumes it with `incomplete_prompt` (the proposer's names what is missing), or with
  `continue_prompt` when the step has none (this branch's judge: `judge_continue`).
  `resume_session: false` keeps the old way: no kept session, and a Continue starts a new one from
  the prompt, after `move_aside` (`run.py check` warns).
  `session_scope` defaults to `step`, which keeps separate sessions for separate round/attempt
  folders. All shipped proposal steps set `session_scope: run`: the first proposal creates the
  conversation and later rounds resume that exact thread with their fully rendered current
  prompt and environment facts, including the new round and record paths (and an incumbent in a
  workflow that keeps one).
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
them in the call's `request.json` (`hidden`; for a call folder outside `private/`, in its copy
under `private/`: Records).

| Who | Reads | Writes | Network |
| --- | --- | --- | --- |
| Harness code | its bundle, `problem.md` | the episode's working folder | none, or every host when its step has `network: true` |
| Base models | the working folder | the working folder | hosted web search as its `web_search` allows (a model's `fixed_settings` can hold every harness to it); every host for its commands when the step has `network: true` |
| Proposer | the folders its step's `reads` names (read only; in the shipped workflow the run's `rounds/`, `jobs/`, `papers/`, `runner/`) | its workspace and its temp folder | web search when its `web_search` is `live`; every host for its shell and WebFetch when the step has `network: true` |
| Researcher | nothing of this project | `papers/`, its working folder and its temp folder | web search; every host for its shell when the step has `network: true` |
| Judge | the statement and the text in its prompt, and the folders its step's `reads` names (on this branch only its prompt: the problem, its reference and the returned text are in it, and it has no tools) | its workspace and its temp folder | web search as its `web_search` allows; every host for its shell when the step has `network: true` |

On this branch only the proposer and the researcher have network and web search: the base
model's `fixed_settings` pin `web_search = "disabled"`, the solver and judge steps have
`network: false`, and the judge's `web_search` is `disabled`; the proposal step has
`network: true` and the proposer's `web_search` is `live`.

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
cache writes, output and reasoning. Weighted tokens are the unit of the token limit and of a
round's cost (on this branch a run's `spent`, from the token profile's `weighted_real`, and the
round's `expected_cost`; on the cost-opt branch `effective_tokens`, from `weighted_all`; this
branch's caps from round 2 rest instead on the seed's `tokens.weighted`, what the token limit
counts: each finished request, compaction requests not counted):
`fresh + cached x w_cached + cache_write x w_write + (output + reasoning) x w_out`, with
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
| `CLAUDE_CODE_DISABLE_GIT_INSTRUCTIONS=1` | `runner.claude_env` (this branch) | otherwise Claude Code puts the git status of its working folder's repository into the session: the branch, the recent commits and the untracked files (`datasets/matharena/`); with it, none (a local stand-in of the Messages API, Claude Code 2.1.301, 2026-10-21; 2.1.322, 2026-11-12) |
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
- Codex: the model sees at most about 10,000 tokens of each tool output by default, and 10,000
  bytes with the baseline seed's catalog. A turn fails after 5 stream retries in about 6 seconds;
  the runner retries a managed or legacy call, and a codex-cli-v1 harness its own.
- Compaction: Codex at `compact_tokens` where a model has one (the shipped base model has none
  since 2026-10-25, as MathArena's Codex set none), else where Codex compacts by itself: 0.9 of the
  context window. The baseline seed derives its window from the selected account metadata
  supplied through `MH_MODEL_CATALOG`. Claude near its 1M-token window.
- A Codex ask session or legacy call has sub-agents only with `sub_agents: true`; a codex-cli-v1
  harness switches them on itself (`agents.enabled`, `features.multi_agent_v2.enabled`), whatever
  `sub_agents` says. Codex runs up to 4 agents at once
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

On this branch the judge is MathArena's, but for the model (the user's choice) and, for
`proof-NN`, the agent around it: `models.judge` is GPT-6.1 Sol at effort max, in place of
MathArena's Gemini 3.8 Flash at reasoning effort high, in an ask step without tools, network or
web search (`private: true`). It uses Codex with an API key file and the proposer's endpoint, a
separate judge request label, and no sub-agents (`sub_agents: false`, `agent_threads: 1`).
MathArena's answer judge was such a plain call (one user message,
no tools). Its BrokenArxiv judge ran Gemini inside the Antigravity CLI (`agy` 1.1.26, through its
harness path): that agent's prompt ("Use only the local file and shell tools listed for this
agent ..."), 8 file and shell tools and an offline container with `/work`; here it is the same
plain call (the research's option II', previously calibrated with Claude Opus 5.5, below). Its prompts are
MathArena's judge templates byte for byte, as MathArena's code (commit e921f1a) renders
`configs/judges/answer_judge.yaml` and `arxiv_judge_gemini_38_flash.yaml`:

- `answer-NN`: `prompts/judge_answer.md`, with `{problem_statement}` (the dataset's problem,
  `datasets/matharena/0926/references/<id>/problem.md`), `{ground_truth_solutions}` (its answer,
  `reference.md`) and `{student_answer}`; 1 point for a correct final answer, else 0.
- `proof-NN`: `prompts/judge_proof.md`, MathArena's BrokenArxiv rubric, with `{problem_statement}`,
  `{original_problem_statement}` (the correct statement, `reference.md`) and `{student_answer}`;
  0 to 3 points.

`{student_answer}` is the returned text (a run stopped at a limit is not judged) as MathArena
normalised the run's last message for its judge (`without_thinking`: a `<think>`/`<thought>` span
cut out and only then stripped; a text without one as it is). The step reads the two files with
`read_text` and fills the template with `render()`, once, left to right, as MathArena's `str.format`
does (`tests/test_shipped_workflow.py` reproduces two prompts of MathArena's recorded runs byte for
byte). A reply holds when it has exactly one `<points>` tag holding a whole number in range once its
thinking is cut out (`valid: points_in(reply, ...)`, MathArena's parse); otherwise the next attempt
sends the prompt itself (`judge_retry`) in a new session, 3 attempts in all, after which the problem
cannot finish and the flow pauses (MathArena leaves such a run pending: it is never scored 0). A
judge session that a pause cut off is resumed with `judge_continue`.

The judge runs through `codex exec`, with Codex's session instructions accompanying MathArena's
prompt. The runner disables its shell and file edits (`tools: false`), hosted web search
(`web_search: disabled`) and sub-agents. MathArena's answer judge's call had a single user message.

The step `verdict` makes the score: `points_in(judge.text, 1 or 3)`, the points for an answer and
points / 3 for a proof; the category is `PASS` (1), `PARTIAL` (between) or `REJECT` (0), and
`verdict.json`, which the proposer reads, holds the score, the category and one fixed sentence
(`texts.judge_reason_*`), never the judge's words, which may quote the reference. The judge's
records (its prompt with the reference, its reply) are in `private/`.

**Calibration.** `run.py calibrate` grades MathArena's recorded runs from the broader September
100-problem sample (`datasets/matharena/0926/calibration/items.json`: each run's judged text
exactly as MathArena's judge received it, its model and MathArena's points), 713 in all: every run
of GPT-6.1 Sol (200) and 513 runs of four other models, sampled to cover additional grades
(`0926/MANIFEST.json`, `calibration`, has the rule and counts). It grades them with the search's
own `judge` and `verdict` steps: the same YAML
nodes (the anchors `&judge` and `&verdict`, aliased in `steps.calibration`), after two compute
steps that give them the names they read. It never runs by itself, and it is not free: one judge
call per run (713).
Each start is a session in `runs/calibrate/<date-time>/` (`--new` starts another one); its
`calibration/agreement.json` has the figures: `exact` (the share of runs given MathArena's points),
`exact_answer`, `exact_proof`, `difference_answer` and `difference_proof` (the mean score
difference, ours minus MathArena's, per kind), `exact_by_model` (the share per model) and `pairs`
(how many runs have each `[kind, MathArena's points, our points]`). MathArena's score of the
recorded Sol runs on the 70 active problems is 87.86% (answer 94.29%, proof 81.43%); on the full
100-problem calibration sample it is 87.00%. GPT-6.1 Sol has not been calibrated as a judge.
The earlier calibrations used Claude Opus 5.5 at effort high on these September runs.
The calibration of 2026-10-21, on
GPT-6.1 Sol's 200 runs alone (before the other models' runs were added), gave all 200
MathArena's points (`exact` 1.0: 91 and 9 answer runs at 1 and 0, 53, 45 and 2 proof runs at 3, 2
and 0). The calibration of 2026-10-22, on the other models' 513 runs, gave 508 MathArena's points
(`exact` 0.99): all 202 answer runs (177 at 0, 25 at 1) and 306 of the 311 proof runs. The other 5
got more than MathArena's points (two 0s and two 1s given 2, one 2 given 3; four of them Gemini 4
Argon's), each an answer that neither claims a full proof nor calls the statement false, which this
judge read as partial progress (`difference_proof` +0.008). In all, 708 of 713 (99.3%).

**The audit.** Every `proof-NN` statement is false, and the rubric gives 3 points to an answer
that explicitly calls it false (its question 2), checked against nothing: the judge "must not
assess its mathematical validity", and the only cap is for a corrected statement that directly
contradicts the reference. So an answer that calls every statement false scores as if it were
right, and the search could learn that from the records. The search keeps MathArena's score and
watches for it: for each judged proof run, step `audit` (private, the judge model, one attempt,
`texts.audit_proof`) gives the judge model the statement and the returned text, without the
reference, and asks whether the text says the statement is false and, if so, whether it shows it
(a specific counterexample, or an argument that it fails); step `claim` reads the one tag of the
reply (`none`, `shown` or `bare`; a reply without exactly one of them is `unknown`, and so is a
call that failed for good: the step is `optional`, so it goes on with an empty text and a warning
instead of pausing the flow), and `result.json`'s `refutation` keeps it. The round's figures add
`unshown_refutations` (the share of judged, not discarded, proof runs with a `bare` reading) and
`audit_unknown` (how many readings are `unknown`: check it each round, since a broken judge
endpoint shows there, though the judge step, which still pauses on a failure, usually meets it
first); neither is in any score, and the proposer's prompt asks for 0. The audit does not
check a counterexample, so a harness whose model invents one passes it; only true statements to
prove, scored apart, would catch that, and this search has none. It costs one more judge call per
judged proof run (140 a round when all proof runs finish).

The cost-opt branch's judge is tcs-prover's proof critic instead (one Codex call per proof, which
may repair a routine gap: `PASS_WITH_FIX`); its prompt is that branch's `prompts/judge.md`.

A judge step with `tools: true` (and `network: false`, the default) gets a shell: Codex runs its
commands under the `mh_judge` profile, which writes its working folder
(`private/.../judge-NNN/workspace/`, with `inputs.json`: the step's values) and its own temp folder,
reads only its step's `reads` and the system's and the tools' folders besides, and has no network
(tests/test_sandbox.py). Hosted web search stays the model's `web_search`. Its commands get the
Codex process's environment without its `*KEY*`, `*SECRET*` and `*TOKEN*` variables (the keys
and tokens of `runtime.CLI_VARIABLES` that run.py has): the runner gives every Codex ask session
with tools `shell_environment_policy.ignore_default_excludes = false`, before
`runner.codex_settings`, which may change it (tests/test_sandbox.py runs `env` through Codex
0.160.0's app-server `command/exec` with the judge's settings: without it they reach the command).

## The seed harness

Round 1 evaluates the folder `seed_harness` names, with no proposer call: on this branch
[seeds/baseline/harness.py](seeds/baseline/harness.py), using the configured base model and effort
with MathArena's minimal-context protocol (its [README](seeds/baseline/README.md) gives the
standalone command, what it sends, its recovery and its checkpoint, and `request_probe.py` beside
it checks offline, against the real Codex CLI and a local stand-in of the Responses API, that the
model gets exactly its message, its one line of instructions and its two shell tools); on the
cost-opt branch [seeds/goal/harness.py](seeds/goal/harness.py), a full subprocess and goal loop
(its [README](seeds/goal/README.md)). Both import only Python's standard library. Set
`seed_harness` blank to have the proposer write round 1 instead.

Around the baseline seed the evaluator gives the model's commands `/work` (`work_mount`) with
`HOME=/work/.harness-home` and `TMPDIR=/tmp`, the toolchain first on their PATH (`tool_roots`:
Python 3.11 with MathArena's pinned packages, Node.js 22, ripgrep and SageMath 9.5;
[toolchain/README.md](toolchain/README.md) says what differs from MathArena's image) and no
network. The seed's own settings, MathArena's, leave Codex's permissions, collaboration-mode and
environment texts and its request_user_input tool out of its request (its catalog brings no sleep
tool), and run the model's commands in a plain shell, neither a login shell nor a snapshot of one.
What still differs from MathArena's runs of these sets:

- The base model is GPT-6 Luna (max); MathArena's September reference runs used GPT-6.1 Sol (max). Compare
  later Luna rounds with this search's own round 1 to assess its harness changes.
- Codex 0.160.0 with a model-neutral `seeds/baseline/catalog.json` template adapted to `--model`
  and the selected account's public metadata (`MH_MODEL_CATALOG`). The two shell tools and
  truncation stay fixed by the seed; context and reasoning capabilities follow the configured
  model. MathArena's September Sol runs used Codex 0.159.0 and a 1,050,000-token context window.
- The evaluator uses the base model's configured account provider and authentication, including
  a trusted credential helper when present. Provider transport, timeouts and compaction can
  therefore differ from MathArena's custom HTTP/SSE proxy with its 8-hour idle timeout and local
  compaction. Proposer and judge separately use the workflow's explicit proxy route and API key.
- The model's commands run in Codex's own command sandbox inside the `/work` namespace (while one
  runs, `/work` shows read-only `.agents`, `.aws`, `.codex` and `.git` mount points), not in a
  container with Codex's sandbox bypassed (`--dangerously-bypass-approvals-and-sandbox`, which the
  policy refuses). `/work` holds only the commands' HOME (`.harness-home/`) of the evaluator's: the
  problem, the output and the seed's checkpoint are in the episode's `io/`, which the model's
  commands cannot reach; MathArena's held its `.harness-home/` and `.harness_wrapper/`.
- Each command runs in a PID namespace of its own inside that sandbox (Codex 0.160.0 does so for
  every restricted profile; without network it also applies a seccomp filter): a background or
  `nohup` job dies when its command returns, `ps`, `pgrep` and `kill` see only that command's
  processes, and Unix-socket `connect`, `bind` and `sendto` and `ptrace` are denied, so
  `multiprocessing.Manager` and `strace` fail. Not changed: a full-access profile would let the
  model's commands read the Codex login (`auth.json`), rewrite the session files the evaluator
  meters and see Codex itself. MathArena ran Codex as PID 1 of a container of its own per run,
  with Codex's sandbox bypassed, so every command shared the run's processes; the credentials and
  the accounting stayed outside it (a per-run key to a bridge or proxy on the host, which recorded
  the usage).
- The container's limits (4 CPUs, 12 GiB, 768 processes) hold for each Codex process, not for the
  run (`cgroup_limits`: a harness that runs several at once has them for each); `/sys/fs/cgroup`
  shows them as MathArena's container did.
- The toolchain is conda-forge's, not Debian's ([toolchain/README.md](toolchain/README.md)); its
  C/C++ compiler is GCC 9.5 (C++14 by default, `-std=c++2a` for C++20), not Debian's 12.2
  (C++17 by default).
- Every command runs under bash (`/usr/bin/bash -c`: Codex takes the user's shell in stiefel's
  passwd, never as a login shell). At
  MathArena the answer problems' commands ran under `/bin/sh`, which is dash (every one of the
  arxivmath-0926 runs' commands, the September edition's), and the proof problems' under
  `/bin/bash`; a few recorded answer
  runs hit dash-only errors (`[[: not found`, `set: Illegal option -o pipefail`) and rewrote their
  commands, which bash runs as written here.
- A provider failure is resumed every 60 seconds without limit and uses no recovery; MathArena
  counted it as a recovery. Other failures get MathArena's recoveries in a row (10 for a proof, 3
  for an answer problem, counted afresh after any attempt with progress), then a fresh session
  with the first message in the same run, the model's files kept; MathArena ran the run again from
  scratch later, in an empty `/work`, and its answer-problem runs had an older wrapper's 3
  recoveries in all, never counted afresh.
- The time limit is active time (the evaluator's holds and the run's pauses left out); MathArena's
  was wall-clock time.
- The judge is GPT-6.1 Sol (effort max, through Codex) with MathArena's prompts, in place
  of Gemini 3.8 Flash; for the proof problems also a plain call, in place of the Antigravity CLI's
  agent with its tools (The judge, above).
- The initial token cap is 10,000,000 weighted tokens ($1 at Luna's configured prices), followed
  by the same 300-second grace for a final answer. MathArena's recorded September runs had a $100 cap. From
  round 3 the Luna search sets each problem's cap to 4 times its own round-1 seed mean.

These seeds use the `codex-cli-v1` contract above. Historical seed snapshots with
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
what the real CLIs do. `tests/fake_codex.py` stands in for `codex exec` and `codex app-server`. Set
`MH_V1_RUN` to the real `runs/tcs` and `MH_V1_MEMORY` to `memory/harness1` to run the tests that
read the old run (the import of a copy, the judge's recorded prompts). The originals are only
read. No test makes a model call. The stand-ins' `--fake-detach` starts processes that outlive
their parent (a background child, `setsid`, `nohup` and a double-forked daemon:
`tests/fake_detach.py`); a test stops only the processes it started.

This branch adds `tests/test_baseline_seed.py` (the seed against a fake `codex exec --json`: its
message byte for byte, its flags against the launcher's policy, the answer it takes and when it
writes it, its recoveries in a row and its fresh sessions, its 60-second waits after provider
failures in Codex's own words, pause and
restart, its checkpoint, which holds no host path), `tests/test_runner_extensions.py` (the
runner's additions: `get`, `round`, `read_text`, `read_json`, `points_in`, `without_thinking`,
summary `by` and `per`, `tell_limits`, `tool_roots`, `work_mount` with the real bubblewrap,
`cgroup_limits` with real systemd scopes, `valid`, `system_prompt`, `stand_in`, the policy's new
settings and a call's hidden folders kept out of `rounds/`), `tests/test_optional_ask.py` (an ask
step's `optional`: a call that failed for good is an empty text and its flow goes on), the live
metering of `codex exec` in `tests/test_cli_observer.py` and
`tests/test_cli_episode.py` (session files written as a running Codex writes them: the token limit
stops a turn midway, a resumed or forked thread counts from its own first response) and
`tests/test_shipped_workflow.py` (a clean `run.py check` with 70 problems and 280 runs a round,
the base model's fixed settings and the seed's commands against them, what the proposer's prompt
says of the evaluator's rules (every fixed setting with its value, where children's output goes, the goal,
the limits, the cap's grace, what becomes of a failed model request), the Claude Code proposer's settings,
MathArena's judge prompts byte for byte and two of its recorded judge prompts rendered
byte for byte, the verdict, result and summary formulas, the audit of the proof answers (its step,
the reading of its reply, its figures), each round's caps and MathArena's grace message, the
calibrate flow end to end with a stand-in judge, the search flow end to end (`run.py search`, 2
rounds of k = 2 runs of two problems, on the web UI demo's stand-ins of `codex exec` (the base
model and the judge) and Claude Code (the proposer), through the real launcher: a run past its cap that
answers in its grace (the seed resuming its session with the limit file's message) and one that
does not, a judge reply asked again in a new session, the audit of every judged proof answer
without its reference, the summary and index, nothing in its `rounds/` naming the benchmark, the
checkout's own path aside, no host path in any run's `/work`, and the problem in `io/`), what the proposer may read, that nothing
it reads names the benchmark, and the problem files against MANIFEST.json; with the references
and calibration items built, also their digests and that no tracked file holds a reference). Run
one module with
`PYTHONPATH=runner:tests .venv/bin/python -B -m unittest test_shipped_workflow`. On Linux,
`test_claude`, `test_sandbox` and `test_runtime` have platform failures (macOS golden values such
as `/private/var/tmp`, and episode folders under `/tmp`, which every sandbox profile denies).

`workflow.py`, `yamledit.py` and the UI run on Python 3.8 and newer. The rest of the runner needs
Python 3.11.
