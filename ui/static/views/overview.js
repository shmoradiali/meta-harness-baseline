// Overview: what the run is aiming for, where it is right now, and what it has done.

import { get, post } from '../api.js';
import { h, button, action, badge, note, replace, fmt, emptyState, preserve, activate, toast, reportError, openDialog, document_ } from '../ui.js';
import {
  store, startSearch, stopSearch, forceStopSearch, runCheck, runDemo, isLive, searchJob, effectiveSettings, routeOf, standIn,
  navigate, configPath, fileFact, BETWEEN_ROUNDS, refreshPlan, startAddProblems, stopAddProblems, forceStopAdded,
  pausingOf, pausingSearch, pausingAdded,
  addedIds, addedRecord, addedJob, addedOutside, addedRunning, addedOffer, outsideRoundOne, roundTwoStarted, interruptionText,
  startResearch, stopResearch, forceStopResearch, researchState, researchJob, pausingResearch, researcherLabel,
} from '../store.js';
import { workflowFigure } from '../diagram.js';
import { stackedBars, timeChart } from '../charts.js';
import {
  KINDS, tokensOf, tokenTip, liveText, silence, limitSummary, attributionSummary, limitConsequence, claudeSummary, weightsOf, weightsText,
  pauseReason, stoppedAtText,
} from '../usage.js';
import { openEvaluation, openCall, verdict, glyph, legend, modelCalls, episodeMemory, roleName } from './drawers.js';

let parts = null;
let selected = null;      // round the user is looking at; null follows the run
let signatures = {};
let consoleJob = null;
let consoleOffset = 0;
let consoleText = '';
let consoleBusy = false;  // one console request at a time: its text is appended to what is shown
let consoleAgain = false;
let jobs = [];
let usage = null;          // /api/usage: tokens, calls in flight, the weekly limit and the memory of the run
let usageAt = 0;
let usageRequest = 0;
let seriesAt = 0;
let episode = null;        // the harness run whose memory by role is shown: { solver, data }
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

// The pause the run is in (paused.json: {after_round, next_round, at, reason, interruption}) while no search works
// on it; null otherwise.
function pausedAt(run, live) {
  return !live && run && run.exists && run.paused && run.current && run.current.stage !== 'done' ? run.paused : null;
}

// A pause that an interruption made (the usage limit, an outage that lasted, a stop): the round that was in progress
// resumes, and the proposer does not write a new harness first.
const interruptedPause = (pause) => Boolean(pause && pause.reason === 'interrupted');

// What the Overview says about an interrupted run: why, that everything is saved, and what Continue does.
function interruptedText(pause) {
  return `Interrupted: ${interruptionText(pause)}. Everything is saved, including each goal's thread. Resume continues from here: round ${pause.next_round}.`;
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
// The base models a harness may call, default first: target, and target2 unless it is switched off (no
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
  const weights = known(student.price_input) ? `; token weights ${weightsText(weightsOf(student))}` : '';
  return `${student.model}: ${studentRoute(student, values)}, ${tools}${student.web_search === 'disabled' ? '' : ', web search'}${weights}`;
}

// The proposer's model and effort, with the ultracode switch of a Claude Code proposer.
const proposerLabel = (proposer) => `${proposer.model || 'not set'} · ${proposer.effort || ''}`
  + (proposer.backend === 'claude' && proposer.ultracode === true ? ' · ultracode' : '');

const percent = (value) => (known(value) ? `${Math.round(Number(value) * 100)}%` : '10%');

