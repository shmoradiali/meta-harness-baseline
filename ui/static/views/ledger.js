// The LLM ledger: every model call, what was sent, what came back, what it used and what it cost.
// One filter row scopes the tiles, the charts and the table, so the numbers always agree.

import { get, post } from '../api.js';
import { h, button, badge, note, replace, fmt, emptyState, openDialog, reportError, toast, spinner, preserve, activate } from '../ui.js';
import { store, configPath, isLive } from '../store.js';
import { stackedBars, stackedColumns } from '../charts.js';
import { openCall, statusBadge, statusName, roleName, stepName, studentName, named, priceSource, VERDICTS } from './call.js';

const PAGE = 100;
const ROLES = ['proposer', 'student', 'judge'];
const TOKENS = [
  { key: 'fresh', label: 'Input, new', color: 'var(--series-1)' },
  { key: 'cached', label: 'Input, read from cache', color: 'var(--series-2)' },
  { key: 'output', label: 'Output', color: 'var(--series-3)' },
];
const BY_ROLE = ROLES.map((role, index) => ({ key: role, label: roleName(role), color: `var(--series-${index + 1})` }));
const MENUS = ['kind', 'model', 'iteration', 'harness', 'problem', 'comparison', 'status'];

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
let sideJobs = new Set(); // single solves and judge runs in progress, to notice when one ends
const view = { explain: null, tables: {} };  // what the reader opened; kept across redraws and visits

function defaults(params) {
  return {
    scope: 'run', kind: '', model: '', round: params.round || '', harness: params.harness || '', problem: params.problem || '',
    comparison: params.comparison || '', status: '', text: '',
  };
}

// "This run" means the run of the selected workflow file. Before that run exists nothing belongs to it.
function noRunYet() {
  return filters.scope === 'run' && !data.current_run;
}

function visible() {
  if (!data) return [];
  const needle = filters.text.trim().toLowerCase();
  return data.calls.filter((call) => {
    if (filters.scope === 'run' && (!data.current_run || call.run_id !== data.current_run)) return false;
    if (filters.kind && call.kind !== filters.kind) return false;
    if (filters.model && call.model !== filters.model) return false;
    if (filters.round && String(call.iteration) !== String(filters.round)) return false;
    if (filters.harness && call.harness !== filters.harness) return false;
    if (filters.problem && call.problem !== filters.problem) return false;
    if (filters.comparison && call.comparison !== filters.comparison) return false;
    if (filters.status && call.status !== filters.status) return false;
    if (needle && ![call.id, call.problem, call.model, call.sub, call.harness, call.error, call.verdict].some((value) => String(value || '').toLowerCase().includes(needle))) return false;
    return true;
  });
}

function totals(calls) {
  const sum = {
    calls: 0, input: 0, fresh: 0, cached: 0, cache_write: 0, output: 0, reasoning: 0, total: 0, seconds: 0, cost: 0, costed: 0,
    reported: 0, defaulted: 0, fake: 0, running: 0, failed: 0, interrupted: 0, retried: 0, unreported: 0, partial: 0, lower: 0, warned: 0,
  };
  for (const call of calls) {
    sum.calls += 1;
    if (call.status === 'running') sum.running += 1;
    if (call.status === 'error') sum.failed += 1;
    if (call.status === 'interrupted') sum.interrupted += 1;
    if (call.status === 'retried' || call.status === 'retrying') sum.retried += 1;
    const usage = call.usage;
    if (usage) {
      for (const key of ['input', 'fresh', 'cached', 'cache_write', 'output', 'reasoning', 'total']) sum[key] += usage[key] || 0;
      if (call.usage_lower_bound) sum.lower += 1;
      else if (call.usage_partial) sum.partial += 1;
    } else if (call.status !== 'running') {
      // A call that is over and has no usage on record: whatever it used is missing from the sums.
      sum.unreported += 1;
    }
    sum.seconds += call.seconds || 0;
    if (typeof call.cost === 'number') {
      sum.cost += call.cost;
      sum.costed += 1;
      if (call.cost_source === 'reported') sum.reported += 1;
      else if (call.price_source === 'default') sum.defaulted += 1;
      if (call.fake) sum.fake += 1;
    }
    if (call.warnings) sum.warned += 1;
  }
  return sum;
}

function plural(count, word) {
  return `${fmt.int(count)} ${word}${count === 1 ? '' : 's'}`;
}

