// Settings: every value run.py and the judge read, each with what it does. The form edits a
// copy; nothing touches disk until Save, and Validate asks run.py itself.

import { get, post, ApiError } from '../api.js';
import {
  h, button, badge, note, replace, tabs, codeBlock, openDialog, confirmAction, reportError, toast, spinner, copyText, preserve,
} from '../ui.js';
import { store, selectConfig, reloadConfigs, refreshPlan, isLive, onUnsaved, BETWEEN_ROUNDS } from '../store.js';
import { pickPath, relativeTo } from './picker.js';

let root = null;
let tab = 'workflow';
// Every tab keeps its own unsaved edits. They belong to the workflow file named in `loaded`, survive a
// tab switch and the reload that follows a save, and go away only on Discard or once the user has
// agreed to leave without saving.
let loaded = null;
let form = null;
let dirty = false;       // the Workflow file form differs from the file on disk
let edits = 0;           // form edits so far, so a validation answer can tell that it is already out of date
let errors = {};
let rows = new Map();    // 'section.key' -> that field's element, so its message changes without a redraw
let validation = null;
let validating = false;
let secondModel = '';    // the model name of the second base model while it is switched off, to bring back when it is on again
let prompts = null;
let promptIndex = 0;
let drafts = {};         // prompt file path -> text typed but not saved
let rawText = null;      // the text box on the YAML tab; null = as on disk
let switching = false;   // this page itself is moving to another workflow file (Save as)

const clone = (value) => JSON.parse(JSON.stringify(value));
const dirname = (path) => path.replace(/[\\/][^\\/]*$/, '');
const lines = (text) => String(text === null || text === undefined ? '' : text).replace(/\r\n?/g, '\n');
const named = (name, element) => { element.dataset.focus = name; return element; };
const STUDENTS = ['target', 'target2'];
const MODELED = ['proposer', ...STUDENTS];  // the sections that choose a backend

// Where each path setting ends up, as the server resolves it (context.paths).
const PLACES = [['benchmark', 'benchmark', 'path'], ['run_dir', 'search', 'run_dir'], ['seed_harness', 'search', 'seed_harness'],
  ['memory_dir', 'storage', 'memory_dir'], ['answers_dir', 'storage', 'answers_dir'], ['papers_dir', 'proposer', 'papers_dir']];
// The parts of a run's identity a resume check names (plan.resume.parts), in the words of the page.
const PARTS = { config: 'settings', benchmark: 'problem set', judge: 'judge', seed: 'seed harness', source: 'runner code (run.py, runtime.py, storage.py)' };
const TEXT_FIRST = 'The YAML and commands tab holds unsaved text for this file. Save or discard it there first.';

// Only for showing where a relative path leads and where Browse starts; the server does the real resolving.
function joinPath(base, value) {
  if (!value || value.startsWith('/') || /^[A-Za-z]:[\\/]/.test(value) || !base.startsWith('/')) return value;
  const parts = base.split('/').filter(Boolean);
  for (const piece of value.split('/')) {
    if (piece === '..') parts.pop();
    else if (piece && piece !== '.') parts.push(piece);
  }
  return '/' + parts.join('/');
}

const secondOn = () => Boolean(form && form.target2 && form.target2.model !== '');

// ------------------------------------------------------------------ unsaved edits
const rawDirty = () => rawText !== null && Boolean(store.context) && lines(rawText) !== lines(store.context.text);
const promptsDirty = () => Object.keys(drafts).length > 0;

export function hasUnsaved() {
  return dirty || rawDirty() || promptsDirty();
}

function markDirty() {
  edits += 1;
  if (!dirty) {
    dirty = true;
    drawToolbar();
    drawTabs();
  }
  if (validation && !validation.stale) {
    validation.stale = true;
    drawValidation();
  }
}

// Start from the file on disk. `everything` also drops prompt edits, which do not belong to one workflow file.
function adopt(everything) {
  loaded = store.context.path;
  form = clone(store.context.form);
  dirty = false;
  errors = {};
  validation = null;
  rawText = null;
  secondModel = '';
  if (everything) {
    prompts = null;
    drafts = {};
  }
}

// ------------------------------------------------------------------ workflow form
async function holdsHarness(folder) {
  const plain = (path) => String(path).replace(/[\\/]+$/, '');
  try {
    const data = await get('/api/fs', { dir: folder });
    return plain(data.dir) === plain(folder) && data.entries.some((entry) => !entry.dir && entry.name === 'harness.py');
  } catch (error) {
    return true;  // The folder cannot be listed from here; Validate reports what run.py makes of it.
  }
}

function browse(field, input, set) {
  const base = dirname(store.context.path);
  const choose = async (mode, extensions) => {
    const start = joinPath(base, input.value) || base;
    const picked = await pickPath({ title: field.label, start: mode === 'dir' ? start : dirname(start), mode, extensions });
    if (!picked) return;
    if (field.key === 'seed_harness' && !(await holdsHarness(picked))) {
      toast('There is no harness.py in that folder. Choose the folder that holds it, for example seeds/goal or the best/ folder of an earlier run.', 'bad');
      return;
    }
    input.value = relativeTo(base, picked);
    set(input.value);
  };
  const stored = 'The path is stored relative to this workflow file when possible.';
  if (field.pick === 'either') {
    return [
      button({ label: 'Folder', icon: 'folder', small: true, tip: 'Choose a folder with one file per problem. ' + stored, onClick: () => choose('dir') }),
      button({ label: 'File', icon: 'file', small: true, tip: 'Choose a CSV or JSONL file with one problem per row. ' + stored, onClick: () => choose('file', ['.csv', '.jsonl']) }),
    ];
  }
  return button({ label: 'Browse', icon: 'folder', small: true,
    tip: (field.pick === 'dir' ? 'Choose a folder. ' : 'Choose a file. ') + stored, onClick: () => choose(field.pick === 'dir' ? 'dir' : 'file') });
}

