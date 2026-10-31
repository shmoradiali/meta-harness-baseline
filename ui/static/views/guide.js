// Guide: how this workflow works (drawn from the workflow file: each flow's picture, its nodes and the comments of their
// steps), what leaves this computer (every model the flows call), how a run pauses and continues, and what the files on
// disk are. The workflow's own design is never paraphrased here: the file's comments say what each step does.

import { h, button, note, replace } from '../ui.js';
import { store, navigate, outline, configLabel, lateAfterWords, pauseWords, moreRoundsWords } from '../store.js';
import { runDemo } from '../actions.js';
import { walkOrder, stepOf, field, modelOf, commentText, titleOf, BACKENDS } from '../flow.js';
import { plainFlowFigure } from '../diagram.js';

const TREE = `runs/tcs2/                    a search's records folder (folders.run)
  run.json                   version 2, the run's id, its flow, the workflow file, when it started (and the import)
  now.json                   where the flow is: running, paused (and why) or finished; round, node, step
  pause-after.json           a planned "Pause after round N" (only while it is planned)
  pausing.json               a pause in progress
  cancelled.json             written by Cancel run: the run ended for good (it stays here; Start then asks for a new run's name)
  warnings.jsonl             every warning, one JSON object per line
  .lock                      held while a run.py works here (its pid inside)
  monitor.jsonl, limits_baseline.json, waiting.json   the weekly limit and memory samples; calls waiting to be retried
  retry-now                  "Retry now": every waiting call tries again at once (the file is consumed)
  throttle.jsonl, throttle.json   runner.adaptive_parallel: every change of the runs allowed at once; the state now
  throttle-probes/           each probe's command, events and stderr (probe-NNN/)
  workspace/                 the proposer's working folder, kept from round to round
  rounds/                    everything the proposer reads
    index.md, index.json     the run index: every problem in every round, every round's totals
    01/                      a round is one Propose and one Evaluate
      use_seed/  use_seed.json   Propose with a seed harness: a copy of it, and its marker (round 1 only)
      harness/  harness.json     Evaluate freezes the harness it evaluates: a copy, and its marker (sources, sha256s)
      evaluation/
        items.json           the problems as they were when the step started
        problem_<id>/        problem.md, solution.md, verdict.json, judge-fixed-proof.md, result.json
          solver-001/        one harness run: launch.json, state.json, harness.log, call-001/ ... (prompt.txt,
                             response.txt, stdout.jsonl, usage.json; goal.json and turns.jsonl for a goal session),
                             resources.json(l), work/, proof.md, result.json
        problem_<id>.json    the problem's marker: it has finished
      evaluation.json        the step's marker: the round's totals
    02/
      proposal/  proposal.json   Propose by the proposer: call-NNN/ of its session (a resumed session goes on in the next
                             call-NNN), session.json, set-aside-001/ (the last round's src/ and rationale.md, moved
                             when the step starts), rationale.md; the marker
      harness/ harness.json evaluation/ evaluation.json
    NN/handover/ handover.json   the last round, Final evaluate: the harness chosen to hand over, and every candidate's figures
  private/                   nothing in here is readable by a model
    rounds/NN/evaluation/problem_<id>/judge-001/   the judge's calls (call-NNN/) and its answer (result.json)
    workflow/<time>.yaml     a copy of the workflow file (and its prompt files) as each start read it
    imported-v1/             v1 records the import keeps for reference
  sandbox/                   the running episodes (each removed when it ends); no model can read it
runs/research/<time>/        one research session: run.json, now.json, clear_papers.json, find_papers/ (session.json,
                             workspace/, call-001/, call-002/ a resumed session), find_papers.json; abandoned.json
                             when a newer session replaced it (it is not resumed)
archive/deleted-runs/        the runs History's Delete moved out of runs/: <name>-<time>/ with deleted.json; nothing is erased
archive/papers/              the old libraries Start research moved out of papers/ (folders.papers_archive); Library restores one
papers/                      the research library (folders.papers): index.md and the papers kept; read-only for the proposer
prompts/                     the long texts the workflow file names with file: (hidden from every model session)
jobs/                        the problems (folders.problems): <id>.md, .txt, .tex or a file without an extension
answers/                     reference answers (folders.answers); the shipped workflow gives them to the judge's step only
ui/.state/                   the UI's own files: preferences, job logs and which jobs it asked to pause`;

function section(title, ...content) {
  return h('section', null, h('h2', null, title), ...content);
}

const p = (...content) => h('p', null, ...content);
const b = (text) => h('strong', null, text);
const c = (text) => h('code', null, text);
const list = (...items) => h('ul', null, items.map((item) => h('li', null, item)));

// How many problems run.py check counted, or null.
const problems = () => (store.plan && store.plan.problems ? store.plan.problems.count : null);

