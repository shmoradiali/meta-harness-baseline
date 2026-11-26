# Base program: the revisited paper's algorithm, written by Claude Fable 5.2

`src/` was written on 2026-11-25 by Claude Fable 5.2 (`claude-fable-5-2`, effort max, Claude Code
2.1.322, through the user's API endpoint with the label `meta-harness-code/matching base-fable`),
told to implement exactly the algorithm of Mehlhorn and Nobahari, "Gabow's O(√n m) Maximum
Cardinality Matching Algorithm, Revisited" (main.pdf), from the paper alone. `NOTES.md` is its
map from the code to the paper (sections, figures, lemmas), the choices the paper leaves open,
what it added and its tests; `tests/` are its tests (a brute-force stress test, the paper's
Figure 3, a checker, a generator, large graphs). Nothing here was changed afterwards.

How it was made (the scripts and logs are in ~/.cache/mh-private/matching/fable-gen/, not in the
repository):

- The session ran in a bubblewrap sandbox that saw only its working folder (main.pdf, its text,
  and the problem statement, `datasets/matching/README-instances.md`), the toolchain at
  /toolchain and the system: not the repository, not the companion page's code downloaded for
  the other two bases, not the home folder. WebFetch and WebSearch were turned off and the
  prompt said not to use the authors' implementation or any other matching code, so that this
  base is an implementation independent of seeds/matching-revised (the network itself was on,
  for the API).
- The prompt (about 280 words) asked for exactly the paper's algorithm (Parts I-III per
  iteration until no augmenting path is left, from the empty matching, no other algorithms or
  heuristics such as a greedy start), the statement's input and output, `src/build.sh`, tests on
  small graphs against brute force and on graphs of about a million edges, and NOTES.md.
- It was resumed twice in the same session: once after the proxy answered 529 (overloaded)
  repeatedly, an hour in; and once with one fact about the evaluator, which the code search's
  proposer is told too: the profiled run preloads gperftools' libprofiler.so, which needs a
  dynamically linked executable, and maps samples to source lines with addr2line (-g). Its first
  build.sh linked statically. 201 turns in all, about 4 h, $142 at list prices ($17.89, $66.35,
  $58.01).

What it added beyond the paper (NOTES.md, section 3; it says none of them changes which steps run
or their order, and its tests compare the outputs with and without them): two skips of scans that
provably find nothing, the layout of the vertex records, moving the vertex data into traversal
order when the input numbering is scattered (`--layout=input` turns it off), and, unasked in the
last session, a request for 2 MB pages for its large arrays (`madvise`). It leaves out the
certificate of optimality (section 2.3) and stops Part I once 2Δ > n.
