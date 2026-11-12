// Instances: the problem set of the selected workflow (one card <id>.md per instance, the instance's input files <id>.<ext>
// beside it, and README.md, the folder's statement of the problem) and, when the workflow names an answers folder, the
// reference answers next to it. Lists what run.py will read, and adds, edits, renames and deletes the cards (problem files) and the
// answer files answers/<id>.md, .txt, .tex and answers/<id>. Nothing here calls a model.

import { get, post } from '../api.js';
import { h, button, badge, note, replace, fmt, plural, kv, confirmAction, reportError, toast, emptyState, spinner, preserve, activate } from '../ui.js';
import { document_ } from '../text.js';
import { problemReference } from '../figures.js';
import { store, configPath, navigate, refreshPlan, runPhase } from '../store.js';

// What a new problem or answer file may end in; '' is a file without an extension.
const EXTENSIONS = ['.md', '.txt', '.tex', ''];
const extensionLabel = (suffix) => suffix || '(none)';
const extensionOf = (value) => (value === undefined || value === null ? '.md' : value);

function extensionSelect(focus, value, onChange) {
  const select = h('select', { 'data-focus': focus, onchange: (event) => onChange(event.target.value) },
    EXTENSIONS.map((item) => h('option', { value: item }, extensionLabel(item))));
  select.value = extensionOf(value);
  return select;
}

let root = null;
let data = null;       // /api/problems
let detail = null;     // /api/problem for the selected problem
let selected = null;   // the selected problem: its file name (a folder) or its id (a CSV or JSONL file)
let mode = 'view';     // view | add | edit | rename | answer: what the detail panel shows
let draft = {};        // what is being typed: { id, suffix, text, sha256 }
let busy = false;      // a change is on its way to the server
let lastLoad = 0;
let request = 0;

const keyOf = (row) => (data && data.mode === 'folder' ? row.file : row.id);
// Whether the folder holds instances (a card with its input beside it), and whether the workflow names an answers folder.
const inputsOf = (row) => row.inputs || [];
const instances = () => Boolean(data) && data.problems.some((row) => inputsOf(row).length);
const withAnswers = () => Boolean(data && data.answers_dir);
const noun = () => (instances() ? 'instance' : 'problem');

// What an instance's card says of its input on the line that names it ("- Graph: `x.sp`, 625 nodes, 10000 arcs" gives
// "625 nodes, 10000 arcs"), else ''; and its kind (the card's first paragraph after its heading).
function inputWords(row) {
  for (const input of inputsOf(row)) {
    const line = (row.statement || '').split('\n').find((text) => text.includes(input.name));
    if (line) return line.slice(line.indexOf(input.name) + input.name.length).replace(/^[`'",:;\s]+/, '').trim();
  }
  return '';
}
const inputSize = (row) => inputsOf(row).reduce((total, input) => total + input.size, 0);
const kindWords = (row) => ((row.statement || '').split(/\n\s*\n/)[1] || row.first_line || '').trim();

function selectedRow() {
  return data ? data.problems.find((row) => keyOf(row) === selected) || null : null;
}

// Where things are, for the sentences on this page: "jobs/" in the repository, else the full path.
function shown(path) {
  return fmt.path(path, store.boot && store.boot.root) || '(not set)';
}

// Every evaluation takes the folder as it is when it starts (problems_in of the workflow file's for_each step).
function eachRoundText() {
  return `every ${noun()}, every round: each evaluation takes the folder as it is when it starts`;
}

// ------------------------------------------------------------------ notes above the table
// Whether the run in the records folder goes on: it does unless it was cancelled (Cancel run), and then the next Start
// begins a new run under a new name instead.
const goesOn = () => Boolean(data && data.run) && runPhase() !== 'cancelled';

// What the run in the records folder makes of this folder. Problems may change between rounds: every evaluation takes
// the folder as it is when it starts, and a difference from the round before is a warning of that round, never a refusal.
function runNotes() {
  const check = data.run;
  if (!check) return [];
  if (!goesOn()) {
    return [note('info', h('strong', null, `The run in the search's records folder${check.path ? ` (${check.path})` : ''} was cancelled. `),
      'The next Start begins a new run under a new name: its first evaluation takes this folder as it is then.')];
  }
  const items = [note('info', h('strong', null, `The search's records folder holds a run${check.path ? ` (${check.path})` : ''}. `),
    `The ${noun()}s may change between its rounds: the next evaluation takes this folder as it is when it starts, and lists what was added, removed or changed since the round before as a warning. `,
    `They change between runs too, so compare rounds of one run on the same ${noun()} (the Rounds page).`,
    withAnswers() ? ' Reference answers may change at any time: a step that reads them takes them as they are when it runs.' : '')];
  if (check.live) {
    items.push(note('info', h('strong', null, 'A search is running on this run. '),
      `An evaluation that has started keeps its list of ${noun()}s (items.json); a change here reaches the next evaluation.`));
  }
  if ((check.changes || []).length) {
    items.push(note('warn', h('strong', null, `Different from the latest evaluation's ${noun()}s: `),
      h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, check.changes.map((line) => h('li', null, line))),
      check.more_changes ? h('p', { class: 'small' }, `and ${check.more_changes} more.`) : null,
      h('p', { class: 'small' }, 'The next evaluation takes the folder as it is and warns about these differences; nothing is refused.')));
  }
  return items;
}

