# Round 13 rationale

## 1. Starting point

Started from the accepted Round 12 program at
`/home/jyonggang/meta-harness-code/runs/search-negsssp/rounds/12/harness`.
Below, `rounds/` means the supplied historical records. R12 passed all 60
official runs with its guarantee accepted. Its geometric-mean CPU time was
0.164228824 seconds, versus R11's 0.161979323 and R9's 0.160224724. Thus R12
was **1.39% slower than R11**, despite favorable local controls. It achieved
3.8432x R1 speedup and 46.5 MB maximum RSS. Exact extraction, source hashes,
ordinary verdicts and profile paths are in
`research/round13/{profile_extract.py,profiles.json,profiles.md}`.

This round is a **different exact structural-method experiment**: reduce a
graph with few DFS back arcs to a constant-size portal interface over a DAG.
It is not another queue ordering or a small retuning of the incumbent. The
hypothesis is that a few exact topological passes can replace repeated label
corrections and long hidden-negative-cycle searches. The counter-hypothesis is
that many portal closures cost more than the incumbent's successful prefixes.
Both effects appear in the retained local results; an official speedup is not
claimed in advance.

## 2. Changes

### Exact DFS-feedback portal kernel

Code: new `src/feedback.h::bounded_feedback_portals`, called once in
`main.cpp::main`, after exact reachable nonnegative/DAG exits and before the
zero quotient. Source: **own analysis**, 2026. The new method's detailed proof
is `research/round13/feedback/guarantee.md`; an independent review is
`research/round13/profiles/audit.md`.

Delete all proper DFS back arcs, provided there are at most eight. The remainder
is a DAG in reverse DFS finish order, ignoring nonnegative selfloops. All
discovery-tree arcs remain, so it still reaches the whole original source
closure. Source plus the removed arcs' endpoints give at most seventeen
portals. Compute exact signed64 DAG shortest distances between portals, retain
the actual removed arcs, and solve only this fixed-size core with signed128
Bellman--Ford. There is no graph-sized unbounded Bellman--Ford escape. A final
multi-source DAG pass produces original source distances. Before publishing,
require source zero, finite labels on every reached vertex, and every source-
reachable original-arc triangle inequality in128; every tentative label is an attained
original walk.

A negative core cycle is not printed as a list of portal endpoints. Recompute
each closure path with original CSR predecessor arc IDs, append actual removed
arcs, and stream the resulting negative original closed walk through simple-
path loop erasure. Emit only an exposed negative simple original cycle;
erase a closed segment only after proving it nonnegative. Overlapping paths,
parallel arcs and a source outside the returned cycle are supported.

All scratch labels and witnesses are private. Structural, range, budget or
certificate misses preserve **both** caller vectors, even a nonempty caller
cycle. The main call releases unused feedback metadata and continues with
the original labels. Acquisition and the call are omitted together under
`DISABLE_FEEDBACK_PORTALS` or `FORCE_GUARANTEED`.

The interface cap eight and work factor256 are fixed for every input. In
addition to the fixed-pass linear bound, all repeated scans/lift steps have a
256*(stored n + reached m + 1) budget. No composed64 arc ever enters original
Arc32 storage or the guaranteed scaling solver. Expected effect: gains on
very small interfaces and hidden cycles, possible losses at the cap, cheap
declines on many-back-arc graphs. The frozen experiment retains all these
controls instead of choosing a graph size/name setting to suppress losses.

### Fused acquisition with dead-lowlink storage

Code: `src/full_scc.h::FullSCCData` and `decompose_full_scc`. Source: own
analysis, extending R12's shared full/zero DFS. Record at most eight nonself
arcs to already discovered vertices whose private row cursor has not been
marked completed. These are actual DFS ancestors, not merely vertices still
pending on Tarjan's component stack. On the ninth back arc, clear the bounded
list, decline the method, and skip later acquisition target-cursor loads.