// One flow: its picture, its comment, and each node with the comments of its steps.
function flowSection(name, flow) {
  const nodes = walkOrder(flow);
  const figure = plainFlowFigure(outline(), flow, { label: `The ${name} flow`, problems: problems() });
  return h('div', { class: 'stack' },
    h('h3', null, `${name}  (run.py ${name})`),
    figure,
    commentText(flow.comment) ? h('pre', { class: 'tree' }, commentText(flow.comment)) : null,
    nodes.map((node) => h('details', null,
      h('summary', null, b(titleOf(node)), ` · steps ${(node.steps || []).join(', ') || 'none'}`),
      (node.steps || []).map((name_) => {
        const step = stepOf(outline(), name_);
        return step ? h('div', { class: 'stack', style: { gap: '4px', marginTop: '8px' } },
          h('div', null, b(titleOf(step)), ` (${step.id}, kind ${step.kind})`),
          commentText(step.comment) ? h('pre', { class: 'tree' }, commentText(step.comment)) : null) : h('p', { class: 'small' }, `${name_}: not defined under steps:`);
      }))));
}

// Every model the flows call: which step, which entry, which CLI; and what it is sent.
function leavesThisComputer() {
  const rows = [];
  const walk = (step, path) => {
    if (!step) return;
    if (step.kind === 'ask') {
      const name = field(step, 'model');
      const prompt = String(field(step, 'prompt') || '');
      rows.push({ step: path, name, sent: `the text ${prompt.replace(/^texts\./, 'texts.')} filled with the step's values${field(step, 'tools') ? '; it has file tools and a shell, so what it reads is sent too' : ''}${field(step, 'network') ? '; shell network and WebFetch' : ''}` });
    }
    if (step.kind === 'run_harness') {
      for (const name of [].concat(field(step, 'models') || [])) rows.push({ step: path, name, sent: 'exactly the text the harness passes to llm(), and what its file tools return' });
    }
    for (const inner of step.do || []) walk(inner, `${path}.${inner.id}`);
  };
  for (const step of (outline() && outline().steps) || []) walk(step, step.id);
  return h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
    h('thead', null, h('tr', null, h('th', null, 'Step'), h('th', null, 'Model entry'), h('th', null, 'Through'), h('th', null, 'Model'), h('th', null, 'What it is sent'))),
    h('tbody', null, rows.map((row) => {
      const model = modelOf(outline(), row.name) || {};
      return h('tr', null, h('td', { class: 'mono small' }, row.step), h('td', { class: 'mono small' }, row.name || '-'),
        h('td', { class: 'small' }, (store.run && store.run.stand_ins && store.run.stand_ins[row.name]) || (store.context && store.context.stand_ins && store.context.stand_ins[row.name]) ? 'a local stand-in (nothing is sent)' : BACKENDS[model.backend] || model.backend || '-'),
        h('td', { class: 'small' }, [model.model, model.effort, model.web_search === 'live' ? 'web search' : ''].filter(Boolean).join(' · ')),
        h('td', { class: 'small' }, row.sent));
    }))));
}

