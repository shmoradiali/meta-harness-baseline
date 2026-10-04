// Drives the page's own modules in node, with a minimal DOM (dom.mjs) and API answers recorded from a real
// paused run (fixtures/: /api/state, /api/plan, /api/config, /api/ledger, /api/problems, /api/problem, made with
// stand-in models). It checks what the Start and Continue dialogs send, and what the Overview, the Problems page
// and the ledger show. Run it with `node ui/tests/js/test.mjs`; ui/tests/test_js.py runs it when node is there.
// Re-record the fixtures when an API answer these pages read changes shape.
import { body, dialogs, buttonsOf, find } from './dom.mjs';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const UI = new URL('../../static/', import.meta.url).href;
const FIX = new URL('fixtures/', import.meta.url);
const load = (name) => JSON.parse(fs.readFileSync(new URL(name, FIX)));
const clone = (value) => JSON.parse(JSON.stringify(value));

let answers = {};
const posted = [];
globalThis.fetch = async (url, options = {}) => {
  const path = url.split('?')[0];
  if (options.method === 'POST') posted.push({ path, body: JSON.parse(options.body) });
  const value = typeof answers[path] === 'function' ? answers[path](url, options) : answers[path];
  if (value === undefined) throw new Error('no answer for ' + url);
  return { ok: true, status: 200, json: async () => clone(value) };
};
globalThis.setTimeoutOriginal = setTimeout;

const store = await import(UI + 'store.js');
const tick = () => new Promise((resolve) => setTimeout(resolve, 5));
async function dialog(title) {
  for (let i = 0; i < 200; i += 1) {
    const open = dialogs().find((d) => d.attributes['aria-label'] === title);
    if (open) return open;
    await tick();
  }
  throw new Error('no dialog ' + title + '; open: ' + dialogs().map((d) => d.attributes['aria-label']));
}
const press = (node, label) => {
  const button = buttonsOf(node).find((b) => b.textContent.trim() === label);
  assert.ok(button, `no button "${label}" in: ${buttonsOf(node).map((b) => b.textContent).join(' | ')}`);
  button.click();
};
const field = (node, id) => find(node, (e) => e.attributes.id === id);

function setup(fixture, change) {
  const data = clone(load(fixture));
  if (change) change(data);
  store.store.context = data.context;
  store.store.route = { name: 'overview', params: {} };
  answers = { '/api/plan': data.plan, '/api/state': data.state, '/api/job/start': { id: 'j1', status: 'running' } };
  posted.length = 0;
  return data;
}

async function run(name, test) {
  try {
    await test();
    console.log('ok  ', name);
  } catch (error) {
    console.log('FAIL', name, '\n', error.stack);
    process.exitCode = 1;
  } finally {
    for (const open of dialogs()) open.close();
  }
}

await run('Continue a paused run: the dialog says where it stands, and Continue sends --resume only', async () => {
  const data = setup('paused.json');
  const done = store.startSearch(true);
  const box = await dialog('Continue the run?');
  const words = box.textContent;
  assert.match(words, /Paused after round 1\. Continue runs round 2: the proposer writes a new harness/);
  assert.match(words, /Pause after round \(optional\)/);
  assert.match(words, /2 rounds left, up to round 3\./);
  assert.match(words, /Up to 2 proposer calls/);
  assert.doesNotMatch(words, /pauses again/);
  press(box, 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: data.context.path }]);
});

await run('A pause asked for earlier is shown and can be cancelled (--stop-after <rounds>)', async () => {
  const data = setup('paused.json', (d) => { d.plan.resume.stop_after = 2; });
  const done = store.startSearch(true);
  const box = await dialog('Continue the run?');
  assert.match(box.textContent, /This run pauses again after round 2, as you asked earlier\./);
  assert.match(box.textContent, /1 round left?, up to round 2 of 3, then a pause|1 round now, up to round 2 of 3, then a pause/);
  const cancel = field(box, 'cancelPause');
  cancel.checked = true;
  cancel.dispatch('change');
  assert.match(box.textContent, /2 rounds, up to round 3|2 rounds left, up to round 3/);
  press(box, 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: data.context.path, stop_after: 3 }]);
});

