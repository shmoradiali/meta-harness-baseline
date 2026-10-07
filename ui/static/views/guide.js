// Guide: how the workflow works, what leaves this computer, and what the files mean.
// Every statement here describes what run.py, runtime.py and the bundled judge actually do.

import { h, button, note, replace } from '../ui.js';
import { navigate, runDemo, BETWEEN_ROUNDS } from '../store.js';

const TREE = `runs/<name>/                      one run (search.run_dir)
  run.json                        run id; identity (what keeps rounds comparable); soft (what may change
                                  between rounds, as at the last start); stop_after (a pause still to come)
  paused.json                     only while the run is paused: after_round, next_round, iterations, at,
                                  reason (requested, or interrupted with interruption: kind, detail, at,
                                  the problems saved mid-way)
  pausing.json                    only while a pause begins: kind, detail, at (gone once paused.json is written)
  waiting.json                    only while calls wait to be tried again after a short outage (see retry-now)
  .lock                           held by the run.py search working here (its pid inside); one at a time
  added_problems.json             what run.py add-problems did here: pid, problems, status, scores
  .added.lock                     held by the run.py add-problems working here (its pid inside)
  rounds/001.json ...             which harness folder belongs to which round
  rounds.json                     the result of every finished round
  workspace/                      the proposer's working folder
    context.json  current_batch.json  memory_index.md
    src/  rationale.md  research.md   what the proposer writes
  judge/<harness>/problem_<ID>/<evaluation>/judge-001/
    attempt-1/ attempt-2/         the critic's call (a second one when the first answer was unusable)
    result.json  schema.json  scratch/  error.json
  best/                           the current winner: harness.py, its prompts, manifest.json
  exports/previous-NNN/best/      earlier winners
runs/research/<time>/             one Start research (run.py research; next to the run folder): request.json
                                  (task, keep_top, papers folder, researcher), trash.json (what went to the
                                  Trash), call-001/ (its call: prompt.txt is the exact prompt sent), work/,
                                  result.json (complete, paused or failed; warnings; the files kept)

papers/                           the research library (proposer.papers_dir): after Start research, index.md
                                  and the papers of the top sources; the proposer reads it (read-only)

memory/                           kept across runs (storage.memory_dir)
  harnessN/
    origin.json  batch.json       run id and round that created it; the problems of that round
    seed.json                     round 1 only: copied from the seed harness, no model call
    proposal-001/                 one proposer call
      prompt.txt                  exact text sent to the proposer
      request.json  launch.json   requested settings, command line
      stdout.jsonl                full event stream: reasoning, commands, outputs, searches
      response.txt  usage.json    final message, token usage
      reasoning.md  stderr.txt  process.json  error.json  warnings.json
    src/harness.py  src/*.md      the frozen harness (source.json holds its hashes)
    rationale.md                  the proposer's explanation
    result.json                   the round's decision: scores, winner, rule
    problem_<ID>/evaluation_<round harness>_<challenger|incumbent>/
      problem.md  solution.md     statement and the proof the harness returned
      solver-001/                 one harness run, in its own sandbox
        call-001/ ...             one base model call each, same files as a proposal; a failed call that
                                  was tried again keeps its error.json and the retry is the next call;
                                  a goal session also has goal.json (thread, goal status, turns)
        state.json                    what a pause saves: status, active time, one entry per call
        launch.json  harness.log  proof.md  result.json (warnings list the retries)  work/
        resources.jsonl           memory (RAM) samples every 10 s, by role; resources.json at the end
      verdict.json                score, category, the judge's edits and bugs
      judge-fixed-proof.md        only for PASS_WITH_FIX
      result.json                 score, category, base model calls, tokens by kind, time and memory

answers/                          optional reference answers; only the proposer reads them
  <ID>.md  <ID>.txt  <ID>.tex  <ID>  or a folder <ID>/
jobs/                             the problem set: <ID>.md, .txt, .tex or a file without an extension
<run_dir>/monitor.jsonl           every ~10 s while a search runs: the weekly limit and the memory of the run
<run_dir>/limits_baseline.json    the weekly limit just before the run started
ui/.state/                        the UI's own files: preferences, job logs and which jobs it asked to pause, single solves, exports`;

function section(title, ...content) {
  return h('section', null, h('h2', null, title), ...content);
}

const p = (...content) => h('p', null, ...content);
const b = (text) => h('strong', null, text);
const c = (text) => h('code', null, text);
const list = (...items) => h('ul', null, items.map((item) => h('li', null, item)));

