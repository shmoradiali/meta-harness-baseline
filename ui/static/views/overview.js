// Overview: what the run is aiming for, where it is right now, and what it has done.

import { get } from '../api.js';
import { h, button, action, badge, note, replace, fmt, emptyState, preserve } from '../ui.js';
import {
  store, startSearch, stopSearch, runCheck, runDemo, isLive, searchJob, effectiveSettings, routeOf, standIn,
  navigate, configPath, fileFact, BETWEEN_ROUNDS,
} from '../store.js';
import { workflowFigure } from '../diagram.js';
import { openEvaluation, openCall, verdict, glyph, legend, modelCalls } from './drawers.js';

let parts = null;
let selected = null;      // round the user is looking at; null follows the run
let signatures = {};
let consoleJob = null;
let consoleOffset = 0;
let consoleText = '';
let consoleBusy = false;  // one console request at a time: its text is appended to what is shown
let consoleAgain = false;
let jobs = [];
let spend = null;
let spendAt = 0;
let spendRequest = 0;
let wasLive = false;

function changed(key, value) {
  const text = JSON.stringify(value);
  if (signatures[key] === text) return false;
  signatures[key] = text;
  return true;
}

function elapsed(since) {
  const now = store.run ? store.run.now : Date.now() / 1000;
  return since ? fmt.seconds(Math.max(0, now - since)) : '';
}

const count = (number, word) => `${number} ${word}${number === 1 ? '' : word.endsWith('s') ? 'es' : 's'}`;
const known = (value) => value !== null && value !== undefined && value !== '' && Number.isFinite(Number(value));
const folderName = (path) => String(path || '').split(/[\\/]/).filter(Boolean).pop() || '';

// The sections of this page are redrawn while a search runs. A stable name on a control lets
// ui.preserve() give the keyboard focus back to its replacement.
function named(name, element) {
  (element.matches('button') ? element : element.querySelector('button')).dataset.focus = name;
  return element;
}

// How many harness folders the memory folder holds right now, from any run; null while that is not known.
function inMemory() {
  const data = store.run;
  return data && typeof data.memory_harnesses === 'number' ? data.memory_harnesses : null;
}

// The pause the run is in (paused.json: {after_round, next_round, at}) while no search works on it; null otherwise.
function pausedAt(run, live) {
  return !live && run && run.exists && run.paused && run.current && run.current.stage !== 'done' ? run.paused : null;
}

// How many rounds the selected workflow file asks for (run.py's reading of it), which a Continue runs to; 0 unknown.
function plannedRounds() {
  const plan = store.plan;
  return plan && plan.ok && plan.config && plan.config.search ? Number(plan.config.search.iterations) || 0 : 0;
}

// False when the run's record names a harness whose folder in memory is gone or now belongs to another run.
function stillThere(run, harness) {
  const entry = run.rounds.find((item) => item.harness === harness);
  return !(entry && entry.missing);
}

// ------------------------------------------------------------------ the workflow's settings, in words
// The students a harness may call, default first: target, and target2 unless it is switched off (no
// section, or model ''). `values` is run.py's configuration or the Settings form.
function studentsOf(values) {
  const found = [];
  for (const role of ['target', 'target2']) {
    const entry = values[role];
    if (!entry || typeof entry !== 'object' || entry.enabled === false) continue;
    if (role === 'target2' && !String(entry.model || '').trim()) continue;
    found.push({ role, ...entry, backend: entry.backend || (role === 'target2' ? 'claude' : 'codex') });
  }
  return found;
}

function studentRoute(student, values) {
  if (student.role === 'target') return routeOf('target', values);
  if (standIn(student.role)) return 'local stand-in, no provider';
  return student.backend === 'codex' ? 'Codex CLI to OpenAI' : 'Claude Code to Anthropic';
}

function studentLine(student, values) {
  const tools = student.tools === false ? 'no tools'
    : student.backend === 'claude' ? (student.shell ? 'file tools and a shell' : 'file tools') : 'file and shell tools';
  const prices = known(student.price_input) && known(student.price_output)
    ? `; $${Number(student.price_input)} in, $${Number(student.price_output)} out per 1M tokens` : '';
  return `${student.model}: ${studentRoute(student, values)}, ${tools}${student.web_search === 'disabled' ? '' : ', web search'}${prices}`;
}

// The proposer's model and effort, with the ultracode switch of a Claude Code proposer.
const proposerLabel = (proposer) => `${proposer.model || 'not set'} · ${proposer.effort || ''}`
  + (proposer.backend === 'claude' && proposer.ultracode === true ? ' · ultracode' : '');

const percent = (value) => (known(value) ? `${Math.round(Number(value) * 100)}%` : '10%');

// The selection rule as run.select applies it, with this workflow's margins and cost scope.
function selectionText(search) {
  const scope = search.cost_scope === 'all' ? 'on all problems' : 'on the problems each solved';
  const reuse = search.reevaluate_incumbent === true || search.reevaluate_incumbent === 'true'
    ? 'The incumbent is evaluated again on the same problems every round.'
    : 'The incumbent\'s earlier evaluations of the same problems are reused.';
  return `With equally many solved (more than zero): lower cost ${scope} by more than ${percent(search.cost_margin)} wins; `
    + `with cost within that margin, lower time by more than ${percent(search.time_margin)}. Otherwise the incumbent stays. ${reuse}`;
}

function sampleText(benchmark) {
  const size = Number(benchmark.batch_size) || 0;
  return size ? `a fresh random sample of ${size} each round` : 'the whole set each round';
}

