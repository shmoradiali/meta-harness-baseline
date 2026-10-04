// One model call in full: what was sent, what happened during the session, what came back, what it
// used and cost, and the sandbox it ran in. Opened from the LLM ledger and from any page that names a
// call by its ledger id: m:<harness>/proposal-001, m:<harness>/<problem folder>/<evaluation folder>/
// solver-001/call-002 or …/judge-001/attempt-1, and s:… or u:… for single solves and judge runs.

import { get } from '../api.js';
import {
  h, button, badge, note, replace, fmt, tabs, kv, codeBlock, jsonBlock, document_, openDialog, reportError, spinner, emptyState, preserve,
} from '../ui.js';
import { configPath, callNotes } from '../store.js';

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

// Which of the workflow's students made a call: target is the first, target2 the second.
export function studentName(number) {
  return number === 1 ? 'first student' : number === 2 ? 'second student' : '';
}

// 'solver-001/call-006' -> 'call 6'; 'judge-001/attempt-2' -> 'critic retry'.
export function stepName(call) {
  const sub = String(call.sub || '');
  let match = sub.match(/^solver-(\d+)\/call-(\d+)$/);
  if (match) return `call ${Number(match[2])}` + (Number(match[1]) > 1 ? `, harness run ${Number(match[1])}` : '');
  match = sub.match(/^proposal-(\d+)$/);
  if (match) return `proposal attempt ${Number(match[1])}`;
  match = sub.match(/^(?:judge-(\d+)\/)?attempt-(\d+)$/);
  if (match) return (Number(match[2]) > 1 ? 'critic retry' : 'critic call') + (match[1] && Number(match[1]) > 1 ? `, judge run ${Number(match[1])}` : '');
  match = sub.match(/^call-(\d+)$/);
  if (match) return `call ${Number(match[1])}`;
  return sub;
}

// A stable name on a control lets ui.preserve() put keyboard focus back on it after its section was redrawn.
export function named(element, name) {
  if (element && !element.dataset.focus) element.dataset.focus = name;
  return element;
}

// The judge's categories, in words that never rely on colour.
export const VERDICTS = {
  PASS: 'Pass',
  PASS_WITH_FIX: 'Pass after the judge fixed the proof',
  REJECT: 'Rejected',
  HARNESS_FAILURE: 'Harness failed',
};

// Where the prices of a call come from, in a few words.
export function priceSource(call) {
  if (call.cost_source === 'reported') return 'cost reported by Claude Code';
  if (call.price_source === 'call') return 'its student\'s prices, recorded with the call';
  if (call.price_source === 'workflow') return `the prices of the student on ${call.model || 'its model'}`;
  if (call.price_source === 'default') return `run.py's default prices for ${call.backend || 'its backend'}`;
  return '';
}

// How far the token figures of a call can be trusted, in a few words; '' when they are the recorded totals.
export function usageMark(call) {
  if (!call.usage) return '';
  if (call.usage_lower_bound) return 'lower bound';
  return call.usage_partial ? 'read from the event stream' : '';
}

// Where a call went: the provider and the program that carried it.
function routeName(call) {
  return [call.provider, call.via].filter(Boolean).join(' · ');
}

