// Shared building blocks: DOM helpers, buttons that always explain themselves, tooltips, dialogs and formatting.
// (Code and Markdown are drawn by text.js.) Everything that comes from a run (model text, file names, problem IDs) is
// inserted with textContent, never as HTML.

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

export function replace(element, ...children) {
  element.replaceChildren(...children.flat(Infinity).filter((c) => c !== null && c !== undefined && c !== false));
  return element;
}

// ------------------------------------------------------------------ redrawing, naming controls, rows that act as buttons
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

// Gives a control a stable name, so that preserve() puts the keyboard focus back on its replacement when the section is
// redrawn. For a wrapper (an action(): a button and its explanation) the name goes to its button.
export function named(name, element) {
  const control = element.matches('button') ? element : element.querySelector('button') || element;
  control.dataset.focus = name;
  return element;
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

// ------------------------------------------------------------------ icons
const ICONS = {
  overview: 'M3 12h4l3-8 4 16 3-8h4',
  settings: 'M4 6h16M4 12h16M4 18h16M9 4v4M15 10v4M7 16v4',
  ledger: 'M6 3h12v18l-3-2-3 2-3-2-3 2zM9 8h6M9 12h6',
  harness: 'M12 3l9 5-9 5-9-5zM3 13l9 5 9-5M3 17.5l9 5 9-5',
  system: 'M7 7h10v10H7zM10 3v4M14 3v4M10 17v4M14 17v4M3 10h4M3 14h4M17 10h4M17 14h4',
  guide: 'M5 4h9a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3zM17 20h2V6h-2',
  play: 'M7 5l12 7-12 7z',
  stop: 'M6 6h12v12H6z',
  pause: 'M9 5v14M15 5v14',
  refresh: 'M20 11a8 8 0 0 0-14.5-4M4 4v4h4M4 13a8 8 0 0 0 14.5 4M20 20v-4h-4',
  check: 'M5 12.5l4.5 4.5L19 7',
  x: 'M6 6l12 12M18 6L6 18',
  alert: 'M12 4l9 16H3zM12 10v4M12 17v.5',
  info: 'M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 11v6M12 7.5v.5',
  copy: 'M9 9h11v11H9zM5 15H4V4h11v1',
  download: 'M12 4v11M7 11l5 5 5-5M5 20h14',
  open: 'M14 5h5v5M19 5l-8 8M11 6H5v13h13v-6',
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
  wrench: 'M14.5 5.5a4.5 4.5 0 0 0 5.6 5.6L10 21l-4-4 9.9-10.1a4.5 4.5 0 0 0-1.4-1.4z',
  list: 'M8 6h12M8 12h12M8 18h12M4 6h.5M4 12h.5M4 18h.5',
  table: 'M4 5h16v14H4zM4 10h16M4 15h16M10 5v14',
  shield: 'M12 3l8 3v6c0 5-3.5 8-8 9-4.5-1-8-4-8-9V6z',
  book: 'M4 5a2 2 0 0 1 2-2h13v16H6a2 2 0 0 0-2 2zM4 21V5M8 7h7',
  grid: 'M4 4h16v16H4zM4 9.3h16M4 14.6h16M9.3 4v16M14.6 4v16',
  history: 'M4 12a8 8 0 1 0 2.3-5.6M4 4v4h4M12 8v4l3 2',
  trash: 'M4 7h16M10 11v6M14 11v6M6 7l1 13h10l1-13M9 7V4h6v3',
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

// A primary action with its explanation always visible underneath.
export function action(options) {
  return h('div', { class: 'action' }, button(options), h('small', null, options.explain || options.tip));
}

// A dropdown of model names (it scrolls), with "Other" for any name the CLI accepts: that shows a text box.
// `names` already holds the current model. value() is the name chosen, or the one typed under Other.
export function modelPicker({ id, names, value, onChange }) {
  const OTHER = '\u0000other';
  const current = value === null || value === undefined ? '' : String(value);
  const input = h('input', { type: 'text', value: current, hidden: true, spellcheck: 'false', placeholder: 'model name', 'aria-label': 'another model name',
    oninput: () => onChange && onChange(input.value) });
  const select = h('select', { id, 'data-focus': id, style: { maxWidth: '24em' }, onchange: (event) => {
    input.hidden = event.target.value !== OTHER;
    if (event.target.value === OTHER) input.focus();
    if (onChange) onChange(event.target.value === OTHER ? input.value : event.target.value);
  } },
  names.map((name) => h('option', { value: name, selected: name === current }, name)),
  h('option', { value: OTHER }, 'Other (type a name)...'));
  return { element: h('div', { class: 'field-control' }, select, input), value: () => (select.value === OTHER ? input.value.trim() : select.value) };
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
  // A figure of a table by its column name: tokens compact, seconds as a time, any other number as written (compact from 10,000;
  // a fraction with at most three decimals, so a score of 2/3 reads 0.667), a mapping (one figure per problem) by its size.
  figure(column, value) {
    if (value === null || value === undefined) return '-';
    if (/token/.test(column)) return fmt.compact(value);
    if (/second/.test(column)) return fmt.seconds(value);
    if (typeof value === 'number') return Math.abs(value) >= 10000 ? fmt.compact(value) : String(Number.isInteger(value) ? value : Number(value.toFixed(3)));
    if (typeof value === 'object' && !Array.isArray(value)) return plural(Object.keys(value).length, 'value');
    return String(value);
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
  // An ISO time (as run.py writes it) as epoch seconds; null when it is not a time.
  epoch(iso) {
    const value = Date.parse(iso || '') / 1000;
    return Number.isFinite(value) ? value : null;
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

// A bulleted list in small type; `gap` is the space above it, `items` are texts or nodes.
export function bullets(items, gap = '6px') {
  return h('ul', { class: 'small', style: { margin: `${gap} 0 0`, paddingLeft: '1.2em' } }, items.map((item) => h('li', null, item)));
}

// A sentence with a command under it that can be copied (the command may be missing: then it is the sentence only).
export function withCommand(text, command, what = 'the command') {
  return h('div', null, text, command ? h('div', { class: 'row', style: { gap: '8px', marginTop: '4px' } },
    h('code', { class: 'mono small', style: { wordBreak: 'break-all' } }, command),
    button({ label: 'Copy', icon: 'copy', small: true, kind: 'ghost', tip: 'Copy this command to the clipboard.', onClick: () => copyText(command, what) })) : null);
}

// A number with its noun: "1 call", "2 calls", "3 matches".
export function plural(number, word) {
  return `${fmt.int(number)} ${word}${number === 1 ? '' : /(s|sh|ch)$/.test(word) ? 'es' : 's'}`;
}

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

export function emptyState(title, text, ...extra) {
  return h('div', { class: 'empty' }, h('h3', null, title), h('p', null, text), extra.length ? h('div', { class: 'row', style: { justifyContent: 'center', marginTop: '12px' } }, extra) : null);
}

export function spinner(text) {
  return h('div', { class: 'row muted', role: 'status' }, badge(text || 'Loading', 'live'));
}
