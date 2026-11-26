# Round 3 rationale

## 1. Starting point

Started from the accepted final round-2 implementation in
`rounds/02/harness/` and its accepted guarantee review in
`rounds/02/guarantee-3/`. Paths beginning `rounds/` are relative to
`/home/jyonggang/meta-harness-code/runs/search-negsssp/`.

This is an experiment in **BFS-tree-seeded label repair and integer priority
queues**, with a new reduced-cost SCC rescue. Round 2 solved all 60 runs:
`rounds/index.md` gives geometric-mean CPU 0.4117 seconds and 1.5331x round-1
speedup. Its DAG certificates removed both augmented-RD timeouts and sped
augmented-GOR up about 5.3x, but random and planted instances regressed.
For example, round-2 random-potential times are approximately 0.51--0.54
seconds versus round 1's 0.21--0.24; planted-long approximately 1.23--1.32
versus 0.66--0.72. These are recorded results, not hidden-input measurements.

Hypotheses: real source-path labels obtained during reachability BFS make
queue repair start much closer to the solution; a bounded Pape queue can
then bypass costly admissible-DFS sweeps. Monotone integer radix queues can
accelerate successful potential-based Dijkstra. SCCs of nonpositive reduced
arcs can supply certificates when retained-DAG preprocessing fails.

**The round-3 problem now explicitly bounds n and m by 2^31-1.** This takes
precedence over round 2's unbounded-count requirement. The submitted program
therefore specializes counts/indices/CSR to uint32 and ordinary labels to
int64, dropping arbitrary external integers. Sparse representation and full
streamed output remain, so a large declared graph with few active vertices
still does not require allocating arrays for every isolated node.

## 2. Changes

| Change and code | Source, evidence, expected effect |
|---|---|
| Compact bounded-domain representation; `graph_types.h`, `main.cpp::Input`, `Graph`, `Output` | Own analysis of the new explicit n,m bounds. Arc records shrink from 16 to 8 bytes, raw arcs from 24 to 12; labels shrink from 128 to 64 bits. Remove `Natural` parsing, wide external maps and unused arbitrary-precision code. Keep native-range validation, sparse compression and gap streaming. Expected lower parsing/CSR/memory cost. Separate `native` benchmark variant isolates this from new algorithms. |
| BFS source-tree labels; `main` reachability loop | Own analysis. On first discovery set d[v]=d[u]+w(u,v), producing a real simple source path at no extra arc scan. Reuse these upper bounds in full-DAG relaxation, or as seeds for the new method. Expected benefit on random-potential graphs; the BFS labels are never accepted without a correctness certificate. |
| Bounded Pape repair; `tree_repair.h::bounded_tree_repair` | Own implementation of a deque label-correcting strategy with previously processed vertices pushed to the front. Initialize with BFS labels, not zeros/infinities; accept only verified distances or an explicitly checked predecessor cycle. Every queue/arc/check loop consumes an 8(m_R+n_stored+1) work cap. Round-2 random/planted profiles and local repair experiments below motivated it. Expected to reduce repeated DFS work, with bounded overhead when it fails. |
| Lazy 65-bucket radix Dijkstra; `radix_heap.h::LazyHeap64`, `main.cpp::dijkstra`, `potential_dijkstra` | Own implementation of monotone integer radix queues. Uses contiguous vector buckets and stale-entry rejection instead of indexed four-heaps. Reduced keys are d-phi in original distance units; no full reduced-edge arithmetic is needed per relaxation. Kernel evidence: `research/round03/radix_benchmark.csv`; 1.6--2.45x faster than four-heaps on four independent kernels. Expected smaller full-solver gain because Dijkstra is not always the bottleneck. |
| Four-phase reduced-cost SCC correction; `scc_correction.h::certified_scc_correction` | Own analysis. Contract SCCs of nonpositive reduced arcs. An internal strictly negative reduced arc plus a nonpositive return path gives a real negative cycle; otherwise internal retained arcs are tight and their condensation DAG can correct the potential. Verify every original inequality after each phase. Evidence: `research/round03/cert/correction-existing.json`, `notes.md`. Placed only after both old bounded relaxations fail; early placement slowed successful ordinary cases. Expected to rescue some future hard cases before the general wrapper, with no cost on existing successful fast paths. |

