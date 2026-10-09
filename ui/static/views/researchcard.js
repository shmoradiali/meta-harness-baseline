// The research card of the Overview: where the library stands (never run, running, paused, finished, abandoned, stopped, old format), what the
// researcher is doing, and the buttons for that state. The card is drawn from plain data (researchState()), so the page
// can compare it with the last one and leave an unchanged card, with its buttons, alone.

import { h, button, badge, note, fmt, plural, named } from '../ui.js';
import {
  store, navigate, folderName, interruptionText, elapsedSince, outline, researchInfo, researchJob, researchOutside, pausingResearch,
  researchFlowName, researchStep, sessionWarnings,
} from '../store.js';
import { continueResearch, startResearch, stopResearch, forceStopResearch } from '../actions.js';
import { flowOf, field } from '../flow.js';
import { plainFlowFigure } from '../diagram.js';
import { openCall } from './drawers.js';
import { sessionMark } from './call.js';

const BADGES = { running: ['running', 'accent live'], paused: ['paused', 'warn'], finished: ['finished', 'good'], abandoned: ['abandoned', 'warn'], stopped: ['stopped', 'warn'], v1: ['old format', 'warn'] };

// What the card shows, as plain data; null when the server did not report the library.
export function researchState() {
  const info = researchInfo();
  if (!info) return null;
  const session = info.session || null;
  const running = Boolean(researchJob() || researchOutside());
  const asked = running ? pausingResearch() : null;
  let state = session ? session.state : 'never';
  // A session whose process is gone without pausing: what happened, and Continue research.
  if (state === 'running' && !running && !(store.run && store.run.research_job)) state = 'stopped';
  if (running) state = 'running';
  return { state, session, papers: info.papers || {}, running, pausing: asked ? { since: asked.since, late: asked.late, forced: asked.forced } : null,
    job: researchJob() ? { id: researchJob().id, started: researchJob().started_at } : null, restored: info.restored || null };
}

// papers/ holds a library that Restore brought back after the session ended (scan.restored_library), not the session's own:
// which one, and where the session's own went. null when it holds the session's own.
export function restoredWords(restored, papersFolder) {
  if (!restored) return null;
  const at = fmt.epoch(restored.at);
  return `${folderName(papersFolder) || 'papers'}/ holds the library restored${at ? ` at ${fmt.time(at)}` : ''} from ${restored.from}; `
    + `this session's own library is archived as ${restored.kept_as}.`;
}

// Pause research, then Pausing…, then (only once the pause is late) Force stop, which asks first.
function stopButton(model) {
  const pausing = model.pausing;
  let options;
  if (pausing && pausing.forced) {
    const why = 'Force stop was asked for: run.py research and everything it started are being ended now.';
    options = { label: 'Force-stopping…', icon: 'clock', disabled: why, tip: why, onClick: forceStopResearch };
  } else if (pausing && pausing.late) {
    options = { label: 'Force stop (unsaved work is lost)', icon: 'stop', onClick: forceStopResearch,
      tip: 'Still pausing: kill run.py research and every model process it started, now. You are asked to confirm first.' };
  } else if (pausing) {
    const why = 'The interrupt was sent. run.py research is saving the session and exits by itself.';
    options = { label: 'Pausing…', icon: 'clock', disabled: why, tip: why, onClick: stopResearch };
  } else {
    options = { label: 'Pause research', icon: 'stop', onClick: stopResearch,
      tip: 'Interrupt run.py research once: it saves the session and exits by itself. The papers folder keeps what was downloaded; Continue research resumes the session.' };
  }
  return named('research-stop', button({ small: true, kind: 'danger', ...options }));
}

// What papers/ holds, in a line.
function holdsWords(papers) {
  const where = `${folderName(papers.folder) || 'papers'}/`;
  if (!papers.items) return `${where} holds nothing but .gitkeep`;
  return `${where} holds ${plural(papers.items, 'item')}${papers.bytes ? ` (${fmt.bytes(papers.bytes)})` : ''}: ${(papers.names || []).slice(0, 8).join(', ')}${papers.items > (papers.names || []).length ? ', …' : ''}`;
}