// The selection rule as run.select applies it, with this workflow's margins and scope: solved, then weighted
// tokens, then time, then memory (RAM).
export function selectionText(search) {
  const scope = search.cost_scope === 'all' ? 'on all problems' : 'on the problems each solved';
  const reuse = search.reevaluate_incumbent === true || search.reevaluate_incumbent === 'true'
    ? 'The incumbent is evaluated again on the same problems every round.'
    : 'The incumbent\'s earlier evaluations of the same problems are reused.';
  return `With equally many solved (more than zero): fewer weighted tokens ${scope} by more than ${percent(search.cost_margin)} wins; `
    + `with tokens within that margin, lower time by more than ${percent(search.time_margin)}; with both within their margins, `
    + `less memory (mean peak RAM) by more than ${percent(search.memory_margin)}. Otherwise the incumbent stays. ${reuse}`;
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
      cell(students.length > 1 ? 'Base models' : 'Base model', students.length ? students.map((student) => `${student.model} · ${student.effort || ''}`).join(' and ') : 'not set',
        students.map((student) => studentLine(student, values)).join('. ')),
      cell('Judge', `critic: ${judge.model || 'not set'} · ${judge.effort || ''}`,
        `${routeOf('judge', values)}; one call per proof (asked once more if its answer is unusable), no shell${judge.web_search === 'disabled' ? '' : ', web search'}. `
        + 'It passes the proof, passes it after fixing it, or rejects it'),
      cell('Selection', 'More solved, then fewer tokens, then faster, then less memory', selectionText(search)),
      cell('Limits per problem', Number(limits.max_calls) ? `${limits.max_calls} base model calls` : 'unlimited base model calls',
        [Number(limits.problem_timeout_seconds) ? `${fmt.seconds(limits.problem_timeout_seconds)} of active time per problem` : 'no time limit',
          Number(limits.problem_token_limit) ? `${fmt.compact(limits.problem_token_limit)} weighted tokens per problem` : 'no token limit',
          'a problem over a limit is stopped with no output, scored 0 and not judged',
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
      ? note('warn', h('strong', null, plan.resume.runner_only ? 'Only the runner code changed since this run started: '
        : plan.resume.new_problems ? 'Problems were added since this run started: ' : 'This run cannot be continued as things stand: '),
      (plan.resume.differences || []).slice(0, 5).join('; '),
      plan.resume.runner_only ? '. Continue asks you to accept the new code (the earlier rounds were evaluated with the old code).'
        : plan.resume.new_problems ? '. Continue asks you to include them: round 1 then also evaluates them (evaluations that exist are reused)'
          + ((plan.resume.parts || []).includes('source') ? ', and to accept the new runner code' : '') + '.'
          : '. ' + BETWEEN_ROUNDS,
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
    cost: decision.legacy ? (wins ? 'challenger won on an older rule' : 'incumbent kept on an older rule')
      : wins ? 'challenger used fewer tokens' : 'incumbent used fewer tokens',
    time: wins ? 'challenger faster' : 'incumbent faster',
    memory: wins ? 'challenger used less memory' : 'incumbent used less memory',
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
      label = interruptedPause(pause) ? `Interrupted in round ${pause.next_round} of ${rounds}: everything is saved, and Continue resumes round ${pause.next_round}.`
        : pause ? `Paused after round ${pause.after_round} of ${rounds}: Continue runs round ${pause.next_round}, where the proposer writes a new harness.`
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
      select: ['more solved wins', 'then tokens, time, memory'],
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
    edges: { batch: size ? `sample of ${size}` : 'whole set', scores: 'solved, tokens, time, memory' },
    loop: run && run.exists && run.current.stage !== 'done'
      ? `round ${run.current.round} of ${rounds}; the winner is the next incumbent`
      : `repeated for ${rounds} round${rounds === 1 ? '' : 's'}; the winner is the next incumbent`,
    caption: 'One round, left to right: take the problems, let the proposer write one new harness after reading the memory (round 1 copies the seed harness instead, '
      + 'when one is set), and run that challenger on the problems: the base models solve, the critic judges each proof (pass, pass with fix, or reject). '
      + (reevaluate ? 'The incumbent is run on the same problems again. ' : 'The incumbent\'s earlier results on the same problems are reused. ')
      + 'The challenger wins with more problems solved, then with fewer weighted tokens, then with a lower time, then with less memory; otherwise the incumbent stays. '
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
    if (interruptedPause(pause)) title = `Interrupted in round ${pause.next_round} of ${run.iterations}`;
    else if (pause) title = `Paused after round ${pause.after_round} of ${run.iterations}`;
    else if (!live) title = `Stopped in round ${run.current.round} of ${run.iterations}, during the ${seeding && stage === 'propose' ? 'seed' : stage} stage`;
    const pausing = live ? pausingSearch() : null;
    // run.py writes pausing.json as soon as it is asked to pause, by whoever or whatever asked: a Ctrl+C in a terminal, or a
    // call that met the usage limit, pauses the run without this page having sent anything.
    const asked = live && run.pausing ? run.pausing : null;
    if (asked) {
      title = `Pausing in round ${run.current.round} of ${run.iterations}`;
      lines.push(`Pausing: ${pauseReason(asked) || 'the run was asked to pause'}.`
        + (pausing ? '' : ' run.py is saving everything, each goal session\'s thread included, and will exit by itself; this page shows the run as paused when the run\'s own files say so.'));
    }
    if (pausing) {
      const taken = fmt.seconds(pausing.now - pausing.since);
      lines.push(pausing.late
        ? `Still pausing since ${fmt.time(pausing.since)} (${taken}): the project is saving its state, which usually takes under 90 seconds. The UI does nothing on its own: wait for it, or use Force stop above, which loses whatever it has not saved.`
        : `Pausing since ${fmt.time(pausing.since)} (${taken}): run.py is saving everything and will exit by itself. This page shows the run as paused when the run's own files say so.`);
    }
    if (interruptedPause(pause)) {
      // The usage limit, an outage that lasted or a stop: run.py saved everything and paused the whole run.
      lines.push(interruptedText(pause));
      const saved = (pause.interruption && pause.interruption.paused) || [];
      if (saved.length) lines.push(`${saved.length === 1 ? '1 problem was' : `${saved.length} problems were`} saved mid-way (${saved.slice(0, 6).join(', ')}${saved.length > 6 ? ', …' : ''}): each continues where it stopped, and a goal session in its thread.`);
      if (run.best) lines.push(`The best harness so far, ${run.best.harness}, is exported with its prompts to ${run.best.dir}.`);
      lines.push('Press Continue when you are ready (after a usage limit, once it is reset); it shows the planned model calls and asks before anything is sent. ' + BETWEEN_ROUNDS);
      if (pause.at) lines.push(`Paused at ${fmt.full(Date.parse(pause.at) / 1000)}.`);
    } else if (pause) {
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
          + (cell.state !== 'judging' && cell.calls ? `, ${count(cell.calls, 'base model call')} so far` : '')
          + (cell.state === 'judging' && cell.judge_attempts > 1 ? ', second attempt' : '')
          + (cell.activity ? ` (${cell.activity})` : '')
          + (cell.call_started ? `, ${elapsed(cell.call_started)} into the newest call` : cell.judge_started ? `, for ${elapsed(cell.judge_started)}` : '') + '.');
      }
      const saved = cells.filter((cell) => cell.paused).length;
      const stopped = cells.filter((cell) => cell.interrupted && !cell.paused).length;
      if (saved) {
        lines.push((saved === 1 ? '1 evaluation was paused mid-way and is shown below as paused. ' : `${saved} evaluations were paused mid-way and are shown below as paused. `)
          + `Resume continues ${saved === 1 ? 'it' : 'them'} where ${saved === 1 ? 'it' : 'they'} stopped, not from the start.`);
      }
      if (stopped) {
        lines.push((stopped === 1 ? '1 evaluation was stopped before it finished and is shown below as interrupted, not as a failure. ' : `${stopped} evaluations were stopped before they finished and are shown below as interrupted, not as failures. `)
          + `${live ? 'The search repeats' : 'Resume repeats'} ${stopped === 1 ? 'it' : 'them'}.`);
      }
      const limited = cells.filter((cell) => cell.category === 'LIMIT_EXCEEDED').length;
      if (limited) {
        lines.push(`${limited === 1 ? '1 problem was' : `${limited} problems were`} stopped at the time or token limit with no output: scored 0 without a judge call, and not run again by Resume.`);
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
      named('cost', button({ label: 'Tokens used', icon: 'ledger', small: true, tip: 'Open the LLM ledger for this run: every call with its tokens by kind.', onClick: () => navigate('ledger') }))) : null);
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
  const busy = live ? (pausingSearch() ? 'The search is pausing: wait until it has finished saving.' : 'A search is running. Pause it first.') : false;
  const items = [
    named('check', action({ label: 'Check setup', icon: 'check', disabled: busy,
      tip: 'Run `run.py check`: load this workflow file, count the problems, check the seed harness and that the CLIs and the sandbox are there. Makes no model calls.',
      explain: 'Validates the workflow file, counts the problems and checks the seed harness, the CLIs and the sandbox. No model calls.', onClick: runCheck })),
  ];
  // Stop, Resume and Start take each other's place, so they share one name: focus stays on the main action.
  if (live) {
    const pausing = pausingSearch();
    if (pausing && pausing.forced) {
      items.push(named('main', action({ label: 'Force-stopping…', icon: 'clock', kind: 'danger',
        disabled: 'Force stop was asked for: the search and everything it started are being ended now.',
        tip: 'Force stop was asked for: the search and everything it started are being ended now.',
        explain: 'Force stop was asked for: run.py and every model process it started are being ended now. Continue resumes from the last saved state.',
        onClick: forceStopSearch })));
    } else if (pausing && pausing.late) {
      // The usual time to save is over. The UI has done nothing but pass on the interrupt: killing the run is the user's choice.
      items.push(named('main', action({ label: 'Force stop (unsaved work is lost)', icon: 'stop', kind: 'danger',
        tip: 'Kill run.py and every model process it started, now. You are asked to confirm first.',
        explain: `Still pausing: the project is saving its state, since ${fmt.time(pausing.since)} (it usually takes under 90 seconds). Nothing is done for you: keep waiting, or force-stop it and lose whatever it has not saved. Continue resumes from the last saved state.`,
        onClick: forceStopSearch })));
    } else if (pausing) {
      items.push(named('main', action({ label: 'Pausing…', icon: 'clock', kind: 'danger',
        disabled: 'The interrupt was sent. run.py is saving everything and exits by itself; there is nothing more to press.',
        tip: 'The interrupt was sent. run.py is saving everything and exits by itself.',
        explain: `Pause was sent at ${fmt.time(pausing.since)}. Saving everything: each goal session's thread, the working folders and the calls that finished. run.py exits by itself, usually within about 90 seconds; the UI only waits and shows it.`,
        onClick: stopSearch })));
    } else {
      items.push(named('main', action({ label: 'Pause (stop and save)', icon: 'stop', kind: 'danger',
        tip: 'Interrupt run.py once and let it save everything, goal threads included, and exit by itself. Finished work is kept; Continue resumes from there.',
        explain: 'Saves everything (goal threads included) and exits by itself, usually well under 90 seconds. Finished work is kept; Continue resumes from there. The UI never kills it for you.',
        onClick: stopSearch })));
    }
  } else if (pause) {
    items.push(named('main', action({ label: 'Continue', icon: 'play', kind: 'primary',
      tip: interruptedPause(pause) ? `Run \`run.py search --resume\`: round ${pause.next_round} resumes where it stopped.`
        : `Run \`run.py search --resume\`: round ${pause.next_round}, in which the proposer writes a new harness.`,
      explain: interruptedPause(pause) ? `${interruptedText(pause)} Shows the planned model calls and asks before anything is sent.`
        : `Paused after round ${pause.after_round}. Goes on with round ${pause.next_round}: the proposer writes a new harness. Shows the planned model calls and asks before anything is sent.`,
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
  // Collecting papers for a task, before a run. A running search is no reason to hold it back: its dialog warns.
  items.push(researchAction());
  items.push(named('demo', action({ label: 'Run offline demo', icon: 'flask', disabled: busy,
    tip: 'Run a complete search in a separate demo folder with local stand-in programs instead of models. Nothing is sent to a provider.',
    explain: 'Runs the whole loop in a separate folder with local stand-ins instead of models, so you can see every page filled in. Free.', onClick: runDemo })));
  items.push(named('settings', action({ label: 'Edit settings', icon: 'settings',
    tip: 'Open the Settings page for this workflow file.',
    explain: 'Models, efforts, problems, rounds, limits, selection, folders, judge and prompts.', onClick: () => navigate('settings') })));
  return h('div', { class: 'actions' }, items);
}

// ------------------------------------------------------------------ rounds
// What a role used: on the problems it solved (what selection compares by default), or on all of them.
// Weighted tokens, time, and the mean peak memory over the same problems.
function spent(totals, solved) {
  // A side that has scored no problem yet (or, compared on solved problems, solved none) has spent
  // nothing that counts: its recorded totals are 0 while its calls are still running.
  if (!totals || !Number(totals.scored) || (solved && !Number(totals.solved))) return null;
  const tokens = solved ? totals.tokens_weighted_solved : totals.tokens_weighted;
  const seconds = solved ? totals.seconds_solved : totals.seconds;
  return { tokens, seconds, memory: totals.memory_peak_mb };
}

function costScope() {
  const { values } = effectiveSettings();
  return ((values || {}).search || {}).cost_scope === 'all' ? 'all' : 'solved';
}

// The exact tokens of an evaluation's finished calls and the estimate of those in flight (/api/usage
// totals.evaluations, keyed by the last three parts of its folder), or null when /api/usage has none.
function evaluationUsage(cell) {
  const table = usage && usage.totals && usage.totals.evaluations;
  if (!table || !cell || !cell.dir) return null;
  const key = String(cell.dir).split(/[\\/]/).filter(Boolean).slice(-3).join('/');
  return table[key] || null;
}

function soFarText(item) {
  if (!item) return '';
  const flight = item.in_flight || {};
  const done = item.calls - (item.running || 0);
  return (done > 0 ? `${fmt.compact(item.weighted)} weighted so far` : 'no call finished yet')
    + (flight.calls ? ` + ≥${fmt.compact(flight.total)} tokens in flight` : '');
}

// While a round runs: what its own evaluations (not the incumbent's reused ones) have used so far.
function roundSoFar(entry) {
  const cells = [...((entry.cells || {}).challenger || []), ...((entry.cells || {}).incumbent || []).filter((cell) => !cell.reused)];
  const items = cells.map(evaluationUsage).filter(Boolean);
  if (!items.length) return null;
  const sum = { calls: 0, running: 0, weighted: 0, in_flight: { calls: 0, total: 0 } };
  for (const item of items) {
    sum.calls += item.calls || 0;
    sum.running += item.running || 0;
    sum.weighted += item.weighted || 0;
    sum.in_flight.calls += (item.in_flight || {}).calls || 0;
    sum.in_flight.total += (item.in_flight || {}).total || 0;
  }
  return { text: soFarText(sum),
    tip: 'This round so far: the exact weighted tokens of its finished calls (base models and judge), and a lower bound of the calls still running, estimated from their event streams. The totals that selection compares appear once problems are scored.' };
}

// A caveat when an evaluation's memory sampling began well after it started (a monitor started late).
function lateMemory(entry) {
  const cells = [...((entry.cells || {}).challenger || []), ...((entry.cells || {}).incumbent || [])];
  const late = cells.filter((cell) => cell.memory_late);
  if (!late.length) return '';
  const worst = Math.max(...late.map((cell) => cell.memory_late));
  return `Memory sampling began up to ${fmt.seconds(worst)} after ${late.length === 1 ? 'one harness run' : late.length + ' harness runs'} of this round started: their peaks may be higher.`;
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
  const tokens = mine ? [fmt.compact(mine.tokens), theirs ? fmt.compact(theirs.tokens) : null].filter(Boolean).join(' vs ') : '';
  const time = mine ? [fmt.seconds(mine.seconds), theirs ? fmt.seconds(theirs.seconds) : null].filter(Boolean).join(' vs ') : '';
  const memory = mine && known(mine.memory) ? [fmt.mb(mine.memory), theirs && known(theirs.memory) ? fmt.mb(theirs.memory) : null].filter(Boolean).join(' vs ') : '';
  const challengerWon = result && entry.decision && entry.decision.winner === 'challenger';
  const sofar = result ? null : roundSoFar(entry);
  return h('button', {
    type: 'button', class: 'round' + (entry.state === 'pending' ? ' pending' : ''), 'aria-pressed': String(focus === entry.iteration), 'data-focus': 'round-' + entry.iteration,
    tip: entry.state === 'pending' ? `Round ${entry.iteration} has not started.` : `Show the problems, the harness and every evaluation of round ${entry.iteration}.`,
    onclick: () => { selected = entry.iteration; signatures.rounds = null; drawRounds(); },
  },
  h('div', { class: 'round-top' }, h('strong', null, `Round ${entry.iteration}`), badge(active ? labels[entry.state] : (result ? (entry.state === 'invalid' ? 'invalid' : 'complete') : entry.state === 'pending' ? 'not started' : isLive() ? labels[entry.state] : (store.run.run.paused && entry.iteration === store.run.run.current.round ? 'paused' : 'stopped')), kind)),
  h('div', { class: 'small' }, entry.harness ? [h('span', { class: 'mono' }, entry.harness), entry.incumbent ? h('span', { class: 'muted' }, ` vs ${entry.incumbent}`) : null] : h('span', { class: 'muted' }, 'no harness yet'),
    entry.seeded ? [' ', badge('seeded', 'info')] : null),
  entry.missing ? h('div', { class: 'tiny muted' }, 'files no longer in memory') : entry.unreadable ? h('div', { class: 'tiny muted' }, 'folder could not be read') : null,
  meter('challenger', totals.challenger, !result || challengerWon),
  meter('incumbent', totals.incumbent, result && !challengerWon),
  tokens ? h('div', { class: 'tiny muted', tip: (solvedScope ? 'On the problems each harness solved' : 'On all problems')
    + ', which selection compares: weighted tokens, then time, then the mean peak memory (RAM).'
    + (lateMemory(entry) ? ' ' + lateMemory(entry) : '') },
    `${tokens} weighted · ${time}${memory ? ' · ' + memory + (lateMemory(entry) ? ' (sampled late)' : '') : ''}${solvedScope ? ' on solved' : ''}`) : null,
  sofar ? h('div', { class: 'tiny muted', tip: sofar.tip }, sofar.text) : null,
  result ? h('div', { class: 'tiny' }, challengerWon ? badge('new incumbent', 'good', 'crown') : null, ' ', h('span', { class: 'muted' }, view.short)) :
    entry.evaluations ? h('div', { class: 'tiny muted' }, `${entry.scored} / ${entry.evaluations} scored`) : null);
}

function cellButton(cell, rounds) {
  const view = verdict(cell);
  const waiting = view.cls === 'wait' && !cell.interrupted;
  const sub = [];
  const tokens = tokensOf(cell);
  if (cell.state === 'scored') {
    sub.push(tokens ? fmt.compact(tokens.weighted) + ' weighted' : 'no token figures', fmt.seconds(cell.seconds));
    if (known(cell.memory_peak_mb)) sub.push(`peak ${fmt.mb(cell.memory_peak_mb)}${cell.memory_late ? ' (sampled late)' : ''}`);
    sub.push(modelCalls(cell.models) || `${count(cell.calls || 0, 'call')}`);
    if (cell.category === 'LIMIT_EXCEEDED') sub.push(stoppedAtText(cell.stopped_at));
    // Failed attempts that runtime tried again: normal when the evaluation went on to finish.
    if (cell.retries) sub.push(`${count(cell.retries, 'failed call')} retried`);
  } else if (cell.paused) {
    // Saved by a pause: Resume continues this very harness run, a goal in its thread.
    const why = pauseReason(cell.paused);
    sub.push(`paused${why ? ` (${why})` : ''}`, cell.calls ? count(cell.calls, 'base model call') : 'before a base model call');
    if (known(cell.active_seconds)) sub.push(`${fmt.seconds(cell.active_seconds)} active`);
  } else if (cell.interrupted) {
    // Stopped or cancelled work, which Resume repeats: not a failure of the harness or the judge.
    sub.push(cell.state === 'judging' ? 'stopped during judging' : cell.calls ? `stopped after ${count(cell.calls, 'base model call')}` : 'stopped before a base model call');
  } else if (cell.state === 'judging') {
    sub.push(`${tokens ? fmt.compact(tokens.weighted) + ' weighted · ' : ''}${fmt.seconds(cell.seconds)} to solve`);
    const judged = evaluationUsage(cell);
    if (judged && judged.in_flight && judged.in_flight.calls) sub.push(`judge: ≥${fmt.compact(judged.in_flight.total)} tokens in flight`);
    if (cell.activity) sub.push(cell.activity);
  } else if (cell.state === 'solving' && !cell.interrupted && evaluationUsage(cell)) {
    sub.push(soFarText(evaluationUsage(cell)));
    if (cell.activity) sub.push(cell.activity);
  } else if (cell.activity) sub.push(cell.activity);
  else if (cell.error) sub.push(fmt.short(cell.error, 70));
  else if (cell.state === 'solving' && cell.models) sub.push(modelCalls(cell.models));
  if (cell.state === 'solving' && cell.failed_calls && !cell.retrying) sub.push(`${count(cell.failed_calls, 'failed attempt')}, tried again`);
  if (cell.state === 'solving' && !cell.interrupted && known(cell.memory_mb)) sub.push(`${fmt.mb(cell.memory_mb)} now`);
  // Where a reused evaluation was made: the round of that harness, as challenger or incumbent.
  const from = cell.reused && cell.reused_from;
  const round = from ? (rounds.find((entry) => entry.harness === from.harness) || {}).iteration : null;
  const origin = from ? `reused from round ${round || '?'}${from.harness !== cell.harness || from.role !== 'challenger' ? ` (${from.harness}, as ${from.role})` : ''}` : '';
  return h('button', {
    type: 'button', class: 'cell s-' + view.cls + (cell.reused ? ' reused' : ''), 'aria-disabled': waiting ? 'true' : null, style: { cursor: waiting ? null : 'pointer' }, 'data-focus': `cell-${cell.role}-${cell.problem}`,
    tip: waiting ? 'This evaluation has not started.'
      : cell.paused ? `${cell.harness} on ${cell.problem} was paused mid-way; Resume continues it where it stopped. Open it to see what was saved.`
        : cell.interrupted ? `${cell.harness} on ${cell.problem} was stopped before it finished; Resume runs it again. Open it to see the attempts so far.`
        : `${cell.harness} on ${cell.problem}${origin ? ', ' + origin + ': run.py did not run it again' : ''}. `
          + (tokens ? tokenTip(tokens) + ' ' : '') + (known(cell.memory_peak_mb) ? `Peak memory ${fmt.mb(cell.memory_peak_mb)}. ` : '')
          + (cell.memory_late ? `Memory sampling began ${fmt.seconds(cell.memory_late)} after this harness run started: its peak may be higher. ` : '')
          + (cell.state === 'solving' && evaluationUsage(cell) ? 'So far: the exact weighted tokens of its finished calls, and a lower bound of those in flight. ' : '')
          + 'Open the verdict, the proof, the trajectory and every call.',
    onclick: () => { if (!waiting) openEvaluation(cell.dir); },
  }, h('span', { class: 'cell-top' }, glyph(view), view.label), h('small', null, sub.filter(Boolean).join(' · ') || ' '),
  origin ? h('small', { class: 'reused-from' }, origin) : null);
}

function totalsLine(totals, solvedScope) {
  if (!totals || !known(totals.problems)) return null;
  const part = spent(totals, solvedScope);
  const counts = [['pass', totals.pass], ['pass with fix', totals.pass_with_fix], ['rejected', totals.reject], ['harness failed', totals.harness_failures],
    ['stopped at the limit', totals.limit_exceeded]]
    .filter(([, value]) => value).map(([name, value]) => `${value} ${name}`).join(', ');
  return h('div', { class: 'small' },
    h('strong', null, `Solved ${totals.solved} of ${totals.problems}`), totals.recorded ? '' : ' so far',
    counts ? h('span', { class: 'muted' }, ` (${counts})`) : null,
    h('div', { class: 'tiny muted' }, part ? `${fmt.compact(part.tokens)} weighted tokens · ${fmt.seconds(part.seconds)}`
      + (known(part.memory) ? ` · ${fmt.mb(part.memory)} mean peak memory` : '') + ` ${solvedScope ? 'on solved problems' : 'in all'}; ${count(totals.calls || 0, 'call')}`
      : (Number(totals.scored) ? 'No problem solved: nothing to compare on solved problems' : 'No problem scored yet')));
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
  const marks = legend(['run', '…', 'in progress'], ['pause', '‖', 'paused mid-way; Resume continues it where it stopped'],
    ['wait', '‖', 'stopped before it finished; Resume repeats it']);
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
    h('p', { class: 'tiny muted' }, 'Inside a round, both sides are compared on the same problems: first by how many they solved, then by weighted tokens, then by time, then by memory (RAM).',
      selected ? [' ', named('follow', button({ label: 'Follow the run', small: true, kind: 'ghost', tip: 'Go back to showing whichever round is currently active.', onClick: () => { selected = null; signatures.rounds = null; drawRounds(); } }))] : null),
    h('div', { class: 'card', style: { background: 'var(--surface-2)' } }, roundDetail(run.rounds[focus - 1]))));
  if (left !== null) strip.scrollLeft = left;
  else {
    const active = strip.children[focus - 1];
    if (active && active.scrollIntoView) strip.scrollLeft = Math.max(0, active.offsetLeft - strip.offsetLeft - 40);  // both measured from the page
  }
}

// ------------------------------------------------------------------ problems added after the run started
// A run fixes its problem set when it starts. Problem files added to the folder afterwards are evaluated by `run.py
// add-problems` in a process of its own (round 1's harness on exactly those problems, while the search goes on, is
// paused or stopped), and Continue includes them in round 1. This card shows that process (run.added from the server,
// the job of this UI or the process started outside it) and, before it ran, what the folder holds that the run does not list.
const ADDED_BADGES = { running: ['running', 'accent live'], done: ['evaluated', 'good'], failed: ['failed', 'bad'], paused: ['paused', 'warn'], stopped: ['stopped', 'warn'], new: ['not evaluated yet', 'info'] };

// What the card shows, as plain data (its signature decides whether it is drawn again); null when there is nothing to say.
function addedModel() {
  const record = addedRecord();
  const offer = addedOffer();
  const running = addedRunning();
  const job = addedJob();
  const outside = addedOutside();
  // A record whose problems round 1 lists by now (a Continue included them) is history.
  const open = record ? outsideRoundOne(record.problems || []) : [];
  let state = null;
  if (running) state = 'running';
  else if (record && open.length) state = record.status;
  else if (offer) state = 'new';
  if (!state) return null;
  // A job that has only just started has not written its record yet: the one on disk is an earlier attempt's.
  const own = state !== 'running' || Boolean(record && record.running);
  const mine = own && record ? record.problems : [];
  const ids = state === 'new' ? offer.ids : mine.length ? mine : state === 'running' ? addedIds() : open;
  const pending = offer ? offer.ids.filter((id) => !(record && record.status === 'done' && (record.problems || []).includes(id))) : [];
  const data = store.run || {};
  return {
    state,
    ids,
    harness: (own && record && record.harness) || '',
    error: own && record ? record.error : null,
    // Why a paused evaluation of the added problems stopped (paused.json's interruption, as add-problems records it).
    interruption: state === 'paused' && own && record ? record.interruption : null,
    // run.py records an interrupt (Stop, Ctrl-C) as a failure with no words.
    interrupted: state === 'failed' && !record.error,
    scores: own && record ? record.scores : null,
    // When it began and, once it has ended, when (the clock of a running one runs on in place).
    since: state === 'new' ? null : (own && record ? epochOf(record.started) : null) || (job ? job.started_at : null),
    until: state === 'running' || !record ? null : epochOf(record.ended),
    pid: job ? job.pid : outside ? outside.pid : record ? record.pid : null,
    by: job ? 'ui' : outside ? 'outside' : '',
    // The pause asked of it, if any. `now` is left out: this is the card's signature, and it must not change on every poll.
    pausing: running ? ((asked) => (asked ? { since: asked.since, late: asked.late, forced: asked.forced } : null))(pausingAdded()) : null,
    // The rest of the added problems that a finished evaluation did not cover (files added since), and a refused start.
    rest: state === 'done' ? pending : [],
    offered: Boolean(offer),
    diagnosis: !running && data.added_diagnosis ? { summary: data.added_diagnosis.summary, hints: data.added_diagnosis.hints || [] } : null,
  };
}

const epochOf = (iso) => {
  const value = Date.parse(iso || '') / 1000;
  return Number.isFinite(value) ? value : null;
};

// Pause, then "Pausing…" while it saves, then (only once the usual time is over) Force stop, which asks before it kills anything.
function addedStopButton(model) {
  if (model.pausing && model.pausing.forced) {
    return named('added-stop', button({ label: 'Force-stopping…', icon: 'clock', small: true, kind: 'danger',
      disabled: 'Force stop was asked for: run.py add-problems and everything it started are being ended now.',
      tip: 'Force stop was asked for: run.py add-problems and everything it started are being ended now.', onClick: forceStopAdded }));
  }
  if (model.pausing && model.pausing.late) {
    return named('added-stop', button({ label: 'Force stop (unsaved work is lost)', icon: 'stop', small: true, kind: 'danger',
      tip: 'Still pausing: kill run.py add-problems and every model process it started, now. You are asked to confirm first.', onClick: forceStopAdded }));
  }
  if (model.pausing) {
    return named('added-stop', button({ label: 'Pausing…', icon: 'clock', small: true, kind: 'danger',
      disabled: 'The interrupt was sent. run.py add-problems is saving everything and exits by itself.',
      tip: 'The interrupt was sent. run.py add-problems is saving everything and exits by itself.', onClick: stopAddProblems }));
  }
  return named('added-stop', button({ label: 'Pause (stop and save)', icon: 'stop', small: true, kind: 'danger',
    tip: 'Interrupt run.py add-problems once and let it save everything and exit by itself. Finished evaluations are kept; the search of the run is not touched.', onClick: stopAddProblems }));
}

function addedBody(model) {
  const [label, kind] = model.interrupted ? ['interrupted', 'warn'] : ADDED_BADGES[model.state];
  const { since, until } = model;
  const many = model.ids.length !== 1;
  const them = many ? 'them' : 'it';
  const harness = model.harness || 'round 1\'s harness';
  const ids = h('span', { class: 'mono small' }, model.ids.join(', '));
  const start = (text, tip) => named('added-start', button({ label: text, icon: 'play', kind: 'primary', small: true, tip, onClick: startAddProblems }));
  const clock = since ? [h('span', { class: 'small muted' }, `started ${fmt.time(since)}`),
    h('span', { class: 'small muted', dataset: { since: String(since), until: until ? String(until) : '' } })] : [];
  let notice;
  if (model.state === 'running') {
    notice = note('info', h('strong', null, `Evaluating ${model.ids.length ? count(model.ids.length, 'added problem') : 'the added problems'} with ${harness} in a separate process. `),
      model.by === 'outside' ? 'It was started outside the UI (a terminal, say). ' : model.by === 'ui' ? 'It was started from this UI. ' : '',
      'It makes paid model calls in parallel with the run\'s own search (if one runs): the weekly-limit share below grows faster. A search cannot start, so Continue is not available, until it ends.',
      model.pausing ? h('div', { class: 'small' }, model.pausing.late
        ? `Still pausing since ${fmt.time(model.pausing.since)}: the project is saving its state. The UI does nothing on its own; wait for it, or force-stop it and lose whatever it has not saved.`
        : `Pausing since ${fmt.time(model.pausing.since)}: it is saving everything and exits by itself.`) : null,
      h('div', { class: 'row' }, model.by ? addedStopButton(model) : h('span', { class: 'tiny' }, 'A process holds the lock, but this UI cannot see which one, so it cannot stop it.')));
  } else if (model.state === 'done') {
    const scores = model.scores;
    notice = note('good', h('strong', null, `${count(model.ids.length, 'added problem')} evaluated${scores ? `: solved ${scores.solved} of ${scores.problems}` : ''}. `),
      `Continue will include ${them}: round 1 is reopened and completes over the whole problem set, reusing these evaluations, so nothing is run twice.`);
  } else if (model.state === 'paused') {
    notice = note('warn', h('strong', null, 'The evaluation of the added problems was paused'),
      model.interruption ? ` (${pauseReason(model.interruption)})` : '', '. Everything it finished is saved. Start it again to go on: it redoes only what is missing, and a goal goes on in its thread.',
      model.offered ? h('div', { class: 'row' }, start('Evaluate again', 'Run run.py add-problems again: only the evaluations that are missing are made.')) : null);
  } else if (model.state === 'failed') {
    notice = note(model.interrupted ? 'warn' : 'bad', h('strong', null, model.interrupted ? 'The evaluation of the added problems was interrupted. ' : 'The evaluation of the added problems failed. '),
      model.error ? fmt.short(model.error, 600) : 'It was stopped before it finished (Pause, or Ctrl-C in a terminal).',
      ' What it finished is kept; starting it again redoes only what is missing.',
      model.offered ? h('div', { class: 'row' }, start('Evaluate again', 'Run run.py add-problems again: only the evaluations that are missing are made.')) : null);
  } else if (model.state === 'stopped') {
    notice = note('warn', h('strong', null, 'The evaluation of the added problems stopped without finishing. '),
      `Its process${model.pid ? ` (PID ${model.pid})` : ''} is gone: it was stopped, or it died. What it finished is kept; starting it again redoes only what is missing.`,
      model.offered ? h('div', { class: 'row' }, start('Evaluate again', 'Run run.py add-problems again: only the evaluations that are missing are made.')) : null);
  } else {
    notice = note('info', h('strong', null, `${count(model.ids.length, 'problem')} ${many ? 'were' : 'was'} added to the problem folder after this run started. `),
      `Round 1 does not list ${them}. Continue includes ${them} after a confirmation (round 1 then also evaluates ${them}). `
      + 'To have them evaluated meanwhile, in parallel with the run\'s own search (it may be running or paused), evaluate them now.',
      model.offered ? h('div', { class: 'row' }, start('Evaluate the added problems now', 'Run run.py add-problems: round 1\'s harness is run on exactly these problems, in a process of its own. You confirm first.')) : null);
  }
  const rest = model.rest.length
    ? note('info', h('strong', null, `${count(model.rest.length, 'more problem')} ${model.rest.length === 1 ? 'was' : 'were'} added since: `), model.rest.join(', '), '. ',
      h('div', { class: 'row' }, start('Evaluate the added problems now', 'Run run.py add-problems: only the problems that were not evaluated yet are run.'))) : null;
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, badge(label, kind), ...clock),
    notice, rest,
    model.diagnosis ? note('bad', h('strong', null, 'The last attempt did not run: '), model.diagnosis.summary || 'see the console below',
      model.diagnosis.hints.length ? h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, model.diagnosis.hints.map((hint) => h('li', null, hint))) : null) : null,
    h('div', { class: 'small' }, h('strong', null, 'Problems: '), ids));
}

// ------------------------------------------------------------------ Start research
// The papers folder (proposer.papers_dir) filled for a task, before a run: `run.py research` moves its contents to the
// Trash, then one session of the researcher (the proposer's model) keeps the top sources there and writes index.md. The
// card shows this UI's newest research job on that folder and the newest record run.py research left (/api/state
// research), with Pause, Force stop and the files to read.
function researchAction() {
  const papers = ((store.context && store.context.paths) || {}).papers_dir || '';
  return named('research', action({ label: 'Start research', icon: 'search',
    disabled: researchJob() ? 'A research is running: the Research card below shows it, with Pause.'
      : !papers ? 'Set a papers folder first: Settings > Proposer > Research library.' : false,
    tip: 'Run `run.py research`: move the papers folder\'s contents to the Trash, then let the researcher collect papers for a task and write index.md. You confirm first.',
    explain: `Collects papers and libraries for a task, before a run: ${papers ? folderName(papers) + '/' : 'the papers folder'} goes to the Trash and is filled anew `
      + 'by one session of the proposer\'s model. Shows what it will do and asks first.',
    onClick: startResearch }));
}

// What the action bar shows of it: whether a research runs, and whether there is a papers folder at all.
const researchKey = () => [Boolean(researchJob()), Boolean(((store.context && store.context.paths) || {}).papers_dir)];

// What the card shows, as plain data (its signature decides whether it is drawn again); null when there is nothing to say.
function researchModel() {
  const state = researchState();
  if (!state || (!state.job && !state.record)) return null;
  const job = state.job;
  const running = Boolean(researchJob());
  const asked = running ? pausingResearch() : null;
  return {
    running,
    job: job ? { id: job.id, status: job.status, started: job.started_at, ended: job.ended_at } : null,
    // The job's own record (with no job, the newest one): an earlier research's record is not this job's result.
    record: state.own ? state.record : null,
    papers: state.papers_dir || '',
    index: state.index || null,
    // `now` is left out: this is the card's signature, and it must not change on every poll.
    pausing: asked ? { since: asked.since, late: asked.late, forced: asked.forced } : null,
    diagnosis: !running && state.diagnosis ? { summary: state.diagnosis.summary, hints: state.diagnosis.hints || [] } : null,
  };
}

const RESEARCH_BADGES = {
  running: ['running', 'accent live'], pausing: ['pausing', 'warn'], complete: ['finished', 'good'], warned: ['finished with warnings', 'warn'], paused: ['paused', 'warn'],
  failed: ['failed', 'bad'], stopped: ['stopped', 'warn'], lost: ['status unknown', 'warn'], ended: ['ended', ''], finished: ['ended', ''],
};

// Pause, then "Pausing…" while it writes its records, then (only once the usual time is over) Force stop, which asks first.
function researchStopButton(model) {
  if (model.pausing && model.pausing.forced) {
    return named('research-stop', button({ label: 'Force-stopping…', icon: 'clock', small: true, kind: 'danger',
      disabled: 'Force stop was asked for: run.py research and everything it started are being ended now.',
      tip: 'Force stop was asked for: run.py research and everything it started are being ended now.', onClick: forceStopResearch }));
  }
  if (model.pausing && model.pausing.late) {
    return named('research-stop', button({ label: 'Force stop (unsaved work is lost)', icon: 'stop', small: true, kind: 'danger',
      tip: 'Still pausing: kill run.py research and every model process it started, now. You are asked to confirm first.', onClick: forceStopResearch }));
  }
  if (model.pausing) {
    return named('research-stop', button({ label: 'Pausing…', icon: 'clock', small: true, kind: 'danger',
      disabled: 'The interrupt was sent. run.py research is writing its records and exits by itself.',
      tip: 'The interrupt was sent. run.py research is writing its records and exits by itself.', onClick: stopResearch }));
  }
  return named('research-stop', button({ label: 'Pause (stop and save)', icon: 'stop', small: true, kind: 'danger',
    tip: 'Interrupt run.py research once: it ends the researcher\'s session, writes its records and exits by itself. The papers folder keeps what was downloaded.',
    onClick: stopResearch }));
}

// A file of the research in a drawer: index.md rendered (with a switch to its exact text), or the exact prompt sent and answer.
async function showResearchFile(path, name, raw) {
  try {
    const data = await get('/api/file', { path });
    openDialog({ title: name, drawer: true, subtitle: data.path,
      body: h('div', { class: 'stack' },
        data.more ? note('info', `Showing the first ${fmt.bytes(data.text.length)} of ${fmt.bytes(data.size)}.`) : null,
        document_(data.text, { name, label: name, raw })) });
  } catch (error) {
    reportError(error);
  }
}

// Point the Console at a job's output and go there.
function showOutput(id) {
  consoleJob = id;
  consoleOffset = 0;
  consoleText = '';
  if (parts) {
    parts.follow = false;
    parts.console.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }
  loadConsole();
}

// A time as run.py records it: epoch seconds, or ISO text.
const whenOf = (value) => (typeof value === 'number' ? value : epochOf(value));

function researchBody(model) {
  const record = model.record;
  // The papers folder this record is about (the workflow file's, which may be spelled another way).
  const papers = (record && record.papers_dir) || model.papers;
  const warned = record && record.warnings && record.warnings.length ? record.warnings : [];
  let status = model.running ? (model.pausing ? 'pausing' : 'running') : (record && record.status) || (model.job ? model.job.status : '');
  if (status === 'complete' && (warned.length || !model.index)) status = 'warned';
  const [label, kind] = RESEARCH_BADGES[status] || [status || 'no result', ''];
  const since = model.job ? model.job.started : whenOf(record && record.started);
  const until = model.running ? null : (model.job && model.job.ended) || whenOf(record && record.finished);
  const clock = since ? [h('span', { class: 'small muted' }, `started ${fmt.time(since)}`),
    h('span', { class: 'small muted', dataset: { since: String(since), until: until ? String(until) : '' } })] : [];
  const files = record && record.files ? record.files.length : null;
  let notice;
  if (model.running) {
    notice = note('info', h('strong', null, 'Researching. '),
      `What was in ${papers} went to the Trash first, and the researcher is filling it anew; what run.py research prints is in the Console below, and Call page shows what the session does now.`,
      model.pausing ? h('div', { class: 'small' }, model.pausing.late
        ? `Still pausing since ${fmt.time(model.pausing.since)}: it is writing its records. The UI does nothing on its own; wait for it, or force-stop it and lose whatever it has not saved.`
        : `Pausing since ${fmt.time(model.pausing.since)}: it ends the session, writes its records and exits by itself.`) : null);
  } else if (record && record.status === 'complete') {
    notice = note(model.index && !warned.length ? 'good' : 'warn',
      h('strong', null, `Research finished${files !== null ? `: ${files} ${files === 1 ? 'file' : 'files'} in ${papers}` : ''}. `),
      model.index ? 'index.md summarizes the sources kept and ranks them.'
        : `${papers} holds no index.md: the researcher did not write one. Its final message and the CLI's messages (buttons below) may say why.`);
  } else if (record && record.status === 'paused') {
    notice = note('warn', h('strong', null, 'Research paused'), record.reason ? `: ${record.reason}` : '', '. ',
      'The papers folder keeps what was downloaded so far. A research is not continued: Start research again to redo it (it first moves the papers folder\'s contents to the Trash).');
  } else if (record && record.status === 'failed') {
    notice = note('bad', h('strong', null, 'Research failed: '), record.error || 'see the Console below',
      '. The papers folder keeps whatever was downloaded before; Start research again to redo it. Its final message, the warnings and the call page may say why.');
  } else if (record && record.status) {
    notice = note('bad', h('strong', null, `Research ended: ${record.status}. `), record.reason || record.error || '');
  } else if (model.diagnosis) {
    notice = note('bad', h('strong', null, 'The research did not finish: '), model.diagnosis.summary || 'see the Console below',
      model.diagnosis.hints.length ? h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, model.diagnosis.hints.map((hint) => h('li', null, hint))) : null);
  } else {
    notice = note('warn', h('strong', null, 'No result. '), 'This research left no result.json: it may still be running outside this UI, or its process ended before it could write one.');
  }
  const buttons = [
    model.running ? researchStopButton(model) : null,
    model.index ? named('research-index', button({ label: 'Open index.md', icon: 'file', small: true, tip: `Show ${model.papers}/index.md: the sources kept, ranked.`,
      onClick: () => showResearchFile(model.index, 'index.md', false) })) : null,
    record && record.prompt ? named('research-prompt', button({ label: 'Prompt sent', icon: 'eye', small: true, kind: 'ghost',
      tip: 'Show the exact prompt this research sent (call-001/prompt.txt in its records).', onClick: () => showResearchFile(record.prompt, 'prompt.txt', true) })) : null,
    record && record.response ? named('research-answer', button({ label: 'Answer', icon: 'eye', small: true, kind: 'ghost',
      tip: 'Show the researcher\'s final answer (call-001/response.txt in its records).', onClick: () => showResearchFile(record.response, 'response.txt', true) })) : null,
    record && record.stderr ? named('research-stderr', button({ label: 'CLI messages', icon: 'eye', small: true, kind: 'ghost',
      tip: 'Show what the CLI printed besides its answer (call-001/stderr.txt): its warnings, and why it stopped.', onClick: () => showResearchFile(record.stderr, 'stderr.txt', true) })) : null,
    record && record.reasoning ? named('research-reasoning', button({ label: 'Reasoning', icon: 'eye', small: true, kind: 'ghost',
      tip: 'Show the reasoning summary the CLI reported (call-001/reasoning.md).', onClick: () => showResearchFile(record.reasoning, 'reasoning.md', true) })) : null,
    record && record.call_warnings ? named('research-warnings', button({ label: 'Call warnings', icon: 'eye', small: true, kind: 'ghost',
      tip: 'Show what went wrong in the session without failing it (call-001/warnings.json): denied actions, sub-agent errors, background work killed before it finished or that failed.',
      onClick: () => showResearchFile(record.call_warnings, 'warnings.json', true) })) : null,
    record && record.call ? named('research-call', button({ label: 'Call page', icon: 'ledger', small: true, kind: 'ghost',
      tip: 'Open the researcher\'s call: the prompt sent, every event of the session so far (searches, downloads, sub-agents), its tokens and its files. The LLM ledger lists it under Everything in memory.',
      onClick: () => openCall(record.call) })) : null,
    model.job ? named('research-output', button({ label: 'Output', icon: 'list', small: true, kind: 'ghost',
      tip: 'Show what run.py research printed, in the Console below.', onClick: () => showOutput(model.job.id) })) : null,
  ].filter(Boolean);
  const researcher = record && record.researcher && record.researcher.model ? `researcher ${researcherLabel(record.researcher)}` : '';
  // What went to the Trash before the session started (trash.json), and what run.py research warned about (result.json).
  const trash = record && record.trash;
  const moved = !trash ? null : trash.error ? `Moving the papers folder's contents to the Trash failed: ${trash.error}`
    : trash.moved.length ? `Moved to ${trash.destination || 'the Trash'} first: ${trash.moved.join(', ')}.` : 'Nothing was moved to the Trash: the papers folder held nothing but .gitkeep.';
  // The session's final message: what it did, or why it stopped short (result.json final_message).
  const said = record && !model.running && record.final_message ? record.final_message.trim() : '';
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, badge(label, kind), ...clock),
    notice,
    warned.length ? note('warn', h('strong', null, 'run.py research warned: '), warned.join('; ')) : null,
    said ? h('div', { class: 'small' }, h('strong', null, 'The researcher\'s final message: '), fmt.short(said, 600)) : null,
    moved ? h('div', { class: 'small' }, moved) : null,
    record && record.task ? h('div', { class: 'small' }, h('strong', null, 'Task: '), fmt.short(record.task, 400)) : null,
    record && (record.keep_top || researcher) ? h('div', { class: 'small' }, [record.keep_top ? `Keeps the top ${record.keep_top}` : '', researcher].filter(Boolean).join(' · ')) : null,
    buttons.length ? h('div', { class: 'row' }, buttons) : null,
    record ? h('div', { class: 'tiny muted mono', style: { overflowWrap: 'anywhere' } }, `Records: ${record.dir}`) : null);
}

