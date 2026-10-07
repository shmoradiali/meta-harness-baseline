# Web UI

A local browser interface for the meta-harness search: configure it, start and stop it,
watch where it is, and read everything that was sent to a model provider and what it used.

```console
python ui/web_ui.py
```

It prints an address such as `http://127.0.0.1:8766/#t=…` and opens it. Options:
`--no-browser`, `--port N`, `--config PATH`, and `--stop-jobs-on-exit` (ask the running
jobs to stop when the UI exits: a search is asked once to pause and saves by itself; by default
nothing is done to them and they keep running, see [Stopping](#stopping);
`--keep-jobs` is still accepted and changes nothing). Only one UI
runs per state folder: started a second time, it prints the address of the one already
running. For a separate instance, set `MH_UI_STATE` to another folder.

## What it needs

The UI server is standard library plus PyYAML and starts on Python 3.8 or newer. `run.py`
and the judge need Python 3.11+ with `requirements.txt`, so the UI launches them with a
separate interpreter. The **System** page lists the interpreters it found, says exactly
what each one is missing, and can create a private `.venv` for you.

## Pages

| Page | What it answers |
| --- | --- |
| Overview | What the run is aiming for, which stage of which round it is in (as a live diagram), whether it is running, paused or interrupted, what each round decided, the problems added to the problem folder since the run started (and their separate evaluation), the tokens used so far (exact for finished calls and for goal sessions, estimated for other calls in flight), the weekly limit, the memory (RAM) of the run, console output. Check, Start (optionally with a pause), Continue / Resume, Pause (stop and save), evaluate the added problems, Start research (collect papers before a run, with its own card), offline demo. |
| Problems | The problem set (`jobs/`: one file per problem, `.md`, `.txt`, `.tex` or no extension) and the reference answers (`answers/<id>.md`, `.txt`, `.tex` or `answers/<id>`): add, edit, rename, delete. |
| LLM ledger | Every model call: the exact prompt, requested settings, the full event stream including what tools returned to the model, the reply, its tokens by kind (fresh input, cached input, cache write, visible output, reasoning) and weighted tokens, time; goal sessions with their thread, turns and goal status changes. Filter, chart, export. |
| Harnesses | Each harness in memory: code and prompts, rationale, changes against the incumbent it faced, every evaluation, the proposal that produced it. |
| Scoreboard | Every problem against every harness, with the judge's verdict, weighted tokens, time and peak memory of each evaluation. |
| Settings | Every setting `run.py` accepts (problem set, rounds and selection rule, seed harness, folders, proposer with its CLI (Codex or Claude Code) and ultracode switch, both base models with their token weights, limits, judge), the prompt files (the research prompt and its default task, the proposer's two, the judge's two), a raw YAML editor. Validate asks `run.py` itself, including whether an existing run can still be continued and, if not, which part of its identity changed. |
| Solve one | `run.py solve` for one harness and one problem, and the judge on the resulting proof. |
| System | Interpreter choice and setup, installed CLIs, the offline test suites, background jobs. |
| Guide | How the loop works, pausing and continuing, what leaves the computer, retries and failures, the file layout. |

**Run offline demo** (Overview) runs the real loop with local stand-in programs in place
of the three models, in its own folder under `runs/ui-demo/`. Nothing is sent to a provider.
The demo's proposer is the Claude Code stand-in (`ui/demo/fake_claude.py`, in its proposer part), so
it exercises the same path as the shipped workflow's Claude proposer; the first base model and the
judge use the Codex stand-in. Round 1 runs the real seed (`seeds/goal`), so its goal sessions talk to the
app-server stand-in (`ui/demo/fake_appserver.py`, which `fake_codex.py` starts when it is run as `app-server`):
one to three turns by the difficulty of the problem, a compaction in a long one, and a thread that a new process can
resume. `MH_DEMO_SCENARIO=usagelimit` makes the first goal that reaches its second turn fail once with the usage limit,
which pauses the run: the Overview then shows the interruption, and Continue resumes it.

The pages name the three models of a search by their roles: the **proposer** (writes each
harness), the **base model** (the model a harness calls with `llm(prompt)`; a workflow file can
name two) and the **judge** (the critic that scores each proof). The records on disk and the API
still call the base model's role `student` (the `kind` and `role` values, the `student` and
`students` fields) and its workflow sections `target` and `target2`. The pages put those into
their own words everywhere they write a label or a sentence; only the raw files they show as
recorded (`request.json`, `launch.json` and the like) keep the old name.

