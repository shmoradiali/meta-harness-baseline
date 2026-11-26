// Programs: the program (or harness) every round evaluated (rounds/NN/harness/, the frozen copy), where it came from (harness.json:
// the seed folder or the proposer's src/, and the sha256 of each file), the proposer's rationale.md, the proposal's
// calls, and what it changed against any other round's harness. Read from the records with the generic file
// endpoints; the comparison is worked out in the page. In the code search a round evaluates a program instead (the same
// folder: build.sh and its sources, in folders of their own too): the page calls it the round's program, gives its figures
// (figures.js), its build (the build step's marker: its status, time and the end of build.log), its running time (the Time
// tab: timing.js, by instance and by function over the round's profiles) and its review (the Review tab: every version the
// checker read in the round, the rejected ones with the checker's reasons, and the changes from one version to the next).
// The pool: the programs a search starts from, when the workflow names other runs' records among its folders (a folder that
// is a run's rounds/: matching-search.yaml's pool_records_*). Each is round 1 of its run, read through that run's workflow
// file (its run.json names it): its files, build, running time, and the README.md (and NOTES.md) beside its sources. The
// Compare view (compare.js) shows the chosen programs' times on every instance side by side, pool and rounds alike.

import { get } from '../api.js';
import { h, button, badge, note, replace, fmt, tabs, kv, emptyState, spinner, preserve, reportError } from '../ui.js';
import { codeBlock, document_, languageOf } from '../text.js';
import { configPath, isLive, navigate, runOf, folderName, handoverOf, outline, localPath } from '../store.js';
import { openCall } from './drawers.js';
import { reviewSteps, visitName, visitsOf } from '../flow.js';
import { callName, sessionMark, viewButton } from './call.js';
import { tokenPanel, proposerBlock } from './tokens.js';
import { renderTime } from './timing.js';
import { compareView, figuresOf } from './compare.js';
import { loadPool } from '../pool.js';
import {
  performanceText, costText, ratioText, firstName, percentText, usd, EXPECTED_TIP, isProgram, programText, programParts, runsText, secondsText,
  figuresTip,
} from '../figures.js';

const TABS = ['code', 'review', 'time', 'rationale', 'diff', 'proposal', 'source', 'notes'];

let root = null;
let index = null;      // /api/rounds: which rounds have a harness, and their figures
let selected = null;   // the round on screen
let detail = null;     // that round's harness: { round, folder, files: [{name, size, text}], marker, rationale, calls }
let cache = new Map(); // round -> its detail, for the comparison
let tab = 'code';
let file = 'harness.py';
let against = null;    // the round the Changes tab compares with
let lastLoad = 0;
// The Proposal tab's tokens of the round's proposer, while that tab is shown: { round, panel, marks (call name -> the call it
// resumed, in words), box (the call buttons) }.
let proposerTokens = null;
let pool = [];         // the pool programs: [{key, run, name, label, config, index, entry}] (loadPool)
let poolFor = null;    // the workflow file the pool was read for
let compareShown = ''; // what the Compare view last drew, so a poll that changed nothing does not redraw it
// The page's view: 'compare' (the chosen programs' times side by side) or 'details' (one program at a time).
let view = (() => { try { return localStorage.getItem('mh-programs-view') === 'details' ? 'details' : 'compare'; } catch (error) { return 'compare'; } })();

function stopTokens() {
  if (proposerTokens) proposerTokens.panel.stop();
  proposerTokens = null;
}

const two = (round) => String(round).padStart(2, '0');

// The rounds the page lists: those that froze a program, and those whose proposals are under review (not frozen yet).
function listedRounds() {
  const { review } = reviewSteps(outline());
  return ((index && index.rounds) || []).filter((entry) => entry.steps && (entry.steps.harness || (review && visitsOf(entry.steps, review))));
}

// The folder of a step of a round, absolute (index.json writes them relative to the rounds folder).
function folderOf(entry, step, records = index) {
  const relative = entry && entry.steps ? entry.steps[step] : null;
  if (!relative || !records) return null;
  return String(relative).startsWith('/') ? relative : `${records.rounds_folder}/${relative}`;
}

async function listing(folder) {
  const plain = (path) => String(path).replace(/[\\/]+$/, '');
  try {
    const data = await get('/api/fs', { dir: folder });
    // A folder that is not there yet is answered with its parent: then it holds nothing.
    return plain(data.dir) === plain(folder) ? data.entries : [];
  } catch (error) {
    return [];
  }
}

async function readText(path) {
  try {
    return (await get('/api/file', { path })).text;
  } catch (error) {
    return null;
  }
}

// The files of a frozen folder, those in its folders too ("lib/graph.h"), at most 200 of them and three folders deep:
// [{name, size}]. A program's sources may sit in folders of their own; a harness's are at the top.
async function filesOf(folder, prefix = '', depth = 0, found = []) {
  for (const item of await listing(prefix ? `${folder}/${prefix}` : folder)) {
    const name = prefix ? `${prefix}/${item.name}` : item.name;
    if (item.dir) {
      if (depth < 3 && found.length < 200 && item.name !== '__pycache__') await filesOf(folder, name, depth + 1, found);
    } else if (found.length < 200) found.push({ name, size: item.size });
  }
  return found;
}

// A JSON file of the records, or null.
async function readJson(path) {
  const raw = await readText(path);
  try { return raw ? JSON.parse(raw) : null; } catch (error) { return null; }
}

// The round's build, when its flow builds what it evaluates (a step of kind build: the code search builds the round's
// program once): {step, folder, marker, outputs, result, log} from the step's marker (its outputs: status, seconds, error and
// the end of build.log), its newest try (build-NNN/result.json) and that try's build.log (its path); null without one.
async function readBuild(entry, records = index) {
  const shape = outline();
  const named = ((shape && shape.steps) || []).filter((step) => step.kind === 'build').map((step) => step.id);
  for (const step of named.length ? named : ['build']) {
    const folder = folderOf(entry, step, records);
    if (!folder) continue;
    const marker = await readJson(`${folder}.json`);
    const tries = (await listing(folder)).filter((item) => item.dir && /^build-\d+$/.test(item.name)).map((item) => item.name).sort();
    const last = tries.length ? `${folder}/${tries[tries.length - 1]}` : null;
    return { step, folder, marker, outputs: (marker && marker.outputs) || {}, result: last ? await readJson(`${last}/result.json`) : null, log: last ? `${last}/build.log` : null };
  }
  return null;
}

