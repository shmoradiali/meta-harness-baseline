// Solve one: `run.py solve` (one harness, one problem, the workflow's base models and sandbox) and
// `run.py judge` (the workflow's critic on the proof it returned).

import { get, post } from '../api.js';
import { h, button, badge, note, replace, fmt, kv, document_, confirmAction, reportError, toast, emptyState, preserve } from '../ui.js';
import { store, configPath, navigate, refreshState, standIn } from '../store.js';
import { pickPath } from './picker.js';
import { KINDS, breakdown } from '../usage.js';

const ROUTES = { codex: 'the Codex CLI to OpenAI', claude: 'Claude Code to Anthropic' };
const VERDICTS = {
  PASS: ['good', 'check', 'Pass', 'The critic found no bug. Score 1.'],
  PASS_WITH_FIX: ['good', 'check', 'Pass with fix', 'The critic fixed every bug it found; its corrected proof is below. Score 1.'],
  REJECT: ['bad', 'x', 'Reject', 'A bug remains that the critic could not fix. Score 0.'],
};
const STATUS = { ok: ['proof returned', 'good'], candidate_error: ['harness error', 'bad'], timeout: ['time limit', 'bad'], infrastructure_error: ['infrastructure error', 'bad'] };

let root = null;
let harnesses = null;  // null until the list for this visit has arrived
let problems = null;
let solves = null;
let choice = { harness: 'best', path: '', problem: '', text: '', mode: 'benchmark' };
let lastLoad = 0;

function running() {
  return ((store.run && store.run.running) || []).filter((job) => job.kind === 'solve' || job.kind === 'judge');
}

// What run.py makes of the selected file (plan.config), else the settings form.
function settings() {
  return (store.plan && store.plan.config) || (store.context && store.context.form) || {};
}

// The base models a solve uses: target, and target2 when its model is set.
function students(values) {
  const list = [];
  for (const role of ['target', 'target2']) {
    const model = values[role];
    if (model && typeof model === 'object' && String(model.model || '').trim()) {
      list.push({ role, model: model.model, backend: model.backend || (role === 'target' ? 'codex' : 'claude'), effort: model.effort || 'max' });
    }
  }
  return list;
}

function studentLine(values) {
  const list = students(values);
  const search = values.search || {};
  const limits = values.limits || {};
  return `${list.length > 1 ? 'Base models' : 'Base model'}: ${list.map((item) => `${item.model} (${item.backend}, effort ${item.effort})`).join(' and ') || 'not set'}. `
    + `Sandbox: ${search.sandbox === false ? 'off' : 'on'}. `
    + `Limits: ${Number(limits.max_calls) ? limits.max_calls + ' calls' : 'any number of calls'}, `
    + `${Number(limits.problem_timeout_seconds) ? fmt.seconds(limits.problem_timeout_seconds) : 'no time limit'} per problem.`;
}

// What the harness menu depends on besides the harness list: whether the run's state is known, and its best harness.
function bestMarker() {
  const run = store.run && store.run.run;
  return JSON.stringify([Boolean(store.run), run && run.best ? run.best.harness : null]);
}

function seedOf(values) {
  const form = (store.context && store.context.form) || {};
  const written = ((form.search || {}).seed_harness);
  const resolved = (values.search || {}).seed_harness;
  return String(written || resolved || '').trim();
}

