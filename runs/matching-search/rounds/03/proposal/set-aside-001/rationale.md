# Round 2: a pipelined degree-1 phase, rescue of stranded vertices, stages with a fixed layout, and experiments that failed

Times that are not from the records are my own, on this machine (shared, load about 12), on
graphs I generated in the shape of the evaluated families (`tools/gen.cpp`, `tools/mkdata.sh`;
the real instances are not readable). Three ways of measuring, named where used:

- "launcher": CPU time through the evaluator's `runner/launch_timed.py`, pinned, as in the
  evaluation (`tools/bench.py`). The core's clock is slow at the start of a run, so short runs
  cost 2-3 times their full-clock price, and single results jump by up to 2x (the records show
  the same: `chains-long-1e5-1` took 5.1, 10.5 and 10.5 ms in its three runs of round 1).
- "full clock": a busy loop brings the core up to speed first (`tools/hot.py`, whole runs;
  `tools/phases.py`, the stages of a run). Smallest of 7-15 runs, the median in brackets where
  given.
- "in process": the matching stages alone on a loaded graph (`tools/ksbench.cpp`).

Builds that are compared take turns, run by run (or, where round 1's own stage timer had to
be used, in batches of 7-9 runs: "back to back"). All figures were measured again at the end
of the round, except the few marked "(earlier)", whose test builds no longer exist. The
figures in 2.1-2.6 that speak of stages were taken on the source before change 2.8, which
came last, unless said; comparisons of whole runs with round 1 are for the program as shipped.

## 1. Starting point

Round 1's program (`rounds/01/harness`), which scored 15.3 ms (geomean, 174 of 174 runs correct,
6.0 times the best pool program per instance; `rounds/index.md`). This round is an
**improvement with experiments**: it keeps round 1's structure (exact degree-1 reduction to a
kernel, min-degree greedy, one persistent forest search) and tests four hypotheses:

- H1 (search stage): the search kills large trees because blocked vertices are put back only
  when the queue is empty; putting them back at every level of the search would cut that.
  **Not confirmed**: no variant beat round 1's rule (2.6).
- H2 (greedy): a vertex that the greedy strands should be repaired at once, while unmatched
  vertices are still near. **Half true**: 45 % fewer augmentations, but the time changes by
  between -6 % and +4 % only (2.2).
- H3 (degree-1 phase): it is bound by serial cache misses on large graphs; a first-in
  first-out queue lets what each vertex needs be fetched ahead. **Confirmed** (2.1).
- H4 (small instances): a run starts on a slow clock, where page faults are expensive; faulting
  memory in bulk is cheaper. **Confirmed, but small** (2.4).

A fifth finding was not planned: where the compiler happens to put a loop decides up to 10 % of
a stage's time on this processor, which explains several of this round's puzzling measurements
(2.8).

Where round 1's time went (its records, "total time by function"): on the large instances the
search stage or the greedy dominates.
`rounds/01/evaluation/problem_snap-roadNet-PA-c1/profile-001/profile.txt`: `forest_run` 62 % of
0.24 s, `ks_init` 19 %; `problem_grid-d3-1e6-1-c1`: 63 % and 18 %; `problem_snap-amazon0302-c1`:
62 % and 14 %; `problem_snap-com-dblp-c1`: `forest_run` 35 %; `problem_snap-com-amazon-c1`:
31 % and 27 %; `problem_rand-d3-1e6-1-c1`: `forest_run` 2 %, `ks_init` 40 %;
`problem_tri-one-1e6-2-c1`: `ks_init` 39 %; `problem_hardcard-1e6-1-c1`: `parse_avx2` 48 %. The
profiles of the smallest instances have one to four samples and say nothing, and none of the
records tells me how large the kernels of the SNAP graphs are or how many augmentations they
need. Hence change 2.7.

## 2. Changes

