// App shell: sign-in gate, navigation, the workflow-file selector, the always-visible run
// status, global banners and the polling loop.

import { initToken, tokenInAddress, get, post, ApiError } from './api.js';
import { h, icon, button, installTooltips, replace, note, reportError, toast, fmt, confirmAction, preserve } from './ui.js';
import {
  store, subscribe, emit, selectConfig, refreshState, refreshPlan, refreshDoctor, navigate, configPath,
  startSearch, stopSearch, forceStopSearch, searchJob, pausingSearch, pausingWords, isLive, unsavedEdits, offlineDemo, billing,
  startResearch, researchJob,
} from './store.js';
import * as overview from './views/overview.js';
import * as settings from './views/settings.js';
import * as ledger from './views/ledger.js';
import * as harnesses from './views/harnesses.js';
import * as scoreboard from './views/scoreboard.js';
import * as solve from './views/solve.js';
import * as system from './views/system.js';
import * as guide from './views/guide.js';
import * as problems from './views/problems.js';
import { pickPath } from './views/picker.js';

const VIEWS = { overview, settings, ledger, harnesses, scoreboard, problems, solve, system, guide };
const NAV = [
  { group: 'Run' },
  { id: 'overview', label: 'Overview', icon: 'overview', tip: 'Where the search is, what it has done and what is left, as a live workflow diagram.' },
  { id: 'ledger', label: 'LLM ledger', icon: 'ledger', tip: 'Every model call: the exact prompt sent, the settings, the reply, its tokens by kind and time.' },
  { id: 'harnesses', label: 'Harnesses', icon: 'harness', tip: 'The harnesses in memory: code, prompts, rationale, changes and evaluations.' },
  { id: 'scoreboard', label: 'Scoreboard', icon: 'board', tip: 'Every problem against every harness, with the judge verdict for each evaluation.' },
  { group: 'Configure' },
  { id: 'problems', label: 'Problems', icon: 'list', tip: 'The problem set (jobs/): one file per problem, its statement and its reference answers. Add, edit, rename and delete them.' },
  { id: 'settings', label: 'Settings', icon: 'settings', tip: 'Every adjustable setting: the workflow file and the prompt files.' },
  { id: 'solve', label: 'Solve one', icon: 'solve', tip: 'Run one harness on one problem with `run.py solve`, and judge the proof with `run.py judge`.' },
  { id: 'system', label: 'System', icon: 'system', tip: 'The Python for run.py, the model CLIs, the OS sandbox, the offline tests and background jobs.' },
  { group: 'Learn' },
  { id: 'guide', label: 'Guide', icon: 'guide', tip: 'How the workflow works, what is sent where, and what each file on disk means.' },
];

let current = null;
let timer = null;
let ready = false;          // false until the page is signed in, and again while the sign-in gate is up
let shown = '#/overview';   // the address of the page on screen, to go back to when a navigation is refused

