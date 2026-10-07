# TCS meta-harness baseline

Searches for a better proof-writing harness: a Python program that drives base models to
prove open theoretical computer science problems. Each round a proposer model writes a
challenger harness, it runs on every problem in `jobs/`, a judge reviews each proof, and the
better harness is kept. The starting harness is the simplest one there is, a single Codex goal
run of the problem (`seeds/goal/`, below); the judge is tcs-prover's critic node.

## Quick start

Requires Python 3.11+ and logged-in Codex and Claude Code CLIs (Claude Code runs the proposer and
the second base model; `codex` runs the default base model and the judge, and also the
sandboxes). The seed uses Codex's goal feature through `codex app-server` (built against Codex
0.160.0; `codex features list` shows `goals`).

```bash
python3.11 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt
```

Put each problem in `jobs/<id>.md` (or `.txt`, `.tex`, or a file `jobs/<id>` without an
extension) and, optionally, a reference answer in `answers/<id>.md` (or `.txt`, `.tex`, no
extension) or `answers/<id>/` (see [jobs/README.md](jobs/README.md)). Then:

```bash
.venv/bin/python run.py check    # problem count and settings; no model calls
.venv/bin/python run.py search   # the paid run, with workflows/workflow.yaml
```

For your own settings, copy `workflows/workflow.yaml` to `workflows/workflow.local.yaml`
(git-ignored) and pass `--config`. `workflows/workflow.smoke.yaml` is a cheap wiring test (effort
low, one problem per round, two rounds) that keeps everything in `runs/smoke/`. `run.py solve`
runs one harness on one problem and `run.py judge` judges one proof. `python ui/web_ui.py`
starts the web UI: a window onto the runs, read from their own files, and a remote control for
them (start, pause, continue). A run never depends on it (see Stop below).

## Start research: collect papers before a run

```bash
.venv/bin/python run.py research --config workflows/workflow.local.yaml [--task TEXT] [--keep-top N]
```

(**Start research** on the UI's Overview runs the same command.) It moves everything in the papers
folder (`proposer.papers_dir`) except `.gitkeep` to the macOS Trash with one `/usr/bin/trash` call,
never deleting anything (Finder > Put Back restores it; with the environment variable
`MH_TRASH_DIR` set, as the tests do, the entries go to the folder `<records folder name>/` inside
it instead). If the move fails, nothing starts. Then one agent session of the researcher, which
uses the proposer's settings (backend, model, effort, ultracode, web search, network, timeout),
gets `prompts/research.md` with `{task}`, `{keep_top}`, `{papers_dir}` and `{date}` filled in (the
task defaults to `prompts/research_task.md`, the number to 10); with ultracode on, the line
`ultracode` comes first and nothing else is added. It searches for papers and open-source
libraries, keeps the top N in the papers folder and writes `index.md` there.

- Confinement (Claude Code): only the papers folder and the session's working folder are
  writable; everything else in this project's folder but `.venv` is unreadable (code, README,
  judge, prompts, workflows, seeds, runs, memory, answers, jobs), and so are the workflow's own
  memory, answers, problem set and runs folder wherever they are. The researcher reuses the
  proposer's call path, so the runtime's own console lines (waiting, warnings) call it the proposer.
- Ultracode: the CLI is started with `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0`, so it waits for the
  sub-agents and workflows the session leaves running when its turn ends (by default Claude Code
  kills them 600 s later and still reports success). The proposer's ultracode calls get the same
  setting. A kill is recorded in the call's `warnings.json` and in the research's warnings.
