// System: the interpreter that runs run.py, the CLIs, the offline tests and what is running.

import { get, post } from '../api.js';
import { h, button, badge, note, replace, fmt, kv, confirmAction, reportError, toast, spinner, preserve } from '../ui.js';
import { store, refreshDoctor, refreshPlan, refreshState, pausingOf } from '../store.js';
import { forceStopQuestion } from '../actions.js';
import { pickPath } from './picker.js';

let root = null;
let jobs = [];
let clock = null;    // the server's clock when the jobs were listed: pausing_until is on it
let shown = null;
let offset = 0;
let text = '';
let busy = false;   // one request at a time: the output is appended to what is shown
let again = false;

function moduleCell(probe, name) {
  const item = (probe.modules || {})[name];
  if (!item) return h('span', { class: 'muted' }, '-');
  if (item.ok) return h('span', null, item.version);
  const optional = name === 'pytest';
  return h('span', { tip: item.error }, item.version ? [item.version, ' ', badge('too old', 'bad')] : badge(optional ? 'not installed' : 'missing', optional ? '' : 'bad'));
}

async function choose(python) {
  try {
    store.doctor = await post('/api/runner', { python });
    toast(python ? 'Interpreter selected.' : 'Back to automatic selection.');
    drawInterpreters();
    refreshPlan(true).catch(() => {});
    refreshDoctor(true).catch(() => {});
  } catch (error) { reportError(error); }
}

function drawInterpreters() {
  if (!root) return;
  const doctor = store.doctor;
  if (!doctor) { replace(root.python, spinner('Checking the Python interpreters on this computer')); return; }
  const rows = doctor.candidates.map((probe) => {
    const current = probe.python === doctor.runner;
    const problem = !probe.version ? (probe.error || 'not a working interpreter') : !probe.version_ok ? 'too old: run.py needs 3.11 or newer' : !probe.usable ? ((probe.judge || {}).error || 'missing packages') : '';
    return h('tr', null,
      h('td', null, h('div', { class: 'mono small', style: { overflowWrap: 'anywhere' } }, probe.python), current ? badge(doctor.chosen ? 'in use (your choice)' : 'in use (automatic)', 'accent') : null),
      h('td', null, probe.version || '-'), h('td', null, moduleCell(probe, 'yaml')), h('td', null, moduleCell(probe, 'pytest')),
      h('td', null, probe.usable ? badge('ready', 'good', 'check') : h('span', { class: 'small' }, badge('not usable', 'bad'), ' ', problem)),
      h('td', null, button({ label: 'Use', small: true, disabled: current && doctor.chosen ? 'Already selected.' : false,
        tip: probe.usable ? 'Launch run.py with this interpreter from now on.' : 'Select this interpreter anyway. run.py will fail until its problem is fixed.', onClick: () => choose(probe.python) })));
  });
  const fix = doctor.runner ? `${doctor.runner} -m pip install -r requirements.txt` : 'python3.11 -m pip install -r requirements.txt';
  replace(root.python,
    doctor.ready ? note('good', h('strong', null, 'Ready. '), `run.py starts with ${doctor.runner}.`)
      : note('bad', h('strong', null, 'No interpreter can run run.py yet. '), 'It needs Python 3.11 or newer with PyYAML. ',
        'The simplest fix is the button below: it creates a private environment inside this repository and leaves your other Python installations alone.'),
    h('div', { class: 'table-wrap' }, h('table', null,
      h('thead', null, h('tr', null, h('th', null, 'Interpreter'), h('th', null, 'Python'), h('th', null, 'PyYAML'), h('th', null, 'pytest'), h('th', null, 'Can run run.py'), h('th', null, ''))),
      h('tbody', null, rows))),
    h('div', { class: 'actions' },
      h('div', { class: 'action' },
        button({ label: doctor.venv.exists ? 'Reinstall into .venv' : 'Create environment', icon: 'wrench', kind: doctor.ready ? '' : 'primary',
          tip: 'Create .venv in this repository with a Python 3.11+ found above and install requirements.txt into it. Downloads packages from PyPI.',
          onClick: async () => {
            const ok = await confirmAction({
              title: 'Create a private Python environment?',
              lines: [
                `This runs "python -m venv .venv" in ${store.boot.root} and then "pip install -r requirements.txt" inside it (PyYAML).`,
                'It downloads those packages from PyPI. Your existing Python installations are not changed. The .venv folder is git-ignored. When it finishes, the UI switches to it.',
              ],
              confirm: 'Create environment', tip: 'Start the installation; its output appears below.',
            });
            if (!ok) return;
            try {
              const job = await post('/api/job/start', { kind: 'setup' });
              toast('Installing…');
              showOutput(job.id);
            } catch (error) { reportError(error); }
          } }),
        h('small', null, 'Creates .venv here and installs requirements.txt into it. Does not touch your other Python installations.')),
      h('div', { class: 'action' },
        button({ label: 'Choose another interpreter', icon: 'folder', tip: 'Pick a python executable yourself, for example from a conda or virtual environment.',
          onClick: async () => { const path = await pickPath({ title: 'Choose a Python interpreter', start: '/usr/local/bin', mode: 'file' }); if (path) choose(path); } }),
        h('small', null, 'Use an interpreter that is not listed, such as one inside a conda environment.')),
      doctor.chosen ? h('div', { class: 'action' },
        button({ label: 'Choose automatically', icon: 'undo', tip: 'Forget your choice and use the first interpreter that can run run.py.', onClick: () => choose(null) }),
        h('small', null, 'Forget the manual choice.')) : null,
      h('div', { class: 'action' },
        button({ label: 'Check again', icon: 'refresh', tip: 'Probe every interpreter again, for example after installing packages in a terminal.', onClick: () => { replace(root.python, spinner('Checking again')); refreshDoctor(true).then(drawAll).catch(reportError); } }),
        h('small', null, 'Re-run the checks after changing something outside the UI.'))),
    doctor.ready ? null : h('p', { class: 'small muted' }, 'To fix an existing interpreter by hand instead: ', h('code', null, fix)));
}

