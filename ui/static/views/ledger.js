// The LLM ledger: every model call, what was sent, what came back, and the tokens it used by kind.
// One filter row scopes the tiles, the charts and the table, so the numbers always agree.

import { get, post } from '../api.js';
import { h, button, badge, note, replace, fmt, plural, emptyState, openDialog, reportError, toast, spinner, preserve, activate, named } from '../ui.js';
import { store, configPath, isLive } from '../store.js';
import { stackedBars, stackedColumns } from '../charts.js';
import { openCall, statusBadge, statusName, roleName, roleKey, roundOf, stepName, baseModelWords, weightsSource, VERDICTS, sessionMark, sessionOf, sessionSeconds } from './call.js';
import { KINDS, tokensOf, tokenTip, liveText } from '../usage.js';

const PAGE = 100;
// Roles in the order the page lists them; any other models entry a workflow file names comes after them.
const KNOWN = ['proposer', 'base_model', 'judge', 'researcher'];
const MENUS = ['role', 'model', 'round', 'step', 'problem', 'status'];

let root = null;
let data = null;
let filters = {};
let sort = { key: 'started', descending: true };
let page = 0;
let flight = null;        // the request in flight, with the workflow file it was made for
let again = false;        // a reload was asked for while one was in flight: it runs afterwards
let lastLoad = 0;
let shown = '';           // what is on screen, so a poll that brings nothing new redraws nothing
let wasLive = false;
let researchJobs = new Set(); // the research jobs in progress, to notice when one ends (it writes calls while the search is paused)
const view = { explain: null, tables: {} };  // what the reader opened; kept across redraws and visits

function defaults(params) {
  return { scope: params.scope || 'run', role: params.role || '', model: '', round: params.round || '', step: params.step || '', problem: params.problem || '', status: '', text: '' };
}

// The roles that occur in the records, known ones first.
function roles() {
  const found = [...new Set(((data && data.calls) || []).map(roleKey).filter(Boolean))];
  return [...KNOWN.filter((role) => found.includes(role)), ...found.filter((role) => !KNOWN.includes(role)).sort()];
}

function series() {
  return roles().map((role, index) => ({ key: role, label: roleName(role), color: `var(--series-${(index % 5) + 1})` }));
}

// Which records a call is in: this run's records folder, a research session, or another run.
function inScope(call) {
  if (filters.scope === 'all') return true;
  if (filters.scope === 'research') return call.records === 'research' || roleKey(call) === 'researcher';
  return call.records === 'run' || (Boolean(data.current_run) && call.run_id === data.current_run);
}

// "This run" means the run of the selected workflow file. Before that run exists nothing belongs to it.
function noRunYet() {
  return filters.scope === 'run' && !data.current_run && !data.calls.some((call) => call.records === 'run');
}

function visible() {
  if (!data) return [];
  const needle = filters.text.trim().toLowerCase();
  return data.calls.filter((call) => {
    if (!inScope(call)) return false;
    if (filters.role && roleKey(call) !== filters.role) return false;
    if (filters.model && call.model !== filters.model) return false;
    if (filters.round && String(roundOf(call)) !== String(filters.round)) return false;
    if (filters.step && call.step !== filters.step) return false;
    if (filters.problem && call.problem !== filters.problem) return false;
    if (filters.status && call.status !== filters.status) return false;
    if (needle && ![call.id, call.problem, call.model, call.sub, call.step, call.error, call.verdict].some((value) => String(value || '').toLowerCase().includes(needle))) return false;
    return true;
  });
}

function totals(calls) {
  const sum = {
    calls: 0, input: 0, fresh_input: 0, cached_input: 0, cache_write: 0, output: 0, reasoning: 0, total: 0, weighted: 0, seconds: 0,
    defaulted: 0, fake: 0, running: 0, failed: 0, interrupted: 0, retried: 0, unreported: 0, partial: 0, lower: 0, warned: 0, flight: 0, flying: 0,
  };
  for (const call of calls) {
    sum.calls += 1;
    if (call.status === 'running') sum.running += 1;
    if (call.status === 'error') sum.failed += 1;
    if (call.status === 'interrupted') sum.interrupted += 1;
    if (call.status === 'retried' || call.status === 'retrying') sum.retried += 1;
    const tokens = tokensOf(call);
    if (tokens) {
      for (const key of ['fresh_input', 'cached_input', 'cache_write', 'output', 'reasoning', 'total', 'weighted']) sum[key] += tokens[key] || 0;
      sum.input += (call.usage && call.usage.input) || 0;
      if (call.usage_lower_bound) sum.lower += 1;
      else if (call.usage_partial) sum.partial += 1;
      if (call.weights_source === 'default') sum.defaulted += 1;
      if (call.fake) sum.fake += 1;
    } else if (call.status === 'running') {
      // In flight: its live estimate is kept apart from the exact figures.
      sum.flying += 1;
      sum.flight += (call.live && call.live.tokens && call.live.tokens.total) || 0;
    } else {
      // A call that is over and has no usage on record: whatever it used is missing from the sums.
      sum.unreported += 1;
    }
    sum.seconds += call.seconds || 0;
    if (call.warnings) sum.warned += 1;
  }
  return sum;
}