// The clocks of the cards (how long it ran or has been running) are kept current in place: redrawing a card on every poll
// would replace its buttons between a press and the release.
function tickClocks() {
  if (!parts) return;
  for (const element of [...parts.added.querySelectorAll('[data-since]'), ...parts.research.querySelectorAll('[data-since]')]) {
    const since = Number(element.dataset.since);
    const until = element.dataset.until ? Number(element.dataset.until) : null;
    element.textContent = ` · ${until ? 'took' : 'running for'} ${fmt.seconds(Math.max(0, (until || (store.run ? store.run.now : Date.now() / 1000)) - since))}`;
  }
}

// The problem folder can change under the page (files copied in): run.py is asked again, at most once a minute, while
// problems could still join the run (it exists and round 2 has not started).
let plannedAt = 0;
function watchProblems(force) {
  const run = store.run && store.run.run;
  if (!configPath() || !run || !run.exists || roundTwoStarted()) return;
  if (!force && Date.now() - plannedAt < 60000) return;
  plannedAt = Date.now();
  refreshPlan().catch(() => {});
}

// ------------------------------------------------------------------ tokens, weekly limit and memory (live)
const NAMES = { proposer: 'Proposer', student: 'Base models', judge: 'Judge' };

// The exact tokens of the calls that have figures; the live estimate of the calls in flight is kept apart.
function usageTile(title, item) {
  const calls = Number(item.calls) || 0;
  const low = item.unreported || item.lower_bound;
  const flight = item.in_flight || {};
  return h('div', { class: 'tile', tip: tokenTip(item, low ? 'At least: ' : '') },
    h('div', { class: 'tile-label' }, `${title} · ${count(calls, 'call')}${item.running ? ', ' + item.running + ' running' : ''}`),
    h('div', { class: 'tile-value' }, (low ? '≥ ' : '') + fmt.compact(item.weighted), h('small', { class: 'muted', style: { fontSize: '0.8rem', fontWeight: '500' } }, ' weighted')),
    h('div', { class: 'tile-sub' }, `${fmt.compact(item.total)} tokens: ${fmt.compact(item.fresh_input)} fresh, ${fmt.compact(item.cached_input)} cached input, `
      + `${fmt.compact(item.output)} visible output, ${fmt.compact(item.reasoning)} reasoning`
      + (known(item.seconds) && item.seconds ? ` · ${fmt.seconds(item.seconds)} of calls` : '')),
    flight.calls ? h('div', { class: 'tile-sub' }, `+ in flight (estimate): at least ${fmt.compact(flight.total)} tokens in ${count(flight.calls, 'call')}`) : null);
}

