# Negative-weight shortest-path instances

`data/` is the collection: 10 families at 4 scales (m, the number of arcs, about 10⁴, 10⁵, 10⁶ and
10⁷), two instances of each, 80 in all (about 4.6 GB). `train/` is what the search evaluates: the
20 instances of one scale (m about 10⁶), as second names (hard links) of data/'s files. Each
instance is a card `<id>.md` (tracked) and a graph `<id>.sp` (built here, never tracked), with id
`<family>-<scale>-<instance>`, e.g. `bad-gor-1e6-2`; `README.md` beside them (a copy of
`README-instances.md`) states the problem. Only train/ counts. The proposer reads neither folder,
only train/README.md, and tests on graphs of its own. Build them once per checkout, after
the toolchain (`toolchain/install.sh`):

```bash
python3 datasets/negsssp/build.py              # data/, train/, bin/{spgrid,sprand,spacyc,check}
python3 datasets/negsssp/build.py --only 1e4   # one scale (or instance ids)
python3 datasets/negsssp/build.py --record     # after changing a recipe: new sizes and digests
```

Every recipe is deterministic, and a build compares each file's SHA-256 with `MANIFEST.json`
(about 25 minutes, most of it the 10⁷ graphs of the Python generators). The files hold only the
`p`, `n` and `a` lines of the DIMACS shortest-path format (`README-instances.md`); the comment and
title lines of SPLIB's output are dropped, so a program cannot read a family's name or parameters
from its input, and a run sees its instance as `/input/graph.sp`.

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

## The families

| family | recipe at m arcs | negative cycle |
| --- | --- | --- |
| grid-nhard (SPGRID, NH grids) | m/254 layers of 32 nodes | no |
| acyc-neg (SPACYC, lengths −10000 .. 0) | m/16 nodes | no |
| rand-pot (SPRAND with potentials 0 .. 10⁶) | m/4 nodes | no |
| rand-nc (SPRAND, lengths −4000 .. 28000, Rand-5 style) | m/5 nodes | yes, many |
| bad-bfct (CGGTW 2009) | k = m/5 | no |
| bad-gor (CGGTW 2009) | k = m/3 | no |
| aug-gor (SEA 2025) | BAD-GOR with k = m/18, five times as many random arcs | no |
| aug-rd (SEA 2025) | BAD-RD with k = m/18, the same | no |
| planted-long | SPRAND, m/4 nodes, one cycle of n/256 nodes of length −1 | yes, one, hidden |
| planted-zero | the same with a cycle of length 0 | no |

The two instances of a family at a scale differ in their generator's seed; BAD-BFCT and BAD-GOR
have no randomness, so their second instance is the first with its nodes renumbered at random.
`MANIFEST.json` gives each instance's recipe, n, m, source, size and digest, and which are in
train/. A plain Bellman–Ford–Moore (`ui/demo/program`) is quadratic on the hard families, and the
search's programs must be near-linear (README.md, "The guarantee check"); the 10⁷ instances are
there to show how a program scales. Not included: the DIMACS road networks with potential shifts
of the SEA 2025 paper (USA-1/10/100), whose site was unreachable from stiefel; a road graph placed
by hand could be added as one more family.

## The checker

`check.cpp` (bin/check after a build) checks an output against its graph without any reference
answer (`README-instances.md`, "How an answer is checked"): distances by feasibility (no arc lowers a
value), the reachable nodes and a tree of tight arcs from the source; a negative cycle by its arcs,
its length and its reachability. It prints one JSON line; the workflow's `run_program` step runs it
outside the sandbox. `tests/test_program.py` checks it on small graphs.