function form() {
  const run = store.run && store.run.run;
  const values = settings();
  const seed = seedOf(values);
  const options = [];
  if (run && run.best) options.push(h('option', { value: 'best' }, `Best of this run (${run.best.harness})`));
  if (seed) options.push(h('option', { value: '__seed__' }, `The seed harness (${seed})`));
  for (const item of [...(harnesses || [])].reverse()) {
    if (item.has_source) options.push(h('option', { value: item.name }, item.name + (item.iteration ? `, round ${item.iteration}` : '')));
  }
  options.push(h('option', { value: '__path__' }, 'Another harness.py on disk…'));
  const ready = harnesses !== null && Boolean(store.run);
  if (!options.some((option) => option.value === choice.harness)) {
    // A harness named by a link is kept until the list that should contain it has arrived; only then is a missing one replaced.
    if (ready) choice.harness = options[0].value;
    else options.unshift(h('option', { value: choice.harness }, choice.harness === 'best' ? 'Best of this run' : choice.harness));
  }
  const harness = h('select', { id: 'solveHarness', 'data-focus': 'solveHarness', onchange: (event) => { choice.harness = event.target.value; drawForm(); } }, options);
  harness.value = choice.harness;
  const pathInput = h('input', { type: 'text', value: choice.path, placeholder: '/path/to/harness.py', spellcheck: 'false', 'aria-label': 'Path of a harness.py file', 'data-focus': 'solvePath',
    oninput: (event) => { choice.path = event.target.value; } });
  const mode = h('select', { id: 'solveMode', 'data-focus': 'solveMode', onchange: (event) => { choice.mode = event.target.value; drawForm(); } },
    h('option', { value: 'benchmark' }, 'A problem of the problem set'), h('option', { value: 'text' }, 'A statement typed here'));
  mode.value = choice.mode;
  const usable = (problems || []).filter((item) => !item.error && item.statement.trim() && !item.truncated);
  const problem = h('select', { id: 'solveProblem', 'aria-label': 'Problem of the problem set', 'data-focus': 'solveProblem', onchange: (event) => { choice.problem = event.target.value; drawForm(); } },
    usable.map((item) => h('option', { value: item.id }, `${item.id}: ${fmt.short(item.first_line || item.statement, 90)}`)));
  if (usable.length) {
    if (!usable.some((item) => item.id === choice.problem)) choice.problem = usable[0].id;
    problem.value = choice.problem;
  }
  const picked = usable.find((item) => item.id === choice.problem);
  const start = async () => {
    if (!ready || (choice.harness === 'best' && !(run && run.best))) { toast('The list of harnesses is still being read. Try again in a moment.', 'bad'); return; }
    if (choice.harness === '__path__' && !choice.path.trim()) { toast('Enter the path of a harness.py file, or choose a harness from the list.', 'bad'); return; }
    if (choice.mode === 'benchmark' && !picked) { toast('Choose a problem of the problem set, or type a statement instead.', 'bad'); return; }
    if (choice.mode === 'text' && !choice.text.trim()) { toast('Type the problem statement first.', 'bad'); return; }
    const kind = { best: 'best', __seed__: 'seed', __path__: 'path' }[choice.harness] || 'memory';
    const body = {
      kind: 'solve', config: configPath(),
      harness: kind === 'path' ? { kind, path: choice.path } : kind === 'memory' ? { kind, name: choice.harness } : { kind },
      problem: choice.mode === 'benchmark' ? { kind: 'benchmark', id: choice.problem } : { kind: 'text', text: choice.text },
    };
    // Say exactly which harness and which problem the real calls are for, and through which CLI.
    const which = { best: run && run.best ? `${run.best.harness}, the best of this run` : '', seed: `the seed harness ${seed}`, path: choice.path.trim(), memory: `${choice.harness}, from the memory folder` }[kind];
    const paid = students(values).filter((item) => !standIn(item.role));
    const limits = values.limits || {};
    const ok = await confirmAction({
      title: `Solve ${choice.mode === 'benchmark' ? picked.id : 'your statement'}?`,
      lines: [
        kv([
          ['Harness', kind === 'path' ? h('span', { class: 'mono small' }, which) : which],
          ['Problem', choice.mode === 'benchmark' ? `${picked.id}: ${fmt.short(picked.statement, 160)}` : `typed here: ${fmt.short(choice.text.trim(), 160)}`],
        ]),
        paid.length
          ? note('warn', h('strong', null, 'This makes real base model calls (tokens, and the account\'s weekly limit): '),
            paid.map((item) => `${item.model} through ${ROUTES[item.backend] || item.backend}`).join(' and '),
            `. The harness decides how many (${Number(limits.max_calls) ? 'at most ' + limits.max_calls : 'no cap is set'}).`)
          : note('info', 'Offline stand-ins: the base models of this workflow are local programs. Nothing is sent to a provider.'),
        'The harness runs from a private copy in the UI\'s state folder, in the OS sandbox when the workflow turns it on, so nothing in the memory folder or in best/ changes. '
          + 'The result is a proof; it is judged only when you ask for that afterwards.',
      ],
      confirm: 'Solve', tip: 'Run `run.py solve` now.',
    });
    if (!ok) return;
    try {
      await post('/api/job/start', body);
      toast('Solve started.');
      await refreshState();
      load(true);
    } catch (error) { reportError(error); }
  };
  return h('div', { class: 'stack' },
    h('div', { class: 'field-grid' },
      h('div', { class: 'field' }, h('label', { for: 'solveHarness' }, 'Harness'), harness,
        choice.harness === '__path__' ? h('div', { class: 'field-control' }, pathInput,
          button({ label: 'Browse', icon: 'folder', small: true, tip: 'Choose a harness.py file.', onClick: async () => {
            const path = await pickPath({ title: 'Choose a harness.py', start: store.boot.root, mode: 'file', extensions: ['.py'] });
            if (path) { choice.path = path; drawForm(); }
          } })) : null,
        h('div', { class: 'field-help' }, 'The solve(problem, llm) function to run, with the .md and .txt prompt files next to it.')),
      h('div', { class: 'field' }, h('label', { for: 'solveMode' }, 'Problem'), mode,
        choice.mode === 'benchmark'
          ? (usable.length ? problem
            : problems === null ? h('p', { class: 'small muted' }, 'Reading the problem set…')
              : note('warn', 'The problem set has no usable problem. Add one on the Problems page, or type a statement instead.',
                h('div', { class: 'row' }, button({ label: 'Open Problems', icon: 'list', small: true, tip: 'Go to the Problems page.', onClick: () => navigate('problems') }))))
          : h('textarea', { rows: '6', placeholder: 'State the theorem or the algorithmic task…', 'aria-label': 'Problem statement', 'data-focus': 'solveText', style: { fontFamily: 'var(--sans)' },
            oninput: (event) => { choice.text = event.target.value; } }, choice.text),
        h('div', { class: 'field-help' }, 'The statement is passed to the harness exactly as written.'))),
    choice.mode === 'benchmark' && picked ? h('details', null, h('summary', null, 'Read the full statement'), document_(picked.statement, { label: picked.id })) : null,
    h('div', { class: 'row' },
      button({ label: 'Solve', icon: 'play', kind: 'primary', tip: 'Run `run.py solve`: this harness on this one problem, with the base models, limits and sandbox of the selected workflow file. No judge.', onClick: start }),
      h('span', { class: 'small muted' }, studentLine(values))));
}

