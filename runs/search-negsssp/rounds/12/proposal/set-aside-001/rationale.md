# Round 11 rationale

## 1. Starting point

Started from the accepted Round 10 program:
`/home/jyonggang/meta-harness-code/runs/search-negsssp/rounds/10/harness`.
Below, `rounds/` means that run's rounds directory. R10 passed 60/60 official
runs. Latest ordinary records give R9/R10 CPU geometric means
0.160224724/0.163085069 seconds: R10 was 1.79% slower, not an aggregate
improvement. Its index speedup versus R1 is 3.8702x and maximum RSS 46.5 MB.
The extraction, individual record paths and profiles are preserved in
`research/round11/{extract_profiles.py,profiles.json,profiles.md}`.

This round is a **structural experiment**, not a claim of uniform improvement.
The principal hypothesis is that an exact zero-reduced SCC quotient can avoid
repeated work inside zero-cost cores, even when the initial source-tree
reweighting is not feasible. This is an actual graph contraction with distance
reconstruction and negative-cycle lifting. A supporting storage experiment
removes redundant CSR initialization. We also implemented substantially
different nonmonotone integer-priority scheduling and articulation-block
decomposition; both have negative mixed results and stay out of `src/`.

The frozen combined program gains 1.777x on fresh zero-core controls and
1.028x on established mixed controls, but loses on fresh mixed, chain and
fanout controls. These are local measurements, not an official R11 score.
The experiment and all negative controls are retained without a new selector
chosen to recover their losses.

## 2. Changes

### Exact zero-reduced SCC quotient

Code: new `src/zeroquotient.h::bounded_zero_quotient`, called by
`src/main.cpp::main` immediately before fanout, using the original discovery
seed vector as both fixed reweighting and eventual answer (`d,d`). Source:
own analysis, extending the exact-contraction hypothesis recorded after R10;
this is not a new SSSP convergence theorem. Evidence: R10 planted profiles
still spend 42--48% in GR, 9--11% in ordered correction and 15--19% in failed
DAG attempts. Random-potential profiles spend about 24% in failed DAG
acquisition. Examples are
`rounds/10/evaluation/problem_planted-zero-1e6-1-c1/profile-001/profile.json`
and `rounds/10/evaluation/problem_rand-pot-1e6-1-c1/profile-001/profile.json`;
the complete latest-record selection is in `research/round11/profiles.json`.
These profiles motivate an experiment; they do not establish that evaluated
graphs contain useful zero components.

For fixed finite discovery-tree labels h, compute exact
`r(u,v)=w(u,v)+h[u]-h[v]` in signed128. Iterative Tarjan finds SCCs using
only r=0 arcs. Require at least one eighth of reached vertices to be removed.
Actually construct the quotient: keep all crossing original arcs; omit
nonnegative internal reduced arcs, which are dominated by internal zero
paths; **retain negative internal arcs as quotient self-loops**. Store checked
signed64 reduced lengths plus original tail/arc provenance. No reduced64 arc
ever enters the original signed32 graph or the general backstop.

Run source-based checked64 Pape correction on this quotient, with every queue,
arc and predecessor/color visit charged to 64(qN+qM+1). Reconstruct candidate
original labels by `dQ[component(v)]+h[v]-h[source]`. Require finite reached
labels, source zero, representable results and every original triangle
inequality in128. A simple negative quotient cycle is lifted with a simple
zero-path BFS inside each used component. Components of a simple quotient
cycle are distinct, so these paths are disjoint and total lifting is linear.
Require the exact original arc sum to be negative before committing the cycle.
Self-loop quotients and zero-length internal connections are included.

Every false return preserves the caller's seed/answer and cycle vectors
exactly. The main call precedes every stage that could mutate discovery seeds.
This strict failure contract is especially important because input h and
output answer alias. All scratch state is private until a verified swap.

### Zero-component acquisition filter fused into source DFS

Code: `src/full_scc.h::decompose_full_scc` adds `zero_return` when
`ZERO_QUOTIENT_FILTER` is enabled by ordinary main. Source: own analysis of
the already required DFS and its immutable simple-tree labels.

Every DFS discovery edge has reduced cost zero. Thus a nonself zero arc to an
actual recursion-stack ancestor closes a nontrivial zero cycle. Conversely,
removing all nonzero arcs cannot change this DFS's discovery tree: a nonzero
arc never discovered a vertex. Every nontrivial zero SCC must therefore have
such a back edge. This is an exact test for the existence of a nontrivial
zero SCC, not an assumption that h is feasible.

