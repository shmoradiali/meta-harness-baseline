# Meta-harness v3: a search that measures what it changes

Branch `meta-harness-v3`. Run it with `workflows/workflow.v3.yaml`. This file covers four things:
- why runs/tcs3 stayed flat for 8 rounds;
- what v3 changes, and the evidence for each change;
- how to run it;
- what is still open.

The full diagnosis is in `archive/2026-10-12_v3-diagnosis/` of the main working folder (the archive is not
tracked). It holds `DIAGNOSIS.md` plus 29 reports: on the 10 harness-evolution sources, the 10 math-agent
papers, the cost and noise, every proposal, problems 01, 07 and 18, the 15 open problems, the data set's
history, and the runner.

## 1. What went wrong in runs/tcs3 (rounds 1-8)

Every round solved 1 of 18 problems, always the same one (18). The 17 others ended LIMIT_EXCEEDED in every
round. The run cost about $3,717 at list prices: evaluation $2,612, proposer $1,095 (29%), judge $10.

| cause | evidence |
|---|---|
| **No problem a better harness could flip** (the main cause) | 15 of the 18 are open research questions, and none was resolved by 2026-10-12: 0 solves in 105+ runs. 01 has an answer, but its key idea never appeared in 9 runs. 07's only solve (tcs2) took 11.58M weighted tokens, above the 9.7M cap. 18 passes under any harness. When tcs3 was built, the problems the seed solved only sometimes or at a high cost (14 at 1.5M, 19 at 2.6M, 17 at 3.1M, 20 at 6.0M) were left out, and the cheap round-1 passes were replaced. That is exactly the variation a search needs. |
| **Failures carried no information** | 119 of 126 runs in rounds 1-7, with 98.9% of the evaluation tokens, were stopped at the limit and never judged: 0 REJECTs in 7 rounds. Every design decision rested on the proposer's own reading of single runs. |
| **Nothing was measured twice** | One run per problem per round, never repeated. The seed's "flips" between tcs2 and tcs3 are a prompt change (18) and contamination (03); only 07's is unexplained. Run-to-run noise is unknown, so no change could be told from noise. |
| **No control and no selection** | No matched-budget seed arm. Every proposal became the next harness: no incumbent, no gate, no revert. Each round rewrote 35-60% of the code; harness.py grew from 21 to 513 lines and the prompts from one string to 90 KB in 28 files. |
| **The solved problem got dearer** | Every redesign aimed at the 17 unsolvable problems and put 29-38% of the budget into fixed stages (surveys, explorers, reviews) in front of the call that solves. On 18 that call cost 0.29-0.95M in every round, while the run totals rose from 0.43M (seed) to as much as 3.25M. |
| **The proposer** | $108-205 per round, 60-69% of its sub-agent effort spent on forensic re-analysis. It could not test anything on the base model. It never saw tcs2's results or the harness-evolution papers (its library was the proof-agent one). |

The harness-evolution papers predict all of this:
- **Rethinking the Evaluation of Harness Evolution** (Wang et al. 2026): harness evolution fails to beat
  the same budget spent on more samples of the seed, and does not transfer to held-out tasks, unless the
  tasks are "neither saturated nor entirely unsolved" and give an external, fine-grained signal.
- **RRSI** (Xia et al. 2026): selection is the main control of cost and complexity. Unregularized
  evolution raised tokens per trial by 144% for +0.6 points out of distribution.
- **Beagle / DarwinX**, **HarnessOpt-Bench**, **Evo-Bench** and **Recuris** argue the same: measure the
  unevolved harness first, run repeats, keep an archive and a gate, use small attributable edits, prune,
  and test on held-out tasks.

## 2. What v3 changes

The engine is the same. Everything new is generic and driven by the YAML file (section 4).

### Data set: `datasets/v3/` (10 problems, your choice of 2026-10-12)

