// Shared state and the actions more than one page needs (start, resume, stop, demo).

import { get, post } from './api.js';
import { h, toast, reportError, confirmAction, openDialog, note, fmt, replace } from './ui.js';
import { pauseReason } from './usage.js';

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

// True when this role of the selected workflow is an offline stand-in program (no provider, no usage limit).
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
    record.status === 'retried' ? note('info', 'This attempt failed and runtime tried the same request again in a later call of this harness run (a failure that may pass is tried again for up to 15 minutes in all). '
      + 'The harness saw one llm() call; when a later attempt succeeded this is no failure of the run. Its tokens still count.') : null,
    record.status === 'retrying' ? note('warn', 'This attempt failed; runtime waits a little to try the same request again in a new call of this harness run. If the failure lasts, the run pauses itself and Continue resumes it.') : null,
  ];
}

export function isLive() {
  return Boolean(store.run && store.run.live);
}

export function searchJob() {
  const job = store.run && store.run.job;
  return job && (job.status === 'running' || job.status === 'stopping') ? job : null;
}

// The search of the selected workflow file that was started outside this UI (a terminal, say), or null. Never just the
// first one found: only the one that runs this workflow file.
export function outsideSearch() {
  return ((store.run && store.run.external) || []).find((item) => item.here) || null;
}

// ------------------------------------------------------------------ pausing
// Pause is one interrupt that the UI passes on to run.py, which saves everything and exits by itself. From the moment it
// is sent (interrupted_at) the page says "pausing", until the process has ended (then the run's own files say paused);
// past the usual time (pausing_until) it says "still pausing" and offers Force stop. The UI kills nothing on its own:
// only a click on Force stop, confirmed in a dialog, does. `entry` is a job of this UI or a process found outside it.
export function pausingOf(entry, now) {
  if (!entry || !entry.interrupted_at || (entry.status && entry.status !== 'stopping')) return null;
  const clock = now || (store.run && store.run.now) || Date.now() / 1000;
  const until = entry.pausing_until || null;
  return { since: entry.interrupted_at, until, late: Boolean(until) && clock >= until, forced: Boolean(entry.forced), now: clock };
}

// The pause asked of the search on this page (its job, or the process outside the UI), or null when none is under way.
export function pausingSearch() {
  return pausingOf(searchJob() || outsideSearch());
}

// The same for the evaluation of the added problems.
export function pausingAdded() {
  return pausingOf(addedJob() || addedOutside());
}

// What the header says while the search is being paused, or '' when it is not: how the pause goes, not a verdict.
export function pausingWords() {
  const asked = pausingSearch();
  if (asked && asked.forced) return 'Force-stopping: ending the search and everything it started…';
  if (asked) return asked.late ? 'Still pausing: the project is saving its state' : 'Pausing: the project is saving its state…';
  const job = searchJob();
  return job && job.status === 'stopping' ? 'Stopping…' : '';
}

// ------------------------------------------------------------------ problems added to a run
// A run fixes its problem set when it starts. Problem files added to the folder afterwards are listed by run.py's
// resume check (plan.resume.added_problems). `run.py add-problems` evaluates round 1's harness on them in a process
// of its own, while the search goes on or is paused (run.added says what it is doing or did, and the job or the
// outside process behind it), and Continue includes them in round 1 (--accept-new-problems).
const idList = (ids, limit = 12) => (ids.length > limit ? `${ids.slice(0, limit).join(', ')} and ${ids.length - limit} more` : listed(ids));

// The ids run.py's resume check lists as added since the run started; [] when it lists none (or has not been asked).
export function addedIds() {
  const check = store.plan && store.plan.ok ? store.plan.resume : null;
  return check && Array.isArray(check.added_problems) ? check.added_problems : [];
}

// What add-problems did in the run folder, as /api/state reports it (`added`, which is also run.added), or null
// when it never ran there.
export function addedRecord() {
  const data = store.run;
  return (data && (data.added || (data.run && data.run.added))) || null;
}

// The add-problems job this UI started that still runs, or null.
export function addedJob() {
  const job = store.run && store.run.added_job;
  return job && (job.status === 'running' || job.status === 'stopping') ? job : null;
}

// An add-problems process that works on this run and was started outside this UI (a terminal), or null.
export function addedOutside() {
  return ((store.run && store.run.external_added) || []).find((item) => item.here) || null;
}

// True while a process evaluates added problems on this run: a job of this UI (also before the process holds its
// lock), a process outside it, or whatever holds <run_dir>/.added.lock.
export function addedRunning() {
  const record = addedRecord();
  return Boolean((record && record.running) || addedJob() || addedOutside());
}

const roundsOf = () => {
  const run = store.run && store.run.run;
  return run && run.exists ? run.rounds || [] : [];
};

// Whether round 2 exists: the problems added after that cannot join this run (its candidate was written for the
// problem set of round 1), and run.py refuses them.
export function roundTwoStarted() {
  const second = roundsOf()[1];
  return Boolean(second && second.harness);
}

// benchmark.batch_size 0: every round takes the whole problem set, so a round 1 that is extended evaluates them all.
export function wholeSet() {
  const config = store.plan && store.plan.ok ? store.plan.config : null;
  return Boolean(config && config.benchmark && Number(config.benchmark.batch_size) === 0);
}

// The ids of these problems that round 1 does not list: it lists them once a Continue has included them.
export function outsideRoundOne(ids) {
  const first = roundsOf()[0];
  const listing = new Set(((first && first.batch) || []).map((item) => item.id));
  return ids.filter((id) => !listing.has(id));
}

