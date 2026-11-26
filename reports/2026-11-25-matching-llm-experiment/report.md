# Can an LLM turn the paper into code? A first experiment

*Maximum cardinality matching in general graphs, 25 November 2026*

We gave Claude Fable 5.2 the paper "Gabow's O(√n m) Maximum Cardinality Matching Algorithm,
Revisited" (Mehlhorn and Nobahari) and asked it to implement exactly that algorithm in C++. It
had no access to your implementation or to any other matching code. We then ran three programs
on the same 22 benchmark graphs:

1. **Claude**: the program Claude Fable 5.2 wrote from the paper.
2. **Revised (M–N)**: your implementation of the revised algorithm (`GabowRevised.h`).
3. **Gabow (ADM)**: Ansaripour, Danaei and Mehlhorn's implementation of Gabow's original
   algorithm (`GabowBeautified.h`).

## Results in brief

- **Correct everywhere.** Claude's program returned a maximum matching in all 66 runs (22 graphs,
  3 runs each). So did the revised implementation. Gabow (ADM) was correct whenever it
  finished, but did not finish roadNet-PA within the 300 s limit (nor in 93 CPU minutes in a
  separate run).
- **The fastest on every graph.** The geometric mean of the CPU time was:

  | program | geometric mean |
  |---|---|
  | Claude | 0.99 s |
  | Revised (M–N) | 4.52 s |
  | Gabow (ADM) | ≥ 7.38 s |

  Against Revised (M–N), Claude's program was 4.6 times faster in geometric mean. On the 16
  graphs where Revised (M–N) needs more than a second, it was 3 to 11 times faster (254 times
  on chains-long, explained below). On the 6 easy graphs, where reading the input takes much
  of the time, it was 1.2 to 2.2 times faster.
- **The speed comes from engineering, not from a different algorithm.** Claude's program
  follows the paper's three parts step by step, with compact arrays, no recursion and a
  cache-friendly memory layout. Your code ran on our stand-in for LEDA (see the caveats).
- **Little human effort.** There was one task prompt, about 280 words. Two short follow-ups
  did not concern the algorithm: a "please continue" after an API outage, and a build change
  needed by our profiler. Nobody edited the code or commented on it. It took 201 agent turns,
  about 4 hours, and cost $142 at API list prices.

![CPU time per graph for the three programs](figure.png)

## Results per graph

CPU seconds per run, the mean of 3 runs on one core, with reading the input and writing the
output included. "Iterations" is the number of iterations of Claude's program: the number of
augmenting-path lengths, each iteration augmenting a maximal set of shortest augmenting paths.

| graph | nodes | edges | iterations | Claude | Revised (M–N) | Gabow (ADM) | Revised ÷ Claude |
|---|---:|---:|---:|---:|---:|---:|---:|
| tri-one, renumbered | 750,000 | 999,999 | 402 | 15.08 | 153.08 | 144.62 | 10.1 |
| tri-three, renumbered | 500,001 | 999,999 | 213 | 9.56 | 61.59 | 57.17 | 6.4 |
| SNAP roadNet-PA | 1,088,092 | 1,541,898 | 109 | 8.84 | 58.46 | > 300 | 6.6 |
| chains-long, renumbered | 349,352 | 1,000,013 | 191 | 3.75 | 39.59 | 31.63 | 10.6 |
| chains-long | 349,352 | 1,000,013 | 1 | 0.10 | 26.42 | 23.11 | 254 |
| grid-d3 #1 | 665,856 | 998,433 | 133 | 6.84 | 21.74 | 81.38 | 3.2 |
| grid-d3 #2 | 665,856 | 996,833 | 130 | 6.12 | 19.91 | 73.38 | 3.3 |
| rand-d3 #1 | 666,667 | 1,000,000 | 60 | 3.51 | 18.85 | 40.05 | 5.4 |
| rand-d3 #2 | 666,667 | 1,000,000 | 61 | 3.53 | 18.66 | 39.89 | 5.3 |
| SNAP com-amazon | 334,863 | 925,872 | 52 | 3.69 | 18.33 | 34.42 | 5.0 |
| SNAP com-dblp | 317,080 | 1,049,866 | 37 | 2.14 | 11.23 | 20.00 | 5.3 |
| SNAP loc-gowalla | 196,591 | 950,327 | 37 | 1.00 | 3.99 | 8.55 | 4.0 |
| SNAP web-NotreDame | 325,729 | 1,090,108 | 22 | 0.80 | 3.26 | 5.31 | 4.1 |
| SNAP amazon0302 | 262,111 | 899,792 | 23 | 0.36 | 2.35 | 2.37 | 6.4 |
| rand-d8 #1 | 250,000 | 1,000,000 | 10 | 0.46 | 1.58 | 2.10 | 3.4 |
| rand-d8 #2 | 250,000 | 1,000,000 | 9 | 0.27 | 1.02 | 1.37 | 3.8 |
| chains-short, renumbered | 267,881 | 1,000,012 | 4 | 0.34 | 0.61 | 0.89 | 1.8 |
| tri-one | 750,000 | 999,999 | 3 | 0.29 | 0.52 | 1.17 | 1.8 |
| chains-short | 267,881 | 1,000,012 | 1 | 0.13 | 0.23 | 0.31 | 1.8 |
| tri-three | 500,001 | 999,999 | 1 | 0.17 | 0.20 | 0.22 | 1.2 |
| hardcard, renumbered | 2,124 | 1,002,528 | 3 | 0.08 | 0.17 | 0.38 | 2.2 |
| hardcard | 2,124 | 1,002,528 | 2 | 0.07 | 0.12 | 0.13 | 1.7 |
| **geometric mean** | | | | **0.99** | **4.52** | **≥ 7.38** | **4.6** |

