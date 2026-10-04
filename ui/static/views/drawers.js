// Side panels shared by several pages: one model call in full, and one evaluation in full.

import { get } from '../api.js';
import {
  h, button, badge, note, replace, fmt, tabs, kv, codeBlock, jsonBlock, document_, openDialog, reportError, spinner, emptyState, preserve,
} from '../ui.js';
import { configPath, navigate, callNotes } from '../store.js';

// The judge's categories (judge/critic.py), and the one run.py gives a harness that returned no proof.
// [class, glyph, label]: the glyph and the label say it without relying on colour.
export const CATEGORY = {
  PASS: ['pass', '✓', 'Pass'],
  PASS_WITH_FIX: ['fix', '✎', 'Pass with fix'],
  REJECT: ['zero', '✗', 'Rejected'],
  HARNESS_FAILURE: ['fail', '!', 'Harness failed'],
};

// What each category means, for legends and tooltips.
export const MEANING = {
  PASS: 'the judge passed the proof as it was: solved, score 1',
  PASS_WITH_FIX: 'the judge passed the proof after fixing it: solved, score 1',
  REJECT: 'the judge rejected the proof: score 0',
  HARNESS_FAILURE: 'the harness returned no proof (an error or the time limit): score 0, not judged',
};

// One row of glyphs that explains the categories, with any extra [class, glyph, text] entries after them.
export function legend(...extra) {
  const entries = Object.entries(CATEGORY).map(([key, [cls, mark, label]]) => [cls, mark, `${label}: ${MEANING[key]}`]);
  return h('div', { class: 'legend-row' }, [...entries, ...extra].map(([cls, mark, text]) => h('span', null, glyph({ cls, glyph: mark }), text)));
}

// The look of one (harness, problem) evaluation: class, glyph and a label that never relies on colour.
export function verdict(cell) {
  if (cell.state === 'scored' || cell.category) {
    const [cls, mark, label] = CATEGORY[cell.category] || ['zero', '?', cell.category || 'Scored'];
    return { cls, glyph: mark, label, score: cell.score };
  }
  if (cell.interrupted) return { cls: 'wait', glyph: '‖', label: 'Interrupted' };
  if (cell.state === 'solving' || cell.state === 'starting') return { cls: 'run', glyph: '…', label: cell.calls ? `Solving (call ${cell.calls})` : 'Solving' };
  if (cell.state === 'judging') return { cls: 'run', glyph: '…', label: cell.judge_attempts > 1 ? 'Judging (second attempt)' : 'Judging' };
  if (cell.state === 'solver_error') return { cls: 'fail', glyph: '!', label: 'Infrastructure failure' };
  if (cell.state === 'judge_error') return { cls: 'fail', glyph: '!', label: 'Judge failed' };
  return { cls: 'wait', glyph: '·', label: 'Queued' };
}

export function glyph(view) {
  return h('span', { class: 'glyph ' + view.cls, 'aria-hidden': 'true' }, view.glyph);
}

// Calls per student model of one evaluation, e.g. "gpt-6.1-sol 12, claude-opus-5-5 2"; models that made
// no call are left out. `models` is {name: {calls, cost_usd}} as the scanner reports it.
export function modelCalls(models) {
  const used = Object.entries(models || {}).filter(([, entry]) => entry && entry.calls);
  return used.map(([name, entry]) => `${name} ${entry.calls}`).join(', ');
}

// retried: a failed student call that runtime tried again in a later call (normal when that one succeeded);
// retrying: one it waits to try again.
const STATUS = {
  ok: ['good', 'Completed'], running: ['accent live', 'Running'], error: ['bad', 'Failed'],
  interrupted: ['warn', 'Interrupted'], retried: ['warn', 'Failed, retried'], retrying: ['warn live', 'Failed, retry pending'],
};

export function statusName(status) {
  return (STATUS[status] || ['', String(status || 'unknown')])[1];
}

export function statusBadge(status) {
  return badge(statusName(status), (STATUS[status] || [''])[0]);
}

const ROLE = { proposer: 'Proposer', student: 'Student', judge: 'Judge' };

export function roleName(kind) {
  return ROLE[kind] || kind;
}

// 'solver-001/call-006' -> 'call 6'; 'judge-001/attempt-2' -> 'critic, second attempt'.
export function stepName(call) {
  const sub = String(call.sub || '');
  let match = sub.match(/^solver-(\d+)\/call-(\d+)$/);
  if (match) return `call ${Number(match[2])}` + (Number(match[1]) > 1 ? `, harness run ${Number(match[1])}` : '');
  match = sub.match(/^proposal-(\d+)$/);
  if (match) return `proposal attempt ${Number(match[1])}`;
  match = sub.match(/^call-(\d+)$/);
  if (match) return `call ${Number(match[1])}`;
  match = sub.match(/^(?:judge-(\d+)\/)?attempt-(\d+)$/);
  if (match) {
    return (Number(match[2]) > 1 ? 'critic, second attempt' : 'critic')
      + (match[1] && Number(match[1]) > 1 ? `, review ${Number(match[1])}` : '');
  }
  return sub;
}

