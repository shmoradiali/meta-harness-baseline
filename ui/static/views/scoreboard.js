// Scoreboard: every problem against every harness, with the judge's verdict, the weighted tokens, the time
// and the peak memory of each evaluation, and per harness how many problems it solved and what that used.

import { get } from '../api.js';
import { h, button, badge, note, replace, fmt, emptyState, openDialog, spinner, preserve, activate } from '../ui.js';
import { configPath, navigate } from '../store.js';
import { openEvaluation, verdict, glyph, legend, modelCalls } from './drawers.js';
import { tokenTip } from '../usage.js';

const weighted = (entry) => (entry && entry.tokens ? fmt.compact(entry.tokens.weighted) : '-');
const peak = (value) => (value === null || value === undefined ? '-' : fmt.mb(value));

let root = null;
let data = null;
let problems = null;
let problemsFor = null;  // the workflow file whose problem statements were asked for
let scope = 'run';
let lastLoad = 0;
let request = 0;         // newest request for the harness list; an older answer is dropped
let broken = false;      // the last request failed: the next answer is drawn even if nothing changed

const count = (number, word) => `${number} ${word}${number === 1 ? '' : word.endsWith('s') ? 'es' : 's'}`;

// "This run" means the run of the selected workflow file. Before that run exists it has no harness of its own.
function harnessesInScope() {
  return data.harnesses.filter((harness) => scope === 'all' || (Boolean(data.current_run) && harness.run_id === data.current_run));
}

function chooseEvaluation(harness, problem, entries) {
  openDialog({
    title: `${harness} on ${problem}`,
    body: h('div', { class: 'stack' },
      h('p', null, 'This harness met this problem more than once. Choose an evaluation to open. The one marked ● counts in the totals: it is the one run.py reuses.'),
      entries.map((entry) => {
        const view = verdict({ state: entry.scored ? 'scored' : 'queued', category: entry.category, score: entry.score });
        return button({ label: `${entry.counted ? '● ' : ''}${view.label} · ${weighted(entry)} weighted tokens · ${fmt.seconds(entry.seconds)} · peak ${peak(entry.memory_peak_mb)} · as ${entry.role} in the round of ${entry.comparison}`, icon: 'right',
          tip: 'Open this evaluation: verdict, proof, the harness run and the judge\'s calls.', onClick: () => openEvaluation(entry.dir) });
      })),
  });
}

function showAll() {
  scope = 'all';
  if (root) root.scope.value = scope;
  draw();
}

// Nothing to show in the chosen scope: say why, and point at the rest of the memory folder when it holds more.
function nothing(harnesses) {
  const others = data.harnesses.length - harnesses.length;
  const elsewhere = others ? `The memory folder holds ${count(others, 'harness')} from other runs: choose "Everything in memory" to see ${others === 1 ? 'it' : 'them'}.` : '';
  const all = others ? button({ label: 'Show everything in memory', icon: 'board', tip: 'Switch to every harness in the memory folder, whichever run made it.', onClick: showAll }) : null;
  if (scope === 'run' && !data.current_run) {
    return emptyState('This run has not started', 'No harness belongs to this run yet. ' + (elsewhere || 'The memory folder is empty too.'), all);
  }
  if (scope === 'run' && others) {
    return emptyState('Nothing evaluated in this run yet', 'Once a round has been evaluated, each problem and each harness gets a row and a column here. ' + elsewhere, all);
  }
  return emptyState('Nothing evaluated yet', 'Once a round has been evaluated, each problem and each harness gets a row and a column here.');
}

function originOf(harness) {
  if (harness.origin === 'seeded') return `seed, round ${harness.iteration || 1}`;
  if (harness.origin === 'proposed') return `round ${harness.iteration || '?'}`;
  return harness.run_id ? 'another run' : 'by hand';
}

// What the mark "added" says: the problem was added to the problem folder after the run started, so the round's batch does
// not list it; add-problems evaluated it in the round's harness folder, outside the round.
const ADDED_TIP = 'Added to the problem folder after the run started: evaluated outside the round (run.py add-problems). Round 1 lists it once the run is continued with it.';

