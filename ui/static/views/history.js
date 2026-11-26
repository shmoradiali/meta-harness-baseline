// History: every run of the runs folder (the folder that holds folders.run), newest first: its name (the current one is
// marked), its state, when it was created and last active, its rounds and what each solved (its expected performance and
// cost, when its workflow's summary gives them, or a program's speedup and correct rate: figures.js). View shows its run index
// (rounds/index.md, or a summary of rounds.json for a run of the old format). Delete moves its folder to
// archive/deleted-runs/<name>-<time>/, where nothing is erased: the only way a run leaves the runs folder. A cancelled run
// stays here like any other.

import { get, post } from '../api.js';
import { h, button, badge, note, replace, fmt, emptyState, spinner, reportError, toast, openDialog, named, preserve } from '../ui.js';
import { document_ } from '../text.js';
import { configPath, refreshState, refreshPlan, roundsPlanned, runOf, runPhase, isLive, placeOf, runsFolderOf } from '../store.js';
import { expectedText, percentText, usd, isProgram, speedupText, secondsText } from '../figures.js';

let root = null;   // the page's parts while it is shown
let data = null;   // the last /api/runs answer: { parent, current, runs }
let seen = '';     // the current run as it stood when the list was read: when it changes, the list is read again
let request = 0;   // the newest request: an older answer that arrives later is dropped

// Each state of a run: its words, the colour of its badge, and what it means.
const STATES = {
  running: ['running', 'accent live', 'A run.py works in its folder now.'],
  paused: ['paused', 'info', 'Paused: Continue goes on with it while folders.run names it.'],
  blocked: ['blocked', 'bad', 'Paused because a step could not run: fix it, then Continue runs that step again.'],
  interrupted: ['interrupted', 'warn', 'Paused by a usage limit, a sign-out, an outage or a stop: Continue resumes it.'],
  stopped: ['stopped', 'bad', 'now.json says running, but no run.py works on it (the process was killed): Continue goes on from the records.'],
  finished: ['finished', 'good', 'All its rounds are done.'],
  cancelled: ['cancelled', '', 'Cancelled (cancelled.json): it is kept as it is, and the web UI does not continue it (Start begins a new run under a new name).'],
  old: ['old format', '', 'A run of the old format: run.py cannot continue it. View shows its rounds, and the run it was imported as, if there is one.'],
};

const stateOf = (run) => STATES[run.state] || [String(run.state || 'unknown'), '', ''];
const count = (value) => (value === null || value === undefined ? '-' : String(value));

// The state a cancelled run was in when it was cancelled, from its now.json (as the server words a state): shown next to
// "cancelled", so that a run that had finished all its rounds is not taken for one left half-way.
function ownState(run) {
  if (run.format !== 2) return 'old';
  const now = run.now || {};
  if (now.state === 'finished') return 'finished';
  if (now.state === 'running') return 'stopped';
  return now.reason === 'blocked' || now.reason === 'interrupted' ? now.reason : 'paused';
}

// Why Delete cannot be pressed now ('' when it can): a run.py works in the run's folder, or a search on the current run is
// starting (its run.py has not taken the folder's lock yet).
const busyWords = (run) => (run.state === 'running' || (run.current && isLive()) ? 'A run.py works in this folder: pause it first.' : '');

// Where the current run stands: a change (it paused, finished, was cancelled, another folder is current, a new run's now.json
// appeared) reads the list again.
const where = () => {
  const run = runOf() || {};
  return [configPath(), runPhase(), run.folder, run.after_round, run.exists, (run.now || {}).state].join('|');
};

// The rounds done, and the rounds planned when they are known: a finished run's now.json says, and so does the workflow file
// for the current run.
function roundsText(run) {
  const variables = (run.now && run.now.variables) || {};
  const planned = Number(variables.rounds) || (run.current && run.format === 2 ? roundsPlanned() : 0);
  const done = run.after_round;
  if (done === null || done === undefined) return (run.rounds || []).length ? String(run.rounds.length) : '-';
  return planned ? `${done} of ${planned}` : String(done);
}

// Whether a round's figures (the server's FIGURES of its summary) give its expected performance, or a program's figures.
const expected = (entry) => Number.isFinite(entry.expected_performance) || isProgram(entry);