After a frame finishes, first perform the inherited zero processing, original
SCC root pop and **last** child-lowlink propagation to its parent. Only then
overwrite that dead `low[u]` with finish rank. Future non-tree arcs inspect
component preorder, not the finished vertex's low slot; zero links have their
own `zlow`. Move the old low vector into metadata only for an eligible nonempty
interface. There is no second DFS or new rank allocation on an over-cap miss.
The existing zero completion tags are unchanged; with zero acquisition disabled,
mark completed cursors explicitly for the feedback classifier.

Evidence motivating measurement: R12 retained source-SCC rows remain prominent
on adversarial graphs, including 65.7%/53.6% on the second BFCT/GOR profiled
inputs; ordered/GR work remains on planted and random cases. These samples do
not establish a favorable back-arc count or isolate acquisition costs.
`runner/program.py` retains only top40 function/source rows and top20 call
paths: an absent row does **not** mean no invocation, success or samples.
Expected effect is constant per-arc/per-finish overhead, avoiding an additional
linear acquisition pass on eligible inputs. Original and zero partitions,
IDs/member order, source tree seeds and reached metadata must stay identical.

### Alternative explored, not submitted

`research/round13/negative_portals/` tests a different exact interface: at most
sixteen total portals, including the source and every distinct endpoint of
original negative arcs, with nonnegative Dijkstra closures and the same fixed-
core/lift principle. Source: own analysis.
Unlike R5's negative-edge batching it solves the whole fixed interface exactly,
with a near-linear fixed-pass bound. It is **not in `src/`**.

Early placement lost broadly on fresh controls (0.67782x R12 overall), even
though it won long hidden cycles (1.8868x/2.3945x at its two sizes).
Repeated positive-transit closures were expensive (one case about0.182x).
Late placement was 0.99481x; explicit tracing showed all fourteen fresh
cases finished before the stage, so that number is not evidence of the new
kernel's solving speed. Final mixed ratios were0.99032x late and0.99875x early, likewise supporting no win claim.
Direct signed128/BF/checker and witness tests establish correctness separately.
Full per-case losses, implementation, tests and proof are retained there.

## 3. Earlier changes

The starting evidence is the latest ordinary R12 solver records, not R12's
local prediction. Family R11/R12 speedups were .9142 acyclic, .9822 augmented
GOR, .9935 augmented RD, .9628 BFCT, .9346 GOR, 1.0326 grid, 1.0437 planted-long,
.9964 planted-zero, 1.0069 random-negative-cycle and 1.0037 random-potential.
Three-run spreads on short cases are substantial. These compare whole binaries,
not isolated algorithm effects (`research/round13/profiles.{json,md}`).

| Earlier change | What measured up, and decision |
|---|---|
| R12 fused zero SCC acquisition | Local mixed/zero controls improved, but the official aggregate did not. Original source-SCC retained sampled seconds .638→.619 do not isolate zero acquisition; BFCT2/GOR2 source rows worsened. Keep the exact shared traversal and independently prove that the new metadata leaves it unchanged. Records: rounds/12/proposal/rationale.md Parts2/5; research/round13/profiles.md. |
| R12 bounded-fill elimination | Early implementations lost on broad and fresh controls; late rescue avoids their construction on older successful paths. No retained official elimination row counts invocations or proves a win. Keep the existing late capability byte-identical, not promote it. Records: research/round12/elimination, rounds/12/proposal/rationale.md Parts2/3/5. |
| R11 exact zero quotient, R9/R10 chain/fanout, DAG/full-SCC and bounded correction portfolio | They remain exact, budgeted special cases with useful distinct structure coverage. No R12 evidence identifies one as redundant. All their solvers and the whole old call suffix are unchanged. Source comparisons: tests/round13/guarantee-boundary.json; inherited proofs: rounds/12/proposal/rationale.md Part6 and its R9--R11 references. |
| R9 parser/numeric DAG and R11 uninitialized CSR allocation | Keep unchanged. Construction-heavy time moved even when the new structural stages were bypassed, so do not attribute those changes to an unchanged parser. Source hashes and constructor-profile caveats: research/round13/profiles.md. |
| Rejected agendas/decompositions | Do not revive unchanged: R11 signed-priority agenda and articulation acquisition, R12 early low-fill insertion, and earlier pull/frontier/queue-order experiments already had negative broad controls. Retain their records rather than reinterpret a new near1x movement as a proven gain. Paths: research/round11, research/round12; corresponding proposal Parts2/3. |

