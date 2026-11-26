# Round 12 rationale

## 1. Starting point

Started from accepted Round 11:
`/home/jyonggang/meta-harness-code/runs/search-negsssp/rounds/11/harness`.
Hereafter `rounds/` refers to that run's records. R11 passed 60/60 official
runs, geometric-mean CPU 0.161979323 seconds, speedup 3.8966x over R1 and
maximum RSS 46.5 MB. R10/R11 is 1.0068265x; R9 remains slightly faster
(.160224724 seconds). The sub-percent aggregate movement does not identify
which R11 change helped. Exact extraction and paths are in
`research/round12/{extract_profiles.py,profiles.json,profiles.md}`.

This is a **new-method experiment with an acquisition improvement**. The
new method is bounded-fill directed vertex elimination, not another queue
schedule or unique-parent contraction. Its early variants were expensive,
so the submission uses it as a late rescue after bounded GR. The supporting
hypothesis fuses full-graph and exact-zero SCC acquisition in one source DFS,
preserving both SCC partitions and their independent lowlinks. It avoids the
second zero-edge DFS without changing the quotient solver. The new rescue
keeps a potentially useful capability without charging ordinary early answers
for its construction. No official R12 speedup is predicted from local tests.

## 2. Changes

### Bounded-fill directed elimination: new late rescue

Code: `src/elimination.h::bounded_elimination`, called in `main.cpp::main`
after `bounded_topological` (GR) misses and before discovery reseeding/tree
repair. Source: own analysis, developing the bounded-fill hypothesis in
`research/round11/profiles.md`. This differs from R9 chains/R10 fanout: a
pivot can have several incoming and outgoing neighbors. Evidence motivating
exploration is persistent ordered/GR work in the planted/random profiles;
R11 planted retains 40.7--47.1% GR and 8.5--10.1% ordered, and random-NC
32.8--33.0% GR plus 21.8--22.6% ordered. These are retained sampled rows,
not measured call counts or proof of favorable degree distributions.

Protect the source. Maintain minimum represented arcs for active ordered
pairs, and remove eligible nonsource vertices with in-degree times out-degree
at most four, including zero-product sinks. Snapshot every incoming/outgoing
arc, remove the pivot, and insert all cheaper incoming+outgoing compositions.
Each shortcut has checked signed64 weight and an immutable binary provenance
DAG rooted in exact original arcs. Drop only nonnegative self-compositions;
a negative self-composition is an actual original negative closed walk.

Record **incoming** arcs in flat immutable reconstruction records. After
solving the remaining core with a fixed-budget checked64 Pape kernel, process
removals in reverse and set each removed distance from its already available
predecessors. Require all reached labels finite, source zero and every original
triangle inequality in128. Candidate labels are attained original walks;
this certificate establishes exactness. All tentative labels are private.

Negative witnesses require more than printing shortcut endpoints. Expand the
selected provenance roots iteratively under an original-size work budget.
Maintain a simple original path and exact128 prefix sums. On a repeated
vertex, return the exposed simple cycle if negative, otherwise erase only that
nonnegative closed segment. A negative closed walk must expose a negative
simple cycle. Expansion, stack erasure and even unsuccessful DAG expansion
are capped: a compact DAG can represent an exponentially long walk, but the
program never expands it without a budget. Every false return leaves caller
labels and cycle exactly unchanged, including partial lifting.

The selected representation is a flat ordered-pair table with doubly linked
incoming/outgoing incidence arrays, immutable edge/provenance IDs and an
indexed FIFO pivot agenda. **Every hash probe is charged**: there is no
expected-hash assumption or adversarial-collision loophole. Keys remain in
the table after unlinking; such a pair has an irreversibly removed endpoint,
so can never be recreated between active vertices. Reused pivot buffers and
flat incoming records avoid one heap allocation per eliminated vertex.

A generic thinness selector precedes table construction: at least half the
reached vertices have raw in+outdegree at most six, some nonsource raw pivot
has product at most four, and some vertex has both raw degrees greater than
one. This is an algorithm-selection heuristic, **not a necessary condition**
for eventual elimination: cascades can create new pivots. Rejection makes no
claim about the answer. After elimination, require at least one eighth of
reached vertices removed. Products/caps are fixed globally, not chosen by
instance identity.

