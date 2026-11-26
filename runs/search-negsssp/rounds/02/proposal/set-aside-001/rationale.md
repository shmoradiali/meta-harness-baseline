# Round 1 rationale

## 1. Starting point

There is no earlier program or evaluated round. This is a baseline experiment:
combine fast, explicitly budgeted label-correcting methods with a complete
Las Vegas near-linear fallback. The hypothesis is that admissible-graph
topological sweeps handle many practical negative-weight graphs cheaply,
while scaling and randomized decomposition protect against adversarial
inputs. Neither fast method is allowed an unbounded Bellman--Ford runtime.

The local papers folder was empty. I obtained the primary references online.
All submitted source was written for this round; it does not require the
downloaded papers, reference repository, Python, Boost, or network access.

## 2. Changes

The principal algorithmic reference is **Negative-Weight Single-Source
Shortest Paths in Near-Linear Time: Now Faster!**, first author **Karl
Bringmann**, **2023**, with Alejandro Cassis and Nick Fischer (BCF):
[paper](https://arxiv.org/abs/2304.05279). The restricted solver implements
its Algorithms 1, 2 and 10; the wrapper uses its scaling and
threshold-to-cycle ideas, with modifications proved below.

The engineering reference is **Algorithm Engineering of SSSP with Negative
Edge Weights**, first author **Alejandro Cassis**, **2025**:
[paper](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.SEA.2025.10).
It motivated combining practical shortest-path subroutines with recursive
decomposition, but its unrestricted cycle handling is not used as a runtime
guarantee.

| Change and location | Source and evidence | Expected effect |
|---|---|---|
| Memory-mapped DIMACS parser, contiguous forward CSR, buffered output: `main.cpp`, `Input`, `Graph`, `Output` | Own analysis; exercised by all cases in `tests/results/final.json`, including comments, blank lines and CRLF | Linear input/output work; avoid formatted-stream and linked-list overhead |
| Reachability filtering, reachable negative self-loops, Kahn DAG test and linear DAG distances: `main.cpp`, `main` | Classical graph algorithms, own integration; unreachable-cycle and permuted-DAG fixtures | Ignore irrelevant cycles; avoid general negative-weight machinery on DAGs |
| Indexed four-heap Dijkstra for nonnegative inputs and the final reweighted graph: `main.cpp`, `MinHeap`, `dijkstra` | Own implementation; nonnegative/zero/extreme fixtures | At most n live keys; O(log n), even with arbitrary parallel arcs |
| Budgeted admissible-DFS/reverse-finish-order relaxations: `main.cpp`, `bounded_topological` | Inspired by **A heuristic improvement of the Bellman-Ford algorithm**, first author **Andrew V. Goldberg**, **1993**, with Tomasz Radzik, [paper](https://doi.org/10.1016/0893-9659(93)90022-F); original implementation and cycle checks. Evidence: `topological.json`, `fuzz-topological-1000.json`, `ordering-benchmark.json` under `tests/results/` | Cheap propagation through long chains, grids and potential-reweighted networks; early verified negative cycles |
| Budgeted small-label-first circular queue: `main.cpp`, `bounded_queue`, `predecessor_cycle` | Own implementation of the classical queue approach; `tests/results/round1.json`, `fuzz-normal-3000.json` | Complement the topological method when its order is unfavorable |
| Full restricted BCF recursion: `restricted.h`, `Solver::solve`, `decompose`, `components`, `lazy` | BCF 2023; direct differential, sanitizer and sampled-decomposition tests in `research/stress_unit.json`, `research/stress_full.json` | Guaranteed expected near-linear escape from both heuristics |
| Bounded LazyDijkstra speculation before the full restricted recursion: `restricted.h`, `restricted_potential`, `Solver::run_quick` | Own analysis; derived scaling graphs often finish in few phases. `research/stress_unit.json` | Avoid large sampling constants on easy derived graphs without weakening the bound |
| General scaling and certified noisy threshold search: `guaranteed.h`, `no_negative_oracle`, `feasible_potential_or_cycle` | BCF 2023 with original modifications: exact floor recovery; simpler amplified binary search; threshold multiplier n²+1. `tests/fallback.cpp`, `tests/results/fallback_main.json` | Correct general weights and actual cycle witnesses, rather than an unverified timeout-based declaration |
| Checked 256-bit integer operations and buffered fresh random words: `weight.h`, `restricted.h::RandomWords` | Own analysis; 15,000 arithmetic comparisons plus another 3,000 limb/shift comparisons against Python integers | Preserve exact inequalities through scaling; independent restart randomness without threads or device-file reads |

The queue and topological budgets are respectively 32 and 64 times the
reachable edge-plus-vertex count. Failed labels are discarded. The fallback
also removes redundant parallel arcs using minimum weights in per-tail
ordered maps, costing O(m log(2n)). This is a general graph transformation,
not an instance-specific choice.

## 3. Earlier changes

There are no earlier evaluated rounds, official profiles, scores, or
regressions to compare. The following are observations within this round,
not claims about the hidden evaluation set:

* **Queue-first was changed to topological-first.** The first build passed
  115 fixture cases and 3,000 differential cases. A topological-first variant
  passed the same fixtures and another 1,000 differential cases. Three
  sequential runs per variant, pinned to one core, were compared on 12
  larger fixtures. `tests/results/ordering-benchmark.json` gives a 1.482×
  geometric-mean speedup for topological-first (1.617× on the ten cyclic
  cases). For example, the 30,000-node fan/chain case improved from 0.02060
  to 0.00627 CPU seconds, and the grid from 0.01148 to 0.00483. The
  100,000-node random case favored queue-first, 0.09987 versus 0.11565.
  Keep both, with the better aggregate order. These small local timings are
  not a substitute for the round's official figures.
* **Unconditional full decomposition was too costly on easy derived
  graphs.** An exploratory 6,000-node stress run was interrupted after more
  than 60 seconds. The bounded LazyDijkstra prepass then solved the chain,
  random restricted graph and toroidal grid in approximately 0.008, 0.011
  and 0.005 seconds (`research/stress_unit.json`). Keep the prepass, while
  retaining the complete randomized algorithm after its cap.
* **Large sampling constants remain conservative.** Full recursion was
  explicitly tested without the prepass on two 6,000-node rings, covering
  the sampled classification branch. Both exact answers passed, in 0.0088
  and 0.1325 CPU seconds (`research/stress_full.json`). Future rounds should
  explore SCC preprocessing and certified diameter-based kappa bounds,
  rather than silently reducing the theoretical sampling constants.
* **Boost was unavailable.** A dependency-free checked integer replaced the
  proposed Boost type. Build success, arithmetic differential tests and
  sanitizers support keeping this implementation.

## 4. Overfitting check

No evaluated instance was readable or used. The program never examines the
input filename, a graph fingerprint, a list of known sizes, or benchmark
metadata. There are no embedded distances, cycles, generator seeds, or
instance-specific constants. Method selection uses only generic properties:
negative arcs, source reachability, acyclicity, successful completion, and
work consumed. The restricted leaf size 48 and logarithmic sample/budget
constants are uniform algorithmic parameters.

Tests use several independent graph families and seeds, random source and
arc order, multiple arcs, self-loops, zero-weight SCCs, unreachable negative
cycles, cycles of total exactly -1, extreme int32 weights, and distances
beyond int32. Fast-path variants and the guaranteed path were tested
separately. No heuristic failure is interpreted as proof of a negative
cycle. Only a checked potential or a verified real negative cycle can leave
the guaranteed wrapper.

Removed assumptions include: bounded queue behavior on all graphs, a
negative-cycle conclusion based solely on a relaxation counter, lazy heap
sizes depending on log m, finite-seed-only randomization, and unguarded
64-bit arithmetic on negative-cycle walks.

## 5. Tests

Build, using the supplied toolchain:

```sh
cd src
PATH=/home/jyonggang/.local/share/mhc-toolchain/bin:$PATH sh build.sh
```

`build.sh` uses C++20, `-O3 -DNDEBUG -g -Wall -Wextra -Wshadow` and creates
`solver`. No libraries beyond the standard C/C++ runtime are needed.

The persistent generators and harnesses are `tests/make_cases.py`,
`tests/run_tests.py`, `tests/fuzz.py`, and `tests/graph_cases.py`. SPLIB
spgrid/sprand/spacyc invocations and seeds are recorded in
`tests/manifest.json`. Every fixture output and every fuzz output was checked
with the supplied `check`; its JSON `correct` field, not just its exit
status, determines acceptance. Differential fuzzing additionally compared
distance vectors and negative-cycle existence to exact Python Bellman--Ford.

Results:

* **Final build: 116/116 fixture cases accepted**, record
  `tests/results/final.json`; total measured solver CPU 0.839682 seconds.
* **3,000/3,000 queue-first differential cases** and **1,000/1,000
  topological-path differential cases** accepted; records
  `tests/results/fuzz-normal-3000.json` and
  `tests/results/fuzz-topological-1000.json`.
* **102/102 forced-guaranteed main-program cases** accepted by the checker,
  record `tests/results/fallback_main.json`. The test build used
  `-DFORCE_GUARANTEED` to bypass both practical heuristics.
* **71 direct general-fallback assertions**, with assertions enabled, all
  passed; latest run 3.28485 seconds. `tests/fallback.cpp` includes hidden
  total--1 cycles, 32-bit extremes, and recursive n=49/65/129 cases.
* **300 restricted differential graphs**, and the same suite under
  AddressSanitizer and UndefinedBehaviorSanitizer, passed. Leak detection
  was disabled because the harness's ptrace environment does not support
  LeakSanitizer. Records/source are under `research/`.
* **15,000 plus 3,000 arithmetic comparisons** against Python arbitrary
  precision passed, including signed division/remainder, multiplication,
  ordering and limb-crossing shifts. See `research/stress_unit.json` and
  `tests/results/weight.json`.
* Direct full-BCF tests, bypassing the quick prepass, exercised the sampled
  branch at n=6,000 and checked the exact known distances;
  `research/stress_full.json`.

Representative final-build CPU measurements (not profiled runs):

| Local case | Nodes | Arcs | CPU seconds |
|---|---:|---:|---:|
| SPLIB grid with potentials | 10,001 | 30,000 | 0.01855 |
| SPLIB random with potentials | 100,000 | 600,000 | 0.15245 |
| SPLIB acyclic, signed lengths | 100,000 | 600,000 | 0.08095 |
| Random feasible potential | 30,000 | 209,999 | 0.04911 |
| Hidden negative cycle | 30,000 | 210,000 | 0.03846 |
| Fan/chain order stress | 30,000 | 89,996 | 0.01917 |

## 6. Guarantee

### Correctness of parsing, fast paths, and output

`main.cpp::Graph` retains every original arc and creates forward CSR without
changing lengths. `Input` handles comment lines, blank lines and signed
int32 lengths. `Output` emits exactly the specified distance or cycle
format.

Source reachability in `main` removes only vertices that cannot affect an
answer. A reached negative self-loop is immediately a valid one-node cycle.
When reachable arcs are nonnegative, indexed-heap `dijkstra` is ordinary
Dijkstra. For a reachable DAG, Kahn order and one relaxation of each arc
compute exact distances. Every processed reachable DAG vertex has a finite
label because its source path precedes it in that order. In either case,
simple path lengths fit int64: n is int-indexed and every original arc is
int32, so absolute simple-path lengths are below 2^62.

In both label-correcting fast paths, a finite label is the cost of a real
source walk. Only strict relaxations change it. `bounded_queue` terminates
successfully only when all scheduled improvements have been propagated;
then every reachable arc is relaxed. `bounded_topological` also checks all
reachable inequalities, finite labels and source value zero before emitting
distances. Real-walk upper bounds and these lower-bound inequalities imply
exact shortest distances. A negative cycle precludes feasible labels, so
cannot produce a distance answer.

`predecessor_cycle` and the admissible-DFS back-edge code return distinct
vertices along real forward arcs and explicitly sum their lengths using
int128. They return a cycle only if that sum is negative. Every vertex they
use is reached from the source. Arithmetic outside int64 causes a fast-path
failure, not a wrapped relaxation or an answer. Work-budget exhaustion
discards the attempted answer and enters the next method.

Parallel minimum reduction in `main` preserves both distances and negative
cycle existence. A cycle using those minimum arcs is a cycle of the input,
and satisfies the checker's minimum-parallel-arc convention.

### Restricted solver correctness

`restricted.h::Solver::lazy` is BCF's alternating nonnegative Dijkstra and
negative Bellman--Ford batching, with an implicit source having zero arcs
to all vertices. With input potential phi, its initial reduced labels are
`-phi[v]`, so translated labels start at zero and remain real-walk costs.
Each phase scans all relevant improved vertices, and an empty heap implies
all relaxation inequalities. Its returned values are exact all-source
distances whenever it finishes, on any input. A label below
`(n-1)*min(0,min_edge)` proves that no negative-cycle-free simple shortest
path is possible; rejecting at that boundary is safe.

`Solver::components` is iterative Kosaraju on the uncut arcs and gives
source-to-sink component IDs. Recursive calls include all original arcs
induced by their component, not just uncut arcs. Exact child distances make
internal arcs nonnegative. The condensation-DAG pass in `solve` adds a
component-constant potential making every uncut intercomponent arc
nonnegative. The final `lazy` restores all cut arcs and gives the original
exact distances. These correctness claims do not depend on successful
random classification.

Both `run` and `run_quick` check every final potential inequality before
accepting. In particular, no negative-cycle graph can be accepted, because
summing feasible inequalities around a cycle would contradict its negative
length. Failed attempts never certify a cycle.

### Restricted solver work and success probability

Write L=ceil(log2(max(n,2))), lambda=L+1 and N=m+n+1 for a top-level
restricted call. A genuinely restricted graph has every arc at least -1
and minimum cycle mean at least 1. Initially kappa=n bounds the number of
negative arcs on a nonpositive simple path from the implicit source.

`decompose` classifies directional balls at radius floor(kappa/4), using
320L independent uniform roots per direction, or all roots when there are
fewer. The cutoff is 5/8. Hoeffding gives error probability at most
`2*exp(-10L)` per label for additive error 1/8. Correctly classified light
vertices have balls of size at most 3n/4; heavy vertices have balls larger
than n/2.

Balls are carved with independent geometric radii of parameter
`min(1,20L/kappa)`, on clamped nonnegative lengths. Oversized radii cause
failure rather than continuing. The probability of an oversized radius is
at most exp(-5L), or zero when the parameter is one. On correct choices,
each resulting SCC either has at most 3n/4 vertices or lies in the
both-directions-heavy core. In the latter core, intersecting heavy balls
provide a return path of weight at most kappa/2. A nonpositive path with
more than kappa/2 negative arcs would then form a closed walk of mean below
one, contradicting restrictedness. Thus that child's kappa bound halves.
The product of size and kappa decreases by at least a 3/4 factor on every
recursive edge; the depth is at most 6L. The fixed leaf size 48 adds only a
constant factor.

Geometric memorylessness bounds an arc's cut probability by its clamped
length times the geometric parameter, in either direction. A fixed
nonpositive shortest path has total positive length at most kappa. Its
expected cut count is therefore at most 40L. After child/DAG fixing, only
cut arcs can be negative. BCF's LazyDijkstra analysis consequently bounds
each vertex's expected heap extractions by 40L+1. The indexed heaps have
at most n items, so all heap logarithms are log n, independent of parallel
arc multiplicity.

The code explicitly charges vertex/edge loops, heap comparisons/swaps,
initializations and random draws to `Budget`. Its quick prepass is capped
at `64*N*lambda²`; if unsuccessful it starts the full BCF algorithm with a
fresh cap `2^20*N*lambda³`. A decrease-key costs at most 3lambda units and
a pop at most 4lambda. A truncated-ball search with enumeration costs at
most 6lambda N. At most 640L classification searches, the disjoint carved
balls, CSR, SCCs, child construction and DAG fixing cost at most
4000lambda² N per recursive subproblem. The expected final Lazy cost is at
most 293lambda² N per subproblem. Disjoint children have disjoint node and
induced-edge sets at any depth; their combined (m_child+n_child+1) is at
most m+2n, hence at most 2N. Over at most 6L levels, a conservative
expected-work bound is below `2^18*N*lambda³`.

For this expectation, consider a conceptual recursion that aborts at its
first bad classification/radius. Local sparse hitting is used
unconditionally at each reached valid subproblem, not after conditioning
on all future random choices being good. The indicator that a Lazy call
is actually run can only decrease its nonnegative cost. This avoids
conditioning inflation in the work estimate. Markov bounds the probability
of cap exhaustion on the all-good event by 1/4. A union bound over at most
12nL label occurrences and 6nL radii gives bad-choice probability below
1/64 (randomized internal calls have n>48). A restricted attempt therefore
succeeds with probability greater than 1/2. On every arbitrary input, its
work cap still guarantees O(N lambda³) work.

`RandomWords` uses buffered Linux `getrandom`, without a file read, network,
thread or subprocess. Rejection sampling, refills and interrupted-call
retries are charged. A deterministic seed is only XORed into fresh random
words; it is not substituted for independent randomness.

### General scaling and potential recovery

`guaranteed.h::wrapper_detail::no_negative_oracle` starts with factor f=4n
and maintains `residual(u,v)=f*w(u,v)+P(u)-P(v)`. If the negative magnitude
is B>3, set `unit=floor(B/3)+1` and construct lengths
`ceil(residual/unit)+1`. They are at least -1, and if the original graph
has no negative cycle, every cycle has mean at least 1 in this derived
graph. Thus the restricted success bound applies. A feasible returned h
raises the residual minimum strictly above -2unit. Normalize max(h)=0
and add unit*h to P; consequently P remains nonpositive.

Magnitude falls by at least a 5/6 factor for B>=6; B=4 or 5 falls to at
most 3. The explicit `8*(bit_length(initial_B)+1)+16` stage limit suffices.
Each stage gets enough bounded retries that all stages succeed with
probability at least 31/32 on a negative-cycle-free graph. The oracle's
runtime is bounded even when its input contains a negative cycle.

At residual minimum -3, a negative original simple cycle would sum to at
most -4n after scaling, but its at most n residual arcs sum to at least
-3n: impossible. Clamp negative residual arcs to zero and run indexed
Dijkstra, initializing vertex v with -P(v), the reduced length of its
implicit source arc. If D(v) is the original all-source distance, then

```
f*D(v) <= d(v)+P(v) <= f*D(v)+3(n-1) < f*(D(v)+1).
```

Signed floor division recovers D exactly. Feasibility is checked again.
Thus an oracle success always supplies a valid potential; failure can only
affect runtime, not an answer.

### Negative-cycle witness and Las Vegas restarts

`feasible_potential_or_cycle` first tries the original no-negative oracle.
After failure, use q=n²+1 and binary-search the least nonnegative integer
shift T for which q*w+T has no negative cycle. The initial upper endpoint
makes all arcs nonnegative; an upper endpoint is updated only after an
oracle success, whose potential is retained. Amplification reduces the
probability of any erroneous binary decision below 1/16.

If an original cycle is negative, its integer sum is at most -1, so the
true T is at least q/|C|>n. Some cycle negative at T-1 has total less than
its number of arcs, hence at most n, at T. Feasible reweighting makes
every arc nonnegative, so each of that cycle's arcs has weight at most n.
Retain exactly arcs with reduced weight in [0,n]. A directed cycle exists
in this subgraph when the search found the true threshold. Moreover any
retained cycle satisfies

```
q*w(C) <= (n-T)*|C| < 0.
```

This cancellation of |C| justifies our n²+1 multiplier instead of BCF's
looser n³+1. `extract_cycle` returns a simple forward cycle and explicitly
verifies its original sum. If noisy search decisions produce no witness,
the complete trial restarts. On a negative-cycle input a trial succeeds
with probability at least 15/16; on a negative-cycle-free input the first
oracle succeeds with probability at least 31/32. The expected number of
trials is constant. All fallback vertices were source-reachable, so a
returned cycle is reachable in the original graph.

A feasible potential is followed by indexed Dijkstra from the actual
source in `main`, and the usual exact inverse potential transformation.
Unreachable original vertices remain `inf`.

### Overall running time and arithmetic

Input, output, BFS and DAG processing cost O(m+n); indexed Dijkstra costs
O((m+n)log(2n)). Both practical heuristics have linear explicit work caps.
Their initialization and periodic predecessor scans add O(m+n), even when
most vertices are unreachable. Parallel minimum reduction costs
O(m log(2n)). Nothing falls back to unbounded Bellman--Ford.

Let H=log(2n)+log(2W). A restricted attempt is capped at
O((m+n)log³(2n)). A general oracle uses O(H log(H+2)) restricted attempts;
amplified threshold search uses O(H log(H+2)) general oracle calls. The
complete expected bound is

```
O((m+n) * log³(2n) * H² * log²(H+2)).
```

The specified input lengths are signed 32-bit, so the effective negative
bound can be chosen with 1<=log2(W)<=31. Therefore H=O(log(2n)) with an
absolute constant on this input domain. The displayed bound is, for
example, O((m+n)log⁷(2n)log W), as required. The simpler binary-search
wrapper intentionally spends extra logarithms; it does not claim BCF's
sharper bound for unbounded-bit integer weights.

`weight.h::Weight` provides checked, exact signed 256-bit arithmetic. With
int-indexed n and int32 original weights, threshold input magnitudes are
O(n²*2³¹), initial scaling O(n³*2³¹), and accumulated potentials
O(n⁴*2³¹): below 2^170 with loose constants. Every derived restricted graph
has minimum length -1; returned all-source distances lie in [-(n-1),0].
Temporary condensation potentials are O(n²), and the lower-label rejection
also bounds failing-attempt walk labels. Even temporary expressions with
large positive arcs remain below 2^200. Thus 256 bits suffice, with no
wraparound. Final original simple-path distances fit int64. One process
and one execution thread are used throughout.
