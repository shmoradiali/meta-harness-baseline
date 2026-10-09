// Library: the research library (folders.papers): its index.md, rendered, and the papers Start research kept, with
// the session that made it. The proposer reads this folder, read-only; the next Start research moves it to the archive,
// whose folders are listed at the bottom, each with a button that brings it back.

import { get, post, getBlob } from '../api.js';
import { h, button, badge, note, replace, fmt, kv, emptyState, spinner, reportError, confirmAction, toast } from '../ui.js';
import { document_ } from '../text.js';
import { configPath, folderName } from '../store.js';
import { startResearch } from '../actions.js';
import { openCall } from './drawers.js';
import { restoredWords } from './researchcard.js';

let root = null;
let data = null;
let archive = null;  // /api/library/archive: the old libraries Start research put away

// A paper's bytes, fetched with the access token and opened in a new tab as a blob.
async function openPaper(name) {
  try {
    const blob = await getBlob('/api/library/file', { config: configPath(), name });
    const url = URL.createObjectURL(blob);
    window.open(url, '_blank', 'noopener');
    setTimeout(() => URL.revokeObjectURL(url), 60000);
  } catch (error) {
    reportError(error);
  }
}

// The newest research session. Once Restore has brought another library back, papers/ no longer holds this session's own:
// the card says so (restored).
function sessionCard(session, restored, folder) {
  if (!session) return note('info', 'No research session of this workflow file is on record: what the folder holds was put there some other way (or by an older version).');
  return h('div', { class: 'card stack' },
    h('div', { class: 'row' }, h('h3', null, restored ? 'The newest research session' : 'The session it came from'), badge(session.state || 'unknown', session.state === 'finished' ? 'good' : 'warn')),
    restored ? note('info', restoredWords(restored, folder)) : null,
    kv([
      ['Task', session.task ? fmt.short(session.task, 600) : null],
      ['Keep the top', session.keep_top],
      ['Model', session.model],
      ['Started', session.started ? fmt.full(fmt.epoch(session.started)) : null],
      ['Ended', session.ended ? fmt.full(fmt.epoch(session.ended)) : null],
      ['Records', session.folder ? h('span', { class: 'mono small' }, session.folder) : null],
    ]),
    session.call ? h('div', { class: 'row' }, button({ label: 'Open the call', icon: 'ledger', small: true, tip: 'The researcher\'s call: the exact prompt sent, every search and fetch, its tokens and files.', onClick: () => openCall(session.call) })) : null);
}

// The archived libraries: one card each, newest first, with Restore (what papers/ holds now is archived first).
async function restore(item) {
  const holds = ((data && data.files) || []).length > 0;
  const go = await confirmAction({
    title: `Restore the library archived ${item.name}?`,
    lines: [`Its files move back into ${folderName(data ? data.folder : '')}/.`,
      holds ? 'What the papers folder holds now is archived first, so nothing is lost.' : 'The papers folder is empty now.',
      'The proposer reads whatever the papers folder holds when its session starts.'],
    confirm: 'Restore', tip: 'Move this archived library back into the papers folder.',
  });
  if (!go) return;
  try {
    await post('/api/library/restore', { config: configPath(), name: item.name });
    toast(`Restored the library archived ${item.name}.`);
  } catch (error) {
    reportError(error);
  }
  await load();
}

function archiveCard() {
  if (!archive) return null;
  const items = archive.items || [];
  return h('section', { class: 'card stack' },
    h('h2', null, `Archived libraries (${items.length})`),
    h('p', { class: 'small muted' }, `Start research puts the old contents of the papers folder into ${folderName(archive.folder || 'the archive')}/, one folder each. Restore brings one back.`),
    items.length ? h('div', { class: 'stack' }, items.map((item) => h('div', { class: 'card stack' },
      h('div', { class: 'row' }, h('strong', null, item.name), h('span', { class: 'small muted' }, `${(item.names || []).length} entries · ${fmt.bytes(item.size)}`),
        button({ label: 'Restore', icon: 'play', small: true, tip: 'Move this library back into the papers folder (the current one is archived first).', onClick: () => restore(item) })),
      item.index ? h('pre', { class: 'code wrap small' }, fmt.short(item.index, 700)) : h('p', { class: 'small muted' }, (item.names || []).slice(0, 12).join(', ') || 'Empty.'),
      h('p', { class: 'tiny muted mono' }, (archive.folder || '') + '/' + item.name))))
      : h('p', { class: 'small muted' }, 'Nothing has been archived yet.'));
}