Live row cursors are at most m<=INT32_MAX. Mark their spare high bit only
after the corresponding row is popped from the actual DFS stack; such a
cursor is never again used for traversal. An already-discovered target with
that bit clear is exactly an ancestor still on the stack. This reuses private
cursor storage instead of adding another O(n) array. SCC lowlinks, emitted
components, discovery order and labels remain unchanged. Main consumes any
early negative self-loop before reading possibly incomplete metadata.

The unfiltered immediate prefix cost about 2.5--3.4% on mixed controls;
placing it after DAG acquisition was worse (.9418x in a matched experiment)
and needed new seed construction. Loose discovered/pending-vertex filters
were also implemented. The final exact recursion-stack filter gives .9877x
mixed and 1.5855x fresh zero-core speedups in isolated matched measurements.
It skips zero-SCC acquisition entirely when no nontrivial component exists.
Constants 64 and 8 are fixed globally; no case-dependent tuning follows these
measurements. Proof, sources, alternate placements, positive/negative controls
and hashes: `research/round11/zeroquotient/{README.md,guarantee.md,audit.md,
freeze-manifest.json}`. Final combined-source results appear in Part 5.

This differs from R6's rejected SCC-potential feedback: that method updated
an all-source potential through a nonpositive condensation; this one uses
fixed, possibly infeasible source-tree labels, solves a genuinely contracted
possibly negative source problem, and explicitly lifts cycles. The distinction
is implemented, not just a different name for another correction pass.

### Overwrite-only final CSR arc allocation

Code: `src/main.cpp::{ArcStorage,Graph::Graph}`. Source: own analysis of the
constructor. R10 acyclic profiles attribute 93.7% to construction, including
20.6% to original CSR lines, despite unchanged parser/CSR source. This motivates
isolating memory construction rather than attributing those samples to SCCs.

Replace `vector<Arc>::resize(m)`, which zero-initialized all scalar members
before scatter overwrote them, with owned `new Arc[m]` without value
initialization. Arc is a trivial pair; the unchanged histogram/prefix/cursor
scatter writes every final slot once, with complete aggregate assignment,
before any algorithm can read it. The owner exposes only the range/index/size
operations actually used. Empty ranges avoid null-pointer arithmetic. No
parser, compression, row ordering or early-answer behavior changes.

Isolated paired mixed16 gives 1.0230x; independently seeded DAG/random/hidden/
grid controls at about 4k/100k vertices give 1.0224x. These small effects may
include noise, but two matched suites support keeping the simple removal of
redundant writes. Both constructor variants passed 1,000 direct UBSan stable-
CSR oracles; the final combined source passed a separate 1,000. Evidence:
`research/round11/construction/{mixed.json,overwrite/fresh.json,
overwrite/csr-oracle.json,overwrite/audit.md}` and
`tests/round11/parser/csr-oracle.json`.

A second construction prototype fused dense row counting into parsing. Its
mixed ratio was 1.0206x, no stronger than overwrite allocation. It also moved
histogram allocation ahead of the streaming early return. Keep that source
and its 1,000 passing storage oracles under `construction/histogram/`, but
do not combine both lifecycle changes this round. The submitted parsing and
early-CSR lifecycle remain otherwise byte-identical to R10.

### Implemented but rejected: nonmonotone signed integer agenda

Source: own analysis of source-distance scheduling, targeting ordered/GR work.
`research/round11/buckets/program/buckets.h` uses a compressed binary radix
trie of signed-distance priorities, FIFO leaves and indexed erase/reinsert.
Unlike radix Dijkstra, arbitrary decreases below the previously extracted
minimum are supported. This is source correction, not an all-source potential
heap. Raw/tree-normalized and exact/coarsened priority variants were tested.
All trie, relaxation and witness work is bounded; every finite label is an
attained source walk and warm-GR failure invariants are checked.

Mixed16 ratios versus R10 are .7617/.7697/.8584/.7978x; fresh controls give
.8613x raw and .9516x normalized. Trie maintenance and priority churn do not
repay the intended scheduling gain. Reject all four, preserving ordered4
and original GR. A million UBSan trie/map-oracle operations and 1,800 direct
BF/checker/cap answers pass; total checker accepts for this research experiment
are 1,996. Detailed evidence/proof: `research/round11/buckets/README.md`.