- Records: `<parent of search.run_dir>/research/<local date and time>/` (`runs/research/` with
  `workflows/workflow.yaml`): `request.json` (task, number, papers folder, researcher, pid), `trash.json`
  (what was moved, and where), `call-001/` (the call's records: `prompt.txt` is exactly the text
  sent, `response.txt` the final message), `work/` (the session's working folder) and
  `result.json`. Only the folders there that hold a `request.json` are records (the UI keeps a
  research's console log in its own state folder, like any job's).
- `result.json` `status`: `complete` (warnings for a missing `index.md`, more sources than asked
  for, background work killed before it finished, or a `.gitkeep` the researcher deleted, which is
  put back; the call's other warnings, such as sub-agents that failed (`failed_tasks`) or web
  searches past the budget, are named with the path of its `warnings.json`), `failed` (the papers
  folder holds nothing at all after the session, or the session failed; exit code 1) or `paused`
  (usage limit, a signed-out CLI, a lasting outage, Stop). It also keeps the session's final
  message. A research is never continued: start it again to redo it.

## The loop

Each round (`search.iterations`, default 4):

1. Sample: the whole problem set (`batch_size: 0`) or a fresh random sample of `batch_size`.
2. Propose: the proposer studies memory, answers and its paper library, then writes
   `src/harness.py`, optional prompt files and `rationale.md`.
3. Evaluate: the challenger runs on every problem and the judge reviews each proof. The
   incumbent's earlier runs of the same problems are reused (`reevaluate_incumbent: false`). A
   problem that goes over a limit (see Limits and interruptions) is stopped, scored 0 and not judged.
4. Select, in this order: the challenger wins if it solves more problems; or as many (more than
   zero) with fewer weighted tokens, by more than `cost_margin` (10%); or as many, with weighted
   tokens within that margin, in less time by more than `time_margin` (10%); or, with time also
   within its margin, with a lower peak memory (RAM) by more than `memory_margin` (10%).
   Otherwise the incumbent stays. Tokens and time are summed, and the per-problem memory peaks
   averaged, over the problems each harness solved (`cost_scope: solved`; `all` for every
   problem). Memory is the last tie-breaker and is skipped when either harness has no figure.

Decisions and their reasons are in `memory/harnessN/result.json` and `runs/<name>/rounds.json`;
the incumbent is exported to `runs/<name>/best/` after every round.

**Pause and continue.** `run.py search --stop-after N` pauses the run once round N has completed
(round 1 is the seed round; `N >= search.iterations` is no pause): it writes
`runs/<name>/paused.json` (`after_round`, `next_round`, `iterations`, `at`, `reason`), prints
`Paused after round N of M. Continue with: run.py search --resume --config <path>` and exits 0.
`rounds.json` and `best/` are up to date then. `run.py search --resume` continues the same run with
round N + 1 (after the seed round: the proposer's first challenger); `--resume --stop-after K`
pauses again after round K, and a run already at or past K pauses at once without doing any
work (`after_round` is then the last completed round, which may be past K). `paused.json` is
removed whenever a search starts running rounds. A run also pauses by itself when it is
interrupted (the usage limit is reached, the provider keeps failing, or you stop it): `paused.json`
then has `reason: "interrupted"`, and resume continues the same round (see Limits and
interruptions). The requested pause is kept in `run.json`
(`stop_after`) until it happens: if round 1 fails, a plain `--resume` finishes round 1 and still
pauses before round 2; `--stop-after M` with `M >= search.iterations` cancels it. One search at a
time per `run_dir`: a search holds `runs/<name>/.lock`, and a second one (Continue clicked
twice, the UI and a terminal) stops with `Another search is running in <run_dir>`. Between rounds
you may change what does not make evaluations incomparable; see Resume.

With `search.evaluation_workers` above 1, evaluations run in parallel. If one fails (a base model
call that failed permanently, or a judge failure), no new evaluation starts, the ones
still running finish and are saved, each failure is logged with its problem id, and then the run
stops with the first error; `--resume` reuses every finished evaluation (and a finished solve
whose judging failed) and redoes only the failed ones. Ctrl+C or a stop from the UI pauses the
whole run with everything saved, work in flight included (see Limits and interruptions).

## The seed harness

Round 1 evaluates the seed, `seeds/goal/`, without a proposer call. It is the simplest harness
there is: one prompt and one call, `llm(prompt, goal=True)`. The meta-harness runs that call as a
Codex goal (next section) and enforces the limits and the pauses (the section after it), so the
harness has no loop, no count of turns and no checks of its own: it is one call. Set
`search.seed_harness: ''` to have the proposer write round 1 instead.

`seeds/` is git-ignored, like every folder that belongs to a run, so here is the whole of
`seeds/goal/harness.py`, the only file the seed needs (`seeds/goal/README.md`, 25 lines, says the
same in words and tells how to read the run's folder):

```python
"""The simplest harness: ask the base model to solve the problem, as a goal.

A goal is a Codex feature: the model keeps working, turn after turn, until it decides that the goal is
done and gives its final answer. The meta-harness runs the goal and enforces the limits (time, tokens)
and the pauses; this file only says what to ask.
"""

PROMPT = """Solve the following problem: give a complete, rigorous solution.

Your task is to resolve the problem, not to report on it. Saying that it is open, unknown or too hard
is not a solution, and neither is a partial result, a plan or a reduction to something unproved. If
you get stuck, keep working: try another approach. Mark the goal complete only when your final
message is a full solution, and then give the full solution as your final message.

PROBLEM:
{problem}"""


def solve(problem, llm):
    return llm(PROMPT.format(problem=problem.strip()), goal=True)
```

To recreate the seed, save that block as `seeds/goal/harness.py` and point `search.seed_harness` at
`../seeds/goal` (the shipped workflows do). The seed's `.md` and `.txt` files are part of a run's
identity (see Resume), so once a run has started, do not edit them.

## Goal mode: `llm(prompt, goal=True)`

A goal is a Codex feature: one persistent conversation, a thread, in which Codex itself keeps
starting turns until the model marks the goal complete. `llm(prompt, model=None, effort=None,
goal=False)` with `goal=True` runs the call that way, through `codex app-server`:

- The prompt is the first turn's input. The goal's objective is the prompt itself when it has at
  most 3,900 characters (the server refuses more than 4,000), else a fixed sentence that points at
  the first message.
- The call blocks until the goal is complete and returns the final answer: the last message of the
  turn in which the model marked the goal complete. It never returns early. It ends by completion,
  by a limit (the problem is stopped), by an interruption (the run is paused) or by a failure that
  cannot be retried. A goal the model marks `blocked`, or completes without giving an answer, is
  continued with an explicit turn.
- It needs a Codex base model: with a Claude base model, `llm(..., goal=True)` raises
  `ValueError("goal mode needs a Codex base model")` in the harness.
- A goal call counts as one call (`limits.max_calls`) and takes one `limits.max_parallel_calls`
  slot. There are no subagents and no checkpoint steering; Codex compacts the thread by itself at
  `target.compact_tokens`. The meta-harness sends no token budget: the limits are the workflow's,
  and `target.timeout_seconds` (the timeout of one plain call) does not apply to a goal.
- A goal session sees exactly what an exec call of the same base model sees: the same permission
  profile (the episode's working folder; `judge/`, `answers/`, `runs/` and `memory/` unreadable;
  web search only), no shell network, and no MCP server, plugin, hook or notify command of your
  Codex configuration. The app-server has no option to ignore that configuration, so each MCP
  server in the `config.toml` of your Codex home (`CODEX_HOME`, default `~/.codex`) is switched
  off by name, and the session fails closed, with a permanent error naming the server, if one is
  still active. Any tool other than the shell, file edits, web search and the plan is a permanent
  error too. Your Codex rules (`rules/*.rules` in the Codex home) can let a command run outside the
  sandbox, and the app-server cannot ignore them as `codex exec --ignore-rules` does: a goal
  session therefore refuses to start while such a file has a rule in it (a permanent error naming
  the file, before anything reaches the model). Move the file away, or set `MH_ALLOW_CODEX_RULES=1`
  to accept that risk. A `.codex` folder in the working folder (only the model can have made one,
  before a pause) stops the session the same way: Codex would read it as project settings.
- It is a real cost. A goal has no end of its own and can run for hours (one real turn lasted 21
  hours); the limits below are what bound it, and the tokens come out of the account's weekly
  limit. Use it where memory shows that it solves what plain calls do not.
- Unlike the other calls, a goal thread is saved by Codex (`~/.codex/sessions`): a goal needs a
  persisted thread, and that is what lets a paused goal continue. Their originator is `mh_goal`,
  so the weekly-limit attribution counts them as this run's own.

A goal call's folder (`call-NNN/`) has the files of any call (`prompt.txt`, `request.json` with
`"transport": "app-server"` and the goal, `launch.json`, `stdout.jsonl`, `stderr.txt`,
`process.json`, `usage.json`, `response.txt` for the final answer, `reasoning.json` and
`reasoning.md`) and `goal.json`: the thread id, the objective, the goal's status changes, the
turns and, for a goal that was resumed, `resumed_from`. `stdout.jsonl` is written in the dialect
of `codex exec --json`, so every reader works unchanged, plus new events: `usage.updated` (the
thread's exact running total of tokens), `goal.updated`, `context.compacted` and `rate_limits`.
`appserver.jsonl` may hold the raw protocol log; the account's credit balance is left out of it
and of the `rate_limits` events, which keep only the usage windows.

## Limits and interruptions

Two different things end work early, and the meta-harness treats them differently. Neither is the
harness's business: a harness cannot see, set or catch either one.

### Limits: a problem that costs too much is rejected

`limits.problem_timeout_seconds` and `limits.problem_token_limit` in the workflow file bound one
problem's evaluation (one harness run on one problem). Both are optional, 0 means no limit, and
both belong to the run's identity:

- `problem_timeout_seconds` is ACTIVE time: time spent paused, or waiting to retry a call, does
  not count (a retry that is running counts like any other work).
- `problem_token_limit` is weighted tokens, the number the UI shows (see "What is measured"),
  summed over every call of the evaluation, replayed ones included. It is checked on every
  `usage.updated` event of a goal session and after every plain call.

When one is exceeded the evaluation is stopped at once: its goal session is paused and killed,
plain calls are cancelled and the harness's process group is killed. Its work folder and call
folders are kept. The problem scores 0 with the category `LIMIT_EXCEEDED` (and `limit`: `time` or
`tokens`, the limit's value and what was used); the judge is not called, there is no `solution.md`
and no `verdict.json`, and nothing the harness had produced is used as an answer. A round's
summary counts such problems as `limit_exceeded`, the selection treats them as unsolved, and
`--resume` does not run them again: a limit is a finished, scored result. `HARNESS_FAILURE` stays
for a harness that crashed.

### Interruptions: the whole run pauses, nothing is lost

An interruption is something outside the evaluation that stops model work from going on:

- the account's usage limit is reached, or a CLI is signed out (every call fails the same way
  until you sign in again): at once, kind `usage_limit`;
- the provider, the network or the Codex app-server keeps failing for longer than the retry
  window below;
- you stop the run (Ctrl+C, SIGTERM, a closed terminal (SIGHUP), or Pause in the UI, a SIGINT):
  kind `stopped`.

It is not an interruption when a base model call fails for good (a configuration problem: an
unsupported model, a refused request, a policy error: the run fails as before and `--resume`
retries it), when the harness crashes (`HARNESS_FAILURE`), or when a limit is exceeded.

Any model call of the workflow can raise one: a base model call, a goal session, the judge, the
proposer, with either backend. Then the meta-harness stores everything and pauses everything.

**The retry window.** A call that fails for a transient reason (the provider unavailable or
overloaded, HTTP 5xx, 429 or 403, the network or the stream, an app-server crash, a startup stall
(`runtime.STARTUP_WATCHDOG`, 120 s of silence), an unexplained non-zero exit) is tried again after
30, 60, 120 and then 300 s each time, for 900 s of waiting at most
(`runtime.TRANSIENT_WINDOW_SECONDS`). That is the only retrying there is: no unbounded waiting, no
polling of the usage limit, no automatic resume. After the window, or at once for the usage limit,
the call raises an interruption. The time a call waits counts neither against
`limits.problem_timeout_seconds` nor in the evaluation's `seconds`. A retry gets a new `call-NNN`
folder (a failed one keeps its `error.json`) in the same working folder, and the failed attempts'
tokens count as far as the CLI reported them (a failed Codex attempt usually reports none; take the
real use from the weekly limit). The attempts do not count against `limits.max_calls`. While any
call waits, `runs/<name>/waiting.json` lists it (`{since, reason, calls: [{role, problem, call,
reason, attempts, last_error, since, next_check, state}], next_check, retry_now_file}`; it is
removed when none waits), the console prints a line when a call starts and ends waiting, and
`monitor.jsonl` has a `waiting` figure. **Retry now:** create the file `runs/<name>/retry-now` (the
UI's button does) and every waiting call is tried again at once; the runner deletes the file.

**Transient, permanent and the usage limit** are told by the CLI's own words. A usage limit (Codex
"You've hit your usage limit", `usage_limit_reached`, "out of credits", a goal in status
`usageLimited`; Claude Code "usage limit reached", "hit your ... limit", "out of extra usage", a
rejected `rate_limit_event`; looked for only in the call's error events and in the error lines of
its stderr, never in the model's text, and not when the provider refused the request with HTTP
400/404/422) interrupts at once. So does a signed-out CLI, found in the same places (Codex "...
logged out or signed in to another account. Please sign in again.", "Please log out and sign in
again", "Run codex login"; Claude Code "Not logged in · Please run /login", "Failed to
authenticate: ...", for example its OAuth token revoked with an HTTP 403, "Login expired"): the
pause's detail says "the CLI is signed out: <its words>" (a goal session's "Codex is signed out:
..."); sign in again, then continue. When the call's events name an HTTP status, its error says
what the provider answered ("(the provider answered HTTP 403: <its words>)"), and so do the
waiting line, `waiting.json` and the reason of an outage. Permanent, which fail at once because
they are configuration problems: the provider's own HTTP 400/404/422 refusal (an unsupported
model, an invalid request), read only from the error that ended the call (not from Codex's
"Reconnecting..." notices, which say that it is trying again by itself), policy and validation
errors (an unexpected or denied tool, a wrong model name, an MCP server that is still active), a
cancellation, the call's own timeout (`timeout_seconds`) and, for a goal session, a full context
window or an exhausted session budget. An ordinary rate limit (HTTP 429 without those words) is
transient, and so is HTTP 403: Codex's websocket was refused with "403 Forbidden" at the
provider's edge network for minutes at a time (10 times on 2026-10-05), so a 403 is waited out in
the window and then pauses the run; it never fails the call.

**The pause.** The first interruption wins (`runtime.INTERRUPT`) and every loop that waits notices
it within about half a second. At once, `runs/<name>/pausing.json` (`kind`, `detail`, `at`) says that
the pause has begun, whoever asked (a Ctrl+C in a terminal, a call that met the usage limit), so that
a UI can show "Pausing: <detail>"; it goes when `paused.json` is written, and a search that starts
removes one that a killed search left. A goal session saves its thread id, pauses its goal,
interrupts its turn and stops its app-server; plain calls are cancelled; harness processes are
stopped; judge and proposer calls in flight are cancelled (their folders stay as records). Each
evaluation writes `state.json` with status `paused`. The round waits for its evaluations: with
`search.evaluation_workers` above 1, 90 s at most, then it cancels those still running (resume
redoes them); with one worker the evaluation runs in the main thread, nothing bounds the wait, and
every call stops within seconds of the request. The round keeps every finished result and writes
`runs/<name>/paused.json`: `after_round` (the last
complete round), `next_round` (the round in progress), `iterations`, `at`, `reason: "interrupted"`
and `interruption: {kind, detail, at, paused: [problem ids]}`. `run.py` prints `Paused (interrupted:
<detail>). Everything is saved. Resume with: run.py search --resume --config <path>` and exits 0,
like a `--stop-after` pause. A failed or interrupted evaluation never cancels the others beyond
the pause itself. `run.py add-problems` pauses the same way (`added_problems.json` gets status
`paused` and the `interruption`); run it again to evaluate the rest.

**What is saved.** Besides the call folders, every attempt folder `solver-NNN/` has `state.json`,
written atomically at the start of the episode, at every call start and end, every 60 s while it
runs and at the pause: `status` (`running`, `paused`, `done` or `limit`), the absolute path of the
working folder, `launched_at`, `active_seconds`, `tokens_weighted`, one entry per call (`number`,
`dir`, `model`, `effort`, `goal`, `prompt_sha256`, `state` `running` or `done`, the goal's
`thread_id` and its usage) and `pause` (`kind`, `detail`, `at`). The sandbox's working folder,
`<run_dir>/sandbox/<name>/work`, survives a pause and is reused on resume; it is copied to
`solver-NNN/work/` and removed only when the episode ends for good (done, limit or failed).

**Resume.** `run.py search --resume` (Continue in the UI) continues the same round: it never starts
the next round's proposer early. A pending `--stop-after` still applies afterwards. In each
unfinished evaluation (a `solver-NNN` with no `result.json` whose `state.json` says `paused`, or
`running` after a crash):

- the attempt is resumed, not replaced: the working folder is reused (when it is gone, a warning
  is printed and a fresh attempt starts), `active_seconds` and the token totals are restored,
  call numbering goes on after the existing call folders, and the harness process is started
  again, so `solve()` runs again from the top;
- each `llm()` call is matched with `state.json`'s journal by (model, effort, goal, SHA-256 of
  the prompt), each entry used once. A call that was `done` returns its recorded `response.txt`
  at once: no new folder and no cost (its tokens already count). A goal call that was `running`
  gets a NEW call folder whose `goal.json` has `resumed_from`, and its session continues the same
  Codex thread (`thread/resume`). A plain call that was `running` runs again from scratch in a new
  call folder. A call with no entry is an ordinary new call.

Paused judging is done again as a new `judge-NNN` run after the solver's saved result (the solver
is not run again), and a paused proposal as a new `proposal-NNN`. This makes the seed trivially
resumable and keeps a harness with many calls working, provided it is deterministic given the model
replies; a harness whose calls differ on replay simply starts new calls from the first difference
(`warnings.json` says so).

**Stop.** Ctrl+C, SIGTERM or a closed terminal (SIGHUP, unless the run was started with `nohup`,
which ignores it) in `run.py search` or `run.py add-problems` request an interruption of kind
`stopped` and pause gracefully (the bound is the one above); a second Ctrl+C or SIGTERM exits at
once: the evaluations then save themselves as paused all the same, `paused.json` is written, and
`--resume` continues them in place. (A closed terminal can send SIGHUP twice, from the kernel and
from its shell: the second one changes nothing.) The UI's Pause (stop and save) only passes one
SIGINT on: the UI is a window onto the project and a remote control for it, never a part of it, so
it does not wait for `run.py`, freeze it or kill it,
however long the saving takes, and a run needs no UI to pause, to go on or to finish (a UI that is
closed, killed or restarted changes nothing about a run; with `--stop-jobs-on-exit` it asks its
searches once to pause when it exits, which is all it does). What the UI shows is read from the
run's own files and the process list, so a run started in a terminal looks exactly like one started
from the UI. The page says *pausing* until `run.py` has paused, and past 150 s *still pausing: the
project is saving its state* with a **Force stop (unsaved work is lost)** button: only a click on
it, confirmed in a dialog, kills `run.py` and everything it started (Continue then resumes from the
last saved state).

## Limits of the CLIs

The CLIs have built-in limits that can end a long session or quietly weaken it. The runner sets
these in the environment of every Claude Code call (proposer, researcher, Claude base model;
`runtime.CLAUDE_ENVIRONMENT`), and the call's `request.json` records them under `environment`
(a proposer's also has `CLAUDE_CODE_SUBPROCESS_ENV_SCRUB=1`, which keeps its shell commands from
seeing the CLI's environment):

- `CLAUDE_CODE_MAX_RETRIES=15`: the CLI's own retries of a failed API request, at their maximum
  (default 10, about 160 s; 15 is about 320 s). After them the session ends with an API error and
  cannot be resumed: the call starts again from nothing. 3 overloaded (529) answers in a row, or a
  retry-after above 60 s, still end it sooner.
- `DISABLE_AUTOUPDATER=1`: the runner's own calls never update Claude Code. Another Claude Code
  session on this machine still can, between two calls of a run: `claude` on PATH
  (`~/.local/bin/claude`) is a link that an update moves to the new version, with its own
  defaults. A call's `request.json` has `cli_path`, the file it ran (the version's folder; `codex
  exec` calls have it too, goal sessions not). For a run whose CLI must not change, give
  `command:` the full path of a version's file (`~/.local/share/claude/versions/<version>`, with
  `~` written out: the command is not run by a shell).