function drawTools() {
  const doctor = store.doctor;
  if (!root || !doctor) return;
  const tool = (name, need) => {
    const item = doctor.tools[name] || {};
    return h('tr', null, h('td', { class: 'mono' }, name), h('td', null, item.path ? badge('found', 'good', 'check') : badge('not on PATH', need ? 'bad' : 'warn')),
      h('td', { class: 'small' }, item.version || ''), h('td', { class: 'mono small', style: { overflowWrap: 'anywhere' } }, item.path || ''), h('td', { class: 'small muted' }, need));
  };
  replace(root.tools,
    h('div', { class: 'table-wrap' }, h('table', null,
      h('thead', null, h('tr', null, h('th', null, 'Program'), h('th', null, 'Status'), h('th', null, 'Version'), h('th', null, 'Location'), h('th', null, 'Used for'))),
      h('tbody', null,
        tool('codex', 'Every models entry whose backend is codex (in the shipped files the judge and the base model, goal sessions included), and the OS sandboxes (runner.sandbox). Sign in with "codex login". '
          + 'Which models it can use depends on the version and the account: ~/.codex/models_cache.json lists the ones the CLI knows.'),
        tool('claude', 'Every models entry whose backend is claude (in the shipped files the proposer, the researcher and the second base model). Sign in by running "claude" once. '
          + 'A new Claude model can need a newer Claude Code (the provider then refuses the request): update it with "claude update".'),
        tool('pdftotext', 'Only if the papers folder contains PDFs.'),
        tool('git', 'Not needed to run anything; shown for the version only.')))),
    note('info', 'Being on PATH is all that is checked here. Whether you are signed in and whether your account can use the configured models is only known when a real call is made; "Check setup" does not test it either.'),
    kv([
      ['OPENAI_API_KEY', doctor.environment.OPENAI_API_KEY ? 'set in the environment the UI was started from' : 'not set (not needed: every model runs through the codex and claude CLIs)'],
      ['UI runs on', `Python ${doctor.ui_python.version} (${doctor.ui_python.executable})`],
      ['UI state folder', h('span', { class: 'mono small' }, store.boot.state_dir)],
      ['Repository', h('span', { class: 'mono small' }, store.boot.root)],
    ]));
}

// Show another job's output (or the same one again) from its beginning.
function showOutput(id) {
  shown = id;
  offset = 0;
  text = '';
  loadJobs();
}

async function loadJobs() {
  if (!root) return;
  if (busy) { again = true; return; }
  busy = true;
  try {
    await readJobs(root);
  } finally {
    busy = false;
  }
  if (again) {
    again = false;
    loadJobs();
  }
}

