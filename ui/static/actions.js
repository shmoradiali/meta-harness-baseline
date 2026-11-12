// What the user can start from the page: Start search and Continue (one dialog, which names a new run), Pause and Force
// stop (and the one main button that offers them), Cancel run, Pause after round, Start research and Continue research,
// Check setup and the offline demo.
// The UI is a window and a remote control: it starts run.py as detached jobs, passes on one interrupt when asked, and
// never stops anything on its own.

import { get, post, ApiError } from './api.js';
import { h, toast, reportError, confirmAction, openDialog, note, fmt, replace, modelPicker, plural, bullets, withCommand } from './ui.js';
import {
  store, configPath, configLabel, outline, shipped, navigate, selectConfig, reloadContext, reloadConfigs, refreshState, refreshPlan, unsavedEdits, folderName,
  searchFlow, roundsPlanned, runOf, runPhase, isLive, searchJob, outsideSearch, nodeTitle, pausingOf, lateAfterWords, interruptionText,
  standIn, routeOf, offlineDemo, providerRoutes, researchInfo, researchJob, researchOutside, researchFlowName, researchStep, modelChoices,
  nextWords, callWords, oldFormatNotes, moreRoundsWords, pauseWords, mainAction, runFolderField, runsFolderOf, placeOf, sessionWarnings,
} from './store.js';
import { flowOf, stepOf, modelOf, field, modelsOfFlow, searchFlowName, BACKENDS, EFFORTS, offeredEfforts, SUB_AGENTS_WORDS } from './flow.js';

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

// ------------------------------------------------------------------ Cancel run
// Cancel ends the search's run for good (paused, blocked, interrupted, stopped or finished): the server writes
// cancelled.json into its folder, and nothing is moved or deleted. The run stays in the runs folder with all its records
// (History shows it; only its Delete there moves it to the archive), the search does not continue it, and the next Start
// begins a new run under a new name. Not while a run.py works in it: pause it first.
export async function cancelRun() {
  if (isLive()) { toast('The search is running: pause it first, then cancel it.', 'bad'); return; }
  const run = runOf() || {};
  if (run.cancelled) { toast('This run is cancelled already: Start a new run begins one under a new name.'); return; }
  if (!run.exists && run.format !== 1) { toast('There is no run to cancel: Start search begins a new one.', 'bad'); return; }
  const name = folderName(run.folder) || 'the records folder';
  const place = placeOf(run.folder);
  const done = run.after_round || 0;
  const choice = await openDialog({
    title: `Cancel the run ${name}?`,
    body: h('div', { class: 'stack' },
      note('info', h('strong', null, `It stays in ${place} with all its records `), '(History shows it): nothing is moved or deleted.'),
      h('p', null, `${done ? `It has finished ${plural(done, 'round')}. ` : 'It has no finished round. '}The search will not continue it: `
        + 'the next Start begins a new run under a new name you choose, from round 1, with the instances and settings as they are then.'),
      h('p', { class: 'small muted' }, `To remove it from the runs folder later, use Delete on the History page: that moves its folder to archive/deleted-runs/.`)),
    actions: [
      { label: 'Keep the run', tip: 'Close this dialog without changing anything.', value: null },
      { label: 'Cancel run', kind: 'danger', value: 'go', tip: `Mark ${name} as cancelled (cancelled.json in its folder). Nothing is moved or deleted.` },
    ],
  }).closed;
  if (choice !== 'go') return;
  try {
    const answer = await post('/api/run/cancel', { config: configPath() });
    toast(`${name} is cancelled: it stays in ${placeOf((answer && answer.folder) || run.folder)} (History). Start a new run begins one under a new name.`);
  } catch (error) {
    reportError(error);
  }
  await refreshState().catch(() => {});
  await refreshPlan().catch(() => {});
}

// ------------------------------------------------------------------ the name of a new run
// A new run gets a folder of its own in the runs folder (the folder that holds folders.run), under a name the Start dialog
// asks for. A name that differs from the current folder's is saved first: folders.run = the same prefix + the name
// ("../runs/" + "tcs3"). The name of a run of the runs folder is taken (/api/runs lists them), the current folder's
// included when it holds a run (cancelled, or of the old format): only a folder that holds no run is started in.
const RUN_NAME = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;

// The first name after `current` that no run has: its trailing number plus one (tcs2 -> tcs3, run09 -> run10), else -2, -3, ...
// `taken` holds the names in lower case (see runNameField).
function freeName(current, taken) {
  const base = current || 'run';
  const found = base.match(/^(.*?)(\d+)$/);
  const stem = found ? found[1] : `${base}-`;
  const width = found ? found[2].length : 1;
  let number = found ? Number(found[2]) : 1;
  let name = '';
  do {
    number += 1;
    name = stem + String(number).padStart(width, '0');
  } while (taken.has(name.toLowerCase()));
  return name;
}