// "R1 10/20 · R2 12/20": what each round solved; a round whose figures give its expected performance shows it, with its
// expected cost per problem: "R1 87.0% (<cost>)"; a program's round its speedup and its correct rate: "R2 1.12× (100.0%)",
// round 1 (the base of the speedups) its geometric-mean time and correct rate ("R1 6.55 s (100.0%)"), or its correct rate
// alone when its summary has no geomean_seconds.
function solvedText(run) {
  // (a round without a speedup but with its geometric-mean time, as a round 1: "R1 6.55 s (100.0%)")
  const lead = (entry) => (Number.isFinite(entry.speedup) ? speedupText(entry.speedup)
    : Number.isFinite(entry.geomean_seconds) ? secondsText(entry.geomean_seconds) : '');
  const words = (entry) => (isProgram(entry)
    ? [lead(entry), Number.isFinite(entry.correct_rate)
      ? (lead(entry) ? `(${percentText(entry.correct_rate)})` : `${percentText(entry.correct_rate)} correct`) : ''].filter(Boolean).join(' ') || '-'
    : expected(entry)
      ? [percentText(entry.expected_performance), Number.isFinite(entry.expected_cost_usd) ? `(${usd(entry.expected_cost_usd)})` : ''].filter(Boolean).join(' ')
      : `${count(entry.solved)}/${count(entry.problems)}`);
  return (run.rounds || []).map((entry) => `R${entry.round} ${words(entry)}`).join(' · ') || '-';
}

// Those rounds' expected performance and cost in full, with the cost against round 1's (a program's round: its figures, the
// speedup over round 1, "seed" when round 1 copied the seed), for the cell's tooltip; null when no round gives them.
function expectedTip(run) {
  const rounds = run.rounds || [];
  const first = rounds.find((entry) => entry.round === 1);
  const name = first && first.seed ? 'seed' : 'round 1';
  return rounds.filter(expected).map((entry) => `Round ${entry.round}: ${expectedText(entry, entry.round === 1 ? null : first, name)}.`).join(' ') || null;
}

// The instances (problems) of its latest round.
function problemsText(run) {
  const rounds = run.rounds || [];
  return rounds.length ? count(rounds[rounds.length - 1].problems) : '-';
}

function row(run) {
  const [words, kind, meaning] = stateOf(run);
  const cancelled = run.cancelled ? fmt.epoch(run.cancelled.at) : null;
  const own = run.state === 'cancelled' ? stateOf({ state: ownState(run) }) : null;
  return h('tr', { class: run.current ? 'selected' : null },
    h('td', null, h('div', { class: 'row', style: { gap: '6px' } }, h('strong', { class: 'mono' }, run.name),
      run.current ? h('span', { tip: 'The current run: folders.run names its folder, and Start, Continue and the other pages act on it.' }, badge('current', 'accent')) : null)),
    h('td', null, h('div', { class: 'row', style: { gap: '4px', flexWrap: 'nowrap' } },
      h('span', { tip: meaning + (cancelled ? ` Cancelled at ${fmt.full(cancelled)}.` : '') }, badge(words, kind)),
      own ? h('span', { tip: `Its state when it was cancelled: ${own[0]}.` }, badge(own[0], own[1])) : null)),
    h('td', { class: 'nowrap small' }, fmt.time(fmt.epoch(run.created))),
    h('td', { class: 'nowrap small' }, fmt.time(fmt.epoch(run.last))),
    h('td', { class: 'num' }, roundsText(run)),
    h('td', { class: 'small', tip: expectedTip(run) }, solvedText(run)),
    h('td', { class: 'num' }, problemsText(run)),
    h('td', null, h('div', { class: 'row', style: { gap: '6px', flexWrap: 'nowrap' } },
      named(`view-${run.name}`, button({ label: 'View', icon: 'eye', small: true,
        tip: `Show ${run.name}'s run index: every instance in every round.`, onClick: () => viewRun(run) })),
      named(`delete-${run.name}`, button({ label: 'Delete', icon: 'trash', small: true, kind: 'danger', disabled: busyWords(run) || false,
        tip: `Move ${run.name}'s folder to archive/deleted-runs/ (nothing is erased). You confirm first.`, onClick: () => deleteRun(run) })))));
}

function table(runs) {
  const scored = runs.some((run) => (run.rounds || []).some(expected));
  const columns = ['Run', 'State', 'Created', 'Last activity', 'Rounds', scored ? 'Per round' : 'Solved per round', 'Instances', ''];
  return h('div', { class: 'table-wrap', 'data-keep': 'history' }, h('table', { class: 'dense' },
    h('thead', null, h('tr', null, columns.map((name) => h('th', { class: name === 'Rounds' || name === 'Instances' ? 'num' : null }, name)))),
    h('tbody', null, runs.map(row))));
}