async function readJobs(page) {
  try {
    const data = await get('/api/jobs');
    jobs = data.jobs;
    clock = data.now || null;
  } catch (error) { return; }
  if (root !== page) return;
  const wanted = shown;
  const from = offset;
  let added = '';
  if (wanted) {
    try {
      const log = await get('/api/job/log', { id: wanted, offset: from });
      if (root !== page || shown !== wanted || offset !== from) return;  // Left, or another job was chosen meanwhile.
      if (log.offset < from) {  // The log is shorter than what was read: start over from its beginning.
        offset = 0;
        text = '';
        again = true;
        return;
      }
      added = log.text;
      text = (text + log.text).slice(-120000);
      offset = log.offset;
    } catch (error) { /* keep what we have */ }
  }
  if (root !== page) return;
  drawOutput(page, added);
  // The table is rebuilt only when a job changes; the running times in it are kept current in place.
  const marker = JSON.stringify([jobs.map((job) => [job.id, job.status, job.descendants, (job.strays || []).length, pauseState(job)]), shown]);
  if (marker !== page.marker) {
    page.marker = marker;
    drawTable(page);
  }
  for (const cell of page.jobs.querySelectorAll('[data-time]')) {
    const job = jobs.find((item) => item.id === cell.dataset.time);
    if (job) cell.textContent = fmt.seconds((job.ended_at || Date.now() / 1000) - job.started_at);
  }
  const setup = jobs.find((job) => job.kind === 'setup');
  if (setup && setup.status === 'finished' && page.setupSeen !== setup.id) {
    page.setupSeen = setup.id;
    refreshDoctor(true).then(drawAll).catch(() => {});
    refreshPlan(true).catch(() => {});
  }
}

// The output box is kept and added to, so a reader who scrolled up stays where they are; a view at the
// end follows the new output.
function drawOutput(page, added) {
  page.output.hidden = !shown;
  if (!shown) {
    page.pre = null;
    replace(page.output);
    return;
  }
  const fresh = !page.pre || page.showing !== shown;
  if (!page.pre) {
    page.pre = h('pre', { class: 'console', tabindex: '0', 'aria-label': 'Job output' });
    replace(page.output, page.pre);
  }
  const pre = page.pre;
  const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
  // Rewrite the box only for another job, a still empty box, or text whose beginning was cut off.
  if (fresh || !page.length || page.length + added.length !== text.length) pre.textContent = text || '(no output yet)';
  else if (added) pre.append(added);
  page.length = text.length;
  page.showing = shown;
  if (fresh || atEnd) pre.scrollTop = pre.scrollHeight;
}

function drawTable(page) {
  const label = { running: ['running', 'accent live'], stopping: ['stopping', 'warn'], finished: ['finished', 'good'], failed: ['failed', 'bad'], stopped: ['stopped', 'warn'], lost: ['status unknown', 'warn'], ended: ['ended', ''] };
  const focus = (name, element) => { element.dataset.focus = name; return element; };
  preserve(page.jobs, () => replace(page.jobs, jobs.length ? h('div', { class: 'table-wrap', 'data-keep': 'jobs', style: { maxHeight: '300px' } }, h('table', null,
    h('thead', null, h('tr', null, h('th', null, 'Started'), h('th', null, 'Job'), h('th', null, 'Status'), h('th', { class: 'num' }, 'Time'), h('th', { class: 'num' }, 'Child processes'), h('th', null, ''))),
    h('tbody', null, jobs.map((job) => {
      const [name, kind] = label[job.status] || [job.status, ''];
      // A search that was asked to stop pauses itself (pausing, or still pausing once the usual time is over), and exits with code 0 when it did (paused).
      const asked = pausingOf(job, clock);
      const state = asked ? (asked.forced ? 'force-stopping' : asked.late ? 'still pausing' : 'pausing') : job.status === 'stopped' && job.stop_requested && job.exit_code === 0 ? 'paused' : name;
      return h('tr', { class: job.id === shown ? 'selected' : '' },
        h('td', { class: 'nowrap' }, fmt.time(job.started_at)), h('td', null, job.title, job.adopted ? h('div', { class: 'tiny muted' }, job.note) : null),
        h('td', null, badge(state + (job.status === 'failed' ? ` (exit ${job.exit_code})` : ''), kind), (job.strays || []).length ? [' ', badge(`${job.strays.length} left behind`, 'warn')] : null),
        h('td', { class: 'num', 'data-time': job.id }), h('td', { class: 'num' }, job.status === 'running' ? job.descendants : '-'),
        h('td', null, h('div', { class: 'row' },
          focus('output-' + job.id, button({ label: 'Output', small: true, kind: 'ghost', icon: 'eye', tip: 'Show what this job printed.', onClick: () => showOutput(job.id) })),
          job.status === 'running' ? focus('stop-' + job.id, button({ label: 'Stop', small: true, kind: 'danger', icon: 'stop',
            tip: ['search', 'demo', 'research'].includes(job.kind)
              ? 'Pause this job: interrupt it once and let it save everything and exit by itself. Nothing is killed unless you ask for it later (Force stop).'
              : 'Interrupt this job and terminate every process it started.',
            onClick: async () => { try { await post('/api/job/stop', { id: job.id }); toast('Stopping…'); refreshState(); loadJobs(); } catch (error) { reportError(error); } } })) : null,
          asked && asked.late && !asked.forced ? focus('force-' + job.id, button({ label: 'Force stop', small: true, kind: 'danger', icon: 'stop',
            tip: 'Still pausing past the usual time: kill this job and everything it started. You are asked to confirm first.',
            onClick: () => forceStop(job, asked) })) : null,
          (job.strays || []).length ? button({ label: 'Stop leftovers', small: true, kind: 'danger', tip: 'Terminate the processes this job left running: ' + job.strays.map((p) => 'PID ' + p.pid).join(', '),
            onClick: async () => { try { await post('/api/job/kill-strays', { id: job.id }); toast('Leftover processes stopped.'); page.marker = ''; loadJobs(); } catch (error) { reportError(error); } } }) : null)));
    })))) : h('p', { class: 'small muted' }, 'Nothing has been started from the UI yet.')));
}

