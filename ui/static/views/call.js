// One model call in full. It opens on the exchange: the exact text sent to the model and the exact message that came
// back, one above the other, with nothing parsed, highlighted or relabelled. The rest is on tabs of its own: what
// happened during the session (Timeline, Goal details), the tokens it used, the sandbox it ran in, its settings and the
// files it left. Opened from the LLM ledger and from any page that names a call by its ledger id:
// m:<harness>/proposal-001, m:<harness>/<problem folder>/<evaluation folder>/solver-001/call-002 or
// …/judge-001/attempt-1, and s:… or u:… for single solves and judge runs.

import { get } from '../api.js';
import {
  h, button, badge, note, replace, fmt, tabs, kv, codeBlock, jsonBlock, document_, openDialog, reportError, spinner, emptyState, preserve,
} from '../ui.js';
import { configPath, callNotes } from '../store.js';
import { KINDS, tokensOf, liveText, weightsText, withoutMoney, limitsText } from '../usage.js';

// retried: a failed base model call that runtime tried again in a later call (normal when that one succeeded);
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

// The records name the base model's role "student"; the pages say "base model". The researcher (Start research) runs
// with the proposer's settings, so its request.json says "proposer"; the ledger's row says "researcher".
const ROLE = { proposer: 'Proposer', student: 'Base model', judge: 'Judge', researcher: 'Researcher' };

export function roleName(kind) {
  return ROLE[kind] || kind;
}

// Who a call was sent to, in the words of the two blocks of the exchange.
const RECEIVER = { proposer: 'the proposer', student: 'the base model', judge: 'the judge', researcher: 'the researcher' };

// Which of the workflow's base models made a call: target is the first, target2 the second.
export function studentName(number) {
  return number === 1 ? 'first base model' : number === 2 ? 'second base model' : '';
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
  LIMIT_EXCEEDED: 'Stopped at the limit (no output)',
};

