# Round 5: inputs without order. A build that stays inside the cache, three experiments on the greedy and one on the build loops that lost

Times that are not from the records are my own, on this machine (load 15-20 on 24 cores during
this round, so the third-level cache is shared with busy neighbours, as in the evaluations of
rounds 3 and 4), on generated graphs (`tools/gen.cpp`, `mkdata.sh`, `mkdata2.sh`; the real
instances are not readable and I did not fetch them). "hot": full clock, the smallest of 5-21
runs, builds taking turns (`tools/phases.py`). "launcher": through the evaluator's
`launch_timed.py`, cold start, median of 7-9 runs, builds taking turns (`tools/bench.py --alt
--med`). Counters are exact.

## 1. Starting point

Round 4's program (`rounds/04/harness`, 13.08 ms, the best so far). This round is an
**experiment on inputs whose order carries no locality** (shuffled names, random graphs), with
one improvement as its result. `core.h` is unchanged from round 4, byte for byte; everything
new is in `solver.cpp`.

Why these inputs. In the records every family has a twin pair at 1e6: the same graph in its
natural order and shuffled. Round 4 (ms): chains-long 38.8 / 73.7, tri-one 40.6 / 126.0,
tri-three 45.7 / 81.8, chains-short 38.0 / 51.0; rand-d3 (97-104) and rand-d8 (67-72) are
random by nature. The shuffled twin costs up to three times its sibling, and the stage times
in `rounds/04/evaluation/problem_*-c*/solver-001/stderr.txt` say where: on the eight
shuffled or random 1e6 instances, counting plus filling took 22-66 ms (tri-one-1e6-2: 8.9-19.3
+ 15.0-44.6; rand-d3-1e6-1: 10.5-23.8 + 30.0-49.2) against 8-12 ms on the natural twins, and
the greedy 16-133 ms against 7-20. The same stages in round 2, on a quiet machine: 12-34 ms and
14-75 ms. These stages wait for memory, and waiting for memory is what gets worse when the
machine is busy: wall-clock over CPU time on runs above 30 ms was 1.07 in round 2, 1.27 in
round 3 and 1.35 in round 4 (computed from the `result.json` files).

Hypotheses:

- **H1.** Building the lists of such a graph need not wait for memory: split the edges by
  ranges of names first, then every pass works inside the cache. **Confirmed** (2.1): build
  passes 16.4 -> 10.1 ms hot on the shuffled triangle chain, launcher -5 to -13 % on seven of the
  eight 1M-edge stand-ins, -19 to -29 % at 3-4M edges.
- **H2.** The greedy's second phase waits for memory three or four times in a row per pick
  (measured below), and that can be overlapped or shortened: by fetching ahead on its lists
  (**false**, 2.4), by letting degree-1 vertices wait so that their data can be fetched
  (**true but it spoils the matching**, 2.5), by putting the list of a vertex into its record
  (**true for one family, false for the others**, 2.6).
- **H3.** On ordered inputs the counting and filling loops are held back by store-to-load
  forwarding on the counter of the node that starts many lines in a row. **False** (2.7).

### Where phase 2 spends its time (new measurement, `x7` build with a clock per pick source)

1M-edge stand-ins, hot. "queue" = degree-1 vertices (the exact rule), "lists" = vertices whose
degree dropped to 2 or 3.

| graph | picks: queue / lists / stale entries | time: queue / lists | per queue pick |
|---|---|---|---|
| rand-d3 | 92.7k / 75.5k / 62.9k | 9.6 / 3.5 ms | 104 ns |
| tri-one, shuffled | 250k / 375k / 250k | 23.3 / 12.5 ms | 93 ns |
| tri-three, shuffled | 83k / 667k / 500k | 6.0 / 19.7 ms | 72 ns |
| chains-long, shuffled | 2 / 130k / 6 | - / 11.4 ms (88 ns per list pick) | - |
| grid, natural order | 156k / 401k / 283k | 8.5 / 13.5 ms | 55 ns |

Phase 1 handles the same degree-1 rule in 36 ns per match (rand-d3: 206k matches in 7.4 ms)
because its queue is long and everything is fetched ahead; in phase 2 the queue is served at
once, so nothing can be. A pick in a shuffled chain waits for: the list of u, the records of
its neighbours, the list of the partner, the records of its neighbours; counted along the
triangle chain (by reading the code path, not by a counter) that is eight waits per two
triangles; at 25 ns each from the third-level cache that makes 25 ms, and the stage takes 28.