// The model a call ran on, with the base model it belongs to when it is one of the workflow's base models.
function modelLabel(model) {
  const student = ((data && data.students) || []).find((item) => item.model === model);
  return student ? `${model} (${baseModelWords(student.student)})` : String(model);
}

function options(values, label, current, name) {
  const unique = [...new Set(values.filter((value) => value !== null && value !== undefined && value !== ''))];
  // A filter that is in force always has its entry, even when no call carries that value (a link to a round that
  // has not started), so the menu never hides what it is filtering on.
  if (current !== '' && !unique.some((value) => String(value) === String(current))) unique.push(current);
  const shown_ = (value) => (name ? name(value) : String(value));  // Menus are ordered by what they show.
  unique.sort((a, b) => (typeof a === 'number' && typeof b === 'number' ? a - b : shown_(a).localeCompare(shown_(b), undefined, { numeric: true })));
  return [h('option', { value: '' }, label), ...unique.map((value) => h('option', { value: String(value) }, shown_(value)))];
}

function filterRow() {
  const calls = data.calls;
  const select = (key, label, values, all, tip, name) => {
    const element = h('select', { tip, onchange: (event) => { filters[key] = event.target.value; page = 0; drawBody(); } }, options(values, all, filters[key], name));
    element.value = filters[key];
    return h('label', null, label, element);
  };
  const scope = h('select', { tip: 'This run\'s records only, the research sessions (the researcher\'s calls of Start research), or every call the UI finds.',
    onchange: (event) => { filters.scope = event.target.value; page = 0; drawBody(); } },
  h('option', { value: 'run' }, 'This run'), h('option', { value: 'research' }, 'Research sessions'), h('option', { value: 'all' }, 'Everything'));
  scope.value = filters.scope;
  const search = h('input', { type: 'search', placeholder: 'problem, model, id…', value: filters.text, tip: 'Show only calls whose problem, model, step, verdict or error contains this text.',
    oninput: (event) => { filters.text = event.target.value; page = 0; drawBody(); } });
  return h('div', { class: 'filters' },
    h('label', null, 'Scope', scope),
    select('role', 'Role', calls.map(roleKey), 'All roles', 'Proposer, base model, judge, researcher or another models entry of the workflow file.', roleName),
    select('model', 'Model', calls.map((c) => c.model), 'All models', 'Only calls made with this model.', modelLabel),
    select('round', 'Round', calls.map(roundOf), 'All rounds', 'Only calls made in the round with this number.'),
    select('step', 'Step', calls.map((c) => c.step), 'All steps', 'Only calls of this step of the workflow file (proposal, evaluation.solver, evaluation.judge, find_papers, ...).'),
    select('problem', 'Problem', calls.map((c) => c.problem), 'All problems', 'Only calls made for this problem.'),
    select('status', 'Status', calls.map((c) => c.status), 'Any status', 'Completed, running, failed, retried or interrupted calls.', statusName),
    h('label', null, 'Search', search),
    named('clear', button({ label: 'Clear', icon: 'x', small: true, kind: 'ghost', tip: 'Remove every filter and show this run\'s calls again.', onClick: clearFilters })));
}

function clearFilters() {
  filters = defaults({});
  page = 0;
  draw();
}

