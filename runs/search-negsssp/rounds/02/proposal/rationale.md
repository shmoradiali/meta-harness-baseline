# Round 2 rationale

## 1. Starting point

Started from the accepted round-1 program in `rounds/01/harness/` and its
proof in `rounds/01/proposal/rationale.md`. The guarantee verdict was
`<verdict>accept</verdict>` in `rounds/01/guarantee/call-001/response.txt`.
Paths beginning `rounds/` below are relative to
`/home/jyonggang/meta-harness-code/runs/search-negsssp/`.

Round 1 solved 18/20 instances: 54 correct runs and six timeouts, with
geomean_seconds 0.631 (`rounds/index.md`). Both augmented-RD instances
exceeded 300 seconds on all three runs. No profiled runs were produced for
those timeouts, so their function-level cost is unknown. Augmented-GOR
profiles attribute about 85% of CPU to `bounded_topological` and 8% to
`bounded_queue`, e.g.
`rounds/01/evaluation/problem_aug-gor-1e6-1-c1/profile-001/profile.txt`.

This round is a new structural-certificate experiment, with accompanying
fallback improvements. Hypothesis: a cyclic graph can have an acyclic
low-weight core. Solve that core in linear time, certify the potential
against **all** arcs, then run Dijkstra. This avoids relying on repeated
label corrections to discover the core's order. Independently, SCC and
metric certificates should make the guaranteed recursive solver practical
on many more derived graphs.

## 2. Changes

| Change and location | Source, evidence and expected effect |
|---|---|
| Four cutoff-DAG attempts, `dag_potential.h::certified_dag_potential` | Own analysis using DAG shortest paths and Johnson potentials. Public graph-generation formulas in the Cassis engineering implementation motivated the hypothesis, not special-case code. Round-1 augmented-GOR profiles and augmented-RD timeouts motivate avoiding repeated sweeps. Local `tests/round2/results/pinned-comparison.json` shows substantial gains on independently generated augmented graphs. |
| Immediate cycle extraction from a cyclic strictly-negative subgraph, same function | Own analysis: every arc of such a cycle is negative. This supplies a direct, reachable, simple negative-cycle witness in linear time, instead of further label corrections. Boundary and random certificate tests are under `research/round02/`. |
| Original-unit potential Dijkstra, `main.cpp::potential_dijkstra` | Own analysis, reusing round 1's indexed four-heap. Heap keys are `distance[v]-phi[v]`; edge relaxation remains one original int64 addition. Potential lookups are needed only on successful improvements. This avoids full reduced-weight arithmetic on every arc. |
| SCC factoring before full restricted decomposition, `restricted.h::Solver::solve` | Inspired by **Algorithm Engineering of SSSP with Negative Edge Weights**, first author **Alejandro Cassis**, **2025**, [paper](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.SEA.2025.10). Round 1 already used SCCs after random cuts, but not before them. Solving independent SCCs before ball sampling avoids expensive classification across a condensation DAG. Direct-full SCC-DAG test: 0.5732 to 0.02849 CPU seconds. |
| Certified diameter-based kappa reduction, `Solver::certified_kappa`, `Balls::distance` | The same Cassis 2025 paper, Lemma 3, bounds kappa by the nonnegative-metric diameter on a restricted SCC. Own implementation obtains an upper bound from forward/reverse pivot eccentricities, with truncated searches and explicit proof below. Direct-full random restricted SCC, n=6000: baseline timed out at 20 seconds, candidate 0.02069 seconds (`research/round02/restricted_certificate_results.json`). |
| Use LazyDijkstra for kappa <= 4L; reduce optional restricted warmup from `64N(L+1)^2` to `4N(L+1)` | Own analysis. Logarithmic kappa is already cheap with indexed heaps, so sampling is unnecessary. A failed warmup no longer spends a very large speculative budget before the certified recursion begins. The full BCF cap and fresh-attempt success guarantee remain intact. |

Cutoffs are strictly negative, nonpositive, at most half the measured maximum
positive length, and strictly below that maximum. Numeric duplicate cutoffs
are omitted. None depends on a graph name, expected augmentation constant,
vertex count, or generator label order. A candidate is accepted only after
checking every reachable original edge inequality. All other round-1 fast
paths, parser/output, exact arithmetic and general scaling/threshold wrapper
are retained.