// A dropdown (it scrolls) of the suggested names; "Other" shows the text box for any name the CLI accepts.
function modelPicker(field, value, input, set, described) {
  const OTHER = '\u0000other';
  const current = value === null || value === undefined ? '' : String(value);
  const custom = current !== '' && !field.suggest.includes(current);
  const unset = current === '';  // a blank value (the optional second base model) is the first entry
  input.hidden = !custom;
  const select = h('select', { ...described, onchange: (event) => {
    const picked = event.target.value;
    input.hidden = picked !== OTHER;
    if (picked === OTHER) { input.focus(); set(input.value); } else { set(picked); }
  } },
    unset || !field.required ? h('option', { value: '', selected: unset }, '(none)') : null,
    field.suggest.map((name) => h('option', { value: name, selected: name === current }, name)),
    h('option', { value: OTHER, selected: custom }, 'Other (type a name)...'));
  select.size = 1;
  select.style.maxWidth = '24em';
  return h('div', { class: 'field-control' }, select, input);
}

function control(section, field, id, after) {
  const data = form[section];
  const value = data[field.key];
  const set = (next) => { data[field.key] = next; markDirty(); if (after) after(); };
  const described = { id, 'aria-describedby': id + '-help', 'data-focus': id };
  if (field.type === 'bool') {
    const label = h('span', null, value ? 'On' : 'Off');
    return h('label', { class: 'switch' },
      h('input', { type: 'checkbox', checked: Boolean(value), ...described, onchange: (event) => { set(event.target.checked); label.textContent = event.target.checked ? 'On' : 'Off'; } }), label);
  }
  if (field.type === 'choice') {
    const options = field.choices.includes(String(value)) ? field.choices : [...field.choices, String(value)];
    return h('select', { ...described, onchange: (event) => { set(event.target.value); if (MODELED.includes(section) && field.key === 'backend') backendChanged(section); } },
      options.map((option) => h('option', { value: option, selected: option === String(value) }, field.choices.includes(option) ? option : `${option} (not valid)`)));
  }
  if (field.type === 'int' || field.type === 'number') {
    return h('input', { type: 'number', min: field.min, step: field.type === 'int' ? '1' : 'any', value: value === null || value === undefined ? '' : value,
      ...described, oninput: (event) => set(event.target.value) });
  }
  if (field.type === 'argv') {
    const parts = Array.isArray(value) ? value : [String(value || '')];
    return h('textarea', { rows: String(Math.max(2, parts.length)), spellcheck: 'false', ...described, style: { minHeight: '0' },
      oninput: (event) => set(event.target.value.split('\n').map((line) => line.trim()).filter(Boolean)) }, parts.join('\n'));
  }
  const input = h('input', { type: 'text', value: value === null || value === undefined ? '' : value, placeholder: field.placeholder || '', spellcheck: 'false',
    ...described, oninput: (event) => set(event.target.value) });
  if (field.suggest) return modelPicker(field, value, input, set, described);
  if (field.type !== 'path') return input;
  return h('div', { class: 'field-control' }, input, browse(field, input, set));
}

function fieldRow(section, field) {
  if (field.when && field.when.backend !== form[section].backend) return null;
  const id = `set-${section}-${field.key}`;
  const hint = h('span', { class: 'tiny muted mono', style: { display: 'block', marginTop: '2px' } });
  const showHint = () => {
    const value = String(form[section][field.key] || '');
    const resolved = field.type === 'path' && value ? joinPath(dirname(store.context.path), value) : '';
    hint.textContent = resolved && resolved !== value ? 'resolves to ' + resolved
      : field.type === 'path' && !value && field.placeholder ? `blank; the shipped workflow.yaml uses ${field.placeholder}` : '';
  };
  showHint();
  const row = h('div', { class: 'field' },
    h('div', { class: 'field-head' }, h('label', { for: id }, field.label), h('span', { class: 'field-key' }, `${section}.${field.key}`),
      field.required ? badge('required') : field.needed ? badge('required to run') : null),
    control(section, field, id, showHint),
    h('div', { class: 'field-help', id: id + '-help' }, field.help, field.type === 'path' ? hint : null));
  rows.set(`${section}.${field.key}`, row);
  return row;
}

// Put the per-field messages where they belong without rebuilding the form, so focus and typing survive.
function showErrors() {
  for (const [key, row] of rows) {
    const text = errors[key];
    let message = row.querySelector(':scope > .field-error');
    row.classList.toggle('invalid', Boolean(text));
    if (text && !message) {
      message = h('div', { class: 'field-error', role: 'alert' });
      row.append(message);
    }
    if (message && !text) message.remove();
    else if (message && message.textContent !== text) message.textContent = text;
  }
}

// Rebuild the form after a change that adds or removes fields, keeping keyboard focus where it was.
function redrawWorkflow() {
  if (root && tab === 'workflow') preserve(root.body, drawWorkflow);
}

// A section's model, command and (for a base model) token weights follow its backend while they still hold the other
// backend's defaults; anything typed stays. The keys only one backend accepts get their defaults when they appear.
function backendChanged(section) {
  const student = form[section];
  const defaults = store.boot.student_defaults || {};
  const now = defaults[student.backend];
  const other = defaults[student.backend === 'codex' ? 'claude' : 'codex'];
  if (now && other) {
    for (const key of Object.keys(now)) {
      if (!(key in student)) continue;  // The proposer has no token weights.
      if (key === 'model' && section === 'target2' && student.model === '') continue;  // Off stays off.
      if (JSON.stringify(student[key]) === JSON.stringify(other[key])) student[key] = clone(now[key]);
    }
  }
  if (student.backend === 'claude') {
    if (!['auto', 'none'].includes(student.reasoning_summary)) student.reasoning_summary = 'auto';
    if (section === 'proposer') {
      if (typeof student.ultracode !== 'boolean') student.ultracode = false;
    } else if (typeof student.shell !== 'boolean') student.shell = false;
  } else if (student.backend === 'codex') {
    if (!student.windows_sandbox) student.windows_sandbox = 'unelevated';
    if (section !== 'proposer' && (student.compact_tokens === undefined || student.compact_tokens === null || student.compact_tokens === '')) student.compact_tokens = 150000;
  }
  redrawWorkflow();
}

