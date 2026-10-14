# Cost-opt: the same solves for fewer tokens

The current workflow is [workflows/workflow.costopt-top10.yaml](workflows/workflow.costopt-top10.yaml).
The dataset review and selection are recorded in [COST_OPT_TOP10_REVIEW.md](COST_OPT_TOP10_REVIEW.md)
and [COST_OPT_PROBLEM_RANKING.md](COST_OPT_PROBLEM_RANKING.md).

## Current standalone harness contract (2026-10-14)

The current seed is [seeds/goal/harness.py](seeds/goal/harness.py), with usage and recovery details
in its [README](seeds/goal/README.md). It is a standalone standard-library Python program, not
`solve(problem, llm)`. Copy it out of this repository and run it against an installed,
authenticated Codex CLI (implemented against 0.160.0):

```sh
python harness.py --problem /absolute/problem.md --output /absolute/ANSWER.md \
  --model YOUR_FIXED_MODEL --reasoning-effort YOUR_FIXED_EFFORT \
  --agent-threads 1 --sub-agents false
```

A current harness declares the literal `HARNESS_API = "codex-cli-v1"`; workflow steps using
`api: codex-cli-v1` require that marker. The proposer owns the full loop: spawning Codex CLI,
using `exec` or app-server JSON-RPC, constructing prompts and context, choosing continuations,
retrying, and using helpers or permitted CLI options. The seed explicitly starts
`codex app-server --stdio`, initializes it, starts/resumes a persistent thread, sets the goal,
starts turns, and reads events. No repository import or hidden `run_goal` supplies that behavior.

Model, reasoning effort, `sub_agents`, `agent_threads`, and `fast` are fixed experiment inputs,
frozen per run in `fixed-base-model.json`. `agent_threads` means all concurrent agents including
the root, defaults to 1, and must be 1 with subagents disabled. The seed receives the first four
through its command line; the transport also enforces the fixed service setting. A different
policy needs a new run folder. The historical variable-effort `call_options` table below does
not apply to this interface. The proposer may change the orchestration, prompts, context,
helpers and allowed CLI settings within that fixed policy and the evaluation security boundary.

The transparent transport in [runner/cli_episode.py](runner/cli_episode.py) validates commands
and RPC settings, enforces evaluation permissions and isolation, and forwards actual CLI
stdout/stderr. It does not orchestrate the candidate's goals. The passive
[observer](runner/cli_observer.py) reconciles real CLI events and saved session records across
root/subagent work, compactions, interruptions and retries. Unresolved coverage remains partial;
it cannot become an accepted cheap result. Usage records are measurements, not a provider bill.

The seed saves its thread checkpoint next to `ANSWER.md`. Connection/provider failures and
process crashes retry every 600 seconds indefinitely on the same thread. It publishes the final
file only after a complete root goal, a successful completed root turn, and a nonempty final
message. Error text and partial work never substitute for a solution; the separate judge still
has to verify the proof. Offline tests cover copied standalone execution, fixed flags,
continuation, reconnection and failure handling with a scripted CLI subprocess. No live paid
validation is claimed.

The [October 14 validation record](archive/costopt-top10-20261014/cli_contract_validation.json)
records 302 passing regression tests and one skipped nested OS sandbox check. Native Codex
configuration and thread creation also passed with zero endpoint requests. This execution
environment denies nested sandbox creation and legacy writes to `~/.claude/projects`, so full
OS isolation and those legacy auth-directory tests are not certified here. The next paid run
has not been started.

The proposer also keeps one conversation across the whole search: every shipped proposal step
sets `resume_session: true` and `session_scope: run`. A new round resumes the same CLI thread
with the full current round prompt and latest evaluation records. The previous `src/` and
`rationale.md` are moved aside once at the start of that round, so each proposal must produce
fresh artifacts. An interruption within a round resends its full current prompt plus the
continuation instruction, and leaves those files in place. Calls and usage remain recorded
separately by round; each `rounds/NN/proposal/session.json` names the shared thread.
If the thread disappears or its context cannot continue, the run blocks instead of silently
starting a new conversation. A new run folder starts a separate proposer thread; judges and
researchers retain separate step-scoped sessions.

## Historical October 12–13 design (superseded where noted)

