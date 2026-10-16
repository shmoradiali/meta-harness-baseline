// Settings: an editor of the workflow file that keeps every byte. Four tabs:
//   Form      one card per folder group, model, flow and step, in file order, each headed by the file's own comment
//             (the file is the help text); a value is edited in its control, a block (a flow, a step) as YAML.
//   Texts     every text a model is given, in a text area, with the placeholders its steps fill as chips; a text kept
//             in a prompt file (`file:`) is that file, and saving writes the file.
//   YAML      the file as text, saved exactly as typed.
//   Commands  the run.py commands for this file, and Check (run.py check: its warnings next to their lines).
// Edits are drafts keyed by dotted path. "Review and save" asks the server to splice them into the file (each draft
// replaces exactly the span of its one value; comments are never rewritten), shows the diff, and saves exactly that
// if the file is still the one this page read (else: reload). Nothing is ever refused for a warning.

import { get, post, ApiError } from '../api.js';
import { h, button, badge, note, replace, tabs, openDialog, confirmAction, reportError, toast, spinner, copyText, preserve, plural, modelPicker, named, bullets } from '../ui.js';
import { codeBlock } from '../text.js';
import {
  store, selectConfig, reloadConfigs, reloadContext, refreshPlan, isLive, onUnsaved, configPath, configLabel, shipped, outline, modelChoices,
} from '../store.js';
import { flowOf, commentText, commentTitle, titleOf, EFFORTS, offeredEfforts, unofferedEffort, SUB_AGENTS_WORDS } from '../flow.js';
import { plainFlowFigure } from '../diagram.js';
import { pickPath, relativeTo } from './picker.js';

let root = null;
let tab = 'form';
let loaded = null;       // the workflow file the drafts belong to
let changes = {};        // dotted path -> new value: form fields and texts
let blocks = {};         // dotted path -> YAML text: blocks edited as YAML (a flow, a step)
let rawText = null;      // the YAML tab's text; null = as on disk
let fileText = null;     // { text, sha256 }: the whole file as last read, for the YAML tab
let textCache = {};      // texts.<name> -> { text, sha256 } as read from disk
let textName = null;     // the text on screen in the Texts tab
let shippedTexts = null; // the shipped workflow.yaml's texts (name -> sha256), for "differs from the shipped file"
let focusPath = null;    // a dotted path to bring into view (a link from the diagram)
let focusLine = null;    // a line to show in the YAML tab

const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
const dirname = (path) => String(path || '').replace(/[\\/][^\\/]*$/, '');
const bytesOf = (text) => new TextEncoder().encode(String(text)).length;
const linesOf = (text) => (text ? String(text).split('\n').length - (String(text).endsWith('\n') ? 1 : 0) : 0);

// ------------------------------------------------------------------ drafts
const draftCount = () => Object.keys(changes).length + Object.keys(blocks).length;
const rawDirty = () => rawText !== null && fileText !== null && rawText !== fileText.text;

export function hasUnsaved() {
  return draftCount() > 0 || rawDirty();
}

// Every field of the outline by dotted path, with its section (for the model dropdown's backend).
function fieldsByPath() {
  const found = new Map();
  const shape = outline();
  if (!shape) return found;
  const add = (fields) => (fields || []).forEach((item) => found.set(item.path, item));
  Object.values(shape.sections || {}).forEach((section) => add(section.fields));
  Object.values(shape.models || {}).forEach((model) => add(model.fields));
  Object.values(shape.flows || {}).forEach((flow) => { add(flow.fields); (flow.nodes || []).forEach((node) => add(node.fields)); });
  const steps = (list) => (list || []).forEach((step) => { add(step.fields); steps(step.do); });
  steps(shape.steps);
  return found;
}

function currentValue(item) {
  return Object.prototype.hasOwnProperty.call(changes, item.path) ? changes[item.path] : item.value;
}

function setValue(item, value) {
  if (same(value, item.value)) delete changes[item.path];
  else changes[item.path] = value;
  drafted();
}

// After a draft changed: the toolbar and the tab bar say how many drafts there are.
function drafted() {
  drawToolbar();
  drawTabs();
}

function adopt() {
  loaded = configPath();
  changes = {};
  blocks = {};
  rawText = null;
  fileText = null;
  textCache = {};
}

// ------------------------------------------------------------------ warnings beside their lines
// The load-time warnings of the file (/api/workflow) and run.py check's (/api/plan, as it last answered): by line.
const planWarnings = () => (store.plan && store.plan.warnings) || [];

function warningsByLine() {
  const found = new Map();
  const add = (line, text) => {
    if (!line) return;
    if (!found.has(line)) found.set(line, []);
    if (!found.get(line).includes(text)) found.get(line).push(text);
  };
  for (const item of (store.context && store.context.warnings) || []) add(item.line, item.text);
  for (const item of planWarnings()) add(item.line, item.text);
  return found;
}

function allWarnings() {
  const items = [...((store.context && store.context.warnings) || []).map((item) => ({ line: item.line, where: item.path, text: item.text }))];
  for (const item of planWarnings()) {
    if (!items.some((other) => other.line === item.line && other.text === item.text)) items.push({ line: item.line, where: item.where, text: item.text });
  }
  return items;
}

// ------------------------------------------------------------------ controls
function browse(item, input, set) {
  const base = dirname(configPath());
  return button({ label: 'Browse', icon: 'folder', small: true, tip: 'Choose a folder. The path is stored relative to this workflow file when possible.',
    onClick: async () => {
      const picked = await pickPath({ title: item.path, start: item.resolved || base, mode: 'dir' });
      if (!picked) return;
      input.value = relativeTo(base, picked);
      set(input.value);
    } });
}

// The model dropdown: the names this machine's CLI lists for the entry's backend, then "Other".
function modelControl(item, id) {
  const backend = fieldsByPath().get(`${item.path.split('.').slice(0, 2).join('.')}.backend`);
  const value = String(currentValue(item) ?? '');
  return modelPicker({ id, names: modelChoices(backend ? currentValue(backend) : 'codex', value), value, onChange: (name) => setValue(item, name) }).element;
}

// The program (backend) of the model entry a field belongs to, a draft included; '' when the entry names none.
function backendOf(item) {
  const backend = fieldsByPath().get(`${item.path.split('.').slice(0, 2).join('.')}.backend`);
  return backend ? String(currentValue(backend) ?? '') : '';
}

