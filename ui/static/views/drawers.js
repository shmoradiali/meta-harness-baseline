// Side panels shared by several pages: one model call in full, and one evaluation in full.

import { get } from '../api.js';
import { h, button, badge, note, replace, fmt, plural, tabs, kv, openDialog, spinner, preserve } from '../ui.js';
import { codeBlock, document_ } from '../text.js';
import { configPath, navigate, runOf } from '../store.js';
import { timeChart } from '../charts.js';
import { MEMORY_ROLES, tokenTip, limitsText, pauseReason, stoppedAtText } from '../usage.js';
import { openCall, viewButton, roleName, sessionMark, sessionOf, leftoversView } from './call.js';
import { tokenPanel } from './tokens.js';
import { percentText, secondsText, speedupText } from '../figures.js';

// The call dialog lives in call.js; the pages that open a call import it from here as well.
export { openCall, roleName };

// The categories the shipped workflow files' `result` steps give (the `verdict` and `result` formulas say when):
// [class, glyph, label]: the glyph and the label say it without relying on colour. A proof judged on points that earns
// some of them is PARTIAL (its score a fraction). workflow.v3.yaml and the matharena workflow also judge the ANSWER.md of
// a run its limit stopped: LIMIT_PASS, LIMIT_PASS_WITH_FIX, LIMIT_PARTIAL, LIMIT_REJECT (it scores when its draft_counts
// says so). The code search's runs of a program are PASS (correct), WRONG (the checker rejected the output),
// LIMIT_EXCEEDED (past the time limit), CRASH (another exit code, or a signal), CPU_RULE (more CPU time than its cores
// give) or BUILD_FAILURE (the round's program was not built): PROGRAM_CATEGORIES. Another workflow file may name other
// categories: they are shown as written, with a neutral mark (OTHER).
export const CATEGORY = {
  PASS: ['pass', '✓', 'Pass'],
  PASS_WITH_FIX: ['fix', '✎', 'Pass with fix'],
  PARTIAL: ['mixed', '◐', 'Part of the points'],
  REJECT: ['zero', '✗', 'Rejected'],
  HARNESS_FAILURE: ['fail', '!', 'Harness failed'],
  DISCARDED: ['other', '○', 'Discarded (not the harness\'s failure: left out of every average)'],
  LIMIT_EXCEEDED: ['limit', '■', 'Stopped at the limit (no output)'],
  LIMIT_PASS: ['pass', '✓', 'Pass (ANSWER.md at the limit)'],
  LIMIT_PASS_WITH_FIX: ['fix', '✎', 'Pass with fix (ANSWER.md at the limit)'],
  LIMIT_PARTIAL: ['mixed', '◐', 'Part of the points (ANSWER.md at the limit)'],
  LIMIT_REJECT: ['zero', '✗', 'Rejected (ANSWER.md at the limit)'],
  WRONG: ['zero', '✗', 'Wrong output'],
  CRASH: ['fail', '!', 'Crashed'],
  CPU_RULE: ['fail', '⊘', 'Broke the CPU rule'],
  BUILD_FAILURE: ['fail', '⚒', 'Not built'],
};
export const OTHER = ['other', '?', 'another category, as the workflow file names it'];
export const PROGRAM_CATEGORIES = ['PASS', 'WRONG', 'LIMIT_EXCEEDED', 'CRASH', 'CPU_RULE', 'BUILD_FAILURE'];

// One row of glyphs that names the categories, with any extra [class, glyph, text] entries after them.
export function legend(...extra) {
  return legendOf(Object.keys(CATEGORY), ...extra);
}

// The same for some of the categories only (`names`: keys of CATEGORY), such as a program's (PROGRAM_CATEGORIES).
export function legendOf(names, ...extra) {
  const entries = names.filter((name) => Object.hasOwn(CATEGORY, name)).map((name) => CATEGORY[name]);
  return h('div', { class: 'legend-row' }, [...entries, OTHER, ...extra].map(([cls, mark, text]) => h('span', null, glyph({ cls, glyph: mark }), text)));
}

// The look of one (harness, problem) evaluation: class, glyph and a label that never relies on colour.
export function verdict(cell) {
  if (cell.state === 'scored' || cell.category) {
    const known = typeof cell.category === 'string' && Object.hasOwn(CATEGORY, cell.category);
    const [cls, mark, label] = known ? CATEGORY[cell.category] : [OTHER[0], OTHER[1], cell.category ? String(cell.category) : 'Scored'];
    return { cls, glyph: mark, label, score: cell.score };
  }
  if (cell.stopped_at) return { cls: 'limit', glyph: '■', label: 'Stopped at the limit (no output)' };
  if (cell.paused) return { cls: 'pause', glyph: '‖', label: 'Paused' };
  if (cell.interrupted) return { cls: 'wait', glyph: '‖', label: 'Interrupted' };
  if (cell.state === 'solving' || cell.state === 'starting') return { cls: 'run', glyph: '…', label: cell.calls ? `Solving (call ${cell.calls})` : 'Solving' };
  if (cell.state === 'judging') return { cls: 'run', glyph: '…', label: cell.judge_attempts > 1 ? 'Judging (second attempt)' : 'Judging' };
  if (cell.state === 'running') return { cls: 'run', glyph: '…', label: 'Running (the timed run)' };
  if (cell.state === 'profiling') return { cls: 'run', glyph: '…', label: 'Profiling' };
  if (cell.state === 'checking') return { cls: 'run', glyph: '…', label: 'Checking' };
  if (cell.state === 'solver_error') return { cls: 'fail', glyph: '!', label: 'Infrastructure failure' };
  if (cell.state === 'judge_error') return { cls: 'fail', glyph: '!', label: 'Judge failed' };
  return { cls: 'wait', glyph: '·', label: 'Queued' };
}

export function glyph(view) {
  return h('span', { class: 'glyph ' + view.cls, 'aria-hidden': 'true' }, view.glyph);
}

// Calls per base model of one evaluation, e.g. "gpt-6.1-sol 12, claude-opus-5-5 2"; models that made
// no call are left out. `models` is {name: {calls, tokens}} as the scanner reports it.
function modelCalls(models) {
  const used = Object.entries(models || {}).filter(([, entry]) => entry && entry.calls);
  return used.map(([name, entry]) => `${name} ${entry.calls}`).join(', ');
}

