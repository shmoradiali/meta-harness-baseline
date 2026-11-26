# Round 7

## 1. Starting point

The program of round 6 (`rounds/06/harness`, 12.853 ms, the best so far): parse, build lists
(directly, or through buckets when the input has no order), degree-1 rule and min-degree
greedy (`ks_init`), exact search (`forest_run`: all free vertices grow alternating trees at
once, Edmonds blossoms, dead trees revived lazily), write. The matching algorithm is unchanged
this round. What is submitted is an improvement of that program by five changes around the
algorithm; the round's larger experiments on the algorithm itself came out negative and are
not in it (2.6).

What I looked for, from the records of round 6 by stage (`rounds/06/evaluation/problem_*/solver-001/stderr.txt`,
last numbers of the statistics line, 2394 ticks = 1 us):

- **The answer costs twice what I thought.** Write stage, median of the three runs:
  tri-one-1e6-1 5.31 of 40.2 ms; tri-three-1e6-1 3.62 of 31.56 (6.49 in one run);
  tri-one-1e5-1 1.64 of 8.05; chains-long-1e5-1 0.82 of 6.31. My own stage timings had
  always written to /dev/null: 2.7 ms for tri-one 1e6 where a real file on the scratch file
  system takes 4.5. Hypothesis: half of the stage is formatting and
  collecting pairs, and that half can be halved; the other half is the kernel and cannot (2.1).
- **Shuffled chains wait for memory.** tri-one-1e6-2: greedy 45, 72 and 73 ms in its three
  runs (round 5: 37, 64, 90) against 12 ms for the same graph in order. Each pick waits four
  times in a row. Hypothesis: two of the four waits can be overlapped without changing the
  data layout (2.3).
- **Dense graphs spend half their run building lists.** hardcard-1e6-1: count 4.9 + fill 8.4
  of 28.3 ms. Hypothesis: a bit matrix replaces both passes and the edge array (2.4).
- Smaller: the filling pass fetches ahead also where the input is in order (2.2); the revival
  loop of the search fetches nothing ahead (2.5).

## 2. Changes

Times called "hot" are stage times at full clock speed (`tools/phases.py`, each run after a
60 ms busy loop, minimum of 7 runs, the answer written to a real file on the scratch file
system); "launcher" means through the evaluator's launcher from a cold start.

**2.1 The output stage** (`solver.cpp`: `write_output`, `put_sep7`, `fill_digit_table`,
`collect_pairs`, `collect_pairs_avx2`).
(a) *Fixed layout.* The pairs are written in the order of their smaller name v, and
v < w <= n. So from the first pair with v >= 10^(d-1), d the number of digits of n, every name
has exactly d digits: the text of a pair is 2d + 2 bytes at fixed places, and nothing has to be
found out per pair (no count of leading zeros, no variable shift, a pointer that moves by a
constant). Per name: one division by 10^4, two look-ups in the table of four-digit groups (now
holding characters), one shift, one 8-byte store. (b) *A name and its separator in one store*,
also for the pairs before that point (`put_sep7`; names below 10^7 fit into eight bytes with
the blank or newline behind them). (c) *The pairs are collected eight vertices at a time*
(AVX2: eight candidate pairs in two registers, each pressed together by a 16-entry table of
permutations), instead of one vertex per step. Names of 10^7 and more, renumbered names and
answers below 4096 pairs go the old way.
*Source:* own analysis of the records above; digit tables are the usual means of integer
formatting. A stronger form of (a) with AVX2 digit conversion was built and is slower (2.6).
*Evidence:* the answers are byte-identical to round 6's on 80 of the 82 test graphs (on the
other two, dense with shuffled edges, 2.4 changes the lists). Output stage, hot, ms, round 6 -> now: tri-one 1e6 4.44 -> 3.65, tri-three 3.00 -> 2.53, grid
4.18 -> 3.42, rand-d3 3.90 -> 3.09, chains-long 2.10 -> 1.80, tri-one 1e5 0.45 -> 0.37; to /dev/null tri-one 1e6 2.53 -> 1.69 (pairs 0.6 -> 0.45, text 1.9 -> 1.25). The
kernel's part, 1.3-2.0 us per 4 KB page of answer, is the same however the file is written
(`tools/experiments/output-round7/wfs.c`). *Expected:* -2 to -4 % on sparse instances from
1e5 up; nothing at 1e4 (fewer than 4096 pairs: the old loop, and 20 us of formatting in all)
and on the dense ones.