function where(record) {
  return [
    record.iteration ? `round ${record.iteration}` : null,
    record.harness, record.role || null, record.problem || null, stepName(record),
  ].filter(Boolean).join(' · ');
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

function timelineView(record, detail) {
  const holder = h('div', { class: 'stack' });
  const list = h('div');
  let filter = 'all';
  let entries = [];
  let total = 0;
  const filters = [
    ['all', 'Everything', 'Show every event of the session in order.'],
    ['out', 'Returned to the model', 'Only what was sent back to the provider during the session: tool results such as file contents, command output and search results.'],
    ['in', 'From the model', 'Only what the model produced: messages, tool calls and reasoning.'],
    ['tool', 'Tool calls', 'Only the tools the model asked to run, with their results, and its web searches.'],
    ['reasoning', 'Reasoning', 'Only the reasoning summaries the CLI exposed.'],
    ['error', 'Errors', 'Only error events and error items, fatal or not.'],
  ];
  const match = (entry) => filter === 'all'
    || (filter === 'out' && entry.dir === 'out')
    || (filter === 'in' && entry.dir === 'in')
    || (filter === 'tool' && (entry.kind === 'tool_call' || entry.kind === 'tool_result'))
    || (filter === 'reasoning' && entry.kind === 'reasoning')
    || (filter === 'error' && (entry.kind === 'error' || entry.failed));
  const draw = () => {
    const shown = entries.filter(match);
    replace(list, shown.length ? shown.map((entry) => {
      const mark = entry.dir === 'out' ? '↑' : entry.dir === 'in' ? '↓' : '·';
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
            entry.failed || entry.kind === 'error' ? badge('error', 'bad') : null,
            h('span', { class: 'tiny muted' }, `stdout.jsonl:${entry.line} · ${fmt.int(entry.len)} chars`)),
          entry.text ? h('pre', null, entry.text) : null, more));
    }) : emptyState('Nothing here', 'No event of this kind in the session.'));
  };
  const bar = h('div', { class: 'row' });
  const drawBar = () => preserve(bar, () => replace(bar, filters.map(([id, label, tip]) =>
    named(button({ label, small: true, tip, pressed: filter === id, onClick: () => { filter = id; drawBar(); draw(); } }), 'show-' + id))));
  const footer = h('div', { class: 'pager' });
  const load = async (offset) => {
    const data = await get('/api/call/timeline', { config: configPath(), id: record.id, offset });
    entries = entries.concat(data.entries);
    total = data.total;
    draw();
    preserve(footer, () => replace(footer, entries.length < total
      ? named(button({ label: `Load more (${fmt.int(total - entries.length)} left)`, tip: 'Load the next events of this session.', onClick: () => load(entries.length).catch(reportError) }), 'more')
      : h('span', { class: 'small muted' }, `${fmt.int(total)} events`)));
  };
  drawBar();
  const stats = detail.stream;
  const queries = (stats && stats.web_queries) || [];
  holder.append(
    stats ? h('p', { class: 'small muted' },
      `${fmt.int(stats.tool_calls)} tool call${stats.tool_calls === 1 ? '' : 's'}`,
      Object.keys(stats.tools || {}).length ? ' (' + Object.entries(stats.tools).map(([name, count]) => `${name} ×${count}`).join(', ') + ')' : '',
      ` · ${fmt.int(stats.sent_chars)} characters of tool results returned to the model · ${fmt.int(stats.received_chars)} characters produced by the model`,
      stats.errors && stats.errors.length ? ` · ${fmt.int(stats.errors.length)} error${stats.errors.length === 1 ? '' : 's'}` : '') : null,
    queries.length ? note('info', h('strong', null, 'Hosted web search queries: '), queries.join(' · '),
      record.backend === 'claude' ? null : h('div', { class: 'small', style: { marginTop: '4px' } },
        'The search itself runs on the provider\'s side. The event stream holds these queries; the pages and snippets the model was given appear below only when the CLI reports them.')) : null,
    bar, list, footer);
  load(0).catch((error) => replace(list, note('bad', error.message)));
  return holder;
}