function paint() {
  const harnesses = harnessesInScope();
  const seen = new Map();
  const outside = new Set();  // the problems with an evaluation made outside its round
  for (const harness of harnesses) {
    for (const entry of harness.evaluations) {
      if (!seen.has(entry.problem)) seen.set(entry.problem, new Map());
      const row = seen.get(entry.problem);
      if (!row.has(harness.name)) row.set(harness.name, []);
      row.get(harness.name).push(entry);
      if (entry.outside_round) outside.add(entry.problem);
    }
  }
  if (!harnesses.length || !seen.size) {
    replace(root.body, nothing(harnesses));
    return;
  }
  const statements = new Map((problems || []).map((problem) => [problem.id, problem.statement]));
  const ids = [...seen.keys()].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
  const cell = (harness, problem) => {
    const entries = (seen.get(problem).get(harness.name) || []).filter((entry) => entry.scored);
    if (!entries.length) return h('span', { class: 'muted', 'aria-label': 'not evaluated' }, '');
    // The evaluation run.py would reuse leads; any other evaluation of the same pair is counted after it.
    const main = entries.find((entry) => entry.counted) || entries[0];
    const view = verdict({ state: 'scored', category: main.category, score: main.score });
    const label = `${harness.name} on ${problem}: ${view.label}, ${weighted(main)} weighted tokens, ${fmt.seconds(main.seconds)}, peak memory ${peak(main.memory_peak_mb)}`
      + (modelCalls(main.models) ? `, calls: ${modelCalls(main.models)}` : '')
      + (entries.length > 1 ? `; ${count(entries.length - 1, 'more evaluation')}` : '')
      + (main.outside_round ? '; added, evaluated outside the round' : '');
    return h('button', { type: 'button', tip: `${label}. ${main.tokens ? tokenTip(main.tokens) + ' ' : ''}Click to open.`, 'aria-label': label,
      dataset: { focus: `mark-${harness.name}-${problem}` },
      onclick: () => (entries.length === 1 ? openEvaluation(main.dir) : chooseEvaluation(harness.name, problem, entries)) },
    h('span', { class: 'row', style: { gap: '4px', flexWrap: 'nowrap', justifyContent: 'center' } }, glyph(view),
      entries.length > 1 ? h('span', { class: 'tiny muted' }, '+' + (entries.length - 1)) : null),
    h('span', { class: 'tiny muted nowrap' }, `${weighted(main)} · ${fmt.seconds(main.seconds)}`));
  };
  const stats = (harness) => harness.stats || {};
  const matrix = h('div', { class: 'table-wrap', style: { maxHeight: '70vh' }, dataset: { keep: 'matrix' } }, h('table', { class: 'board' },
    h('thead', null, h('tr', null, h('th', null, 'Problem'),
      harnesses.map((harness) => h('th', null,
        h('button', { type: 'button', tip: `Open ${harness.name}.`, dataset: { focus: 'column-' + harness.name }, onclick: () => navigate('harnesses', { name: harness.name }) },
          h('span', { class: 'mono' }, harness.name.replace('harness', 'h')), harness.name === data.best ? ' ★' : ''),
        h('div', { class: 'tiny muted' }, stats(harness).problems ? `${stats(harness).solved}/${stats(harness).problems}` : '-'))))),
    h('tbody', null, ids.map((problem) => h('tr', null,
      h('td', { tip: statements.get(problem) ? fmt.short(statements.get(problem), 420) : null }, h('span', { class: 'mono small' }, fmt.short(problem, 34)),
        outside.has(problem) ? [' ', h('span', { class: 'badge info', tip: ADDED_TIP }, 'added')] : null),
      harnesses.map((harness) => h('td', null, cell(harness, problem))))))));
  const number = (value) => h('td', { class: 'num' }, value === undefined || value === null ? '-' : String(value));
  const summary = h('div', { class: 'table-wrap', dataset: { keep: 'summary' } }, h('table', null,
    h('thead', null, h('tr', null, h('th', null, 'Harness'), h('th', null, 'From'), h('th', { class: 'num' }, 'Problems'), h('th', { class: 'num' }, 'Solved'),
      h('th', { class: 'num' }, 'Pass'), h('th', { class: 'num' }, 'Pass with fix'), h('th', { class: 'num' }, 'Rejected'), h('th', { class: 'num' }, 'Harness failed'),
      h('th', { class: 'num', tip: 'Problems stopped at the time or token limit with no output: scored 0 without a judge call.' }, 'Stopped at the limit'),
      h('th', { class: 'num', tip: 'Weighted tokens the harness used on the problems it solved: what selection compares by default.' }, 'Tokens on solved'),
      h('th', { class: 'num', tip: 'How long its runs took on the problems it solved.' }, 'Time on solved'),
      h('th', { class: 'num', tip: 'The mean of each solved problem\'s peak memory (RAM): the last tie-breaker of the selection rule.' }, 'Peak memory, solved'),
      h('th', { class: 'num', tip: 'Weighted tokens on every problem it met.' }, 'Tokens, all'),
      h('th', { class: 'num', tip: 'The mean peak memory over every problem it met, and the highest.' }, 'Peak memory, all'), h('th', { class: 'num' }, 'Base model calls'))),
    h('tbody', null, harnesses.map((harness) => {
      const record = stats(harness);
      return h('tr', { class: 'clickable', tabindex: '0', tip: `Open ${harness.name}.`, dataset: { focus: 'row-' + harness.name },
        ...activate(() => navigate('harnesses', { name: harness.name })) },
      h('td', null, h('span', { class: 'mono' }, harness.name), harness.name === data.best ? [' ', badge('best', 'good', 'crown')] : null, harness.status === 'invalid' ? [' ', badge('invalid', 'bad')] : null),
      h('td', null, originOf(harness)), number(record.problems), h('td', { class: 'num' }, h('strong', null, record.problems ? String(record.solved) : '-')),
      number(record.pass), number(record.pass_with_fix), number(record.reject), number(record.failures), number(record.limit_exceeded),
      h('td', { class: 'num' }, record.solved ? fmt.compact(record.tokens_weighted_solved) : '-'), h('td', { class: 'num' }, record.solved ? fmt.seconds(record.seconds_solved) : '-'),
      h('td', { class: 'num' }, record.solved ? peak(record.memory_peak_mb_solved) : '-'),
      h('td', { class: 'num', tip: record.problems ? `${fmt.compact(record.tokens_total)} tokens` : null }, record.problems ? fmt.compact(record.tokens_weighted) : '-'),
      h('td', { class: 'num' }, record.problems ? `${peak(record.memory_peak_mb)}${record.memory_peak_mb_max ? ' (max ' + peak(record.memory_peak_mb_max) + ')' : ''}` : '-'), number(record.calls));
    }))));
  replace(root.body,
    note('info', 'Each harness counts every problem it met once, with the evaluation run.py reuses for it (its own round\'s first). When every round takes the whole problem set, '
      + 'all harnesses met the same problems; when a round takes a sample, they may not have, so these totals are context rather than a ranking. The search itself decides each round '
      + 'on that round\'s problems alone.'),
    h('div', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'By harness'), h('p', null, 'How many problems each harness solved, and the weighted tokens, time and memory (RAM) that took.'))), summary),
    h('div', { class: 'card' },
      h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Problem by harness'), h('p', null, 'The verdict, weighted tokens and time of each evaluation (hover for the tokens by kind and the peak memory). A column header shows the harness and how many of its problems it solved; ★ marks the exported best.')),
        legend()),
      matrix,
      outside.size ? h('p', { class: 'tiny muted' }, `${[...outside].join(', ')}: ${ADDED_TIP}`) : null));
}