// The model a call ran on, with the student it belongs to when it is one of the workflow's students.
function modelLabel(model) {
  const student = ((data && data.students) || []).find((item) => item.model === model);
  return student ? `${model} (${studentName(student.student)})` : String(model);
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
  const scope = h('select', { tip: 'This run only, or every call recorded for the memory folder across all runs, plus single solves and judge runs started from Solve one.',
    onchange: (event) => { filters.scope = event.target.value; page = 0; drawBody(); } },
  h('option', { value: 'run' }, 'This run'), h('option', { value: 'all' }, 'Everything in memory'));
  scope.value = filters.scope;
  const search = h('input', { type: 'search', placeholder: 'problem, model, id…', value: filters.text, tip: 'Show only calls whose problem, model, harness, step, verdict or error contains this text.',
    oninput: (event) => { filters.text = event.target.value; page = 0; drawBody(); } });
  return h('div', { class: 'filters' },
    h('label', null, 'Scope', scope),
    select('kind', 'Role', calls.map((c) => c.kind), 'All roles', 'Proposer, student or judge calls.', roleName),
    select('model', 'Model', calls.map((c) => c.model), 'All models', 'Only calls made with this model. The workflow\'s students are named first and second student.', modelLabel),
    select('round', 'Round', calls.map((c) => c.iteration), 'All rounds', 'Only calls made in the round with this number. Rounds are numbered per run, so under "Everything in memory" this matches that round of every run.'),
    select('comparison', 'In the round of', calls.map((c) => c.comparison), 'Any challenger',
      'Only calls made in the round in which this harness was the challenger: its own evaluations and those of the incumbent it faced. Unlike a round number, this names one round of one run.'),
    select('harness', 'Harness', calls.map((c) => c.harness), 'All harnesses', 'Only calls made for this harness.'),
    select('problem', 'Problem', calls.map((c) => c.problem), 'All problems', 'Only calls made for this problem.'),
    select('status', 'Status', calls.map((c) => c.status), 'Any status', 'Completed, running, failed, retried or interrupted calls.', statusName),
    h('label', null, 'Search', search),
    named(button({ label: 'Clear', icon: 'x', small: true, kind: 'ghost', tip: 'Remove every filter and show this run\'s calls again.', onClick: clearFilters }), 'clear'));
}

function clearFilters() {
  filters = defaults({});
  page = 0;
  draw();
}