// Where the token weights of a call come from, in a few words.
export function weightsSource(call) {
  if (call.weights_source === 'workflow') return `the workflow's token weights now, of its base model on ${call.model || 'its model'}`;
  if (call.weights_source === 'call') return 'the token weights recorded with the call (no base model of the workflow runs its model now)';
  if (call.weights_source === 'run') return 'the token weights the run started with (no base model of the workflow runs its model now)';
  if (call.weights_source === 'default') return `run.py's default token weights for ${call.backend || 'its backend'}`;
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

// The CLI that carried a call, as the exchange names it.
const cliName = (record) => (record.backend === 'claude' ? 'Claude Code' : 'Codex');

export async function showFile(path, name) {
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

export function viewButton(path, name, tip) {
  return button({ label: 'View', small: true, kind: 'ghost', icon: 'eye', tip: tip || `Show the contents of ${name}.`, onClick: () => showFile(path, name) });
}

// ------------------------------------------------------------------ the header and the exchange
// One compact block: which call this is, how it ended, what it used.
function headerView(record, detail) {
  const mark = usageMark(record);
  const tokens = tokensOf(record);
  const spent = record.usage
    ? `${fmt.int(record.usage.input)} in (${fmt.int(record.usage.cached)} from cache) · ${fmt.int(record.usage.output)} out, ${fmt.int(record.usage.reasoning)} of it reasoning`
      + (tokens ? ` · ${fmt.int(tokens.weighted)}${record.usage_lower_bound ? ' at least' : ''} weighted` : '') + (mark ? ` (${mark})` : '')
    : record.status === 'running' ? `in flight: ${liveText(record.live, record.started)}` : null;
  const goal = detail.goal;
  return h('div', { class: 'stack call-head' },
    h('div', { class: 'row' },
      statusBadge(record.status), record.unreadable ? badge('not fully readable', 'warn', 'alert') : null,
      record.goal ? badge('goal session', 'info') : null,
      routeName(record) ? badge(routeName(record), record.fake ? 'info' : '') : null,
      record.model ? badge(record.model + (record.effort ? ' · ' + record.effort : '')) : null,
      studentName(record.student) ? badge(studentName(record.student)) : null,
      record.verdict ? badge(VERDICTS[record.verdict] || record.verdict, record.verdict === 'REJECT' ? 'warn' : 'good') : null,
      record.warnings ? badge(`${record.warnings} warning${record.warnings === 1 ? '' : 's'}`, 'warn', 'alert') : null),
    kv([
      ['Call', h('span', { class: 'mono small' }, record.id)],
      ['Belongs to', where(record)],
      ['Duration', record.seconds !== null && record.seconds !== undefined ? fmt.seconds(record.seconds) : record.status === 'running' ? 'still running' : null],
      ['Tokens', spent],
      ['Goal thread', goal && goal.thread_id ? h('span', { class: 'mono small' }, goal.thread_id) : null],
    ]));
}

// What a call that did not end well says about it, from its own records: error.json, else the row's error.
function failureText(record, detail) {
  const error = detail.error && typeof detail.error === 'object' ? detail.error : null;
  const recorded = error ? [error.type, error.error].filter(Boolean).join(': ') || JSON.stringify(error) : '';
  return recorded || record.error || '';
}

// The exchange: what was sent, then what came back. Both are exact text in a preformatted box, with the same
// buttons: Copy, Download, and Rendered to read it as Markdown.
function exchangeView(record, detail) {
  const cli = cliName(record);
  const prompt = detail.prompt || '';
  const response = detail.response || '';
  const failure = failureText(record, detail);
  const halted = record.status === 'interrupted';
  const reasoning = detail.reasoning ? h('details', { class: 'reasoning' }, h('summary', null, 'Reasoning summary the CLI exposed'),
    document_(detail.reasoning, { raw: true, label: 'reasoning.md', name: 'reasoning.md' })) : null;
  let answer;
  if (response) {
    answer = [
      failure && record.status !== 'ok' ? note(halted ? 'warn' : 'bad', h('strong', null, halted ? 'Stopped: ' : 'Recorded error: '), failure) : null,
      detail.response_truncated ? note('warn', `Showing the first ${fmt.bytes(response.length)}. Open response.txt under Files for the rest.`) : null,
      document_(response, { raw: true, label: 'response.txt', name: 'response.txt' }),
    ];
  } else if (record.status === 'running') {
    answer = note('info', 'The session is still running; its final message is written when it ends.');
  } else {
    answer = note(halted ? 'warn' : 'bad', h('strong', null, 'This call has no final message. '),
      failure ? `${halted ? 'It was stopped' : 'It failed'}: ${failure}` : 'No error was recorded for it.',
      detail.stderr && record.status === 'error' ? h('details', null, h('summary', null, `Standard error (${fmt.bytes(detail.stderr_bytes)})`),
        codeBlock(detail.stderr, { wrap: true, label: 'stderr.txt' })) : null);
  }
  return h('div', { class: 'stack exchange' },
    h('section', { class: 'stack sent' },
      h('h3', null, `Sent to ${RECEIVER[record.kind] || 'the model'}`),
      h('p', { class: 'small muted' }, `The exact text piped to the ${cli} CLI`),
      detail.prompt_truncated ? note('warn', `Showing the first ${fmt.bytes(prompt.length)} of ${fmt.bytes(detail.prompt_bytes)}. Open prompt.txt under Files for the rest.`) : null,
      document_(prompt, { raw: true, label: 'prompt.txt', name: 'prompt.txt' }),
      detail.prompt_sha256 ? h('p', { class: 'tiny muted mono' }, 'sha256 ', detail.prompt_sha256) : null),
    h('section', { class: 'stack received' },
      h('h3', null, `Returned by the ${cli} CLI`),
      h('p', { class: 'small muted' }, 'The final message of the CLI, exactly as returned'),
      answer,
      reasoning));
}

// ------------------------------------------------------------------ the timeline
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
    record.goal ? ['goal', 'Goal events', 'Only the turns of the goal session and what each was given, the changes of the goal\'s status and the compactions of its context.'] : null,
    ['error', 'Errors', 'Only error events and error items, fatal or not.'],
  ].filter(Boolean);
  const match = (entry) => filter === 'all'
    || (filter === 'out' && entry.dir === 'out')
    || (filter === 'in' && entry.dir === 'in')
    || (filter === 'tool' && (entry.kind === 'tool_call' || entry.kind === 'tool_result'))
    || (filter === 'reasoning' && entry.kind === 'reasoning')
    || (filter === 'goal' && ['turn', 'turn_input', 'goal', 'compaction'].includes(entry.kind))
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
    detail.stream && detail.stream.sent_chars && record.tools
      ? h('p', { class: 'small muted' }, 'Everything a tool returned (file contents, command output, search results) was sent back to the provider as part of the conversation: the entries marked ↑ below.') : null,
    queries.length ? note('info', h('strong', null, 'Hosted web search queries: '), queries.join(' · '),
      record.backend === 'claude' ? null : h('div', { class: 'small', style: { marginTop: '4px' } },
        'The search itself runs on the provider\'s side. The event stream holds these queries; the pages and snippets the model was given appear below only when the CLI reports them.')) : null,
    bar, list, footer);
  load(0).catch((error) => replace(list, note('bad', error.message)));
  return holder;
}

