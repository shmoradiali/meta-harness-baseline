// Harnesses: the harness every round evaluated (rounds/NN/harness/, the frozen copy), where it came from (harness.json:
// the seed folder or the proposer's src/, and the sha256 of each file), the proposer's rationale.md, the proposal's
// calls, and what it changed against any other round's harness. Read from the records with the generic file
// endpoints; the comparison is worked out in the page. In the code search a round evaluates a program instead (the same
// folder: build.sh and its sources, in folders of their own too): the page calls it the round's program, gives its figures
// (figures.js) and its build (the build step's marker: its status, time and the end of build.log).

import { get } from '../api.js';
import { h, button, badge, note, replace, fmt, tabs, kv, emptyState, spinner, preserve } from '../ui.js';
import { codeBlock, document_, languageOf } from '../text.js';
import { configPath, isLive, navigate, runOf, folderName, handoverOf, outline } from '../store.js';
import { openCall } from './drawers.js';
import { callName, sessionMark, viewButton } from './call.js';
import { tokenPanel, proposerBlock } from './tokens.js';
import {
  performanceText, costText, ratioText, firstName, percentText, usd, EXPECTED_TIP, isProgram, programText, programParts, runsText, secondsText,
  figuresTip,
} from '../figures.js';

const TABS = ['code', 'rationale', 'diff', 'proposal', 'source'];

let root = null;
let index = null;      // /api/rounds: which rounds have a harness, and their figures
let selected = null;   // the round on screen
let detail = null;     // that round's harness: { round, folder, files: [{name, size, text}], marker, rationale, calls }
let cache = new Map(); // round -> its detail, for the comparison
let tab = 'code';
let file = 'harness.py';
let against = null;    // the round the Changes tab compares with
let lastLoad = 0;
// The Proposal tab's tokens of the round's proposer, while that tab is shown: { round, panel, marks (call name -> the call it
// resumed, in words), box (the call buttons) }.
let proposerTokens = null;

function stopTokens() {
  if (proposerTokens) proposerTokens.panel.stop();
  proposerTokens = null;
}

const two = (round) => String(round).padStart(2, '0');

// The folder of a step of a round, absolute (index.json writes them relative to the rounds folder).
function folderOf(entry, step) {
  const relative = entry && entry.steps ? entry.steps[step] : null;
  if (!relative || !index) return null;
  return String(relative).startsWith('/') ? relative : `${index.rounds_folder}/${relative}`;
}

async function listing(folder) {
  const plain = (path) => String(path).replace(/[\\/]+$/, '');
  try {
    const data = await get('/api/fs', { dir: folder });
    // A folder that is not there yet is answered with its parent: then it holds nothing.
    return plain(data.dir) === plain(folder) ? data.entries : [];
  } catch (error) {
    return [];
  }
}

async function readText(path) {
  try {
    return (await get('/api/file', { path })).text;
  } catch (error) {
    return null;
  }
}

// The files of a frozen folder, those in its folders too ("lib/graph.h"), at most 200 of them and three folders deep:
// [{name, size}]. A program's sources may sit in folders of their own; a harness's are at the top.
async function filesOf(folder, prefix = '', depth = 0, found = []) {
  for (const item of await listing(prefix ? `${folder}/${prefix}` : folder)) {
    const name = prefix ? `${prefix}/${item.name}` : item.name;
    if (item.dir) {
      if (depth < 3 && found.length < 200 && item.name !== '__pycache__') await filesOf(folder, name, depth + 1, found);
    } else if (found.length < 200) found.push({ name, size: item.size });
  }
  return found;
}

// A JSON file of the records, or null.
async function readJson(path) {
  const raw = await readText(path);
  try { return raw ? JSON.parse(raw) : null; } catch (error) { return null; }
}

