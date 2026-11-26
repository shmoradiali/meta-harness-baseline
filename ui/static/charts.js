// Three chart forms: part-to-whole over a few series (token kinds, or roles) as horizontal
// stacked bars (one per role or model) or stacked columns (one per round), and a measure over time. Marks are thin,
// segments are separated by a 2px gap in the surface colour, the data end is rounded, grid and
// axes stay recessive, every value is reachable without hovering through the table view, and
// hover or keyboard focus on a bar lists every series at that position.

import { h, s, fmt, button, replace } from './ui.js';

let clipCounter = 0;

// The value axis: four equal steps of a round size (1, 1.5, 2, 2.5, 3, 4, 5, 6 or 8 times a power of ten).
// For counts (`whole`) a step is never below 1 and never fractional: every tick is a whole number and its
// three-digit label is exact. Other amounts (MB, weights) may step by a fraction. A chart with nothing in it
// keeps only its zero.
function axis(value, whole = true) {
  if (!(value > 0) || !Number.isFinite(value)) return { max: 1, ticks: [0] };
  const quarter = value / 4;
  if (!whole) {
    const power = 10 ** Math.floor(Math.log10(quarter));
    const factor = [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((item) => quarter <= item * power * (1 + 1e-9));
    const step = Number((factor * power).toPrecision(12));
    return { max: 4 * step, ticks: [0, step, 2 * step, 3 * step, 4 * step].map((tick) => Number(tick.toPrecision(12))) };
  }
  let power = 1;
  while (power * 10 <= quarter) power *= 10;
  let step = quarter <= 1 ? 1 : 10 * power;
  for (const factor of [1, 1.5, 2, 2.5, 3, 4, 5, 6, 8]) {
    if (quarter > 1 && quarter <= factor * power && Number.isInteger(factor * power)) {
      step = factor * power;
      break;
    }
  }
  return { max: 4 * step, ticks: [0, step, 2 * step, 3 * step, 4 * step] };
}

// The tip of a chart. A chart in a drawer is in an open modal dialog, which the browser paints in its
// top layer above everything else: its tip must be inside that dialog too, or it stays hidden behind it.
function tipBox(anchor) {
  const host = (anchor && anchor.closest && anchor.closest('dialog[open]')) || document.body;
  let box = host.querySelector(':scope > .chart-tip');
  if (!box) {
    box = h('div', { class: 'chart-tip', role: 'status', hidden: true });
    host.append(box);
  }
  return box;
}

function showTip(event, title, series, values, format, anchor, summed = true) {
  hideTip();
  const box = tipBox(anchor);
  const total = series.reduce((sum, item) => sum + (values[item.key] || 0), 0);
  replace(
    box,
    h('h4', null, title),
    series.map((item) => h('div', null, h('i', { style: { background: item.color } }), h('span', null, item.label), h('b', null, format(values[item.key] || 0)))),
    summed ? h('div', { style: { marginTop: '4px', borderTop: '1px solid var(--line)', paddingTop: '4px' } }, h('i'), h('span', null, 'Total'), h('b', null, format(total))) : null,
  );
  box.hidden = false;
  placeTip(box, event, anchor);
}

// The tip beside the pointer, or beside `anchor` without one (keyboard focus), kept inside the window.
function placeTip(box, event, anchor) {
  const size = box.getBoundingClientRect();
  let x;
  let y;
  if (event && event.clientX) {
    x = event.clientX + 14;
    y = event.clientY + 14;
  } else {
    const rect = anchor.getBoundingClientRect();
    x = rect.right + 8;
    y = rect.top;
  }
  box.style.left = Math.max(8, Math.min(x, window.innerWidth - size.width - 8)) + 'px';
  box.style.top = Math.max(8, Math.min(y, window.innerHeight - size.height - 8)) + 'px';
}

// The same tip for a chart drawn elsewhere (views/compare.js): a title and rows [{color, label, value, className}].
export function showRowsTip(event, anchor, title, rows) {
  hideTip();
  const box = tipBox(anchor);
  replace(box, h('h4', null, title), rows.map((row) => h('div', { class: row.className || null },
    h('i', { style: { background: row.color || 'transparent' } }), h('span', null, row.label), h('b', null, row.value))));
  box.hidden = false;
  placeTip(box, event, anchor);
}

export function hideTip() {
  document.querySelectorAll('.chart-tip').forEach((box) => { box.hidden = true; });
}

function interactive(mark, title, series, values, format, summed = true) {
  mark.setAttribute('tabindex', '0');
  mark.setAttribute('role', 'img');
  mark.setAttribute('aria-label', `${title}: ` + series.map((item) => `${item.label} ${format(values[item.key] || 0)}`).join(', '));
  mark.addEventListener('pointermove', (event) => showTip(event, title, series, values, format, mark, summed));
  mark.addEventListener('pointerleave', hideTip);
  mark.addEventListener('focus', () => showTip(null, title, series, values, format, mark, summed));
  mark.addEventListener('blur', hideTip);
}

function frame({ title, subtitle, series, draw, table }) {
  let asTable = false;
  const body = h('div');
  const toggle = button({
    label: 'Table', icon: 'table', small: true, kind: 'ghost',
    tip: 'Switch between the chart and a table of the same numbers.',
    onClick: () => { asTable = !asTable; render(); },
  });
  const render = () => {
    toggle.setAttribute('aria-pressed', String(asTable));
    replace(body, asTable ? table() : [
      h('div', { class: 'chart-legend' }, series.map((item) => h('span', null, h('i', { class: 'swatch', style: { background: item.color } }), item.label))),
      draw(),
    ]);
  };
  render();
  return h('figure', { class: 'chart' },
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, title), subtitle ? h('p', null, subtitle) : null), toggle),
    body);
}

