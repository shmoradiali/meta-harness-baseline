// The workflow figure, drawn from a flow of the workflow file: one box per node, left to right in the order a walk
// from the start node first meets them, and its arrows. An arrow to the next box is a straight line; an arrow back
// (a loop) is a curve under the boxes, an arrow that skips boxes a curve above them, each with its label. The same
// drawing serves before a run (the plan), during it (the node at work is highlighted) and after it.

import { h, s } from './ui.js';
import { walkOrder, arrowsOf, stepOf, stepLine, titleOf } from './flow.js';

function fit(text, limit) {
  const value = String(text === null || text === undefined ? '' : text);
  return value.length > limit ? value.slice(0, Math.max(1, limit - 1)) + '…' : value;
}

// One row of text. If it has to be shortened, the whole text is kept as its hover title.
function textLine(attributes, text, limit) {
  const shown = fit(text, limit);
  return s('text', attributes, shown, shown.endsWith('…') && shown !== String(text) ? s('title', null, String(text)) : null);
}

function glyph(state, x, y) {
  if (state === 'done') {
    return s('g', null,
      s('circle', { cx: x, cy: y, r: 8, class: 'wf-check' }),
      s('path', { d: `M${x - 4} ${y}l3 3 5-6`, fill: 'none', stroke: 'var(--surface)', 'stroke-width': 1.8, 'stroke-linecap': 'round', 'stroke-linejoin': 'round' }));
  }
  if (state === 'active') {
    return s('path', { class: 'wf-spin', d: `M${x} ${y - 7}a7 7 0 1 1 -7 7` });
  }
  if (state === 'failed') {
    return s('g', null,
      s('circle', { cx: x, cy: y, r: 8, fill: 'var(--critical)' }),
      s('path', { d: `M${x - 3} ${y - 3}l6 6M${x + 3} ${y - 3}l-6 6`, stroke: '#fff', 'stroke-width': 1.8, 'stroke-linecap': 'round' }));
  }
  if (state === 'paused') {
    return s('g', null,
      s('circle', { cx: x, cy: y, r: 8, fill: 'var(--warn)' }),
      s('path', { d: `M${x - 2.5} ${y - 3.5}v7M${x + 2.5} ${y - 3.5}v7`, stroke: '#3a2800', 'stroke-width': 1.8, 'stroke-linecap': 'round' }));
  }
  return null;
}

// How many characters fit on one row of a box of this width.
const rowLimit = (width) => Math.floor((width - 26) / 6.1);

// A line too long for its box goes on over as many rows as it needs, split at spaces (a word longer than a row is cut).
function wrap(text, limit) {
  const rows = [];
  let row = '';
  for (const word of String(text).split(' ')) {
    if (row && (row + ' ' + word).length > limit) {
      rows.push(row);
      row = word;
    } else row = row ? row + ' ' + word : word;
  }
  if (row) rows.push(row);
  return rows;
}

// The rows of a box's lines: [{text, cls}], one entry per row. A line with a clock ({since, prefix}: the text is the prefix and the
// time since `since`) stays on one row, so that its time can be rewritten in place.
function rowsOf(lines, width) {
  return (lines || []).filter((entry) => entry && entry.text).flatMap((entry) => (entry.since
    ? [{ text: entry.text, cls: entry.cls, since: entry.since, prefix: entry.prefix }]
    : wrap(entry.text, rowLimit(width)).map((text) => ({ text, cls: entry.cls }))));
}

// One box: its title, then its lines ({text, cls}), each over as many rows as it needs. A box with onClick acts as a button.
function box({ x, y, width, height, title, lines, state, onClick, tip, id }) {
  const limit = rowLimit(width);
  const group = s('g', {
    class: `wf-node ${state || 'idle'}${onClick ? ' clickable' : ''}`, role: onClick ? 'button' : null, tabindex: onClick ? '0' : null,
    'data-focus': onClick ? `node-${id}` : null, 'aria-label': onClick ? tip || title : null, onclick: onClick || null,
    onkeydown: onClick ? (event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onClick(event); } } : null,
  },
  s('rect', { x, y, width, height, rx: 11 }),
  textLine({ class: 'wf-title', x: x + 13, y: y + 23 }, title, limit - 3),
  tip ? s('title', null, tip) : null);
  let line = y + 42;
  for (const item of rowsOf(lines, width)) {
    const clock = item.since ? { 'data-since': String(item.since), 'data-prefix': item.prefix || '' } : {};
    group.append(textLine({ class: item.cls || 'wf-sub', x: x + 13, y: line, ...clock }, item.text, limit));
    line += 15.5;
  }
  const mark = glyph(state, x + width - 17, y + 17);
  if (mark) group.append(mark);
  return group;
}

