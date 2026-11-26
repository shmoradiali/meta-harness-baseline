# Round 8 rationale

## 1. Starting point

Started from accepted **round7**,
`/home/jyonggang/meta-harness-code/runs/search-negsssp/rounds/07/harness/`.
Below, `rounds/` is relative to `/home/jyonggang/meta-harness-code/runs/search-negsssp/`.
Round7 passed60/60 official runs, CPU geometric mean **.2023s**, **3.1198x**
round1. Unrounded ordinary records give R6/R7 **1.015365x**, smaller than the
local prediction. RSS rose46.3→50.1MB. Reproducible extraction:
`research/round08/{extract_profiles.py,profiles.md,profiles.json}`.

This is an **algorithm/decomposition experiment**. Its hypotheses are:
(a) replace lowlinks with one-word path-based SCC acquisition to reduce the
prepass cost; (b) directly correct source distances in each component instead
of computing a separate potential and running local Dijkstra; (c) retain useful
attained labels from a capped ordered correction when starting GR. This last
point differs from adding another prefix and discarding its unsuccessful work.
We also implemented functional-policy evaluation, which is a substantial
different direction but was too slow as a universal prefix.

## 2. Changes

### Path-based source SCCs with one tag word

Code: `full_scc.h::decompose_full_scc`. Source: **own analysis** of R7's
traversal/profile overhead; implementation is a Gabow-style path-based SCC
algorithm, with its correctness proved directly rather than relying on a new
shortest-path theorem.

Evidence: `07/evaluation/problem_bad-bfct-1e6-2-c1/profile-001/profile.json`
and the corresponding bad-GOR record attribute60.4%/48.3% inclusive sampled
CPU to source Tarjan, especially `full_scc.h:40--41`. These inputs exit via
singleton-component DAG relaxation and never use the local cyclic engine.
Detailed sample paths/lines and all selected latest records are preserved in
`research/round08/profiles.json`. These are samples, not exact stage timers.

Replace number/low/onstack with candidate-root and pending stacks. An edge to
an active vertex merges later candidate blocks; a completed candidate emits
one sink-first SCC. Every root is popped once, so nested pops are linear in
total. Store state/preorder/completed ID in `component`: unseen UINT32_MAX,
active high-bit preorder, completed low-bit ID. Under n<=INT32_MAX the three
ranges are disjoint. This removes5 bytes per stored vertex from the traversal
arrays and avoids a final tag-masking pass. Discovery-path seeds, exact reached
edge count, early negative self-loop, component/member ranges, and discovery
order are preserved. Expected effect: less lowlink traffic and initialization,
especially on DAGs, while retaining the official grid benefit of full SCCs.

Three implementations were compared: separate-array Gabow, completed-high-bit
tags plus final masking, and active-high-bit tags without masking. Mixed16
aggregate gains were only about1%, with case losses and run noise; the chosen
active encoding is an exploratory representation/storage improvement, not a
claimed uniform timing win. Sources, paired figures and2400 independent
metadata/answer audits: `research/round08/gabow/README.md`. Independent proof:
`tests/round8/gabow-guarantee.md`.

### Direct source correction in condensation order

Code: `full_scc.h::certified_full_scc<true>`. Source: **own analysis** of the
redundant two-problem local solve in R7. Official hard grids improve1.626x in
R7 and now spend25--26% in its SCC solver rather than R6's59% in GR; this is
evidence to retain decomposition, not to discard it when changing the prepass.
See `07/evaluation/problem_grid-nhard-1e6-1-c1/profile-001/profile.json` and
`research/round08/profiles.md`.

Start source0/others INF; process components in source-to-sink order. Queue
finite incoming source labels and correct them directly along internal arcs.
On queue exhaustion, propagate crossing arcs once. There is **no local q and
no local heap**. A single reached SCC still bypasses this method. FIFO uses
the same uniform32(outgoing_arcs+vertices+1) local cap as the earlier local
correction, including explicitly charged predecessor checks. Every returned
cycle is simple, source-reachable, and explicitly negative in original weights;
every distance answer passes source0/finite-reach/all-triangle certification.