function problemNotes() {
  const items = [];
  if (data.error && data.problems.length) {
    items.push(note('warn', h('strong', null, 'Files run.py leaves out: '), data.error,
      data.errors.length > 1 ? h('details', null, h('summary', null, `All ${data.errors.length} found`),
        h('ul', null, data.errors.map((line) => h('li', { class: 'small' }, line)))) : null,
      h('p', { class: 'small' }, `Each is left out of the evaluations with a warning; the other ${noun()}s are evaluated. The rows marked below show where.`)));
  } else if (data.error && data.mode !== 'folder') {
    items.push(note('bad', data.error));
  }
  if (data.read_only && data.mode !== 'unset') items.push(note('info', data.read_only));
  if (data.left_out) items.push(note('info', `Only the first ${fmt.int(data.problems.length)} rows are listed; ${fmt.int(data.left_out)} more are in the file.`));
  return items;
}

// ------------------------------------------------------------------ summary and table
function drawSummary() {
  const withAnswer = data.problems.filter((row) => row.answers.length).length;
  const kind = { folder: instances() ? 'a folder, one card <id>.md per instance and its input files <id>.<ext> beside it' : 'a folder, one file per problem', file: 'a CSV or JSONL file (read-only here)', missing: 'not found', unset: 'not set' }[data.mode];
  const canAdd = !data.read_only;
  const withInputs = data.problems.filter((row) => inputsOf(row).length);
  replace(root.summary,
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, instances() ? 'Instance set' : 'Problem set'),
      h('p', null, withAnswers() ? 'What the selected workflow file names as folders.problems and folders.answers.' : 'What the selected workflow file names as folders.problems: what each round\'s program runs on.')),
    h('div', { class: 'row' },
      canAdd ? button({ label: instances() ? 'Add instance card' : 'Add problem', icon: 'plus', kind: 'primary',
        tip: instances() ? 'Write a new card <id>.md into the folder (put its input files beside it).' : 'Write a new problem file into the problem folder.', onClick: startAdd }) : null,
      button({ label: 'Refresh', icon: 'refresh', tip: withAnswers() ? 'Read the problem folder and the answers folder again.' : 'Read the folder again.', onClick: () => load(true) }))),
    kv([
      [instances() ? 'Folder' : 'Problems', h('span', { class: 'mono small', style: { overflowWrap: 'anywhere' } }, shown(data.path))],
      ['Kind', kind],
      ['Count', data.mode === 'folder' || data.mode === 'file'
        ? `${plural(data.problems.filter((row) => !row.error).length, noun())}${data.problems.some((row) => row.error) ? ` and ${plural(data.problems.filter((row) => row.error).length, 'file')} run.py leaves out` : ''}${withAnswers() ? `; ${withAnswer} with a reference answer` : ''}` : null],
      ['Inputs', withInputs.length ? `${plural(withInputs.reduce((total, row) => total + inputsOf(row).length, 0), 'file')}, ${fmt.bytes(withInputs.reduce((total, row) => total + inputSize(row), 0))} in all` : null],
      ['Each round', data.mode === 'folder' || data.mode === 'file' ? eachRoundText() : null],
      ['Answers', withAnswers() ? h('span', { class: 'mono small', style: { overflowWrap: 'anywhere' } }, shown(data.answers_dir), data.answers_exists ? '' : ' (not created yet)') : null],
    ]),
    instances() && data.readme ? h('details', null, h('summary', null, `${data.readme.name}: the folder's statement of the problem`),
      document_(data.readme.text, { label: data.readme.name })) : null);
}