The new portal experiment's initial uncontended prototype mixed16 result was
.99895x; fresh18 was1.00749x. At n100000 one-back-arc cases improved1.329x safe
and1.234x negative, but eight-back-arc cases lost (.740x/.856x). Full results:
`research/round13/feedback/{mixed.json,fresh.json,README.md}`. A contended early
mixed run is explicitly excluded. Retain this contrast as the round's lesson.
The recorded next experiment uses only source/back-arc **heads** as core states,
reducing maximum closures from17 to9; it is deliberately not implemented in
this audited frozen submission.

## 4. Overfitting check

No evaluated inputs were read. `src/` contains no evaluated filenames,
dimensions, seeds, hashes, stored answers or per-family settings. Eligibility
is the measured number of DFS back arcs, with a fixed cap, not graph identity.
DFS order can affect whether the prefix declines; it cannot affect answer
validity. Independent controls vary original labels, sources, within-row/global
arc order, parallel multiplicity, feedback count across the8/9 boundary,
signed potentials, positive/zero/negative returns, shared transit paths,
unreachable negative cycles and signed32 extrema. Opaque many-back-arc graphs
remain as controls rather than being removed from aggregates.

The submission is frozen before final-source tests/comparisons. Fresh final
mixed8 validation uses different seeds; mixed16 deliberately retains its old
fixtures. Final near-DAG controls use8192/131072
vertices rather than the prototype's4096/100000. Existing zero controls test
interaction with the earlier successful quotient. All losses are retained;
no constant or placement is changed after seeing the final controls. The
negative-endpoint alternative was excluded on broad measured closure cost,
not by inspecting official graphs. An oracle-only mismatch on unreachable
rank slots was corrected to compare only reached ranks; no solver change was
needed. The distinction and the excluded contended run are in the research
README.

## 5. Tests

Actual evaluator-entrypoint build: supplied toolchain first on PATH and
`sh build.sh` in `src/`, with unchanged C++20 -O3 -DNDEBUG -g -Wall -Wextra
-Wshadow flags. It was warning-free and took17.113949 CPU /17.884580 wall
seconds. No new dependency or thread/process is introduced. Exact command,
source hashes and build times: `tests/round13/build.{json,log}`. Final solver
SHA256: `74032affedbbfec7385579896e5ff262106e95008142d8db1eac66ffa81dfa5a`.

The source/build inventory has18 files; fifteen are byte-identical to accepted
R12. `feedback.h` is new, and only `main.cpp`/`full_scc.h` change. Removing the
precisely delimited acquisition and call blocks restores R12 exactly. The
entire old zero-and-later portfolio, guaranteed mapping/output suffix,
parser/Graph/Output and full-SCC direct solver are separately byte-identical:
`tests/round13/{audit_boundary.py,guarantee-boundary.json,source-freeze.json}`.

Frozen actual-source checker suites:

| Suite | Accepted outputs | Record |
|---|---:|---|
| Existing fixtures, including SPLIB grid/random/DAG | 116 | tests/results/round13-final-fixtures.json |
| Structural/adversarial/variable-format graphs | 133 | tests/round2/results/round13-final-structural.json |
| Fresh six-class BF differential fuzz | 3000 | tests/results/round13-final-fuzz.json |
| Full/SCC/zero numerical UBSan suites | 422 | tests/round13/numeric/final-summary.json |
| Forced guaranteed configuration | 108 | tests/round13/general/report.json |
| Forced late discovery reseeding | 120 | tests/round13/late/report.json |
| New feedback/parallel/extreme/shared-path plus fresh fuzz, full portfolio | 709 | tests/round13/feedback/full.json |
| Actual direct feedback kernel, UBSan | 255 | tests/round13/feedback/direct.json |
| Traced work-factor8 complete fallthrough, UBSan | 667 | tests/round13/feedback/trace8.json |