## A call in full

A row of the ledger, a proposal, a base model call or a critic call of an evaluation opens the same dialog. It opens on
**Prompt and response**: a compact header (the call's id, how it ended, model and effort, duration, tokens, which round,
harness, problem and call it is), then two blocks that are always in view: *Sent to the base model* (or the proposer, or the
judge), the exact text piped to the Codex or Claude Code CLI, and *Returned by the CLI*, its final message exactly as returned,
followed by a collapsed *Reasoning summary the CLI exposed*. Both texts are shown verbatim in a scrollable box (Copy,
Download, and Rendered to read them as Markdown); nothing is parsed, highlighted or relabelled. A call that failed or has no
final message says so plainly, with the recorded error. The other panels are tabs after it: Timeline (every event, with the
tool results returned to the model), Goal details (goal sessions only: thread id, turns, goal status changes, compactions and
the exact running token total from the `usage.updated` events), Tokens, Sandbox, Settings (with the harness run the call belongs
to and, collapsed, *About this record*: what the record shows and does not show) and Files. The Harness run tab of an evaluation
lists the harness run's limits as the workflow set them, its state when it was paused, and, collapsed, *What the harness printed
(harness.log)* with its line count (the first 64 KB; the API sends `log`, `log_truncated`, `log_bytes` and `log_lines`, and the
block is left out when the file is missing).

## The proposer: Codex or Claude Code

Settings > Proposer chooses the CLI (`proposer.backend`), as each base model does. The shipped
`workflow.yaml` uses Claude Code with `claude-opus-5-5` at effort `max` and **ultracode** on;
a workflow file that leaves `backend` out gets Codex, as run.py does. With Claude Code the model,
command and reasoning capture follow the CLI, and the Codex-only Windows sandbox is hidden;
`ultracode` appears only for Claude Code. The ledger records a Claude Code proposal like a Claude
base model call (stream, tokens, reasoning), plus its folders: read-only, writable and hidden.
Ultracode lets the proposer start sub-agents; their events are marked "sub-agent" in the call's
timeline. It has not been tried against the real CLI here (the UI and its tests use stand-ins only),
and it can multiply the tokens and time of every proposal.

## Tokens, the weekly limit and memory

The UI never shows money: the CLIs run on subscriptions, so a run is measured in what those limit.

- **Tokens by kind.** Every call's tokens are split into fresh input, cached input, cache writes,
  visible output and reasoning (Codex's reasoning tokens; Claude Code's thinking tokens where it
  reports them), per call, role, model, harness, problem and round. Records written by older code
  (no `tokens` block in `result.json`) are backfilled from their `usage`.