function answerCell(row) {
  if (!row.answers.length) return h('span', { class: 'muted' }, '-');
  return badge(row.answers.length === 1 ? row.answers[0] : `${row.answers.length} files`, 'good', 'check');
}

function drawTable() {
  if (!data.problems.length) {
    replace(root.table, emptyIntro());
    return;
  }
  const folder = data.mode === 'folder';
  const inputs = instances();  // a column for the instances' inputs
  const answers = withAnswers();
  const rows = data.problems.map((row) => {
    const key = keyOf(row);
    return h('tr', { class: key === selected ? 'selected' : '', tabindex: '0', dataset: { focus: 'problem-' + key },
      tip: [inputs ? `Show ${row.id}: its card and its input.` : `Show ${row.id}: its statement${answers ? ' and its answer files' : ''}.`, problemReference(data.reference, row.id)].filter(Boolean).join(' '), ...activate(() => select(key)) },
    h('td', null, h('strong', { class: 'mono' }, row.id), row.error ? h('div', null, badge(row.error, 'bad')) : null),
    inputs ? h('td', { class: 'small' }, inputsOf(row).length ? [h('span', { class: 'mono' }, inputsOf(row).map((input) => input.name).join(', ')),
      inputWords(row) ? h('div', { class: 'tiny muted' }, inputWords(row)) : null] : h('span', { class: 'muted', tip: `No ${row.id}.<ext> beside the card.` }, 'no input')) : null,
    inputs ? h('td', { class: 'num nowrap' }, inputsOf(row).length ? fmt.bytes(inputSize(row)) : '-') : null,
    folder && !inputs ? h('td', { class: 'mono small' }, row.file) : null,
    folder && !inputs ? h('td', { class: 'num nowrap' }, fmt.bytes(row.size)) : null,
    folder ? h('td', { class: 'nowrap small' }, fmt.time(row.modified)) : null,
    h('td', { class: 'small' }, fmt.short(inputs ? kindWords(row) : row.first_line, 110)),
    answers ? h('td', null, answerCell(row)) : null);
  });
  preserve(root.table, () => replace(root.table,
    h('div', { class: 'table-wrap', 'data-keep': 'problems', style: { maxHeight: '420px' } }, h('table', null,
      h('thead', null, h('tr', null, h('th', null, 'Id'),
        inputs ? [h('th', null, 'Input'), h('th', { class: 'num' }, 'Input size')] : null,
        folder && !inputs ? [h('th', null, 'File'), h('th', { class: 'num' }, 'Size')] : null, folder ? h('th', null, 'Modified') : null,
        h('th', null, inputs ? 'Kind' : 'First line'), answers ? h('th', null, 'Answer') : null)),
      h('tbody', null, rows))),
    data.ignored.length ? h('details', null, h('summary', { class: 'small' }, `${plural(data.ignored.length, 'entry')} in this folder ${data.ignored.length === 1 ? 'is' : 'are'} not a problem`),
      h('ul', null, data.ignored.map((item) => h('li', { class: 'small' }, h('span', { class: 'mono' }, item.name), ': ', item.reason)))) : null));
}

