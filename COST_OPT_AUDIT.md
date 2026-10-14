# Cost-optimization dataset and accounting audit — 2026-10-14

**Current conclusion: the top ten are prepared as jobs for the next run.** The [fresh top-ten review](COST_OPT_TOP10_REVIEW.md) records the new literature/proof audit, statement clarifications, ten job files and validated separate workflow. All ten were retained; eight have historical PASS evidence and two downloaded proofs have manual review only. No next run has been launched. The [full combined ranking](COST_OPT_PROBLEM_RANKING.md) includes the 20 Downloads trajectories and all discovered research history across four local repositories, with names, raw tokens, weighted tokens, same-run solving times and exclusions.

The top-five selection below is the preceding snapshot, preserved for provenance. It is superseded by the top-ten preparation above.

| Rank | Selected problem | Maximum recorded raw tokens | Same-run solving time |
|---:|---|---:|---:|
| 1 | Naskrecki: prescribed elliptic-curve torsion and positive rank | 65,871,635 | 9:17:23 |
| 2 | Two-visit scheduling at density one | 18,965,737 | 6:06:33 |
| 3 | Simultaneous subjective and market fairness | 14,264,273 | 3:15:40 |
| 4 | Irreducible closed-set enumeration | 12,101,634 † | 2:10:42 |
| 5 | Unrestricted Steiner shortcut lower bound | 7,648,715 | 1:48:56 |

† Irreducible has partial historical telemetry. Its fixed-d quantifier was clarified; this cost belongs to the preserved original statement, not a fresh solve of the clarified text.

The [selected dataset](datasets/costopt-top5-20261014/README.md) contains these five statements, with the five user-supplied problems stored separately as uncalibrated candidates. Four historical statements are exact copies; the irreducible clarification is documented. No new solve was launched and the live experiment was not switched to this dataset.

The combined pool has **34 candidates: 14 historically judged successes and 20 manually reviewed downloaded submissions**. All 20 downloaded statements and complete submitted proofs were read; they have clear goals and no decisive proof gap or complete-answer leakage identified in the inspected evidence, but their records explicitly say **unjudged**. They remain potential candidates, not certified solved items. Their 42 calls reconcile internally; the largest downloaded raw total is 6,146,295, so the historical top five remain unchanged.

Four historical problems remain excluded: directed minimum cut and crossing families for exact-answer exposure; randomized removable knapsack and Erdős 272 for answer-format loopholes. Cheap but substantive tasks remain visible lower in the ranking. High-token stopped attempts, repaired proofs, and duplicate imports do not inflate successful-solving maxima.

**The earlier three-problem selection below is superseded.** Its minimum-time, repeated-seed, median-cost and 9.7M-cap filters were more restrictive than the user's requested maximum-token ranking. They no longer determine inclusion. Naskrecki and irreducible enumeration are now included in the selected five. The earlier findings are retained for provenance, not as the current selection policy.

The original run `runs/cost-opt-20261013` was continued through normal UI Pause/Continue at 13:51 Zurich with the new retry/accounting code. Its new process is PID 38925. Connection/provider failures now retry every **600 seconds indefinitely**, with responsive Pause/cancel. Completed results, the active dataset, and the original run's scoring formula were preserved. The fresh strict workflow has not been launched.

## Earlier audit snapshot and superseded pilot selection

The earlier strict pilot contained three problems: Steiner shortcuts and simultaneous fairness for search, and two-visit scheduling held out from that search. The following selection thresholds and exclusions describe that earlier pilot only; use the combined ranking above for the current selection.

At the trajectory-review snapshot, 13:49 Zurich, the current run had **17 judged successes: 16 PASS and one PASS_WITH_FIX**, with seven episodes still unfinished. Each of those 17 submitted solutions received a manual read and an assessment of its goal coverage, judge outcome and source/tool evidence. Earlier tool-call extraction covered all 24 trajectories then present; the later Trail c3 completion was reviewed separately. This is a mathematical audit, not formal verification or an exhaustive rederivation of every intermediate calculation.

The initial historical search covered the sibling `meta-harness-baseline` and `meta-harness-v3` records, including discarded items: **18 distinct historically solved problems, 26 historical successful records, and 17 successes in the canceled cost-opt run**. The later four-repository recheck found two additional old successes, for 28 independent historical successes across the same 18 IDs; see the combined ranking for current coverage. Inventories are broader than detailed proof review; the historical report states coverage per problem. Expensive stopped runs and judge-repaired submissions were not treated as clean evidence of solvability.

