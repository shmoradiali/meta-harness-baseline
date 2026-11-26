# Round 5 rationale

## 1. Starting point

Started from the accepted round-4 sources in `rounds/04/harness/`, including
the accepted guaranteed solver. Here `rounds/` is relative to
`/home/jyonggang/meta-harness-code/runs/search-negsssp/`.

Official round 4 passed all 60 runs. `rounds/index.md` gives geometric-mean
CPU time **0.2404 seconds**, **2.6254x** round 1 and **1.151x** round 3.
The remaining bottlenecks are quite different: admissible sweeps occupy
75--78% of planted-instance profiles, while parsing/CSR construction costs
0.048--0.088 seconds across the families and 84--86% of the acyclic profiles.
The full extraction and exact record paths are in
`research/round05/profiles.md` and `profiles.json`.

This round began as a **dynamic shortest-path-tree experiment**: use implicit
subtree distance changes instead of repeatedly rediscovering admissible
paths. It also explored native Dijkstra/negative batching, different sweep
initializations, arc orderings and input construction. The substantial new
algorithm prefixes proved slower. The submitted improvement keeps the
measured input/sweep-kernel changes, with the same portfolio and guaranteed
backstop as round 4. No rejected experiment is charged to production runs.

## 2. Changes

All submitted changes are in `main.cpp`; the only other source difference is
an explanatory domain comment in `graph_types.h`. Build flags and all
algorithm headers are unchanged from accepted round 4.

| Change and location | Source, evidence, expected effect |
|---|---|
| Sentinel-mapped input, `Input::Input`, `space`, `integer`, destructor | Own analysis of round-4 profiles. Reserve the rounded file span plus an anonymous zero page, then overlay only the reserved file span. The digit and horizontal-space loops stop on the readable zero sentinel, eliminating repeated EOF comparisons. Exact outer/line EOF checks and domain validation remain. Expected to lower the broad parse/build floor without changing graph layout or arc order. Two independent paired experiments measured 1.071x and 1.074x full-program speedups; `research/round05/scan/README.md`, `parser-comparison.json`, `parser2-comparison.json`. |
| Checked native walk additions, `bounded_topological::walk_sum` and its three call sites | Own analysis. Use GCC checked signed64 addition instead of signed128 in root-violation scans, frozen DFS comparisons and relaxations. On overflow or a sentinel endpoint, abandon only this bounded method. Keep signed128 for cycle sums and the final universal certificate. Expected to reduce the hot per-arc cost, not change scheduling or accept weaker answers. `research/round05/gr/comparison-narrow.json`; final source-mapped audit `tests/round5/guarantee.md`. |
| Native work counter in `bounded_topological` | Own analysis using the current n,m<=INT32_MAX domain. The unchanged cap is at most `64*(m+n+1) < 2^38`; a checked-after-increment uint64 counter suffices. Expected to remove multiword counter arithmetic from every traversal step. Native sums plus this counter measured about 1.050x round 4 in `research/round05/gr/comparison-work64.json`. Other algorithms' wide budgets remain unchanged. |

The final portfolio is still: nonnegative/DAG special cases; checked adaptive
DAG potential and radix Dijkstra; 64N admissible sweeps; regenerated BFS-path
seeds and 8N Pape; 32N SLF; at most four SCC-correction phases; the accepted
general scaling/restricted fallback. All constants are global.

### Other directions actually implemented and rejected

* **Dynamic tree pivots:** rooted link-cut trees hold a real source spanning
  tree. Cut/link exchanges implicitly decrease entire subtrees; ancestor
  exchanges produce explicit checked negative cycles. Both fixed sweeps and
  target worklists were implemented with bounded work and final feasibility
  certificates. Fixed4 and queue8 full portfolios were respectively
  **1.624x and 1.476x slower** than round 4 on the mixed suite. The logarithmic
  tree machinery costs more than these compact scans; the prefix usually
  exhausted its budget. Preserve, do not submit:
  `research/round05/lct/README.md`, `tree_pivot.h`, `results/`. Direct tests
  returned 5,986 independently accepted answers and 14 clean bounded misses
  in 6,000 cases; one million random dynamic-tree operations also passed
  UBSan and a naive-forest oracle.