// The Run name field: { element, value(), problem() ('' when the name can be used), changes() (what to save first, {} for
// none) }, or null when the workflow file names no folders.run. `runs` is the /api/runs answer, null when it failed (`failed`
// says why); `onInput` runs when the name changes.
function runNameField(phase, run, runs, failed, onInput) {
  const entry = runFolderField();
  if (!entry || typeof entry.value !== 'string' || !entry.value.trim()) return null;
  const value = entry.value.trim().replace(/[\\/]+$/, '');
  const prefix = value.slice(0, value.lastIndexOf('/') + 1);
  const current = folderName(run.folder) || value.slice(prefix.length);
  const parent = (runs && runs.parent) || runsFolderOf(run.folder || entry.resolved);
  const names = ((runs && runs.runs) || []).map((item) => item.name);
  // Names are compared without their letter case: on the disk of a Mac, TCS2 is the folder tcs2.
  const key = (name) => name.toLowerCase();
  const taken = new Set(names.map(key));
  // The current folder is started in only while it holds no run.
  if (phase === 'none') taken.delete(key(current));
  else taken.add(key(current));
  // The other folders the file names (the research flow's records, the problems, ...): a run there would mix its records in.
  const fields = ((outline().sections.folders || {}).fields || []).filter((item) => item.key !== 'run' && item.resolved);
  const others = new Map(fields.filter((item) => runsFolderOf(item.resolved) === parent).map((item) => [key(folderName(item.resolved)), item]));
  const placeFor = (name) => placeOf(parent ? `${parent}/${name}` : name);
  // A typed name as the run that has it spells it (TCS4 is tcs4).
  const spelled = (typed) => [...names, current].find((item) => key(item) === key(typed)) || typed;
  const input = h('input', { type: 'text', id: 'runName', spellcheck: 'false', autocomplete: 'off', style: { maxWidth: '22em' },
    value: phase === 'none' ? current : freeName(current, new Set([...taken, ...others.keys()])) });
  const where = h('div', { class: 'field-help' });
  const name = () => input.value.trim();
  const say = () => {
    const changed = name() && name() !== current;
    replace(where, changed
      ? `Its records go to ${placeFor(name())}: folders.run is saved as ${prefix + name()} into the workflow file first, then the search starts.`
      : `Its records go to ${placeFor(current)} (folders.run). Another name starts it in a new folder there: folders.run is saved first.`,
    names.length ? ` Runs there now: ${names.join(', ')} (History).` : null);
  };
  input.addEventListener('input', () => { say(); onInput(); });
  say();
  return {
    element: h('div', { class: 'field' }, h('label', { for: 'runName' }, 'Run name'), input, where,
      failed ? note('warn', `The runs of ${placeOf(parent) || 'the runs folder'} could not be listed (${failed}): choose a name that no run has.`) : null),
    value: name,
    problem() {
      const typed = name();
      if (!typed) return 'Run name: enter a name for the new run (it names its folder).';
      if (!RUN_NAME.test(typed)) return 'Run name: use letters, digits, ".", "_" and "-", starting with a letter or a digit.';
      if (taken.has(key(typed))) {
        const same = spelled(typed);
        return `Run name: ${placeFor(same)} holds a run already (History lists it${same !== typed ? '; letter case does not count' : ''}). Choose another name.`;
      }
      // The file's own folders.run is never refused here: only a new name is checked against the other folders.
      const other = others.get(key(typed));
      if (other && key(typed) !== key(current)) return `Run name: ${placeFor(folderName(other.resolved))} is the folder of ${other.path}. Choose another name.`;
      return '';
    },
    changes: () => (name() !== current ? { [entry.path]: prefix + name() } : {}),
  };
}

// The seed harness of a new run (the flow variable seed_harness): round 1's Propose copies the folder named here, or, with no
// seed, the proposer writes the first harness from the papers and the problems. { element, problem(), changes() }.
// null where the file has no such variable.
function seedField(onInput) {
  const entry = ((searchFlow() && searchFlow().fields) || []).find((item) => /\.variables\.seed_harness$/.test(item.path));
  if (!entry) return null;
  const current = typeof entry.value === 'string' ? entry.value.trim() : '';
  const mode = h('select', { id: 'seedMode', style: { width: 'auto' } },
    h('option', { value: 'seed', selected: Boolean(current) }, 'Start from a seed harness (round 1 copies it)'),
    h('option', { value: 'none', selected: !current }, 'No seed: the proposer writes the first harness'));
  const folder = h('input', { type: 'text', id: 'seedFolder', spellcheck: 'false', autocomplete: 'off', value: current || '../seeds/goal',
    placeholder: 'a folder with harness.py, relative to the workflow file', style: { minWidth: '18em' } });
  const sync = () => { folder.hidden = mode.value === 'none'; if (onInput) onInput(); };
  mode.addEventListener('change', sync);
  folder.addEventListener('input', sync);
  folder.hidden = !current;
  const value = () => (mode.value === 'none' ? '' : folder.value.trim());
  return {
    element: h('div', { class: 'field' }, h('label', { for: 'seedMode' }, 'Seed harness'), h('div', { class: 'row' }, mode, folder),
      h('div', { class: 'field-help' }, `Saved as ${entry.path}. With a seed, round 1's Propose copies it; with none, a proposer session writes the first harness from the papers and the problems.`)),
    problem: () => (mode.value === 'seed' && !folder.value.trim() ? 'Seed harness: name the folder of the seed harness, or choose "No seed".' : ''),
    changes: () => (value() !== current ? { [entry.path]: value() } : {}),
  };
}