// One table of totals (by role, model, harness or problem): every kind of token, the weighted tokens, and the
// calls in flight apart.
function detailTable(title, entries, label) {
  if (!entries.length) return null;
  return h('div', { class: 'stack' }, h('h3', null, title),
    h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, label), h('th', { class: 'num' }, 'Calls'),
        KINDS.map((kind) => h('th', { class: 'num', tip: kind.tip }, kind.label)), h('th', { class: 'num' }, 'Total'),
        h('th', { class: 'num', tip: 'Each kind of token counted with its base model\'s token weight: what the selection rule compares.' }, 'Weighted'),
        h('th', { class: 'num', tip: 'Calls still running: a lower bound estimated from their event streams, not in the columns to the left.' }, 'In flight (estimate)'))),
      h('tbody', null, entries.map(([name, item]) => h('tr', null,
        h('td', { class: 'mono small' }, name), h('td', { class: 'num' }, fmt.int(item.calls)),
        KINDS.map((kind) => h('td', { class: 'num' }, fmt.compact(item[kind.key]))),
        h('td', { class: 'num' }, fmt.compact(item.total)), h('td', { class: 'num' }, h('strong', null, fmt.compact(item.weighted))),
        h('td', { class: 'num muted' }, item.in_flight && item.in_flight.calls ? `≥ ${fmt.compact(item.in_flight.total)} (${item.in_flight.calls})` : '-')))))));
}