// Where a call went: the provider and the program that carried it.
function routeName(call) {
  return [call.provider, call.via].filter(Boolean).join(' · ');
}

// How far the token figures of a call can be trusted, in a few words; '' when they are the recorded totals.
function usageMark(call) {
  if (!call.usage) return '';
  if (call.usage_lower_bound) return 'lower bound';
  return call.usage_partial ? 'read from the event stream' : '';
}

// A stable name on a control lets ui.preserve() put keyboard focus back on it after its section was redrawn.
export function named(element, name) {
  if (element && !element.dataset.focus) element.dataset.focus = name;
  return element;
}

function usageTable(record) {
  const usage = record.usage;
  if (!usage) {
    return note('info', 'No token usage is recorded for this call' + (
      record.status === 'running' ? ' yet: the CLI reports it when the session ends.'
        : ': it failed or was stopped before any was reported. Whatever it used is missing from the totals.'));
  }
  const rows = [
    ['Input, total', usage.input, 'Everything the model read across all requests of this session'],
    ['of which new', usage.fresh, 'Billed at the full input price'],
    ['of which read from cache', usage.cached, 'Repeated context, billed at the cached-input price'],
    ['of which written to cache', usage.cache_write, 'Context stored for reuse, billed at the cache-write price'],
    ['Output', usage.output, record.backend === 'claude' ? 'Text, tool calls and thinking generated by the model' : 'Includes the reasoning tokens below'],
    ['of which reasoning', usage.reasoning, 'Reported separately by Codex only'],
    ['Total', usage.total, 'Input total plus output'],
  ];
  const lower = record.usage_lower_bound || record.usage_partial;
  return h('div', { class: 'table-wrap' }, h('table', null,
    h('thead', null, h('tr', null, h('th', null, 'Tokens'), h('th', { class: 'num' }, lower ? 'Count, at least' : 'Count'), h('th', null, 'Meaning'))),
    h('tbody', null, rows.filter((row) => row[1] !== null && row[1] !== undefined).map((row) =>
      h('tr', null, h('td', null, row[0]), h('td', { class: 'num' }, fmt.int(row[1])), h('td', { class: 'muted' }, row[2]))))));
}

// What a call cost, and at which prices: the student's prices in the workflow, or Claude Code's own report.
function costNote(record) {
  if (record.cost === null || record.cost === undefined) return null;
  const price = record.price || {};
  const source = { call: 'the prices this student was given in the workflow', workflow: 'the workflow\'s prices for this model', default: 'run.py\'s default prices for this backend' }[record.price_source] || 'the workflow\'s prices';
  const rates = ['input', 'cached_input', 'cache_write', 'output'].map((key) => (price[key] === undefined ? '-' : `$${price[key]}`)).join(' / ');
  return note('info', h('strong', null, `Cost: ${fmt.money(record.cost)}. `),
    record.cost_source === 'reported'
      ? 'This is the cost Claude Code reported for its own call.'
      : `Worked out from the tokens at ${source}: ${rates} per million input, cached input, cache-write and output tokens.`,
    ' On a subscription it is not what you are billed.');
}

async function showFile(path, name) {
  try {
    const data = await get('/api/file', { path });
    const language = name.endsWith('.json') ? 'json' : name.endsWith('.py') ? 'python' : '';
    let text = data.text;
    if (language === 'json') {
      try { text = JSON.stringify(JSON.parse(text), null, 2); } catch (error) { /* keep as is */ }
    }
    openDialog({
      title: name,
      body: h('div', { class: 'stack' },
        h('div', { class: 'small muted mono' }, data.path),
        data.more ? note('info', `Showing the first ${fmt.bytes(data.text.length)} of ${fmt.bytes(data.size)}.`) : null,
        codeBlock(text, { language, wrap: true, label: name, name })),
    });
  } catch (error) {
    reportError(error);
  }
}

function viewButton(path, name, tip) {
  return button({ label: 'View', small: true, kind: 'ghost', icon: 'eye', tip: tip || `Show the contents of ${name}.`, onClick: () => showFile(path, name) });
}

