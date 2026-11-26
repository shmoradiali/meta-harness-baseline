# Base program: an existing implementation of Gabow's algorithm

`src/GabowBeautified.h` is the implementation of Gabow's O(√n·m) maximum cardinality matching
algorithm (H. N. Gabow, "The weighted matching approach to maximum cardinality matching",
Fundamenta Informaticae 154, 2017) by M. Ansaripour, A. Danaei and K. Mehlhorn ("Gabow's
Cardinality Matching Algorithm in General Graphs: Implementation and Experiments",
arXiv:2409.14849, 2024): "The Program (extracted from 1)" on the companion page of Mehlhorn and
Nobahari's paper (main.pdf), https://people.mpi-inf.mpg.de/~mehlhorn/GabowBeautified.h, downloaded
2026-11-25, SHA-256 d770736c8378a566ca1106ec66b96af6710b71e80af0006e8eb630e89acf33e5. The file is
unchanged.

It is written against LEDA, which is not available here. What was added to fit the experiment:

- `src/leda_shim.h`: the parts of LEDA the file uses (graph, node, edge, nil, node_array,
  edge_array, node_partition, list, stack, array, the forall macros), on the C++ standard library.
  `forall_inout_edges(e, v)` visits v's out-edges, then its in-edges, each in creation order, as
  LEDA does. List cells come from free lists of fixed-size cells that are never given back to the
  system, as with LEDA's memory manager. (The first version used `std::list` on plain malloc: in
  its round 1 of 2026-11-25, now in `archive/deleted-runs/matching-gabow-20261125-115835`, a third
  or more of the CPU time of the slow instances went to glibc shrinking and regrowing its heap,
  `__default_morecore`, whenever the lists were cleared and filled again.)
- `src/main.cpp`: reads the input (DIMACS edge format), builds the graph as LEDA would hold it
  (every edge line an edge, in input order, loops and parallel edges included), calls
  `G_card_matching::solve(OSC, iterations)` with its default arguments (as in the authors' timing
  programs: a greedy initial matching, and LEDA's matching algorithm with the Kececioglu-Pecqueur
  heuristics to finish off once few augmentations are left, `heur = true`), and writes the
  matching. It runs the work on a thread with a 16 GiB stack (reserved lazily), because the
  searches are recursive.
- `src/build.sh`: `g++ -O2 -g -std=c++20`.

Tested before round 1 (scratch, 2026-11-25): on 600 random small graphs (loops, parallel edges,
triangle chains, paths) and the 10^4 instances, every output was accepted by the checker and the
odd-set cover that `solve` returns was a valid certificate of optimality.