// ------------------------------------------------------------------ one evaluation
// The id of a call of an evaluation: the one the server gives, else run:<its path in the records folder>.
function callId(folder, call) {
  if (call.id) return call.id;
  const records = (runOf() || {}).folder || '';
  const path = `${folder}/${call.name}`;
  return records && path.startsWith(records + '/') ? 'run:' + path.slice(records.length + 1) : 'run:' + path;
}

// How a call of an evaluation ended. running: at work now; retried: it failed and runtime tried it again in a later call.
const CALL_STATE = {
  ok: ['completed', 'good'], running: ['running', 'accent'], error: ['failed', 'bad'], retried: ['failed, retried', 'warn'],
  interrupted: ['interrupted', 'warn'], unfinished: ['no end recorded', 'warn'],
};
// The icon of a call's button: a paused one (a pause, the usage limit) has the pause sign, a failed one the alert.
const CALL_ICON = { ok: 'ledger', running: 'clock', interrupted: 'pause', error: 'alert', retried: 'alert' };

// One button per call. A call that resumed an earlier call's session says so (and how long the session had worked before
// it); a new session after a lost one says that too.
function callButtons(calls, open, what) {
  if (!calls.length) return h('span', { class: 'small muted' }, `No ${what} call was made.`);
  return h('div', { class: 'row' }, calls.map((call) => {
    const state = CALL_STATE[call.state] || [call.state, ''];
    const mark = sessionMark(call);
    const before = Number((sessionOf(call) || {}).before) || 0;
    return button({
      label: `${call.name}${call.model ? ' · ' + call.model : ''}${call.seconds !== null && call.seconds !== undefined ? ' · ' + fmt.seconds(call.seconds) : ''}${mark ? ` · ${mark}` : ''}`,
      small: true, icon: CALL_ICON[call.state] || 'ledger',
      tip: `Open ${call.name} (${state[0]}${call.stopped_by ? `: the usage limit stopped it, ${call.stopped_by}` : ''}): the prompt, the timeline, the reply and its tokens.`
        + (before ? ` Its session had worked ${fmt.seconds(before)} before this call.` : ''),
      onClick: () => open(call),
    });
  }));
}

// What the harness printed (solver-NNN/harness.log): a block of its own, closed until it is wanted, with its line
// count. The page gets the first 64 KB and says when that is not all of it; a harness run without the file has none.
function harnessLog(solver) {
  if (solver.log_bytes === null || solver.log_bytes === undefined) return null;
  const lines = solver.log_lines;
  return h('details', { class: 'harness-log' },
    h('summary', null, 'What the harness printed (harness.log)',
      lines !== null && lines !== undefined ? ` · ${fmt.int(lines)} line${lines === 1 ? '' : 's'}` : ` · ${fmt.bytes(solver.log_bytes)}`),
    solver.log ? codeBlock(solver.log, { wrap: true, label: 'harness.log', name: 'harness.log' }) : h('p', { class: 'small muted' }, 'The harness printed nothing.'),
    solver.log_truncated ? note('info', `Showing the first ${fmt.bytes(solver.log.length)} of ${fmt.bytes(solver.log_bytes)}. `,
      viewButton(solver.log_path, 'harness.log', 'Show the whole log.')) : null);
}

// The pauses a harness run was resumed after, in one line: "Resumed after 2 pauses: you paused the run (13:38); the usage limit
// (15:18)." From its record of them (resumed), or from the notes an older runner kept among its warnings. null without any.
function resumedLine(solver) {
  const resumed = solver.resumed || [];
  const reasons = resumed.length
    ? resumed.map((item) => `${pauseReason(item) || 'a pause'}${item.at ? ` (${fmt.time(fmt.epoch(item.at))})` : ''}`)
    : (solver.notes || []).map((text) => (String(text).match(/^Resumed \((?:stopped: )?(.*?)\)(?::|$)/) || [])[1] || 'a pause');
  if (!reasons.length) return null;
  return note('info', `Resumed after ${plural(reasons.length, 'pause')}: ${reasons.join('; ')}. A pause is no warning: the harness run went on from its saved state.`);
}

// The tries of a harness run on this problem: the last one (the one that counts, or the one at work) first, the earlier ones
// folded under it. An earlier try ended in a failed model request (the runner ran the problem again from scratch) or was
// replaced (a paused try whose work folder was set aside): neither is the harness's failure, and it counts in nothing.
function triesView(solvers, dir) {
  const last = solvers[solvers.length - 1];
  const earlier = solvers.slice(0, -1);
  const stopped = earlier.filter((solver) => (solver.result || {}).status === 'model_failure').length;
  return [solverView(last, dir),
    earlier.length ? h('details', null, h('summary', { class: 'small', style: { cursor: 'pointer' } },
      `Earlier tries (${earlier.length}): ${[stopped ? `${stopped} stopped by a failed model request` : '', earlier.length - stopped ? `${earlier.length - stopped} replaced` : ''].filter(Boolean).join(', ')}. Not the harness's failures; they count in no score, cost or cap.`),
    h('div', { class: 'stack' }, earlier.slice().reverse().map((solver) => solverView(solver, dir, true)))) : null];
}

