// The tokens of any part of a run (/api/tokens): who used how many tokens, of which kind, and when. One view for four
// places: the Tokens tab of an evaluation (one problem of one round), a round's tokens (the Rounds page), the proposer's
// (all rounds from the Rounds page, one round on the Harnesses page), and the Overview's chart over time (the whole run,
// which usagecards.js draws). The tiles, the bars and the tables are the Overview's own, for the calls of the part.

import { get } from '../api.js';
import { h, button, note, replace, fmt, plural, activate, spinner, openDialog, preserve } from '../ui.js';
import { configPath, isLive } from '../store.js';
import { stackedBars, stackedColumns, timeChart } from '../charts.js';
import { KINDS, tokenTip, liveText } from '../usage.js';
import { openCall, roleName, statusBadge, stepName, sessionMark } from './call.js';

// The roles of the totals (ledger.usage_totals), in the page's words and order: the Overview's.
export const ROLE_LABELS = { proposer: 'Proposer', checker: 'Checker', student: 'Base models', base_model: 'Base models', judge: 'Judge', researcher: 'Researcher' };
export const roleLabel = (key) => ROLE_LABELS[key] || String(key).replace(/_/g, ' ');
export const ROLE_ORDER = ['proposer', 'checker', 'student', 'base_model', 'judge', 'researcher'];
export const roleOrder = (roles) => [...ROLE_ORDER.filter((role) => roles.includes(role)), ...roles.filter((role) => !ROLE_ORDER.includes(role))];
// The colour of a role's line over time; the total is drawn in ink.
const ROLE_COLORS = { proposer: 'var(--series-1)', checker: 'var(--series-5)', student: 'var(--series-2)', base_model: 'var(--series-2)', judge: 'var(--series-3)', researcher: 'var(--series-4)' };
const WEIGHTED = 'Each kind of token counted with its model\'s token weight (the price_* settings of the workflow file, else the backend\'s defaults).';
// How often a view of a live run reads its tokens again (ms); the tests make it short.
export const timing = { refresh: 15000 };

// The exact tokens of the calls that have figures; the live estimate of the calls in flight is kept apart.
export function usageTile(title, item) {
  const calls = Number(item.calls) || 0;
  const low = item.unreported || item.lower_bound;
  const flight = item.in_flight || {};
  return h('div', { class: 'tile', tip: tokenTip(item, low ? 'At least: ' : '') },
    h('div', { class: 'tile-label' }, `${title} · ${plural(calls, 'call')}${item.running ? ', ' + item.running + ' running' : ''}`),
    h('div', { class: 'tile-value' }, (low ? '≥ ' : '') + fmt.compact(item.weighted), h('small', { class: 'muted', style: { fontSize: '0.8rem', fontWeight: '500' } }, ' weighted')),
    h('div', { class: 'tile-sub' }, `${fmt.compact(item.total)} tokens: ${fmt.compact(item.fresh_input)} fresh, ${fmt.compact(item.cached_input)} cached input, `
      + `${fmt.compact(item.output)} visible output, ${fmt.compact(item.reasoning)} reasoning`
      + (Number(item.seconds) ? ` · ${fmt.seconds(item.seconds)} of calls` : '')),
    flight.calls ? h('div', { class: 'tile-sub' }, `+ in flight (estimate): at least ${fmt.compact(flight.total)} tokens in ${plural(flight.calls, 'call')}`) : null);
}

export function detailTable(title, entries, label) {
  if (!entries.length) return null;
  return h('div', { class: 'stack' }, h('h3', null, title),
    h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, label), h('th', { class: 'num' }, 'Calls'),
        KINDS.map((kind) => h('th', { class: 'num', tip: kind.tip }, kind.label)), h('th', { class: 'num' }, 'Total'),
        h('th', { class: 'num', tip: 'Each kind of token counted with its model\'s token weight.' }, 'Weighted'),
        h('th', { class: 'num', tip: 'Calls still running: a lower bound estimated from their event streams, not in the columns to the left.' }, 'In flight (estimate)'))),
      h('tbody', null, entries.map(([name, item]) => h('tr', null,
        h('td', { class: 'mono small' }, name), h('td', { class: 'num' }, fmt.int(item.calls)),
        KINDS.map((kind) => h('td', { class: 'num' }, fmt.compact(item[kind.key]))),
        h('td', { class: 'num' }, fmt.compact(item.total)), h('td', { class: 'num' }, h('strong', null, fmt.compact(item.weighted))),
        h('td', { class: 'num muted' }, item.in_flight && item.in_flight.calls ? `≥ ${fmt.compact(item.in_flight.total)} (${item.in_flight.calls})` : '-')))))));
}

