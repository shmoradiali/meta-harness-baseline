# Round 1: a new program — exact degree-1 reduction, min-degree greedy, one persistent forest

All times below that are not from the records are my own measurements on this machine
(Xeon Gold 6240R, shared, load average about 12), on instances I generated in the shape of the
evaluated families (`tools/gen.cpp`, `tools/mkdata.sh`; the generated `chains-*` graphs have
exactly the node and edge counts the records give for the real ones, the others the same counts
or within a few edges). "launcher" times are CPU times measured through the evaluator's own
`runner/launch_timed.py` pinned to one core (`tools/bench.py`); "full clock" times bring the
core up to speed first (`tools/hot.py`). The real instances are not readable, so every number
here is a prediction, not a result.

## 1. Starting point

None of the pool programs: `src/` is a new program (two files, `core.h` and `solver.cpp`, no
library). It is an **experiment** with a clear expectation of being several times faster than
the pool, and it replaces the pool's algorithm rather than tuning it.

What the pool records say (round 01 of the four pool programs):

- On the large instances the pool's best program spends its time repeating whole-graph searches,
  one per iteration of the O(sqrt(n) m) scheme: `matching-pool-fable-heur/rounds/01/evaluation/
  problem_grid-d3-1e6-1-c1/profile-001/profile.txt` has `scanForBridges` 29.8 %, the union-find
  `find` 22.3 %, `growthSteps` 21.5 %, `findAp` 18.6 % of 6.1 s; the same four functions lead on
  `rand-d3-1e6-1` (3.05 s), `snap-roadNet-PA` (6.87 s) and `tri-one-1e6-2` (6.41 s). Its own
  statistics on my generated grid show 135 iterations, each exploring from every free vertex
  again.
- On the small instances it spends its time before and after the algorithm:
  `.../problem_hardcard-1e4-1-c1/solver-001/result.json` has 3.8 ms user and 19.2 ms system
  time, and the profile's top entry (85.7 %) is a libc symbol on which the samples of page
  clearing land. 20 of the 58 instances are of this size, so in a geometric mean this fixed cost
  weighs as much as the 20 largest instances.
- On easy large instances reading dominates: `.../problem_hardcard-1e6-1-c1/result.json` has
  `main` 32 %, `parseNumber` 18 %, `parse` 8 %.

Hypothesis: (a) most of these graphs are solved, or nearly solved, by exact reductions plus a
degree-aware greedy, so the exact search should be organised to cost little when little is left
to do, and never to repeat work for vertices that stay free; (b) the fixed cost per run (program
start, page faults, parsing, writing) deserves the same care as the algorithm.

## 2. Changes

Everything is new, so each item is described as a design decision.

**2.1 One exact search with persistent trees (`core.h`: `forest_run`, `forest_scan`,
`forest_augment`, `forest_revive`).**
All free vertices of the kernel (2.2) are roots of alternating trees that grow together from one
FIFO queue, with Edmonds' blossom shrinking (union-find with the base as representative, bridges
stored per vertex so that paths through blossoms can be expanded without recursion). An edge
between even vertices of two different trees is augmented at once; the two trees die and their
vertices stay blocked (labelled like odd vertices) until the queue is empty; then they are
"revived": un-labelled, and each one that has an even neighbour in a living tree is grafted onto
it. The search ends when the queue is empty and nothing is blocked, or when at most one free
vertex is left.
*Source:* my own design; the ingredients are classical (Edmonds 1965; the multi-tree "forest"
growth is what Part I of Mehlhorn & Nobahari, "Gabow's O(sqrt(n) m) Maximum Cardinality Matching
Algorithm, Revisited", 2026, does within one iteration; keeping the trees of vertices that stay
free instead of rebuilding them every iteration is the difference).
*Evidence:* the profiles above (iterations that re-explore everything); my first version on the
generated instances: grid 1e6 forest stage 0.10 s against 3.0 s for the whole of fable-heur.
*Expected effect:* 10-50x on instances that need many iterations in the pool (grid, rand-d3,
roadNet, tri-*-2, chains-long).
*What the experiments taught:* (i) reviving at once after every augmentation ("eager", my first
version) is pathological when many trees share a dense region: on the natural-order `chains`
graphs the clique was re-grafted and re-scanned about 12,000 times (1.4 s). Deferring the
revival to the moment the queue is empty bounds the work of a round by O(m) and solved those
graphs in one round. (ii) With deferred revival a vertex enters the queue at most once per
round, so the queue needs no flags and no wrap-around. (iii) The price: in later rounds few
augmentations kill large trees (generated grid 1e6: round 1 makes 2756 augmentations and kills
243 k vertices, rounds 2-7 make 667 augmentations and kill 800 k). This is now the largest
single cost on the grid (about 50 of 95 ms) and the first thing to attack next (see 2.9).