// Whether a round's frozen folder is a program (the code search's: build.sh and its sources), by its files or its figures;
// the page's words for it.
const programOf = (found, summary) => Boolean(found && found.files.some((item) => item.name === 'build.sh')) || isProgram(summary);
const summaryOf = (round) => Object.values((((index && index.rounds) || []).find((item) => item.round === round) || {}).summary || {})[0] || null;
const noun = () => (programOf(detail, summaryOf(selected)) ? 'program' : 'harness');

// Where the seed harness of a round came from: its Propose copied it (the marker use_seed.json says from where), or null.
async function seedFrom(folder) {
  if (!folder) return null;
  let marker = null;
  try { marker = JSON.parse((await readText(`${folder}.json`)) || 'null'); } catch (error) { marker = null; }
  return { folder, from: marker && marker.outputs ? marker.outputs.from : null };
}

// The files of a frozen folder with their texts: harness.py or build.sh first, then the files at the top, then those in
// folders, each by name.
async function readFiles(folder) {
  const files = [];
  for (const item of await filesOf(folder)) {
    // (a file too large to read here is listed without its text)
    files.push({ name: item.name, size: item.size, text: item.size > 2000000 ? '' : (await readText(`${folder}/${item.name}`)) || '' });
  }
  const rank = (name) => (name === 'harness.py' || name === 'build.sh' ? 0 : name.includes('/') ? 2 : 1);
  files.sort((a, b) => rank(a.name) - rank(b.name) || a.name.localeCompare(b.name));
  return files;
}

// A pool program, read from its run's records: its frozen files, its build, where it was copied from, and the README.md and
// NOTES.md beside the sources it was copied from (seeds/<name>/src -> seeds/<name>).
async function readPoolProgram(member) {
  if (cache.has(member.key)) return cache.get(member.key);
  const folder = folderOf(member.entry, 'harness', member.index) || `${member.index.rounds_folder}/${two(member.entry.round)}/harness`;
  const files = await readFiles(folder);
  const marker = await readJson(`${folder}.json`);
  const seed = await seedFrom(folderOf(member.entry, 'use_seed', member.index));
  const from = seed && seed.from ? localPath(seed.from) : null;
  const base = from ? from.replace(/\/src\/?$/, '') : null;
  const notes = [];
  if (base && base !== from) {
    // (only the files that are there: no request for a NOTES.md that a seed does not have)
    const present = new Set((await listing(base)).filter((item) => !item.dir).map((item) => item.name));
    for (const name of ['README.md', 'NOTES.md'].filter((item) => present.has(item))) {
      const text = await readText(`${base}/${name}`);
      if (text) notes.push({ name, text });
    }
  }
  const found = { pool: member, round: member.entry.round, folder, files, marker, rationale: null, calls: [], proposal: null, seed,
    build: await readBuild(member.entry, member.index), reviews: [], notes };
  cache.set(member.key, found);
  return found;
}

// One round's harness, read from its records.
async function readHarness(entry) {
  if (cache.has(entry.round)) return cache.get(entry.round);
  const folder = folderOf(entry, 'harness') || `${index.rounds_folder}/${two(entry.round)}/harness`;
  const files = await readFiles(folder);
  let marker = null;
  const raw = await readText(`${folder}.json`);
  try { marker = raw ? JSON.parse(raw) : null; } catch (error) { marker = null; }
  const proposal = folderOf(entry, 'proposal');
  const rationale = proposal ? await readText(`${proposal}/rationale.md`) : null;
  const calls = proposal ? (await listing(proposal)).filter((item) => item.dir && /^call-\d+$/.test(item.name)).map((item) => item.name) : [];
  const seed = await seedFrom(folderOf(entry, 'use_seed'));
  const build = await readBuild(entry);
  const reviews = await readReviews(entry, folder);
  const found = { round: entry.round, folder, files, marker, rationale, calls, proposal, seed, build, reviews };
  cache.set(entry.round, found);
  return found;
}

// ------------------------------------------------------------------ the review of each version
// A flow whose review step (reviewSteps: the code search's guarantee check, an ask step that sets `feedback`) checks every
// proposal keeps, for the k-th version of a round, the proposal's folder (proposal/, proposal-k/: its calls, its
// rationale.md and src/, the version it wrote, which the shipped workflow keeps from 2026-10-31 on) and the review's
// (guarantee/, guarantee-k/, and its marker: the checker's reply, the feedback it set, its calls). [{k, proposal, review}],
// in order; [] without a review step. A version without its src/ (an older run) shows its verdict and reasons alone, and the
// accepted one the frozen program (`frozen`).
const callsIn = async (folder) => (folder ? (await listing(folder)).filter((item) => item.dir && /^call-\d+$/.test(item.name)).map((item) => item.name).sort() : []);

// The checker's verdict of a review marker: accept or reject (with its reasons), from the feedback it set ('' accepts), else
// from its reply's one <verdict> and <reasons>, as the workflow's formulas read them; pending while it has no marker.
function verdictOf(marker) {
  if (!marker || marker.status !== 'done') return { verdict: marker && marker.status === 'failed' ? 'failed' : 'pending', reasons: '' };
  const set = marker.set || {};
  const text = String((marker.outputs || {}).text || '');
  const one = (name) => {
    const found = [...text.matchAll(new RegExp(`<${name}>([\\s\\S]*?)</${name}>`, 'gi'))];
    return found.length === 1 ? found[0][1].trim() : null;
  };
  if (typeof set.feedback === 'string') return set.feedback.trim() ? { verdict: 'reject', reasons: set.feedback } : { verdict: 'accept', reasons: '' };
  const said = (one('verdict') || '').toLowerCase();
  return { verdict: said === 'accept' ? 'accept' : said === 'reject' ? 'reject' : 'pending', reasons: one('reasons') || '' };
}