function tiles(sum) {
  const tile = (label, value, sub, tip) => h('div', { class: 'tile', tip }, h('div', { class: 'tile-label' }, label), h('div', { class: 'tile-value' }, value), h('div', { class: 'tile-sub' }, sub));
  const share = sum.input ? sum.cached / sum.input : 0;
  const short = sum.unreported || sum.lower;
  const how = [
    sum.fake === sum.costed && sum.costed ? 'made-up demo figures' : 'at the workflow\'s prices',
    sum.reported ? `${fmt.int(sum.reported)} reported by Claude Code` : null,
    sum.defaulted ? `${fmt.int(sum.defaulted)} at run.py's default prices` : null,
  ].filter(Boolean).join(' · ');
  return h('div', { class: 'tiles' },
    tile('Model calls', fmt.int(sum.calls), `${sum.running} running · ${sum.failed} failed` + (sum.retried ? ` · ${sum.retried} retried` : '') + (sum.interrupted ? ` · ${sum.interrupted} interrupted` : ''),
      'Calls in the current filter. A call is one CLI session: a proposer session, one llm() call of a harness, or one call of the judge\'s critic.'),
    tile('Cost', sum.costed ? (short ? 'at least ' : '') + fmt.money(sum.cost) : '-', sum.costed ? how : 'no call here has a cost yet',
      'US dollars, counted as the run counts them: each call\'s tokens at its prices, except that Claude Code\'s own reported cost is taken as is. Student calls carry their student\'s prices from the workflow; proposer and judge calls are priced like the student on the same model, else at run.py\'s default prices for their backend. See Prices below.'),
    tile('Input tokens', fmt.compact(sum.input), `${fmt.percent(share)} read from cache` + (sum.cache_write ? ` · ${fmt.compact(sum.cache_write)} written to it` : ''),
      'Everything the models read, summed over every request of every session. Agent sessions resend their context on each step, so most of it is cache reads.'),
    tile('Output tokens', fmt.compact(sum.output), sum.reasoning ? `${fmt.compact(sum.reasoning)} reported as reasoning` : 'no reasoning reported separately',
      'Everything the models wrote. Codex reports how much of it was reasoning; Claude Code does not split it out.'),
    tile('Model time', fmt.seconds(sum.seconds), 'summed across calls', 'Wall-clock time of the calls, added up. Calls run in parallel, so this can exceed the run\'s duration.'),
    sum.warned ? tile('With warnings', fmt.int(sum.warned), 'errors or sandbox denials that did not fail the call',
      'Calls whose warnings.json lists error events, error items or tool actions the sandbox denied. Open a call and see its Warnings tab.') : null);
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

// Which prices were applied to the calls in the filter, one row per model and source.
function pricesCard(calls) {
  const groups = new Map();
  for (const call of calls) {
    if (!call.price) continue;
    const reported = call.cost_source === 'reported';
    const key = [call.model, reported ? 'reported' : call.price_source, reported ? '' : JSON.stringify(call.price)].join('\n');
    if (!groups.has(key)) groups.set(key, { call, reported, roles: {}, calls: 0, cost: 0 });
    const group = groups.get(key);
    group.calls += 1;
    group.roles[call.kind] = (group.roles[call.kind] || 0) + 1;
    group.cost += typeof call.cost === 'number' ? call.cost : 0;
  }
  const rows = [...groups.values()].sort((a, b) => b.cost - a.cost);
  const cell = (value) => h('td', { class: 'num' }, value === undefined || value === null ? '-' : String(value));
  const students = (data.students || []).map((item) => `${studentName(item.student)} ${item.model}`).join(', ');
  return h('details', { class: 'card', open: view.prices ? true : null, ontoggle: (event) => { view.prices = event.target.open; } },
    h('summary', { style: { cursor: 'pointer', fontWeight: '650' } }, 'Prices applied', h('span', { class: 'small muted', style: { fontWeight: '400' } },
      rows.length ? ` · ${plural(rows.length, 'price')} in this filter` : '')),
    h('div', { class: 'stack', style: { marginTop: '10px' } },
      h('p', { class: 'small' }, 'US dollars per million tokens. A student call is priced with its student\'s prices from the workflow, which runtime records with the call. '
        + 'Proposer and judge calls have no prices of their own: they are priced like the student on the same model, else at run.py\'s default for their backend. '
        + 'For a Claude Code call the cost Claude Code reports (total_cost_usd) wins over the prices, as it does in the run\'s own figures. '
        + 'Prices are set per student in Settings and are part of a run\'s identity: a run keeps the prices it started with.'),
      students ? h('p', { class: 'small muted' }, 'Students of this run: ', students, '.') : null,
      rows.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
        h('thead', null, h('tr', null, h('th', null, 'Model'), h('th', null, 'Calls'), h('th', { class: 'num' }, 'Input'), h('th', { class: 'num' }, 'Cached input'),
          h('th', { class: 'num' }, 'Cache write'), h('th', { class: 'num' }, 'Output'), h('th', null, 'Applied as'), h('th', { class: 'num' }, 'Cost'))),
        h('tbody', null, rows.map((group) => h('tr', null,
          h('td', { class: 'mono small' }, modelLabel(group.call.model || '-')),
          h('td', { class: 'small' }, ROLES.filter((role) => group.roles[role]).map((role) => `${group.roles[role]} ${roleName(role).toLowerCase()}`).join(', ')),
          ...(group.reported ? [h('td', { class: 'num muted', colspan: '4' }, 'not applied')]
            : ['input', 'cached_input', 'cache_write', 'output'].map((name) => cell(group.call.price[name]))),
          h('td', { class: 'small' }, priceSource(group.call)),
          h('td', { class: 'num' }, fmt.money(group.cost)))))))
        : h('p', { class: 'small muted' }, 'No call in this filter has a price yet.')));
}

// The chart's Table switch lives inside the chart, which is rebuilt with every redraw: remember it here.
function keepSwitch(figure, key) {
  const toggle = figure.querySelector('.card-head button');
  if (!toggle) return figure;
  if (view.tables[key] && toggle.getAttribute('aria-pressed') !== 'true') toggle.click();
  toggle.addEventListener('click', () => { view.tables[key] = toggle.getAttribute('aria-pressed') === 'true'; });
  named(toggle, 'chart-' + key);
  return figure;
}

