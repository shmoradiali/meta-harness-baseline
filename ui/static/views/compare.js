// Compare: the running time of chosen programs on every instance, side by side (the Programs page's Compare view).
// A program is a round of the selected run, or a pool program: round 1 of another run whose records the workflow names
// (harnesses.js finds them). One row per instance, slowest first by the reference (the pool's best time on it, else the
// best of every program), each chosen program a marker in its series colour and shape (kept while it stays chosen, never
// handed to another program), a hairline from the fastest to the slowest, a log time axis, the time limit when a program
// reached it, and the geometric mean over the instances as the last row. A run that is not correct counts at the time
// limit, as the workflow scores it: the program's marker on that instance is hollow. Hovering a row (or the arrow keys,
// with the plot focused) lists every chosen program's time on it; the Table button shows the same numbers.

import { h, s, replace, button, toast } from '../ui.js';
import { showRowsTip, hideTip } from '../charts.js';
import { secondsText, percentText } from '../figures.js';

const MAX = 8;                       // the palette's categorical slots (--series-1 .. --series-8)
const SHAPES = ['circle', 'square', 'triangle', 'diamond', 'down', 'pentagon', 'hexagon', 'star'];
const color = (slot) => `var(--series-${slot + 1})`;

// ------------------------------------------------------------------ a program's figures from its run index
// /api/rounds' answer and a round's number -> { seconds: {instance: mean time as scored}, failed: {instance: runs not
// correct}, runs: {instance: runs}, geomean, correct_rate, solved, problems }, or null when the round is not evaluated.
export function figuresOf(index, round) {
  const entry = ((index && index.rounds) || []).find((item) => item.round === round);
  const summary = entry ? Object.values(entry.summary || {})[0] : null;
  if (!summary || !summary.seconds_by_problem) return null;
  const failed = {};
  const runs = {};
  for (const table of Object.values((index && index.tables) || {})) {
    for (const cells of Object.values((table && table.items) || {})) {
      const cell = cells && cells[String(round)];
      if (!cell || !cell.base) continue;
      runs[cell.base] = (runs[cell.base] || 0) + 1;
      if (cell.category && cell.category !== 'PASS') failed[cell.base] = (failed[cell.base] || 0) + 1;
    }
  }
  return { seconds: summary.seconds_by_problem, failed, runs, geomean: summary.geomean_seconds, correct_rate: summary.correct_rate,
    solved: summary.solved, problems: summary.problems };
}

// ------------------------------------------------------------------ markers
function shapePath(shape, x, y, r) {
  const polygon = (points) => 'M' + points.map(([a, b]) => `${(x + a).toFixed(2)},${(y + b).toFixed(2)}`).join('L') + 'Z';
  const regular = (sides, radius, turn) => polygon(Array.from({ length: sides }, (_, i) => {
    const angle = turn + (2 * Math.PI * i) / sides;
    return [radius * Math.cos(angle), radius * Math.sin(angle)];
  }));
  switch (shape) {
    case 'square': return polygon([[-r * 0.86, -r * 0.86], [r * 0.86, -r * 0.86], [r * 0.86, r * 0.86], [-r * 0.86, r * 0.86]]);
    case 'triangle': return polygon([[0, -r * 1.15], [r * 1.05, r * 0.8], [-r * 1.05, r * 0.8]]);
    case 'down': return polygon([[0, r * 1.15], [r * 1.05, -r * 0.8], [-r * 1.05, -r * 0.8]]);
    case 'diamond': return polygon([[0, -r * 1.25], [r * 1.05, 0], [0, r * 1.25], [-r * 1.05, 0]]);
    case 'pentagon': return regular(5, r * 1.1, -Math.PI / 2);
    case 'hexagon': return regular(6, r * 1.05, 0);
    case 'star': return polygon(Array.from({ length: 10 }, (_, i) => {
      const radius = i % 2 ? r * 0.55 : r * 1.3;
      const angle = -Math.PI / 2 + (Math.PI * i) / 5;
      return [radius * Math.cos(angle), radius * Math.sin(angle)];
    }));
    default: return `M${(x - r).toFixed(2)},${y.toFixed(2)}a${r},${r} 0 1,0 ${2 * r},0a${r},${r} 0 1,0 ${-2 * r},0Z`;
  }
}