## 2. Changes

**2.1 The bucketed build** (`solver.cpp`: `Buckets`, `bucket_scatter_body`, `bucket_grow`,
`bucket_build`, `bucket_words`, `input_is_local`, and the block "Bucketed build" in `run`).
The direct way counts degrees (one random record per endpoint) and then writes every edge
into the lists of its two ends (one random record and one random list position per endpoint).
Now, for a planned graph whose records and lists exceed 8 MB and whose input is in no order:

1. The text is parsed 32 KB at a time into a small buffer, and each edge {u, v} becomes two
   words, (u, v) and (v, u); the word (x, y) is appended to the bucket of x. A bucket covers
   2048 consecutive names (1024 from 2^21 nodes on); a word holds x within its bucket and y in
   32 bits, which is why the graph must have fewer than 2^22 nodes. Buckets take 4032-byte
   chunks from one pool as they fill, so no pass is needed to learn their sizes. The pool
   lies where the edge array would have been; there is no edge array.
2. Bucket by bucket: count the degrees of its 2048 vertices (16 KB of records), then put each
   word into its vertex's list. A bucket's words are 20-30 KB; all of it is in the cache.

Within a bucket the words keep the order of the file, so every list has the order the direct
way gives it: **the arrays are the same**, and the two matching stages cannot tell which way
built them. That is also the test (section 5): outputs are byte-identical to round 4's.

Which way to take is measured, not looked up: sixteen pieces of 1 KB of the text are parsed
and their endpoints run through a table of the 64 "pages" of 512 names touched last; if
fewer than half hit, the input has no order. On my 50 graphs above 8 MB the hit rates are
0.8-30 % for the 24 shuffled or random ones (highest: a ring of 31-cliques) and 70-99 % for the
26 ordered ones (lowest: preferential attachment with edges listed by new node).

Details that mattered: chunks of 4032 rather than 4096 bytes. With 4096 the buckets, which
fill at about the same pace, all write at the same offset within a page and fight for the
same cache sets: parsing plus scatter 11.1 instead of 8.2 ms on the degree-4 triangle chain,
12.1 instead of 8.7 on tri-one, 8.7 instead of 8.0 on rand-d8 (`-DBUCKET_CHUNK=1024`). A version that collected each bucket's words
in a 16-word line and wrote full lines out took 10.5 ms for parsing plus scatter, with and
without non-temporal stores, against 8.5 for plain appends (its causes were not separated: a
flush test that is true once in 16, and a loop the compiler had filled with reloads from the
stack). The scatter loop exists twice, once compiled for BMI2: in the compiler's output the
plain version reloads its two variable shift counts from the stack (not timed separately).

*Source:* own analysis of the stage times above. The technique is the partitioning step of
radix joins and of cache-conscious counting sorts (from memory: S. Manegold, P. Boncz,
M. Kersten, "Optimizing main-memory join on modern hardware", 2002; not in the papers folder,
not re-read). Telling ordered from unordered inputs by measurement is also what the pool's
`matching-fable-heur` does before it moves vertex data into traversal order
(`seeds/matching-fable-heur/src/main.cpp`, "Memory layout"); its test counts edges between
near names over all edges, mine simulates a small cache on a sample before parsing.

*Evidence:* records as quoted in section 1; `rounds/04/evaluation/problem_tri-one-1e6-2-c1/
profile-001/profile.txt` (25 % of the samples in `run` itself, lines 753-760 and 853-856: the
counting and filling loops). Hot stage times, ms, round 4 -> this round:

