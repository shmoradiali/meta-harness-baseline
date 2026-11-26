# Round 10 rationale

## 1. Starting point

Started from accepted round9:
/home/jyonggang/meta-harness-code/runs/search-negsssp/rounds/09/harness.
Hereafter rounds/ denotes that run's rounds directory. R9 passed60/60 official
runs, CPU geometric mean .1602s, speedup3.9393x round1, maximum RSS46.3MB.
Unrounded R8/R9 ordinary records give .171375723/.160224724s,1.069596x
(6.51% less CPU). Reproducible latest-record extraction and complete profile
paths are in research/round10/{extract_profiles.py,profiles.md,profiles.json}.

This is an **experiment**, not a claimed uniform improvement. The principal
hypothesis is that R9's chain contraction can be generalized to unique-incoming
branching forests without fill explosion. A second hypothesis replaces Gabow's
candidate-root stack with iterative low-link SCC acquisition at the remaining
DFS hotspot. We also implemented dynamic active-block correction and SIMD
admissibility microblocks; their negative controls favor keeping original GR
and ordered scheduling. Final mixed time is essentially flat, new branching
controls improve strongly, and old chain controls regress modestly. These
tradeoffs are retained for the next round rather than hidden by a selector.

## 2. Changes

### Unique-incoming fanout-forest contraction

Code: new src/fanout.h::bounded_fanout, called in src/main.cpp::main just
before the unchanged R9 chain method and inside FORCE_GUARANTEED's optional
block. Source: own analysis extending R9's exact chain transformation.
Evidence: R9 planted profiles still spend42–48% in GR,9–10% in ordered and
16–19% in unsuccessful DAG attempts; e.g.
09/evaluation/problem_planted-long-1e6-2-c1/profile-001/profile.json.
R9's new chain method is sampled only once in all20 profiles, so no hidden
degree distribution or official chain benefit is assumed.

Retain source and every reached vertex whose **global original indegree is
not one**. Suppress other reached vertices even if they branch or are sinks.
Unique predecessors form outward forests rooted at retained vertices. Compute
each forest prefix once; each original arc entering a retained head produces
one reduced arc from the tail's retained owner. Reduced arcs are at most m,
not a Cartesian product of paths/leaves. Composed weights remain signed64;
the original signed32 graph is untouched.

The reduced source problem uses checked64 Pape correction with fixed
64(k+l+1) charged-work cap. Reconstruct each suppressed distance from its
owner and exact path offset; accept only original source0/finite reach/all
triangle inequalities in128. A simple reduced negative cycle chooses only
one outgoing reduced arc per retained root. Although arbitrary arcs from one
root can share prefixes, selected paths from different roots have disjoint
interiors. Lift the cycle, independently check distinctness and every original
step, sum minimum parallel-arc weights in128, and commit only if negative.
Any miss falls through to the original graph/portfolio.

Selection is structural and uniform: a cheap necessary test skips when every
reached nonsource outdegree is one; after global indegrees, require at least
one actually suppressed non-chain vertex and at least1/8 of reached vertices
removed. This preserves R9's pure-chain method. Allowing all chains and deleting
the old kernel was also tested, but was neutral (.9965x on mixed16) and not
adopted. The distance-only prototype lost on negative cases; proper cycle
lifting changes fresh15 from1.2829x to1.5894x in a matched comparison.

Expected effect: avoid repeated traversal of branching unique-parent trees
without repeated prefix expansion. Isolated frozen-prefix mixed16 is neutral
(1.0074x), original chain18 .9989x, and fresh branching15 gains1.6766x.
Final combined-source branching15 gains1.6313x. These do not predict that
unread official inputs contain these forests. Source/configurations/negative
controls and independent proofs: research/round10/elimination/{README.md,
guarantee.md,audit.md}.

### Iterative low-link SCC acquisition

Code: src/full_scc.h::decompose_full_scc only. Source: own implementation and
analysis of standard Tarjan-style low-link DFS using R9's existing graph and
consumer interface, not a new SCC/SSSP theorem. Evidence:
09/evaluation/problem_bad-bfct-1e6-2-c1/profile-001/profile.json spends61.6%
in source SCC acquisition and99/232=42.7% of all samples at Gabow root/tag/pop
lines42–43. Bad-GOR2 spends51.8% in SCCs. These are sampled attribution,
not isolated instruction timings.