function draw() {
  if (!root || !data) return;
  const runs = Array.isArray(data.runs) ? data.runs : [];
  const parent = placeOf(data.parent) || 'the runs folder';
  preserve(root.body, () => replace(root.body,
    h('p', { class: 'small muted' }, data.parent ? `In ${parent}/, newest first.` : 'Newest first.'),
    // folders.run names a folder that holds no run (yet, or no more after its Delete).
    data.current && !runs.some((run) => run.current)
      ? note('info', h('strong', null, `folders.run names ${placeOf(data.current)}, which holds no run: `), 'Start search begins one there, or under another name you give.') : null,
    runs.length ? table(runs)
      : emptyState(`No runs yet in ${parent}.`, 'A run appears here once Start search has begun it: each run keeps its records in a folder of its own.')));
}

async function load() {
  const config = configPath();
  if (!root) return;
  if (!config) {
    replace(root.body, note('info', 'Pick a workflow file at the top: the folder that holds its folders.run is the runs folder shown here.'));
    return;
  }
  const mine = (request += 1);
  seen = where();
  try {
    const answer = await get('/api/runs', { config });
    if (!root || mine !== request || config !== configPath()) return;
    data = answer || {};
    draw();
  } catch (error) {
    if (root && mine === request) replace(root.body, note('bad', error.message || String(error)));
  }
}

// ------------------------------------------------------------------ View and Delete
// View: the run's index, rendered (Source shows its exact text).
async function viewRun(run) {
  const holder = h('div', { class: 'stack' }, spinner('Reading the run index'));
  openDialog({ title: run.name, subtitle: `${placeOf(run.folder)} · ${stateOf(run)[0]}`, drawer: true, body: holder });
  try {
    const answer = await get('/api/runs/view', { config: configPath(), name: run.name });
    const old = answer.format === 1;
    replace(holder, answer.markdown
      ? document_(answer.markdown, { label: old ? 'a summary of rounds.json (old format)' : 'rounds/index.md', name: `${run.name}-index.md` })
      : note('info', old ? 'Its rounds.json holds no round.' : 'No run index yet: run.py writes rounds/index.md after every step.'));
  } catch (error) {
    replace(holder, note('bad', error.message || String(error)));
  }
}

// Delete: the run's folder moves to archive/deleted-runs/<name>-<time>/ (the server writes deleted.json there); nothing is
// erased. Not while a run.py works in it: the server holds the folder's lock during the move.
async function deleteRun(run) {
  if (busyWords(run)) { toast(busyWords(run), 'bad'); return; }
  const runsFolder = placeOf(runsFolderOf(run.folder)) || 'the runs folder';
  const choice = await openDialog({
    title: `Delete the run ${run.name}?`,
    body: h('div', { class: 'stack' },
      note('warn', h('strong', null, `Its folder moves to archive/deleted-runs/${run.name}-<date and time>/. `),
        `Nothing is erased, but the run leaves ${runsFolder}/ and this page.`),
      run.current ? h('p', null, h('strong', null, 'It is the current run (folders.run names it): '), 'the next Start begins a new run.') : null,
      h('p', { class: 'small muted' }, `${placeOf(run.folder)}, ${stateOf(run)[0]}${run.after_round ? `, after round ${run.after_round}` : ''}.`)),
    actions: [
      { label: 'Keep the run', tip: 'Close this dialog without changing anything.', value: null },
      { label: 'Delete run', kind: 'danger', icon: 'trash', value: 'go', tip: `Move ${placeOf(run.folder)} to archive/deleted-runs/ (nothing is erased).` },
    ],
  }).closed;
  if (choice !== 'go') return;
  try {
    const answer = await post('/api/run/delete', { config: configPath(), name: run.name });
    toast(`${run.name} was moved to ${placeOf(answer.moved_to)}.${answer.was_current ? ' The next Start begins a new run.' : ''}`);
  } catch (error) {
    reportError(error);
  }
  // The current run may be gone: the header and the Overview follow, and the list is read again.
  await refreshState().catch(() => {});
  refreshPlan().catch(() => {});
  await load();
}

// ------------------------------------------------------------------ page
export async function render(container) {
  data = null;
  root = { body: h('div', { class: 'stack' }) };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'History'),
      h('p', null, 'Every run of the runs folder (the folder that holds folders.run), newest first. Each run keeps its records in a folder of its own, '
        + 'and a cancelled run stays here. Delete moves a run\'s folder to archive/deleted-runs/: nothing is erased.')),
    named('refresh', button({ label: 'Refresh', icon: 'refresh', tip: 'Read the runs folder again.', onClick: () => load() }))),
    root.body);
  replace(root.body, spinner('Reading the runs folder'));
  await load();
}

export function update(topic) {
  if (!root) return;
  if (topic === 'config') {
    replace(root.body, spinner('Reading the runs folder'));
    load();
  } else if (topic === 'state' && where() !== seen) {
    load();
  }
}

export function dispose() {
  root = null;
  data = null;
}