| graph | parse + count + fill | whole run |
|---|---|---|
| tri-one 1e6 shuffled | 5.2 + 5.8 + 10.6 -> 8.7 + 0 + 6.6 | 56.5 -> 53.2 |
| tri-three 1e6 shuffled | 5.4 + 5.1 + 10.7 -> 8.5 + 0 + 6.6 | 47.5 -> 41.9 |
| rand-d3 1e6 | 5.4 + 6.1 + 12.3 -> 8.6 + 0 + 6.5 | 51.2 -> 42.3 |
| rand-d8 1e6 | 5.1 + 3.8 + 9.5 -> 8.0 + 0 + 6.4 | 34.1 -> 29.9 |
| chains-long 1e6 shuffled | 5.1 + 3.5 + 6.2 -> 8.2 + 0 + 5.7 | 34.8 -> 33.8 |
| chains-short 1e6 shuffled | 5.1 + 3.5 + 6.3 -> 8.0 + 0 + 5.4 | 30.7 -> 29.2 |
| rand, degree 3, 4M edges | 23.6 + 57.1 + 108.5 -> 43.7 + 0 + 28.1 | 401.9 -> 284.5 |
| tri-one, 3M edges, shuffled | 17.3 + 41.2 + 69.3 -> 31.9 + 0 + 20.8 | 407.8 -> 337.9 |

Launcher, ms (`tools/logs-round5/bench-data.log` and `bench-data2.log`, 9 and 7 runs each in turn):

| instance (stand-in) | round 4 | this round | |
|---|---|---|---|
| rand-d8-1e6-1 / -2 | 55.5 / 53.3 | 48.4 / 50.2 | -13 %, -6 % |
| tri-three-1e6-2 | 68.9 | 60.6 | -12 % |
| rand-d3-1e6-1 / -2 | 57.2 / 68.0 | 50.8 / 61.3 | -11 %, -10 % |
| tri-one-1e6-2 | 80.3 | 74.5 | -7 % |
| chains-long-1e6-2 | 55.5 | 52.8 | -5 % |
| chains-short-1e6-2 | 34.7 | 34.3 | -1 % |
| the 40 instances that keep the direct way | geomean ratio | 0.999 | |
| all 48 | 11.277 | 11.105 | -1.5 % |
| 28 other graphs (`data2`) | 91.998 | 87.120 | -5.3 % (4M-edge random -29 %, 3M triangle chain -19 %) |

The launcher gains are smaller than the hot ones for a reason worth keeping: the new passes
compute, and computing costs two to four times more while the clock is still slow, whereas
the old passes waited, and waiting costs the same at any clock. That is also why the
threshold is 8 MB and not the 2 MB at which the bucketed way starts to win hot (at 1.3 MB,
the 1e5 instances, it loses 2 % either way).

*Expected effect:* on the eight shuffled or random 1e6 instances -5 to -13 % on a machine like
mine today; more if the evaluation machine is as busy as in rounds 3 and 4, where the two old
passes took 22-66 ms on them and the new ones should stay near 10-15 (this is the part my
tests cannot settle). SNAP graphs above 8 MB take the bucketed way if their numbering is not
local; I do not know which do, the new field `bucketed` in the statistics line will tell.
Instances below 8 MB (all 1e4 and 1e5, hardcard, four SNAP graphs) run the same code as in
round 4; ordered 1e6 instances pay 0.03 ms for the sample (measured, hot and cold alike). Overall:
about -1.5 % (12.9 ms) on a quiet machine, up to -4 % on a busy one; one evaluation resolves
about 5 %.

**2.2 The parsers take a piece of the text** (`parse_sse2`, `parse_avx2`, `parse_some`): they
parse the lines that begin before a stop position and return where they stopped. Needed by
2.1 (chunks, samples). The parsing itself is unchanged; the fuzz test was run again.

**2.3 Statistics line:** `bucketed 0/1` added. With it the count stage reads 0 and the fill
stage is `bucket_build`; the scatter is inside the parse stage.

### Built, measured, and left out

**2.4 Fetch-ahead on the lists of phase 2.** For the entries 4, 8, 12, 16 places ahead in the
first-in first-out lists: record, list, records of the first neighbours, lists and neighbour
records of the alive ones. Phase 2, hot: chains-long shuffled 15.6 -> 15.7 ms, rand-d3 10.6 ->
11.0, natural grid 16.6 -> 23.3. Why nothing: in the chains every chain is followed to its
end before the next starts, so the list never holds more than two entries; in rand-d3 the
lists are 17,000 entries long but the time is in the degree-1 picks between them (table in
section 1). Removed.