Keep the disjoint active-preorder/completed-ID component encoding, source DFS
order/seeds, reached metadata, sink-first IDs, and member interface. Replace
candidate roots with a low-link array. Active non-tree arcs use target preorder;
returned children propagate low links. If a child just completed an SCC, its
low equals its own later preorder, so the unconditional parent minimum cannot
change the parent's low. No recursion. The direct component source solver
after acquisition is byte-identical to R9.

Expected effect: trade root-stack branching/pops for low-link minima and memory
writes. Isolated mixed16 gives1.0240x, independent SCC18 gives1.0160x, with
fan-chain1.2555x but many neutral cases. Combined final chain18 is .9515x,
while final SCC18 is1.0211x. Thus the new traversal has a real cost tradeoff;
do not claim that eliminating a sampled hotspot guarantees a universal win.
Keep as a decomposition alternative this round; next official profiles will
decide whether to retain/change it. Details: research/round10/tarjan/README.md,
with independent final-source proof in tarjan/audit.md.

### Implemented but rejected: dynamically active vertex blocks

Source: own analysis of full ordered-prefix scans; code/proof/configurations:
research/round10/frontier/{README.md,guarantee.md}. Implemented a hierarchical
64-bit dirty-vertex bitmap with successor/predecessor extraction, a FIFO agenda
of locally drained64-vertex blocks, and a lazy-current-word bitmap that avoids
rebuilding ancestors for propagation within one word. These are different
frontier representations, not just new fixed pass counts. All use checked
attained labels, explicitly bounded work, exact witnesses/certificates, and
the strong every-false warm-GR contract.

Mixed16 ratios are .9876/.9829/.9898x; fresh12 bitmap/FIFO .9594/.9087x.
An approximately25s CPU22 overlap with another agent's correctness tests may
affect these exploratory measurements, so percent-level effects are not firm.
The larger schedule tradeoff remains informative: FIFO blocks gain about1.43x
on shuffled block backbones but can lose about3x on naturally ordered ones,
because approximate block activations outrun tight-path successors. No identity
selector is added to recover favorable cases. Preserve original ordered4.
Six thousand direct trials check exact successes or clean misses/attainment;
600 full cap1 answers pass; ordinary/lazy bitmap oracles each pass780000 UBSan
probes. Results are in frontier/results/summary.json.

### Implemented but rejected: SIMD admissibility microblocks

Source: own analysis of frozen-label GR DFS, targeting
09/harness/main.cpp:521,545 and checked arithmetic at:477. New research-only
gr_simd.h classifies four outgoing arcs with AVX2 destination gathers, exact
overflow/sentinel checks and admissible/strict masks. Twelve-byte DFS frames
retain pending bits while descendants run; scalar tails avoid overreads.
Reverse-finish relaxation still uses original arcs. Each group prepays at
most four bit visits; the whole method has a fixed64N cap and exact original
certificates. A scalar-mask variant isolates the frame representation.

Mixed16 ratios .9834x and1.0023x are inconclusive, but long/zero rings repeatedly
lose10–11%; fresh8 loses to .9151x. Scalar masks also lose about5% on the rings.
Gathers/permutations/mask management did not repay branch removal. Reject both
in favor of unchanged scalar GR. All272 timed answers plus32 warmups pass.
An independent classifier oracle passes1006591 UBSan cases including guarded
page tails;3500 direct cold/warm BF/checker answers include3383 kernel successes
and117 clean misses. Full proof, sources and timings:
research/round10/gr_simd/{README.md,audit.md}. No SIMD-GR code enters src/.

## 3. Earlier changes

Official R8/R9 records, rather than local predictions:

| Family | R8 seconds | R9 seconds | R8/R9 |
|---|---:|---:|---:|
| Acyclic negative |.085261|.067350|1.2659|
| Augmented GOR / RD |.124635 / .173991|.127888 / .164712|.9746 /1.0563|
| Bad BFCT / GOR |.137650 / .119303|.143863 / .111460|.9568 /1.0704|
| Hard grid |.115916|.094534|1.2262|
| Planted long / zero |.349330 / .345547|.355790 / .360262|.9818 / .9592|
| Random NC / potential |.252752 / .203500|.236800 / .170825|1.0674 /1.1913|

* **Keep broader SIMD parsing and scalar fallback.** General SIMD is visibly
  sampled on acyclic/grid/random graphs; scalar Input::integer has zero samples
  across all latest profiles. Acyclic/grid/random-potential supply91.37% of
  the logarithmic aggregate improvement. The parser hypothesis is supported;
  no R10 parser retuning is needed.
