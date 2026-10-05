// Shared building blocks: DOM helpers, buttons that always explain themselves, tooltips,
// dialogs, formatting, and safe renderers for Markdown and code. Everything that comes from
// a run (model text, file names, problem IDs) is inserted with textContent, never as HTML.

const SVG_NS = 'http://www.w3.org/2000/svg';

function fill(element, attributes, children) {
  for (const [key, value] of Object.entries(attributes || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === 'class') element.setAttribute('class', value);
    else if (key === 'tip') element.dataset.tip = value;
    else if (key === 'dataset') Object.assign(element.dataset, value);
    else if (key === 'style' && typeof value === 'object') Object.assign(element.style, value);
    else if (key.startsWith('on') && typeof value === 'function') element.addEventListener(key.slice(2), value);
    else if (value === true) element.setAttribute(key, '');
    else element.setAttribute(key, value);
  }
  for (const child of children.flat(Infinity)) {
    if (child === null || child === undefined || child === false) continue;
    element.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return element;
}

export function h(tag, attributes, ...children) {
  return fill(document.createElement(tag), attributes, children);
}

export function s(tag, attributes, ...children) {
  return fill(document.createElementNS(SVG_NS, tag), attributes, children);
}

export function clear(element) {
  element.replaceChildren();
  return element;
}

export function replace(element, ...children) {
  element.replaceChildren(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return element;
}

// ------------------------------------------------------------------ icons
// Redraw without losing the reader's place. Elements marked data-keep="<stable name>" get their scroll
// offsets back after draw() has rebuilt them (a box that was scrolled to its end stays at its end), and an
// element marked data-focus="<stable name>" that had keyboard focus gets it back on its replacement.
export function preserve(container, draw) {
  const offsets = new Map();
  for (const element of container.querySelectorAll('[data-keep]')) {
    const atEnd = element.scrollTop > 0 && element.scrollHeight - element.clientHeight - element.scrollTop < 4;
    offsets.set(element.dataset.keep, { top: element.scrollTop, left: element.scrollLeft, atEnd });
  }
  const active = document.activeElement;
  const focus = active && active !== document.body && container.contains(active) ? active.dataset.focus : null;
  const result = draw();
  for (const element of container.querySelectorAll('[data-keep]')) {
    const saved = offsets.get(element.dataset.keep);
    if (!saved) continue;
    element.scrollTop = saved.atEnd ? element.scrollHeight : saved.top;
    element.scrollLeft = saved.left;
  }
  if (focus) {
    const next = [...container.querySelectorAll('[data-focus]')].find((element) => element.dataset.focus === focus);
    if (next) next.focus({ preventScroll: true });
  }
  return result;
}

// Click, Enter and Space for a row or card that acts as a button: h('tr', { tabindex: '0', ...activate(fn) }).
export function activate(handler) {
  return {
    onclick: handler,
    onkeydown: (event) => {
      if ((event.key !== 'Enter' && event.key !== ' ') || event.target !== event.currentTarget) return;
      event.preventDefault();
      handler(event);
    },
  };
}

const ICONS = {
  overview: 'M3 12h4l3-8 4 16 3-8h4',
  settings: 'M4 6h16M4 12h16M4 18h16M9 4v4M15 10v4M7 16v4',
  ledger: 'M6 3h12v18l-3-2-3 2-3-2-3 2zM9 8h6M9 12h6',
  harness: 'M12 3l9 5-9 5-9-5zM3 13l9 5 9-5M3 17.5l9 5 9-5',
  board: 'M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z',
  solve: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM10 8.5l5.5 3.5-5.5 3.5z',
  system: 'M7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4',
  guide: 'M5 4h9a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM17 20h2V6h-2',
  play: 'M7 5l12 7-12 7z',
  stop: 'M6 6h12v12H6z',
  refresh: 'M20 11a8 8 0 0 0-14.5-4M4 4v4h4M4 13a8 8 0 0 0 14.5 4M20 20v-4h-4',
  check: 'M5 12.5l4.5 4.5L19 7',
  x: 'M6 6l12 12M18 6L6 18',
  alert: 'M12 4l9 16H3zM12 10v4M12 17v.5',
  info: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 11v6M12 7.5v.5',
  copy: 'M9 9h11v11H9zM5 15H4V4h11v1',
  download: 'M12 4v11M7 11l5 5 5-5M5 20h14',
  open: 'M14 5h5v5M19 5l-8 8M11 6H5v13h13v-6',
  right: 'M9 6l6 6-6 6',
  down: 'M6 9l6 6 6-6',
  clock: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 7v5l3 2',
  search: 'M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4-4',
  folder: 'M3 6h6l2 2h10v11H3z',
  file: 'M6 3h8l4 4v14H6zM14 3v4h4',
  sun: 'M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zM12 2v2M12 20v2M2 12h2M20 12h2M5 5l1.5 1.5M17.5 17.5L19 19M19 5l-1.5 1.5M6.5 17.5L5 19',
  moon: 'M20 14a8 8 0 1 1-10-10 6.5 6.5 0 0 0 10 10z',
  crown: 'M4 18h16M4 18l-1-9 5 4 4-7 4 7 5-4-1 9',
  undo: 'M9 7L4 12l5 5M4 12h10a5 5 0 0 1 0 10h-2',
  save: 'M5 4h11l3 3v13H5zM8 4v5h7V4M8 20v-6h8v6',
  plus: 'M12 5v14M5 12h14',
  eye: 'M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12zM12 9a3 3 0 1 0 0 6 3 3 0 0 0 0-6z',
  flask: 'M9 3h6M10 3v6l-5 9a2 2 0 0 0 2 3h10a2 2 0 0 0 2-3l-5-9V3M7.5 15h9',
  diff: 'M8 5v8M4 9h8M4 18h8M16 7h4M16 17h4M18 15v4',
  wrench: 'M14.5 5.5a4.5 4.5 0 0 0 5.6 5.6L10 21l-4-4 9.9-10.1a4.5 4.5 0 0 0-1.4-1.4z',
  list: 'M8 6h12M8 12h12M8 18h12M4 6h.5M4 12h.5M4 18h.5',
  table: 'M4 5h16v14H4zM4 10h16M4 15h16M10 5v14',
  shield: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z',
};

export function icon(name) {
  return s(
    'svg',
    { viewBox: '0 0 24 24', fill: 'none', stroke: 'currentColor', 'stroke-width': '1.8', 'stroke-linecap': 'round',
      'stroke-linejoin': 'round', 'aria-hidden': 'true', focusable: 'false' },
    s('path', { d: ICONS[name] || ICONS.info }),
  );
}

// ------------------------------------------------------------------ buttons
// Every button carries `tip`: one sentence saying what pressing it does. A disabled button
// stays hoverable and says why it is unavailable.
export function button(options) {
  const { label, tip, kind = '', icon: iconName, onClick, disabled = false, small = false, pressed, type } = options;
  if (!tip) console.warn('Button without an explanation:', label);
  const classes = ['btn', kind, small ? 'small' : '', !label ? 'icon' : ''].filter(Boolean).join(' ');
  const element = h(
    'button',
    { type: type || 'button', class: classes, tip: disabled && typeof disabled === 'string' ? disabled : tip,
      'aria-label': label ? null : options.name || tip, 'aria-description': label ? tip : null },
    iconName ? icon(iconName) : null,
    label || null,
  );
  if (disabled) element.setAttribute('aria-disabled', 'true');
  if (pressed !== undefined) element.setAttribute('aria-pressed', String(Boolean(pressed)));
  element.addEventListener('click', (event) => {
    if (element.getAttribute('aria-disabled') === 'true') {
      event.preventDefault();
      event.stopPropagation();
      return;
    }
    if (onClick) onClick(event);
  });
  return element;
}

export function setDisabled(element, reason, tip) {
  if (reason) {
    element.setAttribute('aria-disabled', 'true');
    element.dataset.tip = typeof reason === 'string' ? reason : tip;
  } else {
    element.removeAttribute('aria-disabled');
    if (tip) element.dataset.tip = tip;
  }
}

// A primary action with its explanation always visible underneath.
export function action(options) {
  return h('div', { class: 'action' }, button(options), h('small', null, options.explain || options.tip));
}

export function badge(text, kind, iconName) {
  return h('span', { class: 'badge ' + (kind || '') }, iconName ? icon(iconName) : null, text);
}

export function note(kind, ...content) {
  const names = { info: 'info', warn: 'alert', bad: 'alert', good: 'check' };
  return h('div', { class: 'note ' + kind, role: kind === 'bad' ? 'alert' : null }, icon(names[kind] || 'info'), h('div', null, ...content));
}

// ------------------------------------------------------------------ tooltips
let tipTimer = null;
let tipTarget = null;

function hideTip() {
  clearTimeout(tipTimer);
  tipTarget = null;
  const box = document.getElementById('tooltip');
  if (box) box.hidden = true;
}

function showTip(target) {
  const box = document.getElementById('tooltip');
  const text = target.dataset.tip;
  if (!box || !text || !target.isConnected) return;
  box.textContent = text;
  box.hidden = false;
  const rect = target.getBoundingClientRect();
  const size = box.getBoundingClientRect();
  let top = rect.bottom + 8;
  if (top + size.height > window.innerHeight - 8) top = Math.max(8, rect.top - size.height - 8);
  let left = rect.left + rect.width / 2 - size.width / 2;
  left = Math.max(8, Math.min(left, window.innerWidth - size.width - 8));
  box.style.top = top + 'px';
  box.style.left = left + 'px';
}

export function installTooltips() {
  const enter = (event) => {
    const target = event.target instanceof Element ? event.target.closest('[data-tip]') : null;
    if (!target || target === tipTarget) return;
    hideTip();
    tipTarget = target;
    tipTimer = setTimeout(() => showTip(target), event.type === 'focusin' ? 60 : 280);
  };
  const leave = (event) => {
    const target = event.target instanceof Element ? event.target.closest('[data-tip]') : null;
    if (target && target === tipTarget && !(event.relatedTarget instanceof Node && target.contains(event.relatedTarget))) hideTip();
  };
  document.addEventListener('mouseover', enter);
  document.addEventListener('focusin', enter);
  document.addEventListener('mouseout', leave);
  document.addEventListener('focusout', leave);
  document.addEventListener('scroll', hideTip, true);
  document.addEventListener('keydown', (event) => { if (event.key === 'Escape') hideTip(); });
  document.addEventListener('click', hideTip, true);
}

// ------------------------------------------------------------------ toasts and dialogs
export function toast(message, kind) {
  const box = document.getElementById('toasts');
  const element = h('div', { class: 'toast ' + (kind || ''), role: kind === 'bad' ? 'alert' : 'status' }, message);
  box.append(element);
  setTimeout(() => element.remove(), kind === 'bad' ? 9000 : 4200);
}

export function reportError(error) {
  console.error(error);
  toast(error && error.message ? error.message : String(error), 'bad');
}

export function openDialog({ title, body, actions, drawer = false, subtitle = null }) {
  const dialog = h('dialog', { class: drawer ? 'drawer' : '', 'aria-label': title });
  let settle;
  const closed = new Promise((resolve) => { settle = resolve; });
  let result = null;
  const close = (value) => {
    result = value === undefined ? null : value;
    dialog.close();
  };
  if (drawer) {
    dialog.append(
      h('div', { class: 'drawer-head' },
        h('div', { class: 'grow' }, h('h2', null, title), subtitle ? h('div', { class: 'small muted', style: { marginTop: '4px' } }, subtitle) : null),
        button({ icon: 'x', tip: 'Close this panel (Esc).', name: 'Close', kind: 'ghost', onClick: () => close(null) })),
      h('div', { class: 'drawer-body' }, body),
    );
  } else {
    dialog.append(
      h('div', { class: 'dialog-body' }, h('h2', null, title), body),
      h('div', { class: 'dialog-foot' },
        (actions || [{ label: 'Close', tip: 'Close this dialog.', value: null }]).map((item) =>
          button({ label: item.label, tip: item.tip, kind: item.kind || '', icon: item.icon,
            onClick: async () => {
              if (item.onClick) {
                const outcome = await item.onClick();
                if (outcome === false) return;
              }
              close(item.value);
            } }))),
    );
  }
  // A click on the dimmed page closes the dialog, but only when the press began there too: a text
  // selection dragged out of the box ends with the mouse outside and must not close anything.
  const outside = (event) => {
    const box = dialog.getBoundingClientRect();
    return event.clientX < box.left || event.clientX > box.right || event.clientY < box.top || event.clientY > box.bottom;
  };
  let pressedOutside = false;
  dialog.addEventListener('pointerdown', (event) => { pressedOutside = event.target === dialog && outside(event); });
  dialog.addEventListener('click', (event) => {
    if (event.target === dialog && pressedOutside && outside(event)) close(null);
    pressedOutside = false;
  });
  dialog.addEventListener('close', () => { dialog.remove(); settle(result); });
  document.body.append(dialog);
  dialog.showModal();
  return { dialog, close, closed };
}

export function confirmAction({ title, lines, confirm, tip, danger = false, cancel = 'Cancel' }) {
  const body = h('div', { class: 'stack' }, (lines || []).map((line) => (line instanceof Node ? line : h('p', null, line))));
  return openDialog({
    title,
    body,
    actions: [
      { label: cancel, tip: 'Close this dialog without doing anything.', value: false },
      { label: confirm, tip, kind: danger ? 'danger' : 'primary', value: true },
    ],
  }).closed.then(Boolean);
}

// The owner redraws its tabs by calling tabs() again from onSelect, so the button that was pressed no
// longer exists afterwards. The bar that replaces it takes the keyboard focus over on its selected tab;
// otherwise focus would fall back to the page and the next Tab key would start from the top.
let tabFocus = null;   // { key, until }: a focused tab was activated and its replacement is due

export function tabs(items, selected, onSelect) {
  const key = items.map((item) => item.id).join('\n');
  const bar = h('div', { class: 'tabs', role: 'tablist' });
  for (const item of items) {
    bar.append(
      h('button', { type: 'button', role: 'tab', 'aria-selected': String(item.id === selected), tip: item.tip, dataset: { focus: 'tab-' + item.id },
        onclick: (event) => {
          if (document.activeElement === event.currentTarget) tabFocus = { key, until: Date.now() + 1500 };
          onSelect(item.id);
        } },
      item.label, item.count !== undefined ? h('span', { class: 'count' }, item.count) : null),
    );
  }
  // Left, Right, Home and End move between the tabs; Enter or Space opens the focused one.
  bar.addEventListener('keydown', (event) => {
    const all = [...bar.children];
    const at = all.indexOf(document.activeElement);
    const to = { ArrowRight: at + 1, ArrowLeft: at - 1, Home: 0, End: all.length - 1 }[event.key];
    if (at < 0 || to === undefined) return;
    event.preventDefault();
    all[(to + all.length) % all.length].focus();
  });
  if (tabFocus && tabFocus.key === key && Date.now() < tabFocus.until) {
    tabFocus = null;
    const take = (again) => {
      const active = document.activeElement;
      const lost = !active || active === document.body || !active.isConnected;
      const current = bar.querySelector('[aria-selected="true"]');
      if (bar.isConnected) { if (lost && current) current.focus({ preventScroll: true }); } else if (again) requestAnimationFrame(() => take(false));
    };
    queueMicrotask(() => take(true));   // The owner attaches the new bar right after this call returns.
  }
  return bar;
}

// ------------------------------------------------------------------ formatting
// Not a number at all (missing, NaN, infinite): every formatter prints '-' for it.
const blank = (value) => value === null || value === undefined || value === '' || !Number.isFinite(Number(value));

export const fmt = {
  int(value) {
    return blank(value) ? '-' : Math.round(Number(value)).toLocaleString('en-US');
  },
  // Three significant digits with K, M, B, T. A value that rounds up to 1000 of a unit moves to the
  // next one, so 999,500 reads 1M (not 1000K) and a trillion reads 1T (not 1000B).
  compact(value) {
    if (blank(value)) return '-';
    const number = Number(value);
    let n = Math.abs(number);
    if (n < 999.5) return String(Math.round(number) || 0);
    for (const unit of ['K', 'M', 'B', 'T']) {
      n /= 1000;
      if (n >= 999.5 && unit !== 'T') continue;
      const text = n.toFixed(n < 9.995 ? 2 : n < 99.95 ? 1 : 0);
      return (number < 0 ? '-' : '') + (text.includes('.') ? text.replace(/\.?0+$/, '') : text) + unit;
    }
    return String(number);
  },
  bytes(value) {
    if (blank(value)) return '-';
    let n = Number(value);
    if (n < 1024) return n + ' B';
    for (const unit of ['KB', 'MB']) {
      n /= 1024;
      if (n < 1023.95) return n.toFixed(1) + ' ' + unit;   // at or above this, one decimal would print 1024.0
    }
    return (n / 1024).toFixed(1) + ' GB';
  },
  seconds(value) {
    if (blank(value)) return '-';
    const n = Math.abs(Number(value));
    const sign = Number(value) < 0 ? '-' : '';
    if (Math.round(n * 1000) < 1000) return sign + Math.round(n * 1000) + ' ms';
    if (n < 59.5) return sign + n.toFixed(n < 9.95 ? 1 : 0) + ' s';
    const total = Math.round(n);
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const rest = total % 60;
    if (hours) return `${sign}${hours}h ${String(minutes).padStart(2, '0')}m`;
    return `${sign}${minutes}m ${String(rest).padStart(2, '0')}s`;
  },
  time(epoch) {
    if (!epoch) return '-';
    const date = new Date(epoch * 1000);
    const clock = date.toLocaleTimeString('en-GB', { hour12: false });
    const today = new Date();
    if (date.toDateString() === today.toDateString()) return clock;
    return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')} ${clock}`;
  },
  full(epoch) {
    if (!epoch) return '-';
    const date = new Date(epoch * 1000);
    const two = (value) => String(value).padStart(2, '0');
    return `${date.getFullYear()}-${two(date.getMonth() + 1)}-${two(date.getDate())} ${two(date.getHours())}:${two(date.getMinutes())}:${two(date.getSeconds())}`;
  },
  // Megabytes of resident memory: '123 MB', '1.2 GB'.
  mb(value) {
    if (blank(value)) return '-';
    const n = Number(value);
    return n >= 1000 ? (n / 1024).toFixed(n >= 10240 ? 0 : 1) + ' GB' : Math.round(n) + ' MB';
  },
  // Points of a weekly limit (percent of the window): '12 points', '0.4 points'.
  points(value) {
    if (blank(value)) return '-';
    const n = Number(value);
    const text = Math.abs(n) >= 10 || Number.isInteger(n) ? String(Math.round(n)) : n.toFixed(1);
    return text + (text === '1' ? ' point' : ' points');
  },
  // A token count with its unit: '1.2M tokens'.
  tokens(value) {
    return blank(value) ? '-' : fmt.compact(value) + ' tokens';
  },
  score(value) {
    return value === null || value === undefined ? '-' : Number(value).toFixed(2);
  },
  percent(value) {
    return value === null || value === undefined || Number.isNaN(value) ? '-' : Math.round(value * 100) + '%';
  },
  short(text, limit = 40) {
    const value = String(text === null || text === undefined ? '' : text);
    return value.length > limit ? value.slice(0, limit - 1) + '…' : value;
  },
  path(text, root) {
    const value = String(text || '');
    return root && value.startsWith(root + '/') ? value.slice(root.length + 1) : value;
  },
};

export function kv(pairs) {
  const list = h('dl', { class: 'kv' });
  for (const [key, value] of pairs) {
    if (value === null || value === undefined || value === '') continue;
    list.append(h('dt', null, key), h('dd', null, value));
  }
  return list;
}

export async function copyText(text, what) {
  try {
    await navigator.clipboard.writeText(text);
    toast(`Copied ${what || 'text'} to the clipboard.`);
  } catch (error) {
    toast('The browser refused clipboard access; select the text and copy it manually.', 'bad');
  }
}

export function downloadText(name, text, type = 'text/plain') {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = h('a', { href: url, download: name });
  document.body.append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 2000);
}

// ------------------------------------------------------------------ code
const PY_KEYWORDS = new Set(('False None True and as assert async await break class continue def del elif else except finally for from '
  + 'global if import in is lambda nonlocal not or pass raise return try while with yield').split(' '));
const PY_TOKEN = /("""[\s\S]*?"""|'''[\s\S]*?'''|"(?:\\.|[^"\\\n])*"|'(?:\\.|[^'\\\n])*')|(#[^\n]*)|(\b\d[\d_.eE+-]*\b)|(@[A-Za-z_][\w.]*)|([A-Za-z_]\w*)/g;
const JSON_TOKEN = /("(?:\\.|[^"\\])*")(\s*:)?|(-?\b\d[\d.eE+-]*\b)|\b(true|false|null)\b/g;