// ------------------------------------------------------------------ goal
function goalCard() {
  const { values, saved } = effectiveSettings();
  if (!values) return note('info', 'Select a workflow file to see what a run would do.');
  const plan = store.plan;
  const run = store.run && store.run.run;
  const benchmark = values.benchmark || {};
  const search = values.search || {};
  const limits = values.limits || {};
  const proposer = values.proposer || {};
  const judge = values.judge || {};
  const students = studentsOf(values);
  const problems = plan && plan.problems ? plan.problems.count : null;
  const rounds = Number(search.iterations) || 0;
  const held = inMemory();
  const seed = search.seed_harness ? folderName(search.seed_harness) || String(search.seed_harness) : '';
  // The memory folder comes first: it is what every proposer is told to read.
  const reading = [held === null ? 'the memory folder' : `the memory folder (${count(held, 'harness')} now)`, 'the reference answers', 'the problem set',
    proposer.papers_dir ? 'the papers library' : null, proposer.web_search === 'live' ? 'web search' : null].filter(Boolean).join(', ');
  const sandbox = search.sandbox === false || search.sandbox === 'false' ? 'off: harnesses and model calls run without the OS sandbox' : 'on: each harness runs in codex sandbox, each call under its own permission profile';
  const cell = (label, main, sub) => h('div', null, h('dt', null, label), h('dd', null, main, sub ? h('small', null, sub) : null));
  return h('div', { class: 'stack' },
    h('dl', { class: 'goal' },
      cell('Target', `${rounds} round${rounds === 1 ? '' : 's'}`,
        `on ${sampleText(benchmark)}; ends with the winning harness exported to ${folderName(search.run_dir) || 'the run folder'}/best/`),
      cell('Problem set', problems !== null ? `${problems} problem${problems === 1 ? '' : 's'}` : folderName(benchmark.path) || 'not chosen',
        problems !== null ? `${folderName(benchmark.path)}; ${sampleText(benchmark)}` : (benchmark.path ? 'not counted yet' : 'Choose a folder of problem files in Settings')),
      cell('Proposer', proposerLabel(proposer),
        `${routeOf('proposer', values)}${proposer.backend === 'claude' ? ' (its shell runs in Claude Code\'s own sandbox)' : ''}; reads ${reading}`
        + (proposer.backend === 'claude' && proposer.ultracode === true ? '; ultracode lets it start sub-agents' : '') + (seed ? `. Round 1 copies the seed harness ${seed} instead: no proposer call` : '')),
      cell(students.length > 1 ? 'Students' : 'Student', students.length ? students.map((student) => `${student.model} · ${student.effort || ''}`).join(' and ') : 'not set',
        students.map((student) => studentLine(student, values)).join('. ')),
      cell('Judge', `critic: ${judge.model || 'not set'} · ${judge.effort || ''}`,
        `${routeOf('judge', values)}; one call per proof (asked once more if its answer is unusable), no shell${judge.web_search === 'disabled' ? '' : ', web search'}. `
        + 'It passes the proof, passes it after fixing it, or rejects it'),
      cell('Selection', 'More solved, then cheaper, then faster', selectionText(search)),
      cell('Limits per problem', Number(limits.max_calls) ? `${limits.max_calls} student calls` : 'unlimited student calls',
        [Number(limits.problem_timeout_seconds) ? `${fmt.seconds(limits.problem_timeout_seconds)} per problem` : 'no time limit',
          `${Number(limits.max_parallel_calls) || 2} calls at a time`, `sandbox ${sandbox}${proposer.backend === 'claude' ? '; a Claude Code proposer keeps its own sandbox settings either way' : ''}`].join('; ')),
    ),
    saved && run && run.exists ? h('p', { class: 'tiny muted' }, isLive()
      ? 'These are the settings this run is running with (saved in run.json).'
      : 'The settings that must stay fixed are this run\'s own (saved in run.json); the proposer, the number of rounds and the parallelism are the workflow file\'s, which the next Continue uses.') : null,
    plan && !plan.ok ? note('bad', h('strong', null, 'run.py rejects this workflow file: '), plan.error) : null,
    store.context && store.context.template ? note('info', h('strong', null, 'This is a shipped template. '), 'It is read-only here. In Settings, choose your problem set and use Save as to create your own workflow file.',
      h('div', { class: 'row' }, button({ label: 'Open Settings', icon: 'settings', small: true, tip: 'Go to Settings to fill in your problem set and save your own copy.', onClick: () => navigate('settings') }))) : null,
    plan && plan.ok && plan.problems_error ? note('warn', h('strong', null, 'Problem set: '), plan.problems_error) : null,
    // run.py's preflight repeats the missing-problem-set message; one notice is enough. A preflight that has not run says nothing.
    plan && plan.ok && plan.preflight && plan.preflight.ok === false && !(plan.problems_error && /benchmark\.path/.test(plan.preflight.error))
      ? note('warn', h('strong', null, 'Not ready to run: '), plan.preflight.error) : null,
    run && run.unreadable ? note('bad', h('strong', null, 'The run in this folder cannot be read: '), run.unreadable,
      '. run.py can neither continue it nor start a new run over it. Set a new run folder in Settings to start another run, or restore run.json from a copy.') : null,
    plan && plan.ok && plan.resume && plan.resume.run_exists && plan.resume.can_resume === false && !(run && run.unreadable)
      ? note('warn', h('strong', null, plan.resume.runner_only ? 'Only the runner code changed since this run started: ' : 'This run cannot be continued as things stand: '),
        (plan.resume.differences || []).slice(0, 5).join('; '),
        plan.resume.runner_only ? '. Continue asks you to accept the new code (the earlier rounds were evaluated with the old code).' : '. ' + BETWEEN_ROUNDS,
        h('div', { class: 'row' }, button({ label: 'See details in Settings', small: true, tip: 'Open Settings, where Validate lists everything that changed since the run started.', onClick: () => navigate('settings') })))
      : null,
  );
}

// ------------------------------------------------------------------ workflow figure
// What the memory folder holds, for the diagram's Memory store.
function memoryLine(run) {
  const held = inMemory();
  if (!run || !run.exists) {
    if (held === null) return 'read by every proposer; each round adds one harness';
    return held ? `${count(held, 'harness')} from earlier runs, read by the first proposer` : 'empty until round 1, then read by every proposer';
  }
  // A round's folder is allocated before its harness exists; it counts as a harness once its code is there.
  const written = run.rounds.filter((entry) => entry.has_source && !entry.missing).length;
  const folders = run.rounds.filter((entry) => entry.harness && !entry.missing).length;
  const gone = run.rounds.filter((entry) => entry.missing).length;
  const others = held === null ? 0 : Math.max(0, held - folders);
  return `${count(written, 'harness')} from this run` + (gone ? ` (${gone} no longer here)` : run.current.stage === 'done' ? '' : ' so far')
    + (others ? `, ${count(others, 'harness')} from other runs` : '');
}

// The decision of a finished round, in a few words (short) and in run.py's own sentence (long).
function outcome(entry) {
  const result = entry && entry.result;
  if (!result) return { short: '', long: '', kind: '' };
  if (result.status === 'invalid') return { short: 'invalid candidate', long: `The candidate was invalid (${result.error}), so nothing was evaluated and the incumbent stays.`, kind: 'bad' };
  const decision = entry.decision || {};
  const wins = decision.winner === 'challenger';
  const short = {
    first: 'first incumbent',
    solved: wins ? 'challenger solved more' : 'incumbent solved more',
    cost: wins ? 'challenger cheaper' : 'incumbent cheaper',
    time: wins ? 'challenger faster' : 'incumbent faster',
    tie: 'tie, incumbent kept',
  }[decision.rule] || (wins ? 'challenger wins' : 'incumbent kept');
  return { short, long: decision.reason || '', kind: wins ? 'good' : '', rule: decision.rule || '' };
}

