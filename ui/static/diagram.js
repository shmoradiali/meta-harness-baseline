// The workflow figure: the four stages of one round, who acts in each, what moves between
// them, and the files they read and write. The same drawing serves before a run (the plan),
// during it (the active stage is highlighted) and after it (what happened).

import { h, s } from './ui.js';

const WIDTH = 1246;
const HEIGHT = 396;
// Left edge and width of each stage; everything else is placed relative to these.
const SAMPLE = [44, 160];
const PROPOSE = [270, 200];
const EVALUATE = [536, 440];
const SELECT = [1042, 160];
const STAGE_Y = 150;
const STAGE_H = 112;
// The two boxes inside Evaluate: the base models solve, then the critic scores each proof.
const INNER_Y = STAGE_Y + 30;
const INNER_H = 76;

function fit(text, limit) {
  const value = String(text === null || text === undefined ? '' : text);
  return value.length > limit ? value.slice(0, Math.max(1, limit - 1)) + '…' : value;
}

// A label that does not fit on one row continues on a second one, split at a space.
function wrap(text, limit) {
  const value = String(text === null || text === undefined ? '' : text);
  const cut = value.lastIndexOf(' ', limit);
  return value.length > limit && cut >= limit / 3 ? [value.slice(0, cut), value.slice(cut + 1)] : [value];
}

// One row of text. If it still has to be shortened, the whole text is kept as its hover title.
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

function node({ x, y, width, height, title, lines, state = 'idle', inner = false }) {
  const limit = Math.floor((width - 24) / 6.1);
  const group = s('g', { class: `wf-node ${state}${inner ? ' inner' : ''}` },
    s('rect', { x, y, width, height, rx: inner ? 8 : 11 }),
    s('text', { class: 'wf-title', x: x + 13, y: y + (inner ? 19 : 23), style: inner ? 'font-size:12.5px' : null }, title));
  const first = inner ? 35 : 42;
  const items = (lines || []).filter((item) => item && item.text !== null && item.text !== undefined);
  let spare = Math.floor((height - first - 6) / 15.5) + 1 - items.length;  // Rows left over inside the box.
  let line = y + first;
  for (const item of items) {
    const rows = item.text ? (spare > 0 ? wrap(item.text, limit) : [item.text]) : [''];
    spare -= rows.length - 1;
    for (const row of rows) {
      if (row) group.append(textLine({ class: item.cls || 'wf-sub', x: x + 13, y: line }, row, limit));
      line += 15.5;
    }
  }
  const mark = glyph(state, x + width - 17, y + 17);
  if (mark) group.append(mark);
  return group;
}

function store(x, y, width, height, title, lines) {
  const limit = Math.floor((width - 24) / 5.9);
  const group = s('g', { class: 'wf-store store' },
    s('rect', { x, y, width, height, rx: 8 }),
    s('text', { class: 'wf-title', x: x + 13, y: y + 19, style: 'font-size:12.5px' }, title));
  let line = y + 35;
  for (const item of lines) {
    group.append(textLine({ class: item.cls || 'wf-actor', x: x + (item.dx || 13), y: item.same ? y + 19 : line }, item.text, item.same ? limit - 12 : limit));
    if (!item.same) line += 15;
  }
  return group;
}

function arrow(x1, y1, x2, y2, label, { soft = false, anchor = 'start' } = {}) {
  const horizontal = y1 === y2;
  const sign = horizontal ? Math.sign(x2 - x1) : Math.sign(y2 - y1);
  const head = horizontal
    ? `${x2},${y2} ${x2 - 8 * sign},${y2 - 4.5} ${x2 - 8 * sign},${y2 + 4.5}`
    : `${x2},${y2} ${x2 - 4.5},${y2 - 8 * sign} ${x2 + 4.5},${y2 - 8 * sign}`;
  const end = horizontal ? [x2 - 7 * sign, y2] : [x2, y2 - 7 * sign];
  const group = s('g', null,
    s('path', { class: 'wf-edge' + (soft ? ' soft' : ''), d: `M${x1} ${y1}L${end[0]} ${end[1]}` }),
    s('polygon', { class: 'wf-arrow' + (soft ? ' soft' : ''), points: head }));
  if (label) {
    const lx = horizontal ? (x1 + x2) / 2 : x1 + (anchor === 'end' ? -8 : 8);
    const ly = horizontal ? y1 - 8 : (y1 + y2) / 2 + 4;
    group.append(s('text', { class: 'wf-edge-label', x: lx, y: ly, 'text-anchor': horizontal ? 'middle' : anchor }, label));
  }
  return group;
}

