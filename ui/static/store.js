// Shared state and the actions more than one page needs (start, resume, stop, demo).

import { get, post } from './api.js';
import { h, toast, reportError, confirmAction, openDialog, note, fmt, replace } from './ui.js';

export const store = {
  boot: null,     // /api/bootstrap
  context: null,  // the selected workflow file: text, form values, resolved paths
  plan: null,     // what run.py says about that file: problems, batches, preflight, resume check
  run: null,      // /api/state: job, run progress, live flag
  stale: null,    // { status, message, since } while /api/state fails: `run` is then the last answer, not the present
  doctor: null,   // interpreters and tools
  route: { name: 'overview', params: {} },
};

const listeners = new Set();

export function subscribe(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

export function emit(topic) {
  for (const listener of [...listeners]) {
    try {
      listener(topic);
    } catch (error) {
      console.error(error);
    }
  }
}

// The Settings page registers how to tell whether it holds unsaved edits and how to save them
// ({ dirty(): boolean, save(): Promise<boolean> }), so that actions which read the file on disk
// (Start, Resume, Check setup) can ask first instead of silently using the saved values.
let unsaved = null;

export function onUnsaved(provider) {
  unsaved = provider;
}

export function unsavedEdits() {
  return unsaved && unsaved.dirty() ? unsaved : null;
}

// True when this role of the selected workflow is an offline stand-in program (no provider, no bill).
// Flags of the selected file as the server read them last. /api/state carries them on every poll, so an
// edit made on disk after the file was selected (an editor, git, another tab, the Judge file tab) is
// followed; the context, read when the file was selected, is the fallback.
export function fileFact(name) {
  const polled = store.run && store.run[name];
  if (polled && typeof polled === 'object') return polled;
  const known = store.context && store.context[name];
  return known && typeof known === 'object' ? known : {};
}

export function standIn(role) {
  return Boolean(fileFact('stand_ins')[role]);
}

export function configPath() {
  return store.context ? store.context.path : null;
}

export function navigate(name, params) {
  const query = new URLSearchParams(params || {}).toString();
  location.hash = '#/' + name + (query ? '?' + query : '');
}

export async function selectConfig(path) {
  store.context = await get('/api/config', { path, pick: '1' });
  store.plan = null;
  store.run = null;
  store.stale = null;
  emit('config');
  await refreshState();
  refreshPlan().catch(() => {});
}

export async function reloadConfigs() {
  const data = await get('/api/configs');
  store.boot.configs = data.configs;
  emit('configs');
}

export async function refreshState() {
  if (!configPath()) return null;
  const requested = configPath();
  let data;
  try {
    data = await get('/api/state', { config: requested });
  } catch (error) {
    if (requested === configPath()) {
      // Keep the last answer on screen, but say that it is no longer being updated and why.
      store.stale = { status: error.status || 0, message: error.message || String(error), since: store.stale ? store.stale.since : Date.now() };
      emit('stale');
    }
    throw error;
  }
  if (requested !== configPath()) return null;  // The selection changed while this was in flight.
  store.stale = null;
  store.run = data;
  emit('state');
  return data;
}

// What run.py says about the selected file. Loading and validating it runs nothing the file names.
// The preflight does (it looks up the two CLIs and starts the judge's Python), so it is asked for only
// by what the user pressed: Start, Resume and Check setup. Without it plan.preflight.ok is null,
// which means "not checked yet", not a failure. Resolves to the answer to this very request.
let planRequest = 0;
export async function refreshPlan(fresh, preflight) {
  if (!configPath()) return null;
  const mine = (planRequest += 1);
  const requested = configPath();
  let plan = null;
  store.planning = true;
  emit('plan');
  try {
    plan = await get('/api/plan', { path: requested, fresh: fresh ? '1' : '', preflight: preflight ? '1' : '' });
    if (mine === planRequest && requested === configPath()) store.plan = plan;
  } finally {
    if (mine === planRequest) store.planning = false;
    emit('plan');
  }
  return plan;
}

export async function refreshDoctor(fresh) {
  store.doctor = await get('/api/doctor', { fresh: fresh ? '1' : '' });
  emit('doctor');
  return store.doctor;
}

// What to do about a request the provider refused, from its own words (runtime gives up on those at once).
export function refusalAdvice(words) {
  const text = String(words || '');
  if (/does not support this model|claude update/i.test(text)) {
    return 'The installed Claude Code is too old for this model: update Claude Code with `claude update` (System lists the installed version), then continue the run.';
  }
  if (/not supported when using Codex with a ChatGPT account/i.test(text)) {
    return 'Choose another model in Settings for this role. ~/.codex/models_cache.json lists the models the Codex CLI knows, which can include ones this account cannot use.';
  }
  return 'Change what it names in Settings (often the model), or update the CLI, then continue the run. The same request would be refused again, so it was not retried.';
}

// The notes a call's detail shows about a refusal by the provider and about retries (see ledger.retries).
export function callNotes(record) {
  return [
    record.refused ? note('bad', h('strong', null, 'The provider refused the request: '), record.refused, h('div', { style: { marginTop: '4px' } }, refusalAdvice(record.refused))) : null,
    record.status === 'retried' ? note('info', 'This attempt failed and runtime tried the same request again in a later call of this harness run (up to 6 more times, 1 to 30 minutes apart). '
      + 'The harness saw one llm() call; when a later attempt succeeded this is no failure of the run. Its tokens still count.') : null,
    record.status === 'retrying' ? note('warn', 'This attempt failed; runtime waits to try the same request again (after 1 to 30 minutes) in a new call of this harness run.') : null,
  ];
}

export function isLive() {
  return Boolean(store.run && store.run.live);
}

export function searchJob() {
  const job = store.run && store.run.job;
  return job && (job.status === 'running' || job.status === 'stopping') ? job : null;
}

// What the run has configured, read from the run's own saved settings when it has started. Those hold the
// settings that must not change between rounds; the proposer, search.iterations and search.evaluation_workers
// may change: while no search runs they are the workflow file's (plan.config), which the next Continue uses.
export function effectiveSettings() {
  const run = store.run && store.run.run;
  const plan = store.plan && store.plan.ok && store.plan.config ? store.plan.config : null;
  if (run && run.config) {
    if (isLive() || !plan || !plan.search) return { values: run.config, saved: true };
    const search = { ...(run.config.search || {}) };
    for (const key of ['iterations', 'evaluation_workers']) {
      if (plan.search[key] !== undefined) search[key] = plan.search[key];
    }
    return { values: { ...run.config, proposer: plan.proposer || run.config.proposer, search }, saved: true };
  }
  if (store.plan && store.plan.ok && store.plan.config) return { values: store.plan.config, saved: false };
  const form = store.context ? store.context.form : null;
  return { values: form, saved: false };
}

// ------------------------------------------------------------------ who is called, and who pays
const ROLES = ['proposer', 'target', 'judge'];
const ROLE_NAMES = { proposer: 'proposer', target: 'student', judge: 'judge' };
const ROUTES = {
  codex: { route: 'Codex CLI to OpenAI', account: 'the account the Codex CLI is signed in to' },
  claude: { route: 'Claude Code to Anthropic', account: 'the account Claude Code is signed in to' },
  openai: { route: 'OpenAI API', account: 'the account that owns the key in OPENAI_API_KEY' },
  none: { route: 'local stand-in, no provider', account: '' },
};

// Where one role's calls go and which account they bill. Each role is answered on its own: a workflow
// may put a stand-in next to a real model, and then only the stand-in is free.
function routeInfo(role, values) {
  if (standIn(role)) return ROUTES.none;
  if (role === 'proposer') return (values.proposer || {}).backend === 'claude' ? ROUTES.claude : ROUTES.codex;
  if (role === 'target') return (values.target || {}).backend === 'codex' ? ROUTES.codex : ROUTES.claude;
  return (values.judge || {}).backend === 'openai' ? ROUTES.openai : ROUTES.codex;
}

export function routeOf(role, settings) {
  return routeInfo(role, settings || {}).route;
}

// True only when the proposer, the student and the judge are all stand-ins: nothing can be billed.
export function offlineDemo() {
  return ROLES.every(standIn);
}

const listed = (names) => (names.length < 2 ? names.join('') : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1]);