- [Current per-trajectory decisions](archive/costopt-audit-20261014/current_trajectory_review.json)
- [Tool calls, URLs and evidence paths](archive/costopt-audit-20261014/active_inventory.json)
- [Historical review and exclusions](archive/costopt-audit-20261014/historical_review.json)
- [Statement-goal review](archive/costopt-audit-20261014/statement_goal_review.json)
- [Trail original-versus-repaired review](archive/costopt-audit-20261014/current_trail_review.json)
- [Dataset manifest, hashes and calibration](datasets/costopt-hard-20261014/MANIFEST.json)

## Earlier pilot inclusion rules — superseded

A statement must specify its mathematical objects, quantifiers, scope and success criterion. A yes/no question is acceptable when it requires a proof or a verified counterexample. “Find the relationship between A and B,” exploratory discussion, or an unspecified improvement is insufficient. A nominally exact target can still fail if the accepted answer format permits an ineffective reformulation instead of identifying the intended result.

The empirical screen requires at least two independent judged seed PASS results on identical statement bytes, a minimum observed cost of 500,000 weighted tokens, median cost of at least 1,000,000, and no observed qualifying solve shorter than one active hour. These are screening thresholds, not guarantees about future solves. We also require substantive full-goal solutions and no observed lookup of the complete target answer. Lack of observed retrieval cannot establish absence of training-data contamination.

Weighted tokens are input-price-equivalent cost, not output tokens or a direct measure of thinking. Historical baseline values exclude compaction; current/canceled cost-opt values below include it. The manifest labels this difference. Historical mixtures are used only for screening; the new workflow must calibrate its own baseline before making cost comparisons.

| Retained problem | Exact goal | Qualifying seed passes | Minimum / median weighted cost | Minimum / median active time |
|---|---|---:|---:|---:|
| 02 Steiner shortcuts | Prove the fully quantified impossibility of near-linear augmentation and subpolynomial diameter, allowing unrestricted Steiner chains | 6 | 1.088M / 1.605M | 75.8 / 99.7 min |
| 17 Subjective and market fairness | Resolve universal existence of a partition satisfying both exact fairness inequalities | 2 | 1.501M / 2.292M | 101.7 / 148.7 min |
| 20 Two-visit scheduling | Resolve existence for every integer deadline input at reciprocal density at most one | 2 | 2.505M / 4.240M | 176.7 / 271.6 min |

The retained files are copied byte-for-byte; no historical difficulty evidence is attached to a silently rewritten task. The fairness solution's finite gadget verifier was rerun and produced `[2912, 778, 222, 0]`; its eleven-copy argument gives a 231-good counterexample. See [the verifier](archive/costopt-audit-20261014/verify_fairness_gadget.py). The Steiner submissions supply substantial constructions handling arbitrary Steiner chains. The two-visit submission supplies a full finite scheduling construction.

The public Steiner paper's restricted result, the market-values fairness paper and the weaker two-visit density bound do not by themselves resolve these exact tasks. These comparisons use the primary sources: [Steiner shortcuts](https://arxiv.org/abs/2510.24954), [market values](https://www.cs.toronto.edu/~nisarg/papers/market-values.pdf), and [two-visit scheduling](https://arxiv.org/abs/2604.16030). They support a narrower finding of no observed complete-answer retrieval, not a certification of novelty.

## Earlier pilot exclusions and reserves — superseded

“Excluded” means absent from this strict pilot, not necessarily mathematically trivial or fraudulent.

