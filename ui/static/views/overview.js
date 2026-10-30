// Overview: where the search is right now, drawn from the workflow file's own flow; what each round did; the research
// library; the warnings; the tokens, the weekly limit and the memory of the run; and what run.py printed.

import { get } from '../api.js';
import { h, button, action, badge, note, replace, fmt, plural, emptyState, preserve, toast, named, withCommand } from '../ui.js';
import {
  store, isLive, navigate, configPath, configLabel, pausingSearch, runOf, runPhase, runningAt, mainAction, nodeTitle, nextWords, nextStep, roundsPlanned,
  interruptionText, outline, searchFlow, searchPlan, pauseAfter, lateAfterWords, folderName, statusWords, elapsedSince, handoverOf, handoverRule,
  oldFormatNotes, pauseWords, cancelledWords,
} from '../store.js';
import {
  mainActionOptions, cancelRun, runCheck, runDemo, setPauseAfter, startResearch,
} from '../actions.js';
import { stepOf, field, stepLine, nodeFolders, folderLabel, provisional, titleOf, walkOrder, chooseStep, chooseOrder } from '../flow.js';
import { flowFigure, flowArrows } from '../diagram.js';
import { expectedText, firstName, referenceLine, evaluated, isProgram, runsText, figuresTip } from '../figures.js';
import { openCall } from './drawers.js';
import { callName, sessionOf, sessionSeconds, newSessionWords } from './call.js';
import { researchState, researchCard, tickClocks } from './researchcard.js';
import { createConsole } from './console.js';
import { mountUsage, unmountUsage, loadUsage, resetUsage } from './usagecards.js';

let parts = null;          // the containers of the page, while it is shown
let signatures = {};       // what each part was last drawn from, so that an unchanged part is left alone
let roundsData = null;     // /api/rounds: the run index and the live cells of the running round
let roundsAt = 0;
let wasLive = false;
let showWarnings = false;  // the page was opened from the header's warnings count

function changed(key, value) {
  const text = JSON.stringify(value);
  if (signatures[key] === text) return false;
  signatures[key] = text;
  return true;
}

// The round entries of the run index (index.json rounds), with the summary of their for_each step.
function roundsOf() {
  const run = runOf();
  return (run && run.rounds) || [];
}

// The totals of one round: the summary of its first for_each step (problems, solved, tokens_weighted, ...).
function totalsOf(entry) {
  const summary = (entry && entry.summary) || {};
  const first = Object.keys(summary)[0];
  return first ? summary[first] : null;
}

// ------------------------------------------------------------------ actions
// The "Pause after round N" field: always next to the main action. It writes or removes <records>/pause-after.json, so
// it can be set, moved or cleared while the search runs (run.py checks it at each round boundary).
function pauseAfterField() {
  const planned = pauseAfter();
  const done = (runOf() || {}).after_round || 0;
  if (planned) {
    return h('div', { class: 'action' },
      h('div', { class: 'row' }, h('span', { class: 'small' }, h('strong', null, `Pausing after round ${planned}`)),
        named('pause-clear', button({ label: 'Clear', icon: 'x', small: true, tip: `Remove the planned pause (pause-after.json): the search runs on after round ${planned}.`, onClick: () => setPauseAfter(null) }))),
      h('small', null, `run.py pauses ${pauseWords(planned)}. Continue goes on from there.`));
  }
  const input = h('input', { type: 'number', min: String(done + 1), step: '1', id: 'pauseAfterNow', placeholder: 'round', style: { maxWidth: '6.5em' }, 'aria-label': 'Pause after round' });
  const set = async () => {
    const round = Number(input.value.trim());
    if (!Number.isInteger(round) || round < 1) { toast('Pause after round: enter a whole number of rounds from 1 up.', 'bad'); return; }
    await setPauseAfter(round);
  };
  return h('div', { class: 'action' },
    h('div', { class: 'row' }, h('label', { for: 'pauseAfterNow', class: 'small' }, 'Pause after round'), input,
      named('pause-set', button({ label: 'Set', small: true, tip: 'Write pause-after.json: the search pauses once that round is over (also while it runs).', onClick: set }))),
    h('small', null, `Empty: the search runs all its rounds. A number N pauses it ${pauseWords()}.`));
}

// The dry walk of the search flow in the file's own words: "Propose and Evaluate for rounds 1-3, then ...".
const walkSummary = () => (searchPlan() || {}).summary || '';

// The sentence under the main button: what pressing it does, and where the search stands.
function mainExplain(offer) {
  const asked = pausingSearch();
  const phase = runPhase();
  if (offer === 'forcing') return 'run.py and every model process it started are being ended now. Continue goes on from the last saved state.';
  if (offer === 'force') {
    // The UI has done nothing but pass on the interrupt: killing the run is the user's choice.
    return `Still pausing: the search is saving its state, since ${fmt.time(asked.since)} (it usually takes under ${lateAfterWords()}). Nothing is done for you: keep waiting, or force-stop it and lose whatever it has not saved.`;
  }
  if (offer === 'pausing') return `Pause was sent at ${fmt.time(asked.since)}. Running problems save themselves (goal threads included); run.py exits by itself. The UI only waits and shows it.`;
  if (offer === 'pause') return 'Saves everything (goal threads included) and exits by itself. Finished work is kept; Continue goes on from there. The UI never kills it for you.';
  if (offer === 'continue') {
    if (phase === 'blocked') return 'Runs the step that could not run again, once you have fixed what the status line names.';
    if (phase === 'interrupted') return `Goes on from the records: ${interruptionText((runOf() || {}).now || {})}, and everything was saved.`;
    if (phase === 'stopped') return 'run.py stopped without pausing: Continue goes on from the markers; finished work is not repeated.';
    return 'Goes on with the next round. Shows what runs next and asks before anything is sent.';
  }
  if (offer === 'more') return 'All rounds are done. Asks for the new number of rounds, saves it into the workflow file, and continues.';
  if (offer === 'new') return 'Asks for the new run\'s name (its folder in the runs folder), saves it as folders.run, and begins round 1 there. Asks before anything is sent.';
  return phase === 'old' ? 'The records folder holds a run of the old format: Start begins a new run under a new name (its warning says how to import the old one instead).'
    : `${walkSummary() || 'Walks the flow of the workflow file.'} Asks before anything is sent.`;
}

