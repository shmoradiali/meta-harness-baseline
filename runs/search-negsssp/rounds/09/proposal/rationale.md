# Round 9 rationale

## 1. Starting point

Started from accepted round 8, at
/home/jyonggang/meta-harness-code/runs/search-negsssp/rounds/08/harness.
Hereafter rounds/ is relative to that run's parent directory. R8 passed
60/60 official runs: CPU geometric mean .1714s, 3.6830x round 1, maximum
RSS 46.5MB. Extracted unrounded R7/R8 records give .202312622/.171375723s,
or 1.1805209x improvement. These replace the previous local prediction.
Exact ordinary/profile paths and reproducible extraction are retained in
research/round09/{extract_profiles.py,profiles.md,profiles.json}.

This is a **structural graph-transformation experiment**, with supporting
construction and parsing experiments. Hypotheses: eliminate maximal degree-one
chains before solving, rather than repeatedly traversing their interiors;
certify and exploit topological order already present in IDs/input records;
and cover more scalar-fallback syntax without disturbing canonical SIMD
parsing. We also implemented incoming-edge gather correction and rejected it
after measuring its full layout-construction cost. No new convergence theorem
is assumed for any speculative solver.

## 2. Changes

### Exact chain elimination and a bounded reduced kernel

Code: new src/chain.h::bounded_chain; src/main.cpp::main calls it after the
complete source SCC pass and singleton-DAG exits, **before** DAG potentials.
Source: own analysis, informed by R8's remaining repeated-sweep cost. For
example 08/evaluation/problem_planted-long-1e6-2-c1/profile-001/profile.json
still spends 43.8% in GR and 17.9% in failed DAG potentials; the corresponding
planted-zero profiles spend 41.6–47.9% in GR. This motivates testing a graph
transformation; it does not establish hidden graphs' degree distribution.

Always retain source. Suppress only reached nonsource vertices whose **global
original** indegree and outdegree are both exactly one. Replace each maximal
path by a signed64 composed arc, recording its first original arc. Interiors
are disjoint; a pure unanchored one-in/one-out cycle is unreachable, whereas
a source-containing ring has the retained source anchor. Global indegrees
include parallel arcs and arcs from unreachable tails, conservatively avoiding
incorrect suppression. The original Arc32 graph is never altered.

The reduced graph uses checked64 Pape correction with fixed work cap
64(k+l+1), including cycle-check work. Simple reduced negative cycles expand
along original arcs to simple original cycles and are summed again in128.
Distance success reconstructs every suppressed node and certifies source0,
finite reach and **all original** triangle inequalities. Any miss resumes the
unchanged original-graph portfolio. A cheap outdegree-one necessary filter and
then an exact suppression count require at least one eighth of reached nodes
to vanish; these are uniform structural tests, not benchmark selectors.

Expected effect: large reductions on subdivided cyclic graphs, limited overhead
on branching graphs. Measured in research/round09/chain/: mixed16 is neutral
(1.0087x and matched-placement 1.0133x); fresh18 gives 1.8258x and 1.8743x.
Matched Pape64 after-DAG gives only 1.4770x on the same fresh cases, supporting
the selected placement without confounding queue policy/cap. Both placements
remain neutral on mixed16 and unsubdivided controls. Proof, configurations,
numeric and cap-failure tests: chain/{README.md,guarantee.md}. This is a new
capability even if the unread official graphs offer no chains to eliminate.

### Certified numeric-order DAGs and CSR-free streaming

Code: src/main.cpp::Graph::Graph and the first two branches of main.
Source: own analysis. Evidence: R8 acyclic constructors consume 85.5–89.0%
of sampled CPU; bad-BFCT2 source SCC acquisition consumes 63.3%, with no cyclic
solver used. Examples: 08/evaluation/problem_acyc-neg-1e6-2-c1/profile-001/
profile.json and problem_bad-bfct-1e6-2-c1/profile-001/profile.json.

