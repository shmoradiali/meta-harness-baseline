// What the user can start from the page: Start search and Continue (one dialog), Pause and Force stop (and the one main
// button that offers them), Pause after round, Start research and Continue research, Check setup and the offline demo.
// The UI is a window and a remote control: it starts run.py as detached jobs, passes on one interrupt when asked, and
// never stops anything on its own.

import { get, post, ApiError } from './api.js';
import { h, toast, reportError, confirmAction, openDialog, note, fmt, replace, modelPicker, plural, bullets, withCommand } from './ui.js';
import {
  store, configPath, configLabel, outline, shipped, navigate, selectConfig, reloadContext, reloadConfigs, refreshState, refreshPlan, unsavedEdits, folderName,
  searchFlow, roundsPlanned, runOf, runPhase, isLive, searchJob, outsideSearch, nodeTitle, pausingOf, lateAfterWords, interruptionText,
  standIn, routeOf, offlineDemo, providerRoutes, researchInfo, researchJob, researchOutside, researchFlowName, researchStep, modelChoices,
  nextWords, callWords, oldFormatNotes, moreRoundsWords, pauseWords, mainAction,
} from './store.js';
import { flowOf, stepOf, modelOf, field, modelsOfFlow, searchFlowName, BACKENDS } from './flow.js';

// ------------------------------------------------------------------ saving values into the workflow file
// Where a change is written: into the workflow file, or into the prompt file that a text of it is kept in.
function targetOf(path) {
  const name = (path.match(/^texts\.([^.]+)$/) || [])[1];
  const text = name && ((outline() && outline().texts) || []).find((item) => item.name === name);
  return text && text.file ? `${path} (into ${text.file.path})` : path;
}

// Start research and "Continue with more rounds" save what the dialog changed into the file first, so that the file
// says what ran. A shipped file asks first; a file changed on disk since it was read is reloaded, never overwritten.
async function saveChanges(changes, what) {
  if (!Object.keys(changes).length) return true;
  const label = configLabel();
  if (shipped()) {
    const go = await confirmAction({
      title: `Save into ${label}?`,
      lines: [`${label} is the shipped, tracked file. ${what} writes: ${Object.keys(changes).map(targetOf).join(', ')}.`,
        'To keep it as shipped, cancel and use Save as in Settings to make a workflow file of your own (workflows/workflow.local.yaml is the usual one).'],
      confirm: 'Save into it', tip: `Write these values into ${label}.`,
    });
    if (!go) return false;
  }
  try {
    await post('/api/workflow/save', { path: configPath(), base_sha256: store.context.sha256, changes, blocks: {}, confirm_shipped: shipped() });
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) {
      toast('The workflow file changed on disk since this page read it: it was read again. Check the values and try once more.', 'bad');
      await reloadContext().catch(() => {});
      return false;
    }
    reportError(error);
    return false;
  }
  await reloadContext().catch(() => {});
  return true;
}

// Start, Continue and Check setup read the files on disk. When the Settings page holds edits that are not saved
// yet, say so and let the user decide. Resolves to false when the action is called off.
async function settleUnsaved(action) {
  const edits = store.route.name === 'settings' ? unsavedEdits() : null;
  if (!edits) return true;
  const choice = await openDialog({
    title: 'The settings have unsaved changes',
    body: h('div', { class: 'stack' },
      note('warn', h('strong', null, `${action} reads the workflow file on disk, `), 'not what is typed on this page. The changes you made here are not saved yet.'),
      h('p', null, 'Save them first to use what you see, or continue with the file as it was last saved; the edits then stay on this page, unsaved.')),
    actions: [
      { label: 'Cancel', tip: 'Close this dialog without doing anything.', value: null },
      { label: 'Use the saved file', tip: 'Continue with the file as it is on disk. The unsaved edits are not used.', value: 'disk' },
      { label: 'Save and continue', kind: 'primary', icon: 'save', tip: 'Write the edits to disk first, then continue with what was saved.', value: 'save' },
    ],
  }).closed;
  if (choice === 'save') return Boolean(await edits.save());
  return choice === 'disk';
}

let asking = false;   // One question at a time: a second press while run.py still checks the file does nothing.

async function askOnce(question) {
  if (!store.context || asking) return;
  asking = true;
  try {
    await question();
  } finally {
    asking = false;
  }
}

const closeOnly = { label: 'Close', tip: 'Close this dialog.', value: null };
const warningLine = (item) => (item.line ? `line ${item.line}: ${item.text}` : item.text);

// ------------------------------------------------------------------ Start search and Continue (one dialog)
export function startSearch() {
  return askOnce(confirmStart);
}

// ------------------------------------------------------------------ New run
// A search goes on in the folder that folders.run names. A new run (for example after the problem set changed) is the
// same search in a new, empty folder: this saves the new folder into the workflow file, then opens Start search. The
// old run's records stay where they are; setting folders.run back to that folder continues it.
function nextFolder(current) {
  const found = current.match(/^(.*?)(\d+)$/);
  return found ? found[1] + String(Number(found[2]) + 1) : `${current}-2`;
}