function inFlightTable(calls) {
  if (!calls.length) return null;
  const now = store.run ? store.run.now : Date.now() / 1000;
  return h('div', { class: 'stack' },
    h('h3', null, `In flight now (${calls.length})`),
    h('p', { class: 'small muted' }, 'Exact figures exist only once a call ends: Codex reports its tokens when its turn completes, which can be hours later. '
      + 'Until then each call shows a lower bound estimated from its event stream: every model step sends the prompt and the session so far again, '
      + 'so the input is counted per step (the characters of the prompt, of what the model wrote and of what tools returned to it, about 3.5 per token; most of it is read from the cache). '
      + 'Claude Code also reports the usage of each request as it goes. A call whose CLI has printed nothing has no estimate: it is marked, and after two minutes flagged as a possible startup stall.'),
    h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Problem'), h('th', null, 'Call'), h('th', null, 'Model'), h('th', { class: 'num' }, 'Running for'), h('th', null, 'So far'), h('th', null, 'Latest activity'))),
      h('tbody', null, calls.map((call) => h('tr', { class: 'clickable' + ((silence(call.live, call.started, now) || {}).stalled ? ' warn-row' : ''), tabindex: '0', tip: 'Open this call: its prompt and its event stream so far.', ...activate(() => openCall(call.id)) },
        h('td', { class: 'mono small' }, call.problem || call.harness || '-'),
        h('td', { class: 'small' }, `${roleName(call.kind || '').toLowerCase()}${call.sub ? ' · ' + call.sub : ''}`),
        h('td', { class: 'small' }, call.model || '-'),
        h('td', { class: 'num' }, Number.isFinite(call.elapsed) ? fmt.seconds(call.elapsed) : call.started ? fmt.seconds(Math.max(0, now - call.started)) : '-'),
        h('td', { class: 'small' }, liveText(call.live, call.started, now)),
        h('td', { class: 'small muted' }, fmt.short(call.activity || '', 90))))))));
}