// Which roles reach a provider and which account each one bills, and which are stand-ins. `text` is the
// sentence the banner and the confirmation dialogs print, so they cannot disagree with the Goal card.
export function billing(values, roles = ROLES) {
  const routes = new Map();
  const paid = [];
  const free = [];
  for (const role of roles) {
    const info = routeInfo(role, values || {});
    if (!info.account) {
      free.push(role);
      continue;
    }
    paid.push(role);
    if (!routes.has(info.route)) routes.set(info.route, { account: info.account, names: [] });
    routes.get(info.route).names.push('the ' + ROLE_NAMES[role]);
  }
  const sentences = [];
  if (paid.length) {
    const parts = [...routes].map(([route, entry]) => `${listed(entry.names)} ${entry.names.length === 1 ? 'goes' : 'go'} through ${route} (billed to ${entry.account})`);
    sentences.push(parts.join('; ').replace(/^t/, 'T') + '.');
  }
  if (free.length && paid.length) {
    const names = listed(free.map((role) => 'the ' + ROLE_NAMES[role])).replace(/^t/, 'T');
    sentences.push(free.length === 1 ? `${names} is a local stand-in and is not billed.` : `${names} are local stand-ins and are not billed.`);
  }
  return { paid, free, text: sentences.join(' ') };
}