// ------------------------------------------------------------------ a goal session
// The colour of the goal's status: Codex's own words (active, paused, blocked, usageLimited, budgetLimited, complete).
const GOAL_STATUS = { complete: 'good', active: 'accent', paused: 'warn', blocked: 'warn', usageLimited: 'bad', budgetLimited: 'bad' };

function goalView(record, detail) {
  const goal = detail.goal;
  if (!goal) return note('info', 'This call recorded no goal session.');
  const turns = goal.turns || [];
  const auto = turns.filter((turn) => turn.trigger === 'auto').length;
  const statuses = goal.statuses || [];
  const usage = goal.usage;
  return h('div', { class: 'stack' },
    h('p', { class: 'small muted' }, 'A goal session is one Codex thread in which Codex keeps starting turns until the model marks the goal complete. '
      + 'Its events are in the Timeline, under Goal events; this is their summary.'),
    kv([
      ['Thread', goal.thread_id ? h('span', { class: 'mono small' }, goal.thread_id) : null],
      ['Goal status', goal.status ? badge(goal.status, GOAL_STATUS[goal.status] || '') : null],
      ['Turns', turns.length ? `${fmt.int(turns.length)}: ${fmt.int(turns.length - auto)} started by the meta-harness, ${fmt.int(auto)} continued by Codex on its own` : null],
      ['Compactions of the context', `${fmt.int(goal.compactions || 0)}`],
      ['Exact tokens', usage
        ? `${fmt.int(usage.input)} in (${fmt.int(usage.cached)} from cache) · ${fmt.int(usage.output)} out, ${fmt.int(usage.reasoning)} of it reasoning, as of the last of ${fmt.int(goal.usage_updates)} usage updates`
        : 'the stream holds no usage update'],
      ['Continues the goal of', goal.resumed_from ? h('span', { class: 'mono small' }, goal.resumed_from) : null],
      ['Codex\'s own record of the thread', goal.rollout ? h('span', { class: 'mono small' }, goal.rollout) : null],
      ['Time in the session', goal.seconds !== null && goal.seconds !== undefined ? fmt.seconds(goal.seconds) : null],
    ]),
    turns.length ? h('div', null, h('h3', null, 'Turns'), h('ol', { class: 'small', style: { margin: '4px 0 0', paddingLeft: '1.4em' } }, turns.map((turn) =>
      h('li', null, turn.trigger === 'auto' ? 'continued by Codex on its own' : turn.trigger === 'explicit' ? 'started by the meta-harness' : 'started',
        turn.status ? `, ${turn.status}` : '', turn.at ? ` at ${fmt.time(turn.at)}` : '',
        turn.id ? [' · ', h('span', { class: 'mono' }, turn.id)] : null, ` · stdout.jsonl:${turn.line}`)))) : null,
    statuses.length ? h('div', null, h('h3', null, 'Goal status changes'), h('p', { class: 'small' },
      statuses.map((change, index) => [index ? ' → ' : '', badge(change.status + (change.at ? ` ${fmt.time(change.at)}` : ''), GOAL_STATUS[change.status] || '')]))) : null,
    goal.objective ? h('details', null, h('summary', null, 'The goal\'s objective'), h('pre', { class: 'code wrap', tabindex: '0' }, goal.objective)) : null,
    goal.recorded ? h('details', null, h('summary', null, 'goal.json as recorded'), jsonBlock(goal.recorded, 'goal.json')) : null);
}

