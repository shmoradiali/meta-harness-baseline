# Round 6 rationale

## 1. Starting point

Started from accepted `rounds/05/harness/`, with its accepted guarantee review
in `rounds/05/guarantee/`. Here `rounds/` is relative to
`/home/jyonggang/meta-harness-code/runs/search-negsssp/`.

Round5 passed60/60 official runs. `rounds/index.md` reports geometric-mean
CPU **.2178 seconds**, **2.8986x** round1 and approximately **1.104x** round4.
Its guarded parser and native sweep kernel generalized well. Nevertheless,
planted inputs still spend73--78% of sampled CPU in admissible sweeps, and
the second bad-BFCT/bad-GOR inputs spend substantial time in three separate
reachability/indegree/topological-relaxation visits. Exact profiles, family
times and extraction code are in `research/round06/profiles.md`,
`profiles.json` and `extract_profiles.py`.

This round is a **traversal/decomposition experiment**. Explore new immediate
DFS relaxation, preserved-DAG/SCC correction and global graph layouts, rather
than assuming another prefix will pay for itself. The submitted direction is
an integrated source DFS that supplies reachability and a DAG ordering in one
pass, dropping finish-order maintenance as soon as a real backedge disproves
acyclicity. Hypothesis: avoid irregular indegree writes and one complete DAG
edge pass. Local gains are modest and vary between comparisons; this is not
a claim of uniformly faster behavior.

## 2. Changes

### Submitted: integrated source traversal

Only `main.cpp::main` changes semantically. All eight headers, parser,
heaps, optional SSSP kernels, build flags and guaranteed fallback are
byte-identical to accepted round5.

Source: **own analysis** of accepted code and permitted profiles. In
`05/evaluation/problem_bad-bfct-1e6-2-c1/profile-001/profile.txt`, .043s is
charged to the reachable scan, .034s to Kahn decrements, .030s to indegree
accessors and .014s to the separate DAG relaxation; total profile .257s.
The second bad-GOR profile shows the same pattern. These are profile samples,
not independently additive exact timing boundaries.

Changes and expected effects:

1. Iterative source DFS records discovered vertices, real simple discovery
   path labels, per-vertex outgoing cursors, and finish order. Eliminate
   reachable indegree construction and Kahn's second edge visit. Expected
   to reduce memory traffic on acyclic and almost-acyclic graphs.
2. An arc into an active DFS vertex proves only that the reachable graph is
   cyclic. Stop maintaining finish order, and scan the saved unconsumed
   outgoing suffixes in discovery order to finish reachability. Each arc
   is still examined exactly once; no restart of consumed prefixes. Expected
   to keep ordinary cyclic preprocessing close to a simple reachability scan.
3. On a complete backedge-free DFS, relax in reverse finish order. This is
   a topological shortest-path pass, using the already attained simple path
   labels. Negative self-loops remain immediate valid cycle answers.
4. Correct the late seed reconstruction comment from "BFS order" to the
   actual invariant: each discovery parent precedes its child. The loop's
   logic is unchanged and works for either discovery order.

Experiment sources/proofs: `research/round06/traversal/README.md`,
`main-dfs.cpp`, `mixed16.json`, `validation.json`.
Final-source independent audit: `tests/round6/traversal-guarantee.md`.

### Other implemented directions: not submitted