Expected effect: eliminate a separate all-source optimization and a second
local traversal/heap on decomposable graphs. Independent whole-portfolio
measurements support it: mixed16 **1.0367x**, original SCC18 **1.1825x**, fresh
SCC16 plus two numeric regressions **1.1869x**, all outputs checked. Pape was
indistinguishable in aggregate; FIFO is simpler. SLF was weaker. Exact variants,
proof, numeric/fuzz/extraction-cap tests and records:
`research/round08/component/README.md`.

### Ordered correction feeding warm GR

Code: new `ordered.h::bounded_ordered`, `main.cpp::{bounded_topological,main}`.
Source: **own analysis**, starting from the standard ordered Gauss--Seidel/Yen
idea and R7's bounded GR state machine. No convergence theorem is used for
the runtime bound. Motivation: all four R7 planted profiles still spend74--77%
of sampled CPU in GR; random negative-cycle profiles48--55%. Example:
`07/evaluation/problem_planted-zero-1e6-2-c1/profile-001/profile.json`, whose
GR checked-add/admissibility/reverse-finish samples cover about49% of total.

After DAG and local-SCC attempts, run ascending/descending natural-index
correction from source0, scanning only dirty tails, with a fixed **4N** cap,
N=reached vertices+outgoing arcs+1. Natural order is built by membership marking
and a linear compressed-index scan, not sorting. The selected instantiation is
`<4,true,false,false>`: no tree seed, no directional edge partition. All stores
are checked64; source-walk attainment holds even on **every false return**.
Predecessor cycles and final distance certificates remain exact.

On false, GR keeps those finite attained labels/INF and schedules every reached
vertex active. It retains its independent64N cap, checked sums, admissible-DFS
cycle validation and final certificate. Main passes an explicit boolean: if
ordered correction is disabled, GR uses its original source-only reset instead.
Later Pape always reconstructs simple discovery-path seeds; nothing makes a
failed long walk a trusted potential or shortest distance.

Expected effect: bounded preliminary propagation improves the starting point
of GR without throwing away the spent work. This was not true of merely adding
ordered sweeps: discovery/natural/split-Yen cold prefixes generally regressed.
Ordered4→cold GR was .989x in a paired mixed comparison, whereas preserving
labels gave **1.056x**, including long/zero-ring gains. Linear natural-order
construction gave **1.046x** in a second comparison, versus1.041x with sorting.
Full results and separate proof: `research/round08/ordered/{README.md,guarantee.md}`.
R5's unsuccessful *plain BFS-seeded GR* is not retested or claimed successful:
the new labels result from actual bounded correction, possibly partial walks.

GR also clears output cycle on entry and builds extraction into a local
candidate, committing only after the complete negative sum. Isolated R7 GR
could leave a partial witness on extraction-budget failure, but its normal next
tree repair cleared that vector at entry. This is defensive contract cleanup,
**not** a demonstrated wrong answer in the accepted R7 default program.

### Implemented but rejected: functional-policy potentials

Source: **own analysis** jointly derived from the repeated near-tight-cycle
costs; not a claimed implementation/convergence bound of Howard's algorithm.
`research/round08/policy/program/policy.h` selects one incoming original arc
per vertex, evaluates the entire functional pseudoforest, detects negative
cycles by exact sums, and solves nonnegative policy cycles with two forward
passes plus tree unwind. After8/16 evaluations accept only full original
feasibility; otherwise discard and fall through to accepted methods.

Tested violated-only policies, a complete minimum-incoming seed, full argmin
policies every iteration, and proved-safe native64 evaluation. Complete seeds
solve every pure one-incoming test ring in one evaluation, validating cycle
evaluation itself. Chorded16k cases sometimes gain1.5--1.7x. But large/chorded
and existing50k rings often cap; full argmin can oscillate. Whole-suite
speedups remain **.807/.741x** (violated-only8/16), **.908/.925x** (complete seed),
**.879/.891x** (full policies), **.904/.934x** (native full policies).

