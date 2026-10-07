// Text for the reader: code with a little highlighting, Markdown (to DOM, never to HTML), and a document with a switch
// back to its exact source. Everything that comes from a run (model text, file names, problem IDs) is inserted with
// textContent, never as HTML.

import { h, button, fmt, replace, copyText } from './ui.js';

function downloadText(name, text, type = 'text/plain') {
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

function markdown(source) {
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