// A marker: filled with the program's colour and ringed in the surface colour (overlapping markers stay apart), or hollow.
function marker(slot, x, y, r, hollow = false) {
  return s('path', { d: shapePath(SHAPES[slot], x, y, r), fill: hollow ? 'var(--surface)' : color(slot),
    stroke: hollow ? color(slot) : 'var(--surface)', 'stroke-width': hollow ? 1.6 : 1.2, class: 'mark' });
}

function swatch(slot, size = 12) {
  const box = s('svg', { width: size, height: size, viewBox: `0 0 ${size} ${size}`, 'aria-hidden': 'true' });
  box.append(marker(slot, size / 2, size / 2, size * 0.34));
  return box;
}

// ------------------------------------------------------------------ the chosen programs
// The choice is remembered per workflow file: [[key, slot], ...]. Each chosen program keeps its slot (its colour and
// shape) until it is unchosen; a newly chosen one takes the lowest free slot.
const storeKey = (config) => `mh-compare:${config || ''}`;

function recall(config) {
  try {
    const raw = JSON.parse(localStorage.getItem(storeKey(config)) || 'null');
    return Array.isArray(raw) ? new Map(raw.filter((pair) => Array.isArray(pair) && pair.length === 2)) : null;
  } catch (error) {
    return null;
  }
}

function remember(config, chosen) {
  try { localStorage.setItem(storeKey(config), JSON.stringify([...chosen.entries()])); } catch (error) { /* private mode */ }
}

// ------------------------------------------------------------------ the view
// programs: [{key, label, group ('pool' or 'round'), title, figures (figuresOf)}], in the order the chips list them;
// limit: the time limit in seconds (the workflow's), or null.
export function compareView({ config, programs, limit = null }) {
  const usable = programs.filter((program) => program.figures);
  let chosen = recall(config);
  if (!chosen) {
    // First visit: every pool program and the newest evaluated round.
    chosen = new Map();
    const rounds = usable.filter((program) => program.group === 'round');
    [...usable.filter((program) => program.group === 'pool'), rounds[rounds.length - 1]].filter(Boolean).slice(0, MAX)
      .forEach((program, slot) => chosen.set(program.key, slot));
  }
  for (const key of [...chosen.keys()]) if (!usable.some((program) => program.key === key)) chosen.delete(key);
  let asTable = false;
  const picks = h('div', { class: 'compare-groups' });
  const body = h('div');
  const toggle = button({ label: 'Table', icon: 'table', small: true, kind: 'ghost', tip: 'Switch between the chart and a table of the same numbers.',
    onClick: () => { asTable = !asTable; draw(); } });

  const freeSlot = () => [...Array(MAX).keys()].find((slot) => ![...chosen.values()].includes(slot));
  const flip = (program) => {
    if (chosen.has(program.key)) chosen.delete(program.key);
    else if (chosen.size >= MAX) { toast(`At most ${MAX} programs at once: unselect one first.`, 'warn'); return; }
    else chosen.set(program.key, freeSlot());
    remember(config, chosen);
    draw();
  };

  const draw = () => {
    toggle.setAttribute('aria-pressed', String(asTable));
    const groups = [['pool', 'Pool'], ['round', 'Rounds']].map(([group, name]) => {
      const members = usable.filter((program) => program.group === group);
      if (!members.length) return null;
      return h('div', { class: 'compare-group' }, h('span', { class: 'label' }, name), members.map((program) => {
        const slot = chosen.get(program.key);
        const on = slot !== undefined;
        const full = !on && chosen.size >= MAX;
        const element = h('button', { type: 'button', class: 'pick', 'aria-pressed': String(on), 'aria-disabled': full ? 'true' : null,
          tip: `${on ? 'Hide' : 'Show'} ${program.title}${full ? ` (at most ${MAX} at once)` : ''}. Its geometric-mean time ${secondsText(program.figures.geomean)}, ${percentText(program.figures.correct_rate)} of runs correct.`,
          onclick: () => flip(program) },
        on ? swatch(slot) : h('span', { class: 'swatch', style: { background: 'var(--line-2)', borderRadius: '50%' } }),
        program.label, h('span', { class: 'figure' }, secondsText(program.figures.geomean)));
        return element;
      }));
    });
    replace(picks, groups.filter(Boolean));
    const shown = usable.filter((program) => chosen.has(program.key)).map((program) => ({ ...program, slot: chosen.get(program.key) }))
      .sort((a, b) => a.slot - b.slot);
    replace(body, !shown.length ? h('p', { class: 'small muted' }, 'Choose programs above to compare them.')
      : asTable ? table(shown, rowsOf(usable)) : plot(shown, rowsOf(usable), limit));
  };
  draw();
  return h('figure', { class: 'chart card stack' },
    h('div', { class: 'card-head' },
      h('div', { style: { flex: '1 1 480px', minWidth: '0' } }, h('h2', null, 'Running time per instance'),
        h('p', null, 'CPU time per run: the mean of each program\'s runs on the instance, a run that was not correct counted at the time limit (hollow marker). '
          + 'Rows: slowest first, by the pool\'s best time. Hover a row for every chosen program\'s time on it.')),
      toggle),
    picks, body);
}