* **Keep numeric-order DAG certificates, distinguish their paths.** Both
  acyclic profiles and bad-GOR1 bypass source SCCs, but still sample CSR scatter
  at main.cpp:275. Thus the monotone-CSR certificate, not no-CSR streaming,
  executes in those sampled runs. Keep streaming for its independently tested
  structural capability; do not attribute official gains to an unsampled path.
* **Keep chain contraction as a conditional capability, extend it rather than
  claim an official win.** Only one chain sample appears (randomPot1,.57%).
  Prior relabeled rings/subdivision controls remain evidence of correctness
  and conditional speed, not of a favorable evaluated degree distribution.
* **Keep ordered-to-warm GR and direct SCC correction.** Planted work still
  reaches unchanged GR and regresses slightly in R9. This round's dynamic
  frontiers/SIMD attempt target that cost but do not beat the existing schedule
  broadly. Hard grids still finish in direct SCC solving, before ordered/GR.
* **Keep adaptive DAG potential, radix/native representation, source seed
  invariants, and the exact backstop.** Successful potential plus radix remains
 44–57% on augmented inputs. Failed DAG16–19% on planted and23% on random
  potential is a cost, not justification to delete successful behavior globally.
* **Do not revive earlier negative universal prefixes.** R5 LCT/tree pivots and
  heap batching, R6 early reduced-SCC feedback/global relabeling, R7 multiscale
  Pape, R8 simple policies, and R9 incoming pull have preserved negative records
  in their respective research/round0*/README.md files. R9's aggregate gain
  cannot validate algorithms absent from its submission. This round's new
  forest quotient is neither incoming pull nor potential feedback.

## 4. Overfitting check

No evaluated input was read. Only permitted timing/profile/source records and
own graphs were used. src/ contains no instance names, evaluated dimensions,
fingerprints, benchmark seeds, stored answers or per-family settings. Global
degree counts, suppression fraction and exact source reachability are actual
input structure. Constants64 and8 are uniform, not selected using an identity.
Tarjan processes every graph requiring source decomposition, not just a named
adversarial family. Main retains certified early nonnegative/DAG behavior.

Controls randomize labels, arcs and source; include shared prefixes, binary
forests, branching spines, pure chains, uncompressible four-way cores, parallel
arcs, full signed32 weights, zero/positive/negative cycles and outside incoming
arcs from unreachable components. The latter must conservatively prevent
suppression. Negative cycles are validated in original input weights, never
inferred from a generator's planted sign. Original chain18 and SCC18 controls
are retained with their losses as well as gains.

After source freeze, regenerated DAG/potential/hidden/grid inputs at4096/about
100000 nodes, fresh seeds10474096 onward and up to600000 arcs. Potential/grid
vectors also match independent exact expectations. No selector was introduced
to recover the observed ~1% mixed or ~5% chain loss. Direct numerical drivers
confirm the actual fanout branch runs; earlier parser/stream shortcuts cannot
silently account for those tests.

## 5. Tests

Build: in src/, with toolchain bin first on PATH, sh build.sh. Unchanged flags
C++20 -O3 -DNDEBUG -g -Wall -Wextra -Wshadow; no threads, global AVX2 or external
runtime dependency. Warning-free build:12.485994 CPU/13.183108 wall seconds.
Record: tests/round10/build.{json,log}. Final solver SHA256:
ec7ed782c16f622f503105ead1b8037d2c659ba6c871ae1988e015e5c86a82e8.

Frozen-source whole-program outputs, all official-checker accepted:

| Suite | Accepted | Record |
|---|---:|---|
| Existing fixtures, SPLIB grid/random/DAG and boundary graphs |116|tests/results/round10-final-fixtures.json|
| Structural/adversarial/DAG/SCC/variable-format cases |133|tests/round2/results/round10-final-structural.json|
| Fresh six-class exact BF differential fuzz |3000|tests/results/round10-final-fuzz.json|
| Numerical UBSan, full236 +chain36 +fanout36 +full/direct SCC90each |488|tests/round10/numeric/final-summary.json|
| Full-program page/EOF/signed32/sparse-label format boundaries |213|tests/round10/parser/boundaries.json|
| Forced guaranteed backstop |108|tests/round10/general/report.json|
| Forced late discovery-seed reconstruction |120|tests/round10/late/report.json|
| Fanout cap1 full traced fallback |600|tests/round10/results/fanout-budget1.json|