All756 timed outputs were checked. Direct exact-oracle/checker tests produced
3497 correct completed answers and103 explicitly recorded safe misses in3600
attempts; sanitizer variants had no diagnostics. Reject the universal prefix;
do not infer a bound or gain from pure rings, or select it using known planted
facts. Proof/configurations/negative results:
`research/round08/policy/{README.md,summary.json}`. A genuine cycle-mean/bias
policy algorithm remains a distinct future direction, not something validated
by this simpler experiment.

## 3. Earlier changes

Official R7 measurements replace the earlier local predictions:

| Family | R6 CPU geomean | R7 CPU geomean | R6/R7 |
|---|---:|---:|---:|
| acyclic negative |.088963|.091525|.9720|
| augmented GOR / RD |.129700 / .170683|.128809 / .167828|1.0069 /1.0170|
| bad BFCT / bad GOR |.127467 / .111297|.159641 / .131250|.7985 / .8480|
| hard grid |.194209|.119459|1.6257|
| planted long / zero |.653210 / .727871|.619892 / .698056|1.0537 /1.0427|
| random NC / potential |.249863 / .207565|.254339 / .210763|.9824 / .9848|

Evidence: ordinary `07/evaluation/problem_*-c*/result.json` and latest profiles,
all exact record paths retained in `research/round08/profiles.json`.

* **Keep R7 original-graph decomposition, change acquisition and local solver.**
  Official grid benefit is large and reproducible; expensive complete Tarjan
  hurts adversarial DAGs. The new representation and direct engine address
  different costs, not a name/size-based choice to skip decomposition.
* **Keep R7 SIMD parser unchanged.** Canonical families avoid most scalar work,
  but acyclic/grid/random profiles still sample scalar parsing heavily. A
  broader syntax parser is an open experiment, not silently claimed solved.
  This round's work changes algorithms instead of retuning parser thresholds.
* **Keep R6 discovery-parent seed invariant and R5 native checked arithmetic.**
  Neither is weakened by one-word SCC tags or arbitrary attained warm walks;
  later simple seeds are explicitly regenerated.
* **Keep R4 adaptive DAG potentials and R3 radix/compact graph/backstop.**
  Augmented profiles still finish by certified DAG potential plus exact radix
  Dijkstra. No late/general stage is sampled on ordinary successful R7 runs;
  that does not remove its correctness/time-bound role.
* **Keep earlier LCT/disassembly/scaling/layout/row-sort universal prefixes
  rejected.** The new policy experiment failed for different reasons and its
  sources are retained; no old negative result is relabeled as a speedup.

## 4. Overfitting check

No evaluated input was read. Only permitted records and own graphs were used.
No benchmark names, seeds, sizes, fingerprints, stored answers or per-family
settings appear in `src/`. One-SCC bypass, singleton DAGs, source reachability,
and nonnegative edges are structural facts. Natural index order is a uniform
iteration order, not instance recognition; label/arc permutations and alternate
sources are tested independently. Tag encoding uses only the declared count
domain. Caps32/4/64 apply uniformly, with no fitted per-instance selector.

Tests include all source-reachable/nonreachable combinations, positive/zero/
negative SCCs, parallel arcs, self-loops, deep and shallow DAGs, long tight
rings, full signed32 weights and true64 distances. Independent Kosaraju and
DFS-seed oracles audit the path-based decomposition separately from graph
answer checks. Direct numeric drivers prove that actual new engines execute;
success is not silently attributed to an earlier certificate or later fallback.

After freezing the combined source, regenerated DAG, potential, hidden-cycle
and grid cases at4096/about100000 nodes, seeds2844096 onward, up to600000 arcs;
and compared on16 freshly regenerated SCC-chain graphs plus two extreme
regressions. All140 alternating paired outputs passed. Potential/grid vectors
and numeric SCC extremes additionally matched exact independent expectations.
No selector was added to recover individual losses. The fresh mixed8 suite is
neutral overall, despite the favorable established mixed16/SCC results.