// Rebuilds the form but keeps the keyboard focus and the caret of a statement that is being typed.
function drawForm() {
  if (!root) return;
  const typing = root.form.querySelector('textarea');
  const caret = typing && document.activeElement === typing ? [typing.selectionStart, typing.selectionEnd] : null;
  root.best = bestMarker();
  preserve(root.form, () => replace(root.form, form()));
  const next = caret && root.form.querySelector('textarea');
  if (next) next.setSelectionRange(caret[0], caret[1]);
}

// Tokens per base model of one solve, by kind, with its weighted tokens (worked out by the server from the
// figures run.py recorded and the token weights the calls carried).
function usageTable(result, models) {
  const rows = Object.entries(result.usage || {});
  if (!rows.length) return null;
  const cell = (value) => h('td', { class: 'num' }, fmt.compact(value));
  return h('div', { class: 'table-wrap' }, h('table', null,
    h('thead', null, h('tr', null, h('th', null, 'Base model'), h('th', { class: 'num' }, 'Calls'),
      KINDS.map((kind) => h('th', { class: 'num', tip: kind.tip }, kind.label)), h('th', { class: 'num' }, 'Weighted'))),
    h('tbody', null, rows.map(([model, usage]) => {
      const tokens = (models || {})[model] || breakdown(usage);
      return h('tr', null,
        h('td', null, h('span', { class: 'mono' }, model), h('span', { class: 'tiny muted' }, ` ${usage.backend || ''}`), usage.partial ? [' ', badge('partial', 'warn')] : null),
        h('td', { class: 'num' }, fmt.int(usage.calls)), KINDS.map((kind) => cell(tokens[kind.key])), h('td', { class: 'num' }, h('strong', null, fmt.compact(tokens.weighted))));
    }))));
}

