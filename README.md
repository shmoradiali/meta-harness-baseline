# TCS meta-harness baseline

Searches for a better proof-writing harness: a Python program that drives student models to
prove open theoretical computer science problems. Each round a proposer model writes a
challenger harness, it runs on every problem in `jobs/`, a judge reviews each proof, and the
better harness is kept. The starting harness is tcs-prover's author node; the judge is
tcs-prover's critic node.

## Quick start

Requires Python 3.11+ and logged-in Codex and Claude Code CLIs (Claude Code runs the proposer and
the second student; `codex` runs the default student and the judge, and also the sandboxes).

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
starts the web UI.

## The loop

Each round (`search.iterations`, default 4):

1. Sample: the whole problem set (`batch_size: 0`) or a fresh random sample of `batch_size`.
2. Propose: the proposer studies memory, answers and its paper library, then writes
   `src/harness.py`, optional prompt files and `rationale.md`.
3. Evaluate: the challenger runs on every problem and the judge reviews each proof. The
   incumbent's earlier runs of the same problems are reused (`reevaluate_incumbent: false`).
4. Select: the challenger wins if it solves more problems; or as many (more than zero) at a cost
   lower by more than `cost_margin` (10%); or as many, at a cost within that margin, in less time
   by more than `time_margin` (10%). Otherwise the incumbent stays. Cost and time are summed over
   the problems each harness solved (`cost_scope: solved`).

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
removed whenever a search starts running rounds. The requested pause is kept in `run.json`
(`stop_after`) until it happens: if round 1 fails, a plain `--resume` finishes round 1 and still
pauses before round 2; `--stop-after M` with `M >= search.iterations` cancels it. One search at a
time per `run_dir`: a search holds `runs/<name>/.lock`, and a second one (Continue clicked
twice, the UI and a terminal) stops with `Another search is running in <run_dir>`. Between rounds
you may change what does not make evaluations incomparable; see Resume.

With `search.evaluation_workers` above 1, evaluations run in parallel. If one fails (a student
call that failed even after its retries, or a judge failure), no new evaluation starts, the ones
still running finish and are saved, each failure is logged with its problem id, and then the run
stops with the first error; `--resume` reuses every finished evaluation (and a finished solve
whose judging failed) and redoes only the failed ones. Ctrl+C or a stop from the UI cancels all
running evaluations at once.

Round 1 evaluates the seed, `seeds/tcs_prover/`, without a proposer call: the author node of
tcs-prover's `author_critic_cheap.yaml` (commit cac2744) as `solve(problem, llm)`, with fresh
sessions that share `PROOF_STATE.md` and `LEMMAS.md`. Its `README.md` maps each part. Set
`search.seed_harness: ''` to have the proposer write round 1.

## Who can see what

| Who | Reads | Writes | Network |
| --- | --- | --- | --- |
| Harness code | its bundle, `problem.md` | the episode's working folder | none |
| Students | the working folder | the working folder | web search only |
| Proposer | `memory/`, `answers/`, `jobs/`, `papers/` | its workspace, `papers/` | web search; shell and web fetch when `proposer.network` |
| Judge | the statement and proof in its prompt | nothing | web search |

Each problem runs in a fresh episode under `runs/<name>/sandbox/`; its working folder, the
trajectory, is then copied to memory. Only the controller reads `judge/` and the judge records in
`runs/<name>/judge/`; the proposer gets the judge's feedback from `verdict.json` and
`judge-fixed-proof.md` in memory. With `search.sandbox: true`, Codex sessions run under Codex
permission profiles and the harness under `codex sandbox` (tested on macOS), and the Claude
student gets `--restricted` file tools and no shell. With `sandbox: false` or on native Windows,
only Codex's own sandbox modes and the prompts' rules apply.

A Claude Code proposer (`proposer.backend: claude`) is confined by Claude Code's own settings,
which `run.py` passes on the command line and which do not depend on `search.sandbox`:

- File tools (`--restricted`) reach only its workspace and four extra folders: `memory/`,
  `answers/`, the problem folder (a CSV/JSONL problem file is not a folder; `current_batch.json`
  carries its problems) and `papers/`. `memory/`, `answers/` and the problems are read-only: Edit
  and Write rules deny them and the Bash sandbox cannot write there. `papers/` and the workspace
  are writable.