| Experiment, source and records | What it taught |
|---|---|
| Immediate-relaxation stack DFS, own analysis; `research/round06/stack/README.md`, `stack_relax.h`, `comparison.json` | Descend on improvements; keep immutable real-arc stack prefix sums separate from mutable source-walk labels; queue on-stack improvements for later rescan. Exact cycle and full distance certificates, fixed linear work caps. Source4/source8/BFS8 complete prefixes were **1.065x/1.126x/1.131x slower**. Some hidden-cycle wins did not offset failed prefixes on rings/random graphs. 128 full comparison outputs accepted; direct tests returned2379 valid certificates and21 safe misses in2400 attempts. Reject the early prefix. |
| Preserved complete retained-DAG potential plus early SCC correction, own analysis using the earlier checked SCC kernel; `research/round06/feedback/README.md` | Preserve a completed attained DAG candidate instead of the partially overwritten candidate on later cyclic Kahn failure. One/two early SCC phases remained **1.08x/1.16x slower**, even after snapshot swaps removed copies. Only one medium hidden case benefited; newly generated cases did not. 456 full outputs checked; direct and UBSan certificates all valid, optional misses explicitly recorded. Reject. |
| Global vertex/CSR relabeling and two-pass construction, own analysis; `research/round06/layout/README.md` | Source-BFS and reverse-DFS-finish layouts cost more than their locality gains: **6.9%/8.9% slower**. Reading input twice to avoid Raw storage was **17.2% slower**. Preserve exact original output maps, but do not submit these rewrites. |
| Detect grouped arc tails and append directly to CSR, own analysis; same layout folder | First inversion reconstructs the stored prefix once, preserving every within-row arc order. Sorted cases sometimes gain, but the final mixed+shuffled32-case comparison was **1.5--1.8% slower**. Both variants passed358 exact-storage/checker cases; deferred counting also passed358 UBSan cases. Retain the simpler R5 constructor. |
| Fused Kahn relaxation, own analysis; traversal folder | Remove the third DAG pass by relaxing with indegree decrements; uint32 indegrees fit. About1.022x mixed gain but neutral fresh result, less convincing than the DFS direction. It is an alternative to DFS, not silently combined with it. |
| Finite-label interval and per-row arithmetic guards, own analysis; `research/round06/interval/`, `rowguard/` | Both have sound independent overflow/certificate proofs. A +/-2^62 store interval was neutral (1.004x). Hoisting addition safety to guarded row tails initially gained1.018x, but added no benefit to DFS in a balanced four-repeat comparison. Do not add an unproductive arithmetic invariant. Keep R5's checked-add implementation unchanged. |

These are full-portfolio timings, not just successful kernel timings. No
optional failure is called a solved instance. Sources, build configurations,
proofs and negative results are preserved for later rounds.

## 3. Earlier changes

Official round5 evidence now replaces the previous local prediction:

| Family | R4 CPU geomean | R5 CPU geomean | R4/R5 |
|---|---:|---:|---:|
| acyclic |.09390|.08265|1.136|
| augmented GOR/RD |.14590/.18397|.13560/.16639|1.076/1.106|
| bad-BFCT/bad-GOR |.15551/.12728|.15131/.12683|1.028/1.004|
| grid |.23365|.20025|1.167|
| planted long/zero |.75990/.84202|.64535/.73653|1.178/1.143|
| random NC/potential |.31449/.27495|.28464/.24720|1.105/1.112|

Evidence is all ordinary `05/evaluation/problem_*-c*/result.json` records,
summarized by `research/round06/profiles.json` and `rounds/index.md`.

* **Keep R5 guarded parsing and checked-native GR.** The official1.104x
  overall improvement agrees with the earlier local direction, especially
  on grids/planted graphs. Nearly neutral bad-GOR/BFCT results motivate a
  different preprocessing experiment, not reverting those changes.
* **Keep R4 maximum-counterexample DAG potentials and late Pape order.**
  Augmented graphs still finish in certified potential/radix paths. No
  successful sampled R5 profile enters Pape, SLF, SCC or general scaling;
  do not attribute the current speed to those late methods. The early SCC
  experiment reinforces that failed prefix work can outweigh certificates.
* **Keep R3 compact graph/radix queues and exact fallback.** No new heap or
  arithmetic changes are submitted. Retain their accepted proof and bounds.
* **Keep previous LCT/CG/batching/arc-sort experiments rejected.** A new
  prefix was actually implemented this round, with a separate mechanism
  and different negative result; the old variants were not reinstated.

## 4. Overfitting check

No hidden evaluated input was read. Only allowed result/profile records and
independently generated graphs were used. No input name, fingerprint,
benchmark seed, known size, stored answer or family-dependent setting appears
in `src/`. The same traversal is used on every input that needs reachable
negative-edge analysis; detection of acyclicity is a structural fact, not
instance recognition. No learned selector is introduced to recover isolated
successful points of the rejected prefixes.

Tests vary source/vertex/arc order, graph sizes and signed32 magnitudes.
They include a finished-vertex cross edge versus an active-ancestor edge,
zero/positive cycles, long DAG fringes leading into cycles, unreachable
cycles with edges into the reached part, sparse labels, parallel arcs and
negative self-loops. Changed discovery order is also forced through both
late seed reconstruction and general local-coordinate mapping.