`results.csv` has the same data, with each of the three runs.

**The outlier, chains-long:** starting from the empty matching, the paper's algorithm finds a
perfect matching in its first iteration here; all 174,676 augmenting paths have length 1. Your
programs start from a greedy matching, which on this graph probably leaves long augmenting
paths. On the renumbered copy of the same graph, Claude's program also needs 191 iterations.

## The graphs

These are 22 graphs with about 10⁶ edges, from the families used in the literature on this
problem. `benchmark/README.md` gives the sources and recipes. The second instance of a
deterministic family is the first one with its nodes renumbered and its edges shuffled.

| family | what it is | source |
|---|---|---|
| rand-d3, rand-d8 | random graphs, average degree 3 and 8 | DIMACS challenge generator `random.c` |
| hardcard | Gabow's hard graphs for Edmonds' algorithm | DIMACS `hardcard.f` |
| tri-one, tri-three | chains of triangles joined at one or at three nodes | DIMACS `t.f`, `tt.f` |
| grid-d3 | square lattice, each edge kept with probability 3/4 | Huang and Stein, SEA 2017 |
| chains-short, chains-long | your worst-case graphs: a clique with short (and long) chains | companion page, `mc_timing_*_chains.cpp` |
| SNAP | amazon0302, com-amazon, com-dblp, loc-gowalla, roadNet-PA, web-NotreDame | snap.stanford.edu |

## How the program was produced

The prompts and the launcher are in `llm-call/`, documented in `llm-call/README.md`.

- **The model:** Claude Fable 5.2 at the highest reasoning effort, run non-interactively in
  Claude Code (Anthropic's coding agent, which reads and writes files and runs commands).
- **What it saw:** a sandbox whose working folder held the paper, the paper as plain text, and
  a one-page problem statement (input format, output format, and how answers are checked). It
  also had a C++ toolchain. It could not see your implementation or the benchmark graphs.
- **Keeping it away from your code** (your PS):
  - its web tools were switched off;
  - the prompt forbids using "the authors' implementation or any other matching code, from the
    web or elsewhere";
  - the sandbox needed network access for the model API itself, so we read its full
    transcripts: it never accessed the network.

  For a stricter setup, allow only the model API through a firewall.
- **The task prompt, in full:**

  > main.pdf in this folder (main.txt is its text) is the paper "Gabow's O(√n m) Maximum
  > Cardinality Matching Algorithm, Revisited" by Kurt Mehlhorn and Romina Nobahari. Implement
  > exactly the algorithm of this paper in C++: each iteration runs Part I (Section 2), Part II
  > and Part III (Section 3) and augments a maximal set of edge-disjoint shortest augmenting
  > paths, and the iterations go on until no augmenting path is left, starting from the empty
  > matching as the paper does. Do not add other algorithms or heuristics, such as a greedy
  > initial matching. Write the code yourself from the paper: do not use the authors'
  > implementation or any other matching code, from the web or elsewhere.
  >
  > statement.md gives the problem, the input and output formats and how an answer is checked.
  > Write src/ with the source and src/build.sh, which builds it and makes an executable named
  > solver in that folder, run as `solver INPUT OUTPUT`. The build runs as `sh build.sh` in a
  > copy of src/, with /toolchain/bin (gcc and g++ 16.2, make, CMake) first on the PATH and
  > without network. The program runs on one core, without network, and must give a correct
  > answer on every input in the statement's format, large ones included (graphs with millions
  > of edges; deep recursion can overflow the stack).
  >
  > Test the program yourself before you finish: on many small graphs of several kinds against
  > a brute-force maximum matching, and on large graphs (around a million edges, of several
  > kinds) for correctness and speed.
  >
  > Also write NOTES.md: which part of the code implements which part of the paper (sections,
  > figures and lemmas), each point where the paper leaves a choice open and the choice you
  > made, and what your tests showed.