function tiles(sum) {
  const tile = (label, value, sub, tip) => h('div', { class: 'tile', tip }, h('div', { class: 'tile-label' }, label), h('div', { class: 'tile-value' }, value), h('div', { class: 'tile-sub' }, sub));
  const input = sum.fresh_input + sum.cached_input + sum.cache_write;
  const share = input ? sum.cached_input / input : 0;
  const short = sum.unreported || sum.lower;
  const how = [
    sum.fake && sum.fake === sum.calls - sum.unreported - sum.flying ? 'made-up demo figures' : 'at the base models\' token weights',
    sum.defaulted ? `${fmt.int(sum.defaulted)} at run.py's default weights` : null,
  ].filter(Boolean).join(' · ');
  return h('div', { class: 'tiles' },
    tile('Model calls', fmt.int(sum.calls), `${sum.running} running · ${sum.failed} failed` + (sum.retried ? ` · ${sum.retried} retried` : '') + (sum.interrupted ? ` · ${sum.interrupted} interrupted` : ''),
      'Calls in the current filter. A call is one CLI session: a proposer or researcher session, one llm() call of a harness, or one call of the judge.'),
    tile('Weighted tokens', (short ? '≥ ' : '') + fmt.compact(sum.weighted), how,
      'Every kind of token counted with its weight: what one cached, cache-write or output token counts against one fresh input token, from the base models\' token weights (their price_* settings, of which only the ratios matter). '
      + 'Calls of other models entries are weighted like the base model that runs the same model, else with the default weights.'),
    tile('Input tokens', fmt.compact(input), `${fmt.percent(share)} read from cache` + (sum.cache_write ? ` · ${fmt.compact(sum.cache_write)} written to it` : '') + ` · ${fmt.compact(sum.fresh_input)} fresh`,
      'Everything the models read, summed over every request of every session. Agent sessions resend their context on each step, so most of it is cache reads.'),
    tile('Output tokens', fmt.compact(sum.output + sum.reasoning), `${fmt.compact(sum.output)} visible · ${fmt.compact(sum.reasoning)} reasoning`,
      'Everything the models wrote: visible output (messages, tool calls, code) and reasoning. Codex reports its reasoning tokens; Claude Code its thinking tokens where it reports them.'),
    sum.flying ? tile('In flight (estimate)', `≥ ${fmt.compact(sum.flight)}`, `${fmt.int(sum.flying)} running call${sum.flying === 1 ? '' : 's'}, not in the other tiles`,
      'A lower bound from the event streams of the calls still running (what the model wrote and what tools returned, about 3.5 characters a token). The exact figures arrive when each call ends.') : null,
    tile('Model time', fmt.seconds(sum.seconds), 'summed across calls', 'Wall-clock time of the calls, added up. Calls run in parallel, so this can exceed the run\'s duration.'),
    sum.warned ? tile('With warnings', fmt.int(sum.warned), 'things that went wrong without failing the call',
      'Calls whose warnings.json lists something: error events or error items, tool actions the sandbox or the permissions denied, API errors of sub-agents, '
      + 'background work killed before it finished, sub-agents or workflows that failed, web searches past the session\'s budget, or an ultracode note. '
      + 'A call\'s count adds them up (a sub-agent that died on an API error can be counted twice: its error and its failed task). Open a call and see its Warnings tab.') : null);
}

// What the totals above leave out or only bound from below, said in full.
function usageNote(sum) {
  const lines = [];
  if (sum.unreported) {
    const one = sum.unreported === 1;
    lines.push(`${plural(sum.unreported, 'call')} ${one ? 'has' : 'have'} no usage on record and ${one ? 'is' : 'are'} missing from these totals, so the true totals are higher. `
      + `${one ? 'It' : 'They'} failed or ${one ? 'was' : 'were'} stopped before the CLI reported any tokens (Codex reports them only when a turn completes).`);
  }
  if (sum.lower) {
    const one = sum.lower === 1;
    lines.push(`${plural(sum.lower, 'session')} ${one ? 'was' : 'were'} cut off before the CLI reported ${one ? 'its' : 'their'} totals. `
      + `${one ? 'Its' : 'Their'} figures were added up from the requests in the saved event stream and are lower bounds (marked ≥ in the table).`);
  }
  if (sum.partial) {
    const one = sum.partial === 1;
    lines.push(`For ${plural(sum.partial, 'call')} runtime never wrote usage.json, because ${one ? 'it' : 'they'} failed or ${one ? 'was' : 'were'} stopped first. `
      + `${one ? 'Its' : 'Their'} figures are the CLI's own totals from the saved event stream (marked "from stream"); the run counts them as partial too.`);
  }
  if (!lines.length) return null;
  return note(sum.unreported || sum.lower ? 'warn' : 'info', lines.map((line) => h('div', null, line)));
}

// Which token weights were applied to the calls in the filter, one row per model and source.
function weightsCard(calls) {
  const groups = new Map();
  for (const call of calls) {
    if (!call.weights) continue;
    const key = [call.model, call.weights_source, JSON.stringify(call.weights)].join('\n');
    if (!groups.has(key)) groups.set(key, { call, roles: {}, calls: 0, weighted: 0 });
    const group = groups.get(key);
    group.calls += 1;
    group.roles[roleKey(call)] = (group.roles[roleKey(call)] || 0) + 1;
    group.weighted += (tokensOf(call) || {}).weighted || 0;
  }
  const rows = [...groups.values()].sort((a, b) => b.weighted - a.weighted);
  const cell = (value) => h('td', { class: 'num' }, value === undefined || value === null ? '-' : String(Number(Number(value).toPrecision(4))));
  const students = (data.students || []).map((item) => item.model);
  return h('details', { class: 'card', open: view.prices ? true : null, ontoggle: (event) => { view.prices = event.target.open; } },
    h('summary', { style: { cursor: 'pointer', fontWeight: '650' } }, 'Token weights applied', h('span', { class: 'small muted', style: { fontWeight: '400' } },
      rows.length ? ` · ${plural(rows.length, 'set')} of weights in this filter` : '')),
    h('div', { class: 'stack', style: { marginTop: '10px' } },
      h('p', { class: 'small' }, 'What one token of each kind counts against one fresh input token: the ratios of the base model\'s price_* settings in the workflow file. '
        + 'A harness run\'s own total uses the weights of the time it ended; the rows show those the page applied to each call. Other models entries are weighted like a base model that runs the same model, else with their backend\'s defaults.'),
      students.length ? h('p', { class: 'small muted' }, `${students.length > 1 ? 'Base models' : 'Base model'} of this run: ${students.join(', ')}.`) : null,
      rows.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
        h('thead', null, h('tr', null, h('th', null, 'Model'), h('th', null, 'Calls'), h('th', { class: 'num' }, 'Fresh input'), h('th', { class: 'num' }, 'Cached input'),
          h('th', { class: 'num' }, 'Cache write'), h('th', { class: 'num' }, 'Output'), h('th', null, 'Applied as'), h('th', { class: 'num' }, 'Weighted tokens'))),
        h('tbody', null, rows.map((group) => h('tr', null,
          h('td', { class: 'mono small' }, modelLabel(group.call.model || '-')),
          h('td', { class: 'small' }, Object.keys(group.roles).map((role) => `${group.roles[role]} ${roleName(role).toLowerCase()}`).join(', ')),
          ...['fresh_input', 'cached_input', 'cache_write', 'output'].map((name) => cell(group.call.weights[name])),
          h('td', { class: 'small' }, weightsSource(group.call)),
          h('td', { class: 'num' }, fmt.compact(group.weighted)))))))
        : h('p', { class: 'small muted' }, 'No call in this filter has token figures yet.')));
}

