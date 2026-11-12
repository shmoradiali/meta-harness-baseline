// The Overview's three cards about what the run uses: tokens (by kind, role, base model, over time, and the calls in
// flight), the weekly limit of the account, and the memory (RAM) of the run. Read from /api/usage, /api/tokens (the
// chart over time) and /api/memory; everything is in tokens, points and MB.

import { get, post } from '../api.js';
import { h, button, note, replace, fmt, plural, preserve, activate, toast, reportError } from '../ui.js';
import { store, isLive, navigate, configPath } from '../store.js';
import { stackedBars, timeChart } from '../charts.js';
import { KINDS, liveText, silence, limitSummary, attributionSummary, limitConsequence, claudeSummary } from '../usage.js';
import { openCall, episodeMemory, roleName } from './drawers.js';
import { sessionMark, sessionOf } from './call.js';
import { roleLabel, ROLE_ORDER, usageTile, detailTable, overTime } from './tokens.js';

let cards = null;          // { spend, limits, memory }: the three containers the Overview made, while the page is shown
let usage = null;          // /api/usage: tokens, calls in flight, the weekly limit and the memory of the run
let usageFor = null;       // the workflow file the cached answer is for
let usageAt = 0;
let usageRequest = 0;
let seriesAt = 0;
let timeline = null;       // /api/tokens of the whole run (calls=0): its tokens over time
let episode = null;        // the harness run whose memory by role is shown: { solver, data }
let signature = '';        // what the cards were last drawn from

// Shows the cards in these containers: at once from what was read last time for this workflow file, if anything.
export function mountUsage(containers) {
  cards = containers;
  if (usageFor !== configPath()) resetUsage();
  else {
    signature = '';
    drawUsage();
  }
}

export function unmountUsage() {
  cards = null;
}

// Another workflow file: forget what was read.
export function resetUsage() {
  usage = null;
  usageFor = configPath();
  usageAt = 0;
  seriesAt = 0;
  timeline = null;
  episode = null;
  signature = '';
  drawUsage();
}

function inFlightTable(calls) {
  if (!calls.length) return null;
  const now = store.run ? store.run.now : Date.now() / 1000;
  return h('div', { class: 'stack' },
    h('h3', null, `In flight now (${calls.length})`),
    h('p', { class: 'small muted' }, 'Exact figures exist only once a call ends: Codex reports its tokens when its turn completes, which can be hours later. '
      + 'Until then each call shows a lower bound estimated from its event stream (about 3.5 characters a token; most of the input is read from the cache). '
      + 'A call whose CLI has printed nothing has no estimate: it is marked, and after two minutes flagged as a possible startup stall.'),
    h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Problem'), h('th', null, 'Call'), h('th', null, 'Model'),
        h('th', { class: 'num', tip: 'How long its session has worked: a call that resumed a session counts on from the calls before it.' }, 'Running for'),
        h('th', null, 'So far'), h('th', null, 'Latest activity'))),
      h('tbody', null, calls.map((call) => h('tr', { class: 'clickable' + ((silence(call.live, call.started, now) || {}).stalled ? ' warn-row' : ''), tabindex: '0', tip: 'Open this call: its prompt and its event stream so far.', ...activate(() => openCall(call.id)) },
        h('td', { class: 'mono small' }, call.problem || call.harness || '-'),
        h('td', { class: 'small' }, `${roleName(call).toLowerCase()}${call.sub ? ' · ' + call.sub : ''}`,
          sessionMark(call) ? h('div', { class: 'tiny muted' }, sessionMark(call)) : null),
        h('td', { class: 'small' }, call.model || '-'),
        // A resumed session counts on from the calls before it.
        h('td', { class: 'num' }, Number.isFinite(call.elapsed) || call.started
          ? fmt.seconds((Number((sessionOf(call) || {}).before) || 0) + (Number.isFinite(call.elapsed) ? call.elapsed : Math.max(0, now - call.started))) : '-'),
        h('td', { class: 'small' }, liveText(call.live, call.started, now)),
        h('td', { class: 'small muted' }, fmt.short(call.activity || '', 90))))))));
}

