// Harnesses: what is in the memory folder, where each harness came from (the seed or a proposal),
// how it did on every problem, and how it differs from the harness it had to beat.

import { get } from '../api.js';
import { h, button, badge, note, replace, fmt, tabs, kv, codeBlock, document_, emptyState, languageOf, spinner, preserve, activate } from '../ui.js';
import { store, configPath, navigate, isLive } from '../store.js';
import { openEvaluation, openCall, verdict, glyph, named, modelCalls } from './drawers.js';
import { tokenTip } from '../usage.js';

const TABS = ['code', 'rationale', 'diff', 'evaluations', 'proposal'];

let root = null;
let data = null;
let selected = null;
let detail = null;
let tab = 'code';
let file = 'harness.py';
let choices = new Map();  // harness -> the comparison base the reader picked for it (or the link named)
let diff = null;          // the comparison on screen: { pair, changes } or { pair, error }
let diffFlight = '';      // the pair being compared right now
let diffCount = 0;
let detailFlight = false;
let lastLoad = 0;
let request = 0;          // newest request for the harness list; an older answer is dropped
let broken = false;       // the last request failed: the next answer is drawn even if nothing changed
let wasLive = false;
let drawn = {};           // what each part of the detail panel was drawn from, so an unchanged part is left alone

const count = (number, word) => `${number} ${word}${number === 1 ? '' : word.endsWith('s') ? 'es' : 's'}`;
const folderName = (path) => String(path || '').split(/[\\/]/).filter(Boolean).pop() || String(path || '');

function runLabel(harness) {
  if (!harness.run_id) return 'placed in memory by hand';
  const run = data.runs[harness.run_id];
  return run ? run.name : 'another run';
}

// Where a harness came from: a copy of the seed harness, a proposal, or a folder placed in memory by hand.
function originText(harness) {
  const run = runLabel(harness);
  if (harness.origin === 'seeded') return `seeded from ${folderName(harness.seed) || 'a seed harness'}, round ${harness.iteration || 1} of ${run}`;
  if (harness.origin === 'proposed') return `proposed in round ${harness.iteration || '?'} of ${run}`;
  return run;
}

function summaryOf(name) {
  return data ? data.harnesses.find((item) => item.name === name) : null;
}

// A harness's record over the problems it met: solved, and what that used (selection compares the solved ones).
function recordText(stats) {
  if (!stats || !stats.problems) return 'not evaluated';
  return `solved ${stats.solved} of ${count(stats.problems, 'problem')}` + (stats.solved ? ` · ${fmt.compact(stats.tokens_weighted_solved)} weighted tokens · ${fmt.seconds(stats.seconds_solved)}`
    + (stats.memory_peak_mb_solved ? ` · ${fmt.mb(stats.memory_peak_mb_solved)} peak memory` : '') + ' on solved' : '');
}

function listItem(harness) {
  const stats = harness.stats || {};
  // A workflow whose run has not started owns no harness yet.
  const mine = Boolean(data.current_run) && harness.run_id === data.current_run;
  const share = stats.problems ? stats.solved / stats.problems : 0;
  return h('button', { type: 'button', class: 'list-item', 'aria-pressed': String(harness.name === selected),
    tip: `Show the code, rationale, changes and evaluations of ${harness.name}.`, dataset: { focus: 'item-' + harness.name },
    onclick: () => select(harness.name) },
  h('div', { class: 'spread' }, h('strong', { class: 'mono' }, harness.name),
    h('span', { class: 'row' },
      harness.name === data.best ? badge('best', 'good', 'crown') : null,
      harness.origin === 'seeded' ? badge('seeded', 'info') : null,
      harness.status === 'invalid' ? badge('invalid', 'bad') : null,
      harness.unreadable ? badge('not readable', 'warn', 'alert') : null,
      !harness.has_source && !harness.unreadable ? badge('no code yet', 'warn') : null)),
  h('span', { class: 'tiny muted' }, originText(harness), mine ? '' : ' (not this run)'),
  stats.problems ? h('div', { class: 'meter lead', style: { gridTemplateColumns: '1fr 44px' } },
    h('div', { class: 'meter-track' }, h('div', { class: 'meter-fill', style: { width: Math.round(share * 100) + '%' } })), h('b', null, `${stats.solved}/${stats.problems}`))
    : h('span', { class: 'tiny muted' }, 'not evaluated'),
  stats.problems ? h('span', { class: 'tiny muted' }, recordText(stats)) : null);
}