// The round's build, when its flow builds what it evaluates (a step of kind build: the code search builds the round's
// program once): {step, folder, marker, outputs, result, log} from the step's marker (its outputs: status, seconds, error and
// the end of build.log), its newest try (build-NNN/result.json) and that try's build.log (its path); null without one.
async function readBuild(entry) {
  const shape = outline();
  const named = ((shape && shape.steps) || []).filter((step) => step.kind === 'build').map((step) => step.id);
  for (const step of named.length ? named : ['build']) {
    const folder = folderOf(entry, step);
    if (!folder) continue;
    const marker = await readJson(`${folder}.json`);
    const tries = (await listing(folder)).filter((item) => item.dir && /^build-\d+$/.test(item.name)).map((item) => item.name).sort();
    const last = tries.length ? `${folder}/${tries[tries.length - 1]}` : null;
    return { step, folder, marker, outputs: (marker && marker.outputs) || {}, result: last ? await readJson(`${last}/result.json`) : null, log: last ? `${last}/build.log` : null };
  }
  return null;
}

// Whether a round's frozen folder is a program (the code search's: build.sh and its sources), by its files or its figures;
// the page's words for it.
const programOf = (found, summary) => Boolean(found && found.files.some((item) => item.name === 'build.sh')) || isProgram(summary);
const summaryOf = (round) => Object.values((((index && index.rounds) || []).find((item) => item.round === round) || {}).summary || {})[0] || null;
const noun = () => (programOf(detail, summaryOf(selected)) ? 'program' : 'harness');

// Where the seed harness of a round came from: its Propose copied it (the marker use_seed.json says from where), or null.
async function seedFrom(folder) {
  if (!folder) return null;
  let marker = null;
  try { marker = JSON.parse((await readText(`${folder}.json`)) || 'null'); } catch (error) { marker = null; }
  return { folder, from: marker && marker.outputs ? marker.outputs.from : null };
}

// One round's harness, read from its records.
async function readHarness(entry) {
  if (cache.has(entry.round)) return cache.get(entry.round);
  const folder = folderOf(entry, 'harness') || `${index.rounds_folder}/${two(entry.round)}/harness`;
  const files = [];
  for (const item of await filesOf(folder)) {
    // (a file too large to read here is listed without its text)
    files.push({ name: item.name, size: item.size, text: item.size > 2000000 ? '' : (await readText(`${folder}/${item.name}`)) || '' });
  }
  // harness.py or build.sh first, then the files at the top, then those in folders, each by name.
  const rank = (name) => (name === 'harness.py' || name === 'build.sh' ? 0 : name.includes('/') ? 2 : 1);
  files.sort((a, b) => rank(a.name) - rank(b.name) || a.name.localeCompare(b.name));
  let marker = null;
  const raw = await readText(`${folder}.json`);
  try { marker = raw ? JSON.parse(raw) : null; } catch (error) { marker = null; }
  const proposal = folderOf(entry, 'proposal');
  const rationale = proposal ? await readText(`${proposal}/rationale.md`) : null;
  const calls = proposal ? (await listing(proposal)).filter((item) => item.dir && /^call-\d+$/.test(item.name)).map((item) => item.name) : [];
  const seed = await seedFrom(folderOf(entry, 'use_seed'));
  const build = await readBuild(entry);
  const found = { round: entry.round, folder, files, marker, rationale, calls, proposal, seed, build };
  cache.set(entry.round, found);
  return found;
}