// What the README of the problem folder says, in short, for an empty set.
function emptyIntro() {
  const canAdd = !data.read_only;
  const intro = data.mode === 'unset'
    ? emptyState('No instance folder is configured', 'Set folders.problems in Settings: the folder of the instances each round\'s program runs on.',
      button({ label: 'Open Settings', icon: 'settings', tip: 'Go to the Settings page.', onClick: () => navigate('settings') }))
    : emptyState('No instances yet', 'Each instance is a card <id>.md with its input files beside it. Copy them into the folder and press Refresh, or add a card here.',
      canAdd ? button({ label: 'Add instance card', icon: 'plus', kind: 'primary', tip: 'Write a new card <id>.md into the folder (put its input files beside it).', onClick: startAdd }) : null);
  return h('div', { class: 'stack' }, intro,
    h('ul', { class: 'small' },
      h('li', null, 'One card per instance: ', h('code', null, '<id>.md'), ' (', h('code', null, '.txt'), ', ', h('code', null, '.tex'), ' or no extension work too), and its input files ', h('code', null, '<id>.<ext>'),
        ' beside it. The card\'s name without its extension is the id; the workflow file says which of its files the program runs on.'),
      h('li', null, 'Ignored: README files, names starting with . or _ (rename a problem to ', h('code', null, '_p3.md'), ' to park it), editor backups (names starting with # or ending in ~), other extensions (a name with a . that is not .md, .txt or .tex) and subfolders.'),
      h('li', null, 'Two files with one id (', h('code', null, 'p1'), ' and ', h('code', null, 'p1.md'), '), ids that differ only in letter case, and links are left out with a warning: copy a file in instead of linking it.'),
      withAnswers() ? h('li', null, 'Optional reference answers: ', h('code', null, 'answers/<id>.md'), ', ', h('code', null, '.txt'), ', ', h('code', null, '.tex'), ', ', h('code', null, 'answers/<id>'), ' without an extension, or a folder ', h('code', null, 'answers/<id>/'), '. Who reads them is up to the workflow file, and they may change between rounds.') : null,
      h('li', null, 'Every evaluation takes every instance of the folder as it is when it starts.')),
    data.readme ? h('details', null, h('summary', null, `The folder's ${data.readme.name}`), document_(data.readme.text, { label: data.readme.name })) : null);
}

// ------------------------------------------------------------------ the detail panel
function field(label, control, help) {
  return h('div', { class: 'field' }, h('label', null, label), control, help ? h('div', { class: 'field-help' }, help) : null);
}

function textarea(value, label, focus) {
  return h('textarea', { rows: '16', spellcheck: 'false', 'aria-label': label, 'data-focus': focus,
    oninput: (event) => { draft.text = event.target.value; } }, value);
}

function runReminder() {
  return goesOn() ? note('info', 'The run in the records folder goes on with the folder as it is: its next evaluation takes this change and warns that the problems differ from the round before.') : null;
}

function addReminder() {
  return goesOn() ? note('info', 'The next evaluation of the run in the records folder includes a new problem (with a warning that the problems changed); earlier rounds keep the problems they had.') : null;
}

function drawAdd() {
  const idInput = h('input', { type: 'text', value: draft.id || '', spellcheck: 'false', placeholder: 'for example sparse-cut-lower-bound', 'data-focus': 'add-id',
    oninput: (event) => { draft.id = event.target.value; } });
  const suffix = extensionSelect('add-suffix', draft.suffix, (value) => { draft.suffix = value; });
  return h('section', { class: 'card stack' },
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'New problem'),
      h('p', null, 'Written to ', h('span', { class: 'mono' }, shown(data.path)), ' as ', h('span', { class: 'mono' }, '<id><extension>'), '.'))),
    h('div', { class: 'field-grid' },
      field('Id', idInput, 'The file name without its extension; it names the problem in the records and in answers/. Not starting with ., _ or #, not ending in ~, no / or \\, not README; without an extension, no . either.'),
      field('Extension', suffix, 'Only the name differs: .md, .txt, .tex and a file without an extension are all read as plain text.')),
    field('Statement', textarea(draft.text || '', 'Problem statement', 'add-text'), 'Exactly what the harness gets. It must not be empty.'),
    addReminder(),
    h('div', { class: 'row' },
      button({ label: 'Add problem', icon: 'save', kind: 'primary', tip: 'Write the new problem file.', onClick: saveAdd }),
      button({ label: 'Cancel', tip: 'Close this form without writing anything.', onClick: () => { mode = 'view'; draft = {}; drawDetail(); } })));
}

