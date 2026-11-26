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

The reviewer first found an inherited correctness defect: the parser narrowed
the declared vertex count to signed `int`. For `p sp 4294967297 0` and
`n 1 s`, it incorrectly emitted only the source value. The first correction
widened internal graph types and arithmetic but still parsed external
counts/labels into uint64. A second review correctly rejected that new
undeclared bound: a graph with 18446744073709551616 declared vertices and
the source's negative self-loop needs only the answer `negative-cycle 1`.

The current correction uses arbitrary-precision `Natural` for **all external
counts and labels**, including comparisons and output-gap counters. Native
indices refer only to stored, range-checked internal vertices. Sparse inputs
retain arc endpoints and the source without allocating by declared size.
Tests now include the exact second counterexample and labels far beyond
64, 128 and 512 bits. This is a correctness/guarantee revision of the same
round-2 experiment, not a new benchmark round.

## 2. Changes

| Change and location | Source, evidence and expected effect |
|---|---|
| Four cutoff-DAG attempts, `dag_potential.h::certified_dag_potential` | Own analysis using DAG shortest paths and Johnson potentials. Public graph-generation formulas in the Cassis engineering implementation motivated the hypothesis, not special-case code. Round-1 augmented-GOR profiles and augmented-RD timeouts motivate avoiding repeated sweeps. Local `tests/round2/results/pinned-comparison.json` shows substantial gains on independently generated augmented graphs. |
| Immediate cycle extraction from a cyclic strictly-negative subgraph, same function | Own analysis: every arc of such a cycle is negative. This supplies a direct, reachable, simple negative-cycle witness in linear time, instead of further label corrections. Boundary and random certificate tests are under `research/round02/`. |
| Original-unit potential Dijkstra, `main.cpp::potential_dijkstra` | Own analysis, reusing round 1's indexed four-heap. Heap keys are `distance[v]-phi[v]`; edge relaxation remains one original-unit signed-128 addition. Potential lookups are needed only on successful improvements. This avoids full reduced-weight arithmetic on every arc. |
| SCC factoring before full restricted decomposition, `restricted.h::Solver::solve` | Inspired by **Algorithm Engineering of SSSP with Negative Edge Weights**, first author **Alejandro Cassis**, **2025**, [paper](https://drops.dagstuhl.de/entities/document/10.4230/LIPIcs.SEA.2025.10). Round 1 already used SCCs after random cuts, but not before them. Solving independent SCCs before ball sampling avoids expensive classification across a condensation DAG. Direct-full SCC-DAG test: 0.5732 to 0.02849 CPU seconds. |
| Certified diameter-based kappa reduction, `Solver::certified_kappa`, `Balls::distance` | The same Cassis 2025 paper, Lemma 3, bounds kappa by the nonnegative-metric diameter on a restricted SCC. Own implementation obtains an upper bound from forward/reverse pivot eccentricities, with truncated searches and explicit proof below. Direct-full random restricted SCC, n=6000: baseline timed out at 20 seconds, candidate 0.02069 seconds (`research/round02/restricted_certificate_results.json`). |
| Use LazyDijkstra for kappa <= 4L; reduce optional restricted warmup from `64N(L+1)^2` to `4N(L+1)` | Own analysis. Logarithmic kappa is already cheap with indexed heaps, so sampling is unnecessary. A failed warmup no longer spends a very large speculative budget before the certified recursion begins. The full BCF cap and fresh-attempt success guarantee remain intact. |
| Wide stored-graph types throughout `graph_types.h`, `main.cpp`, `dag_potential.h`, `restricted.h`, `guaranteed.h` | Own analysis responding to the first review. Stored counts, vertex/edge indices, SCC IDs, parents, heap positions, radii and kappa use native 64-bit unsigned types with `NO_VERTEX` sentinels. Budget products widen to unsigned 128-bit before arithmetic, and heap child arithmetic is guarded. These bounds apply only to the allocated internal representation, not declared external counts. |
| Arbitrary external integers, `natural.h`; `main.cpp::Input::natural`, `Graph`, `Output` | Own analysis responding to the second review. Variable-length limbs parse, compare, add/subtract and print every external count/label exactly, with an inline small-value fast path. There is no fixed 64/128/512-bit external limit. Arc lengths retain a separate checked signed-32 parser. Expected cost is polylogarithmic bit work per external scalar; ordinary labels need no limb allocation. Evidence: `research/round02/natural_results.json`, `tests/arbitrary/results/regress.json`. |
| Sparse active-vertex storage and full streamed output, `main.cpp::Graph`, `Output::distances`, `Output::infinities` | Own analysis. An ordered map keyed by `Natural` interns endpoints into native ranks; `StoredRaw` never holds external labels. Sorted keys and a native remap restore distance order/cycle labels. Omitted vertices are isolated. Gap counts also use `Natural`, and cycles print decimal arbitrary labels directly, never through `Cost`. Fixed-size `inf` blocks avoid allocating per declared vertex. Density and reserve hints use exact/guarded comparisons, not truncation or instance recognition. Evidence: `tests/arbitrary/results/regress.json`, `tests/wide/results/arbitrary-final-wide.json`. |
| Signed-128 fast labels and checked 512-bit fallback arithmetic, `graph_types.h`, `weight.h` | Own analysis: simple paths on native-64 vertex sets need up to 95 magnitude bits, and the threshold wrapper can exceed 256 bits. Eight 64-bit limbs cover all derived quantities with checked operations. Expected cost is more arithmetic/storage per processed vertex; correctness no longer depends on a signed-32 vertex limit. Evidence: `research/round02/weight512_results.json` and `wide_fallback.cpp`. |
| Exact integer block-geometric radii, `restricted.h::Solver::sample_radius` | Own adaptation of BCF's sparse-hitting argument. Wide kappa makes floating-point inverse-CDF sampling unsuitable. The integer sampler has a proved hazard bound and tail cutoff, using fresh random words and unbiased integer offsets. The expected cut bound increases conservatively to 80L, still inside the existing full work cap. Evidence: `research/round02/restricted_wide_sampled.json`; proof below and in `wide_guarantee_notes.md`. |

Cutoffs are strictly negative, nonpositive, at most half the measured maximum
positive length, and strictly below that maximum. Numeric duplicate cutoffs
are omitted. None depends on a graph name, expected augmentation constant,
vertex count, or generator label order. A candidate is accepted only after
checking every reachable original edge inequality. The other round-1 fast
paths and general scaling/threshold algorithm are retained; their types,
parser/output and arithmetic widths have been revised as listed above.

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
* **Indexed heaps and fresh random words: keep, with wide indices and exact
  integer radius sampling.** Their correctness and log-n bounds matter even
  with many parallel arcs and negative-cycle attempts. **Arithmetic: widen
  from checked 256 to checked 512 bits**, because the earlier scalar bounds
  assumed signed-32 vertex counts. Fast labels also widen from 64 to 128
  bits. The second correction additionally removes the external uint64
  assumption using `Natural`; only proved internal ranks stay native.

The following local pinned results predate the reviewer's wide-index
revision; they measure the structural experiment, not the final widened
binary. They also show the new preprocessing's cost: generic SCC,
random-potential and planted-cycle graphs can fail all candidate scans and
then use the old algorithm. In the selected comparison these regressed
about 17--64%. Keep this round as an experiment because it resolves the
large locally reproduced failure and improves several other families;
future rounds can explore scheduling certificates and label correction.
Another remaining cost is negative-cycle extraction in the forced general
wrapper: the new 1,000-node hidden-cycle test took 21.23 seconds before the
first wide revision (34.44 seconds on that historical widened build) when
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

The review revisions remove both the inherited signed-32 assumption and
the subsequent uint64 external limit. The density test selects only a representation: it never
changes an answer, algorithmic parameter or certificate. Missing external
labels are provably isolated, not presumed unreachable because of size.
Regression cases include counts above 2^32 and 2^64, sources/labels thousands
of bits long, labels sharing low 64 bits, parallel arcs and unreachable negative cycles. No
declared count is used to recognize a benchmark instance.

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

### Current arbitrary-precision correction

The current executable uses `Natural` external scalars and native internal
ranks. It builds cleanly with the same single-process/thread build command.
SHA-256:
`526750c2be1e57cd03fae2a2804387d687d570f05dfa117281b793bbb9877f3b`.

* **116/116 existing fixtures** and **133/133 structural fixtures** passed
  the official checker: `tests/results/arbitrary-final-fixtures.json`,
  `tests/round2/results/arbitrary-final-structural.json`. Total solver CPU
  was 0.993 and 3.405 seconds respectively. These cover SPLIB grid/random/
  acyclic inputs, augmented adversarial cores, SCCs, unreachable cycles,
  parallel arcs and signed-32 weight extremes.
* **3,000/3,000 differential graphs**, seed starting at 30000, passed exact
  Python Bellman--Ford plus the official checker:
  `tests/results/arbitrary-final-fuzz.json`; 76.88 seconds harness wall.
* **135/135 arbitrary-scalar tests** passed:
  `tests/arbitrary/results/regress.json`. Of these, **131 are complete
  outputs**: 126 huge-label cycles and five full-distance graphs, including
  sparse 70,000-node cases. For every huge-label output, Python integers
  independently verify reachability, simplicity, real arcs and negative
  length; the **same emitted witness** is then compactly relabeled and
  accepted by the official checker. The exact reviewer example produced
  `negative-cycle` then `1` in 0.003878 CPU / 0.01107 wall seconds.
  A 262,145-bit label (78,914 decimal digits) was also emitted correctly
  across the 64-KiB output buffer, using 0.9573 CPU seconds. Complete-run
  solver CPU summed to 1.5704 seconds.
* The remaining **four arbitrary-scalar tests are explicitly partial FIFO
  prefixes**: each verifies 50,000 values while an arbitrary-precision gap
  counter is active, then the harness terminates the infeasibly long
  stream. They are not counted as completed solver runs or full-output
  certificates. Natural arithmetic tests and the output-loop invariant
  establish complete counting; these prefixes exercise integration.
* **22/22 forced-fallback integration tests** passed:
  `tests/arbitrary/results/forced.json`. There are 21 complete outputs
  (16 huge-label cycles with exact-witness checker mapping, five complete
  distance answers) and one separately marked partial prefix. They use
  `-DFORCE_GUARANTEED` to bypass heuristics on cyclic graphs and exercise
  compressed ranks through the general wrapper and back to external labels.
  Complete solver CPU summed to 0.4299 seconds.
* **11/11 earlier wide-ID regressions** were rerun successfully on the
  current binary: `tests/wide/results/arbitrary-final-wide.json`. Three
  complete FIFO distance streams again verified **51,539,607,618 bytes**
  without storing giant files. The first reviewer's 2^32+1-node edgeless
  graph still emitted all **4,294,967,297 values**; its full stream took
  5.382 seconds end-to-end. The other full streams took 5.262 and 5.333
  seconds. These times include the external reader and compact check, not
  just solver CPU.
* `research/round02/natural_results.json` records **10,237 exact arithmetic
  pairs / 11,700 operation rows**, random values through 4,096 bits and
  decimal values through 20,000 digits. Parsing, formatting, comparisons,
  carry/borrow, aliases, leading zeros and guarded native conversion all
  passed against Python integers. The internal graph algorithms and
  `Weight` arithmetic are unchanged from the first wide correction;
  their earlier direct tests below remain applicable.

Reproduction and verifier details are in `tests/arbitrary/README.md` and
`tests/wide/README.md`. No unbounded declared count is sent to a checker
that might allocate by it; the actual huge-label cycle witness is verified
independently and checked under a bijective compact relabeling instead.

### Historical tests of the first wide-index correction

The following build and records predate the arbitrary-precision correction;
they are retained as regression history, not described as current timings.
Historical widened build: SHA-256
`95d4829ce53b2890ced16d701bd779f17aa3866329fd1086bd0677a54b118347`.
These suites were run after the first native-width correction:

* **116/116 existing fixtures** accepted by the official checker:
  `tests/results/wide-final-fixtures.json`. These include SPLIB grids,
  random and acyclic graphs, negative cycles, zero-reduced SCCs and integer
  extremes. Total solver CPU: 1.035 seconds.
* **133/133 structural fixtures** accepted:
  `tests/round2/results/wide-final-structural.json`. Total solver CPU:
  3.157 seconds. Their independent feasible distance oracles were also all
  accepted before the original timing experiment:
  `tests/round2/results/oracle-admissibility.json`.
* **3,000/3,000 differential graphs**, seed starting at 20000, passed exact
  Python Bellman--Ford and the official checker:
  `tests/results/wide-final-fuzz.json`. Harness wall time: 77.30 seconds.
* **108/108 forced-main checker tests** passed with `-DFORCE_GUARANTEED`,
  including SCC/wide-potential/zero-reduced/hidden-cycle cases:
  `tests/round2/results/forced-wide-main.json`. This bypasses the new fast
  path and both label-correcting heuristics. Total solver CPU: 37.101
  seconds, including 34.439 seconds for the deliberately forced hidden
  negative cycle.
* **11/11 huge-count/ID regressions** passed:
  `tests/wide/results/final-wide.json`. All compact equivalents passed the
  official checker. Eight full huge-label cycle witnesses passed the
  independent sparse verifier. Three full distance outputs were verified
  token-for-token through FIFOs, avoiding N-sized verifier arrays and
  storing no giant output file. The exact reviewer example produced
  **4,294,967,297 values and 17,179,869,196 bytes** in 5.509 seconds
  end-to-end. The other two streams exercise a high source with an
  unreachable negative cycle, and parallel arcs with wide distances.
  Together the three streams verified **51,539,607,618 bytes**. These wall
  times include the reader/check harness and are not evaluator CPU scores.
  Reproduction and verifier self-tests (bad token, missing and extra
  tokens rejected): `tests/wide/README.md`, `regress.py`,
  `results/verifier-selftest.json`.
* **4,000 widened DAG certificate tests** and an extreme-weight chain
  passed: `research/round02/dag_wide_types_results.json`.
  **16,000 arithmetic differential cases**, with magnitudes through 510
  bits, checked overflow, and signed/unsigned-128 conversion tests passed:
  `research/round02/weight512_results.json`.
* **71 direct general-fallback assertions** passed in
  `research/round02/wide_fallback.cpp`, together with wide endpoint,
  full-width logarithm, budget above 2^66, q above 2^127 and potential
  arithmetic above 2^280 checks. **60 direct-full restricted differential
  cases**, **two 6,000-node sampled ring cases**, and **three ASan+UBSan
  cases** passed with the warmup bypassed (LSAN disabled for the ptrace
  sandbox): `research/round02/restricted_wide_differential.json`,
  `restricted_wide_sampled.json`, `restricted_wide_sanitize.json`.

The earlier narrow-build certificate/cutoff/variable-heavy tests remain in
`research/round02/dag_potential_results.jsonl`, `dag_cutoff_results.jsonl`
and `dag_varied_heavy_results.jsonl`; their algorithmic coverage is
supplemented, not replaced, by the final widened tests above.

Generators, checker-verdict parsing and reproduction commands are kept in
`tests/round2/generate.py`, `measure.py`, `compare.py` and `README.md`.
Checker acceptance uses its JSON `correct` field, not its exit status.

The following timing comparison is **historical, before the wide-index
revision**, not a claim about the final widened executable. It alternated
baseline/candidate order, with three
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

### Counts, indices, storage and output

`graph_types.h` defines `Vertex=std::size_t` and statically requires a
native 64-bit address space for the stored representation. External DIMACS
counts and labels have **no fixed-width limit**: `Input::natural` returns
`Natural`, whose little-endian limb vector grows on demand. Values fitting
uint64 stay inline; that is an optimization, not a range restriction.
`append_digit` computes exact multiply-by-ten plus digit with carry.
Normalized limbs give exact comparisons, addition and checked nonnegative
subtraction. `str` repeatedly divides a copy by 10^9, producing the exact
decimal integer. Arc lengths use a separate bounded parser checked against
the full signed-32 domain; no external label is converted to an arc length
or to `Cost`.

Stored CSR counts/offsets, vertex IDs, indegrees, parents, heap positions,
SCC IDs, recursive graph sizes, kappa and radii use `Vertex`/`size_t`.
`NO_VERTEX` replaces all
signed index sentinels. Heap child multiplication follows an in-range
test; work-budget sums/products widen to unsigned 128-bit first.
Remaining `int` values are file descriptors, character/argument values,
logarithms at most 64, sample counts at most 20,480, and bounded direction
or limb counters, not vertex indices. The only narrowing to a sample-count
`int` is guarded by `n<=320L` in `Solver::decompose`.

Let n_decl be the declared input vertex count. `Graph::Graph` uses ordinary
dense CSR only after exact `Natural` comparisons prove n_decl is below
both `NO_VERTEX` and the CSR vector's capacity, and at most
`max(65536,2m+1)`. That density expression is arbitrary precision too.
An arc label is converted in this branch only after `1<=label<=n_decl`,
so subtracting one yields a representable internal index. The source has
the same check. Declared m is also `Natural`; reserve is merely a hint and
is converted only if it fits uint64, the actual input-byte bound and the
container's capacity. No large m or n is truncated.

Otherwise an ordered map keyed by `Natural` interns the source and every
arc endpoint. New IDs count actual allocated map entries, not declared
vertices, and are checked against the native sentinel/container capacity.
`StoredRaw` holds only those native IDs, never foreign labels. Sorted map
keys fill the `original` array; a native old-rank-to-sorted-rank remap
updates every raw arc and the source. The final stored count K is checked
to permit K+1 CSR slots, and every stored ID is less than K. Arc offsets
count elements of the actual raw/arc vectors and cannot exceed their
native sizes. Thus native indices have an established range independently
of the magnitude of n_decl or its labels. Every omitted vertex
has no incident arc and differs from the source, so is isolated and has
distance infinity. Compact relabeling preserves every walk, length and
source-reachable cycle. No answer or algorithmic parameter is selected
from a label. Internal sentinels are separate from arbitrary external
labels, including labels sharing all low 64 bits. `Output::cycle` prints
`Natural::str` of the original labels directly, without narrowing even to
signed 128 or 512 bits.

`Output::distances` enumerates every original label in order: each gap
emits exactly its number of `inf` values and each stored vertex emits its
computed value. Labels, `previous`, gap differences and the final
`n_decl-previous` are all `Natural`. Their monotone order proves each
subtraction nonnegative. `Output::infinities` writes a fixed-size block
while the arbitrary counter exceeds UINT64_MAX, subtracting exactly that
block's number of values; only the final proven-native tail uses the
uint64 loop. Thus no full gap count is narrowed or wrapped. There is no
allocation proportional to omitted vertices.

Let b=O(log(2n_decl)) be an external label's bit length. Parsing and decimal
conversion use O(b²) bit work, comparisons/addition/subtraction O(b), and
sparse interning O(log(2K)) comparisons per endpoint. Header m parsing adds
O(log²(2m)) work, absorbed by O(m+1). Input/storage work is consequently
O((m+K+1) polylog(2n_decl)); distance output takes at most
O(n_decl polylog(2n_decl)) work with O(b) counter space. Cycle output has
at most K labels, each printed in O(b²) work. Below, n denotes a current
stored (possibly induced) count K, not n_decl. All internal scalar bounds
depend only on K and arc weights: a path cannot visit an omitted isolated
vertex. Combining these costs with the bound below yields the requested
expected near-linear bound in the original, unrestricted n_decl.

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
at most n*2^31<2^95 for native-64 counts. A key adds at most another such
potential offset and has magnitude below 2^96. `Cost` is signed 128-bit,
so labels, differences, feasibility sums and keys are exact without a
signed-32 count assumption.

### Retained fast paths and general correctness

Source reachability, reachable negative self-loops, ordinary nonnegative
Dijkstra and full-graph DAG processing retain the accepted round-1
algorithms, now with wide indices and signed-128 distances. Their work is
O(m+n), or O((m+n)log(2n)) for Dijkstra. Original simple-path lengths have
magnitude below 2^95 and are printed exactly, including beyond signed 64
bits if the input requires it.

`bounded_topological` and `bounded_queue` still have explicit edge/vertex
work caps of respectively 64 and 32 times the reachable input size.
Labels are costs of real source walks. Successful distance termination
gives finite labels and relaxed inequalities everywhere reachable, proving
optimality. Returned predecessor/admissible cycles use real reachable arcs
and explicitly verified signed-128 negative sums. Their unsigned-128 work
caps are below 2^71 for native-64 n and m; any represented walk therefore
has magnitude below 2^103. This is well inside signed 128-bit and the
`INF=2^120` sentinel. Sentinel guards or exhausted budgets discard the
attempt. Initialization and the constant number of complete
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
vertex, so for every ordered vertex pair there is a walk through the pivot
of nonnegative-metric length at most D=A+B. A nonpositive simple path with
k>D negative arcs, closed by that return walk, would have weight at most D and more than D
arcs. A closed walk of mean below 1 contains a cycle of mean below 1,
contradicting restrictedness. Thus kappa<=D is sound. The second search
uses radius kappa-A-1; a failed search leaves the inherited bound unchanged,
and a successful one strictly decreases it. Two indexed-heap searches cost
O((m+n)log(2n)). For kappa<=4L, LazyDijkstra's negative-hop bound gives
O((m+n)L²) work. On nonrestricted graphs these parameter estimates need not
hold, but final certificates and the shared work cap still protect every
outcome.

### Restricted expected time and cap

The decomposition retains BCF's structure: classify directional
floor(kappa/4)-balls with 320L independent samples per direction (or exact
enumeration when smaller), carve bounded-radius balls and recurse on uncut
SCCs. Radius sampling is now an exact integer block-geometric distribution,
as detailed below, not a floating-point inverse geometric CDF.
Here L=ceil(log2(max(root_n,2))). Correct labels make carved SCCs at most
3/4 size; the remaining heavy core has kappa at most half by the intersecting
heavy-ball/closed-walk argument. Except for the single deterministic initial
SCC split, each child reduces size*kappa by at least 3/4. Diameter tightening
only reduces it further. At most 6(L+1) levels suffice.

If kappa<=20L, the sampled radius is deterministically zero. Such a ball
cannot cut a zero-nonnegative-length arc; the path has at most kappa
positive integer weight. Even charging both directions separately gives
at most 40L cuts. Otherwise put q=floor(kappa/(20L)), and consider an
untruncated draw R=qG+J, where Pr[G=g]=2^(-g-1) and J is independent
uniform on 0,...,q-1. At offset j in a block its conditional hazard is

```
Pr[R=r | R>=r] = 1 / (q*(2-j/q)) <= 1/q <= 40L/kappa.
```

The same boundary-crossing argument as BCF's geometric carving therefore
bounds an arc's cut probability per direction by
`(40L/kappa)*max(w,0)`. A nonpositive shortest path has total positive
weight at most kappa, so both directions give at most **80L** expected cut
arcs. After child/DAG fixing, only cut arcs can be negative. BCF's
LazyDijkstra bound with indexed heaps therefore gives O((m+n)L²) expected
work per decomposition level. The logarithmic-kappa leaves have the same
bound. Per-depth children partition vertices and induced arcs; including
per-call additive ones, their combined sizes are at most
m+2n <= 2(m+n+1).

`Solver::sample_radius` samples G exactly by counting trailing zeros in
fresh uniform 64-bit words, treating an all-zero word as 64 more failures.
It rejects the attempt as soon as G>=5L, whose probability is 2^(-5L).
Before rejection G<5L, hence R<5Lq<=kappa/4. The product uses unsigned
128-bit, and a redundant radius test precedes conversion to `Vertex`.
J uses unbiased integer rejection sampling. Every random draw/control
iteration is charged. No precision assumption on a floating probability
or conversion of a large sampled radius remains.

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
then bounds all-good cap exhaustion by 1/4. This prefix can be coupled to
the counterfactual untruncated integer radii; it is stopped at the first
tail rejection, so sparse hitting is never conditioned on eventual
acceptance. Using n=root_n for the attempt-wide union bound, Hoeffding
bounds a bad label by 2exp(-10L); there are at most 12n(L+1) labels.
There are at most 6n(L+1) radius draws, each rejected
with probability 2^(-5L). Because n<=2^L, the latter union bound is at
most `6(L+1)*2^(-4L)`. For L>=6 this and
`24n(L+1)*exp(-10L)` together are below 1/64. Randomized internal calls
have n>48 and hence L>=6. Thus a genuinely restricted full attempt succeeds
with probability greater than 1/2. Every arbitrary attempt is deterministically
capped at O(Nlambda³). The preliminary speculation has a separate smaller
cap 4Nlambda; a failure cannot reduce the independent full attempt's success
probability. `RandomWords` obtains fresh buffered OS random words, not a
finite-seed expansion; draws/refills/retries are charged.

### General weights, negative cycles, and total bound

The general algorithm in `guaranteed.h` is retained from round 1, with
wide endpoints, indices, cycle vectors and guarded heap arithmetic.
`weight.h` has been expanded to checked 512-bit arithmetic.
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

Checked 512-bit `Weight` arithmetic handles fallback scaling and
certificates exactly. The uniform-shift wrapper uses q=n²+1, followed by
factor 4n; with native-64 n and signed-32 original weights, scaled arc
magnitudes are O(n³*2³¹). Successful restricted distances lie in
[-(n-1),0]. Phase units form a geometric sum, so accumulated scaling
potentials are O(n⁴*2³¹), below 2^300 with generous constants, rather than
the earlier signed-32-index bound. Recursive condensation shifts are
O(n²). Including rejected, work-capped labels and large positive arcs,
intermediate expressions remain below 2^320. Eight checked 64-bit limbs
therefore suffice. SCC splitting, truncating metric searches and decreasing
kappa do not enlarge these bounds. Full work caps are below 2^104 and fit
unsigned 128-bit. The final reduced-weight Dijkstra in `main` uses `Weight`
and converts its exact original distances to signed-128 `Cost`, which is
wide enough by the simple-path bound above. Only runtime, never answer
correctness, depends on randomness.

The expanded proof audit is `tests/guarantee_audit.md`; the wide-index and
integer-sampler notes are `research/round02/wide_guarantee_notes.md`.
