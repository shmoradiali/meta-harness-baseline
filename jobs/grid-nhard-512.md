# grid-nhard-512

SPGRID hard grids with negative inter-layer arcs (Cherkassky, Goldberg and Radzik 1996: the NH grids): layers of 32 nodes on a cycle with 64 more arcs, each node with 5 arcs of length -10000 .. -1000 to the layer 5 ahead.

- Graph: `grid-nhard-512.sp`, 16385 nodes, 129344 arcs, source 16385
- Recipe: `spgrid 512 32 211 -cc -cl1 -cm1 -ax64 -im-10000 -il-1000 -ix5 -ih5 -in0`