// The incumbent a harness faced: recorded in its result once the round is over, read from the run while it is on.
function facedBy(summary) {
  if (summary.faced) return summary.faced;
  const run = store.run && store.run.run;
  const entry = run && (run.rounds || []).find((item) => item.harness === summary.name);
  return (entry && entry.incumbent) || null;
}

function comparable(name, summary) {
  return Boolean(name) && name !== summary.name && data.harnesses.some((item) => item.name === name && item.has_source);
}

// What the Changes tab compares with: the reader's own choice for this harness if there is one, otherwise the
// incumbent it faced, otherwise the newest earlier harness. Worked out afresh for every harness that is opened.
function baseOf(summary) {
  const picked = choices.get(summary.name);
  if (comparable(picked, summary)) return picked;
  const faced = facedBy(summary);
  if (comparable(faced, summary)) return faced;
  const earlier = data.harnesses.filter((item) => item.number < summary.number && item.has_source);
  return earlier.length ? earlier[earlier.length - 1].name : null;
}

function pairOf(base) {
  return `${base}>${selected}:` + detail.files.map((item) => `${item.name}=${item.size}`).join(',');
}

async function select(name) {
  const config = configPath();
  selected = name;
  detail = null;
  diff = null;
  drawn = {};
  drawList();
  replace(root.detail, spinner('Loading ' + name));
  let next;
  try {
    next = await get('/api/harness', { config, name });
  } catch (error) {
    if (root && selected === name && config === configPath()) replace(root.detail, note('bad', error.message));
    return;
  }
  // Another harness, or another workflow, was chosen while this one loaded: its own request draws it.
  if (!root || selected !== name || config !== configPath()) return;
  detail = next;
  if (!detail.files.some((item) => item.name === file)) file = 'harness.py';
  if (root.against) {  // A link that names what to compare with: it is this harness's choice.
    choices.set(name, root.against);
    root.against = null;
  }
  replace(root.detail, root.head, root.tabs, root.content);
  drawDetail();
}

// Read the selected harness again without clearing the panel: its code, proposal or result changed during a run.
async function refreshDetail() {
  const config = configPath();
  const name = selected;
  if (!name || !detail || detailFlight) return;
  detailFlight = true;
  try {
    const next = await get('/api/harness', { config, name });
    if (!root || selected !== name || config !== configPath() || !detail) return;
    detail = next;
    drawDetail();
  } catch (error) {
    // What is on screen stays; the next poll asks again.
  } finally {
    detailFlight = false;
  }
}

async function compare(base, pair) {
  if (diffFlight === pair) return;
  diffFlight = pair;
  const config = configPath();
  let result;
  try {
    result = await get('/api/diff', { config, a: base, b: selected });
  } catch (error) {
    result = { error: error.message };
  }
  if (diffFlight === pair) diffFlight = '';
  const summary = root && detail ? summaryOf(selected) : null;
  // The choice changed while this was in flight: the request for the new pair draws itself.
  if (!summary || config !== configPath() || baseOf(summary) !== base || pairOf(base) !== pair) return;
  diff = { pair, id: (diffCount += 1), changes: result.changes || [], error: result.error || '' };
  drawDetail();
}

// Redraw one part of the detail panel only when what it shows has changed. The parts that stay keep their scroll
// position, their Source/Rendered switch and the keyboard focus through the redraws of a live run.
function part(key, value, paint) {
  const signature = JSON.stringify(value);
  if (drawn[key] === signature) return;
  drawn[key] = signature;
  paint();
}

function proposalState(attempt) {
  if (attempt.state) return attempt.state;
  // A server that does not report the state yet: an error text means failed, no process record means it never ended.
  return attempt.error ? 'error' : attempt.finished ? 'ok' : isLive() ? 'running' : 'interrupted';
}