function ended(entry, what) {
  if (!entry.ended) return note('warn', `This ${what} ended without a result. System > Background jobs shows its output.`);
  return note('bad', h('strong', null, `This ${what} ended without a result: `), entry.ended.summary,
    entry.ended.hints && entry.ended.hints.length ? h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, entry.ended.hints.map((hint) => h('li', null, hint))) : null);
}

function judgeEntry(entry) {
  if (entry.running) return note('info', 'The judge is reviewing this proof.');
  if (!entry.finished) return entry.error ? note('bad', h('strong', null, 'The judge failed twice: '), entry.error) : ended(entry, 'judge run');
  const result = entry.result;
  const view = VERDICTS[result.category] || ['', 'info', result.category, ''];
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, badge(view[2], view[0], view[1]), badge(`score ${result.score}`),
      h('span', { class: 'small muted' }, `${result.model || ''}${result.effort ? ', effort ' + result.effort : ''}; ${result.attempts === 1 ? 'one attempt' : `${result.attempts} attempts`}; ${fmt.seconds(entry.seconds)}`),
      button({ label: 'Judge calls', small: true, kind: 'ghost', icon: 'ledger', tip: 'Open the judge\'s calls for this proof in the LLM ledger.', onClick: () => navigate('ledger', { problem: entry.name }) })),
    h('p', { class: 'small muted' }, view[3]),
    result.bugs ? note(result.score ? 'info' : 'bad', h('strong', null, 'Bugs the critic reports: '), h('span', { style: { whiteSpace: 'pre-wrap' } }, result.bugs)) : null,
    (result.failed_attempts || []).length ? h('p', { class: 'small muted' }, `The first answer was unusable (${result.failed_attempts.map((item) => item.error).join('; ')}), so it was asked again.`) : null,
    result.category === 'PASS_WITH_FIX' && result.solution
      ? h('details', null, h('summary', null, 'The proof as the critic fixed it'), document_(result.solution, { label: 'fixed proof', name: 'judge-fixed-proof.md' })) : null);
}

function solveCard(item) {
  const result = item.result;
  const [label, tone] = item.running ? ['running', 'accent live'] : !result ? ['no result', 'warn'] : STATUS[result.status] || [result.status, 'bad'];
  const info = item.info || {};
  const harness = info.harness || {};
  const named = { best: 'the best of the run', seed: 'the seed harness', path: harness.path, memory: harness.name }[harness.kind] || info.source || 'a harness';
  const judging = running().some((job) => job.kind === 'judge');
  const judge = async () => {
    const values = settings();
    const settingsOfJudge = values.judge || {};
    const free = standIn('judge');
    const ok = await confirmAction({
      title: 'Judge this proof?',
      lines: [
        kv([['Proof', `${info.problem || 'problem'} with ${named}, ${fmt.bytes(item.proof_bytes)}`]]),
        free ? note('info', 'Offline stand-in: the judge of this workflow is a local program. Nothing is sent to a provider.')
          : note('warn', h('strong', null, 'This makes a real judge call '), `through the Codex CLI to OpenAI (${settingsOfJudge.model || 'gpt-6.1-sol'}, effort ${settingsOfJudge.effort || 'max'}): `
            + 'one critic call, and a second only when the first answer is unusable.'),
        'The critic reads only the statement and this proof, with web search and no other tools, fixes every bug it can and rejects the proof only for a bug it cannot fix.',
      ],
      confirm: 'Judge', tip: 'Run `run.py judge` on this proof now.',
    });
    if (!ok) return;
    try {
      await post('/api/job/start', { kind: 'judge', config: configPath(), solve_dir: item.dir });
      toast('Judge started.');
      await refreshState();
      load(true);
    } catch (error) { reportError(error); }
  };
  return h('div', { class: 'card stack' },
    h('div', { class: 'spread' },
      h('div', { class: 'row' }, h('h3', null, `${info.problem || 'problem'} with ${named}`), badge(label, tone),
        result ? h('span', { class: 'small muted' }, `${result.calls} call${result.calls === 1 ? '' : 's'}, ${fmt.seconds(result.seconds)}`
          + (item.tokens ? `, ${fmt.compact(item.tokens.weighted)} weighted tokens` : '')
          + (item.memory && item.memory.summary ? `, peak memory ${fmt.mb(item.memory.summary.peak_mb)}` : '')
          + `${result.sandbox ? ', sandbox ' + result.sandbox : ''}`) : null),
      h('div', { class: 'row' },
        button({ label: 'Calls', icon: 'ledger', small: true, tip: 'Open the LLM ledger filtered to this solve.', onClick: () => navigate('ledger', { problem: item.name }) }),
        button({ label: 'Judge this proof', icon: 'shield', small: true, disabled: item.proof ? (judging ? 'A judge run is already in progress.' : false) : 'There is no proof to judge.',
          tip: 'Run `run.py judge`: the workflow\'s critic on this proof.', onClick: judge }))),
    result && result.error ? note('bad', result.error) : null,
    !result && !item.running ? ended(item, 'solve') : null,
    result && (result.warnings || []).length ? note('warn', h('strong', null, 'Warnings: '), result.warnings.join(' ')) : null,
    result ? usageTable(result, item.model_tokens) : null,
    item.judges.map(judgeEntry),
    item.proof ? h('details', null, h('summary', null, `Proof (${fmt.bytes(item.proof_bytes)})`), document_(item.proof, { label: 'proof.md', name: 'proof.md' })) : null,
    item.log ? h('details', null, h('summary', null, `Harness log (${fmt.bytes(item.log_bytes)})`), h('pre', { class: 'code wrap', tabindex: '0' }, item.log)) : null,
    h('details', null, h('summary', null, 'Problem statement'), document_(item.problem, { label: 'problem.md' })),
    h('p', { class: 'tiny muted mono' }, item.dir));
}

