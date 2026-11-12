// Guide: how this workflow works (drawn from the workflow file: each flow's picture, its nodes and the comments of their
// steps), what leaves this computer (every model the flows call), how a run pauses and continues, and what the files on
// disk are. The workflow's own design is never paraphrased here: the file's comments say what each step does.

import { h, button, note, replace } from '../ui.js';
import { store, navigate, outline, configLabel, lateAfterWords, pauseWords, moreRoundsWords } from '../store.js';
import { runDemo } from '../actions.js';
import { walkOrder, stepOf, field, modelOf, commentText, titleOf, BACKENDS } from '../flow.js';
import { plainFlowFigure } from '../diagram.js';

const TREE = `runs/<name>/                 a search's records folder (folders.run)
  run.json                   version 2, the run's id, its flow, the workflow file, when it started (and the import)
  now.json                   where the flow is: running, paused (and why) or finished; round, node, step
  pause-after.json           a planned "Pause after round N" (only while it is planned)
  pausing.json               a pause in progress
  cancelled.json             written by Cancel run: the run ended for good (it stays here; Start then asks for a new run's name)
  warnings.jsonl             every warning, one JSON object per line
  .lock                      held while a run.py works here (its pid inside)
  monitor.jsonl, limits_baseline.json, waiting.json   the weekly limit and memory samples; calls waiting to be retried
  retry-now                  "Retry now": every waiting call tries again at once (the file is consumed)
  workspace/                 the proposer's working folder, kept from round to round: src/ and rationale.md
  rounds/                    everything the proposer reads
    index.md, index.json     the run index: every instance in every round, every round's figures (as the summary computes them)
    01/                      a round: Propose, the review (and its revisions), then Evaluate
      proposal/  proposal.json   the proposer's session: call-NNN/ (prompt.txt, response.txt, stdout.jsonl, usage.json; a
                             resumed session goes on in the next call-NNN), session.json, set-aside-001/ (the last round's src/
                             and rationale.md, moved when the step starts), rationale.md; the marker
      guarantee/  guarantee.json   the checker's session: its verdict (accept, or reject with reasons) on src/
      proposal-2/, guarantee-2/    a revision after a rejection, in the same proposer session, and the check of it
      harness/  harness.json     the program the round evaluates, frozen: build.sh and its sources (the step keeps its name)
      build/build-001/  build.json   the build: build.log, result.json (status, time) and program/, the folder that was built
      evaluation/
        items.json           the instances, each k times (<id>-c1 ... <id>-ck), as they were when the step started
        problem_<id>-cN/     result.json: category, time as scored, CPU and wall-clock time, speedup, peak memory, verdict
          solver-001/        the timed run: result.json, check.json (the checker's verdict), stdout.txt, stderr.txt,
                             output_head.txt (the first bytes of the output)
          profile-001/       of the first run of each instance, one more run under the profiler: profile.json and
                             profile.txt (where the CPU time went: by function, by source line, by call path)
        problem_<id>-cN.json the run's marker: it has finished
      evaluation.json        the step's marker: the round's figures
    NN/handover/ handover.json   the last round, Final evaluate: the program handed over
  private/                   nothing in here is readable by a model
    workflow/<time>.yaml     a copy of the workflow file (and its prompt files) as each start read it
  sandbox/                   the running sessions' private folders (each removed when it ends); no model can read it
runs/research/<time>/        one research session: run.json, now.json, clear_papers.json, find_papers/ (session.json,
                             workspace/, call-001/, call-002/ a resumed session), find_papers.json; abandoned.json
                             when a newer session replaced it (it is not resumed)
archive/deleted-runs/        the runs History's Delete moved out of runs/: <name>-<time>/ with deleted.json; nothing is erased
archive/papers/              the old libraries Start research moved out of papers/ (folders.papers_archive); Library restores one
papers/                      the research library (folders.papers): index.md and the papers kept; read-only for the proposer
prompts/                     the long texts the workflow file names with file: (hidden from every model session)
train/                       the instances evaluated (folders.problems): a card <id>.md per instance, its input files beside it,
                             and README.md, the statement of the problem
data/                        a larger collection of instances (folders.data), when the workflow names one
folders.checker              the program that checks a run's output (check INPUT OUTPUT)
ui/.state/                   the UI's own files: preferences, job logs and which jobs it asked to pause`;

function section(title, ...content) {
  return h('section', null, h('h2', null, title), ...content);
}