function drawAnswers(row) {
  const answers = (detail && detail.answers) || [];
  const canWrite = !data.answers_read_only;
  const items = answers.map((answer) => h('div', { class: 'stack' },
    h('div', { class: 'spread' },
      h('div', { class: 'row' }, h('strong', { class: 'mono small' }, answer.path), answer.size !== null ? h('span', { class: 'tiny muted' }, fmt.bytes(answer.size)) : null,
        answer.editable ? null : badge('read-only here', '')),
      answer.editable && canWrite ? h('div', { class: 'row' },
        answer.note ? null : button({ label: 'Edit', icon: 'file', small: true, tip: `Edit ${answer.path}.`, onClick: () => startAnswer(row, answer) }),
        button({ label: 'Delete', icon: 'x', small: true, kind: 'danger', tip: `Delete ${answer.path} from the answers folder.`, onClick: () => deleteAnswer(row, answer) })) : null),
    answer.note ? h('p', { class: 'small muted' }, answer.note) : h('details', null, h('summary', { class: 'small' }, 'Show the text'), document_(answer.text, { label: answer.path }))));
  return h('div', { class: 'stack' },
    h('h3', null, 'Reference answers'),
    h('p', { class: 'small muted' }, 'Who reads these is up to the workflow file. ',
      `The page edits answers/${row.id}.md, .txt, .tex and answers/${row.id} without an extension; a folder answers/${row.id}/ and other extensions are shown read-only. `,
      'Answers may change between rounds: a step that reads them takes them as they are when it runs.'),
    items.length ? items : h('p', { class: 'small muted' }, 'No reference answer for this problem.'),
    !row.answer_file && canWrite
      ? h('div', null, button({ label: 'Add a reference answer', icon: 'plus', small: true, tip: `Write a reference answer for ${row.id} to ${shown(data.answers_dir)}.`, onClick: () => startAnswer(row, null) }))
      : null,
    data.answers_read_only && data.answers_dir ? h('p', { class: 'small muted' }, data.answers_read_only) : null);
}

function drawView(row) {
  const folder = data.mode === 'folder';
  const writable = folder && !data.read_only;
  const problem = (detail && detail.problem) || row;
  const statement = problem.statement || '';
  return h('section', { class: 'card stack' },
    h('div', { class: 'spread' },
      h('div', { class: 'row' }, h('h2', { class: 'mono' }, row.id), folder ? h('span', { class: 'small muted mono' }, row.file) : null,
        row.error ? badge(row.error, 'bad') : null),
      h('div', { class: 'row' },
        button({ label: 'In the rounds', icon: 'grid', small: true, tip: `Open the rounds view at this ${noun()}: its category and time in every round.`, onClick: () => navigate('rounds', { item: row.id }) }),
        writable && !row.link ? button({ label: 'Edit', icon: 'file', small: true, disabled: problem.truncated ? 'This statement is too long to edit here; use a text editor.' : false,
          tip: `Edit the text of ${row.file}.`, onClick: () => startEdit(row, problem) }) : null,
        writable && !row.link ? button({ label: 'Rename', icon: 'undo', small: true, tip: `Give ${row.file} another id.`, onClick: () => startRename(row) }) : null,
        writable ? button({ label: 'Delete', icon: 'x', small: true, kind: 'danger', tip: `Delete ${row.file} from the folder${inputsOf(row).length ? ` (its input ${inputsOf(row).map((input) => input.name).join(', ')} stays)` : ''}.`, onClick: () => deleteProblem(row) }) : null)),
    folder ? h('p', { class: 'tiny muted' }, `${row.file}: ${fmt.bytes(row.size)}, modified ${fmt.full(row.modified)}`,
      inputsOf(row).length ? `. Its input ${inputsOf(row).map((input) => `${input.name}: ${fmt.bytes(input.size)}`).join(', ')}${inputWords(row) ? ` (${inputWords(row)})` : ''}.` : '') : null,
    row.link ? note('warn', 'This entry is a link. run.py leaves links in the problem folder out, with a warning: delete the link and copy the file in instead.')
      : problem.truncated ? note('info', 'This statement is longer than a million characters, so it is shown cut short.') : null,
    row.link ? null : document_(statement, { label: row.file, name: folder ? row.file : '' }),
    withAnswers() ? drawAnswers(row) : null);
}

function drawEdit(row) {
  return h('section', { class: 'card stack' },
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, `Edit ${row.file}`),
      h('p', null, 'The whole file is replaced by the text below when you save.'))),
    field('Statement', textarea(draft.text, 'Problem statement', 'edit-text'), 'Exactly what the harness gets. It must not be empty.'),
    runReminder(),
    h('div', { class: 'row' },
      button({ label: 'Save', icon: 'save', kind: 'primary', tip: `Write this text to ${row.file}.`, onClick: () => saveEdit(row) }),
      button({ label: 'Cancel', tip: 'Close the editor without writing anything.', onClick: () => { mode = 'view'; draft = {}; drawDetail(); } })));
}