function usageTable(record) {
  const usage = record.usage;
  if (!usage) {
    return note('info', 'No token usage is recorded for this call' + (record.status === 'running'
      ? ' yet: the CLI reports it when the session ends.'
      : ': it ended before reporting any, and its event stream holds none either. Whatever it used is missing from the totals.'));
  }
  const rows = [
    ['Input, total', usage.input, 'Everything the model read across all requests of this session'],
    ['of which new', usage.fresh, 'Billed at the input price'],
    ['of which read from the cache', usage.cached, 'Repeated context, billed at the cached-input price'],
    ['of which written to the cache', usage.cache_write, 'Context stored for reuse, billed at the cache-write price'],
    ['Output', usage.output, record.backend === 'claude' ? 'Text, tool calls and thinking generated by the model' : 'Includes the reasoning tokens below'],
    record.backend === 'claude' ? null : ['of which reasoning', usage.reasoning, 'Reported separately by Codex'],
    ['Total', usage.total, 'Input total plus output'],
  ].filter(Boolean);
  return h('div', { class: 'table-wrap' }, h('table', null,
    h('thead', null, h('tr', null, h('th', null, 'Tokens'), h('th', { class: 'num' }, record.usage_lower_bound ? 'Count, at least' : 'Count'), h('th', null, 'Meaning'))),
    h('tbody', null, rows.map((row) => h('tr', null, h('td', null, row[0]), h('td', { class: 'num' }, fmt.int(row[1])), h('td', { class: 'muted' }, row[2]))))));
}

// What the call cost and how: Claude Code's own figure, or each kind of token at its price.
function costView(record) {
  const price = record.price || {};
  const usage = record.usage;
  const source = record.price_source === 'call'
    ? 'These are the prices of the student that made the call, as the workflow set them; runtime recorded them with the call (request.json).'
    : record.price_source === 'workflow'
      ? `A ${roleName(record.kind).toLowerCase()} call has no prices of its own, so it is priced like the workflow's student on the same model (${record.model}).`
      : `No student of the workflow runs ${record.model || 'this model'}, so run.py's default prices for ${record.backend || 'its backend'} models apply.`;
  const parts = [
    ['New input', usage ? usage.fresh : null, price.input],
    ['Cached input', usage ? usage.cached : null, price.cached_input],
    ['Cache writes', usage ? usage.cache_write : null, price.cache_write],
    ['Output', usage ? usage.output : null, price.output],
  ];
  return h('div', { class: 'stack' },
    h('h3', null, 'Cost'),
    record.cost === null || record.cost === undefined
      ? note('info', record.status === 'running' ? 'The cost is known when the call ends.' : 'Without token figures there is no cost: what this call used is unknown, not free.')
      : record.cost_source === 'reported'
        ? note('info', h('strong', null, `${fmt.money(record.cost)}, as Claude Code reported it (total_cost_usd). `),
          'runtime takes this figure as the call\'s cost, as the run itself did, so the prices below are not applied to it.')
        : note('info', h('strong', null, `${fmt.money(record.cost)}${record.usage_lower_bound ? ' at least' : ''}, `), 'each kind of token at its price, as runtime prices a call.'),
    h('div', { class: 'table-wrap' }, h('table', null,
      h('thead', null, h('tr', null, h('th', null, 'Tokens'), h('th', { class: 'num' }, 'Count'), h('th', { class: 'num' }, 'Price, $ per million'), h('th', { class: 'num' }, 'Cost'))),
      h('tbody', null, parts.map(([label, count, rate]) => h('tr', null,
        h('td', null, label), h('td', { class: 'num' }, count === null ? '-' : fmt.int(count)),
        h('td', { class: 'num' }, rate === undefined ? '-' : String(rate)),
        h('td', { class: 'num' }, count === null || rate === undefined || record.cost_source === 'reported' ? '-' : fmt.money((count * rate) / 1e6))))))),
    h('p', { class: 'small muted' }, source, ' Prices come from the workflow file and are part of a run\'s identity: a run keeps the prices it started with.'));
}

