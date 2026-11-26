# Round 4: why the search stage swings, two other searches that lost, and four small changes

Times that are not from the records are my own, on this machine (all cores about 85 % busy
with other work during this round, as during round 3's evaluation), on generated graphs
(`tools/gen.cpp`, `mkdata.sh`, `mkdata2.sh`; the real instances are not readable). "hot": full
clock, the smallest of 5-11 runs, builds taking turns (`tools/hot.py`, `tools/cmp2.sh` for
stages). Counters (scans, kills, rounds) are exact and do not depend on the machine.

## 1. Starting point

Round 3's program (`rounds/03/harness`, 13.7 ms; round 2: 13.4). The round is an
**experiment on the search stage** with an improvement as its result. Round 3's records
showed the search stage doing 2.4 times the work on amazon0302 after a change that had
nothing to do with it (below). The hypotheses:

- H1: the multi-tree search wastes most of its work on killing and regrowing trees; searching
  from one root at a time, depth first with look-ahead, as the fastest published codes do,
  avoids that. **False**: 3 to 40 times slower on grids and clustered graphs (2.5).
- H2: a dead tree need not be regrown: the subtrees hanging off the augmenting path are still
  valid and can be re-attached whole. **True and useless**: only a tenth of the vertices can
  be kept (2.6).
- H3: the swings come from the last few augmentations, and nothing local removes them; but the
  order of the greedy's lists should be chosen per kind of kernel, and the stage has some fat
  in how it revives and how it asks for blossoms. **Kept** (2.1-2.4).

### What round 3's records showed

- **The evaluation ran on a busy machine.** Wall-clock time over CPU time was 1.29 on the 1e6
  instances (1.07 in round 2), and my stage times, which are read from the clock, are longer
  than the CPU time of the run (snap-amazon0302: stages 199 ms, CPU 159 ms, wall 202 ms). The
  1e6 group took 60.0 -> 67.0 ms with every stage slower, also those I had not touched
  (chains-long-1e6-2: greedy 19.7 -> 49.4 ms, no search at all). The busy machine also kept
  the cores warm: the 1e5 group took 9.48 -> 8.28 ms of CPU while its stages took 7.82 -> 8.04,
  so what shrank was the start of the process. Round 3 against round 2 is therefore readable
  only in the counters and in a few stages.
- **Round 2's luck on hardcard is gone**, as round 3's notes warned: 4.44 -> 7.02 ms for the
  family (1.08 -> 2.47 ms for hardcard-1e4-1), +4.8 % on the score by itself.
- **The queue order of round 3 did what it promised on grids and something else on clustered
  graphs** (run c1, round 2 -> round 3, same number of roots within 1 %):

| instance | stranded | augmentations | scans | vertices killed | blossoms | rounds |
|---|---|---|---|---|---|---|
| grid-d3-1e6-1 | 9027 -> 6328 | 1890 -> 1263 | 650k -> 632k | 894k -> 840k | 0 | 6 -> 6 |
| snap-roadNet-PA | 11573 -> 10318 | 2727 -> 2322 | 1260k -> 1165k | 1156k -> 1043k | 312k -> 286k | 5 -> 5 |
| snap-amazon0302 | 3140 -> 3070 | 660 -> 664 | 158k -> 385k | 337k -> 582k | 68k -> 165k | 3 -> 4 |
| snap-com-dblp | 10476 -> 10503 | 307 -> 326 | 93k -> 127k | 82k -> 126k | 38k -> 52k | 5 -> 6 |
| snap-loc-gowalla | 1846 -> 1840 | 90 -> 96 | 32k -> 55k | 28k -> 58k | 9.6k -> 16.6k | 4 -> 6 |
| snap-email-Enron | 971 -> 964 | 29 -> 31 | 13.0k -> 16.1k | 9.2k -> 12.1k | 5.0k -> 6.1k | 4 -> 4 |
| snap-com-amazon | 13330 -> 13288 | 503 -> 508 | 142k -> 138k | 129k -> 127k | 37k -> 36k | 7 -> 6 |

  amazon0302 went from 78 to 158 ms; its profile
  (`rounds/03/evaluation/problem_snap-amazon0302-c1/profile-001/profile.txt`) has `forest_run`
  at 64 % with `forest_revive` 15.5 % and `uf_find` 10 % of the run.

### Where the swing comes from

I built a stand-in that shows the same thing (`gen amzc2.6 900000 3 0`: small near-cliques
with links between them): 204k scans in 3 rounds with the stacks of round 2, 473k in 4 with
the queues of round 3; other seeds of the same family need 62k to 382k scans with either
order. Per round of the search (queues):

| graph | round | scans | augmentations | vertices killed |
|---|---:|---:|---:|---:|
| generated grid 1e6 | 0 | 211k | 968 | 225k |
| | 1 | +109k | +196 | +218k |
| | 2 to 5 | +283k | +96 | +360k |
| amzc2.6, seed 3 | 0 | 188k | 943 | 145k |
| | 1 | +15k | +2 | +254k |
| | 2 | +266k | +6 | +44k |
| | 3 | +4k | +1 | +317k |

The first round finds 77 % and 99 % of the augmentations for 35 % and 40 % of the scans. The
rest is
a tail: by then two trees hold most of the kernel; when they meet, both die, and whatever
still has a living neighbour is grown again (round 2 of the stand-in: 266k scans to find six
augmentations). Whether there are one or three such events is decided by details of the start
matching, which is why two orders of equal quality differ by a factor of two on one graph and
not at all on the next.

## 2. Changes

### In the submitted program

**2.1 The order of the degree-2 and degree-3 lists is chosen by the kernel** (`core.h`:
`ks_init`, `fifo`). First in, first out if fewer than a third of the kernel's vertices have
degree 4 or more, last in, first out otherwise. *Source:* rounds 2 and 3. *Evidence:* the
table above (queues: a third fewer stranded vertices and augmentations on grid-d3 and 15 %
fewer on roadNet-PA, both kernels with 25-28 % of such vertices; stacks: less search work on
five of the six other SNAP graphs, whose kernels have 42-95 %); generated: grid 1e6 search
36.0 -> 32.7 ms, triangular grid 79.9 -> 64.3 against round 2; amzc2.6 seed 3 search 53.1 ->
22.0 ms against round 3. On the low-degree side the effect is systematic (every grid and
triangular grid I tried). On the other side it is not: there the order does not change the
number of stranded vertices, only which tail the search runs into, so "stacks" is the order
that happened to be better on most of the scored graphs and on none of my stand-ins worse
on average; it is a tie-break, not a finding. *Expected effect:* amazon0302 back to about
80 ms from 158; com-dblp and gowalla -10 %; grids and roadNet-PA as in round 3.

**2.2 Revival from the smaller side** (`core.h`: `forest_revive`, `Core::nLab`,
`FOREST_SIDE`). When the queue runs empty, every vertex of the trees that died asked its
neighbours for an even vertex to hang on. In the tail that is the wrong side: after the last
augmentation of the stand-in 317k dead vertices ask, and two find something. If the dead
outnumber the labelled living vertices by more than 16 to 1, the even vertices of the living
trees are put back on the queue and scanned once more instead, which grows them onto
whatever is unlabelled next to them. *Source:* own analysis of the per-round counts and of
the 15.5 % that `forest_revive` took on amazon0302. *Evidence:* search stage of three more
seeds of the stand-in, never / factor 16: 22.4 / 19.6, 36.3 / 25.1, 7.4 / 7.4 ms; clique rings
and grids: the rule does not trigger. With a factor of 2 it triggered on the ring of
5-cliques and cost 17 %, a scan being several times dearer than the question it replaces.
*Expected effect:* up to 10 % on amazon0302 in a bad trajectory; nothing elsewhere.

**2.3 The union-find links of the blossoms in an array of their own** (`core.h`: `Core::uf`,
`uf_find`, `forest_shrink`; `BRec` is now the bridge alone; `solver.cpp`: `Layout`). A scan
asks for the blossom of every even neighbour; the link lay in a 16-byte record, 4 MB for
amazon0302, and is now 4 bytes per vertex. *Source:* the profile above (`uf_find` 10 %).
*Evidence:* with 2.2 and 2.4, search stage against round 2 with the same list order: amzc2.6
26.4 -> 22.0 ms, amzc3.43 21.5 -> 19.5, another seed 29.0 -> 19.6. *Expected effect:* 10-20 %
of the search stage where blossoms are many (amazon0302, com-dblp, com-amazon, roadNet-PA).

**2.4 No look for roots when there is at most one** (`core.h`: `forest_run`, `Core::nGuard`).
The free vertices of the kernel are exactly the stranded ones that were not rescued, so the
greedy's counters tell how many there are; with 0 or 1 the search returns without its pass
over all vertices. *Evidence:* the stress test compares the count with a direct one after
every greedy (801,260 graphs, no difference); the stage is 0.2-1.0 ms on the generated
1e6 instances without roots (1 ms on a 1M cycle) and now 0. *Expected effect:* 0.5-1 % on the
30 instances of chains, triangles, hardcard and rand-d8.

**Together**, hot, 48 generated instances, 11 runs each in turn: geomean of the smallest
times 5.268 (round 3) -> 5.233 ms (-0.7 %), of the medians 6.922 -> 6.739 (-2.7 %); against
round 2: -3.7 % and -2.3 %. 28 other graphs: 74.4 -> 74.3 ms against round 3, 76.6 against
round 2; the clustered stand-in 88.3 -> 54.0 ms. In an evaluation on a quiet machine I expect
about 12.8 ms; against round 3's 13.7 the SNAP group should be 15-20 % faster and the rest
within the weather.

### Built, measured, and left out

**2.5 One root at a time, depth first** (`tools/experiments/dfs-round4/`: `dfs_run`).
Edmonds' algorithm as the textbook has it and as the sequential codes compared by Koana et
al. (2018) run it: the free vertices in turn, one tree, depth first with a look-ahead for a
free neighbour, labels taken back after an augmentation, Hungarian trees left in place.
Correct by the checker. Search stage, hot, multi-tree / this: grid 1e6 35 / 162 ms, grid 1e5
2.5 / 25, grid of density 3.5 29 / 776, triangular grid of degree 3 88 / 3305, amzc2.6
54 / 329, amzc3.43 22 / 141, rand-d3 1e6 3.2 / 9.4; only on clique rings it is level
(183 / 134, 15.5 / 15.9). A successful search labels 5,000 to 8,000 vertices before it finds
a free vertex next to an even one, and the next root repeats it: in a nearly bipartite region
the roots on one side cannot use each other, and the multi-tree search lets them share the
exploration. Closed.

**2.6 Dead trees keep the labels of their hanging subtrees**
(`tools/experiments/keep-round4/`). After an augmentation only the path and the blossoms it
passes are invalid; a subtree hanging off it lacks nothing but a parent. A dead odd vertex
with an even neighbour in a living tree got that neighbour as parent and kept everything
below it, blossoms included (and the two kinds of even vertices whose scans this leaves
incomplete were scanned again). Correct: 23,300 stress graphs. But what can be kept is 13 %
of the killed vertices on the grid, 10 % on amzc2.6, 2.5 % on the triangular grid, 0.2 % on
5-cliques: an odd vertex of degree 3 has one neighbour besides parent and mate, and that one
is usually dead as well. Times within noise. Closed.

**2.7 A second look-ahead in the search queue** (records and mates of the neighbours of the
vertex two places ahead): -4 % to +9 %. Not kept.

## 3. Earlier changes (round 3), against the records

| change of round 3 | expected | measured | verdict |
|---|---|---|---|
| 2.1 lists in the edge array | 1-3 ms on 1e6 and SNAP | resident memory, geomean over the group: 1e6 46.5 -> 41.1 MB, SNAP 26.6 -> 23.3; largest 117.6 -> 98.3 (`index.md`); times unreadable (busy machine) | keep |
| 2.2 one region from the "p" line | 1e5 group -4 to -7 % | the fill stage, where the adjacency array is first touched: 1e5 group 1.20 -> 0.82 ms, 1e4 group 0.13 -> 0.08 ms, although parse got 15 % slower in the same runs; group CPU 9.48 -> 8.28 ms, most of it warm cores | keep |
| 2.3 queues for degrees 2 and 3 | grid-d3 -3 to -8 %, SNAP unknown | the table in section 1: as expected on grid-d3 and roadNet-PA, 2.4 times the search work on amazon0302 | changed (2.1) |
| statistics line | (information) | made this round's analysis possible | keep |
| warning about hardcard | +6 % if they run cold | they did: family 4.44 -> 7.02 ms | - |

## 4. Overfitting check

- No instance names, sizes or answers. The one new decision from the input (2.1) uses the
  share of kernel vertices of degree 4 or more, with the cut at one third: the scored kernels
  lie at 0-28 % (chains, triangles, rand-d3, grid, roadNet-PA) and at 42-100 %. I say in 2.1
  what part of that rule is systematic and what part is a tie-break taken from the records;
  a grid of density 3.5 (57 %) gets stacks and would be 15 % faster with queues.
- `FOREST_SIDE` = 16 was set on generated graphs (clique rings must not trigger it).
- The SNAP graphs were not fetched.
- Removed: everything in 2.5-2.7.

## 5. Tests

On the program as submitted (`src/` built in a clean copy with an empty environment; its
code is byte-identical to the binaries tested):

- **Core against a reference** (`tools/stress.cpp`): 1,945,000 random graphs against an
  independent O(n^3) Edmonds, 68,500 more under AddressSanitizer and UBSan: no failure. The
  test now also checks, after every greedy, that the number of free kernel vertices is what
  2.4 computes.
- **Parsers** (`tools/fuzz_parse.py`): 3,000 fuzzed files, all three agree with the reference
  reader (unchanged code).
- **End to end with the evaluator's checker:** 3,120 small graphs of 26 kinds, 32 hand-written
  cases, 76 generated graphs up to 4M edges: all accepted. Empty file, no "p" line, input from
  a pipe: right output.
- **Profiler path:** with `LD_PRELOAD` the run hands over to `solver-dynamic`, same output, a
  profile is written.

## 6. Correctness

1. *The graph* (`solver.cpp`: `slow_line`, `parse_avx2`, `parse_sse2`, `run`): as in round 3.
   The new array `uf` is laid out with the others and needs no initial content (an entry is
   read only for a vertex with the flag F_BLOS, which is set together with it).
2. *Phase 1 of `ks_init` is exact* (degree-1 rule): maximum(G) = matches of phase 1 +
   maximum(K), K the kernel.
3. *Phase 2 produces a matching of K*; the order of its lists (2.1) only decides which.
   When it ends no vertex is alive, so a kernel vertex is matched, or it is unmatched with
   degree 0; the latter are counted when their degree reaches 0 (`nStranded`), less those
   that `ks_rescue` matched afterwards (`nRescued`; a rescue never unmatches a vertex), plus
   those dropped by the two guards (`nGuard`, never seen). That is the number 2.4 uses; with
   at most one free vertex there is no augmenting path.
4. *`forest_run` returns a maximum matching of K*: it stops with at most one free vertex, or
   with an empty queue and no dead vertex. *New (2.2):* at that point either every dead
   vertex was unlabelled and asked for an even neighbour (as before), or every even vertex of
   every living tree was scanned again after the dead were unlabelled. A scan of an even
   vertex grows it onto each unlabelled neighbour and handles each even one, and scanning a
   vertex twice does nothing the first scan would not have done, so in both cases no even
   vertex is left with an unlabelled neighbour: the forest is Hungarian and the matching
   maximum (Tutte-Berge). The roots of the living trees are found as the initial roots that
   are still unmatched (a tree dies exactly when its root is matched). *2.3* is the same
   union-find in another place.
5. *The union is written* (`write_output`).

## For later rounds

- The search stage's cost on clustered graphs is the tail (section 1), and it is a property
  of growing all trees at once and killing whole trees; the two obvious ways around it are
  measured and closed (2.5, 2.6). What is left to try there: keep the number of rounds down
  (an augmentation between two giant trees found in the same round as the previous one costs
  nothing extra), or settle the last few free vertices by a search that does not need the
  forest.
- One evaluation cannot show less than 10 % on the 1e6 group when the machine is busy; the
  counters in the statistics line can. Compare those first.
- Still open from round 3: folding needs to be three times cheaper; V and B are touched at
  random by small searches; the parser is the dearest stage at the start of a run.