### Implemented but rejected: articulation-block source decomposition

Source: own analysis of underlying-undirected biconnected edge blocks, proposed
in `research/round11/profiles.md`. Unlike directed SCCs or unique-incoming
forests, this can split a strongly connected multi-parent modular graph.
`research/round11/blocks/program/blocks.h` builds two incidence records per
original nonself arc, retains distinct parallel/reciprocal edge IDs, and uses
iterative lowlinks plus an edge stack. Reverse emission processes the rooted
block-cut tree through entry articulations. Each local checked64 Pape solver
has 64(Vb+Eb+1) charged work; summed memberships/edges are linear. Private
labels, original witnesses/certificates and a strict false-state contract
protect every result. No per-block O(n) initialization is hidden.

Fresh articulation/opaque12 gains 1.1147x, including 1.674x on a clique
articulation tree, but mixed16 falls to .7410x (35% more CPU). Even some
decomposable controls lose. Acquisition of reverse incidence/blocks is too
expensive as a universal prefix. No post-hoc selector is added. Keep this
substantial negative experiment out of `src/`, with its proof, 1,816 UBSan
direct trials and 1,493 checker accepts in `research/round11/blocks/`.

## 3. Earlier changes

Official R9/R10 results, not local prototype predictions:

| Family | R9 seconds | R10 seconds | R9/R10 |
|---|---:|---:|---:|
| Acyclic negative | .067350 | .062725 | 1.0737 |
| Augmented GOR / RD | .127888 / .164712 | .134721 / .166387 | .9493 / .9899 |
| Bad BFCT / GOR | .143863 / .111460 | .153831 / .109422 | .9352 / 1.0186 |
| Hard grid | .094534 | .102829 | .9193 |
| Planted long / zero | .355790 / .360262 | .357008 / .357215 | .9966 / 1.0085 |
| Random NC / potential | .236800 / .170825 | .233933 / .183310 | 1.0123 / .9319 |

- **Keep the supported broad base.** R9's general SIMD/scalar fallback and
  numeric DAG certificates were earlier broad wins. R10 did not change those
  parsers; its sampled parser/CSR fluctuations cannot be caused by changed
  parser instructions. No profile samples scalar integer parsing. This round
  changes final arc allocation only, with independent storage controls.
- **Retain Tarjan, without claiming it won uniformly.** R10 bad-BFCT2 sampled
  source-SCC time drops .143 to .123 seconds while whole-input time regresses;
  bad-GOR2 SCC rises .084 to .096. SCC shares remain 61.2/54.9%. R10's 1.0211x
  local SCC18 result is modest, not a universal result. The existing traversal
  supplies the exact source-tree basis/filter without another acquisition.
- **Retain fanout/chain capabilities, do not infer an official contraction
  success.** Fanout has only 30/3527=.85% of R10 samples, explicitly at degree/
  map acquisition rather than a visible reduced solve/reconstruction. R10's
  own branching15 gained 1.6313x, with chain18 .9515x. These are conditional
  capabilities, not an explanation for the official score. R11 retains their
  bodies unchanged and reports its additional chain/fanout losses explicitly.
- **Keep adaptive DAG potential and direct SCC solving.** Potential plus radix
  remains 43--55% on augmented cases; grid exits through local SCC solving.
  Failed DAG cost on planted/random graphs does not justify deleting its
  successful behavior. Zero contraction precedes it only when the exact
  structural filter permits. On a miss all old paths remain.
- **Keep ordered-to-warm GR and the exact safety nets.** The new priority
  agenda did not beat them. Do not revive R5 dynamic trees/heap potentials,
  R6 feedback/layout prefixes, R7 multiscale Pape, R8 functional policies,
  R9 incoming pull or R10 bitmap/frontier/SIMD-GR experiments unchanged.
  Their negative evidence remains in their research READMEs. A subsequent
  retry needs a materially different mechanism, not a new pass count.

## 4. Overfitting check

No evaluated graph input was read. Only permitted records, submitted sources
and our own generated graphs were used. `src/` contains no instance names,
evaluated dimensions, fingerprints, benchmark seeds, answers or per-family
settings. The only new selection uses exact reduced-zero structure and a
uniform contraction fraction. Counts, labels and weights never choose an
answer or an identity-based setting. Standard degree/acyclicity certificates
and fixed work caps remain generic.