function charts(calls) {
  const blankTokens = () => ({ fresh: 0, cached: 0, output: 0 });
  const blankRoles = () => ({ proposer: 0, student: 0, judge: 0 });
  const tokens = { proposer: blankTokens(), student: blankTokens(), judge: blankTokens() };
  const models = new Map();
  const rounds = new Map();
  for (const call of calls) {
    const usage = call.usage;
    if (usage && tokens[call.kind]) {
      const bucket = tokens[call.kind];
      bucket.fresh += (usage.fresh || 0) + (usage.cache_write || 0);
      bucket.cached += usage.cached || 0;
      bucket.output += usage.output || 0;
    }
    if (typeof call.cost !== 'number' || !ROLES.includes(call.kind)) continue;
    const model = call.model || '(model unknown)';
    if (!models.has(model)) models.set(model, blankRoles());
    models.get(model)[call.kind] += call.cost;
    const round = call.iteration || 0;
    if (!rounds.has(round)) rounds.set(round, blankRoles());
    rounds.get(round)[call.kind] += call.cost;
  }
  const byModel = [...models.entries()].sort((a, b) => ROLES.reduce((sum, role) => sum + b[1][role] - a[1][role], 0));
  const labels = byModel.map(([model]) => model);
  const width = Math.min(200, Math.max(84, 16 + 6.6 * Math.max(0, ...labels.map((label) => label.length))));
  const ordered = [...rounds.keys()].sort((a, b) => a - b);
  return h('div', { class: 'stack' },
    h('div', { class: 'grid-2' },
      h('div', { class: 'card' }, byModel.length ? keepSwitch(stackedBars({
        title: 'Cost by model', subtitle: 'US dollars, split by the role the calls were made for.', firstHeader: 'Model', series: BY_ROLE,
        format: fmt.money, whole: false, labelWidth: width, rows: byModel.map(([model, values]) => ({ label: model, values })),
      }), 'model') : emptyState('No cost yet', 'Costs appear when the first call finishes.')),
      h('div', { class: 'card' }, keepSwitch(stackedBars({
        title: 'Tokens by role', subtitle: 'Who used them. New input includes tokens written to the cache.', firstHeader: 'Role', series: TOKENS,
        rows: ROLES.map((role) => ({ label: roleName(role), values: tokens[role] })),
      }), 'role'))),
    h('div', { class: 'card' }, ordered.length ? keepSwitch(stackedColumns({
      title: 'Cost by round', subtitle: 'How spending moves as the search goes on, by role.', firstHeader: 'Round', series: BY_ROLE, xTitle: 'round',
      format: fmt.money, whole: false,
      columns: ordered.map((key) => ({ label: key ? String(key) : 'other', title: key ? `Round ${key}` : 'Outside a round', values: rounds.get(key) })),
    }), 'round') : emptyState('No cost yet', 'Costs appear when the first call finishes.')));
}

// Which run a call of another run belongs to, for rows shown under "Everything in memory".
function otherRun(call) {
  if (!call.run_id || call.run_id === data.current_run) return '';
  const run = (data.runs || {})[call.run_id];
  return run ? run.name : 'another run';
}

function tokenCell(key) {
  return (c) => (c.usage ? (c.usage_lower_bound ? '≥ ' : '') + fmt.compact(c.usage[key]) : '-');
}

function costMark(call) {
  if (call.cost_source === 'reported') return 'reported';
  if (call.price_source === 'default') return 'default price';
  return '';
}