| tier | folder | problems | job |
|---|---|---|---|
| search | `search/` | 20_two_visit_density_one, 18_irreducible_set_enumeration, 17_subjective_and_market_fairness, 19_trail_trap_pspace, 14_randomized_removable_knapsack, 02_steiner_lower: the six most expensive statements the seed has solved (0.43-6.0M; 18 also hit the limit once) | **goal 1: cut the cost and keep solving.** Run k = 3 times per round. The gate decides on these runs. |
| campaign | `campaign/` | 01_det_par_reach, 07_Naskrecki: the two problems with your answers | **goal 2: guide the runs toward the answer.** One run each per round. A `dossier/` folder is carried from round to round so the rounds add up, and a private grader scores the milestones. |
| test | `test/` | 06_det_VC, 14_polylogarithmic_joint_reconfiguration: open problems that exactly match published questions, rated the least hopeless of the 15 (1-3% per run) | **goal 3: nothing is learned from them.** Run only in Final evaluate, the final harness against the seed. Their records are private and the proposer never sees the folder. A held-out long shot, not a measurement: at 1-3% per run, an arm of 2 problems × `test_k` = 2 runs solves nothing with probability 0.89-0.96, so the test cannot show a difference between the arms. |
| references | `answers/<id>/` | `reference.md` for each search problem (the judged PASS text of the seed's earlier run), `reference.tex` and `rubric.md` for the two campaign problems | Read by the proposer and the grader only. |

`datasets/v3/MANIFEST.json` gives each statement's source and sha256. Caveats:
- 19's key ingredient (arXiv 2609.18330) appeared in Sept 2026.
- 14's passing answer is a series, not a closed form.
- 02's PASS may be a new result.
- 18's answer is conditional (ETH).
- No reference has had a human check.

### Evaluation: every run tells something

- **Repeats and a control in the same window.** Each round runs the candidate k = 3 times on each search
  problem. From round 2 on it also runs the incumbent `refresh_k` = 1 time on each, at the same time. Round 1
  is the seed's baseline: it measures the run-to-run spread on which the gate's margins should be set.
- **Judging at the limit.** The harness keeps its best complete solution in `ANSWER.md`. When the limit stops
  a run, that file is judged: LIMIT_PASS or LIMIT_REJECT, with the judge's reasons. The judged text is kept
  as `draft.md`, and `verdict.json` has the run's category (LIMIT_...). LIMIT_PASS counts as solved
  (`draft_counts: true`). With `draft_counts: false`, ANSWER.md is still judged (and paid for) and the
  category is still LIMIT_PASS or LIMIT_REJECT, but the run scores 0. The proposer no longer has to choose
  between "a wrap-up phase" and "nothing".
- **Cost that cannot be gamed by failing cheaply.** A run's *effective tokens* are its weighted tokens if it
  solved the problem, else the problem's whole limit. The gate's cost is their mean over the search runs, so
  a harness saves only if it keeps solving.
- **A milestone grader for the campaign problems.** It is a private Codex session that reads the run's
  `work/` (ANSWER.md, dossier/, notes), the dossier the run started with (`carried/dossier/` in its
  records) and the reference and rubric. It returns progress (0-1), per-milestone grades, the furthest point
  reached (with what the run added beyond the dossier it got) and the gap. They go into `result.json` for
  the proposer; the harness never sees them. Progress is cumulative: it counts what the run holds, its
  inherited dossier included, so a round's own contribution is the difference from the round before.
  Rubrics: 01 has 7 levels (G1-G7, the crux G6 counted twice); 07 has M1-M6 (the base change counted
  twice).
- **Dossiers.** A campaign run starts with `dossier/` copied from `runs/v3/campaign/<id>/` (empty the first
  time), and its version is put back when it ends. The run's records keep what it got in
  `solver-NNN/carried/dossier/`, and every earlier version is kept in `<id>.history/NNN/`. Links,
  hard-linked files and files over `runner.copy_limit_mb` are never carried, and a version in which no file
  could be kept never replaces one that holds files. Eight rounds on 07 become one long effort, not eight
  restarts. That matters because 07's only solve took more than one cap. Every campaign run writes the
  dossier, a candidate the gate rejects included: what any harness proved is kept.

### Search: an incumbent, a gate and a revert

- In round 1 the seed is accepted. From then on a candidate replaces the incumbent only when, over the
  search runs, both of these hold:
  - its cost is at most (1 − cost_margin) × the incumbent's;
  - its pass rate is at least the incumbent's − pass_margin.

  Defaults: 0.10 and 0.06. The candidate's figures are exact (the gate works them out from the sums, not
  from the summary's rounded means).
- The incumbent's figures pool its search runs: round 1's seed runs (k per problem), then the refresh runs
  of every round since the incumbent won. The runs with which a later candidate won are left out: they won
  because they happened to be cheap, and they read 10-15% below what the harness really costs (a winner's
  curse). So a candidate that wins from round 2 on starts with an empty pool, which its refresh runs fill,
  and `refresh_k` must be at least 1 from round 2 on: with 0, no later candidate can be accepted. Raising
  `refresh_k` to k makes the comparison tighter, at the cost of more runs.
- The decision and the figures are flow variables, so the run index shows them per round: `accepted`,
  `candidate_cost`, `candidate_pass_rate`, `incumbent_cost`, `incumbent_pass_rate`, `incumbent`,
  `incumbent_round`.
- The proposer starts from the incumbent. Rejected candidates stay in the records.
- Final evaluate runs the test tier, then hands over the incumbent. `test_k: 0` skips the test; the
  handover still runs.

### The proposer (`prompts/proposer_v3.md`)

- **Your three goals in your order.** Each comes with the figures that measure it: the gate's cost and pass
  rate for goal 1, the grader's progress and gap for goal 2 (progress is cumulative; the run's
  `carried/dossier/` shows what it started with), and goal 3 off limits.