## 5. Tests

Build from `src/`:

```
PATH=/home/jyonggang/.local/share/mhc-toolchain/bin:$PATH sh build.sh
```

C++20 `-O3 -DNDEBUG -g -Wall -Wextra -Wshadow`, unchanged flags, no global AVX2
and no threads. Build succeeds without warnings in10.905903 CPU/11.652911 wall
seconds; `tests/round8/{build.json,build.log}`. Final hashes:

* main.cpp: `2688e66546b21a82de60557706bac72899ea449269290c9edd4d74b46e667955`
* full_scc.h: `bf83cdaff489481e40e8c04b8d05d8b581eefac1ff007e23eb1c5f6d259c45c7`
* ordered.h: `e05a93da0c10a2f7fccd4637e2ffb7a850cb7de5ec96f6eda4c12e4eb5395763`
* solver: `96faf21f2df534dfeb5050cbc9e132caa750c7c33bf91820b579a13621747046`

All eight inherited headers and build.sh are byte-identical to accepted R7.
Input/Graph parsing and final general mapping/reweighting are also unchanged.
Independent exact-final-source audit: `tests/round8/guarantee.md`.

| Final-source test | Result / record |
|---|---|
| Original fixtures |116/116 checker accepted, solver CPU .747014s; `tests/results/round8-final-fixtures.json`|
| Structural fixtures |133/133 accepted, solver CPU2.088855s; `tests/round2/results/round8-final-structural.json`|
| Fresh differential fuzz |3000/3000, seed860000, six classes500 each, exact Python integer Bellman--Ford +official checker; `tests/results/round8-final-fuzz.json`|
| Native parser boundaries |213/213, exact final binary; unchanged Input/SIMD/Graph prefix hashes verified; `tests/round8/{io_boundary.json,io_hash.json}`|
| Full UBSan numeric |236/236 exact/checker, max magnitude4,398,046,511,104; `tests/round8/numeric/report.json`|
| Full UBSan SCC boundaries |90/90 exact/checker, max magnitude1,099,511,628,287; `numeric/scc-report.json`|
| Direct SCC-only UBSan |90/90,60 distances/30 cycles, zero optional misses/fallbacks; `numeric/scc-direct-report.json`|
| Direct ordered→warm-GR UBSan |236/236,91 ordered successes/71 warm-GR/74 exact self-loops, no later fallback; `numeric/ordered-warm-report.json`|
| Forced late seed reconstruction |120/120 exact/checker,101 necessarily reach reconstruction; DAG/local-SCC/ordered/GR disabled only in test build; `tests/round8/late/report.json`|
| Forced general mapping |108/108 checker accepted, solver CPU34.660131s; immutable source/header hashes; `tests/round8/general/report.json`|

The numerical rows are652 executions across modes, not652 unique graphs; fresh
label/arc permutations use890000/891000/892000 seeds. No UBSan diagnostics.
The general test disables the optional cyclic portfolio, but exact early
nonnegative/self-loop/singleton-DAG paths still apply; not every one of108
cases necessarily enters the backstop. The direct drivers have no such later
fallback. Numeric reproduction and hash details: `tests/round8/numeric/README.md`.

Prototype tests are separately recorded, not relabeled final runs: two1200-case
Gabow metadata/answer UBSan audits; direct component1200-case exact/checker UBSan
with a dummy predecessor source and no negative-self-loop shortcuts; direct
ordered/hybrid fuzz and forced numeric replays; and functional-policy tests.
Partial-witness cap exhaustion is forced in component/ordered research tests;
false returns preserve empty cycles. No optional miss is counted as solved.

Final paired CPU comparisons (process user+system, alternating order, each
solver pinned to one core, all outputs checked):