// "Tokens over time": the weighted tokens used so far, one line per role and the total. null without two points.
export function overTime(answer, subtitle) {
  const series = answer && answer.series;
  const points = series && Array.isArray(series.weighted) ? series.weighted : [];
  if (points.length < 2) return null;
  const roles = Array.isArray(series.roles) ? series.roles : [];
  const lines = roles.map((role, index) => ({ key: role, label: roleLabel(role), color: ROLE_COLORS[role] || `var(--series-${Math.min(index + 1, 5)})` }));
  if (lines.length !== 1) lines.push({ key: 'total', label: 'Total', color: 'var(--ink-2)' });
  return timeChart({ title: 'Tokens over time', subtitle: subtitle || 'Weighted tokens used so far, by role. A call adds its tokens as its records time them; one whose records hold no times adds them at its end.',
    series: lines, points, format: fmt.compact, whole: true });
}

// One bar per round, by kind of token: the proposer's view of all rounds (one proposal per round).
function roundBars(totals) {
  const rounds = Object.entries(totals.harnesses || {}).map(([name, item]) => [Number(String(name).replace(/^round /, '')), item])
    .filter(([number]) => Number.isFinite(number)).sort((a, b) => a[0] - b[0]);
  if (!rounds.length) return null;
  return stackedColumns({ title: 'By round', subtitle: 'One bar per round, by kind of token.', firstHeader: 'Round', xTitle: 'round', series: KINDS,
    columns: rounds.map(([number, item]) => ({ label: String(number), title: `Round ${number}`, values: item })) });
}

// "3 tries": the runs of one problem that repeat() makes (items <problem>-<tag><n>, each carrying its problem as base).
export const tries = (count) => `${count} ${count === 1 ? 'try' : 'tries'}`;
// How the row of a try names it under its problem: what its id adds to the problem's ("c2" of 02_steiner_lower-c2).
export function tryLabel(problem, id) {
  const rest = id.startsWith(problem) ? id.slice(problem.length).replace(/^[-_.:]+/, '') : '';
  return rest || id;
}