// The chart's Table switch lives inside the chart, which is rebuilt with every redraw: remember it here.
function keepSwitch(figure, key) {
  const toggle = figure.querySelector('.card-head button');
  if (!toggle) return figure;
  if (view.tables[key] && toggle.getAttribute('aria-pressed') !== 'true') toggle.click();
  toggle.addEventListener('click', () => { view.tables[key] = toggle.getAttribute('aria-pressed') === 'true'; });
  named('chart-' + key, toggle);
  return figure;
}

function charts(calls) {
  const ROLES = roles();
  const BY_ROLE = series();
  const blankTokens = () => Object.fromEntries(KINDS.map((kind) => [kind.key, 0]));
  const blankRoles = () => Object.fromEntries(ROLES.map((role) => [role, 0]));
  const tokens = Object.fromEntries(ROLES.map((role) => [role, blankTokens()]));
  const models = new Map();
  const rounds = new Map();
  for (const call of calls) {
    const found = tokensOf(call);
    const role = roleKey(call);
    if (!found || !ROLES.includes(role)) continue;
    for (const kind of KINDS) tokens[role][kind.key] += found[kind.key] || 0;
    const model = call.model || '(model unknown)';
    if (!models.has(model)) models.set(model, blankRoles());
    models.get(model)[role] += found.weighted || 0;
    const round = roundOf(call) || 0;
    if (!rounds.has(round)) rounds.set(round, blankRoles());
    rounds.get(round)[role] += found.weighted || 0;
  }
  const byModel = [...models.entries()].sort((a, b) => ROLES.reduce((sum, role) => sum + b[1][role] - a[1][role], 0));
  const labels = byModel.map(([model]) => model);
  const width = Math.min(200, Math.max(84, 16 + 6.6 * Math.max(0, ...labels.map((label) => label.length))));
  const ordered = [...rounds.keys()].sort((a, b) => a - b);
  return h('div', { class: 'stack' },
    h('div', { class: 'grid-2' },
      h('div', { class: 'card' }, byModel.length ? keepSwitch(stackedBars({
        title: 'Weighted tokens by model', subtitle: 'Split by the role the calls were made for.', firstHeader: 'Model', series: BY_ROLE,
        labelWidth: width, rows: byModel.map(([model, values]) => ({ label: model, values })),
      }), 'model') : emptyState('No tokens yet', 'Token figures appear when the first call finishes.')),
      h('div', { class: 'card' }, keepSwitch(stackedBars({
        title: 'Tokens by role', subtitle: 'Who used them, by kind: fresh and cached input, cache writes, visible output and reasoning.', firstHeader: 'Role', series: KINDS,
        rows: ROLES.map((role) => ({ label: roleName(role), values: tokens[role] })),
      }), 'role'))),
    h('div', { class: 'card' }, ordered.length ? keepSwitch(stackedColumns({
      title: 'Weighted tokens by round', subtitle: 'How usage moves as the search goes on, by role.', firstHeader: 'Round', series: BY_ROLE, xTitle: 'round',
      columns: ordered.map((key) => ({ label: key ? String(key) : 'other', title: key ? `Round ${key}` : 'Outside a round', values: rounds.get(key) })),
    }), 'round') : emptyState('No tokens yet', 'Token figures appear when the first call finishes.')));
}

// Which records a call of another run belongs to, for rows shown under "Everything".
function otherRun(call) {
  if (call.records === 'research') return 'research';
  if (!call.run_id || call.run_id === data.current_run || call.records === 'run') return '';
  const run = (data.runs || {})[call.run_id];
  return run ? run.name : 'another run';
}