* **Native Dijkstra/negative batching:** preserve an attained first-DAG
  super-source potential, run native indexed-heap phases on its nonnegative
  reduced arcs, and batch negative relaxations under a fixed edge-work cap.
  Also try zero seeds and a larger cap. Source: own bounded adaptation of
  the retained `restricted.h::Solver::lazy` scheduling, not a replacement
  for its theorem. Zero8N was **1.391x slower**, seeded32N **1.677x slower**;
  the larger cap certified some inputs but still lost total time, and long
  rings exhausted it. Preserve `research/round05/hybrid/README.md` and
  `results/`: 144 checked full-solver comparison outputs and 1,199 verified
  certificates out of 1,200 direct attempts, one safe failure. Drop the
  prefix; do not count an optional failure as a solved input.
* **BFS/super-source/strict-only sweeps:** explored real simple BFS seeds,
  excluding infinite-to-infinite DFS arcs, all-source zero/DAG seeds and
  strict-only admissibility. These alter scheduling substantially. BFS and
  finite-only variants improved 50k rings but regressed the 30k potential
  graph from about .028 to .070 seconds; strict-only was much worse overall.
  Keep source-only initialization and equality-admissible traversal.
  `research/round05/gr/comparison-initial.json` (exploratory one-repeat data).
* **Weight-free first DFS:** sound specialization of the initial INF/source
  sweep, independently audited, but 1.2% slower in the three-repeat full
  comparison. Drop it; `comparison-narrow.json`, `gr/audit.md`.
* **Compact GR cursors:** uint32 cursors fit, but the complete combined
  candidate with them was .033523 seconds versus .033229 with the unchanged
  `size_t` cursors (0.9%, small/noisy). No measured benefit: drop the extra
  change. `research/round05/combined/comparison.json`.
* **CSR arc ordering:** negative-first, ascending/descending weight and
  destination order were 1.8--10.7% slower. The sort variants bounded each
  sorted row to constant length; none is submitted. Whole-file reads, local
  pointer/SWAR4 parsing, uninitialized arc allocation and `MAP_POPULATE`
  did not improve on the simple sentinel parser. All full outputs were
  checked. `research/round05/scan/README.md` and its comparison JSON files.

## 3. Earlier changes

The earlier hypotheses now have official round-4 evidence, rather than only
local predictions:

* **Maximum-counterexample DAG cutoffs and deferred Pape: keep.** Together
  round 4 improved the official geometric mean by 1.151x with no failures.
  Round3/round4 family speedups are 1.433x random-potential, 1.346x random-NC,
  1.199x grid, 1.193x planted-long and 1.182x planted-zero. Augmented GOR/RD
  are effectively neutral (0.992x/1.002x). Evidence: `rounds/index.md`, all
  corresponding `04/evaluation/problem_*-c*/result.json`, and the extraction
  `research/round05/profiles.json`. This supports retaining the batch rule
  and global order, not a family-dependent selector.
* **Compact stored graph and radix heaps: keep.** They remain the accepted
  round-3 foundation. The augmented families now spend their solve time in
  DAG certification and potential Dijkstra rather than a general fallback.
  No new heap claim is inferred from this round's parser changes.
* **Late BFS-seeded Pape, SLF and SCC rescue: keep bounded and late.** None
  appears in the successful sampled round-4 profiles. Thus the measured
  current improvements are not attributed to them. The new early dynamic
  tree and heap-batching experiments reinforce the cost of an unsuccessful
  prefix, while retaining late opportunities on new graphs.
* **General restricted/scaling backstop and checked512 arithmetic: keep
  unchanged.** It is not a source of current fast-path gains, but supplies
  the required guarantee when all bounded experiments fail.
* Earlier rejected CG fitting, subtree disassembly and post-Pape warm sweeps
  remain rejected. Their records and opposing effects are in
  `research/round04/` and `rounds/04/proposal/rationale.md`; they were not
  silently reinstated under a new name.

## 4. Overfitting check

No hidden evaluated input was read. Only permitted results/profiles and
independently generated graphs informed the experiments. No input name,
fingerprint, benchmark seed, known dimension, answer or family selector
appears in `src/`. All production changes apply globally and preserve arc
order. There are no new graph-dependent tuning constants.

Tests cover random source/vertex/arc permutations, parallel arcs, self-loops,
unreachable negative cycles, zero cycles, signed32 endpoints and >32-bit
distances. Parser cases vary both formatting and exact file/page boundaries,
including terminal signed integers and long leading-zero literals. This
checks actual format semantics, not only generator-default lines.