Expected effect: solve thin multi-parent interiors with fewer repeated scans
and expose negative closed walks during exact elimination. The implementation
also demonstrated its construction cost. A map-based universal early prefix
was only .195x R11 on mixed16. A flat table improved acquisition, but an early
gated version remained .908x on mixed and optimized early records .731x on
fresh thin controls, .650x on braided subdivisions. Thus **do not use it as
an early universal prefix**. Late placement is the actual submission: isolated
mixed16 .9931x, fresh20 1.0032x, braided12 1.0177x. These mostly show that old
successful paths avoid the cost, not a demonstrated elimination-driven speedup.
Forced-path tests separately establish that the new method really runs.
All variants, negative results, provenance proof and audits are preserved in
`research/round12/elimination/`. The flat kernel is deterministic O(m+n),
including misses; the rejected map version is O((m+n)log(2n)).

### Lazy fused original/zero SCC acquisition

Code: `src/full_scc.h::decompose_full_scc`, new `zero_partition.h`, the
prepared-partition option in `zeroquotient.h::bounded_zero_quotient`, and its
same-position pre-fanout main call. Source: own analysis of the R11 exact
source-tree reweighting, not a new SSSP theorem.

Evidence: R11 source acquisition retains 64.8%/50.9% of bad-BFCT2/bad-GOR2
profiles, with paths
`rounds/11/evaluation/problem_bad-bfct-1e6-2-c1/profile-001/profile.json`
and `rounds/11/evaluation/problem_bad-gor-1e6-2-c1/profile-001/profile.json`.
Across retained outer SCC rows the extra profiled seconds rise .523 to .638
from R10, while ordinary timing can improve. The R11 zero gate has 22 retained
predicate-line samples and one cursor-marker sample. There is no retained
quotient-specific row, so duplicate acquisition is a code-level opportunity,
not established official dominant work. The retention limitation is explicit
in Part 3.

Every discovery-tree edge satisfies h[v]=h[u]+w and is exactly zero-reduced.
A nonzero arc never discovers a vertex. Thus deleting nonzero arcs preserves
the source DFS tree and finish order: the same traversal is a DFS of both
the original graph and its zero-reduced subgraph. Maintain separate zero
lowlinks, zero pending stack and zero component tags; full SCC state must not
contaminate them. Return from every tree child propagates both lowlinks.

Activate zero arrays only at the first proper zero arc to an actual recursion
ancestor. Before that, completed zero SCCs are singletons and the zero pending
stack is exactly the live call stack. Finished private row cursors store a
singleton finish rank plus their already-used high-bit completion mark. At
activation, one reached-order scan initializes live zero preorders/lowlinks,
restores finished singleton IDs/members/offsets from those ranks, and copies
the live call stack. Continue zero Tarjan in the same arc loop. This preserves
even the standalone algorithm's component IDs and member-pop order, avoiding
incidental quotient queue-order changes. No zero arrays are allocated when
the trigger never occurs.

Main passes that completed partition while h is still the original immutable
discovery basis. The standalone direct API remains available and runs its
original zero Tarjan when no partition is supplied. Reduced correction,
certification and lifting are unchanged. On a quotient miss, main releases
only the prepared zero metadata before fanout; no later consumer or escaped
reference needs it. Original full-SCC metadata remains intact.

Expected effect: remove a second zero-edge DFS and its duplicate scratch work
when contraction is attempted, without acquiring zero arrays on ordinary gate
misses. Frozen isolated comparisons versus R11 give mixed16 1.0143x, retained
zero12 1.0670x, SCC18 1.0344x, retained fresh8 1.0304x, new R12 zero12 1.1058x
and new uncompressible8 1.0492x. All 444 timed outputs pass. Some individual
cases lose, e.g. retained positive-chord16k .698x and SPLIB grid .852x; no
selector hides them. Uncompressible-case gains occur without materialized
zero arrays, so layout/noise rather than saved zero DFS may explain them.
Final combined-source comparisons are recorded in Part 5. Proof, variants,
metadata oracles, hashes and per-case results:
`research/round12/fusedzero/{README.md,guarantee.md,audit.md,freeze.json}`.

## 3. Earlier changes

Official R10/R11 observations, with latest records selected independently:

| Family | R10 CPU | R11 CPU | R10/R11 |
|---|---:|---:|---:|
| Acyclic negative | .062725 | .061554 | 1.0190 |
| Augmented GOR / RD | .134721 / .166387 | .138002 / .172483 | .9762 / .9647 |
| Bad BFCT / GOR | .153831 / .109422 | .143841 / .108726 | 1.0695 / 1.0064 |
| Hard grid | .102829 | .099991 | 1.0284 |
| Planted long / zero | .357008 / .357215 | .363082 / .352019 | .9833 / 1.0148 |
| Random NC / potential | .233933 / .183310 | .236015 / .179895 | .9912 / 1.0190 |

**Profile interpretation correction:** `runner/program.py` retains only the
top40 inclusive/self/source-line rows and top20 call paths. Raw profiles are
not present in these evaluation records. An absent extracted row means no
retained evidence, not zero calls, zero samples, or failure. No dynamic
quotient call/success counts can be inferred. R11 has no retained quotient
function/line/path row; therefore do not call the .7% official improvement
a zero-quotient speedup. Likewise, the apparent source-SCC sampled increase
does not isolate filter cost: bad-BFCT2 sampled source seconds rise .123 to
.142 while ordinary whole-program time improves 1.0283x.

- **Keep overwrite-only CSR.** It removes redundant writes with an exact
  single-write storage proof, independently checked in R11. R12 changes
  no parser, compression, histogram, scatter or Arc storage. Acyclic R11
  improvement is whole-path evidence, not an isolated measurement of allocation.
- **Keep zero quotient capability, change acquisition.** R11 local zero12
  gained 1.7769x, but fresh mixed8 .9746x and old chain/fanout .9595/.9500x
  warned of overhead. Fuse exact metadata rather than merely add another
  correction pass or infer success from censored profiles.
- **Keep the positive older paths.** Adaptive potential plus radix remains
  substantial on augmented inputs; grid retains about20% direct SCC solving.
  R9 SIMD/numeric-DAG improvements, chain/fanout transformations, ordered
  warm-to-GR and original checked queue/tree-repair/rescue bodies are unchanged.
  The new general elimination rescue follows their successful early stages.
- **Do not revive negative universal prefixes.** R11 signed-priority tries
  and articulation blocks, R10 active-block/bitmap/SIMD-GR, R9 incoming pull,
  and R5--R8 tree/heap/feedback/policy experiments retain their negative
  records. The new multi-parent min-plus elimination and dual SCC state are
  different implemented mechanisms, not retuned versions of those passes.
- **Keep the actual theorem-backed safety net.** No late-backstop retained
  row establishes it as the official bottleneck, but its unchanged source is
  essential to the all-input guarantee; it is not replaced by unbounded Pape.

## 4. Overfitting check

No evaluated input was read. Only permitted records, code and our own graph
generators were used. `src/` contains no evaluated names, dimensions, hashes,
seeds, stored answers or per-family settings. Exact zero classification,
local degrees, the uniform thinness selector and fixed work budgets are
graph-derived algorithm choices. They never choose an answer by identity.

Controls include independently relabeled/shuffled ladders, series networks,
cycle chains, bounded-width strips, braided subdivisions, and opaque dense/
fill-resistant graphs; positive and hidden negative cases are retained.
Zero controls use independent sources, module sizes, signed32 arcs, positive
chords, -1/0/+1 returns and whole cores. New R12 zero controls use different
sizes/seeds from R11: 12288/width12, 65536/width128 and 49152/whole core.
Uncompressible positive-reduced controls must keep the zero trigger false.
Delayed activation tests include finished singleton vertices and original-
Tarjan-pending vertices before the first zero back edge. Parallel arcs,
selfloops, unreachable negative cycles and extreme weights are included.

The thinness rule is explicitly heuristic, not a necessity theorem. It can
decline a graph whose elimination would later succeed. Late placement was
chosen because both broad and fresh early-prefix controls were slower, not
because of unread official graph contents. All early losses and slow individual
fused cases remain recorded. No source or constant changes during final
comparisons. New mixed validation uses seeds 12474096 onward at about4k/100k
vertices; exact differential fuzz uses 3000 seeds starting 120120000.

## 5. Tests