| Suite | Repeats | R7 seconds | R8 seconds | R7/R8 |
|---|---:|---:|---:|---:|
| Established mixed16 +checked warmup, CPU23 |3|.0308050|.0283891|**1.0851x**|
| Fresh SCC16 +2 numeric regressions, CPU22 |3|.0132272|.0105465|**1.2542x**|
| Fresh mixed8, CPU22 |2|.0325009|.0325264|**.9992x**|

Records: `tests/round8/results/{mixed16.json,scc-comparison.json,validation.json}`;
96+108+32 timed answers accepted, plus16 checked mixed warmups. They are **local
comparisons**, not official Round8 scores. On fresh mixed8 the100k subset gains
1.0358x,4096 subset loses to.9639x. Mixed16 gains include generic SCC1.410x,
grid1.226x, long/zero rings1.132/1.145x; fan-chain loses to.941x and variable
GOR to.981x. Correctness work overlapped on other cores and very short timings
are noisy; do not pool different reports' absolute times into a claimed score.

## 6. Guarantee

`tests/round8/guarantee.md` independently audits exact frozen sources, including
integration/disable flags and all false-return state. Gabow's separate proof
is `tests/round8/gabow-guarantee.md`. The unchanged accepted backstop is mapped
precisely in `rounds/07/proposal/rationale.md`, Section6. The complete argument
is summarized here by code location; no new heuristic needs to converge.

### Representation and exact inherited paths

`graph_types.h`, `main.cpp::{Input,Graph,Output}`: n,m<=INT32_MAX justify uint32
IDs/counts/CSR offsets and a disjoint UINT32_MAX sentinel. External fields are
validated before narrowing; signed32 lengths and signed64 costs are distinct
from INF. Sparse compression retains source/every endpoint and omits only
isolated nonsource vertices; inverse output restores every label and omitted
infinity. Ordered maps cost O(m log(2n)); CSR/output cost O(m+n), space O(m+n).
Parsing is linear in text size, or O(m+n) words in ordinary bounded-width
DIMACS representation. Let B=2^31 and A=(n-1)B<2^62; original simple paths fit64.

The exact unchanged scalar/SIMD readers parse the same valid tokens. AVX2 is
feature dispatched, guarded speculative loads stay inside reserved EOF pages,
and all ctz inputs/digit arithmetic have the R7 checked range proof. Eight-digit
pair/quad conversion never saturates; larger/unusual valid forms fall back
without committing the pointer. No input change is hidden in algorithm tests.

`main::{dijkstra,potential_dijkstra}`, `radix_heap.h::LazyHeap64` are exact
nonnegative/reduced-cost Dijkstra. Feasible attained all-source phi lies in
[-A,0]; monotone keys d-phi are nonnegative and<(2n-1)B<2^63. Stale entries scan
nothing, each entry redistributes at most64 times: O(64m+n) work and O(m+n)
space. The removed local-q source heap needs no new shifted-key argument.

### New source SCC acquisition and early answers

`full_scc.h::decompose_full_scc`: DFS cursors implement ordinary recursion
iteratively. Pending vertices are discovered but unassigned; increasing
candidate roots partition them into strongly connected blocks. An edge to
an active target joins its block through the live DFS path, merging all later
roots. The earliest root precedes that target, so popping cannot underflow.
On finishing a candidate root, all its members' outgoing arcs are processed;
an arc to another pending block would already have merged it. Thus it emits
one maximal SCC whose crossing arcs point only to completed SCCs. IDs are
sink first, and descending ID order is topological.

Assigned preorder/ID is at most n-1<=2^31-2. Hence unseen0xffffffff,
active0x80000000..0xfffffffe and completed0..0x7ffffffe never collide. Test
unseen first. Roots contain only active tags, so comparisons are preorders,
never component IDs. Component/member prefix sums<=n and cursor endpoints<=m
fit native indices; +1 allocations widen before addition.