- `CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION=2000` when WebSearch is allowed: by default 200 per
  session, sub-agents included; after that every search returns "Web search was not performed"
  as an ordinary result. 2000 is still a cap: such results are counted in the call's
  `warnings.json` (`web_search_budget_hit`) and shown on the call page, but only those in the event
  stream, which holds the main thread's tool results and not those of workflow agents or
  sub-agents. The session's total of web search requests is in `usage.json` (`modelUsage`,
  `webSearchRequests`, sub-agents included; one WebSearch call makes up to 8).
- `CLAUDE_CODE_PRINT_BG_WAIT_CEILING_MS=0` with ultracode: by default the CLI kills the sub-agents
  and workflows still running 600 s after the turn ended, and reports success.

In a proposer's or researcher's call that completes, a sub-agent, workflow or background command
killed before it finished (`killed_tasks`) and a sub-agent or workflow that failed (`failed_tasks`,
with the CLI's error) are recorded in the call's `warnings.json` and shown on the call page. A
background command that exits with an error is not (Claude Code marks it failed too, but the model
gets its output as for any command), and an attempt that fails keeps its events only in
`failed-NN/stdout.jsonl`.

What remains (Claude Code 2.1.289, Codex 0.160.0):

- Claude Bash: a foreground command is killed after 2 min by default, 10 min at most; a background
  one after 30 min.
- Claude stream watchdogs: a stream with no event for 300 s, or no byte for 180 s, is cut (a partial
  reply ends with "API Error: The response stopped arriving"); a non-streaming retry is cut at 300 s.
- Claude ultracode: a sub-agent with no progress for 600 s is aborted (a failed task); a stalled
  workflow agent is rerun 5 times at most; 1000 `agent()` calls per workflow; 8 workflow agents at
  once (on a 10-core Mac); sub-agents nest 3 deep.
- Codex: the model sees at most about 10000 tokens of each tool output (the middle is cut; the
  records of an exec call keep all of it, a goal session's 200000 characters per command); a turn
  fails after 5 stream retries in about 6 s.
- Compaction: Codex at `compact_tokens` (150000 for the base model in the shipped workflows;
  244800, 90 % of 272000, without it, as for the judge); Claude near its 1M-token window, and it
  may clear old tool results after 65 min idle.
- The project: a failed call is retried after 30, 60, 120 and 300 s, for 900 s of waiting at most,
  then the run pauses (`runtime.RETRY_DELAYS`, `TRANSIENT_WINDOW_SECONDS`); the judge gets 3600 s per
  attempt (`judge.timeout_seconds`) and 2 attempts.

## Who can see what

| Who | Reads | Writes | Network |
| --- | --- | --- | --- |
| Harness code | its bundle, `problem.md` | the episode's working folder | none |
| Base models | the working folder | the working folder | web search only |
| Proposer | `memory/`, `answers/`, `jobs/`, `papers/` | its workspace, `papers/` | web search; shell and web fetch when `proposer.network` |
| Judge | the statement and proof in its prompt | nothing | web search |

Each problem runs in a fresh episode under `runs/<name>/sandbox/`; its working folder, the
trajectory, is then copied to memory. Only the controller reads `judge/` and the judge records in
`runs/<name>/judge/`; the proposer gets the judge's feedback from `verdict.json` and
`judge-fixed-proof.md` in memory. With `search.sandbox: true`, Codex sessions run under Codex
permission profiles and the harness under `codex sandbox` (tested on macOS), and the Claude
base model gets `--restricted` file tools and no shell. With `sandbox: false` or on native Windows,
only Codex's own sandbox modes and the prompts' rules apply.

A Claude Code proposer (`proposer.backend: claude`) is confined by Claude Code's own settings,
which `run.py` passes on the command line and which do not depend on `search.sandbox`:

- File tools (`--restricted`) reach only its workspace and four extra folders: `memory/`,
  `answers/`, the problem folder (a CSV/JSONL problem file is not a folder; `current_batch.json`
  carries its problems) and `papers/`. `memory/`, `answers/` and the problems are read-only: Edit
  and Write rules deny them and the Bash sandbox cannot write there. `papers/` and the workspace
  are writable.
- The judge is unreachable: `judge/`, `.git/` (its history still holds earlier copies of the
  judge's files), `archive/` (archived runs keep their judge records), `tests/` (the stand-ins
  there describe the judge's and the controller's protocol), the `judge/` and `sandbox/` folders
  of this run and of every run folder next to it that exists when the proposal starts, the
  controller's code (`run.py`, `runtime.py`, `research.py`, `storage.py`, `resources.py`,
  `limits.py`, `monitor.py`, `appserver.py`, `goal.py`) and `ui/` have Read, Edit and Bash-sandbox
  read and write denied,
  by path, one by one (never `runs/<name>/` or the repository as a whole: the workspace and the
  default `memory/` live there). A run folder created after the proposal starts is not covered.
  Folder names with `(` or `)` are refused for the folders listed above (they would end the
  rule early); other pattern characters (`*`, `?`, `[`, `]`, a leading `#` or `!`) are escaped. Credential folders
  of this machine (`~/.ssh`, `~/.aws`, `~/.codex`, `~/.claude`, ...) are unreadable to its shell,
  and most environment variables are scrubbed from its shell.
- Bash runs only inside Claude Code's sandbox (`failIfUnavailable`; no unsandboxed retry). With
  `proposer.network: true`, WebFetch and the shell can reach any host that does not resolve to a
  local address (the CLI refuses a bare `*` in the sandbox's own list, so this goes through a
  `WebFetch(domain:*)` rule, with a short list of research sites as a fallback); with `false`,
  no host. WebSearch follows `proposer.web_search`.
- `search.sandbox: false` leaves all of this as it is. It drops only the Codex permission profiles
  and `codex sandbox` (the harness episodes, and a Codex proposer, judge or base model then run
  with Codex's plain sandbox modes).
- Hooks, MCP servers, plugins, skills and auto-memory are off, and sessions are not saved.

## The judge

`judge/critic.py` makes one call with tcs-prover's critic prompt: it checks the proof against the
exact statement, fixes the bugs it can, and returns `PASS`, `PASS_WITH_FIX` or `REJECT`. A pass,
with or without fixes, scores 1; a reject, or a harness that fails or returns nothing, scores 0
(a problem that goes over a limit scores 0 without being judged). A malformed answer is retried
once; a second failure stops the run unscored. A judge call that fails for a transient reason is
tried again within the retry window, and after that, or at once for the usage limit, the whole run
pauses (see Limits and interruptions): on resume the proof is judged again, not solved again.
See [judge/README.md](judge/README.md).

## Defaults

| Role | Backend and model | Effort |
| --- | --- | --- |
| Proposer | Claude Code, claude-opus-5-5, with ultracode | `max` |
| Default base model, `llm(prompt)` | Codex, gpt-6.1-sol | `max` |
| Second base model, `llm(prompt, model="claude-opus-5-5")` | Claude Code, claude-opus-5-5, file tools and no shell | `high` |
| Judge | Codex, gpt-6.1-sol | `max` |

`target2.model: ''` turns the second base model off. Base models have web search, and the Codex
base model a shell without network. A harness may set the effort per call, run up to
`limits.max_parallel_calls` (2) calls at once, and run a call as a goal (`goal=True`, Codex base
model only). The call cap, the time limit and the token limit are off (0), except the judge's hour
per attempt. For an omitted key the code defaults are Codex for the proposer,
gpt-6.1-sol for a Codex model and claude-opus-5-5 for a Claude model, at effort `max`; the
shipped workflows choose the backends and efforts above. To use the Codex proposer instead, set `proposer.backend: codex`, its `command`,
`model` and remove `ultracode`.

The model roles are the **base model** (what a harness's `llm()` calls: the `target` section, and
`target2` for the second one), the **proposer** (it writes the harnesses) and the **judge**. The
files the runner writes keep the internal role name `student` for the base model: `role` in
`request.json` and `waiting.json`, `by_role` and `role` in `resources.jsonl`, `students` in
`context.json` and `launch.json`.

Native Windows cannot run a Claude proposer, because its shell cannot be sandboxed there: use
`proposer.backend: codex` (with a Codex `command` and `model`, and without `ultracode`), or
`command: [wsl, claude]`.

**Ultracode.** `proposer.ultracode: true` puts the keyword `ultracode` on the first line of the
proposer's prompt, which makes Claude Code orchestrate sub-agents with its Workflow tool, and
adds the Workflow, Agent, TaskOutput, TaskStop and ToolSearch tools to the call. Sub-agents are
asked to obey the same file, shell and network rules (not confirmed: see below); a sub-agent that
uses a file or shell tool outside the allowed set fails the proposal, and any other unlisted tool
it uses is recorded in `warnings.json`. It was
built and tested only against the stand-in `claude` in `tests/`: no real call has been made, so
the CLI's behaviour (headless keyword detection, background workflows in `--print`, token use) is
unverified. It can multiply the tokens and time of a proposal many times; set it to `false` for
one agent at max effort. Things that cannot be checked offline, and what the run does about each:
`--safe-mode` (always on, for isolation) lists "workflows" among the customizations it disables;
in the CLI's code the Workflow tool depends on the `enableWorkflows` setting (a valid key, passed),
not on safe mode, but only a real call shows it. If the session's tool list lacks Workflow and
Agent, or the proposer never calls either, `warnings.json` of the proposal says so
(`ultracode_unavailable`, `ultracode_unused`) and a warning is printed; the proposal itself still
counts. Before a paid run, make one cheap real call (`effort: low`, a trivial task) and read that
file; if ultracode is unused, try the call without `--safe-mode`. Whether sub-agents inherit the
deny rules and the Bash sandbox is also unconfirmed. With several result events, `usage.json`
keeps the last; the turn count of each is in `warnings.json` (`result_events`), so cumulative and
per-turn token counts can be compared. A proposal that ends without a final message is kept if its
files exist (`empty_final_response`). `ultracode` runs at the effort you set (not the CLI's own xhigh
"ultracode" effort level, which would lower `max`).

## What is measured: tokens, the weekly limit, time and memory

The CLIs run on subscription plans, so spend is measured in tokens and in the share of the
account's weekly limit.

- **Tokens by category**, per call, per model, per evaluation and per round: fresh input (not
  from the cache), cached input, cache writes, visible output and reasoning (Claude: its thinking
  tokens where the CLI reports them; they are part of its output). `codex exec` reports a call's
  tokens only when the call ends (`turn.completed`), so a running call's exact count is not known
  until then. A goal session is the exception: the app-server reports the thread's running total
  (the `usage.updated` events of its `stdout.jsonl`), so its tokens are exact while it runs and
  feed `limits.problem_token_limit`. Each evaluation's `result.json` (and `solver-NNN/result.json`) has a `tokens` block
  `{fresh_input, cached_input, cache_write, output, reasoning, total, weighted}` (`output` is the
  visible output, without reasoning), and `usage` per model carries the same keys. In a per-model
  `usage` block that has `fresh_input`, `output` is the visible output (reasoning apart) and
  `total` the sum of the five categories, while `input` stays inclusive (fresh, cached and cache
  writes); in older blocks (no `fresh_input`) `output` includes the reasoning.
- **Weighted tokens**, the selection's second criterion (the rule is still named `cost`) and the
  unit of `limits.problem_token_limit`:
  `fresh_input * 1 + cached_input * w_cached + cache_write * w_write + (output + reasoning) *
  w_out`, where each weight is the base model's `price_*` setting divided by its `price_input`
  (only the ratios matter; with `price_input: 0` the weights are 1, 0.1, 1.25 and 5). The shipped
  `price_*` numbers are the providers' published per-token list rates: gpt-6.1-sol 2, 0.10, 2.50,
  10 and claude-opus-5-5 4, 0.20, 5, 20 (both weigh 1 : 0.05 : 1.25 : 5: a cached input token
  counts a twentieth of a fresh one, a cache write 1.25 times, an output or reasoning token 5
  times); an omitted `price_*` gets the rates of its `model` when `run.MODEL_PRICES`
  lists it (gpt-6-astra 10, 1, 12.5, 50, that is 1 : 0.1 : 1.25 : 5; gpt-6-sol, gpt-6-luna,
  gpt-5.6-sol), else its backend's default model's. Weighted tokens are computed from the token
  counts for both backends, and always again from the stored counts with the current `price_*`
  settings (a stored `weighted` figure is never reused), so the `price_*` keys may change while a
  run is paused and every round, the earlier ones included, is then weighed alike. Rounds report
  `tokens_total`, `tokens_weighted` and their `_solved` versions.
- **The weekly limit.** While a search runs, `run.py` asks `codex app-server` for the Codex
  account's weekly window every minute (no model call) and writes it, with the run's memory, to
  `runs/<name>/monitor.jsonl` every 10 s: `{t, codex_weekly: {used_percent, window_minutes,
  resets_at, plan, credits}, codex_weekly_at, episodes: {episode: MB}, controller_mb,
  run_total_mb, waiting, source}` (`codex_weekly_at` is when the reading was taken; a reading
  older than three minutes is not repeated: `codex_weekly` is then null; `waiting` lists the calls
  that wait to be retried, see Limits and interruptions). `runs/<name>/limits_baseline.json` keeps the first reading, so the points
  spent since the run started can be told apart. The figure is account-wide: it includes
  everything else the account does, such as the Codex desktop app and other terminals. A run's own
  plain calls are ephemeral and appear in no session file, and its goal sessions are saved there
  under the originator `mh_goal` and skipped, so `limits.codex_sessions(since)` reads the other
  sessions' token records from `~/.codex/sessions` (incrementally, only files changed since
  then) and `limits.credits()` prices tokens in credits at OpenAI's rate card
  (`limits.RATE_CARD`); `limits.credits_per_point(plan)` estimates how many credits make one point
  of the window (about 330 on Pro, 157 on Edu Pro, refined from measured data). These are
  estimates that let the weekly rise be split between this run, other sessions and the rest; for
  example, six gpt-6.1-sol sessions of this run use about 35 credits per session-hour at the Sol
  card (about 0.6 points per hour on a Pro window), while a 15-points-per-hour rise seen once was
  the whole account. Claude Code prints a `rate_limit_event` (5-hour and 7-day utilization) into
  each call's `stdout.jsonl`; `limits.claude_from_stream()` reads the newest.
- **Time**: an evaluation's `seconds` is the harness run's active time (`active_seconds` in its
  `state.json`): the wall clock without the time it was paused or its calls waited to be tried
  again (`paused_seconds`; see Limits and interruptions).
- **Memory (RAM)**, the last criterion: every 10 s one `ps` snapshot gives the resident memory
  (RSS) of each running episode's processes: the harness program (`harness`), the `codex sandbox`
  wrapper (`sandbox`), each base model CLI (`student`) and everything a base model starts
  (`tool`). Each sample is a line of `solver-NNN/resources.jsonl` (`{t, total_mb, by_role,
  processes, top}`); when the episode ends, `solver-NNN/resources.json` holds its peak (`peak_mb`,
  when, by role and the top processes at the peak), average and MB-seconds, and `result.json` its
  `memory_peak_mb` and that summary (`memory`; null when `ps` is unavailable). A round's
  `memory_peak_mb` is the mean of the per-problem peaks over `cost_scope`. Pages shared between
  processes count in each, so the figures are upper bounds; an episode is sampled when it starts
  and then every 10 s, so the peak of a short episode (a few samples) is rough.

Proposer and judge calls are recorded (tokens in their call folders) but not compared. Records
written before this change have no `tokens` or `memory_peak_mb`: they are filled in when read,
from `usage` (with the current base models' `price_*` ratios) and from `solver-NNN/resources.json`
(or, when that is missing, from the samples in `solver-NNN/resources.jsonl`). Every record still
carries a legacy `cost_usd`; nothing shows or compares it.

`monitor.py --run-dir runs/<name> --memory-dir memory [--once]` samples a search started by older
code from outside, in the same file formats; for a search started by this code it is not needed
and stops at once.

## Where things live

| Path | Purpose |
| --- | --- |
| `run.py` | CLI and the sample → propose → evaluate → select loop; the limits and the pause |
| `runtime.py` | Model calls, sandboxes, harness episodes, tokens by category, interruptions |
| `appserver.py`, `goal.py` | The `codex app-server` client and the goal sessions of `llm(prompt, goal=True)` |
| `resources.py`, `limits.py` | Memory (RAM) sampling; the Codex weekly limit and Claude's rate-limit events |
| `monitor.py` | The same measurements, from outside, for a search started by older code |
| `storage.py`, `research.py` | Memory folders and index; the proposer's research journal |
| `prompts/` | The proposer's instructions (`proposer.md`, `proposer_research.md`); Start research's prompt (`research.md`) and default task (`research_task.md`) |
| `seeds/goal/` | The starting harness: one goal run of the problem |
| `judge/` | The critic judge |
| `jobs/`, `answers/` | Your problems and reference answers |
| `papers/` | The proposer's library: `INDEX.md` (ranked) and `notes/`; Start research replaces it with `index.md` and the top papers |
| `memory/harnessN/` | Each harness: `src/`, rationale, proposals, evaluations with trajectories |
| `runs/<name>/` | Run state, `rounds.json`, `paused.json` (`pausing.json` while one begins), `best/`, the proposer's workspace, judge records |

Memory, answers, papers, your problems, runs and `workflow.local.yaml` are git-ignored.

## Resume

`run.py search --resume` continues an interrupted or paused run in the same `run_dir`. It
compares the run's identity in `runs/<name>/run.json` with today's and refuses a difference,
naming each part and change (for example `settings: target.effort: max -> high`, `problem set:
03_dirmincut was changed`, `runner code: run.py was changed`). The identity holds what makes the
rounds' evaluations comparable:

- the settings, except the whole `proposer` section, `search.iterations`,
  `search.evaluation_workers` and the base models' `price_*` token weights: the base models,
  `limits`, the judge's settings, the selection rule (`cost_scope`, margins,
  `reevaluate_incumbent`), sampling (`benchmark`), the seed path, `search.sandbox` and the folders
  (a run started before `search.memory_margin` existed counts as having its default, 0.1);
- the problem files, the judge files the judge reads (`judge/*.py`, `judge/schema.json`,
  `judge/prompts/**`; not `judge/README.md`, hidden files or editor backups), the seed harness's
  files;
- the runner code: `run.py`, `runtime.py`, `storage.py`, `resources.py`, `limits.py`,
  `appserver.py` and `goal.py`.

These may change between rounds (for example while a run is paused): the proposer's settings
(backend, model, effort, ultracode, papers, network, timeout), `prompts/proposer.md`,
`prompts/proposer_research.md` and `research.py`, the answers, the number of rounds
(`search.iterations`, raised or lowered), `search.evaluation_workers` and the `price_*` keys of
`target` and `target2` (weighted tokens are always computed again with the current ones). `run.json` records them
under `soft`, refreshed at every start and resume, for information (an answers folder that
cannot be hashed is recorded as an error there and does not block). After a change to the
identity, undo it or start a new run in a new `run_dir`. Only when nothing but the runner code
changed (a fix to `run.py`, `runtime.py`, `storage.py`, `resources.py`, `limits.py`,
`appserver.py` or `goal.py`), `run.py search --resume --accept-runner-changes` goes on: it records `{at, old, new}` in `run.json`
(`accepted_source_changes`), stores the new hashes and warns that earlier rounds were produced by
the old code. Do not edit the runner or `judge/` while a run is in progress: it imports the
runner at start and reads the judge's prompts at every judge call. A run started before tokens,
the weekly limit and memory were measured (this change added `resources.py` and `limits.py` and
changed the other three) continues only with `--accept-runner-changes` (Continue in the UI asks
for it); its earlier rounds get their tokens and memory filled in as described above. The same
holds for a run started before goal mode, the limits and the pause protocol (they changed the
runner and added `appserver.py` and `goal.py`); that run's seed and settings are another matter
(see above), so it usually needs a new `run_dir`.

**Problems added to a started run.** Problem files added to the problem folder after the run
started, with nothing else changed (the runner code aside), can join it before round 2 exists:
`run.py search --resume --accept-new-problems` extends round 1's batch (a finished round 1 is
reopened and evaluations that exist are reused), and `run.py add-problems` evaluates round 1's
harness on them meanwhile, in a process of its own beside the run's search (`.added.lock`,
`added_problems.json`; with `batch_size: 0`). The UI offers both: Continue asks, and the Overview
has "Evaluate the added problems now".

