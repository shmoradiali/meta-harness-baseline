// Two chart forms, both part-to-whole over a few series (token types, or roles): horizontal
// stacked bars (one per role or model) and stacked columns (one per round). Marks are thin,
// segments are separated by a 2px gap in the surface colour, the data end is rounded, grid and
// axes stay recessive, every value is reachable without hovering through the table view, and
// hover or keyboard focus on a bar lists every series at that position.

import { h, s, fmt, button, replace } from './ui.js';

let clipCounter = 0;

// The value axis: four equal steps of a round size (1, 1.5, 2, 2.5, 3, 4, 5, 6 or 8 times a power of ten).
// For counts (`whole`) a step is never below 1 and never fractional: every tick is a whole number and its
// three-digit label is exact. Amounts of money may step by a fraction of a cent. A chart with nothing in it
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

function tipBox() {
  let box = document.querySelector('.chart-tip');
  if (!box) {
    box = h('div', { class: 'chart-tip', role: 'status', hidden: true });
    document.body.append(box);
  }
  return box;
}

function showTip(event, title, series, values, format, anchor) {
  const box = tipBox();
  const total = series.reduce((sum, item) => sum + (values[item.key] || 0), 0);
  replace(
    box,
    h('h4', null, title),
    series.map((item) => h('div', null, h('i', { style: { background: item.color } }), h('span', null, item.label), h('b', null, format(values[item.key] || 0)))),
    h('div', { style: { marginTop: '4px', borderTop: '1px solid var(--line)', paddingTop: '4px' } }, h('i'), h('span', null, 'Total'), h('b', null, format(total))),
  );
  box.hidden = false;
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

function hideTip() {
  tipBox().hidden = true;
}

function interactive(mark, title, series, values, format) {
  mark.setAttribute('tabindex', '0');
  mark.setAttribute('role', 'img');
  mark.setAttribute('aria-label', `${title}: ` + series.map((item) => `${item.label} ${format(values[item.key] || 0)}`).join(', '));
  mark.addEventListener('pointermove', (event) => showTip(event, title, series, values, format, mark));
  mark.addEventListener('pointerleave', hideTip);
  mark.addEventListener('focus', () => showTip(null, title, series, values, format, mark));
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

function dataTable(firstHeader, labels, series, rows, format) {
  return h('div', { class: 'table-wrap' },
    h('table', null,
      h('thead', null, h('tr', null, h('th', null, firstHeader), series.map((item) => h('th', { class: 'num' }, item.label)), h('th', { class: 'num' }, 'Total'))),
      h('tbody', null, rows.map((values, index) => h('tr', null,
        h('td', null, labels[index]),
        series.map((item) => h('td', { class: 'num' }, format(values[item.key] || 0))),
        h('td', { class: 'num' }, format(series.reduce((sum, item) => sum + (values[item.key] || 0), 0))))))));
}

// rows: [{label, values: {key: number}}]. whole: false for amounts that are not counts (money). labelWidth:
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

// columns: [{label, title, values: {key: number}}]. whole: false for amounts that are not counts (money).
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
