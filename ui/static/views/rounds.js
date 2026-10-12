// Rounds: every problem in every round of the search, side by side (the run index, rounds/index.json, and the live
// cells of the round that runs). A cell shows the problem's category, weighted tokens and time in that round; a click
// opens that evaluation (verdict, proof, judge-fixed proof, trajectory and calls). Compare puts two rounds of one
// problem next to each other: the "same problem, different rounds" comparison the proposer is asked to make.

import { get } from '../api.js';
import { h, button, badge, note, replace, fmt, emptyState, spinner, preserve, openDialog, kv, reportError } from '../ui.js';
import { document_ } from '../text.js';
import { store, configPath, isLive, navigate, folderName, handoverOf } from '../store.js';
import { openEvaluation, verdict, glyph, legend } from './drawers.js';
import { openTokens, openProposerTokens } from './tokens.js';

let root = null;
let data = null;        // /api/rounds: index.json and the live cells of the running round
let problems = null;    // /api/problems: each problem's first line and its reference answers, for the rows
let onlyDiffer = false; // show only the problems whose category is not the same in every round
let comparing = false;  // a click picks a cell for the side-by-side comparison instead of opening it
let picked = null;      // the first cell picked: { id, round, folder }
let table = null;       // which for_each step's table is shown (the first one by default)
let lastLoad = 0;
let request = 0;

// How a cell that has no category yet reads: [class, glyph, words], by its state. The first row is what the live cells of
// the running round say; the last two are what the run index says of a problem whose round ended without scoring it.
const LIVE = {
  queued: ['wait', '·', 'queued'], starting: ['run', '…', 'starting'], solving: ['run', '…', 'solving'], judging: ['run', '…', 'judging'],
  failed: ['fail', '!', 'could not finish'], paused: ['pause', '‖', 'paused'], interrupted: ['wait', '‖', 'interrupted'],
  'could not finish': ['fail', '!', 'could not finish'], 'not finished': ['wait', '·', 'not finished'],
};

const absolute = (folder) => (folder && data && data.rounds_folder && !String(folder).startsWith('/') ? `${data.rounds_folder}/${folder}` : folder);

// A figure of a cell, by its column name: the category as it is, the rest as fmt.figure writes it.
const figure = (column, value) => (column === 'category' && value !== null && value !== undefined ? String(value) : fmt.figure(column, value));

// The rounds the table has columns for: those of the index, and the one that runs now.
function roundNumbers() {
  const numbers = new Set((data.rounds || []).map((entry) => entry.round));
  if (data.live && data.live.round) numbers.add(data.live.round);
  return [...numbers].sort((a, b) => a - b);
}

function tableName() {
  const names = Object.keys(data.tables || {});
  if (table && names.includes(table)) return table;
  return names[0] || (data.live && data.live.step) || null;
}

// Every problem any round evaluated, by id.
function itemIds(cells) {
  const ids = new Set(Object.keys(cells));
  if (data.live && data.live.items) Object.keys(data.live.items).forEach((id) => ids.add(id));
  return [...ids].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));
}

// The problem a row is a run of: the base its cells carry (repeat() runs one problem several times, as items
// <problem>-<tag><n>: workflow.v3.yaml's k runs of each problem), else the row's id. One row per run; the problem folder's
// statement and answers, the Problems page's "In the rounds" and the count of problems go by the problem.
function problemOf(cells, id) {
  const live = data.live && data.live.items ? data.live.items[id] : null;
  const found = [...Object.values(cells[id] || {}), live].find((cell) => cell && cell.base);
  return found ? String(found.base) : id;
}

// The cell of one problem in one round: { kind: 'done' | 'live' | 'none', ... }. The run index holds the finished ones; a
// problem it lists without a category ("could not finish", "not finished") reads like a live one.
function cellOf(cells, id, round) {
  const indexed = (cells[id] || {})[String(round)];
  if (indexed && !indexed.state) return { kind: 'done', ...indexed };
  const live = data.live && data.live.round === round ? (data.live.items || {})[id] : null;
  if (live) return live.category ? { kind: 'done', ...live } : { kind: 'live', ...live };
  return indexed ? { kind: 'live', ...indexed } : { kind: 'none' };
}