function draw() {
  if (!root || !data) return;
  if (!data.exists) {
    replace(root.body, emptyState('No research library yet', `${data.folder || 'The papers folder'} does not exist yet. Start research creates it and fills it for a task.`,
      button({ label: 'Start research', icon: 'search', kind: 'primary', tip: 'Open the Start research dialog.', onClick: startResearch })),
      archiveCard());
    return;
  }
  const files = (data.files || []).filter((file) => !file.dir && !/^index\.md$/i.test(file.name));
  const folders = (data.files || []).filter((file) => file.dir);
  replace(root.body,
    note('info', h('strong', null, 'Read-only for the proposer. '), `Every proposer session reads ${folderName(data.folder)}/ (index.md first); only the research flow writes it, and the next Start research moves it to the archive first (see the bottom of this page).`),
    data.older ? note('warn', h('strong', null, 'An older library. '), 'It was made by an earlier version (INDEX.md and notes/): it is shown as it is.') : null,
    h('div', { class: 'grid-2' },
      sessionCard(data.session, data.restored, data.folder),
      h('div', { class: 'card stack' },
        h('h3', null, `The papers (${files.length})`),
        files.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
          h('thead', null, h('tr', null, h('th', null, 'File'), h('th', { class: 'num' }, 'Size'), h('th', null, ''))),
          h('tbody', null, files.map((file) => h('tr', null, h('td', { class: 'mono small' }, file.name), h('td', { class: 'num' }, fmt.bytes(file.size)),
            h('td', null, button({ label: 'Open', icon: 'open', small: true, kind: 'ghost', tip: `Open ${file.name} in a new tab.`, onClick: () => openPaper(file.name) })))))))
          : h('p', { class: 'small muted' }, 'No paper is in the folder.'),
        folders.length ? h('p', { class: 'small muted' }, 'Folders: ', folders.map((item) => item.name).join(', ')) : null,
        h('p', { class: 'tiny muted mono' }, data.folder))),
    data.index ? h('section', { class: 'card stack library-index' }, h('h2', null, data.index.name || 'index.md'),
      document_(data.index.text, { label: data.index.name || 'index.md', name: data.index.name || 'index.md' }))
      : note('warn', h('strong', null, 'No index.md. '), 'The research flow asks the researcher to write one; a session that ended without it pauses, and Continue research resumes it.'),
    archiveCard());
}

async function load() {
  const config = configPath();
  if (!root || !config) return;
  try {
    const answer = await get('/api/library', { config });
    archive = await get('/api/library/archive', { config }).catch(() => null);
    if (!root || config !== configPath()) return;
    data = answer;
    draw();
  } catch (error) {
    if (root) replace(root.body, note('bad', error.message));
  }
}

export async function render(container) {
  data = null;
  root = { body: h('div', { class: 'stack' }) };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Library'),
      h('p', null, 'The research library: what Start research collected for a task, ranked in index.md, with the papers it kept.')),
    button({ label: 'Start research', icon: 'search', tip: 'Rebuild the library for a task (its contents go to the archive first). You confirm first.', onClick: startResearch })),
    root.body);
  replace(root.body, spinner('Reading the library'));
  await load();
}

export function update(topic) {
  if (!root) return;
  if (topic === 'config') { replace(root.body, spinner('Reading the library')); load(); }
}

export function dispose() {
  root = null;
}
