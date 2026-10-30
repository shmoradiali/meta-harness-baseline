// One model call in full. It opens on the exchange: the exact text sent to the model and the exact message that came
// back, one above the other, with nothing parsed, highlighted or relabelled; for a call made from a text of the workflow
// file, which text and the values it was filled with; for a resumed session, a link to the call it resumed (and for a new
// session after a lost one, to the call whose session could not be resumed). The rest is
// on tabs of its own: what happened during the session (Timeline, Goal details), the tokens it used, the sandbox it ran
// in, its settings and the files it left. Opened from the LLM ledger and from any page that names a call by its id:
// run:<path in the records folder> (run:rounds/02/proposal/call-001,
// run:rounds/01/evaluation/problem_07/solver-001/call-001, run:private/rounds/01/evaluation/problem_07/judge-001/call-001)
// or research:<session>/<path> (research:20261007-101500/find_papers/call-002); imported records keep v1's folder names.

import { get } from '../api.js';
import { h, button, badge, note, replace, fmt, plural, tabs, kv, openDialog, reportError, spinner, emptyState, preserve, named } from '../ui.js';
import { codeBlock, jsonBlock, document_ } from '../text.js';
import { store, configPath, callNotes, processWords, stoppedWords } from '../store.js';
import { KINDS, tokensOf, liveText, weightsText, withoutMoney, limitsText } from '../usage.js';

// What the runner found still running when a call or a harness run ended (its leftovers.json, as the server reads it: found,
// killed, stuck, gone, running, errors): what it stopped, what is stuck while exiting, what it could not stop. `what` names the
// call or the harness run. null without such a record.
export function leftoversView(found, what) {
  if (!found) return null;
  const list = (key) => (Array.isArray(found[key]) ? found[key] : []);
  const [killed, stuck, running, errors] = ['killed', 'stuck', 'running', 'errors'].map(list);
  const when = [found.at ? fmt.time(fmt.epoch(found.at)) : '', found.when || ''].filter(Boolean).join(', ');
  const said = `${when ? ` (${when})` : ''}`;
  if (!killed.length && !stuck.length && !running.length && !errors.length) {
    return h('p', { class: 'small muted' }, `No process was left running when ${what} ended${said} (leftovers.json).`);
  }
  const block = (title, items, words) => (items.length ? h('div', null,
    h('div', { class: 'small' }, h('strong', null, `${title} (${items.length})`), words ? ` ${words}` : ''),
    h('ul', { class: 'small mono', style: { margin: '2px 0 0', paddingLeft: '1.2em', overflowWrap: 'anywhere' } },
      items.map((item) => h('li', null, processWords(item) + (item.cwd ? ` in ${item.cwd}` : ''))))) : null);
  return note(running.length || errors.length ? 'bad' : 'warn',
    h('strong', null, `Left running when ${what} ended${said}: `), stoppedWords(found).text, ' (leftovers.json)',
    block('Stopped', killed),
    block('Stuck while exiting', stuck, 'They use no CPU, and no signal ends them: only a reboot clears them.'),
    block('Could not be stopped', running));
}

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

// Who a call is for. A v2 call names its models entry (request.json model_name: proposer, judge, researcher, ...) and its
// kind (ask, or base_model for the calls a harness makes with llm()); the records of v1 name a role instead, and call the
// base model's role "student", which the pages say as "base model".
const ROLE = { proposer: 'Proposer', researcher: 'Researcher', judge: 'Judge', base_model: 'Base model', second_base_model: 'Second base model', student: 'Base model' };

// The key a call is grouped by: base_model for every llm() call of a harness, else its models entry or v1 role.
export function roleKey(record) {
  if (!record) return '';
  if (record.kind === 'base_model' || record.kind === 'student' || record.role === 'student') return 'base_model';
  return record.model_name || (record.kind !== 'ask' ? record.kind : '') || record.role || '';
}

// A role in words: from a key ('proposer') or a call record.
export function roleName(value) {
  const key = typeof value === 'string' ? value : roleKey(value);
  if (ROLE[key]) return ROLE[key];
  return key ? key.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase()) : 'Model';
}

// Which of the workflow's base models made a call: the number the records give (2 is a second one, in older runs).
export function baseModelWords(number) {
  return number === 1 ? 'base model' : number === 2 ? 'second base model' : '';
}