function headCell(round, cells) {
  const entry = (data.rounds || []).find((item) => item.round === round) || { round, steps: {}, summary: {} };
  const summary = Object.values(entry.summary || {})[0] || null;
  const live = data.live && data.live.round === round ? Object.values(data.live.items || {}) : null;
  const handover = handoverOf();
  const seed = Boolean(entry.steps && entry.steps.use_seed);
  const scored = live ? live.filter((cell) => cell.category || cell.state === 'scored').length : 0;
  return h('th', { class: 'round-head' + (round === Number(store.route.params.round) ? ' focus' : ''), scope: 'col' },
    h('div', { class: 'row', style: { gap: '6px' } }, h('strong', null, `round ${round}`), seed ? h('span', { class: 'muted' }, '· seed') : null,
      handover && round === handover.round ? h('span', { tip: 'The harness of this round is the one the workflow\'s rule chose to hand over.' }, badge('★ handover', 'good')) : null,
      live ? badge('running', 'accent live') : null),
    summary && summary.problems !== undefined
      ? h('div', { class: 'tiny muted' }, `${summary.solved}/${summary.problems} · ${fmt.compact(summary.tokens_weighted)} · ${fmt.seconds(summary.seconds)}`)
      : live ? h('div', { class: 'tiny muted' }, `${scored} of ${live.length} scored`) : null,
    h('div', { class: 'row', style: { gap: '2px' } },
      entry.steps && entry.steps.harness ? button({ label: 'harness', icon: 'harness', small: true, kind: 'ghost', tip: `Open round ${round}'s harness: its files, its rationale and where it came from.`,
        onClick: () => navigate('harnesses', { round }) }) : null,
      button({ label: 'tokens', icon: 'ledger', small: true, kind: 'ghost', tip: `Round ${round}'s tokens: by role (proposer, base model, judge), by problem and over time, and every call.`,
        onClick: () => roundTokens(round, cells) })));
}

// One round's tokens in a drawer: its proposal (none in a round that copied the seed), its base model and judge calls,
// a table by problem whose rows open that problem on its Tokens tab.
function roundTokens(round, cells) {
  openTokens({
    title: `Round ${round}: tokens`,
    scope: { round },
    byProblem: true,
    empty: `No model call of round ${round} is recorded yet.`,
    problemInfo: (id) => {
      if (!data) return {};  // The page is being read again: the categories come with it.
      // The newest reading of the run index (the page polls it while the run is live).
      const now = ((data.tables || {})[tableName()] || {}).items;
      const cell = cellOf(now || cells, id, round);
      const words = cell.kind === 'done' ? (cell.category ? verdict({ state: 'scored', category: cell.category }).label : 'done')
        : cell.kind === 'live' ? (LIVE[cell.state] || [null, null, cell.state || ''])[2] : '';
      return { category: words, folder: absolute(cell.folder) };
    },
    openProblem: (id, folder) => openEvaluation(folder, { tab: 'tokens' }),
  });
}

