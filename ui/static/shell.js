// The parts of the page around the views: navigation, the workflow-file selector, the always-visible run status (with the
// count of the run's warnings) and its main action, the runner chip, the colour theme, and the banners.

import { post } from './api.js';
import { h, icon, button, replace, note, reportError, toast, fmt, preserve } from './ui.js';
import {
  store, refreshState, navigate, configPath, offlineDemo, providerRoutes, statusWords, mainAction, warningCount, outline, runOf, stoppedWords,
  lostProcesses,
} from './store.js';
import { mainActionOptions, startResearch } from './actions.js';
import { modelsOfFlow } from './flow.js';

export const NAV = [
  { group: 'Run' },
  { id: 'overview', label: 'Overview', icon: 'overview', tip: 'Where the search is, what it has done and what is left, as a live diagram drawn from the workflow file; the research library; the warnings.' },
  { id: 'rounds', label: 'Rounds', icon: 'grid', tip: 'Every instance in every round: its category, CPU time and speedup over round 1. A round\'s time button breaks its running time down; click a cell for the run\'s result, profile and output.' },
  { id: 'harnesses', label: 'Programs', icon: 'harness', tip: 'The program each round evaluated: its files and build, where its running time went, its rationale, the proposal\'s calls, and a diff against any other round\'s program.' },
  { id: 'ledger', label: 'LLM ledger', icon: 'ledger', tip: 'Every model call: the exact prompt sent, the settings, the reply, its tokens by kind and time.' },
  { id: 'library', label: 'Library', icon: 'book', tip: 'The research library (papers/): index.md and the papers Start research kept. The proposer reads it, read-only.' },
  { id: 'history', label: 'History', icon: 'history', tip: 'Every run of the runs folder, newest first: its state, its rounds and each one\'s speedup and correct rate. View a run\'s index; Delete moves a run\'s folder to the archive.' },
  { group: 'Configure' },
  { id: 'problems', label: 'Instances', icon: 'list', tip: 'The instances the search evaluates (folders.problems): each one\'s card and its input files, and the folder\'s statement of the problem (README.md).' },
  { id: 'settings', label: 'Settings', icon: 'settings', tip: 'The workflow file itself: a form made of its own comments, its texts, the YAML, and the commands. Saving keeps every other byte.' },
  { id: 'system', label: 'System', icon: 'system', tip: 'The Python for run.py, the model CLIs, the OS sandbox, the offline tests, background jobs and leftover processes.' },
  { group: 'Learn' },
  { id: 'guide', label: 'Guide', icon: 'guide', tip: 'How the workflow works, drawn from the workflow file; what is sent where; what each file on disk means.' },
];

export function renderNav() {
  const nav = document.getElementById('nav');
  replace(nav, NAV.map((item) => item.group
    ? h('div', { class: 'nav-group' }, item.group)
    : h('a', { href: '#/' + item.id, tip: item.tip, 'aria-current': store.route.name === item.id ? 'page' : null },
      icon(item.icon), h('span', null, item.label))));
}

export function renderConfigSelect() {
  const select = document.getElementById('configSelect');
  const configs = store.boot.configs;
  const groups = [
    ['Your workflow files', configs.filter((c) => c.kind === 'workflow' && !c.template)],
    ['Shipped files (saving into them asks first)', configs.filter((c) => c.template)],
    ['Demo folder (runs/ui-demo)', configs.filter((c) => c.kind === 'demo')],
    ['Recently opened', configs.filter((c) => c.kind === 'recent')],
  ];
  replace(select,
    groups.filter(([, items]) => items.length).map(([label, items]) =>
      h('optgroup', { label }, items.map((item) => h('option', { value: item.path, selected: item.path === configPath() }, item.label)))),
    h('option', { value: '__open__' }, 'Open another workflow file…'));
  select.dataset.tip = 'The workflow file whose flows, records and texts every page shows. Pick another one to switch.';
}

