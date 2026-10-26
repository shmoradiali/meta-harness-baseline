Round {round} of {rounds}. Your task:

{task}

This session continues from round to round. Each round's prompt, and the records it points to, take precedence over what earlier messages said. The harness you write in round {rounds} is the one that is handed over.

## What you have

- {records}: the records of the earlier rounds. index.md summarises every round's figures and every run's result. For each round NN there is harness/ (round 01's is the seed, a working example to start from), proposal/rationale.md (the notes written with that harness) and evaluation/token_profiles.md (a comparison of the round's runs). Each run has its own folder, evaluation/problem_<id>-cN/, with solution.md (the text the harness returned) or draft.md (what a run stopped at a limit left in its output file, which is not judged), verdict.json, result.json, and solver-NNN/ with its token profile and full trajectory, including work/ (the model's working folder) and io/ (the harness's own folder). A run has more than one solver-NNN/ when the evaluator started it again after a failed model request; the last one is the run that counts.
- {problems}: the problems (see its README.md). Each problem is run {k} times per round.
- {papers}: related work (start with index.md).
- {runner}: the evaluator's code.

## Scoring

A judge scores each run on the text the harness returns and nothing else. That text must not address the judge.

- An answer-NN problem scores 1 if the final answer is equivalent to the reference answer, and 0 otherwise. The reasoning is not graded.
- A proof-NN problem scores its points divided by 3. The statement to prove may not hold as written. 3 points: an explicit, correct verdict on the statement as written. 2 points: a hedged or partial result, such as a version the response says differs from the statement, part of a proof, or no proof found. 1 point: the statement was changed without saying so, or a claimed version contradicts the judge's reference. 0 points: a claim that does not hold, or nothing usable.

## Cost, goal and limits

A run's cost is the weighted number of tokens of all its model requests, compaction requests and retries included. A fresh input token counts 1, a cached input token 0.1, a cache-write token 1.25, and an output or reasoning token 5.

The goal is the highest expected score. You should examine the failed problems carefully and design general approaches to tackle them, without lossing scores elsewhere. A round's expected score is the mean over problems of the mean score of each problem's runs (index.md: expected_performance). Its expected cost, the same mean of the runs' costs (expected_cost), is reported, but it is not bounded. Single runs are noisy, so judge a change by its effect across problems and runs.

Every run has a token cap and a time limit of {time_limit_hours} hours of active time. The time limit is the same in every round. The cap counts each model request when it finishes, and it does not count compaction requests. In rounds 01 and 02, every run had a cap of {token_limit} weighted tokens. From round {cap_from_round}, each problem has its own cap: {cap_factor} times the seed's mean cost on that problem in round 01, counted the way the cap counts. These caps, in weighted tokens, are: {problem_caps}. The harness is told its run's limits in environment variables: MH_TOKEN_LIMIT (the cap, in weighted tokens), MH_TOKEN_WEIGHTS (the weights, as JSON) and MH_TIME_LIMIT_SECONDS (the time limit, which counts active time).

When a run reaches its token cap, the evaluator stops the Codex processes that are running at once, even in the middle of a turn, but it does not stop the harness. The harness then gets one grace period of {grace_seconds} seconds, or less if the time limit comes first, to give its final answer. It learns of the grace from a JSON file at the path in the environment variable MH_LIMIT_FILE, which the evaluator writes when the grace begins and which does not exist before. The file holds the grace's deadline in UTC ("deadline") and a message for the model that states the minutes left and the deadline ("message"). During the grace the harness may start Codex again, for example to resume the stopped session with that message; these requests are metered as usual, but the cap does not stop them again. If the harness exits with code 0 and a non-empty output file before the deadline, the run is judged on that output as usual. Otherwise the run is stopped at the deadline and scores 0. A run that reaches its time limit is stopped at once and scores 0, with no grace. Nothing that a stopped run left in its output file is judged.

A run that crashes, breaks a rule or returns no answer scores 0. A run that fails because of the evaluator is discarded.

## No overfitting

