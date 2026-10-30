# grid-nhard-256

SPGRID hard grids with negative inter-layer arcs (Cherkassky, Goldberg and Radzik 1996: the NH grids): layers of 32 nodes on a cycle with 64 more arcs, each node with 5 arcs of length -10000 .. -1000 to the layer 5 ahead.

- Graph: `grid-nhard-256.sp`, 8193 nodes, 63808 arcs, source 8193
- Recipe: `spgrid 256 32 111 -cc -cl1 -cm1 -ax64 -im-10000 -il-1000 -ix5 -ih5 -in0`