// ------------------------------------------------------------------ tokens
// A call's tokens by kind (the inclusive counts the CLI reported, split into what they hold) and its weighted
// tokens; for a call in flight, the live figure from its event stream.
export function usageTable(record) {
  const tokens = tokensOf(record);
  if (!tokens) {
    if (record.status === 'running') {
      return note('info', h('strong', null, 'In flight: '), liveText(record.live, record.started), '. ',
        record.live && record.live.exact ? 'This is the goal thread\'s running total, which the server reports as it goes.'
          : 'The CLI reports the exact tokens when the session ends (Codex only then); until then this is a lower bound estimated from the event stream.');
    }
    return note('info', 'No token usage is recorded for this call: it failed or was stopped before any was reported. Whatever it used is missing from the totals.');
  }
  const usage = record.usage || {};
  const rows = [
    ['Input, total', usage.input, 'Everything the model read across all requests of this session'],
    ...KINDS.map((kind) => [kind.label, tokens[kind.key], kind.tip]),
    ['Total', tokens.total, 'Input total plus output (visible and reasoning)'],
    ['Weighted tokens', tokens.weighted, record.weights ? `Each kind counted with its weight: ${weightsText(record.weights)}` : 'Each kind counted with its weight'],
  ];
  const lower = record.usage_lower_bound || record.usage_partial;
  return h('div', { class: 'table-wrap' }, h('table', null,
    h('thead', null, h('tr', null, h('th', null, 'Tokens'), h('th', { class: 'num' }, lower ? 'Count, at least' : 'Count'), h('th', null, 'Meaning'))),
    h('tbody', null, rows.filter((row) => row[1] !== null && row[1] !== undefined).map((row) =>
      h('tr', null, h('td', null, row[0]), h('td', { class: 'num' }, fmt.int(row[1])), h('td', { class: 'muted' }, row[2]))))));
}

// Which weights turned the tokens into weighted tokens.
function weightsView(record) {
  if (!record.weights) return null;
  const source = record.weights_source === 'workflow'
    ? `These are the token weights of the workflow's base model on ${record.model} as the workflow file sets them now (its price_* settings): every call, earlier ones too, is weighed with the current weights.`
    : record.weights_source === 'call'
      ? 'No base model of the workflow runs this model now, so the token weights recorded with the call (request.json) apply.'
      : record.weights_source === 'run'
        ? 'No base model of the workflow runs this model now, so the token weights the run started with (run.json) apply.'
        : `No base model of the workflow runs ${record.model || 'this model'}, so run.py's default weights for ${record.backend || 'its backend'} models apply.`;
  return h('div', { class: 'stack' },
    h('h3', null, 'Weighted tokens'),
    tokensOf(record) ? note('info', h('strong', null, `${fmt.int(tokensOf(record).weighted)} weighted tokens${record.usage_lower_bound ? ' at least' : ''}: `),
      'each kind of token counted with its weight, as the selection rule counts them.') : null,
    h('p', { class: 'small' }, 'Weights: ', weightsText(record.weights), '.'),
    h('p', { class: 'small muted' }, source, ' Only the ratios matter: what one cached, cache-write or output token counts against one fresh input token.'));
}

// ------------------------------------------------------------------ sandbox, settings, files
function folderList(title, paths, tip) {
  if (!paths || !paths.length) return null;
  return h('div', null, h('div', { class: 'small', tip }, h('strong', null, title)),
    h('ul', { style: { margin: '4px 0 0', paddingLeft: '1.2em' } }, paths.map((path) => h('li', { class: 'mono small', style: { overflowWrap: 'anywhere' } }, path))));
}

// Where a call could read and write, and whether it had the network: request.json's access record, in plain
// words (ledger.access_of).
function accessView(access) {
  if (!access || !Array.isArray(access.summary) || !access.summary.length) return note('info', 'This call records no sandbox.');
  return h('div', { class: 'stack' },
    h('ul', { style: { margin: '0', paddingLeft: '1.2em' } }, access.summary.map((line) => h('li', null, line))),
    kv([
      ['Working folder', access.workspace ? h('span', { class: 'mono small' }, access.workspace) : null],
      ['Working folder access', access.workspace_access || null],
      ['Network', access.network === true ? 'on' : access.network === false ? 'off' : null],
    ]),
    folderList('Readable folders asked for', access.read, 'Folders the call could read besides its working folder.'),
    folderList('Writable folders', access.write, 'Folders the call could write.'),
    folderList('Read-only folders', access.read_only, 'Folders the call could read but not change.'),
    folderList('Hidden from the call', access.hidden, 'Folders the call may not read.'),
    Array.isArray(access.system) && access.system.length
      ? h('details', null, h('summary', null, `Also readable: ${access.system.length} tool and system folders`), folderList('', access.system))
      : null);
}

// What the judge concluded, for a critic call.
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