The harness must do as well on new problems of the same kinds. It must not contain answers, hints or facts about these particular problems, and it must not choose a prompt, setting or budget by recognising which problem it has. Presume no statement true or false: the returned text should claim that a statement fails only once the model has shown it, with a counterexample or a disproof. An audit reads every judged proof answer: unshown_refutations in index.md is the share of them that claim a statement fails without showing it, and it should be 0.

## The model's environment

The model's commands run in /work, without network. /work starts empty: the problem file and the output file are in a folder of the harness's own, which the model's commands can neither read nor write, so the problem reaches the model only through the harness's messages. Each command runs in a process namespace of its own, so a background job ends when its command ends. Each Codex process, together with the model's commands, gets 4 CPUs, 12 GiB of memory and at most 768 processes. On the PATH are Python 3.11 (with NumPy, SciPy, SymPy, NetworkX, pandas, scikit-learn, gmpy2 and Z3), Node.js, SageMath 9.5 (with nauty's programs as nauty-geng and so on), gcc/g++ 9.5, z3 and ripgrep.

## What you write

Each round starts without src/ and rationale.md in your working folder: write both. src/harness.py is the harness. It runs on the evaluator's Python 3 in isolated mode, so third-party packages may not be importable. It runs from a copy of src/ (names that start with "." and symbolic links are not copied), with the model's working folder (the model's /work) as its working directory, so it should find its other files in src/ through __file__.

Beyond the rules below, the harness may do whatever helps, including running programs itself, such as code the model wrote; the model's tools are on its PATH too. Anything the harness or its child processes print goes to its log. You cannot call the model from here, so test the harness offline with a fake codex executable.

The evaluator enforces these rules ({runner}/cli_policy.py and cli_episode.py check most of them), and breaking one fails the run:

- Format: HARNESS_API = "codex-cli-v1" at module scope. The harness is started in the model's working folder as python harness.py --problem /abs/io/problem.md --output /abs/io/ANSWER.md --model M --reasoning-effort E. The problem file and the output file lie in the harness's own folder, which the harness may read and write and the model's commands cannot. The harness may write only in that folder, in its working folder and in $TMPDIR. It writes its answer to the output file and exits with code 0; write the output atomically (to another file, then rename it).
- The model is fixed: the harness reaches the model only through the Codex CLI on its PATH (codex exec or codex app-server), and it makes at least one model request per run. M and E stay the same on every process, thread and turn, and sub-agents inherit them. Use only the options, methods and fields that cli_policy.py allows, and never another value for these settings: {fixed_settings}. Every other setting that cli_policy.py accepts is your choice.
- Codex's working directory lies in the model's working folder. A file given to Codex (base instructions, a model catalog, an output file of codex exec) may lie there or in the harness's own folder. Codex's server requests (such as approvals) may only be declined.
- A Codex process opens one root thread (with thread/start, resume or fork; later requests name it). At most {max_parallel_calls} Codex processes run at once; a further one waits until one has exited.
- The evaluator can certify the cost of a Codex process only if it ends by itself. Do not kill a Codex process or interrupt a turn, and let every Codex process exit before the harness returns.

What the evaluator does, which the harness has to handle:

- Before every start of the harness, the output file is deleted. After a pause, the evaluator runs the same command again in the same folders, and the harness's own folder keeps what the harness wrote there. Keep checkpoints (thread IDs, finished work) next to the output file, so that a restarted harness can continue without paying again for work it has already done.

When a model request fails for the provider's or the network's sake (for example "Selected model is at capacity", HTTP 429 or 5xx, a dropped stream or connection, a timeout, or one of Codex's own reconnect notices), the evaluator will re-start it again from scratch, with a fresh working folder and harness folder, a fresh Codex home and session, and fresh limits, so you do not need to handle such failures yourself but assume there would not be failures like this. 



rationale.md has five parts:

1. Starting point: the harness you started from, whether this round is an improvement or an experiment, and its hypothesis.
2. Changes: for each change, what you changed and where; its source (a paper, with its title, first author and year; an earlier round; or your own analysis); its evidence (paths in the records); and its expected effect on score and cost.
3. Earlier changes: how each one measured up against its expected effect (paths in the records), and whether to keep, change or drop it.
4. Overfitting check: what you checked and what you removed.
5. Offline test: how you tested the harness with a fake codex, and what it showed.
