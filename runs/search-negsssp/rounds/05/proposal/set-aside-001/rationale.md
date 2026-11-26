# Round 4 rationale

## 1. Starting point

Started from the accepted round-3 program in `rounds/03/harness/` and its
accepted review in `rounds/03/guarantee/`. Paths beginning `rounds/` are
relative to `/home/jyonggang/meta-harness-code/runs/search-negsssp/`.

`rounds/index.md` reports round 3 solved all 60 runs, geometric-mean CPU
0.2767 seconds, 2.2814x round 1 and 1.488x round 2. Compact native types and
radix Dijkstra worked particularly well on acyclic/augmented graphs. However,
round 3 still spends 66--69% of planted-instance CPU in admissible sweeps,
and 26--27% of random-potential CPU in failed DAG certificate attempts.
BFS-tree Pape repair consumes another 7--18% without finishing on the
profiled remaining difficult families. Evidence is summarized in
`research/round04/profile_notes.md` and `profiles.json`.

This round is a **batch-counterexample certificate and global portfolio-order
experiment**. Hypothesis: failed inequalities identify which constraints to
include next more directly than fixed fractions of the maximum arc weight.
Also, defer a speculative method that repeatedly fails before the method
that actually completes. Several substantially different algorithms were
implemented and tested first; their negative results are preserved rather
than included in the runtime merely because they were implemented.

The problem still explicitly bounds n,m by INT32_MAX. Keep round 3's uint32
stored graph and int64 ordinary distances, sparse representation, radix
queues and checked 512-bit guaranteed fallback.

## 2. Changes

| Change and code | Source, evidence and expected effect |
|---|---|
| Batch-counterexample DAG cutoffs, `dag_potential.h::certified_dag_potential` | Own analysis. Start with strictly negative arcs. After a retained-DAG potential fails, inspect every original reachable inequality and set the next cutoff to the **maximum original weight among violated arcs**. Thus the next prefix incorporates all currently violated constraints. At most four attempts, with full exact acceptance checks. Expected to find useful retained DAGs without relying on the largest input weight and to reduce unproductive attempts. `research/round04/adaptive/README.md`, `results-max/comparison.json`, `fuzz-max-results.json`. |
| Monotone cycle pruning, same function | Own analysis: an already cyclic retained prefix cannot become acyclic as cutoffs increase. Stop immediately; only a first-attempt all-negative cycle is an answer. Later cycles are optional-method failure, not negative-cycle claims. Expected to avoid provably futile repeated Kahn passes. Isolated fixed-cutoff experiment: `tests/round4/results/monotone-comparison.json`. |
| Remove initial maximum-weight scan and fixed cutoffs, same function | Own analysis. Neither an initial maximum nor `0,max/2,max-1` is needed by the new algorithm. A violated retained arc is impossible, so the new cutoff is strictly larger automatically. Expected to save one full arc scan and skip unchanged candidates. Full failed feasibility scans do cost more than the old short-circuit scan; the minimum-counterexample experiment below measures that tradeoff. |
| Defer tree Pape until admissible sweeps fail, `main.cpp::main` | Own analysis of round-3 profiles. Fixed global order becomes DAG certificate → 64N admissible sweeps → regenerate BFS source-path seeds → 8N Pape → 32N SLF → SCC rescue → guaranteed fallback. No name/family/size selector. Regeneration costs one linear pass only on this late path. Expected to remove failed speculative work on graphs already solved by admissible sweeps, while retaining Pape for new graphs where sweeps exhaust their cap. `research/round04/deferred/README.md`, `results/comparison.json`. |

The seed regeneration is necessary: failed admissible sweeps may leave
arbitrary real-walk labels or an overflow/cap rejection, not the original
simple BFS seeds. Reset to infinity/source zero and scan the original BFS
vertex order, assigning an unlabeled target on first discovery. This restores
the exact invariant required by the unchanged tree-repair routine.

Everything else is retained byte-for-byte from round 3: parser/CSR/output,
numeric types, radix queues, all bounded relaxation implementations, SCC
correction, restricted recursion, general wrapper and build command. Only
`dag_potential.h` and `main.cpp` change. `DISABLE_TOPOLOGICAL` is a test-build
bypass to force the actual late-seeding path, not a runtime setting.

