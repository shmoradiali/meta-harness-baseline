// A small file and folder chooser backed by the server's directory listing.

import { get } from '../api.js';
import { h, button, icon, openDialog, replace, note, fmt } from '../ui.js';
import { configPath } from '../store.js';

// Paths come from the server in its own spelling: / on macOS and Linux, \ and a drive letter on Windows.
const DRIVE = /^[A-Za-z]:[\\/]/;
const tidy = (path) => String(path || '').replace(/^\/{2,}/, '/');  // "//Users" names the same folder as "/Users"

// `name` inside the folder `dir`, with the separator the folder itself uses and never a doubled one.
function child(dir, name) {
  const separator = dir.includes('\\') && !dir.includes('/') ? '\\' : '/';
  return dir.replace(/[\\/]+$/, '') + separator + name;
}

// Resolves to an absolute path, or null when cancelled. `start` may be a folder or a file (its folder is
// opened). A relative `start` is resolved by the server against the folder of the workflow file
// `relativeTo` (the selected one by default), which is how run.py reads the paths in that file.
export function pickPath({ title, start, mode = 'file', extensions = null, relativeTo: anchor = null }) {
  let current = start || '';
  let chosen = null;
  const list = h('div', { class: 'list', style: { maxHeight: '46vh' } });
  const where = h('input', { type: 'text', 'aria-label': 'Folder', spellcheck: 'false' });
  const picked = h('input', { type: 'text', 'aria-label': 'Selected path', spellcheck: 'false' });
  const shortcuts = h('div', { class: 'row' });
  const message = h('div');

  const load = async (dir) => {
    try {
      const data = await get('/api/fs', { dir, relative_to: anchor || configPath() });
      const here = tidy(data.dir);
      current = here;
      where.value = here;
      if (mode === 'dir') picked.value = here;
      replace(shortcuts,
        button({ label: 'Up', icon: 'undo', small: true, disabled: data.parent ? false : 'This is the top folder.', tip: 'Go to the folder that contains this one.', onClick: () => load(data.parent) }),
        button({ label: 'Repository', icon: 'folder', small: true, tip: 'Jump to the folder of this repository.', onClick: () => load(data.root) }),
        button({ label: 'Home', icon: 'folder', small: true, tip: 'Jump to your home folder.', onClick: () => load(data.home) }));
      const rows = data.entries.filter((entry) => entry.dir || mode === 'file')
        .filter((entry) => entry.dir || !extensions || extensions.some((ext) => entry.name.toLowerCase().endsWith(ext)));
      replace(list, rows.length ? rows.map((entry) => h('button', {
        type: 'button', class: 'list-item', style: { gridTemplateColumns: '20px 1fr auto', display: 'grid', alignItems: 'center', gap: '8px' },
        tip: entry.dir ? 'Open this folder.' : 'Select this file.',
        onclick: (event) => {
          if (entry.dir) load(child(here, entry.name));
          else {
            picked.value = child(here, entry.name);
            for (const item of list.children) item.setAttribute('aria-pressed', 'false');
            event.currentTarget.setAttribute('aria-pressed', 'true');
          }
        },
      }, icon(entry.dir ? 'folder' : 'file'), h('span', { class: 'truncate' }, entry.name), h('span', { class: 'tiny muted' }, entry.dir ? '' : fmt.bytes(entry.size))))
        : h('p', { class: 'muted small', style: { padding: '12px' } }, mode === 'file' ? 'No matching files in this folder.' : 'No sub-folders here.'));
      replace(message);
    } catch (error) {
      replace(message, note('bad', error.message));
    }
  };
  where.addEventListener('keydown', (event) => { if (event.key === 'Enter') { event.preventDefault(); load(where.value); } });

  const dialog = openDialog({
    title,
    body: h('div', { class: 'stack' },
      h('div', { class: 'field-control' }, where,
        button({ label: 'Go', small: true, tip: 'Open the folder typed on the left.', onClick: () => load(where.value) })),
      shortcuts, message, list,
      h('div', { class: 'field' }, h('label', null, mode === 'dir' ? 'Folder to use (you may type a folder that does not exist yet)' : 'File to use'), picked)),
    actions: [
      { label: 'Cancel', tip: 'Close without choosing anything.', value: null },
      { label: mode === 'dir' ? 'Use this folder' : 'Use this file', kind: 'primary', tip: 'Put the path shown above into the setting.',
        onClick: () => { chosen = picked.value.trim(); return chosen ? true : false; }, value: 'ok' },
    ],
  });
  load(current);
  return dialog.closed.then((value) => (value === 'ok' ? chosen : null));
}

// The folder that holds `path`: "/a/b.yaml" gives "/a", "/a" gives "/", "C:\a" gives "C:\".
export function dirname(path) {
  const value = String(path || '').replace(/[\\/]+$/, '');
  const cut = Math.max(value.lastIndexOf('/'), value.lastIndexOf('\\'));
  if (cut < 0) return '';
  const head = value.slice(0, cut);
  return head === '' || /^[A-Za-z]:$/.test(head) ? head + value[cut] : head;
}

// Express `target` relative to the folder `base` when both are absolute and share their first folders (and,
// on Windows, their drive); otherwise keep it absolute. Either separator is read; the result uses /, which
// run.py accepts on every platform.
export function relativeTo(base, target) {
  const parse = (path) => {
    const value = String(path || '');
    const drive = DRIVE.test(value) ? value.slice(0, 2).toLowerCase() : '';
    if (!drive && !value.startsWith('/')) return null;
    // A backslash separates folders only in a Windows path; elsewhere it can be part of a name.
    return { drive, parts: value.slice(drive.length).split(drive ? /[\\/]+/ : /\/+/).filter(Boolean) };
  };
  const from = parse(base);
  const to = parse(target);
  if (!from || !to || from.drive !== to.drive) return tidy(target);
  const same = (left, right) => (from.drive ? left.toLowerCase() === right.toLowerCase() : left === right);  // Windows ignores case
  let shared = 0;
  while (shared < from.parts.length && shared < to.parts.length && same(from.parts[shared], to.parts[shared])) shared += 1;
  if (shared < (from.drive ? 1 : 2)) return tidy(target);  // Nothing meaningful in common: an absolute path reads better.
  return [...Array(from.parts.length - shared).fill('..'), ...to.parts.slice(shared)].join('/') || '.';
}