// Which call of its step this is: 'solver-001/call-006' -> 'call 6'; 'judge-001/call-002' -> 'judge attempt 2' (a call that
// resumed the judge's session goes on with the attempt the server counts: session.attempt); v1's 'judge-001/attempt-2' ->
// 'judge attempt 2'; a session step's 'call-002' -> 'call 2'.
export function stepName(call) {
  const sub = String(call.sub || '');
  let match = sub.match(/^solver-(\d+)\/call-(\d+)$/);
  if (match) return `call ${Number(match[2])}` + (Number(match[1]) > 1 ? `, harness run ${Number(match[1])}` : '');
  match = sub.match(/^judge-(\d+)\/call-(\d+)$/);
  if (match) {
    const attempt = Number((sessionOf(call) || {}).attempt) || Number(match[2]);
    return (attempt > 1 ? `judge attempt ${attempt}` : 'judge call') + (Number(match[1]) > 1 ? `, review ${Number(match[1])}` : '');
  }
  match = sub.match(/^proposal-(\d+)$/);
  if (match) return `proposal attempt ${Number(match[1])}`;
  match = sub.match(/^(?:judge-(\d+)\/)?attempt-(\d+)$/);
  if (match) return (Number(match[2]) > 1 ? `judge attempt ${Number(match[2])}` : 'judge call') + (match[1] && Number(match[1]) > 1 ? `, review ${Number(match[1])}` : '');
  match = sub.match(/^call-(\d+)$/);
  if (match) return `call ${Number(match[1])}`;
  return sub;
}

// ------------------------------------------------------------------ a call's CLI session
// Every pause keeps the session of a call that was running (Claude Code's session, Codex's thread), and Continue resumes it
// in the next call; a new session starts only when the old one is gone. The server links the calls of one session
// (ledger.link_sessions): record.session says which of them a call is, the time of the ones before it (`before`, what a
// clock counts on from) and, for a new session, the call whose session could not be resumed (`new_after`).

// A call as the pages name it: 'call-002', or 'call-002/failed-01' for a failed attempt.
export function callName(id) {
  const parts = String(id || '').replace(/^[a-z]+:/, '').split('/');
  return (parts.length > 1 && /^failed-\d+$/.test(parts[parts.length - 1]) ? parts.slice(-2) : parts.slice(-1)).join('/');
}

// The session record of a call, a clock or a call of an evaluation, or null.
export function sessionOf(record) {
  const found = record && record.session;
  return found && typeof found === 'object' ? found : null;
}

const LOST = { 'not kept': 'it was not kept', missing: 'the CLI no longer had it' };

// 'new session: the previous one (call-001) could not be resumed (it was not kept)', or '' for any other call.
export function newSessionWords(record) {
  const after = (sessionOf(record) || {}).new_after;
  if (!after) return '';
  const why = LOST[after.why];
  return `new session: the previous one (${callName(after.call)}) could not be resumed${why ? ` (${why})` : ''}`;
}

// What a page shows next to a call: 'resumed from call-001 (session 997dc56b)', the words of a new session after a lost
// one, or ''.
export function sessionMark(record) {
  const session = sessionOf(record);
  if (!session) return '';
  if (session.resumed) {
    return `resumed from ${session.resumed_from ? callName(session.resumed_from) : 'an earlier call'}${session.short ? ` (session ${session.short})` : ''}`;
  }
  return newSessionWords(record);
}

// The seconds a call's session has worked by `now` (epoch seconds): the calls before it and this one, which counts until
// now while it runs.
export function sessionSeconds(record, now) {
  const before = Number((sessionOf(record) || {}).before) || 0;
  if (record.seconds !== null && record.seconds !== undefined) return before + Number(record.seconds);
  return before + (record.status === 'running' && record.started ? Math.max(0, now - record.started) : 0);
}

// The judge's categories, in words that never rely on colour (every category of drawers.js CATEGORY). A proof judged on
// points that earns some of them is PARTIAL; the verdict.json of workflow.v3.yaml and of the matharena workflow says LIMIT_PASS,
// LIMIT_PASS_WITH_FIX, LIMIT_PARTIAL or LIMIT_REJECT when the judge reviewed the ANSWER.md of a run its limit stopped. The last
// four are the code search's, of a program's run (no judge gives them: its checker and its time do).
export const VERDICTS = {
  PASS: 'Pass',
  PASS_WITH_FIX: 'Pass after the judge fixed the proof',
  PARTIAL: 'Part of the points',
  REJECT: 'Rejected',
  HARNESS_FAILURE: 'Harness failed',
  DISCARDED: 'Discarded (not the harness\'s failure: left out of every average)',
  LIMIT_EXCEEDED: 'Stopped at the limit (no output)',
  LIMIT_PASS: 'Pass (ANSWER.md at the limit)',
  LIMIT_PASS_WITH_FIX: 'Pass after the judge fixed it (ANSWER.md at the limit)',
  LIMIT_PARTIAL: 'Part of the points (ANSWER.md at the limit)',
  LIMIT_REJECT: 'Rejected (ANSWER.md at the limit)',
  WRONG: 'Wrong output (the checker rejected it)',
  CRASH: 'Crashed (another exit code than 0, or a signal)',
  CPU_RULE: 'Broke the CPU rule (more CPU time than its cores give)',
  BUILD_FAILURE: 'Not built (the round\'s build failed)',
};