// Cancel run is offered for a run in the records folder that is not cancelled (while one runs, it waits for a pause).
const CANCELLABLE = ['running', 'paused', 'blocked', 'interrupted', 'stopped', 'finished'];

function actionBar() {
  const busy = isLive() ? (pausingSearch() ? 'The search is pausing: wait until it has finished saving.' : 'A search is running. Pause it first.') : false;
  const phase = runPhase();
  return h('div', { class: 'actions' },
    named('main', action({ ...mainActionOptions(), explain: mainExplain(mainAction()) })),
    // A run that is not continued (cancelled, or of the old format) has no round to pause after: the Start dialog asks.
    phase === 'cancelled' || phase === 'old' ? null : pauseAfterField(),
    CANCELLABLE.includes(phase) ? named('cancel', action({ label: 'Cancel run', icon: 'stop', kind: 'danger', disabled: busy,
      tip: 'End this run for good: it stays in the runs folder with all its records (History), and the next Start begins a new run under a new name.',
      explain: 'Ends this run for good, for example after the problem set changed: it stays in History, and Start then begins a new run under a new name.', onClick: cancelRun })) : null,
    named('research', action({ label: 'Start research', icon: 'search',
      tip: 'Run `run.py research`: archive the papers folder, then let the researcher collect papers for a task and write index.md. You confirm first.',
      explain: 'Rebuilds the research library (papers/) for a task; the old one goes to the archive. A running search is warned about, not refused.', onClick: startResearch })),
    named('check', action({ label: 'Check setup', icon: 'check',
      tip: 'Run `run.py check`: read this workflow file, walk its flows dry, count the problems and list the warnings. Makes no model call and writes nothing.',
      explain: 'Reads the workflow file, walks the flows, counts the problems, lists the warnings. No model call.', onClick: runCheck })),
    named('demo', action({ label: 'Run offline demo', icon: 'flask', disabled: busy,
      tip: 'Run a whole search in a separate demo folder with local stand-in programs instead of models. Nothing is sent to a provider.',
      explain: 'The flows of the shipped workflow.yaml, run with local stand-ins instead of models, in a folder of its own. No usage limit is used.', onClick: runDemo })),
    named('settings', action({ label: 'Edit settings', icon: 'settings', tip: 'Open the Settings page: the workflow file itself.',
      explain: 'Models, folders, limits, flows, steps and texts, edited in place: comments and texts keep every byte.', onClick: () => navigate('settings') })));
}

// ------------------------------------------------------------------ the diagram, drawn from the flow
// The step that now.json names, as /api/state's run.at_work says it: the newest call of its folder and its CLI session
// (session.before: the time of the session's earlier calls), when that is the step in that round; else null.
function atWork(now) {
  const found = (runOf() || {}).at_work;
  return found && found.step === now.step && found.round === now.round ? found : null;
}

// When the clock of an ask step at work starts: a resumed session counts on from its earlier calls (the running call's start
// less the time they took), anything else from when the step began (now.json's since).
function clockStart(now) {
  const found = atWork(now);
  const before = Number((sessionOf(found) || {}).before) || 0;
  if (found && found.status === 'running' && found.started && before) return found.started - before;
  return fmt.epoch(now.since);
}

// The live line of the node at work, as a figure line {text, cls, since, prefix}: an ask's model and its time (a clock, written in
// place by tickFigure), a for_each's counts from the live cells.
function liveLine(now) {
  const step = stepOf(outline(), now.step);
  if (!step) return { text: 'at work' };
  if (step.kind === 'ask') {
    const prefix = `${field(step, 'model') || 'model'} working · `;
    const since = clockStart(now);
    return since ? { text: prefix + elapsedSince(since), since, prefix } : { text: prefix.replace(/ · $/, '') };
  }
  return { text: workWords(step, now) };
}