Discovery through real reached arcs yields exactly the forward-closed reached
set, each outgoing arc once, and parent-before-child discovery order. A new
seed extends a simple tree path to a previously unseen target, so fits64.
Early negative self-loops are reached real one-node cycles; main consumes that
answer before any incomplete component metadata. No reached negative arc
permits ordinary Dijkstra regardless of unreachable cycles. All-singleton
SCCs form a DAG ignoring remaining nonnegative self-loops; reverse member-order
relaxation from attained seeds gives exact SSSP. A one-edge temporary candidate
has magnitude<nB and fits64. Unreached vertices stay INF.

Each vertex enters/leaves DFS/pending/root stacks once, each root is popped once
across **all** merge loops, and each arc cursor advances once. Initialization
and grouping are linear. Deterministic time/space O(m+n), without recursion.

### New direct component correction

`full_scc.h::certified_full_scc<true>` replaces d with source0/others INF.
Condensation induction makes each finite entry an attained source walk from
solved earlier components. FIFO initializes every finite entry, and every
strict internal decrease appends a real arc and queues its target unless
already queued. Queue exhaustion implies every internal inequality. Strong
connectivity and an entry imply finite labels throughout, also explicitly
checked. No later component can return to improve a solved one. A single
crossing pass supplies all later entries. Final source0, all-reached-finite
and signed128 all-original inequalities plus attainment prove exact distances.
Unreached labels remain INF; summing feasible inequalities excludes any
reached negative cycle.

Pred cycles use actual internal arcs among independently known reached nodes.
Functional-graph coloring gives distinct vertices; reverse order gives arc
direction; the signed128 original sum must be negative. Commit a complete local
candidate only immediately before true. Every false return leaves cycle empty.
All stored source-walk additions are overflow/INF checked; speculative walks
need not be simple, so no unjustified simple-path arithmetic shortcut is used.

