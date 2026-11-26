# Round 7 rationale

## 1. Starting point

Started from accepted **round6**, `/home/jyonggang/meta-harness-code/runs/search-negsssp/rounds/06/harness/`.
Below, `rounds/` is relative to `/home/jyonggang/meta-harness-code/runs/search-negsssp/`.
Round6 passed60/60 official runs, geometric-mean CPU **.2054s**, **3.0726x**
round1. Round5 was .2178s; ordinary run records give R5/R6 **1.06003x**.
The extraction and precise source paths are `research/round07/profiles.md`,
`profiles.json` and `extract_profiles.py`.

This is a **full-SCC decomposition experiment**, with an independently useful
parser experiment combined after separate measurements. The hypothesis is that
solving cyclic components separately, propagating exact source labels through
their condensation DAG, can replace repeated global sweeps. Integrating SCCs
with the source DFS avoids paying two full reachability traversals. This is a
new direction, not just a smaller sweep constant. It has real local regressions
as well as substantial decomposable-graph gains. We also implemented native
coarse-to-fine scaling, a second substantial direction; its poor measurements
are retained as negative evidence rather than submitted as an expensive prefix.

## 2. Changes

### Submitted: integrated original-graph SCC source solving

Source: **own analysis**, starting from round6's source DFS and accepted native
potential/queue/radix components. Code: new `src/full_scc.h`, integration in
`main.cpp::main`. This decomposes the **entire original reached graph**, unlike
the retained late rescue's SCCs of nonpositive *reduced* edges.

Evidence: round6 planted profiles spend74--77% of sampled CPU in GR sweeps;
grids/random-NC about59%; random-potential construction and GR are both major
costs. See, for example,
`06/evaluation/problem_planted-zero-1e6-2-c1/profile-001/profile.txt` and the
per-family table in `research/round07/profiles.md`. These are sampled function
attributions, not exact additive stage timing. No successful sampled run uses
the late SCC or general fallback, so accelerating only those paths would not
address the measured cost.

Changes and expected effects:

1. `decompose_full_scc` replaces the early-aborting round6 DFS with a complete
   iterative source Tarjan traversal. One pass obtains reachability, real simple
   discovery-path seeds, exact reachable outgoing-arc count, negative self-loop
   detection and sink-first SCC IDs/member ranges. Reuse this metadata instead
   of a second Tarjan scan. Expected benefit on decomposable graphs; lowlink and
   member grouping are extra costs on DAGs and single large SCCs.
2. If every reached SCC is a singleton, use reverse SCC order for direct DAG
   relaxation. Nonnegative self-loops are harmless and need not force the cyclic
   solver. The normal all-nonnegative Dijkstra and negative-self-loop answers
   remain. Adaptive DAG potential stays ahead of the new local solver, retaining
   the observed augmented-graph fast path.
3. `certified_full_scc<true>` processes multiple SCCs in condensation order.
   Per-component all-zero-source FIFO relaxation computes an exact internal
   feasible potential q, with cap32(outgoing_arcs+vertices+1). A shifted-key
   multi-entry radix Dijkstra then solves actual source distances inside that
   component. Scan crossing arcs once to seed later components. This avoids
   both repeated global label correction and a second global source Dijkstra.
4. A single full SCC skips local correction. This is a structural selection,
   not a learned size/family selector. Every local failure discards its labels
   and continues through the accepted GR/Pape/SLF/rescue/general portfolio.
   Source0, finite reachability and all original inequalities are checked before
   accepting local distances; predecessor cycles require a simple real negative
   cycle with an explicit signed128 sum.
5. Independent audit found a prototype failure-path bug: budget expiry during
   witness extraction could leave a partial cycle. The submitted header builds
   a **local** candidate, swapping into output only after a complete negative
   sum. Every false return leaves the output cycle empty. A deliberately lowered
   cap forces expiry midway through a four-node candidate, then verifies the
   subsequent accepted consumer; `research/round07/scc/budget/` records it.

Independent final-source proof: `tests/round7/full-scc-guarantee.md`.
Experiment progression: `research/round07/scc/README.md`. Three repetitions of
SCC-only integrated code gave mixed16 **.974x**, fresh18 **1.119x**, combined34
**1.048x** R6 speedup (`results/integrated-comparison.json`). This direction is
submitted despite mixed16's small standalone regression, not presented as a
universally successful prefix. Earlier standalone Tarjan+global Dijkstra was
about5% slower; direct source propagation removed the redundant Dijkstra, and
integrating Tarjan removed the redundant traversal. Fresh zero SCC chains
improved3.01x in that isolated comparison, whereas the random DAG and30k
potential cases regressed to.832x/.801x.

