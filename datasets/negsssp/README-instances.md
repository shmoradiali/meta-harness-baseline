# Shortest paths with negative arc lengths

Each instance is a directed graph with integer arc lengths, some of them negative, and a source
node. The program must find the shortest-path distance from the source to every node, or, when a
cycle of negative length can be reached from the source, report one such cycle.

`<id>.sp` holds the graph and `<id>.md` says what kind of graph it is and how it was made.

## Input

A text file in the shortest-paths format of the DIMACS challenges:

```
p sp N M
n S
a U V W
...
```

`p sp N M` comes first: the nodes are 1 to N and there are M arc lines. `n S` names the source.
Each `a U V W` line is an arc from U to V of length W, a 32-bit signed integer. There may be
several arcs between the same two nodes, and arcs from a node to itself. Distances can need 64
bits.

## Output

The program is run as `solver INPUT OUTPUT` and writes OUTPUT.

When no negative cycle can be reached from the source, OUTPUT holds the word `distances` and then
N values separated by white space: the distance from the source to node 1, 2, ..., N, or `inf` for
a node the source does not reach.

When a negative cycle can be reached from the source, OUTPUT holds the word `negative-cycle` and
then the nodes of one such cycle in order, each node once: for the cycle v1 → v2 → ... → vk → v1,
the numbers `v1 v2 ... vk`. Each step must be an arc of the graph, and the cycle's length (each
step taken at its shortest arc) must be negative.

## How an answer is checked

The checker needs no reference answer. Distances are correct when the source's value is 0, the
finite values are exactly those of the reachable nodes, no arc u → v has d(v) > d(u) + w, and the
arcs with d(v) = d(u) + w lead from the source to every reachable node. A cycle is correct when
its arcs exist, its length is negative and the source reaches it.
