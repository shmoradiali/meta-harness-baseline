# Round 6: folding fails a second time; five changes that cut the hot work of every run instead

Times that are not from the records are my own, on this machine (load 13-16 on 24 cores), on
generated graphs (`tools/gen.cpp`, `mkdata.sh`, `mkdata2.sh`; the real instances are not
readable and I did not fetch them). "hot": full clock, the smallest of 5-21 runs, builds taking
turns (`tools/phases.py`). "launcher": through the evaluator's `launch_timed.py`, cold start,
median of 7-21 runs, builds taking turns (`tools/bench.py --alt --med`). Counters are exact.

## 1. Starting point

Round 5's program (`rounds/05/harness`, 13.14 ms; round 4 is the best so far with 13.08). This
round is **an experiment that failed and an improvement that came out of measuring why the
score did not move**.

- **The experiment** (2.6): exact folding of degree-2 vertices, tried in round 3 and given up
  as three times too dear, rebuilt on a leaner design. Hypothesis: with exact lists in fixed
  records and a lift that needs no union-find it costs 15 ms per million edges instead of 49,
  and the search on the folded graph is several times cheaper. **Half true**: it costs 31 ms,
  the search becomes 2.7 times cheaper, and the two cancel. Not shipped.
- **The improvement** (2.1-2.5). Hypothesis: a run's time is `1.5 ms + ramp(hot work)`, where
  the ramp is the processor's clock coming up over the first 43 ms of a run (found in round 2).
  On a quiet machine every 1e4 and 1e5 run lies wholly inside the slow part, so for 32 of the
  58 instances nothing matters but the hot work itself, each unit of it costing 2.6 to 3.9
  times its worth. **Confirmed by round 5's records** (below), and the round went after hot
  work that every run does: clearing pages, passes over all vertices, formatting numbers,
  parsing.

### What round 5's records showed

- **The machine was quiet** (wall-clock over CPU time on runs above 30 ms: 1.045; round 4:
  1.35; round 2: 1.065), and that cut both ways. The 1e6 group went from 65.0 to 56.2 ms; the
  1e5 group from 8.06 to 10.10 ms **with the same code path as in round 4** (none of them is
  bucketed). In round 4 many 1e5 runs landed on a core that was already fast
  (chains-long-1e5-1: 4.1, 3.7, 4.1 ms); in round 5 all three were slow (9.4, 9.1, 9.1), with
  every stage, parse included, two to three times longer
  (`rounds/04` and `05/evaluation/problem_chains-long-1e5-1-c*/solver-001/stderr.txt`).
- **The model fits to a few percent.** Hot work measured here, time predicted, time in the
  records: rand-d3-1e5 3.66 ms -> 14.7 -> 14.75 and 14.57; chains-long-1e5 1.98 -> 9.2 -> 9.18.
- **Where the hot work of a 1e5 run goes** (hot stage times here, ms; rand-d3 / chains-long):
  parse 0.81 / 0.53, count 0.40 / 0.33, fill 0.46 / 0.24, greedy 1.48 / 0.56, write 0.37 / 0.23.
  Of this, 0.65 / 0.43 ms is the kernel clearing three or two 2 MB pages: 18-22 % of the hot
  work.
- **Profiles of the ordered 1e6 instances**
  (`rounds/05/evaluation/problem_tri-one-1e6-1-c1/profile-001/profile.txt`): parse 31 %, greedy
  26 %, output 15 %; tri-three-1e6-1: 34, 29, 11; hardcard-1e6-1: parse 44 %.
- **Strand rates** (stranded vertices per match of the greedy's second phase, from the
  statistics lines): grids 2.2-2.6 %, roadNet-PA 3.7 %, com-amazon 17 %, com-dblp 16 %,
  email-Enron 14 %, loc-gowalla 12 %, ca-GrQc 20 %, web-NotreDame 77 %; chains, triangles,
  random graphs: 0.0-0.3 %. Fourteen instances where the greedy starts the search badly: the
  reason to try folding again.

## 2. Changes