// ------------------------------------------------------------------ the comparison, worked out here
// The changes from one text to another, line by line, as a unified diff with three lines of context. The common lines
// are found with the longest common subsequence of the two lists of lines; a pair too large to compare here gives null.
export function lineDiff(before, after, name) {
  const a = String(before).split('\n');
  const b = String(after).split('\n');
  if (a.length * b.length > 4000000) return null;
  const n = a.length;
  const m = b.length;
  const longest = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) longest[i][j] = a[i] === b[j] ? longest[i + 1][j + 1] + 1 : Math.max(longest[i + 1][j], longest[i][j + 1]);
  }
  const steps = [];  // [mark, line, line number before, line number after]
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) { steps.push([' ', a[i], i + 1, j + 1]); i += 1; j += 1; }
    else if (j >= m || (i < n && longest[i + 1][j] >= longest[i][j + 1])) { steps.push(['-', a[i], i + 1, j]); i += 1; }
    else { steps.push(['+', b[j], i, j + 1]); j += 1; }
  }
  const near = steps.map(() => false);
  steps.forEach((step, index) => {
    if (step[0] === ' ') return;
    for (let k = Math.max(0, index - 3); k <= Math.min(steps.length - 1, index + 3); k += 1) near[k] = true;
  });
  if (!near.some(Boolean)) return '';
  const lines = [`--- ${name} (before)`, `+++ ${name} (after)`];
  let k = 0;
  while (k < steps.length) {
    if (!near[k]) { k += 1; continue; }
    const start = k;
    while (k < steps.length && near[k]) k += 1;
    const hunk = steps.slice(start, k);
    const from = hunk.find((step) => step[0] !== '+');
    const to = hunk.find((step) => step[0] !== '-');
    lines.push(`@@ -${from ? from[2] : 0},${hunk.filter((step) => step[0] !== '+').length} +${to ? to[3] : 0},${hunk.filter((step) => step[0] !== '-').length} @@`);
    for (const step of hunk) lines.push(step[0] + step[1]);
  }
  return lines.join('\n');
}

function changesView(rounds) {
  const others = rounds.filter((entry) => entry.round !== selected && folderOf(entry, 'harness'));
  if (!others.length) return note('info', `There is no other round's ${noun()} to compare with yet.`);
  const base = against && others.some((entry) => entry.round === against) ? against
    : (others.filter((entry) => entry.round < selected).pop() || others[0]).round;
  const chooser = h('select', { 'aria-label': 'Compare against', style: { width: 'auto' }, dataset: { focus: 'against' },
    tip: `The round whose ${noun()} to compare with. The default is the round before.`,
    onchange: (event) => { against = Number(event.target.value); drawDetail(); } },
  others.map((entry) => h('option', { value: String(entry.round), selected: entry.round === base }, `round ${entry.round}`)));
  const holder = h('div', { class: 'stack' }, spinner('Comparing'));
  readHarness(others.find((entry) => entry.round === base)).then((other) => {
    if (!root || !detail) return;
    const names = [...new Set([...other.files.map((item) => item.name), ...detail.files.map((item) => item.name)])].sort();
    const blocks = [];
    const same = [];
    for (const name of names) {
      const was = other.files.find((item) => item.name === name);
      const now = detail.files.find((item) => item.name === name);
      const status = !was ? 'added' : !now ? 'removed' : was.text === now.text ? 'unchanged' : 'changed';
      if (status === 'unchanged') { same.push(name); continue; }
      const text = lineDiff(was ? was.text : '', now ? now.text : '', name);
      blocks.push(h('div', null,
        h('div', { class: 'row', style: { marginBottom: '6px' } }, h('strong', { class: 'mono' }, name), badge(status, status === 'added' ? 'good' : status === 'removed' ? 'bad' : 'warn')),
        text === null ? note('info', 'Too large to compare in the page; compare the two folders with a diff tool.') : codeBlock(text, { language: 'diff', label: `${name} diff`, name: `${name}.diff` })));
    }
    replace(holder, blocks.length ? blocks : note('info', `The two ${noun()}s are identical.`),
      same.length ? h('p', { class: 'small muted' }, 'Unchanged: ', same.join(', ')) : null);
  });
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, h('span', null, 'Changes from'), chooser, h('span', null, 'to ', h('strong', null, `round ${selected}`))), holder);
}

// Source files, shown as they are (not wrapped).
const SOURCE = /\.(py|c|cc|cpp|cxx|h|hh|hpp|hxx|sh|rs|go|java)$/i;