// The kind of a verdict's badge: a pass is good; a reject, a failed harness, a run its limit stopped without output and a
// program's run that failed (wrong, crashed, broke the CPU rule, not built) are warnings; part of the points, a discarded
// run and a category another workflow file names are neither.
export function verdictKind(category) {
  const name = String(category || '');
  if (/^(LIMIT_)?PASS(_WITH_FIX)?$/.test(name)) return 'good';
  return /REJECT$|^HARNESS_FAILURE$|^LIMIT_EXCEEDED$|^WRONG$|^CRASH$|^CPU_RULE$|^BUILD_FAILURE$/.test(name) ? 'warn' : '';
}

// Where the token weights of a call come from, in a few words.
export function weightsSource(call) {
  if (call.weights_source === 'workflow') return `the workflow's token weights now, of its base model on ${call.model || 'its model'}`;
  if (call.weights_source === 'call') return 'the token weights recorded with the call (no base model of the workflow runs its model now)';
  if (call.weights_source === 'run') return 'the token weights the run started with (no base model of the workflow runs its model now)';
  if (call.weights_source === 'default') return `run.py's default token weights for ${call.backend || 'its backend'}`;
  return '';
}

// How far the token figures of a call can be trusted, in a few words; '' when they are the recorded totals.
function usageMark(call) {
  if (!call.usage) return '';
  if (call.usage_lower_bound) return 'lower bound';
  return call.usage_partial ? 'read from the event stream' : '';
}

// Where a call went: the provider and the program that carried it.
function routeName(call) {
  return [call.provider, call.via].filter(Boolean).join(' · ');
}

// The round of a call; the records of v1 call it the iteration.
export function roundOf(call) {
  return call.round !== undefined && call.round !== null ? call.round : call.iteration;
}

function where(record) {
  const round = roundOf(record);
  return [
    round ? `round ${round}` : record.records === 'research' ? 'research' : null,
    record.step || record.harness || null, record.problem || null, stepName(record),
  ].filter(Boolean).join(' · ');
}

// The id of another call of the same step (`call-001` next to this one), or an id as given.
function siblingId(record, name) {
  const text = String(name || '');
  if (/^(run|research|m|s|u):/.test(text)) return text;
  return String(record.id || '').replace(/[^/]+$/, text);
}

// The CLI that carried a call, as the exchange names it.
const cliName = (record) => (record.backend === 'claude' ? 'Claude Code' : 'Codex');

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
      record.stopped_by ? badge('stopped by the usage limit', 'warn') : null,
      record.goal ? badge('goal session', 'info') : null,
      routeName(record) ? badge(routeName(record), record.fake ? 'info' : '') : null,
      record.model ? badge(record.model + (record.effort ? ' · ' + record.effort : '')) : null,
      record.student === 2 ? badge(baseModelWords(2)) : null,
      record.verdict ? badge(VERDICTS[record.verdict] || record.verdict, verdictKind(record.verdict)) : null,
      record.warnings ? badge(`${record.warnings} warning${record.warnings === 1 ? '' : 's'}`, 'warn', 'alert') : null),
    kv([
      ['Call', h('span', { class: 'mono small' }, record.id)],
      ['Belongs to', where(record)],
      ['Duration', record.seconds !== null && record.seconds !== undefined ? fmt.seconds(record.seconds) : record.status === 'running' ? 'still running' : null],
      ['Session', sessionLine(record)],
      ['Tokens', spent],
      ['Goal thread', goal && goal.thread_id ? h('span', { class: 'mono small' }, goal.thread_id) : null],
    ]));
}