function highlight(text, language, into) {
  const push = (value, kind) => {
    if (!value) return;
    into.append(kind ? h('span', { class: 'tok-' + kind }, value) : document.createTextNode(value));
  };
  if (language === 'diff') {
    for (const line of text.split('\n')) {
      const kind = line.startsWith('+') && !line.startsWith('+++') ? 'diff-add'
        : line.startsWith('-') && !line.startsWith('---') ? 'diff-del'
          : line.startsWith('@@') ? 'diff-hunk' : '';
      into.append(kind ? h('span', { class: kind }, line + '\n') : document.createTextNode(line + '\n'));
    }
    return;
  }
  const pattern = language === 'python' ? PY_TOKEN : language === 'json' ? JSON_TOKEN : null;
  if (!pattern || text.length > 300000) {
    into.append(document.createTextNode(text));
    return;
  }
  pattern.lastIndex = 0;
  let last = 0;
  let match;
  while ((match = pattern.exec(text))) {
    push(text.slice(last, match.index));
    if (language === 'python') {
      if (match[1]) push(match[1], 's');
      else if (match[2]) push(match[2], 'c');
      else if (match[3]) push(match[3], 'n');
      else if (match[4]) push(match[4], 'd');
      else push(match[5], PY_KEYWORDS.has(match[5]) ? 'k' : '');
    } else if (match[1]) {
      push(match[1], match[2] ? 'k' : 's');
      push(match[2]);
    } else if (match[3]) push(match[3], 'n');
    else push(match[4], 'd');
    last = pattern.lastIndex;
  }
  push(text.slice(last));
}