### Submitted: fixed-width SIMD decimal arc parser

Source: **own analysis** of round6's guarded scalar parser and profiles. Code:
`main.cpp::arc_tokens`, `Graph::{read_simd,read_scalar,Graph}`. R6 construction
accounts for87--90% of acyclic sampled CPU and31--63% in several other families
(`research/round07/profiles.md`), motivating independently measured parsing work.

One AVX2 classification load finds three short decimal runs on canonical arc
records; shuffle/multiply-add converts all three numbers. Only ordinary single
spaces, unsigned endpoints, optional negative weight, and1--8 digits per field
take this fast path. All other valid syntax uses the complete scalar parser,
without advancing the input pointer on failed recognition. A single feature
dispatch selects AVX2 or scalar; functions have target attributes, with **no
global -mavx2**. Expected effect: lower text-to-Raw conversion cost, without
changing graph order, representation, algorithms or output.

Isolated five-repeat mixed16 result: R6 .032005s, dispatched parser .029788s,
**1.074x**, all240 baseline/canonical/general outputs checked. General-whitespace
SIMD was1.060x; digit classification with scalar conversions was neutral, and
a globally AVX2-compiled baseline regressed. Thus the conversion mechanism, not
an unrelated compiler target, supports the selection. Full data:
`research/round07/io/{README.md,dispatch-results.json,case-table.md}`.
Independent proof: `tests/round7/parser-guarantee.md`; merged prefix equality:
`tests/round7/io_hash.json`.

### Implemented but not submitted: native weight scaling

Source: **own analysis**. `research/round07/scaling/{native_scaling.h,main.cpp}`
solves ceil-rounded weights from coarse to fine, multiplying the previous exact
potential and repairing violations with a bounded native queue. Every scale has
a fixed linear cap, original-cycle verification and a feasibility certificate.
The key invariant is an upper bound on fine-scale distances, not fine-scale
attainment of the multiplied seed; feasibility plus nonpositivity proves the
accepted potential exact. Independent original audit and saved source are
`audit.md`, `native_scaling_step1.h`.

Hypothesis: easier coarse optimization problems would reduce nearly tight-cycle
sweeps. Evidence contradicts this implementation: one-bit budget8N/16N prefixes
are **2.02x/2.10x slower** over mixed16x2,96 checked answers. Four-/eight-bit jumps
reduce startup phases but still cost **1.42x/1.28x**; four-bit budget16N1.48x,
128 checked answers. Direct one-bit tests have1800/1800 exact oracle/checker
successes. Full configurations, proof and times:
`research/round07/scaling/{README.md,comparison.json,jump-comparison.json,fuzz-results.json}`.
Reject this prefix; do not attribute its tests to the final SCC program.

All eight pre-existing algorithm/type headers and `build.sh` are byte-identical
to accepted R6. Only `main.cpp` and new `full_scc.h` change the submitted program.

## 3. Earlier changes

Official R6 evidence, not predictions, determines what earlier work taught:

| Family | R5 CPU geomean | R6 CPU geomean | R5/R6 |
|---|---:|---:|---:|
| acyclic negative |.082649|.088963|.929|
| augmented GOR / RD |.135602 / .166394|.129700 / .170683|1.046 / .975|
| bad BFCT / bad GOR |.151309 / .126833|.127467 / .111297|1.187 /1.140|
| hard grid |.200251|.194209|1.031|
| planted long / zero |.645353 / .736535|.653210 / .727871|.988 /1.012|
| random NC / potential |.284638 / .247201|.249863 / .207565|1.139 /1.191|

Paths are all `06/evaluation/problem_*-c*/result.json`, plus `rounds/index.md`;
exact extraction is `research/round07/profiles.json`.

* **Change R6 source preprocessing to integrated full SCCs.** Its original
  reduced-traversal prediction held for second bad-BFCT/GOR and random graphs,
  not for the acyclic family. Keep its parent-before-child real-path invariant
  and single traversal, but explore richer decomposition rather than preserving
  the early-cycle shortcut at all costs. The new lowlink overhead is measured.
* **Keep R5 checked-native GR and guard-page parsing.** Their official R5 gains
  survived R6. Extend the parsing mechanism, but leave the exact sweep arithmetic
  unchanged; R6's interval/row-guard experiments did not justify another rewrite.