All **5530** emitted outputs pass the supplied checker. New small cases also
match independent integer Bellman--Ford distances/cycle existence; large
cases are independently certificate-checked by the supplied checker. The direct
suite attempted709 cases:139 new distance answers,52 new lifted cycles,64
inherited negative-selfloop exits, and454 clean structural declines. Those454
declines preserve every seed and a deliberately **nonempty** prior cycle; they
are not counted as checker-accepted output.

The traced budget8 build disables all other optional solvers. Of667 accepted
outputs,410 attempt the new kernel:78 succeed and332 trace entry into the
unchanged general backstop. Declines are58 budget and274 structural, and the
observer checks untouched caller vectors. The other257 take exact mandatory
early exits. The forced-late build disables feedback acquisition/call, quotient,
elimination and every other pre-reseeding optional stage;93/120 cases have
properties that force entry into discovery reseeding. The general build uses
`FORCE_GUARANTEED` and retains only mandatory exact exits before the backstop.
Production and numeric builds are warning-free; disabled-stage builds alone
have the expected unused-function warnings.

Separate independent, in-memory UBSan auditing passes **882432** cases:
786432 exhaustive three-node signed/absent digraph/source combinations and
24000 random/extreme cases in each of four configurations (zero acquisition
on/off, budget256/1). It compares every full/zero metadata vector to accepted
R12, plus independent DFS/back-arc/finish/source-seed and SCC/BF/witness oracles.
All final18 source/build hashes match the audited files. The author also ran
3200 independent ten-class UBSan cases and direct large controls. These
research/internal cases and their separately checked outputs are not added to
the final-source checker total. Proof and counts:
`research/round13/{profiles/audit.md,profiles/audit-results.json,
feedback/README.md,feedback/summary.json}`.

Final paired timings use child user+system CPU, alternating execution order,
one pinned core per solver process, and the checker outside solver timing.
Known exact potential/grid vectors are also compared independently. The source
and binary remain frozen through every comparison; all losses are retained.
The final CPU table and aggregate are in `tests/round13/final-summary.json`.
Four comparison suites cover retained mixed16 (three repetitions), new mixed8
(two), new near-DAG/opaque18 (three), and retained zero12 (two). Every one of
the284 paired outputs and16 baseline warmups passes. These are local controls,
not official Round13 results. Reproduction, detailed per-case timings and
non-circular evidence verification are documented in `tests/round13/README.md`.

| Final controls | Repeats | R12 CPU geo | R13 CPU geo | R12/R13 |
|---|---:|---:|---:|---:|
| Retained mixed16 | 3 | .031497388 | .032307850 | .97491 |
| New mixed8 | 2 | .039724767 | .039558213 | 1.00421 |
| New near-DAG/opaque18 | 3 | .032826430 | .034609050 | .94849 |
| Retained zero12 | 2 | .023007873 | .023584247 | .97556 |

These final-source results are less favorable than the author's prototype
controls: three of four suite aggregates lose. The round is retained as a
substantial **experiment**, as requested, not relabeled an improvement. At
131072 vertices one-return safe/negative cases improve1.3525x/1.2114x, while
eight-return cases lose (.7328x/.6112x); at8192 even the one-return safe case
loses (.7431x). All cases remain in the reports. This supports reducing closure
passes in a future method, but neither all program movement nor opaque/zero
movement can be attributed solely to the kernel from these whole-binary
times. Final counts are not inferred from profiles: all5530 correctness
outputs plus284 paired outputs and16 warmups were individually checked,
total5830. The final summary separates5672 submitted-source/instrumented outputs
from158 baseline outputs, excludes optional misses/internal/research cases,
and binds the completed evidence to source and binary hashes.

## 6. Guarantee

### Representation and inherited exact exits