// The "Pause after round" field: { element, value(): null (empty), NaN (not a whole number from 1) or N }.
function pauseField(total, done, onInput) {
  const input = h('input', { type: 'number', min: String(done + 1), step: '1', id: 'pauseAfter', placeholder: total ? `empty: run all ${total} rounds` : 'empty: run to the end',
    style: { maxWidth: '16em' }, oninput: onInput });
  return {
    element: h('div', { class: 'field' }, h('label', { for: 'pauseAfter' }, 'Pause after round'), input,
      h('div', { class: 'field-help' }, `Empty: run ${total ? `all ${total} rounds` : 'to the end'}. A number N pauses the search ${pauseWords()} `
        + '(--pause-after N); Continue goes on from there. The Overview can set, move or clear it while the search runs.')),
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
  if (phase === 'cancelled') {
    const at = fmt.epoch((run.cancelled || {}).at);
    return note('info', h('strong', null, `${records} was cancelled${at ? ` at ${fmt.time(at)}` : ''}. `), ask.unnamed ? `It stays in ${placeOf(run.folder)} (History).`
      : `It stays in ${placeOf(run.folder)} (History) and is not continued: Start begins a new run from round 1 under the name below.`);
  }
  if (phase === 'paused') {
    return note('info', h('strong', null, `Paused after round ${done}${total ? ` of ${total}` : ''}. `), now.message || '',
      h('div', { class: 'small' }, `Continue goes on with this run in ${records}. For a new run instead, use Cancel run on the Overview: the run stays in History, and Start a new run asks for the new one's name.`));
  }
  if (phase === 'blocked') {
    // run.py's own message ends with what to do ("Fix it, then Continue runs that step again."): said once.
    return note('warn', h('strong', null, 'Paused: blocked. '), now.message || 'A step could not run.', /Continue/.test(now.message || '') ? '' : ' Continue runs that step again.',
      (now.blocked || []).length > 1 ? bullets(now.blocked.map((item) => `${item.step}${item.item ? ` (${item.item})` : ''}: ${item.message}`)) : null);
  }
  if (phase === 'interrupted') {
    return note('warn', h('strong', null, `Paused in round ${now.round}: ${interruptionText(now)}. `),
      'Everything is saved: every session that was running (a Claude Code session, a Codex thread) and its working folder. '
      + 'Continue goes on from the records: nothing that finished runs again, and each of those sessions is resumed where it stopped.');
  }
  if (phase === 'stopped') {
    return note('warn', h('strong', null, `run.py stopped in round ${now.round} without pausing. `),
      'now.json still says running, but no run.py works on the folder (the process was killed). Continue goes on from the markers: finished work is not repeated, and a session that was running is resumed.');
  }
  if (ask.more) {
    return [note('info', h('strong', null, `Finished: all ${plural(now.round || done, 'round')} are done. `), moreRoundsWords(now.round || done)),
      h('div', { class: 'field' }, h('label', { for: 'moreRounds' }, 'Rounds in this run'), ask.roundsInput)];
  }
  return phase === 'none' ? h('p', null, `${records} holds no run yet: Start begins round 1 there, or under another name you give below.`) : null;
}

// A run that is not continued (cancelled, or of the old format) when the workflow file has no folders.run the page can change:
// no name can be given to a new run here, and Start runs run.py search in the records folder as it is. Said, never refused;
// Settings gives the search a records folder of its own first.
function unnamedNote(phase, run) {
  const place = placeOf(run.folder);
  return note('warn', h('strong', null, 'No name for a new run can be set here: '), 'this workflow file has no folders.run that the page can change. ',
    phase === 'cancelled' ? `Start runs run.py search in ${place}, which continues the cancelled run (run.py warns about it).`
      : `Start begins a new run in ${place} itself, beside the old run's files (they stay as they are).`,
    ' For a new run in a folder of its own, set the search\'s records folder in Settings first (Edit in Settings).');
}

// A note about what changed in the file since the last start (never blocking), and the warnings of run.py check. A new run
// (`fresh`: the run in the records folder is not continued) has no last start, so the note is left out. A new run in another
// folder (`elsewhere`: under a new name) also leaves out what run.py check says about the records folder and about the steps
// changed since its last start: that is about the run there, not the new one, whose folder run.py checks when it starts.
function planNotes(plan, run, fresh, elsewhere) {
  const notes = [];
  const changed = (!fresh && plan && plan.changed_since_last_start) || [];
  if (changed.length) {
    notes.push(note('info', h('strong', null, 'Changed since the last start (a note): '), changed.length === 1 ? changed[0] : '',
      changed.length > 1 ? bullets(changed) : null,
      h('div', { class: 'small' }, 'Finished steps keep what they ran with; the steps still to run use the file as it is now.')));
  }
  const name = searchFlowName(outline());
  const search = `flows.${name}`;
  const about = (item, part) => item.where === `${search}.${part}` || String(item.where || '').startsWith(`${search}.${part}.`);
  // run.py check names the flows each warning is about (`flows`): the search's own are shown here, the others are counted.
  // A warning of an older run.py that names none is shown.
  const ours = (item) => !Array.isArray(item.flows) || item.flows.includes(name);
  const all = ((plan && plan.warnings) || []).filter(ours);
  const others = ((plan && plan.warnings) || []).length - all.length;
  const found = elsewhere ? all.filter((item) => !about(item, 'records') && !about(item, 'nodes')) : all;
  // run.py check warns about a run of the old format too, in its own words: the page's sentence is then left out.
  const told = found.some((item) => /run of the old format/.test(item.text));
  const old = oldFormatNotes(run);
  const warnings = [...(told ? [] : old.map(({ text, command }) => withCommand(text, command, 'the import command'))), ...found.map(warningLine)];
  if (warnings.length) {
    // The runner's own sentence is not copyable: its command is offered below the list.
    const command = told ? (old.find((item) => item.command) || {}).command : '';
    notes.push(note('warn', h('strong', null, `Warnings (${warnings.length})`), bullets(warnings),
      command ? withCommand('To import the old run:', command, 'the import command') : null,
      h('div', { class: 'small' }, 'None of them stops anything: they are what run.py check found that looks wrong.')));
  }
  // What was left out (the page's own note says what the runner says of a run of the old format).
  const left = all.filter((item) => !found.includes(item) && !/run of the old format/.test(item.text)).length;
  if (left) {
    notes.push(h('p', { class: 'small muted' }, `Left out: ${plural(left, 'warning')} of run.py check about ${placeOf(run.folder)} and the run there, `
      + 'which is not continued. run.py checks the new run\'s folder when it starts and records what it finds there.'));
  }
  if (others) notes.push(h('p', { class: 'small muted' }, `${others} more about other flows: Settings lists them.`));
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
  const badName = ask.name ? ask.name.problem() : '';
  if (badName) return badName;
  const badSeed = ask.seed ? ask.seed.problem() : '';
  if (badSeed) return badSeed;
  const typed = ask.pause.value();
  if (Number.isNaN(typed)) return 'Pause after round: enter a whole number of rounds from 1 up, or leave it empty.';
  if (ask.more) {
    const wanted = Number(ask.roundsInput.value);
    if (!Number.isInteger(wanted) || wanted <= ask.done) return `Rounds in this run: enter a whole number above ${ask.done}.`;
  }
  if (typed && typed <= ask.done) return `Round ${typed} is already complete. Enter a later round, or leave the field empty.`;
  return '';
}

// After the dialog: the new run's folder (folders.run) or the new number of rounds goes into the file first, then the job
// starts. run.py reads the file when it starts, so it begins in the folder just saved.
async function sendStart(path, ask) {
  const renamed = { ...(ask.name ? ask.name.changes() : {}), ...(ask.seed ? ask.seed.changes() : {}) };
  if (Object.keys(renamed).length && !(await saveChanges(renamed, 'Start a new run'))) return;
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
    const started = ask.name ? `Search started: the run ${ask.name.value()}.` : 'Search started.';
    toast((ask.goesOn ? 'Search continued.' : started) + (typed ? ` It pauses after round ${typed}.` : '') + (kept ? ' Your unsaved edits are still in the form.' : ''));
    if (!kept) navigate('overview');  // Leaving Settings would ask to discard the edits the user chose to keep.
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// The phases in which Start begins a new run: no run in the records folder yet, or one that is not continued (cancelled,
// or of the old format). The dialog then asks for the run's name.
const STARTING = ['none', 'old', 'cancelled'];

async function confirmStart() {
  const before = runPhase();
  if (!(await settleUnsaved(STARTING.includes(before) ? 'Start search' : 'Continue'))) return;
  const path = configPath();
  const plan = await refreshPlan().catch((error) => ({ ok: false, error: error.message }));
  await refreshState().catch(() => {});
  if (path !== configPath()) return;  // Another file was selected while run.py was checking this one.
  const phase = runPhase();
  const run = runOf() || {};
  if (phase === 'broken' || (plan && plan.ok === false)) return showUnreadable(plan);
  if (phase === 'running') return showRunning();
  const starting = STARTING.includes(phase);
  // A new run is named, and the names of the runs of the runs folder are taken.
  let runs = null;
  let failed = '';
  if (starting) {
    try {
      runs = await get('/api/runs', { config: path });
    } catch (error) {
      failed = error.message || String(error);
    }
    if (path !== configPath()) return;
  }
  const total = roundsPlanned();
  const more = phase === 'finished';
  const ask = { phase, total, more, records: folderName(run.folder) || 'its records folder' };
  const said = h('div');
  let opened = null;
  // The title names the run, as typed.
  const heading = () => (ask.goesOn ? (more ? 'Continue with more rounds' : `Continue the search in ${ask.records}`)
    : `Start a new run: ${ask.name ? ask.name.value() || '…' : ask.records}`);
  const retitle = () => {
    if (!opened) return;
    opened.dialog.setAttribute('aria-label', heading());
    const title = opened.dialog.querySelector('h2');
    if (title) title.textContent = heading();
  };
  ask.name = starting ? runNameField(phase, run, runs, failed, () => { replace(said); retitle(); }) : null;
  // A run that is not continued (cancelled, or of the old format) is followed by a new run under a new name. Without a
  // folders.run the page can change there is no name field: Start then runs run.py search in the records folder as it is.
  ask.seed = starting && (phase === 'none' || phase === 'cancelled' || phase === 'old') ? seedField(() => replace(said)) : null;
  ask.unnamed = (phase === 'cancelled' || phase === 'old') && !ask.name;
  ask.goesOn = !starting || (ask.unnamed && phase === 'cancelled');  // run.py goes on with the run in the records folder
  const fresh = !ask.goesOn && phase !== 'none';  // round 1 of a new run runs next, not the next step of the run in the folder
  ask.done = ask.goesOn ? run.after_round || 0 : 0;
  ask.pause = pauseField(more ? 0 : total, ask.done, () => replace(said));  // with more rounds the total is the number typed below
  ask.roundsInput = more ? h('input', { type: 'number', id: 'moreRounds', min: String(ask.done + 1), step: '1', value: String(Math.max(total, ask.done) + 1), style: { maxWidth: '10em' } }) : null;
  const next = nextWords(fresh);
  const lines = [phaseNote(phase, run, ask), ask.unnamed ? unnamedNote(phase, run) : null, ask.name ? ask.name.element : null,
    ask.seed && !ask.goesOn ? ask.seed.element : null,
    next ? h('p', null, next) : null, ask.pause.element, said, ...planNotes(plan, run, fresh, fresh && Boolean(ask.name)), costNote(),
    h('p', { class: 'small muted' }, `Runs \`run.py search --config ${configLabel()}\` in the background. Pause (stop and save) pauses it at any time with everything saved; Continue goes on from there.`)];
  opened = openDialog({
    title: heading(),
    body: h('div', { class: 'stack' }, lines.flat().filter(Boolean)),
    actions: [
      { label: 'Cancel', tip: 'Close this dialog without doing anything.', value: null },
      ask.unnamed ? { label: 'Edit in Settings', tip: 'Open Settings, to give the search a new records folder (folders.run) first.', value: 'settings' } : null,
      {
        label: ask.goesOn ? 'Continue' : 'Start a new run', kind: 'primary', value: 'go',
        tip: `Run \`run.py search --config ${configLabel()}\` in the background.`,
        onClick: () => {
          const problem = startProblem(ask);
          if (problem) replace(said, note('bad', problem));
          return !problem;
        },
      },
    ].filter(Boolean),
  });
  const choice = await opened.closed;
  if (choice === 'settings') navigate('settings');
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
      'run.py is interrupted once: no new step or run starts, and the running ones get runner.retries.pause_grace_seconds to save themselves (goal threads, working folders, finished calls). Then it exits by itself.',
      'Continue goes on from the records: finished work is not repeated, and every session that was running (a goal\'s thread too) is resumed where it stopped, in its working folder. A new session starts only when the old one is gone, with a warning.',
      `The UI never kills run.py by itself. If saving takes longer than ${lateAfterWords()}, the page offers Force stop, which asks first.`,
    ],
  },
  research: {
    noun: 'research', program: 'run.py research',
    running: () => ({ job: researchJob(), outside: researchOutside() }),
    nothing: 'No research of this workflow file is running, so there is nothing to pause here.',
    sent: 'The pause was sent already: run.py research is saving the session and exits by itself.',
    pausing: 'Pausing the research: it is saving the session…',
    explain: () => [
      'run.py research is interrupted once: it saves the session and exits by itself. The papers folder keeps what was downloaded so far; Continue research resumes the session.',
      `The UI never kills it by itself; if saving takes longer than ${lateAfterWords()}, the card offers Force stop.`,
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
    case 'new':  // the run was cancelled: it stays as it is, and a new one gets a name and a folder of its own
      return { label: 'Start a new run', icon: 'play', kind: 'primary', onClick: startSearch,
        tip: 'Begin a new run from round 1 under a new name (`run.py search` in a new folder of the runs folder). You name it and see what runs first.' };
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
        : 'Everything saved before is kept, and Continue goes on from the records: a session that was running is resumed where its CLI last saved it. Only one whose id was never saved (the CLI ended before it named one) begins as a new session, with a warning.',
      'It got only the one interrupt you asked for. If you are not sure it is stuck, keep waiting: the pause finishes by itself, even with this page or the UI closed.',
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
// `run.py research` (the research flow): papers/ goes to the archive, then one researcher session keeps the top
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

// The warnings of run.py check that are about the research flow. A warning names the flows it is about (`flows`); one from
// an older run.py that names none is about the research flow when where it is (its `where`) is the flow, one of its steps,
// the researcher's entry under models, or a text the flow's variables or its steps use.
function researchWarnings(flow) {
  const all = (store.plan && store.plan.warnings) || [];
  const name = researchFlowName();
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
  return all.filter((item) => (Array.isArray(item.flows) ? item.flows.includes(name) : inside(item.where)));
}

// The task the dialog starts from (read from the file; its final line break is kept apart) and keep_top.
async function researchDefaults(path, flow, source) {
  let task = source && !source.text ? source.value : '';
  if (source && source.text) task = String((await get('/api/workflow/text', { path, key: source.path })).text || '');
  const ending = task.endsWith('\n') ? '\n' : '';
  return { task: ending ? task.slice(0, -1) : task, ending, keep: Number(flow.variables && flow.variables.keep_top) || 10 };
}

// The efforts the dialog offers: low to max for every model; for a Codex model, those of them its own levels hold, as this
// machine's Codex lists them (the boot data's model_efforts).
function effortsFor(program, name) {
  const boot = store.boot || {};
  const own = program === 'codex' ? offeredEfforts((boot.model_efforts || {})[name]) : [];
  if (own.length) return own;
  const listed = offeredEfforts((boot.efforts_by_backend || {})[program]);
  return listed.length ? listed : EFFORTS;
}

// The effort kept when the list changes: the chosen one while it is offered, else max (also for a file that says ultra, which
// the dialog does not offer), else the highest one offered.
const effortIn = (list, wanted) => (list.includes(wanted) ? wanted : list.includes('max') ? 'max' : list[list.length - 1] || '');

// What fast mode (models.<name>.fast) is in each program. Claude Code's draws on the account's usage credits (extra usage), not on
// the plan's own allowance (its picker: "Draws from usage credits at a higher rate").
const FAST_WORDS = {
  codex: 'service tier Fast: about 2x speed, more usage',
  claude: 'fast mode, Opus models only: it draws on usage credits (extra usage) where the account has them on, else it stays off',
};

// The inputs of the dialog and the exact prompt, which the runner renders (the page never fills placeholders itself).
function researchForm(path, step, defaults, model) {
  const taskArea = h('textarea', { id: 'researchTask', rows: '8', spellcheck: 'false' });
  taskArea.value = defaults.task;
  const keep = h('input', { type: 'number', id: 'keepTop', min: '1', step: '1', value: String(defaults.keep), style: { maxWidth: '8em' } });
  // The program that runs the researcher: Claude Code (Anthropic's models) or Codex (OpenAI's models). Choosing the other one
  // lists that program's models; Start saves models.<researcher>.backend and .command with the model.
  const firstBackend = model.backend || 'claude';
  const backend = h('select', { id: 'researchBackend', style: { width: 'auto' } },
    Object.keys(BACKENDS).map((key) => h('option', { value: key, selected: key === firstBackend }, `${BACKENDS[key]} (${key === 'codex' ? 'OpenAI' : 'Anthropic'})`)));
  const effort = h('select', { id: 'researchEffort', style: { width: 'auto' } });
  const pickerBox = h('span');
  let picker = null;
  // An effort of the file that the dialog does not offer (ultra): Start saves the one chosen here instead, and says so.
  const effortNote = h('div', { class: 'field-help', id: 'researchEffortNote' });
  const sayEffort = () => {
    const kept = model.effort && !EFFORTS.includes(model.effort) && effort.value !== model.effort;
    effortNote.textContent = kept ? `models.${field(step, 'model')}.effort is ${model.effort} in the file, which this dialog does not offer (it offers low to max): `
      + `Start research saves ${effort.value}. For Codex's sub-agents, use the Sub-agents switch.` : '';
    effortNote.hidden = !effortNote.textContent;
  };
  effort.addEventListener('change', sayEffort);
  // The efforts follow the program and the model (effortsFor); the chosen one stays while it is offered (effortIn).
  const fillEfforts = (wanted) => {
    const list = effortsFor(backend.value, picker ? picker.value() : '');
    const chosen = effortIn(list, wanted);
    replace(effort, list.map((name) => h('option', { value: name, selected: name === chosen }, name)));
    effort.value = chosen;
    sayEffort();
  };
  const pickFor = (name, value) => {
    picker = modelPicker({ id: 'researchModel', names: modelChoices(name, value), value, onChange: () => fillEfforts(effort.value) });
    replace(pickerBox, picker.element);
  };
  pickFor(firstBackend, model.model);
  fillEfforts(model.effort);
  backend.addEventListener('change', () => {
    const names = modelChoices(backend.value, '');
    pickFor(backend.value, backend.value === firstBackend ? model.model : (names[0] || ''));
    fillEfforts(effort.value);
  });
  const models = { element: pickerBox, value: () => (picker ? picker.value() : '') };
  // Fast mode (models.<researcher>.fast), Codex's sub-agents (models.<researcher>.sub_agents, Codex only) and the step's
  // ultracode (Claude Code only), as the file has them until changed here.
  const fast = h('input', { type: 'checkbox', id: 'researchFast', checked: field(model, 'fast') === true });
  fast.checked = field(model, 'fast') === true;  // the property, not only the attribute: the change is worked out from it
  const subAgents = h('input', { type: 'checkbox', id: 'researchSubAgents', checked: field(model, 'sub_agents') === true });
  subAgents.checked = field(model, 'sub_agents') === true;
  const ultracode = h('input', { type: 'checkbox', id: 'researchUltracode', checked: Boolean(field(step, 'ultracode')) });
  ultracode.checked = Boolean(field(step, 'ultracode'));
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
  return { taskArea, keep, backend, models, effort, effortNote, fast, subAgents, ultracode, promptBox, promptSize, stop: () => clearTimeout(timer) };
}

// The notes of the dialog: what goes to the archive, what else runs, what a paused session holds, the warnings.
function researchNotes(flow, session) {
  const papers = (researchInfo() || {}).papers || { items: 0, names: [] };
  const folder = papers.folder || '';
  const where = folderName(folder);
  const run = runOf() || {};
  const otherResearch = researchJob() || researchOutside() || (session && session.state === 'running' ? session : null);
  const warned = [...researchWarnings(flow).map(warningLine), ...sessionWarnings(session)];
  return [
    papers.items
      ? note('warn', h('strong', null, `${where}/ (${folder}) holds ${plural(papers.items, 'item')}${papers.bytes ? ` (${fmt.bytes(papers.bytes)})` : ''}: `),
        `${(papers.names || []).slice(0, 12).join(', ')}${papers.items > (papers.names || []).length ? ', …' : ''}. `,
        `They are moved to the archive, into a folder named by the date and time. Nothing is deleted: the Library page lists the archived libraries and brings one back. `)
      : note('info', `${where || 'papers'}/ holds nothing but .gitkeep: nothing is moved to the archive.`),
    isLive() ? note('warn', h('strong', null, `A search is running in ${folderName(run.folder)}${run.now && run.now.round ? ` (round ${run.now.round}, ${nodeTitle(run.now.node)})` : ''}. `),
      `Its proposer reads ${where}/: a proposal that starts while research works sees a half-built library. Research starts anyway if you go on.`) : null,
    otherResearch ? note('warn', h('strong', null, 'Another research session is running and rebuilding papers/. '),
      'The two would remove or mix each other\'s papers. It starts anyway if you go on; pause the other one first to avoid that.') : null,
    session && session.state === 'paused' ? note('info', h('strong', null, `A paused research session (started ${fmt.time(fmt.epoch(session.started))}) holds a partial library. `),
      'Starting a new one archives it too. To go on with it, use Continue research.') : null,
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

// What the dialog changed: the task, keep_top, the researcher's program, model, effort, fast mode and (Codex) sub-agents, and
// the step's ultracode (Claude Code), as dotted paths of the file.
function researchChanges(form, defaults, source, flow, modelName, model, step) {
  const changes = {};
  if (source && form.taskArea.value !== defaults.task) changes[source.path] = form.taskArea.value + (source.text ? defaults.ending : '');
  const top = Number(form.keep.value.trim());
  if (top !== defaults.keep) {
    const at = (flow.fields || []).find((item) => /\.variables\.keep_top$/.test(item.path));
    changes[at ? at.path : `flows.${researchFlowName()}.variables.keep_top`] = top;
  }
  const program = form.backend.value;
  if (program && program !== (model.backend || 'claude')) {
    changes[`models.${modelName}.backend`] = program;
    changes[`models.${modelName}.command`] = [program];
  }
  const chosen = form.models.value();
  if (chosen && chosen !== model.model) changes[`models.${modelName}.model`] = chosen;
  if (form.effort.value && form.effort.value !== model.effort) changes[`models.${modelName}.effort`] = form.effort.value;
  if (form.fast.checked !== (field(model, 'fast') === true)) changes[`models.${modelName}.fast`] = form.fast.checked;
  // Sub-agents are Codex's: with Claude Code the model keeps what it has (run.py ignores it there).
  if (program === 'codex' && form.subAgents.checked !== (field(model, 'sub_agents') === true)) changes[`models.${modelName}.sub_agents`] = form.subAgents.checked;
  // Ultracode is Claude Code's: with Codex the step's ultracode is saved as false (Codex ignores it, and run.py would warn about it
  // in every session).
  if (program === 'claude' && form.ultracode.checked !== Boolean(field(step, 'ultracode'))) changes[`${step.path}.ultracode`] = form.ultracode.checked;
  if (program === 'codex' && Boolean(field(step, 'ultracode'))) changes[`${step.path}.ultracode`] = false;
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
  // What the chosen program gives the session (fast mode in both, sub-agents in Codex only, ultracode in Claude Code only); it
  // follows the Program choice and the switches.
  const wordsOf = (program) => [BACKENDS[program] || program, form.fast.checked ? 'fast mode' : null,
    form.subAgents.checked && program === 'codex' ? 'sub-agents' : null,
    form.ultracode.checked && program === 'claude' ? 'ultracode' : null,
    model.web_search === 'live' ? 'web search live' : 'no web search',
    field(step, 'network') ? (program === 'claude' ? 'shell network and WebFetch' : 'shell network') : 'no network'].filter(Boolean).join(' · ');
  const words = h('span', null, wordsOf(form.backend.value));
  const route = h('span', null, routeOf(modelName));
  const fastWords = h('span', { class: 'small muted' });
  const ultracodeRow = h('div', { class: 'row' }, h('label', { class: 'switch' }, form.ultracode, h('span', null, 'Ultracode')),
    h('span', { class: 'small muted' }, `sub-agents (Claude Code's Agent and Workflow tools): the line \`ultracode\` goes first in the prompt (${step.path}.ultracode)`));
  // With Codex the step's ultracode is saved as false (researchChanges): Codex ignores it; its sub-agents are the Sub-agents box.
  const codexUltracode = h('div', { class: 'field-help', id: 'researchCodexUltracode' },
    `${step.path}.ultracode is saved as false: it is Claude Code's, and Codex ignores it (Codex's own are Sub-agents).`);
  // Codex's sub-agents (models.<researcher>.sub_agents); with Claude Code the model keeps its setting, which Claude Code ignores.
  const subAgentsRow = h('div', { class: 'row' }, h('label', { class: 'switch' }, form.subAgents, h('span', null, 'Sub-agents')),
    h('span', { class: 'small muted' }, `${SUB_AGENTS_WORDS} (models.${modelName}.sub_agents)`));
  const claudeSubAgents = h('div', { class: 'field-help', id: 'researchClaudeSubAgents' },
    `models.${modelName}.sub_agents stays true for Codex; Claude Code ignores it (its sub-agents are ultracode), and run.py check warns about it.`);
  const fastCredits = h('span');  // Claude Code's fast mode, in the note on real calls
  const follow = () => {
    const program = form.backend.value;
    words.textContent = wordsOf(program);
    fastWords.textContent = `${FAST_WORDS[program] || 'fast mode'} (models.${modelName}.fast)`;
    subAgentsRow.hidden = program !== 'codex';
    claudeSubAgents.hidden = !(program === 'claude' && field(model, 'sub_agents') === true);
    ultracodeRow.hidden = program !== 'claude';
    codexUltracode.hidden = !(program === 'codex' && Boolean(field(step, 'ultracode')));
    fastCredits.textContent = program === 'claude' && form.fast.checked ? ' Fast mode draws on the account\'s usage credits (extra usage).' : '';
  };
  follow();
  form.backend.addEventListener('change', () => {
    follow();
    route.textContent = form.backend.value === 'codex' ? 'Codex CLI to OpenAI' : 'Claude Code to Anthropic';
  });
  form.fast.addEventListener('change', follow);
  form.subAgents.addEventListener('change', follow);
  form.ultracode.addEventListener('change', follow);
  const lines = [
    standIn(modelName)
      ? note('info', h('strong', null, 'Offline. '), `The ${modelName} is a local stand-in program: nothing is sent to a provider and no usage limit is used.`)
      : note('warn', h('strong', null, 'This makes real model calls: '), `one long agent session of the ${modelName} through `, route, '. It can run for a long time, uses tokens and counts against that account\'s usage limits.', fastCredits),
    h('div', { class: 'field' }, h('label', { for: 'researchTask' }, 'Task'), form.taskArea,
      h('div', { class: 'field-help' }, `What the ${modelName} searches for: {task} of ${source && source.text ? source.path : 'the research prompt'}.`)),
    h('div', { class: 'field' }, h('label', { for: 'keepTop' }, 'Keep the top'), form.keep,
      h('div', { class: 'field-help' }, 'papers and open-source libraries, ranked together; only these are kept ({keep_top}).')),
    h('div', { class: 'field' }, h('label', { for: 'researchModel' }, `Model (models.${modelName})`),
      h('div', { class: 'row' }, form.backend, form.models.element, h('span', { class: 'small' }, 'effort'), form.effort), h('div', { class: 'field-help' }, words),
      form.effortNote,
      h('div', { class: 'row' }, h('label', { class: 'switch' }, form.fast, h('span', null, 'Fast mode')), fastWords), subAgentsRow, claudeSubAgents,
      ultracodeRow, codexUltracode),
    ...researchNotes(flow, session),
    h('details', null, h('summary', { style: { cursor: 'pointer' } }, 'The exact prompt', form.promptSize), form.promptBox),
    said,
    h('p', { class: 'small muted' }, `Task, keep top, model (with Codex its sub-agents) and ultracode (false with Codex) are saved into ${configLabel()} first (${source ? source.path : 'the task'}, flows.${researchFlowName()}.variables.keep_top, models.${modelName}, ${step.path}.ultracode), so the file says what ran. `
      + `Runs \`run.py research --config ${configLabel()}${startNew ? ' --new' : ''}\` in the background; Pause keeps the session, and Continue research resumes it.`),
  ];
  const choice = await openDialog({
    title: 'Start research',
    body: h('div', { class: 'stack' }, lines.filter(Boolean)),
    actions: [
      { label: 'Cancel', tip: 'Close this dialog without doing anything.', value: null },
      {
        label: papers.items ? 'Archive papers and start research' : 'Start research', kind: 'danger', value: 'go',
        tip: `Save the values, move what ${folderName(papers.folder)}/ holds (but .gitkeep) to the archive, then run \`run.py research\`.`,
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
  if (!(await saveChanges(researchChanges(form, defaults, source, flow, modelName, model, step), 'Start research'))) return;
  try {
    await post('/api/job/start', { kind: 'research', config: path, new: startNew });
    toast('Research started. The Overview shows how it goes.');
    if (store.route.name !== 'overview' && !(store.route.name === 'settings' && unsavedEdits())) navigate('overview');
    await refreshState();
  } catch (error) {
    reportError(error);
  }
}

// Continue research: the paused (or force-stopped) session is resumed with its saved session id; nothing goes to the archive.
export async function continueResearch() {
  const session = ((researchInfo() || {}).session) || null;
  const modelName = field(researchStep(), 'model');
  const ok = await confirmAction({
    title: 'Continue the research session?',
    lines: [
      session && session.message ? note('info', session.message) : null,
      `run.py research resumes the saved session with the continue text of the workflow file; nothing is archived, and what the ${modelName || 'researcher'} already wrote stays.`,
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
  const problems = h('input', { type: 'number', min: '1', max: '3', value: '3', id: 'demoBatch' });
  const workers = h('input', { type: 'number', min: '1', max: '8', value: '3', id: 'demoWorkers' });
  const speed = h('select', { id: 'demoSpeed' },
    h('option', { value: '1' }, 'Watchable (a few minutes with these defaults: the programs are really built and run)'),
    h('option', { value: '3' }, 'Slow (three times as long; follow every step)'),
    h('option', { value: '0' }, 'Instant'));
  const ok = await confirmAction({
    title: 'Run the offline demo?',
    lines: [
      note('info', 'The demo runs the shipped workflow.yaml\'s flows (run.py, the guarantee check, the build, the timed and sandboxed runs, the output checker and the profiler), '
        + 'with every model (the proposer, the guarantee\'s checker and the researcher) replaced by a small local program: its proposer writes the demo\'s own first program in round 1, '
        + 'then builds the last round\'s program with other compiler flags, and its checker accepts each one. '
        + 'Nothing is sent to any provider and no usage limit is used. The programs are really built and run.'),
      h('p', null, 'It creates a new folder under runs/ui-demo/ with a copy of workflows/workflow.yaml (models, folders and limits changed for the demo), small instances copied from data/ (their cards and graphs), papers and records, and selects it here. '
        + 'Start research works there too, with the local researcher.'),
      h('div', { class: 'field-grid' },
        h('div', { class: 'field' }, h('label', { for: 'demoRounds' }, 'Rounds'), rounds),
        h('div', { class: 'field' }, h('label', { for: 'demoBatch' }, 'Instances (every round runs each twice)'), problems),
        h('div', { class: 'field' }, h('label', { for: 'demoWorkers' }, 'Runs at once'), workers),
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