function solverView(solver, dir, replaced = false) {
  const result = solver.result || {};
  const saved = solver.state || null;
  const failedRequest = result.status === 'model_failure';
  const paused = saved && saved.status === 'paused' && !replaced;
  const status = failedRequest ? badge('stopped: a model request failed', 'warn')
    : replaced && !solver.result ? badge('replaced', 'warn')
      : solver.stopped_at ? badge('stopped at the limit', 'warn')
    : paused ? badge('paused', 'warn')
      : solver.interrupted ? badge('interrupted', 'warn')
        : solver.result ? badge(result.status, result.status === 'ok' ? 'good' : 'bad')
          : solver.running ? badge('running', 'accent live') : badge('no result: running, or cut off', 'warn');
  return h('div', { class: 'card stack' },
    h('div', { class: 'row' }, h('h3', null, solver.name), status,
      result.seconds !== undefined ? h('span', { class: 'small muted' }, fmt.seconds(result.seconds)) : null,
      solver.tokens ? h('span', { class: 'small muted', tip: tokenTip(solver.tokens) }, `${fmt.compact(solver.tokens.weighted)} weighted tokens`) : null,
      solver.memory && solver.memory.summary ? h('span', { class: 'small muted' }, `peak ${fmt.mb(solver.memory.summary.peak_mb)}`) : null),
    solver.stopped_at ? note('warn', h('strong', null, 'Stopped at the limit, with no output: '), stoppedAtText(solver.stopped_at),
      '. Nothing this harness run returned was used. Its work folder and calls are kept below. (A workflow that judges a file the run left, as '
      + 'workflow.v3.yaml does with ANSWER.md, shows that file under Proof and the judge\'s verdict on it under Verdict: LIMIT_PASS, '
      + 'LIMIT_PASS_WITH_FIX or LIMIT_REJECT.)') : null,
    paused && !solver.stopped_at ? note('warn', h('strong', null, 'Paused'), saved.pause ? ` (${pauseReason(saved.pause)})` : '',
      '. Everything is saved: Continue resumes this very harness run in its working folder. A call that had finished is not paid for again, '
      + 'and a call that was running resumes its session (a goal session its thread) in a new call. Only a session that is gone is replaced by a new one, with a warning.') : null,
    failedRequest ? note('info', h('strong', null, 'A model request failed for the provider\'s or the network\'s sake: '), result.error,
      '. Not the harness\'s failure: the runner ran the harness on this problem again from scratch, and this try counts in no score, cost or cap.') : null,
    replaced && !solver.result ? note('info', 'Replaced by a later try: it stopped before it returned (a pause), and its work folder was set aside, so it was not resumed. It counts in nothing.') : null,
    solver.interrupted && !paused && !replaced && !solver.stopped_at ? note('warn', 'This harness run was stopped or cancelled before it returned. It is not a failure: a resumed search runs the harness on this problem again.') : null,
    !solver.interrupted && result.error && !failedRequest && !solver.stopped_at ? note('bad', h('strong', null, result.status === 'infrastructure_error' ? 'Infrastructure failure (unscored): ' : result.status === 'discarded' ? 'Discarded (not counted, not the harness\'s failure): ' : 'The harness failed: '), result.error) : null,
    solver.warnings.length ? note('warn', h('strong', null, solver.warnings.length === 1 ? 'Warning:' : `Warnings (${solver.warnings.length}):`),
      h('ul', { class: 'small', style: { margin: '4px 0 0', paddingLeft: '1.2em' } }, solver.warnings.map((text) => h('li', null, text)))) : null,
    resumedLine(solver),
    leftoversView(solver.leftovers, 'this harness run'),
    solver.paused_seconds ? note('info', h('strong', null, `Waited ${fmt.seconds(solver.paused_seconds)}`),
      ` to try failed calls again${(solver.waits || []).length ? ` (${solver.waits.length} wait${solver.waits.length === 1 ? '' : 's'})` : ''}: not counted in its time or against its time limit.`,
      (solver.waits || []).length ? h('ul', { class: 'small', style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, solver.waits.slice(0, 20).map((wait) => h('li', null,
        `${wait.from ? fmt.time(wait.from) : '?'} to ${wait.to ? fmt.time(wait.to) : 'now'}${wait.from && wait.to ? ` (${fmt.seconds(wait.to - wait.from)})` : ''}: ${wait.reason || 'waiting'}`
        + (wait.calls && wait.calls.length ? `, ${wait.calls.join(', ')}` : '')))) : null) : null,
    kv([
      [solver.students.length === 1 ? 'Base model' : 'Base models', solver.students.map((student) => `${student.model} (${student.backend}, effort ${student.effort})`).join('; ')],
      ['Sandbox', solver.sandbox === 'codex' ? 'codex sandbox: the harness could write only its work folder and its own folder (io/)' : solver.sandbox === 'none' ? 'none: the harness ran unsandboxed' : solver.sandbox],
      ['Limits', limitsText(solver.limits) || null],
      ['Active time', saved && saved.active_seconds !== null && saved.active_seconds !== undefined ? `${fmt.seconds(saved.active_seconds)} (time paused or spent waiting is not counted)` : null],
      ['Started', solver.started ? fmt.full(solver.started) : null],
    ]),
    h('div', null, h('h3', null, `Base model calls (${solver.calls.length})`), callButtons(solver.calls, (call) => openCall(callId(`${dir}/${solver.name}`, call)), 'base model')),
    h('div', null, h('h3', null, `Work folder: the trajectory (${solver.work.length} file${solver.work.length === 1 ? '' : 's'})`),
      solver.work.length ? h('div', { class: 'table-wrap' }, h('table', null,
        h('tbody', null, solver.work.map((file) => h('tr', null,
          h('td', { class: 'mono small' }, file.name), h('td', { class: 'num' }, fmt.bytes(file.size)), h('td', null, viewButton(file.path, file.name)))))))
        : h('p', { class: 'small muted' }, 'The harness left no file in its work folder.')),
    (solver.io || []).length ? h('div', null, h('h3', null, `Harness folder (io/, which the model's commands cannot reach): ${solver.io.length} file${solver.io.length === 1 ? '' : 's'}`),
      h('div', { class: 'table-wrap' }, h('table', null,
        h('tbody', null, solver.io.map((file) => h('tr', null,
          h('td', { class: 'mono small' }, file.name), h('td', { class: 'num' }, fmt.bytes(file.size)), h('td', null, viewButton(file.path, file.name)))))))) : null,
    harnessLog(solver));
}

// One review of the proof. A v2 review's result.json holds the judge's answer as given; the conclusion is the problem's
// verdict.json (after the workflow's verdict rules). A v1 review (and an imported round) holds its category itself.
function reviewView(review, judgeDir) {
  const result = review.result;
  const view = result && result.category ? verdict({ state: 'scored', category: result.category }) : null;
  const folder = judgeDir ? `${judgeDir.replace(/[\\/][^\\/]*$/, '')}/${review.name}` : review.name;
  return h('div', { class: 'card stack' },
    h('div', { class: 'row' }, h('h3', null, review.name),
      view ? [glyph(view), h('strong', null, view.label)] : result ? badge('answered', 'info') : review.interrupted ? badge('interrupted', 'warn') : review.error ? badge('failed', 'bad') : badge('no answer yet', 'warn')),
    review.interrupted ? note('warn', 'This review was stopped before it gave an answer. It is not a failure: Continue goes on with the review of the same proof, without solving again.') : null,
    review.error ? note('bad', h('strong', null, 'Every attempt failed: '), review.error.error || JSON.stringify(review.error)) : null,
    result && !result.category ? h('p', { class: 'small muted' }, 'The judge\'s answer, as it gave it, before the workflow\'s rules (the verdict step); the Verdict tab shows the conclusion.') : null,
    result ? kv([['Verdict', result.verdict], ['Edits', result.edits], ['Bugs', result.bugs || null], ['Attempts', result.attempts],
      ['Model', [result.model, result.effort].filter(Boolean).join(' · ')]]) : null,
    h('div', null, h('h3', null, 'Judge calls'), callButtons(review.attempts, (call) => openCall(callId(folder, call)), 'judge')),
    review.attempts.filter((call) => call.error).map((call) => note('warn', `${call.name}: ${call.error}`)));
}

const EVALUATION_TABS = ['verdict', 'proof', 'problem', 'run', 'judge', 'tokens', 'memory'];

// The categories of a run its limit stopped whose ANSWER.md the judge reviewed (workflow.v3.yaml, the shipped workflow).
const JUDGED_AT_THE_LIMIT = ['LIMIT_PASS', 'LIMIT_PASS_WITH_FIX', 'LIMIT_PARTIAL', 'LIMIT_REJECT'];

// What the Verdict tab says first about such a run. A pass at the limit scores 0 when the workflow file does not count it
// as solved (workflow.v3.yaml: draft_counts: false).
function judgedAtTheLimit(result) {
  const fixed = result.category === 'LIMIT_PASS_WITH_FIX';
  return note('info', h('strong', null, 'Stopped at the limit: '), stoppedAtText(result),
    `. The harness returned no text, so the judge reviewed the ANSWER.md the run left${fixed ? ', fixed it and passed it: both versions are under Proof' : ' (under Proof)'}.`,
    result.category !== 'LIMIT_REJECT' && result.score === 0
      ? ' It scored 0: this workflow file does not count a pass at the limit as solved (workflow.v3.yaml: draft_counts: false).' : '');
}

// The Proof tab: the text the harness returned (solution.md). A run that returned none may have left the file a run_harness
// step's `draft` reads, saved as draft.md: workflow.v3.yaml's ANSWER.md, which the judge reviews when the limit stopped the
// run. The judge's fixed version (judge-fixed-proof.md) is shown whenever it is there.
function proofView(detail) {
  const judged = Boolean(detail.verdict) || (detail.judges || []).length > 0;
  const draft = !detail.solution && detail.draft;
  if (!detail.solution && !draft && !detail.fixed_proof) return note('info', 'No proof was produced for this evaluation.');
  return h('div', { class: 'stack' },
    detail.solution ? document_(detail.solution, { label: 'solution.md, as returned by the harness', name: 'solution.md' }) : null,
    draft ? note('info', h('strong', null, 'The harness returned no text. '), judged
      ? 'The judge reviewed the ANSWER.md the run left, below (draft.md).'
      : 'The ANSWER.md the run left is below (draft.md); it was not judged.') : null,
    draft ? document_(detail.draft, { label: judged ? 'draft.md: the ANSWER.md that was judged' : 'draft.md: the ANSWER.md the run left', name: 'draft.md' }) : null,
    !detail.solution && !draft ? note('info', 'The harness returned no text. The files it left are under Harness run (its work folder).') : null,
    detail.fixed_proof ? h('div', null, h('h3', null, 'The judge\'s fixed proof'),
      document_(detail.fixed_proof, { label: 'judge-fixed-proof.md', name: 'judge-fixed-proof.md' })) : null);
}

// ------------------------------------------------------------------ one run of a program
// The code search evaluates a program, not a harness: an item is one timed run of the round's built program on one instance
// (solver-NNN: result.json, check.json, stdout.txt, stderr.txt, output_head.txt), whose output the checker judges, and for
// the first run of each instance one more run under the profiler (profile-NNN: profile.json and profile.txt, where the CPU
// time went). The item's result.json gives its category, its time as counted and its speedup (scan.py's _program_detail
// brings the rest). Its drawer has no proof, judge, tokens or memory: its tabs are the result, the profile (the time
// breakdown; a run that was not profiled shows the profile of the run of the same instance that was), what each run printed
// and the instance's card.
const PROGRAM_TABS = ['result', 'profile', 'output', 'instance'];
const known = (value) => typeof value === 'number' && Number.isFinite(value);

// What the Result tab says first of a run that is not correct: [kind of note, words].
const PROGRAM_NOTES = {
  WRONG: ['bad', 'The checker rejected the output'],
  LIMIT_EXCEEDED: ['warn', 'Stopped at the time limit'],
  CRASH: ['bad', 'The program crashed'],
  CPU_RULE: ['bad', 'The run used more CPU time than its cores give (the CPU rule)'],
  BUILD_FAILURE: ['bad', 'The round\'s program was not built, so nothing ran'],
};

// The newest timed run of an item (a run that was not profiled), or null.
const timedRun = (program) => [...((program && program.runs) || [])].reverse().find((run) => !run.profiled) || null;

// The checker's verdict ({correct, answer, reason, n, m, reachable, ...}) as rows: what it decided first, then every other
// figure it gives as it gives it.
function checkerRows(verdictOf) {
  const shown = { correct: 'Correct', answer: 'Answer', reason: 'Reason' };
  const rest = Object.entries(verdictOf).filter(([key, value]) => !Object.hasOwn(shown, key) && value !== null && typeof value !== 'object');
  return kv([
    ['Correct', verdictOf.correct === true ? 'yes' : verdictOf.correct === false ? 'no' : null],
    ['Answer', verdictOf.answer === undefined || verdictOf.answer === null ? null : String(verdictOf.answer)],
    ['Reason', verdictOf.reason ? String(verdictOf.reason) : null],
    ...rest.map(([key, value]) => [key, typeof value === 'number' ? fmt.int(value) : String(value)]),
  ]);
}

// The Result tab: the category, the time as counted and as run, the speedup, the CPU time, the peak memory and how the run
// ended, then the checker's verdict. `close` closes the drawer (before its button opens another page).
function programResult(detail, info, close) {
  const result = detail.result || {};
  const program = detail.program || {};
  const timed = timedRun(program);
  const run = (timed && timed.result) || {};
  const category = result.category ? String(result.category) : '';
  const counted = category && category !== 'PASS';
  const problem = program.problem || info.problem_id || 'this instance';
  const said = PROGRAM_NOTES[category];
  const checked = (timed && timed.verdict) || (result.verdict && typeof result.verdict === 'object' ? result.verdict : null);
  const error = result.error || run.error;
  const exit = run.signal !== null && run.signal !== undefined ? `killed by signal ${run.signal}`
    : run.exit_code !== null && run.exit_code !== undefined ? `exit code ${run.exit_code}` : null;
  const cpuSeconds = known(result.cpu_seconds) ? result.cpu_seconds : run.cpu_seconds;
  const wallSeconds = known(result.wall_seconds) ? result.wall_seconds : run.seconds;
  const cpu = known(cpuSeconds) ? `${secondsText(cpuSeconds)}${known(run.user_seconds) ? ` (user ${secondsText(run.user_seconds)}, system ${secondsText(run.sys_seconds)}, of all its processes)` : ''}` : null;
  // Which of its times the workflow scored, when the item's time is one of them (the shipped workflow scores the CPU time).
  const scored = counted || !known(result.seconds) ? '' : result.seconds === cpuSeconds ? ' (its CPU time, as scored)'
    : result.seconds === wallSeconds ? ' (its wall-clock time, as scored)' : '';
  const memory = known(result.max_rss_mb) ? result.max_rss_mb : run.max_rss_mb;
  return h('div', { class: 'stack' },
    !detail.result ? note('info', timed && timed.running ? 'The program is running on this instance.' : 'Not scored yet.') : null,
    said ? note(said[0], h('strong', null, `${said[1]}${error || (category === 'WRONG' && checked && checked.reason) ? ': ' : '.'}`),
      error || (category === 'WRONG' && checked && checked.reason) || '',
      counted ? ` The run counts as taking the time limit (${secondsText(result.seconds)}).` : '',
      category === 'BUILD_FAILURE' && info.round ? h('div', { class: 'row', style: { marginTop: '6px' } }, button({ label: 'The round\'s build', icon: 'harness', small: true,
        tip: `Open round ${info.round}'s program: its files, its build and its build.log.`, onClick: () => { close(); navigate('harnesses', { round: info.round }); } })) : null) : null,
    detail.result ? kv([
      ['Category', category ? `${verdict({ state: 'scored', category }).label} (${category})` : null],
      ['Time', known(result.seconds) ? `${secondsText(result.seconds)}${counted ? ' (counted: the time limit, as the run was not correct)' : scored}` : null],
      // (the base is round 1's mean time unless the workflow sets base_seconds otherwise: matching-search.yaml's is the best
      // of a pool of programs; result.json gives the base itself)
      ['Speedup', known(result.speedup) ? `${speedupText(result.speedup)}: ${known(result.base_seconds)
        ? `the base time on ${problem} (${secondsText(result.base_seconds)}, the workflow's base_seconds)` : `round 1's mean time on ${problem}`} divided by this run's`
        : info.round === 1 ? 'none: round 1\'s times are the base of every later round\'s speedup' : 'none'],
      ['CPU time', cpu],
      ['Wall clock', known(wallSeconds) ? `${secondsText(wallSeconds)} (from its start to the end of its last process)` : null],
      ['Peak memory', known(memory) ? `${fmt.mb(memory)} (max RSS)` : null],
      ['Ended', exit ? `${exit}${run.status ? ` (status ${run.status})` : ''}` : result.status || null],
      ['Cores', Array.isArray(run.cores) && run.cores.length ? `${run.cores.join(', ')}${run.cpus_exceeded ? ' (it used more CPU time than they give)' : ''}` : null],
      ['Output', known(run.output_bytes) ? fmt.bytes(run.output_bytes) : null],
      ['Time limit', known(run.timeout_seconds) && run.timeout_seconds > 0 ? secondsText(run.timeout_seconds) : null],
    ]) : null,
    checked ? h('div', { class: 'stack' }, h('h3', null, 'The checker\'s verdict'), checkerRows(checked),
      h('p', { class: 'tiny muted' }, 'check.json: what the checker printed about the output (it needs no reference answer).'))
      : detail.result ? note('info', 'The output was not checked: only a run that ends with exit code 0 within its time limit is.') : null,
    program.input ? h('p', { class: 'tiny muted mono' }, 'Input: ', program.input) : null);
}

// One table of a profile (profile.json's self, total, lines or paths): the share of the CPU time, its seconds (else its
// samples), what it is and, for a function, where it is. At most `most` rows.
function profileTable(rows, name, most) {
  const where = rows.some((row) => row.where);
  const timed = rows.some((row) => known(row.seconds));
  return h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
    h('thead', null, h('tr', null, h('th', { class: 'num' }, 'Share'), h('th', { class: 'num' }, timed ? 'Time' : 'Samples'), h('th', null, name), where ? h('th', null, 'Where') : null)),
    h('tbody', null, rows.slice(0, most).map((row) => h('tr', null,
      h('td', { class: 'num' }, percentText(row.share)), h('td', { class: 'num' }, timed ? secondsText(row.seconds) : fmt.int(row.samples)),
      h('td', { class: 'mono small' }, String(row.function || row.line || row.path || '')), where ? h('td', { class: 'mono small' }, row.where || '') : null)))));
}