Zero controls independently permute source, vertex labels and arc order;
include modular and whole zero cores, -1/0/+1 intercomponent returns, positive
chords, negative internal chords, self/parallel arcs, unreachable components
and full signed32 extremes. Positive-chord controls are explicit losses
(.913/.991/.982x in final zero12), not removed favorable-distribution exceptions.
Independent arbitrary-h tests use non-attained labels and common offsets near
both signed64 limits. Their success cannot rely on knowing a generator's true
potential. Simple original-cycle validation is separate from a planted sign.

After method choices, new mixed DAG/random/hidden/grid inputs were generated
with seeds 11474096 onward at 4096/about 100000 nodes and up to about 600000
arcs. Six-class differential fuzz uses 3000 fresh seeds starting 110110000.
Retained original chain18/fanout15 and unsplittable/positive-chord controls
remain in the records even when slower. No source or constant changed during
the final comparisons; source/binary/fixture hashes are recorded.

## 5. Tests

Build in `src/` with toolchain bin first on PATH and `sh build.sh`, exactly
the evaluation entrypoint. Unchanged flags: C++20, -O3, -DNDEBUG, -g, -Wall,
-Wextra, -Wshadow. No threads, global AVX2 requirement or new runtime library.
The warning-free build took 13.473083 CPU / 14.354071 wall seconds; records
`tests/round11/build.{json,log}`. Final solver SHA256:
`0650decf70b8865ad43fe635f4ecad51213a50f40eb8e2c76742297ce7a739c1`.

Frozen-source outputs, all accepted by the supplied checker:

| Suite | Accepted | Record |
|---|---:|---|
| Existing fixtures, SPLIB grid/random/DAG, numerical/boundary cases | 116 | tests/results/round11-final-fixtures.json |
| Structural/adversarial/DAG/SCC/variable-format cases | 133 | tests/round2/results/round11-final-structural.json |
| Fresh six-class exact BF differential fuzz | 3000 | tests/results/round11-final-fuzz.json |
| UBSan full236, chain36, fanout36, SCC full/direct90each, zero full/direct48each | 584 | tests/round11/numeric/final-summary.json |
| Actual full-program format/page/EOF/signed32/sparse-label boundaries | 213 | tests/round11/parser/boundaries.json |
| Forced guaranteed backstop | 108 | tests/round11/general/report.json |
| Forced late discovery-seed reconstruction | 120 | tests/round11/late/report.json |
| Quotient factor1, actual full-portfolio traced fallback | 600 | tests/round11/zeroquotient-budget/results.json |

Total 4874 accepted source-bound regression/variant outputs. Numerical suites
reach exact distance magnitude 8,798,240,493,568. All 48 direct zero cases
actually remove vertices and finish in the new kernel. No UBSan diagnostics,
incorrect distances/cycles, crashes or unexpected exits occurred. Forced
general uses FORCE_GUARANTEED and DISABLE_DAG_ORDER; inherited exact early
answers remain permitted. Forced late also disables the new quotient and
every earlier optional prefix; 104/120 cases must reach discovery reseeding.
Unused-static warnings occur only in disabled-stage test builds, not production.

The factor1 observer includes the **actual frozen main/header**, snapshots
both aliased seed/answer and cycle, and changes no return decision. Among 507
actual calls, 458 budget misses and 9 structural misses preserve the caller
state exactly; 40 quotient distance successes and 93 earlier/filter bypasses
complete the 600 cases. All full answers match independent BF and the checker.
The unchanged downstream portfolio demonstrably runs on actual budget failures.

Additional internal oracles are not counted as output accepts: 1000 actual-
source UBSan stable-CSR comparisons check row contents/order and restored labels
up to INT32_MAX; a separate auditor's 12000 arbitrary-h kernel trials check
exact distances, simple negative cycles or unchanged state on failure, including
factor1. Research filter trials add 1500 cases, with 1066 checker-accepted
certificates and 434 verified safe misses, including independent Kahn zero-DAG
checks on false gates. Reports and independent proofs are in
`tests/round11/parser/`, `research/round11/zeroquotient/` and
`research/round11/combined/audit.md`.