- **Weighted tokens** are what the selection rule compares: each kind counted with the base model's
  token weight. The `price_*` settings are these weights; only their ratios matter (what one cached,
  cache-write or output token counts against one fresh input token; with an input weight of 0, 1 /
  0.1 / 1.25 / 5 apply). The defaults are the official rates of the default models (`ui/ledger.py`
  MODEL_PRICES mirrors `run.py`'s; gpt-6.1-sol and claude-opus-5-5 count 1 : 0.05 : 1.25 : 5). Every
  figure, earlier calls and rounds included, is weighed with the weights the workflow file sets now:
  by the base model that runs the same model, else the first base model on the same backend (as
  `runtime.profile_for`); a model no base model runs keeps the weights recorded with its calls. A
  Claude Code call's own reported cost is not used.
- **Live.** Codex reports a call's tokens only when its turn ends. Until then the Overview and the
  ledger show, separately from the exact totals, a lower-bound estimate from the call's event
  stream with what it has done so far (model steps, commands, searches, file edits): every model
  step resends the prompt and the session so far, so the input is counted per step (characters at
  about 3.5 per token; 10-53% of the exact input on the live run's finished calls, never above).
  A call whose CLI has printed nothing has no estimate and is flagged as a possible startup stall
  after 120 s. A goal session is the exception: its server reports the thread's running total as it goes (the
  `usage.updated` events of its stream), so its live figure is exact up to its last finished request and is shown without
  "at least". Cells of a round that is running show their evaluation's tokens so far.
  `/api/usage` serves this to the Overview every ~10 s (the chart series about once a minute).
- **Weekly limit.** The Codex account's weekly window, read through `codex app-server` (no model
  call, cached for 30 s, read in the background), the run's history from `<run_dir>/monitor.jsonl`
  and the reading before the run from `limits_baseline.json`: points used and spent since the run
  started, the account's pace (measured from the steps of the whole-point reading over the last
  3 h, never 0 once a step was seen), when the limit would be reached at that pace (with a warning
  when that comes before the reset or before the running problems' time limits), and Claude Code's
  own 7-day utilization from its newest `rate_limit_event`. The window is account-wide, so the
  panel also estimates who used it since the run started (`limits.py`: its RATE_CARD, credits per
  point of the plan and the reader of `~/.codex/sessions`): this run's Codex calls, the account's
  other Codex sessions (desktop app, other terminals) and what neither explains, with this run's
  own pace and when it alone would use up the window.
- **Retrying calls.** A call that failed for a reason that may pass is tried again for about 15 minutes; while any
  waits, the runner writes `<run_dir>/waiting.json` and the Overview lists the calls (a **Retry now** button, which
  creates `<run_dir>/retry-now` through `POST /api/run/retry-now`, appears only when the file offers it). Nothing waits
  for the usage limit: a call that hits it pauses the whole run (see Pausing and continuing). The evaluation drawer
  shows the time a harness run waited (`paused_seconds`, `waits`). The warning under the weekly limit says whether the
  run's code pauses (its run.json hash of runtime.py is the file's next to the UI and that file has the pause
  protocol, `pauses_supported`) or is not the code next to the UI.
- **Memory (RAM).** The resident memory of the run's processes from `monitor.jsonl` (run total and
  every episode, peak so far) and of each episode by role (harness program, sandbox, base model
  CLIs, tools) from `solver-NNN/resources.jsonl`; `resources.json` names who held the memory at the
  peak. The evaluation drawer has a Memory tab; the Scoreboard and Harnesses show peak MB. Memory is
  the selection rule's last tie-breaker (`search.memory_margin`, shown in Settings).

The selection order is: problems solved, then weighted tokens (`cost_margin`), then time
(`time_margin`), then memory (`memory_margin`).

## Pausing and continuing

A run can stop on request after a round and go on later as the same run. The Start and Continue
dialogs have an optional **Pause after round** field (`run.py search --stop-after N`): once round N
is complete, run.py writes `paused.json` in the run folder and exits normally. The Overview then
says *Paused after round N* and shows **Continue**, which runs `run.py search --resume` (round
N + 1: the proposer writes a new harness). A typical first run pauses after round 1, the seed
harness on every problem, so that its results can be read before any proposer call.

A run also pauses by itself when it is **interrupted**: the usage limit is reached, the provider keeps
failing for about 15 minutes, or the **Pause (stop and save)** button (a SIGINT) is pressed. run.py then saves
everything (each goal session's thread, the working folder of every problem, the calls that finished), writes
`paused.json` with `reason: "interrupted"` and an `interruption` (kind, detail, the problems saved mid-way) and
exits with code 0. While it saves, run.py's `pausing.json` (written at the first request to pause, also by a
Ctrl+C in a terminal or a usage limit that this UI knows nothing about) makes the Overview say *Pausing: <why>*.
Once paused it says *Interrupted: <why>. Everything is saved, including each goal's thread.
Resume continues from here* and offers **Continue**, whose dialog says that the round resumes (the proposer does not
write a new harness first). Evaluations that were saved mid-way are shown as *Paused* (from their `state.json`);
a problem stopped at `limits.problem_timeout_seconds` or `limits.problem_token_limit` is shown as *Stopped at the
limit (no output)* (category `LIMIT_EXCEEDED`: scored 0, not judged, not run again by Continue).