async function readReviews(entry, frozen) {
  const { review, proposal } = reviewSteps(outline());
  if (!review) return [];
  const base = `${index.rounds_folder}/${two(entry.round)}`;
  const place = (name) => folderOf(entry, name) || `${base}/${name}`;
  const versions = [];
  for (let k = 1; k <= 60; k += 1) {
    const proposed = proposal ? place(visitName(proposal, k)) : null;
    const checked = place(visitName(review, k));
    const [proposalMarker, reviewMarker] = await Promise.all([proposed ? readJson(`${proposed}.json`) : null, readJson(`${checked}.json`)]);
    const [proposalCalls, reviewCalls] = await Promise.all([callsIn(proposed), callsIn(checked)]);
    if (!proposalMarker && !reviewMarker && !proposalCalls.length && !reviewCalls.length) break;
    // Its files: the src/ its proposal kept, else a checked/ (checked-k/) copy beside it, as a run's records may hold.
    let src = null;
    for (const folder of [proposed ? `${proposed}/src` : null, `${base}/${visitName('checked', k)}`].filter(Boolean)) {
      if ((await filesOf(folder)).length) { src = folder; break; }
    }
    versions.push({
      k,
      proposal: { step: proposal, folder: proposed, marker: proposalMarker, calls: proposalCalls, src,
        rationale: proposed ? await readText(`${proposed}/rationale.md`) : null },
      review: { step: review, folder: checked, marker: reviewMarker, calls: reviewCalls, ...verdictOf(reviewMarker) },
    });
  }
  // The accepted version is the frozen program, when it kept no src/ of its own.
  for (const version of versions) {
    if (version.review.verdict === 'accept' && !version.proposal.src && frozen) version.proposal.frozen = frozen;
  }
  return versions;
}

// "accepted at the 2nd check, 1 version rejected" (or what it is so far), for the round's head and the list.
function reviewWords(versions) {
  if (!versions || !versions.length) return '';
  const rejected = versions.filter((version) => version.review.verdict === 'reject').length;
  const last = versions[versions.length - 1].review.verdict;
  const nth = (k) => `${k}${k % 10 === 1 && k % 100 !== 11 ? 'st' : k % 10 === 2 && k % 100 !== 12 ? 'nd' : k % 10 === 3 && k % 100 !== 13 ? 'rd' : 'th'}`;
  const head = last === 'accept' ? (versions.length === 1 ? 'accepted at the first check' : `accepted at the ${nth(versions.length)} check`)
    : last === 'pending' ? `the ${nth(versions.length)} check is under way` : last === 'failed' ? `the ${nth(versions.length)} check failed` : 'rejected, being revised';
  return [head, rejected ? `${rejected} version${rejected === 1 ? '' : 's'} rejected` : ''].filter(Boolean).join(', ');
}

// The files of one version (its kept src/, else the frozen program), read when they are first shown or compared.
const versionTexts = new Map();
async function versionFiles(version) {
  const folder = version.proposal.src || version.proposal.frozen;
  if (!folder) return null;
  if (!versionTexts.has(folder)) {
    const files = [];
    for (const item of await filesOf(folder)) files.push({ name: item.name, size: item.size, text: item.size > 2000000 ? '' : (await readText(`${folder}/${item.name}`)) || '' });
    versionTexts.set(folder, files);
  }
  return versionTexts.get(folder);
}

// The changes from one list of files to another, as the Changes tab shows them.
function filesDiff(before, after, same) {
  const names = [...new Set([...before.map((item) => item.name), ...after.map((item) => item.name)])].sort();
  const blocks = [];
  for (const name of names) {
    const was = before.find((item) => item.name === name);
    const now = after.find((item) => item.name === name);
    const status = !was ? 'added' : !now ? 'removed' : was.text === now.text ? 'unchanged' : 'changed';
    if (status === 'unchanged') { same.push(name); continue; }
    const text = lineDiff(was ? was.text : '', now ? now.text : '', name);
    blocks.push(h('div', null,
      h('div', { class: 'row', style: { marginBottom: '6px' } }, h('strong', { class: 'mono' }, name), badge(status, status === 'added' ? 'good' : status === 'removed' ? 'bad' : 'warn')),
      text === null ? note('info', 'Too large to compare in the page; compare the two folders with a diff tool.') : codeBlock(text, { language: 'diff', label: `${name} diff`, name: `${name}.diff` })));
  }
  return blocks;
}

const callId = (folder, name) => `run:${String(folder).replace(`${(runOf() || {}).folder || ''}/`, '')}/${name}`;
const when = (marker) => (marker && marker.ended ? fmt.time(fmt.epoch(marker.ended)) : '');

