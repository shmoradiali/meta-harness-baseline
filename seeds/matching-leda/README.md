# Base program: the LEDA library's maximum cardinality matching

`src/_mc_matching.cpp` is the LEDA library's own matching code, LEDA 7.0's `_mc_matching.c`
(© Algorithmic Solutions Software GmbH). It is "LEDA's Matching Algorithm" on the companion page of
Mehlhorn and Nobahari's paper, https://people.mpi-inf.mpg.de/~mehlhorn/_mc_matching.cpp, downloaded
2026-11-25 (SHA-256 `0c46b8b95f1af274d3b929343a3052ea74163f295668aec5bb610d36b381e4d7`). The file is
unchanged.

The algorithm is `MAX_CARD_MATCHING`, Edmonds' algorithm.
- With `heur = 1` it first takes a greedy matching: the edges in creation order, each taken if both
  of its endpoints are free.
- It then grows one alternating tree from every free vertex in turn. The tree grows breadth-first,
  with blossoms shrunk in a `node_partition`.
- On a breakthrough it augments, then unlabels the tree and dissolves its blossoms. A tree without a
  breakthrough keeps its labels.
- At the end it computes an odd-set cover, a certificate of optimality.

It was added on 2026-11-26 at the user's request: LEDA's own matching, beside the other programs, in the
search's comparisons. The search's proposer does not read it, and it is not part of the speedups' base
(`workflows/matching-search.yaml`).

LEDA is not available here (it is a commercial library), so, as for `seeds/matching-revised` and
`seeds/matching-gabow`, the file is compiled against a stand-in for LEDA:

- `src/leda_shim.h`: a copy of the stand-in of `seeds/matching-revised`, with what this file needs
  besides:
  - `node_slist`, a queue of nodes;
  - LEDA's `string`, `leda_max` and `cerr`;
  - the global `source(e)` and `target(e)`;
  - a node or an edge made from `NULL` or `0`, and `graph::is_directed`;
  - `list::reverse_items` and `list::conc`;
  - the `LEDA_BEGIN_NAMESPACE` macros;
  - `GRAPH<N, E>`. That one exists only so that the file compiles: it serves the overload for
    undirected graphs, which a graph here (directed, as LEDA's by default) never takes, and it stops
    the program if it were ever used.
- `src/LEDA/`: the headers the file includes, each pointing to the stand-in. `LEDA/graph/mc_matching.h`
  declares the functions.
- `src/main.cpp`: reads the DIMACS input, builds the graph as LEDA would hold it (every edge line an
  edge, in input order), and calls `MAX_CARD_MATCHING(G, OSC, 1)`, as the authors' timing program
  `KurtTest.cpp` calls it. It then writes the matching, and with a third argument the odd-set cover.
  The work runs on a thread with a large stack, because the path tracing is recursive.
- `src/build.sh`: `g++ -O2 -g -std=c++20 -I. main.cpp _mc_matching.cpp`.

Tested before its round 1 (scratch, 2026-11-26):
- On 600 random small graphs (loops, parallel edges, triangle chains, shuffled paths), every output was
  accepted by the checker, and every odd-set cover was a valid certificate: its bound equals the size
  of the matching.
- On the 36 instances of 10^4 and 10^5 edges, every output was accepted.
