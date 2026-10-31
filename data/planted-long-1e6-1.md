# planted-long-1e6-1

An SPRAND network with one planted cycle of zero-length arcs but one of -1 (a negative cycle of n/256 nodes), whose lengths are then changed by random node potentials and whose arcs are shuffled (in the style of Cherkassky and Goldberg 1999's families with few long negative cycles).

- Graph: `planted-long-1e6-1.sp`, 250000 nodes, 1000000 arcs, source 1
- Scale: m about 1,000,000 (instance 1 of 2)
- Recipe: `sprand 250000 999024 16043 -ll32000 -cl1; 1 cycle of 976 nodes, length -1; potentials 0 .. 1000000`