* **Keep R4 maximum-counterexample DAG potentials and late Pape order.**
  Augmented profiles still end in DAG potential plus radix Dijkstra. Late repair
  is insurance, not an observed explanation for ordinary official speedups.
* **Keep R3 compact graph/radix heaps and exact Las Vegas backstop.** No
  experimental native kernel replaces the guaranteed fallback. Forced-general
  tests verify its integration with the new reachable ordering.
* **Keep earlier LCT/CG/batching/layout/arc-sort/early reduced-SCC experiments
  rejected.** R6's repeated layout passes and early reduced-SCC attempts added
  overhead. This round's original-graph SCC engine shares the source pass and
  outputs source labels directly; it is not the same failed prefix reinstated.

## 4. Overfitting check

No evaluated input was read. Only allowed results/profiles and own generated
graphs were used. `src/` has no benchmark names, seeds, hashes, size matches,
stored answers or per-family settings. Full SCC count, nonnegative weights,
reachability, singleton structure, and CPU instruction support are generic
measured facts. Budget constants are uniform and charged on every input.

Cases vary source, label/arc ordering, reachability, SCC sizes2--32000, component
counts1--16000, grids, DAGs, potential networks, hidden cycles, parallel/self
arcs, and full signed32 magnitudes. The SCC suite includes both successful
certificates and failures. New final numerical SCC cases were generated after
the source was frozen, not used to choose a structural cutoff. No selector was
added to recover individual grid/DAG losses. Parsing also tests noncanonical
syntax rather than assuming evaluated inputs all have a particular layout.

After selecting the combined code, generated fresh larger DAG/potential/hidden/
grid graphs at4096 and about100000 vertices, up to600000 arcs, seeds1744096
onward. All32 alternating R6/R7 outputs passed the official checker; the
potential/grid distances also match independently known exact vectors.
`tests/round7/validation.py`, `validation-manifest.json`, `results/validation.json`.

## 5. Tests

Build in `src/`:

```
PATH=/home/jyonggang/.local/share/mhc-toolchain/bin:$PATH sh build.sh
```

Unchanged C++20 `-O3 -DNDEBUG -g -Wall -Wextra -Wshadow`, no global target flags,
one process/thread. The normal build succeeds without warnings. Final hashes:

* `main.cpp`: `6009459a7cf518eb76bd06da3679ceade22e572371f4c5bacce8551e0d542bf7`
* `full_scc.h`: `d7cada93e5512e9576b9438d189e34abfbcdeda2e7681ffd4ebe33bd735ab9e1`
* `solver`: `907299f8ce0d3bf522ef2815f93252198264e020a8dbb236cf7820f14a16cfb8`

Final-source correctness records (prototype experiments above are separate):

| Test | Result and record |
|---|---|
| Original fixtures |116/116 official accepted, total solver CPU .768612s; `tests/results/round7-final-fixtures.json` |
| Structural fixtures |133/133 official accepted, total solver CPU2.211175s; `tests/round2/results/round7-final-structural.json` |
| Fresh differential fuzz |3000/3000, seed740000, six classes500 each; exact Python integer Bellman--Ford plus official checker; `tests/results/round7-final-fuzz.json` |
| Parser boundaries |213/213 on final binary plus213/213 forced-scalar; `tests/round7/io_boundary.json`, `io_scalar-boundary.json` |
| Fresh parser/CSR oracle |1500/1500 under UBSan, seed719071, exact original-label/weight/CSR order comparison; also1500 checked solver answers (881 original files,619 compressed equivalents when declared n is huge); `tests/round7/io_oracle.json` |
| Full-solver signed32/64 extremes |236/236 UBSan, no diagnostics, exact oracles plus official checks, largest distance magnitude4,398,046,511,104; `tests/round7/numeric/report.json` |
| Additional multi-SCC numeric cases |90/90 UBSan, signed32 extreme zero/positive/negative SCC chains, permutations and unreachable negative SCCs; max magnitude1,099,511,628,287; `tests/round7/numeric/scc-report.json` |
| Forced late seed reconstruction |120/120 oracle/checker accepted,99 necessarily enter seed regeneration; DAG potential, new full-SCC solver and GR disabled only in test build; `tests/round7/late/report.json` |
| Forced general mapping |108/108 official accepted, total solver CPU33.657392s, immutable source/header hashes; `tests/round7/general/report.json` |
| Forced local SCC numerical engine |90/90 UBSan with DAG potential disabled, plus90/90 direct SCC-only UBSan calls with zero optional misses/fallbacks (60 distances,30 cycles); exact oracles and official checks; `tests/round7/numeric/scc-forced-report.json`, `scc-direct-report.json` |