const count = (number, word) => `${number} ${word}${number === 1 ? '' : 's'}`;

// What a run still has to do up to round `last` (the last round before a pause, or the last round), read from
// the run's files: the rounds without a result, a proposer call only where a round has no harness yet and is not
// the seed round, and the evaluations without a score (a harness run only where no proof is saved yet). Rounds
// that have not started count at their full size: `size` problems for the challenger, and the same again for the
// incumbent from round 2 on when it is evaluated again (reevaluate_incumbent). `run` is null for a new run.
function remaining(run, last, size, reevaluate, seeded) {
  const left = { rounds: 0, proposals: 0, harness: 0, judge: 0 };
  const rounds = (run && run.rounds) || [];
  for (let iteration = 1; iteration <= last; iteration += 1) {
    const entry = rounds[iteration - 1] || { iteration };
    if (entry.result) continue;
    left.rounds += 1;
    const seedRound = iteration === 1 && (entry.seeded || seeded);
    if (!entry.has_source && !seedRound) left.proposals += 1;
    const cells = entry.cells ? [...entry.cells.challenger, ...entry.cells.incumbent] : [];
    if (cells.length) {
      for (const cell of cells) {
        if (cell.state === 'scored') continue;
        left.judge += 1;
        if (cell.state !== 'judging' && cell.state !== 'judge_error') left.harness += 1;
      }
    } else {
      const problems = (entry.batch && entry.batch.length) || size;
      const sides = iteration > 1 && reevaluate ? 2 : 1;
      left.harness += problems * sides;
      left.judge += problems * sides;
    }
  }
  return left;
}