// The header's line on the call's CLI session: which of its calls this one is, what it resumed or why it began a new one,
// and how long the session has worked (the calls before this one, and with it). null for a call without a session record.
function sessionLine(record) {
  const session = sessionOf(record);
  if (!session || (!session.id && !session.resumed && !session.new_after)) return null;
  const now = store.run ? store.run.now : Date.now() / 1000;
  const words = [session.short ? `session ${session.short}` : 'its session', session.of > 1 ? `call ${session.number} of ${session.of}` : '',
    sessionMark(record), session.kept === false ? 'not kept by the CLI' : ''].filter(Boolean).join(' · ');
  const before = Number(session.before) || 0;
  const worked = before ? `${fmt.seconds(before)} of work before this call; ${fmt.seconds(sessionSeconds(record, now))} with it${record.status === 'running' ? ' so far' : ''}` : '';
  return h('span', null, words, worked ? h('div', { class: 'small muted' }, worked) : null);
}

// What a call that did not end well says about it, from its own records: error.json, else the row's error. A call that was
// stopped rather than failed says why in words, without the error's type: what paused it (an Interruption's detail), the usage
// limit, or runtime cancelling it when its harness run ended.
function failureText(record, detail) {
  const error = detail.error && typeof detail.error === 'object' ? detail.error : null;
  if (record.status === 'interrupted') {
    if (record.stopped_by) return `the account's usage limit (${record.stopped_by})`;
    if (error && ['Interruption', 'RunInterrupted'].includes(error.type)) return String(error.detail || error.error || 'the run was paused');
    if (error && /Evaluation cancelled/.test(String(error.error || ''))) return 'cancelled by runtime when its harness run ended';
    if (error && error.type === 'KeyboardInterrupt') return 'the search was stopped (Stop or Ctrl-C)';
  }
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
  const request = detail.request && typeof detail.request === 'object' ? detail.request : {};
  const session = sessionOf(record);
  // The server links the calls of a session (record.session); a record without that link names the call it resumed itself.
  const resumed = session ? (session.resumed && session.resumed_from) : request.resumed_from;
  return h('div', { class: 'stack exchange' },
    h('section', { class: 'stack sent' },
      h('h3', null, `Sent to the ${roleName(record).toLowerCase()}`),
      h('p', { class: 'small muted' }, `The exact text piped to the ${cli} CLI`),
      resumed ? resumedNote(record, resumed) : null,
      session && session.new_after ? newSessionNote(record) : null,
      detail.prompt_truncated ? note('warn', `Showing the first ${fmt.bytes(prompt.length)} of ${fmt.bytes(detail.prompt_bytes)}. Open prompt.txt under Files for the rest.`) : null,
      document_(prompt, { raw: true, label: 'prompt.txt', name: 'prompt.txt' }),
      detail.prompt_sha256 ? h('p', { class: 'tiny muted mono' }, 'sha256 ', detail.prompt_sha256) : null,
      request.template ? templateView(request) : null,
      detail.goal && (detail.goal.turn_inputs || []).length ? turnInputs(detail.goal.turn_inputs) : null),
    h('section', { class: 'stack received' },
      h('h3', null, `Returned by the ${cli} CLI`),
      h('p', { class: 'small muted' }, 'The final message of the CLI, exactly as returned'),
      answer,
      reasoning));
}

// "Resumed the session of call-001": a call that went on with the saved session of an earlier call (a pause, a usage limit, an
// outage, a retry).
function resumedNote(record, from) {
  const id = siblingId(record, from);
  const session = sessionOf(record);
  const name = callName(from);
  return note('info', h('strong', null, `Resumed the session of ${name}${session && session.short ? ` (session ${session.short})` : ''}. `),
    'The CLI went on with the saved session: the model had everything that session held, and then this prompt.',
    session && Number(session.before) ? ` The session had worked ${fmt.seconds(session.before)} before this call.` : '',
    h('div', { class: 'row' }, named('resumed-from', button({ label: `Open ${name}`, icon: 'ledger', small: true, tip: 'Open the call whose session this one resumed.', onClick: () => openCall(id) }))));
}

// A call that began a new session because the session of an earlier call could not be resumed (the runner warns about it).
function newSessionNote(record) {
  const after = sessionOf(record).new_after;
  const words = newSessionWords(record);
  return note('warn', h('strong', null, `${words.charAt(0).toUpperCase()}${words.slice(1)}. `),
    'This call began a new session.',
    h('div', { class: 'row' }, named('replaced', button({ label: `Open ${callName(after.call)}`, icon: 'ledger', small: true, tip: 'Open the call whose session could not be resumed.', onClick: () => openCall(siblingId(record, after.call)) }))));
}