function dataTable(firstHeader, labels, series, rows, format, summed = true) {
  return h('div', { class: 'table-wrap', style: { maxHeight: '360px' } },
    h('table', null,
      h('thead', null, h('tr', null, h('th', null, firstHeader), series.map((item) => h('th', { class: 'num' }, item.label)), summed ? h('th', { class: 'num' }, 'Total') : null)),
      h('tbody', null, rows.map((values, index) => h('tr', null,
        h('td', null, labels[index]),
        series.map((item) => h('td', { class: 'num' }, format(values[item.key] || 0))),
        summed ? h('td', { class: 'num' }, format(series.reduce((sum, item) => sum + (values[item.key] || 0), 0))) : null)))));
}

// rows: [{label, values: {key: number}}]. whole: false for amounts that are not counts (MB). labelWidth:
// the room on the left for the row labels, in viewBox units (a model name needs more than a role).
export function stackedBars({ title, subtitle, rows, series, format = fmt.compact, firstHeader = '', whole = true, labelWidth = 84 }) {
  const draw = () => {
    const width = 560;
    const left = labelWidth;
    const right = 64;
    const pitch = 38;
    const thick = 18;
    const top = 6;
    const height = top + rows.length * pitch + 24;
    const plot = width - left - right;
    const totals = rows.map((row) => series.reduce((sum, item) => sum + (row.values[item.key] || 0), 0));
    const { max, ticks } = axis(Math.max(...totals, 0), whole);
    const scale = (value) => (value / max) * plot;
    const svg = s('svg', { class: 'plot', viewBox: `0 0 ${width} ${height}`, role: 'group', 'aria-label': title });
    const defs = s('defs');
    svg.append(defs);
    for (let tick = 0; tick <= 4; tick += 1) {
      const x = left + (plot * tick) / 4;
      svg.append(s('line', { class: tick === 0 ? 'baseline' : 'gridline', x1: x, x2: x, y1: top, y2: height - 22 }));
      if (tick < ticks.length) svg.append(s('text', { class: 'axis-text', x, y: height - 7, 'text-anchor': tick === 0 ? 'start' : 'middle' }, format(ticks[tick])));
    }
    rows.forEach((row, index) => {
      const y = top + index * pitch + (pitch - thick) / 2;
      const total = totals[index];
      const length = scale(total);
      const clip = 'bar-clip-' + (clipCounter += 1);
      const radius = Math.min(4, length / 2);
      // Square at the baseline, rounded at the data end.
      defs.append(s('clipPath', { id: clip }, s('path', {
        d: `M${left} ${y}h${Math.max(length - radius, 0)}a${radius} ${radius} 0 0 1 ${radius} ${radius}v${thick - 2 * radius}a${radius} ${radius} 0 0 1 ${-radius} ${radius}h${-Math.max(length - radius, 0)}z`,
      })));
      svg.append(s('text', { class: 'axis-label', x: left - 10, y: y + thick / 2 + 4, 'text-anchor': 'end' }, row.label));
      const group = s('g', { 'clip-path': `url(#${clip})`, class: 'mark' });
      let offset = left;
      series.forEach((item, position) => {
        const span = scale(row.values[item.key] || 0);
        if (span <= 0) return;
        group.append(s('rect', { x: offset, y, width: span, height: thick, fill: item.color }));
        offset += span;
        if (position < series.length - 1 && offset < left + length - 0.5) {
          group.append(s('rect', { x: offset - 1, y, width: 2, height: thick, fill: 'var(--surface)' }));
        }
      });
      // The hit area is the whole row band, not just the painted pixels.
      const hit = s('rect', { x: left, y: top + index * pitch, width: plot, height: pitch, fill: 'transparent', class: 'mark' });
      interactive(hit, row.label, series, row.values, format);
      svg.append(group, hit, s('text', { class: 'value-label', x: left + length + 6, y: y + thick / 2 + 4 }, format(total)));
    });
    return svg;
  };
  return frame({
    title, subtitle, series, draw,
    table: () => dataTable(firstHeader, rows.map((row) => row.label), series, rows.map((row) => row.values), format),
  });
}