function versionCard(version, versions) {
  const { k, proposal, review } = version;
  const accepted = review.verdict === 'accept';
  const previous = versions.find((other) => other.k === k - 1);
  const verdictBadge = accepted ? badge('accepted', 'good', 'check') : review.verdict === 'reject' ? badge('rejected', 'bad', 'x')
    : review.verdict === 'failed' ? badge('check failed', 'bad', 'alert') : badge('checking', 'accent live');
  const outputs = (review.marker && review.marker.outputs) || {};
  const facts = [
    proposal.marker ? `${k === 1 ? 'proposed' : 'revised'} ${when(proposal.marker)}` : proposal.calls.length ? 'being written' : '',
    review.marker ? `checked ${when(review.marker)}` : '',
    [outputs.model, outputs.effort].filter(Boolean).join(' '),
    Number(outputs.attempts) > 1 ? `${outputs.attempts} attempts (a reply without a verdict is asked again)` : '',
  ].filter(Boolean).join(' · ');
  const files = h('div', { class: 'stack' });
  const changes = h('div', { class: 'stack' });
  const hasFiles = Boolean(proposal.src || proposal.frozen);
  const showFiles = async () => {
    if (files.childElementCount) { replace(files); return; }
    replace(files, spinner('Reading its files'));
    const list = await versionFiles(version);
    replace(files, list && list.length ? list.map((item) => h('details', null, h('summary', { class: 'mono small' }, item.name, h('span', { class: 'muted' }, ` · ${fmt.bytes(item.size)}`)),
      codeBlock(item.text, { language: languageOf(item.name), label: item.name, name: item.name.split('/').pop(), wrap: !SOURCE.test(item.name) }))) : note('info', 'No file is kept of this version.'));
  };
  const showChanges = async () => {
    if (changes.childElementCount) { replace(changes); return; }
    replace(changes, spinner('Comparing'));
    const [before, after] = await Promise.all([versionFiles(previous), versionFiles(version)]);
    if (!before || !after) { replace(changes, note('info', 'One of the two versions kept no files to compare.')); return; }
    const same = [];
    const blocks = filesDiff(before, after, same);
    replace(changes, blocks.length ? blocks : note('info', 'The two versions are identical.'), same.length ? h('p', { class: 'small muted' }, 'Unchanged: ', same.join(', ')) : null);
  };
  return h('section', { class: `review-version ${accepted ? 'accepted' : review.verdict === 'reject' ? 'rejected' : 'pending'}`, dataset: { focus: `version-${k}` } },
    h('div', { class: 'review-mark', 'aria-hidden': 'true' }, String(k)),
    h('div', { class: 'stack', style: { gap: '10px' } },
      h('div', { class: 'spread' },
        h('div', { class: 'row', style: { gap: '8px' } }, h('h3', null, `Version ${k}`), verdictBadge,
          accepted && versions.length > 1 ? h('span', { class: 'small muted' }, 'the round evaluated this one') : null),
        h('span', { class: 'small muted' }, facts)),
      review.verdict === 'reject' ? h('div', { class: 'review-reasons' }, h('div', { class: 'eyebrow' }, 'The checker\'s reasons'),
        document_(review.reasons, { label: `${visitName(review.step, k)}: reasons`, name: `round-${selected}-version-${k}-reasons.md` }),
        versions.some((other) => other.k === k + 1) ? h('p', { class: 'small muted' }, `The proposer received these reasons in its own session and wrote version ${k + 1}.`) : null) : null,
      review.verdict === 'failed' ? note('bad', 'The check could not finish: its marker says why. Continue runs it again.') : null,
      accepted ? h('p', { class: 'small' }, versions.length === 1 ? 'The checker accepted the first version: the round froze it and evaluated it.'
        : 'The checker accepted this version: the round froze it and evaluated it.') : null,
      h('div', { class: 'row' },
        hasFiles ? button({ label: 'Its files', icon: 'file', small: true, tip: `Show the files of version ${k}${proposal.src ? ` (${visitName(proposal.step, k)}/src)` : ' (the frozen program)'}.`, onClick: () => showFiles().catch(reportError) }) : null,
        previous && hasFiles && (previous.proposal.src || previous.proposal.frozen) ? button({ label: `Changes from version ${k - 1}`, icon: 'undo', small: true,
          tip: `What the revision changed after the checker's reasons: version ${k - 1} against version ${k}.`, onClick: () => showChanges().catch(reportError) }) : null,
        review.calls.map((name) => button({ label: `Checker · ${name}`, icon: 'ledger', small: true, tip: `Open the checker's ${name}: its prompt (the guarantee, the earlier reasons), every step of its session and its reply.`,
          onClick: () => openCall(callId(review.folder, name)) })),
        proposal.calls.map((name) => button({ label: `Proposer · ${name}`, icon: 'ledger', small: true, kind: 'ghost', tip: `Open the proposer's ${name} that wrote version ${k}.`,
          onClick: () => openCall(callId(proposal.folder, name)) }))),
      !hasFiles && review.verdict === 'reject' ? h('p', { class: 'tiny muted' }, 'This version\'s files were not kept (the proposal kept no src/ in this run): its reasons and its calls are what the records hold.') : null,
      proposal.rationale ? h('details', null, h('summary', { class: 'small' }, `The proposer's notes with version ${k} (rationale.md)`), document_(proposal.rationale, { label: 'rationale.md', name: `round-${selected}-version-${k}-rationale.md` })) : null,
      files, changes));
}

function reviewView() {
  const versions = detail.reviews || [];
  if (!versions.length) return note('info', 'This round has no review recorded: its flow checks no proposal, or the check has not started yet.');
  return h('div', { class: 'stack' },
    h('p', { class: 'small' }, h('strong', null, `Round ${selected}: ${reviewWords(versions)}. `),
      'Every version the checker read, in order: a rejected one with the checker\'s reasons, which went back to the proposer\'s own session for the next version.'),
    h('div', { class: 'review-list' }, versions.map((version) => versionCard(version, versions))));
}

// ------------------------------------------------------------------ the comparison, worked out here
// The changes from one text to another, line by line, as a unified diff with three lines of context. The common lines
// are found with the longest common subsequence of the two lists of lines; a pair too large to compare here gives null.
export function lineDiff(before, after, name) {
  const a = String(before).split('\n');
  const b = String(after).split('\n');
  if (a.length * b.length > 4000000) return null;
  const n = a.length;
  const m = b.length;
  const longest = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i -= 1) {
    for (let j = m - 1; j >= 0; j -= 1) longest[i][j] = a[i] === b[j] ? longest[i + 1][j + 1] + 1 : Math.max(longest[i + 1][j], longest[i][j + 1]);
  }
  const steps = [];  // [mark, line, line number before, line number after]
  let i = 0;
  let j = 0;
  while (i < n || j < m) {
    if (i < n && j < m && a[i] === b[j]) { steps.push([' ', a[i], i + 1, j + 1]); i += 1; j += 1; }
    else if (j >= m || (i < n && longest[i + 1][j] >= longest[i][j + 1])) { steps.push(['-', a[i], i + 1, j]); i += 1; }
    else { steps.push(['+', b[j], i, j + 1]); j += 1; }
  }
  const near = steps.map(() => false);
  steps.forEach((step, index) => {
    if (step[0] === ' ') return;
    for (let k = Math.max(0, index - 3); k <= Math.min(steps.length - 1, index + 3); k += 1) near[k] = true;
  });
  if (!near.some(Boolean)) return '';
  const lines = [`--- ${name} (before)`, `+++ ${name} (after)`];
  let k = 0;
  while (k < steps.length) {
    if (!near[k]) { k += 1; continue; }
    const start = k;
    while (k < steps.length && near[k]) k += 1;
    const hunk = steps.slice(start, k);
    const from = hunk.find((step) => step[0] !== '+');
    const to = hunk.find((step) => step[0] !== '-');
    lines.push(`@@ -${from ? from[2] : 0},${hunk.filter((step) => step[0] !== '+').length} +${to ? to[3] : 0},${hunk.filter((step) => step[0] !== '-').length} @@`);
    for (const step of hunk) lines.push(step[0] + step[1]);
  }
  return lines.join('\n');
}

function changesView(rounds) {
  const others = rounds.filter((entry) => entry.round !== selected && folderOf(entry, 'harness'));
  if (!others.length) return note('info', `There is no other round's ${noun()} to compare with yet.`);
  const base = against && others.some((entry) => entry.round === against) ? against
    : (others.filter((entry) => entry.round < selected).pop() || others[0]).round;
  const chooser = h('select', { 'aria-label': 'Compare against', style: { width: 'auto' }, dataset: { focus: 'against' },
    tip: `The round whose ${noun()} to compare with. The default is the round before.`,
    onchange: (event) => { against = Number(event.target.value); drawDetail(); } },
  others.map((entry) => h('option', { value: String(entry.round), selected: entry.round === base }, `round ${entry.round}`)));
  const holder = h('div', { class: 'stack' }, spinner('Comparing'));
  readHarness(others.find((entry) => entry.round === base)).then((other) => {
    if (!root || !detail) return;
    const same = [];
    const blocks = filesDiff(other.files, detail.files, same);
    replace(holder, blocks.length ? blocks : note('info', `The two ${noun()}s are identical.`),
      same.length ? h('p', { class: 'small muted' }, 'Unchanged: ', same.join(', ')) : null);
  });
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, h('span', null, 'Changes from'), chooser, h('span', null, 'to ', h('strong', null, `round ${selected}`))), holder);
}