// "Made from texts.<name>": the template of the workflow file and the values it was filled with (request.json).
function templateView(request) {
  const values = request.values && typeof request.values === 'object' ? Object.entries(request.values) : [];
  return h('details', { class: 'template' },
    h('summary', null, `Made from ${request.template}`, values.length ? ` with ${values.length} value${values.length === 1 ? '' : 's'}` : ''),
    h('p', { class: 'small muted' }, 'Each {name} of the text was replaced once by its value, left to right; nothing else was added. A long value is shown with its first 2,000 characters (request.json keeps them with their sha256).'),
    request.template_sha256 ? h('p', { class: 'tiny muted mono' }, 'template sha256 ', request.template_sha256) : null,
    values.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Placeholder'), h('th', null, 'Value'))),
      h('tbody', null, values.map(([key, value]) => h('tr', null, h('td', { class: 'mono small' }, `{${key}}`),
        h('td', null, valueCell(value))))))) : null);
}

// One value of request.json: plain, or {text (the first 2,000 characters), characters, sha256} for a long text.
function valueCell(value) {
  const long = value && typeof value === 'object' && typeof value.text === 'string';
  const shown = long ? value.text : typeof value === 'string' ? value : JSON.stringify(value);
  const cut = long && Number(value.characters) > value.text.length;
  return h('div', null,
    h('pre', { class: 'code wrap', style: { maxHeight: '160px', margin: '0' } }, shown),
    long && (cut || value.sha256) ? h('div', { class: 'tiny muted mono' }, [cut ? `first ${fmt.int(value.text.length)} of ${fmt.int(value.characters)} characters` : '', value.sha256 ? `sha256 ${value.sha256}` : ''].filter(Boolean).join(' · ')) : null);
}

// A goal session's turns: what each turn was given, in full (turns.jsonl), next to the prompt.
function turnInputs(turns) {
  return h('details', { class: 'turns' },
    h('summary', null, `What each turn of the goal session was given (${turns.length})`),
    turns.map((turn) => h('div', { class: 'stack', style: { gap: '4px', marginTop: '8px' } },
      h('div', { class: 'small' }, h('strong', null, `Turn ${turn.turn}`), turn.trigger === 'auto' ? ' · continued by Codex on its own' : turn.trigger === 'explicit' ? ' · started by run.py' : '',
        turn.at ? ` · ${fmt.time(turn.at)}` : ''),
      document_(turn.text || '', { raw: true, label: `turn ${turn.turn}` }))));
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
    named('show-' + id, button({ label, small: true, tip, pressed: filter === id, onClick: () => { filter = id; drawBar(); draw(); } })))));
  const footer = h('div', { class: 'pager' });
  const load = async (offset) => {
    const data = await get('/api/call/timeline', { config: configPath(), id: record.id, offset });
    entries = entries.concat(data.entries);
    total = data.total;
    draw();
    preserve(footer, () => replace(footer, entries.length < total
      ? named('more', button({ label: `Load more (${fmt.int(total - entries.length)} left)`, tip: 'Load the next events of this session.', onClick: () => load(entries.length).catch(reportError) }))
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
function usageTable(record) {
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

// A Codex call with sub-agents (ledger.agents_of): its tokens per agent, the main agent first; together they are the call's tokens.
function agentsView(agents) {
  if (!Array.isArray(agents) || agents.length < 2) return null;
  const subs = agents.length - 1;
  const name = (agent) => (agent.agent === 'main' ? 'Main agent' : agent.agent_path || agent.thread_id || 'Sub-agent');
  return h('div', { class: 'stack' },
    h('h3', null, 'By agent'),
    h('p', { class: 'small muted' }, `This call handed work to ${subs === 1 ? 'one sub-agent' : `${subs} sub-agents`} (Codex's sub-agents, sub_agents: true). `
      + 'Their tokens are in the totals above: usage.json holds one entry per sub-agent, marked sub_agent.'),
    h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Agent'), h('th', null, 'Model, effort'),
        h('th', { class: 'num' }, 'Total'), h('th', { class: 'num', tip: 'Each kind of token counted with the call\'s weights.' }, 'Weighted'))),
      h('tbody', null, agents.map((agent) => h('tr', null,
        h('td', { class: 'small' }, h('div', null, name(agent)),
          agent.thread_id ? h('div', { class: 'tiny muted mono' }, agent.thread_id + (agent.parent_thread_id ? ` (from ${agent.parent_thread_id})` : '')) : null),
        h('td', { class: 'small' }, [agent.model, agent.effort].filter(Boolean).join(', ') || '-'),
        h('td', { class: 'num' }, fmt.int((agent.tokens || {}).total)),
        h('td', { class: 'num' }, h('strong', null, fmt.int((agent.tokens || {}).weighted)))))))));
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
      'each kind of token counted with its weight (the base models\' price_* ratios of the workflow file).') : null,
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