// One kind of token of a row; a call in flight shows its live estimate in the Total column only.
function tokenCell(key) {
  return (c) => {
    const tokens = tokensOf(c);
    if (tokens) return (c.usage_lower_bound ? '≥ ' : '') + fmt.compact(tokens[key]);
    if (c.status === 'running' && key === 'total' && c.live && c.live.tokens) {
      // A goal session's server reports its running total as it goes: exact up to its last finished request.
      return h('span', { class: 'muted' }, c.live.exact ? `${fmt.compact(c.live.tokens.total)} so far` : `≥ ${fmt.compact(c.live.tokens.total)} (est.)`);
    }
    return '-';
  };
}

// The hint of a call's time when its session has more than one call: how long the session has worked up to this one.
function sessionTime(call) {
  const session = sessionOf(call);
  if (!session || !(session.of > 1)) return null;
  const now = (data && data.now) || Date.now() / 1000;
  return `This call's own time. Its session${session.short ? ` ${session.short}` : ''} has worked ${fmt.seconds(sessionSeconds(call, now))} up to `
    + `${call.status === 'running' ? 'now' : 'its end'} (call ${session.number} of ${session.of}).`;
}

const COLUMNS = [
  { key: 'started', label: 'Started', tight: true, value: (c) => c.started || 0, cell: (c) => fmt.time(c.started), tip: 'When the call began (local time).' },
  { key: 'kind', label: 'Role', value: (c) => roleName(c), cell: (c) => roleName(c), tip: 'Proposer, base model, judge, researcher, or another models entry of the workflow file.' },
  { key: 'sub', label: 'Step', tight: true, value: (c) => `${c.step || ''} ${stepName(c)}`,
    cell: (c) => h('div', null, h('div', null, c.step || stepName(c)), c.step ? h('div', { class: 'tiny muted' }, stepName(c)) : null,
      sessionMark(c) ? h('div', { class: 'tiny muted' }, sessionMark(c)) : null,
      c.verdict ? h('div', { class: 'tiny muted' }, VERDICTS[c.verdict] || c.verdict) : null),
    hint: (c) => c.note || null,
    tip: 'The step of the workflow file the call belongs to, and which call of it: the n-th llm() call of a harness run, a session\'s call, a judge attempt. A call that resumed a session (after a pause, a usage limit, an outage) names the call it resumed. A judge call shows the conclusion of its review.' },
  { key: 'model', label: 'Model', tight: true, value: (c) => c.model,
    cell: (c) => h('div', null, h('div', null, (c.model || '-') + (c.effort ? ` · ${c.effort}` : '')),
      h('div', { class: 'tiny muted' }, [baseModelWords(c.student), c.provider, c.goal ? 'goal session' : ''].filter(Boolean).join(' · '))),
    tip: 'Model and effort of the call, which base model it was, and the provider that received it.' },
  { key: 'round', label: 'Round', num: true, value: (c) => roundOf(c) || 0,
    cell: (c) => (otherRun(c) ? h('div', null, h('div', null, roundOf(c) || '-'), h('div', { class: 'tiny muted' }, otherRun(c))) : roundOf(c) || '-'),
    hint: (c) => (otherRun(c) === 'research' ? 'A call of a research session (run.py research), outside the rounds of the search.' : otherRun(c) ? 'This call belongs to another run, not to the run of the selected workflow file.' : null),
    tip: 'Round of the run. A research call, or a call of another run, says so.' },
  { key: 'problem', label: 'Problem', tight: true, value: (c) => c.problem, cell: (c) => h('span', { class: 'mono small' }, fmt.short(c.problem, 26) || '-'), tip: 'Problem ID.' },
  { key: 'status', label: 'Status', value: (c) => statusName(c.status),
    cell: (c) => [statusBadge(c.status), c.refused ? [' ', h('span', { class: 'badge bad', 'data-tip': `The provider refused the request: ${c.refused}` }, 'refused by the provider')] : null, c.unreadable ? [' ', badge('not fully readable', 'warn')] : null, c.warnings ? [' ', badge(`${c.warnings} warning${c.warnings === 1 ? '' : 's'}`, 'warn')] : null],
    // A call that failed says why first; its warnings (what went wrong without failing it) come after.
    hint: (c) => {
      if (c.unreadable) return 'Some files of this call do not have the shape runtime writes, so parts of this row may be blank or wrong. Open the row to see what could be read and the files themselves.';
      const failed = ['error', 'retried', 'retrying'].includes(c.status);
      const warned = c.warnings ? 'Errors or sandbox denials that did not fail the call: open it and see its Warnings tab.' : '';
      return [failed || !warned ? c.error : '', warned].filter(Boolean).join(' ') || null;
    },
    tip: 'Completed, running, failed or interrupted.' },
  { key: 'seconds', label: 'Time', num: true, value: (c) => c.seconds || 0, cell: (c) => (c.seconds !== null && c.seconds !== undefined ? fmt.seconds(c.seconds) : c.status === 'running' ? 'running' : '-'),
    hint: (c) => sessionTime(c),
    tip: 'Wall-clock duration of the call. A resumed session is one row per call, each with its own time.' },
  { key: 'input', label: 'Input', num: true, value: (c) => (c.usage ? c.usage.input || 0 : -1),
    cell: (c) => {
      const shown = c.usage ? (c.usage_lower_bound ? '≥ ' : '') + fmt.compact(c.usage.input) : '-';
      return c.usage && c.usage_partial && !c.usage_lower_bound ? h('div', null, h('div', null, shown), h('div', { class: 'tiny muted' }, 'from stream')) : shown;
    },
    hint: (c) => (!c.usage ? null : c.usage_lower_bound ? 'A lower bound: the session ended before the CLI reported its totals, so the tokens were added up from the requests in the stream.'
      : c.usage_partial ? 'runtime never wrote the usage of this call; these are the CLI\'s own totals, read from the saved event stream.' : null),
    tip: 'Input tokens, total over the session (fresh, cached and cache writes).' },
  { key: 'cached', label: 'Cached', num: true, value: (c) => ((tokensOf(c) || {}).cached_input ?? -1), cell: tokenCell('cached_input'), tip: 'Input tokens read from the cache.' },
  { key: 'output', label: 'Output', num: true, value: (c) => ((tokensOf(c) || {}).output ?? -1), cell: tokenCell('output'), tip: 'Visible output tokens, without the reasoning.' },
  { key: 'reasoning', label: 'Reasoning', num: true, value: (c) => ((tokensOf(c) || {}).reasoning ?? -1), cell: tokenCell('reasoning'), tip: 'Reasoning tokens (Codex) or thinking tokens (Claude Code, where it reports them).' },
  { key: 'weighted', label: 'Weighted', num: true, value: (c) => ((tokensOf(c) || {}).weighted ?? (c.status === 'running' ? -0.5 : -1)),
    cell: (c) => (tokensOf(c) ? h('strong', null, tokenCell('weighted')(c)) : tokenCell('total')(c)),
    hint: (c) => (tokensOf(c) ? tokenTip(tokensOf(c)) + ` Weighted with ${weightsSource(c)}.` : c.status === 'running' ? 'In flight: ' + liveText(c.live, c.started) : null),
    tip: 'Weighted tokens: each kind of token counted with its weight (the base models\' price_* ratios). A call in flight shows a lower-bound estimate.' },
];

