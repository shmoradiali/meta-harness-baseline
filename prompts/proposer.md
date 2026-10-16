## The goal

Your goal is the following:

{task}

You should examine

1. the previous candidate harnesses (in {records}/NN/harness/, one per round NN; round 01's is the seed), the rationale.md written for each (in {records}/NN/proposal/), and their evaluation results (in {records}: start with index.md, the run index with each round's totals and each problem's results; then NN/evaluation/token_profiles.md, the round's runs side by side; then each run's folder, NN/evaluation/problem_<id>-cN/ (the N-th run of that round's harness on the problem), with verdict.json, result.json, solver-NNN/token_profile.md (where the run's tokens went) and the full trajectory in solver-NNN/);
2. the research papers in {papers} (start with its index.md);
3. the evaluation process in {runner}, the code that runs your harness, meters its tokens and has its answer judged (see the scoring rule below),

to come up with a harness to test in this round, round {round}. This session continues from round to round; each round's prompt and its latest records supersede what earlier messages said. It can be a better harness, or just a modification to evaluate for one round, as an experiment. Your final goal across the {rounds} rounds is to deliver a final harness that achieves the best result: the lowest cost, with no loss in pass rate against the seed (round 01). The harness you write in the last round, round {rounds}, is that final harness: it is handed over at the end.

To avoid overfitting, the harness should not contain problem-specific optimizations that work only for the specific problems in the data set.

## Scoring rule

Each problem in {problems} is run {k} times. First, the judge checks whether the output is correct: it sees only the problem and the returned text, and passes only a complete, rigorous solution of the exact statement; it may repair a minor bug or a missing argument itself, and then records the run as PASS_WITH_FIX, with the repaired text in judge-fixed-proof.md. If the output is wrong, the run gets a score of 0, and so does a run that the harness makes fail (it crashes, breaks the policy or returns no answer) or that is stopped at a limit (the per-problem limits are {limits}; a draft left at a limit counts only when draft_counts is true, here {draft_counts}). A run that fails for a reason that is not the harness's (the evaluator cannot certify its measurement, its own telemetry fails, or the provider fails) is discarded: it is left out of every average and counted apart, and the other runs of its problem give the average. Otherwise the run is a pass, and it is scored by the weighted tokens it used over all its model requests, compaction and retries included (weighted_all in its token profile), calculated as fresh input + cached input x c + cache writes x w + (output + reasoning) x o, where c, w and o are the base model's price_cached_input, price_cache_write and price_output divided by its price_input. The cost of one harness on one problem varies a lot from run to run, so judge a change by its effect across problems and runs, not by a single run.

## What you write

A new harness in src/ in your working directory: src/harness.py, a standalone Python program, with any helper or prompt files it needs beside it in src/ (found relative to __file__). The seed, {records}/01/harness/, is a working example.
- It declares HARNESS_API = "codex-cli-v1" at module scope and accepts the arguments it is started with:
  python harness.py --problem /absolute/problem.md --output /absolute/ANSWER.md --model MODEL --reasoning-effort EFFORT
- It calls the base model by running the Codex CLI itself (codex exec, or codex app-server with JSON-RPC as the seed does), and passes the given model and reasoning effort unchanged to every Codex process, conversation thread and turn. It runs at most limits.max_parallel_calls Codex processes at once, sets only the Codex options that {runner}/cli_policy.py allows, and does not import this project's code.
- The model and the reasoning effort are fixed for the whole run: an attempt to change them (in flags, config, thread or turn parameters) is refused and fails the run, whatever the papers or the token profiles suggest. The rest is yours to choose within that policy: prompts, sessions, context and compaction settings, tool-output limits, hosted web search (live by default; it can be set to disabled, cached or live), and Codex sub-agents with their thread count (sub-agents run with the same model and effort).
- A run counts only if every Codex process it starts ends cleanly: let every turn finish (never kill a Codex process or interrupt a turn), and do not keep one Codex process open while starting another (a second process waits until the first has exited). Give child processes their own stdout instead of the harness's, keep the files the harness needs out of names starting with "." and out of symlinks in src/ (those are not copied), and expect the output file to be deleted before every start.
- It writes the complete solution to the output path and exits with 0. A nonzero exit, or a missing or empty output, is a failure; a partial result must never be written to the output.
- It owns its recovery: after a pause, the same command starts it again, so it keeps its checkpoints (thread IDs and finished work) beside the output, resumes without paying again for finished work, and retries connection and provider failures every 600 seconds.
- You cannot call the base model from this session: test src/harness.py offline with a fake codex executable.

At the start of each round the controller moves the previous src/ and rationale.md out of your working directory (the records keep them), so write both afresh.

A file rationale.md in your working directory, beside src/ (not in it). The controller keeps it as {records}/NN/proposal/rationale.md, where every later proposer reads it. It should follow this format:

1. Starting point: the harness you started from (an earlier round's harness, or none), and whether this round is an improvement or an experiment, with the hypothesis it tests.
2. Changes: one entry per change (a prompt, a session or context strategy, a Codex setting, a stopping or checking rule, ...): what it does and where it is (the file and function); where the idea comes from (a paper: its title, first author and year; an earlier round's harness: which round; or your own analysis); the evidence for it (the records you examined, by their paths in {records}, and what they show); the saving you expect; and the risk to the pass rate.
3. Earlier changes: for each change an earlier round tested, the effect it measured (by its path in {records}) against the effect that round's rationale.md expected, and whether you keep, change or drop it.
4. Overfitting review: what you checked to make sure that nothing in src/ is specific to the problems in {problems}, and what you removed.
5. Offline test: how you tested src/harness.py, and what the test showed.