const COLUMNS = [
  { key: 'started', label: 'Started', tight: true, value: (c) => c.started || 0, cell: (c) => fmt.time(c.started), tip: 'When the call began (local time).' },
  { key: 'kind', label: 'Role', value: (c) => roleName(c.kind), cell: (c) => roleName(c.kind), tip: 'Proposer, student or judge.' },
  { key: 'sub', label: 'Step', tight: true, value: (c) => stepName(c),
    cell: (c) => (c.verdict ? h('div', null, h('div', null, stepName(c)), h('div', { class: 'tiny muted' }, VERDICTS[c.verdict] || c.verdict)) : stepName(c)),
    hint: (c) => c.note || null,
    tip: 'Which call within its evaluation: the n-th llm() call of the harness run, the proposal attempt, or the critic\'s call and its retry. A judge call that gave the verdict names it.' },
  { key: 'model', label: 'Model', tight: true, value: (c) => c.model,
    cell: (c) => h('div', null, h('div', null, (c.model || '-') + (c.effort ? ` · ${c.effort}` : '')),
      h('div', { class: 'tiny muted' }, [studentName(c.student), c.provider].filter(Boolean).join(' · '))),
    tip: 'Model and effort of the call, which student it was, and the provider that received it.' },
  { key: 'iteration', label: 'Round', num: true, value: (c) => c.iteration || 0,
    cell: (c) => (otherRun(c) ? h('div', null, h('div', null, c.iteration || '-'), h('div', { class: 'tiny muted' }, otherRun(c))) : c.iteration || '-'),
    hint: (c) => (otherRun(c) ? 'This call belongs to another run that shares the memory folder, not to the run of the selected workflow file.' : null),
    tip: 'Round of the run. A call of another run in the same memory folder names that run.' },
  { key: 'harness', label: 'Harness', tight: true, value: (c) => c.harness, cell: (c) => h('div', null, h('span', { class: 'mono small' }, c.harness), c.role ? h('div', { class: 'tiny muted' }, c.role) : null), tip: 'Harness the call was made for, and its side of the round.' },
  { key: 'problem', label: 'Problem', tight: true, value: (c) => c.problem, cell: (c) => h('span', { class: 'mono small' }, fmt.short(c.problem, 26) || '-'), tip: 'Problem ID.' },
  { key: 'status', label: 'Status', value: (c) => statusName(c.status),
    cell: (c) => [statusBadge(c.status), c.refused ? [' ', h('span', { class: 'badge bad', 'data-tip': `The provider refused the request: ${c.refused}` }, 'refused by the provider')] : null, c.unreadable ? [' ', badge('not fully readable', 'warn')] : null, c.warnings ? [' ', badge(`${c.warnings} warning${c.warnings === 1 ? '' : 's'}`, 'warn')] : null],
    hint: (c) => (c.unreadable ? 'Some files of this call do not have the shape runtime writes, so parts of this row may be blank or wrong. Open the row to see what could be read and the files themselves.'
      : c.warnings ? 'Errors or sandbox denials that did not fail the call: open it and see its Warnings tab.' : c.error || null),
    tip: 'Completed, running, failed or interrupted.' },
  { key: 'seconds', label: 'Time', num: true, value: (c) => c.seconds || 0, cell: (c) => (c.seconds !== null && c.seconds !== undefined ? fmt.seconds(c.seconds) : c.status === 'running' ? 'running' : '-'), tip: 'Wall-clock duration.' },
  { key: 'input', label: 'Input', num: true, value: (c) => (c.usage ? c.usage.input || 0 : -1),
    cell: (c) => (c.usage && c.usage_partial && !c.usage_lower_bound ? h('div', null, h('div', null, tokenCell('input')(c)), h('div', { class: 'tiny muted' }, 'from stream')) : tokenCell('input')(c)),
    hint: (c) => (!c.usage ? null : c.usage_lower_bound ? 'A lower bound: the session ended before the CLI reported its totals, so the tokens were added up from the requests in the stream.'
      : c.usage_partial ? 'runtime never wrote the usage of this call; these are the CLI\'s own totals, read from the saved event stream.' : null),
    tip: 'Input tokens, total over the session.' },
  { key: 'cached', label: 'Cached', num: true, value: (c) => (c.usage ? c.usage.cached || 0 : -1), cell: tokenCell('cached'), tip: 'Input tokens read from the cache.' },
  { key: 'output', label: 'Output', num: true, value: (c) => (c.usage ? c.usage.output || 0 : -1), cell: tokenCell('output'), tip: 'Output tokens.' },
  { key: 'cost', label: 'Cost', num: true, value: (c) => (typeof c.cost === 'number' ? c.cost : -1),
    cell: (c) => (typeof c.cost !== 'number' ? '-' : costMark(c)
      ? h('div', null, h('div', null, (c.usage_lower_bound ? '≥ ' : '') + fmt.money(c.cost)), h('div', { class: 'tiny muted' }, costMark(c)))
      : (c.usage_lower_bound ? '≥ ' : '') + fmt.money(c.cost)),
    hint: (c) => (typeof c.cost === 'number' ? `Priced with ${priceSource(c)}.` : null),
    tip: 'US dollars: the call\'s tokens at its prices, or the cost Claude Code reported for it.' },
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
  const body = slice.map((call) => h('tr', { class: 'clickable', tabindex: '0', tip: 'Open this call: prompt, timeline, reply, tokens, cost, sandbox and files.',
    dataset: { focus: 'call-' + call.id }, ...activate(() => openCall(call.id)) },
  COLUMNS.map((item) => h('td', { class: item.num ? 'num' : item.tight ? 'tight' : '', tip: item.hint ? item.hint(call) : null }, item.cell(call)))));
  // The scroll position survives a live redraw of the same list; a new sort order, page or filter starts at the top.
  const keep = ['calls', sort.key, sort.descending, page, JSON.stringify(filters)].join(':');
  return h('div', null,
    h('div', { class: 'table-wrap', style: { maxHeight: '70vh' }, dataset: { keep } }, h('table', { class: 'dense' }, h('thead', null, head), h('tbody', null, body.length ? body : h('tr', null, h('td', { colspan: String(COLUMNS.length), class: 'muted' }, 'No call matches these filters.'))))),
    h('div', { class: 'pager' },
      h('span', null, plural(ordered.length, 'call') + (pages > 1 ? ` · page ${page + 1} of ${pages}` : '')),
      pages > 1 ? h('div', { class: 'row' },
        named(button({ label: 'Previous', small: true, disabled: page === 0 ? 'This is the first page.' : false, tip: 'Show the previous 100 calls.', onClick: () => { page -= 1; drawBody(); } }), 'page-previous'),
        named(button({ label: 'Next', small: true, disabled: page >= pages - 1 ? 'This is the last page.' : false, tip: 'Show the next 100 calls.', onClick: () => { page += 1; drawBody(); } }), 'page-next')) : null));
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
          ? 'One row per call: time, role, model and effort, where it belongs, tokens, the prices applied (US dollars per million tokens, and where they come from), the cost in US dollars and the folder holding its files. usage_partial marks figures read from the event stream, usage_lower_bound those that are lower bounds.'
          : 'One JSON object per line. Each has the same fields plus, under "sent", the exact prompt, the settings and sandbox of the call and the full text of every tool result returned to the model during the session and, under "received", the reply. '
            + 'What the CLIs add themselves (system prompt, tool definitions) is never written to disk, so it is not in the file.')),
    });
  } catch (error) { reportError(error); }
}