Final paired measurements use child user+system CPU, one pinned core per
solver process, alternating order and checker outside solver timing. These
are comparisons of the combined program, not isolated attribution to CSR or
quotient. Every answer and independent known safe distance vector is checked.

| Controls | Repeats | R10 CPU geo | R11 CPU geo | R10/R11 |
|---|---:|---:|---:|---:|
| Established mixed16 (+16 checked baseline warmups) | 3 | .030214675 | .029404079 | 1.0276 |
| Fresh mixed8 | 2 | .035202205 | .036119679 | .9746 |
| Fresh zero-core12 | 3 | .041018322 | .023083765 | 1.7769 |
| Retained chain18 negative control | 3 | .008219079 | .008565928 | .9595 |
| Retained fanout15 negative control | 3 | .007011096 | .007379895 | .9500 |

Records: `tests/round11/results/{mixed16,validation,zero12,chain18,fanout15}.json`.
398 timed paired outputs plus 16 baseline warmups all pass. Modular zero-core
cases gain roughly 1.94--2.76x; whole-zero-core gains 1.24x, but positive chords
lose and extra acquisition can dilute old contractions. Percent-level changes
are noisy and there is no known evaluated degree/zero-core distribution. Keep
this as a broader exact capability experiment, not a predicted official score.
Reproduction, aggregation and immutable evidence manifest:
`tests/round11/{README.md,summarize.py,final-summary.json,final-manifest.json}`.

## 6. Guarantee

Independent actual-source audit: `research/round11/combined/audit.md`.
`tests/round11/guarantee-boundary.json` checks all 15 final source/build files
against the frozen candidate: 12 inherited files are byte-identical to R10;
reversing only audited storage/integration/filter changes restores main and
full_scc exactly. The final general mapping/output suffix and direct-SCC
solver suffix are separately identical. The original graph and all backstop
weights retain the current guarantee's signed32 domain.

### Representation, storage and retained exact paths

`graph_types.h` and main's Input/Graph/Output/MinHeap use native vertex/arc
indices only under the **current explicit n,m<=2^31-1 guarantee**. External
counts/labels are validated before narrowing. uint32 offsets/counters, disjoint
UINT32_MAX sentinel and widened allocation arithmetic cover that domain.
Compression keeps source/every endpoint, omitting only isolated nonsource
vertices; Output restores exactly n original-label answers, including their
infinities. Comparison maps have at most n distinct keys, so cost O(m log(2n))
even with parallel arcs. Ordinary storage/output is O(m+n), and text scanning
costs O(input bytes), including whitespace/comments. Let B=2^31: a simple
original path plus one edge has magnitude at most nB<2^62, within Cost64 and
disjoint from INF=INT64_MAX.

The only storage change is an uninitialized trivial-object allocation before
complete writes. If c[u] is the row count, prefix sums give disjoint intervals
`[first[u],first[u+1])` partitioning `[0,m)`. Exactly c[u] scatter assignments
write both Arc members at cursor[u]++, covering each final slot once. Nothing
reads Arc storage before completion. `new Arc[m]` starts trivial object
lifetimes; no uninitialized member is read. Zero allocation/streaming early
answers have empty storage, and main consumes the early answer before CSR
access. There are no preserving resizes or Graph copies. Ownership/destruction
and total O(m+n) construction are established in
`research/round11/construction/overwrite/audit.md`.

Canonical/general SIMD and complete scalar parsing are otherwise unchanged:
feature dispatch, exact sign/range checks, failed-token rollback and owned
guard-page reads retain their accepted proof. Numeric-order DAG and streaming
paths reject negative self-loops and inconsistent direction; strict direction
is topological, and ordered tails permit raw relaxation before CSR. Every
accepted finite label is a source path and all required arcs were relaxed.
Main's nonnegative/source-reachable-nonnegative radix Dijkstra is exact.
Feasible-potential Dijkstra uses the unchanged reweighting identity and native
key bounds; 64-bit radix redistribution is at most 64 per inserted key, giving
O(64m+n) work. General indexed-heap Dijkstra has O((m+n)log(2n)) work.

### Source decomposition and exact filter