function changesView(others, base, faced) {
  const chooser = h('select', { 'aria-label': 'Compare against', style: { width: 'auto' }, dataset: { focus: 'against' },
    tip: 'The harness to compare with. The default is the incumbent this harness had to beat, or else the harness before it.',
    onchange: (event) => { choices.set(selected, event.target.value); drawDetail(); } },
  base ? null : h('option', { value: '', disabled: true, selected: true }, 'choose a harness'),
  others.map((item) => h('option', { value: item.name, selected: item.name === base }, item.name + (item.name === faced ? ' (the incumbent it faced)' : ''))));
  const line = h('div', { class: 'row' }, h('span', null, 'Changes from'), chooser, h('span', null, 'to ', h('strong', { class: 'mono' }, selected)));
  if (!base) {
    return h('div', { class: 'stack' }, line,
      note('info', `${selected} is the earliest harness here, so there is nothing earlier to compare it with. To compare it with a later harness, choose that harness above.`));
  }
  const pair = pairOf(base);
  if (!diff || diff.pair !== pair) {
    compare(base, pair);
    return h('div', { class: 'stack' }, line, spinner('Comparing'));
  }
  if (diff.error) {
    return h('div', { class: 'stack' }, line, note('bad', h('strong', null, 'The comparison could not be read: '), diff.error,
      h('div', { class: 'row' }, button({ label: 'Try again', icon: 'refresh', small: true, tip: 'Compare the two harnesses again.', onClick: () => { diff = null; drawDetail(); } }))));
  }
  const changed = diff.changes.filter((change) => change.status !== 'unchanged');
  const same = diff.changes.filter((change) => change.status === 'unchanged');
  return h('div', { class: 'stack' },
    line,
    changed.length ? changed.map((change) => {
      const block = codeBlock(change.diff, { language: 'diff', label: change.file + ' diff', name: change.file + '.diff' });
      block.querySelector('pre').dataset.keep = 'diff-' + change.file;
      return h('div', null,
        h('div', { class: 'row', style: { marginBottom: '6px' } }, h('strong', { class: 'mono' }, change.file), badge(change.status, change.status === 'added' ? 'good' : change.status === 'removed' ? 'bad' : 'warn')),
        block);
    }) : note('info', 'The two bundles are identical.'),
    same.length ? h('p', { class: 'small muted' }, 'Unchanged: ', same.map((change) => change.file).join(', ')) : null);
}

function codeView() {
  if (!detail.files.length) return note('info', 'This harness has no code yet: the proposer has not delivered it.');
  const current = detail.files.find((item) => item.name === file) || detail.files[0];
  const block = codeBlock(current.text, { language: languageOf(current.name), label: current.name, name: current.name, wrap: !current.name.endsWith('.py') });
  block.querySelector('pre').dataset.keep = 'code-' + current.name;
  const links = (detail.integrity && detail.integrity.links) || [];
  return h('div', { class: 'stack' },
    detail.integrity && !detail.integrity.ok ? note('bad', 'These files no longer match the hashes recorded when the harness was frozen for evaluation. Its scores describe the frozen version, not what is on disk now.',
      links.length ? ` The folder also holds ${links.length === 1 ? 'a link' : 'links'} (${links.join(', ')}), which run.py does not accept in a harness and which ${links.length === 1 ? 'is' : 'are'} not shown here.` : '') : null,
    h('div', { class: 'row' }, detail.files.map((item) => named(button({ label: item.name, small: true, pressed: item.name === current.name, icon: 'file',
      tip: `Show ${item.name} (${fmt.bytes(item.size)}).`, onClick: () => { file = item.name; drawDetail(); } }), 'file-' + item.name))),
    current.truncated ? note('info', 'This file is long; only the beginning is shown.') : null,
    block);
}