**2.2 The filling pass fetches ahead only where the targets are far** (`solver.cpp`: the
direct build in `run`, `FILL_BLOCK`, `FILL_NEAR`, `FILL_FAR`). Round 2 made the pass fetch the
two list cursors and the two target places of the edge 12 to 24 places ahead whenever lists and
records exceed the cache. On an input in order that is a third of the pass for nothing; on
graphs with hubs or dense rows it halves the pass. Now each block of 2048 edges looks at eight
of its edges: if two or more of the sixteen targets lie further than 128 KB from the block's
first, the block fetches ahead. *Source:* own measurement (`tools/experiments/build-round7/cfbench.cpp`:
fill with / without, ns per edge: grid 2.54 / 1.79, tri-three 3.89 / 3.13, chains-long 2.34 /
2.18; hub graph 3.68 / 5.92, clustered 2.63 / 3.34, dense 2.47 / 3.28). *Evidence:* fill stage,
hot: grid 1e6 3.41 -> 2.76 ms, tri-one 3.67 -> 3.04, tri-three 3.55 -> 2.91, chains-long 3.35 ->
2.94, grid 1e5 0.24 -> 0.17; unchanged on the hub, clustered, road-like and random stand-ins
(their blocks still fetch). Same lists, same outputs. *Expected:* -2 to -3 % on ordered sparse
instances from 1e5 up.