The cap1 test records241 actual budget failures,270 fanout distance successes,
38 earlier exact shortcuts and51 structural misses. Every final answer matches
BF/checker. Its test-only forwarding observer logs existing optional stats;
it neither edits src/ nor changes decisions/labels/returns. An initial coverage
assertion lacked logging despite600 accepted answers; the final observer replay
supersedes that instrumentation run. False cycles are empty, including during
predecessor extraction. Direct fanout36 tests have zero misses and verify actual
branching suppression. Magnitudes reach4.398T for full distances and±8.796T
for composed paths. UBSan produces no diagnostics.

Forced general builds use FORCE_GUARANTEED and DISABLE_DAG_ORDER; inherited exact
early answers remain allowed. Forced late builds additionally disable fanout,
chain, DAG potential, direct SCC, ordered and GR;106/120 must reach discovery
reseeding. Production build is clean; unused-static-function warnings occur
only with these test-only disabled stages.

New decomposition independently passes263714 exhaustive source-graphs through
four vertices plus10000 signed32-extreme random graphs under UBSan: Kosaraju
partition, BFS metadata, exact recursive DFS discovery/seeds, sink-first order
and member layout. These are **metadata oracles**, not273714 official output
checks. Report: research/round10/frontier/results/tarjan-oracle-final.json.
The prototype also passes1200 separate metadata+whole-BF/checker graphs.

Final paired measurements: child user+system CPU, one pinned core per solver,
checker outside timing, alternating order. No source changed during a run.

| Suite | Repeats | R9 CPU geo | R10 CPU geo | R9/R10 |
|---|---:|---:|---:|---:|
| Established mixed16 (+16 checked warmups) |3|.0268955|.0270611|.9939|
| Fresh mixed8 |2|.0325665|.0329174|.9893|
| Fresh branching fanout15 |3|.0109051|.00668475|**1.6313**|
| Original chain18 negative control |3|.00734143|.00771528|.9515|
| Independent SCC18 |3|.00971589|.00951471|1.0211|

Records: tests/round10/results/{mixed16,validation,fanout15,chain18,scc18}.json;
434 timed answers plus16 warmups, all checked. These are **local comparisons**,
not official R10 scores. Short times vary, and combined results do not isolate
Tarjan from contraction/extra degree scans. Keep this round as a broader
capability experiment, not a claim of geometric-mean improvement on all graphs.
Reproduction and immutable report manifest: tests/round10/README.md.

## 6. Guarantee

Independent final-source proof: research/round10/tarjan/audit.md; forest proof
and second audit: research/round10/elimination/{guarantee.md,audit.md}.
tests/round10/guarantee-boundary.json proves eleven inherited modules/build
script byte-identical to R9. Removing only the fanout include/call restores
main.cpp exactly; full_scc.h's direct-solver suffix is unchanged. The following
covers the changed boundaries and the retained complete expected bound.

### Representation and exact retained paths

graph_types.h and main::{Input,Graph,Output,MinHeap}: current n,m<=2^31−1
justify uint32 IDs/counts/CSR offsets with UINT32_MAX disjoint sentinel.
External fields are validated before narrowing. Prefix +1 allocation widens
first; heap child arithmetic is checked before multiplication. Compression
retains source/every endpoint and omits only isolated nonsource vertices;
Output restores exactly all declared labels/infinities. Cost is O(m log(2n))
for ordered sparse maps, O(m+n) for storage/output, O(input bytes) to parse.
Let B=2^31; original simple paths have magnitude<2^62 and fit signed64/INF.

The byte-identical canonical/general SIMD and scalar parsers retain R9's exact
digit/sign/range checks and feature dispatch; failed attempts preserve pointers
and all speculative reads stay inside owned guard pages. Certified numeric
DAG/streaming branches reject negative selfloops or mixed orientation; strict
numeric direction is topological and ordered tails additionally allow raw-arc
relaxation without CSR. Finite DAG sums plus one edge have magnitude<=nB<2^62.
Owned early vectors are consumed before any CSR access. Each branch/rejection
is fixed O(m+n), with exact original output restoration.

main::{dijkstra,potential_dijkstra} and radix_heap.h are exact ordinary or
feasibly reweighted Dijkstra. Monotone keys are nonnegative and<2^63; stale
entries scan nothing and each redistributes at most64 times: O(64m+n) work.
All these paths and their previously accepted proof are unchanged.

### New low-link acquisition