After selecting the submitted changes, generated a fresh independent suite
of DAG, feasible-potential, hidden-cycle and grid graphs at about 4k and100k
vertices (up to600,000 arcs). All32 alternating-order round4/round5 runs
passed the official checker. Feasible potential/grid results also matched
their independently known distance vectors. Every family improved; aggregate
speedup was 1.123x. The generator, seeds and reports are test artifacts only:
`tests/round5/validation.py`, `validation-manifest.json`,
`results/validation.json`. They are not consulted by the solver.

## 5. Tests

Build in `src/`:

```
PATH=/home/jyonggang/.local/share/mhc-toolchain/bin:$PATH sh build.sh
```

Unchanged C++20 `-O3 -DNDEBUG -g -Wall -Wextra -Wshadow` build; no warnings.
Final `main.cpp` SHA256:
`552ecdad5a86aa92a3b97f5631893abae4f41328dc3759299b1da612060d6d0d`.
Final solver SHA256:
`d6a07d12a5ce7be0b897c79a87d322213b4931b6679af6c8927591a5132c94cb`.
All final source hashes and timing summaries are recorded in
`tests/round5/results/final-summary.json`.

Final-build validation:

* **116/116 original fixtures** accepted, total solver CPU .421 seconds:
  `tests/results/round5-final-fixtures.json`.
* **133/133 structural fixtures** accepted, total solver CPU 1.137 seconds:
  `tests/round2/results/round5-final-structural.json`.
* **3,000/3,000 fresh differential graphs**, seed64000, six classes, passed
  exact arbitrary-integer Python Bellman--Ford and the official checker;
  harness elapsed64.95 seconds. `tests/results/round5-final-fuzz.json`.
* **213/213 actual-final-binary parser boundaries** accepted, binary hash
  checked before/after: `tests/round5/results/parser-final.json`.
  Earlier parser variants additionally passed852 boundary outputs, including
  exact4096/8192/12288-byte files and15/31/4096/8192 leading-zero digits:
  `research/round05/scan/parser-edges.json`.
* **236/236 direct real-GR numerical tests** passed independent exact
  oracles and the official checker under UBSan, zero optional failures or
  diagnostics: `tests/round5/numeric/report.json`. This driver bypasses all
  earlier special cases so they cannot mask the modified kernel. It includes
  signed32 extremes,0/-1 cycles, permutations and ladder distances of
  magnitude4,398,046,511,104. It was rebuilt against the final source hash.
* **32/32 fresh larger validation outputs** accepted as described above.

Reproduction commands and logs are in `tests/round5/README.md`. The previous
cursor32 candidate also passed3,000 separate fuzz cases (seed60000),249
fixtures and213 parser cases; those are explicitly retained as
`round5-cursor32-*`, not relabeled as final-build results. The general
fallback's algorithm files are byte-identical to round4, so its previous
forced-general validation/proofs are retained rather than claimed as new
measurements.

Controlled full-program CPU comparisons:

| Paired experiment | R4 geomean | Candidate geomean | R4/candidate |
|---|---:|---:|---:|
| Simple guarded parser, first comparison | .037103 | .034653 |1.071x|
| Simple guarded parser, independent comparison | .035675 | .033225 |1.074x|
| Checked64 sums + uint64 work counter | .037676 | .035885 |1.050x|
| Final combination, mixed16 cases x3 | .036904 | .033229 |**1.111x**|
| Final binary, fresh8 cases x2 | .040288 | .035875 |**1.123x**|

Each comparison pins each timed solver to one CPU, alternates method order,
measures child user+system CPU and checks every output. The combined
comparison has144 accepted outputs (including the rejected cursor32
alternative); its native-cursor64 binary has the final source semantics.
Records: `research/round05/scan/`, `research/round05/gr/`,
`research/round05/combined/comparison.json`, and
`tests/round5/results/validation.json`. These are **local results**, not an
official round-5 score. Separate comparisons' absolute times are not pooled.

## 6. Guarantee

The changed-code independent audit is `tests/round5/guarantee.md`. The
accepted unchanged backstop proof is in `rounds/04/proposal/rationale.md`,
Section6, `tests/round3/guarantee.md` and the corresponding accepted reviews.
The complete source-mapped argument is summarized here.

### Input, representation and ordinary arithmetic