function choices(item) {
  // The efforts offered are low to max, for every model whatever its program (the boot data's efforts_by_backend).
  if (item.kind === 'effort') {
    const boot = store.boot || {};
    const byProgram = offeredEfforts((boot.efforts_by_backend || {})[backendOf(item)]);
    return byProgram.length ? byProgram : EFFORTS;
  }
  if (item.choices && item.choices.length) return item.choices;
  if (item.kind === 'backend') return ['codex', 'claude'];
  if (item.kind === 'web_search') return ['live', 'disabled'];
  if (item.kind === 'reasoning_summary') return ['auto', 'concise', 'detailed', 'none'];
  return [];
}

// A control by the value's kind (the outline's `kind`; an unknown kind falls back on the value's type).
function control(item, locked) {
  const id = 'set-' + item.path.replace(/[^\w-]/g, '-');
  const value = currentValue(item);
  const kind = item.kind || (typeof value === 'boolean' ? 'bool' : typeof value === 'number' ? 'number' : typeof value === 'string' ? 'text' : 'other');
  if (locked) return h('pre', { class: 'code wrap value' }, typeof value === 'string' ? value : JSON.stringify(value));
  if (['backend', 'effort', 'reasoning_summary', 'web_search'].includes(kind)) {
    const options = choices(item);
    const all = options.includes(String(value)) ? options : [...options, String(value)];
    // A value the file has and the list does not offer stays selectable as it is: an effort such as ultra, which run.py
    // still takes with a warning, or a word run.py does not know.
    const unknown = kind === 'effort' ? 'in the file; the pages offer low to max' : 'not one of the words run.py knows';
    return h('select', { id, 'data-focus': id, style: { maxWidth: '18em' }, onchange: (event) => { setValue(item, event.target.value); if (kind === 'backend') drawBody(); } },
      all.map((option) => h('option', { value: option, selected: option === String(value) }, options.includes(option) ? option : `${option} (${unknown})`)));
  }
  if (kind === 'model') return modelControl(item, id);
  if (kind === 'model_ref') {
    const names = Object.keys((outline() && outline().models) || {});
    const all = names.includes(String(value)) ? names : [...names, String(value)];
    return h('select', { id, 'data-focus': id, style: { maxWidth: '18em' }, onchange: (event) => setValue(item, event.target.value) },
      all.map((name) => h('option', { value: name, selected: name === String(value) }, names.includes(name) ? name : `${name} (not under models)`)));
  }
  if (kind === 'model_refs') {
    return h('input', { type: 'text', id, 'data-focus': id, value: [].concat(value || []).join(', '), spellcheck: 'false',
      oninput: (event) => setValue(item, event.target.value.split(',').map((part) => part.trim()).filter(Boolean)) });
  }
  if (kind === 'bool') {
    const label = h('span', null, value ? 'true' : 'false');
    return h('label', { class: 'switch' }, h('input', { type: 'checkbox', id, 'data-focus': id, checked: Boolean(value),
      onchange: (event) => { setValue(item, event.target.checked); label.textContent = event.target.checked ? 'true' : 'false'; } }), label);
  }
  if (kind === 'number') {
    return h('input', { type: 'number', id, 'data-focus': id, step: 'any', value: value === null || value === undefined ? '' : String(value), style: { maxWidth: '14em' },
      oninput: (event) => {
        const text = event.target.value.trim();
        const number = Number(text);
        if (text === '' || !Number.isFinite(number)) delete changes[item.path];
        else setValue(item, number);
        drafted();
      } });
  }
  if (kind === 'list') {
    const numbers = Array.isArray(item.value) && item.value.length && item.value.every((part) => typeof part === 'number');
    const parts = Array.isArray(value) ? value : [value];
    return h('textarea', { id, 'data-focus': id, rows: String(Math.min(8, Math.max(2, parts.length))), spellcheck: 'false', style: { minHeight: '0' },
      oninput: (event) => setValue(item, event.target.value.split('\n').map((line) => line.trim()).filter(Boolean).map((line) => (numbers && Number.isFinite(Number(line)) ? Number(line) : line))) },
    parts.join('\n'));
  }
  if (kind === 'path') {
    const hint = h('span', { class: 'tiny muted mono' }, item.resolved ? `resolves to ${item.resolved}` : '');
    const input = h('input', { type: 'text', id, 'data-focus': id, value: String(value ?? ''), spellcheck: 'false', oninput: (event) => { setValue(item, event.target.value); hint.textContent = ''; } });
    return h('div', null, h('div', { class: 'field-control' }, input, browse(item, input, (next) => setValue(item, next))), hint);
  }
  if (kind === 'formula' || kind === 'text') {
    // A model's api_key written as the key itself (not file:PATH) is not shown on screen.
    const secret = item.key === 'api_key' && !String(value ?? '').trim().startsWith('file:');
    return h('input', { type: secret ? 'password' : 'text', id, 'data-focus': id, value: String(value ?? ''), spellcheck: 'false', class: kind === 'formula' ? 'mono' : null,
      autocomplete: secret ? 'off' : null, oninput: (event) => setValue(item, event.target.value) });
  }
  return h('div', null, h('pre', { class: 'code wrap value' }, JSON.stringify(value, null, 2)),
    h('div', { class: 'tiny muted' }, `Edited in the YAML tab (line ${item.line}), or with Edit as YAML on its card.`));
}

function fieldRow(item, locked, warnings) {
  const changed = Object.prototype.hasOwnProperty.call(changes, item.path);
  const help = [commentText(item.comment), item.trailing, item.help].filter(Boolean).join('\n');
  const mine = warnings.get(item.line) || [];
  return h('div', { class: 'field' + (mine.length ? ' warned' : ''), dataset: { line: String(item.line || ''), path: item.path } },
    h('div', { class: 'field-head' }, h('label', { for: 'set-' + item.path.replace(/[^\w-]/g, '-') }, item.key || item.path.split('.').pop()),
      h('span', { class: 'field-key' }, item.line ? `${item.path} · line ${item.line}` : `${item.path} · not in the file`), item.kind === 'formula' ? badge('formula', 'info') : null,
      changed ? badge('draft', 'warn') : null),
    control(item, locked),
    help ? h('div', { class: 'field-help', style: { whiteSpace: 'pre-wrap' } }, help) : null,
    mine.map((text) => note('warn', text)));
}

// ------------------------------------------------------------------ the form: one card per group, in file order
// A card of the form: its title, the file's comment above it (long ones folded), the warnings of its own line, its body.
function card(title, comment, line, body, extra, path) {
  const text = commentText(comment);
  const lines = text.split('\n');
  const mine = (warningsByLine().get(line) || []).map((words) => note('warn', words));
  return h('section', { class: 'card stack setting-card', dataset: { line: String(line || ''), path: path || '' } },
    h('div', { class: 'spread' }, h('div', null, h('h2', null, title), h('span', { class: 'field-key' }, `${path || ''}${line ? ` · line ${line}` : ''}`)), extra || null),
    text ? (lines.length > 3 ? h('details', { class: 'comment' }, h('summary', null, lines[0]), h('pre', { class: 'comment-text' }, lines.slice(1).join('\n')))
      : h('pre', { class: 'comment-text' }, text)) : null,
    mine,
    body);
}