The grouped-CSR experiment was tested after shuffling each input, and rejected
when the apparent aggregate gain failed to hold. DFS has known modest local
regressions too (e.g. layered DAG .978x and mixed grid .979x in one comparison).
The rationale keeps those results rather than claiming every traversal order
is faster.

After selecting DFS alone, generated another fresh suite: DAG, feasible
potential, hidden-negative-cycle and grid graphs at4096/about100000 vertices,
up to600000 arcs, fresh seeds1074096 onward. All32 alternating R5/R6 outputs
passed; feasible potential/grid outputs additionally matched exact known
vectors. `tests/round6/validation.py`, `validation-manifest.json`,
`results/validation.json`. The solver never reads these artifacts.

## 5. Tests

Build in `src/`:

```
PATH=/home/jyonggang/.local/share/mhc-toolchain/bin:$PATH sh build.sh
```

Unchanged C++20 `-O3 -DNDEBUG -g -Wall -Wextra -Wshadow`; normal build has
no warnings. Final `main.cpp` SHA256:
`c031c01d0ec8a2fb1b5e18a58a53e9d3f0a0c52bccc16f65bd340b8c819c440c`.
Final solver SHA256:
`418d9f8a45bd65cb636ba83408b4d6e20c93e6f276b64c478f5aa89bd5269f6c`.

Final-source results:

* **116/116 original fixtures**, official checker accepted; total solver
  CPU .3895s: `tests/results/round6-final-fixtures.json`.
* **133/133 structural fixtures**, accepted; total solver CPU1.1029s:
  `tests/round2/results/round6-final-structural.json`.
* **3000/3000 fresh differential graphs**, seed70000, six classes with500
  cases each: exact arbitrary-integer Python Bellman--Ford and official
  checker accepted. Harness wall74.81s:
  `tests/results/round6-final-fuzz.json`.
* **213/213 parser boundary files** accepted on the actual final executable,
  binary hash equal before/after: `tests/round6/results/parser-final.json`.
* **236/236 full-solver numerical cases under UBSan** accepted with exact
  oracles and official checks, no diagnostics. Signed32 endpoints,0/-1
  cycles, permutations and distance magnitude4,398,046,511,104:
  `tests/round6/numeric/report.json`. Unlike the old direct-GR driver,
  this invokes the full final solver, including the changed traversal.
* **120/120 forced late-repair cases**, exact-oracle and official accepted:
  `tests/round6/late/report.json`. Both DAG potential and GR are disabled in
  this test-only build;101 cases necessarily execute the actual new-order
  late seed reconstruction. Hashes checked before/after build/replay.
* **108/108 forced general-fallback cases**, accepted:
  `tests/round6/general/report.json`, total solver CPU36.4813s. This tests
  DFS-based reachable/local coordinates in the unchanged general wrapper,
  not just the fast paths. Normal/forced source hashes match. The forced
  builds' unused-optional-function warnings are expected and recorded.
* **32/32 fresh larger comparison outputs**, including16 runs of the final
  production binary, accepted as described above.

Commands, source hashes and complete records are linked from
`tests/round6/README.md`. The prototype has additional1200 exact fuzz and123
UBSan acceptances; these are explicitly prototype records, not relabeled
final-binary runs.

Controlled local CPU comparisons (each timed solver pinned to one core,
alternating order, official checks of every output):

| Comparison | R5 geomean | DFS geomean | R5/DFS |
|---|---:|---:|---:|
| Mixed16 x3, CPU20 |.0330414|.0321227|1.029x|
| Fresh DAG/adversarial8 x2 |.0126099|.0119748|1.053x|
| Mixed16 x4, balanced order + checked warmup, CPU23 |.0376417|.0373497|1.008x|
| Final executable, fresh mixed8 x2, CPU23 |.0475174|.0454310|1.046x|

Records respectively: `research/round06/traversal/mixed16.json`,
`validation.json`, `research/round06/combined/comparison.json`, and
`tests/round6/results/validation.json`. The combined experiment also times
the rejected row-guard alternative (.0374347s), not part of the submitted
program. Local timing movement is small/variable; the final fresh runs
overlapped correctness jobs on other cores. These are **not official round6
figures**, nor independent absolute times to pool into one claimed score.