| Problem | Decision and reason |
|---|---|
| 14 Randomized removable knapsack | Exclude. Both current passes identify the optimum through an infinite finite-game/LP/determinant limit and use compactness for a strategy. No effective convergence modulus or concrete matching optimal ratio is supplied. The weak wording admits an answer-form loophole; the mathematics is not dismissed as cheating. Fastest current solve: 30 min; canceled run: 25 min. |
| 15 Stochastic Büchi resolvability | Exclude for insufficient difficulty: all three current solves take 8.4–13.8 min and 0.180–0.339M weighted tokens. The masking reductions are substantive; resolver existence is distinct from the published resolver-checking theorem. No complete-answer leakage established. |
| 16 Density deletion / feedback edges | Exclude for insufficient difficulty: 25.9–42.9 min, median about 0.406M. The submitted parameterized reductions address the target; this is not an incompleteness accusation. |
| 18 Mixed reachability orientation | Exclude for inconsistent difficulty: 21.7–74.2 min, median about 0.450M. Numerical reductions and parameter-preserving unweighting were inspected. |
| 19 Trail Trap PSPACE | Reserve. Current c1 imports rooted hardness and supplies a substantial free-start wrapper; this is close-source assistance rather than a demonstrated full-answer lookup. Canceled c2 and current c3 are PASS_WITH_FIX. Current c3 omitted a real starting-position assumption in a lemma, locally repaired by its judge; count it as assisted success. |
| 18 Twin-cover majority illusion | Reserve. Substantive single seed solve, but about 0.555M / 38.8 min and no repeated hard seed evidence. |
| 18 Irreducible-set enumeration | Reserve. Cheap seed solve about 0.430M / 33.9 min; expensive results use different harnesses and do not establish uniformly difficult seed behavior. “Fixed dimension” also needs explicit quantification before inclusion. |
| 13 Low-density graph WSPD | Reserve. Substantive single seed proof, but about 0.414M / 50.5 min. |
| 20 Compressed polyregular characterization | Reserve. Substantive single seed proof, but about 0.410M / 28.4 min. |
| 08 Crossing families | Exclude. Historical trajectory retrieves a directly applicable published answer. |
| 03 Directed min-cut | Exclude. Historical trajectory retrieves the exact online resolution. |
| 20 Erdős 272 | Exclude. Exhaustive arithmetic encoding exploits the accepted “formula” answer format. |
| 08 Flow shortcut | Exclude. Superseded/rewritten statement and cheap solve do not supply comparable hard-task evidence. |
| 20 Sparse IPS formula lower bound | Exclude. Historical successful solve is too cheap/short for this benchmark. |
| 07 Naskrecki | Reserve for a larger budget. Sole seed success costs about 11.58M, exceeding the 9.7M cap; no repeated in-budget solvability evidence. |

The per-trajectory JSON gives an individual disposition for every completed current trajectory, including the different proof routes. The historical and statement reports give source quotes, hashes and exact reasons for all 18 historical candidates.

## Fresh workflow

[workflow.costopt-hard.yaml](workflows/workflow.costopt-hard.yaml) uses the new dataset and a separate records directory. It disables solver web search, supplies no reference answers to the proposer, disallows per-problem answer specialization, gives no draft credit, and rejects judge repairs as solver successes. A statement's fixed goal still has to be met in full. Historical web-enabled success does not guarantee success under these conditions; round one must recalibrate.

The held-out problem is held out from this new search only. It has already been inspected and selected using historical evidence, and one test problem cannot support strong generalization claims. Dataset contents, archives and tests remain local/git-ignored under the repository's existing policy; the workflow, prompts and this report are tracked source files.

To launch a fresh pilot when wanted, use the same native Codex PATH as `run-cost-opt.command`, then run:

```sh
.venv/bin/python -u -B runner/run.py search --config workflows/workflow.costopt-hard.yaml
```

## Five additional user candidates

All five supplied statements have clear fixed goals. Their mathematical text was preserved, with only Markdown escaping/line breaks normalized, in [the candidate pool](datasets/costopt-candidates-20261014/MANIFEST.json). None is promoted to the measured, solvable core yet: no qualifying compliant solution or cost trajectory was found. An unsolved research challenge can be precise and difficult while still being unsuitable for comparing cost on reliably solvable tasks.

| Candidate | Decision and qualification requirement |
|---|---|
| 1. Marked cut projection | Keep as a qualification candidate. The exact strict bound, arbitrary marked set, full crossing cost and uniform constants are explicit. Located projection theorems concern weaker settings; no exact solution or matching local success was found. Verify the full statement before measuring/promoting. |
| 2. Modular composition | Research reserve. The inspected September 2026 paper obtains the target exponent under genericity and explicitly leaves the required Las Vegas generalization for future work. Its generic algorithm is not an acceptable answer to the all-input task. |
| 3. Global rigidity augmentation | Research reserve. The inspected exact algorithms require rigid input; weighted hardness does not settle unrestricted unit-cost additions on arbitrary inputs. Require an actual solution of the precise general problem before promotion. |
| 4. Union of feasible minimum cuts | Keep as a qualification candidate. The union on one fixed graph, all weightings and matching all-parameter asymptotics are explicit. Existing nearby union bounds do not supply the requested tight result in the checked sources. Per-weight counts, the supplied bounds or the settled special case are insufficient. |
| 5. Rational curves in characteristic zero | Closed-book qualification candidate. The geometry and every-point target are precise, including projectivity of the curve. A proof satisfying the special method restrictions has not been verified. No references, archives or existing proofs were retrieved for this assessment. A deformation argument must handle unrestricted genus, not assume positivity of a deformation dimension from negative canonical degree alone. |