await run('A pause asked for earlier and kept sends nothing extra', async () => {
  setup('paused.json', (d) => { d.plan.resume.stop_after = 2; });
  const done = store.startSearch(true);
  const box = await dialog('Continue the run?');
  press(box, 'Continue');
  await done;
  assert.equal(posted[0].body.stop_after, undefined);
});

await run('A pause asked for earlier and already reached is not offered again: Continue runs to the end', async () => {
  const data = setup('paused.json', (d) => { d.plan.resume.stop_after = 1; });
  const done = store.startSearch(true);
  const box = await dialog('Continue the run?');
  assert.match(box.textContent, /You asked for a pause after round 1, and it has happened\. Continue goes on to round 3/);
  assert.doesNotMatch(box.textContent, /already reached|would stop the run again/);
  assert.ok(!field(box, 'cancelPause'));
  press(box, 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: data.context.path, stop_after: 3 }]);
});

await run('Pause after round: checked in the page, then sent as stop_after', async () => {
  const data = setup('paused.json');
  const done = store.startSearch(true);
  const box = await dialog('Continue the run?');
  const input = field(box, 'pauseAfter');
  for (const [value, words] of [['0', /whole number of rounds from 1 up/], ['1.5', /whole number/], ['1', /Round 1 is already complete/]]) {
    input.value = value;
    input.dispatch('input');
    press(box, 'Continue');
    await tick();
    assert.ok(box.open, 'the dialog stays open for ' + value);
    assert.match(box.textContent, words);
  }
  input.value = '2';
  input.dispatch('input');
  assert.match(box.textContent, /1 round left, up to round 2 of 3, then a pause|now, up to round 2 of 3, then a pause/);
  press(box, 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: data.context.path, stop_after: 2 }]);
});

await run('Only the runner code changed: a confirmation first, then --accept-runner-changes', async () => {
  const data = setup('paused.json', (d) => {
    Object.assign(d.plan.resume, { can_resume: false, runner_only: true, parts: ['source'], differences: ['runner code: run.py was changed'] });
  });
  const done = store.startSearch(true);
  const first = await dialog('The runner code changed since this run started');
  assert.match(first.textContent, /Earlier rounds were evaluated with the old code\./);
  assert.match(first.textContent, /runner code: run\.py was changed/);
  press(first, 'Accept the new runner code');
  const box = await dialog('Continue the run?');
  assert.match(box.textContent, /You accepted the new runner code for this run\./);
  press(box, 'Continue');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'resume', config: data.context.path, accept_runner_changes: true }]);
});

await run('Declining the runner change starts nothing', async () => {
  setup('paused.json', (d) => {
    Object.assign(d.plan.resume, { can_resume: false, runner_only: true, parts: ['source'], differences: ['runner code: run.py was changed'] });
  });
  const done = store.startSearch(true);
  press(await dialog('The runner code changed since this run started'), 'Cancel');
  await done;
  assert.deepEqual(posted, []);
});

await run('Another change blocks: the dialog says what may change between rounds', async () => {
  setup('paused.json', (d) => {
    Object.assign(d.plan.resume, { can_resume: false, runner_only: false, parts: ['config', 'source'], differences: ['settings: target.effort: max -> high', 'runner code: run.py was changed'] });
  });
  const done = store.startSearch(true);
  const box = await dialog('Cannot continue yet');
  assert.match(box.textContent, /settings: target\.effort: max -> high/);
  assert.match(box.textContent, /Between rounds you may change the proposer's settings and prompts/);
  press(box, 'Close');
  await done;
  assert.deepEqual(posted, []);
});

await run('Changes allowed between rounds and more rounds are listed', async () => {
  setup('paused.json', (d) => {
    d.plan.resume.soft_changes = ['search.iterations: 3 -> 5', 'proposer: effort: max -> high'];
    d.plan.config.search.iterations = 5;
  });
  const done = store.startSearch(true);
  const box = await dialog('Continue the run?');
  assert.match(box.textContent, /now asks for 5 rounds; the run was last started with 3\. Continue runs to round 5\./);
  assert.match(box.textContent, /allowed between rounds\): 2 items/);
  assert.match(box.textContent, /4 rounds left, up to round 5\./);
  press(box, 'Cancel');
  await done;
  assert.deepEqual(posted, []);
});