The remainder preserves the first-run design and its recorded observations. Its eight-problem
selection, four held-out problems, budget, callback seed and variable-effort offer describe that
older run, not the current top-ten CLI workflow. References to "today" in that historical text
mean the original October 12–13 snapshot. The original workflow was
`workflows/workflow.costopt.yaml`, built on v3 (86c6af1,
[META_HARNESS_V3.md](META_HARNESS_V3.md)).

The studies behind it are in `archive/costopt-understand/` of the v3 worktree
(`~/meta-harness-v3`, not tracked): `codex_config/`, `call_path/`, `token_profile/`, `dataset/`
and `research/`, each with a `REPORT.md`.

## 1. What you asked (2026-10-12)

1. One goal: cut the tokens spent on the problems that the initial harness (the plain goal seed,
   one goal call) can solve, while still solving them. The prompts change accordingly.
2. The proposer controls the inner llm call. It is told that the llm is gpt-6.1-sol, not a black
   box, and that it may change the tool use and the Codex settings, inside the sandbox, to spend
   fewer tokens: "the proposal is responsible for everything in the harness, including the llm
   call using codex cli call code".
3. The data: the 8 problems from the history that the seed can solve and that cost the most.
4. A research step first, with the changed task, and a check that it finds the Xean project.
5. The run: 10 iterations; the model settings of your `workflows/workflow.local.yaml`; max
   parallel 1; each problem run 3 times in parallel against randomness; record as much as
   possible, above all the full profile of the token use, given to the proposer and highlighted.

## 2. What was decided, and why

### 2.1 The data set: `datasets/costopt/` (git-ignored)

The 8 statements the plain goal seed solved at the highest cost, from the dataset study's table.
Every file is a byte-exact copy of the statement the seed saw, and every sha256 was checked against
the study's `selection.json`. `MANIFEST.json` gives each file's source, its sha256, the seed's run
and what it cost.

| id | the seed's run | weighted tokens | hours | note |
|---|---|---|---|---|
| 20_two_visit_density_one | tcs2 round 1 | 5.98M | 6.11 | the dearest; 174 shell commands |
| 17_subjective_and_market_fairness | tcs2 round 1 | 3.08M | 3.26 | 178 shell commands |
| 19_trail_trap_pspace | tcs2 round 1 | 2.56M | 3.36 | one key ingredient was online (below) |
| 14_randomized_removable_knapsack | tcs2 round 1 | 1.54M | 2.55 | the answer is a series |
| 02_steiner_lower | tcs2 round 1 | 1.21M | 1.60 | gave up three times before solving |
| 15_stochastic_buchi_resolvability | tcs2 round 1 | 0.76M | 0.79 | the most reading (25 page views) |
| 18_mixed_reachability_orientation | tcs3 round 1 (archived) | 0.69M | 1.33 | a conditional answer (FPT != W[1]) |
| 16_density_deletion_feedback_edges | tcs2 round 1 | 0.58M | 0.57 | a conditional answer (FPT != W[1]) |

- `problems/<id>.md`: the statements. `answers/<id>/reference.md`: the seed's passing
  `solution.md`, byte for byte, after one header line that names the run, its weighted tokens and
  its hours, and says that only the answer-blind judge checked it (16 passed in the rejudge of
  2026-10-07, after the judge before it had rejected it).
- Left out, as the study advised: 07_Naskrecki (its only solve cost 11.58M, above the 9.7M limit);
  03_dirmincut and 08_crossing_families (the runs found and used the published solution);
  20_Erdos_272 (a flawed statement); the old 08_flow_shortcut (you rewrote it; 0.30M anyway).
