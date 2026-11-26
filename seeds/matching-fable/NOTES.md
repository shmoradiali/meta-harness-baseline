# Notes on the implementation

The solver in `src/` implements the algorithm of Mehlhorn and Nobahari, "Gabow's O(√n m)
Maximum Cardinality Matching Algorithm, Revisited" (`main.pdf`). It starts from the empty
matching; every iteration runs Part I, Part II and Part III and augments the paths found;
it stops when Part I finds no augmenting path. There is no greedy start and no other
matching algorithm in `src/` (the tests have a brute-force matcher and an Edmonds search of
their own, as oracles). Everything was written from the paper.

| File | Content |
|---|---|
| `src/matching.hpp`, `src/matching.cpp` | the algorithm (class `mcm::Matcher`) |
| `src/blossom_sets.hpp` | the two per-vertex records and the union-find structure |
| `src/huge_pages.hpp` | allocator that asks for 2 MB pages for the large arrays |
| `src/main.cpp` | reading the input, building adjacency lists, memory layout, writing the answer |
| `src/build.sh` | `g++ -std=c++17 -O2 -g`; makes `solver`, dynamically linked and with debug information (section 5) |
| `tests/` | brute-force stress test, checker, graph generator, scripts (section 4) |

`solver INPUT OUTPUT` is all that is needed. `--stats` prints the iterations (length of
the shortest augmenting paths, number of paths) and times to stderr.

## 1. Which code implements which part of the paper

All functions are members of `Matcher` in `src/matching.cpp` unless a file is named.