**2.1 A compact layout for graphs that are built the direct way** (`solver.cpp`: `Layout`,
`layout_of`, `map_aligned`, `huge_pages`, the plan in `run`). For graphs below the size at which
the bucketed build is considered, the edge array now comes right behind R, the lists, st and M,
and the arrays of the search (uf, V, B) follow it; before, the search arrays lay in between. A
run without a search then touches one stretch. 2 MB pages are asked for only on the whole
2 MB blocks of that stretch; a last part shorter than 0.4 MB (0.7 MB if it is the only one) is
faulted in as 4 KB pages in one call, since clearing a 2 MB page costs as much as 170 small
pages. The search arrays share the last 2 MB page of the stretch, or start on a block of their
own that is only cleared if the search runs. *Source:* own analysis; page costs measured in
round 3. *Evidence:* the 18-22 % above; pages before -> after for my 1e5 stand-ins (computed
from the layout): chains-long, chains-short, rand-d8 2 large -> 1; hardcard 396 small -> 1 large;
tri-one 3 large -> 2; tri-three 2 large -> 1 large + 40 small; grid and rand-d3 3 large -> 1 large
+ 92 small, plus one large for the search arrays when the search runs. Launcher, sixteen 1e5
stand-ins, 15 runs:
geomean 10.91 -> 10.46 ms (-4.1 %; hardcard -11 %, tri-one-1 -8.5 %, chains -4 to -5 %, grids
+-1 %). Outputs identical. *Expected:* -3 to -5 % on the 1e5 group, nothing elsewhere.