// The notice of each state, and the buttons that go with it.
function stateNotice(model, researcher, since, buttons) {
  const session = model.session;
  const where = `${folderName(model.papers.folder) || 'papers'}/`;
  if (model.state === 'running') {
    const live = session && session.live;
    return [note('info', h('strong', null, `${researcher} working${since ? ` · ${elapsedSince(since)}` : ''}. `),
      live ? `${plural(live.web_searches || 0, 'web search')}, ${plural(live.fetches || 0, 'page')} fetched, ${plural(live.files || 0, 'file')} saved in ${where} so far.` : 'Its counts appear as the session goes.',
      model.pausing ? h('div', { class: 'small' }, model.pausing.late
        ? `Still pausing since ${fmt.time(model.pausing.since)}: it is saving the session. The UI does nothing on its own; wait for it, or force-stop it.`
        : `Pausing since ${fmt.time(model.pausing.since)}: it saves the session and exits by itself.`) : null),
    [stopButton(model), buttons.call]];
  }
  if (model.state === 'paused') {
    const why = session.reason === 'blocked' ? `blocked: ${session.message || 'a step could not run'}` : session.reason === 'requested' ? 'paused on request' : session.message || interruptionText(session);
    return [note('warn', h('strong', null, 'Research paused: '), why, ' The papers folder keeps what was downloaded; Continue research resumes the same session.'),
      [buttons.continue, buttons.start('Start new research'), buttons.call]];
  }
  if (model.state === 'finished') {
    const result = session.result || {};
    const keepTop = session.keep_top;
    const over = keepTop && result.sources > keepTop;
    return [note(over || !result.index ? 'warn' : 'good',
      h('strong', null, result.index ? `${where}index.md: ${plural(result.sources || 0, 'source')}, ${plural(result.files || 0, 'file')}` : `${where} holds no index.md`),
      ` · ${fmt.time(fmt.epoch(session.ended))}`, keepTop ? ` · keep top ${keepTop}` : '',
      over ? h('div', { class: 'small' }, `More sources than keep_top (${keepTop}): the ${researcher} kept more than it was asked to.`) : null),
    [named('research-library', button({ label: 'Open the library', icon: 'book', small: true, tip: 'Show index.md and the papers.', onClick: () => navigate('library') })), buttons.start('Start research'), buttons.call]];
  }
  if (model.state === 'stopped') {
    return [note('warn', h('strong', null, 'The research process is gone without pausing. '), session.message || '',
      ' The session id was saved before the CLI started: Continue research resumes it.'),
    [buttons.continue, buttons.start('Start new research'), buttons.call]];
  }
  if (model.state === 'abandoned') {
    // run.py research skips an abandoned session: pressing Continue would begin a new one (and archive the papers).
    return [note('warn', h('strong', null, 'Research abandoned. '), session.message || '',
      ` It is not resumed: Start research begins a new session, after the contents of ${where} are archived.`),
    [buttons.start('Start new research'), buttons.call]];
  }
  if (model.state === 'v1') {
    return [note('info', h('strong', null, 'The newest research session is of the old format. '),
      `It is shown as it was, read only. Start research begins a session of this version, after the contents of ${where} are archived.`),
    [buttons.start('Start research')]];
  }
  return [note('info', `No research session yet. ${holdsWords(model.papers)}.`), [buttons.start('Start research')]];
}

