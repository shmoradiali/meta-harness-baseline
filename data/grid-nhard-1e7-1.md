# grid-nhard-1e7-1

SPGRID hard grids with negative inter-layer arcs (Cherkassky, Goldberg and Radzik 1996: the NH grids): layers of 32 nodes on a cycle with 64 more arcs, each node with 5 arcs of length -10000 .. -1000 to the layer 5 ahead.

- Graph: `grid-nhard-1e7-1.sp`, 1258369 nodes, 10065216 arcs, source 1258369
- Scale: m about 10,000,000 (instance 1 of 2)
- Recipe: `spgrid 39324 32 63 -cc -cl1 -cm1 -ax64 -im-10000 -il-1000 -ix5 -ih5 -in0`
