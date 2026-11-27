# Code meta-harness

This project searches for a faster program. A proposer (a Codex model) writes a program; a checker
(another model) reviews its running-time guarantee and sends a rejected program back; the
evaluator builds an accepted one, runs it on a set of instances, times every run, checks every
output, and records where the time goes; in the next round the proposer reads those records and
writes another program. The current task is **single-source shortest paths with negative arc
lengths**: the distances from a source to every node, or a negative cycle the source reaches.

Before you run experiments, read `EXPERIMENT-NOTES.md`: what distorts measurements on a real
machine, and how to write an experiment with this repository. Add what you learn to it.

It is the `code` branch of the meta-harness repository, made from the `matharena` branch's
checkout of 2026-10-29: the runner, the workflow file's format, the records and the web UI are
the same. What differs is what a round evaluates:

| | harness search (matharena) | code search (this branch) |
| --- | --- | --- |
| candidate | `harness.py`, a program that drives a base model | `src/` with `build.sh`, which makes `solver` |
| round 1 | the seed harness | the proposer's first program (there is no seed) |
| before evaluation | nothing | a checker model reviews the program's running-time guarantee; a rejection goes back to the proposer |
| a run | the harness and its model on one problem | `solver INPUT OUTPUT` on one graph, on one pinned core |
| grading | an LLM judge against a reference | a checker program that needs no reference (the answer proves itself) |
| cost | weighted tokens | CPU seconds (wall-clock recorded too) |
| a run's trajectory | its Codex sessions | its time, CPU time, memory, verdict and output; per instance a CPU profile (functions, source lines, call paths) |
| jobs | math problems (`.md`) | graphs (`<id>.sp`) with a card each (`<id>.md`): `train/` evaluated, `data/` the whole collection |
| goal | the highest expected score | the shortest time (geometric mean over the instances) |

## Quick start

From the repository folder (`/home/jyonggang/meta-harness-code` on stiefel):

```bash
toolchain/install.sh                          # once per machine: ~/.local/share/mhc-toolchain
python3 datasets/negsssp/build.py             # once per checkout: data/, train/, the checker (13 min)
. ~/.config/meta-harness/cost-opt.env         # PATH with the Codex CLI; the API key file
.venv/bin/python -B runner/run.py check       # no model call
.venv/bin/python -B runner/run.py search --pause-after 1   # round 1, then a planned pause
.venv/bin/python -B runner/run.py search      # go on
.venv/bin/python -B ui/web_ui.py              # the web UI (ui/README.md)
```