export async function render(container) {
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Guide'),
      h('p', null, 'How the search works, what it sends to the model providers, how it pauses, continues and recovers from failures, and where everything is stored.'))),
    h('div', { class: 'guide' },
      note('info', b('In one sentence: '), 'a strong model (the proposer) repeatedly writes a small Python program (a harness) that tells weaker models (the base models) how to attack proof problems; ',
        'a judge scores the proofs, and each round keeps whichever of the new harness and the reigning one solved more, or at equal count used fewer weighted tokens, less time or less memory.'),

      section('The loop',
        p('A run repeats four stages for the number of rounds you set. The Overview page draws this loop and marks the stage it is in.'),
        h('ol', { class: 'steps' },
          h('li', null, h('div', null, b('Sample. '), 'With ', c('benchmark.batch_size'), ' 0 (the default) every round takes the whole problem set. ',
            'Otherwise each round draws a fresh random sample of that size, fixed by the seed and the round number.')),
          h('li', null, h('div', null, b('Propose. '), 'Round 1 copies the seed harness (', c('search.seed_harness'), ', the shipped ', c('seeds/goal'), ': one goal run of the problem) and calls no model. ',
            'Every later round makes one proposer call through the Codex CLI or Claude Code, as ', c('proposer.backend'), ' says. The proposer may read every earlier harness, every base model trajectory, every verdict and your reference answers, ',
            'and writes one new harness (', c('src/harness.py'), ' plus prompt files) with a rationale. The controller then freezes it: it records a hash of every file. ',
            'A candidate without ', c('solve(problem, llm)'), ' is marked invalid: nothing is evaluated and the incumbent stays.')),
          h('li', null, h('div', null, b('Evaluate. '), 'The new harness (the challenger) runs on every problem of the round, ', c('search.evaluation_workers'), ' at a time, each in its own sandboxed process and folder. ',
            'Each ', c('llm(prompt, model=None, effort=None, goal=False)'), ' call starts a fresh base model session and returns its final text (with ', c('goal=True'), ', one Codex goal: a thread that keeps working until the model marks the goal complete); calls may run in parallel. The string that ', c('solve'), ' returns is the proof, and the judge scores it. ',
            'A problem that goes over ', c('limits.problem_timeout_seconds'), ' or ', c('limits.problem_token_limit'), ' is stopped with no output and scored 0, without the judge. ',
            'The incumbent\'s earlier evaluations of the same problems are reused, unless ', c('search.reevaluate_incumbent'), ' asks to run it again.')),
          h('li', null, h('div', null, b('Select. '), 'More problems solved wins. With equally many solved (more than zero), the harness with fewer weighted tokens wins if it used more than ', c('cost_margin'),
            ' fewer (10% by default, counted on the problems each solved); then the faster one by more than ', c('time_margin'), '; then the one with less memory (RAM) by more than ', c('memory_margin'), '. Otherwise the incumbent stays. ',
            'The first valid harness becomes the incumbent without a comparison. The winner is exported to ', c('best/'), ' after every round.')))),

      section('What is measured: tokens, the weekly limit and memory',
        p('Runs are measured in what a command-line subscription actually limits, never in money.'),
        list(
          [b('Tokens by kind. '), 'Every call\'s tokens split into fresh input, cached input (read from the cache), cache writes, visible output and reasoning (Codex\'s reasoning tokens; Claude Code\'s thinking tokens where it reports them). ',
            'They are exact once a call ends. A call still running shows a lower-bound estimate from its event stream, labelled "at least": every model step sends the prompt and the session so far again, so its input is counted per step; ', c('codex exec'), ' reports the exact figures only when its turn completes. A goal session is the exception: its server reports the thread\'s running total as it goes, so its figure is exact while it runs. ',
            'A call whose CLI has printed nothing yet has no estimate: it says so, and after two minutes it is flagged as a possible startup stall.'],
          [b('Weighted tokens. '), 'The selection rule\'s measure: each kind of token counted with the base model\'s token weight (the ', c('price_*'), ' settings, of which only the ratios matter: what one cached, cache-write or output token counts against one fresh input token; the defaults are the official rates of the default models, 1 : 0.05 : 1.25 : 5 for gpt-6.1-sol and claude-opus-5-5). ',
            'Every figure, earlier calls and rounds too, is weighed with the weights the workflow file sets now.'],
          [b('Weekly limit. '), 'The Codex account\'s weekly usage window (read from ', c('codex app-server'), ', no model call): points used, when the window resets, the points spent since the run started, the account\'s pace (from the steps of the window over the last few hours) and when the limit would run out at that pace. ',
            'The window is account-wide: it includes the Codex desktop app and every other session of the account. So the panel also estimates who used it since the run started: this run (its calls\' tokens at OpenAI\'s credit rate card), the other Codex sessions (read from the account\'s session files) and what neither explains, with this run\'s own pace. ',
            'Claude Code\'s 7-day utilization comes from its own report in the run\'s Claude calls. ',
            'A call that hits the usage limit pauses the whole run with everything saved (see Pausing and continuing); nothing waits for the limit to return.'],
          [b('Memory (RAM). '), 'The resident memory of each harness run\'s processes (the harness program, its sandbox, the base model CLIs and what they start), sampled every 10 s into ', c('resources.jsonl'), '. ',
            'Per harness and round the selection rule uses the mean of each problem\'s peak, as its last tie-breaker after problems solved, weighted tokens and time.'])),

      section('Pausing and continuing',
        p('A run can stop on request after a round and go on later as the same run. ', b('Pause after round'), ' in the Start or Continue dialog (', c('run.py search --stop-after N'), ') stops it once round N is complete: ',
          'run.py writes ', c('paused.json'), ', exports the winner and exits normally. The Overview then shows ', b('Paused after round N'), ' and a ', b('Continue'), ' button, which runs ',
          c('run.py search --resume'), ': round N + 1, in which the proposer writes a new harness.'),
        p('A typical first run: start with a pause after round 1, so that the seed harness is evaluated on every problem (no proposer call), look at the results, then Continue.'),
        p(b('Interruptions pause the run too. '), 'When the usage limit is reached, the provider or the network keeps failing for about 15 minutes, or you press ', b('Pause (stop and save)'), ' (or Ctrl-C in a terminal), run.py saves everything: ',
          'each goal session\'s thread, the working folder of every problem it was working on, the calls that finished. It writes ', c('paused.json'), ' with ', c('reason: "interrupted"'), ' and exits with code 0; nothing is killed that could go on. ',
          'The Overview then says ', b('Interrupted: <why>. Everything is saved'), ' and ', b('Continue'), ' resumes the same round (not the next one): a call that finished is not paid for again, a goal goes on in its thread, a plain call that was running starts again, and a judge or proposer call is redone. ',
          'Pause only passes one interrupt on to run.py and waits (saving usually takes well under 90 seconds); the UI never kills it for you. If saving takes longer than 150 seconds, the Overview says ', b('Still pausing'), ' and offers ', b('Force stop (unsaved work is lost)'), ', which asks first. After a usage limit, press Continue once the limit is reset.'),
        list(
          ['The pause is remembered in run.json (', c('stop_after'), ') until it happens: if a round fails and is continued, the run still pauses there. The Continue dialog shows such a pause and can cancel it (it then passes ', c('--stop-after'), ' with the number of rounds).'],
          [BETWEEN_ROUNDS],
          ['When only the runner code changed, Continue asks you to accept it first (', c('--accept-runner-changes'), '): the change is recorded in run.json, and the earlier rounds stay as the old code evaluated them.'],
          ['Problems added to the problem folder after the run started can join it while round 2 has not started: Continue asks you to include them (', c('--accept-new-problems'), '), and round 1 then also evaluates them (a finished round 1 is reopened; every evaluation that exists is reused). ',
            b('Evaluate the added problems now'), ' on the Overview runs ', c('run.py add-problems'), ' for that work in a process of its own, in parallel with the search, so the evaluations are ready when you continue; Continue waits until it ends, and Pause interrupts it, keeping what finished.'],
          ['Raising the number of rounds of a finished run and pressing Continue runs the extra rounds in the same run.'],
          ['Only one search works on a run folder at a time: it holds ', c('.lock'), ' in the run folder, and a second one (a terminal, another UI, Continue pressed twice) stops with an error.'])),

      section('What a harness is',
        p('A harness is a Python file with one function, plus any ', c('.md'), ' or ', c('.txt'), ' prompt files it reads from its own folder:'),
        h('pre', { class: 'tree' }, 'def solve(problem: str, llm) -> str:\n    draft = llm("Prove the following statement.\\n\\n" + problem)\n    return llm("Check this proof and return a corrected, complete version.\\n\\n" + draft)'),
        p('The runner adds nothing to the text passed to ', c('llm'), ': the harness alone decides what the base models are told, how many calls to make and when to stop. ',
          'With search.sandbox on, the harness runs in ', c('codex sandbox'), ' and sees only its own episode folder.'),
        p('The shipped seed is the simplest one: ', c('def solve(problem, llm): return llm(PROMPT.format(problem=problem.strip()), goal=True)'),
          '. ', c('goal=True'), ' makes the meta-harness run the call as a Codex goal. The limits and the pauses are the workflow\'s, not the harness\'s. After a pause the harness starts again and ', c('solve'), ' runs from the top: ',
          'calls that already finished return their recorded replies at once, so a harness must be deterministic given the model replies.')),

      section('How a proof is scored',
        p('The judge is one critic call (', c('judge/critic.py'), ') that reads the problem statement and the proof, with web search only for checking cited results.'),
        list(
          [b('PASS: '), 'score 1.'],
          [b('PASS_WITH_FIX: '), 'score 1; the judge fixed small defects itself, and the fixed proof is kept as ', c('judge-fixed-proof.md'), '.'],
          [b('REJECT: '), 'score 0.'],
          [b('HARNESS_FAILURE: '), 'score 0 without a judge call: the harness crashed or returned nothing.'],
          [b('LIMIT_EXCEEDED: '), 'score 0 without a judge call: the problem went over ', c('limits.problem_timeout_seconds'), ' (active time) or ', c('limits.problem_token_limit'), ' (weighted tokens) and was stopped with no output. Resume does not run it again.']),
        p('An unusable answer is asked for once more; a second failure stops the run unscored, and Continue judges the same proof again without running the harness again. ',
          'A pass means this judge found no defect. It is not a proof certificate.')),

      section('What leaves this computer',
        p('Four kinds of call go to a provider. The LLM ledger lists the calls of a run (proposer, base models, judge) with their exact prompt, event stream and tokens by kind; '
          + 'a research keeps its call in its own records folder, the Overview\'s Research card shows the prompt it sent and its answer, and the ledger lists that call too (role researcher, scope Everything in memory).'),
        list(
          [b('Researcher (Start research), through the proposer\'s CLI, model and effort. '), 'Sent: ', c('prompts/research.md'), ' with ', c('{task}'), ', ', c('{keep_top}'), ', ',
            c('{papers_dir}'), ' and ', c('{date}'), ' filled in (with ultracode on, the line ', c('ultracode'), ' comes first). It is an agent with hosted web search and a shell: what it reads is returned to the model and so is sent too, and its search queries go out.'],
          [b('Proposer, through the Codex CLI to OpenAI or through Claude Code to Anthropic. '), 'Sent: the proposer instructions (', c('prompts/proposer.md'), '), the base model settings and limits, and, when research is enabled, ', c('prompts/proposer_research.md'), '. ',
            'The proposer is an agent with a shell: whatever it reads (problems, earlier harnesses, base model trajectories, verdicts, your answers, your papers) is returned to the model and so is sent too. With web search on, its search queries go out as well.'],
          [b('Base models, through Codex or Claude Code. '), 'Sent: exactly the text the harness passes to ', c('llm'), ', and the results of the file tools a base model uses in its folder. With web search on, its queries too. A goal session goes through ', c('codex app-server'), ' and sends the same; Codex saves its thread in ', c('~/.codex/sessions'), '.'],
          [b('Judge, through the Codex CLI. '), 'Sent: the critic instructions, the problem statement and the proof.']),
        p('The CLIs add their own system prompt and tool definitions to every request. Those are not written to disk, so no tool can show them; they are included in the token counts.')),

      section('Failures and retries',
        list(
          ['A base model call that fails for a reason that may pass (the provider unavailable or overloaded, the network, a startup stall) is tried again after 30 seconds, 1 minute, 2 minutes and then every 5 minutes, each in a new ', c('call-NNN'), ' folder, for about 15 minutes of waiting in all. The harness sees one ', c('llm()'), ' call; retries do not count against ', c('limits.max_calls'), ', their tokens do count. ',
            'The ledger marks such attempts "Failed, retried": normal when a later attempt succeeded. If the failure lasts beyond that, or as soon as the usage limit is reached, the whole run pauses with everything saved and Continue resumes it.'],
          ['Not retried, and not a pause: the call\'s own time limit, a cancellation, a policy error, and a request ', b('the provider refused'), ' (an HTTP 400, 404 or 422, such as a model this account or CLI version cannot use; an HTTP 403 is waited out like an outage, because Codex\'s connection has been refused so for minutes at a time). ',
            'The error then quotes the provider\'s own words. For "not supported when using Codex with a ChatGPT account" choose another model in Settings; for "does not support this model ... Run claude update" update Claude Code with ', c('claude update'), '.'],
          ['A goal session checks your Codex setup before anything reaches the model, and fails for good (no retry) when ', c('~/.codex/rules/*.rules'), ' holds a rule (a rule can let a command run outside the sandbox, and ', c('codex app-server'), ' cannot ignore rules the way ', c('codex exec'), ' does), when an MCP server of your Codex config is still active, or when the working folder has a ', c('.codex'), ' folder. The error names the file or server; to accept your rules, start the UI (or run.py) with ', c('MH_ALLOW_CODEX_RULES=1'), '.'],
          ['When one evaluation fails for good, no new ones start, the ones already running finish and are kept, and the run stops with the error. Continue reuses every finished evaluation and repeats only the failed ones; a judge failure after a finished harness run is judged again without solving again.'],
          ['A problem that goes over a limit is not a failure: it is stopped with no output, scored 0 (', b('Stopped at the limit'), ') and kept as a finished result.'],
          ['An evaluation that was paused continues in its own attempt folder (', c('solver-001'), '); a proposal or judge run that was interrupted starts again in a new attempt folder (', c('proposal-002'), ', ', c('judge-002'), '); the old attempt stays on disk and in the ledger.'])),

      section('Things to keep in mind',
        list(
          [b('Scores are development scores. '), 'The proposer sees the problems before it writes the harness that is then scored on them. There is no held-out set.'],
          [b('The UI is a window onto the project, not a part of it. '), 'A search, an evaluation of added problems, a solve, judge or test run started here is a process of its own and keeps running when the UI is closed (Ctrl-C, its terminal closed, killed or crashed): the project never depends on the UI. Start the UI again and it shows them, with their output; every page reads the run\'s own files, so a search started in a terminal looks the same. The ', b('Stop'), ' button of a job on the System page pauses a search (one interrupt). ',
            'Started with ', c('--stop-jobs-on-exit'), ', the UI asks its jobs to stop when it exits instead (a search is asked once to pause and saves by itself). On macOS the UI keeps the Mac from idle sleep (', c('caffeinate'), ') while such a job runs.'],
          [b('Pause saves, it does not kill. '), 'The Overview\'s ', b('Pause (stop and save)'), ' interrupts run.py once and shows ', b('Pausing'), ' until run.py has saved everything and exited by itself; nothing is frozen or killed meanwhile, and the UI never does either on its own. Past 150 seconds it says ', b('Still pausing: the project is saving its state'), ' and offers ', b('Force stop (unsaved work is lost)'), ', which kills run.py with every process it started once you confirm. This UI tracks every process a search starts, and a banner appears if any is left running on its own.'],
          [b('A search started in a terminal shows here too, '), 'as running outside the UI, with a Pause button; when it pauses, the Overview shows the pause and Continue. The same goes for ', c('run.py add-problems'), ' (the card of added problems).'],
          [b('Selecting a workflow file runs nothing. '), 'The programs it names are started only when you ask: Check setup, Validate, Start, Continue, Solve or Judge. Apart from that the UI asks whatever ', c('codex'), ', ', c('claude'), ' and ', c('git'),
            ' are on PATH for their version when it starts and on the System page.'],
          [b('One UI per state folder. '), 'Starting the UI again prints the address of the running one. For a separate instance, set ', c('MH_UI_STATE'), ' to another folder.'])),

      section('Files on disk', p('Everything is plain files. This is what the pages of this UI read.'), h('pre', { class: 'tree', tabindex: '0' }, TREE)),

      section('A first session',
        h('ol', { class: 'steps' },
          h('li', null, h('div', null, b('System: '), 'make sure "Python for run.py" says Ready. If not, "Create environment" sets one up. Check the versions of codex and claude.')),
          h('li', null, h('div', null, b('Try the offline demo '), 'to see every page filled in without any model call.')),
          h('li', null, h('div', null, b('Problems: '), 'put one file per problem in jobs/ and, if you have them, reference answers in answers/.')),
          h('li', null, h('div', null, b('Settings: '), 'choose the models, the limits and a new run folder; "Save as" writes your own workflow file (workflows/workflow.local.yaml is selected first when it exists); "Validate" checks it with run.py.')),
          h('li', null, h('div', null, b('Overview: '), '"Check setup", then "Start search", with a pause after round 1 if you want to look at the seed\'s results first; later "Continue".')),
          h('li', null, h('div', null, b('LLM ledger: '), 'read what was sent and what it used. ', b('Harnesses'), ' and ', b('Scoreboard'), ': read what was built and how it did.'))),
        h('div', { class: 'row', style: { marginTop: '14px' } },
          button({ label: 'Open System', icon: 'system', tip: 'Go to the System page.', onClick: () => navigate('system') }),
          button({ label: 'Run offline demo', icon: 'flask', tip: 'Run a complete search with local stand-in programs instead of models. Nothing is sent to a provider.', onClick: runDemo }),
          button({ label: 'Open Settings', icon: 'settings', tip: 'Go to the Settings page.', onClick: () => navigate('settings') })))));
}

export function update() {}
export function dispose() {}