// The second base model is off while its model is blank; its other settings stay in the file for later.
function setSecond(on) {
  const student = form.target2;
  if (on) {
    const defaults = (store.boot.student_defaults || {})[student.backend] || {};
    student.model = secondModel || defaults.model || '';
  } else {
    if (student.model) secondModel = student.model;
    student.model = '';
  }
  markDirty();
  redrawWorkflow();
}

function secondSwitch() {
  const on = secondOn();
  return h('label', { class: 'switch', tip: 'Off: harnesses have only the default base model. The section stays in the file with model \'\', which run.py reads as off.' },
    h('input', { type: 'checkbox', checked: on, id: 'set-target2-on', 'data-focus': 'set-target2-on', 'aria-label': 'Second base model on', onchange: (event) => setSecond(event.target.checked) }),
    h('span', null, on ? 'On' : 'Off'));
}

function sectionCard(group) {
  const fields = h('div', { class: 'field-grid' }, group.fields.map((field) => fieldRow(group.section, field)));
  if (group.section !== 'target2') {
    return h('section', { class: 'card' },
      h('div', { class: 'card-head' }, h('div', null, h('h2', null, group.title), h('p', null, group.summary))), fields);
  }
  const on = secondOn();
  const model = String(form.target2.model || '');
  return h('section', { class: 'card' },
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, group.title), h('p', null, group.summary)), secondSwitch()),
    on ? note('info', 'A harness reaches this base model with ', h('code', null, `llm(prompt, model=${JSON.stringify(model)})`),
      '; plain llm(prompt) goes to the default base model. Both share the per-problem limits below.')
      : note('info', h('strong', null, 'Off. '), 'Harnesses have only the default base model. Switch it on to give them a second model; the settings below are kept for that.'),
    // A switched-off base model's fields stay visible but locked, so nobody edits a model that is not used.
    h('fieldset', { disabled: !on, style: { border: '0', padding: '0', margin: '0', minWidth: '0', opacity: on ? null : '0.6' } }, fields));
}

function validationPanel() {
  if (validating) return h('div', { style: { marginBottom: '16px' } }, spinner('Asking run.py to validate these settings'));
  if (!validation) return null;
  const plan = validation.plan;
  const items = [];
  if (validation.stale) items.push(note('warn', h('strong', null, 'The settings have changed since this check. '), 'What follows describes them as they were when you pressed Validate; press it again to check them as they are now.'));
  const fieldErrors = Object.entries(validation.errors || {});
  if (fieldErrors.length) items.push(note('bad', h('strong', null, 'Fix these fields first: '), fieldErrors.map(([key, text]) => `${key}: ${text}`).join('; ')));
  const done = () => h('div', { class: 'stack', style: { marginBottom: '16px' } }, items);
  if (!plan.ok) {
    items.push(note('bad', h('strong', null, 'run.py rejects these settings: '), plan.error));
    return done();
  }
  items.push(note('good', h('strong', null, 'run.py accepts these settings. '), `Checked with ${plan.runner}.`));
  const where = plan.benchmark ? `${plan.benchmark.path}${plan.benchmark.kind === 'folder' ? ' (a folder)' : plan.benchmark.kind === 'file' ? ' (a file)' : ''}` : '';
  if (plan.problems_error) items.push(note('bad', h('strong', null, 'Problem set: '), plan.problems_error));
  else if (plan.problems) {
    const whole = plan.config && plan.config.benchmark && !plan.config.benchmark.batch_size;
    const ids = plan.problems.ids || [];
    items.push(h('div', null, h('h3', null, `Problem set: ${plan.problems.count} problem${plan.problems.count === 1 ? '' : 's'}, ${plan.description || ''}`),
      h('p', { class: 'field-help' }, where ? h('span', { class: 'mono' }, where) : null),
      whole
        ? h('p', { class: 'field-help' }, 'Every round evaluates the challenger on all of them: ', h('span', { class: 'mono small' }, ids.slice(0, 40).join(', ') + (ids.length > 40 ? ', …' : '')))
        : [h('p', { class: 'field-help' }, 'The seed fixes which problems each round draws. Problems may repeat across rounds.'),
          h('div', { class: 'table-wrap', style: { marginTop: '8px', maxHeight: '260px' } }, h('table', null,
            h('thead', null, h('tr', null, h('th', null, 'Round'), h('th', null, 'Problems'))),
            h('tbody', null, (plan.batches || []).map((batch, index) => h('tr', null, h('td', { class: 'num' }, index + 1), h('td', { class: 'mono small' }, batch.join(', ')))))))]));
  }
  const proposer = plan.proposer;
  if (proposer) {
    items.push(h('div', null, h('h3', null, 'Proposer'),
      h('p', { class: 'small', style: { margin: '6px 0 0' } }, h('strong', { class: 'mono' }, proposer.name),
        ` (${proposer.backend}, effort ${proposer.effort}${proposer.ultracode ? ', ultracode on' : ''}, web search ${proposer.web_search}, shell network ${proposer.network ? 'on' : 'off'})`
        + (proposer.ultracode ? ': it may start sub-agents, which can multiply the tokens and time of each proposal.' : ''))));
  }
  const students = plan.students || [];
  if (students.length) {
    items.push(h('div', null, h('h3', null, students.length === 1 ? 'Base model' : 'Base models'),
      h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, students.map((student, index) => h('li', { class: 'small' },
        h('strong', { class: 'mono' }, student.name), ` (${student.backend}, effort ${student.effort}`
          + `${student.tools ? (student.shell ? ', shell and file tools' : ', file tools') : ', text only'}, web search ${student.web_search})`
          + (index === 0 ? ': llm(prompt)' : `: llm(prompt, model=${JSON.stringify(student.name)})`))))));
  }
  if (plan.seed && plan.seed.error) items.push(note('bad', h('strong', null, 'Seed harness: '), plan.seed.error));
  else if (plan.seed) {
    items.push(note('info', h('strong', null, 'Round 1 runs the seed harness '), h('span', { class: 'mono' }, plan.seed.folder),
      ` (${(plan.seed.files || []).length} files) without a proposer call.`));
  } else items.push(note('info', h('strong', null, 'No seed harness: '), 'the proposer writes round 1 too.'));
  const sandbox = plan.sandbox || {};
  if (sandbox.enabled && sandbox.available) items.push(note('good', h('strong', null, 'OS sandboxes on. '), 'The codex command that provides them is on PATH.'));
  else if (sandbox.enabled) items.push(note('bad', h('strong', null, 'OS sandboxes are on, but not available here: '), 'they need the codex command on PATH and do not run on native Windows. Install Codex, or switch OS sandboxes off under Search.'));
  else items.push(note('warn', h('strong', null, 'OS sandboxes off. '), 'Only Codex\'s own sandbox modes and the prompts\' rules apply; harness code runs as your user without confinement.'));
  const preflight = plan.preflight;
  if (preflight && preflight.ok === true) {
    items.push(note('good', 'Preflight passed: every model CLI is on PATH, and the seed harness and the problem set load. Authentication and model access are not tested without a model call.'));
  } else if (preflight && preflight.ok === false) {
    items.push(note('bad', h('strong', null, 'Preflight failed: '), preflight.error));
  } else if (preflight) {
    items.push(note('info', preflight.skipped || 'The preflight has not been run yet. Validate, Check setup and Start run it.'));
  }
  for (const line of (preflight && preflight.warnings) || []) items.push(note('warn', line));
  const check = plan.resume || {};
  if (check.run_exists) {
    const parts = (check.parts || []).map((part) => PARTS[part] || part);
    // after_round 0 is an interruption in round 1 (run.py's own record); a pause on request follows a finished round.
    const paused = !check.paused || !Number.isInteger(check.paused.after_round) ? ''
      : check.paused.after_round === 0 ? 'It was interrupted in round 1. ' : `It is paused after round ${check.paused.after_round}. `;
    items.push(check.can_resume
      ? note('good', `${paused}The existing run in this run folder can be continued with these settings.`
        + (check.stop_after ? ` It pauses again after round ${check.stop_after}, as requested earlier.` : ''))
      : note('warn', h('strong', null, check.runner_only ? 'Only the runner code changed since the existing run started. '
        : check.new_problems ? 'Problems were added since the existing run started. ' : 'The existing run in this run folder cannot be continued with these settings. '),
      paused, parts.length ? `Changed since it started: ${parts.join(', ')}.` : 'What stands in the way:',
      h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, (check.differences || []).map((line) => h('li', { class: 'mono small' }, line))),
      h('p', { style: { marginTop: '6px' }, tip: check.runner_only ? 'Runs run.py search --resume --accept-runner-changes.'
        : check.new_problems ? 'Runs run.py search --resume --accept-new-problems (and --accept-runner-changes when the runner code changed too).' : null }, check.runner_only
        ? 'Continue on the Overview asks you to accept the new runner code; the earlier rounds stay as the old code evaluated them.'
        : check.new_problems
          ? 'Continue on the Overview asks you to include the added problems: round 1 (the seed harness) then also evaluates them, reusing every evaluation that exists'
            + ((check.parts || []).includes('source') ? ' (and to accept the new runner code, which changed too)' : '')
            + '. Evaluate the added problems now (Overview) can do that work first, in a process of its own.'
          : 'To keep that run going, undo those changes. To run with the new settings, set a new run folder. ' + BETWEEN_ROUNDS)));
    if ((check.soft_changes || []).length) {
      items.push(note('info', h('strong', null, 'Changed since the run last started, which is allowed between rounds: '),
        h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, check.soft_changes.map((line) => h('li', { class: 'mono small' }, line)))));
    }
  } else if (!check.run_dir_empty) {
    items.push(note('warn', 'The run folder is not empty and holds no run. A new search needs a new or empty run folder.'));
  } else {
    items.push(note('info', 'The run folder is free: Start search will create a new run there.'));
  }
  return done();
}

