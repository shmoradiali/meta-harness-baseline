# Web UI

A local browser interface for the meta-harness: see where a search is, start it, pause it and continue it, start
a research for the papers the proposer reads, edit the workflow file without losing a comment, and read everything
that was sent to a model provider and what it used.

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

On a machine you reach over SSH, the address is that machine's: open it through a port forward.
VS Code makes one when it opens the printed link (or in its Ports view); else run
`ssh -N -L 8766:127.0.0.1:8766 HOST` on your computer and open `http://localhost:8766/#t=…`. The
local port may differ from the server's (VS Code picks another when 8766 is taken there): the
server takes `localhost`, `127.0.0.1` and `[::1]` with any port (Safety, below).

The UI is only a window and a remote control. A search and a research are detached processes
(`runner/run.py <flow> --config F`, started by a button here or by hand in a terminal): they keep
running when the UI exits, and a UI started again finds them. The pages show what the runner's own files
say (the records folder, `now.json`, the markers, `warnings.jsonl`) and what the process list says. The UI
never kills anything on its own.

## What it needs

The UI server is standard library plus PyYAML and starts on Python 3.8 or newer. It reads the workflow
file through the runner's own `runner/workflow.py` and edits it through `runner/yamledit.py` (both written
for Python 3.8 and loaded by path); what needs the runner itself (`run.py check --json`, the jobs) runs with
a separate Python 3.11+ with `requirements.txt`. The **System** page lists the interpreters it found, says exactly
what each one is missing, and can create a private `.venv` for you.

## The workflow file is the method

A workflow file (`workflows/workflow.yaml` shipped, your copy `workflows/workflow.local.yaml`) holds
everything: folders, models, limits, the flows, the steps and every text a model reads. The pages draw from it,
and say nothing the file does not say.

The search flow is, in the user's words, a proposer phase (round 1 with a seed harness only copies it, otherwise
the proposer writes the first harness), then the evaluation phase, and this loops; after the last round it goes
to Final evaluate (it runs no new evaluation: the shipped workflow's handover copies the last round's harness).
So the Overview draws **Propose → Evaluate**, an arrow *next round* from Evaluate back to Propose, and
*last round* from Evaluate to **Final evaluate**. A round is one Propose and one Evaluate; *Pause after round N* pauses
once round N's evaluation is over, before round N + 1's Propose. Any other YAML draws from its own nodes and arrows.

The code search's shipped workflow keeps that shape but evolves a **program** (a C++ solver: `build.sh` and its sources)
instead of a harness: its Evaluate freezes the round's program (the step `harness`), builds it once (`build`) and runs it
k times on every instance of `train/` (`evaluation`: a timed, sandboxed run, checked by the checker, and for the first run
of an instance one more run under the profiler). The pages are named and worded for it (**Programs**, **Instances**, an
instance's runs, a round's running time) and read such a round as a program's: see
[A program's round](#a-programs-round-the-code-search). A workflow file that still evolves a harness reads as before.

**The look** follows yonggangjiang.github.io's blue theme: its colours in light and dark (`ui/static/styles.css`, the tokens
on `:root`), Inter for the text and Source Serif 4 for the headings, both served by the UI itself from `ui/static/fonts/`
(SIL Open Font License; no page loads anything from elsewhere).

## Pages