const view = { detail: false };

function usagePanel() {
  const totals = usage && usage.totals;
  const total = totals && totals.total;
  if (!total || !total.calls) return h('p', { class: 'small muted' }, 'No model call has been recorded for this run yet.');
  const roles = totals.roles || {};
  const order = [...ROLE_ORDER.filter((role) => roles[role]), ...Object.keys(roles).filter((role) => !ROLE_ORDER.includes(role))];
  const gaps = [];
  const why = new Set();
  for (const role of order) {
    const item = roles[role];
    const call = `${roleLabel(role).toLowerCase().replace(/s$/, '')} call`;
    if (item.unreported) {
      gaps.push(`${plural(item.unreported, call)} with no recorded usage`);
      why.add('A call that was stopped or failed before its totals were written has no usage on record.');
    }
    if (item.lower_bound) {
      gaps.push(`${plural(item.lower_bound, call)} with a lower bound only`);
      why.add('A lower bound is the sum of what a cut-off session had reported before it ended.');
    }
  }
  const models = Object.entries(totals.models || {});
  const bases = models.filter(([, item]) => item && item.roles && (item.roles.student || item.roles.base_model))
    .sort((a, b) => (a[1].student || 9) - (b[1].student || 9) || a[0].localeCompare(b[0]));
  const flight = total.in_flight || {};
  const exact = total.calls - (total.running || 0) - (total.unreported || 0);
  return h('div', { class: 'stack' },
    h('p', { class: 'small' }, h('strong', null, `${total.unreported || total.lower_bound ? 'At least ' : ''}${fmt.compact(total.weighted)} weighted tokens`),
      ` (${fmt.compact(total.total)} tokens) from ${plural(exact, 'finished call')} with figures. `,
      h('span', { class: 'muted' }, 'Weighted tokens count each kind of token with its model\'s token weight (the price_* settings of the workflow file, else the backend\'s defaults).')),
    flight.calls ? note('info', h('strong', null, 'In flight (estimate): '),
      `at least ${fmt.compact(flight.total)} tokens in ${plural(flight.calls, 'running call')}, not in the figures above. They become exact when each call ends.`) : null,
    h('h3', null, 'By role'),
    h('div', { class: 'tiles' }, order.map((role) => usageTile(roleLabel(role), roles[role]))),
    bases.length ? [h('h3', null, 'By base model'),
      h('div', { class: 'tiles' }, bases.map(([name, item]) => usageTile(`${item.student ? `Base model ${item.student}: ` : ''}${name}`, item)))] : null,
    stackedBars({ title: 'Tokens by role', subtitle: 'Finished calls, by kind of token. Hover a bar or switch to the table for every number.', firstHeader: 'Role',
      series: KINDS, rows: order.map((role) => ({ label: roleLabel(role), values: roles[role] })) }),
    overTime(timeline, 'The whole run: weighted tokens used so far, by role. A goal session adds its tokens as its server reports them, '
      + 'also while it runs (so the curve can end above the figures above); a Claude Code call as its stream times them; any other call '
      + 'at its end. The live estimates are not in it.'),
    h('details', { open: view.detail ? true : null, ontoggle: (event) => { view.detail = event.target.open; } },
      h('summary', { style: { cursor: 'pointer', fontWeight: '600' } }, 'Tokens in detail: by role, by model, by harness and by problem'),
      h('div', { class: 'stack', style: { marginTop: '10px' } },
        detailTable('By role', order.map((role) => [roleLabel(role), roles[role]]), 'Role'),
        detailTable('By model', models, 'Model'),
        detailTable('By harness', Object.entries(totals.harnesses || {}), 'Harness'),
        detailTable('By problem', Object.entries(totals.problems || {}), 'Problem'))),
    inFlightTable((usage.in_flight || []).filter((call) => call.live)),
    gaps.length ? note('warn', h('strong', null, 'The true totals are higher. '), `Not fully counted: ${gaps.join(', ')}. ${[...why].join(' ')}`,
      h('div', { class: 'row' }, button({ label: 'See these calls', icon: 'ledger', small: true, tip: 'Open the LLM ledger, which marks the calls without recorded usage and those with a lower bound.', onClick: () => navigate('ledger') }))) : null);
}