- **What it delivered** (`code/1-claude-fable/`):
  - about 1,700 lines of C++;
  - its own tests;
  - `NOTES.md`, which will interest you most. It maps every section, figure and lemma to the
    code, and lists the 14 places where it found the paper leaves a choice open, with the
    choice it made. It reported no errors in the paper.
- **How it checked its work:**
  - its program replays the example of Figure 3 exactly: the breakthrough in phase 7, every lcp
    value, the two blossoms, and the augmenting path of length 13;
  - on small graphs, it compares Part I with an enumeration of all alternating paths (Lemma 7);
  - on its version of your chain family, the number of iterations grows like √n, as the paper
    reports.

## How we measured

- **Machine:** Intel Xeon Gold 6240R (24 cores, 2.4 GHz), shared with other jobs. Each run was
  pinned to a core of its own, with 4 runs at a time, 3 runs per graph.
- **Time:** the CPU time of the process (user + system), with reading the input and writing the
  output included. The limit was 300 s per run, and a run over it counts as 300 s.
- **Variation:** the three runs of a graph differed by 2% at the median and by at most 18%.
- **Compiler:** gcc 16.2 at `-O2` for all three programs.
- **Checking:** every output was checked by an independent checker. It tests that every pair is
  an edge, that no node is matched twice, and that an Edmonds search from all unmatched nodes
  finds no augmenting path (Berge). The three programs found matchings of the same size on
  every graph (Gabow (ADM) wherever it finished).

## Caveats

1. **LEDA.** Your two programs are compiled unchanged, but against our own small stand-in for
   LEDA (`leda_shim.h`), since we do not have LEDA. The stand-in matters: our first version,
   with `std::list` on `malloc`, made them take 26-45% longer. With real LEDA your programs
   may be faster or slower than here. Timing them with LEDA on these graphs would make the
   comparison fairer, and `benchmark/` regenerates every graph.
2. **Different settings.** Your programs ran `solve()` with its default arguments, as in your
   timing programs: a greedy initial matching and `heur = true`. Claude's program does exactly
   what the paper describes: an empty start and no heuristics.
3. **Engineering beyond the paper.** Claude's program contains engineering that the paper does
   not describe, listed in `NOTES.md` §3: it moves the vertex data into traversal order when the
   input numbering is scattered, uses 2 MB pages, and skips two scans that provably find
   nothing. According to its notes and tests, none of these changes which steps the algorithm
   executes, or their order.
4. **No independent review yet.** That the code implements exactly the paper's algorithm rests
   on its own notes and tests, and on our checker for the results. No human and no second LLM
   has yet reviewed the code against the paper. That review is the natural next step: a
   separate model that reads the paper and the code and reports every deviation.
5. **One scale so far.** We have only run the 10⁶ scale. The 10⁷ graphs are built but not yet
   timed.

## What is in this package

| path | content |
|---|---|
| `report.md`, `figure.png`, `figure.pdf` | this report and its figure |
| `results.csv` | the data of the table, with each run |
| `code/1-claude-fable/` | Claude's program, its `NOTES.md` and its tests |
| `code/2-mehlhorn-nobahari-revised/` | `GabowRevised.h` unchanged, with our LEDA stand-in, `main.cpp` and `build.sh` |
| `code/3-gabow-ansaripour-danaei-mehlhorn/` | `GabowBeautified.h` unchanged, with the same stand-in |
| `llm-call/` | the prompts given to Claude Fable 5.2, the problem statement it saw, the launcher, and how it was called |
| `benchmark/` | the instance generator and downloader (`build.py`), the checker (`check.cpp`), and the instance list with maximum matching sizes (`MANIFEST.json`) |