// What the job table shows of a job's pause (null when none was asked), so that the table is drawn again when it changes.
function pauseState(job) {
  const asked = pausingOf(job, clock);
  return asked ? [asked.late, asked.forced] : null;
}

// The one way the UI kills a search: this click, and the confirmation that follows it. Nothing is done before.
async function forceStop(job, asked) {
  const what = { research: 'research' }[job.kind] || 'search';
  const question = forceStopQuestion(what, 'run.py', job, asked);
  if (!(await confirmAction(question))) return;
  try {
    await post('/api/job/force-stop', { id: job.id });
    toast('Force-stopping…');
    refreshState();
    loadJobs();
  } catch (error) { reportError(error); }
}

function drawAll() {
  drawInterpreters();
  drawTools();
}

async function startTests(kind) {
  try {
    const job = await post('/api/job/start', { kind });
    toast('Tests started; their output appears under Background jobs.');
    showOutput(job.id);
  } catch (error) { reportError(error); }
}

export async function render(container) {
  root = { python: h('div', { class: 'stack' }), tools: h('div', { class: 'stack' }), jobs: h('div'), output: h('div'), marker: '', setupSeen: null, pre: null, showing: null, length: 0 };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'System'),
      h('p', null, 'What the runner needs on this computer, and what the UI has started. Nothing on this page calls a model.'))),
    h('div', { class: 'stack' },
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Python for run.py'),
        h('p', null, 'The UI itself runs on almost any Python. run.py needs 3.11 or newer with the packages in requirements.txt, so it is launched with the interpreter chosen here.'))), root.python),
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Command-line tools'), h('p', null, 'The model CLIs the runner launches.'))), root.tools),
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Offline tests'),
        h('p', null, 'The repository\'s own test suites. They use fake model processes and never contact a provider.'))),
      h('div', { class: 'actions' },
        h('div', { class: 'action' }, button({ label: 'Run runner tests', icon: 'play', tip: 'Run the unit tests of the runner (the tests/ folder) with the selected interpreter. No model calls.', onClick: () => startTests('tests') }),
          h('small', null, 'run.py, the engine, the steps, the workflow file\'s reader, runtime.py and goal.py, with fake CLIs.')),
        h('div', { class: 'action' }, button({ label: 'Run UI tests', icon: 'play', tip: 'Run the unit tests of this web UI (ui/tests/) with the selected interpreter, with a state folder of its own. No model calls.', onClick: () => startTests('ui-tests') }),
          h('small', null, 'This web UI: server, pages\' data, jobs and the offline demo.')))),
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Background jobs'),
        h('p', null, 'Everything started from this UI. A running search or research keeps its place here even if you reload the page; Stop pauses a search or a research with one interrupt.'))), h('div', { class: 'stack' }, root.jobs, root.output))));
  drawAll();
  loadJobs();
  if (!store.doctor) refreshDoctor().then(drawAll).catch(reportError);
}

export function update(topic) {
  if (!root) return;
  if (topic === 'doctor') drawAll();
  if (topic === 'state') loadJobs();
}

export function dispose() {
  root = null;
}
