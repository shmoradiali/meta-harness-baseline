# Web UI

A local browser interface for the meta-harness search: configure it, start and stop it,
watch where it is, and read everything that was sent to a model provider and what it used.

```console
python ui/web_ui.py
```

It prints an address such as `http://127.0.0.1:8766/#t=…` and opens it. Options:
`--no-browser`, `--port N`, `--config PATH`, and `--keep-jobs` (leave a running search
alive when the UI exits; by default Ctrl-C stops it, and it can be continued). Only one UI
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
| Overview | What the run is aiming for, which stage of which round it is in (as a live diagram), whether it is running, stopped or paused, what each round decided, what it cost so far, console output. Check, Start (optionally with a pause), Continue / Resume, Stop, offline demo. |
| Problems | The problem set (`jobs/`: one file per problem, `.md`, `.txt`, `.tex` or no extension) and the reference answers (`answers/<id>.md`, `.txt`, `.tex` or `answers/<id>`): add, edit, rename, delete. |
| LLM ledger | Every model call: the exact prompt, requested settings, the full event stream including what tools returned to the model, the reply, tokens, time, cost. Filter, chart, export. |
| Harnesses | Each harness in memory: code and prompts, rationale, changes against the incumbent it faced, every evaluation, the proposal that produced it. |
| Scoreboard | Every problem against every harness, with the judge's verdict for each evaluation. |
| Settings | Every setting `run.py` accepts (problem set, rounds and selection rule, seed harness, folders, proposer with its CLI (Codex or Claude Code) and ultracode switch, both students with their prices, limits, judge), the four prompt files, a raw YAML editor. Validate asks `run.py` itself, including whether an existing run can still be continued and, if not, which part of its identity changed. |
| Solve one | `run.py solve` for one harness and one problem, and the judge on the resulting proof. |
| System | Interpreter choice and setup, installed CLIs, the offline test suites, background jobs. |
| Guide | How the loop works, pausing and continuing, what leaves the computer, retries and failures, the file layout. |

**Run offline demo** (Overview) runs the real loop with local stand-in programs in place
of the three models, in its own folder under `runs/ui-demo/`. Nothing is sent or billed.
The demo's proposer is the Claude Code stand-in (`ui/demo/fake_claude.py`, in its proposer part), so
it exercises the same path as the shipped workflow's Claude proposer; the first student and the judge
use the Codex stand-in.

## The proposer: Codex or Claude Code

Settings > Proposer chooses the CLI (`proposer.backend`), as each student does. The shipped
`workflow.yaml` uses Claude Code with `claude-opus-5-5` at effort `max` and **ultracode** on;
a workflow file that leaves `backend` out gets Codex, as run.py does. With Claude Code the model,
command and reasoning capture follow the CLI, and the Codex-only Windows sandbox is hidden;
`ultracode` appears only for Claude Code. The ledger records a Claude Code proposal like a Claude
student call (stream, reported cost, reasoning), plus its folders: read-only, writable and hidden.
Ultracode lets the proposer start sub-agents; their events are marked "sub-agent" in the call's
timeline. It has not been tried against the real CLI here (the UI and its tests use stand-ins only),
and it can multiply the cost and time of every proposal. Prices of `gpt-6.1-sol` and
`claude-opus-5-5` in the shipped workflow are placeholders: set the real ones in Settings.

## Pausing and continuing

A run can stop on request after a round and go on later as the same run. The Start and Continue
dialogs have an optional **Pause after round** field (`run.py search --stop-after N`): once round N
is complete, run.py writes `paused.json` in the run folder and exits normally. The Overview then
says *Paused after round N* and shows **Continue**, which runs `run.py search --resume` (round
N + 1: the proposer writes a new harness). A typical first run pauses after round 1, the seed
harness on every problem, so that its results can be read before any proposer call.

- A pause asked for and not reached yet is kept in `run.json` (`stop_after`), so a failed round
  that is continued still pauses there. The Continue dialog shows it and can cancel it (it then
  passes `--stop-after` with the number of rounds).
- Between rounds you may change the proposer's settings and prompts (`prompts/proposer.md`,
  `prompts/research.md`), the reference answers, the number of rounds and
  `search.evaluation_workers`. Continuing is refused after a change to the problems, the judge,
  the students, the limits, the seed harness, the selection settings or the runner code
  (`run.py`, `runtime.py`, `storage.py`); Settings > Validate lists what differs, in run.py's
  own words (`run.resume_check`).
- When only the runner code changed, Continue asks for a confirmation in the page ("earlier
  rounds were evaluated with the old code") and then passes `--accept-runner-changes`.
- One search per run folder: a running `run.py search` holds `<run_dir>/.lock` (its pid is
  inside). A search started from a terminal shows as running outside the UI, with Stop, and its
  pause shows like any other.
- When `workflows/workflow.local.yaml` exists, the UI selects it on start unless you last chose
  a file of your own, so Continue works on the run it started without choosing anything.

A failed student call is tried again up to 6 times (after 1, 5, 15, then 30 minutes) unless the
provider refused the request; the ledger marks those attempts "Failed, retried". A refusal quotes
the provider's own words, and the failed job's notes say what to do (choose another model, or
update Claude Code with `claude update`). The System page shows the installed `codex` and
`claude` versions.

**Seed harness** (Settings, under Search) is the harness round 1 runs without a proposer
call, `seeds/tcs_prover/` in the shipped workflow. Point it at any folder that holds a
`harness.py`, such as the `best/` folder of an earlier run, to start from a harness you
already have; every later proposal has to beat it.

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

Stop interrupts `run.py` and then terminates every process the search had started. That
matters because `run.py` ends a harness worker without ending the model session the worker
launched, so after Ctrl-C in a terminal, a whole-problem timeout, or a cancelled parallel
evaluation, that session keeps running. The UI tracks each search's processes and shows a
banner, with a button, if any is left running on its own.

## Safety

The server listens on `127.0.0.1` only and every API request must carry the token from
the printed address. Treat that address like a password: it can start processes as you.
Selecting a workflow file only reads it: `run.py`'s checks of it run while starting any
program is refused, and the model CLIs it names are started only by Start, Resume, Solve
and Judge (Validate and Check setup only look them up on PATH).
Apart from that, the UI asks whatever `codex`, `claude` and `git` are on PATH for their
version (`--version`) when it starts and on the System page.
The UI writes only: workflow files in `workflows/` (never the two shipped templates) or
next to a workflow file you opened, the four prompt files when you save them, problem and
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
ui/ledger.py         model-call records, token accounting, event-stream parsing
ui/scan.py           run progress and harness memory, read from disk
ui/seed_proposer.py  older Codex-only wrapper that copies your own harness in round 1 (use the seed harness setting)
ui/demo/             offline stand-ins for the model CLIs and a toy benchmark
ui/static/           the page: plain HTML, CSS and JavaScript modules, no build step
ui/tests/            offline tests: python -m unittest discover -s ui/tests
```