function figureModel() {
  const data = store.run;
  const run = data && data.run;
  const { values } = effectiveSettings();
  const plan = store.plan;
  const live = isLive();
  const job = data && data.job;
  const v = values || {};
  const search = v.search || {};
  const judge = v.judge || {};
  const proposer = v.proposer || {};
  const students = studentsOf(v);
  const size = Number((v.benchmark || {}).batch_size) || 0;
  const rounds = run && run.exists ? run.iterations : Number(search.iterations) || 0;
  const order = ['sample', 'propose', 'evaluate', 'select'];
  const nodes = { sample: {}, propose: {}, evaluate: {}, student: {}, judge: {}, select: {} };
  for (const key of Object.keys(nodes)) nodes[key] = { state: 'idle', live: '' };
  const reevaluate = search.reevaluate_incumbent === true || search.reevaluate_incumbent === 'true';
  let focus = null;
  let label = 'Planned workflow: nothing has run yet.';
  // Round 1 copies the seed harness when one is set; the propose stage of that round is a seed step.
  let seeding = Boolean(search.seed_harness) && !(run && run.exists);
  if (run && run.exists) {
    const stage = run.current.stage;
    focus = run.rounds.find((entry) => entry.iteration === run.current.round) || null;
    seeding = Boolean(focus && focus.seeded && stage !== 'done');
    if (stage === 'done') {
      for (const key of Object.keys(nodes)) nodes[key].state = 'done';
      label = `Finished: all ${rounds} rounds are complete.`;
    } else {
      const position = order.indexOf(stage);
      order.forEach((name, index) => {
        if (index < position) nodes[name].state = 'done';
        else if (index === position) nodes[name].state = live ? 'active' : job && job.status === 'failed' && !pausedAt(run, live) ? 'failed' : 'paused';
      });
      const pause = pausedAt(run, live);
      label = pause ? `Paused after round ${pause.after_round} of ${rounds}: Continue runs round ${pause.next_round}, where the proposer writes a new harness.`
        : `Round ${run.current.round} of ${rounds}: ${live ? 'running' : 'stopped at'} the ${seeding && stage === 'propose' ? 'seed' : stage} stage.`;
    }
    if (focus) {
      if (focus.batch && focus.batch.length) nodes.sample.live = `${count(focus.batch.length, 'problem')}`;
      const attempt = focus.proposals && focus.proposals[focus.proposals.length - 1];
      if (focus.seeded && focus.has_source) nodes.propose.live = `${focus.harness} copied`;
      else if (attempt) {
        // No clock here: the figure is only redrawn when the run's state changes, so the spinner stays smooth.
        const ended = { ok: 'finished', error: 'failed', interrupted: 'interrupted' }[attempt.state] || attempt.state;
        nodes.propose.live = attempt.state === 'running' ? `attempt ${focus.proposals.length} running`
          : focus.has_source ? `${focus.harness} written` : `attempt ${focus.proposals.length} ${ended}`;
      }
      const cells = focus.cells ? [...focus.cells.challenger, ...focus.cells.incumbent] : [];
      if (cells.length) {
        nodes.evaluate.live = `${focus.scored} of ${focus.evaluations} evaluations scored` + (focus.reused ? `, ${focus.reused} reused` : '');
        const solving = cells.filter((c) => (c.state === 'solving' || c.state === 'starting') && !c.interrupted).length;
        const judging = cells.filter((c) => c.state === 'judging' && !c.interrupted).length;
        const solved = cells.filter((c) => c.state === 'scored' || c.state === 'judging').length;
        if (stage === 'evaluate') {
          nodes.student.state = solving ? 'active' : solved === cells.length ? 'done' : nodes.evaluate.state === 'active' ? 'idle' : nodes.evaluate.state;
          nodes.judge.state = judging ? 'active' : focus.scored === cells.length ? 'done' : 'idle';
          nodes.student.live = solving ? `${solving} solving now` : `${solved} of ${cells.length} solved`;
          nodes.judge.live = judging ? `${judging} judging now` : `${focus.scored} of ${cells.length} scored`;
        }
      }
      if (nodes.evaluate.state === 'done') { nodes.student.state = 'done'; nodes.judge.state = 'done'; }
      const last = run.rounds.filter((entry) => entry.result).pop();
      if (stage === 'done' && last) nodes.select.live = outcome(focus.result ? focus : last).short;
    }
    if (stage !== 'done' && run.current.round > 1) {
      const previous = run.rounds[run.current.round - 2];
      if (previous && previous.result && !nodes.select.live) nodes.select.live = `last: ${outcome(previous).short}`;
    }
  } else {
    nodes.sample.live = size ? `sample of ${size}` : '';
    if (live) { nodes.sample.state = 'active'; label = 'Starting the search.'; }
  }
  const problems = plan && plan.problems ? plan.problems.count : null;
  const reading = ['answers', proposer.papers_dir ? 'papers library' : null, proposer.web_search === 'live' ? 'web search' : null].filter(Boolean);
  const planned = Boolean(search.seed_harness) && !(run && run.exists);
  return {
    label,
    nodes,
    text: {
      sample: size ? `a sample of ${size} each round` : 'the whole set each round',
      propose: seeding && !planned
        ? { title: '2  Seed', what: 'copy the seed harness' }
        : { title: '2  Propose', what: planned ? 'round 1: the seed harness; then one new harness a round' : 'write one new harness' },
      evaluate: reevaluate ? 'challenger and incumbent, on the same problems' : 'the challenger; the incumbent\'s results are reused',
      select: ['more solved wins', 'then cheaper, then faster'],
    },
    actors: {
      proposer: seeding && !planned ? 'no model call' : proposerLabel({ ...proposer, model: proposer.model || 'proposer' }),
      proposerRoute: seeding && !planned ? folderName(search.seed_harness) : routeOf('proposer', v),
      students: students.map((student) => `${student.model} · ${student.effort || ''}`),
      studentRoute: students.length > 1 ? students.map((student) => studentRoute(student, v).split(' ')[0]).join(' + ') : students.length ? studentRoute(students[0], v) : '',
      judge: `${judge.model || 'critic'} · ${judge.effort || ''}`,
      judgeRoute: routeOf('judge', v),
    },
    stores: {
      benchmark: problems !== null ? count(problems, 'problem') : 'one file per problem',
      references: reading.join(' · ') + (reading.length === 1 ? ' only' : ''),
      memory: memoryLine(run),
      best: run && run.best ? `${run.best.harness} (round ${run.best.iteration})` : 'nothing exported yet',
    },
    edges: { batch: size ? `sample of ${size}` : 'whole set', scores: 'solved, cost, time' },
    loop: run && run.exists && run.current.stage !== 'done'
      ? `round ${run.current.round} of ${rounds}; the winner is the next incumbent`
      : `repeated for ${rounds} round${rounds === 1 ? '' : 's'}; the winner is the next incumbent`,
    caption: 'One round, left to right: take the problems, let the proposer write one new harness after reading the memory (round 1 copies the seed harness instead, '
      + 'when one is set), and run that challenger on the problems: the students solve, the critic judges each proof (pass, pass with fix, or reject). '
      + (reevaluate ? 'The incumbent is run on the same problems again. ' : 'The incumbent\'s earlier results on the same problems are reused. ')
      + 'The challenger wins with more problems solved, then with a lower cost, then with a lower time; otherwise the incumbent stays. '
      + 'The outer arrow starts the next round. A green tick marks a finished stage, a spinner the active one.',
  };
}