// What the Overview says of the session of the ask step that now.json names: a resumed session (the call it resumed, and the
// time it has worked in all), a new session after a lost one, or (the flow stopped there) whether Continue resumes it. null
// when there is nothing to say (one call, at work).
function sessionWords(now, phase) {
  const found = atWork(now);
  const session = sessionOf(found);
  if (!session) return null;
  const who = `The ${field(stepOf(outline(), now.step), 'model') || 'model'}'s session${session.short ? ` ${session.short}` : ''}`;
  const clock = store.run ? store.run.now : Date.now() / 1000;
  if (phase === 'running' && found.status === 'running') {
    if (session.resumed) {
      return `${who} goes on in ${found.call}, which resumed it from ${callName(session.resumed_from)}: it had worked `
        + `${fmt.seconds(session.before)} before, ${fmt.seconds(sessionSeconds(found, clock))} in all so far.`;
    }
    return session.new_after ? `${found.call} began a ${newSessionWords(found)}.` : null;
  }
  if (phase === 'running' || found.status === 'ok') return null;  // At work, or it ended with its answer.
  const worked = session.seconds !== null && session.seconds !== undefined
    ? ` has worked ${fmt.seconds(session.seconds)}${session.of > 1 ? ` in ${session.of} calls` : ''}` : '';
  if (session.kept === false) return `${who}${worked}. It was not kept, so Continue begins a new session.`;
  return `${who}${worked}. Continue resumes it where ${found.call} stopped.`;
}

// What a step that is not an ask says while it works: a for_each's counts from the live cells, else what it does.
function workWords(step, now) {
  if (step.kind === 'for_each') {
    const live = roundsData && roundsData.live && roundsData.live.round === now.round ? roundsData.live : null;
    if (!live) return 'at work';
    const cells = Object.values(live.items || {});
    const tally = (state) => cells.filter((cell) => cell.state === state).length;
    const scored = cells.filter((cell) => cell.state === 'scored' || cell.state === 'done' || cell.category).length;
    return [`${scored} of ${cells.length} scored`, tally('solving') ? `${tally('solving')} solving` : '', tally('judging') ? `${tally('judging')} judging` : '',
      tally('running') ? `${tally('running')} running` : '', tally('profiling') ? `${tally('profiling')} profiling` : '', tally('checking') ? `${tally('checking')} checking` : '',
      tally('waiting') ? `${tally('waiting')} waiting to resume` : '', tally('failed') ? `${tally('failed')} could not finish` : ''].filter(Boolean).join(' · ');
  }
  return step.kind === 'copy' ? 'copying' : step.kind === 'choose' ? 'choosing' : 'at work';
}

// A step that is skipped (its `if` is false) leaves no marker, so a node has run in a round when any of its steps has.
const ranIn = (node, entry) => (node.steps || []).some((name) => entry.steps && entry.steps[name]);

// A build step's outcome in one round, from the run index's figures of the steps that are not loops (the rounds view's
// `other`): "built", "build failed".
function buildWords(round, name) {
  const found = ((((roundsData && roundsData.other) || {})[name]) || {})[String(round)] || {};
  return !found.status ? 'build' : found.status === 'ok' ? 'built' : found.status === 'limit' ? 'build out of time' : 'build failed';
}

// What a node's steps did in one round of the run index, in a few words: "seed copied", "proposer session", "8/20 solved".
function ranWords(node, entry) {
  const words = [];
  for (const name of node.steps || []) {
    if (!(entry.steps && entry.steps[name])) continue;
    const step = stepOf(outline(), name) || {};
    const totals = (entry.summary || {})[name];
    const handover = handoverOf();
    if (name === 'use_seed') words.push('seed copied');
    else if (step.kind === 'ask') words.push(`${field(step, 'model') || 'model'} ${field(step, 'tools') ? 'session' : 'call'}`);
    else if (step.kind === 'for_each' && totals && totals.problems) words.push(`${totals.solved}/${totals.problems} solved`);
    else if (step.kind === 'build') words.push(buildWords(entry.round, name));
    else if (step.kind === 'choose' && handover) words.push(`chosen: round ${handover.round}`);
  }
  return words.join(' · ');
}

// The latest round a node ran in: "✓ round 2 · proposer session", "✓ round 3 · 12/20 solved".
function doneLine(node, rounds) {
  const last = [...rounds].reverse().find((entry) => ranIn(node, entry));
  if (!last) return null;
  const what = ranWords(node, last);
  return { text: `✓ round ${last.round}${what ? ` · ${what}` : ''}`, cls: 'wf-live' };
}

// What a flow that is not at work says in the box it stands before (or at, when it was stopped there).
function waitingLine(phase, next) {
  if (phase === 'blocked') return 'blocked: Continue runs it again';
  if (phase === 'interrupted') return 'interrupted: Continue resumes';
  if (phase === 'stopped') return 'stopped here';
  return next ? `next: round ${next.round}${next.step ? ` (${next.step})` : ''}` : 'stopped here';
}