export async function newRun() {
  if (isLive()) { toast('A search is running on this workflow file: pause it first.', 'bad'); return; }
  if (!(await settleUnsaved('New run'))) return;
  const section = outline() && outline().sections && outline().sections.folders;
  const run = ((section && section.fields) || []).find((item) => item.key === 'run');
  if (!run) { toast('This workflow file has no folders.run, the folder a search keeps its records in.', 'bad'); return; }
  const current = String(run.value);
  const input = h('input', { type: 'text', id: 'newRunFolder', value: nextFolder(current), spellcheck: 'false' });
  const said = h('div');
  const choice = await openDialog({
    title: 'Start a new run',
    body: h('div', { class: 'stack' },
      h('p', null, `The search keeps its records in folders.run, now ${current}. A new run starts from round 1 in a new folder: `
        + 'the current run\'s records stay where they are, and setting folders.run back to that folder continues it.'),
      h('div', { class: 'field' }, h('label', { for: 'newRunFolder' }, 'New records folder (relative to the workflow file)'), input),
      said,
      h('p', { class: 'small muted' }, 'This saves folders.run into the workflow file, then opens Start search, where you see what runs and can set Pause after round.')),
    actions: [
      { label: 'Cancel', tip: 'Close this dialog without changing anything.', value: null },
      { label: 'Save and start…', kind: 'primary', value: 'go', tip: 'Write the new folders.run into the workflow file, then open Start search.',
        onClick: () => {
          const value = input.value.trim();
          const problem = !value ? 'Name a folder.' : value === current ? 'That is the current folder: choose a new one.'
            : /[\n\r]/.test(value) ? 'A folder name cannot hold a line break.' : '';
          if (problem) replace(said, note('bad', problem));
          return !problem;
        } },
    ],
  }).closed;
  if (choice !== 'go') return;
  if (!(await saveChanges({ 'folders.run': input.value.trim() }, 'New run'))) return;
  await refreshState().catch(() => {});
  await refreshPlan().catch(() => {});
  return startSearch();
}

// The "Pause after round" field: { element, value(): null (empty), NaN (not a whole number from 1) or N }.
function pauseField(total, done, onInput) {
  const input = h('input', { type: 'number', min: String(done + 1), step: '1', id: 'pauseAfter', placeholder: total ? `empty: run all ${total} rounds` : 'empty: run to the end',
    style: { maxWidth: '16em' }, oninput: onInput });
  return {
    element: h('div', { class: 'field' }, h('label', { for: 'pauseAfter' }, 'Pause after round'), input,
      h('div', { class: 'field-help' }, `Empty: run ${total ? `all ${total} rounds` : 'to the end'}. A number N pauses the search ${pauseWords()} `
        + '(run.py search --pause-after N); Continue goes on from there. It can also be set, moved or cleared on the Overview while the search runs.')),
    value() {
      const raw = input.value.trim();
      if (!raw) return null;
      const round = Number(raw);
      return Number.isInteger(round) && round >= 1 ? round : NaN;
    },
  };
}

// The job of this UI, or the process outside it, that holds the lock of the records folder.
function holderWords() {
  const job = searchJob();
  const outside = job ? null : outsideSearch();
  const pid = job ? job.pid : outside ? outside.pid : null;
  return `${job ? 'A search started from this UI' : 'A search started outside this UI'}${pid ? ` (PID ${pid})` : ''} works in ${folderName((runOf() || {}).folder)}.`;
}

// The workflow file cannot be read: the line and column, and the way to Settings. Nothing starts.
async function showUnreadable(plan) {
  const error = store.context && store.context.error;
  const choice = await openDialog({ title: 'This workflow file cannot be read', body: h('div', { class: 'stack' },
    note('bad', error ? `Line ${error.line}, column ${error.column}: ${error.message}` : (plan && plan.error) || 'run.py could not read it.'),
    h('p', null, 'Fix it in Settings (the YAML tab shows the line), then try again.')),
  actions: [closeOnly, { label: 'Edit in Settings', kind: 'primary', tip: 'Open the YAML tab of Settings.', value: 'edit' }] }).closed;
  if (choice === 'edit') navigate('settings', { tab: 'yaml', line: error ? error.line : '' });
}

// Not a check but the lock: one run.py per records folder. Show that job and its Pause button instead of a Start.
async function showRunning() {
  const choice = await openDialog({ title: 'The search is already running', body: h('div', { class: 'stack' },
    note('info', holderWords(), ' A second run.py would stop at the lock of the records folder, so this one is shown instead.')),
  actions: [closeOnly, { label: 'Pause (stop and save)', kind: 'danger', icon: 'stop', tip: 'Interrupt it once and let it save everything and exit by itself.', value: 'pause' }] }).closed;
  if (choice === 'pause') await stopSearch();
}