After parsing/compression, certify that all nonself arcs point in one numeric
ID direction and all self-loops are nonnegative. Conflicting orientations or
any negative self-loop reject, often immediately. If nonself tails also arrive
in that same topological order, relax Raw arcs once and return an owned exact
distance vector **without building CSR**. Main outputs it before any graph
algorithm/CSR access. Otherwise, if direction alone is certified, build CSR
and relax rows once in that direction. Rejected inputs retain the R8 pipeline.
The certificate is over every arc, not a guess based on an input name or size.

Expected effect: avoid SCC traversal on certified DAGs and CSR allocation/
scatter when streaming is additionally possible. Isolated mixed16 gain is only
1.011x (neutral). Eight fresh isomorphic 80k-node/400k-arc controls compare
ascending/descending IDs, sorted/shuffled tails and permuted IDs: streaming
1.1618x overall, 1.5253x on ordered-ID/sorted-tail cases, 1.2186x with shuffled
tails, .9900x on permuted-ID rejection controls. Every complete distance vector
also matches an independent DAG oracle. Preserve the conservative rejection,
not an inferred shortcut on relabeled graphs. Details and lifecycle proof:
research/round09/stream/README.md and research/round09/final-audit.md.

### General SIMD cold fallback

Code: src/main.cpp::{arc_tokens_general,Graph::read_simd}.
Source: own analysis. Evidence: unchanged R8 parser still spends 34.8–39.0%
in Input::integer and 15.8–18.8% in Input::space on acyclic profiles; grid and
random families also have substantial fallback samples. The profiles do not
reveal hidden text syntax. Therefore test varied syntax on own graphs.

Keep canonical eight-digit SIMD first. Only after its rejection, recognize
three fields up to ten digits in one32-byte classification: horizontal spaces,
tabs/CR, optional endpoint pluses and either weight sign. Shuffle into three
four-digit groups, assemble exactly in64, validate the original signed32/count
domain **before narrowing**, including INT32_MIN. Every failure leaves both
output arguments untouched, so the complete scalar reader restarts. Existing
guard-page mmap and CPU feature dispatch remain unchanged; no global AVX2 flag.

Expected effect: lower scalar costs without lengthening the canonical path.
Isolated fallback gains 1.0288/1.0404x on mixed16 and 1.0959x on16 format
replicas. Integrated one-classification, short-conversion hybrids and per-number
SIMD were implemented but weaker overall; retain the simpler second recognizer.
Research sources, 560 checked benchmark answers, syntax controls and exact
recognizer proof: research/round09/parser/README.md.

### Implemented but rejected: incoming-CSR gather correction

Source: own analysis of scattered writes in the ordered push prefix.
research/round09/pull/pull.h builds reverse CSR and gathers each destination's
best incoming candidate into a register, before the same warm GR. Tested
alternating Gauss–Seidel4/8, forward-only8 and frozen/Jacobi8, with independent
linear work caps, exact attainment/certificates and clean false-state contracts.

Mixed16 speedups .964/.970/.999/.886x; fresh12 .917/.919/.861/.742x. Reverse
construction and repeated full gathers outweigh fewer destination stores;
frozen passes cannot propagate an entire path within one sweep. All340 timed
outputs, 5000 direct differential UBSan runs and236 numerical cases pass.
Reject this universal prefix, preserve research/round09/pull/{README.md,
summary.json} and code. A negative experiment is not silently retuned into a
per-family selector, nor confused with the retained outgoing warm-label idea.

## 3. Earlier changes

Official R8 ordinary records, not this round's local controls:

| Family | R7 CPU geomean | R8 CPU geomean | R7/R8 |
|---|---:|---:|---:|
| Acyclic negative | .091525 | .085261 | 1.0735 |
| Augmented GOR / RD | .128809 / .167828 | .124635 / .173991 | 1.0335 / .9646 |
| Bad BFCT / GOR | .159641 / .131250 | .137650 / .119303 | 1.1598 / 1.1001 |
| Hard grid | .119459 | .115916 | 1.0306 |
| Planted long / zero | .619892 / .698056 | .349330 / .345547 | 1.7745 / 2.0201 |
| Random NC / potential | .254339 / .210763 | .252752 / .203500 | 1.0063 / 1.0357 |