function drawResults() {
  if (!root) return;
  replace(root.results, solves && solves.length ? solves.map(solveCard)
    : emptyState('No single solves yet', 'Results of Solve appear here, newest first, each with its proof, its tokens per base model and, when you ask for it, the critic\'s verdict.'));
}

async function load(force) {
  const page = root;
  if (!page || !configPath() || (!force && Date.now() - lastLoad < 2500)) return;
  lastLoad = Date.now();
  try {
    const next = (await get('/api/solves')).solves;
    if (root !== page) return;  // The page was left while the request was on its way.
    const marker = JSON.stringify([next, running().map((job) => job.id)]);
    if (marker === page.marker) return;
    page.marker = marker;
    solves = next;
    drawResults();
  } catch (error) { /* keep the previous list */ }
}

export async function render(container, params) {
  const page = { form: h('div'), results: h('div', { class: 'stack' }), marker: '', best: '' };
  root = page;
  // The list kept from an earlier visit may lack the harness this visit asks for: read it again before trusting it.
  harnesses = null;
  if (params.harness) choice.harness = params.harness;
  if (params.problem) Object.assign(choice, { problem: params.problem, mode: 'benchmark' });
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Solve one'),
      h('p', null, 'Try one harness on one problem without running a search. Solve is `run.py solve`: the base models, limits and sandbox of the selected workflow file, and a proof as the result. ',
        'Judge this proof is `run.py judge`: the workflow\'s critic on that proof.'))),
    h('div', { class: 'stack' }, h('section', { class: 'card' }, root.form), h('h2', null, 'Results'), root.results));
  drawForm();
  drawResults();
  const requested = configPath();
  try {
    const [first, second] = await Promise.all([get('/api/harnesses', { config: requested }), get('/api/problems', { config: requested })]);
    if (root !== page || requested !== configPath()) return;  // Left, or another workflow file was selected meanwhile.
    harnesses = first.harnesses;
    problems = second.problems;
  } catch (error) {
    if (root !== page) return;
    harnesses = harnesses || [];
    problems = problems || [];
  }
  drawForm();
  await load(true);
}

export function update(topic) {
  if (!root) return;
  if (topic === 'config') { problems = null; render(root.form.closest('main'), {}); return; }
  if (topic === 'plan') { drawForm(); return; }
  if (topic !== 'state') return;
  if (root.best !== bestMarker()) drawForm();  // "Best of this run" has appeared or moved to another harness.
  load(running().length > 0);
}

export function dispose() {
  root = null;
}
