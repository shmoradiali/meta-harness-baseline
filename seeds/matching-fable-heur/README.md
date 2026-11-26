# Base program: Fable's implementation with the authors' two heuristics

The program of `seeds/matching-fable` (Claude Fable 5.2 at effort max, from Mehlhorn and Nobahari's
paper alone, told to implement exactly its algorithm: empty initial matching, no heuristics), with
the two heuristics that the authors' own implementations use, added by hand (Claude Opus 5.5 in a
Claude Code session, 2026-11-25, at the user's request): a fourth base program, so that round 1
separates the effect of the heuristics from that of the implementation. The authors' programs
(`seeds/matching-gabow`, `seeds/matching-revised`) call `solve()` with its default arguments
`heur = true, heur_factor = 1`, which gives them both heuristics; Fable's program has neither.

The two heuristics, as in `solve()`, `init()`, `find_aug_path()` and `find_path()` of
`GabowRevised.h` (`GabowBeautified.h` has the same code):

1. **Greedy initial matching** (`init()`): the edges in the order of the input, each taken if both
   of its endpoints are still free; self-loops skipped. `src/main.cpp` computes it and passes it to
   `Matcher::useAuthorsHeuristics`.
2. **Switch to single searches** (`heur`): before every iteration the run tests
   `iteration > 0.5 * heur_factor * (max_size - size)`, where `iteration` counts the iterations
   from 1 (this one included), `size` is the size of the current matching and
   `max_size = min(N / 2, 2 * size of the greedy matching)`, N the number of nodes of the `p` line
   (isolated nodes included, as in the authors' LEDA graph). When the test holds, the run leaves
   the iterations of the paper's algorithm: from every free vertex in turn (in the order of the
   names) one depth-first search with blossom shrinking looks for an augmenting path and augments
   it. The search structure of a search that fails stays labeled and later searches do not enter
   it; after the one pass the matching is maximum. The searches follow `find_aug_path` and
   `find_path` step by step (the first loop for a free neighbour, the grow steps, the blossom
   steps along forward edges, the order of the invocations), with explicit stacks instead of
   recursion, as everywhere else in Fable's program.

Everything else is Fable's code unchanged: `build.sh`, `blossom_sets.hpp` and `huge_pages.hpp`
are identical, and the iterations before the switch run the paper's Parts I-III exactly as in
`seeds/matching-fable` (Fable's stress tests already ran them from non-empty start matchings).
The changes, all marked in comments:

- `src/matching.hpp`, `src/matching.cpp`: `Matcher::useAuthorsHeuristics(mate, nodes, factor)`,
  the switch test at the top of each iteration in `run()`, and `finishWithSingleSearches`,
  `singleSearch`, `collectPath` (the single searches reuse fields that Parts I-III no longer need
  after the switch: the labels, `par`, `dbase`, `evt`, `brx`/`bry`); the snapshot used when the
  solver moves its memory layout carries the switch's settings; three test-only coverage counters.
- `src/main.cpp`: the greedy matching, the call, a hidden test option `--heur-factor=F` (default 1;
  0 switches at once, a huge value never), and three lines of `--stats`.

Tested before round 1 (scratch `~/.cache/mh-private/matching/heur`, 2026-11-25):

- In-process stress test (`tests/heur_stress.cpp` there, built with Fable's assertions
  `-DMCM_CHECK` and Fable's graph generators and oracle): 1,000,000 graphs with n <= 22 against a
  brute-force maximum matching, 3,500,000 with 23 <= n <= 300 and 80,000 with 300 <= n <= 3000
  against Fable's independent Edmonds oracle; switch factors 0, 0.1, 0.5, 1, 2 and never; a third
  of the cases also moved to a random renumbering after 0 to 3 iterations (as the solver does for
  its memory layout) and had to give the same matching and switch at the same iteration; small
  counter limits now and then (the reset of the even-times). Every graph passed; the single
  searches made millions of blossom steps and lifted hundreds of thousands of paths through
  blossoms. (Fable's random generator gives seed k+1 the stream of seed k shifted by one draw, so
  runs with nearby seeds largely repeat each other's graphs; the counts above include 300,000,
  1,500,000 and 30,000 graphs from seeds 2^40 apart, the rest from nearby seeds.)
- Fable's own tests of the executable (`run_small.sh`, `run_large.sh ... layouts`): 11 format
  corner cases and 3000 small generated graphs; 34 large graphs (1 to 10 million edges, deep
  paths, nested blossoms), all maximum by Fable's checker and the same answer in all three memory
  layouts.
- The 22 instances of `train-matching/`: every output accepted by `datasets/matching/bin/check`,
  with the same sizes as Fable's program.

Round 1 (`runs/matching-fable-heur`, 2026-11-25 15:29-15:31, cores 12-15, after the round 1 of
`matching-fable` had ended): 66 of 66 runs correct, geomean 0.963 s (Fable's program: 0.989 s).
