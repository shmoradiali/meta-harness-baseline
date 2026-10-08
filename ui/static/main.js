// The app: the sign-in gate, the routes (one view per address), the polling loop, and leaving Settings without saving.
// The parts around the views (navigation, status line, banners) are drawn by shell.js.

import { initToken, tokenInAddress, get, ApiError } from './api.js';
import { h, installTooltips, replace, note, reportError, confirmAction } from './ui.js';
import {
  store, subscribe, emit, selectConfig, refreshState, refreshPlan, refreshDoctor, searchJob, isLive, unsavedEdits, researchJob,
} from './store.js';
import { NAV, renderNav, renderConfigSelect, renderStatus, renderRunnerChip, renderTheme, renderBanners, applyTheme, storedTheme } from './shell.js';
import * as overview from './views/overview.js';
import * as rounds from './views/rounds.js';
import * as harnesses from './views/harnesses.js';
import * as library from './views/library.js';
import * as settings from './views/settings.js';
import * as ledger from './views/ledger.js';
import * as system from './views/system.js';
import * as guide from './views/guide.js';
import * as problems from './views/problems.js';
import * as historyView from './views/history.js';  // not `history`: that name is the browser's own history object here
import { pickPath } from './views/picker.js';

const VIEWS = { overview, rounds, harnesses, library, ledger, history: historyView, problems, settings, system, guide };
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
    lines: ['The workflow file has changes on this page that are not saved. Leaving discards them.'],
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
  renderBanners(tick);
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
  if (!store.route.params.show) window.scrollTo(0, 0);
}

function schedule() {
  clearTimeout(timer);
  const busy = isLive() || searchJob() || researchJob() || (store.run && store.run.running && store.run.running.length);
  timer = setTimeout(tick, document.hidden ? 15000 : busy ? 1500 : 5000);
}

let wasLive = false;

async function tick() {
  try {
    await refreshState();
    if (wasLive !== isLive()) {
      wasLive = isLive();
      refreshPlan().catch(() => {});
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
    if (topic === 'state' || topic === 'config' || topic === 'stale') { renderStatus(); renderBanners(tick); }
    if (topic === 'plan') renderStatus();  // The status line names the next node, which run.py check tells.
    if (topic === 'doctor') { renderRunnerChip(); renderBanners(tick); }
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
      store.context = await get('/api/workflow', { path: store.boot.selected });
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