// ------------------------------------------------------------------ what is happening now
function nowPanel() {
  const data = store.run;
  const run = data && data.run;
  const job = data && data.job;
  const live = isLive();
  const plan = store.plan;
  if (!run || !run.exists) {
    if (live) return h('div', { class: 'now' }, h('strong', null, 'Starting'), h('span', null, 'run.py is validating the configuration and creating the run folder.'));
    const first = plan && plan.batches && plan.batches[0];
    const { values } = effectiveSettings();
    const seed = values && values.search && values.search.seed_harness;
    return h('div', { class: 'now' },
      h('strong', null, 'Not started'),
      h('span', null, first
        ? `Round 1 takes ${first.length > 8 ? count(first.length, 'problem') : first.join(', ')}.` + (seed ? ` Its harness is a copy of the seed harness ${folderName(seed)}; the proposer writes the next ones.` : '')
        : 'Nothing has run with this workflow file. Check setup first, then start the search.'),
      data && data.diagnosis && job && job.status === 'failed' ? diagnosisNote(data.diagnosis) : null);
  }
  const entry = run.rounds.find((item) => item.iteration === run.current.round);
  const stage = run.current.stage;
  const lines = [];
  let title;
  if (stage === 'done') {
    title = `Finished all ${run.iterations} rounds`;
    lines.push(run.best
      ? `Best harness: ${run.best.harness}, from round ${run.best.iteration}. It is exported with its prompts to ${run.best.dir}.`
      : 'No valid candidate completed evaluation, so nothing was exported.');
    if (run.rounds.some((item) => item.missing)) {
      lines.push('The memory folder no longer holds the files of this run (it was cleared, or another run has reused it). The round results below come from the run\'s own record; the exported harness is still in its best/ folder.');
    }
  } else {
    const seeding = entry && entry.seeded;
    const doing = { sample: 'taking the problems', propose: seeding ? 'copying the seed harness' : 'the proposer is writing a harness', evaluate: 'evaluating', select: 'selecting the winner' }[stage];
    const pause = pausedAt(run, live);
    title = `Round ${run.current.round} of ${run.iterations}: ${doing}`;
    if (pause) title = `Paused after round ${pause.after_round} of ${run.iterations}`;
    else if (!live) title = `Stopped in round ${run.current.round} of ${run.iterations}, during the ${seeding && stage === 'propose' ? 'seed' : stage} stage`;
    if (pause) {
      lines.push(`The next step is round ${pause.next_round}: the proposer writes a new harness (the challenger), which is then run on the problems and compared with the incumbent${run.incumbent ? ' ' + run.incumbent : ''}.`);
      if (run.best) lines.push(`The best harness so far, ${run.best.harness}, is exported with its prompts to ${run.best.dir}.`);
      lines.push('Press Continue when you are ready; it shows the planned model calls and asks before anything is sent. ' + BETWEEN_ROUNDS);
      if (pause.at) lines.push(`Paused at ${fmt.full(Date.parse(pause.at) / 1000)}.`);
    } else if (live && run.stop_after && run.stop_after >= run.current.round) {
      lines.push(`This run pauses once round ${run.stop_after} is complete, as requested; Continue then goes on with round ${run.stop_after + 1}.`);
    }
    const attempts = (entry && entry.proposals) || [];
    if (stage === 'propose' && attempts.length) {
      const attempt = attempts[attempts.length - 1];
      if (attempt.state === 'running') {
        lines.push(`Attempt ${attempts.length} for ${entry.harness} has been running for ${elapsed(attempt.started)}.` + (attempt.activity ? ` Latest activity: ${attempt.activity}.` : ''));
      } else if (attempt.state === 'ok') {
        lines.push(`Proposal attempt ${attempts.length} for ${entry.harness} has finished; its harness had not been checked and frozen yet.`);
      } else {
        lines.push(`The last proposal attempt for ${entry.harness} ${attempt.state === 'error' ? 'failed' : 'was interrupted'}${attempt.error ? ': ' + attempt.error : '.'}`);
      }
    }
    if (entry && entry.cells && (stage === 'evaluate' || stage === 'select')) {
      const cells = [...entry.cells.challenger, ...entry.cells.incumbent];
      lines.push(`${entry.harness} (challenger)${entry.incumbent ? ' against ' + entry.incumbent + ' (incumbent)' : ', with no incumbent yet'}: ${entry.scored} of ${entry.evaluations} evaluations scored`
        + (entry.reused ? `, ${entry.reused} of them the incumbent's earlier results, reused.` : '.'));
      const active = cells.filter((cell) => !cell.interrupted && ['solving', 'starting', 'judging'].includes(cell.state));
      for (const cell of active.slice(0, 6)) {
        lines.push(`${cell.state === 'judging' ? 'Judging' : 'Solving'} ${cell.problem} for the ${cell.role}`
          + (cell.state !== 'judging' && cell.calls ? `, ${count(cell.calls, 'student call')} so far` : '')
          + (cell.state === 'judging' && cell.judge_attempts > 1 ? ', second attempt' : '')
          + (cell.activity ? ` (${cell.activity})` : '')
          + (cell.call_started ? `, ${elapsed(cell.call_started)} into the newest call` : cell.judge_started ? `, for ${elapsed(cell.judge_started)}` : '') + '.');
      }
      const stopped = cells.filter((cell) => cell.interrupted).length;
      if (stopped) {
        lines.push((stopped === 1 ? '1 evaluation was stopped before it finished and is shown below as interrupted, not as a failure. ' : `${stopped} evaluations were stopped before they finished and are shown below as interrupted, not as failures. `)
          + `${live ? 'The search repeats' : 'Resume repeats'} ${stopped === 1 ? 'it' : 'them'}.`);
      }
    }
    if (entry && entry.missing) lines.push(`The folder of this round (${entry.harness}) is no longer in the memory folder, or belongs to another run now, so run.py will refuse to resume this run.`);
    if (!live && !pause) lines.push('Resume continues from the last checkpoint: finished rounds, proofs and verdicts are reused.');
  }
  const best = stage === 'done' && run.best;
  return h('div', { class: 'now' },
    h('strong', null, title),
    lines.map((line) => h('span', null, line)),
    // A finished run needs no explanation of how its last job ended (a re-attached job's exit code is unknown).
    !live && stage !== 'done' && data.diagnosis && job && job.status !== 'stopped' ? diagnosisNote(data.diagnosis) : null,
    best ? h('div', { class: 'row', style: { marginTop: '6px' } },
      stillThere(run, run.best.harness)
        ? named('best', button({ label: 'Open the best harness', icon: 'harness', small: true, tip: `Show the code, prompts and evaluations of ${run.best.harness}.`, onClick: () => navigate('harnesses', { name: run.best.harness }) })) : null,
      named('board', button({ label: 'Scoreboard', icon: 'board', small: true, tip: 'Show every problem against every harness.', onClick: () => navigate('scoreboard') })),
      named('cost', button({ label: 'What it cost', icon: 'ledger', small: true, tip: 'Open the LLM ledger for this run.', onClick: () => navigate('ledger') }))) : null);
}

function diagnosisNote(diagnosis) {
  return note('bad', h('strong', null, 'Why it stopped: '), diagnosis.summary || 'see the console below',
    diagnosis.hints.length ? h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, diagnosis.hints.map((hint) => h('li', null, hint))) : null);
}