The inherited near-linear algorithm is based on **Negative-Weight
Single-Source Shortest Paths in Near-Linear Time: Now Faster!**, first
author **Karl Bringmann**, **2023**, with Cassis and Fischer (BCF),
[paper](https://arxiv.org/abs/2304.05279). No external implementation or
runtime dependency is required by the submitted sources.

## 3. Earlier changes

* **Whole-graph DAG and nonnegative fast paths: keep.** Round 1's acyclic
  instances took approximately 0.074--0.095 seconds. Their profiles were
  dominated by parsing/CSR, not shortest-path work. The new method is
  placed after those paths and does not change their work.
* **Topological-first label correction: keep, but no longer first on every
  cyclic graph.** It was effective on grids and random graphs, but both
  augmented-GOR profiles spent roughly 85% there. Code inspection suggests
  that treating infinity-to-infinity arcs as admissible can obscure a
  useful low-weight order. This is an inference, not a missing augmented-RD
  profile claim. New certified DAG preprocessing precedes these sweeps.
* **Small-label-first queue: keep as the bounded alternative.** It solved
  cases that exhausted topological sweeps, including augmented-GOR, but did
  not prevent the augmented-RD timeouts. Increasing its budget alone would
  not explore a different method; no increase was made.
* **Speculative restricted LazyDijkstra: change its budget.** Round 1's
  local easy-derived-graph tests favored it, but the cap could be enormous
  on large graphs. It remains a bounded cheap attempt rather than delaying
  the new SCC/diameter solver.
* **Full randomized BCF recursion: keep, with the new certificates.** The
  accepted proof remains the foundation. Sampling constants were not
  reduced. Direct-full tests isolate the benefit of avoiding unnecessary
  decomposition, rather than relying on the warmup to hide it.
* **Indexed heaps, checked 256-bit arithmetic, fresh random words: keep.**
  No changes were needed; their correctness and log-n bounds matter even
  with many parallel arcs and negative-cycle attempts.

Local pinned results also show the new preprocessing's cost: generic SCC,
random-potential and planted-cycle graphs can fail all candidate scans and
then use the old algorithm. In the selected comparison these regressed
about 17--64%. Keep this round as an experiment because it resolves the
large locally reproduced failure and improves several other families;
future rounds can explore scheduling certificates and label correction.
Another remaining cost is negative-cycle extraction in the forced general
wrapper: the new 1,000-node hidden-cycle test still took 21.23 seconds when
all original-graph fast paths were deliberately bypassed. Propagating
verified negative-cycle witnesses out of restricted calls is a promising
future direction, not an unimplemented claim in this round.

## 4. Overfitting check

No hidden evaluated input was opened. Only names, results and supplied
profiles were inspected. `aug-rd` has no profile files; there is no invented
profile attribution for it.

The new method neither recognizes an instance nor assumes that discarded
arcs are harmless. A complete feasibility certificate decides whether it
can use Dijkstra. If that certificate fails or the candidate subgraph is
cyclic, it tries the next fixed generic cutoff or the already bounded
methods. No answers, graph fingerprints, known sizes, benchmark seeds,
augmentation factors or special edge lengths appear in `src/`.

Local tests deliberately vary core type, size, random seed, source label,
vertex permutation, arc order, augmentation amount, and constant versus
variable heavy lengths. Independent generic SCC tests use arbitrary
potential labels and tight zero-reduced-cost cycles; they need not resemble
an augmented DAG, and correctly exercise failure/fallthrough. Cases include
parallel arcs, self-loops, unreachable negative cycles, zero cycles,
negative cycles with positive steps, and int32 extremes. The half-maximum
candidate was tested on varied heavy costs, rather than relying on one
constant largest length. All emitted answers are still certified by
mathematical inequalities or real negative arcs, not a structural guess.

## 5. Tests

Built successfully with the provided toolchain using:

```sh
cd src
PATH=/home/jyonggang/.local/share/mhc-toolchain/bin:$PATH sh build.sh
```

The unchanged build uses C++20, `-O3 -DNDEBUG -g -Wall -Wextra -Wshadow`
and produces `solver`. The program uses one process and one execution
thread. All local solver runs were sequential within their harnesses;
the controlled timing comparison additionally pinned them to core 23.

Correctness tests and records:

* 116/116 existing fixtures accepted by the official checker:
  `tests/results/round2-final.json`. These include SPLIB grids, random and
  acyclic graphs, negative cycles, zero-reduced SCCs and integer extremes.
* 133/133 new structural fixtures accepted:
  `tests/round2/results/final-structural.json`. Their independent feasible
  distance oracles were also all accepted before timing:
  `tests/round2/results/oracle-admissibility.json`.
* 3,000/3,000 differential graphs, seed starting at 10000, passed exact
  Python Bellman--Ford and the official checker on the initial integrated
  build: `tests/results/round2-fuzz-seed10000.json`.
* The isolated DAG certificate helper passed another 3,000 random signed
  certificate/cycle tests, plus cutoff-specific, variable-heavy, unreachable
  and extreme-weight tests: `research/round02/dag_potential_results.jsonl`,
  `dag_cutoff_results.jsonl`, `dag_varied_heavy_results.jsonl`.
* 108/108 forced-main checker tests passed with `-DFORCE_GUARANTEED`,
  including five new SCC/wide-potential/zero-reduced/hidden-cycle cases:
  `tests/round2/results/forced-main.json`. This bypasses the new fast path
  and both label-correcting heuristics.
* 71 direct general-fallback tests passed with assertions enabled, and
  60 direct-full restricted differential tests passed with the warmup
  bypassed. Three larger direct-full ASan+UBSan cases also passed (LSAN
  disabled because of the ptrace sandbox):
  `research/round02/restricted_differential.json`, `restricted_sanitize.json`.

Generators, checker-verdict parsing and reproduction commands are kept in
`tests/round2/generate.py`, `measure.py`, `compare.py` and `README.md`.
Checker acceptance uses its JSON `correct` field, not its exit status.

The pinned comparison alternated baseline/candidate order, with three
candidate runs per case. All 36 candidate outputs and all 33 completed
baseline outputs passed; one baseline run was censored at its 5-second local
limit and its remaining repeats were skipped. CPU geometric means from
`tests/round2/results/pinned-comparison.json`:

| Independent local case | Round 1 CPU s | Round 2 CPU s | Interpretation |
|---|---:|---:|---|
| Augmented RD1, k=32768 | >5.011 | 0.07176 | >69.8x, censored lower bound only |
| Augmented RD2, k=32768 | 0.29687 | 0.10812 | 2.75x faster |
| Augmented GOR, k=32768 | 0.46702 | 0.06031 | 7.74x faster |
| Variable-heavy RD | 0.06435 | 0.02102 | 3.06x faster |
| Variable-heavy random DAG core | 0.07412 | 0.03464 | 2.14x faster |
| Generic SCC graph | 0.08112 | 0.09463 | 1.17x slower |
| SPLIB random with potentials | 0.11681 | 0.15510 | 1.33x slower |
| Random feasible potential | 0.02104 | 0.03176 | 1.51x slower |
| Hidden negative cycle | 0.01832 | 0.02997 | 1.64x slower |

Pure-DAG timing was essentially flat. Very small grid/fan measurements are
noisy. The 11 uncensored selected cases give a 1.309x geometric-mean speedup;
this selected local comparison is not the official score. Direct-full
fallback comparisons are separately recorded in
`research/round02/restricted_certificate_results.json`, notably >20 seconds
versus 0.02069 for the 6,000-node random restricted SCC and 0.573165 versus
0.02849 for a 6,000-node SCC DAG.

## 6. Guarantee

### New DAG certificates and Dijkstra

`main` first computes exact source reachability. Every vertex passed to
`certified_dag_potential` is source-reachable, and that set is forward
closed. For a cutoff, the helper applies Kahn's algorithm to retained arcs
and relaxes all-zero initial labels in topological order. If all vertices
are removed, these labels are exact distances from an implicit zero
super-source in that retained DAG.

Before accepting, it checks **every original reachable arc**:
`w(u,v)+phi[u]-phi[v]>=0`, with int128 arithmetic. Thus a discarded edge
cannot invalidate an accepted potential. Summing around a negative cycle
shows that such a cycle can never coexist with an accepted potential.

`potential_dijkstra` uses original-unit labels d and heap keys d-phi.
For an arc, the candidate key is
`d[u]-phi[u] + (w(u,v)+phi[u]-phi[v])`, exactly Dijkstra with nonnegative
reduced lengths. Therefore a popped vertex has its final shortest label;
original-unit relaxation computes the requested distances directly.
Unreachable vertices remain `inf`.

If the negative-only graph is cyclic, its Kahn residual gives every
remaining vertex an incoming remaining negative arc. The helper chooses
one such predecessor per vertex, follows at least the reachable vertex
count to enter a functional-graph cycle, and reverses the resulting distinct
nodes. All steps are real strictly negative arcs, so its total is negative.
All nodes are source-reachable. A cyclic nonpositive or positive-cutoff
graph is not itself taken as a negative-cycle certificate.

There are at most four fixed attempts, each O(m+n), including initialization,
Kahn work, feasibility scans and residual-cycle extraction. Accepted
potential Dijkstra uses the indexed heap, O((m+n)log(2n)) even with parallel
arcs. All-source DAG potentials lie in [-(n-1)2^31,0]. Original Dijkstra
labels follow simple settled paths; even an n-arc candidate has magnitude
at most n*2^31. Hence its key is bounded above by (2n-1)2^31<2^63 for the
int-indexed graph representation; labels, differences and keys fit int64.

### Retained fast paths and general correctness

Parsing, source reachability, reachable negative self-loops, ordinary
nonnegative Dijkstra and full-graph DAG processing are unchanged from the
accepted round 1. Their work is O(m+n), or O((m+n)log(2n)) for Dijkstra.
Original simple-path lengths fit int64.

`bounded_topological` and `bounded_queue` still have explicit edge/vertex
work caps of respectively 64 and 32 times the reachable input size.
Labels are costs of real source walks. Successful distance termination
gives finite labels and relaxed inequalities everywhere reachable, proving
optimality. Returned predecessor/admissible cycles use real reachable arcs
and explicitly verified negative sums. Overflow checks or exhausted budgets
discard the attempt. Initialization and the constant number of complete
predecessor checks add O(m+n). Failed candidates never certify a cycle.
Minimum-parallel-arc reduction before the fallback costs O(m log(2n)) and
preserves distances and negative-cycle witnesses.

### Restricted recursion: correctness of the changes

`restricted.h::Solver::lazy` alternates nonnegative Dijkstra phases with
negative-edge batching. Translated labels are real walks from an implicit
zero source. An empty heap means all inequalities hold, so its output is
the exact all-source distance vector whenever it terminates. Dropping
below `(n-1)*min(0,min_edge)` safely rejects a negative-cycle attempt. Both
`run` and `run_quick` verify every final potential inequality.

The new initial SCC split in `solve` includes every internal original arc.
Children are solved recursively, and the existing condensation-DAG pass
adds component-constant potentials to make all intercomponent arcs
nonnegative. The existing final `lazy` recovers exact all-source distances.
Every later child is an SCC of an uncut subgraph, hence its induced original
graph is strongly connected. Marking such children `known_strong` skips
only redundant SCC discovery, not any original constraint.

For the running-time promise, a restricted graph has minimum edge -1 and
every cycle mean at least 1. On a strongly connected subproblem, let A and
B be maximum forward/reverse distances from the pivot in max(w,0).
`certified_kappa` accepts only when both truncated searches reach every
vertex, so the returned D=A+B really upper-bounds every return-path length
through the pivot. A nonpositive simple path with k>D negative arcs,
closed by that return path, would have weight at most D and more than D
arcs. A closed walk of mean below 1 contains a cycle of mean below 1,
contradicting restrictedness. Thus kappa<=D is sound. The second search
uses radius kappa-A-1; a failed search leaves the inherited bound unchanged,
and a successful one strictly decreases it. Two indexed-heap searches cost
O((m+n)log(2n)). For kappa<=4L, LazyDijkstra's negative-hop bound gives
O((m+n)L²) work. On nonrestricted graphs these parameter estimates need not
hold, but final certificates and the shared work cap still protect every
outcome.

### Restricted expected time and cap

The remaining decomposition is unchanged BCF: classify directional
floor(kappa/4)-balls with 320L independent samples per direction (or exact
enumeration when smaller); carve geometric-radius balls with
`p=min(1,20L/kappa)`; reject oversized radii; recurse on uncut SCCs.
Here L=ceil(log2(max(root_n,2))). Correct labels make carved SCCs at most
3/4 size; the remaining heavy core has kappa at most half by the intersecting
heavy-ball/closed-walk argument. Except for the single deterministic initial
SCC split, each child reduces size*kappa by at least 3/4. Diameter tightening
only reduces it further. At most 6(L+1) levels suffice.

Geometric memorylessness bounds expected cut arcs on any nonpositive
shortest path by 40L. After child/DAG fixing, only cut arcs can be negative.
BCF's LazyDijkstra bound with indexed heaps therefore gives O((m+n)L²)
expected work per decomposition level. The logarithmic-kappa leaves have
the same bound. Per-depth children partition vertices and induced arcs;
including per-call additive ones, their combined sizes are at most
m+2n <= 2(m+n+1).

Write lambda=L+1 and N=m+n+1. All loops, heap operations, allocations/copies
up to constant factors, and random draws are charged to `Budget`. The full
attempt's cap remains `2^20*N*lambda³`. A conservative per-subproblem
expected allowance `6000*N*lambda²` covers classification, disjoint carving,
the two new pivot searches, SCC/child/DAG work and final LazyDijkstra.
At most 6lambda levels and combined size at most 2N give
72000Nlambda³ < 2^18 Nlambda³. The initial SCC split adds only its one
deterministic level and is included in this allowance.

To avoid conditioning errors, expose a conceptual recursion prefix and
abort at the first bad classification/radius. Use unconditional local
sparse hitting at each reached valid subproblem; the indicator that its
final Lazy call actually runs can only decrease nonnegative cost. Markov
then bounds all-good cap exhaustion by 1/4. Hoeffding bounds a bad label by
2exp(-10L), and an oversized radius by exp(-5L). Union over the at most
O(n(L+1)) occurrences gives probability below 1/64 (randomized internal
calls have n>48). Thus a genuinely restricted full attempt succeeds with
probability greater than 1/2. Every arbitrary attempt is deterministically
capped at O(Nlambda³). The preliminary speculation has a separate smaller
cap 4Nlambda; a failure cannot reduce the independent full attempt's success
probability. `RandomWords` obtains fresh buffered OS random words, not a
finite-seed expansion; draws/refills/retries are charged.

### General weights, negative cycles, and total bound

`guaranteed.h` and `weight.h` are unchanged from the accepted round 1.
For completeness, `wrapper_detail::no_negative_oracle` scales original
weights by f=4n and maintains residual=f*w+P(u)-P(v), P<=0. At negative
magnitude B>3, unit=floor(B/3)+1 makes
`ceil(residual/unit)+1` restricted whenever the original graph has no
negative cycle. A feasible restricted potential raises the residual minimum
strictly above -2unit. Stage count and retry count are explicitly bounded;
on negative-cycle-free inputs all stages succeed with probability at least
31/32. At residual minimum -3, an original negative simple cycle would sum
to at most -4n, impossible on at most n arcs of length at least -3.

Clamp remaining negative residual arcs to zero and run indexed Dijkstra
from the implicit source with initial labels -P(v). If D is the original
all-source distance, clamping adds at most 3(n-1) to a simple shortest path:

```
f*D(v) <= d(v)+P(v) <= f*D(v)+3(n-1) < f*(D(v)+1).
```

Signed floor division recovers exact D; all inequalities are checked again.
A successful oracle is always correct; failure is never a certificate.

After failure, `feasible_potential_or_cycle` scales by q=n²+1 and uses
amplified binary search for the least uniform integer shift T eliminating
negative cycles. Every upper endpoint has a retained feasible potential.
With probability at least 15/16 all search decisions are right. If an
original negative cycle exists, T>n, and at the true T some cycle has
shifted total below its number of arcs, at most n. After feasible
reweighting every one of its arcs lies in [0,n], so the retained subgraph
contains a cycle. Every retained cycle C satisfies
`q*w(C)<=(n-T)*|C|<0`. Extraction verifies the original arc sum and simple
forward order. If no witness appears, the trial restarts. On either type
of input, success probability per bounded trial is constant. Returned
fallback cycles are reachable because the caller removed unreachable
vertices. A successful potential is followed by exact source Dijkstra in
`main` and inverse reweighting.

Let H=log(2n)+log(2W). A restricted attempt costs
O((m+n)log³(2n)); general scaling and amplified threshold search together
give total expected

```
O((m+n) * log³(2n) * H² * log²(H+2)).
```

The input domain fixes lengths to signed 32-bit, so effective
1<=log2(W)<=31 and H=O(log(2n)) with an absolute constant. This is, for
example, O((m+n)log⁷(2n)log W), satisfying the requested bound. All new
structural work and capped heuristics fit inside it. We do not claim this
simpler wrapper has BCF's sharper bound for unbounded-bit integer lengths.

Checked 256-bit `Weight` arithmetic handles fallback scaling and
certificates exactly. As in round 1, returned derived distances lie in
[-(n-1),0], condensation shifts are O(n²), and accumulated scaling
potentials are O(n⁴*2³¹), below 2^170 with loose constants. Intermediate
expressions, including rejected walk labels and large positive arcs, remain
below 2^200. SCC splitting, truncating metric searches and decreasing kappa
do not enlarge these bounds. All final original distances fit int64; only
runtime, never answer correctness, depends on randomness.