// When the researcher's clock starts and what it ends at: from the session's start to now while it runs, else to when it
// ended. With the server's clock of the session's newest call (session.clock), a resumed session counts on from its
// earlier calls instead (the running call's start less the time they took), and one that is not running shows the time its
// calls worked, not the hours it waited between them. { since, until, word }.
function timing(model) {
  const session = model.session || {};
  const clock = session.clock && typeof session.clock === 'object' ? session.clock : null;
  const linked = clock && clock.session && typeof clock.session === 'object' ? clock.session : null;
  if (linked && model.running && clock.status === 'running' && clock.started) {
    return { since: clock.started - (Number(linked.before) || 0), until: null, word: 'running for' };
  }
  const until = model.running ? null : fmt.epoch(session.ended);
  if (linked && !model.running && until && linked.seconds !== null && linked.seconds !== undefined) {
    return { since: until - Number(linked.seconds), until, word: model.state === 'finished' ? 'took' : 'worked' };
  }
  return { since: model.job ? model.job.started : fmt.epoch(session.started), until, word: until ? 'took' : 'running for' };
}

// The line under the notice about the researcher's session: the call it resumed, or why a new session began.
function sessionLine(model) {
  const clock = model.session && model.session.clock;
  const mark = clock ? sessionMark(clock) : '';
  return mark ? h('div', { class: 'small muted' }, `${clock.call}: ${mark}.`) : null;
}

export function researchCard(model) {
  const session = model.session;
  const [label, kind] = model.state === 'never' ? ['never run', ''] : BADGES[model.state] || [model.state, ''];
  const { since, until, word } = timing(model);
  const started = model.job ? model.job.started : fmt.epoch(session && session.started);
  const clock = since ? [h('span', { class: 'small muted' }, `started ${fmt.time(started || since)}`),
    h('span', { class: 'small muted', dataset: { since: String(since), until: until ? String(until) : '', word } })] : [];
  const researcher = field(researchStep(), 'model') || 'researcher';
  const buttons = {
    call: session && session.call ? named('research-call', button({ label: 'Open the call', icon: 'ledger', small: true, kind: 'ghost', onClick: () => openCall(session.call),
      tip: `Open the ${researcher}'s call: the exact prompt sent, every event of the session (searches, fetches, sub-agents), its tokens and its files.` })) : null,
    start: (text) => named('research-start', button({ label: text, icon: 'search', small: true, onClick: startResearch, tip: 'Open the Start research dialog: task, keep top, model, and what goes to the archive.' })),
    continue: named('research-continue', button({ label: 'Continue research', icon: 'play', small: true, kind: 'primary', onClick: continueResearch,
      tip: 'Resume the saved session (run.py research): nothing goes to the archive.' })),
  };
  const [notice, row] = stateNotice(model, researcher, since, buttons);
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, badge(label, kind), ...clock),
    notice,
    model.state !== 'never' ? sessionLine(model) : null,
    model.state !== 'never' ? h('div', { class: 'small' }, holdsWords(model.papers)) : null,
    model.restored ? note('info', restoredWords(model.restored, model.papers.folder)) : null,
    session && session.task ? h('div', { class: 'small' }, h('strong', null, 'Task: '), fmt.short(session.task, 300)) : null,
    sessionWarnings(session).length ? note('warn', h('strong', null, 'Warnings: '), sessionWarnings(session).join('; ')) : null,
    h('div', { class: 'row' }, row.filter(Boolean)),
    figure(model));
}

// The research flow, drawn the same way as the search, small.
function figure(model) {
  const flow = flowOf(outline(), researchFlowName());
  if (!flow) return null;
  const state = model.state === 'running' ? 'active' : model.state === 'finished' ? 'done' : model.state === 'paused' ? 'paused' : 'idle';
  return plainFlowFigure(outline(), flow, { label: 'The research flow' }, Object.fromEntries((flow.nodes || []).map((node) => [node.id, state])));
}

// The clocks of the card are kept current in place: redrawing the card on every poll would replace its buttons.
export function tickClocks(container) {
  for (const element of container.querySelectorAll('[data-since]')) {
    const since = Number(element.dataset.since);
    const until = element.dataset.until ? Number(element.dataset.until) : null;
    const word = element.dataset.word || (until ? 'took' : 'running for');
    element.textContent = ` · ${word} ${fmt.seconds(Math.max(0, (until || (store.run ? store.run.now : Date.now() / 1000)) - since))}`;
  }
}