await run('Start a new run with a pause after round 1 (the seed round)', async () => {
  const data = setup('paused.json', (d) => {
    d.plan.resume = { run_exists: false, run_dir_empty: true };
    d.state.run = { exists: false, rounds: [], current: { round: null, stage: 'idle' } };
  });
  const done = store.startSearch(false);
  const box = await dialog('Start the search?');
  assert.match(box.textContent, /3 rounds, up to round 3\./);
  assert.match(box.textContent, /Round 1 is not among them: it copies the seed harness/);
  const input = field(box, 'pauseAfter');
  input.value = '1';
  input.dispatch('input');
  assert.match(box.textContent, /1 round now, up to round 1 of 3, then a pause/);
  assert.match(box.textContent, /Up to 0 proposer calls/);
  assert.match(box.textContent, /Up to 6 harness runs/);
  press(box, 'Start search');
  await done;
  assert.deepEqual(posted.map((p) => p.body), [{ kind: 'search', config: data.context.path, stop_after: 1 }]);
});

// ------------------------------------------------------------------ the Overview of a paused run
const overview = await import(UI + 'views/overview.js');
await run('The Overview of a paused run says paused and offers Continue', async () => {
  const data = setup('paused.json');
  answers['/api/spend'] = { roles: {}, models: {} };
  answers['/api/jobs'] = { jobs: [] };
  store.store.run = data.state;
  store.store.plan = data.plan;
  store.store.boot = load('boot.json');
  const container = document.createElement('div');
  await overview.render(container);
  const words = container.textContent;
  assert.match(words, /Paused after round 1 of 3/);
  assert.match(words, /The next step is round 2: the proposer writes a new harness/);
  assert.match(words, /Between rounds you may change/);
  assert.doesNotMatch(words, /Stopped in round/);
  assert.doesNotMatch(words, /Resume continues from the last checkpoint/);
  assert.ok(buttonsOf(container).some((b) => b.textContent === 'Continue'), 'a Continue button');
  assert.ok(!buttonsOf(container).some((b) => b.textContent === 'Resume search'));
  // The same run while a search works on it: running, with Stop.
  store.store.run = { ...clone(data.state), live: true, run: { ...clone(data.state.run), paused: null, stop_after: 2 } };
  overview.update('state');
  const live = container.textContent;
  assert.match(live, /This run pauses once round 2 is complete, as requested/);
  assert.ok(buttonsOf(container).some((b) => b.textContent === 'Stop'));
  overview.dispose();
});

await run('A finished run whose workflow file asks for more rounds offers to continue to them', async () => {
  const data = setup('finished.json', (d) => { d.plan.config.search.iterations = 6; });
  store.store.run = data.state;
  store.store.plan = data.plan;
  const container = document.createElement('div');
  await overview.render(container);
  assert.ok(buttonsOf(container).some((b) => b.textContent === 'Continue to round 6'), buttonsOf(container).map((b) => b.textContent).join('|'));
  overview.dispose();
});