// Every evaluation of the harness, from the detail (which carries the judge's bugs) or else from the list.
function evaluationsView(summary) {
  const source = detail && Array.isArray(detail.evaluations) ? detail.evaluations : summary.evaluations;
  const rows = [...source].sort((a, b) => String(a.comparison).localeCompare(String(b.comparison), undefined, { numeric: true }) || String(a.problem).localeCompare(String(b.problem)));
  if (!rows.length) return note('info', 'This harness has not been evaluated.');
  const stats = summary.stats || {};
  return h('div', { class: 'stack' },
    h('p', { class: 'small muted' }, 'A harness is evaluated as the challenger in its own round. In a later round that it survives as the incumbent, run.py reuses that evaluation of a problem; '
      + 'only a problem it has not met yet is evaluated again (or every problem, with search.reevaluate_incumbent). '
      + 'The record above counts each problem once, with the evaluation marked ●. A problem marked added was added to the problem folder after the run started and evaluated outside the round (run.py add-problems).'),
    stats.problems ? h('p', { class: 'small' }, h('strong', null, `Solved ${stats.solved} of ${count(stats.problems, 'problem')}`),
      ` (${stats.pass} pass, ${stats.pass_with_fix} pass with fix, ${stats.reject} rejected, ${stats.failures} harness failed${stats.limit_exceeded ? `, ${stats.limit_exceeded} stopped at the limit` : ''}). `,
      `On the solved problems: ${fmt.compact(stats.tokens_weighted_solved)} weighted tokens, ${fmt.seconds(stats.seconds_solved)}${stats.memory_peak_mb_solved ? `, ${fmt.mb(stats.memory_peak_mb_solved)} mean peak memory` : ''}. `
      + `On all: ${fmt.compact(stats.tokens_weighted)} weighted tokens (${fmt.compact(stats.tokens_total)} tokens), ${fmt.seconds(stats.seconds)}${stats.memory_peak_mb ? `, ${fmt.mb(stats.memory_peak_mb)} mean peak memory` : ''}, ${count(stats.calls || 0, 'base model call')}.`) : null,
    h('div', { class: 'table-wrap', dataset: { keep: 'evaluations' } }, h('table', null,
      h('thead', null, h('tr', null, h('th', null, ''), h('th', null, 'In the round of'), h('th', null, 'As'), h('th', null, 'Problem'), h('th', null, 'Verdict'),
        h('th', { class: 'num', tip: 'Weighted tokens: each kind of token counted with its weight.' }, 'Weighted tokens'), h('th', { class: 'num' }, 'Time'),
        h('th', { class: 'num', tip: 'The peak resident memory (RAM) of the harness run.' }, 'Peak memory'), h('th', null, 'Calls per model'), h('th', null, 'What the judge reported'))),
      h('tbody', null, rows.map((row) => {
        const view = verdict({ state: row.scored ? 'scored' : 'queued', category: row.category, score: row.score });
        return h('tr', { class: 'clickable', tabindex: '0', tip: 'Open this evaluation: verdict, proof, the harness run and the judge\'s calls.', dataset: { focus: 'evaluation-' + row.dir },
          ...activate(() => openEvaluation(row.dir)) },
        h('td', { tip: row.counted ? 'The evaluation counted for this problem in the record above.' : null }, row.counted ? '●' : ''),
        h('td', { class: 'mono small' }, row.comparison), h('td', null, row.role),
        h('td', { class: 'mono small' }, row.problem, row.outside_round ? [' ', h('span', { class: 'badge info', tip: 'Added to the problem folder after the run started: evaluated outside the round (run.py add-problems). The round\'s batch does not list it until the run is continued with it.' }, 'added')] : null),
        h('td', null, h('span', { class: 'row' }, glyph(view), row.scored ? view.label : row.unreadable ? 'not readable' : 'not finished', row.fixed ? badge('fixed proof', 'info') : null)),
        h('td', { class: 'num', tip: row.tokens ? tokenTip(row.tokens) : null }, row.scored && row.tokens ? fmt.compact(row.tokens.weighted) : '-'), h('td', { class: 'num' }, row.scored ? fmt.seconds(row.seconds) : '-'),
        h('td', { class: 'num' }, row.scored && row.memory_peak_mb !== null && row.memory_peak_mb !== undefined ? fmt.mb(row.memory_peak_mb) : '-'),
        h('td', { class: 'small' }, row.scored ? modelCalls(row.models) || '0' : '-'),
        h('td', { class: 'small', style: { maxWidth: '360px' } }, row.bugs ? fmt.short(row.bugs, 160) : row.error ? fmt.short(row.error, 160) : ''));
      })))));
}

