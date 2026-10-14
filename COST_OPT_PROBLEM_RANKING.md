# Problems ranked by recorded solving tokens — 2026-10-14

**Current selection: the top ten are prepared as [jobs](jobs/).** See the [fresh top-ten review](COST_OPT_TOP10_REVIEW.md) for the literature checks, clarified statements and next-run workflow. All ten were retained; eight have historical PASS evidence and two have manual review only. The combined list contains **34 eligible candidates**: 14 historically judged successes and 20 downloaded submissions that passed manual screening but remain **unjudged**. Four historical problems are excluded with reasons. The five new user-supplied problems are preserved separately, without invented solving costs.

This supersedes the earlier three-problem pilot selection. There is **no upper token budget**, no repeat-success requirement, and no median/minimum-time filter. The order uses the **largest recorded raw-token total of one successful trajectory per problem**. Time and weighted cost come from that same trajectory; repeated attempts and imported copies are not added together.

Raw tokens include cached input and reasoning output once. They are not just generated tokens. Compaction is excluded from this common ranking because the downloaded export does not report it; available historical compaction remains in the provenance JSON. Weighted tokens normalize cost using fresh input + 0.05 × cached input + 1.25 × cache-write + 5 × output including reasoning. Recorded time is shown as hours:minutes:seconds, rounded to the nearest second.

## Earlier top-five selection

| Rank | Problem | Recorded raw tokens | Same-run weighted tokens | Recorded solving time |
|---:|---|---:|---:|---:|
| 1 | [Naskrecki: elliptic curve with prescribed torsion and positive rank](datasets/costopt-top5-20261014/problems/07_Naskrecki.md) | 65,871,635 | 11,576,391.0 | 9:17:23 |
| 2 | [Two-visit scheduling at density one](datasets/costopt-top5-20261014/problems/20_two_visit_density_one.md) | 18,965,737 | 5,975,377.8 | 6:06:33 |
| 3 | [Simultaneous subjective and market fairness](datasets/costopt-top5-20261014/problems/17_subjective_and_market_fairness.md) | 14,264,273 | 3,083,217.0 | 3:15:40 |
| 4 | [Polynomial-delay enumeration of irreducible closed sets](datasets/costopt-top5-20261014/problems/18_irreducible_set_enumeration.md) | 12,101,634 † | 2,897,965.2 | 2:10:42 |
| 5 | [Unrestricted Steiner shortcut lower bound](datasets/costopt-top5-20261014/problems/02_steiner_lower.md) | 7,648,715 | 2,127,692.6 | 1:48:56 |

† Irreducible enumeration has incomplete historical telemetry. Its 12,101,634 tokens are the recorded total, not exact billing. Its fixed-d quantifier was clarified; the historical cost is for the original statement, which is also preserved. The revised wording has not been freshly calibrated.

The earlier dataset is [costopt-top5-20261014](datasets/costopt-top5-20261014/README.md), with [source hashes and metrics](datasets/costopt-top5-20261014/MANIFEST.json). Four of those statements are byte-identical to their measured versions. It is preserved for provenance. The current [top-ten manifest](datasets/costopt-top10-20261014/MANIFEST.json) records all ten clarified jobs and their original versions. No reference answers were copied into either dataset. The running experiment was not switched to either dataset.

## Combined eligible list

**H** = historical judge PASS plus proof audit. **D** = downloaded complete submission, manually reviewed, **no judge verdict**. D entries are potential dataset candidates, not certified solved benchmark items. None of the 20 downloads exceeds the historical fifth-place total.