// An arrowhead at (x, y) pointing right, up or down.
function head(x, y, toward) {
  const points = {
    r: `${x},${y} ${x - 8},${y - 4.5} ${x - 8},${y + 4.5}`,
    u: `${x},${y} ${x - 4.5},${y + 8} ${x + 4.5},${y + 8}`,
    d: `${x},${y} ${x - 4.5},${y - 8} ${x + 4.5},${y - 8}`,
  }[toward];
  return s('polygon', { class: 'wf-arrow', points });
}

function label(x, y, text) {
  return text ? textLine({ class: 'wf-edge-label', x, y, 'text-anchor': 'middle' }, text, 40) : null;
}

// Append what there is: a missing label (null) must not become the text "null".
function add(parent, ...items) {
  parent.append(...items.filter(Boolean));
}

// The arrows of a flow as the figure draws them: a node's `next`, labelled with its label (or its condition when it has none).
export function flowArrows(flow) {
  return (flow.nodes || []).flatMap((node) => arrowsOf(node).map((arrow) => ({ from: node.id, to: arrow.go, label: arrow.label || (arrow.if ? `if ${arrow.if}` : '') })));
}

// A flow's figure from the workflow file alone: a box per node with one line per step, and the arrows. `states` gives a
// box a state by node id; `options` are the figure's own (label, small, caption, onNode).
export function plainFlowFigure(outline, flow, options, states) {
  const nodes = walkOrder(flow).map((node) => ({ id: node.id, title: titleOf(node), state: (states && states[node.id]) || 'idle',
    lines: (node.steps || []).map((name) => ({ text: stepLine(outline, stepOf(outline, name), options && options.problems) })) }));
  return flowFigure({ small: true, ...options, nodes, arrows: flowArrows(flow) });
}