// What run.py wrote for the proposer before this harness was proposed: the memory index (workspace/memory_index.md).
function memoryIndexView() {
  const index = detail.memory_index;
  if (!index) return null;
  return h('details', null, h('summary', null, 'What the proposer was shown: the memory index'),
    h('p', { class: 'small muted' }, `run.py writes this index of the memory folder before every proposal; only the newest one is kept (${fmt.full(index.written)}). `
      + 'The proposer also reads context.json and current_batch.json in its workspace, and the memory and answer files the index points to.'),
    index.truncated ? note('info', 'The index is long; only its beginning is shown.') : null,
    document_(index.text, { label: 'memory_index.md', name: 'memory_index.md' }));
}

function proposalView() {
  if (detail.kind === 'seeded') {
    return h('div', { class: 'stack' },
      note('info', h('strong', null, 'Seeded, not proposed. '), `run.py copied the seed harness ${detail.seed || ''} into this round; no proposer call was made.`),
      detail.seed_files && detail.seed_files.length ? h('p', { class: 'small' }, 'Files copied from the seed: ', detail.seed_files.join(', ')) : null);
  }
  const index = memoryIndexView();
  if (!detail.proposals.length) {
    return h('div', { class: 'stack' }, note('info', 'No proposal attempt is recorded for this harness. It was probably placed in the memory folder by hand.'), index);
  }
  const marks = { ok: ['completed', 'good'], error: ['failed', 'bad'], interrupted: ['interrupted', 'warn'], running: ['running', 'accent live'] };
  return h('div', { class: 'stack' }, index, detail.proposals.map((attempt) => {
    const state = proposalState(attempt);
    const sources = attempt.sources || [];
    return h('div', { class: 'card stack' },
      h('div', { class: 'spread' },
        h('div', { class: 'row' }, h('h3', null, attempt.name), badge(...(marks[state] || [state, 'warn'])),
          attempt.seconds ? h('span', { class: 'small muted' }, fmt.seconds(attempt.seconds)) : null, h('span', { class: 'small muted' }, fmt.full(attempt.started))),
        named(button({ label: 'Open the call', icon: 'ledger', small: true, tip: 'Show the full prompt this proposer call received, everything it read and ran, and what it wrote.', onClick: () => openCall(attempt.id) }), 'ledger-' + attempt.name)),
      attempt.error ? note('bad', attempt.error) : null,
      state === 'interrupted' ? note('warn', 'This attempt was stopped before it finished. A resumed search asks the proposer again, in a new attempt.') : null,
      sources.length ? h('div', null, h('h3', null, 'Sources the proposer reported'),
        h('p', { class: 'small muted' }, 'Self-reported by the proposer, not verified. ', attempt.web_events ? `The proposer's CLI recorded ${attempt.web_events} web event${attempt.web_events === 1 ? '' : 's'} (searches and fetches).` : ''),
        h('div', { class: 'table-wrap', style: { marginTop: '6px' } }, h('table', null,
          h('thead', null, h('tr', null, h('th', null, 'Kind'), h('th', null, 'Source'), h('th', null, 'Access'), h('th', null, 'Ideas'), h('th', null, 'Used'))),
          h('tbody', null, sources.filter(Boolean).map((source) => h('tr', null, h('td', null, source.kind), h('td', null, h('div', null, source.title || ''), h('div', { class: 'tiny muted mono' }, source.source || '')),
            h('td', null, source.access), h('td', null, source.ideas), h('td', null, source.used_in_harness ? 'yes' : 'no'))))))) : null,
      attempt.research_notes ? h('details', null, h('summary', null, 'Research notes (research.md)'), document_(attempt.research_notes, { label: 'research.md' })) : null);
  }));
}