function bodyCell(cells, id, round, firstSha) {
  const cell = cellOf(cells, id, round);
  const columns = ((data.tables || {})[tableName()] || {}).columns || ['category', 'tokens_weighted', 'seconds'];
  if (cell.kind === 'none') {
    // A round whose Propose is done but whose evaluation has not begun has no cells yet: that is not "not in the round".
    const entry = (data.rounds || []).find((item) => item.round === round);
    const waiting = Boolean(entry) && !(entry.steps && entry.steps[tableName()]);
    return h('td', { class: 'muted center', tip: waiting ? `Round ${round}'s ${tableName()} has not run yet.` : `${id} was not in round ${round}.` }, waiting ? '·' : '-');
  }
  const changedText = cell.text_changed || (cell.sha256 && firstSha && cell.sha256 !== firstSha);
  const warned = Number(cell.warnings) > 0;
  const chosen = picked && picked.id === id && picked.round === round;
  let top;
  let sub;
  if (cell.kind === 'done') {
    const view = verdict({ state: 'scored', category: cell.category });
    top = [glyph(view), h('span', null, cell.category ? view.label : 'done')];
    sub = columns.filter((column) => column !== 'category').map((column) => figure(column, cell[column])).join(' · ');
  } else {
    const [cls, mark, words] = LIVE[cell.state] || ['wait', '·', cell.state || 'queued'];
    top = [glyph({ cls, glyph: mark }), h('span', null, words)];
    sub = [cell.state === 'solving' && Number(cell.active_seconds) ? fmt.seconds(cell.active_seconds) : '', cell.calls ? `${cell.calls} call${cell.calls === 1 ? '' : 's'}` : '', cell.activity || ''].filter(Boolean).join(' · ');
  }
  const open = Boolean(cell.folder);
  return h('td', null, h('button', { type: 'button', class: 'cell' + (cell.kind === 'done' ? ` s-${verdict({ state: 'scored', category: cell.category }).cls}` : ` s-${(LIVE[cell.state] || ['wait'])[0]}`) + (chosen ? ' picked' : ''),
    'aria-disabled': open ? null : 'true', 'data-focus': `cell-${round}-${id}`,
    tip: !open ? 'Not started yet.' : comparing ? `Pick round ${round} of ${id} for the comparison.` : `Open ${id} in round ${round}: verdict, proof, judge-fixed proof, the trajectory and every call.`,
    onclick: () => { if (open) pick(id, round, absolute(cell.folder)); } },
  h('span', { class: 'cell-top' }, top, warned ? h('span', { class: 'warn-mark', tip: 'Its records hold warnings: the Overview\'s Warnings card lists them.' }, '⚠') : null),
  h('small', null, sub || ' '),
  changedText ? h('small', { class: 'changed', tip: 'The statement\'s file is not the same as in the first round that had this problem (its sha256 differs).' }, '(text changed)') : null));
}

function pick(id, round, folder) {
  if (!comparing) {
    openEvaluation(folder);
    return;
  }
  if (picked && picked.id === id && picked.round !== round) {
    const first = picked;
    picked = null;
    draw();
    compare(id, first, { id, round, folder });
    return;
  }
  picked = { id, round, folder };
  draw();
}

// One side of the comparison: one round's evaluation of the problem.
async function side(entry) {
  const holder = h('div', { class: 'stack' }, spinner(`Loading round ${entry.round}`));
  try {
    const detail = await get('/api/evaluation', { config: configPath(), dir: entry.folder });
    const result = detail.result || {};
    const judged = detail.verdict || {};
    const view = result.category ? verdict({ state: 'scored', category: result.category }) : null;
    replace(holder,
      h('div', { class: 'row' }, h('h3', null, `Round ${entry.round}`), view ? [glyph(view), h('strong', null, view.label)] : badge('not scored yet', 'warn')),
      kv([['Weighted tokens', detail.tokens ? fmt.compact(detail.tokens.weighted) : null], ['Time', result.seconds !== undefined ? fmt.seconds(result.seconds) : null],
        ['Calls', result.calls], ['Verdict', judged.verdict], ['Edits', judged.edits]]),
      judged.bugs ? h('div', null, h('strong', { class: 'small' }, 'Bugs the judge reported'), h('p', { class: 'small', style: { whiteSpace: 'pre-wrap' } }, judged.bugs)) : null,
      detail.solution ? document_(detail.solution, { label: 'solution.md', name: `round-${entry.round}-solution.md` })
        : detail.draft ? document_(detail.draft, { label: `draft.md: the ANSWER.md the run left${detail.verdict ? ', which was judged' : ''}`, name: `round-${entry.round}-draft.md` })
          : note('info', 'No proof was returned.'),
      detail.fixed_proof ? h('details', null, h('summary', null, 'The judge\'s fixed proof'), document_(detail.fixed_proof, { label: 'judge-fixed-proof.md' })) : null,
      button({ label: 'Open the whole evaluation', icon: 'open', small: true, tip: 'Open this evaluation in full: the trajectory and every call.', onClick: () => openEvaluation(entry.folder) }));
  } catch (error) {
    replace(holder, note('bad', error.message));
  }
  return holder;
}