**2.2 Exact degree-1 reduction, and searching only the kernel (`core.h`: `ks_init`, phase 1).**
A vertex with one remaining neighbour is matched with it; this is repeated until no such vertex
is left. The rule is exact, and vertices whose degree drops to zero are unmatched in some
maximum matching, so maximum(G) = matches of phase 1 + maximum(kernel). The vertices outside the
kernel get the label "odd" for good, so the search never enters them, never roots a tree at
them, and counts only free kernel vertices in its "at most one free vertex left" test.
*Source:* the rule is Karp & Sipser's (1981) and Reduction Rule 2.1 of Koana, Korenwein,
Nichterlein, Niedermeier & Zschoche, "Data Reduction for Maximum Matching on Real-World Graphs:
Theory and Experiments", 2018 (`papers-matching/koana-et-al-2018.txt`, where it removes most of
many SNAP graphs); restricting the search and its termination test to the kernel is my analysis.
*Evidence:* before this change the search had to build a full Hungarian forest just to prove
optimality whenever two unmatchable vertices existed anywhere (two leaves on one vertex are
enough): generated rand-d3 1e6: 415 k scans, 41-47 ms; rand-d8 1e6: 249 k scans, 36-44 ms. After
it: 17 roots / 3 ms and 5 roots / 0.5 ms; whole runs 150 -> 92 ms and 100 -> 57 ms.
*Expected effect:* removes the search stage on random graphs and wherever the kernel has a
(near-)perfect matching; large on SNAP graphs with many degree-1 vertices (NotreDame has 193 k
free vertices in a maximum matching, most of them leaves of hubs).

**2.3 Min-degree greedy on the kernel (`ks_init`, phase 2).**
Take a vertex of the smallest current degree (stacks for degrees 1-3 filled as degrees drop, a
cursor per degree for vertices that have it from the start, then any vertex in name order) and
match it with its neighbour of the smallest current degree. Two additions for degree-2 vertices:
those that have a degree-2 neighbour go first ("ends of chains first"), and on a path of
degree-2 vertices the neighbour is chosen by the parity of the path on one side.
*Source:* Karp-Sipser with a degree priority; the evaluated worst-case families are described in
Ansaripour, Danaei & Mehlhorn, "Gabow's Cardinality Matching Algorithm in General Graphs:
Implementation and Experiments", 2024 (chains, built so that the edge-order greedy leaves two
free vertices per chain) and Huang & Stein, "Extending Search Phases in the Micali-Vazirani
Algorithm", 2017 (triangle chains; they report that a better greedy start matters as much as
the algorithm).
*Evidence (generated instances, augmentations left for the search):* with degree priority up to
3: chains-long/short, hardcard, tri-three, tri-one: 0; rand-d3 1e6: 3; rand-d8 1e6: 1; grid
1e6: 3423. Priority only for degree 1 (plain Karp-Sipser): tri-one-2 26,834, tri-three-2 6,612.
Priority up to 2: tri-three-2 5,274. Priority up to 8 instead of 3: same quality, more stale
stack entries. "Ends first": shuffled triangle chains needed a whole-chain augmenting path
(+18 ms on a 9 ms stage) for 1 of 6 seeds without it, and for 0 of 80 seeds with it.
*Expected effect:* the search stage becomes negligible on every synthetic family except grid.
*Not solved:* the grid kernel (mistakes at degree-2 vertices between two vertices of higher
degree; the parity rule did not help there: 3666 -> 3423).