// What the judge concluded, for a judge call. For a v2 call that is the problem's verdict.json: the figures after the
// workflow's rules (the verdict step); the judge's own answer is shown apart, as given. A v1 record (and an imported
// round) holds the conclusion in the judge's result.json, which is read as it is.
function judgeView(judge, record) {
  if (!judge) return null;
  const failed = judge.failed_attempts || [];
  const decided = judge.attempts !== null && judge.attempts !== undefined;
  const answer = judge.answer && typeof judge.answer === 'object' ? judge.answer : null;
  return h('div', { class: 'card stack' },
    h('h3', null, 'What the judge concluded'),
    judge.category
      ? kv([
        ['Verdict', VERDICTS[judge.category] || judge.category],
        ['Given by', decided ? `attempt ${judge.attempts}` + (record.attempt === judge.attempts ? ' (this call)' : ' (another call of this review)') : null],
        ['Score', judge.score === null || judge.score === undefined ? null : fmt.figure('score', judge.score)],
        ['Fixes', judge.edits === 'applied' ? 'the judge\'s repaired proof is used' : judge.edits ? 'none' : null],
        ['Bugs found', judge.bugs || null],
        ['From', answer ? h('span', { class: 'mono small' }, judge.verdict_file || 'verdict.json') : null],
      ])
      : note(judge.error ? 'bad' : 'info', judge.error ? `The judge failed: ${judge.error}` : 'The judge has not concluded yet.'),
    answer ? h('div', { class: 'stack' },
      h('h3', null, 'The judge\'s answer, before the workflow\'s rules'),
      h('p', { class: 'small muted' }, 'As the judge gave it (its review\'s result.json). The verdict step of the workflow file makes it consistent: the conclusion above is what counts.'),
      kv([['Verdict', answer.verdict], ['Edits', answer.edits], ['Bugs', answer.bugs || null],
        ['Solution', answer.solution ? `${fmt.int(String(answer.solution).length)} characters` : null]])) : null,
    failed.length ? h('div', null, h('strong', null, 'Answers it could not use: '),
      failed.map((item) => h('div', { class: 'small' }, `attempt ${item.attempt}: ${item.error}`))) : null,
    h('p', { class: 'tiny muted mono' }, judge.folder));
}

// The harness run a base model call belongs to (solver-NNN/result.json and launch.json). Its warnings are its own, listed in
// its evaluation (Harness run tab): here they are counted, with the way there.
function episodeView(episode) {
  if (!episode) return null;
  const warned = (episode.warnings || []).length;
  // The evaluation is the problem's folder, the one that holds the harness run (solver-NNN).
  const evaluation = String(episode.folder || '').replace(/[\\/][^\\/]*$/, '');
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
    warned ? h('div', { class: 'row' }, h('span', { class: 'small muted' }, `The harness run has ${warned} warning${warned === 1 ? '' : 's'}: see its evaluation (Harness run tab).`),
      evaluation ? named('episode-evaluation', button({ label: 'Open its evaluation', icon: 'grid', small: true, kind: 'ghost',
        tip: 'Open the evaluation of the problem this harness run worked on, at its Harness run tab.',
        // Imported when it is needed: drawers.js imports this module.
        onClick: () => import('./drawers.js').then((drawers) => drawers.openEvaluation(evaluation, { tab: 'run' })).catch(reportError) })) : null) : null,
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
      ['Role', `${roleName(record)}${record.kind === 'base_model' ? ': a call a harness made with llm()' : record.kind === 'ask' ? ': a session of an ask step' : ''}`],
      ['Step', record.step || null],
      ['Model', settings.model || record.model || null],
      ['Effort', effort ? effort + (configured ? ` (chosen for this call by the harness; the base model's setting is ${configured})` : '') : null],
      ['Base model', record.student === 2 ? baseModelWords(2) : null],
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
    leftoversView(detail.leftovers, 'this call'),
    detail.judge ? judgeView(detail.judge, record) : null,
    launch ? h('div', { class: 'stack' },
      codeBlock((launch.command || []).join('\n'), { wrap: true, label: 'command line, one argument per line' }),
      kv([['Working directory', h('span', { class: 'mono small' }, launch.cwd)], ['Timeout', launch.timeout_seconds ? fmt.seconds(launch.timeout_seconds) : 'none']])) : null,
    detail.request ? h('details', null, h('summary', null, 'Requested settings as recorded (request.json)'), jsonBlock(detail.request, 'request.json')) : null,
    // The explanations that hold for every call of this kind: kept out of the way, not in the call's own pane.
    (detail.about || []).length ? h('details', { class: 'about' }, h('summary', null, 'About this record'),
      h('div', { class: 'stack', style: { marginTop: '8px' } }, detail.about.map((text) => note('info', text)))) : null);
}