- **At most three attributable changes per round.** Each needs a hypothesis and a predicted effect on cost,
  pass rate and campaign progress, and next round checks it. The changes go in a ledger in rationale.md.
  Remove gadgets with no measured gain. No fixed stages in front of the first attempt unless measured runs
  show they pay off.
- **Your leakage rules, unchanged**, now also covering rubrics and grades.
- **Both libraries.** `papers/` (proof agents) and `papers-evolution/` (the archived harness-evolution
  library, which the tcs3 proposer never saw).
- **Its own cost is named.** It should read the figures first and trajectories only where the figures raise
  a question.

### The seed (`seeds/v3`)

This is the goal seed of tcs3 (`seeds/goal`, one goal session; tcs2's seed, the same without its conjecture
clause, solved 10 of 20 there). It adds ETH and SETH next to P != NP, "If the problem asks a question,
commit to one answer and prove it.", and the two conventions: ANSWER.md and dossier/. Its prompt is the same
on every problem (it says what to do if the folder holds a dossier/), so a resumed run asks what it asked
before even if a call moved dossier/. It is also the control arm of the final test.

## 3. How to run

From the repository folder (this branch):

```bash
.venv/bin/python -B runner/run.py check  --config workflows/workflow.v3.yaml   # no model call; 0 warnings
.venv/bin/python -B runner/run.py search --config workflows/workflow.v3.yaml --pause-after 1
python ui/web_ui.py --config workflows/workflow.v3.yaml                        # or use the web UI
```

- **Pause after round 1.** Round 1 is the seed's baseline. Look at the spread of the 3 runs per search
  problem, then set `gate.cost_margin` and `gate.pass_margin` from it. The margins can be edited while the
  run is paused.
- **Records** go to `runs/v3/`.
- **Seeing the gate:** `rounds/index.md` shows the figures and the decision per round.
- **Test results** are in `runs/v3/private/rounds/NN/test.json` and the problem folders beside it.
- **Knobs in the YAML:**
  - `flows.search.variables`: `rounds`, `k`, `refresh_k` (at least 1), `test_k` (0: no test),
    `draft_counts`;
  - `limits`, `limits_campaign`, `limits_test` (one per tier);
  - `gate`.
  - `limits_campaign` is worth raising if 07 keeps stopping close to the end.
  - Keep `limits.problem_token_limit` and `draft_counts` unchanged for the whole run. The incumbent's
    pooled figures were computed with them; a change is noted at the next start, but nothing adjusts the
    pool, so a candidate's runs would be compared with runs counted under other rules (a higher limit makes
    every candidate failure dearer than the pool's). The gate's cost also needs that limit: with 0, every
    run costs 0 and the gate decides on the pass rate alone.

**Expected cost per round** at the default 9.7M limits (estimate):
- search: 18 candidate runs + 6 refresh runs. Solved runs cost what they cost (seed 0.43-6.0M); unsolved
  runs pay the limit. Expect about 50-90M weighted;
- campaign: 2 runs, which usually go to the limit, about 19M;
- judge and grader: a few M.

That is about 75-115M weighted per round, or $150-230 at $2/M, plus the proposer, against about 170M per
round in tcs3. Each round also has about 26 parallel episodes against 18 before, so more Codex sessions run
at once.

**Once, at the end, the test:** 4 runs (the seed arm only, when no candidate ever won) or 8 (both arms),
each up to `limits_test` (9.7M): up to about 39M or 78M weighted ($78 or $155 at $2/M), plus their judge
calls.

## 4. Engine primitives added (generic, documented in README.md)

- **Formulas.**
  - `repeat(list, k, tag)` gives each item k times as `<id>-<tag><n>`, with `base` and `rep`.
  - `assign(list, name, value, ...)` sets fields on each item: tier, harness, arm.
  - `+` joins two lists.
- **Summary.** A `distinct` line counts different values, e.g. problems solved at least once.
- **`let:` on any step.** Named values worked out in order for `set` and `save`. The marker keeps them, so
  each gate decision is auditable.
- **`run_harness`.**
  - `draft:` names a working-folder file that becomes the output `draft` when the run returned no text (it
    stopped at a limit, or the harness failed). It is read from the records' copy of `work/`, and not at
    all when it is over 400,000 bytes (a warning). For a run that returned a text, `draft` is empty.
  - `carry: {name: folder}` carries a folder from run to run of a problem. A new run starts with a copy of
    the kept version (else the latest of its history, else an empty folder), and its records keep what it
    got in `solver-NNN/carried/<name>/`. At the end the run's version becomes the kept one and the one
    before goes to `<folder>.history/NNN/`. Links, hard-linked files and files over
    `runner.copy_limit_mb` are skipped, and a version in which no file is left never replaces a kept one
    that holds files. Partial copies a crash left behind are removed; any error is a warning, and
    `result.json` is always written.
  - `harness:` may differ per item, which is how the incumbent's refresh runs work.
