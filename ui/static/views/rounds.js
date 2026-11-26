// Rounds: every problem in every round of the search, side by side (the run index, rounds/index.json, and the live
// cells of the round that runs). A cell shows the problem's category, its time and its cost in that round (its cost_usd, else
// its weighted tokens; the run index's other columns in its tooltip); a click opens that evaluation (verdict, proof,
// judge-fixed proof, trajectory and calls). In the code search a round evaluates a program, and a cell is one timed run of it
// on one instance (a problem): its category, its time (a run that is not correct counts at the time limit) and its speedup
// over round 1's time on the instance (none in round 1, whose times are the base); a click opens its result, its profile and
// its output. Compare puts two rounds of one
// problem next to each other: the "same problem, different rounds" comparison the proposer is asked to make.
// A problem that a round runs several times (repeat(): its tries, the items <problem>-<tag><n>) is one row: each of its
// cells sums up its tries in that round (how many passed, or their mean score when they score part of the points, their
// categories, and their mean time and cost), and ▸ shows the tries as rows under it, each cell as a single run's. ↻ marks
// tries that a failed model request stopped and that ran again from scratch. A round's head carries its expected performance and cost when the workflow's
// summary gives them (a program's round: its speedup, its correct rate, its time per instance and its runs by category), and
// the scoring reference is the line above the table, over the problems the rounds evaluated (figures.js). A problem with
// tries of a program shows the mean time of its finished tries and the geometric mean of their speedups.

import { get } from '../api.js';
import { h, button, badge, note, replace, fmt, emptyState, spinner, preserve, openDialog, kv, reportError } from '../ui.js';
import { document_ } from '../text.js';
import { store, configPath, isLive, navigate, folderName, handoverOf, outline, roundsPlanned } from '../store.js';
import { trajectoryView } from './compare.js';
import { openInstance } from './instance.js';
import { loadPool } from '../pool.js';
import { reviewSteps, visitsOf } from '../flow.js';
import { openEvaluation, verdict, glyph, legend, legendOf, CATEGORY, PROGRAM_CATEGORIES } from './drawers.js';
import { openTokens, openProposerTokens, tries, tryLabel } from './tokens.js';
import { openRoundTime } from './timing.js';
import {
  performanceText, costText, ratioText, firstName, referenceLine, evaluated, problemReference, scoreText, usd,
  isProgram, programParts, runsText, secondsText, speedupText, percentText, figuresTip,
} from '../figures.js';

let root = null;
let data = null;        // /api/rounds: index.json and the live cells of the running round
let problems = null;    // /api/problems: each problem's first line and its reference answers, for the rows
let onlyDiffer = false; // show only the problems whose category is not the same in every round
let comparing = false;  // a click picks a cell for the side-by-side comparison instead of opening it
let picked = null;      // the first cell picked: { id, round, folder }
let table = null;       // which for_each step's table is shown (the first one by default)
let lastLoad = 0;
let request = 0;
let pool = [];         // the pool programs, the trajectory's references (pool.js), read once per workflow file
let poolFor = null;
const opened = new Set(); // the rows (their keys) whose tries are shown under them, kept while the page is drawn again
let focused = null;       // the item the address asked for, once the tries of its problem were shown for it