For component c, queue/arc/predecessor work is capped32(O_c+V_c+1), where O_c
includes **all** arcs with tails there. Checks additionally precharge4V_c+1 for
resets/outer scans. Counter arithmetic fits64; one free circular queue slot
prevents empty/full collision. Components partition reached nodes/outgoing
arcs, so summed caps are32(M+R+#components)=O(m+n). Setup, crossing and final
scans are linear. One-SCC bypass is constant after decomposition. This is a
bounded deterministic O(m+n) method, not unbounded SPFA.

### New ordered false-state contract and warm GR

`ordered.h::bounded_ordered<4,true,false,false>` builds natural order linearly,
resets d to source0/others INF before any possible false, and dirties source.
Every dirty tail is finite and attained; checked addition before storing an
improvement extends a real source walk. Overflow, budget failure, predecessor
failure or final-certificate failure can therefore leave only attained finite
walk costs or INF. No failed local-SCC potential/label is reused. Every false
also leaves cycle empty. A true cycle has real distinct predecessor nodes and
explicit negative128 sum; a true distance answer has source0/finite-reach/
all-original inequalities. This proves exactness independently of scan order.

Every directional vertex visit, row arc, pending-dirty visit, predecessor root/
path/cycle visit charges the fixed4(M+R+1) budget. Even no-dirty iterations
charge2R visits, so the syntactically infinite loop cannot be unbounded. Color
reset/recoloring costs O(R) per periodically separated check; at most Factor+1
such overheads occur. Initialization and final certificate are linear. Factor
has static bounds1..1024; selected4 and all native counters fit64. Time O(m+n),
space O(n), on every graph and every false outcome.

`main::bounded_topological` receives warm=true only after this actual call
returned false. Activate all reached vertices; infinite active roots cannot
start DFS, and finite/INF admissible exploration never adds to INF. During
each DFS labels are fixed; an ancestor path/backedge is a simple original cycle,
and explicit128 summation validates negativity. Checked64 reverse-finish
relaxation preserves source-walk attainment. Final source0/finite/all-triangle
certificate remains mandatory, so arbitrary warm walks (even source<0 on a
negative-cycle input) cannot give a false distance answer. Local witness commit
preserves empty cycle on every false. GR retains its independent64N work cap;
all-active startup and one final certificate add linear work only.

If `DISABLE_ORDERED`, warm remains false and GR source-resets. If GR is disabled,
later tree repair still resets/regenerates labels. `FORCE_GUARANTEED` skips the
entire speculative block. Later Pape's discovery-order regeneration extends
only to still-infinite vertices, giving real **simple** source paths by parent-
before-child induction. SLF resets to source-only; rescue/general own their
state. No failed prefix pollutes a later trusted potential or bypasses checks.

### Retained bounded portfolio and expected near-linear backstop

`dag_potential.h::certified_dag_potential`: at most four linear retained-DAG
attempts give attained nonpositive all-source labels and must pass every
original128-bit inequality before reweighting. Cyclic later cutoffs are failure;
an all-negative residual predecessor cycle is a real negative cycle.
`tree_repair.h::bounded_tree_repair` and `main::bounded_queue` retain8N/32N caps,
attained walk labels, checked stores and exact cycle checks. Tree repair checks
final inequalities; SLF queue exhaustion certifies them by its relaxation invariant.
`scc_correction.h::certified_scc_correction` has at most four linear phases,
real negative original witnesses or attained feasible super-source potentials.
All are O(m+n), regardless of success; there is no unbounded BF escape.

The final main wrapper is byte-identical to R7: remove unreached vertices,
keep minimum parallel edges by ordered maps O(m log(2n)), solve in an exact
reached-list bijection and map back. Both reductions preserve distances/cycles.
General reweighted source Dijkstra uses an indexed heap O((m+n) log(2n)) and
checked512-bit `weight.h::Weight`, with exact inverse conversion to signed64.

`restricted.h::Solver::{solve,lazy,decompose,run}`, `restricted_potential`
keep attained all-source walks, bounded failures off promise and final
feasibility. Restricted promise is minimum edge -1 and cycle mean at least1;
SCC factoring/diameter certificates preserve it. For L=ceil(log2(max(n,2))),
lambda=L+1, N=m+n+1, full trials cap2^20*N*lambda^3. Independent OS words and
exact block-geometric radii are charged. Expected path cut hits<=80L; good
recursion shrinks size*kappa by3/4 except one initial split, at most6lambda
levels with per-level disjoint size<=2N. Good-prefix expected work
<72000Nlambda^3<2^18Nlambda^3; Markov/classification/radius-tail bounds give
success probability>1/2 on restricted inputs. Every speculation/trial is capped.

`guaranteed.h::no_negative_oracle` scales by4n, uses certified
ceil(residual/unit)+1 restricted calls to reduce negative magnitude to3.
A negative original simple cycle would then have residual sum<=-4n but>=-3n,
impossible. Clamp residual negatives, run exact indexed-heap Dijkstra, recover
by signed floor division and check feasibility. Amplified calls succeed with
probability>=31/32 on no-negative-cycle inputs; failures cannot certify false
potentials.

`feasible_potential_or_cycle` uses n^2+1 scaling and amplified threshold search
with certified feasible upper endpoints. With constant probability all search
decisions are correct. A real negative cycle's true threshold T>n; at that
threshold the[0,n] reduced filter retains a zero reduced cycle and every retained
cycle obeys `(n^2+1)w(C)<=(n-T)|C|<0`. `extract_cycle` independently verifies the
simple forward cycle's original negative sum. Failed bounded trials restart.
Randomness affects only running time, not the validity of an accepted answer.

The inherited conservative magnitude bound<2^320 fits checked512 bits; general
budgets fit unsigned128. Expected backstop time is
`O((m+n) log^3(2n) H^2 log^2(H+2))`, H=log(2n)+log(2W). Effective signed32
negative bounds permit2<=W<=2^31, placing this within
`O((m+n) polylog(n) log W)`. All submitted new stages add deterministic
O(m+n) word work and O(m+n) space, including arbitrary negative-cycle inputs.
The program remains one process/thread and meets the same expected bound.
