# Round 3: what the cold clock costs, three large experiments that did not pay, and a leaner memory layout

Times that are not from the records are my own, on this machine, on graphs I generated in the
shape of the evaluated families (`tools/gen.cpp`, `mkdata.sh`, `mkdata2.sh`; the real
instances are not readable). "launcher": CPU time through the evaluator's
`runner/launch_timed.py`, pinned (`tools/bench.py --alt`, `tools/coldstage.py`); "hot": a busy
loop brings the core to full clock first (`tools/hot.py` whole runs, `tools/phases.py` and
`tools/cmp2.sh` stages); the builds compared take turns run by run. During the second half of
the round every core of the machine was about 85 % busy with other work, so the later figures
are the smallest (and the median) of many runs and are less sharp than those of round 2.

## 1. Starting point

Round 2's program (`rounds/02/harness`, 13.4 ms). The round was planned as an **experiment**:
round 2's statistics line was meant to tell whether an exact degree-2 reduction is worth
building, and it said yes (below). I built it, and two more redesigns that the records
suggested; all three were measured and **none is in the submitted program**. What is submitted
is round 2's program with three smaller changes that came out of the same measurements. The
hypotheses, and what became of them:

- H1: on kernels where the greedy fails, folding degree-2 vertices leaves a kernel several
  times smaller, and searching that is much cheaper. **True, and still not faster**: the
  reduction costs what the search saves (2.4).
- H2: the first 20 ms of a run are slow, so memory should be faulted in first, where the clock
  does not matter. **False**: 6 % slower (2.5).
- H3: building the adjacency structure while parsing saves the edge array and two passes
  (19 % of the score). **False under a cold start**: it moves instructions to where they are
  most expensive (2.6).
- H4 (kept): a run pays 0.2-0.4 ms for every 2 MB page it touches and 2.5-3.7 us for every
  4 KB page; round 2 touched more of both than it needed. **Confirmed** (2.1, 2.2).

### What round 2's records showed

**The clock.** `rounds/02/evaluation/problem_*/solver-001/stderr.txt` gives the time of every
stage of every run. Parsing a million lines took 14.6-16.5 ms there (chains-long-1e6-1,
grid-d3-1e6-1, rand-d3-1e6-1) against 4.9 ms at full clock, the stages after it less and less
more. A probe that times a fixed piece of computation again and again (`tools/probe/ramp.c`,
under the launcher) shows the staircase: the core runs at a quarter of its speed for the first
11 ms of a run (3.8-4.0 times slower than at the end), then 2.5-2.7 times slower until 22 ms,
1.7 until 32 ms, 1.13 until 43 ms. (`intel_pstate`, governor powersave, hardware-managed
states; the launcher moves to the run's core just before it starts the program, so the core
is usually idle before.) So a run that computes for more than 43 ms pays about 20 ms for the
start, and a 1e4 or 1e5 instance runs entirely at 1 to 1.5 GHz. When the core happens to be
warm the same run is 2.5 times faster: all three runs of `hardcard-1e4-1` took 1.0-1.1 ms in
round 2 against 2.7 ms in round 1 (its stages together: 0.25 ms).

**Where the score goes.** Averaged over the 174 runs of round 2, the share of a run's CPU time:

| size | runs | outside the stages | map | parse | count | fill | greedy | search | write |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 1e4 | 48 | 60.9 % | 1.9 | 6.9 | 2.6 | 5.2 | 10.7 | 3.8 | 7.9 |
| 1e5 | 48 | 18.5 % | 2.3 | 17.0 | 6.8 | 13.2 | 29.4 | 5.7 | 9.1 |
| 1e6 | 48 | 4.3 % | 3.9 | 23.9 | 10.9 | 18.4 | 28.9 | 8.6 | 5.8 |
| SNAP | 30 | 14.5 % | 2.7 | 16.6 | 6.1 | 12.8 | 22.1 | 24.0 | 4.1 |
| all | 174 | 25.6 % | 2.7 | 16.1 | 6.7 | 12.4 | 22.9 | 9.1 | 7.0 |

"Outside" is the start and the end of the process. An empty static program costs 1.51 ms
under the launcher (cold; median of 41), this solver on a two-line file 1.62 ms: of the 2.1-2.6
ms of a 1e4 instance, 1.5 ms is the launcher's own fork and exec, which no program can change.

**The SNAP kernels** (run c1 of each):