function parseRoute() {
  const raw = location.hash.replace(/^#\/?/, '');
  const [name, query] = raw.split('?');
  const params = Object.fromEntries(new URLSearchParams(query || ''));
  return { name: VIEWS[name] ? name : 'overview', params };
}

function renderNav() {
  const nav = document.getElementById('nav');
  replace(nav, NAV.map((item) => item.group
    ? h('div', { class: 'nav-group' }, item.group)
    : h('a', { href: '#/' + item.id, tip: item.tip, 'aria-current': store.route.name === item.id ? 'page' : null },
      icon(item.icon), h('span', null, item.label))));
}

function renderConfigSelect() {
  const select = document.getElementById('configSelect');
  const configs = store.boot.configs;
  const groups = [
    ['Your workflow files', configs.filter((c) => c.kind === 'workflow' && !c.template)],
    ['Shipped templates (read-only)', configs.filter((c) => c.template)],
    ['Demo folder (runs/ui-demo)', configs.filter((c) => c.kind === 'demo')],  // by folder: a demo file can have been edited
    ['Recently opened', configs.filter((c) => c.kind === 'recent')],
  ];
  replace(select,
    groups.filter(([, items]) => items.length).map(([label, items]) =>
      h('optgroup', { label }, items.map((item) => h('option', { value: item.path, selected: item.path === configPath() }, item.label)))),
    h('option', { value: '__open__' }, 'Open another workflow file…'));
  select.dataset.tip = 'The YAML file whose settings, run folder and memory every page shows. Pick another one to switch runs.';
}

function renderStatus() {
  const pill = document.getElementById('statusPill');
  const actions = document.getElementById('topActions');
  const data = store.run;
  const run = data && data.run;
  const job = data && data.job;
  const pausing = pausingSearch();
  let dot = '';
  let text = 'No run yet';
  if (store.context && store.context.error) {
    dot = 'bad';
    text = 'This workflow file has a YAML problem';
  } else if (run && run.exists) {
    const done = run.completed_rounds;
    const stage = run.current.stage;
    if (data.live) {
      dot = 'live';
      const names = { sample: 'sampling', propose: 'proposing', evaluate: 'evaluating', select: 'selecting', done: 'finishing' };
      text = `Running: round ${run.current.round} of ${run.iterations}, ${names[stage] || stage}`;
      // From the one interrupt the UI passed on until the project has paused (its own files then say so).
      text = pausingWords() || text;
    } else if (stage === 'done') {
      dot = 'done';
      text = `Finished: ${run.iterations} round${run.iterations === 1 ? '' : 's'}, best is ${run.best ? run.best.harness : 'not exported'}`;
    } else if (job && job.status === 'failed') {
      dot = 'bad';
      text = `Stopped with an error in round ${run.current.round} (${done} of ${run.iterations} done)`;
    } else if (run.paused && run.paused.reason === 'interrupted') {
      // paused.json written by an interruption (the usage limit, an outage that lasted, a stop): Continue resumes the round.
      text = `Interrupted in round ${run.paused.next_round} of ${run.iterations}: everything is saved, Continue resumes it`;
    } else if (run.paused) {
      // paused.json: run.py stopped on request (--stop-after) and Continue goes on with the next round.
      text = `Paused after round ${run.paused.after_round} of ${run.iterations}: Continue runs round ${run.paused.next_round}`;
    } else {
      text = `Stopped in round ${run.current.round} of ${run.iterations} (${done} done)`;
    }
  } else if (data && data.live) {
    dot = 'live';
    text = 'Starting…';
  } else if (job && job.status === 'failed') {
    dot = 'bad';
    text = 'The last start failed';
  }
  if (store.stale) {
    // The numbers on screen are the last answer, not the present: say that instead of repeating them.
    dot = 'bad';
    text = store.stale.status === 0 ? 'The UI server is not answering' : 'Not updating: the server reported an error';
  }
  // Both parts are redrawn only when they change: this runs on every poll, and replacing a button
  // between the press and the release of a click would swallow the click.
  if (pill.dataset.shown !== dot + '|' + text) {
    pill.dataset.shown = dot + '|' + text;
    replace(pill, h('span', { class: 'dot ' + dot }), h('span', { class: 'truncate' }, text));
  }

  const exists = run && run.exists;
  const finished = exists && run.current.stage === 'done';
  // A finished run goes on when the workflow file now asks for more rounds (the Overview's "Continue to round N").
  const plan = store.plan;
  const planned = plan && plan.ok && plan.config && plan.config.search ? Number(plan.config.search.iterations) || 0 : 0;
  const more = finished && planned > (run.iterations || 0) ? planned : 0;
  const offer = isLive() ? 'stop' : exists && !finished ? (run.paused ? 'continue' : 'resume') : more ? 'more'
    : !exists && !(run && run.unreadable) ? 'start' : '';
  const state = pausing ? (pausing.forced ? 'forced' : pausing.late ? 'late' : 'pausing') : '';
  const researching = Boolean(researchJob());
  const shown = offer === 'continue' ? `${offer}:${run.paused.after_round}:${run.paused.reason || ''}` : offer === 'more' ? `more:${more}` : offer === 'stop' ? `stop:${state}`
    : offer === 'start' ? `start:${researching}` : offer;
  if (actions.dataset.shown === shown) return;
  actions.dataset.shown = shown;
  const buttons = [];
  if (offer === 'stop' && state === 'forced') {
    buttons.push(button({ label: 'Force-stopping…', icon: 'clock', kind: 'danger', disabled: 'Force stop was asked for: the search and everything it started are being ended now.', tip: 'Force stop was asked for: the search and everything it started are being ended now.', onClick: forceStopSearch }));
  } else if (offer === 'stop' && state === 'late') {
    // The usual time to save is over. Nothing was done for the user: this is the one way the UI ever kills it, and it asks first.
    buttons.push(button({ label: 'Force stop (unsaved work is lost)', icon: 'stop', kind: 'danger', tip: 'The pause is taking longer than usual and the project is still saving its state. Kill it now, with no chance to save; you are asked to confirm.', onClick: forceStopSearch }));
  } else if (offer === 'stop' && state) {
    buttons.push(button({ label: 'Pausing…', icon: 'clock', kind: 'danger', disabled: 'The interrupt was sent. run.py is saving everything and exits by itself; the UI does nothing more.', tip: 'The interrupt was sent. run.py is saving everything and exits by itself.', onClick: stopSearch }));
  } else if (offer === 'stop') {
    buttons.push(button({ label: 'Pause (stop and save)', icon: 'stop', kind: 'danger', tip: 'Interrupt the running search once and let it save everything, goal threads included, and exit by itself. Finished evaluations are kept; Continue resumes from there.', onClick: stopSearch }));
  } else if (offer === 'resume' || offer === 'continue') {
    buttons.push(button({ label: offer === 'continue' ? 'Continue' : 'Resume', icon: 'play', kind: 'primary',
      tip: offer === 'continue'
        ? (run.paused.reason === 'interrupted' ? `The run was interrupted in round ${run.paused.next_round}: resume it where it stopped (\`run.py search --resume\`). You will see what it will do before it starts.`
          : `The run is paused after round ${run.paused.after_round}: go on with round ${run.paused.next_round} (\`run.py search --resume\`). You will see what it will do before it starts.`)
        : 'Continue this run from its last checkpoint with `run.py search --resume`. You will see what it will do before it starts.',
      onClick: () => startSearch(true) }));
  } else if (offer === 'more') {
    buttons.push(button({ label: 'Continue', icon: 'play', kind: 'primary',
      tip: `All ${run.iterations} rounds are complete, and the workflow file now asks for ${more}: go on with round ${run.iterations + 1} (\`run.py search --resume\`). You will see what it will do before it starts.`,
      onClick: () => startSearch(true) }));
  } else if (offer === 'start') {
    buttons.push(button({ label: 'Start search', icon: 'play', kind: 'primary', tip: 'Run the search with this workflow file. You will see the planned model calls and confirm before anything is sent.', onClick: () => startSearch(false) }));
    // Collecting papers comes before a run, so it is offered here too (the Overview offers it at any time).
    buttons.push(button({ label: 'Start research', icon: 'search',
      disabled: researching ? 'A research is running: the Overview shows it, with Pause.' : false,
      tip: 'Move the papers folder\'s contents to the Trash, then let the researcher collect papers for a task and write index.md (`run.py research`). You see what it will do and confirm first.',
      onClick: startResearch }));
  }
  replace(actions, buttons);
}

function renderRunnerChip() {
  const chip = document.getElementById('runnerChip');
  const doctor = store.doctor;
  if (!doctor) {
    replace(chip, h('span', { class: 'muted' }, 'Checking Python…'));
    return;
  }
  const probe = doctor.candidates.find((c) => c.python === doctor.runner);
  const element = h('button', { type: 'button', class: 'runner-chip' + (doctor.ready ? '' : ' bad'),
    tip: doctor.ready
      ? 'The Python interpreter used to launch run.py and the judge. Click to change it on the System page.'
      : 'run.py cannot start with the interpreters found. Click to fix this on the System page.',
    onclick: () => navigate('system') },
  h('strong', null, doctor.ready ? 'Runner ready' : 'Setup needed'),
  doctor.runner ? `Python ${probe ? probe.version : ''}` : 'No Python 3.11+ found');
  replace(chip, element);
}

function storedTheme() {
  try {
    const value = localStorage.getItem('mh-theme');
    return value === 'light' || value === 'dark' ? value : 'auto';
  } catch (error) {
    return 'auto';
  }
}

function applyTheme(value) {
  if (value === 'auto') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.setAttribute('data-theme', value);
}

function renderTheme() {
  const holder = document.getElementById('themeSwitch');
  const stored = storedTheme();
  const next = { auto: 'light', light: 'dark', dark: 'auto' }[stored];
  const labels = { auto: 'Theme: system', light: 'Theme: light', dark: 'Theme: dark' };
  replace(holder, button({ label: labels[stored], icon: stored === 'dark' ? 'moon' : 'sun', kind: 'ghost', small: true,
    tip: `Colour theme. Click to switch to ${next === 'auto' ? 'your system setting' : next}.`,
    onClick: (event) => {
      const focused = document.activeElement === event.currentTarget;
      try { localStorage.setItem('mh-theme', next); } catch (error) { /* private mode: the choice lasts until reload */ }
      applyTheme(next);
      renderTheme();
      if (focused) holder.querySelector('button').focus();
    } }));
}

// A banner button with a stable name, so that it keeps keyboard focus when the banners are redrawn.
function bannerButton(name, options) {
  const element = button(options);
  element.dataset.focus = 'banner-' + name;
  return element;
}

function renderBanners() {
  const holder = document.getElementById('banners');
  const items = [];
  const doctor = store.doctor;
  if (doctor && !doctor.ready && store.route.name !== 'system') {
    items.push(note('bad', h('strong', null, 'run.py cannot start yet. '),
      doctor.runner ? 'The Python found for it is missing required packages. ' : 'No Python 3.11 or newer was found. ',
      h('div', { class: 'row' }, bannerButton('system', { label: 'Open System', icon: 'system', small: true, tip: 'Go to the System page, which can create a ready-to-use environment for you.', onClick: () => navigate('system') }))));
  }
  if (store.stale) {
    const gone = store.stale.status === 0;
    items.push(note('bad',
      h('strong', null, gone ? 'The UI server is not answering. ' : 'This page is no longer being updated. '),
      gone ? 'Is `python ui/web_ui.py` still running? ' : `The server answered with an error: ${String(store.stale.message).replace(/[.\s]+$/, '')}. `,
      `What is shown is the last state received, from before ${fmt.time(store.stale.since / 1000)}. It refreshes by itself as soon as a request succeeds`,
      store.stale.status === 404 ? '; if the workflow file was moved or deleted, pick another one at the top.' : '.',
      h('div', { class: 'row' }, bannerButton('retry', { label: 'Try again now', icon: 'refresh', small: true, tip: 'Ask the server for the current state now instead of waiting for the next automatic attempt.', onClick: tick }))));
  }
  if (store.context && store.context.error) items.push(note('bad', h('strong', null, 'The selected workflow file could not be read: '), store.context.error));
  if (store.context && offlineDemo()) {
    items.push(note('info', h('strong', null, 'Offline demo. '), 'The proposer, base model and judge in this workflow are local stand-in programs. Nothing is sent to a provider and no usage limit is used; proofs and verdicts are canned text.'));
  } else if (store.context && !store.context.error) {
    // A stand-in next to a real model is not an offline run: say which roles reach a provider, and through which account.
    const bill = billing(store.context.form);
    if (bill.free.length) {
      // Name only what really reaches a provider: a single solve uses the base model, a judge run the judge.
      const actions = ['a search'];
      if (bill.paid.includes('target')) actions.push('a single solve');
      if (bill.paid.includes('judge')) actions.push('a judge run');
      const which = actions.length < 2 ? actions[0] : `${actions.slice(0, -1).join(', ')} or ${actions[actions.length - 1]}`;
      items.push(note('warn', h('strong', null, 'Only part of this workflow is offline. '), bill.text,
        ` Starting ${which} with it makes real model calls.`));
    }
  }
  const data = store.run;
  const job = data && data.job;
  const lost = job ? [...(job.orphans || []), ...(job.strays || [])] : [];
  if (lost.length) {
    items.push(note('warn',
      h('strong', null, `${lost.length} model process${lost.length === 1 ? ' is' : 'es are'} still running on ${lost.length === 1 ? 'its' : 'their'} own. `),
      job.status === 'running' || job.status === 'stopping'
        ? 'Its parent was ended by a timeout or a cancelled evaluation, but the model session itself was not, so it may still be using tokens for a result nobody will read.'
        : 'The search has ended but these sessions were left behind and may still be using tokens.',
      h('div', { class: 'row' }, bannerButton('strays', { label: 'Stop these processes', icon: 'stop', small: true, kind: 'danger',
        tip: 'Terminate exactly these leftover processes: ' + lost.map((p) => 'PID ' + p.pid).join(', '),
        onClick: async () => { try { await post('/api/job/kill-strays', { id: job.id }); toast('Leftover processes stopped.'); await refreshState(); } catch (error) { reportError(error); } } }))));
  }
  // Searches started in a terminal. Only the one on the selected workflow file belongs to this page.
  const outside = (data && data.external) || [];
  // A long command line keeps both ends: the interpreter at the front, the workflow file at the back.
  const ends = (value, head, tail) => (value.length > head + tail + 1 ? value.slice(0, head) + '…' + value.slice(-tail) : value);
  for (const external of outside.filter((item) => item.here)) {
    items.push(note('info', h('strong', null, 'The search on this workflow file was started outside this UI. '),
      `PID ${external.pid}: ${ends(String(external.command || ''), 60, 120)}. Its progress is shown here because the UI reads the run's files, and Pause (stop and save) on this page interrupts it once and lets it save everything. Nothing about it depends on this UI.`));
  }
  const others = outside.filter((item) => !item.here);
  if (others.length) {
    const named = others.slice(0, 4).map((item) => `PID ${item.pid} (${item.config ? ends(String(item.config), 0, 70) : 'the default workflow file of that run.py'})`);
    items.push(note('info',
      h('strong', null, others.length === 1 ? 'A search on another workflow file is running outside this UI. ' : `${others.length} searches on other workflow files are running outside this UI. `),
      `${named.join(', ')}${others.length > named.length ? ` and ${others.length - named.length} more` : ''}. `
      + `${others.length === 1 ? 'It writes another run folder' : 'They write other run folders'}, so this page does not show ${others.length === 1 ? 'its' : 'their'} progress, and Pause on this page does not touch ${others.length === 1 ? 'it' : 'them'}.`));
  }
  // This runs on every poll. Banners that say the same as before stay in place (a click on one of their
  // buttons must not be lost to a redraw, and screen readers must not hear them again).
  const mark = JSON.stringify(items.map((item) => [item.className, item.textContent, [...item.querySelectorAll('[data-tip]')].map((element) => element.dataset.tip)]));
  if (holder.dataset.shown === mark) return;
  holder.dataset.shown = mark;
  preserve(holder, () => replace(holder, items));
}

let leaving = false;

// The Settings page reports unsaved edits through the store; hasUnsaved() is its older way of saying so.
function settingsDirty() {
  return current === settings && (Boolean(unsavedEdits()) || (typeof settings.hasUnsaved === 'function' && Boolean(settings.hasUnsaved())));
}

async function keepUnsaved() {
  if (!settingsDirty() || leaving) return false;
  leaving = true;
  const discard = await confirmAction({
    title: 'Leave without saving?',
    lines: ['The settings on this page have changes that are not saved. Leaving discards them.'],
    confirm: 'Discard changes', tip: 'Leave the page and lose the unsaved edits.', cancel: 'Stay', danger: true,
  });
  leaving = false;
  return !discard;
}

// "Skip to content": move keyboard focus to the page without changing which page it is.
function focusView() {
  document.getElementById('view').focus();
}

async function route() {
  if (location.hash === '#view') {  // The skip link's own address is not a page.
    history.replaceState(null, '', shown);
    focusView();
    return;
  }
  const next = parseRoute();
  if (next.name !== 'settings' && await keepUnsaved()) {
    history.replaceState(null, '', shown);
    return;
  }
  shown = location.hash;
  store.route = next;
  renderNav();
  renderBanners();
  if (current && current.dispose) current.dispose();
  const view = document.getElementById('view');
  replace(view);
  current = VIEWS[store.route.name];
  document.title = 'Meta-harness · ' + (NAV.find((item) => item.id === store.route.name) || {}).label;
  try {
    await current.render(view, store.route.params);
  } catch (error) {
    replace(view, note('bad', error.message || String(error)));
  }
  view.focus({ preventScroll: true });
  window.scrollTo(0, 0);
}

function schedule() {
  clearTimeout(timer);
  const busy = isLive() || searchJob() || (store.run && store.run.running && store.run.running.length);
  timer = setTimeout(tick, document.hidden ? 15000 : busy ? 1500 : 5000);
}

let wasLive = false;

async function tick() {
  try {
    await refreshState();
    if (wasLive !== isLive()) {
      wasLive = isLive();
      refreshPlan(true).catch(() => {});
    }
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return gate();
    // Any other failure is in store.stale by now; the status pill and a banner say so until a poll succeeds.
  }
  schedule();
}

function onHashChange() {
  const pasted = tokenInAddress();
  if (!ready) {
    // The printed address typed into a tab that shows the sign-in gate: sign in with it.
    if (pasted) location.reload();
    return;
  }
  if (pasted) initToken();  // The same address typed into a signed-in tab: take the token out of the address bar.
  route();
}

function gate() {
  const box = document.getElementById('gate');
  ready = false;
  clearTimeout(timer);
  box.hidden = false;
  replace(box, h('div', { class: 'card' },
    h('h1', null, 'Open the address from the terminal'),
    h('p', null, 'This UI only answers the browser tab that was opened with its private address. Start it with ',
      h('code', null, 'python ui/web_ui.py'), ' and open the full address it prints, including the part after #.'),
    h('p', { class: 'muted small' }, 'That last part is an access token. It keeps other programs and web pages on this computer from controlling your runs.')));
}

async function start() {
  installTooltips();
  window.addEventListener('hashchange', onHashChange);
  document.querySelector('.skip-link').addEventListener('click', (event) => { event.preventDefault(); focusView(); });
  if (!initToken()) return gate();
  try {
    store.boot = await get('/api/bootstrap');
  } catch (error) {
    if (error instanceof ApiError && error.status === 401) return gate();
    replace(document.getElementById('view'), note('bad', error.message));
    return;
  }
  ready = true;
  renderTheme();
  subscribe((topic) => {
    if (topic === 'state' || topic === 'config' || topic === 'stale') { renderStatus(); renderBanners(); }
    if (topic === 'plan') renderStatus();  // The header's Continue for a finished run depends on the rounds the file asks for.
    if (topic === 'doctor') { renderRunnerChip(); renderBanners(); }
    if (topic === 'config' || topic === 'configs') renderConfigSelect();
    if (current && current.update) {
      try { current.update(topic); } catch (error) { console.error(error); }
    }
  });
  document.getElementById('configSelect').addEventListener('change', async (event) => {
    let path = event.target.value;
    if (path === '__open__') {
      path = await pickPath({ title: 'Open a workflow file', start: store.boot.root + '/workflows', mode: 'file', extensions: ['.yaml', '.yml'] });
      if (!path) { renderConfigSelect(); return; }
    }
    if (await keepUnsaved()) { renderConfigSelect(); return; }
    try {
      await selectConfig(path);
      const data = await get('/api/configs');
      store.boot.configs = data.configs;
      emit('configs');
      route();
    } catch (error) {
      reportError(error);
      renderConfigSelect();
    }
  });
  window.addEventListener('beforeunload', (event) => { if (settingsDirty()) event.preventDefault(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) tick(); });
  renderRunnerChip();
  refreshDoctor().catch(() => {});
  if (store.boot.selected) {
    try {
      store.context = await get('/api/config', { path: store.boot.selected });
    } catch (error) {
      reportError(error);
    }
  }
  renderConfigSelect();
  if (!location.hash.startsWith('#/')) history.replaceState(null, '', '#/overview');
  await refreshState().catch(() => {});
  refreshPlan().catch(() => {});
  renderStatus();
  await route();
  schedule();
}

applyTheme(storedTheme());  // Before anything is drawn, so a reload keeps the chosen theme.
start();