// One row per problem of the part: its category (as the page that opened the view knows it), calls and tokens. A row
// opens that problem's evaluation (options.openProblem) on its Tokens tab. The tries of one problem (options.problemInfo(id)
// names the problem each is a try of) are one row that adds them up; ▸ shows them under it, and options.groups.open keeps
// which problems are open from one drawing of a live view to the next.
function problemTable(answer, options) {
  const problems = Object.entries((answer.totals || {}).problems || {}).sort((a, b) => a[0].localeCompare(b[0], undefined, { numeric: true }));
  if (!problems.length) return null;
  const folders = answer.folders || {};
  const info = new Map(problems.map(([id]) => [id, (options.problemInfo && options.problemInfo(id)) || {}]));
  const opened = (options.groups && options.groups.open) || new Set();
  const byProblem = new Map();
  for (const entry of problems) {
    const problem = String(info.get(entry[0]).problem || entry[0]);
    if (!byProblem.has(problem)) byProblem.set(problem, []);
    byProblem.get(problem).push(entry);
  }
  const flying = (calls, total) => (calls ? `≥ ${fmt.compact(total)} (${calls})` : '-');
  // One problem, or one try of a problem (under its row).
  const row = ([id, item], problem) => {
    const known = info.get(id);
    const folder = folders[id] || known.folder;
    const opens = Boolean(folder && options.openProblem);
    const acts = opens ? { class: 'clickable', tabindex: '0', tip: `Open ${id}'s evaluation on its Tokens tab.`, ...activate(() => options.openProblem(id, folder)) } : null;
    return h('tr', problem ? { ...(acts || {}), class: opens ? 'clickable try' : 'try', 'data-item': id } : acts,
      problem ? h('td', { class: 'mono small try' }, tryLabel(problem, id)) : h('td', { class: 'mono small' }, id),
      h('td', { class: 'small' }, known.category || '-'), h('td', { class: 'num' }, fmt.int(item.calls)),
      h('td', { class: 'num' }, fmt.compact(item.total)), h('td', { class: 'num' }, h('strong', null, fmt.compact(item.weighted))),
      h('td', { class: 'num muted' }, flying(item.in_flight && item.in_flight.calls, item.in_flight && item.in_flight.total)));
  };
  const body = h('tbody');
  const toggle = (problem) => {
    if (opened.has(problem)) opened.delete(problem);
    else opened.add(problem);
    fill();
  };
  // The row of a problem with tries: what its tries say (their categories, with how many of each), and their figures added up.
  const groupRow = (problem, members) => {
    const shown = opened.has(problem);
    const words = new Map();
    for (const [id] of members) {
      const said = info.get(id).category || '-';
      words.set(said, (words.get(said) || 0) + 1);
    }
    const total = (pick) => members.reduce((sum, [, item]) => sum + (Number(pick(item)) || 0), 0);
    return h('tr', { class: 'clickable group', tabindex: '0', 'aria-expanded': String(shown), 'data-problem': problem, 'data-focus': `problem-${problem}`,
      tip: `${shown ? 'Hide' : 'Show'} the ${tries(members.length)} of ${problem}: each opens its own evaluation.`, ...activate(() => toggle(problem)) },
    h('td', { class: 'small' }, h('span', { class: 'group-toggle', 'aria-hidden': 'true' }), h('span', { class: 'mono' }, problem), ' ', h('span', { class: 'tiny muted' }, tries(members.length))),
    h('td', { class: 'small' }, [...words].map(([said, count]) => (count > 1 ? `${said} ×${count}` : said)).join(' · ')),
    h('td', { class: 'num' }, fmt.int(total((item) => item.calls))), h('td', { class: 'num' }, fmt.compact(total((item) => item.total))),
    h('td', { class: 'num' }, h('strong', null, fmt.compact(total((item) => item.weighted)))),
    h('td', { class: 'num muted' }, flying(total((item) => item.in_flight && item.in_flight.calls), total((item) => item.in_flight && item.in_flight.total))));
  };
  const fill = () => preserve(body, () => replace(body, [...byProblem].sort((a, b) => a[0].localeCompare(b[0], undefined, { numeric: true })).map(([problem, members]) => {
    if (members.length === 1 && members[0][0] === problem) return row(members[0]);
    return [groupRow(problem, members), opened.has(problem) ? members.map((member) => row(member, problem)) : null];
  })));
  fill();
  return h('div', { class: 'stack' }, h('h3', null, 'By problem'),
    h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Problem'), h('th', null, 'Category'), h('th', { class: 'num' }, 'Calls'),
        h('th', { class: 'num' }, 'Tokens'), h('th', { class: 'num', tip: WEIGHTED }, 'Weighted'),
        h('th', { class: 'num', tip: 'Calls still running: a lower bound estimated from their event streams, not in the columns to the left.' }, 'In flight (estimate)'))),
      body)));
}

// What a call in the history says about its tokens besides the figures.
function callState(call, now) {
  const flags = [];
  if (call.unreported) flags.push('no usage recorded');
  if (call.lower_bound) flags.push('lower bound');
  else if (call.partial) flags.push('read from its stream');
  if (call.status === 'running') flags.push(call.so_far && call.goal ? 'exact so far' : liveText(call.live, call.started, now));
  return flags;
}

// The calls of the part, in time order (the history); a row opens the call.
function callsTable(calls, now) {
  if (!Array.isArray(calls) || !calls.length) return null;
  const figure = (call, key) => {
    if (call.tokens) return fmt.compact(call.tokens[key]);
    if (call.so_far) return `${fmt.compact(call.so_far[key === 'weighted' ? 'weighted' : 'total'])} so far`;
    const estimate = call.live && call.live.tokens;
    return key === 'total' && estimate && estimate.total ? `≥ ${fmt.compact(estimate.total)}` : '-';
  };
  return h('div', { class: 'stack' }, h('h3', null, `The calls, in time order (${calls.length})`),
    h('div', { class: 'table-wrap', 'data-keep': 'token-calls', style: { maxHeight: '420px' } }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Started'), h('th', null, 'Role'), h('th', null, 'Problem'), h('th', null, 'Call'), h('th', null, 'Model'),
        h('th', { class: 'num' }, 'Duration'), KINDS.map((kind) => h('th', { class: 'num', tip: kind.tip }, kind.label)),
        h('th', { class: 'num' }, 'Total'), h('th', { class: 'num', tip: WEIGHTED }, 'Weighted'), h('th', null, 'Status'))),
      h('tbody', null, calls.map((call) => h('tr', { class: 'clickable', tabindex: '0', tip: 'Open this call: its prompt, its events and its tokens.', ...activate(() => openCall(call.id)) },
        h('td', { class: 'small nowrap' }, fmt.time(call.started)), h('td', { class: 'small' }, roleName(call)),
        h('td', { class: 'mono small' }, call.problem || '-'),
        h('td', { class: 'small' }, stepName(call) || '-', sessionMark(call) ? h('div', { class: 'tiny muted' }, sessionMark(call)) : null),
        h('td', { class: 'small' }, call.model || '-'),
        h('td', { class: 'num' }, call.seconds !== null && call.seconds !== undefined ? fmt.seconds(call.seconds) : call.started && call.status === 'running' ? fmt.seconds(Math.max(0, now - call.started)) : '-'),
        KINDS.map((kind) => h('td', { class: 'num' }, call.tokens ? fmt.compact(call.tokens[kind.key]) : '-')),
        h('td', { class: 'num' }, figure(call, 'total')), h('td', { class: 'num' }, h('strong', null, figure(call, 'weighted'))),
        h('td', { class: 'small' }, statusBadge(call.status), callState(call, now).map((flag) => h('div', { class: 'tiny muted' }, flag)))))))));
}