| graph | n | kernel after the degree-1 rule | of it degree 2 / 3 / 4+ | stranded | rescued | roots | augmentations | blossoms | search ms (of total) |
|---|---:|---:|---|---:|---:|---:|---:|---:|---|
| roadNet-PA | 1,088,092 | 561,227 | 27 / 47 / 25 % | 11,573 | 4,182 | 7,391 | 2,727 | 312,195 | 165 (250) |
| amazon0302 | 262,111 | 248,509 | 2 / 3 / 95 % | 3,140 | 1,791 | 1,349 | 660 | 67,675 | 42 (94) |
| com-amazon | 334,863 | 169,026 | 22 / 21 / 56 % | 13,330 | 2,032 | 11,298 | 503 | 37,336 | 20 (75) |
| com-dblp | 317,080 | 143,132 | 29 / 20 / 51 % | 10,476 | 1,720 | 8,756 | 307 | 37,858 | 18 (79) |
| web-NotreDame | 325,729 | 99,557 | 17 / 15 / 68 % | 27,870 | 323 | 27,547 | 193 | 14,106 | 5.6 (56) |
| loc-gowalla | 196,591 | 31,780 | 38 / 21 / 42 % | 1,846 | 342 | 1,504 | 90 | 9,591 | 5.5 (45) |
| email-Enron | 36,692 | 14,296 | 25 / 26 / 49 % | 971 | 157 | 814 | 29 | 5,013 | 2.7 (10) |
| ca-HepPh | 12,008 | 7,082 | 21 / 14 / 65 % | 246 | 68 | 178 | 6 | 3,301 | 3.4 (12) |
| ca-GrQc | 5,242 | 2,168 | 36 / 21 / 44 % | 195 | 19 | 176 | 1 | 487 | 0.2 (0.9) |
| p2p-Gnutella08 | 6,301 | 8 | | 0 | | 0 | 0 | 0 | 0.1 (1.8) |

Most roots stay unmatched (com-amazon: 11,298 roots, 503 augmentations): on these graphs the
search stage mostly proves that nothing more can be done. And on every graph but amazon0302 a
fifth to a third of the kernel has degree 2: the case for H1.

## 2. Changes

### In the submitted program

**2.1 The lists live in the edge array** (`solver.cpp`: `run`, "The lists..."; `core.h`:
`Core::ksl`). The nine work lists of the two matching stages (the queue of degree-1 vertices,
the lists for degrees 2 and 3, the stranded and the waiting vertices, the search's queue, its
list of blocked vertices, path buffer and stack) are written front to back and need no
initial content. They had a region of their own with n entries each, so each one that was
begun had a 2 MB page cleared for it, and a search that touched a few vertices cleared pages
for its queue, list and stack. Now they are laid into the edge array E, which is already
there and is free from the moment the adjacency lists are filled until the answer is written;
what does not fit gets a region with 4 KB pages that come as they are touched. *Source:* own
measurement: a 2 MB page costs 215 us to fault in at full clock and 433 us at the start of a
run (`tools/probe/ramp.c`, mode 1: 96 and 48 MB in 10 ms), a 4 KB page 0.78 and 2.5 us.
*Evidence:* resident memory (`tools/rss.py`): grid 1e6 71.0 -> 52.5 MB, rand-d3 1e6 75.0 -> 61.3,
ring of 5-cliques 63 -> 51; search stage of rand-d3 1e6 (13 roots) hot 4.2 -> 3.2 ms.
*Expected effect:* 1-3 ms on the 1e6 instances and the larger SNAP graphs (2-4 %).

**2.2 One region, planned from the "p" line** (`solver.cpp`: `Layout`, `layout_of`, the plan
in `run`). R, the adjacency array, st, M, V, B and E were three mappings made as their sizes
became known; each large one had its own partly used last 2 MB page, and for a 1e5 instance
E and R were below 2 MB each and were faulted in page by page (195 + 69 pages for
chains-long-1e5: 0.66 ms at the start of a run, of 9.5). The "p" line gives all sizes before
parsing, so one region is laid out for everything; it gets 2 MB pages if what is expected to
be used reaches 2 MB, else the part that is certainly used is faulted in with two calls. If
the file turns out not to match its "p" line (other node count after renumbering, more edge
lines than declared, a second "p" line) the arrays are mapped separately as before. The "p"
line is also found behind leading comment lines now. *Evidence:* minor page faults of a 1e5
run 607-622 -> 292-305. *Expected effect:* 4-7 % on the sixteen 1e5 instances under a cold
start (which I could not reproduce at the end of the round, the machine being busy: hot, the
1e5 group gains 2.3 %); 0.5 % on the larger ones; nothing at 1e4.

