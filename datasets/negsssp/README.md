# Negative-weight shortest-path instances

The 27 instances in `jobs/` (each a card `<id>.md`, tracked, and a graph `<id>.sp`, built here and
never tracked) and the evaluator's checker. Build them once per checkout, after the toolchain
(`toolchain/install.sh`):

```bash
python3 datasets/negsssp/build.py            # jobs/*.sp, jobs/*.md, bin/{spgrid,sprand,spacyc,check}
python3 datasets/negsssp/build.py --only bad-gor planted-few
python3 datasets/negsssp/build.py --record   # after changing a recipe: new sizes and digests
```

Every recipe is deterministic, and a build compares each file's SHA-256 with `MANIFEST.json`
(about 1 minute, 254 MB). The files hold only the `p`, `n` and `a` lines of the DIMACS
shortest-path format (`jobs/README.md`); the comment and title lines of SPLIB's output are dropped,
so a program cannot read a family's name or parameters from its input.

## Where they come from

- **SPLIB 1.4** (`splib/`): the generators SPGRID, SPRAND and SPACYC of B. V. Cherkassky, A. V.
  Goldberg and T. Radzik, "Shortest paths algorithms: theory and experimental evaluation", Math.
  Programming 73 (1996) 129–174, copied unchanged from the mirror
  github.com/skvadrik/cherkassky_goldberg_radzik (commit cf72bb0, 2017; the original site
  avglab.com is unreachable from stiefel, and the Stony Brook mirror answers 403). Their copyright
  (`splib/COPYRIGHT`) allows use free of charge with acknowledgment.
- **BAD-BFCT, BAD-GOR, BAD-RD, BAD-RDB, BAD-DFS**: the worst-case graphs of B. V. Cherkassky, L.
  Georgiadis, A. V. Goldberg, R. E. Tarjan and R. F. Werneck, "Shortest-path feasibility
  algorithms: an experimental evaluation", ACM JEA 14 (2009), built as A. Cassis, A. Karrenbauer,
  A. Nusser and P. L. Rinaldi describe them in "Algorithm engineering of SSSP with negative edge
  weights", SEA 2025, appendix A (`build.py`: `bad_bfct` ... `bad_dfs`). The source is the node
  the construction starts from (the path's first node for BAD-BFCT, node 1 for the others).
- **AUG**: the same paper's augmented BAD graphs: nodes renumbered at random, and five times as
  many random arcs of one length W that keeps every cycle's mean length at least 1 (`augmented`).
- **Planted cycles** (this project's, in the style of Cherkassky and Goldberg, "Negative-cycle
  detection algorithms", Math. Programming 85 (1999), whose exact generator inputs are not
  available): an SPRAND network or an SPGRID grid with nonnegative lengths, cycles of zero-length
  arcs added with one arc of −1 (a negative cycle) or 0 (a zero cycle, which must not be reported),
  then random node potentials in 0 .. 10⁶ (each arc's length l + p(u) − p(v): every cycle keeps its
  length, while most arcs look negative), and the arcs shuffled (`planted`, `potentials`,
  `shuffled`).

## The instances

Sizes were set against the seed (`seeds/baseline`, Bellman–Ford–Moore with a FIFO queue) so that
it takes from about 0.3 s to about 30 s on each, timed alone on one core of stiefel (2026-10-30).

| family | instances | negative cycle | seed |
| --- | --- | --- | --- |
| grid-nhard (SPGRID, NH grids) | 256, 512, 1024 layers of 32 | no | 0.8 – 13 s |
| acyc-neg (SPACYC, lengths −10000 .. 0) | 8k, 16k, 32k nodes, 16 arcs per node | no | 1.5 – 19 s |
| acyc-mix (SPACYC, P2N) | lower bound −3000, −6000 | no | 0.4 – 6 s |
| rand-pot (SPRAND with potentials) | 128k nodes / 512k arcs, 1M / 4M | no | 2 – 32 s |
| rand-nc (SPRAND, Rand-5 style) | lower bound −4000, −64000 | yes | 0.8 – 2.4 s |
| grid-sq-nc (SPGRID square, negative in-layer arcs) | 512 × 512 | yes | 0.7 s |
| bad-* (CGGTW 2009) | bfct, gor, rd, rdb, dfs | no | 1 – 17 s |
| aug-* (SEA 2025) | bfct, gor, rd, rdb, dfs | no | 7 – 17 s |
| planted | long (1000 nodes, −1), zero (1000 nodes, 0), few (4 × 4096, −1), ham (Hamiltonian, −1) | 3 of 4 | 0.4 – 3.4 s |

`MANIFEST.json` gives each instance's recipe, n, m, source, size and digest. Not included: the
DIMACS road networks with potential shifts of the SEA 2025 paper (USA-1/10/100): the DIMACS site
was unreachable from stiefel. A road graph placed by hand could be added as one more recipe.

## The checker

`check.cpp` (bin/check after a build) checks an output against its graph without any reference
answer (`jobs/README.md`, "How an answer is checked"): distances by feasibility (no arc lowers a
value), the reachable nodes and a tree of tight arcs from the source; a negative cycle by its arcs,
its length and its reachability. It prints one JSON line; the workflow's `run_program` step runs it
outside the sandbox. `tests/test_program.py` checks it on small graphs.