// columns: [{label, title, values: {key: number}}]. whole: false for amounts that are not counts (MB).
export function stackedColumns({ title, subtitle, columns, series, format = fmt.compact, firstHeader = '', xTitle = '', whole = true }) {
  const draw = () => {
    const width = 560;
    const height = 232;
    const left = 46;
    const right = 10;
    const top = 10;
    const bottom = 40;
    const plotWidth = width - left - right;
    const plotHeight = height - top - bottom;
    const totals = columns.map((column) => series.reduce((sum, item) => sum + (column.values[item.key] || 0), 0));
    const { max, ticks } = axis(Math.max(...totals, 0), whole);
    const band = plotWidth / Math.max(columns.length, 1);
    const thick = Math.max(3, Math.min(24, band * 0.62));
    const every = Math.ceil(columns.length / 16);
    const svg = s('svg', { class: 'plot', viewBox: `0 0 ${width} ${height}`, role: 'group', 'aria-label': title });
    const defs = s('defs');
    svg.append(defs);
    for (let tick = 0; tick <= 4; tick += 1) {
      const y = top + plotHeight - (plotHeight * tick) / 4;
      svg.append(s('line', { class: tick === 0 ? 'baseline' : 'gridline', x1: left, x2: width - right, y1: y, y2: y }));
      if (tick < ticks.length) svg.append(s('text', { class: 'axis-text', x: left - 8, y: y + 4, 'text-anchor': 'end' }, format(ticks[tick])));
    }
    columns.forEach((column, index) => {
      const center = left + band * index + band / 2;
      const x = center - thick / 2;
      const total = totals[index];
      const size = (total / max) * plotHeight;
      const base = top + plotHeight;
      const radius = Math.min(4, thick / 2, size / 2);
      const clip = 'col-clip-' + (clipCounter += 1);
      defs.append(s('clipPath', { id: clip }, s('path', {
        d: `M${x} ${base}v${-Math.max(size - radius, 0)}a${radius} ${radius} 0 0 1 ${radius} ${-radius}h${thick - 2 * radius}a${radius} ${radius} 0 0 1 ${radius} ${radius}v${Math.max(size - radius, 0)}z`,
      })));
      const group = s('g', { 'clip-path': `url(#${clip})`, class: 'mark' });
      let offset = base;
      series.forEach((item, position) => {
        const span = ((column.values[item.key] || 0) / max) * plotHeight;
        if (span <= 0) return;
        offset -= span;
        group.append(s('rect', { x, y: offset, width: thick, height: span, fill: item.color }));
        if (position < series.length - 1 && offset > base - size + 0.5) {
          group.append(s('rect', { x, y: offset - 1, width: thick, height: 2, fill: 'var(--surface)' }));
        }
      });
      const hit = s('rect', { x: left + band * index, y: top, width: band, height: plotHeight, fill: 'transparent', class: 'mark' });
      interactive(hit, column.title || column.label, series, column.values, format);
      svg.append(group, hit);
      if (index % every === 0) {
        svg.append(s('text', { class: 'axis-text', x: center, y: base + 15, 'text-anchor': 'middle' }, column.label));
      }
    });
    if (xTitle) svg.append(s('text', { class: 'axis-label', x: left + plotWidth / 2, y: height - 4, 'text-anchor': 'middle' }, xTitle));
    return svg;
  };
  return frame({
    title, subtitle, series, draw,
    table: () => dataTable(firstHeader, columns.map((column) => column.title || column.label), series, columns.map((column) => column.values), format),
  });
}