// "This run" for a workflow whose run has not started: nothing, with the way to what the memory folder holds.
function notStarted() {
  const others = data.calls.length;
  return emptyState('This run has not started',
    others ? `Nothing is recorded for this run yet. ${plural(others, 'call')} of other runs and single solves ${others === 1 ? 'is' : 'are'} on record: choose "Everything in memory" to see ${others === 1 ? 'it' : 'them'}.`
      : 'Nothing is recorded for this run yet, and the memory folder holds no call either.',
    others ? button({ label: 'Show everything in memory', icon: 'ledger', tip: 'Switch Scope to "Everything in memory": every call of every run in this memory folder, plus single solves and judge runs.',
      onClick: () => { filters.scope = 'all'; page = 0; draw(); } }) : null);
}

function drawBody() {
  if (!root || !data) return;
  preserve(root.body, () => {
    if (noRunYet()) { replace(root.body, notStarted()); return; }
    const calls = visible();
    const sum = totals(calls);
    replace(root.body, tiles(sum), usageNote(sum), pricesCard(calls), charts(calls), table(calls));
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
          h('li', null, h('strong', null, 'Recorded in full: '), 'for every call (a proposer session, each llm() call of a harness on either student, each call of the judge\'s critic): the exact prompt piped to the CLI; the role, model, effort and tools it ran with and the sandbox it ran in (which folders it could read and write, and whether it had the network); '
            + 'the complete event stream of the session, with every tool call, the result of every tool that ran on this computer (which is what was returned to the model), web searches, reasoning summaries and errors; the final reply; errors and sandbox denials that did not fail the call; and the token usage the CLI reported.'),
          h('li', null, h('strong', null, 'Recorded in part: '), 'hosted web search runs on the provider\'s side, so the event stream holds the queries but, unless the CLI reports them, not the pages and snippets the model was given. '
            + 'A call that failed or was stopped before runtime wrote its usage shows the tokens found in its event stream, marked as such; a session cut off before the CLI printed its totals shows a lower bound.'),
          h('li', null, h('strong', null, 'Not recorded: '), 'the system prompt, tool definitions and environment context that the Codex and Claude Code CLIs add to each request themselves. They never appear on disk. They are included in the token counts, which is why input tokens far exceed the prompt size.'),
          h('li', null, h('strong', null, 'Cost: '), 'each call\'s tokens at its prices, as the run itself counts cost when it compares harnesses: the workflow\'s prices per student, run.py\'s defaults where no student runs the model, and Claude Code\'s own reported cost where it gives one.'),
          h('li', null, h('strong', null, 'Where the data comes from: '), 'the folders runtime.py writes for every call: proposer and student calls in the memory folder, the judge\'s calls in the run folder, where the proposer cannot read them. The UI reads them back, so it also shows runs it did not start.')),
        h('p', { class: 'small muted' }, 'Memory folder: ', h('span', { class: 'mono' }, data.memory_dir || 'not set')))),
    h('div', { class: 'spread' }, filterRow(),
      h('div', { class: 'row' },
        button({ label: 'Export with content', icon: 'download', tip: 'Write the filtered calls to a JSONL file with what was sent and received for each: the prompt, the settings and sandbox, the tool results returned to the model during the session, and the reply. The CLIs\' own system prompts are never written to disk, so they are not in the file.', onClick: () => exportLedger('jsonl', true) }),
        button({ label: 'Export CSV', icon: 'table', tip: 'Write the filtered calls to a CSV file with times, models, tokens, prices and cost, without the text.', onClick: () => exportLedger('csv', false) }),
        named(button({ label: 'Refresh', icon: 'refresh', tip: 'Read the call records from disk again.', onClick: () => load(true) }), 'refresh')))));
  drawBody();
}