// The instances, slowest first by the reference: the best pool program's time on each, else the best of all programs'.
function rowsOf(programs) {
  const ids = [...new Set(programs.flatMap((program) => Object.keys(program.figures.seconds)))];
  const pool = programs.filter((program) => program.group === 'pool');
  const reference = (id) => Math.min(...(pool.length ? pool : programs).map((program) => program.figures.seconds[id]).filter(Number.isFinite));
  return ids.map((id) => ({ id, reference: reference(id) })).sort((a, b) => b.reference - a.reference || a.id.localeCompare(b.id));
}

// A program's geometric mean: the workflow's own figure (geomean_seconds: over the instances, of each one's geometric-mean
// time), so the row agrees with the chips and the run index; worked out from the instances' times when the summary has none.
const geomeanOf = (program, ids) => {
  if (Number.isFinite(program.figures.geomean)) return program.figures.geomean;
  const values = ids.map((id) => program.figures.seconds[id]).filter((value) => Number.isFinite(value) && value > 0);
  return values.length ? Math.exp(values.reduce((sum, value) => sum + Math.log(value), 0) / values.length) : NaN;
};

// The tick labels of the log axis: 10 ms, 100 ms, 1 s, 10 s, 100 s.
const tickText = (value) => (value < 1 ? `${Math.round(value * 1000)} ms` : `${Math.round(value)} s`);

