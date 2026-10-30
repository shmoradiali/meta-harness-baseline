# planted-ham

A random network (SPRAND, or an SPGRID grid) with planted cycles of length 0 but one arc of -1 or 0 each, whose lengths are then changed by random node potentials and whose arcs are shuffled (in the style of Cherkassky and Goldberg 1999's families with few long or Hamiltonian negative cycles).

- Graph: `planted-ham.sp`, 65537 nodes, 262144 arcs, source 65537
- Recipe: `spgrid 256 256 37 -cl32000 -cm0; 1 cycle through every node but the source, length -1; potentials 0 .. 1000000`