function table(calls) {
  const column = COLUMNS.find((item) => item.key === sort.key) || COLUMNS[0];
  const ordered = [...calls].sort((a, b) => {
    const left = column.value(a);
    const right = column.value(b);
    const result = typeof left === 'number' && typeof right === 'number' ? left - right : String(left || '').localeCompare(String(right || ''), undefined, { numeric: true });
    return sort.descending ? -result : result;
  });
  const pages = Math.max(1, Math.ceil(ordered.length / PAGE));
  page = Math.min(page, pages - 1);
  const slice = ordered.slice(page * PAGE, (page + 1) * PAGE);
  const head = h('tr', null, COLUMNS.map((item) => h('th', { class: item.num ? 'num' : '', 'aria-sort': sort.key === item.key ? (sort.descending ? 'descending' : 'ascending') : 'none' },
    h('button', { type: 'button', tip: `${item.tip} Click to sort.`, dataset: { focus: 'sort-' + item.key },
      onclick: () => { sort = { key: item.key, descending: sort.key === item.key ? !sort.descending : true }; drawBody(); } },
    item.label, sort.key === item.key ? (sort.descending ? ' ↓' : ' ↑') : ''))));
  const body = slice.map((call) => h('tr', { class: 'clickable', tabindex: '0', tip: 'Open this call: prompt, timeline, reply, tokens, sandbox and files.',
    dataset: { focus: 'call-' + call.id }, ...activate(() => openCall(call.id)) },
  COLUMNS.map((item) => h('td', { class: item.num ? 'num' : item.tight ? 'tight' : '', tip: item.hint ? item.hint(call) : null }, item.cell(call)))));
  // The scroll position survives a live redraw of the same list; a new sort order, page or filter starts at the top.
  const keep = ['calls', sort.key, sort.descending, page, JSON.stringify(filters)].join(':');
  return h('div', null,
    h('div', { class: 'table-wrap', style: { maxHeight: '70vh' }, dataset: { keep } }, h('table', { class: 'dense' }, h('thead', null, head), h('tbody', null, body.length ? body : h('tr', null, h('td', { colspan: String(COLUMNS.length), class: 'muted' }, 'No call matches these filters.'))))),
    h('div', { class: 'pager' },
      h('span', null, plural(ordered.length, 'call') + (pages > 1 ? ` · page ${page + 1} of ${pages}` : '')),
      pages > 1 ? h('div', { class: 'row' },
        named('page-previous', button({ label: 'Previous', small: true, disabled: page === 0 ? 'This is the first page.' : false, tip: 'Show the previous 100 calls.', onClick: () => { page -= 1; drawBody(); } })),
        named('page-next', button({ label: 'Next', small: true, disabled: page >= pages - 1 ? 'This is the last page.' : false, tip: 'Show the next 100 calls.', onClick: () => { page += 1; drawBody(); } }))) : null));
}