**2.3 Early fetches in the greedy for scattered graphs of low degree** (`core.h`:
`Core::cidx`, `ks_fetch_list`, `ks_fetch_early`, `ks_init_body` compiled as `ks_init_near` and
`ks_init_far`; `solver.cpp`: `scattered`, `early`, `EARLY_FROM`, `EARLY_SHARE`). A pick reads
the list of u, the records of its entries, the list of the partner, the records of its entries:
each known only when the one before has arrived. A list lies where the record *before* its
vertex says, which is one of those waits; but with the starts of the lists of every 16th
vertex in a table (n / 4 bytes, in the cache) its place follows from the name alone, to within
a few entries. So when a list of at most four entries arrives, the records of its vertices and
the two cache lines around each one's estimated list are asked for at once: two waits per pick
instead of four. Fetches only: the stage computes what it computed (the stress test runs
`ks_init` with and without the table on every graph and compares all records). Used when the
graph is laid out as planned, its records and lists exceed 3 MB, the sample of the input shows
no order (the test of round 5, now also asked of graphs between 3 and 8 MB), and 4 of 5 among
1024 sampled vertices have two to four list entries.
*Source:* own analysis (the count of four waits is from round 5's rationale; inline lists, the
other way to two waits, cost memory and lost in round 5).
*Evidence:* greedy stage, hot, ms: tri-one 1e6 shuffled 33.06 -> 26.80, chains-long 17.19 ->
15.22, tri-three 22.34 -> 20.66, one long cycle 39.27 -> 26.51, shuffled triangle chain of 500k
edges 15.20 -> 13.04 (direct build). The gate: without it random graphs were 1-5 % slower
under the launcher (hot they are neutral: the fetched lists are mostly not read, and under
the cold clock the extra instructions cost more than the hidden waits), with them against
without, launcher, 13-15 runs (`tools/logs-round7/bench-early-fetch.log`): tri-one 1e6 -10 %,
chains-long -6.5 %, cycle -11 %; rand-d3 +1 to +2 %, rand-d8 +4 %. With the gate rand-d3,
rand-d8 and the hub and clustered stand-ins run exactly as before. Adding two never-true tests
to the pick loop cost 4-10 % of the greedy on ordered graphs, which is why the function is
compiled twice (`ks_init_near` times as round 6's `ks_init`: tri-one 1e6 8.39 -> 8.36 ms).
*Expected:* -4 to -12 % on tri-one-1e6-2, tri-three-1e6-2, chains-long-1e6-2; 0 to -1 % on
chains-short-1e6-2; nothing elsewhere (1e5 graphs are below 3 MB).

**2.4 Dense graphs are built through a bit matrix** (`solver.cpp`: `dense_set`,
`transpose64`, `dense_symmetric`, `dense_count`, `dense_build`, the dense block in `run`;
`DENSE_RATIO`, `DENSE_MIN_M`). When the "p" line says N * N <= 6 M (a sixth or more of all
pairs are edges) and M >= 32768, the text is parsed in chunks and each edge sets one bit
(row u, column v) of an N x N bit matrix (at most three quarters of a byte per edge: 0.6 MB
for the stand-in of a million edges, inside the second-level cache); the matrix is then made
symmetric block by block (64 x 64 bits transposed in registers and joined with the mirror
block); the lists are read off the rows front to back. No edge array, no counting pass, no
pass that puts every edge at two cursors; the lists are sorted and free of repeats.
*Source:* own analysis; the transposition of a 64 x 64 bit block is from H. S. Warren,
"Hacker's Delight" (2nd ed., 2012), section 7-3, adapted to bits counted from the lowest.
*Evidence:* hot, whole run: dense stand-in 1e6 sorted 11.38 -> 9.40 ms (-17 %: count + fill
5.13 -> 1.99, parse with bit setting 2.78 -> 4.02), shuffled 13.58 -> 12.45 (-8 %), 1e5 1.15 ->
1.10. Setting two bits per edge instead of transposing was slower than the old count
(2.6 ns per edge against 1.6; one bit: 1.4). The threshold is from random graphs
(`tools/experiments/README.md`, round 7): N * N = 4 M -11 %, 6 M -2 to -6 %, 8 M 0, 16 M +22 %,
32 M +54 %; below some ten thousand edges nothing. *Expected:* -8 to -15 % on hardcard-1e6-1
and -2, -4 % at 1e5, nothing at 1e4 (not used there).

**2.5 The revival loop of the search fetches ahead** (`core.h`: `forest_revive`,
`FOREST_AHEAD`): the record of the dead vertex eight places ahead and the list of the one four
ahead. Fetches only. *Source:* profiles (`rounds/06/evaluation/problem_grid-d3-1e6-1-c1/profile-001/profile.txt`:
`forest_revive` 14 % of the run; mine over 30 runs: 11 %). *Evidence:* search stage, hot, ms:
grid 1e6 44.73 -> 41.63, grid 1e5 2.68 -> 2.55, triangular grid 72.3 -> 68.9, clustered 21.4 ->
20.7. *Expected:* -2 to -3 % on the grids and roadNet-PA, less on the other SNAP graphs.

**All five**, hot, whole run, ms (`tools/logs-round7`; more in part 5):

| graph (1e6 edges) | round 6 | now | | graph | round 6 | now | |
|---|---:|---:|---:|---|---:|---:|---:|
| tri-one, ordered | 23.87 | 22.31 | -6.5 % | tri-one, shuffled | 54.16 | 47.67 | -12.0 % |
| tri-three, ordered | 20.85 | 19.50 | -6.5 % | tri-three, shuffled | 41.75 | 40.07 | -4.0 % |
| chains-long, ordered | 18.51 | 17.86 | -3.5 % | chains-long, shuffled | 34.90 | 32.79 | -6.0 % |
| chains-short, ordered | 16.72 | 16.33 | -2.3 % | chains-short, shuffled | 29.23 | 29.06 | -0.6 % |
| grid | 78.88 | 74.43 | -5.6 % | rand-d3 | 43.47 | 42.78 | -1.6 % |
| dense, sorted | 11.38 | 9.40 | -17.4 % | rand-d8 | 31.55 | 31.50 | -0.2 % |
| dense, shuffled | 13.58 | 12.45 | -8.3 % | clustered (amazon-like) | 20.61 | 20.11 | -2.4 % |

At 1e5: tri-one 2.34 -> 2.19, grid 5.90 -> 5.68, rand-d3 3.39 -> 3.31, dense 1.15 -> 1.10,
chains-long 1.77 -> 1.77; at 1e4 nothing beyond the noise of the measurement (tri-one
0.31 -> 0.30, grid 0.59 -> 0.55).

Launcher, round 6 against this build in turns (`tools/logs-round7/bench-data*.log`): the
machine was unsteady during the round (single graphs came out at 28 to 43 ms for one and the
same program, and small graphs found a warm core in some runs and not in others), and two
full runs do not agree on the small groups. 48 stand-ins, 9 runs each: geomean 10.85 -> 10.73
ms (-1.2 %; 1e4 -0.6 %, 1e5 -1.9 %, 1e6 -1.0 %) in the first run (`bench-data-run1.log`; its
build still counted the low-degree vertices in the build loops, 0.3-0.9 ms more per million
vertices than the submitted one); 10.67 -> 10.77 (+0.9 %; 1e4 +2.6 %, 1e5 +4.9 % with single
graphs at +138 %, +56 % and -17 %, 1e6 -4.6 %) in the second (`bench-data.log`, the submitted
build). 28 other graphs: 84.8 -> 84.3 (-0.6 %) and 88.8 -> 85.9 (-3.3 %). I take the hot table as the
measurement of the work saved and the launcher as saying that today the machine's state
moves a run more than this round does. *Expected in the evaluation:* about -2.5 % (12.85 ->
12.5 ms) at round 6's machine state: ordered sparse 1e6 and 1e5 instances -2 to -6 %,
hardcard 1e6 -8 to -15 %, three shuffled chain instances -4 to -12 %, grids -3 to -5 %, SNAP
-1 to -3 %, random graphs -1 %, the 1e4 group unchanged.

**2.6 Experiments that are not in the program** (code and numbers in `tools/experiments/`,
sections of round 7 in its README):

- *Roots of one colour for two-colourable kernels* (`sided-round7/`): the grids are bipartite
  (no blossom in any record), and there only the free vertices of one side need trees. Built
  as a prototype with a colouring pass. Grid 1e6: 675k scans and 921k killed vertices became
  728k and 1,266k, plus 563k scans for the colouring; search 57 -> 84 ms. A tree that grows
  alone until it finds a free vertex of the other colour is twice as large when it dies as
  two trees that meet half-way; that outweighs the half of the final forest that is saved.
  Closed.
- *AVX2 digit conversion with a table of the 49 shapes of "v w\n"* (`output-round7/`):
  correct, 4.9 ns per pair against 4.8 for round 6's loop. The conversion is one dependent
  chain of 46 cycles and everything else waits at its end; the processor's scheduler then
  holds two pairs, not eight. The fixed layout of 2.1 needs no shapes.
- *Degrees along long lists updated eight at a time* (`wide-round7/`, for the duplicate-free
  lists of the dense build): greedy 2.81 -> 3.01 ms. Closed.
- *Counting and filling for sorted inputs without repeated read-modify-writes of one
  counter* (`build-round7/cfbench.cpp`): identical lists, 1.5 to 2 times slower. Second
  failure of this idea (round 5).
- Smaller ones, all slower or mixed: degree updates without a branch (+13 to +60 % greedy),
  branch-free choice of the alive neighbour (-3 % shuffled, +6 % ordered), tree lists newest
  first (-3.5 to +15 % search), early fetches on every scattered graph (see 2.3).

## 3. Earlier changes

Round 6's five changes against the records (`rounds/05` -> `rounds/06`, stage medians of the
three runs, ms; index: 13.143 -> 12.853 ms, 174 of 174 correct):