`graph_types.h`, `main.cpp::{Input,Graph,Output}`, and all parsing/storage code
are unchanged. Validated n,m<=INT32_MAX permit uint32 original indices with
UINT32_MAX a disjoint sentinel. Sparse coordinate compression retains source
and every arc endpoint and restores all declared isolated infinities in output.
A simple original path plus one edge has absolute weight at most n*2^31<2^62,
so discovery/DAG sums fit signed64 and cannot equal INF. CSR scatter intervals
partition[0,m), writing each uninitialized trivial Arc exactly once before a
read. Input/output cost is linear in their bytes, storage linear, sparse ordered
mapping O(m log(2n)). No parser, dispatch, guard-page or range check changed.

Numeric/streaming DAG certificates in `main` prove topological order before
using signed DAG relaxation; reachable-singleton full SCCs give a topological
order after ignoring nonnegative selfloops. Nonnegative source Dijkstra and
feasible-potential Dijkstra retain their exact reweighting argument.
`radix_heap.h` redistributes a native key at most64 times, giving O(64m+n);
the ordinary indexed heap is O((m+n)log(2n)). Sparse labels and original cycle
nodes are restored by the unchanged `Output` mapping.

All original-arc distance certificates below scan arcs whose tails are source
reached. No such arc leaves the reached set; other nodes retain INF.

### Full/zero SCC acquisition and the feedback DAG

`full_scc.h::decompose_full_scc` still discovers each reached vertex once and
examines each reached arc once. Every seed is the weight of a real simple
source-tree path. Original low links, pending stack/tags, root pops and parent
propagation retain R12's exact Tarjan operations. Zero traversal owns distinct
lowlinks/pending state. Its lazy activation still restores finished singleton
IDs from cursor completion ranks, and all tree arcs are exact zero under the
fixed discovery seeds. Neither its state nor full-SCC output is overwritten.
The inherited zero proof is in rounds/12/proposal/rationale.md Part6; exact
vector equality to accepted R12 with zero acquisition on/off is independently
tested in `research/round13/profiles/feedback_audit.cpp`.

Already-discovered vertices with incomplete row cursors are precisely current
DFS ancestors. The free cursor high bit is sound because all live offsets
are<=m<=INT32_MAX. Finished cursors are never row-scanned again. New rank writes
occur only **after** each low slot's final root/parent use; subsequent non-tree
arcs read the component preorder, not that low slot. Finish ranks/preorders
are<=n-1<2^31. The existing zero activation reads cursor ranks and its own
lowlinks, not these reused dead original-low slots. Thus full/zero outputs and
seeds stay unchanged, even for popped frames still pending in an SCC.

On the ninth proper back arc, metadata becomes ineligible; collection stays
bounded. Otherwise all back arcs are recorded, nonnegative selfloops may be
ignored, and every remaining arc strictly decreases finish rank. The remainder
D is a DAG, and all discovery-tree arcs remain, proving source reachability of
every reached vertex in D. Negative selfloops still return through the inherited
main exit before any partial metadata is consumed. Acquisition, including the
testable standalone `feedback.h::acquire_feedback_dag`, is deterministic
O(m+n) time/O(n) space. Moving the dead low vector does not duplicate it.

### Exact constant-size closure, distances and negative witnesses

`feedback.h::bounded_feedback_portals` has p<=17 portals and k<=8 removed arcs.
Its `dag_pass` scans reverse finish order and computes exact signed64 DAG
distances. Core arcs are either attained original DAG paths or exact original
removed arcs. Conversely any original walk splits at removed arcs into DAG
segments with portal endpoints (and a final DAG tail for a nonportal target).
Replacing segments by their minima cannot increase weight; expanding any core
walk attains its weight in the original graph. This proves exact portal
distances and equivalence of reachable negative-cycle existence. Every portal
is source reachable in D. A negative original cycle must use a removed arc,
since D has no cycle.

At most seventeen Bellman--Ford passes solve only that constant core. A
no-change pass proves its distance inequalities; a last-pass update attempts
predecessor extraction, and the selected core sum must actually be negative.
Any failed extraction is a private decline, never a false negative assertion.
On no cycle, portal distances seed one final DAG sweep. Its labels are attained
original source walks; the code separately verifies source zero, all reached
finite and every original128 triangle inequality. Attainment gives optimum
<=label; telescoping those inequalities gives label<=every source path. Thus
every published distance is exact. Unreached entries stay INF.