`full_scc.h::decompose_full_scc` is the retained iterative low-link DFS:
each cursor advances over an arc once, discovered vertices push/pop once,
active preorders stay separate from completed sink-first SCC IDs. Non-tree
arcs lower with pending target preorder; returned children propagate low.
A just-completed child has its own later preorder, so cannot incorrectly
lower its parent. Grouping passes are linear. Source closure, reachable arc
count/signs, component order and parent-before-child discovery are exact.
Discovery labels append one original arc along a simple tree path and fit64.
A reachable negative self-loop returns a valid witness immediately; main
handles it before any incomplete metadata.

The new gate changes none of these lowlinks/labels. Its `cursor[v]` test is
made only after v is known discovered, so the cursor is initialized. Live
cursors have bit31 clear; only finished rows get that bit and are never again
read by the traversal loop. Among discovered vertices, bit-clear targets are
exactly recursion ancestors. All discovery edges are zero-reduced under fixed
h, so a nonself zero back edge closes a zero tree cycle. Conversely this DFS
is also a DFS on the final zero-edge subgraph: removal of nonzero arcs removes
no discovery. Thus false means every zero SCC is a singleton, for which the
new kernel would reject anyway. The gate adds O(1) work per original edge/
vertex, with no new asymptotic storage. Its addition `h[u]+w` is safe64 by nB.

### Exact quotient distances and lifted cycles

`zeroquotient.h::bounded_zero_quotient` accepts a fixed finite h on the source
closure. Feasibility or optimality of h is **not** required. Reweighting
telescopes on every walk and preserves cycle sums. In an r=0 SCC, actual
zero-reduced paths connect every ordered pair. Internal nonnegative arcs can
be replaced by such paths at no greater cost; negative internal arcs remain
as self-loops. All crossing arcs, including parallels, retain actual original
provenance. Any quotient walk lifts through internal zero paths to an original
walk of equal reduced cost. Projecting an original walk can only lower its
cost by replacing omitted internal nonnegative steps. These two directions
prove equality of optimum source distances and preservation of negative-cycle
existence; arbitrary projected walk costs need not be equal.

Only source component starts finite, at zero. Every checked strict relaxation
appends a quotient arc to an attained source walk. Thus every finite quotient
label lifts to a real original source walk, with inverse cost
`dQ[c]+h[v]-h[source]`. All reweight/reconstruction comparisons begin in128;
unrepresentable values or sentinel collision cause a clean miss. Before a
distance commit, all reached labels are finite, source is zero, and every
original inequality is verified in128. Attainment gives true distance<=label;
telescoping inequalities give label<=every source path cost. Hence labels are
exact, unreachable nodes stay infinity, and no negative reachable cycle can
be hidden by a distance certificate.

Predecessor/color traversal extracts a simple quotient cycle of actual stored
arcs and checks its signed128 reduced sum. For each component on that cycle,
the incoming original head is its entry and the outgoing original tail its
exit. BFS restricted to internal zero arcs yields one simple entry-to-exit
path. Emit its vertices once, then the actual outgoing arc. Distinct quotient
components have disjoint members, so no vertex repeats in the lifted original
cycle. The closing entry is not emitted twice. A quotient self-loop uses one
zero path from head to tail; entry==exit uses a zero-length path and emits one
vertex. Original steps are real stored arcs, all vertices are source-reached,
and the exact original signed128 sum must be negative before swap. The
checker's minimum-parallel convention can only lower that negative sum.
No approximate reduced witness is printed.

All false paths leave answer, immutable h and caller cycle unchanged. Only a
complete certificate swaps a local candidate into a public vector, with no
subsequent possible false return. This includes h/answer aliasing, failed
lifting, arithmetic overflow, insufficient contraction and budget failure.

### Deterministic added work and retained portfolio

Zero-Tarjan, membership/reduced-arc construction, private initialization and
one final distance certificate are O(m+n). Quotient arcs<=m and vertices<=n.
Tagged preorders cannot collide with NO_VERTEX because pre<=2^31-2. Native
offsets remain in the original ranges. The fixed correction limit is
64(qN+qM+1); even allowed compile-time factor1024 gives a product below 2^42.
Every iterative queue pop, arc scan, color reset/root/path/extraction/recolor
visit is charged. Queue membership is unique with capacity qN+1. No negative-
cycle convergence assumption is used. A lift is attempted at most once: it
immediately succeeds or abandons. BFS scans distinct components, so all
uncapped lifting/path reconstruction totals O(m+n), not O(n) per component.
Even a sum of n signed64 reduced weights fits128 (magnitude<2^94). Original
lifted-cycle sums have the smaller signed32 bound. Geometric vector growth,
deallocation and all failures are also O(m+n). Thus the added stage is
deterministic O(m+n) time and space on **every** input.