function timelineView(record, detail) {
  const holder = h('div', { class: 'stack' });
  const list = h('div');
  let filter = 'all';
  let entries = [];
  let total = 0;
  const filters = [
    ['all', 'Everything', 'Show every event of the session in order.'],
    ['out', 'Returned to the model', 'Only what was sent back to the provider during the session: tool results such as file contents and command output.'],
    ['in', 'From the model', 'Only what the model produced: messages, tool calls and reasoning.'],
    ['tool', 'Tool calls', 'Only the tools the model asked to run, with their results.'],
    ['reasoning', 'Reasoning', 'Only the reasoning text the CLI exposed.'],
  ];
  const match = (entry) => filter === 'all'
    || (filter === 'out' && entry.dir === 'out')
    || (filter === 'in' && entry.dir === 'in')
    || (filter === 'tool' && (entry.kind === 'tool_call' || entry.kind === 'tool_result'))
    || (filter === 'reasoning' && entry.kind === 'reasoning');
  const draw = () => {
    const shown = entries.filter(match);
    replace(list, shown.length ? shown.map((entry) => {
      const mark = entry.dir === 'out' ? '↑' : entry.dir === 'in' ? '↓' : '·';
      const text = h('pre', null, entry.text);
      const more = entry.len > entry.text.length
        ? button({ label: `Show all ${fmt.int(entry.len)} characters`, small: true, kind: 'ghost', tip: 'Load the complete event from the saved stream.',
          onClick: async () => {
            try {
              const data = await get('/api/call/line', { config: configPath(), id: record.id, line: entry.line });
              openDialog({ title: entry.title, body: codeBlock(data.text, { language: 'json', wrap: true, label: `stdout.jsonl line ${entry.line}` }) });
            } catch (error) { reportError(error); }
          } })
        : null;
      return h('div', { class: 'entry ' + entry.dir },
        h('div', { class: 'entry-mark', tip: entry.dir === 'out' ? 'Sent to the provider' : entry.dir === 'in' ? 'Produced by the model' : 'Session event' }, mark),
        h('div', null,
          h('div', { class: 'entry-head' }, h('strong', null, entry.title),
            entry.partial ? badge('unfinished', 'warn') : null,
            entry.failed ? badge('error', 'bad') : null,
            h('span', { class: 'tiny muted' }, `stdout.jsonl:${entry.line} · ${fmt.int(entry.len)} chars`)),
          entry.text ? text : null, more));
    }) : emptyState('Nothing here', 'No event of this kind in the session.'));
  };
  const bar = h('div', { class: 'row' });
  const drawBar = () => preserve(bar, () => replace(bar, filters.map(([id, label, tip]) =>
    named(button({ label, small: true, tip, pressed: filter === id, onClick: () => { filter = id; drawBar(); draw(); } }), 'show-' + id))));
  const load = async (offset) => {
    const data = await get('/api/call/timeline', { config: configPath(), id: record.id, offset });
    entries = entries.concat(data.entries);
    total = data.total;
    draw();
    preserve(footer, () => replace(footer, entries.length < total
      ? named(button({ label: `Load more (${fmt.int(total - entries.length)} left)`, tip: 'Load the next events of this session.', onClick: () => load(entries.length).catch(reportError) }), 'more')
      : h('span', { class: 'small muted' }, `${fmt.int(total)} events`)));
  };
  const footer = h('div', { class: 'pager' });
  drawBar();
  const stats = detail.stream;
  const queries = (stats && stats.web_queries) || [];
  holder.append(
    stats ? h('p', { class: 'small muted' },
      `${fmt.int(stats.tool_calls)} tool call${stats.tool_calls === 1 ? '' : 's'}`,
      Object.keys(stats.tools || {}).length ? ' (' + Object.entries(stats.tools).map(([name, count]) => `${name} ×${count}`).join(', ') + ')' : '',
      ` · ${fmt.int(stats.sent_chars)} characters of tool results returned to the model · ${fmt.int(stats.received_chars)} characters produced by the model`) : null,
    queries.length ? note('info', h('strong', null, 'Hosted web search queries: '), queries.join(' · '),
      record.backend === 'claude' ? null : h('div', { class: 'small', style: { marginTop: '4px' } },
        'The search itself runs on the provider\'s side. The event stream holds these queries; the pages and snippets the model was given appear below only when the CLI reports them.')) : null,
    bar, list, footer);
  load(0).catch((error) => replace(list, note('bad', error.message)));
  return holder;
}

// Where a call could read and write, and whether it had the network: request.json's access record, in plain
// words (ledger.access_of).
function accessView(access) {
  if (!access || !Array.isArray(access.summary) || !access.summary.length) return note('info', 'This call records no sandbox.');
  const list = (title, items) => (Array.isArray(items) && items.length
    ? h('div', null, h('h3', null, title), h('ul', { class: 'small mono', style: { margin: '4px 0 0', paddingLeft: '1.2em' } }, items.map((item) => h('li', null, String(item)))))
    : null);
  return h('div', { class: 'stack' },
    h('ul', { style: { margin: '0', paddingLeft: '1.2em' } }, access.summary.map((line) => h('li', null, line))),
    kv([
      ['Working folder', access.workspace ? h('span', { class: 'mono small' }, access.workspace) : null],
      ['Working folder access', access.workspace_access || null],
      ['Network', access.network === true ? 'on' : access.network === false ? 'off' : null],
    ]),
    list('Folders it was given to read', access.read),
    list('Folders it could write', access.write),
    list('Folders it could read but not change', access.read_only),
    list('Folders it may not read', access.hidden),
    Array.isArray(access.system) && access.system.length
      ? h('details', null, h('summary', null, `System and tool folders it could read (${access.system.length})`),
        h('ul', { class: 'small mono', style: { margin: '4px 0 0', paddingLeft: '1.2em' } }, access.system.map((item) => h('li', null, String(item)))))
      : null);
}