// The weekly limit: the Codex account's window and the run's history of readings, and Claude Code's own report.
function limitsPanel() {
  const limits = usage && usage.limits;
  const now = (usage && usage.now) || Date.now() / 1000;
  const summary = limitSummary(limits, now);
  const used = summary.used;
  const claude = claudeSummary(limits && limits.claude);
  const who = attributionSummary(limits, now);
  return h('div', { class: 'stack' },
    throttleNote(),
    waitingNote(),
    h('div', { class: 'meter lead', style: { gridTemplateColumns: '1fr 120px' }, tip: summary.headline },
      h('div', { class: 'meter-track' }, h('div', { class: 'meter-fill', style: { width: Math.max(0, Math.min(100, used || 0)) + '%' } })),
      h('b', null, used === null ? 'not available' : `${fmt.points(used)} used`)),
    h('p', { class: 'small' }, h('strong', null, summary.headline)),
    h('ul', { class: 'small', style: { margin: '0', paddingLeft: '1.2em' } }, summary.lines.map((line) => h('li', null, line))),
    summary.warnings.map((text) => note('warn', h('strong', null, 'Weekly limit: '), text, limitConsequence(limits))),
    who ? h('div', { class: 'stack' }, h('h3', null, 'Who used it since the run started (estimate)'),
      who.louder ? note('info', who.louder) : null,
      h('ul', { class: 'small', style: { margin: '0', paddingLeft: '1.2em' } }, who.lines.map((line) => h('li', null, line))),
      who.others.length ? h('details', null, h('summary', { style: { cursor: 'pointer' }, class: 'small' }, 'Other Codex sessions, by kind'),
        h('ul', { class: 'small muted', style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, who.others.map((line) => h('li', null, line)))) : null) : null,
    claude ? h('p', { class: 'small' }, claude) : null,
    limits && limits.history && limits.history.length > 1
      ? timeChart({ title: 'Weekly limit used', subtitle: 'Points of the Codex weekly window over this run (account-wide), from the run\'s monitor.',
        series: [{ key: 'used_percent', label: 'Used', color: 'var(--series-1)' }], points: limits.history, format: (value) => `${Math.round(value)}%`, max: 100 })
      : null);
}

// How many runs of the running step may go at once now (runner.adaptive_parallel: the runner's throttle.json), and
// whether a busy backend holds new runs until a probe is answered.
function throttleNote() {
  const throttle = usage && usage.throttle;
  if (!throttle) return null;
  const level = `${throttle.allowed} of at most ${throttle.ceiling} runs of step ${throttle.step} may run at once now; ${throttle.running} ${throttle.running === 1 ? 'runs' : 'run'}`
    + (throttle.restarting ? `, and ${plural(throttle.restarting, 'stopped run')} ${throttle.restarting === 1 ? 'waits' : 'wait'} to start again (before any new run)` : '');
  if (!throttle.held) {
    return note('info', h('strong', null, 'Adaptive parallel: '), `${level}. More are allowed as long as the backend is not busy (runner.adaptive_parallel).`);
  }
  const probe = throttle.probing ? 'a probe runs now' : throttle.next_probe ? `the next probe at ${fmt.time(throttle.next_probe)}` : 'a probe follows';
  return note('warn', h('strong', null, 'The backend is busy: no run starts. '),
    `${level}. Held since ${fmt.time(throttle.held_since)}${throttle.reason ? ` (${fmt.short(throttle.reason, 140)})` : ''}; ${probe}`
    + `${throttle.probes ? ` (${plural(throttle.probes, 'probe')} so far)` : ''}. `
    + 'The runs that run go on; new runs and restarts start once a probe (one tiny request with the base model) is answered.');
}

// Calls that failed for a reason that may pass and are tried again (the runner's waiting.json).
function waitingNote() {
  const waiting = usage && usage.waiting;
  if (!waiting || !waiting.calls || !waiting.calls.length) return null;
  const now = usage.now || Date.now() / 1000;
  const many = waiting.calls.length !== 1;
  return note('warn', h('strong', null, `Retrying: ${plural(waiting.calls.length, 'call')} failed for a reason that may pass and ${many ? 'are' : 'is'} tried again. `),
    `Since ${fmt.time(waiting.since)}${waiting.next_check ? `; next try ${fmt.time(waiting.next_check)}` : ''}. The time spent waiting counts neither against the problems' time limits nor as their time. `,
    'If the failure lasts past runner.retries.give_up_after_seconds, or when the usage limit is reached, the whole flow pauses with everything saved and Continue resumes it. ',
    waiting.retry_now ? 'Retry now was asked for; the run picks it up within a second or two.' : '',
    h('ul', { class: 'small', style: { margin: '6px 0', paddingLeft: '1.2em' } }, waiting.calls.slice(0, 12).map((call) => h('li', null,
      `${roleName(call).toLowerCase()} call${call.problem ? ' on ' + call.problem : ''}: ${call.attempts ? plural(call.attempts, 'attempt') + ', ' : ''}waiting for ${fmt.seconds(Math.max(0, now - (call.since || now)))}`
      + (call.last_error ? ` (${fmt.short(call.last_error, 140)})` : '')))),
    waiting.can_retry_now ? h('div', { class: 'row' }, button({ label: 'Retry now', icon: 'refresh', small: true, tip: 'Make every waiting call try again at once.',
      onClick: async () => {
        try {
          await post('/api/run/retry-now', { config: configPath() });
          toast('Asked the run to try the waiting calls again now.');
          loadUsage(true);
        } catch (error) { reportError(error); }
      } })) : null);
}

// The memory (RAM) of the run: now, the peak so far, every episode, and one episode by role.
function memoryPanel() {
  const memory = usage && usage.memory;
  if (!memory) return h('p', { class: 'small muted' }, 'No memory sample for this run: monitor.jsonl is written by run.py while a search runs.');
  const episodes = memory.episodes || [];
  const drawn = episodes.slice(0, 5).map((entry, index) => ({ key: entry.name, label: entry.label || entry.name, color: `var(--series-${index + 1})` }));
  const chosen = episode && episodes.some((entry) => entry.solver === episode.solver) ? episode : null;
  const select = h('select', { 'aria-label': 'Harness run to show by role', style: { width: 'auto', maxWidth: '100%' },
    tip: 'Show one harness run\'s memory by role over time, and who held it at its peak.', onchange: (event) => { loadEpisode(event.target.value); } },
  h('option', { value: '' }, 'Choose a harness run…'),
  episodes.filter((entry) => entry.solver).map((entry) => h('option', { value: entry.solver, selected: chosen && chosen.solver === entry.solver ? true : null }, entry.label || entry.name)));
  const stale = memory.age > 60;
  return h('div', { class: 'stack' },
    h('div', { class: 'tiles' },
      h('div', { class: 'tile', tip: 'The resident memory (RSS) of every process of the run: run.py, every harness program and its sandbox, every base model CLI and what they started. Shared pages count once per process, so this is an upper bound.' },
        h('div', { class: 'tile-label' }, stale ? 'Run total at the last sample' : 'Run total now'), h('div', { class: 'tile-value' }, fmt.mb(memory.run_total_mb)),
        h('div', { class: 'tile-sub' }, `${stale ? 'last sample ' + fmt.seconds(memory.age) + ' ago' : 'sampled every 10 s'} · run.py itself ${fmt.mb(memory.controller_mb)}`)),
      h('div', { class: 'tile' }, h('div', { class: 'tile-label' }, 'Peak so far'), h('div', { class: 'tile-value' }, fmt.mb(memory.peak_mb)),
        h('div', { class: 'tile-sub' }, memory.peak_at ? `at ${fmt.time(memory.peak_at)}` : '')),
      h('div', { class: 'tile' }, h('div', { class: 'tile-label' }, stale ? 'Harness runs at the last sample' : 'Harness runs now'), h('div', { class: 'tile-value' }, String((memory.current || []).length)),
        h('div', { class: 'tile-sub' }, `${plural(episodes.length, 'harness run')} sampled in this run`))),
    timeChart({ title: 'Memory over time', subtitle: 'The run\'s total and each harness run\'s (the first five; all of them are in the table below).',
      series: [{ key: 'run_total_mb', label: 'Run total', color: 'var(--ink-2)' }, ...drawn], points: memory.series, format: fmt.mb }),
    h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Harness run'), h('th', { class: 'num' }, 'Now'), h('th', { class: 'num' }, 'Peak'), h('th', null, 'Sampled'))),
      h('tbody', null, episodes.map((entry) => h('tr', { class: entry.solver ? 'clickable' : '', tabindex: entry.solver ? '0' : null,
        tip: entry.solver ? 'Show this harness run by role below.' : null, ...(entry.solver ? activate(() => loadEpisode(entry.solver)) : {}) },
      h('td', { class: 'small' }, entry.label || h('span', { class: 'mono' }, entry.name)),
      h('td', { class: 'num' }, entry.running && !stale ? fmt.mb(entry.current_mb) : entry.running ? `${fmt.mb(entry.current_mb)} (last sample)` : 'ended'), h('td', { class: 'num' }, fmt.mb(entry.peak_mb)),
      h('td', { class: 'small muted' }, `${fmt.time(entry.first)} to ${fmt.time(entry.last)}`)))))),
    h('div', { class: 'row' }, select),
    chosen ? episodeMemory(chosen.data) : null);
}

