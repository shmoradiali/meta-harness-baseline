# grid-nhard-1e5-2

SPGRID hard grids with negative inter-layer arcs (Cherkassky, Goldberg and Radzik 1996: the NH grids): layers of 32 nodes on a cycle with 64 more arcs, each node with 5 arcs of length -10000 .. -1000 to the layer 5 ahead.

- Graph: `grid-nhard-1e5-2.sp`, 12577 nodes, 98880 arcs, source 12577
- Scale: m about 100,000 (instance 2 of 2)
- Recipe: `spgrid 393 32 25 -cc -cl1 -cm1 -ax64 -im-10000 -il-1000 -ix5 -ih5 -in0`