// Source files, shown as they are (not wrapped).
const SOURCE = /\.(py|c|cc|cpp|cxx|h|hh|hpp|hxx|sh|rs|go|java)$/i;

function codeView() {
  if (!detail.files.length) return note('info', `This round has no ${noun()} folder yet: it is frozen when the round's evaluation starts.`);
  const current = detail.files.find((item) => item.name === file) || detail.files[0];
  const block = codeBlock(current.text, { language: languageOf(current.name), label: current.name, name: current.name.split('/').pop(), wrap: !SOURCE.test(current.name) });
  block.querySelector('pre').dataset.keep = 'code-' + current.name;
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, detail.files.map((item) => {
      const element = button({ label: item.name, small: true, pressed: item.name === current.name, icon: 'file', tip: `Show ${item.name} (${fmt.bytes(item.size)}).`, onClick: () => { file = item.name; drawDetail(); } });
      element.dataset.focus = 'file-' + item.name;
      return element;
    })),
    block);
}

function sourceView() {
  const marker = detail.marker;
  if (!marker) return note('info', 'harness.json is not there yet: the copy is recorded once it is complete.');
  const outputs = marker.outputs || {};
  const files = Object.entries(outputs.files || {});
  return h('div', { class: 'stack' },
    kv([['Copied from', outputs.from ? h('span', { class: 'mono small' }, outputs.from) : null], ['Copy', outputs.folder ? h('span', { class: 'mono small' }, outputs.folder) : null],
      ['When', marker.ended ? fmt.full(fmt.epoch(marker.ended)) : null], ['Status', marker.status]]),
    files.length ? h('div', { class: 'table-wrap' }, h('table', { class: 'dense' },
      h('thead', null, h('tr', null, h('th', null, 'File'), h('th', null, 'sha256 when it was frozen'))),
      h('tbody', null, files.map(([name, hash]) => h('tr', null, h('td', { class: 'mono small' }, name), h('td', { class: 'mono tiny' }, hash)))))) : null,
    h('p', { class: 'small muted' }, noun() === 'program' ? 'The round built this frozen copy once and ran what it built on every instance.'
      : 'Every problem of the round ran this frozen copy. If a file of it is changed later, run.py warns and goes on with the files as they are.'));
}

// One button per call of the proposal, with the call it resumed (or why it began a new session) once the token view knows.
function callButtons(shown) {
  return detail.calls.map((name) => {
    const mark = (shown && shown.marks[name]) || '';
    return button({ label: mark ? `${name} · ${mark}` : name, icon: 'ledger', small: true,
      tip: `Open ${name} of round ${selected}'s proposal: the exact prompt, every event of the session, its tokens and files.`,
      onClick: () => openCall(`run:${String(detail.proposal).replace(`${(runOf() || {}).folder || ''}/`, '')}/${name}`) });
  });
}

function proposalView() {
  if (detail.seed) {
    return note('info', h('strong', null, `No proposer session made this ${noun()}. `), `The round's first node copied the seed ${noun()}${detail.seed.from ? ` (${detail.seed.from})` : ''} into `,
      h('span', { class: 'mono small' }, detail.seed.folder), '; the harness step froze that copy.');
  }
  if (!detail.proposal) return note('info', 'No proposal is recorded for this round.');
  if (!proposerTokens || proposerTokens.round !== selected || !proposerTokens.panel.alive()) {
    stopTokens();
    const round = selected;
    proposerTokens = { round, marks: {}, box: null, panel: null };
    const shown = proposerTokens;
    // The calls of the token view name the call each one resumed: the buttons say it too.
    shown.panel = tokenPanel({ round, role: 'proposer' }, { empty: `No proposer call of round ${round} is recorded yet.`,
      onAnswer: (answer) => {
        shown.marks = Object.fromEntries(((answer && answer.calls) || []).map((call) => [callName(call.id), sessionMark(call)]));
        if (shown.box) replace(shown.box, callButtons(shown));
      } });
  }
  proposerTokens.box = h('div', { class: 'row' }, callButtons(proposerTokens));
  return h('div', { class: 'stack' },
    detail.calls.length ? proposerTokens.box : note('info', 'The proposal has no call folder yet.'),
    h('p', { class: 'small muted' }, 'Each call-NNN is one call of the proposer\'s CLI. A pause, a usage limit or an outage keeps the proposer\'s session and its working folder: '
      + 'the next call resumes that session where it stopped, and the calls below say which call each one resumed. A new session starts only when the old one is gone.'),
    h('p', { class: 'tiny muted mono' }, detail.proposal),
    proposerBlock(proposerTokens.panel));
}

// The round's build in a few rows and the end of its build.log: its status, how long it took, why it failed, and a button
// for the whole log; null when the round has no build step.
function buildView(build) {
  if (!build) return null;
  const outputs = build.outputs || {};
  const result = build.result || {};
  const status = outputs.status || result.status || null;
  const seconds = Number.isFinite(outputs.seconds) ? outputs.seconds : result.seconds;
  const words = !status ? badge(build.marker ? 'no status' : 'building, or not built yet', 'warn')
    : badge(status === 'ok' ? 'built' : status === 'limit' ? 'out of time' : 'failed', status === 'ok' ? 'good' : 'bad');
  const log = typeof outputs.log === 'string' ? outputs.log : '';
  return h('div', { class: 'stack' },
    h('div', { class: 'row' }, h('strong', null, 'Build'), words, Number.isFinite(seconds) ? h('span', { class: 'small muted' }, secondsText(seconds)) : null,
      build.log ? viewButton(build.log, 'build.log', 'Show the whole of build.log: what build.sh printed.') : null),
    outputs.error || result.error ? note('bad', h('strong', null, 'The build failed: '), outputs.error || result.error,
      '. Every run of the round is BUILD_FAILURE: nothing ran.') : null,
    log ? h('details', { open: status && status !== 'ok' ? true : null }, h('summary', { class: 'small' }, 'The end of build.log'),
      codeBlock(log, { label: 'build.log (its end)', name: 'build.log' }))
      : build.marker ? h('p', { class: 'small muted' }, 'build.sh printed nothing.') : null);
}

