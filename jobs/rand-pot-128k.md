# rand-pot-128k

SPRAND random networks (a cycle through every node and random arcs) whose positive lengths are changed by random node potentials, so that many are negative and no cycle is (Cherkassky, Goldberg and Radzik 1996: the P family).

- Graph: `rand-pot-128k.sp`, 131072 nodes, 524288 arcs, source 1
- Recipe: `sprand 131072 524288 961 -pl1000000 -cl1`