Actual build: `sh build.sh` in `src/`, with supplied toolchain first on PATH;
unchanged C++20 -O3 -DNDEBUG -g -Wall -Wextra -Wshadow. No threads, global
AVX2 requirement or new runtime dependency. Warning-free build took
15.175949 CPU / 15.968270 wall seconds. Source, binary and commands:
`tests/round12/build.{json,log}`. Final executable SHA256:
`cf7359690da091b8398f7922d2004cb6cf5a07e42bd4373cb4b60f01e1f416b3`.

Frozen-source checker suites:

| Suite | Accepted | Record |
|---|---:|---|
| Existing fixtures/SPLIB grid/random/DAG | 116 | tests/results/round12-final-fixtures.json |
| Structural/adversarial/variable-format graphs | 133 | tests/round2/results/round12-final-structural.json |
| Fresh six-class exact BF differential fuzz | 3000 | tests/results/round12-final-fuzz.json |
| UBSan full236 + SCCfull90 + zero full/direct48each | 422 | tests/round12/numeric/final-summary.json |
| Forced guaranteed backstop | 108 | tests/round12/general/report.json |
| Forced late discovery-seed reconstruction | 120 | tests/round12/late/report.json |
| Elimination numeric and traced tiny-budget fallthrough | 631 | tests/round12/elimination/{numeric,cap1-fallback}.json |

Forced late disables the quotient, elimination and every earlier optional
stage; 108/120 cases must reach reseeding. Forced general retains only exact
early answers before the original scaling backstop. Production is warning-free;
only disabled-stage builds have unused-static-function warnings. Numeric
tests reach signed64 answer magnitude 8,798,240,493,568. Unchanged parser/CSR
source is mechanically checked against R11; no redundant storage oracle is
claimed as new algorithm evidence.

The elimination observer disables the thinness selector and the other optional
methods, and sets all three new work factors to one. All 600 calls actually
attempt elimination; 538 build-budget and 62 elimination-budget misses preserve
public vectors exactly and trace entry into the unchanged general backstop.
All 600 final answers match BF and the checker. A separate long-cycle lift
uses 1024 charged steps against its 1023 limit, returns a clean miss and
preserves a nonempty prior cycle. That is an internal budget test, not an
output acceptance. Direct numeric tests disable only the selector to exercise
actual fill/reconstruction/lifting rather than merely an earlier method.

One additional valid three-node cycle with declared n=INT32_MAX produced a
correct original-label negative cycle, but the supplied checker itself exited
with SIGSEGV. Its input/output are preserved as
`tests/round12/elimination/checker-segv-INTMAX.{sp,out}` and independently
certificate-verified; it is not counted as checker acceptance. The 31 accepted
numeric controls use sparse-label counts65537 and1000003 as checkable boundary
controls, in addition to signed32 extremes, composed64 paths and long lifts.

Actual-source fused metadata runs 12000 default and 12000 factor1 internal
trials under UBSan. Independent DFS seeds/order, full and zero Kosaraju
partitions, recursive zero-Tarjan IDs/pop order, exact BF/cycle answers,
prepared-versus-standalone behavior and alias/nonempty-cycle miss preservation
all pass. These are internal oracles, not 24000 checker outputs. Independent
auditor oracles additionally cover exhaustive three-node weighted topologies,
random/extreme inputs and a 65537-vertex delayed zero activation. Flat hash,
gated/ungated and factor1 elimination oracles test original simple witnesses
or unchanged state, with explicitly counted probe/structural misses. Proofs
and separate counts are in `research/round12/{elimination,fusedzero}/audit.md`.

Final paired timings are child user+system CPU on one pinned core per process,
with alternating order and checker outside solver timing. Every output is
checked; known safe zero/potential/grid vectors also match independent exact
values. Reports bind unchanged source/binary/fixture hashes. These are local
comparisons of the combined source, not official scores or isolated attribution.

| Controls | Repeats | R11 CPU geo | R12 CPU geo | R11/R12 |
|---|---:|---:|---:|---:|
| Established mixed16 (+16 baseline warmups) | 3 | .026542801 | .025324311 | 1.0481 |
| New mixed8 | 2 | .031982524 | .030886473 | 1.0355 |
| New zero12 | 3 | .01928445 | .01774699 | 1.0866 |
| Retained zero12 | 3 | .02242315 | .02067360 | 1.0846 |
| New uncompressible8 | 3 | .01642149 | .01597854 | 1.0277 |