// The planned model calls up to round `last`, for the Start and Continue dialogs. `values` is run.py's view of
// the workflow file (plan.config), which a Continue uses for what may change between rounds.
function costLines(values, resume, last) {
  const search = values.search || {};
  const limits = values.limits || {};
  const proposer = values.proposer || {};
  const judge = values.judge || {};
  const plan = store.plan;
  const total = Number(search.iterations) || 0;
  const size = Number((values.benchmark || {}).batch_size) || (plan && plan.problems ? plan.problems.count : 0) || 0;
  const run = resume && store.run && store.run.run && store.run.run.exists ? store.run.run : null;
  const reevaluate = search.reevaluate_incumbent === true;
  // ui/seed_proposer.py in front of the proposer command also copies a harness in round 1 instead of a proposal.
  const command = proposer.command;
  const wrapper = Array.isArray(command) && command.some((part) => /(^|[\\/])seed_proposer\.py$/.test(String(part)));
  const left = remaining(run, last, size, reevaluate, Boolean(search.seed_harness) || wrapper);
  const seedPending = (Boolean(search.seed_harness) || wrapper) && last >= 1 && !(run && run.rounds && run.rounds[0] && run.rounds[0].has_source);
  const students = ['target', 'target2'].map((role) => values[role]).filter((entry) => entry && String(entry.model || '').trim());
  const names = students.map((entry) => `${entry.model}, effort ${entry.effort}`).join(' and ');
  const list = h('ul', { style: { margin: '0', paddingLeft: '1.2em' } },
    h('li', null, h('strong', null, last < total ? `${count(left.rounds, 'round')} now, up to round ${last} of ${total}, then a pause. ` : `${count(left.rounds, 'round')}${resume ? ' left' : ''}, up to round ${total}. `),
      resume ? 'The counts below are what those rounds can still need; finished work is not repeated.' : 'The counts below are the most those rounds can need.'),
    h('li', null, h('strong', null, `Up to ${count(left.proposals, 'proposer call')}`), ` (${proposer.model}, effort ${proposer.effort}${proposer.ultracode ? ', ultracode' : ''}) through ${routeOf('proposer', values)}: `
      + 'one for each round that has no harness yet. '
      + (seedPending ? 'Round 1 is not among them: it copies the seed harness and calls no model. ' : '')
      + 'Each is a long agent session that reads the whole memory folder.'
      + (proposer.ultracode ? ' Ultracode lets it start sub-agents, which can multiply the cost and time of every proposal.' : '')),
    h('li', null, h('strong', null, `Up to ${count(left.harness, 'harness run')}`), ` on the student${students.length > 1 ? 's' : ''} (${names || 'not set'}) through ${routeOf('target', values)}: `
      + (resume ? 'one for each evaluation that has no saved proof yet. '
        : `${count(size, 'problem')} per round for the challenger${reevaluate ? ', and the same again for the incumbent from round 2 on' : '; the incumbent\'s earlier results are reused'}. `)
      + (Number(limits.max_calls) ? `A harness may make at most ${limits.max_calls} student calls per problem. ` : 'A harness may make any number of student calls per problem (no cap is set). ')
      + 'A failed student call is tried again up to 6 times, 1 to 30 minutes apart, unless the provider refused the request; those attempts are billed too and do not count against the cap.'),
    h('li', null, h('strong', null, `Up to ${count(left.judge, 'judge run')}`), ` (${judge.model}, effort ${judge.effort}) through ${routeOf('judge', values)}: `
      + 'one critic call per proof, asked once more when its answer is unusable.'),
    h('li', null, `${search.evaluation_workers || 1} evaluation${Number(search.evaluation_workers) > 1 ? 's' : ''} at a time. `
      + `Timeouts: proposer ${Number(proposer.timeout_seconds) ? fmt.seconds(proposer.timeout_seconds) : 'none'}, `
      + `student call ${Number((values.target || {}).timeout_seconds) ? fmt.seconds(values.target.timeout_seconds) : 'none'}, `
      + `whole problem ${Number(limits.problem_timeout_seconds) ? fmt.seconds(limits.problem_timeout_seconds) : 'none'}.`),
  );
  return [
    offlineDemo()
      ? note('info', h('strong', null, 'Offline demo. '), 'Every model call is replaced by a local stand-in program. Nothing is sent to a provider and nothing is billed.')
      : note('warn', h('strong', null, 'This makes paid model calls '), 'and can run for hours. ', billing(values).text, ' There is no spending cap other than the limits below.'),
    list,
  ];
}