// ------------------------------------------------------------------ actions
function actionBar() {
  const data = store.run;
  const run = data && data.run;
  const live = isLive();
  const exists = run && run.exists;
  const finished = exists && run.current.stage === 'done';
  const pause = pausedAt(run, live);
  // A finished run goes on when the workflow file now asks for more rounds (run.py search --resume).
  const more = finished && plannedRounds() > run.iterations ? plannedRounds() : 0;
  const busy = live ? 'A search is running. Stop it first.' : false;
  const items = [
    named('check', action({ label: 'Check setup', icon: 'check', disabled: busy,
      tip: 'Run `run.py check`: load this workflow file, count the problems, check the seed harness and that the CLIs and the sandbox are there. Makes no model calls.',
      explain: 'Validates the workflow file, counts the problems and checks the seed harness, the CLIs and the sandbox. No model calls.', onClick: runCheck })),
  ];
  // Stop, Resume and Start take each other's place, so they share one name: focus stays on the main action.
  if (live) {
    items.push(named('main', action({ label: 'Stop', icon: 'stop', kind: 'danger',
      tip: 'Interrupt the search and terminate every model process it started. Finished evaluations are kept.',
      explain: 'Interrupts the search and terminates every model process it started. Finished work is kept; Resume continues later.', onClick: stopSearch })));
  } else if (pause) {
    items.push(named('main', action({ label: 'Continue', icon: 'play', kind: 'primary',
      tip: `Run \`run.py search --resume\`: round ${pause.next_round}, in which the proposer writes a new harness.`,
      explain: `Paused after round ${pause.after_round}. Goes on with round ${pause.next_round}: the proposer writes a new harness. Shows the planned model calls and asks before anything is sent.`,
      onClick: () => startSearch(true) })));
  } else if (exists && (!finished || more)) {
    items.push(named('main', action({ label: more ? `Continue to round ${more}` : 'Resume search', icon: 'play', kind: 'primary',
      tip: 'Run `run.py search --resume`: continue this run from its last checkpoint.',
      explain: more ? `All ${run.iterations} rounds are complete, and the workflow file now asks for ${more}. Goes on with round ${run.iterations + 1}. Shows the planned model calls and asks before anything is sent.`
        : 'Continues this run from its last checkpoint. Shows the planned model calls and asks before anything is sent.', onClick: () => startSearch(true) })));
  } else {
    const broken = run && run.unreadable ? 'This run folder holds a run.json that cannot be read, so run.py can neither continue that run nor start a new one there. Set a new run folder in Settings (or restore run.json).' : false;
    items.push(named('main', action({ label: 'Start search', icon: 'play', kind: 'primary',
      disabled: finished ? 'This run is complete. Set a new run folder in Settings to start another.' : broken,
      tip: 'Run `run.py search`: every round proposes (or seeds), evaluates and selects.',
      explain: finished ? 'This run is complete. Choose a new run folder in Settings to start another one.'
        : 'Runs every round: propose, evaluate, select. Shows the planned model calls and asks before anything is sent.', onClick: () => startSearch(false) })));
  }
  items.push(named('demo', action({ label: 'Run offline demo', icon: 'flask', disabled: busy,
    tip: 'Run a complete search in a separate demo folder with local stand-in programs instead of models. Nothing is sent or billed.',
    explain: 'Runs the whole loop in a separate folder with local stand-ins instead of models, so you can see every page filled in. Free.', onClick: runDemo })));
  items.push(named('settings', action({ label: 'Edit settings', icon: 'settings',
    tip: 'Open the Settings page for this workflow file.',
    explain: 'Models, efforts, problems, rounds, limits, selection, folders, judge and prompts.', onClick: () => navigate('settings') })));
  return h('div', { class: 'actions' }, items);
}

// ------------------------------------------------------------------ rounds
// What a role spent: on the problems it solved (what selection compares by default), or on all of them.
function spent(totals, solved) {
  if (!totals) return null;
  const cost = solved ? totals.cost_usd_solved : totals.cost_usd;
  const seconds = solved ? totals.seconds_solved : totals.seconds;
  return { cost, seconds };
}

function costScope() {
  const { values } = effectiveSettings();
  return ((values || {}).search || {}).cost_scope === 'all' ? 'all' : 'solved';
}

function roundCard(entry, focus) {
  const result = entry.result;
  const view = outcome(entry);
  const totals = entry.totals || {};
  const labels = { pending: 'not started', allocated: 'starting', sampled: entry.seeded ? 'seeding' : 'problems taken', proposing: 'proposing', evaluating: 'evaluating', selecting: 'selecting', complete: 'complete', invalid: 'invalid' };
  const active = isLive() && entry.iteration === (store.run.run.current.round) && !result;
  const kind = entry.state === 'complete' ? '' : entry.state === 'invalid' ? 'bad' : active ? 'accent live' : entry.state === 'pending' ? '' : 'warn';
  const solvedScope = costScope() === 'solved';
  const meter = (label, scores, lead) => {
    if (!scores || !known(scores.problems)) return null;
    const share = scores.problems ? scores.solved / scores.problems : 0;
    return h('div', { class: 'meter' + (lead ? ' lead' : ''), tip: `${label}: solved ${scores.solved} of ${scores.problems}${scores.recorded ? '' : ' so far'}` },
      h('span', null, label), h('div', { class: 'meter-track' }, h('div', { class: 'meter-fill', style: { width: Math.round(share * 100) + '%' } })),
      h('b', null, `${scores.solved}/${scores.problems}`));
  };
  const mine = spent(totals.challenger, solvedScope);
  const theirs = spent(totals.incumbent, solvedScope);
  const money = mine ? [fmt.money(mine.cost), theirs ? fmt.money(theirs.cost) : null].filter(Boolean).join(' vs ') : '';
  const time = mine ? [fmt.seconds(mine.seconds), theirs ? fmt.seconds(theirs.seconds) : null].filter(Boolean).join(' vs ') : '';
  const challengerWon = result && entry.decision && entry.decision.winner === 'challenger';
  return h('button', {
    type: 'button', class: 'round' + (entry.state === 'pending' ? ' pending' : ''), 'aria-pressed': String(focus === entry.iteration), 'data-focus': 'round-' + entry.iteration,
    tip: entry.state === 'pending' ? `Round ${entry.iteration} has not started.` : `Show the problems, the harness and every evaluation of round ${entry.iteration}.`,
    onclick: () => { selected = entry.iteration; signatures.rounds = null; drawRounds(); },
  },
  h('div', { class: 'round-top' }, h('strong', null, `Round ${entry.iteration}`), badge(active ? labels[entry.state] : (result ? (entry.state === 'invalid' ? 'invalid' : 'complete') : entry.state === 'pending' ? 'not started' : isLive() ? labels[entry.state] : 'stopped'), kind)),
  h('div', { class: 'small' }, entry.harness ? [h('span', { class: 'mono' }, entry.harness), entry.incumbent ? h('span', { class: 'muted' }, ` vs ${entry.incumbent}`) : null] : h('span', { class: 'muted' }, 'no harness yet'),
    entry.seeded ? [' ', badge('seeded', 'info')] : null),
  entry.missing ? h('div', { class: 'tiny muted' }, 'files no longer in memory') : entry.unreadable ? h('div', { class: 'tiny muted' }, 'folder could not be read') : null,
  meter('challenger', totals.challenger, !result || challengerWon),
  meter('incumbent', totals.incumbent, result && !challengerWon),
  money ? h('div', { class: 'tiny muted', tip: solvedScope ? 'Cost and time on the problems each harness solved, which selection compares.' : 'Cost and time on all problems, which selection compares.' },
    `${money} · ${time}${solvedScope ? ' on solved' : ''}`) : null,
  result ? h('div', { class: 'tiny' }, challengerWon ? badge('new incumbent', 'good', 'crown') : null, ' ', h('span', { class: 'muted' }, view.short)) :
    entry.evaluations ? h('div', { class: 'tiny muted' }, `${entry.scored} / ${entry.evaluations} scored`) : null);
}