Records: `tests/round12/results/{mixed16,validation,newzero12,zero12,
uncompressible8}.json`. All 320 timed paired outputs and 16 baseline warmups
pass. Small changes can be noise/layout; negative per-case results are kept.
The late elimination standalone timings mostly reflect avoidance by successful
older paths. Its direct/forced tests, not these aggregate times, establish
the new method's actual execution. Reproduction, aggregate verification and
immutable evidence: `tests/round12/{README.md,summarize.py,final-summary.json,
final-manifest.json}`.

## 6. Guarantee

Final-source independent proof: `research/round12/combined/audit.md`;
mechanical boundary: `tests/round12/guarantee-boundary.json`. All17 source/
build files match the frozen candidate. Twelve files are byte-identical to
accepted R11; only main/full_scc/zeroquotient change, with new elimination and
zero_partition headers. Reversing audited main edits restores R11 exactly.
Full-SCC direct correction, quotient correction/lift/certificate and the
entire general mapping/output suffix are separately byte-identical. The
following covers new boundaries and the complete inherited expected bound.

### Representation and retained exact paths

Input/Graph/Output/graph_types use uint32 original indices only under the
current explicit n,m<=2^31-1 domain. Validated external fields precede narrowing;
UINT32_MAX is a disjoint sentinel. Sparse compression keeps source/endpoints
and Output restores all declared nodes, including isolated infinities. Original
simple path plus one edge has magnitude at most n*2^31<2^62, so discovery/DAG
sums fit Cost64 and cannot equal INF. Mapped scalar/canonical/general SIMD
parsers, guard pages, exact feature dispatch and all sign/range checks are
unchanged. Parsing is O(input bytes), sparse ordered maps O(m log(2n)), ordinary
storage/output O(m+n). R11's histogram-prefix intervals still partition[0,m),
and complete scatter writes each uninitialized trivial Arc once before reads.

Numeric/streaming DAG certificates, nonnegative radix Dijkstra, feasible-
potential Dijkstra and original-label output retain their accepted proof.
Strict numeric direction is a topological order; streaming additionally proves
tail order. Nonnegative selfloops cannot improve labels. Radix keys retain
their established native range, redistributing at most64 times per inserted
key: O(64m+n). General indexed-heap Dijkstra is O((m+n)log(2n)). All early
answers precede CSR-dependent metadata when the constructor omitted CSR.

### Dual Tarjan with lazy exact zero state

`decompose_full_scc` retains an iterative original DFS and its independent
lowlinks, pending tags/stack, reached metadata and sink-first full SCCs. Each
vertex is discovered once along a simple original source-tree path; every
reached arc advances one cursor. A reachable negative selfloop immediately
returns a valid witness consumed by main before incomplete metadata.

Under fixed discovery h, every tree arc has reduced0; nonzero arcs only led
to already visited vertices. The same discoveries and finish sequence are
therefore a valid DFS of the exact-zero subgraph, which reaches every reached
vertex along the tree. The zero Tarjan uses its own pending stack, preorder
tags and zlow. Zero non-tree arcs lower only toward zero-pending heads; every
tree-child return propagates its zero lowlink. A just-completed zero SCC has
its own later root preorder, so cannot lower its parent incorrectly.

Before the first proper zero ancestor backedge, no nonsingleton zero SCC can
have formed: DFS of a graph with such an SCC must encounter that backedge.
A finished zero-pending descendant would already imply one. Thus finished
vertices are zero singletons and pending zero vertices equal live DFS frames.
Each completed private cursor stores its singleton finish rank with bit31.
At the unique activation, restoring those ranks and initializing live zlow
to discovery preorder reconstructs the exact state of an independent zero
Tarjan before the triggering arc. Future updates/pops are its ordinary exact
Tarjan operations. This proves the supplied partition, not merely a guessed
contraction. Saved ranks preserve component IDs/member order as well.

All live cursor offsets<=m<=INT32_MAX have bit31 clear. Finished cursors are
never used as row offsets again. Preorders<=n-1<=2^31-2 and completed IDs/ranks
have the high bit clear, disjoint from NO_VERTEX. Allocations widen n+1.
The equality h[u]+w==h[v] is safe64 by the simple-path-plus-one-edge bound.
Full and zero pending state never overwrite each other. Every stack push/pop
and original arc visit is constant work; lazy initialization is one O(n)
pass and all membership append work totals O(n). Time O(m+n), space O(n).