**2.3 The lists for degrees 2 and 3 are queues, not stacks** (`core.h`: `ks_init`, `h2`,
`h3`). Found while testing something else (2.7): served first in, first out, the vertices
whose degree just dropped are handled in the order in which that happened instead of one
branch to its end. *Evidence:* generated grid 1e6: stranded 8,976 -> 6,255, roots 4,422 ->
3,096, augmentations 1,923 -> 1,260, search stage hot 34.9 -> 33.0 ms; and, from the pass in
which it was found: the second grid 41.2 -> 36.7 ms; grid 1e5: roots 464 -> 324, search 2.79 ->
2.33 ms; triangular grid: 80 -> 66 ms; grid of density 3.5: roots 1,421 -> 175, search 36.8 ->
29.6 ms. Nothing changes on chains,
tri-three, rand-d8; rings of triangles and 4-cliques: greedy 22 % and 15 % faster. Worse:
tri-one with 3M edges, shuffled: greedy 215 -> 229 ms (at 1M: within 3 %); the ring of
5-cliques, whose search time jumps by 40 % either way from one seed to the next. *Expected
effect:* 3-8 % on `grid-d3-*`; unknown sign on the SNAP graphs, where round 3's statistics
will show the strands.

**Together**, round 2 -> now, hot, 48 instances, 31 runs each in turn: geomean of the smallest
times 5.200 -> 5.154 ms (-0.9 %), of the medians 7.043 -> 6.862 (-2.6 %); 1e6 group -2.0 % /
-3.7 %, 1e5 -2.3 % / -3.1 %, 1e4 +1.7 % / -0.9 % (the +1.7 % is two hardcard minima, 0.84 -> 1.00
and 0.83 -> 0.93 ms; a launcher pass of 61 runs gives 0.872 against 0.871, medians 1.36 and
1.39, and the stages are equal to 0.01 ms). 21 other graphs: 95.0 -> 90.2 ms (-5 %). In the
evaluation I expect about 3 % (13.4 -> 13.0 ms). One warning for reading it: round 2's 13.4 ms
contains luck. Its six hardcard instances of 1e4 and 1e5 ran on a warm core (2.3-2.7 ms ->
1.0-1.1 and 6.3-8.2 -> 2.6); that alone is 6 of the 12 % by which round 2 beat round 1. If they
run cold in round 3, the figure rises by 6 % for no reason in the program.

### Built, measured, and left out

**2.4 Folding: the degree-2 rule, an exact kernel K2, lifting** (source kept in
`tools/experiments/fold-round3/`, notes in `tools/experiments/README.md`). *Source:* the
degree-2 rule of Karp and Sipser as used by Koana, Korenwein, Nichterlein, Niedermeier and
Zschoche, "Data Reduction for Maximum Matching on Real-World Graphs: Theory and Experiments"
(2018; `papers-matching/koana-et-al-2018`), who report that it removes 72 % of vertices and
edges on average on 44 SNAP graphs; the implementation (union-find without path compression,
lazy lists, lifting in reverse with a side test on the union-find links) is my own. The greedy
is watched over its first matches: on grid-like graphs it strands 1-6 % of them from the
start, on random graphs, chains and triangles none, so the decision to fold costs nothing.
*What it showed:* K2 is 3 times smaller than the kernel on grid-d3, 7-10 times on grids and
triangular grids of the density of roadNet-PA; round 2's own greedy and search need 15.9 ms
on K2 of the grid against 61.9 ms on the grid. But folding 163,000 vertices takes 24.9 ms,
writing K2 out 18.2, lifting 5.7: 74 ms in all against 61. Launcher: grid-d3 1e4 3.9 -> 4.9
ms, 1e5 15.5 -> 21.6, 1e6 98 -> 107; triangular grid of degree 3 (210k blossoms in its search)
136 -> 106, the only clear win; a shuffled one 211 -> 250. Not submitted: on the six grid
instances it would lose, and whether roadNet-PA's 165 ms search (three times the blossoms of
my stand-in) would repay it I cannot test. The target for a version worth shipping is 15 ms
per million edges for fold, build and lift, instead of 49.

**2.5 Faulting everything in first.** With the sizes known from the "p" line, all arrays were
populated before parsing, so that clearing pages would fill the slow start. Launcher, sixteen
1e6 instances: geomean 48.0 -> 50.9 ms (+6 %), slower on 15 of them. Two reasons: clearing a
2 MB page is itself twice as slow at the start (433 against 215 us), and a page that is
cleared long before its use has left the cache again. Dropped.