## 6. Guarantee

`tests/round6/traversal-guarantee.md` independently audits the actual final
source/hash and its integration. The accepted unchanged arguments are in
`rounds/05/proposal/rationale.md`, Section6, and its accepted review. The
source-mapped full argument is restated here.

### Representation, input and ranges

`main.cpp::{Input,Graph,Output}`, `graph_types.h`: n,m<=INT32_MAX and
signed32 lengths justify uint32 stored IDs/counts/CSR positions. UINT32_MAX
is a disjoint sentinel. Parsing first validates external fields in64 bits;
valid decimal prefixes fit even with leading zeros. The accepted readable
EOF guard mapping is unchanged, including exact-page terminal tokens.
Sparse compression keeps every endpoint and source, omitting only isolated
nonsource vertices; output restores labels and every omitted infinity.
Maps cost O(m log(2n)); parsing/CSR/output are linear in ordinary DIMACS
word-size input/output, with O(m+n) storage. Original simple paths have
magnitude <n*2^31<2^62, within signed64 and distinct from infinity.

### New source reachability and DAG decomposition (`main`)

Initially only the source is marked/discovered. Every new vertex is marked
before insertion through a real arc from a reached vertex, so the list has
no duplicates, contains only reached vertices, and each nonsource discovery
has an earlier discovery parent. Its seed is a real simple source path:
the unseen target cannot occur in its parent's already discovered path.
Native64 discovery additions therefore remain within the simple-path bound.

Before switching, color1 means exactly active DFS-stack membership and
color2 means finished. An arc into color1 is a directed backedge. If none
occurs during the complete source DFS, every edge's target finishes before
its tail, so reverse finish order is a reachable topological order. DAG
relaxation from attained upper bounds is exact by induction over that order.
Each candidate walk is simple because a repeated vertex would be a DAG
cycle; hence these additions also fit64 bits. Source stays0. Unreachable
entries remain infinity.

If a backedge occurs, its arc was counted and its cursor already advanced.
Each cursor denotes the first unexamined outgoing arc. Finished tails are
at their end; partially scanned tails retain their suffix; new discoveries
start at their beginning. The growing discovery-order continuation examines
each such suffix once and discovers every endpoint. Thus all and only
reachable vertices are collected, the set is forward closed, and
`reachable_edges` counts every reachable outgoing arc exactly once.
Unreachable cycles, including ones entering the reached set, are irrelevant.

Only a negative self-loop produces an immediate cycle answer: its node is
reached and its actual weight negative. Every other backedge, including a
zero/positive one, merely selects the existing cyclic solver. No cycle
weight is inferred from its existence. Every reachable negative arc is
examined, so if none is found the original nonnegative Dijkstra is valid.

Vertex cursors can hold m exactly; they increment only below their CSR end.
List/stack lengths are at most n, and the topological countdown tests positive
before decrementing. Each vertex enters/pops at most once, each arc is
consumed once before/after switching, and DAG relaxation visits it once more.
Array initialization/stack work are linear, memory O(m+n), no recursion.
This entire replacement is deterministic O(m+n) on every input.

### Changed order and late source-path seeds

`main`'s later reconstruction resets source0/others infinity. At a vertex's
turn its discovery parent has already had a turn and scanned the real
discovery arc, so its own label is finite by induction. An assignment only
targets a still-infinite vertex, absent from the tail's attained path whose
vertices became finite earlier. Each regenerated seed is therefore a real
simple source path within64 bits. This requires discovery-parent order,
not BFS levels. The forced late tests exercise this code directly.

Adaptive DAG potentials do not use d; GR resets its own d. Other methods
retain their original initialization/certificates. General local mapping
can use any bijection of the reached vertices. Consequently the order
change does not bypass a certificate or weaken the backstop's promise.

### Retained exact and bounded methods

`dijkstra`, `potential_dijkstra`, `radix_heap.h::LazyHeap64`: ordinary
nonnegative Dijkstra and certified nonnegative-reduced-cost Dijkstra are
exact. Accepted attained all-source phi lies in[-(n-1)2^31,0]; keys d-phi
are monotone, nonnegative and <(2n-1)2^31<2^63. Stale entries are discarded
before scans, each push moves at most64 radix buckets: O(64m+n) time and
O(m+n) memory. General Weight Dijkstra uses the guarded indexed heap.