Profile evidence (latest profile directories are `profile-001`):

* `rounds/02/evaluation/problem_rand-pot-1e6-1-c1/profile-001/profile.txt`:
  40.00% in failed `certified_dag_potential`; its indegree/retained-arc scans
  dominate. The second random-potential instance is 39.88%.
* `rounds/02/evaluation/problem_planted-long-1e6-1-c1/profile-001/profile.txt`:
  about 17.6% certificate work and 68.0% bounded topological relaxation.
  Source lines 365--366 and 390--392 are the DFS/relaxation hot loops.
* Planted-zero profiles similarly spend about 68--70% in topological work;
  random negative-cycle profiles about 44--46%, grids about 56--57%.

Scheduling was measured, not selected by a graph identifier. The fixed order
is whole-graph DAG/nonnegative handling, old cutoff-DAG certificates, new
8N tree repair, old topological sweeps, old SLF queue, new SCC rescue, then
the guaranteed wrapper. No family-specific branches are present.

The inherited general algorithm is based on **Negative-Weight Single-Source
Shortest Paths in Near-Linear Time: Now Faster!**, first author **Karl
Bringmann**, **2023**, with Cassis and Fischer,
[paper](https://arxiv.org/abs/2304.05279). Its implementation is retained
from the accepted round-2 program; there are no external runtime dependencies.

## 3. Earlier changes

* **Round-2 cutoff-DAG certificates: keep.** Official augmented-RD cases now
  all finish near 0.28 seconds instead of 300-second timeouts, and
  augmented-GOR is much faster. The cost of failed scans is real, but moving
  tree repair ahead of them damaged the augmented families in this round's
  controlled comparison.
* **Round-1 topological/SLF alternatives: keep behind the new repair.** They
  remain particularly useful on planted cycles and zero-reduced graphs.
  The new tree method is not universally faster; its failed-attempt overhead
  on these families is explicitly retained as this experiment's tradeoff.
* **Round-2 SCC/diameter certificates and exact integer radius sampling in
  the guaranteed solver: keep.** No algorithmic changes. Retain checked
  512-bit arithmetic rather than simultaneously changing fallback math.
  Native vertex indices are narrowed only under the new explicit bounds.
* **Arbitrary external integers and 128-bit ordinary labels: drop for this
  problem domain.** They were required by round 2's original specification,
  but not by the present bounded specification. This is not an assumption
  about observed benchmark sizes.
* **Zero-initialized all-source repair: tried, drop.** At 50,000 vertices,
  250,000 arcs it solved random-potential examples in about 0.057 seconds
  versus source queue about 0.025 and topological work about 0.038. It
  exhausted 8N/16N on planted-zero/long cases. Pape zero initialization was
  also poor. See `research/round03/repair/allsource-results.json`.
* **BFS-seeded admissible topological sweeps: tried, drop.** Faster on one
  random-potential example, but markedly slower on zero-chain, hidden-cycle
  and acyclic examples (`tree-topological-results.json`). After a failed
  tree-Pape attempt the old sweeps restart their own labels.
* **Indexed radix versus lazy radix: choose lazy.** Both were tested. The
  indexed version uses O(n) queue space, but lazy vectors were faster on
  all four measured kernels; O(m+n) duplicate space is acceptable here.
* **Early SCC rescue: tried, drop that placement.** It certifies more graphs
  but adds roughly 1.5--2x cost to several already successful local paths.
  Keep it only after the two old bounded methods exhaust their budgets.

## 4. Overfitting check

No hidden graph was opened. Used only permitted result/profile records and
independently generated local graphs. No graph name, benchmark seed, known
size, augmentation multiplier or answer appears in `src/`. Cutoffs remain
computed from measured weights, and all accepted potentials are checked
against every reachable original arc.

The constant work cap, fixed phase count and fixed method order apply to
all inputs. Tried tree-before-certificate and tree-after-certificate on the
same mixed suite, with alternating order and repeated timings; chose the
latter globally, without an input-family selector. The suite includes
random potentials, zero-reduced SCCs, planted cycles, SPLIB grids/random/
DAGs, augmented adversarial cores, sparse graphs and weight extremes.

The new count limit is stated in the user's round-3 guarantee. Tests include
INT32_MAX labels/counts, not merely the largest observed benchmark sizes.
Distances beyond signed32, parallel arcs, unreachable negative cycles,
negative self-loops and zero cycles remain covered. Every optional method
is guarded by mathematical certificates and an explicit work bound.

## 5. Tests

Built with the supplied toolchain using `PATH=.../mhc-toolchain/bin:$PATH
sh build.sh` inside `src/`. Build uses C++20, `-O3 -DNDEBUG -g -Wall -Wextra
-Wshadow`; final build has no warnings. It creates one executable and uses
one process/thread at runtime. Final SHA-256:
`195b020bfe2c6b2e7612fcb026a2954e808b894c769b7059cd3894d2003ce2dd`.

Final correctness records:

* **116/116 original fixtures** passed the official checker:
  `tests/results/round3-final-fixtures.json`, total solver CPU 0.838 seconds.
* **133/133 structural fixtures** passed:
  `tests/round2/results/round3-final-structural.json`, total solver CPU
  2.923 seconds. These include several adversarial DAG-core augmentations,
  variable heavy weights, permuted labels/arcs and generic cyclic cores.
* **3,000/3,000 differential graphs**, seed starting at 40000, passed exact
  Python Bellman--Ford and the official checker:
  `tests/results/round3-final-fuzz.json`. Six graph classes had 500 cases
  each; harness wall time was 81.45 seconds.
* **108/108 forced general-wrapper cases** passed with
  `-DFORCE_GUARANTEED`: `tests/round3/results/forced-main.json`. Total solver
  CPU 35.854 seconds; this intentionally bypasses all cyclic-graph
  heuristics, including the new rescue, so fallback correctness is tested
  independently of their success.
* **12/12 domain-boundary cases** passed:
  `tests/round3/boundary/results/final.json`. Four sparse INT32_MAX-label
  cycles were independently verified and checked on compact equivalents;
  sparse/dense 70,000-node graphs and ordinary SCC fixtures passed the full
  official checker. The complete INT32_MAX edgeless output verified all
  **2,147,483,647 values / 8,589,934,596 bytes** through a FIFO without
  storing a giant file, in 2.6774 seconds end-to-end wall. This includes
  the external reader/compact check, not just solver CPU.
* **5/5 forced-SCC integration cases** passed:
  `tests/round3/boundary/results/forced-scc.json`. The test wrapper directly
  calls actual SCC correction, actual radix Dijkstra and output, preventing
  earlier fast paths or the general fallback from masking failures.
* Native n/m/CSR/heap/sentinel/path-key/budget/parser endpoint assertions
  passed: `tests/round3/boundary/results/range-unit.json`. They establish
  arithmetic ranges without allocating an INT32_MAX-sized graph.

Every completed ordinary output was checked with the official checker.
For an INT32_MAX-sized graph the full distance stream or sparse witness is
independently verified, and a compact equivalent is additionally checked,
avoiding a verifier's allocation of billions of empty nodes. Commands and
verification details are in `tests/round3/boundary/README.md`.

The local controlled comparison (`tests/round3/results/comparison.json`)
ran five binaries over 16 independent cases, three repetitions, pinned to
core 23, with alternate forward/reverse method order. All 240 outputs
passed the official checker. CPU geometric means:

| Variant | CPU geometric mean, seconds | Purpose |
|---|---:|---|
| Accepted round 2 | 0.05603 | Starting point |
| Native compact types, old methods | 0.04158 | Isolate representation |
| Native plus radix, no tree repair | 0.04078 | Isolate radix |
| New tree repair after DAG certificates | 0.04020 | Submitted method order |
| Tree repair before certificates | 0.04277 | Rejected global schedule |

Submitted scheduling is 1.394x faster than round 2 and 1.034x faster than
compact types alone on this selected local suite, **not an official score**.
Examples versus compact types alone: SPLIB random 0.15419 -> 0.11467,
random potential 50k 0.06807 -> 0.04619, grid 0.00621 -> 0.00493. Regressions:
30k feasible potential 0.03050 -> 0.03928, 30k hidden cycle 0.02872 -> 0.03749,
planted-long 50k 0.15328 -> 0.16655, planted-zero 0.15111 -> 0.16346.
These indicate wasted repair work; they are not hidden or omitted.

The 8N versus 4N repair prototype used 258 cases per budget, including all
116 original and 133 structural fixtures: `research/round03/repair/native-results.json`.
All 110 returned answers passed the official checker (94 for 8N, 16 for
4N); other attempts safely returned failure. Radix tests include three
million heap operations, 100,000 full-width keys, 3,000 differential graph
cases and ASan/UBSan (`research/round03/radix_notes.md`, `radix_sanitize.log`).
SCC correction passed 20,000 random signed64 certificate tests under
ASan/UBSan (`research/round03/cert/correction64-sanitize.json`). On 251 local
certificate fixtures it certifies 215 versus the old method's 185; failed
certificates never produce an answer.

## 6. Guarantee

The following argument is for the current n,m<=2^31-1, signed32-length
problem. `tests/round3/guarantee.md` provides a source-level supplement.

### Input, reachability and numerical representation

`Input` parses all valid fields into uint64/int64 before bounded conversion.
Counts are checked against INT32_MAX, endpoints/source against 1..n and
lengths against signed32. `Vertex=uint32_t`; all IDs, CSR offsets, SCC
counts, indegrees and heap positions fit because they are at most n or m.
`NO_VERTEX=UINT32_MAX` cannot collide. CSR n+1 slots and queue n+1 slots also
fit unsigned32/size_t. Heap child arithmetic is guarded before multiplying.
Budgets use unsigned128 where needed, with promotion before multiplication.

`Graph` compresses endpoints plus source when declared n is sparse relative
to m. Missing vertices are isolated, so their distances are exactly infinity.
Sorted original labels restore every distance/cycle ID; `Output` streams
exactly the missing intervals using uint64 counters. Parsing/CSR/output
cost O(m+n), with O(m log(2n)) sparse map work. Duplicate arcs and loops are
retained; only the guaranteed fallback reduces parallel arcs to their
minimum in O(m log(2n)), preserving shortest paths and witnesses.

Reachability in `main` is exact and forward closed. All reported cycles lie
inside it, and unreachable vertices remain infinity. BFS first-discovery
labels are simple source-tree paths, hence have magnitude below n*2^31<2^62.
All original simple shortest paths and nonnegative/certified-Dijkstra
candidate paths have the same bound and fit int64. Optional negative walks
are computed in signed128 and range-checked before storing int64; a failure
is discarded. Infinity is INT64_MAX, outside valid distances.

### Fast paths, bounded tree repair and original bounded methods

Nonnegative Dijkstra, reachable negative self-loops and topological-DAG
relaxation are standard exact methods. BFS seeds remain source-walk upper
bounds; relaxing every arc in topological order still yields exact DAG
distances, even without resetting those seeds.

`certified_dag_potential` makes at most four linear attempts. Each retained
DAG yields all-zero-super-source shortest labels; every original reachable
arc inequality is checked before acceptance. If the negative-only graph
is cyclic, its residual predecessor cycle consists solely of negative
arcs. Otherwise only certified potentials, never guessed cutoffs, are used.

In `bounded_tree_repair`, seeds are real source paths. Every relaxation
preserves a real source walk. Its deque rule changes only processing order.
Success with distances requires source label zero, finite labels on every
reachable vertex, and d[v]<=d[u]+w on every reachable arc. These inequalities
give d[v] no greater than any source path; walk attainment gives the reverse
inequality, proving exactness. Its predecessor-cycle routine follows only
real reachable relaxation arcs, extracts distinct cycle nodes, verifies
negative total in signed128 and reverses to forward order. Counters alone
never certify a cycle.

Every initialization, pop, arc scan, predecessor check and final certificate
is charged to a deterministic 8(m_R+n_stored+1) cap; failure discards all
labels. The retained `bounded_topological` and `bounded_queue` have their
64N and 32N caps and unchanged certificates, now with safe signed128
candidate/sum checks. Each method costs O(m+n), including failed attempts.

### Reduced-cost SCC correction

`certified_scc_correction` makes at most four phases, each O(m+n).
Initially phi consists of attainable all-zero-super-source walks (failed
DAG labels), or all zeros. All phi labels are nonpositive. Tarjan finds
SCCs of arcs with w+phi[u]-phi[v]<=0. An internal strictly negative arc
u->v has a simple nonpositive return path v->u in the SCC. The resulting
simple cycle has negative reduced sum, hence the same negative original
sum; code explicitly checks its original selected arc sum before returning.

If no such arc exists, all retained internal arcs have reduced length zero.
A condensation-DAG shortest-path correction delta makes the current
retained arcs nonnegative. Lifting a condensation path via tight internal
paths shows phi+delta is still an attainable original super-source walk.
The lifted path visits each SCC once and uses simple paths within disjoint
SCCs, so each phase decreases the minimum label by at most (n-1)2^31.
Starting from bounded DAG labels, four phases remain below 5n*2^31 in
magnitude. Reduced lengths and all level arithmetic fit signed128; export
also checks int64 bounds. Acceptance checks every original reachable arc.

Attainable nonpositive labels plus full feasibility imply the exact
all-source distance vector, not just an arbitrary large feasible potential.
Consequently an accepted phi is in [-(n-1)2^31,0] on a negative-cycle-free
input. This invariant also protects the radix key bound below. Failed
phases and failed range/certificate checks produce no answer.

### Radix Dijkstra

For an accepted potential, key[v]=d[v]-phi[v] is ordinary Dijkstra under
nonnegative reduced lengths. Initial key=-phi[source]>=0, and every inserted
key is at least the most recently extracted one. Keys and even candidate
keys are below (2n-1)2^31<2^63, so signed64 subtraction and conversion to
uint64 are exact. Ordinary nonnegative Dijkstra is the phi=0 case.

`LazyHeap64` maintains 65 buckets indexed by bit_width(key XOR last).
Redistribution takes the minimum from the first nonempty bucket and moves
all of its entries strictly to lower-numbered buckets. Every pushed entry
moves at most 64 times. Stale entries are rejected before scanning arcs;
each vertex is settled once and each arc creates at most one strict-improvement
push. Thus time is O(64m+n), space O(m+n), even with arbitrary parallel arcs.
Tie order does not affect distances. The final fallback Dijkstra retains the
indexed four-heap with exact `Weight` keys, O((m+n)log(2n)).

### Guaranteed restricted solver and general wrapper

`restricted.h` and `guaranteed.h` retain the accepted round-2 algorithms;
only their shared Vertex type is narrowed under the new proved domain.
`Weight` remains checked signed-magnitude 512-bit. There is no Bellman-Ford
or unbounded queue escape hatch after heuristic budgets are exhausted.

For restricted graphs (minimum edge -1, every cycle mean at least 1), the
BCF solver alternates nonnegative Dijkstra with negative batching. All
successful outputs are attainable all-source walks with all edge inequalities
checked; incorrect random classifications can cause only failed attempts.
Dropping below the simple-path lower bound rejects a negative-cycle attempt.
Initial SCC factoring and certified forward/reverse pivot eccentricities
only reduce valid kappa bounds, as in the accepted round-2 proof.

Write L=ceil(log2(max(n,2))), lambda=L+1, N=m+n+1. Classify directional
floor(kappa/4) balls with 320L samples per direction or exact enumeration.
Correct labels ensure each recursive SCC shrinks size*kappa by at least
3/4, except one deterministic initial SCC split; at most 6lambda levels
suffice. Per-depth induced graphs have combined size at most 2N.
For kappa>20L, exact radii are qG+J with q=floor(kappa/(20L)),
Pr[G=g]=2^(-g-1), J uniform 0..q-1. Their conditional hazard is at most
1/q<=40L/kappa, giving at most 80L expected cut arcs along a shortest
nonpositive path over both directions. Radius zero handles smaller kappa.
Reject G>=5L; the tail probability is 2^(-5L), and every accepted radius
is below kappa/4. Fresh buffered OS random words and unbiased integer draws
are charged; no finite-seed randomness assumption or floating rounding.

The full attempt cap is 2^20*N*lambda^3. The conservative unconditional
expected good-prefix work is at most 72000*N*lambda^3<2^18*N*lambda^3,
including classification, SCC/diameter/DAG work and final LazyDijkstra.
Stopping the analysis prefix at the first bad classification/radius avoids
conditioning sparse hitting on acceptance. Markov bounds all-good cap
exhaustion by 1/4. Hoeffding and radius union bounds are together below
1/64 for randomized internal calls (L>=6). Success probability exceeds 1/2;
arbitrary inputs are deterministically capped. The 4Nlambda quick attempt
has a separate cap and cannot reduce fresh full-attempt success probability.

For general weights, `no_negative_oracle` scales by f=4n, repeatedly uses
ceil(residual/unit)+1 restricted instances with unit=floor(B/3)+1, and
shrinks negative magnitude B to at most 3. An original negative simple cycle
would then have total at most -4n but at least -3n, impossible. Clamping
remaining negative arcs to zero and Dijkstra from initial labels -P gives
fD <= d+P <= fD+3(n-1) < f(D+1); exact floor division recovers distances.
Every potential is checked. Phase/retry counts are bounded, and on a graph
without negative cycles the oracle succeeds with probability at least 31/32.

On oracle failure, `feasible_potential_or_cycle` uses q=n^2+1 scaling and
amplified binary search for the minimum uniform shift T eliminating negative
cycles. Upper endpoints retain certified feasible potentials. With constant
probability every decision is right. If an original negative cycle exists,
T>n; at the true threshold some cycle has shifted total <its number of arcs,
so all its reweighted arcs are in [0,n]. Every cycle C in that retained
subgraph satisfies q*w(C)<=(n-T)|C|<0. Extract and explicitly verify its
original sum and simplicity. Failure restarts a bounded trial; either type
of input has constant success probability. All fallback vertices were made
source-reachable by `main`.

Let H=log(2n)+log(2W). The complete fallback expected bound is
O((m+n)log^3(2n)H^2 log^2(H+2)). Original lengths are signed32, so effective
1<=log2(W)<=31 and H=O(log(2n)); this is, for example,
O((m+n)log^7(2n)log W). Scaling, potentials, rejected labels and intermediate
arithmetic remain within the retained checked 512-bit type (the earlier
native64-vertex proof bounded them below 2^320; the current smaller domain
cannot enlarge that bound). Work caps fit unsigned128. Original final
distances fit int64 by the simple-path bound. Adding all preprocessing,
linear capped methods, fixed-phase SCC rescue and radix work preserves the
required expected near-linear guarantee. Randomness affects time only.