// A pool program: its figures in its own run (round 1 there: no speedup), its build, and the tabs that apply to it.
function drawPoolDetail() {
  const member = detail.pool;
  const summary = Object.values(member.entry.summary || {})[0] || null;
  const shown = ['code', 'time', 'notes', 'source'].includes(tab) ? tab : 'code';
  const time = summary && Number.isFinite(summary.geomean_seconds) ? `${secondsText(summary.geomean_seconds)} geomean`
    + (Number.isFinite(summary.expected_seconds) ? ` · ${secondsText(summary.expected_seconds)} per instance` : '') : null;
  replace(root.head,
    h('div', { class: 'spread' },
      h('div', { class: 'row' }, h('h2', null, `${member.read === false ? 'Compared program' : 'Pool program'}: ${member.label}`),
        badge(member.read === false ? 'compared: the search does not read it' : 'pool', 'info')),
      h('div', { class: 'row' }, button({ label: 'Compare', icon: 'grid', small: true,
        tip: 'Show its running time beside the other programs\', instance by instance.', onClick: () => setView('compare') }))),
    kv([['Time', time ? h('span', { tip: figuresTip(summary) }, time) : null],
      ['Correct', summary && Number.isFinite(summary.correct_rate) ? `${percentText(summary.correct_rate)} correct` : null],
      ['Runs', summary ? runsText(summary) || null : null],
      ['Solved', summary && summary.problems !== undefined ? `${summary.solved} of ${summary.problems} instances` : null],
      ['Copied from', detail.seed && detail.seed.from ? h('span', { class: 'mono small' }, detail.seed.from) : null],
      ['Evaluated in', h('span', { class: 'mono small' }, `${member.run}, round ${member.entry.round}`)],
      ['Workflow', h('span', { class: 'mono small' }, member.config)]]),
    buildView(detail.build));
  replace(root.tabs, tabs([
    { id: 'code', label: 'Files', count: detail.files.length, tip: 'build.sh and the sources, as its run froze them.' },
    { id: 'time', label: 'Running time', tip: 'Where its time went in its evaluation: by instance, and by function over the instances\' profiles.' },
    { id: 'notes', label: 'Notes', count: detail.notes.length || undefined, tip: 'Where the program comes from: the README.md (and NOTES.md) beside its sources.' },
    { id: 'source', label: 'Source and hashes', tip: 'harness.json: where the copy came from, and the sha256 of every file.' },
  ], shown, (next) => { tab = next; drawDetail(); }));
  stopTokens();
  let content;
  if (shown === 'code') content = codeView();
  else if (shown === 'time') {
    content = h('div');
    renderTime(content, member.entry.round, null, member.config);
  } else if (shown === 'notes') {
    content = detail.notes.length ? h('div', { class: 'stack' }, detail.notes.map((item) => document_(item.text, { label: item.name, name: item.name })))
      : note('info', 'No README.md or NOTES.md beside the sources it was copied from.');
  } else content = sourceView();
  preserve(root.content, () => replace(root.content, content));
}

function drawDetail() {
  if (!root || !detail) return;
  if (detail.pool) { drawPoolDetail(); return; }
  const rounds = (index && index.rounds) || [];
  const handover = handoverOf();
  const entry = rounds.find((item) => item.round === selected) || {};
  const summary = Object.values(entry.summary || {})[0] || null;
  // Its expected performance and cost when the workflow's summary gives them, the cost against round 1's ("1.12× seed"); of a
  // program's round, its speedup, its correct rate and its time per instance.
  const first = rounds.find((item) => item.round === 1);
  const base = selected !== 1 && first ? Object.values(first.summary || {})[0] || null : null;
  const cost = [costText(summary), base ? ratioText(summary, base, firstName(first)) : ''].filter(Boolean).join(' · ');
  const program = programOf(detail, summary);
  // A harness's round has no Time tab, and a round without a review no Review tab.
  const shown = (tab === 'time' && !program) || (tab === 'review' && !(detail.reviews || []).length) ? 'code' : tab;
  const [speedup, correct, time] = isProgram(summary) ? programParts(summary, selected !== 1, firstName(first)) : ['', '', ''];
  const figures = isProgram(summary)
    ? [['Speedup', speedup ? h('span', { tip: figuresTip(summary) }, speedup) : null], ['Correct', correct ? h('span', { tip: figuresTip(summary) }, correct) : null],
      ['Time', time ? h('span', { tip: figuresTip(summary) }, `${time}${Number.isFinite(summary.expected_wall_seconds) ? ` (wall clock ${secondsText(summary.expected_wall_seconds)})` : ''}`) : null],
      ['Runs', runsText(summary) || null],
      ['Solved', summary && summary.problems !== undefined ? `${summary.solved} of ${summary.problems} instances` : null]]
    : [['Expected performance', performanceText(summary) ? h('span', { tip: EXPECTED_TIP }, performanceText(summary)) : null],
      ['Expected cost', cost ? h('span', { tip: EXPECTED_TIP }, cost) : null],
      ['Solved', summary && summary.problems !== undefined ? `${summary.solved} of ${summary.problems}` : null],
      ['Weighted tokens', summary && Number.isFinite(summary.tokens_weighted) ? `${fmt.compact(summary.tokens_weighted)} (${fmt.compact(summary.tokens_weighted_solved)} on solved)` : null],
      ['Time', summary && Number.isFinite(summary.seconds) ? fmt.seconds(summary.seconds) : null]];
  replace(root.head,
    h('div', { class: 'spread' },
      h('div', { class: 'row' }, h('h2', null, `Round ${selected}'s ${program ? 'program' : 'harness'}`), handover && handover.round === selected ? badge('handed over', 'good', 'crown') : null,
        entry.steps && entry.steps.use_seed ? badge('seed', 'info') : null),
      h('div', { class: 'row' },
        button({ label: program ? 'Its runs' : 'Its problems', icon: 'grid', small: true, tip: 'Open the rounds view at this round.', onClick: () => navigate('rounds', { round: selected }) }),
        button({ label: 'Its calls', icon: 'ledger', small: true, tip: 'Open the LLM ledger filtered to this round.', onClick: () => navigate('ledger', { round: selected }) }))),
    kv([...figures,
      ['Review', (detail.reviews || []).length ? h('span', null, reviewWords(detail.reviews), ' ', button({ label: 'Open the review', kind: 'link', small: true,
        tip: 'Every version the checker read, with its verdict and reasons.', onClick: () => { tab = 'review'; drawDetail(); } })) : null],
      ['Folder', h('span', { class: 'mono small' }, detail.folder)]]),
    buildView(detail.build));
  replace(root.tabs, tabs([
    { id: 'code', label: 'Files', count: detail.files.length, tip: program ? 'build.sh and the sources frozen with it.' : 'harness.py and the prompt files frozen with it.' },
    detail.reviews && detail.reviews.length ? { id: 'review', label: 'Review', count: detail.reviews.length > 1 ? detail.reviews.length : undefined,
      tip: 'Every version the checker read in this round: its verdict, the reasons of a rejection, and what the next version changed.' } : null,
    program ? { id: 'time', label: 'Running time', tip: 'Where its time went in this round\'s evaluation: by instance, and by function over the instances\' profiles.' } : null,
    { id: 'rationale', label: 'Rationale', tip: 'The proposer\'s rationale.md, kept with the proposal.' },
    { id: 'diff', label: 'Changes', tip: `What it changed against another round's ${program ? 'program' : 'harness'}.` },
    { id: 'proposal', label: 'Proposal', count: detail.calls.length || undefined, tip: 'The proposer calls that wrote it.' },
    { id: 'source', label: 'Source and hashes', tip: 'harness.json: where the copy came from, and the sha256 of every file.' },
  ].filter(Boolean), shown, (next) => { tab = next; drawDetail(); }));
  let content;
  if (tab !== 'proposal') stopTokens();  // Not shown: it reads nothing until the tab is chosen again.
  if (shown === 'code') content = codeView();
  else if (shown === 'review') content = reviewView();
  else if (shown === 'time') {
    content = h('div');
    renderTime(content, selected);
  } else if (tab === 'rationale') content = detail.rationale ? document_(detail.rationale, { label: 'rationale.md', name: 'rationale.md' }) : note('info', detail.seed ? 'The seed was copied, not proposed: there is no rationale.md.' : 'No rationale.md was kept for this round.');
  else if (tab === 'diff') content = changesView(rounds);
  else if (tab === 'proposal') content = proposalView();
  else content = sourceView();
  preserve(root.content, () => replace(root.content, content));
}