// How a cell that has no category yet reads: [class, glyph, words], by its state. The first two rows are what the live cells
// of the running round say (the second, of a program's run: its timed run, its profiled run, its output being checked); the
// last two are what the run index says of a problem whose round ended without scoring it.
const LIVE = {
  queued: ['wait', '·', 'queued'], starting: ['run', '…', 'starting'], solving: ['run', '…', 'solving'], judging: ['run', '…', 'judging'],
  running: ['run', '…', 'running'], profiling: ['run', '…', 'profiling'], checking: ['run', '…', 'checking'],
  failed: ['fail', '!', 'could not finish'], paused: ['pause', '‖', 'paused'], interrupted: ['wait', '‖', 'interrupted'],
  waiting: ['wait', '·', 'waiting to resume'],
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

// The problem an item is a run of: the base its cells carry (repeat() runs one problem several times, as items
// <problem>-<tag><n>: the k runs of each problem of workflow.v3.yaml and the cost-opt workflows), else the item's id.
// Those runs are the problem's tries: one row for the problem, its tries under it. The problem folder's statement and
// answers, the Problems page's "In the rounds" and the count of problems go by the problem.
function problemOf(cells, id) {
  const live = data.live && data.live.items ? data.live.items[id] : null;
  const found = [...Object.values(cells[id] || {}), live].find((cell) => cell && cell.base);
  return found ? String(found.base) : id;
}

const natural = (a, b) => a.localeCompare(b, undefined, { numeric: true });

// The repeat() tag of a try: the letters of what its id adds to its problem's ("c" of <problem>-c2); '' for any other item.
function tagOf(problem, id) {
  const found = id !== problem ? tryLabel(problem, id).match(/^([A-Za-z_]+)[0-9]+$/) : null;
  return found ? found[1] : '';
}

// The tier a cell of the run index names for these items (workflow.v3.yaml's search, refresh), if any does.
function tierOf(cells, ids) {
  for (const id of ids) {
    const found = Object.values(cells[id] || {}).find((cell) => cell && typeof cell.tier === 'string' && cell.tier);
    if (found) return found.tier;
  }
  return '';
}

// The rows of the table, one per problem: { problem, part, key, ids, grouped }. A problem whose items are its tries (they
// carry a base) is `grouped`: one row that sums them up, and the tries under it when it is open. Any other item is one row,
// as it is. Tries that two repeat() calls made (workflow.v3.yaml's search tries <id>-c<n> of the candidate and refresh tries
// <id>-i<n> of the incumbent) ran different harnesses: one row for each, its `part` named by its tier (else its tag).
function groupsOf(cells, ids) {
  const found = new Map();
  for (const id of ids) {
    const problem = problemOf(cells, id);
    if (!found.has(problem)) found.set(problem, []);
    found.get(problem).push(id);
  }
  const groups = [];
  for (const [problem, members] of [...found].sort((a, b) => natural(a[0], b[0]))) {
    const tags = new Map();
    for (const id of members) {
      const tag = tagOf(problem, id);
      if (!tags.has(tag)) tags.set(tag, []);
      tags.get(tag).push(id);
    }
    const split = [...tags.keys()].filter(Boolean).length > 1;
    for (const [tag, list] of split ? tags : [['', members]]) {
      groups.push({ problem, part: split ? tierOf(cells, list) || tag || 'single run' : '', key: split ? `${problem}#${tag}` : problem, ids: list,
        grouped: split || list.length > 1 || list[0] !== problem });
    }
  }
  return groups;
}

// Whether a try passed: the judge passed its proof (PASS, PASS_WITH_FIX). A pass of the ANSWER.md a limit stopped
// (LIMIT_PASS...) counts only where its cell says it scored (a workflow whose draft_counts is true).
const PASSES = new Set(['PASS', 'PASS_WITH_FIX']);
function passed(cell) {
  const category = String(cell.category || '');
  return PASSES.has(category) || (category.startsWith('LIMIT_PASS') && Number(cell.score) > 0);
}

// The cost of a try, [column, value]: the figure the workflow scores with when the run index has it (effective_tokens of
// the cost-opt workflows, spent of the shipped one, else the measured weighted_all), else its weighted tokens (the only one
// the live cells of the round at work carry).
const COSTS = ['effective_tokens', 'spent', 'weighted_all', 'tokens_weighted'];
const numeric = (value) => typeof value === 'number' && Number.isFinite(value);
function costOf(cell) {
  const column = COSTS.find((key) => numeric(cell[key]));
  return column ? [column, cell[column]] : null;
}

// Whether a try scored part of the points (a score between 0 and 1: a proof judged on points, PARTIAL).
const fractional = (cell) => numeric(cell.score) && cell.score > 0 && cell.score < 1;

// Whether a cell is a program's run (the code search): its run index's cells have a speedup column (null in round 1), a live
// cell says so.
const programCell = (cell) => Boolean(cell) && (Object.hasOwn(cell, 'speedup') || cell.program === true);

const average = (values) => (values.length ? values.reduce((a, b) => a + b, 0) / values.length : null);
// The geometric mean of some speedups (the summary takes a problem's that way), null without any above 0.
function geomean(values) {
  const found = values.filter((value) => numeric(value) && value > 0);
  return found.length ? Math.exp(found.reduce((total, value) => total + Math.log(value), 0) / found.length) : null;
}

// The time and the cost of finished runs: one run's own, or the mean of several (a problem's tries in a round, as the
// expected cost takes a problem's). The time is the run's own (the server adds it from the item's marker: the run index
// has no such column), without the tries a failed model request stopped; the cost is the runs' cost_usd where every run gives
// one (figures.js's usd writes it), else the run index's weighted tokens (costOf). words: the time, then the
// cost ("1h 02m · " and usd's figure); '' when neither is known. Runs of a program have no cost: their time is the time
// counted (figures.js's secondsText writes it) and their speedup the geometric mean of theirs ("0.53 s · 1.12×"); wall is
// the mean of their wall-clock times, for the tooltips.
function timeAndCost(runs) {
  const program = runs.some(programCell);
  const found = {
    seconds: average(runs.map((cell) => cell.seconds).filter(numeric)),
    cost_usd: runs.length && runs.every((cell) => numeric(cell.cost_usd)) ? average(runs.map((cell) => cell.cost_usd)) : null,
    tokens: average(runs.map(costOf).filter(Boolean).map(([, value]) => value)),
    speedup: program ? geomean(runs.map((cell) => cell.speedup)) : null,
    wall: program ? average(runs.map((cell) => cell.wall_seconds).filter(numeric)) : null,
  };
  found.time = found.seconds !== null ? (program ? secondsText(found.seconds) : fmt.seconds(found.seconds)) : '';
  found.pace = found.speedup !== null ? speedupText(found.speedup) : '';
  found.cost = found.cost_usd !== null ? usd(found.cost_usd) : found.tokens !== null ? `${fmt.compact(found.tokens)} tokens` : '';
  found.words = [found.time, found.pace, found.cost].filter(Boolean).join(' · ');
  return found;
}

// The tries a failed model request stopped before these runs finished (each run again from scratch), as a mark: "↻3", and
// in words what they used, which no time, cost or cap counts. null when there were none.
function restartMark(runs) {
  const count = sum(runs, 'restarts') || 0;
  if (!count) return null;
  const lost = [sum(runs, 'wasted_seconds'), sum(runs, 'wasted_tokens')];
  const used = [lost[0] ? fmt.seconds(lost[0]) : '', lost[1] ? `${fmt.compact(lost[1])} weighted tokens` : ''].filter(Boolean).join(' and ');
  const tip = `A failed model request stopped ${count} earlier ${count === 1 ? 'try' : 'tries'}, each run again from scratch`
    + `${used ? `: ${used} lost` : ''}, in no time or cost shown here.`;
  return { tip, mark: h('span', { class: 'restart-mark', tip }, `↻${count}`) };
}

// The mean score of finished tries, as the expected performance takes a problem's (a discarded try is in no average); null
// when none of them has a score.
function meanScore(done) {
  const scores = done.filter((cell) => cell.category !== 'DISCARDED').map((cell) => cell.score).filter(numeric);
  return scores.length ? scores.reduce((a, b) => a + b, 0) / scores.length : null;
}

function median(values) {
  const sorted = [...values].sort((a, b) => a - b);
  const middle = Math.floor(sorted.length / 2);
  return sorted.length % 2 ? sorted[middle] : (sorted[middle - 1] + sorted[middle]) / 2;
}

const sum = (cells, key) => {
  const values = cells.map((cell) => cell[key]).filter(numeric);
  return values.length ? values.reduce((a, b) => a + b, 0) : null;
};

// The tries of a problem in one round: [id, cell] of each try the round had, the finished ones (done), those still at
// work or that ended without a category (live), and the passes.
function triesIn(cells, group, round) {
  const had = group.ids.map((id) => [id, cellOf(cells, id, round)]).filter(([, cell]) => cell.kind !== 'none');
  const done = had.filter(([, cell]) => cell.kind === 'done').map(([, cell]) => cell);
  const live = had.filter(([, cell]) => cell.kind === 'live').map(([, cell]) => cell);
  return { had, done, live, passes: done.filter(passed) };
}

// Whether a problem is not the same in every round that had it: its category, or for a problem with tries, the categories
// of its tries (which try is which does not matter: each round runs them anew).
function differs(cells, group, rounds) {
  const seen = new Set();
  for (const round of rounds) {
    const { done } = triesIn(cells, group, round);
    if (done.length) seen.add(done.map((cell) => String(cell.category)).sort().join('|'));
  }
  return seen.size > 1;
}

// The look of a problem's cell, from its tries in that round: at work (the busiest state of a try that has not finished),
// every try passed (✓, or ✎ when a judge fixed one), some did or scored part of the points (◐), or none did (the category
// they share, else ✗).
function groupView({ done, live, passes }) {
  if (live.length) {
    const first = live.find((cell) => ['starting', 'solving', 'judging', 'running', 'profiling', 'checking'].includes(cell.state)) || live[0];
    const [cls, mark] = LIVE[first.state] || ['wait', '·'];
    return { cls, glyph: mark };
  }
  if (passes.length === done.length) {
    return passes.some((cell) => verdict({ state: 'scored', category: cell.category }).cls === 'fix') ? { cls: 'fix', glyph: '✎' } : { cls: 'pass', glyph: '✓' };
  }
  if (passes.length || done.some((cell) => numeric(cell.score) && cell.score > 0)) return { cls: 'mixed', glyph: '◐' };
  const categories = new Set(done.map((cell) => cell.category));
  return categories.size === 1 ? verdict({ state: 'scored', category: done[0].category }) : { cls: 'zero', glyph: '✗' };
}

// The tries that have not finished, in words: "1 solving", "2 queued".
function liveWords(live) {
  const counts = new Map();
  for (const cell of live) {
    const words = (LIVE[cell.state] || [null, null, cell.state || 'queued'])[2];
    counts.set(words, (counts.get(words) || 0) + 1);
  }
  return [...counts].map(([words, count]) => `${count} ${words}`).join(' · ');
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
  // Its expected performance and cost when the workflow's summary gives them, the cost against round 1's ("1.12× seed"); of a
  // program's round, its speedup ("speedup 1.12× seed"; round 1 is the base), then its correct rate and time per instance.
  const first = (data.rounds || []).find((item) => item.round === 1);
  const base = round !== 1 && first ? Object.values(first.summary || {})[0] || null : null;
  const program = isProgram(summary) || Boolean(entry.steps && entry.steps.build);
  const { review } = reviewSteps(outline());
  const checks = review ? visitsOf(entry.steps, review) : 0;
  const [speedup, correct, time] = isProgram(summary) ? programParts(summary, round !== 1, firstName(first)) : ['', '', ''];
  const performance = speedup || performanceText(summary);
  const cost = isProgram(summary) ? [correct, time].filter(Boolean).join(' · ')
    : [costText(summary), base ? ratioText(summary, base, firstName(first)) : ''].filter(Boolean).join(' · ');
  // What it solved, then its weighted tokens and time, or a program's runs by category; only the figures the summary gives.
  const counts = summary && summary.problems !== undefined ? [`${summary.solved}/${summary.problems}`, isProgram(summary) ? runsText(summary) : '',
    numeric(summary.tokens_weighted) ? fmt.compact(summary.tokens_weighted) : '', numeric(summary.seconds) ? fmt.seconds(summary.seconds) : ''].filter(Boolean).join(' · ') : '';
  return h('th', { class: 'round-head' + (round === Number(store.route.params.round) ? ' focus' : ''), scope: 'col' },
    h('div', { class: 'row', style: { gap: '6px' } }, h('strong', null, `round ${round}`), seed ? h('span', { class: 'muted' }, '· seed') : null,
      handover && round === handover.round ? h('span', { tip: `The ${program ? 'program' : 'harness'} of this round is the one the workflow ${handover.copied ? 'hands over' : 'file\'s rule chose to hand over'}.` }, badge('★ handover', 'good')) : null,
      live ? badge('running', 'accent live') : null),
    performance || cost ? h('div', { class: 'tiny', tip: figuresTip(summary) }, performance ? h('div', null, performance) : null, cost ? h('div', { class: 'muted' }, cost) : null) : null,
    counts ? h('div', { class: 'tiny muted' }, counts)
      : live ? h('div', { class: 'tiny muted' }, `${scored} of ${live.length} scored`) : null,
    // How the review of its proposals went: checked once, or rejected and revised before the accepted version.
    checks > 1 ? h('div', { class: 'tiny muted' }, `checked ${checks} times${entry.steps.harness ? `: ${checks - 1} rejected` : ''}`) : null,
    h('div', { class: 'row', style: { gap: '2px' } },
      entry.steps && entry.steps.harness ? button({ label: program ? 'program' : 'harness', icon: 'harness', small: true, kind: 'ghost',
        tip: `Open round ${round}'s ${program ? 'program: its files, its build' : 'harness: its files'}, its rationale and where it came from.`,
        onClick: () => navigate('harnesses', { round }) }) : null,
      checks ? button({ label: 'review', icon: 'shield', small: true, kind: 'ghost',
        tip: `Round ${round}'s review: every version the checker read, its verdict, the reasons of a rejection.`,
        onClick: () => navigate('harnesses', { round, tab: 'review' }) }) : null,
      // A program's runs call no model: its round's breakdown is of their running time (the proposer's tokens are on the
      // Programs page's Proposal tab).
      program ? button({ label: 'time', icon: 'clock', small: true, kind: 'ghost',
        tip: `Round ${round}'s running time: by instance, and by function over the instances' profiles.`,
        onClick: () => openRoundTime(round) })
        : button({ label: 'tokens', icon: 'ledger', small: true, kind: 'ghost',
          tip: `Round ${round}'s tokens: by role (proposer, base model, judge), by problem and over time, and every call.`,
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
      // The problem it is a try of: the table by problem puts the tries of one problem under one row.
      return { category: words, folder: absolute(cell.folder), problem: problemOf(now || cells, id) };
    },
    openProblem: (id, folder) => openEvaluation(folder, { tab: 'tokens' }),
  });
}

// The cell of a problem (or a try) that a round did not have.
function noneCell(id, round) {
  // A round whose Propose is done but whose evaluation has not begun has no cells yet: that is not "not in the round".
  const entry = (data.rounds || []).find((item) => item.round === round);
  const waiting = Boolean(entry) && !(entry.steps && entry.steps[tableName()]);
  return h('td', { class: 'muted center', tip: waiting ? `Round ${round}'s ${tableName()} has not run yet.` : `${id} was not in round ${round}.` }, waiting ? '·' : '-');
}

// Whether the statement of a cell is not the one of the first round that had its item (firstSha).
const textChanged = (cell, firstSha) => Boolean(cell.text_changed || (cell.sha256 && firstSha && cell.sha256 !== firstSha));

// The sha256 of an item's statement in the first round that had it.
function firstShaOf(cells, id, rounds) {
  const firstRound = rounds.find((round) => (cells[id] || {})[String(round)]);
  return firstRound ? cells[id][String(firstRound)].sha256 : null;
}

// The cell of a problem with tries in one round: how many of its tries passed (when they score part of the points in some
// round, `partial`: the mean score of its finished tries, as the expected performance takes it), their categories (one
// glyph per category, with its count), the cost of the passes (the lowest, the median and the highest), and the weighted
// tokens and the time of all its tries added up. A click shows or hides its tries.
function groupCell(cells, group, round, firstShas, partial) {
  const found = triesIn(cells, group, round);
  const { had, done, live, passes } = found;
  const mean = partial ? meanScore(done) : null;
  const name = group.part ? `${group.problem} (${group.part})` : group.problem;
  if (!had.length) return noneCell(name, round);
  const view = groupView(found);
  const warned = had.some(([, cell]) => Number(cell.warnings) > 0);
  const changed = had.some(([id, cell]) => textChanged(cell, firstShas[id]));
  const counts = new Map();
  for (const cell of done) {
    const key = cell.category ? String(cell.category) : '';
    counts.set(key, (counts.get(key) || 0) + 1);
  }
  // In the legend's order (PASS, PASS_WITH_FIX, REJECT, ...), then any other category as the workflow file names it.
  const order = (category) => (Object.hasOwn(CATEGORY, category) ? Object.keys(CATEGORY).indexOf(category) : Object.keys(CATEGORY).length);
  const tally = [...counts].sort((a, b) => order(a[0]) - order(b[0]) || natural(a[0], b[0]))
    .map(([category, count]) => [verdict({ state: 'scored', category: category || null }), count, category || 'no category']);
  const costs = passes.map(costOf).filter(Boolean);
  const values = costs.map(([, value]) => value);
  const lowest = values.length ? Math.min(...values) : null;
  const highest = values.length ? Math.max(...values) : null;
  const columns = [...new Set(costs.map(([column]) => (column === 'tokens_weighted' ? 'weighted tokens' : column)))].join(', ');
  const weighted = sum(done, 'tokens_weighted');
  const seconds = sum(done, 'seconds');
  const totals = [weighted !== null ? fmt.compact(weighted) : '', seconds !== null ? fmt.seconds(seconds) : ''].filter(Boolean).join(' · ');
  // The mean time and cost of its finished tries, a discarded one in no mean (as in the expected cost).
  const counted = done.filter((cell) => cell.category !== 'DISCARDED');
  const each = timeAndCost(counted.length ? counted : done);
  const restarted = restartMark(done);
  const shown = opened.has(group.key);
  // A program's runs of an instance are its runs, not tries.
  const runs = had.some(([, cell]) => programCell(cell));
  const many = runs ? 'runs' : 'tries';
  const tip = [
    `${name} in round ${round}: ${runs ? `${had.length} run${had.length === 1 ? '' : 's'}` : tries(had.length)}, ${passes.length} passed${mean !== null ? `, mean score ${scoreText(mean)}` : ''}${live.length ? `, ${liveWords(live)}` : ''}.`,
    each.words ? `Mean of its finished ${many}${counted.length < done.length && counted.length ? ' (the discarded ones aside)' : ''}: `
      + `${[each.time ? `time ${each.time}` : '', each.pace ? `speedup ${each.pace} (their geometric mean)` : '',
        each.wall !== null ? `wall clock ${secondsText(each.wall)}` : '', each.cost ? `cost ${each.cost}` : ''].filter(Boolean).join(', ')}.` : '',
    done.some(programCell) && done.some((cell) => cell.category !== 'PASS') ? 'A run that is not correct counts as taking the time limit.' : '',
    restarted ? restarted.tip : '',
    tally.length ? `Categories: ${tally.map(([, count, category]) => `${category} ×${count}`).join(', ')}.` : '',
    values.length === 1 ? `Cost of its pass (${columns}): ${fmt.compact(lowest)}.` : '',
    values.length > 1 ? `Cost of each pass (${columns}): lowest ${fmt.compact(lowest)}, median ${fmt.compact(median(values))}, highest ${fmt.compact(highest)}`
      + `${lowest > 0 ? ` (the highest is ${(highest / lowest).toFixed(1)} times the lowest)` : ''}.` : '',
    totals ? `All its finished ${many} added up: ${[weighted !== null ? `${fmt.compact(weighted)} weighted tokens` : '',
      seconds !== null ? (done.some(programCell) ? secondsText(seconds) : fmt.seconds(seconds)) : ''].filter(Boolean).join(', ')}.` : '',
    shown ? `Click to hide its ${many}.` : `Click to show its ${many} as rows under it: each opens its ${runs ? 'run' : 'evaluation'}.`,
  ].filter(Boolean).join(' ');
  const top = done.length ? (mean !== null ? `mean score ${scoreText(mean)}` : `${passes.length}/${had.length} passed`) : liveWords(live);
  const marks = tally.length ? h('span', { class: 'tally' }, tally.map(([shape, count]) => h('span', null, glyph(shape), String(count)))) : null;
  const first = [marks, done.length && live.length ? h('span', null, liveWords(live)) : null].filter(Boolean);
  return h('td', null, h('button', { type: 'button', class: `cell group s-${view.cls}`, 'aria-expanded': String(shown), 'data-focus': `group-${round}-${group.key}`,
    'data-problem': group.problem, tip, onclick: () => toggle(group.key) },
  h('span', { class: 'cell-top' }, glyph(view), h('span', null, top), restarted ? restarted.mark : null,
    warned ? h('span', { class: 'warn-mark', tip: 'The records of one of its tries hold warnings: the Overview\'s Warnings card lists them.' }, '⚠') : null),
  first.length ? h('small', { class: 'tally-line' }, first.flatMap((part, index) => (index ? [' · ', part] : [part]))) : null,
  each.words ? h('small', null, `mean ${each.words}`) : null,
  !first.length && !each.words ? h('small', null, ' ') : null,
  changed ? h('small', { class: 'changed', tip: 'The statement\'s file of one of its tries is not the same as in the first round that had it (its sha256 differs).' }, '(text changed)') : null));
}

// Show or hide the tries of a row (its key: the problem, or the problem and the tag of its tries).
function toggle(key) {
  if (opened.has(key)) opened.delete(key);
  else opened.add(key);
  draw();
}

function bodyCell(cells, id, round, firstSha) {
  const cell = cellOf(cells, id, round);
  const columns = ((data.tables || {})[tableName()] || {}).columns || ['category', 'tokens_weighted', 'seconds'];
  if (cell.kind === 'none') return noneCell(id, round);
  const changedText = textChanged(cell, firstSha);
  const warned = Number(cell.warnings) > 0;
  const chosen = picked && picked.id === id && picked.round === round;
  let top;
  let sub;
  let about = '';
  let restarted = null;
  if (cell.kind === 'done') {
    // Its verdict (with its score when it earned part of the points), then its time and cost (a program's run: its time and
    // its speedup); the run index's other columns are in its tooltip.
    const view = verdict({ state: 'scored', category: cell.category });
    top = [glyph(view), h('span', null, cell.category ? view.label : 'done'), fractional(cell) ? h('span', null, scoreText(cell.score)) : null];
    const found = timeAndCost([cell]);
    sub = found.words;
    restarted = restartMark([cell]);
    const weighted = numeric(cell.tokens_weighted) ? cell.tokens_weighted : found.tokens;
    const program = programCell(cell);
    // A program's run: the columns its words give (its time, wall clock and speedup) are not repeated.
    const said = program ? ['category', 'score', 'seconds', 'wall_seconds', 'speedup'] : ['category'];
    const rest = columns.filter((column) => !said.includes(column) && cell[column] !== undefined).map((column) => `${column} ${figure(column, cell[column])}`);
    // The time scored is the run's CPU time (the shipped workflow's; a run recorded before 2026-10-30 scored its wall-clock
    // time, the same figure as its wall_seconds).
    const wall = program && cell.category === 'PASS' && numeric(cell.wall_seconds) && cell.wall_seconds === cell.seconds;
    about = [
      program && found.seconds !== null ? `Time ${found.time}${cell.category && cell.category !== 'PASS' ? ' (counted: the time limit, as the run was not correct)'
        : wall ? ' (its wall-clock time, as scored)' : ' (its CPU time, as scored)'}.` : '',
      program && numeric(cell.wall_seconds) && !wall ? `Wall clock ${secondsText(cell.wall_seconds)}.` : '',
      program ? (found.speedup !== null ? `Speedup ${found.pace}: the speedups' base time on the instance (round 1's mean time, unless the workflow sets another base) divided by this run's.`
        : round === 1 ? 'No speedup: round 1\'s times are the base.' : '') : '',
      !program && found.seconds !== null ? `Time ${fmt.seconds(found.seconds)}${numeric(cell.calls) ? ` (${cell.calls} call${cell.calls === 1 ? '' : 's'})` : ''}.` : '',
      found.cost_usd !== null ? `Cost ${usd(found.cost_usd)}${weighted !== null ? ` (${fmt.compact(weighted)} weighted tokens)` : ''}.`
        : weighted !== null ? `Cost ${fmt.compact(weighted)} weighted tokens.` : '',
      restarted ? restarted.tip : '',
      rest.length ? `Run index: ${rest.join(', ')}.` : '',
    ].filter(Boolean).join(' ');
  } else {
    const [cls, mark, words] = LIVE[cell.state] || ['wait', '·', cell.state || 'queued'];
    top = [glyph({ cls, glyph: mark }), h('span', null, words)];
    sub = [cell.state === 'solving' && Number(cell.active_seconds) ? fmt.seconds(cell.active_seconds) : '', cell.calls ? `${cell.calls} call${cell.calls === 1 ? '' : 's'}` : '', cell.activity || ''].filter(Boolean).join(' · ');
  }
  const open = Boolean(cell.folder);
  return h('td', null, h('button', { type: 'button', class: 'cell' + (cell.kind === 'done' ? ` s-${verdict({ state: 'scored', category: cell.category }).cls}` : ` s-${(LIVE[cell.state] || ['wait'])[0]}`) + (chosen ? ' picked' : ''),
    'aria-disabled': open ? null : 'true', 'data-focus': `cell-${round}-${id}`,
    tip: [!open ? 'Not started yet.' : comparing ? `Pick round ${round} of ${id} for the comparison.`
      : programCell(cell) ? `Open ${id} in round ${round}: its result, the checker's verdict, where its time went (the profile) and its output.`
        : `Open ${id} in round ${round}: verdict, proof, judge-fixed proof, the trajectory and every call.`, about].filter(Boolean).join(' '),
    onclick: () => { if (open) pick(id, round, absolute(cell.folder)); } },
  h('span', { class: 'cell-top' }, top, restarted ? restarted.mark : null,
    warned ? h('span', { class: 'warn-mark', tip: 'Its records hold warnings: the Overview\'s Warnings card lists them.' }, '⚠') : null),
  h('small', null, sub || ' '),
  changedText ? h('small', { class: 'changed', tip: `The ${programCell(cell) ? 'instance\'s card' : 'statement\'s file'} is not the same as in the first round that had it (its sha256 differs).` }, '(text changed)') : null));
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

// One side of the comparison of a program's run: its category, time, speedup, CPU time and memory, the checker's reason, and
// where its time went (the top functions by self time, of its own profile or of the profiled run of the same instance).
function programSide(entry, detail) {
  const result = detail.result || {};
  const program = detail.program || {};
  const view = result.category ? verdict({ state: 'scored', category: result.category }) : null;
  const profile = (program.profile && program.profile.profile) || {};
  const top = (Array.isArray(profile.self) ? profile.self : []).slice(0, 8);
  const checked = (result.verdict && typeof result.verdict === 'object') ? result.verdict : {};
  return [
    h('div', { class: 'row' }, h('h3', null, `Round ${entry.round}`), view ? [glyph(view), h('strong', null, view.label)] : badge('not scored yet', 'warn')),
    kv([['Time', numeric(result.seconds) ? `${secondsText(result.seconds)}${result.category && result.category !== 'PASS' ? ' (counted at the time limit)' : ''}` : null],
      ['Speedup', numeric(result.speedup) ? speedupText(result.speedup) : entry.round === 1 ? 'none (round 1 is the base)' : null],
      ['CPU time', numeric(result.cpu_seconds) ? secondsText(result.cpu_seconds) : null], ['Wall clock', numeric(result.wall_seconds) ? secondsText(result.wall_seconds) : null],
      ['Peak memory', numeric(result.max_rss_mb) ? fmt.mb(result.max_rss_mb) : null],
      ['Checker', checked.reason ? String(checked.reason) : checked.correct === true ? 'correct' : checked.correct === false ? 'not correct' : null],
      ['Error', result.error || null]]),
    top.length ? h('div', null, h('strong', { class: 'small' }, `Self time by function${program.profile_of ? ` (the profile of ${program.profile_of})` : ''}`),
      h('div', { class: 'table-wrap' }, h('table', { class: 'dense' }, h('tbody', null, top.map((row) => h('tr', null,
        h('td', { class: 'num' }, percentText(row.share)), h('td', { class: 'mono small' }, String(row.function || ''))))))))
      : note('info', 'No profile of this instance in this round.'),
    button({ label: 'Open the whole run', icon: 'open', small: true, tip: 'Open this run in full: its result, its profile and its output.', onClick: () => openEvaluation(entry.folder) }),
  ];
}

// One side of the comparison: one round's evaluation of the problem.
async function side(entry) {
  const holder = h('div', { class: 'stack' }, spinner(`Loading round ${entry.round}`));
  try {
    const detail = await get('/api/evaluation', { config: configPath(), dir: entry.folder });
    if (detail.kind === 'program') {
      replace(holder, programSide(entry, detail));
      return holder;
    }
    const result = detail.result || {};
    const judged = detail.verdict || {};
    const view = result.category ? verdict({ state: 'scored', category: result.category }) : null;
    replace(holder,
      h('div', { class: 'row' }, h('h3', null, `Round ${entry.round}`), view ? [glyph(view), h('strong', null, view.label)] : badge('not scored yet', 'warn')),
      kv([['Score', result.score === undefined || result.score === null ? null : fmt.figure('score', result.score)],
        ['Weighted tokens', detail.tokens ? fmt.compact(detail.tokens.weighted) : null], ['Time', result.seconds !== undefined ? fmt.seconds(result.seconds) : null],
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

// How many problems the rows are, and how many tries when that is not as many: "10 problems (30 tries)"; of a program's
// runs, "10 instances (20 runs)".
function problemCount(cells, ids, program) {
  const count = new Set(ids.map((id) => problemOf(cells, id))).size;
  const words = `${count} ${program ? 'instance' : 'problem'}${count === 1 ? '' : 's'}`;
  if (count === ids.length) return words;
  return `${words} (${program ? `${ids.length} run${ids.length === 1 ? '' : 's'}` : tries(ids.length)})`;
}

// The problem folder's row of a problem (/api/problems): its statement and its reference answers.
function problemInfo(problem) {
  const rows = (problems && problems.problems) || [];
  return rows.find((row) => row.id === problem) || null;
}

// An instance's name in its row: a link that opens its card (instance.js: its size, where it comes from), read from the
// problems the page has.
function instanceLink(id, info, about) {
  return button({ label: id, kind: 'link', small: true, tip: `${about ? `${about} ` : ''}Click for its card: its size and where it comes from.`,
    onClick: (event) => { if (event) event.stopPropagation(); openInstance(id, { statement: info ? info.statement : null }); } });
}

// The rows of one problem: one row as before for a problem without tries; for a problem with tries, the row that sums them
// up in each round and, when it is open, one row per try (each cell as a single run's: it opens that try's evaluation).
// The problem asked for is selected with its tries; a try asked for is selected alone.
function problemRows(cells, group, rounds, focusItem) {
  const info = problemInfo(group.problem);
  const statement = info ? fmt.short(info.statement || info.first_line || '', 400) : null;
  // The tooltip of its name: what the scoring reference says of the problem, then its statement.
  const about = [problemReference(data.reference, group.problem), statement].filter(Boolean).join(' ') || null;
  const answered = info && (info.answers || []).length
    ? [' ', h('span', { class: 'badge info', tip: `A reference answer exists: answers/${info.answers.join(', answers/')} (the shipped workflow gives it to the judge's step only).` }, 'ans')] : null;
  const firstShas = Object.fromEntries(group.ids.map((id) => [id, firstShaOf(cells, id, rounds)]));
  const chosen = (id) => Boolean(focusItem) && (id === focusItem || group.problem === focusItem);
  // The k runs of an instance (a program's) are runs, not tries.
  const runs = group.ids.some((id) => Object.values(cells[id] || {}).some(programCell));
  const count = (number) => (runs ? `${number} run${number === 1 ? '' : 's'}` : tries(number));
  if (!group.grouped) {
    const [id] = group.ids;
    return h('tr', { class: chosen(id) ? 'selected' : '', 'data-item': id },
      h('th', { scope: 'row', class: 'item' }, instanceLink(id, info, about), answered),
      rounds.map((round) => bodyCell(cells, id, round, firstShas[id])));
  }
  const shown = opened.has(group.key);
  const name = group.part ? `${group.problem} (${group.part})` : group.problem;
  // Its cells give the mean score of its tries when they score part of the points in any round.
  const partial = rounds.some((round) => triesIn(cells, group, round).done.some(fractional));
  const head = h('tr', { class: 'group' + (focusItem && group.problem === focusItem ? ' selected' : ''), 'data-problem': group.problem, 'data-group': group.key },
    h('th', { scope: 'row', class: 'item', tip: about },
      h('button', { type: 'button', class: 'group-toggle', 'aria-expanded': String(shown), 'data-focus': `toggle-${group.key}`,
        'aria-label': `${shown ? 'Hide' : 'Show'} the ${count(group.ids.length)} of ${name}`, onclick: () => toggle(group.key) }),
      instanceLink(group.problem, info, about), ' ', h('span', { class: 'tiny muted' }, `${group.part ? `${group.part} · ` : ''}${count(group.ids.length)}`), answered),
    rounds.map((round) => groupCell(cells, group, round, firstShas, partial)));
  if (!shown) return head;
  return [head, group.ids.map((id) => h('tr', { class: 'try' + (chosen(id) ? ' selected' : ''), 'data-item': id },
    h('th', { scope: 'row', class: 'item try', tip: `${id}: a ${runs ? 'run' : 'try'} of ${group.problem}${statement ? `. ${statement}` : ''}` }, h('span', { class: 'mono small' }, tryLabel(group.problem, id))),
    rounds.map((round) => bodyCell(cells, id, round, firstShas[id]))))];
}

function draw() {
  if (!root) return;
  if (!data) return;
  if (!data.exists && !(data.rounds || []).length) {
    replace(root.body, emptyState('No rounds yet', 'The table fills in as the search evaluates: one row per instance, one column per round.'));
    return;
  }
  const name = tableName();
  const cells = (((data.tables || {})[name] || {}).items) || {};
  const rounds = roundNumbers();
  const every = groupsOf(cells, itemIds(cells));
  const groups = onlyDiffer ? every.filter((group) => differs(cells, group, rounds)) : every;
  const ids = groups.flatMap((group) => group.ids);
  const withTries = every.filter((group) => group.grouped);
  // The item asked for (a warning's: one try), or the problem asked for (the Problems page's "In the rounds"): the tries of its
  // problem are shown, once for each address (they can be hidden again).
  const focusItem = store.route.params.item || '';
  if (focusItem !== focused) {
    focused = focusItem;
    for (const group of withTries) if (group.problem === focusItem || group.ids.includes(focusItem)) opened.add(group.key);
  }
  const rows = groups.map((group) => problemRows(cells, group, rounds, focusItem));
  const tables = Object.keys(data.tables || {});
  const allOpen = withTries.length > 0 && withTries.every((group) => opened.has(group.key));
  // A program's runs (the code search): the legend names their categories, and the cells' words are a program's.
  const program = Object.values(cells).some((byRound) => Object.values(byRound || {}).some(programCell))
    || Object.values((data.live && data.live.items) || {}).some(programCell);
  const noun = program ? 'instance' : 'problem';
  preserve(root.body, () => replace(root.body,
    // A program's rounds (the code search): the geometric-mean time round by round, with the pool programs as references.
    program ? trajectoryView({ index: data, pool, planned: roundsPlanned() }) : null,
    h('div', { class: 'spread' },
      h('div', { class: 'row' },
        tables.length > 1 ? h('select', { 'aria-label': 'Which table', onchange: (event) => { table = event.target.value; draw(); } },
          tables.map((item) => h('option', { value: item, selected: item === name }, item))) : null,
        h('label', { class: 'switch', tip: `Show only the ${noun}s whose category is not the same in every round that had them (of ${noun === 'instance' ? 'an instance run several times: the categories of its runs' : 'a problem with tries: the categories of its tries'}).` },
          h('input', { type: 'checkbox', checked: onlyDiffer, onchange: (event) => { onlyDiffer = event.target.checked; draw(); } }), h('span', null, `only ${noun}s that differ`)),
        withTries.length ? h('label', { class: 'switch', tip: program ? 'Show the runs of every instance as rows under it; off, each instance is one row (▸ shows its runs).' : 'Show the tries of every problem as rows under it; off, each problem that has tries is one row (▸ shows them).' },
          h('input', { type: 'checkbox', checked: allOpen, id: 'everyTry', onchange: (event) => {
            for (const group of withTries) { if (event.target.checked) opened.add(group.key); else opened.delete(group.key); }
            draw();
          } }), h('span', null, program ? 'show every run' : 'show every try')) : null,
        h('label', { class: 'switch', tip: `Pick two rounds of one ${noun} to see their ${program ? 'runs' : 'evaluations'} side by side.` },
          h('input', { type: 'checkbox', checked: comparing, id: 'compareRounds', onchange: (event) => { comparing = event.target.checked; picked = null; draw(); } }), h('span', null, 'compare two rounds')),
        button({ label: 'Proposer tokens', icon: 'ledger', small: true, tip: 'The proposer\'s tokens in every round: one bar per round, by kind of token, over time, and every call.',
          onClick: () => openProposerTokens() })),
      h('span', { class: 'small muted' }, `${problemCount(cells, ids, program)} · ${rounds.length} round${rounds.length === 1 ? '' : 's'} · ${name ? `step ${name}` : ''}`)),
    referenceLine(data.reference, evaluated(data)),
    comparing ? note('info', picked ? `Round ${picked.round} of ${picked.id} is picked: pick another round of the same ${noun}.`
      : `Pick a cell, then another round of the same ${noun}.${withTries.length ? (program ? ' Of an instance run several times, pick its runs (▸ shows them).' : ' Of a problem with tries, pick its tries (▸ shows them).') : ''}`) : null,
    h('div', { class: 'table-wrap rounds-table', 'data-keep': 'rounds-table' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', { scope: 'col' }, noun), rounds.map((round) => headCell(round, cells)))),
      h('tbody', null, rows.length ? rows : h('tr', null, h('td', { colspan: String(rounds.length + 1), class: 'muted' }, onlyDiffer ? `Every ${noun} has the same category in every round.` : `No ${noun} yet.`))))),
    h('details', null, h('summary', { class: 'small' }, 'Legend'),
      program ? legendOf(PROGRAM_CATEGORIES, ['run', '…', 'running (the timed run, the profiled run, or its output being checked)'], ['wait', '·', 'queued'],
        ['fail', '!', 'could not finish (Continue runs it again)'], ...(withTries.length ? [['mixed', '◐', 'some of an instance\'s runs passed']] : []))
        : legend(['run', '…', 'running (solving or judging)'], ['wait', '·', 'queued, or a paused try waiting to resume'], ['fail', '!', 'could not finish (Continue runs it again)'], ['pause', '‖', 'paused mid-way'],
          ...(withTries.length ? [['mixed', '◐', 'some of a problem\'s tries passed or scored part of the points']] : [])),
      program ? h('p', { class: 'small muted' }, 'A finished run\'s cell: its category, then its time (a run that is not correct counts as taking the time limit) and its speedup: '
        + 'round 1\'s mean time on the instance divided by the run\'s (none in round 1, whose times are the base). Its tooltip has the rest; a click opens its result, '
        + 'the checker\'s verdict, where its time went (the profile) and its output. - the round did not have the instance; · the round\'s evaluation has not run yet; '
        + '⚠ its records hold warnings; (text changed) its card differs from the first round\'s.')
        : h('p', { class: 'small muted' }, 'A finished run\'s cell: its verdict, then its time and its cost (else its weighted tokens); its tooltip has the rest. '
          + '↻n: a failed model request stopped n earlier tries, each run again from scratch (their time and tokens are in no figure). '
          + '- the round did not have the problem; · the round\'s evaluation has not run yet; ⚠ its records hold warnings; (text changed) its statement file differs from the first round\'s; ans a reference answer exists.'),
      withTries.length && program ? h('p', { class: 'small muted' }, 'An instance that each round runs several times is one row, its runs under it (▸). Its cell in a round: '
        + 'how many of its runs passed, one glyph per category with its count, the mean time of its runs and the geometric mean of their speedups (as the summary '
        + 'takes an instance\'s).') : null,
      withTries.length && !program ? h('p', { class: 'small muted' }, 'A problem that each round runs several times is one row, its tries under it (▸). Its cell in a round: how many of its tries passed '
        + '(PASS or PASS_WITH_FIX; for a problem whose tries score part of the points, the mean score of its finished tries, as the expected performance takes it), '
        + 'one glyph per category with its count, and the mean time and mean cost of its finished tries (a discarded one aside, as in the expected cost). '
        + 'Its tooltip adds the cost of each pass and its tries added up.') : null),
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
    if (poolFor !== config) {
      pool = await loadPool(rounds).catch(() => []);
      poolFor = config;
      if (!root || mine !== request || config !== configPath()) return;
    }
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
  focused = null;  // A new address: the tries of the problem it names are shown again.
  lastLoad = 0;
  root = { body: h('div', { class: 'stack' }) };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Rounds'),
      h('p', null, 'Every instance in every round: the category of each run of the round\'s program, its time as the workflow scores it (a run that is not correct counts at the time limit) and its speedup over the base time on the instance (round 1\'s, unless the workflow sets another). The trajectory above the table follows the geometric-mean time round by round. '
        + 'Each instance runs k times a round: one row sums up its runs, and ▸ shows them under it. A click opens a run: its result, the checker\'s verdict, where its time went and its output; "compare two rounds" puts two of them side by side. '
        + 'A round\'s head gives its speedup, correct rate and time per instance, and its time button breaks the round\'s running time down by instance and by function.'))),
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
    pool = [];
    poolFor = null;
    replace(root.body, spinner('Reading the run index'));
    load(true);
  } else if (topic === 'state') {
    load(false);
  }
}

export function dispose() {
  root = null;
}