function figureModel() {
  const flow = searchFlow();
  if (!flow) return null;
  const run = runOf() || {};
  const now = run.now || {};
  const phase = runPhase();
  const problems = store.plan && store.plan.problems ? store.plan.problems.count : null;
  const rounds = roundsOf();
  const total = roundsPlanned();
  const next = nextStep();
  // The node at work, or where the flow stands: a search paused between rounds, or not started, stands before its next node.
  // A search that is starting has not named its node yet.
  const before = phase === 'paused' || phase === 'none';
  const standing = before ? next && next.node : now.node;
  const nodes = walkOrder(flow).map((node) => {
    const here = standing === node.id && (before || (phase === 'running' && runningAt()) || ['blocked', 'interrupted', 'stopped'].includes(phase));
    // A node at work in round R has not finished round R: what it did before is what its box tells of the past.
    const past = here && !before ? rounds.filter((entry) => entry.round !== now.round) : rounds;
    let state = 'idle';
    if (here && phase !== 'none') state = phase === 'running' ? 'active' : phase === 'blocked' ? 'failed' : 'paused';
    else if (phase === 'finished' || past.some((entry) => ranIn(node, entry))) state = 'done';
    const lines = (node.steps || []).map((name) => ({ text: stepLine(outline(), stepOf(outline(), name), problems) }));
    if (here) lines.push({ cls: 'wf-live', ...(phase === 'running' ? liveLine(now) : { text: waitingLine(phase, next) }) });
    lines.push(doneLine(node, past));
    if (provisional(outline(), node)) lines.push({ text: '(provisional)', cls: 'wf-actor' });
    return { id: node.id, title: titleOf(node), lines: lines.filter(Boolean), state, tip: `${titleOf(node)}: open this node in Settings` };
  });
  // Under each box, the folders its steps read and write; the problem folder says how many problems it holds.
  const notes = {};
  const problemFolder = folderLabel(outline(), 'problems');
  for (const node of flow.nodes || []) {
    const places = nodeFolders(outline(), node, total);
    const reads = places.reads.map((place) => (place === problemFolder && problems !== null ? `${place} (${plural(problems, 'problem')})` : place));
    notes[node.id] = [reads.length ? `reads ${reads.join(', ')}` : '', places.writes.length ? `writes ${places.writes.join(', ')}` : ''].filter(Boolean);
  }
  const label = runningAt() ? `Running round ${now.round}: ${nodeTitle(now.node)}` : statusWords().text;
  return { label, nodes, arrows: flowArrows(flow), notes, onNode: (id) => navigate('settings', { tab: 'form', focus: `${flow.path}.nodes.${id}` }) };
}

function figureHead() {
  const flow = searchFlow();
  if (!flow) return null;
  const file = configLabel().split('/').pop();
  return h('span', { class: 'small muted' }, `drawn from ${file}${flow.line ? `, lines ${flow.line}-${flow.end_line || flow.line}` : ''}`);
}

// ------------------------------------------------------------------ what is happening now
function nowPanel() {
  const run = runOf() || {};
  const now = run.now || {};
  const phase = runPhase();
  const total = roundsPlanned();
  const of = total ? ` of ${total}` : '';
  const lines = [];
  let title = '';
  if (phase === 'broken') {
    const error = store.context.error;
    title = 'The workflow file cannot be read';
    lines.push(`Line ${error.line}, column ${error.column}: ${error.message}. Fix it in Settings > YAML.`);
  } else if (phase === 'none') {
    title = 'Not started';
    lines.push(`${folderName(run.folder) || 'The records folder'} holds no run yet. ${nextWords() || 'Check setup first, then start the search.'}`, ...oldFormatNotes(run).map(({ text, command }) => withCommand(text, command, 'the import command')));
  } else if (phase === 'old') {
    title = 'A run of the old format';
    lines.push(...oldFormatNotes(run).map(({ text, command }) => withCommand(text, command, 'the import command')));
  } else if (phase === 'cancelled') {
    title = `Cancelled${run.after_round ? ` after round ${run.after_round}${of}` : ''}`;
    lines.push(note('info', cancelledWords(run),
      h('div', { class: 'row' }, named('history', button({ label: 'Open History', icon: 'history', small: true, tip: 'Every run of the runs folder: View its run index, or Delete it (to the archive).', onClick: () => navigate('history') })))));
  } else if (phase === 'running') {
    if (runningAt()) {
      title = `Running round ${now.round}${of}: ${nodeTitle(now.node)}${now.step ? ` (${now.step})` : ''}`;
      lines.push(`Since ${fmt.time(fmt.epoch(now.since))}${now.pid ? `, PID ${now.pid}` : ''}.`);
      const session = sessionWords(now, phase);
      if (session) lines.push(session);
    } else {
      title = 'Running: starting';
      lines.push('run.py holds the records folder and is starting: it names the round and the step once its first step begins.');
    }
    const pausing = pausingSearch();
    const asked = run.pausing || null;
    if (asked) lines.push(`Pausing: ${interruptionText({ interruption: asked })}. run.py is saving everything and exits by itself; the page shows the run as paused once now.json says so.`);
    if (pausing) {
      const taken = fmt.seconds(pausing.now - pausing.since);
      lines.push(pausing.late
        ? `Still pausing since ${fmt.time(pausing.since)} (${taken}): the search is saving its state. The UI does nothing on its own: wait for it, or use Force stop above, which loses whatever it has not saved.`
        : `Pausing since ${fmt.time(pausing.since)} (${taken}): run.py is saving everything and will exit by itself.`);
    }
    if (pauseAfter()) lines.push(`It pauses ${pauseWords(pauseAfter())}, as planned.`);
  } else if (phase === 'paused') {
    title = `Paused after round ${run.after_round || 0}${of}`;
    if (now.message) lines.push(now.message);
    const next = nextWords();
    if (next) lines.push(next);
    const session = sessionWords(now, phase);
    if (session) lines.push(session);
  } else if (phase === 'blocked') {
    title = `Paused: blocked in round ${now.round}${of}, ${nodeTitle(now.node)}`;
    const session = sessionWords(now, phase);
    if (session) lines.push(session);
  } else if (phase === 'interrupted') {
    title = `Paused in round ${now.round}${of}: ${interruptionText(now)}`;
    lines.push('Everything is saved: every session that was running (a Claude Code session, a Codex thread) and its working folder. '
      + 'Continue goes on from the records: nothing that finished runs again, and each of those sessions is resumed where it stopped. After a usage limit, press Continue once it is reset.');
    const session = sessionWords(now, phase);
    if (session) lines.push(session);
  } else if (phase === 'stopped') {
    title = `Stopped in round ${now.round}${of}`;
    lines.push('now.json says running, but no run.py works on the records folder: the process was killed. Continue goes on from the markers; finished work is not repeated, and a session that was running is resumed.');
    const session = sessionWords(now, phase);
    if (session) lines.push(session);
  } else if (phase === 'finished') {
    title = `Finished: ${plural(now.round || run.after_round || 0, 'round')}`;
  }
  const blocked = phase === 'blocked'
    ? note('bad', h('strong', null, 'A step cannot run: '), now.message || 'see the records.', (now.blocked || []).length > 1
      ? h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, now.blocked.map((item) => h('li', null, `${item.step}${item.item ? ` (${item.item})` : ''}: ${item.message}`))) : null,
    h('div', { class: 'small', style: { marginTop: '4px' } }, 'Fix what it names, then press Continue: that step runs again (a new try where needed).')) : null;
  const data = store.run || {};
  const job = data.job;
  return h('div', { class: 'now' },
    h('strong', null, title),
    lines.map((line) => h('span', null, line)),
    blocked,
    // A run cancelled after it had finished keeps its handover: the harness it chose is still the result of its rounds.
    phase === 'finished' || (phase === 'cancelled' && now.state === 'finished') ? handoverBlock() : null,
    phase !== 'running' && phase !== 'finished' && data.diagnosis && job && job.status !== 'stopped' ? diagnosisNote(data.diagnosis) : null);
}