async function compare(id, first, second) {
  const [a, b] = first.round < second.round ? [first, second] : [second, first];
  const body = h('div', { class: 'compare' }, spinner('Loading both rounds'));
  const panel = openDialog({ title: `${id}: round ${a.round} and round ${b.round}`, body,
    actions: [{ label: 'Close', tip: 'Close the comparison.', value: null }] });
  panel.dialog.classList.add('wide');
  const [left, right] = await Promise.all([side(a), side(b)]);
  replace(body, left, right);
  return panel.closed;
}

// How many problems the rows are runs of, and how many runs when that is not as many: "6 problems (20 runs)".
function problemCount(cells, ids) {
  const count = new Set(ids.map((id) => problemOf(cells, id))).size;
  const words = `${count} problem${count === 1 ? '' : 's'}`;
  return count === ids.length ? words : `${words} (${ids.length} run${ids.length === 1 ? '' : 's'})`;
}

// The problem folder's row of a problem (/api/problems): its statement and its reference answers.
function problemInfo(problem) {
  const rows = (problems && problems.problems) || [];
  return rows.find((row) => row.id === problem) || null;
}

function draw() {
  if (!root) return;
  if (!data) return;
  if (!data.exists && !(data.rounds || []).length) {
    replace(root.body, emptyState('No rounds yet', 'The table fills in as the search evaluates: one row per problem, one column per round.'));
    return;
  }
  const name = tableName();
  const cells = (((data.tables || {})[name] || {}).items) || {};
  const rounds = roundNumbers();
  let ids = itemIds(cells);
  if (onlyDiffer) {
    ids = ids.filter((id) => {
      const seen = new Set(rounds.map((round) => cellOf(cells, id, round)).filter((cell) => cell.kind === 'done').map((cell) => cell.category));
      return seen.size > 1;
    });
  }
  // The item asked for (a warning's), or every run of the problem asked for (the Problems page's "In the rounds").
  const focusItem = store.route.params.item || '';
  const rows = ids.map((id) => {
    const problem = problemOf(cells, id);
    const info = problemInfo(problem);
    const firstRound = rounds.find((round) => (cells[id] || {})[String(round)]);
    const firstSha = firstRound ? cells[id][String(firstRound)].sha256 : null;
    return h('tr', { class: focusItem && (id === focusItem || problem === focusItem) ? 'selected' : '' },
      h('th', { scope: 'row', class: 'item', tip: info ? fmt.short(info.statement || info.first_line || '', 400) : null },
        h('span', { class: 'mono small' }, id),
        info && (info.answers || []).length ? [' ', h('span', { class: 'badge info', tip: `A reference answer exists: answers/${info.answers.join(', answers/')} (only the proposer reads it).` }, 'ans')] : null),
      rounds.map((round) => bodyCell(cells, id, round, firstSha)));
  });
  const tables = Object.keys(data.tables || {});
  preserve(root.body, () => replace(root.body,
    h('div', { class: 'spread' },
      h('div', { class: 'row' },
        tables.length > 1 ? h('select', { 'aria-label': 'Which table', onchange: (event) => { table = event.target.value; draw(); } },
          tables.map((item) => h('option', { value: item, selected: item === name }, item))) : null,
        h('label', { class: 'switch', tip: 'Show only the problems whose category is not the same in every round that had them.' },
          h('input', { type: 'checkbox', checked: onlyDiffer, onchange: (event) => { onlyDiffer = event.target.checked; draw(); } }), h('span', null, 'only problems that differ')),
        h('label', { class: 'switch', tip: 'Pick two rounds of one problem to see their evaluations side by side.' },
          h('input', { type: 'checkbox', checked: comparing, id: 'compareRounds', onchange: (event) => { comparing = event.target.checked; picked = null; draw(); } }), h('span', null, 'compare two rounds')),
        button({ label: 'Proposer tokens', icon: 'ledger', small: true, tip: 'The proposer\'s tokens in every round: one bar per round, by kind of token, over time, and every call.',
          onClick: () => openProposerTokens() })),
      h('span', { class: 'small muted' }, `${problemCount(cells, ids)} · ${rounds.length} round${rounds.length === 1 ? '' : 's'} · ${name ? `step ${name}` : ''}`)),
    comparing ? note('info', picked ? `Round ${picked.round} of ${picked.id} is picked: pick another round of the same problem.` : 'Pick a cell, then another round of the same problem.') : null,
    h('div', { class: 'table-wrap rounds-table', 'data-keep': 'rounds-table' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', { scope: 'col' }, 'problem'), rounds.map((round) => headCell(round, cells)))),
      h('tbody', null, rows.length ? rows : h('tr', null, h('td', { colspan: String(rounds.length + 1), class: 'muted' }, onlyDiffer ? 'Every problem has the same category in every round.' : 'No problem yet.'))))),
    h('details', null, h('summary', { class: 'small' }, 'Legend'),
      legend(['run', '…', 'running (solving or judging)'], ['wait', '·', 'queued'], ['fail', '!', 'could not finish (Continue runs it again)'], ['pause', '‖', 'paused mid-way']),
      h('p', { class: 'small muted' }, '- the round did not have the problem; · the round\'s evaluation has not run yet; ⚠ its records hold warnings; (text changed) its statement file differs from the first round\'s; ans a reference answer exists.')),
    h('p', { class: 'tiny muted' }, `Read from ${data.rounds_folder ? `${folderName(data.records)}/rounds/index.json` : 'the run index'}${data.written ? `, written ${fmt.time(fmt.epoch(data.written))}` : ''}${data.live ? ', and the live cells of the round that runs' : ''}.`)));
}