function usagePanel() {
  const totals = usage && usage.totals;
  const total = totals && totals.total;
  if (!total || !total.calls) return h('p', { class: 'small muted' }, 'No model call has been recorded for this run yet.');
  const roles = totals.roles || {};
  const order = ['proposer', 'student', 'judge'].filter((role) => roles[role]);
  const gaps = [];
  const why = new Set();
  for (const role of order) {
    const item = roles[role];
    const call = { proposer: 'proposer', student: 'base model', judge: 'judge' }[role] + ' call';
    if (item.unreported) {
      gaps.push(`${count(item.unreported, call)} with no recorded usage`);
      why.add('A call that was stopped or failed before its totals were written has no usage on record.');
    }
    if (item.lower_bound) {
      gaps.push(`${count(item.lower_bound, call)} with a lower bound only`);
      why.add('A lower bound is the sum of what a cut-off session had reported before it ended.');
    }
  }
  const models = Object.entries(totals.models || {});
  const students = models.filter(([, item]) => item && item.roles && item.roles.student)
    .sort((a, b) => (a[1].student || 9) - (b[1].student || 9) || a[0].localeCompare(b[0]));
  const flight = total.in_flight || {};
  const exact = total.calls - (total.running || 0) - (total.unreported || 0);
  const open = Boolean(view.detail);
  return h('div', { class: 'stack' },
    h('p', { class: 'small' }, h('strong', null, `${total.unreported || total.lower_bound ? 'At least ' : ''}${fmt.compact(total.weighted)} weighted tokens`),
      ` (${fmt.compact(total.total)} tokens) from ${count(exact, 'finished call')} with figures. `,
      h('span', { class: 'muted' }, 'Weighted tokens count each kind of token with its base model\'s token weight; the selection rule compares them.')),
    flight.calls ? note('info', h('strong', null, 'In flight (estimate): '),
      `at least ${fmt.compact(flight.total)} tokens in ${count(flight.calls, 'running call')}, not in the figures above. `
      + 'They become exact when each call ends.') : null,
    h('h3', null, 'By role'),
    h('div', { class: 'tiles' }, order.map((role) => usageTile(NAMES[role], roles[role]))),
    students.length ? [h('h3', null, 'By base model'),
      h('div', { class: 'tiles' }, students.map(([name, item]) => usageTile(`${item.student ? `Base model ${item.student}: ` : ''}${name}`, item)))] : null,
    stackedBars({ title: 'Tokens by role', subtitle: 'Finished calls, by kind of token. Hover a bar or switch to the table for every number.', firstHeader: 'Role',
      series: KINDS, rows: order.map((role) => ({ label: NAMES[role], values: roles[role] })) }),
    h('details', { open: open ? true : null, ontoggle: (event) => { view.detail = event.target.open; } },
      h('summary', { style: { cursor: 'pointer', fontWeight: '600' } }, 'Tokens in detail: by role, by model, by harness and by problem'),
      h('div', { class: 'stack', style: { marginTop: '10px' } },
        detailTable('By role', order.map((role) => [NAMES[role], roles[role]]), 'Role'),
        detailTable('By model', models, 'Model'),
        detailTable('By harness', Object.entries(totals.harnesses || {}), 'Harness'),
        detailTable('By problem', Object.entries(totals.problems || {}), 'Problem'))),
    inFlightTable((usage.in_flight || []).filter((call) => call.live)),
    gaps.length ? note('warn', h('strong', null, 'The true totals are higher. '), `Not fully counted: ${gaps.join(', ')}. ${[...why].join(' ')}`,
      h('div', { class: 'row' }, button({ label: 'See these calls', icon: 'ledger', small: true, tip: 'Open the LLM ledger, which marks the calls without recorded usage and those with a lower bound.', onClick: () => navigate('ledger') }))) : null);
}