function diagnosisNote(diagnosis) {
  return note('bad', h('strong', null, 'Why it stopped: '), diagnosis.summary || 'see the console below',
    (diagnosis.hints || []).length ? h('ul', { style: { margin: '6px 0 0', paddingLeft: '1.2em' } }, diagnosis.hints.map((hint) => h('li', null, hint))) : null);
}

// The harness to hand over, once the provisional rule of the workflow file chose it, with every candidate's figures.
function handoverBlock() {
  const handover = handoverOf();
  if (!handover) return h('span', null, 'No round was chosen to hand over (the flow has no choose step, or it did not run).');
  const ranking = handover.ranking || [];
  // The figures the choose step ranks by (its `order`), as columns; the runner records every figure of each candidate (a
  // mapping, such as a cost per problem, is no column).
  const present = [...new Set(ranking.flatMap((item) => Object.keys(item)))]
    .filter((key) => key !== 'round' && !ranking.some((item) => item[key] && typeof item[key] === 'object'));
  const ranked = [...new Set(chooseOrder(chooseStep(outline(), searchFlow())).map((rule) => rule.what))].filter((key) => present.includes(key));
  const keys = ranked.length ? ranked : present.slice(0, 4);
  return h('div', { class: 'stack', style: { gap: '8px', marginTop: '6px' } },
    h('div', null, badge(`handover: round ${handover.round}'s ${handover.copied ? 'program' : 'harness'}`, 'good', 'crown'), ' ',
      h('span', { class: 'small' }, handover.copied ? `the last round's, copied by the workflow's last step in round ${handover.in_round || '?'} to `
        : `chosen by the ${handoverRule() ? 'provisional ' : ''}rule in round ${handover.in_round || '?'}; a copy is in `), h('span', { class: 'mono small' }, handover.folder || '')),
    ranking.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'Round'), keys.map((key) => h('th', { class: 'num' }, key.replace(/_/g, ' '))))),
      h('tbody', null, ranking.map((item) => h('tr', { class: item.round === handover.round ? 'selected' : '' },
        h('td', null, item.round === handover.round ? `★ ${item.round}` : String(item.round)),
        keys.map((key) => h('td', { class: 'num' }, fmt.figure(key, item[key])))))))) : null,
    h('div', { class: 'row' },
      named('handover-harness', button({ label: `Open the handed-over ${handover.copied ? 'program' : 'harness'}`, icon: 'harness', small: true,
        tip: `Show round ${handover.round}'s ${handover.copied ? 'program' : 'harness'}: its files, its rationale and its proposal.`, onClick: () => navigate('harnesses', { round: handover.round }) })),
      named('handover-rounds', button({ label: 'Rounds view', icon: 'grid', small: true, tip: 'Every problem in every round.', onClick: () => navigate('rounds') }))));
}

// ------------------------------------------------------------------ rounds
// Where a round's harness (or program) came from: the seed (its Propose copied it), a proposal, or just the harness step.
function harnessSource(entry, seed) {
  if (entry.steps && entry.steps.use_seed) return seed ? `seed (${seed})` : 'seed';
  return entry.steps && entry.steps.proposal ? 'proposal' : 'harness';
}

