# planted-few

A random network (SPRAND, or an SPGRID grid) with planted cycles of length 0 but one arc of -1 or 0 each, whose lengths are then changed by random node potentials and whose arcs are shuffled (in the style of Cherkassky and Goldberg 1999's families with few long or Hamiltonian negative cycles).

- Graph: `planted-few.sp`, 65537 nodes, 212992 arcs, source 65537
- Recipe: `spgrid 256 256 35 -cl32000 -cm0; 4 cycles of 4096 nodes, length -1 each; potentials 0 .. 1000000`