For a negative core cycle, each closure edge is recomputed with original
predecessor arc IDs and its stored distance rechecked. Rank-strict predecessors
give a simple original DAG path of at most reached_n-1 arcs. The concatenation
with removed original arcs is a genuine negative closed walk, but may repeat
nonportal vertices. The lifting stack has distinct vertices and exact128
prefix sums. A repeated vertex closes a simple original cycle; return it if
negative, otherwise erase only that nonnegative segment. Erasing such segments
cannot exhaust a negative closed walk without finding a negative simple cycle.
All output steps are original arcs and all their vertices are source reached.
The checker taking a shorter parallel arc only lowers the verified cycle sum.

All tentative structures are private. Every false return leaves caller labels
and cycle unchanged, including a nonempty prior cycle and partial lifts. The
only output swaps/clear are followed immediately by true return. On a miss,
main frees only feedback metadata; original source seeds and both SCC
decompositions are intact for the unchanged suffix.

### Portal numeric/work bounds on every input

DAG path lengths are below2^62 in magnitude; additions are nevertheless
checked signed64 and reject INF. DAG closure has at most p(p-1)/2 arcs (only
one rank direction) plus k<=8 removed arcs: at most144. At most17 in-place
scans imply all intermediate attained core-walk lengths are below2^75,
well inside signed128 and its2^120 sentinel. Core-to-Cost conversions are
checked. Lift sums and original triangle checks use128. Composed64 weights
never enter original Arc32 or the general backstop.

There are at most17 initial DAG passes, at most17 recomputed lifting passes,
one final DAG pass and one original certificate. The core's O(p^3) work is a
fixed constant, not a function of input n. Lifted paths total O(pn) arcs, and
every loop-erasure pop is amortized against a prior push. Closure buffers are
reused; at most one predecessor segment is materialized at a time. Therefore
time is O(p(m+n)+p^3)=O(m+n), space O(m+n), including all declines.

An additional charged limit is256*(g.n+reached_m+1). Repeated array resets,
vertex/arc scans, core relaxations, predecessor follows, lifted arcs and stack
pops are charged. Remaining bounded-array setup, allocation/destruction and
one result-cycle copy add only O(n+p^3). Supported factors are statically1..1024;
stride<=2^32-1, so its uint64 product is below2^42. Work never exceeds its
limit, so subtraction in `charge` cannot underflow. There is no hidden
unbounded hash probe, recursive shortcut expansion or retry in this prefix.

### Retained budgeted portfolio

All15 other modules and the entire old call suffix are byte-identical to R12;
mechanical boundaries are in `tests/round13/guarantee-boundary.json`. Each
retained fast method either gives a verified answer or declines within its
proved original-size budget:

| Code/function | Correctness and bound |
|---|---|
| zero_partition.h, zeroquotient.h::bounded_zero_quotient | Exact zero-SCC quotient under fixed discovery h; telescoping reduced weights, original witness lifting, attained source labels and original128 certificate. 64(quotient n+m+1) correction work plus linear construction/lift; prepared partition and h/answer aliases survive misses. |
| fanout.h::bounded_fanout, chain.h::bounded_chain | Exact local path/forest contractions, original provenance and reverse distance reconstruction, checked64 reduced work under fixed64N budgets and linear lifts/certificates. |
| dag_potential.h::certified_dag_potential | At most four linear DAG attempts; only a globally feasible potential or actual negative original cycle succeeds. |
| full_scc.h::certified_full_scc | Source labels corrected in condensation order with per-SCC32(Vc+Oc+1) caps; original verified predecessor cycles or attained labels with final original certificate. Summed bound O(m+n). |
| ordered.h::bounded_ordered; main.cpp::bounded_topological | Original attained-label ordered4N then warm GR64N work caps. Queue/forest maintenance and cycle sweeps are charged; no graph-sized unbounded relaxation. |
| elimination.h::bounded_elimination | Fixed product4 fill; immutable original provenance, reverse incoming reconstruction and original certificate. Every flat-hash probe is charged; structural, reduced and lift work each capped64N. Negative closed-walk expansion/loop erasure is explicitly bounded, including unsuccessful expansion. Composed64 never reaches Arc32. |
| tree_repair.h::bounded_tree_repair; main.cpp::bounded_queue | Discovery reseeding restores simple attained path bounds before tree repair8N; queue32N and verified predecessor witnesses preserve correctness on negative inputs and stop on budget/range misses. |
| scc_correction.h::certified_scc_correction | At most four linear nonpositive-SCC correction phases, accepting only actual negative cycles or globally feasible potentials. |