**2.4 Program start (`solver.cpp`: `_start`/`start_c`, raw system calls; `build.sh`).**
The timed executable is static, uses no C or C++ library and has its own entry point.
*Source:* own measurement. *Evidence:* an empty program under the evaluator's launcher costs
1.50 ms CPU without libc, 1.9 ms as a static glibc program, 2.4 ms dynamically linked, 4.7 ms
dynamically linked against libstdc++ (what all four pool programs are); my program printing its
usage message: 1.51 ms. *Expected effect:* about 3 ms less than the pool on every run, which is
most of the time of the 20 smallest instances.
Because a static executable cannot be profiled through `LD_PRELOAD`, `build.sh` also builds the
same source as an ordinary dynamically linked program, `solver-dynamic`, and `solver` hands over
to it (`execve`) when `LD_PRELOAD` is set (`hand_over_if_preload`). The timed runs never take
that path; it exists so that the records keep their profiles. I ran the evaluator's own
`program.gperftools_profile` on a profile produced this way: functions and source lines resolve.

**2.5 Reading and parsing (`solver.cpp`: `load_input`, `parse_avx2`, `parse_sse2`,
`slow_line`).** The file is mapped (with one zero page behind it), not copied. Lines of the exact
form `e U V\n` are parsed without a per-character loop: a 64-byte window is classified with AVX2
compares, validated as a whole with bit operations, and each line's two numbers are converted
with one byte shuffle and three multiply-adds. Anything else goes through a scalar routine that
follows the checker's rules (only a line whose first character is `e` is an edge; the last `p`
line gives N). A software prefetch 2 KB ahead keeps the input stream ahead of the parser. The
processor is asked (CPUID) whether it has AVX2/BMI2; otherwise an SSE2 version runs.
*Source:* own work (the digit arithmetic is the well-known SIMD multiply-add scheme).
*Evidence:* per million lines at full clock: scalar loop 15-30 ms (first version), SSE2 one line
at a time 8.9 ms, AVX2 windows 7.0-8.3 ms, with the prefetch 5.4 ms. Non-temporal stores for the
edge array made the next pass twice as slow (dropped). *Expected effect:* 5-10 ms less than the
pool's parser on 1e6 instances, in proportion on the others.

**2.6 Adjacency arrays (`solver.cpp`: `run`).** Degrees are counted and lists filled with the
classical two passes, with two refinements: the fill pass fetches the per-vertex cursor 24 edges
ahead and the target cache line 12 edges ahead (shuffled 1e6: 19 -> 11 ms); and the edge array,
the per-vertex array and the adjacency array start at different offsets within a page.
*What the experiment taught:* without the offsets, natural-order inputs in which all three
arrays advance 8 bytes per edge ran these passes twice as slow (tri-one-1 1e6: count 6.6 ms,
fill 6.5 ms; with offsets 2.5 and 3.5): every load looked to the processor as if it depended on
the preceding store ("4K aliasing"). A prefetch in the counting pass did not help (dropped).

**2.7 Memory layout (`core.h`: `KRec`, `VRec`, `BRec`; `solver.cpp`: `Arena`, `map_anon`).**
Per vertex one 8-byte record holds the end of its list and its current degree (the degree field
becomes the mate when the vertex is matched), so the greedy touches one cache line per
neighbour; when a vertex is pushed on a stack its list is prefetched. Search data is split into
a label byte array (the only thing a scan reads for most neighbours), a 16-byte record for tree
data and a separate record for blossom data. All arrays come from two or three anonymous
mappings; the big ones ask for 2 MB pages (measured fault cost 0.11 ms/MB against 0.32 ms/MB
with 4 KB pages), and arrays the search may never touch lie at the end.
*Evidence:* record layout plus prefetching: generated shuffled 1e6 instances 25-30 % faster
overall (tri-one-2 103 -> 71 ms, rand-d8 60 -> 45 ms, chains-long-2 58 -> 44 ms).