// warnings.json keys that are no finding: the turns of each result (for comparison), Codex reconnecting by itself (it went on),
// and tools the CLI refused itself (the model was told and went on). They are shown, not counted (as ledger._warning_count).
const QUIET = ['result_events', 'retries', 'refused_tools'];
const REFUSALS = ['permission_denials', 'permission_events'];
// The headings of the lists of warnings.json; a key that is not here gets its own heading from its name.
const HEADINGS = {
  errors: 'Errors', policy_denials: 'Denied by the sandbox', subagent_errors: 'Errors of sub-agents', killed_tasks: 'Background tasks killed before they finished',
  failed_tasks: 'Sub-agents and workflows that failed', unexpected_tools: 'Tools used outside the allowed set', subagent_unexpected_tools: 'Tools a sub-agent used outside the allowed set',
  refused_requests: 'Requests refused', mcp_servers: 'MCP servers', plugins: 'Plugins', error_events: 'Error events', api_errors: 'API errors', unexpected_subagents: 'Unexpected sub-agents',
};
const reconnect = (item) => /^Reconnecting/.test(String(item && typeof item === 'object' ? item.message : item));

// The refusals of Claude Code's permissions, once each: permission_denials and permission_events can name the same action
// (by tool_use_id). Each is {tool, input, reasons}.
function refusalsOf(warnings) {
  const found = new Map();
  for (const key of REFUSALS) {
    for (const item of Array.isArray(warnings[key]) ? warnings[key] : []) {
      const value = item && typeof item === 'object' ? item : { message: String(item) };
      const id = value.tool_use_id || `${key}-${found.size}`;
      const entry = found.get(id) || { tool: '', input: null, reasons: [] };
      entry.tool = entry.tool || value.tool_name || '';
      entry.input = entry.input || value.tool_input || null;
      for (const reason of [value.message, value.decision_reason]) {
        if (reason && !entry.reasons.includes(String(reason))) entry.reasons.push(String(reason));
      }
      found.set(id, entry);
    }
  }
  return [...found.values()];
}

// What the Warnings tab lists, with the count of each part; their sum is the call's badge (ledger._warning_count).
export function warningParts(warnings) {
  const value = warnings && typeof warnings === 'object' ? warnings : {};
  const parts = [];
  const refusals = refusalsOf(value);
  if (refusals.length) parts.push({ key: 'refusals', count: refusals.length, items: refusals });
  for (const [key, item] of Object.entries(value)) {
    if (QUIET.includes(key) || REFUSALS.includes(key)) continue;
    const items = Array.isArray(item) ? (key === 'errors' ? item.filter((entry) => !reconnect(entry)) : item) : null;
    if (items) {
      if (items.length) parts.push({ key, count: items.length, items });
    } else if (item && !(typeof item === 'object' && !Object.keys(item).length)) parts.push({ key, count: 1, value: item });
  }
  return parts;
}

// One note of warnings.json (a key whose value is not a list), in words; `who` is the role (the proposer, the researcher).
function noteWords(key, value, who) {
  const searches = Number(value) || 0;
  const words = {
    ultracode_unavailable: 'Ultracode: the session had no Workflow or Agent tool.',
    ultracode_unused: `Ultracode: the ${who} never started a sub-agent or workflow.`,
    empty_final_response: `The ${who} ended without a final message; its files were kept.`,
    web_search_budget_hit: `${fmt.int(searches)} web search${searches === 1 ? ' was' : 'es were'} not performed: the session had used up its web search budget `
      + '(Claude Code\'s CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION, shared with its sub-agents). The model got "Web search was not performed: this session has used its web search budget" as the result. '
      + 'Counted in the event stream, which holds the main thread\'s tool results only: those of workflow agents and sub-agents are not in it.',
  };
  return words[key] || `${key.replace(/_/g, ' ')}: ${typeof value === 'object' ? JSON.stringify(value) : String(value)}`;
}