export async function render(container) {
  const shape = outline();
  const flows = (shape && shape.flows) || {};
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Guide'),
      h('p', null, 'How this workflow works, drawn from the workflow file; what it sends to the model providers; how it pauses and continues; where everything is stored.'))),
    h('div', { class: 'guide' },
      note('info', b('The workflow file is the whole method. '), `${configLabel() || 'The selected workflow file'} says which model plays which part, the folders, the order of the work (its loops and conditions) and every text a model is given (long ones in prompts/). `,
        'run.py is a general runner: it does what the file says, adds no text of its own to what a model reads, and takes no decision about the workflow that is not written there. Settings edits the file.'),

      section('How this workflow works',
        p('Each flow is a small graph. A node runs its steps in order, then follows the first of its arrows whose condition holds. A node with ', c('new_round'), ' begins a new round. The comment above each step in the file says how run.py runs it, what it records and what it outputs; it is shown below as written.'),
        Object.keys(flows).length ? Object.entries(flows).map(([name, flow]) => flowSection(name, flow)) : note('info', 'Select a workflow file to see its flows.')),

      section('What leaves this computer',
        p('Every model the flows call, and what it is sent. The LLM ledger lists every call with its exact prompt (prompt.txt), the text of the workflow file it was made from and its values, its event stream and its tokens.'),
        shape ? leavesThisComputer() : null,
        p('The CLIs add their own system prompt and tool definitions to every request. Those are not written to disk, so no tool can show them; they are included in the token counts. A goal session goes through ', c('codex app-server'), '; Codex saves its thread in ', c('~/.codex/sessions'), '.')),

      section('Warnings, not refusals',
        p('Nothing is refused because a check failed. What looks wrong (a problem file that cannot be read, problems that changed since the last round, a harness that breaks its contract, a records folder that holds a run of the old format, ...) is a ',
          b('warning'), ': printed in the job\'s console, kept in the records folder\'s warnings.jsonl, and shown here: a ⚠ count in the header, the Warnings card of the Overview, the Start and Continue dialog, Settings (next to the line), the rounds view and the call page.'),
        p('A step that cannot run at all (no harness.py, no problems, a CLI that is not installed, the judge failing every attempt, a safety guard of a Codex goal session) ', b('pauses'), ' the flow with the reason: fix it and Continue. ',
          'Only two things stop a command at once: the workflow file cannot be read as YAML, and another run.py already works in the same records folder (its .lock).')),

      section('Pausing and continuing',
        list(
          [b('Pause after round N. '), 'On the Overview (or ', c('run.py search --pause-after N'), `): run.py pauses ${pauseWords()}. It can be set, moved or cleared while the search runs.`],
          [b('Pause (stop and save). '), 'One interrupt: no new step or problem starts, the running ones save themselves (goal threads, working folders, finished calls), and run.py exits by itself. ',
            `The UI never kills anything on its own: past ${lateAfterWords()} it says "Still pausing" and offers Force stop, which asks first.`],
          [b('Interruptions pause too. '), 'A reached usage limit, a sign-out, or an outage that outlasts runner.retries saves everything and pauses the whole flow. After a usage limit, press Continue once it is reset.'],
          [b('Every session is kept. '), 'A model call that was running when the flow paused (the proposer\'s, the judge\'s, the researcher\'s, a base model\'s) keeps its session (Claude Code\'s session, Codex\'s thread) and its working folder. ',
            'Continue resumes that very session in the next call-NNN, and its clock counts on from the calls before it. A new session starts only when the CLI no longer has the old one; a warning names the call.'],
          [b('Continue '), 'walks the flow from its start: a step whose marker exists is never run again (its outputs are read back), and the first unfinished step goes on from its own records. The workflow file is read again: an edit applies from the next step that runs, and the Continue dialog lists what changed.'],
          [b('More rounds. '), 'A finished search offers "Continue with more rounds". ', moreRoundsWords()],
          [b('Research '), 'pauses and continues the same way: Continue research resumes the same session.'])),

      section('What a harness is',
        p('A harness is a folder with harness.py, which defines ', c('solve(problem, llm)'), ', plus .md or .txt files it reads. Each ', c('llm(prompt, model=None, goal=False)'),
          ' call is one session of a base model; the string ', c('solve'), ' returns is the proof. The runner adds nothing to the text passed to ', c('llm'), ': the harness alone decides what the base model is told. ',
          'With runner.sandbox on, it runs in ', c('codex sandbox'), ' and sees only its episode\'s folders. After a pause, ', c('solve'), ' runs again from the top: the calls that had finished are answered from the records, '
          + 'and a call that was running resumes its session, so a harness must be deterministic given the model replies.')),

      section('Files on disk', p('Everything is plain files. This is what the pages of this UI read; the step folders are named after the steps of the shipped workflow.yaml, another file names its own.'), h('pre', { class: 'tree', tabindex: '0' }, TREE)),

      section('A first session',
        h('ol', { class: 'steps' },
          h('li', null, h('div', null, b('System: '), 'make sure "Python for run.py" says Ready, and check the versions of codex and claude.')),
          h('li', null, h('div', null, b('Try the offline demo '), 'to see every page filled in without any model call.')),
          h('li', null, h('div', null, b('Problems: '), 'one card per instance in train/ (with its graph), and the whole collection in data/.')),
          h('li', null, h('div', null, b('Settings: '), 'read the workflow file: its comments explain every value. Change models, limits or texts there; saving keeps every other byte.')),
          h('li', null, h('div', null, b('Overview: '), '"Check setup", then "Start research" if you want a fresh library, then "Start search" (or Continue).')),
          h('li', null, h('div', null, b('Rounds and the LLM ledger: '), 'read how each problem went in each round, and what every call was sent and returned.'))),
        h('div', { class: 'row', style: { marginTop: '14px' } },
          button({ label: 'Open System', icon: 'system', tip: 'Go to the System page.', onClick: () => navigate('system') }),
          button({ label: 'Run offline demo', icon: 'flask', tip: 'Run a whole search with local stand-in programs instead of models. Nothing is sent to a provider.', onClick: runDemo }),
          button({ label: 'Open Settings', icon: 'settings', tip: 'Go to the Settings page.', onClick: () => navigate('settings') })))));
}

export function update(topic) {
  if (topic === 'config') {
    const view = document.getElementById('view');
    if (view) render(view);
  }
}

export function dispose() {}