- A pause asked for and not reached yet is kept in `run.json` (`stop_after`), so a failed round
  that is continued still pauses there. The Continue dialog shows it and can cancel it (it then
  passes `--stop-after` with the number of rounds).
- Between rounds you may change the proposer's settings and prompts (`prompts/proposer.md`,
  `prompts/proposer_research.md`), the reference answers, the number of rounds and
  `search.evaluation_workers`. Continuing is refused after a change to the problems (problems
  added before round 2 starts are the exception, below), the judge, the base models, the limits,
  the seed harness, the selection settings or the runner code (`run.SOURCES`: `run.py`,
  `runtime.py`, `storage.py`, `resources.py`, `limits.py`, `appserver.py`, `goal.py`); Settings >
  Validate lists what differs, in run.py's own words (`run.resume_check`).
- When only the runner code changed, Continue asks for a confirmation in the page ("earlier
  rounds were evaluated with the old code") and then passes `--accept-runner-changes`.
- Problem files added to the problem folder after the run started (nothing else differs, apart
  from the runner code) can join the run while round 2 does not exist: Continue lists them, asks,
  and passes `--accept-new-problems` (job body `accept_new_problems`; one dialog with
  `accept_runner_changes` when both apply). Round 1 then also evaluates them, a finished round 1
  is reopened, and evaluations that exist are reused. **Evaluate the added problems now**
  (Overview, Problems) starts `run.py add-problems` as a job of its own (kind `add_problems`) to do
  that work beside the search, or while the run is paused; a search cannot start until it ends.
  The state (`/api/state`) carries `added` (also as `run.added`: `status` running, done, failed
  or stopped, `problems`, `pid`, `started`, `ended`, `error`, `running` while a process holds
  `<run_dir>/.added.lock`), `added_job` (this UI's job) and `external_added` (processes started
  outside it, `here` when they work on this run: shown with a Stop button); the resume check
  carries `added_problems` and `new_problems`.
- One search per run folder: a running `run.py search` holds `<run_dir>/.lock` (its pid is
  inside). A search started from a terminal shows as running outside the UI, with Stop, and its
  pause shows like any other.
- When `workflows/workflow.local.yaml` exists, the UI selects it on start unless you last chose
  a file of your own, so Continue works on the run it started without choosing anything.

A base model call that fails for a reason that may pass is tried again after 30, 60, 120 and 300 s
(then 300 s again) for 15 minutes in all, unless the provider refused the request; the ledger marks
those attempts "Failed, retried". A refusal quotes the provider's own words, and the failed job's
notes say what to do (choose another model, or update Claude Code with `claude update`). The System
page shows the installed `codex` and `claude` versions.

**Seed harness** (Settings, under Search) is the harness round 1 runs without a proposer
call, `seeds/goal/` in the shipped workflow (one goal run of the problem). Point it at any folder that holds a
`harness.py`, such as the `best/` folder of an earlier run, to start from a harness you
already have; every later proposal has to beat it.

## Start research

**Start research** (Overview, at any time; in the header beside **Start search** before a run exists)
collects papers and open-source libraries for a task into the papers folder (`proposer.papers_dir`),
as a step before a run. Its dialog shows the task (prefilled from `prompts/research_task.md`; what is
typed there is used for that research only), **Keep the top** (default 10, a whole number from 1), the
researcher (the proposer's CLI, model, effort and ultracode switch) and the papers folder, and says
that everything in that folder except `.gitkeep` is moved to the Trash, not deleted. Start runs
`run.py research --config <file> --task=<text> --keep-top <n>` as a job of its own (kind `research`),
detached like a search: the next UI adopts it, Pause sends it one SIGINT, and Force stop is offered
only once a pause takes longer than usual. The prompt is `prompts/research.md` with `{task}`,
`{keep_top}`, `{papers_dir}` and `{date}` filled in (Settings > Prompt files edits it; a placeholder
taken out is warned about, not refused). Each research keeps its records in
`<parent of search.run_dir>/research/<time>/` (`request.json`, `trash.json`, `call-001/` whose
`prompt.txt` is the exact prompt sent, `work/`, `result.json`); the Overview's **Research** card
shows the newest one of this papers folder (`/api/state` `research`; a record of another papers
folder in the same runs folder is not shown): its status (*finished with warnings* when it warned or
wrote no `index.md`; *failed* when the papers folder holds nothing afterwards), run.py's warnings,
the researcher's final message, and buttons for `index.md`, the prompt sent, the answer, the CLI's
messages, the reasoning summary, the call's `warnings.json` and the **Call page**. The researcher's
call is in the LLM ledger with the role *researcher* (scope *Everything in memory*: it belongs to no
run), so its call page shows the session live, event by event, with its tokens.
A paused research is not continued: start it again (it moves the folder's contents to the Trash
first). Starting it while a search runs whose proposer uses the papers folder (this workflow file's,
or another one's that names the same folder) is allowed; the dialog warns that the proposer reads the
papers folder (read-only). The dialog also warns when a research on that papers folder runs now,
also one started in a terminal (its `request.json` names a live `run.py research`). One research per
papers folder runs from this UI at a time: the server refuses a second one while the first runs (two
would move each other's downloads to the Trash), the one refusal of this feature, like the lock that
keeps two searches out of one run folder.

## Where the information comes from

The UI keeps no record of its own about a run. Progress, verdicts and the ledger are read
from the files `run.py` and the judge already write (`runs/<name>/`, `memory/`), so a run
started from a terminal looks the same as one started here.

The ledger shows what this project sent: the prompt piped to each CLI, the settings, and,
from the saved event stream, everything tools returned to the model during the session.
It cannot show the system prompt and tool definitions the Codex and Claude Code CLIs add
themselves; those never reach disk. They are included in the token counts. Two more
limits: a judge request that was in flight when the judge was stopped is listed as sent
but not recorded, and for Codex hosted web search only the queries are recorded unless the
CLI reports the results too (newer versions do).

## Stopping

The UI is only the window onto its jobs: every search, add-problems, research, solve, judge, demo or test run it
starts runs in the background, in a session of its own with its output in a log file under
the state folder. Closing the UI (Ctrl-C, closing its terminal, killing it, a crash) does not
stop them; it prints how many keep running. Start the UI again on the same state folder and
they show as running again, their output keeps streaming, and Pause and Stop work as before. A job
that ended while no UI was running shows as ended, with its exit code unknown (its log
shows how it ended). A Stop (or Force stop) that was still under way when the UI went away is
finished by the next UI; a pause needs no finishing, because the project saves by itself. To have the UI
ask its jobs to stop when it exits, start it with `--stop-jobs-on-exit`. On macOS the UI also starts
`caffeinate -i -w PID` beside each long job, so the Mac does not go to sleep when idle while the job
runs (closing the lid still sleeps it); it ends with the job.

The UI is a window onto the project and a remote control for it, never a part of it:

- **The project never depends on the UI.** A job is a process of its own, so closing, killing, crashing or restarting
  the UI does not stop, pause or change a run (`--stop-jobs-on-exit` is opt-in and off by default; even it only asks a
  search once to pause when the UI exits, and does not wait for the answer).
- **Everything shown is read from the project's own files and the process list**: the run folder, memory, `state.json`,
  `paused.json`, `goal.json`, `added_problems.json` and the rest. A run started in a terminal looks exactly like one
  started from the UI. The UI's own state folder (`ui/.state` or `MH_UI_STATE`) only holds what it needs to find its jobs
  again: each job's record and log, which searches it asked to pause (`jobs/relays.json`), the preferences.
- **The controls are relays.** Start and Resume launch `run.py` detached. **Pause (stop and save)** (Overview; the Stop
  button of a job on the System page) sends one SIGINT, which `run.py` takes as "save everything and exit by yourself"
  (usually within about 90 s: see Limits and interruptions in the main README), and the page shows
  *pausing* until the project itself reports that it paused
  (its files say so, and its process ends). A second SIGINT would make run.py exit at once, before it has finished saving, so there is
  never a second one: the job's record keeps `interrupted_at` (and `jobs/relays.json` the same for a search a terminal
  started), so a UI that was restarted during a pause does not send it again. This holds for a search, a continued
  search, the evaluation of added problems, a research and the demo (`PAUSING_KINDS` in `ui/jobs.py`).
- **The UI never escalates by itself.** Nothing is waited for, frozen or killed, however long the saving takes. Past
  `PAUSE_GRACE_SECONDS` (150 s) the page says *still pausing: the project is saving its state* and offers **Force stop
  (unsaved work is lost)**, on the Overview, the cards of the added problems and of the research, and the System page. Only a click on it,
  confirmed in a dialog (`Keep waiting` leaves everything as it is), ends the search: `POST /api/job/force-stop`, or
  `/api/external/force-stop` for a search a terminal started. It needs a pause that was asked for, suspends everything the
  search started, then kills it all, and the record says so (`forced`, note *Force-stopped on request ...*): Continue then
  resumes from the last saved state. What a paused search leaves running (run.py ends its own model sessions when it
  pauses, so normally nothing) is listed on the job, with the banner's button to stop it: the UI does not end it by itself.

Other jobs (checks, solves, judge runs, tests) keep the short grace (`STOP_GRACE_SECONDS`, 6 s): their Stop interrupts
them, then terminates every process they started. That matters because `run.py` could end a harness worker without ending
the model session the worker launched, so after Ctrl-C in a terminal, a whole-problem timeout, or a cancelled parallel
evaluation, that session might keep running. The UI tracks each search's processes and shows a
banner, with a button, if any is left running on its own. (On Windows there is no signal to relay: Stop ends the job.)

## Safety

The server listens on `127.0.0.1` only and every API request must carry the token from
the printed address. Treat that address like a password: it can start processes as you.
Selecting a workflow file only reads it: `run.py`'s checks of it run while starting any
program is refused, and the model CLIs it names are started only by Start, Resume, Solve
and Judge (Validate and Check setup only look them up on PATH).
Apart from that, the UI asks whatever `codex`, `claude` and `git` are on PATH for their
version (`--version`) when it starts and on the System page.
The UI writes only: workflow files in `workflows/` (never the two shipped templates) or
next to a workflow file you opened, the prompt files listed in Settings when you save them, problem and
answer files from the Problems page (inside the problem and answers folders only), `.venv/`
when you ask for it, the demo folder under `runs/ui-demo/`, and its own state in `ui/.state/`
(git-ignored).

## Files

```text
ui/web_ui.py         entry point
ui/server.py         HTTP API and static files
ui/settings.py       every setting, its help text, YAML reading and writing
ui/bridge.py         runs under the runner's Python: validation, batch plan, resume check
ui/jobs.py           starting, watching and stopping processes
ui/ledger.py         model-call records, token accounting, live estimates, event-stream parsing
ui/live.py           the weekly limit (codex app-server, Claude's rate_limit_event) and memory (RAM) files
ui/scan.py           run progress and harness memory, read from disk
ui/seed_proposer.py  older Codex-only wrapper that copies your own harness in round 1 (use the seed harness setting)
ui/demo/             offline stand-ins for the model CLIs and a toy benchmark
ui/static/           the page: plain HTML, CSS and JavaScript modules, no build step
ui/tests/            offline tests: python -m unittest discover -s ui/tests
```