function drawRename(row) {
  const suffix = row.file.slice(row.id.length);
  const input = h('input', { type: 'text', value: draft.id, spellcheck: 'false', 'data-focus': 'rename-id', oninput: (event) => { draft.id = event.target.value; } });
  // The answer files a rename moves along (problems.answer_editable on the server); the rest keep the old id.
  const moving = ((detail && detail.answers) || []).filter((answer) => answer.editable).map((answer) => answer.path);
  const movingNames = moving.length ? moving : row.answer_file ? [row.answer_file] : [];
  const others = row.answers.filter((path) => !movingNames.includes(path));
  return h('section', { class: 'card stack' },
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, `Rename ${row.file}`),
      h('p', null, suffix ? `The file keeps its extension (${suffix}).` : 'The file keeps having no extension.',
        movingNames.length ? ` ${movingNames.map((name) => 'answers/' + name).join(' and ')} ${movingNames.length === 1 ? 'is' : 'are'} renamed with it, keeping ${movingNames.length === 1 ? 'its' : 'their'} extension.` : ''))),
    field('New id', input, 'Not starting with ., _ or #, not ending in ~, no / or \\, not README, not another problem\'s id in any letter case' + (suffix ? '.' : ', and no . (the file has no extension).')),
    others.length ? note('warn', `These answer files keep the old id and no longer match after the rename; move them by hand: ${others.join(', ')}.`) : null,
    runReminder(),
    h('div', { class: 'row' },
      button({ label: 'Rename', icon: 'save', kind: 'primary', tip: 'Rename the problem file.', onClick: () => saveRename(row) }),
      button({ label: 'Cancel', tip: 'Keep the current id.', onClick: () => { mode = 'view'; draft = {}; drawDetail(); } })));
}

// The answer file the form writes: the one being edited, or the new <id><extension>.
const answerFileName = (row) => (draft.file ? draft.file : row.id + extensionOf(draft.suffix));

function drawAnswerEdit(row) {
  const name = answerFileName(row);
  const label = h('span', { class: 'mono' }, `${shown(data.answers_dir)}/${name}`);
  const suffix = draft.file ? null : extensionSelect('answer-suffix', draft.suffix, (value) => {
    draft.suffix = value;
    label.textContent = `${shown(data.answers_dir)}/${answerFileName(row)}`;
  });
  return h('section', { class: 'card stack' },
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, draft.file ? `Edit answers/${name}` : 'New reference answer'),
      h('p', null, 'A reference answer for ', h('strong', { class: 'mono' }, row.id), ': a proof, notes, or a strong model\'s trajectory. Who reads it is up to the workflow file.'))),
    suffix ? field('Extension', suffix, 'Only the name differs: all are read as plain text. A folder answers/<id>/ can hold several files; create it by hand.') : null,
    field('Answer', textarea(draft.text, 'Reference answer', 'answer-text'), h('span', null, 'Written to ', label, '.')),
    goesOn() ? note('info', 'The run in the records folder goes on with the new text: a step that reads the answers takes them as they are when it runs.') : null,
    h('div', { class: 'row' },
      button({ label: 'Save', icon: 'save', kind: 'primary', tip: 'Write the answer file.', onClick: () => saveAnswer(row) }),
      button({ label: 'Cancel', tip: 'Close the editor without writing anything.', onClick: () => { mode = 'view'; draft = {}; drawDetail(); } })));
}

function drawDetail() {
  if (!root) return;
  if (mode === 'add') {
    preserve(root.detail, () => replace(root.detail, drawAdd()));
    return;
  }
  const row = selectedRow();
  if (!row) {
    mode = 'view';
    replace(root.detail, data && data.problems.length ? h('p', { class: 'small muted' }, instances() ? 'Select an instance to read its card.' : `Select a problem to read its statement${withAnswers() ? ' and its answers' : ''}.`) : null);
    return;
  }
  const view = { edit: drawEdit, rename: drawRename, answer: drawAnswerEdit }[mode] || drawView;
  preserve(root.detail, () => replace(root.detail, view(row)));
}