function plot(shown, rows, limit) {
  const ids = rows.map((row) => row.id);
  const values = shown.flatMap((program) => ids.map((id) => program.figures.seconds[id])).filter((value) => Number.isFinite(value) && value > 0);
  const reached = Number.isFinite(limit) && values.some((value) => value >= limit * 0.999);
  const low = Math.pow(10, Math.floor(Math.log10(Math.min(...values))));
  const high = Math.pow(10, Math.ceil(Math.log10(Math.max(...values, reached ? limit : 0) * 1.0001)));
  const width = 860;
  const left = 168;
  const right = reached ? 46 : 18;
  const top = 26;
  const rowHeight = 15;
  const gap = 18;            // between the instances and the geometric mean
  const plotWidth = width - left - right;
  const bottomRow = top + rows.length * rowHeight + gap;
  const height = bottomRow + rowHeight + 30;
  const x = (value) => left + ((Math.log10(value) - Math.log10(low)) / (Math.log10(high) - Math.log10(low))) * plotWidth;
  const svg = s('svg', { class: 'plot compare-plot', viewBox: `0 0 ${width} ${height}`, role: 'group', tabindex: '0',
    'aria-label': `Running time of ${shown.length} programs on ${rows.length} instances; the arrow keys move from row to row.` });

  // The grid: one line per power of ten, labelled at the top and the bottom.
  for (let power = Math.log10(low); power <= Math.log10(high) + 1e-9; power += 1) {
    const value = Math.pow(10, power);
    const at = x(value);
    svg.append(s('line', { class: 'gridline', x1: at, x2: at, y1: top - 4, y2: bottomRow + rowHeight }));
    svg.append(s('text', { class: 'axis-text', x: at, y: top - 10, 'text-anchor': 'middle' }, tickText(value)));
    svg.append(s('text', { class: 'axis-text', x: at, y: bottomRow + rowHeight + 18, 'text-anchor': 'middle' }, tickText(value)));
  }
  if (reached) {
    const at = x(limit);
    svg.append(s('line', { class: 'limit-line', x1: at, x2: at, y1: top - 4, y2: bottomRow + rowHeight }));
    svg.append(s('text', { class: 'axis-text', x: at + 4, y: top + 6, 'text-anchor': 'start' }, 'limit'));
  }
  svg.append(s('line', { class: 'baseline', x1: 8, x2: width - right, y1: bottomRow - gap / 2, y2: bottomRow - gap / 2 }));

  const bands = [];
  const drawRow = (y, label, valueOf, hollowOf, total) => {
    const band = s('rect', { class: 'row-band', x: 0, y: y - rowHeight / 2, width, height: rowHeight });
    svg.append(band);
    svg.append(s('text', { class: total ? 'row-label total' : 'row-label', x: left - 10, y: y + 4, 'text-anchor': 'end' }, label));
    const at = shown.map((program) => valueOf(program)).filter((value) => Number.isFinite(value) && value > 0);
    if (at.length > 1) svg.append(s('line', { class: 'connector', x1: x(Math.min(...at)), x2: x(Math.max(...at)), y1: y, y2: y }));
    shown.forEach((program) => {
      const value = valueOf(program);
      if (Number.isFinite(value) && value > 0) svg.append(marker(program.slot, x(value), y, total ? 6 : 4.3, hollowOf(program)));
    });
    return band;
  };

  rows.forEach((row, position) => {
    const y = top + position * rowHeight + rowHeight / 2;
    const band = drawRow(y, row.id, (program) => program.figures.seconds[row.id], (program) => (program.figures.failed[row.id] || 0) > 0, false);
    bands.push({ band, title: row.id, lines: () => tipLines(shown, (program) => program.figures.seconds[row.id], (program) => {
      const failed = program.figures.failed[row.id] || 0;
      const runs = program.figures.runs[row.id] || 0;
      return failed ? `${failed} of ${runs} runs not correct, counted at the limit` : '';
    }) });
  });
  const totalY = bottomRow + rowHeight / 2;
  const totals = new Map(shown.map((program) => [program.key, geomeanOf(program, ids)]));
  const totalBand = drawRow(totalY, 'Geometric mean', (program) => totals.get(program.key), () => false, true);
  bands.push({ band: totalBand, title: `Geometric mean over the ${ids.length} instances`, lines: () => tipLines(shown, (program) => totals.get(program.key), (program) => {
    const figures = program.figures;
    return Number.isFinite(figures.correct_rate) && figures.correct_rate < 1 ? `${percentText(figures.correct_rate)} of runs correct` : '';
  }) });

  // Hover or the arrow keys: the row's every time in the tip, the fastest first.
  let current = bands.length - 1;
  const show = (index, event) => {
    current = Math.max(0, Math.min(bands.length - 1, index));
    bands.forEach((item, position) => item.band.classList.toggle('active', position === current));
    showRowsTip(event, bands[current].band, bands[current].title, bands[current].lines());
  };
  bands.forEach((item, position) => {
    item.band.addEventListener('pointermove', (event) => show(position, event));
    item.band.addEventListener('pointerleave', hideTip);
  });
  svg.addEventListener('focus', () => show(current, null));
  svg.addEventListener('blur', hideTip);
  svg.addEventListener('keydown', (event) => {
    const moves = { ArrowUp: -1, ArrowDown: 1, Home: -bands.length, End: bands.length };
    if (!(event.key in moves)) return;
    event.preventDefault();
    show(current + moves[event.key], null);
  });
  return svg;
}

// The tip's lines for one row: every chosen program with its time, the fastest first and marked; `note` adds a remark.
function tipLines(shown, valueOf, note) {
  const listed = shown.map((program) => ({ program, value: valueOf(program) })).filter((item) => Number.isFinite(item.value))
    .sort((a, b) => a.value - b.value);
  const best = listed.length ? listed[0].value : NaN;
  return listed.map((item, position) => {
    const remark = note(item.program);
    const ratio = position > 0 && best > 0 ? ` (${(item.value / best).toFixed(2)}×)` : listed.length > 1 ? ' (fastest)' : '';
    return { color: color(item.program.slot), label: item.program.label + (remark ? ` · ${remark}` : ''), value: secondsText(item.value) + ratio,
      className: position === 0 && listed.length > 1 ? 'best' : null };
  });
}