* **Keep ordered correction feeding warm GR.** Planted families supply 76.93%
  of total logarithmic speedup. R7 GR used74–77%; R8 GR42–48% plus about10%
  ordered work. All four still reach GR. Random-NC trades19–21% ordered work
  for lower GR work and is neutral overall; do not claim the planted gain
  everywhere. This supports retaining useful attained labels, not discarded
  cold prefixes or R5's already-rejected BFS-seed-only GR.
* **Keep path-based source SCC acquisition; add only certified bypasses.**
  Bad-BFCT/GOR gains match the intended lower metadata cost, but the second
  adversarial inputs still spend63/46% in source SCCs. The new DAG order
  certificate addresses this remaining cost without dropping decomposition
  on arbitrary cyclic graphs or guessing acyclicity.
* **Keep direct source correction in original SCCs.** Hard grids preserve
  R7's much larger1.626x gain and improve another3.1%; local-SCC share falls
 25–26% to18–19%. No GR stage is reached in those profiles. Do not pay for
  incoming CSR there merely because it is a new representation.
* **Change parser coverage, not its proven canonical path.** R8 made no parser
  change; its speedup cannot validate a broader parser. This round measures
  that idea separately with diverse-format replicas and direct token oracles.
* **Keep R4 adaptive DAG potentials, R3 radix/compact graph and the exact
  backstop.** Successful DAG potential plus radix still uses44–57% on
  augmented graphs. Failed original-scale DAG attempts cost9–21% elsewhere,
  motivating chain-first as an experiment, not global deletion of the stage.
* **Keep rejected earlier experiments rejected.** R8 simple functional-policy
  evaluation, R7 multiscale Pape, R6 early reduced-SCC feedback, R5 LCT/tree
  pivots and heap batching, and earlier row-sort/layout universal prefixes
  were not submitted in R8; its official result cannot be evidence for them.
  Exact paths and negative findings remain in their research/round0*/README.md
  files and the preceding rationales. Chain suppression is not a rebranding
  of dynamic-tree pivots or a claim that a plain Pape schedule is near-linear.

## 4. Overfitting check

No evaluated graph input was read. Only permitted records and own-generated
graphs were used. There are no benchmark names, evaluated sizes, seeds,
fingerprints, stored answers or family-specific settings in src/. Constants
8 (suppression fraction) and64 (reduced-work factor) are uniform. Chain
eligibility measures actual full degrees; numeric direction/stream order are
fully verified structural certificates, not labels used to recognize an input.
SIMD selection measures syntax and CPU capability, not graph identity.

Controls include uncompressed branching graphs, randomized labels/arcs and
sources, unreachable negative rings and incoming arcs, mixed orientations,
late certificate conflicts, signed32 extrema and true64 composed distances.
Both signs of long chain sums and cycle totals−1/0/+1 are checked. Independent
CSR/token oracles include declared n and labels through INT32_MAX, avoiding
unnecessarily enormous output by inspecting exact restored-label storage.
The current Round9 guarantee explicitly bounds n,m; obsolete earlier-round
unbounded-count requirements are not silently used to justify this model.

After freezing source, generated eight new DAG/potential/hidden/grid cases
at4096/about100000 nodes, new seeds9914096 onward, up to600000 arcs. All paired
outputs passed; potential/grid vectors also match independent exact vectors.
Final replay also covers independent chain18, varied-format16 and isomorphic
DAG-order controls. No selector was added for individual timing losses.

## 5. Tests

Built in src/ with toolchain bin first on PATH: sh build.sh. Flags remain
C++20 -O3 -DNDEBUG -g -Wall -Wextra -Wshadow, one process/thread, no global
AVX2. Build is warning-free: **11.462574 CPU /12.178573 wall seconds**.
tests/round9/build.{json,log} records command, hashes and time. Final solver
SHA256 is 96bd57c68bf02c55a6de50370833ccc7bb0b6526f096dbbfb1e6628bb780e874.