// The answer appears right under the Validate button, and only this panel changes: the form is left alone.
function drawValidation() {
  if (root) replace(root.validation, validationPanel());
}

function drawToolbar() {
  if (!root) return;
  const context = store.context;
  const locked = Boolean(context.read_only);
  const text = rawDirty() ? TEXT_FIRST : false;
  preserve(root.toolbar, () => replace(root.toolbar,
    h('div', { class: 'spread' },
      h('div', { class: 'row' }, h('strong', { class: 'mono' }, context.label),
        context.template ? badge('template, read-only', 'info') : null,
        dirty ? badge('unsaved changes', 'warn') : badge('saved', 'good', 'check')),
      h('div', { class: 'row' },
        named('validate', button({ label: 'Validate', icon: 'shield', disabled: validating ? 'run.py is checking these settings; its answer appears below.' : false,
          tip: 'Ask run.py to load exactly these settings (saved or not): field checks, the problem set, the base models, the seed harness, the sandbox, preflight and resume compatibility. Makes no model calls.', onClick: validate })),
        named('save', button({ label: 'Save', icon: 'save', kind: 'primary', disabled: locked ? context.read_only : (text || (!dirty ? 'There is nothing to save.' : false)),
          tip: `Write these settings to ${context.label}.`, onClick: () => save(context.path, true) })),
        named('save-as', button({ label: 'Save as…', icon: 'plus', disabled: text, tip: 'Write these settings to a new workflow file in workflows/ and switch to it.', onClick: saveAs })),
        named('discard', button({ label: 'Discard', icon: 'undo', disabled: dirty ? false : 'There are no unsaved changes.', tip: 'Throw away unsaved edits and reload the file from disk.', onClick: discard })))),
    locked ? note('info', context.read_only) : null));
}