function outcomeText(result, decision) {
  if (!result) return 'Round not finished';
  if (result.status === 'invalid') return `Invalid candidate: ${result.error}`;
  const reason = decision && decision.reason ? ` ${decision.reason}` : '';
  if (result.winner_harness === selected) return (result.incumbent_harness ? 'Won its round and became the incumbent.' : 'First valid harness: became the incumbent.') + reason;
  return `Did not beat ${result.incumbent_harness}.` + reason;
}

function drawDetail() {
  if (!root || !detail || !data) return;
  const summary = summaryOf(selected);
  if (!summary) return;
  const stats = summary.stats || {};
  const result = detail.result;
  const outcome = outcomeText(result, detail.decision);
  const seeded = detail.kind === 'seeded';
  part('head', [selected, data.best === selected, originText(summary), stats, summary.has_source, outcome, detail.batch, detail.dir], () => replace(root.head,
    h('div', { class: 'spread' },
      h('div', { class: 'row' }, h('h2', { class: 'mono' }, selected), selected === data.best ? badge('exported as best', 'good', 'crown') : null, seeded ? badge('seeded', 'info') : null),
      h('div', { class: 'row' },
        button({ label: 'Solve one problem with it', icon: 'solve', small: true, disabled: summary.has_source ? false : 'This harness has no code yet.', tip: 'Go to Solve one with this harness selected.', onClick: () => navigate('solve', { harness: selected }) }),
        button({ label: 'Its calls', icon: 'ledger', small: true, tip: 'Open the LLM ledger filtered to this harness.', onClick: () => navigate('ledger', { harness: selected }) }))),
    kv([
      ['Origin', originText(summary)],
      ['Outcome', outcome],
      ['Record', recordText(stats) + (stats.problems ? `; ${stats.pass} pass, ${stats.pass_with_fix} pass with fix, ${stats.reject} rejected, ${stats.failures} harness failed${stats.limit_exceeded ? `, ${stats.limit_exceeded} stopped at the limit` : ''}; ${count(stats.calls || 0, 'base model call')}` : '')],
      ['Problems of its round', detail.batch.length ? detail.batch.join(', ') : null],
      ['Folder', h('span', { class: 'mono small' }, detail.dir)],
    ])));
  const items = [
    { id: 'code', label: 'Code and prompts', count: detail.files.length, tip: 'harness.py and the prompt files bundled with it.' },
    { id: 'rationale', label: 'Rationale', tip: seeded ? 'What run.py wrote about the seed it copied.' : 'The proposer\'s own explanation of the design.' },
    { id: 'diff', label: 'Changes', tip: 'What this harness changed relative to another one, by default the incumbent it faced.' },
    { id: 'evaluations', label: 'Evaluations', count: summary.evaluations.length, tip: 'Every time this harness was run on a problem and judged.' },
    { id: 'proposal', label: seeded ? 'Seed' : 'Proposal', count: seeded ? undefined : detail.proposals.length, tip: seeded ? 'The seed harness this one was copied from.' : 'The proposer calls that produced this harness, what they were shown, and the sources they reported.' },
  ];
  part('tabs', [tab, items.map((item) => [item.label, item.count])], () => preserve(root.tabs, () => replace(root.tabs, tabs(items, tab, (next) => { tab = next; drawDetail(); }))));
  let shows;
  let content;
  if (tab === 'code') {
    shows = [selected, file, detail.files, detail.integrity];
    content = codeView;
  } else if (tab === 'rationale') {
    shows = [selected, detail.rationale];
    content = () => (detail.rationale ? document_(detail.rationale, { label: 'rationale.md', name: 'rationale.md' }) : note('info', 'No rationale.md was written for this harness.'));
  } else if (tab === 'diff') {
    const others = data.harnesses.filter((item) => item.name !== selected && item.has_source);
    const base = others.length ? baseOf(summary) : null;
    const faced = facedBy(summary);
    // The pair is part of what is shown: when the files change under a comparison in flight, it is asked for again.
    const pair = base ? pairOf(base) : '';
    shows = [selected, others.map((item) => item.name), faced, pair, diff && diff.pair === pair ? diff.id : 0];
    content = () => (others.length ? changesView(others, base, faced) : note('info', 'There is no other harness to compare with yet.'));
  } else if (tab === 'evaluations') {
    shows = [selected, summary.evaluations, summary.stats, detail.evaluations];
    content = () => evaluationsView(summary);
  } else {
    shows = [selected, detail.kind, detail.seed, detail.proposals, detail.memory_index, detail.proposals.some((attempt) => !attempt.state) && isLive()];
    content = proposalView;
  }
  part('content', [tab, shows], () => preserve(root.content, () => replace(root.content, content())));
}