const view = { detail: false };

// The weekly limit (D5): the Codex account's window and the run's history of readings, and Claude Code's own report.
function limitsPanel() {
  const limits = usage && usage.limits;
  const now = (usage && usage.now) || Date.now() / 1000;
  const summary = limitSummary(limits, now);
  const used = summary.used;
  const claude = claudeSummary(limits && limits.claude);
  const who = attributionSummary(limits, now);
  return h('div', { class: 'stack' },
    waitingNote(),
    h('div', { class: 'meter lead', style: { gridTemplateColumns: '1fr 120px' }, tip: summary.headline },
      h('div', { class: 'meter-track' }, h('div', { class: 'meter-fill', style: { width: Math.max(0, Math.min(100, used || 0)) + '%' } })),
      h('b', null, used === null ? 'not available' : `${fmt.points(used)} used`)),
    h('p', { class: 'small' }, h('strong', null, summary.headline)),
    h('ul', { class: 'small', style: { margin: '0', paddingLeft: '1.2em' } }, summary.lines.map((line) => h('li', null, line))),
    summary.warnings.map((text) => note('warn', h('strong', null, 'Weekly limit: '), text, limitConsequence(limits))),
    who ? h('div', { class: 'stack' }, h('h3', null, 'Who used it since the run started (estimate)'),
      who.louder ? note('info', who.louder) : null,
      h('ul', { class: 'small', style: { margin: '0', paddingLeft: '1.2em' } }, who.lines.map((line) => h('li', null, line))),
      who.others.length ? h('details', null, h('summary', { style: { cursor: 'pointer' }, class: 'small' }, 'Other Codex sessions, by kind'),
        h('ul', { class: 'small muted', style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, who.others.map((line) => h('li', null, line)))) : null) : null,
    claude ? h('p', { class: 'small' }, claude) : null,
    limits && limits.history && limits.history.length > 1
      ? timeChart({ title: 'Weekly limit used', subtitle: 'Points of the Codex weekly window over this run (account-wide), from the run\'s monitor.',
        series: [{ key: 'used_percent', label: 'Used', color: 'var(--series-1)' }], points: limits.history, format: (value) => `${Math.round(value)}%`, max: 100 })
      : null);
}

// Calls that failed for a reason that may pass and are tried again (the runner's waiting.json), for a few minutes only.
function waitingNote() {
  const waiting = usage && usage.waiting;
  if (!waiting || !waiting.calls || !waiting.calls.length) return null;
  const now = usage.now || Date.now() / 1000;
  const many = waiting.calls.length !== 1;
  return note('warn', h('strong', null, `Retrying: ${count(waiting.calls.length, 'call')} failed for a reason that may pass and ${many ? 'are' : 'is'} tried again. `),
    `Since ${fmt.time(waiting.since)}${waiting.next_check ? `; next try ${fmt.time(waiting.next_check)}` : ''}. The time spent waiting counts neither against the problems' time limits nor as their time. `,
    'If the failure lasts about 15 minutes, or when the usage limit is reached, the whole run pauses with everything saved and Continue resumes it. ',
    waiting.retry_now ? 'Retry now was asked for; the run picks it up within a second or two.' : '',
    h('ul', { class: 'small', style: { margin: '6px 0', paddingLeft: '1.2em' } }, waiting.calls.slice(0, 12).map((call) => h('li', null,
      `${roleName(call.role || '').toLowerCase()} call${call.problem ? ' on ' + call.problem : ''}: ${call.attempts ? count(call.attempts, 'attempt') + ', ' : ''}waiting for ${fmt.seconds(Math.max(0, now - (call.since || now)))}`
      + (call.last_error ? ` (${fmt.short(call.last_error, 140)})` : '')))),
    waiting.can_retry_now ? h('div', { class: 'row' }, button({ label: 'Retry now', icon: 'refresh', small: true,
      tip: 'Make every waiting call try again at once.',
      onClick: async () => {
        try {
          await post('/api/run/retry-now', { config: configPath() });
          toast('Asked the run to try the waiting calls again now.');
          loadUsage(true);
        } catch (error) { reportError(error); }
      } })) : null);
}

// The memory (RAM) of the run: now, the peak so far, every episode, and one episode by role.
function memoryPanel() {
  const memory = usage && usage.memory;
  if (!memory) {
    return h('p', { class: 'small muted' }, 'No memory sample for this run: monitor.jsonl is written by run.py while a search runs (or by monitor.py for a search started by older code).');
  }
  const episodes = memory.episodes || [];
  // A colour per episode in the order they started (never by rank); past five, the table carries the rest.
  const drawn = episodes.slice(0, 5).map((entry, index) => ({ key: entry.name, label: entry.label || entry.name, color: `var(--series-${index + 1})` }));
  const chosen = episode && episodes.some((entry) => entry.solver === episode.solver) ? episode : null;
  const select = h('select', { 'aria-label': 'Harness run to show by role', style: { width: 'auto', maxWidth: '100%' },
    tip: 'Show one harness run\'s memory by role over time, and who held it at its peak.',
    onchange: (event) => { loadEpisode(event.target.value); } },
  h('option', { value: '' }, 'Choose a harness run…'),
  episodes.filter((entry) => entry.solver).map((entry) => h('option', { value: entry.solver, selected: chosen && chosen.solver === entry.solver ? true : null }, entry.label || entry.name)));
  const stale = memory.age > 60;
  return h('div', { class: 'stack' },
    h('div', { class: 'tiles' },
      h('div', { class: 'tile', tip: 'The resident memory (RSS) of every process of the run: run.py, every harness program and its sandbox, every base model CLI and what they started. Shared pages count once per process, so this is an upper bound.' },
        h('div', { class: 'tile-label' }, stale ? 'Run total at the last sample' : 'Run total now'), h('div', { class: 'tile-value' }, fmt.mb(memory.run_total_mb)),
        h('div', { class: 'tile-sub' }, `${stale ? 'last sample ' + fmt.seconds(memory.age) + ' ago' : 'sampled every 10 s'} · run.py itself ${fmt.mb(memory.controller_mb)}`)),
      h('div', { class: 'tile' }, h('div', { class: 'tile-label' }, 'Peak so far'), h('div', { class: 'tile-value' }, fmt.mb(memory.peak_mb)),
        h('div', { class: 'tile-sub' }, memory.peak_at ? `at ${fmt.time(memory.peak_at)}` : '')),
      h('div', { class: 'tile' }, h('div', { class: 'tile-label' }, stale ? 'Harness runs at the last sample' : 'Harness runs now'), h('div', { class: 'tile-value' }, String((memory.current || []).length)),
        h('div', { class: 'tile-sub' }, `${count(episodes.length, 'harness run')} sampled in this run`))),
    timeChart({ title: 'Memory over time', subtitle: 'The run\'s total and each harness run\'s (the first five; all of them are in the table below).',
      series: [{ key: 'run_total_mb', label: 'Run total', color: 'var(--ink-2)' }, ...drawn], points: memory.series, format: fmt.mb }),
    h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Harness run'), h('th', { class: 'num' }, 'Now'), h('th', { class: 'num' }, 'Peak'), h('th', null, 'Sampled'))),
      h('tbody', null, episodes.map((entry) => h('tr', { class: entry.solver ? 'clickable' : '', tabindex: entry.solver ? '0' : null,
        tip: entry.solver ? 'Show this harness run by role below.' : null, ...(entry.solver ? activate(() => loadEpisode(entry.solver)) : {}) },
      h('td', { class: 'small' }, entry.label || h('span', { class: 'mono' }, entry.name)),
      h('td', { class: 'num' }, entry.running && !stale ? fmt.mb(entry.current_mb) : entry.running ? `${fmt.mb(entry.current_mb)} (last sample)` : 'ended'), h('td', { class: 'num' }, fmt.mb(entry.peak_mb)),
      h('td', { class: 'small muted' }, `${fmt.time(entry.first)} to ${fmt.time(entry.last)}`)))))),
    h('div', { class: 'row' }, select),
    chosen ? episodeMemory(chosen.data) : null);
}