function drawWorkflow() {
  if (!root) return;
  const run = store.run && store.run.run;
  const text = rawDirty();
  const warnings = [];
  if (text) {
    warnings.push(note('warn', h('strong', null, 'The YAML and commands tab holds unsaved text for this file. '),
      'The form below shows the file as it is on disk and stays locked until that text is saved or discarded, so that one edit cannot overwrite the other.',
      h('div', { class: 'row' }, button({ label: 'Open that tab', small: true, tip: 'Go to the YAML and commands tab to save or discard the text.', onClick: () => showTab('yaml') }))));
  }
  if (form._unknown && form._unknown.length) warnings.push(note('bad', h('strong', null, 'Unknown settings in this file: '), form._unknown.join(', '), '. run.py rejects unknown keys; saving from here drops them.'));
  if (form._workflow_ok === false) warnings.push(note('warn', 'This file does not list the fixed stage order workflow: [sample, propose, evaluate, select]. Saving from here adds it.'));
  if (run && run.exists) {
    warnings.push(note('warn', h('strong', null, 'A run already exists in this run folder. '),
      'Between its rounds (for example while it is paused) you may change the proposer section, the number of rounds and the parallel evaluations; the answers and the proposer\'s prompt files may change too. '
      + 'Its identity holds every other setting, the problem set, the judge\'s files, the seed harness and the runner code: after a change to any of them Continue is refused. To try different settings of that kind, also choose a new run folder.'));
  }
  rows = new Map();
  replace(root.body, h('div', { class: 'stack' },
    warnings,
    // One fieldset around the whole form, so that a single switch locks every control in it.
    h('fieldset', { disabled: text, style: { border: '0', padding: '0', margin: '0', minWidth: '0', opacity: text ? '0.6' : null } },
      h('div', { class: 'stack' }, store.boot.schema.map(sectionCard)))));
  showErrors();
}

async function validate() {
  if (validating) return;
  const path = store.context.path;
  const sent = edits;
  validating = true;
  drawToolbar();
  drawValidation();
  let answer;
  try {
    answer = await post('/api/config/validate', { path, form });
  } catch (error) {
    answer = { plan: { ok: false, error: error.message }, errors: {} };
  }
  validating = false;
  if (!root || loaded !== path) return;  // The page was left, or shows another file by now.
  validation = answer;
  validation.stale = edits !== sent;
  errors = validation.errors || {};
  drawToolbar();
  drawValidation();
  showErrors();
}

async function save(path, overwrite, extra) {
  try {
    const result = await post('/api/config/save', { path, form, overwrite, ...(extra || {}) });
    if (!result.saved) {
      errors = result.errors || {};
      toast('Not saved: some fields need attention.', 'bad');
      if (tab !== 'workflow') showTab('workflow');
      else showErrors();
      const first = [...rows.values()].find((row) => row.classList.contains('invalid'));
      if (first) first.scrollIntoView({ block: 'center' });
      return false;
    }
    dirty = false;
    errors = {};
    toast(`Saved ${result.context.label}.`);
    await reloadConfigs();
    switching = true;
    try {
      await selectConfig(result.context.path);
    } finally {
      switching = false;
    }
    return true;
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) {
      const ok = await confirmAction({ title: 'Replace the existing file?', lines: [error.message], confirm: 'Replace', tip: 'Overwrite that file with these settings.', danger: true });
      if (ok) return save(path, true, extra);
      return false;
    }
    reportError(error);
    return false;
  }
}

async function saveAs() {
  const input = h('input', { type: 'text', value: 'workflow.local.yaml', id: 'saveAsName', spellcheck: 'false' });
  const result = await openDialog({
    title: 'Save as a new workflow file',
    body: h('div', { class: 'stack' },
      h('p', null, 'The file is written to the workflows/ folder of this repository. workflow.local.yaml is git-ignored, so it is the usual place for your own paths.'),
      h('div', { class: 'field' }, h('label', { for: 'saveAsName' }, 'File name'), input),
      h('p', { class: 'field-help' }, 'Relative paths in the settings are rewritten so they still point at the same files and folders from the new location.')),
    actions: [
      { label: 'Cancel', tip: 'Close without saving.', value: null },
      { label: 'Save', kind: 'primary', tip: 'Write the new file and switch to it.', value: 'ok' },
    ],
  }).closed;
  if (result !== 'ok') return;
  let name = input.value.trim();
  if (!name) return;
  if (!/\.ya?ml$/i.test(name)) name += '.yaml';
  if (/[\\/]/.test(name)) { toast('Enter a file name only; the file goes into workflows/.', 'bad'); return; }
  // The server rewrites the relative paths for the new folder (rebase_from), as it also resolves them.
  const before = store.context;
  const same = PLACES.filter(([, section, key]) => form[section][key] === before.form[section][key]);
  if (!(await save('workflows/' + name, false, { rebase_from: before.path }))) return;
  const after = store.context.paths || {};
  const moved = same.filter(([place]) => after[place] !== (before.paths || {})[place]);
  if (moved.length) {
    openDialog({ title: 'Check the paths of the copy',
      body: h('div', { class: 'stack' },
        note('warn', `The copy was saved, but these settings do not lead to the same place as in ${before.label}. Correct them on this page before starting anything with the copy.`),
        h('ul', { style: { margin: '0', paddingLeft: '1.2em' } }, moved.map(([place, section, key]) => h('li', { class: 'small' }, h('strong', null, `${section}.${key}`), ': now ',
          h('span', { class: 'mono' }, after[place] || 'not set'), ', before ', h('span', { class: 'mono' }, before.paths[place] || 'not set'))))) });
  }
}

async function discard() {
  form = clone(store.context.form);
  dirty = false;
  edits += 1;  // A validation answer still on its way describes the discarded values: it arrives marked out of date.
  errors = {};
  validation = null;
  secondModel = '';
  draw();
}

async function saveWorkflow() {
  if (store.context.read_only) {
    toast(store.context.read_only, 'bad');
    showTab('workflow');
    return false;
  }
  return save(store.context.path, true);
}

// ------------------------------------------------------------------ prompts
// Writes the text typed for one prompt file. True when the file on disk now holds it.
async function writePrompt(path) {
  try {
    prompts = (await post('/api/prompt/save', { path, text: drafts[path] })).prompts;
    delete drafts[path];
    return true;
  } catch (error) {
    reportError(error);
    return false;
  }
}

async function drawPrompts() {
  if (!prompts) {
    replace(root.body, spinner('Loading the prompt files'));
    try {
      prompts = (await get('/api/prompts')).prompts;
    } catch (error) {
      if (root && tab === 'prompts') replace(root.body, note('bad', error.message));
      return;
    }
  }
  if (tab === 'prompts' && root) paintPrompts();
}