function judgeView(judge, record) {
  if (!judge) return null;
  const failed = judge.failed_attempts || [];
  const decided = judge.attempts !== null && judge.attempts !== undefined;
  return h('div', { class: 'card stack' },
    h('h3', null, 'What the judge concluded'),
    judge.category
      ? kv([
        ['Verdict', VERDICTS[judge.category] || judge.category],
        ['Given by', decided ? `attempt ${judge.attempts}` + (record.attempt === judge.attempts ? ' (this call)' : ' (another call of this judge run)') : null],
        ['Score', judge.score],
        ['Fixes', judge.edits === 'applied' ? 'the judge applied fixes to the proof' : judge.edits ? 'none' : null],
        ['Bugs found', judge.bugs || null],
      ])
      : note(judge.error ? 'bad' : 'info', judge.error ? `The judge failed: ${judge.error}` : 'The judge has not concluded yet.'),
    failed.length ? h('div', null, h('strong', null, 'Answers it could not use: '),
      failed.map((item) => h('div', { class: 'small' }, `attempt ${item.attempt}: ${item.error}`))) : null,
    h('p', { class: 'tiny muted mono' }, judge.folder));
}

function episodeView(episode) {
  if (!episode) return null;
  return h('div', { class: 'card stack' },
    h('h3', null, 'The harness run this call belongs to'),
    kv([
      ['Outcome', episode.status ? episode.status + (episode.error ? `: ${episode.error}` : '') : 'still running, or ended without a result'],
      ['Calls', episode.calls],
      ['Time', episode.seconds !== null && episode.seconds !== undefined ? fmt.seconds(episode.seconds) : null],
      ['Cost', episode.cost !== null && episode.cost !== undefined ? fmt.money(episode.cost) : null],
      ['Harness sandbox', episode.sandbox === 'codex' ? 'codex sandbox (the harness saw only its work folder)' : episode.sandbox === 'none' ? 'none' : episode.sandbox],
    ]),
    (episode.warnings || []).map((text) => note('warn', text)),
    h('p', { class: 'tiny muted mono' }, episode.folder));
}

function folderList(title, paths, tip) {
  if (!paths || !paths.length) return null;
  return h('div', null, h('div', { class: 'small', tip }, h('strong', null, title)),
    h('ul', { style: { margin: '4px 0 0', paddingLeft: '1.2em' } }, paths.map((path) => h('li', { class: 'mono small', style: { overflowWrap: 'anywhere' } }, path))));
}

function settingsView(record, detail) {
  const settings = detail.settings || {};
  const access = detail.access || {};
  const episode = detail.episode;
  const effort = settings.effort || record.effort;
  const configured = episode && episode.configured_effort && episode.configured_effort !== effort ? episode.configured_effort : '';
  const launch = detail.launch && typeof detail.launch === 'object' ? detail.launch : null;
  return h('div', { class: 'stack' },
    kv([
      ['Role', settings.role ? roleName(settings.role) : roleName(record.kind)],
      ['Model', settings.model || record.model || null],
      ['Effort', effort ? effort + (configured ? ` (chosen for this call by the harness; the student's setting is ${configured})` : '') : null],
      ['Student', studentName(record.student) || null],
      ['CLI', record.via || null],
      ['Reasoning summary', settings.reasoning_summary || null],
      ['Tools', settings.tools && settings.tools.length ? settings.tools.join(', ') : 'none'],
      ['Ultracode', settings.ultracode === null || settings.ultracode === undefined ? null : settings.ultracode ? 'on (sub-agents allowed)' : 'off'],
      ['Hosted web search', settings.web_search || null],
      ['Time limit per call', settings.timeout_seconds ? fmt.seconds(settings.timeout_seconds) : 'none'],
      ['Automatic compaction at', settings.compact_tokens ? `${fmt.int(settings.compact_tokens)} tokens` : null],
      ['Answer schema', settings.output_schema ? h('span', { class: 'mono small' }, settings.output_schema) : null],
    ]),
    h('div', { class: 'card stack' },
      h('h3', null, 'Sandbox'),
      h('ul', { style: { margin: '0', paddingLeft: '1.2em' } }, (access.summary || []).map((line) => h('li', null, line))),
      folderList('Readable folders asked for', access.read, 'Folders the call could read besides its working folder.'),
      folderList('Writable folders', access.write, 'Folders the call could write.'),
      folderList('Read-only folders', access.read_only, 'Folders the call could read but not change.'),
      folderList('Hidden from the call', access.hidden, 'Folders Claude Code\'s file tools and sandboxed shell may not read.'),
      access.system && access.system.length ? h('details', null, h('summary', null, `Also readable: ${access.system.length} tool and system folders`),
        folderList('', access.system)) : null,
      access.workspace ? h('p', { class: 'small muted' }, 'Working folder: ', h('span', { class: 'mono' }, access.workspace)) : null),
    launch ? h('div', { class: 'stack' },
      codeBlock((launch.command || []).join('\n'), { wrap: true, label: 'command line, one argument per line' }),
      kv([['Working directory', h('span', { class: 'mono small' }, launch.cwd)], ['Timeout', launch.timeout_seconds ? fmt.seconds(launch.timeout_seconds) : 'none']])) : null,
    detail.request ? h('details', null, h('summary', null, 'Requested settings as recorded (request.json)'), jsonBlock(detail.request, 'request.json')) : null);
}