**2.5 Degree-1 vertices wait in phase 2** (`tools/experiments/qwait-round5/`). Up to 24 of
them wait while the lists are long, and the fetch-ahead of phase 1 (widened to four
neighbours) runs over the waiting ones. rand-d3 1e6: greedy 19.3 -> 16.5 ms, but stranded
vertices 11 -> 80 and roots 9 -> 45, search 2.6 -> 3.0 ms; 4M edges: greedy 173.6 -> 138.6,
search +3.4; shuffled grid: stranded 6,425 -> 8,630, roots +6 %. A waiting vertex loses its
only neighbour to a pick elsewhere far more often than I had estimated (about one in 1,300
picks). A net 5 % on two instances for a worse starting matching everywhere the rule applies:
not shipped.

**2.6 The list inside the record** (`tools/experiments/ia-round5/`). Both stages as templates
over a layout; for bucketed graphs of low degree 32-byte records with up to six neighbours
inside, so that following an edge waits once instead of twice. The outputs and all counters
are identical to the other layout on every graph, so it is easy to trust. Hot, greedy / build
/ whole run, ms: tri-three shuffled 22.7 -> 16.2 / 6.6 -> 7.5 / 41.5 -> 36.0 (the one clear
win); tri-one 31.0 -> 26.0 / 6.2 -> 8.0 / 51.1 -> 48.2; chains-long 17.5 -> 14.0 / 6.1 -> 14.1 /
35.2 -> 39.6; rand-d3 20.0 -> 21.7 / 6.5 -> 11.0 / 42.8 -> 49.3; road-like, average degree 2.2:
greedy 19.5 -> 39.0. The records double the memory of a sparse graph (17 -> 33 MB on the road
stand-in), three passes over all records cost four times as much, and lists of hubs go through
an overflow branch. Keeping the marks and counts up to date instead of passing over the
records is exact and cheap; writing the mates at match time is not (tri-one greedy 26 -> 41
ms: two more far lines per match). Not shipped; what is left to try is in the README there
(16-byte records for maximum degree 3, mates copied in one pass).

**2.7 Counter of the current node in a register** (counting and filling, direct way). As a
branch it mispredicts on grids (count 2.3 -> 4.2 ms); without a branch (write to the record or
to a dummy) it is more work per edge: count 2.2 -> 3.3 ms on the triangle chain, 1.6 -> 2.0 on
the clique. So the loops are bound by the work per edge (about 15 micro-operations by my
count), not by the forwarding chain. Removed.