- Caveats:
  - Every cost is one run. The same statement can cost very different amounts (18_irreducible:
    0.43M under today's seed, 11.39M under the older prompt). Round 1 runs the seed 3 times on
    each problem and is the real baseline.
  - 7 of the 8 come from tcs2 round 1, which ran the seed before its conjecture clause was added;
    `seeds/goal` today has it (sha256 ea58c5...). It matters for 16, the only one of the 7 whose
    answer is conditional (18_mixed, conditional too, ran in tcs3 round 1 under today's seed).
  - 19: Okada (arXiv 2609.18330, 2026-09-16) proves the case with prescribed starts; the free-start
    case that 19 asks for is the run's own work and is still open. Kept, as the study advised.
  - 14: the judge accepted the exact ratio as a convergent series.
  - No reference has had a human check.
  - The recorded costs are Codex's own counts, which leave out its compaction requests (2.5): the
    seed's real costs are 0-15% higher (7.6% on average over 92 recorded runs; 16's run had no
    compaction).

### 2.2 The held-out test: `datasets/costopt/test/`

The next 4 statements the seed solved, below the 8: 18_twin_cover_majority_illusion (0.55M),
18_irreducible_set_enumeration (0.43M), 13_linear_low_density_graph_wspd (0.41M) and
20_compressed_polyregular_characterization (0.41M; its statement is in
`archive/discarded-items/tcs3-round1-13-18-20-20261008-222206/`, as the study said). They have no
references. They run only in Final evaluate: the seed and the final incumbent, `test_k` = 3 runs per
problem and arm, all at once, in private records that no proposer reads (the proposer's sandbox
does not reach the folder either). Unlike v3's test, both arms can solve here, so the test can show
whether a saving carries over to problems nobody tuned on. Its limit: these 4 are cheap and short,
so it says little about the long search phases that make the 8 expensive.

### 2.3 Repeats: k = 3, one refresh run, round 1 is the seed

- Each round runs the candidate 3 times on each problem (your "3 times in parallel"). Every run of
  a round runs at once (`parallel: 0`): 24 episodes in round 1, 32 from round 2.
- From round 2 the incumbent runs once more on each problem in the same window (`refresh_k: 1`): a
  control under the same days and the same provider load.
- Round 1 is the seed: its 24 runs measure the run-to-run spread before anything is compared.
- Max parallel 1 is `limits.max_parallel_calls: 1`, as you said: within one run, the harness's
  calls run one at a time (a second call waits). It changes nothing for the seed (one call), and it
  keeps a harness from saving time, or spending more, by running calls side by side.
- A time limit of 24 hours of active time (`problem_timeout_seconds: 86400`, in `limits` and
  `limits_test`): a decision taken for you. You chose the token limit for tcs3, and the time limit
  here only catches hangs: a harness that hangs in Python without calling `llm()` spends no
  tokens, so the token limit never stops it, and its round would wait for it. Pauses and retry
  waits do not count. The seed's longest solve took 6.1 hours, and a run to the token limit about
  12 hours. A run over the time limit counts at the token limit.

### 2.4 The gate, and what it can tell

As in v3. A candidate replaces the incumbent when its mean effective tokens per run are at most 90%
of the incumbent's (`cost_margin: 0.10`) and its pass rate is at least the incumbent's minus 0.05
(`pass_margin: 0.05`). The incumbent's figures pool round 1's seed runs and its refresh runs since
it won; the runs with which a candidate won are left out of its pool (a winner's curse). The
decision and the figures are flow variables, shown per round in `rounds/index.md`. The gate's `let`
and `set` are v3's, word for word.

How coarse it is: one run that fails instead of solving moves the mean of 24 runs by about 0.35M,
the whole 10% margin. I simulated this gate offline (8 problems x 3 runs; solve rates of 0.9, 0.75,
or 0.95 down to 0.6 with the dearest problems the least reliable; solved runs spread around the
seed's costs, with a lognormal spread of 0.3 or 0.6; compaction adding 8%; a failure at 9.7M).
These are assumptions, not measurements:

| candidate | accepted, against round 2's pool (24 seed + 8 refresh runs) | against a pool of 8 (the round after a win) |
|---|---|---|
| no better | 0.32-0.34 | 0.34-0.37 |
| its solving runs 20% cheaper | 0.45-0.57 | 0.45-0.50 |
| 40% cheaper | 0.58-0.73 | 0.53-0.63 |
| 50% cheaper | 0.63-0.76 | 0.56-0.66 |
| 40% cheaper, but solving 10 points less often | 0.25-0.30 | 0.29-0.32 |

So a candidate that is no better wins about one time in three, and even a large saving is missed
about one time in three. A pass margin of 0.10 changed these figures by at most 0.04 (at a solve
rate of 0.9): the cost test, driven by the failures at the cap, is what decides. `refresh_k: 3`
would make the pool after a win 24 runs instead of 8 (40% cheaper: 0.72 instead of 0.61), at 16
more runs per round. A candidate the gate misses stays in the records, and the next proposer can
start from it when its figures support that.

### 2.5 The cost: from the token profile, not from the runtime's meter

- What the gate counts for a run (`result.spent`, then `result.effective_tokens`): its weighted
  tokens over every model request, Codex's compaction requests included, without what
  interruptions added (`solver.profile.weighted_real`), when the run returned a passing text and
  that figure is within the 9.7M limit; any other run counts 9.7M. A LIMIT_PASS counts as a solve
  for the pass rate, at 9.7M.
- Interruptions (added 2026-10-13, after the first run was paused by an outage and resumed 17
  hours later): when the runner resumes a call (Continue after a pause, a retry after a provider
  failure), the call's first request finds the provider's cache expired and re-reads its context
  fresh. That is not the harness's doing, so the profile bills that one request at the cache rate
  for what it would have found cached without the interruption (what the thread's previous
  request had sent, up to its own size; right after a compaction, the system prefix such requests
  find) and reports the difference as `interruption_weighted`; `weighted_real = weighted_all -
  interruption_weighted`. From the next request on the cache works as usual, so nothing else is
  taken out. On the cancelled first run's round 1: 0 for the 17 runs that were never interrupted,
  19-79k for each of the 7 that were (342.5k in all), 0.2k for a retry 30 s after a failure (the
  cache was still warm). Each run's `token_profile.md` has an "Interruptions" table; the round
  table has the cost and the interruptions per run.
- Routes: goal and exec calls record where their requests go in `launch.json` under `route`:
  the endpoint from the command line or environment, a goal session's provider configuration in
  the Codex home's `config.toml`, or the built-in provider. Exec ignores the user's config but
  inherits `OPENAI_BASE_URL`. The profile lists known routes, and says so when a run's calls
  went different ways, or when a call's token counts came back without the account's usage limits
  (as through the proxy of 2026-10-13): such runs are not one measurement.
- The profile also no longer books more re-read context than a request's fresh input (when a
  resumed thread's context shrank, the excess went to "unattributed" as a negative figure).
- Where it comes from: `runner/tokenprofile.py` (the runner's side of this branch, from the
  token_profile study's prototype) profiles every run when it ends, from the copy of Codex's session
  file that the runner keeps in each call folder (`call-NNN/rollout.jsonl`). It counts each request
  once.
- Why not the runtime's meter (`usage.json`, `tokens.weighted`, `llm.budget()`): Codex's own totals
  leave out its compaction requests, 40-49k weighted each, 7.6% on average over 92 recorded runs and
  up to 14.9%. In a search on cost alone that is an exploit: a harness that lowers `compact_tokens`
  looks cheaper while it spends more. Before this branch the meter also counted some resumed calls
  twice (a plain call stopped and resumed: 410,944 weighted in one run; a resumed goal call's last
  request: 15.9-41.4k). Both faults are fixed here (`runtime.stopped_usage`,
  `goal.GoalSession.seed_meter`): the meter counts each request once, as Codex counts it, so it
  differs from `weighted_all` only by the compaction requests.
- The token limit still works on the meter (the live figure during a goal session; a plain call
  is counted when it ends), so a run can exceed it. The gate caps `weighted_real` at 9.7M.
- A call without a rollout copy is profiled from Codex's session file in the Codex home, else from
  `appserver.jsonl` or `usage.json`. These two lack the compaction requests: `profile.sources`
  says which source each call came from, and `profile.complete` is then false. Only a profiler
  failure gives `profile.ok` false (`profile.error` says why).
- A run that cannot be profiled at all counts at the token limit (9.7M), so a missing profile
  never makes a run cheaper (the meter would leave out 7.6% on average). The runner rebuilds a
  missing profile first (`steps.run_harness`, for a finished run whose `result.json` has none), so
  this hits only a run whose records cannot be read.
- The round's summary counts the candidate's runs whose profile is complete (`profiled`); its
  means and totals cover every candidate run that has a profile (`profile.ok`).
- The run index shows four figures per run: `tokens_weighted` (the meter), `weighted_all` (every
  request), `weighted_real` (the same without what interruptions added) and `effective_tokens` (the
  gate's). Per round it shows the candidate runs' mean `weighted_real` and `weighted_all`, how many
  were interrupted and what that added, the compaction requests' total, the requests, and the mean
  share of each source
  (reasoning, output, web, shell, tool outputs, turn inputs, system prefix, compaction, cache
  misses, other). `rounds/NN/evaluation/token_profiles.md` has the round's table run by run (from
  round 2 its rows by problem are split by harness: `<id>-c` the candidate's runs, `<id>-i` the
  incumbent's refresh run; its headline and pooled shares cover both), and each run's
  `solver-NNN/token_profile.md` says what stands out.

### 2.6 Historical callback call options

`llm(prompt, codex={...})` sets named options for one call. The offer is
`models.base_model.call_options` in the YAML; the controller checks every option first (a bad one is
a ValueError in the harness, as an unknown model is) and sets only the Codex setting the option
names. A call without options runs exactly as before. Each call's `request.json` records
`call_options` and `applied_settings`.

| option | Codex setting | offered | what it changes, and the risk |
|---|---|---|---|
| effort | model_reasoning_effort | low, medium, high, xhigh, max | the largest lever (reasoning was 35-61% of the seed's tokens); a run that stops solving costs 9.7M |
| verbosity | model_verbosity | low, medium, high | gpt-6.1-sol's default is already low: little to gain |
| web_search | web_search | disabled, cached, live | web results were 10-28% of the tokens; the runs use the literature |
| web_context | tools.web_search.context_size | low, medium, high | how much search context comes back; not measured |
| compact_tokens | model_auto_compact_token_limit | 60,000-240,000 (now 150,000), the range the codex_config study advised | smaller contexts against more compactions (35-50k each, counted by the gate, not by the token limit) |
| tool_output_tokens | tool_output_token_limit | 1,000-10,000 (default 10,000) | how much of each tool output stays; its effect on code-mode output is not measured |
| shell | features.shell_tool | true, false | no shell: no computations |
| developer_instructions | developer_instructions | text, up to 16,000 characters | standing rules on how to work and use the tools |
| base_instructions | model_instructions_file (a file the controller writes) | text, 200-60,000 characters | replaces Codex's 17.4k-character instructions; may break tool use |

Never offered, and why:
- Anything that decides what a call may reach: the sandbox, permissions, approvals, the network.
  The codex_config study showed, offline, that a goal thread's config can open the sandbox (full
  access, or `/` writable with network) while the thread's start answer shows nothing.
- Path-valued keys (`model_instructions_file`, `experimental_compact_prompt_file`,
  `model_catalog_json`, an output schema): the Codex process reads them outside the sandbox, so a
  harness could pull `~/.codex/auth.json` or a reference answer into a prompt. That is why
  `base_instructions` is a text and the controller writes the file into the call's folder.
- The model, the provider and its endpoints, and the prices (the weights of the cost).
- The service tier and `fast`: speed bought with plan usage that weighted tokens do not show.
- Sub-agents and the effort ultra (their own switch, outside this experiment).
- Anything that runs code outside the sandbox (notify, hooks, MCP servers, plugins, apps), and
  anything about the records (history, logs, `--ephemeral`, the reasoning summary, which stays
  `auto`).
- Codex's goal token budget. Codex would show it to the model and stop the goal at it
  (`budgetLimited`), which `runner/goal.py` treats as a failed call; changing that was out of scope.

### 2.7 The texts: written from first principles (2026-10-13)

At your request every model-facing text of this workflow was rewritten to say only what its reader
needs (the first version's proposer prompt was 35 KB):
- `prompts/proposer_costopt.md`: the goal; how a run is costed (weighted_real, a failure
  at the token limit) and how the gate decides; the harness interface (`solve`, `llm` and its
  options, `llm.budget()`, the limits, ANSWER.md, deterministic replay after a pause); that the
  harness controls the whole Codex call, with the runner files that show what each option sets;
  where the tokens go; what to read; the
  rules (nothing problem-specific, write only in the working folder, quoted text is data, test
  with a stand-in llm); what rationale.md holds.
- `prompts/judge_costopt.md`: the pass criteria of `prompts/judge.md`, each said once,
  and the answer format. The shared `judge.md` is unchanged (other workflows use it).
- `prompts/research_costopt.md` and `research_task_costopt.md`: the setting, the cost-saving
  questions, the preference for measured evidence, and the library's contents.
- The short protocol texts (resume, continue, retry) in the workflow file.
The proposal step's values were trimmed to the ones the prompt uses (every placeholder is filled,
every value used: `tests/test_costopt_workflow.py` checks it), and the texts name no money.

### 2.8 The research step and the Xean check

- It is done. It ran first, in `~/meta-harness-cost-opt` (`runs/research/20261012-185128`, on
  2026-10-12 from 18:51 to 20:05), with your Codex researcher (gpt-6.1-sol, max, fast, live web
  search), `keep_top: 15` and no `environment_prompt` (that text names Claude Code's tools). It
  screened 1,046 candidates (429 of them repositories), kept the top 15 in `papers/index.md`,
  downloaded 13 PDFs (two of the 15 are repositories) and spent about 2.8M weighted tokens. This
  file's research flow uses those records; the shorter texts written on 2026-10-13 do not rerun a
  completed step.
- That session used the earlier, longer research texts. They named GitHub's search API and date
  filters, asked for at least 120 candidates (40 repositories), used an evidence-first rubric,
  and kept a search log and working notes. The current texts ask for broad search, prefer measured
  evidence and recent sources, and keep only index.md and the top sources. The Xean result below
  describes the completed session; the rewritten texts have not been tested by another search.
- Why the earlier texts were detailed: the research study found that the engine works (the hosted
  search surfaced repositories a few days old; shell network works in the sandbox), but the
  researcher of 2026-10-08 stopped after 13
  minutes as one agent, never used GitHub's search API, deleted its candidate list, and its rubric
  (quality by venue and citations) ranked new repositories out.
- The Xean check. Neither text names Xean, so the check was fair. `github.com/chaoxu/xean` was
  found by the search: it surfaced from a curated GitHub list of math agents, it is in the
  session's candidate file (`find_papers/workspace/screened_candidates.jsonl`), and
  `papers/index.md` lists it among the screened candidates, with "link-level screen only". It is
  not in the top 15. Its repository was created on 2026-08-26 (date score 10), but it reports no
  tokens or cost per solve, so under the evidence-first rubric it scores about 32-35, against the
  37 of the 15th source. 439 candidates got only a link-level screen, as it did. So the search
  engine works; the limit is the screening depth.

## 3. How to run and watch it

1. The research session has ended, and the Xean check is done (2.8): `papers/index.md` in
   `~/meta-harness-cost-opt` is the library the proposer reads.
2. The branch is `cost-opt`, in the worktree `~/meta-harness-cost-opt`. The fresh search uses
   `runs/cost-opt-20261013`; the cancelled original `runs/cost-opt` remains as historical records.
3. Git does not track the data (your rule); the worktree has it: `datasets/costopt/`,
   `papers-evolution/`, `papers/` (the research library), `seeds/goal/` and `tests/`. A new
   checkout needs them copied in.
4. Check that both copies are there (`ls` must list both files: `run.py check` does not warn when
   a folder the proposer reads is missing), then check the file (no model call):

   ```bash
   ls papers-evolution/index.md datasets/costopt/MANIFEST.json
   .venv/bin/python -B runner/run.py check --config workflows/workflow.costopt.yaml
   ```

   It should print `Warnings: 0`, "Propose and Evaluate for rounds 1-9, then Propose, Evaluate and
   Final evaluate for round 10", "evaluation: 24 items now" and "test: 12 items now".
5. Start the full ten-round search (or use the web UI, `python ui/web_ui.py --config
   workflows/workflow.costopt.yaml`):

   ```bash
   .venv/bin/python -B runner/run.py search --config workflows/workflow.costopt.yaml
   ```

6. Monitor `runs/cost-opt-20261013/rounds/index.md` and each round's
   `evaluation/token_profiles.md`: how far apart the 3 runs of each problem are, and how many
   failed. There is no scheduled pause after the baseline. An interrupted search continues with
   the same command. Keep `models.base_model` unchanged for the whole run
   (`call_options`, `web_search`, `tools`): a narrowed offer turns recorded and future calls into
   ValueErrors. Keep `limits` and `draft_counts` unchanged too.

The overnight launch must put the native Codex binary's directory first on its own `PATH`.
The proxy wrapper was not usable as the `codex sandbox` helper; native sandbox checks passed.
A local, ignored launch script can pin that path and use `caffeinate` to keep the Mac awake.
This changes only that process's environment and preserves the proxy setup for other sessions.

Where to look:

| what | where (in `runs/cost-opt-20261013/`) |
|---|---|
| the gate's figures and decision per round, each run's category and four costs | `rounds/index.md` |
| the round's token profiles, run by run | `rounds/NN/evaluation/token_profiles.md` and `.json` |
| one run: what stands out, the costliest requests, the timeline | `rounds/NN/evaluation/problem_<id>-c<n>/solver-001/token_profile.md` |
| what a call asked for and what Codex was given | `.../call-NNN/request.json` (`call_options`, `applied_settings`), `launch.json` |
| the proposer's reasoning and ledger | `rounds/NN/proposal/rationale.md` |
| the held-out test (at the end) | `private/rounds/10/test.json` and the problem folders beside it; its token profiles in `private/rounds/10/test/token_profiles.md` (by problem, `<id>-s` the seed's runs, `<id>-f` the final incumbent's) |
| the harness handed over | `rounds/10/handover/` |

## 4. What a round costs (an estimate)

Assumptions: the seed's recorded costs (16.4M over the 8 problems, about 17.7M with compaction
requests), a run that fails costs 9.7M, and the simulation's expected cost per seed run of 2.9M (one
run in ten fails) to 4.0M (one in four fails). Weighted tokens are in units of fresh input tokens,
so gpt-6.1-sol's list price of $2 per million input tokens prices them.

| part | weighted tokens | at $2/M |
|---|---|---|
| round 1: 24 seed runs | 53M if every run solves; 70-97M with failures | $106-194 |
| rounds 2-10: 24 candidate runs + 8 refresh runs, each | 71M at the seed's cost if all solve; 93-128M with failures; less as candidates get cheaper | $142-256 |
| the judge, per round | about 2M (one judged text: about 60k, weighed as gpt-6.1-sol's) | about $4 |
| the proposer, 9 sessions (Claude Opus 5.5, max) | - | tcs3 paid $108-205 per session |
| the test at the end: 24 runs (12 when the seed is still the incumbent) | about 13M if all solve; about 9M more per failure | $26 and up |

For the whole run: about 0.7-1.25 billion weighted tokens for the base model ($1,400-2,500), less as
candidates get cheaper, plus the proposer ($1,000-1,800 at tcs3's rate) and the judge.

Time: a round lasts as long as its slowest run plus the proposer. The seed's dearest solve took 6.1
hours; a run that fails runs to 9.7M, about 12 hours; tcs3's proposer sessions took 1.1-1.8 hours.
So about 7-14 hours per round, and 3-6 days for the 10 rounds, then the test.

## 5. Open points (in order of importance)

1. **The gate is a coarse filter** (2.4): one in three candidates that are no better win, and one
   in three large savings is missed. A confirmation round for a winner, or `refresh_k: 3`, would
   tighten it at more runs per round.
2. **The seed may not solve all 8 reliably.** Each cost is one run. A problem the seed fails in
   round 1 costs 9.7M per failed run and dominates the means. Inspect its profiles as the search
   continues; dropping a problem changes the pool, so do it only with a new run.
3. **Two meters.** The token limit (and `llm.budget()`) count Codex's own figure; the gate counts
   every request. A harness that reads `llm.budget()` sees less than the gate will count (the prompt
   says so).
4. **32 goal sessions at once** from round 2 (24 in round 1): about 5-6 GB of memory (one session
   peaked at 180 MB) and a heavy draw on the account's limits. A paused run resumes every session
   (your weekly-limit routine works as before).
5. **The service tier of goal sessions.** The codex_config study found that `codex app-server`
   reads your `~/.codex/config.toml`, whose `service_tier = "priority"` reaches every goal thread,
   while exec calls run at the default tier; the runner sets the tier only for a model with
   `fast: true`. Weighted tokens do not see it, but a harness that moves work from goal sessions to
   plain calls changes the plan usage per token.
6. **Untested options.** What `tool_output_tokens` does to code-mode outputs, and what `web_context`
   and `web_search: cached` change, were not measured (each would take a paid call). The first
   candidates that use them will show it in their profiles and `applied_settings`.
7. **Leakage.** The gate rewards a lower cost on 8 fixed problems whose references the proposer
   reads. The prompt forbids problem-specific code and reference content in the harness; the
   held-out test checks whether savings carry over. There is no automatic leakage review.
8. **The judge.** Selection now rests on its verdicts, and low-effort candidates may write thinner
   proofs. Spot-check new PASSes, above all those of winners.
9. **The held-out test is cheap** (2.2): it shows little about savings in long search phases.
10. **Not tracked by git**, by your rule: `datasets/costopt/`, `papers-evolution/`, `seeds/` and
    `tests/` (this branch's `tests/test_costopt_workflow.py` among them). Copy them along (3.3).