// model: {
//   label: what the figure shows, for screen readers;
//   nodes: [{id, title, lines: [{text, cls, since, prefix}], state: idle | active | done | paused | failed, tip}], in walk order
//     (a line with `since`, an epoch, and `prefix` is a clock: its text is the prefix and the time since; see the data-since of the page);
//   arrows: [{from, to (a node id, or 'end'), label}];
//   notes: {node id: [short texts under its box]} (the folders it reads and writes);
//   endNote: a text under "end"; caption; small: a compact drawing (the research card, the Guide); onNode(id) }
export function flowFigure(model) {
  const nodes = model.nodes || [];
  const small = Boolean(model.small);
  const width = small ? 190 : 214;
  const gap = small ? 70 : 92;
  const left = 54;
  const rows = Math.max(1, ...nodes.map((node) => rowsOf(node.lines, width).length));
  const height = Math.max(small ? 62 : 84, 40 + rows * 15.5);
  const where = new Map(nodes.map((node, index) => [node.id, index]));
  const xOf = (index) => left + index * (width + gap);
  const endX = nodes.length ? xOf(nodes.length - 1) + width + gap * 0.55 : left;

  // Which arrows go over the boxes (a jump forward, or to `end` from a box that is not the last one), which go under
  // them (back, or to the box itself), and which are straight; each curve gets a lane of its own.
  const over = [];
  const under = [];
  const straight = [];
  for (const arrow of model.arrows || []) {
    const from = where.get(arrow.from);
    const to = arrow.to === 'end' ? nodes.length : where.get(arrow.to);
    if (from === undefined || to === undefined) continue;
    const entry = { ...arrow, fromIndex: from, toIndex: to };
    if (to === from + 1) straight.push(entry);
    else if (to > from + 1) over.push(entry);
    else under.push(entry);
  }
  const top = 30 + over.length * 18;
  const middle = top + height / 2;
  const bottom = top + height;
  const underBottom = bottom + (under.length ? 18 + under.length * 20 : 0);
  // The notes under a box (the folders it reads and writes), each over as many rows as it needs.
  const noteLimit = Math.floor((width + gap - 10) / 5.9);
  const notesOf = (id) => ((model.notes || {})[id] || []).flatMap((text) => wrap(text, noteLimit));
  const noteRows = Math.max(0, ...nodes.map((node) => notesOf(node.id).length));
  const total = underBottom + (noteRows ? 16 + noteRows * 15 : 10) + 6;
  const viewWidth = Math.max(small ? 420 : 760, endX + 76);
  // Drawn at its own size (the card scrolls when it is wider), so that the text keeps its size whatever the flow.
  const svg = s('svg', { viewBox: `0 0 ${viewWidth} ${total}`, width: viewWidth, height: total, role: 'img', 'aria-label': model.label || 'Workflow' });

  if (nodes.length) add(svg, s('path', { class: 'wf-edge', d: `M${left - 40} ${middle}H${left - 7}` }), head(left, middle, 'r'));
  add(svg, s('g', { class: 'wf-end' },
    s('rect', { x: endX, y: middle - 13, width: 46, height: 26, rx: 13 }),
    s('text', { class: 'wf-sub', x: endX + 23, y: middle + 4, 'text-anchor': 'middle' }, 'end')));
  if (model.endNote) add(svg, textLine({ class: 'wf-actor', x: endX, y: middle + 30 }, model.endNote, 24));

  for (const arrow of straight) {
    const x1 = xOf(arrow.fromIndex) + width;
    const x2 = arrow.toIndex === nodes.length ? endX : xOf(arrow.toIndex);
    const y = arrow.toIndex === nodes.length ? middle : middle - 10;
    add(svg, s('path', { class: 'wf-edge', d: `M${x1} ${y}H${x2 - 7}` }), head(x2, y, 'r'), label((x1 + x2) / 2, y - 7, arrow.label));
  }
  over.forEach((arrow, lane) => {
    const x1 = xOf(arrow.fromIndex) + width / 2 + 16;
    const toEnd = arrow.toIndex === nodes.length;
    const x2 = toEnd ? endX + 23 : xOf(arrow.toIndex) + width / 2 - 16;
    const end = toEnd ? middle - 13 : top;
    const y = top - 14 - lane * 18;
    add(svg, s('path', { class: 'wf-edge', d: `M${x1} ${top}V${y + 8}a8 8 0 0 1 8 -8H${x2 - 8}a8 8 0 0 1 8 8V${end - 7}` }),
      head(x2, end, 'd'), label((x1 + x2) / 2, y - 4, arrow.label));
  });
  under.forEach((arrow, lane) => {
    const self = arrow.fromIndex === arrow.toIndex;
    const x1 = xOf(arrow.fromIndex) + width / 2 + (self ? 40 : 16);
    const x2 = xOf(arrow.toIndex) + width / 2 - (self ? 0 : 16);
    const y = bottom + 18 + lane * 20;
    add(svg, s('path', { class: 'wf-edge loop', d: `M${x1} ${bottom}V${y - 8}a8 8 0 0 1 -8 8H${x2 + 8}a8 8 0 0 1 -8 -8V${bottom + 7}` }),
      head(x2, bottom, 'u'), label((x1 + x2) / 2, y + 13, arrow.label));
  });

  nodes.forEach((node, index) => {
    add(svg, box({ x: xOf(index), y: top, width, height, title: node.title, lines: node.lines, state: node.state, tip: node.tip, id: node.id,
      onClick: model.onNode ? () => model.onNode(node.id) : null }));
    notesOf(node.id).forEach((text, row) => {
      add(svg, textLine({ class: 'wf-actor', x: xOf(index), y: underBottom + 18 + row * 15 }, text, noteLimit));
    });
  });

  return h('figure', { class: 'figure' + (small ? ' small' : '') },
    h('div', { class: 'figure-scroll', 'data-keep': 'figure' }, svg),
    model.caption ? h('figcaption', null, model.caption) : null);
}