| change of round 6 | expected | records | verdict |
|---|---|---|---|
| template path in the AVX2 parser | -4 to -8 % on ordered instances from 1e5 up | parse stage: tri-one-1e6-1 15.72 -> 7.91, grid-d3-1e6-1 15.14 -> 8.07, hardcard-1e6-1 13.45 -> 7.71, roadNet-PA 20.30 -> 11.36, com-amazon 14.12 -> 10.51, grid-d3-1e5-1 2.47 -> 1.33, tri-one-1e5-1 2.48 -> 1.52; amazon0302 13.71 -> 14.64 (no gain there) | more than expected in ms: the parser runs in the slow first 20 ms, where a hot ms counts 2.6 to 3.9 times. Keep |
| compact layout below the bucket size | -3 to -5 % at 1e5 | count stage (where the page clears fall): grid-d3-1e5-1 1.04 -> 0.63, chains-long-1e5-1 1.02 -> 0.58, tri-one-1e5-1 1.07 -> 0.65, rand-d3-1e5-1 1.23 -> 0.83 | as expected (0.4 ms of 7 to 18). Keep |
| mates left in the records | -1 to -2 % at 1e6 without search | greedy stage tri-one-1e6-1 12.04 -> 12.11, chains-long-1e6-1 unchanged | not visible: the stage starts 6 ms earlier in the clock ramp than in round 5 and pays more per instruction. Less work in any case (hot 0.6 ms). Keep |
| stale list entries skipped | -5 to -9 % of the greedy | greedy stage rand-d3-1e5-1 5.55 -> 4.69, roadNet-PA 47.79 -> 43.92, tri-one-1e5-1 3.26 -> 3.04, grid-d3-1e5-1 6.57 -> 6.40, grid-d3-1e6-1 26.36 -> 26.70 | as expected on average. Keep |
| output in spare memory, digit table | -3 to -5 % at 1e5 and ordered 1e6 | write stage tri-one-1e6-1 6.53 -> 5.31, grid-d3-1e6-1 5.63 -> 4.65, roadNet-PA 9.49 -> 7.81, tri-one-1e5-1 2.28 -> 1.64, chains-long-1e5-1 1.11 -> 0.82, rand-d3-1e5-1 1.45 -> 0.95 | as expected; and still 7-20 % of such runs, which this round takes up (2.1) |
| overall | 12.4 ms | 12.853: 1e4 group +10.6 %, 1e5 -12.4 %, 1e6 -6.1 %, SNAP +2.3 % | short by 3.5 %. The 1e4 group: round 5 had several runs on a warm core there (chains-long-1e4-2 c1 1.17 ms against 2.9-3.2), round 6 hardly any. SNAP: com-amazon +9.5 % (count 5.59 -> 7.26, fill 7.90 -> 11.94 with unchanged code and equal hot times here) and amazon0302 +8.9 % (search 24.98 -> 28.22 with identical counters): the ramp and the machine, not the program |

