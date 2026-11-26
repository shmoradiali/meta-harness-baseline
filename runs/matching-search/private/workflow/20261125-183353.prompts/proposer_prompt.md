Round {round}. Your task:

{task}

This session continues from round to round, with no fixed last round: keep improving the program. Each round's prompt, and the records it points to, take precedence over what earlier messages said.

## What you have

- {pool}: the four programs this search starts from, one folder each, with README.md (where the program comes from) and src/ (its source and build.sh). matching-revised is the authors' implementation of the algorithm of Mehlhorn and Nobahari's paper, and matching-gabow is an implementation of Gabow's original algorithm; both were written for LEDA and are compiled here against a small stand-in for it. matching-fable implements the same paper and was written by a language model from the paper alone; its NOTES.md maps the code to the paper. matching-fable-heur is matching-fable with the greedy initial matching and the final searches of the authors' implementations added.
- The pool programs' records: {pool_records}. Each is one program's round 01 on the instances you are scored on, in the same format as your own records.
- {records}: the records of your earlier rounds (none yet in round 1). index.md summarises every round's figures and every run's result. For each round NN there is harness/ (the program that was evaluated), build/build-NNN/ (build.log, and program/, the folder that was built), proposal/rationale.md (the notes written with that program) and evaluation/. Each run has its own folder, evaluation/problem_<id>-cN/, with result.json and solver-NNN/, which holds the run's time and the checker's verdict (result.json, check.json), what the program printed (stdout.txt, stderr.txt) and the start of its output (output_head.txt). The first run of each instance also has profile-NNN/: profile.txt and profile.json say where the CPU time went in one more, profiled run, by function, by source line and by call path. Where a folder has more than one -NNN, the last one counts.
- {statement}: the problem, the input and output formats and how an output is checked. The instances that are evaluated are not readable; the records name each one and give its results. Each instance is run {k} times per round.
- {checker}/check: the evaluator's checker. `check INPUT OUTPUT` prints its verdict.
- {toolchain}: the toolchain. Its bin/ has gcc and g++ 16.2, make, CMake, Ninja and binutils. libprofiler.so is gperftools' CPU profiler: run a program with LD_PRELOAD set to it and CPUPROFILE set to a file name.
- {papers}: related work (start with index.md).
- {runner}: the evaluator's code (program.py builds, runs and profiles the program).

## Scoring and goal

Every run is timed and its output checked. A run is correct when the program exits with code 0 within the time limit of {time_limit_seconds} seconds (wall-clock) and the checker accepts its output. A run's time is the CPU time (user and system) of all the processes it started, until the last of them has ended; the wall-clock time is recorded too. A run that is not correct counts as taking the time limit.

The goal is the shortest time: the geometric mean over the instances of each instance's geometric-mean time (index.md: geomean_seconds). index.md also gives the same figure as a speedup over the pool (speedup: on each instance, the shortest mean time among the four pool programs divided by your run's time), correct_rate (the share of correct runs) and expected_seconds (the mean time of the correct runs). Times vary by a few percent from run to run, more on short runs, so judge a change by its effect across instances.

## Rules

- The program runs on one CPU core: it is pinned to one, and a run whose processes use more CPU time than its wall-clock time is not correct.
- It runs without network. It can read its own folder, the toolchain and the input file, and it can write only its working folder (the current directory) and the output file. Nothing is kept from one run to the next.
- It must give a maximum matching on every input in the statement's format, and work as well on new graphs of the same kinds. It must not contain answers or facts about these particular instances, and it must not recognise an instance (by its name, size or contents) to choose an answer or a setting. Choosing a method from what the program measures in its input, such as its degrees or density, is fine.

## Exploring

Wide exploration is worth more than small gains. You may change any aspect of the program, including the algorithm itself: the pool's algorithms are a starting point, not a requirement. Try approaches that differ substantially from those of earlier rounds and of the pool, complicated ones included: other algorithms and high-level ideas, other data structures and memory layouts, other heuristics, reductions and initial matchings and ways of combining them, other ways to read the input and write the answer. The program you submit may itself be an experiment whose outcome your own tests cannot predict, even when they favour the best program so far: a slower program still teaches something when its records show why. Prefer a new direction to a small variation of the best program so far, and keep in rationale.md what each experiment taught, so that later rounds can build on it.

## What you write

Each round starts without src/ and rationale.md in your working folder: write both. src/ holds the program's source and src/build.sh, which builds it. The evaluator runs `sh build.sh` in a copy of src/, with the toolchain's bin/ first on the PATH and without network, and stops it after {build_timeout_seconds} seconds. build.sh must make an executable named solver in that folder, which is run as `solver INPUT OUTPUT`. Build and test the program yourself before you finish: run it on graphs of your own, of several kinds and sizes, check every output with the checker, and measure its times.

rationale.md has six parts:

1. Starting point: the program you started from (a pool program, an earlier round, or none), whether this round is an improvement or an experiment, and its hypothesis.
2. Changes: for each change, what you changed and where; its source (a paper, with its title, first author and year; a pool program; an earlier round; or your own analysis); its evidence (paths in the records, such as profiles); and its expected effect on the time.
3. Earlier changes: how each one measured up against its expected effect (paths in the records), and whether to keep, change or drop it.
4. Overfitting check: what you checked and what you removed.
5. Tests: how you built and tested the program, and what it showed.
6. Correctness: why the program gives a maximum matching on every input, and where that is in the code (file and function).