- The judge is unreachable: `judge/`, `.git/` (its history still holds earlier copies of the
  judge's files), the `judge/` and `sandbox/` folders of this run and of every run folder next to
  it that exists when the proposal starts, the controller's code (`run.py`, `runtime.py`,
  `research.py`, `storage.py`) and `ui/` have Read, Edit and Bash-sandbox read and write denied,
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
  and `codex sandbox` (the harness episodes, and a Codex proposer, judge or student then run
  with Codex's plain sandbox modes).
- Hooks, MCP servers, plugins, skills and auto-memory are off, and sessions are not saved.

## The judge

`judge/critic.py` makes one call with tcs-prover's critic prompt: it checks the proof against the
exact statement, fixes the bugs it can, and returns `PASS`, `PASS_WITH_FIX` or `REJECT`. A pass,
with or without fixes, scores 1; a reject, or a harness that fails, times out or returns nothing,
scores 0. A malformed answer or a failed call is retried once; a second failure stops the run
unscored. See [judge/README.md](judge/README.md).

## Defaults, cost and time

| Role | Backend and model | Effort |
| --- | --- | --- |
| Proposer | Claude Code, claude-opus-5-5, with ultracode | `max` |
| Default student, `llm(prompt)` | Codex, gpt-6.1-sol | `max` |
| Second student, `llm(prompt, model="claude-opus-5-5")` | Claude Code, claude-opus-5-5, file tools and no shell | `high` |
| Judge | Codex, gpt-6.1-sol | `max` |

`target2.model: ''` turns the second student off. Students have web search, and the Codex student
a shell without network. A harness may set the effort per call and run up to
`limits.max_parallel_calls` (2) calls at once. Call caps and timeouts are unlimited, except the
judge's hour per attempt. For an omitted key the code defaults are Codex for the proposer,
gpt-6.1-sol for a Codex model and claude-opus-5-5 for a Claude model, at effort `max`; the
shipped workflows choose the backends and efforts above. To use the Codex proposer instead, set `proposer.backend: codex`, its `command`,
`model` and remove `ultracode`.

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
the CLI's behaviour (headless keyword detection, background workflows in `--print`, cost) is
unverified. It can multiply the cost and time of a proposal many times; set it to `false` for
one agent at max effort. Things that cannot be checked offline, and what the run does about each:
`--safe-mode` (always on, for isolation) lists "workflows" among the customizations it disables;
in the CLI's code the Workflow tool depends on the `enableWorkflows` setting (a valid key, passed),
not on safe mode, but only a real call shows it. If the session's tool list lacks Workflow and
Agent, or the proposer never calls either, `warnings.json` of the proposal says so
(`ultracode_unavailable`, `ultracode_unused`) and a warning is printed; the proposal itself still
counts. Before a paid run, make one cheap real call (`effort: low`, a trivial task) and read that
file; if ultracode is unused, try the call without `--safe-mode`. Whether sub-agents inherit the
deny rules and the Bash sandbox is also unconfirmed. With several result events, `usage.json`
keeps the last; the cost of each is in `warnings.json` (`result_events`), so cumulative and
per-turn token counts can be compared. A proposal that ends without a final message is kept if its
files exist (`empty_final_response`). `ultracode` runs at the effort you set (not the CLI's own xhigh
"ultracode" effort level, which would lower `max`).

Prices in USD per million tokens are settings of each student (`price_input`,
`price_cached_input`, `price_cache_write`, `price_output`). The shipped numbers (Codex 10, 1, 12.5,
50; Claude 10, 0.25, 12.5, 50) are placeholders, not the real prices of gpt-6.1-sol and
claude-opus-5-5: set those, the cost criterion depends on them. Claude Code reports each call's own cost, which is used instead for
claude-opus-5-5, so its prices matter only when the CLI reports none. A Codex call costs its
uncached input, cached input, cache writes and output (reasoning included) at those prices. An
evaluation's `cost_usd` sums its student calls and `seconds` is the harness run's wall clock;
proposer and judge calls are recorded but not compared.

## Where things live

| Path | Purpose |
| --- | --- |
| `run.py` | CLI and the sample → propose → evaluate → select loop |
| `runtime.py` | Model calls, sandboxes, harness episodes, usage and cost |
| `storage.py`, `research.py` | Memory folders and index; the proposer's research journal |
| `prompts/` | Proposer and research instructions |
| `seeds/tcs_prover/` | The starting harness |
| `judge/` | The critic judge |
| `jobs/`, `answers/` | Your problems and reference answers |
| `papers/` | The proposer's library: `INDEX.md` (ranked) and `notes/` |
| `memory/harnessN/` | Each harness: `src/`, rationale, proposals, evaluations with trajectories |
| `runs/<name>/` | Run state, `rounds.json`, `best/`, the proposer's workspace, judge records |

Memory, answers, papers, your problems, runs and `workflow.local.yaml` are git-ignored.

## Resume

`run.py search --resume` continues an interrupted or paused run in the same `run_dir`. It
compares the run's identity in `runs/<name>/run.json` with today's and refuses a difference,
naming each part and change (for example `settings: target.effort: max -> high`, `problem set:
03_dirmincut was changed`, `runner code: run.py was changed`). The identity holds what makes the
rounds' evaluations comparable:

- the settings, except the whole `proposer` section, `search.iterations` and
  `search.evaluation_workers`: the students, `limits`, the judge's settings, the selection rule
  (`cost_scope`, margins, `reevaluate_incumbent`), sampling (`benchmark`), the seed path,
  `search.sandbox` and the folders;
- the problem files, the judge files the judge reads (`judge/*.py`, `judge/schema.json`,
  `judge/prompts/**`; not `judge/README.md`, hidden files or editor backups), the seed harness's
  files;
- the runner code: `run.py`, `runtime.py` and `storage.py`.

These may change between rounds (for example while a run is paused): the proposer's settings
(backend, model, effort, ultracode, papers, network, timeout), `prompts/proposer.md`,
`prompts/research.md` and `research.py`, the answers, the number of rounds
(`search.iterations`, raised or lowered) and `search.evaluation_workers`. `run.json` records them
under `soft`, refreshed at every start and resume, for information (an answers folder that
cannot be hashed is recorded as an error there and does not block). After a change to the
identity, undo it or start a new run in a new `run_dir`. Only when nothing but the runner code
changed (a fix to `run.py`, `runtime.py` or `storage.py`), `run.py search --resume
--accept-runner-changes` goes on: it records `{at, old, new}` in `run.json`
(`accepted_source_changes`), stores the new hashes and warns that earlier rounds were produced by
the old code. Do not edit the runner or `judge/` while a run is in progress: it imports the
runner at start and reads the judge's prompts at every judge call.

A student call that fails is retried: up to `runtime.CALL_RETRIES` (6) more times, after 60 s,
300 s, 900 s and then 1800 s each time (`runtime.RETRY_DELAYS`; about 1.85 h in all, so a
provider outage of that length does not discard every running episode), each attempt in its own
`call-NNN` folder (a failed one keeps its `error.json`) in the same working folder (a retry sees
whatever the failed attempt wrote there). The harness sees one `llm()` call that returns when an
attempt succeeds; retries do not count against `limits.max_calls`, but `calls` counts every
attempt and the failed attempts' tokens count in the evaluation's cost as far as the CLI reported
them: a failed Codex attempt usually reports no usage (only a completed turn does) and is counted
at $0, so take real spend from the provider's dashboard. A cancellation, the call's own timeout
(`timeout_seconds`) and deterministic policy or validation errors (an unexpected tool, a denied
tool, a wrong model name) are not retried. When the last attempt fails, or the problem's time
limit passes while a call waits to retry or while a retry is running, the episode is an
infrastructure error: the evaluation is unscored and the run stops; resuming runs it again in a
new `solver-NNN` folder. A failed proposal or judge call also
stops the run unscored (the judge retries a malformed answer once); resuming retries it. Memory
persists across runs, so later proposers learn from earlier ones; let only one run write to a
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
handled, not what the real CLIs then do.