// ------------------------------------------------------------------ actions
async function startAdd() {
  if (mode === 'add' || !(await leaveForm())) return;
  mode = 'add';
  draft = { id: '', suffix: '.md', text: '' };
  drawDetail();
  root.detail.scrollIntoView({ block: 'nearest' });
  const input = root.detail.querySelector('input');
  if (input) input.focus();
}

function startEdit(row, problem) {
  mode = 'edit';
  draft = { text: problem.statement || '', sha256: row.sha256 };
  drawDetail();
}

function startRename(row) {
  mode = 'rename';
  draft = { id: row.id };
  drawDetail();
}

function startAnswer(row, answer) {
  mode = 'answer';
  draft = answer ? { file: answer.path, text: answer.text, sha256: answer.sha256 || null } : { file: null, suffix: '.md', text: '', sha256: null };
  drawDetail();
}

// Send one change; the answer is the new listing. Resolves to it, or to null when the server could not make it.
// `problemSet`: the change is to the problem files, which the run's next evaluation takes as they are.
async function change(endpoint, body, done, problemSet = true) {
  if (busy) return null;
  busy = true;
  try {
    const answer = await post(endpoint, { config: configPath(), ...body });
    data = answer;
    toast(done);
    if (problemSet && goesOn()) toast('The next evaluation of the run takes the folder as it is now, and warns that its problems changed.');
    return answer;
  } catch (error) {
    reportError(error);
    return null;
  } finally {
    busy = false;
  }
}

async function saveAdd() {
  const suffix = extensionOf(draft.suffix);
  const name = (draft.id || '') + suffix;
  const answer = await change('/api/problem/add', { id: draft.id, suffix, text: draft.text || '' }, `Added ${name}.`);
  if (!answer) return;
  mode = 'view';
  draft = {};
  selected = name;
  await afterChange();
}

async function saveEdit(row) {
  const answer = await change('/api/problem/save', { file: row.file, text: draft.text, sha256: draft.sha256 }, `Saved ${row.file}.`);
  if (!answer) return;
  mode = 'view';
  draft = {};
  await afterChange();
}

async function saveRename(row) {
  const answer = await change('/api/problem/rename', { file: row.file, id: draft.id }, `Renamed ${row.file}.`);
  if (!answer) return;
  if (answer.answers_left && answer.answers_left.length) toast(`Still under the old id: ${answer.answers_left.join(', ')}. Move them by hand.`, 'bad');
  mode = 'view';
  draft = {};
  selected = answer.saved;
  await afterChange();
}

async function deleteProblem(row) {
  const ok = await confirmAction({
    title: `Delete ${row.file}?`,
    lines: [
      h('p', null, 'This deletes ', h('span', { class: 'mono' }, `${shown(data.path)}/${row.file}`), ' from the disk. The UI cannot bring it back.'),
      row.answers.length ? `Its answer files stay in the answers folder: ${row.answers.join(', ')}.` : null,
      goesOn() ? note('info', 'The run in the records folder goes on: its next evaluation leaves this problem out and warns that the problems changed.') : null,
      'To leave a problem out without deleting it, rename its file to start with _ in a file manager: run.py skips such files.',
    ].filter(Boolean),
    confirm: 'Delete problem', tip: `Delete ${row.file}.`, danger: true,
  });
  if (!ok) return;
  const answer = await change('/api/problem/delete', { file: row.file }, `Deleted ${row.file}.`);
  if (!answer) return;
  selected = null;
  mode = 'view';
  await afterChange();
}

async function saveAnswer(row) {
  const name = answerFileName(row);
  const body = draft.file ? { id: row.id, file: draft.file } : { id: row.id, suffix: extensionOf(draft.suffix) };
  const answer = await change('/api/answer/save', { ...body, text: draft.text, sha256: draft.sha256 || '' }, `Saved answers/${name}.`, false);
  if (!answer) return;
  mode = 'view';
  draft = {};
  await afterChange();
}

async function deleteAnswer(row, file) {
  const name = file.path;
  const ok = await confirmAction({
    title: `Delete answers/${name}?`,
    lines: [
      h('p', null, 'This deletes ', h('span', { class: 'mono' }, `${shown(data.answers_dir)}/${name}`), ' from the disk. The UI cannot bring it back.'),
      goesOn() ? 'The run in the records folder goes on without it: a step that reads the answers takes them as they are when it runs.' : null,
    ].filter(Boolean),
    confirm: 'Delete answer', tip: `Delete answers/${name}.`, danger: true,
  });
  if (!ok) return;
  const answer = await change('/api/answer/delete', { id: row.id, file: name }, `Deleted answers/${name}.`, false);
  if (!answer) return;
  await afterChange();
}