The parser oracle uses declared n up to INT32_MAX and exact-page-end input
sizes, long leading zeros, plus signs, signed32 endpoints and varied whitespace.
Its huge-n storage test reads original labels exactly; checked distance outputs
use equivalent compressed inputs to avoid generating billions of infinity lines.
It does not mislabel these as official checks of the original huge-n output.
The targeted extraction-exhaustion regression is in `research/round07/scc/budget/`.
The forced-general build disables the optional cyclic portfolio; early
nonnegative/singleton-component paths still apply, so not every one of its108
cases necessarily executes the general backstop. Direct SCC tests have no
fallback at all and establish actual coverage of the new local engine.

Final paired CPU timings, pinned to CPU23 with alternating order and official
checks for every output:

| Suite | Repeats | R6 seconds | R7 seconds | R6/R7 |
|---|---:|---:|---:|---:|
| Mixed16, checked warmup |3|.0339920|.0323721|**1.050x**|
| Fresh SCC18 |3|.0164678|.0134199|**1.227x**|
| Fresh larger mixed8 |2|.0513515|.0469911|**1.093x**|

Records: `tests/round7/results/{mixed16.json,fresh-scc18.json,validation.json}`;
96+108+32 timed outputs accepted, plus16 checked mixed warmups. These are local
measurements, not an official Round7 score. Correctness jobs ran on other cores;
small-case CPU timing is noisy. Report losses too: mixed SPLIB grid **.772x**,
SPLIB DAG **.898x**, variable-order GOR **.937x**; fresh100k DAG **.898x**.
The integrated decomposition is not uniformly faster. Instructions and hashes
are also collected in `tests/round7/README.md`.

## 6. Guarantee

The new parts have independent source audits in
`tests/round7/{full-scc-guarantee.md,parser-guarantee.md}`. All inherited algorithm
headers and build flags match accepted R6 byte-for-byte; its full source-mapped
argument is `rounds/06/proposal/rationale.md`, Section6, and the preceding
accepted R5 guarantee. The whole argument, including changed integration, is
restated below. No empirical distribution assumption is used for any bound.

### Input, graph, output and numeric ranges

`graph_types.h`, `main.cpp::{Input,Graph,Output}`: current-round domain is
1<=n<=INT32_MAX,0<=m<=INT32_MAX and signed32 weights. Counts/indices/offsets fit
uint32; UINT32_MAX is disjoint. Valid decimal values are validated before
narrowing. Arbitrarily many leading zeros do not grow a valid numeric prefix.
Sparse coordinate compression retains source and every arc endpoint, omitting
only isolated nonsource vertices; inverse labels and all omitted infinities
are restored in output. Maps cost O(m log(2n)); CSR and output take O(m+n)
word operations, space O(m+n). Parsing is linear in text length, as necessarily
for any textual DIMACS reader; ordinary bounded-width representation has
O(m+n) words. Let B=2^31. Simple original paths have magnitude at most
A=(n-1)B<2^62, safely inside signed64 and distinct from INF.

The SIMD attempt performs constant work per arc. Its unsigned byte subtraction
classifies exactly ASCII digits. Nonzero digit-run masks protect every ctz;
distinct runs also prove complemented length masks nonzero. Accepted fields
have at most8 digits. Shuffle zero-padding, (10,1) pair products<=99, and
(100,1) four-digit products<=9999 compute exact values<=99,999,999, without
saturation or signed narrowing overflow. Canonical syntax checks prove the same
tokens/pointer endpoint as scalar parsing. Failed recognition never commits the
pointer. Dispatch guards AVX2 execution. Input's readable anonymous page after
the rounded file mapping covers all speculative loads, including EOF exactly
at a page boundary; the farthest used read is at most45 bytes beyond the
current text endpoint. No vector byte outside recognized digit positions
contributes to the number. Thus both reader paths build the same exact graph
and preserve linear input work. The build never enables AVX2 globally.

### Integrated source Tarjan and singleton DAGs

`full_scc.h::decompose_full_scc`: number/mark each vertex once, before pushing
it. Discovery is through a real arc from an already reached vertex. Each seed
extends its earlier parent's simple tree path to a previously unseen vertex,
so seed additions fit64. The discovery list has all and only reached vertices,
and is forward closed. Each CSR cursor consumes one arc at a time, counting
every reached outgoing arc once. An encountered negative self-loop is therefore
an immediate correct reached cycle, even if the remaining SCC metadata is
incomplete; main never uses that metadata after this answer.