async function load(force) {
  const config = configPath();
  if (!root || !config || (!force && Date.now() - lastLoad < (isLive() ? 4000 : 60000))) return;
  lastLoad = Date.now();
  const mine = (request += 1);
  try {
    const [rounds, listed] = await Promise.all([get('/api/rounds', { config }), problems ? Promise.resolve(problems) : get('/api/problems', { config }).catch(() => null)]);
    if (!root || mine !== request || config !== configPath()) return;
    data = rounds;
    problems = listed;
    draw();
  } catch (error) {
    if (!root || mine !== request) return;
    replace(root.body, note('bad', error.message, h('div', { class: 'row' },
      button({ label: 'Try again', icon: 'refresh', small: true, tip: 'Read the run index again.', onClick: () => load(true).catch(reportError) }))));
  }
}

export async function render(container) {
  data = null;
  problems = null;
  picked = null;
  lastLoad = 0;
  root = { body: h('div', { class: 'stack' }) };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Rounds'),
      h('p', null, 'Every problem in every round: its category, weighted tokens and time. Problems change between runs, so what counts is the same problem across this run\'s rounds. A click opens that evaluation; "compare two rounds" puts two of them side by side.'))),
    root.body);
  replace(root.body, spinner('Reading the run index'));
  await load(true);
}

export function update(topic) {
  if (!root) return;
  if (topic === 'config') {
    data = null;
    problems = null;
    picked = null;
    replace(root.body, spinner('Reading the run index'));
    load(true);
  } else if (topic === 'state') {
    load(false);
  }
}

export function dispose() {
  root = null;
}