| Paper | Code |
|---|---|
| Section 1: iterate Parts I–III until no augmenting path is left | `run` |
| Section 2: labels even / odd / unlabeled, `lcp`, `lcp_odd` | `lab_`: one number per vertex holding the label and the value (unlabeled; even with `lcp`; odd with `lcp_odd`) |
| Section 2.1, Figure 4: phase 0, the free vertices become roots | first loop of `part1` |
| Section 2.1, Figure 4: the loop over the phases, growth-steps in even phases, then bridge-steps | second loop of `part1` |
| Growth-steps (Section 2.1; `for all vertices v with lcp(v) = Δ−2` in Figure 4) | `growthSteps` |
| Bridge-steps (Section 2.1; the `while` loop of Figure 4) | `bridgeSteps` |
| "u and v belong to distinct trees" / "the same tree", lowest common ancestor; the lock-step walk of Section 4 | `lockStep` |
| Forming the blossom (Figure 1): the odd nodes on both paths become even, `lcp(z) = lcp(x) + 1 + lcp(y) − lcp_odd(z)` (Figure 2) | `formBlossom` |
| Canonical paths (Section 2.1, Lemma 1) | not stored as paths: `HotRecord::par` (the even vertex a born-odd vertex was grown from) and `ColdRecord::brx, bry` (the bridge that made a vertex even, and its side) |
| Lemmas 2, 3, 6: an event never belongs to an earlier phase | `scanForBridges`, `scheduleGrowth` rely on it; test builds assert it |
| Lemma 4: `lcp(z) ≥ Δ` for a vertex made even in phase Δ | relied on in `scheduleGrowth`; asserted in `formBlossom` |
| Lemma 5, Figure 5: bridges cascade inside one phase | `bridgeSteps` empties the bucket of the phase, including events added while it runs |
| Lemma 7: `lcp`, `lcp_odd` are shortest path lengths; S after phase Δ | a statement about the algorithm; `tests/stress.cpp` checks it against an enumeration of all alternating paths |
| Section 2.3: priority queue as an array of buckets | `growHead_` (even vertices, chained through `HotRecord::link`) and `bridgeHead_`, `events_` (even-even edges) |
| Section 2.3: "the for-loop can be stopped once 2Δ > n" | `maxDelta_ = n/2` |
| Section 2.3, Figure 6: certificate of optimality | not implemented (the answer does not need it) |
| Figure 3: the worked example | `tests/figure3.cpp` runs it and compares every value with the figure |
| Section 3.1: `base` and `dbase`, the log of unions, replay at the end of a phase | `base_`, `dbase_`, `unionLog_`, `endPhase` |
| Section 3.1: log of the lcp-updates, going back to the beginning of the breakthrough phase | `labeled_` with `phaseStart_`, `evenLog_`; `part2` |
| Section 3.1: nodes of H = maximal blossoms = blocks of `dbase`, represented by their bases | a node is named by the representative of its block; `HotRecord::dBase` is its base, `ColdRecord::dNext` links its vertices |
| Section 3.1: the edges of H (even-even, even-odd, unlabeled-unlabeled, even-unlabeled) | `LabelsInH` (the rules for non-matching edges) and the tests "matching edge" / "same node" in `findAp`; matching edges of H are followed through `mate` of the base |
| Lemmas 8, 9: saps of G ↔ augmenting paths of H; lifting | `addEdgeOfH`, `liftInBlossom` |
| Section 3.2, Figure 7: `find_ap_set` | `part3` |
| Section 3.2, Figure 7: `find_ap` (grow step, blossom step, augmenting path found) | `findAp`, with the recursion kept on the explicit stack `stack_` |
| eventime, "b(y) became even strictly after b(x)" | `HotRecord::evt`, `time_` |
| `b(.)`, the blossoms of the depth-first search | `b3_` |
| Figure 8 (left): the path from b(y) up to b(x) is traced through mates and parents; "find_ap(u_1), …, find_ap(u_k) in this order", u_k pushed first | the blossom step in `findAp` |
| Canonical path `P(x)`: `P(y') = P(x) y y'`, `P(u_i) = P(x) P(y)^rev_{u_i}` | per node one edge: `HotRecord::link` / `peV_` (grow step) and `ColdRecord::b3u` / `b3v_` (blossom step); `addPath` walks them |
| "terminate every currently executing recursive call" | `stack_.clear()` in `findAp` |
| Lemmas 10–14 (the set of paths is maximal) | proofs; test builds assert what they imply: every path has length 2Δ−1, the paths are disjoint, a blossom step only passes odd nodes of S, Δ grows from iteration to iteration |
| End of Section 3.2: path from a vertex to the base of its blossom ("born even: walk straight down; born odd: go through the bridge") | `liftInBlossom` |
| "mate the endpoints of each non-matching edge" | `augment` |
| Remark "we never construct H explicitly" | followed |
| Section 4: union-find for the blossoms | `BlossomSets` in `src/blossom_sets.hpp` (union by rank, path compression, a base per block) |
| Section 5, Table 1: graphs with short and long chains | `tests/gen.cpp`, kind `chains` (iteration counts in section 4 below) |
| Section 6 (relation to Gabow's dual variables) | no code |

## 2. Where the paper leaves a choice open

1. **How the even-even edges of a phase are found** (Figure 4 only says "while ∃ even-even
   edge xy with lcp(x)+lcp(y) = 2Δ−2"). At the moment a vertex becomes even — root in phase
   0, mate in a growth-step, odd node in a bridge-step — `scanForBridges` looks at its edges
   and puts every non-matching edge to a vertex that is already even into the bucket of
   phase (lcp-sum)/2 + 1. So each even-even edge enters the queue exactly once, from the
   endpoint that became even later. Whether it still joins two different blossoms is tested
   when it is taken out (`bridgeSteps`). Growth-steps therefore scan a vertex a second time,
   in phase lcp+2, looking only for unlabeled neighbours.
2. **Order inside a phase.** The paper allows any order. Buckets are last-in first-out
   lists, both for vertices and for edges.
3. **"For each free vertex", "for each edge".** Free vertices are taken in the order of
   their numbers in the input (Part I phase 0 and `find_ap_set`); the edges of a vertex in
   the order of the input file. Inside a contracted blossom `find_ap` scans the vertices in
   the order of a circular list that is spliced when blossoms are united.
4. **How far Part I runs.** Until 2Δ > n (Section 2.3 allows this when only the matching
   is wanted), or earlier when the priority queue is empty. n is the number of vertices
   with at least one edge. Events for phases beyond ⌊n/2⌋ are not stored. No certificate
   is computed.
5. **The assignment `lcp_odd(x) = Δ−1` marked "only needed for the correctness proof"** in
   Figure 4 is left out; nothing ever reads that value.
6. **Same search structure or not.** Decided by the lock-step walk itself, as in Section 4:
   it ends at a common node or at two different roots. No root is stored per vertex.
7. **Union-find.** Union by rank with path compression (the O(m α(n)) variant of Section 4,
   not the linear-time one of [GT85]). The base of a blossom is stored at the representative
   of its block. `dbase` is a second structure of the same kind; `endPhase` replays the
   unions of the phase on it.
8. **"The beginning of the phase"** to which Part II goes back. I take it literally: the
   growth-steps of the breakthrough phase are undone as well (those vertices are unlabeled
   again), and the fourth rule for H (even-unlabeled edges with lcp = Δ−2) brings them back.
   Going through the cases of the four rules shows that H has the same edges if the
   growth-steps are kept instead, so this choice does not matter for the result.
9. **Recursion.** `find_ap` and the two lifting procedures are loops with explicit stacks
   on the heap, so the depth of the search does not touch the machine stack. A blossom
   step pushes the invocations for u_k, …, u_1 in this order, as Section 3.2 proposes.
10. **Membership in S, and "even".** A node has an eventime when it is even and a "in S,
    not even" mark when it is odd. The free node that ends a found path gets the same mark,
    which makes it a member of S (so no later search enters it) and of V(CP) (so
    `find_ap_set` skips it). The test of Figure 7 is applied only if y is even: then a
    blossom step happens iff eventime(b(y)) > eventime(b(x)).
11. **Paths.** `P(x)` is never stored. `addPath` walks backwards from x over the edges
    remembered per node, and `liftInBlossom` does the same inside a maximal blossom; both
    collect only the non-matching edges, which is all `augment` needs. A part of a path that
    has to be walked in the other direction is put on a list of pending pieces, so no path
    is ever reversed.
12. **When to augment.** After Part III has finished, for all paths at once, because the
    search and the lifting read the old `mate`.
13. **Disjointness.** The paths of one iteration are vertex-disjoint (they are disjoint
    paths of H).
14. **Input.** Self-loops and vertices without edges are dropped before the algorithm
    starts; repeated edges are kept as they are. Edge lines with an endpoint outside 1..N
    are ignored.

## 3. Things in the code that are not in the paper

None of these changes which growth-steps, bridge-steps, grow steps or blossom steps are
executed, or their order. The first two skip work that cannot have an effect; the others
are about storage.

* **Roots are not scanned for root–root edges once such edges cannot exist.** An edge
  between two free vertices is an augmenting path of length one. After Part I has once
  finished phase 1 without a breakthrough there is none, and there never will be again
  (`freeFreeEdges_`).
* **A vertex that has no unlabeled neighbour when it becomes even is not put into the
  bucket for growth-steps** (`becomeEven`): labels are never removed during Part I, so its
  scan would find nothing.
* **Records.** The data of a vertex lies in two 32-byte records (`HotRecord`: what every
  labeling and scan needs; `ColdRecord`: what only members of non-trivial blossoms need)
  plus its label in `lab_`. `base` of Part I and `b(.)` of Part III use the same fields at
  different times. After an iteration only the labels of the labeled vertices and the
  blossom fields of the members of blossoms (`dirty_`) are reset; marks and eventimes are
  never erased, old values are recognised as old. So an iteration costs time proportional
  to what it explored. The records are reached through plain pointers, so that a profile
  attributes the accesses to lines of `matching.cpp`.
* **Memory layout** (`src/main.cpp`). The program is limited by memory access, so it helps
  when neighbours lie close together in memory. If the graph has more than 32768 vertices
  and the numbering of the input is not already like that, then after three iterations the
  solver traverses the graph (breadth first while the frontier is small, otherwise
  continuing from the vertex reached last), and if at least 3/4 of the edges then join
  vertices at most 32768 positions apart, it moves the vertex data into that order and
  continues (`Matcher::snapshot`, `restore`). The vertices are still processed in the
  order of their input numbers and the adjacency lists keep their order, so the run is
  step for step the same and the output file is identical; `--layout=input` switches this
  off. The tests compare the outputs with and without it.
* **Huge pages** (`src/huge_pages.hpp`). The large arrays (vertex records, labels,
  adjacency lists, the queue of even-even edges) are aligned to 2 MB and the kernel is
  asked (`madvise`) to back them with 2 MB pages. It is only a hint about memory: where
  transparent huge pages are off nothing changes, and the answer never does. On this
  machine it took between a sixth and a third off the time for large random graphs and
  next to nothing off graphs whose layout is local anyway (numbers in section 4).

## 4. Tests and what they showed

Everything is in `tests/`; `tests/run_all.sh` builds and runs all of it (needs `g++`,
`readelf` and `addr2line` of the toolchain, `bash`, `bc`; work files go to `/tmp/mcm`; it
starts up to 18 processes and took 24 minutes here). The results below are from the last
complete run, made with the sources as they are now. All times are from a shared 24-core
machine that was under load from other jobs, so they are upper estimates rather than clean
measurements.

**Stress test against brute force** (`stress.cpp`, `run_stress.sh`): the matcher is
compiled with `-DMCM_CHECK` (assertions on) and run in-process on random graphs of many
kinds (G(n,p) dense and sparse, bipartite, trees plus edges, paths, cycles, complete and
complete bipartite graphs, stars, wheels, grids, cactuses of odd cycles, unions of perfect
matchings, dense pieces joined by bridges, paths with chords, a clique with chains), mostly
with scrambled numbering, sometimes with repeated edges. For each graph:

* the result is a matching of the graph with the size of a brute-force maximum matching
  (dynamic programming over vertex subsets, n ≤ 22; for larger n an independent Edmonds
  search confirms that no augmenting path is left);
* for n ≤ 14, at every breakthrough, all alternating paths are enumerated and compared with
  Part I: 2Δ−1 is the length of a shortest augmenting path, every `lcp` and `lcp_odd`
  equals the true shortest length, and after Part II the search structures contain exactly
  the vertices Lemma 7 says;
* every path found has length 2Δ−1, the paths of an iteration are vertex-disjoint, the
  matching grows by the number of paths, Δ grows from iteration to iteration;
* in a third of the cases a second run that moves to a random renumbering after 0–3
  iterations must give the same matching.

Half of the configurations also start three of four runs from a non-empty matching (random,
maximal, or maximum with a few edges removed). That entry point exists only in test builds;
it is there because long augmenting paths and nested blossoms are rare on small graphs when
starting from the empty matching.

`run_stress.sh` runs 18 configurations (largest n from 7 to 3000): 17,087,000 graphs,
13.6 million iterations, no failure.

* 16.7 million results were compared with brute force, the rest with the Edmonds search.
  That search (the oracle, `edmonds_check.hpp`) agreed with brute force on 29.4 million
  maximum and 4.0 million non-maximum matchings.
* Part I was compared with the enumeration of alternating paths at 77 million
  vertex states (no enumeration had to be given up).
* 5.1 million runs with relocation gave the same matching as the plain run.
* All branches were exercised: 4.8 million blossoms in Part I (0.73 million of them around
  older blossoms); Part II turned 0.71 million vertices odd again and 14.5 million
  unlabeled again; Part III made 10.2 million grow steps and 0.55 million blossom steps and
  scanned 0.32 million non-trivial maximal blossoms; lifting went 0.14 million times
  through a bridge and 0.25 million times through a blossom of Part III. The longest
  shortest augmenting path had 1555 edges; no graph needed more than 27 iterations.

**The example of the paper** (`figure3.cpp`): on the graph and matching of Figure 3 the
run is as the figure shows — breakthrough in phase 7 over the bridge fn, every lcp- and
lcp_odd-value as printed, the blossoms {a,…,k} with base a and {p,q,r} with base p, and
one augmenting path of length 13 (l‑m‑n‑f‑g‑j‑k‑i‑h‑e‑d‑c‑b‑a).

**The executable on small inputs** (`run_small.sh`, with `gen.cpp` and `checker.cpp`):
11 hand-written inputs for the corners of the format (no nodes, no edges, only self-loops,
repeated edges, comment and blank lines, CRLF, tabs, no final newline, isolated nodes,
N = 2147483647 with four edges) and 3000 generated graphs with up to 33 nodes of all 17
kinds of `gen.cpp`, two thirds of them with shuffled numbers. Every answer was accepted by
`checker` (which for at most 24 non-isolated nodes also compares with brute force), every
answer with one pair removed was rejected, and four more runs of the solver — the default
one and three with the vertex data forced to move before the first, after the first and
after the third iteration — wrote the same file. `checker` also rejects the nine wrong or
malformed answers the script feeds it. All passed.

**Large graphs** (`run_large.sh`): 34 graphs, most with about a million edges, each
answer checked by `checker` (every pair is an edge, no node twice, and an Edmonds search
from all unmatched nodes finds no augmenting path — the test the statement describes,
written independently of the solver; it is itself tested against brute force on maximum
and non-maximum matchings). Time is for the whole process, reading and writing included.

| graph | what | nodes | edges | iterations | longest sap | matching | time, s |
|---|---|---:|---:|---:|---:|---:|---:|
| `gnm_sparse` * | random, average degree 2 | 1,000,000 | 1,000,000 | 24 | 47 | 392,089 | 3.76 |
| `gnm_deg3` | random, average degree 3 | 400,000 | 600,000 | 60 | 165 | 185,504 | 1.75 |
| `gnm_deg4` | random, average degree 4 | 500,000 | 1,000,000 | 26 | 57 | 244,469 | 1.19 |
| `gnm_deg10` | random, average degree 10 | 200,000 | 1,000,000 | 7 | 13 | 99,998 | 0.45 |
| `gnm_deg40` | random, average degree 40 | 50,000 | 1,000,000 | 4 | 7 | 25,000 | 0.17 |
| `gnp_dense` | G(n, 1/2) | 2,000 | 1,000,350 | 2 | 3 | 1,000 | 0.10 |
| `gnm_3m` | random, 3 million edges | 1,000,000 | 3,000,000 | 15 | 31 | 498,681 | 2.75 |
| `gnm_5m` | random, 5 million edges | 2,000,000 | 5,000,000 | 21 | 43 | 992,613 | 6.08 |
| `gnm_10m` | random, 10 million edges | 3,000,000 | 10,000,000 | 15 | 29 | 1,498,015 | 10.82 |
| `multi_loops` | random with self-loops, repeated edges, isolated nodes | 400,000 | 999,998 | 23 | 45 | 176,674 | 1.04 |
| `bip_sparse` | random bipartite, sparse | 600,000 | 1,000,000 | 33 | 67 | 285,551 | 1.93 |
| `bip_dense` | random bipartite, dense | 20,000 | 1,000,000 | 3 | 5 | 10,000 | 0.11 |
| `grid` | 700 x 700 grid | 490,000 | 978,600 | 1 | 1 | 245,000 | 0.18 |
| `grid_shuffled` * | the same grid, numbers shuffled | 490,000 | 978,600 | 68 | 753 | 245,000 | 2.10 |
| `hypercube` | hypercube of dimension 17 | 131,072 | 1,114,112 | 1 | 1 | 65,536 | 0.12 |
| `tri` * | 580 x 580 triangular lattice, shuffled | 336,400 | 1,006,881 | 46 | 375 | 168,200 | 1.76 |
| `strip` * | strip of triangles (i,i+1), (i,i+2), shuffled | 500,000 | 999,997 | 269 | 64,187 | 250,000 | 15.03 |
| `strip_inorder` | the same strip, natural numbering | 500,000 | 999,997 | 1 | 1 | 250,000 | 0.20 |
| `flowers3` * | 330,000 triangles glued along a random tree, shuffled | 660,001 | 990,000 | 35 | 87 | 330,000 | 2.18 |
| `flowers9` * | 110,000 9-cycles glued along a random tree, shuffled | 880,001 | 990,000 | 74 | 199 | 440,000 | 3.60 |
| `cliques5` * | ring of 90,000 K5, shuffled | 450,000 | 990,000 | 229 | 46,217 | 225,000 | 9.46 |
| `cliques31` | ring of 2,100 K31, shuffled | 65,100 | 978,600 | 26 | 2,165 | 32,550 | 0.77 |
| `complete` | K1415 | 1,415 | 1,000,405 | 1 | 1 | 707 | 0.10 |
| `complete_odd` | K1001 | 1,001 | 500,500 | 1 | 1 | 500 | 0.07 |
| `ba` | preferential attachment, shuffled | 250,000 | 999,978 | 10 | 19 | 125,000 | 0.45 |
| `stars` | 1000 stars with 999 leaves, centres on a path, shuffled | 1,000,000 | 999,999 | 1 | 1 | 1,000 | 0.35 |
| `regular3` | union of 3 random perfect matchings | 666,666 | 999,999 | 1 | 1 | 333,333 | 0.47 |
| `regular3_shuf` | the same, shuffled | 666,666 | 999,999 | 16 | 31 | 333,333 | 1.00 |
| `chains_short` | Section 5 family, short chains only | 299,995 | 897,865 | 2 | 9 | 128,648 | 0.16 |
| `chains_long` | Section 5 family, short and long chains | 299,994 | 897,864 | 2 | 9 | 139,098 | 0.17 |
| `chains_long_shuf` * | the same, shuffled | 299,994 | 897,864 | 94 | 315 | 139,098 | 3.75 |
| `badpath` | path numbered so that iteration 1 leaves only the two ends free | 1,000,002 | 1,000,001 | 2 | 1,000,001 | 500,001 | 0.43 |
| `nested` | the same with chords that close nested blossoms | 1,000,002 | 1,500,001 | 2 | 1,000,001 | 500,001 | 0.46 |
| `path_shuffled` * | path, numbers shuffled | 1,000,000 | 999,999 | 467 | 489,201 | 500,000 | 19.47 |

All 34 answers were accepted. "sap" is shortest augmenting path; the graphs marked * are
those where the solver moved its vertex data (section 3). For every graph the runs with
`--layout=input` and with the data moved before the first iteration wrote the same file
as the default run.

How much the times depend on the machine: the same suite ran three times in the two hours
before this run, with earlier builds of the same algorithm, and the cases that need many
iterations took between half as long and a little longer than here (`path_shuffled` 9.2
to 21.6 s, `strip` 6.6 to 16.6 s, `cliques5` 3.6 to 9.5 s), depending on what else was
running.

**Other checks.**

* `run_checked_large.sh`: the solver compiled with its assertions on solved all 34 large
  graphs without an assertion failing (every path has length 2Δ−1, paths disjoint, Δ
  growing, no event for an earlier phase).
* Deep search structures: `gen badpath 2500000` and `gen nested 2500000` (5,000,002
  nodes; after the first iteration one augmenting path with 5,000,001 edges is left) took
  2.1 s and 2.4 s and needed about 700 MB; both gave the same answer with the stack
  limited to 256 KB (`ulimit -s 256`). Nothing in the solver recurses.
* The family of Section 5 (`gen chains`, shuffled numbers): 17, 28, 38, 56, 77, 101
  iterations for n = 10, 20, 40, 80, 160, 320 thousand, i.e. growing like √n as the paper
  reports for it (24, 33, 47 for n = 10, 20, 40 thousand; the authors' generator is not
  the same as mine). With short chains only: 2 iterations at 40, 80 and 160 thousand.
* Memory layout (section 3), measured one after the other: `strip` took 27.3 s with
  `--layout=input` and 15.1 s by default, `cliques5` 17.3 s and 9.8 s.
* Huge pages (section 3), the same build with and without the allocator, two runs each,
  whole process: `gnm_10m` 15.6 and 14.6 s without, 10.7 and 10.7 s with; `gnm_5m` 8.0
  and 8.1 s without, 6.2 and 6.0 s with; `gnm_sparse` 4.8 and 5.0 s without, 4.1 and
  3.9 s with; `bip_sparse` 2.3 and 2.2 s without, 1.8 and 1.8 s with; `cliques5` 9.5 and
  9.9 s without, 9.2 and 9.5 s with. The outputs were the same files.
* `run_profile.sh`: the solver under the profiler of the evaluation; see section 5.

## 5. The executable and the profiler

`build.sh` runs `g++ -std=c++17 -O2 -g -o solver main.cpp matching.cpp` and nothing else.

* **Dynamically linked**, because the evaluation also runs the solver under gperftools'
  CPU profiler, which is loaded with `LD_PRELOAD` (`libprofiler.so` of the toolchain). A
  statically linked program has no dynamic loader and ignores `LD_PRELOAD`; that is why
  the first version of `build.sh`, which linked statically, gave no profile.
* **`-g`**, so that `addr2line` can map the samples to source lines. It does not change
  the generated code.
* **Position-independent**, because that is what the compiler of the toolchain produces
  by default. The addresses in a profile are then run-time addresses, and `addr2line`
  needs them relative to the address at which the executable was loaded (it is in the
  list of mapped objects at the end of the profile). I left the default so that the
  solver looks like any other program built with this toolchain.
* **Libraries at run time**: `libstdc++.so.6` and `libgcc_s.so.1` of the toolchain,
  `libm` and `libc` of the system. The `g++` of the toolchain writes the directory of its
  libraries into every executable (RPATH; here
  `/home/jyonggang/.local/share/mhc-toolchain/envs/cpp/lib`), so the solver finds them,
  also with an empty environment, as long as the toolchain is mounted where it was when
  the solver was built. Under `LD_PRELOAD` the libraries the profiler needs (`libstdc++`,
  `libgcc_s`, `libunwind`) were found through the same entry. Without the toolchain the
  loader would fall back to the libraries of the system; the solver needs no symbol newer
  than GLIBCXX_3.4.21 and, from being linked on this machine, GLIBC_2.34.
* **For the profile**: the vertex records and labels are reached through plain pointers
  instead of `std::vector::operator[]`, so that samples land on lines of `matching.cpp`
  and `blossom_sets.hpp` and not on the access function of the standard library. Reading
  and writing of files continue after a system call was interrupted by a signal (a
  precaution; the profiler's timer signal restarts system calls anyway).

`tests/run_profile.sh` does what the evaluator is described to do and checks the result.
In the last complete run, on `strip`:

* the executable has a program interpreter (is dynamically linked), `.debug_info` and
  `.debug_line`, and is not stripped;
* with `LD_PRELOAD=/toolchain/libprofiler.so` and `CPUPROFILE` set, the solver wrote a
  profile and the same answer as without the profiler (accepted by `checker`); it took
  14.3 s with and 13.9 s without the profiler;
* the profile had 1244 samples, 1238 of them inside the solver; `addr2line` gave a source
  line for all 1238: 757 in `matching.cpp`, 411 in `blossom_sets.hpp`, 22 in `main.cpp`
  and 48 in code of the standard library that was inlined into the solver (mostly
  `stl_vector.h`). The lines with the most samples were the loop of `find`
  (`blossom_sets.hpp:69`, 217 samples) and the beginning of `scanForBridges`, where the
  label and the record of a vertex are first read (`matching.cpp:195`, 133 samples).

The same works from a fresh copy of `src/`, built with `/toolchain/bin` first on the
`PATH` and run under the profiler with an otherwise empty environment (tried on `gnm_3m`:
229 samples, 215 of them inside the solver, answer accepted).

What dynamic linking costs: comparing a static and a dynamic build of the same sources
one after the other, the random graphs took the same time; `cliques5` (many blossoms) was
about 6% slower with the dynamic build (median of ten alternating runs: 8.3 s static,
8.9 s dynamic). A dynamic build that is not position-independent and one with the C++
library linked statically were equally slow, so it is neither of those; I did not find
the cause.

## 6. Limits

* Speed depends on the number of iterations. Most million-edge graphs take from a tenth
  of a second to two seconds, but graphs that need hundreds of iterations took 3.5 to 22
  seconds here, depending on the load of the machine (section 4): every iteration starts
  the search from all free vertices again — that is the algorithm — and the program is
  bound by memory access.
* Memory is about 100 bytes per vertex plus 20 bytes per edge (8 for the adjacency lists
  and 12 for the queue of even-even edges, which holds every edge in the first
  iteration), plus the input file while it is parsed. The 10-million-edge graph needed
  575 MB.
* The executable needs the shared C++ library at run time (section 5).
* Vertex numbers, counts and offsets are 32-bit; 2·M must be below 2³².
* Not tested: inputs with more than 10 million edges or more than 5 million nodes with
  edges.