**2.8 Smaller:** prefetching the next bucket's records and lists in `bucket_build`: no
change (6.2 -> 6.1 ms). Bucketed build at 1e5 edges: +2 % under the launcher, hence the
threshold. Vertex data moved into traversal order (the pool program's idea) was costed, not
built: the traversal of a shuffled chain waits for memory as often as the greedy it would
speed up, and translating two million neighbour names costs the rest.

## 3. Earlier changes (round 4), against `rounds/index.md` and round 4's statistics

Round 4: 13.669 -> 13.084 ms (-4.3 %), 174 of 174 correct, on a machine busier than in round
3. Stage times in the records are clock times and include time off the CPU; counters first.

| change of round 4 | expected | measured (round 3 -> round 4; round 2 where it is the reference) | verdict |
|---|---|---|---|
| 2.1 stacks or queues by kind of kernel | amazon0302 back to about 80 ms from 158; com-dblp, gowalla -10 %; grids and roadNet-PA as in round 3 | scans: amazon0302 384,643 -> 158,875 (round 2: 157,932), rounds 4 -> 3; com-dblp 127,025 -> 93,461; gowalla 54,965 -> 32,134; email-Enron 16,077 -> 13,033; grids and roadNet-PA exactly as in round 3 (631,897; 674,056; 1,164,924). Times: amazon0302 158.5 -> 97.4 ms (runs 111.5, 110.9, 74.7; search stage 118.5 -> 31.0 at best); com-dblp 86.3 -> 81.0; gowalla 51.9 -> 50.9; SNAP group 33.96 -> 29.17 (-14 %) | keep: it did what it was built for |
| 2.2 revival from the smaller side | up to 10 % on amazon0302 in a bad trajectory | triggered on one instance (amazon0302: 1,240 rescans; against round 2 kills 336,852 -> 327,242, grafts 45,708 -> 40,089, scans +943); no time that could be told apart | keep (it costs nothing); no gain shown |
| 2.3 union-find links in their own array | 10-20 % of the search stage where blossoms are many | search stage, best of three, round 2 -> round 4 with equal counters: amazon0302 31.8 -> 31.0 ms, com-dblp 14.4 -> 13.0, gowalla 5.5 -> 4.7, email-Enron 2.7 -> 1.5; but com-amazon 20.3 -> 34.7 with the same counters and roadNet-PA 154 -> 224 with 8 % fewer scans. With wall/CPU at 1.35 the stage clock cannot decide it | keep; undecided |
| 2.4 no look for roots when at most one | 0.5-1 % on 30 instances | search stage 0.02-0.99 ms -> 0.00 on all instances with at most one root (tri-one-1e6 0.66 -> 0.00, tri-three-1e6 0.52-0.59 -> 0.00, chains-short-1e6-2 0.38 -> 0.00): 1-2 % of those 1e6 runs | keep |
| my prediction | 12.8 ms on a quiet machine, SNAP -15 to -20 % | 13.08 on a busier machine, SNAP -14 % | within one evaluation's resolution |

Two things in round 4's table that are weather, shown by the counters: grid-d3-1e5-1 and -2
went from 10.8 and 10.4 to 19.4 and 14.5 ms with identical counters (56,168 and 58,731 scans in
both rounds) and every stage two to three times slower, parse included; hardcard-1e5-1 3.8 ->
7.2 with nothing in it but parsing and a clique.

Rounds 1-3 stand as judged before.

## 4. Overfitting check

- No instance names, sizes or answers in the program; nothing reads what it printed. The
  hidden instances were not fetched from their public sources.
- The bucketed way is chosen from what the input measures: the size its "p" line declares and
  the hit rate of a sample of its lines. The threshold of one half sits in a wide gap on my
  graphs (30 % against 70 %); no evaluated instance was used to place it, none can be read.
- 8 MB: measured on generated graphs of 1.3, 2.7, 4, 6.7 and 13 MB. The evaluated instances are
  either below 2 MB or above 8, so they do not depend on where exactly the line is; the line
  is set conservatively for graphs in between (hot the bucketed way wins from 2.7 MB).
- The bucket width was swept on stand-ins only (parse + build, hot, ms, shuffled triangle
  chain / rand-d8: 256 names 16.9 / 14.9; 512: 16.4 / 14.1; 1024: 15.3 / 13.9; 2048: 15.0 / 14.9;
  2048 kept). The chunk size follows from the aliasing argument, checked with one other value.
- Removed before shipping: the three experiments 2.4-2.6 and their constants (24 waiting
  vertices, six inline neighbours, one high-degree vertex in 17), the prefetch in the build,
  the register cursor. The flag that told the greedy "this input is scattered" went with them:
  `core.h` is round 4's.

## 5. Tests

Built with `sh build.sh` in a copy of `src/` under `env -i PATH=<toolchain>/bin:/usr/bin:/bin`;
the stripped binaries equal the tested ones. All of the following on that build
(`tools/final_tests.sh`, log in `tools/logs-round5/final_tests.log`), 0 failures:

- **Same bytes as round 4:** all 82 generated graphs (48 stand-ins for the evaluated families
  in three sizes, 28 other kinds including 3-4M edges, 6 mid-sized), each output accepted by
  the evaluator's checker and identical to round 4's output, to a build that never buckets and
  to a build that always does (`-DFORCE_BUCKET=1 -DBUCKET_FROM=0`).
- **Bucket cases** (`tools/bucket_cases.py`, 60 files): node counts 1 to 65537 around every
  bucket boundary and 2^20, 2^21, 2^22 - 1 (4096 buckets) and 2^22 (not bucketed); loops,
  parallel edges, names outside 1..N and zero; M declared too small (the lists then get a
  region of their own), zero and too large; a second "p" line with the same N and with
  another N (the build starts again the direct way); comments, CR LF, tabs, leading zeros; a
  star, a hub, all edges in one bucket, no edges. Six builds compared byte for byte (round 4,
  default, always-bucket, and three with extreme parameters: 64-byte text chunks, chunks of 16
  words and of 1 word, buckets of 8 and of 2 names, the SSE2 parser), each against the build
  that never buckets: 360 runs; the checker on the 32 files it can read.
- The 32 small stand-ins again with the three extreme builds (96 runs); corner cases
  (`tools/corner.sh`, 32 inputs) on six builds; end to end against the checker
  (`tools/e2e.sh`): 1,040 graphs default, 1,560 always-bucket, 520 tiny chunks.
- Parser fuzz (`tools/fuzz_parse.py`): 3,000 files, the three parsers and the reference agree.
- Sanitizers (address, undefined behaviour) on an always-bucket build: 84 files, clean, same
  outputs.
- `core.h` (unchanged): stress test against a reference Edmonds, 183,000 graphs plus 20,000
  under sanitizers (round 4: 1.9 million).
- Profiler hand-over (`LD_PRELOAD=libprofiler.so`): the dynamic twin runs, writes a profile,
  same output. Peak memory: 44.7 -> 44.8 MB (tri-one shuffled), 57.3 -> 59.4 (rand-d3), 232.9 ->
  241.0 (4M edges); unchanged on ordered inputs.

Times: the tables in 2.1. The search-heavy ordered graphs were measured 21 runs each because
the first table showed +2 to +3.5 % on the two grids: grid 1e6 search stage 39.7 / 40.0 and
44.1 / 43.3 ms, triangular grid 55.1 / 52.0: no difference.

## 6. Correctness

The matching stages are round 4's `core.h`, unchanged: `ks_init` only ever matches along edges
of the lists, its degree-1 rule is exact, and its heuristic part decides only where the exact
stage starts; `forest_run` ends when the queue is empty and nothing is blocked, with a forest
that has no edge between even vertices of different blossoms and no edge from an even vertex
to an unlabelled one, so no augmenting path exists (Berge), or when at most one free vertex
with edges is left. They need: `R[v].deg` the degree of v, lists `adj[R[v-1].end .. R[v].end)`
holding exactly the edges of the graph without loops and names outside 1..N, `R` beyond that
zero. So what has to be shown is that the new build delivers that.

- `bucket_scatter_body` drops exactly what the direct way drops (`u == v`, a name outside
  1..n) and appends, for every other edge line, the word (u, v) to the bucket `u >> shift` and
  (v, u) to the bucket `v >> shift`. A word is `((x & xmask) << ybits) | y` with `ybits` the
  number of bits of n and `shift <= 32 - ybits`: both parts fit, and x is recovered as
  `(bucket << shift) | (word >> ybits)`. n is the N of the "p" line the plan was made from; if
  the parser ends with another N (a later "p" line), `run` throws the buckets away and parses
  again the direct way.
- `bucket_grow` hands out disjoint chunks; a bucket's chunks are linked in the order they were
  taken, and the pool has room for all words plus one chunk per bucket (`layout_of`,
  `BUCKET_MAX`: at most 2^22 / 2^10 + 1 buckets).
- `bucket_build`, for each bucket in ascending order: counts into `R[x].deg` (zero before),
  sets `R[x].end` to the running sum, which starts where the previous bucket stopped, and
  writes each word's y at `adj[R[x].end++]`. Afterwards `R[x].end` is the end of the list of x
  and the start of that of x + 1, as the direct way leaves it; `R[0]` stays zero because no
  word has x = 0; `R[n + 1].end` is the total. Words are read in the order they were appended,
  which is file order, so each list is in file order too.
- The lists hold twice `bucket_words(BK) / 2` entries; if that is more than the planned list
  array has room for (more lines than the "p" line declared), `run` maps one of the right size.
- `input_is_local` only chooses between two builds that give the same arrays; a wrong guess
  costs time.

Output: `write_output` writes each matched pair once, as before; the pairs go into the pool,
which holds at least two words per edge.

## For later rounds

- The build is settled for unordered inputs; what is left on them is the greedy (28 of 53 ms
  on the shuffled triangle chain, hot), and it is a chain of dependent waits that nothing
  tried here overlaps without changing which vertex is matched when. The inline layout halves
  the waits where the records stay small; a 16-byte record for graphs of maximum degree 3 is
  the open variant (`tools/experiments/README.md`).
- Under the cold clock, work that waits for memory is cheap and work that computes is dear.
  Anything that trades waiting for computing must be measured under the launcher, not hot.
- Three ideas about loops on ordered inputs were wrong this round because I trusted a model
  of the processor instead of the profile; the per-source clock of section 1 took ten minutes
  and decided two experiments.