// A round's figures in the list: its expected performance and cost when the workflow's summary gives them ("87.0% · <the
// cost> per problem"), a program's figures ("speedup 1.12× seed · 100.0% correct · 0.53 s per instance"; `first` is round 1's
// entry), else what it solved and its weighted tokens.
function listWords(summary, round, first) {
  if (isProgram(summary)) return programText(summary, round !== 1, firstName(first));
  const cost = Number.isFinite(summary.expected_cost_usd) ? `${usd(summary.expected_cost_usd)} per problem` : '';
  if (Number.isFinite(summary.expected_performance)) return [percentText(summary.expected_performance), cost].filter(Boolean).join(' · ');
  return [`${summary.solved}/${summary.problems} solved`, Number.isFinite(summary.tokens_weighted) ? `${fmt.compact(summary.tokens_weighted)} weighted` : ''].filter(Boolean).join(' · ');
}

// A pool program in the list: its geometric-mean time and correct rate in its own run.
function poolItem(member) {
  const summary = Object.values(member.entry.summary || {})[0] || null;
  const words = summary ? [Number.isFinite(summary.geomean_seconds) ? `${secondsText(summary.geomean_seconds)} geomean` : '',
    Number.isFinite(summary.correct_rate) ? `${percentText(summary.correct_rate)} correct` : ''].filter(Boolean).join(' · ') : 'not evaluated';
  return h('button', { type: 'button', class: 'list-item', 'aria-pressed': String(member.key === selected), dataset: { focus: 'pool-' + member.name },
    tip: `Show the ${member.read === false ? 'compared' : 'pool'} program ${member.label}: round ${member.entry.round} of ${member.name}.`, onclick: () => select(member.key) },
  h('div', { class: 'spread' }, h('strong', null, member.label), badge(member.read === false ? 'compared' : 'pool', 'info')),
  h('span', { class: 'tiny muted' }, words));
}

function drawList() {
  if (!root || !index) return;
  const rounds = listedRounds();
  const handover = handoverOf();
  const first = (index.rounds || []).find((entry) => entry.round === 1);
  const { review } = reviewSteps(outline());
  const heading = (text) => h('p', { class: 'tiny muted', style: { margin: '6px 2px 0' } }, text);
  const proper = pool.filter((member) => member.read !== false);
  const compared = pool.filter((member) => member.read === false);
  replace(root.list, proper.length ? [heading('Pool: the programs the search starts from'), proper.map(poolItem)] : null,
    compared.length ? [heading('Also compared (the search does not read them)'), compared.map(poolItem)] : null,
    pool.length ? heading('Rounds') : null,
    rounds.length ? [...rounds].reverse().map((entry) => {
    const summary = Object.values(entry.summary || {})[0] || null;
    return h('button', { type: 'button', class: 'list-item', 'aria-pressed': String(entry.round === selected), dataset: { focus: 'round-' + entry.round },
      tip: `Show round ${entry.round}'s ${isProgram(summary) || (entry.steps && entry.steps.build) ? 'program' : 'harness'}.`, onclick: () => select(entry.round) },
    h('div', { class: 'spread' }, h('strong', null, `Round ${entry.round}`),
      h('span', { class: 'row' }, handover && handover.round === entry.round ? badge('handover', 'good', 'crown') : null,
        entry.steps.use_seed ? badge('seed', 'info') : badge('proposed', ''))),
    summary && summary.problems !== undefined ? h('span', { class: 'tiny muted' }, listWords(summary, entry.round, first))
      : h('span', { class: 'tiny muted' }, entry.steps.harness ? 'not evaluated yet' : 'under review'),
    review && visitsOf(entry.steps, review) > 1 ? h('span', { class: 'tiny muted' }, `checked ${visitsOf(entry.steps, review)} times`
      + (entry.steps.harness ? `: ${visitsOf(entry.steps, review) - 1} rejected` : '')) : null);
  }) : h('p', { class: 'muted small' }, 'No round has frozen a program yet.'));
}