async function exportLedger(format, content) {
  // Read the records again first: the file must hold what is on disk now, not what the last poll showed.
  await load(true).catch(() => {});
  const calls = visible();
  if (!calls.length) { toast('No call matches the current filters, so there is nothing to export.'); return; }
  try {
    const result = await post('/api/export', { config: configPath(), format, content, ids: calls.map((call) => call.id) });
    openDialog({
      title: 'Ledger exported',
      body: h('div', { class: 'stack' },
        note('good', `${plural(result.calls, 'row')} written (${fmt.bytes(result.bytes)}).`),
        h('p', null, 'The file is on this computer:'), h('p', { class: 'mono small', style: { overflowWrap: 'anywhere' } }, result.path),
        h('p', { class: 'small muted' }, format === 'csv'
          ? 'One row per call: time, role, model and effort, where it belongs, its tokens by kind (fresh input, cached input, cache write, visible output, reasoning, total), its weighted tokens with the weights applied (and where they come from), its CLI session (session_id) and the call it continues (resumed_from), and the folder holding its files. usage_partial marks figures read from the event stream, usage_lower_bound those that are lower bounds.'
          : 'One JSON object per line. Each has the same fields plus, under "sent", the exact prompt, the settings and sandbox of the call and the full text of every tool result returned to the model during the session and, under "received", the reply. '
            + 'What the CLIs add themselves (system prompt, tool definitions) is never written to disk, so it is not in the file.')),
    });
  } catch (error) { reportError(error); }
}

// "This run" for a workflow whose run has not started: nothing, with the way to the other calls on record.
function notStarted() {
  const others = data.calls.length;
  return emptyState('This run has not started',
    others ? `Nothing is recorded for this run yet. ${plural(others, 'call')} of research sessions or other runs ${others === 1 ? 'is' : 'are'} on record: choose "Everything" to see ${others === 1 ? 'it' : 'them'}.`
      : 'Nothing is recorded for this run yet, and no research session has made a call either.',
    others ? button({ label: 'Show everything', icon: 'ledger', tip: 'Switch Scope to "Everything": every call the UI finds, research sessions included.',
      onClick: () => { filters.scope = 'all'; page = 0; draw(); } }) : null);
}

function drawBody() {
  if (!root || !data) return;
  preserve(root.body, () => {
    if (noRunYet()) { replace(root.body, notStarted()); return; }
    const calls = visible();
    const sum = totals(calls);
    replace(root.body, tiles(sum), usageNote(sum), weightsCard(calls), charts(calls), table(calls));
  });
}

// What the reader did with the explanation is remembered; null means "as it comes" (open while the ledger is empty).
function explainToggled(event) {
  if (!data || !event.target.isConnected) return;
  view.explain = event.target.open === !data.calls.length ? null : event.target.open;
}

function draw() {
  if (!root) return;
  if (!data) {
    replace(root.head, spinner('Reading the call records'));
    replace(root.body);
    return;
  }
  const open = view.explain === null ? !data.calls.length : view.explain;
  preserve(root.head, () => replace(root.head,
    h('details', { class: 'card', open: open ? true : null, ontoggle: explainToggled },
      h('summary', { style: { cursor: 'pointer', fontWeight: '650' } }, 'What this ledger records, and what it cannot'),
      h('div', { class: 'stack', style: { marginTop: '10px' } },
        h('ul', { style: { margin: '0', paddingLeft: '1.2em' } },
          h('li', null, h('strong', null, 'Recorded in full: '), 'for every call (a proposer or researcher session, each llm() call of a harness on either base model, each call of the judge): the exact prompt piped to the CLI, the text of the workflow file it was made from and the values it was filled with; the model, effort and tools it ran with and the sandbox it ran in (which folders it could read and write, and whether it had the network); '
            + 'the complete event stream of the session, with every tool call, the result of every tool that ran on this computer (which is what was returned to the model), web searches, reasoning summaries and errors; the final reply; errors and sandbox denials that did not fail the call; and the token usage the CLI reported.'),
          h('li', null, h('strong', null, 'Recorded in part: '), 'hosted web search runs on the provider\'s side, so the event stream holds the queries but, unless the CLI reports them, not the pages and snippets the model was given. '
            + 'A call that failed or was stopped before runtime wrote its usage shows the tokens found in its event stream, marked as such; a session cut off before the CLI printed its totals shows a lower bound.'),
          h('li', null, h('strong', null, 'Not recorded: '), 'the system prompt, tool definitions and environment context that the Codex and Claude Code CLIs add to each request themselves. They never appear on disk. They are included in the token counts, which is why input tokens far exceed the prompt size.'),
          h('li', null, h('strong', null, 'Weighted tokens: '), 'each call\'s tokens with every kind counted at its weight: the token weights of each base model in the workflow file, the defaults of its backend where no base model runs the model. '
            + 'A call still running shows a lower-bound estimate from its event stream until the CLI reports its exact tokens.'),
          h('li', null, h('strong', null, 'Where the data comes from: '), 'the call folders (call-NNN/) the runner writes in the records: the run\'s rounds/ for the proposer and the base models, its private/ for the judge (which no model can read), and each research session\'s folder for the researcher. The UI reads them back, so it also shows runs it did not start.')),
        h('p', { class: 'small muted' }, 'Records: ', h('span', { class: 'mono' }, data.records || 'not set')))),
    h('div', { class: 'spread' }, filterRow(),
      h('div', { class: 'row' },
        button({ label: 'Export with content', icon: 'download', tip: 'Write the filtered calls to a JSONL file with what was sent and received for each: the prompt, the settings and sandbox, the tool results returned to the model during the session, and the reply. The CLIs\' own system prompts are never written to disk, so they are not in the file.', onClick: () => exportLedger('jsonl', true) }),
        button({ label: 'Export CSV', icon: 'table', tip: 'Write the filtered calls to a CSV file with times, models, tokens by kind and weighted tokens, without the text.', onClick: () => exportLedger('csv', false) }),
        named('refresh', button({ label: 'Refresh', icon: 'refresh', tip: 'Read the call records from disk again.', onClick: () => load(true) }))))));
  drawBody();
}

