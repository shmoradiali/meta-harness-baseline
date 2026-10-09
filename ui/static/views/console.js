// The console of the Overview: what run.py printed. The newest job of the selected workflow file is followed; the reader
// can pick another one. The output is appended to the same <pre>, so a reader who scrolled up stays where they are.

import { get } from '../api.js';
import { h, badge, replace, fmt, plural } from '../ui.js';
import { configPath, pausingOf, elapsedSince, researchJob } from '../store.js';

const KEPT = 200000;   // characters of a long log that are kept
const LISTED = 25;     // jobs the picker offers

// One page's console: { element, load(), reset(), stop() }. load() reads the jobs and the new part of the log.
export function createConsole() {
  const element = h('div', { class: 'stack' });
  let alive = true;
  let jobs = [];
  let chosen = null;      // the job whose output is shown
  let follow = true;      // the newest job is followed until the reader picks another
  let offset = 0;         // how much of its log was read
  let text = '';
  let busy = false;       // one request at a time: its text is appended to what is shown
  let again = false;
  let view = null;        // { picker, status, warned, command, pre, shown }, once there is a job to show
  let empty = false;      // the "nothing started" message is on screen
  const signatures = {};

  const changed = (key, value) => {
    const found = JSON.stringify(value);
    if (signatures[key] === found) return false;
    signatures[key] = found;
    return true;
  };

  function restart(id) {
    chosen = id;
    offset = 0;
    text = '';
  }

  // Draws the job, and adds the new text to the <pre> (or writes all of it when `added` is null).
  function draw(job, added) {
    if (!view) {
      view = { picker: h('div'), status: h('div', { class: 'row' }), warned: h('span'), command: h('span', { class: 'tiny muted mono truncate', style: { maxWidth: '50%' } }),
        pre: h('pre', { class: 'console', tabindex: '0', 'aria-label': 'Console output' }), shown: null };
      signatures.jobs = signatures.status = signatures.warned = null;
      empty = false;
      replace(element, h('div', { class: 'spread' }, h('div', { class: 'row' }, view.picker, view.status, view.warned), view.command), view.pre);
    }
    if (changed('jobs', [jobs.slice(0, LISTED).map((item) => [item.id, item.title, item.started_at]), chosen])) {
      replace(view.picker, h('select', { 'aria-label': 'Which job to show', style: { width: 'auto', maxWidth: '100%' },
        tip: 'Choose which started job to show the console output of.',
        onchange: (event) => { restart(event.target.value); follow = false; load(); } },
      jobs.slice(0, LISTED).map((item) => h('option', { value: item.id, selected: item.id === chosen }, `${fmt.time(item.started_at)}  ${item.title}`))));
    }
    const asked = pausingOf(job);
    const pausing = asked ? (asked.forced ? 'force-stopping' : asked.late ? 'still pausing' : 'pausing') : '';
    // A search that was asked to stop and saved everything exits with code 0: that is a pause, not a kill. One that paused by
    // itself (Pause after round, a usage limit, a step that cannot run) is "paused" too: its last words said so.
    const paused = job.status === 'stopped' && job.stop_requested && job.exit_code === 0;
    const status = { running: ['accent live', 'running'], stopping: ['warn', pausing || 'stopping'], finished: ['good', 'finished'], failed: ['bad', `failed (exit ${job.exit_code})`],
      paused: ['warn', 'paused'], stopped: ['warn', paused ? 'paused' : 'stopped'], lost: ['warn', 'status unknown'], ended: ['', 'ended'] }[job.status] || ['', job.status];
    if (changed('status', [job.id, job.status, job.exit_code, pausing, paused])) replace(view.status, badge(status[1], status[0]), h('span', { class: 'tiny muted' }));
    view.status.lastChild.textContent = job.ended_at ? fmt.seconds(job.ended_at - job.started_at) : elapsedSince(job.started_at);
    view.command.textContent = job.command_line;
    const pre = view.pre;
    const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
    // run.py prints each warning as a line that starts with "Warning:": they are counted next to the job's status.
    const warned = text.split('\n').filter((line) => line.startsWith('Warning:')).length;
    if (changed('warned', [job.id, warned])) replace(view.warned, warned ? badge(plural(warned, 'warning'), 'warn') : null);
    if (added === null) pre.textContent = text || '(no output yet)';
    else if (added) pre.append(added);
    if (atEnd || view.shown !== job.id) pre.scrollTop = pre.scrollHeight;
    view.shown = job.id;
  }

  async function read() {
    let found;
    try {
      found = (await get('/api/jobs')).jobs;
    } catch (error) { return; }
    if (!alive) return;  // The page was left while the request was on its way.
    // The jobs of this workflow file, and the research job that works on its papers even when another workflow file started it.
    const research = researchJob();
    jobs = found.filter((job) => !job.config || job.config === configPath() || ['tests', 'ui-tests', 'setup'].includes(job.kind) || (research && job.id === research.id));
    const latest = jobs[0];
    if (!latest) {
      if (!empty) replace(element, h('p', { class: 'small muted' }, 'Nothing has been started from this page yet. Output of Check setup, of the search and of the research appears here.'));
      empty = true;
      view = null;
      return;
    }
    if (!chosen || !jobs.some((job) => job.id === chosen) || (latest.status === 'running' && chosen !== latest.id && follow)) restart(latest.id);
    const wanted = chosen;
    const from = offset;
    let log;
    try {
      log = await get('/api/job/log', { id: wanted, offset: from });
    } catch (error) { return; }
    if (!alive || chosen !== wanted || offset !== from) return;  // Left, or another job was chosen meanwhile.
    if (log.offset < from) {  // The log is shorter than what was read: start over from its beginning.
      restart(wanted);
      again = true;
      return;
    }
    const whole = !view || view.shown !== wanted || !text || text.length + log.text.length > KEPT;
    text = (text + log.text).slice(-KEPT);
    offset = log.offset;
    draw(jobs.find((item) => item.id === wanted), whole ? null : log.text);
  }

  async function load() {
    if (!alive) return;
    if (busy) { again = true; return; }
    busy = true;
    try {
      await read();
    } finally {
      busy = false;
    }
    if (again) {
      again = false;
      load();
    }
  }

  // Another workflow file: forget the job on screen.
  function reset() {
    restart(null);
    follow = true;
    view = null;
    empty = false;
    replace(element);
  }

  return { element, load, reset, stop: () => { alive = false; } };
}