// What a critic call came to: the review (judge-NNN) it belongs to, as the judge recorded it.
function judgeOutcome(review, record) {
  if (!review) return null;
  const view = review.category ? verdict({ state: 'scored', category: review.category }) : null;
  const failed = Array.isArray(review.failed_attempts) ? review.failed_attempts : [];
  return h('div', { class: 'card stack' },
    h('div', { class: 'row' }, h('h3', null, 'What the judge made of it'),
      view ? [glyph(view), h('strong', null, view.label)] : review.error ? badge('no verdict', 'bad') : badge('no verdict yet', 'warn'),
      record.verdict ? badge('this attempt gave the verdict', 'good') : null),
    kv([
      ['Verdict', review.verdict || null],
      ['Edits', review.edits || null],
      ['Attempts', review.attempts],
      ['Review folder', review.folder ? h('span', { class: 'mono small' }, review.folder) : null],
    ]),
    review.bugs ? h('div', null, h('h3', null, 'Bugs the judge reported'), h('p', { class: 'small', style: { whiteSpace: 'pre-wrap' } }, review.bugs)) : null,
    failed.length ? note('warn', h('strong', null, 'Answers the judge could not use: '), failed.map((item) => `attempt ${item.attempt}: ${item.error}`).join('; ')) : null,
    review.error ? note('bad', h('strong', null, 'The review failed: '), review.error) : null);
}

// The harness run a student call belongs to (solver-NNN/result.json and launch.json).
function episodeView(episode) {
  if (!episode) return null;
  const limits = episode.limits || {};
  return h('div', { class: 'card stack' },
    h('h3', null, 'The harness run this call belongs to'),
    kv([
      ['Status', episode.status || 'still running, or cut off'],
      ['Error', episode.error],
      ['Student calls', episode.calls],
      ['Time', episode.seconds !== null && episode.seconds !== undefined ? fmt.seconds(episode.seconds) : null],
      ['Cost', episode.cost !== null && episode.cost !== undefined ? fmt.money(episode.cost) : null],
      ['Sandbox', episode.sandbox === 'codex' ? 'codex sandbox (the harness could write only its work folder)' : episode.sandbox === 'none' ? 'none: the harness ran unsandboxed' : episode.sandbox],
      ['Effort configured for this student', episode.configured_effort],
      ['Limits', [limits.max_calls ? `${limits.max_calls} calls` : 'no call limit', limits.problem_timeout_seconds ? `${fmt.seconds(limits.problem_timeout_seconds)} per problem` : 'no time limit',
        limits.max_parallel_calls ? `${limits.max_parallel_calls} at a time` : null].filter(Boolean).join(', ')],
      ['Folder', episode.folder ? h('span', { class: 'mono small' }, episode.folder) : null],
    ]),
    (episode.warnings || []).length ? note('warn', h('strong', null, 'Warnings: '), episode.warnings.join(' ')) : null);
}

function settingsTable(settings) {
  if (!settings) return null;
  return kv([
    ['Role', settings.role],
    ['Backend', settings.backend],
    ['Model', settings.model],
    ['Effort', settings.effort],
    ['Reasoning summary', settings.reasoning_summary],
    ['Timeout', settings.timeout_seconds ? fmt.seconds(settings.timeout_seconds) : settings.timeout_seconds === 0 ? 'none' : null],
    ['Tools', Array.isArray(settings.tools) ? (settings.tools.length ? settings.tools.join(', ') : 'none') : null],
    ['Ultracode', typeof settings.ultracode === 'boolean' ? (settings.ultracode ? 'on (sub-agents allowed)' : 'off') : null],
    ['Hosted web search', settings.web_search],
    ['Context compaction at', settings.compact_tokens ? `${fmt.int(settings.compact_tokens)} tokens` : null],
    ['Output schema', settings.output_schema ? h('span', { class: 'mono small' }, settings.output_schema) : null],
  ]);
}