// A measure over time: one line per series (stacked: false), or the series stacked as areas (stacked: true,
// parts of one whole, such as an episode's memory by role). points: [{t (epoch seconds), [series key]:
// number}], oldest first, at most a few hundred (the server downsamples). Hover or keyboard focus on a time
// lists every series at that sample; the Table switch shows the same numbers.
// The time axis: ticks on whole steps of local time (10 or 15 minutes up to a day), at most eight, hours
// on multiples of the step (00:00, 03:00, ...); a midnight tick shows its date.
function timeTicks(first, last) {
  const steps = [600, 900, 1800, 3600, 7200, 10800, 21600, 43200, 86400];
  const span = last - first;
  const step = steps.find((item) => span / item <= 8) || 86400 * Math.ceil(span / (8 * 86400));
  const start = new Date(first * 1000);
  if (step >= 3600) start.setMinutes(0, 0, 0);
  else start.setMinutes(Math.floor(start.getMinutes() / (step / 60)) * (step / 60), 0, 0);
  let t = start.getTime() / 1000;
  while (t < first) t += Math.min(step, 3600);
  if (step >= 3600 && step < 86400) {
    for (let guard = 0; guard < 24 && new Date(t * 1000).getHours() % (step / 3600) !== 0; guard += 1) t += 3600;
  } else if (step >= 86400) {
    for (let guard = 0; guard < 24 && new Date(t * 1000).getHours() !== 0; guard += 1) t += 3600;
  }
  const two = (value) => String(value).padStart(2, '0');
  const ticks = [];
  // Stepping the local clock (not adding seconds) keeps the hours whole across a daylight-saving change.
  for (const date = new Date(t * 1000); date.getTime() / 1000 <= last && ticks.length < 12;) {
    const midnight = date.getHours() === 0 && date.getMinutes() === 0;
    ticks.push({ t: date.getTime() / 1000, label: midnight ? `${date.getMonth() + 1}-${two(date.getDate())}` : `${two(date.getHours())}:${two(date.getMinutes())}` });
    if (step >= 3600) date.setHours(date.getHours() + step / 3600);
    else date.setMinutes(date.getMinutes() + step / 60);
  }
  return ticks;
}