function codeView() {
  if (!detail.files.length) return note('info', `This round has no ${noun()} folder yet: it is frozen when the round's evaluation starts.`);
  const current = detail.files.find((item) => item.name === file) || detail.files[0];
  const block = codeBlock(current.text, { language: languageOf(current.name), label: current.name, name: current.name.split('/').pop(), wrap: !SOURCE.test(current.name) });
  block.querySelector('pre').dataset.keep = 'code-' + current.name;
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, detail.files.map((item) => {
      const element = button({ label: item.name, small: true, pressed: item.name === current.name, icon: 'file', tip: `Show ${item.name} (${fmt.bytes(item.size)}).`, onClick: () => { file = item.name; drawDetail(); } });
      element.dataset.focus = 'file-' + item.name;
      return element;
    })),
    block);
}

function sourceView() {
  const marker = detail.marker;
  if (!marker) return note('info', 'harness.json is not there yet: the copy is recorded once it is complete.');
  const outputs = marker.outputs || {};
  const files = Object.entries(outputs.files || {});
  return h('div', { class: 'stack' },
    kv([['Copied from', outputs.from ? h('span', { class: 'mono small' }, outputs.from) : null], ['Copy', outputs.folder ? h('span', { class: 'mono small' }, outputs.folder) : null],
      ['When', marker.ended ? fmt.full(fmt.epoch(marker.ended)) : null], ['Status', marker.status]]),
    files.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'File'), h('th', null, 'sha256 when it was frozen'))),
      h('tbody', null, files.map(([name, hash]) => h('tr', null, h('td', { class: 'mono small' }, name), h('td', { class: 'mono tiny' }, hash)))))) : null,
    h('p', { class: 'small muted' }, noun() === 'program' ? 'The round built this frozen copy once and ran what it built on every instance.'
      : 'Every problem of the round ran this frozen copy. If a file of it is changed later, run.py warns and goes on with the files as they are.'));
}

// One button per call of the proposal, with the call it resumed (or why it began a new session) once the token view knows.
function callButtons(shown) {
  return detail.calls.map((name) => {
    const mark = (shown && shown.marks[name]) || '';
    return button({ label: mark ? `${name} · ${mark}` : name, icon: 'ledger', small: true,
      tip: `Open ${name} of round ${selected}'s proposal: the exact prompt, every event of the session, its tokens and files.`,
      onClick: () => openCall(`run:${String(detail.proposal).replace(`${(runOf() || {}).folder || ''}/`, '')}/${name}`) });
  });
}

function proposalView() {
  if (detail.seed) {
    return note('info', h('strong', null, `No proposer session made this ${noun()}. `), `The round's first node copied the seed ${noun()}${detail.seed.from ? ` (${detail.seed.from})` : ''} into `,
      h('span', { class: 'mono small' }, detail.seed.folder), '; the harness step froze that copy.');
  }
  if (!detail.proposal) return note('info', 'No proposal is recorded for this round.');
  if (!proposerTokens || proposerTokens.round !== selected || !proposerTokens.panel.alive()) {
    stopTokens();
    const round = selected;
    proposerTokens = { round, marks: {}, box: null, panel: null };
    const shown = proposerTokens;
    // The calls of the token view name the call each one resumed: the buttons say it too.
    shown.panel = tokenPanel({ round, role: 'proposer' }, { empty: `No proposer call of round ${round} is recorded yet.`,
      onAnswer: (answer) => {
        shown.marks = Object.fromEntries(((answer && answer.calls) || []).map((call) => [callName(call.id), sessionMark(call)]));
        if (shown.box) replace(shown.box, callButtons(shown));
      } });
  }
  proposerTokens.box = h('div', { class: 'row' }, callButtons(proposerTokens));
  return h('div', { class: 'stack' },
    detail.calls.length ? proposerTokens.box : note('info', 'The proposal has no call folder yet.'),
    h('p', { class: 'small muted' }, 'Each call-NNN is one call of the proposer\'s CLI. A pause, a usage limit or an outage keeps the proposer\'s session and its working folder: '
      + 'the next call resumes that session where it stopped, and the calls below say which call each one resumed. A new session starts only when the old one is gone.'),
    h('p', { class: 'tiny muted mono' }, detail.proposal),
    proposerBlock(proposerTokens.panel));
}