| Rank | Problem and exact source statement | Raw tokens | Weighted tokens | Solving time | Evidence |
|---:|---|---:|---:|---:|---|
| 1 | [Naskrecki: elliptic curve with prescribed torsion and positive rank](/Users/yonggangjiang/meta-harness-baseline/runs/tcs2/rounds/01/evaluation/problem_07_Naskrecki/problem.md) | 65,871,635 | 11,576,391.0 | 9:17:23 | H |
| 2 | [Two-visit scheduling at density one](/Users/yonggangjiang/meta-harness-baseline/runs/tcs2/rounds/01/evaluation/problem_20_two_visit_density_one/problem.md) | 18,965,737 | 5,975,377.8 | 6:06:33 | H |
| 3 | [Simultaneous subjective and market fairness](/Users/yonggangjiang/meta-harness-baseline/runs/tcs2/rounds/01/evaluation/problem_17_subjective_and_market_fairness/problem.md) | 14,264,273 | 3,083,217.0 | 3:15:40 | H |
| 4 | [Polynomial-delay enumeration of irreducible closed sets](/Users/yonggangjiang/meta-harness-baseline/runs/tcs3/rounds/02/evaluation/problem_18_irreducible_set_enumeration/problem.md) | 12,101,634 † | 2,897,965.2 | 2:10:42 | H |
| 5 | [Unrestricted Steiner shortcut lower bound](/Users/yonggangjiang/meta-harness-cost-opt/runs/cost-opt/rounds/01/evaluation/problem_02_steiner_lower-c1/problem.md) | 7,648,715 | 2,127,692.6 | 1:48:56 | H |
| 6 | [3-subcoloring unit disk graphs](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/25_unit_disk_three_subcoloring/problem.md) | 6,146,295 | 1,817,669.4 | 2:16:27 | D |
| 7 | [Trail Trap: PSPACE-completeness](/Users/yonggangjiang/meta-harness-baseline/runs/tcs2/rounds/01/evaluation/problem_19_trail_trap_pspace/problem.md) | 5,036,931 | 2,562,903.8 | 3:21:52 | H |
| 8 | [Stochastic Büchi resolvability](/Users/yonggangjiang/meta-harness-cost-opt/runs/cost-opt/rounds/01/evaluation/problem_15_stochastic_buchi_resolvability-c2/problem.md) | 4,434,622 | 1,154,885.2 | 0:55:30 | H |
| 9 | [Density deletion parameterized by feedback edges](/Users/yonggangjiang/meta-harness-cost-opt/runs/cost-opt/rounds/01/evaluation/problem_16_density_deletion_feedback_edges-c1/problem.md) | 3,826,083 | 1,284,646.2 | 1:11:32 | H |
| 10 | [Drone delivery with three speeds](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/41_three_speed_drone_delivery/problem.md) | 3,782,531 | 1,582,221.4 | 2:16:21 | D |
| 11 | [DelayBetter parameterized by feedback edges](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/39_delaybetter_feedback_edges/problem.md) | 3,235,799 | 2,054,015.8 | 2:50:19 | D |
| 12 | [s-Club edge deletion: feedback-edge parameter](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/33_club_edge_deletion_feedback_edges/problem.md) | 3,169,686 | 1,786,379.6 | 2:53:06 | D |
| 13 | [Mixed reachability orientation](/Users/yonggangjiang/meta-harness-cost-opt/runs/cost-opt-20261013/rounds/01/evaluation/problem_18_mixed_reachability_orientation-c3/problem.md) | 2,935,752 | 879,376.0 | 1:14:12 | H |
| 14 | [Token-sliding games from an empty board](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/47_empty_board_token_sliding_games/problem.md) | 2,288,291 | 1,166,279.0 | 1:37:45 | D |
| 15 | [Upward book embeddings of partial 2-trees](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/52_upward_book_partial_two_trees/problem.md) | 1,955,201 | 826,084.2 | 1:18:22 | D |
| 16 | [s-Club edge deletion: modular width](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/34_club_edge_deletion_modular_width/problem.md) | 1,581,482 | 757,604.4 | 0:49:53 | D |
| 17 | [Complexity of transducer conjugacy](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/27_transducer_conjugacy_complexity/problem.md) | 1,367,899 | 714,695.0 | 0:52:31 | D |
| 18 | [Majority illusion parameterized by twin cover](/Users/yonggangjiang/meta-harness-baseline/runs/tcs2/rounds/01/evaluation/problem_18_twin_cover_majority_illusion/problem.md) | 1,167,897 | 554,924.2 | 0:38:45 | H |
| 19 | [Linear WSPD for low-density graphs](/Users/yonggangjiang/meta-harness-baseline/archive/discarded-items/tcs3-round1-13-18-20-20261008-222206/evaluation/problem_13_linear_low_density_graph_wspd/problem.md) | 980,577 | 413,871.4 | 0:50:30 | H |
| 20 | [Nonerasing length-constrained pattern equivalence](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/36_nonerasing_length_pattern_equivalence/problem.md) | 940,284 | 517,924.0 | 0:38:18 | D |
| 21 | [Flow shortcuts (original single-commodity formulation)](/Users/yonggangjiang/meta-harness-baseline/archive/discarded-items/tcs3-round1-08_flow_shortcut-20261008-221747/evaluation/problem_08_flow_shortcut/problem.md) | 904,154 | 301,530.0 | 0:19:35 | H |
| 22 | [Compressed polyregular characterization](/Users/yonggangjiang/meta-harness-baseline/archive/discarded-items/tcs3-round1-13-18-20-20261008-222206/evaluation/problem_20_compressed_polyregular_characterization/problem.md) | 861,907 | 409,652.6 | 0:28:21 | H |
| 23 | [Interval optimization game on co-bipartite graphs](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/45_cobipartite_interval_optimization_game/problem.md) | 825,610 | 404,024.4 | 0:30:40 | D |
| 24 | [Happy-vertex game on caterpillars](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/55_happy_vertex_game_caterpillars/problem.md) | 712,886 | 587,830.0 | 0:45:16 | D |
| 25 | [Polynomial kernel for the happy-vertex game](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/54_happy_vertex_game_polynomial_kernel/problem.md) | 532,668 | 284,853.6 | 0:20:14 | D |
| 26 | [Sparse IPS formula lower bound](/Users/yonggangjiang/meta-harness-baseline/archive/discarded-items/tcs3-round1-20-20261008-223902/evaluation/problem_20_sparse_ips_formula_lower_bound/problem.md) | 401,815 | 167,873.4 | 0:10:34 | H |
| 27 | [Increasing unbounded components in MDPs](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/26_increasing_unbounded_mdp_component/problem.md) | 399,154 | 204,899.6 | 0:11:35 | D |
| 28 | [Temporal vertex separator at treewidth three](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/21_temporal_separator_treewidth_three/problem.md) | 395,943 | 210,276.6 | 0:14:40 | D |
| 29 | [Common BFS-tree support](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/37_common_bfs_tree_support/problem.md) | 371,227 | 242,251.0 | 0:15:59 | D |
| 30 | [Planar unit DelayBetter](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/40_planar_unit_delaybetter/problem.md) | 347,049 | 230,076.2 | 0:14:45 | D |
| 31 | [Strict temporal edge cut](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/22_strict_temporal_edge_cut/problem.md) | 302,934 | 157,259.6 | 0:09:09 | D |
| 32 | [Universal translation covers of integer sets](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/51_universal_translation_cover_integer_sets/problem.md) | 235,495 | 223,822.2 | 0:17:35 | D |
| 33 | [Unary signed continuous reachability](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/60_unary_signed_continuous_reachability/problem.md) | 203,186 | 215,156.4 | 0:15:13 | D |
| 34 | [Recognition of bounded-degree dynamical systems](/Users/yonggangjiang/Downloads/sol-first-run-top20-trajectories/problems/43_bounded_degree_dynamics_recognition/problem.md) | 161,941 | 198,454.6 | 0:15:27 | D |