function fieldsBlock(fields, locked, warnings) {
  return h('div', { class: 'field-grid' }, (fields || []).map((item) => fieldRow(item, locked, warnings)));
}

// The blocks edited as YAML lock the fields under them: the draft replaces the whole block.
const lockedBy = (path) => Object.keys(blocks).find((block) => path === block || path.startsWith(block + '.')) || null;

function blockNote(path) {
  const by = lockedBy(path);
  return by ? note('warn', h('strong', null, `${by} is edited as YAML (a draft). `), 'The fields below show the file as it is on disk; the draft replaces the whole block when you save.',
    h('div', { class: 'row' }, button({ label: 'Drop that draft', icon: 'undo', small: true, tip: 'Throw the YAML draft of this block away.', onClick: () => { delete blocks[by]; drafted(); drawBody(); } }))) : null;
}

function yamlButton(path, title) {
  return button({ label: 'Edit as YAML', icon: 'file', small: true, tip: `Edit the text of ${path} as YAML, comments included: Preview checks it and draws the result, Apply keeps it as a draft.`,
    onClick: () => editBlock(path, title) });
}

function flowCard(name, flow, warnings) {
  const locked = Boolean(lockedBy(flow.path));
  const figure = plainFlowFigure(outline(), flow, { label: `The ${name} flow` });
  return card(`flows.${name}`, flow.comment, flow.line, h('div', { class: 'stack' },
    blockNote(flow.path),
    figure,
    fieldsBlock(flow.fields, locked, warnings),
    (flow.nodes || []).map((node) => h('div', { class: 'card inner stack', dataset: { line: String(node.line || ''), path: node.path } },
      h('div', { class: 'spread' }, h('h3', null, `node ${node.id}: ${titleOf(node)}`), h('span', { class: 'field-key' }, `${node.path} · line ${node.line}`)),
      commentText(node.comment) ? h('pre', { class: 'comment-text' }, commentText(node.comment)) : null,
      fieldsBlock(node.fields, locked, warnings)))),
  yamlButton(flow.path, `flows.${name}`), flow.path);
}

function stepCard(step, warnings, inner) {
  const locked = Boolean(lockedBy(step.path));
  const body = h('div', { class: 'stack' },
    inner ? null : blockNote(step.path),
    fieldsBlock(step.fields, locked, warnings),
    (step.do || []).map((child) => stepCard(child, warnings, true)));
  if (inner) {
    return h('div', { class: 'card inner stack', dataset: { line: String(step.line || ''), path: step.path } },
      h('div', { class: 'spread' }, h('h3', null, `${step.id}: ${titleOf(step)}`), h('span', { class: 'field-key' }, `${step.path} · kind ${step.kind} · line ${step.line}`)),
      commentText(step.comment) ? h('details', { class: 'comment' }, h('summary', null, commentTitle(step.comment)), h('pre', { class: 'comment-text' }, commentText(step.comment).split('\n').slice(1).join('\n'))) : null,
      body);
  }
  return card(`steps.${step.id}: ${titleOf(step)}`, step.comment, step.line, body, yamlButton(step.path, `steps.${step.id}`), step.path);
}

// A model's fast mode (`fast`, off when the file does not say), in the words of its program. Its switch is shown even when
// the file has no such key: switching it on is a draft that adds `fast: true` to the entry.
const FAST_HELP = {
  codex: 'Fast mode: Codex\'s service tier Fast, about 2x speed for more usage.',
  claude: 'Fast mode: Claude Code\'s fast mode, for Opus models only; it draws on the account\'s usage credits (extra usage), and stays off where the account has them off or the model does not have it.',
};

// A Codex model's sub-agents (`sub_agents`, off when the file does not say), shown as fast is; Claude Code ignores the key.
const SUB_AGENTS_HELP = `Sub-agents: ${SUB_AGENTS_WORDS} Every call of this model gets runner.codex_sub_agents, after runner.codex_settings.`;
const CLAUDE_SUB_AGENTS = 'Sub-agents: Codex only. Claude Code ignores it: its sub-agents are ultracode.';

function modelFields(model) {
  const program = backendOf({ path: `${model.path}.fast` });
  const help = FAST_HELP[program] || 'Fast mode: true or false.';
  // An effort of the file that the page does not offer (ultra) says so under its field.
  const effortNote = (item) => unofferedEffort(item.path, currentValue(item));
  const listed = (model.fields || []).map((item) => (item.key === 'fast' ? { ...item, help }
    : item.key === 'sub_agents' ? { ...item, help: program === 'codex' ? SUB_AGENTS_HELP : CLAUDE_SUB_AGENTS }
      : item.key === 'effort' && effortNote(item) ? { ...item, help: [item.help, effortNote(item)].filter(Boolean).join('\n') } : item));
  if (!listed.some((item) => item.key === 'fast')) {
    listed.push({ path: `${model.path}.fast`, key: 'fast', kind: 'bool', value: false, line: null, help: `${help} Not in the file: off.` });
  }
  if (program === 'codex' && !listed.some((item) => item.key === 'sub_agents')) {
    listed.push({ path: `${model.path}.sub_agents`, key: 'sub_agents', kind: 'bool', value: false, line: null, help: `${SUB_AGENTS_HELP} Not in the file: off.` });
  }
  return listed;
}

function modelCard(name, model, warnings) {
  return card(`models.${name}`, model.comment, model.line, fieldsBlock(modelFields(model), Boolean(lockedBy(model.path)), warnings), null, model.path);
}

function sectionCard(name, section, warnings) {
  return card(name, section.comment, section.line, fieldsBlock(section.fields, Boolean(lockedBy(name)), warnings), null, name);
}

// The texts, collapsed to their first line and figures: they are edited in the Texts tab.
function textsCard(section) {
  const shape = outline();
  return card('texts', (section || {}).comment, (section || {}).line, h('div', { class: 'stack', style: { gap: '6px' } },
    (shape.texts || []).map((text) => h('div', { class: 'spread text-line' },
      h('div', null, h('strong', { class: 'mono small' }, text.path), ' ', h('span', { class: 'small muted' }, text.file ? `in ${text.file.path}` : 'in the YAML'),
        changes[text.path] !== undefined ? [' ', badge('draft', 'warn')] : null,
        h('div', { class: 'tiny muted' }, `${plural(text.bytes, 'byte')} · ${plural(text.lines, 'line')} · ${text.final_newline ? 'ends with a line break' : 'no final line break'}`
          + `${(text.placeholders || []).length ? ` · {${text.placeholders.join('}, {')}}` : ''}${(text.used_by || []).length ? ` · used by ${text.used_by.join(', ')}` : ''}`)),
      button({ label: 'Open', icon: 'file', small: true, tip: `Edit ${text.path} in the Texts tab.`, onClick: () => { textName = text.name; showTab('texts'); } })))), null, 'texts');
}