| Page | What it answers |
| --- | --- |
| Overview | The workflow drawn from the YAML's flows, with the node that works now (its clock counts on from the earlier calls of a resumed session), the rounds strip (each round's harness, its expected performance and cost with the cost's ratio to round 1's, solved problems, weighted tokens and time, the handover marked; the scoring reference's line above it; a program's round: its speedup, correct rate, time per instance and runs by category), the research card, the warnings, the tokens used so far, the weekly limit, the memory (RAM), the console. **Start search**, **Continue**, **Pause (stop and save)**, **Force stop** (only after a pause that takes longer than usual), **Cancel run**, the **Pause after round** field, **Start research**, Check setup, the offline demo. |
| Rounds | Instances × rounds: each cell holds the category, the CPU time and the speedup over round 1 of that instance's runs in that round (a run that is not correct counts at the time limit); an instance's k runs are one row, ▸ shows them. A click opens a run (its result, the checker's verdict, its profile, its output). Each round's head has its speedup, correct rate and time per instance, **program** (the Programs page at that round) and **time** (its running time: see [A program's round](#a-programs-round-the-code-search)); **Proposer tokens** shows the proposer's every round. A harness's round reads as before: its problems, verdicts and costs, and **tokens** in its head (see [Token views](#token-views)). |
| History | Every run of the runs folder, newest first: its name (the current one marked), state, when it was created and last active, the rounds done and each one's expected performance and cost (a program's round: its speedup and correct rate, *R2 1.12× (100.0%)*; else the problems it solved). **View** shows a run's index; **Delete** moves a run to `archive/deleted-runs/`. See [Runs](#runs-names-cancel-history-delete). |
| Programs | Every round's program (the route stays `#/harnesses`): its files (`build.sh` first, sources in folders too), its speedup, correct rate and time per instance, its build (status, time, the end of `build.log`, **View** for all of it), **Running time** (the round's breakdown by instance and by function), the rationale, the proposal's calls with that round's proposer tokens, the changes against any other round's program, and where the copy came from. |
| LLM ledger | Every model call: the exact prompt, requested settings, the full event stream including what tools returned to the model, the reply, its tokens by kind (fresh input, cached input, cache write, visible output, reasoning) and weighted tokens, time; goal sessions with their thread, turns and goal status changes. Filter, chart, export. |
| Library | `papers/`: `index.md` rendered, the papers with Open, the research session it came from. The proposer reads it read-only. Below it the archived libraries (`archive/papers/`), each with **Restore**. |
| Instances | `folders.problems` (`train/`): one card `<id>.md` per instance with its graph `<id>.sp` beside it (the table gives each graph's nodes, arcs and size, and its kind from the card), and `README.md`, the problem's statement as the proposer reads it. Add, edit, rename and delete cards. A workflow that names `folders.answers` gets the reference answers as before. |
| Settings | The workflow file as a **Form** (one card per folder group, model, flow and step, each headed by the YAML's own comment), its **Texts** (placeholders as chips, the final line break as a switch, a preview rendered by the runner), the raw **YAML**, and the **Commands** for this file. Saving keeps every byte it does not change. The `runner` card has the switch `restart_on_model_failure` (on in the shipped file: a run whose model request fails for the provider's or the network's sake is run again from scratch), `max_model_failure_restarts` (null in the shipped file, no limit: its field is empty, and a number typed there sets one; a busy backend's restarts never count), and `adaptive_parallel`'s switch `enabled` and its numbers `start`, `step`, `step_seconds` and `probe_seconds` (off in the shipped file, whose evaluation runs 64 at once; on, the evaluation starts few runs at once and more while the backend is not busy), each explained by its comment. |
| System | Interpreter choice and setup, installed CLIs, the offline test suites, background jobs (a search that paused by itself shows as *paused*; jobs older than 7 days are folded away), and the **leftover processes** of the runs: see [Leftover processes](#leftover-processes). |
| Guide | How this workflow works (drawn from the file), what leaves the computer, the file layout. |

A run of the old format (v1: `run.json` without `"version": 2`, a `paused.json`, `memory/`) is shown as *a run of the
old format: import it to see it*, with the import command (`runner/import_v1_run.py`); the UI does not run it. Once a
run beside it was imported from it (that run's `run.json` names it in `imported.from_run`), it is no longer offered for
import next to a new run's folder, and History's View of it names the run it was imported as.

## Expected performance, expected cost and the scoring reference

When the workflow's evaluation summary gives them (the matharena workflow's does; an older run, another workflow file or
the code search, whose rounds read as a program's, may not, and then the pages show what they showed before), each round shows:

- **Expected performance**: the mean over the problems of each problem's mean run score (`expected_performance`), and the
  same over each kind of problem (`performance_answer`, `performance_proof`), as percentages.
- **Expected cost**: the mean over the problems of each problem's mean run cost, in US dollars (`expected_cost_usd`) and in
  weighted tokens (`expected_cost`), and its ratio to round 1's (*1.12× seed* when round 1 copied the seed).

The Overview's rounds strip, each round's head in the Rounds view, the Harnesses page and History show them (History:
*R1 87.0% ($0.94)*, all of it in the cell's tooltip). A summary or `set` value that is a mapping (`cost_by_problem`,
`seed_cost`: one value per problem) is never shown as a figure.

**The scoring reference.** A flow's variable `scoring_reference` names a JSON file, resolved against the workflow file's
folder: the search flow's, else that of the first other flow that names one (the code search's shipped workflow names
none). The matharena workflow named `../datasets/matharena/reference.json` (MathArena's recorded runs of GPT-6 Astra (low)
on the search's 50 problems) in its calibrate flow, as a search's `rounds/index.json` records every
variable of the search flow and the proposer reads it. No step of a search reads it. `/api/rounds` carries it as `reference`
(with `file`, the name as written, and `flow`, the flow that names it), and the Overview and the Rounds view show it as one
line above the rounds, its `label` and its figures *over the problems the run's rounds evaluated*, as a round's own
figures are (a problem whose tries a round all discarded is not among that round's): the mean over them of their
`per_problem` scores (overall and per kind) and costs, in dollars and in weighted tokens at the rate of the file's own
`expected_cost` over `expected_cost_usd`, as *<label>, on the 2 problems of this run: ...*. Its own `expected_performance`
(and per kind), `expected_cost_usd` and `expected_cost` are the line only when the run evaluated all of its problems (or
none yet), or when it has no `per_problem`. The line says when it has no figures for some of the run's problems (*on 3 of
the 4 problems of this run*) or for none of them, and names a round that had fewer of the run's problems. Its tooltip
gives its figures over all its problems with `runs` and `ci_performance`, names the problems it has no figures for, gives
its figures over each such round's problems, and adds the `site` figures. In the Rounds view and on the Problems page a
problem's row has its `per_problem` entry (mean score and mean cost over its runs) in its tooltip (`/api/problems` carries
`reference` too). Without the variable, or when the file is missing or holds no JSON object, there is no line: the demo's
copy of the shipped file names a file that is not in its folder.

**Scores.** A proof judged on points that earns part of them is **PARTIAL** (◐; **LIMIT_PARTIAL** for an `ANSWER.md` judged
at the limit), its score a fraction. A problem whose tries score part of the points shows in each round the mean score of
its finished tries (a discarded try in no average) instead of *x/k passed*; a try's own cell shows its score with at most
three decimals, as do the comparison of two rounds and a judge call's page (its verdict *Part of the points*, in a badge that
is not a pass's; the ledger reads the score of `verdict.json` as the fraction it is).

## A program's round (the code search)

The code search's evaluation summary gives a program's figures instead (`figures.js`, and History through `/api/runs`):

- **Speedup** (`speedup`): the geometric mean over the instances of each one's geometric-mean speedup, round 1's mean time
  on the instance divided by a run's time (a run that is not correct counts as taking the time limit). Round 1's times are
  the base, so it has none: *seed: the speedups' base* (*round 1: ...* when it did not copy the seed).
- **Correct** (`correct_rate`), the mean over the instances of the share of their runs that were correct, and the **time per
  instance** (`expected_seconds`), the mean over the instances of each one's mean time of its correct runs.

A round reads *speedup 1.23× seed · 100.0% correct · 0.53 s per instance*, with its runs by category (*8 runs: 7 passed,
1 wrong*); the tooltip says what the figures are and gives the wall-clock time per instance (`expected_wall_seconds`). A
run's time, the one scored, is its CPU time (user and system, all its processes); its wall-clock time (`wall_seconds`) is
shown in the tooltips and the drawer.

**Cells.** A run's category is **PASS** (✓), **WRONG** (✗, the checker rejected the output), **LIMIT_EXCEEDED** (■),
**CRASH** (!), **CPU_RULE** (⊘, more CPU time than its cores give) or **BUILD_FAILURE** (⚒, the round's program was not
built); the legend names only these. A cell shows the run's category, its time and its speedup (*0.53 s · 1.12×*; round 1
its time alone); an instance with several runs shows how many passed, the mean time of its runs and the geometric mean of
their speedups. While a round runs, a cell is *running* (its timed run), *checking* (the checker) or *profiling*.

**The drawer** (a click on a run) has the tabs **Result** (its category, the time scored, the speedup, the CPU time with
user and system, the wall clock, the peak memory, how it ended, its cores, and the checker's verdict as `check.json` gives
it: correct, answer, reason, n, m, ...), **Profile** (where the CPU time went, from the profiled run's `profile.json`: self
time by function first, then total time by function, by source line and by call path, and `profile.txt`; a run that was not
profiled shows the profile of the run of the same instance that was), **Output** (each run of the program on the instance:
the ends of `stdout.txt` and `stderr.txt`, the first bytes of its output) and **Instance** (the instance's card in
`train/`). It has no proof, judge, tokens or memory tab: such a run calls no model.

**Running time** (a round head's **time** on the Rounds page, the **Running time** tab of the Programs page;
`/api/round/time`, `scan.round_time`, `ui/static/views/timing.js`): where the round's program spent its time. *By instance*,
slowest first: its runs and how many were correct, its time as scored (the geometric mean of its runs' times, a run that is
not correct at the time limit), its mean CPU and wall-clock time, the geometric mean of its speedups, its share of the sum
of the instances' times, its peak memory and the function with the most self time in its profile; a click opens its run.
*By function*, over the instances' profiles (one profiled run each): its self time and total time as the mean over the
instances of their shares (every instance weighs the same, as in the round's geometric mean), its self time added up, in
how many profiles it has time and in how many it has the most, and its source place. Comparing two rounds of a run puts
their results and top functions side by side. The Overview names the handover of the last round's program (the workflow's
last step copies it) and each round's build (*built*, *build failed*).

**Money.** The UI shows no money but this one exception: the expected cost of a round and of the reference in US dollars,
so that a round reads like the leaderboard it is compared with, and in the Rounds view each run's `cost_usd` and the mean of
a problem's tries (the server adds each finished run's time and `cost_usd` from its item's marker when the run index has no
such column). `ui/static/figures.js` writes every dollar figure, and only
from `cost_usd` figures (`ui/tests/js/figures.mjs` checks it).

## Start search, Continue, Pause after round

One dialog starts and continues. It shows where the run stands (paused after round 1 of 10, next: Propose of
round 2), what the file changed since the last start (a note, not a warning), the model calls a round makes,
the warnings of `run.py check` (amber, never blocking: **nothing is refused because a check failed**), and the
**Pause after round** field. It runs `runner/run.py search --config F [--pause-after N]` in the background.
Only a `run.py` that works in the records folder right now stops a second one (its lock): the dialog then shows
that job and its Pause button instead. The pause can be planned, moved or cleared while the search runs: the
Overview writes or removes `<records>/pause-after.json`, which the runner reads at every round boundary.

A finished search offers **Continue with more rounds**: it saves the new number into `flows.search.variables.rounds`
and goes on; the last round's Evaluate then leads back to Propose for the new rounds, and a new Final evaluate
hands over the new last round's harness (the shipped workflow's handover; a workflow with a `choose` step chooses again).

