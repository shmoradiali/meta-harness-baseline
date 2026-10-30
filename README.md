# Code meta-harness

This project searches for a faster program. A proposer (a Codex model) writes a program; the
evaluator builds it, runs it on a set of instances, times every run, checks every output, and
records where the time goes; the proposer of the next round reads those records and writes a
better program. The current task is **single-source shortest paths with negative arc lengths**:
the distances from a source to every node, or a negative cycle the source reaches.

It is the `code` branch of the meta-harness repository, made from the `matharena` branch's
checkout of 2026-10-29: the runner, the workflow file's format, the records and the web UI are
the same. What differs is what a round evaluates:

| | harness search (matharena) | code search (this branch) |
| --- | --- | --- |
| candidate | `harness.py`, a program that drives a base model | `src/` with `build.sh`, which makes `solver` |
| a run | the harness and its model on one problem | `solver INPUT OUTPUT` on one graph, on one pinned core |
| grading | an LLM judge against a reference | a checker that needs no reference (the answer proves itself) |
| cost | weighted tokens | CPU seconds (wall-clock recorded too) |
| a run's trajectory | its Codex sessions | its time, CPU time, memory, verdict and output; per instance a CPU profile (functions, source lines, call paths) |
| jobs | math problems (`.md`) | graphs (`<id>.sp`) with a card each (`<id>.md`) |
| goal | the highest expected score | the highest speedup over the seed (geometric mean) |

## Quick start

From the repository folder (`/home/jyonggang/meta-harness-code` on stiefel):

```bash
toolchain/install.sh                          # once per machine: ~/.local/share/mhc-toolchain
python3 datasets/negsssp/build.py             # once per checkout: jobs/*.sp and the checker
. ~/.config/meta-harness/cost-opt.env         # PATH with the Codex CLI; the proposer's API key file
.venv/bin/python -B runner/run.py check       # no model call
.venv/bin/python -B runner/run.py search --pause-after 1   # round 1: the seed only, no model call
.venv/bin/python -B runner/run.py search      # round 2 on: the proposer writes each program
.venv/bin/python -B ui/web_ui.py              # the web UI (ui/README.md)
```