// The ⚠ count next to the status: the run's warnings that still apply (repeats count once). A click opens the Warnings card.
function warningsChip() {
  const counted = warningCount();
  if (!counted) return null;
  const total = Number(((runOf() || {}).warnings || {}).total);
  const lines = Number.isFinite(total) && total ? ` (${total} line${total === 1 ? '' : 's'} in warnings.jsonl)` : ' (warnings.jsonl of the records folder)';
  const chip = button({ label: `⚠ ${counted}`, kind: 'ghost', small: true,
    tip: `${counted} warning${counted === 1 ? '' : 's'} that still appl${counted === 1 ? 'ies' : 'y'}${lines}. Open the Warnings card of the Overview.`,
    onClick: () => navigate('overview', { show: 'warnings' }) });
  chip.classList.add('warn-chip');
  chip.dataset.focus = 'warnings-chip';
  return chip;
}

export function renderStatus() {
  const pill = document.getElementById('statusPill');
  const actions = document.getElementById('topActions');
  const { dot, text } = statusWords();
  const counted = warningCount();
  // Both parts are redrawn only when they change: this runs on every poll, and replacing a button
  // between the press and the release of a click would swallow the click.
  if (pill.dataset.shown !== `${dot}|${text}|${counted}`) {
    pill.dataset.shown = `${dot}|${text}|${counted}`;
    preserve(pill, () => replace(pill, h('span', { class: 'dot ' + dot }), h('span', { class: 'truncate' }, text), warningsChip()));
  }
  const offer = mainAction();
  const signature = `${offer}:${Boolean(store.context && store.context.error)}`;
  if (actions.dataset.shown === signature) return;
  actions.dataset.shown = signature;
  const buttons = [button(mainActionOptions(offer))];
  // Collecting papers comes before a search goes on, so it sits next to Start search, Continue and Start a new run (the
  // Overview offers it at any time: a running search is warned about, never a reason to refuse).
  if (['start', 'continue', 'more', 'new'].includes(offer)) {
    buttons.push(button({ label: 'Start research', icon: 'search',
      tip: 'Archive the papers folder, then let the researcher collect papers for a task and write index.md (`run.py research`). You confirm first.',
      onClick: startResearch }));
  }
  replace(actions, buttons);
}

export function renderRunnerChip() {
  const chip = document.getElementById('runnerChip');
  const doctor = store.doctor;
  if (!doctor) {
    replace(chip, h('span', { class: 'muted' }, 'Checking Python…'));
    return;
  }
  const probe = doctor.candidates.find((c) => c.python === doctor.runner);
  const element = h('button', { type: 'button', class: 'runner-chip' + (doctor.ready ? '' : ' bad'),
    tip: doctor.ready
      ? 'The Python interpreter used to launch run.py. Click to change it on the System page.'
      : 'run.py cannot start with the interpreters found. Click to fix this on the System page.',
    onclick: () => navigate('system') },
  h('strong', null, doctor.ready ? 'Runner ready' : 'Setup needed'),
  doctor.runner ? `Python ${probe ? probe.version : ''}` : 'No Python 3.11+ found');
  replace(chip, element);
}

export function storedTheme() {
  try {
    const value = localStorage.getItem('mh-theme');
    return value === 'light' || value === 'dark' ? value : 'auto';
  } catch (error) {
    return 'auto';
  }
}

export function applyTheme(value) {
  if (value === 'auto') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.setAttribute('data-theme', value);
}