// What saving a prompt file means for runs: the judge's files are hashed into a run's identity; the proposer's
// prompts may change between rounds; the research files are read by Start research only.
function identityNote(item) {
  if (item.identity === 'research') {
    return note('info', h('strong', null, 'Used only by Start research. '),
      'No search reads this file: a change takes effect at the next Start research (run.py research), and every run can still be continued.');
  }
  if (item.blocks_resume === false) {
    return note('info', h('strong', null, 'May change between rounds. '),
      'A run that has started can still be continued after a change to this file (for example while it is paused): the proposer reads the new text from its next call on. Earlier proposals used the old text.');
  }
  return note('warn', h('strong', null, 'A run that started before this change cannot be continued after it. '),
    h('span', { tip: `Part of ${item.identity_text || 'a run\'s identity'}` }, 'Every round of a run must be judged the same way, so Continue refuses that run once this file changed. Start new runs in a new run folder.'));
}

// The placeholders of a template that the text lacks, or [] when it has them all. Only a strict template (the judge's
// critic_input.md) must keep each one; for the research prompt a missing one is a warning.
const missing = (item, text) => (item.placeholders || []).filter((name) => !String(text).includes(name));
const blocked = (item, text) => Boolean(item.strict) && missing(item, text).length > 0;

// What saving (or restoring) a prompt file means, in the confirmation.
function saveMeaning(item) {
  if (item.identity === 'research') return 'The next Start research uses the new text. No search reads this file, so every run can still be continued.';
  return item.blocks_resume === false
    ? 'Runs that have already started can still be continued: the proposer reads the new text from its next call on.'
    : `This file is part of ${item.identity_text || 'a run\'s identity'}. After this change, runs that have already started can no longer be continued; start new runs in a new run folder.`;
}

function restoreReason(item) {
  if (item.committed === false) return 'git has no committed version of this file yet, so there is nothing to restore.';
  if (item.changed === false) return 'The file already matches the last commit.';
  if (item.changed !== true) return 'git could not tell whether this file differs from the last commit.';
  return false;
}

function paintPrompts() {
  if (promptIndex >= prompts.length) promptIndex = 0;
  const item = prompts[promptIndex];
  const edited = () => drafts[item.path] !== undefined;
  const current = () => (edited() ? drafts[item.path] : item.text);
  const list = h('div', { class: 'list' });
  const head = h('div');
  const check = h('div');
  const drawList = () => preserve(list, () => replace(list, prompts.map((entry, index) => h('button', { type: 'button', class: 'list-item', 'aria-pressed': String(index === promptIndex),
    'data-focus': 'prompt-' + index, tip: entry.help, onclick: () => { promptIndex = index; preserve(root.body, paintPrompts); } },
  h('strong', null, entry.title), h('span', { class: 'tiny muted mono' }, entry.path),
  drafts[entry.path] !== undefined || entry.changed ? h('span', { class: 'row', style: { gap: '6px' } },
    drafts[entry.path] !== undefined ? badge('unsaved changes', 'warn') : null,
    entry.changed ? badge('differs from last commit', 'warn') : null) : null))));
  const done = (message) => {
    toast(message);
    refreshPlan(true).catch(() => {});
    drawTabs();
    if (root && tab === 'prompts') preserve(root.body, paintPrompts);
  };
  const savePrompt = async () => {
    const gone = missing(item, current());
    const ok = await confirmAction({ title: `Save ${item.path}?`,
      lines: [saveMeaning(item), gone.length ? note('warn', `${gone.join(', ')} ${gone.length === 1 ? 'is' : 'are'} not in the text, so ${item.filled_by} has nothing to fill in there.`) : null].filter(Boolean),
      confirm: 'Save prompt', tip: `Write the text to ${item.path}.` });
    if (ok && edited() && await writePrompt(item.path)) done('Prompt saved.');
  };
  const restore = async () => {
    const ok = await confirmAction({ title: 'Restore the committed version?',
      lines: [`This discards the current contents of ${item.path}${edited() ? ', and your unsaved edits to it,' : ''} and restores the version from the last git commit.`,
        item.identity === 'research' ? 'No search reads this file: the next Start research uses the restored text.'
          : item.blocks_resume === false ? 'Runs that have already started can still be continued afterwards.'
            : 'A run that started before cannot be continued afterwards, as after any change to this file.'],
      confirm: 'Restore', tip: 'Run git checkout HEAD for this one file.', danger: true });
    if (!ok) return;
    try {
      prompts = (await post('/api/prompt/restore', { path: item.path })).prompts;
      delete drafts[item.path];
      done('Restored from git.');
    } catch (error) { reportError(error); }
  };
  const drawCheck = () => {
    const gone = missing(item, current());
    if (!gone.length) {
      replace(check);
    } else if (item.strict) {
      replace(check, note('bad', h('strong', null, 'The judge cannot use this text: '), `it no longer contains ${gone.join(', ')}. The judge fills in each of ${item.placeholders.join(', ')}, so each must stay.`));
    } else {
      replace(check, note('warn', h('strong', null, `Not in the text: ${gone.join(', ')}. `),
        `${item.filled_by} fills in each of ${item.placeholders.join(', ')}; one that is not in the text is not filled in, so that value does not reach the model. You can still save.`));
    }
  };
  const drawHead = () => preserve(head, () => replace(head, h('div', { class: 'spread' },
    h('div', null, h('h2', null, item.title), h('p', { class: 'field-help' }, item.help)),
    h('div', { class: 'row' },
      edited() ? badge('unsaved changes', 'warn') : null,
      named('prompt-save', button({ label: 'Save', icon: 'save', kind: 'primary',
        disabled: !edited() ? 'There is nothing to save.' : blocked(item, current()) ? 'Put the missing placeholders back first.' : false,
        tip: `Write the text below to ${item.path}.`, onClick: savePrompt })),
      named('prompt-discard', button({ label: 'Discard', icon: 'undo', disabled: edited() ? false : 'There are no unsaved changes.', tip: 'Throw away what you typed and show the file as it is on disk.',
        onClick: () => { delete drafts[item.path]; drawTabs(); preserve(root.body, paintPrompts); } })),
      named('prompt-restore', button({ label: 'Restore committed', icon: 'undo', disabled: restoreReason(item),
        tip: 'Replace the file with the version from the last git commit.', onClick: restore }))))));
  const area = h('textarea', { rows: '26', spellcheck: 'false', 'aria-label': item.title, 'data-focus': 'prompt-text',
    oninput: (event) => {
      const was = edited();
      const held = blocked(item, current());
      if (lines(event.target.value) === lines(item.text)) delete drafts[item.path];
      else drafts[item.path] = event.target.value;
      if (was !== edited() || held !== blocked(item, current())) { drawList(); drawHead(); drawTabs(); }
      drawCheck();
    } }, current());
  drawList();
  drawHead();
  drawCheck();
  replace(root.body, h('div', { class: 'split' },
    list,
    h('div', { class: 'stack' },
      head,
      identityNote(item),
      item.placeholders ? note('info', h('strong', null, 'Placeholders: '),
        item.placeholders_help || `${item.placeholders.join(', ')} must each stay in this file; the judge fills them in, all in one pass.`) : null,
      check,
      area)));
}