async function fetchLedger(mine) {
  const config = mine.config;
  try {
    const next = await get('/api/ledger', { config });
    // An answer for a workflow that is no longer selected, or one a newer request replaced, is dropped.
    if (!root || flight !== mine || config !== configPath()) return;
    lastLoad = Date.now();
    const signature = JSON.stringify([next.calls, next.current_run, next.records, next.students, next.runs]);
    const fresh = root.first || signature !== shown;
    data = next;
    shown = signature;
    if (!fresh) return;
    // The filter menus list what exists; rebuild them when that changes, but never under the user's cursor.
    const menus = JSON.stringify(MENUS.map((key) => [...new Set(data.calls.map((call) => (key === 'role' ? roleKey(call) : key === 'round' ? roundOf(call) : call[key])))].sort()));
    const busy = root.head.contains(document.activeElement);
    if (root.first || (menus !== root.menus && !busy)) { root.first = false; root.menus = menus; draw(); } else drawBody();
  } catch (error) {
    if (root && flight === mine && config === configPath()) {
      shown = '';
      if (!data) replace(root.head);
      replace(root.body, note('bad', error.message, h('div', { class: 'row' },
        button({ label: 'Try again', icon: 'refresh', small: true, tip: 'Read the call records from disk again.', onClick: () => load(true) }))));
    }
  } finally {
    if (flight === mine) {
      flight = null;
      if (again) { again = false; load(true); }
    }
  }
}

function load(force) {
  const config = configPath();
  if (!root || !config) return Promise.resolve();
  if (flight && flight.config === config) {
    if (force) again = true;  // Asked for while one is in flight: it runs afterwards instead of being skipped.
    return flight.done;
  }
  if (!force && Date.now() - lastLoad < (isLive() || researchJobs.size ? 4000 : 60000)) return Promise.resolve();
  again = false;
  const mine = { config };
  flight = mine;  // A request still in flight for another workflow is left to finish; its answer is dropped.
  mine.done = fetchLedger(mine);
  return mine.done;
}

// A research session writes into the ledger too, while the search may be paused.
function running() {
  const jobs = (store.run && store.run.running) || [];
  return new Set(jobs.filter((job) => job.kind === 'research').map((job) => job.id));
}

export async function render(container, params) {
  filters = defaults(params);
  page = 0;
  data = null;
  shown = '';
  lastLoad = 0;
  wasLive = isLive();
  researchJobs = running();
  root = { head: h('div', { class: 'stack' }), body: h('div', { class: 'stack' }), first: true };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'LLM ledger'),
      h('p', null, 'Every call to a model: the exact text that was sent, the settings and sandbox, what tools returned to the model during the session, the reply, and its tokens by kind and time. Select a row to open it.'))),
    h('div', { class: 'stack' }, root.head, root.body));
  draw();
  // After a workflow switch the request made for the new file is already in flight: wait for it, do not repeat it.
  await (flight && flight.config === configPath() ? flight.done : load(true));
}

export function update(topic) {
  if (!root) return;
  if (topic === 'config') {
    data = null;
    shown = '';
    lastLoad = 0;
    filters = defaults({});
    page = 0;
    root.first = true;
    wasLive = false;
    researchJobs = new Set();
    // The filters in the address named harnesses and problems of the previous workflow.
    if (location.hash.startsWith('#/ledger?')) history.replaceState(null, '', '#/ledger');
    draw();
    load(true);
    return;
  }
  if (topic !== 'state') return;
  const live = isLive();
  const jobs = running();
  // One more read when the search stops, or when a research session ends: the calls that finished in the
  // last seconds are counted, and nothing is left on screen as "Running".
  const ended = (wasLive && !live) || [...researchJobs].some((id) => !jobs.has(id));
  wasLive = live;
  researchJobs = jobs;
  if (ended) load(true);
  else load(false);  // Throttled in load(): every 4 s while something runs, else once a minute.
}

export function dispose() {
  root = null;
}