`main.cpp::Input`, `Graph`, `Output`; `graph_types.h`: valid n,m are at most
INT32_MAX. External magnitudes are at most2^31; each decimal prefix remains
within this bound even with leading zeros. Unsigned64 accumulation, sign
conversion, validation and conversion to stored unsigned32 are exact. CSR
positions/indegrees/heap slots fit; UINT32_MAX is not a valid vertex or slot.
Guarded heap-child arithmetic is unchanged.

The input reservation covers a rounded file span and one zero anonymous
page. The fixed file mapping replaces only that reserved span. mmap supplies
zero bytes beyond EOF in a partial last file page; an exact-page EOF reaches
the retained zero anonymous page. Empty input also has a readable sentinel.
Zero is neither a digit nor horizontal whitespace, so unchecked inner loops
stop without crossing that page. Outer/line scans retain exact EOF bounds.
The sentinel is not parsed as a record. This preserves every valid input's
graph, including terminal integers without a newline. Scanning is linear in
the input encoding, with only O(1) extra pages; ordinary DIMACS word-size
input processing is additive O(m+n).

Sparse endpoint/source compression omits only isolated nonsource vertices.
It preserves all walks/cycles and restores original labels and all omitted
infinities in order. Compression/minimum-parallel-arc maps cost
O(m log(2n)); CSR/reachability/output are linear. Reachability is exact and
forward closed, so every reported cycle and every solved subgraph is source
reachable. Unreachable cycles do not affect an answer.

An original simple path has magnitude less than n*2^31<2^62. Thus exact
distances and BFS simple-path seeds fit signed64, separately from infinity.
The changed GR helper accepts a walk extension only when GCC checked signed
addition succeeds and the result lies in `[-INT64_MAX,INT64_MAX)`. Its value
then equals the old mathematical signed128 sum. On overflow/excluded
endpoints the method returns false before using that result. Earlier
rejection during DFS/root inspection is safe: no tentative answer is
accepted, and the caller rebuilds/discards those labels. Other optional
walk additions/cycle sums retain their existing signed128 guards. General
scaling arithmetic remains exact checked512; general budgets remain128.

### Exact fast paths and unchanged certificates

`main`, `dijkstra`, `potential_dijkstra`: nonnegative Dijkstra is exact.
Reachable-DAG relaxation in topological order tightens attained BFS source
paths to exact distances in O(m+n). A reachable negative self-loop is a
valid immediate witness. With a certified all-source potential, original
labels d and keys d-phi implement Dijkstra on nonnegative reduced lengths.
Accepted phi is attained, nonpositive and feasible, hence exact all-source
distances in `[-(n-1)2^31,0]`. Candidate radix keys are below
(2n-1)2^31<2^63; all conversions are exact and insertions monotone.
`radix_heap.h::LazyHeap64` discards stale entries before arc scans; each
insertion is redistributed at most64 times. Time O(64m+n), space O(m+n),
including parallel arcs. The general Weight heap remains indexed O(log n).

`dag_potential.h::certified_dag_potential`: at most four Kahn/DAG phases.
All-zero-super-source DAG relaxation yields attained nonpositive labels.
A full signed128 scan accepts only universal original-arc feasibility.
An unretained violated arc must have weight greater than the cutoff, so the
maximum violated weight strictly increases it and includes all current
violations. A cyclic prefix cannot later become acyclic. Later cyclic
prefixes are only failure, never false cycle claims. The initial strictly
negative cyclic residual yields a real simple all-negative cycle by
following residual predecessors and reversing their order. All vertices
are reachable. Total O(m+n) time; all DAG labels stay within the simple-path
bound, including incomplete failed candidates.

### Modified bounded sweeps and retained bounded repairs

`bounded_topological` still starts with source0 and infinity elsewhere.
Each finite write extends a finite attained source walk by a real arc using
the checked helper. Frozen admissibility and reverse-finish relaxation have
the same tests/scheduling whenever arithmetic is representable. No change
relies on the sweep algorithm always converging.

A distance result still requires source0, finite labels for every reachable
vertex, and every original reachable-arc inequality computed in signed128.
Telescoping inequalities give a lower-bound certificate; source-walk
attainment supplies the opposite bound. Hence accepted distances are exact,
and reachable negative cycles cannot pass. A back edge to an active DFS
ancestor closes a simple real directed parent path. The explicit signed128
sum must be negative, and reversed predecessor order gives forward cycle
order. This witness logic and arithmetic are unchanged.