// Calls whose usage is missing or only a lower bound: the true totals are higher.
function gapsNote(roles, order) {
  const gaps = [];
  for (const role of order) {
    const item = roles[role] || {};
    const call = `${roleLabel(role).toLowerCase().replace(/s$/, '')} call`;
    if (item.unreported) gaps.push(`${plural(item.unreported, call)} with no recorded usage`);
    if (item.lower_bound) gaps.push(`${plural(item.lower_bound, call)} with a lower bound only`);
  }
  return gaps.length ? note('warn', h('strong', null, 'The true totals are higher. '), `Not fully counted: ${gaps.join(', ')}.`) : null;
}

const HELP = [
  'Weighted tokens count each kind of token with the token weights of the workflow file (its price_* settings), as the Overview does.',
  'Exact figures come when a call ends; a call in flight shows its live estimate apart (a goal session reports its exact running total).',
  'The curve: a goal session as its server reported its running total (sub-agents included), a Claude Code call as its stream timed each message, '
    + 'any other call as one step at its end. A finished call always ends at its exact total.',
  'A session that was paused and resumed is one row per call: each counts what that call spent, once, so the curve goes on from the calls before it.',
];

// The view of one answer of /api/tokens. options: byProblem (the table by problem; problemInfo(id) gives {category,
// folder, problem: the problem it is a try of}, openProblem(id, folder) opens it), byRound (bars per round), empty (what
// to say when no call is recorded), help ({open}: whether the notes on how the figures are made are open; the view keeps
// it up to date), groups ({open: a Set}: the problems whose tries the table by problem shows; the table keeps it up to date).
export function tokenView(answer, options = {}) {
  if (!answer) return spinner('Reading the tokens');
  const totals = answer.totals || {};
  const total = totals.total || {};
  const scope = answer.scope || {};
  const notes = Array.isArray(answer.notes) ? answer.notes : [];
  if (!Number(total.calls)) {
    return h('div', { class: 'stack' }, h('p', { class: 'small muted' }, options.empty || `No model call is recorded for ${scope.words || 'this part of the run'} yet.`),
      notes.length ? note('info', notes.join(' ')) : null);
  }
  const roles = totals.roles || {};
  const order = roleOrder(Object.keys(roles));
  const flight = total.in_flight || {};
  const exact = total.calls - (total.running || 0) - (total.unreported || 0);
  const bases = Object.entries(totals.models || {}).filter(([, item]) => item && item.roles && (item.roles.student || item.roles.base_model))
    .sort((a, b) => (a[1].student || 9) - (b[1].student || 9) || a[0].localeCompare(b[0]));
  const now = Number(answer.now) || Date.now() / 1000;
  return h('div', { class: 'stack' },
    h('p', { class: 'small' }, h('strong', null, `${total.unreported || total.lower_bound ? 'At least ' : ''}${fmt.compact(total.weighted)} weighted tokens`),
      ` (${fmt.compact(total.total)} tokens) from ${plural(exact, 'finished call')} with figures`, scope.words ? ` · ${scope.words}.` : '.'),
    flight.calls ? note('info', h('strong', null, 'In flight (estimate): '),
      `at least ${fmt.compact(flight.total)} tokens in ${plural(flight.calls, 'running call')}, not in the figures above. They become exact when each call ends.`) : null,
    h('h3', null, 'By role'),
    h('div', { class: 'tiles' }, order.map((role) => usageTile(roleLabel(role), roles[role]))),
    bases.length > 1 ? [h('h3', null, 'By base model'),
      h('div', { class: 'tiles' }, bases.map(([name, item]) => usageTile(`${item.student ? `Base model ${item.student}: ` : ''}${name}`, item)))] : null,
    options.byRound ? roundBars(totals) : null,
    stackedBars({ title: 'Tokens by role', subtitle: 'Finished calls, by kind of token. Hover a bar or switch to the table for every number.', firstHeader: 'Role',
      series: KINDS, rows: order.map((role) => ({ label: roleLabel(role), values: roles[role] })) }),
    overTime(answer),
    options.byProblem ? problemTable(answer, options) : null,
    callsTable(answer.calls, now),
    gapsNote(roles, order),
    notes.length ? note('info', h('strong', null, 'How the curve was made here: '), notes.join(' ')) : null,
    // Open or closed as the reader left it: a live view is drawn again every refresh (options.help keeps the state).
    h('details', { open: options.help && options.help.open ? true : null, ontoggle: (event) => { if (options.help) options.help.open = event.target.open; } },
      h('summary', { class: 'small', style: { cursor: 'pointer' } }, 'How these figures are made'),
      h('ul', { class: 'small', style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, HELP.map((line) => h('li', null, line)))));
}

// A view that reads its part of the run (scope: {round, problem, dir, role}, each optional) and reads it again every
// ~15 s while the run is live, until stop() (its drawer, tab or page closes) or until it has left the page.
// options.onAnswer(answer) hears every answer it draws. { element, stop, reload, alive }.
export function tokenPanel(scope = {}, options = {}) {
  const box = h('div', { class: 'stack' }, spinner('Reading the tokens'));
  const created = Date.now();
  const state = { answer: null, timer: null, stopped: false, request: 0, shown: false };
  const help = { open: false };  // whether "How these figures are made" is open, kept across redraws
  const groups = { open: new Set() };  // the problems whose tries the table by problem shows, kept across redraws
  const params = () => {
    const found = { config: configPath() };
    for (const key of ['round', 'problem', 'dir', 'role']) {
      if (scope[key] !== undefined && scope[key] !== null && scope[key] !== '') found[key] = String(scope[key]);
    }
    return found;
  };
  const stop = () => { state.stopped = true; clearTimeout(state.timer); };
  const schedule = () => {
    clearTimeout(state.timer);
    if (state.stopped) return;
    state.timer = setTimeout(() => {
      if (box.isConnected === true) state.shown = true;
      // Shown once and gone since (a drawer, a tab or a page closed), or never shown: nobody reads it any more.
      if (box.isConnected === false && (state.shown || Date.now() - created > 60000)) { stop(); return; }
      if (isLive()) load(); else schedule();
    }, options.refresh || timing.refresh);
    if (state.timer && typeof state.timer.unref === 'function') state.timer.unref();  // (node, in the tests)
  };
  async function load() {
    const mine = (state.request += 1);
    try {
      const found = await get('/api/tokens', params());
      if (state.stopped || mine !== state.request) return;
      preserve(box, () => replace(box, tokenView(found, { ...options, help, groups })));
      state.answer = found;
      if (box.isConnected === true) state.shown = true;
      if (options.onAnswer) options.onAnswer(found);
    } catch (error) {
      if (state.stopped || mine !== state.request) return;
      if (!state.answer) replace(box, note('bad', error.message));
    }
    schedule();
  }
  load();
  return { element: box, stop, reload: load, alive: () => !state.stopped };
}

// A drawer with the tokens of a part of the run; it stops reading when it closes. Resolves when it is closed.
export function openTokens({ title, scope, subtitle, ...options }) {
  const panel = tokenPanel(scope || {}, options);
  const opened = openDialog({ title, drawer: true, body: panel.element, subtitle: subtitle || null });
  opened.closed.then(panel.stop);
  return opened.closed;
}

// The proposer's tokens in every round: one bar per round, the tiles, the curve and the calls.
export function openProposerTokens() {
  return openTokens({ title: 'Proposer: tokens', scope: { role: 'proposer' }, byRound: true,
    subtitle: 'Every round\'s proposal, its revisions after a rejected guarantee included.', empty: 'No proposer call is recorded in this run yet.' });
}

// The proposer of one round, as a block of a page (the Harnesses page's Proposal tab), with a way to all rounds.
export function proposerBlock(panel) {
  return h('div', { class: 'stack' },
    h('div', { class: 'spread' }, h('h3', null, 'Tokens'),
      button({ label: 'All rounds', icon: 'ledger', small: true, tip: 'The proposer\'s tokens in every round: by round, by kind and over time.', onClick: () => openProposerTokens() })),
    panel.element);
}