function table(shown, rows) {
  const ids = rows.map((row) => row.id);
  const cell = (program, value, best, failed) => h('td', { class: 'num', style: value === best && shown.length > 1 ? { fontWeight: '600' } : null },
    Number.isFinite(value) ? secondsText(value) + (failed ? ' *' : '') : '–');
  const line = (label, valueOf, failedOf) => {
    const best = Math.min(...shown.map(valueOf).filter(Number.isFinite));
    return h('tr', null, h('td', { class: 'mono small' }, label), shown.map((program) => cell(program, valueOf(program), best, failedOf(program))));
  };
  return h('div', { class: 'stack' },
    h('div', { class: 'table-wrap', style: { maxHeight: '560px' } }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Instance'), shown.map((program) => h('th', { class: 'num' }, h('span', { class: 'row', style: { justifyContent: 'flex-end', gap: '6px' } }, swatch(program.slot), program.label))))),
      h('tbody', null,
        rows.map((row) => line(row.id, (program) => program.figures.seconds[row.id], (program) => (program.figures.failed[row.id] || 0) > 0)),
        line('Geometric mean', (program) => geomeanOf(program, ids), () => false)))),
    h('p', { class: 'tiny muted' }, 'Bold: the fastest of the chosen programs on the row. *: a run that was not correct, counted at the time limit.'));
}

// ------------------------------------------------------------------ the trajectory (the Rounds page)
// The search's geometric-mean time round by round, on a log time axis: the round's program as a line with a marker per
// evaluated round (hollow: a round with runs that were not correct, counted at the time limit), the best so far as a
// step, and the pool programs as horizontal references labelled at the right, with the best pool program on each
// instance ("pool best"). The x axis runs to the planned number of rounds, so the progress shows. Hover (or the arrow
// keys, with the plot focused) gives a round's figures; the Table button the same numbers.
const nice = (low, high) => {
  const span = Math.log10(high) - Math.log10(low);
  const steps = span > 2.5 ? [1] : span > 1.2 ? [1, 2, 5] : [1, 1.5, 2, 3, 5, 7];
  const ticks = [];
  for (let power = Math.floor(Math.log10(low)); power <= Math.ceil(Math.log10(high)); power += 1) {
    for (const step of steps) {
      const value = step * Math.pow(10, power);
      if (value >= low * 0.999 && value <= high * 1.001) ticks.push(value);
    }
  }
  return ticks;
};
const shortText = (value) => (value < 0.001 ? `${Math.round(value * 1e6)} µs` : value < 1 ? `${+(value * 1000).toPrecision(3)} ms` : `${+value.toPrecision(3)} s`);

export function trajectoryView({ index, pool = [], planned = 0 }) {
  const points = ((index && index.rounds) || []).map((entry) => {
    const summary = Object.values(entry.summary || {})[0] || null;
    return summary && Number.isFinite(summary.geomean_seconds) ? { round: entry.round, geomean: summary.geomean_seconds, speedup: summary.speedup,
      correct: summary.correct_rate, pass: summary.pass, runs: summary.runs } : null;
  }).filter(Boolean).sort((a, b) => a.round - b.round);
  if (!points.length) return null;
  let best = Infinity;
  points.forEach((point) => { best = Math.min(best, point.geomean); point.best = best; });
  // The references: each pool program's geometric mean, and that of the best pool program on each instance.
  const members = pool.map((member) => ({ member, figures: figuresOf(member.index, member.entry.round) })).filter((item) => item.figures);
  const references = members.map((item) => ({ label: item.member.label, value: item.figures.geomean })).filter((item) => Number.isFinite(item.value));
  if (members.length > 1) {
    const ids = [...new Set(members.flatMap((item) => Object.keys(item.figures.seconds)))];
    const mins = ids.map((id) => Math.min(...members.map((item) => item.figures.seconds[id]).filter(Number.isFinite))).filter((value) => Number.isFinite(value) && value > 0);
    if (mins.length) references.push({ label: 'pool best', value: Math.exp(mins.reduce((sum, value) => sum + Math.log(value), 0) / mins.length), best: true });
  }
  let asTable = false;
  const body = h('div');
  const toggle = button({ label: 'Table', icon: 'table', small: true, kind: 'ghost', tip: 'Switch between the chart and a table of the same numbers.',
    onClick: () => { asTable = !asTable; draw(); } });
  const draw = () => {
    toggle.setAttribute('aria-pressed', String(asTable));
    replace(body, asTable ? trajectoryTable(points, references) : [
      h('div', { class: 'chart-legend' },
        h('span', null, h('i', { class: 'swatch', style: { background: 'var(--series-1)', borderRadius: '50%' } }), 'the round\'s program'),
        h('span', null, h('i', { class: 'swatch', style: { background: 'var(--ink-2)', height: '2px' } }), 'best so far'),
        references.length ? h('span', null, h('i', { class: 'swatch', style: { background: 'var(--muted)', height: '1px' } }), 'pool programs (reference)') : null),
      trajectoryPlot(points, references, Math.max(planned || 0, points[points.length - 1].round)),
    ]);
  };
  draw();
  const last = points[points.length - 1];
  return h('figure', { class: 'chart card stack' },
    h('div', { class: 'card-head' },
      h('div', { style: { flex: '1 1 480px', minWidth: '0' } }, h('h2', null, 'Trajectory'),
        h('p', null, `The geometric mean of the CPU time over the instances, round by round (log scale: lower is faster). Round ${last.round}: ${secondsText(last.geomean)}`
          + `${Number.isFinite(last.speedup) ? `, ${last.speedup.toFixed(2)}× the reference` : ''}; best so far ${secondsText(last.best)}. `
          + 'A hollow marker: a round with runs that were not correct, counted at the time limit.')),
      toggle),
    body);
}