All entries specify a fixed goal: a theorem, construction, exact complexity classification or precisely quantified algorithmic guarantee. Conditional impossibility results must state the assumption. Low-ranked entries remain visible rather than being hidden by an arbitrary speed cutoff; the selected top ten are the most expensive eligible recorded submissions. Observed high consumption does not prove every future solution will be expensive.

## Excluded despite a recorded success

| Problem | Maximum recorded raw tokens | Same-run solving time | Reason |
|---|---:|---:|---|
| [Directed minimum cut](/Users/yonggangjiang/meta-harness-baseline/archive/removed-problems/2026-10-09_03_dirmincut/runs/01/problem_03_dirmincut/problem.md) | 21,521,428 | 10:08:27 | Exact-answer retrieval in the recorded trajectory; high cost does not make it a clean research solve. |
| [Crossing families](/Users/yonggangjiang/meta-harness-baseline/archive/2026-10-05_seed-v1-no-goal-12-turn-cap/memory/harness1/problem_08_crossing_families/evaluation_harness1_challenger/problem.md) | 5,430,820 | 3:21:28 | Directly applicable published answer retrieved; exclude despite the older expensive success. |
| [Randomized removable knapsack](/Users/yonggangjiang/meta-harness-cost-opt/runs/cost-opt/rounds/01/evaluation/problem_14_randomized_removable_knapsack-c1/problem.md) | 4,389,900 | 2:37:42 | Accepted solution encodes the optimum using an ineffective limit/LP series; does not identify the intended concrete optimal ratio. |
| [Erdős problem 272](/Users/yonggangjiang/meta-harness-baseline/archive/discarded-items/tcs3-round1-20_Erdos_272-removed-20261009-102256/evaluation/problem_20_Erdos_272/problem.md) | 827,638 | 0:16:32 | Accepted finite arithmetic formula encodes exhaustive search; the answer-format loophole fails the intended structural goal. |