function roundsStrip() {
  const rounds = roundsOf();
  const run = runOf() || {};
  const phase = runPhase();
  const flow = searchFlow();
  // The seed folder the flow names (seed_harness; the code search's seed_program).
  const variables = (flow && flow.variables) || {};
  const seed = ['seed_harness', 'seed_program'].map((key) => variables[key]).find((value) => typeof value === 'string' && value) || '';
  const handover = handoverOf();
  const now = run.now || {};
  // The scoring reference's line (a flow's variable scoring_reference), above the rounds: over the problems they evaluated.
  const reference = referenceLine(roundsData && roundsData.reference, roundsData ? evaluated(roundsData) : null);
  if (!rounds.length && !run.exists) {
    const empty = emptyState('No rounds yet', 'Each round appears here once it has run: its harness, how many problems it solved, and what that used.');
    return reference ? h('div', { class: 'stack', style: { gap: '6px' } }, reference, empty) : empty;
  }
  // Round 1, whose expected cost every later round's is compared with ("1.12× seed").
  const first = rounds.find((entry) => entry.round === 1);
  const base = first ? totalsOf(first) : null;
  const rows = rounds.map((entry) => {
    const totals = totalsOf(entry);
    const running = Boolean(runningAt()) && now.round === entry.round;
    const live = running && roundsData && roundsData.live && roundsData.live.round === entry.round ? Object.values(roundsData.live.items || {}) : null;
    // Its expected performance and cost when the workflow's summary gives them, then what it solved and its time; a program's
    // round, its speedup, correct rate and time per instance, then what it solved and its runs by category.
    const expected = totals ? expectedText(totals, entry.round === 1 ? null : base, firstName(first)) : '';
    const program = isProgram(totals);
    const known = (value) => Number.isFinite(value);
    const solved = totals && totals.problems !== undefined ? `${totals.solved}/${totals.problems} solved` : '';
    const figures = totals && totals.problems !== undefined
      ? program ? [expected, solved, runsText(totals)].filter(Boolean).join(' · ')
        : expected ? [expected, solved, known(totals.seconds) ? fmt.seconds(totals.seconds) : ''].filter(Boolean).join(' · ')
          : [solved, known(totals.tokens_weighted) ? `${fmt.compact(totals.tokens_weighted)} weighted tokens (${fmt.compact(totals.tokens_weighted_solved)} on solved)` : '',
            known(totals.seconds) ? fmt.seconds(totals.seconds) : ''].filter(Boolean).join(' · ')
      : live ? `${live.filter((cell) => cell.category || cell.state === 'scored').length} of ${live.length} scored` : running ? `${nodeTitle(now.node)} at work` : 'not evaluated yet';
    return h('button', { type: 'button', class: 'round-row' + (handover && entry.round === handover.round ? ' chosen' : ''), 'data-focus': 'round-' + entry.round,
      tip: `Open the rounds view at round ${entry.round}: every problem, its category, ${program ? 'time and speedup' : 'weighted tokens and time'}.${expected ? ` ${figuresTip(totals)}` : ''}`,
      onclick: () => navigate('rounds', { round: entry.round }) },
    h('strong', null, String(entry.round)), h('span', { class: 'small muted' }, harnessSource(entry, seed)), h('span', { class: 'small' }, figures),
    h('span', { class: 'row' }, running ? badge('running', 'accent live') : totals ? badge('done', 'good', 'check') : null,
      handover && entry.round === handover.round ? badge('handover', 'good', 'crown') : null));
  });
  // The round under way, or the one that comes next, has no finished step yet, so the run index has no row for it. A cancelled
  // run has no next round.
  const next = nextStep();
  const coming = runningAt() ? { round: now.round, node: now.node, words: 'at work' } : next && phase !== 'finished' && phase !== 'cancelled' ? { ...next, words: 'next' } : null;
  const last = rounds.length ? rounds[rounds.length - 1].round : 0;
  if (coming && coming.round > last) {
    rows.push(h('div', { class: 'round-row pending' }, h('strong', null, String(coming.round)), h('span', { class: 'small muted' }, '—'),
      h('span', { class: 'small' }, `${nodeTitle(coming.node).toLowerCase()} ${coming.words}${coming.step ? ` (${coming.step})` : ''}`), h('span', null, '')));
  }
  return h('div', { class: 'stack', style: { gap: '6px' } }, reference, rows);
}

// ------------------------------------------------------------------ warnings
// warnings.jsonl of the records folder as the server groups it: the warnings that still apply, newest first (time, source,
// round, node/step, problem, text, how often, and a link to its record); folded away and not counted, the notes about the
// workflow file that earlier starts recorded, and the notes about pauses.
const SOURCES = { file: 'workflow file', flow: 'run', step: 'problem', call: 'model call', import: 'import' };

// The line a dotted path of the workflow file has now (the outline's entry of that path: a field, a model, a flow, a node, a
// step, a text), else null: a warning keeps the line the file had when it was recorded.
function lineNow(path) {
  const shape = outline();
  if (!shape || !path) return null;
  const entries = [];
  const add = (entry) => { if (entry) entries.push(entry, ...(entry.fields || [])); };
  Object.values(shape.sections || {}).forEach(add);
  Object.values(shape.models || {}).forEach(add);
  Object.values(shape.flows || {}).forEach((flow) => { add(flow); (flow.nodes || []).forEach(add); });
  const steps = (list) => (list || []).forEach((step) => { add(step); steps(step.do); });
  steps(shape.steps);
  (shape.texts || []).forEach(add);
  const found = entries.find((entry) => entry.path === path);
  return found && found.line ? found.line : null;
}

function warningLink(item, run) {
  const folder = run.folder || '';
  if (item.source === 'call' && item.where) {
    const relative = String(item.where).startsWith(folder + '/') ? String(item.where).slice(folder.length + 1) : String(item.where);
    return button({ label: 'Open the call', icon: 'ledger', small: true, kind: 'ghost', tip: 'Open the call this warning is about.', onClick: () => openCall('run:' + relative) });
  }
  const line = (item.source === 'file' && lineNow(item.where)) || item.line;
  if (line) {
    return button({ label: `Line ${line}`, icon: 'settings', small: true, kind: 'ghost', tip: 'Show this line of the workflow file in Settings.', onClick: () => navigate('settings', { tab: 'yaml', line }) });
  }
  if (item.round) {
    return button({ label: `Round ${item.round}`, icon: 'grid', small: true, kind: 'ghost', tip: 'Open the rounds view at this round.', onClick: () => navigate('rounds', { round: item.round, item: item.item || '' }) });
  }
  return null;
}