async function afterChange() {
  lastLoad = Date.now();
  drawAll();
  refreshPlan().catch(() => {});  // What run.py check says about the problem folder has changed too.
  await loadDetail();
}

// ------------------------------------------------------------------ loading
function drawAll() {
  if (!root) return;
  if (!data) {
    replace(root.notes);
    replace(root.summary, spinner('Reading the problem set'));
    replace(root.table);
    replace(root.detail);
    return;
  }
  if (selected !== null && !selectedRow()) selected = null;
  preserve(root.notes, () => replace(root.notes, [...problemNotes(), ...runNotes()]));
  drawSummary();
  drawTable();
  drawDetail();
}

// Leaving a form that holds typed text asks first; nothing typed is lost without a word.
async function leaveForm() {
  if (mode === 'view') return true;
  return confirmAction({
    title: 'Discard what you typed?',
    lines: ['The form on this page holds text that is not saved. Going on discards it.'],
    confirm: 'Discard', tip: 'Close the form and lose the unsaved text.', cancel: 'Keep editing', danger: true,
  });
}

async function select(key) {
  if (key === selected && mode !== 'add') return;
  if (!(await leaveForm())) return;
  selected = key;
  mode = 'view';
  draft = {};
  detail = null;
  drawTable();
  drawDetail();
  await loadDetail();
}

async function loadDetail() {
  const row = selectedRow();
  const page = root;
  if (!row || !page) return;
  const key = keyOf(row);
  try {
    const answer = await get('/api/problem', data.mode === 'folder' ? { config: configPath(), file: row.file } : { config: configPath(), id: row.id });
    if (root !== page || selected !== key) return;
    detail = answer;
    if (mode === 'view') drawDetail();
  } catch (error) {
    if (root === page && selected === key) replace(root.detail, note('bad', error.message));
  }
}

async function load(force) {
  const page = root;
  const config = configPath();
  if (!page || !config || (!force && Date.now() - lastLoad < 8000)) return;
  lastLoad = Date.now();
  const mine = (request += 1);
  try {
    const answer = await get('/api/problems', { config });
    if (root !== page || mine !== request || config !== configPath()) return;
    const changed = JSON.stringify(answer) !== JSON.stringify(data);
    data = answer;
    if (!changed && !force) return;
    if (mode === 'view') {
      drawAll();
      await loadDetail();
    } else {
      // Something is being typed: the form stays as it is, the rest follows the disk.
      preserve(root.notes, () => replace(root.notes, [...problemNotes(), ...runNotes()]));
      drawSummary();
      drawTable();
    }
  } catch (error) {
    if (root !== page || mine !== request) return;
    replace(root.summary, note('bad', error.message));
  }
}

export async function render(container, params) {
  data = null;
  detail = null;
  mode = 'view';
  draft = {};
  selected = params.file || params.id || null;
  root = { notes: h('div', { class: 'stack' }), summary: h('section', { class: 'card stack' }), table: h('section', { class: 'card stack' }), detail: h('div', { class: 'stack' }) };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Instances'),
      h('p', null, 'The instances the search evaluates (folders.problems): one card per instance, which says what it is and how it was made, with its input files beside it. ',
        'The folder\'s README.md states the problem. Who reads which of these files is up to the workflow file. Nothing on this page calls a model.'))),
    h('div', { class: 'stack' }, root.notes, root.summary, root.table, root.detail));
  drawAll();
  await load(true);
}

export function update(topic) {
  if (!root) return;
  if (topic === 'config') {
    data = null;
    detail = null;
    selected = null;
    mode = 'view';
    draft = {};
    drawAll();
    load(true);
    return;
  }
  if (topic === 'state') load(false);
  if (topic === 'plan' && data) {
    // run.py check was asked again (a change here, or a visit to another page): the notes follow what it says.
    preserve(root.notes, () => replace(root.notes, [...problemNotes(), ...runNotes()]));
    drawTable();
  }
}

export function dispose() {
  root = null;
}