// The harness run a base model call belongs to (solver-NNN/result.json and launch.json).
function episodeView(episode) {
  if (!episode) return null;
  return h('div', { class: 'card stack' },
    h('h3', null, 'The harness run this call belongs to'),
    kv([
      ['Outcome', episode.status ? episode.status + (episode.error ? `: ${episode.error}` : '') : 'still running, or ended without a result'],
      ['Calls', episode.calls],
      ['Time', episode.seconds !== null && episode.seconds !== undefined ? fmt.seconds(episode.seconds) : null],
      ['Tokens', episode.tokens ? `${fmt.compact(episode.tokens.weighted)} weighted (${fmt.compact(episode.tokens.total)} tokens)` : null],
      ['Harness sandbox', episode.sandbox === 'codex' ? 'codex sandbox (the harness saw only its work folder)' : episode.sandbox === 'none' ? 'none' : episode.sandbox],
      ['Limits', limitsText(episode.limits) || null],
    ]),
    (episode.warnings || []).map((text) => note('warn', text)),
    h('p', { class: 'tiny muted mono' }, episode.folder));
}

function settingsView(record, detail) {
  const settings = detail.settings || {};
  const episode = detail.episode;
  const effort = settings.effort || record.effort;
  const configured = episode && episode.configured_effort && episode.configured_effort !== effort ? episode.configured_effort : '';
  const launch = detail.launch && typeof detail.launch === 'object' ? detail.launch : null;
  return h('div', { class: 'stack' },
    kv([
      ['Role', record.kind === 'researcher' ? 'Researcher (Start research), with the proposer\'s settings and confinement'
        : settings.role ? roleName(settings.role) : roleName(record.kind)],
      ['Model', settings.model || record.model || null],
      ['Effort', effort ? effort + (configured ? ` (chosen for this call by the harness; the base model's setting is ${configured})` : '') : null],
      ['Base model', studentName(record.student) || null],
      ['CLI', record.via || null],
      ['Reasoning summary', settings.reasoning_summary || null],
      ['Tools', settings.tools && settings.tools.length ? settings.tools.join(', ') : 'none'],
      ['Ultracode', settings.ultracode === null || settings.ultracode === undefined ? null : settings.ultracode ? 'on (sub-agents allowed)' : 'off'],
      ['Hosted web search', settings.web_search || null],
      ['Time limit per call', record.goal ? 'none: a goal session is bounded by the per-problem limits' : settings.timeout_seconds ? fmt.seconds(settings.timeout_seconds) : 'none'],
      ['Automatic compaction at', settings.compact_tokens ? `${fmt.int(settings.compact_tokens)} tokens` : null],
      ['Answer schema', settings.output_schema ? h('span', { class: 'mono small' }, settings.output_schema) : null],
      ['Started', record.started ? fmt.full(record.started) : null],
      ['Turns', record.turns],
      ['Hosted web searches', record.web_searches],
      ['Folder', h('span', { class: 'mono small' }, record.path)],
    ]),
    episodeView(episode),
    record.kind === 'judge' ? judgeView(detail.judge, record) : null,
    launch ? h('div', { class: 'stack' },
      codeBlock((launch.command || []).join('\n'), { wrap: true, label: 'command line, one argument per line' }),
      kv([['Working directory', h('span', { class: 'mono small' }, launch.cwd)], ['Timeout', launch.timeout_seconds ? fmt.seconds(launch.timeout_seconds) : 'none']])) : null,
    detail.request ? h('details', null, h('summary', null, 'Requested settings as recorded (request.json)'), jsonBlock(detail.request, 'request.json')) : null,
    // The explanations that hold for every call of this kind: kept out of the way, not in the call's own pane.
    (detail.about || []).length ? h('details', { class: 'about' }, h('summary', null, 'About this record'),
      h('div', { class: 'stack', style: { marginTop: '8px' } }, detail.about.map((text) => note('info', text)))) : null);
}