**Pausing and resuming** are described under Limits and interruptions. Records that belong to
them: judge and proposer calls (`codex_call` and `claude_call` with role judge or proposer;
`judge/critic.py` is unchanged) that fail for a transient reason are tried again in the same folder
within the retry window, after the failed attempt's records are moved into `failed-NN/` there (and,
for the proposer, what it had written so far in `src/` and `rationale.md`, so the next attempt
starts clean). A permanent base model failure makes the episode an infrastructure error: the
evaluation is unscored and the run stops; resuming runs it again in a new `solver-NNN` folder. A
permanent proposal or judge failure also stops the run unscored (the judge retries a malformed
answer once); resuming retries it. If the run's process itself ends without a pause (a crash, a
power cut, a kill), nothing records one: `state.json` still says `running` (it was saved at the
last call start or end and every 60 s), and `--resume` continues that episode like a paused one.
Calls that finished are not repeated; what happened after the last save is lost (a goal goes on in
its thread, a plain call runs again). When the episode's working folder is gone, a warning is
printed and a new attempt starts. A `codex app-server` has a process group of its own, so one can
outlive a run.py that was killed outright. It is expected to end when its pipe to run.py closes
(not yet checked against the real Codex); if it does not, its goal keeps spending until it is
complete. The UI's banner lists such stray processes of its jobs; from a terminal, `ps` shows them.

Memory persists across runs, so later proposers learn from earlier ones; let only one run write to a
memory folder at a time.

Harness code runs as your user, inside the sandbox when it is on. The proposer sees the problems
and answers, so scores are development results, not held-out results. A judge pass is not a
formal proof certificate.

## Tests

```bash
.venv/bin/python -B -m unittest discover -s tests
```

Offline: stand-in `codex` and `claude` scripts in `tests/` replace the real CLIs, so the tests pin
the command lines and settings we send (including the Claude proposer's) and how events are
handled, not what the real CLIs then do. Goal sessions talk to `tests/fake_appserver.py`, a
stand-in for `codex app-server` that `fake_codex.py` starts when it is invoked as `app-server`; it
keeps its goal state in a file, so a new process can resume the same thread. A contract test
checks every request `goal.py` builds against the JSON Schema that `codex app-server
generate-json-schema --experimental --out DIR` writes (skipped when `codex` or `jsonschema` is
missing; that command makes no model call).
