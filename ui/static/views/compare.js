// Compare: the running time of chosen programs on every instance, side by side (the Programs page's Compare view), and the
// trajectory of a search (the Rounds page). A program is a round of the selected run, or a pool program: round 1 of another
// run whose records the workflow names (pool.js finds them).
//
// Compare: one row per instance, slowest first by the reference (the pool's best time on it, else the best of every
// program); each chosen program a marker in its series colour and shape (kept while it stays chosen, never handed to
// another program); a hairline from the fastest to the slowest; a log axis; the geometric mean over the instances as the
// last row. A marker stands at the mean CPU time of the program's correct runs on the instance: the real runs, so the axis
// spans what ran and not the time limit, which a run that is not correct counts as in the score. A marker is hollow when
// some of its runs were not correct; with none correct it stands at the axis' slow end with an arrow. The geometric-mean row
// is the workflow's score (geomean_seconds, a run that is not correct counted at the time limit), clipped the same way.
// Hovering a row (or the arrow keys, with the plot focused) lists every chosen program on it; the Table button gives the
// numbers.
//
// Both charts switch their time axis between time (lower is faster) and its reciprocal, runs per second (higher is
// faster): the choice is remembered (mh-time-axis) and shared by the two.

import { h, s, replace, button, toast } from '../ui.js';
import { showRowsTip, hideTip } from '../charts.js';
import { secondsText, percentText } from '../figures.js';
import { openInstance } from './instance.js';

const MAX = 8;                       // the palette's categorical slots (--series-1 .. --series-8)
const SHAPES = ['circle', 'square', 'triangle', 'diamond', 'down', 'pentagon', 'hexagon', 'star'];
const color = (slot) => `var(--series-${slot + 1})`;

// ------------------------------------------------------------------ the axis: time or 1 / time
let axisMode = (() => { try { return localStorage.getItem('mh-time-axis') === 'rate' ? 'rate' : 'time'; } catch (error) { return 'time'; } })();
const rate = () => axisMode === 'rate';
const shown = (seconds) => (rate() ? 1 / seconds : seconds);     // a time as the axis shows it
const shortTime = (value) => (value < 0.001 ? `${+(value * 1e6).toPrecision(3)} µs` : value < 1 ? `${+(value * 1000).toPrecision(3)} ms` : `${+value.toPrecision(3)} s`);
const shortRate = (value) => (value >= 1000 ? `${+(value / 1000).toPrecision(3)}k/s` : `${+value.toPrecision(3)}/s`);
const axisText = (value) => (rate() ? shortRate(value) : shortTime(value));
// A time in a tip or a table: the time, and in the rate view its runs per second too.
const timeWords = (seconds) => (rate() ? `${shortRate(1 / seconds)} (${secondsText(seconds)})` : secondsText(seconds));

function axisSwitch(onChange) {
  const pick = (mode) => () => {
    axisMode = mode;
    try { localStorage.setItem('mh-time-axis', mode); } catch (error) { /* private mode: the choice lasts until reload */ }
    onChange();
  };
  return h('div', { class: 'view-switch', role: 'group', 'aria-label': 'Time axis' },
    button({ label: 'Time', small: true, pressed: !rate(), tip: 'The time axis in seconds: lower is faster.', onClick: pick('time') }),
    button({ label: '1 / time', small: true, pressed: rate(), tip: 'The reciprocal of the time, runs per second: higher is faster.', onClick: pick('rate') }));
}

// Log ticks over [low, high]: powers of ten, with 2 and 5 (or more) between them when the span is short.
function niceTicks(low, high) {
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
}