function cellButton(cell, rounds) {
  const view = verdict(cell);
  const waiting = view.cls === 'wait' && !cell.interrupted;
  const sub = [];
  if (cell.state === 'scored') {
    sub.push(fmt.money(cell.cost_usd), fmt.seconds(cell.seconds));
    sub.push(modelCalls(cell.models) || `${count(cell.calls || 0, 'call')}`);
    // Failed attempts that runtime tried again: normal when the evaluation went on to finish.
    if (cell.retries) sub.push(`${count(cell.retries, 'failed call')} retried`);
  } else if (cell.interrupted) {
    // Stopped or cancelled work, which Resume repeats: not a failure of the harness or the judge.
    sub.push(cell.state === 'judging' ? 'stopped during judging' : cell.calls ? `stopped after ${count(cell.calls, 'student call')}` : 'stopped before a student call');
  } else if (cell.state === 'judging') {
    sub.push(`${fmt.money(cell.cost_usd)} · ${fmt.seconds(cell.seconds)} to solve`);
    if (cell.activity) sub.push(cell.activity);
  } else if (cell.activity) sub.push(cell.activity);
  else if (cell.error) sub.push(fmt.short(cell.error, 70));
  else if (cell.state === 'solving' && cell.models) sub.push(modelCalls(cell.models));
  if (cell.state === 'solving' && cell.failed_calls && !cell.retrying) sub.push(`${count(cell.failed_calls, 'failed attempt')}, tried again`);
  // Where a reused evaluation was made: the round of that harness, as challenger or incumbent.
  const from = cell.reused && cell.reused_from;
  const round = from ? (rounds.find((entry) => entry.harness === from.harness) || {}).iteration : null;
  const origin = from ? `reused from round ${round || '?'}${from.harness !== cell.harness || from.role !== 'challenger' ? ` (${from.harness}, as ${from.role})` : ''}` : '';
  return h('button', {
    type: 'button', class: 'cell s-' + view.cls + (cell.reused ? ' reused' : ''), 'aria-disabled': waiting ? 'true' : null, style: { cursor: waiting ? null : 'pointer' }, 'data-focus': `cell-${cell.role}-${cell.problem}`,
    tip: waiting ? 'This evaluation has not started.'
      : cell.interrupted ? `${cell.harness} on ${cell.problem} was stopped before it finished; Resume runs it again. Open it to see the attempts so far.`
        : `${cell.harness} on ${cell.problem}${origin ? ', ' + origin + ': run.py did not run it again' : ''}. Open the verdict, the proof, the trajectory and every call.`,
    onclick: () => { if (!waiting) openEvaluation(cell.dir); },
  }, h('span', { class: 'cell-top' }, glyph(view), view.label), h('small', null, sub.filter(Boolean).join(' · ') || ' '),
  origin ? h('small', { class: 'reused-from' }, origin) : null);
}

function totalsLine(totals, solvedScope) {
  if (!totals || !known(totals.problems)) return null;
  const part = spent(totals, solvedScope);
  const counts = [['pass', totals.pass], ['pass with fix', totals.pass_with_fix], ['rejected', totals.reject], ['harness failed', totals.harness_failures]]
    .filter(([, value]) => value).map(([name, value]) => `${value} ${name}`).join(', ');
  return h('div', { class: 'small' },
    h('strong', null, `Solved ${totals.solved} of ${totals.problems}`), totals.recorded ? '' : ' so far',
    counts ? h('span', { class: 'muted' }, ` (${counts})`) : null,
    h('div', { class: 'tiny muted' }, `${fmt.money(part.cost)} · ${fmt.seconds(part.seconds)} ${solvedScope ? 'on solved problems' : 'in all'}; ${count(totals.calls || 0, 'call')}`));
}

function roundDetail(entry) {
  if (!entry || entry.state === 'pending') {
    const plan = store.plan;
    const batch = plan && plan.batches && entry ? plan.batches[entry.iteration - 1] : null;
    return h('p', { class: 'muted small' }, entry ? `Round ${entry.iteration} has not started.` : 'No round selected.',
      batch ? ` It will take ${batch.length > 8 ? count(batch.length, 'problem') : batch.join(', ')}.` : '',
      entry && entry.seeded ? ' Its harness will be a copy of the seed harness, not a proposal.' : '');
  }
  const run = store.run.run;
  const view = outcome(entry);
  const attempts = entry.proposals || [];
  const batch = entry.batch || [];
  const cells = entry.cells || { challenger: [], incumbent: [] };
  const totals = entry.totals || {};
  const solvedScope = costScope() === 'solved';
  const head = h('div', { class: 'spread' },
    h('div', null, h('h3', null, `Round ${entry.iteration}: ${entry.harness}${entry.incumbent ? ' against ' + entry.incumbent : ''}`),
      entry.result ? h('p', { class: 'small', style: { marginTop: '3px' } }, view.rule ? badge(`rule: ${view.rule}`, view.kind) : null, ' ', view.long) : null),
    entry.missing ? null : h('div', { class: 'row' },
      entry.has_source ? named('code', button({ label: 'Code', icon: 'harness', small: true, tip: `Open ${entry.harness}: its code, prompts and rationale.`, onClick: () => navigate('harnesses', { name: entry.harness }) })) : null,
      entry.has_source && entry.incumbent && stillThere(run, entry.incumbent) ? named('changes', button({ label: 'Changes vs incumbent', icon: 'diff', small: true, tip: `Show what ${entry.harness} changed relative to ${entry.incumbent}.`, onClick: () => navigate('harnesses', { name: entry.harness, tab: 'diff', against: entry.incumbent }) })) : null,
      named('calls', button({ label: 'Calls', icon: 'ledger', small: true, tip: 'Open the LLM ledger filtered to this round.', onClick: () => navigate('ledger', { round: entry.iteration }) }))));
  if (entry.missing || entry.unreadable) {
    // All that is shown is the decision the run wrote into its own rounds.json when the round finished.
    const kept = (entry.result ? 'The result shown here is the one this run recorded; ' : 'This run recorded no result for the round; ') + 'its problems, harness, proofs and calls cannot be shown.';
    return h('div', { class: 'stack' }, head, entry.missing
      ? note('info', h('strong', null, 'The files of this round are no longer in the memory folder. '),
        `The folder ${entry.harness} was removed, or another run has reused the memory folder and that name since. ${kept}`)
      : note('warn', h('strong', null, 'The folder of this round could not be read. '), `Something in ${entry.dir} is damaged or is not what run.py writes. ${kept}`));
  }
  const words = { ok: 'completed', error: 'failed', interrupted: 'interrupted', running: 'running' };
  const icons = { ok: 'check', running: 'clock', interrupted: 'stop', error: 'alert' };
  const origin = entry.seeded
    ? h('p', { class: 'small' }, badge('seeded', 'info'), ` ${entry.harness} ${entry.has_source ? 'is' : 'will be'} a copy of the seed harness`,
      entry.seed ? [' ', h('span', { class: 'mono' }, entry.seed)] : '', '. No proposer call is made in this round.')
    : attempts.length ? h('div', { class: 'row small' }, h('span', { class: 'muted' }, 'Proposal:'),
      attempts.map((attempt) => named('proposal-' + attempt.name, button({
        label: `${attempt.name}${attempt.seconds ? ' · ' + fmt.seconds(attempt.seconds) : attempt.state === 'running' ? ' · ' + elapsed(attempt.started) : attempt.state === 'interrupted' ? ' · interrupted' : ''}`,
        small: true, icon: icons[attempt.state] || 'alert',
        tip: `Open this proposer call (${words[attempt.state] || attempt.state}): the full prompt, everything it read, and what it wrote.`, onClick: () => openCall(attempt.id) })))) : null;
  if (entry.result && entry.result.status === 'invalid') {
    return h('div', { class: 'stack' }, head, origin, note('bad', h('strong', null, 'Invalid candidate: '), entry.result.error, '. Nothing was evaluated and the incumbent was kept.'));
  }
  const roles = entry.incumbent ? ['challenger', 'incumbent'] : ['challenger'];
  const table = batch.length ? h('div', { class: 'table-wrap', 'data-keep': 'round-table' }, h('table', null,
    h('thead', null, h('tr', null, h('th', null, 'Problem'),
      roles.map((role) => h('th', null, role === 'challenger' ? `Challenger · ${entry.harness}` : `Incumbent · ${entry.incumbent}`)))),
    h('tbody', null, batch.map((problem, index) => h('tr', null,
      h('td', { style: { maxWidth: '340px' } }, h('strong', { class: 'mono small' }, problem.id), h('div', { class: 'tiny muted' }, fmt.short(problem.statement, 150))),
      roles.map((role) => h('td', null, (cells[role] || [])[index] ? cellButton(cells[role][index], run.rounds) : h('span', { class: 'muted small' }, 'waiting for the harness')))))),
    h('tfoot', null, h('tr', null, h('th', null, 'Totals'), roles.map((role) => h('td', null, totalsLine(totals[role], solvedScope))))))) : null;
  const marks = legend(['run', '…', 'in progress'], ['wait', '‖', 'stopped before it finished; Resume repeats it']);
  return h('div', { class: 'stack' }, head, origin, table,
    table && entry.reused ? h('p', { class: 'tiny muted' }, `Dashed cells are the incumbent's earlier evaluations, which run.py reuses instead of running the incumbent again (${count(entry.reused, 'cell')} here).`) : null,
    table ? marks : null);
}