export async function openCall(id) {
  const body = h('div', { class: 'stack' }, spinner('Loading the call'));
  const panel = openDialog({ title: 'Model call', drawer: true, body });
  let detail;
  try {
    detail = await get('/api/call', { config: configPath(), id });
  } catch (error) {
    replace(body, note('bad', error.message));
    return panel.closed;
  }
  const record = detail.record || {};
  const files = detail.files || [];
  const judge = record.kind === 'judge';
  panel.dialog.querySelector('h2').textContent = `${roleName(record.kind)} call` + (record.kind === 'student' && record.student ? ` (student ${record.student})` : '');
  const where = [
    record.iteration ? `round ${record.iteration}` : null,
    record.harness, record.role || null, record.problem || null, stepName(record),
  ].filter(Boolean).join(' · ');
  const mark = usageMark(record);
  let tab = 'sent';
  const content = h('div');
  const tabBox = h('div');
  const paint = () => {
    replace(tabBox, tabs([
      { id: 'sent', label: 'Sent', tip: 'What left this machine for this call: the prompt piped to the CLI.' },
      { id: 'timeline', label: 'Timeline', count: detail.stream ? detail.stream.entries : undefined, tip: 'Every event of the session: reasoning, tool calls, and the tool results that were returned to the model.' },
      { id: 'received', label: 'Received', tip: judge ? 'What the critic answered, and what the judge made of it.' : 'What the model answered.' },
      { id: 'usage', label: 'Tokens and cost', tip: 'Token usage as reported by the CLI, and what it cost.' },
      { id: 'access', label: 'Sandbox', tip: 'Where this call could read and write, and whether it had the network.' },
      { id: 'settings', label: 'Settings', tip: 'The model, effort, tools and command line used for this call.' },
      { id: 'files', label: 'Files', count: files.length, tip: 'The raw files this call left on disk.' },
    ], tab, (next) => { tab = next; draw(); }));
    if (tab === 'sent') {
      const prompt = detail.prompt || '';
      replace(content, h('div', { class: 'stack sent' },
        h('h3', null, 'Prompt: the exact text piped to the CLI'),
        detail.prompt_truncated ? note('warn', `Showing the first ${fmt.bytes(prompt.length)} of ${fmt.bytes(detail.prompt_bytes)}. Open prompt.txt under Files for the rest.`) : null,
        codeBlock(prompt, { wrap: true, label: 'prompt.txt', name: 'prompt.txt' }),
        detail.prompt_sha256 ? h('p', { class: 'tiny muted mono' }, 'sha256 ', detail.prompt_sha256) : null,
        judge && detail.settings && detail.settings.output_schema
          ? note('info', 'The answer had to be one JSON object matching the critic\'s schema, which was passed with --output-schema. ', viewButton(detail.settings.output_schema, 'schema.json', 'Show the schema this call had to answer in.'))
          : null,
        detail.stream && detail.stream.sent_chars
          ? note('info', `During the session ${fmt.int(detail.stream.sent_chars)} more characters were returned to the model as tool results (file contents, command output). `,
            button({ label: 'See them in the Timeline', small: true, tip: 'Open the Timeline tab.', onClick: () => { tab = 'timeline'; draw(); } }))
          : null,
      ));
    } else if (tab === 'timeline') {
      replace(content, timelineView(record, detail));
    } else if (tab === 'received') {
      replace(content, h('div', { class: 'stack received' },
        detail.error ? note('bad', h('strong', null, 'Recorded error: '), detail.error.error || JSON.stringify(detail.error)) : null,
        record.note ? note('warn', record.note) : null,
        detail.response ? document_(detail.response, { label: 'Final response (response.txt)', name: 'response.txt' })
          : note('info', record.status === 'running' ? 'The session is still running; the final response is written when it ends.' : 'This call did not produce a final response.'),
        judge ? judgeOutcome(detail.judge, record) : null,
        detail.reasoning ? h('details', null, h('summary', null, 'Reasoning text exposed by the CLI (reasoning.md)'), document_(detail.reasoning, { label: 'reasoning.md' })) : null,
        detail.stderr ? h('details', null, h('summary', null, `Standard error (${fmt.bytes(detail.stderr_bytes)})`), codeBlock(detail.stderr, { wrap: true, label: 'stderr.txt' })) : null));
    } else if (tab === 'usage') {
      const raw = detail.usage_raw;
      replace(content, h('div', { class: 'stack' },
        usageTable(record),
        record.usage && record.usage_lower_bound ? note('warn', h('strong', null, 'A lower bound. '),
          'The session ended before the CLI reported its totals, so these numbers were added up from the requests in its saved event stream. The real usage is at least this much.') : null,
        record.usage && record.usage_partial && !record.usage_lower_bound ? note('info', h('strong', null, 'Read from the event stream. '),
          'runtime never wrote the usage of this call (usage.json), because the call failed or was stopped first. These are the CLI\'s own totals, taken from the saved stream (stdout.jsonl).') : null,
        costNote(record),
        raw !== null && raw !== undefined ? jsonBlock(raw, 'usage as reported') : null));
    } else if (tab === 'access') {
      replace(content, accessView(detail.access));
    } else if (tab === 'settings') {
      const launch = detail.launch
        ? [codeBlock((detail.launch.command || []).join('\n'), { wrap: true, label: 'command line, one argument per line' }),
          kv([['Working directory', h('span', { class: 'mono small' }, detail.launch.cwd)], ['Timeout', detail.launch.timeout_seconds ? fmt.seconds(detail.launch.timeout_seconds) : 'none']])]
        : [];
      replace(content, h('div', { class: 'stack' },
        settingsTable(detail.settings),
        episodeView(detail.episode),
        launch,
        detail.request ? jsonBlock(detail.request, 'requested settings (request.json)') : null,
        detail.warnings ? jsonBlock(detail.warnings, 'non-fatal warnings (warnings.json)') : null));
    } else {
      replace(content, files.length ? h('div', { class: 'table-wrap' }, h('table', null,
        h('thead', null, h('tr', null, h('th', null, 'File'), h('th', { class: 'num' }, 'Size'), h('th', null, ''))),
        h('tbody', null, files.map((file) => h('tr', null,
          h('td', { class: 'mono' }, file.name), h('td', { class: 'num' }, fmt.bytes(file.size)),
          h('td', null, viewButton(file.path, file.name)))))))
        : note('info', 'This folder holds no file.'));
    }
  };
  // Redrawn inside preserve(), so the tab or button that was just pressed with the keyboard keeps the focus.
  const draw = () => preserve(body, paint);
  replace(body,
    h('div', { class: 'row' },
      statusBadge(record.status), record.unreadable ? badge('not fully readable', 'warn', 'alert') : null,
      routeName(record) ? badge(routeName(record), record.fake ? 'info' : '') : null,
      record.model ? badge(record.model + (record.effort ? ' · ' + record.effort : '')) : null,
      record.verdict ? badge('verdict: ' + verdict({ state: 'scored', category: record.verdict }).label, 'good') : null),
    kv([
      ['Belongs to', where],
      ['Started', record.started ? fmt.full(record.started) : null],
      ['Duration', record.seconds !== null && record.seconds !== undefined ? fmt.seconds(record.seconds) : record.status === 'running' ? 'still running' : null],
      ['Tokens', record.usage
        ? `${fmt.int(record.usage.input)} in (${fmt.int(record.usage.cached)} from cache) · ${fmt.int(record.usage.output)} out` + (mark ? ` (${mark})` : '')
        : null],
      ['Cost', record.cost !== null && record.cost !== undefined ? fmt.money(record.cost) + (mark ? ` (${mark})` : '') : null],
      ['Turns', record.turns],
      ['Hosted web searches', record.web_searches],
      ['Folder', h('span', { class: 'mono small' }, record.path)],
    ]),
    record.error ? note(record.status === 'retried' ? 'warn' : 'bad', h('strong', null, 'Error: '), record.error) : null,
    callNotes(record),
    (detail.notes || []).map((text) => note('info', text)),
    tabBox, content);
  draw();
  return panel.closed;
}

