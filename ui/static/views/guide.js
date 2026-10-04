// Guide: how the workflow works, what leaves this computer, and what the files mean.
// Every statement here describes what run.py, runtime.py and the bundled judge actually do.

import { h, button, note, replace } from '../ui.js';
import { navigate, runDemo, BETWEEN_ROUNDS } from '../store.js';

const TREE = `runs/<name>/                      one run (search.run_dir)
  run.json                        run id; identity (what keeps rounds comparable); soft (what may change
                                  between rounds, as at the last start); stop_after (a pause still to come)
  paused.json                     only while the run is paused: after_round, next_round, iterations, at
  .lock                           held by the run.py search working here (its pid inside); one at a time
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
        call-001/ ...             one student call each, same files as a proposal; a failed call that
                                  was tried again keeps its error.json and the retry is the next call
        launch.json  harness.log  proof.md  result.json (warnings list the retries)  work/
      verdict.json                score, category, the judge's edits and bugs
      judge-fixed-proof.md        only for PASS_WITH_FIX
      result.json                 score, category, student calls, time and cost

answers/                          optional reference answers; only the proposer reads them
  <ID>.md  <ID>.txt  <ID>.tex  <ID>  or a folder <ID>/
jobs/                             the problem set: <ID>.md, .txt, .tex or a file without an extension
ui/.state/                        the UI's own files: preferences, job logs, single solves, exports`;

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
      note('info', b('In one sentence: '), 'a strong model (the proposer) repeatedly writes a small Python program (a harness) that tells weaker models (the students) how to attack proof problems; ',
        'a judge scores the proofs, and each round keeps whichever of the new harness and the reigning one solved more, or at equal count did it cheaper or faster.'),

      section('The loop',
        p('A run repeats four stages for the number of rounds you set. The Overview page draws this loop and marks the stage it is in.'),
        h('ol', { class: 'steps' },
          h('li', null, h('div', null, b('Sample. '), 'With ', c('benchmark.batch_size'), ' 0 (the default) every round takes the whole problem set. ',
            'Otherwise each round draws a fresh random sample of that size, fixed by the seed and the round number.')),
          h('li', null, h('div', null, b('Propose. '), 'Round 1 copies the seed harness (', c('search.seed_harness'), ', the shipped ', c('seeds/tcs_prover'), ') and calls no model. ',
            'Every later round makes one proposer call through the Codex CLI or Claude Code, as ', c('proposer.backend'), ' says. The proposer may read every earlier harness, every student trajectory, every verdict and your reference answers, ',
            'and writes one new harness (', c('src/harness.py'), ' plus prompt files) with a rationale. The controller then freezes it: it records a hash of every file. ',
            'A candidate without ', c('solve(problem, llm)'), ' is marked invalid: nothing is evaluated and the incumbent stays.')),
          h('li', null, h('div', null, b('Evaluate. '), 'The new harness (the challenger) runs on every problem of the round, ', c('search.evaluation_workers'), ' at a time, each in its own sandboxed process and folder. ',
            'Each ', c('llm(prompt, model=None, effort=None)'), ' call starts a fresh student session and returns its final text; calls may run in parallel. The string that ', c('solve'), ' returns is the proof, and the judge scores it. ',
            'The incumbent\'s earlier evaluations of the same problems are reused, unless ', c('search.reevaluate_incumbent'), ' asks to run it again.')),
          h('li', null, h('div', null, b('Select. '), 'More problems solved wins. With equally many solved (more than zero), the cheaper harness wins if it is cheaper by more than ', c('cost_margin'),
            ' (10% by default, counted on the problems each solved); then the faster one by more than ', c('time_margin'), '. Otherwise the incumbent stays. ',
            'The first valid harness becomes the incumbent without a comparison. The winner is exported to ', c('best/'), ' after every round.')))),

      section('Pausing and continuing',
        p('A run can stop on request after a round and go on later as the same run. ', b('Pause after round'), ' in the Start or Continue dialog (', c('run.py search --stop-after N'), ') stops it once round N is complete: ',
          'run.py writes ', c('paused.json'), ', exports the winner and exits normally. The Overview then shows ', b('Paused after round N'), ' and a ', b('Continue'), ' button, which runs ',
          c('run.py search --resume'), ': round N + 1, in which the proposer writes a new harness.'),
        p('A typical first run: start with a pause after round 1, so that the seed harness is evaluated on every problem (no proposer call), look at the results, then Continue.'),
        list(
          ['The pause is remembered in run.json (', c('stop_after'), ') until it happens: if a round fails and is continued, the run still pauses there. The Continue dialog shows such a pause and can cancel it (it then passes ', c('--stop-after'), ' with the number of rounds).'],
          [BETWEEN_ROUNDS],
          ['When only the runner code changed, Continue asks you to accept it first (', c('--accept-runner-changes'), '): the change is recorded in run.json, and the earlier rounds stay as the old code evaluated them.'],
          ['Raising the number of rounds of a finished run and pressing Continue runs the extra rounds in the same run.'],
          ['Only one search works on a run folder at a time: it holds ', c('.lock'), ' in the run folder, and a second one (a terminal, another UI, Continue pressed twice) stops with an error.'])),

      section('What a harness is',
        p('A harness is a Python file with one function, plus any ', c('.md'), ' or ', c('.txt'), ' prompt files it reads from its own folder:'),
        h('pre', { class: 'tree' }, 'def solve(problem: str, llm) -> str:\n    draft = llm("Prove the following statement.\\n\\n" + problem)\n    return llm("Check this proof and return a corrected, complete version.\\n\\n" + draft)'),
        p('The runner adds nothing to the text passed to ', c('llm'), ': the harness alone decides what the students are told, how many calls to make and when to stop. ',
          'With search.sandbox on, the harness runs in ', c('codex sandbox'), ' and sees only its own episode folder.')),

      section('How a proof is scored',
        p('The judge is one critic call (', c('judge/critic.py'), ') that reads the problem statement and the proof, with web search only for checking cited results.'),
        list(
          [b('PASS: '), 'score 1.'],
          [b('PASS_WITH_FIX: '), 'score 1; the judge fixed small defects itself, and the fixed proof is kept as ', c('judge-fixed-proof.md'), '.'],
          [b('REJECT: '), 'score 0.'],
          [b('HARNESS_FAILURE: '), 'score 0 without a judge call: the harness crashed, timed out or returned nothing.']),
        p('An unusable answer is asked for once more; a second failure stops the run unscored, and Continue judges the same proof again without running the harness again. ',
          'A pass means this judge found no defect. It is not a proof certificate.')),

      section('What leaves this computer',
        p('Three kinds of call go to a provider. The LLM ledger lists every one of them with its exact prompt, its event stream, its tokens and its cost.'),
        list(
          [b('Proposer, through the Codex CLI to OpenAI or through Claude Code to Anthropic. '), 'Sent: the proposer instructions (', c('prompts/proposer.md'), '), the student settings and limits, and, when research is enabled, ', c('prompts/research.md'), '. ',
            'The proposer is an agent with a shell: whatever it reads (problems, earlier harnesses, student trajectories, verdicts, your answers, your papers) is returned to the model and so is sent too. With web search on, its search queries go out as well.'],
          [b('Students, through Codex or Claude Code. '), 'Sent: exactly the text the harness passes to ', c('llm'), ', and the results of the file tools a student uses in its folder. With web search on, its queries too.'],
          [b('Judge, through the Codex CLI. '), 'Sent: the critic instructions, the problem statement and the proof.']),
        p('The CLIs add their own system prompt and tool definitions to every request. Those are not written to disk, so no tool can show them; they are included in the token counts.')),

      section('Failures and retries',
        list(
          ['A failed student call is tried again up to 6 times, after 1, 5, 15 and then 30 minutes, each in a new ', c('call-NNN'), ' folder. The harness sees one ', c('llm()'), ' call; retries do not count against ', c('limits.max_calls'), ', their cost does. ',
            'The ledger marks such attempts "Failed, retried": normal when a later attempt succeeded.'],
          ['Not retried: the call\'s own time limit, a cancellation, a policy error, and a request ', b('the provider refused'), ' (an HTTP 400, 403, 404 or 422, such as a model this account or CLI version cannot use). ',
            'The error then quotes the provider\'s own words. For "not supported when using Codex with a ChatGPT account" choose another model in Settings; for "does not support this model ... Run claude update" update Claude Code with ', c('claude update'), '.'],
          ['When one evaluation fails for good, no new ones start, the ones already running finish and are kept, and the run stops with the error. Continue reuses every finished evaluation and repeats only the failed ones; a judge failure after a finished harness run is judged again without solving again.'],
          ['An interrupted proposal, harness run or judge run starts again in a new attempt folder (', c('proposal-002'), ', ', c('solver-002'), ', ', c('judge-002'), '); the old attempt stays on disk and in the ledger.'])),

      section('Things to keep in mind',
        list(
          [b('Scores are development scores. '), 'The proposer sees the problems before it writes the harness that is then scored on them. There is no held-out set.'],
          [b('Stopping from a terminal can leave model sessions running. '), 'This UI tracks every process a search starts: its Stop button terminates them all, and a banner appears if any is left running on its own.'],
          [b('A search started in a terminal shows here too, '), 'as running outside the UI, with a Stop button; when it pauses, the Overview shows the pause and Continue.'],
          [b('Selecting a workflow file runs nothing. '), 'The programs it names are started only when you ask: Check setup, Validate, Start, Continue, Solve or Judge. Apart from that the UI asks whatever ', c('codex'), ', ', c('claude'), ' and ', c('git'),
            ' are on PATH for their version when it starts and on the System page.'],
          [b('One UI per state folder. '), 'Starting the UI again prints the address of the running one. For a separate instance, set ', c('MH_UI_STATE'), ' to another folder.'])),

      section('Files on disk', p('Everything is plain files. This is what the pages of this UI read.'), h('pre', { class: 'tree', tabindex: '0' }, TREE)),

      section('A first session',
        h('ol', { class: 'steps' },
          h('li', null, h('div', null, b('System: '), 'make sure "Python for run.py" says Ready. If not, "Create environment" sets one up. Check the versions of codex and claude.')),
          h('li', null, h('div', null, b('Try the offline demo '), 'to see every page filled in without spending anything.')),
          h('li', null, h('div', null, b('Problems: '), 'put one file per problem in jobs/ and, if you have them, reference answers in answers/.')),
          h('li', null, h('div', null, b('Settings: '), 'choose the models, the limits and a new run folder; "Save as" writes your own workflow file (workflows/workflow.local.yaml is selected first when it exists); "Validate" checks it with run.py.')),
          h('li', null, h('div', null, b('Overview: '), '"Check setup", then "Start search", with a pause after round 1 if you want to look at the seed\'s results first; later "Continue".')),
          h('li', null, h('div', null, b('LLM ledger: '), 'read what was sent and what it used. ', b('Harnesses'), ' and ', b('Scoreboard'), ': read what was built and how it did.'))),
        h('div', { class: 'row', style: { marginTop: '14px' } },
          button({ label: 'Open System', icon: 'system', tip: 'Go to the System page.', onClick: () => navigate('system') }),
          button({ label: 'Run offline demo', icon: 'flask', tip: 'Run a complete search with local stand-in programs instead of models. Nothing is sent or billed.', onClick: runDemo }),
          button({ label: 'Open Settings', icon: 'settings', tip: 'Go to the Settings page.', onClick: () => navigate('settings') })))));
}

export function update() {}
export function dispose() {}