Standard iterative Tarjan index/lowlink/active-stack invariants emit exact full
SCCs sink first. Propagating a completed child's lowlink is valid even if the
child just popped: a popped root has lowlink=its number>parent's number and
cannot lower the parent. Edges to on-stack numbered vertices use their number.
Component/member prefix sums stay<=n. Every crossing edge goes from larger
component ID to smaller, so reverse component order is topological.

In `main`, all-singleton components form a DAG after ignoring self-loops.
Negative self-loops already returned, and nonnegative self-loops cannot strictly
improve labels. Reverse member-order DAG relaxation from attained simple-path
upper bounds gives exact SSSP. A candidate adds at most one weight to a simple
path, still below nB in magnitude. Unreached entries remain INF. No reached
negative edge permits ordinary source Dijkstra even if unreached negative
cycles exist. This whole traversal/grouping/DAG part is deterministic O(m+n),
O(m+n) storage, no recursive C++ call stack.

### Local exact potentials, source solving and cycles

`full_scc.h::certified_full_scc<true>`: clear cycle on entry and skip a single
component. For a component with internal negative edges, initialize every q=0
and enqueue every vertex. Each strict decrease extends an actual internal
super-source walk, records its real predecessor arc, and enqueues its target.
Queue exhaustion implies every internal inequality, hence exact all-source
q and absence of an internal negative cycle. Nonnegative-only components have
q=0 directly. Speculative walk sums use checked64 addition excluding sentinels;
overflow merely abandons the optional attempt.

Periodic functional-predecessor coloring extracts a simple cycle using only
original internal arcs among reached vertices. Sum actual selected weights
in128. Only a complete strictly negative sum is reversed and swapped into
the public cycle, immediately returning true. Every false exit leaves that
vector empty, including budget exhaustion inside extraction. With parallel
arcs, the checker's minimum-edge cycle is no heavier than the selected one.

Source labels initially are source0/others INF. By induction through the
condensation DAG, finite entries to the next component are attained source
paths from already solved components plus one crossing arc. Every reached
component has an entry. Feasible q gives nonnegative internal reduced weights.
Multi-entry radix Dijkstra starts with keys
`phi[u]-q[u]-min_finite_entries(phi-q)`, computing differences in128. It is
ordinary multi-source Dijkstra with a virtual source and nonnegative entry
arcs; stale duplicates are skipped before scans. It settles a vertex once.
Strict improvements remain attained simple source paths: condensation cannot
revisit a component, and a strictly improving local Dijkstra path cannot
contain a nonnegative reduced cycle. Crossing arcs are then relaxed once,
providing every possible entrance to later components. The final source0,
finite-reachability and all-original-arc signed128 inequality scan certifies
exact source distances; unreached entries stay INF.

The key bound holds **also on inputs having a later negative component**:
heap execution follows successful q certification in the current and previous
components, so the processed condensation prefix has no negative cycle.
For component size k, `-(k-1)B<=q<=0`, source labels are in[-A,A], and the
minimum initial raw key is at least -A. Every inserted shifted key is
nonnegative and at most3A<3*2^62<2^64 (or conservatively<3nB). All differences
are computed in128 before the exact uint64 cast; no signed63 key assumption
is made. New keys equal a popped key plus a nonnegative reduced edge, hence
monotonicity. `radix_heap.h::LazyHeap64` supports the full unsigned64 range.

