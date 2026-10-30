Round {round}. Your task:

{task}

This session continues from round to round, with no fixed last round: keep improving the program. Each round's prompt, and the records it points to, take precedence over what earlier messages said.

## What you have

- {records}: the records of the earlier rounds. index.md summarises every round's figures and every run's result. For each round NN there is harness/ (the program that was evaluated; round 01's is the seed, a working example to start from), build/build-NNN/ (build.log, and program/, the folder that was built), proposal/rationale.md (the notes written with that program) and evaluation/. Each run has its own folder, evaluation/problem_<id>-cN/, with result.json and solver-NNN/, which holds the run's time and the checker's verdict (result.json, check.json), what the program printed (stdout.txt, stderr.txt) and the start of its output (output_head.txt). The first run of each instance also has profile-NNN/: profile.txt and profile.json say where the CPU time went in one more, profiled run, by function, by source line and by call path. Where a folder has more than one -NNN, the last one counts.
- {problems}: the instances. README.md states the problem, the input and output formats and how an output is checked; <id>.md describes an instance and <id>.sp is its graph. Each instance is run {k} times per round.
- {checker}/check: the evaluator's checker. `check INPUT OUTPUT` prints its verdict.
- {toolchain}: the toolchain. Its bin/ has gcc and g++ 16.2, make, CMake, Ninja and binutils. libprofiler.so is gperftools' CPU profiler: run a program with LD_PRELOAD set to it and CPUPROFILE set to a file name.
- {papers}: related work (start with index.md).
- {runner}: the evaluator's code (program.py builds, runs and profiles the program).

## Scoring and goal

Every run is timed and its output checked. A run is correct when the program exits with code 0 within the time limit of {time_limit_seconds} seconds (wall-clock) and the checker accepts its output. A run's time is the CPU time (user and system) of all the processes it started, until the last of them has ended; the wall-clock time is recorded too. A run that is not correct counts as taking the time limit.

The goal is the highest speedup over the seed. A run's speedup is the seed's mean time on that instance in round 01 divided by the run's time. A round's speedup is the geometric mean over the instances of each instance's geometric mean speedup (index.md: speedup). correct_rate is the share of correct runs, and expected_seconds is the mean time of the correct runs. Times vary by a few percent from run to run, more on short runs, so judge a change by its effect across instances.

## Rules

- The program runs on one CPU core: it is pinned to one, and a run whose processes use more CPU time than its wall-clock time is not correct.
- It runs without network. It can read its own folder, the toolchain and the input file, and it can write only its working folder (the current directory) and the output file. Nothing is kept from one run to the next.
- It must work as well on new graphs of the same kinds. It must not contain answers or facts about these particular instances, and it must not recognise an instance (by its name, size or contents) to choose an answer or a setting. Choosing a method from what the program measures in its input, such as whether the graph is acyclic, is fine.

## What you write

Each round starts without src/ and rationale.md in your working folder: write both. src/ holds the program's source and src/build.sh, which builds it. The evaluator runs `sh build.sh` in a copy of src/, with the toolchain's bin/ first on the PATH and without network, and stops it after {build_timeout_seconds} seconds. build.sh must make an executable named solver in that folder, which is run as `solver INPUT OUTPUT`. Build and test the program yourself before you finish: run it on the instances, check every output with the checker, and measure its times.

rationale.md has five parts:

1. Starting point: the program you started from, whether this round is an improvement or an experiment, and its hypothesis.
2. Changes: for each change, what you changed and where; its source (a paper, with its title, first author and year; an earlier round; or your own analysis); its evidence (paths in the records, such as profiles); and its expected effect on the time.
3. Earlier changes: how each one measured up against its expected effect (paths in the records), and whether to keep, change or drop it.
4. Overfitting check: what you checked and what you removed.
5. Tests: how you built and tested the program, and what it showed.