// What the dialog says first, by where the search stands.
function phaseNote(phase, run, ask) {
  const now = run.now || {};
  const { done, total, records } = ask;
  if (phase === 'paused') {
    return note('info', h('strong', null, `Paused after round ${done}${total ? ` of ${total}` : ''}. `), now.message || '',
      h('div', { class: 'small' }, `Continue goes on with this run in ${records}; a new run needs a new folder (folders.run in Settings).`));
  }
  if (phase === 'blocked') {
    // run.py's own message ends with what to do ("Fix it, then Continue runs that step again."): said once.
    return note('warn', h('strong', null, 'Paused: blocked. '), now.message || 'A step could not run.', /Continue/.test(now.message || '') ? '' : ' Continue runs that step again.',
      (now.blocked || []).length > 1 ? bullets(now.blocked.map((item) => `${item.step}${item.item ? ` (${item.item})` : ''}: ${item.message}`)) : null);
  }
  if (phase === 'interrupted') {
    return note('warn', h('strong', null, `Paused in round ${now.round}: ${interruptionText(now)}. `),
      'Everything is saved, each goal session\'s thread and each Claude session included. Continue goes on from the records: nothing that finished runs again.');
  }
  if (phase === 'stopped') {
    return note('warn', h('strong', null, `run.py stopped in round ${now.round} without pausing. `),
      'now.json still says running, but no run.py works on the folder (the process was killed). Continue goes on from the markers: finished work is not repeated.');
  }
  if (ask.more) {
    return [note('info', h('strong', null, `Finished: all ${plural(now.round || done, 'round')} are done. `), moreRoundsWords(now.round || done)),
      h('div', { class: 'field' }, h('label', { for: 'moreRounds' }, 'Rounds in this run'), ask.roundsInput)];
  }
  return phase === 'none' ? h('p', null, `${records} holds no run yet: Start begins round 1 there.`) : null;
}

// A note about what changed in the file since the last start (never blocking), and the warnings of run.py check.
function planNotes(plan, run) {
  const notes = [];
  const changed = (plan && plan.changed_since_last_start) || [];
  if (changed.length) {
    notes.push(note('info', h('strong', null, 'Changed since the last start (a note): '), changed.length === 1 ? changed[0] : '',
      changed.length > 1 ? bullets(changed) : null,
      h('div', { class: 'small' }, 'Finished steps keep what they ran with; the steps still to run use the file as it is now.')));
  }
  // run.py check warns about a run of the old format too, in its own words: the page's sentence is then left out.
  const told = ((plan && plan.warnings) || []).some((item) => /run of the old format/.test(item.text));
  const old = oldFormatNotes(run);
  const warnings = [...(told ? [] : old.map(({ text, command }) => withCommand(text, command, 'the import command'))), ...((plan && plan.warnings) || []).map(warningLine)];
  if (warnings.length) {
    // The runner's own sentence is not copyable: its command is offered below the list.
    const command = told ? (old.find((item) => item.command) || {}).command : '';
    notes.push(note('warn', h('strong', null, `Warnings (${warnings.length})`), bullets(warnings),
      command ? withCommand('To import the old run:', command, 'the import command') : null,
      h('div', { class: 'small' }, 'None of them stops anything: they are what run.py check found that looks wrong.')));
  }
  return notes;
}

// Whether the run makes real model calls or only runs stand-ins, with the calls of a round and whose limits they use.
function costNote() {
  const calls = callWords();
  if (offlineDemo()) {
    return note('info', h('strong', null, 'Offline demo. '), 'Every model is a local stand-in program. Nothing is sent to a provider and no usage limit is used.', calls ? ' ' + calls : '');
  }
  const used = modelsOfFlow(outline(), searchFlowName(outline()));
  return note('warn', h('strong', null, 'This makes real model calls '), 'and can run for hours, using tokens and the accounts\' weekly limits. ', calls ? calls + ' ' : '', providerRoutes(used).text);
}

// Why the typed values cannot be used ('' when they can).
function startProblem(ask) {
  const typed = ask.pause.value();
  if (Number.isNaN(typed)) return 'Pause after round: enter a whole number of rounds from 1 up, or leave it empty.';
  if (ask.more) {
    const wanted = Number(ask.roundsInput.value);
    if (!Number.isInteger(wanted) || wanted <= ask.done) return `Rounds in this run: enter a whole number above ${ask.done}.`;
  }
  if (typed && typed <= ask.done) return `Round ${typed} is already complete. Enter a later round, or leave the field empty.`;
  return '';
}