function drawRounds() {
  if (!parts) return;
  const run = store.run && store.run.run;
  if (!run || !run.rounds.length) {
    replace(parts.rounds, emptyState('No rounds yet', 'Rounds appear here as soon as a search starts. Each card shows the challenger, how many problems each side solved and who won.'));
    return;
  }
  const follow = run.exists && run.current.round ? run.current.round : 1;
  const focus = selected && selected <= run.rounds.length ? selected : follow;
  const scroll = parts.rounds.querySelector('.rounds');
  const left = scroll ? scroll.scrollLeft : null;
  const strip = h('div', { class: 'rounds' }, run.rounds.map((entry) => roundCard(entry, focus)));
  // The cards and cells are rebuilt whenever the run moves; a card or cell that had the keyboard focus keeps it.
  preserve(parts.rounds, () => replace(parts.rounds,
    strip,
    h('p', { class: 'tiny muted' }, 'Inside a round, both sides are compared on the same problems: first by how many they solved, then by cost, then by time.',
      selected ? [' ', named('follow', button({ label: 'Follow the run', small: true, kind: 'ghost', tip: 'Go back to showing whichever round is currently active.', onClick: () => { selected = null; signatures.rounds = null; drawRounds(); } }))] : null),
    h('div', { class: 'card', style: { background: 'var(--surface-2)' } }, roundDetail(run.rounds[focus - 1]))));
  if (left !== null) strip.scrollLeft = left;
  else {
    const active = strip.children[focus - 1];
    if (active && active.scrollIntoView) strip.scrollLeft = Math.max(0, active.offsetLeft - strip.offsetLeft - 40);  // both measured from the page
  }
}

// ------------------------------------------------------------------ spend and console
const NAMES = { proposer: 'Proposer', student: 'Students', judge: 'Judge' };

// One tile: what a role or a model used. The cost leads when it is known (the workflow's prices, or what Claude
// Code reported); the tokens are always there.
function spendTile(title, item) {
  const calls = Number(item.calls) || 0;
  const low = item.unreported || item.lower_bound;
  const cost = known(item.cost);
  return h('div', { class: 'tile' },
    h('div', { class: 'tile-label' }, `${title} · ${count(calls, 'call')}${item.running ? ', ' + item.running + ' running' : ''}`),
    h('div', { class: 'tile-value' }, (low ? 'at least ' : '') + (cost ? fmt.money(item.cost) : fmt.compact(item.total) + ' tokens')),
    h('div', { class: 'tile-sub' }, (cost ? `${fmt.compact(item.total)} tokens: ` : 'tokens: ') + `${fmt.compact(item.input)} in (${fmt.percent(item.input ? (item.cached || 0) / item.input : 0)} cached), ${fmt.compact(item.output)} out`
      + (known(item.seconds) && item.seconds ? ` · ${fmt.seconds(item.seconds)} of calls` : '')));
}

function spendTiles() {
  const roles = spend && spend.roles && typeof spend.roles === 'object' ? spend.roles : {};
  if (!Object.keys(roles).length) return h('p', { class: 'small muted' }, 'No model call has been recorded for this run yet.');
  const order = ['proposer', 'student', 'judge'].filter((role) => roles[role]);
  // Calls the totals cannot fully include: no usage on record at all, or only a lower bound.
  const gaps = [];
  const why = new Set();
  for (const role of order) {
    const item = roles[role];
    const call = { proposer: 'proposer', student: 'student', judge: 'judge' }[role] + ' call';
    if (item.unreported) {
      gaps.push(`${count(item.unreported, call)} with no recorded usage`);
      why.add('A call that was stopped or failed before its totals were written has no usage on record.');
    }
    if (item.lower_bound) {
      gaps.push(`${count(item.lower_bound, call)} with a lower bound only`);
      why.add('A lower bound is the sum of what a cut-off session had reported before it ended.');
    }
  }
  // The students' models one by one, first student first; the proposer's and the judge's models are their roles.
  const models = spend.models && typeof spend.models === 'object' ? Object.entries(spend.models) : [];
  const students = models.filter(([, item]) => item && item.roles && item.roles.student)
    .sort((a, b) => (a[1].student || 9) - (b[1].student || 9) || a[0].localeCompare(b[0]));
  const total = spend.total && known(spend.total.cost) ? spend.total : null;
  return h('div', { class: 'stack' },
    total ? h('p', { class: 'small' }, h('strong', null, `${total.unreported || total.lower_bound ? 'At least ' : ''}${fmt.money(total.cost)} so far`),
      h('span', { class: 'muted' }, ` over ${count(total.calls || 0, 'call')}, at the prices in the workflow (Claude Code's own reported cost where it gave one).`)) : null,
    h('h3', null, 'By role'),
    h('div', { class: 'tiles' }, order.map((role) => spendTile(NAMES[role], roles[role]))),
    students.length ? [h('h3', null, 'By student model'),
      h('div', { class: 'tiles' }, students.map(([name, item]) => spendTile(`${item.student ? `Student ${item.student}: ` : ''}${name}`, item)))] : null,
    gaps.length ? note('warn', h('strong', null, 'The true totals are higher. '), `Not fully counted: ${gaps.join(', ')}. ${[...why].join(' ')}`,
      h('div', { class: 'row' }, button({ label: 'See these calls', icon: 'ledger', small: true, tip: 'Open the LLM ledger, which marks the calls without recorded usage and those with a lower bound.', onClick: () => navigate('ledger') }))) : null);
}

async function loadSpend(force) {
  if (!configPath() || (!force && Date.now() - spendAt < (isLive() ? 6000 : 30000))) return;
  spendAt = Date.now();
  const mine = (spendRequest += 1);
  const requested = configPath();
  try {
    const answer = await get('/api/spend', { config: requested });
    if (mine !== spendRequest || requested !== configPath()) return;  // A newer request, or another workflow file, has taken over.
    spend = answer;
    if (parts && changed('spend', spend)) replace(parts.spend, spendTiles());
  } catch (error) { /* shown elsewhere */ }
}

