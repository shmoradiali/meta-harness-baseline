// Running time: where a round's program spent its time (/api/round/time, scan.round_time). By instance: each one's time as
// scored (the geometric mean of its k runs, a run that is not correct counting at the time limit), its CPU and wall-clock
// time, its speedup, its share of the round's time and the function with the most self time in its profile. By function:
// over the instances' profiles (one profiled run of each, not the timed runs), each function's mean share of the samples,
// every instance weighing the same as in the geometric mean. The Rounds page opens it in a drawer from a round's head; the
// Programs page shows it in its Time tab.

import { get } from '../api.js';
import { h, button, note, replace, fmt, plural, openDialog, spinner } from '../ui.js';
import { configPath } from '../store.js';
import { openEvaluation, verdict } from './drawers.js';
import { percentText, secondsText, speedupText } from '../figures.js';

const known = (value) => typeof value === 'number' && Number.isFinite(value);

// A share (0 to 1) as its percentage beside a bar of that length.
function shareCell(value, tip) {
  if (!known(value)) return h('td', { class: 'num muted' }, '-');
  return h('td', { class: 'num', tip },
    h('span', { class: 'share' }, h('span', { class: 'share-bar', style: { width: `${Math.max(1, Math.round(100 * value))}%` } }), h('span', null, percentText(value))));
}

// The categories of an instance's runs: "2/2 ✓", or the glyph of each other category with its count.
function runsCell(entry) {
  const others = Object.entries(entry.categories || {}).filter(([category]) => category !== 'PASS');
  return h('td', { class: 'num', tip: Object.entries(entry.categories || {}).map(([category, count]) => `${count} ${verdict({ state: 'scored', category }).label}`).join(', ') },
    `${entry.correct}/${entry.runs} ✓`, others.map(([category, count]) => h('span', { class: 'muted' }, ` · ${count} ${category}`)));
}

function byInstance(data, close) {
  const rows = [...(data.instances || [])].sort((a, b) => (b.seconds || 0) - (a.seconds || 0));
  return h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
    h('thead', null, h('tr', null,
      h('th', null, 'Instance'), h('th', { class: 'num' }, 'Correct'),
      h('th', { class: 'num', tip: 'The geometric mean of its runs\' times as scored: the CPU time of a correct run, the time limit for any other.' }, 'Time'),
      h('th', { class: 'num', tip: 'The mean CPU time (user and system, all its processes) of its runs.' }, 'CPU'),
      h('th', { class: 'num', tip: 'The mean wall-clock time of its runs.' }, 'Wall'),
      h('th', { class: 'num', tip: 'The geometric mean of its runs\' speedups over round 1\'s mean time on it.' }, 'Speedup'),
      h('th', { class: 'num', tip: 'Its time over the sum of every instance\'s time in this round.' }, 'Share'),
      h('th', { class: 'num' }, 'Memory'),
      h('th', { tip: 'The function with the most self time in its profiled run, with its share of the samples.' }, 'Most self time'))),
    h('tbody', null, rows.map((entry) => {
      const top = entry.profile && entry.profile.top && entry.profile.top[0];
      return h('tr', null,
        h('td', null, button({ label: entry.problem, kind: 'link', small: true, tip: `Open ${entry.problem}'s run: its result, its profile and its output.`,
          onClick: () => { if (close) close(); openEvaluation(entry.folder, { tab: entry.profile ? 'profile' : 'result' }); } })),
        runsCell(entry),
        h('td', { class: 'num' }, secondsText(entry.seconds)),
        h('td', { class: 'num' }, secondsText(entry.cpu_seconds)),
        h('td', { class: 'num' }, secondsText(entry.wall_seconds)),
        h('td', { class: 'num' }, known(entry.speedup) ? speedupText(entry.speedup) : '-'),
        shareCell(entry.share),
        h('td', { class: 'num' }, known(entry.max_rss_mb) ? fmt.mb(entry.max_rss_mb) : '-'),
        h('td', { class: 'mono small' }, top ? `${top.function} (${percentText(top.share)})` : h('span', { class: 'muted' }, 'not profiled')));
    }))));
}

function byFunction(data) {
  const rows = data.functions || [];
  if (!rows.length) return note('info', 'No profile of this round could be read: the workflow profiles one more run of each instance once its timed run ended normally.');
  return h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
    h('thead', null, h('tr', null,
      h('th', null, 'Function'),
      h('th', { class: 'num', tip: 'Self time: the samples in the function itself, as a share of each profile, averaged over the profiled instances.' }, 'Self'),
      h('th', { class: 'num', tip: 'Total time: the samples with the function anywhere on the stack (it and everything it called), averaged the same way.' }, 'Total'),
      h('th', { class: 'num', tip: 'Its self time in the profiled runs, added up.' }, 'Self time'),
      h('th', { class: 'num', tip: 'In how many of the profiled instances it has self time, and in how many it has the most.' }, 'Instances'),
      h('th', null, 'Where'))),
    h('tbody', null, rows.map((row) => h('tr', null,
      h('td', { class: 'mono small' }, row.function),
      shareCell(row.self),
      h('td', { class: 'num' }, percentText(row.total)),
      h('td', { class: 'num' }, secondsText(row.seconds)),
      h('td', { class: 'num' }, `${row.instances}/${data.profiled}`, row.top ? h('span', { class: 'muted' }, ` · top in ${row.top}`) : null),
      h('td', { class: 'mono small' }, row.where && row.where !== '??:?' ? row.where : h('span', { class: 'muted' }, 'outside the program')))))));
}

// The breakdown itself; `close` closes the drawer it is in (before a row opens another one).
export function timePanel(data, close = null) {
  const tool = (data.functions || []).length ? ' (one profiled run of each instance, sampled by the CPU profiler)' : '';
  return h('div', { class: 'stack' },
    h('p', { class: 'small muted' }, `${plural((data.instances || []).length, 'instance')}, ${plural(data.runs || 0, 'run')}, ${data.profiled} profiled. `,
      known(data.seconds) ? `The instances' times add up to ${secondsText(data.seconds)}.` : ''),
    h('section', { class: 'stack' }, h('h3', null, 'By instance'),
      h('p', { class: 'small muted' }, 'Slowest first. The round\'s score is the geometric mean of these times, so every instance counts the same, whatever its share.'),
      byInstance(data, close)),
    h('section', { class: 'stack' }, h('h3', null, 'By function'),
      h('p', { class: 'small muted' }, `Where the CPU time went over all instances${tool}: each function's share of a profile, averaged over the instances.`),
      byFunction(data)));
}

// Draws round `round`'s breakdown into `container` (a spinner while it loads, a note when there is none). `config`: the
// workflow file of another run (the Programs page's pool programs: round 1 of a run of their own), else the selected one.
export async function renderTime(container, round, close = null, config = null) {
  replace(container, spinner('Reading the round\'s runs and profiles…'));
  try {
    const data = await get('/api/round/time', { config: config || configPath(), round });
    replace(container, timePanel(data, close));
  } catch (error) {
    replace(container, note('info', error.message || String(error)));
  }
}

// Round `round`'s running time in a drawer.
export function openRoundTime(round) {
  const body = h('div');
  const opened = openDialog({ title: `Round ${round}: running time`, drawer: true, body,
    subtitle: 'Where the round\'s program spent its time: by instance, and by function over the instances\' profiles.' });
  renderTime(body, round, () => opened.close(null));
  return opened.closed;
}
