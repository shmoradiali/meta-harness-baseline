# planted-long

A random network (SPRAND, or an SPGRID grid) with planted cycles of length 0 but one arc of -1 or 0 each, whose lengths are then changed by random node potentials and whose arcs are shuffled (in the style of Cherkassky and Goldberg 1999's families with few long or Hamiltonian negative cycles).

- Graph: `planted-long.sp`, 262144 nodes, 1049576 arcs, source 1
- Recipe: `sprand 262144 1048576 31 -ll32000 -cl1; 1 cycle of 1000 nodes, length -1; potentials 0 .. 1000000`