function trajectoryPlot(points, references, rounds) {
  const width = 860;
  const left = 64;
  const right = 150;
  const top = 14;
  const bottom = 34;
  const height = 300;
  const plotWidth = width - left - right;
  const plotHeight = height - top - bottom;
  const values = [...points.map((point) => point.geomean), ...references.map((item) => item.value)];
  const low = Math.min(...values) / 1.25;
  const high = Math.max(...values) * 1.25;
  const x = (round) => (rounds <= 1 ? left + plotWidth / 2 : left + ((round - 1) / (rounds - 1)) * plotWidth);
  const y = (value) => top + plotHeight - ((Math.log10(value) - Math.log10(low)) / (Math.log10(high) - Math.log10(low))) * plotHeight;
  const svg = s('svg', { class: 'plot trajectory-plot', viewBox: `0 0 ${width} ${height}`, role: 'group', tabindex: '0',
    'aria-label': `Geometric-mean time over ${points.length} evaluated rounds; the arrow keys move from round to round.` });
  nice(low, high).forEach((value) => {
    svg.append(s('line', { class: 'gridline', x1: left, x2: left + plotWidth, y1: y(value), y2: y(value) }));
    svg.append(s('text', { class: 'axis-text', x: left - 8, y: y(value) + 4, 'text-anchor': 'end' }, shortText(value)));
  });
  const every = rounds <= 20 ? 1 : 5;
  for (let round = 1; round <= rounds; round += 1) {
    if (round !== 1 && round % every) continue;
    svg.append(s('text', { class: 'axis-text', x: x(round), y: height - 12, 'text-anchor': 'middle' }, String(round)));
  }
  svg.append(s('text', { class: 'axis-text', x: left + plotWidth / 2, y: height - 0.5, 'text-anchor': 'middle' }, 'round'));
  svg.append(s('line', { class: 'baseline', x1: left, x2: left + plotWidth, y1: top + plotHeight, y2: top + plotHeight }));
  // The references, labelled at the right; labels closer than 13 units are moved apart, keeping their order.
  const placed = references.map((item) => ({ ...item, at: y(item.value) })).sort((a, b) => a.at - b.at);
  placed.forEach((item, position) => { item.label_at = position ? Math.max(item.at, placed[position - 1].label_at + 13) : item.at; });
  const overflow = placed.length ? placed[placed.length - 1].label_at - (top + plotHeight) : 0;
  if (overflow > 0) placed.forEach((item) => { item.label_at -= overflow; });
  placed.forEach((item) => {
    svg.append(s('line', { class: item.best ? 'ref-line best' : 'ref-line', x1: left, x2: left + plotWidth, y1: item.at, y2: item.at }));
    svg.append(s('text', { class: item.best ? 'ref-label best' : 'ref-label', x: left + plotWidth + 8, y: item.label_at + 4 }, `${item.label} ${shortText(item.value)}`));
  });
  // Best so far (a step), then the rounds' line and markers.
  const step = points.map((point, position) => (position ? `H${x(point.round).toFixed(1)}V${y(point.best).toFixed(1)}` : `M${x(point.round).toFixed(1)},${y(point.best).toFixed(1)}`)).join('');
  if (points.length > 1) svg.append(s('path', { d: step, class: 'best-line' }));
  if (points.length > 1) svg.append(s('path', { d: 'M' + points.map((point) => `${x(point.round).toFixed(1)},${y(point.geomean).toFixed(1)}`).join('L'), class: 'round-line' }));
  points.forEach((point) => {
    const hollow = Number.isFinite(point.correct) && point.correct < 1;
    svg.append(s('circle', { cx: x(point.round), cy: y(point.geomean), r: 5, class: 'round-dot', fill: hollow ? 'var(--surface)' : 'var(--series-1)',
      stroke: hollow ? 'var(--series-1)' : 'var(--surface)', 'stroke-width': hollow ? 1.8 : 1.5 }));
  });
  const last = points[points.length - 1];
  svg.append(s('text', { class: 'point-label', x: x(last.round), y: y(last.geomean) - 10, 'text-anchor': 'middle' }, shortText(last.geomean)));
  // Hover: the round nearest the pointer, a guide and its figures in the tip.
  const guide = s('line', { class: 'gridline', x1: 0, x2: 0, y1: top, y2: top + plotHeight, visibility: 'hidden' });
  svg.append(guide);
  const layer = s('rect', { x: left - 10, y: top, width: plotWidth + 20, height: plotHeight, fill: 'transparent' });
  svg.append(layer);
  let current = points.length - 1;
  const show = (position, event) => {
    current = Math.max(0, Math.min(points.length - 1, position));
    const point = points[current];
    guide.setAttribute('x1', x(point.round));
    guide.setAttribute('x2', x(point.round));
    guide.setAttribute('visibility', 'visible');
    showRowsTip(event, layer, `Round ${point.round}`, [
      { color: 'var(--series-1)', label: 'geometric mean', value: secondsText(point.geomean) },
      Number.isFinite(point.speedup) ? { label: 'speedup over the reference', value: `${point.speedup.toFixed(2)}×` } : null,
      Number.isFinite(point.correct) ? { label: 'runs correct', value: `${percentText(point.correct)}${Number.isFinite(point.runs) ? ` of ${point.runs}` : ''}` } : null,
      { color: 'var(--ink-2)', label: 'best so far', value: secondsText(point.best) },
    ].filter(Boolean));
  };
  const nearest = (event) => {
    const matrix = svg.getScreenCTM && svg.getScreenCTM();
    if (!matrix) return current;
    const at = new DOMPoint(event.clientX, event.clientY).matrixTransform(matrix.inverse()).x;
    let found = 0;
    points.forEach((point, position) => { if (Math.abs(x(point.round) - at) < Math.abs(x(points[found].round) - at)) found = position; });
    return found;
  };
  layer.addEventListener('pointermove', (event) => show(nearest(event), event));
  layer.addEventListener('pointerleave', () => { guide.setAttribute('visibility', 'hidden'); hideTip(); });
  svg.addEventListener('focus', () => show(current, null));
  svg.addEventListener('blur', () => { guide.setAttribute('visibility', 'hidden'); hideTip(); });
  svg.addEventListener('keydown', (event) => {
    const moves = { ArrowLeft: -1, ArrowRight: 1, Home: -points.length, End: points.length };
    if (!(event.key in moves)) return;
    event.preventDefault();
    show(current + moves[event.key], null);
  });
  return svg;
}

function trajectoryTable(points, references) {
  return h('div', { class: 'table-wrap', style: { maxHeight: '420px' } }, h('table', { class: 'dense' },
    h('thead', null, h('tr', null, h('th', null, 'Round'), h('th', { class: 'num' }, 'Geometric mean'), h('th', { class: 'num' }, 'Speedup'),
      h('th', { class: 'num' }, 'Correct'), h('th', { class: 'num' }, 'Best so far'))),
    h('tbody', null,
      points.map((point) => h('tr', null, h('td', null, `Round ${point.round}`), h('td', { class: 'num' }, secondsText(point.geomean)),
        h('td', { class: 'num' }, Number.isFinite(point.speedup) ? `${point.speedup.toFixed(2)}×` : '–'),
        h('td', { class: 'num' }, Number.isFinite(point.correct) ? percentText(point.correct) : '–'), h('td', { class: 'num' }, secondsText(point.best)))),
      references.map((item) => h('tr', { class: 'muted' }, h('td', null, `Pool: ${item.label}`), h('td', { class: 'num' }, secondsText(item.value)),
        h('td', { class: 'num' }, '–'), h('td', { class: 'num' }, '–'), h('td', { class: 'num' }, '–'))))));
}