Every local queue pop, edge scan and predecessor/cycle visit is charged to
32(out_c+v_c+1). Threshold spacing permits at most32 periodic color/reset/root
scans per component, adding O(v_c). Summed caps are
32(m_reached+n_reached+#components)=O(m+n), not O(nm). Initialization, internal
negative detection, crossing scans and final certificate are linear. Each
component radix heap pushes at most O(v_c+internal_arcs_c) entries, each moves
down at most64 buckets, so all local heaps take O(64(m+n)) time and O(m+n)
space. Thus the new solver is a deterministic linear-factor optional prefix,
including on arbitrary negative-cycle graphs where correction might fail.

### Integration and retained exact/bounded paths

The discovery list, not Tarjan pop order, is used later. Parents precede
children. Before late Pape repair, main resets source0/others INF and assigns
only still-infinite targets through scanned real arcs. Parent-before-child
induction makes every seed finite and an attained simple path within64.
Failed SCC labels are not used: GR resets d itself, and later repair has its
own explicit reset. General local numbering may be any reached-list bijection;
the same inverse restores nodes/distances. New false returns leave cycle empty.

`main::{dijkstra,potential_dijkstra}`, `radix_heap.h`: nonnegative and certified
reduced-cost Dijkstra are exact. Existing all-source potentials lie in[-A,0];
keys d-phi are nonnegative and<(2n-1)B<2^63. Each lazy entry moves at most64
times, stale entries scan nothing: O(64m+n) time, O(m+n) memory. General Weight
Dijkstra uses the exact guarded indexed heap, O((m+n) log(2n)).

`dag_potential.h::certified_dag_potential` does at most four linear attempts.
All-zero-source DAG relaxation gives attained nonpositive labels. Every
original reached inequality must pass128-bit checking before using phi.
Violating unretained edges strictly raise the maximum-counterexample cutoff;
cyclic later prefixes are just failures. Negative residual predecessor cycles
are simple, reached and explicitly negative. Time O(m+n).

`main::{bounded_topological,bounded_queue}`, `tree_repair.h::bounded_tree_repair`
retain attained source-walk labels and their64N/32N/8N budgets. Checked64 sums
abandon optional overflow; cycle sums/final inequalities use128. Source0,
attainment, finite reached labels and all triangle inequalities prove distances.
Cycle answers have real arcs, distinct nodes and explicitly negative sum, not
just excessive counters. Initialization and certificates add only linear work.

`scc_correction.h::certified_scc_correction`: at most four linear phases.
An internal negative reduced edge plus a simple nonpositive return yields a
verified negative original cycle. Otherwise tight-SCC condensation correction
preserves attained super-source walks. All original inequalities and checked64
export are required. Phase arithmetic is128, time O(m+n). None of these
unchanged methods is an unbounded Bellman--Ford/SPFA escape.

### Retained general expected near-linear backstop

`main` removes unreached vertices and keeps minimum parallel edges for the
guaranteed graph, preserving all relevant distances and cycles. Ordered maps
cost O(m log(2n)), independent of log m; coordinate inverse is exact.

`restricted.h::Solver::{solve,lazy,decompose,run}`, `restricted_potential`
maintain attained all-source walks, final feasibility and bounded failure even
off promise. Restricted promise is minimum edge -1 and cycle mean at least1;
SCC factoring and diameter certificates preserve it. For
L=ceil(log2(max(n,2))), lambda=L+1, N=m+n+1, full attempts cap
2^20*N*lambda^3, with fresh independent random words and exact block-geometric
radii. Expected cut hits per path<=80L; good recursion shrinks size*kappa by
at least3/4 except one initial split, at most6lambda levels, disjoint per-level
total size<=2N. Good-prefix expected work<72000Nlambda^3<2^18Nlambda^3;
Markov/classification/radius-tail bounds give success probability>1/2 on
restricted graphs. Every trial including quick speculation is capped.

`guaranteed.h::no_negative_oracle` scales by4n and uses certified
ceil(residual/unit)+1 restricted calls to reduce negative magnitude to3.
A negative original simple cycle would have residual sum<=-4n but>=-3n,
impossible. Clamp residual negatives, run exact indexed-heap Dijkstra, recover
by signed floor division and check feasibility. On no-negative-cycle graphs
amplified bounded calls succeed with probability>=31/32; random failure cannot
certify an incorrect potential.

`feasible_potential_or_cycle` uses n^2+1 scaling and amplified threshold search
with certified feasible upper endpoints. With constant probability all decisions
are correct. A negative cycle's true threshold T>n; at that threshold the[0,n]
reduced filter retains a zero reduced cycle, and every retained cycle satisfies
`(n^2+1)w(C)<=(n-T)|C|<0`. `extract_cycle` independently verifies the simple
forward cycle's original negative sum. Failed bounded trials restart; answers
are Las Vegas, not probabilistically correct.

The inherited conservative intermediate bound<2^320 fits checked512-bit
`weight.h::Weight`; general work budgets fit unsigned128. Exact final wide
source Dijkstra and inverse reweighting in main recover signed64 original
distances. Expected fallback time is
`O((m+n) log^3(2n) H^2 log^2(H+2))`, H=log(2n)+log(2W). Since effective
signed32 negative bounds permit2<=W<=2^31, this is within
`O((m+n) polylog(n) log W)`. The new traversal/SCC/parser work adds only
deterministic O(m+n) word work beyond input/output. One process, one thread;
randomness affects only running time, never validity of an answer.