// ------------------------------------------------------------------ yaml
async function saveText() {
  const context = store.context;
  if (context.read_only) {
    toast(context.read_only, 'bad');
    showTab('yaml');
    return false;
  }
  try {
    const result = await post('/api/config/save', { path: context.path, text: rawText === null ? context.text : rawText, overwrite: true });
    if (!result.saved) return false;
    toast('Saved the text as written.');
    rawText = null;
    await selectConfig(context.path);
    return true;
  } catch (error) {
    reportError(error);
    return false;
  }
}

async function drawYaml() {
  // The tab is rebuilt after a request, so the control that had the keyboard focus is found again by its name.
  const held = root.body.contains(document.activeElement) ? document.activeElement.dataset.focus : null;
  replace(root.body, spinner('Building the YAML'));
  let preview;
  try {
    preview = await post('/api/config/preview', { form });
  } catch (error) {
    if (root && tab === 'yaml') replace(root.body, note('bad', error.message));
    return;
  }
  if (tab !== 'yaml' || !root) return;
  const context = store.context;
  // One editor at a time for the same file: while the form has unsaved changes the text box only shows the file.
  const locked = dirty;
  const text = () => (rawText === null ? context.text : rawText);
  // The commands as the server starts them (python -B run.py ...), quoted so they can be pasted into a shell.
  const python = (store.doctor && store.doctor.runner) || 'python';
  const quote = (part) => (/^[\w@%+=:,./-]+$/.test(part) ? part : store.boot.platform === 'win32' ? `"${part}"` : `'${part.replace(/'/g, '\'\\\'\'')}'`);
  const command = (...parts) => [python, '-B', 'run.py', ...parts].map(quote).join(' ');
  const head = h('div');
  const drawHead = () => preserve(head, () => replace(head, h('div', { class: 'spread' },
    h('div', null, h('h2', null, 'Edit the file as text'), h('p', { class: 'field-help' }, `The current contents of ${context.label}. Saving here writes your text exactly, comments included.`)),
    h('div', { class: 'row' },
      rawDirty() ? badge('unsaved changes', 'warn') : null,
      named('text-validate', button({ label: 'Validate text', icon: 'shield', tip: 'Ask run.py to load exactly this text. Makes no model calls.',
        onClick: async () => {
          try {
            const result = await post('/api/config/validate', { path: context.path, text: text() });
            const plan = result.plan;
            openDialog({ title: plan.ok ? 'run.py accepts this text' : 'run.py rejects this text',
              body: plan.ok ? note('good', `Loaded with ${plan.runner}.` + (plan.problems ? ` ${plan.problems.count} problems, ${plan.description || ''}.` : '')
                + (plan.problems_error ? ' Problem set: ' + plan.problems_error : '')
                + (plan.preflight && plan.preflight.ok === false ? ' Preflight: ' + plan.preflight.error : '')) : note('bad', plan.error) });
          } catch (error) { reportError(error); }
        } })),
      named('text-save', button({ label: 'Save text', icon: 'save', kind: 'primary',
        disabled: context.read_only || (locked ? 'The Workflow file tab has unsaved changes. Save or discard them first.' : rawDirty() ? false : 'There is nothing to save.'),
        tip: `Write this text to ${context.label} exactly as typed.`, onClick: saveText })),
      named('text-discard', button({ label: 'Discard', icon: 'undo', disabled: rawDirty() ? false : 'There are no unsaved changes.', tip: 'Throw away what you typed and show the file as it is on disk.',
        onClick: () => { rawText = null; drawTabs(); drawYaml(); } }))))));
  const area = h('textarea', { rows: '22', spellcheck: 'false', 'aria-label': 'Workflow file text', 'data-focus': 'yaml-text', readonly: locked,
    oninput: (event) => {
      const was = rawDirty();
      rawText = event.target.value;
      if (was !== rawDirty()) { drawHead(); drawTabs(); }
    } }, text());
  drawHead();
  replace(root.body, h('div', { class: 'stack' },
    h('section', { class: 'card stack' },
      h('div', null, h('h2', null, 'What Save will write'), h('p', { class: 'field-help' }, 'Generated from the Workflow file tab, including edits you have not saved yet.')),
      Object.keys(preview.errors || {}).length ? note('bad', 'Some fields are not valid yet: ', Object.entries(preview.errors).map(([key, message]) => `${key}: ${message}`).join('; ')) : null,
      codeBlock(preview.yaml, { label: 'generated YAML', name: 'workflow.yaml' })),
    h('section', { class: 'card stack' },
      head,
      locked ? note('info', h('strong', null, 'The Workflow file tab has unsaved changes; they are in the YAML above. '), 'Save or discard them before editing the file as text, so that one edit cannot overwrite the other.',
        h('div', { class: 'row' },
          button({ label: 'Save them', icon: 'save', small: true, tip: `Write the settings of the Workflow file tab to ${context.label}.`, onClick: saveWorkflow }),
          button({ label: 'Discard them', icon: 'undo', small: true, tip: 'Throw away the unsaved changes of the Workflow file tab.', onClick: discard }))) : null,
      area),
    h('section', { class: 'card stack' },
      h('div', null, h('h2', null, 'The same actions in a terminal'),
        h('p', { class: 'field-help' }, `Run from the repository folder, ${store.boot.root}. These are exactly the commands the UI starts.`
          + (Object.values(context.stand_ins || {}).some(Boolean) ? ' Where a role is a local stand-in, the UI also sets MH_DEMO_SPEED, which only paces the stand-in programs.' : ''))),
      [[['check', '--config', context.path], 'Validate only: problem count, base models, sandbox and round 1. No model calls.'],
        [['search', '--config', context.path], context.demo ? 'Start a new run. Offline stand-ins: nothing is sent to a provider.' : 'Start a new run. Real model calls (tokens and the weekly limit).'],
        [['search', '--config', context.path, '--stop-after', '1'], 'Start a new run that pauses once round 1 (the seed round) is complete.'],
        [['search', '--config', context.path, '--resume'], 'Continue a paused or interrupted run. Between rounds the proposer settings and prompts, the answers, the rounds and the parallelism may change; the rest must not.']].map(([parts, about]) =>
        h('div', { class: 'spread' }, h('div', { class: 'grow' }, h('code', { class: 'mono small' }, command(...parts)), h('div', { class: 'tiny muted' }, about)),
          button({ label: 'Copy', icon: 'copy', small: true, kind: 'ghost', tip: 'Copy this command to the clipboard.', onClick: () => copyText(command(...parts), 'the command') }))))));
  const again = held && [...root.body.querySelectorAll('[data-focus]')].find((element) => element.dataset.focus === held);
  if (again) again.focus({ preventScroll: true });
}