// What stands between this run and "Evaluate the added problems now": { ids } when it can start, else { reason }. The
// run exists and round 1 has its (frozen) harness, round 2 has not started, every round takes the whole problem set,
// run.py's resume check lists added problems and nothing but the runner code differs besides (run.py add-problems
// refuses otherwise), and no add-problems process works on the run.
export function addedCheck() {
  const check = store.plan && store.plan.ok ? store.plan.resume : null;
  const first = roundsOf()[0];
  const ids = addedIds();
  if (!check || !check.run_exists) return { reason: 'There is no run in this run folder yet: a search evaluates every problem of the folder when it starts.' };
  if (!first || !first.harness || first.frozen === false || first.missing) return { reason: 'Round 1 has no frozen harness yet: the added problems are evaluated with it.' };
  if (roundTwoStarted()) return { reason: 'Round 2 already exists, and its candidate was written for the problem set of round 1: problems added since cannot join this run.' };
  if (!wholeSet()) return { reason: 'benchmark.batch_size is above 0: every round takes a random sample, so there is nothing to evaluate ahead; added problems enter the later draws.' };
  if (!ids.length) return { reason: 'The problem folder holds no problem file that this run does not list (or its problem set differs in another way: a problem was edited or removed).' };
  if (!(check.parts || []).every((part) => part === 'benchmark' || part === 'source')) {
    return { reason: 'Something besides the problems and the runner code changed since the run started, so evaluations made now would not be comparable with its own: Settings > Validate lists it.' };
  }
  if (addedRunning()) return { reason: 'The added problems are already being evaluated by a separate process.' };
  return { ids };
}

// The problems "Evaluate the added problems now" would evaluate, or null when it is not offered (see addedCheck).
export function addedOffer() {
  const found = addedCheck();
  return found.ids ? found : null;
}

// What the run has configured, read from the run's own saved settings when it has started. Those hold the
// settings that must not change between rounds; the proposer, search.iterations, search.evaluation_workers and
// the base models' token weights (price_*) may change: while no search runs they are the workflow file's
// (plan.config), which the next Continue uses.
export function effectiveSettings() {
  const run = store.run && store.run.run;
  const plan = store.plan && store.plan.ok && store.plan.config ? store.plan.config : null;
  if (run && run.config) {
    if (isLive() || !plan || !plan.search) return { values: run.config, saved: true };
    const search = { ...(run.config.search || {}) };
    for (const key of ['iterations', 'evaluation_workers']) {
      if (plan.search[key] !== undefined) search[key] = plan.search[key];
    }
    const values = { ...run.config, proposer: plan.proposer || run.config.proposer, search };
    for (const role of ['target', 'target2']) {
      if (!values[role] || !plan[role]) continue;
      const weights = {};
      for (const key of ['price_input', 'price_cached_input', 'price_cache_write', 'price_output']) {
        if (plan[role][key] !== undefined) weights[key] = plan[role][key];
      }
      values[role] = { ...values[role], ...weights };
    }
    return { values, saved: true };
  }
  if (store.plan && store.plan.ok && store.plan.config) return { values: store.plan.config, saved: false };
  const form = store.context ? store.context.form : null;
  return { values: form, saved: false };
}

// ------------------------------------------------------------------ who is called, and who pays
const ROLES = ['proposer', 'target', 'judge'];
const ROLE_NAMES = { proposer: 'proposer', target: 'base model', judge: 'judge' };
const ROUTES = {
  codex: { route: 'Codex CLI to OpenAI', account: 'the account the Codex CLI is signed in to' },
  claude: { route: 'Claude Code to Anthropic', account: 'the account Claude Code is signed in to' },
  openai: { route: 'OpenAI API', account: 'the account that owns the key in OPENAI_API_KEY' },
  none: { route: 'local stand-in, no provider', account: '' },
};

// Where one role's calls go and whose usage limits they count against. Each role is answered on its own: a workflow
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

// True only when the proposer, the base model and the judge are all stand-ins: no usage limit is touched.
export function offlineDemo() {
  return ROLES.every(standIn);
}

const listed = (names) => (names.length < 2 ? names.join('') : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1]);

// Which roles reach a provider and whose usage limits each one uses, and which are stand-ins. `text` is the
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
    const parts = [...routes].map(([route, entry]) => `${listed(entry.names)} ${entry.names.length === 1 ? 'goes' : 'go'} through ${route} (it counts against the usage limits of ${entry.account})`);
    sentences.push(parts.join('; ').replace(/^t/, 'T') + '.');
  }
  if (free.length && paid.length) {
    const names = listed(free.map((role) => 'the ' + ROLE_NAMES[role])).replace(/^t/, 'T');
    sentences.push(free.length === 1 ? `${names} is a local stand-in and uses no usage limit.` : `${names} are local stand-ins and use no usage limit.`);
  }
  return { paid, free, text: sentences.join(' ') };
}

const count = (number, word) => `${number} ${word}${number === 1 ? '' : 's'}`;

// Why a run was interrupted, from paused.json (run.paused.interruption: kind and detail), in a few words.
export function interruptionText(paused) {
  const found = paused && paused.interruption ? paused.interruption : null;
  return found ? pauseReason(found) || 'it was interrupted' : 'it was interrupted';
}

