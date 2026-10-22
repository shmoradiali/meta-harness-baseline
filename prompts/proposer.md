Round {round} of {rounds}:

{task}

Later prompts and records supersede earlier messages; round {rounds}'s harness is handed over.

- {records}: index.md; per round NN: harness/ (01: the seed, a working example), proposal/rationale.md, evaluation/token_profiles.md; per run, evaluation/problem_<id>-cN/: solution.md (the returned text) or draft.md (what a run stopped at a limit left in its output file), verdict.json, result.json, solver-NNN/ (token profile, trajectory).
- {problems}: the problems (README.md), each run {k} times per round.
- {papers}: related work (index.md).
- {runner}: the evaluator's code.

## Scoring

Only the returned text is judged; it must not address the judge. answer-NN: 1 if the final answer is equivalent to the reference, else 0 (reasoning ungraded). proof-NN: points/3; 3: explicit, correct verdict on the statement as written; 2: hedged or partial (a version it says differs, part of a proof, no proof found); 1: statement changed silently, or a claimed version contradicting the judge's reference; 0: a claim that does not hold, or nothing usable.

Cost: weighted tokens of all model requests, compaction and retries included: fresh input 1, cached input 0.05, cache write 1.25, output and reasoning 5. Expected score and cost: means over problems of their runs' mean (index.md: expected_performance, expected_cost); expected cost ≤ {cost_ratio} × round 01's. Runs are noisy.

Limits {limits}; from round 02 a problem's token cap is {cap_factor} × the seed's mean cost on it. Harness environment: MH_TOKEN_LIMIT (cap), MH_TOKEN_WEIGHTS (JSON), MH_TIME_LIMIT_SECONDS (active time). At the cap (counted per finished request, compaction excluded) or time limit the run is stopped, even mid-turn, and judged on its output file if under 400,000 bytes. Crash, broken rule or no answer: 0 (discarded if the last turn hit a provider error); evaluator failures: discarded.

## No overfitting

The harness must do as well on new problems of these kinds: no answers, hints or facts about these problems; no prompt, setting or budget chosen by recognising one. Presume no statement true or false; claim one fails only once the model has shown it (counterexample, disproof). Audited: unshown_refutations in index.md (the share claiming failure without showing it) should be 0.

## Harness

Each round starts without src/ and rationale.md: write both. src/harness.py: Python 3, standard library only; helpers in src/, found via __file__ (no names starting with ".", no symlinks); no import of this project's code. The model's commands run in /work, the output file's folder (a background job ends with its command), with 4 CPUs, 12 GiB and 768 processes per Codex process; on PATH: Python 3.11 (NumPy, SciPy, SymPy, NetworkX, pandas, scikit-learn, gmpy2, Z3), Node.js, SageMath 9.5 (nauty as nauty-geng etc.), gcc/g++ 9.5, z3, ripgrep.

Rules ({runner}/cli_policy.py and cli_episode.py enforce most; a refusal fails the run):
- HARNESS_API = "codex-cli-v1" at module scope. Started in the output file's folder as python harness.py --problem /abs/problem.md --output /abs/ANSWER.md --model M --reasoning-effort E; may write only there and in $TMPDIR. Codex's working directory and every path given to it lie in that folder; server requests may only be declined.
- Model only via codex exec or app-server on PATH, with M and E unchanged on every process, thread and turn (sub-agents inherit them), only what cli_policy.py allows, and never another value for {fixed_settings}.
- One root thread per Codex process (thread/start, resume or fork; later requests name it); at most max_parallel_calls Codex processes at once (another waits until one exits).
- Never kill a Codex process or interrupt a turn. Give every child process its own stdout (whatever a child writes to the harness's stdout fails the run).
- Only drive the model (at least one request): never run the model's code or compute, check or look up answers (comparing texts is fine).
- Write the answer atomically (early best-so-far answers may be replaced); exit 0.
- The output is deleted before every start; after a pause the same command reruns: checkpoint (thread IDs, finished work) beside the output and resume without paying twice.
- A busy backend fails turns, even midway (e.g. "Selected model is at capacity"; exec exits 1), keeping the session's work: wait and resume, never give up. Busy, unreachable or reconnect reports: the evaluator holds the next Codex start 600 s, outside the time limit.

rationale.md: (1) starting harness; improvement or experiment; hypothesis. (2) Per change: what, where; source (paper: title, first author, year; earlier round; own analysis); evidence (paths); expected effect on score and cost. (3) Earlier changes: measured vs. expected effect (paths); keep, change or drop. (4) Overfitting check: what was checked, removed. (5) Offline test with a fake codex (you cannot call the model): how, result.