The changes of rounds 1 to 5 (the two-stage core, lazy revival, fast start-up, the vector
parser, FIFO lists on low-degree kernels with rescue, the bucketed build) were judged in the
earlier rationales and are all still in; nothing in round 6's records speaks against one of
them. One of them is now narrower: the fetch-ahead of the filling pass (round 2) is chosen
per block (2.2).

## 4. Overfitting check

- No instance is recognised and nothing is taken from the evaluated instances but the
  stage times and counters in the records. I did not read or fetch them.
- Every new path is chosen from what the program measures in its input: the dense build from
  N and M of the "p" line (N * N <= 6 M, M >= 32768); the early fetches from the size, the
  sampled order of the input and the sampled share of vertices with two to four neighbours;
  the fetch-ahead of the filling pass from eight edges per block; the fixed-layout output
  from n alone.
- The constants come from generated graphs that are not copies of the instances: the dense
  ratio from random graphs with N * N / M of 4, 6, 8, 9, 16 and 32 (the family that takes
  the path in the evaluation sits at 4.4 to 4.5; the break-even on the random graphs is near
  8, and 6 leaves a margin on the side where the matrix loses); the 3 MB limit and the
  list-length limit of the early fetches from shuffled graphs of 100k to 3M edges; the
  4-of-5 gate from the stand-in families, whose shares lie well off it on both sides (1.00,
  1.00, 0.94, 0.93, 0.88 where the fetches gain or cost nothing; 0.63, 0.42, 0.11, 0.10 where
  they cost).
- The gate is the weakest of these: a graph of low degree whose picks do not walk along
  structures (a sparse random graph with degrees 2 to 4 forced, say) would pass it and lose a
  few percent; a chain-like graph with many leaves would fail it and miss a gain. Either way
  only time is at stake: the fetches do not change results.
- Tested on families outside the evaluated kinds too (clustered, hub, road-like, triangular
  grids, cliques, bipartite, star, cycle; mid sizes; dense random graphs): part 5.

## 5. Tests

All on the submitted source, built by `sh build.sh` in a clean environment; that build is
byte-identical (after `strip`) to the one benchmarked. Logs: `tools/logs-round7/`.

- `tools/final_tests.sh` (`final_tests.log`), zero failures in every part:
  - 82 generated graphs of all kinds, 1e4 to 4M edges: the checker accepts every answer; a
    build with the new paths switched off writes exactly what round 6 writes on all 82; the
    submitted build differs from round 6 on 2 files (dense, shuffled: other lists), and five
    variants (early fetches always, SSE2 parser and no AVX2, bucketed always, never, old
    layout without digit table) write exactly what it writes;
  - 60 bucket cases x 8 builds (480 runs), 96 runs with tiny bucket chunks;
  - the dense build forced (`-DDENSE=2`): used on 39 files, checker and equal size on each;
  - 32 corner cases (empty graph, loops, repeated edges, no "p" line, comments, CR LF, names
    out of range, "p" line with wrong counts, ...) x 11 builds;
  - end to end with fresh random graphs and the checker: 5,200 graphs over five builds;
  - parser fuzz: 6,000 files, three parsers and a reference agree;
  - address and undefined-behaviour sanitizers: 84 files (bucketed, early fetches forced) and
    82 files (dense forced), no report, same answers.
- `tools/dense_cases.py` (new; `dense_cases.log`): 1,300 random graphs around the block size
  of the matrix (2 to 1,500 nodes; all densities; sorted, shuffled, both directions,
  repeats, loops, names out of range, wrong "p" counts): dense-forced build against the
  build without it: same size always, checker on every file it can read. 0 failures.