Full retained proofs, including elimination probe/provenance bounds and zero
partition/lifetime details, are rounds/12/proposal/rationale.md Part6 and its
cited R9--R11 proofs. No constant, cap, failure contract or reconstruction code
in these modules changes this round. Final graph mapping minimizes parallel
arcs with ordered vertex keys in O(m log(2n)), independently of parallel m,
and the same guaranteed method receives the untouched original32 graph.

### Actual Las Vegas backstop and expected near-linear time

`guaranteed.h`, `restricted.h` and `weight.h` are byte-identical to accepted
R12. They implement the retained BCF-based algorithm from **Negative-Weight
Single-Source Shortest Paths in Near-Linear Time: Now Faster!**, first author
**Karl Bringmann**, **2023**, with Cassis and Fischer (local text `bcf.txt`).
This claim relies on the actual bounded scaling/restricted implementation,
not merely a fallback name. The inherited full proof is in the R3/R9/R11/R12
rationales; its essential correctness and expected-work arguments follow.

`restricted_detail::Solver::{solve,lazy,decompose,run}` maintains attained
all-source walks, exact SCC/diameter certificates and complete operation caps;
it accepts only after global feasibility. Let L=ceil(log2(max(n,2))) and
lambda=L+1. A restricted trial has cap2^20(m+n+1)lambda^3. Independent OS random
words and exact block-geometric ball radii yield the retained expected path-cut
bound80L. Good recursion shrinks size*kappa by3/4, has at most6lambda levels,
and disjoint per-level size<=2(m+n+1). Good-prefix expected work is
<72000(m+n+1)lambda^3<2^18 times that size expression. The retained
Markov/classification/radius-tail bounds give trial success probability>1/2.
Failed/off-promise trials stop and restart; a false potential is never accepted.

`guaranteed::no_negative_oracle` uses4n scaling and certified
ceil(residual/unit)+1 calls until negative residual magnitude<=3. A negative
original simple cycle would have sum<=-4n but>=-3n, impossible. Clamp, solve,
inverse signed-floor scaling and certification give amplified success>=31/32
on no-negative-cycle inputs. Outer n^2+1 scaling and bounded amplified threshold
search have constant probability of all decisions being correct. At a true
negative threshold T>n the[0,n] reduced filter retains a zero cycle; every
retained cycle satisfies (n^2+1)w(C)<=(n-T)|C|<0.
`guaranteed::extract_cycle` independently verifies its simple original forward
negative sum. Failed trials restart. A certified feasible potential instead
permits exact indexed-heap source Dijkstra and inverse reweighting in `main`.
Thus randomness affects time, never whether a returned answer is correct.

`weight.h` checked512 arithmetic keeps the conservative magnitude bound<2^320;
general work budgets are unsigned128. The inherited conservative expected bound
is

    O((m+n) log^3(2n) H^2 log^2(H+2)), H=log(2n)+log(2W).

Original signed32 lengths allow effective2<=W<=2^31, so this lies in
O((m+n)polylog(n)log W). The new deterministic O(m+n) prefix and every retained
bounded prefix preserve that bound. Text input/output add their unavoidable
byte costs. The executable uses one process/thread and retains the full current
correctness and expected-time guarantee on every valid input.