async function select(round) {
  selected = round;
  detail = null;
  drawList();
  if (typeof round === 'string') {
    // A pool program (its key: pool:<run folder>).
    const member = pool.find((item) => item.key === round);
    if (!member) { replace(root.detail, note('info', 'That pool program is no longer named by the workflow file.')); return; }
    replace(root.detail, spinner(`Reading the pool program ${member.label}`));
    const found = await readPoolProgram(member);
    if (!root || selected !== round) return;
    detail = found;
    if (!detail.files.some((item) => item.name === file)) file = detail.files.some((item) => item.name === 'build.sh') ? 'build.sh' : (detail.files[0] || {}).name || 'build.sh';
    replace(root.detail, root.head, root.tabs, root.content);
    drawDetail();
    return;
  }
  replace(root.detail, spinner(`Reading round ${round}'s program`));
  const entry = ((index && index.rounds) || []).find((item) => item.round === round);
  if (!entry) { replace(root.detail, note('info', `Round ${round} has no program yet.`)); return; }
  const found = await readHarness(entry);
  if (!root || selected !== round) return;
  detail = found;
  if (!detail.files.some((item) => item.name === file)) file = detail.files.some((item) => item.name === 'harness.py') ? 'harness.py' : (detail.files[0] || {}).name || 'harness.py';
  replace(root.detail, root.head, root.tabs, root.content);
  drawDetail();
}

// The time limit of a run, from the workflow file (limits.problem_timeout_seconds), or null.
function limitSeconds() {
  const fields = (((outline() || {}).sections || {}).limits || {}).fields || [];
  const field = fields.find((item) => item.key === 'problem_timeout_seconds');
  const value = field ? Number(field.value) : NaN;
  return Number.isFinite(value) && value > 0 ? value : null;
}

const showPage = (element) => { if (element.parentNode !== root.page) replace(root.page, element); };

function drawSwitcher() {
  replace(root.switcher, h('div', { class: 'view-switch', role: 'group', 'aria-label': 'View' },
    button({ label: 'Compare', icon: 'grid', small: true, pressed: view === 'compare', tip: 'The chosen programs\' running time on every instance, side by side.', onClick: () => setView('compare') }),
    button({ label: 'One by one', icon: 'list', small: true, pressed: view === 'details', tip: 'One program at a time: its files, build, running time and notes.', onClick: () => setView('details') })));
}

// The Compare view: the pool programs and every evaluated round, drawn again only when their figures changed.
function drawCompare(force) {
  const programs = [
    ...pool.map((member) => ({ key: member.key, label: member.label, group: member.read === false ? 'reference' : 'pool',
      title: `${member.read === false ? 'the compared program' : 'the pool program'} ${member.label} (round ${member.entry.round} of ${member.name})`,
      figures: figuresOf(member.index, member.entry.round) })),
    ...((index && index.rounds) || []).map((entry) => ({ key: `round:${entry.round}`, label: `Round ${entry.round}`, group: 'round',
      title: `round ${entry.round}'s program`, figures: figuresOf(index, entry.round) })),
  ];
  const shown = JSON.stringify([configPath(), programs.map((program) => [program.key, program.figures && program.figures.geomean, program.figures && program.figures.solved])]);
  if (!force && shown === compareShown) return;
  compareShown = shown;
  replace(root.compare, compareView({ config: configPath(), programs, limit: limitSeconds() }));
}

async function setView(next) {
  view = next;
  try { localStorage.setItem('mh-programs-view', next); } catch (error) { /* private mode: the choice lasts until reload */ }
  drawSwitcher();
  if (view === 'compare') {
    showPage(root.compare);
    drawCompare(true);
    return;
  }
  showPage(root.split);
  drawList();
  const rounds = listedRounds();
  if (selected === null && (rounds.length || pool.length)) await select(rounds.length ? rounds[rounds.length - 1].round : pool[0].key);
}

async function load(force) {
  const config = configPath();
  if (!root || !config || (!force && Date.now() - lastLoad < (isLive() ? 8000 : 60000))) return;
  lastLoad = Date.now();
  try {
    const answer = await get('/api/rounds', { config });
    if (!root || config !== configPath()) return;
    const changed = JSON.stringify(answer.rounds) !== JSON.stringify(index && index.rounds);
    index = answer;
    if (poolFor !== config) {
      pool = await loadPool(index);
      poolFor = config;
      if (!root || config !== configPath()) return;
    }
    const rounds = listedRounds();
    if (!rounds.length && !pool.length) {
      replace(root.page, emptyState('No programs yet', `Each round freezes the program it evaluates in ${folderName(index.records || '')}/rounds/NN/harness/, once its review (when the workflow has one) has accepted it. They appear here one by one as the rounds get that far.`));
      return;
    }
    if (changed) cache = new Map();
    // A link to one round opens the one-by-one view at it.
    if (root.wanted && view === 'compare') view = 'details';
    drawSwitcher();
    if (view === 'compare') {
      showPage(root.compare);
      drawCompare(false);
      return;
    }
    showPage(root.split);
    drawList();
    const wanted = root.wanted && rounds.some((entry) => entry.round === root.wanted) ? root.wanted : null;
    root.wanted = null;
    const known = [...rounds.map((entry) => entry.round), ...pool.map((member) => member.key)];
    if (wanted || selected === null || !known.includes(selected)) await select(wanted || (rounds.length ? rounds[rounds.length - 1].round : pool[0].key));
  } catch (error) {
    if (root) replace(root.page, note('bad', error.message));
  }
}

export async function render(container, params) {
  index = null;
  detail = null;
  selected = null;
  cache = new Map();
  against = null;
  tab = TABS.includes(params.tab) ? params.tab : 'code';
  compareShown = '';
  root = {
    page: h('div'), list: h('div', { class: 'list' }), detail: h('div', { class: 'stack' }), compare: h('div'), switcher: h('div'),
    head: h('div', { class: 'stack' }), tabs: h('div'), content: h('div'), wanted: params.round ? Number(params.round) : null,
  };
  root.split = h('div', { class: 'split' }, root.list, h('div', { class: 'card stack' }, root.detail));
  replace(container,
    h('div', { class: 'page-head' }, h('div', null, h('h1', null, 'Programs'),
      h('p', null, 'The program every round evaluated, the pool programs the search starts from, and programs only compared with them (each round 1 of a run of its own): build.sh and its sources, '
        + 'frozen in the records (rounds/NN/harness/) and built once a round. Compare shows the chosen programs\' running time on every instance side by side; '
        + 'one by one, each program\'s build, where its running time went, its rationale or notes, and its calls.')),
      root.switcher),
    root.page);
  replace(root.page, spinner('Reading the rounds'));
  await load(true);
}

export function update(topic) {
  if (!root) return;
  if (topic === 'config') {
    index = null;
    detail = null;
    selected = null;
    cache = new Map();
    pool = [];
    poolFor = null;
    compareShown = '';
    stopTokens();
    replace(root.page, spinner('Reading the rounds'));
    load(true);
  } else if (topic === 'state') {
    load(false);
  }
}

export function dispose() {
  stopTokens();
  root = null;
}