// ------------------------------------------------------------------ a program's figures from its run index
// /api/rounds' answer and a round's number -> { seconds: {instance: mean CPU time of its correct runs}, failed: {instance:
// runs not correct}, runs: {instance: runs}, scored: {instance: mean time as the workflow scores it}, geomean (the score),
// correct_rate, solved, problems }, or null when the round is not evaluated.
export function figuresOf(index, round) {
  const entry = ((index && index.rounds) || []).find((item) => item.round === round);
  const summary = entry ? Object.values(entry.summary || {})[0] : null;
  if (!summary || !summary.seconds_by_problem) return null;
  const failed = {};
  const runs = {};
  const times = {};
  for (const table of Object.values((index && index.tables) || {})) {
    for (const cells of Object.values((table && table.items) || {})) {
      const cell = cells && cells[String(round)];
      if (!cell || !cell.base) continue;
      runs[cell.base] = (runs[cell.base] || 0) + 1;
      if (cell.category === 'PASS' && Number.isFinite(cell.seconds)) (times[cell.base] = times[cell.base] || []).push(cell.seconds);
      else if (cell.category) failed[cell.base] = (failed[cell.base] || 0) + 1;
    }
  }
  const seconds = Object.fromEntries(Object.entries(times).map(([id, list]) => [id, list.reduce((a, b) => a + b, 0) / list.length]));
  return { seconds, failed, runs, scored: summary.seconds_by_problem, geomean: summary.geomean_seconds, correct_rate: summary.correct_rate,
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

// A small arrow beside a marker at the axis' slow end: its value lies beyond the axis (no correct run, or a score past it).
function beyond(slot, x, y, side) {
  const tip = side > 0 ? x + 12 : x - 12;
  const back = side > 0 ? x + 7 : x - 7;
  return s('path', { d: `M${back},${y - 4}L${tip},${y}L${back},${y + 4}Z`, fill: color(slot), class: 'mark' });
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

// ------------------------------------------------------------------ the Compare view
// programs: [{key, label, group ('pool' or 'round'), title, figures (figuresOf)}], in the order the chips list them.
export function compareView({ config, programs }) {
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
  const controls = h('div', { class: 'row' });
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
    replace(controls, axisSwitch(draw), toggle);
    const groups = [['pool', 'Pool'], ['round', 'Rounds']].map(([group, name]) => {
      const members = usable.filter((program) => program.group === group);
      if (!members.length) return null;
      return h('div', { class: 'compare-group' }, h('span', { class: 'label' }, name), members.map((program) => {
        const slot = chosen.get(program.key);
        const on = slot !== undefined;
        const full = !on && chosen.size >= MAX;
        return h('button', { type: 'button', class: 'pick', 'aria-pressed': String(on), 'aria-disabled': full ? 'true' : null,
          tip: `${on ? 'Hide' : 'Show'} ${program.title}${full ? ` (at most ${MAX} at once)` : ''}. Its score, the geometric-mean time: ${secondsText(program.figures.geomean)}; ${percentText(program.figures.correct_rate)} of runs correct.`,
          onclick: () => flip(program) },
        on ? swatch(slot) : h('span', { class: 'swatch', style: { background: 'var(--line-2)', borderRadius: '50%' } }),
        program.label, h('span', { class: 'figure' }, Number.isFinite(program.figures.geomean) ? axisText(shown(program.figures.geomean)) : '–'));
      }));
    });
    replace(picks, groups.filter(Boolean));
    const list = usable.filter((program) => chosen.has(program.key)).map((program) => ({ ...program, slot: chosen.get(program.key) }))
      .sort((a, b) => a.slot - b.slot);
    replace(body, !list.length ? h('p', { class: 'small muted' }, 'Choose programs above to compare them.')
      : asTable ? table(list, rowsOf(usable)) : plot(list, rowsOf(usable), config));
  };
  draw();
  return h('figure', { class: 'chart card stack' },
    h('div', { class: 'card-head' },
      h('div', { style: { flex: '1 1 480px', minWidth: '0' } }, h('h2', null, 'Running time per instance'),
        h('p', null, 'Each marker: the mean CPU time of the program\'s correct runs on the instance. Hollow: some of its runs were not correct; '
          + 'at the slow end with an arrow: none was. The last row is the score, the geometric mean over the instances (a run that is not correct counts at the time limit). '
          + 'Rows: slowest first, by the pool\'s best time. Hover a row for every chosen program on it; click it for the graph itself (its size, where it comes from).')),
      controls),
    picks, body);
}

// The instances, slowest first by the reference: the best pool program's time on each, else the best of all programs'
// (an instance no program solved first).
function rowsOf(programs) {
  const ids = [...new Set(programs.flatMap((program) => Object.keys(program.figures.runs)))];
  const pool = programs.filter((program) => program.group === 'pool');
  const reference = (id) => {
    const times = (pool.length ? pool : programs).map((program) => program.figures.seconds[id]).filter(Number.isFinite);
    return times.length ? Math.min(...times) : Infinity;
  };
  return ids.map((id) => ({ id, reference: reference(id) })).sort((a, b) => b.reference - a.reference || a.id.localeCompare(b.id));
}

function plot(list, rows, config) {
  const ids = rows.map((row) => row.id);
  const real = list.flatMap((program) => ids.map((id) => program.figures.seconds[id])).filter((value) => Number.isFinite(value) && value > 0);
  if (!real.length) return h('p', { class: 'small muted' }, 'No correct run of the chosen programs: nothing to place on a time axis.');
  // The axis spans the real runs (with a margin), not whole decades and not the time limit.
  const shownValues = real.map(shown);
  const low = Math.min(...shownValues) / 1.3;
  const high = Math.max(...shownValues) * 1.3;
  const width = 860;
  const left = 168;
  const right = 30;
  const top = 26;
  const rowHeight = 15;
  const gap = 18;            // between the instances and the geometric mean
  const plotWidth = width - left - right;
  const bottomRow = top + rows.length * rowHeight + gap;
  const height = bottomRow + rowHeight + 30;
  const x = (value) => left + ((Math.log10(value) - Math.log10(low)) / (Math.log10(high) - Math.log10(low))) * plotWidth;
  // The slow end: the right in the time view, the left in the rate view; a value beyond the axis stands there.
  const slowEnd = rate() ? left : left + plotWidth;
  const slowSide = rate() ? -1 : 1;
  const place = (seconds) => {
    const value = shown(seconds);
    if (value > high) return { at: left + plotWidth, out: true };
    if (value < low) return { at: left, out: true };
    return { at: x(value), out: false };
  };
  const svg = s('svg', { class: 'plot compare-plot', viewBox: `0 0 ${width} ${height}`, role: 'group', tabindex: '0',
    'aria-label': `${rate() ? 'Runs per second' : 'Running time'} of ${list.length} programs on ${rows.length} instances; the arrow keys move from row to row.` });

  niceTicks(low, high).filter((value) => Math.abs(Math.log10(value) - Math.round(Math.log10(value))) < 1e-9 || Math.log10(high / low) <= 2.5).forEach((value) => {
    const at = x(value);
    svg.append(s('line', { class: 'gridline', x1: at, x2: at, y1: top - 4, y2: bottomRow + rowHeight }));
    svg.append(s('text', { class: 'axis-text', x: at, y: top - 10, 'text-anchor': 'middle' }, axisText(value)));
    svg.append(s('text', { class: 'axis-text', x: at, y: bottomRow + rowHeight + 18, 'text-anchor': 'middle' }, axisText(value)));
  });
  svg.append(s('text', { class: 'axis-text', x: rate() ? left + plotWidth : left, y: bottomRow + rowHeight + 30, 'text-anchor': rate() ? 'end' : 'start' },
    rate() ? 'runs per second: faster →' : '← faster: CPU time per run'));
  svg.append(s('line', { class: 'baseline', x1: 8, x2: width - right, y1: bottomRow - gap / 2, y2: bottomRow - gap / 2 }));

  const bands = [];
  const drawRow = (y, label, secondsOf, hollowOf, total) => {
    const band = s('rect', { class: 'row-band', x: 0, y: y - rowHeight / 2, width, height: rowHeight });
    svg.append(band);
    svg.append(s('text', { class: total ? 'row-label total' : 'row-label', x: left - 10, y: y + 4, 'text-anchor': 'end' }, label));
    const placed = list.map((program) => {
      const seconds = secondsOf(program);
      return Number.isFinite(seconds) && seconds > 0 ? { program, ...place(seconds) } : { program, at: slowEnd, out: true, none: true };
    });
    const inside = placed.filter((item) => !item.out).map((item) => item.at);
    const ends = placed.map((item) => item.at);
    if (ends.length > 1 && (inside.length > 1 || ends.some((at) => at !== ends[0]))) {
      svg.append(s('line', { class: 'connector', x1: Math.min(...ends), x2: Math.max(...ends), y1: y, y2: y }));
    }
    placed.forEach((item) => {
      svg.append(marker(item.program.slot, item.at, y, total ? 6 : 4.3, item.none || hollowOf(item.program)));
      if (item.out) svg.append(beyond(item.program.slot, item.at, y, item.at >= left + plotWidth ? 1 : -1));
    });
    return band;
  };

  rows.forEach((row, position) => {
    const y = top + position * rowHeight + rowHeight / 2;
    const band = drawRow(y, row.id, (program) => program.figures.seconds[row.id], (program) => (program.figures.failed[row.id] || 0) > 0, false);
    band.classList.add('instance');
    bands.push({ band, id: row.id, title: row.id, lines: () => tipLines(list, (program) => program.figures.seconds[row.id], (program) => {
      const failed = program.figures.failed[row.id] || 0;
      const runs = program.figures.runs[row.id] || 0;
      if (!runs) return 'not run';
      if (failed === runs) return `no correct run of ${runs} (each counted at the time limit)`;
      return failed ? `${failed} of ${runs} runs not correct (counted at the time limit)` : '';
    }) });
  });
  const totalY = bottomRow + rowHeight / 2;
  const totalBand = drawRow(totalY, 'Geometric mean', (program) => program.figures.geomean, () => false, true);
  bands.push({ band: totalBand, title: `The score: the geometric mean over the ${ids.length} instances`, lines: () => tipLines(list, (program) => program.figures.geomean, (program) => {
    const figures = program.figures;
    return Number.isFinite(figures.correct_rate) && figures.correct_rate < 1 ? `${percentText(figures.correct_rate)} of runs correct` : '';
  }) });

  // Hover or the arrow keys: the row's every program in the tip, the fastest first.
  let current = bands.length - 1;
  const show = (index, event) => {
    current = Math.max(0, Math.min(bands.length - 1, index));
    bands.forEach((item, position) => item.band.classList.toggle('active', position === current));
    showRowsTip(event, bands[current].band, bands[current].title, bands[current].lines());
  };
  // A click (or Enter on the focused row) opens the instance: its card, with the chosen programs' times on it.
  const open = (item) => {
    if (!item.id) return;
    hideTip();
    const failedWords = (program) => {
      const failed = program.figures.failed[item.id] || 0;
      const runs = program.figures.runs[item.id] || 0;
      return !runs ? 'not run' : failed === runs ? `no correct run of ${runs}` : failed ? `${failed} of ${runs} runs not correct` : '';
    };
    const times = list.map((program) => ({ label: program.label, color: color(program.slot), seconds: program.figures.seconds[item.id], note: failedWords(program) }))
      .sort((a, b) => (Number.isFinite(a.seconds) ? a.seconds : Infinity) - (Number.isFinite(b.seconds) ? b.seconds : Infinity));
    openInstance(item.id, { config, times });
  };
  bands.forEach((item, position) => {
    item.band.addEventListener('pointermove', (event) => show(position, event));
    item.band.addEventListener('pointerleave', hideTip);
    item.band.addEventListener('click', () => open(item));
  });
  svg.addEventListener('focus', () => show(current, null));
  svg.addEventListener('blur', hideTip);
  svg.addEventListener('keydown', (event) => {
    if (event.key === 'Enter') { event.preventDefault(); open(bands[current]); return; }
    const moves = { ArrowUp: -1, ArrowDown: 1, Home: -bands.length, End: bands.length };
    if (!(event.key in moves)) return;
    event.preventDefault();
    show(current + moves[event.key], null);
  });
  return svg;
}

// The tip's lines for one row: every chosen program with its time, the fastest first and marked (times as ratios to it);
// a program without a time last; `note` adds a remark.
function tipLines(list, secondsOf, note) {
  const timed = list.map((program) => ({ program, seconds: secondsOf(program) })).filter((item) => Number.isFinite(item.seconds))
    .sort((a, b) => a.seconds - b.seconds);
  const best = timed.length ? timed[0].seconds : NaN;
  const lines = timed.map((item, position) => {
    const remark = note(item.program);
    const ratio = position > 0 && best > 0 ? ` · ${(item.seconds / best).toFixed(2)}× slower` : timed.length > 1 ? ' · fastest' : '';
    return { color: color(item.program.slot), label: item.program.label + (remark ? ` (${remark})` : ''), value: timeWords(item.seconds) + ratio,
      className: position === 0 && timed.length > 1 ? 'best' : null };
  });
  for (const program of list) {
    if (!timed.some((item) => item.program === program)) lines.push({ color: color(program.slot), label: program.label, value: note(program) || 'no time' });
  }
  return lines;
}

function table(list, rows) {
  const ids = rows.map((row) => row.id);
  const cell = (value, best, failed, runs) => h('td', { class: 'num', style: value === best && list.length > 1 ? { fontWeight: '600' } : null },
    Number.isFinite(value) ? timeWords(value) + (failed ? ` (${failed}/${runs} not correct)` : '') : runs ? `no correct run (${runs})` : '–');
  const line = (label, secondsOf, failedOf, runsOf) => {
    const best = Math.min(...list.map(secondsOf).filter(Number.isFinite));
    return h('tr', null, h('td', { class: 'mono small' }, label), list.map((program) => cell(secondsOf(program), best, failedOf(program), runsOf(program))));
  };
  return h('div', { class: 'stack' },
    h('div', { class: 'table-wrap', style: { maxHeight: '560px' } }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Instance'), list.map((program) => h('th', { class: 'num' }, h('span', { class: 'row', style: { justifyContent: 'flex-end', gap: '6px' } }, swatch(program.slot), program.label))))),
      h('tbody', null,
        rows.map((row) => line(row.id, (program) => program.figures.seconds[row.id], (program) => program.figures.failed[row.id] || 0, (program) => program.figures.runs[row.id] || 0)),
        line('Geometric mean (score)', (program) => program.figures.geomean, () => 0, () => 0)))),
    h('p', { class: 'tiny muted' }, 'The mean CPU time of each program\'s correct runs on the instance; bold: the fastest of the chosen programs on the row. '
      + 'The last row is the score: the geometric mean over the instances, a run that is not correct counted at the time limit.'));
}

// ------------------------------------------------------------------ the trajectory (the Rounds page)
// The search's score round by round, on a log axis (time, or runs per second): the round's program as a line with a marker
// per evaluated round (hollow: a round with runs that were not correct, counted at the time limit), the best so far as a
// step, and the pool programs as horizontal references labelled at the right, with the best pool program on each instance
// ("pool best"). The round axis runs to the planned number of rounds, so the progress shows. Hover (or the arrow keys, with
// the plot focused) gives a round's figures; the Table button the same numbers.
export function trajectoryView({ index, pool = [], planned = 0 }) {
  const points = ((index && index.rounds) || []).map((entry) => {
    const summary = Object.values(entry.summary || {})[0] || null;
    return summary && Number.isFinite(summary.geomean_seconds) ? { round: entry.round, geomean: summary.geomean_seconds, speedup: summary.speedup,
      correct: summary.correct_rate, runs: summary.runs } : null;
  }).filter(Boolean).sort((a, b) => a.round - b.round);
  if (!points.length) return null;
  let best = Infinity;
  points.forEach((point) => { best = Math.min(best, point.geomean); point.best = best; });
  // The references: each pool program's score, and that of the best pool program on each instance (its scored times).
  const members = pool.map((member) => ({ member, figures: figuresOf(member.index, member.entry.round) })).filter((item) => item.figures);
  const references = members.map((item) => ({ label: item.member.label, value: item.figures.geomean })).filter((item) => Number.isFinite(item.value));
  if (members.length > 1) {
    const ids = [...new Set(members.flatMap((item) => Object.keys(item.figures.scored)))];
    const mins = ids.map((id) => Math.min(...members.map((item) => item.figures.scored[id]).filter(Number.isFinite))).filter((value) => Number.isFinite(value) && value > 0);
    if (mins.length) references.push({ label: 'pool best', value: Math.exp(mins.reduce((sum, value) => sum + Math.log(value), 0) / mins.length), best: true });
  }
  let asTable = false;
  const body = h('div');
  const controls = h('div', { class: 'row' });
  const head = h('p');
  const toggle = button({ label: 'Table', icon: 'table', small: true, kind: 'ghost', tip: 'Switch between the chart and a table of the same numbers.',
    onClick: () => { asTable = !asTable; draw(); } });
  const last = points[points.length - 1];
  const draw = () => {
    toggle.setAttribute('aria-pressed', String(asTable));
    replace(controls, axisSwitch(draw), toggle);
    replace(head, `The score round by round: the geometric mean of the CPU time over the instances (log scale; ${rate() ? 'shown as runs per second: higher is faster' : 'lower is faster'}). `
      + `Round ${last.round}: ${timeWords(last.geomean)}${Number.isFinite(last.speedup) ? `, ${last.speedup.toFixed(2)}× the reference` : ''}; best so far ${timeWords(last.best)}. `
      + 'A hollow marker: a round with runs that were not correct, counted at the time limit.');
    replace(body, asTable ? trajectoryTable(points, references) : [
      h('div', { class: 'chart-legend' },
        h('span', null, h('i', { class: 'swatch', style: { background: 'var(--series-1)', borderRadius: '50%' } }), 'the round\'s program'),
        h('span', null, h('i', { class: 'swatch', style: { background: 'var(--ink-2)', height: '2px' } }), 'best so far'),
        references.length ? h('span', null, h('i', { class: 'swatch', style: { background: 'var(--muted)', height: '1px' } }), 'pool programs (reference)') : null),
      // The round axis runs to the planned rounds while they are near what ran (a search of 10 rounds shows its progress),
      // else to the last evaluated round (a search planned for 200 rounds that ran 12).
      trajectoryPlot(points, references, planned && planned >= last.round && planned <= Math.max(20, 1.5 * last.round) ? planned : last.round),
    ]);
  };
  draw();
  return h('figure', { class: 'chart card stack' },
    h('div', { class: 'card-head' }, h('div', { style: { flex: '1 1 480px', minWidth: '0' } }, h('h2', null, 'Trajectory'), head), controls),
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
  const values = [...points.map((point) => shown(point.geomean)), ...references.map((item) => shown(item.value))];
  const low = Math.min(...values) / 1.25;
  const high = Math.max(...values) * 1.25;
  const x = (round) => (rounds <= 1 ? left + plotWidth / 2 : left + ((round - 1) / (rounds - 1)) * plotWidth);
  const y = (seconds) => top + plotHeight - ((Math.log10(shown(seconds)) - Math.log10(low)) / (Math.log10(high) - Math.log10(low))) * plotHeight;
  const svg = s('svg', { class: 'plot trajectory-plot', viewBox: `0 0 ${width} ${height}`, role: 'group', tabindex: '0',
    'aria-label': `The score over ${points.length} evaluated rounds, ${rate() ? 'in runs per second' : 'in seconds'}; the arrow keys move from round to round.` });
  niceTicks(low, high).forEach((value) => {
    const at = top + plotHeight - ((Math.log10(value) - Math.log10(low)) / (Math.log10(high) - Math.log10(low))) * plotHeight;
    svg.append(s('line', { class: 'gridline', x1: left, x2: left + plotWidth, y1: at, y2: at }));
    svg.append(s('text', { class: 'axis-text', x: left - 8, y: at + 4, 'text-anchor': 'end' }, axisText(value)));
  });
  // At most about a dozen round labels: every 1, 2, 5, 10, ... rounds.
  const every = [1, 2, 5, 10, 20, 25, 50, 100, 200, 500].find((step) => rounds / step <= 12) || 1000;
  for (let round = 1; round <= rounds; round += 1) {
    if (round !== 1 && round % every) continue;
    svg.append(s('text', { class: 'axis-text', x: x(round), y: height - 12, 'text-anchor': 'middle' }, String(round)));
  }
  svg.append(s('text', { class: 'axis-text', x: left + plotWidth / 2, y: height - 0.5, 'text-anchor': 'middle' }, 'round'));
  svg.append(s('line', { class: 'baseline', x1: left, x2: left + plotWidth, y1: top + plotHeight, y2: top + plotHeight }));
  // The references, labelled at the right; labels closer than 13 units are moved apart, keeping their order.
  const placed = references.map((item) => ({ ...item, at: y(item.value) })).sort((a, b) => a.at - b.at);
  placed.forEach((item, position) => { item.labelAt = position ? Math.max(item.at, placed[position - 1].labelAt + 13) : item.at; });
  const overflow = placed.length ? placed[placed.length - 1].labelAt - (top + plotHeight) : 0;
  if (overflow > 0) placed.forEach((item) => { item.labelAt -= overflow; });
  placed.forEach((item) => {
    svg.append(s('line', { class: item.best ? 'ref-line best' : 'ref-line', x1: left, x2: left + plotWidth, y1: item.at, y2: item.at }));
    svg.append(s('text', { class: item.best ? 'ref-label best' : 'ref-label', x: left + plotWidth + 8, y: item.labelAt + 4 }, `${item.label} ${axisText(shown(item.value))}`));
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
  svg.append(s('text', { class: 'point-label', x: x(last.round), y: y(last.geomean) + (rate() ? -10 : -10), 'text-anchor': 'middle' }, axisText(shown(last.geomean))));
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
      { color: 'var(--series-1)', label: 'score (geometric mean)', value: timeWords(point.geomean) },
      Number.isFinite(point.speedup) ? { label: 'speedup over the reference', value: `${point.speedup.toFixed(2)}×` } : null,
      Number.isFinite(point.correct) ? { label: 'runs correct', value: `${percentText(point.correct)}${Number.isFinite(point.runs) ? ` of ${point.runs}` : ''}` } : null,
      { color: 'var(--ink-2)', label: 'best so far', value: timeWords(point.best) },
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
    h('thead', null, h('tr', null, h('th', null, 'Round'), h('th', { class: 'num' }, 'Score (geometric mean)'), h('th', { class: 'num' }, 'Speedup'),
      h('th', { class: 'num' }, 'Correct'), h('th', { class: 'num' }, 'Best so far'))),
    h('tbody', null,
      points.map((point) => h('tr', null, h('td', null, `Round ${point.round}`), h('td', { class: 'num' }, timeWords(point.geomean)),
        h('td', { class: 'num' }, Number.isFinite(point.speedup) ? `${point.speedup.toFixed(2)}×` : '–'),
        h('td', { class: 'num' }, Number.isFinite(point.correct) ? percentText(point.correct) : '–'), h('td', { class: 'num' }, timeWords(point.best)))),
      references.map((item) => h('tr', { class: 'muted' }, h('td', null, `Pool: ${item.label}`), h('td', { class: 'num' }, timeWords(item.value)),
        h('td', { class: 'num' }, '–'), h('td', { class: 'num' }, '–'), h('td', { class: 'num' }, '–'))))));
}