// The round's build in a few rows and the end of its build.log: its status, how long it took, why it failed, and a button
// for the whole log; null when the round has no build step.
function buildView(build) {
  if (!build) return null;
  const outputs = build.outputs || {};
  const result = build.result || {};
  const status = outputs.status || result.status || null;
  const seconds = Number.isFinite(outputs.seconds) ? outputs.seconds : result.seconds;
  const words = !status ? badge(build.marker ? 'no status' : 'building, or not built yet', 'warn')
    : badge(status === 'ok' ? 'built' : status === 'limit' ? 'out of time' : 'failed', status === 'ok' ? 'good' : 'bad');
  const log = typeof outputs.log === 'string' ? outputs.log : '';
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, h('strong', null, 'Build'), words, Number.isFinite(seconds) ? h('span', { class: 'small muted' }, secondsText(seconds)) : null,
      build.log ? viewButton(build.log, 'build.log', 'Show the whole of build.log: what build.sh printed.') : null),
    outputs.error || result.error ? note('bad', h('strong', null, 'The build failed: '), outputs.error || result.error,
      '. Every run of the round is BUILD_FAILURE: nothing ran.') : null,
    log ? h('details', { open: status && status !== 'ok' ? true : null }, h('summary', { class: 'small' }, 'The end of build.log'),
      codeBlock(log, { label: 'build.log (its end)', name: 'build.log' }))
      : build.marker ? h('p', { class: 'small muted' }, 'build.sh printed nothing.') : null);
}