export function renderTheme() {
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

export function renderBanners(retry) {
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
      h('div', { class: 'row' }, bannerButton('retry', { label: 'Try again now', icon: 'refresh', small: true, tip: 'Ask the server for the current state now instead of waiting for the next automatic attempt.', onClick: retry }))));
  }
  const error = store.context && store.context.error;
  if (error) {
    items.push(note('bad', h('strong', null, 'The selected workflow file cannot be read as YAML: '), `line ${error.line}, column ${error.column}: ${error.message}. `,
      'Nothing can start until it is fixed (Settings > YAML shows the line).',
      h('div', { class: 'row' }, bannerButton('yaml', { label: 'Open the YAML', icon: 'settings', small: true, tip: 'Go to the YAML tab of Settings.', onClick: () => navigate('settings', { tab: 'yaml', line: error.line }) }))));
  }
  if (store.context && !error && outline()) {
    const names = [...new Set(Object.keys(outline().flows || {}).flatMap((flow) => modelsOfFlow(outline(), flow)))];
    if (offlineDemo()) {
      items.push(note('info', h('strong', null, 'Offline demo. '), 'Every model this workflow file calls is a local stand-in program. Nothing is sent to a provider and no usage limit is used; the proposer\'s programs and the checker\'s verdicts are canned.'));
    } else {
      // A stand-in next to a real model is not an offline run: say which models reach a provider, and through which account.
      const routes = providerRoutes(names);
      if (routes.offline.length) items.push(note('warn', h('strong', null, 'Only part of this workflow is offline. '), routes.text, ' Starting the search or research with it makes real model calls.'));
    }
  }
  const data = store.run;
  const job = data && data.job;
  // A process stuck while exiting uses nothing and no signal ends it: it is listed on the System page, not here.
  const lost = lostProcesses(job);
  if (lost.length) {
    items.push(note('warn',
      h('strong', null, `${lost.length} model process${lost.length === 1 ? ' is' : 'es are'} still running on ${lost.length === 1 ? 'its' : 'their'} own. `),
      job.status === 'running' || job.status === 'stopping'
        ? 'Its parent was ended by a timeout or a cancelled step, but the model session itself was not, so it may still be using tokens for a result nobody will read.'
        : 'The search has ended but these sessions were left behind and may still be using tokens.',
      h('div', { class: 'row' }, bannerButton('strays', { label: 'Stop these processes', icon: 'stop', small: true, kind: 'danger',
        tip: 'Stop the leftovers of this search: these processes, and (once it has ended) whatever else carries its run\'s tag or was left behind in its folder: ' + lost.map((p) => 'PID ' + p.pid).join(', '),
        onClick: async () => {
          try {
            const answer = await post('/api/job/kill-strays', { id: job.id });
            const said = stoppedWords(answer && answer.stopped);
            toast(said.text, said.kind);
            await refreshState();
          } catch (failure) { reportError(failure); }
        } }))));
  }
  // Searches started in a terminal. Only the one on the selected workflow file belongs to this page.
  const outside = (data && data.external) || [];
  // A long command line keeps both ends: the interpreter at the front, the workflow file at the back.
  const ends = (value, head, tail) => (value.length > head + tail + 1 ? value.slice(0, head) + '…' + value.slice(-tail) : value);
  for (const external of outside.filter((item) => item.here)) {
    items.push(note('info', h('strong', null, 'The search of this workflow file was started outside this UI. '),
      `PID ${external.pid}: ${ends(String(external.command || ''), 60, 120)}. Its progress is shown here because the UI reads the records, and Pause (stop and save) on this page interrupts it once and lets it save everything. Nothing about it depends on this UI.`));
  }
  const others = outside.filter((item) => !item.here);
  if (others.length) {
    const named = others.slice(0, 4).map((item) => `PID ${item.pid} (${item.config ? ends(String(item.config), 0, 70) : 'the default workflow file of that run.py'})`);
    items.push(note('info',
      h('strong', null, others.length === 1 ? 'A search of another workflow file is running outside this UI. ' : `${others.length} searches of other workflow files are running outside this UI. `),
      `${named.join(', ')}${others.length > named.length ? ` and ${others.length - named.length} more` : ''}. `
      + `${others.length === 1 ? 'It writes another records folder' : 'They write other records folders'}, so this page does not show ${others.length === 1 ? 'its' : 'their'} progress, and Pause on this page does not touch ${others.length === 1 ? 'it' : 'them'}.`));
  }
  // This runs on every poll. Banners that say the same as before stay in place (a click on one of their
  // buttons must not be lost to a redraw, and screen readers must not hear them again).
  const mark = JSON.stringify(items.map((item) => [item.className, item.textContent, [...item.querySelectorAll('[data-tip]')].map((element) => element.dataset.tip)]));
  if (holder.dataset.shown === mark) return;
  holder.dataset.shown = mark;
  preserve(holder, () => replace(holder, items));
}