async function loadConsole() {
  if (!parts) return;
  if (consoleBusy) { consoleAgain = true; return; }
  consoleBusy = true;
  try {
    await readConsole(parts);
  } finally {
    consoleBusy = false;
  }
  if (consoleAgain) {
    consoleAgain = false;
    loadConsole();
  }
}

async function readConsole(page) {
  let found;
  try {
    found = (await get('/api/jobs')).jobs;
  } catch (error) { return; }
  if (parts !== page) return;  // The page was left while the request was on its way.
  jobs = found.filter((job) => !job.config || job.config === configPath() || ['tests', 'judge-tests', 'setup'].includes(job.kind));
  const latest = jobs[0];
  if (!latest) {
    if (page.pre !== null) replace(page.console, h('p', { class: 'small muted' }, 'Nothing has been started from this page yet. Output of Check setup and of the search appears here.'));
    page.pre = null;
    return;
  }
  if (!consoleJob || !jobs.some((job) => job.id === consoleJob) || (latest.status === 'running' && consoleJob !== latest.id && page.follow)) {
    consoleJob = latest.id;
    consoleOffset = 0;
    consoleText = '';
  }
  const wanted = consoleJob;
  const from = consoleOffset;
  let log;
  try {
    log = await get('/api/job/log', { id: wanted, offset: from });
  } catch (error) { return; }
  if (parts !== page || consoleJob !== wanted || consoleOffset !== from) return;  // Left, or another job was chosen meanwhile.
  if (log.offset < from) {  // The log is shorter than what was read: start over from its beginning.
    consoleOffset = 0;
    consoleText = '';
    consoleAgain = true;
    return;
  }
  const whole = !page.pre || page.shown !== wanted || !consoleText || consoleText.length + log.text.length > 200000;
  consoleText = (consoleText + log.text).slice(-200000);
  consoleOffset = log.offset;
  drawConsole(page, jobs.find((item) => item.id === wanted), whole ? null : log.text);
}

// Keeps the same <pre> and adds to it, so a reader who scrolled up stays where they are; only a view
// that is at the end follows the new output.
function drawConsole(page, job, added) {
  if (!page.pre) {
    page.picker = h('div');
    page.status = h('div', { class: 'row' });
    page.command = h('span', { class: 'tiny muted mono truncate', style: { maxWidth: '50%' } });
    page.pre = h('pre', { class: 'console', tabindex: '0', 'aria-label': 'Console output' });
    page.shown = null;
    signatures.consoleJobs = signatures.consoleStatus = null;
    replace(page.console, h('div', { class: 'spread' }, h('div', { class: 'row' }, page.picker, page.status), page.command), page.pre);
  }
  if (changed('consoleJobs', [jobs.slice(0, 25).map((item) => [item.id, item.title, item.started_at]), consoleJob])) {
    replace(page.picker, h('select', { 'aria-label': 'Which job to show', style: { width: 'auto', maxWidth: '100%' },
      tip: 'Choose which started job to show the console output of.',
      onchange: (event) => { consoleJob = event.target.value; consoleOffset = 0; consoleText = ''; page.follow = false; loadConsole(); } },
    jobs.slice(0, 25).map((item) => h('option', { value: item.id, selected: item.id === consoleJob }, `${fmt.time(item.started_at)}  ${item.title}`))));
  }
  const status = { running: ['accent live', 'running'], stopping: ['warn', 'stopping'], finished: ['good', 'finished'], failed: ['bad', `failed (exit ${job.exit_code})`], stopped: ['warn', 'stopped'], lost: ['warn', 'status unknown'], ended: ['', 'ended'] }[job.status] || ['', job.status];
  if (changed('consoleStatus', [job.id, job.status, job.exit_code])) replace(page.status, badge(status[1], status[0]), h('span', { class: 'tiny muted' }));
  page.status.lastChild.textContent = job.ended_at ? fmt.seconds(job.ended_at - job.started_at) : elapsed(job.started_at);
  page.command.textContent = job.command_line;
  const pre = page.pre;
  const atEnd = pre.scrollTop + pre.clientHeight >= pre.scrollHeight - 30;
  if (added === null) pre.textContent = consoleText || '(no output yet)';
  else if (added) pre.append(added);
  if (atEnd || page.shown !== job.id) pre.scrollTop = pre.scrollHeight;
  page.shown = job.id;
}

// ------------------------------------------------------------------ page
export async function render(container) {
  signatures = {};
  wasLive = isLive();
  parts = {
    goal: h('div'), actions: h('div'), figure: h('div'), now: h('div'), rounds: h('div', { class: 'stack' }), spend: h('div'), console: h('div', { class: 'stack' }), follow: true,
  };
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Overview'),
      h('p', null, 'What this run is aiming for, where it is right now, and what it has done so far. Everything is read from the run\'s files, so it is the same whether the search was started here or in a terminal.'))),
    h('div', { class: 'stack' },
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Goal'), h('p', null, 'What a search with this workflow file sets out to do, with which models, and how a winner is chosen.'))), parts.goal),
      h('section', { class: 'card stack' },
        h('div', { class: 'card-head', style: { marginBottom: '0' } }, h('div', null, h('h2', null, 'Workflow'), h('p', null, 'The loop the search repeats. The highlighted stage is where it is now.'))),
        parts.actions, parts.figure, parts.now),
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Rounds'), h('p', null, 'One card per round. Select one to see its problems, its harness and every evaluation.'))), parts.rounds),
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Spent so far'), h('p', null, 'What this run has used, by role and by student model.')),
        button({ label: 'Open the LLM ledger', icon: 'ledger', small: true, tip: 'See every call with its full prompt, reply, tokens and cost.', onClick: () => navigate('ledger') })), parts.spend),
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Console'), h('p', null, 'What run.py printed.'))), parts.console),
    ));
  update('state');
  update('plan');
  loadSpend(true);
}

export function update(topic) {
  if (!parts) return;
  const data = store.run;
  if (topic === 'config') { selected = null; signatures = {}; spend = null; consoleJob = null; replace(parts.spend); }
  if (changed('goal', [effectiveSettings(), store.plan, data && data.run && data.run.exists, inMemory(), fileFact('stand_ins')])) replace(parts.goal, goalCard());
  if (changed('actions', [isLive(), data && data.run && data.run.exists, data && data.run && data.run.current, data && data.run && data.run.paused, plannedRounds(), searchJob() && searchJob().status])) preserve(parts.actions, () => replace(parts.actions, actionBar()));
  const model = figureModel();
  if (changed('figure', model)) replace(parts.figure, workflowFigure(model));
  // The state carries a clock, so compare what would be shown: an unchanged panel stays as it is.
  const now = nowPanel();
  if (changed('now', now.outerHTML)) preserve(parts.now, () => replace(parts.now, now));
  if (changed('rounds', [data && data.run && data.run.rounds, isLive(), store.plan && store.plan.batches, costScope()])) drawRounds();
  if (topic === 'state' || topic === 'config') {
    // One more reading when the run stops being live, so the tiles end on its final figures.
    const live = isLive();
    const ended = topic === 'state' && wasLive && !live;
    wasLive = live;
    loadConsole();
    loadSpend(topic === 'config' || ended);
  }
}

export function dispose() {
  parts = null;
}