export function languageOf(name) {
  const lower = String(name || '').toLowerCase();
  if (lower.endsWith('.py')) return 'python';
  if (lower.endsWith('.json')) return 'json';
  if (lower.endsWith('.diff')) return 'diff';
  return '';
}

export function codeBlock(text, { language = '', wrap = false, label = '', name = '' } = {}) {
  const value = String(text === null || text === undefined ? '' : text);
  const pre = h('pre', { class: 'code' + (wrap ? ' wrap' : ''), tabindex: '0', 'aria-label': label || 'Code' });
  highlight(value, language, pre);
  const bar = h('div', { class: 'codebar' },
    h('span', { class: 'small muted' }, label, label ? ' · ' : '', fmt.int(value.length), ' characters'),
    h('div', { class: 'row' },
      button({ label: 'Copy', icon: 'copy', small: true, kind: 'ghost', tip: 'Copy this text to the clipboard.', onClick: () => copyText(value, label || 'text') }),
      name ? button({ label: 'Download', icon: 'download', small: true, kind: 'ghost', tip: `Save this text as ${name}.`, onClick: () => downloadText(name, value) }) : null));
  return h('div', null, bar, pre);
}

export function jsonBlock(value, label) {
  return codeBlock(JSON.stringify(value, null, 2), { language: 'json', label });
}