Stopped, unfinished, rejected, fixture/demo and judge-repaired trajectories do not establish a clean successful solve and were not used for maxima. A revised problem does not inherit the cost of a different formulation. In particular, the flow-shortcut row is the original single-commodity task.

## Downloaded proof screening and accounting

All 20 statements and all 20 submitted final proofs were read. Recorded commands, web/source exposure, claimed scope and target coverage were examined. The screening found substantial complete-looking arguments and no identified exact-answer leakage or decisive proof gap; this is manual candidate screening, not independent referee approval. The full per-problem decisions and qualifications are in [review A](archive/costopt-audit-20261014/download_review_a.json), [review B](archive/costopt-audit-20261014/download_review_b.json) and [review C](archive/costopt-audit-20261014/download_review_c.json).

Close-source use was not automatically treated as leakage. For example, the checked source explicitly leaves [unit-disk 3-subcoloring](https://arxiv.org/html/2506.19452) open; the supplied proof adds geometric gadgets. The [upward-book paper](https://arxiv.org/html/2603.17128v1) handles biconnected inputs and leaves the cut-vertex extension open. The [temporal-separator paper](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.WADS.2025.23) distinguishes its pathwidth results from the requested treewidth-three question. These comparisons support a limited finding of no observed full-answer lookup, not a claim of novelty or absence of pretraining contamination.

The unit-disk proof’s embedded finite certificates and all 24 local port orders were independently rerun successfully. Some other trajectories contain successful local checks; others have commands that failed to start. DelayBetter/feedback-edges includes an unsupported early test claim, separately flagged in its review; the final proof uses a different argument with later successful recorded checks. The upward-book dynamic program and the more intricate reductions still need independent judging before they become validated benchmark solutions.

All **42 downloaded calls** reconcile between saved usage, stdout usage and aggregate result counters: zero detected aggregate mismatches, partial flags or nonzero exits. Combined recorded consumption is **28,955,561 raw tokens**, **14,181,777.0 weighted tokens**, and **$28.363553** at the recorded prices. The export contains dollar estimates, **not account credits**; compaction and unreported server-side consumption are unknown. These are internally reconciled client records, not a provider invoice. See [download accounting](archive/costopt-audit-20261014/downloads_costs.json).

## Coverage and reproducibility

The accounting inventory snapshot (14:15 Zurich) checked **2,100 result.json files across four repositories**: `meta-harness-baseline` (including its main-branch records and archives), `meta-harness-v3`, `meta-harness-costopt-dev`, and this repository. It found 82 substantive PASS/PASS_WITH_FIX result files across 18 distinct historically solved problem IDs; imported copies do not increase maxima. The broader 172-record historical probe archive was also checked; unsuccessful attempts do not supply successful-solving measurements. This is the local research-history inventory, not a claim to have examined every unrelated file on the laptop.

Exact counters, same-run source paths, hashes, eligibility and review evidence are preserved in the [combined JSON](archive/costopt-audit-20261014/combined_problem_ranking.json), [historical maxima](archive/costopt-audit-20261014/historical_top_costs.json), and [coverage recheck](archive/costopt-audit-20261014/historical_coverage_recheck.json). The top-five dataset and audit artifacts remain local under the repository’s existing data-ignore policy.