Frozen-source verification (every whole-program answer checked officially):

| Suite | Result | Record |
|---|---:|---|
| Existing fixtures, several sizes, SPLIB grid/random/DAG |116/116|tests/results/round9-final-fixtures.json|
| Structured/adversarial/DAG/SCC and variable-format fixtures |133/133|tests/round2/results/round9-final-structural.json|
| Fresh six-class Python Bellman–Ford differential fuzz |3000/3000|tests/results/round9-final-fuzz.json|
| Full-source numeric UBSan, expected magnitudes to4.398T |236/236|tests/round9/numeric/report.json|
| Direct chain UBSan, composed lengths through±8.796T |36/36|tests/round9/numeric/chain-report.json|
| Page/EOF/syntax/signed32 boundary answers |213/213|tests/round9/parser/boundaries.json|
| Independent exact parser/CSR UBSan oracle |2000/2000|tests/round9/parser/csr-oracle.json|
| Direct general SIMD UBSan recognizer/failure-state oracle |200000/200000|tests/round9/parser/tokens.json|
| Forced general backstop, new DAG shortcuts disabled |108/108|tests/round9/general/report.json|
| Forced late fallthrough/reconstructed source seeds |120/120|tests/round9/late/report.json|
| Independent actual-source lifecycle/answer UBSan |75/75|research/round09/final-audit/replay.json|

Direct Graph/algorithm drivers disable streaming so they intentionally receive
complete CSR; the lifecycle driver separately checks empty-CSR early objects.
Forced general builds use FORCE_GUARANTEED and DISABLE_DAG_ORDER (exact original
nonnegative/selfloop/singleton-DAG answers may still exit early). Forced late
builds additionally disable chain, ordered, local SCC, DAG potential and GR;
100/120 cases must execute the late seed-regeneration path. All source snapshots
remain unchanged; ordinary compiler warnings for unused disabled functions in
forced builds do not occur in the production build.

Before integration, direct chain tests include1200 UBSan attempts (1061 exact
answers,139 clean structural misses),600 cap1 attempts (314 exact answers,
201 budget and85 structural misses),600 full cap1 answers and300 traced full
answers confirming91 real budget fallthroughs. Every optional miss has empty
public cycle. The prototype DAG shortcut passed1602 exact/checker UBSan cases.
Research reports preserve misses as misses, not as solver successes.

Final paired measurements, whole solver pinned to one core, alternating order,
all outputs checked; CPU is child user+system excluding checker time:

| Suite | Repeats | R8 seconds | Final R9 seconds | R8/R9 |
|---|---:|---:|---:|---:|
| Established mixed16 +16 checked warmups |3|.0270388|.0260911|**1.0363x**|
| Fresh mixed8 |2|.0318359|.0314171|1.0133x|
| Independent chain18 |3|.0136882|.0074531|**1.8366x**|
| Diverse-format16 |2|.2004824|.1836159|**1.0919x**|
| Eight isomorphic DAG order controls |2|.0226616|.0198855|**1.1396x**|

Records: tests/round9/results/{mixed16,validation,chain18,formats16,dag-controls}.json.
Together they contain332 checked timed answers plus16 warmups. Source/binary
and fixture hashes are retained by the guarded independent suites; build and
final manifest identify the exact mixed-suite binary. These are **local**
comparisons, not an official Round9 score. Mixed/fresh results are modest and
short-run noise matters. A new structural benefit is not evidence that hidden
graphs contain that structure. Reproduction index: tests/round9/README.md.

## 6. Guarantee

Independent exact-source audit: research/round09/final-audit.md, with byte
comparisons in final-audit/identity.json. All ten inherited headers, build.sh,
Input/scalar/canonical parsing, original CSR construction tail, Output/existing
algorithms and the complete guaranteed suffix are byte-identical to accepted
R8. The added chain header is independently audited in pull/chain-audit.md;
its complete proof is chain/guarantee.md. The following gives the full argument
by implementation boundary, including all newly added work and false returns.