### Quotient contract and lifetime

`bounded_zero_quotient` uses the prepared exact zero partition or its unchanged
standalone Tarjan. Reweighting r=w+h[u]-h[v] telescopes even for infeasible h.
Within a zero SCC, actual zero paths dominate omitted internal nonnegative
arcs; negative internal arcs remain selfloops and crossing arcs retain original
provenance. Quotient walks lift at equal reduced cost; projecting original
walks can replace nonnegative internal steps at no greater cost. This preserves
optimum source distances/negative-cycle existence. Its finite quotient labels
are attained walks; inverse reweighting plus finite/source0/all-original128
inequalities certifies every returned distance. A simple quotient cycle lifts
with one simple zero path per distinct component, hence disjoint interiors,
and an exact negative original sum. Selfloops/entry==exit are included.

Only verified swaps publish output, so every miss preserves h/answer alias
and caller cycle. Prepared references are local and no callback/thread or
stored reference escapes. Releasing only `decomposition.zero_partition` after
false is therefore safe; later original full-SCC consumers use different arrays.
The correction cap remains64(qN+qM+1), with charged queue/predecessor/color
work and at most one linear lift/certificate. Adding/removing prepared scratch
does not change its deterministic O(m+n) bound. DISABLE_ZERO_QUOTIENT and
FORCE_GUARANTEED remove acquisition and its consumer together.

### Exact elimination, reconstruction and simple witnesses

Each current min-pair arc is an actual original walk: leaves are original
arcs and every new immutable provenance node concatenates two older walks.
Checked128-to64 sums never saturate. Removing pivot x composes every incoming
u->x with every outgoing x->v. A simple shortest path on a graph without a
reachable negative cycle can pass through x at most once and has that shortcut;
all shortcuts expand to real walks. Nonnegative self-walks are dispensable;
negative ones are handled as real negative closed walks. Source is protected.

Private reduced labels start only at source0 and decrease by checked append
of actual represented walks. Reverse **incoming** records use predecessors
that were active when x was removed, hence are retained or already reconstructed
in reverse. Every resulting finite label is thus attained by an original
source walk. Before commit, require source0, all reached finite and every
original128 triangle inequality. Attainment gives optimum<=label; telescoping
inequalities give label<=every source path. Equality follows, including no
reachable negative cycle being compatible with a distance certificate.

A negative composed loop or reduced predecessor cycle selects a negative
original closed walk via immutable provenance. Its iterative, endpoint-checked
expansion maintains a simple path with unique vertex positions and exact128
prefix sums. A repeated vertex exposes a simple directed original cycle; if
negative, its path segment's nodes occur once and every step is original.
Otherwise erasing that nonnegative segment cannot remove all negativity from
a negative closed walk. Source reachability holds for every provenance leaf
because construction used the original source closure. The checker choosing
shorter parallel arcs can only lower the certified sum. No shortcut endpoint
list or unverified negative claim is printed. On budget/range/other failure,
neither caller vector has been modified; a successful swap has no later false
return. Main's caller cycle is empty on entry, as established by the unchanged
earlier-failure contracts.

### Elimination work and numeric bounds on every input

With fixed P=4, at most P*n fill attempts occur for positive-product pivots.
Zero-product removals make none. Each live incidence pair is unlinked once;
initial pairs<=m, added pairs/improvements/provenance<=P*n plus initial m.
Thus immutable history and summed incoming reconstruction records are O(m+n),
even when a removed sink has large indegree. The FIFO has at most one live
entry per vertex. All sizes/edge/provenance/record IDs use size_t64, not narrowed
original vertex IDs. The flat table is a power of two at least twice
(m+P*n+1), less than four times that quantity (or minimum64); even P<=64 uses
at most2^39 slots. Irreversible endpoint removal makes permanent pair keys safe.