function warningsView(warnings) {
  const errors = (warnings && Array.isArray(warnings.errors)) ? warnings.errors : [];
  const denials = (warnings && Array.isArray(warnings.policy_denials)) ? warnings.policy_denials : [];
  // A Claude Code proposer's: actions its permission rules refused, and API errors of its sub-agents.
  const refused = ['permission_denials', 'permission_events'].flatMap((key) => (warnings && Array.isArray(warnings[key]) ? warnings[key] : []));
  const subErrors = (warnings && Array.isArray(warnings.subagent_errors)) ? warnings.subagent_errors : [];
  const notes = [
    ['ultracode_unavailable', 'Ultracode: the session had no Workflow or Agent tool.'],
    ['ultracode_unused', 'Ultracode: the proposer never started a sub-agent or workflow.'],
    ['empty_final_response', 'The proposer ended without a final message; its files were kept.'],
  ].filter(([key]) => warnings && warnings[key]);
  const unexpected = (warnings && Array.isArray(warnings.subagent_unexpected_tools)) ? warnings.subagent_unexpected_tools : [];
  const results = (warnings && Array.isArray(warnings.result_events)) ? warnings.result_events : [];
  return h('div', { class: 'stack' },
    h('p', { class: 'small muted' }, 'Things that went wrong during the session without failing it: error events and error items the CLI reported, and tool actions the sandbox denied. A denied action is part of the trajectory; the model saw the refusal.'),
    errors.length ? h('div', { class: 'stack' }, h('h3', null, `Errors (${errors.length})`), errors.map((item, index) => jsonBlock(item, `error ${index + 1}`))) : null,
    denials.length ? h('div', { class: 'stack' }, h('h3', null, `Denied by the sandbox (${denials.length})`), codeBlock(denials.join('\n'), { wrap: true, label: 'stderr lines' })) : null,
    refused.length ? h('div', { class: 'stack' }, h('h3', null, `Refused by Claude Code's permissions (${refused.length})`), refused.map((item, index) => jsonBlock(item, `denial ${index + 1}`))) : null,
    subErrors.length ? h('div', { class: 'stack' }, h('h3', null, `Errors of sub-agents (${subErrors.length})`), subErrors.map((item, index) => jsonBlock(item, `sub-agent error ${index + 1}`))) : null,
    notes.length ? h('div', { class: 'stack' }, notes.map(([, text]) => note('warn', text))) : null,
    unexpected.length ? h('div', { class: 'stack' }, h('h3', null, `Tools a sub-agent used outside the allowed set (${unexpected.length})`), codeBlock(unexpected.join('\n'), { wrap: true, label: 'tool names' })) : null,
    results.length ? h('div', { class: 'stack' }, h('h3', null, `Result events of the session (${results.length})`), jsonBlock(results, 'cost and turns of each result')) : null,
    errors.length || denials.length || refused.length || subErrors.length || notes.length || unexpected.length || results.length ? null : note('info', 'warnings.json lists nothing.'));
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
  const warnings = detail.warnings && typeof detail.warnings === 'object' ? detail.warnings : null;
  panel.dialog.querySelector('h2').textContent = `${roleName(record.kind)} call`;
  const mark = usageMark(record);
  let tab = 'sent';
  const content = h('div');
  const tabBox = h('div');
  const paint = () => {
    replace(tabBox, tabs([
      { id: 'sent', label: 'Sent', tip: 'What left this machine to start the call.' },
      { id: 'timeline', label: 'Timeline', count: detail.stream ? detail.stream.entries : undefined, tip: 'Every event of the session: reasoning, tool calls, web searches, errors, and the tool results that were returned to the model.' },
      { id: 'received', label: 'Received', tip: 'What the model answered, and what the call belongs to.' },
      { id: 'usage', label: 'Tokens and cost', tip: 'Token usage as the CLI reported it, and what the call cost at which prices.' },
      { id: 'settings', label: 'Settings and sandbox', tip: 'The model, effort and tools of the call, and where it could read and write.' },
      warnings ? { id: 'warnings', label: 'Warnings', count: record.warnings, tip: 'Errors and sandbox denials that did not fail the call (warnings.json).' } : null,
      { id: 'files', label: 'Files', count: files.length, tip: 'The raw files this call left on disk.' },
    ].filter(Boolean), tab, (next) => { tab = next; draw(); }));
    if (tab === 'sent') {
      const prompt = detail.prompt || '';
      replace(content, h('div', { class: 'stack sent' },
        h('h3', null, 'Prompt: the exact text piped to the CLI'),
        detail.prompt_truncated ? note('warn', `Showing the first ${fmt.bytes(prompt.length)} of ${fmt.bytes(detail.prompt_bytes)}. Open prompt.txt under Files for the rest.`) : null,
        codeBlock(prompt, { wrap: true, label: 'prompt.txt', name: 'prompt.txt' }),
        detail.prompt_sha256 ? h('p', { class: 'tiny muted mono' }, 'sha256 ', detail.prompt_sha256) : null,
        record.kind === 'judge' && detail.settings && detail.settings.output_schema
          ? h('p', { class: 'small muted' }, 'The answer had to be one JSON object that matches the critic\'s schema, passed to the CLI as ', h('span', { class: 'mono' }, 'schema.json'), ' (see Files).') : null,
        detail.stream && detail.stream.sent_chars
          ? note('info', `During the session ${fmt.int(detail.stream.sent_chars)} more characters were returned to the model as tool results (file contents, command output, search results). `,
            button({ label: 'See them in the Timeline', small: true, tip: 'Open the Timeline tab.', onClick: () => { tab = 'timeline'; draw(); } }))
          : null));
    } else if (tab === 'timeline') {
      replace(content, timelineView(record, detail));
    } else if (tab === 'received') {
      const error = detail.error && typeof detail.error === 'object' ? detail.error : null;
      const json = record.kind === 'judge';
      replace(content, h('div', { class: 'stack received' },
        error ? note(record.status === 'interrupted' ? 'warn' : 'bad', h('strong', null, record.status === 'interrupted' ? 'Stopped: ' : 'Recorded error: '),
          [error.type, error.error].filter(Boolean).join(': ') || JSON.stringify(error)) : null,
        detail.response
          ? (json ? codeBlock(detail.response, { language: 'json', wrap: true, label: 'Final answer (response.txt)', name: 'response.txt' })
            : document_(detail.response, { label: 'Final response (response.txt)', name: 'response.txt' }))
          : note('info', record.status === 'running' ? 'The session is still running; the final response is written when it ends.' : 'This call did not produce a final response.'),
        judgeView(detail.judge, record),
        episodeView(detail.episode),
        detail.reasoning ? h('details', null, h('summary', null, 'Reasoning summaries exposed by the CLI (reasoning.md)'), document_(detail.reasoning, { label: 'reasoning.md' })) : null,
        detail.stderr ? h('details', null, h('summary', null, `Standard error (${fmt.bytes(detail.stderr_bytes)})`), codeBlock(detail.stderr, { wrap: true, label: 'stderr.txt' })) : null));
    } else if (tab === 'usage') {
      const raw = detail.usage_raw;
      replace(content, h('div', { class: 'stack' },
        usageTable(record),
        record.usage && record.usage_lower_bound ? note('warn', h('strong', null, 'A lower bound. '),
          'The session ended before the CLI reported its totals, so these numbers were added up from what each request reported in the event stream. The real usage is at least this much.') : null,
        record.usage && record.usage_partial && !record.usage_lower_bound ? note('info', h('strong', null, 'Read from the event stream. '),
          'runtime never wrote usage.json for this call, because it failed or was stopped first. These are the CLI\'s own totals from the saved stream; runtime counts such figures as partial.') : null,
        costView(record),
        raw !== null && raw !== undefined ? h('details', null, h('summary', null, 'Usage as the CLI reported it (usage.json)'), jsonBlock(raw, 'usage.json')) : null));
    } else if (tab === 'settings') {
      replace(content, settingsView(record, detail));
    } else if (tab === 'warnings') {
      replace(content, warningsView(warnings));
    } else {
      replace(content, files.length ? h('div', { class: 'table-wrap' }, h('table', null,
        h('thead', null, h('tr', null, h('th', null, 'File'), h('th', { class: 'num' }, 'Size'), h('th', null, ''))),
        h('tbody', null, files.map((file) => h('tr', null,
          h('td', { class: 'mono' }, file.name), h('td', { class: 'num' }, fmt.bytes(file.size)),
          h('td', null, button({ label: 'View', small: true, kind: 'ghost', icon: 'eye', tip: `Show the contents of ${file.name}.`, onClick: () => showFile(file.path, file.name) })))))))
        : note('info', 'This folder holds no file.'));
    }
  };
  // Redrawn inside preserve(), so the tab or button that was just pressed with the keyboard keeps the focus.
  const draw = () => preserve(body, paint);
  const cost = record.cost !== null && record.cost !== undefined
    ? `${fmt.money(record.cost)}${record.usage_lower_bound ? ' at least' : ''} · ${priceSource(record)}` : null;
  replace(body,
    h('div', { class: 'row' },
      statusBadge(record.status), record.unreadable ? badge('not fully readable', 'warn', 'alert') : null,
      routeName(record) ? badge(routeName(record), record.fake ? 'info' : '') : null,
      record.model ? badge(record.model + (record.effort ? ' · ' + record.effort : '')) : null,
      studentName(record.student) ? badge(studentName(record.student)) : null,
      record.verdict ? badge(VERDICTS[record.verdict] || record.verdict, record.verdict === 'REJECT' ? 'warn' : 'good') : null,
      record.warnings ? badge(`${record.warnings} warning${record.warnings === 1 ? '' : 's'}`, 'warn', 'alert') : null),
    kv([
      ['Belongs to', where(record)],
      ['Started', record.started ? fmt.full(record.started) : null],
      ['Duration', record.seconds !== null && record.seconds !== undefined ? fmt.seconds(record.seconds) : record.status === 'running' ? 'still running' : null],
      ['Tokens', record.usage
        ? `${fmt.int(record.usage.input)} in (${fmt.int(record.usage.cached)} from cache) · ${fmt.int(record.usage.output)} out` + (mark ? ` (${mark})` : '')
        : null],
      ['Cost', cost],
      ['Turns', record.turns],
      ['Hosted web searches', record.web_searches],
      ['Folder', h('span', { class: 'mono small' }, record.path)],
    ]),
    record.error && record.status !== 'ok' ? note(record.status === 'interrupted' || record.status === 'retried' ? 'warn' : 'bad', h('strong', null, record.status === 'interrupted' ? 'Stopped: ' : 'Error: '), record.error) : null,
    callNotes(record),
    record.note ? note('warn', record.note) : null,
    (detail.notes || []).map((text) => note('info', text)),
    tabBox, content);
  draw();
  return panel.closed;
}