// What a run still has to do up to round `last` (the last round before a pause, or the last round), read from
// the run's files: the rounds without a result, a proposer call only where a round has no harness yet and is not
// the seed round, and the evaluations without a score (a harness run only where no proof is saved yet). Rounds
// that have not started count at their full size: `size` problems for the challenger, and the same again for the
// incumbent from round 2 on when it is evaluated again (reevaluate_incumbent). `run` is null for a new run. `extra`:
// the added problems that a Continue includes, which round 1 evaluates too (a finished round 1 is reopened for them).
function remaining(run, last, size, reevaluate, seeded, extra = 0) {
  const left = { rounds: 0, proposals: 0, harness: 0, judge: 0 };
  const rounds = (run && run.rounds) || [];
  for (let iteration = 1; iteration <= last; iteration += 1) {
    const entry = rounds[iteration - 1] || { iteration };
    const reopened = iteration === 1 && extra > 0 && Boolean(entry.result);
    if (entry.result && !reopened) continue;
    left.rounds += 1;
    if (iteration === 1 && extra > 0) {
      left.harness += extra;
      left.judge += extra;
      if (reopened) continue;  // Its own evaluations are scored.
    }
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
// the workflow file (plan.config), which a Continue uses for what may change between rounds. `extra`: see remaining().
function costLines(values, resume, last, extra = 0) {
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
  const left = remaining(run, last, size, reevaluate, Boolean(search.seed_harness) || wrapper, extra);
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
      + (proposer.ultracode ? ' Ultracode lets it start sub-agents, which can multiply the tokens and time of every proposal.' : '')),
    h('li', null, h('strong', null, `Up to ${count(left.harness, 'harness run')}`), ` on the base model${students.length > 1 ? 's' : ''} (${names || 'not set'}) through ${routeOf('target', values)}: `
      + (resume ? 'one for each evaluation that has no saved proof yet. '
        : `${count(size, 'problem')} per round for the challenger${reevaluate ? ', and the same again for the incumbent from round 2 on' : '; the incumbent\'s earlier results are reused'}. `)
      + (Number(limits.max_calls) ? `A harness may make at most ${limits.max_calls} base model calls per problem. ` : 'A harness may make any number of base model calls per problem (no cap is set). ')
      + (Number(limits.problem_token_limit) ? `A problem that uses more than ${fmt.compact(limits.problem_token_limit)} weighted tokens is stopped with no output and scored 0. ` : '')
      + 'A base model call that fails for a reason that may pass is tried again for up to 15 minutes; after that, or when the usage limit is reached, the whole run pauses with everything saved and Continue resumes it. Tokens of failed attempts count too.'),
    h('li', null, h('strong', null, `Up to ${count(left.judge, 'judge run')}`), ` (${judge.model}, effort ${judge.effort}) through ${routeOf('judge', values)}: `
      + 'one critic call per proof, asked once more when its answer is unusable.'),
    h('li', null, (Number(search.evaluation_workers) === 0 ? 'Every evaluation at once. ' : `${search.evaluation_workers || 1} evaluation${Number(search.evaluation_workers) > 1 ? 's' : ''} at a time. `)
      + `Timeouts: proposer ${Number(proposer.timeout_seconds) ? fmt.seconds(proposer.timeout_seconds) : 'none'}, `
      + `base model call ${Number((values.target || {}).timeout_seconds) ? fmt.seconds(values.target.timeout_seconds) : 'none'}, `
      + `whole problem ${Number(limits.problem_timeout_seconds) ? fmt.seconds(limits.problem_timeout_seconds) : 'none'} of active time, `
      + `tokens per problem ${Number(limits.problem_token_limit) ? fmt.compact(limits.problem_token_limit) + ' weighted' : 'no limit'}.`),
  );
  return [
    offlineDemo()
      ? note('info', h('strong', null, 'Offline demo. '), 'Every model call is replaced by a local stand-in program. Nothing is sent to a provider and no usage limit is used.')
      : note('warn', h('strong', null, 'This makes real model calls '), 'and can run for hours, using tokens and the accounts\' weekly limits. ', billing(values).text, ' A goal session has no end of its own: nothing caps the tokens other than the per-problem limits below; the Overview shows the weekly limit and the tokens live.'),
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
export const BETWEEN_ROUNDS = 'Between rounds you may change the proposer\'s settings and prompts (prompts/proposer.md, prompts/proposer_research.md), '
  + 'the reference answers, the number of rounds, how many problems are evaluated at once and the base models\' token weights (every figure is weighed again with them). Continuing is refused after a change to '
  + 'the problems (problems added before round 2 starts are the exception: Continue can include them after a confirmation), the judge (its settings or judge/ files), '
  + 'the base models, the limits, the seed harness, the selection settings or the program files that run the search (run.py, runtime.py, storage.py and the other runner modules).';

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

// The confirmation's account of the problems added since the run started: what Continue then does with them.
function addedNote(ids) {
  const many = ids.length !== 1;
  return note('warn', h('strong', null, `${count(ids.length, 'problem')} ${many ? 'were' : 'was'} added to the problem folder after this run started: `), idList(ids), '. ',
    wholeSet()
      ? `Round 1 (the seed harness) will also be evaluated on ${many ? 'them' : 'it'}: evaluations that exist are reused, so nothing finished is redone. `
        + 'A finished round 1 is reopened (its earlier result stays in the harness folder as result.before-added-problems-N.json) and completes again over the whole problem set.'
      : 'This run takes a random sample each round, so round 1 stays as it is: the added problems can enter the samples of the later rounds.');
}

async function confirmStart(resume) {
  if (!(await settleUnsaved(resume ? 'Continue' : 'Start search'))) return;
  const path = configPath();
  const plan = await refreshPlan(true, true).catch((error) => ({ ok: false, error: error.message }));
  // The dialog states whose limits are used and how many calls a run makes: read those from the files as they are now.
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
  const added = Array.isArray(check.added_problems) ? check.added_problems : [];
  const refused = Boolean(resume && check.run_exists && check.can_resume === false);
  // Problems were added to the problem folder since the run started and nothing else (but possibly the runner code)
  // differs: run.py continues with --accept-new-problems, which the user confirms first.
  const acceptNew = Boolean(refused && check.new_problems);
  // The runner code changed (alone, or besides the added problems): --accept-runner-changes, confirmed first.
  const acceptRunner = Boolean(refused && (check.runner_only || (acceptNew && (check.parts || []).includes('source'))));
  // Round 1 is extended only when every round takes the whole problem set; a finished one is reopened.
  const reopens = Boolean(acceptNew && wholeSet() && store.run && store.run.run && (store.run.run.rounds || [])[0] && store.run.run.rounds[0].result);
  const late = Boolean(acceptNew && roundTwoStarted());
  if (resume && addedRunning()) {
    const working = addedRecord();
    const ids = working && working.problems && working.problems.length ? working.problems : added;
    const pid = (addedJob() || addedOutside() || working || {}).pid;
    problems.push(`${ids.length ? `${ids.length === 1 ? 'Problem' : 'Problems'} ${idList(ids)}` : 'Added problems'} ${ids.length === 1 ? 'is' : 'are'} still being evaluated by a separate process; `
      + `Continue is available when it ends.${pid ? ` (Its PID is ${pid}.)` : ''} A search cannot start while it runs. The Overview shows it, with a Stop button.`);
  }
  if (refused && !acceptRunner && !acceptNew) {
    problems.push('This run cannot be continued because something it depends on changed: ' + (check.differences || []).slice(0, 8).join('; ')
      + '. ' + BETWEEN_ROUNDS);
  }
  if (late) {
    problems.push(`Problems can be added only before round 2 starts (its candidate was written for the problem set of round 1): ${idList(added)} would need a new run (a new run folder, search.run_dir), `
      + 'or have to be taken out of the problem folder again to go on with this run.');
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
  if (acceptRunner || acceptNew) {
    const both = acceptRunner && acceptNew;
    const runnerLines = (check.differences || []).filter((line) => !acceptNew || line.startsWith('runner code: '));
    const accepted = await confirmAction({
      title: both ? 'Problems were added and the runner code changed since this run started'
        : acceptNew ? 'Problems were added since this run started' : 'The runner code changed since this run started',
      lines: [
        acceptNew ? addedNote(added) : null,
        acceptRunner ? note('warn', h('strong', null, 'Earlier rounds were evaluated with the old code. '),
          'The program files that run the search (run.py, runtime.py or storage.py) differ from the versions this run started with. Continuing anyway '
          + 'notes the change in the run\'s records and evaluates the next rounds with the new code; finished rounds stay as the old code produced them.') : null,
        acceptRunner ? h('ul', { style: { margin: '0', paddingLeft: '1.2em' } }, runnerLines.slice(0, 12).map((line) => h('li', { class: 'small' }, line))) : null,
        acceptRunner ? 'If the change was not meant, cancel and undo it instead.' : null,
      ].filter(Boolean),
      confirm: both ? 'Accept both' : acceptNew ? 'Include the new problems' : 'Accept the new runner code',
      tip: `Go on to the Continue dialog; the run is then continued with \`run.py search --resume${acceptRunner ? ' --accept-runner-changes' : ''}${acceptNew ? ' --accept-new-problems' : ''}\`.`,
    });
    if (!accepted || path !== configPath()) return;
  }
  const values = plan.config;
  const total = Number(values.search.iterations) || 0;
  const run = resume && store.run && store.run.run && store.run.run.exists ? store.run.run : null;
  // A finished round 1 that the added problems reopen is not complete any more: it can be paused after again.
  const done = run ? (run.completed_rounds || 0) - (reopens ? 1 : 0) : 0;
  // The added problems round 1 still has to evaluate: those add-problems has not finished (it evaluates the rest).
  const record = addedRecord();
  const finished = new Set(record && record.status === 'done' ? record.problems : []);
  const extra = acceptNew && wholeSet() ? added.filter((id) => !finished.has(id)).length : 0;
  // A pause asked for earlier (run.json stop_after) that a Continue without a number of its own still honours.
  // One already reached (the run stopped before it could pause there) would stop the run again at once.
  const recorded = resume && Number.isInteger(check.stop_after) && check.stop_after < total ? check.stop_after : null;
  const reached = Boolean(recorded && recorded <= done);
  const paused = resume ? (check.paused || (run && run.paused)) : null;
  // paused.json written by an interruption (the usage limit, an outage that lasted, a stop): the round resumes.
  const interrupted = Boolean(paused && paused.reason === 'interrupted');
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
    replace(costs, costLines(values, resume, last(), extra));
  }
  if (recorded && !reached) cancel = h('input', { type: 'checkbox', id: 'cancelPause', onchange: redraw });
  const lines = [];
  if (resume) {
    if (reopens) {
      lines.push(note('info', h('strong', null, 'Round 1 is reopened first. '),
        `It completes again over all ${count(added.length + (run.rounds[0].batch || []).length, 'problem')}: the evaluations that exist are reused`
        + (extra ? ` and ${count(extra, 'evaluation')} of the added problems still run. ` : ', so nothing is run again. ')
        + (paused && Number.isInteger(paused.after_round)
          ? (interrupted ? `Then Continue resumes round ${paused.next_round}, unless you pause after round 1 below.`
            : `Then Continue goes on with round ${paused.after_round + 1} (the proposer writes a new harness), unless you pause after round 1 below.`)
          : 'Then Continue goes on from there, unless you pause after round 1 below.')));
    } else if (interrupted) {
      lines.push(note('warn', h('strong', null, `Interrupted in round ${paused.next_round}: ${interruptionText(paused)}. `),
        'Everything is saved, including each goal session\'s thread. Continue resumes round '
        + `${paused.next_round} where it stopped: nothing that finished is repeated, a goal goes on in its thread and a plain call that was running starts again.`));
    } else if (paused && Number.isInteger(paused.after_round)) {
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
    if (acceptNew) lines.push(note('warn', h('span', { tip: 'Runs run.py search --resume --accept-new-problems.' }, `You accepted the ${count(added.length, 'added problem')} for this run.`)));
    if (acceptRunner) lines.push(note('warn', h('span', { tip: 'Runs run.py search --resume --accept-runner-changes.' }, 'You accepted the new runner code for this run.')));
  }
  lines.push(field.element, said, costs);
  lines.push(h('p', { class: 'small muted' }, `Checkpoints: ${values.search.run_dir}. The winning harness is exported to best/ inside that folder after every round. `
    + 'Pause (stop and save) pauses the run at any time with everything saved, work in flight included; Continue goes on from there.'));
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
  if (acceptNew) body.accept_new_problems = true;
  try {
    await post('/api/job/start', body);
    const kept = store.route.name === 'settings' && unsavedEdits();
    toast((resume ? 'Run continued.' : 'Search started.') + (body.stop_after && body.stop_after < total ? ` It pauses after round ${body.stop_after}.` : '')
      + (reopens ? ' Round 1 also evaluates the added problems.' : '')
      + (kept ? ' Your unsaved edits are still in the form.' : ''));
    if (!kept) navigate('overview');  // Leaving Settings would ask to discard the edits the user chose to keep.
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

export async function stopSearch() {
  const job = searchJob();
  const external = job ? null : outsideSearch();
  if (!job && !external) {
    toast('No search on this workflow file is running, so there is nothing to stop here.');
    refreshState().catch(() => {});
    return;
  }
  if (pausingOf(job || external)) {
    toast('The pause was sent already: run.py is saving everything and exits by itself.');
    return;
  }
  const pid = job ? job.pid : external.pid;
  const name = pid ? `PID ${pid}` : 'the process that is starting';
  const command = (job ? job.command_line : external.command) || '';
  const ok = await confirmAction({
    title: 'Pause the search (stop and save)?',
    lines: [
      h('p', null, job ? 'This pauses the search started from this UI: ' : 'This pauses the search that was started outside this UI: ',
        h('strong', null, name), h('span', { class: 'mono small', style: { display: 'block', marginTop: '4px', overflowWrap: 'anywhere' } }, fmt.short(command, 400))),
      'run.py is interrupted once and given time to save everything: each goal session\'s thread, the working folders, the calls that finished. It then exits by itself, which usually takes well under 90 seconds; nothing is frozen or killed meanwhile.',
      'Continue resumes from there: finished work is not repeated, a goal goes on in its thread, and a plain call that was running starts again.',
      'The UI only passes the interrupt on and shows how it goes: it never freezes or kills run.py by itself, and the pause goes on whether this page or the UI stays open or not. '
        + 'If saving takes unusually long (past 150 seconds), the page says so and offers Force stop, which you can confirm or leave.',
    ],
    confirm: 'Pause (stop and save)',
    tip: `Interrupt ${name} once and let it save everything and exit by itself.`,
    danger: true,
  });
  if (!ok) return;
  try {
    if (job) await post('/api/job/stop', { id: job.id });
    // The server refuses the stop unless that process really is a search on this workflow file.
    else await post('/api/external/stop', { pid: external.pid, started: external.started, config: configPath() });
    toast('Pausing the search: it is saving everything…');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// Force stop of a search that was asked to pause and is still saving: the one way the UI ever kills it, and only on this click.
export async function forceStopSearch() {
  const job = searchJob();
  const external = job ? null : outsideSearch();
  const target = job || external;
  const asked = pausingOf(target);
  if (!asked) {
    toast('No pause is under way on this workflow file, so there is nothing to force-stop here.');
    refreshState().catch(() => {});
    return;
  }
  const ok = await confirmAction(forceStopQuestion('search', 'run.py', target, asked));
  if (!ok) return;
  try {
    if (job) await post('/api/job/force-stop', { id: job.id });
    else await post('/api/external/force-stop', { pid: external.pid, started: external.started, config: configPath() });
    toast('Force-stopping the search…');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// What the Force stop dialog says. `what` is the search, the evaluation of the added problems or the research; `entry` its
// job or process.
export function forceStopQuestion(what, program, entry, asked) {
  const name = entry.pid ? `PID ${entry.pid}` : 'the process';
  return {
    title: `Force stop the ${what}?`,
    lines: [
      note('warn', h('strong', null, 'Whatever it has not saved is lost. '),
        `Force stop ends ${program} and every model process it started at once, with no chance to save.`),
      h('p', null, `The pause was asked at ${fmt.time(asked.since)} and has taken ${fmt.seconds(asked.now - asked.since)} so far; saving usually takes under 90 seconds. `,
        h('strong', null, name), '.'),
      what === 'research'
        ? 'The papers folder keeps what was downloaded so far. A research is not continued: Start research again to redo it.'
        : 'Everything saved before is kept, and Continue resumes from the last saved state: what was in flight since then runs again, and a goal session whose thread was not saved starts over.',
      'Nothing has been done to it but the one interrupt you asked for. If you are not sure it is stuck, keep waiting: the pause finishes by itself, also when this page or the UI is closed.',
    ],
    confirm: 'Force stop (unsaved work is lost)',
    cancel: 'Keep waiting',
    tip: `Kill ${name} and every model process it started, now.`,
    danger: true,
  };
}

// "Evaluate the added problems now" (or "Evaluate again"): `run.py add-problems`, a process of its own that evaluates round 1's
// harness on the problems added since the run started, while the search goes on or is paused or stopped.
export async function startAddProblems() {
  if (!store.context || asking) return;
  asking = true;
  try {
    await confirmAdd();
  } finally {
    asking = false;
  }
}

// The models a workflow calls, in words: each base model and the judge, with its effort.
function modelsList(values) {
  const students = ['target', 'target2'].map((role) => values[role]).filter((entry) => entry && String(entry.model || '').trim());
  const judge = values.judge || {};
  const named = (entry) => `${entry.model}, effort ${entry.effort}`;
  return h('ul', { style: { margin: '0', paddingLeft: '1.2em' } },
    students.map((entry, index) => h('li', null, h('strong', null, index ? 'Second base model: ' : students.length > 1 ? 'First base model: ' : 'Base model: '), named(entry))),
    h('li', null, h('strong', null, 'Judge: '), named(judge)));
}

async function confirmAdd() {
  if (!(await settleUnsaved('Evaluate the added problems'))) return;
  const path = configPath();
  // The same look at the files as before a Continue: run.py's own checks, and what the server says about the run now.
  const plan = await refreshPlan(true, true).catch((error) => ({ ok: false, error: error.message }));
  await refreshState().catch(() => {});
  if (path !== configPath()) return;
  const refuse = (...texts) => openDialog({ title: 'Cannot evaluate the added problems yet', body: h('div', { class: 'stack' }, texts.map((text) => note('bad', text))),
    actions: [{ label: 'Close', tip: 'Close this dialog.', value: null }] }).closed;
  if (!plan || !plan.ok) {
    await refuse((plan && plan.error) || 'The runner could not load this workflow file.');
    return;
  }
  const preflight = plan.preflight || {};
  const found = addedCheck();
  if (preflight.ok === false || !found.ids) {
    await refuse(...[preflight.ok === false ? preflight.error || 'The preflight check failed.' : null, found.reason].filter(Boolean));
    return;
  }
  const values = plan.config;
  const first = roundsOf()[0];
  const bill = billing(values, ['target', 'judge']);
  const runnerChanged = ((plan.resume || {}).parts || []).includes('source');
  const ok = await confirmAction({
    title: 'Evaluate the added problems now?',
    lines: [
      bill.paid.length
        ? note('warn', h('strong', null, 'This makes paid model calls'),
          isLive() ? ', in parallel with the running search; the weekly-limit share shown on the Overview grows faster. '
            : ' (no search is running now, so it works alone); the weekly-limit share shown on the Overview grows while it runs. ', bill.text)
        : note('info', h('strong', null, 'Offline. '), 'Every model it calls is a local stand-in. Nothing is sent to a provider and no usage limit is used.'),
      h('p', null, `Round 1's harness (${first.harness}, the seed) is run on ${count(found.ids.length, 'problem')} that the run does not list yet: `, h('strong', null, idList(found.ids)),
        `. The run's own rounds are not touched; Continue later includes ${found.ids.length === 1 ? 'it' : 'them'} in round 1 and reuses these evaluations.`),
      modelsList(values),
      h('p', { class: 'small' }, 'A failure of one problem never stops the others that are running: they finish and are kept. '
        + 'Start it again to redo only what failed or is missing; an evaluation that finished is never repeated.'),
      h('p', { class: 'small' }, 'Pause (stop and save) pauses it at any time and keeps what finished. While it runs, Continue is not available: a search cannot start until it ends.'),
      runnerChanged ? note('info', 'The runner code differs from the version this run started with. These evaluations use the current code; the process records its fingerprint in added_problems.json.') : null,
    ].filter(Boolean),
    confirm: 'Evaluate them now',
    tip: 'Run `run.py add-problems` with this workflow file, in the background.',
  });
  if (!ok || path !== configPath()) return;
  try {
    await post('/api/job/start', { kind: 'add_problems', config: path });
    const kept = store.route.name === 'settings' && unsavedEdits();
    toast('Evaluating the added problems. The Overview shows how it goes.' + (kept ? ' Your unsaved edits are still in the form.' : ''));
    if (!kept && store.route.name !== 'overview') navigate('overview');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// Pause the evaluation of the added problems: the job this UI started, or the process started outside it. The search is not touched.
export async function stopAddProblems() {
  const job = addedJob();
  const outside = job ? null : addedOutside();
  if (!job && !outside) {
    toast('No evaluation of added problems is running on this workflow file, so there is nothing to stop here.');
    refreshState().catch(() => {});
    return;
  }
  if (pausingOf(job || outside)) {
    toast('The pause was sent already: run.py add-problems is saving everything and exits by itself.');
    return;
  }
  const pid = job ? job.pid : outside.pid;
  const name = pid ? `PID ${pid}` : 'the process that is starting';
  const ok = await confirmAction({
    title: 'Pause the evaluation of the added problems (stop and save)?',
    lines: [
      h('p', null, job ? 'This pauses the evaluation started from this UI: ' : 'This pauses the evaluation that was started outside the UI: ',
        h('strong', null, name), h('span', { class: 'mono small', style: { display: 'block', marginTop: '4px', overflowWrap: 'anywhere' } }, fmt.short((job ? job.command_line : outside.command) || '', 400))),
      'run.py add-problems is interrupted once and given time to save everything, then exits by itself (usually well under 90 seconds). The UI never freezes or kills it by itself; if saving takes unusually long, the page says so and offers Force stop. The search of the run is not touched.',
      'Finished evaluations are kept. Start it again to continue: it redoes only what is missing, and a goal goes on in its thread.',
    ],
    confirm: 'Pause (stop and save)',
    tip: `Interrupt ${name} once and let it save everything and exit by itself.`,
    danger: true,
  });
  if (!ok) return;
  try {
    if (job) await post('/api/job/stop', { id: job.id });
    // The server refuses the stop unless that process really is an add-problems process on this workflow file.
    else await post('/api/external/stop', { pid: outside.pid, started: outside.started, config: configPath() });
    toast('Pausing the evaluation of the added problems: it is saving everything…');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// Force stop of an evaluation of the added problems that was asked to pause and is still saving (only on this click).
export async function forceStopAdded() {
  const job = addedJob();
  const outside = job ? null : addedOutside();
  const target = job || outside;
  const asked = pausingOf(target);
  if (!asked) {
    toast('No pause is under way for the added problems, so there is nothing to force-stop here.');
    refreshState().catch(() => {});
    return;
  }
  const ok = await confirmAction(forceStopQuestion('evaluation of the added problems', 'run.py add-problems', target, asked));
  if (!ok) return;
  try {
    if (job) await post('/api/job/force-stop', { id: job.id });
    else await post('/api/external/force-stop', { pid: outside.pid, started: outside.started, config: configPath() });
    toast('Force-stopping the evaluation of the added problems…');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// ------------------------------------------------------------------ Start research
// `run.py research` (job kind research) collects papers before a run: it moves everything in the papers folder
// (proposer.papers_dir) but .gitkeep to the Trash, then one session of the researcher, the proposer's model, searches
// for papers and open-source libraries on a task, keeps the top ones there and writes index.md. /api/state carries
// `research`: { job (this UI's newest research job on that papers folder), record (the newest folder of records),
// own (whether that record is the job's), papers_dir, records_dir, index (papers_dir/index.md when it exists),
// diagnosis (why a job ended without a result of its own) }.
export function researchState() {
  return (store.run && store.run.research) || null;
}

// The research job of this UI on this papers folder while it runs (or is pausing), else null.
export function researchJob() {
  const state = researchState();
  const job = state && state.job;
  return job && (job.status === 'running' || job.status === 'stopping') ? job : null;
}

// The pause asked of that job, or null (see pausingOf).
export function pausingResearch() {
  return pausingOf(researchJob());
}

// The researcher in a few words: the proposer's CLI, model and effort, and ultracode when it is on.
export function researcherLabel(researcher) {
  const entry = researcher || {};
  return [entry.backend === 'claude' ? 'Claude Code' : 'Codex', entry.model || 'no model set', entry.effort ? `effort ${entry.effort}` : null,
    entry.backend === 'claude' && entry.ultracode === true ? 'ultracode' : null].filter(Boolean).join(' · ');
}

// Start research (Overview, and the header before a run exists): one dialog at a time, as for Start and Continue.
export async function startResearch() {
  if (!store.context || asking) return;
  asking = true;
  try {
    await confirmResearch();
  } finally {
    asking = false;
  }
}

async function confirmResearch() {
  if (!(await settleUnsaved('Start research'))) return;
  const path = configPath();
  let info;
  try {
    info = await get('/api/research', { config: path });
  } catch (error) {
    reportError(error);
    return;
  }
  await refreshState().catch(() => {});  // Whether a search runs now, for the warning below.
  if (path !== configPath()) return;  // Another file was selected meanwhile.
  // What run.py research could not do at all. A running search is no such reason: the dialog only warns about it.
  const cannot = info.error ? `This workflow file cannot be read: ${info.error}`
    : !info.papers_dir ? 'This workflow file sets no papers folder (Settings > Proposer > Research library, proposer.papers_dir), so the papers would have nowhere to go. Set one first.' : '';
  if (cannot) {
    await openDialog({ title: 'Cannot start research', body: note('bad', cannot), actions: [{ label: 'Close', tip: 'Close this dialog.', value: null }] }).closed;
    return;
  }
  const researcher = info.researcher || {};
  const held = info.papers || { count: 0, names: [] };
  const task = h('textarea', { id: 'researchTask', rows: '6', spellcheck: 'false' });
  task.value = info.task || '';
  const keep = h('input', { type: 'number', id: 'keepTop', min: '1', step: '1', value: String(info.keep_top || 10), style: { maxWidth: '8em' } });
  const said = h('div');
  const lines = [
    standIn('proposer')
      ? note('info', h('strong', null, 'Offline. '), 'The researcher is a local stand-in program: nothing is sent to a provider and no usage limit is used.')
      : note('warn', h('strong', null, 'This makes real model calls: '), `one long agent session of the researcher through ${routeOf('proposer', { proposer: researcher })}, `
        + `with hosted web search ${researcher.web_search === 'live' ? 'live' : 'off'} and shell network ${researcher.network === false ? 'off' : 'on'}. `
        + 'It can run for a long time, uses tokens and counts against that account\'s usage limits.'),
    // A search whose proposer uses this papers folder: this workflow file's, or another one's that names the same folder.
    isLive() || (info.searches || []).length ? note('warn', h('strong', null, isLive() ? 'A search is running on this workflow file. '
      : `A search is running that uses this papers folder (${info.searches.join(', ')}). `),
    `Its proposer reads ${info.papers_dir}, which research empties and fills anew while it works: a proposal written meanwhile may find the library half-filled. `
      + 'Research starts anyway if you go on.') : null,
    // A research on this papers folder that runs now, also one started in a terminal (this UI's own is shown on the Overview).
    info.running ? note('warn', h('strong', null, 'A research on this papers folder is running now'),
      ` (PID ${info.running.pid || 'unknown'}, records ${info.running.dir}). A second one moves what the first has downloaded so far to the Trash, `
      + 'and both use tokens. Research starts anyway if you go on; pause the first one to avoid that.') : null,
    h('div', { class: 'field' }, h('label', { for: 'researchTask' }, 'Task'), task,
      h('div', { class: 'field-help' }, 'What the researcher searches for: it takes the place of {task} in prompts/research.md. '
        + 'It starts as prompts/research_task.md; what you type here is used for this research only.')),
    h('div', { class: 'field' }, h('label', { for: 'keepTop' }, 'Keep the top'), keep,
      h('div', { class: 'field-help' }, 'How many sources are kept: papers and open-source libraries, ranked together by quality, relevance and date. '
        + 'A whole number from 1; it takes the place of {keep_top}.')),
    h('p', null, h('strong', null, 'Researcher: '), researcherLabel(researcher), h('span', { class: 'muted' }, ' (the proposer\'s settings: Settings > Proposer)')),
    h('p', null, h('strong', null, 'Papers folder: '), h('span', { class: 'mono small', style: { overflowWrap: 'anywhere' } }, info.papers_dir)),
    note('warn', h('strong', null, `Everything now in ${info.papers_dir} (except .gitkeep) will be moved to the Trash, not deleted. `),
      held.count ? `It holds ${held.count} ${held.count === 1 ? 'entry' : 'entries'} now: ${held.names.join(', ')}${held.count > held.names.length ? ', …' : ''}. `
        : 'It holds nothing else now, so nothing is moved. ',
      'If the move fails, nothing is deleted and the research does not start.'),
    said,
    h('p', { class: 'small muted' }, `Runs run.py research --config ${store.context.label || path} in the background, with this task and number. `
      + `Its records go to ${info.records_dir || 'a research folder next to the run folder'}/<time>/, where call-001/prompt.txt is the exact prompt sent. `
      + 'Pause (stop and save) ends the session and keeps what was downloaded; a research is not continued: start it again to redo it.'),
  ];
  const choice = await openDialog({
    title: 'Start research?',
    body: h('div', { class: 'stack' }, lines.filter(Boolean)),
    actions: [
      { label: 'Cancel', tip: 'Close this dialog without doing anything.', value: null },
      {
        label: 'Start research', kind: 'primary', value: 'go',
        tip: `Move everything in ${info.papers_dir} but .gitkeep to the Trash, then run \`run.py research\` with this workflow file, this task and this number.`,
        onClick: () => {
          const top = Number(keep.value.trim());
          let reason = '';
          if (!task.value.trim()) reason = 'Task: enter what the researcher should search for.';
          else if (!keep.value.trim() || !Number.isInteger(top) || top < 1) reason = 'Keep the top: enter a whole number from 1 up.';
          if (!reason) return true;
          replace(said, note('bad', reason));
          return false;
        },
      },
    ],
  }).closed;
  if (choice !== 'go' || path !== configPath()) return;
  try {
    await post('/api/job/start', { kind: 'research', config: path, task: task.value, keep_top: Number(keep.value.trim()) });
    const kept = store.route.name === 'settings' && unsavedEdits();
    toast('Research started. The Overview shows how it goes.' + (kept ? ' Your unsaved edits are still in the form.' : ''));
    if (!kept && store.route.name !== 'overview') navigate('overview');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// Pause the research: one interrupt, after which run.py research ends the session, writes its records and exits by itself.
export async function stopResearch() {
  const job = researchJob();
  if (!job) {
    toast('No research of this UI is running on this papers folder, so there is nothing to pause here.');
    refreshState().catch(() => {});
    return;
  }
  if (pausingOf(job)) {
    toast('The pause was sent already: run.py research is saving its records and exits by itself.');
    return;
  }
  const name = job.pid ? `PID ${job.pid}` : 'the process that is starting';
  const ok = await confirmAction({
    title: 'Pause the research (stop and save)?',
    lines: [
      h('p', null, 'This pauses the research started from this UI: ', h('strong', null, name),
        h('span', { class: 'mono small', style: { display: 'block', marginTop: '4px', overflowWrap: 'anywhere' } }, fmt.short(job.command_line || '', 400))),
      'run.py research is interrupted once: it ends the researcher\'s session, writes its records and exits by itself. The UI never freezes or kills it by itself; '
        + 'if that takes unusually long, the page says so and offers Force stop.',
      'The papers folder keeps what was downloaded so far. A research is not continued: Start research again to redo it (it first moves the papers folder\'s contents to the Trash).',
    ],
    confirm: 'Pause (stop and save)',
    tip: `Interrupt ${name} once and let it write its records and exit by itself.`,
    danger: true,
  });
  if (!ok) return;
  try {
    await post('/api/job/stop', { id: job.id });
    toast('Pausing the research: it is writing its records…');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// Force stop of a research that was asked to pause and is still saving (only on this click).
export async function forceStopResearch() {
  const job = researchJob();
  const asked = pausingOf(job);
  if (!asked) {
    toast('No pause of a research is under way, so there is nothing to force-stop here.');
    refreshState().catch(() => {});
    return;
  }
  const ok = await confirmAction(forceStopQuestion('research', 'run.py research', job, asked));
  if (!ok) return;
  try {
    await post('/api/job/force-stop', { id: job.id });
    toast('Force-stopping the research…');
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
      note('info', 'The demo runs the real search loop (run.py, the seed harness in round 1, the judge code, and the OS sandbox when the codex CLI is installed) but replaces every model, the proposer, both base models and the judge, with small local programs. '
        + 'Nothing is sent to any provider and no usage limit is used. The proofs and verdicts are canned text.'),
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
