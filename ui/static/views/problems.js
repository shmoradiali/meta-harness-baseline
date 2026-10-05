// Problems: the problem set of the selected workflow (the folder jobs/ by default) and the reference
// answers next to it. Lists what run.py will read, and adds, edits, renames and deletes problem files
// and the answer files answers/<id>.md, .txt, .tex and answers/<id>. Nothing here calls a model.

import { get, post } from '../api.js';
import { h, button, badge, note, replace, fmt, kv, document_, confirmAction, reportError, toast, emptyState, spinner, preserve, activate } from '../ui.js';
import { store, configPath, navigate, refreshPlan, addedIds, addedOffer, addedRunning, roundTwoStarted, startAddProblems } from '../store.js';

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
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`;

function selectedRow() {
  return data ? data.problems.find((row) => keyOf(row) === selected) || null : null;
}

// Where things are, for the sentences on this page: "jobs/" in the repository, else the full path.
function shown(path) {
  return fmt.path(path, store.boot && store.boot.root) || '(not set)';
}

function batchText() {
  const form = (store.context && store.context.form) || {};
  const size = Number((form.benchmark || {}).batch_size) || 0;
  return size ? `a fresh random sample of ${size} each round` : 'every problem, every round (batch_size 0)';
}

// ------------------------------------------------------------------ notes above the table
// A button of a note on this page: it keeps the keyboard focus when the notes are redrawn.
function noteButton(name, options) {
  const element = button(options);
  element.dataset.focus = name;
  return element;
}

// The problems of the folder that the run does not list (run.py's resume check), what Continue does with them, and
// what can be done meanwhile.
function addedNote(ids, resume) {
  const offer = addedOffer();
  return note('info', h('strong', null, `${plural(ids.length, 'problem')} ${ids.length === 1 ? 'was' : 'were'} added since that run started: `), ids.join(', '), '. ',
    `Continue includes ${ids.length === 1 ? 'it' : 'them'} after a confirmation: round 1 then also evaluates ${ids.length === 1 ? 'it' : 'them'}, reusing every evaluation that exists`,
    (resume.parts || []).includes('source') ? ' (and asks to accept the new runner code too)' : '', '. ',
    addedRunning() ? 'A separate process is evaluating them now; the Overview shows it.' : '',
    offer ? h('div', { class: 'row' }, noteButton('added-start', { label: 'Evaluate the added problems now', icon: 'play', small: true,
      tip: 'Run run.py add-problems: round 1\'s harness is run on exactly these problems, in a process of its own. You confirm first.', onClick: startAddProblems })) : null);
}

function runNotes() {
  const check = data.run;
  if (!check) return [];
  const items = [note('warn', h('strong', null, `The run folder holds a run (${check.run_id || 'unnamed'}). `),
    'The problems are part of its identity: after an edit, a rename or a deletion of a problem file here, Continue refuses that run. ',
    'A problem added here is the exception while round 2 has not started: Continue can include it after a confirmation. ',
    'The reference answers are not part of the identity: you may add, edit or delete them between rounds, and the proposer reads them as they are at its next round. ',
    'To use a changed problem set, start a new run: set a new search.run_dir in Settings (the memory folder can stay).')];
  if (check.live) {
    items.push(note('info', h('strong', null, 'A search is running on this run. '),
      'It read its problems when it started, so changes to them do not reach it; they only keep it from being continued later.'));
  }
  if (check.changes.length) {
    const ids = addedIds();
    const resume = (store.plan && store.plan.ok && store.plan.resume) || {};
    if (ids.length && resume.new_problems && !roundTwoStarted()) {
      items.push(addedNote(ids, resume));
    } else if (ids.length && !resume.new_problems && !roundTwoStarted()) {
      items.push(note('warn', h('strong', null, `${plural(ids.length, 'problem')} added since that run started, but Continue is refused as things stand: `),
        'something else changed too (Settings > Validate lists it). Added problems can be included only while nothing else differs, apart from the runner code.'));
    } else {
      items.push(note('bad', h('strong', null, ids.length && roundTwoStarted() ? 'Problems were added after round 2 started, so Continue is refused: '
        : 'Problems changed since that run started, so Continue is refused: '),
      h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, check.changes.map((line) => h('li', null, line))),
      check.more_changes ? h('p', { class: 'small' }, `and ${check.more_changes} more.`) : null,
      h('p', { class: 'small' }, ids.length && roundTwoStarted() ? 'Round 2\'s candidate was written for the problem set of round 1, so they cannot join this run: take them out again, or start a new run in a new run folder.'
        : 'Undo these changes to continue it, or start a new run in a new run folder.')));
    }
  }
  return items;
}

function problemNotes() {
  const items = [];
  if (data.error && data.problems.length) {
    items.push(note('bad', h('strong', null, 'run.py refuses this problem set: '), data.error,
      data.errors.length > 1 ? h('details', null, h('summary', null, `All ${data.errors.length} problems found`),
        h('ul', null, data.errors.map((line) => h('li', { class: 'small' }, line)))) : null,
      h('p', { class: 'small' }, 'Check, Start and Resume fail until this is fixed. The rows marked below show where.')));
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
  const kind = { folder: 'a folder, one file per problem', file: 'a CSV or JSONL file (read-only here)', missing: 'not found', unset: 'not set' }[data.mode];
  const canAdd = !data.read_only;
  replace(root.summary,
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Problem set'),
      h('p', null, 'What the selected workflow file names as benchmark.path and storage.answers_dir.')),
    h('div', { class: 'row' },
      canAdd ? button({ label: 'Add problem', icon: 'plus', kind: 'primary', tip: 'Write a new problem file into the problem folder.', onClick: startAdd }) : null,
      button({ label: 'Refresh', icon: 'refresh', tip: 'Read the problem folder and the answers folder again.', onClick: () => load(true) }))),
    kv([
      ['Problems', h('span', { class: 'mono small', style: { overflowWrap: 'anywhere' } }, shown(data.path))],
      ['Kind', kind],
      ['Count', data.mode === 'folder' || data.mode === 'file'
        ? `${plural(data.problems.filter((row) => !row.error).length, 'problem')}${data.problems.some((row) => row.error) ? ` and ${plural(data.problems.filter((row) => row.error).length, 'file')} run.py refuses` : ''}; ${withAnswer} with a reference answer` : null],
      ['Each round', data.mode === 'folder' || data.mode === 'file' ? batchText() : null],
      ['Answers', h('span', { class: 'mono small', style: { overflowWrap: 'anywhere' } }, shown(data.answers_dir), data.answers_exists ? '' : ' (not created yet)')],
    ]));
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
  // The problems the run in the run folder does not list: added after it started (run.py's resume check).
  const added = new Set(data.run ? addedIds() : []);
  const rows = data.problems.map((row) => {
    const key = keyOf(row);
    return h('tr', { class: key === selected ? 'selected' : '', tabindex: '0', dataset: { focus: 'problem-' + key },
      tip: `Show ${row.id}: its statement and its answer files.`, ...activate(() => select(key)) },
    h('td', null, h('strong', { class: 'mono' }, row.id), row.error ? h('div', null, badge(row.error, 'bad')) : null,
      added.has(row.id) ? h('div', null, h('span', { class: 'badge info', tip: 'Added to the problem folder after the run in the run folder started: the run does not list it yet. Continue can include it.' }, 'added')) : null),
    folder ? h('td', { class: 'mono small' }, row.file) : null,
    folder ? h('td', { class: 'num nowrap' }, fmt.bytes(row.size)) : null,
    folder ? h('td', { class: 'nowrap small' }, fmt.time(row.modified)) : null,
    h('td', { class: 'small' }, fmt.short(row.first_line, 110)),
    h('td', null, answerCell(row)));
  });
  preserve(root.table, () => replace(root.table,
    h('div', { class: 'table-wrap', 'data-keep': 'problems', style: { maxHeight: '420px' } }, h('table', null,
      h('thead', null, h('tr', null, h('th', null, 'Id'), folder ? [h('th', null, 'File'), h('th', { class: 'num' }, 'Size'), h('th', null, 'Modified')] : null,
        h('th', null, 'First line'), h('th', null, 'Answer'))),
      h('tbody', null, rows))),
    data.ignored.length ? h('details', null, h('summary', { class: 'small' }, `${plural(data.ignored.length, 'entry')} in this folder ${data.ignored.length === 1 ? 'is' : 'are'} not a problem`),
      h('ul', null, data.ignored.map((item) => h('li', { class: 'small' }, h('span', { class: 'mono' }, item.name), ': ', item.reason)))) : null));
}

// What the README of the problem folder says, in short, for an empty set.
function emptyIntro() {
  const canAdd = !data.read_only;
  const intro = data.mode === 'unset'
    ? emptyState('No problem set is configured', 'Set benchmark.path in Settings. The shipped workflows use ../jobs, the folder jobs/ in this repository.',
      button({ label: 'Open Settings', icon: 'settings', tip: 'Go to the Settings page.', onClick: () => navigate('settings') }))
    : emptyState('No problems yet', 'Each problem is one file in this folder. Add the first one here, or copy files into the folder and press Refresh.',
      canAdd ? button({ label: 'Add problem', icon: 'plus', kind: 'primary', tip: 'Write a new problem file into the problem folder.', onClick: startAdd }) : null);
  return h('div', { class: 'stack' }, intro,
    h('ul', { class: 'small' },
      h('li', null, 'One file per problem: ', h('code', null, '<id>.md'), ', ', h('code', null, '<id>.txt'), ', ', h('code', null, '<id>.tex'), ' or a file without an extension, ', h('code', null, '<id>'),
        '. The file name without its extension is the id; the text is the exact statement the base models read (UTF-8, Markdown and LaTeX are fine).'),
      h('li', null, 'Ignored: README files, names starting with . or _ (rename a problem to ', h('code', null, '_p3.md'), ' to park it), editor backups (names starting with # or ending in ~), other extensions (a name with a . that is not .md, .txt or .tex) and subfolders.'),
      h('li', null, 'Two files with one id (', h('code', null, 'p1'), ' and ', h('code', null, 'p1.md'), '), ids that differ only in letter case, and links are errors: copy a file in instead of linking it.'),
      h('li', null, 'Optional reference answers: ', h('code', null, 'answers/<id>.md'), ', ', h('code', null, '.txt'), ', ', h('code', null, '.tex'), ', ', h('code', null, 'answers/<id>'), ' without an extension, or a folder ', h('code', null, 'answers/<id>/'), '. Only the proposer reads them, and they may change between rounds.'),
      h('li', null, 'Every round evaluates every problem unless benchmark.batch_size says otherwise.')),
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
  return data.run ? note('warn', 'Saving changes the problem set of the run in the run folder: Continue will refuse that run afterwards.') : null;
}

// A new problem is the one change Continue can include (before round 2 starts).
function addReminder() {
  return data.run ? note('info', 'The run in the run folder does not list a new problem. While round 2 has not started, Continue can include it after a confirmation '
    + '(round 1 then also evaluates it), and Evaluate the added problems now (Overview) can evaluate it first. Once round 2 exists, it cannot join that run.') : null;
}

function drawAdd() {
  const idInput = h('input', { type: 'text', value: draft.id || '', spellcheck: 'false', placeholder: 'for example sparse-cut-lower-bound', 'data-focus': 'add-id',
    oninput: (event) => { draft.id = event.target.value; } });
  const suffix = extensionSelect('add-suffix', draft.suffix, (value) => { draft.suffix = value; });
  return h('section', { class: 'card stack' },
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'New problem'),
      h('p', null, 'Written to ', h('span', { class: 'mono' }, shown(data.path)), ' as ', h('span', { class: 'mono' }, '<id><extension>'), '.'))),
    h('div', { class: 'field-grid' },
      field('Id', idInput, 'The file name without its extension; it names the problem in memory/ and answers/. Not starting with ., _ or #, not ending in ~, no / or \\, not README; without an extension, no . either.'),
      field('Extension', suffix, 'Only the name differs: .md, .txt, .tex and a file without an extension are all read as plain text.')),
    field('Statement', textarea(draft.text || '', 'Problem statement', 'add-text'), 'Exactly what the base models will read. It must not be empty.'),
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
    h('p', { class: 'small muted' }, 'Only the proposer reads these, to compare the harness\'s trajectories with them; the harness, the base models and the judge never see them. ',
      `The page edits answers/${row.id}.md, .txt, .tex and answers/${row.id} without an extension; a folder answers/${row.id}/ and other extensions are shown read-only. `,
      'Answers may change between rounds: they do not stop a paused run from continuing.'),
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
        !row.error && statement.trim() ? button({ label: 'Solve one', icon: 'solve', small: true, tip: 'Open Solve one with this problem selected.', onClick: () => navigate('solve', { problem: row.id }) }) : null,
        writable && !row.link ? button({ label: 'Edit', icon: 'file', small: true, disabled: problem.truncated ? 'This statement is too long to edit here; use a text editor.' : false,
          tip: `Edit the text of ${row.file}.`, onClick: () => startEdit(row, problem) }) : null,
        writable && !row.link ? button({ label: 'Rename', icon: 'undo', small: true, tip: `Give ${row.file} another id.`, onClick: () => startRename(row) }) : null,
        writable ? button({ label: 'Delete', icon: 'x', small: true, kind: 'danger', tip: `Delete ${row.file} from the problem folder.`, onClick: () => deleteProblem(row) }) : null)),
    folder ? h('p', { class: 'tiny muted' }, `${fmt.bytes(row.size)}, modified ${fmt.full(row.modified)}`) : null,
    row.link ? note('bad', 'This entry is a link. run.py refuses links in the problem folder: delete the link and copy the file in instead.')
      : problem.truncated ? note('info', 'This statement is longer than a million characters, so it is shown cut short.') : null,
    row.link ? null : document_(statement, { label: row.file, name: folder ? row.file : '' }),
    drawAnswers(row));
}

function drawEdit(row) {
  return h('section', { class: 'card stack' },
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, `Edit ${row.file}`),
      h('p', null, 'The whole file is replaced by the text below when you save.'))),
    field('Statement', textarea(draft.text, 'Problem statement', 'edit-text'), 'Exactly what the base models will read. It must not be empty.'),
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
      h('p', null, 'A reference answer for ', h('strong', { class: 'mono' }, row.id), ': a proof, notes, or a strong model\'s trajectory. Only the proposer reads it.'))),
    suffix ? field('Extension', suffix, 'Only the name differs: all are read as plain text. A folder answers/<id>/ can hold several files; create it by hand.') : null,
    field('Answer', textarea(draft.text, 'Reference answer', 'answer-text'), h('span', null, 'Written to ', label, '.')),
    data.run ? note('info', 'Answers are not part of the run\'s identity: the run in the run folder can still be continued after this change, and its proposer reads the new text at its next round.') : null,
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
    replace(root.detail, data && data.problems.length ? h('p', { class: 'small muted' }, 'Select a problem to read its statement and its answers.') : null);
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

// Send one change; the answer is the new listing. Resolves to it, or to null when the change was refused.
// `problemSet`: the change is to the problem files, which a started run's identity includes.
async function change(endpoint, body, done, problemSet = true) {
  if (busy) return null;
  busy = true;
  try {
    const answer = await post(endpoint, { config: configPath(), ...body });
    data = answer;
    toast(done);
    if (problemSet === 'added' && answer.run) toast('The run in the run folder does not list this problem: Continue asks before including it (while round 2 has not started).');
    else if (problemSet && answer.run) toast('The run in the run folder can no longer be continued with this problem set.', 'bad');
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
  const answer = await change('/api/problem/add', { id: draft.id, suffix, text: draft.text || '' }, `Added ${name}.`, 'added');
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
      data.run ? note('warn', 'The run in the run folder can no longer be continued afterwards: its problem set changes.') : null,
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
      data.run ? 'Answers are not part of the run\'s identity: the run in the run folder can still be continued afterwards.' : null,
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
  refreshPlan(true).catch(() => {});  // What run.py says about the run and the problem folder has changed too.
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
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Problems'),
      h('p', null, 'The problem set (jobs/) of the selected workflow: one file per problem, whose name without its extension is the problem id and whose text is the statement the base models read. ',
        'Reference answers go in the answers folder; only the proposer reads them. Nothing on this page calls a model.'))),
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
    // run.py was asked again (a change here, or a visit to another page): the notes and marks follow what it says.
    preserve(root.notes, () => replace(root.notes, [...problemNotes(), ...runNotes()]));
    drawTable();
  }
}

export function dispose() {
  root = null;
}