// ------------------------------------------------------------------ Markdown (to DOM, never to HTML)
// This text is written by models, so two things matter more than covering the whole syntax: the
// reader must see the numbers and symbols that are in the source (step numbers, stars in formulas),
// and no input may stall the page. Every pattern below reads each character a bounded number of
// times; one run of text longer than INLINE_LIMIT is shown without inline formatting; nesting stops
// at MAX_DEPTH; a document longer than SOURCE_FIRST opens as exact source.
const INLINE_LIMIT = 100000;
const MAX_DEPTH = 8;
const MAX_COLUMNS = 64;
const SOURCE_FIRST = 200000;
// 1 code | 2 TeX, kept as written: $$..$$, $..$, \[..\], \(..\) | 3, 4 link | 5 bold | 6 italic.
// Neither a link text nor its address can contain "[", and a TeX body cannot contain its own opener, so an attempt that
// fails stops at the next delimiter instead of scanning the rest of the line again from every one.
const INLINE = /(`[^`\n]+`)|(\$\$[\s\S]+?\$\$|\$[^$\n]+\$|\\\[(?:(?!\\[[\]])[\s\S])+\\\]|\\\((?:(?!\\[()])[^\n])+\\\))|\[([^[\]\n]+)\]\((https?:\/\/[^)\s[]+)\)|\*\*([^*\n]+)\*\*|\*([^*\s][^*\n]*)\*/g;
const ITEM = /^([ \t]*)([-*+]|\d{1,9}[.)])[ \t]+(.*)$/;
const FENCE = /^(```+|~~~+)/;
const HEADING = /^(#{1,6})[ \t]+(.*)$/;
const RULE = /^(-{3,}|\*{3,}|_{3,})[ \t]*$/;
// Emphasis is taken only where prose puts it: opened at the start of the text or after a space or an
// opening bracket or quote, closed before the end, a space or closing punctuation. Stars anywhere else
// (2*n*m, n**2, x^*y^*, (a*b)*(c*d)) are part of a formula and stay in the text.
const opensEmphasis = (before) => before === undefined || /[\s([{"'“‘—–]/.test(before);
const closesEmphasis = (after) => after === undefined || /[\s.,;:!?)\]}"'”’—–-]/.test(after);  // '-': *non*-trivial

function inline(text, into) {
  if (text.length > INLINE_LIMIT) {
    into.append(text);
    return into;
  }
  INLINE.lastIndex = 0;
  let last = 0;
  let match;
  while ((match = INLINE.exec(text))) {
    const marked = match[5] !== undefined ? match[5] : match[6];
    if (marked !== undefined && !(opensEmphasis(text[match.index - 1]) && closesEmphasis(text[INLINE.lastIndex]) && !/^\s|\s$/.test(marked))) {
      INLINE.lastIndex = match.index + 1;   // Not emphasis: keep the star and look again from the next character.
      continue;
    }
    if (match.index > last) into.append(text.slice(last, match.index));
    if (match[1]) into.append(h('code', null, match[1].slice(1, -1)));
    else if (match[2]) into.append(h('span', { class: 'mono' }, match[2]));
    else if (match[3]) into.append(h('a', { href: match[4], target: '_blank', rel: 'noopener noreferrer' }, match[3]));
    else if (match[5] !== undefined) into.append(h('strong', null, match[5]));
    else into.append(h('em', null, match[6]));
    last = INLINE.lastIndex;
  }
  if (last < text.length) into.append(text.slice(last));
  return into;
}

// Width of the leading whitespace, with tab stops every four columns.
function indentOf(line) {
  let width = 0;
  for (let index = 0; index < line.length; index += 1) {
    if (line[index] === ' ') width += 1;
    else if (line[index] === '\t') width += 4 - (width % 4);
    else break;
  }
  return width;
}

function dedent(line, columns) {
  let width = 0;
  let index = 0;
  while (index < line.length && width < columns && (line[index] === ' ' || line[index] === '\t')) {
    width += line[index] === '\t' ? 4 - (width % 4) : 1;
    index += 1;
  }
  return line.slice(index);
}

// "## Title ##": drop the closing hashes.
function headingText(text) {
  const trimmed = text.trimEnd();
  let end = trimmed.length;
  while (end > 0 && trimmed[end - 1] === '#') end -= 1;
  return end < trimmed.length && end > 0 && /[ \t]/.test(trimmed[end - 1]) ? trimmed.slice(0, end).trimEnd() : trimmed;
}

const paragraph = (text) => inline(text, h('p', { style: { whiteSpace: 'pre-wrap' } }));
const startsBlock = (line) => !line.trim() || FENCE.test(line) || /^#{1,6}[ \t]/.test(line) || line.startsWith('>') || ITEM.test(line);
// The row under a table header, such as |---|:-:|.
const separatorRow = (line) => line.length <= 2000 && /^[\s:|-]+$/.test(line) && line.includes('|') && line.includes('-');
const cells = (row) => row.trim().replace(/^\||\|$/g, '').split('|').map((cell) => cell.trim());

// A list is of one kind: numbered "1." or "1)", or bulleted with -, * or +. A change of kind starts a
// new list. The marker is shown as it was written (styles.css), because in a proof a leading "-" or
// "*" may be a sign or an operator that only looks like a bullet.
const kindOf = (marker) => marker.slice(-1);
const KIND_CLASS = { ')': 'paren', '-': 'dash', '*': 'star', '+': 'plus' };

// One list: the items of one kind that follow each other, also across blank lines. An item owns the
// lines indented under it (wrapped text, further paragraphs, a nested list); they are rendered as
// blocks of their own inside the item. Numbers are shown as written: the list starts at its first
// number, and an item that breaks the sequence carries its own.
function list(lines, start, depth) {
  const first = ITEM.exec(lines[start]);
  const kind = kindOf(first[2]);
  const ordered = /\d/.test(first[2]);
  const items = [];
  let index = start;
  while (index < lines.length) {
    const match = ITEM.exec(lines[index]);
    if (!match || kindOf(match[2]) !== kind) break;
    const indent = indentOf(match[1]);
    const content = indent + match[2].length + 1;   // the column the item's own text starts in
    const body = [match[3]];
    index += 1;
    while (index < lines.length) {
      let next = index;
      while (next < lines.length && !lines[next].trim()) next += 1;   // blank lines stay only when more of the item follows
      if (next >= lines.length || indentOf(lines[next]) < indent + 2) break;
      for (; index < next; index += 1) body.push('');
      body.push(dedent(lines[index], content));
      index += 1;
    }
    items.push({ number: ordered ? Number(match[2].slice(0, -1)) : null, body });
    let next = index;
    while (next < lines.length && !lines[next].trim()) next += 1;
    if (next >= lines.length || !ITEM.test(lines[next])) break;   // the blank lines are left for the caller
    index = next;
  }
  const element = h(ordered ? 'ol' : 'ul');
  const numbers = items.map((item) => item.number);
  // "1. 1. 1." asks for automatic numbering; any other sequence is shown exactly as written.
  const automatic = numbers.length > 1 && numbers.every((number) => number === numbers[0]);
  if (ordered && numbers[0] !== 1) element.setAttribute('start', String(numbers[0]));
  if (KIND_CLASS[kind]) element.setAttribute('class', KIND_CLASS[kind]);
  if (ordered) {
    // Room for long numbers ("2026."), which would otherwise hang out of the text column.
    const digits = String(automatic ? numbers[0] + numbers.length - 1 : numbers.reduce((most, number) => Math.max(most, number), 0)).length;
    if (digits > 2) element.style.paddingLeft = `${(0.62 * digits + 1).toFixed(2)}em`;
  }
  let expected = numbers[0];
  for (const item of items) {
    const entry = h('li', { style: { whiteSpace: 'pre-wrap' } });
    if (ordered && !automatic && item.number !== expected) entry.setAttribute('value', String(item.number));
    expected = (automatic ? expected : item.number) + 1;
    const parts = blocks(item.body, depth + 1);
    // An item that starts with plain text keeps it on the marker's line; what follows goes below it.
    if (parts.length && parts[0].tagName === 'P') {
      const lead = parts.shift();
      while (lead.firstChild) entry.append(lead.firstChild);
    }
    for (const part of parts) entry.append(part);
    element.append(entry);
  }
  return [element, index];
}

function blocks(lines, depth) {
  if (depth >= MAX_DEPTH) return [h('p', { style: { whiteSpace: 'pre-wrap' } }, lines.join('\n'))];
  const out = [];
  let index = 0;
  while (index < lines.length) {
    const line = lines[index];
    let match;
    if (!line.trim()) { index += 1; continue; }
    if ((match = FENCE.exec(line))) {
      const buffer = [];
      index += 1;
      while (index < lines.length && !lines[index].startsWith(match[1])) buffer.push(lines[index++]);
      index += 1;
      out.push(h('pre', null, h('code', null, buffer.join('\n'))));
    } else if ((match = HEADING.exec(line))) {
      out.push(inline(headingText(match[2]), h('h' + Math.min(match[1].length + 2, 6), null)));
      index += 1;
    } else if (RULE.test(line)) {
      out.push(h('hr'));
      index += 1;
    } else if (line.startsWith('>')) {
      const buffer = [];
      while (index < lines.length && lines[index].startsWith('>')) buffer.push(lines[index++].replace(/^>[ \t]?/, ''));
      out.push(h('blockquote', null, h('div', { class: 'prose' }, blocks(buffer, depth + 1))));
    } else if (ITEM.test(line)) {
      const [element, next] = list(lines, index, depth);
      out.push(element);
      index = next;
    } else if (line.includes('|') && index + 1 < lines.length && separatorRow(lines[index + 1]) && cells(line).length <= MAX_COLUMNS) {
      const head = cells(line);
      const table = h('table', null, h('thead', null, h('tr', null, head.map((cell) => inline(cell, h('th'))))));
      const body = h('tbody');
      index += 2;
      while (index < lines.length && lines[index].includes('|') && lines[index].trim()) {
        const row = cells(lines[index++]);
        // A row wider than the header keeps its text: the surplus stays in the last column.
        if (row.length > head.length) row.splice(head.length - 1, row.length, row.slice(head.length - 1).join(' | '));
        body.append(h('tr', null, row.map((cell) => inline(cell, h('td')))));
      }
      table.append(body);
      out.push(h('div', { class: 'table-wrap' }, table));
    } else {
      const buffer = [line];
      index += 1;
      while (index < lines.length && !startsBlock(lines[index])) buffer.push(lines[index++]);
      out.push(paragraph(buffer.join('\n')));
    }
  }
  return out;
}

export function markdown(source) {
  return h('div', { class: 'prose' }, blocks(String(source || '').replace(/\r\n?/g, '\n').split('\n'), 0));
}

// Rendered text with a switch back to the exact source: proofs carry TeX that reads better raw. `raw` opens it
// as the exact source, which the Rendered button then formats.
export function document_(text, { name = '', label = '', raw: source = false } = {}) {
  const value = String(text || '');
  const holder = h('div');
  const large = value.length > SOURCE_FIRST;
  let raw = large || source;
  let failed = false;
  const draw = () => {
    let body = null;
    if (!raw) {
      try {
        body = markdown(value);
      } catch (error) {
        console.error(error);
        failed = true;
        raw = true;
      }
    }
    if (raw) body = h('pre', { class: 'code wrap', tabindex: '0' }, value);
    replace(
      holder,
      h('div', { class: 'codebar' },
        h('span', { class: 'small muted' }, label, label ? ' · ' : '', fmt.int(value.length), ' characters'),
        h('div', { class: 'row' },
          button({ label: raw ? 'Rendered' : 'Source', icon: raw ? 'eye' : 'file', small: true, kind: 'ghost',
            tip: raw ? 'Show the text with Markdown formatting applied.' : 'Show the exact characters, without any formatting.',
            onClick: (event) => {
              const focused = document.activeElement === event.currentTarget;
              raw = !raw;
              failed = false;
              draw();
              if (focused) holder.querySelector('button').focus({ preventScroll: true });
            } }),
          button({ label: 'Copy', icon: 'copy', small: true, kind: 'ghost', tip: 'Copy the exact text to the clipboard.', onClick: () => copyText(value, label || 'text') }),
          name ? button({ label: 'Download', icon: 'download', small: true, kind: 'ghost', tip: `Save the exact text as ${name}.`, onClick: () => downloadText(name, value) }) : null)),
      failed ? h('p', { class: 'small muted' }, 'This text could not be formatted, so its exact source is shown.')
        : large && raw ? h('p', { class: 'small muted' }, 'This text is long, so it opens as exact source. Rendered applies Markdown formatting and can take a moment.') : null,
      body,
    );
  };
  draw();
  return holder;
}

export function emptyState(title, text, ...extra) {
  return h('div', { class: 'empty' }, h('h3', null, title), h('p', null, text), extra.length ? h('div', { class: 'row', style: { justifyContent: 'center', marginTop: '12px' } }, extra) : null);
}

export function spinner(text) {
  return h('div', { class: 'row muted', role: 'status' }, badge(text || 'Loading', 'live'));
}