## Runs: names, Cancel, History, Delete

A run is one search, kept in a records folder of its own, and its name is the folder's name. `folders.run` in the
workflow file names the current run (`../runs/tcs2`); the folder that holds it (`runs/`) is the runs folder, where
every run stays until you delete it.

- **Run name.** When there is no run yet, or the current one was cancelled or is of the old format, the Start dialog
  asks for the run's name. A new name is saved into `folders.run` (the same prefix plus the name, `../runs/` + `tcs3`;
  every other byte of the file stays, as in Settings), and round 1 runs in that new folder.
- **Cancel run** (Overview; pause the run first) ends the current run for good. It writes `<records>/cancelled.json`
  (when, by whom, after which round, in what state) and moves or deletes nothing: the run stays in the runs folder, and
  History shows it as cancelled. The next Start begins a new run under a new name. (`run.py search` started by hand in
  that folder would still continue it, with a warning.) To undo a Cancel, delete the run's `cancelled.json` (and point
  `folders.run` at it again if a new run was started since): the page then offers Continue.
- **History** lists every run of the runs folder, newest first: the name (the current one marked), the state (running,
  paused, blocked, interrupted, stopped, finished, cancelled, old format; a cancelled run also shows the state it was in
  then, such as finished), when it was created and last active, the rounds done and the problems solved in each round.
  The Overview keeps a finished run's handover after its Cancel. **View** shows the run's index (`rounds/index.md`; for
  a run of the old format, a table made from its `rounds.json` and `paused.json`). A folder that holds no run, a link,
  and the research flow's folder are not listed.
- **Delete** (History) is the only way a run leaves the runs folder. Its folder is moved, whole, to
  `archive/deleted-runs/<name>-<YYYYMMDD-HHMMSS>/` in the repository, with a `deleted.json` (when, from where, by whom).
  Nothing is erased. The current run can be deleted too: `folders.run` then names a folder that is not there, and Start
  begins a new run in it.