function warningsView(warnings) {
  const errors = (warnings && Array.isArray(warnings.errors)) ? warnings.errors : [];
  const denials = (warnings && Array.isArray(warnings.policy_denials)) ? warnings.policy_denials : [];
  // A Claude Code proposer's: actions its permission rules refused, and API errors of its sub-agents.
  const refused = ['permission_denials', 'permission_events'].flatMap((key) => (warnings && Array.isArray(warnings[key]) ? warnings[key] : []));
  const subErrors = (warnings && Array.isArray(warnings.subagent_errors)) ? warnings.subagent_errors : [];
  // Background work (sub-agents, workflows, shells) killed before it finished: what it had not done is lost.
  const ended = (warnings && Array.isArray(warnings.background_tasks_ended)) ? warnings.background_tasks_ended : [];
  const killed = (warnings && Array.isArray(warnings.killed_tasks)) ? warnings.killed_tasks : [];
  // Sub-agents and workflows that failed (ultracode aborts a sub-agent after 600 s without progress). A background
  // command that exits with an error is not one: the model got its output as for any command.
  const failedTasks = (warnings && Array.isArray(warnings.failed_tasks)) ? warnings.failed_tasks : [];
  // WebSearch calls past the session's budget: each returned "Web search was not performed" as an ordinary result.
  const searches = warnings && Number(warnings.web_search_budget_hit) > 0 ? Number(warnings.web_search_budget_hit) : 0;
  const notes = [
    ['ultracode_unavailable', 'Ultracode: the session had no Workflow or Agent tool.'],
    ['ultracode_unused', 'Ultracode: the proposer never started a sub-agent or workflow.'],
    ['empty_final_response', 'The proposer ended without a final message; its files were kept.'],
    ['web_search_budget_hit', `${fmt.int(searches)} web search${searches === 1 ? ' was' : 'es were'} not performed: the session had used up its web search budget `
      + '(Claude Code\'s CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION, shared with its sub-agents). The model got "Web search was not performed: this session has used its web search budget" as the result. '
      + 'Counted in the event stream, which holds the main thread\'s tool results only: those of workflow agents and sub-agents are not in it.'],
  ].filter(([key]) => warnings && warnings[key]);
  const unexpected = (warnings && Array.isArray(warnings.subagent_unexpected_tools)) ? warnings.subagent_unexpected_tools : [];
  const results = (warnings && Array.isArray(warnings.result_events)) ? warnings.result_events : [];
  return h('div', { class: 'stack' },
    h('p', { class: 'small muted' }, 'Things that went wrong during the session without failing it: error events and error items the CLI reported, and tool actions the sandbox denied. A denied action is part of the trajectory; the model saw the refusal.'),
    errors.length ? h('div', { class: 'stack' }, h('h3', null, `Errors (${errors.length})`), errors.map((item, index) => jsonBlock(item, `error ${index + 1}`))) : null,
    denials.length ? h('div', { class: 'stack' }, h('h3', null, `Denied by the sandbox (${denials.length})`), codeBlock(denials.join('\n'), { wrap: true, label: 'stderr lines' })) : null,
    refused.length ? h('div', { class: 'stack' }, h('h3', null, `Refused by Claude Code's permissions (${refused.length})`), refused.map((item, index) => jsonBlock(item, `denial ${index + 1}`))) : null,
    subErrors.length ? h('div', { class: 'stack' }, h('h3', null, `Errors of sub-agents (${subErrors.length})`), subErrors.map((item, index) => jsonBlock(item, `sub-agent error ${index + 1}`))) : null,
    ended.length ? note('warn', h('strong', null, 'The CLI ended background work that was still running. '),
      'Claude Code kills the sub-agents and workflows a session left running some time after its turn ended (unless told to wait), '
      + 'and still reports success: what they had not finished is lost. It said: ', h('span', { class: 'mono small' }, ended.join(' '))) : null,
    killed.length ? h('div', { class: 'stack' }, h('h3', null, `Background tasks killed before they finished (${killed.length})`), codeBlock(killed.join('\n'), { wrap: true, label: 'task id (description)' })) : null,
    failedTasks.length ? h('div', { class: 'stack' }, h('h3', null, `Sub-agents and workflows that failed (${failedTasks.length})`),
      h('p', { class: 'small muted' }, 'Sub-agents or workflows that Claude Code marked failed, with its error (for example a sub-agent it aborted after 600 s without progress). '
        + 'The session went on without them: what they had not done is lost. (A background command that exits with an error is not listed: the model got its output.)'),
      codeBlock(failedTasks.join('\n'), { wrap: true, label: 'task id (description): error' })) : null,
    notes.length ? h('div', { class: 'stack' }, notes.map(([, text]) => note('warn', text))) : null,
    unexpected.length ? h('div', { class: 'stack' }, h('h3', null, `Tools a sub-agent used outside the allowed set (${unexpected.length})`), codeBlock(unexpected.join('\n'), { wrap: true, label: 'tool names' })) : null,
    results.length ? h('div', { class: 'stack' }, h('h3', null, `Result events of the session (${results.length})`), jsonBlock(withoutMoney(results), 'turns of each result, as the CLI reported them')) : null,
    errors.length || denials.length || refused.length || subErrors.length || ended.length || killed.length || failedTasks.length || notes.length || unexpected.length || results.length
      ? null : note('info', 'warnings.json lists nothing.'));
}