function drawDetail() {
  if (!root || !detail) return;
  const rounds = (index && index.rounds) || [];
  const handover = handoverOf();
  const entry = rounds.find((item) => item.round === selected) || {};
  const summary = Object.values(entry.summary || {})[0] || null;
  // Its expected performance and cost when the workflow's summary gives them, the cost against round 1's ("1.12× seed"); of a
  // program's round, its speedup, its correct rate and its time per instance.
  const first = rounds.find((item) => item.round === 1);
  const base = selected !== 1 && first ? Object.values(first.summary || {})[0] || null : null;
  const cost = [costText(summary), base ? ratioText(summary, base, firstName(first)) : ''].filter(Boolean).join(' · ');
  const program = programOf(detail, summary);
  const [speedup, correct, time] = isProgram(summary) ? programParts(summary, selected !== 1, firstName(first)) : ['', '', ''];
  const figures = isProgram(summary)
    ? [['Speedup', speedup ? h('span', { tip: figuresTip(summary) }, speedup) : null], ['Correct', correct ? h('span', { tip: figuresTip(summary) }, correct) : null],
      ['Time', time ? h('span', { tip: figuresTip(summary) }, `${time}${Number.isFinite(summary.expected_wall_seconds) ? ` (wall clock ${secondsText(summary.expected_wall_seconds)})` : ''}`) : null],
      ['Runs', runsText(summary) || null],
      ['Solved', summary && summary.problems !== undefined ? `${summary.solved} of ${summary.problems} instances` : null]]
    : [['Expected performance', performanceText(summary) ? h('span', { tip: EXPECTED_TIP }, performanceText(summary)) : null],
      ['Expected cost', cost ? h('span', { tip: EXPECTED_TIP }, cost) : null],
      ['Solved', summary && summary.problems !== undefined ? `${summary.solved} of ${summary.problems}` : null],
      ['Weighted tokens', summary && Number.isFinite(summary.tokens_weighted) ? `${fmt.compact(summary.tokens_weighted)} (${fmt.compact(summary.tokens_weighted_solved)} on solved)` : null],
      ['Time', summary && Number.isFinite(summary.seconds) ? fmt.seconds(summary.seconds) : null]];
  replace(root.head,
    h('div', { class: 'spread' },
      h('div', { class: 'row' }, h('h2', null, `Round ${selected}'s ${program ? 'program' : 'harness'}`), handover && handover.round === selected ? badge('handed over', 'good', 'crown') : null,
        entry.steps && entry.steps.use_seed ? badge('seed', 'info') : null),
      h('div', { class: 'row' },
        button({ label: program ? 'Its runs' : 'Its problems', icon: 'grid', small: true, tip: 'Open the rounds view at this round.', onClick: () => navigate('rounds', { round: selected }) }),
        button({ label: 'Its calls', icon: 'ledger', small: true, tip: 'Open the LLM ledger filtered to this round.', onClick: () => navigate('ledger', { round: selected }) }))),
    kv([...figures, ['Folder', h('span', { class: 'mono small' }, detail.folder)]]),
    buildView(detail.build));
  replace(root.tabs, tabs([
    { id: 'code', label: 'Files', count: detail.files.length, tip: program ? 'build.sh and the sources frozen with it.' : 'harness.py and the prompt files frozen with it.' },
    { id: 'rationale', label: 'Rationale', tip: 'The proposer\'s rationale.md, kept with the proposal.' },
    { id: 'diff', label: 'Changes', tip: `What it changed against another round's ${program ? 'program' : 'harness'}.` },
    { id: 'proposal', label: 'Proposal', count: detail.calls.length || undefined, tip: 'The proposer calls that wrote it.' },
    { id: 'source', label: 'Source and hashes', tip: 'harness.json: where the copy came from, and the sha256 of every file.' },
  ], tab, (next) => { tab = next; drawDetail(); }));
  let content;
  if (tab !== 'proposal') stopTokens();  // Not shown: it reads nothing until the tab is chosen again.
  if (tab === 'code') content = codeView();
  else if (tab === 'rationale') content = detail.rationale ? document_(detail.rationale, { label: 'rationale.md', name: 'rationale.md' }) : note('info', detail.seed ? 'The seed was copied, not proposed: there is no rationale.md.' : 'No rationale.md was kept for this round.');
  else if (tab === 'diff') content = changesView(rounds);
  else if (tab === 'proposal') content = proposalView();
  else content = sourceView();
  preserve(root.content, () => replace(root.content, content));
}

// A round's figures in the list: its expected performance and cost when the workflow's summary gives them ("87.0% · <the
// cost> per problem"), a program's figures ("speedup 1.12× seed · 100.0% correct · 0.53 s per instance"; `first` is round 1's
// entry), else what it solved and its weighted tokens.
function listWords(summary, round, first) {
  if (isProgram(summary)) return programText(summary, round !== 1, firstName(first));
  const cost = Number.isFinite(summary.expected_cost_usd) ? `${usd(summary.expected_cost_usd)} per problem` : '';
  if (Number.isFinite(summary.expected_performance)) return [percentText(summary.expected_performance), cost].filter(Boolean).join(' · ');
  return [`${summary.solved}/${summary.problems} solved`, Number.isFinite(summary.tokens_weighted) ? `${fmt.compact(summary.tokens_weighted)} weighted` : ''].filter(Boolean).join(' · ');
}

function drawList() {
  if (!root || !index) return;
  const rounds = (index.rounds || []).filter((entry) => entry.steps && entry.steps.harness);
  const handover = handoverOf();
  const first = (index.rounds || []).find((entry) => entry.round === 1);
  replace(root.list, rounds.length ? [...rounds].reverse().map((entry) => {
    const summary = Object.values(entry.summary || {})[0] || null;
    return h('button', { type: 'button', class: 'list-item', 'aria-pressed': String(entry.round === selected), dataset: { focus: 'round-' + entry.round },
      tip: `Show round ${entry.round}'s ${isProgram(summary) || (entry.steps && entry.steps.build) ? 'program' : 'harness'}.`, onclick: () => select(entry.round) },
    h('div', { class: 'spread' }, h('strong', null, `Round ${entry.round}`),
      h('span', { class: 'row' }, handover && handover.round === entry.round ? badge('handover', 'good', 'crown') : null,
        entry.steps.use_seed ? badge('seed', 'info') : badge('proposed', ''))),
    summary && summary.problems !== undefined ? h('span', { class: 'tiny muted' }, listWords(summary, entry.round, first)) : h('span', { class: 'tiny muted' }, 'not evaluated yet'));
  }) : h('p', { class: 'muted small' }, 'No round has frozen a harness (or a program) yet.'));
}