### Representation, parsing, output, and exact DAG branches

src/graph_types.h and main.cpp::{Input,Graph,Output}: current n,m<=2^31−1
justify uint32 IDs/offsets/indegrees and disjoint UINT32_MAX sentinel. External
fields are parsed/validated before narrowing. Heap child arithmetic is guarded
before multiplication; prefix-array allocation widens before +1. Sparse
compression retains source and every arc endpoint in increasing original-label
order; omitted vertices are isolated nonsource vertices. Output restores all
declared labels and all omitted infinities. Original simple-path magnitudes
are at most(n−1)B, B=2^31, less than2^62. Real answers fit64; INF is disjoint.
Compression costs O(m log(2n)), storage/CSR/output O(m+n).

Input maps only its reserved pages, with a zero-filled guard page beyond the
rounded file. Feature dispatch confines SIMD to supported CPUs. In
arc_tokens_general, three nonzero start masks precede ctz; distinct runs and
shift-introduced zero bits make every run-length complement nonzero. Lengths
1..10 and c+nc<32 are established before sign/prefix shifts; a-1 is guarded
and b,c>0. Prefix masks permit only actual digits, horizontal whitespace and
immediately preceding signs, with minus only at weight. Newlines cannot be
crossed. Pair results<=99 and quads<=9999 cannot saturate/overflow;12-place
zero-padding gives exact uint64 values<=9999999999. Endpoint and signed32
weight checks precede negation/narrowing. Every false preserves e/next; scalar
restarts unchanged. Loads read no farther than p+46, within the guard. Added
work O(1) per arc, O(m) total; complete parsing is O(input bytes), as required
for ordinary bounded-width DIMACS input representation.

Graph::Graph first establishes compression, then rejects either a negative
self-loop or conflicting nonself orientation. Otherwise strict ID direction
is a topological order. Nonnegative self-loops cannot improve any path. Main's
monotone-CSR branch processes every incoming predecessor first, yielding exact
SSSP by topological induction. For streaming, raw nonself tails must additionally
be monotone in that direction; the same induction applies to the single raw
pass, including repeated tails. No-nonself-arc inputs correctly keep only
source zero. Each finite value is a real simple path; a candidate including
one more arc has magnitude<=nB<2^62, so additions are safe without a speculative
overflow test. Unreachable entries stay INF. The owned early vector is
nonempty (stored n>=1); main consumes it **before all CSR access**. Otherwise
CSR is fully constructed. Classification and either exact branch are fixed
O(m+n) time, O(n) extra storage, including every rejection and destruction.

### Chain transformation, certificates, and deterministic cap

src/chain.h::bounded_chain receives only complete reached lists/counts, after
main has already consumed reachable negative selfloops. It clears cycle at
entry. Source is retained; suppression requires global original indegree=
outdegree=1. A chain cannot enter an all-suppressed cycle: its first entered
node would have an extra incoming arc. An unanchored pure ring is unreachable;
every reached suppressed vertex traces backward to a retained tail. Distinct
chain interiors cannot merge, also by indegree1. Hence construction loops
terminate and visit each suppressed vertex once in total. Parallel edges and
unreachable incoming arcs are counted exactly. The reduced graph has k<=n,
l<=m, actual path arcs, and stored immutable original first-arc indices.

A chain has at most n signed32 arcs, so every composed/partial sum has
magnitude<=nB<2^62. Repeated reduced walks are not assumed simple: each queue
addition and each reconstruction addition checks signed64 overflow and INF
collision before storage. Labels start source0/others INF; every decrease
extends an actual reduced source walk and therefore an original source walk.
Predecessor color paths give simple reduced cycles on actual arcs. A negative
128-bit reduced sum is reversed to forward order and expanded: append each
retained tail and its suppressed interiors, not the next retained head.
Retained vertices are distinct, interiors disjoint, so the original witness
is simple and reachable. Independently sum every actual original arc in128
and commit the public cycle only after strict negativity. Expansion runs at
most once and costs O(m+n), separately from the smaller queue cap. No partial
witness escapes on false.

