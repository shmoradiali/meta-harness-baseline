# Maximum cardinality matching instances

`data-matching/` is the collection: 8 generated families at 4 scales (m, the number of edges, about
10⁴, 10⁵, 10⁶ and 10⁷), two instances of each, and 12 real-world graphs of SNAP at their own
sizes. `train-matching/` is what a run evaluates: the instances of one scale (m about 10⁶), as
second names (hard links) of data-matching/'s files: the 16 generated ones and the 6 SNAP graphs
of that size. Each instance is a card `<id>.md` (tracked) and a graph `<id>.edge` (built here,
never tracked), with id `<family>-<scale>-<instance>` (e.g. `tri-one-1e6-2`) or `snap-<name>`;
`README.md` beside them (a copy of `README-instances.md`) states the problem. Build them once per
checkout, after the toolchain (`toolchain/install.sh`):

```bash
python3 -I datasets/matching/build.py                 # data-matching/, train-matching/, bin/check
python3 -I datasets/matching/build.py --only 1e4      # one scale (or ids, families, "snap")
python3 -I datasets/matching/build.py --record        # after changing a recipe: new sizes and digests
```

Every recipe is deterministic, and a build compares each file's SHA-256 (and each SNAP download's)
with `MANIFEST.json`. The files hold only the `p` and `e` lines of the DIMACS edge format
(`README-instances.md`), so a program cannot read a family's name or parameters from its input, and
a run sees its instance as `/input/graph.edge`. `MANIFEST.json` also gives each instance's maximum
matching size (`maximum_matching`), set once independent checks agreed (below); the 10⁷ scale has
none yet.

## Where they come from

The usual benchmark of maximum cardinality matching in general graphs is the one of the First
DIMACS Implementation Challenge (1990-91, "Network flows and matching"), whose generators and
solvers (Gabow's algorithm by E. Rothberg, Micali-Vazirani by S. Crocker and by R. B. Mattingly and
N. P. Ritchey) are in `pub/netflow` of archive.dimacs.rutgers.edu (`netflow.tar`, SHA-256
fd0746ac0e40b50e5db01ca4bc7dd71ff58ac90df33aaaa028ec693d94540eb0, downloaded 2026-11-25). Later
studies reuse its families and add real-world graphs: Huang and Stein, "Extending search phases in
the Micali-Vazirani algorithm" (SEA 2017: random graphs, grids, the two triangle chains, SNAP);
Koana, Korenwein, Nichterlein, Niedermeier and Zschoche, "Data reduction for maximum matching on
real-world graphs" (arXiv:1806.09683: 44 SNAP graphs); and Ansaripour, Danaei and Mehlhorn,
"Gabow's cardinality matching algorithm in general graphs: implementation and experiments"
(arXiv:2409.14849), whose worst-case and random graphs the revisited paper (main.pdf, Table 1)
uses too. The collection takes from each:

- **DIMACS generators**, rewritten in Python in `build.py` with the same output (the Fortran
  ones) or the same distribution (random.c, which caps n at 10000): `random.c` (random graphs),
  `hardcard.f` (Gabow's hard graphs for Edmonds' algorithm), `t.f` and `tt.f` (chains of triangles
  joined at one or at three nodes). The challenge's geometric generators (`dcube.c`, `clusters.c`,
  `neighbor.c`, `fractals/`) make weighted instances, whose cardinality versions are trivial
  (bands of consecutive nodes), and are left out.
- **Huang and Stein's grids**: a square lattice with each edge kept with probability d/4 (d = 3).
- **The companion page's worst-case graphs** (people.mpi-inf.mpg.de/~mehlhorn, `mc_timing_short_chains.cpp`
  and `mc_timing_long_chains.cpp`): a complete graph with short chains, or short and long
  chains, attached to one of its nodes, nodes and edges in LEDA's order of creation.
- **SNAP** (snap.stanford.edu): the graphs of Koana et al. and Huang and Stein near each scale,
  made simple and undirected (loops dropped, each pair once, nodes renumbered 1..N by their SNAP
  ids). Their sizes match the published ones (e.g. amazon0302: 262,111 nodes, 899,792 edges).

A family with no randomness of its own (hardcard, the triangles, the chains) has as its second
instance the first one with its nodes renumbered and its edges shuffled at random (the companion
page's `permute`; Huang and Stein renumber their triangle chains in the same way).

## The families

| family | recipe at m edges | source |
| --- | --- | --- |
| rand-d3 | n = 2m/3, m distinct random edges | DIMACS random.c |
| rand-d8 | n = m/4, m distinct random edges (m = 4n) | DIMACS random.c; ADM24 and Table 1 |
| hardcard | k = √(m/8): K_{4k} with 2k pendant nodes, n = 6k | DIMACS hardcard.f (Gabow 1976) |
| tri-one | k = m/4 triangles joined by one edge each, n = 3k | DIMACS t.f |
| tri-three | k = m/6 triangles joined at all three nodes, n = 3k | DIMACS tt.f |
| grid-d3 | √(m/1.5) x √(m/1.5) lattice, each edge kept with probability 3/4 | Huang and Stein 2017 |
| chains-short | K_{√(4n)} and n/8 chains of 8 nodes at one node | companion page, mode 0 |
| chains-long | the same and chains of 10, 12, ..., 2√n nodes | companion page, mode 1 |
| snap-* | ca-GrQc, p2p-Gnutella08 (10⁴); ca-HepPh, email-Enron (10⁵); amazon0302, com-amazon, com-dblp, loc-gowalla, roadNet-PA, web-NotreDame (10⁶); as-skitter, soc-pokec (10⁷) | SNAP |

## The checker

`check.cpp` (bin/check after a build) checks an output against its graph without any reference
answer (`README-instances.md`, "How an answer is checked"): the pairs are distinct edges of the
graph sharing no node, and one search of Edmonds' algorithm from all unmatched nodes at once finds
no augmenting path, which by Berge's theorem makes the matching maximum. It prints one JSON line;
the workflow's `run_program` step runs it outside the sandbox. Before the first round
(2026-11-25) it was tested against a brute-force maximum matching on 3,000 random graphs of up to
13 nodes (loops and parallel edges included): it accepted every maximum matching and rejected
every smaller one and every malformed output. The maximum matching sizes in `MANIFEST.json`
(2026-11-25, the scales 10⁴ to 10⁶) are those on which the two companion page's programs
(seeds/matching-gabow and seeds/matching-revised) agreed, each output accepted by the checker and
each odd-set cover they return (the certificate of the revisited paper, section 2.3) checked
separately as a certificate; the SNAP sizes are also those of Koana et al.'s Table 4. On
snap-roadNet-PA, where Gabow's program did not finish in 93 CPU minutes, the size is the revised
program's, with its certificate, and the Fable program's (seeds/matching-fable), which agrees.