**2.6 Adjacency built while parsing** (`tools/experiments/ia-round3/`). Per vertex one
32-byte record (7 neighbours, an overflow list for more) or a 16-byte one (degree and 3
neighbours), filled by the parser chunk by chunk with the targets fetched ahead; no edge
array, no counting and no filling pass. Hot it saves 10-19 % of the way from input to graph
on sparse graphs. Under the launcher, old / 32 / 16-byte, ms: rand-d3 1e6 33-42 / 33 / 33,
grid-d3 1e6 24.9 / 24.5 / 26.2, chains-long 1e6 18-24 / 19 / 27, tri-one 1e6 shuffled 37.8 /
30.4 / 29.5, rand-d8 28.7 / 29.7 / 35.8. It wins only where the old passes were waiting for
memory; elsewhere it moves their instructions from the 2 GHz part of the run into the 1 GHz
part. Not pursued (it would also mean rewriting every loop over neighbours).

**2.7 Smaller experiments on the greedy.** A second cursor that fetches the lists and
neighbour records of the vertices the greedy will pick 8 picks later: greedy 0.3-7.5 %
*slower* on the eight graphs tried (tri-one 1e6 shuffled 29.5 -> 30.4 ms, natural 8.5 -> 9.2):
the cursor is not where the cache misses are. Several picks in a row before the cascades are
followed, so that the cascades interleave, with 8 and 16 picks: no change (tri-one 29.5,
29.8, 30.1 ms; tri-three 20.6, 21.4, 21.2); with 32 picks and queues the search of tri-three
took 67 ms instead of 0.5. Both removed.
The queues of 2.3 came out of this.

**2.8 Considered and not done: waking the clock.** The kernel raises the clock at once when a
task comes back from waiting for the disk (`hwp_dynamic_boost` is 1 here). A program could
provoke that with reads it does not need. I left it alone: it would lower the measured time
without making anything faster, like the O_DIRECT output of round 2.

## 3. Earlier changes (round 2), against `rounds/index.md` and round 2's statistics

| change of round 2 | expected | measured (round 1 -> round 2, geomean of the three runs) | verdict |
|---|---|---|---|
| 2.1 queue and fetch-ahead for the degree-1 rule | rand-d3 -10 to -18 %, SNAP -5 to -25 % | rand-d3 family 18.2 -> 14.2 ms (-22 %; 1e6: 92.4 -> 82.1, 94.2 -> 86.9); SNAP 33.9 -> 28.4 (-16 %: amazon0302 -29 %, com-dblp -21 %, gowalla -17 %, com-amazon -13 %, roadNet-PA -2 %, NotreDame +4 %) | keep |
| 2.2 rescue of stranded vertices | 0 to -5 % on grid-d3-1e6 | grid-d3 24.1 -> 23.2 ms (-4 %); about half the stranded are rescued (grid-d3-1e6-1: 4,677 of 9,027; roadNet-PA 4,182 of 11,573; com-amazon 2,032 of 13,330), and the search is still 65-78 ms on the grids | keep; small, as expected |
| 2.3 explicit branch in the degree update | (a fix) | no stage times in round 1 to compare with | keep |
| 2.4 populate small arrays in one call | 1e4 instances -1 to -4 % | 1e4 group 3.08 -> 2.63 ms (-15 %), without the lucky hardcard runs about -5 % | keep; extended in 2.2 |
| 2.5 parser | -1 to -2 % | not separable | keep |
| 2.7 statistics line | (information) | it found the cold clock, the stage shares and the SNAP kernels (section 1) | keep one more round: it now also says whether the plan held |
| 2.8 stage functions, branch alignment | -1 to -2.5 % from 1e5 up | 1e6 group 61.0 -> 60.0 ms, 1e5 11.5 -> 9.5 with all changes together | keep |
| my prediction | 13.4 from 15.3 would have been -4 to -7 % | -12 %, of which 6 points are warm-core runs of hardcard; tri-one +7 % and tri-three +12 % have no cause I can find in the stages (their 1e5 and 1e6 runs differ by up to 2.5x between the three runs of one round: tri-one-1e5-2 took 16.6, 16.5 and 6.7 ms) | one evaluation resolves about 5 % |

Round 1's changes stand as judged in round 2.

## 4. Overfitting check

- No instance names, sizes or answers; nothing reads back what the program printed.
- New decisions depend on sizes only: 2 MB pages when the planned region's used part reaches
  2 MB; lists into E while they fit.