function filesView(files) {
  return files.length ? h('div', { class: 'table-wrap' }, h('table', null,
    h('thead', null, h('tr', null, h('th', null, 'File'), h('th', { class: 'num' }, 'Size'), h('th', null, ''))),
    h('tbody', null, files.map((file) => h('tr', null,
      h('td', { class: 'mono' }, file.name), h('td', { class: 'num' }, fmt.bytes(file.size)),
      h('td', null, viewButton(file.path, file.name)))))))
    : note('info', 'This folder holds no file.');
}

// ------------------------------------------------------------------ the dialog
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
  let tab = 'exchange';
  const content = h('div');
  const tabBox = h('div');
  const paint = () => {
    replace(tabBox, tabs([
      { id: 'exchange', label: 'Prompt and response', tip: 'What was sent to the model and what came back, exactly as recorded.' },
      { id: 'timeline', label: 'Timeline', count: detail.stream ? detail.stream.entries : undefined, tip: 'Every event of the session: reasoning, tool calls, web searches, errors, and the tool results that were returned to the model.' },
      record.goal ? { id: 'goal', label: 'Goal details', tip: 'The goal session: its thread, turns, goal status changes, compactions and exact tokens.' } : null,
      { id: 'usage', label: 'Tokens', tip: 'Token usage as the CLI reported it, by kind, and the call\'s weighted tokens.' },
      { id: 'access', label: 'Sandbox', tip: 'Where this call could read and write, and whether it had the network.' },
      { id: 'settings', label: 'Settings', tip: 'The model, effort and tools of the call, the harness run it belongs to, its command line, and what this record does and does not show.' },
      warnings ? { id: 'warnings', label: 'Warnings', count: record.warnings, tip: 'What went wrong without failing the call (warnings.json): errors, denied actions, background work that was killed or failed, web searches past the budget.' } : null,
      { id: 'files', label: 'Files', count: files.length, tip: 'The raw files this call left on disk.' },
    ].filter(Boolean), tab, (next) => { tab = next; draw(); }));
    if (tab === 'exchange') {
      replace(content, exchangeView(record, detail));
    } else if (tab === 'timeline') {
      replace(content, timelineView(record, detail));
    } else if (tab === 'goal') {
      replace(content, goalView(record, detail));
    } else if (tab === 'usage') {
      const raw = withoutMoney(detail.usage_raw);
      replace(content, h('div', { class: 'stack' },
        usageTable(record),
        record.usage && record.usage_lower_bound ? note('warn', h('strong', null, 'A lower bound. '),
          'The session ended before the CLI reported its totals, so these numbers were added up from what each request reported in the event stream. The real usage is at least this much.') : null,
        record.usage && record.usage_partial && !record.usage_lower_bound ? note('info', h('strong', null, 'Read from the event stream. '),
          'runtime never wrote usage.json for this call, because it failed or was stopped first. These are the CLI\'s own totals from the saved stream; runtime counts such figures as partial.') : null,
        weightsView(record),
        raw !== null && raw !== undefined ? h('details', null, h('summary', null, 'Usage as the CLI reported it (usage.json)'), jsonBlock(raw, 'usage.json')) : null));
    } else if (tab === 'access') {
      replace(content, accessView(detail.access));
    } else if (tab === 'settings') {
      replace(content, settingsView(record, detail));
    } else if (tab === 'warnings') {
      replace(content, warningsView(warnings));
    } else {
      replace(content, filesView(files));
    }
  };
  // Redrawn inside preserve(), so the tab or button that was just pressed with the keyboard keeps the focus.
  const draw = () => preserve(body, paint);
  // Only what says how this call went: the explanations that hold for every call are under Settings.
  const seen = [callNotes(record), (detail.notes || []).map((text) => note(record.status === 'ok' ? 'info' : 'warn', text)), record.note ? note('warn', record.note) : null];
  replace(body, headerView(record, detail), seen, tabBox, content);
  draw();
  return panel.closed;
}