**2.2 The mates stay in the records when the search will not run** (`core.h`:
`Core::matesInR`, end of `ks_init`; `solver.cpp`: `write_output`'s parameter `R`). `ks_init`
ended with a pass that copied every mate from `R[].deg` into M, for the search. When the
greedy's own counters say that at most one free vertex with edges is left, `forest_run` returns
at once (round 4); now the copy is skipped too and the answer is written from the records. M
is then never touched. *Evidence:* hot, tri-one 1e6: greedy stage 9.51 -> 8.88 ms, peak memory
44.6 -> 42.3 MB; chains-long 1e6 -0.16 ms; no measurable change at 1e5. *Expected:* -1 to -2 %
on the 1e6 instances without a search (by round 5's counters 36 instances qualify, most of
them small).

**2.3 Stale list entries are passed over in a loop of their own** (`core.h`: `ks_init`, phase
2). A vertex is put on a list each time its degree drops to 3, 2, 1; an entry is stale once the
degree has moved on. Each stale entry went once round the whole selection (the stranded
stack, three list tests, the cursors). Counted on 1M-edge graphs: 500k stale entries for 250k
matches on tri-three, 283k for 558k picks on the grid, 250k on tri-one. Now each source skips
its stale entries in a loop of a few instructions. The sequence of picks is the same (nothing
happens between two stale entries that could change what is served next), so the outputs are
byte-identical. *Evidence:* greedy stage, hot, ms: tri-three 7.89 -> 7.18, tri-one 8.85 -> 8.41,
grid 20.08 -> 18.80, rand-d3 19.98 -> 19.01, tri-three 1e5 0.78 -> 0.72. *Expected:* -5 to -9 %
of the greedy stage, -2 % of a run.

**2.4 The output: spare memory, and a table of four-digit groups** (`solver.cpp`:
`write_output`, `put_u32_tab`, `fill_digit_table`, `TABLE_FROM`). (a) The text was put
together in a buffer of its own, which had to be faulted in (10 to 64 pages). The edge array
is mapped and free by then; what its written part holds beyond the pairs is used instead, the
whole answer in one piece if it fits. (b) From 4096 pairs on, numbers are formatted with two
look-ups in a table of the 10,000 four-digit groups (made at run time, in spare memory when
there is room) instead of three multiplications and a dozen shifts and masks. *Source:* own
analysis of the profiles above; the table is the usual one of itoa implementations. *Evidence:*
(a) launcher, 1e4 stand-ins, 21 runs, with 2.2 and 2.3 in the same build: tri-one 2.89 -> 2.76
ms, grid 3.82 -> 3.72, chains-long 2.59 -> 2.55;
(b) write stage, hot, ms: tri-one 1e6 4.13 -> 2.66, chains-long 1e6 1.93 -> 1.19, grid 1e6 3.66 ->
2.41, tri-one 1e5 0.42 -> 0.27, chains-long 1e5 0.20 -> 0.13. *Expected:* -2 % at 1e4, -3 to -5 %
at 1e5 and on ordered 1e6 instances, -1 to -2 % on the rest.

**2.5 The AVX2 parser recognises windows whose lines are laid out alike** (`solver.cpp`:
`parse_avx2`, `REPEAT`, `make_line_template`). In a file whose names run in order, line after
line has the same numbers of digits. (a) After a window has passed the existing checks, one
multiplication tells whether the pattern of its first line repeats through the window; then
one shuffle mask serves all its lines and the per-line position arithmetic is skipped. (b)
After two such windows in a row the layout becomes a template: the next windows are compared
against it as a whole (bytes that must be exactly 'e', blank, blank, newline; all others
digits), two vector compares instead of four classifications and five mask tests; four misses
in a row drop the template. In files of mixed layouts a uniform window is chance (about
one in four on rand-d3, by the digit counts of its names), and asking costs more than it saves: after a "no" the question is not asked
for 1, 3, 7, ... 63 windows, and a "yes" only halves that. Any window that does not match goes
the old way, so the parser accepts what it accepted. *Source:* own analysis (the parser is 31-44
% of the ordered 1e6 profiles). *Evidence:* parse stage, hot, ms: tri-one 1e6 5.16 -> 3.57, grid
5.44 -> 3.63, hardcard 4.66 -> 2.82, chains-long 4.93 -> 4.39 (only a quarter of its windows are uniform),
tri-one 1e5 0.83 -> 0.62; windows taken by the template: 249k of 250k on tri-one,
172k on hardcard, 55k on chains-long, 268 on rand-d3. Mixed files: rand-d3 8.69 -> 8.93,
shuffled tri-one 8.73 -> 8.81, rand-d8 8.01 -> 8.10 (+1 to +3 % of the stage, 0.2-0.6 % of the
run).
*Expected:* -4 to -8 % on ordered instances from 1e5 up, +0.3 % on random ones.

**All five together**, launcher, 48 stand-ins, 11 runs each in turn
(`tools/logs-round6/bench-data.log`): geomean 10.90 -> 10.30 ms (-5.6 %); 1e4 group -3.4 %, 1e5
-8.0 %, 1e6 -5.4 %; the 24 ordered ones -8.7 %, the 24 shuffled or random ones -2.4 %. 28 other
graphs: 88.8 -> 86.0 ms (-3.2 %). *Expected in the evaluation:* about 12.4 ms from 13.14 if the
machine is as quiet as in round 5; if it is busy, the 1e5 group gets faster cores and the 1e6
group slower memory, as rounds 3 and 4 showed, and the comparison has to be made by groups.

### Built, measured, and left out

**2.6 Folding** (`tools/experiments/fold-round6/`, notes and tables in
`tools/experiments/README.md`). *Source:* the degree-2 rule as used by T. Koana et al., "Data
Reduction for Maximum Matching on Real-World Graphs: Theory and Experiments" (2018); the
implementation is my own and differs from round 3's in everything: a 32-byte record per
kernel vertex with its alive neighbours (7 inside, up to 16 in a block outside), eager edits,
the greedy watched over its first matches and given up for folding if it strands more than 1
% (the 14 instances above), and a lift that only asks whether the mate of the merged vertex is
in the untouched record of the vertex that was merged away. Checker-accepted on all 82
generated graphs with folding by the watch and always. Hot, 1M-edge grid: kernel 560k -> 188k
vertices, search 43.0 -> 15.9 ms, but making the records 8.3, the folds 14.4 (77 ns each, 300
cycles where 80 were planned), writing the folded graph out 5.0, the lift 3.6, and greedy plus
search on the folded graph still 27 of the 64 ms they cost on the kernel. Whole run 82.0 ->
80.4 ms; triangular grid 124 -> 113; sparser grid 109 -> 115. Launcher: grid-d3 1e4 3.86 -> 4.51,
1e5 20.5 -> 21.4, 1e6 100.8 -> 99.5. It needs to cost half; the only way I see is to make such
records the layout of every stage, which is another program. Closed as an add-on.

**2.7 The greedy's first pass folded into the build.** The pass that sets the list
boundaries also collected the degree-1 vertices and the degree counts, with the queue in the
array M. Count stage +0.8 to +1.2 ms at 1e6, greedy -0.2 to -0.6: M is otherwise untouched when
the search does not run, and using it costs its page faults. Removed.

**2.8 Not built, after measuring:** 16-bit neighbour arrays for graphs below 65,536 nodes (the
per-edge cost of every stage is flat from 25k to 200k edges on ordered inputs, so only pages
would be saved, and 2.1 has those); two lines per 256-bit operation in the parser (the
arithmetic is a sixth of a line's cost).

## 3. Earlier changes (round 5), against `rounds/index.md` and round 5's statistics

| change of round 5 | expected | measured | verdict |
|---|---|---|---|
| bucketed build for inputs without order | -5 to -13 % on the eight shuffled or random 1e6 instances on a quiet machine, more on a busy one; about 12.9 ms overall | all eight took it (`bucketed 1`), no SNAP graph did. Against round 2, the other quiet evaluation: rand-d3-1e6 82.1 -> 64.5 and 86.9 -> 65.1 ms (-21 %, -25 %), rand-d8-1e6 58.7 -> 49.0 and 62.0 -> 55.9 (-17 %, -10 %), tri-three-1e6-2 75.8 -> 68.8 (-9 %); chains-short-1e6-2 49.7 -> 51.8, tri-one-1e6-2 101.8 -> 105.6 (its runs: 81, 108, 134), chains-long-1e6-2 51.0 -> 60.6 (round 2 had two fast-core runs of 46 and 43). Against round 4: -16 to -37 % on seven, +2 % on one. Stages: count 0, build 8.8-12.0 ms, parse with scatter 20.3-22.8 against 15 without | keep: confirmed on the random graphs, neutral on the chains and tri-one, where the greedy is the cost |
| chunked parsers, statistics field | (enabling) | the field showed that the six large SNAP graphs keep the direct way; their count plus fill is 11-18 ms, which the bucketed way (15-18 ms under the cold clock) would not beat | keep |
| overall | 12.9 ms | 13.14: 1e6 group -13.6 % against round 4, 1e5 group +25 % with unchanged code (cold cores, see 1), SNAP -4 % | the prediction missed the 1e5 group's dependence on the machine |

Rounds 1-4 stand as judged before.

## 4. Overfitting check

- No instance names, sizes or answers in the program; nothing reads what it printed. The
  hidden instances were not fetched.
- 2.1 decides from the sizes the "p" line declares; its two thresholds (0.4 and 0.7 MB) follow
  from the page costs measured in round 3 (433 us for a 2 MB page, 2.5 us for a 4 KB page at
  the start of a run), not from a sweep over instances.
- 2.4: the table is used from 4096 pairs on, the point where making it (25 us cold) is paid
  back at 6 clock cycles per number; 1e4 instances have 1,400 to 3,750 pairs and do not use it.
- 2.5 reacts to what the file looks like, window by window. Its constants (two windows before a
  template, four misses, back-off up to 63) were set on generated files of both kinds; the
  evaluated instances' files cannot be read.
- 2.3 and 2.2 have no parameters.
- Removed before shipping: folding with its three constants (1 %, one in eight, lists of 16),
  the fused first pass.

## 5. Tests

Built with `sh build.sh` in a copy of `src/` under `env -i PATH=<toolchain>/bin:/usr/bin:/bin`;
the tested binaries are that build. `tools/final_tests.sh` (log:
`tools/logs-round6/final_tests.log`), 0 failures in all of:

- **Same bytes as round 5:** all 82 generated graphs (48 stand-ins for the evaluated families
  in three sizes, 28 other kinds up to 4M edges, 6 mid-sized): each output accepted by the
  evaluator's checker and identical to round 5's, to a build that always buckets, to one that
  never does, and to one with round 5's layout, no digit table and no spare-memory buffer.
- Bucket cases (60 files: node counts around every bucket boundary, loops, parallel edges, bad
  names, wrong M, second "p" lines, CR LF, tabs): seven builds against the never-bucket build,
  420 runs; the 32 small stand-ins with three extreme-parameter builds, 96 runs.
- Corner cases (`tools/corner.sh`, 32 inputs) on seven builds; end to end against the checker
  (`tools/e2e.sh`): 1,040 graphs default, 1,560 always-bucket, 520 tiny chunks.
- **Parser fuzz** (`tools/fuzz_parse.py`, extended this round): 6,000 files, half of them runs
  of lines with fixed digit counts (what the template path takes), with layout changes, odd
  lines in between and single bytes overwritten; the three parsers and a reference reader
  agree on every file.
- Sanitizers (address, undefined behaviour) on an always-bucket build: 84 files, clean.
- `core.h`: stress test against a reference Edmonds (`tools/stress.cpp`, adapted to read the
  mates as the output stage does): 183,000 graphs, and 20,000 under sanitizers.
- Profiler hand-over (`LD_PRELOAD=libprofiler.so`): the dynamic twin runs and writes a profile,
  same output. Peak memory: unchanged or lower (tri-one 1e6 44.6 -> 42.3 MB).

Times: section 2. The two tables are in `tools/logs-round6/`.

## 6. Correctness

The algorithm is round 4's: `ks_init` (exact degree-1 rule, then a heuristic greedy that only
decides where the exact stage starts) and `forest_run` (alternating forest with blossom
shrinking; it ends with a forest that has no edge between even vertices of different blossoms
and none from an even vertex to an unlabelled one, so no augmenting path exists, or with at
most one free vertex that has edges). What changed, and why each change keeps that:

- 2.3 (`ks_init`): a stale entry was dropped by `continue` and the next iteration came back to
  the same source, because no list had changed in between; the inner loops drop the same
  entries and stop at the same valid one, or leave the last, stale one to the old test when the
  source runs empty. Same picks, same matching.
- 2.2: `matesInR` is set exactly under the condition under which `forest_run` returns before
  it reads M (`nStranded - nRescued + nGuard <= 1` and the roots known); `write_output` then
  takes the mate of v from `R[v].deg` with the expression the copy used. If the search runs, M
  is filled as before.
- 2.1 only moves arrays. The edge array may run into the search arrays when the file has more
  edge lines than declared; then `asPlanned` is false and those arrays are mapped elsewhere, as
  before. The pairs written by `write_output` stay inside the part of the edge array the parser
  wrote (at most n / 2 pairs, each an edge).
- 2.4: the text buffer lies behind the room of the pairs (`kmax = min(n / 2, m)`), inside the
  written part of the edge array; its size bound is 64 bytes plus, per pair, two numbers of at
  most as many digits as n (ten if names were renumbered), a blank and a newline. `put_u32_tab`
  gives the same digits as `put_u32`: `tab[i]` holds the four digits of i, numbers of 10^8 and
  more go to `put_u32`.
- 2.5: the uniform test (a) runs only on a window that has passed all the old checks, and
  then every line has the first line's layout, so one shuffle mask is the mask each line would
  have looked up. The template test (b) accepts the first K * L bytes of a window only if every
  byte is what the layout demands: 'e', blank, i1 digits, blank, i2 digits, newline, K times;
  that is the exact form the old checks accept, for one layout; anything else falls through to
  them. Both paths convert with the same six instructions as before.

Output: each matched pair once, as before.

## For later rounds

- The score moves with the machine: quiet means slow starts for the 32 small and mid-sized
  instances, busy means slow memory for the large ones. Compare by group and against the round
  with the same wall/CPU ratio, not round to round.
- What every run still pays, hot, per million edges on ordered inputs: parse 3.6 ms (0.9 of it
  clearing the edge array's pages), count and fill 5.5, greedy 5.5-8, output 1.2-2.7. The build
  passes are the largest untouched item; the greedy is 30 ns per match, mostly branches on
  data.
- The search does 2.5 times the scans of its final forest on grids, and folding does not fix
  that cheaply. A search that wastes less on trees that die would be worth up to 20 % on seven
  instances; rounds 3, 4 and 6 did not find one.