// The Profile tab: where the CPU time of the profiled run went, by function (self time first: where the CPU was), by source
// line and by call path, and profile.txt as the runner wrote it. A run that was not profiled shows the profile of the run of
// the same instance that was (profile_of).
function programProfile(detail, close) {
  const program = detail.program || {};
  const run = program.profile;
  if (!run) {
    return note('info', 'No run of this instance was profiled in this round. The workflow profiles one more run of each instance (after the first of its '
      + 'timed runs, when that one ends with exit code 0).');
  }
  const profile = run.profile || {};
  const folder = String(run.dir || '').replace(/[\\/][^\\/]*$/, '');
  const head = [profile.tool, known(profile.samples) ? plural(profile.samples, 'sample') : '', known(profile.seconds) ? `${secondsText(profile.seconds)} of CPU time` : '']
    .filter(Boolean).join(', ');
  const table = (key, title, most, words) => (Array.isArray(profile[key]) && profile[key].length ? h('details', { open: key === 'self' ? true : null },
    h('summary', null, title), h('p', { class: 'small muted' }, words), profileTable(profile[key], key === 'lines' ? 'Source line' : key === 'paths' ? 'Call path' : 'Function', most)) : null);
  return h('div', { class: 'stack' },
    program.profile_of ? note('info', h('strong', null, 'This run was not profiled. '), `The workflow profiles one more run of each instance; this is the profile of ${program.profile_of} `
      + 'in this round (the same program on the same instance).',
    h('div', { class: 'row', style: { marginTop: '6px' } }, button({ label: `Open ${program.profile_of}`, icon: 'open', small: true, tip: `Open ${program.profile_of} of this round.`,
      onClick: () => { close(); openEvaluation(folder, { tab: 'profile' }); } }))) : null,
    profile.ok === false ? note('warn', h('strong', null, 'The profile could not be read: '), String(profile.error || 'no reason recorded')) : null,
    h('p', { class: 'small' }, h('strong', null, 'Where the CPU time went'), head ? ` (${head})` : '', ', on a profiled run of the program (', h('span', { class: 'mono' }, run.name),
      '): one more run under the profiler, not the timed one.'),
    table('self', 'Self time by function', 25, 'Where the CPU was: the time spent in each function itself (inlined functions apart).'),
    table('total', 'Total time by function', 25, 'Each function with everything it called.'),
    table('lines', 'By source line', 25, 'Self time by source line.'),
    table('paths', 'Call paths', 15, 'The call paths the samples were taken in, from the program\'s entry.'),
    run.profile_text ? h('details', null, h('summary', null, 'profile.txt', ` · ${fmt.bytes(run.profile_text.bytes)}`),
      codeBlock(run.profile_text.text, { label: 'profile.txt', name: 'profile.txt' }),
      h('div', { class: 'row' }, viewButton(run.profile_text.path, 'profile.txt', 'Show the whole of profile.txt.'))) : null,
    h('p', { class: 'tiny muted mono' }, run.dir));
}