- The queue order (2.3) was chosen on generated grids, triangular grids and clique rings, with
  the graphs on which it loses named above. The SNAP graphs were not fetched; what I know of
  them is round 2's statistics.
- The three experiments are not in the program; the constants they would have needed (the 1 %
  strand rate, one kernel vertex in eight of degree 2, three quarters of the kernel) were
  never fitted to an evaluated instance.

## 5. Tests

On the program as submitted (`src/` built in a clean copy with an empty environment, as the
evaluator does; its code is byte-identical to the binaries tested):

- **Core against a reference** (`tools/stress.cpp`): 1,945,000 random graphs against an
  independent O(n^3) Edmonds, 68,500 more under AddressSanitizer and UBSan: no failure.
- **Parsers** (`tools/fuzz_parse.py`): 3,000 fuzzed files, the three parsers and the reference
  reader agree (the parsers are unchanged).
- **End to end with the evaluator's checker:** 3,120 small graphs of 26 kinds
  (`tools/e2e.sh`): 0 failures. 32 hand-written cases (`tools/corner.sh`): all right; they
  take both ways through the new layout (the plan holds; N too large for it; more edge lines
  than declared; the "p" line behind comments or blank lines; no "p" line). 69 generated
  graphs up to 4M edges: all accepted. Empty file, input from a pipe: right output.
- **Profiler path:** with `LD_PRELOAD` the run hands over to `solver-dynamic`, writes the same
  output, and a profile is produced.
- The folding experiment passed the checker on every graph it ran on, but was not
  stress-tested; it is not in the program.

## 6. Correctness

Unchanged from round 2 in substance.

1. *The graph.* `solver.cpp` reads edge lines by the checker's rules (`slow_line`,
   `parse_avx2`, `parse_sse2`), drops self-loops and edges with an endpoint outside 1..N, keeps
   parallel edges, renumbers sparse names and maps them back in `write_output`. *New:* where
   the arrays lie (`layout_of`, the plan in `run`) does not touch what is in them; the plan is
   used only if the node count after parsing is the declared one, no renumbering took place
   and there are no more edge lines than declared, so every array is at least as large as
   before. The lists are laid into the part of E that the parser wrote, after the last read of
   E by the filling pass and before `write_output` reuses E for the pairs.
2. *Phase 1 of `ks_init` is exact* (the degree-1 rule): maximum(G) = matches of phase 1 +
   maximum(K), K the kernel.
3. *Phase 2 produces a matching of K.* *New:* the order in which vertices of degree 2 and 3
   are taken (2.3) changes which matching, not that it is one; each list still receives a
   vertex at most once (degrees only fall), so the queues need n entries like the stacks did.
4. *`forest_run` returns a maximum matching of K:* it stops with at most one free vertex, or
   with a Hungarian forest (no edge from an even vertex to an unlabelled kernel vertex, to an
   even vertex of another tree or of another blossom of its tree), and then the matching is
   maximum by the Tutte-Berge formula.
5. *The union is written* (`write_output`).

The stress test checks 2-4 against an independent implementation, the end-to-end tests 1-5
with the evaluator's checker.

## For later rounds

- **The start of a run is the expensive part.** An instruction costs four times as much in the
  first 11 ms as after 43 ms. Moving work forward is a loss even if it removes a pass (2.5,
  2.6); what pays is removing instructions outright, above all in the parser (16 % of the
  score, all of it in the slowest part), and touching fewer pages.
- **Folding** works and reduces what it should; it needs to be three times cheaper
  (`tools/experiments/README.md` has the stage costs and two ideas). The decision rule (watch
  the greedy's first matches) is cheap and separates the families cleanly.
- **V and B** (16 bytes per vertex each) are touched at random places by a small search, which
  clears all their 2 MB pages: up to 2 ms on rand-d3 1e6. One 16-byte record for both, or
  search records indexed by kernel vertex, would save that.
- The search on rings of 5-cliques varies by 40 % with the start matching; nothing here
  explains it.
- Tools new this round: `kernel2.cpp` (exact reference for the degree-1/2 kernels),
  `coldstage.py` (stage times under the launcher), `probe/ramp.c` (clock ramp, page costs),
  `probe/floor.py` (launcher floor), `rss.py`, `cmp2.sh`, `run1.sh`; `gen.cpp` has `tgrid<D>`
  (triangular grid: planar with odd cycles, its kernel statistics at degree 2.83 are close to
  roadNet-PA's).