async function fetchLedger(mine) {
  const config = mine.config;
  try {
    const next = await get('/api/ledger', { config });
    // An answer for a workflow that is no longer selected, or one a newer request replaced, is dropped.
    if (!root || flight !== mine || config !== configPath()) return;
    lastLoad = Date.now();
    const signature = JSON.stringify([next.calls, next.current_run, next.memory_dir, next.students, next.runs]);
    const fresh = root.first || signature !== shown;
    data = next;
    shown = signature;
    if (!fresh) return;
    // The filter menus list what exists; rebuild them when that changes, but never under the user's cursor.
    const menus = JSON.stringify(MENUS.map((key) => [...new Set(data.calls.map((call) => call[key]))].sort()));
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
  if (!force && Date.now() - lastLoad < (isLive() || sideJobs.size ? 4000 : 60000)) return Promise.resolve();
  again = false;
  const mine = { config };
  flight = mine;  // A request still in flight for another workflow is left to finish; its answer is dropped.
  mine.done = fetchLedger(mine);
  return mine.done;
}

// Single solves and judge runs started from Solve one write into the ledger too.
function running() {
  const jobs = (store.run && store.run.running) || [];
  return new Set(jobs.filter((job) => job.kind === 'solve' || job.kind === 'judge').map((job) => job.id));
}

export async function render(container, params) {
  filters = defaults(params);
  // A harness, a problem and "the round of harness N" each name one thing in the memory folder, whichever run made
  // it, so those links look at everything. A round number only means something inside one run: it stays on this run.
  if (params.harness || params.problem || params.comparison) filters.scope = 'all';
  page = 0;
  data = null;
  shown = '';
  lastLoad = 0;
  wasLive = isLive();
  sideJobs = running();
  root = { head: h('div', { class: 'stack' }), body: h('div', { class: 'stack' }), first: true };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'LLM ledger'),
      h('p', null, 'Every call to a model: the exact text that was sent, the settings and sandbox, what tools returned to the model during the session, the reply, and the tokens, time and cost. Select a row to open it.'))),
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
    sideJobs = new Set();
    // The filters in the address named harnesses and problems of the previous workflow.
    if (location.hash.startsWith('#/ledger?')) history.replaceState(null, '', '#/ledger');
    draw();
    load(true);
    return;
  }
  if (topic !== 'state') return;
  const live = isLive();
  const jobs = running();
  // One more read when the search stops, or when a single solve or judge run ends: the calls that finished in the
  // last seconds are counted, and nothing is left on screen as "Running".
  const ended = (wasLive && !live) || [...sideJobs].some((id) => !jobs.has(id));
  wasLive = live;
  sideJobs = jobs;
  if (ended) load(true);
  else load(false);  // Throttled in load(): every 4 s while something runs, else once a minute, which also
  // catches a solve or judge job that started and ended between two polls.
}

export function dispose() {
  root = null;
}