// After the dialog: the new number of rounds goes into the file first, then the job starts.
async function sendStart(path, ask) {
  if (ask.more) {
    const wanted = Number(ask.roundsInput.value);
    const at = ((searchFlow() && searchFlow().fields) || []).find((item) => /\.variables\.rounds$/.test(item.path));
    const changes = { [at ? at.path : `flows.${searchFlowName(outline())}.variables.rounds`]: wanted };
    if (wanted !== ask.total && !(await saveChanges(changes, 'Continue with more rounds'))) return;
  }
  const typed = ask.pause.value();
  const body = { kind: 'search', config: path };
  if (typed) body.pause_after = typed;
  try {
    await post('/api/job/start', body);
    const kept = store.route.name === 'settings' && unsavedEdits();
    toast((ask.starting ? 'Search started.' : 'Search continued.') + (typed ? ` It pauses after round ${typed}.` : '') + (kept ? ' Your unsaved edits are still in the form.' : ''));
    if (!kept) navigate('overview');  // Leaving Settings would ask to discard the edits the user chose to keep.
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

async function confirmStart() {
  const before = runPhase();
  if (!(await settleUnsaved(before === 'none' || before === 'old' ? 'Start search' : 'Continue'))) return;
  const path = configPath();
  const plan = await refreshPlan().catch((error) => ({ ok: false, error: error.message }));
  await refreshState().catch(() => {});
  if (path !== configPath()) return;  // Another file was selected while run.py was checking this one.
  const phase = runPhase();
  const run = runOf() || {};
  if (phase === 'broken' || (plan && plan.ok === false)) return showUnreadable(plan);
  if (phase === 'running') return showRunning();
  const done = run.after_round || 0;
  const total = roundsPlanned();
  const more = phase === 'finished';
  const ask = { phase, done, total, more, starting: phase === 'none' || phase === 'old', records: folderName(run.folder) || 'its records folder' };
  const said = h('div');
  ask.pause = pauseField(more ? 0 : total, done, () => replace(said));  // with more rounds the total is the number typed below
  ask.roundsInput = more ? h('input', { type: 'number', id: 'moreRounds', min: String(done + 1), step: '1', value: String(Math.max(total, done) + 1), style: { maxWidth: '10em' } }) : null;
  const next = nextWords();
  const lines = [phaseNote(phase, run, ask),
    ask.starting && run.exists === false && run.format !== 1 && run.folder ? h('p', { class: 'small muted' }, `Records: ${run.folder}`) : null,
    next ? h('p', null, next) : null, ask.pause.element, said, ...planNotes(plan, run), costNote(),
    h('p', { class: 'small muted' }, `Runs \`run.py search --config ${configLabel()}\` in the background. Pause (stop and save) pauses it at any time with everything saved; Continue goes on from there.`)];
  const choice = await openDialog({
    title: ask.starting ? `Start the search in ${ask.records}` : more ? 'Continue with more rounds' : `Continue the search in ${ask.records}`,
    body: h('div', { class: 'stack' }, lines.flat().filter(Boolean)),
    actions: [
      { label: 'Cancel', tip: 'Close this dialog without doing anything.', value: null },
      {
        label: ask.starting ? 'Start search' : 'Continue', kind: 'primary', value: 'go',
        tip: `Run \`run.py search --config ${configLabel()}\` in the background.`,
        onClick: () => {
          const problem = startProblem(ask);
          if (problem) replace(said, note('bad', problem));
          return !problem;
        },
      },
    ],
  }).closed;
  if (choice === 'go' && path === configPath()) await sendStart(path, ask);
}

// ------------------------------------------------------------------ Pause, Force stop (a search and a research alike)
// What a pause says of each kind of job. `running` is the job of this UI, or the process outside it, on the selected file.
const JOBS = {
  search: {
    noun: 'search', program: 'run.py search',
    running: () => ({ job: searchJob(), outside: outsideSearch() }),
    nothing: 'No search on this workflow file is running, so there is nothing to pause here.',
    sent: 'The pause was sent already: run.py is saving everything and exits by itself.',
    pausing: 'Pausing the search: it is saving everything…',
    explain: () => [
      'run.py is interrupted once: no new step or problem starts, and the running ones get runner.retries.pause_grace_seconds to save themselves (each goal session\'s thread, the working folders, the calls that finished). It then exits by itself; nothing is frozen or killed meanwhile.',
      'Continue goes on from the records: finished work is not repeated, a goal goes on in its thread, and a session that was running is started again (or resumed, where the step keeps its session).',
      `The UI only passes the interrupt on and shows how it goes: it never kills run.py by itself. If saving takes unusually long (past ${lateAfterWords()}), the page says so and offers Force stop, which you can confirm or leave.`,
    ],
  },
  research: {
    noun: 'research', program: 'run.py research',
    running: () => ({ job: researchJob(), outside: researchOutside() }),
    nothing: 'No research of this workflow file is running, so there is nothing to pause here.',
    sent: 'The pause was sent already: run.py research is saving the session and exits by itself.',
    pausing: 'Pausing the research: it is saving the session…',
    explain: () => [
      'run.py research is interrupted once: it saves the session and exits by itself. The papers folder keeps what was downloaded so far, and Continue research resumes the same session.',
      `The UI never kills it by itself; if saving takes unusually long (past ${lateAfterWords()}), the card says so and offers Force stop.`,
    ],
  },
};

// The job to act on: { job (this UI's) or outside (another process), entry (whichever there is) }.
function jobOf(kind) {
  const found = JOBS[kind].running();
  const job = found.job;
  const outside = job ? null : found.outside;
  return { job, outside, entry: job || outside };
}

// Pause: one interrupt, after a question that says what happens. run.py saves everything and exits by itself.
async function pauseJob(kind) {
  const words = JOBS[kind];
  const { job, outside, entry } = jobOf(kind);
  if (!entry) {
    toast(words.nothing);
    refreshState().catch(() => {});
    return;
  }
  if (pausingOf(entry)) {
    toast(words.sent);
    return;
  }
  const name = entry.pid ? `PID ${entry.pid}` : 'the process that is starting';
  const ok = await confirmAction({
    title: `Pause the ${words.noun} (stop and save)?`,
    lines: [
      h('p', null, job ? `This pauses the ${words.noun} started from this UI: ` : `This pauses the ${words.noun} that was started outside this UI: `,
        h('strong', null, name), h('span', { class: 'mono small', style: { display: 'block', marginTop: '4px', overflowWrap: 'anywhere' } }, fmt.short((job ? job.command_line : outside.command) || '', 400))),
      ...words.explain(),
    ],
    confirm: 'Pause (stop and save)',
    tip: `Interrupt ${name} once and let it save everything and exit by itself.`,
    danger: true,
  });
  if (!ok) return;
  try {
    if (job) await post('/api/job/stop', { id: job.id });
    // The server refuses the stop unless that process really is a run.py on this workflow file.
    else await post('/api/external/stop', { pid: outside.pid, started: outside.started, config: configPath() });
    toast(words.pausing);
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// Force stop of a job that was asked to pause and is still saving: the one way the UI ever kills it, and only on this click.
async function forceStopJob(kind) {
  const words = JOBS[kind];
  const { job, outside, entry } = jobOf(kind);
  const asked = pausingOf(entry);
  if (!asked) {
    toast(`No pause of a ${words.noun} is under way, so there is nothing to force-stop here.`);
    refreshState().catch(() => {});
    return;
  }
  if (!(await confirmAction(forceStopQuestion(words.noun, words.program, entry, asked)))) return;
  try {
    if (job) await post('/api/job/force-stop', { id: job.id });
    else await post('/api/external/force-stop', { pid: outside.pid, started: outside.started, config: configPath() });
    toast(`Force-stopping the ${words.noun}…`);
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

const stopSearch = () => pauseJob('search');
const forceStopSearch = () => forceStopJob('search');
export const stopResearch = () => pauseJob('research');
export const forceStopResearch = () => forceStopJob('research');

// The one main button of the search, by where it stands (store.mainAction): the header and the Overview show the same
// button; the Overview adds a sentence of its own under it.
export function mainActionOptions(offer = mainAction()) {
  const ending = 'Force stop was asked for: the search and everything it started are being ended now.';
  switch (offer) {
    case 'forcing':
      return { label: 'Force-stopping…', icon: 'clock', kind: 'danger', disabled: ending, tip: ending, onClick: forceStopSearch };
    case 'force':  // the usual time to save is over: the one way the UI ever kills a run, and it asks first
      return { label: 'Force stop (unsaved work is lost)', icon: 'stop', kind: 'danger', onClick: forceStopSearch,
        tip: 'Kill run.py and every model process it started, now. You are asked to confirm first.' };
    case 'pausing':
      return { label: 'Pausing…', icon: 'clock', kind: 'danger', onClick: stopSearch,
        disabled: 'The interrupt was sent. run.py is saving everything and exits by itself; there is nothing more to press.',
        tip: 'The interrupt was sent. run.py is saving everything and exits by itself.' };
    case 'pause':
      return { label: 'Pause (stop and save)', icon: 'stop', kind: 'danger', onClick: stopSearch,
        tip: 'Interrupt run.py once and let it save everything, goal threads included, and exit by itself. Continue goes on from there.' };
    case 'continue':
      return { label: 'Continue', icon: 'play', kind: 'primary', onClick: startSearch,
        tip: 'Go on with the search (`run.py search`): you see what runs next, what changed in the file and the warnings first.' };
    case 'more':
      return { label: 'Continue with more rounds', icon: 'play', kind: 'primary', onClick: startSearch,
        tip: 'Raise the number of rounds in the workflow file and go on (`run.py search`).' };
    default:
      return { label: 'Start search', icon: 'play', kind: 'primary', onClick: startSearch,
        tip: 'Run the search of this workflow file (`run.py search`). You see what runs and the warnings first.' };
  }
}

// What the Force stop dialog says. `what` is the search or the research; `entry` its job or process.
export function forceStopQuestion(what, program, entry, asked) {
  const name = entry.pid ? `PID ${entry.pid}` : 'the process';
  return {
    title: `Force stop the ${what}?`,
    lines: [
      note('warn', h('strong', null, 'Whatever it has not saved is lost. '),
        `Force stop ends ${program} and every model process it started at once, with no chance to save.`),
      h('p', null, `The pause was asked at ${fmt.time(asked.since)} and has taken ${fmt.seconds(asked.now - asked.since)} so far. `,
        h('strong', null, name), '.'),
      what === 'research'
        ? 'The papers folder keeps what was downloaded so far. The session id was saved before the CLI started, so Continue research can still resume the session.'
        : 'Everything saved before is kept, and Continue goes on from the records: what was in flight since then runs again, and a goal session whose thread was not saved starts over.',
      'Nothing has been done to it but the one interrupt you asked for. If you are not sure it is stuck, keep waiting: the pause finishes by itself, also when this page or the UI is closed.',
    ],
    confirm: 'Force stop (unsaved work is lost)',
    cancel: 'Keep waiting',
    tip: `Kill ${name} and every model process it started, now.`,
    danger: true,
  };
}

// ------------------------------------------------------------------ Pause after round N
// pause-after.json in the records folder: run.py pauses once round N is over, before the next round's first node. It can
// be set, moved or cleared while the search runs.
export async function setPauseAfter(round) {
  try {
    await post('/api/run/pause-after', { config: configPath(), round });
    toast(round ? `The search pauses after round ${round}.` : 'The planned pause is cleared.');
    await refreshState();
    return true;
  } catch (error) {
    reportError(error);
    return false;
  }
}

// ------------------------------------------------------------------ Start research
// `run.py research` (the research flow): papers/ goes to the macOS Trash, then one researcher session keeps the top
// keep_top sources there with an index.md. Pause keeps the session; Continue research resumes it.
export function startResearch() {
  return askOnce(confirmResearch);
}

// Where the dialog's task comes from: the flow variable `task`, or the text it names (task: strip(texts.research_task)).
function taskSource(flow) {
  const variable = (flow.fields || []).find((item) => /\.variables\.task$/.test(item.path)) || null;
  const named = variable && typeof variable.value === 'string' ? variable.value.match(/texts\.([A-Za-z_]\w*)/) : null;
  if (named) return { path: `texts.${named[1]}`, text: true };
  return variable ? { path: variable.path, value: String(variable.value || '') } : null;
}

// The warnings of run.py check that are about the research flow: where they are (their `where`) is the flow, one of its
// steps, the researcher's entry under models, or a text the flow's variables or its steps use.
function researchWarnings(flow) {
  const places = [flow.path];
  for (const item of flow.fields || []) {
    for (const [, name] of String(item.value).matchAll(/texts\.([A-Za-z_]\w*)/g)) places.push(`texts.${name}`);
  }
  for (const node of flow.nodes || []) {
    for (const name of node.steps || []) {
      const step = stepOf(outline(), name);
      if (!step) continue;
      places.push(step.path, ...(step.texts || []).map((item) => `texts.${item.name}`));
      if (field(step, 'model')) places.push(`models.${field(step, 'model')}`);
    }
  }
  const inside = (where) => places.some((place) => where === place || String(where).startsWith(place + '.'));
  return ((store.plan && store.plan.warnings) || []).filter((item) => inside(item.where));
}

// The task the dialog starts from (read from the file; its final line break is kept apart) and keep_top.
async function researchDefaults(path, flow, source) {
  let task = source && !source.text ? source.value : '';
  if (source && source.text) task = String((await get('/api/workflow/text', { path, key: source.path })).text || '');
  const ending = task.endsWith('\n') ? '\n' : '';
  return { task: ending ? task.slice(0, -1) : task, ending, keep: Number(flow.variables && flow.variables.keep_top) || 10 };
}

// The inputs of the dialog and the exact prompt, which the runner renders (the page never fills placeholders itself).
function researchForm(path, step, defaults, model) {
  const taskArea = h('textarea', { id: 'researchTask', rows: '8', spellcheck: 'false' });
  taskArea.value = defaults.task;
  const keep = h('input', { type: 'number', id: 'keepTop', min: '1', step: '1', value: String(defaults.keep), style: { maxWidth: '8em' } });
  const models = modelPicker({ id: 'researchModel', names: modelChoices(model.backend, model.model), value: model.model });
  const efforts = (store.boot && store.boot.efforts) || ['low', 'medium', 'high', 'xhigh', 'max'];
  const effort = h('select', { id: 'researchEffort', style: { width: 'auto' } }, efforts.map((name) => h('option', { value: name, selected: name === model.effort }, name)));
  const promptBox = h('pre', { class: 'code wrap', tabindex: '0' }, 'Rendering…');
  const promptSize = h('span', null, '');
  const promptName = (String(field(step, 'prompt') || '').match(/texts\.([A-Za-z_]\w*)/) || [])[1] || 'research_prompt';
  let timer = null;
  const render = async () => {
    try {
      const shown = await post('/api/workflow/render', { path, text: promptName, values: { task: taskArea.value.trim(), keep_top: Number(keep.value) } });
      promptBox.textContent = shown.text;
      promptSize.textContent = ` (${fmt.int(shown.bytes)} bytes)`;
    } catch (error) {
      promptBox.textContent = `run.py could not render it: ${error.message}`;
    }
  };
  const later = () => { clearTimeout(timer); timer = setTimeout(render, 400); };
  taskArea.addEventListener('input', later);
  keep.addEventListener('input', later);
  render();
  return { taskArea, keep, models, effort, promptBox, promptSize, stop: () => clearTimeout(timer) };
}

// The notes of the dialog: what goes to the Trash, what else runs, what a paused session holds, the warnings.
function researchNotes(flow, session) {
  const papers = (researchInfo() || {}).papers || { items: 0, names: [] };
  const folder = papers.folder || '';
  const where = folderName(folder);
  const run = runOf() || {};
  const otherResearch = researchJob() || researchOutside() || (session && session.state === 'running' ? session : null);
  const sessionWarnings = session && session.state !== 'finished' ? session.warnings || [] : [];  // a finished session's are history
  const warned = [...researchWarnings(flow).map(warningLine), ...sessionWarnings];
  return [
    papers.items
      ? note('warn', h('strong', null, `${where}/ (${folder}) holds ${plural(papers.items, 'item')}${papers.bytes ? ` (${fmt.bytes(papers.bytes)})` : ''}: `),
        `${(papers.names || []).slice(0, 12).join(', ')}${papers.items > (papers.names || []).length ? ', …' : ''}. `,
        `They are moved to the macOS Trash, in one folder named "${where} removed <date and time>". Nothing is deleted: Finder's Put Back restores them. `
          + `If the Trash refuses, that folder stays next to ${where}/ and the research goes on.`)
      : note('info', `${where || 'papers'}/ holds nothing but .gitkeep: nothing is moved to the Trash.`),
    isLive() ? note('warn', h('strong', null, `A search is running in ${folderName(run.folder)}${run.now && run.now.round ? ` (round ${run.now.round}, ${nodeTitle(run.now.node)})` : ''}. `),
      `Its proposer reads ${where}/: a proposal that starts while research works sees a half-built library. Research starts anyway if you go on.`) : null,
    otherResearch ? note('warn', h('strong', null, 'Another research session is running and rebuilding papers/. '),
      'The two would remove or mix each other\'s papers. It starts anyway if you go on; pause the other one first to avoid that.') : null,
    session && session.state === 'paused' ? note('info', h('strong', null, `A paused research session (started ${fmt.time(fmt.epoch(session.started))}) holds a partial library. `),
      'Starting a new one moves it to the Trash too. To go on with it, use Continue research.') : null,
    warned.length ? note('warn', h('strong', null, `Warnings (${warned.length})`), bullets(warned),
      h('div', { class: 'small' }, 'None of them stops anything: they are what run.py check and the last session found that looks wrong.')) : null,
  ];
}

// Why the typed values cannot be used ('' when they can).
function researchProblem(form, modelName) {
  const top = Number(form.keep.value.trim());
  if (!form.taskArea.value.trim()) return `Task: enter what the ${modelName} should search for.`;
  if (!form.keep.value.trim() || !Number.isInteger(top) || top < 1) return 'Keep the top: enter a whole number from 1 up.';
  if (!form.models.value()) return 'Model: type a model name, or choose one from the list.';
  return '';
}

// What the dialog changed: the task, keep_top and the researcher's model and effort, as dotted paths of the file.
function researchChanges(form, defaults, source, flow, modelName, model) {
  const changes = {};
  if (source && form.taskArea.value !== defaults.task) changes[source.path] = form.taskArea.value + (source.text ? defaults.ending : '');
  const top = Number(form.keep.value.trim());
  if (top !== defaults.keep) {
    const at = (flow.fields || []).find((item) => /\.variables\.keep_top$/.test(item.path));
    changes[at ? at.path : `flows.${researchFlowName()}.variables.keep_top`] = top;
  }
  const chosen = form.models.value();
  if (chosen && chosen !== model.model) changes[`models.${modelName}.model`] = chosen;
  if (form.effort.value && form.effort.value !== model.effort) changes[`models.${modelName}.effort`] = form.effort.value;
  return changes;
}

async function confirmResearch() {
  if (!(await settleUnsaved('Start research'))) return;
  const path = configPath();
  // What runs now (a search, another research) and what run.py check says, for the warnings in the dialog.
  await Promise.all([refreshState().catch(() => {}), refreshPlan().catch(() => {})]);
  if (path !== configPath()) return;
  const step = researchStep();
  const flow = flowOf(outline(), researchFlowName());
  if (!flow || !step) {
    await openDialog({ title: 'This workflow file has no research flow', body: note('info', 'Start research runs the flow named research (run.py research). Add one to the workflow file (the shipped workflow.yaml has it), then try again.'),
      actions: [closeOnly] }).closed;
    return;
  }
  const source = taskSource(flow);
  let defaults;
  try {
    defaults = await researchDefaults(path, flow, source);
  } catch (error) {
    reportError(error);
    return;
  }
  const modelName = field(step, 'model');
  const model = modelOf(outline(), modelName) || {};
  const session = (researchInfo() || {}).session || null;
  const papers = (researchInfo() || {}).papers || { items: 0 };
  const startNew = Boolean(session && session.state !== 'finished');
  const form = researchForm(path, step, defaults, model);
  const said = h('div');
  const words = [BACKENDS[model.backend] || model.backend, field(step, 'ultracode') ? 'ultracode' : null, model.web_search === 'live' ? 'web search live' : 'no web search',
    field(step, 'network') ? 'shell network and WebFetch' : 'no network'].filter(Boolean).join(' · ');
  const lines = [
    standIn(modelName)
      ? note('info', h('strong', null, 'Offline. '), `The ${modelName} is a local stand-in program: nothing is sent to a provider and no usage limit is used.`)
      : note('warn', h('strong', null, 'This makes real model calls: '), `one long agent session of the ${modelName} through ${routeOf(modelName)}. It can run for a long time, uses tokens and counts against that account's usage limits.`),
    h('div', { class: 'field' }, h('label', { for: 'researchTask' }, 'Task'), form.taskArea,
      h('div', { class: 'field-help' }, `What the ${modelName} searches for: {task} of ${source && source.text ? source.path : 'the research prompt'}.`)),
    h('div', { class: 'field' }, h('label', { for: 'keepTop' }, 'Keep the top'), form.keep,
      h('div', { class: 'field-help' }, 'papers and open-source libraries, ranked together; only these are kept ({keep_top}).')),
    h('div', { class: 'field' }, h('label', { for: 'researchModel' }, `Model (models.${modelName})`),
      h('div', { class: 'row' }, form.models.element, h('span', { class: 'small' }, 'effort'), form.effort), h('div', { class: 'field-help' }, words)),
    ...researchNotes(flow, session),
    h('details', null, h('summary', { style: { cursor: 'pointer' } }, 'The exact prompt', form.promptSize), form.promptBox),
    said,
    h('p', { class: 'small muted' }, `Task, keep top and model are saved into ${configLabel()} first (${source ? source.path : 'the task'}, flows.${researchFlowName()}.variables.keep_top, models.${modelName}), so the file says what ran. `
      + `Runs \`run.py research --config ${configLabel()}${startNew ? ' --new' : ''}\` in the background; Pause keeps the session, and Continue research resumes it.`),
  ];
  const choice = await openDialog({
    title: 'Start research',
    body: h('div', { class: 'stack' }, lines.filter(Boolean)),
    actions: [
      { label: 'Cancel', tip: 'Close this dialog without doing anything.', value: null },
      {
        label: papers.items ? 'Move papers to the Trash and start research' : 'Start research', kind: 'danger', value: 'go',
        tip: `Save the values, move what ${folderName(papers.folder)}/ holds (but .gitkeep) to the Trash, then run \`run.py research\`.`,
        onClick: () => {
          const problem = researchProblem(form, modelName);
          if (problem) replace(said, note('bad', problem));
          return !problem;
        },
      },
    ],
  }).closed;
  form.stop();
  if (choice !== 'go' || path !== configPath()) return;
  if (!(await saveChanges(researchChanges(form, defaults, source, flow, modelName, model), 'Start research'))) return;
  try {
    await post('/api/job/start', { kind: 'research', config: path, new: startNew });
    toast('Research started. The Overview shows how it goes.');
    if (store.route.name !== 'overview' && !(store.route.name === 'settings' && unsavedEdits())) navigate('overview');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// Continue research: the paused (or force-stopped) session is resumed with its saved session id; nothing goes to the Trash.
export async function continueResearch() {
  const session = ((researchInfo() || {}).session) || null;
  const modelName = field(researchStep(), 'model');
  const ok = await confirmAction({
    title: 'Continue the research session?',
    lines: [
      session && session.message ? note('info', session.message) : null,
      `run.py research resumes the saved session (Claude Code --resume) with the continue text of the workflow file; nothing is moved to the Trash, and what the ${modelName || 'researcher'} already wrote stays.`,
      standIn(modelName) ? 'The researcher is a local stand-in: nothing is sent to a provider.' : 'This makes real model calls, until the session ends.',
    ].filter(Boolean),
    confirm: 'Continue research',
    tip: `Run \`run.py research --config ${configLabel()}\` in the background.`,
  });
  if (!ok) return;
  try {
    await post('/api/job/start', { kind: 'research', config: configPath(), new: false });
    toast('Research continued.');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// ------------------------------------------------------------------ Check setup and the offline demo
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
      const warned = lines.filter((line) => line.startsWith('Warning:')).length;
      if (current.status === 'finished') toast(`Check done${warned ? `, ${plural(warned, 'warning')}` : ''}. ` + (lines[0] || ''));
      else toast('Check could not finish. ' + (lines[lines.length - 1] || 'See the Console section.'), 'bad');
      break;
    }
    await refreshState();
    refreshPlan().catch(() => {});
  } catch (error) {
    reportError(error);
  }
}

export async function runDemo() {
  const rounds = h('input', { type: 'number', min: '1', max: '12', value: '3', id: 'demoRounds' });
  const problems = h('input', { type: 'number', min: '1', max: '4', value: '3', id: 'demoBatch' });
  const workers = h('input', { type: 'number', min: '1', max: '8', value: '3', id: 'demoWorkers' });
  const speed = h('select', { id: 'demoSpeed' },
    h('option', { value: '1' }, 'Watchable (about a minute with these defaults)'),
    h('option', { value: '3' }, 'Slow (three times as long; follow every step)'),
    h('option', { value: '0' }, 'Instant'));
  const ok = await confirmAction({
    title: 'Run the offline demo?',
    lines: [
      note('info', 'The demo copies the shipped workflow.yaml into a folder of its own and runs its flows there (run.py, the seed harness, the judge\'s texts and rules, and the OS sandbox when the codex CLI is installed), '
        + 'but replaces every model (the proposer, both base models, the judge and the researcher) with a small local program. '
        + 'Nothing is sent to any provider and no usage limit is used. The proofs and verdicts are canned text.'),
      h('p', null, 'It creates a new folder under runs/ui-demo/ with that copy of workflows/workflow.yaml (its models, folders and limits changed for the demo), its own problems (jobs/), a reference answer, papers and records, and selects it here. '
        + 'Start research there works the same way, with the local researcher.'),
      h('div', { class: 'field-grid' },
        h('div', { class: 'field' }, h('label', { for: 'demoRounds' }, 'Rounds'), rounds),
        h('div', { class: 'field' }, h('label', { for: 'demoBatch' }, 'Problems (every round evaluates all)'), problems),
        h('div', { class: 'field' }, h('label', { for: 'demoWorkers' }, 'Problems at once'), workers),
        h('div', { class: 'field' }, h('label', { for: 'demoSpeed' }, 'Speed'), speed)),
    ],
    confirm: 'Run demo',
    tip: 'Create the demo folder and start the offline search.',
  });
  if (!ok) return;
  try {
    const job = await post('/api/job/start', { kind: 'demo', rounds: Number(rounds.value), batch: Number(problems.value), workers: Number(workers.value), speed: Number(speed.value) });
    await reloadConfigs();
    await selectConfig(job.config);
    navigate('overview');
    toast('Demo started.');
  } catch (error) {
    reportError(error);
  }
}