// ------------------------------------------------------------------ Problems: extensionless files and answers
const problems = await import(UI + 'views/problems.js');
await run('Problems: a new answer gets the chosen extension; an existing one is edited by name', async () => {
  const data = setup('paused.json');
  const fixture = load('problems.json');
  answers['/api/problems'] = fixture.problems;
  answers['/api/problem'] = fixture.problem;
  answers['/api/answer/save'] = fixture.problems;
  const container = document.createElement('div');
  await problems.render(container, { file: '01_det_par_reach' });
  await tick();
  let words = container.textContent;
  assert.match(words, /01_det_par_reach\.tex/);
  // The problem has an answer: no Add button; Edit sends the file's own name.
  assert.ok(!buttonsOf(container).some((b) => b.textContent === 'Add a reference answer'));
  press(container, 'Edit');  // the statement's Edit comes first
  await tick();
  assert.match(container.textContent, /Edit 01_det_par_reach/);
  press(container, 'Cancel');
  const edits = buttonsOf(container).filter((b) => b.textContent === 'Edit');
  edits[edits.length - 1].click();  // the answer's Edit
  await tick();
  assert.match(container.textContent, /Edit answers\/01_det_par_reach\.tex/);
  press(container, 'Save');
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => [p.path, p.body.file, p.body.suffix]), [['/api/answer/save', '01_det_par_reach.tex', undefined]]);
  posted.length = 0;
  // A problem without an answer: Add, choose "(none)", Save sends suffix "".
  const row = fixture.problems.problems.find((r) => r.id === '04_stream_MCF_lower');
  answers['/api/problem'] = { problem: row, answers: [], answers_dir: fixture.problems.answers_dir, mode: 'folder' };
  problems.dispose();
  await problems.render(container, { file: '04_stream_MCF_lower' });
  await tick();
  press(container, 'Add a reference answer');
  await tick();
  const select = find(container, (e) => e.tagName === 'SELECT' && e.dataset.focus === 'answer-suffix');
  assert.equal(select.value, '.md');
  select.value = '';
  select.dispatch('change', { target: select });
  assert.match(container.textContent, /answers\/04_stream_MCF_lower\./);
  press(container, 'Save');
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => [p.path, p.body.id, p.body.suffix, p.body.file]), [['/api/answer/save', '04_stream_MCF_lower', '', undefined]]);
  words = container.textContent;
  problems.dispose();
});

await run('Problems: a new problem without an extension', async () => {
  const data = setup('paused.json');
  const fixture = load('problems.json');
  answers['/api/problems'] = fixture.problems;
  answers['/api/problem/add'] = fixture.problems;
  const container = document.createElement('div');
  await problems.render(container, {});
  press(container, 'Add problem');
  await tick();
  const select = find(container, (e) => e.tagName === 'SELECT' && e.dataset.focus === 'add-suffix');
  assert.deepEqual(select.children.map((o) => [o.attributes.value, o.textContent]), [['.md', '.md'], ['.txt', '.txt'], ['.tex', '.tex'], ['', '(none)']]);
  select.value = '';
  select.dispatch('change', { target: select });
  const id = find(container, (e) => e.dataset.focus === 'add-id');
  id.value = '07_new';
  id.dispatch('input', { target: id });
  const area = find(container, (e) => e.dataset.focus === 'add-text');
  area.value = 'Prove it.';
  area.dispatch('input', { target: area });
  const save = buttonsOf(container).filter((b) => b.textContent === 'Add problem');
  save[save.length - 1].click();
  await tick(); await tick();
  assert.deepEqual(posted.map((p) => p.body), [{ config: data.context.path, id: '07_new', suffix: '', text: 'Prove it.' }]);
  problems.dispose();
});

// ------------------------------------------------------------------ the ledger: retried calls and refusals
const ledgerView = await import(UI + 'views/ledger.js');
await run('The ledger marks retried calls and refusals', async () => {
  const data = setup('paused.json');
  const listing = clone(data.ledger);
  const students = listing.calls.filter((call) => call.kind === 'student');
  Object.assign(students[0], { status: 'retried', error: 'Codex did not complete successfully' });
  Object.assign(students[1], { status: 'error', refused: "The 'gpt-6.1-sol' model is not supported when using Codex with a ChatGPT account.", error: 'x (the provider refused the request: ...)' });
  Object.assign(students[2], { status: 'retrying', retry_pending: true });
  answers['/api/ledger'] = listing;
  store.store.run = data.state;
  const container = document.createElement('div');
  await ledgerView.render(container, {});
  await tick(); await tick();
  const words = container.textContent;
  assert.match(words, /1 failed · 2 retried/);
  assert.match(words, /Failed, retried/);
  assert.match(words, /Failed, retry pending/);
  assert.match(words, /refused by the provider/);
  ledgerView.dispose();
  const notes = store.callNotes(students[1]);
  const box = document.createElement('div');
  box.append(...notes.filter(Boolean));
  assert.match(box.textContent, /Choose another model in Settings for this role/);
  assert.match(store.refusalAdvice("API Error: 400 Claude Code 2.1.269 does not support this model; version 2.1.280 or newer is required. Run 'claude update'"), /update Claude Code with `claude update`/);
});