function drawForm() {
  const shape = outline();
  if (!shape) {
    replace(root.body, note('bad', store.context && store.context.error ? `The file cannot be read as YAML: line ${store.context.error.line}, column ${store.context.error.column}: ${store.context.error.message}. Fix it in the YAML tab.` : 'The outline of this file is not available.'));
    return;
  }
  const warnings = warningsByLine();
  const items = [];
  // The comment at the top of the file says how to read it: it heads the form.
  if (commentText(shape.header)) items.push([0, card('About this file', shape.header, 0, null, null, 'header')]);
  for (const [name, section] of Object.entries(shape.sections || {})) {
    if (['models', 'flows', 'steps', 'texts', 'version'].includes(name)) continue;
    items.push([section.line || 0, sectionCard(name, section, warnings)]);
  }
  // The comments that head the models, flows and steps sections explain their keys: each is a card of its own.
  for (const name of ['models', 'flows', 'steps']) {
    const section = (shape.sections || {})[name];
    if (section && commentText(section.comment)) items.push([section.line || 0, card(name, section.comment, section.line, null, null, name)]);
  }
  for (const [name, model] of Object.entries(shape.models || {})) items.push([model.line || 0, modelCard(name, model, warnings)]);
  for (const [name, flow] of Object.entries(shape.flows || {})) items.push([flow.line || 0, flowCard(name, flow, warnings)]);
  for (const step of shape.steps || []) items.push([step.line || 0, stepCard(step, warnings, false)]);
  if ((shape.texts || []).length) items.push([((shape.sections || {}).texts || {}).line || 1e9, textsCard((shape.sections || {}).texts)]);
  items.sort((a, b) => a[0] - b[0]);
  const listed = allWarnings();
  const raw = rawDirty();
  replace(root.body, h('div', { class: 'stack' },
    raw ? note('warn', h('strong', null, 'The YAML tab holds unsaved text for this file. '), 'The form shows the file as it is on disk and is locked until that text is saved or discarded, so that one edit cannot overwrite the other.',
      h('div', { class: 'row' }, button({ label: 'Open that tab', small: true, tip: 'Go to the YAML tab to save or discard the text.', onClick: () => showTab('yaml') }))) : null,
    listed.length ? h('details', { class: 'card', open: true }, h('summary', { style: { cursor: 'pointer', fontWeight: '650' } }, `Warnings (${listed.length})`),
      h('ul', { class: 'small', style: { margin: '8px 0 0', paddingLeft: '1.2em' } }, listed.map((item) => h('li', null, item.line ? h('a', { href: '#', onclick: (event) => { event.preventDefault(); reveal(item.line); } }, `line ${item.line}`) : null,
        item.line ? ': ' : '', item.text))),
      h('p', { class: 'tiny muted' }, 'A warning never stops anything: it says what looks wrong. Each one is also shown next to its field.')) : null,
    h('fieldset', { disabled: raw, style: { border: '0', padding: '0', margin: '0', minWidth: '0', opacity: raw ? '0.6' : null } },
      h('div', { class: 'stack' }, items.map(([, element]) => element)))));
  if (focusPath) {
    const target = [...root.body.querySelectorAll('[data-path]')].find((element) => element.dataset.path === focusPath);
    if (target && target.scrollIntoView) target.scrollIntoView({ block: 'center' });
    focusPath = null;
  }
}

// Bring the field (or card) of a line into view.
function reveal(line) {
  const all = [...root.body.querySelectorAll('[data-line]')].filter((element) => Number(element.dataset.line) && Number(element.dataset.line) <= line);
  const target = all.sort((a, b) => Number(b.dataset.line) - Number(a.dataset.line))[0];
  if (target && target.scrollIntoView) target.scrollIntoView({ block: 'center' });
}

// ------------------------------------------------------------------ a block as YAML (a flow, a step)
async function editBlock(path, title) {
  let source;
  try {
    source = blocks[path] !== undefined ? { text: blocks[path] } : await get('/api/workflow/text', { path: configPath(), key: path });
  } catch (error) {
    reportError(error);
    return;
  }
  const area = h('textarea', { rows: '24', spellcheck: 'false', wrap: 'off', 'aria-label': `${path} as YAML`, id: 'blockText' });
  area.value = source.text;
  const result = h('div', { class: 'stack' });
  const preview = async () => {
    replace(result, spinner('run.py reads the file with this block'));
    try {
      const answer = await post('/api/workflow/preview', { path: configPath(), changes, blocks: { ...blocks, [path]: area.value } });
      const flowName = path.startsWith('flows.') ? path.split('.')[1] : null;
      const flow = flowName && answer.outline ? flowOf(answer.outline, flowName) : null;
      replace(result,
        (answer.warnings || []).length ? note('warn', h('strong', null, `Warnings (${answer.warnings.length}): `),
          bullets(answer.warnings.map((item) => (item.line ? `line ${item.line}: ${item.text}` : item.text)), '4px')) : note('good', 'run.py reads it without a warning.'),
        flow ? plainFlowFigure(answer.outline, flow, { label: `The ${flowName} flow as edited` }) : null,
        answer.diff ? codeBlock(answer.diff, { language: 'diff', label: 'what saving would change' }) : null);
    } catch (error) {
      replace(result, note('bad', error.message));
    }
  };
  const choice = await openDialog({
    title: `Edit ${title} as YAML`,
    body: h('div', { class: 'stack' },
      h('p', { class: 'small' }, `Exactly the text of ${path} in ${configLabel()}, its comments included. Preview has run.py read the whole file with it (nothing is written) and shows the warnings, the diagram and the diff; Apply keeps it as a draft for Review and save.`),
      area,
      h('div', { class: 'row' }, button({ label: 'Preview', icon: 'eye', tip: 'Ask the server to read the file with this block (nothing is written).', onClick: preview })),
      result),
    actions: [
      { label: 'Cancel', tip: 'Close without keeping anything.', value: null },
      { label: 'Apply as a draft', kind: 'primary', tip: 'Keep this text as a draft; Review and save writes it.', value: 'apply' },
    ],
  }).closed;
  if (choice !== 'apply') return;
  if (area.value === source.text && blocks[path] === undefined) return;
  blocks[path] = area.value;
  drafted();
  drawBody();
}

