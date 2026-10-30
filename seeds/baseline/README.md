# The seed program

Round 1 evaluates this program; its mean time on each instance is the base of every later
round's speedup.

`solver.cpp` reads the graph with `fgets` and `sscanf`, stores it as arrays by tail node, and runs
the Bellman–Ford–Moore labeling method with a FIFO queue. Every N relaxations it looks for a cycle
in the parent graph (each labeled node points to the node that last lowered its label): such a
cycle is always negative, and while a negative cycle is reachable from the source the parent graph
keeps getting one, so the method stops either way. It writes the answer with `fprintf`.

It is correct on every instance and plain on purpose: its parser and its O(nm) worst case leave
room (a faster reader; a better queue discipline or Goldberg–Radzik; subtree disassembly for
cycles; an order for acyclic graphs; ...). `build.sh` compiles it with `-O2 -g`; `-g` lets the
profiles name source lines and costs nothing at run time.