// ------------------------------------------------------------------ one evaluation
// The ledger id of a call in an evaluation folder: m:<harness>/<problem folder>/<evaluation folder>/...
function callId(dir, ...parts) {
  return 'm:' + [...String(dir).split(/[\\/]/).filter(Boolean).slice(-3), ...parts].join('/');
}

const CALL_STATE = { ok: ['completed', 'good'], error: ['failed', 'bad'], interrupted: ['interrupted', 'warn'], unfinished: ['no end recorded', 'warn'] };

function callButtons(calls, open, what) {
  if (!calls.length) return h('span', { class: 'small muted' }, `No ${what} call was made.`);
  return h('div', { class: 'row' }, calls.map((call) => {
    const state = CALL_STATE[call.state] || [call.state, ''];
    return button({
      label: `${call.name}${call.model ? ' · ' + call.model : ''}${call.seconds !== null && call.seconds !== undefined ? ' · ' + fmt.seconds(call.seconds) : ''}`,
      small: true, icon: call.state === 'ok' ? 'ledger' : 'alert',
      tip: `Open ${call.name} (${state[0]}): the prompt, the timeline, the reply, tokens and cost.`, onClick: () => open(call),
    });
  }));
}

function solverView(solver, dir) {
  const result = solver.result || {};
  const status = solver.interrupted ? badge('interrupted', 'warn')
    : solver.result ? badge(result.status, result.status === 'ok' ? 'good' : 'bad') : badge('no result: running, or cut off', 'warn');
  const limits = solver.limits || {};
  return h('div', { class: 'card stack' },
    h('div', { class: 'row' }, h('h3', null, solver.name), status,
      result.seconds !== undefined ? h('span', { class: 'small muted' }, fmt.seconds(result.seconds)) : null,
      result.cost_usd !== undefined ? h('span', { class: 'small muted' }, fmt.money(result.cost_usd)) : null),
    solver.interrupted ? note('warn', 'This harness run was stopped or cancelled before it returned. It is not a failure: a resumed search runs the harness on this problem again.') : null,
    !solver.interrupted && result.error ? note('bad', h('strong', null, result.status === 'infrastructure_error' ? 'Infrastructure failure (unscored): ' : 'The harness failed: '), result.error) : null,
    solver.warnings.length ? note('warn', h('strong', null, 'Warnings: '), solver.warnings.join(' ')) : null,
    kv([
      ['Students', solver.students.map((student) => `${student.model} (${student.backend}, effort ${student.effort})`).join('; ')],
      ['Sandbox', solver.sandbox === 'codex' ? 'codex sandbox: the harness could write only its work folder' : solver.sandbox === 'none' ? 'none: the harness ran unsandboxed' : solver.sandbox],
      ['Limits', [limits.max_calls ? `${limits.max_calls} calls` : 'no call limit', limits.problem_timeout_seconds ? `${fmt.seconds(limits.problem_timeout_seconds)}` : 'no time limit',
        limits.max_parallel_calls ? `${limits.max_parallel_calls} at a time` : null].filter(Boolean).join(', ')],
      ['Started', solver.started ? fmt.full(solver.started) : null],
    ]),
    h('div', null, h('h3', null, `Student calls (${solver.calls.length})`), callButtons(solver.calls, (call) => openCall(callId(dir, solver.name, call.name)), 'student')),
    h('div', null, h('h3', null, `Work folder: the trajectory (${solver.work.length} file${solver.work.length === 1 ? '' : 's'})`),
      solver.work.length ? h('div', { class: 'table-wrap' }, h('table', null,
        h('tbody', null, solver.work.map((file) => h('tr', null,
          h('td', { class: 'mono small' }, file.name), h('td', { class: 'num' }, fmt.bytes(file.size)), h('td', null, viewButton(file.path, file.name)))))))
        : h('p', { class: 'small muted' }, 'The harness left no file in its work folder.')),
    h('details', null, h('summary', null, `Harness log (harness.log, ${fmt.bytes(solver.log_bytes)})`),
      solver.log ? codeBlock(solver.log, { wrap: true, label: 'harness.log', name: 'harness.log' }) : h('p', { class: 'small muted' }, 'The harness printed nothing.'),
      solver.log_truncated ? h('div', { class: 'row' }, viewButton(solver.log_path, 'harness.log', 'Show the whole log.')) : null));
}