Let N=m_R+n_R+1. The old64N cap is at most2^38-64. Counter increments are
checked immediately, including the one excess increment, so uint64 cannot
overflow. Every traversal/relaxation/extraction loop consumes the cap;
initialization and final certification add only O(m+n). The unchanged
`size_t` cursors stay between CSR endpoints, at most m. `strict_depth`
counts at most n-1 edges on a simple DFS path. Thus the modified method is
O(m+n) worst-case, with no unproved narrowing or unbounded retry.

`main` seed regeneration after failure visits original source-BFS order.
Each first label extends an earlier attained simple source path; original
BFS parents precede children, so every reachable vertex gets a finite seed.
`tree_repair.h::bounded_tree_repair`, `bounded_queue` retain attained source
walks, explicit cycle verification and their8N/32N work caps. Exhaustion or
range failure is optional failure only. These phases and seed regeneration
are O(m+n). No tentative labels from a failed method supply an answer.

`scc_correction.h::certified_scc_correction`: at most four linear phases on
nonpositive reduced arcs. An internal strict-negative arc and a simple
nonpositive return path give a simple negative cycle, explicitly checked in
original lengths. Otherwise internal retained arcs are tight; condensation
DAG corrections lift to attained super-source walks. All original
inequalities and signed64 export are checked before acceptance. Four
signed128 phases suffice for intermediate arithmetic. Time O(m+n).

### Unchanged general Las Vegas fallback

`main` removes unreachable vertices and retains minimum parallel arcs for
the guaranteed graph, preserving distances and negative cycles. No other
unbounded classical solver is used after the caps.

`restricted.h::Solver::{solve,lazy,decompose,run}`, `restricted_potential`
are the accepted restricted implementation. All-source labels are attained
walks and final inequalities are checked, on arbitrary input. Early
simple-path lower-bound rejection/budget exhaustion are failures, not cycle
claims. SCC factoring and certified diameter bounds preserve the restricted
promise (minimum edge -1, cycle mean at least1). With
L=ceil(log2(max(n,2))), lambda=L+1, full attempts have cap
2^20*(m+n+1)*lambda^3. Exact block-geometric radii and fresh independent OS
random words are charged to the budget. Expected cut hits per path are at
most80L; good recursion shrinks size*kappa by at least3/4, except a single
initial SCC split, with at most6lambda levels and disjoint per-level size
at most2N. Unconditional good-prefix expected work is below
72000Nlambda^3<2^18Nlambda^3. Markov plus classification/radius-tail bounds
give full success probability greater than1/2 on restricted graphs. All
arbitrary attempts, including the quick speculation, are capped.

`guaranteed.h::no_negative_oracle` scales by4n and repeatedly solves
`ceil(residual/unit)+1` restricted instances. Certified potential updates
reduce negative residual magnitude to at most3. A negative original simple
cycle would then have total at most-4n but at least-3n, impossible. Clamp
remaining negatives, run exact indexed-heap Dijkstra, recover by signed floor
division and check feasibility. On no-negative-cycle graphs, amplified
bounded calls succeed with probability at least31/32. Random failure cannot
produce a false feasible potential.

`feasible_potential_or_cycle` uses n^2+1 scaling and amplified threshold
search when that oracle fails. Feasible upper endpoints are always
certified. With constant probability all search decisions are correct.
A true negative cycle has threshold T>n; at the true threshold a zero
reduced cycle is retained by the [0,n] arc filter. Every retained cycle C
satisfies `(n^2+1)w(C) <= (n-T)|C| < 0`. `extract_cycle` returns only a simple
forward cycle with explicitly negative original sum. An unsuccessful trial
restarts; no random choice can validate a wrong answer.

The retained conservative intermediate bound is below2^320, within checked
512-bit scalars; work products fit unsigned128. The expected general bound is
`O((m+n) log^3(2n) H^2 log^2(H+2))`, H=log(2n)+log(2W). Original negative
weights are signed32, so effective2<=W<=2^31 and this is within the required
`O((m+n) polylog(n) log W)`. Final exact reweighted SSSP is in `main`'s
indexed-Weight-heap loop, followed by exact inverse reweighting.

All submitted changes preserve that backstop and add no unbounded work.
The program is one process/thread and uses only the permitted input/output
and local runtime facilities. Randomness affects running time, never whether
an accepted answer is correct.