Cancel and Delete never touch a run while a `run.py` works in its folder (it holds the folder's `.lock`), nor the
current run while a search on it is starting (before its `run.py` has taken the lock): they answer *A run.py works in
this records folder: pause it first*.

## Start research and the library

**Start research** collects papers and open-source libraries for a task into `papers/`, as a step before a run.
The dialog shows the task (prefilled from the file's `research_task` text), **Keep the top** (its `keep_top`, else 10), the
researcher's model and effort, how many items `papers/` holds and that **they are moved into one dated folder of
`archive/papers/` (`folders.papers_archive`), never deleted** (`papers/.gitkeep` stays), the exact prompt (rendered by
the runner), and a warning when a search or another research is running. The values are saved into the workflow file
first, so that the file says what ran; then `runner/run.py research --config F [--new]` runs in the background: Pause
keeps the session, **Continue research** resumes the same session without archiving anything, **Start new
research** abandons a paused one. The Overview's research card shows the session by state (running with live counts and a
clock that counts on from the session's earlier calls, paused with the reason and the time its calls worked, finished with its
sources and files against *keep top*, abandoned); the Library page shows
`papers/` and the archive. **Restore** there brings an archived library back: what `papers/` holds then is archived
first, and `papers/.gitkeep`, which git tracks, stays as it is.

The model row chooses the **Program** (Claude Code or Codex; Start saves `models.<researcher>.backend`, `command` and
`model`) and an effort from **low to max**, for every model (of a Codex model, those that its own levels in
`~/.codex/models_cache.json` hold). No page offers `ultra`: run.py still takes it in a workflow file, with a warning, and
a file that says it is shown with max in its place and a line under the effort that says Start saves max. **Sub-agents**
is the plain way to Codex's sub-agents. **Fast mode** (`models.<researcher>.fast`) is Codex's service tier Fast, or Claude Code's
fast mode (Opus models only; it draws on the account's usage credits, which the note on real calls then says).
**Sub-agents** (`models.<researcher>.sub_agents`) is offered for Codex only: Codex's sub-agents, at the model's own
effort (with max, every agent runs at max), with `runner.codex_sub_agents`; their tokens count for the session. With
Claude Code the model keeps its value, and the dialog says that Claude Code ignores it. **Ultracode** (`steps.<step>.ultracode`) is offered for Claude Code only: with Codex, Start saves it as
`false` (Codex ignores it, and run.py would warn about it in every session). With Codex, Continue research resumes the Codex session (`codex exec resume`).

## Settings: edit the file, keep every byte

- **Form.** One control per kind of value: dropdowns for backend, effort (low to max for every model; an `ultra` the
  file has stays selected, named as not offered, with a line under it), reasoning summary and web search; a **Fast mode** switch on every model (`fast`,
  in the words of its program; off when the file does not say); a **Sub-agents** switch on every Codex model
  (`sub_agents`, off when the file does not say; `runner.codex_sub_agents` is shown with the runner's settings, as
  `runner.codex_settings` is); the model
  dropdown (the Codex models this machine lists in `~/.codex/models_cache.json`, or the Claude models, and **Other…**);
  a dropdown of the `models` entries for a step's `model`; numbers, switches, folders with Browse; a base model's
  `ultracode`; a one-line field for formulas; anything it does not know is shown read-only with its line. The limits are the time, the
  weighted tokens and the calls in flight.
- **Texts.** A long text lives in a file (`prompts/*.md`, `{file: ../prompts/…}` in the YAML) and is edited as that file,
  exactly as typed; a short text is a span of the YAML. A placeholder that only a continue text gets (the outline's
  `optional`) is not called missing when the text leaves it out: the session it resumes has it already.
- **While a search runs** it keeps the file as it was when it started: what you save reaches it only after Pause and
  Continue (run.py reads the file at each start).
- **Saving.** Edits are drafts. *Review and save* asks the server to build the new text with `yamledit.splice` (each
  draft replaces exactly the span of its one value; the result is read again and every other value must be unchanged),
  shows the unified diff of the YAML and of each prompt file, and writes only if the file still has the sha256 the page
  read (else 409: reload). A shipped file asks first; **Save as** writes `workflows/<name>.yaml`.
- **Flows.** *Edit as YAML* opens exactly the text of `flows.search` (comments included); *Preview* has the server parse
  the file with that block replaced and shows the diagram and the warnings; *Apply* keeps it as a draft.
- **Warnings.** `run.py check` puts each warning next to its field, by YAML line.

## Warnings, not refusals

Nothing is refused because a check failed. What looks wrong is a warning, printed in the job log, kept in the
records folder's `warnings.jsonl` and shown: a count in the header, the Overview's Warnings card (each linked to its
record), the Start and Continue dialog, the research dialog and card, Settings next to the field, ⚠ on a rounds-view
cell, a call page's own warnings.

The header and the Warnings card count only the warnings that **still apply**, as the server groups them
(`scan.warnings_state`): the rows about the flow, a step, a call or an import, and the notes about the workflow file
that the latest start recorded (each start records them again while they hold; the latest start is the time in
`<records>/.lock`). A note about the flow is written during a run too, and no start records it again: it stays.
Rows that say the same (source, place, text) are one, with ×N and when it was first and last recorded. The file notes
of earlier starts and the notes about pauses (*solver-001: Resumed (stopped: …)*, written by runners before this version)
are folded away below the list, not counted; *Resumed (it did not end properly)* (run.py was killed) stays a warning. So
are the rows about a try of a harness run that a later try replaced (`scan.replaced_try`: the row's place is that try's
`solver-NNN` folder and `solver-NNN+1` is next to it, as when a failed model request or a paused try that could not go
on starts the item again): *About replaced tries*, which mark no cell of the Rounds view. A
file note's **Line** button opens the line the file has now. The Start and Continue dialog lists the warnings of
`run.py check` about the search flow (each warning names its `flows`) and counts the others in one line; the research
dialog lists those about the research flow. The research card and dialog show, of a finished session, only what it
found while it worked (its `findings`: background work that was lost, say), not the notes it recorded when it started. A step that cannot run at all (no `harness.py`, a CLI that is not installed, a guard of
a Codex goal session) **pauses** the flow with the reason in `now.json`: fix it, Continue. Only two things stop a command at
once: a YAML that cannot be read, and the lock of a records folder in use.

## A call in full

A row of the ledger, a proposal, a base model call or a judge call of an evaluation opens the same dialog. It opens on
**Prompt and response**: a compact header (the call's id, how it ended, model and effort, duration, tokens, which round,
step and problem it is), then two blocks that are always in view: *Sent to the …*, the exact text piped to the Codex or
Claude Code CLI, and *Returned by the CLI*, its final message exactly as returned, followed by a collapsed *Reasoning summary
the CLI exposed*. Both texts are shown verbatim in a scrollable box (Copy, Download, and Rendered to read them as Markdown);
nothing is parsed, highlighted or relabelled. A call made from a text of the workflow file says so (`texts.proposer_prompt`)
with the values it was filled with, and a resumed session links the call it resumed. The header's **Session** line names the
call's CLI session (Claude Code's session, Codex's thread, by its first or last eight characters), which of its calls this is, and
how long the session worked before it and with it. The other panels are tabs after it:
Timeline (every event, with the tool results returned to the model), Goal details (goal sessions only: thread id, the full
input of every turn, goal status changes, compactions and the exact running token total), Tokens, Sandbox, Settings and Files.
For a judge call the conclusion (category, score, verdict, edits, bugs) is read from the problem's `verdict.json`; the judge's
answer as it gave it is shown apart, so a raw "pass" that the workflow's rules turned into a reject never shows as the conclusion.

The **Warnings** tab lists each finding of the call's `warnings.json` once, under a heading of its own (a refusal of Claude
Code's permissions once per action, with the tool, what it was asked and why), and its total is the call's badge. What is no
finding is a note and not counted: Codex reconnecting by itself (*Codex reconnected by itself 3 times (HTTP 503)*), a tool the
CLI itself refused (SendMessage), the turns of each result. A call that was stopped rather than failed says why in words (the
usage limit's, a pause's detail, *cancelled by runtime when its harness run ended*). A base model call names its harness run's
warnings by number, with the way to its evaluation. What the runner found still running when a call or a harness run ended
(`leftovers.json` in its folder) is shown in its Settings tab and in the evaluation's Harness run tab: what it stopped, what is
stuck while exiting, what it could not stop. The evaluation's harness run lists its warnings one per line and, apart, the pauses
it was resumed after (*Resumed after 2 pauses: …*, from `result.json`'s `resumed`, or the notes an older runner kept among its
warnings); a call there is *running* while its run works on it, *failed, retried* when a later call replaced it, and one a pause
stopped has the pause sign.

Call ids are paths: `run:rounds/02/proposal/call-001`, `run:rounds/01/evaluation/problem_07_x/solver-001/call-003`,
`run:private/rounds/01/evaluation/problem_07_x/judge-001/call-001`, `research:20261007-101500/find_papers/call-001`.
Records of an imported v1 run (a role in place of the kind; `attempt-K` folders) are read too.

The pages name the models by their roles: the **proposer** (writes each harness), the **base model** (what a harness calls
with `llm(prompt)`), the **judge** and the **researcher**. The records keep an older name of the base model as a key and a
value; the pages always say "base model".

## Tokens, the weekly limit and memory

The UI shows no money: the CLIs run on subscriptions, so a run is measured in what those limit. (The one exception is a
round's expected cost in US dollars, next to the scoring reference's: see
[Expected performance](#expected-performance-expected-cost-and-the-scoring-reference).)

- **Tokens by kind.** Every call's tokens are split into fresh input, cached input, cache writes, visible output and
  reasoning, per call, model, step, problem and round.
- **Weighted tokens** count each kind with the base model's token weight: the `price_*` entries of the `models` section
  (only their ratios matter; with an input weight of 0, 1 / 0.1 / 1.25 / 5 apply). The runner fixes a harness run's weighted
  tokens when the run ends (the rounds view shows those); the ledger weighs calls with the workflow file as it is now.
- **Live.** `codex exec` reports a call's tokens only when its turn ends. A harness's Codex calls are metered as they go
  all the same (`runner/cli_observer.py`: an exec process by the counter Codex saves in its session file after each model
  response, an app-server process by its running total): their `usage.json` grows during the turn, and the ledger and the
  Overview count what it holds. A goal session's server reports the thread's running total as it goes. For every call in
  flight the Overview and the ledger also show, separately from the exact totals, a lower-bound estimate from the call's
  event stream. `/api/usage` serves this to the Overview every ~10 s.
- **Sub-agents.** A Codex call of a model with `sub_agents: true` has, after its own turns, one `usage.json` entry per
  sub-agent: the usual token fields and `"sub_agent": {thread_id, agent_path, parent_thread_id, model, effort}`. They
  count in the call's tokens and in every total (they are no turns, calls or attempts of their own); the call's Tokens
  tab adds a short table **By agent**, the main agent first.
- **Weekly limit.** The Codex account's weekly window, read through `codex app-server` (no model call, cached for 30 s),
  the run's history from `<records>/monitor.jsonl`, the reading before the run (`limits_baseline.json`), the points spent
  since, the pace, when the limit would be reached, and Claude Code's own 7-day utilization.
- **Retrying calls.** A call that failed for a reason that may pass is tried again (`runner.retries` in the file); while any
  waits, `<records>/waiting.json` lists them and a **Retry now** button creates `<records>/retry-now`. A reached usage limit
  pauses the whole run (Pause, Continue).
- **Adaptive parallel.** While a `for_each` step runs with `runner.adaptive_parallel`, the weekly limit's card says how
  many of its runs may go at once now, of its `parallel`, and how many run (`<records>/throttle.json`, which the runner
  removes when the step ends); while a busy backend holds the step it says so, since when and why, and when the next probe
  is made. Every change is in `<records>/throttle.jsonl`. `/api/usage` serves it as `throttle`, for a search that runs now.
- **Memory (RAM).** The resident memory of the run's processes from `monitor.jsonl` and of each episode by role from
  `solver-NNN/resources.jsonl`.

## Token views

The Overview counts the whole run; the same view counts a part of it (`/api/tokens`, `ui/tokenviews.py`,
`ui/static/views/tokens.js`): tiles by role and by base model, the **Tokens by role** bars by kind, **Tokens over time**
(the weighted tokens used so far, one line per role and the total), and the calls in time order, each opening its call.
The totals are the ledger's, counted exactly as the Overview counts them, so the problems of a round and its proposer add up
to the round.

- **A problem:** the evaluation's **Tokens** tab (every harness run's base model calls and every review's judge calls).
- **A round:** **tokens** in the round's head on the Rounds page, with a table by problem whose rows open that problem on its
  Tokens tab.
- **The proposer:** **Proposer tokens** on the Rounds page (one bar per round), and one round's on the Harnesses page's
  Proposal tab.
- **The whole run:** the Overview's tokens card has the same chart over time.

How the curve is made, from the finest record with times each call has:

- **A goal session:** its `appserver.jsonl`, where the server reports the thread's running total
  (`thread/tokenUsage/updated`, with the time it arrived). A resumed session goes on in the same thread, whose total goes on
  too: a call counts what the total grew during it, as the runner counts it. Every thread of the log counts, so a
  sub-agent's thread is in its call's curve.
- **Claude Code:** each message's usage in `stdout.jsonl`, at the time the stream gives it. A message without a time is not drawn.
- **Any other call** (`codex exec`, whose stream has no times): one step at its end. While a harness's exec call runs, the
  totals count what its `usage.json` holds so far, which has no times: the curve leaves it out until it ends.

A finished call always ends at its exact total: when its records hold fewer tokens (a sub-agent the stream does not show),
the rest is a step at its end; the view says so. A call still running adds what it has reported so far (a goal session's
running total is exact); its live estimate stays apart. A session that was paused and resumed is one row per call, each with
what that call spent, so the curve goes on from the calls before it. The view reads its figures again every ~15 s while the run
is live and stops when it is closed.

## Pausing and continuing

**Pause (stop and save)** sends the job one SIGINT, which `run.py` takes as "save everything and exit by yourself" (each goal
session's thread, the working folders, the calls that finished). A second SIGINT would make it exit at once, before it has
finished saving, so there is never a second one: the job's record keeps `interrupted_at`, and a UI that was restarted during
a pause does not send it again. The page says *pausing* until the runner's own files say paused (`now.json`: state `paused`
and why: `requested`, `interrupted` (usage limit, sign-out, outage, Stop) or `blocked`).

Past `runner.retries.pause_grace_seconds` of the workflow file (90 s as shipped) plus 60 s the page says *still pausing* and
offers **Force stop (unsaved work is lost)**. Only a click on it, confirmed in a dialog (*Keep waiting* leaves everything as it
is), ends the job: `POST /api/job/force-stop`, or `/api/external/force-stop` for a process a terminal started. It needs a pause
that was asked for, suspends everything the job started, then kills it all; Continue then goes on from the last saved state.

Between rounds the file may change (the runner reads it at every Continue and keeps a copy of the file it read in
`<records>/private/workflow/`): the dialog lists what changed as a note. Finished steps never run again whatever the file now
says.

### Sessions are kept and resumed

Every pause (Pause, a usage limit, an outage, Force stop, a crash of `run.py`) keeps the session of every model call that was
running (Claude Code's session, Codex's thread) and its working folder. Continue resumes that very session in the next
`call-NNN` of the same step (or harness run), whose `request.json` says so: `session: {id, resume, kept, resumed_from, replaces,
restored}`. A new session starts only when the old one is gone (the CLI no longer has it, its context window is full, or older code
did not keep it), and the runner warns; that call's `session.replaces` names the call it takes the place of. A failed call that the
runner tries again resumes its session too.

The pages link the calls of one session (`ledger.link_sessions`): the calls whose records say they resumed a session (a failed
attempt `call-NNN/failed-NN` too, by the copy of its request kept there), and a failed attempt without such a copy (older records)
with the call that holds it when both ran the same session and that call's record does not say `resume: false`. Two calls are never
linked only because their ids are the same. An earlier call of a session that has no end of its own (`run.py` was killed while it
ran) ended when its event stream did: a later call resumed it.

- **Clocks count on.** Wherever a page shows how long a step or a call has run, a resumed session counts on from its earlier calls
  (the sum of their times, plus the running one): the Overview's flow diagram and its panel (`/api/state`'s `run.at_work`: the
  newest call of the step that `now.json` names, with its session), the research card (`research.session.clock`), the calls in
  flight, a call's page. Per-call tables (the ledger, the token views) keep each call's own time and mark it.
- **Marks.** A call shows `resumed from call-001 (session 997dc56b)`, or `new session: the previous one (call-001) could not be
  resumed (it was not kept)` / `(the CLI no longer had it)`: in the ledger, the token views, the evaluation's calls, the calls in
  flight and the call page. Records that have `session.replaces` (also `null`) say whether a call replaced a lost session; only in
  older records without it is a lost session guessed from an ask step's call before that was cut off. A judge call that resumed the attempt a pause cut off is still that attempt, and the verdict is on the
  call that gave the answer: the newest call of the review (the runner counts `attempts` again from 1 after a Continue).
- **A usage limit** that stopped a call (the CLI's own words: Claude Code's rejected `rate_limit_event`, a result with
  `api_error_status` 429, Codex's error events) makes it *interrupted*, not *failed*: the run paused, and Continue resumes it.
- **Tokens count once.** Each call folder is one row with what that call spent: a resumed call's `usage.json` holds its own
  tokens (the runner takes off what the CLI restored: the running total a resumed Claude Code session's `modelUsage` and a
  resumed Codex thread's `turn.completed` go on from), so the ledger, `/api/usage` and `/api/tokens` add every call once and the
  curve goes on across the pause. A call without `usage.json` (a usage limit, a Pause) is read from its stream as
  `runtime.usage_of` reads it: `session.restored` is taken off, and a Claude Code result's `usage` is raised to the sums of its
  `modelUsage` (sub-agents and every model).

## The offline demo

**Run offline demo** (Overview) runs the real flows of the shipped `workflows/workflow.yaml` with local stand-in programs in place
of its models (`ui/demo/`), in its own folder under `runs/ui-demo/`: a copy of the shipped file with the Settings splice
applied (every model's command a stand-in and its timeout 600 s, the Codex ones marked `stand_in: true`; their `api_key`,
`api_url` and `api_header` left out, as a stand-in calls no provider, and their `sub_agents` off but at the effort ultra; the
folders `run`, `problems`, `data`, `papers`, `papers_archive` and `research` the demo's own, the others, the checker, the
programs' toolchain and the runner, the repository's or the machine's; no seed (round 1's program is the stand-in proposer's, `ui/demo/program`), k = 2, a 60 s time limit,
the rounds and the runs at once the dialog chose), the prompt files copied beside it (editing a prompt there never changes the
repository's), and up to three small instances copied from the repository's `data/` (`planted-long-1e4-1`,
`grid-nhard-1e4-1`, `bad-gor-1e4-1`, m about 10^4: each one's card and graph, with `README.md`), which the demo evaluates
(its `jobs/`) and gives as its collection (its `data/`); they and the checker are built by `datasets/negsssp/build.py`, and
the demo says so when they are not. Every model is a stand-in, the guarantee checker too (`stand_in.review`: it accepts;
with MH_DEMO_SCENARIO=rejectonce it rejects each round's first program once, so the proposer revises it). The programs are real: each round builds its program and runs it, timed, checked
and profiled, in the program steps' sandbox, with the real toolchain (`runner.program`). The Codex stand-in plays the proposer
(`stand_in.proposal`: it reads `inputs.json`, the run index and the last round's program, and writes that program with
`build.sh`'s `-O2` changed to `-O3 -march=native`, and a rationale) and the researcher (it fills `papers/` with `keep top N`
made-up papers and an `index.md`; a research there archives `papers/` into the demo's own `papers-archive/`). Nothing is sent
to a provider. `MH_DEMO_SPEED` scales the stand-ins' pauses (0 = none, as in the tests); `MH_DEMO_STATE` (the demo's
`stand-in-state/`) is where they keep their counts; `MH_DEMO_SCENARIO` rehearses the proposer's and the researcher's
failures (`failpropose2`, `researchlimit`, `noindex`: see `ui/demo/stand_in.py`). `ui/tests/test_demo.py` writes a demo and
runs its search and research.

## Where the information comes from

The UI keeps no record of its own about a run. Progress, verdicts and the ledger are read from the files the runner already
writes (`runs/<name>/`), so a run started from a terminal looks the same as one started here. The ledger shows what this project
sent: the prompt piped to each CLI, the settings, and, from the saved event stream, everything tools returned to the model
during the session. It cannot show the system prompt and tool definitions the Codex and Claude Code CLIs add themselves; those
never reach disk. They are included in the token counts.

## Stopping

The UI is only the window onto its jobs: every search, research, demo, check or test run it starts runs in the background, in a
session of its own with its output in a log file under the state folder. Closing the UI (Ctrl-C, closing its terminal, killing
it, a crash) does not stop them; it prints how many keep running. Start the UI again on the same state folder and they show as
running again, their output keeps streaming, and Pause and Stop work as before. A job that ended while no UI was running shows
as ended, with its exit code unknown (its log shows how it ended). On macOS the UI also starts `caffeinate -i -w PID` beside each
long job, so the Mac does not go to sleep when idle while the job runs (closing the lid still sleeps it); it ends with the job.

- **The project never depends on the UI.** `--stop-jobs-on-exit` is opt-in and off by default; even it only asks a search once to
  pause when the UI exits, and does not wait for the answer.
- **Everything shown is read from the project's own files and the process list.** The UI's own state folder (`ui/.state` or
  `MH_UI_STATE`) only holds what it needs to find its jobs again: each job's record and log, which processes it asked to pause
  (`jobs/relays.json`), the preferences.
- **The UI never escalates by itself.** Nothing is waited for, frozen or killed, however long the saving takes.
- It recognises `runner/run.py search` and `research` processes started in a terminal, shows them with a Pause button, and
  pauses them with the same one SIGINT.

Other jobs (checks, tests) keep the short grace (`STOP_GRACE_SECONDS`, 6 s): their Stop interrupts them, then terminates every
process they started.

## Leftover processes

A command a model or a harness started can outlive its call (Codex starts every command in a session of its own). The runner
ends such leftovers itself: at the end of each call, at each pause and when `run.py` starts (`runner/leftovers.py`, by the tags
`MH_RUN`, `MH_EPISODE`, `MH_CALL` it gives every process, and by working folder). What is left shows here:

- **The System page's Leftover processes** looks, on request, at every run of the runs folder and every research session of the
  workflow file, also those started in a terminal: `GET /api/leftovers` runs the sweep as a dry run (nothing is stopped), as
  `run.py` sweeps a run when it starts: by the run's tag (`MH_RUN`: its records folder, resolved) and by its folders, the
  records folder and its sessions' temp folders (`/private/tmp/mh-<run>-…`): a process working there whose parent is
  launchd (whoever started it is gone; a terminal of yours in that folder is never one). Each run with something left gets **Stop leftovers**, which asks first, then sweeps it (`POST /api/leftovers/stop`:
  freeze, list again, kill, check). A run that a `run.py` works on (or that this UI is starting) is not looked into: what it
  runs is its own.
- **A job's Stop leftovers** (the job table, and the banner of a search) sweeps the job's run once it has ended, then stops what
  the UI saw the job start (by pid and start time).
- **The answer is what really happened**: *Stopped 2 leftover processes. 1 is stuck while exiting (state UE): no CPU, cleared only
  by a reboot. 1 had ended already.* A process stuck while exiting (`ps` state U with E, or a zombie) uses no CPU and no signal ends
  it; it is never said to be stopped, stays listed in grey, and the banner does not count it. One that survives the kill is named
  as not stopped.
- The sweep is the runner's: the UI runs it in a child process of the runner's Python (`python -B -c` in `runner/`), never in its
  own, and never touches itself or its ancestors.

## Safety

The server listens on `127.0.0.1` only and every API request must carry the token from the printed address. It answers only a
`Host` that is a loopback name (`localhost`, `127.0.0.1`, `[::1]`, with any port, for a port forward), which a DNS-rebinding page
cannot send, and refuses a call whose `Origin` is another one than the page's own port. Treat that address
like a password: it can start processes as you. Selecting a workflow file only reads it. Apart from that, the UI asks whatever
`codex`, `claude` and `git` are on PATH for their version (`--version`) when it starts and on the System page.
The UI writes only: the workflow file you save (by splice: every other byte stays; a shipped file only after a confirmation),
the prompt files that file names (exactly as typed), `workflows/<name>.yaml` for Save as, `<records>/pause-after.json`,
`<records>/cancelled.json` (Cancel run), problem and answer files from the Problems page (inside the problem and answers folders
only), `.venv/` when you ask for it, the demo folder under `runs/ui-demo/`, and its own state in `ui/.state/` (git-ignored).
Delete (History) moves a run's folder to `archive/deleted-runs/` and writes its `deleted.json` there. The research job it starts
moves what `papers/` holds into `archive/papers/` (never a delete); Restore (Library) moves an archived library back.

## The API

| endpoint | answer |
| --- | --- |
| `GET /api/workflow?path=F` | the outline of the file (every value with its line and the comment above it, every text with its size, lines, final line break, sha256 and placeholders, the flows with their nodes and arrows), warnings, `read_only`, which models are stand-ins |
| `GET /api/workflow/text?path=F&key=K` | one text (`texts.<name>`: a prompt file's content exactly), a block (`flows.search`, comments included) or the whole file |
| `POST /api/workflow/preview`, `/save`, `/render` | the diff of a change (YAML and prompt files); the write (with `base_sha256`, `confirm_shipped`, `save_as`); a text with its placeholders filled by the runner's function |
| `GET /api/plan?path=F` | `run.py check --json`: warnings, what changed since the last start, each flow's state and what Continue does next, the calls of a round |
| `GET /api/state?config=F` | the jobs, `run` (`now.json`, rounds, handover, warnings, pause-after, `cancelled`, the old-format run next to it, `at_work`: the newest call of the ask step `now.json` names, `{step, round, folder, call, id, status, started, ended, seconds, stopped_by, session}`), `pause_late_after_seconds`, `research` (its session's `clock`, of the same shape), `research_job`, `external`, `external_research` |
| `GET /api/rounds?config=F` | `rounds/index.json` plus the live cells of the running round (a scored cell with its `score`; a program's run with `program`, its state `running`, `checking` or `profiling`, and once scored its `seconds`, `wall_seconds` and `speedup`), and `reference`: the JSON object of the file a flow's variable `scoring_reference` names (the search flow's, else the first other flow's), with `file` (the name as written) and `flow` (the flow that names it), else null |
| `GET /api/runs?config=F` | History: `{parent, current, runs}`, every run of the runs folder, newest first, each `{name, folder, current, format, state, now, cancelled, created, last, after_round, rounds, lock_pid, workflow}` (`rounds`: each round's problems, solved, pass, pass_with_fix, partial, reject, harness_failures, discarded, limit_exceeded, tokens_weighted, seconds, expected_performance, performance_answer, performance_proof, expected_cost, expected_cost_usd, and a program's runs, speedup, correct_rate, expected_seconds, expected_wall_seconds, seconds_total, wrong, crashes, cpu_rule, build_failures; null where the summary gives no number; and `seed`: whether the round copied the seed) |
| `GET /api/runs/view?config=F&name=N` | one run as Markdown: `{name, folder, format, markdown}` (`rounds/index.md`, or a table made from an old-format run's `rounds.json` and `paused.json`) |
| `POST /api/run/cancel {config}` | writes `<records>/cancelled.json` and answers `{cancelled, folder}`; nothing is moved; the same marker when cancelled already |
| `POST /api/run/delete {config, name}` | moves the run's folder to `archive/deleted-runs/<name>-<YYYYMMDD-HHMMSS>/` with a `deleted.json`: `{moved_to, was_current}` |
| `GET /api/library`, `/api/library/file`, `/api/library/archive`, `POST /api/library/restore {config, name}` | `papers/`, one file's bytes, the archived libraries (newest first), and Restore: `{restored, archived_current_as}` |
| `GET /api/evaluation?dir=D` | one problem of one round: solver calls, judge calls (each with its `session` and `stopped_by`), the verdict; `kind` is `program` for a program's run, and `program` then holds its runs (`result.json`, `check.json`, the ends of `stdout.txt` and `stderr.txt`, `output_head.txt`, a profiled run's `profile.json` and `profile.txt`), `profile` (its own, or `profile_of` the run of the same instance whose it is), `problem`, `card` (the instance's card) and `input` |
| `GET /api/round/time?round=N` | where round N's program spent its running time (`scan.round_time`): `instances` (runs, correct, categories, time as scored, CPU and wall-clock time, speedup, share, peak memory, the top functions of its profile, the run to open) and `functions` (self and total share as the mean over the profiled instances, self time added up, in how many profiles, where); `step` names another for_each step |
| `GET /api/ledger`, `/api/call`, `/api/call/timeline`, `/api/call/line`, `/api/usage`, `/api/memory`, `POST /api/export` | calls (the call page reads its timeline in parts) and what they used. A call's `session`: what its records say (`id`, `kept`, `resume`, `from`, `replaces`, `stated`, `missing`) and its links (`short`, `resumed`, `resumed_from`, `number` of `of`, `first`, `calls`, `before`, `seconds`, `total`, `new_after {call, why}`, `attempt`); `stopped_by`: the usage limit's words |
| `GET /api/tokens?config=F&round=N&problem=P&dir=D&role=R&series=1&calls=1` | the tokens of a part of the run, every filter optional (`dir`: an evaluation's folder): `scope` (the filters, `words`, `calls`, `roles`, `rounds`), `totals` (as `/api/usage`'s, for those calls), `calls` (in time order: id, role, round, problem, model, status, started, ended, seconds, `tokens` by kind and weighted, `live` estimate apart, `so_far`, `unreported`, `partial`, `lower_bound`, `curve`), `series` (`roles`, `weighted` and `tokens`: points `{t, <role>, total}`), `folders` (each problem's evaluation folder), `notes`; `series=0` and `calls=0` leave those out; a filter that matches nothing gives an empty scope, with a note only when it is malformed (a round that is not a whole number, a folder that is no evaluation of this run) |
| `POST /api/run/pause-after {config, round or null}` | writes or removes `<records>/pause-after.json` |
| `POST /api/job/start {kind: "search", config, pause_after}` / `{kind: "research", config, new}` / `check` / `demo` / `tests` / `ui-tests` / `setup` | the argv of `runner/run.py <flow>` |
| `POST /api/job/stop`, `/force-stop`, `/kill-strays`, `/api/external/stop`, `/force-stop` | the one SIGINT; the confirmed kill; Stop leftovers of a job (the sweep of its run once it has ended, then what it was seen to start), answering the job with `stopped`: `{killed, stuck, gone, running, errors, swept}` |
| `GET /api/leftovers?config=F`, `POST /api/leftovers/stop {config, kind, name}` | what the runs of the runs folder and the research sessions left running (`runner/leftovers.py`'s sweep, a dry run, by `MH_RUN` and the records folder): `{runs: [{kind, name, folder, live, lock_pid, run, folders, found, stuck, error}], checked, live_words}`; and Stop leftovers of one of them: `{kind, name, folder, result: {found, killed, stuck, gone, running, errors}}` (409 while a run.py works on it) |
| `GET /api/problems`, `/api/problem`, `POST /api/problem/add`, `/save`, `/rename`, `/delete`, `/api/answer/save`, `/delete` | the Problems page: the problem folder and the reference answers |
| `GET /api/doctor`, `/api/jobs`, `/api/job/log`, `/api/file`, `/api/fs`, `POST /api/runner` | the System page: interpreters and CLIs, jobs and their logs, the file and folder pickers |
| `POST /api/run/retry-now` | creates `<records>/retry-now`: the calls that wait to be tried again try at once |

## Tests

```console
cd <repository>
PYTHONPATH=runner MH_UI_STATE=$(mktemp -d) MH_TRASH_DIR=$(mktemp -d) .venv/bin/python -B -m unittest discover -s ui/tests
node ui/tests/js/test.mjs
```

The tests are offline and call no model. The Python ones run the real `runner/run.py` on stand-in programs (`ui/tests/fakerun.py`
builds a workflow file and a run: a search of two rounds takes about two seconds) and read the records it wrote; the server tests
start the real server on a free port with its state in a temporary folder (`ui/tests/support.py`). By topic:

| module | what it covers |
| --- | --- |
| `test_settings.py` | reading, editing (every byte kept), rendering and listing workflow files |
| `test_scan.py`, `test_ledger.py` | the records folder, the runs folder (History) and the research sessions; model calls, tokens, live estimates, event streams |
| `test_server.py` | the HTTP API: access, workflow, plan, state, pause-after, runs (Cancel, History, Delete), the library's archive and Restore, jobs, demo, run pages, outside processes |
| `test_jobs.py`, `test_detached.py` | starting, watching, adopting, pausing and force-stopping processes (also after the UI restarts) |
| `test_usage.py`, `test_problems.py`, `test_streams.py` | the weekly limit and memory, the problem folder, event-stream parsing |
| `test_tokens.py` | the token views (`/api/tokens`) on a run built on disk: scoped totals, sums, the curve, resumed threads, sub-agents, the reading cache; and on a real search with Codex's sub-agents on, the ledger, `/api/usage` and `/api/tokens` counting every agent of a call |
| `test_sessions.py` | resumed sessions, on records in the shapes of Claude Code 2.1.289 and Codex 0.160.0: a proposer session stopped by the weekly limit and resumed, a resumed plain call and judge call, a retry, a new session after a lost one; the links, the clocks of `/api/state` and the research card, the evaluation's calls, every call counted once by the ledger, `/api/usage` and `/api/tokens`; and real offline runs (`run.py search` on the stand-ins): one whose proposer meets the weekly limit twice and is continued (the Overview's clock, the marks and the tokens), one whose base model call and judge call each meet the usage limit and are continued (the evaluation's calls and the tokens) |
| `test_demo.py` | the offline demo: the file `_write_demo` writes from the shipped one (no `run.py check` warning), and a whole search (its programs really built, run, checked and profiled) and research on its stand-ins; it needs the instances built and neither `fakerun.py` nor `support.py` |
| `test_program.py` | a program's round, on records written by hand: History's figures, the live cells (running, checking, profiling, scored with time and speedup), a run in full (`/api/evaluation`: its runs, the profile of its instance, the card), a round's running time (`scan.round_time`), an instance's graph beside its card, the copied handover |
| `test_fixtures.py`, `test_js.py`, `test_ui_wording.py` | the recorded fixtures, the JavaScript tests, the words ("base model", no money) |
| `test_figures.py` | a round's expected performance and cost and the scoring reference: `settings.scoring_reference` (the search flow's, else another flow's), History's figures and the live cells' score (mappings left out), `/api/rounds`' `reference` with the shipped workflow; it needs neither `fakerun.py` nor `support.py` |

The JavaScript tests (`ui/tests/js/*.mjs`, one module per area, `ONLY=<part of a test name>` runs one) drive the page's own modules
in node with a minimal DOM and the API answers in `ui/tests/js/fixtures/` (`figures.mjs`, the expected performance and cost, the
scoring reference over the problems of a run, PARTIAL on the call page and in the comparison of two rounds, the Problems page's
words on who reads the reference answers, a program's round (its figures, the Rounds view's cells and legend, the drawer of a
run, the Overview and History) and the money contract, uses answers of its own and also runs alone:
`node ui/tests/js/figures.mjs`; `test.mjs` skips an area whose file is not in the checkout).
Those answers are recorded, not written: `python ui/tests/record_fixtures.py` runs the demo's stand-ins through the real
runner and the real server code (a search paused after round 1 and finished, a search caught while it evaluates, a blocked
one, every state of a research, a call record of the old format) and writes every file, with the machine's folders named
`/r/mh` and `/r/home` (some seconds to a few minutes). Keep the file names and the state each says it holds.
Two are written by hand in the server's shapes: `runs.json` and `tokens.json` (`test_tokens.py` checks the latter against a real answer).

## Files

```text
ui/web_ui.py         entry point
ui/server.py         HTTP API, job control and the offline demo's setup
ui/settings.py       the workflow file: read through runner/workflow.py, edited through runner/yamledit.py; preferences
ui/jobs.py           starting, watching, adopting and stopping processes
ui/scan.py           the search's records folder, the research sessions and the library, read from disk
ui/ledger.py         model-call records, token accounting, live estimates, event-stream parsing
ui/tokenviews.py     the token views: a part of the run's calls, their totals and their tokens over time
ui/live.py           the weekly limit (codex app-server, Claude's rate_limit_event) and memory (RAM) files
ui/problems.py       the instance folder (each card with its graph) and, where a workflow names them, the reference answers
ui/demo/             offline stand-ins for the model CLIs (the proposer, the checker, the researcher; the matharena base model and judge)
ui/static/           the page: plain HTML, CSS and JavaScript modules, no build step
ui/static/fonts/     Inter and Source Serif 4 (SIL Open Font License), as yonggangjiang.github.io serves them
ui/tests/            offline tests: python -m unittest discover -s ui/tests
```