// Start, Resume and Check setup read the files on disk. When the Settings page holds edits that are not
// saved yet, say so and let the user decide. Resolves to false when the action is called off.
async function settleUnsaved(action) {
  const edits = store.route.name === 'settings' ? unsavedEdits() : null;
  if (!edits) return true;
  const choice = await openDialog({
    title: 'The settings have unsaved changes',
    body: h('div', { class: 'stack' },
      note('warn', h('strong', null, `${action} reads the files on disk, `), 'not what is typed on this page. The changes you made here (workflow settings or prompt files) are not saved yet.'),
      h('p', null, 'Save them first to use what you see, or continue with the files as they were last saved; the edits then stay on this page, unsaved.')),
    actions: [
      { label: 'Cancel', tip: 'Close this dialog without doing anything.', value: null },
      { label: 'Use the saved files', tip: 'Continue with the files as they are on disk. The unsaved edits are not used.', value: 'disk' },
      { label: 'Save and continue', kind: 'primary', icon: 'save', tip: 'Write the edits to disk first, then continue with what was saved.', value: 'save' },
    ],
  }).closed;
  if (choice === 'save') return Boolean(await edits.save());
  return choice === 'disk';
}

let asking = false;   // One question at a time: a second press while run.py still checks the file does nothing.

// Start (resume false) or Continue (resume true: `run.py search --resume`, the Resume of a stopped or paused run).
export async function startSearch(resume) {
  if (!store.context || asking) return;
  asking = true;
  try {
    await confirmStart(resume);
  } finally {
    asking = false;
  }
}

// What may change between the rounds of one run, and what keeps a run from continuing (run.py's resume check).
export const BETWEEN_ROUNDS = 'Between rounds you may change the proposer\'s settings and prompts (prompts/proposer.md, prompts/research.md), '
  + 'the reference answers, the number of rounds and how many problems are evaluated at once. Continuing is refused after a change to '
  + 'the problems, the judge (its settings or judge/ files), the students, the limits, the seed harness, the selection settings or the program files '
  + 'that run the search (run.py, runtime.py, storage.py).';

// The "Pause after round" field of the Start and Continue dialogs: '' when left empty, else what was typed.
function pauseField(total, done, onInput) {
  const input = h('input', { type: 'number', min: String(done + 1), max: String(Math.max(total, done + 1)), step: '1', id: 'pauseAfter',
    placeholder: 'run to the end', style: { maxWidth: '12em' }, oninput: onInput });
  return {
    input,
    element: h('div', { class: 'field' }, h('label', { for: 'pauseAfter' }, 'Pause after round (optional)'), input,
      h('div', { class: 'field-help' }, `Leave empty to run ${done ? 'on ' : ''}to round ${total}. A number stops the run once that round is complete `
        + `(${done ? '' : '1 is the seed round, before the first proposer call; '}run.py search --stop-after N), and Continue goes on from there later.`)),
    // null (empty), NaN (not a whole number from 1 up) or the round.
    value() {
      const raw = input.value.trim();
      if (!raw) return null;
      const round = Number(raw);
      return Number.isInteger(round) && round >= 1 ? round : NaN;
    },
  };
}