The checkout's `.venv` is the system Python 3.12 with its packages (`python3 -m venv
--without-pip --system-site-packages .venv`, as on the matharena checkout): the runner needs only
PyYAML.

## The program

`src/build.sh` is run as `sh build.sh` in a copy of `src/` (the toolchain's `bin/` first on
PATH, no network, at most `limits.build_timeout_seconds`) and must make an executable `solver`.
The evaluator runs it as `solver INPUT OUTPUT`: INPUT is a graph in the DIMACS shortest-path
format, and OUTPUT gets `distances` and the N distances (`inf` for an unreachable node), or
`negative-cycle` and the nodes of one negative cycle in order. `datasets/negsssp/README-instances.md`
(copied to `train/README.md`) states the problem; the proposer reads that copy alone, none of the
graphs.

## A round

`workflows/workflow.yaml`, flow `search`:

1. **Propose** (step `proposal`): the proposer writes `src/` and `rationale.md`, from round 1 on,
   in one Codex thread that continues across rounds (`prompts/proposer.md`). Round 1 has the same
   prompt and no records yet.
2. **Check the guarantee** (step `guarantee`, below). A rejection leads to **Revise** (step
   `proposal` again, in the same thread, with the reasons) and back to the check, until the checker
   accepts.
3. **Evaluate**: `harness` freezes the program (`rounds/NN/harness/`; the step keeps its name for
   the UI); `build` builds it once (`runner/program.py`, kind `build`; `rounds/NN/build/build-001/`
   holds `build.log`, `result.json` and `program/`); `evaluation` runs every instance of `train/`
   k = 3 times (kind `run_program`, step `solver`): each run in a bubblewrap sandbox (no network;
   the system's `/usr` and `/etc`, the toolchain and the program read-only; the input read-only as
   `/input/graph.sp`, so that its name says nothing; a fresh working folder on the local disk; no
   environment variable of the runner's), pinned to a core of its own by `launch_timed.py`, which
   first keeps the core busy until it runs at speed (the warm-up, below), then times it from the
   fork until the last process it started has ended and sums the CPU time of all of them. The checker program (`datasets/negsssp/bin/check`, trusted, outside the sandbox) checks
   the output, of which only the first 4 KB is kept. Step `profile` runs each instance once more,
   profiled (rep 1, when its timed run ended normally), and step `result` scores the run.

Runs go 4 at once (`evaluation.parallel`), each pinned to its own core (`runner.program.cpus`:
every core but 0 and 1). Pinning reserves nothing: other work on the machine still shares the
cores and the L3 cache, and runs at once slow each other (6 at once made a run about 1.7 times
slower than alone), so keep the parallelism fixed across the rounds you compare, and keep other
heavy work, such as a harness search, off the machine while a round is evaluated.

The warm-up (since 2026-11-27). An idle core runs at a low clock, and once it is busy the processor
takes tens to hundreds of milliseconds to raise it. On stiefel the clock goes from 1 GHz to 3.7 GHz
in 40-340 ms, and a program that needs 1.3 ms took 3.5 ms. So before the fork, the launcher keeps
the run's core busy, untimed, and reads its clock (`scaling_cur_freq`, bound read-only into the
sandbox) every 5 ms, for `runner.program.warmup_seconds` (1) at most:
- with `runner.program.warmup_mhz: auto` (the default), until the clock is above the core's base
  clock and has stopped rising;
- with a number of MHz, until the clock reaches it;
- with 0, there is no warm-up.

On stiefel it takes about 50 ms. A run's `result.json` records it (`warmup`: the seconds, and the
clock reached). What it cannot remove are turbo's variations and the runs' effect on each other
(`EXPERIMENT-NOTES.md`).

The machine watch (since 2026-11-27, `runner/machine.py`; off unless a workflow sets it). On a
shared machine, other users' work slows the timed runs. With
`runner.program.machine_watch.hold_above_cores: N`:
- The runner measures, once a second, how many cores everything else on the machine keeps busy:
  the machine's CPU time less the runner's own, from cgroup v2 accounting, which needs no
  privilege. Start the runner in a cgroup of its own for this
  (`systemd-run --user --scope -- .venv/bin/python -B runner/run.py ...`), or its login session's
  other work counts as its own.
- Before a run starts, it waits while that figure (over the last `window_seconds`, 30) is above N,
  until it has stayed at or below N for `calm_seconds` (60). The console says when a hold starts
  and ends, and the web UI shows it as a waiting call.
- A timed run during which the figure was above N is run again, at most `reruns` (3) times. A
  run's `result.json` records the figure (`machine`: `other_cores`, `reruns`, `held_seconds`).
- `python3 runner/machine.py [SECONDS]` prints the figure, to choose N.

Fixed groups (since 2026-11-27). A `for_each` with `lockstep: true` runs its items in fixed groups
of `parallel`: the next group starts when the one before it has ended, so an item always runs
beside the same items. With the items in a fixed order (`shuffle(list, seed)`) and an instance's
repeated runs in separate passes (`repeat(list, k, "c", "passes")`), runs at once slow each other
in the same way in every round, and an instance's runs lie minutes apart. A summary line's
`digits: N` rounds a sum, mean or geomean to N decimals (the default 3 or 4 keeps too little of
times of milliseconds), and `text(n, width)` writes a number as text (`text(7, 2)` is "07").

## The guarantee check

A program must meet a guarantee (`prompts/guarantee.md`, `texts.guarantee`, the user's choice of
2026-10-31) of two parts: the problem it must solve, with a correct answer on every input, and a
bound on its running time: expected time O((m + n) · polylog(n) · log W) on every input, W
bounding the negative arc lengths; any near-linear bound, whatever the power of log n. Known
algorithms with such bounds: Bernstein, Nanongkai and Wulff-Nilsen (FOCS 2022, O(m log⁸ n log W));
Bringmann, Cassis and Fischer (FOCS 2023, O(m log² n log(nW) log log n)); and the best known, Li,
Mowry and Rao (SODA 2026, arXiv:2510.22721, O((m + n log log n) log n log(nW) log log n)), a nearly
log-factor improvement over BCF. (Bounds without W are known too, but larger for polynomial W:
m^{1+o(1)}, arXiv:2607.19346; the best deterministic one is O((m + n log log n) log² n log(nW)),
arXiv:2609.05590.) The proposer's prompt states the guarantee and asks for a sixth part of
`rationale.md`, the argument for both parts: why the answer is correct on every input, and each
part's bound, with where it is in the code (notes for later rounds: the checker reads the code
alone).

After each proposal, step `guarantee` asks the checker, GPT-6.1 Sol at effort max
(`models.checker`, on the proposer's API endpoint with its own request label), in a fresh session
with read-only access to `src/` (not `rationale.md`) and no network, whether the code meets both
parts of the guarantee (`prompts/checker.md`, which names no problem of its own: the guarantee
states it). It may also build and test the program, and variants of it in its working folder (for
example one that always runs the part the bound rests on): it reads the toolchain, the output
checker with the SPLIB generators, and the statement (added on 2026-10-31 after the pre-flight
audit found that nothing ran round 1's fallback: the heuristics finished within their budgets on
every instance that finished, and a fallback broken on purpose passed every check). It replies
`<verdict>accept</verdict>`, or `<verdict>reject</verdict>` with non-blank `<reasons>`; a reply
without them is asked again in a new session, up to 3 times. On a rejection the reasons become the flow variable `feedback`, and node
Revise runs step `proposal` again: the same Codex thread, the prompt `prompts/proposer_revision.md`
with the reasons, `src/` and `rationale.md` kept where they are (`move_aside_if`). The checker then
checks the new version, told the earlier reasons. Each visit has its folder (`rounds/NN/proposal-2/`,
`guarantee-2/`, ...). There is no limit on the number of revisions: a proposer and a checker that
never agree loop until you pause the run. The runner's additions for it: an ask step's
`move_aside_if`, and the formula functions `tag_in` (what one `<tag>` holds) and `lower`.

## Exploring

The proposer's prompt asks for wide exploration: the search may run for more than a hundred rounds
(`flows.search.variables.rounds` is 200, which the proposer is never told), so it should try
substantially different approaches, complicated ones included, even as experiments whose outcome
is unknown, prefer a new direction to a small variation of the best program, and keep in
`rationale.md` what each experiment taught.

From round 7 of `runs/search-negsssp` (2026-11-01) the prompt says that the program submitted may
itself be the experiment, "even when [your own tests] favour the best program so far". In rounds
1-6 the proposer built substantially different methods (subtree disassembly, link-cut trees,
LazyDijkstra-style batching, least-squares potentials, vertex renumbering) but tested them only on
its own graphs of 10^4-10^5 nodes and submitted the best of them, which was each time a tuning of
round 1's design ("No rejected experiment is charged to production runs", round 5): the method
that solves 10 of the 20 instances (round 1's Goldberg-Radzik sweeps) never met a competitor at
the evaluated size. Since rounds may now be slower on purpose, the best program is the one with
the lowest `geomean_seconds` in `index.md`, not necessarily the last (which `handover` copies).

## Scoring

- A run is **correct** when the program exits 0 within the time limit, the checker accepts its
  output, and its processes used no more CPU time than one core gives (`cpus_exceeded`). Its
  category is PASS; otherwise WRONG, LIMIT_EXCEEDED, CRASH, CPU_RULE or BUILD_FAILURE.
- A run's **time** is its CPU time: user and system, of every process it started, until the last
  has ended. A run that is not correct counts as taking the time limit (300 s). The wall-clock
  time is recorded too (`wall_seconds`, `expected_wall_seconds`). CPU time is the score because a
  busy machine disturbs it far less: on 2026-10-30, with the matharena search running (load ~98
  on 24 cores), three runs of a Bellman–Ford program differed by 7% in wall-clock time and 2.4% in
  CPU time (medians over the instances; at worst 83% and 21%). The one-core rule keeps it honest:
  a run whose CPU time exceeds its wall-clock time used more than one core and is not correct.
- The **goal**: the round's `geomean_seconds`, the geometric mean over the instances of each
  instance's geometric-mean time (lower is better). The same figure as a **speedup** over round
  1's program: each instance's round-1 mean time (`base_seconds`, set from round 1's summary)
  divided by a run's time, in the same geometric mean (`speedup`; none in round 1).
- Also in the summary: `correct_rate`, `expected_seconds` (the mean over instances of the mean
  time of correct runs), `expected_wall_seconds`, the categories' counts, `seconds_by_problem`,
  `speedup_by_problem`, `max_rss_mb_max`. The summary kind `geomean` is new in `runner/steps.py`.

Short runs vary most (up to ±20% in CPU time below a second, on a busy machine); the proposer is
told to judge a change across instances.

## The time breakdown

The profiled run of each instance records where the CPU time went, symbolized with `addr2line`
from the toolchain: self time by function (inlined functions apart, so a parser inlined into
`read_graph` still shows), total time by function, self time by source line, and the hottest call
paths (e.g. `main > read_graph > __isoc23_sscanf > __vfscanf`: 41% of a plain Bellman–Ford's time
on a 1.5M-arc ladder). The profiler is `runner.program.profiler`:

- `gperftools` (the shipped choice): `libprofiler.so` preloaded, 1000 samples per second of CPU
  time, whole stacks through libunwind. It needs no privilege. It writes its profile at exit, so a
  run killed at its time limit leaves none (the profile step runs only after a timed run that
  ended normally), and a statically linked program cannot be profiled.
- `perf`: `perf record -g`, read with `perf script`. On stiefel `kernel.perf_event_paranoid` is
  4, which lets no user sample; after `sudo sysctl kernel.perf_event_paranoid=2` set `profiler:
  perf` (or `auto`, which takes perf when it works). This path is implemented but could not be
  run here: try it on a round before relying on it.

A program's build should keep `-g` for source lines; it costs nothing at run time.

## The instances

`data/` is the collection: 10 families (SPLIB 1.4's hard grids, acyclic, random-with-potentials
and random-with-negative-cycles networks; BAD-BFCT and BAD-GOR; AUG-GOR and AUG-RD; planted hidden
negative and zero cycles) at m ≈ 10⁴, 10⁵, 10⁶ and 10⁷ arcs, two instances of each: 80 graphs,
3.3 GB. `train/` is what the search evaluates: the 20 graphs at m ≈ 10⁶ (hard links into data/).
The proposer reads neither (against overfitting, the user's choice of 2026-10-31): it tests on
graphs of its own, made with the SPLIB generators beside the checker (`datasets/negsssp/bin/`), and
learns of the instances only from the records, which hold no card: the evaluation's items keep
their `text` empty (round 1's `items.json` held the cards, with each recipe and seed, until it was
cleaned on 2026-10-31 before round 2), and a run sees its instance only as a copy named
`/input/graph.sp`. `datasets/negsssp/README.md` gives their sources and recipes. The graphs are built (deterministic, checked against
`MANIFEST.json`) and never tracked; the cards are.

## Maximum cardinality matching (from 2026-11-25)

A second task: a maximum matching in a general (not necessarily bipartite) graph. The statement is
`datasets/matching/README-instances.md` (input in the DIMACS edge format, output `matching K` and
the K pairs); the instances and the checker (which needs no reference: Berge's theorem with one
Edmonds search) are in `datasets/matching/` (README.md there: the First DIMACS Implementation
Challenge's generators, Huang and Stein's grids, the companion page's chain graphs and SNAP
graphs), built into `data-matching/` and `train-matching/` (22 instances at m about 10⁶) by
`python3 -I datasets/matching/build.py`. Three base programs, each the round 1 of a run of its own
(`workflows/matching-NAME.yaml`, `runs/matching-NAME`), all for Mehlhorn and Nobahari's "Gabow's
O(√n m) Maximum Cardinality Matching Algorithm, Revisited" (main.pdf):

- `seeds/matching-fable`: written by Claude Fable 5.2 at effort max from the paper alone, told to
  implement exactly its algorithm;
- `seeds/matching-gabow`: Ansaripour, Danaei and Mehlhorn's implementation of Gabow's original
  algorithm (arXiv:2409.14849), from the paper's companion page;
- `seeds/matching-revised`: the authors' implementation of the revised algorithm, from the same
  page.

The last two are LEDA code, compiled unchanged against a small LEDA stand-in (`leda_shim.h`).
`seeds/matching-fable-heur` is a fourth base program: Fable's program with the two heuristics of the
authors' implementations added (a greedy initial matching, and one search per free vertex at the
end), so that their effect shows apart. The `matching-NAME` workflows evaluate round 1 only, with no
proposer. `reports/2026-11-25-matching-llm-experiment/` is the report on the first three base programs.

The search (`workflows/matching-search.yaml`, from 2026-11-25):
- Claude Fable 5.2 at effort max proposes a program each round, for 10 rounds. There is no
  guarantee check.
- It starts from the four base programs, which it reads together with their records on the same
  instances (`workflows/matching-pool-NAME.yaml`; their runs are inside the search's run folder,
  `runs/matching-search/pool/matching-pool-NAME`). A fifth, `seeds/matching-leda` (the LEDA library's
  `MAX_CARD_MATCHING`, LEDA 7.0's `_mc_matching.c` on the LEDA stand-in), is evaluated the same way for the
  comparisons: the proposer does not read it, and the speedups' base leaves it out.
- It is scored on the 58 graphs of 10⁴ to 10⁶ edges (`train-matching-58/`). The 18 graphs of 10⁷
  edges are kept for a later test set.
- Speedups are over the best base program on each instance.
- Limits are those of the negative-weight search: 300 s per run, 1 core, k = 3, 4 runs at once,
  CPU time scored.

Results: the runs' records are in git, apart from graphs, scratch folders and built programs.
`runs/README.md` lists every run with its figures and says how to read them.

## Limits and settings

| setting | value | what it does |
| --- | --- | --- |
| `limits.problem_timeout_seconds` | 300 | a run is stopped after 300 s of wall-clock time and counts as taking 300 s (confirmed 2026-10-31) |
| scored time | CPU time | a run's time is its CPU time, not its wall-clock time (above) |
| `limits.build_timeout_seconds` | 600 | a build (`sh build.sh`) is stopped after 600 s; the proposer's own session has no limit |
| `run_program` `cpus` | 1 | one pinned core per run; more CPU time than wall time is CPU_RULE |
| `evaluation.parallel` | 4 | runs at once (timing fidelity, above) |
| `flows.search.variables.k` | 3 | timed runs per instance per round |
| `flows.search.variables.rounds` | 200 | the proposer is never told it |
| `runner.program.warmup_mhz`, `warmup_seconds` | auto, 1 | the warm-up of a run's core before it starts, untimed (above) |
| `runner.program.machine_watch` | off | hold timed runs while the rest of the machine keeps more than `hold_above_cores` busy, and run disturbed runs again (above) |
| `for_each` `lockstep` | false | run the items in fixed groups of `parallel` (above) |
| `runner.program.max_output_gib` | 4 | the largest file a program may write (a guard for the local disk) |
| `run_program` `limits.memory_gib` | none | no memory limit (stiefel has 503 GB) |
| network | off | for builds and runs (the proposer keeps its network and web search) |
| checker | GPT-6.1 Sol, max, no network, read-only `src/` (not `rationale.md`), the toolchain, the output checker and the statement | the user's choice of model (2026-10-31); it may build and test copies of the program |
| checker replies | 3 attempts | a reply without a valid verdict is asked again in a new session, then the step pauses (as matharena's judge) |
| revisions | no limit | a rejected program is revised until the checker accepts it |

## Records

`runs/search-negsssp/rounds/` (the proposer reads it): `index.md` and `index.json` (every
round's figures and every run's cell), and per round `proposal/` (and `proposal-2/`, ... for
revisions, each with `rationale.md`), `guarantee/` (and `guarantee-2/`, ...: the checker's
sessions), `harness/`, `build/build-NNN/` and `evaluation/problem_<id>-cN/` with `result.json`,
`solver-NNN/` (`result.json`, `check.json`, `stdout.txt`, `stderr.txt`, `output_head.txt`) and,
for c1, `profile-NNN/`. A step's tries are numbered; a pause or a crash leaves an unfinished one,
and the last counts. Everything else about records, pausing, continuing and the UI is as on
matharena.

## What is kept from the harness search

The runner still holds the harness machinery (`run_harness`, the Codex episode, token metering,
the judge's ask steps), unused by this workflow; its tests use the harness searches' seeds as
fixtures (`tests/harness_seeds/`). The research flow is kept, with a task about negative-weight
shortest paths (`prompts/research_task.md`); `papers/` is empty until you run it (`run.py
research`, paid). The calibrate flow, the judge, the base model, the seed and the MathArena data
are gone. The UI's offline demo plays the proposer and the checker with stand-ins; its proposer's
first program is a plain Bellman–Ford–Moore with a FIFO queue (`ui/demo/program/`), which the
tests also use.

## Tests

```bash
PYTHONPATH=runner:tests .venv/bin/python -B -m unittest test_program test_shipped_workflow
PYTHONPATH=runner:tests .venv/bin/python -B -m unittest discover -s tests
MH_UI_STATE=<scratch folder> PYTHONPATH=runner .venv/bin/python -B -m unittest discover -s ui/tests
```

`tests/test_program.py`: the launcher (what it times, the time limit, the core, no network, no
secrets, the file limit), the checker on small graphs, a plain Bellman–Ford on small graphs and
instances, a gperftools profile read and symbolized, `geomean`, the warm-up (untimed), the
timing report, lockstep groups, the machine watch and the formulas `repeat` (passes), `shuffle`
and `text`. `tests/test_shipped_workflow.py`:
a clean `run.py check`, the proposer's prompt (the round but never how many, the rules, the
guarantee, the exploration) and what it may read, the checker's prompt, the reading of its verdict
and the loop, the result and summary formulas, the cards and graphs of data/ and train/ against
the manifest, and two rounds of the search end to end on two small graphs with the UI demo's
stand-ins of the proposer and the checker (which rejects each round's first program once, so that
it is revised in the same session) and the real evaluator. The whole runner suite fails on the same
93 tests as the matharena checkout does (platform golden values and local-only files), and on no
other.