full_scc.h::decompose_full_scc uses an explicit DFS-frame stack and per-vertex
cursor. Discover only unseen vertices; each discovery appends an original arc
to the parent's simple source-tree path. Thus reachable order is exact and
parent-before-child; seeds fit64 even on negative-cycle inputs. A reached
negative selfloop is an immediate valid witness, consumed by main before any
incomplete component metadata. Otherwise each reached outgoing arc is counted
once, and reached_negative is exact.

Pending vertices retain immutable tagged preorders. Initially low[u]=pre[u];
active non-tree arcs lower it with target preorder and returned unresolved
children propagate their low. These are the low-link DFS invariants: low[u]
records the earliest pending preorder reachable below u through the processed
DFS subtree and an active return. Finishing low[u]=pre[u] roots exactly one
maximal SCC, popped from pending through u. Completed-child propagation is
harmless because low[child]=pre[child]>pre[parent]>=low[parent]. Separate low
storage is never overwritten with component IDs. Edges to completed SCCs do
nothing. A popped SCC can have no outgoing arc to a different still-pending
SCC, or its root test would be prevented; completion IDs are therefore sink
first. Grouping remains valid for the inherited direct solver and singleton
topological answer. Every reached nonself intercomponent arc decreases ID.

Assigned preorder/ID<=n−1<=2^31−2: active tags span0x80000000..0xfffffffe,
completed IDs have high bit clear, unseen is0xffffffff. Check unseen first;
no sentinel collision. Final counters<=INT32_MAX, cursors/offsets<=m and all
allocations fit the established native ranges. Every vertex enters/leaves
each stack once and every arc advances one cursor; group/prefix passes are
linear. Deterministic O(m+n) time, O(n) storage, no recursive C++ stack.

### New forest quotient and exact answers

fanout.h::bounded_fanout receives complete reached metadata, after the early
negative-selfloop branch. Source is always retained. A suppressed reached
vertex has exactly one global original incoming arc, whose tail is reached.
Following unique predecessors must terminate at a retained vertex: an
all-suppressed cycle has all incoming arcs internal, so cannot be entered from
retained source. Parallel and unreachable incoming arcs are counted separately
and only conservatively prevent suppression. Hence forests rooted at different
retained vertices are disjoint, though paths inside one forest can share prefixes.

The stack traverses each suppressed vertex once, records retained owner,
original parent and exact source-root offset, and scans each reached arc once.
Each retained-head arc becomes one actual root-to-tail path plus original
terminal arc; exactly removed arcs enter suppressed nodes, so reduced edges
=M−removed, never negative or more than m. Every source-to-retained original
walk decomposes into these reduced arcs. No approximate/fill arc is invented.
Each offset/composed path has at most n signed32 terms, magnitude<2^62;
construction still checks64 overflow. Composed lengths never enter Arc32 or
the guaranteed restricted solver.

Reduced source0/others INF plus checked additions preserve actual source-walk
attainment even for long repeated walks. Queue exhaustion is not trusted alone:
reconstruct every reached label as retained d[owner]+offset, check addition and
positive-INF collision, require all finite and source0, then verify every
original triangle inequality in128. Unreached entries remain INF. Attainment
gives true distance<=label; telescoping inequalities gives label<=every source
path cost. Negative reached cycles cannot satisfy all inequalities. Thus every
distance answer is exact, regardless of scheduling or convergence.

Predecessor colors find a simple reduced cycle on actual reduced arcs; sum
in128 and require negativity. Each retained tail appears once, so exactly one
forest path per root is selected; distinct-root interiors cannot overlap.
Reverse parent tracing appends each retained start and its suppressed path,
excluding the next retained head. This produces a simple original directed
cycle in the reached set, including one-node reduced selfcycles. Independently
reject repeated original vertices, require a real arc for each step and sum
minimum parallel weights in128. This sum is no larger than the selected reduced
negative sum, and is explicitly checked negative. Only then swap public cycle.
Every false return leaves cycle empty, including partial extraction/expansion.

### Added work, false-state contract, and original portfolio

Degree selection/maps, forest construction, reconstruction and final distance
certificate are fixed O(m+n) passes. A reduced trial charges all queue pops,
arcs, color resets/roots/paths/extraction/recoloring against64(k+l+1). Every
iteration charges. uint64 products/next thresholds fit under n,m bounds and
statically limited factors<=1024. Queue membership is unique in k+1 slots.
Cycle expansion happens at most once and immediately succeeds or fails; selected
paths total O(n), and original certification scans outgoing rows of distinct
candidate vertices, at most m arcs. Thus even uncapped expansion/validation is
separately O(m+n), never repeated per queue attempt. Total deterministic time
and storage O(m+n) on every input, including negative cycles and every miss.