// A text a run left (stdout.txt, stderr.txt, output_head.txt): its label, its size, the text, and a button for the whole file.
function runText(entry, label, name, empty) {
  if (!entry) return null;
  return h('div', null,
    h('div', { class: 'row', style: { marginBottom: '4px' } }, h('strong', { class: 'small' }, label), h('span', { class: 'small muted' }, fmt.bytes(entry.bytes)),
      entry.bytes ? viewButton(entry.path, name, `Show ${name}.`) : null),
    entry.text ? codeBlock(entry.text, { label: name, name }) : h('p', { class: 'small muted' }, empty),
    entry.truncated ? h('p', { class: 'tiny muted' }, `Showing the first ${fmt.bytes(entry.text.length)}.`) : null);
}

// The Output tab: every run of the program on this instance (the timed one and the profiled one, each try), with how it ended
// and the ends of what it printed, and the first bytes of its output.
function programOutput(detail) {
  const runs = (detail.program || {}).runs || [];
  if (!runs.length) return note('info', 'The program has not been run on this instance yet.');
  return h('div', { class: 'stack' }, [...runs].reverse().map((run) => {
    const result = run.result || {};
    const status = run.running ? badge('running', 'accent live') : run.result ? badge(result.status || 'ended', result.status === 'ok' ? 'good' : 'bad') : badge('no result: running, or cut off', 'warn');
    return h('div', { class: 'card stack' },
      h('div', { class: 'row' }, h('h3', null, run.name), status, run.profiled ? badge('profiled', 'info') : badge('timed', ''),
        known(result.cpu_seconds) ? h('span', { class: 'small muted' }, `CPU ${secondsText(result.cpu_seconds)}`) : null,
        known(result.seconds) ? h('span', { class: 'small muted' }, `wall clock ${secondsText(result.seconds)}`) : null,
        known(result.max_rss_mb) ? h('span', { class: 'small muted' }, `peak ${fmt.mb(result.max_rss_mb)}`) : null),
      result.error ? note('bad', result.error) : null,
      runText(run.stdout, 'What it printed (stdout.txt, its end)', 'stdout.txt', 'It printed nothing on stdout.'),
      runText(run.stderr, 'Its errors (stderr.txt, their end)', 'stderr.txt', 'It printed nothing on stderr.'),
      runText(run.output_head, 'The start of its output (output_head.txt)', 'output_head.txt', 'Its output was empty.'),
      h('p', { class: 'tiny muted mono' }, run.dir));
  }));
}