function drawList() {
  if (!root || !data) return;
  preserve(root.list, () => replace(root.list, data.harnesses.length ? [...data.harnesses].reverse().map(listItem) : h('p', { class: 'muted small' }, 'No harness in this memory folder yet.')));
}

async function load(force) {
  const config = configPath();
  if (!config || (!force && Date.now() - lastLoad < 4000)) return;
  lastLoad = Date.now();
  const mine = (request += 1);
  try {
    const next = await get('/api/harnesses', { config });
    // An answer for a workflow that is no longer selected, or one a newer request replaced, is dropped.
    if (!root || mine !== request || config !== configPath()) return;
    const before = JSON.stringify(summaryOf(selected) || null);
    const changed = broken || JSON.stringify(next) !== JSON.stringify(data);
    broken = false;
    data = next;
    if (changed) {
      if (!data.harnesses.length) {
        selected = null;
        detail = null;
        replace(root.page, emptyState('No harnesses yet', 'Round 1 adds the seed harness (or the proposer\'s first one), and every later round one more. They appear here with their code, rationale and results as soon as a search starts.'));
        return;
      }
      if (root.split.parentNode !== root.page) replace(root.page, root.split);
      drawList();
      if (!selected || !summaryOf(selected)) {
        await select(root.wanted && summaryOf(root.wanted) ? root.wanted : (data.best || data.harnesses[data.harnesses.length - 1].name));
        return;
      }
    }
    if (!detail) return;  // select() is still loading it and will draw it.
    // The harness on screen changed, or its round is still going: read its code, proposal and result again.
    const summary = summaryOf(selected);
    if (JSON.stringify(summary) !== before || (isLive() && !summary.result)) refreshDetail();
    else if (changed) drawDetail();
  } catch (error) {
    if (!root || mine !== request || config !== configPath()) return;
    broken = true;
    replace(root.page, note('bad', error.message));
  }
}

export async function render(container, params) {
  data = null;
  detail = null;
  selected = null;
  diff = null;
  drawn = {};
  tab = TABS.includes(params.tab) ? params.tab : 'code';
  choices = new Map();
  wasLive = isLive();
  root = {
    page: h('div'), list: h('div', { class: 'list' }), detail: h('div', { class: 'stack' }),
    head: h('div', { class: 'stack' }), tabs: h('div'), content: h('div'),
    wanted: params.name || null, against: params.against || null,
  };
  root.split = h('div', { class: 'split' }, root.list, h('div', { class: 'card stack' }, root.detail));
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Harnesses'),
      h('p', null, 'Everything in the memory folder. A harness is one Python file defining solve(problem, llm) plus optional prompt files. Round 1 copies the seed harness when one is set; in every other round the proposer writes one after reading all the earlier ones.'))),
    root.page);
  replace(root.page, spinner('Reading the memory folder'));
  await load(true);
}

export function update(topic) {
  if (!root) return;
  if (topic === 'config') {
    // Nothing of the previous workflow stays on screen while the new one loads.
    data = null;
    selected = null;
    detail = null;
    diff = null;
    drawn = {};
    choices = new Map();
    wasLive = false;
    replace(root.page, spinner('Reading the memory folder'));
    load(true);
  } else if (topic === 'state') {
    const stopped = wasLive && !isLive();
    wasLive = isLive();
    load(stopped);  // One more read when the run stops, so its last proposal and results are not left half-shown.
    if (stopped) refreshDetail();
  }
}

export function dispose() {
  root = null;
}