function warningsView(warnings, record) {
  const value = warnings && typeof warnings === 'object' ? warnings : {};
  const who = roleName(record).toLowerCase();
  const parts = warningParts(value);
  const total = parts.reduce((sum, part) => sum + part.count, 0);
  const text = (items) => items.map((item) => (typeof item === 'string' ? item : JSON.stringify(item))).join('\n');
  const section = (part) => {
    const title = `${HEADINGS[part.key] || part.key.replace(/_/g, ' ').replace(/^./, (first) => first.toUpperCase())} (${part.count})`;
    if (part.key === 'refusals') {
      return h('div', { class: 'stack' }, h('h3', null, `Refused by Claude Code's permissions (${part.count})`),
        h('p', { class: 'small muted' }, `Each action once: the tool, what it was asked to do, and why it was refused. The ${who} saw the refusal and went on.`),
        part.items.map((item) => h('div', { class: 'stack', style: { gap: '4px' } },
          h('div', { class: 'small' }, h('strong', null, item.tool || 'a tool'), item.reasons.length ? `: ${item.reasons.join('; ')}` : ''),
          item.input ? h('pre', { class: 'code wrap', style: { margin: '0', maxHeight: '120px' } }, fmt.short(JSON.stringify(item.input), 600)) : null)));
    }
    if (part.key === 'background_tasks_ended') {
      return note('warn', h('strong', null, 'The CLI ended background work that was still running. '),
        'Claude Code kills the sub-agents and workflows a session left running some time after its turn ended (unless told to wait), '
        + 'and still reports success: what they had not finished is lost. It said: ', h('span', { class: 'mono small' }, text(part.items).replace(/\n/g, ' ')));
    }
    if (part.key === 'failed_tasks') {
      return h('div', { class: 'stack' }, h('h3', null, title),
        h('p', { class: 'small muted' }, 'Sub-agents or workflows that Claude Code marked failed, with its error (for example a sub-agent it aborted after 600 s without progress). '
          + 'The session went on without them: what they had not done is lost. (A background command that exits with an error is not listed: the model got its output.)'),
        codeBlock(text(part.items), { wrap: true, label: 'task id (description): error' }));
    }
    if (!part.items) return note('warn', noteWords(part.key, part.value, who));
    const plain = part.items.every((item) => typeof item === 'string');
    return h('div', { class: 'stack' }, h('h3', null, title),
      plain ? codeBlock(part.items.join('\n'), { wrap: true, label: part.key }) : part.items.map((item, index) => jsonBlock(item, `${part.key} ${index + 1}`)));
  };
  // What is shown and not counted: Codex reconnecting by itself, tools the CLI refused, the turns of each result.
  const retries = [...(Array.isArray(value.retries) ? value.retries : []), ...(Array.isArray(value.errors) ? value.errors.filter(reconnect) : [])];
  const statuses = [...new Set(retries.map((item) => (String(item && typeof item === 'object' ? item.message : item).match(/HTTP \d{3}/) || [])[0]).filter(Boolean))];
  const refusedTools = Array.isArray(value.refused_tools) ? value.refused_tools : [];
  const results = Array.isArray(value.result_events) ? value.result_events : [];
  return h('div', { class: 'stack' },
    h('p', { class: 'small muted' }, `Things that went wrong during the session without failing it (warnings.json): ${plural(total, 'finding')}. `
      + 'A denied action is part of the trajectory; the model saw the refusal.'),
    parts.map(section),
    retries.length ? note('info', `Codex reconnected by itself ${retries.length === 1 ? 'once' : `${retries.length} times`}${statuses.length ? ` (${statuses.join(', ')})` : ''}: the provider was briefly busy, and nothing was lost.`) : null,
    refusedTools.length ? note('info', `Tools the CLI itself refused (the ${who} does not have them; it was told and went on): ${text(refusedTools).replace(/\n/g, ', ')}.`) : null,
    results.length ? h('div', { class: 'stack' }, h('h3', null, `Result events of the session (${results.length})`), jsonBlock(withoutMoney(results), 'turns of each result, as the CLI reported them')) : null,
    parts.length || retries.length || refusedTools.length || results.length ? null : note('info', 'warnings.json lists nothing.'));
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
  panel.dialog.querySelector('h2').textContent = `${roleName(record)} call`;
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
        agentsView(detail.agents),
        weightsView(record),
        raw !== null && raw !== undefined ? h('details', null, h('summary', null, 'Usage as the CLI reported it (usage.json)'), jsonBlock(raw, 'usage.json')) : null));
    } else if (tab === 'access') {
      replace(content, accessView(detail.access));
    } else if (tab === 'settings') {
      replace(content, settingsView(record, detail));
    } else if (tab === 'warnings') {
      replace(content, warningsView(warnings, record));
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