async function loadEpisode(solver) {
  if (!solver) { episode = null; drawUsage(); return; }
  episode = { solver, data: null };
  drawUsage();
  try {
    const data = await get('/api/memory', { config: configPath(), episode: solver });
    if (episode && episode.solver === solver) episode.data = data;
  } catch (error) {
    if (episode && episode.solver === solver) episode.data = { error: error.message };
  }
  drawUsage();
}

function drawUsage() {
  if (!parts) return;
  preserve(parts.spend, () => replace(parts.spend, usagePanel()));
  preserve(parts.limits, () => replace(parts.limits, limitsPanel()));
  preserve(parts.memory, () => replace(parts.memory, memoryPanel()));
}

// Polled every ~10 s while a search runs (the weekly limit and the in-flight estimates move all the time).
async function loadUsage(force) {
  if (!configPath() || (!force && Date.now() - usageAt < (isLive() ? 9000 : 60000))) return;
  usageAt = Date.now();
  const mine = (usageRequest += 1);
  const requested = configPath();
  // The chart series change little from one poll to the next: they are asked for about once a minute.
  const series = force || !usage || Date.now() - seriesAt > 55000;
  try {
    const answer = await get('/api/usage', { config: requested, series: series ? '1' : '0' });
    if (mine !== usageRequest || requested !== configPath()) return;  // A newer request, or another workflow file, has taken over.
    if (answer.series === false && usage) {
      if (answer.limits && usage.limits) answer.limits.history = usage.limits.history;
      if (answer.memory && usage.memory) answer.memory.series = usage.memory.series;
    } else seriesAt = Date.now();
    usage = answer;
    if (parts && changed('roundsUsage', usage.totals && usage.totals.evaluations)) { signatures.rounds = null; drawRounds(); }
    if (episode && episode.data && isLive()) {
      get('/api/memory', { config: requested, episode: episode.solver }).then((data) => {
        if (episode && requested === configPath()) { episode.data = data; drawUsage(); }
      }).catch(() => {});
    }
    if (parts && changed('usage', [usage.totals, usage.in_flight, usage.waiting, usage.limits && [usage.limits.codex, usage.limits.burn_per_hour, usage.limits.attribution], usage.memory && usage.memory.t, series])) drawUsage();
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
  // This workflow file's jobs, and the research on its papers folder (possibly started from another workflow file).
  const research = researchState();
  const researchId = research && research.job ? research.job.id : null;
  jobs = found.filter((job) => !job.config || job.config === configPath() || job.id === researchId || ['tests', 'judge-tests', 'setup'].includes(job.kind));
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
  const asked = pausingOf(job);
  const pausing = asked ? (asked.forced ? 'force-stopping' : asked.late ? 'still pausing' : 'pausing') : '';
  // A search that was asked to stop and saved everything exits with code 0: that is a pause, not a kill.
  const paused = job.status === 'stopped' && job.stop_requested && job.exit_code === 0;
  const status = { running: ['accent live', 'running'], stopping: ['warn', pausing || 'stopping'], finished: ['good', 'finished'], failed: ['bad', `failed (exit ${job.exit_code})`], stopped: ['warn', paused ? 'paused' : 'stopped'], lost: ['warn', 'status unknown'], ended: ['', 'ended'] }[job.status] || ['', job.status];
  if (changed('consoleStatus', [job.id, job.status, job.exit_code, pausing, paused])) replace(page.status, badge(status[1], status[0]), h('span', { class: 'tiny muted' }));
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
    goal: h('div'), actions: h('div'), figure: h('div'), now: h('div'), rounds: h('div', { class: 'stack' }), spend: h('div'), limits: h('div'), memory: h('div'),
    console: h('div', { class: 'stack' }), follow: true,
    added: h('div'), research: h('div'),
  };
  parts.addedCard = h('section', { class: 'card', hidden: true, dataset: { card: 'added' } },
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Added problems'),
      h('p', null, 'Problem files added to the problem folder after the run started. The run does not list them: add-problems evaluates round 1\'s harness on them in a process of its own, and Continue includes them in round 1.'))),
    parts.added);
  parts.researchCard = h('section', { class: 'card', hidden: true, dataset: { card: 'research' } },
    h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Research'),
      h('p', null, 'Start research fills the papers folder for a task, before a run: its contents go to the Trash first, then one session of the researcher (the proposer\'s model) keeps the top papers and libraries there and writes index.md.'))),
    parts.research);
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Overview'),
      h('p', null, 'What this run is aiming for, where it is right now, and what it has done so far. Everything is read from the run\'s files, so it is the same whether the search was started here or in a terminal.'))),
    h('div', { class: 'stack' },
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Goal'), h('p', null, 'What a search with this workflow file sets out to do, with which models, and how a winner is chosen.'))), parts.goal),
      h('section', { class: 'card stack' },
        h('div', { class: 'card-head', style: { marginBottom: '0' } }, h('div', null, h('h2', null, 'Workflow'), h('p', null, 'The loop the search repeats. The highlighted stage is where it is now.'))),
        parts.actions, parts.figure, parts.now),
      parts.researchCard,
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Rounds'), h('p', null, 'One card per round. Select one to see its problems, its harness and every evaluation.'))), parts.rounds),
      parts.addedCard,
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Tokens used so far'), h('p', null, 'What this run has used, by kind of token, by role and by base model; calls still running are estimated apart.')),
        button({ label: 'Open the LLM ledger', icon: 'ledger', small: true, tip: 'See every call with its full prompt, reply and tokens.', onClick: () => navigate('ledger') })), parts.spend),
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Weekly limit'), h('p', null, 'How much of the account\'s weekly usage limit is used, how fast this run uses it, and when it would run out.'))), parts.limits),
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Memory (RAM)'), h('p', null, 'The resident memory of the run\'s processes: the last tie-breaker of the selection rule, after problems solved, tokens and time.'))), parts.memory),
      h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, 'Console'), h('p', null, 'What run.py printed.'))), parts.console),
    ));
  plannedAt = 0;
  update('state');
  update('plan');
  drawUsage();
  loadUsage(true);
  watchProblems(true);
}

// What the action bar shows of a pause: nothing asked, asked and saving, or saving for longer than usual.
function pausingKey() {
  const asked = pausingSearch();
  return asked ? (asked.forced ? 'forced' : asked.late ? 'late' : 'pausing') : '';
}

export function update(topic) {
  if (!parts) return;
  const data = store.run;
  if (topic === 'config') { selected = null; signatures = {}; usage = null; seriesAt = 0; episode = null; consoleJob = null; drawUsage(); }
  if (changed('goal', [effectiveSettings(), store.plan, data && data.run && data.run.exists, inMemory(), fileFact('stand_ins')])) replace(parts.goal, goalCard());
  if (changed('actions', [isLive(), data && data.run && data.run.exists, data && data.run && data.run.current, data && data.run && data.run.paused, plannedRounds(), searchJob() && searchJob().status, pausingKey(), researchKey()])) preserve(parts.actions, () => replace(parts.actions, actionBar()));
  const model = figureModel();
  if (changed('figure', model)) replace(parts.figure, workflowFigure(model));
  // The state carries a clock, so compare what would be shown: an unchanged panel stays as it is.
  const now = nowPanel();
  if (changed('now', now.outerHTML)) preserve(parts.now, () => replace(parts.now, now));
  if (changed('rounds', [data && data.run && data.run.rounds, isLive(), store.plan && store.plan.batches, costScope()])) drawRounds();
  const added = addedModel();
  if (changed('added', added)) {
    parts.addedCard.hidden = !added;
    preserve(parts.added, () => replace(parts.added, added ? addedBody(added) : null));
  }
  const research = researchModel();
  if (changed('research', research)) {
    parts.researchCard.hidden = !research;
    preserve(parts.research, () => replace(parts.research, research ? researchBody(research) : null));
  }
  tickClocks();
  if (topic === 'state') watchProblems(false);
  if (topic === 'state' || topic === 'config') {
    // One more reading when the run stops being live, so the tiles end on its final figures.
    const live = isLive();
    const ended = topic === 'state' && wasLive && !live;
    wasLive = live;
    loadConsole();
    loadUsage(topic === 'config' || ended);
  }
}

export function dispose() {
  parts = null;
}