const p = (...content) => h('p', null, ...content);
const b = (text) => h('strong', null, text);
const c = (text) => h('code', null, text);
const list = (...items) => h('ul', null, items.map((item) => h('li', null, item)));

// How many instances run.py check counted, or null.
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
        p('Nothing is refused because a check failed. What looks wrong (a card that cannot be read, instances that changed since the last round, a records folder that holds a run of the old format, ...) is a ',
          b('warning'), ': printed in the job\'s console, kept in the records folder\'s warnings.jsonl, and shown here: a ⚠ count in the header, the Warnings card of the Overview, the Start and Continue dialog, Settings (next to the line), the rounds view and the call page.'),
        p('A step that cannot run at all (no src/build.sh, no instances, a CLI that is not installed, a review that fails every attempt, the toolchain or the output checker missing) ', b('pauses'), ' the flow with the reason: fix it and Continue. ',
          'Only two things stop a command at once: the workflow file cannot be read as YAML, and another run.py already works in the same records folder (its .lock).')),

      section('Pausing and continuing',
        list(
          [b('Pause after round N. '), 'On the Overview (or ', c('run.py search --pause-after N'), `): run.py pauses ${pauseWords()}. It can be set, moved or cleared while the search runs.`],
          [b('Pause (stop and save). '), 'One interrupt: no new step or run starts, the running ones save themselves (model sessions, working folders, finished calls), and run.py exits by itself. ',
            `The UI never kills anything on its own: past ${lateAfterWords()} it says "Still pausing" and offers Force stop, which asks first.`],
          [b('Interruptions pause too. '), 'A reached usage limit, a sign-out, or an outage that outlasts runner.retries saves everything and pauses the whole flow. After a usage limit, press Continue once it is reset.'],
          [b('Every session is kept. '), 'A model call that was running when the flow paused (the proposer\'s, the checker\'s, the researcher\'s) keeps its session (Codex\'s thread, Claude Code\'s session) and its working folder. ',
            'Continue resumes that very session in the next call-NNN, and its clock counts on from the calls before it. A new session starts only when the CLI no longer has the old one; a warning names the call.'],
          [b('Continue '), 'walks the flow from its start: a step whose marker exists is never run again (its outputs are read back), and the first unfinished step goes on from its own records. The workflow file is read again: an edit applies from the next step that runs, and the Continue dialog lists what changed.'],
          [b('More rounds. '), 'A finished search offers "Continue with more rounds". ', moreRoundsWords()],
          [b('Research '), 'pauses and continues the same way: Continue research resumes the same session.'])),

      section('What a program is',
        p('A program is the proposer\'s src/: its sources and ', c('build.sh'), ', which builds the executable the workflow file names. What it must compute, and what it is told, are the workflow file\'s: its task and its texts.'),
        p('Where the workflow has a review step (the shipped workflow\'s guarantee check), a model in a fresh session reads the program and accepts it or rejects it with reasons; '
          + 'the reasons go back to the proposer\'s own session, which revises the program, until it is accepted.'),
        p('A round then builds the program once and runs it k times on every instance, each run timed in a sandbox and its output checked by the workflow\'s checker; a profiled run says where the time went. '
          + 'The round\'s figures (its time, its speedup over round 1, its correct rate) are the ones the workflow file\'s summary computes.')),

      section('Files on disk', p('Everything is plain files. This is what the pages of this UI read; the step folders are named after the steps of the shipped workflow.yaml, another file names its own.'), h('pre', { class: 'tree', tabindex: '0' }, TREE)),

      section('A first session',
        h('ol', { class: 'steps' },
          h('li', null, h('div', null, b('System: '), 'make sure "Python for run.py" says Ready, and check the versions of codex and claude.')),
          h('li', null, h('div', null, b('Try the offline demo '), 'to see every page filled in without any model call.')),
          h('li', null, h('div', null, b('Instances: '), 'one card per instance (with its input files), and README.md, the statement of the problem.')),
          h('li', null, h('div', null, b('Settings: '), 'read the workflow file: its comments explain every value. Change models, limits or texts there; saving keeps every other byte.')),
          h('li', null, h('div', null, b('Overview: '), '"Check setup", then "Start research" if you want a fresh library, then "Start search" (or Continue).')),
          h('li', null, h('div', null, b('Rounds, Programs and the LLM ledger: '), 'read how each instance went in each round and where the time went, each round\'s program, and what every call was sent and returned.'))),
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