async function loadEpisode(solver) {
  if (!solver) { episode = null; drawUsage(); return; }
  episode = { solver, data: null };
  drawUsage();
  try {
    const data = await get('/api/memory', { config: configPath(), episode: solver });
    if (episode && episode.solver === solver) episode.data = data;
  } catch (error) {
    if (episode && episode.solver === solver) episode.data = { error: error.message };
  }
  drawUsage();
}

function drawUsage() {
  if (!cards) return;
  preserve(cards.spend, () => replace(cards.spend, usagePanel()));
  preserve(cards.limits, () => replace(cards.limits, limitsPanel()));
  preserve(cards.memory, () => replace(cards.memory, memoryPanel()));
}

// The whole run's tokens over time (the tokens card's chart), read with the other series: about once a minute.
function loadTimeline(requested) {
  get('/api/tokens', { config: requested, calls: '0' }).then((answer) => {
    if (requested !== configPath()) return;
    timeline = answer;
    signature = '';
    drawUsage();
  }).catch(() => { /* The chart waits for the next reading. */ });
}

// Polled every ~10 s while a search runs (the weekly limit and the in-flight estimates move all the time).
export async function loadUsage(force) {
  if (!configPath() || (!force && Date.now() - usageAt < (isLive() ? 9000 : 60000))) return;
  usageAt = Date.now();
  const mine = (usageRequest += 1);
  const requested = configPath();
  const series = force || !usage || Date.now() - seriesAt > 55000;
  try {
    const answer = await get('/api/usage', { config: requested, series: series ? '1' : '0' });
    if (mine !== usageRequest || requested !== configPath()) return;  // A newer request, or another workflow file, has taken over.
    if (answer.series === false && usage) {
      if (answer.limits && usage.limits) answer.limits.history = usage.limits.history;
      if (answer.memory && usage.memory) answer.memory.series = usage.memory.series;
    } else seriesAt = Date.now();
    usage = answer;
    if (series) loadTimeline(requested);
    if (episode && episode.data && isLive()) {
      get('/api/memory', { config: requested, episode: episode.solver }).then((data) => {
        if (episode && requested === configPath()) { episode.data = data; drawUsage(); }
      }).catch(() => {});
    }
    const now = JSON.stringify([usage.totals, usage.in_flight, usage.waiting, usage.throttle, usage.limits && [usage.limits.codex, usage.limits.burn_per_hour, usage.limits.attribution], usage.memory && usage.memory.t, series]);
    if (cards && now !== signature) {
      signature = now;
      drawUsage();
    }
  } catch (error) { /* shown elsewhere */ }
}