**2.1 The degree-1 phase runs from a queue and fetches ahead** (`core.h`: `ks_init` phase 1,
`ks_dec1`). Round 1 kept degree-1 vertices on a stack, so each one was handled the moment it
appeared and every memory access waited for the one before: the vertex's list, its
neighbour's record, the neighbour's list, the records in that list. Now they wait in a
first-in first-out queue, and while one is handled the program fetches, for the vertices 16,
12, 8, 4 and 2 places behind it, their record, their list, the records of the first entries,
the list of the likely partner and the records in that. The update of a neighbour's degree in
this phase only maintains the queue (round 1 also fed the degree-2 and degree-3 stacks, which
phase 2's cursors find anyway). Degree-1 vertices that appear in phase 2 use the same queue.
*Source:* own analysis of the profiles above. *Evidence:* in process, generated rand-d3 1e6:
greedy stage 42.0 -> 27.6 ms. Whole runs at full clock, round 1 -> shipped: rand-d3 1e6
69.7 -> 56.4 and 69.5 -> 55.7 ms; rand-d3 1e5 6.07 -> 5.07 and 6.33 -> 5.26 ms. Graphs with many
leaves that I use as stand-ins for SNAP graphs (1M edges unless said): random with average
degree 2 70.1 -> 52.4 ms, preferential attachment 45.1 -> 35.5, hubs with leaves 48.7 -> 38.9,
road-like (shuffled) 92.2 -> 64.4, random bipartite 73.7 -> 60.1, random degree 3 with 4M edges
521 -> 416. (1-2 % of each of these is 2.8.) *Expected effect:* 15-20 % on `rand-d3-*` of 1e5
and 1e6; 5-25 % on the SNAP graphs, depending on how much of them the degree-1 rule removes
(unknown; 2.7 will tell); nothing on tri/chains/hardcard.

**2.2 Rescue of stranded vertices** (`core.h`: `ks_rescue`, the list `L[0]` in `ks_dec`, the
loop at the top of phase 2). When a vertex's degree drops to 0 in phase 2 it is unmatched with
all neighbours matched: a mistake of the heuristic, or unavoidable. A depth-first search over
alternating paths (at most 3 matched edges deep, at most 48 matched edges looked at, never a
vertex twice on the path, no blossom shrinking, only kernel vertices) looks for a vertex that is
still alive and augments the path. *Source:* own; repairing at the moment of the mistake is
close in spirit to the look-ahead heuristics of Kececioglu and Pecqueur (1998, "Computing
maximum-cardinality matchings in sparse general graphs") that the pool's programs cite.
*Evidence:* generated grid 1e6 (#1), stages at full clock, the source with the two constants
varied, 11 runs each in turn:

| depth / budget | stranded | rescued | pairs looked at | augmentations left | vertices killed | greedy ms | search ms | total ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| no rescue | 7570 | 0 | 0 | 3497 | 1,004,300 | 18.1 (19.2) | 49.3 (53.2) | 84.6 (87.8) |
| 1 / 8 | 7737 | 1157 | 21,233 | 3002 | 956,650 | 18.4 (19.0) | 44.3 (46.9) | 80.4 (82.3) |
| **3 / 48 (shipped)** | 8976 | 4554 | 113,461 | 1923 | 878,988 | 19.9 (21.1) | 41.7 (43.4) | 78.7 (81.0) |
| 8 / 1000 | 10,958 | 8794 | 1,328,676 | 794 | 738,374 | 46.2 (47.3) | 37.4 (39.5) | 100.4 (102.4) |
| 3 / 48, with visited marks * | 8768 | 3908 | 62,719 | 2142 | 925,078 | 23.7 (24.1) | 42.0 (42.9) | 82.5 (84.3) |
| 8 / 1000, with visited marks * | 10,465 | 7743 | 201,672 | 1073 | 838,520 | 27.4 (29.0) | 38.3 (40.8) | 85.2 (87.7) |
| 20 / 50000, with visited marks * | 11,672 | 10,192 | 627,874 | 452 | 641,114 | 36.9 (37.6) | 32.2 (34.9) | 86.7 (89.8) |

\* an earlier build of this round that marked visited vertices in an array of its own instead
of checking only the path; its greedy is 3 ms slower throughout because it predates the fix
of 2.3. (In all rows the output stage, not shown, differs by up to 0.25 ms between builds for
the reason found in 2.8; the totals contain that.)

What the table says:

- Augmentations fall by 45 % at the shipped setting and by 87 % at the deepest, but the search
  stage only by 15 % and 35 %, and the greedy pays for each rescue with cold memory reads.
  The search stage's cost is not the number of augmentations: it is the forest it must build
  to prove the result (576 roots stay free on this graph, and their trees cover the kernel)
  plus the size of the trees that late augmentations kill (2.6).
- Shallow is the only setting that pays. The path-only check is enough there (12.6 pairs
  looked at per stranded vertex) and saves an array; deeper it explodes (depth 8: 121 pairs
  per vertex, greedy 46 ms), so a deeper search would need the marks back, and with marks it
  still loses in total.

The shipped program with and without the rescue on more graphs (the two builds differ only
inside `ks_init`, see 2.8; totals at full clock, no rescue -> shipped, two passes of 11 and 13
runs each in turn where two pairs are given):

| graph (1M edges unless said) | total ms, smallest | total ms, median | greedy ms | search ms |
|---|---|---|---|---|
| grid 1e6 #1 | 78.2 -> 76.1, 80.1 -> 76.3 | 80.9 -> 77.4, 83.3 -> 78.1 | +1.6 | -4.6 |
| grid 1e6 #2 | 82.6 -> 82.2 | 84.0 -> 84.5 | +1.7 | -1.5 |
| grid 1e5 #1, #2 | 6.55 -> 6.42, 6.13 -> 6.21 | 6.7 -> 6.5, 6.3 -> 6.5 | +0.15 | -0.3, 0 |
| grid of density 3.5 | 66.1 -> 65.3, 65.7 -> 68.4 | 67.9 -> 69.6, 66.3 -> 69.4 | +1.1 | -1.8, +1.4 |
| grid of density 2.5, shuffled | 62.8 -> 65.3 | 63.9 -> 66.8 | +2.0 | -1.1 |
| ring of 5-cliques | 148.7 -> 153.8, 158.3 -> 150.0 | 163.4 -> 159.1, 167.8 -> 151.8 | +8.7 | -4 to -17 |
| ring of 31-cliques | 43.9 -> 44.6 | 44.4 -> 45.2 | +1.4 | -0.7 |

So it helps on the degree-3 grid of 1e6 (-0.5 to -6 %), is even on 1e5, costs 1-4 % on the
denser grids and the ring of 31-cliques, where the augmentations it saves (grid of density
3.5: 1724 -> 704) do not make the forest smaller (vertices killed 853k -> 882k), and cannot be
judged on the ring of 5-cliques, whose search stage varies by 15 % between passes. On the road-like,
preferential-attachment and random graphs fewer than 500 vertices are stranded and nothing
changes; rand-d8 1e6 #1 ends with 1 root instead of 7 (round 1 had 3), so its search stage has
nothing to do. In the stress test the greedy alone is optimal on 99.1 % of the graphs up to 40
vertices (97.6 % without rescue) and on 90.3 % up to 300 vertices (85.0 %).
*Expected effect:* 0 to -5 % on `grid-d3-1e6-*`, nothing elsewhere in the synthetic families
(the others strand next to nothing); unknown on the SNAP graphs whose time is in the search
stage (amazon0302, roadNet-PA). It is the weakest of the changes and stays in mainly so that
round 2's statistics show, for the real graphs, how many vertices are stranded and rescued and
what that does to their search stage; if they show no gain, drop it.

**2.3 A finding about the degree update** (`core.h`: `ks_dec`, comment there). My first
versions of 2.1/2.2 wrote every updated vertex to a list and bumped the list's counter without a
branch. In the long lists of dense graphs this chains every step to the one before through
memory (the counter is loaded, incremented and stored each time). Round 1's source was written
that way too, but there the compiler had turned it into a branch (visible in the
disassembly), which is why it was fast. The update is now an explicit branch (`if (k < 4)`),
and the phase-1 version keeps its queue end in a register. In process, greedy stage,
round 1 / branchless version / final: hardcard 1e6 3.2 / 5.1 / 3.0 ms; chains-long 1e6 #1
7.5 / 9.6 / 7.2; rand-d8 1e6 16.8 / 23.0 / 16.1; tri-one 1e6 #2 47.2 / 48.8 / 47.5; rand-d3 1e6
42.0 / 36.7 / 27.6. So the dense families are back at round 1's speed or slightly better, and
most of the gain of 2.1 came only with this fix. A histogram of kernel degrees kept in memory
in the per-vertex loop had the same fault (3-5 % of the greedy, earlier); it is now three
register counters.

**2.4 Memory that is certainly used is faulted in with one call** (`solver.cpp`: `populate`,
used for the edge array, the per-vertex records, the adjacency array, the label and mate
arrays and the output buffer when they are smaller than 2 MB; larger ones get 2 MB pages as
before). The edge array's size is known before parsing from the `p` line, which is read once
ahead (capped by what the file's size allows). *Source:* own measurement
(`madvise(MADV_POPULATE_WRITE)`; if the kernel refuses it, pages fault in one by one as before):
100 pages cost 372-382 us touched one by one at the start of a run and 249-268 us in bulk; at
full clock 106-124 against 74-99 us. A 1e4 instance touches about 70 pages. Also: the lists of
the greedy stage now lie together (`stk`, five lists); an intermediate version that borrowed
three arrays of the search stage touched three more 2 MB pages and lost about 0.5 ms on every
1e5 instance (earlier). *Evidence (all changes of this round together):* launcher, 16
generated 1e4 instances, 41 runs each in turn, medians, round 1 -> shipped: geomean 2.978 ->
2.869 ms (-3.7 %), all 16 faster; hardcard 2.31 -> 2.22 (both), grid-d3 4.12 -> 3.85 and 4.00 ->
3.69, rand-d3 3.57 -> 3.38 and 4.03 -> 3.84, tri-three 2.84 -> 2.70 and 3.09 -> 3.02, chains-long
2.64 -> 2.55 and 2.76 -> 2.72, rand-d8 2.71 -> 2.67 and 2.69 -> 2.64. *Expected effect:* 2-5 % on
the 16 instances of size 1e4 and the small SNAP graphs.

**2.5 Parser: the separators of all lines of a window at once** (`solver.cpp`: `parse_avx2`,
`_pdep_u64`). The position of the blank between U and V and of the newline of every line now
come from two bit masks (one bit deposit, then one bit cleared per line) instead of four
dependent bit operations per line. *Evidence:* parse stage at full clock, round 1 -> now, back
to back: generated grid 1e6 (1M lines) 5.42 -> 5.13 and 5.47 -> 5.11 ms; chains-long 1e6 4.93 ->
4.57 ms; the three parsers still agree with each other and with a reader written to the
checker's rules on 15,000 fuzzed files. *Expected effect:* 1-2 % where parsing dominates
(hardcard, chains).

**2.6 Tried and removed** (each was built, tested for correctness and measured):

- *Putting blocked vertices back at every level of the search* (H1), with a cap of 1-3 early
  returns per vertex so that a dense region cannot be re-grown without bound (cap 0 = the
  level-by-level loop with round 1's rule). Search stage at full clock, 7 runs each in turn;
  last column: round 1's plain loop, same greedy result:

  | early returns per vertex | 0 | 1 | 2 | 3 | plain loop |
  |---|---:|---:|---:|---:|---:|
  | grid 1e6: vertices killed (millions) | 1.018 | 1.018 | 1.021 | 1.009 | 1.004 |
  | grid 1e6: search ms | 55.8 (56.3) | 54.8 (58.0) | 55.2 (58.0) | 53.1 (54.7) | 47-49 |
  | ring of 5-cliques: scans (thousands) | 963 | 811 | 1134 | 1021 | 920 |
  | ring of 5-cliques: search ms | 150 (155) | 123 (127) | 162 (170) | 146 (160) | 121 (125) |

  On the grid nothing changes; on the cliques the effect of the cap is erratic (better, worse,
  equal), and the best variant only gets back to the plain loop, because keeping levels apart
  costs 15-25 % by itself. Per-level counts showed why the kills do not go away: the
  augmentations are spread over more than 30 levels and the trees are simply big by the time
  two free vertices that are far apart meet (about 20 killed vertices per augmentation at
  level 1, 80 at level 4, 260 at level 9, 500-700 at levels 15-20, over 1000 beyond level 28).
  The cost is the distance between the vertices the greedy leaves free, not the blocking.
  The first version also had a bug that the stress test caught at once (two mates could come
  back at different times). Removed; round 1's rule stays. (An earlier note of mine gave
  141 ms for cap 0 against 198-226 ms for caps 1-3 on the cliques; the final measurement above
  does not reproduce that ordering, so only the table counts.)
- *An XOR of the alive neighbours per vertex*, so that the partner of a degree-1 vertex is known
  without reading its list, with 16-byte records. rand-d3 1e6 greedy 34 -> 19 ms, but the
  counting pass over the doubled records went 5.9 -> 11.2 ms and the dense graphs lost
  (earlier; this was before I understood 2.3 and 2.8, so the test was not clean). Not kept;
  the idea deserves a second look with 12-byte records.
- *Counting and filling on a 4-byte array per vertex*: shuffled inputs -15 to -20 % in the
  counting pass, natural-order inputs +25 %, together nothing (earlier; the natural-order
  loss was never explained and may have been the effect of 2.8). Reverted.
- *Writing the output with O_DIRECT*: 5 MB cost 0.9 ms of CPU instead of 3.2 ms, but 10 ms of
  wall-clock time instead of 3 (earlier). Not used: it would lower the measured time by making
  the program slower.

**2.7 One line of statistics on stderr** (`solver.cpp`, end of `run`): n, m, matches of the
degree-1 rule, kernel size and its vertices of degree 2, 3 and 4+, matches after the greedy,
stranded and rescued vertices, roots of the search, augmentations, blossoms, scans, killed
vertices, grafts, rounds, and the clock ticks (in thousands, read with `rdtsc`; 2394 = 1 ms on
this machine) of each stage. It costs one `write` (20-30 us at the start of a run, about 1 % of
the smallest instances (earlier); in the launcher comparison a build without the line was not
measurably faster). The evaluator stores stderr per run and does not judge it (round 1's
profile runs wrote to it), so `rounds/02/evaluation/problem_*/solver-001/stderr.txt` will hold,
for the real instances, what I could only guess this round: how much of each SNAP graph the
degree-1 rule removes, how many degree-2 vertices its kernel has (which decides whether an
exact degree-2 reduction is worth building: on my graphs they are 28 % of the kernel for the
grid, 55 % for rand-d3, 95 % for the road-like graph), how many augmentations and kills the
search needs, and how the time of the smallest instances splits. I will take it out once it
has answered that.

**2.8 The stages are functions of their own with a fixed layout, and jumps keep off 32-byte
boundaries** (`core.h`: `STAGE` = `noinline, aligned(64)` on `ks_init` and `forest_run`;
`solver.cpp`: on `parse_avx2`, `parse_sse2`, `write_output`, `run`; `build.sh`:
`-Wa,-mbranches-within-32B-boundaries` if the assembler accepts it, found by a probe).
Found while checking this report's figures: the output stage was 8 % slower than round 1's
(2.03 against 1.87 ms on chains-long 1e6) although its source had not changed, and a build
without the rescue code was fast again even on a graph where the rescue never runs. The
compiler had inlined every stage into `run`, so a change anywhere moved every loop of the
program, and where a loop lies decides its speed here. As functions of their own that start
on a cache line, the stages keep their layout whatever changes elsewhere. The assembler
option pads the code so that no jump crosses or ends on a 32-byte boundary; on this processor
(Xeon Gold 6240R, with the 2019 microcode update for the jump erratum) such jumps are decoded
anew each time. *Source:* own measurement; the option is the one Intel describes in
"Mitigations for Jump Conditional Code Erratum" (2019). *Evidence:* stages at full clock, 9
runs each in turn, before -> after: output stage 2.07 -> 1.82 ms (chains-long 1e6), 3.90 -> 3.53
(grid 1e6), 3.87 -> 3.43 (rand-d3 1e6), 4.36 -> 3.92 (tri-one 1e6 #2), from the separate
functions alone; greedy stage 6.36 -> 6.10, 20.61 -> 19.46, 19.84 -> 19.20, from the assembler
option (without it 6.57, 20.35, 20.00); totals 19.14 -> 18.62, 78.94 -> 77.16, 49.99 -> 49.19,
57.86 -> 57.19, hardcard 1e6 12.04 -> 11.94, rand-d8 1e5 2.46 -> 2.40. Whole runs, 48 instances
at full clock, before -> shipped: geomean 5.445 -> 5.373 ms (-1.3 %; most instances of 1e5 and
1e6 -1 to -5 %; hardcard 1e6, rand-d8 1e6 and two others within +-1 %; the 1e4 instances
+-4 %, which is their noise). Not adopted: `-falign-loops=32` (nothing),
`-falign-loops=64 -falign-functions=64` (the list-building loop 7 % slower). *Expected effect:* 1-2.5 % on instances of 1e5 edges and more. It is tied to the
processor, not to the instances; the evaluation runs on the machine I measure on, as far as
the records show (round 1 scored 12.92 ms on the 48 real synthetic instances; my launcher
gives 12.92 and 12.13 ms for round 1's build on my 48 in two passes).

**Expected overall effect.** Round 1 -> shipped on the generated 48 instances: full clock,
smallest of 9 runs, geomean 5.637 -> 5.321 ms (-5.6 %; rand-d3 1e5 and 1e6 -16 to -20 %,
hardcard 1e5 -8 % and 1e6 -5 %, grid 1e5 -7 %, rand-d8 1e5 and 1e6 -4 to -7 %, tri-three -2 to
-12 %, tri-one -1 to -6 %, chains 1e5 -3 to -5 %, chains 1e6 and grid 1e6 within 2.5 %; one
instance slower, chains-long 1e6 #2, by 0.9 %); launcher, median of 5 runs, 12.13 -> 11.50 ms
(-5.2 %; single instances scatter by +-9 % there, and a pass with 15 runs on the four that
looked slower found three of them faster and one 2 % slower). 17 other graphs, most with many
leaves or many augmentations, full clock: 99.2 -> 87.4 ms (-12 %; slower: the grid of density
3.5, 75.3 -> 75.8 and 77.8 ms in two passes; the shuffled grid scatters by +-5 % and is equal
within that). On the evaluated set I expect 4-7 % (15.3 -> about 14.4 ms), most of it
from `rand-d3-*` and the SNAP graphs; the launcher's noise is of the same size as the smaller
effects.

## 3. Earlier changes (round 1)

Figures: geometric mean of the three runs of an instance, from `rounds/index.md`.

| change of round 1 | expected | measured | verdict |
|---|---|---|---|
| persistent forest search | 10-50x on instances that need many iterations in the pool | grid-d3-1e6-1 132 ms against 5934 for the best pool program (45x), tri-one-1e6-2 93 against 6393 (69x), chains-long-1e6-2 65 against 2774 (43x), rand-d3-1e6-1 92 against 2936 (32x), roadNet-PA 260 against 6847 (26x) | keep; it is now the largest stage on grid, roadNet-PA and amazon0302 (62-63 % in their profiles, section 1) |
| degree-1 kernel, search only there | no search on random graphs; "large on SNAP graphs" | `problem_rand-d3-1e6-1-c1/profile-001`: `forest_run` 2 %; but amazon0302 62 %, roadNet-PA 62 %, com-dblp 35 %, com-amazon 31 %, gowalla 26 % | keep; the SNAP part was too optimistic: their kernels are evidently large (2.7 will measure them) |
| min-degree greedy | search negligible on all synthetic families but grid | tri/chains/hardcard/rand profiles: `forest_run` 0-2 %; grid 63 % | keep; grid as predicted |
| static program without libc | about 3 ms less than the pool per run | the 16 instances of size 1e4: 2.3-4.7 ms against 4-24 ms for the best pool program | keep |
| AVX2 parser | 5-10 ms less on 1e6 inputs | hardcard-1e6: 34 and 31 ms in total, `parse_avx2` 48 % of the profile | keep; improved in 2.5 |
| prefetching list build, page offsets, layout, output | (parts of the above) | no separate figure in the records | keep |
| my prediction of the score | 12.2 ms geomean on 48 generated instances | 12.9 ms on the 48 real synthetic ones, 33.9 ms on the 10 SNAP graphs, 15.3 ms together; three runs of one instance differ by up to 2.6x (rand-d3-1e4-2: 1.7, 4.3, 4.3 ms) | the generated instances are a fair stand-in; differences under 5 % cannot be read from one evaluation |

## 4. Overfitting check

- No instance names, sizes or answers; no threshold fitted to an instance. New decisions depend
  on sizes only: arrays under 2 MB are faulted in at once, larger ones get 2 MB pages; the
  fetch-ahead code runs when records plus lists exceed 768 KB (they then do not fit the
  second-level cache).
- New constants: rescue depth 3 and budget 48, chosen on the table in 2.2 as the shallowest
  setting that removes a good part of the augmentations for about 2 ms per million edges; grids
  of three densities, clique rings, random, road-like and preferential-attachment graphs were
  looked at, and the graphs where it loses are in the table there. Queue look-ahead distances
  16/12/8/4/2.
- 2.8 is fitted to the processor (code layout), not to any input.
- The statistics line reports what the program measured; nothing reads it back.
- The SNAP graphs are public, but the evaluated copies are withheld on purpose; I did not
  fetch them and tuned nothing on them. What I know of them is what round 1's records show.
- Removed: everything listed in 2.6.

## 5. Tests

All on the program as shipped (`src/` built in a clean copy with an empty environment, as the
evaluator does: `sh build.sh`, 4.8 s, both executables; the probe for the assembler option
succeeds there).

- **Core against a reference** (`tools/stress.cpp`): 1,945,000 random graphs (ten kinds, up to
  1500 vertices, started from the empty matching, a greedy, a random maximal or a near-maximum
  matching, or `ks_init`) against an independent O(n^3) Edmonds: no failure. 68,500 more under
  AddressSanitizer and UBSan: no failure. `ks_init`'s result is also checked to be a matching
  of the graph's edges and maximal. (The sanitizer run is what caught the bug of the removed
  early-return experiment.)
- **Parsers** (`tools/fuzz_parse.py`): 3,000 fuzzed files on the shipped source (12,000 more
  earlier in the round): the scalar, SSE2 and AVX2 parsers and a reader written to the
  checker's rules agree.
- **End to end with the evaluator's checker:** 3,120 small graphs of 26 kinds
  (`tools/e2e.sh`): 0 failures. 32 hand-written cases (`tools/corner.sh`, new): small graphs
  with known answers (odd cycles, blossoms with stems, Petersen, cliques, parallel edges,
  self-loops) and format quirks (CR LF, tabs, blank and comment lines, leading zeros, no final
  newline, ten-digit names): all right; 27 are judged by the checker, 5 by their exact output
  (N = 2147483647, which the checker cannot allocate; an M that is not the number of edge
  lines, which it refuses; two with N = 2,000,000,000, which it accepted once but needs
  gigabytes for). The 48 generated instances and 17 other graphs up to 4M edges: all accepted.
  Empty file, no `p` line, input from a pipe: end normally, right output.
- **Profiler path:** with `LD_PRELOAD` set the run hands over to `solver-dynamic`, writes the
  same output, and a profile is produced.
- **Times:** section 2.

## 6. Correctness

As in round 1; the argument is repeated with this round's changes marked.

1. *The graph.* `solver.cpp` reads edge lines by the checker's rules (`slow_line`,
   `parse_avx2`, `parse_sse2`; unchanged except 2.5, covered by the fuzz test), drops
   self-loops and edges with an endpoint outside 1..N, keeps parallel edges, renumbers sparse
   names and maps them back in `write_output`.
2. *Phase 1 of `ks_init` is exact.* A vertex with exactly one alive neighbour is matched with
   it; a vertex whose degree reaches 0 is left unmatched. Each step preserves the size of a
   maximum matching of the remaining graph plus the matches made, so maximum(G) = (matches of
   phase 1) + maximum(K), K induced by the vertices alive at the end of the phase. *New:* the
   order of the steps is now first-in first-out; the argument does not depend on the order.
   The fetch-ahead code only reads (list entries and the zero padding behind the lists are
   valid vertex numbers, and record 0 exists).
3. *Phase 2 produces a matching of K.* It matches alive vertices with alive neighbours. *New:*
   `ks_rescue` changes the matching only along a path u - a1 = b1 - ... - x in which u is
   unmatched, x is alive (unmatched), every a_i = b_i is a matching edge between kernel
   vertices (vertices matched in phase 1 carry the label `L_ODD` and are skipped), consecutive
   vertices are adjacent, and no vertex occurs twice (checked against the path); flipping it
   gives a matching of K with one more edge. What phase 2 returns affects the time, not the
   answer.
4. *`forest_run` returns a maximum matching of K* (unchanged from round 1): it keeps a
   matching; it stops with at most one free vertex of K that has edges, or with an empty queue
   and no blocked vertex, when no edge joins an even vertex to an unlabelled vertex of K, to an
   even vertex of another tree, or to an even vertex of another blossom of its tree; then the
   odd vertices A and the blossoms give deficiency (blossoms) - |A| = free vertices, and by the
   Tutte-Berge formula the matching is maximum in K.
5. *The union is written* (`write_output`).

2.4, 2.7 and 2.8 change no result: memory advice whose failure is ignored, a line on stderr,
and where the compiler puts the code (the shipped build writes byte for byte the output of
the build before 2.8 on the instance I compared).

The stress test checks 2-4 against an independent implementation, the end-to-end tests 1-5
with the evaluator's checker.

## For later rounds

- The search stage is where the large instances spend their time, and neither fewer
  augmentations (2.2) nor earlier reuse of blocked vertices (2.6) reduces it much: what counts
  is the forest that proves the result and the trees killed by late augmentations. Worth
  trying: an exact degree-2 reduction of the kernel (contract a degree-2 vertex with its two
  neighbours, as in the kernelization rules of Koana et al.) so that the forest is smaller,
  if round 2's statistics show many degree-2 kernel vertices on the SNAP graphs; or a search
  that does not rebuild what it kills.
- Measure with the builds taking turns (`bench.py --alt`, `hot.py`, `phases.py`): a build
  measured alone can land in a fast or a slow spell of the machine and be off by 10 %; that is
  probably how the cliques figure of 2.6 went wrong the first time. The tools are in
  `tools/` (kept across rounds; the temp folder is not): `mkdata.sh` and `mkdata2.sh` rebuild
  the 48 + 17 graphs used here, `stress.cpp`, `fuzz_parse.py`, `e2e.sh` and `corner.sh` are the
  tests of section 5.
- Code layout (2.8): two builds whose sources differ only in code that never runs can differ
  by several per cent in a stage. With the stages as aligned functions a change in one no
  longer moves the others; the loops that are still inside `run` (counting, list building)
  are not protected. When a stage gets slower for no visible reason, compare the placement
  first.
- Branchless updates that go through a counter in memory are slower than a predictable
  branch (2.3); check the disassembly when a loop gets slower for no visible reason.