After queue exhaustion, reconstruct all retained/interior labels as actual
source-walk costs; leave unreached entries INF. Require source0, every reached
entry finite and all original inequalities in128. Attainment proves true
distance<=label; telescoping inequalities along each source path prove the
reverse. Summing them around a reached negative cycle is impossible. Thus
distance success is exact, independently of scheduling or convergence.

Preselection, global degrees/mapping, disjoint path construction, one expansion,
reconstruction and final certificate each cost O(m+n). The reduced queue has
fixed64(k+l+1) cap, charged on every pop, arc, color reset, root/path/extraction
and recoloring visit. Each iteration charges, so no unbounded convergence loop
exists. Arrays/reversal/allocation take amortized linear or charged work.
Counts<=2^31−1 and factors statically in1..1024 keep work/threshold products
within64. Queue membership is unique in a k+1 ring. Total deterministic
O(m+n) time/space even on negative cycles and every miss.

### False-state integration and retained exact/bounded portfolio

A chain miss leaves cycle empty but may leave d partially reconstructed.
It is never trusted as a potential or warm seed. DAG potential owns phi and
success runs resetting potential Dijkstra; full-SCC correction resets source
labels unless it skips one SCC; ordered resets source0/others INF before any
possible false. Warm GR is enabled only after an actually called ordered
attempt. If disabled, GR resets cold. Later discovery seeds, SLF and general
mapping have their original independent resets. FORCE_GUARANTEED bypasses
chain entirely. DISABLE_DAG_ORDER leaves safe defaults/full CSR;
DISABLE_STREAMING_DAG keeps CSR for direct drivers. No composed signed64 arc
is passed into an inherited Arc32 kernel or the signed32 guaranteed wrapper.

The retained R8 proof is in rounds/08/proposal/rationale.md Section6 and
tests/round8/guarantee.md. In brief:

* main::{dijkstra,potential_dijkstra}, radix_heap.h::LazyHeap64: exact ordinary
  or feasible-reweighted Dijkstra. Keys are nonnegative monotone integers below
 2^63; stale entries do not scan arcs and each entry redistributes at most64
  times. Time O(64m+n), space O(m+n).
* full_scc.h::decompose_full_scc: iterative path-based DFS, candidate roots and
  pending stack find exact source SCCs in sink-first order. Each vertex/root
  is pushed/popped once, each outgoing cursor advances once: O(m+n). Unseen
 0xffffffff, active high-bit preorder and completed low IDs are disjoint under
  n<=INT32_MAX. Discovery seeds are simple real source paths. A reachable
  negative selfloop returns before incomplete metadata is consumed; no reached
  negative arc allows Dijkstra; singleton SCCs allow exact topological SSSP.
* full_scc.h::certified_full_scc<true>: process condensation topologically,
  directly correcting attained source labels. Each local cap is32(Vc+Oc+1),
  counting all outgoing and predecessor work; summed caps are O(m+n).
  Cross-component propagation is once; final original certificate or a verified
  simple negative original cycle is mandatory. Checked64 stores; false leaves
  cycle empty. One-SCC inputs skip this optional stage.
* dag_potential.h::certified_dag_potential: at most four linear attempts;
  attained nonpositive all-source potentials must pass every original128-bit
  inequality before reweighting. Cyclic unsuccessful attempts fail cleanly.
* ordered.h::bounded_ordered<4,true,false,false>: linear natural-order marking,
  fixed4N charged cap, checked stores; EVERY false leaves only attained source
  walks/INF and empty cycle. main::bounded_topological keeps only that warm
  contract, activates all reached vertices and retains its independent64N cap.
  GR ancestor witnesses are explicitly negative128 sums; every distance result
  has source0/finite-reach/all-original inequalities. Here N=R+M+1.