- `tools/stress.cpp` (`stress.log`): 689,000 random graphs up to 600 vertices against an
  independent O(n^3) Edmonds; new this round: `ks_init` with and without the early-fetch
  table on each graph must leave identical records. 0 failures.
- Times: hot stage times of 25 graphs (2.x above; `phases.py` now writes to a real file with
  `-o`), launcher on 48 + 28 graphs twice (`bench-data*.log`), launcher with and without
  early fetches on 16 shuffled graphs (`bench-early-fetch.log`).
- Not tested: a machine without AVX2 (the SSE2 build stands in for it: same answers).

## 6. Correctness

The argument of the earlier rounds holds unchanged, because the two matching stages compute
what they computed:

- `ks_init` (`core.h`; one body, `ks_init_body`, compiled as `ks_init_near` and
  `ks_init_far`): phase 1 applies only the degree-1 rule, which is exact, so
  maximum(G) = matches of phase 1 + maximum(kernel); phase 2 and `ks_rescue` only build a
  matching of the kernel (every pair is an edge between two unmatched vertices at the time, or
  an augmentation along a simple alternating path).
- `forest_run` (`core.h`): starts from that matching with every free kernel vertex as a root
  and ends only when at most one free vertex with edges is left or the queue is empty with no
  dead tree waiting; then no edge joins two even vertices of different blossoms or leads from
  an even vertex out of the forest, the forest is Hungarian, and by Berge's theorem the
  matching is maximum. Blossoms are shrunk with union-find (`forest_shrink`, `forest_lca`),
  augmentations follow `forest_path`.

What is new cannot change a result:

- 2.3 and 2.5 add `__builtin_prefetch` calls only (`ks_fetch_early`, `ks_fetch_list`,
  `forest_revive`); the table `cidx` is read by nothing else. The stress test compares the
  records of both compilations of `ks_init` on every graph.
- 2.2 changes which blocks of the filling pass fetch ahead; the two store statements per edge
  are the same in both loops.
- 2.4 gives the stages a different but equivalent graph: `dense_set` sets bit (u, v) for
  exactly the edge lines that the direct build keeps (u != v, both in 1..N); `dense_symmetric`
  makes bit (v, u) follow from bit (u, v) (`transpose64` exchanges bit c of row r with bit r
  of row c, level by level, within 64 x 64 blocks; block (I, J) is joined with the transpose
  of block (J, I)); `dense_build` writes for every v the set bits of its row. So list(v) is
  the set of neighbours of v in the input, each once: the graph without loops and repeated
  edges, which has the same matchings. If a later "p" line changes N, the matrix is dropped
  and the file is parsed again the direct way (`run`). Tested against the direct build on
  1,300 random and 39 generated graphs.
- 2.1 writes the same pairs: `collect_pairs_avx2` selects the vertices v with mate(v) > v
  exactly as `collect_pairs` (which it calls for the last n mod 8 vertices) and keeps their
  order; `put_sep7` writes the digits of x < 10^7 without leading zeros and one separator;
  the fixed layout is entered only when v >= 10^(d-1) and then both names have d digits
  because v < w <= n < 10^d. The text is byte-identical to round 6's on every test graph.

Inputs outside the plan (no or late "p" line, more edge lines than declared, names beyond N,
sparse names) take the same routes as in round 6; the 32 corner cases cover them for every
build variant.

## For later rounds

- The statistics line has three new fields after `bucketed`: `dense` (the matrix build was
  used), `early` (the greedy fetched early), `deg24` (of the 1024 sampled vertices, how many
  have two to four list entries; 0 if not asked). Round 7's records will show which
  instances take which path.

- Measure the output stage with a real file. Compare builds hot; one launcher run of five
  repetitions per graph can show +24 % where fifteen show -8 %.
- The search wastes most on grids (2.7 times its final forest), and one-sided roots do not
  fix that. Rounds 4, 6 and 7 have now closed: one root at a time, keeping subtrees,
  folding, one-sided roots.
- Not done this round: a fixed-layout output loop per digit count (roadNet-PA writes 92 %
  of its pairs the general way); the bit-setting loop of the dense build (1.4 ns per edge,
  1.0 of it the loop itself); reading the lists off the matrix with a byte table.
- The greedy on grids is bound by mispredicted branches (40-70 ns per pick against 5-15 on
  the periodic chains, same work, same at every size); two attempts at removing branches
  made it slower.