// ------------------------------------------------------------------ saving everything
// For Start, Resume and Check setup, which read the files on disk: write every tab that holds unsaved
// edits, the one on screen first. True only when all of it is on disk.
async function saveAll() {
  if (!root) return !hasUnsaved();
  const written = {
    workflow: () => !dirty || saveWorkflow(),
    yaml: () => !rawDirty() || saveText(),
    prompts: async () => {
      const paths = Object.keys(drafts);
      for (const path of paths) {
        if (await writePrompt(path)) continue;
        promptIndex = Math.max(0, (prompts || []).findIndex((entry) => entry.path === path));  // Show the one that was refused.
        showTab('prompts');
        return false;
      }
      if (paths.length && root) {
        drawTabs();
        if (tab === 'prompts') paintPrompts();
      }
      return true;
    },
  };
  for (const name of [tab, ...Object.keys(written).filter((other) => other !== tab)]) {
    if (!(await written[name]())) return false;
  }
  return !hasUnsaved();
}

onUnsaved({ dirty: hasUnsaved, save: saveAll });

// ------------------------------------------------------------------ page
// The tab bar says which tabs hold unsaved edits, so it is redrawn whenever that changes.
function drawTabs() {
  if (!root) return;
  const mark = (unsaved) => (unsaved ? 'unsaved' : undefined);
  preserve(root.tabs, () => replace(root.tabs, tabs([
    { id: 'workflow', label: 'Workflow file', count: mark(dirty), tip: 'Problem set, rounds and selection, folders, proposer, the two base models, limits and the judge.' },
    { id: 'prompts', label: 'Prompt files', count: mark(promptsDirty()), tip: 'The research prompt and its default task (Start research), the proposer\'s instructions and research instructions, and the judge\'s critic instructions and input template.' },
    { id: 'yaml', label: 'YAML and commands', count: mark(rawDirty()), tip: 'The generated YAML, a plain-text editor, and the equivalent terminal commands.' },
  ], tab, showTab)));
}

function showTab(next) {
  tab = next;
  draw();
}

function draw() {
  if (!root) return;
  drawTabs();
  root.toolbar.hidden = tab !== 'workflow';
  root.validation.hidden = tab !== 'workflow';
  if (tab === 'workflow') { drawToolbar(); drawValidation(); drawWorkflow(); }
  else if (tab === 'prompts') drawPrompts();
  else drawYaml();
}

function drawLive() {
  const live = isLive();
  if (root.wasLive === live) return;
  root.wasLive = live;
  replace(root.live, live ? note('warn', 'A search is running with the saved settings. Edits made now do not affect it. Saving a change to anything but the proposer, the rounds and the parallel evaluations will keep that run from being continued later.') : null);
}

export async function render(container, params) {
  if (!store.context) {
    replace(container, note('info', 'Select a workflow file at the top of the page.'));
    return;
  }
  if (['workflow', 'prompts', 'yaml'].includes(params.tab)) tab = params.tab;
  // Coming back to the page it never left (a link to one of its tabs) must not drop what was typed.
  if (!form || loaded !== store.context.path) adopt(true);
  if (!promptsDirty()) prompts = null;
  root = { tabs: h('div'), toolbar: h('div', { class: 'stack', style: { marginBottom: '16px' } }), validation: h('div', { 'aria-live': 'polite' }), body: h('div'), live: h('div') };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Settings'),
      h('p', null, 'Every value the runner and the judge read. Each field says what it does; Validate checks the whole file with run.py itself before any model is called.'))),
    root.live, root.tabs, root.toolbar, root.validation, root.body);
  drawLive();
  draw();
}

export function update(topic) {
  if (!root) return;
  if (topic === 'state') drawLive();
  if (topic !== 'config' || !store.context) return;
  if (store.context.path !== loaded) {
    // Another workflow file. When the selector at the top chose it, the user has already agreed to leave
    // without saving; when this page moved there itself (Save as), prompt edits stay.
    adopt(!switching);
  } else {
    // The same file was read again, usually right after a save: keep whatever is still unsaved.
    if (!dirty) form = clone(store.context.form);
    if (!rawDirty()) rawText = null;
  }
  draw();
}

export function dispose() {
  root = null;
  // Leaving for another page happens only after the "leave without saving?" question, so nothing typed is kept.
  if (!/^#\/?settings(\?|$)/.test(location.hash)) {
    form = null;
    loaded = null;
    dirty = false;
    errors = {};
    validation = null;
    rawText = null;
    secondModel = '';
    prompts = null;
    drafts = {};
  }
}