// A table of warnings (or notes): one row per group, with how often it was recorded (×N) and when first and last.
function warningTable(items, run, muted, keep) {
  return h('div', { class: 'table-wrap', 'data-keep': keep }, h('table', { class: 'dense' },
    h('thead', null, h('tr', null, h('th', null, 'When'), h('th', null, 'Source'), h('th', null, 'Where'), h('th', null, muted ? 'Note' : 'Warning'), h('th', null, ''))),
    h('tbody', null, items.map((item) => {
      const times = Number(item.count) || 1;
      return h('tr', { class: muted ? 'muted' : null },
        h('td', { class: 'nowrap small', tip: times > 1 && item.first ? `First ${fmt.time(fmt.epoch(item.first))}, last ${fmt.time(fmt.epoch(item.last || item.at))}.` : null },
          fmt.time(fmt.epoch(item.last || item.at))),
        h('td', null, badge(SOURCES[item.source] || item.source || 'run', muted ? '' : 'warn')),
        h('td', { class: 'small' }, [item.round ? `round ${item.round}` : '', item.node ? nodeTitle(item.node) : '', item.step || '', item.item || ''].filter(Boolean).join(' · ')),
        h('td', { class: 'small', style: { maxWidth: '520px' } }, item.text, times > 1 ? [' ', badge(`×${times}`, '')] : null),
        h('td', null, warningLink(item, run)));
    }))));
}

function warningsBody() {
  const run = runOf() || {};
  const warnings = run.warnings || { count: 0, newest: [] };
  const newest = warnings.newest || [];
  const earlier = warnings.earlier || { count: 0, newest: [] };
  const notes = warnings.notes || { count: 0, newest: [] };
  const replaced = warnings.replaced || { count: 0, newest: [] };
  const folded = [
    earlier.count ? h('details', null, h('summary', { class: 'small muted', style: { cursor: 'pointer' } }, `From earlier starts (${earlier.count})`),
      h('p', { class: 'tiny muted' }, 'Notes about the workflow file that an earlier start recorded. Each start records again those that still hold, so these are not counted.'),
      warningTable(earlier.newest || [], run, true, 'warnings-earlier')) : null,
    notes.count ? h('details', null, h('summary', { class: 'small muted', style: { cursor: 'pointer' } }, `Notes (${notes.count})`),
      h('p', { class: 'tiny muted' }, 'A harness run that was resumed after a pause: no warning, only that the run was paused.'),
      warningTable(notes.newest || [], run, true, 'warnings-notes')) : null,
    replaced.count ? h('details', null, h('summary', { class: 'small muted', style: { cursor: 'pointer' } }, `About replaced tries (${replaced.count})`),
      h('p', { class: 'tiny muted' }, 'About a try of a harness run that the runner started again (a failed model request, a paused try that could not go on): the new try replaced it, so these no longer apply and mark no cell.'),
      warningTable(replaced.newest || [], run, true, 'warnings-replaced')) : null,
  ].filter(Boolean);
  if (!newest.length) {
    return h('div', { class: 'stack', style: { gap: '6px' } },
      h('p', { class: 'small muted' }, run.exists ? 'None that still apply. What looks wrong (a problem left out, problems that changed between rounds, a CLI guard, ...) is recorded here, and never stops anything.'
        : 'None: a run records here what looks wrong, and never stops because of it.'),
      folded);
  }
  return h('div', { class: 'stack', style: { gap: '6px' } },
    warningTable(newest, run, false, 'warnings'),
    warnings.count > newest.length ? h('p', { class: 'tiny muted' }, `${warnings.count - newest.length} more are in warnings.jsonl in the records folder.`) : null,
    folded);
}

// The run index and the live cells, for the diagram's counts and the rounds list: every few seconds while a round runs.
async function loadRounds(force) {
  if (!configPath() || (!force && Date.now() - roundsAt < (isLive() ? 4000 : 60000))) return;
  roundsAt = Date.now();
  const requested = configPath();
  try {
    const answer = await get('/api/rounds', { config: requested });
    if (requested !== configPath() || !parts) return;
    roundsData = answer;
    update('rounds');
  } catch (error) { /* the rounds view says why; here the diagram goes without counts */ }
}

// ------------------------------------------------------------------ page
function card(title, subtitle, body, extra) {
  return h('section', { class: 'card' }, h('div', { class: 'card-head' }, h('div', null, h('h2', null, title), subtitle ? h('p', null, subtitle) : null), extra || null), body);
}

