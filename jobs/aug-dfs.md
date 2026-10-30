# aug-dfs

An AUG variant (Cassis, Karrenbauer, Nusser and Rinaldi, SEA 2025) of a BAD graph: nodes renumbered at random and five times as many random arcs of one large length, which make cycles but no negative one.

- Graph: `aug-dfs.sp`, 20000 nodes, 239982 arcs, source 9195
- Recipe: `augmented(bad_dfs(k=10000), seed 25)`