async function select(round) {
  selected = round;
  detail = null;
  drawList();
  replace(root.detail, spinner(`Reading round ${round}'s harness`));
  const entry = ((index && index.rounds) || []).find((item) => item.round === round);
  if (!entry) { replace(root.detail, note('info', `Round ${round} has no harness yet.`)); return; }
  const found = await readHarness(entry);
  if (!root || selected !== round) return;
  detail = found;
  if (!detail.files.some((item) => item.name === file)) file = detail.files.some((item) => item.name === 'harness.py') ? 'harness.py' : (detail.files[0] || {}).name || 'harness.py';
  replace(root.detail, root.head, root.tabs, root.content);
  drawDetail();
}

async function load(force) {
  const config = configPath();
  if (!root || !config || (!force && Date.now() - lastLoad < (isLive() ? 8000 : 60000))) return;
  lastLoad = Date.now();
  try {
    const answer = await get('/api/rounds', { config });
    if (!root || config !== configPath()) return;
    const changed = JSON.stringify(answer.rounds) !== JSON.stringify(index && index.rounds);
    index = answer;
    const rounds = (index.rounds || []).filter((entry) => entry.steps && entry.steps.harness);
    if (!rounds.length) {
      replace(root.page, emptyState('No harnesses yet', `Each round freezes the harness (or the program) it evaluates in ${folderName(index.records || '')}/rounds/NN/harness/, once it is made or copied. They appear here one by one as the rounds get that far.`));
      return;
    }
    if (root.split.parentNode !== root.page) replace(root.page, root.split);
    if (changed) cache = new Map();
    drawList();
    const wanted = root.wanted && rounds.some((entry) => entry.round === root.wanted) ? root.wanted : null;
    root.wanted = null;
    if (wanted || !selected || !rounds.some((entry) => entry.round === selected)) await select(wanted || rounds[rounds.length - 1].round);
  } catch (error) {
    if (root) replace(root.page, note('bad', error.message));
  }
}

export async function render(container, params) {
  index = null;
  detail = null;
  selected = null;
  cache = new Map();
  against = null;
  tab = TABS.includes(params.tab) ? params.tab : 'code';
  root = {
    page: h('div'), list: h('div', { class: 'list' }), detail: h('div', { class: 'stack' }),
    head: h('div', { class: 'stack' }), tabs: h('div'), content: h('div'), wanted: params.round ? Number(params.round) : null,
  };
  root.split = h('div', { class: 'split' }, root.list, h('div', { class: 'card stack' }, root.detail));
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Harnesses'),
      h('p', null, 'The harness every round evaluated: a frozen copy in the round\'s records (rounds/NN/harness/), where it came from, the proposer\'s rationale and its calls, and what it changed against any other round. A harness is harness.py, defining solve(problem, llm), plus .md or .txt files it reads. '
        + 'In the code search a round evaluates a program instead: build.sh and its sources, built once a round (its build is shown with it).'))),
    root.page);
  replace(root.page, spinner('Reading the rounds'));
  await load(true);
}

export function update(topic) {
  if (!root) return;
  if (topic === 'config') {
    index = null;
    detail = null;
    selected = null;
    cache = new Map();
    stopTokens();
    replace(root.page, spinner('Reading the rounds'));
    load(true);
  } else if (topic === 'state') {
    load(false);
  }
}

export function dispose() {
  stopTokens();
  root = null;
}