// model: {
//   nodes: {sample, propose, evaluate, student, judge, select}: {state, live},
//   text: {sample, propose: {title, what}, evaluate, select: [first, second]},
//   actors: {proposer, proposerRoute, students: [..], studentRoute, judge, judgeRoute},
//   stores: {benchmark, references, memory, best}, edges: {batch, scores}, loop, caption, label }
export function workflowFigure(model) {
  const n = model.nodes;
  const a = model.actors;
  const t = model.text;
  const svg = s('svg', { viewBox: `0 0 ${WIDTH} ${HEIGHT}`, role: 'img', 'aria-label': model.label });
  const mid = STAGE_Y + STAGE_H / 2;
  const bottom = STAGE_Y + STAGE_H;
  const center = (stage) => stage[0] + stage[1] / 2;
  const right = (stage) => stage[0] + stage[1];
  const loopX = center(SELECT);
  const student = [EVALUATE[0] + 12, 192];
  const judge = [right(EVALUATE) - 12 - 192, 192];

  // The loop: after Select, the next round starts at Sample with the winner as incumbent.
  svg.append(
    s('path', { class: 'wf-edge loop', d: `M${loopX} ${STAGE_Y}V34a12 12 0 0 0 -12 -12H34a12 12 0 0 0 -12 12V${mid - 12}a12 12 0 0 0 12 12H37` }),
    s('polygon', { class: 'wf-arrow soft', points: `44,${mid} 36,${mid - 4.5} 36,${mid + 4.5}` }),
    s('rect', { x: WIDTH / 2 - 200, y: 11, width: 400, height: 22, rx: 11, fill: 'var(--surface)', stroke: 'var(--line)' }),
    textLine({ class: 'wf-edge-label', x: WIDTH / 2, y: 26, 'text-anchor': 'middle', style: 'font-size:11.5px' }, model.loop, 64),
  );

  // Inputs above, long-lived stores below.
  svg.append(
    store(SAMPLE[0], 52, SAMPLE[1], 46, 'Problem set', [{ text: model.stores.benchmark }]),
    store(PROPOSE[0], 52, PROPOSE[1], 46, 'References', [{ text: model.stores.references }]),
    store(PROPOSE[0], 328, right(EVALUATE) - PROPOSE[0], 50, 'Memory', [
      { text: 'every harness, its proposal, each harness run\'s trajectory and the judge\'s verdict; kept across runs', same: true, dx: 76 },
      { text: model.stores.memory, cls: 'wf-live' },
    ]),
    store(SELECT[0], 328, SELECT[1], 50, 'Exported best/', [{ text: model.stores.best, cls: 'wf-live' }]),
  );

  svg.append(
    arrow(center(SAMPLE), 98, center(SAMPLE), STAGE_Y, 'problems'),
    arrow(center(PROPOSE), 98, center(PROPOSE), STAGE_Y, 'optional reading', { soft: true }),
    arrow(right(SAMPLE), mid, PROPOSE[0], mid, model.edges.batch),
    arrow(right(PROPOSE), mid, EVALUATE[0], mid, 'harness'),
    arrow(right(EVALUATE), mid, SELECT[0], mid, model.edges.scores),
    arrow(center(PROPOSE) - 40, 328, center(PROPOSE) - 40, bottom, 'reads history', { anchor: 'end' }),
    arrow(center(PROPOSE) + 40, bottom, center(PROPOSE) + 40, 328, 'stores harness + log'),
    arrow(center(EVALUATE), bottom, center(EVALUATE), 328, 'stores trajectories + verdicts'),
    arrow(loopX, bottom, loopX, 328, 'exports winner'),
  );

  const students = (a.students || []).map((text) => ({ text, cls: 'wf-actor' }));
  svg.append(
    node({ x: SAMPLE[0], y: STAGE_Y, width: SAMPLE[1], height: STAGE_H, title: '1  Sample', state: n.sample.state,
      lines: [{ text: t.sample }, { text: 'controller, no model', cls: 'wf-actor' }, { text: n.sample.live, cls: 'wf-live' }] }),
    node({ x: PROPOSE[0], y: STAGE_Y, width: PROPOSE[1], height: STAGE_H, title: t.propose.title, state: n.propose.state,
      lines: [{ text: t.propose.what }, { text: a.proposer, cls: 'wf-actor' }, { text: a.proposerRoute, cls: 'wf-actor' }, { text: n.propose.live, cls: 'wf-live' }] }),
    node({ x: EVALUATE[0], y: STAGE_Y, width: EVALUATE[1], height: STAGE_H, title: '3  Evaluate', state: n.evaluate.state, lines: [] }),
    textLine({ class: n.evaluate.live ? 'wf-live' : 'wf-sub', x: EVALUATE[0] + 100, y: STAGE_Y + 23 }, n.evaluate.live || t.evaluate, 50),
    node({ x: student[0], y: INNER_Y, width: student[1], height: INNER_H, title: students.length > 1 ? 'Base models solve' : 'Base model solves', state: n.student.state, inner: true,
      lines: [...students.slice(0, 2), { text: n.student.live || a.studentRoute, cls: n.student.live ? 'wf-live' : 'wf-actor' }] }),
    arrow(student[0] + student[1], INNER_Y + INNER_H / 2, judge[0], INNER_Y + INNER_H / 2, 'proof'),
    node({ x: judge[0], y: INNER_Y, width: judge[1], height: INNER_H, title: 'Critic scores', state: n.judge.state, inner: true,
      lines: [{ text: a.judge, cls: 'wf-actor' }, { text: a.judgeRoute, cls: 'wf-actor' }, { text: n.judge.live, cls: 'wf-live' }] }),
    node({ x: SELECT[0], y: STAGE_Y, width: SELECT[1], height: STAGE_H, title: '4  Select', state: n.select.state,
      lines: [{ text: t.select[0] }, { text: t.select[1], cls: 'wf-actor' }, { text: n.select.live, cls: 'wf-live' }] }),
  );

  return h('figure', { class: 'figure' },
    h('div', { class: 'figure-scroll' }, svg),
    h('figcaption', null, model.caption));
}