// ------------------------------------------------------------------ review and save
async function reviewAndSave() {
  if (!draftCount()) { toast('There is nothing to save.'); return false; }
  let preview;
  try {
    preview = await post('/api/workflow/preview', { path: configPath(), changes, blocks });
  } catch (error) {
    reportError(error);
    return false;
  }
  const warnings = preview.warnings || [];
  const choice = await openDialog({
    title: `Save ${configLabel()}?`,
    body: h('div', { class: 'stack' },
      shipped() ? note('warn', h('strong', null, `${configLabel()} is the shipped, tracked file. `), 'Save into it, or cancel and use Save as to make a workflow file of your own.') : null,
      h('p', { class: 'small' }, `${plural(draftCount(), 'draft')}: each replaces exactly its own value in the file; every other byte, comments included, stays as it is. A text kept in a prompt file is written to that file.`),
      warnings.length ? note('warn', h('strong', null, `Warnings (${warnings.length}). `), 'They do not stop the save.',
        bullets(warnings.map((item) => (item.line ? `line ${item.line}: ${item.text}` : item.text)), '4px')) : null,
      codeBlock(preview.diff || '(no difference)', { language: 'diff', label: 'the changes', name: 'workflow.diff' })),
    actions: [
      { label: 'Cancel', tip: 'Keep the drafts and close.', value: null },
      { label: shipped() ? 'Save into the shipped file' : 'Save', kind: 'primary', icon: 'save', tip: 'Write exactly this, if the file is still the one this page read.', value: 'save' },
    ],
  }).closed;
  if (choice !== 'save') return false;
  return save({ changes, blocks });
}

async function save(body) {
  try {
    await post('/api/workflow/save', { path: configPath(), base_sha256: store.context.sha256, confirm_shipped: shipped(), changes: {}, blocks: {}, ...body });
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) {
      await openDialog({ title: 'The file changed on disk', body: note('warn', 'The workflow file is not the one this page read: it was changed elsewhere (an editor, git, another tab). Nothing was written. ',
        'Reload it: your drafts stay, and Review and save shows them against the file as it is now.'),
      actions: [{ label: 'Reload the file', kind: 'primary', tip: 'Read the file again; the drafts stay.', value: 'reload' }] }).closed;
      await reloadContext().catch(reportError);
      fileText = null;
      textCache = {};
      draw();
      return false;
    }
    reportError(error);
    return false;
  }
  changes = {};
  blocks = {};
  rawText = null;
  fileText = null;
  textCache = {};
  toast(`Saved ${configLabel()}.`);
  await reloadContext().catch(reportError);
  draw();
  return true;
}

