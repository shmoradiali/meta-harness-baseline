# Reference answer (offline demo)

Induction on n. For n = 1 the graph has no edges and is a tree. For n > 1, a connected graph
contains a spanning tree: delete edges that lie on cycles until none is left; connectivity is kept
because an edge on a cycle is never a bridge. A tree on n vertices has a leaf, and removing it leaves
a tree on n - 1 vertices, so by induction a tree has exactly n - 1 edges. Hence the graph has at
least n - 1 edges, and exactly n - 1 only when no edge was deleted, that is, when it is a tree.