async function confirmStart(resume) {
  if (!(await settleUnsaved(resume ? 'Continue' : 'Start search'))) return;
  const path = configPath();
  const plan = await refreshPlan(true, true).catch((error) => ({ ok: false, error: error.message }));
  // The dialog states who is billed and how many calls a run makes: read those from the files as they are now.
  await refreshState().catch(() => {});
  if (path !== configPath()) return;  // Another file was selected while run.py was checking this one.
  if (!plan || !plan.ok) {
    await openDialog({ title: 'This workflow file cannot run yet', body: note('bad', (plan && plan.error) || 'The runner could not load it.'),
      actions: [{ label: 'Close', tip: 'Close this dialog.', value: null }] }).closed;
    return;
  }
  const problems = [];
  if (plan.problems_error) problems.push(plan.problems_error);
  // run.py's preflight repeats the missing-benchmark message; one line is enough.
  const preflight = plan.preflight || {};
  if (preflight.ok === false && !(plan.problems_error && /benchmark\.path/.test(preflight.error || ''))) problems.push(preflight.error || 'The preflight check failed.');
  const check = plan.resume || {};
  // Only the runner code changed: run.py continues with --accept-runner-changes, which the user confirms first.
  const acceptRunner = Boolean(resume && check.run_exists && check.can_resume === false && check.runner_only);
  if (resume && check.run_exists && check.can_resume === false && !acceptRunner) {
    problems.push('This run cannot be continued because something it depends on changed: ' + (check.differences || []).slice(0, 8).join('; ')
      + '. ' + BETWEEN_ROUNDS);
  }
  if (resume && !check.run_exists) problems.push('There is no run in this run folder yet. Use Start search instead.');
  if (!resume && !check.run_dir_empty) {
    problems.push(check.run_exists
      ? 'The run folder already holds a run. Use Continue to go on with it, or set a new run folder in Settings.'
      : 'The run folder is not empty. Choose a new or empty run folder in Settings.');
  }
  if (problems.length) {
    await openDialog({
      title: resume ? 'Cannot continue yet' : 'Cannot start yet',
      body: h('div', { class: 'stack' }, problems.map((text) => note('bad', text))),
      actions: [{ label: 'Close', tip: 'Close this dialog.', value: null }],
    }).closed;
    return;
  }
  if (acceptRunner) {
    const accepted = await confirmAction({
      title: 'The runner code changed since this run started',
      lines: [
        note('warn', h('strong', null, 'Earlier rounds were evaluated with the old code. '),
          'The program files that run the search (run.py, runtime.py or storage.py) differ from the versions this run started with. Continuing anyway '
          + 'notes the change in the run\'s records and evaluates the next rounds with the new code; finished rounds stay as the old code produced them.'),
        h('ul', { style: { margin: '0', paddingLeft: '1.2em' } }, (check.differences || []).slice(0, 12).map((line) => h('li', { class: 'small' }, line))),
        'If the change was not meant, cancel and undo it instead.',
      ],
      confirm: 'Accept the new runner code',
      tip: 'Go on to the Continue dialog; the run is then continued with `run.py search --resume --accept-runner-changes`.',
    });
    if (!accepted || path !== configPath()) return;
  }
  const values = plan.config;
  const total = Number(values.search.iterations) || 0;
  const run = resume && store.run && store.run.run && store.run.run.exists ? store.run.run : null;
  const done = run ? run.completed_rounds || 0 : 0;
  // A pause asked for earlier (run.json stop_after) that a Continue without a number of its own still honours.
  // One already reached (the run stopped before it could pause there) would stop the run again at once.
  const recorded = resume && Number.isInteger(check.stop_after) && check.stop_after < total ? check.stop_after : null;
  const reached = Boolean(recorded && recorded <= done);
  const paused = resume ? (check.paused || (run && run.paused)) : null;
  const costs = h('div', { class: 'stack' });
  const said = h('div');
  let cancel = null;
  const field = pauseField(total, done, () => { replace(said); redraw(); });
  // The last round this job runs before it stops: the typed pause, else the recorded one unless it is cancelled.
  const last = () => {
    const typed = field.value();
    if (typed) return Math.min(typed, total);
    if (recorded && !reached && !(cancel && cancel.checked)) return recorded;
    return total;
  };
  function redraw() {
    replace(costs, costLines(values, resume, last()));
  }
  if (recorded && !reached) cancel = h('input', { type: 'checkbox', id: 'cancelPause', onchange: redraw });
  const lines = [];
  if (resume) {
    if (paused && Number.isInteger(paused.after_round)) {
      lines.push(note('info', h('strong', null, `Paused after round ${paused.after_round}. `),
        `Continue runs round ${paused.after_round + 1}: the proposer writes a new harness, which is evaluated and compared with the incumbent.`));
    } else {
      lines.push(h('p', null, 'Continue goes on from the last checkpoint: finished rounds, proofs and verdicts are reused; '
        + 'a proposal or evaluation that was interrupted runs again from its start.'));
    }
    if (run && run.iterations && total !== run.iterations) {
      lines.push(note('info', `The workflow file now asks for ${count(total, 'round')}; the run was last started with ${run.iterations}. Continue runs to round ${total}.`));
    }
    if (recorded && reached) {
      lines.push(note('info', `You asked for a pause after round ${recorded}, and it has happened. Continue goes on to round ${total}, `
        + 'unless you set a new pause below.'));
    } else if (recorded) {
      lines.push(note('info', h('strong', null, `This run pauses again after round ${recorded}, as you asked earlier. `),
        h('label', { class: 'row small', for: 'cancelPause', style: { marginTop: '6px' } }, cancel, `Do not pause there: run to round ${total}`)));
    }
    if ((check.soft_changes || []).length) {
      lines.push(h('details', null, h('summary', { class: 'small' }, `Changed since the run last started (allowed between rounds): ${count(check.soft_changes.length, 'item')}`),
        h('ul', { class: 'small' }, check.soft_changes.map((line) => h('li', null, line)))));
    }
    if (acceptRunner) lines.push(note('warn', h('span', { tip: 'Runs run.py search --resume --accept-runner-changes.' }, 'You accepted the new runner code for this run.')));
  }
  lines.push(field.element, said, costs);
  lines.push(h('p', { class: 'small muted' }, `Checkpoints: ${values.search.run_dir}. The winning harness is exported to best/ inside that folder after every round. `
    + 'Stop interrupts the run at any time; completed evaluations are kept and Continue goes on.'));
  redraw();
  const choice = await openDialog({
    title: resume ? 'Continue the run?' : 'Start the search?',
    body: h('div', { class: 'stack' }, lines),
    actions: [
      { label: 'Cancel', tip: 'Close this dialog without doing anything.', value: null },
      {
        label: resume ? 'Continue' : 'Start search', kind: 'primary', value: 'go',
        tip: resume ? 'Run `run.py search --resume` with this workflow file.' : 'Run `run.py search` with this workflow file.',
        onClick: () => {
          const typed = field.value();
          let reason = '';
          if (Number.isNaN(typed)) reason = 'Pause after round: enter a whole number of rounds from 1 up, or leave it empty.';
          else if (typed && typed <= done) reason = `Round ${typed} is already complete. Enter a later round, or leave the field empty.`;
          if (!reason) return true;
          replace(said, note('bad', reason));
          return false;
        },
      },
    ],
  }).closed;
  if (choice !== 'go' || path !== configPath()) return;
  const typed = field.value();
  const body = { kind: resume ? 'resume' : 'search', config: path };
  if (typed) body.stop_after = typed;
  // run.py: N >= iterations cancels the recorded pause (one already reached would stop the run again at once).
  else if (recorded && (reached || (cancel && cancel.checked))) body.stop_after = total;
  if (acceptRunner) body.accept_runner_changes = true;
  try {
    await post('/api/job/start', body);
    const kept = store.route.name === 'settings' && unsavedEdits();
    toast((resume ? 'Run continued.' : 'Search started.') + (body.stop_after && body.stop_after < total ? ` It pauses after round ${body.stop_after}.` : '')
      + (kept ? ' Your unsaved edits are still in the form.' : ''));
    if (!kept) navigate('overview');  // Leaving Settings would ask to discard the edits the user chose to keep.
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

export async function stopSearch() {
  const job = searchJob();
  // Never just "the first one found": only the outside search that runs the selected workflow file.
  const external = job ? null : ((store.run && store.run.external) || []).find((item) => item.here);
  if (!job && !external) {
    toast('No search on this workflow file is running, so there is nothing to stop here.');
    refreshState().catch(() => {});
    return;
  }
  const pid = job ? job.pid : external.pid;
  const name = pid ? `PID ${pid}` : 'the process that is starting';
  const command = (job ? job.command_line : external.command) || '';
  const ok = await confirmAction({
    title: 'Stop the search?',
    lines: [
      h('p', null, job ? 'This stops the search started from this UI: ' : 'This stops the search that was started outside this UI: ',
        h('strong', null, name), h('span', { class: 'mono small', style: { display: 'block', marginTop: '4px', overflowWrap: 'anywhere' } }, fmt.short(command, 400))),
      'It interrupts run.py and then terminates every model process it has started, so nothing keeps running in the background.',
      'Finished evaluations are kept. Calls that are in flight right now are lost (their tokens are still used) and run again when you resume.',
    ],
    confirm: 'Stop search',
    tip: `Interrupt ${name} and terminate the processes it started.`,
    danger: true,
  });
  if (!ok) return;
  try {
    if (job) await post('/api/job/stop', { id: job.id });
    // The server refuses the stop unless that process really is a search on this workflow file.
    else await post('/api/external/stop', { pid: external.pid, started: external.started, config: configPath() });
    toast('Stopping the search…');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

export async function runCheck() {
  if (!(await settleUnsaved('Check setup'))) return;
  try {
    const job = await post('/api/job/start', { kind: 'check', config: configPath() });
    toast('Checking… the full output appears in the Console section.');
    await refreshState();
    for (let attempt = 0; attempt < 240; attempt += 1) {
      await new Promise((resolve) => { setTimeout(resolve, 500); });
      const log = await get('/api/job/log', { id: job.id, offset: 0 });
      const jobs = (await get('/api/jobs')).jobs;
      const current = jobs.find((item) => item.id === job.id);
      if (!current || current.status === 'running') continue;
      const lines = log.text.split('\n').map((line) => line.trim()).filter((line) => line && !line.startsWith('$'));
      if (current.status === 'finished') toast('Check passed. ' + (lines[0] || ''));
      else toast('Check failed. ' + (lines[lines.length - 1] || 'See the Console section.'), 'bad');
      break;
    }
    await refreshState();
    refreshPlan(true, true).catch(() => {});  // The user asked for the check, so the plan may carry its preflight result.
  } catch (error) {
    reportError(error);
  }
}

export async function runDemo() {
  const rounds = h('input', { type: 'number', min: '1', max: '12', value: '4', id: 'demoRounds' });
  const batch = h('input', { type: 'number', min: '1', max: '4', value: '3', id: 'demoBatch' });
  const speed = h('select', { id: 'demoSpeed' },
    h('option', { value: '1' }, 'Watchable (about a minute with these defaults)'),
    h('option', { value: '3' }, 'Slow (three times as long; follow every step)'),
    h('option', { value: '0' }, 'Instant'));
  const ok = await confirmAction({
    title: 'Run the offline demo?',
    lines: [
      note('info', 'The demo runs the real search loop (run.py, the seed harness in round 1, the judge code, and the OS sandbox when the codex CLI is installed) but replaces every model, the proposer, both students and the judge, with small local programs. '
        + 'Nothing is sent to any provider and nothing is billed. The proofs and verdicts are canned text.'),
      h('p', null, 'It creates a new folder under runs/ui-demo/ with its own workflow file, problem set (jobs/), reference answer, memory, papers and run folder, and selects it here.'),
      h('div', { class: 'field-grid' },
        h('div', { class: 'field' }, h('label', { for: 'demoRounds' }, 'Rounds'), rounds),
        h('div', { class: 'field' }, h('label', { for: 'demoBatch' }, 'Problems (every round evaluates all)'), batch),
        h('div', { class: 'field' }, h('label', { for: 'demoSpeed' }, 'Speed'), speed)),
    ],
    confirm: 'Run demo',
    tip: 'Create the demo folder and start the offline search.',
  });
  if (!ok) return;
  try {
    const job = await post('/api/job/start', { kind: 'demo', rounds: Number(rounds.value), batch: Number(batch.value), speed: Number(speed.value), workers: 3 });
    await reloadConfigs();
    await selectConfig(job.config);
    navigate('overview');
    toast('Demo started.');
  } catch (error) {
    reportError(error);
  }
}
