// What the page knows, and how it says it: the selected workflow file, the run's state and plan (polled), the phases a
// search goes through (none, running, paused, blocked, finished, ...), the status line, which models are stand-ins, and
// the words the dialogs and pages use for what runs next. What the user can start from it is in actions.js.

import { get } from './api.js';
import { h, note, fmt, plural } from './ui.js';
import { pauseReason } from './usage.js';
import {
  searchFlowName, flowOf, stepOf, modelOf, field, plannedRounds as flowRounds, modelsOfFlow, stepSentence, roundNodes, titleOf, provisional, arrowsOf,
} from './flow.js';

export const store = {
  boot: null,     // /api/bootstrap
  context: null,  // /api/workflow: the selected workflow file (path, sha256, outline, warnings, stand_ins)
  plan: null,     // /api/plan: run.py check --json for that file (warnings, what changed, what runs next)
  run: null,      // /api/state: the jobs, the records folder of the search (run), research, the server's clock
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
// (Start, Continue, Check setup, Start research) can ask first instead of silently using the saved file.
let unsaved = null;

export function onUnsaved(provider) {
  unsaved = provider;
}

export function unsavedEdits() {
  return unsaved && unsaved.dirty() ? unsaved : null;
}

const listed = (names) => (names.length < 2 ? names.join('') : names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1]);
export const folderName = (path) => String(path || '').split(/[\\/]/).filter(Boolean).pop() || String(path || '');

// ------------------------------------------------------------------ the selected workflow file
export function configPath() {
  return store.context ? store.context.path : null;
}

// The file as the page names it: workflows/workflow.local.yaml.
export function configLabel() {
  const context = store.context;
  if (!context) return '';
  return context.label || fmt.path(context.path, store.boot && store.boot.root);
}

export function outline() {
  return (store.context && store.context.outline) || null;
}

// True for a shipped, tracked workflow file (workflows/workflow.yaml): saving into it asks first (7.2 row 73).
export function shipped() {
  return Boolean(store.context && store.context.read_only);
}

export function navigate(name, params) {
  const query = new URLSearchParams(params || {}).toString();
  location.hash = '#/' + name + (query ? '?' + query : '');
}

// A path a record holds (run.json's workflow, a marker's folder), as it is in this checkout: a run made in another checkout
// or on another machine (pulled from git) recorded its own absolute paths. When the path is not under this checkout's root,
// the part from a top-level folder of the project on (workflows/, runs/, seeds/, ...) is taken under this root; else, and
// when no such folder is in it, the path is returned as it is.
export function localPath(recorded) {
  const root = String((store.boot && store.boot.root) || '').replace(/\/+$/, '');
  const path = String(recorded || '');
  if (!root || !path || path === root || path.startsWith(root + '/')) return path;
  const match = path.match(/\/((?:workflows|runs|seeds|datasets|prompts|reports|papers[\w-]*|train[\w-]*|data[\w-]*)\/.*)$/);
  return match ? `${root}/${match[1]}` : path;
}

export async function selectConfig(path) {
  store.context = await get('/api/workflow', { path, pick: '1' });
  store.plan = null;
  store.run = null;
  store.stale = null;
  emit('config');
  await refreshState();
  refreshPlan().catch(() => {});
}