`dag_potential.h::certified_dag_potential`: at most four linear attempts.
All-zero-super-source DAG relaxation gives attained nonpositive labels.
Every original reachable inequality is checked in signed128 before a
potential is accepted. Violating unretained edges strictly increase the
maximum-counterexample cutoff. A later cyclic prefix is only failure; the
initial strictly negative cyclic residual yields a simple real negative
cycle by residual predecessors. All vertices are reached. Time O(m+n).

`bounded_topological`, `tree_repair.h::bounded_tree_repair`, `bounded_queue`
retain attained source-walk labels and their64N/8N/32N caps. GR's old checked
addition rejects unrepresentable candidates; cycle sums and final inequalities
remain signed128. Source0, finite reached labels and all triangle inequalities
plus attainment prove exact distances. Cycles use real parent/admissible
arcs, distinct nodes, forward order and explicitly negative sums. Counters
alone never certify a cycle. Range failure/exhaustion discards the attempt;
initialization/certification add linear work. Each is O(m+n) worst-case.

`scc_correction.h::certified_scc_correction`: at most four O(m+n) phases.
An internal negative reduced arc with a simple nonpositive return gives an
explicitly verified negative original cycle. Otherwise tight SCC contraction
and condensation-DAG correction preserve attained super-source walks.
All original inequalities and checked64 export are required. Signed128
phase arithmetic and original accepted range bounds are unchanged.

### Retained general expected near-linear solver

`main` removes unreachable vertices and keeps minimum parallel arcs for
the guaranteed graph. Both preserve all relevant distances/cycles; the
ordered maps cost O(m log(2n)). The new reached ordering is mapped back by
the same exact inverse bijection, tested through108 forced-general cases.

`restricted.h::Solver::{solve,lazy,decompose,run}`, `restricted_potential`
keep attained all-source walk labels, final feasibility checks and bounded
failure on arbitrary input. SCC factoring/diameter certificates preserve
the restricted promise (minimum edge -1, cycle mean at least1). With
L=ceil(log2(max(n,2))), lambda=L+1 and N=m+n+1, full attempts have cap
2^20*N*lambda^3. Fresh independent random words and exact block-geometric
radii are charged. Expected cut hits per path <=80L; good recursion shrinks
size*kappa by at least3/4 except one initial split, at most6lambda levels
with disjoint per-level total size <=2N. Unconditional good-prefix work is
<72000Nlambda^3<2^18Nlambda^3. Markov plus classification/radius-tail bounds
give success probability >1/2 on restricted graphs. Every attempt, including
the quick speculation, is capped even off promise.

`guaranteed.h::no_negative_oracle` scales by4n and iterates certified
`ceil(residual/unit)+1` restricted calls to reduce negative magnitude to3.
A negative original simple cycle would have residual sum <=-4n but >=-3n,
impossible. Clamp residual negatives, run exact indexed-heap Dijkstra and
recover by signed floor division, then check feasibility. On graphs without
negative cycles amplified bounded calls succeed with probability >=31/32;
random failures cannot certify a false potential.

`feasible_potential_or_cycle` uses n^2+1 scaling and amplified threshold
search with certified feasible upper endpoints. With constant probability
all decisions are correct. A true negative cycle has threshold T>n; at the
true threshold the[0,n] reduced-arc filter retains a zero reduced cycle,
and every retained cycle C satisfies
`(n^2+1)w(C) <= (n-T)|C| < 0`. `extract_cycle` independently checks a simple
forward cycle's original negative sum. Failed bounded trials restart;
no random outcome can validate an incorrect answer.

The accepted conservative intermediate magnitude bound <2^320 fits checked
512-bit `weight.h::Weight`; general budgets fit unsigned128. Final exact
indexed-heap Dijkstra and inverse reweighting in `main` recover the original
source distances. Expected fallback time is
`O((m+n) log^3(2n) H^2 log^2(H+2))`, H=log(2n)+log(2W). Effective signed32
negative bounds permit2<=W<=2^31, placing this within the required
`O((m+n) polylog(n) log W)`. The submitted change adds only deterministic
linear work. The solver is one process/thread; randomness affects running
time only, never whether an answer is correct.
