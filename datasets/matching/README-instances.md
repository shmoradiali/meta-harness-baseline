# Maximum cardinality matching in general graphs

Each instance is an undirected graph, not necessarily bipartite. The program must find a maximum
matching: a set of edges, no two of which share an endpoint, with as many edges as possible.

## Input

A text file in the edge format of the DIMACS challenges:

```
p edge N M
e U V
...
```

`p edge N M` comes first: the nodes are 1 to N and there are M edge lines. Each `e U V` line is an
edge between nodes U and V. N and M fit in 32-bit signed integers. There may be several edges
between the same two nodes, and edges from a node to itself (such an edge cannot be in a
matching).

## Output

The program is run as `solver INPUT OUTPUT` and writes OUTPUT: the word `matching`, the number K
of edges in the matching, and then the K edges, each as its two nodes `U V`, all separated by
white space. Each pair must be an edge of the graph, no node may be in two pairs, and K must be
the size of a maximum matching.

## How an answer is checked

The checker needs no reference answer. It checks that every pair is an edge of the graph and that
no node is in two pairs, and then that the matching is maximum: by Berge's theorem, a matching is
maximum exactly when no augmenting path exists, and the checker searches for one with Edmonds'
blossom shrinking, from all unmatched nodes at once.