// A program's run in the evaluation drawer (detail.kind === 'program'): see above.
function programEvaluation(detail, panel, body, options) {
  const info = detail.evaluation || {};
  const program = detail.program || {};
  const result = detail.result;
  panel.dialog.querySelector('h2').textContent = `Round ${info.round}: ${info.problem_id || ''}`;
  const view = result && result.category ? verdict({ state: 'scored', category: result.category }) : null;
  const timed = timedRun(program);
  let tab = PROGRAM_TABS.includes(options.tab) ? options.tab : 'result';
  const content = h('div');
  const tabBox = h('div');
  const close = () => panel.close();
  const paint = () => {
    replace(tabBox, tabs([
      { id: 'result', label: 'Result', tip: 'Its category, its time and speedup, its CPU time and memory, and the checker\'s verdict.' },
      { id: 'profile', label: 'Profile', tip: 'Where the CPU time went: by function, by source line and by call path (a profiled run of the program on this instance).' },
      { id: 'output', label: 'Output', count: (program.runs || []).length, tip: 'Every run of the program on this instance: how it ended, what it printed and the start of its output.' },
      { id: 'instance', label: 'Instance', tip: 'The instance\'s card in the instance folder: what it is and how it was made.' },
    ], tab, (next) => { tab = next; draw(); }));
    if (tab === 'profile') replace(content, programProfile(detail, close));
    else if (tab === 'output') replace(content, programOutput(detail));
    else if (tab === 'instance') {
      replace(content, h('div', { class: 'stack' },
        program.card ? document_(program.card.text, { label: `${program.problem}.md`, name: `${program.problem}.md` })
          : note('info', `The problems folder has no card for ${program.problem || 'this instance'} (${program.problem || 'its id'}.md).`),
        program.input ? h('p', { class: 'tiny muted mono' }, 'Input: ', program.input) : null));
    } else replace(content, programResult(detail, info, close));
  };
  const draw = () => preserve(body, paint);
  const run = (timed && timed.result) || {};
  const counted = result && result.category && result.category !== 'PASS';
  const spent = result ? [known(result.seconds) ? `time ${secondsText(result.seconds)}${counted ? ' (counted at the time limit)' : ''}` : '',
    known(result.speedup) ? `${speedupText(result.speedup)} speedup` : info.round === 1 ? 'round 1: the speedups\' base' : '',
    known(result.wall_seconds) ? `wall clock ${secondsText(result.wall_seconds)}` : known(run.seconds) ? `wall clock ${secondsText(run.seconds)}` : '',
    known(result.max_rss_mb) ? `peak memory ${fmt.mb(result.max_rss_mb)}` : ''].filter(Boolean).join(' · ') : '';
  replace(body,
    h('div', { class: 'row' },
      view ? [glyph(view), h('strong', null, view.label)] : timed && timed.running ? badge('running', 'accent live') : badge('not scored yet', 'warn'),
      info.round ? badge('round ' + info.round) : null, program.problem && program.problem !== info.problem_id ? badge(program.problem, 'info') : null),
    spent ? h('p', { class: 'small' }, spent) : null,
    h('p', { class: 'tiny muted mono' }, detail.dir),
    tabBox, content);
  draw();
  return panel.closed;
}