async function saveAs() {
  const input = h('input', { type: 'text', value: 'workflow.local.yaml', id: 'saveAsName', spellcheck: 'false' });
  const result = await openDialog({
    title: 'Save as a new workflow file',
    body: h('div', { class: 'stack' },
      h('p', null, 'The file is written to the workflows/ folder of this repository, with your drafts in it. workflows/workflow.local.yaml is git-ignored, so it is the usual place for your own runs.'),
      h('div', { class: 'field' }, h('label', { for: 'saveAsName' }, 'File name'), input),
      h('p', { class: 'field-help' }, 'Relative paths keep meaning the same folders, since the new file is in the same folder. Texts kept in prompt files keep naming the same files.')),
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
  const send = async (overwrite) => post('/api/workflow/save', { path: configPath(), base_sha256: store.context.sha256, changes, blocks, save_as: name, overwrite });
  let answer;
  try {
    answer = await send(false);
  } catch (error) {
    if (error instanceof ApiError && error.status === 409 && await confirmAction({ title: 'Replace the existing file?', lines: [error.message], confirm: 'Replace', tip: 'Overwrite that file.', danger: true })) {
      try { answer = await send(true); } catch (again) { reportError(again); return; }
    } else {
      if (!(error instanceof ApiError && error.status === 409)) reportError(error);
      return;
    }
  }
  changes = {};
  blocks = {};
  toast(`Saved ${name}.`);
  await reloadConfigs();
  await selectConfig(answer.path || `${dirname(configPath())}/${name}`);
}

async function discard() {
  if (draftCount() && !(await confirmAction({ title: 'Discard the drafts?', lines: [`${plural(draftCount(), 'draft')} of this page are thrown away; the file stays as it is on disk.`],
    confirm: 'Discard', tip: 'Throw the drafts away.', danger: true }))) return;
  changes = {};
  blocks = {};
  draw();
}

// ------------------------------------------------------------------ the Texts tab
async function loadText(item) {
  if (textCache[item.path]) return textCache[item.path];
  const found = await get('/api/workflow/text', { path: configPath(), key: item.path });
  textCache[item.path] = { text: String(found.text ?? ''), sha256: found.sha256 };
  return textCache[item.path];
}

async function loadShippedTexts() {
  if (shippedTexts !== null) return shippedTexts;
  shippedTexts = {};
  const shippedFile = ((store.boot && store.boot.configs) || []).find((item) => item.template && /workflow\.yaml$/.test(item.path));
  if (!shippedFile || shippedFile.path === configPath()) return shippedTexts;
  try {
    const answer = await get('/api/workflow', { path: shippedFile.path });
    for (const text of (answer.outline && answer.outline.texts) || []) shippedTexts[text.name] = { sha256: text.sha256, path: shippedFile.path };
  } catch (error) { /* without the shipped file the comparison is left out */ }
  return shippedTexts;
}

const PLACEHOLDER = /\{([a-z_][a-z0-9_]*)\}/g;

async function drawTexts() {
  const shape = outline();
  if (!shape || !(shape.texts || []).length) { replace(root.body, note('info', 'This workflow file has no texts.')); return; }
  if (!textName || !shape.texts.some((text) => text.name === textName)) textName = shape.texts[0].name;
  const item = shape.texts.find((text) => text.name === textName);
  replace(root.body, spinner(`Reading texts.${item.name}`));
  let saved;
  try {
    saved = await loadText(item);
  } catch (error) {
    if (root && tab === 'texts') replace(root.body, note('bad', error.message));
    return;
  }
  await loadShippedTexts();
  if (!root || tab !== 'texts' || textName !== item.name) return;
  paintText(item, saved);
}

function paintText(item, saved) {
  const shape = outline();
  const draft = changes[item.path];
  const current = draft !== undefined ? draft : saved.text;
  const ends = current.endsWith('\n');
  const crs = /\r/.test(saved.text) || item.carriage_returns;
  const area = h('textarea', { rows: '28', spellcheck: 'false', wrap: 'off', 'aria-label': item.path, 'data-focus': 'text-area', id: 'textArea', readonly: crs || rawDirty() });
  area.value = ends ? current.slice(0, -1) : current;
  const ending = h('input', { type: 'checkbox', id: 'finalNewline', checked: ends, disabled: crs || rawDirty() });
  ending.checked = ends;  // the property, not only the attribute: the text is worked out from it
  const figures = h('div', { class: 'small muted' });
  const chips = h('div', { class: 'row chips' });
  const problems = h('div');
  const head = h('div');
  const list = h('div', { class: 'list' });
  const value = () => area.value + (ending.checked ? '\n' : '');
  const filled = item.filled || [];
  // Names that only a continue text gets (a step's continue_prompt): the session it resumes has them already, so leaving one
  // out is no loss.
  const optional = item.optional || [];
  const chipTip = (name, used) => (used.includes(name) ? `{${name}} is in the text; its step fills it. Click to insert it at the cursor.`
    : optional.includes(name) ? `{${name}} is optional in a continue text: the session it resumes has it already. Click to insert it at the cursor.`
      : `{${name}} is filled by its step but not in the text: its value does not reach the model. Click to insert it at the cursor.`);
  const paintChecks = () => {
    const text = value();
    const used = [...new Set([...text.matchAll(PLACEHOLDER)].map((match) => match[1]))];
    replace(chips, filled.length ? filled.map((name) => h('button', { type: 'button', class: 'chip' + (used.includes(name) ? '' : ' unused'),
      tip: chipTip(name, used), onclick: () => insert(`{${name}}`) }, `{${name}}`))
      : h('span', { class: 'small muted' }, 'No step fills a placeholder of this text: it is sent as it is.'));
    const missing = filled.filter((name) => !used.includes(name) && !optional.includes(name));
    const unknown = used.filter((name) => !filled.includes(name));
    replace(problems,
      missing.length ? note('warn', `${missing.map((name) => `{${name}}`).join(', ')} ${missing.length === 1 ? 'is' : 'are'} not in the text: ${missing.length === 1 ? 'its value does' : 'their values do'} not reach the model. (A warning; you can still save.)`) : null,
      unknown.length ? note('warn', h('span', null, unknown.map((name) => h('span', { class: 'unfilled' }, `{${name}}`)).flatMap((element, index) => (index ? [', ', element] : [element]))),
        ` ${unknown.length === 1 ? 'is' : 'are'} filled by no step: it stays in the text exactly as written. (Braces of LaTeX or JSON are fine; a lower-case {word} is often a missing value.)`) : null);
    replace(figures, `${plural(bytesOf(text), 'byte')} · ${plural(linesOf(text), 'line')} · `, h('label', { class: 'switch small', for: 'finalNewline' }, ending, h('span', null, 'ends with a line break')),
      h('span', null, ` · saved sha256 ${String(saved.sha256 || item.sha256 || '').slice(0, 16)}…`));
  };
  const record = () => {
    const text = value();
    if (text === saved.text) delete changes[item.path];
    else changes[item.path] = text;
    paintChecks();
    drafted();
    drawList();
  };
  const insert = (token) => {
    if (crs || rawDirty()) return;
    const start = typeof area.selectionStart === 'number' ? area.selectionStart : area.value.length;
    const end = typeof area.selectionEnd === 'number' ? area.selectionEnd : start;
    area.value = area.value.slice(0, start) + token + area.value.slice(end);
    record();
  };
  area.addEventListener('input', record);
  ending.addEventListener('change', record);
  const drawList = () => preserve(list, () => replace(list, shape.texts.map((text) => h('button', { type: 'button', class: 'list-item', 'aria-pressed': String(text.name === item.name),
    'data-focus': 'text-' + text.name, tip: commentTitle(text.comment) || text.path, onclick: () => { textName = text.name; drawTexts(); } },
  h('strong', { class: 'mono small' }, text.name), h('span', { class: 'tiny muted' }, `${text.file ? text.file.path : 'in the YAML'} · ${plural(text.bytes, 'byte')}`),
  changes[text.path] !== undefined ? badge('draft', 'warn') : null))));
  const shippedText = shippedTexts && shippedTexts[item.name];
  const differs = shippedText && !item.file && shippedText.sha256 !== item.sha256;
  const sharing = item.file ? shape.texts.filter((other) => other.file && other.file.resolved === item.file.resolved).map((other) => `texts.${other.name}`) : [];
  replace(head, h('div', { class: 'stack', style: { gap: '6px' } },
    h('div', { class: 'spread' }, h('h2', { class: 'mono' }, item.path), h('span', { class: 'field-key' }, `line ${item.line}`)),
    item.file ? note('info', h('strong', null, `Kept in ${item.file.path}`), item.file.resolved ? ` (${item.file.resolved})` : '', '. Saving writes that file, exactly as typed. ',
      sharing.length > 1 ? `Used by ${sharing.join(', ')}.` : '', item.file.exists === false ? ' The file is missing: a step that needs this text pauses until it exists.' : '') : null,
    commentText(item.comment) ? h('pre', { class: 'comment-text' }, commentText(item.comment)) : null,
    (item.used_by || []).length ? h('div', { class: 'small' }, 'Used by ', item.used_by.map((path) => h('span', { class: 'mono' }, path)).flatMap((element, index) => (index ? [', ', element] : [element])), '.') : null,
    crs ? note('warn', 'This text holds carriage returns (CR), which a text area would change: edit it in the YAML tab or in its file, where it keeps every byte.') : null,
    rawDirty() ? note('warn', 'The YAML tab holds unsaved text: save or discard it first.') : null));
  const actions = h('div', { class: 'row' },
    button({ label: 'Preview with real data', icon: 'eye', small: true, tip: 'Have run.py render this text with the values its step would give it now (run.py render). Nothing is sent to a model.',
      onClick: async () => {
        try {
          const shown = await post('/api/workflow/render', { path: configPath(), text: item.name, values: {}, template: changes[item.path] !== undefined ? changes[item.path] : undefined });
          openDialog({ title: `texts.${item.name}, rendered`, body: h('div', { class: 'stack' }, h('p', { class: 'small muted' }, `${plural(shown.bytes, 'byte')}, sha256 ${shown.sha256}. Rendered by run.py with the values of its step.`),
            codeBlock(shown.text, { wrap: true, label: 'rendered text' })) });
        } catch (error) { reportError(error); }
      } }),
    differs ? button({ label: 'Reset to the shipped text', icon: 'undo', small: true, tip: 'Put the text of the shipped workflow.yaml in place of this one (a draft).',
      onClick: async () => {
        try {
          const found = await get('/api/workflow/text', { path: shippedText.path, key: item.path });
          const text = String(found.text || '');
          ending.checked = text.endsWith('\n');
          area.value = ending.checked ? text.slice(0, -1) : text;
          record();
        } catch (error) { reportError(error); }
      } }) : null,
    changes[item.path] !== undefined ? button({ label: 'Drop this draft', icon: 'undo', small: true, kind: 'ghost', tip: 'Show the text as it is saved.', onClick: () => { delete changes[item.path]; drafted(); drawTexts(); } }) : null);
  paintChecks();
  drawList();
  replace(root.body, h('div', { class: 'split' }, list, h('div', { class: 'card stack' }, head,
    h('div', null, h('div', { class: 'small', style: { marginBottom: '4px' } }, 'Placeholders its steps fill (a click inserts one):'), chips),
    area, figures, problems,
    differs ? note('info', 'This text differs from the shipped workflow.yaml\'s.') : null,
    actions)));
}

// ------------------------------------------------------------------ the YAML tab
async function drawYaml() {
  if (fileText === null) {
    replace(root.body, spinner('Reading the file'));
    try {
      const found = await get('/api/workflow/text', { path: configPath() });
      fileText = { text: String(found.text ?? ''), sha256: found.sha256 };
    } catch (error) {
      if (root && tab === 'yaml') replace(root.body, note('bad', error.message));
      return;
    }
  }
  if (!root || tab !== 'yaml') return;
  const locked = draftCount() > 0;
  const head = h('div');
  const area = h('textarea', { rows: '30', spellcheck: 'false', wrap: 'off', 'aria-label': 'Workflow file text', 'data-focus': 'yaml-text', id: 'yamlText', readonly: locked,
    oninput: (event) => {
      const was = rawDirty();
      rawText = event.target.value;
      if (was !== rawDirty()) { drawHead(); drawTabs(); drawToolbar(); }
    } });
  area.value = rawText === null ? fileText.text : rawText;
  const error = store.context && store.context.error;
  function drawHead() {
    preserve(head, () => replace(head, h('div', { class: 'spread' },
      h('div', null, h('h2', null, 'The file as text'), h('p', { class: 'field-help' }, `${configLabel()}, exactly as it is on disk. Saving here writes your text exactly, comments included.`)),
      h('div', { class: 'row' },
        rawDirty() ? badge('unsaved text', 'warn') : null,
        named('text-save', button({ label: 'Save text', icon: 'save', kind: 'primary',
          disabled: locked ? 'The Form and Texts tabs hold drafts. Save or discard them first.' : rawDirty() ? false : 'There is nothing to save.',
          tip: `Write this text to ${configLabel()} exactly as typed.`, onClick: saveText })),
        named('text-discard', button({ label: 'Discard', icon: 'undo', disabled: rawDirty() ? false : 'There are no unsaved changes.', tip: 'Throw away what you typed and show the file as it is on disk.',
          onClick: () => { rawText = null; drawTabs(); drawToolbar(); drawYaml(); } }))))));
  }
  drawHead();
  replace(root.body, h('section', { class: 'card stack' },
    head,
    error ? note('bad', h('strong', null, `Line ${error.line}, column ${error.column}: `), error.message) : null,
    locked ? note('info', h('strong', null, `${plural(draftCount(), 'draft')} of the Form and Texts tabs are not saved. `), 'Save or discard them before editing the file as text, so that one edit cannot overwrite the other.',
      h('div', { class: 'row' },
        button({ label: 'Review and save them', icon: 'save', small: true, tip: 'Show the diff of the drafts and save them.', onClick: reviewAndSave }),
        button({ label: 'Discard them', icon: 'undo', small: true, tip: 'Throw the drafts away.', onClick: discard }))) : null,
    area));
  const line = focusLine || (error ? error.line : null);
  if (line && typeof area.setSelectionRange === 'function') {
    const offset = area.value.split('\n').slice(0, line - 1).join('\n').length + (line > 1 ? 1 : 0);
    try { area.focus(); area.setSelectionRange(offset, offset); } catch (failure) { /* not in view yet */ }
  }
  focusLine = null;
}

async function saveText() {
  if (shipped() && !(await confirmAction({ title: `Save into ${configLabel()}?`, lines: [`${configLabel()} is the shipped, tracked file. Save into it, or cancel and use Save as on the Form tab.`],
    confirm: 'Save into it', tip: 'Write the text into the shipped file.' }))) return false;
  try {
    await post('/api/workflow/save', { path: configPath(), base_sha256: fileText ? fileText.sha256 : store.context.sha256, text: rawText === null ? fileText.text : rawText, confirm_shipped: shipped() });
  } catch (error) {
    if (error instanceof ApiError && error.status === 409) {
      toast('The file changed on disk since this page read it. Nothing was written: copy your text, Discard, and apply it again.', 'bad');
      return false;
    }
    reportError(error);
    return false;
  }
  toast('Saved the text as written.');
  rawText = null;
  fileText = null;
  textCache = {};
  await reloadContext().catch(reportError);
  draw();
  return true;
}

// ------------------------------------------------------------------ the Commands tab
function drawCommands() {
  const python = (store.doctor && store.doctor.runner) || 'python';
  const quote = (part) => (/^[\w@%+=:,./-]+$/.test(part) ? part : store.boot.platform === 'win32' ? `"${part}"` : `'${part.replace(/'/g, '\'\\\'\'')}'`);
  const command = (...parts) => [python, '-B', 'runner/run.py', ...parts].map(quote).join(' ');
  const path = configPath();
  const rows = [
    [['check', '--config', path], 'Read the file, walk its flows dry, count the problems, list the warnings with their lines and where each records folder stands. No model call, nothing written.'],
    [['search', '--config', path], 'Start or continue the search. Real model calls, unless every model is a local stand-in.'],
    [['search', '--config', path, '--pause-after', '1'], 'The same, pausing once round 1 is over (any round N).'],
    [['research', '--config', path], 'Continue the newest research session that has not finished, else start one (papers/ goes to the archive first).'],
    [['research', '--config', path, '--new'], 'Start a new research session (a paused one is marked abandoned first).'],
  ];
  const plan = store.plan;
  const listed = plan ? planWarnings() : null;
  replace(root.body, h('div', { class: 'stack' },
    h('section', { class: 'card stack' },
      h('div', null, h('h2', null, 'The same actions in a terminal'),
        h('p', { class: 'field-help' }, `Run from the repository folder, ${store.boot.root}. These are exactly the commands the UI starts.`)),
      rows.map(([parts, about]) => h('div', { class: 'spread' }, h('div', { class: 'grow' }, h('code', { class: 'mono small' }, command(...parts)), h('div', { class: 'tiny muted' }, about)),
        button({ label: 'Copy', icon: 'copy', small: true, kind: 'ghost', tip: 'Copy this command to the clipboard.', onClick: () => copyText(command(...parts), 'the command') })))),
    h('section', { class: 'card stack' },
      h('div', { class: 'spread' }, h('div', null, h('h2', null, 'Check'), h('p', { class: 'field-help' }, 'run.py check --json on the file as it is on disk: its warnings go next to their fields on the Form tab.')),
        button({ label: 'Check', icon: 'shield', kind: 'primary', tip: 'Run run.py check --json (no model call, nothing written).', onClick: check })),
      listed === null ? h('p', { class: 'small muted' }, 'Not checked yet.')
        : listed.length ? h('ul', { class: 'small', style: { margin: '0', paddingLeft: '1.2em' } }, listed.map((item) => h('li', null, item.line ? `line ${item.line}${item.where ? ` (${item.where})` : ''}: ` : '', item.text)))
          : note('good', 'run.py check found nothing that looks wrong.'),
      plan && plan.flows ? Object.entries(plan.flows).map(([name, flow]) => h('p', { class: 'small' }, h('strong', null, `${name}: `), flow.summary || '',
        flow.next && flow.next.node ? ` Next: round ${flow.next.round || '-'}, ${flow.next.node} (${flow.next.step || ''}).` : '')) : null)));
}

async function check() {
  try {
    await refreshPlan();
    toast(`run.py check: ${plural(planWarnings().length, 'warning')}.`);
    draw();
  } catch (error) { reportError(error); }
}

// ------------------------------------------------------------------ page
// For Start, Continue and Check setup, which read the file on disk: save the drafts (after the review) or the raw text.
async function saveAll() {
  if (!root) return !hasUnsaved();
  if (rawDirty()) return saveText();
  if (draftCount()) return reviewAndSave();
  return true;
}

onUnsaved({ dirty: hasUnsaved, save: saveAll });

function drawToolbar() {
  if (!root) return;
  const count = draftCount();
  const raw = rawDirty() ? 'The YAML tab holds unsaved text for this file. Save or discard it there first.' : false;
  preserve(root.toolbar, () => replace(root.toolbar,
    h('div', { class: 'spread' },
      h('div', { class: 'row' }, h('strong', { class: 'mono' }, configLabel()),
        shipped() ? badge('shipped file: saving asks first', 'info') : null,
        count ? badge(`${plural(count, 'draft')}`, 'warn') : badge('saved', 'good', 'check')),
      h('div', { class: 'row' },
        named('review', button({ label: 'Review and save', icon: 'save', kind: 'primary', disabled: raw || (!count ? 'There is nothing to save.' : false),
          tip: 'Show the diff of the drafts against the file (the server splices them in; nothing else changes), then save exactly that.', onClick: reviewAndSave })),
        named('save-as', button({ label: 'Save as…', icon: 'plus', disabled: raw, tip: 'Write the file with the drafts to a new workflow file in workflows/ and switch to it.', onClick: saveAs })),
        named('discard', button({ label: 'Discard', icon: 'undo', disabled: count ? false : 'There are no drafts.', tip: 'Throw the drafts away.', onClick: discard })))),
    isLive() ? note('warn', 'A search is running with the file as it was when it started. What you save reaches it only after Pause and Continue (run.py reads the file at each start); finished steps keep what they ran with.') : null));
}

function drawTabs() {
  if (!root) return;
  const mark = (unsaved) => (unsaved ? 'draft' : undefined);
  const textDrafts = Object.keys(changes).filter((path) => path.startsWith('texts.')).length;
  preserve(root.tabs, () => replace(root.tabs, tabs([
    { id: 'form', label: 'Form', count: mark(draftCount() - textDrafts > 0), tip: 'One card per folder group, model, flow and step, in file order, each headed by the file\'s own comment.' },
    { id: 'texts', label: 'Texts', count: mark(textDrafts > 0), tip: 'Every text a model is given, with the placeholders its steps fill.' },
    { id: 'yaml', label: 'YAML', count: mark(rawDirty()), tip: 'The file as text, saved exactly as typed.' },
    { id: 'commands', label: 'Commands', tip: 'The run.py commands for this file, and Check.' },
  ], tab, showTab)));
}

function drawBody() {
  if (!root) return;
  if (tab === 'form') preserve(root.body, drawForm);
  else if (tab === 'texts') drawTexts();
  else if (tab === 'yaml') drawYaml();
  else drawCommands();
}

function showTab(next) {
  tab = next;
  draw();
}

function draw() {
  if (!root) return;
  drawTabs();
  drawToolbar();
  drawBody();
}

export async function render(container, params) {
  if (!store.context) {
    replace(container, note('info', 'Select a workflow file at the top of the page.'));
    return;
  }
  if (['form', 'texts', 'yaml', 'commands'].includes(params.tab)) tab = params.tab;
  if (params.focus) { focusPath = params.focus; tab = params.tab || 'form'; }
  if (params.line) { focusLine = Number(params.line) || null; if (!params.tab) tab = 'yaml'; }
  if (params.text) { textName = params.text; tab = 'texts'; }
  // Coming back to the page it never left (a link to one of its tabs) must not drop what was typed.
  if (loaded !== configPath()) adopt();
  shippedTexts = null;
  root = { tabs: h('div'), toolbar: h('div', { class: 'stack', style: { marginBottom: '16px' } }), body: h('div') };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Settings'),
      h('p', null, 'The workflow file itself, each part with its own comment. Saving changes only the values you edited; every other byte stays. What looks wrong is a warning next to its line, never a refusal.'))),
    root.tabs, root.toolbar, root.body);
  draw();
}

export function update(topic) {
  if (!root) return;
  if (topic === 'state') { drawToolbar(); return; }
  if (topic !== 'config' || !store.context) return;
  // Another workflow file: when the selector at the top chose it, the user has already agreed to leave without
  // saving; when this page moved there itself (Save as), its drafts were saved into the new file.
  if (store.context.path !== loaded) adopt();
  draw();
}

export function dispose() {
  root = null;
  // Leaving for another page happens only after the "leave without saving?" question, so nothing typed is kept.
  if (!/^#\/?settings(\?|$)/.test(location.hash)) {
    loaded = null;
    changes = {};
    blocks = {};
    rawText = null;
    fileText = null;
    textCache = {};
  }
}