The inherited general algorithm is based on **Negative-Weight Single-Source
Shortest Paths in Near-Linear Time: Now Faster!**, first author **Karl
Bringmann**, **2023**, with Cassis and Fischer,
[paper](https://arxiv.org/abs/2304.05279). New prefix selection and scheduling
are own analysis, not attributed to that paper.

## 3. Earlier changes and explored alternatives

* **Native representation: keep.** Official acyclic parse/build profiles
  dropped from about 0.119--0.121 seconds in round 2 to 0.076 in round 3.
  Current bounds justify the narrower types, independently of benchmark size.
* **Radix potential Dijkstra: keep.** Augmented-GOR Dijkstra fell from
  0.047--0.050 to 0.021--0.022 profiled seconds; augmented-RD from
  0.072--0.074 to 0.047--0.050. See paired profile paths in
  `research/round04/profile_notes.md`.
* **Fixed weight-fraction DAG candidates: replace.** They solved the
  augmented families, but failed scans cost 0.093--0.110 profiled seconds
  on random-potential instances, plus 0.104--0.116 on planted instances.
  New batch selection keeps certification and its bound while changing how
  retained constraints are chosen.
* **Early BFS Pape: defer, do not remove.** The official profiles show every
  sampled difficult cyclic family continuing into admissible sweeps. Local
  SPLIB/random-potential cases still benefit from early Pape, so the new
  ordering is an experiment with documented regressions, not a universal
  improvement claim. Keep its unchanged cap, exact certificates and late
  opportunity before the guaranteed wrapper.
* **Minimum violated weight: tried, replace with maximum.** Minimum-guided
  cutoffs gained on a variable-weight GOR core but progressed through too
  many tiny thresholds on random graphs. Maximum batches all current
  violations. In a paired comparison it was 1.059x faster than minimum and
  1.100x faster than round 3. Full records: `research/round04/adaptive/`.
* **Subtree-disassembly (BFCT-style): implemented, reject as a prefix.**
  Maintain a predecessor forest, disassemble descendants on improvement,
  and explicitly verify an ancestor-cycle witness. Source-only FIFO was
  best generally; SLF solved a GOR core in 0.0152 seconds, but RD1/RD2
  exhausted their budgets and ordinary cases did not improve broadly.
  4,000 exact-oracle/checker cases and eight sanitizer cases passed.
  `research/round04/disassembly/README.md`, `results.json`, `source-results.json`.
* **Least-squares potential reconstruction: implemented, reject.** Fixed
  conjugate-gradient fitting followed by SCC correction found no certificate
  in 36 attempts. Fit plus an improvement-priority heap corrected labels
  efficiently only after substantial numerical memory traffic. The complete
  fallback portfolio was tested, not just a kernel: 64/64 outputs accepted,
  but geometric mean 0.06071 versus round 3's 0.04379 (1.386x slower).
  `research/round04/potential/README.md`, `fitportfolio/README.md` and records.
* **Post-Pape warm admissible sweeps: tried, reject unconditional reuse.**
  144/144 checker passes; aggregate essentially neutral. Long/zero rings
  improved 22--29%, but a feasible-potential graph regressed about 77%.
  `research/round04/warmonly/README.md`.
* **Carry BFS predecessor edges into early Pape: tried, reject.** 96/96
  checks passed but geometric means 0.044029 versus 0.044180 were neutral,
  with no planted-ring improvement. `research/round04/seed_pred/README.md`.
* **SCC/diameter/radius certificates and general wrapper: keep.** They are
  not sampled in the round-3 successful profiles, so do not attribute current
  fast-path improvements to them. They remain the correctness/time-bound
  backstop, with unchanged checked arithmetic and exact random radii.

## 4. Overfitting check

No hidden evaluated input was read. Only permitted evaluation/profile records
and independently generated graphs were used. No name, graph fingerprint,
benchmark seed, known size, dimension or answer appears in `src/`.

Both scheduling choices are global: maximum violated weight defines the same
batch rule on every graph, and Pape always follows failed admissible sweeps.
A retained DAG's exact all-source labels and the maximum violated weight are
invariant under vertex/arc permutation. Witness ordering can vary but must
remain valid. There is no learned instance-family selector.

Tests vary heavy arc lengths, independent core types, graph orderings,
vertex labels/source, redundant arcs, simultaneous violations of distinct
weights, all four attempts, capped failures, harmless positive/zero cycles,
parallel arcs, unreachable negative cycles and signed32 extremes. The 154
new targeted graphs are 22 edge conditions times seven permutations. In
particular, a heavier prefix may contain a harmless cycle; the program then
falls through rather than pretending that the cycle is negative.

The deferred-order choice is supported by profiles but has known local
counterexamples. This is explicitly a global portfolio experiment, not an
assertion that local benchmarks reproduce the evaluator or that improved
training profiles predict every new graph.

## 5. Tests

Build: in `src/`,
`PATH=/home/jyonggang/.local/share/mhc-toolchain/bin:$PATH sh build.sh`.
C++20, `-O3 -DNDEBUG -g -Wall -Wextra -Wshadow`; clean build, one executable,
one process/thread. Final solver SHA-256:
`5c5e8ea4d83759d240ad27b032740b982c308c8ea5d71333340cbaa8195abace`.

Final validation:

* **116/116 original fixtures** accepted by the official checker:
  `tests/results/round4-final-fixtures.json`, total solver CPU 0.835 seconds.
* **133/133 structural fixtures** accepted:
  `tests/round2/results/round4-final-structural.json`, total solver CPU
  2.490 seconds. They include multiple core types, heavy-weight variations,
  permutations and SCC structures.
* **3,000/3,000 differential graphs**, seed starting at 51000, passed exact
  Python Bellman--Ford plus the official checker:
  `tests/results/round4-final-fuzz.json`. Six classes had 500 cases each;
  harness wall time was 79.15 seconds.
* **154/154 targeted full-solver cases** accepted on the final production
  binary: `tests/round4/adaptive/results/final-deferred-fullsolver-results.json`.
  These cover 22 deliberate edge conditions under seven permutations.
* **270/270 forced late-path runs** accepted with `-DDISABLE_TOPOLOGICAL`:
  154 targeted plus 116 original cases, in
  `tests/round4/adaptive/results/final-deferred-noGR-targeted-results.json`
  and `final-deferred-noGR-original-results.json`. All 56 cyclic targeted
  adaptive failures execute the actual new seed regeneration and late tree
  repair. The test bypass avoids an earlier correct answer masking this path.
* **20,000 direct maximum-counterexample differential tests** passed:
  `research/round04/adaptive/fuzz-max-results.json`: 3,145 feasible
  potentials, 9,472 verified negative cycles and 7,383 safe no-certificate
  returns. No optional failure is counted as a solved shortest-path input.
* **308 targeted adaptive/SCC/radix driver runs** matched expected outcomes;
  every one of their 252 returned answers passed the exact oracle/checker.
  **22/22 UBSan edge conditions** also passed without diagnostics:
  `tests/round4/adaptive/results/max-header-results.json` and
  `ubsan-results.json`. Detailed commands and the exact final source/binary
  hashes are in `tests/round4/adaptive/README.md` and
  `results/final-deferred-binary-hashes.json`.

The early-Pape maximum-counterexample integration was tested before the
ordering experiment too; its records remain as `round4-max-early-*` under
`tests/results/` and `tests/round2/results/`. They are not final timings.
The parser/output, full native-boundary streaming and general fallback are
unchanged implementations already validated in round 3; the current tests
focus on the modified certificate and actual late-call integration.

Controlled comparisons used one pinned CPU core, alternate method order,
three repeats and official checks of every completed output:

| Experiment | CPU geometric mean, seconds | Result |
|---|---:|---|
| R3 / fixed-cutoff monotone bailout | 0.04364 / 0.04302 | About 1.014x, small gain |
| R3 / minimum CE / maximum CE | 0.04297 / 0.04138 / 0.03907 | Maximum 1.100x R3, 1.059x minimum |
| R3 / maximum early Pape / maximum deferred Pape | 0.04269 / 0.03682 / 0.03709 | Submitted ordering 1.151x R3; early/deferred within 0.72% |

These are separate paired local runs, not interchangeable absolute timings
or an official score. Records respectively:
`tests/round4/results/monotone-comparison.json`,
`research/round04/adaptive/results-max/comparison.json`,
`research/round04/deferred/results/comparison.json`.

Deferring Pape has substantial opposing effects despite the neutral mixed
aggregate. Relative to maximum-CE early Pape: potential 30k 0.03778→0.02845,
hidden cycle 0.03538→0.02628, generic SCC 0.05038→0.04180, long ring
0.16509→0.14824, zero ring 0.16166→0.14579. Regressions: SPLIB grid
0.00460→0.00609, SPLIB random 0.10620→0.14542, independent potential 50k
0.04300→0.06442. The profile-only estimate that eliminating failed tree work
would yield 1.0619x is a counterfactual inference, **not a measured result**.

## 6. Guarantee

`tests/round4/guarantee.md` audits the changed code. The complete unchanged
round-3 arguments are in `tests/round3/guarantee.md` and
`rounds/03/proposal/rationale.md`, Section 6. The essential source-mapped
argument is restated here, including the new method and ordering.

### Input, reachability, native arithmetic and output

`main.cpp::Input`, `Graph`, `Output`: valid fields fit signed/unsigned64
before conversion. Under n,m<=INT32_MAX, uint32 counts, IDs, indegrees, CSR
positions and heap slots all fit; UINT32_MAX is disjoint from valid indices.
Sparse endpoint/source compression omits only isolated non-source vertices,
preserving all walks and cycles. Original labels and every omitted infinity
are restored in order. Parsing/CSR/output are linear, with O(m log(2n))
ordered-map work for sparse compression and minimum-parallel-arc fallback
reduction. Reachability is exact and forward closed, so witnesses and all
solved subgraphs are source-reachable. Unreachable cycles are irrelevant.

Original simple paths have magnitude below n*2^31<2^62, so final distances
and initial BFS seeds fit int64 and are distinct from INT64_MAX infinity.
Optional walk additions and cycle sums promote to signed128; failed range
checks discard the attempt. Work products promote to unsigned128, and heap
child arithmetic is guarded. No new numeric domain restriction is assumed.

### New batch-counterexample certificate

At cutoff t, Kahn's algorithm in `certified_dag_potential` processes all
retained arcs w<=t. If acyclic, all-zero initial labels give exact shortest
paths from an implicit zero super-source in that DAG. Hence every retained
edge satisfies phi[v]<=phi[u]+w, and each phi is nonpositive and attained by
a real original simple path. A full scan checks every reachable original
edge using signed128 reduced-length arithmetic. Only universal feasibility
accepts a potential; omitted constraints are never assumed harmless.

A violated inequality must belong to an unretained arc, therefore its
original weight exceeds t. The maximum weight among violated arcs strictly
increases the cutoff and incorporates every current violation in the next
candidate. This may make a candidate cyclic, which is only a heuristic
failure. Since prefixes increase, once a retained graph is cyclic no later
candidate can be a DAG. Stop without claiming a negative cycle.

The exception is the initial t=-1 graph: every retained arc is strictly
negative. Its cyclic Kahn residual has a residual incoming arc at each
remaining vertex. One predecessor per vertex, followed for the reachable
count, enters a simple negative cycle. Reverse the predecessor order for
forward arcs. All steps are real negative arcs and all vertices reachable.
Parallel arcs, tails downstream of the cycle and self-loops are handled.

There are at most four attempts, including initialization, indegrees, Kahn
relaxation, full original feasibility scans and optional cycle extraction:
O(m+n) total, on every input. Cutoffs are int64 comparisons of signed32
lengths; no cutoff increment or multiplication can overflow. DAG and partial
Kahn labels have magnitude below 2^62. Even on failure they remain attained
nonpositive super-source paths, a valid input invariant for the later SCC
rescue. Acceptance plus attainment makes phi the exact all-source distance
vector, preserving the stronger bounds required by fast radix keys.

### New fixed order and restored seeds

`main` now calls the unchanged 64N `bounded_topological` before the unchanged
8N `bounded_tree_repair`. A failed method's labels are not accepted or
reused as seeds without proof. After topological failure, reset d to infinity
and source zero. Iterate the **original source-BFS discovery order** and
assign d[v]=d[u]+w only if v is still unlabeled. Every original BFS parent
precedes its child and its arc is scanned, so each u is finite by its turn.
Every first assignment extends a previously attained source path to a new
vertex. Assignment times strictly increase along that parent forest, hence
these paths are simple. All seeds satisfy the old repair contract and the
int64 bound. Regeneration adds O(m+n) work only on the late path.

In tree repair, admissible sweeps and SLF queue repair, labels remain lengths
of real source walks. A distance success requires source zero, finite labels
throughout the reachable set and every original triangle inequality. Walk
upper bounds and inequalities give both sides of shortest-path optimality.
Cycles use actual predecessor/admissible arcs, distinct vertices, correct
forward order and explicitly negative signed128 sums; counters never supply
an answer. Initialization, loops and checks are bounded by their 8N/64N/32N
caps (with constant complete checks accounted for), so failed attempts cost
O(m+n). The new order changes neither certificate nor cap and adds no loop
that retries these methods indefinitely.

### Retained exact fast paths and SCC rescue

`main`'s nonnegative and reachable-DAG paths are exact. BFS upper bounds can
be tightened in one topological pass because all predecessors are processed
first. `potential_dijkstra` is Dijkstra under nonnegative reduced lengths,
using original-unit d and keys d-phi. Attainable accepted all-source phi is
in [-(n-1)2^31,0], and candidate keys are below (2n-1)2^31<2^63. Conversion
to uint64 is exact and insertions are monotone. `LazyHeap64` rejects stale
entries before arc scans; each pushed entry moves down at most 64 buckets.
Time O(64m+n), space O(m+n), including duplicates and parallel arcs.

`certified_scc_correction` makes at most four O(m+n) phases. SCCs use arcs
of nonpositive reduced length. An internal strict negative arc plus a
simple nonpositive return path gives a real negative cycle whose original
sum is explicitly verified. Otherwise internal arcs are tight, and a
condensation-DAG correction preserves real super-source walk labels by
lifting through tight internal paths. Four phases fit signed128; int64
export is checked, and every original feasibility inequality is checked.
Acceptance again gives exact all-source distances, not an arbitrary large
potential. Failure falls through to the general wrapper.

### Guaranteed fallback and total expected bound

`restricted.h`, `guaranteed.h`, `weight.h` are unchanged from accepted round
3. Minimum-parallel-arc reduction and removal of unreachable vertices preserve
the problem. `Solver::lazy` alternates nonnegative heap phases and negative
batching with attainable all-source labels and final inequality checks.
Early simple-path lower-bound rejection and budget exhaustion yield failure,
never a wrong certificate. Initial SCC factoring and certified diameter
bounds preserve the restricted promise (minimum edge -1, cycle mean>=1).

With L=ceil(log2(max(n,2))), lambda=L+1 and N=m+n+1, full restricted attempts
have cap 2^20*N*lambda^3. Classification and exact integer block-geometric
radii yield <=80L expected path cut hits; accept radii below kappa/4 and
reject the tail G>=5L, probability 2^(-5L). Good recursion shrinks
size*kappa by at least 3/4 except one initial SCC split, so <=6lambda levels
with disjoint per-level total size <=2N. Unconditional good-prefix expected
work is bounded by 72000*N*lambda^3<2^18*N*lambda^3; stopping at the first
bad choice avoids conditioning sparse hitting on acceptance. Markov and
classification/radius union bounds give full success probability >1/2.
All arbitrary attempts are capped, the quick 4Nlambda speculation is separately
capped, and fresh OS random words/unbiased integer draws are charged.

The wrapper scales by 4n and repeatedly solves ceil(residual/unit)+1
restricted instances, reducing negative residual magnitude to <=3. A
negative original simple cycle would have total <=-4n but >=-3n, impossible.
Clamping remaining negatives to zero and exact indexed-heap Dijkstra recovers
distances by signed floor division; every potential is checked. On a graph
without negative cycles the bounded oracle succeeds with probability >=31/32.

After failure, n^2+1 scaling and amplified threshold search retain certified
feasible upper endpoints. With constant probability all search decisions
are correct. A true negative cycle has threshold T>n, and at the exact
threshold some cycle's reweighted arcs all lie in [0,n]. Every retained
cycle C satisfies (n^2+1)w(C)<=(n-T)|C|<0. Extraction explicitly verifies its
original sum, simplicity and order. Failure restarts a bounded trial; no
random outcome can certify an incorrect answer.

The expected fallback bound is
O((m+n)log^3(2n)H^2 log^2(H+2)), H=log(2n)+log(2W). Effective signed32
negative magnitudes allow 2<=W<=2^31, so H=O(log(2n)); this lies within
O((m+n)polylog(n)log W). Exact checked 512-bit scalars retain the earlier
conservative <2^320 intermediate bound, and unsigned128 budgets suffice.
The final fallback indexed-heap Dijkstra and inverse reweighting are exact.
All changed work is a fixed sum of linear passes, so the required expected
near-linear guarantee is preserved. Randomness affects running time only.