// One problem of one round in full; options.tab: the tab it opens on (verdict by default; a program's run: result).
export async function openEvaluation(dir, options = {}) {
  const body = h('div', { class: 'stack' }, spinner('Loading the evaluation'));
  const panel = openDialog({ title: 'Evaluation', drawer: true, body });
  let detail;
  try {
    detail = await get('/api/evaluation', { config: configPath(), dir });
  } catch (error) {
    replace(body, note('bad', error.message));
    return panel.closed;
  }
  if (detail.kind === 'program') return programEvaluation(detail, panel, body, options);
  const info = detail.evaluation || {};
  const result = detail.result;
  const judged = detail.verdict || {};
  panel.dialog.querySelector('h2').textContent = info.round ? `Round ${info.round}: ${info.problem_id || ''}` : `${info.harness || ''} on ${info.problem_id || ''}`;
  const view = result ? verdict({ state: 'scored', category: result.category, score: result.score }) : null;
  const models = {};
  for (const [name, entry] of Object.entries((result && result.usage) || {})) models[name] = entry;
  let tab = EVALUATION_TABS.includes(options.tab) ? options.tab : 'verdict';
  let tokenTab = null;  // the Tokens tab's view, which reads its figures again while the run is live
  panel.closed.then(() => { if (tokenTab) tokenTab.stop(); });
  const content = h('div');
  const tabBox = h('div');
  const paint = () => {
    replace(tabBox, tabs([
      { id: 'verdict', label: 'Verdict', tip: 'What the judge decided and the bugs it reported (verdict.json), as the proposer reads them.' },
      { id: 'proof', label: 'Proof', count: detail.fixed_proof ? 2 : undefined,
        tip: 'The proof the harness returned (or the ANSWER.md a run stopped at its limit left, when the workflow judges it), and the judge\'s fixed version when it fixed it.' },
      { id: 'problem', label: 'Problem', tip: 'The problem statement given to the harness and to the judge.' },
      { id: 'run', label: 'Harness run', count: detail.solvers.length, tip: 'Every run of the harness on this problem: its base model calls, its log and the files it left (the trajectory).' },
      { id: 'judge', label: 'Judge', count: detail.judges.length, tip: 'Every review of the proof: the judge\'s calls and what each returned.' },
      { id: 'tokens', label: 'Tokens', tip: 'The tokens of this problem in this round, by role and over time, and every call with its tokens.' },
      { id: 'memory', label: 'Memory', tip: 'The memory (RAM) of each harness run: its peak, its samples by role and who held the memory at the peak.' },
    ], tab, (next) => { tab = next; draw(); }));
    if (tab !== 'tokens' && tokenTab) {
      tokenTab.stop();  // Not shown: it reads nothing until the tab is chosen again.
      tokenTab = null;
    }
    if (tab === 'tokens') {
      tokenTab = tokenTab || tokenPanel({ round: info.round, dir: detail.dir }, { empty: 'No model call of this evaluation is recorded yet.' });
      replace(content, h('div', { class: 'stack' },
        h('p', { class: 'small muted' }, 'This problem in this round: every harness run\'s base model calls and every review\'s judge calls, counted as the Overview counts the whole run.'),
        tokenTab.element));
    } else if (tab === 'verdict') {
      replace(content, h('div', { class: 'stack' },
        result && result.category === 'HARNESS_FAILURE'
          ? note('bad', h('strong', null, 'The harness did not return a proof: '), result.error || 'no error text recorded', '. It scored 0 without a judge call.') : null,
        result && result.category === 'LIMIT_EXCEEDED'
          ? note('warn', h('strong', null, 'Stopped at the limit, with no output: '), stoppedAtText(result),
            '. It scored 0 without a judge call, and nothing it had produced was used.') : null,
        result && JUDGED_AT_THE_LIMIT.includes(result.category) ? judgedAtTheLimit(result) : null,
        result && result.category === 'PASS_WITH_FIX'
          ? note('info', h('strong', null, 'The judge fixed the proof and passed it. '), 'Both versions are under Proof.') : null,
        detail.verdict ? h('div', { class: 'stack' },
          kv([['Category', judged.category], ['Verdict', judged.verdict], ['Edits', judged.edits],
            ['Score', judged.score === undefined || judged.score === null ? null : fmt.figure('score', judged.score)]]),
          judged.bugs ? h('div', null, h('h3', null, 'Bugs the judge reported'), h('p', { style: { whiteSpace: 'pre-wrap' } }, judged.bugs))
            : h('p', { class: 'small muted' }, 'The judge reported no bug.'),
          h('p', { class: 'tiny muted' }, 'This is verdict.json: the judge\'s answer after the workflow\'s verdict rules, saved in the problem\'s folder where the proposer reads it.'))
          : result ? null : note('info', 'Not judged yet.'),
        detail.judge_hidden ? note('info', h('strong', null, 'The judge\'s own records are not shown. '),
          `They are in ${detail.judge_hidden}, in a run folder this workflow file does not name.`) : null));
    } else if (tab === 'proof') {
      replace(content, proofView(detail));
    } else if (tab === 'problem') {
      replace(content, document_(detail.problem, { label: 'problem.md', name: 'problem.md' }));
    } else if (tab === 'run') {
      replace(content, h('div', { class: 'stack' },
        detail.solvers.length ? triesView(detail.solvers, detail.dir) : note('info', 'The harness has not been run on this problem yet.'),
        button({ label: 'Show all calls of this evaluation in the ledger', icon: 'ledger',
          tip: 'Open the LLM ledger filtered to this problem and the round it was evaluated in.',
          onClick: () => { panel.close(); navigate('ledger', { round: info.round, problem: info.problem_id }); } })));
    } else if (tab === 'memory') {
      const runs = detail.solvers.filter((solver) => solver.memory);
      replace(content, h('div', { class: 'stack' },
        h('p', { class: 'small muted' }, 'Resident memory (RSS) of the harness run\'s processes, sampled every 10 s: the harness program, its sandbox, the base model CLIs of its calls and what they started. '
          + 'Shared pages count once per process, so the sum is an upper bound.'),
        runs.length ? runs.map((solver) => h('div', { class: 'card stack' }, h('h3', null, solver.name),
          solver.memory_late ? note('warn', `Sampling began ${fmt.seconds(solver.memory_late)} after this harness run started (the memory monitor was started later): its peak may be higher than shown.`) : null,
          episodeMemory(solver.memory)))
          : note('info', 'No memory sample is recorded for this evaluation (it ran before memory was measured, or nothing sampled it).')));
    } else {
      replace(content, h('div', { class: 'stack' },
        detail.judge_hidden ? note('info', `The judge's records are in ${detail.judge_hidden}, in a run folder this workflow file does not name, so they are not shown.`) : null,
        detail.judges.length ? detail.judges.map((review) => reviewView(review, detail.judge_dir))
          : result && result.category === 'HARNESS_FAILURE' ? note('info', 'A harness that returns no proof is not judged.')
            : result && result.category === 'DISCARDED' ? note('info', 'A discarded run that returned no answer is not judged.')
            : result && result.category === 'LIMIT_EXCEEDED' ? note('info', 'A problem stopped at a limit with no text to judge is not judged.')
            : detail.judge_hidden ? null : note('info', 'The proof has not been judged yet.'),
        detail.judge_dir ? h('p', { class: 'tiny muted mono' }, 'Judge records: ', detail.judge_dir) : null));
    }
  };
  const draw = () => preserve(body, paint);
  const tokens = detail.tokens;
  const spent = result ? [tokens ? `${fmt.compact(tokens.weighted)} weighted tokens (${fmt.compact(tokens.total)} tokens)` : 'no token figures', fmt.seconds(result.seconds),
    detail.memory_peak_mb !== null && detail.memory_peak_mb !== undefined ? `peak memory ${fmt.mb(detail.memory_peak_mb)}` : null,
    `${fmt.int(result.calls)} base model call${result.calls === 1 ? '' : 's'}`]
    .filter(Boolean).concat(modelCalls(models) ? [`(${modelCalls(models)})`] : []).join(' · ') : '';
  replace(body,
    h('div', { class: 'row' },
      view ? [glyph(view), h('strong', null, view.label), result.score !== undefined && result.score !== null ? badge('score ' + fmt.figure('score', result.score)) : null] : badge('not scored yet', 'warn'),
      info.round ? badge('round ' + info.round) : null),
    spent ? h('p', { class: 'small', tip: tokens ? tokenTip(tokens) : null }, spent) : null,
    h('p', { class: 'tiny muted mono' }, detail.dir),
    tabBox, content);
  draw();
  return panel.closed;
}