// Read the selected file again (after a save): its outline, sha256 and warnings.
export async function reloadContext() {
  if (!configPath()) return null;
  const requested = configPath();
  const context = await get('/api/workflow', { path: requested });
  if (requested !== configPath()) return null;
  store.context = context;
  emit('config');
  refreshPlan().catch(() => {});
  return context;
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

// What run.py says about the selected file (`run.py check --json`): warnings, what changed since the last start, where
// each flow stands and what runs next. It makes no model call and writes nothing. Resolves to the answer to this request.
let planRequest = 0;
export async function refreshPlan() {
  if (!configPath()) return null;
  const mine = (planRequest += 1);
  const requested = configPath();
  let plan = null;
  try {
    plan = await get('/api/plan', { path: requested });
    if (mine === planRequest && requested === configPath()) store.plan = plan;
  } finally {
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
function refusalAdvice(words) {
  const text = String(words || '');
  if (/does not support this model|claude update/i.test(text)) {
    return 'The installed Claude Code is too old for this model: update Claude Code with `claude update` (System lists the installed version), then continue the run.';
  }
  if (/not supported when using Codex with a ChatGPT account/i.test(text)) {
    return 'Choose another model in Settings for this model entry. ~/.codex/models_cache.json lists the models the Codex CLI knows, which can include ones this account cannot use.';
  }
  return 'Change what it names in Settings (often the model), or update the CLI, then continue the run. The same request would be refused again, so it was not retried.';
}

// Whether a later call resumed the session of this one (the server links them: record.session, ledger.link_sessions).
function resumedLater(record) {
  const session = record.session && typeof record.session === 'object' ? record.session : {};
  return Number(session.number) < Number(session.of);
}

// The notes a call's detail shows about a refusal by the provider and about retries (see ledger.retries).
export function callNotes(record) {
  return [
    record.refused ? note('bad', h('strong', null, 'The provider refused the request: '), record.refused, h('div', { style: { marginTop: '4px' } }, refusalAdvice(record.refused))) : null,
    record.status === 'retried' ? note('info', `This attempt failed and runtime tried the same request again in a later call${resumedLater(record) ? ', which resumed the session this one began' : ''} `
      + '(a failure that may pass is tried again within runner.retries). When a later attempt succeeded this is no failure of the run. Its tokens still count.') : null,
    record.status === 'retrying' ? note('warn', 'This attempt failed; runtime waits a little to try the same request again in a new call, which resumes its session. If the failure lasts, the flow pauses itself and Continue resumes it.') : null,
  ];
}

// ------------------------------------------------------------------ the search and its records folder
// The flow `run.py search` runs, its name, and the number of rounds the file asks for now.
export function searchFlow() {
  return flowOf(outline(), searchFlowName(outline()));
}

// run.py check's entry for the search flow ({ next, walk, summary, rounds, ... }), or null.
export function searchPlan() {
  const flows = store.plan && store.plan.flows;
  return (flows && flows[searchFlowName(outline())]) || null;
}

export function roundsPlanned() {
  const planned = flowRounds(searchFlow());
  if (planned) return planned;
  const entry = searchPlan();
  return entry && Number(entry.rounds) ? Number(entry.rounds) : 0;
}

// /api/state's record of the search's records folder: { exists, format, folder, now (now.json), after_round, rounds,
// handover, warnings, old_format_next_to_it, pause_after }, or null.
export function runOf() {
  return (store.run && store.run.run) || null;
}

export function isLive() {
  return Boolean(store.run && store.run.live);
}

export function searchJob() {
  const job = store.run && store.run.job;
  return job && (job.status === 'running' || job.status === 'stopping') ? job : null;
}

// How long ago an epoch time was, by the server's clock (the last /api/state answer), in words; '' without a time.
export function elapsedSince(epoch) {
  const now = store.run ? store.run.now : Date.now() / 1000;
  return epoch ? fmt.seconds(Math.max(0, now - epoch)) : '';
}

// The search of the selected workflow file that was started outside this UI (a terminal, say), or null.
export function outsideSearch() {
  return ((store.run && store.run.external) || []).find((item) => item.here) || null;
}

// Where the search stands, in one word: broken (the YAML cannot be read), none (no run in the records folder), old
// (a run of the old format there), cancelled (Cancel run wrote cancelled.json there: the run ended for good, and the next
// Start begins a new run under a new name), running (a run.py holds the lock), paused, blocked, interrupted, stopped
// (now.json says running but no run.py holds the lock: the process was killed) or finished.
export function runPhase() {
  if (store.context && store.context.error) return 'broken';
  if (isLive()) return 'running';
  const run = runOf();
  if (run && run.cancelled) return 'cancelled';
  if (!run || !run.exists) return run && run.format === 1 ? 'old' : 'none';
  const now = run.now || {};
  if (now.state === 'finished') return 'finished';
  if (now.state === 'running') return 'stopped';
  if (now.reason === 'blocked') return 'blocked';
  if (now.reason === 'interrupted') return 'interrupted';
  return 'paused';
}

// Where the running search is: its now.json, once that names a round. null while run.py is starting (it holds the records
// folder, but now.json is still the pause record, or says running with no round yet).
export function runningAt() {
  const now = (runOf() || {}).now;
  return runPhase() === 'running' && now && now.state === 'running' && now.round ? now : null;
}

// The title of a node of the search flow ("Propose"), or its id.
export function nodeTitle(id) {
  const flow = searchFlow();
  const node = flow && (flow.nodes || []).find((item) => item.id === id);
  return node ? titleOf(node) : String(id || '');
}

// The handover the latest Final evaluate chose: { round, in_round, folder, ranking }, or null. A choice made in an earlier
// round is replaced by a new one once the run has gone on with more rounds, so it is not shown while they run.
export function handoverOf() {
  const run = runOf();
  const found = run && run.handover;
  if (!found) return null;
  const round = (run.now && run.now.round) || run.after_round || 0;
  return !found.in_round || found.in_round >= round ? found : null;
}

// "provisional" when the workflow file calls the node that chooses the handover provisional (its own words), else ''.
export function handoverRule() {
  const { last } = roundNodes(outline(), searchFlow());
  return last && provisional(outline(), last) ? 'provisional' : '';
}

// What runs next: run.py check's answer for the search flow, { round, node, step }, or null.
export function nextStep() {
  const entry = searchPlan();
  return (entry && entry.next) || null;
}

// The pause planned with "Pause after round N" (pause-after.json), or null.
export function pauseAfter() {
  const run = runOf();
  return run && run.pause_after && Number.isInteger(Number(run.pause_after.round)) ? Number(run.pause_after.round) : null;
}

// Why a flow was interrupted (now.json interruption: kind and detail), in a few words.
export function interruptionText(now) {
  const found = now && now.interruption ? now.interruption : null;
  return found ? pauseReason(found) || 'it was interrupted' : 'it was interrupted';
}

// ------------------------------------------------------------------ pausing
// Pause is one interrupt that the UI passes on to run.py, which saves everything and exits by itself. From the moment it
// is sent (interrupted_at) the page says "pausing", until the process has ended (then now.json says paused); past the
// usual time (pausing_until: the YAML's runner.retries.pause_grace_seconds + 60 s) it says "still pausing" and offers
// Force stop. The UI kills nothing on its own: only a click on Force stop, confirmed in a dialog, does.
// How long a pause usually takes at most, in seconds: the server tells it (the YAML's runner.retries.pause_grace_seconds + 60).
const lateSeconds = () => (store.run && Number(store.run.pause_late_after_seconds)) || 150;

export function pausingOf(entry, now) {
  if (!entry || !entry.interrupted_at || (entry.status && entry.status !== 'stopping')) return null;
  const clock = now || (store.run && store.run.now) || Date.now() / 1000;
  const until = entry.pausing_until || entry.interrupted_at + lateSeconds();
  return { since: entry.interrupted_at, until, late: clock >= until, forced: Boolean(entry.forced), now: clock };
}

// The pause asked of the search on this page (its job, or the process outside the UI), or null when none is under way.
export function pausingSearch() {
  return pausingOf(searchJob() || outsideSearch());
}

// How long a pause may take before the page calls it late, in words ("150 seconds"), from /api/state.
export function lateAfterWords() {
  return `${lateSeconds()} seconds`;
}

// What the header says while the search is being paused, or '' when it is not.
function pausingWords() {
  const asked = pausingSearch();
  if (asked && asked.forced) return 'Force-stopping: ending the search and everything it started…';
  if (asked) return asked.late ? 'Still pausing: the search is saving its state' : 'Pausing: the search is saving its state…';
  const job = searchJob();
  return job && job.status === 'stopping' ? 'Stopping…' : '';
}

// The header's status line: { dot, text }.
export function statusWords() {
  const phase = runPhase();
  const run = runOf();
  const now = (run && run.now) || {};
  const total = roundsPlanned();
  const of = total ? ` of ${total}` : '';
  const job = store.run && store.run.job;
  let dot = '';
  let text = 'No run yet';
  if (phase === 'broken') {
    dot = 'bad';
    text = 'This workflow file has a YAML problem';
  } else if (phase === 'running') {
    dot = 'live';
    text = runningAt() ? `Running: round ${now.round}${of} · ${nodeTitle(now.node)}${now.step ? ` (${now.step})` : ''}` : 'Running: starting';
    text = pausingWords() || text;
  } else if (phase === 'finished') {
    dot = 'done';
    const handover = handoverOf();
    text = handover ? `Finished · handover: round ${handover.round}'s ${handover.copied ? 'program' : 'harness'}${handoverRule() ? ' (provisional rule)' : ''}` : `Finished: ${plural(now.round || run.after_round || 0, 'round')}`;
  } else if (phase === 'blocked') {
    dot = 'bad';
    text = `Paused: blocked — ${fmt.short(now.message || 'a step cannot run', 140)}`;
  } else if (phase === 'interrupted') {
    text = `Paused in round ${now.round}${of}: ${interruptionText(now)} · Continue resumes it`;
  } else if (phase === 'paused') {
    const next = nextStep();
    text = `Paused after round ${run.after_round || 0}${of}` + (next && next.node ? ` · next: ${nodeTitle(next.node)} (round ${next.round})` : '');
  } else if (phase === 'stopped') {
    dot = 'bad';
    text = `Stopped in round ${now.round}${of}: no run.py works on it · Continue goes on from the records`;
  } else if (phase === 'old') {
    text = `${folderName(run.folder)} holds a run of the old format: import it to see it`;
  } else if (phase === 'cancelled') {
    text = `Cancelled${run.after_round ? ` after round ${run.after_round}${of}` : ''} · ${folderName(run.folder)} stays in History; Start a new run begins one under a new name`;
  } else if (job && job.status === 'failed') {
    dot = 'bad';
    text = 'The last start failed';
  }
  if (store.stale) {
    // The numbers on screen are the last answer, not the present: say that instead of repeating them.
    dot = 'bad';
    text = store.stale.status === 0 ? 'The UI server is not answering' : 'Not updating: the server reported an error';
  }
  return { dot, text };
}

// How many of the run's warnings still apply (warnings.jsonl of the records folder, as the server groups it: the rows about
// steps, calls and an import, and the notes about the file and the flow that its latest start recorded; repeats count once).
export function warningCount() {
  const run = runOf();
  return run && run.warnings ? Number(run.warnings.count) || 0 : 0;
}

// The one main action of the search, by where it stands (11.2): start, pause (and its later forms), continue, more, and
// new (Start a new run, after the run was cancelled).
export function mainAction() {
  const phase = runPhase();
  if (phase === 'running') {
    const asked = pausingSearch();
    return asked ? (asked.forced ? 'forcing' : asked.late ? 'force' : 'pausing') : 'pause';
  }
  if (phase === 'finished') return 'more';
  if (phase === 'cancelled') return 'new';
  if (['paused', 'blocked', 'interrupted', 'stopped'].includes(phase)) return 'continue';
  return 'start';
}

// ------------------------------------------------------------------ runs: names, the runs folder, Cancel
// A run keeps its records in a folder of its own; the workflow file's folders.run names the current one, and the folder
// that holds it is the runs folder (runs/). A run's name is its folder's name.

// The workflow file's folders.run entry ({ path, value, resolved, ... }), or null.
export function runFolderField() {
  const section = outline() && outline().sections && outline().sections.folders;
  return ((section && section.fields) || []).find((item) => item.key === 'run') || null;
}

// The folder that holds a folder: the runs folder of a run ('' when there is none).
export function runsFolderOf(folder) {
  const text = String(folder || '').replace(/[\\/]+$/, '');
  const cut = Math.max(text.lastIndexOf('/'), text.lastIndexOf('\\'));
  return cut > 0 ? text.slice(0, cut) : '';
}

// A folder as the pages name it: inside the repository, relative to it ("runs/tcs2"); elsewhere, the whole path.
export function placeOf(folder) {
  return fmt.path(folder, store.boot && store.boot.root);
}

// What the pages say of a cancelled run (its cancelled.json): when, where it stays, and what Start does now.
export function cancelledWords(run) {
  const when = fmt.epoch(((run && run.cancelled) || {}).at);
  return `This run was cancelled${when ? ` at ${fmt.time(when)}` : ''}; it stays in ${placeOf(run && run.folder)} (History). `
    + 'Start a new run begins round 1 under a new name.';
}

// ------------------------------------------------------------------ leftover processes
// A process that a job or a sweep lists ({pid, command, state, ...}) in a few words: "PID 97056 python3 -c … (state UE)".
export function processWords(item) {
  const found = item || {};
  return [`PID ${found.pid ?? '?'}`, found.command ? fmt.short(String(found.command), 90) : '', found.state ? `(state ${found.state})` : ''].filter(Boolean).join(' ');
}

// What a stuck process is, in the words every page uses: no signal ends it.
export const STUCK_WORDS = 'stuck while exiting (state UE): it uses no CPU and is cleared only by a reboot';

// What Stop leftovers really did ({killed, stuck, gone, running, errors}), in words: { text, kind } for a toast, 'bad' when
// something could not be stopped. A process that is still there is never said to be stopped: one stuck while exiting is
// named apart, and one that survived the kill is named by its PID.
export function stoppedWords(result) {
  const found = result || {};
  const list = (key) => (Array.isArray(found[key]) ? found[key] : []);
  const [killed, stuck, gone, running] = ['killed', 'stuck', 'gone', 'running'].map((key) => list(key).length);
  const parts = [];
  if (killed) parts.push(`Stopped ${plural(killed, 'leftover process')}.`);
  if (stuck) parts.push(`${stuck === 1 ? '1 is' : `${stuck} are`} stuck while exiting (state UE): no CPU, cleared only by a reboot.`);
  if (gone) parts.push(`${gone} had ended already.`);
  if (running) parts.push(`${running} could not be stopped: ${list('running').map((item) => `PID ${item.pid}`).join(', ')}.`);
  parts.push(...list('errors').map(String));
  return { text: parts.join(' ') || 'No leftover process was found.', kind: running || list('errors').length ? 'bad' : '' };
}

// The processes of a job that are left running and could still be using its accounts: its orphans (while it runs) and what it
// left behind (after it ended), but not those stuck while exiting.
export function lostProcesses(job) {
  return job ? [...(job.orphans || []), ...(job.strays || [])].filter((item) => !item.stuck) : [];
}

// ------------------------------------------------------------------ who is called, and whose usage limits it uses
const ROUTES = {
  codex: { route: 'Codex CLI to OpenAI', account: 'the account the Codex CLI is signed in to' },
  claude: { route: 'Claude Code to Anthropic', account: 'the account Claude Code is signed in to' },
  none: { route: 'local stand-in, no provider', account: '' },
};

// Flags of the selected file as the server read them last. /api/state carries them on every poll, so an edit made
// on disk after the file was selected is followed; the workflow answer, read when the file was selected, is the fallback.
function standIns() {
  const polled = store.run && store.run.stand_ins;
  if (polled && typeof polled === 'object') return polled;
  return (store.context && store.context.stand_ins) || {};
}

// True when this models entry (proposer, base_model, judge, ...) is an offline stand-in program.
export function standIn(name) {
  return Boolean(standIns()[name]);
}

function routeInfo(name) {
  if (standIn(name)) return ROUTES.none;
  const model = modelOf(outline(), name);
  return (model && ROUTES[model.backend]) || ROUTES.codex;
}

// Where one model's calls go: "Claude Code to Anthropic".
export function routeOf(name) {
  return routeInfo(name).route;
}

// True when every model the flows call is a stand-in: no usage limit is touched.
export function offlineDemo() {
  const flows = Object.keys((outline() && outline().flows) || {});
  const names = [...new Set(flows.flatMap((flow) => modelsOfFlow(outline(), flow)))];
  return names.length > 0 && names.every(standIn);
}

// Which of these models reach a provider and whose usage limits each one uses, and which are stand-ins:
// { real: [names], offline: [names], text } where `text` is the sentence the banner and the dialogs print.
export function providerRoutes(names) {
  const routes = new Map();
  const real = [];
  const offline = [];
  for (const name of names) {
    const info = routeInfo(name);
    if (!info.account) {
      offline.push(name);
      continue;
    }
    real.push(name);
    if (!routes.has(info.route)) routes.set(info.route, { account: info.account, names: [] });
    routes.get(info.route).names.push(name);
  }
  const sentences = [];
  if (real.length) {
    const parts = [...routes].map(([route, entry]) => `${listed(entry.names)} ${entry.names.length === 1 ? 'goes' : 'go'} through ${route} (it counts against the usage limits of ${entry.account})`);
    sentences.push(parts.join('; ').replace(/^./, (first) => first.toUpperCase()) + '.');
  }
  if (offline.length && real.length) {
    sentences.push(offline.length === 1 ? `${offline[0]} is a local stand-in and uses no usage limit.` : `${listed(offline)} are local stand-ins and use no usage limit.`);
  }
  return { real, offline, text: sentences.join(' ') };
}

// ------------------------------------------------------------------ research
// `run.py research` (the research flow): papers/ goes to the archive, then one researcher session keeps the top
// keep_top sources there with an index.md. Pause keeps the session; Continue research resumes it.
export function researchInfo() {
  return (store.run && store.run.research) || null;
}

// The research job of this UI while it runs (or is pausing), else null.
export function researchJob() {
  const job = store.run && store.run.research_job;
  return job && (job.status === 'running' || job.status === 'stopping') ? job : null;
}

// A research of this workflow file that was started outside this UI, or null.
export function researchOutside() {
  return ((store.run && store.run.external_research) || []).find((item) => item.here !== false) || null;
}

export function pausingResearch() {
  return pausingOf(researchJob() || researchOutside());
}

// The warnings of a research session that the pages show: for a finished session only its findings (about its step or its
// calls, such as background work that was lost: the notes about the workflow file it recorded when it started are history),
// for any other session all of them.
export function sessionWarnings(session) {
  if (!session) return [];
  return (session.state === 'finished' ? session.findings : session.warnings) || [];
}

export function researchFlowName() {
  const flows = (outline() && outline().flows) || {};
  return flows.research ? 'research' : null;
}

// The research flow's session step (its ask step), or null.
export function researchStep() {
  const flow = flowOf(outline(), researchFlowName());
  if (!flow) return null;
  for (const node of flow.nodes || []) {
    for (const name of node.steps || []) {
      const step = stepOf(outline(), name);
      if (step && step.kind === 'ask') return step;
    }
  }
  return null;
}

// The model dropdown of the dialog and of Settings: the suggestions for this backend, the current name, and Other.
export function modelChoices(backend, current) {
  const names = ((store.boot && store.boot.model_suggestions) || {})[backend] || [];
  return current && !names.includes(current) ? [...names, current] : names;
}

// ------------------------------------------------------------------ the dialogs' words, from the workflow file and run.py check
// When "Pause after round N" pauses, in the file's own words: once round N is over, before the next round's first node.
// Without a number it speaks of N.
export function pauseWords(round) {
  const { first } = roundNodes(outline(), searchFlow());
  return `once round ${round || 'N'} is over, before round ${round ? round + 1 : 'N+1'}'s ${first ? titleOf(first) : 'first node'}`;
}

// What runs next, from run.py check: the next node and the rest of its round, each with what its steps do. Of the steps of
// the first node only those from the next one on are named; a later step that has an `if` says when it runs, since a
// step the `if` leaves out (the seed copy after round 1, the proposal in round 1 with a seed) is not run.
// With `fresh` it is the first round of a new run instead (the run in the records folder, cancelled or of the old format, is
// not continued): the first node of the dry walk, every step of it with its `if`.
export function nextWords(fresh) {
  const flow = searchFlow();
  const entry = searchPlan();
  // The dry walk: [node, round] pairs (an entry written as {node, round} is read the same way).
  const walk = (entry && Array.isArray(entry.walk) ? entry.walk : []).map((item) => (Array.isArray(item) ? item : [item.node, item.round]));
  const next = fresh ? (walk.length ? { node: walk[0][0], round: walk[0][1], step: null } : null) : entry && entry.next;
  if (!flow || !next || !next.node) return '';
  const start = walk.findIndex(([node, round]) => node === next.node && round === next.round);
  const coming = start >= 0 ? walk.slice(start).filter(([, round]) => round === next.round).map(([node]) => node) : [next.node];
  const problems = store.plan.problems ? store.plan.problems.count : null;
  const parts = coming.map((id, position) => {
    const node = (flow.nodes || []).find((item) => item.id === id);
    if (!node) return id;
    const names = node.steps || [];
    const sentences = (position ? names : names.slice(Math.max(0, names.indexOf(next.step)))).map((step) => {
      const sentence = stepSentence(outline(), stepOf(outline(), step), problems);
      const condition = field(stepOf(outline(), step), 'if');
      return condition && step !== next.step ? `${sentence} (only if ${condition})` : sentence;
    }).filter(Boolean);
    return `${titleOf(node)}: ${sentences.join('; ')}`;
  });
  return `Next: round ${next.round}. ${parts.join('. Then ')}.`;
}

// The model calls of one round, from run.py check's count per step.
export function callWords() {
  const per = store.plan && store.plan.calls && Array.isArray(store.plan.calls.per_round) ? store.plan.calls.per_round : [];
  if (!per.length) return '';
  const limits = (outline() && outline().sections && outline().sections.limits) || {};
  const timeout = Number(field(limits, 'problem_timeout_seconds'));
  const tokens = Number(field(limits, 'problem_token_limit'));
  // A harness run's limits: its active time and the weighted tokens of all its calls (0: none).
  const caps = [timeout ? `${fmt.seconds(timeout)} of active time` : '', tokens ? `${fmt.compact(tokens)} weighted tokens` : ''].filter(Boolean);
  const parts = per.map((entry) => {
    const who = entry.model || (entry.models || []).join(' and ') || entry.step;
    if (entry.what === 'harness run') return `${plural(entry.count, 'harness run')} (${caps.length ? `each up to ${caps.join(' and ')}` : 'no time or token limit'})`;
    if (entry.up_to && entry.per_item) return `up to ${entry.per_item} ${who} calls per problem (at most ${entry.count})`;
    return `${entry.up_to ? 'up to ' : ''}${plural(entry.count, `${who} ${entry.what || 'call'}`)}`;
  });
  return `Per round: ${parts.join(', ')}.`;
}

// What the page says about a run of the old format: where it is, what Start does there, and the command that imports it (the
// server writes it: run.import_command when the records folder itself holds the old run, old_format_next_to_it.command when
// the old run is in the folder beside an empty records folder and no run there was imported from it). Each note is {text,
// command}; the command may be missing.
export function oldFormatNotes(run) {
  const notes = [];
  const paused = (after) => (after ? `, paused after round ${after}` : '');
  const ending = (command) => (command ? ': ' : ' (runner/import_v1_run.py, README).');
  if (run && run.format === 1) {
    notes.push({ command: run.import_command || '',
      text: `${folderName(run.folder)} holds a run of the old format${paused(run.after_round)}: import it to see it. run.py cannot continue it: `
        + 'Start begins a new run under a new name, and the old run\'s files stay as they are. '
        + `To continue that run, import it into a new folder and point folders.run at the copy${ending(run.import_command)}` });
  }
  const old = run && run.old_format_next_to_it;
  if (old && !run.exists) {
    notes.push({ command: old.command || '',
      text: `${folderName(old.folder)} next to it holds a run of the old format${paused(old.after_round)}: import it to see it. `
        + `Start begins a new run in ${folderName(run.folder)}, from round 1. To continue that run instead, import it first${ending(old.command)}` });
  }
  return notes;
}

// What "Continue with more rounds" does, in the node titles of the workflow file: the last round's evaluation now leads
// back to the node that begins a round, the new rounds follow, and the closing node chooses again at the end of the last one.
export function moreRoundsWords(lastRound) {
  const { first, last } = roundNodes(outline(), searchFlow());
  const back = first && (searchFlow().nodes || []).find((node) => node.id !== first.id && arrowsOf(node).some((arrow) => arrow.go === first.id));
  const raised = 'Continue with more rounds raises the number of rounds in the workflow file (flows.search.variables.rounds) and goes on: ';
  if (!first || !back || !last) return raised + 'the new rounds follow the last one, and what closes the search runs again at the end of the new last round.';
  const kept = handoverOf();
  return `${raised}${lastRound ? `round ${lastRound}` : 'the last round'}'s ${titleOf(back)} now leads back to ${titleOf(first)} (the new rounds follow), and a new ${titleOf(last)} `
    + `chooses the program to hand over again at the end of the new last round.${kept ? ` The earlier choice stays in rounds/${String(kept.in_round).padStart(2, '0')}/${folderName(kept.folder)}/ as a record.` : ''}`;
}