function reviewView(review, dir) {
  const result = review.result;
  const view = result && result.category ? verdict({ state: 'scored', category: result.category }) : null;
  return h('div', { class: 'card stack' },
    h('div', { class: 'row' }, h('h3', null, review.name),
      view ? [glyph(view), h('strong', null, view.label)] : review.interrupted ? badge('interrupted', 'warn') : review.error ? badge('failed', 'bad') : badge('no verdict yet', 'warn')),
    review.interrupted ? note('warn', 'This review was stopped before it gave a verdict. It is not a failure: a resumed search judges the same proof again, without solving again.') : null,
    review.error ? note('bad', h('strong', null, 'The judge failed twice: '), review.error.error || JSON.stringify(review.error)) : null,
    result ? kv([['Verdict', result.verdict], ['Edits', result.edits], ['Attempts', result.attempts], ['Model', [result.model, result.effort].filter(Boolean).join(' · ')]]) : null,
    h('div', null, h('h3', null, 'Critic calls'), callButtons(review.attempts, (call) => openCall(callId(dir, review.name, call.name)), 'critic')),
    review.attempts.filter((call) => call.error).map((call) => note('warn', `${call.name}: ${call.error}`)));
}

export async function openEvaluation(dir) {
  const body = h('div', { class: 'stack' }, spinner('Loading the evaluation'));
  const panel = openDialog({ title: 'Evaluation', drawer: true, body });
  let detail;
  try {
    detail = await get('/api/evaluation', { config: configPath(), dir });
  } catch (error) {
    replace(body, note('bad', error.message));
    return panel.closed;
  }
  const info = detail.evaluation || {};
  const result = detail.result;
  const judged = detail.verdict || {};
  panel.dialog.querySelector('h2').textContent = `${info.harness || ''} on ${info.problem_id || ''}`;
  const view = result ? verdict({ state: 'scored', category: result.category, score: result.score }) : null;
  const models = {};
  for (const [name, entry] of Object.entries((result && result.usage) || {})) models[name] = entry;
  let tab = 'verdict';
  const content = h('div');
  const tabBox = h('div');
  const paint = () => {
    replace(tabBox, tabs([
      { id: 'verdict', label: 'Verdict', tip: 'What the judge decided and the bugs it reported (verdict.json), as the proposer reads them.' },
      { id: 'proof', label: 'Proof', count: detail.fixed_proof ? 2 : undefined, tip: 'The proof the harness returned, and the judge\'s fixed version when it fixed it.' },
      { id: 'problem', label: 'Problem', tip: 'The problem statement given to the harness and to the judge.' },
      { id: 'run', label: 'Harness run', count: detail.solvers.length, tip: 'Every run of the harness on this problem: its student calls, its log and the files it left (the trajectory).' },
      { id: 'judge', label: 'Judge', count: detail.judges.length, tip: 'Every review of the proof: the critic calls and what each returned.' },
    ], tab, (next) => { tab = next; draw(); }));
    if (tab === 'verdict') {
      replace(content, h('div', { class: 'stack' },
        result && result.category === 'HARNESS_FAILURE'
          ? note('bad', h('strong', null, 'The harness did not return a proof: '), result.error || 'no error text recorded', '. It scored 0 without a judge call.') : null,
        result && result.category === 'PASS_WITH_FIX'
          ? note('info', h('strong', null, 'The judge fixed the proof and passed it. '), 'Both versions are under Proof.') : null,
        detail.verdict ? h('div', { class: 'stack' },
          kv([['Verdict', judged.verdict], ['Edits', judged.edits], ['Score', judged.score]]),
          judged.bugs ? h('div', null, h('h3', null, 'Bugs the judge reported'), h('p', { style: { whiteSpace: 'pre-wrap' } }, judged.bugs))
            : h('p', { class: 'small muted' }, 'The judge reported no bug.'),
          h('p', { class: 'tiny muted' }, 'This is verdict.json, the judge\'s feedback that run.py keeps in memory for the proposer.'))
          : result ? null : note('info', 'Not judged yet.'),
        detail.judge_hidden ? note('info', h('strong', null, 'The judge\'s own records are not shown. '),
          `They are in ${detail.judge_hidden}, in a run folder this workflow file does not name.`) : null));
    } else if (tab === 'proof') {
      replace(content, detail.solution
        ? h('div', { class: 'stack' },
          document_(detail.solution, { label: 'solution.md, as returned by the harness', name: 'solution.md' }),
          detail.fixed_proof ? h('div', null, h('h3', null, 'The judge\'s fixed proof'),
            document_(detail.fixed_proof, { label: 'judge-fixed-proof.md', name: 'judge-fixed-proof.md' })) : null)
        : note('info', 'No proof was produced for this evaluation.'));
    } else if (tab === 'problem') {
      replace(content, document_(detail.problem, { label: 'problem.md', name: 'problem.md' }));
    } else if (tab === 'run') {
      replace(content, h('div', { class: 'stack' },
        detail.solvers.length ? detail.solvers.map((solver) => solverView(solver, detail.dir)) : note('info', 'The harness has not been run on this problem yet.'),
        button({ label: 'Show all calls of this evaluation in the ledger', icon: 'ledger',
          tip: 'Open the LLM ledger filtered to this harness, this problem and the round it was evaluated in.',
          onClick: () => { panel.close(); navigate('ledger', { harness: info.harness, problem: info.problem_id, comparison: info.comparison }); } })));
    } else {
      replace(content, h('div', { class: 'stack' },
        detail.judge_hidden ? note('info', `The judge's records are in ${detail.judge_hidden}, in a run folder this workflow file does not name, so they are not shown.`) : null,
        detail.judges.length ? detail.judges.map((review) => reviewView(review, detail.dir))
          : result && result.category === 'HARNESS_FAILURE' ? note('info', 'A harness that returns no proof is not judged.')
            : detail.judge_hidden ? null : note('info', 'The proof has not been judged yet.'),
        detail.judge_dir ? h('p', { class: 'tiny muted mono' }, 'Judge records: ', detail.judge_dir) : null));
    }
  };
  const draw = () => preserve(body, paint);
  const spent = result ? [fmt.money(result.cost_usd), fmt.seconds(result.seconds), `${fmt.int(result.calls)} student call${result.calls === 1 ? '' : 's'}`]
    .concat(modelCalls(models) ? [`(${modelCalls(models)})`] : []).join(' · ') : '';
  replace(body,
    h('div', { class: 'row' },
      view ? [glyph(view), h('strong', null, view.label), result.score !== undefined && result.score !== null ? badge('score ' + result.score) : null] : badge('not scored yet', 'warn'),
      info.role ? badge(info.role) : null, info.comparison ? badge('in the round of ' + info.comparison) : null),
    spent ? h('p', { class: 'small' }, spent) : null,
    h('p', { class: 'tiny muted mono' }, detail.dir),
    tabBox, content);
  draw();
  return panel.closed;
}