A miss may leave partial answer labels, but they are not trusted: chain has
its independent labels/certificates; DAG potential owns phi and resets source
Dijkstra; direct SCC initializes when it runs; ordered always resets before
any possible false. GR receives warm=true only after actual ordered correction,
whose every-false attained-walk/INF contract is unchanged. With ordered disabled
GR resets cold. Later discovery reseeding regenerates simple paths; SLF and
general mapping reset independently. FORCE_GUARANTEED omits fanout/other optional
stages. DISABLE_FANOUT supports forced-fallthrough tests without altering any
other method. No stale witness can be accepted by a later potential result.

The retained chain has fixed64N reduced work plus linear expansion/certificate;
DAG potential at most four linear attempts; direct component correction has
summed32(Vc+Oc+1) caps; ordered4N and GR64N have checked stores, exact witnesses
and mandatory original certificates. Tree repair/SLF keep8N/32N caps and SCC
rescue at most four linear phases. No convergence assumption or unbounded
Bellman–Ford/SPFA escape is introduced. Main's original exact nonnegative,
selfloop and singleton-SCC answers retain their correctness. These interfaces
and the detailed R9 proof are in rounds/09/proposal/rationale.md Section6.

### Retained expected near-linear Las Vegas backstop

main's final suffix maps the reached graph bijectively, keeps minimum parallel
arcs by ordered maps O(m log(2n)), and uses original signed32 lengths. This
preserves distances/negative witnesses. guaranteed.h and restricted.h are
unchanged from accepted R9, implementing the inherited BCF-based algorithm:
**Negative-Weight Single-Source Shortest Paths in Near-Linear Time: Now Faster!**,
first author **Karl Bringmann**, **2023**, with Cassis and Fischer. Full earlier
scaling/probability proof is retained in rounds/03/proposal/rationale.md and
rounds/09/proposal/rationale.md Section6; the code boundary is independently
byte-compared this round, not assumed from a similarly named algorithm.

restricted.h::Solver::{solve,lazy,decompose,run}, restricted_potential use
attained all-source walks and final feasibility. Restricted promise is minimum
arc−1 and cycle mean>=1; exact SCC/diameter certificates preserve it. With
L=ceil(log2(max(n,2))), lambda=L+1, complete trials cap2^20(m+n+1)lambda^3,
including random work. Independent OS random words and exact block-geometric
radii give expected path cut hits<=80L. Good recursion shrinks size*kappa by3/4,
at most6lambda levels with per-level disjoint size<=2(m+n+1). Good-prefix expected
work<72000(m+n+1)lambda^3<2^18(m+n+1)lambda^3; Markov/classification/radius-tail
bounds yield success probability>1/2. Off-promise/failed trials are bounded and
restart; no invalid potential is accepted.

guaranteed.h::no_negative_oracle scales by4n and uses certified
ceil(residual/unit)+1 restricted calls until negative residual magnitude<=3.
A negative original simple cycle would imply sum<=−4n but>=−3n, impossible.
Clamp negatives, solve exactly, recover by signed floor division and certify.
Amplified success is>=31/32 when no negative cycle exists. The outer wrapper
uses n^2+1 scaling, bounded amplified threshold search and certified upper
endpoints. With constant probability all decisions are correct. A real negative
cycle has true threshold T>n; at that threshold the [0,n] reduced filter retains
a zero cycle, and every retained cycle obeys(n^2+1)w(C)<=(n−T)|C|<0.
extract_cycle independently verifies the simple forward original negative sum;
failed bounded trials restart. A feasible potential instead permits exact
indexed-heap source Dijkstra and inverse reweighting. Randomness affects only
running time, never correctness.

weight.h's checked512-bit arithmetic keeps the inherited conservative magnitude
bound<2^320; general budgets use unsigned128. The conservative expected bound is

    O((m+n) log^3(2n) H^2 log^2(H+2)), H=log(2n)+log(2W).

The effective signed32 negative bound satisfies2<=W<=2^31, so this lies within
O((m+n) polylog(n) log W). New Tarjan acquisition and the forest prefix add only
deterministic O(m+n) work/space. The solver remains one process/thread, reads
only input/its allowed runtime environment, and preserves the required complete
correctness and expected running-time guarantee on every valid input.
