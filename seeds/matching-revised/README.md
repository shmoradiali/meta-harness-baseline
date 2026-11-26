# Base program: Mehlhorn and Nobahari's implementation of the revised algorithm

`src/GabowRevised.h` is the implementation that K. Mehlhorn and R. Nobahari link from their paper
"Gabow's O(√n m) Maximum Cardinality Matching Algorithm, Revisited" (main.pdf): "Revised Gabow
Implementation" on its companion page,
https://people.mpi-inf.mpg.de/~mehlhorn/CompanionPageGenMatchingImplementation.html
(https://people.mpi-inf.mpg.de/~mehlhorn/GabowRevised.h, downloaded 2026-11-25, SHA-256
ab512f1759a49bd9b4c04b8e3be6716b19bf9688c6a7fa2ce8793af70f73c764). The file is unchanged.

It is written against LEDA, which is not available here; `src/leda_shim.h`, `src/main.cpp` and
`src/build.sh` are the same as for seeds/matching-gabow (see its README.md; the round 1 with the
first, malloc-based shim is in `archive/deleted-runs/matching-revised-20261125-115835`): the class is
`G_card_matching_GR`, and `solve(OSC, iterations)` runs with its default arguments, which, like
the authors' timing programs, start from a greedy matching and finish off with the DFS search of
LEDA's matching algorithm with the Kececioglu-Pecqueur heuristics (`heur = true`), neither of
which the paper describes.

Tested before round 1 (scratch, 2026-11-25): on 600 random small graphs and the 10^4 instances,
every output was accepted by the checker and the odd-set cover that `solve` returns was a valid
certificate of optimality.