export async function render(container, params) {
  signatures = {};
  roundsData = null;
  roundsAt = 0;
  wasLive = isLive();
  showWarnings = (params || {}).show === 'warnings';
  parts = {
    actions: h('div'), figureHead: h('span'), figure: h('div'), now: h('div'), rounds: h('div'), research: h('div'), warnings: h('div'),
    spend: h('div'), limits: h('div'), memory: h('div'), console: createConsole(),
  };
  parts.warningsCard = card('Warnings', 'What looked wrong and still applies (warnings.jsonl of the records folder), newest first; a repeat counts once. A warning never stops anything.', parts.warnings);
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Overview'),
      h('p', null, 'Where the search is, drawn from the workflow file\'s flow; what each round did; the research library; the warnings. All of it is read from the records, so a search started in a terminal shows the same.'))),
    h('div', { class: 'stack' },
      h('section', { class: 'card stack' }, parts.actions),
      h('section', { class: 'card stack' },
        h('div', { class: 'card-head', style: { marginBottom: '0' } }, h('div', null, h('h2', null, 'The search'), h('p', null, 'Its flow, as the workflow file draws it: the highlighted box is where it is now. A click on a box opens it in Settings.')), parts.figureHead),
        parts.figure, parts.now),
      card('Rounds', 'One line per round: where its harness came from, its expected performance and cost (when the workflow\'s summary gives them; the scoring reference\'s above), how many problems it solved, what that used. '
        + 'A program\'s round (the code search): its speedup over round 1, its correct rate, its time per instance and its runs.', parts.rounds,
        button({ label: 'Open the rounds view', icon: 'grid', small: true, tip: 'Every problem in every round, side by side.', onClick: () => navigate('rounds') })),
      card('Research library', 'Start research archives papers/, then one researcher session keeps the top sources there with an index.md. The proposer reads it, read-only.', parts.research),
      parts.warningsCard,
      card('Tokens used so far', 'What this run has used, by kind of token, by role and by base model; calls still running are estimated apart.', parts.spend,
        button({ label: 'Open the LLM ledger', icon: 'ledger', small: true, tip: 'See every call with its full prompt, reply and tokens.', onClick: () => navigate('ledger') })),
      card('Weekly limit', 'How much of the account\'s weekly usage limit is used, how fast this run uses it, and when it would run out.', parts.limits),
      card('Memory (RAM)', 'The resident memory of the run\'s processes, sampled every 10 seconds.', parts.memory),
      card('Console', 'What run.py printed (its warnings start with "Warning:").', parts.console.element)));
  mountUsage({ spend: parts.spend, limits: parts.limits, memory: parts.memory });
  update('state');
  update('plan');
  loadUsage(true);
  loadRounds(true);
  if (showWarnings && parts.warningsCard.scrollIntoView) parts.warningsCard.scrollIntoView({ block: 'start' });
}

// What the action bar shows of a pause: nothing asked, asked and saving, or saving for longer than usual.
function actionsKey() {
  return [mainAction(), runPhase(), pauseAfter(), (runOf() || {}).after_round, Boolean(store.context && store.context.error), isLive() && Boolean(pausingSearch()), walkSummary()];
}

// The clocks of the figure (the time a node has been at work) are written in place, so that the figure is not redrawn every poll.
function tickFigure() {
  for (const element of parts.figure.querySelectorAll('text')) {
    if (element.dataset.since) element.textContent = element.dataset.prefix + elapsedSince(Number(element.dataset.since));
  }
}

export function update(topic) {
  if (!parts) return;
  const run = runOf() || {};
  if (topic === 'config') { signatures = {}; roundsData = null; resetUsage(); parts.console.reset(); loadRounds(true); }
  if (changed('actions', actionsKey())) preserve(parts.actions, () => replace(parts.actions, actionBar()));
  const model = figureModel();
  // The time of a node at work moves in place (tickFigure): it is not part of what is compared, and a redraw keeps the scroll and focus.
  const shape = model && { ...model, onNode: null, nodes: model.nodes.map((node) => ({ ...node, lines: node.lines.map((line) => (line.since ? { ...line, text: line.prefix } : line)) })) };
  if (changed('figure', [shape, configLabel()])) {
    preserve(parts.figure, () => replace(parts.figure, model ? flowFigure(model) : note('info', 'This workflow file has no flow to draw.')));
    replace(parts.figureHead, figureHead());
  }
  tickFigure();
  // The panel carries clocks, so compare what would be shown: an unchanged panel stays as it is.
  const now = nowPanel();
  if (changed('now', now.outerHTML)) preserve(parts.now, () => replace(parts.now, now));
  // The phase counts too: a run that was cancelled keeps its rounds, but no longer has a next one.
  // The problems the rounds evaluated count as well (the reference's line is over them): the run index the strip is drawn from
  // can arrive before or after the one of /api/rounds.
  if (changed('rounds', [run.rounds, run.handover, run.now, roundsData && roundsData.live, roundsData && roundsData.reference, roundsData && evaluated(roundsData),
    store.plan && store.plan.flows, runPhase()])) preserve(parts.rounds, () => replace(parts.rounds, roundsStrip()));
  const research = researchState();
  if (changed('research', [research, outline() && outline().flows && Object.keys(outline().flows)])) preserve(parts.research, () => replace(parts.research, research ? researchCard(research) : note('info', 'The server did not report the research library.')));
  if (changed('warnings', run.warnings)) preserve(parts.warnings, () => replace(parts.warnings, warningsBody()));
  tickClocks(parts.research);
  if (topic === 'state' || topic === 'config') {
    // One more reading when the run stops being live, so the tiles end on its final figures.
    const live = isLive();
    const ended = topic === 'state' && wasLive && !live;
    wasLive = live;
    parts.console.load();
    loadUsage(topic === 'config' || ended);
    loadRounds(ended);
  }
}

export function dispose() {
  if (parts) parts.console.stop();
  unmountUsage();
  parts = null;
}