// The sampler's role keys in the page's words: the CLI process of a base model is recorded under the key "student".
const processRole = (role) => (role === 'student' ? 'base model' : role);

// One harness run's memory by role over time and who held it at its peak (resources.jsonl / resources.json).
export function episodeMemory(data) {
  if (!data) return h('p', { class: 'small muted' }, 'Reading…');
  if (data.error) return note('bad', data.error);
  const summary = data.summary || {};
  const roles = (data.roles || []).map((key) => MEMORY_ROLES.find((role) => role.key === key) || { key, label: key, color: 'var(--axis)' });
  return h('div', { class: 'stack' },
    h('p', { class: 'small' }, h('strong', null, `Peak ${fmt.mb(summary.peak_mb)}`), summary.peak_at ? ` at ${fmt.time(summary.peak_at)}` : '',
      `, average ${fmt.mb(summary.average_mb)} over ${plural(summary.samples || 0, 'sample')}`, data.ended ? '.' : ' so far (still running).'),
    (data.series || []).length > 1
      ? timeChart({ title: 'Memory by role', subtitle: 'Stacked: the parts add up to the harness run\'s total.', series: roles, points: data.series, format: fmt.mb, stacked: true })
      : null,
    (summary.peak_top || []).length ? h('div', { class: 'stack' }, h('h3', null, 'Who holds the memory at the peak'),
      h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
        h('thead', null, h('tr', null, h('th', null, 'Process'), h('th', null, 'Role'), h('th', { class: 'num' }, 'PID'), h('th', { class: 'num' }, 'Memory'))),
        h('tbody', null, summary.peak_top.map((item) => h('tr', null, h('td', { class: 'mono small' }, item.name), h('td', null, processRole(item.role)),
          h('td', { class: 'num' }, item.pid === null || item.pid === undefined ? '-' : String(item.pid)), h('td', { class: 'num' }, fmt.mb(item.mb)))))))) : null);
}