Main calls the quotient while discovery seeds are still fixed. A miss adds
no label/witness state to the old portfolio. Thereafter the unchanged forest/
chain transformations use exact original-path provenance and 64N charged
reduced work plus one linear expansion/certificate each. Adaptive DAG
potential makes at most four linear attempts; direct full-SCC correction
has summed 32(Vc+Oc+1) caps. Ordered4N resets before warm GR64N, preserving
the attained-label/INF invariant on every failure. Later discovery reseeding
restores simple source paths, tree repair and queue methods keep 8N/32N caps,
and SCC rescue has at most four linear phases. Every accepted result is an
original certificate/witness. FORCE_GUARANTEED omits these optional methods;
DISABLE_ZERO_QUOTIENT also disables its acquisition filter. No unbounded
Bellman--Ford/SPFA escape is introduced. Detailed unchanged stage proofs are
in `rounds/10/proposal/rationale.md`, Part 6, and its cited R9 proofs.

### Retained expected near-linear Las Vegas backstop

The unchanged final main suffix maps source-reached vertices bijectively and
deduplicates parallel arcs by minimum using ordered maps, O(m log(2n)). It
passes original signed32 weights, never composed64 weights, to guaranteed.h.
This preserves distances and negative witnesses. The byte-identical
`guaranteed.h`, `restricted.h` and `weight.h` implement the accepted algorithm
based on **Negative-Weight Single-Source Shortest Paths in Near-Linear Time:
Now Faster!**, first author **Karl Bringmann**, **2023**, with Cassis and
Fischer. Full retained scaling/probability arguments are in
`rounds/03/proposal/rationale.md` and `rounds/09/proposal/rationale.md`, Part 6.
The code boundary is checked this round rather than inferred from the name.

Briefly, `restricted.h::Solver::{solve,lazy,decompose,run}` and
restricted_potential maintain attained all-source walks and require final
feasibility. Restricted promises are minimum arc -1 and cycle mean>=1;
exact SCC/diameter certificates preserve them. For
L=ceil(log2(max(n,2))) and lambda=L+1, complete trials charge at most
2^20(m+n+1)lambda^3, including randomness. Independent OS random words and
exact block-geometric radii bound expected path-cut hits by 80L. Good
recursion shrinks size*kappa by 3/4, giving at most 6lambda levels with
per-level disjoint size<=2(m+n+1). Good-prefix expected work is below
72000(m+n+1)lambda^3<2^18(m+n+1)lambda^3. The retained Markov/classification/
radius-tail analysis gives success probability>1/2. Off-promise or failed
trials are bounded and restart; no invalid potential is accepted.

`guaranteed.h::no_negative_oracle` scales by 4n and makes certified
ceil(residual/unit)+1 restricted calls until negative residual magnitude<=3.
A negative original simple cycle would then have sum<=-4n and >=-3n, a
contradiction. Clamp negatives, solve exactly, inverse-scale by signed floor
division and certify. Amplified success is at least 31/32 on graphs with no
negative cycle. The outer wrapper uses n^2+1 scaling, bounded amplified
threshold search and certified upper endpoints. With constant probability
all decisions are right. At a true negative-cycle threshold T>n, the [0,n]
reduced filter retains a zero cycle, and every retained cycle obeys
`(n^2+1)w(C)<=(n-T)|C|<0`. extract_cycle independently verifies its simple
forward original negative sum; failed bounded trials restart. Otherwise a
verified feasible potential permits exact indexed-heap source Dijkstra and
inverse reweighting. Randomness affects running time, never answer validity.

Checked512 arithmetic in weight.h retains the conservative magnitude bound
below 2^320; general operation budgets are unsigned128. The retained expected
bound is

    O((m+n) log^3(2n) H^2 log^2(H+2)), H=log(2n)+log(2W).

The effective signed32 negative bound can be taken in [2,2^31], so this is
within O((m+n) polylog(n) log W). Parsing/output add their unavoidable byte
costs; every new speculative operation is deterministic O(m+n). The complete
program remains one process/thread on one CPU core and meets the current
correctness and expected-running-time guarantee on every valid input.