**2.8 Output (`write_output`, `put_u32`).** The matched pairs are collected without a
data-dependent branch, numbers are formatted eight digits at a time (P. Khuong's scheme), and
the text is written through a 256 KB buffer. Writing 5 MB to this file system costs about
2.4-3.5 ms of system time whatever the program does.

**2.9 What I did not do, and why it is next.** (i) The exact degree-2 rule of Koana et al.
(contract a degree-2 vertex with its two neighbours): it would shrink the grid, road and many
SNAP kernels and remove the greedy's mistakes there; it needs contraction with lifting and is a
round of its own. (ii) Building the adjacency arrays by partitioning (the two random-access
passes still take 17 ms on shuffled 1e6 inputs). (iii) The greedy is bound by serial cache
misses on shuffled sparse graphs (35 ms of 65 on tri-one-2 1e6) and by branch mispredictions on
small ones.

**Summary of the expected effect** (launcher, median of 5, generated instances; ms):

| instance | this program | fable-heur (best pool program on most) |
|---|---:|---:|
| 1e4 instances | 2.0-4.2 | 11-29 |
| 1e5 instances | 4-23 | 25-130 |
| chains-long-1e6-1 / -2 | 40 / 42 | 1662 / 1696 |
| grid-d3-1e6-1 / -2 | 93 / 111 | 3003 / 3217 |
| rand-d3-1e6 | 83 | 1202-1265 |
| rand-d8-1e6 | 53-55 | 260 |
| tri-one-1e6-1 / -2 | 46 / 74 | 227 / 3848 |
| tri-three-1e6-1 / -2 | 45 / 67 | 123 / 2436 |
| hardcard-1e6 | 28-32 | 59-72 |
| geometric mean of the 48 | 12.2 | 86.7 |

Two cautions about these numbers. Short runs start on a core that has been idle and runs at
about 1 GHz for the first 10-20 ms (a calibrated loop takes 3.0 ns per step in its first 9 ms
and 0.77 ns later), so everything in a short run costs three times its full-clock price; at full
clock the same 48 instances have a geometric mean of 5.9 ms. And the SNAP graphs were not
available to me; I tested graphs of similar kinds (preferential attachment, hub-and-leaf,
subdivided grids) but the real ones may behave differently, in particular those whose kernel is
large and irregular.

## 3. Earlier changes

None: this is round 1.

## 4. Overfitting check

- The program contains no instance names, sizes or answers, and no thresholds fitted to an
  instance. Its decisions depend only on what it reads: the processor's features (which parser),
  the total size of the arrays (whether to ask for 2 MB pages), and the ratio of the declared
  number of nodes to the number of edge lines (whether to renumber the vertices).
- The constants are generic: degree stacks for degrees 1 to 3 (`KS_DCAP`; 2 loses the triangle
  chains, 4 and 8 change nothing but cost time), a 64-step limit for the parity walk, prefetch
  distances, a 256 KB output buffer.
- The greedy's two degree-2 rules were motivated by chains of triangles and by paths, which are
  evaluated families; they are general statements about chains ("start at an end", "cut a path
  into even pieces") and I checked them on other graphs (80 further shuffled triangle chains, 21
  graphs of other kinds: bipartite, cliques in a ring, cycles, preferential attachment,
  road-like, hub-and-leaf, grids of other densities). Where they do not apply the exact search
  still gives a maximum matching; only the time changes.
- Removed during the round: a first version that revived dead trees at once (pathological on
  dense shared regions); non-temporal stores in the parser; a prefetch in the counting pass;
  degree stacks up to 8; a descending-order treatment of initial low-degree vertices that
  happened to give perfect matchings on my triangle chains by luck of the order (the later
  cursor version exposed that 1 of 6 seeds needed a whole-chain augmentation, which led to the
  "ends first" rule).
- I generated the test graphs from the papers' descriptions and from the node/edge counts in the
  records; no evaluated instance was read.

## 5. Tests

Build: `sh build.sh` in a clean copy of `src/` with only the toolchain's `bin/` and the system
paths on `PATH` and an otherwise empty environment: both executables are built in about 5 s; the
static one has no dynamic dependencies, the dynamic one needs only libc.

- **Core against a reference** (`tools/stress.cpp`, in-process, the same `core.h`): random
  graphs of ten kinds (sparse and dense random, multigraphs, triangle chains, paths with chords,
  odd-cycle cactuses, clique-and-chains, grids with missing edges, clique with pendants), with
  shuffled names, started from the empty matching, edge-order greedy, random maximal matchings,
  a maximum matching with a few edges removed, or `ks_init`; result compared with an independent
  O(n^3) Edmonds implementation; `ks_init`'s result also checked to be a maximal matching; the
  wrap-around of the lca stamps forced in one of eight cases. Final sources: 1,845,000 graphs
  with up to 1500 vertices, no failure (plus 67,000 under AddressSanitizer and UBSan; earlier
  versions of the core passed 2.2 and 1.9 million).
- **Parsers** (`tools/fuzz_parse.py`): 11,500 random files with format quirks (CRLF, tabs,
  repeated blanks, comments, blank lines, `e` lines with one or three fields, leading blanks,
  no blank after `e`, upper-case `E`, signs, commas, numbers of up to 12 digits and with leading
  zeros, several `p` lines, lines of more than 64 bytes, no final newline): the scalar, SSE2 and
  AVX2 parsers gave identical edge lists, equal to those of a reference reader written to the
  checker's rules (which I established by feeding the checker corner cases).
- **End to end with the evaluator's checker:** 3,120 small generated graphs of 26 kinds
  (`tools/e2e.sh`), all accepted; 21 hand-written corner cases (no edges, self-loops, parallel
  edges, CRLF, tabs and repeated blanks, comment and blank lines, ignored look-alike lines, no
  blank after `e`, no final newline, leading zeros, extra fields, 8-9 digit names), all
  accepted; four more that the checker does not judge (an empty file, no `p` line,
  N = 2147483647 with four edges, which the checker cannot allocate, and input from a pipe),
  checked by hand or against the same graph as a file; the 48 generated
  instances in the shape of the evaluated ones (10^4 to 10^6 edges) and 21 larger or different
  graphs (up to 4 million edges), all accepted.
- **Profiler path:** with `LD_PRELOAD` set to the toolchain's `libprofiler.so` the run hands
  over to `solver-dynamic`, writes the same output file, and the evaluator's
  `program.gperftools_profile` reads the profile with function names and source lines.
- **Times:** the table in section 2; all 48 at full clock: geometric mean 5.9 ms against 55 ms
  for fable-heur. Slowest other graphs: grid with 4M edges 0.67 s, random degree 3 with 4M
  edges 0.57 s, shuffled triangle chain 3M edges 0.44 s, ring of 5-cliques 1M edges 0.19 s (its
  search stage is the weakest spot I found: 7,956 augmentations and 363 k blossoms).

## 6. Correctness

The answer is a maximum matching of the input graph for every input, because:

1. *The graph that is solved is the input graph without edges that cannot be in a matching.*
   `solver.cpp`, `slow_line` / `parse_avx2` / `parse_sse2` read the edge lines by the checker's
   rules (the three agree by the fuzz test); `run` drops self-loops and edges with an endpoint
   outside 1..N and keeps parallel edges. When the names are much sparser than the edges the
   vertices are renumbered and `write_output` maps them back.
2. *Phase 1 of `ks_init` (`core.h`) is exact.* If v has exactly one remaining neighbour w, some
   maximum matching of the remaining graph contains vw (exchange argument), so maximum(H) =
   1 + maximum(H - v - w); a vertex without remaining neighbours is in no edge of the remaining
   graph. By induction maximum(G) = (matches of phase 1) + maximum(K), where K is induced by the
   vertices still alive when the rule no longer applies. Degrees are exact counts of list
   entries to alive vertices (`ks_dec` is called once per entry of each vertex that is removed).
3. *Phase 2 only produces a matching of K* (it matches alive vertices with alive neighbours);
   its quality affects the time, not the answer.
4. *`forest_run` returns a maximum matching of K.* It keeps a matching at all times
   (`forest_augment` flips an alternating path between two free roots, built by `forest_path`
   from the tree edges and, inside blossoms, the stored bridges). It stops (a) with at most one
   free vertex of K that has edges, when no augmenting path can exist, or (b) with an empty
   queue and no blocked vertices. In case (b) every even vertex has been scanned after its last
   label change, so no edge joins an even vertex to an unlabelled vertex of K (it would have
   been grown or, after a tree's death, grafted in `forest_revive`), none joins even vertices of
   different trees (it would have been augmented), and none joins even vertices of different
   blossoms of one tree (it would have been shrunk in `forest_scan`). Then with A = the odd
   vertices, K - A has at least (number of blossoms) odd components, each blossom being an odd
   set whose outside neighbours are all in A, and (number of blossoms) - |A| = number of roots =
   number of free vertices of K, so by the Tutte-Berge formula the matching is maximum in K.
   Vertices outside K are labelled odd from the start and are never revived, so the search
   works in K exactly.
5. *The union of the two parts is written* (`write_output`: each pair once, as v < mate(v)).

The stress test checks 2-4 together against an independent implementation, and the end-to-end
tests check 1-5 with the evaluator's checker.
