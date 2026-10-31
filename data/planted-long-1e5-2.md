# planted-long-1e5-2

An SPRAND network with one planted cycle of zero-length arcs but one of -1 (a negative cycle of n/256 nodes), whose lengths are then changed by random node potentials and whose arcs are shuffled (in the style of Cherkassky and Goldberg 1999's families with few long negative cycles).

- Graph: `planted-long-1e5-2.sp`, 25000 nodes, 100000 arcs, source 1
- Scale: m about 100,000 (instance 2 of 2)
- Recipe: `sprand 25000 99903 16025 -ll32000 -cl1; 1 cycle of 97 nodes, length -1; potentials 0 .. 1000000`