* main's discovery-order reseeding extends only to previously unassigned nodes,
  giving simple real paths after failed walks. tree_repair.h and main::
  bounded_queue use8N/32N caps, checked stores and exact cycles. SLF resets
  source-only and queue exhaustion establishes inequalities; tree repair
  certifies explicitly. scc_correction.h has at most four linear phases,
  only attained feasible potentials or verified original negative witnesses.

These stages add only O(m+n) fixed-factor work, irrespective of success, graph
family, label magnitudes, or negative-cycle detection speed. They cannot replace
the guaranteed fallback by an unbounded Bellman–Ford/SPFA run.

### Retained general Las Vegas guarantee

The unchanged general implementation follows **Negative-Weight Single-Source
Shortest Paths in Near-Linear Time: Now Faster!**, first author **Karl Bringmann**,
**2023**, with Cassis and Fischer (BCF), inherited from accepted earlier rounds.
Its engineering/scaling modifications and detailed probability proof are retained
in rounds/03/proposal/rationale.md Section6 and rounds/08/proposal/rationale.md
Section6; the exact unchanged-code boundary is independently hashed this round.

main's final mapping removes unreachable nodes and merges parallel arcs by
minimum weight using ordered maps, O(m log(2n)). This preserves all shortest
distances and negative witnesses. guaranteed.h::feasible_potential_or_cycle
returns a feasible all-source potential or an independently verified simple
negative cycle. The reached-list bijection maps cycles back exactly. Feasible
potentials permit exact indexed-heap source Dijkstra in wide arithmetic, then
inverse reweighting to true signed64 distances.

restricted.h::Solver::{solve,lazy,decompose,run}, restricted_potential preserve
attained all-source labels and final original feasibility. The restricted
promise is minimum arc−1 and cycle mean>=1; exact SCC factoring and diameter
certificates preserve it. For L=ceil(log2(max(n,2))), lambda=L+1, full trials
cap2^20(m+n+1)lambda^3, including randomness/classification/recursion work.
RandomWords supplies independent OS random words; ball radii use exact
block-geometric sampling, not floating approximation. Expected path cut hits
<=80L and good recursion reduces size*kappa by3/4, at most6lambda levels with
per-level disjoint size<=2(m+n+1). Good-prefix expected work is below
72000(m+n+1)lambda^3<2^18(m+n+1)lambda^3. Markov/classification/radius-tail
bounds give restricted success probability>1/2. Each failed trial is bounded
and restarted; it cannot accept an incorrect potential.

guaranteed.h::no_negative_oracle scales by4n, applies certified
ceil(residual/unit)+1 restricted calls until residual negative magnitude<=3.
An original negative simple cycle would have residual sum<=−4n but>=−3n,
a contradiction. Clamp negatives, solve exactly, recover by signed floor
division, and certify. Amplification succeeds with probability>=31/32 on
no-negative-cycle inputs. The outer wrapper uses n^2+1 scaling and bounded
amplified threshold search with certified feasible upper endpoints. With
constant probability all decisions are correct; a negative cycle has true
threshold T>n. At that threshold the [0,n] reduced filter retains a zero
cycle; every retained cycle obeys (n^2+1)w(C)<=(n−T)|C|<0.
extract_cycle independently checks original simplicity/direction/negative sum.
Failed bounded trials restart. Randomness affects time only, never accepted
answer validity.

weight.h's checked512-bit magnitude arithmetic retains the conservative
intermediate bound<2^320; general work counters are unsigned128. The conservative
expected bound remains

    O((m+n) log^3(2n) H^2 log^2(H+2)), H=log(2n)+log(2W).

For this signed32 domain the effective negative bound satisfies2<=W<=2^31,
so this is within O((m+n) polylog(n) log W). All this round's new stages add
deterministic O(m+n) work and linear storage; the complete single-process,
single-thread program preserves the required expected bound on every input.