The checkout's `.venv` is the system Python 3.12 with its packages (`python3 -m venv
--without-pip --system-site-packages .venv`, as on the matharena checkout): the runner needs only
PyYAML. Round 1 costs no tokens: it copies the seed, builds it and evaluates it, and its times
become the base of every speedup. The proposer starts in round 2.

## The program

`src/build.sh` is run as `sh build.sh` in a copy of `src/` (the toolchain's `bin/` first on
PATH, no network, at most `limits.build_timeout_seconds`) and must make an executable `solver`.
The evaluator runs it as `solver INPUT OUTPUT`: INPUT is a graph in the DIMACS shortest-path
format, and OUTPUT gets `distances` and the N distances (`inf` for an unreachable node), or
`negative-cycle` and the nodes of one negative cycle in order. `jobs/README.md` states the
problem as the proposer reads it. The seed (`seeds/baseline`) is a plain Bellman–Ford–Moore
with a FIFO queue and a periodic parent-graph cycle check.

## A round

`workflows/workflow.yaml`, flow `search`: Propose (round 1 copies the seed; later the proposer
writes `src/` and `rationale.md` in one Codex thread that continues across rounds), then
Evaluate:

1. `harness` freezes the program (`rounds/NN/harness/`; the step keeps its name for the UI);
2. `build` builds it once (`runner/program.py`, kind `build`): `rounds/NN/build/build-001/`
   holds `build.log`, `result.json` and `program/` with `solver`;
3. `evaluation` runs every instance k = 3 times (kind `run_program`, step `solver`): each run in
   a bubblewrap sandbox (no network; the system's `/usr` and `/etc`, the toolchain and the program
   read-only; the input read-only as `/input/graph.sp`, so that its name says nothing; a fresh
   working folder on the local disk; no environment variable of the runner's), pinned to a core of its own by `launch_timed.py`, which times it from the fork
   until the last process it started has ended and sums the CPU time of all of them. The
   checker (`datasets/negsssp/bin/check`, trusted, outside the sandbox) then checks the output;
   only its first 4 KB is kept;
4. step `profile` runs each instance once more, profiled (rep 1 only, when its timed run ended
   normally): `profile-001/profile.txt` and `profile.json`;
5. step `result` scores the run (below) and the summary gives the round's figures.

Runs go 4 at once (`evaluation.parallel`), each pinned to its own core (`runner.program.cpus`:
every core but 0 and 1). A full round of the seed (27 instances × 3 runs, and 27 profiled runs)
took 3 minutes on 2026-10-30. Pinning reserves nothing: other work on the machine still shares
the cores and the L3 cache, and runs at once slow each other (6 at once made a run about 1.7 times
slower than alone), so keep the parallelism fixed across the rounds you compare, and keep other
heavy work, such as a harness search, off the machine while a round is evaluated.

## Scoring

- A run is **correct** when the program exits 0 within the time limit, the checker accepts its
  output, and its processes used no more CPU time than one core gives (`cpus_exceeded`). Its
  category is PASS; otherwise WRONG, LIMIT_EXCEEDED, CRASH, CPU_RULE or BUILD_FAILURE.
- A run's **time** is its CPU time: user and system, of every process it started, until the last
  has ended. A run that is not correct counts as taking the time limit. The wall-clock time is
  recorded too (`wall_seconds`, `expected_wall_seconds`). CPU time is the score because a busy
  machine disturbs it far less: on 2026-10-30, with the matharena search running (load ~98 on 24
  cores), three runs of the seed differed by 7% in wall-clock time and 2.4% in CPU time (medians
  over the instances; at worst 83% and 21%). The one-core rule keeps it honest: a run whose CPU
  time exceeds its wall-clock time used more than one core and is not correct.
- A run's **speedup** is the seed's mean time on that instance in round 1 (`seed_seconds`, set
  from round 1's summary) divided by the run's time. Round 1 has none: its times are the base.
- The round's figures (`rounds/index.json`, the evaluation's summary): `speedup` (the geometric
  mean over instances of each instance's geometric-mean speedup: **the goal**), `correct_rate`,
  `expected_seconds` (the mean over instances of the mean time of correct runs) and
  `expected_wall_seconds`, the categories' counts, `seconds_by_problem`, `speedup_by_problem`, `max_rss_mb_max`. The summary kind
  `geomean` is new in `runner/steps.py`.

Short runs vary most (up to ±20% in CPU time below a second, on a busy machine); the proposer is
told to judge a change across instances.

## The time breakdown

The profiled run of each instance records where the CPU time went, symbolized with `addr2line`
from the toolchain: self time by function (inlined functions apart, so a parser inlined into
`read_graph` still shows), total time by function, self time by source line, and the hottest call
paths (e.g. `main > read_graph > __isoc23_sscanf > __vfscanf`: 41% of the seed's time on
`bad-rd`). The profiler is `runner.program.profiler`:

- `gperftools` (the shipped choice): `libprofiler.so` preloaded, 1000 samples per second of CPU
  time, whole stacks through libunwind. It needs no privilege. It writes its profile at exit, so a
  run killed at its time limit leaves none (the profile step runs only after a timed run that
  ended normally), and a statically linked program cannot be profiled.
- `perf`: `perf record -g`, read with `perf script`. On stiefel `kernel.perf_event_paranoid` is
  4, which lets no user sample; after `sudo sysctl kernel.perf_event_paranoid=2` set `profiler:
  perf` (or `auto`, which takes perf when it works). This path is implemented but could not be
  run here: try it on a round before relying on it.

The program's build should keep `-g` (the seed's does) for source lines; it costs nothing at run
time.

## The instances

27 graphs in `jobs/` from SPLIB 1.4's generators (hard and square grids, random and acyclic
networks, with potentials or with negative cycles), the BAD and AUG families of the negative-weight
SSSP literature, and planted long, Hamiltonian and zero cycles hidden by random potentials:
`datasets/negsssp/README.md` gives their sources, recipes and sizes. The graphs are built (254 MB,
deterministic, checked against `MANIFEST.json`) and never tracked; the cards are.

## Limits and settings to confirm

Every one of these was chosen for this branch, not given by you: please confirm or change them
(`workflows/workflow.yaml`).

| setting | value | what it does |
| --- | --- | --- |
| `limits.problem_timeout_seconds` | 300 | a run is stopped after 300 s of wall-clock time and counts as taking 300 s (the seed's slowest instance takes ~19 s) |
| scored time | CPU time | a run's time is its CPU time, not its wall-clock time (above) |
| `limits.build_timeout_seconds` | 600 | a build is stopped after 600 s |
| `run_program` `cpus` | 1 | one pinned core per run; more CPU time than wall time is CPU_RULE |
| `evaluation.parallel` | 4 | runs at once (timing fidelity, above) |
| `flows.search.variables.k` | 3 | timed runs per instance per round |
| `runner.program.max_output_gib` | 4 | the largest file a program may write (a guard for the local disk) |
| `run_program` `limits.memory_gib` | none | no memory limit (stiefel has 503 GB) |
| network | off | for builds and runs (the proposer keeps its network and web search) |
| `flows.search.variables.rounds` | 10 | as on matharena; the proposer is never told it |

## Records

`runs/search-negsssp/rounds/` (the proposer reads it): `index.md` and `index.json` (every
round's figures and every run's cell), and per round `harness/`, `build/build-NNN/`,
`proposal/rationale.md` and `evaluation/problem_<id>-cN/` with `result.json`, `solver-NNN/`
(`result.json`, `check.json`, `stdout.txt`, `stderr.txt`, `output_head.txt`) and, for c1,
`profile-NNN/`. A step's tries are numbered; a pause or a crash leaves an unfinished one, and the
last counts. Everything else about records, pausing, continuing and the UI is as on matharena.

## What is kept from the harness search

The runner still holds the harness machinery (`run_harness`, the Codex episode, token metering,
the judge's ask steps), unused by this workflow; its tests use the harness searches' seeds as
fixtures (`tests/harness_seeds/`). The research flow is kept, with a task about negative-weight
shortest paths (`prompts/research_task.md`); `papers/` is empty until you run it (`run.py
research`, paid). The calibrate flow, the judge, the base model and the MathArena data are gone.

## Tests

```bash
PYTHONPATH=runner:tests .venv/bin/python -B -m unittest test_program test_shipped_workflow
PYTHONPATH=runner:tests .venv/bin/python -B -m unittest discover -s tests
MH_UI_STATE=<scratch folder> PYTHONPATH=runner .venv/bin/python -B -m unittest discover -s ui/tests
```

`tests/test_program.py`: the launcher (what it times, the time limit, the core, no network, no
secrets, the file limit), the checker on small graphs, the seed on small graphs and instances, a
gperftools profile read and symbolized, `geomean`. `tests/test_shipped_workflow.py`: a clean
`run.py check`, the proposer's prompt (the round but never how many, the rules) and what it may
read, the result and summary formulas, the cards and graphs against the manifest, and two rounds
of the search end to end on two small graphs with the UI demo's stand-in proposer and the real
evaluator. The whole runner suite fails on the same 93 tests as the matharena checkout does
(platform golden values and local-only files), and on no other.