export function timeChart({ title, subtitle, series, points, format = fmt.compact, stacked = false, firstHeader = 'Time', whole = false, max: fixed = null }) {
  const rows = Array.isArray(points) ? points.filter((point) => Number.isFinite(point.t)) : [];
  const label = (t) => fmt.time(t);
  const draw = () => {
    if (rows.length < 2) return h('p', { class: 'small muted' }, rows.length ? 'Only one sample so far: the chart starts with the second.' : 'No sample yet.');
    const width = 560;
    const height = 200;
    const left = 52;
    const right = 12;
    const top = 10;
    const bottom = 26;
    const plotWidth = width - left - right;
    const plotHeight = height - top - bottom;
    const first = rows[0].t;
    const span = Math.max(rows[rows.length - 1].t - first, 1);
    const totals = rows.map((row) => (stacked ? series.reduce((sum, item) => sum + (row[item.key] || 0), 0)
      : Math.max(0, ...series.map((item) => row[item.key] || 0))));
    const { max, ticks } = fixed ? { max: fixed, ticks: [0, fixed / 4, fixed / 2, (3 * fixed) / 4, fixed] } : axis(Math.max(...totals, 0), whole);
    const x = (t) => left + ((t - first) / span) * plotWidth;
    const y = (value) => top + plotHeight - (Math.min(value, max) / max) * plotHeight;
    const svg = s('svg', { class: 'plot', viewBox: `0 0 ${width} ${height}`, role: 'group', 'aria-label': title });
    for (let tick = 0; tick <= 4; tick += 1) {
      const at = top + plotHeight - (plotHeight * tick) / 4;
      svg.append(s('line', { class: tick === 0 ? 'baseline' : 'gridline', x1: left, x2: width - right, y1: at, y2: at }));
      if (tick < ticks.length) svg.append(s('text', { class: 'axis-text', x: left - 8, y: at + 4, 'text-anchor': 'end' }, format(ticks[tick])));
    }
    const times = timeTicks(first, rows[rows.length - 1].t);
    times.forEach((tick) => {
      const at = x(tick.t);
      svg.append(s('line', { class: 'gridline', x1: at, x2: at, y1: top, y2: top + plotHeight }));
      svg.append(s('text', { class: 'axis-text', x: at, y: height - 6, 'text-anchor': 'middle' }, tick.label));
    });
    if (!times.length) {
      svg.append(s('text', { class: 'axis-text', x: left, y: height - 6, 'text-anchor': 'start' }, label(first)));
      svg.append(s('text', { class: 'axis-text', x: width - right, y: height - 6, 'text-anchor': 'end' }, label(rows[rows.length - 1].t)));
    }
    if (stacked) {
      const base = rows.map(() => 0);
      series.forEach((item) => {
        const lower = base.slice();
        rows.forEach((row, index) => { base[index] += row[item.key] || 0; });
        const upper = rows.map((row, index) => `${x(row.t).toFixed(1)},${y(base[index]).toFixed(1)}`);
        const back = rows.map((row, index) => `${x(row.t).toFixed(1)},${y(lower[index]).toFixed(1)}`).reverse();
        // The surface-coloured edge keeps a 2px gap between two parts of the whole.
        svg.append(s('path', { d: `M${upper.join('L')}L${back.join('L')}Z`, fill: item.color, stroke: 'var(--surface)', 'stroke-width': '1', class: 'mark' }));
      });
    } else {
      series.forEach((item) => {
        const path = rows.filter((row) => Number.isFinite(row[item.key])).map((row) => `${x(row.t).toFixed(1)},${y(row[item.key]).toFixed(1)}`);
        if (path.length > 1) svg.append(s('path', { d: 'M' + path.join('L'), fill: 'none', stroke: item.color, 'stroke-width': '2', 'stroke-linejoin': 'round', 'stroke-linecap': 'round', class: 'mark' }));
      });
    }
    // One layer over the plot: hover shows the sample nearest the pointer (a guide line, a dot on each
    // line, and the time with every value in the tip); with keyboard focus the arrow keys move along.
    const guide = s('line', { class: 'gridline', x1: left, x2: left, y1: top, y2: top + plotHeight, visibility: 'hidden', 'stroke-dasharray': '3 3' });
    const dots = series.map((item) => s('circle', { r: 3.5, fill: item.color, stroke: 'var(--surface)', 'stroke-width': '1.5', visibility: 'hidden' }));
    svg.append(guide, ...dots);
    const layer = s('rect', { x: left, y: top, width: plotWidth, height: plotHeight, fill: 'transparent', class: 'mark', tabindex: '0', role: 'img',
      'aria-label': `${title}: ${rows.length} samples from ${fmt.full(first)} to ${fmt.full(rows[rows.length - 1].t)}; arrow keys move through them` });
    let current = rows.length - 1;
    const nearest = (t) => {
      let low = 0;
      let high = rows.length - 1;
      while (low < high) {
        const middle = (low + high) >> 1;
        if (rows[middle].t < t) low = middle + 1;
        else high = middle;
      }
      return low > 0 && t - rows[low - 1].t < rows[low].t - t ? low - 1 : low;
    };
    const show = (index, event) => {
      current = Math.max(0, Math.min(rows.length - 1, index));
      const row = rows[current];
      const at = x(row.t).toFixed(1);
      guide.setAttribute('x1', at);
      guide.setAttribute('x2', at);
      guide.setAttribute('visibility', 'visible');
      let level = 0;
      series.forEach((item, position) => {
        const value = row[item.key];
        if (!Number.isFinite(value)) {
          dots[position].setAttribute('visibility', 'hidden');
          return;
        }
        level = stacked ? level + value : value;
        dots[position].setAttribute('cx', at);
        dots[position].setAttribute('cy', y(level).toFixed(1));
        dots[position].setAttribute('visibility', 'visible');
      });
      showTip(event, fmt.full(row.t), series, row, format, layer, stacked);
    };
    const hide = () => {
      guide.setAttribute('visibility', 'hidden');
      dots.forEach((dot) => dot.setAttribute('visibility', 'hidden'));
      hideTip();
    };
    layer.addEventListener('pointermove', (event) => {
      const matrix = svg.getScreenCTM && svg.getScreenCTM();
      if (!matrix) return;
      const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse());
      show(nearest(first + ((point.x - left) / plotWidth) * span), event);
    });
    layer.addEventListener('pointerleave', hide);
    layer.addEventListener('focus', () => show(current, null));
    layer.addEventListener('blur', hide);
    layer.addEventListener('keydown', (event) => {
      const moves = { ArrowLeft: -1, ArrowRight: 1, Home: -rows.length, End: rows.length };
      if (!(event.key in moves)) return;
      event.preventDefault();
      show(current + moves[event.key], null);
    });
    svg.append(layer);
    return svg;
  };
  return frame({
    title, subtitle, series, draw,
    table: () => dataTable(firstHeader, rows.map((row) => fmt.full(row.t)), series, rows, format, stacked),
  });
}