Every table probe is charged within64(original reached m+n+1). Therefore
arbitrary collisions cannot cause unbounded probing. Structural loops, fill
and agenda processing are charged or have the proved O(m+P*n) total; allocation,
reconstruction and final certificate are separately linear. Reduced Pape
queue/arc/predecessor/color processing has64(kept m+n+1) work. Provenance
expansion, task pushes, original steps and stack erasures have their own
64(original m+n+1) limit; a failed lift immediately abandons, never retries
uncapped. Geometric vector growth/reused buffers and destruction are linear.
Total deterministic time/space O(m+n), including all misses and negative inputs.

All budget factors are statically limited to1024. Original size<2^32; fill
storage and solver stride remain O(m+64n); limit products fit uint64 far below
its limit. A reduced simple cycle has at most n signed64 terms, magnitude
<2^94, fitting128. Lift prefix paths contain at most n original signed32 terms;
even all charged expanded steps remain far inside128. Every stored finite
Cost addition/range is checked before use. Composed64 weights **never** enter
Arc32 or the general scaling solver.

### Retained portfolio and expected near-linear backstop

Late rescue leaves every prior successful path unchanged and preserves public
state on a miss. The following original discovery reseed still resets labels
to simple paths before tree repair. Chain/fanout keep their fixed64N reduced
budgets and linear reconstruction; DAG potential at most four linear attempts;
direct full-SCC correction summed32(Vc+Oc+1); ordered4N then warm GR64N keep
attained-label/INF failure invariants. Tree repair/queue keep8N/32N and SCC
rescue at most four linear phases. No unbounded BF/SPFA escape is introduced.
The new rescue is omitted by FORCE_GUARANTEED and supports DISABLE_ELIMINATION
for exact forced-fallthrough tests. Full unchanged stage proofs remain in
`rounds/11/proposal/rationale.md`, Part6, and its cited R9/R10 proofs.

The final byte-identical main suffix maps the reached graph bijectively and
minimizes parallel arcs with ordered keys in0..n-1, O(m log(2n)), independently
of parallel m. `guaranteed.h`, `restricted.h`, `weight.h` are unchanged from
accepted R11: the BCF-based **Negative-Weight Single-Source Shortest Paths in
Near-Linear Time: Now Faster!**, first author **Karl Bringmann**, **2023**,
with Cassis and Fischer. The full retained proof is in R3/R9/R11 rationales,
not inferred merely from a fallback function's name.

Restricted solve/lazy/decompose/run trials use attained all-source walks,
exact SCC/diameter certificates, complete work caps and final feasibility.
For L=ceil(log2(max(n,2))), lambda=L+1, trial cap is
2^20(m+n+1)lambda^3; independent OS words and exact block-geometric radii
give the retained expected path-cut bound80L. Good recursion shrinks
size*kappa by3/4, at most6lambda levels with disjoint per-level size
<=2(m+n+1). Good-prefix expected work<72000(m+n+1)lambda^3<2^18 times
that size expression; retained Markov/classification/radius-tail bounds give
trial success>1/2. Failed/off-promise trials are bounded and restart; no false
potential is accepted.

`no_negative_oracle` uses4n scaling and certified ceil(residual/unit)+1 calls
until negative residual magnitude<=3; a negative original simple cycle would
have sum<=-4n but>=-3n, impossible. Clamp, solve, inverse signed-floor scale
and certify. Amplified success>=31/32 on no-negative-cycle inputs. The outer
n^2+1 scaling and bounded amplified threshold search have constant probability
of all correct decisions. At a true negative threshold T>n, the [0,n] reduced
filter keeps a zero cycle and every retained cycle obeys
(n^2+1)w(C)<=(n-T)|C|<0; extract_cycle independently verifies its simple
original forward negative sum. Failed trials restart. A certified feasible
potential instead permits exact indexed-heap source Dijkstra and inverse
reweighting. Randomness affects time, never correctness.

Checked512 arithmetic retains the conservative magnitude bound<2^320 and
general budgets use unsigned128. The conservative inherited expected bound is

    O((m+n) log^3(2n) H^2 log^2(H+2)), H=log(2n)+log(2W).

Original signed32 negative lengths permit effective2<=W<=2^31, placing this
inside O((m+n)polylog(n)logW). All new work is deterministic linear, added
to the actual unchanged backstop. Parsing/output add their unavoidable byte
costs. The runtime is one process/thread on one core and preserves the entire
current correctness and expected-time guarantee on every valid input.