function draw() {
  if (!root) return;
  if (!data) { replace(root.body, spinner('Reading the memory folder')); return; }
  // A live run redraws this page every few seconds: the tables keep their scroll offsets and the mark in use its focus.
  preserve(root.body, paint);
}

async function load(force) {
  const config = configPath();
  if (!config || (!force && Date.now() - lastLoad < 5000)) return;
  lastLoad = Date.now();
  const mine = (request += 1);
  try {
    const next = await get('/api/harnesses', { config });
    // An answer for a workflow that is no longer selected, or one a newer request replaced, is dropped.
    if (!root || mine !== request || config !== configPath()) return;
    if (!broken && JSON.stringify(next) === JSON.stringify(data)) return;
    broken = false;
    data = next;
    if (problemsFor !== config) {
      problemsFor = config;
      get('/api/problems', { config }).then((result) => {
        if (!root || config !== configPath()) return;
        problems = Array.isArray(result.problems) ? result.problems : [];
        draw();
      }).catch(() => {});
    }
    draw();
  } catch (error) {
    if (!root || mine !== request || config !== configPath()) return;
    broken = true;
    replace(root.body, note('bad', error.message));
  }
}

export async function render(container) {
  data = null;
  problems = null;
  problemsFor = null;
  const scopeSelect = h('select', { 'aria-label': 'Which harnesses to include', style: { width: 'auto' }, tip: 'Only the harnesses of this run, or every harness in the memory folder.',
    onchange: (event) => { scope = event.target.value; draw(); } },
  h('option', { value: 'run' }, 'This run'), h('option', { value: 'all' }, 'Everything in memory'));
  scopeSelect.value = scope;
  root = { body: h('div', { class: 'stack' }), scope: scopeSelect };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Scoreboard'),
      h('p', null, 'Every problem that has been evaluated against every harness, with the judge\'s verdict, the weighted tokens, the time and the peak memory. Select a mark to read the proof, the trajectory and the judge\'s calls.')),
    h('div', { class: 'row' }, scopeSelect,
      button({ label: 'Refresh', icon: 'refresh', tip: 'Read the evaluations from disk again.', onClick: () => load(true) }))),
    root.body);
  draw();
  await load(true);
}

export function update(topic) {
  if (!root) return;
  if (topic === 'config') {
    // Nothing of the previous workflow stays on screen while the new one loads.
    data = null;
    problems = null;
    problemsFor = null;
    draw();
    load(true);
  } else if (topic === 'state') load(false);
}

export function dispose() {
  root = null;
}