- **`llm.budget()` for harnesses.** It returns used, limit, remaining, seconds, time_limit and
  plain_calls_running; a harness asks it from the main thread, between calls. Its answers are journaled in
  state.json and replayed in order on a resume, so a resumed run that makes the same calls gets the figures
  it got before. As soon as the resumed harness makes a call that was not recorded, the answers left are
  dropped and the next ones are live. Only the first 1000 answers are journaled: later ones are live, with
  one warning.
- **A private `for_each`** (the test step): every record of the step is under `private/`, and each item
  writes one marker, with every output.
- **Check and warnings.**
  - `run.py check` counts the items of a for_each that reads an earlier step's output; for items made by
    `repeat()`, it counts the problems (distinct `base`) apart from the runs.
  - A `let` named like a section, a step, the for_each's item, an output of its step or a flow variable is a
    warning, and so is one named like a word of the formula language. `draft: null` is accepted.
  - The "problems changed since round N" warning now compares problems (`base`), not runs.

Tests: `tests/test_v3.py` (the formulas, carry, budget, and a three-round v3 walk with the gate accepting
and rejecting, the pool after each, a draft judged at the limit, the grader's inputs, and `test_k: 0`) and
`tests/test_v3_fixes.py` (the runner's fixes after the second review: the budget journal, carry, the let
values and checks). The existing suites pass. Tests are not tracked, as before.

## 5. Open points (in order of importance)

1. **The gate is a coarse filter, and it can be gamed through leakage.**
   - The noise is large for these samples. A simulation (solve rates 0.6-0.95, solved runs spread around
     the seed's costs, a failure at the cap) gives, with 6 problems × 3 runs and the default margins: a
     candidate that is no better is accepted about one time in three, and only large savings (about 25%
     or more) pass reliably, about three times in four. One failure instead of a solve moves a mean over
     18 runs by about 0.4M, the whole 10% margin. Better candidates still pass more often than worse
     ones. Noise-scaled margins or a confirmation round would be the next step.
   - A winner's own runs read 10-15% cheap (they won because they happened to be cheap), so they are
     kept out of its pool (section 2). After a win the pool holds only refresh runs: 6 per round at
     `refresh_k` = 1, which makes the next comparison noisy; `refresh_k` = k makes it tighter.
   - The gate rewards lower cost on six fixed problems whose references the proposer reads. The leakage
     review the proposer prompt requires (with an independent sub-agent) is the only defence.
     An independent leakage-review step before the evaluation would be stronger, at the cost of one more
     Claude session per round.
2. **Judge reliability is unmeasured.** The gate now selects on judge verdicts, and an optimizer can learn to
   fit a judge (Shabadi et al. 2026: 29-37% misses under guided attacks). Spot-check new PASSes yourself. A
   second judge from another model family on PASSes used for selection would be the next addition.
3. **The margins are defaults.** Set them from round 1's spread. With 6 problems × 3 runs only large gains
   (about 25% or more) are reliably visible (point 1). A gain the gate cannot see is not lost, because the
   candidate stays in the records, but it is not adopted.
4. **07 at the cap.** Its only solve needed 11.58M in one session. The dossier lets rounds add up. If the
   grader shows runs stopping near the last milestones, raise `limits_campaign` for it.
5. **Plain calls are invisible to the token limit until they end**, so a run can overshoot (up to 2M seen).
   Overshoot is counted in the tokens, but a hard cap would need live polling of Codex session files.
6. **Two base-model entries with the same model id collapse into one**, so the harness cannot choose a cheaper
   effort per call. Fixing this would give the proposer a real cost lever.
7. **The web UI knows v3 only in part.** The Problems page and the run pages work, and the ledger says that
   a limit run's ANSWER.md is judged. The private test step and the grader's grades are not shown: read
   them in `runs/v3/private/` and the `result.json` files. The handover is a copy, not a choice, so the
   handover panel is empty.
8. **The records' copy of `work/` keeps hard-linked files.** Only symbolic links are never copied there
   (carry, by contrast, skips hard links too). The draft and the grader read that copy, so a hard-linked
   ANSWER.md or dossier file is judged, graded and readable by the proposer like any other file. The
   proposer, who writes the harness, can read the answers anyway, so the practical risk is small.
9. **Not tracked by git, by your rule:** `datasets/v3/`, `seeds/v3/`, `papers-evolution/` and `tests/`. They
   exist in this worktree folder (`~/meta-harness-v3`). Copy them along if you move the branch elsewhere.