The source distinction for candidate 2 is explicit in [Theorem 1.3 and the following discussion](https://arxiv.org/html/2601.17422v2). For candidate 3, see [the general-case question and rigid-input result](https://real.mtak.hu/151592/1/Globally_Rigid_Augmentation.pdf) and [the later rigid-input augmentation results](https://arxiv.org/html/2401.09568v1). These searches are evidence about the inspected sources, not proofs that no later resolution exists. Full assessments: [1 and 4](archive/costopt-audit-20261014/new_candidates_1_4_review.json), [2 and 3](archive/costopt-audit-20261014/new_candidates_2_3_review.json), [5, closed-book](archive/costopt-audit-20261014/new_candidate_5_review.json).

[workflow.costopt-qualification.yaml](workflows/workflow.costopt-qualification.yaml) is prepared for one seed-only round with three repetitions of each candidate, strict grading and web disabled. It has not been launched. Qualification results must be manually reviewed before any promotion; measured failures or token-cap exits do not establish solvability. Any future actual statement revision needs a new hash and fresh calibration. These candidates are intended for future testing, not claimed as an untouched independent test set after selection.

## Token measurement and retries

The read-only accounting snapshot ran at **13:37:18–13:37:22 Zurich**. At that time 17 solvers had finished, but only 16 had judge results. Every completed solver reconciled across saved usage, runtime counters, request-level profiles and available result totals. No duplicate/conflicting response identities were observed in those records.

Across all 24 stored episode profiles, runtime counted usage was **32,307,140.2** weighted tokens. Compaction added **1,866,846.2**, producing **34,173,986.4** observed weighted tokens. The original `weighted_real` figure was **34,125,178.2** after subtracting an estimated interruption/cache-rewarming adjustment. Seven stored profiles were stale relative to their currently running retries, and 16 failed/interrupted call folders originally lacked partial-usage markers.

The distinctions matter:

- `tokens.weighted` / `weighted_counted` follows the live Codex meter and excludes compaction.
- `weighted_all` includes every observed request cost, including compaction and retries.
- `weighted_real` subtracts an estimated interruption overhead; it is not measured provider billing.
- A server request can consume tokens without returning a usage event. Client-side reconciliation cannot recover that unknown amount exactly.

The changes preserve failed-attempt records, recover request usage persisted before a disconnect, deduplicate response identities, and carry the correct thread baseline across empty retries, stale replays, counter resets and lost notifications. Reconstructed baselines use ordered rollout counters and subsequent unique requests. The profiler now separately exposes source coverage, reported-usage reconciliation, partial/failed calls and possible missing usage. Sub-agent totals count toward totals, while absent request-level sub-agent coverage remains explicit.

The fresh strict workflow requires:

```text
profile.ok and profile.complete and profile.reported_usage_reconciled
and not profile.usage_may_be_missing
```

Only then can a successful solve claim its `weighted_all` cost. Otherwise it receives the cap penalty, so a disconnection cannot masquerade as a cost improvement. Reliable-cost summaries use the same predicate. The original run's score definition was left unchanged to preserve its experiment; its remaining output should be interpreted with the new confidence fields.

Retries are configured as `waits_seconds: [600]`, `give_up_after_seconds: null`. Waiting does not consume active solve time. Actual solver time/token limits still apply; terminal configuration errors and manual Pause remain meaningful. No deliberate live outage was induced.

## Validation and activation

**88 targeted offline tests passed**, covering repeated outages, responsive cancellation, empty resumes, duplicate identities, missing usage notifications, counter resets, profile confidence, existing workflow behavior and the strict pilot's repair/cost gates. Both workflow checks passed with no warnings. Compilation and `git diff --check` passed. Broader sandbox-dependent tests could not run cleanly in this environment; a separate attempt encountered sandbox startup exit 71 and an earlier combined run exited 130. These are not claimed as full-suite passes.

See [measurement evidence](archive/costopt-audit-20261014/token_measurement_audit.json), [validation log](archive/costopt-audit-20261014/validation.log), and [activation record](archive/costopt-audit-20261014/activation.json). The user's pre-existing base-URL inheritance edits in `runner/runtime.py` were preserved.
